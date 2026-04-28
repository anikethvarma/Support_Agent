from __future__ import annotations

from typing import Any, Dict, List
import os

from . import live_tools, mock_tools

_USE_MOCK = os.getenv("USE_MOCK_TOOLS", "true").lower() not in {"0", "false", "no"}

if _USE_MOCK:
    kb_search = mock_tools.kb_search
    kb_get = mock_tools.kb_get
    customer_lookup = mock_tools.customer_lookup
    ticket_update = mock_tools.ticket_update
    create_escalation = mock_tools.create_escalation
else:
    kb_search = live_tools.kb_search
    kb_get = live_tools.kb_get
    customer_lookup = live_tools.customer_lookup
    ticket_update = live_tools.ticket_update
    create_escalation = live_tools.create_escalation

__all__ = [
    "kb_search",
    "kb_get",
    "customer_lookup",
    "ticket_update",
    "create_escalation",
]
