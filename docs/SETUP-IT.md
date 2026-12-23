# Setup guide for IT

This guide installs the pilot on one Linux server (or a campus VM) for faculty and instructional designers.
Each person signs in and sees only their own documents.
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
| `AI_WORKERS` | 1 | Of those, how many may use the AI model at once. Keep 1 for one GPU running Ollama |
| `MAX_QUEUED_PER_USER` | 20 | Most documents one person can have waiting at once |
| `AUTH_MODE` | `none` | Sign-in: `none` (one person, own computer), `local` (passwords), `sso` (university sign-on). See below |
| `ADMIN_USERS` | empty | User names that are always admins (comma-separated) |
| `RETENTION_DAYS` | 30 | Documents and outputs are deleted this many days after upload (checked hourly) |
| `MAX_UPLOAD_MB` | 100 | Largest upload accepted (also set your proxy's body size limit) |
| `PILOT_USERNAME` / `PILOT_PASSWORD` | empty | Older shared sign-in (one password for everyone). Replaced by `AUTH_MODE` |
| `ALT_PROVIDER` | `none` | AI for alt text: `none`, `anthropic`, or `openai-compatible` (can also be set on the AI settings page) |
| `AI_SETTINGS_LOCKED` | off | `1` stops the AI settings page from changing anything |
| `CHROME` | `/usr/bin/google-chrome` | Path to Chromium/Chrome for the accessibility check |

## Sign-in and accounts

Every document belongs to the account that uploaded it. Only that person can open it, its review, and its
downloads; anyone else gets "No such document". Admins see an **Admin Settings** page, where they can add accounts,
and an **Accounts** page with each account's documents and last visit, which they can search, sort, filter, and
download as a CSV file (no passwords or document names). Opening an account shows its full usage and lets them give
admin rights, turn off sign-in, or remove an account together with all its documents. The **Error Log** page lists
the tool's own problems for 90 days, without file names or people. Admins can't open other people's documents. The
AI settings page affects everyone, so on a shared server only admins can change it.

Documents wait in one line, and people take turns: each person's next document goes before anyone's second
one, so a person uploading a whole semester of readings doesn't hold up a colleague with one handout.
Documents that may use AI alt text also take turns on the model (`AI_WORKERS`, default 1); documents without
AI go ahead of them when the model is busy.

### Option 1: university single sign-on (recommended for faculty)

The app doesn't speak SAML or OpenID Connect itself. The web server in front of it does the sign-in and passes
the person's user name to the app in a header. This is the usual campus pattern, and it works with:

- **Shibboleth / SAML**: Apache with `mod_shib` (Shibboleth SP) or `mod_auth_mellon`.
- **OpenID Connect** (Microsoft Entra ID / Azure AD, Okta, Google): `oauth2-proxy`, or Apache `mod_auth_openidc`.

What IT provides, and sets in `/etc/pdfa11y.env` (or `.env` for Docker):

1. Register the tool with the campus identity provider as a SAML service provider or OIDC client, with the
   tool's address (for example `https://pdfa11y.example.edu`). Release at least a stable user name
   (eppn, uid or email); display name and email are optional and only shown on the Admin Settings page.
2. Protect **every path** of the site in the proxy except `/healthz`.
3. Have the proxy set these request headers, overwriting anything the browser sent:
   - `X-Remote-User`: the user name (required). Other names work: set `SSO_USER_HEADER`.
   - `X-Remote-Name`, `X-Remote-Email`: optional (`SSO_NAME_HEADER`, `SSO_EMAIL_HEADER`).
   - `X-Proxy-Secret`: a long random value that only the proxy and the app know. The app ignores the user
     header unless this matches `SSO_PROXY_SECRET`, so nobody can reach the app around the proxy and claim
     to be someone. Generate it with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
4. Settings: `AUTH_MODE=sso`, `SSO_PROXY_SECRET=<the value>`, `ADMIN_USERS=<your user name>` (and any other
   admins), `SSO_LOGOUT_URL=<the campus sign-out page>`, and `SSO_AUTO_CREATE=1` (anyone the sign-on lets in
   gets an account on first visit; limit who that is in the identity provider or the proxy) or `0` (only
   people an admin added on the Admin Settings page, by their university user name).
5. Keep the app listening on 127.0.0.1 only (the default) so the proxy is the only way in.

Apache with Shibboleth, for example:

```apache
<Location />
  AuthType shibboleth
  ShibRequestSetting requireSession 1
  Require valid-user
  RequestHeader set X-Remote-User  "%{eppn}e"
  RequestHeader set X-Remote-Name  "%{displayName}e"
  RequestHeader set X-Remote-Email "%{mail}e"
  RequestHeader set X-Proxy-Secret "PASTE-THE-SECRET"
  ProxyPass        http://127.0.0.1:8000/
  ProxyPassReverse http://127.0.0.1:8000/
</Location>
<Location /healthz>
  Require all granted
</Location>
```

With oauth2-proxy (OIDC), run it with `--pass-user-headers` / `--set-xauthrequest` and map
`SSO_USER_HEADER=X-Forwarded-Preferred-Username` (or `X-Forwarded-Email`), and add the `X-Proxy-Secret`
header in nginx (`proxy_set_header X-Proxy-Secret "...";`). See `deploy/nginx-example.conf`.

### Option 2: accounts with passwords (before SSO is ready)

Set `AUTH_MODE=local` and create the first admin on the server:

```bash
cd /opt/pdfa11y && sudo -u pdfa11y env $(grep -v '^#' /etc/pdfa11y.env | xargs) .venv/bin/python -m webapp.users add you@university.edu --admin
```

It prints a temporary password; the person chooses their own at first sign-in. After that, admins add accounts
on the Admin Settings page. With passwords, each person's sign-in name is their email (university emails preferred,
personal emails allowed), typed in any mix of upper and lower case. Older accounts with a plain name keep
working; an admin can switch one to an email on its Manage Account page. Password rules follow NIST SP 800-63B-4 (passwords as the only sign-in factor): at least 15 characters, up to 256, any characters including spaces and Unicode (normalized to NFC), no mix-of-characters rules, no scheduled changes, a "Show password" box, and paste allowed. New passwords are checked against a local blocklist of common and leaked passwords (`webapp/blocklists/common_passwords.txt.gz`, built from the MIT-licensed SecLists password lists; nothing is sent to an outside service), simple runs and repeats, and passwords made mostly of the person's email or words about the tool. Existing passwords keep working. Passwords are stored as scrypt hashes; repeated wrong passwords lock that name for 15
minutes; sign-ins last `SESSION_HOURS` (20; keep it at 20 or more, because WCAG 2.1 SC 2.2.1 allows a time limit with no warning only if it is at least 20 hours). Use HTTPS. `python -m webapp.users reset NAME` prints a new
temporary password if an admin is locked out.

