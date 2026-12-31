"""Tests of the backup and restore commands in README.md, which the user copies into a shell."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[2]

# This stand-in for Docker runs the scripts of the containers on the host. It accepts only the commands that README
# uses, and it logs each service command. The path of the volume becomes a path that the test owns. A mount of a host
# file is not among the commands: the container has another user, who cannot read a private file of the host.
DOCKER = """\
import os, subprocess, sys

def run_in_container(options, script, **extra):
    env = {"PATH": os.environ["CONTAINER_PATH"], "TMPDIR": os.environ["CONTAINER_TMPDIR"], **extra}
    # The container does not share the file size limit of the host.
    script = "ulimit -S -f unlimited\\n" + script
    return subprocess.run(["sh", options, script], env=env, cwd=env["TMPDIR"]).returncode

def log(command):
    with open(os.environ["DOCKER_LOG"], "a") as file:
        file.write(command + "\\n")
    return int(command == os.environ["FAILING_COMMAND"])

match sys.argv[1:]:
    case ["compose", "exec", "-T", "backend", "sh", options, script]:
        settings = {"DB_PATH": os.environ["CONTAINER_DB_PATH"], "PYTHONPATH": os.environ["CONTAINER_PYTHONPATH"]}
        sys.exit(run_in_container(options, script, **settings))
    case ["compose", "run", "--rm", "--no-deps", "-T", "backend", "sh", options, script]:
        sys.exit(log("run") or run_in_container(options, script.replace("/data", os.environ["VOLUME"])))
    case ["compose", "stop", "backend", "worker"]:
        sys.exit(log("stop"))
    case ["compose", "up", "-d"]:
        sys.exit(log("up"))
    case arguments:
        sys.exit(f"unexpected docker command: {arguments}")
"""

# This stand-in for tar in the container ends the stream early but reports success, as a lost connection can.
CUT_TAR = """\
import io, subprocess, sys, tarfile

stream = subprocess.run([{tar!r}, *sys.argv[1:]], stdout=subprocess.PIPE, check=True).stdout
with tarfile.open(fileobj=io.BytesIO(stream)) as archive:
    [member] = [member for member in archive if member.name.endswith({member!r})]
