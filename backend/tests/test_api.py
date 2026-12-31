import asyncio
import hashlib
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from PIL import Image


def get_meme_with_status(client, meme_id, expected_status):
    """Return a meme's detail response after checking its analysis status."""
    response = client.get(f"/api/memes/{meme_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["analysis_status"] == expected_status
    return data


def run_worker_once(modules, *, worker_id="test-worker"):
    """Process at most one batch of queued memes with the standalone worker."""
    asyncio.run(
        modules.worker.run_worker(
            once=True,
            worker_id=worker_id,
            poll_interval_seconds=0,
        )
    )


def test_deployment_entrypoint_exposes_the_app(load_test_modules):
    """Uvicorn loads backend.main:app in Docker and in development, so that name must stay the real app."""
    from backend.main import app

    assert app is load_test_modules(api_key="").main.app


def test_full_backend_flow_with_mocked_llm(load_test_modules, image_bytes):
    """Upload, analyse, list, image-serve, fuzzy-search, LLM-search, and delete a meme end-to-end."""
    modules = load_test_modules(api_key="test-key")
    main = modules.main

    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("dramatic.png", image_bytes(), "image/png"))],
        )
        assert upload.status_code == 200
        created_item = upload.json()["items"][0]
        meme_id = created_item["id"]

        run_worker_once(modules)
        detail = get_meme_with_status(client, meme_id, "done")
        assert detail["description"] == "Distracted partner eye-roll meme."
        assert detail["tags"] == ["dramatic", "reaction", "annoyed"]

        listing = client.get("/api/memes")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1
        assert listing.json()["items"][0]["analysis_status"] == "done"

        image_response = client.get(f"/api/memes/{meme_id}/image")
        assert image_response.status_code == 200
        assert image_response.headers["content-type"] == "image/png"

        fuzzy = client.get("/api/search", params={"q": "dramatic reaction", "mode": "fuzzy"})
        assert fuzzy.status_code == 200
        assert fuzzy.json()["items"][0]["id"] == meme_id

        llm_search = client.post("/api/search/llm", json={"query": "dramatic reaction", "top_n": 5})
        assert llm_search.status_code == 200
        assert llm_search.json()["items"][0]["id"] == meme_id
        assert llm_search.json()["items"][0]["score"] == 10.0

        delete_response = client.delete(f"/api/memes/{meme_id}")
        assert delete_response.status_code == 200
        assert delete_response.json() == {"deleted": True}

        listing_after_delete = client.get("/api/memes")
        assert listing_after_delete.json()["total"] == 0


def test_upload_rejects_single_invalid_file_with_415(load_test_modules):
    """A single-file upload with an unsupported type returns 415."""
    modules = load_test_modules(api_key="test-key")
    main = modules.main

    with TestClient(main.app) as client:
        response = client.post(
            "/api/memes/upload",
            files=[("files", ("bad.gif", b"GIF89a", "image/gif"))],
        )

    assert response.status_code == 415
    assert "Unsupported file type" in response.json()["detail"]


def test_upload_rejects_oversized_file_with_413(load_test_modules):
    """A single file over the size cap is rejected with 413 before it is buffered and decoded."""
    modules = load_test_modules(api_key="")
    main = modules.main

    with TestClient(main.app) as client:
        response = client.post(
            "/api/memes/upload",
            files=[("files", ("huge.png", b"x" * (main.MAX_FILE_BYTES + 1), "image/png"))],
        )

    assert response.status_code == 413
    assert "File too large" in response.json()["detail"]


def test_multi_upload_allows_partial_success(load_test_modules, image_bytes):
    """A batch upload with one valid and one invalid file returns 200 with per-item status."""
    modules = load_test_modules(api_key="test-key")
    main = modules.main

    with TestClient(main.app) as client:
        response = client.post(
            "/api/memes/upload",
            files=[
                ("files", ("ok.png", image_bytes(), "image/png")),
                ("files", ("bad.gif", b"GIF89a", "image/gif")),
            ],
        )

    assert response.status_code == 200
    items = response.json()["items"]
    assert items[0]["status"] == "created"
    assert items[1]["status"] == "error"
    assert "Unsupported file type" in items[1]["error"]


