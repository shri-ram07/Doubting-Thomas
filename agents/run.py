"""The single typed entry point into any LLM agent.

run_structured() builds a fresh agent + in-memory session, runs it, captures
tool calls and usage, enforces the timeout, parses the final reply with the
given schema, retries once with the validation error appended, and raises
AgentFailure otherwise. Nothing else in the codebase talks to a model.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, ValidationError

from agents.definitions import SPECS, ToolCapture, build_agent
from app.config import get_settings
from domain.models import ToolCall

log = logging.getLogger(__name__)

APP_NAME = "thomas"
USER_ID = "workflow"

# Vertex shared-quota 429s and transient 5xx are the one failure mode that kills an
# otherwise-good run. Every model call in the system funnels through run_structured,
# so retry them here with backoff; they do not consume a schema-validation attempt.
TRANSIENT_MARKERS = (
    "RESOURCE_EXHAUSTED",
    "ResourceExhausted",
    "429",
    "UNAVAILABLE",
    "503",
    "500 INTERNAL",
    "DEADLINE_EXCEEDED",
)
TRANSIENT_BACKOFF_S = (5, 15, 45)


def _is_transient(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}"
    return any(marker in text for marker in TRANSIENT_MARKERS)


class AgentFailure(Exception):
    """The agent could not produce a valid object; partial artifacts attached."""

    def __init__(self, message: str, tool_calls: list[ToolCall], usage: dict):
        self.tool_calls = tool_calls
        self.usage = usage
        super().__init__(message)


def extract_json(text: str) -> str:
    """The JSON object in a model reply: fenced block, or last balanced object."""
    stripped = text.strip()
    if "```" in stripped:
        for chunk in stripped.split("```"):
            candidate = chunk.removeprefix("json").strip()
            if candidate.startswith("{") and candidate.endswith("}"):
                return candidate
    end = stripped.rfind("}")
    if end == -1:
        return stripped
    depth = 0
    in_string = False
    escape = False
    for i in range(end, -1, -1):
        ch = stripped[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "}":
            depth += 1
        elif ch == "{":
            depth -= 1
            if depth == 0:
                return stripped[i : end + 1]
    return stripped


def _accumulate_usage(usage: dict, model: str, usage_metadata) -> None:
    if usage_metadata is None:
        return
    entry = usage.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "calls": 0})
    entry["input_tokens"] += usage_metadata.prompt_token_count or 0
    entry["output_tokens"] += usage_metadata.candidates_token_count or 0
    entry["calls"] += 1


async def _run_turn(runner: Runner, session_id: str, message: str, model: str, usage: dict) -> str:
    final_text = ""
    async for event in runner.run_async(
        user_id=USER_ID,
        session_id=session_id,
        new_message=types.Content(role="user", parts=[types.Part(text=message)]),
    ):
        _accumulate_usage(usage, model, event.usage_metadata)
        if event.content and event.content.parts:
            texts = [part.text for part in event.content.parts if part.text]
            if texts and event.is_final_response():
                final_text = "".join(texts)
    return final_text


async def run_structured[SchemaT: BaseModel](
    agent: str,
    input_text: str,
    schema: type[SchemaT],
    *,
    timeout_s: int | None = None,
    capture_tools: bool = True,
) -> tuple[SchemaT, list[ToolCall], dict]:
    """Run one agent on one input; return (validated object, tool calls, usage)."""
    if agent not in SPECS:
        raise KeyError(f"unknown agent {agent!r}")
    timeout = timeout_s if timeout_s is not None else get_settings().agent_timeout_s
    capture = ToolCapture(agent)
    llm_agent = build_agent(agent, capture)
    session_service = InMemorySessionService()
    runner = Runner(agent=llm_agent, app_name=APP_NAME, session_service=session_service)
    session = await session_service.create_session(
        app_name=APP_NAME, user_id=USER_ID, session_id=uuid.uuid4().hex
    )
    model = getattr(llm_agent.model, "model", None) or str(llm_agent.model)
    usage: dict = {}

    def tool_calls() -> list[ToolCall]:
        return capture.calls if capture_tools else []

    message = input_text
    last_error: Exception | None = None
    attempt = 0
    transient = 0
    while attempt < 2:
        try:
            async with asyncio.timeout(timeout):
                final_text = await _run_turn(runner, session.id, message, model, usage)
        except TimeoutError:
            raise AgentFailure(
                f"{agent}: timed out after {timeout}s (attempt {attempt + 1})",
                tool_calls(),
                usage,
            ) from None
        except AgentFailure:
            raise
        except Exception as exc:
            if _is_transient(exc) and transient < len(TRANSIENT_BACKOFF_S):
                delay = TRANSIENT_BACKOFF_S[transient]
                transient += 1
                log.warning(
                    "agent %s hit a transient model error (%s); retrying in %ss", agent, exc, delay
                )
                await asyncio.sleep(delay)
                continue
            raise AgentFailure(f"{agent}: run failed: {exc}", tool_calls(), usage) from exc
        attempt += 1
        try:
            obj = schema.model_validate_json(extract_json(final_text))
            return obj, tool_calls(), usage
        except ValidationError as exc:
            last_error = exc
            log.warning("agent %s output failed validation (attempt %d)", agent, attempt)
            message = (
                f"Your reply failed schema validation:\n{exc}\n"
                f"Reply again with ONLY the corrected JSON object matching the "
                f"{schema.__name__} schema."
            )
    raise AgentFailure(
        f"{agent}: output failed schema validation twice: {last_error}", tool_calls(), usage
    )


async def embed_text(text: str) -> list[float]:
    """Embedding for recurrence matching. The only other model call in the system."""
    from google import genai

    settings = get_settings()
    if settings.google_genai_use_vertexai:
        client = genai.Client(
            vertexai=True,
            project=settings.google_cloud_project,
            location=settings.google_cloud_model_location,
        )
    else:
        client = genai.Client()
    result = await asyncio.to_thread(
        client.models.embed_content, model=settings.model_embedding, contents=text
    )
    return list(result.embeddings[0].values)
