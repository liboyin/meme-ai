import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import get_settings
from .models import parse_tags

SNAPSHOT_NAME = "memes.db"
METADATA_NAME = "metadata.json"

# init_db adds none of these columns to an older database, so the export can read one without a migration.
_METADATA_COLUMNS = (
    'id, filename, mime_type, sha256, phash, uploaded_at,'
    ' description, why_funny, "references", use_cases, tags,'
    ' analysis_status, analysis_error'
)


def _copy_database(source_path: Path, target: sqlite3.Connection) -> None:
    """Copy a database that may be in use into an open, empty one.

    The source is opened read-only, so a wrong path fails instead of creating an empty database.
    """
    with closing(sqlite3.connect(f"{source_path.resolve().as_uri()}?mode=ro", uri=True)) as source:
        source.backup(target)


def _write_synced(path: Path, data: bytes) -> None:
    """Write a file and wait until the disk holds it, so that a failed write raises an error.

    ``os.sync`` would not do, because it reports no error.
    """
    with path.open("wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def _sync_folder(folder: Path) -> None:
    """Wait until the disk holds the names of the files in a folder."""
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _export_image(row: sqlite3.Row, folder: Path) -> dict[str, Any]:
    """Write the image of one row, and return its metadata entry.

    The file is named after the ID, because filenames can repeat and come from an untrusted upload.
    """
    entry = dict(row)
    image_data = entry.pop("image_data")
    image = f"images/{entry['id']}.{entry['mime_type'].removeprefix('image/')}"
    _write_synced(folder / image, image_data)
    return {"image": image, **entry, "tags": parse_tags(entry["tags"])}


def export_library(db_path: Path, folder: Path) -> int:
    """Export every image, its metadata, and a snapshot of the database to a new folder.

    The images and the metadata come from the snapshot, so all parts show the same moment while the app
    keeps running. The metadata file is written last, so a folder without it is an incomplete export.

    Args:
        db_path: The SQLite database to export. It is never changed.
        folder: The folder to create. Its parent must exist.

    Returns:
        The number of exported memes.

    Raises:
        FileExistsError: If the folder already exists.
        FileNotFoundError: If the parent of the folder does not exist.
        sqlite3.Error: If the database cannot be read.
    """
    folder.mkdir()
    (folder / "images").mkdir()
    with closing(sqlite3.connect(folder / SNAPSHOT_NAME)) as snapshot:
        snapshot.row_factory = sqlite3.Row
        _copy_database(db_path, snapshot)
        rows = snapshot.execute(f"SELECT {_METADATA_COLUMNS}, image_data FROM memes ORDER BY id")
        memes = [_export_image(row, folder) for row in rows]

    metadata = {"exported_at": datetime.now(UTC).isoformat(), "memes": memes}
    partial = folder / f"{METADATA_NAME}.partial"
    _write_synced(partial, json.dumps(metadata, ensure_ascii=False, indent=2).encode())
    # Everything must reach the disk before the name that marks the export as complete. SQLite has already
    # synced the snapshot.
    _sync_folder(folder / "images")
    _sync_folder(folder)
    partial.rename(folder / METADATA_NAME)
    # A crash after the success message must not lose the new names of the file and of the folder.
    _sync_folder(folder)
    _sync_folder(folder.parent)
    return len(memes)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the command-line arguments of the export.

    Args:
        argv: Optional argument sequence. Defaults to ``sys.argv`` when omitted.

    Returns:
        Parsed command-line namespace.
    """
    parser = argparse.ArgumentParser(
        description="Export every meme, its metadata, and a snapshot of the database at DB_PATH."
    )
    parser.add_argument("folder", type=Path, help="Folder to create. It must not exist yet, but its parent must.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    """Run the export CLI entrypoint, and exit with status 1 if the export fails.

    Args:
        argv: Optional argument sequence. Defaults to ``sys.argv`` when omitted.
    """
    folder = parse_args(argv).folder
    db_path = Path(get_settings().db_path)
    try:
        count = export_library(db_path, folder)
    except (FileExistsError, FileNotFoundError) as exc:
        sys.exit(f"Export failed: {exc}. Name a new folder inside an existing one.")
    except (OSError, sqlite3.Error) as exc:
        sys.exit(f"Export failed: {exc} (database: {db_path}). {folder} is incomplete, so delete it.")
    print(f"Exported {count} memes from {db_path} to {folder}.")


if __name__ == "__main__":
    main()
