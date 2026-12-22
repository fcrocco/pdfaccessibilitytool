"""The layout check: does the structure a formula's MathML claims agree with where the page prints its characters?

The page check in math_reader proves a formula's characters (and, inside a line of text, its outermost raised and
lowered parts). It cannot see a display equation's layout at all, nor a fraction, an accent, or a script inside a
script. This check lines the formula's characters up with the printed ones (pdfa11y/math_page.py gives each one's
place, size, and font) and tests what the MathML says against those places:

  order, level, size   characters of one row share a baseline, run left to right, and have one size
  script, script-size  a raised or lowered part is smaller, sits above or below its base, and stands next to it
  fraction             the top is printed over the bottom
  limit                the limits of a sum or an integral are over and under their sign
  accent               an accent is printed over the character the reading puts it on
  rows, cells          the rows and cells of a matrix or a lined-up equation are in order
  bars+, bars-         the lines drawn on the page (fraction bars, root bars, lines over and under) are as many as
                       the reading has

Two printed copies of the same character can't be told apart by the text, so before a rule counts as broken the
other copies are tried (Check.refine). A formula that breaks a rule is not put in as math: it stays as printed (a
display equation stays a picture) and is listed on Review Formulas, where a person can use it as math all the same.
Switch: MATH_LAYOUT_CHECK=0 turns the check off."""
from __future__ import annotations

import os
import re
import statistics

from lxml import etree

from . import math_reader
from .math_page import PageMap, ext_font, _key
from .math_reader import PLACEHOLDER_RE, Stream

BIGOPS = set('∑∏∐∫∬∭∮⋃⋂⨁⨂⋁⋀⨆')
PRIMES = set("′″‴'’*")          # set raised by the font itself, not by a smaller size
ACCENT_CH = set('^~¯‾˙¨ˇ´`˘˚ˆ˜→←↔⃗̂̃̄̇̈')
BAR_CH = set('¯‾_―̲̅')


class Atom:                       # a printed character of the formula (or a fraction/table seen as one box)
    def __init__(self, ch, node=None):
        self.ch, self.node, self.g, self.box = ch, node, [], None
    def glyphs(self):
        return [g for g in self.g if g is not None]
    def ok(self):
        return bool(self.box) if self.box is not None else bool(self.glyphs())
    def x0(self): return self.box[0] if self.box else min(g.x0 for g in self.glyphs())
    def x1(self): return self.box[2] if self.box else max(g.x1 for g in self.glyphs())
    def yc(self):
        if self.box: return (self.box[1] + self.box[3]) / 2
        return statistics.mean((g.y0 + g.y1) / 2 for g in self.glyphs())
    # a big sign (sum, product, integral) is drawn tall from fonts whose glyph origin is anywhere: like the TeX
    # extension fonts, it is never compared by baseline
    def ext(self): return self.box is None and (self.ch in BIGOPS or all(ext_font(g.font) for g in self.glyphs()))
    def base(self): return self.box[4] if self.box else statistics.median(g.oy for g in self.glyphs())
    def size(self): return self.box[5] if self.box else max(g.size for g in self.glyphs())


def local(e): return e.tag.split('}')[-1] if isinstance(e.tag, str) else ''
def kids(e): return [k for k in e if isinstance(k.tag, str)]


class _Enough(Exception):
    pass


