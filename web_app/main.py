from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from datetime import datetime
from email.mime.text import MIMEText
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from dotenv import load_dotenv
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from starlette.middleware.sessions import SessionMiddleware

BASE_DIR = Path(__file__).parent
AGENTS_DIR = Path(os.getenv("ADK_AGENTS_DIR", str(BASE_DIR.parent))).resolve()
if str(AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(AGENTS_DIR))
load_dotenv(str(BASE_DIR / ".env"))
DATA_DIR = BASE_DIR / "data"
TOKEN_PATH = DATA_DIR / "tokens" / "user.json"
ANALYSIS_DIR = DATA_DIR / "analysis"

APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:9000").rstrip("/")
SESSION_SECRET = os.getenv("SESSION_SECRET", "change-me")

OAUTH_CLIENT_PATH = Path(
    os.getenv(
        "GOOGLE_OAUTH_CLIENT_PATH",
        str(BASE_DIR / "google_oauth_client.json"),
    )
)
OAUTH_REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI", f"{APP_BASE_URL}/oauth2callback")

GMAIL_SCOPES = os.getenv(
    "GMAIL_SCOPES",
    "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.modify",
).split()

ADK_API_BASE = os.getenv("ADK_API_BASE", "http://localhost:8000")
ADK_APP_NAME = os.getenv("ADK_APP_NAME", "support_agent")
ADK_MOUNT_PATH = os.getenv("ADK_MOUNT_PATH", "/adk").strip() or "/adk"
if not ADK_MOUNT_PATH.startswith("/"):
    ADK_MOUNT_PATH = f"/{ADK_MOUNT_PATH}"
if ADK_MOUNT_PATH != "/" and ADK_MOUNT_PATH.endswith("/"):
    ADK_MOUNT_PATH = ADK_MOUNT_PATH.rstrip("/")

AUTO_REPLY_ENABLED = os.getenv("AUTO_REPLY_ENABLED", "false").lower() in {"1", "true", "yes"}
REPLY_MIN_CONFIDENCE = float(os.getenv("REPLY_MIN_CONFIDENCE", "0.75"))
AUTO_DRAFT_REPLY = os.getenv("AUTO_DRAFT_REPLY", "false").lower() in {"1", "true", "yes"}

INBOX_QUERY = os.getenv("INBOX_QUERY", "is:unread in:inbox")
INBOX_MAX_RESULTS = int(os.getenv("INBOX_MAX_RESULTS", "25"))

app = FastAPI()
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# Optional: host ADK API inside this server (same port) under ADK_MOUNT_PATH.
try:
    from google.adk.cli.fast_api import get_fast_api_app as get_adk_fast_api_app

    adk_agents_dir = str(AGENTS_DIR)
    adk_app = get_adk_fast_api_app(
        agents_dir=adk_agents_dir,
        web=False,
        url_prefix=ADK_MOUNT_PATH,
    )
    app.mount(ADK_MOUNT_PATH, adk_app)
except Exception as exc:
    # If ADK isn't available, the web app can still run against an external ADK server.
    print(f"ADK embed disabled: {exc}")


# ----------------------
# Gmail helpers
# ----------------------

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
        return re.sub(r"<[^>]+>", " ", text_html)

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


def _sanitize_label_name(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9\- ]+", "", text).strip()
    return re.sub(r"\s+", "-", cleaned) or "Other"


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


def _create_draft(service, thread_id: str, mime: MIMEText) -> Dict[str, Any]:
    raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("utf-8")
    body = {"message": {"raw": raw, "threadId": thread_id}}
    return service.users().drafts().create(userId="me", body=body).execute()


def _update_draft(service, draft_id: str, thread_id: str, mime: MIMEText) -> Dict[str, Any]:
    raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("utf-8")
    body = {"id": draft_id, "message": {"raw": raw, "threadId": thread_id}}
    return service.users().drafts().update(userId="me", id=draft_id, body=body).execute()


# ----------------------
# Token storage
# ----------------------

