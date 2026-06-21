"""Issue 027 — LLM client (Pydantic-AI + ASI:One, optional/lazy).

A single, typed LLM client used by every conversational agent (Issue 026
contract). Backed by ASI:One (OpenAI-compatible) via Pydantic-AI, with a
deterministic :class:`MockLlmClient` for tests and a graceful fallback when the
optional deps/credentials are absent.

Hard constraints (see Issue 027):

* ``pydantic-ai`` is an OPTIONAL, lazily-imported dependency (the ``[llm]``
  extra, NOT a core dependency). Importing this module MUST NOT raise when it is
  absent — the :class:`Asi1LlmClient` only imports it inside ``complete``.
* No network/credentials at import time or in tests.
* Per-call timeout + bounded retries; on any failure raise :class:`LlmError`.

Tool calling
------------
ASI:One is OpenAI-compatible. Native function calling can be unreliable across
OpenAI-compatible providers, so this client uses the **JSON-mode fallback**
documented in Issue 027 (reusing the parse pattern from
:mod:`lifelink.orchestrator.llm_negotiation`): when tools are supplied, their
schemas are injected into the system prompt and the model is asked to reply with
a JSON envelope of ``tool_calls``. The response text is parsed tolerantly (code
fences stripped, single-call and multi-call shapes accepted). When no tools are
supplied the raw text is returned untouched.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

# ASI:One defaults (OpenAI-compatible).
DEFAULT_ASI1_BASE_URL = "https://api.asi1.ai/v1"
DEFAULT_ASI1_MODEL = "asi1-mini"

# Per-call timeout (seconds) and bounded retry count. On exhaustion we raise
# LlmError so callers can fall back to the deterministic path.
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 2


class LlmError(Exception):
    """Raised on LLM timeout/error so callers can fall back deterministically."""


# --------------------------------------------------------------------------- #
# Tool structural type (forward-compatible with Issue 028's Tool dataclass)
# --------------------------------------------------------------------------- #


@runtime_checkable
class Tool(Protocol):
    """Structural shape of a tool accepted by :meth:`LlmClient.complete`.

    Issue 028 defines ``@dataclass Tool(name, description, params_schema,
    handler)``. This Protocol matches that shape structurally so a 028
    ``Tool`` instance satisfies it without this module importing 028 (which is
    a separate, parallel-safe issue). At runtime any object exposing these
    attributes is accepted.
    """

    name: str
    description: str
    params_schema: dict[str, Any]
    handler: Callable[..., Any]


# --------------------------------------------------------------------------- #
# Message + response dataclasses
# --------------------------------------------------------------------------- #


@dataclass
class LlmMessage:
    """A single chat message.

    Attributes
    ----------
    role
        One of ``"system"``, ``"user"``, ``"assistant"``, or ``"tool"``.
    content
        The message text.
    tool_call
        For ``role="assistant"``: the tool invocation the assistant made, as a
        dict (e.g. ``{"name": ..., "arguments": {...}}``). ``None`` otherwise.
    tool_result
        For ``role="tool"``: the result of a prior tool call. ``None`` otherwise.
    """

    role: str
    content: str = ""
    tool_call: dict[str, Any] | None = None
    tool_result: Any | None = None


@dataclass
class LlmToolCall:
    """A parsed tool call extracted from an LLM response."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class LlmResponse:
    """An LLM completion result.

    Attributes
    ----------
    text
        The natural-language text of the response (raw model output, including
        any JSON tool-call envelope when tools were requested).
    tool_calls
        Parsed tool calls (empty when no tools were requested or the model did
        not emit a parseable tool-call envelope).
    """

    text: str = ""
    tool_calls: list[LlmToolCall] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Client Protocol
# --------------------------------------------------------------------------- #


@runtime_checkable
class LlmClient(Protocol):
    """The shared LLM client contract (Issue 026).

    Implementations MUST:

    * be safe to construct without network/credentials;
    * raise :class:`LlmError` on timeout/error so callers can fall back.
    """

    def complete(
        self,
        messages: list[LlmMessage],
        tools: list[Tool] | None = None,
    ) -> LlmResponse: ...