end = member.offset_data + member.size // 2 if {inside!r} else member.offset
sys.stdout.buffer.write(stream[:end])
"""


def readme_block(content):
    """Return the one shell block of the backup section in README that holds the given text."""
    section = (ROOT / "README.md").read_text(encoding="utf-8").split("\n## Back Up And Restore\n")[1].split("\n## ")[0]
    blocks = re.findall(r"^```bash\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)
    matches = [block for block in blocks if content in block]
    assert len(matches) == 1, f"README needs exactly one block with {content!r}"
    return matches[0]


def write_script(path, source):
    """Write an executable Python script."""
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{source}")
    path.chmod(0o755)


def read_files(folder):
    """Return the content of every file below a folder, by its relative path."""
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.fixture
def host(tmp_path):
    """Return a test-owned host with a stand-in for Docker, and a function that runs a block there.

    The host has only the tools that README may rely on, so a block that needs another one, such as Python, fails.
    """
    paths = SimpleNamespace(**{name: tmp_path / name for name in ("home", "work", "volume", "container_tmp")})
    for path in vars(paths).values():
        path.mkdir()
    write_script(tmp_path / "bin" / "docker", DOCKER)
    for tool in ("bash", "cp", "mkdir", "mv", "tar"):
        (tmp_path / "bin" / tool).symlink_to(shutil.which(tool))
    container_bin = tmp_path / "container_bin"
    log = tmp_path / "docker.log"
    log.touch()

    def run(block, *, failing_command=""):
        env = {
            "PATH": str(tmp_path / "bin"),
            "HOME": str(paths.home),
            "DOCKER_LOG": str(log),
            "FAILING_COMMAND": failing_command,
            "VOLUME": str(paths.volume),
            "CONTAINER_PATH": f"{container_bin}:{Path(sys.executable).parent}:{os.environ['PATH']}",
            "CONTAINER_TMPDIR": str(paths.container_tmp),
            "CONTAINER_DB_PATH": str(tmp_path / "memes.db"),
            "CONTAINER_PYTHONPATH": str(ROOT),
        }
        return subprocess.run(
            ["bash", "-c", block],
            check=False,
            cwd=paths.work,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return SimpleNamespace(
        **vars(paths),
        container_bin=container_bin,
        run=run,
        docker_log=lambda: log.read_text().split(),
    )


@pytest.fixture
def images(load_test_modules):
    """Store two memes in the library of the container, and return their images by the exported path.

    Each image has more than 200 KiB. The metadata has about 60 KiB, so that a cut leaves a part of it behind.
    """
    modules = load_test_modules()
    modules.init_db.init_db()
    images = {"images/1.png": b"first" * 50_000, "images/2.webp": b"second" * 50_000}
    with closing(modules.database.SessionLocal()) as db:
        for path, image_data in images.items():
            modules.repository.MemeRepository(db).create_meme(
                filename="meme",
                mime_type=f"image/{path.split('.')[1]}",
                sha256=hashlib.sha256(image_data).hexdigest(),
                phash="0",
                image_data=image_data,
                uploaded_at="2026-12-31T00:00:00+00:00",
                description="words " * 5_000,
                analysis_status="done" if path == "images/1.png" else "pending",
            )
    return images


def assert_backup_failed(result, host):
    """Check that a failed backup is not marked as complete, and that the container keeps no copy of it."""
    assert result.returncode != 0
    assert not (host.work / "meme-backup" / "metadata.json").exists()
    assert list(host.container_tmp.iterdir()) == []


def test_docker_backup_holds_the_library(host, images):
    """The user relies on this folder after a loss, so it must hold every part of the export."""
    result = host.run(readme_block("docker compose exec"))

    assert result.returncode == 0, result.stderr
    files = read_files(host.work / "meme-backup")
    assert files.keys() == {*images, "memes.db", "metadata.json"}
    assert {path: files[path] for path in images} == images
    exported = {entry["image"]: entry["sha256"] for entry in json.loads(files["metadata.json"])["memes"]}
    assert exported == {path: hashlib.sha256(data).hexdigest() for path, data in images.items()}
    with closing(sqlite3.connect(host.work / "meme-backup" / "memes.db")) as db:
        assert [row[0] for row in db.execute("SELECT image_data FROM memes ORDER BY id")] == list(images.values())
    assert list(host.container_tmp.iterdir()) == []


def test_docker_backup_keeps_an_existing_folder(host, images):
    """An earlier backup may be the only good one, so a new backup never writes into it."""
    folder = host.work / "meme-backup"
    folder.mkdir()
    (folder / "metadata.json").write_text("earlier")

    result = host.run(readme_block("docker compose exec"))

    assert result.returncode != 0
    assert read_files(folder) == {"metadata.json": b"earlier"}


def test_docker_backup_reports_a_missing_database(host):
    """An empty folder that looks like a backup would hide that nothing was saved."""
    result = host.run(readme_block("docker compose exec"))

    assert "unable to open database file" in result.stderr
    assert_backup_failed(result, host)


@pytest.mark.parametrize(
    ("member", "inside"),
    [("images/2.webp", True), ("memes.db", False), ("metadata.json.partial", False), ("metadata.json.partial", True)],
)
def test_docker_backup_detects_a_cut_stream(member, inside, host, images):
    """An interrupted copy lacks memes, so it must not look complete, wherever the stream ends."""
    write_script(host.container_bin / "tar", CUT_TAR.format(tar=shutil.which("tar"), member=member, inside=inside))

    assert_backup_failed(host.run(readme_block("docker compose exec")), host)


def test_docker_backup_detects_a_failed_write(host, images):
    """On a full disk, tar skips the files that do not fit and still writes the small ones after them."""
    # Without the signal, a write beyond the limit fails like a write to a full disk. The limit of 150 KiB leaves
    # room for the metadata, but for no image.
    limit = "trap '' XFSZ\nulimit -S -f 150\n"

    result = host.run(limit + readme_block("docker compose exec"))

    files = read_files(host.work / "meme-backup")
    assert len(files["images/1.png"]) < len(images["images/1.png"])
    assert files["metadata.json.partial"].endswith(b"}")
    assert_backup_failed(result, host)


def test_docker_backup_detects_an_unreadable_snapshot(host, images):
    """The stream is well-formed without the file that tar cannot read, so only its exit status shows the loss."""
    source = f"""\