### On one person's own computer

`AUTH_MODE=none` (the default): no sign-in, one built-in account. Documents uploaded before accounts existed
belong to that built-in account; if the server later switches to `local` or `sso`, they stay with it (an admin
can remove it from the Admin Settings page).

## AI alt text (optional)

Only the alt-text step can use AI. Text extraction, OCR, tagging, tables and the checks always run on the server.

- `ALT_PROVIDER=none`: nothing ever leaves the server. Staff write alt text on the review screen.
- `ALT_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`: Claude API. Use an institutional agreement, not a personal
  account. Claude is also available through Amazon Bedrock and Google Vertex AI under existing cloud contracts;
  those can be added as providers.
- `ALT_PROVIDER=openai-compatible` with `ALT_BASE_URL` and `ALT_MODEL` (and `ALT_API_KEY` if needed): any API that
  accepts OpenAI-style chat requests with images. That covers a self-hosted open-weight vision model (for example
  under Ollama or vLLM on a GPU server), an institutional AI gateway, and most online AI services: OpenRouter
  (`https://openrouter.ai/api/v1`), DeepInfra (`https://api.deepinfra.com/v1/openai`), OpenAI
  (`https://api.openai.com/v1`), Google Gemini (`https://generativelanguage.googleapis.com/v1beta/openai`) and
  Anthropic (`https://api.anthropic.com/v1`). Optional `ALT_WHERE=online` or `local` sets how the service is
  described to staff (an online service or a self-hosted model); if unset, it is guessed from the address. Requests ask the model not
  to use a "thinking" step (`reasoning_effort: none`), which thinking models such as Gemma 4 or Qwen 3.5 need in
  order to return alt text; a server that rejects the setting is asked again without it.

