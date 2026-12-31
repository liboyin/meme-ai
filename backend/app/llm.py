import asyncio
import base64
import json
import logging
from typing import Any

from openai import AsyncOpenAI, BadRequestError
from openai.types.chat import (
    ChatCompletionContentPartImageParam,
    ChatCompletionContentPartTextParam,
    ChatCompletionMessageParam,
)
from openai.types.shared_params.response_format_json_schema import (
    JSONSchema,
    ResponseFormatJSONSchema,
)

from .config import get_settings

logger = logging.getLogger(__name__)
semaphore = asyncio.Semaphore(3)
LLM_UNAVAILABLE_MESSAGE = "LLM features are unavailable because OPENAI_API_KEY is not configured."

ANALYSIS_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "description": {"type": "string"},
        "why_funny": {"type": "string"},
        "references": {"type": "string"},
        "use_cases": {"type": "string"},
        "tags": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["description", "why_funny", "references", "use_cases", "tags"],
}

# OpenAI's json_schema response_format requires the root to be an object, so the
# array of rankings is wrapped under "results". llm_rank already reads that key.
RANKING_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "integer"},
                    "score": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "score", "reason"],
            },
        },
    },
    "required": ["results"],
}


class LLMUnavailableError(RuntimeError):
    """Raised when the OpenAI API key is not configured."""


class LLMRankingError(RuntimeError):
    """Raised when the LLM provider ranked none of the candidates of a search."""


_openai_client: AsyncOpenAI | None = None


def _get_client() -> AsyncOpenAI:
    """Return the shared AsyncOpenAI singleton, creating it on first call.

    Raises:
        LLMUnavailableError: If OPENAI_API_KEY is not configured.
    """
    global _openai_client
    settings = get_settings()
    if not settings.openai_api_key:
        raise LLMUnavailableError
    if _openai_client is None:
        _openai_client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
        )
    return _openai_client


async def close_client() -> None:
    """Close and reset the shared AsyncOpenAI singleton.

    Safe to call even if the client was never initialised.
    """
    global _openai_client
    if _openai_client is not None:
        await _openai_client.close()
        _openai_client = None


def _normalise_analysis_payload(data: Any) -> dict[str, Any]:
    """Validate and normalise a raw LLM analysis response into a clean dict.

    Args:
        data: Parsed JSON from the LLM response.

    Returns:
        Dict with description, why_funny, references, use_cases, and tags.

    Raises:
        ValueError: If data is not a dict.
    """
    if not isinstance(data, dict):
        # The LLM sent bad data. No caller passed an argument of the wrong type.
        raise ValueError("LLM analysis response was not a JSON object.")  # noqa: TRY004

    tags = data.get("tags", [])
    if not isinstance(tags, list):
        tags = []

    # Dedupe tags so an LLM that repeats a tag cannot produce duplicate React
    # keys downstream, matching the manual-edit normalisation in MemeIndexFieldsIn.
    normalized_tags: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        text = str(tag).strip()
        if text and text not in seen:
            seen.add(text)
            normalized_tags.append(text)

    return {
        "description": str(data.get("description", "")).strip(),
        "why_funny": str(data.get("why_funny", "")).strip(),
        "references": str(data.get("references", "")).strip(),
        "use_cases": str(data.get("use_cases", "")).strip(),
        "tags": normalized_tags,
    }


def _extract_json(content: str) -> Any:
    """Extract and parse JSON from an LLM text response.

    Tries direct parsing first, then falls back to finding the outermost
    JSON array or object in the string.

    Args:
        content: Raw text from the LLM completion.

    Returns:
        The parsed JSON value.

    Raises:
        ValueError: If no valid JSON is found.
    """
    stripped = content.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    for opener, closer in (("[", "]"), ("{", "}")):
        start = stripped.find(opener)
        end = stripped.rfind(closer)
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(stripped[start : end + 1])
            except json.JSONDecodeError:
                continue

    raise ValueError("LLM response did not contain valid JSON.")


