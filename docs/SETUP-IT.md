# Setup guide for IT

This guide installs the pilot on one Linux server (or a campus VM) for a small team of instructional designers.
It assumes comfort with a Linux command line. Nothing here needs a developer.

## What it is

One web application (Python, FastAPI) that also runs the remediation jobs in the background. It stores uploads,
outputs and a small SQLite database in one data folder. There is no separate database server, queue server or
cache. The automated accessibility check runs a headless Chromium on the server; OCR uses Tesseract.

## Server size

| | Pilot (one office) | Notes |
|---|---|---|
| CPU | 4 cores | Scanned readings are the heavy part: about 1–2 minutes for a 6–16 page scan on 4 cores |
| Memory | 8 GB (16 GB if WORKERS=2) | |
| Disk | 20 GB | Files are deleted after RETENTION_DAYS (default 30) |
| OS | Ubuntu 22.04/24.04 LTS, or any Linux with Docker | |
| Network | Inbound HTTPS from campus only | Outbound only if an AI provider is configured |

## Option A: Docker (recommended)

```bash
git clone https://github.com/fcrocco/pdfaccessibilitytool.git
cd pdfaccessibilitytool
cp .env.example .env          # edit settings (see below)
docker compose up -d --build
curl http://127.0.0.1:8000/healthz
```

The app listens on 127.0.0.1:8000 only. Put a reverse proxy with HTTPS in front of it (see
`deploy/nginx-example.conf`). Data lives in the `pdfa11y-data` Docker volume.

Update: `git pull && docker compose up -d --build`. Logs: `docker compose logs -f`.

Note: the Docker image was written and reviewed but could not be built in the environment where the app was
developed (no access to Debian's package servers there). The direct install below is the configuration that
was tested. Please report any build error back to whoever maintains the tool.

## Option B: directly on Ubuntu (systemd service)

```bash
git clone https://github.com/fcrocco/pdfaccessibilitytool.git
cd pdfaccessibilitytool
sudo bash deploy/setup-ubuntu.sh
```

The script installs Python, Tesseract, Node and Chromium; copies the app to `/opt/pdfa11y`; creates a
`pdfa11y` system user; writes settings to `/etc/pdfa11y.env`; and starts the `pdfa11y` service on
127.0.0.1:8000. Data goes to `/var/lib/pdfa11y`.

- Status and logs: `systemctl status pdfa11y`, `journalctl -u pdfa11y -f`
- After changing `/etc/pdfa11y.env`: `sudo systemctl restart pdfa11y`
- Update: `git pull && sudo bash deploy/setup-ubuntu.sh` (keeps your settings and data)

Restarting is safe: a document that was being processed goes back in line and runs again.

## Settings

All settings are environment variables, listed with explanations in `.env.example`. The important ones:

| Setting | Default | What it does |
|---|---|---|
| `DATA_DIR` | `data` | Uploads, outputs, database |
| `WORKERS` | 1 | Documents processed at the same time. About one per 2 cores |
| `RETENTION_DAYS` | 30 | Documents and outputs are deleted this many days after upload (checked hourly) |
| `MAX_UPLOAD_MB` | 100 | Largest upload accepted (also set your proxy's body size limit) |
| `PILOT_USERNAME` / `PILOT_PASSWORD` | empty | A shared sign-in for the team pilot. Use only over HTTPS |
| `ALT_PROVIDER` | `none` | AI for alt text: `none`, `anthropic`, or `openai-compatible` (can also be set on the AI settings page) |
| `AI_SETTINGS_LOCKED` | off | `1` stops the AI settings page from changing anything |
| `CHROME` | `/usr/bin/google-chrome` | Path to Chromium/Chrome for the accessibility check |

## Sign-in

The pilot has a simple shared username and password (HTTP Basic, set in the settings) meant for a small team on a
campus network or VPN. University single sign-on (SAML/Shibboleth) is the next step before opening the tool to
faculty; the usual approach is to put the app behind the campus SSO proxy (for example Apache with
mod_auth_mellon or mod_shib, or an identity-aware proxy) so the app itself needs no changes.

## AI alt text (optional)

Only the alt-text step can use AI. Text extraction, OCR, tagging, tables and the checks always run on the server.

- `ALT_PROVIDER=none`: nothing ever leaves the server. Staff write alt text on the review screen.
- `ALT_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`: Claude API. Use an institutional agreement, not a personal
  account. Claude is also available through Amazon Bedrock and Google Vertex AI under existing cloud contracts;
  those can be added as providers.
- `ALT_PROVIDER=openai-compatible` with `ALT_BASE_URL` and `ALT_MODEL`: a self-hosted open-weight vision model
  (for example under Ollama or vLLM on a GPU server), or an institutional AI gateway. Requests ask the model not
  to use a "thinking" step (`reasoning_effort: none`), which thinking models such as Gemma 4 or Qwen 3.5 need in
  order to return alt text; a server that rejects the setting is asked again without it.

The provider can also be chosen in the app itself, on the **AI settings** page (pick a service, paste an API key
or a model server address, and test the connection). Settings saved there are stored in `DATA_DIR/ai_settings.json`,
readable only by the app's user, and take priority over `.env`. To manage AI only through `.env`, set
`AI_SETTINGS_LOCKED=1`; to turn AI off completely, set `ALLOW_AI=0`.

Even with a provider configured, AI is off for each upload unless the uploader turns on its switch. Each document's
"AI use" page lists every request: when, which model, the image size, and the exact text sent with it.
`ALLOW_AI=0` hides the option entirely.

## Data and privacy summary (for a security review)

- **Stored:** the uploaded PDF, its outputs, reviewer decisions (alt text, OCR corrections), the folder
  name if one was typed, and timestamps. No student data is collected by the app, though uploaded course
  files could contain some.
- **Where:** only in `DATA_DIR` on this server.
- **How long:** deleted automatically after `RETENTION_DAYS`; users can delete any document sooner.
- **Sent elsewhere:** nothing, unless an AI provider is configured *and* the uploader allows it for that document.
  Then only each image and up to 600 characters of nearby text go to the configured model, and each request is logged.
- **Security measures:** form tokens against cross-site requests, uploads checked to be PDFs, size limit,
  unguessable document IDs, the remediated HTML preview served in a sandbox, each job run in a separate process
  with a time limit, the service runs as an unprivileged user.
- **Not yet in the pilot:** SSO, per-user access control (everyone signed in sees all documents), audit logging
  of sign-ins, encryption at rest (use an encrypted disk/volume).

## Backups

Optional. Documents expire after 30 days anyway. If you want them, back up `DATA_DIR` (or the Docker volume);
the SQLite file can be copied while the app runs.

## Checking that it works

1. `curl http://127.0.0.1:8000/healthz` returns `{"ok": true, ...}`.
2. Upload a short PDF in the browser; it should reach "Needs review" within a couple of minutes.
3. If a job fails, its page shows the engine's error output under "Technical details", and the full log is in
   `DATA_DIR/jobs/<id>/runs/<n>/run.log`. Common causes: Chromium missing (`CHROME` path), Tesseract missing.
