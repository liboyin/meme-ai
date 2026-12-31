"""Tests of scripts/backup.sh and scripts/restore.sh, which protect the only copy of the user's memes."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[2]

# This stand-in for Docker runs the scripts of the containers on the host. It accepts only the commands that the
# scripts use, and it logs each service command. The path of the volume becomes a path that the test owns. A mount of
# a host file is not among the commands: the container has another user, who cannot read a private file of the host.
DOCKER = """\
import os, subprocess, sys

def run_in_container(options, script, *arguments, **extra):
    env = {"PATH": os.environ["CONTAINER_PATH"], "TMPDIR": os.environ["CONTAINER_TMPDIR"], **extra}
    # The container does not share the file size limit of the host.
    script = "ulimit -S -f unlimited\\n" + script
    return subprocess.run(["sh", options, script, *arguments], env=env, cwd=env["TMPDIR"]).returncode

def log(command):
    with open(os.environ["DOCKER_LOG"], "a") as file:
        file.write(command + "\\n")
    return int(command == os.environ["FAILING_COMMAND"])

# Docker Compose finds its project through the current folder.
assert os.path.samefile(".", os.environ["ROOT"])
match sys.argv[1:]:
    case ["compose", "exec", "-T", "backend", "sh", options, script]:
        settings = {"DB_PATH": os.environ["DB_PATH"], "PYTHONPATH": os.environ["PYTHONPATH"]}
        sys.exit(run_in_container(options, script, **settings))
    case ["compose", "run", "--rm", "--no-deps", "-T", "backend", "sh", options, script, name, *arguments]:
        arguments = [argument.replace("/data", os.environ["VOLUME"]) for argument in arguments]
        sys.exit(log("run") or run_in_container(options, script, name, *arguments))
    case ["compose", "stop", "backend", "worker"]:
        sys.exit(log("stop"))
    case ["compose", "up", "-d"]:
        sys.exit(log("up"))
    case arguments:
        sys.exit(f"unexpected docker command: {arguments}")
"""

# This stand-in for uv runs a command with the Python of the tests, without a look at the project or the network.
UV = """\
import os, sys

# The app finds .env and a relative DB_PATH through the current folder.
assert os.path.samefile(".", os.environ["ROOT"])
[command, *arguments] = sys.argv[1:]
assert command == "run"
os.environ["PATH"] = os.environ["CONTAINER_PATH"]
os.execvp(arguments[0], arguments)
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


def write_script(path, source):
    """Write an executable Python script."""
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{source}")
    path.chmod(0o755)


def read_files(folder):
    """Return the content of every file below a folder, by its relative path."""
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def write_files(folder, files):
    """Write the given files into a folder."""
    for name, data in files.items():
        (folder / name).write_bytes(data)


