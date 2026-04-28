# Support Inbox Web App (FastAPI)

This web app connects your Gmail account, fetches messages, runs the support agent via ADK, and drafts replies.

## Setup
1) Install dependencies:
   - pip install -r requirements.txt
2) Create a Google OAuth **Web application** client and download the JSON.
3) Copy .env.example to .env and set values:
   - GOOGLE_OAUTH_CLIENT_PATH
   - OAUTH_REDIRECT_URI (must be added to Google Cloud Console)
   - SESSION_SECRET

## Run
- Start FastAPI (ADK API is embedded under `/adk` on the same port):
  - uvicorn main:app --reload --port 9000

Open http://localhost:9000 and connect Gmail.

## Notes
- Auto-replies are disabled by default. Set AUTO_REPLY_ENABLED=true to enable.
- The app stores a single user's token at data/tokens/user.json.
