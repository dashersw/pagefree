# pagefree

Turn a PDF book into an EPUB that reads well on an e-reader, and prove that every word made it across.

![A PDF page beside the same text as a reflowable EPUB](examples/sample/before-after.png)

PDF books are laid out for paper. On a Kindle, Kobo, Boox or phone you end up pinching and scrolling around a fixed page. pagefree rebuilds the book as a proper reflowable EPUB, with:

- real paragraphs, headings and chapters, and a nested table of contents;
- running heads and page numbers removed;
- footnotes placed after the paragraph that calls them, or as tap-to-open pop-up notes if you prefer;
- figures kept as pictures, with their captions;
- lists, pull quotes and small tables reflowed.

Then it **checks its own work**. It compares every word on every PDF page with the EPUB, in reading order, and reports anything missing or out of place. It also runs `epubcheck`.

pagefree is a **Claude Code skill**. You ask Claude to convert a book, and Claude does the fiddly part:

1. reads the PDF's fonts and layout;
2. writes a config for that book;
3. builds the EPUB;
4. verifies every word;
5. looks at every rendered page;
6. fixes what's wrong, and repeats until the book is clean.

You don't edit anything by hand.

## Install

You need [Claude Code](https://claude.com/claude-code) and Python 3.10 or newer, on macOS, Linux or Windows. Linux usually has a recent enough Python. On a Mac, the built-in `python3` is too old, so run `brew install python` or use the [python.org](https://www.python.org/downloads/) installer. On Windows, run `winget install Python.Python.3.13` or use the python.org installer.

### As a plugin (recommended)

In Claude Code, run:

```
/plugin marketplace add dashersw/pagefree
/plugin install pagefree@pagefree
```

To get updates later, run `/plugin marketplace update pagefree`.

### As a plain skill

Clone the repository into your personal skills folder:

```bash
git clone https://github.com/dashersw/pagefree ~/.claude/skills/pagefree
```

On Windows (PowerShell):

```powershell
git clone https://github.com/dashersw/pagefree "$HOME\.claude\skills\pagefree"
```

Claude Code picks the skill up on its own. Update it later with `git -C ~/.claude/skills/pagefree pull`.

### Optional helpers

Claude uses two more tools to check the result. It works without them, but install them for the full check:

- **calibre**: renders the EPUB as pages, so Claude can look at them. Only the check needs it; the EPUB doesn't depend on calibre.
- **epubcheck**: validates the finished file.

```bash
brew install calibre epubcheck
```

On Windows, run `winget install calibre.calibre`. epubcheck comes from [its releases page](https://github.com/w3c/epubcheck/releases) and needs Java. On Linux, use your package manager, or download from [calibre-ebook.com](https://calibre-ebook.com/download) and the epubcheck releases page.

## Use

Ask Claude in plain words:

> Convert ~/Books/field-guide.pdf to EPUB for my Kobo.

Ask for "pop-up footnotes" if your reader supports them. Claude builds `field-guide.epub` next to the PDF. It also keeps the YAML config it tuned for that book, so a later rebuild is instant. When it's done, it tells you:

- what the word check showed;
- what it restructured on purpose, such as a table turned into lines of text;
- anything it couldn't check, such as how the book looks on your actual device.

The first run installs PyMuPDF and PyYAML into a private folder: `~/.cache/pagefree`, or `%LOCALAPPDATA%\pagefree` on Windows. It doesn't touch your system Python.

## Try it on the sample

`examples/sample/` has a short made-up book to play with:

- `sample.pdf`: the book. Every word in it is invented; `make_sample.py` writes it.
- `sample.yaml`: its tuned config.
- `sample.epub`: the result.

Ask Claude to "convert examples/sample/sample.pdf" and compare its run with these files.

## Running it yourself

The engine is one Python script, so you can drive it without Claude:

On Windows, use `python` or `py -3` where these commands say `python3`.

```bash
python3 scripts/pagefree.py survey  book.pdf -o book.yaml      # draft a config
python3 scripts/pagefree.py build   book.pdf -c book.yaml -o book.epub
python3 scripts/pagefree.py verify  book.pdf -c book.yaml book.epub
python3 scripts/pagefree.py render  book.epub -o book.review   # contact sheets of pages
```

`survey` drafts a config from the fonts and layout. Simple books often build cleanly from the draft. Harder ones need the inspect, adjust and rebuild loop that the skill runs for you; [SKILL.md](SKILL.md) describes it step by step, and [references/config.md](references/config.md) documents every setting.

## What it doesn't do

- **Scanned books**: pagefree needs a PDF with real text in it. It has no OCR.
- **DRM**: it doesn't remove copy protection. Use it on PDFs you're free to convert.
- **Magazine layouts**: pages with three or more columns, or columns that change from page to page, aren't supported.

## License

MIT. See [LICENSE](LICENSE).
