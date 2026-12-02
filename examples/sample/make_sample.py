#!/usr/bin/env python3
"""Write sample.pdf: a short made-up book that exercises what pagefree handles in real ones.

Every word here is invented for this example: the town, the people and the facts are fiction.
The PDF has what a typeset book has: a cover, a title page, a copyright page, printed
contents, chapter openers, section heads, running heads and folios, paragraphs that run on
across pages, hyphenated line ends, a bulleted list, a footnote, a pull quote and a drawn
figure with its caption.

    python3 examples/sample/make_sample.py      (needs PyMuPDF; pagefree installs it on first run)
"""
import os
import sys

import pymupdf

W, H = 396, 612            # 5.5 x 8.5 in
LEFT, RIGHT = 54, W - 54
TOP, BOTTOM = 72, H - 66
BODY, LEAD = 10.5, 14.5
SERIF, SERIF_I, SERIF_B, SANS_B = "tiro", "tiit", "tibo", "hebo"
TITLE = "The Lantern Coast"
SUB = "Notes from an Imaginary Harbour Town"
AUTHOR = "Wren Halloway"

CHAPTERS = [
    ("Arrival", [
        ("h2", "The Road Down"),
        ("p", "Nobody reaches Saltmere by accident. The road from the inland market towns folds "
              "itself down the cliff in eleven switchbacks, and at every bend the sea seems to move "
              "a little further away, as if it had not yet decided whether to receive you. Carters "
              "say the road was laid out by a surveyor who was afraid of heights and refused to "
              "look up from his chain; the town council says it was planned that way to slow the "
              "wind. Both stories are told with the same straight face."),
        ("p", "At the bottom the road widens into the Strand, a crescent of tall narrow houses "
              "painted the colours of boiled sweets. Each house has a lantern bracket beside its "
              "door, and on the first night of autumn every bracket holds a lit lamp. From the "
              "water the whole crescent glows like a row of teeth, which is how the coast got its "
              "name and why the fishing families still call a homecoming “getting a smile.”"),
        ("h2", "First Impressions"),
        ("p", "Visitors tend to notice three things in their first hour: the smell of tar and "
              "oranges from the ropewalk, the bells that ring on the quarter hour but never on the "
              "hour itself, and the fact that every bench in town faces away from the sea. The "
              "benches are the oldest joke in Saltmere. A former mayor, tired of complaints that "
              "people sat staring at the water instead of working, had them turned around in a "
              "single night. The townsfolk simply learned to sit backwards."),
        ("quote", "“A harbour is only a promise that the sea will give some of it back.”"),
        ("p", "That saying is painted over the door of the harbourmaster’s office, though the "
              "harbourmaster herself insists it was put there by her predecessor as a warning "
              "rather than a comfort. She keeps a ledger of every boat that has left the harbour "
              "since the office opened, and a second, much thinner ledger of the ones that came "
              "back with something unexpected aboard."),
    ]),
    ("The Lighthouse", [
        ("h2", "A Short History"),
        ("p", "The lighthouse on Gull Point was built twice. The first tower, of brick, leaned so "
              "badly within a decade that ships used it as a weather vane rather than a light. The "
              "second, of granite quarried from the cliff it stands on, has not moved in a hundred "
              "and forty years, which the keepers attribute to good foundations and the townsfolk "
              "attribute to the tower being too stubborn to fall.¹"),
        ("p", "Its lamp turns once every nine seconds. Sailors along the coast learn the rhythm as "
              "children, counting the dark between flashes the way other children count between "
              "lightning and thunder. A keeper who let the lamp run slow for a single night in a "
              "storm year is still remembered, not for the error itself but for the apology he "
              "rowed out to deliver to every boat in the bay the following morning."),
        ("fig", "Figure 2.1", "The tower on Gull Point, with the keeper’s cottage below."),
        ("h2", "The Keeper’s Duties"),
        ("p", "The written duties of the keeper fit on a single card pinned inside the lamp room "
              "door. The unwritten ones fill a notebook passed from keeper to keeper, each adding "
              "a few lines before they hand over the keys. Among the oldest entries:"),
        ("li", "Wind the clockwork at dusk and again at midnight, whether it needs it or not."),
        ("li", "Polish the lens with a dry cloth only; a damp one leaves rings that sailors call "
               "“ghost lights.”"),
        ("li", "Answer every letter from a child, even the ones that only ask whether the light "
               "ever gets tired."),
        ("p", "The current keeper has added an entry of her own, underlined twice: never let a "
              "visitor leave without seeing the view from the gallery at sunset. She says it is "
              "the only duty on the list that has never once felt like work."),
    ]),
    ("Weather and Water", [
        ("h2", "Reading the Sky"),
        ("p", "Saltmere has its own vocabulary for weather, most of it borrowed from the kitchen. "
              "A thin grey morning is “porridge”; a sky of small high clouds is “salted”; "
              "the heavy yellow light before a summer storm is “mustard,” and when the old "
              "fishermen see it they haul in their nets without a word and head for the harbour, "
              "whatever the forecast on the wireless might say."),
        ("p", "The town keeps a weather record on a slate board outside the post office. It is "
              "wiped clean every Sunday, so there is no long record at all, only a running "
              "argument about whether this week is worse than last. Meteorologists who have "
              "visited find this maddening; the townsfolk consider it a perfectly sensible way "
              "to avoid dwelling on bad seasons."),
        ("h2", "The Tides"),
        ("p", "Twice a month the spring tides uncover a causeway of flat stones leading out to "
              "Hob’s Rock, a small island with a ruined chapel and a well that is said never to "
              "run dry. For about two hours it is possible to walk across. Every year a few "
              "visitors misjudge the time and spend an uncomfortable night on the rock, where "
              "the chapel walls are covered with the names and dates of everyone who has done "
              "the same, going back further than the town’s own records."),
        ("p", "The townsfolk do not mock the stranded. They row out at first light with tea and "
              "bread, and the rescued are expected to add their names to the chapel wall before "
              "they leave. It is, people say, the closest thing Saltmere has to a citizenship "
              "ceremony, and more than one stranded visitor has stayed for good."),
    ]),
]
FOOTNOTE = "¹ A plaque at the base of the tower lists both explanations, side by side."


