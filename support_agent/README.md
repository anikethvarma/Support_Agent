# Customer Support Resolution Agent (Google ADK)

## Overview
This agent ingests support conversations plus metadata, classifies the issue, retrieves KB solutions, drafts a reply, and produces an escalation note when needed.

## Structure
- agent.py: Sequential ADK pipeline
- prompts/: LLM instructions for each step
- config/: taxonomy and priority rules
- schemas/: output JSON schema
- tools/: mock and live tool adapters
- gmail_worker.py: Gmail ingestion + auto-reply worker

## Quickstart
1) Install Google ADK in your environment.
2) Set environment variables in .env (see .env.example).
3) Run the agent:
   - adk run support_agent
   - adk web

## Tool wiring
- Set USE_MOCK_TOOLS=false to enable live tool implementations.
- Implement live_tools.py with your KB, CRM, and ticketing systems.
- Set AUTO_WRITEBACK=true to allow ticket updates and escalations.

## Gmail worker
1) Install dependencies:
   - pip install -r requirements.txt
2) Create a Google Cloud OAuth client for Gmail API and download the JSON.
3) Set GMAIL_CREDENTIALS_PATH to the JSON path and run:
   - python gmail_worker.py

The worker labels messages as:
- SR/Needs-Review
- SR/Auto-Resolved
- SR/Category/<category>

Auto-replies are disabled by default. Set AUTO_REPLY_ENABLED=true to enable sending replies.

## Output
The agent returns a single JSON object matching schemas/output.schema.json.
