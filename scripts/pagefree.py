#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pymupdf==2.2.*", "pyyaml>=6"]
# ///
"""Convert a text PDF (typeset book, not a scan) into a reflowable EPUB 3.

Everything book-specific lives in a YAML config; the engine is generic.

  pagefree.py survey  book.pdf [-o book.yaml]   draft a config from font/layout statistics
  pagefree.py inspect book.pdf -c book.yaml -p 37 [--png page37.png]
                                                 dump one page's lines with role, font, size, x/y
  pagefree.py fonts   book.pdf [-c book.yaml] [--png fonts.png] [--all]
                                                 each font's italic/bold reading; sample lines to check
  pagefree.py build   book.pdf -c book.yaml -o book.epub
  pagefree.py verify  book.pdf -c book.yaml book.epub
                                                 word-level diff PDF vs EPUB + pull-quote check
  pagefree.py diff    old.epub new.epub         what changed between two builds, grouped by kind
  pagefree.py render  book.epub -o review_dir [--size 3x5]
                                                 render the EPUB at e-reader size into contact sheets

See ../references/config.md for the config format.
"""
import argparse
import difflib
import html
import io
import os
import re
import statistics
import subprocess
import sys
import uuid
import zipfile
from collections import Counter, defaultdict

for _s in (sys.stdout, sys.stderr):   # a Windows console is not UTF-8: never crash on a curly quote
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

DEPS = ["pymupdf==2.2.*", "pyyaml>=6"]   # keep in step with the script header above


def bootstrap():
    """First run without PyMuPDF/PyYAML: make a private virtualenv in the user cache, install
    the pinned dependencies there, and re-run this command with it. Nothing to install by hand
    beyond Python 3.10+; later runs start straight away."""
    if sys.version_info < (3, 10):   # macOS still ships 3.9 as python3: look for a newer one
        import shutil
        cands = [[shutil.which(f"python3.{v}")] for v in range(20, 9, -1)]
        if shutil.which("py"):   # the Windows launcher picks the newest installed Python
            cands.append([shutil.which("py"), "-3"])
        for cmd in cands:
            if cmd[0] and not os.environ.get("PAGEFREE_REEXEC"):
                env = dict(os.environ, PAGEFREE_REEXEC="1")
                sys.exit(subprocess.run([*cmd, os.path.abspath(__file__), *sys.argv[1:]], env=env).returncode)
        sys.exit("pagefree needs Python 3.10 or newer (python.org, or `brew install python` on a Mac)")
    if os.environ.get("PAGEFREE_BOOTSTRAPPED"):
        sys.exit("pagefree: could not import pymupdf/pyyaml even after installing them")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    venv = os.path.join(base, "pagefree", f"venv-py{sys.version_info[0]}{sys.version_info[1]}")
    py = os.path.join(venv, "Scripts" if os.name == "nt" else "bin", "python.exe" if os.name == "nt" else "python")
    stamp = os.path.join(venv, "pagefree-deps.txt")
    want = " ".join(DEPS)
    if not os.path.exists(stamp) or open(stamp, encoding="utf-8").read() != want:
        print(f"pagefree: first run, installing PyMuPDF and PyYAML into {venv} ...", file=sys.stderr)
        if not os.path.exists(py):
            import venv as _venv
            _venv.EnvBuilder(with_pip=True).create(venv)
        r = subprocess.run([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *DEPS],
                           stdout=sys.stderr)
        if r.returncode:
            sys.exit("pagefree: installing dependencies failed (see pip output above); or install them "
                     "yourself: python3 -m pip install " + " ".join(f'"{d}"' for d in DEPS))
        with open(stamp, "w", encoding="utf-8") as f:
            f.write(want)
    env = dict(os.environ, PAGEFREE_BOOTSTRAPPED="1")
    sys.exit(subprocess.run([py, os.path.abspath(__file__), *sys.argv[1:]], env=env).returncode)


if sys.version_info < (3, 10) and __name__ == "__main__":
    bootstrap()   # re-runs with a newer Python, or explains what to install
try:
    import pymupdf
    import yaml
except ImportError:
    if __name__ != "__main__":
        raise
    bootstrap()

# ====================================================================== config

DEFAULTS = {
    "metadata": {"language": "en", "modified": "2000-01-01T00:00:00Z"},
    "cover": {"page": 1, "dpi": 110},
    "layout": {"top": 0, "bottom": 10000, "left": 72, "center": None, "right": None,
               "story_indent": [14, 45], "bullet_level2_indent": 50},
    "styles": [],
    "chapters": {"source": "styles", "level": 1},
    "front_matter": {"title": "Front Matter", "in_toc": False},
    "page_label": r"^PAGES? [0-9ivx]+",
    "figures": {},
    "tables": {},
    "table_skip": {},
    "figure_dpi": 170,
}

ROLES = {"body", "alt", "small", "tiny", "h2", "h3", "h4", "label", "chapter-title",
         "chapter-number", "dropcap", "pull", "practice-title", "code", "skip"}
MONO_RE = re.compile(r"Courier|Mono|Consol|Menlo|Typewriter|Code|Inconsolata|Monaco|LetterGothic|CMTT|SFTT|TheSansMono", re.I)


def parse_pages(spec, n):
    if spec is None or spec == "all":
        return list(range(1, n + 1))
    if isinstance(spec, list):
        return [int(x) for x in spec]
    out = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def merge(a, b):
    out = dict(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path):
    with open(path, encoding="utf-8") as f:
        user = yaml.safe_load(f) or {}
    cfg = merge(DEFAULTS, user)
    for key in ("figures", "tables", "table_skip"):
        cfg[key] = {int(k): v for k, v in (cfg.get(key) or {}).items()}
    cfg["styles"] = cfg.get("styles") or []
    cfg["font_styles"] = cfg.get("font_styles") or {}
    for f, v in cfg["font_styles"].items():
        if not isinstance(v, dict) or set(v) - {"italic", "bold"}:
            sys.exit(f"config: font_styles[{f!r}] must be {{italic: true/false, bold: true/false}}")
    for r in cfg["styles"]:
        if r.get("role") not in ROLES:
            sys.exit(f"config: unknown role {r.get('role')!r} in styles (known: {sorted(ROLES)})")
    if cfg.get("footnotes", "inline") not in ("inline", "popup"):
        sys.exit("config: footnotes must be inline (after their paragraph) or popup (EPUB 3 pop-up notes)")
    global POPUP_NOTES
    POPUP_NOTES = cfg.get("footnotes") == "popup"
    return cfg


def lay(pno, key):
    """Layout value for a page; values may be {odd: .., even: ..} for mirrored margins."""
    v = CFG["layout"].get(key)
    if isinstance(v, dict):
        v = v["odd" if pno % 2 else "even"]
    if v is None and key == "center":
        right = lay(pno, "right")
        return (lay(pno, "left") + right) / 2 if right is not None else 288
    return v


CFG = None
doc = None
BUILT = {}   # facts from the last build that later steps use (page anchors, printed page labels)

# ================================================================== vocabulary
DICT = set()
# Webster's Second International (1934, public domain; the BSD/macOS web2 list), bundled so
# every machine joins line-end hyphens the same way: Windows and many Linux installs have no
# /usr/share/dict/words
for _path in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "words.gz"),):
    try:
        import gzip
        with gzip.open(_path, "rt", encoding="utf-8") as _f:
            DICT.update(w.strip().lower() for w in _f)
    except OSError:
        pass

# Letter classes for any Latin-script language (Turkish ç ğ ı ö ş ü, French, German, ...).
LET = r"[^\W\d_]"
LOW = "[" + "".join(re.escape(chr(c)) for c in range(0x250) if chr(c).islower()) + "]"
LIG_RE = re.compile(rf"\b({LET}*(?:ffi|ffl|fi|fl|ff))\s+({LOW}+)")
PRIVATE_RE = re.compile(r"[\ue000-\uf8ff\x00-\x08\x0b-\x1f\x7f-\x9f]")
SYMBOL_FONTS = ("Symbol", "Wingdings", "Webdings")
# Adobe Symbol encoding for glyphs that come through as private-use codes (U+F0xx)
_SYM = ("aα bβ cχ dδ eε fφ gγ hη iι jϕ kκ lλ mμ nν oο pπ "
        "qθ rρ sσ tτ uυ vϖ wω xξ yψ zζ AΑ BΒ CΧ DΔ EΕ "
        "FΦ GΓ HΗ IΙ KΚ LΛ MΜ NΝ OΟ PΠ QΘ RΡ SΣ TΤ UΥ "
        "WΩ XΞ YΨ ZΖ")
SYMBOL_MAP = {ord(p[0]): p[1] for p in _SYM.split()}
SYMBOL_MAP.update({0x22: "∀", 0x24: "∃", 0x27: "∋", 0xA3: "≤", 0xA5: "∞", 0xAB: "↔",
                   0xAC: "←", 0xAD: "↑", 0xAE: "→", 0xAF: "↓", 0xB0: "°", 0xB1: "±",
                   0xB3: "≥", 0xB4: "×", 0xB5: "∝", 0xB6: "∂", 0xB8: "÷", 0xB9: "≠",
                   0xBA: "≡", 0xBB: "≈", 0xC5: "⊕", 0xC7: "∩", 0xC8: "∪", 0xCC: "⊂",
                   0xCD: "⊆", 0xCE: "∈", 0xCF: "∉", 0xD6: "√", 0xD7: "⋅", 0xD8: "¬",
                   0xD9: "∧", 0xDA: "∨", 0xDB: "⇔", 0xDC: "⇐", 0xDE: "⇒", 0xE5: "∑",
                   0xD5: "∏", 0xF2: "∫", 0x2B: "+", 0x3D: "=", 0x2D: "−", 0x28: "(", 0x29: ")"})


def symbol_text(t):
    """Text of a Symbol-font span as Unicode; bullets are left to bullet_of."""
    out = []
    for c in t:
        o = ord(c)
        if 0xF020 <= o <= 0xF0FF:
            c = SYMBOL_MAP.get(o - 0xF000, "")
        out.append(c)
    return "".join(out).replace("\u2022", "").replace("\u00b7", "")
BOOK_WORDS = Counter()
HYPHENATED = set()


def raw_text(t):
    t = t.replace("\xad", "").replace("\t", " ")
    t = PRIVATE_RE.sub("", t)
    return t


def learn_vocabulary(pages):
    """Learn which hyphenated compounds the book uses mid-line and which words occur unbroken."""
    BOOK_WORDS.clear()
    HYPHENATED.clear()
    for pno in pages:
        txt = raw_text(doc[pno - 1].get_text())
        broke = False
        for line in txt.splitlines():
            line = re.sub(rf"(?<={LET})- (?={LOW})", "-", line.strip())
            body = line[:-1] if line.endswith("-") else line
            for m in re.finditer(rf"{LET}+(?:-{LET}+)+", body):
                HYPHENATED.add(m.group(0).lower())
            words = re.findall(rf"{LET}+", body)
            if line.endswith("-") and words:
                words = words[:-1]     # the part before a line-break hyphen is not a word
            if broke and words and re.match(rf"{LET}", line):
                words = words[1:]      # nor the part after it
            broke = bool(re.search(rf"{LET}-$", line))
            for w in words:
                BOOK_WORDS[w.lower()] += 1


def known(w):
    w = w.lower()
    return w in DICT or BOOK_WORDS.get(w, 0) >= 2 or (w.endswith("s") and w[:-1] in DICT) \
        or (w.endswith("ed") and (w[:-2] in DICT or w[:-1] in DICT)) \
        or (w.endswith("ing") and (w[:-3] in DICT or w[:-3] + "e" in DICT)) \
        or (len(w) > 6 and w.endswith("ing") and w[-4] == w[-5] and w[:-4] in DICT) \
        or (len(w) > 5 and w.endswith("ed") and w[-3] == w[-4] and w[:-3] in DICT) \
        or (w.endswith("ly") and w[:-2] in DICT)


def fix_ligatures(t):
    def rep(m):
        a, b = m.group(1), m.group(2)
        if a.lower() in DICT and len(a) > 2:
            return m.group(0)
        if known(a + b) or not known(a):
            return a + b
        return m.group(0)
    return LIG_RE.sub(rep, t)


def clean(t):
    t = raw_text(t)
    t = re.sub(rf"(?<={LET})- (?={LOW})", "-", t)
    return t


# ===================================================================== helpers
BOLD_RE = re.compile(r"Bold|Medium|Semibold|SemiBold|Demi|Black|Heavy")


FONT_INFO = {}   # font name -> {"italic", "bold", "src"} read from the PDF's font descriptors
# TeX math symbol fonts record a slanted ItalicAngle, but their glyphs (~, arrows, operators) are not italic text
MATH_SYMBOL_FONT = re.compile(r"^(CMB?SY|CMEX|MSAM|MSBM|LASY|STMARY|WASY|RSFS|EUSM|EUEX)\d|^LMMath(Symbols|Extension)", re.I)


def read_font_info(d):
    """Style facts the PDF records for each embedded font: ItalicAngle and the Italic flag, FontWeight and
    ForceBold. Names in the result match span["font"] (the subset prefix ABCDEF+ removed)."""
    out = {}
    for pno in range(len(d)):
        for f in d.get_page_fonts(pno, full=True):
            xref, name = f[0], f[3].split("+", 1)[-1]
            if name in out:
                continue
            fd = d.xref_get_key(xref, "FontDescriptor")
            if fd[0] != "xref":   # Type0: the descriptor sits on the descendant CIDFont
                m = re.search(r"(\d+) 0 R", d.xref_get_key(xref, "DescendantFonts")[1] or "")
                if m:
                    fd = d.xref_get_key(int(m.group(1)), "FontDescriptor")
            if fd[0] != "xref":
                out[name] = {"italic": None, "bold": None, "src": "no descriptor"}
                continue
            fx = int(fd[1].split()[0])

            def num(k):
                try:
                    return float(d.xref_get_key(fx, k)[1])
                except ValueError:
                    return None
            ang, flags, weight = num("ItalicAngle") or 0, int(num("Flags") or 0), num("FontWeight")
            out[name] = {"italic": bool(ang or flags & 64) and not MATH_SYMBOL_FONT.match(name), "bold": bool(flags & 262144 or (weight or 0) >= 600),
                         "src": f"ItalicAngle {ang:g}, Flags {flags}" + (f", FontWeight {weight:g}" if weight else "")}
    return out


FULL_NAMES = {}  # span["font"] cut at 24 characters (TimesNewRomanMTStd-Itali) -> the full names it may stand for


_PDICT = {}   # (document, page index) -> the page's text dict, read once


def page_dict(page):
    """The page's text dict, read from the PDF once per page and without the pictures (their places
    come from get_image_info). Each call gets its own copy of the blocks, lines and spans, so a
    caller that edits span text doesn't change what others see."""
    key = (id(page.parent), page.number)
    d = _PDICT.get(key)
    if d is None:
        if _PDICT and next(iter(_PDICT))[0] != key[0]:
            _PDICT.clear()   # another document: drop the old one's pages
        # text only: with images, every read decodes each picture on the page at full size
        d = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
        _PDICT[key] = d
    return {**d, "blocks": [{**b, "lines": [{**l, "spans": [dict(sp) for sp in l["spans"]]}
                                            for l in b["lines"]]} if "lines" in b else dict(b)
                            for b in d["blocks"]]}


def open_pdf(pdf):
    d = pymupdf.open(pdf)
    info = read_font_info(d)
    FULL_NAMES.clear()
    for name in info:
        if len(name) >= 24:
            FULL_NAMES.setdefault(name[:24], []).append(name)
    for cut, names in list(FULL_NAMES.items()):
        if names == [cut]:   # exactly 24 characters, nothing was cut
            del FULL_NAMES[cut]
    FONT_INFO.clear()
    FONT_INFO.update(info)
    for name in info:
        FONT_INFO.setdefault(name[:24], info[name])
    return d


def font_override(font, key):
    return ((CFG or {}).get("font_styles") or {}).get(font, {}).get(key)


# "Italic"/"Oblique", or what is left of it where span["font"] was cut at 24 characters ("-BookIta")
NAMED_ITALIC = re.compile(r"Italic|Oblique|^.{17,}(Ita|Itali?|Obli?q?u?)$")
ITALIC_SUFFIX = re.compile(r"(?<=[a-z])(B?I|It)$")
BOLD_SUFFIX = re.compile(r"(?<=[a-z])(BI?|Bd)$")


def font_style(font, flags=0):
    """(italic, bold, how) for a font. Order: the config's font_styles, an explicit style word in the name,
    the PDF's font descriptor, then a short name suffix (LinLibertineI, MinionPro-It) the span flags confirm.
    A name cut at 24 characters is read as the full font name it stands for. When it stands for several
    (FranklinGothicITCbyBT-Book and -BookItal both arrive as FranklinGothicITCbyBT-Bo), the span's italic and
    bold flags pick between them."""
    oi, ob = font_override(font, "italic"), font_override(font, "bold")
    it, bd, how = name_style(font, flags)
    if font in FULL_NAMES:
        styles = [name_style(f, flags) for f in FULL_NAMES[font]]
        fits = [st for st in styles if st[:2] == (bool(flags & 2), bool(flags & 16))]
        for group in (styles, fits):
            if group and len({st[:2] for st in group}) == 1:
                it, bd, how = group[0]
                break
    if oi is not None or ob is not None:
        how = "config"
    return (it if oi is None else oi), (bd if ob is None else ob), how


def name_style(font, flags):
    info = FONT_INFO.get(font) or {}
    it = bool(NAMED_ITALIC.search(font))
    bd = bool(BOLD_RE.search(font) or re.search(r"^.{20,}(Bol|Bo)$", font))
    how = "name" if it or bd else ""
    if not it and info.get("italic"):
        it, how = True, how or "descriptor"
    if not bd and info.get("bold"):
        bd, how = True, how or "descriptor"
    if not it and ITALIC_SUFFIX.search(font) and flags & 2:
        it, how = True, how or "suffix"
    if not bd and BOLD_SUFFIX.search(font) and flags & 16:
        bd, how = True, how or "suffix"
    return it, bd, how


def is_italic(span):
    return font_style(span["font"], span.get("flags", 0))[0]


def is_bold(span):
    return font_style(span["font"], span.get("flags", 0))[1]


XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def esc(t):
    # characters XML can't hold (a glyph the PDF font had no Unicode for) become U+FFFD
    return html.escape(XML_BAD.sub("\ufffd", t), quote=False)


class Line:
    def __init__(self, page, bbox, spans):
        self.page = page
        self.x0, self.y0, self.x1, self.y1 = bbox
        self.spans = spans
        bs = [sp["origin"][1] for sp in spans if "origin" in sp]
        self.base = max(bs) if bs else self.y1   # baseline: shared by mixed sizes on one row
        self.cls = None
        self.prefix = ""

    @property
    def text(self):
        return "".join(s["text"] for s in self.spans)

    @property
    def h(self):
        return self.y1 - self.y0


def main_span(spans):
    best = None
    for s in spans:
        t = raw_text(s["text"]).strip()
        if not t or s["font"].startswith(SYMBOL_FONTS):
            continue
        if best is None or len(t) > len(raw_text(best["text"]).strip()):
            best = s
    return best


def bullet_of(spans):
    for s in spans:
        t = s["text"].strip()
        if not t:
            continue
        if s["font"].startswith("Symbol") and t.startswith(("•", "·")):   # Symbol 0xB7 reads as a middle dot
            return "•"
        if "Dingbats" in s["font"] or s["font"] == "Wingdings-Zapf":
            return "•"
        if s["font"].startswith("Wingdings"):
            return "▪"
        if t.startswith(("•", "●", "■", "◆")):
            return "•"
        return None
    return None


def heading_like(line, s, t):
    """A short line set entirely in bold (italic/symbols allowed) that reads like a heading."""
    boldish = is_bold(s) and all(is_bold(x) or is_italic(x) or not raw_text(x["text"]).strip()
                                 or x["font"].startswith(SYMBOL_FONTS[:2]) for x in line.spans)
    left, center = lay(line.page, "left"), lay(line.page, "center")
    centered = line.x0 > left + 10 and abs((line.x0 + line.x1) / 2 - center) < 30
    return boldish and len(t) < 70 and (
        centered or not t.endswith((".", ":")) or t.endswith((". . .", "…")))


def rule_pages(r):
    if "_pages" not in r:
        r["_pages"] = set(parse_pages(r["pages"], 100000))
    return r["_pages"]


def rule_matches(r, line, s, t):
    f, size = s["font"], s["size"]
    if "font" in r and not re.search(r["font"], f):
        return False
    if "min_size" in r and size < r["min_size"]:
        return False
    if "max_size" in r and size > r["max_size"]:
        return False
    if "bold" in r and is_bold(s) != r["bold"]:
        return False
    if "italic" in r and is_italic(s) != r["italic"]:
        return False
    if "max_len" in r and len(t) > r["max_len"]:
        return False
    if "upper" in r and t.isupper() != r["upper"]:
        return False
    if r.get("all_bold") and not all(is_bold(x) for x in line.spans if raw_text(x["text"]).strip()):
        return False
    if "heading_like" in r and heading_like(line, s, t) != r["heading_like"]:
        return False
    if "text" in r and not re.search(r["text"], t):
        return False
    if "min_x" in r and line.x0 < r["min_x"]:
        return False
    if "max_x" in r and line.x0 > r["max_x"]:
        return False
    if "in_margin" in r:   # wholly outside the text column (margin captions and notes)
        left, right = lay(line.page, "left"), lay(line.page, "right")
        m = line.x1 <= left - 3 or (right is not None and line.x0 >= right + 3)
        if m != r["in_margin"]:
            return False
    if "centered" in r:   # centred in the column, clear of the left margin (pull quotes, epigraphs)
        c = abs((line.x0 + line.x1) / 2 - lay(line.page, "center")) < 6 and line.x0 > lay(line.page, "left") + 15
        if c != r["centered"]:
            return False
    if "pages" in r and line.page not in rule_pages(r):
        return False
    if "all_font" in r:   # every text span (not just the main one) is in the rule's font
        texty = [x for x in line.spans if raw_text(x["text"]).strip() and not x["font"].startswith(SYMBOL_FONTS)]
        if all(re.search(r.get("font", ""), x["font"]) for x in texty) != r["all_font"]:
            return False
    return True


_NUMWORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
             "fifteen sixteen seventeen eighteen nineteen twenty").split()


def chapter_num(text):
    """A printed chapter number as digits: '7', 'Chapter 7', 'seven', 'VII'; else the text itself."""
    t = raw_text(text).strip()
    d = re.sub(r"\D", "", t)
    if d:
        return d
    w = re.sub(r"(?i)^(chapter|part)\s+", "", t).strip().lower()
    if w in _NUMWORDS:
        return str(_NUMWORDS.index(w))
    if re.fullmatch(r"(?i)[ivxl]+", w):
        vals, n = {"i": 1, "v": 5, "x": 10, "l": 50}, 0
        for a, b in zip(w, w[1:] + " "):
            n += -vals[a] if vals.get(b, 0) > vals[a] else vals[a]
        return str(n)
    return t or None


MONO_RE = re.compile(r"(?i)code|mono|courier|consol|menlo")


def is_mono(s):
    return bool(MONO_RE.search(s["font"])) and s["font"] != "blank"


def prose_span(spans):
    """The main proportional span of a line that mixes prose with inline code, else None."""
    letters = lambda ss: sum(len(re.findall(rf"{LET}", raw_text(s["text"]))) for s in ss)
    prose = [s for s in spans if not is_mono(s) and not s["font"].startswith(SYMBOL_FONTS)]
    mono = [s for s in spans if is_mono(s)]
    if not mono or letters(prose) < 6 or len(re.findall(r"\s", "".join(s["text"] for s in prose).strip())) < 1:
        return None
    return main_span(prose)


def classify(line):
    if getattr(line, "side", False):
        return "pull"   # a note set in its own column beside the body text
    s = main_span(line.spans)
    if s is not None and is_mono(s):
        s = prose_span(line.spans) or s   # a sentence with inline code is prose
    if s is None:
        return None
    t = raw_text(line.text).replace("\xa0", " ").strip()
    for r in CFG["styles"]:
        if rule_matches(r, line, s, t):
            return r["role"]
    return "body"


# ================================================================== extraction
images = {}   # name -> png bytes


_GRAPHICS = {}


def band_graphics(page, y0, y1):
    """x-extent of the images and drawings inside a figure band, or None if there are none."""
    key = (id(doc), page.number, y0, y1)
    if key not in _GRAPHICS:
        rs = []
        H, W = page.rect.height, page.rect.width
        for dr in page.get_drawings():
            r = dr["rect"]
            if r.y1 >= y0 and r.y0 <= y1 and r.height < 0.9 * H and r.width < 0.95 * W:   # not a page frame
                rs.append(r)
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"])
            if r.y1 >= y0 and r.y0 <= y1 and r.height < 0.9 * H and r.width < 0.95 * W:
                rs.append(r)
        # a thin bar (a heading's tint, a rule) beside the picture is not part of it
        big = [r for r in rs if not (r.height < 16 and r.width > 4 * max(r.height, 1))   # not a bar or rule,
               and not (r.width < 8 and r.height < 8)   # nor a bullet square
               and min(r.y1, y1) - max(r.y0, y0) >= min(8, r.height) and   # and mostly inside the band
               min(r.y1, y1) - max(r.y0, y0) >= 0.5 * r.height]
        xs = [x for r in (big or rs) for x in (r.x0, r.x1)]
        _GRAPHICS[key] = ((min(xs), max(xs)) if xs else None, big)
    return _GRAPHICS[key][0]