class Check:
    def __init__(self, mathml, glyphs, bars=(), display=True):
        self.flags = []; self.display = display
        self.root = etree.fromstring(mathml.encode())
        self.leaf = {}                     # element -> [Atom per printed char]
        for e in self.root.iter():
            if local(e) in ('mi', 'mn', 'mo', 'mtext', 'ms'):
                atoms = []
                for c in (e.text or ''):
                    if c in math_reader.SILENT or c.isspace():
                        continue
                    a = Atom(c, e)
                    a.g = [None] * len(math_reader.fold(c))
                    atoms.append(a)
                self.leaf[e] = atoms
        self.glyph_list = list(glyphs)
        sizes = [g.size for g in self.glyph_list if not ext_font(g.font)]
        self.top = max(sizes) if sizes else 10
        self.bars = bars
        self.tried = 0

        def order(e, tex):
            """The formula's characters in MathML order, or in the order TeX sets them on the page (a raised
            part before a lowered one, an upper limit and an accent before what they sit on)."""
            if e in self.leaf:
                return list(self.leaf[e])
            k = kids(e); t = local(e)
            if tex and t == 'msubsup' and len(k) == 3: k = [k[0], k[2], k[1]]
            elif tex and t == 'munderover' and len(k) == 3: k = [k[2], k[0], k[1]]
            elif tex and t == 'mover' and len(k) == 2: k = [k[1], k[0]]
            return [a for c in k for a in order(c, tex)]
        best = None
        for tex in (True, False):
            for a in self.all(self.root):
                a.g = [None] * len(a.g)
            seq, back = [], []
            for a in order(self.root, tex):
                for k, fc in enumerate(math_reader.fold(a.ch)):
                    seq.append(fc); back.append((a, k))
            got = PageMap._match(seq, self.glyph_list, boxed=True) if seq and self.glyph_list else {}
            for k, g in got.items():
                a, j = back[k]; a.g[j] = g
            n = self.evaluate()
            if n == 0:
                best = ((0, -len(got)), back, got)
                break
            if best is None or (n, -len(got)) < best[0]:
                best = ((n, -len(got)), back, got)
        _, back, got = best
        if best[0][0]:
            for a in self.all(self.root):
                a.g = [None] * len(a.g)
            for k, g in got.items():
                a, j = back[k]; a.g[j] = g
        used = {id(g) for g in got.values()}
        # the line-up keeps the page's order, so a part read in another order than it is printed (a fraction
        # upside down) leaves characters without a place: a letter or digit takes a printed copy nothing else took
        spare = {}
        for g in self.glyph_list:
            if id(g) not in used:
                for f in _key(g.ch):
                    spare.setdefault(f, []).append(g)
        for k, (a, j) in enumerate(back):
            if k not in got and a.ch.isalnum() and spare.get(math_reader.fold(a.ch)[j]):
                g = spare[math_reader.fold(a.ch)[j]].pop(0)
                if id(g) not in used:
                    a.g[j] = g
                    used.add(id(g))
        self.unplaced = [back[k][0].ch for k in range(len(back)) if k not in got]
        self.unused = [g for g in self.glyph_list if id(g) not in used]
        self.back = back
        if best[0][0] or len(got) < len(back):
            self.evaluate()
            self.refine()
        self.count_bars()

    def evaluate(self, stop=None):
        """How many rules the line-up breaks; with stop, counting ends there (a trial that is no better)."""
        self.flags = []; self.who = []; self.gaps = []; self.stop = stop
        try:
            self.walk(self.root)
            self.row(self.root)
        except _Enough:
            pass
        self.stop = None
        return len(self.flags)

    def flag(self, name, detail='', *atoms):
        self.flags.append((name, detail)); self.who.append(atoms)
        if self.stop is not None and len(self.flags) >= self.stop:
            raise _Enough

    def refine(self, budget=400):
        """Two printed copies of the same character can't be told apart by the text: when a rule is broken, try
        the other copies (and the page's unused ones) for the characters involved, and keep a choice that breaks
        fewer rules. A reading whose structure is wrong stays wrong whichever copy is taken."""
        n = len(self.flags)
        if not n:
            return
        slots = {}
        for a, k in self.back:
            slots.setdefault(math_reader.fold(a.ch)[k], []).append((a, k))
        spare = {}
        for g in self.unused:
            for f in _key(g.ch):
                spare.setdefault(f, []).append(g)
        tried = 0
        improved = True
        while improved and n and tried < budget:
            improved = False
            involved = [a for atoms in self.who for a in atoms if a is not None and a.box is None]
            seen = set()
            for a in involved:
                if id(a) in seen or len(a.g) != 1:
                    continue
                seen.add(id(a))
                c = math_reader.fold(a.ch)[0] if math_reader.fold(a.ch) else None
                if c is None:
                    continue
                best = None
                for b, k in slots.get(c, ()):
                    if b is a or len(b.g) != 1 or b.g[0] is a.g[0]:
                        continue
                    a.g[0], b.g[0] = b.g[0], a.g[0]
                    m = self.evaluate(stop=n); tried += 1
                    a.g[0], b.g[0] = b.g[0], a.g[0]
                    if m < n and (best is None or m < best[0]):
                        best = (m, 'swap', b)
                    if tried >= budget: break
                for i, g in enumerate(spare.get(c, ())):
                    old = a.g[0]; a.g[0] = g
                    m = self.evaluate(stop=n); tried += 1
                    a.g[0] = old
                    if m < n and (best is None or m < best[0]):
                        best = (m, 'spare', i)
                if best:
                    if best[1] == 'swap':
                        b = best[2]; a.g[0], b.g[0] = b.g[0], a.g[0]
                    else:
                        g = spare[c].pop(best[2]); old = a.g[0]; a.g[0] = g
                        if old is not None: spare[c].append(old)
                    n = best[0]; improved = True
                    break
                if tried >= budget: break
        self.evaluate()
        self.tried = tried

    # ---- the printed characters a node shows on its own level, in order
    def main(self, e):
        t = local(e)
        if e in self.leaf:
            return [a for a in self.leaf[e]]
        k = kids(e)
        if t in ('msub', 'msup', 'msubsup', 'munder', 'mover', 'munderover', 'mmultiscripts') and k:
            return self.main(k[0])
        if t == 'mroot' and k:
            return self.main(k[0])
        if t == 'mfrac' and len(k) == 2:
            n, d = [a for a in self.all(k[0]) if a.ok()], [a for a in self.all(k[1]) if a.ok()]
            a = Atom('frac', e)
            if n and d:
                gs = [g for x in n + d for g in x.glyphs()]
                bn = self.baseline(k[0]); bd = self.baseline(k[1])
                size = max(g.size for g in gs)
                bl = None
                a.box = (min(g.x0 for g in gs), min(g.y0 for g in gs), max(g.x1 for g in gs), max(g.y1 for g in gs), bl, size)
            else:
                a.box = ()
            return [a]
        if t in ('mtable',):
            gs = [g for x in self.all(e) for g in x.glyphs()]
            a = Atom('table', e)
            a.box = (min(g.x0 for g in gs), min(g.y0 for g in gs), max(g.x1 for g in gs), max(g.y1 for g in gs), None, max(g.size for g in gs)) if gs else ()
            return [a]
        if t == 'mspace' or (t == 'mtext' and not (e.text or '').strip()):
            return [Atom('space', e)]
        out = []
        for c in k:
            out += self.main(c)
        return out

    def all(self, e):
        return [a for x in e.iter() if x in self.leaf for a in self.leaf[x]]

    def baseline(self, e):
        v = [a.base() for a in self.main(e) if a.ok() and not a.ext() and a.ch not in ('space',) and a.base() is not None and a.ch not in ACCENT_CH]
        return statistics.median(v) if v else None

    def size(self, e):
        v = [a.size() for a in self.main(e) if a.ok() and not a.ext() and a.ch != 'space']
        return max(v) if v else None

    def bbox(self, e):
        gs = [g for a in self.all(e) for g in a.glyphs()]
        return (min(g.x0 for g in gs), min(g.y0 for g in gs), max(g.x1 for g in gs), max(g.y1 for g in gs)) if gs else None

    # ---- one row: characters on a line share a baseline and run left to right; a break goes down and back left
    def row(self, e):
        atoms = [a for a in self.main(e)]
        prev = None
        for a in atoms:
            if a.ch == 'space':
                prev = None if prev is None else (prev[0], True)
                continue
            if not a.ok() or a.ext() or a.ch in ACCENT_CH or a.ch in '√':
                continue
            if a.box is None and a.base() is None:
                continue
            if prev is not None:
                p, spaced = prev
                sz = max(a.size(), p.size())
                boxed = a.box is not None or p.box is not None
                if boxed:
                    # a fraction or a table beside a character (or another box): the line runs through the box
                    def band(x):
                        if x.box is not None: return (x.box[1] - 0.35 * sz, x.box[3] + 0.35 * sz)
                        ax = x.base() - 0.25 * x.size(); return (ax, ax)
                    (a0, a1), (p0, p1) = band(a), band(p)
                    same = a0 <= p1 and p0 <= a1
                    d = 0 if same else ((a0 + a1) / 2 - (p0 + p1) / 2)
                else:
                    d = a.base() - p.base()
                    same = abs(d) <= 0.3 * sz
                if same:
                    if (a.x0() + a.x1()) / 2 < (p.x0() + p.x1()) / 2 - 0.25 * sz:
                        self.flag('order', f'{p.ch} then {a.ch}: printed right to left', p, a)
                    elif not spaced and a.x0() - p.x1() > 2.2 * sz and a.ch not in '.,;:':
                        self.gaps.append(f'{p.ch} | {a.ch}: {(a.x0() - p.x1()) / sz:.1f} em apart')
                    if not boxed and min(a.size(), p.size()) < 0.8 * sz and a.ch not in PRIMES and p.ch not in PRIMES:
                        self.flag('size', f'{p.ch}({p.size():.1f}) {a.ch}({a.size():.1f}) on one line', p, a)
                elif d > 0.9 * sz and a.x0() < p.x1():
                    pass                                    # a line break
                elif d < -0.9 * sz:
                    self.flag('order', f'{p.ch} then {a.ch}: goes back up {-d / sz:.1f} em', p, a)
                else:
                    self.flag('level', f'{p.ch} then {a.ch}: {"lower" if d > 0 else "higher"} by {abs(d) / sz:.2f} em, read as on one line', p, a)
            prev = (a, False)

    def ref(self, e):
        """The printed character a script hangs on: the last one of its base."""
        ms = [a for a in self.main(e) if a.ok() and a.ch != 'space']
        return ms[-1] if ms else None

    def script(self, base, sc, kind, tag):
        r = self.ref(base)
        v = [a for a in self.main(sc) if a.ok() and not a.ext() and a.ch != 'space' and a.box is None and a.base() is not None]
        if not r or not v:
            return
        if all(a.ch in PRIMES for a in v) or all(a.ch in ACCENT_CH for a in v):
            return
        first = v[0]
        sb = first.base()
        big = r.ext() or r.ch in BIGOPS or r.box is not None
        sz = r.size()
        if big:
            gs = r.glyphs() if r.box is None else None
            top, bot = (min(g.y0 for g in gs), max(g.y1 for g in gs)) if gs else (r.box[1], r.box[3])
            if kind == 'sub' and sb < top + 0.2 * (bot - top) - 0.1 * sz:
                self.flag('script', f'{first.ch} read as lowered on {r.ch}, printed above it', first, r)
            if kind == 'sup' and sb - 0.6 * first.size() > bot:
                self.flag('script', f'{first.ch} read as raised on {r.ch}, printed below it', first, r)
            return
        d = sb - r.base()
        if kind == 'sub' and not (0.05 * sz <= d <= 1.0 * sz):
            self.flag('script', f'{first.ch} read as lowered on {r.ch}, printed {d / sz:+.2f} em', first, r)
        elif kind == 'sup' and not (-1.3 * sz <= d <= -0.12 * sz):
            self.flag('script', f'{first.ch} read as raised on {r.ch}, printed {d / sz:+.2f} em', first, r)
        elif first.size() > 1.25 * sz or (first.size() > 0.92 * sz and sz >= 0.95 * self.top):
            self.flag('script-size', f'{first.ch}({first.size():.1f}) on {r.ch}({sz:.1f}) not smaller', first, r)
        elif tag != 'mmultiscripts' and not (-1.0 * sz <= self.bbox(sc)[0] - r.x1() <= 1.5 * sz):
            self.flag('script', f'{first.ch} read as a script of {r.ch}, printed {(self.bbox(sc)[0] - r.x1()) / sz:+.1f} em away', first, r)

    def accent_ok(self, a, bb):
        """Some stored accent of this kind stands over the base (whichever copy the text matching took)."""
        want = set(math_reader.fold(a.ch)) | {a.ch}
        m = 0.3 * a.size() if a.ok() else 2
        for n, g in enumerate(self.glyph_list):
            if (set(_key(g.ch)) | {g.ch}) & want or (ext_font(g.font) and g.x1 - g.x0 > 2):
                xc = (g.x0 + g.x1) / 2
                if (bb[0] - m <= xc <= bb[2] + m) or (g.x0 <= bb[2] and g.x1 >= bb[0]):
                    return True
                # a mark with no width of its own (a publisher's hat) is stored right beside its letter, and the
                # place the PDF gives for it can be a word space away from where it is printed
                if g.x1 - g.x0 < 0.1:
                    for nx in self.glyph_list[max(0, n - 1):n] + self.glyph_list[n + 1:n + 2]:
                        if nx is not None and abs(nx.oy - g.oy) < g.size \
                                and bb[0] - 0.5 <= (nx.x0 + nx.x1) / 2 <= bb[2] + 0.5:
                            return True
        return False

    def walk(self, e):
        t = local(e); k = kids(e)
        if t in ('msub', 'msup') and len(k) == 2:
            self.script(k[0], k[1], t[1:], t); self.row(k[1])
        elif t == 'msubsup' and len(k) == 3:
            self.script(k[0], k[1], 'sub', t); self.script(k[0], k[2], 'sup', t); self.row(k[1]); self.row(k[2])
        elif t in ('munder', 'mover', 'munderover') and len(k) >= 2:
            pairs = [(k[1], 'under' if t != 'mover' else 'over')] + ([(k[2], 'over')] if t == 'munderover' and len(k) == 3 else [])
            for sc, kind in pairs:
                at = [a for a in self.all(sc) if a.ch != 'space']
                if len(at) == 1 and (at[0].ch in ACCENT_CH or at[0].ch in BAR_CH):
                    a = at[0]; bb = self.bbox(k[0])
                    if a.ok() and bb and not self.accent_ok(a, bb):
                        self.flag('accent', f'{a.ch} read over {"".join(x.ch for x in self.all(k[0]))[:8]}, printed over something else', a)
                else:
                    bb = self.bbox(k[0]); sb = self.baseline(sc)
                    if bb and sb is not None:
                        yc = (bb[1] + bb[3]) / 2
                        if kind == 'under' and sb < yc: self.flag('limit', 'lower limit printed above the middle of its sign', *at[:1])
                        if kind == 'over' and sb > bb[3] + 0.1: self.flag('limit', 'upper limit printed below its sign', *at[:1])
                    self.row(sc)
        elif t == 'mfrac' and len(k) == 2:
            bn, bd = self.baseline(k[0]), self.baseline(k[1])
            b0, b1 = self.bbox(k[0]), self.bbox(k[1])
            if bn is not None and bd is not None and b0 and b1:
                sz = max(self.size(k[0]) or 0, self.size(k[1]) or 0)
                if e.get('bevelled') != 'true':
                    inv = [a for c in k for a in self.main(c) if a.ok() and a.box is None]
                    if not bn + 0.4 * sz < bd:
                        self.flag('fraction', f'top and bottom not stacked ({(bd - bn) / sz:+.2f} em)', *inv)
                    elif min(b0[2], b1[2]) - max(b0[0], b1[0]) < -0.5 * sz:
                        self.flag('fraction', 'top and bottom not above each other', *inv)
            self.row(k[0]); self.row(k[1])
        elif t == 'mtable':
            last = None
            for tr in k:
                cells = [c for c in kids(tr)]
                bl = [self.baseline(c) for c in cells]; bl = [b for b in bl if b is not None]
                lastx = None
                for c in cells:
                    bb = self.bbox(c)
                    if bb:
                        if lastx is not None and bb[0] < lastx - 1: self.flag('cells', 'cells of a row not left to right', *[a for a in self.main(c) if a.box is None][:3])
                        lastx = bb[0]
                    self.row(c)
                if bl:
                    if last is not None and min(bl) < last + 0.25 * self.top: self.flag('rows', 'rows not one under the other', *[a for c in cells for a in self.main(c) if a.box is None][:4])
                    last = max(bl)
        for c in k:
            self.walk(c)

    def count_bars(self):
        page = []
        gs = [g for a in self.all(self.root) for g in a.glyphs()]
        if gs:
            bx = (min(g.x0 for g in gs), min(g.y0 for g in gs), max(g.x1 for g in gs), max(g.y1 for g in gs))
            base = max(g.oy for g in gs if not ext_font(g.font)) if any(not ext_font(g.font) for g in gs) else bx[3]
        def near(d):
            # a drawn line counts when it lies among the characters the reading was matched to
            if not gs:
                return True
            if self.display:
                return bx[0] - 8 <= d[0] and d[2] <= bx[2] + 8 and bx[1] - 4 <= d[1] <= bx[3] + 4
            # in a line of text: over, under, or between characters of the formula on that text line; a line far
            # longer than the formula is a table rule or an underline of the text around it, not part of the formula
            if d[2] - d[0] > max(30.0, 3 * (bx[2] - bx[0])):
                return False
            for g in gs:
                if ext_font(g.font): continue
                if g.y0 - 2.0 <= d[1] <= g.oy + 2.8 and d[0] <= g.x1 + 0.5 * g.size and d[2] >= g.x0 - 0.5 * g.size:
                    return True
            return False
        for d in sorted(self.bars, key=lambda d: (d[0], d[1])):
            if d[2] - d[0] < 1.5 or not near(d): continue
            for i, q in enumerate(page):
                # the same line drawn twice (filled, then stroked), or a line continued
                if abs(q[1] - d[1]) < 1 and q[0] - 1 <= d[0] <= q[2] + 1:
                    page[i] = (q[0], q[1], max(q[2], d[2]), q[3]); break
            else:
                page.append(d)
        n = 0; soft = 0
        for e in self.root.iter():
            t = local(e); k = kids(e)
            if t == 'mfrac' and e.get('linethickness') not in ('0', '0pt') and e.get('bevelled') != 'true': n += 1
            elif t in ('msqrt', 'mroot'): n += 1
            elif t in ('mover', 'munder', 'munderover'):
                for sc in k[1:]:
                    tx = ''.join(sc.itertext()).strip()
                    if tx and all(c in BAR_CH for c in tx):
                        if not any(a.ok() for a in self.all(sc)): n += 1
                        else: soft -= 0
                    elif tx and all(c in '→←⟶⟵↔⏞⏟^~ˆ˜' for c in tx): soft += 1
        self.nbars = (len(page), n, soft)
        for g in self.gaps: self.flag('gap', g)
        if self.display:
            # a big sign or tall bracket the page prints from an extension font that no character of the reading accounts for
            used = {id(g) for a in self.all(self.root) for g in a.glyphs()}
            spare = [g for g in self.glyph_list if id(g) not in used and ext_font(g.font)]
            open_ = sum(1 for a in self.all(self.root) if not a.ok() and (a.ch in BIGOPS or a.ch in '()[]{}|‖∥⟨⟩〈〉⌊⌋⌈⌉√^~ˆ˜'))
            roots = sum(1 for e in self.root.iter() if local(e) in ('msqrt', 'mroot'))
            tall = len(re.findall(r'<mo[^>]*(?:stretchy="true"|minsize|fence="true")', etree.tostring(self.root, encoding='unicode')))
            if spare and len(spare) > open_ + roots and not tall and not any(local(e) == 'mtable' for e in self.root.iter()):
                self.flag('sign', f'the page prints {len(spare)} big sign(self) or bracket piece(self) the reading has nothing for')
        if len(page) > n + soft: self.flag('bars+', f'page draws {len(page)} lines, the reading has {n} fractions, roots, and bars')
        elif len(page) < n: self.flag('bars-', f'the reading has {n} fractions, roots, and bars, page draws {len(page)} lines')