async def _create_json_completion(
    *,
    messages: list[ChatCompletionMessageParam],
    schema_name: str,
    schema: dict[str, object],
    fallback_instructions: str,
) -> Any:
    """Request a structured JSON completion from the LLM.

    Attempts json_schema response_format first. If the provider rejects it,
    falls back to prompt-only JSON instructions.

    Args:
        messages: Chat messages to send.
        schema_name: Name for the JSON schema.
        schema: JSON schema dict the response should conform to.
        fallback_instructions: System prompt appended when structured output is unsupported.

    Returns:
        Parsed JSON from the LLM response.
    """
    client = _get_client()
    json_schema: JSONSchema = {
        "name": schema_name,
        "strict": True,
        "schema": schema,
    }
    response_format: ResponseFormatJSONSchema = {
        "type": "json_schema",
        "json_schema": json_schema,
    }

    try:
        response = await client.chat.completions.create(
            model=get_settings().openai_model,
            response_format=response_format,
            messages=messages,
        )
        content = response.choices[0].message.content or ""
        return _extract_json(content)
    except BadRequestError as exc:
        logger.info("Provider rejected json_schema response_format, retrying with prompt-only JSON: %s", exc)

    fallback_message: ChatCompletionMessageParam = {
        "role": "system",
        "content": fallback_instructions,
    }
    fallback_messages = [*messages, fallback_message]
    response = await client.chat.completions.create(
        model=get_settings().openai_model,
        messages=fallback_messages,
    )
    content = response.choices[0].message.content or ""
    return _extract_json(content)


async def analyze_image(image_bytes: bytes, mime_type: str) -> dict:
    """Analyze a meme image using the LLM and return structured metadata.

    Args:
        image_bytes: Raw image bytes.
        mime_type: MIME type of the image (e.g. "image/png").

    Returns:
        Dict with description, why_funny, references, use_cases, and tags.
    """
    async with semaphore:
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        prompt = (
            "Analyze this static meme image for a personal meme library. "
            "Describe what is visible, explain why it is funny (or meme-worthy), "
            "note any cultural/pop-culture references, suggest likely cases when "
            "this meme might be shared, and provide concise searchable tags."
        )
        prompt_part: ChatCompletionContentPartTextParam = {"type": "text", "text": prompt}
        image_part: ChatCompletionContentPartImageParam = {
            "type": "image_url",
            "image_url": {"url": f"data:{mime_type};base64,{b64}"},
        }
        messages: list[ChatCompletionMessageParam] = [
            {
                "role": "system",
                "content": "You analyze memes for offline search and organization.",
            },
            {
                "role": "user",
                "content": [prompt_part, image_part],
            },
        ]
        data = await _create_json_completion(
            schema_name="meme_analysis",
            schema=ANALYSIS_SCHEMA,
            fallback_instructions=(
                "Return only a JSON object with keys description, why_funny, references, "
                "use_cases, and tags. tags must be an array of strings."
            ),
            messages=messages,
        )
        return _normalise_analysis_payload(data)


def _parse_rankings(parsed: Any, candidate_ids: set[int]) -> list[dict]:
    """Read the rankings from an LLM response, and skip each unusable item.

    An item is usable if it names a candidate of the request and has a score from 0 to 10.

    Args:
        parsed: Parsed JSON from the LLM response, a list or an object that holds one under "results".
        candidate_ids: The IDs that the request sent. Any other ID is a guess of the LLM.

    Returns:
        Dicts with id, score, and reason.

    Raises:
        ValueError: If the response holds no list.
    """
    items = parsed.get("results") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        # The LLM sent bad data. No caller passed an argument of the wrong type.
        raise ValueError("LLM ranking response held no list.")  # noqa: TRY004

    rankings: list[dict] = []
    for item in items:
        try:
            meme_id, score = int(item["id"]), float(item["score"])
            # Python reads true as 1, and int() cuts 1.75 to 1, so either could pass as a real ID or score.
            is_number = not isinstance(item["id"], bool) and not isinstance(item["score"], bool)
            # NaN, which json.loads accepts, is outside of every range.
            is_usable = is_number and float(item["id"]) == meme_id and meme_id in candidate_ids and 0 <= score <= 10
        except (KeyError, OverflowError, TypeError, ValueError):
            is_usable = False
        if not is_usable:
            logger.warning("Skipping malformed LLM ranking item: %r", item)
            continue
        # json.loads also accepts half of a surrogate pair, which no response can encode.
        reason = str(item.get("reason", "")).encode("utf-8", "replace").decode("utf-8").strip()
        rankings.append({"id": meme_id, "score": score, "reason": reason})
    return rankings


