---
name: pagefree
description: Convert a text-based PDF book (typeset, not scanned) into a clean reflowable EPUB for an e-reader, then prove every word made it across. Use when the user wants a PDF ebook, workbook, or report turned into EPUB, wants an existing conversion fixed, or asks to read a PDF comfortably on a Kindle, Kobo, Xteink, Boox or phone.
---

# PDF to EPUB

`scripts/pagefree.py` is a generic converter driven by one YAML config per book. You
draft the config with `survey`, then build, verify, look at the result, adjust the
config, and repeat until the text check is clean and every rendered page looks right.

Run it with Python 3.10 or newer. The first run installs PyMuPDF and PyYAML into a private
environment in the user's cache folder (`~/.cache/pagefree`), so nothing needs installing
by hand; if `python3` is older, it switches to a newer `python3.x` it finds. Output is
byte-for-byte reproducible on macOS, Linux and Windows. On Windows, where `python3` is often
missing, use `python` or `py -3` in its place.

```bash
PF="${CLAUDE_SKILL_DIR}/scripts/pagefree.py"
python3 "$PF" survey  book.pdf -o book.yaml
python3 "$PF" fonts   book.pdf -c book.yaml --png fonts.png
python3 "$PF" inspect book.pdf -c book.yaml -p 37 --png p37.png
python3 "$PF" build   book.pdf -c book.yaml -o book.epub
python3 "$PF" verify  book.pdf -c book.yaml book.epub
python3 "$PF" lint    book.epub
python3 "$PF" diff    old.epub new.epub
python3 "$PF" render  book.epub -o book.review
epubcheck book.epub
```

`render` needs calibre's `ebook-convert` (only for looking at pages; the EPUB itself does
not depend on calibre). The final check needs `epubcheck`. If either is missing, tell the
user how to install it (`brew install calibre epubcheck` on a Mac, `winget install
calibre.calibre` on Windows, plus epubcheck from its releases page) rather than skipping
the step.

## Workflow

1. **Is it a text PDF?** If `survey` reports no text, the PDF is a scan. Run OCR
   first (`ocrmypdf`), then expect much more cleanup.
