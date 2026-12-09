# PDF Accessibility Tool (beta)

A web app that finds and fixes accessibility problems in course PDFs so they meet **WCAG 2.1 Level AA**, then
checks its own work. Built for a university's instructional designers to remediate the PDFs that YuJa Panorama
flags in Moodle, ahead of the ADA Title II deadline.

**How it works for the person using it**

1. **Upload** a PDF (a syllabus, a handout, a scanned reading, a journal article).
2. The tool **remediates** it in the background: it reads the text (running OCR on scans), rebuilds headings,
   lists, tables, links and reading order, and turns the result into an accessible HTML page and a tagged PDF.
3. **Review**: a person approves the alt text for each image and, for scans, proofreads the words the OCR may have
   misread. Saving rebuilds the document with those changes.
4. **Check report**: proof that the text is unchanged (word for word, apart from allowed accessibility
   additions), plus the automated WCAG checks on the outputs.
5. **Download** the HTML page, a split-for-LMS set (each part under Panorama's 3,000-word limit), the tagged PDF,
   and the report.

The app's own pages are built to WCAG 2.1 AA and are tested with axe-core (see `tests/a11y`).

**Several people can share one server.** Each person signs in (university single sign-on, or accounts with
passwords) and sees only their own documents. Uploads take turns, so nobody's handout waits behind someone
else's whole semester, and admins get a page with usage per account. On a laptop it runs for one person with
no sign-in.

**AI is optional and off by default.** Only the alt-text step can use AI. An administrator chooses the provider
(none, the Claude API, or a self-hosted model), and each upload has its own switch, so library-licensed readings
can stay entirely on the server. Every request sent to a model is listed on the document's "AI use" page.

## Quick start (on a laptop, for a try-out)

Needs Python 3.11+, Node 18+, Tesseract OCR, and Google Chrome or Chromium.

```bash
pip install -r requirements.txt
(cd tools && npm install)
uvicorn webapp.main:app --port 8000
# open http://localhost:8000
```

On a Mac: `brew install tesseract node python`. Set `CHROME=/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome`
if Chrome isn't at `/usr/bin/google-chrome`.

Or with Docker: `docker compose up -d --build`, then open http://localhost:8000.

## For IT

[docs/SETUP-IT.md](docs/SETUP-IT.md) covers server sizing, installation (Docker or Ubuntu with systemd), HTTPS,
settings, sign-in (university SSO or local accounts), data retention, backups, AI configuration, and updates.

## Documentation

| Document | For |
|---|---|
| [docs/USER-GUIDE.md](docs/USER-GUIDE.md) | Instructional designers using the app |
| [docs/SETUP-IT.md](docs/SETUP-IT.md) | Whoever installs and runs it |
| [docs/ENGINE.md](docs/ENGINE.md) | How the remediation engine works, the content rule, and its limits |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Code layout and tests |

## Repository layout

```
pdfa11y/     the remediation engine (audit, extract, render, verify, AI providers)
webapp/      the web app (FastAPI): pages, job queue, review logic, templates
tools/       axe-core accessibility check (Node)
samples/     reviewed alt text and OCR corrections for the six pilot samples (no PDFs)
tests/       unit and end-to-end tests, the app's own accessibility check, and the sample regression suite
deploy/      Ubuntu install script, systemd service, reverse proxy example
```

Course PDFs are copyrighted and are never committed: `.gitignore` excludes every `*.pdf`.
