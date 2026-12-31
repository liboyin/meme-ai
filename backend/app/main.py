import hashlib
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from io import BytesIO
from sqlite3 import Connection
from typing import Annotated

import imagehash
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from PIL import Image

from .config import get_settings
from .database import SessionLocal
from .init_db import init_db
from .llm import (
    LLM_UNAVAILABLE_MESSAGE,
    LLMRankingError,
    LLMUnavailableError,
    close_client,
    llm_rank,
)
from .models import parse_tags
from .repository import DuplicateMemeError, MemeRepository, SortBy, SortOrder
from .schemas import (
    DeleteOut,
    LlmSearchRequest,
    MemeIndexFieldsIn,
    MemeListOut,
    MemeOut,
    MemeSearchOut,
    PendingItem,
    PendingOut,
    SearchOut,
    UploadItemResult,
    UploadOut,
)

MAX_FILE_BYTES = 2_000_000
ALLOWED_MIME = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}

# Cap the pixel count Pillow will decode. A 2 MB file can hold a gigapixel
# "decompression bomb" PNG that would otherwise exhaust CPU/RAM when decoded.
# 50 megapixels is far above any real meme yet well below such a bomb, so
# Pillow raises DecompressionBombError (caught below) instead of crunching it.
Image.MAX_IMAGE_PIXELS = 50_000_000

# Gallery cards render a small WEBP thumbnail instead of the full-size original
# so browsing a library of thousands of memes stays light.
THUMBNAIL_MAX_SIZE = 320
# Image/thumbnail bytes for a given id never change, so they can be cached hard.
IMAGE_CACHE_CONTROL = "private, max-age=31536000, immutable"