The provider can also be chosen in the app itself, on the **AI settings** page (pick an online AI service or a model on your own
server, enter its API address, model name and key, and test the connection). Settings saved there are stored in `DATA_DIR/ai_settings.json`,
readable only by the app's user, and take priority over `.env`. To manage AI only through `.env`, set
`AI_SETTINGS_LOCKED=1`; to turn AI off completely, set `ALLOW_AI=0`.

Even with a provider configured, AI is off for each upload unless the uploader turns on its switch. The
accessibility report says when AI suggested alt text or formulas. The server keeps a list of every request (when, which
model, the image size, and the exact text sent with it) in the run's `_ai_log.json` until the document is deleted.
`ALLOW_AI=0` hides the option entirely.

## Math reading (optional, off by default)

Reads formulas inside sentences (X_t, CP^{n+1}, k/2π) as math: MathML in the HTML and `<Formula>` tags with
spoken text in the PDF, so a screen reader says "X sub t" instead of "X t". The **Math Equations** section of the
AI settings page has three tick boxes, each usable alone: "Also use the article's LaTeX from arXiv" (fast, needs no
install, only for articles posted on arXiv; see below), "Read formulas as math" (any typed
article, free for any use; see "The free formula reader" below), and "Use the Marker model on this computer" (any
article; a math-reading model on this server, nothing is sent anywhere; steps 1 and 2 below). With Marker and the
free reader both ticked, Marker is used.

1. Install Marker in its own Python environment (it brings PyTorch and its own models, about 3 GB):
   `python3 -m venv /opt/marker && /opt/marker/bin/pip install marker-pdf`. On an Apple-chip Mac, also
   `pip install mlx-vlm` and use Surya's MLX engine (put its settings in `MATH_READER_ARGS`).
   Speed: `SURYA_INFERENCE_PARALLEL=16` (pages sent to the model at once; default 4) read the 132-page test
   article in 442 s instead of about 600 s on an M4 Pro (24 GB), with the same formulas and 6.2 GB peak memory.
   Above 16 there was no further gain.
2. In `.env`: `MATH_READER_CMD=/opt/marker/bin/marker_single` (and `MATH_READER_ARGS=...` if needed). Raise
   `JOB_TIMEOUT_SECONDS` to 5400: a 130-page math article takes about 20 minutes to read on an M4 Pro.
3. An administrator ticks "Use the Marker model on this computer" under **Math Equations** on the **AI settings** page. It is AI, so it then runs only for documents
   whose uploader turns on the document's AI switch (the switch can be turned on when either AI alt text or math
   reading is set up), and each run is listed in the run's `_ai_log.json`.

How it stays faithful to the text: a formula is used only when every character Marker reads is the character
printed on the page, in order, and its raised and lowered characters sit where they are printed. Anything else
stays as styled text. The final check (`allowed_changes.py`) also refuses any MathML that shows other characters
than the original, unless a person typed and approved the formula's LaTeX on Review Formulas. Speech comes from MathJax and Speech Rule Engine (`tools/math_speech.js`, `npm install` in
`tools/`), with fixes for math papers (Ω is "Omega", not "ohms"; ∧ is "wedge", not "and").

