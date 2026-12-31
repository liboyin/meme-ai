"""Tests of the export command, which is the only backup of the library."""

import hashlib
import json
import os
import runpy
import sqlite3
import sys
from contextlib import closing

import pytest

UNFINISHED_UPLOAD = (
    "INSERT INTO memes (filename, mime_type, sha256, phash, image_data, uploaded_at)"
    " VALUES ('unfinished.png', 'image/png', 'x', '0', x'00', '')"
)


@pytest.fixture
def library(load_test_modules):
    """Return the backend modules with an initialised, empty library."""
    modules = load_test_modules()
    modules.init_db.init_db()
    return modules


def add_meme(modules, image_data, **fields):
    """Store one meme in the library, and return its ID."""
    values = {
        "filename": "meme.png",
        "mime_type": "image/png",
        "sha256": hashlib.sha256(image_data).hexdigest(),
        "phash": "0123456789abcdef",
        "image_data": image_data,
        "uploaded_at": "2026-12-31T00:00:00+00:00",
        "thumbnail_data": b"thumbnail",
        **fields,
    }
    with closing(modules.database.SessionLocal()) as db:
        return modules.repository.MemeRepository(db).create_meme(**values).id


def dump_library(modules):
    """Return every stored value of the library, to show that it did not change."""
    with closing(modules.database.SessionLocal()) as db:
        return [tuple(row) for row in db.execute("SELECT * FROM memes ORDER BY id")]


def read_metadata(folder):
    """Return the exported metadata of every meme."""
    return json.loads((folder / "metadata.json").read_text(encoding="utf-8"))["memes"]


def test_export_holds_every_image_and_field(library, image_bytes, tmp_path, capsys):
    """The export is the user's backup, so each image and each metadata field must match the library."""
    first = image_bytes()
    second = image_bytes("WEBP", (0, 255, 0))
    analysed = {
        "description": "說明 🎭",
        "why_funny": "Line one\nline two",
        "references": "A film",
        "use_cases": "Mondays",
    }
    first_id = add_meme(library, first, filename="../same.png", tags='["反應", "b"]', analysis_status="done", **analysed)
    second_id = add_meme(library, second, filename="../same.png", mime_type="image/webp")
    before = dump_library(library)
    folder = tmp_path / "backup"

    library.export.main([str(folder)])

    common = {
        "filename": "../same.png",
        "phash": "0123456789abcdef",
        "uploaded_at": "2026-12-31T00:00:00+00:00",
        "analysis_error": None,
    }
    assert read_metadata(folder) == [
        {
            "image": f"images/{first_id}.png",
            "id": first_id,
            "mime_type": "image/png",
            "sha256": hashlib.sha256(first).hexdigest(),
            "tags": ["反應", "b"],
            "analysis_status": "done",
            **analysed,
            **common,
        },
        {
            "image": f"images/{second_id}.webp",
            "id": second_id,
            "mime_type": "image/webp",
            "sha256": hashlib.sha256(second).hexdigest(),
            "tags": [],
            "analysis_status": "pending",
            **dict.fromkeys(analysed),
            **common,
        },
    ]
    for entry in read_metadata(folder):
        assert hashlib.sha256((folder / entry["image"]).read_bytes()).hexdigest() == entry["sha256"]
    assert sorted(path.name for path in folder.iterdir()) == ["images", "memes.db", "metadata.json"]
    assert len(list((folder / "images").iterdir())) == 2
    assert dump_library(library) == before
    assert "Exported 2 memes" in capsys.readouterr().out


def test_export_runs_as_a_module(library, image_bytes, monkeypatch, tmp_path):
    """README tells the user to run python -m backend.app.export, so that command must do the export."""
    add_meme(library, image_bytes())
    monkeypatch.setattr(sys, "argv", ["export", str(tmp_path / "backup")])
    monkeypatch.delitem(sys.modules, "backend.app.export")

    runpy.run_module("backend.app.export", run_name="__main__")

    assert len(read_metadata(tmp_path / "backup")) == 1


def test_export_snapshot_restores_the_library(library, image_bytes, monkeypatch, tmp_path):
    """The snapshot is the way to restore, so the app must run on it with every row and the search index."""
    add_meme(library, image_bytes(), description="dramatic squirrel", analysis_status="done")
    before = dump_library(library)
    library.export.export_library(tmp_path / "memes.db", tmp_path / "backup")

    monkeypatch.setenv("DB_PATH", str(tmp_path / "backup" / "memes.db"))
    library.config.get_settings.cache_clear()
    library.init_db.init_db()

    assert dump_library(library) == before
    with closing(library.database.SessionLocal()) as db:
        assert len(library.repository.MemeRepository(db).search_fts("squirrel")) == 1


