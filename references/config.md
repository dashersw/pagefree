# pagefree config reference

One YAML file per book. Every key is optional except `styles`, which is needed for
anything but the simplest book. Coordinates are PDF points: the origin is at the top
left, and y grows downward. `inspect` prints them.

## metadata

```yaml
metadata:
  title: "Book Title"
  subtitle: "Optional subtitle"       # also used as dc:description
  authors: ["First Author", "Second Author"]
  publisher: "Publisher"
  date: 2018
  language: en
  identifier: "stable-seed"           # hashed into the urn:uuid; keep it fixed across rebuilds
  modified: "2026-11-30T00:00:00Z"    # fixed value, so output is reproducible
cover: {page: 1, dpi: 110}            # page rendered as the cover image; null = no cover
title_page_html: null                 # null = generated from metadata, "" = none, or raw XHTML
```

## pages

`pages: "3,6,8-10,13-206,217-218"` lists the 1-based PDF pages that go through the
text pipeline, in order. `all` (the default) means every page. Every page that carries
content belongs in the book: half-title and title pages, copyright, series pages,
forewords, lists of figures, part dividers, picture-only pages (give them a band in
`figures`), back-cover blurbs and the publisher's pages at the end. Leave out only what
the engine rebuilds or what shows nothing: the cover (`cover:` makes it the cover
image), the printed contents (name them in `contents:`), the printed index (name them
in `index:`), and blank pages, including pages that only carry a publisher's logo
filler, "This page intentionally left blank" or a download-site watermark.

## layout

```yaml
layout:
  top: 60          # lines whose top is above this y are running heads: dropped
  bottom: 688      # lines whose top is below this y are folios/feet: dropped
  left: 90         # left edge of the body text column
  right: 489       # right edge (only used to derive center)
  center: 288      # column center; defaults to (left+right)/2
  story_indent: [14, 45]       # a mostly-italic line starting left+14..left+45 is a story
  bullet_level2_indent: 50     # bullets starting at left+50 or further are second level
  furniture: '^(Book Title|Author Name)$|^[0-9 ]+$'   # optional: outside top/bottom, drop only
                               # lines matching this regex (for body text that runs into the margins);
                               # or {top: '...', bottom: '...'} for separate patterns
```

For books with mirrored margins, any of these can be `{odd: N, even: M}`.

## font_styles

Italic and bold come from each font, not each style rule. For every font the engine
takes the first of these that says something:

1. this map;
2. a style word in the font name (`Italic`, `Oblique`, `Bold`, `Medium`, `Semibold`,
   `Demi`, `Black`, `Heavy`);
3. the PDF's font descriptor: a nonzero `ItalicAngle` or the Italic flag means italic;
   the ForceBold flag or a `FontWeight` of 600 or more means bold;
4. a short suffix (`LinLibertineI`, `MinionPro-It`, `GaramondB`) that the span flags
   confirm.

TeX math symbol fonts (`CMSY10`, `CMEX10`, `MSAM10`, ...) record a slanted
`ItalicAngle`, but their glyphs are not italic text, so the descriptor doesn't make
them italic. PyMuPDF cuts font names at 24 characters; the engine reads a cut name as
the full name it stands for, and where it stands for several
(`FranklinGothicITCbyBT-Book` and `-BookItal` both arrive as
`FranklinGothicITCbyBT-Bo`), each span's italic and bold flags pick between them.
`fonts` then lists the cut name once per style.

```yaml
font_styles:
  "LinLibertineI": {italic: true, bold: false}
  "F12": {italic: true}        # an opaque name the PDF records no style for
```

Keys are exact font names, as `inspect` and `fonts` print them. Give only the keys you
are correcting. `fonts book.pdf --png fonts.png` lists every font with its reading and
where it came from, and marks CHECK on fonts whose name doesn't state that style. The
image holds one sample line from each CHECK font; look at it and correct any font
the engine misreads. `survey` writes the CHECK fonts as commented-out entries.

## styles

