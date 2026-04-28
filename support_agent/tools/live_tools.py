from __future__ import annotations

from typing import Any, Dict, List


def kb_search(query: str, top_k: int = 5, filters: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
    raise NotImplementedError("Implement kb_search against your KB index")


def kb_get(article_id: str) -> Dict[str, Any]:
    raise NotImplementedError("Implement kb_get against your KB index")


def customer_lookup(customer_id: str) -> Dict[str, Any]:
    raise NotImplementedError("Implement customer_lookup against your CRM or user DB")


def ticket_update(ticket_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    raise NotImplementedError("Implement ticket_update against your ticketing system")


def create_escalation(ticket_id: str, reason: str, severity: str) -> Dict[str, Any]:
    raise NotImplementedError("Implement create_escalation against your escalation system")
