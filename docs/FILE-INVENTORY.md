# PDF Accessibility Tool: File Inventory

**Rule:** All of the tool's files are kept in the tool's folder (`~/pdfaccessibilitytool`) unless they must live somewhere else, such as the AI model in Ollama's folder. Everything the tool needs to run is listed here, inside the tool's folder and outside it. This file is updated whenever the tool's files are added, moved, or removed.

**Last updated:** December 29, 2026. Added two optional programs, veraPDF and Java, and the veraPDF launcher; the tool doesn’t need them to run.

## Summary

- **Total the tool needs to run: about 24 GB.**
  - The tool's folder (4.9 GB), including the free formula reader (2.8 GB), the picture finder (about 1 GB), and the scanned-table reader model (203 MB).
  - The alt text AI model gemma4:26b in Ollama (15 GB on disk).
  - Shared software: Homebrew and its packages (2.5 GB, including 407 MB for the optional veraPDF and Java), Google Chrome (1.5 GB), Tailscale (77 MB), and the Noto fonts (147 MB).
- **Your work** (uploaded PDFs, fixed versions, user accounts, and settings) lives in one folder: `~/pdfaccessibilitytool/data` (25 MB). Back up that folder if you back up anything.
- **Nothing the tool needs is in OneDrive.** OneDrive holds only this inventory, test results, and sample PDFs.

## Changes Log

- **2026-12-28, unreadable scanned pages:** A scanned page that can't be read now stays in the document as a picture, with a warning on Review Scanned Text (PR 175, live at 12:21 PM CT). No programs or models added, moved, or removed; one small code file was added, `pdfa11y/unread.py`.
  - Deleted for good, on the owner's request: the test copy `~/pr173-check` (560 MB). Results: OneDrive `PAC tests/Scanned pages 2026-12-28`.
- **2026-12-28, scanned pages:** Scanned pages inside mostly typed PDFs are now read (PR 173, live at 9:14 AM CT). No programs, models, or files added, moved, or removed. The quick look at such pages is kept in `data/scan_cache` with the PDF's other readings, and deleted with the document.
  - Deleted for good, on the owner's request: the two older safety copies of the database, `data/jobs.sqlite3.bak-pre-pr11` and `data/jobs.sqlite3.bak-pre-signin` (56 KB).
  - The test copies used to check the change were in `~/pr173-check`, outside the tool's folder (deleted later that day). Results: OneDrive `PAC tests/Scanned pages 2026-12-28`.
- **2026-12-28, cleanup:** Owner's request: unused files (about 4.7 GB) were moved to the Mac's Trash; the space comes back when the Trash is emptied. The tool's folder is now 4.9 GB.
  - Moved: `math-reader/free-reader-training` (3.3 GB), `math-reader/free-models-test` (1.1 GB), two test copies outside the tool's folder (`~/pr167-check`, 103 MB, and `~/pr171-check`, 167 MB), and a safety copy of one document in OneDrive (24 MB).
  - Kept: everything in `math-reader/free-reader` (2.8 GB), including the live model and the two fallback models.
  - Deleted for good, on the owner's request: the December 22 safety copy of the database, `data/jobs.sqlite3.bak-pre-pr163-2026-12-22` (48 KB).
