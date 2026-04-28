from __future__ import annotations

from typing import Any, Dict, List
import re

MOCK_KB: List[Dict[str, Any]] = [
    {
        "id": "KB-001",
        "title": "Reset a forgotten password",
        "snippet": "Steps to reset a password and regain access.",
        "steps": [
            "Open the sign-in page and select 'Forgot password'.",
            "Enter the account email and submit the reset request.",
            "Use the reset link sent by email to set a new password.",
            "Try signing in again."
        ],
        "tags": ["password", "login", "access"]
    },
    {
        "id": "KB-002",
        "title": "Update a payment method",
        "snippet": "How to change billing details and retry a failed payment.",
        "steps": [
            "Open Billing Settings in the account dashboard.",
            "Select the current payment method and choose 'Update'.",
            "Save the new payment details and retry the charge.",
            "Confirm the invoice status updates to paid."
        ],
        "tags": ["billing", "payment", "invoice"]
    },
    {
        "id": "KB-003",
        "title": "Troubleshoot login errors",
        "snippet": "Common causes of login failures and how to resolve them.",
        "steps": [
            "Verify the email and password are correct.",
            "Check whether the account is locked or requires MFA.",
            "Clear browser cache or try an incognito window.",
            "If the error persists, capture the exact error message."
        ],
        "tags": ["login", "error", "mfa"]
    },
    {
        "id": "KB-004",
        "title": "Resolve app crash on startup",
        "snippet": "Steps to fix crashes on launch.",
        "steps": [
            "Restart the device and relaunch the app.",
            "Update to the latest app version.",
            "Reinstall the app if the crash continues.",
            "Send the crash timestamp and device details to support."
        ],
        "tags": ["crash", "startup", "mobile"]
    },
    {
        "id": "KB-005",
        "title": "Request a data export",
        "snippet": "How to export account data.",
        "steps": [
            "Go to Settings > Data Export.",
            "Choose the export format and submit the request.",
            "Wait for the export email notification.",
            "Download the export link within 7 days."
        ],
        "tags": ["data", "export", "privacy"]
    }
]


def _tokenize(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def kb_search(query: str, top_k: int = 5, filters: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
    tokens = set(_tokenize(query))
    results: List[Dict[str, Any]] = []
    for article in MOCK_KB:
        hay = " ".join([article["title"], article["snippet"], " ".join(article.get("tags", []))]).lower()
        score = sum(1 for t in tokens if t in hay)
        if score > 0 or not tokens:
            results.append({
                "id": article["id"],
                "title": article["title"],
                "snippet": article["snippet"],
                "score": float(score)
            })
    results.sort(key=lambda r: r["score"], reverse=True)
    return results[: max(1, top_k)]


def kb_get(article_id: str) -> Dict[str, Any]:
    for article in MOCK_KB:
        if article["id"] == article_id:
            return {
                "id": article["id"],
                "title": article["title"],
                "steps": article["steps"],
                "snippet": article["snippet"]
            }
    return {"id": article_id, "title": "", "steps": [], "snippet": ""}


def customer_lookup(customer_id: str) -> Dict[str, Any]:
    return {
        "customer_id": customer_id,
        "tier": "standard",
        "plan": "",
        "locale": "",
        "recent_incidents": []
    }


def ticket_update(ticket_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    return {"ticket_id": ticket_id, "status": "queued", "updated_fields": list(fields.keys())}


def create_escalation(ticket_id: str, reason: str, severity: str) -> Dict[str, Any]:
    return {"escalation_id": "ESC-001", "ticket_id": ticket_id, "reason": reason, "severity": severity}
