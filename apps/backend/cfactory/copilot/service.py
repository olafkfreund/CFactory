"""Agentic pipeline copilot — scaffold (#13).

A read-first LLM layer that reasons over the WorkItem store. ``ask()`` builds a
compact snapshot of the board and asks Claude to answer questions like "where is
feature #142 and why is it stuck".

The actual LLM call goes through a **runner seam** (``AgentRunner``) so tests
stay hermetic — they inject a fake runner and never touch the SDK, network, or
an API key. The default runner is the live integration point (Claude Agent SDK).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

import httpx

from cfactory.config import Settings, get_settings
from cfactory.store import WorkItemStore, get_store

from .anomalies import anomalies_summary_line
from .tools import rollups_summary_line

logger = logging.getLogger(__name__)

# (question, context, system_prompt) -> answer text
AgentRunner = Callable[[str, str, str], str]

SYSTEM_PROMPT = (
    "You are the CFactory pipeline copilot. You observe an autonomous software "
    "factory whose units of work thread across three services — PFactory (plan), "
    "AIFactory (code), TFactory (test) — correlated by GitHub issue number.\n\n"
    "Answer the user's question using ONLY the board snapshot provided. Be concise, "
    "cite correlation keys (e.g. #142), and when a unit looks stuck name the stage "
    "and last status. If the snapshot doesn't contain the answer, say so plainly."
)

_MAX_ITEMS = 100


@dataclass
class CopilotAnswer:
    answer: str
    work_items_considered: int


def build_board_snapshot(store: WorkItemStore, *, limit: int = _MAX_ITEMS) -> str:
    """A compact, LLM-friendly text snapshot of the WorkItem board."""
    items = store.list()[:limit]
    if not items:
        return "(no work items)"
    lines = []
    for wi in items:

        def slot(s):
            return f"{s.status or '-'}" + (f"/{s.phase}" if s.phase else "")

        lines.append(
            f"#{wi.correlation_key} {wi.title or ''}".rstrip()
            + f" | plan(pfactory)={slot(wi.pfactory)}"
            + f" | code(aifactory)={slot(wi.aifactory)}"
            + f" | test(tfactory)={slot(wi.tfactory)}"
            + f" | events={len(wi.timeline)}"
        )
    return "\n".join(lines)


def _default_runner(model: str) -> AgentRunner:
    """Live runner backed by the Claude Agent SDK.

    Isolated behind the seam and lazily imported, so the test suite needs
    neither the SDK nor ANTHROPIC_API_KEY. Verify on a real host.
    """

    def run(question: str, context: str, system_prompt: str) -> str:
        import anyio  # noqa: PLC0415 — lazy on purpose, see the docstring above
        from claude_agent_sdk import (  # noqa: PLC0415 — same
            ClaudeAgentOptions,
            ClaudeSDKClient,
        )

        prompt = f"Board snapshot:\n{context}\n\nQuestion: {question}"

        async def _ask() -> str:
            text_parts: list[str] = []
            options = ClaudeAgentOptions(system_prompt=system_prompt, model=model, max_turns=1)
            async with ClaudeSDKClient(options=options) as client:
                await client.query(prompt)
                async for message in client.receive_response():
                    for block in getattr(message, "content", None) or []:
                        text = getattr(block, "text", None)
                        if text:
                            text_parts.append(text)
            return "".join(text_parts).strip() or "(no response)"

        return anyio.run(_ask)

    return run


_OPENAI_PROVIDERS = frozenset({"ollama", "openai", "openai_compatible"})


def _gateway(settings: Settings) -> tuple[str, str]:
    return (
        settings.model_gateway_url.strip().rstrip("/"),
        (settings.model_gateway_token or "").strip(),
    )


def _openai_compatible_runner(base_url: str, api_key: str | None, model: str) -> AgentRunner:
    """Runner for any OpenAI-compatible chat endpoint — e.g. Ollama Cloud (#59).

    POSTs to ``{base_url}/chat/completions`` with ``Authorization: Bearer`` (the
    key stays in this process, never reaching the browser). ``base_url`` includes
    the ``/v1`` suffix. Synchronous httpx call — the copilot already runs in a
    threadpool.
    """

    def run(question: str, context: str, system_prompt: str) -> str:
        url = base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Board snapshot:\n{context}\n\nQuestion: {question}"},
            ],
            "stream": False,
        }
        resp = httpx.post(url, json=payload, headers=headers, timeout=60.0)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") if isinstance(data, dict) else None
        if not choices:
            return "(no response)"
        return (choices[0].get("message", {}).get("content") or "").strip() or "(no response)"

    return run


def make_runner(settings: Settings) -> AgentRunner:
    """Pick the copilot runner from ``copilot_provider``: Ollama Cloud / any
    OpenAI-compatible endpoint, else the default Claude Agent SDK runner."""
    provider = (settings.copilot_provider or "claude").lower()
    if provider in _OPENAI_PROVIDERS:
        url, token = _gateway(settings)
        if url:
            if not token:

                def missing_token(_question: str, _context: str, _system_prompt: str) -> str:
                    raise RuntimeError("model gateway token is not configured")

                return missing_token
            return _openai_compatible_runner(f"{url}/v1", token, settings.copilot_model)
        return _openai_compatible_runner(
            settings.ollama_cloud_base_url, settings.ollama_api_key, settings.copilot_model
        )
    return _default_runner(settings.copilot_model)


def provider_status(settings: Settings | None = None) -> dict[str, object]:
    """Describe the provider. Gateway reachability only means its process answers;
    otherwise probe ``{base}/models`` for OpenAI-compatible endpoints. Best-effort:
    a failure is reported, never raised."""
    settings = settings or get_settings()
    provider = (settings.copilot_provider or "claude").lower()
    out: dict[str, object] = {"provider": provider, "model": settings.copilot_model}
    gateway_url, gateway_token = _gateway(settings)
    if gateway_url:
        out.update(gateway=True, has_key=bool(gateway_token))
        try:
            resp = httpx.get(f"{gateway_url}/healthz", timeout=10.0)
            resp.raise_for_status()
            out["reachable"] = True
        except Exception:
            logger.exception("[cfactory] model gateway probe failed provider=%s", provider)
            out["reachable"] = False
            out["error"] = "gateway probe failed"
        return out
    # Probe the OpenAI-compatible endpoint when it's the active provider OR a key
    # is configured — so the cockpit can verify Ollama Cloud is reachable before
    # switching the copilot over to it (ask #4 in #59).
    if provider not in _OPENAI_PROVIDERS and not settings.ollama_api_key:
        return {**out, "reachable": None}
    out["base_url"] = settings.ollama_cloud_base_url
    out["has_key"] = bool(settings.ollama_api_key)
    try:
        url = settings.ollama_cloud_base_url.rstrip("/") + "/models"
        headers = (
            {"Authorization": f"Bearer {settings.ollama_api_key}"}
            if settings.ollama_api_key
            else {}
        )
        resp = httpx.get(url, headers=headers, timeout=10.0)
        resp.raise_for_status()
        data = resp.json()
        rows = data.get("data", []) if isinstance(data, dict) else []
        out["reachable"] = True
        out["models"] = [r.get("id") for r in rows if isinstance(r, dict)][:50]
    except Exception:  # surface, don't crash — logged and reported as unreachable
        logger.exception("[cfactory] copilot provider probe failed provider=%s", provider)
        out["reachable"] = False
        out["error"] = "provider probe failed"
    return out


class Copilot:
    """Read-only Q&A copilot over the WorkItem board."""

    def __init__(
        self,
        store: WorkItemStore,
        *,
        runner: AgentRunner | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._store = store
        self._settings = settings or get_settings()
        self._runner = runner or make_runner(self._settings)

    def ask(self, question: str, store: WorkItemStore | None = None) -> CopilotAnswer:
        """``store`` is the board to answer from, the copilot's own by default."""
        board = self._store if store is None else store
        items = board.list()
        context = (
            f"{rollups_summary_line(board)}\n"
            f"{anomalies_summary_line(board)}\n\n"
            f"{build_board_snapshot(board)}"
        )
        answer = self._runner(question, context, SYSTEM_PROMPT)
        return CopilotAnswer(answer=answer, work_items_considered=len(items))


@cache
def get_copilot() -> Copilot:
    return Copilot(get_store())


def reset_copilot() -> None:
    """Drop the cached copilot so the next ``get_copilot()`` rebuilds its runner
    from current settings — called after the provider/model is changed at runtime."""
    get_copilot.cache_clear()