# the PDF base fonts only carry Latin-1: plain quotes and apostrophes
LATIN1 = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2014": "--"})
CHAPTERS = [(t, [(k, *[x.translate(LATIN1) for x in rest]) for k, *rest in bl]) for t, bl in CHAPTERS]


class Book:
    def __init__(self):
        self.doc = pymupdf.open()
        self.page = None
        self.y = 0
        self.folio = 0
        self.head = ""
        self.foot = None

    def new_page(self, head=True):
        self.finish_page()
        self.page = self.doc.new_page(width=W, height=H)
        self.folio += 1
        self.y = TOP
        self.show_head = head

    def finish_page(self):
        if self.page is None:
            return
        if self.foot:
            self.page.draw_line((LEFT, BOTTOM + 4), (LEFT + 60, BOTTOM + 4), width=0.4)
            self.page.insert_text((LEFT, BOTTOM + 15), self.foot, fontname=SERIF, fontsize=8)
            self.foot = None
        if self.show_head and self.head:
            self.page.insert_text((LEFT, 46), self.head.upper(), fontname=SANS_B, fontsize=7)
        if self.folio > 4:
            s = str(self.folio)
            self.page.insert_text((W / 2 - pymupdf.get_text_length(s, SERIF, 9) / 2, H - 36), s,
                                  fontname=SERIF, fontsize=9)

    def need(self, h):
        if self.y + h > BOTTOM - (24 if self.foot else 0):
            self.new_page()

    def lines(self, text, font, size, width, indent=0):
        """Greedy line breaking, with a hyphen when a long word would leave a loose line."""
        out, cur, first = [], "", True
        for w in text.split():
            avail = width - (indent if first else 0)
            trial = (cur + " " + w).strip()
            if pymupdf.get_text_length(trial, font, size) <= avail:
                cur = trial
                continue
            if len(w) >= 8:   # split a long word at a vowel-consonant boundary that fits
                for k in range(len(w) - 3, 3, -1):
                    if w[k - 1] in "aeiou" and w[k] not in "aeiou" and w[:k].isalpha():
                        head = (cur + " " + w[:k] + "-").strip()
                        if pymupdf.get_text_length(head, font, size) <= avail:
                            out.append((head, first))
                            cur, first, w = "", False, w[k:]
                            break
                if not cur and w:
                    cur = w
                    continue
            out.append((cur, first))
            cur, first = w, False
        if cur:
            out.append((cur, first))
        return out

    def para(self, text, font=SERIF, size=BODY, indent=14, left=LEFT, right=RIGHT, justify=True):
        ls = self.lines(text, font, size, right - left, indent)
        for i, (t, first) in enumerate(ls):
            self.need(LEAD)
            x = left + (indent if first else 0)
            last = i == len(ls) - 1
            words = t.split()
            if justify and not last and len(words) > 1:
                gap = (right - x - sum(pymupdf.get_text_length(w, font, size) for w in words)) / (len(words) - 1)
                for w in words:
                    self.page.insert_text((x, self.y + size), w, fontname=font, fontsize=size)
                    x += pymupdf.get_text_length(w, font, size) + gap
            else:
                self.page.insert_text((x, self.y + size), t, fontname=font, fontsize=size)
            self.y += LEAD


