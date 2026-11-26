# FOCUS — Phase 3: Windows Agent (monitoring only)

Phase 3 adds a local Windows agent that reports a minimal process inventory to the FOCUS API. It **does not** terminate, suspend, block, or modify applications. Actual app enforcement and website blocking are later phases.

## Requirements
- Windows 10/11
- Python 3.10+
- Existing Phase 2 project folder and SQLite database
- VS Code (recommended)

## Important: use your existing project folder
Back up your current `focus.db` before replacing files. Extract/copy the Phase 3 files into the same `FOCUS` project folder, allowing `main.py` and `index.html` to be updated. Keep your existing `.venv` and `focus.db`.

## Install/update dependencies
Open VS Code in the FOCUS project folder and run in Command Prompt terminal:

```cmd
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
```

This adds `psutil` for reading process names. It does not require administrator privileges.

## Run manually first
Terminal 1 — start the backend:

```cmd
.venv\Scripts\python.exe main.py
```

Terminal 2 — start the agent:

```cmd
.venv\Scripts\python.exe agent.py
```

Open `http://127.0.0.1:8000`. The Windows Agent card should change to **Connected** within about 5–10 seconds. API status: `http://127.0.0.1:8000/api/agent/status`.

To stop the manually started agent, press `Ctrl+C` in its terminal. To stop the backend, press `Ctrl+C` in its terminal.

## Enable automatic startup
After manual testing succeeds, run PowerShell in the project folder:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\install_startup.ps1
```

This creates two shortcuts in the current Windows user's Startup folder:
- FOCUS Backend — starts the local API hidden at login.
- FOCUS Windows Agent — starts the agent hidden at login.

The agent retries if the API has not started yet. Automatic startup begins at the next Windows sign-in. You can test immediately by signing out and back in, or restarting Windows.

To remove automatic startup:

```powershell
.\uninstall_startup.ps1
```

## What the agent sends
- Agent version and process ID
- Count and names of running processes (up to 500 unique names)
- Current FOCUS session status and enabled app-rule count

It does **not** collect command-line arguments, window titles, keystrokes, screenshots, document contents, or browser history. Data is sent only to `127.0.0.1` on this computer. The backend itself binds to loopback only.

## Troubleshooting
- **Agent not connected:** ensure the backend is running at `http://127.0.0.1:8000`, then run `python agent.py` and inspect `logs/agent.log`.
- **psutil missing:** activate `.venv` and run `python -m pip install -r requirements.txt`.
- **Port 8000 busy:** stop the other FOCUS backend instance before starting another.
- **Agent starts but dashboard says disconnected:** wait 10 seconds and refresh. Heartbeats expire after 20 seconds.
- **Startup shortcut does not launch:** confirm `.venv\Scripts\pythonw.exe` exists and re-run `install_startup.ps1` from the project folder.

## Security and limitations
- This is a local single-user development build, not a public multi-user release.
- Do not expose the API port to the internet or another network.
- Phase 3 is process monitoring and local integration only. It does not enforce app blocking, website blocking, or strict mode.
- The user can stop the agent or backend. Later enforcement work must add transparent controls, safe exclusions, and an emergency recovery route.