def _save_token(email: str, creds: Credentials) -> None:
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "email": email,
        "token": json.loads(creds.to_json()),
    }
    TOKEN_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _load_token() -> Optional[Dict[str, Any]]:
    if not TOKEN_PATH.exists():
        return None
    return json.loads(TOKEN_PATH.read_text(encoding="utf-8"))


def _clear_token() -> None:
    if TOKEN_PATH.exists():
        TOKEN_PATH.unlink()


def _get_credentials() -> Optional[Credentials]:
    payload = _load_token()
    if not payload:
        return None
    token_info = payload.get("token", {})
    creds = Credentials.from_authorized_user_info(token_info, GMAIL_SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(GoogleRequest())
        payload["token"] = json.loads(creds.to_json())
        TOKEN_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return creds


def _get_gmail_service():
    creds = _get_credentials()
    if not creds:
        return None
    return build("gmail", "v1", credentials=creds)


# ----------------------
# ADK integration
# ----------------------

def _call_adk(session_id: str, user_text: str) -> Dict[str, Any]:
    from support_agent.local_runner import extract_json_from_events, run_agent_events_sync

    events = run_agent_events_sync(
        user_id="web_user",
        session_id=session_id,
        user_text=user_text,
    )
    return extract_json_from_events(events)


def _should_review(result: Dict[str, Any]) -> Tuple[bool, str]:
    if not result:
        return True, "no_agent_output"

    issue = result.get("issue_classification", {})
    kb = result.get("kb_solution", {})
    reply = result.get("reply_draft", {})
    escalation = result.get("escalation_note", {})

    if escalation.get("needed") is True:
        return True, "escalation_needed"

    if issue.get("confidence", 0) < REPLY_MIN_CONFIDENCE:
        return True, "low_confidence"

    if reply.get("questions"):
        return True, "missing_info"

    if not kb.get("resolution_steps"):
        return True, "no_kb_solution"

    if not reply.get("body"):
        return True, "empty_reply"

    return False, "auto_reply_ok"


def _store_analysis(message_id: str, payload: Dict[str, Any]) -> None:
    ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
    path = ANALYSIS_DIR / f"{message_id}.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _load_analysis(message_id: str) -> Optional[Dict[str, Any]]:
    path = ANALYSIS_DIR / f"{message_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


# ----------------------
# Routes
# ----------------------

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    token = _load_token()
    email = token.get("email") if token else None
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "email": email,
        },
    )


@app.get("/connect")
def connect(request: Request):
    if not OAUTH_CLIENT_PATH.exists():
        raise HTTPException(status_code=500, detail="OAuth client JSON not found")

    flow = Flow.from_client_secrets_file(
        str(OAUTH_CLIENT_PATH),
        scopes=GMAIL_SCOPES,
        redirect_uri=OAUTH_REDIRECT_URI,
    )
    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    request.session["state"] = state
    if flow.code_verifier:
        request.session["code_verifier"] = flow.code_verifier
    return RedirectResponse(authorization_url, status_code=302)


@app.get("/oauth2callback")
def oauth2callback(request: Request):
    state = request.session.get("state")
    if not state:
        raise HTTPException(status_code=400, detail="Missing OAuth state")

    flow = Flow.from_client_secrets_file(
        str(OAUTH_CLIENT_PATH),
        scopes=GMAIL_SCOPES,
        state=state,
        redirect_uri=OAUTH_REDIRECT_URI,
    )
    code_verifier = request.session.get("code_verifier")
    if code_verifier:
        flow.code_verifier = code_verifier
    flow.fetch_token(authorization_response=str(request.url))
    creds = flow.credentials

    service = build("gmail", "v1", credentials=creds)
    profile = service.users().getProfile(userId="me").execute()
    email = profile.get("emailAddress", "")

    _save_token(email, creds)
    request.session["email"] = email

    return RedirectResponse("/inbox", status_code=302)


@app.post("/disconnect")
def disconnect(request: Request):
    _clear_token()
    request.session.clear()
    return RedirectResponse("/", status_code=302)