import os, pathlib, sys
[snapshot] = pathlib.Path(os.environ["TMPDIR"]).glob("*/export/memes.db")
snapshot.chmod(0)
os.execv({shutil.which("tar")!r}, ["tar", *sys.argv[1:]])
"""
    write_script(host.container_bin / "tar", source)

    result = host.run(readme_block("docker compose exec"))

    assert "Permission denied" in result.stderr
    assert_backup_failed(result, host)


@pytest.fixture
def snapshot(tmp_path):
    """Return the bytes of a small SQLite database with one meme, which the check of the Docker restore accepts."""
    path = tmp_path / "snapshot.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE memes (id INTEGER PRIMARY KEY, image_data BLOB)")
        db.execute("INSERT INTO memes (image_data) VALUES (?)", (b"image" * 10_000,))
    return path.read_bytes()


@pytest.fixture(params=["local", "docker"])
def restore(request, host, snapshot):
    """Return the folder of the database, and a function that restores a backup into it with the steps of README."""
    if request.param == "local":
        folder, backup, content = host.work, host.home / "meme-backup", "cp ~/meme-backup/memes.db"
        success, failed_restore_moves_to = [], "replaced/"
    else:
        folder, backup, content = host.volume, host.work / "meme-backup", "docker compose run"
        success, failed_restore_moves_to = ["stop", "run", "up"], ""
    backup.mkdir()
    (backup / "memes.db").write_bytes(snapshot)
    return SimpleNamespace(
        folder=folder,
        backup=backup,
        run=lambda: host.run(readme_block(content)),
        services_started=lambda: host.docker_log() == success,
        failed_restore_moves_to=failed_restore_moves_to,
    )


CURRENT_DATABASE = {"memes.db": b"current", "memes.db-wal": b"recent changes", "memes.db-shm": b"index"}
NEIGHBORS = {"memes.db-archive": b"archive", "other.db": b"other"}


def write_files(folder, files):
    """Write the given files into a folder."""
    for name, data in files.items():
        (folder / name).write_bytes(data)


@pytest.mark.parametrize("current", [CURRENT_DATABASE, {"memes.db": b"current"}, {}])
def test_restore_replaces_the_database(current, restore, snapshot):
    """The current database may hold memes that the backup lacks, so the steps move it and touch nothing else."""
    write_files(restore.folder, current | NEIGHBORS)

    result = restore.run()

    assert result.returncode == 0, result.stderr
    files = read_files(restore.folder)
    assert files == {"memes.db": snapshot, **NEIGHBORS, **{f"replaced/{name}": current[name] for name in current}}
    assert not list(restore.folder.glob("restore.*"))
    assert read_files(restore.backup) == {"memes.db": snapshot}
    assert restore.services_started()


def test_restore_keeps_the_files_of_an_earlier_restore(restore, host):
    """The folder replaced/ can hold the only copy of a library, so a second restore must not write into it."""
    (restore.folder / "replaced").mkdir()
    write_files(restore.folder, CURRENT_DATABASE | {"replaced/memes.db": b"earlier"})

    result = restore.run()

    assert result.returncode != 0
    assert read_files(restore.folder) == CURRENT_DATABASE | {"replaced/memes.db": b"earlier"}
    assert "up" not in host.docker_log()


def test_restore_keeps_the_database_if_the_backup_is_missing(restore, host):
    """The app would create an empty library in place of the missing one, so the services must stay stopped.

    The Docker steps check the backup first, so there the database also stays in its place.
    """
    write_files(restore.folder, CURRENT_DATABASE)
    (restore.backup / "memes.db").unlink()

    result = restore.run()

    assert result.returncode != 0
    moves_to = restore.failed_restore_moves_to
    assert read_files(restore.folder) == {f"{moves_to}{name}": data for name, data in CURRENT_DATABASE.items()}
    assert "up" not in host.docker_log()


def test_local_restore_accepts_another_database_name(host):
    """README tells the user to set db to the value of DB_PATH, which can be any path."""
    (host.home / "meme-backup").mkdir()
    (host.home / "meme-backup" / "memes.db").write_bytes(b"snapshot")
    (host.work / "my data").mkdir()
    current = {"my data/library.db": b"current", "my data/library.db-wal": b"recent"}
    write_files(host.work, {"memes.db": b"other", **current})
    block = readme_block("cp ~/meme-backup/memes.db")
    assert block.count("db=memes.db\n") == 1

    result = host.run(block.replace("db=memes.db\n", "db='my data/library.db'\n"))

    assert result.returncode == 0, result.stderr
    assert read_files(host.work) == {
        "memes.db": b"other",
        "my data/library.db": b"snapshot",
        "replaced/library.db": b"current",
        "replaced/library.db-wal": b"recent",
    }


@pytest.mark.parametrize("size", [0, 4096, 10_000, -4096, -100])
def test_docker_restore_refuses_a_cut_snapshot(size, host, snapshot):
    """Docker can lose the end of the input without an error, and the app would start on a damaged or empty library.

    SQLite itself does not notice that the end of the last page is missing, although an image can be there.
    """
    write_files(host.volume, CURRENT_DATABASE)
    (host.work / "meme-backup").mkdir()
    (host.work / "meme-backup" / "memes.db").write_bytes(snapshot[:size])

    result = host.run(readme_block("docker compose run"))

    assert result.returncode != 0
    assert read_files(host.volume) == CURRENT_DATABASE
    assert {path.name for path in host.volume.iterdir()} == CURRENT_DATABASE.keys()
    assert host.docker_log() == ["stop", "run"]


def test_docker_restore_brings_back_the_docker_backup(host, images):
    """The snapshot of a real library must pass the check, and the app must be able to write to it afterwards."""
    assert host.run(readme_block("docker compose exec")).returncode == 0
    # A backup can be private and read-only, but the user of the container needs neither permission of the host.
    (host.work / "meme-backup" / "memes.db").chmod(0o400)

    result = host.run(readme_block("docker compose run"))

    assert result.returncode == 0, result.stderr
    database = host.volume / "memes.db"
    assert database.stat().st_mode & 0o200
    with closing(sqlite3.connect(database)) as db:
        assert [row[0] for row in db.execute("SELECT image_data FROM memes ORDER BY id")] == list(images.values())


def test_docker_restore_needs_stopped_services(host, snapshot):
    """A database that moves while the app writes to it can lose memes, so a failed stop ends the restore."""
    write_files(host.volume, CURRENT_DATABASE)
    (host.work / "meme-backup").mkdir()
    (host.work / "meme-backup" / "memes.db").write_bytes(snapshot)

    result = host.run(readme_block("docker compose run"), failing_command="stop")

    assert result.returncode != 0
    assert read_files(host.volume) == CURRENT_DATABASE
    assert host.docker_log() == ["stop"]
