from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List

from google.adk.artifacts.in_memory_artifact_service import InMemoryArtifactService
from google.adk.cli.utils.envs import load_dotenv_for_agent
from google.adk.memory.in_memory_memory_service import InMemoryMemoryService
from google.adk.runners import Runner
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.utils.context_utils import Aclosing
from google.genai import types
from dotenv import load_dotenv

_RUNNER: Runner | None = None
_RUNNER_LOCK = threading.Lock()


def _get_runner() -> Runner:
    global _RUNNER
    if _RUNNER is not None:
        return _RUNNER

    agents_dir = Path(__file__).resolve().parents[1]
    web_app_env = agents_dir / "web_app" / ".env"
    if web_app_env.exists():
        load_dotenv(str(web_app_env), override=False)
    load_dotenv_for_agent("support_agent", str(agents_dir))

    from . import agent as support_agent

    app = support_agent.app
    if app is None:
        from google.adk.apps import App

        app = App(name="support_agent", root_agent=support_agent.root_agent)

    _RUNNER = Runner(
        app=app,
        session_service=InMemorySessionService(),
        artifact_service=InMemoryArtifactService(),
        memory_service=InMemoryMemoryService(),
        auto_create_session=True,
    )
    return _RUNNER


async def run_agent_events_async(
    *, user_id: str, session_id: str, user_text: str
) -> List[Any]:
    runner = _get_runner()
    message = types.Content(role="user", parts=[types.Part(text=user_text)])
    async with Aclosing(
        runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=message,
        )
    ) as agen:
        return [event async for event in agen]


def run_agent_events_sync(
    *, user_id: str, session_id: str, user_text: str
) -> List[Any]:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError(
            "run_agent_events_sync cannot be called from an active event loop."
        )
    with _RUNNER_LOCK:
        return asyncio.run(
            run_agent_events_async(
                user_id=user_id,
                session_id=session_id,
                user_text=user_text,
            )
        )


def extract_json_from_events(events: Iterable[Any]) -> Dict[str, Any]:
    def _try_parse_json(text: str) -> Dict[str, Any] | None:
        if not text:
            return None
        candidate = text.strip()
        if not candidate:
            return None

        if candidate.startswith("```"):
            first_newline = candidate.find("\n")
            if first_newline != -1:
                candidate = candidate[first_newline + 1 :]
            if candidate.endswith("```"):
                candidate = candidate[: -3]
            candidate = candidate.strip()

        decoder = json.JSONDecoder()
        for i, ch in enumerate(candidate):
            if ch != "{":
                continue
            try:
                obj, _ = decoder.raw_decode(candidate[i:])
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
        return None

    all_text_chunks: List[str] = []
    for event in reversed(list(events)):
        content = getattr(event, "content", None)
        if not content or not getattr(content, "parts", None):
            continue
        combined = ""
        for part in content.parts:
            text = getattr(part, "text", "") or ""
            if text:
                combined += text
                all_text_chunks.append(text)
        parsed = _try_parse_json(combined)
        if parsed:
            return parsed

    parsed = _try_parse_json("\n".join(all_text_chunks))
    if parsed:
        return parsed
    return {}