- **2026-12-28:**
  - Code review fixes. No programs or models added, moved, or removed. Three code files are new in the tool's folder: `tools/check_samples.py` (the all-samples check), `pyproject.toml` (settings for the Ruff code checker), and `.github/workflows/checks.yml` (runs Ruff and the unit tests on GitHub; nothing runs on this Mac).
  - `data/sample-check` is made the first time the all-samples check is run: the accepted numbers of each sample (`baseline.json`) and the last run's report (`last-run.json`). They name the sample files, so they stay on this Mac. The copies of the samples the check works on are deleted when it ends.
  - `data/alt_cache` now also keeps the words read inside a PDF's pictures, and `data/scan_cache` now also keeps the check of each uploaded PDF (typed ones too), so a rebuild after review doesn't repeat them. Both are deleted with the document, as before.
  - Two packages used only for checking code were added to the list for developers (`ruff`, `pip-audit` in `requirements-dev.txt`); the tool doesn't need them to run.
  - `requirements.lock` is new in the tool's folder: the exact package versions this Mac runs, so the same setup can be rebuilt. No package was installed or changed.
  - All 33 samples were checked before and after in a separate copy (`~/pr171-check`, 167 MB, outside the tool's folder; moved to the Trash later that day). Results: OneDrive `PAC tests/PR 171 check 2026-12-28`.
- **2026-12-27:**
  - Removed Marker, the old formula reader (unticked since December 18, owner's request): `math-reader/venv` and `math-reader/models` (2.6 GB) and its log folder `~/.cache/datalab` (23 MB) were moved to the Trash; the space comes back when the Trash is emptied. The free formula reader and the arXiv lookup are unchanged.
  - Took Marker's settings out of `run-server.sh` (they stop applying at the next restart). Safety copy: `data/run-server.sh.bak-pre-marker-removal`.
- **2026-12-22 (PR 163, live since 4:37 PM CT):**
  - `data/contact.json` is made when the contact email is first saved on the Admin Settings page. The Error Log is a new table inside `data/jobs.sqlite3`. No packages added.
  - Safety copy of the database from before the update: `data/jobs.sqlite3.bak-pre-pr163-2026-12-22`.
- **2026-12-19 (evening):**
  - `math-reader/free-reader-training` is now 3.3 GB after a second training trial: a trial model (611 MB), its add-on (93 MB), and scoring files (277 MB), all test only. The tool doesn't use them.
- **2026-12-19 (afternoon):**
  - Code updates through PR 133 (main 314b275). No packages added.
  - Switched the formula reader to a Granite retrained on multi-line equations (owner's choice): `math-reader/free-reader/granite-ml-fused-mlx` (611 MB) is now in use. `granite-v4-fused-mlx` stays beside it as the rollback, and `granite-docling-258M-mlx` as the second rollback. Backup `data/run-server.sh.bak-pre-ml-granite`: copy it back over `run-server.sh` and restart to return to v4.
  - Cleanup (owner's OK): old training data, test runs, and Mac download caches deleted. `math-reader/free-reader-training` is now 2.4 GB (test data, the unused v5 model, and test runs).
- **2026-12-19:**
  - Code updates through PR 126 (main 9b7a0af). No packages added.
  - Trained the Apple-chip Granite on equations from openly licensed arXiv papers (owner's choice) and switched the formula reader to it: `math-reader/free-reader/granite-v4-fused-mlx` (611 MB) is now in use; `granite-docling-258M-mlx` stays beside it as the rollback copy. `run-server.sh` points at the new model; backup `data/run-server.sh.bak-pre-trained-granite`.
  - Added a test folder, `math-reader/free-reader-training` (511 MB, kept out of git): training data, scripts, earlier trained add-ons, and test runs. The tool doesn't use it.
- **2026-12-18:**
  - Code updates through PR 121 (main 9a61902), including the settings page (PR 120), older sample gaps (PR 116), and the leftovers fix (PR 121). No files were added, moved, or removed.
  - Switched the formula reading to the free reader (PR 118, owner's choice): moved the Apple-chip Granite model and its Python setup out of the test folder into `math-reader/free-reader` (1.6 GB: `venv` 1.0 GB with mlx-vlm 0.8.5, `granite-docling-258M-mlx` 616 MB). `run-server.sh` points at them. Marker is unticked but kept, in case it's ticked again. The test folder is now 1.1 GB. Added backups `data/run-server.sh.bak-pre-free-reader` and `data/math_settings.json.bak-pre-free-reader`.
  - The test folder `math-reader/free-models-test` grew to 2.7 GB: added `mlx-venv` (1.0 GB, its own Python 3.12 setup from Homebrew with mlx-vlm 0.8.5) and the Apple-chip (MLX) version of Granite-Docling-258M (616 MB, Apache 2.0) for a speed test. The tool doesn't use them. They're optional and can be deleted.
- **2026-12-17/18:**
  - Added a test folder, `math-reader/free-models-test` (1.1 GB, kept out of git), holding two free IBM formula models (Granite-Docling-258M, Apache 2.0, and CodeFormulaV2, CDLA-Permissive 2.0) for a test against Marker. The tool doesn't use them. They're optional and can be deleted.
  - Languages (PR 108): installed lingua-language-detector 2.2.0 in `.venv` (293 MB; `.venv` now 1.6 GB), Homebrew `tesseract-lang` 4.1.0 (654 MB, OCR packs for 163 languages), and the Noto fonts (font-noto-sans 2.015, font-noto-sans-cjk 2.004, and Noto Sans Arabic, Hebrew, and Devanagari: 78 files, 147 MB, in `~/Library/Fonts`).
  - Added the optional scanned-table reader (IBM Docling TableFormer, accurate version, CDLA-Permissive 2.0, PR 105). It installed docling-ibm-models 4.0.6, opencv-python-headless 5.1.0.95, and torchvision 0.29.2 in `.venv` (now 1.4 GB) and put the model in `models/tableformer-accurate` (203 MB, kept out of git). To turn it off, delete that folder or set `TABLE_MODEL=off`.
  - Added the optional picture finder for scanned pages (IBM Docling layout model "Heron", Apache 2.0, PR 100). It installed torch 2.16.0 and transformers 5.27.1 in `.venv` (now 1.3 GB, up from 462 MB) and put the model in `models/docling-layout-heron` (164 MB, kept out of git). To turn it off, delete that folder or set `LAYOUT_MODEL=off`.
- **2026-12-16:**
  - Updated the code to PR 88 (separate arXiv and Marker tick boxes under Math Equations). No files added, moved, or removed. With only the arXiv box ticked, the math reader folder isn't used.
- **2026-12-15:**
  - Updated the code to PRs 85, 86, and 87 (no files added, moved, or removed).
  - Deleted the pix2tex trial reader (`math-reader/pix2tex-venv`, 1.3 GB). Its test results stay in OneDrive.
  - Updated the code to PR 84. The article's own LaTeX from arXiv is saved with the Marker reading in `data/math_cache` (no new files). The Mac must be able to reach arxiv.org and export.arxiv.org for this (optional: without it, Marker alone is used).
  - Installed pix2tex 0.1.4 in `math-reader/pix2tex-venv` (1.3 GB, its model inside) for a test as a second formula reader. The tool doesn't use it. It's optional and can be deleted.
  - Updated the code to PR 83.
  - Deleted the old math model copies in `~/.cache` (1.45 GB). They are now only in `math-reader/models`.
  - Copied a 132-page math journal article (the "Calabi-Yau" test article) into OneDrive "PDF Samples" as a test sample.
  - Added the "Speed profile 2026-12-15" folder in OneDrive (test results).
  - Updated the code to PR 76.
- **2026-12-14:**
  - Moved the math reader from `~/math-test` into `math-reader/venv`, then deleted `~/math-test` (from the Trash).
  - Copied the math models into `math-reader/models`, and pointed `run-server.sh` at them with downloads turned off.
  - Removed these from Ollama: the trial alt text models (minicpm-v4.5, gemma4:12b, and qwen3-vl:8b-instruct) and 18.7 GB of unused model pieces.
  - Removed these trial math files: Nougat (`~/.cache/torch/hub`) and `~/nltk_data`.
  - Removed the temporary imgcheck test folders.
  - About 44 GB freed in all.

## Inside the Tool's Folder: ~/pdfaccessibilitytool (4.9 GB)

### Code and Programs

| Location | Size | What It Is | Needed? |
|---|---|---|---|
| webapp | 0.6 MB | The website part of the tool (pages, sign-in, and uploads) | Required |
| pdfa11y | 0.8 MB | The engine that checks and fixes PDFs | Required |
| .venv | 1.6 GB | The tool's Python add-ons (Python 3.12.16), including WeasyPrint 70.0, PyMuPDF 2.2, pdfplumber 0.11.11, pikepdf 10.18.4, cydifflib 1.2.0, FastAPI 0.165.2, and uvicorn 0.56.0, plus torch 2.16.0 and transformers 5.27.1 for the picture finder, and torchvision 0.29.2, docling-ibm-models 4.0.6, and opencv-python-headless 5.1.0.95 for the scanned-table reader, and lingua-language-detector 2.2.0 for document languages | Required |
| models/docling-layout-heron | 164 MB | Picture finder for scanned pages: marks maps, photos, and drawings so they are kept as pictures | Optional (needed for pictures on scanned pages) |
| models/tableformer-accurate | 203 MB | Scanned-table reader (IBM Docling TableFormer accurate, CDLA-Permissive 2.0, PR 105): sorts the OCR'd words of a table into rows and columns; turn off with `TABLE_MODEL=off` | Optional (needed for tables on scanned pages) |
| tools (mostly node_modules) | 67 MB | Node helpers: the accessibility checker (axe-core, run in Chrome through playwright-core) and math speech (mathjax-full and speech-rule-engine) | Required |
| math-reader/free-reader | 2.8 GB | The free formula reader: `venv` (1.0 GB, mlx-vlm 0.8.5 on Homebrew Python 3.12), `granite-ml-fused-mlx` (611 MB, Granite-Docling-258M trained on arXiv equations and then on multi-line equations; in use), `granite-v4-fused-mlx` (611 MB, rollback), and `granite-docling-258M-mlx` (616 MB, IBM, Apache 2.0; second rollback) | Required for the free formula reader (the current math setting); the rollback copies are Optional |
| run-server.sh | 1 KB | The start-up script. It holds all the tool's settings: sign-in on, the free formula reader's location, offline mode for it, and keep-awake | Required |
| mac | 1.7 MB | Source and build of the "PDF Accessibility" app icon and launcher | Required to rebuild the launcher |
| mac/build/PDF Accessibility (old).app | 0.6 MB | The previous launcher, kept after an update | Optional (safe to delete) |
| start-mac.command | 0.5 KB | An older double-click starter without sign-in or math reading | Optional (safe to delete) |
| .git | 5 MB | Version history of the code | Required for updates |
| docs, tests, samples, deploy, Dockerfile, and requirements files | 0.3 MB | Notes, automatic tests, sample files, and setup for other kinds of servers | Part of the code (tiny) |
| data-server.log | 3.5 MB | The tool's running diary, used to find problems | Optional, but useful; it grows slowly |

The files that are kept only on this Mac (not in the code repository) are listed in `.git/info/exclude`: `.venv/`, `data/`, `tools/node_modules/`, `math-reader/`, `models/` (also in `.gitignore`), `run-server.sh`, `start-mac.command`, and `data-server.log`.

### Your Data: data (25 MB)

| Location | Size | What It Is | Needed? |
|---|---|---|---|
| data/jobs | 25 MB | 3 documents: each original PDF, its latest fixed versions (earlier runs keep only their record of AI requests), review notes, and change history. The stored web copy names each picture of the review folder instead of holding a second copy; downloads put the pictures back in | Required (your work) |
| data/jobs.sqlite3 | 48 KB | The list of documents, the user accounts, who is signed in, and the Error Log | Required |
| data/ai_settings.json | 4 KB | Which AI model writes alt text (gemma4:26b in Ollama) | Required |
| data/contact.json | 4 KB | The address the Email the Administrator links write to, set on the Admin Settings page (made the first time it is saved) | Optional |
| data/math_settings.json | 4 KB | Whether articles are looked up on arXiv | Required |
| data/math_cache | 308 KB | Saved formula readings, so the same PDF uploaded again isn't read twice. The tool creates it after its first math reading | Created automatically |
| data/alt_cache | 16 KB | Saved AI alt-text drafts by PDF, and the words read inside its pictures, so the same PDF uploaded again or rebuilt after review doesn't ask the AI or read them again. Deleted with the last document made from that PDF, or after the retention period | Created automatically |
| data/scan_cache | 64 KB | Saved results of slow steps, one folder per PDF: a scan's text recognition, layout, and table reading, and for every PDF the check of the original, so the same PDF uploaded again or rebuilt after review doesn't repeat them. Deleted with the last document made from that PDF, or after the retention period | Created automatically |
| data/remembered_fixes.json | 20 KB | Reviewers' corrections (alt text for a picture, a formula's LaTeX), offered as suggestions when the same item turns up in a later upload. Keeps no names. Not tied to one document | Created automatically |
| data/sample-check | none yet | Made by the all-samples check (`tools/check_samples.py`): the accepted numbers of each sample and the last run's report. Names the sample files; holds none of their text | Optional (safe to delete) |
| data/ai_settings.json.bak-pre-26b | 4 KB | Safety copy of the AI settings from before the switch to gemma4:26b | Optional (safe to delete) |
| data/run-server.sh.bak-pre-signin, .bak-pre-math, .bak-pre-move, .bak-pre-models, .bak-pre-parallel16, and .bak-pre-free-reader, .bak-pre-trained-granite, .bak-pre-ml-granite, and .bak-pre-marker-removal, plus data/math_settings.json.bak-pre-free-reader | 32 KB | Safety copies from before past changes. To return to the v4 model, copy .bak-pre-ml-granite (December 19) back and restart. The older ones name Marker, but can't bring it back | Optional (safe to delete) |

## Needed Outside the Tool's Folder

These must live elsewhere because they are system programs or are managed by their own installers.

| Item and Location | Version | Size | Purpose | Needed? |
|---|---|---|---|---|
| PDF Accessibility app: /Applications/PDF Accessibility.app | 2.0 | 0.4 MB | The icon you double-click. It starts `run-server.sh` if the tool isn't running and opens it in your browser | Required (how you start the tool) |
| Ollama: /opt/homebrew (Homebrew package) | 0.40.21 | 69 MB | Runs the alt text AI model on this Mac | Required for AI alt text |
| Ollama models: ~/.ollama/models | gemma4:26b | 15 GB | The alt text AI model, the only model installed | Required for AI alt text |
| Ollama start-up: ~/Library/LaunchAgents/sh.brew.ollama.plist | n/a | 1 KB | Starts Ollama when you log in (flash attention on) | Required for AI alt text |
| Ollama log: /opt/homebrew/var/log/ollama.log | n/a | 6 MB | Ollama's running diary | Optional |
| Homebrew: /opt/homebrew | 7.0.20 | 2.5 GB in all | The installer for the programs below | Required |
| Python: python@3.12 (Homebrew) | 3.12.16 | 79 MB | Runs the tool and the math reader (both of their add-on folders are built on it) | Required |
| Python: python@3.15 (Homebrew) | 3.15.2 | 86 MB | Needed by other Homebrew packages, not by the tool directly | Leave installed |
| Node: node (Homebrew) | 26.14.0 | 76 MB | Runs the accessibility checker and math speech helpers in `tools` | Required |
| Tesseract: tesseract and leptonica (Homebrew) | 5.5.5 and 1.87.0 | 33 MB | Reads text from scanned pages | Required |
| Tesseract languages: tesseract-lang (Homebrew) | 4.1.0 | 654 MB | OCR packs for 163 languages, so scans with French, Spanish, Chinese, and other passages are read in their own language | Optional (OCR for other languages) |
| Noto fonts: ~/Library/Fonts (Homebrew casks font-noto-sans, font-noto-sans-cjk, font-noto-sans-arabic, font-noto-sans-hebrew, and font-noto-sans-devanagari) | 2.015, 2.004, and latest | 147 MB | Let the fixed PDFs print Chinese, Japanese, Korean, Arabic, Hebrew, Hindi, Russian, and Greek text | Optional (printing other scripts in PDFs) |
| Drawing and font libraries: pango, cairo, harfbuzz, fontconfig, freetype, glib, and libffi (Homebrew) | 1.59.0, 1.18.6, 15.2.0, 2.18.4, 2.15.0, 2.90.2, and 3.8.3 | 70 MB | Used by WeasyPrint to build the fixed PDFs | Required |
| SQLite: sqlite (Homebrew) | 3.54.1 | 4 MB | The database program | Required |
| veraPDF: verapdf (Homebrew) | 1.30.4 | 33 MB | Used only to check finished PDFs against PDF/UA-1; the tool doesn’t need it | Optional |
| Java: openjdk (Homebrew) | 27.0.1.1 | 374 MB | Runs veraPDF; only veraPDF uses it | Optional |
| veraPDF app: /Applications/veraPDF.app | n/a | 0.8 MB | A small launcher that opens veraPDF’s window | Optional |
| Google Chrome: /Applications/Google Chrome.app | 158.0 | 1.5 GB | Runs behind the scenes to check pages for accessibility and to take the page picture in reports | Required |
| Tailscale: /Applications/Tailscale.app (login item) | 1.106.4 | 77 MB | Makes the tool reachable from the internet. Funnel is on: `https://pdf-tool.<tailnet>.ts.net` passes visitors to the tool at 127.0.0.1:8000 | Required for the public link; Optional if only used on this Mac |
| Keep-awake: `caffeinate -is` in run-server.sh | macOS | none | Keeps the Mac awake while the tool runs. The Mac's own setting is "sleep 0" while caffeinate runs; display and disk sleep after 10 minutes, which doesn't affect the tool | Required while sharing |

Not installed and not used: Poppler, qpdf, and Ghostscript.

There is no start-up entry for the tool itself: it starts when you open the app icon. Other login items on the Mac (such as OneDrive) are not related to the tool.

## Not Needed to Run: Test Results and Samples in OneDrive

These are in the OneDrive Claude folder. The tool doesn't use them.

| Location | Size | What It Is |
|---|---|---|
| This inventory file | small | This list. A copy is also kept in the code repository (docs/) |
| PDF Samples | 19 MB | Sample PDFs for testing changes, including the 132-page math journal article added on December 15 |
| Fixed Versions | 30 MB | Earlier fixed sample files |
| PAC tests | 448 MB | Results from the PAC checker tests and the math reading trials |
| Speed profile 2026-12-15 | 1 MB | Speed measurements of the step after math reading |
| Gemma speed test 2026-12-11, Alt text model test 2026-12-11, and alt-text-comparison (six folders) | 98 MB | Results from the alt text model and prompt trials |

The test results can be deleted whenever you no longer need them.
