# WhatsApp AI Auto-Replier

A Windows desktop app that uses WhatsApp Web and an AI provider to prepare replies to incoming messages. Replies require approval by default; automatic sending is optional.

> Use this app only with accounts you are authorized to manage. Follow WhatsApp's terms and applicable laws, and do not use it for spam or mass messaging.

## Requirements

- Python 3.10 or later
- Google Chrome or Microsoft Edge
- Ollama for local AI, or an API key from a supported hosted provider

## Install

Open PowerShell in this project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run

```powershell
python run.py
```

On Windows, you can also double-click `START_APP.bat`.

On first launch, complete the setup wizard, select an AI provider and model in the **AI** tab, then link WhatsApp from **Control**. Configure contacts, schedule, and safety options before starting the reply worker. Keep approval mode enabled until you have tested your configuration.

For Ollama, install it and pull a model, for example:

```powershell
ollama pull llama3.2:1b
```

## Local data and privacy

The app creates a `data/` folder on first run. It stores settings (including any provider API key you enter), contact profiles and examples, runtime state, logs, and the WhatsApp browser profile. Treat this folder as private; the browser profile may keep your WhatsApp session signed in.

`data/`, local environment files, and database files are excluded by `.gitignore`. Do not force-add them to a public repository. To reset the app, close it and delete `data/`; the app will create fresh local state the next time it starts.

## Tests

Install development dependencies and run the test suite:

```powershell
pip install -r requirements-dev.txt
python -m pytest tests -q
```

The JavaScript header-parser tests use `dukpy`, included in `requirements-dev.txt`.