Each line gets a role from its main span (the longest non-symbol span). Rules are
tried top-down, the first match wins, and a line that matches nothing is `body`.

```yaml
styles:
  - {font: "Perpetua", italic: true, min_size: 15.5, role: pull}
  - {font: "Futura", min_size: 10.9, heading_like: true, role: h4}
  - {font: "^Sabon-Roman$", min_size: 10.85, max_size: 11.15, role: body}
```

### Conditions (all must hold)

| key | meaning |
|---|---|
| `font` | regex searched in the font name (`Sabon` matches `Sabon-Italic`) |
| `min_size` / `max_size` | font size bounds, inclusive |
| `bold` / `italic` | true or false, the font's style as described under `font_styles` |
| `all_bold` | every non-blank span on the line is bold |
| `max_len` | text length is at most N characters (e.g. `2` for drop caps) |
| `upper` | the text is all caps (true) or not (false) |
| `text` | regex searched in the line's text (e.g. `'^CHAPTER [0-9]+$'`) |
| `min_x` / `max_x` | the line starts at or right of / at or left of this x (e.g. notes set in from the margin) |
| `pages` | only on these pages: `"12,40-44"` or a list |
| `all_font` | true: every text span on the line is in `font` (keeps prose with inline code out of a `code` rule); false: the line mixes fonts |
| `in_margin` | the line lies wholly left of `left` or right of `right` (mirrored margins respected) |
| `centered` | the line's middle is within 6pt of the column center and it starts at least 15pt right of `left` |
| `heading_like` | the line is entirely bold (italic and symbols allowed), under 70 characters, and either centered or not ending in `.` or `:` |

### Roles

| role | output |
|---|---|
| `body` | paragraph. Paragraph breaks come from vertical gaps and first-line indents. Mostly-italic lines inside `story_indent` become `story` (indented italic block) |
| `alt` | paragraph in sans-serif: exercises, sidebars, instructions in a second typeface |
| `small` / `tiny` | smaller paragraphs: notes, captions, credits, copyright. Hanging-indent and short-last-line rules split entries |
| `h2` / `h3` / `h4` | headings. A centered h2/h3 stays centered |
| `label` | small caps-style label paragraph. If its text is in `practices.labels`, it is consumed as the kind of the next practice |
| `chapter-title` | starts a new chapter file with this text as its h1 (when `chapters.source: styles`); with `source: outline` the bookmark titles are the h1s, so a matching line is dropped and any other becomes an h2 |
| `chapter-number` | number shown above the chapter title |
| `dropcap` | big initial letter, re-attached to the first word of the next paragraph |
| `pull` | pull quote: boxed, centered, placed after the paragraph it interrupts |
| `practice-title` | exercise or practice heading. After a practice label it gets an anchor and an entry in the generated practice list |
| `code` | program listing: consecutive lines become one `<pre>` in monospace, with line breaks kept and indentation rebuilt from x positions. `survey` proposes it for monospace fonts. A line that mixes monospace with prose is classified by its prose font, and a monospace fragment on a prose baseline joins that prose; monospace spans inside prose render as `<code>`. A whole line of inline code set in a size of its own (often 1pt larger than listings) still needs a `body` rule for that size |
| `skip` | dropped (index letter heads, decorative text) |

## chapters, front matter, footnotes