@pytest.fixture
def host(tmp_path):
    """Return a test-owned host with stand-ins for Docker and uv, and a function that runs a script there.

    The scripts run from a repository root of their own, so that the app cannot load the .env file of the developer.
    The host has only the tools that the scripts may rely on. With Docker, that excludes Python.
    """
    paths = SimpleNamespace(**{name: tmp_path / name for name in ("root", "work", "volume", "container_tmp")})
    for path in vars(paths).values():
        path.mkdir()
    (paths.root / "scripts").mkdir()
    for name in ("backup.sh", "restore.sh"):
        shutil.copy(ROOT / "scripts" / name, paths.root / "scripts")
    write_script(tmp_path / "bin" / "docker", DOCKER)
    write_script(tmp_path / "bin" / "uv", UV)
    for tool in ("dirname", "mkdir", "mv", "tar"):
        (tmp_path / "bin" / tool).symlink_to(shutil.which(tool))
    container_bin = tmp_path / "container_bin"
    log = tmp_path / "docker.log"
    log.touch()

    def run(script, *arguments, db_path=tmp_path / "memes.db", failing_command="", setup="", relative=False):
        env = {
            "PATH": str(tmp_path / "bin"),
            "ROOT": str(paths.root),
            "DB_PATH": str(db_path),
            "PYTHONPATH": str(ROOT),
            "DOCKER_LOG": str(log),
            "FAILING_COMMAND": failing_command,
            "VOLUME": str(paths.volume),
            "CONTAINER_PATH": f"{container_bin}:{Path(sys.executable).parent}:{os.environ['PATH']}",
            "CONTAINER_TMPDIR": str(paths.container_tmp),
        }
        folder = Path("scripts") if relative else paths.root / "scripts"
        return subprocess.run(
            # With exec, Bash would make a relative path absolute.
            ["/bin/bash", "-c", f'{setup}\n"$@"', "bash", folder / script, *arguments],
            check=False,
            cwd=paths.root if relative else paths.work,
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


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh"])
@pytest.mark.parametrize(
    "arguments", [[], [""], ["--docker"], ["--dokcer", "backup"], ["backup", "--docker"], ["--help"]]
)
def test_scripts_refuse_wrong_arguments(script, arguments, host):
    """A mistyped option must not back up or restore the local library in place of the one in Docker."""
    result = host.run(script, *arguments)

    assert result.returncode == 2
    assert f"Usage: scripts/{script} [--docker] FOLDER" in result.stderr
    assert list(host.work.iterdir()) == []
    assert host.docker_log() == []


@pytest.mark.parametrize("options", [[], ["--docker"]])
def test_scripts_stay_in_their_own_checkout(options, host, images, tmp_path):
    """README calls the scripts by a relative path, and CDPATH must not lead them to the library of another checkout."""
    (tmp_path / "other" / "scripts").mkdir(parents=True)
    setup = f"export CDPATH={tmp_path / 'other'}"

    backup = host.run("backup.sh", *options, host.work / "backup", setup=setup, relative=True)
    restore = host.run("restore.sh", *options, host.work / "backup", setup=setup, relative=True)

    assert backup.returncode == 0, backup.stderr
    assert restore.returncode == 0, restore.stderr


def assert_backup_failed(result, host):
    """Check that a failed backup is not marked as complete, and that the container keeps no copy of it."""
    assert result.returncode != 0
    assert "complete" not in result.stdout
    assert not (host.work / "backup" / "metadata.json").exists()
    assert list(host.container_tmp.iterdir()) == []


@pytest.mark.parametrize("options", [[], ["--docker"]])
@pytest.mark.parametrize("absolute", [False, True])
def test_backup_holds_the_library(options, absolute, host, images):
    """The user relies on this folder after a loss, so it must hold every part, at the place that the user named."""
    result = host.run("backup.sh", *options, host.work / "backup" if absolute else "backup")

    assert result.returncode == 0, result.stderr
    files = read_files(host.work / "backup")
    assert files.keys() == {*images, "memes.db", "metadata.json"}
    assert {path: files[path] for path in images} == images
    exported = {entry["image"]: entry["sha256"] for entry in json.loads(files["metadata.json"])["memes"]}
    assert exported == {path: hashlib.sha256(data).hexdigest() for path, data in images.items()}
    with closing(sqlite3.connect(host.work / "backup" / "memes.db")) as db:
        assert [row[0] for row in db.execute("SELECT image_data FROM memes ORDER BY id")] == list(images.values())
    assert list(host.container_tmp.iterdir()) == []


@pytest.mark.parametrize("options", [[], ["--docker"]])
def test_backup_keeps_an_existing_folder(options, host, images):
    """An earlier backup may be the only good one, so a new backup never writes into it."""
    folder = host.work / "backup"
    folder.mkdir()
    (folder / "metadata.json").write_text("earlier")

    result = host.run("backup.sh", *options, "backup")

    assert result.returncode != 0
    assert read_files(folder) == {"metadata.json": b"earlier"}


@pytest.mark.parametrize("options", [[], ["--docker"]])
def test_backup_reports_a_missing_database(options, host):
    """An empty folder that looks like a backup would hide that nothing was saved."""
    result = host.run("backup.sh", *options, "backup")

    assert "unable to open database file" in result.stderr
    assert_backup_failed(result, host)


@pytest.mark.parametrize(
    ("member", "inside"),
    [("images/2.webp", True), ("memes.db", False), ("metadata.json.partial", False), ("metadata.json.partial", True)],
)
def test_docker_backup_detects_a_cut_stream(member, inside, host, images):
    """An interrupted copy lacks memes, so it must not look complete, wherever the stream ends."""
    write_script(host.container_bin / "tar", CUT_TAR.format(tar=shutil.which("tar"), member=member, inside=inside))

    assert_backup_failed(host.run("backup.sh", "--docker", "backup"), host)


def test_docker_backup_detects_a_failed_write(host, images):
    """On a full disk, tar skips the files that do not fit and still writes the small ones after them."""
    # Without the signal, a write beyond the limit fails like a write to a full disk. The limit of 150 KiB leaves
    # room for the metadata, but for no image.
    result = host.run("backup.sh", "--docker", "backup", setup="trap '' XFSZ\nulimit -S -f 150")

    files = read_files(host.work / "backup")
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

    result = host.run("backup.sh", "--docker", "backup")

    assert "Permission denied" in result.stderr
    assert_backup_failed(result, host)


CURRENT_DATABASE = {"memes.db": b"current", "memes.db-wal": b"recent changes", "memes.db-shm": b"index"}
NEIGHBORS = {"memes.db-archive": b"archive", "other.db": b"other"}


@pytest.fixture
def snapshot(tmp_path):
    """Return the bytes of a small SQLite database with one meme, which the check of the restore accepts."""
    path = tmp_path / "snapshot.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE memes (id INTEGER PRIMARY KEY, image_data BLOB)")
        db.execute("INSERT INTO memes (image_data) VALUES (?)", (b"image" * 10_000,))
    return path.read_bytes()