# --------------------------------------------------------------------------- #
# MockLlmClient — deterministic, scriptable, no network
# --------------------------------------------------------------------------- #


@dataclass
class MockLlmClient:
    """Deterministic, scriptable LLM client for tests and offline demos.

    Responses are returned in scripted order. When the script is exhausted the
    ``default`` response is returned; if neither is set, a deterministic echo of
    the last user message is returned so the client never raises unexpectedly.

    Set ``fail_with`` to force every ``complete`` call to raise :class:`LlmError`
    (the forced-error path exercised by the test suite).
    """

    responses: list[LlmResponse] = field(default_factory=list)
    default: LlmResponse | None = None
    fail_with: Exception | None = None
    _index: int = field(default=0, init=False, repr=False)

    @classmethod
    def from_text(cls, text: str, tool_calls: list[LlmToolCall] | None = None) -> MockLlmClient:
        """Convenience builder for a single scripted text (+ tool calls) response."""
        return cls(default=LlmResponse(text=text, tool_calls=list(tool_calls or [])))

    def complete(
        self,
        messages: list[LlmMessage],
        tools: list[Tool] | None = None,
    ) -> LlmResponse:
        if self.fail_with is not None:
            raise LlmError(str(self.fail_with)) from self.fail_with
        if self._index < len(self.responses):
            response = self.responses[self._index]
            self._index += 1
            return response
        if self.default is not None:
            return self.default
        # Deterministic fallback: echo the last user message content.
        last_user = next((m for m in reversed(messages) if m.role == "user"), None)
        return LlmResponse(text=last_user.content if last_user else "")


# --------------------------------------------------------------------------- #
# Asi1LlmClient — Pydantic-AI + ASI:One (OpenAI-compatible)
# --------------------------------------------------------------------------- #


