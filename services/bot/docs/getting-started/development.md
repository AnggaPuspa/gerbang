# Local development

Requires Python 3.12.

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
pytest
```

To run the bot locally, copy `.env.example` to `.env`, set the required variables, and point the paths at local folders (for example `NOTES_DIR=./tmp/notes`, `BRIDGE_DB_PATH=./tmp/bridge.db`, `STATE_DB_PATH=./tmp/bot.db`). Then:

```bash
python -m app.main
```

Use a separate test bot token. Two processes polling the same token cause `409 Conflict`.