The article's own LaTeX from arXiv: when an article is also posted on arXiv, the tool reads the formulas from the
authors' LaTeX first and uses Marker (when ticked) only for what that doesn't cover. With Marker unticked, articles
not on arXiv get no math reading. This needs outbound HTTPS to `arxiv.org` and
`export.arxiv.org` (for the title search). Only the article's title or its printed arXiv number is sent, never
the document. The authors' own shorthand commands are expanded first (`\newcommand`, `\providecommand`,
`\def` with arguments, `\let`, `\DeclareMathOperator`, `\DeclarePairedDelimiter`). Like Marker, it runs only for documents whose AI switch is on, and each lookup is
listed in the run's `_ai_log.json`. For the engine run from the command line, `MATH_READER=marker` runs Marker
(plus arXiv unless `MATH_ARXIV=0`) and `MATH_READER=arxiv` uses arXiv alone.

### The free formula reader

Formulas are first rebuilt from the letters the PDF already holds (`pdfa11y/math_rules.py`, no model, a few
seconds for a long article): x<sub>1</sub> becomes `x_{1}`, `log` stays one word, one-line numbered equations are
read too. This runs whenever any math reading is on. For formulas inside a line of text it also looks at the page
itself (`pdfa11y/math_page.py`): each character's font tells math letters from ordinary words (so a formula comes
out whole, and double-struck, script, and bold letters are named), and the thin lines drawn at a formula give its
root, overline, underline, or fraction. A formula with a drawn or stacked part the rules can't place for certain
(a root sign with no bar found, a fraction the text stores out of order or with a lost index, limits whose sum
sign the text left out, signs from an extension font) is held
back: it stays the page's own styled text, never a formula that leaves the root or the bar out, and is listed on
the Review Formulas page for a person to type. When Granite is set up, the held formulas that stand whole on one text
line are read from their pictures too, and used only when the reading shows exactly the printed characters and
says how they are set. An equation set on lines of its own inside a paragraph is sent whole, as one picture, and
checked like a display equation (the same marks, the same number of times). A picture reading must also agree
with the lines drawn in the picture: as many fractions, roots, overlines, and underlines as lines, and no empty
part. Pieces of something larger (half a fraction, a column of a matrix) are not sent (`MATH_INLINE_MODEL=0` turns this off; `MATH_INLINE_MAX`, default 400, limits the pictures
per document; `MATH_RULES_FONTS=0` reads from the text alone, as before; `MATH_LAYOUT_CHECK=0` turns off the layout check that leaves a formula as printed when its parts sit somewhere else on the page than its reading says). The numbered equations still shown as pictures (fractions,
roots, stacked layouts) are then read by two free IBM models (`pdfa11y/formula_model.py`): Granite-Docling-258M
(Apache 2.0) first, then CodeFormulaV2 (CDLA-Permissive 2.0) for the ones Granite misread. A reading that is one
mark off (a hat read as a bar, one letter or sign misread, the same letter misread each time it occurs, one bracket
too many) is repaired from the page's own characters, then every reading goes through the same page check as
Marker's. Where such a repair could be made in more than one place, the order of the characters on the page must
single one out; otherwise the reading is left as it failed.

Signs from math fonts: where a PDF gives no character for a glyph of an embedded Type 1 math font (big sum and
integral signs, tall brackets, wide hats in Fourier, Kp, MathDesign, Euler, AMS, and other fonts), the tool reads
the glyph's name from the font itself (`pdfa11y/symbols.py`) so the page check sees the real sign. Fonts stored
as renumbered TrueType subsets (Cambria Math from Word) or as bitmaps carry no names and are left as they are.

Setup (models in their own Python environment, about 1.7 GB with the models):