def graphic_rects(page, y0, y1):
    """The pictures and drawings in a band that are more than rules, bars or bullets."""
    band_graphics(page, y0, y1)
    return _GRAPHICS[(id(doc), page.number, y0, y1)][1]


def beside(x0, x1, g):
    """A text line set beside the band's graphics: clear of them, or running on well past them (a bullet
    and its text either side of a small icon)."""
    if not (x1 > g[0] - 6 and x0 < g[1] + 6):
        return True
    outside = max(0, x1 - g[1] - 6) + max(0, g[0] - 6 - x0)
    return outside > 0.6 * (x1 - x0) and outside > 2 * (g[1] - g[0])


_PICS = {}


def prose_line(t):
    """At least eight ordinary lower-case words: running text, not a diagram label."""
    return len(re.findall(r"\b[^\W\d_][^\W\d_A-Z]{2,}\b", t)) >= 8


def drawn_in(page, x0, y0, x1, y1):
    """Is the line inside one of the page's images or boxes (text set on a picture or in a frame)?"""
    key = (id(doc), page.number)
    if key not in _PICS:
        H, W = page.rect.height, page.rect.width
        # images of any size (text on a scanned page is part of the scan); boxes, but not page frames
        _PICS[key] = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()] + \
                     [d["rect"] for d in page.get_drawings() if 20 < d["rect"].width < 0.95 * W
                      and 20 < d["rect"].height < 0.9 * H]
    return any(r.x0 - 3 <= x0 and x1 <= r.x1 + 3 and r.y0 - 3 <= y0 and y1 <= r.y1 + 3 for r in _PICS[key])


_FORMULA = {}


def formula_band(page, a, c):
    """A band whose text is mostly set in maths fonts is a display formula: its left side and its
    equation number belong to the picture, however far they sit from the fraction bars."""
    key = (id(doc), page.number, a, c)
    if key not in _FORMULA:
        m = t = 0
        for b in page_dict(page)["blocks"]:
            for l in b.get("lines", []):
                if not a <= (l["bbox"][1] + l["bbox"][3]) / 2 <= c:
                    continue
                for sp in l["spans"]:
                    n = len(re.sub(r"\s", "", sp["text"]))
                    t += n
                    m += n if MATH_FONT.search(sp["font"]) else 0
        _FORMULA[key] = t > 0 and m >= 0.5 * t
    return _FORMULA[key]


def clear_of(page, a, c, x0, y0, x1, y1, text):
    """A line inside a band's height that is set beside its graphics. A band can hold pictures at
    different heights (a boxed tip above, a photo lower down on the other side): a line of running
    text is judged against the graphics level with it, a short label against all of them."""
    g = band_graphics(page, a, c)
    if g is None or formula_band(page, a, c):
        return False
    rs = graphic_rects(page, a, c)
    if text is not None and prose_line(raw_text(text).strip()) and not drawn_in(page, x0, y0, x1, y1):
        return True   # a line of running text that no picture or box holds is never part of the figure
    near = [r for r in rs if r.y0 - 12 < y1 and r.y1 + 12 > y0]
    if text is not None and near and len(near) < len(rs):
        t = raw_text(text).strip()
        # the short last line of a paragraph goes with the line of running text right above it
        prev = [l for l in band_lines(page, a, c)
                if abs(l[0] - x0) < 3 and 0 <= y0 - l[3] < 0.6 * (y1 - y0) and texty(l[4])]
        if texty(t) or prev:
            return beside(x0, x1, (min(r.x0 for r in near), max(r.x1 for r in near)))
    return beside(x0, x1, g)


def in_band(pno, x0, y0, x1, y1, bands, text=None):
    """A text line belongs to a figure band (and leaves the text stream) when its centre is in
    the band's height and it overlaps the band's graphics horizontally: text set beside a
    picture is body text, not part of the figure."""
    cy = (y0 + y1) / 2
    for a, c in bands:
        if a <= cy <= c:
            if not clear_of(doc[pno - 1], a, c, x0, y0, x1, y1, text):
                return True
            if y1 - y0 > 3 * (x1 - x0) and y1 - y0 > 30:
                return True   # sideways text (the caption of a rotated figure) is part of it
            if text is not None and len(re.sub(r"\s", "", raw_text(text))) <= 4:
                return True   # a symbol or equation number beside a formula
    return False


MATH_FONT = re.compile(r"^(CMB?MI|CMB?SY|CMEX|MSAM|MSBM|EU(F|SM|EX|RM)|MTMIB?|MTSYB?|MTEX|RMTMI|LMMath|"
                       r"STIXMath|XITSMath|Asana|Cambria-?Math|TeXGyre\w*Math)|Math(Italic|Symbol|Extension|Pi)?\d*$",
                       re.I)
EQ_NUMBER = re.compile(r"\(\s*[A-Z]?\d+(\.\d+)*[a-z]?\s*\)$")
_MATH = {}


def math_bands(pno):
    """Display formulas found from the fonts: rows set mostly in maths fonts, indented or carrying an
    equation number, merged with the sub/superscript rows around them. They reflow badly as text, so
    they become pictures (config `math: off` turns this off)."""
    if CFG.get("math", "auto") == "off":
        return []
    key = (id(doc), pno)
    if key in _MATH:
        return _MATH[key]
    page = doc[pno - 1]
    left = lay(pno, "left")
    top, bottom = lay(pno, "top"), lay(pno, "bottom")
    center = lay(pno, "center")
    rows = []   # [y0, y1, x0, math chars, text chars, prose words, text, x1]
    for b in page_dict(page)["blocks"]:
        for l in b.get("lines", []):
            y0, y1 = l["bbox"][1], l["bbox"][3]
            if y0 < top or y0 > bottom:
                continue
            m = t = w = 0
            txt = ""
            for sp in l["spans"]:
                c = len(re.sub(r"\s", "", sp["text"]))
                txt += sp["text"]
                if MATH_FONT.search(sp["font"]):
                    m += c
                else:
                    t += c
                    if not is_mono(sp):
                        w += len(re.findall(r"[^\W\d_]{4,}", sp["text"]))
            row = next((r for r in rows if y0 < r[1] - 1 and y1 > r[0] + 1), None)
            if row is None:
                rows.append([y0, y1, l["bbox"][0], m, t, w, txt, l["bbox"][2]])
            else:
                row[0], row[1], row[2] = min(row[0], y0), max(row[1], y1), min(row[2], l["bbox"][0])
                row[7] = max(row[7], l["bbox"][2])
                row[3] += m
                row[4] += t
                row[5] += w
                row[6] += " " + txt
    rows.sort()
    # displayed, not inline: centred on the column (or numbered), almost no words, no list marker
    flag = [r[3] > 0 and r[3] >= 0.3 * (r[3] + r[4]) and r[5] <= 1
            and not re.match(r"\s*(\(?[a-z0-9]{1,3}[.)]|[•▪–-])\s", r[6])
            and ((r[2] > left + 15 and (abs((r[2] + r[7]) / 2 - center) < 60 or r[5] == 0))
                 or EQ_NUMBER.search(r[6].strip()))
            for r in rows]
    for k, r in enumerate(rows):   # the last line of an indented paragraph or list item is not a display
        if flag[k] and not EQ_NUMBER.search(r[6].strip()) and abs((r[2] + r[7]) / 2 - center) >= 60 and any(
                rows[j][5] >= 3 and abs(rows[j][2] - r[2]) < 3 and abs(rows[j][1] - r[0]) < 4
                for j in (k - 1,) if j >= 0):
            flag[k] = False
    for k, r in enumerate(rows):   # a short row (index, limit, fraction part) between maths rows
        if not flag[k] and len(re.sub(r"\s", "", r[6])) <= 8 and r[5] == 0 and any(
                flag[j] and (abs(rows[j][0] - r[1]) < 4 or abs(r[0] - rows[j][1]) < 4)
                for j in (k - 1, k + 1) if 0 <= j < len(rows)):
            flag[k] = True
    bands = []
    for r, f in zip(rows, flag):
        if not f:
            continue
        if bands and r[0] - bands[-1][1] < 6:
            bands[-1][1] = max(bands[-1][1], r[1] + 2)
        else:
            bands.append([r[0] - 2, r[1] + 2])
    _MATH[key] = [[round(a, 1), round(c, 1)] for a, c in bands]
    return _MATH[key]


CAPTION_RE = (r"(Figure|Fig\.|Table|Example|Ex\.|Exhibit|Listing|Plate|Chart|Diagram|Illustration)"
              r"\s*[A-Z]?\d+([.\-–]\d+)*[a-z]?\s*([:.\u2002\u2003 ]|$)")
_TRIM = {}


def band_lines(page, y0, y1):
    """(x0, y0, x1, y1, text) of the text lines whose centre is inside a band."""
    out = []
    for b in page_dict(page)["blocks"]:
        for l in b.get("lines", []):
            t = raw_text("".join(s["text"] for s in l["spans"])).strip()
            x0, a, x1, c = l["bbox"]
            if t and y0 <= (a + c) / 2 <= y1 and abs(l["dir"][0]) > 0.5:
                out.append((x0, a, x1, c, t))
    return sorted(out, key=lambda r: (r[1], r[0]))


def texty(t):
    """A line of running text or a caption, not a label inside a picture."""
    cap = CFG.get("caption_re", CAPTION_RE)
    return bool(cap and re.match(cap, t, re.I)) or len(re.findall(r"\b[^\W\d_][^\W\d_A-Z]{2,}\b", t)) >= 6


def trim_band(pno, a, c):
    """A figure band drawn generously often takes a caption or a paragraph with it. Text lines above or
    below the band's graphics, or between two pictures stacked in one band, that hold a caption or
    running text are cut out of the band so they flow as text (short labels stay in the picture)."""
    page = doc[pno - 1]
    rs = graphic_rects(page, a, c)
    if not rs:
        return [[a, c]]
    lines = band_lines(page, a, c)
    gy0, gy1 = min(r.y0 for r in rs), max(r.y1 for r in rs)
    cap = CFG.get("caption_re", CAPTION_RE)
    # a line's box may touch the picture's edge; a caption may overlap a picture's white margin
    slack = lambda l: max(1, (1.0 if cap and re.match(cap, l[4], re.I) else 0.8) * (l[3] - l[1]))
    above = [l for l in lines if l[3] <= gy0 + slack(l)]
    below = [l for l in lines if l[1] >= gy1 - slack(l)]
    if any(texty(l[4]) for l in above):
        last = max(l[3] for l in above if texty(l[4]))
        a = max(a, min([l[1] for l in above if l[1] > last] + [gy0]) - 2, last + 0.5)
    if any(texty(l[4]) for l in below):
        first = min(l[1] for l in below if texty(l[4]))
        c = min(c, max([l[3] for l in below if l[3] < first] + [gy1]) + 2, first - 0.5)
    # a caption between two pictures: rows of text no graphic reaches, with graphics above and below
    free = lambda l: not any(r.y0 < l[3] - 1 and r.y1 > l[1] + 1 for r in rs)
    gaps, run = [], []
    for l in lines:
        if gy0 < l[1] and l[3] < gy1 and free(l):
            if run and l[1] - run[-1][3] > 8:
                gaps.append(run)
                run = []
            run.append(l)
        elif run and not (l[1] < run[-1][3] + 1):
            gaps.append(run)
            run = []
    if run:
        gaps.append(run)
    out, top = [], a
    for g in gaps:
        if not any(texty(l[4]) for l in g):
            continue
        g0, g1 = min(l[1] for l in g), max(l[3] for l in g)
        if any(r.y1 <= g0 + 1 and r.y1 > top for r in rs) and any(r.y0 >= g1 - 1 for r in rs):
            out.append([top, g0 - 0.5])
            top = g1 + 0.5
    out.append([top, c])
    return [[round(x, 1), round(y, 1)] for x, y in out]


def figure_bands(pno):
    """The page's picture bands: the config's figures (trimmed of the captions and text they took in
    above or below their graphics) plus the display formulas found."""
    key = (id(doc), pno)
    if key not in _TRIM:
        bands = CFG["figures"].get(pno, [])
        if CFG.get("trim_figures", True):
            bands = [t for b in bands for t in trim_band(pno, b[0], b[1])]
        _TRIM[key] = [b for b in bands if b[1] - b[0] > 4]
    return _TRIM[key] + math_bands(pno)


def render_figure(page, y0, y1):
    # crop horizontally to what is actually drawn inside the band
    xs = []
    flowed = []   # text lines that go to the text stream: blanked where the crop takes them in
    g = band_graphics(page, y0, y1)
    for b in page_dict(page)["blocks"]:
        for l in b.get("lines", []):
            cy = (l["bbox"][1] + l["bbox"][3]) / 2
            bw, bh = l["bbox"][2] - l["bbox"][0], l["bbox"][3] - l["bbox"][1]
            txt = raw_text("".join(s["text"] for s in l["spans"])).strip()
            short = len(re.sub(r"\s", "", txt)) <= 4
            if txt and abs(l["dir"][0]) > 0.5 and not y0 <= cy <= y1:
                flowed.append(pymupdf.Rect(l["bbox"]))
            if g and clear_of(page, y0, y1, *l["bbox"], "".join(s["text"] for s in l["spans"])) \
                    and not (bh > 3 * bw and bh > 30) and not short:
                if txt and y0 <= cy <= y1:
                    flowed.append(pymupdf.Rect(l["bbox"]))
                continue   # text beside the picture stays in the text stream (sideways captions don't)
            if y0 <= cy <= y1 and raw_text("".join(s["text"] for s in l["spans"])).strip():
                xs += [l["bbox"][0], l["bbox"][2]]
    for r in [dr["rect"] for dr in page.get_drawings()] + [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]:
        if r.y1 >= y0 and r.y0 <= y1 and (g is None or (r.x1 > g[0] - 6 and r.x0 < g[1] + 6)):
            xs += [r.x0, r.x1]
    x0 = max(0, min(xs) - 8) if xs else 80
    x1 = min(page.rect.width, max(xs) + 8) if xs else page.rect.width - 80
    clip = pymupdf.Rect(x0, y0, x1, y1)
    gray = CFG.get("figure_gray", True)
    # a landscape figure set sideways (its text runs up or down the page) is turned upright
    up = down = flat = 0
    for b in page_dict(page)["blocks"]:
        for l in b.get("lines", []):
            n = len(re.sub(r"\s", "", "".join(s["text"] for s in l["spans"])))
            if not clip.intersects(pymupdf.Rect(l["bbox"])):
                continue
            dx, dy = l["dir"]
            if abs(dx) > 0.5:
                flat += n
            elif dy < 0:
                up += n
            else:
                down += n
    turn = 0
    if CFG.get("turn_figures", True) and max(up, down) >= 20 and max(up, down) > 2 * flat:
        turn = 90 if up > down else -90
    z = CFG["figure_dpi"] / 72
    pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z).prerotate(turn), clip=clip,
                          colorspace=pymupdf.csGRAY if gray else pymupdf.csRGB)
    if not turn:
        pics = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
        for r in flowed:
            if any(p.contains(r) for p in pics):
                continue   # text set on a photo is part of it
            r = r & clip
            if r.is_empty:
                continue
            ir = pymupdf.IRect(int(r.x0 * z) - 1, int(r.y0 * z) - 1, int(r.x1 * z) + 2, int(r.y1 * z) + 2)
            ir &= pix.irect   # the pixmap keeps the page's coordinates
            if not ir.is_empty:
                pix.set_rect(ir, (255,) * pix.n)
    name = f"fig{len(images) + 1:02d}.png"
    images[name] = pix.tobytes("png")
    return name


def fill(template, cells, joins, group):
    def val(m):
        k = m.group(1)
        if k == "group":
            return esc(group)
        i = int(k)
        parts = cells[i] if i < len(cells) else []
        return esc(joins.get(i, " ").join(parts))
    return re.sub(r"\{(\w+)\}", val, template)


def row_image(page, x0, x1, y0, y1):
    """Crops of the pictures (images, drawings) in one table cell, or None if it has none."""
    rs = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    rs += [d["rect"] for d in page.get_drawings() if d["rect"].height >= 1.5]
    rs = [r for r in rs if x0 - 2 <= (r.x0 + r.x1) / 2 <= x1 + 2 and y0 - 2 <= (r.y0 + r.y1) / 2 <= y1 + 2]
    groups = []   # pictures stacked with a gap between them are cropped one by one
    for r in sorted(rs, key=lambda r: r.y0):
        if groups and r.y0 <= max(g.y1 for g in groups[-1]) + 4:
            groups[-1].append(r)
        else:
            groups.append([r])
    names = []
    gray = CFG.get("figure_gray", True)
    for g in groups:
        clip = pymupdf.Rect(min(r.x0 for r in g) - 3, min(r.y0 for r in g) - 3,
                            max(r.x1 for r in g) + 3, max(r.y1 for r in g) + 3)
        pix = page.get_pixmap(clip=clip, dpi=CFG["figure_dpi"],
                              colorspace=pymupdf.csGRAY if gray else pymupdf.csRGB)
        name = f"fig{len(images) + 1:02d}.png"
        images[name] = pix.tobytes("png")
        names.append(name)
    return names


def render_table(tb, page=None):
    cols = tb["cols"]
    fmt = tb.get("format", "template")
    nearest = tb.get("assign") == "nearest"
    cls = tb.get("class", "li")
    if fmt == "stack":   # each column read top to bottom; the first block of each is its head
        out = [f'<h4 class="sub">{esc(tb["heading"])}</h4>'] if tb.get("heading") else []
        for ci in range(len(cols)):
            right = cols[ci + 1] if ci + 1 < len(cols) else 1e9
            ls = sorted((l for l in tb.get("_lines", []) if cols[ci] - 2 <= l.x0 < right - 2), key=lambda l: l.y0)
            blocks = []
            for l in ls:
                marker = re.match(r"\s*(\d{1,2}\.\s|[–•▪-]\s)", raw_text(l.text)) or bullet_of(l.spans)
                if blocks and not marker and l.y0 - blocks[-1][-1].y1 < 0.5 * (l.y1 - l.y0):
                    blocks[-1].append(l)
                else:
                    blocks.append([l])
            for bi, b in enumerate(blocks):
                txt = join_lines([spans_html(l.spans) for l in b])
                if bi == 0 and tb.get("header", True):
                    out.append(f'<p class="trow">{txt if txt.startswith("<b>") else f"<b>{txt}</b>"}</p>')
                else:
                    out.append(f'<p class="{cls}">{txt}</p>')
        return "\n".join(out)
    rows = []      # each: {"y": center, "cells": [list of str per col]}
    groups = []    # (y0, y1, text)
    vis, row0 = [], None   # visual rows: lines whose tops are within 2.5pt, then left to right
    for ln in sorted(tb.get("_lines", []), key=lambda l: l.y0):
        if row0 is None or ln.y0 - row0 > 2.5:
            row0 = ln.y0
        vis.append((row0, ln.x0, ln))
    for _, _, ln in sorted(vis, key=lambda v: (v[0], v[1])):
        t = fix_ligatures(clean(ln.text)).strip()
        if not t:
            continue
        c = max(i for i, x in enumerate(cols) if ln.x0 >= x - 2)
        if tb.get("group") is not None and c == tb["group"]:
            groups.append((ln.y0, ln.y1, t))
            continue
        if nearest:
            rows.append({"y": (ln.y0 + ln.y1) / 2, "c": c, "t": t, "key": c == tb["key"]})
            continue
        kj = tb.get("key_join")   # a key line this close under the last key line continues its cell
        if c == tb.get("key", 0) and rows and kj is not None and rows[-1].get("kbot") is not None \
                and ln.y0 - rows[-1]["kbot"] < kj:
            rows[-1]["kbot"] = ln.y1
        elif c == tb.get("key", 0) or not rows:
            rows.append({"y": (ln.y0 + ln.y1) / 2, "top": ln.y0, "cells": [[] for _ in cols],
                         "kbot": ln.y1 if c == tb.get("key", 0) else None})
        rows[-1]["cells"][c].append(t)
    if nearest:   # attach each cell to the nearest key-column line
        keys = [r for r in rows if r["key"]]
        for k in keys:
            k["cells"] = [[] for _ in cols]
        for r in sorted(rows, key=lambda r: r["y"]):
            k = min(keys, key=lambda k: abs(k["y"] - r["y"]))
            k["cells"][r["c"]].append(r["t"])
        rows = keys
    for r in rows:
        inside = [g for g in groups if g[0] - 3 <= r["y"] <= g[1] + 3]
        above = [g for g in groups if g[0] <= r["y"] + 3]
        g = inside[0] if inside else (above[-1] if above else None)
        r["group"] = g[2] if g else ""
    out = []
    if tb.get("heading"):
        out.append(f'<h4 class="sub">{esc(tb["heading"])}</h4>')
    if fmt == "columns":   # first row holds the column heads; one paragraph per column
        heads = rows[0]["cells"]
        for ci in range(len(cols)):
            sep = tb.get("sep", ", ")
            vals = [sep.join(r["cells"][ci]) for r in rows[1:] if r["cells"][ci]]
            txt = sep.join(vals)
            if sep == " ":   # running text: rejoin words hyphenated across lines
                txt = re.sub(r"(\w)- (\w)", r"\1\2", txt)
            out.append(f'<p class="{cls}"><b>{esc(" ".join(heads[ci]))}:</b> {esc(txt)}</p>')
        return "\n".join(out)
    if tb.get("group_heading") == "first" and groups:
        out.append(f'<p class="{tb.get("group_class", "trow")}"><b>{esc(groups[0][2])}</b></p>')
    joins = {int(k): v for k, v in (tb.get("join") or {}).items()}
    last_group = None
    for r in rows:
        if tb.get("group_heading") == "each" and r["group"] and r["group"] != last_group:
            out.append(f'<p class="{tb.get("group_class", "trow")}"><b>{esc(r["group"])}</b></p>')
        last_group = r["group"]
        cells = [" ".join(x) for x in r["cells"]]
        if fmt == "chain" and tb.get("header") and r is rows[0]:
            out.append(f'<p class="{cls}"><b>{" → ".join(esc(c) for c in cells)}</b></p>')
        elif fmt == "chain":
            arrow = ' <span class="bul">→</span> '
            out.append(f'<p class="{cls}">{arrow.join(esc(c) for c in cells)}</p>')
        elif fmt == "bullets":
            for c in cells:
                if c:
                    out.append(f'<p class="{cls}"><span class="bul">•</span> {esc(c)}</p>')
        else:
            tpl = tb.get("template") or " ".join("{%d}" % i for i in range(len(cols)))
            out.append(f'<p class="{cls}">{fill(tpl, r["cells"], joins, r["group"])}</p>')
        ic = tb.get("image_col")   # a column of pictures (music, icons): each row's crop follows it
        if ic is not None and page is not None and "top" in r:
            i = rows.index(r)
            y1 = rows[i + 1]["top"] - 1 if i + 1 < len(rows) else tb["y"][1]
            x1 = cols[ic + 1] if ic + 1 < len(cols) else page.rect.width
            for name in row_image(page, cols[ic], x1, r["top"] - 6, y1) or []:
                out.append(f'<div class="fig"><img src="images/{name}" alt="figure"/></div>')
    return "\n".join(out)


def unshift(t, sh):
    """Text of a span whose font encodes glyphs at a fixed code offset (a broken subset)."""
    extra = sh.get("map") or {}
    out = []
    for c in t:
        if c == " ":
            out.append(c)
        elif c in extra:
            out.append(extra[c])
        elif 0x03 <= ord(c) <= 0x7F - sh["offset"]:
            out.append(chr(ord(c) + sh["offset"]))
        else:
            out.append(c)
    return "".join(out)