@pytest.mark.parametrize("format_name", ["PNG", "JPEG", "WEBP"])
def test_damaged_image_costs_only_its_own_upload(format_name, load_test_modules, image_bytes):
    """One bad file does not stop the others, and the good ones are stored byte for byte."""
    main = load_test_modules(api_key="").main
    first, last = image_bytes(), image_bytes(color=(0, 255, 0))
    whole = image_bytes(format_name, (0, 0, 255))
    damaged = whole[: len(whole) * 3 // 4]

    with TestClient(main.app) as client:
        alone = client.post("/api/memes/upload", files=[("files", ("damaged", damaged, "image/png"))])
        assert alone.status_code == 415
        assert alone.json() == {"detail": "Unsupported file type: damaged"}

        batch = client.post(
            "/api/memes/upload",
            files=[("files", (name, data, "")) for name, data in (("a", first), ("damaged", damaged), ("b", last))],
        )
        assert batch.status_code == 200
        items = batch.json()["items"]
        assert [item["status"] for item in items] == ["created", "error", "created"]
        assert items[1]["error"] == "Unsupported file type: damaged"
        assert client.get("/api/memes").json()["total"] == 2
        for item, data in ((items[0], first), (items[2], last)):
            assert client.get(f"/api/memes/{item['id']}/image").content == data


def test_upload_rejects_duplicate_sha256_with_409(load_test_modules, image_bytes):
    """Uploading the same file twice returns 409 and keeps only one row in the database."""
    modules = load_test_modules(api_key="")
    main = modules.main

    raw = image_bytes()

    with TestClient(main.app) as client:
        first = client.post(
            "/api/memes/upload",
            files=[("files", ("first.png", raw, "image/png"))],
        )
        assert first.status_code == 200

        duplicate = client.post(
            "/api/memes/upload",
            files=[("files", ("duplicate-name.png", raw, "image/png"))],
        )

        assert duplicate.status_code == 409
        assert duplicate.json()["detail"] == "A meme with the same sha256 already exists."

        listing = client.get("/api/memes")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1


def test_multi_upload_reports_duplicate_sha256_as_item_error(load_test_modules, image_bytes):
    """In a batch upload, a duplicate file produces an item-level error while others succeed."""
    modules = load_test_modules(api_key="")
    main = modules.main

    duplicate_bytes = image_bytes()
    fresh_bytes = image_bytes(color=(0, 255, 0))

    with TestClient(main.app) as client:
        first = client.post(
            "/api/memes/upload",
            files=[("files", ("seed.png", duplicate_bytes, "image/png"))],
        )
        assert first.status_code == 200

        response = client.post(
            "/api/memes/upload",
            files=[
                ("files", ("dupe.png", duplicate_bytes, "image/png")),
                ("files", ("fresh.png", fresh_bytes, "image/png")),
            ],
        )

    assert response.status_code == 200
    assert response.json()["items"] == [
        {
            "filename": "dupe.png",
            "status": "error",
            "id": None,
            "error": "A meme with the same sha256 already exists.",
        },
        {
            "filename": "fresh.png",
            "status": "created",
            "id": 2,
            "error": None,
        },
    ]


def test_upload_rejects_more_than_100_files(load_test_modules):
    """An oversized batch is refused as a whole, so a client never gets a silently truncated upload."""
    modules = load_test_modules(api_key="")
    main = modules.main

    with TestClient(main.app) as client:
        response = client.post(
            "/api/memes/upload",
            files=[("files", (f"{index}.png", b"x", "image/png")) for index in range(101)],
        )
        assert response.status_code == 413
        assert response.json()["detail"] == "Maximum 100 files per request"
        assert client.get("/api/memes").json()["total"] == 0


def test_upload_counts_and_reports_empty_parts(load_test_modules, image_bytes):
    """FastAPI hides a part without a name and content, which must not let a batch pass the limit or lose a result."""
    main = load_test_modules(api_key="").main

    def multipart(parts):
        return b"".join(
            b'--b\r\nContent-Disposition: form-data; name="files"; filename="%b"\r\n\r\n%b\r\n' % part
            for part in parts
        ) + b"--b--\r\n"

    with TestClient(main.app) as client:

        def upload(parts):
            headers = {"Content-Type": "multipart/form-data; boundary=b"}
            return client.post("/api/memes/upload", content=multipart(parts), headers=headers)

        valid, empty = (b"valid.png", image_bytes()), (b"", b"")
        assert upload([valid] * 100 + [empty]).status_code == 413
        assert client.get("/api/memes").json()["total"] == 0

        mixed = upload([valid, empty])
        assert mixed.status_code == 200
        assert [(item["filename"], item["status"]) for item in mixed.json()["items"]] == [
            ("valid.png", "created"),
            ("upload", "error"),
        ]


def test_upload_persists_phash(load_test_modules, image_bytes):
    """The perceptual hash computed at upload time is stored correctly in the database."""
    modules = load_test_modules(api_key="")
    database = modules.database
    main = modules.main
    repository = modules.repository

    raw = image_bytes(color=(12, 34, 56))

    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("phash.png", raw, "image/png"))],
        )

    assert upload.status_code == 200
    meme_id = upload.json()["items"][0]["id"]

    db = database.SessionLocal()
    stored = repository.MemeRepository(db).get_full(meme_id)
    assert stored is not None
    assert stored.phash == main.compute_image_phash(Image.new("RGB", (32, 24), (12, 34, 56)))
    db.close()


