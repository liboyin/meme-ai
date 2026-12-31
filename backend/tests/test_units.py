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
from PIL import Image


def image_bytes_with_phash(modules, format_name="PNG", color=(255, 0, 0)):
    """Return raw image bytes and their perceptual hash for use in repository tests."""
    image = Image.new("RGB", (32, 24), color)
    buffer = BytesIO()
    image.save(buffer, format=format_name)
    raw = buffer.getvalue()
    return raw, modules.main.compute_image_phash(image)


def fake_response(content):
    """Wrap *content* in a minimal OpenAI ChatCompletion-shaped object."""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def encode_image(format_name, *frames, **options):
    """Return the bytes of a real image file, which is animated if it has several frames."""
    buffer = BytesIO()
    several = {"save_all": True, "append_images": frames[1:]} if len(frames) > 1 else {}
    frames[0].save(buffer, format=format_name, **several, **options)
    return buffer.getvalue()


def png_chunk(kind, body):
    """Return one chunk of a PNG file, with a correct checksum."""
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


# The noise keeps the compressed pixels long enough to damage them in the middle.
PICTURE = Image.effect_noise((96, 64), 60).convert("RGB")
FRAMES = (PICTURE, PICTURE.rotate(180))
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_settings_ignore_the_dotenv_file_under_test(monkeypatch, tmp_path, load_test_modules):
    """No test may read the developer's .env, because it holds a real API key."""
    config = load_test_modules().config
    (tmp_path / ".env").write_text("OPENAI_MODEL=from-dotenv\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_MODEL")

    assert config.Settings().openai_model == config.Settings.model_fields["openai_model"].default


def test_decode_upload_rejects_an_oversized_file(load_test_modules):
    """The size limit protects memory, so even a valid image over it is refused as too large."""
    main = load_test_modules().main
    at_limit = encode_image("PNG", PICTURE).ljust(main.MAX_FILE_BYTES, b"\0")

    assert main.decode_upload(filename="limit.png", data=at_limit)[0] == "image/png"
    with pytest.raises(HTTPException) as rejected:
        main.decode_upload(filename="huge.png", data=at_limit + b"\0")
    assert (rejected.value.status_code, rejected.value.detail) == (413, "File too large: huge.png")