def looks_shifted(t, sh):
    """Mostly capitals/odd symbols that decode to mostly lower case: an encoded span."""
    extra = sh.get("map") or {}
    if "\x03" in t:
        return True    # the broken subsets encode the space as \x03: real text never holds it
    if re.search(r"[ÇĞİÖŞÜ]", t):
        return False   # real upper-case accented letters: plain text
    d = unshift(t, sh)
    core = t.replace(" ", "")
    vowels = sum(c in "AEIOUÖÜİ" for c in d)
    if len(core) >= 4 and re.search(r"[$%<>,;=&/]", core) or any(c in extra and not c.isalpha() for c in core):
        # a heading in encoded capitals: digits and punctuation that decode to upper-case letters
        dl = [c for c in d.replace(" ", "")]
        if len(core) >= 4 and sum(c.isalpha() for c in dl) / len(dl) >= 0.75 \
                and sum(c.isupper() for c in dl if c.isalpha()) / max(1, sum(c.isalpha() for c in dl)) >= 0.8 \
                and sum(c.isalpha() for c in core) / len(core) < 0.5 and vowels >= 0.3 * len(dl):
            return True
    if 2 <= len(core) < 4 and (any(c in extra for c in core) or re.search(r"[$%&]", core)):
        dl = d.replace(" ", "")   # a short cell in encoded capitals ("ù$" = "ŞA") in a syllable grid
        if dl.isalpha() and dl.isupper():
            return True
    letters = [c for c in t if c.isalpha() or c in extra]
    if len(letters) < 2:
        return False
    odd = sum(c.isupper() or (c in extra and not c.islower()) for c in letters) / len(letters)
    dec = re.sub(r"[\s.,:;!?()'’‘“”\"«»\-]", "", unshift(t, sh))
    if dec and sum(c.isalpha() for c in dec) / len(dec) < 0.85:
        return False   # decodes to symbols (a real capitalised word: A, B, C shift to ^ _ `)
    d = [c for c in unshift(t, sh) if c.isalpha()]
    return odd >= 0.5 and d and sum(c.islower() for c in d) / len(d) >= 0.6


CUT = None   # verify collects the lines dropped as running heads/folios here


def same_row(a, b):
    return abs(a.y0 - b.y0) < 3 or abs(a.base - b.base) < 1


def reading_sorted(lines):
    """Top to bottom, left to right; a smaller font on the same baseline sorts with its row."""
    lines = sorted(lines, key=lambda l: (round(l.y0), l.x0))
    for k in range(1, len(lines)):
        j = k
        while j > 0 and abs(lines[j].base - lines[j - 1].base) < 1 and lines[j].x0 < lines[j - 1].x0:
            lines[j], lines[j - 1] = lines[j - 1], lines[j]
            j -= 1
    return lines


_EDGE = {}


def one_off_margin_text(pno, t):
    """A sentence past the top/bottom margin that no other page repeats there is text (a series
    note on a front-matter page), not a running head or folio."""
    if len(re.findall(r"[^\W\d_]{3,}", t)) < 6 or re.fullmatch(r"[\divxlc\s.|•–-]+", t, re.I):
        return False
    key = id(doc)
    if key not in _EDGE:
        cnt = Counter()
        for p in range(1, len(doc) + 1):
            t_, b_ = lay(p, "top"), lay(p, "bottom")
            seen = set()
            for b in page_dict(doc[p - 1])["blocks"]:
                for l in b.get("lines", []):
                    y = l["bbox"][1]
                    if y < t_ or y > b_:
                        seen.add(re.sub(r"\d+", "#", raw_text("".join(s["text"] for s in l["spans"])).strip().lower()))
            cnt.update(seen)
        _EDGE[key] = cnt
    return _EDGE[key][re.sub(r"\d+", "#", t.lower())] <= 1


def margin_caption(pno, ln):
    """A figure caption printed just past the top/bottom margin, against a picture: it belongs
    to the picture, not to the running heads and folios."""
    cap_re = CFG.get("caption_re", CAPTION_RE)
    if not cap_re or not re.match(cap_re, raw_text(ln.text).strip(), re.I):
        return False
    return any(-3 <= ln.y0 - c <= 20 or -3 <= a - ln.y1 <= 20 for a, c in figure_bands(pno))


def upright_sideways(lines):
    """Text set sideways (a caption turned 90° beside its picture) comes out of the PDF as tall,
    thin lines, sometimes one per word. Put each turned block back into reading order: rows
    of words joined into lines, stacked top to bottom inside the block's own area."""
    side = [l for l in lines if abs(getattr(l, "dir", (1, 0))[0]) < 0.5]
    if not side:
        return lines
    blocks = []   # touching sideways lines form one block
    for l in sorted(side, key=lambda l: l.x0):
        for b in blocks:
            if any(l.x0 < o.x1 + 4 and l.x1 > o.x0 - 4 and l.y0 < o.y1 + 4 and l.y1 > o.y0 - 4 for o in b):
                b.append(l)
                break
        else:
            blocks.append([l])
    out = [l for l in lines if l not in side]
    for b in blocks:
        cy = (min(l.y0 for l in b) + max(l.y1 for l in b)) / 2
        if any(a <= cy <= c for a, c in figure_bands(b[0].page)):
            out += b   # labels inside a picture stay with the picture (in_band keeps tall lines)
            continue
        by0, by1 = min(l.y0 for l in b), max(l.y1 for l in b)
        if any(o is not b and any(l.y0 < by1 and l.y1 > by0 for l in o) for o in blocks):
            out += b   # a row of turned column heads over a table: read as before, column by column
            continue
        up = b[0].dir[1] < 0   # turned counter-clockwise: read bottom to top, first row leftmost
        rows = []
        for l in sorted(b, key=lambda l: (l.x0 + l.x1) / 2, reverse=not up):
            r = rows[-1] if rows else None
            if r and min(l.x1, r[0].x1) - max(l.x0, r[0].x0) > 0.5 * min(l.x1 - l.x0, r[0].x1 - r[0].x0):
                r.append(l)
            else:
                rows.append([l])
        x0, x1 = min(l.x0 for l in b), max(l.x1 for l in b)   # same area: pictures still hold it
        y0, y1 = min(l.y0 for l in b), max(l.y1 for l in b)
        h = (y1 - y0) / len(rows)
        for i, r in enumerate(rows):
            r.sort(key=lambda l: -l.y1 if up else l.y0)
            spans = []
            for l in r:
                for sp in l.spans:
                    sp = {k: v for k, v in sp.items() if k != "origin"}
                    if spans and not spans[-1]["text"].endswith((" ", "\u2002")) and not sp["text"].startswith(" "):
                        sp["text"] = " " + sp["text"]
                    spans.append(sp)
            n = Line(r[0].page, (x0, y0 + i * h, x1, y0 + (i + 1) * h), spans)
            n.dir = (1, 0)
            out.append(n)
    return out


def page_lines(pno):
    """All text lines of a page that are not running heads/folios: (Line, center y)."""
    page = doc[pno - 1]
    top, bottom = lay(pno, "top"), lay(pno, "bottom")
    out = []
    for b in page_dict(page)["blocks"]:
        if b["type"] != 0:
            continue
        for l in b["lines"]:
            spans = [s for s in l["spans"] if s["text"]]
            if not spans:
                continue
            for sp in spans:   # ZapfDingbats with ASCII codes ("n" = a square): a symbol font
                if "Dingbats" in sp["font"] and sp["text"].isascii():
                    sp["font"] = "Wingdings-Zapf"
            cm = CFG.get("char_map")
            if cm:
                for sp in spans:
                    sp["text"] = "".join(cm.get(c, c) for c in sp["text"])
            gm = CFG.get("glyph_map")
            if gm:
                for sp in spans:
                    raw = sp["text"].replace(" ", "")
                    gl = [c for c in raw if ord(c) >= 0x100 or ord(c) < 0x20]
                    if re.search(gm["font"], sp["font"]) and raw and len(gl) >= 0.4 * len(raw):
                        sp["text"] = "".join(gm["map"].get(ord(c), c) for c in sp["text"])
            sh = CFG.get("shifted_text")
            if sh:
                for sp in spans:
                    if looks_shifted(sp["text"], sh):
                        sp["text"] = unshift(sp["text"], sh)
            ln = Line(pno, l["bbox"], spans)
            ln.dir = l["dir"]
            if not raw_text(ln.text).strip():
                continue
            if abs(l["dir"][0]) < 0.5 and classify(ln) == "skip":
                continue   # a sideways running head: its tall box would swallow the lines beside it
            fm = CFG["layout"].get("furniture")
            if isinstance(fm, dict):   # separate patterns for the top and bottom margins
                fm = fm.get("top" if ln.y0 < top else "bottom")
            if (ln.y0 < top or ln.y0 > bottom) and (       # running heads, folios
                    not fm or re.search(fm, raw_text(ln.text).strip())) and (
                    not fm or classify(ln) not in ("chapter-title", "chapter-number")) \
                    and not one_off_margin_text(pno, raw_text(ln.text).strip()) \
                    and not margin_caption(pno, ln):
                if CUT is not None and not in_band(pno, ln.x0, ln.y0, ln.x1, ln.y1, figure_bands(pno), ln.text):
                    CUT.append((pno, raw_text(ln.text).strip()))   # (text inside a picture is not lost)
                continue
            out.append(ln)
    out = upright_sideways(out)
    # notes, quotes and captions set in a column of their own beside the body: read them as
    # pull text (after the paragraph they sit next to), not interleaved line by line
    if CFG.get("side_notes", True):
        roles = {id(l): classify(l) for l in out}
        bodyl = [l for l in out if roles[id(l)] == "body"]
        for l in out:
            if roles[id(l)] not in ("alt", "small", "tiny"):
                continue
            near = [o for o in bodyl if o.y0 < l.y1 + 6 and o.y1 > l.y0 - 6]
            if len(near) >= 2 and all(o.x1 < l.x0 - 6 or o.x0 > l.x1 + 6 for o in near):
                l.side = True
    # figure and table captions: their own stream, shown once the paragraph they interrupt ends
    cap_re = CFG.get("caption_re", CAPTION_RE)
    if cap_re:
        roles = {id(l): classify(l) for l in out}
        srt = sorted(out, key=lambda l: (l.y0, l.x0))
        bands = figure_bands(pno)
        # a caption set in the body font is still a caption when it sits against a picture
        at_band = lambda l: any(-3 <= l.y0 - c <= 16 or -3 <= a - l.y1 <= 16 for a, c in bands)
        for i, l in enumerate(srt):
            if getattr(l, "caption", False) or not re.match(cap_re, raw_text(l.text).strip(), re.I) or (
                    roles[id(l)] not in ("small", "tiny", "alt", "h4", "label", "pull")
                    and not (roles[id(l)] == "body" and at_band(l))):
                continue
            ms = main_span(l.spans)
            run = [l]
            for o in srt[i + 1:]:
                mo = main_span(o.spans)
                credit = re.match(r"(Source|Credit|Courtesy|Photo|Image)s?\b", raw_text(o.text).strip()) \
                    and roles[id(o)] in ("small", "tiny", "alt", "label") and abs(o.x0 - l.x0) < 40
                label_only = len(run) == 1 and re.fullmatch(cap_re, raw_text(l.text).strip(), re.I)
                if o.y0 - run[-1].y1 > (12 if credit or label_only else 6):
                    break
                if credit or (mo and ms and mo["size"] == ms["size"] and -40 < o.x0 - l.x0 < 60   # hanging indent
                              and roles[id(o)] == roles[id(l)] and o.y0 > run[-1].y0 + 2):
                    run.append(o)
            for o in run:
                o.side = True
                o.caption = True
                o.caprun = id(l)
    # side heads set in the left margin: a scan's text layer often puts them a few points
    # below the first line of their section. Lift each run of them to the earliest body
    # line it overlaps, so they open the section instead of interrupting it.
    hd = [l for l in out if classify(l) in ("h2", "h3", "h4")]
    heads = sorted([h for h in hd if any(o.x0 > h.x1 + 8 and o.y0 < h.y1 and o.y1 > h.y0
                                         and o not in hd for o in out)], key=lambda l: l.y0)
    body = [l for l in out if heads and l.x0 > min(h.x1 for h in heads) + 8 and l not in hd]
    runs = []
    for h in heads:
        if runs and h.y0 - runs[-1][-1].y1 < 6:
            runs[-1].append(h)
        else:
            runs.append([h])
    for run in runs:
        h = run[0]
        ov = [l.y0 for l in body if l.y0 < h.y1 - 1 and l.y1 > h.y0 + 1 and l.y0 < h.y0]
        if ov:
            # one head, one line: "Example" over "Resolved" reads "Example Resolved"
            for x in run[1:]:
                h.spans = h.spans + [dict(x.spans[0], text=" ")] + x.spans
                h.x1 = max(h.x1, x.x1)
                out.remove(x)
            d = h.y0 - min(ov) + 0.5
            h.y0 -= d
            h.y1 = h.y0 + (run[0].y1 - run[0].y0 if len(run) == 1 else 12)
    return out


def column_gutter(pno):
    """x of the gutter on a two-column page (config `columns: {"12-40": 306}`), else None."""
    for spec, x in (CFG.get("columns") or {}).items():
        if pno in parse_pages(str(spec), len(doc)):
            return x
    return None


def column_flow(lines, gutter, left):
    """Lay a two-column page out as one column: in each band between full-width lines, the right
    column's lines move under the left column's, and everything below moves down to make room.
    Paragraph, indent and gap logic then read the page as if it were set in one column."""
    def move(l, dx, dy):
        l.x0, l.x1, l.y0, l.y1, l.base = l.x0 + dx, l.x1 + dx, l.y0 + dy, l.y1 + dy, l.base + dy
    spanning = sorted((l for l in lines if l.x0 < gutter - 10 and l.x1 > gutter + 10), key=lambda l: l.y0)
    edges = [-1e9] + [l.y0 for l in spanning] + [1e9]
    opener = {round(l.y0, 3): l for l in spanning}
    shift = 0.0
    for a, b in zip(edges, edges[1:]):
        band = [l for l in lines if l not in spanning and a <= l.y0 < b]
        lcol = [l for l in band if l.x0 < gutter]
        rcol = [l for l in band if l.x0 >= gutter]
        if a in opener or round(a, 3) in opener:
            move(opener[round(a, 3)], 0, shift)
        if not rcol:
            for l in lcol:
                move(l, 0, shift)
            continue
        ra0, ra1 = min(l.y0 for l in rcol), max(l.y1 for l in rcol)
        la1 = max((l.y1 for l in lcol), default=ra0 - 1)
        dy = la1 + 1 - ra0
        rx = min(l.x0 for l in rcol)
        for l in lcol:
            move(l, 0, shift)
        for l in rcol:
            move(l, left - rx, shift + dy)
        shift += ra1 + dy - max(la1, ra1)
    return lines


def page_items(pno, tables):
    """Return a list of items for one page in reading order.

    Items are ('line', Line) or ('fig', name, y0) or ('table', html, y0) or ('pull', [Line...], y0).
    """
    page = doc[pno - 1]
    figs = []   # overlapping bands (one picture split into tiles) render once
    for a, c in sorted(figure_bands(pno)):
        if figs and a <= figs[-1][1] + 2:
            figs[-1][1] = max(figs[-1][1], c)
        else:
            figs.append([a, c])
    lines = []
    for ln in page_lines(pno):
        cy = (ln.y0 + ln.y1) / 2
        if in_band(pno, ln.x0, ln.y0, ln.x1, ln.y1, figure_bands(pno), ln.text):   # each band with its own graphics
            continue
        if any(a <= cy <= b2 for a, b2 in CFG["table_skip"].get(pno, [])):
            continue
        tb = next((t for t in tables.get(pno, []) if t["y"][0] <= cy <= t["y"][1]), None)
        if tb is not None:
            tb.setdefault("_lines", []).append(ln)
            continue
        ln.cls = classify(ln)
        if ln.cls in (None, "skip"):
            continue
        lines.append(ln)

    # short drawn rules immediately left of a text line are fill-in blanks
    blanks = []
    for dr in page.get_drawings():
        r = dr["rect"]
        if r.height < 1.5 and 20 < r.width < 60:
            blanks.append(r)
    wide = [dr["rect"] for dr in page.get_drawings()
            if dr["rect"].height < 1.5 and dr["rect"].width >= 60]
    for ln in lines:
        for r in blanks:
            if ln.y0 <= r.y0 <= ln.y1 + 3 and r.x1 <= ln.x0 + 40 and r.x0 >= ln.x0 - 5:
                ln.prefix = "______ "
                break
        for r in wide:
            # a fill-in line starts after its label; a table rule starts at or before the cell text
            if ln.y0 <= r.y0 <= ln.y1 + 3 and r.x0 >= ln.x1 - 25 and r.x0 > ln.x0 + 5 and not any(
                    o is not ln and abs(o.y0 - ln.y0) < 3 and r.x0 - 2 <= o.x0 <= r.x1 for o in lines) \
                    and not any(abs(w.y0 - r.y0) < 1 and abs(w.x1 - r.x0) < 2 for w in wide):   # cell rules tile
                ln.spans = ln.spans + [{"text": " ________________", "font": "blank",
                                        "size": 10, "flags": 0}]
                ln.blankline = True
                break

    # lines to write on: three or more rules of one length at even steps, with no text on or between them
    bands = figs + [t["y"] for t in tables.get(pno, [])] + CFG["table_skip"].get(pno, [])
    free = sorted((r for r in wide if not any(l.y0 - 4 <= r.y0 <= l.y1 + 4 for l in lines)
                   and not any(a - 3 <= r.y0 <= b2 + 3 for a, b2 in bands)),   # table and figure rules
                  key=lambda r: r.y0)
    write_groups, run = [], []
    for r in free + [None]:
        if r is not None and run and abs(r.width - run[0].width) < 3 and abs(r.x0 - run[0].x0) < 3 and (
                len(run) < 2 or abs((r.y0 - run[-1].y0) - (run[1].y0 - run[0].y0)) < 0.15 * (run[1].y0 - run[0].y0)) \
                and not any(run[-1].y0 < l.y0 < r.y0 for l in lines):
            run.append(r)
            continue
        if len(run) >= 3:
            write_groups.append(run)
        run = [r] if r is not None else []

    # a bullet glyph set as its own (smaller, offset) line belongs to the text line beside it
    for ln in list(lines):
        if len(raw_text(ln.text).strip()) == 1 and bullet_of(ln.spans):
            tgt = [o for o in lines if o is not ln and o.y0 < ln.y1 and o.y1 > ln.y0
                   and -8 <= o.x0 - ln.x0 and o.x0 - ln.x1 < 25 and len(raw_text(o.text).strip()) > 1]
            if tgt:
                t = min(tgt, key=lambda o: o.x0)
                if not bullet_of(t.spans):
                    t.spans = ln.spans + [dict(ln.spans[-1], text=" ")] + t.spans
                    t.x0 = min(t.x0, ln.x0)
                lines.remove(ln)
    gutter = column_gutter(pno)
    if gutter:
        column_flow(lines, gutter, lay(pno, "left"))
    # merge fragments sharing a baseline (same class) into a single line
    for ln in lines:   # inline code on a prose baseline is part of that prose, not a listing
        if ln.cls == "code":
            mate = next((o for o in lines if o is not ln and o.cls not in ("code", "pull", None)
                         and abs(o.base - ln.base) < 1 and (o.x1 < ln.x0 + 2 or o.x0 > ln.x1 - 2)), None)
            if mate is not None:
                ln.cls = mate.cls
    lines = reading_sorted(lines)
    merged = []
    for ln in lines:
        if merged and ln.cls == merged[-1].cls and same_row(ln, merged[-1]) \
                and ln.cls not in ("pull",) and ln.x0 > merged[-1].x0:
            m = merged[-1]
            if ln.x0 - m.x1 > 6 and not hasattr(m, "hang"):
                m.hang = ln.x0          # text after a run-in label / marker starts here
            m.spans = m.spans + [{"text": " ", "font": m.spans[-1]["font"], "size": 10}] + ln.spans
            m.x1 = max(m.x1, ln.x1)
            continue
        merged.append(ln)
    lines = merged
    # pull-quote fragments on one baseline with a word-sized gap (a run-in label and its text)
    for ln in sorted([l for l in lines if l.cls == "pull"], key=lambda l: l.x0, reverse=True):
        left_of = next((o for o in lines if o is not ln and o.cls == "pull" and abs(o.y0 - ln.y0) < 3
                        and 0 <= ln.x0 - o.x1 < 15), None)
        if left_of is not None:
            left_of.spans = left_of.spans + [{"text": " ", "font": left_of.spans[-1]["font"],
                                              "size": 10}] + ln.spans
            left_of.x1 = max(left_of.x1, ln.x1)
            lines.remove(ln)

    # small "PAGE 12" labels in endnotes: glue onto the note they sit beside
    keep = []
    label_re = CFG.get("page_label")
    for ln in lines:
        if label_re and re.match(label_re, raw_text(ln.text).strip()) and ln.spans[0]["size"] < 9:
            tgt = next((o for o in lines if o is not ln and abs(o.y0 - ln.y0) < 4 and o.x0 > ln.x1), None)
            if tgt is not None:
                lab = raw_text(ln.text).strip()
                tgt.spans = [{"text": lab + " ", "font": "label", "size": 10, "flags": 0,
                              "pagelabel": True}] + tgt.spans
                continue
        keep.append(ln)
    lines = keep

    for l in lines:   # right edge of a full line of this class on this page
        # (same column: a wider caption or box elsewhere on the page doesn't count)
        l.fullx = max(o.x1 for o in lines if o.cls == l.cls and abs(o.x0 - l.x0) < 40)
    pulls = [l for l in lines if l.cls == "pull"]
    body = [l for l in lines if l.cls != "pull"]
    for l in body:   # text wrapped around a pull quote sitting to its left
        l.wrapleft = any(pq.x1 < l.x0 and pq.y0 - 25 < l.y1 and pq.y1 + 25 > l.y0 for pq in pulls)

    items = [("line", l) for l in body]
    for a, b2 in figs:
        items.append(("fig", render_figure(page, a, b2), a, b2))
    for tb in tables.get(pno, []):
        items.append(("table", render_table(tb, page), tb["y"][0]))
    for g in write_groups:
        items.append(("write", len(g), g[0].y0))
    # group pull-quote lines into boxes
    groups = []
    for l in sorted(pulls, key=lambda l: l.y0):
        pv = groups[-1][-1] if groups else None
        cr, pcr = getattr(l, "caprun", None), getattr(pv, "caprun", None)
        if pv and ((cr is not None and cr == pcr) or (cr is None and pcr is None and l.y0 - pv.y1 < 6
                                                       and (abs(l.x0 - pv.x0) < 30   # or centred alike
                                                            or abs(l.x0 + l.x1 - pv.x0 - pv.x1) < 12))):
            groups[-1].append(l)
        else:
            groups.append([l])
    for g in groups:
        items.append(("pull", g, g[0].y0))

    def key(it):
        if it[0] == "line":
            return (it[1].y0, 0)
        return (it[2], 1)
    items.sort(key=key)
    return items


# ==================================================================== assembly
POPUP_NOTES = False   # footnotes: popup in the config; set when the config loads


def spans_html(spans, invert_italic=False):
    out = []
    for s in spans:
        if s["font"].startswith("Symbol"):
            t = clean(symbol_text(s["text"]))
            if not t.strip():
                continue
        elif s["font"].startswith(SYMBOL_FONTS):
            continue
        else:
            t = clean(s["text"])
        if not t:
            continue
        e = esc(t)
        if s.get("pagelabel"):
            out.append(f'<span class="pg">{esc(t.strip())}</span> ')
            continue
        it, bd = is_italic(s), is_bold(s)
        if is_mono(s) and t.strip():
            lead, core, trail = re.match(r"(\s*)(.*?)(\s*)$", e, re.S).groups()
            out.append(f"{lead}<code>{core}</code>{trail}")
            continue
        if invert_italic:
            it = not it
            if not t.strip():
                it = False
        if s.get("flags", 0) & 1 and POPUP_NOTES and re.fullmatch(r"\s*[0-9*†‡§]{1,3}\s*", t):
            lead, core, trail = re.match(r"(\s*)(.*?)(\s*)$", e, re.S).groups()
            out.append(f"{lead}<sup>{core}</sup>{trail}")   # a raised note marker, linked later
            continue
        if (bd or it) and t.strip():   # spaces stay outside the tags, so line joins can collapse them
            lead, core, trail = re.match(r"(\s*)(.*?)(\s*)$", e, re.S).groups()
            if bd:
                core = f"<b>{core}</b>"
            if it:
                core = f"<i>{core}</i>"
            e = lead + core + trail
        out.append(e)
    h = "".join(out)
    h = re.sub(r"</i>(\s*)<i>", r"\1", h)
    h = re.sub(r"</b>(\s*)<b>", r"\1", h)
    h = re.sub(r"</code>(\s*)<code>", r"\1", h)
    return h