def test_image_and_thumbnail_endpoints_serve_cached_bytes(load_test_modules, image_bytes):
    """The image and thumbnail endpoints attach cache headers and answer If-None-Match with 304."""
    modules = load_test_modules(api_key="")
    main = modules.main

    raw = image_bytes(color=(10, 120, 200))
    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("cached.png", raw, "image/png"))],
        )
        assert upload.status_code == 200
        meme_id = upload.json()["items"][0]["id"]

        thumb = client.get(f"/api/memes/{meme_id}/thumbnail")
        assert thumb.status_code == 200
        assert thumb.headers["content-type"] == "image/webp"
        assert thumb.headers["cache-control"] == main.IMAGE_CACHE_CONTROL
        assert thumb.content[:4] == b"RIFF" and thumb.content[8:12] == b"WEBP"
        thumb_etag = thumb.headers["etag"]

        thumb_cached = client.get(
            f"/api/memes/{meme_id}/thumbnail",
            headers={"If-None-Match": thumb_etag},
        )
        assert thumb_cached.status_code == 304

        full = client.get(f"/api/memes/{meme_id}/image")
        assert full.status_code == 200
        assert full.headers["content-type"] == "image/png"
        assert full.headers["cache-control"] == main.IMAGE_CACHE_CONTROL
        image_cached = client.get(
            f"/api/memes/{meme_id}/image",
            headers={"If-None-Match": full.headers["etag"]},
        )
        assert image_cached.status_code == 304

        assert client.get("/api/memes/99999/thumbnail").status_code == 404


def test_unknown_meme_id_returns_404_for_every_operation(load_test_modules):
    """A meme deleted in another tab yields a clean 404 on read, edit, and delete, never a 500."""
    modules = load_test_modules(api_key="")
    main = modules.main

    with TestClient(main.app) as client:
        responses = {
            "image": client.get("/api/memes/99999/image"),
            "detail": client.get("/api/memes/99999"),
            "update": client.put("/api/memes/99999", json={"description": "too late"}),
            "delete": client.delete("/api/memes/99999"),
        }

    assert {name: response.status_code for name, response in responses.items()} == dict.fromkeys(responses, 404)


def test_list_memes_supports_sorting(load_test_modules, image_bytes):
    """GET /api/memes returns memes in the correct order for all sort_by/sort_order combinations."""
    modules = load_test_modules(api_key="")
    database = modules.database
    init_db = modules.init_db
    main = modules.main
    repository = modules.repository

    init_db.init_db()

    db = database.SessionLocal()
    repo = repository.MemeRepository(db)
    seeded_memes = [
        ("z-last.png", "ccc333", "2026-01-03T00:00:00+00:00", (255, 0, 0)),
        ("a-first.png", "aaa111", "2026-01-01T00:00:00+00:00", (0, 255, 0)),
        ("m-middle.png", "bbb222", "2026-01-02T00:00:00+00:00", (0, 0, 255)),
    ]
    for index, (filename, phash, uploaded_at, color) in enumerate(seeded_memes, start=1):
        repo.create_meme(
            filename=filename,
            mime_type="image/png",
            sha256=f"seed-{index}",
            phash=phash,
            image_data=image_bytes(color=color),
            uploaded_at=uploaded_at,
            analysis_status="done",
        )
    db.close()

    with TestClient(main.app) as client:
        newest_first = client.get("/api/memes")
        assert newest_first.status_code == 200
        assert [item["filename"] for item in newest_first.json()["items"]] == [
            "z-last.png",
            "m-middle.png",
            "a-first.png",
        ]

        oldest_first = client.get(
            "/api/memes",
            params={"sort_by": "uploaded_at", "sort_order": "asc"},
        )
        assert oldest_first.status_code == 200
        assert [item["filename"] for item in oldest_first.json()["items"]] == [
            "a-first.png",
            "m-middle.png",
            "z-last.png",
        ]

        filename_sorted = client.get(
            "/api/memes",
            params={"sort_by": "filename", "sort_order": "asc"},
        )
        assert filename_sorted.status_code == 200
        assert [item["filename"] for item in filename_sorted.json()["items"]] == [
            "a-first.png",
            "m-middle.png",
            "z-last.png",
        ]

        phash_sorted = client.get(
            "/api/memes",
            params={"sort_by": "phash", "sort_order": "asc"},
        )
        assert phash_sorted.status_code == 200
        assert [item["filename"] for item in phash_sorted.json()["items"]] == [
            "a-first.png",
            "m-middle.png",
            "z-last.png",
        ]

        invalid_sort = client.get("/api/memes", params={"sort_by": "nope"})
        assert invalid_sort.status_code == 422