2. **Survey.** `survey` writes a draft config with:
   - the page range, minus covers, blanks and printed contents/index pages;
   - the running-head and folio cutoffs (`layout.top` / `layout.bottom`);
   - the text column edges;
   - one style rule per font and size, each with sample lines;
   - the chapter source (a chapter-title style, or the PDF's outline);
   - the footnote role, and the embedded images as figures;
   - the fonts whose italic or bold reading needs a look, commented out under
     `font_styles`;
   - the printed index (`index`), the printed contents (`contents`), pages set in two
     columns (`columns`), and drawn tables as commented candidates. Check each range.
   Read the whole draft. The sample lines under each rule tell you what the style
   really is.
3. **Check italic and bold.** Run `fonts book.pdf -c book.yaml --png fonts.png` and
   look at the image. It shows one sample line for each font marked CHECK, with the
   engine's reading above it (regular, italic, bold) and where the reading came from.
   Those are the fonts whose name doesn't say italic or bold, such as `LinLibertineI`,
   `F12`, or a bold whose name says nothing. Where the sample doesn't look like the
   reading (slanted text read as regular, heavy strokes read as regular, upright text
   read as italic), add the font to `font_styles` with the right values. If nothing is
   marked CHECK, every font's name states its style; skip the image.
4. **Fix the obvious before the first build:**
   - metadata (title, authors, publisher from the copyright page);
   - pages: keep every page with content (title pages, copyright, forewords, lists of
     figures, part dividers, picture pages, the publisher's pages at the back). Leave out
     only the cover, the printed contents and index (named in `contents`/`index`), and
     blank or filler pages;
   - style roles that are clearly wrong. A big italic used for quotes is `pull`,
     not a heading. Exercises or sidebars in a second typeface are `alt`.
5. **Build and verify.** `verify` diffs every word of every kept PDF page against
   the EPUB, in reading order, and checks pull quotes and held footnotes as separate
   streams. Any difference outside a configured table is a bug: fix the config, or
   the engine. It also warns about one-off lines that `layout.top`/`bottom` cut off:
   those are lost body text, not running heads. It also lists running text left
   inside a figure band (treat it like a difference). When chapters come from the
   outline, a `chapter-title` line that matches no bookmark is built as a section
   head (h2) instead of dropped; verify notes how many, so check that role. `lint` then lists structural
   suspects in the built text (paragraphs split mid-sentence, merged walls of
   text, leaked running heads) so you know which pages to look at first.
6. **Render and look at every sheet.** `render` lays the EPUB out on a 3x5 inch
   screen (`--size` for other readers) and writes contact sheets of 12 pages each.
   Open every `sheetNNN.png`. You can't skip this: verify proves the words are there,
   but only looking shows wrong structure. Look for:
   - headings glued into paragraphs, or paragraphs shown as headings;
   - paragraphs split mid-sentence, or several paragraphs merged into one;
   - italic stories or indented examples that lost their indent;
   - list items run together;
   - tables flattened into a jumble of words;
   - diagrams split into stray text;
   - fill-in lines or rating scales mangled;
   - running heads or page numbers left in the text;
   - endnotes and bibliography entries merged or split.
   After any change to the config or the engine, run `diff old.epub new.epub` on the
   previous build. It groups what changed: text, block kinds (paragraph to heading,
   list item, note), split or merged paragraphs, and added or removed italic, bold or
   code, with examples. Changes you didn't intend are regressions.
7. **Find the cause on the PDF page.** `inspect -p N` prints every line of page N
   with its y/x position, assigned role, font and size, plus drawings and images.
   `--png` renders the page so you can compare. Fix the cause in the config:
   - a wrong role means fixing or adding a style rule (rules match top-down, so
     put a narrow rule above a broad one);
   - a diagram becomes a `figures` band;
   - a table becomes a `tables` entry, or a figure if it is genuinely visual;
   - furniture leaking into the text means adjusting `top` / `bottom`.
8. **Repeat 5–7** until verify is clean and you have looked at every sheet after the
   last change. Then run `epubcheck` and expect 0 errors and 0 warnings.
9. **Report honestly.** Say what verify showed, that every page was looked at, what
   you restructured on purpose (tables, dropped pages), and anything not checked
   (for example, the actual device).

## A publisher EPUB as a reference

When the book also exists as a publisher's EPUB, `diff publisher.epub ours.epub` shows
where its structure differs from ours: headings it has and we don't, its note boxes,
lists and code blocks. Use it for **structure** only:
- The PDF stays the only authority for the text. A publisher EPUB is often a different
  edition or a revision, and it changes things on purpose: notes moved to the end, list
  numbers generated by the reader, characters encoded differently, material added or cut.
- Check each structural difference on the PDF page with `inspect`. Adopt it only when
  the PDF supports it.
- Never change the text to match the publisher. `verify` against the PDF decides.
- If the two texts barely line up (whole chapters in only one of them), they are
  different editions. Stop comparing.

## Judgement calls

- **Tables:** on a 4-inch screen, small tables read better as text, one line per row
  (`format: template`, `chain`, `bullets` or `columns`). Keep a table as a figure only
  when it is genuinely visual or too wide to linearize sensibly.
- **Diagrams, rating scales, symbols:** render them as figures. Crop the band to the
  drawing itself (see the `inspect` drawing rows). Don't include surrounding body
  text in the band, because text inside a band is dropped from the text stream.
  Never band a small note/tip icon that sits beside text: the survey skips those, and a
  hand-added band would hide the note (verify warns about running text inside a band,
  but not about a short note).
- **Margin notes and side tabs:** text in the outer margin (cross-references, "KEY POINT")
  goes to `pull` with a `max_x`/`min_x` rule; vertical thumb tabs go to `skip`.
- **Manuscript drafts** with printed line numbers: a `skip` rule on the number font with
  `max_x` just past the numbers' column.
- **Double-spaced or loosely set text:** raise `para_gap` above the line gap, and use
  `short_line_ends_para` when paragraphs inside a list item have no gap or indent.
- **Printed contents and index:** leave them out of `pages`, because the engine rebuilds
  both (a nested nav, a linked index). A list of figures or practices stays in: it is
  content the reader may want, even if its page numbers don't link. The EPUB gets a real,
  nested nav. Name the contents pages in `contents` so verify checks every entry is a
  heading. Name the index pages in `index` to rebuild the index with linked page
  numbers. Workbooks get a generated, linked practice list through `practices`.
- **Endnote "PAGE 12" labels:** `page_label` glues them onto their note.
- **Footnotes at page bottoms:** `footnote_role` holds them until the paragraph they
  interrupt has ended, and by default places each one right after that paragraph.
  `footnotes: popup` turns them into EPUB 3 pop-up notes instead: the marker links to the
  note, which sits at the end of the chapter. Use it when the user asks for pop-up notes or
  notes out of the text flow. After a popup build, check `verify` and that most notes got a
  link (`grep -c noteref`); a note whose marker isn't found stays inline.
- **Code listings:** give monospace listing styles the `code` role. Watch for
  monospace words inside prose being caught by the same rule, and for listings
  printed in the body font, which need a narrower rule (often by `left` offset or size).
- **Two-column pages:** set `columns` with the gutter's x for those pages. Layouts
  with three or more columns, or columns that change from page to page (magazines), are
  not supported. Say so rather than shipping garbled text.
- **Maths:** display formulas become pictures by themselves (`math: off` to stop it).
  Inline maths stays text.

## Files

- `scripts/pagefree.py`: the tool (survey, fonts, inspect, build, verify, lint, render).
- `references/config.md`: every config key, the style-rule conditions, the roles,
  and the table formats. Read it before editing a config.
- `examples/sample/`: a short made-up book (`sample.pdf`, written by `make_sample.py`) and
  its tuned config `sample.yaml`. It shows the usual fixes on top of the survey draft:
  running-head cutoff, a chapter-number rule, a pull quote, a footnote role, a figure
  band, a caption rule and a skipped printed title page.