def join_lines(parts):
    """parts: list of html strings, one per visual line."""
    text = ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if not text:
            text = p
            continue
        plain_end = re.sub(r"<[^>]+>", "", text)
        if re.search(r"\w-</code>$", text) and re.match(r"<code>\w", p):
            text = text[:-len("-</code>")] + p[len("<code>"):]   # a soft break inside inline code
            continue
        if plain_end.endswith("-") and not plain_end.endswith("--"):
            m1 = re.search(rf"({LET}+(?:-{LET}+)*)-$", plain_end)
            m2 = re.match(rf"(?:<[^>]+>)*({LET}+)", p)
            if m1 and m2:
                left, right = m1.group(1), m2.group(1)
                last = left.split("-")[-1]
                hyph = (left + "-" + right).lower()
                capjoin = right[0].isupper() and last[-1:].islower() and BOOK_WORDS.get((last + right).lower(), 0) >= 2
                if hyph in HYPHENATED or (right[0].isupper() and not capjoin) or (
                        "-" in left and not (known(last + right) and not known(last))) or (
                        not known(last + right) and known(last) and known(right)):
                    text = text + p           # keep the real hyphen
                else:
                    text = re.sub(r"-((?:</[ib]>)*)$", r"\1", text) + p
                continue
            text = text + p
            continue
        if plain_end.endswith(("—", "–", "/")):
            text = text + p
        else:
            text = text + " " + p
    text = re.sub(r"</(i|b|code)><\1>", "", text)   # a word rejoined across a line break
    text = re.sub(r"</(i|b)>(\s+)<\1>", r"\2", text)   # one styled run across lines
    text = re.sub(r'</(i|b|code)>(<span id="p\d+"></span>)<\1>', r"\2", text)   # ...across a page break
    text = re.sub(rf'({LET}+)(<span id="p\d+"></span>)(?={LET})', r"\2\1", text)   # page anchor before the word
    return fix_ligatures(re.sub(r"\s{2,}", " ", text))


def unwrap_bold(txt):
    """Drop <b> that covers the whole text (italic and code inside it stay)."""
    m = re.match(r'((?:<span id="p\d+"></span>\s*)*)(.*)$', txt.strip(), re.S)
    return re.sub(r"</span>\s+", "</span>", m.group(1)) + _unwrap_bold(m.group(2))


def _unwrap_bold(t):
    while True:
        m = re.fullmatch(r"<b>(.*)</b>", t, re.S)
        if m and "<b>" not in m.group(1) and "</b>" not in m.group(1):
            t = m.group(1)
            continue
        m = re.fullmatch(r"<i><b>(.*)</b></i>", t, re.S)
        if m and "<b>" not in m.group(1):
            t = f"<i>{m.group(1)}</i>"
            continue
        return t


def render_code(lines):
    """A code listing: one <pre>, line breaks kept, indentation rebuilt from x positions."""
    size = statistics.median(max(s["size"] for s in l.spans) for l in lines)
    cw = 0.6 * size                    # advance of a typical monospace glyph
    x0 = min(l.x0 for l in lines)
    out = []
    for k, l in enumerate(lines):
        prev = lines[k - 1] if k else None
        if prev is not None and prev.page == l.page and l.y0 - prev.y1 > 0.6 * l.h:
            out.append("")             # a blank line in the listing
        text = PRIVATE_RE.sub("", "".join(s["text"] for s in l.spans)).rstrip()
        mark = f'<span id="p{l.anchor}"></span>' if getattr(l, "anchor", None) else ""
        out.append(mark + " " * max(0, round((l.x0 - x0) / cw)) + esc(text))
    return '<pre class="code">' + "\n".join(out) + "</pre>"


class Builder:
    def __init__(self, outline_starts):
        self.chapters = []   # dicts: id, title, number, blocks
        self.cur = None
        self.para = None     # dict cls, lines(list of Line), extra
        self.pending_pulls = []
        self.pending_figs = []   # figures that fell mid-sentence, shown after their paragraph
        self.exercises = []  # (chapter idx, anchor, kind, title)
        self.pending_label = None
        self.ex_counter = 0
        self.pending_feet = []   # footnotes held until the paragraph they interrupt has ended
        self.in_feet = False
        self.outline_starts = outline_starts   # page -> [titles] when chapters come from the outline
        self.aside_off = None    # open note box: x offset of its label from the page's left edge
        prac = CFG.get("practices") or {}
        self.practice_labels = set(prac.get("labels") or [])
        self.new_chapter(CFG["front_matter"]["title"], None, "front")

    def new_chapter(self, title, number, cid=None):
        title = re.sub(r"\s+", " ", html.unescape(title)).strip()
        # footnotes held from the page that opens this chapter belong to the new chapter
        here = [f for f in self.pending_feet if f[0] == getattr(self, "cur_pno", None)]
        self.pending_feet = [f for f in self.pending_feet if f not in here]
        self.close_para()
        self.close_aside()
        self.pending_feet += here
        cid = cid or f"ch{len(self.chapters):02d}"
        self.cur = {"id": cid, "title": title, "number": number, "blocks": []}
        self.chapters.append(self.cur)

    def emit(self, h):
        self.cur["blocks"].append(h)

    def close_aside(self):
        if self.aside_off is not None:
            self.close_para()
            self.aside_off = None
            self.emit("</aside>")

    def close_para(self, final=False):
        p = self.para
        self.para = None
        if p:
            self.render_para(p)
        for f in self.pending_figs:
            self.emit(f)
        self.pending_figs = []
        for g in self.pending_pulls:
            cap = getattr(g[0], "caption", False)
            txt = join_lines([spans_html(l.spans, invert_italic=not cap) for l in g])
            self.emit(f'<p class="pull{" cap" if cap else ""}">{txt}</p>')
        self.pending_pulls = []
        # notes from the page being read wait for a paragraph to end: a chapter title or a
        # heading closing nothing would put them above the paragraph that calls them
        if self.pending_feet and not self.in_feet and (
                (p and p["cls"] not in ("h2", "h3", "h4", "label", "chapter-title", "chapter-number"))
                or final or any(f[0] != getattr(self, "cur_pno", None) for f in self.pending_feet)):
            feet, self.pending_feet = self.pending_feet, []
            self.in_feet = True
            for pno, items in feet:
                self.feed_page(pno, items)
            self.close_para()
            self.in_feet = False

    def render_para(self, p):
        cls = p["cls"]
        lines = p["lines"]
        if cls == "code":
            self.emit(render_code(lines))
            return
        parts = []
        for i, l in enumerate(lines):
            h = spans_html(l.spans, invert_italic=(cls == "story"))
            if i == 0:
                h = l.prefix + h
                if p.get("dropcap"):
                    h = esc(p["dropcap"]) + h.lstrip()
            if getattr(l, "anchor", None):   # before a drop cap, so the first word stays whole
                h = f'<span id="p{l.anchor}"></span>' + h.lstrip()
            parts.append(h)
        txt = join_lines(parts)
        if not re.sub(r"<[^>]+>", "", txt).strip():
            return
        bullet = p.get("bullet")
        if bullet:
            txt = re.sub(r"^(\s*(?:<[^>]+>)*)\s*[•▪●■◆❑❒✓✔➢➤►]\s*", r"\1", txt)
        if cls == "chapter-title":
            return  # handled in new_chapter
        bold = ""
        if cls in ("h2", "h3", "h4", "label", "practice-title"):
            plain_txt = unwrap_bold(txt)   # whole-heading <b> becomes a class, not a tag
            if plain_txt != txt.strip():   # kept as a class, so it survives the heading close-up
                bold = " b"
            txt = plain_txt
        if cls == "h2":
            self.emit(f'<h2 class="b">{txt}</h2>' if bold else f"<h2>{txt}</h2>")
        elif cls == "h3":
            self.emit(f'<h3 class="b">{txt}</h3>' if bold else f"<h3>{txt}</h3>")
        elif cls == "h4":
            self.emit(f'<h4 class="{"exh" if p.get("ex") else "sub"}{bold}">{txt}</h4>')
        elif cls == "label":
            plain = re.sub(r"<[^>]+>", "", txt).strip()
            if plain in self.practice_labels:
                self.pending_label = plain.title()
            else:
                self.emit(f'<p class="label{bold}">{txt}</p>')
        elif cls == "practice-title" and not self.pending_label:
            self.emit(f'<h3 class="extitle">{txt}</h3>')
        elif cls == "practice-title":
            self.ex_counter += 1
            anchor = f"ex{self.ex_counter:03d}"
            kind = self.pending_label
            self.pending_label = None
            plain = re.sub(r"<[^>]+>", "", txt).strip()
            self.exercises.append((len(self.chapters) - 1, anchor, kind, plain))
            self.emit(f'<div class="exhead" id="{anchor}"><p class="kind">{esc(kind.upper())}</p>'
                      f'<h3 class="extitle">{esc(plain)}</h3></div>')
        else:
            c = {"body": "", "story": "story", "alt": "ex", "small": "small",
                 "tiny": "tiny"}.get(cls, "")
            classes = [c] if c else []
            if p.get("first") or lines[0].prefix:
                classes.append("first")
            if bullet == "num":
                classes.append("li")
            elif bullet:
                classes.append("li2" if bullet == "▪" or p.get("level", 1) > 1 else "li")
                txt = f'<span class="bul">{"•" if bullet == "•" else "▪"}</span> ' + txt
            if p.get("center"):
                classes.append("center")
            if getattr(lines[0], "footnote", False):
                classes.append("fn")
            if p.get("gapbefore") and not bullet:
                classes.append("gap")
            ca = f' class="{" ".join(classes)}"' if classes else ""
            self.emit(f"<p{ca}>{txt}</p>")

    def feed_page(self, pno, items):
        fr = CFG.get("footnote_role")
        if not self.in_feet:
            self.cur_pno = pno   # before any heading on this page closes a paragraph
        if fr and not self.in_feet:
            # footnote lines below everything else on the page wait until the paragraph
            # running across the page break has ended, instead of splitting a sentence
            others = [it for it in items if not (it[0] == "line" and it[1].cls == fr)]
            low = max((it[1].y1 if it[0] == "line" else it[2] for it in others), default=None)
            feet = [it for it in items if it[0] == "line" and it[1].cls == fr
                    and low is not None and it[1].y0 > low]
            if feet:
                for f in feet:
                    f[1].footnote = True
                items = [it for it in items if not any(it is f for f in feet)]
                self.pending_feet.append((pno, feet))
        lines = [it[1] for it in items if it[0] == "line"]
        left, center = lay(pno, "left"), lay(pno, "center")
        si = CFG["layout"]["story_indent"]
        lvl2 = left + CFG["layout"]["bullet_level2_indent"]
        # chapter detection
        self.cur_pno = pno
        if self.in_feet:
            pass   # held footnotes never start chapters
        elif self.outline_starts is not None:
            for ttl in self.outline_starts.get(pno, []):
                self.new_chapter(ttl, None)
            for l in lines:   # a line styled chapter-title that is no bookmark is a section head
                if l.cls == "chapter-title" and not bookmarked(l.text, self.outline_starts):
                    l.cls = "body" if self.cur["id"] == "front" else "h2"   # title-page text stays text
        else:
            book = re.sub(r"\s", "", " ".join(norm_words(CFG["metadata"].get("title") or "")))
            for l in lines:   # the book's own title on a half-title or title page is not a chapter
                t = re.sub(r"\s", "", " ".join(norm_words(raw_text(l.text))))
                if self.cur["id"] != "front":
                    break
                numeric = chapter_num(l.text) != raw_text(l.text).strip()
                if (l.cls == "chapter-title" and len(t) >= 4 and t in book) \
                        or (l.cls == "chapter-number" and not numeric):   # an author name, a subtitle
                    l.cls = "body"
            titles = [l for l in lines if l.cls == "chapter-title"]
            nums = [l for l in lines if l.cls == "chapter-number"]
            if titles:
                ttl = join_lines([spans_html(l.spans) for l in titles])
                ttl = re.sub(r"<[^>]+>", "", ttl).strip()
                num = chapter_num(nums[0].text) if nums else None
                # the chapter starts where its title (or number) is, not at the top of the page:
                # text printed above a mid-page title still belongs to the previous chapter
                first = min(titles + nums, key=lambda l: (round(l.y0), l.x0))
                pending_chapter = (id(first), ttl, num)
        if "pending_chapter" not in locals():
            pending_chapter = None
        dropcaps = [l for l in lines if l.cls == "dropcap"]
        dc = dropcaps[0] if dropcaps else None
        dc_used = False

        body_lines = [l for l in lines if l.cls not in ("chapter-title", "chapter-number", "dropcap")]
        idx = {id(l): i for i, l in enumerate(body_lines)}

        last_fig = None   # (bottom y, waiting) of the latest picture on this page
        for it in items:
            if pending_chapter and it[0] == "line" and it[1].cls not in ("chapter-title", "chapter-number") \
                    and it[1].y0 > min(l.y0 for l in lines if id(l) == pending_chapter[0]):
                self.new_chapter(pending_chapter[1], pending_chapter[2])   # title was not in the item stream
                pending_chapter = None
            if it[0] == "fig":
                fig = f'<div class="fig"><img src="images/{it[1]}" alt="figure"/></div>'
                p = self.para
                bot = it[3] if len(it) > 3 else None
                if p and p["cls"] != "code" and not re.search(r"[.!?:;\"”’)\]]\s*$", p["lines"][-1].text):
                    self.pending_figs.append(fig)   # mid-sentence: show it once the paragraph ends
                    last_fig = (bot, True)
                    continue
                self.close_para()
                self.emit(fig)
                last_fig = (bot, False)
                continue
            if it[0] == "table":
                p = self.para
                if p and p["cls"] != "code" and not re.search(r"[.!?:;\"”’)\]]\s*$", p["lines"][-1].text):
                    caps = [g for g in self.pending_pulls if getattr(g[0], "caption", False)]
                    self.pending_pulls = [g for g in self.pending_pulls if g not in caps]
                    for g in caps:   # the table's own caption stays above it
                        txt = join_lines([spans_html(l.spans) for l in g])
                        self.pending_figs.append(f'<p class="pull cap">{txt}</p>')
                    self.pending_figs.append(it[1])   # mid-sentence: show it once the paragraph ends
                    continue
                self.close_para()
                self.emit(it[1])
                continue
            if it[0] == "write":
                self.close_para()
                self.emit('<div class="write">' + '<p class="wl">\u00a0</p>' * it[1] + "</div>")
                continue
            if it[0] == "pull":
                g = it[1]
                if getattr(g[0], "caption", False) and last_fig and last_fig[0] is not None \
                        and -3 <= g[0].y0 - last_fig[0] <= 30:
                    # the caption under a picture stays with that picture, even when the
                    # picture waits for its paragraph to end
                    txt = join_lines([spans_html(l.spans) for l in g])
                    cap = f'<p class="pull cap">{txt}</p>'
                    if last_fig[1]:
                        self.pending_figs.append(cap)
                    else:
                        self.close_para()
                        self.emit(cap)
                    last_fig = None
                    continue
                self.pending_pulls.append(it[1])
                if not self.para:
                    self.close_para()
                continue
            l = it[1]
            if self.aside_off is not None and not self.in_feet and (
                    l.x0 - lay(l.page, "left") < self.aside_off - 8
                    or l.cls in ("h2", "h3", "chapter-title", "chapter-number")):
                self.close_aside()
            if pending_chapter and id(l) == pending_chapter[0]:
                self.new_chapter(pending_chapter[1], pending_chapter[2])
                pending_chapter = None
            if l.cls in ("chapter-title", "chapter-number", "dropcap"):
                continue
            cls = l.cls
            if cls == "code":
                p = self.para
                last = p["lines"][-1] if p else None
                if p is None or p["cls"] != "code" or (
                        last.page == l.page and l.y0 - last.y1 > 2.5 * l.h):
                    self.close_para()
                    self.para = {"cls": "code", "lines": [l]}
                else:
                    p["lines"].append(l)
                continue
            i = idx[id(l)]
            prev = body_lines[i - 1] if i > 0 else None
            nxt = body_lines[i + 1] if i + 1 < len(body_lines) else None
            bullet = bullet_of(l.spans)
            plain = raw_text(l.text).strip()
            if not bullet and re.match(r"^\d+\.\s", plain):
                hang = (nxt is not None and nxt.cls == l.cls and nxt.page == l.page and 4 <= nxt.x0 - l.x0 <= 30
                        and abs(nxt.y0 - l.y1) < 8 and not re.match(r"^\d+\.\s", raw_text(nxt.text).strip()))
                run = (prev is not None and prev.page == l.page and abs(prev.x0 - l.x0) < 2
                       and self.para is not None and self.para.get("bullet") == "num")
                n = int(re.match(r"\d+", plain).group(0))
                follows = nxt is not None and nxt.cls == l.cls and nxt.page == l.page and abs(nxt.x0 - l.x0) < 2 \
                    and abs(nxt.y0 - l.y1) < 8 and re.match(rf"{n + 1}\.\s", raw_text(nxt.text).strip())
                if is_bold(l.spans[0]) or hang or run or follows:
                    bullet = "num"

            # italic narrative blocks (stories, case examples) set in from the margin
            if cls == "body":
                content = [s for s in l.spans if raw_text(s["text"]).strip()
                           and not s["font"].startswith(SYMBOL_FONTS[:2])]
                ital = sum(len(s["text"]) for s in content if is_italic(s)   # oblique code is not a story
                           and not re.search(r"(?i)code|mono|courier|consol", s["font"])
                           and not MATH_FONT.search(s["font"]))      # nor maths set in a slanted font
                tot = sum(len(s["text"]) for s in content) or 1
                inset = left + si[0] <= l.x0 <= left + si[1] or getattr(l, "wrapleft", False)
                if content and ital / tot > 0.6 and inset and not bullet:
                    cls = "story"
                elif (self.para and self.para["cls"] == "story" and inset
                      and not bullet and ((prev is not None and l.y0 - prev.y1 < 4) or (   # or across a page
                          self.para["lines"][-1].page != l.page
                          and not re.search(r"[.!?:”\")]\s*$", raw_text(self.para["lines"][-1].text))))):
                    cls = "story"
            in_ex = cls in ("alt", "h4", "label")

            start = False
            gapbefore = False
            indentstart = False
            hanging = False
            p = self.para
            if p is None:
                start = True
            elif cls != p["cls"]:
                start = True
            elif bullet:
                start = True
            elif cls in ("label", "practice-title"):
                start = True
            elif getattr(p["lines"][-1], "blankline", False) or getattr(l, "blankline", False):
                start = True
            elif l.spans and l.spans[0].get("pagelabel"):
                start = True
            elif any(abs(l.y0 - y) < 2.5 for y in (CFG.get("breaks") or {}).get(l.page, [])):
                start = True
            elif CFG.get("dash_starts_para") and re.match(r"[-\u2013\u2014]\s", plain):
                start = True     # dialogue lines and dash lists
            elif CFG.get("para_start_re") and re.match(CFG["para_start_re"], plain):
                start = True     # book-specific entry openers ("[Brown 95] ...")
            else:
                last = p["lines"][-1]
                if CFG.get("short_line_ends_para") and cls not in ("small", "tiny") and \
                        last.x1 < getattr(last, "fullx", last.x1) - CFG["short_line_ends_para"]:
                    start = True     # the previous line stopped short: its paragraph ended
                elif last.page == l.page:
                    # a smaller-font line (inline code) has a lower top: measure from its baseline
                    gap = l.y1 - last.y1 - max(l.h, last.h) if l.h < last.h else l.y0 - last.y1
                    pg = (CFG.get("para_gap") or {}).get(cls)
                    if gap > (pg if pg is not None else
                              0.9 * l.h if cls in ("h2", "h3", "h4") else max(3.5, 0.33 * l.h)):
                        start = True
                        gapbefore = gap > 1.5 * l.h
                else:
                    fx = getattr(last, "fullx", None)
                    if l.prefix:
                        start = True
                    elif cls in ("h2", "h3", "h4"):
                        start = True     # a heading doesn't run on across a page break
                    elif fx and cls not in ("small", "tiny", "code") and l.x0 <= last.x0 + 3 \
                            and last.x1 < fx - max(40, 0.3 * (fx - last.x0)):
                        start = True     # the page ended on a short line: that paragraph is over
                if not start and not (dc and l.y0 < dc.y1 + 2):
                    cands = []
                    if prev is not None and prev.page == l.page and prev.cls == l.cls:
                        cands.append(prev.x0)
                    if nxt is not None and nxt.cls == l.cls and abs(nxt.y0 - l.y1) < 8:
                        cands.append(nxt.x0)
                    if cls in ("small", "tiny"):
                        pv = prev if (prev is not None and prev.page == l.page and prev.cls == l.cls) else None
                        if pv is not None and l.x0 - pv.x0 >= 6:
                            # indented line: a first-line indent if the line before ended
                            # short, otherwise a hanging-indent continuation
                            back = nxt is not None and nxt.page == l.page and nxt.cls == l.cls \
                                and abs(nxt.x0 - pv.x0) < 3 and abs(nxt.y0 - l.y1) < 8
                            ended = re.search(r"[.!?:”\")]\s*$", raw_text(pv.text))
                            if l.x0 - pv.x0 >= CFG.get("indent_min", 9.5) and (
                                    pv.x1 < pv.fullx - 25 or (ended and back)
                                    or re.match(r"[⁰¹²³⁴-⁹]", plain)):   # next note's marker
                                start = True
                                indentstart = True
                        elif pv is not None and abs(pv.x0 - l.x0) < 3 and pv.x1 < pv.fullx - 45 \
                                and not p.get("indentstart"):
                            start = True          # previous entry ended on a short line
                        elif pv is not None and abs(pv.x0 - l.x0) < 3 and re.match(r"\d{1,3}\.\s", plain) \
                                and re.match(r"\d{1,3}\.\s", raw_text(p["lines"][0].text).strip()):
                            start = True          # next numbered note at the same indent
                        elif pv is not None and pv.x0 - l.x0 >= 6:
                            # moved back left: new hanging-indent entry, unless this
                            # continues a paragraph that began with a first-line indent
                            if not (len(p["lines"]) == 1 and p["lines"][0].x0 - l.x0 >= 6):
                                start = True
                    elif cls not in ("h2", "h3", "h4") and not (
                            # centred lines (epigraphs, verse): their offsets are not indents
                            prev is not None and prev.page == l.page and l.x0 > left + 10
                            and abs((l.x0 + l.x1) / 2 - (prev.x0 + prev.x1) / 2) < 4
                            and l.x1 < getattr(l, "fullx", l.x1) - 15) and cands and not any(abs(l.x0 - c) < 5 for c in cands) and \
                            any(CFG.get("indent_min", 9.5) <= l.x0 - c <= 35 for c in cands) and not (
                                # hanging-indent continuation of a numbered/marked list item
                                (re.match(r"\(?(\d{1,3}|[a-zA-Z])[.)]\s|\[[^\]]{1,12}\]\s|[q•▪◦–-]\s",
                                          raw_text(p["lines"][0].text).strip())
                                 or abs(getattr(p["lines"][0], "hang", -99) - l.x0) < 3
                                 or p.get("hanging"))
                                and l.x0 - p["lines"][0].x0 >= 6
                                and all(abs(x.x0 - l.x0) < 3 for x in p["lines"][1:])) and not (
                                # the line before ran to the margin mid-sentence: this one continues it
                                p["lines"][-1].page == l.page
                                and (l.x0 > p["lines"][-1].x0   # or back under a first-line indent
                                     or (p["lines"][-1].x0 - l.x0 >= 6 and (len(p["lines"]) == 1
                                         or abs(p["lines"][-2].x0 - l.x0) < 3)))
                                and p["lines"][-1].x1 >= getattr(p["lines"][-1], "fullx", 1e9) - 15
                                and not re.search(r"[.!?:;\"”’)\]]\s*$", raw_text(p["lines"][-1].text))):
                        start = True
                    elif cls not in ("h2", "h3", "h4") and (pv2 := p["lines"][-1]) is not None \
                            and (nx2 := next((x for x in body_lines[i + 1:i + 4] if x.cls == cls), None)) \
                            and l.page == nx2.page and nx2.x0 - l.x0 >= 6 and abs(nx2.y0 - l.y1) < 8 \
                            and ((pv2.page == l.page and pv2.x0 - l.x0 >= 6 and abs(nx2.x0 - pv2.x0) < 3
                                  and (len(p["lines"]) >= 2 or p.get("hanging")))
                                 or (pv2.page != l.page and p.get("hanging"))) \
                            and (re.search(r"[.!?:;\"”’)\]]\s*$", raw_text(pv2.text))   # the entry before is done
                                 or pv2.x1 < getattr(pv2, "fullx", 1e9) - 25):
                        start = True      # back out to the margin between indented lines: hanging entry
                        hanging = True
                    # indented one-line paragraphs: an indented line after a finished sentence that is
                    # itself a short, finished sentence; or a line at the same indent after one
                    if not start and cls not in ("small", "tiny", "h2", "h3", "h4", "code") \
                            and prev is not None and prev.page == l.page and prev.cls == cls:
                        ends = lambda x: re.search(r"[.!?”\"]\s*$", raw_text(x.text))
                        im = CFG.get("indent_min", 9.5)
                        if ends(prev) and ((l.x0 - prev.x0 >= im and ends(l) and l.x1 < getattr(l, "fullx", 1e9) - 25)
                                           or (abs(l.x0 - prev.x0) < 3 and l.x0 >= left + im
                                               and prev.x1 < getattr(prev, "fullx", 0) - 40)):
                            start = True
                    # bullet continuation lines never start paragraphs
                    if start and p.get("bullet") and last.page == l.page and \
                            l.x0 > p["lines"][0].x0 and l.y0 - last.y1 < 4:
                        start = False
                if l.prefix:
                    start = True
            if os.environ.get("PAGEFREE_DEBUG") in (str(l.page), "all"):
                print("DBG", l.page, round(l.x0), round(l.y0), cls, start, hanging, raw_text(l.text)[:30], file=sys.stderr)
            if start:
                self.close_para()
                if cls == "label" and not self.in_feet and l.x0 > left + 15 and nxt is not None \
                        and nxt.page == l.page and nxt.x0 >= l.x0 - 8 and nxt.cls != "label" \
                        and raw_text(l.text).strip() not in self.practice_labels:
                    self.close_aside()   # an inset label over an inset block: a note box
                    self.emit('<aside class="note">')
                    self.aside_off = l.x0 - left
                self.para = {"cls": cls, "lines": [l], "bullet": bullet,
                             "gapbefore": gapbefore, "ex": in_ex,
                             "level": 2 if (bullet and l.x0 >= lvl2) else 1,
                             "indentstart": indentstart, "hanging": hanging}
                if dc and not dc_used and cls in ("body", "story", "alt") and l.y0 < dc.y1:
                    self.para["dropcap"] = raw_text(dc.text).strip()
                    self.para["first"] = True
                    dc_used = True
                if cls in ("h2", "h3", "label") and l.x0 > left + 60 and abs((l.x0 + l.x1) / 2 - center) < 25:
                    self.para["center"] = True
            else:
                self.para["lines"].append(l)


