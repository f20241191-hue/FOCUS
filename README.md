@'
# FOCUS — Productivity and Focus Management

FOCUS is a productivity platform combining a web dashboard with a Windows desktop agent.

## Current project status

This repository contains a local development prototype. A public cloud deployment is not yet available.

### Current components

- Web dashboard with focus-session controls.
- Account registration and login.
- Community groups, invitations and leaderboards.
- Local SQLite database for development.
- Windows agent that communicates with the local backend.
- Tested Notepad enforcement using a graceful close request.

### Important limitations

- The current database is local SQLite, not a shared cloud database.
- Community accounts and leaderboards are not yet globally synchronized.
- The Windows agent currently has Notepad as its tested enforcement target.
- Website blocking and production-grade application enforcement are not yet available.
- Do not expose the local backend directly to the public internet.

## Requirements

- Windows 10 or Windows 11
- Python 3.10+
- Git (optional)
- VS Code (recommended)

## Local installation

Clone the repository:

    git clone https://github.com/f20241191-hue/FOCUS.git
    cd FOCUS

Create a virtual environment:

    python -m venv .venv

Install dependencies:

    .venv\Scripts\python.exe -m pip install -r requirements.txt

Start the backend:

    .venv\Scripts\python.exe main.py

Open:

    http://127.0.0.1:8000

In another terminal, start the Windows agent:

    .venv\Scripts\python.exe agent.py

API documentation:

    http://127.0.0.1:8000/docs

## Project files

| File | Purpose |
|---|---|
| main.py | FastAPI backend |
| agent.py | Windows desktop agent |
| index.html | Main dashboard |
| community.html | Community interface |
| requirements.txt | Python dependencies |

## Data and security

The local development database and authentication secret are stored on the user's machine and excluded from Git.

Never commit private credentials, database files, access tokens, or environment secrets.

## Planned development

- Cloud-hosted backend
- Shared PostgreSQL database
- Public website deployment
- Global accounts and leaderboards
- Configurable Windows agent connection
- Expanded and tested application enforcement

## License

No open-source license has been selected yet.
'@ | Set-Content -Encoding UTF8 README.md