@pytest.fixture(params=["local", "docker"])
def restore(request, host, snapshot):
    """Return the folder of the database, the snapshot of a backup, and a function that restores that backup."""
    (host.work / "backup").mkdir()
    (host.work / "backup" / "memes.db").write_bytes(snapshot)
    if request.param == "local":
        folder, options, success, refusal = host.root / "my data", [], [], []
        folder.mkdir()
    else:
        folder, options, success, refusal = host.volume, ["--docker"], ["stop", "run", "up"], ["stop", "run"]
    return SimpleNamespace(
        folder=folder,
        snapshot=host.work / "backup" / "memes.db",
        # The app finds a relative path from the root of the repository.
        run=lambda: host.run("restore.sh", *options, "backup", db_path="my data/memes.db"),
        succeeded=lambda: host.docker_log() == success,
        refused=lambda: host.docker_log() == refusal,
    )


@pytest.mark.parametrize("current", [CURRENT_DATABASE, {"memes.db": b"current"}, {}])
def test_restore_replaces_the_database(current, restore, snapshot):
    """The current database may hold memes that the backup lacks, so the script moves it and touches nothing else."""
    write_files(restore.folder, current | NEIGHBORS)

    result = restore.run()

    assert result.returncode == 0, result.stderr
    files = read_files(restore.folder)
    assert files == {"memes.db": snapshot, **NEIGHBORS, **{f"replaced/{name}": current[name] for name in current}}
    assert not list(restore.folder.glob("restore.*"))
    assert restore.snapshot.read_bytes() == snapshot
    assert restore.succeeded()


def test_restore_keeps_the_files_of_an_earlier_restore(restore):
    """The folder replaced/ can hold the only copy of a library, so a second restore must not write into it."""
    (restore.folder / "replaced").mkdir()
    write_files(restore.folder, CURRENT_DATABASE | {"replaced/memes.db": b"earlier"})

    result = restore.run()

    assert result.returncode != 0
    assert read_files(restore.folder) == CURRENT_DATABASE | {"replaced/memes.db": b"earlier"}
    assert restore.refused()


def test_restore_changes_nothing_if_the_backup_is_missing(restore, host):
    """A mistyped folder must not take the app down or move the only database."""
    write_files(restore.folder, CURRENT_DATABASE)
    restore.snapshot.unlink()

    result = restore.run()

    assert result.returncode != 0
    assert read_files(restore.folder) == CURRENT_DATABASE
    assert host.docker_log() == []


@pytest.mark.parametrize("size", [0, 4096, 10_000, -4096, -100])
def test_restore_refuses_a_cut_snapshot(size, restore, snapshot):
    """A copy or a stream can lose its end, and the app would start on a damaged or empty library.

    SQLite itself does not notice that the end of the last page is missing, although an image can be there.
    """
    write_files(restore.folder, CURRENT_DATABASE)
    restore.snapshot.write_bytes(snapshot[:size])

    result = restore.run()

    assert result.returncode != 0
    assert read_files(restore.folder) == CURRENT_DATABASE
    assert {path.name for path in restore.folder.iterdir()} == CURRENT_DATABASE.keys()
    assert restore.refused()


@pytest.mark.parametrize("options", [[], ["--docker"]])
def test_restore_brings_back_a_backup(options, host, images):
    """The snapshot of a real library must pass the check, and the app must be able to write to it afterwards."""
    assert host.run("backup.sh", *options, "backup").returncode == 0
    # A backup can be private and read-only. The restored database stays private under a common umask.
    (host.work / "backup" / "memes.db").chmod(0o400)

    result = host.run("restore.sh", *options, "backup", db_path=host.volume / "memes.db", setup="umask 022")

    assert result.returncode == 0, result.stderr
    database = host.volume / "memes.db"
    assert database.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(database)) as db:
        assert [row[0] for row in db.execute("SELECT image_data FROM memes ORDER BY id")] == list(images.values())


def test_docker_restore_needs_stopped_services(host, snapshot):
    """A database that moves while the app writes to it can lose memes, so a failed stop ends the restore."""
    write_files(host.volume, CURRENT_DATABASE)
    (host.work / "backup").mkdir()
    (host.work / "backup" / "memes.db").write_bytes(snapshot)

    result = host.run("restore.sh", "--docker", "backup", failing_command="stop")

    assert result.returncode != 0
    assert read_files(host.volume) == CURRENT_DATABASE
    assert host.docker_log() == ["stop"]