@app.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request, q: Optional[str] = None):
    service = _get_gmail_service()
    if not service:
        return RedirectResponse("/", status_code=302)

    query = q or INBOX_QUERY
    resp = service.users().messages().list(
        userId="me",
        q=query,
        maxResults=INBOX_MAX_RESULTS,
    ).execute()
    messages = resp.get("messages", [])

    items = []
    for msg in messages:
        msg_id = msg.get("id")
        meta = service.users().messages().get(
            userId="me",
            id=msg_id,
            format="metadata",
            metadataHeaders=["From", "Subject", "Date"],
        ).execute()
        headers = meta.get("payload", {}).get("headers", [])
        items.append({
            "id": msg_id,
            "from": _get_header(headers, "From"),
            "subject": _get_header(headers, "Subject"),
            "date": _get_header(headers, "Date"),
            "analysis": _load_analysis(msg_id),
        })

    return templates.TemplateResponse(
        "inbox.html",
        {
            "request": request,
            "items": items,
            "query": query,
            "auto_reply": AUTO_REPLY_ENABLED,
        },
    )


@app.get("/message/{message_id}", response_class=HTMLResponse)
def message_detail(request: Request, message_id: str):
    service = _get_gmail_service()
    if not service:
        return RedirectResponse("/", status_code=302)

    message = service.users().messages().get(
        userId="me",
        id=message_id,
        format="full",
    ).execute()

    headers = message.get("payload", {}).get("headers", [])
    body_text = _extract_text_from_payload(message.get("payload", {}))

    analysis = _load_analysis(message_id)

    return templates.TemplateResponse(
        "message.html",
        {
            "request": request,
            "message_id": message_id,
            "thread_id": message.get("threadId", ""),
            "from": _get_header(headers, "From"),
            "subject": _get_header(headers, "Subject"),
            "date": _get_header(headers, "Date"),
            "message_id_header": _get_header(headers, "Message-ID"),
            "reply_to": _get_header(headers, "Reply-To"),
            "body": body_text,
            "analysis": analysis,
        },
    )


