"""run.py logic with the model stubbed out (no network)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

import agents.run as run_mod
from agents.run import AgentFailure, extract_json, run_structured


class Sample(BaseModel):
    value: int
    label: str


GOOD = '{"value": 3, "label": "ok"}'


def test_extract_json_plain():
    assert extract_json(GOOD) == GOOD


def test_extract_json_fenced():
    assert extract_json(f"Here you go:\n```json\n{GOOD}\n```") == GOOD


def test_extract_json_trailing_object_after_prose():
    text = f"I checked 14 people {{in scope}} carefully.\nFinal report:\n{GOOD}"
    assert extract_json(text) == GOOD


def test_extract_json_nested_braces():
    nested = '{"value": 1, "label": "a {weird} one"}'
    assert extract_json(f"prose\n{nested}") == nested


class _Turns:
    """Replaces _run_turn with scripted replies."""

    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.messages: list[str] = []

    async def __call__(self, runner, session_id, message, model, usage):
        self.messages.append(message)
        usage.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "calls": 0})
        usage[model]["calls"] += 1
        return self.replies.pop(0)


@pytest.fixture
def scripted(monkeypatch):
    def install(replies: list[str]) -> _Turns:
        turns = _Turns(replies)
        monkeypatch.setattr(run_mod, "_run_turn", turns)
        return turns

    return install


async def test_valid_output_first_try(scripted):
    turns = scripted([GOOD])
    obj, tool_calls, usage = await run_structured("adjudicator", "input", Sample)
    assert obj == Sample(value=3, label="ok")
    assert tool_calls == []
    assert len(turns.messages) == 1
    assert sum(u["calls"] for u in usage.values()) == 1


async def test_invalid_then_valid_retries_once_with_error_appended(scripted):
    turns = scripted(['{"value": "not-an-int"}', GOOD])
    obj, _, _ = await run_structured("adjudicator", "input", Sample)
    assert obj.value == 3
    assert len(turns.messages) == 2
    assert "failed schema validation" in turns.messages[1]
    assert "Sample" in turns.messages[1]


async def test_invalid_twice_raises_agent_failure(scripted):
    scripted(['not json at all', 'still not json'])
    with pytest.raises(AgentFailure, match="twice"):
        await run_structured("adjudicator", "input", Sample)


async def test_unknown_agent_rejected(scripted):
    with pytest.raises(KeyError):
        await run_structured("nonexistent", "input", Sample)


async def test_runner_exception_becomes_agent_failure(monkeypatch):
    async def boom(runner, session_id, message, model, usage):
        raise RuntimeError("vertex unavailable")

    monkeypatch.setattr(run_mod, "_run_turn", boom)
    with pytest.raises(AgentFailure, match="vertex unavailable"):
        await run_structured("adjudicator", "input", Sample)


async def test_timeout_becomes_agent_failure(monkeypatch):
    import asyncio

    async def slow(runner, session_id, message, model, usage):
        await asyncio.sleep(10)

    monkeypatch.setattr(run_mod, "_run_turn", slow)
    with pytest.raises(AgentFailure, match="timed out"):
        await run_structured("adjudicator", "input", Sample, timeout_s=0)


async def test_transient_429_is_retried_without_costing_a_validation_attempt(monkeypatch):
    monkeypatch.setattr(run_mod, "TRANSIENT_BACKOFF_S", (0, 0, 0))
    calls: list[str] = []

    async def flaky(runner, session_id, message, model, usage):
        calls.append(message)
        if len(calls) == 1:
            raise RuntimeError("429 RESOURCE_EXHAUSTED. quota")
        return GOOD

    monkeypatch.setattr(run_mod, "_run_turn", flaky)
    obj, _, _ = await run_structured("adjudicator", "input", Sample)
    assert obj.value == 3
    # the retry resends the original input, not a validation-correction message
    assert calls == ["input", "input"]


async def test_transient_retries_give_up_and_raise(monkeypatch):
    monkeypatch.setattr(run_mod, "TRANSIENT_BACKOFF_S", (0, 0))
    attempts = 0

    async def always_429(runner, session_id, message, model, usage):
        nonlocal attempts
        attempts += 1
        raise RuntimeError("429 RESOURCE_EXHAUSTED. quota")

    monkeypatch.setattr(run_mod, "_run_turn", always_429)
    with pytest.raises(AgentFailure, match="RESOURCE_EXHAUSTED"):
        await run_structured("adjudicator", "input", Sample)
    assert attempts == 3  # initial + 2 backoff retries