# ====================================================================== output
POPUP_CSS = """a.nref, aside.fn a { text-decoration: none; }
hr.fns { margin: 2em 40% 0.8em 0; border: 0; border-top: 1px solid #999; }
aside.fn p { text-indent: 0; }
"""
CSS = """
body { margin: 0 2%; font-family: serif; line-height: 1.35; }
p { margin: 0; text-indent: 1.3em; text-align: justify; }
p.first, h2 + p, h3 + p, h4 + p, .exhead + p, .fig + p, p.gap, p.label + p, .pull + p,
p.li, p.li2, p.center, p.small, p.tiny { text-indent: 0; }
p.gap { margin-top: 0.8em; }
p.story { font-style: italic; margin-left: 1.2em; margin-right: 0.6em; }
p.story i { font-style: normal; }
p.story + p:not(.story) { margin-top: 0.7em; text-indent: 0; }
p:not(.story) + p.story { margin-top: 0.7em; text-indent: 0; }
p.ex { font-family: sans-serif; text-align: left; }
p.li, p.li2 { margin: 0.35em 0 0.35em 1.2em; text-indent: -0.9em; text-align: left; }
ul, ol { margin: 0.4em 0 0.4em 1.3em; padding: 0; }
ul.disc { list-style-type: disc; }
ul.sq { list-style-type: square; }
ol.plain { list-style: none; margin-left: 0.4em; }
ol.plain > li { padding-left: 1.4em; text-indent: -1.4em; }
li { margin: 0.25em 0; text-align: left; }
li ul, li ol { margin-top: 0.2em; margin-bottom: 0.2em; }
li.small { font-size: 0.9em; }
li.tiny { font-size: 0.82em; }
li.ex { font-family: sans-serif; }
div.write { margin: 0.6em 0 1em; }
p.wl { border-bottom: 1px solid #999; height: 1.6em; text-indent: 0; }
p.ix { text-indent: -1.2em; text-align: left; margin: 0.1em 0 0.1em 1.2em; }
p.ix1 { margin-left: 2.4em; }
p.ix2 { margin-left: 3.6em; }
p.ix a { text-decoration: none; }
aside.note { background: #ececec; border-radius: 6px; padding: 0.5em 0.8em 0.6em; margin: 1em 0; }
aside.note p.label { margin-top: 0; }
aside.note p { text-indent: 0; }
p.li2 { margin-left: 2.3em; }
p.ex.li, p.ex.li2 { font-family: sans-serif; }
.bul { font-style: normal; }
p.small { font-size: 0.9em; margin-bottom: 0.3em; text-align: left; }
p.tiny { font-size: 0.82em; margin-bottom: 0.3em; text-align: left; }
p.center { text-align: center; }
p.pull { font-style: italic; text-align: center; text-indent: 0; margin: 1em 8%;
         padding: 0.5em 0.6em; border: 1px solid #888; border-radius: 4px; font-size: 1.05em; }
p.pull i { font-style: normal; }
p.pull.cap { font-style: normal; text-align: left; margin: 0.3em 0 0.9em; padding: 0; border: none;
             font-size: 0.82em; }
p.pull.cap i { font-style: italic; }
h1.b, h2.b, h3.b, p.label.b { font-weight: bold; }
p.label { font-family: sans-serif; font-size: 0.8em; letter-spacing: 0.08em; margin-top: 1.2em;
          margin-bottom: 0.3em; text-indent: 0; }
h1 { font-family: sans-serif; font-weight: normal; text-align: center; font-size: 1.6em;
     margin: 2em 0 1.4em 0; page-break-before: always; }
h1 .num { display: block; font-size: 1.6em; margin-bottom: 0.3em; }
h2 { font-family: sans-serif; font-weight: normal; text-align: center; font-size: 1.1em;
     letter-spacing: 0.04em; margin: 1.6em 0 0.6em 0; }
h3 { font-size: 1.05em; margin: 1.3em 0 0.4em 0; }
h4 { font-family: sans-serif; font-weight: bold; font-size: 0.95em; margin: 1em 0 0.3em 0; }
.exhead { margin: 1.8em 0 0.6em 0; page-break-inside: avoid; }
.exhead p.kind { font-family: sans-serif; font-size: 0.75em; letter-spacing: 0.12em;
                 text-indent: 0; margin: 0; }
h3.extitle { font-style: italic; font-size: 1.2em; margin: 0.1em 0 0 0; }
code { font-family: monospace; font-size: 0.85em; }
pre.code { font-family: monospace; font-size: 0.72em; line-height: 1.25; white-space: pre-wrap;
           text-align: left; margin: 0.6em 0; }
.fig { text-align: center; margin: 1em 0; page-break-inside: avoid; }
.fig img { max-width: 100%; }
.titlepage { text-align: center; margin-top: 18%; }
.titlepage .t { font-family: sans-serif; font-size: 1.9em; line-height: 1.2; margin-bottom: 0.6em; }
.titlepage .s { font-family: sans-serif; font-size: 0.85em; letter-spacing: 0.08em; margin-bottom: 2.5em; }
.titlepage .a { font-family: sans-serif; font-size: 1.05em; margin: 0.2em 0; }
.titlepage .pub { font-family: sans-serif; font-size: 0.8em; margin-top: 3em; }
ol.toc { list-style: none; padding-left: 0; }
ol.toc li { margin: 0.25em 0; }
ol.toc ol { list-style: none; padding-left: 1.2em; font-size: 0.92em; }
p.ch { font-weight: bold; text-indent: 0; margin-top: 1em; text-align: left; }
p.prac { text-indent: 0; margin-left: 1em; text-align: left; }
.pg { font-family: sans-serif; font-size: 0.8em; letter-spacing: 0.05em; }
p.small, p.tiny { margin-top: 0.15em; }
p.prac .k { font-family: sans-serif; font-size: 0.75em; color: #444; }
"""


LI_RE = re.compile(r'^<p class="([^"]*\bli2?\b[^"]*)">((?:(?!</?p[ >]).)*)</p>$', re.S)


def render_list(items):
    """items: (level, "ul"/"ol", class attr, html). Numbered items keep their printed number as text
    (verify sees it, and it survives any reader), so their list draws no marker of its own."""
    h, stack = [], []
    for lvl, kind, ca, txt in items:
        lvl = min(lvl, len(stack) + 1)
        while len(stack) > lvl:
            h.append(f"</li></{stack.pop()}>")
        if len(stack) == lvl and stack[-1] != kind:
            h.append(f"</li></{stack.pop()}>")
        if len(stack) == lvl:
            h.append("</li>")
        else:
            cls = "plain" if kind == "ol" else ("sq" if lvl == 2 else "disc")
            h.append(f'<{kind} class="{cls}">')
            stack.append(kind)
        h.append(f"<li{ca}>{txt}")
    while stack:
        h.append(f"</li></{stack.pop()}>")
    return "".join(h)


def restructure(builder):
    """Book-wide fixes on the emitted blocks: list paragraphs become real lists, and heading levels
    close up when a level is never used (h2 + h4 only becomes h2 + h3)."""
    for ch in builder.chapters:
        blocks = []
        for blk in ch["blocks"]:   # rows a table rendered as paragraphs, one block each
            parts = blk.split("\n")
            if len(parts) > 1 and all(re.match(r"<p[ >].*</p>$", x, re.S) for x in parts):
                blocks += parts
            else:
                blocks.append(blk)
        out, items = [], []
        for blk in blocks + [""]:
            m = LI_RE.match(blk)
            if m and "fn" not in m.group(1).split():
                classes = m.group(1).split()
                txt = m.group(2)
                bul = re.match(r'<span class="bul">(.)</span> ', txt)
                rest = " ".join(c for c in classes if c not in ("li", "li2", "first", "gap"))
                items.append((2 if "li2" in classes else 1, "ul" if bul else "ol",
                              f' class="{rest}"' if rest else "", txt[bul.end():] if bul else txt))
                continue
            if items:
                out.append(render_list(items))
                items = []
            if blk:
                out.append(blk)
        ch["blocks"] = out
    used = set()
    for ch in builder.chapters:
        for blk in ch["blocks"]:
            used.update(re.findall(r"<h([2-4])[\s>]", blk))
    levels = sorted(used)
    remap = {old: str(2 + k) for k, old in enumerate(levels) if old != str(2 + k)}
    if remap:
        for ch in builder.chapters:
            ch["blocks"] = [re.sub(r"<(/?)h([2-4])([\s>])", lambda m: f"<{m[1]}h{remap.get(m[2], m[2])}{m[3]}", b)
                            for b in ch["blocks"]]
    n = 0
    for ch in builder.chapters:   # sections get ids, for the nested table of contents
        for k, blk in enumerate(ch["blocks"]):
            if re.match(r"<h2[\s>]", blk) and ' id="' not in blk[:blk.index(">")]:
                n += 1
                ch["blocks"][k] = f'<h2 id="s{n}"' + blk[3:]


SUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
NOTE_MARK_RE = re.compile(r"^((?:<[^>]+>)*)\s*(?:<sup>([0-9*†‡§]{1,3})</sup>|([⁰¹²³⁴-⁹]{1,3})|([0-9]{1,3})(?=[.\s“‘\"(\w])|([*†‡§]{1,3}))")


def popup_notes(builder):
    """footnotes: popup. Each held footnote whose marker is found in the text before it becomes an
    EPUB 3 footnote: the marker links to it (a pop-up on readers that support them) and the note
    moves to the end of its chapter, with a link back. A note whose marker isn't found stays put."""
    n = 0
    for ch in builder.chapters:
        blocks, notes, k = list(ch["blocks"]), [], 0
        out = []
        while k < len(blocks):
            blk = blocks[k]
            m = re.match(r'<p class="[^"]*\bfn\b[^"]*">(.*)</p>$', blk, re.S)
            mm = m and NOTE_MARK_RE.match(m.group(1))
            if not mm:
                out.append(blk)
                k += 1
                continue
            sup, uni, num, sym = mm.group(2), mm.group(3), mm.group(4), mm.group(5)
            key = (sup or uni or num or sym).translate(SUP_DIGITS)
            if key.isdigit():
                pats = [rf"<sup>{key}</sup>", "".join("⁰¹²³⁴⁵⁶⁷⁸⁹"[int(c)] for c in key) + r"(?![⁰¹²³⁴-⁹])"]
            else:
                pats = [rf"<sup>{re.escape(key)}</sup>", rf"(?<=[^\s>*†‡§]){re.escape(key)}(?=[\s<.,;:)]|$)"]
            def find(seq, order):
                for j in order:
                    if re.match(r'<p class="[^"]*\bfn\b', seq[j]) or seq[j].startswith("<h1"):
                        continue
                    for pat in pats:
                        found = None
                        for x in re.finditer(pat, seq[j]):
                            before = seq[j][max(0, x.start() - 120):x.start()]
                            if x.group(0).startswith("<sup>") or not re.search(r"<(?:code|a)\b[^>]*>[^<]*$", seq[j][:x.start()]):
                                if "noteref" not in before:
                                    found = x
                                    if order[0] > order[-1]:
                                        continue   # looking back: the last one in the block
                                    break
                        if found:
                            return j, found
                return None
            # the call usually comes before the note; a note let out at a page's foot can also come
            # just before the paragraph that calls it
            hit = find(out, range(len(out) - 1, max(-1, len(out) - 41), -1))
            ahead = None if hit else find(blocks, range(k + 1, min(len(blocks), k + 16)))
            if not hit and not ahead:
                out.append(blk)
                k += 1
                continue
            n += 1
            seq, (j, x) = (out, hit) if hit else (blocks, ahead)
            mark = x.group(0)[5:-6] if x.group(0).startswith("<sup>") else x.group(0)
            link = f'<a epub:type="noteref" href="#fn{n}" id="fnr{n}" class="nref">{mark}</a>'
            seq[j] = seq[j][:x.start()] + (f"<sup>{link}</sup>" if x.group(0).startswith("<sup>") else link) + seq[j][x.end():]
            body = m.group(1)
            lead, raw = mm.group(1), mm.group(0)[len(mm.group(1)):]
            mk = raw.strip()
            mk_in = mk[5:-6] if mk.startswith("<sup>") else mk
            back = f'<a href="#fnr{n}">{mk_in}</a>'
            note = [blk[:m.start(1)] + lead + raw.replace(mk, back, 1) + body[len(mm.group(0)):] + "</p>"]
            k += 1
            while k < len(blocks):   # a note running on in further paragraphs, without a marker
                c = re.match(r'<p class="[^"]*\bfn\b[^"]*">(.*)</p>$', blocks[k], re.S)
                if not c or NOTE_MARK_RE.match(c.group(1)):
                    break
                note.append(blocks[k])
                k += 1
            notes.append(f'<aside epub:type="footnote" id="fn{n}" class="fn">' + "".join(note) + "</aside>")
        if notes:
            out.append('<hr class="fns"/>')
            out += notes
        ch["blocks"] = out


def xhtml(title, body, lang):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{lang}" xml:lang="{lang}">
<head><meta charset="utf-8"/><title>{esc(title)}</title>
<link rel="stylesheet" type="text/css" href="style.css"/></head>
<body>
{body}
</body></html>
"""


REFS_RE = re.compile(r"((?:[,;]?\s*\b(?:[ivxlcdm]{1,7}|\d{1,4})\b(?:\s*[–-]\s*(?:[ivxlcdm]{1,7}|\d{1,4}))?"
                     r"(?:n\.?\d*|f{1,2}\.?)?)+)\s*$", re.I)


def index_lines(pno):
    """An index page's lines in reading order, column by column, with each line's offset from its
    column's left edge."""
    page = doc[pno - 1]
    top, bottom = lay(pno, "top"), lay(pno, "bottom")
    rows = []
    for b in page_dict(page)["blocks"]:
        for l in b.get("lines", []):
            spans = [sp for sp in l["spans"] if sp["text"]]
            if not spans:
                continue
            ln = Line(pno, l["bbox"], spans)
            t = raw_text(ln.text).strip()
            H = page.rect.height
            edge = ln.y0 < 0.1 * H or ln.y1 > 0.9 * H
            if not t or not top <= ln.y0 <= bottom:
                continue
            if edge and (FOLIO_RE.match(t) or re.sub(r"\W", "", t).lower() in ("index", "subjectindex")):
                continue   # running head or folio of the index pages
            if re.sub(r"\s", "", t).lower() in ("index", "subjectindex", "generalindex"):
                continue   # the index's own title
            if re.search(r",?\s*\(?(continued|cont'?d\.?)\)?$", t, re.I) and not REFS_RE.search(t):
                continue   # an entry repeated at the top of a page or column
            rows.append(ln)
    # columns: split where the left edges jump by more than a third of the text width
    cnt = Counter(round(l.x0) for l in rows)
    xs = sorted(x for x, n in cnt.items() if n >= 3) or sorted(cnt)   # (justified fragments start anywhere)
    starts = [xs[0]] if xs else []
    for a, b in zip(xs, xs[1:]):
        if b - a > 60:
            starts.append(b)
    out = []
    for k, c in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else 1e9
        col = sorted([l for l in rows if c - 1 <= round(l.x0) < end - 1], key=lambda l: (round(l.y0), l.x0))
        merged = []
        for l in col:   # fragments of one entry on one baseline
            if merged and same_row(l, merged[-1]):
                merged[-1].spans = merged[-1].spans + [dict(l.spans[0], text=" ")] + l.spans
                merged[-1].x1 = l.x1
            else:
                merged.append(l)
        for l in merged:
            out.append((l, l.x0 - c))
    return out


def build_index(builder, pages, labels):
    """The book's printed index as a chapter: entries nested by indent, wrapped lines rejoined, and each
    printed page number linked to the place that page starts in this book."""
    cfg = CFG.get("index")
    if not cfg or not cfg.get("pages"):
        return None
    ipages = parse_pages(str(cfg["pages"]), len(doc))
    rows = [r for p in ipages for r in index_lines(p)]
    if not rows:
        return None
    offs = Counter(round(o) for l, o in rows if o > 3)
    step = min((o for o, n in offs.items() if n >= 3), default=12)
    href = {}
    for ch in builder.chapters:
        h = "front.xhtml" if ch["id"] == "front" else f'{ch["id"]}.xhtml'
        for blk in ch["blocks"]:
            for pg in re.findall(r'id="p(\d+)"', blk):
                href.setdefault(int(pg), h)
    by_label = {v.lower(): k for k, v in labels.items()}
    # an index with no line two steps in right after a finished entry (one ending in a page number) has no
    # sub-sub-entries: that indent is where wrapped lines go
    deep = [i for i, (l, o) in enumerate(rows) if 1.5 * step <= o < 2.5 * step]
    after_ref = sum(1 for i in deep if i and re.search(r"\d\s*$", raw_text(rows[i - 1][0].text)))
    wrap2 = len(deep) >= 10 and after_ref <= len(deep) // 50   # (a wrapped date can end a line in a number)
    # a run-in index ("Baghdad Pact: Turkey 19; Iraq joins 37; ...") sets its sub-entries inline, so a line
    # set in from the column edge is a wrapped line, not a sub-entry
    runin = sum(1 for l, o in rows if re.search(r"\d\s*;", raw_text(l.text))) > 0.15 * len(rows)
    entries = []   # [level, html text]
    body_size = statistics.median(max(sp["size"] for sp in l.spans) for l, o in rows)
    for l, o in rows:
        t = raw_text(l.text).strip()
        big = max(sp["size"] for sp in l.spans) > body_size * 1.1
        if (len(t) <= 2 and t[:1].isalpha()) or (big and len(t) < 25 and not REFS_RE.search(t)):
            entries.append([-1, esc(t)])   # a letter head
            continue
        h = spans_html(l.spans).strip()
        prev = entries[-1] if entries else None
        prev_txt = re.sub(r"<[^>]+>", "", prev[1]) if prev else ""
        level = 0 if o < 0.5 * step else 1 if o < 1.5 * step else 2
        cont = prev is not None and prev[0] >= 0 and (
            o >= 2.5 * step or re.match(r"[\d,–-]", t) or prev_txt.rstrip().endswith((",", "See also", "see also", "See", "–", "-"))
            or (wrap2 and level == 2) or (runin and level >= 1))   # two steps in: a wrapped line, not a sub-sub-entry
        if cont:
            joiner = "" if prev_txt.endswith("-") and not prev_txt.endswith(" -") else " "
            prev[1] = prev[1] + joiner + h
            continue
        entries.append([level, h])
    nlinks = 0

    def link_refs(h):
        nonlocal nlinks
        plain = html.unescape(re.sub(r"<[^>]+>", "", h))
        see = re.search(r"[.;]?\s*\b(See|see)( also)?\b", plain)
        head = (plain[:see.start()] if see else plain).rstrip(" .;")
        m = REFS_RE.search(head)
        if not m:
            return h
        refs = m.group(1)
        before = head[:m.start(1)].rstrip()
        if not re.search(r"\d", refs) and not (before.endswith(",") or refs.lstrip().startswith(",")):
            return h   # a lone roman numeral after a word is part of the term ("Henry VIII", "X")
        start, end = m.start(1), m.end(1)

        def pos_of(k):   # index in h of plain character k (tags skipped, entities count as one)
            i = n = 0
            while i < len(h):
                if h[i] == "<":
                    i = h.index(">", i) + 1
                    continue
                if n == k:
                    return i
                i = h.index(";", i) + 1 if h[i] == "&" and ";" in h[i:i + 10] else i + 1
                n += 1
            return len(h)
        a, b = pos_of(start), pos_of(end)

        prev = [""]

        def one(mm):
            nonlocal nlinks
            dash, num = mm.group(1) or "", mm.group(2)
            full = num
            if dash and num.isdigit() and prev[0].isdigit() and len(num) < len(prev[0]) \
                    and int(prev[0][:-len(num)] + num) > int(prev[0]):
                full = prev[0][:-len(num)] + num   # an abbreviated range end: 166-7 is 166-167
            prev[0] = full
            pg = by_label.get(full.lower())
            if pg is not None and pg in href:
                nlinks += 1
                return f'{dash}<a href="{href[pg]}#p{pg}">{num}</a>'
            return mm.group(0)
        parts = re.split(r"(<[^>]+>)", h[a:b])   # bold or italic page numbers: link the text, keep the tags
        return h[:a] + "".join(x if x.startswith("<") else
                               re.sub(r"(?i)([-–]\s*)?\b(\d{1,4}|[ivxlcdm]{1,7})\b", one, x)
                               for x in parts) + h[b:]

    out = []
    for level, h in entries:
        if level < 0:
            out.append(f"<h2>{h}</h2>")
        else:
            if runin:   # each run-in sub-entry's page numbers (an entity's ";" is not a separator)
                hl = "; ".join(link_refs(x.strip().replace("\0", ";"))
                               for x in re.sub(r"&(#?\w+);", "&\\1\0", h).split(";"))
            else:
                hl = link_refs(h)
            out.append(f'<p class="ix ix{level}">{hl}</p>')
    print(f"index: {sum(1 for e in entries if e[0] >= 0)} entries, {nlinks} page links")
    return out


FOLIO_RE = re.compile(r"^(\d{1,4}|[ivxlcdm]{1,8})$", re.I)
HEAD_FOLIO_RE = re.compile(r"^(\d{1,4}|[ivxlc]{1,7})(?:\s*[•·|]\s*|\s{2,})\S"
                           r"|\S(?:\s*[•·|]\s*|\s{2,})(\d{1,4}|[ivxlc]{1,7})$")   # "182 • canonical notation"


def roman(t):
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    t = t.lower()
    return sum(-vals[c] if k + 1 < len(t) and vals[c] < vals[t[k + 1]] else vals[c] for k, c in enumerate(t))