def main(out):
    b = Book()
    # cover
    b.new_page(head=False)
    b.page.draw_rect(b.page.rect, color=None, fill=(0.12, 0.2, 0.3))
    b.page.draw_circle((W / 2, 250), 70, color=None, fill=(0.95, 0.8, 0.35))
    b.page.insert_text((LEFT, 430), TITLE, fontname=SANS_B, fontsize=30, color=(1, 1, 1))
    b.page.insert_text((LEFT, 470), AUTHOR, fontname=SERIF_I, fontsize=16, color=(1, 1, 1))
    # title page
    b.new_page(head=False)
    b.page.insert_text((LEFT, 200), TITLE, fontname=SANS_B, fontsize=24)
    b.page.insert_text((LEFT, 230), SUB, fontname=SERIF_I, fontsize=13)
    b.page.insert_text((LEFT, 300), AUTHOR, fontname=SERIF, fontsize=13)
    # copyright page
    b.new_page(head=False)
    for i, t in enumerate(["This book is a work of fiction, written as test data for pagefree.",
                           "Names, places and events are invented.", "",
                           "First edition. Saltmere Press, Gull Point."]):
        b.page.insert_text((LEFT, 420 + i * 13), t, fontname=SERIF, fontsize=8.5)
    # contents (page numbers filled in once the chapters are laid out)
    b.new_page(head=False)
    contents = b.page
    contents.insert_text((LEFT, 120), "Contents", fontname=SANS_B, fontsize=18)

    starts = []
    for n, (title, blocks) in enumerate(CHAPTERS, 1):
        b.new_page(head=False)
        starts.append(b.folio)
        b.head = TITLE if n % 2 else title
        b.page.insert_text((LEFT, 150), f"Chapter {n}", fontname=SANS_B, fontsize=12)
        b.page.insert_text((LEFT, 180), title, fontname=SANS_B, fontsize=22)
        b.y = 220
        after_head = True
        for kind, *rest in blocks:
            if kind == "h2":
                b.need(LEAD * 4)
                b.y += 10
                b.page.insert_text((LEFT, b.y + 12), rest[0], fontname=SANS_B, fontsize=12)
                b.y += 24
                after_head = True
            elif kind == "p":
                b.para(rest[0], indent=0 if after_head else 14)
                after_head = False
            elif kind == "quote":
                b.y += 6
                b.para(rest[0], font=SERIF_I, size=12.5, indent=0, left=LEFT + 30, right=RIGHT - 30,
                       justify=False)
                b.y += 6
                after_head = True
            elif kind == "li":
                ls = b.lines(rest[0], SERIF, BODY, RIGHT - LEFT - 16)
                b.need(LEAD * len(ls))
                b.page.insert_text((LEFT + 4, b.y + BODY), "\u00b7", fontname="symb", fontsize=BODY)   # Symbol font: a bullet
                for t, _ in ls:
                    b.page.insert_text((LEFT + 16, b.y + BODY), t, fontname=SERIF, fontsize=BODY)
                    b.y += LEAD
            elif kind == "fig":
                b.need(200)
                top = b.y + 8
                cx = W / 2
                pg = b.page
                pg.draw_rect((LEFT + 20, top, RIGHT - 20, top + 150), color=(0.6, 0.6, 0.6), width=0.5,
                             fill=(0.92, 0.95, 0.98))
                pg.draw_polyline([(cx - 18, top + 140), (cx - 10, top + 30), (cx + 10, top + 30),
                                  (cx + 18, top + 140)], color=(0.2, 0.2, 0.2), fill=(1, 1, 1), width=1,
                                 closePath=True)
                pg.draw_rect((cx - 13, top + 14, cx + 13, top + 30), color=(0.2, 0.2, 0.2),
                             fill=(0.95, 0.8, 0.35), width=1)
                pg.draw_rect((cx + 30, top + 112, cx + 80, top + 140), color=(0.2, 0.2, 0.2),
                             fill=(0.85, 0.75, 0.65), width=1)
                pg.draw_line((LEFT + 20, top + 140), (RIGHT - 20, top + 140), color=(0.2, 0.2, 0.2), width=1)
                b.y = top + 160
                pg.insert_text((LEFT + 20, b.y + 9), rest[0], fontname=SANS_B, fontsize=8.5)
                pg.insert_text((LEFT + 20 + pymupdf.get_text_length(rest[0] + "  ", SANS_B, 8.5), b.y + 9),
                               rest[1], fontname=SERIF, fontsize=8.5)
                b.y += 24
            if kind == "p" and "¹" in rest[0]:
                b.foot = FOOTNOTE
    b.finish_page()
    contents = b.doc[3]
    for n, ((title, _), p) in enumerate(zip(CHAPTERS, starts), 1):
        y = 170 + n * 22
        contents.insert_text((LEFT, y), f"{n}.  {title}", fontname=SERIF, fontsize=11)
        contents.insert_text((RIGHT - 12, y), str(p), fontname=SERIF, fontsize=11)
    b.doc.set_metadata({"title": TITLE, "author": AUTHOR, "creationDate": "D:20260101000000Z",
                        "modDate": "D:20260101000000Z"})
    b.doc.set_toc([[1, "Contents", 4]] + [[1, f"Chapter {n}: {t}", p]
                                          for n, ((t, _), p) in enumerate(zip(CHAPTERS, starts), 1)])
    b.doc.save(out, garbage=4, deflate=True, no_new_id=True)
    print(out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample.pdf"))