@app.post("/message/{message_id}/analyze")
def analyze_message(request: Request, message_id: str):
    service = _get_gmail_service()
    if not service:
        return RedirectResponse("/", status_code=302)

    existing_analysis = _load_analysis(message_id) or {}

    message = service.users().messages().get(
        userId="me",
        id=message_id,
        format="full",
    ).execute()

    headers = message.get("payload", {}).get("headers", [])
    body_text = _extract_text_from_payload(message.get("payload", {}))

    if _is_auto_generated(headers):
        analysis_payload = {
            "message_id": message_id,
            "created_at": datetime.utcnow().isoformat() + "Z",
            "auto_generated": True,
            "needs_review": True,
            "reason": "auto_generated_email",
            "analysis": {},
        }
        _store_analysis(message_id, analysis_payload)
        return RedirectResponse(f"/message/{message_id}", status_code=302)

    from_header = _get_header(headers, "From")
    subject = _get_header(headers, "Subject")

    customer_profile: Dict[str, Any] = {}
    kb_candidates: List[Dict[str, Any]] = []
    try:
        from support_agent import tools as support_tools
        from support_agent import local_runner as support_runner

        customer_id = parseaddr(from_header)[1]
        if customer_id:
            customer_profile = support_tools.customer_lookup(customer_id)

        query = " ".join([subject or "", body_text or ""]).strip()
        if query:
            kb_results = support_tools.kb_search(query, top_k=5, filters=None)
            for result in kb_results[:3]:
                article = support_tools.kb_get(result.get("id", ""))
                kb_candidates.append({
                    "id": article.get("id", result.get("id", "")),
                    "title": article.get("title", result.get("title", "")),
                    "snippet": article.get("snippet", result.get("snippet", "")),
                    "steps": article.get("steps", []),
                })

        company_doc = (AGENTS_DIR / "support_agent" / "data" / "company_support_rag.md")
        if company_doc.exists():
            content = company_doc.read_text(encoding="utf-8")
            snippet = content.strip().splitlines()[0] if content.strip() else "Company Support Profile"
            kb_candidates.append({
                "id": "COMPANY-SUPPORT",
                "title": "Company Support Profile",
                "snippet": snippet,
                "content": content,
                "steps": [],
            })
    except Exception:
        pass

    agent_input = {
        "conversation": f"From: {from_header}\nSubject: {subject}\n\n{body_text}",
        "customer_profile": customer_profile,
        "kb_candidates": kb_candidates,
        "ticket_metadata": {
            "channel": "gmail",
            "message_id": message_id,
            "thread_id": message.get("threadId", ""),
        },
    }

    result = _call_adk(message.get("threadId", message_id), json.dumps(agent_input))
    needs_review, reason = _should_review(result)

    issue = result.get("issue_classification", {})
    category = issue.get("category", "Other")

    analysis_payload = {
        "message_id": message_id,
        "created_at": datetime.utcnow().isoformat() + "Z",
        "needs_review": needs_review,
        "reason": reason,
        "category": category,
        "analysis": result,
    }

    # Optionally create/update a Gmail draft with the reply body.
    reply_status = "analyzed"
    if AUTO_DRAFT_REPLY:
        reply_body = result.get("reply_draft", {}).get("body", "").strip()
        if reply_body:
            reply_to = _get_header(headers, "Reply-To") or _get_header(headers, "From")
            to_addr = parseaddr(reply_to)[1]
            subject = _get_header(headers, "Subject")
            message_id_header = _get_header(headers, "Message-ID")
            thread_id = message.get("threadId", "")

            if to_addr and thread_id:
                mime = _build_reply(subject, reply_body, to_addr, message_id_header)
                draft_id = (existing_analysis.get("draft_id") if isinstance(existing_analysis, dict) else None)
                try:
                    if draft_id:
                        draft = _update_draft(service, draft_id, thread_id, mime)
                    else:
                        draft = _create_draft(service, thread_id, mime)
                    analysis_payload["draft_id"] = draft.get("id")
                    reply_status = "drafted"
                except Exception:
                    pass

    analysis_payload["reply_status"] = reply_status
    analysis_payload["reply_status_at"] = datetime.utcnow().isoformat() + "Z"
    _store_analysis(message_id, analysis_payload)

    # Apply labels
    category_label = _ensure_label(service, f"SR/Category/{_sanitize_label_name(category)}")
    labels = [category_label]
    if needs_review:
        labels.append(_ensure_label(service, "SR/Needs-Review"))
    else:
        labels.append(_ensure_label(service, "SR/Auto-Resolved"))

    service.users().messages().modify(
        userId="me",
        id=message_id,
        body={"addLabelIds": labels},
    ).execute()

    return RedirectResponse(f"/message/{message_id}", status_code=302)


@app.post("/message/{message_id}/send")
def send_reply(request: Request, message_id: str):
    service = _get_gmail_service()
    if not service:
        return RedirectResponse("/", status_code=302)

    analysis_payload = _load_analysis(message_id)
    if not analysis_payload:
        raise HTTPException(status_code=400, detail="Message not analyzed yet")

    result = analysis_payload.get("analysis", {})
    reply_body = result.get("reply_draft", {}).get("body", "").strip()
    if not reply_body:
        raise HTTPException(status_code=400, detail="No reply draft available")

    message = service.users().messages().get(
        userId="me",
        id=message_id,
        format="metadata",
        metadataHeaders=["From", "Subject", "Message-ID", "Reply-To"],
    ).execute()
    headers = message.get("payload", {}).get("headers", [])

    reply_to = _get_header(headers, "Reply-To") or _get_header(headers, "From")
    to_addr = parseaddr(reply_to)[1]
    subject = _get_header(headers, "Subject")
    message_id_header = _get_header(headers, "Message-ID")

    if not to_addr:
        raise HTTPException(status_code=400, detail="No reply-to address found")

    reply = _build_reply(subject, reply_body, to_addr, message_id_header)
    _send_reply(service, message.get("threadId", ""), reply)

    service.users().messages().modify(
        userId="me",
        id=message_id,
        body={"removeLabelIds": ["UNREAD"]},
    ).execute()

    analysis_payload["reply_status"] = "sent"
    analysis_payload["reply_status_at"] = datetime.utcnow().isoformat() + "Z"
    _store_analysis(message_id, analysis_payload)

    return RedirectResponse(f"/message/{message_id}", status_code=302)


