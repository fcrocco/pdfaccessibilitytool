# User guide

## Signing in

On a shared server you sign in first, with your university account or with the name and temporary password
the tool's administrator gave you (you then choose your own password). Your documents are private: only you
can open them, their review, change log, and downloads. On a shared server the documents page is called
**My documents**. **Your account** has your upload preferences (start each upload with the AI switch on, or the
fair use cover page ticked) and **Sign out**. Uploads from everyone wait in one line and take turns, so the
document's page may say it is waiting behind others; it updates by itself.

On your own computer there is no sign-in.

## 1. Upload

Go to **Upload**, drag the PDF into the large dashed box (or click **Choose a file**), and optionally pick one of your **folders** from the menu, or choose **New folder…** and type a name (a department, project, or anything else), so you can find it later. The **All documents** page shows everything until you pick a folder from its menu; you can change a document's folder on its page.

**AI-drafted alt text**: turn on the switch to have AI write a first draft of each image's alt text. The switch
is greyed out until an AI service is set up on the **AI settings** page (choose an online AI service and enter its API address, model, and key, or
enter the address of a model on your own server, then press **Save and test the connection**). When several people
share the tool, only its administrators see the **AI settings** page; everyone else asks an administrator to set one up. Leave it off for library-licensed readings (journal articles, e-book chapters) unless the
license allows AI tools. With it off, nothing leaves the server and you write the alt text yourself.

A born-digital document takes about a minute. A scanned reading takes a few minutes. The document's page updates
by itself when it's done; you can leave and come back.

## 2. Review the accessibility report

**Document Integrity Check** shows whether the accessible document keeps the original's text, images, title, author,
and copyright notices (only allowed accessibility changes, such as alt text and table captions, may differ).
**Accessibility Problems Found and Fixed** lists the problems in the original, and **Accessibility Test Results** shows
whether the accessible document passed each test. Each result is Passed, Failed, or
Not applicable. A failed test says why in a few words, such as the review step that settles it, so tests that depend on
a review say Failed until that step is done. If the problem is in the tool, **Report This Problem** opens an
email to the administrator, who can open that document until the problem is fixed. Opening the report completes the step.

## 3. Review

Each kind of review is its own step on the document's page, and only the steps your document needs are listed.
Every step works the same way:

1. Look over the items, and change what needs changing. **Approve** settles one item (**Undo** takes it back).
2. **Approve All**, at the bottom of the page and always in view, approves everything on the step at once. It leaves
   images with no alt text and form boxes that need a better name, and says how many are left.
3. **Save Review**, beside it, stays gray until everything on the step is approved. It finishes the step.

Every other button saves what you typed too, so you can stop partway through and come back. After the last step is
saved, the document is rebuilt once with all your changes (about a minute).

- **Review Text** appears only when the tool isn't sure that a place matches the original. Each place has a picture of
  the original and a box with the accessible version, already mended where the original shows how.
- **Review Alt Text.** For each image, check the alt text against the image and the text around it. Alt text should say
  what the image *means here*, in 120 characters or fewer ("Bar chart: enrollment doubled from 2020 to 2024",
  not "chart"). Put the detail of a chart or diagram in **Longer description**. Tick **Decorative** for images
  that add nothing (a repeated logo, an ornament). Equations show a spoken form (what a screen reader says) and the
  LaTeX (which becomes MathML).
- **Review Scanned Text** appears only when the document has scanned pages. Their words were read from page images by
  text recognition (OCR), which can misread them. The list shows words that aren't in the dictionary, each with a
  picture of the printed word beside it. If it's a misread, type what is printed. Use **Other corrections** for misreads
  that happen to be real words. Only restore what's printed: don't fix the author's spelling or reword anything.
  **Approve All** covers the words, the table numbers, and the tool's own corrections.

### Form boxes (when the PDF is a fillable form)

**Review Form Boxes** lists first the boxes whose spoken name the tool isn't sure of. Type a better name, or choose
**Approve** if the name is right.

### Formulas (when math reading is on)

If your administrator has turned on math reading (from the article's own LaTeX on arXiv, the Marker model on the
server, or both) and you turn on the document's AI switch, formulas inside
sentences become real math, so screen readers
say "X sub t" instead of "X t". The document page then shows **Review Formulas**. A formula is
used only when it matches the printed characters exactly, and the rest stay as they were. The page lists first the
formulas that didn't match and stay as printed (if you know LaTeX, **Edit** lets you correct one). Next come the
formulas whose letter style (script, double-struck, bold, or fraktur) or accents and fractions can't be compared
with the page. Choose **Approve** on each (no typing needed), or **Approve All**. **Leave as Text** on one of these
gives readers the printed characters, just as before. Formulas that match the page need no approval. If you know LaTeX, **Edit** opens the formula's LaTeX
so you can correct it. Your choices reach the document when you choose **Save Review**.

## 4. Download

- **Accessible HTML page**: one file. Upload it to your LMS as a file, or paste it into a page.
- **Tagged PDF**: same content as the HTML, as a single-column PDF/UA file.

Under **Reports** (for your records), each as one HTML file that opens in any browser:

- **Accessibility report**: a snapshot of the latest version, comparing its text word for word with the
  original PDF. Keep it as evidence that the text is unchanged.
- **Change log**: the dated history of everything that happened to the document (upload, each run of the
  tool with its accessibility changes and the rule behind each, AI drafts, every edit and approval in the review, and who made it). The server deletes its copy with
  the document's files, so download it if you want to keep it.
- **AI use log**: every request the document sent to an AI model, with the exact text sent with each image.

The two accessible files are locked until every step on the document's page is done, including opening the
accessibility report. Until then, the preview says "Draft: Not Yet Reviewed." The reports are always open.

Share the tagged PDF just as you downloaded it. Print or Save as PDF makes a new file without the tags, form
boxes, picture descriptions, and formula readings. If such a printed copy is uploaded, the tool says so and
asks for the downloaded PDF (or the original) instead of reading it again; a printed copy of one of your own
documents takes you back to that document.

## Good to know

- The output is reflowed into one column. Content and order are kept; the original page design isn't.
- Documents and their files are deleted automatically after 30 days (or whatever your server is set to).
- Share accessible documents only with the people they were made for, and keep the original copyright notice.