1. On an Apple-chip Mac: `python3.12 -m venv math-reader/free-venv && math-reader/free-venv/bin/pip install
   mlx-vlm` and download `ibm-granite/granite-docling-258M-mlx` (about 0.6 GB). Elsewhere: a venv with `torch` and
   `transformers` and `ibm-granite/granite-docling-258M` (slow on a CPU: about 30 s an equation). CodeFormulaV2
   (`docling-project/CodeFormulaV2`, about 1.2 GB) needs `torch` and `transformers` in the same environment.
2. In `.env` (or `run-server.sh`): `MATH_MODEL_PYTHON=<that venv>/bin/python`, `MATH_MODEL_GRANITE=<Granite's
   folder>` (a folder name ending in `-mlx` runs on mlx-vlm), and optionally `MATH_MODEL_CODEFORMULA=<its folder>`.
   Optional: `MATH_MODEL_GRANITE2=<a second Granite's folder>` reads only the equations the first Granite's
   reading didn't pass (same Python as Granite unless `MATH_MODEL_PYTHON_GRANITE2` is set).
3. Tick "Read formulas as math". Without the models it still rebuilds what the page's
   letters allow, and the settings page says the models aren't set up.

Speed on the owner's M4 Pro (24 GB): Apple-chip Granite reads an equation in about 0.6 s (3.7 GB of memory).
Reading several at once was slower, so they are read one at a time. Each run is listed in the run's
`_ai_log.json`. For the engine run from the command line, `MATH_READER=free`; `MATH_RULES=0` turns the page's-letters step off.

Saved readings: each reading is kept in `DATA_DIR/math_cache/`, named by a fingerprint (SHA-256) of the PDF's
bytes, the pages read, and the program's settings. Another upload of the exact same PDF reuses it, so a long math
article takes seconds instead of many minutes. A saved reading is deleted with the last document that used it,
or after `RETENTION_DAYS` without use.

License: Marker's code is Apache 2.0, but its model weights use a modified OpenRAIL-M license: free for research,
personal use, and organizations under $5M in funding or revenue; other use needs a license from Datalab. Check
with your legal or IT office before turning it on for course materials.

## Data and privacy summary (for a security review)

- **Stored:** the uploaded PDF, its outputs, reviewer decisions (alt text, OCR corrections), the folder
  name if one was typed, and timestamps. For each account: user name, display name and email (if the sign-on
  sends them), a password hash (local accounts only), last-active time and usage counts. No student data is collected by the app, though uploaded course
  files could contain some.
- **Where:** only in `DATA_DIR` on this server.
- **How long:** documents are deleted automatically after `RETENTION_DAYS`; users can delete any document
  sooner. Removing an account deletes its documents at once.
- **Sent elsewhere:** nothing, unless an AI provider is configured *and* the uploader allows it for that document.
  Then only each image and up to 600 characters of nearby text go to the configured model, and each request is logged.
- **Access:** each document is visible only to the account that uploaded it; admins see usage counts only.
  The server's own history of a document (`changes.jsonl`) records who made each change.
- **Security measures:** sign-in (university SSO or local accounts), form tokens against cross-site requests, uploads checked to be PDFs, size limit,
  unguessable document IDs, the remediated HTML preview served in a sandbox, each job run in a separate process
  with a time limit, the service runs as an unprivileged user.
- **Not yet in the pilot:** a separate audit log of sign-ins (the proxy's access log has them), encryption at
  rest (use an encrypted disk/volume).

## Backups

Optional. Documents expire after 30 days anyway. If you want them, back up `DATA_DIR` (or the Docker volume);
the SQLite file can be copied while the app runs.

## Checking that it works

1. `curl http://127.0.0.1:8000/healthz` returns `{"ok": true, ...}`.
2. Upload a short PDF in the browser; it should reach "Needs review" within a couple of minutes.
3. If a job fails, its page shows the engine's error output under "Technical details", and the full log is in
   `DATA_DIR/jobs/<id>/runs/<n>/run.log`. Common causes: Chromium missing (`CHROME` path), Tesseract missing.