@app.post("/process_unread", response_class=HTMLResponse)
def process_unread(request: Request):
    service = _get_gmail_service()
    if not service:
        return RedirectResponse("/", status_code=302)

    resp = service.users().messages().list(
        userId="me",
        q=INBOX_QUERY,
        maxResults=INBOX_MAX_RESULTS,
    ).execute()
    messages = resp.get("messages", [])

    processed = []
    for msg in messages:
        msg_id = msg.get("id")
        message = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
        headers = message.get("payload", {}).get("headers", [])

        if _is_auto_generated(headers):
            label_review = _ensure_label(service, "SR/Needs-Review")
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"addLabelIds": [label_review]},
            ).execute()
            processed.append({"id": msg_id, "status": "skipped_auto"})
            continue

        body_text = _extract_text_from_payload(message.get("payload", {}))
        from_header = _get_header(headers, "From")
        subject = _get_header(headers, "Subject")

        agent_input = {
            "conversation": f"From: {from_header}\nSubject: {subject}\n\n{body_text}",
            "ticket_metadata": {
                "channel": "gmail",
                "message_id": msg_id,
                "thread_id": message.get("threadId", ""),
            },
        }

        result = _call_adk(message.get("threadId", msg_id), json.dumps(agent_input))
        needs_review, reason = _should_review(result)
        issue = result.get("issue_classification", {})
        category = issue.get("category", "Other")

        analysis_payload = {
            "message_id": msg_id,
            "created_at": datetime.utcnow().isoformat() + "Z",
            "needs_review": needs_review,
            "reason": reason,
            "category": category,
            "analysis": result,
        }
        _store_analysis(msg_id, analysis_payload)

        category_label = _ensure_label(service, f"SR/Category/{_sanitize_label_name(category)}")
        labels = [category_label]

        if needs_review or not AUTO_REPLY_ENABLED:
            labels.append(_ensure_label(service, "SR/Needs-Review"))
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"addLabelIds": labels},
            ).execute()
            processed.append({"id": msg_id, "status": "needs_review"})
            continue

        reply_body = result.get("reply_draft", {}).get("body", "").strip()
        if not reply_body:
            labels.append(_ensure_label(service, "SR/Needs-Review"))
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"addLabelIds": labels},
            ).execute()
            processed.append({"id": msg_id, "status": "no_reply"})
            continue

        reply_to = _get_header(headers, "Reply-To") or _get_header(headers, "From")
        to_addr = parseaddr(reply_to)[1]
        message_id_header = _get_header(headers, "Message-ID")

        if not to_addr:
            labels.append(_ensure_label(service, "SR/Needs-Review"))
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"addLabelIds": labels},
            ).execute()
            processed.append({"id": msg_id, "status": "no_reply_to"})
            continue

        reply = _build_reply(subject, reply_body, to_addr, message_id_header)
        _send_reply(service, message.get("threadId", ""), reply)

        labels.append(_ensure_label(service, "SR/Auto-Resolved"))
        service.users().messages().modify(
            userId="me",
            id=msg_id,
            body={
                "addLabelIds": labels,
                "removeLabelIds": ["UNREAD"],
            },
        ).execute()

        processed.append({"id": msg_id, "status": "auto_replied"})
        time.sleep(0.5)

    return templates.TemplateResponse(
        "process.html",
        {
            "request": request,
            "processed": processed,
        },
    )
