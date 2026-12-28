# User guide

## Signing in

On a shared server you sign in first, with your university account or with the name and temporary password
the tool's administrator gave you (you then choose your own password). Your documents are private: only you
can open them, their review, and their downloads. On a shared server the documents page is called
**My documents**. **Your account** has your upload preferences (start each upload with the AI switch on, or the
fair use cover page ticked) and **Sign out**. Uploads from everyone wait in one line and take turns, so the
document's page may say it is waiting behind others; it updates by itself.

On your own computer there is no sign-in.

## 1. Upload

Go to **Upload**, drag the PDF into the large dashed box (or click **Choose a file**), and optionally pick one of your **folders** from the menu, or choose **New folder…** and type a name (a department, project, or anything else), so you can find it later. The **All documents** page shows everything until you pick a folder from its menu; to move a document, pick another folder (or **New folder…**) under **Folder** on its page and choose **Save Folder**. Moving it doesn't change its review.

**AI-drafted alt text**: turn on the switch to have AI write a first draft of each image's alt text. The switch
also lets the tool read formulas. Drafts need an AI service set up on the **AI settings** page (choose an online AI service and enter its API address, model, and key, or
enter the address of a model on your own server, then press **Save and Test**). When several people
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
2. **Approve All**, at the bottom of the page and always in view, approves everything on the step at once.
   When the tool has no answer for an item (an image with no alt text, a form box with no name, or a formula it couldn't
   read), you fill it in first. Until then, that item's **Approve** and the step's **Approve All** stay gray.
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

**Review Form Boxes** lists every box with a picture of the printed form around it and the name a screen reader speaks.
Boxes the tool found no name for come first. Type a name for those, change any other name if needed, and approve them.

### Formulas (when math reading is on)

If your administrator has turned on math reading (from the article's own LaTeX on arXiv, the free formula
reader on the server, or both) and you turn on the document's AI switch, formulas inside
sentences become real math, so screen readers say "X sub t" instead of "X t". **Review Formulas** lists the
formulas that need you, each once, with its picture, how it was read, and its LaTeX. Formulas that match the page need no
approval; **See every formula** lists those too, in case you want to change one. Those the tool couldn't read come first,
with an empty LaTeX box. Type the LaTeX, or choose **Use This Reading** to start from the tool's guess. **Leave as Text** gives readers the
printed characters instead, which a screen reader may not read correctly. When more than one is unread, one button at
the top leaves all of them as text. The LaTeX you approve is used as you typed it.

## 4. Download

- **Accessible Web Page (HTML)**: one file. Upload it to your LMS as a file, or paste it into a page.
- **Accessible PDF (PDF/UA)**: the same content as a tagged, single-column PDF.
- **Accessibility Report**: one HTML file for your records. It has the check results, compares the text word for word
  with the original, and ends with every change made, such as each alt text and corrected word.

The two accessible files are locked until every step on the document's page is done, including opening the
accessibility report.

Share the accessible PDF just as you downloaded it. Print or Save as PDF makes a new file without the tags, form
boxes, picture descriptions, and formula readings. If such a printed copy is uploaded, the tool says so and
asks for the downloaded PDF (or the original) instead of reading it again; a printed copy of one of your own
documents takes you back to that document.

## Good to know

- The output is reflowed into one column. Content and order are kept; the original page design isn't.
- Documents and their files are deleted automatically after 30 days (or whatever your server is set to).
- Share accessible documents only with the people they were made for, and keep the original copyright notice.