async def _rank_chunk(query: str, chunk: list[dict]) -> list[dict]:
    """Score one chunk of candidates against the query, bounded by the shared semaphore.

    Args:
        query: The user's search query.
        chunk: Up to 15 candidate meme metadata dicts.

    Returns:
        Parsed ``{id, score, reason}`` dicts for the chunk, or an empty list when
        the request or its parsing fails.

    Raises:
        LLMUnavailableError: If OPENAI_API_KEY is not configured.
    """
    async with semaphore:
        try:
            payload = [
                {
                    "id": c["id"],
                    "filename": c["filename"],
                    "description": c.get("description"),
                    "why_funny": c.get("why_funny"),
                    "references": c.get("references"),
                    "use_cases": c.get("use_cases"),
                    "tags": c.get("tags", []),
                }
                for c in chunk
            ]
            prompt = (
                "Score how relevant each meme candidate is to the user's search query on a 0 to 10 scale. "
                "Use higher scores for strong semantic matches, even if wording differs. "
                "Every candidate must appear exactly once in the response.\n"
                f"Query: {query}\n"
                f"Candidates: {json.dumps(payload, ensure_ascii=True)}"
            )
            messages: list[ChatCompletionMessageParam] = [
                {
                    "role": "system",
                    "content": "You rerank meme search candidates for a local archive.",
                },
                {"role": "user", "content": prompt},
            ]
            parsed = await _create_json_completion(
                schema_name="meme_rankings",
                schema=RANKING_SCHEMA,
                fallback_instructions=(
                    "Return only a JSON array of objects in the form "
                    '[{"id":123,"score":8.5,"reason":"..."}].'
                ),
                messages=messages,
            )
            return _parse_rankings(parsed, {c["id"] for c in chunk})
        # A missing API key affects every chunk, and the API reports it with its own response.
        except LLMUnavailableError:
            raise
        # Any failure costs only this chunk, so the search still returns the other chunks.
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM rank batch failed: %s", exc)
            return []


async def llm_rank(query: str, candidates: list[dict]) -> list[dict]:
    """Re-rank meme search candidates by semantic relevance using the LLM.

    Scores candidates in chunks of 15 on a 0-10 scale, issuing the chunk
    requests concurrently (bounded by the shared semaphore) so a large shortlist
    does not serialise into minutes of latency.

    Args:
        query: The user's search query.
        candidates: List of meme metadata dicts from FTS search, which must not be empty.

    Returns:
        Rankings of candidates, sorted by descending relevance score, each id appearing once.

    Raises:
        LLMUnavailableError: If OPENAI_API_KEY is not configured.
        LLMRankingError: If the provider ranked no candidate, because each chunk failed or held no usable item.
    """
    chunks = [candidates[idx : idx + 15] for idx in range(0, len(candidates), 15)]
    chunk_results = await asyncio.gather(*(_rank_chunk(query, chunk) for chunk in chunks))

    # Dedupe by id keeping the best score. The prompt asks the model to return
    # each candidate once, but a repeated id would otherwise surface the same
    # meme twice (and collide on React keys) in AI search results.
    best_by_id: dict[int, dict] = {}
    for item in (item for chunk in chunk_results for item in chunk):
        existing = best_by_id.get(item["id"])
        if existing is None or item["score"] > existing["score"]:
            best_by_id[item["id"]] = item
    if not best_by_id:
        raise LLMRankingError
    return sorted(best_by_id.values(), key=lambda x: x["score"], reverse=True)