# gap: a wide space inside a row (often a "for" or a condition set apart); lost: the text couldn't be lined up with
# one place; sign: an extension-font piece the reading has nothing for. They are noted, and never hold a formula.
SOFT = {"gap", "lost", "sign"}

WHY = {
    "order": "characters the reading puts side by side are printed in another order",
    "level": "characters the reading puts on one line are printed at different heights",
    "size": "a character the reading puts on the line is printed small, like a raised or lowered one",
    "script": "a raised or lowered part is printed somewhere else",
    "script-size": "a part read as raised or lowered is printed at full size",
    "fraction": "the top and bottom of a fraction are not printed one over the other",
    "limit": "the limits of a sum or an integral are printed somewhere else",
    "accent": "an accent is printed over a different character",
    "rows": "its rows are printed in another order",
    "cells": "the parts of a row are printed in another order",
    "bars+": "the page draws a line (a fraction bar, a root, or a bar over or under a character) that the reading "
             "doesn’t have",
    "bars-": "the reading has a fraction bar, a root, or a bar over or under a character that the page doesn’t draw",
}


def enabled() -> bool:
    return os.environ.get("MATH_LAYOUT_CHECK", "1").strip().lower() not in ("0", "off", "no")


def check(mathml: str, glyphs: list, bars=(), display: bool = True) -> list[tuple]:
    """[(rule, detail)] for the rules the reading breaks on the page; [] when it agrees, and also when the
    check can't tell (no glyphs, glyphs on two pages, text that didn't line up with one place)."""
    glyphs = [g for g in glyphs if g is not None]
    if not glyphs or len({g.page for g in glyphs}) != 1:
        return []
    if not display:
        top = max(g.size for g in glyphs)
        if max(g.y1 for g in glyphs) - min(g.y0 for g in glyphs) > 6 * top:
            return []
    try:
        return [f for f in Check(mathml, glyphs, bars, display).flags if f[0] not in SOFT]
    except Exception:                    # noqa: BLE001  a formula the check can't parse is left to the page check
        return []


