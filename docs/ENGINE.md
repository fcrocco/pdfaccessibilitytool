# The remediation engine (`pdfa11y/`)

This is the engine the web app runs for each document. It started as the prototype built in the earlier
conversation and can still be used on its own from the command line.

Identify → fix → verify, for born-digital and scanned PDFs. Outputs are a single self-contained
accessible HTML file (works as a Moodle/Canvas page or file) and a tagged PDF/UA-1, plus a JSON result
with before/after findings.

## Setup

Python 3.11+ and Node 18+.

```bash
pip install pymupdf pdfplumber pikepdf pytesseract pyspellchecker weasyprint pillow numpy latex2mathml beautifulsoup4 lxml
# Tesseract OCR 5 (macOS: brew install tesseract; Windows: UB Mannheim installer; Linux: apt install tesseract-ocr)
cd tools && npm install axe-core playwright-core && cd ..
# axe check uses an installed Chrome; set CHROME=/path/to/chrome if it isn't at /usr/bin/google-chrome
```

Optional AI alt text: see `pdfa11y/providers.py` (any online API or self-hosted model behind an
OpenAI-compatible endpoint). Clear this with data governance first: it sends the images and the surrounding text
to the model. `--no-ai` keeps a document entirely local, and every AI request is written to `<name>_ai_log.json`.

## Run

```bash
python -m pdfa11y.pipeline input.pdf out/ --name mydoc [--alt mydoc.alt.json] [--fixes mydoc.fixes.json] [--no-ai]
```

Writes `out/mydoc_accessible.html` (with a Contents list when it has 6+ sections), `out/mydoc_accessible.pdf`, `out/mydoc_result.json` (audit before,
re-audit after, axe-core results, PDF/UA structure stats, text fidelity), `out/mydoc_ai_log.json`, `out/images/` (each image
with an `index.json`, for the review screen), and `out/mydoc_html_view.png`.

To audit only: `python -c "from pdfa11y.audit import audit_pdf; import json; print(json.dumps(audit_pdf('x.pdf'), indent=1))"`

## Modules