```yaml
chapters: {source: styles}            # chapter-title lines start chapters
# chapters: {source: outline, level: 1}  # or each level-1 PDF bookmark starts one (its title is the h1)
                                         # level: [1, 2] takes parts and the chapters inside them
front_matter: {title: "Front Matter", in_toc: false}   # everything before the first chapter
body_start: "Introduction"            # nav 'Start' landmark: first chapter whose label starts with this
page_label: '^PAGES? [0-9ivx]+'       # small endnote page labels glued onto their note; null to disable
breaks: {201: [312.4, 340.0]}         # optional: force a new paragraph at the line starting at this y on this page
indent_min: 9                         # optional: smallest first-line indent (pt) that starts a paragraph (default 9.5)
short_line_ends_para: 30              # optional: a line ending 30pt or more short of the column starts a new
                                      # paragraph after it (books with no indents or gaps between paragraphs)
shifted_text: {offset: 29, map: {"Õ": "ı"}}   # optional: decode spans from a broken font subset that
                                      # stores every glyph at a fixed code offset ("YHGL" for "vedi");
                                      # only spans that look encoded are decoded; `map` covers non-ASCII codes
dash_starts_para: true                # optional: a line starting with "- ", "– " or "— " starts a paragraph
side_notes: true                      # default: alt/small/tiny lines in their own column beside body
                                      # text are read as pull text instead of interleaved; false = off
para_start_re: '\[[A-Z][^\]]{1,20}\]\s'   # optional: a line matching this regex starts a paragraph
                                      # (bibliography keys, glossary terms set without gap or indent)
char_map: {"ɓ": "i"}                  # optional: replace characters everywhere (glyphs a font maps wrongly)
glyph_map: {font: "^Calibri", map: {258: "a", 286: "e"}}   # optional: a font with no character map,
                                      # whose text comes out as glyph numbers: glyph id -> character
para_gap: {alt: 5}                    # optional: per-role vertical gap (pt) that starts a new paragraph
                                      # (default max(3.5, a third of the line height); headings 0.9 line)
footnote_role: tiny                   # lines of this role below everything else on a page are
                                      # held until the paragraph running across the page ends
footnotes: inline                     # inline (default): each footnote follows the paragraph that
                                      # calls it. popup: EPUB 3 pop-up notes; the marker becomes a
                                      # link, the note moves to the end of its chapter with a link
                                      # back, and readers that support pop-ups (Kobo, Apple Books,
                                      # Boox, Kindle via Send to Kindle) show it on tap. A note whose
                                      # marker isn't found in the text stays inline
```

## practices (workbooks)

```yaml
practices:
  labels: ["EXERCISE", "MEDITATION"]  # label texts that introduce a practice-title
  list_title: "Practices and Exercises"
  insert_before: "Resources"          # place the linked list before this chapter (default: end)
```

## figures

Bands of a page rendered as grayscale images, cropped horizontally to the drawn
content. Text inside a band is dropped from the text stream.

```yaml
figures:
  22: [[500, 688]]                    # page: list of [y0, y1]
figure_dpi: 170
figure_gray: true
```

Display formulas are found without config: rows set mostly in maths fonts (CMMI, CMSY,
CMEX, MathTime, Latin Modern Math, STIX Math, ...) that are centred, set in without
prose, or carry an equation number, together with the index and fraction rows around
them. They become figures like a band, since formulas reflow badly as text.
`inspect` lists them as `formula band`. Turn this off with `math: off`.

A band is trimmed before it is rendered. Captions and lines of running text that sit
wholly above or below the band's pictures, or in the gap between two pictures stacked
in one band, are cut out of it and flow as text (short labels next to the picture stay
in it). A line of running text set beside a picture at its own height stays in the
text even when another picture in the same band is wider. Bands holding only rules or
bars are left as drawn. Turn trimming off with `trim_figures: false`.

A figure set sideways on the page (most of its text runs up or down) is turned upright
in the image. Turn this off with `turn_figures: false`.

A line of running text (eight or more ordinary words) that no image or box on the
page holds always flows as text, wherever a band puts it, and is blanked out of the
band's picture. `verify` still lists any running text left inside a band (sideways
lines, text set in a box): shrink or split that band if it shouldn't be a picture.

## columns

Pages set in two columns. Give the x of the gutter for a page range. On those pages,
each band between full-width lines is read as its left column, then its right column.
A paragraph that runs from one column into the next stays one paragraph.

```yaml
columns: {"120-180": 306}
```

`survey` proposes this when it finds pages with two columns of prose and almost no
full-width lines. Figure bands on a two-column page keep their place by y, so check
those pages in the render.

## index

