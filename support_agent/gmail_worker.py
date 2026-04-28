from __future__ import annotations

import base64
import json
import os
import re
import time
from email.mime.text import MIMEText
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

DEFAULT_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
]


def _load_env_list(name: str, default: List[str]) -> List[str]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    return [item for item in raw.split() if item]


def _base64url_decode(data: str) -> str:
    if not data:
        return ""
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding).decode("utf-8", errors="replace")


def _get_header(headers: List[Dict[str, str]], name: str) -> str:
    for header in headers:
        if header.get("name", "").lower() == name.lower():
            return header.get("value", "")
    return ""


def _extract_text_from_payload(payload: Dict[str, Any]) -> str:
    if not payload:
        return ""
    if payload.get("mimeType", "").startswith("text/") and payload.get("body", {}).get("data"):
        return _base64url_decode(payload["body"]["data"])

    parts = payload.get("parts", [])
    if not parts:
        return ""

    text_plain = ""
    text_html = ""
    for part in parts:
        mime = part.get("mimeType", "")
        body_data = part.get("body", {}).get("data")
        if mime == "text/plain" and body_data:
            text_plain = _base64url_decode(body_data)
        elif mime == "text/html" and body_data:
            text_html = _base64url_decode(body_data)

    if text_plain:
        return text_plain

    if text_html:
        # Very light HTML stripping for fallback.
        return re.sub(r"<[^>]+>", " ", text_html)

    # Nested parts
    for part in parts:
        nested = _extract_text_from_payload(part)
        if nested:
            return nested

    return ""


def _is_auto_generated(headers: List[Dict[str, str]]) -> bool:
    auto_submitted = _get_header(headers, "Auto-Submitted").lower()
    if auto_submitted and auto_submitted != "no":
        return True

    precedence = _get_header(headers, "Precedence").lower()
    if precedence in {"bulk", "list", "junk"}:
        return True

    if _get_header(headers, "List-Id"):
        return True

    if _get_header(headers, "X-Autoreply"):
        return True

    return False


def _get_gmail_service(creds_path: Path, token_path: Path, scopes: List[str]):
    creds: Optional[Credentials] = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), scopes)
            creds = flow.run_local_server(port=0)

        token_path.write_text(creds.to_json(), encoding="utf-8")

    return build("gmail", "v1", credentials=creds)


def _ensure_label(service, name: str) -> str:
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    for label in labels:
        if label.get("name") == name:
            return label.get("id")

    created = service.users().labels().create(
        userId="me",
        body={
            "name": name,
            "labelListVisibility": "labelShow",
            "messageListVisibility": "show",
        },
    ).execute()
    return created.get("id")


def _call_adk(api_base: str, app_name: str, session_id: str, user_text: str) -> Dict[str, Any]:
    from .local_runner import extract_json_from_events, run_agent_events_sync

    events = run_agent_events_sync(
        user_id="gmail_worker",
        session_id=session_id,
        user_text=user_text,
    )
    return extract_json_from_events(events)


def _should_review(result: Dict[str, Any], min_conf: float) -> Tuple[bool, str]:
    if not result:
        return True, "no_agent_output"

    issue = result.get("issue_classification", {})
    kb = result.get("kb_solution", {})
    reply = result.get("reply_draft", {})
    escalation = result.get("escalation_note", {})

    if escalation.get("needed") is True:
        return True, "escalation_needed"

    if issue.get("confidence", 0) < min_conf:
        return True, "low_confidence"

    if reply.get("questions"):
        return True, "missing_info"

    if not kb.get("resolution_steps"):
        return True, "no_kb_solution"

    if not reply.get("body"):
        return True, "empty_reply"

    return False, "auto_reply_ok"