def to_roman(n):
    out = ""
    for v, r in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
                 (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= v:
            out, n = out + r, n - v
    return out


def printed_labels(pages):
    """PDF page -> the page number printed on it, read from the folios in the top and bottom margins.
    Pages without a folio (chapter openers, figures) get one from the arabic numbering around them."""
    found = {}
    for pno in pages:
        page = doc[pno - 1]
        top, bottom = lay(pno, "top"), lay(pno, "bottom")
        left, right = lay(pno, "left"), lay(pno, "right")   # a folio in a side tab
        for b in page_dict(page)["blocks"]:
            for l in b.get("lines", []):
                t = raw_text("".join(sp["text"] for sp in l["spans"])).strip()
                edge = l["bbox"][1] < top or l["bbox"][1] > bottom
                if edge and FOLIO_RE.match(t):
                    found.setdefault(pno, t)
                elif FOLIO_RE.match(t) and not (0.1 * page.rect.height < l["bbox"][1] < 0.9 * page.rect.height) \
                        and classify(Line(pno, l["bbox"], [sp for sp in l["spans"] if sp["text"]])) == "skip":
                    found.setdefault(pno, t)   # a folio level with the first text line, skipped by a style rule
                elif (edge or (right is not None and l["bbox"][0] > right)
                                 or (left is not None and l["bbox"][2] < left)) and (m := HEAD_FOLIO_RE.search(t)):
                    found.setdefault(pno, m[1] or m[2])   # a folio set in the running head
    offsets = Counter(int(t) - p for p, t in found.items() if t.isdigit())
    labels = {}
    for p in pages:
        t = found.get(p)
        if t and t.isdigit() and offsets and int(t) - p == offsets.most_common(1)[0][0]:
            labels[p] = t
        elif t and not t.isdigit() and roman(t) > 0:
            labels[p] = t.lower()
    if offsets:   # fill the gaps from the nearest consistent folio before the page
        last = None
        for p in pages:
            if p in labels and labels[p].isdigit():
                last = (p, int(labels[p]))
            elif p not in labels and last is not None and p - last[0] <= 20:
                labels[p] = str(last[1] + p - last[0])
    rom = {p: roman(t) for p, t in labels.items() if not t.isdigit()}
    for p in pages:   # front matter: a page without a folio between roman folios
        if p in labels:
            continue
        nxt = next((q for q in range(p + 1, p + 4) if q in rom), None)
        prv = next((q for q in range(p - 1, p - 4, -1) if q in rom), None)
        if nxt and rom[nxt] - (nxt - p) > 0 and (prv is None or rom[prv] + (p - prv) == rom[nxt] - (nxt - p)):
            labels[p] = to_roman(rom[nxt] - (nxt - p))
        elif prv and nxt is None and any(q in labels and labels[q].isdigit() for q in range(p + 1, p + 4)) is False:
            labels[p] = to_roman(rom[prv] + (p - prv))
    return labels


_BOOKMARKED = {}


def bookmarked(text, starts):
    """Is this chapter-title line (part of) one of the bookmarked chapter titles?"""
    key = id(starts)
    if key not in _BOOKMARKED:
        _BOOKMARKED[key] = re.sub(r"\s", "", " ".join(" ".join(norm_words(t)) for ts in starts.values() for t in ts))
    t = re.sub(r"\s", "", " ".join(norm_words(raw_text(text))))
    return bool(t) and t in _BOOKMARKED[key]


def outline_starts(pages):
    """page -> chapter titles, from the PDF outline (bookmarks) at the configured level."""
    level = CFG["chapters"].get("level", 1)
    levels = set(level) if isinstance(level, list) else {level}   # [1, 2]: parts and chapters
    pset = set(pages)
    starts = defaultdict(list)
    for lvl, title, page in doc.get_toc():
        if lvl in levels and page in pset:
            starts[page].append(title.strip())
    return starts


def build(pdf, cfg, out):
    global CFG, doc
    CFG, doc = cfg, open_pdf(pdf)
    images.clear()
    pages = parse_pages(CFG.get("pages"), len(doc))
    learn_vocabulary(pages)
    tables = {k: [dict(t) for t in v] for k, v in CFG["tables"].items()}
    starts = outline_starts(pages) if CFG["chapters"].get("source") == "outline" else None

    builder = Builder(starts)
    labels = printed_labels(pages)
    for pno in pages:
        items = page_items(pno, tables)
        first = next((it[1] for it in items if it[0] == "line"
                      and it[1].cls not in ("chapter-title", "chapter-number", "dropcap")), None)
        opens = any(it[0] == "line" and it[1].cls in ("chapter-title", "chapter-number") for it in items)
        if first is not None:
            first.anchor = pno
        elif not opens:
            pb, p = f'<div class="pb" id="p{pno}"></div>', builder.para
            if p and p["cls"] != "code" and not re.search(r"[.!?:;\"”’)\]]\s*$", p["lines"][-1].text):
                builder.pending_figs.append(pb)   # a page of figures mid-sentence: don't split the paragraph
            else:
                builder.close_aside()   # a note box doesn't run on into a page of figures
                builder.close_para()
                builder.emit(pb)
        builder.feed_page(pno, items)
        if first is None and opens:   # a part or chapter page with no text of its own
            builder.close_para()
            builder.emit(f'<div class="pb" id="p{pno}"></div>')
    builder.close_para(final=True)

    md = CFG["metadata"]
    lang = md.get("language", "en")
    title = md.get("title") or doc.metadata.get("title") or "Untitled"
    authors = md.get("authors") or []
    files = []   # (id, href, title, content, in_toc)

    cv = CFG["cover"]
    cover_jpg = None
    if cv and cv.get("page"):
        cover_jpg = doc[cv["page"] - 1].get_pixmap(dpi=cv.get("dpi", 110)).tobytes("jpeg", jpg_quality=85)
        files.append(("cover", "cover.xhtml", "Cover", xhtml("Cover",
                      '<div style="text-align:center;margin:0;padding:0">'
                      '<img src="images/cover.jpg" alt="Cover" style="max-width:100%;max-height:100%"/></div>',
                      lang), False))
    tp = CFG.get("title_page_html")
    if tp is None:
        tp = (f'<div class="titlepage"><p class="t">{esc(title)}</p>'
              + (f'<p class="s">{esc(md["subtitle"].upper())}</p>' if md.get("subtitle") else "")
              + "".join(f'<p class="a">{esc(a)}</p>' for a in authors)
              + (f'<p class="pub">{esc(md["publisher"])}</p>' if md.get("publisher") else "")
              + "</div>")
    if tp:
        files.append(("title", "title.xhtml", "Title Page", xhtml("Title Page", tp.strip(), lang), True))

    restructure(builder)
    if POPUP_NOTES:
        popup_notes(builder)
    index_blocks = build_index(builder, pages, labels)
    if index_blocks:
        builder.chapters.append({"id": "index", "title": (CFG.get("index") or {}).get("title", "Index"),
                                 "number": None, "blocks": index_blocks})
    chapter_titles = {}
    fm = CFG["front_matter"]
    for i, ch in enumerate(builder.chapters):
        if not ch["blocks"] and (ch["id"] == "front" or not (ch["title"] or "").strip()):
            continue     # a titled chapter with no body is a part page: keep it
        if ch["id"] == "front":
            body = "\n".join(ch["blocks"])
            files.append(("front", "front.xhtml", fm["title"],
                          xhtml(fm.get("html_title", "Front Matter"), body, lang), fm.get("in_toc", False)))
            continue
        num = ch["number"]
        numspan = f'<span class="num">{num}</span>' if num else ""
        head = f'<h1>{numspan}{esc(ch["title"])}</h1>'
        href = f'{ch["id"]}.xhtml'
        label = f"{num}. {ch['title']}" if num else ch["title"]
        chapter_titles[i] = (href, label)
        files.append((ch["id"], href, label, xhtml(ch["title"], head + "\n" + "\n".join(ch["blocks"]), lang), True))

    # generated list of practices with links (replaces a printed page-number list)
    prac_cfg = CFG.get("practices") or {}
    exercises = [e for e in builder.exercises if e[0] in chapter_titles]
    if exercises:
        ptitle = prac_cfg.get("list_title", "Practices")
        prac = [f'<h1>{esc(ptitle)}</h1>']
        last_ch = None
        for chi, anchor, kind, ttl in exercises:
            href, label = chapter_titles[chi]
            if chi != last_ch:
                prac.append(f'<p class="ch">{esc(label)}</p>')
                last_ch = chi
            prac.append(f'<p class="prac"><a href="{href}#{anchor}">{esc(ttl)}</a> '
                        f'<span class="k">({esc(kind)})</span></p>')
        before = prac_cfg.get("insert_before")
        pos = next((k for k, f in enumerate(files) if before and f[2].startswith(before)), len(files))
        files.insert(pos, ("practices", "practices.xhtml", ptitle, xhtml(ptitle, "\n".join(prac), lang), True))

    # nav + ncx: chapters with their sections, and the printed page numbers
    sections = {f[1]: [(m[0], html.unescape(re.sub(r"<[^>]+>", "", m[1])).strip())
                       for m in re.findall(r'<h2 id="(s\d+)"[^>]*>(.*?)</h2>', f[3], re.S)] for f in files}
    nav_items = "\n".join(
        f'<li><a href="{f[1]}">{esc(f[2])}</a>'
        + ("<ol>" + "".join(f'<li><a href="{f[1]}#{sid}">{esc(t)}</a></li>' for sid, t in sections[f[1]] if t) + "</ol>"
           if f[4] and any(t for _, t in sections[f[1]]) else "")
        + "</li>" for f in files if f[4])
    where = {}
    for f in files:
        for pg in re.findall(r'id="p(\d+)"', f[3]):
            where[int(pg)] = f[1]
    page_list = "".join(f'<li><a href="{where[p]}#p{p}">{esc(labels[p])}</a></li>'
                        for p in pages if p in where and p in labels)
    BUILT["where"], BUILT["labels"] = where, labels
    bs = CFG.get("body_start")
    chapters_only = [f for f in files if f[0].startswith("ch")]
    start = next((f[1] for f in files if bs and f[2].startswith(bs)), None) \
        or (chapters_only[0][1] if chapters_only else files[-1][1])
    landmarks = ""
    if cover_jpg:
        landmarks += '<li><a epub:type="cover" href="cover.xhtml">Cover</a></li>\n'
    landmarks += '<li><a epub:type="toc" href="nav.xhtml">Contents</a></li>\n'
    landmarks += f'<li><a epub:type="bodymatter" href="{start}">Start</a></li>'
    if index_blocks:
        landmarks += '\n<li><a epub:type="index" href="index.xhtml">Index</a></li>'
    nav = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{lang}" xml:lang="{lang}">
<head><meta charset="utf-8"/><title>Contents</title><link rel="stylesheet" type="text/css" href="style.css"/></head>
<body><nav epub:type="toc" id="toc"><h1>Contents</h1><ol class="toc">
{nav_items}
</ol></nav>
<nav epub:type="landmarks" hidden=""><ol>
{landmarks}
</ol></nav>{f'{chr(10)}<nav epub:type="page-list" hidden=""><ol>{page_list}</ol></nav>' if page_list else ""}</body></html>
"""
    book_id = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, md.get("identifier") or title))
    navpoints = []
    order = 0
    for f in files:
        if not f[4]:
            continue
        order += 1
        sub = ""
        for sid, t in sections[f[1]]:
            if t:
                order += 1
                sub += (f'<navPoint id="np{order}" playOrder="{order}"><navLabel><text>{esc(t)}</text>'
                        f'</navLabel><content src="{f[1]}#{sid}"/></navPoint>')
        navpoints.append(f'<navPoint id="np{order - sub.count("<navPoint")}" playOrder="{order - sub.count("<navPoint")}">'
                         f'<navLabel><text>{esc(f[2])}</text></navLabel><content src="{f[1]}"/>{sub}</navPoint>')
    ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="{book_id}"/><meta name="dtb:depth" content="2"/>
<meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>
<docTitle><text>{esc(title)}</text></docTitle>
<navMap>{''.join(navpoints)}</navMap></ncx>
"""

    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
                '<item id="css" href="style.css" media-type="text/css"/>']
    if cover_jpg:
        manifest.append('<item id="cover-img" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>')
    for name in images:
        manifest.append(f'<item id="{name.replace(".", "_")}" href="images/{name}" media-type="image/png"/>')
    for f in files:
        manifest.append(f'<item id="{f[0]}" href="{f[1]}" media-type="application/xhtml+xml"/>')
    lead = 2 if cover_jpg and tp else (1 if cover_jpg or tp else 0)
    spine = [f'<itemref idref="{f[0]}"/>' for f in files[:lead]]
    spine.append('<itemref idref="nav"/>')
    spine += [f'<itemref idref="{f[0]}"/>' for f in files[lead:]]

    meta = [f'<dc:identifier id="bookid">{book_id}</dc:identifier>', f"<dc:title>{esc(title)}</dc:title>"]
    meta += [f'<dc:creator id="a{k + 1}">{esc(a)}</dc:creator>' for k, a in enumerate(authors)]
    meta.append(f"<dc:language>{lang}</dc:language>")
    if md.get("publisher"):
        meta.append(f"<dc:publisher>{esc(md['publisher'])}</dc:publisher>")
    if md.get("date"):
        meta.append(f"<dc:date>{md['date']}</dc:date>")
    if md.get("subtitle"):
        meta.append(f"<dc:description>{esc(md['subtitle'])}</dc:description>")
    meta.append(f'<meta property="dcterms:modified">{md["modified"]}</meta>')
    if cover_jpg:
        meta.append('<meta name="cover" content="cover-img"/>')
    nl = "\n"
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="{lang}">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
{nl.join(meta)}
</metadata>
<manifest>
{nl.join(manifest)}
</manifest>
<spine toc="ncx">
{nl.join(spine)}
</spine>
</package>
"""

    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        def put(name, data, compress=zipfile.ZIP_DEFLATED):
            zi = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))   # reproducible output
            zi.compress_type = compress
            z.writestr(zi, data)
        put("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        put("META-INF/container.xml", container)
        put("OEBPS/content.opf", opf)
        put("OEBPS/toc.ncx", ncx)
        put("OEBPS/nav.xhtml", nav)
        put("OEBPS/style.css", CSS + (POPUP_CSS if POPUP_NOTES else ""))
        if cover_jpg:
            put("OEBPS/images/cover.jpg", cover_jpg, zipfile.ZIP_STORED)
        for name, data in images.items():
            put(f"OEBPS/images/{name}", data, zipfile.ZIP_STORED)
        for f in files:
            put(f"OEBPS/{f[1]}", f[3])
    if out == "-":
        sys.stdout.buffer.write(buf.getvalue())
        log = sys.stderr
    else:
        with open(out, "wb") as fh:
            fh.write(buf.getvalue())
        log = sys.stdout
    print(f"wrote {out}: {len(files)} documents, {len(images)} figures, {len(exercises)} practices", file=log)
    for f in files:
        if f[4]:
            print("  ", f[2], file=log)


# ====================================================================== verify
def norm_words(t):
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.findall(r"[^\W_]+", t.lower())


def epub_text(path, cls_filter):
    """Text of the EPUB's content documents in spine order. cls_filter: 'body' or 'pull'."""
    z = zipfile.ZipFile(path)
    opf = z.read("OEBPS/content.opf").decode()
    ids = re.findall(r'<itemref idref="([^"]+)"', opf)
    hrefs = dict(re.findall(r'<item id="([^"]+)" href="([^"]+)"', opf))
    out = []
    for i in ids:
        if i in ("nav", "practices", "title", "cover", "index"):   # generated pages (the index is rebuilt)
            continue
        x = z.read("OEBPS/" + hrefs[i]).decode()
        x = re.sub(r"<head>.*?</head>", " ", x, flags=re.S)
        x = re.sub(r'<a (?:epub:type="noteref" )?href="#fnr?\d+"[^>]*>(.*?)</a>', r"\1", x)   # popup note links
        if cls_filter == "pull":
            out += re.findall(r'<p class="pull(?: cap)?">(.*?)</p>', x)
            continue
        if cls_filter == "fn":
            out += re.findall(r'<p class="[^"]*\bfn\b[^"]*">(.*?)</p>', x)
            continue
        x = re.sub(r'<p class="[^"]*\bfn\b[^"]*">.*?</p>', " ", x)   # held footnotes: own stream
        x = re.sub(r'<p class="kind">.*?</p>', " ", x)   # generated practice labels
        x = re.sub(r'<p class="pull(?: cap)?">.*?</p>', " ", x)   # pull quotes, captions: own stream
        x = re.sub(r"<h1>.*?</h1>", lambda m: " " if CFG["chapters"].get("source") == "outline" else m.group(0), x, flags=re.S)
        out.append(x)
    joined = re.sub(r"</?(b|i|em|strong|sup|sub|code)>", "", " ".join(out))   # inline tags split no words
    return norm_words(html.unescape(re.sub(r"<[^>]+>", " ", joined)))


