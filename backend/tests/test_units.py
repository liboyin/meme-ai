import asyncio
import json
import signal
import sqlite3
import struct
import zlib
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError


def image_bytes_with_phash(modules, format_name="PNG", color=(255, 0, 0)):
    """Return raw image bytes and their perceptual hash for use in repository tests."""
    image = Image.new("RGB", (32, 24), color)
    buffer = BytesIO()
    image.save(buffer, format=format_name)
    raw = buffer.getvalue()
    return raw, modules.main.compute_image_phash(raw)


def fake_response(content):
    """Wrap *content* in a minimal OpenAI ChatCompletion-shaped object."""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


class FakeImageContext:
    def __init__(self, *, format_name="PNG", is_animated=False, frame_count=1):
        self.format = format_name
        self.is_animated = is_animated
        self.n_frames = frame_count

    def verify(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def install_image_open(monkeypatch, main_module, *entries):
    queue = list(entries)

    def fake_open(_stream):
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(main_module.Image, "open", fake_open)


def test_settings_ignore_the_dotenv_file_under_test(monkeypatch, tmp_path, load_test_modules):
    """No test may read the developer's .env, because it holds a real API key."""
    config = load_test_modules().config
    (tmp_path / ".env").write_text("OPENAI_MODEL=from-dotenv\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_MODEL")

    assert config.Settings().openai_model == config.Settings.model_fields["openai_model"].default


def test_validate_image_bytes_rejects_bad_size_format_and_animation(monkeypatch, load_test_modules, image_bytes):
    """Covers size, format, animation, and MIME-mismatch rejection paths in validate_image_bytes."""
    modules = load_test_modules()
    main = modules.main

    assert (
        main.validate_image_bytes(
            filename="ok.png",
            mime_type="image/png",
            data=image_bytes(),
        )
        == "image/png"
    )

    with pytest.raises(HTTPException) as too_large:
        main.validate_image_bytes(
            filename="huge.png",
            mime_type="image/png",
            data=b"x" * (main.MAX_FILE_BYTES + 1),
        )
    assert too_large.value.status_code == 413

    install_image_open(
        monkeypatch,
        main,
        UnidentifiedImageError("bad first open"),
    )
    with pytest.raises(HTTPException) as invalid_first_pass:
        main.validate_image_bytes(filename="bad.bin", mime_type="image/png", data=b"data")
    assert invalid_first_pass.value.status_code == 415

    install_image_open(
        monkeypatch,
        main,
        FakeImageContext(format_name="PNG"),
        UnidentifiedImageError("bad second open"),
    )
    with pytest.raises(HTTPException) as invalid_second_pass:
        main.validate_image_bytes(filename="bad.png", mime_type="image/png", data=b"data")
    assert invalid_second_pass.value.status_code == 415

    install_image_open(
        monkeypatch,
        main,
        FakeImageContext(format_name="GIF"),
        FakeImageContext(format_name="GIF"),
    )
    with pytest.raises(HTTPException) as unsupported_type:
        main.validate_image_bytes(filename="bad.gif", mime_type="image/gif", data=b"data")
    assert unsupported_type.value.status_code == 415

    install_image_open(
        monkeypatch,
        main,
        FakeImageContext(format_name="WEBP"),
        FakeImageContext(format_name="WEBP", is_animated=True, frame_count=2),
    )
    with pytest.raises(HTTPException) as animated:
        main.validate_image_bytes(filename="anim.webp", mime_type="image/webp", data=b"data")
    assert animated.value.status_code == 415

    # MIME type reported by the client is ignored — Pillow's detection is the ground truth.
    # A WEBP file sent with application/octet-stream must be accepted (regression guard for
    # the UP-03 UAT finding where curl didn't send image/webp).
    install_image_open(
        monkeypatch,
        main,
        FakeImageContext(format_name="WEBP"),
        FakeImageContext(format_name="WEBP"),
    )
    result = main.validate_image_bytes(
        filename="valid.webp",
        mime_type="application/octet-stream",
        data=b"data",
    )
    assert result == "image/webp"


def test_validate_image_bytes_rejects_decompression_bomb(monkeypatch, load_test_modules):
    """A pixel-bomb image that Pillow refuses to decode returns 415, not an uncaught 500."""
    modules = load_test_modules()
    main = modules.main

    install_image_open(
        monkeypatch,
        main,
        Image.DecompressionBombError("image would exceed the pixel limit"),
    )
    with pytest.raises(HTTPException) as bomb:
        main.validate_image_bytes(filename="bomb.png", mime_type="image/png", data=b"data")
    assert bomb.value.status_code == 415


def test_validate_image_bytes_rejects_real_files_through_pillow(load_test_modules):
    """The other validation tests fake Pillow, so only real files show that an upgrade still detects each case."""
    main = load_test_modules().main
    frames = [Image.new("RGB", (32, 24), color) for color in ("red", "blue")]
    gif, animated_webp = BytesIO(), BytesIO()
    frames[0].save(gif, format="GIF")
    frames[0].save(animated_webp, format="WEBP", save_all=True, append_images=frames[1:])

    def png_chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    # A complete black image of 400 megapixels with 1 bit per pixel. Only the pixel limit can reject it.
    side = 20_000
    header = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    pixels = zlib.compress(bytes((1 + side // 8) * side))
    bomb = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header) + png_chunk(b"IDAT", pixels) + png_chunk(b"IEND", b"")
    assert len(bomb) < main.MAX_FILE_BYTES

    for name, data in {"gif": gif.getvalue(), "animated": animated_webp.getvalue(), "bomb": bomb}.items():
        with pytest.raises(HTTPException) as rejected:
            main.validate_image_bytes(filename=name, mime_type="image/png", data=data)
        assert rejected.value.status_code == 415, name


def test_generate_thumbnail_downsizes_to_webp_preserving_aspect_and_alpha(load_test_modules):
    """generate_thumbnail returns a WEBP scaled into the max box, keeping aspect ratio and alpha."""
    modules = load_test_modules()
    main = modules.main

    wide = Image.new("RGB", (1000, 500), (10, 20, 30))
    wide_buffer = BytesIO()
    wide.save(wide_buffer, format="PNG")
    wide_thumb = main.generate_thumbnail(wide_buffer.getvalue())
    with Image.open(BytesIO(wide_thumb)) as thumb:
        assert thumb.format == "WEBP"
        # 1000x500 scaled so the longest side is THUMBNAIL_MAX_SIZE keeps the 2:1 ratio.
        assert thumb.size == (main.THUMBNAIL_MAX_SIZE, main.THUMBNAIL_MAX_SIZE // 2)

    transparent = Image.new("RGBA", (400, 400), (10, 20, 30, 128))
    transparent_buffer = BytesIO()
    transparent.save(transparent_buffer, format="PNG")
    transparent_thumb = main.generate_thumbnail(transparent_buffer.getvalue())
    with Image.open(BytesIO(transparent_thumb)) as thumb:
        assert thumb.mode == "RGBA"


def test_parse_tags_handles_json_lists_and_invalid_values(load_test_modules):
    """parse_tags returns lists unchanged, decodes JSON arrays, and drops invalid input."""
    from backend.app import models

    assert models.parse_tags(["x", "y"]) == ["x", "y"]
    assert models.parse_tags('["wow", "test"]') == ["wow", "test"]
    assert models.parse_tags("not-json") == []
    assert models.parse_tags('{"oops": true}') == []
    assert models.parse_tags(None) == []
    assert models.parse_tags(123) == []


def test_repository_edge_cases(load_test_modules, image_bytes):
    """Covers no-op operations and that metadata/search queries return MemeMetadata rows."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    created_bytes, created_phash = image_bytes_with_phash(modules)
    pending_bytes, pending_phash = image_bytes_with_phash(modules, color=(0, 255, 0))

    created = repo.create_meme(
        filename="done.png",
        mime_type="image/png",
        sha256="abc123",
        phash=created_phash,
        image_data=created_bytes,
        uploaded_at=datetime.now(UTC).isoformat(),
        description="already indexed",
        why_funny="because timing",
        references="internet culture",
        use_cases="reaction",
        tags=json.dumps(["wow", "test"]),
        analysis_status="done",
    )
    repo.create_meme(
        filename="pending.png",
        mime_type="image/png",
        sha256="def456",
        phash=pending_phash,
        image_data=pending_bytes,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )

    assert repo._build_fts_query("wow wow test") == "wow* OR test*"
    assert repo.search_fts("!!!") == []
    assert repo.search_fts("done")[0].id == created.id
    assert repo.delete(99999) is False

    repo.update_analysis(99999, {"description": "ignored"}, "done")
    repo.set_error(99999, "ignored")

    meta_item = repo.get_metadata(created.id)
    assert meta_item.filename == "done.png"
    assert meta_item.references == "internet culture"
    # tags stay the raw stored JSON string in the data layer; the schema parses them.
    assert meta_item.tags == json.dumps(["wow", "test"])
    assert meta_item.rank is None

    pending_items = repo.pending_statuses()
    assert pending_items == [{"id": created.id + 1, "analysis_status": "pending"}]

    listed_items, total = repo.list_memes(page=1, page_size=10)
    assert total == 2
    assert listed_items[0].id == created.id + 1
    assert listed_items[1].references == "internet culture"

    fts_item = repo.search_fts("wow", limit=1)[0]
    assert fts_item.references == "internet culture"
    # search populates the BM25 relevance rank; metadata queries leave it None.
    assert fts_item.rank is not None
    db.close()


def test_repository_get_thumbnail_prefers_thumbnail_and_falls_back(load_test_modules, image_bytes):
    """get_thumbnail serves the stored WEBP when present and the original bytes for legacy rows."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    raw, phash = image_bytes_with_phash(modules)

    with_thumb = repo.create_meme(
        filename="thumbed.png",
        mime_type="image/png",
        sha256="thumbed",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="done",
        thumbnail_data=b"webp-thumbnail-bytes",
    )
    legacy = repo.create_meme(
        filename="legacy.png",
        mime_type="image/png",
        sha256="legacy",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="done",
    )

    assert repo.get_thumbnail(with_thumb.id) == (b"webp-thumbnail-bytes", "image/webp", "thumbed")
    assert repo.get_thumbnail(legacy.id) == (raw, "image/png", "legacy")
    assert repo.get_thumbnail(999999) is None
    db.close()


def test_repository_get_thumbnail_handles_a_delete_between_its_reads(load_test_modules):
    """A legacy meme deleted between the two thumbnail queries reads as missing, not as a crash."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    raw, phash = image_bytes_with_phash(modules)
    meme = modules.repository.MemeRepository(db).create_meme(
        filename="legacy.png",
        mime_type="image/png",
        sha256="legacy-race",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
    )

    class DeletingConnection:
        """Delete the meme from another connection just before the fallback read."""

        def execute(self, sql, params):
            if "image_data" in sql:
                other = modules.database.SessionLocal()
                assert modules.repository.MemeRepository(other).delete(meme.id)
                other.close()
            return db.execute(sql, params)

    assert modules.repository.MemeRepository(DeletingConnection()).get_thumbnail(meme.id) is None
    db.close()


def test_repository_rejects_duplicate_sha256(load_test_modules):
    """DuplicateMemeError is raised and the original row is unchanged on sha256 collision."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    first_bytes, first_phash = image_bytes_with_phash(modules)
    second_bytes, second_phash = image_bytes_with_phash(modules, color=(0, 255, 0))

    repo.create_meme(
        filename="first.png",
        mime_type="image/png",
        sha256="same-hash",
        phash=first_phash,
        image_data=first_bytes,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )

    with pytest.raises(modules.repository.DuplicateMemeError) as duplicate:
        repo.create_meme(
            filename="second.png",
            mime_type="image/png",
            sha256="same-hash",
            phash=second_phash,
            image_data=second_bytes,
            uploaded_at=datetime.now(UTC).isoformat(),
            analysis_status="pending",
        )

    assert str(duplicate.value) == "A meme with the same sha256 already exists."
    existing = repo.get_by_sha256("same-hash")
    assert existing is not None
    assert existing.filename == "first.png"
    db.close()


def test_repository_get_by_sha256_returns_none_for_unknown_hash(load_test_modules):
    """An unknown hash reads as absent, which is how a caller tells a new image from a duplicate."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    assert modules.repository.MemeRepository(db).get_by_sha256("never-uploaded") is None
    db.close()


def test_repository_does_not_report_other_constraint_failures_as_duplicates(load_test_modules):
    """A NOT NULL failure keeps its own error, so a bug is never shown to the user as a duplicate."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        modules.repository.MemeRepository(db).create_meme(
            filename=None,
            mime_type="image/png",
            sha256="no-filename",
            phash="0",
            image_data=b"raw",
            uploaded_at=datetime.now(UTC).isoformat(),
        )
    db.close()


def test_repository_claim_pending_analysis_locks_queue_rows(load_test_modules):
    """claim_pending_analysis skips active locks and records worker ownership."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    first_bytes, first_phash = image_bytes_with_phash(modules)
    second_bytes, second_phash = image_bytes_with_phash(modules, color=(0, 255, 0))
    for filename, sha256, raw, phash in (
        ("first.png", "first-hash", first_bytes, first_phash),
        ("second.png", "second-hash", second_bytes, second_phash),
    ):
        repo.create_meme(
            filename=filename,
            mime_type="image/png",
            sha256=sha256,
            phash=phash,
            image_data=raw,
            uploaded_at=datetime.now(UTC).isoformat(),
            analysis_status="pending",
        )

    first_claim = repo.claim_pending_analysis(
        worker_id="worker-a",
        now="2026-01-02T00:00:00+00:00",
        stale_before="2026-01-01T00:00:00+00:00",
    )
    second_claim = repo.claim_pending_analysis(
        worker_id="worker-b",
        now="2026-01-02T00:01:00+00:00",
        stale_before="2026-01-01T00:00:00+00:00",
    )
    reclaimed = repo.claim_pending_analysis(
        worker_id="worker-c",
        now="2026-01-02T00:02:00+00:00",
        stale_before="2026-01-03T00:00:00+00:00",
    )

    assert first_claim is not None
    assert first_claim.filename == "first.png"
    assert first_claim.analysis_worker_id == "worker-a"
    assert first_claim.analysis_attempts == 1
    assert second_claim is not None
    assert second_claim.filename == "second.png"
    assert reclaimed is not None
    assert reclaimed.filename == "first.png"
    assert reclaimed.analysis_worker_id == "worker-c"
    assert reclaimed.analysis_attempts == 2
    db.close()


def test_repository_claim_rolls_back_when_the_lock_update_fails(load_test_modules):
    """A failed claim leaves no open transaction, so the queue is not blocked for other workers."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    raw, phash = image_bytes_with_phash(modules)
    meme = repo.create_meme(
        filename="queued.png",
        mime_type="image/png",
        sha256="queued",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
    )
    db.execute(
        "CREATE TRIGGER fail_claim BEFORE UPDATE OF analysis_locked_at ON memes "
        "BEGIN SELECT RAISE(ABORT, 'claim failed'); END"
    )
    db.commit()
    claim = {
        "worker_id": "worker-a",
        "now": "2026-01-02T00:00:00+00:00",
        "stale_before": "2026-01-01T00:00:00+00:00",
    }

    with pytest.raises(sqlite3.IntegrityError, match="claim failed"):
        repo.claim_pending_analysis(**claim)
    assert not db.in_transaction

    db.execute("DROP TRIGGER fail_claim")
    reclaimed = repo.claim_pending_analysis(**claim)
    assert reclaimed is not None
    assert reclaimed.id == meme.id
    assert reclaimed.analysis_attempts == 1
    db.close()


def test_repository_list_memes_supports_requested_sort(load_test_modules, image_bytes):
    """list_memes returns rows in the correct order for all supported sort fields and directions."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    for index, (filename, phash, uploaded_at, color) in enumerate(
        [
            ("z-last.png", "ccc333", "2026-01-03T00:00:00+00:00", (255, 0, 0)),
            ("a-first.png", "aaa111", "2026-01-01T00:00:00+00:00", (0, 255, 0)),
            ("m-middle.png", "bbb222", "2026-01-02T00:00:00+00:00", (0, 0, 255)),
        ],
        start=1,
    ):
        repo.create_meme(
            filename=filename,
            mime_type="image/png",
            sha256=f"seed-{index}",
            phash=phash,
            image_data=image_bytes(color=color),
            uploaded_at=uploaded_at,
            analysis_status="done",
        )

    newest_first, total = repo.list_memes(page=1, page_size=10)
    assert total == 3
    assert [item.filename for item in newest_first] == [
        "z-last.png",
        "m-middle.png",
        "a-first.png",
    ]

    oldest_first, _ = repo.list_memes(page=1, page_size=10, sort_by="uploaded_at", sort_order="asc")
    assert [item.filename for item in oldest_first] == [
        "a-first.png",
        "m-middle.png",
        "z-last.png",
    ]

    filename_sorted, _ = repo.list_memes(page=1, page_size=10, sort_by="filename", sort_order="asc")
    assert [item.filename for item in filename_sorted] == [
        "a-first.png",
        "m-middle.png",
        "z-last.png",
    ]

    phash_sorted, _ = repo.list_memes(page=1, page_size=10, sort_by="phash", sort_order="asc")
    assert [item.filename for item in phash_sorted] == [
        "a-first.png",
        "m-middle.png",
        "z-last.png",
    ]

    with pytest.raises(ValueError):
        repo.list_memes(page=1, page_size=10, sort_by="nope")
    db.close()


def test_init_db_adds_queue_columns_and_indexes(load_test_modules):
    """init_db creates phash, queue columns, and all expected indexes."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    columns = {row["name"]: row for row in db.execute("PRAGMA table_info(memes)").fetchall()}
    indexes = {row["name"] for row in db.execute("PRAGMA index_list(memes)").fetchall()}

    assert "phash" in columns
    assert columns["phash"]["notnull"] == 1
    assert "analysis_locked_at" in columns
    assert "analysis_worker_id" in columns
    assert "analysis_attempts" in columns
    assert "thumbnail_data" in columns
    assert "idx_memes_sha256_unique" in indexes
    sha256_indexes = [
        row["name"]
        for row in db.execute("PRAGMA index_list(memes)").fetchall()
        if [col["name"] for col in db.execute(f"PRAGMA index_info('{row['name']}')").fetchall()] == ["sha256"]
    ]
    assert sha256_indexes == ["idx_memes_sha256_unique"]
    assert "idx_memes_uploaded_at_sort" in indexes
    assert "idx_memes_filename_sort" in indexes
    assert "idx_memes_phash_sort" in indexes
    assert "idx_memes_analysis_queue" in indexes
    db.close()


def test_init_db_rejects_legacy_duplicate_sha256_rows(load_test_modules):
    """init_db reports duplicate sha256 rows before enforcing the unique index."""
    modules = load_test_modules()

    db = modules.database.SessionLocal()
    db.execute(
        """
        CREATE TABLE memes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            phash TEXT NOT NULL,
            image_data BLOB NOT NULL,
            uploaded_at TEXT NOT NULL,
            description TEXT,
            why_funny TEXT,
            "references" TEXT,
            use_cases TEXT,
            tags TEXT,
            analysis_status TEXT NOT NULL DEFAULT 'pending',
            analysis_error TEXT
        )
        """
    )
    db.execute(
        """
        INSERT INTO memes (
            filename, mime_type, sha256, phash, image_data, uploaded_at, analysis_status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?), (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "one.png",
            "image/png",
            "same-hash",
            "abc",
            b"one",
            "2026-01-01T00:00:00+00:00",
            "pending",
            "two.png",
            "image/png",
            "same-hash",
            "def",
            b"two",
            "2026-01-02T00:00:00+00:00",
            "pending",
        ),
    )
    db.commit()
    db.close()

    with pytest.raises(RuntimeError, match=r"same-hash \(2\)"):
        modules.init_db.init_db()


@pytest.mark.anyio
async def test_analyze_and_store_sets_error_status_on_analysis_failure(monkeypatch, load_test_modules):
    """analyze_and_store marks the meme errored when the LLM analysis raises."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    raw, phash = image_bytes_with_phash(modules)
    meme = repo.create_meme(
        filename="broken.png",
        mime_type="image/png",
        sha256="oops",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )
    db.close()

    async def boom(*_args, **_kwargs):
        raise RuntimeError("analysis crashed")

    monkeypatch.setattr(modules.analysis, "analyze_image", boom)
    await modules.analysis.analyze_and_store(meme)

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    stored = repo.get_full(meme.id)
    assert stored.analysis_status == "error"
    assert stored.analysis_error == "analysis crashed"
    db.close()


@pytest.mark.anyio
async def test_analyze_and_store_gives_up_after_max_attempts(monkeypatch, load_test_modules):
    """A meme reclaimed past the attempt cap is marked errored instead of analysed again."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    raw, phash = image_bytes_with_phash(modules)
    meme = repo.create_meme(
        filename="poison.png",
        mime_type="image/png",
        sha256="poison",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )
    db.execute(
        "UPDATE memes SET analysis_attempts = ? WHERE id = ?",
        (modules.analysis.MAX_ANALYSIS_ATTEMPTS, meme.id),
    )
    db.commit()
    capped_meme = modules.repository.MemeRepository(db).get_full(meme.id)
    db.close()

    async def unexpected_call(*_args, **_kwargs):
        raise AssertionError("analyze_image must not run once the attempt cap is reached")

    monkeypatch.setattr(modules.analysis, "analyze_image", unexpected_call)
    await modules.analysis.analyze_and_store(capped_meme)

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    stored = repo.get_full(meme.id)
    assert stored.analysis_status == "error"
    assert stored.analysis_error == (
        f"Analysis abandoned after {modules.analysis.MAX_ANALYSIS_ATTEMPTS} attempts."
    )
    db.close()


@pytest.mark.anyio
async def test_manual_metadata_update_is_not_overwritten_by_late_analysis(monkeypatch, load_test_modules):
    """A manual update that completes before slow LLM analysis finishes takes precedence."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    raw, phash = image_bytes_with_phash(modules)
    meme = repo.create_meme(
        filename="manual-wins.png",
        mime_type="image/png",
        sha256="manual-wins",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )
    db.close()

    analysis_started = asyncio.Event()
    allow_analysis_to_finish = asyncio.Event()

    async def slow_analysis(*_args, **_kwargs):
        analysis_started.set()
        await allow_analysis_to_finish.wait()
        return {
            "description": "AI generated description",
            "why_funny": "AI explanation",
            "references": "AI references",
            "use_cases": "AI use cases",
            "tags": ["ai", "generated"],
        }

    monkeypatch.setattr(modules.analysis, "analyze_image", slow_analysis)

    task = asyncio.create_task(modules.analysis.analyze_and_store(meme))
    await analysis_started.wait()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    updated = repo.update_search_fields(
        meme.id,
        {
            "description": "User supplied description",
            "why_funny": "User supplied joke",
            "references": "User reference",
            "use_cases": "User use case",
            "tags": ["manual", "edited"],
        },
    )
    db.close()

    allow_analysis_to_finish.set()
    await task

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    stored = repo.get_full(meme.id)
    assert updated is not None
    assert stored.description == "User supplied description"
    assert stored.why_funny == "User supplied joke"
    assert stored.references == "User reference"
    assert stored.use_cases == "User use case"
    assert json.loads(stored.tags) == ["manual", "edited"]
    assert stored.analysis_status == "done"
    db.close()


def test_worker_build_worker_id_returns_hostname_prefix(load_test_modules):
    """build_worker_id includes the hostname and an 8-character hex suffix."""
    import socket
    modules = load_test_modules()
    worker_id = modules.worker.build_worker_id()
    hostname = socket.gethostname()
    assert worker_id.startswith(f"{hostname}-")
    assert len(worker_id) == len(hostname) + 9  # dash + 8 hex chars


@pytest.mark.anyio
async def test_worker_process_pending_batch_claims_and_analyzes_concurrently(load_test_modules, image_bytes):
    """process_pending_batch claims up to batch_size queued memes and stores each analysis."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    meme_ids = []
    for index, color in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255)]):
        raw = image_bytes(color=color)
        meme = repo.create_meme(
            filename=f"worker-{index}.png",
            mime_type="image/png",
            sha256=f"worker-hash-{index}",
            phash=modules.main.compute_image_phash(raw),
            image_data=raw,
            uploaded_at=datetime.now(UTC).isoformat(),
            analysis_status="pending",
        )
        meme_ids.append(meme.id)
    db.close()

    processed = await modules.worker.process_pending_batch(
        worker_id="unit-worker",
        stale_lock_seconds=900,
        batch_size=3,
    )
    assert processed == 3

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    for meme_id in meme_ids:
        stored = repo.get_full(meme_id)
        assert stored.analysis_status == "done"
        assert stored.description == "Distracted partner eye-roll meme."
        assert stored.analysis_locked_at is None
        assert stored.analysis_worker_id is None
        assert stored.analysis_attempts == 1
    db.close()

    empty_pass = await modules.worker.process_pending_batch(
        worker_id="unit-worker", stale_lock_seconds=900, batch_size=3
    )
    assert empty_pass == 0  # a follow-up pass over an already-drained queue claims nothing


@pytest.mark.anyio
async def test_run_worker_stops_when_stop_event_is_set(load_test_modules):
    """run_worker exits its idle poll promptly when stop_event is set."""
    modules = load_test_modules()
    modules.init_db.init_db()

    stop_event = asyncio.Event()

    async def _set_after_delay() -> None:
        await asyncio.sleep(0.05)
        stop_event.set()

    setter = asyncio.create_task(_set_after_delay())
    await modules.worker.run_worker(
        worker_id="stop-worker",
        poll_interval_seconds=5.0,
        stale_lock_seconds=900,
        stop_event=stop_event,
    )
    await setter
    assert stop_event.is_set()


@pytest.mark.anyio
async def test_run_worker_exits_immediately_when_stop_event_already_set(load_test_modules):
    """run_worker breaks before processing when stop_event is set before the first loop iteration."""
    modules = load_test_modules()
    modules.init_db.init_db()

    stop_event = asyncio.Event()
    stop_event.set()

    await modules.worker.run_worker(
        worker_id="pre-stopped",
        stale_lock_seconds=900,
        stop_event=stop_event,
    )


@pytest.mark.anyio
async def test_run_worker_drains_a_backlog_without_waiting_between_batches(monkeypatch, load_test_modules):
    """The worker waits only after an empty batch, so a large upload is not slowed by the poll interval."""
    modules = load_test_modules()
    worker = modules.worker
    stop_event = asyncio.Event()
    batches = [3, 3, 0, 0]
    events: list[str] = []

    async def fake_process(**_kwargs):
        claimed = batches.pop(0)
        events.append(f"batch {claimed}")
        if not batches:
            stop_event.set()
        return claimed

    async def fake_wait_for(awaitable, timeout):
        awaitable.close()
        events.append(f"wait {timeout}")
        if stop_event.is_set():
            return
        raise TimeoutError

    monkeypatch.setattr(worker, "process_pending_batch", fake_process)
    monkeypatch.setattr(worker, "asyncio", SimpleNamespace(wait_for=fake_wait_for))
    await worker.run_worker(worker_id="drain", poll_interval_seconds=7.0, stop_event=stop_event)

    assert events == ["batch 3", "batch 3", "batch 0", "wait 7.0", "batch 0", "wait 7.0"]


@pytest.mark.anyio
async def test_run_worker_without_stop_event_sleeps_between_empty_polls(monkeypatch, load_test_modules):
    """An idle worker sleeps for the poll interval instead of spinning, and closes its client on exit."""
    modules = load_test_modules()
    worker = modules.worker
    sleeps: list[float] = []
    closed: list[bool] = []

    async def fake_process(**_kwargs):
        return 0

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    async def fake_close_client():
        closed.append(True)

    monkeypatch.setattr(worker, "process_pending_batch", fake_process)
    monkeypatch.setattr(worker, "close_client", fake_close_client)
    monkeypatch.setattr(worker, "asyncio", SimpleNamespace(sleep=fake_sleep))
    with pytest.raises(asyncio.CancelledError):
        await worker.run_worker(worker_id="idle", poll_interval_seconds=7.0)

    assert sleeps == [7.0, 7.0]
    assert closed == [True]


@pytest.mark.anyio
async def test_run_worker_returns_after_single_poll_when_once_flag_set(monkeypatch, load_test_modules):
    """run_worker returns immediately after one process_pending_batch call when once=True."""
    modules = load_test_modules()
    modules.init_db.init_db()

    poll_count = {"value": 0}

    async def fake_process(*, worker_id, stale_lock_seconds, batch_size):
        poll_count["value"] += 1
        return 0

    monkeypatch.setattr(modules.worker, "process_pending_batch", fake_process)

    await modules.worker.run_worker(
        worker_id="once-worker",
        stale_lock_seconds=900,
        once=True,
    )

    assert poll_count["value"] == 1


def test_worker_parse_args_defaults_and_all_flags(load_test_modules):
    """parse_args returns expected defaults and correctly maps every CLI flag."""
    modules = load_test_modules()
    worker = modules.worker

    defaults = worker.parse_args([])
    assert defaults.once is False
    assert defaults.poll_interval == worker.DEFAULT_POLL_INTERVAL_SECONDS
    assert defaults.stale_lock_seconds == worker.DEFAULT_STALE_LOCK_SECONDS
    assert defaults.worker_id is None

    all_flags = worker.parse_args([
        "--once",
        "--poll-interval", "5.0",
        "--stale-lock-seconds", "60",
        "--worker-id", "custom-worker",
    ])
    assert all_flags.once is True
    assert all_flags.poll_interval == 5.0
    assert all_flags.stale_lock_seconds == 60
    assert all_flags.worker_id == "custom-worker"


@pytest.mark.anyio
async def test_worker_run_with_signals_passes_args_and_handles_sigterm(monkeypatch, load_test_modules):
    """_run_with_signals delegates to run_worker with parsed args and invokes stop_event on SIGTERM."""
    modules = load_test_modules()
    worker = modules.worker

    captured_kwargs: dict = {}
    signal_handlers: dict = {}

    async def fake_run_worker(**kwargs):
        captured_kwargs.update(kwargs)

    class FakeLoop:
        def add_signal_handler(self, sig, handler):
            signal_handlers[sig] = handler

    monkeypatch.setattr(worker, "run_worker", fake_run_worker)
    monkeypatch.setattr(
        worker,
        "asyncio",
        SimpleNamespace(Event=asyncio.Event, get_running_loop=lambda: FakeLoop()),
    )

    args = worker.parse_args(["--once", "--worker-id", "sigterm-worker"])
    await worker._run_with_signals(args)

    assert captured_kwargs["worker_id"] == "sigterm-worker"
    assert captured_kwargs["once"] is True
    stop_event = captured_kwargs["stop_event"]
    assert not stop_event.is_set()
    signal_handlers[signal.SIGTERM]()
    assert stop_event.is_set()


@pytest.mark.anyio
async def test_worker_run_with_signals_handles_no_signal_support(monkeypatch, load_test_modules):
    """_run_with_signals does not raise when add_signal_handler raises NotImplementedError."""
    modules = load_test_modules()
    worker = modules.worker

    async def fake_run_worker(**kwargs):
        pass

    class NoSignalLoop:
        def add_signal_handler(self, sig, handler):
            raise NotImplementedError

    monkeypatch.setattr(worker, "run_worker", fake_run_worker)
    monkeypatch.setattr(
        worker,
        "asyncio",
        SimpleNamespace(Event=asyncio.Event, get_running_loop=lambda: NoSignalLoop()),
    )

    args = worker.parse_args([])
    await worker._run_with_signals(args)


def test_worker_main_invokes_run_with_signals_and_handles_keyboard_interrupt(monkeypatch, load_test_modules):
    """main delegates to _run_with_signals via asyncio.run and catches KeyboardInterrupt."""
    modules = load_test_modules()
    worker = modules.worker

    captured_args: list = []

    async def fake_run_with_signals(args):
        captured_args.append(args)

    monkeypatch.setattr(worker, "_run_with_signals", fake_run_with_signals)

    worker.main(["--once", "--worker-id", "main-test"])
    assert len(captured_args) == 1
    assert captured_args[0].once is True
    assert captured_args[0].worker_id == "main-test"

    async def raise_keyboard_interrupt(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "_run_with_signals", raise_keyboard_interrupt)
    worker.main([])  # Should not raise


def test_update_search_fields_marks_errored_meme_as_done(load_test_modules):
    """Editing metadata on an errored meme sets analysis_status to done and clears the error.

    This is intentional: a manual metadata edit means the user is taking ownership of the
    content, so the meme is treated as fully indexed regardless of its previous LLM state.
    The done status also prevents analyze_and_store from overwriting the user's data if a
    background worker is still in flight.
    """
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    raw, phash = image_bytes_with_phash(modules)
    meme = repo.create_meme(
        filename="errored.png",
        mime_type="image/png",
        sha256="errored-hash",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="error",
        analysis_error="LLM features are unavailable because OPENAI_API_KEY is not configured.",
    )
    assert meme.analysis_status == "error"
    assert meme.analysis_error is not None

    updated = repo.update_search_fields(
        meme.id,
        {
            "description": "User-provided description",
            "why_funny": "User explanation",
            "references": "User refs",
            "use_cases": "User use cases",
            "tags": ["manual"],
        },
    )
    assert updated is not None
    assert updated.analysis_status == "done"
    assert updated.analysis_error is None
    assert updated.description == "User-provided description"
    db.close()


def test_llm_helpers_cover_validation_and_json_extraction(load_test_modules):
    """_normalise_analysis_payload and _extract_json handle valid, partial, and invalid inputs."""
    modules = load_test_modules(api_key="")
    llm = modules.llm

    with pytest.raises(llm.LLMUnavailableError):
        llm._get_client()

    assert llm._normalise_analysis_payload(
        {
            "description": "  dramatic stare  ",
            "why_funny": " relatable ",
            "references": " meme canon ",
            "use_cases": " reply ",
            "tags": [" wow ", "", 123, "wow", " 123 "],
        }
    ) == {
        "description": "dramatic stare",
        "why_funny": "relatable",
        "references": "meme canon",
        "use_cases": "reply",
        "tags": ["wow", "123"],
    }

    assert llm._normalise_analysis_payload({"tags": "not-a-list"})["tags"] == []

    with pytest.raises(ValueError):
        llm._normalise_analysis_payload("bad payload")

    assert llm._extract_json('prefix {"ok": true} suffix') == {"ok": True}
    assert llm._extract_json('noise [1, 2, 3] noise') == [1, 2, 3]

    with pytest.raises(ValueError):
        llm._extract_json("no structured output here")


@pytest.mark.anyio
async def test_get_client_caches_singleton_and_close_client_resets_it(monkeypatch, load_test_modules):
    """_get_client returns the same instance on repeated calls; close_client closes and resets it."""
    from importlib import reload as importlib_reload

    modules = load_test_modules()
    llm = modules.llm

    # load_test_modules patches _get_client to a lambda so tests don't hit the network.
    # Re-reload llm to restore the real implementation and reset _openai_client to None,
    # while keeping the env vars (already set by monkeypatch) in place.
    importlib_reload(llm)

    constructor_calls: list[object] = []

    class FakeClient:
        async def close(self) -> None:
            pass

    def fake_constructor(**_kwargs: object) -> FakeClient:
        instance = FakeClient()
        constructor_calls.append(instance)
        return instance

    monkeypatch.setattr(llm, "AsyncOpenAI", fake_constructor)

    c1 = llm._get_client()
    c2 = llm._get_client()
    assert len(constructor_calls) == 1, "AsyncOpenAI should be instantiated only once"
    assert c1 is c2, "_get_client should return the cached instance on the second call"

    await llm.close_client()
    assert llm._openai_client is None, "close_client should reset the singleton to None"

    await llm.close_client()
    assert len(constructor_calls) == 1, "close_client on a None singleton should be a no-op"


@pytest.mark.anyio
async def test_llm_completion_fallback_and_ranking_edge_cases(monkeypatch, load_test_modules):
    """_create_json_completion falls back to prompt-only JSON, and llm_rank skips malformed items."""
    modules = load_test_modules()
    llm = modules.llm

    class FakeBadRequestError(Exception):
        pass

    class FakeCompletions:
        def __init__(self):
            self.calls = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            if len(self.calls) == 1:
                raise FakeBadRequestError("json_schema rejected")
            return fake_response('{"value": 42}')

    fake_completions = FakeCompletions()
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=fake_completions))

    monkeypatch.setattr(llm, "BadRequestError", FakeBadRequestError)
    monkeypatch.setattr(llm, "_get_client", lambda: fake_client)

    parsed = await llm._create_json_completion(
        messages=[{"role": "user", "content": "hello"}],
        schema_name="demo",
        schema={"type": "object"},
        fallback_instructions="Return only JSON.",
    )
    assert parsed == {"value": 42}
    assert fake_completions.calls[1]["messages"][-1]["content"] == "Return only JSON."

    call_count = {"value": 0}

    async def fake_completion(*, messages, **_kwargs):
        call_count["value"] += 1
        if call_count["value"] == 1:
            return [
                {"id": 1, "score": "9.5", "reason": "great match"},
                {"score": 5, "reason": "missing id"},
                {"id": 2, "score": "oops", "reason": "bad score"},
            ]
        raise RuntimeError("provider timeout")

    monkeypatch.setattr(llm, "_create_json_completion", fake_completion)

    results = await llm.llm_rank(
        "dramatic",
        [
            {"id": idx, "filename": f"meme-{idx}.png", "tags": ["tag"]}
            for idx in range(1, 17)
        ],
    )
    assert results == [{"id": 1, "score": 9.5, "reason": "great match"}]


@pytest.mark.anyio
async def test_llm_rank_reads_results_wrapper_and_dedupes_ids(monkeypatch, load_test_modules):
    """llm_rank reads a {"results": [...]} object payload and keeps only the best score per id.

    A repeated id must not surface the same meme twice (nor collide on React keys)
    in AI search, so the higher score wins.
    """
    modules = load_test_modules()
    llm = modules.llm

    async def fake_completion(*, messages, **_kwargs):
        return {
            "results": [
                {"id": 1, "score": 3.0, "reason": "weak match"},
                {"id": 1, "score": 8.0, "reason": "strong match"},
                {"id": 2, "score": 5.0, "reason": "mid match"},
            ]
        }

    monkeypatch.setattr(llm, "_create_json_completion", fake_completion)

    results = await llm.llm_rank(
        "dramatic",
        [{"id": 1, "filename": "a.png"}, {"id": 2, "filename": "b.png"}],
    )
    assert results == [
        {"id": 1, "score": 8.0, "reason": "strong match"},
        {"id": 2, "score": 5.0, "reason": "mid match"},
    ]