def why(flags: list[tuple]) -> str:
    """Words for Review Formulas."""
    seen = []
    for name, _ in flags:
        if name in WHY and WHY[name] not in seen:
            seen.append(WHY[name])
    return "where its parts sit differs from the page: " + "; ".join(seen[:2])


class Review:
    """The page side of the check for one document: Review(doc, pdf path), made before any formula is placed.
    It lines each text block up with the page once, from the text as extracted, and serves that line-up to the
    rules reader too (math_rules.read), so the document's characters are placed on the page one time."""

    def __init__(self, doc, src: str):
        from .math_rules import fields_of
        self.pm = PageMap(src)
        self.doc = doc
        self._fields = {}
        for b in doc.blocks:
            f = fields_of(b)
            if f:
                self._fields[id(b)] = ([k for k, _ in f], [h for _, h in f])
        self._lined = {}
        self._len = {}

    def close(self):
        self.pm.close()

    def _original(self, block):
        got = self._lined.get(id(block))
        if got is None and id(block) in self._fields:
            keys, htmls = self._fields[id(block)]
            sts = [Stream(h) for h in htmls]
            got = self._lined[id(block)] = (keys, sts, self.pm.glyphs(block, sts))
        return got

    def stream_glyphs(self, block, key, stream: Stream):
        """One glyph (or None) per character of a text of the block as it stands now, with formulas already
        placed in it: the characters still there keep the glyph they had in the text as extracted. None when
        the text no longer follows the extracted one."""
        got = self._original(block)
        if got is None or key not in got[0]:
            return None
        k = got[0].index(key)
        st0, gl0 = got[1][k], got[2][k]
        if stream.raw == st0.raw:
            return gl0
        out, p, n = [], 0, len(st0.chars)
        for i, c in enumerate(stream.chars):
            if stream.raw[i] == "\x00":
                m = PLACEHOLDER_RE.match(stream.tokens[stream.tok[i]])
                f = self.doc.math.get(int(m.group(1))) if m and getattr(self.doc, "math", None) else None
                if f is None:
                    return None
                p += self._length(int(m.group(1)), f)
                out.append(None)
            else:
                if p >= n or st0.chars[p] != c:
                    return None
                out.append(gl0[p])
                p += 1
        return out if p == n else None

    def _length(self, mid: int, f: dict) -> int:
        if mid not in self._len:
            self._len[mid] = sum(1 for x in Stream(f.get("orig_html") or "").raw if x != "\x00")
        return self._len[mid]

    def block_glyphs(self, block, keys: list, streams: list) -> list:
        """For the rules reader: the glyph lists of a block's texts as they stand now."""
        out = [self.stream_glyphs(block, k, st) for k, st in zip(keys, streams)]
        if any(g is None for g in out):
            return self.pm.glyphs(block, streams)
        return out

    def inline(self, glyphs: list, mathml: str) -> str | None:
        """Why a formula inside a text doesn't sit as its reading says (glyphs: those of its characters), or
        None."""
        gs = list({id(g): g for g in glyphs if g is not None}.values())
        if not gs or len({g.page for g in gs}) != 1:
            return None
        y0, y1 = min(g.y0 for g in gs), max(g.y1 for g in gs)
        xa, xb = min(g.x0 for g in gs), max(g.x1 for g in gs)
        bars = [d for d in self.pm.bars(gs[0].page, y0 - 3, y1 + 3) if d[2] >= xa - 1 and d[0] <= xb + 1]
        flags = check(mathml, gs, bars, display=False)
        return why(flags) if flags else None

    def display(self, block, mathml: str) -> str | None:
        """Why a display equation's reading doesn't sit as the equation is printed, or None."""
        rect = getattr(block, "eq_rect", None)
        if not rect or not block.page:
            return None
        x0, y0, x1, y1 = rect
        gs = [g for g in self.pm.page(block.page)
              if x0 - 1 <= (g.x0 + g.x1) / 2 <= x1 + 1 and y0 - 1 <= (g.y0 + g.y1) / 2 <= y1 + 1]
        nr = getattr(block, "eq_num_rect", None)
        if nr:
            gs = [g for g in gs if not (nr[0] - 1 <= (g.x0 + g.x1) / 2 <= nr[2] + 1
                                        and nr[1] - 1 <= (g.y0 + g.y1) / 2 <= nr[3] + 1)]
        bars = [d for d in self.pm.bars(block.page, y0 - 1, y1 + 1) if d[0] >= x0 - 2 and d[2] <= x1 + 2]
        flags = check(mathml, gs, bars, display=True)
        return why(flags) if flags else None
