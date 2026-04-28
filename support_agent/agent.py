from __future__ import annotations

import json
import os
from pathlib import Path

from google.adk.agents import LlmAgent, SequentialAgent

try:
    from google.adk.apps import App
except Exception:  # pragma: no cover - optional for older ADK versions
    App = None

from .tools import (
    kb_search,
    kb_get,
    customer_lookup,
    ticket_update,
    create_escalation,
)

BASE_DIR = Path(__file__).parent
MODEL_NAME = (
    os.getenv("MODEL_NAME")
    or os.getenv("GEMINI_MODEL")
    or "groq/llama3-70b-8192"
)
AUTO_WRITEBACK = os.getenv("AUTO_WRITEBACK", "false").lower() in {"1", "true", "yes"}
ENABLE_EXTRACT_TOOLS = os.getenv("ENABLE_EXTRACT_TOOLS", "false").lower() in {"1", "true", "yes"}
ONE_SHOT_MODE = os.getenv("ONE_SHOT_MODE", "false").lower() in {"1", "true", "yes"}


def _load_text(relative_path: str) -> str:
    return (BASE_DIR / relative_path).read_text(encoding="utf-8")


def _load_json(relative_path: str) -> dict:
    return json.loads(_load_text(relative_path))


def _format_taxonomy(taxonomy: dict) -> str:
    lines = []
    for entry in taxonomy.get("categories", []):
        category = entry.get("category", "")
        subcategories = ", ".join(entry.get("subcategories", []))
        lines.append(f"- {category}: {subcategories}")
    return "\n".join(lines)


def _render(template: str) -> str:
    return (
        template
        .replace("__ISSUE_TAXONOMY__", _format_taxonomy(ISSUE_TAXONOMY))
        .replace("__PRIORITY_RULES__", json.dumps(PRIORITY_RULES, indent=2))
        .replace("__ESCALATION_RULES__", json.dumps(ESCALATION_RULES, indent=2))
        .replace("__OUTPUT_SCHEMA__", json.dumps(OUTPUT_SCHEMA, indent=2))
        .replace("__AUTO_WRITEBACK__", "true" if AUTO_WRITEBACK else "false")
    )


ISSUE_TAXONOMY = _load_json("config/issue_taxonomy.json")
PRIORITY_RULES = _load_json("config/priority_rules.json")
ESCALATION_RULES = _load_json("config/escalation_rules.json")
OUTPUT_SCHEMA = _load_json("schemas/output.schema.json")

EXTRACT_PROMPT = _load_text("prompts/extract.txt")
CLASSIFY_PROMPT = _render(_load_text("prompts/classify.txt"))
KB_PROMPT = _load_text("prompts/kb.txt")
ESCALATE_PROMPT = _render(_load_text("prompts/escalate.txt"))
DRAFT_PROMPT = _load_text("prompts/draft.txt")
FINAL_PROMPT = _render(_load_text("prompts/final.txt"))
ONE_SHOT_PROMPT = _render(_load_text("prompts/one_shot.txt"))

extract_tools = [customer_lookup] if ENABLE_EXTRACT_TOOLS else []

extract_agent = LlmAgent(
    name="ExtractAgent",
    model=MODEL_NAME,
    instruction=EXTRACT_PROMPT,
    tools=extract_tools,
    output_key="extracted",
)

classify_agent = LlmAgent(
    name="ClassifyAgent",
    model=MODEL_NAME,
    instruction=CLASSIFY_PROMPT,
    output_key="analysis_block",
)

kb_agent = LlmAgent(
    name="KBRetrievalAgent",
    model=MODEL_NAME,
    instruction=KB_PROMPT,
    tools=[kb_search, kb_get],
    output_key="kb_solution",
)

escalation_agent = LlmAgent(
    name="EscalationAgent",
    model=MODEL_NAME,
    instruction=ESCALATE_PROMPT,
    output_key="escalation_note",
)

draft_agent = LlmAgent(
    name="DraftAgent",
    model=MODEL_NAME,
    instruction=DRAFT_PROMPT,
    output_key="reply_draft",
)

final_tools = [ticket_update, create_escalation] if AUTO_WRITEBACK else []

final_agent = LlmAgent(
    name="FinalComposer",
    model=MODEL_NAME,
    instruction=FINAL_PROMPT,
    tools=final_tools,
    output_key="final_output",
)

one_shot_agent = LlmAgent(
    name="OneShotSupportAgent",
    model=MODEL_NAME,
    instruction=ONE_SHOT_PROMPT,
    output_key="final_output",
)

if ONE_SHOT_MODE:
    root_agent = one_shot_agent
else:
    root_agent = SequentialAgent(
        name="SupportResolutionPipeline",
        description=(
            "Extract signals, classify issue, retrieve KB, decide escalation, "
            "draft reply, and produce final JSON."
        ),
        sub_agents=[
            extract_agent,
            classify_agent,
            kb_agent,
            escalation_agent,
            draft_agent,
            final_agent,
        ],
    )

# Optional App wrapper (recommended by ADK CLI for newer versions).
app = App(name="support_agent", root_agent=root_agent) if App else None
