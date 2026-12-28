# Development

## Layout

| Path | What it does |
|---|---|
| `pdfa11y/pipeline.py` | One document end to end: audit → extract → alt text → render → verify → result JSON |
| `pdfa11y/providers.py` | AI providers for alt text (none / Claude API / OpenAI-compatible). Add new ones here |
| `pdfa11y/mixed.py` | Files of typed pages and scanned pages (a JSTOR article's typed cover before the scans): each whole page is read by the reader that fits it, typed pages from their text and scanned pages by text recognition. A file of one kind is never split. In a mostly typed file, a page that is mostly a picture with little typed text gets one quick look with Tesseract (`text_scans`): a scan of printed text with no hidden text behind it is read as a scanned page, while photos, maps, charts, and handwriting stay pictures |
| `pdfa11y/unread.py` | Scanned pages that text recognition can't read (blurry, faint, handwritten): told apart from blank pages, photos, and readable pages, kept in the copy as a picture, and asked about in Review Scanned Text with a description already filled in. Never sent to the AI. |
| `pdfa11y/math_reader.py` + `tools/math_speech.js` | Math reading (admin switch): LaTeX readings of the formulas (from arXiv, the page's own letters, and free models), proven character by character against the page, to MathML and spoken text |
| `pdfa11y/math_page.py` | Where each character of the text stands on the page (font, size, place) and the thin lines drawn there, for the rules that rebuild formulas inside a line of text (`math_rules.py`) |
| `pdfa11y/math_layout.py` | The layout check: a formula whose characters match the page is put in as math only when its parts (raised and lowered parts, fractions, limits, accents, drawn bars, rows) also sit on the page where its MathML puts them. A formula that fails stays as printed and is listed on Review Formulas, where a person's approval puts it in as math. `MATH_LAYOUT_CHECK=0` turns it off |
| `webapp/main.py` | Routes: upload, job pages, review, report, AI log, downloads, preview |
| `webapp/worker.py` | Background threads that run the engine in a subprocess per job, plus retention cleanup |
| `webapp/jobs.py` | Job folders, review state (`review.json`), engine sidecars for rebuilds, review status |
| `webapp/db.py` | SQLite job table, and the queue order (people take turns; AI documents take turns on the model) |
| `webapp/users.py` | Accounts, sign-in sessions, SSO header sign-in, usage counts, `python -m webapp.users` |
| `webapp/templates/` | Jinja templates (accessible markup: labels, error summary, live status) |

A job's review lives in `data/jobs/<id>/review.json`. Saving the review writes the engine's sidecar files
(`reviewed.alt.json`, `fixes.json`) into a new run folder and re-runs the engine, which never calls AI again for
images that already have an entry. Approvals alone don't trigger a rebuild.

## Tests

```bash
pip install -r requirements-dev.txt && (cd tools && npm install)
python -m pytest                                   # unit + end-to-end web app tests (generated PDF, ~10 s)
SAMPLES_DIR=/path/to/samples python -m pytest tests/regression -v   # pilot samples, 5.0-ez6.pdf, and the Calabi-Yau math article (~12 min)
```

The regression suite asserts, for each sample: content check identical (HTML page and PDF), zero axe
violations, 320 px reflow, clean PDF re-audit with PDF/UA marker/title/language and alt on every figure, only
advisory LMS findings, no AI requests, and no drift from `tests/regression/baseline.json`. The Calabi-Yau math
article (132 pages) doesn't match word for word yet (words beside inline formulas): its count of unexplained
differences is kept in the baseline and may not grow. After an intended
change, re-run with `UPDATE_BASELINE=1` and review the baseline diff.

Every pull request also runs Ruff's bug rules (`ruff check .`, settings in `pyproject.toml`) and the unit tests
on GitHub (`.github/workflows/checks.yml`). Both must pass before a merge.

### All samples, with a review and a rebuild

```bash
python tools/check_samples.py /path/to/samples            # every PDF in the folder; exit code 1 if one got worse
python tools/check_samples.py /path/to/samples --update   # accept this run's numbers
```

Run it on the Mac before merging a change to the engine or to how review answers are saved. Each sample is
uploaded to a private copy of the web app (in `data/sample-check/`, deleted at the end), processed with formulas
read as math, "reviewed" (answers written the way the review pages save them), and built again. It fails a sample
that got worse on first upload (a check that used to pass, more unexplained differences, fewer formulas read) or
whose answers are not with their items after the rebuild (picture descriptions, formula answers, checked table
numbers). It prints the seconds of both builds beside the accepted ones. The accepted numbers
(`data/sample-check/baseline.json`) name the sample files, so they stay out of the repository.

The app's own accessibility check (needs the app running and one processed job):

```bash
uvicorn webapp.main:app --port 8000 &
node tests/a11y/check_app_pages.js http://localhost:8000 <job_id> /tmp/a11y.json
```

Every document has an `owner_id`; `main.get_job(request, id)` returns 404 for anyone else's document, so every
route that takes a job id must go through it. `tests/test_multiuser.py` covers sign-in, privacy, the queue and
the Admin Settings page. To check the sign-in and admin pages for accessibility, run the server with `AUTH_MODE=local`
and pass `LOGIN_USER` and `LOGIN_PASSWORD` (an admin) to `check_app_pages.js`.

## Rules for changes

- **Content fidelity.** Never change a document's text unless an accessibility requirement needs it, and mark
  every such change (`data-a11y="added"` or `data-a11y-original`) so `verify.content_check` can account for it.
  See `docs/ENGINE.md`.
- **Never commit PDFs.** Sample documents are copyrighted.
- When Panorama flags something new, add the rule to `verify.lms_checks` and the fix to the renderer, then run
  the regression suite.
