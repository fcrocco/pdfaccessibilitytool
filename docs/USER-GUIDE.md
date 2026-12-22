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

Go to **Upload**, drag the PDF into the large dashed box (or click **Choose a file**), and optionally pick one of your **folders** from the menu, or choose **New folder…** and type a name (a course, department, project, or anything else), so you can find it later. The **All documents** page shows everything until you pick a folder from its menu; you can change a document's folder on its page.

**AI-drafted alt text**: turn on the switch to have AI write a first draft of each image's alt text. The switch
is greyed out until an AI service is set up on the **AI settings** page (choose an online AI service and enter its API address, model, and key, or
enter the address of a model on your own server, then press **Save and test the connection**). When several people
share the tool, only its administrators see the **AI settings** page; everyone else asks an administrator to set one up. Leave it off for library-licensed readings (journal articles, e-book chapters) unless the
license allows AI tools. With it off, nothing leaves the server and you write the alt text yourself.

A born-digital document takes about a minute. A scanned reading takes a few minutes. The document's page updates
by itself when it's done; you can leave and come back.

## 2. Review

Open the review step from the document's page. It is called **Review Alt Text**, **Review Scanned Text**, or both.

- **Images.** For each image, check the alt text against the image and the text around it. Alt text should say
  what the image *means here*, in 120 characters or fewer ("Bar chart: enrollment doubled from 2020 to 2024",
  not "chart"). Put the detail of a chart or diagram in **Longer description**. Tick **Decorative** for images
  that add nothing (a repeated logo, an ornament). Then tick **Approved**.
- **Equations** show a spoken form (what a screen reader says) and the LaTeX (which becomes MathML).
- **Scans: proofread the scanned text.** A scan's words were read from page images by text recognition (OCR), which can misread them, so a person confirms the text. The list shows words that aren't in the dictionary. Compare each with the page.
  If it's a misread, type what is printed. Use **Other corrections** for misreads that happen to be real words.
  Only restore what's printed: don't fix the author's spelling or reword anything. Then tick
  the box that says you have proofread the scanned text.

**Save review.** If you changed any text, the document is rebuilt with your changes (about a minute). You can
save partway through and come back.

### Formulas (when math reading is on)

If your administrator has turned on math reading (from the article's own LaTeX on arXiv, the Marker model on the
server, or both) and you turn on the document's AI switch, formulas inside
sentences become real math, so screen readers
say "X sub t" instead of "X t". The document page then shows **Check Formulas (Optional)**. Checking is optional: a formula is
used only when it matches the printed characters exactly, and the rest stay as they were. The page lists first the
formulas that didn't match and stay as printed (if you know LaTeX, **Edit** lets you correct one). Next come the
formulas whose letter style (script, double-struck, bold, or fraktur) or accents and fractions can't be compared
with the page. For each of those, choose **Approve** or **Leave as Text** (no typing needed). Leaving one as
text gives readers the printed characters, just as before. If you know LaTeX, **Edit** opens the formula's LaTeX
so you can correct it. Your choices are saved as you go; choose **Rebuild the Document** when you are done to put
them in the files.

## 3. Check report

Shows whether the remediated text is identical to the original (it must be, apart from allowed accessibility
changes such as alt text, table captions, and descriptive link names), the automated WCAG results, and what
still needs a person. Use **Preview** to skim the HTML and check that headings and reading order make sense.

## 4. Download

- **Accessible HTML page**: one file. Upload to Moodle as a File, or paste into a Page.
- **Tagged PDF**: same content as the HTML, as a single-column PDF/UA file.

Under **Reports** (for your records, not for students), each as one HTML file that opens in any browser:

- **Content check report**: a snapshot of the latest version, comparing its text word for word with the
  original PDF. Keep it as evidence that the text is unchanged.
- **Change log**: the dated history of everything that happened to the document (upload, each run of the
  tool, AI drafts, every edit and approval in the review, and who made it). The server deletes its copy with
  the document's files, so download it if you want to keep it.
- **AI use log**: every request the document sent to an AI model, with the exact text sent with each image.

Until every image is approved (and, for scans, the OCR is confirmed), downloads are marked as drafts.

After uploading to Moodle, let Panorama re-check the file as a second opinion.

Share the tagged PDF just as you downloaded it. Print or Save as PDF makes a new file without the tags, form
boxes, picture descriptions, and formula readings. If such a printed copy is uploaded, the tool says so and
asks for the downloaded PDF (or the original) instead of reading it again; a printed copy of one of your own
documents takes you back to that document.

## Good to know

- The output is reflowed into one column. Content and order are kept; the original page design isn't.
- Documents and their files are deleted automatically after 30 days (or whatever your server is set to).
- Post remediated copies only to the course's enrolled students, and keep the original copyright notice.