def test_missing_api_key_marks_uploads_error_and_blocks_llm_search(load_test_modules, image_bytes):
    """Without an API key, analysis errors out and the LLM search endpoint returns 503."""
    modules = load_test_modules(api_key="")
    main = modules.main

    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("offline.png", image_bytes(), "image/png"))],
        )
        assert upload.status_code == 200
        meme_id = upload.json()["items"][0]["id"]

        run_worker_once(modules)
        detail = get_meme_with_status(client, meme_id, "error")
        assert detail["analysis_error"] == (
            "LLM features are unavailable because OPENAI_API_KEY is not configured."
        )

        llm_search = client.post("/api/search/llm", json={"query": "anything", "top_n": 5})
        assert llm_search.status_code == 503
        assert llm_search.json() == {
            "error": {
                "code": "llm_unavailable",
                "message": "LLM features are unavailable because OPENAI_API_KEY is not configured.",
            }
        }

        pending = client.get("/api/memes/pending")
        assert pending.status_code == 200
        assert pending.json()["items"][0] == {"id": meme_id, "analysis_status": "error"}


def test_manual_metadata_update_reindexes_fts(load_test_modules, image_bytes):
    """PUT /api/memes/{id} persists new fields and makes them immediately searchable via FTS."""
    modules = load_test_modules(api_key="")
    main = modules.main

    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("manual.png", image_bytes(), "image/png"))],
        )
        assert upload.status_code == 200
        meme_id = upload.json()["items"][0]["id"]

        run_worker_once(modules)
        detail = get_meme_with_status(client, meme_id, "error")
        assert detail["analysis_status"] == "error"

        update = client.put(
            f"/api/memes/{meme_id}",
            json={
                "description": "Cat staring with deeply unimpressed energy.",
                "why_funny": "The deadpan face makes tiny annoyances feel cinematic.",
                "references": "Classic reaction meme format.",
                "use_cases": "When a coworker schedules one more meeting.",
                "tags": ["cat", "deadpan", "meeting"],
            },
        )
        assert update.status_code == 200
        updated = update.json()
        assert updated["analysis_status"] == "done"
        assert updated["analysis_error"] is None
        assert updated["tags"] == ["cat", "deadpan", "meeting"]

        fuzzy = client.get("/api/search", params={"q": "deadpan meeting", "mode": "fuzzy"})
        assert fuzzy.status_code == 200
        assert fuzzy.json()["items"][0]["id"] == meme_id


def test_metadata_update_normalises_user_input(load_test_modules, image_bytes):
    """Blank text is stored as null and tags are trimmed and deduplicated, as the UI keys tags by value."""
    modules = load_test_modules(api_key="")
    main = modules.main

    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("normalise.png", image_bytes(), "image/png"))],
        )
        url = f"/api/memes/{upload.json()['items'][0]['id']}"

        cleaned = client.put(
            url,
            json={"description": "  padded  ", "why_funny": "   ", "references": None, "tags": [" cat ", "cat", " "]},
        ).json()
        assert cleaned["description"] == "padded"
        assert cleaned["why_funny"] is None
        assert cleaned["references"] is None
        assert cleaned["tags"] == ["cat"]

        assert client.put(url, json={"tags": None}).json()["tags"] == []
        # A bare string must not be split into one tag per character.
        assert client.put(url, json={"tags": "cat"}).status_code == 422