def get_db() -> Generator[Connection]:
    """Yield a SQLite connection for FastAPI dependency injection, closing it after use."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def llm_unavailable_response() -> JSONResponse:
    """Return a 503 JSON response indicating the LLM is not configured."""
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "llm_unavailable",
                "message": LLM_UNAVAILABLE_MESSAGE,
            }
        },
    )


def decode_upload(*, filename: str, data: bytes) -> tuple[str, Image.Image]:
    """Validate uploaded image bytes, and return the image with its pixels decoded.

    Pillow's detected format is the ground truth. The content type that the client declares plays no role, so a
    valid image sent as application/octet-stream is still accepted.

    Args:
        filename: Original filename for error messages.
        data: Raw image bytes.

    Returns:
        Tuple of (detected MIME type, decoded image).

    Raises:
        HTTPException: On invalid size (413), or on an unsupported format, a damaged or oversized image, or
            animation (415).
    """
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail=f"File too large: {filename}")

    # Untrusted data reaches only the parsers of the allowed formats.
    formats = tuple(ALLOWED_MIME)
    try:
        with Image.open(BytesIO(data), formats=formats) as unverified:
            unverified.verify()
        # verify() leaves an image that cannot be decoded, so the data is opened again.
        image = Image.open(BytesIO(data), formats=formats)
        # The JPEG parser reports a file with several pictures as MPO, which is not an allowed format.
        mime_type = ALLOWED_MIME.get(image.format or "")
        is_animated = getattr(image, "is_animated", False)
        if mime_type and not is_animated:
            image.load()
    # Pillow raises many types for damaged data, such as OSError, SyntaxError, ValueError, and IndexError.
    except Exception as exc:
        raise HTTPException(status_code=415, detail=f"Unsupported file type: {filename}") from exc

    if mime_type is None:
        raise HTTPException(status_code=415, detail=f"Unsupported file type: {filename}")
    if is_animated:
        raise HTTPException(status_code=415, detail=f"Animated images are not supported: {filename}")
    return mime_type, image


def compute_image_phash(image: Image.Image) -> str:
    """Compute the perceptual hash of an image, as a hex string."""
    return str(imagehash.phash(image))


def generate_thumbnail(image: Image.Image) -> bytes:
    """Produce a small WEBP thumbnail of an image.

    The image is scaled down (never up) to fit within a THUMBNAIL_MAX_SIZE box
    while preserving aspect ratio and any transparency.

    Args:
        image: The decoded image, which is not changed.

    Returns:
        Encoded WEBP thumbnail bytes.
    """
    has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
    converted = image.convert("RGBA" if has_alpha else "RGB")
    converted.thumbnail((THUMBNAIL_MAX_SIZE, THUMBNAIL_MAX_SIZE))
    buffer = BytesIO()
    converted.save(buffer, format="WEBP", quality=80)
    return buffer.getvalue()


def prepare_upload(*, filename: str, data: bytes) -> tuple[str, str, str, bytes]:
    """Validate image bytes and derive its content type, sha256, phash, and thumbnail.

    Bundles the CPU-bound decode/hash/resize pipeline so the caller can run it
    off the event loop in a worker thread.

    Args:
        filename: Original filename for error messages.
        data: Raw image bytes.

    Returns:
        Tuple of (detected MIME type, sha256 hex digest, perceptual hash hex,
        WEBP thumbnail bytes).

    Raises:
        HTTPException: If ``decode_upload`` rejects the image.
    """
    mime_type, image = decode_upload(filename=filename, data=data)
    return mime_type, hashlib.sha256(data).hexdigest(), compute_image_phash(image), generate_thumbnail(image)


def cacheable_image_response(*, request: Request, content: bytes, media_type: str, sha256: str) -> Response:
    """Return an immutable, ETag-tagged image response, or 304 when unchanged.

    Args:
        request: Incoming request, inspected for a matching If-None-Match header.
        content: Image bytes to serve.
        media_type: Response content type.
        sha256: Stable content hash used as the (weak-free) ETag.

    Returns:
        A 200 response with cache headers, or a 304 response when the client's
        cached ETag already matches.
    """
    etag = f'"{sha256}"'
    headers = {"Cache-Control": IMAGE_CACHE_CONTROL, "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=content, media_type=media_type, headers=headers)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """Application lifespan handler that initialises the database."""
    init_db()
    yield
    await close_client()


app = FastAPI(title="Meme Organiser", lifespan=lifespan)
# The production frontend is served same-origin through nginx, and the Vite dev
# server proxies /api, so cross-origin access is only expected from a developer
# hitting the API directly from the Vite origin. Enumerate those instead of "*"
# so an arbitrary website cannot script the unauthenticated API in the browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.post("/api/memes/upload", response_model=UploadOut)
async def upload_memes(
    request: Request, files: list[UploadFile] = File(...), db: Connection = Depends(get_db)
) -> UploadOut:
    """Upload up to 100 meme images, validate them, and enqueue LLM analysis.

    Every submitted part counts toward the limit and gets a result, also one without a name and content.
    """
    # FastAPI leaves such empty parts out of `files`, but the parsed form still holds them.
    parts = [part for part in (await request.form()).getlist("files") if not isinstance(part, str)]
    if len(parts) > 100:
        raise HTTPException(status_code=413, detail="Maximum 100 files per request")

    repo = MemeRepository(db)
    items = []
    single_file_request = len(parts) == 1
    for file in parts:
        display_name = file.filename or "upload"
        try:
            # Reject oversized uploads from the multipart-declared size before
            # buffering the whole body into RAM. len(data) is still checked in
            # decode_upload as a backstop when size is unavailable.
            if file.size is not None and file.size > MAX_FILE_BYTES:
                raise HTTPException(status_code=413, detail=f"File too large: {display_name}")
            data = await file.read()
            # Pillow decode, phash (DCT), sha256, and thumbnail encode are
            # CPU-bound; run them in a worker thread so the event loop stays free
            # for the pending-poll the UI depends on.
            detected_mime_type, sha256, phash, thumbnail = await run_in_threadpool(
                prepare_upload,
                filename=display_name,
                data=data,
            )
            meme_id = repo.create_meme(
                filename=display_name,
                mime_type=detected_mime_type,
                sha256=sha256,
                phash=phash,
                image_data=data,
                uploaded_at=datetime.now(UTC).isoformat(),
                analysis_status="pending",
                thumbnail_data=thumbnail,
            )
            items.append({"filename": display_name, "status": "created", "id": meme_id})
        except DuplicateMemeError as exc:
            if single_file_request:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            items.append({"filename": display_name, "status": "error", "error": str(exc)})
        except HTTPException as exc:
            if single_file_request:
                raise
            items.append({"filename": display_name, "status": "error", "error": exc.detail})
    return UploadOut(items=[UploadItemResult.model_validate(i) for i in items])


@app.get("/api/memes", response_model=MemeListOut)
def list_memes(
    page: int = 1,
    page_size: int = 40,
    sort_by: Annotated[SortBy, Query()] = "uploaded_at",
    sort_order: Annotated[SortOrder, Query()] = "desc",
    db: Connection = Depends(get_db),
) -> MemeListOut:
    """Return a paginated, sorted list of meme metadata."""
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    repo = MemeRepository(db)
    items, total = repo.list_memes(page, page_size, sort_by=sort_by, sort_order=sort_order)
    return MemeListOut(items=[MemeOut.model_validate(i) for i in items], total=total, page=page, page_size=page_size)


@app.get("/api/memes/pending", response_model=PendingOut)
def pending(db: Connection = Depends(get_db)) -> PendingOut:
    """Return all memes whose analysis is pending or errored."""
    return PendingOut(items=[PendingItem.model_validate(i) for i in MemeRepository(db).pending_statuses()])


@app.get("/api/memes/{meme_id}/image", response_class=Response)
def image(meme_id: int, request: Request, db: Connection = Depends(get_db)) -> Response:
    """Serve the raw image bytes for a meme with the correct content type and caching."""
    meme = MemeRepository(db).get_full(meme_id)
    if not meme:
        raise HTTPException(status_code=404, detail="Not found")
    return cacheable_image_response(
        request=request,
        content=meme.image_data,
        media_type=meme.mime_type,
        sha256=meme.sha256,
    )


@app.get("/api/memes/{meme_id}/thumbnail", response_class=Response)
def thumbnail(meme_id: int, request: Request, db: Connection = Depends(get_db)) -> Response:
    """Serve a meme's small WEBP thumbnail (falling back to the original) with caching."""
    result = MemeRepository(db).get_thumbnail(meme_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Not found")
    content, media_type, sha256 = result
    return cacheable_image_response(
        request=request,
        content=content,
        media_type=media_type,
        sha256=sha256,
    )


@app.get("/api/memes/{meme_id}", response_model=MemeOut)
def get_meme(meme_id: int, db: Connection = Depends(get_db)) -> MemeOut:
    """Return metadata for a single meme by ID."""
    repo = MemeRepository(db)
    meme = repo.get_metadata(meme_id)
    if not meme:
        raise HTTPException(status_code=404, detail="Not found")
    return MemeOut.model_validate(meme)


@app.put("/api/memes/{meme_id}", response_model=MemeOut)
def update_meme(meme_id: int, body: MemeIndexFieldsIn, db: Connection = Depends(get_db)) -> MemeOut:
    """Update a meme's searchable fields (description, tags, etc.)."""
    repo = MemeRepository(db)
    meme = repo.update_search_fields(meme_id, body.model_dump())
    if not meme:
        raise HTTPException(status_code=404, detail="Not found")
    return MemeOut.model_validate(meme)


@app.delete("/api/memes/{meme_id}", response_model=DeleteOut)
def delete_meme(meme_id: int, db: Connection = Depends(get_db)) -> DeleteOut:
    """Delete a meme by ID."""
    if not MemeRepository(db).delete(meme_id):
        raise HTTPException(status_code=404, detail="Not found")
    return DeleteOut(deleted=True)


@app.get("/api/search", response_model=SearchOut)
def fuzzy_search(q: str, db: Connection = Depends(get_db)) -> SearchOut:
    """Search memes using FTS5 full-text search."""
    return SearchOut(items=[MemeSearchOut.model_validate(i) for i in MemeRepository(db).search_fts(q, limit=20)])


@app.post("/api/search/llm", response_model=SearchOut)
async def ai_search(body: LlmSearchRequest, db: Connection = Depends(get_db)) -> SearchOut | JSONResponse:
    """Search memes using FTS5 pre-filtering followed by LLM re-ranking."""
    if not get_settings().openai_api_key:
        return llm_unavailable_response()
    repo = MemeRepository(db)
    short = repo.search_fts(body.query, limit=200)
    if not short:
        return SearchOut(items=[])
    candidates = [
        {
            "id": m.id,
            "filename": m.filename,
            "description": m.description,
            "why_funny": m.why_funny,
            "references": m.references,
            "use_cases": m.use_cases,
            "tags": parse_tags(m.tags),
        }
        for m in short
    ]
    ranked = await llm_rank(body.query, candidates)
    by_id = {m.id: m for m in short}
    out: list[MemeSearchOut] = []
    for item in ranked:
        meme = by_id.get(item["id"])
        if meme is None:
            continue
        result = MemeSearchOut.model_validate(meme)
        result.score = item["score"]
        result.reason = item["reason"]
        out.append(result)
    return SearchOut(items=out[: body.top_n])


@app.exception_handler(LLMUnavailableError)
async def llm_unavailable_handler(_request: object, _exc: LLMUnavailableError) -> JSONResponse:
    """Handle LLMUnavailableError globally by returning a 503 response."""
    return llm_unavailable_response()


@app.exception_handler(LLMRankingError)
async def llm_ranking_failed_handler(_request: object, _exc: LLMRankingError) -> JSONResponse:
    """Return a 502 response for a failed AI search, so that it does not look like a search without matches."""
    return JSONResponse(
        status_code=502,
        content={
            "error": {
                "code": "llm_failed",
                "message": "The LLM provider returned no usable ranking. Try again later.",
            }
        },
    )
