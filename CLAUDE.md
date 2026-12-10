# Notes for Claude sessions

- Pilot web app (FastAPI, `webapp/`) around the remediation engine (`pdfa11y/`). Read docs/DEVELOPMENT.md first.
- The owner is not a developer: explain choices in plain language. Ask before merging to main.
- Content-fidelity rule is non-negotiable: remediated text must equal the original except marked accessibility
  changes. Run `SAMPLES_DIR=... python -m pytest tests/regression` after engine changes.
- Never commit PDFs (copyrighted course materials). `.gitignore` blocks `*.pdf`.
- Keep the AI alt-text step swappable and off by default (`pdfa11y/providers.py`); log every request.
- The app's own pages must pass WCAG 2.1 AA (`tests/a11y/check_app_pages.js`).
- App wording uses the Oxford comma ("A, B, and C"), per the owner. Apply it to every new or changed user-facing text.
- Headings and page titles use title case ("What the Tool Found and Fixed"), per the owner: `webapp/wording.py` `title_case`, or the `titlecase` template filter for headings built from labels. Never title-case file or folder names.