| File | Role |
|---|---|
| `pdfa11y/audit.py` | Identify: checks mapped to WCAG SCs (tags, title, language, OCR quality, alt text, headings, tables, blank icon glyphs, color-only highlights, bookmarks, tab order, Unicode maps, contrast). |
| `pdfa11y/extract_digital.py` | Fix (born-digital): XY-cut reading order (incl. two-column, and desktop-publishing columns only a few points apart), headings (incl. from the PDF's bookmarks), lists and numbered references, ruled and booktabs tables with multi-level headers, figure/table captions, display equations, sub/superscripts, de-hyphenation, links, inline icons, margin notes, headers/footers as artifacts. |
| `pdfa11y/extract_scan.py` | Fix (scans): spread splitting, image cleanup + Tesseract OCR, running-head removal, skew-aware paragraphs, headings, look-alike OCR corrections. |
| `pdfa11y/symbols.py` | Repairs math/symbol fonts that map glyphs to the wrong Unicode (verified table for Elsevier Adv* fonts), rebuilds missing spaces from glyph positions, and expands ligatures. Unknown symbol fonts are flagged, not guessed. TeX's extension fonts (CMEX, Latin Modern, TX/PX) store big signs and tall brackets as stray letters (`Z` for an integral sign): those are repaired from the font's slot table, and a font seen storing pieces under letters has no character table, so its punctuation slots are repaired too (`symbols.learn`). |
| `pdfa11y/alt_text.py` | Alt text: reviewed sidecar JSON, else an AI draft (if allowed for the document), else placeholder (flagged as blocking). With AI on, each figure is sent with its caption, the text before and after it, and the words Tesseract reads inside it with high confidence (`pipeline.gather_images`); a repeated image is described once. Compare prompt versions with `tools/compare_alt_prompts.py`. |
| `pdfa11y/providers.py` | Swappable AI providers: none, Claude API, or OpenAI-compatible (any online API or a self-hosted model). |
| `pdfa11y/render.py` | Semantic HTML (lang, title, headings, th scope and colspans, captions, figure alt, MathML equations, reflow-safe tables) and PDF/UA-1 via WeasyPrint, with equations retagged as <Formula> carrying spoken alt text. |
| `pdfa11y/verify.py` + `tools/axe_check.js` | Verify: axe-core (wcag2a/2aa/21a/21aa) + 320 px reflow in headless Chrome, re-audit of the output PDF, figure-alt count, word-level fidelity vs. source, and LMS-checker rules modeled on YuJa Panorama / Ally (table captions, raw-URL link text, vague link text, adjacent links to the same URL, empty links, invalid mailto, content length). |

## Math reading (`pdfa11y/math_reader.py`, admin switch, off by default)

The formulas are read as LaTeX: from the article's own source on arXiv (`arxiv_source.py`), from the page's own letters
(`math_rules.py`), and by free models (`formula_model.py`). Each reading is kept per page as Markdown with `$...$`
formulas; pages count when they have math fonts or symbols. Each formula goes through MathJax and Speech Rule Engine
(`tools/math_speech.js`, ClearSpeak with fixes for math papers) and is then **proven against the page**: its printed
characters (from the MathML, folded with NFKC and a short table of look-alikes, accents matched nearby because
PDFs store them before or after the letter, √ ignored because it's drawn) must appear in the paragraph in order,
with no character added or missing, raised and lowered characters in the same places, and no plain word cut. Only
then the text is replaced by a placeholder; the renderer writes MathML with the original text in
`data-a11y-original` (HTML), or the original styled text inside a span that `render._tag_inline_formulas` tags as
`<Formula>` with `/Alt` (PDF). Unmatched formulas stay as styled text and are listed on the Review Formulas page,
where a person types their LaTeX from a picture (`rect` in `<name>_math.json` is where each one is printed) or leaves them
as text. LaTeX a person approved is used as typed, in the place of the tool's reading.

**The layout check** (`pdfa11y/math_layout.py`, with every reading). The character check can't see where a
character sits: a display equation's layout, a fraction, an accent, a script inside a script. So a formula that
passed it is also lined up with the printed characters (`math_page.py`: place, size, font, and the thin drawn
lines), and what the MathML says is tested against those places: one row shares a baseline and a size and runs
left to right; a raised or lowered part is smaller, above or below its base, and next to it; a fraction's top is
over its bottom; limits are over and under their sign; an accent is over its own character; the drawn lines
(fraction bars, roots, lines over and under) are as many as the reading has; rows are in order. Two printed
copies of one character can't be told apart by the text, so other copies are tried before a rule counts as
broken. A formula that breaks a rule is not put in: it stays as printed (a display equation stays a picture, and
the models are not asked to read it again, which would add their time), and it is listed first on Check
Formulas with its reading, where a person can choose **Use as Math** (`layout_ok` in the math file) or correct the
LaTeX. The text is lined up with the page once, before any formula is placed, and the rules reader uses the same
line-up (`math_layout.Review`), so the check adds a few thousandths of a second per formula and no second pass
over the page. `MATH_LAYOUT_CHECK=0` turns it off.

**Spoken text** (`tools/math_speech.js`). Speech Rule Engine's ClearSpeak guesses wrong for much of what papers
print, so the copy of the MathML sent to it is changed first, and its words are tidied after; the MathML in the
output is never changed. A raised part that is plainly a label (it holds a comma, stands in parentheses, is a
dagger, star, sharp, or infinity sign, a zero, an upright or Greek letter, or a run of letters), and a power on a
name followed by its argument (which the engine would reorder: "the q-th power of L of U"), is spoken in place as
"superscript ...", like "sub ..."; real powers stay ("x squared", "e raised to the negative x power"). Also: "the
norm of" (not "the metric of"), "fraktur" (not "German"), no "normal" or "italic" style words, "partial bar",
"z dot", "underbar" for a line under a letter, "vertical bar" (not "divides"), "bra" and "ket" for quantum states,
"maps to", "tensor", "direct sum", "perp", "sharp", names the picture reader spelled letter by letter read as one
word, and no "1 lines Line 1:" before a one-row equation.
What the match can't prove is flagged there: letter style (`mathvariant`) and the layout of accents, fractions,
and roots. The reading is saved as `<name>_math.json`; a rebuild reuses it with the reviewer's LaTeX edits
and the formulas they chose to leave as text (`edits`, `keep_text`; `--math`), so nothing is read again.
A formula left as text is still found on the page, so the formulas after it keep their places. The arXiv reading and the models' readings are also saved
under the PDF's fingerprint in `MATH_CACHE_DIR` (`math_reader.fingerprint`, `cache_get`, `cache_update`), so a new
upload of the same file asks neither again. The arXiv lookup starts at the beginning of `remediate`
(`start_math_reading`, in a background thread; the pages with math and the fingerprint are found first, in the
main thread) and runs alongside extraction, alt text, and the rest; `read_math` waits for it before placing the
formulas (`arxiv_source.wait_for`: to the end for a paper with 10 or more numbered equations or once arXiv has found
the article, else 10 seconds more at most, so a bad day at arXiv doesn't hold up a short document). Every failed try
is in the log. The web app always sends `MATH_READER=free` for documents uploaded with AI allowed (`none` otherwise); the admin's arXiv switch maps to
`MATH_ARXIV`. The web app starts each job in its own process group, so a stopped job also ends the formula models.
Until December 2026 another program, Marker, could read the formulas. It was removed, but a document it read still
rebuilds from its saved pages (`pages` in `<name>_math.json`, formula ids without a letter in front).
Test pages of the Calabi-Yau article: 234 of 247 inline formulas used.

**Numbered display equations** (`apply_display`): the `$$...$$` formulas carry their number ("(2.8)" or
`\tag{2.8}`), which finds the equation picture of the same number. The formula replaces the picture (MathML in
the HTML, the picture with the formula's spoken text as the Formula tag's Alt in the PDF) only when it shows the
same printed characters, each the same number of times, as the picture's text. Over/underlines, wide hats, and
stretched brackets (`\left(`, the brace of `cases`) are drawn as lines in the PDF, so they may be missing from the
page's text; such formulas are flagged "layout" for the person checking. Test pages: 24 of 34 used.

**Equation area** (`extract_digital._find_equations`, `_one_column_bands`): the lines that belong to a numbered
equation. Letters set as indices ("hu hw bk") are not counted as words (`_word_count`), so a row of them is math;
a wide equation's first sign at the margin and the start of an upper row join their equation; a row that reads as
words inside the equation's box (a case list: "1, if the subset is selected,") stays in it (`_inside_lines`). On a
two-column page the short last line of a paragraph, a lead-in at the column's edge, and pieces that share a row
with words are sentences, not part of the equation.

**Equation pictures** (`extract_digital.equation_image`, `EQUATION_IMAGES`): the PDF gets a vector copy of the
printed equation (the page with everything outside the equation's box removed, as SVG with the letters drawn as
shapes), sharp at any zoom. WeasyPrint draws each one as a single Form XObject (`render._svg_as_one_drawing`), so the
tag clean-up doesn't read thousands of drawing commands. The web page and the review screen use a 150 dpi picture in
16 shades of gray (32 colors if the equation has color). `light` uses that picture in the PDF too; `sharp` is the old
220 dpi color picture. Calabi-Yau (891 equations): PDF 10.1 MB -> 5.6 MB, HTML 10.5 MB -> 3.2 MB, build 139 s ->
176 s (light: 128 s).

**Letter style** (`fix_styles`): when the reader wrote a letter in one style (`\mathbb{g}`) and the page prints that
letter only in another (𝔤, a Unicode fraktur letter), the page wins and the LaTeX is rewritten. Plain page letters
(double-struck letters are often stored plain) can't say their style: those keep the "style" flag. MathML styled
letters are written as Unicode letters (`_compact`), because browsers draw `mathvariant` as plain letters.
A double-struck letter (`\mathbb{L}`) may match a plain capital the page stores from its blackboard font, but never
the math italic 𝐿 of an ordinary variable, so it doesn't take another formula's letter.

**Longer formula first**: when the reader gives a short formula (`\frac{1}{2r}`) and, within the next four on the
page, a longer one whose own place holds those characters (`G_\lambda \equiv \frac{1}{2r} + \lambda`), the place
is the longer formula's: the short one is reported as not matched instead of taking part of it.

**Italic words**: a letter of an italic word ("non*l*inear") is never a formula: two ASCII letters in the same
italic piece of text, with nothing stored between them, are one word. (A rule accepting the same characters in
another order for roots and fractions was tried and dropped: on Calabi-Yau both of its matches had wrong scripts.)

**The article's own LaTeX first** (`pdfa11y/arxiv_source.py`, admin tick box, on by default with math reading):
when the article is on arXiv, its LaTeX source is the first reading, and the others fill the gaps
(`pipeline.place_readings`; arXiv ids start with "a"). The arXiv number printed in the PDF is used, else a title
search on arXiv's API whose title, an author's surname, and most of the abstract's words must agree with the PDF.
The source is read in memory (only `.tex` files, `\input` put in), author macros are expanded (`\bm` becomes
`\boldsymbol`, `\mathds` becomes `\mathbb`), displays are numbered as LaTeX numbers them (per section with
`\numberwithin`, A.1 after `\appendix`, `\tag` wins, one entry per numbered `align` line), and formulas in
headings are included. Pages come from one alignment of the LaTeX prose words with the PDF's words
(`difflib`, a few seconds), so a repeated phrase can't move everything after it. The journal may have changed
formulas after the arXiv version: those simply don't match the page, and the next reading is used there. A second
reading never matches across a formula already placed. Only the arXiv number or the title is sent to arXiv; each
lookup is in `<name>_ai_log.json`. The arXiv reading is saved in `math_cache`. Calabi-Yau (132 pages):
arXiv alone places 4,504 inline formulas and 578 of 902 numbered equations (the arXiv step takes about 6 s,
alongside the rest).

## LMS checker rules (added after a Panorama run)

The renderer now prevents what YuJa Panorama flagged on the syllabus and SAP outputs:
- every table gets a `<caption>`: its own caption, else the sentence that introduces it
  ("Overview of all affected invoices/postings:" → "Overview of all affected invoices/postings"), else the section heading it sits under;
- alt text is at most 120 characters. Longer alt (from the sidecar or the AI draft) is shortened automatically and the
  full text moves into an expandable "Image description" under the image, linked with `aria-describedby`;
- link pieces split across lines are merged into one link;
- links to the same address with only a few words between them (a reference split by a formula such as UO₂²⁺,
  a title broken across lines) become one link, and the checker flags any consecutive same-URL links;
- DOI links read "Online version (DOI 10.xxxx/…)"; other links whose text is a raw URL are renamed from their label, e.g. "Virtual Office Link: https://…zoom.us/…" → "Virtual Office on Zoom";
- words split by letter-spacing are rejoined when the joined form is a dictionary word ("h omepage" → "homepage"),
  and a reference whose last line drifted into a new paragraph is joined back onto its list item;
- documents with six or more sections get a Contents list. (The tool doesn't split documents into parts or flag
  their length: a reading's length can't change without changing the author's text.)

## PDF/UA rules (added after a PAC run)

PAC (axes4, Matterhorn Protocol) on the journal article reported what WeasyPrint leaves out; `render._fix_tags` now adds it
after the PDF is written (no text or page content changes):
- table headers: every header gets an ID in the ID tree and a Scope (Column in THead, Row in the body), and every cell,
  row labels included, lists all headers above it in all of its columns and to its left. WeasyPrint linked only data cells,
  only to a spanning header's first column, and wrote IDs with no ID tree ("Table header cell has no associated subcells");
- bare Spans straight inside Caption, Div, NonStruct, or Part (caption lines, "Image description", equation numbers) are
  put in a P ("Possibly inappropriate use of a Span");
- Figures and Formulas on their own line get Placement Block ("Possibly inappropriate use of a Figure/Formula");
  pictures inside a paragraph stay inline.
- the Span wrapping skips groups inside a line of text: inline math (`<em>`, `<sub>`) becomes NonStruct inside a P, and
  wrapping it made a P inside a P (1,949 PAC warnings on a math article);
- a printed contents page read as a grid with a cell per leader dot (20+ columns, off the page) becomes the contents
  list a dot-leader paragraph becomes (`extract_digital._toc_tables`);
- email addresses printed as plain text become `mailto:` links with the same text (allowed change "email_links";
  PAC: "Link in text does not have a Link element").
The five samples pass PDF/UA-1 in veraPDF (`org.verapdf.apps:greenfield-apps` from Maven Central,
`java -cp greenfield-apps-<v>.jar org.verapdf.apps.GreenfieldCliWrapper -f ua1 out.pdf`).

## Languages (`pdfa11y/language.py`)

- **Document language.** The main language of the text (by characters) sets `<html lang>` and the PDF's /Lang
  (WCAG 3.1.1). Detector: Lingua (`lingua-language-detector`, Apache 2.0, offline), limited to 20 common languages
  (`language.CODES`) so odd text isn't named a rare language. Without Lingua, `audit.guess_language` (stop words
  for English, French, German, and Spanish) is used.
- **Passages in another language** (paragraphs, headings, list items, table cells, captions of 40 or more letters
  that the detector is sure of) get their own `lang` (WCAG 3.1.2). Runs of Chinese, Japanese, or Korean characters
  inside other text get `<span lang="zh|ja|ko">` by their script. Pinyin's tone marks look Vietnamese to the
  detector, so "vi" is ignored in a document with Chinese characters. Only markup is added; the note in "Changes
  Made" counts the passages.
- **Scans: OCR in the right language.** The first OCR pass is English. Chunks of about six lines are checked for
  their language; book pages or columns with passages in another language are read again with that language's
  Tesseract pack as well (main language first, e.g. `eng+fra`), when the pack is installed
  (`tesseract --list-langs`; on the Mac, Homebrew `tesseract-lang` has them all). English-only OCR reads
  "français" as "frangais" and "croit" as "croft". Scanned tables read across two columns use the same packs.
- **English-only fixes stay in English text.** The OCR look-alike corrections (scans) and the rejoining of words
  split by letter-spacing (typed PDFs) use an English dictionary, so they run only on passages in English
  (Spanish "cita del" had become "citadel", French "tous les" "tousles").
- **Checks.** Chinese, Japanese, and Korean characters are one token each in `verify.tokens`: there are no spaces
  between words, and the HTML and the PDF break lines in different places. A lone "o" printed as Word's
  second-level bullet counts as a bullet when the copy has the list item.
- **Fonts.** WeasyPrint needs fonts for each script in the PDF. Install the Noto fonts on the Mac (Chinese,
  Japanese, Korean, Arabic, Hebrew, Devanagari, Cyrillic, and Greek) so every language prints.

## Scanned-page handling (added with the Shirky and Swift samples)

- Pages scanned sideways are turned upright (the rotation whose OCR reads as real words wins), and tilted photocopies are straightened before OCR.
- Two-page spreads are split at the widest gap between OCR'd words, so a short page (the end of a chapter) isn't clipped.
- Running heads are recognized even when the OCR misreads them ("A Mopbesrt PROPOSAL"), while a chapter title that sits lower on its opening page is kept and becomes the H1.
- Heading candidates must look like headings (no lowercase start, not a full-width line of running text, mostly real words), so body lines aren't promoted.
- Figures in scans are kept as cropped images (scanner edges and show-through trimmed), with their "Figure N" caption attached. Alt text comes from the sidecar (see `samples/shirky.alt.json`).
- **Optional picture finder (`pdfa11y/layout_model.py`, off unless installed).** IBM's Docling layout model
  ("Heron", Apache 2.0, about 170 MB) looks at each whole scanned page, before it is split into book pages or columns,
  and marks where the pictures are: maps, photos, drawings, and charts. Each one is kept as a cropped image where it
  starts, and a photo that crosses the column split stays whole. OCR lines inside a picture (its labels, or marks read
  as letters) are left out of the text and logged as "OCR of a picture's labels"; lines of real text (four or more
  good words) stay text, and so do the clearly printed words on a full-page cover. A box that is mostly clear print,
  or one line of big type, is not taken as a picture. The model never reads or changes words. To install it: put
  torch and transformers in the tool's Python (`pip install -r requirements-layout.txt`) and run
  `python tools/get_layout_model.py` (saves the model in `models/docling-layout-heron`, kept out of git). Turn it off
  with `LAYOUT_MODEL=off`, or point `LAYOUT_MODEL_DIR` elsewhere. Tests: `tests/test_layout_pictures.py`.
  Cloud trial (4 CPUs, about 2 seconds a page): NASA booklet 23 pictures (none before), Cajunization 9 (2 before),
  Feynman 4, and NZD charivari 2, with the same check results as before.
- **Optional scanned-table reader (same file, off unless installed).** When the layout model marks a table, IBM's
  Docling "TableFormer" model (accurate version; weights CDLA-Permissive 2.0, a permissive license that allows any use; code MIT; about 205 MB) sorts the OCR's own words inside it into rows,
  columns, and header cells; no word is changed or dropped, and if the model leaves one out the lines stay as they
  were. A table printed across both columns of a two-column page is read again as one piece (with its title), and its
  words are taken out of both columns. Short lines just above it that start with "TABLE I" or "Table 2" become its
  caption. A second header row of unit labels ("N  %  N  %") joins the header. In a column of numbers, plain
  look-alike characters ("]" or "l" for 1, specks before a number, "_-_" for a dash) are corrected and logged like any
  OCR correction; every corrected or doubtful number (low OCR confidence, or not a clean number) is listed in the
  result's `table_suspects` for a person to check against the page, on the job page and the review page, where the
  printed number can be typed in (review key `table_fixes`, sent to the engine as `__table_cells__`). Install:
  `pip install -r requirements-layout.txt` and `python tools/get_layout_model.py tables` (saves
  `models/tableformer-accurate`). Turn it off with `TABLE_MODEL=off`. It runs on the processor (Docling found
  Apple's graphics chip slower for it), about 2 to 20 seconds a table. Tests: `tests/test_scan_tables.py`.
- Footnotes at the foot of a page (including two-column footnotes) are lifted out of the text and collected in a Notes section at the end.
- Paragraphs cut by a page turn are rejoined, and stray specks and footnote markers that OCR reads as punctuation (`*`, `®`, `°`, `souls.in`) are cleaned up.
- Handwriting that OCR cannot read can be typed in through the fixes file's `__transcriptions__` list; footnote
  markers can be restored as `[^n]` (rendered as superscripts).
- **Proofreading pass:** every scanned result lists `ocr_suspects` (non-dictionary words with context) in its result JSON. A reviewer puts corrections in a fixes file, `{"misread": "correct"}` (see `samples/modest.fixes.json`), and reruns with `--fixes`.
- Missing drop caps are restored ("magine" → "Imagine", "y uncle" → "My uncle"), and Latin terms such as "ad hoc" are protected from look-alike corrections.

## Content fidelity rule (do not change the text)

A remediated copy (HTML page or PDF) must carry the original's text unchanged. Text may
be added or replaced **only** where an accessibility requirement needs it, and every such change is marked in the
HTML so it can be checked:

| Allowed change | Why | How it is marked |
|---|---|---|
| Alt text, expandable image descriptions | WCAG 1.1.1 | `alt` attribute; `<details data-a11y="added">` |
| Table caption derived from the sentence that introduces the table | LMS checkers (Panorama, Ally) | `<caption data-a11y="added">` |
| Descriptive link name for a raw web address | WCAG 2.4.4 | `data-a11y-original="…the original text…"` |
| Contents list, “Notes” heading | WCAG 2.4.5 | `data-a11y="added"` |
| “Margin note:”, “Handwritten note:”, “(highlighted)” labels | WCAG 1.3.1 / 1.4.1 | `data-a11y="added"` |
| Contents entry page numbers replaced by links | page numbers don't exist in a reflowed page | `data-a11y-original` |
| Equation shown as MathML (HTML) or image + spoken text (PDF) | WCAG 1.1.1 / 1.3.1 | `data-a11y-original` |
| Inline formula shown as MathML (HTML) or a Formula tag with spoken text (PDF), math reading only | WCAG 1.3.1 / 1.1.1 | `span.imath[data-a11y-original]`; its MathML must show exactly the printed characters |

Not content, so not carried over: running headers/footers and page numbers (PDF/UA artifacts), dot leaders, list
bullets and numbers that become list markup, line-break hyphens, and table header rows repeated after page breaks.

Never done: rewording, case changes (an ALL-CAPS heading stays ALL CAPS), spelling corrections of a born-digital
document, inserted punctuation, deleted footnote markers, or added text such as a “remediated on” footer.

**Scans.** For a scan the “original” is the OCR text of the page images. Corrections that restore what is printed
(look-alike characters, a missed drop cap, a reviewer's fixes file, a handwriting transcription) are allowed but
every one is logged with its before and after so a person can spot-check it. Removed scanner noise is logged too.

### The check (`verify.content_check`)

After every run the pipeline compares, word for word and mark for mark (case included):

1. the original (PDF text, or raw OCR for scans) against the HTML single page, with marked additions taken out and
   marked replacements put back to their original wording;
2. the remediated PDF against its HTML.

Differences are sorted into the allowed categories above (plus reading-order moves and spacing such as
`β1` vs `β<sub>1</sub>`). Anything else is reported as an unexplained difference and the check fails. A lost space
between two words ("Correspondingauthors") also fails. Results go in `content_check` and
`pdf_text_check` in the result JSON; the web app shows them on the accessibility report (`_report_body.html`).

### The final check: only allowed changes (`allowed_changes.check`)

`pdfa11y/allowed_changes.py` holds the complete, itemized list of changes the tool may make, each tied to the
WCAG 2.1 AA success criterion (or LMS-checker rule) that requires it. After the content check, every marked
addition and replacement in the copy is checked against that list, with the text each kind allows: a contents
list may only name the document's own headings, a derived table caption must quote the document, a replaced
link text must have been a raw web address, labels are a fixed set ("Margin note:", "Handwritten note:",
"(highlighted)"), and text left out or corrected must carry an allowed reason (OCR corrections only for scans), and inline math must show the printed characters unless a person approved its LaTeX
(`imath-reviewed`).
Anything else fails (`allowed_changes_check` in the result JSON), so marking
text can never slip a change past the content check. In the web app such a failure keeps the files
locked. An ordinary content-check difference doesn't.

**What happens to a difference** (`pdfa11y/text_review.py`), in this order, before anyone sees the document:

1. The tool puts back what it can prove: a form box's printed words that were only its spoken name, and a word whose
   halves ended up apart. A change that isn't allowed is undone (`allowed_changes.undo`), and text left out or corrected
   for a reason that isn't on the list isn't explained to the comparison, so it comes up as a difference.
2. Each place that is left becomes one item of `content_check.review_items`, with a picture of the original lines and the
   copy's passage, mended with the original's own words where their place is known. `how` is `edit` (a passage), `add`
   (a paragraph the copy lacks), or `look` (formula pieces of a page, or a lone number: nothing to retype).
3. A person approves each item in the review (review key `text_review`, sent as the fixes file's `__text_review__`), and
   approved text is written into the page and the PDF on the rebuild (`content_check.edited`). The report says how many are
   left and links to them. Formulas that Review Formulas already lists aren't asked about twice.

The comparison itself first settles what isn't a real difference (`verify._same_after_all`): words the copy holds as often
as the original, page numbers it kept, letter-spaced words, a formula's characters in another order, and single letters
set apart (map and compass letters), which are counted under "letters set apart".

### Attribution (`allowed_changes.attribution_check`)

Title, author and copyright notices are never stripped or altered. The source PDF's author, subject and keywords
go into the HTML (`<meta>`) and the PDF's metadata unchanged; a meaningful source title stays the copy's title or
appears in its text; and a copyright, licence or permission notice that repeats in the page margin
(`verify.attribution_notices`) is content, not a running footer: one copy stays in the text (added back word for
word at the end if extraction left it out). Before the checks run, `allowed_changes.restore_attribution` puts back,
word for word, a notice, title, or author the page lost. Any failure left shows as “Failed” on the report (`attribution_check`). A lost
copyright notice also locks the files, as does a change outside the allowed list. A lost title or author in the
file’s properties doesn’t lock them (the owner’s decision, December 22, 2026).

### Optional fair use cover page

`--notice` (web app: a checkbox at upload, or the document page) adds "About this accessible copy" as the first
page of the PDF and a boxed note at the top of the HTML, with the approved wording in
`allowed_changes.fair_use_notice`. The check accepts exactly that wording, and only when it was asked for.

### Other safeguards

- AI is used only for alt text and equation drafts. AI-drafted LaTeX is not shown as MathML until a person
  approves it; until then readers get the original typeset equation.
- The tool's automatic OCR word corrections (look-alike characters) are listed on the review screen. A
  reviewer can undo one ("keep as OCR read"), which goes to the engine as the fixes file's `__keep_as_read__` list.

## Alt-text sidecar format

```json
{ "<image id or icon key>": {"alt": "Go", "decorative": false, "source": "reviewer", "needs_review": false},
  "<figure id>": {"alt": "Process diagram of the eight FI-AR steps", "description": "Longer text shown under the image ..."},
  "eq:1": {"latex": "a = \\frac{1}{n(n-1)} \\sum_{i,j \\in C_n} d(i,j)", "alt": "a equals 1 over n times n minus 1, ..."} }
```

Equations use keys `eq:<number>`: `latex` becomes MathML in the HTML, and `alt` is the spoken form used in the PDF.

Image ids appear in `*_result.json` under `alts` and `contexts`. The included `samples/*.alt.json` files
are the drafts used for the three test files.

## Formula pieces stored apart (math papers)

Math typesetting stores pieces of one printed line as separate PDF lines at different heights: a radical
sign or a big ∫/∑, the "n − 2" over "n" of an exponent, a fraction's numerator, a subscript under it. Read
top to bottom, those pieces jump to the line above or below. The engine keeps them where the PDF stores them:

- a tiny piece (or a radical/big operator) stored between two parts of one text line goes inside that
  line, in the PDF's order (`_merge_baseline_fragments`); pieces stored just before a line open it;
- the overlapping pieces of one row of an unnumbered display formula are joined in the PDF's order;
- a small numerator is moved into its sentence only in a sentence (`_attach_numerators`), never in a
  display formula;
- a numbered equation's pieces of one row go to the same equation, and its text (used for the spoken
  fallback and the content check) follows the PDF's order (`_stream_text`);
- a raised piece glued to a sentence (the ∫ of "the integral ∫_D ...") stays in the sentence;
- stacked scripts (the prime of w′ and the 2 printed under it, the ² and TN of C²_TN) often end one PDF line
  and start the next: the two lines stay one line of text, and the line stored next that carries on to the
  right stays on that row;
- a wide display equation may start close to the margin: a line of math only (no words except operator
  names such as log, Tr, dvol), set in a little, on the row of an equation number or of another display
  line, belongs to the equation, so multi-line equations come out whole;
- a paragraph that goes on after a display equation is not joined to its start across the equation: each
  part is read where it is printed, with the equation between them.

With these, the Calabi-Yau sample matches the original word for word (it was 36 unexplained differences).

## Known limits

- Output is reflowed (content and order preserved), not a pixel facsimile of the original page.
- Automated checks cover machine-testable criteria only. Alt-text accuracy, OCR correctness, and
  meaningful sequence still need human sign-off.
- Run veraPDF and PAC on output PDFs as a second opinion (they couldn't be downloaded in the build environment).
- Display equations become MathML; inline math stays text with sub/superscripts. The symbol-font table covers Elsevier's fonts so far.

## Speed on long documents

The text checks use `cydifflib` (the same algorithm as Python's `difflib`, compiled; identical results, about 6x
faster), falling back to `difflib` if it isn't installed. Long PDFs (15+ pages per worker) have their pages read by
up to `PDF_PAGE_WORKERS` processes (default 4) for the table scan in the audit and the reading-order check; the
results are joined in page order, so they are the same as one pass. The tags of renumbered pages are updated in
one walk of the tag tree. On the 132-page Calabi-Yau article these cut the build after math reading from about
278 s to about 140 s (cloud workspace), with byte-identical HTML and identical PDF content and tags.