@dataclass
class Asi1LlmClient:
    """LLM client backed by ASI:One via Pydantic-AI.

    ``pydantic-ai`` is imported lazily inside :meth:`complete`; constructing
    this client never imports it and never touches the network. The client is
    only selected by :func:`get_llm_client` when both ``ASI1_API_KEY`` and
    ``pydantic-ai`` are available.

    Per-call ``timeout`` + bounded ``max_retries``; on any failure (import
    missing, no key, timeout, provider error) raises :class:`LlmError`.
    """

    api_key: str | None = None
    base_url: str = DEFAULT_ASI1_BASE_URL
    model: str = DEFAULT_ASI1_MODEL
    timeout: float = DEFAULT_TIMEOUT
    max_retries: int = DEFAULT_MAX_RETRIES

    def __post_init__(self) -> None:
        if self.api_key is None:
            self.api_key = os.environ.get("ASI1_API_KEY")
        if not self.base_url:
            self.base_url = os.environ.get("ASI1_BASE_URL") or DEFAULT_ASI1_BASE_URL
        if not self.model:
            self.model = os.environ.get("ASI1_MODEL") or DEFAULT_ASI1_MODEL

    def complete(
        self,
        messages: list[LlmMessage],
        tools: list[Tool] | None = None,
    ) -> LlmResponse:
        try:
            from pydantic_ai import Agent
            from pydantic_ai.models.openai import OpenAIModel
            from pydantic_ai.providers.openai import OpenAIProvider
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise LlmError(
                "pydantic-ai is not installed; install with `pip install -e .[llm]`",
            ) from exc

        if not self.api_key:
            raise LlmError("ASI1_API_KEY is not set; cannot call ASI:One")

        system_prompt, user_prompt = _flatten_messages(messages, tools)
        model = OpenAIModel(
            self.model,
            provider=OpenAIProvider(api_key=self.api_key, base_url=self.base_url),
        )
        agent = Agent(model, system_prompt=system_prompt, output_type=str)

        last_exc: Exception | None = None
        attempts = max(0, self.max_retries) + 1
        for _ in range(attempts):
            try:
                # Run the async agent to completion, safe whether or not an event
                # loop is already running (e.g. inside Agentverse async handlers).
                output = self._run_blocking(agent, user_prompt, self.timeout)
            except LlmError:
                raise
            except Exception as exc:  # noqa: BLE001 - any provider failure is retryable -> LlmError
                last_exc = exc
                continue
            return _parse_response(output, tools)

        raise LlmError(
            f"ASI:One call failed after {attempts} attempt(s): {last_exc}",
        ) from last_exc

    def _run_blocking(self, agent: Any, prompt: str, timeout: float) -> str:
        """Drive the async agent to completion from a synchronous context.

        Safe whether or not an event loop is already running: when called from
        inside a running loop (e.g. an Agentverse async handler), the coroutine
        is executed in a worker thread with its own loop to avoid
        ``asyncio.run() cannot be called from a running event loop``. The
        loop-detection ``RuntimeError`` is isolated here so that provider
        failures (which may themselves be ``RuntimeError``) propagate to the
        retry/``LlmError`` handling in :meth:`complete`.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No running loop in this thread - drive the coroutine directly.
            return asyncio.run(_run_agent_with_timeout(agent, prompt, timeout))
        # A loop is already running: offload to a worker thread (which has no loop).
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                lambda: asyncio.run(_run_agent_with_timeout(agent, prompt, timeout))
            )
            return future.result()


async def _run_agent_with_timeout(agent: Any, prompt: str, timeout: float) -> str:
    """Run a Pydantic-AI agent with a hard asyncio timeout; raise LlmError on timeout."""
    try:
        result = await asyncio.wait_for(agent.run(prompt), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise LlmError(f"ASI:One call timed out after {timeout}s") from exc
    return result.output


# --------------------------------------------------------------------------- #
# Helpers — message flattening + JSON-mode tool-call parsing
# --------------------------------------------------------------------------- #


def _flatten_messages(
    messages: list[LlmMessage],
    tools: list[Tool] | None,
) -> tuple[str, str]:
    """Flatten the message list into (system_prompt, user_prompt) for the agent.

    Pydantic-AI's ``Agent.run`` takes a single user prompt plus a static system
    prompt; we compose both from the structured message history so the model
    sees the full conversation context. When tools are supplied, their schemas
    are injected into the system prompt as the JSON-mode tool-calling contract.
    """
    system_parts: list[str] = []
    convo_lines: list[str] = []
    for m in messages:
        if m.role == "system":
            if m.content:
                system_parts.append(m.content)
        elif m.role == "tool":
            name = (m.tool_call or {}).get("name", "tool")
            convo_lines.append(f"Tool result ({name}): {json.dumps(m.tool_result, default=str)}")
        elif m.role == "assistant":
            if m.tool_call:
                convo_lines.append(f"Assistant called tool: {json.dumps(m.tool_call)}")
            elif m.content:
                convo_lines.append(f"Assistant: {m.content}")
        else:  # user (default)
            if m.content:
                convo_lines.append(f"User: {m.content}")

    if tools:
        tool_spec = [
            {"name": t.name, "description": t.description, "parameters": t.params_schema}
            for t in tools
        ]
        system_parts.append(
            "You may call tools to take actions. When calling a tool, reply with "
            "ONLY the JSON object, no prose. Use one of these shapes:\n"
            '{"tool_calls": [{"name": "<tool>", "arguments": {...}}]}\n'
            'or a single call:\n'
            '{"name": "<tool>", "arguments": {...}}\n'
            "If you do not need to call a tool, reply with natural language only.\n"
            f"Available tools: {json.dumps(tool_spec)}",
        )

    system_prompt = "\n\n".join(system_parts)
    user_prompt = "\n".join(convo_lines) or "(no content)"
    return system_prompt, user_prompt


def _extract_json(text: str) -> Any:
    """Tolerantly extract a JSON object from a model response.

    Reuses the parse pattern from :mod:`lifelink.orchestrator.llm_negotiation`:
    strips surrounding code fences and tolerates a leading ``json`` label.
    Handles fenced, prose-wrapped, and string-encoded arguments.
    Returns the parsed object (dict/list) or ``None`` when unparseable.
    """
    candidate = text.strip()
    if not candidate:
        return None

    # Try handling string-encoded JSON first (e.g., '{"name": "..."}' as a string)
    if candidate.startswith('"') and candidate.endswith('"') and candidate.count('"') == 2:
        try:
            # Remove outer quotes and unescape
            unescaped = json.loads(candidate)
            if isinstance(unescaped, str):
                # Try parsing the unescaped string as JSON
                try:
                    return json.loads(unescaped)
                except json.JSONDecodeError:
                    pass
        except json.JSONDecodeError:
            pass

    # Handle code fences (```json ... ``` or ``` ... ```)
    if candidate.startswith("```"):
        # Find the closing fence
        fence_end = candidate.find("```", 3)
        if fence_end != -1:
            candidate = candidate[3:fence_end].strip()
        else:
            # No closing fence, strip all backticks
            candidate = candidate.strip("`")
        # Remove leading "json" label if present
        if candidate.lower().startswith("json"):
            candidate = candidate[4:].strip()
    else:
        candidate = candidate.strip()

    # If there's prose around the JSON, try to locate the first {...} block.
    if not candidate.startswith("{"):
        start = candidate.find("{")
        if start == -1:
            return None
        candidate = candidate[start:]

    # Try parsing as-is
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass

    # Try trimming to the last balanced brace
    end = candidate.rfind("}")
    if end > 0:
        try:
            return json.loads(candidate[: end + 1])
        except json.JSONDecodeError:
            pass

    return None


def _parse_response(text: str, tools: list[Tool] | None) -> LlmResponse:
    """Build an :class:`LlmResponse`, parsing tool calls when tools were offered."""
    response = LlmResponse(text=text)
    if not tools:
        return response
    parsed = _extract_json(text)
    if not isinstance(parsed, dict):
        return response
    raw_calls: list[Any] = []
    if isinstance(parsed.get("tool_calls"), list):
        raw_calls = parsed["tool_calls"]
    elif "name" in parsed:
        raw_calls = [parsed]
    calls: list[LlmToolCall] = []
    for entry in raw_calls:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        arguments = entry.get("arguments", {})
        # Handle string-encoded arguments (e.g., arguments: "{\"key\": \"value\"}")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        calls.append(LlmToolCall(name=name, arguments=arguments))
    response.tool_calls = calls
    return response


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #


def _pydantic_ai_available() -> bool:
    """True when ``pydantic-ai`` is importable. Never raises."""
    try:
        import pydantic_ai  # noqa: F401
    except ImportError:
        return False
    return True


def get_llm_client() -> LlmClient:
    """Return the best available :class:`LlmClient`.

    Returns :class:`Asi1LlmClient` when both ``ASI1_API_KEY`` and ``pydantic-ai``
    are available; otherwise returns :class:`MockLlmClient` and logs which
    missing precondition caused the fallback. Never raises, never touches the
    network.
    """
    api_key = os.environ.get("ASI1_API_KEY")
    if not api_key:
        logger.info("ASI1_API_KEY not set; using MockLlmClient (offline fallback).")
        return MockLlmClient()
    if not _pydantic_ai_available():
        logger.info("pydantic-ai not installed; using MockLlmClient (offline fallback).")
        return MockLlmClient()
    model_name = os.environ.get("ASI1_MODEL", DEFAULT_ASI1_MODEL)
    logger.info(
        "ASI1_API_KEY + pydantic-ai available; using Asi1LlmClient (model=%s).", model_name,
    )
    return Asi1LlmClient(api_key=api_key)