def _build_reply(subject: str, body: str, to_addr: str, message_id: str) -> MIMEText:
    reply = MIMEText(body)
    reply["To"] = to_addr
    reply["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if message_id:
        reply["In-Reply-To"] = message_id
        reply["References"] = message_id
    return reply


def _send_reply(service, thread_id: str, mime: MIMEText) -> Dict[str, Any]:
    raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("utf-8")
    body = {"raw": raw, "threadId": thread_id}
    return service.users().messages().send(userId="me", body=body).execute()


def _sanitize_label_name(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9\- ]+", "", text).strip()
    return re.sub(r"\s+", "-", cleaned) or "Other"


def main() -> None:
    base_dir = Path(__file__).parent

    api_base = os.getenv("ADK_API_BASE", "http://localhost:8000")
    app_name = os.getenv("ADK_APP_NAME", "support_agent")

    creds_path = Path(os.getenv("GMAIL_CREDENTIALS_PATH", str(base_dir / "gmail_credentials.json")))
    token_path = Path(os.getenv("GMAIL_TOKEN_PATH", str(base_dir / "gmail_token.json")))

    query = os.getenv("GMAIL_QUERY", "is:unread in:inbox")
    max_messages = int(os.getenv("GMAIL_MAX_MESSAGES", "10"))

    auto_reply_enabled = os.getenv("AUTO_REPLY_ENABLED", "false").lower() in {"1", "true", "yes"}
    min_confidence = float(os.getenv("REPLY_MIN_CONFIDENCE", "0.75"))

    scopes = _load_env_list("GMAIL_SCOPES", DEFAULT_SCOPES)
    service = _get_gmail_service(creds_path, token_path, scopes)

    profile = service.users().getProfile(userId="me").execute()
    my_email = profile.get("emailAddress", "").lower()

    label_review = _ensure_label(service, "SR/Needs-Review")
    label_resolved = _ensure_label(service, "SR/Auto-Resolved")

    resp = service.users().messages().list(userId="me", q=query, maxResults=max_messages).execute()
    messages = resp.get("messages", [])

    for msg in messages:
        msg_id = msg.get("id")
        message = service.users().messages().get(userId="me", id=msg_id, format="full").execute()

        thread_id = message.get("threadId", "")
        headers = message.get("payload", {}).get("headers", [])
        from_header = _get_header(headers, "From")
        reply_to = _get_header(headers, "Reply-To") or from_header
        to_addr = parseaddr(reply_to)[1]
        subject = _get_header(headers, "Subject")
        message_id = _get_header(headers, "Message-ID")

        if not to_addr or to_addr.lower() == my_email:
            continue

        if _is_auto_generated(headers):
            # Label for review and skip auto-replies to avoid loops.
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"addLabelIds": [label_review]},
            ).execute()
            continue

        body_text = _extract_text_from_payload(message.get("payload", {}))

        agent_input = {
            "conversation": f"From: {from_header}\nSubject: {subject}\n\n{body_text}",
            "ticket_metadata": {
                "channel": "gmail",
                "message_id": msg_id,
                "thread_id": thread_id,
            },
        }

        result = _call_adk(api_base, app_name, thread_id or msg_id, json.dumps(agent_input))

        issue = result.get("issue_classification", {})
        category = issue.get("category", "Other")
        category_label = _ensure_label(service, f"SR/Category/{_sanitize_label_name(category)}")

        needs_review, _reason = _should_review(result, min_confidence)

        if needs_review or not auto_reply_enabled:
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"addLabelIds": [label_review, category_label]},
            ).execute()
            continue

        reply_body = result.get("reply_draft", {}).get("body", "").strip()
        if not reply_body:
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"addLabelIds": [label_review, category_label]},
            ).execute()
            continue

        reply = _build_reply(subject, reply_body, to_addr, message_id)
        _send_reply(service, thread_id, reply)

        service.users().messages().modify(
            userId="me",
            id=msg_id,
            body={
                "addLabelIds": [label_resolved, category_label],
                "removeLabelIds": ["UNREAD"],
            },
        ).execute()

        # Throttle to avoid hitting API limits on large batches.
        time.sleep(0.5)


if __name__ == "__main__":
    main()