def align(a, b, block=3000):
    """difflib opcodes for long word streams, aligned in overlapping windows.

    One SequenceMatcher over 300k words full of code tokens is quadratic in practice;
    windows keep it linear. Each window commits its opcodes up to the last match that
    ends in its first half, then the next window starts there.
    """
    SM = lambda x, y: difflib.SequenceMatcher(None, x, y, autojunk=False)
    ops, i, j = [], 0, 0
    while True:
        if len(a) - i <= 2 * block:
            ops += [(o, i + a1, i + a2, j + b1, j + b2) for o, a1, a2, b1, b2 in SM(a[i:], b[j:]).get_opcodes()]
            break
        sm = SM(a[i:i + 2 * block], b[j:j + 3 * block])
        # matches starting in the first half, clipped to it (a long run may straddle the middle)
        mb = [(m.a, m.b, min(m.size, block - m.a)) for m in sm.get_matching_blocks() if m.size and m.a < block]
        # don't let a chance match far ahead drag the EPUB side away from the PDF side
        cut = [m for m in mb if abs(m[1] - m[0]) <= block // 2] or mb
        if not cut:   # nothing matches nearby: count this stretch as missing and move on
            ops.append(("delete", i, i + block, j, j))
            i += block
            continue
        ca, cb = cut[-1][0] + cut[-1][2], cut[-1][1] + cut[-1][2]
        for o, a1, a2, b1, b2 in sm.get_opcodes():
            if a1 >= ca and b1 >= cb:
                break
            if a2 > ca or b2 > cb:   # only an equal run can straddle the cut
                a2, b2 = ca, b1 + (ca - a1)
            ops.append((o, i + a1, i + a2, j + b1, j + b2))
        i, j = i + ca, j + cb
    return ops


def ratio(ops, na, nb):
    same = sum(a2 - a1 for o, a1, a2, b1, b2 in ops if o == "equal")
    return 2 * same / (na + nb) if na + nb else 1.0


def vtext(ln):
    """A line's text as the builder outputs it: dingbat fonts dropped, Symbol mapped to Unicode."""
    parts = []
    for sp in ln.spans:
        if sp["font"].startswith("Symbol"):
            parts.append(symbol_text(sp["text"]))
        elif not sp["font"].startswith(SYMBOL_FONTS):
            parts.append(sp["text"])
    return raw_text("".join(parts))


def verify(pdf, cfg, epub):
    global CFG, doc, CUT
    CFG, doc = cfg, open_pdf(pdf)
    CUT = []
    pages = parse_pages(CFG.get("pages"), len(doc))
    labels = set((CFG.get("practices") or {}).get("labels") or [])
    outline = CFG["chapters"].get("source") == "outline"
    pwords, owner, qwords, fwords = [], [], [], []
    promoted = []   # outline books: chapter-title lines that are no bookmark, built as h2
    ostarts = outline_starts(pages) if outline else None
    for pno in pages:
        skip = CFG["table_skip"].get(pno, [])
        figb = figure_bands(pno)
        hidden = lambda l, cy: any(a <= cy <= c for a, c in skip) or in_band(pno, l.x0, l.y0, l.x1, l.y1, figb, l.text)
        plines = page_lines(pno)
        if column_gutter(pno):
            column_flow(plines, column_gutter(pno), lay(pno, "left"))
        order = {id(l): (k, 0) for k, l in enumerate(reading_sorted(plines))}   # the builder's reading order
        label_re = CFG.get("page_label")
        for l in plines:   # endnote "PAGE 12" labels are read just before the note beside them
            if label_re and re.match(label_re, raw_text(l.text).strip()) and l.spans[0]["size"] < 9:
                tgt = next((o for o in plines if o is not l and abs(o.y0 - l.y0) < 4 and o.x0 > l.x1), None)
                if tgt is not None:
                    order[id(l)] = (order[id(tgt)][0], -1)
        fr = CFG.get("footnote_role")
        feet = set()
        if fr:
            def vis(l):
                cy = (l.y0 + l.y1) / 2
                return not hidden(l, cy) and classify(l) not in (None, "skip")
            roles = {id(l): classify(l) for l in plines}
            low = max((l.y1 for l in plines if roles[id(l)] != fr and vis(l)), default=None)
            low = max([low] + [a for a, c in figure_bands(pno)] +
                      [t["y"][0] for t in CFG["tables"].get(pno, [])], default=None) if low is not None else None
            feet = {id(l) for l in plines if roles[id(l)] == fr and low is not None and l.y0 > low and vis(l)}
        pq = []
        for ln in sorted(plines, key=lambda l: order[id(l)]):
            if id(ln) in feet:
                fwords += norm_words(vtext(ln).replace("- ", "-"))
                continue
            cy = (ln.y0 + ln.y1) / 2
            if hidden(ln, cy):
                continue
            t = vtext(ln)
            role = classify(ln)
            in_table = any(tb["y"][0] <= cy <= tb["y"][1] for tb in CFG["tables"].get(pno, []))
            if role == "skip":
                continue   # skipped furniture (e.g. a rotated running head) even inside a table band
            if role == "chapter-number":
                t = chapter_num(t) or t   # shown as digits in the EPUB heading
            if not in_table:
                if role in (None, "skip"):
                    continue
                if outline and role == "chapter-number":
                    continue
                if outline and role == "chapter-title":
                    if bookmarked(t, ostarts):
                        continue
                    promoted.append((pno, t))   # built as a section head: its words are in the text
                if role == "pull":
                    pq.append(ln)
                    continue
                if t.strip() in labels:
                    continue
            ws = norm_words(t.replace("- ", "-"))
            pwords += ws
            owner += [pno] * len(ws)
        # pull lines in reading order: by baseline (within 3pt), then left to right
        pq.sort(key=lambda l: l.y0)
        rows = []
        for ln in pq:
            if rows and abs(ln.y0 - rows[-1][0].y0) < 3:
                rows[-1].append(ln)
            else:
                rows.append([ln])
        for r in rows:
            for ln in sorted(r, key=lambda l: l.x0):
                qwords += norm_words(vtext(ln).replace("- ", "-"))

    ewords = epub_text(epub, "body")
    ops = align(pwords, ewords)
    problems = 0
    print(f"text: pdf words {len(pwords)}  epub words {len(ewords)}  similarity {ratio(ops, len(pwords), len(ewords)):.5f}")
    by_page = defaultdict(list)
    for op, a1, a2, b1, b2 in ops:
        if op == "equal" or "".join(pwords[a1:a2]) == "".join(ewords[b1:b2]):
            continue  # only spacing/hyphenation differs
        pg = owner[min(a1, len(owner) - 1)] if owner else 0
        by_page[pg].append((op, pwords[a1:a2], ewords[b1:b2]))
    for pg in sorted(by_page):
        ops = by_page[pg]
        if pg in CFG["tables"]:
            # rewritten tables reorder words on purpose: only words that vanished are a problem
            gone = Counter(w for _, a, _ in ops for w in a)
            gone.subtract(Counter(w for _, _, b in ops for w in b))
            missing = [w for w, k in gone.items() for _ in range(k) if k > 0]
            added = Counter({w: -k for w, k in gone.items() if k < 0})
            extra = ", ".join(f"{w}x{k}" for w, k in added.most_common(6))
            print(f"  p{pg:3d} table rewrite: {len(ops)} reorderings"
                  + (f"; template words added: {extra}" if extra else "")
                  + (f"; MISSING: {' '.join(missing)[:120]}" if missing else ""))
            problems += bool(missing)
            continue
        for op, a, b in ops:
            problems += 1
            print(f"  p{pg:3d} {op:7s} PDF[{' '.join(a)[:70]}]  EPUB[{' '.join(b)[:70]}]")

    ewq = epub_text(epub, "pull")
    sq = difflib.SequenceMatcher(None, qwords, ewq, autojunk=False)
    qprob = [o for o in sq.get_opcodes() if o[0] != "equal"
             and "".join(qwords[o[1]:o[2]]) != "".join(ewq[o[3]:o[4]])]
    # a caption shown right under its picture (not after the paragraph) moves within this
    # stream: changes whose letters all reappear elsewhere in it are moves (and line-end
    # hyphens rejoined), not losses
    gone = Counter("".join(w for o in qprob for w in qwords[o[1]:o[2]]))
    gone.subtract(Counter("".join(w for o in qprob for w in ewq[o[3]:o[4]])))
    if not any(gone.values()):
        qprob = []
    else:   # some real change too: drop only the pieces that turn up again elsewhere
        dels = "".join(w for o in qprob for w in qwords[o[1]:o[2]])
        ins = "".join(w for o in qprob for w in ewq[o[3]:o[4]])
        qprob = [o for o in qprob
                 if not ("".join(qwords[o[1]:o[2]]) in ins and "".join(ewq[o[3]:o[4]]) in dels
                         and (o[2] - o[1] >= 3 or o[4] - o[3] >= 3))]
    print(f"pull quotes: pdf words {len(qwords)}  epub words {len(ewq)}  differences {len(qprob)}")
    for op, a1, a2, b1, b2 in qprob:
        print(f"  {op:7s} PDF[{' '.join(qwords[a1:a2])[:70]}]  EPUB[{' '.join(ewq[b1:b2])[:70]}]")
    if fwords:
        ewf = epub_text(epub, "fn")
        sf = difflib.SequenceMatcher(None, fwords, ewf, autojunk=False)
        fprob = [o for o in sf.get_opcodes() if o[0] != "equal"
                 and "".join(fwords[o[1]:o[2]]) != "".join(ewf[o[3]:o[4]])]
        if POPUP_NOTES and fprob:   # pop-up notes sit at the end of their chapter: moves, not losses
            gone = Counter("".join(w for o in fprob for w in fwords[o[1]:o[2]]))
            gone.subtract(Counter("".join(w for o in fprob for w in ewf[o[3]:o[4]])))
            if not any(gone.values()):
                fprob = []
            else:
                dels = "".join(w for o in fprob for w in fwords[o[1]:o[2]])
                ins = "".join(w for o in fprob for w in ewf[o[3]:o[4]])
                fprob = [o for o in fprob
                         if not ("".join(fwords[o[1]:o[2]]) in ins and "".join(ewf[o[3]:o[4]]) in dels)]
        print(f"footnotes ({'pop-up notes' if POPUP_NOTES else 'moved after their paragraph'}): pdf words {len(fwords)}  epub words {len(ewf)}  "
              f"differences {len(fprob)}")
        for op, a1, a2, b1, b2 in fprob:
            print(f"  {op:7s} PDF[{' '.join(fwords[a1:a2])[:70]}]  EPUB[{' '.join(ewf[b1:b2])[:70]}]")
        qprob = qprob + fprob
    # lines dropped by layout.top/bottom that look like body text, not running heads or folios
    key = lambda t: re.sub(r"\b[ivxlc]+\b", "#", re.sub(r"\d+", "#", t.lower()))
    seen = defaultdict(set)
    for pno, t in CUT:
        seen[key(t)].add(pno)
    folio = re.compile(r"^\d+\s|\s\d+$|\|")
    lost = [(pno, t) for pno, t in CUT if len(seen[key(t)]) < 2 and len(t.split()) >= 6 and not folio.search(t)]
    if lost:
        print(f"WARNING: {len(lost)} line(s) above layout.top / below layout.bottom look like body text, not furniture:")
        for pno, t in lost[:8]:
            print(f"  p{pno:3d} {t[:90]}")
    check_bands(pages)
    if promoted:
        print(f"note: {len(promoted)} chapter-title line(s) match no bookmark: they became section heads (h2), "
              "or plain text on front-matter pages; check the role if that is wrong:")
        for p, t in promoted[:5]:
            print(f"  p{p:3d} {t[:90]}")
    check_contents(epub)
    print("OK: every word is present, in order (tables: every word present)" if not problems and not qprob
          else f"{problems + len(qprob)} difference(s): check that each is an intended restructuring")
    return 0 if not problems and not qprob else 1


def contents_entries():
    """(title, printed page) for each entry of the printed contents pages named in `contents: {pages: ..}`."""
    cfg = CFG.get("contents")
    if not cfg or not cfg.get("pages"):
        return []
    out = []
    leaders = lambda t: re.sub(r"\s*(?:[._·…\ufffd](?:\s?[._·…\ufffd]){3,}|_+(?=[\s\d-]*$)).*$", "", t)   # a leader run and the folio after it
    for pno in parse_pages(str(cfg["pages"]), len(doc)):
        page = doc[pno - 1]
        rows = []
        for b in page_dict(page)["blocks"]:
            for l in b.get("lines", []):
                t = raw_text("".join(sp["text"] for sp in l["spans"])).strip()
                if not t:
                    continue
                if rows and abs(rows[-1][0] - l["bbox"][1]) < 3:   # one entry split across spans
                    rows[-1][1] += " " + t
                else:
                    rows.append([l["bbox"][1], t])
        pending = []   # unnumbered lines above an entry: its title's first line(s), a part head, an author
        for _, t in rows:
            t = re.sub(r"(?<=\S)[\s.·…\ufffd]*[.·…\ufffd]{3,}\s*(?=(\d{1,4}|[ivxlc]{1,7})?$)", " ", t, flags=re.I).strip()   # dot leaders
            m = re.match(r"(.*?)[\s.·…]*\b(\d{1,4}|[ivxlc]{1,7})$", t, re.I)
            if m and len(norm_words(m.group(1))) >= 1 and not re.fullmatch(r"[\d\s.]+", m.group(1)) \
                    and not re.fullmatch(r"(?i)\s*(part|chapter|book|section|appendix)\s*", m.group(1)):   # "PART I" over its title
                title = leaders(m.group(1)).strip(" .")
                out.append((title, m.group(2), [" ".join(pending[i:] + [title]) for i in range(len(pending))]))
                pending = []
            elif re.fullmatch(r"\d{1,4}|[ivxlc]{1,7}", t, re.I):   # a page number set on its own line
                if pending:
                    out.append((leaders(pending[-1]), t, [" ".join(pending[i:]) for i in range(len(pending) - 1)]))
                pending = []
            else:
                pending = (pending + [t])[-3:]
    return out


def check_bands(pages):
    """Running text that a figure band turns into picture: lines of prose inside a band that are not
    drawn inside one of its images or boxes. verify's word count can't see them (band text is out of
    the text stream by design), so they are listed here."""
    found = []
    for pno in pages:
        page = doc[pno - 1]
        for a, c in CFG["figures"].get(pno, []) and figure_bands(pno):
            if [a, c] in math_bands(pno):
                continue
            if band_graphics(page, a, c) is None:
                continue   # a band with no graphics was drawn to picture its text (symbols, bad OCR)
            for x0, y0, x1, y1, t in band_lines(page, a, c):
                if prose_line(t) and in_band(pno, x0, y0, x1, y1, [[a, c]], t) \
                        and not drawn_in(page, x0, y0, x1, y1):
                    found.append((pno, t))
    if found:
        print(f"WARNING: {len(found)} line(s) of running text sit inside figure bands and show only as picture "
              "(shrink or split the band):")
        for pno, t in found[:8]:
            print(f"  p{pno:3d} {t[:90]}")


def check_contents(epub):
    """Every printed contents entry should be a heading in the book: report the ones that aren't."""
    entries = contents_entries()
    if not entries:
        return
    heads = []
    for b in epub_blocks(epub):
        if b["tag"] in ("h1", "h2", "h3", "h4", "h5", "h6"):
            heads.append(" ".join(norm_words(b["text"])))
    nums = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
    strip_num = lambda w: re.sub(rf"^(chapter|part|appendix|section|book)?\s*([\divxlc]+(\.\d+)*|[a-z]|{nums})\s+",
                                 "", w)
    heads += [re.sub(r"^\d+(?=[^\W\d_])", "", h) for h in heads]   # "<span class=num>4</span>Title" reads "4title"
    hs = {strip_num(h) for h in heads} | set(heads)
    squeeze = lambda w: re.sub(r"\s+", "", w)
    hsq = {squeeze(h) for h in hs if len(squeeze(h)) > 3}
    hsq |= {re.sub(rf"^(chapter|part|section|appendix)(\d+|[ivxlc]+|[a-z]|{nums})", "", h) for h in hsq}   # "Appendix APerformance"
    hsq = {h for h in hsq if len(h) > 3}

    def found(title):
        w = " ".join(norm_words(title))
        ws = strip_num(w)
        if not w or w in hs or ws in hs or any(ws and (h.startswith(ws) or ws.startswith(h)) and len(h) > 3
                                               for h in hs):
            return True
        q = squeeze(ws)   # letter-spaced type ("Ac k n o w l e d g m e n t s"), small typos
        q = re.sub(rf"^(chapter|part|section|appendix)(\d+|[ivxlc]+|{nums})(?=[a-z])", "", q)
        if len(q) < 4:
            return False
        if q in hsq or any(h.startswith(q) or q.startswith(h) for h in hsq):
            return True
        return any(abs(len(h) - len(q)) <= max(2, len(q) // 8)
                   and difflib.SequenceMatcher(None, q, h).ratio() >= 0.88 for h in hsq)
    kept = set(parse_pages(CFG.get("pages"), len(doc)))
    labels = printed_labels(list(range(1, len(doc) + 1)))
    pdf_of = defaultdict(list)
    for p, lab in labels.items():
        pdf_of[lab.lower()].append(p)
    missing, dropped, nhead = [], [], 0
    for title, pg, alts in entries:
        sq = squeeze(" ".join(norm_words(title)))
        if sq in ("contents", "tableofcontents", "briefcontents", "contentsataglance"):
            nhead += 1   # the contents page's own running head
            continue
        lead = re.sub(r"^\S{1,2}\s+(?=\S{3})", "", title)   # a stray glyph or marker before the title
        if any(found(t) for t in [title, lead] + alts):
            continue
        if CFG.get("index") and "index" in sq:
            continue   # the printed index, rebuilt as the Index chapter
        pp = pdf_of.get(str(pg).lower(), [])
        if pp and all(p not in kept for p in pp):
            dropped.append((title, pg))   # its page is left out of the book on purpose
        else:
            missing.append((title, pg))
    n = len(entries) - nhead
    print(f"printed contents: {n} entries, {n - len(missing) - len(dropped)} found as headings"
          + (f", {len(dropped)} on pages left out of the book" if dropped else "")
          + f", {len(missing)} missing")
    for title, pg in dropped:
        print(f"  on a page left out: {title[:70]}  (page {pg})")
    for title, pg in missing:
        print(f"  not a heading: {title[:70]}  (page {pg})")


# ======================================================================== diff
BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "li", "td", "th", "dt", "dd", "figcaption", "caption"}
CONTAINER_TAGS = {"aside", "ul", "ol", "blockquote", "table", "figure", "dl", "nav"}
INLINE_KINDS = {"i": "i", "em": "i", "b": "b", "strong": "b", "code": "code", "tt": "code", "sup": "sup"}


class _Blocks(__import__("html.parser").parser.HTMLParser):
    """Block-level pieces of an XHTML document: tag, class, text, inline markup counts, enclosing containers."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.cur, self.skip = [], [], None, 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("head", "script", "style"):
            self.skip += 1
        if tag == "img" and self.cur is None:
            self.out.append({"tag": "img", "cls": "", "text": "", "marks": Counter(), "ctx": self.ctx()})
        if tag in BLOCK_TAGS:
            if self.cur is not None and tag not in ("p",):
                self.end_block()
            if self.cur is None:
                self.cur = {"tag": tag, "cls": a.get("class") or "", "text": "", "marks": Counter(), "ctx": self.ctx()}
        elif tag in INLINE_KINDS and self.cur is not None:
            self.cur["marks"][INLINE_KINDS[tag]] += 1
        if tag in CONTAINER_TAGS or tag in BLOCK_TAGS:
            self.stack.append((tag, a.get("class") or ""))

    def handle_endtag(self, tag):
        if tag in ("head", "script", "style"):
            self.skip = max(0, self.skip - 1)
        if tag in BLOCK_TAGS and self.cur is not None and self.cur["tag"] == tag:
            self.end_block()
        if tag in CONTAINER_TAGS or tag in BLOCK_TAGS:
            for k in range(len(self.stack) - 1, -1, -1):
                if self.stack[k][0] == tag:
                    del self.stack[k:]
                    break

    def handle_data(self, d):
        if self.skip:
            return
        if self.cur is None:
            if d.strip():   # loose text outside any block
                self.out.append({"tag": "text", "cls": "", "text": d, "marks": Counter(), "ctx": self.ctx()})
            return
        self.cur["text"] += d

    def ctx(self):
        return tuple(t for t, c in self.stack if t in CONTAINER_TAGS)

    def end_block(self):
        b, self.cur = self.cur, None
        b["text"] = re.sub(r"\s+", " ", b["text"].replace("­", "")).strip()
        if b["text"]:
            self.out.append(b)


def epub_docs(path):
    """(name, xhtml) of an EPUB's spine documents, nav and cover left out."""
    z = zipfile.ZipFile(path)
    container = z.read("META-INF/container.xml").decode()
    opf_path = re.search(r'full-path="([^"]+)"', container).group(1)
    base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
    opf = z.read(opf_path).decode("utf-8", "replace")
    items = {}
    for tag in re.findall(r"<(?:opf:)?item\b[^>]*>", opf):
        i, h = re.search(r'\bid="([^"]+)"', tag), re.search(r'\bhref="([^"]+)"', tag)
        if i and h:
            items[i.group(1)] = (h.group(1), "nav" in (re.search(r'properties="([^"]*)"', tag) or [None, ""])[1])
    out = []
    for idref in re.findall(r'<(?:opf:)?itemref\b[^>]*idref="([^"]+)"', opf):
        href, is_nav = items.get(idref, (None, True))
        if href is None or is_nav or idref in ("nav", "cover"):
            continue
        from urllib.parse import unquote
        out.append((href, z.read(base + unquote(href)).decode("utf-8", "replace")))
    return out


def epub_blocks(path):
    out = []
    for name, x in epub_docs(path):
        pr = _Blocks()
        pr.feed(x)
        pr.close()
        for b in pr.out:
            b["doc"] = name
        out += pr.out
    return out


def block_kind(b):
    """What a block is, for comparing structure: heading level, list item, code, note, plain paragraph."""
    t = b["tag"]
    if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return t
    if t == "pre":
        return "code block"
    if t == "li" or "li" in b["cls"].split() or "li2" in b["cls"].split():
        return "list item"
    if "aside" in b["ctx"]:
        return "note"
    if t in ("td", "th"):
        return "table cell"
    return {"img": "picture"}.get(t, "paragraph")


def diff_epubs(old, new, show=8, pdf=None):
    a, b = epub_blocks(old), epub_blocks(new)
    key = lambda x: " ".join(norm_words(x["text"]))
    ka, kb = [key(x) for x in a], [key(x) for x in b]
    sm = difflib.SequenceMatcher(None, ka, kb, autojunk=False)
    kinds = defaultdict(list)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for x, y in zip(a[i1:i2], b[j1:j2]):
                if block_kind(x) != block_kind(y):
                    kinds[f"{block_kind(x)} -> {block_kind(y)}"].append(y["text"])
                elif x["marks"] != y["marks"]:
                    for m in ("i", "b", "code", "sup"):
                        if x["marks"][m] != y["marks"][m]:
                            kinds[f"{m} {'added' if y['marks'][m] > x['marks'][m] else 'removed'}"].append(y["text"])
            continue
        wa = " ".join(ka[i1:i2]).split()
        wb = " ".join(kb[j1:j2]).split()
        if wa == wb:   # same words, different block boundaries
            kind = "paragraphs merged" if (i2 - i1) > (j2 - j1) else "paragraph split"
            kinds[kind].append(" | ".join(y["text"][:60] for y in b[j1:j2]) or a[i1]["text"])
            continue
        ws = difflib.SequenceMatcher(None, wa, wb, autojunk=False)
        for o2, p1, p2, q1, q2 in ws.get_opcodes():
            if o2 == "equal":
                continue
            if o2 == "delete":
                kinds["text removed"].append(" ".join(wa[p1:p2]))
            elif o2 == "insert":
                kinds["text added"].append(" ".join(wb[q1:q2]))
            else:
                kinds["text changed"].append(f"{' '.join(wa[p1:p2])}  ->  {' '.join(wb[q1:q2])}")
        if (i2 - i1) != (j2 - j1):
            kinds["paragraphs merged" if (i2 - i1) > (j2 - j1) else "paragraph split"].append(
                " | ".join(y["text"][:60] for y in b[j1:j2]))
    ca, cb = Counter(block_kind(x) for x in a), Counter(block_kind(x) for x in b)
    print(f"blocks: {len(a)} -> {len(b)}")
    for k in sorted(set(ca) | set(cb)):
        if ca[k] != cb[k]:
            print(f"  {k:12s} {ca[k]:6d} -> {cb[k]:6d}")
    ma, mb = sum((x["marks"] for x in a), Counter()), sum((x["marks"] for x in b), Counter())
    for m in ("i", "b", "code", "sup"):
        if ma[m] != mb[m]:
            print(f"  <{m}> {ma[m]:6d} -> {mb[m]:6d}")
    if not kinds:
        print("no differences in text or structure")
        return 0
    for k, v in sorted(kinds.items(), key=lambda kv: (not kv[0].startswith("text"), -len(kv[1]))):
        print(f"\n{k}: {len(v)}")
        for e in v[:show]:
            print(f"    {e[:150]}")
    return 1


# ======================================================================== lint
def lint(epub, show=6):
    """Structural checks on the built text: the faults verify can't see, without rendering."""
    z = zipfile.ZipFile(epub)
    opf = z.read("OEBPS/content.opf").decode()
    hrefs = dict(re.findall(r'<item id="([^"]+)" href="([^"]+)"', opf))
    blocks = []   # (file, tag, class, plain text)
    for i in re.findall(r'<itemref idref="([^"]+)"', opf):
        if i in ("nav", "practices", "title", "cover", "index"):
            continue
        x = z.read("OEBPS/" + hrefs[i]).decode()
        x = re.sub(r"<head>.*?</head>", "", x, flags=re.S)
        x = re.sub(r"<(/?)(ul|ol)\b[^>]*>", "", x)
        for tag, attrs, body in re.findall(r"<(p|h[1-4]|pre|li)(\s[^>]*)?>(.*?)</\1>", x, flags=re.S):
            cls = re.search(r'class="([^"]*)"', attrs)
            t = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
            if tag == "li":   # list items are paragraphs with class li for these checks
                tag, cls = "p", re.match(r"(.*)", ((cls.group(1) if cls else "") + " li"))
            blocks.append((hrefs[i], tag, cls.group(1) if cls else "", t))
    found = defaultdict(list)
    END = tuple('.!?:;"\u201d\u2019)]\u2026*')
    for k, (f, tag, cls, t) in enumerate(blocks):
        if tag == "p" and t and k + 1 < len(blocks):
            nf, ntag, ncls, nt = blocks[k + 1]
            DEF = r"\S[^\u2014\u2013]{0,60}?\s[\u2014\u2013]\s"   # "term — description" entries
            if (ntag == "p" and nf == f and nt[:1].islower() and not t.endswith(END)
                    and "li" not in ncls and "code" not in ncls and "pull" not in cls + ncls and "label" not in cls
                    and not (re.match(DEF, nt) and re.match(DEF, t))
                    and not (len(t) < 50 and len(nt.split(". ")[0]) < 50)):   # table rows, verse, word lists
                found["split mid-sentence"].append(f"{f}: ...{t[-40:]} | {nt[:40]}...")
        if tag == "p" and len(t) > 3000:
            found["very long paragraph (merged?)"].append(f"{f}: {len(t)} chars: {t[:60]}...")
        if tag.startswith("h") and len(t) > 120:
            found["overlong heading"].append(f"{f}: {t[:80]}...")
        if tag.startswith("h") and t.endswith((",", " and", " the", " of", " a")):
            found["heading cut mid-phrase"].append(f"{f}: {t[-60:]}")
        if tag == "p" and len(t) <= 2 and not t.isdigit() and t not in ("*", "\u2022"):
            found["stray fragment"].append(f"{f}: {t!r}")
    counts = Counter(t for f, tag, cls, t in blocks if tag == "p" and 3 < len(t) < 60 and "label" not in cls)
    for t, n in counts.items():
        if n >= 5 and not re.fullmatch(r"[\W\d]+", t):
            found["repeated short paragraph (running head?)"].append(f"{n}x {t}")
    print(f"lint: {len(blocks)} blocks")
    for kind, items in found.items():
        print(f"{kind}: {len(items)}")
        for it in items[:show]:
            print(f"  {it[:150]}")
    if not found:
        print("lint: nothing suspicious")


# ===================================================================== inspect
def inspect(pdf, cfg, pno, png):
    global CFG, doc
    CFG, doc = cfg, open_pdf(pdf)
    page = doc[pno - 1]
    print(f"page {pno}  size {page.rect.width:.0f}x{page.rect.height:.0f}  "
          f"layout top={lay(pno, 'top')} bottom={lay(pno, 'bottom')} left={lay(pno, 'left')} "
          f"center={lay(pno, 'center')}")
    for a, b in CFG["figures"].get(pno, []):
        print(f"  figure band y {a}-{b}")
    for a, b in math_bands(pno):
        print(f"  formula band y {a}-{b} (found from maths fonts)")
    for tb in CFG["tables"].get(pno, []):
        print(f"  table band y {tb['y'][0]}-{tb['y'][1]} cols {tb['cols']}")
    top, bottom = lay(pno, "top"), lay(pno, "bottom")
    for b in page_dict(page)["blocks"]:
        for l in b.get("lines", []):
            spans = [s for s in l["spans"] if s["text"]]
            if not spans:
                continue
            ln = Line(pno, l["bbox"], spans)
            t = raw_text(ln.text).strip()
            if not t:
                continue
            s = main_span(spans) or spans[0]
            role = "furniture" if (ln.y0 < top or ln.y0 > bottom) else classify(ln)
            fl = ("B" if is_bold(s) else "") + ("I" if is_italic(s) else "")
            print(f"  y{ln.y0:6.1f}-{ln.y1:5.1f} x{ln.x0:6.1f}-{ln.x1:5.1f} {str(role):14s} "
                  f"{s['font'][:22]:22s} {s['size']:5.2f} {fl:2s} {t[:60]}")
    for dr in page.get_drawings():
        r = dr["rect"]
        if r.width > 15 or r.height > 15:
            print(f"  drawing y{r.y0:6.1f}-{r.y1:5.1f} x{r.x0:6.1f}-{r.x1:5.1f}")
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"])
        print(f"  image   y{r.y0:6.1f}-{r.y1:5.1f} x{r.x0:6.1f}-{r.x1:5.1f}")
    if png:
        page.get_pixmap(dpi=110).save(png)
        print(f"rendered {png}")


# ====================================================================== survey
STOPWORDS = {
    "en": "the and of to in is that it for with as was on be by this are not you",
    "tr": "ve bir bu da de ile için ne çok gibi daha olarak ama kadar sonra değil",
    "de": "der die und das ist nicht ein eine mit sich auf für den von dem zu",
    "fr": "le la les et des est une pour dans que qui pas sur avec du au",
    "es": "el la los las y que de en es por con para una del se no",
    "it": "il di che e la per un una non sono della con del le gli",
    "nl": "de het een en van is dat niet op te zijn met voor die",
}


NOTE_WORD = re.compile(r"(?i)(note|tip|warning|caution|important|key points?|remember|hint|danger|info(rmation)?|"
                       r"sidebar|aside|example|exercise|try it|did you know\??|best practice|pitfall)[:.]?")


def survey_extras(keep, dropped, lvl1, left, right):
    """Suggestions survey adds to the draft: the printed index, two-column pages, drawn tables."""
    out = []
    n = len(doc)
    # the printed index: an outline entry or a dropped run of pages near the end that starts with "Index"
    ix = next((pg for lvl, t, pg in lvl1 if re.match(r"(?i)\s*(subject |general )?index\b", t)), None)
    if ix is None:
        for p in range(max(1, n - 60), n + 1):
            if re.match(r"(?is)\s*(\d+\s+)?i\s*n\s*d\s*e\s*x\b", doc[p - 1].get_text()[:60]):
                ix = p
                break
    if ix:
        dset = {p for p, _ in dropped}
        end = ix
        while end + 1 <= n and (end + 1 in dset or end + 1 > max(keep or [0])) and len(
                re.findall(r"\d{1,4}\s*$", doc[end].get_text(), re.M)) >= 10:
            end += 1
        out.append(f'index: {{pages: "{ix}-{end}"}}   # CHECK the range: the printed index, rebuilt with linked page numbers')
    # the printed contents near the front: verify checks each of its entries is a heading
    cpages = [p for p, why in dropped if p <= max(40, n // 10) and re.search(r"(?i)contents", why)]
    if cpages:
        out.append(f'contents: {{pages: "{cpages[0]}-{cpages[-1]}"}}   # printed contents: verify checks every entry is a heading')
    # two-column body pages
    cols = []
    for p in keep:
        page = doc[p - 1]
        W = page.rect.width
        ls = [l for b in page_dict(page)["blocks"] for l in b.get("lines", [])
              if len(raw_text("".join(sp["text"] for sp in l["spans"])).strip()) > 25]
        if len(ls) < 16:
            continue
        mid = W / 2
        lc = [l for l in ls if l["bbox"][2] < mid + 5]
        rc = [l for l in ls if l["bbox"][0] > mid - 5]
        span = [l for l in ls if l["bbox"][0] < mid - 20 and l["bbox"][2] > mid + 20]
        if len(lc) >= 8 and len(rc) >= 8 and len(span) <= 2:
            cols.append((p, round((max(l["bbox"][2] for l in lc) + min(l["bbox"][0] for l in rc)) / 2)))
    if len(cols) >= 2:
        g = Counter(x for _, x in cols).most_common(1)[0][0]
        pages = [p for p, x in cols if abs(x - g) < 15]
        rng = []
        for p in pages:
            if rng and p == rng[-1][1] + 1:
                rng[-1][1] = p
            else:
                rng.append([p, p])
        spec = ",".join(f"{a}" if a == b else f"{a}-{b}" for a, b in rng)
        out.append(f'columns: {{"{spec}": {g}}}   # CHECK: pages set in two columns, gutter at x={g}')
    else:
        out.append("columns: {}   # pages set in two columns: {\"12-40\": 306} (gutter x)")
    # drawn tables: three or more full-width rules over a band of text
    cands = []
    for p in keep:
        page = doc[p - 1]
        rules = sorted({(round(d["rect"].y0), round(d["rect"].x0), round(d["rect"].x1)) for d in page.get_drawings()
                        if d["rect"].height < 1.5 and d["rect"].width > 0.5 * (right - left)})
        if len(rules) < 3:
            continue
        ys = [y for y, _, _ in rules]
        y0, y1 = ys[0], ys[-1]
        if y1 - y0 < 30:
            continue
        inside = [l for b in page_dict(page)["blocks"] for l in b.get("lines", [])
                  if y0 < l["bbox"][1] < y1]
        rows = defaultdict(list)   # cells side by side on one row
        for l in inside:
            rows[round(l["bbox"][1] / 3)].append(round(l["bbox"][0]))
        multi = [sorted(v) for v in rows.values() if len(v) >= 2 and max(v) - min(v) > 40]
        xs = Counter(round(x / 4) * 4 for v in multi for x in v)
        colx = sorted(x for x, c in xs.items() if c >= 3)
        if len(multi) >= 3 and len(colx) >= 2:
            cands.append(f"#   table candidate p{p}: y [{y0 - 2}, {y1 + 2}], column x {colx}")
    out += cands[:60]
    return out


def guess_language(rows):
    """Most likely language of the body text, by stopword counts."""
    words = Counter(w for r in rows for w in r[5].lower().split())
    score = {lang: sum(words[w] for w in ws.split()) for lang, ws in STOPWORDS.items()}
    return max(score, key=score.get) if any(score.values()) else "en"


def survey(pdf, out):
    global doc
    doc = open_pdf(pdf)
    n = len(doc)
    toc = doc.get_toc()
    lvl1 = [t for t in toc if t[0] == 1]

    # pages the outline names as the cover, the contents or the index are dropped up front: the
    # engine rebuilds those (cover image, nav, linked index). Every other page is part of the book.
    DROP_RE = re.compile(r"^(cover|front cover|contents|table of contents|brief contents|index)\b", re.I)
    outline_drop = {}
    for k, (lvl, ttl, pg) in enumerate(lvl1):
        nxt = lvl1[k + 1][2] if k + 1 < len(lvl1) else pg + 1
        if DROP_RE.match(ttl.strip()) and pg > 0:
            last = pg + 1 if re.match(r"(front |back )?cover", ttl.strip(), re.I) else max(pg + 1, nxt)
            for p in range(pg, last):
                outline_drop[p] = f"outline entry '{ttl.strip()}'"

    rows = []   # (pno, y0, y1, x0, x1, text, font, size)
    mono_in, mono_own = Counter(), Counter()   # monospace characters inside prose lines / in lines of their own
    for pno in range(1, n + 1):
        page = doc[pno - 1]
        for b in page_dict(page)["blocks"]:
            for l in b.get("lines", []):
                spans = [s for s in l["spans"] if s["text"]]
                prose = any(not MONO_RE.search(x["font"]) and re.search(r"[^\W\d_]{3}", x["text"]) for x in spans)
                for x in spans:
                    if MONO_RE.search(x["font"]):
                        (mono_in if prose else mono_own)[(x["font"], round(x["size"], 1))] += len(x["text"].strip())
                s = main_span(spans)
                if s is None:
                    continue
                t = raw_text("".join(x["text"] for x in spans)).strip()
                if not t:
                    continue
                rows.append((pno, l["bbox"][1], l["bbox"][3], l["bbox"][0], l["bbox"][2], t,
                             s["font"], round(s["size"], 1), s["flags"]))
    if not rows:
        sys.exit("no text found: this looks like a scanned PDF; run OCR first (e.g. ocrmypdf)")
    H = doc[min(n - 1, n // 2)].rect.height
    W = doc[min(n - 1, n // 2)].rect.width

    # running heads and folios: text repeated on many pages near the top/bottom edge
    def norm(t):
        return re.sub(r"\d+", "#", t.lower()).strip()
    edge = [r for r in rows if r[1] < H * 0.12 or r[1] > H * 0.86]
    freq = Counter()
    for r in edge:
        freq[(norm(r[5]), r[1] < H / 2)] += 1
    furniture = [r for r in edge if re.fullmatch(r"[#ivxlc]+", norm(r[5]))
                 or freq[(norm(r[5]), r[1] < H / 2)] >= max(3, n * 0.08)]
    fset = set(id(r) for r in furniture)
    tops = [r[2] for r in furniture if r[1] < H / 2]
    bots = [r[1] for r in furniture if r[1] >= H / 2]
    top = round(statistics.quantiles(tops, n=20)[-1] + 1) if len(tops) > 2 else 0
    bottom = round(statistics.quantiles(bots, n=20)[0] - 1) if len(bots) > 2 else round(H)
    content = [r for r in rows if id(r) not in fset and top <= r[1] <= bottom]

    # pages: skip the cover, blank pages and printed TOC/index pages (page refs are meaningless)
    keep, dropped = [], []
    for pno in range(2, n + 1):
        lines = [r for r in content if r[0] == pno]
        if pno in outline_drop:
            dropped.append((pno, outline_drop[pno]))
            continue
        if not lines:
            pix = doc[pno - 1].get_pixmap(dpi=24, colorspace=pymupdf.csGRAY)
            if sum(1 for b in pix.samples if b < 190) < 0.004 * len(pix.samples):
                dropped.append((pno, "blank"))
                continue
            keep.append(pno)   # a picture page (frontispiece, figure, part divider): band it in `figures`
            continue
        refs = sum(1 for r in lines if re.search(r"(\s|\.)\d{1,3}(,\s*\d{1,3})*$", r[5]))
        head = " ".join(r[5] for r in sorted(lines, key=lambda r: r[1])[:2]).lower()
        if len(lines) >= 8 and refs / len(lines) > 0.5 and not re.match(r"(list of|figures|tables|illustrations)", head):
            dropped.append((pno, "looks like a contents/index page"))
            continue
        keep.append(pno)
    kset = set(keep)
    content = [r for r in content if r[0] in kset]

    styles = defaultdict(lambda: {"chars": 0, "lines": 0, "pages": set(), "samples": [], "lens": [],
                                  "outline_hits": 0, "per_page": Counter(), "flags": 0, "inline": 0})
    by_page = defaultdict(list)
    for r in content:
        by_page[r[0]].append(r)
    starts = defaultdict(list)
    for lvl, ttl, pg in lvl1:
        starts[pg].append(set(norm_words(ttl)))
    for r in content:
        st = styles[(r[6], r[7])]
        st["flags"] = r[8]
        if MONO_RE.search(r[6]) and any(o is not r and not MONO_RE.search(o[6]) and o[1] < r[2] - 1 and o[2] > r[1] + 1
                                        and (-2 < r[3] - o[4] < 15 or -2 < o[3] - r[4] < 15) for o in by_page[r[0]]):
            st["inline"] += 1   # shares its row with prose
        st["chars"] += len(r[5])
        st["lines"] += 1
        st["pages"].add(r[0])
        st["per_page"][r[0]] += 1
        st["lens"].append(len(r[5]))
        ws = set(norm_words(r[5]))
        if ws and any(ws <= t for p in (r[0], r[0] - 1, r[0] + 1) for t in starts.get(p, [])):
            st["outline_hits"] += 1
        if len(st["samples"]) < 3 and len(r[5]) > 3 and not any(r[5][:20] == x[1][:20] for x in st["samples"]):
            st["samples"].append((r[0], r[5]))
    (bfont, bsize), _ = max(styles.items(), key=lambda kv: kv[1]["chars"])
    family = re.split(r"[-,]", bfont)[0]

    # the style whose lines spell out the outline's chapter titles is the chapter title
    big = [(k, v) for k, v in styles.items() if k[1] >= bsize * 1.15 and v["outline_hits"] >= 3]
    title_style = max(big, key=lambda kv: kv[1]["outline_hits"])[0] if big else None

    # column edges from body lines, separately for odd and even pages (mirrored margins)
    def edges(par):
        sel = [r for r in content if r[6] == bfont and r[7] == bsize and r[0] % 2 == par and len(r[5]) > 40]
        if not sel:
            return None, None
        xs = Counter(round(r[3]) for r in sel)
        x1 = sorted(round(r[4]) for r in sel)
        return xs.most_common(1)[0][0], x1[int(len(x1) * 0.9)]
    lo, ro = edges(1)
    le, re_ = edges(0)
    if lo is None:
        lo, ro = le, re_
    if le is None:
        le, re_ = lo, ro
    mirrored = abs(lo - le) > 3

    def guess(key, st):
        font, size = key
        avg = statistics.mean(st["lens"])
        rel = size / bsize
        italic, bold, _ = font_style(font, st["flags"])
        same_family = font.split("-")[0] == family or font.startswith(family)
        npages = len(st["pages"])
        per_page = st["lines"] / max(1, npages)
        if rel >= 2.0 and avg <= 2.5:
            return "dropcap", "max_len: 2"
        if st["samples"] and all(NOTE_WORD.fullmatch(t.strip()) for _, t in st["samples"]):
            return "label", None
        if MONO_RE.search(font) and font != bfont and mono_in[key] >= mono_own[key] and not (bold and rel >= 0.95):
            return "body", None   # monospace inside prose lines: inline code, marked <code> by itself
        if MONO_RE.search(font) and font != bfont:
            return "code", None
        if key == title_style:
            return "chapter-title", None
        if rel >= 1.6 and all(re.fullmatch(r"[\dIVXivx]+", t) for _, t in st["samples"]):
            return "chapter-number", None
        if rel >= 1.25 and italic and per_page >= 2 and avg < 45:
            return "pull", None
        if rel >= 1.6 and title_style is None:
            return "chapter-title", None
        if rel >= 1.15:
            return "h2", None
        if bold and rel >= 0.95 and avg < 70:
            return "h3", None
        if rel <= 0.82:
            return "tiny", None
        if rel <= 0.94:
            return "small", None
        if not same_family and st["chars"] > 2000 and npages > 3:
            return "alt", None
        return "body", None

    ordered = sorted(styles.items(), key=lambda kv: (-kv[0][1], -kv[1]["chars"]))
    rules = []
    for key, st in ordered:
        if st["chars"] < 20 or (len(st["pages"]) == 1 and st["lines"] <= 3):
            continue   # one-off lines fall through to the default (body)
        role, extra = guess(key, st)
        if role == "body" and key[0] == bfont:
            continue
        rules.append((key[0], key[1], role, extra, st))

    def ranges(ps):
        out, i = [], 0
        while i < len(ps):
            j = i
            while j + 1 < len(ps) and ps[j + 1] == ps[j] + 1:
                j += 1
            out.append(str(ps[i]) if i == j else f"{ps[i]}-{ps[j]}")
            i = j + 1
        return ",".join(out)

    # figures: embedded images on kept pages; vector drawings are listed as candidates only
    figs, cands = {}, []
    for pno in keep:
        page = doc[pno - 1]
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"])
            if r.width < 30 or r.height < 30 or r.y1 < top or r.y0 > bottom:
                continue
            if r.width * r.height > 0.8 * W * H:
                continue
            if r.width < 60 and r.height < 60 and any(
                    b[0] > r.x1 and b[1] < r.y1 and b[3] > r.y0 and b[4].strip()
                    for b in page.get_text("blocks")):
                continue   # a note/tip icon beside its text: a band here would hide the text
            figs.setdefault(pno, []).append([round(max(r.y0 - 4, top)), round(min(r.y1 + 4, bottom))])
        shapes = [d["rect"] for d in page.get_drawings() if d["rect"].height > 15 and d["rect"].width > 15]
        if len(shapes) >= 3:
            y0, y1 = min(r.y0 for r in shapes), max(r.y1 for r in shapes)
            cands.append(f"p{pno} y {y0:.0f}-{y1:.0f} ({len(shapes)} shapes)")

    md = doc.metadata or {}
    ttl = (md.get("title") or "").strip()
    sub = ""
    if ":" in ttl:
        ttl, sub = [x.strip() for x in ttl.split(":", 1)]
    authors = [a.strip() for a in re.split(r",| and |;|&", md.get("author") or "") if a.strip()]
    use_outline = len(lvl1) >= 3 and title_style is None
    foot = None
    for font, size, role, extra, st in rules:
        if role in ("tiny", "small"):
            sel = [r for r in content if r[6] == font and r[7] == size]
            if len(sel) >= 5 and sum(r[1] > top + 0.6 * (bottom - top) for r in sel) / len(sel) > 0.85:
                foot = foot or role

    def q(s):
        return yaml.safe_dump(s, default_style='"', width=1000).strip()

    def cm(s):   # text safe inside a YAML comment: one line, no control characters
        return re.sub(r"\s+", " ", PRIVATE_RE.sub(" ", str(s))).strip()

    o = []
    o.append(f"# pagefree config drafted by `survey` for {pdf.split('/')[-1]} ({n} pages, {W:.0f}x{H:.0f} pt)")
    o.append("# A draft: review it against `inspect` output and rendered pages. See references/config.md.")
    o.append("")
    o.append("metadata:")
    o.append(f"  title: {q(ttl or 'CHECK')}")
    if sub:
        o.append(f"  subtitle: {q(sub)}")
    o.append(f"  authors: [{', '.join(q(a) for a in authors)}]{'' if authors else '   # CHECK'}")
    o.append("  publisher: null   # CHECK (copyright page)")
    o.append("  date: null")
    o.append(f"  language: {guess_language(rows)}")
    o.append(f"  identifier: {q(re.sub(r'[^a-z0-9]+', '-', (ttl or pdf).lower()).strip('-'))}")
    o.append('  modified: "2000-01-01T00:00:00Z"')
    o.append("cover: {page: 1, dpi: 110}")
    o.append("title_page_html: null   # null = generated from metadata; \"\" = no title page")
    o.append("")
    o.append(f"pages: {q(ranges(keep))}")
    for pno, why in dropped:
        o.append(f"#   dropped p{pno}: {cm(why)}")
    o.append("")
    o.append("layout:")
    o.append(f"  top: {top}         # lines starting above this y are running heads")
    o.append(f"  bottom: {bottom}      # lines starting below this y are folios")
    if mirrored:
        o.append(f"  left: {{odd: {lo}, even: {le}}}   # mirrored margins")
        o.append(f"  right: {{odd: {ro}, even: {re_}}}")
    else:
        o.append(f"  left: {lo}         # body text column left edge")
        o.append(f"  right: {ro}")
    o.append("  story_indent: [14, 45]       # mostly-italic lines starting this far right of `left` are stories")
    o.append("  bullet_level2_indent: 50")
    o.append("")
    o.append(f"# body text: {bfont} {bsize}. Rules are tried in order; first match wins; no match = body.")
    o.append("# Roles: body alt small tiny h2 h3 h4 label chapter-title chapter-number dropcap pull practice-title skip")
    o.append("styles:" + ("" if rules else " []"))
    for font, size, role, extra, st in rules:
        ex = f", {extra}" if extra else ""
        o.append(f"  - {{font: {q('^' + re.escape(font) + '$')}, min_size: {size - 0.15:.2f}, "
                 f"max_size: {size + 0.15:.2f}, role: {role}{ex}}}")
        smp = cm(" | ".join(f"p{p}: {t[:45]}" for p, t in st["samples"][:2]))
        o.append(f"    # {st['lines']} lines on {len(st['pages'])} pages: {smp}")
    o.append("")
    checks = [c for c in font_report(doc, keep) if c["check"]]
    o.append("# Italic/bold per font, when the engine's reading of it is wrong: {FontName: {italic: true, bold: false}}.")
    if checks:
        o.append("# CHECK these fonts: run `fonts` and look at fonts.png, then uncomment and correct each entry.")
    o.append("font_styles: {}")
    for c in checks:
        o.append(f"#   {q(c['font'])}: {{italic: {str(c['italic']).lower()}, bold: {str(c['bold']).lower()}}}"
                 f"   # {cm(c['check'])}; p{c['sample'][0]}: {cm(c['sample'][2][:40])}")
    o.append("")
    if use_outline:
        o.append("# No chapter-title style found; chapters start at each level-1 bookmark of the PDF outline.")
        o.append("chapters: {source: outline, level: 1}")
    else:
        o.append("chapters: {source: styles}   # or {source: outline, level: 1} to split at bookmarks")
    for t in lvl1[:80]:
        o.append(f"#   outline p{t[2]}: {cm(t[1])}")
    o.append(f"footnote_role: {foot or 'null'}   # role of footnotes at page bottoms; held until the paragraph ends")
    o.append("front_matter: {title: \"Front Matter\", in_toc: false}")
    o.append("body_start: null   # nav 'Start' landmark: first chapter whose title starts with this")
    o.append("")
    o.append("# Image bands [y0, y1] in points, rendered as pictures; text inside is not reflowed.")
    o.append("figures:" + ("" if figs else " {}"))
    for pno, bands in figs.items():
        o.append(f"  {pno}: {bands}")
    for c in cands:
        o.append(f"#   vector drawing candidate: {cm(c)}")
    o.append("tables: {}")
    for line in survey_extras(keep, dropped, lvl1, min(lo, le), max(ro or 0, re_ or 0)):
        o.append(line)
    o.append("table_skip: {}")
    text = "\n".join(o) + "\n"
    yaml.safe_load(text)   # must parse
    if out and out != "-":
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"wrote {out}")
    else:
        sys.stdout.write(text)


# ======================================================================= fonts
STYLE_HINT = re.compile(r"(?i)ital|obl|slant|kursiv|bold|bd|black|heavy|semi|demi|medium|light|thin|book|regular|roman")


def font_report(d, pages=None):
    """Every text font: its style as the engine reads it, where that came from, a sample line, and a reason
    to look at it (`check`) when the name doesn't state the style the engine settled on."""
    pages = pages or range(1, len(d) + 1)
    chars, sample, flags = Counter(), {}, {}
    for pno in pages:
        for b in page_dict(d[pno - 1])["blocks"]:
            for l in b.get("lines", []):
                for sp in l["spans"]:
                    t = raw_text(sp["text"]).strip()
                    f = sp["font"]
                    if not t or f.startswith(SYMBOL_FONTS) or "Dingbats" in f:
                        continue
                    k = (f, font_style(f, sp["flags"])[:2])   # a cut name can stand for several fonts
                    chars[k] += len(t)
                    flags.setdefault(k, sp["flags"])
                    if len(t) > len(sample.get(k, (0, 0, ""))[2]) and len(sample.get(k, (0, 0, ""))[2]) < 40:
                        sample[k] = (pno, tuple(sp["bbox"]), t)
    out = []
    for k, n in chars.most_common():
        f = k[0]
        it, bd, how = font_style(f, flags[k])
        info = FONT_INFO.get(f) or {}
        named = NAMED_ITALIC.search(f) or BOLD_RE.search(f)
        check = None
        if how == "config":
            pass
        elif info.get("src") == "no descriptor" and not named:
            check = "the PDF records no style for this font"
        elif how in ("descriptor", "suffix"):
            check = f"{'italic' if it else ''}{' and ' if it and bd else ''}{'bold' if bd else ''} only from the {how}"
        elif not named and (ITALIC_SUFFIX.search(f) or BOLD_SUFFIX.search(f)
                            or (STYLE_HINT.search(f) and not re.search(r"(?i)regular|roman|book", f))):
            check = "the name hints at a style the engine did not apply"
        elif not re.search(r"[a-z]{3}", f):
            check = "the name says nothing about the font"
        if check and MONO_RE.search(f) and not (it or bd):
            check = None   # a plain code font
        if check and not re.search(r"[^\W\d_]", sample[k][2]):
            check = None   # symbols only: italic or not makes no difference
        out.append({"font": f, "chars": n, "italic": it, "bold": bd, "how": how or "default",
                    "src": info.get("src", "not embedded"), "sample": sample[k], "check": check})
    return out


def fonts(pdf, cfg, png, show_all):
    global CFG, doc
    CFG, doc = cfg, open_pdf(pdf)
    pages = parse_pages(cfg.get("pages"), len(doc)) if cfg else None
    rep = font_report(doc, pages)
    for c in rep:
        st = ("italic" if c["italic"] else "") + (" bold" if c["bold"] else "")
        print(f"{'CHECK' if c['check'] else '     '} {c['font'][:34]:34s} {c['chars']:8d} chars  "
              f"{st.strip() or 'regular':12s} from {c['how']:10s} [{c['src']}]"
              + (f"  <- {c['check']}" if c["check"] else ""))
    sel = [c for c in rep if show_all or c["check"]]
    if not png or not sel:
        return
    row = 46
    sheet = pymupdf.open()
    pg = sheet.new_page(width=720, height=row * len(sel) + 10)
    for k, c in enumerate(sel):
        pno, bb, _ = c["sample"]
        st = ("italic" if c["italic"] else "") + (" bold" if c["bold"] else "")
        y = 10 + k * row
        pg.insert_text((8, y + 10), f"{c['font']}: engine reads it as {st.strip() or 'regular'} "
                       f"({c['how']}), sample from p{pno}", fontsize=8, color=(0.4, 0.4, 0.4))
        clip = pymupdf.Rect(bb) + (-2, 0, 2, 0)
        clip.x1 = min(clip.x1, clip.x0 + 700 * clip.height / 30)
        scale = 30 / clip.height
        r = pymupdf.Rect(8, y + 13, 8 + clip.width * scale, y + 13 + clip.height * scale)
        pg.show_pdf_page(r, doc, pno - 1, clip=clip)
    pg.get_pixmap(dpi=150).save(png)
    print(f"{len(sel)} sample lines -> {png}")


# ====================================================================== render
def render(epub, outdir, size, per_sheet):
    import os
    os.makedirs(outdir, exist_ok=True)
    w, h = (float(x) for x in size.split("x"))
    pdf = os.path.join(outdir, "rendered.pdf")
    cmd = ["ebook-convert", epub, pdf, "--custom-size", size, "--unit", "inch",
           "--pdf-default-font-size", "13", "--pdf-page-margin-left", "8", "--pdf-page-margin-right", "8",
           "--pdf-page-margin-top", "8", "--pdf-page-margin-bottom", "8"]
    for attempt in range(3):   # calibre's headless renderer occasionally crashes; it is not the book
        if subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            break
    else:
        sys.exit("ebook-convert failed 3 times: " + " ".join(cmd))
    d = pymupdf.open(pdf)
    cols = 4
    rows = max(1, per_sheet // cols)
    pw, ph = 300, int(300 * h / w)
    sheets = 0
    for start in range(0, len(d), cols * rows):
        sheet = pymupdf.open()
        pg = sheet.new_page(width=cols * pw, height=rows * (ph + 14))
        for k in range(cols * rows):
            i = start + k
            if i >= len(d):
                break
            r = pymupdf.Rect((k % cols) * pw, (k // cols) * (ph + 14) + 14,
                             (k % cols + 1) * pw, (k // cols + 1) * (ph + 14))
            pg.draw_rect(r, color=(0.6, 0.6, 0.6), width=0.5)
            pg.show_pdf_page(r, d, i)
            pg.insert_text((r.x0 + 4, r.y0 - 3), f"{i + 1}", fontsize=10)
        sheets += 1
        pg.get_pixmap(dpi=110).save(os.path.join(outdir, f"sheet{sheets:03d}.png"))
    print(f"{len(d)} screen pages -> {sheets} contact sheets in {outdir} (rendered.pdf has full pages)")


# ========================================================================= cli
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("survey")
    s.add_argument("pdf")
    s.add_argument("-o", "--out")
    s = sub.add_parser("inspect")
    s.add_argument("pdf")
    s.add_argument("-c", "--config", required=True)
    s.add_argument("-p", "--page", type=int, required=True)
    s.add_argument("--png")
    s = sub.add_parser("fonts")
    s.add_argument("pdf")
    s.add_argument("-c", "--config")
    s.add_argument("--png", help="write one sample line per font to check, as an image")
    s.add_argument("--all", action="store_true", help="sample every font, not only the ones to check")
    s = sub.add_parser("build")
    s.add_argument("pdf")
    s.add_argument("-c", "--config", required=True)
    s.add_argument("-o", "--out", required=True, help="output .epub, or - for stdout")
    s = sub.add_parser("verify")
    s.add_argument("pdf")
    s.add_argument("-c", "--config", required=True)
    s.add_argument("epub")
    s = sub.add_parser("diff", help="what changed between two builds of a book")
    s.add_argument("old")
    s.add_argument("new")
    s.add_argument("--show", type=int, default=8)
    s = sub.add_parser("lint")
    s.add_argument("epub")
    s.add_argument("--show", type=int, default=6)
    s = sub.add_parser("render")
    s.add_argument("epub")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--size", default="3x5", help="screen size in inches, WxH")
    s.add_argument("--per-sheet", type=int, default=12)
    a = ap.parse_args()
    if a.cmd == "survey":
        survey(a.pdf, a.out)
    elif a.cmd == "inspect":
        inspect(a.pdf, load_config(a.config), a.page, a.png)
    elif a.cmd == "fonts":
        fonts(a.pdf, load_config(a.config) if a.config else None, a.png, a.all)
    elif a.cmd == "build":
        build(a.pdf, load_config(a.config), a.out)
    elif a.cmd == "verify":
        sys.exit(verify(a.pdf, load_config(a.config), a.epub))
    elif a.cmd == "diff":
        sys.exit(diff_epubs(a.old, a.new, a.show))
    elif a.cmd == "lint":
        lint(a.epub, a.show)
    elif a.cmd == "render":
        render(a.epub, a.out, a.size, a.per_sheet)


if __name__ == "__main__":
    main()
