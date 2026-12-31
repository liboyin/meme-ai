"""Tests of scripts/prepare-uat.sh, which empties the database of the user acceptance tests."""

import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import uvicorn

SCRIPT = Path(__file__).parents[2] / "scripts" / "prepare-uat.sh"


@contextlib.contextmanager
def running_backend(modules):
    """Serve the app on a free loopback port in a thread, and yield its URL."""
    server = uvicorn.Server(uvicorn.Config(modules.main.app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the backend did not start"
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


@contextlib.contextmanager
def running_worker(directory, db_path):
    """Run a stand-in that looks like the worker process but only sleeps."""
    package = directory / "backend" / "app"
    package.mkdir(parents=True)
    (package / "worker.py").write_text("import time\ntime.sleep(60)\n")
    process = subprocess.Popen(
        [sys.executable, "-m", "backend.app.worker"],
        cwd=directory,
        env={"DB_PATH": str(db_path)},
    )
    try:
        yield
    finally:
        process.kill()
        process.wait()


@pytest.fixture
def uat_root(tmp_path):
    """Return a test-owned repository root that holds a copy of the script."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts")
    return root


@pytest.fixture
def uat(tmp_path, uat_root):
    """Return a function that runs the copied script with a minimal environment."""
    chrome = tmp_path / "browsers" / "chromium-1300" / "chrome-linux64" / "chrome"
    chrome.parent.mkdir(parents=True)
    chrome.touch()

    def run(db_path, *, backend="http://127.0.0.1:1", frontend=None, **extra):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "PLAYWRIGHT_BROWSERS_PATH": str(tmp_path / "browsers"),
            "UAT_BACKEND_URL": backend,
            "UAT_FRONTEND_URL": frontend or backend,
            **extra,
        }
        if db_path is not None:
            env["DB_PATH"] = str(db_path)
        return subprocess.run(
            [uat_root / "scripts" / "prepare-uat.sh"],
            check=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return run


def use_database(modules, monkeypatch, db_path):
    """Point the backend at db_path, and store one meme there."""
    monkeypatch.setenv("DB_PATH", str(db_path))
    modules.config.get_settings.cache_clear()
    modules.init_db.init_db()
    add_meme(db_path)


def add_meme(db_path):
    """Store one analysed meme directly in a database."""
    db = sqlite3.connect(db_path)
    with db:
        db.execute(
            "INSERT INTO memes (filename, mime_type, sha256, phash, image_data, uploaded_at, analysis_status)"
            " VALUES ('kept.png', 'image/png', 'abc', '0', x'01', '2026-12-31', 'done')"
        )
    db.close()


def stored_filenames(db_path):
    """Return the filenames of every meme in a database."""
    db = sqlite3.connect(db_path)
    rows = db.execute("SELECT filename FROM memes").fetchall()
    db.close()
    return [filename for (filename,) in rows]


@pytest.mark.parametrize("name", ["memes.db", "my_memes.db", "meme_uat.db.backup"])
def test_prepare_uat_refuses_a_database_without_a_disposable_name(name, uat, uat_root, load_test_modules, monkeypatch):
    """Only a name reserved for the tests authorizes deletion, so a wrong DB_PATH cannot cost the library."""
    db_path = uat_root / name
    use_database(load_test_modules(api_key=""), monkeypatch, db_path)

    result = uat(name)

    assert result.returncode == 1
    assert f"refusing {db_path}" in result.stderr
    assert stored_filenames(db_path) == ["kept.png"]


@pytest.mark.parametrize(
    ("link", "library_name"), [(os.symlink, "memes.db"), (os.link, "memes.db"), (os.symlink, "library.db")]
)
def test_prepare_uat_refuses_a_link_to_the_library(link, library_name, uat, uat_root, load_test_modules, monkeypatch):
    """A disposable name that leads to the user's library must not authorize deletion."""
    library = uat_root / library_name
    use_database(load_test_modules(api_key=""), monkeypatch, library)
    link(library, uat_root / "meme_uat.db")

    result = uat("meme_uat.db")

    assert result.returncode == 1
    assert "refusing" in result.stderr
    assert stored_filenames(library) == ["kept.png"]


@pytest.mark.parametrize(("api_key", "lane"), [("", "Lane B"), ("secret-key", "Lane A")])
def test_prepare_uat_empties_the_disposable_database(api_key, lane, uat, load_test_modules, monkeypatch, tmp_path):
    """The run starts from an empty library in the right lane, and the API key never reaches the output."""
    db_path = tmp_path / "meme_uat.db"
    modules = load_test_modules(api_key=api_key)
    use_database(modules, monkeypatch, db_path)

    with running_backend(modules) as url, running_worker(tmp_path / "worker", db_path):
        result = uat(db_path, backend=url, OPENAI_API_KEY="secret-key")

    assert result.returncode == 0, result.stderr
    assert "Deleted 1 memes" in result.stdout
    assert lane in result.stdout
    assert "chromium-1300/chrome-linux64/chrome" in result.stdout
    assert "secret-key" not in result.stdout + result.stderr
    assert stored_filenames(db_path) == []


def test_prepare_uat_never_calls_the_llm_and_keeps_the_memes_if_the_lane_is_unknown(
    uat, load_test_modules, monkeypatch, tmp_path
):
    """A provider call costs money, so the lane check must never rank a meme, whatever the database holds."""
    db_path = tmp_path / "meme_uat.db"
    modules = load_test_modules()
    use_database(modules, monkeypatch, db_path)
    shortlists = []
    search = modules.repository.MemeRepository.search_fts

    def record_search(self, query, limit=20):
        shortlists.append(search(self, query, limit))
        raise RuntimeError("the search failed")

    monkeypatch.setattr(modules.repository.MemeRepository, "search_fts", record_search)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE memes SET description = 'uat probe query kept'")
    db.close()

    with running_backend(modules) as url, running_worker(tmp_path / "worker", db_path):
        result = uat(db_path, backend=url)

    assert shortlists == [[]]
    assert result.returncode == 1
    assert "AI search with status 500" in result.stderr
    assert stored_filenames(db_path) == ["kept.png"]


def test_prepare_uat_detects_a_backend_on_another_database(uat, load_test_modules, monkeypatch, tmp_path):
    """The tests delete memes through the app, so a backend on the library must stop the run before that."""
    db_path = tmp_path / "meme_uat.db"
    library = tmp_path / "library.db"
    modules = load_test_modules(api_key="")
    use_database(modules, monkeypatch, db_path)
    use_database(modules, monkeypatch, library)

    with running_backend(modules) as url, running_worker(tmp_path / "worker", db_path):
        result = uat(db_path, backend=url)

    assert result.returncode == 1
    assert f"the backend at {url} does not use {db_path}" in result.stderr
    assert stored_filenames(library) == ["kept.png"]
    assert stored_filenames(db_path) == ["kept.png"]


def test_prepare_uat_detects_a_frontend_on_another_backend(uat, load_test_modules, monkeypatch, tmp_path):
    """The browser reaches the backend through the frontend proxy, so the proxy must lead to the same database."""
    db_path = tmp_path / "meme_uat.db"
    modules = load_test_modules(api_key="")
    use_database(modules, monkeypatch, db_path)

    # This server answers every request with an error page, like a frontend whose proxy goes elsewhere.
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as other:
        thread = threading.Thread(target=other.serve_forever)
        thread.start()
        try:
            other_url = f"http://127.0.0.1:{other.server_port}"
            with running_backend(modules) as url, running_worker(tmp_path / "worker", db_path):
                result = uat(db_path, backend=url, frontend=other_url)
        finally:
            other.shutdown()
            thread.join()

    assert result.returncode == 1
    assert f"the frontend at {other_url} does not use {db_path}" in result.stderr
    assert stored_filenames(db_path) == ["kept.png"]


def test_prepare_uat_names_each_missing_part(uat, load_test_modules, monkeypatch, tmp_path):
    """Each gap in the setup stops the run with its own message, so that nobody tests a partial stack."""
    db_path = tmp_path / "meme_uat.db"
    assert "set DB_PATH" in uat(None).stderr
    assert "does not exist" in uat(db_path).stderr

    use_database(load_test_modules(api_key=""), monkeypatch, db_path)
    with running_worker(tmp_path / "other-worker", tmp_path / "library.db"):
        assert "no worker runs" in uat(db_path).stderr

    with running_worker(tmp_path / "worker", db_path):
        assert "no Chromium" in uat(db_path, PLAYWRIGHT_BROWSERS_PATH=str(tmp_path / "none")).stderr
        assert "no answer from http://127.0.0.1:1/" in uat(db_path).stderr
    assert stored_filenames(db_path) == ["kept.png"]