def test_ai_search_skips_the_llm_when_nothing_matches(monkeypatch, load_test_modules):
    """An empty shortlist returns no results without spending an LLM call."""
    modules = load_test_modules(api_key="test-key")
    main = modules.main

    async def unexpected_call(*_args):
        raise AssertionError("llm_rank must not run for an empty shortlist")

    monkeypatch.setattr(main, "llm_rank", unexpected_call)
    with TestClient(main.app) as client:
        response = client.post("/api/search/llm", json={"query": "nothing matches"})

    assert response.status_code == 200
    assert response.json() == {"items": []}


def test_ai_search_drops_ids_that_the_llm_invents(monkeypatch, load_test_modules, image_bytes):
    """An id outside the shortlist is ignored, so a hallucinated id cannot break the whole search."""
    modules = load_test_modules(api_key="test-key")
    main = modules.main

    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("real.png", image_bytes(), "image/png"))],
        )
        meme_id = upload.json()["items"][0]["id"]
        client.put(f"/api/memes/{meme_id}", json={"description": "deadpan cat"})

        async def rank_with_invented_id(_query, _candidates):
            return [
                {"id": meme_id + 1000, "score": 9.9, "reason": "invented"},
                {"id": meme_id, "score": 7.0, "reason": "real"},
            ]

        monkeypatch.setattr(main, "llm_rank", rank_with_invented_id)
        response = client.post("/api/search/llm", json={"query": "deadpan"})

    assert response.status_code == 200
    assert [(item["id"], item["score"]) for item in response.json()["items"]] == [(meme_id, 7.0)]


def test_llm_unavailable_during_ranking_returns_503(monkeypatch, load_test_modules, image_bytes):
    """A client that becomes unavailable mid-request gives the documented 503 body, not a 500."""
    modules = load_test_modules(api_key="test-key")
    main = modules.main

    async def unavailable(_query, _candidates):
        raise main.LLMUnavailableError(main.LLM_UNAVAILABLE_MESSAGE)

    with TestClient(main.app) as client:
        upload = client.post(
            "/api/memes/upload",
            files=[("files", ("cat.png", image_bytes(), "image/png"))],
        )
        client.put(f"/api/memes/{upload.json()['items'][0]['id']}", json={"description": "deadpan cat"})
        monkeypatch.setattr(main, "llm_rank", unavailable)
        response = client.post("/api/search/llm", json={"query": "deadpan"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "llm_unavailable"


def test_ai_search_reports_a_failed_provider_with_502(monkeypatch, load_test_modules, image_bytes):
    """An outage must not look like a search without matches, and its message must reach the user."""
    modules = load_test_modules(api_key="test-key")

    async def outage(**_kwargs):
        raise RuntimeError("401 with internal details")

    with TestClient(modules.main.app) as client:
        upload = client.post("/api/memes/upload", files=[("files", ("cat.png", image_bytes(), "image/png"))])
        client.put(f"/api/memes/{upload.json()['items'][0]['id']}", json={"description": "deadpan cat"})
        monkeypatch.setattr(modules.llm, "_create_json_completion", outage)
        response = client.post("/api/search/llm", json={"query": "deadpan"})

    assert response.status_code == 502
    assert response.json() == {
        "error": {
            "code": "llm_failed",
            "message": "The LLM provider returned no usable ranking. Try again later.",
        }
    }


def test_worker_processes_memes_left_pending_before_restart(load_test_modules, image_bytes):
    """Memes left in pending state before a restart are analysed by the worker."""
    modules = load_test_modules(api_key="test-key")
    database = modules.database
    init_db = modules.init_db
    main = modules.main
    repository = modules.repository

    init_db.init_db()
    db = database.SessionLocal()
    repo = repository.MemeRepository(db)
    raw_bytes = image_bytes(format_name="JPEG", color=(0, 200, 140))
    meme_id = repo.create_meme(
        filename="recovered.jpg",
        mime_type="image/jpeg",
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
        phash="0",
        image_data=raw_bytes,
        uploaded_at=datetime.now(UTC).isoformat(),
        analysis_status="pending",
    )
    db.close()

    with TestClient(main.app) as client:
        pending = client.get("/api/memes/pending")
        assert pending.status_code == 200
        assert pending.json()["items"] == [{"id": meme_id, "analysis_status": "pending"}]

        run_worker_once(modules)
        detail = get_meme_with_status(client, meme_id, "done")

    assert detail["filename"] == "recovered.jpg"
    assert detail["analysis_status"] == "done"