The printed index, rebuilt as the book's last chapter.
- Entries are nested by indent: the column edge, one step in, two steps in.
- Wrapped lines are joined back onto their entry.
- Letter heads become headings.
- Each printed page number becomes a link to the place that page starts in the book.

Printed page numbers come from the folios in the top and bottom margins. A page with
no folio takes its number from the pages around it. Leave the index pages out of
`pages`.

```yaml
index: {pages: "602-617", title: "Index"}
```

The build prints how many entries and links it made. `verify` doesn't compare the
index text with the PDF. Look at the Index chapter in the render: wrapped and nested
entries are where it goes wrong.

## contents

The printed contents pages, which stay out of `pages`. `verify` reads each entry
(title and page number) and reports every entry that isn't a heading in the book. A
missing heading usually means a style rule is missing, for example a bold-italic
heading font the survey didn't see.

```yaml
contents: {pages: "7-9"}
```

## What the engine adds by itself

- **Page anchors and a page list.** Each PDF page start gets an anchor, and the nav
  holds an EPUB `page-list` from the printed page numbers. Readers that support it
  show "page 214" and can go to a printed page.
- **A nested table of contents.** Each chapter's `h2` sections are listed under it in
  the nav and the NCX.
- **Real lists.** Bulleted items become `<ul>`, and numbered items become `<ol>` that
  keep their printed number as text. A level-2 item nests inside the item before it.
- **Note boxes.** A `label` line set in from the margin, with an inset block under it,
  becomes an `<aside class="note">`. The box holds the block, the label as its title,
  and lines that stay at least that far in. It ends at the first line back at the margin,
  or at a heading. Examples are NOTE, TIP and WARNING.
- **Lines to write on.** Three or more rules of one length at even steps, with no text
  on or between them, become that many blank writing lines.
- **Heading levels close up.** If a level is never used (h2 and h4 only), the deeper
  levels move up, so the book has no gaps between heading levels.

## tables

A band of a page rebuilt as text. `cols` holds the left x boundary of each column
(the first is usually 0). A line belongs to the last column whose boundary it starts
right of, with 2 pt of slack.

```yaml
tables:
  218:
    - y: [190, 484]                   # band
      cols: [0, 135, 180, 345, 395]
      key: 1                          # a line in this column starts a new row
      key_join: 6                     # ...unless it sits within 6pt under the previous key line
                                      # (a key cell wrapped onto several lines)
      group: 0                        # optional: column holding group labels (rows inherit {group})
      class: "li"                     # paragraph class: li (hanging list), li2, "ex li" (sans)
      heading: "Optional h4 above the table"
      format: template                # template | columns | chain | bullets
      template: "Track {1}: {2} ({group}, {3}, {4})"   # {n} = cell n (escaped), markup allowed
      join: {2: "; "}                 # how multi-line cells are joined (default " ")
      group_heading: first            # emit the first group label as a bold line
                                      # (each: a bold line whenever the group changes)
      image_col: 1                    # a column of pictures (music, icons): each row's crop
                                      # is shown under that row's paragraph
      group_class: "trow"
      assign: nearest                 # attach each cell to the key line nearest in y (staggered layouts)
      sep: " "                        # columns: how a column's lines are joined (default ", ";
                                      # " " reads them as running text, e.g. a grid of blurbs)
      header: true                    # chain: first row is the header, set in bold
table_skip:
  218: [[158, 189]]                   # bands dropped outright (header rows the rewrite makes redundant)
```

Formats:
- `template` writes one paragraph per row.
- `columns` treats the first row as column heads and writes one paragraph per column,
  `<b>Head:</b> a, b, c`.
- `chain` joins the cells with arrows.
- `bullets` writes one bullet per non-empty cell.
- `stack` reads each column top to bottom, one paragraph per block of lines (a vertical
  gap of half a line splits blocks); the first block of each column is its bold head
  (`header: false` turns that off). For side-by-side panels whose rows don't line up.

`verify` reports table pages as one line each. It flags only words that went missing;
reordering and added template words are expected.