@pytest.mark.parametrize(
    ("format_name", "mime_type"), [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")]
)
def test_decode_upload_returns_the_detected_type_and_the_decoded_image(format_name, mime_type, load_test_modules):
    """The stored type comes from the bytes, because a client can declare a wrong one."""
    detected, image = load_test_modules().main.decode_upload(
        filename="misnamed.bin", data=encode_image(format_name, PICTURE)
    )

    assert detected == mime_type
    assert image.size == PICTURE.size


@pytest.mark.parametrize("format_name", ["GIF", "BMP", "TIFF", "MPO"])
def test_decode_upload_rejects_other_formats(format_name, load_test_modules):
    """Only PNG, JPEG, and WEBP are allowed. Pillow's JPEG parser also opens MPO, which holds several pictures."""
    main = load_test_modules().main
    data = encode_image(format_name, *(FRAMES if format_name == "MPO" else FRAMES[:1]))

    with pytest.raises(HTTPException) as rejected:
        main.decode_upload(filename="other.png", data=data)
    assert (rejected.value.status_code, rejected.value.detail) == (415, "Unsupported file type: other.png")


def test_decode_upload_keeps_untrusted_data_from_other_parsers(monkeypatch, load_test_modules):
    """Each parser of Pillow is a target for a crafted file, so a rejected format must not reach its own."""
    main = load_test_modules().main
    Image.init()
    parsed = []

    def record(*args):
        parsed.append(args)
        raise SyntaxError("not opened")

    monkeypatch.setitem(Image.OPEN, "GIF", (record, Image.OPEN["GIF"][1]))
    with pytest.raises(HTTPException):
        main.decode_upload(filename="other.gif", data=encode_image("GIF", PICTURE))
    assert parsed == []


@pytest.mark.parametrize("format_name", ["PNG", "WEBP"])
def test_decode_upload_rejects_animation(format_name, load_test_modules):
    """An allowed format can still hold an animation, and its message must name the real reason."""
    with pytest.raises(HTTPException) as rejected:
        load_test_modules().main.decode_upload(filename="moving", data=encode_image(format_name, *FRAMES))
    assert (rejected.value.status_code, rejected.value.detail) == (415, "Animated images are not supported: moving")


def test_decode_upload_rejects_a_decompression_bomb(load_test_modules):
    """A small file can claim a huge image, which must be refused before its pixels fill the memory."""
    main = load_test_modules().main
    # A complete black image of 400 megapixels with 1 bit per pixel. Only the pixel limit can reject it.
    side = 20_000
    header = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    pixels = zlib.compress(bytes((1 + side // 8) * side))
    bomb = PNG_SIGNATURE + png_chunk(b"IHDR", header) + png_chunk(b"IDAT", pixels) + png_chunk(b"IEND", b"")
    assert len(bomb) < main.MAX_FILE_BYTES

    with pytest.raises(HTTPException) as rejected:
        main.decode_upload(filename="bomb.png", data=bomb)
    assert rejected.value.status_code == 415


def damaged_images():
    """Return damaged files for which Pillow raises different errors, in different steps."""
    png, jpeg, webp = (encode_image(format_name, PICTURE) for format_name in ("PNG", "JPEG", "WEBP"))
    half = len(png) // 2
    return {
        "png cut off": png[:half],
        "png with changed pixels": png[:half] + bytes([png[half] ^ 1]) + png[half + 1 :],
        # The last 12 bytes are the IEND chunk. The checksum of the pixels comes before it, and only verify() reads it.
        "png with a wrong checksum": png[:-13] + bytes([png[-13] ^ 1]) + png[-12:],
        "png with a short header": PNG_SIGNATURE + png_chunk(b"IHDR", b"\0" * 5),
        "png without pixels": PNG_SIGNATURE + png[8:33] + png_chunk(b"IEND", b""),
        "jpeg cut off": jpeg[: len(jpeg) // 2],
        "webp cut off": webp[: len(webp) // 2],
        "empty": b"",
    }


@pytest.mark.parametrize("damage", damaged_images())
def test_decode_upload_rejects_a_damaged_image(damage, load_test_modules):
    """An error that escapes here becomes a 500 response, and it loses the rest of a batch."""
    with pytest.raises(HTTPException) as rejected:
        load_test_modules().main.decode_upload(filename="damaged", data=damaged_images()[damage])
    assert (rejected.value.status_code, rejected.value.detail) == (415, "Unsupported file type: damaged")


def test_generate_thumbnail_downsizes_to_webp_preserving_aspect_and_alpha(load_test_modules):
    """generate_thumbnail returns a WEBP scaled into the max box, keeping aspect ratio and alpha."""
    main = load_test_modules().main

    wide_thumb = main.generate_thumbnail(Image.new("RGB", (1000, 500), (10, 20, 30)))
    with Image.open(BytesIO(wide_thumb)) as thumb:
        assert thumb.format == "WEBP"
        # 1000x500 scaled so the longest side is THUMBNAIL_MAX_SIZE keeps the 2:1 ratio.
        assert thumb.size == (main.THUMBNAIL_MAX_SIZE, main.THUMBNAIL_MAX_SIZE // 2)

    transparent_thumb = main.generate_thumbnail(Image.new("RGBA", (400, 400), (10, 20, 30, 128)))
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


@pytest.fixture
def seeded_repository(load_test_modules):
    """Yield a repository with an analysed meme, whose ID is 1, and a pending meme, whose ID is 2."""
    modules = load_test_modules()
    modules.init_db.init_db()
    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    repo.create_meme(
        filename="done.png",
        mime_type="image/png",
        sha256="abc123",
        phash="0",
        image_data=b"done",
        uploaded_at="2026-01-01T00:00:00+00:00",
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
        phash="0",
        image_data=b"pending",
        uploaded_at="2026-01-02T00:00:00+00:00",
        analysis_status="pending",
    )
    yield repo
    db.close()


def test_repository_ignores_changes_to_an_unknown_meme(seeded_repository):
    """A late result for a deleted meme must neither fail nor touch another meme."""
    before = seeded_repository.list_memes(page=1, page_size=10)

    assert seeded_repository.delete(99999) is False
    seeded_repository.update_analysis(99999, {"description": "ignored"}, "done")
    seeded_repository.set_error(99999, "ignored")

    assert seeded_repository.list_memes(page=1, page_size=10) == before


def test_repository_metadata_queries_return_the_stored_fields(seeded_repository):
    """The API schemas rely on raw JSON tags and on a rank that only a search fills in."""
    metadata = seeded_repository.get_metadata(1)
    assert metadata.filename == "done.png"
    assert metadata.references == "internet culture"
    # tags stay the raw stored JSON string in the data layer; the schema parses them.
    assert metadata.tags == json.dumps(["wow", "test"])
    assert metadata.rank is None

    listed_items, total = seeded_repository.list_memes(page=1, page_size=10)
    assert total == 2
    assert [item.id for item in listed_items] == [2, 1]
    assert listed_items[1].references == "internet culture"

    assert seeded_repository.pending_statuses() == [{"id": 2, "analysis_status": "pending"}]


def test_repository_search_ranks_analysed_memes(seeded_repository):
    """A search matches word prefixes once each, and it reads no word from punctuation."""
    assert seeded_repository._build_fts_query("wow wow test") == "wow* OR test*"
    assert seeded_repository.search_fts("!!!") == []

    found = seeded_repository.search_fts("wow", limit=1)[0]
    assert found.id == 1
    assert found.references == "internet culture"
    # search populates the BM25 relevance rank; metadata queries leave it None.
    assert found.rank is not None
    assert [item.id for item in seeded_repository.search_fts("done")] == [1]


def test_repository_get_thumbnail_prefers_thumbnail_and_falls_back(load_test_modules, image_bytes):
    """get_thumbnail serves the stored WEBP when present and the original bytes for legacy rows."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    raw, phash = image_bytes_with_phash(modules)

    with_thumb_id = repo.create_meme(
        filename="thumbed.png",
        mime_type="image/png",
        sha256="thumbed",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="done",
        thumbnail_data=b"webp-thumbnail-bytes",
    )
    legacy_id = repo.create_meme(
        filename="legacy.png",
        mime_type="image/png",
        sha256="legacy",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="done",
    )

    assert repo.get_thumbnail(with_thumb_id) == (b"webp-thumbnail-bytes", "image/webp", "thumbed")
    assert repo.get_thumbnail(legacy_id) == (raw, "image/png", "legacy")
    assert repo.get_thumbnail(999999) is None
    db.close()


def test_repository_get_thumbnail_handles_a_delete_between_its_reads(load_test_modules):
    """A legacy meme deleted between the two thumbnail queries reads as missing, not as a crash."""
    modules = load_test_modules()
    modules.init_db.init_db()

    db = modules.database.SessionLocal()
    raw, phash = image_bytes_with_phash(modules)
    meme_id = modules.repository.MemeRepository(db).create_meme(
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
                assert modules.repository.MemeRepository(other).delete(meme_id)
                other.close()
            return db.execute(sql, params)

    assert modules.repository.MemeRepository(DeletingConnection()).get_thumbnail(meme_id) is None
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
    listed, total = repo.list_memes(page=1, page_size=10)
    assert total == 1
    assert repo.get_full(listed[0].id).image_data == first_bytes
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
    meme_id = repo.create_meme(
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
    assert reclaimed.id == meme_id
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


def test_production_connections_wait_for_the_disk(load_test_modules, tmp_path):
    """The fixture turns the disk waits off, so only this test sees the settings that protect the library."""
    configure_connection = load_test_modules().database._configure_connection.__wrapped__
    db = configure_connection(sqlite3.connect(tmp_path / "production.db"))
    settings = {
        name: db.execute(f"PRAGMA {name}").fetchone()[0]
        for name in ("journal_mode", "busy_timeout", "foreign_keys", "synchronous")
    }
    db.close()

    # The value 2 is FULL, the default of SQLite.
    assert settings == {"journal_mode": "wal", "busy_timeout": 5000, "foreign_keys": 1, "synchronous": 2}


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
    meme_id = repo.create_meme(
        filename="broken.png",
        mime_type="image/png",
        sha256="oops",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )
    meme = repo.get_full(meme_id)
    db.close()

    async def boom(*_args, **_kwargs):
        raise RuntimeError("analysis crashed")

    monkeypatch.setattr(modules.analysis, "analyze_image", boom)
    await modules.analysis.analyze_and_store(meme)

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    stored = repo.get_full(meme_id)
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
    meme_id = repo.create_meme(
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
        (modules.analysis.MAX_ANALYSIS_ATTEMPTS, meme_id),
    )
    db.commit()
    capped_meme = modules.repository.MemeRepository(db).get_full(meme_id)
    db.close()

    async def unexpected_call(*_args, **_kwargs):
        raise AssertionError("analyze_image must not run once the attempt cap is reached")

    monkeypatch.setattr(modules.analysis, "analyze_image", unexpected_call)
    await modules.analysis.analyze_and_store(capped_meme)

    db = modules.database.SessionLocal()
    repo = modules.repository.MemeRepository(db)
    stored = repo.get_full(meme_id)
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
    meme_id = repo.create_meme(
        filename="manual-wins.png",
        mime_type="image/png",
        sha256="manual-wins",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )
    meme = repo.get_full(meme_id)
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
        meme_id,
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
    stored = repo.get_full(meme_id)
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
        meme_id = repo.create_meme(
            filename=f"worker-{index}.png",
            mime_type="image/png",
            sha256=f"worker-hash-{index}",
            phash="0",
            image_data=raw,
            uploaded_at=datetime.now(UTC).isoformat(),
            analysis_status="pending",
        )
        meme_ids.append(meme_id)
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
    meme_id = repo.create_meme(
        filename="errored.png",
        mime_type="image/png",
        sha256="errored-hash",
        phash=phash,
        image_data=raw,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="error",
        analysis_error="LLM features are unavailable because OPENAI_API_KEY is not configured.",
    )
    errored = repo.get_metadata(meme_id)
    assert errored.analysis_status == "error"
    assert errored.analysis_error is not None

    updated = repo.update_search_fields(
        meme_id,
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


def test_get_client_requires_an_api_key(load_test_modules):
    """Without a key, the LLM features must report that they are unavailable instead of calling a provider."""
    llm = load_test_modules(api_key="").llm

    with pytest.raises(llm.LLMUnavailableError):
        llm._get_client()


def test_normalise_analysis_payload_cleans_text_and_tags(load_test_modules):
    """The LLM output is untrusted, and a repeated tag would give React two equal keys."""
    llm = load_test_modules().llm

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


def test_extract_json_finds_json_inside_text(load_test_modules):
    """A provider without structured output often wraps its JSON in prose."""
    llm = load_test_modules().llm

    assert llm._extract_json('prefix {"ok": true} suffix') == {"ok": True}
    assert llm._extract_json("noise [1, 2, 3] noise") == [1, 2, 3]
    with pytest.raises(ValueError):
        llm._extract_json("no structured output here")


@pytest.mark.anyio
async def test_get_client_caches_singleton_and_close_client_resets_it(monkeypatch, load_test_modules):
    """_get_client returns the same instance on repeated calls; close_client closes and resets it."""
    # With a key, load_test_modules replaces _get_client. The key is set afterwards, so the real one stays.
    modules = load_test_modules(api_key="")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    modules.config.get_settings.cache_clear()
    llm = modules.llm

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
async def test_create_json_completion_falls_back_to_prompt_only_json(monkeypatch, load_test_modules):
    """A provider that rejects json_schema still works, because the request is repeated with instructions."""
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


CANDIDATES = [{"id": idx, "filename": f"meme-{idx}.png", "tags": ["tag"]} for idx in range(1, 17)]


def fake_ranking_replies(monkeypatch, llm, *replies):
    """Answer the ranking request of each chunk with the next reply, or raise it if it is an exception."""
    remaining = list(replies)

    async def fake_completion(**_kwargs):
        reply = remaining.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(llm, "_create_json_completion", fake_completion)


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [RuntimeError("provider timeout"), None, 42, {"error": "overloaded"}, []])
async def test_llm_rank_keeps_the_other_chunks_if_one_fails(failure, monkeypatch, load_test_modules):
    """One failed request must not cost the user the memes that the other requests ranked."""
    llm = load_test_modules().llm
    ranking = {"id": 16, "score": 9.5, "reason": "great match"}
    fake_ranking_replies(monkeypatch, llm, failure, [ranking])

    assert await llm.llm_rank("dramatic", CANDIDATES) == [ranking]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("401 unauthorized"),
        None,
        42,
        {"error": "overloaded"},
        [],
        [None],
        [{"id": 999, "score": 9, "reason": "invented"}],
        [{"id": 1, "score": True}, {"id": 16, "score": 100}],
    ],
)
async def test_llm_rank_raises_if_no_candidate_is_ranked(failure, monkeypatch, load_test_modules):
    """An empty result would tell the user that no meme matches, although the provider failed."""
    llm = load_test_modules().llm
    fake_ranking_replies(monkeypatch, llm, failure, failure)

    with pytest.raises(llm.LLMRankingError):
        await llm.llm_rank("dramatic", CANDIDATES)


@pytest.mark.anyio
async def test_llm_rank_passes_on_a_missing_api_key(load_test_modules):
    """A missing key has its own response, so it must not look like a failure of the provider."""
    llm = load_test_modules(api_key="").llm

    with pytest.raises(llm.LLMUnavailableError):
        await llm.llm_rank("dramatic", CANDIDATES)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "malformed",
    [
        None,
        "text",
        ["id", "score"],
        {"score": 5},
        {"id": 2},
        {"id": 2, "score": "oops"},
        {"id": 2, "score": None},
        {"id": float("inf"), "score": 5},
        {"id": 2.5, "score": 5},
        {"id": True, "score": 5},
        {"id": 2, "score": float("nan")},
        {"id": 2, "score": float("inf")},
        {"id": 2, "score": True},
        {"id": 2, "score": 100},
        {"id": 2, "score": -1},
        {"id": 999, "score": 10},
    ],
    ids=repr,
)
async def test_llm_rank_skips_only_the_malformed_item(malformed, monkeypatch, load_test_modules):
    """One bad item must not discard the good rankings beside it, nor reach the order of the results."""
    llm = load_test_modules().llm
    fake_ranking_replies(
        monkeypatch, llm, [{"id": 1, "score": "3"}, malformed, {"id": 3, "score": 8, "reason": " good "}]
    )

    assert await llm.llm_rank("dramatic", CANDIDATES[:3]) == [
        {"id": 3, "score": 8.0, "reason": "good"},
        {"id": 1, "score": 3.0, "reason": ""},
    ]


@pytest.mark.anyio
async def test_llm_rank_ignores_a_candidate_of_another_request(monkeypatch, load_test_modules):
    """The LLM never saw that meme's text, so its guess must not replace the real ranking."""
    llm = load_test_modules().llm
    real = {"id": 1, "score": 4.0, "reason": "real"}
    fake_ranking_replies(monkeypatch, llm, [real], [{"id": 1, "score": 10, "reason": "guess"}])

    assert await llm.llm_rank("dramatic", CANDIDATES) == [real]


@pytest.mark.anyio
@pytest.mark.parametrize("score", [0, 10])
async def test_llm_rank_accepts_both_ends_of_the_scale(score, monkeypatch, load_test_modules):
    """The prompt offers 0 to 10, so a meme with either score must stay in the results."""
    llm = load_test_modules().llm
    fake_ranking_replies(monkeypatch, llm, [{"id": 1, "score": score, "reason": "r"}])

    assert await llm.llm_rank("dramatic", CANDIDATES[:1]) == [{"id": 1, "score": float(score), "reason": "r"}]


@pytest.mark.anyio
async def test_llm_rank_returns_only_text_that_a_response_can_encode(monkeypatch, load_test_modules):
    """An emoji that the LLM cut in half must not turn the whole search into a 500 response."""
    llm = load_test_modules().llm
    fake_ranking_replies(monkeypatch, llm, json.loads(r'[{"id": 1, "score": 5, "reason": "cut \ud83d emoji 🎭"}]'))

    assert await llm.llm_rank("dramatic", CANDIDATES[:1]) == [{"id": 1, "score": 5.0, "reason": "cut ? emoji 🎭"}]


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
