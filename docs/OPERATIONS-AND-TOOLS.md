# PDF tool: operations and open-source options

Last updated: Dec 16, 2026 (research only; nothing here is installed yet).

## Summary

The tool runs 17 steps, from upload to cleanup. Most of the time goes to math reading, AI picture descriptions, OCR on scans, and building and checking long documents. Four free, open-source tools look most promising. **Docling** (IBM) could fix the layouts we still get wrong, like the textbook, Nature figures, and scanned tables. **Lingua** plus the **French OCR pack** are needed for the French samples. **MathCAT** could give clearer math speech. **docTR** could do better OCR on worn scans. None of them would clearly speed up the main path. The speed gains still come from the work already under way.

## What the Tool Does, Step by Step

This is every operation a document goes through, in order, with the program that does it today.

1. **Upload and wait in line.** The web app (FastAPI) saves the PDF and puts it in a fair queue, so one person’s batch can’t block everyone else. Rebuilds after a review go first.
2. **Look at the original.** It checks the existing tags, title, language, fonts that hide symbols, scanned versus typed pages, and two-page spreads (PyMuPDF and pikepdf).
3. **Read the typed text.** It reads every letter with its font, size, and position (PyMuPDF). Then it repairs symbol fonts and private-use characters, removes download stamps, running heads, and page numbers, and turns sideways pages upright.
4. **Work out reading order.** It splits each page into columns and blocks, then joins lines into paragraphs. It also joins sentences and footnotes that run across page breaks.
5. **Find the structure.** It finds headings, lists, footnotes, figure captions, the contents list, references, and letter-spaced titles.
6. **Find the tables.** It reads tables with ruled lines (pdfplumber) and tables lined up by spacing. It also finds header rows, merges tables split across pages, and gives wide tables landscape pages.
7. **Find pictures and icons.** It cuts out pictures and decides which are decoration.
8. **Find form boxes.** It finds fillable and printed answer boxes, names each one from its printed label, and places it beside that label.
9. **Scanned pages only:** it makes page images, turns them upright, splits two-page spreads and columns, straightens them, reads the words with Tesseract OCR, fixes common OCR mistakes, and finds figures.
10. **Read math (optional).** It gets the article’s own LaTeX from arXiv when it can, rebuilds the rest from the page’s own letters, reads the remaining equations with a free model on the Mac (IBM’s Granite-Docling), and keeps a formula only when it matches the printed characters exactly. Then it builds MathML and spoken text (MathJax and Speech Rule Engine).
11. **Describe pictures (optional).** The AI (gemma4:26b through Ollama) drafts alt text from the picture and the nearby text, shortened to 120 characters. Repeat pictures and same-PDF re-uploads reuse earlier drafts (new, not merged yet).
12. **Build the web page.** It writes the HTML with headings, landmarks, MathML, tables with headers, and form controls.
13. **Build the PDF.** WeasyPrint turns the page into a tagged PDF. Then the tool’s own fixes (pikepdf) add table header links, block placement, link text, and form names.
14. **Check everything.** The checks are: word-for-word content against the original, PDF text against HTML, images, allowed changes, attribution, PDF structure (empty tags, reading order, nested links), axe on the web page, and the LMS checker rules.
15. **Write the accessibility report.** It ends with every change made.
16. **Review and rebuild.** People can review alt text, formulas, and OCR fixes, and the document is rebuilt with their choices.
17. **Clean up.** Files, caches, and logs are deleted after 30 days, or when the last copy of the document is deleted.

**Where the time goes today:** reading equations with Granite-Docling (about 0.6 seconds per equation, the first time only), AI picture descriptions (about 1.6 seconds per picture, so S4HANA’s 159 pictures take about 4 minutes), OCR on scans, and building the PDF and running the checks on long documents.

## Open-Source Tools Worth Considering

I checked current versions and licenses on December 16, 2026. All of these are free to use. Models from Chinese companies are left out under the Louisiana order, which also rules out several new AI OCR models built on Qwen.