def test_export_shows_one_moment_while_the_app_writes(library, image_bytes, monkeypatch, tmp_path):
    """The app keeps running, so a delete or an unfinished upload must not make the export inconsistent."""
    kept = add_meme(library, image_bytes())
    copy_database = library.export._copy_database

    def copy_then_delete(source_path, target):
        with closing(library.database.SessionLocal()) as writer:
            writer.execute(UNFINISHED_UPLOAD)
            copy_database(source_path, target)
            writer.rollback()
            assert library.repository.MemeRepository(writer).delete(kept)

    monkeypatch.setattr(library.export, "_copy_database", copy_then_delete)

    assert library.export.export_library(tmp_path / "memes.db", tmp_path / "backup") == 1

    assert dump_library(library) == []
    assert [entry["id"] for entry in read_metadata(tmp_path / "backup")] == [kept]
    assert (tmp_path / "backup" / "images" / f"{kept}.png").read_bytes() == image_bytes()


@pytest.mark.parametrize("failing_sync", ["1.png", "2.png", "metadata.json.partial", "images", "backup"])
def test_failed_export_has_no_metadata_file(failing_sync, library, image_bytes, monkeypatch, tmp_path):
    """A user who trusts half a backup loses memes, so any failed write must leave the export unmarked."""
    add_meme(library, image_bytes())
    add_meme(library, image_bytes(color=(0, 0, 255)))
    folder = tmp_path / "backup"
    sync = os.fsync

    def fail_for_one_path(descriptor):
        if os.path.basename(os.readlink(f"/proc/self/fd/{descriptor}")) == failing_sync:
            raise OSError("Input/output error")
        sync(descriptor)

    monkeypatch.setattr(os, "fsync", fail_for_one_path)

    with pytest.raises(SystemExit) as error:
        library.export.main([str(folder)])

    assert "Input/output error" in str(error.value)
    assert f"{folder} is incomplete" in str(error.value)
    assert (folder / "images" / "1.png").exists()
    assert not (folder / "metadata.json").exists()


def test_export_syncs_every_new_name(library, monkeypatch, tmp_path):
    """A crash right after a success must not lose the backup or make it look incomplete."""
    folder = tmp_path / "backup"
    synced = []
    monkeypatch.setattr(
        library.export, "_sync_folder", lambda path: synced.append((path, (folder / "metadata.json").exists()))
    )

    library.export.export_library(tmp_path / "memes.db", folder)

    assert synced == [(folder / "images", False), (folder, False), (folder, True), (tmp_path, True)]


def test_export_refuses_an_existing_folder(library, image_bytes, tmp_path):
    """An earlier backup may be the only good one, so a new export never writes into it."""
    add_meme(library, image_bytes())
    folder = tmp_path / "backup"
    folder.mkdir()
    (folder / "metadata.json").write_text("earlier")

    with pytest.raises(SystemExit, match="File exists"):
        library.export.main([str(folder)])

    assert [path.name for path in folder.iterdir()] == ["metadata.json"]
    assert (folder / "metadata.json").read_text() == "earlier"


def test_export_refuses_a_folder_without_a_parent(library, tmp_path):
    """The message must name the real problem, because no export exists that the user could delete."""
    with pytest.raises(SystemExit, match="No such file or directory.*Name a new folder inside an existing one"):
        library.export.main([str(tmp_path / "missing" / "backup")])

    assert not (tmp_path / "missing").exists()


def test_export_reports_a_missing_database(load_test_modules, tmp_path):
    """A wrong DB_PATH must fail, because an empty backup would look like a success."""
    modules = load_test_modules()

    with pytest.raises(SystemExit, match="unable to open database file"):
        modules.export.main([str(tmp_path / "backup")])

    assert not (tmp_path / "memes.db").exists()


def test_export_reads_an_older_database_without_migrating_it(load_test_modules, tmp_path):
    """A user backs up before an upgrade, so the export must accept the old schema and leave it alone."""
    modules = load_test_modules()
    legacy = tmp_path / "legacy.db"
    schema = (
        "CREATE TABLE memes (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL,"
        " mime_type TEXT NOT NULL, sha256 TEXT NOT NULL, phash TEXT NOT NULL, image_data BLOB NOT NULL,"
        ' uploaded_at TEXT NOT NULL, description TEXT, why_funny TEXT, "references" TEXT, use_cases TEXT,'
        " tags TEXT, analysis_status TEXT NOT NULL DEFAULT 'pending', analysis_error TEXT)"
    )
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute(schema)
        db.execute(
            "INSERT INTO memes (filename, mime_type, sha256, phash, image_data, uploaded_at)"
            " VALUES ('old.jpg', 'image/jpeg', 'abc', '0', x'01', '2025-01-01')"
        )

    assert modules.export.export_library(legacy, tmp_path / "backup") == 1

    assert (tmp_path / "backup" / "images" / "1.jpeg").read_bytes() == b"\x01"
    with closing(sqlite3.connect(legacy)) as db:
        assert db.execute("SELECT sql FROM sqlite_master WHERE name = 'memes'").fetchone() == (schema,)