| Step | Tool | What it could add | License | My verdict |
| --- | --- | --- | --- | --- |
| 4 to 7: layout, tables, pictures | [Docling](https://pypi.org/project/docling/) (IBM, v2.159) | Its layout and table models (TableFormer) read reading order, tables, formulas, and picture types. It would be a second opinion on the pages we still get wrong: History textbook slices, Nature figure strips, scanned tables. | MIT | **Test first.** Use it only where our own reading fails, not as a replacement. |
| 4 to 10: whole page | [Granite-Docling 258M](https://ibm.com/new/announcements/granite-docling-end-to-end-document-conversion) (IBM) | A small model that turns a page image into structure, including equations and tables. An MLX build for Apple chips exists. | Apache 2.0 | **Test** on scanned pages and as a free math reader (now the tool’s math reader). |
| 6: scanned tables | [Table Transformer](https://github.com/microsoft/table-transformer) (Microsoft) | Finds rows and columns in table pictures. | MIT | Only if Docling’s table model falls short, since they do the same job. |
| 9: OCR | [docTR](https://mindee.github.io/doctr) (Mindee, v1.2) | A deep-learning OCR that may do better than Tesseract on worn scans (NASA, Feynman). | Apache 2.0 | **Test** side by side with Tesseract on our scans. |
| 9: OCR | Tesseract French and best-accuracy language packs | The French samples need the French pack. The best-accuracy packs are slower but more accurate. | Apache 2.0 | **Needed** for the French samples. Installing it needs your OK. |
| 9: scan cleanup | [OCRmyPDF](https://ocrmypdf.readthedocs.io/en/latest/advanced.html) with unpaper (v17.15) | Cleans specks and borders and straightens pages. | MPL 2.0 | Low priority. We already straighten pages ourselves. |
| 2, 12, 13: language | [Lingua](https://github.com/pemistahl/lingua-py) (v2.2) | Tells the language of each paragraph, even short ones, so French passages get the right language tag and screen readers switch voices. | Apache 2.0 | **Use.** It’s small and fixes the hard-coded English we found. |
| 5: footnotes and references | [GROBID](https://github.com/kermitt2/grobid) | Reads scholarly article parts: title, authors, footnotes, and references. | Apache 2.0 | Later, maybe. It needs Java on the Mac, and our footnote handling now passes. |
| 10: math speech | [MathCAT](https://daisy.github.io/MathCAT) (DAISY, v0.7.8) | The math speech used by NVDA, with clearer wording than our current engine. It would replace our fix list (“ohms”, “normal triangle”). | MIT | **Test** against Speech Rule Engine on Calabi-Yau. |
| 11: alt text speed | [mlx-vlm](https://pypi.org/project/mlx-vlm/) (v0.8.5) | Runs vision models straight on Apple’s MLX. | MIT | **Skip.** Our test showed Ollama already uses MLX, and the MLX build was not faster. |
| 6: ruled tables | [Camelot](https://pypi.org/project/camelot-py/) (v2.2) | Another reader for ruled tables. | MIT | **Skip.** pdfplumber already does this well. |
| 14: PDF/UA check | veraPDF | The official PDF/UA rule check on every document, not just in my tests. | MPL 2.0 / GPL | Worth adding if you approve installing Java on the Mac. |

**What would make it faster:** the big time costs are already being worked on (skipping math pages, reusing alt text, page workers). None of these tools would speed up the main path by itself. docTR and Granite-Docling can run on the Mac’s graphics chip, so they might be faster than Tesseract and Marker on scans and math pages. That has to be measured on the Mac.

**What would make it more successful:** Docling for the layouts we still miss, Lingua plus the French OCR pack for other languages, and MathCAT for better math speech.

## Suggested Next Steps

1. Finish the current round first: merge the forms, scan columns, NBER brackets, and speed-up work once the Mac test passes.
2. Test Docling’s layout and table models on the samples that still fail: the History textbook, Nature, NASA, and the slides. Report before building anything.
3. When we start the French samples, add Lingua for language tags and install the Tesseract French pack (needs your OK).
4. Compare MathCAT with our current math speech on Calabi-Yau.
5. Compare docTR with Tesseract on the NASA and Feynman scans, for accuracy and speed.
6. Optional: install Java on the Mac so veraPDF and GROBID can run there (needs your OK).
