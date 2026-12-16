# -*- coding: utf-8 -*-
"""PDF 새로 짓기 (PDFSAVE_VER 1.0.1, 0.9.185 — PDF 편집 2.0 저장 구조). 화면 없는 함수만.

왜: pypdf 의 add_page 는 쪽만 옮김 → 책갈피·첨부·쪽 이름표·레이어·이름 자리가 사라지고, 링크가 가리키는 쪽은 목록에 없는 '숨은 쪽'으로 따라 들어옴
    (지우거나 고치기 전 글이 파일에 남음 — 12/16 검토)
어떻게: 원본 뿌리(Root)부터 닿는 것을 우리가 직접 베낌
- 쪽은 '쓸 쪽'만 미리 등록. 그 밖의 쪽을 가리키는 것은 끊김 → 숨은 쪽이 생길 길이 없음
- 지운 쪽을 가리키는 링크·책갈피·이름 자리·칸·꼬리표(태그)는 뺌. 남은 쪽을 가리키는 것은 새 자리로 이어짐
- 끼워 넣은 다른 문서: 그 쪽에 딸린 것 + 양식 칸 + 레이어 켬·끔 상태만
- check(): 저장 직전에 '목록에 없는 쪽 0개 · 지운 쪽과 고치기 전 쪽 내용이 하나도 없음'을 실제로 셈. 어긋나면 저장을 실패로 돌림
로그: bin\\log\\4Dir.log [QE.pdfsave]
"""
import hashlib
import logging

import pdftools  # vendor 경로를 잡아 줌  # noqa: F401
import pypdf
from pypdf.generic import (ArrayObject, BooleanObject, ByteStringObject, DictionaryObject, IndirectObject, NameObject, NullObject,
                           NumberObject, StreamObject, TextStringObject)

PDFSAVE_VER = "1.0.1"   # 1.0.1: 빈 값이 낀 목록, 종류 표시 없는 쪽, 묶음 안 꼬리표
log = logging.getLogger("QE.pdfsave")
LISTS = ("/Annots", "/Kids", "/Fields", "/K", "/CO", "/OCGs", "/ON", "/OFF", "/Order")   # 끊긴 것·빈 값은 자리도 없앰 (그 밖의 목록은 빈 값으로 — /Nums 처럼 둘씩 짝인 것은 자리가 밀리면 안 됨)
OLD_TEXT = ("/ActualText", "/Alt", "/E", "/T")


class SaveCheckError(Exception):
    """저장본에 남으면 안 되는 것이 있음"""


def raw(o, k):
    return dict.__getitem__(o, k)


def items(a):
    return list.__iter__(a)


def deref(v):
    v = v.get_object() if isinstance(v, IndirectObject) else v
    return None if isinstance(v, NullObject) else v


def rows_of(o, key):
    """사전 안 목록의 것들 (없거나 목록이 아니면 빈 목록, 빈 값은 뺌)"""
    a = deref(dict.get(o, key)) if isinstance(o, DictionaryObject) else None
    return [v for v in items(a) if deref(v) is not None] if isinstance(a, ArrayObject) else []


def tree(node, key, depth=0):
    """이름 나무·번호 나무 → [(이름/번호, 값(안 풀린 채))]"""
    node = deref(node)
    out = []
    if not isinstance(node, DictionaryObject) or depth > 40:
        return out
    a = deref(dict.get(node, key))
    if isinstance(a, ArrayObject):
        a = list(items(a))
        out += [(deref(a[i]), a[i + 1]) for i in range(0, len(a) - 1, 2)]
    for k in rows_of(node, "/Kids"):
        out += tree(k, key, depth + 1)
    return out


class Book:
    """읽는 문서 하나에서 미리 알아 둘 것 (여러 파일로 나눌 때 다시 찾지 않게)"""

    def __init__(self, reader):
        self.r = reader
        self.root = reader.trailer["/Root"]
        self.pages = list(reader.pages)
        self.num = {p.indirect_reference.idnum: i for i, p in enumerate(self.pages) if p.indirect_reference is not None}
        self.nodes = set()       # 쪽 묶음들 (종류 표시가 없는 문서도 알아보게 쪽에서 거슬러 올라가 모음)
        for p in self.pages:
            u = dict.get(p, "/Parent")
            while isinstance(u, IndirectObject) and u.idnum not in self.nodes:
                self.nodes.add(u.idnum)
                o = deref(u)
                u = dict.get(o, "/Parent") if isinstance(o, DictionaryObject) else None
        self._dests = self._ptree = None

    def dests(self):
        """이름 자리 {이름: 자리 목록}"""
        if self._dests is None:
            d = {}
            for k, v in tree((deref(self.root.get("/Names")) or {}).get("/Dests"), "/Names"):
                d[str(k)] = v
            old = deref(self.root.get("/Dests"))
            for k in old or ():
                d[str(k)] = raw(old, k)
            self._dests = d
        return self._dests

    def where(self, dest, depth=0):
        """링크·책갈피의 자리 → (쪽 번호 또는 None(모름), 자리 목록). 이름이면 풀어서"""
        dest = deref(dest)
        if isinstance(dest, DictionaryObject):
            dest = deref(dest.get("/D"))
        if isinstance(dest, (str, bytes)) and depth < 3:
            v = self.dests().get(dest if isinstance(dest, str) else bytes(dest).decode("latin-1"))
            return self.where(v, depth + 1) if v is not None else (None, None)
        if isinstance(dest, ArrayObject) and len(dest):
            p = list.__getitem__(dest, 0)
            if isinstance(p, IndirectObject):
                return self.num.get(p.idnum, -1), dest
            if isinstance(p, int):   # 쪽 번호를 숫자로 적은 문서
                return (int(p) if 0 <= p < len(self.pages) else -1), dest
        return None, None

    def parent_tree(self):
        if self._ptree is None:
            st = deref(self.root.get("/StructTreeRoot"))
            self._ptree = dict(tree(st.get("/ParentTree"), "/Nums")) if st else {}
        return self._ptree

    def annots(self, i):
        a = deref(self.pages[i].get("/Annots"))
        return list(items(a)) if isinstance(a, ArrayObject) else []


def action_dest(o):
    """링크 등의 자리 (문서 안 이동일 때만)"""
    if "/Dest" in o:
        return raw(o, "/Dest")
    a = deref(o.get("/A"))
    if isinstance(a, DictionaryObject) and a.get("/S") == "/GoTo" and "/D" in a:
        return raw(a, "/D")
    return None


class Copier:
    """문서 하나에서 쓸 쪽만 w 로 베낌"""

    def __init__(self, w, book, main):
        self.w, self.b, self.main = w, book, main
        self.map = {}            # 읽는 번호 → 쓰는 참조 (None = 끊음)
        self.todo = []
        self.keep = {}           # 쪽 번호 → 새 쪽
        self.tags = None         # 남길 꼬리표 번호들 (None = 모두)
        self.later = []          # [(새 사전, 자리 목록)] 자리를 풀어 적어야 하는 링크

    # ---- 베끼기
    def ref(self, r, key=None):
        n = r.idnum
        if n not in self.map:
            if n in self.b.num:       # 등록 안 된 쪽 = 안 쓰는 쪽 (종류 표시가 없는 쪽도)
                self.map[n] = None
                return None
            if n in self.b.nodes:
                self.map[n] = self.w._pages
                return self.w._pages
            o = self.b.r.get_object(r)
            if isinstance(o, DictionaryObject):
                t = o.get("/Type")
                if t == "/Page":      # 쪽 목록에 없는 쪽
                    self.map[n] = None
                    return None
                if t == "/Pages":
                    self.map[n] = self.w._pages
                    return self.w._pages
                if self.tags is not None and "/S" in o and "/P" in o and n not in self.tags:
                    self.map[n] = None
                    return None
            if isinstance(o, (DictionaryObject, ArrayObject)):
                c = self._shell(o)
                self.map[n] = self.w._add_object(c)
                self.todo.append((o, c, key))
            else:
                self.map[n] = self.w._add_object(self._plain(o) if o is not None else NullObject())
        return self.map[n]

    @staticmethod
    def _plain(o):
        """참조가 아닌 낱값 (번호표가 붙은 것은 새로 만들어 원본에 표시가 안 남게)"""
        if getattr(o, "indirect_reference", None) is None:
            return o
        if isinstance(o, TextStringObject):
            n = TextStringObject(o)
            n.__dict__.update({k: v for k, v in o.__dict__.items() if k != "indirect_reference"})
            return n
        for t in (ByteStringObject, NameObject, NumberObject):
            if isinstance(o, t):
                return t(o)
        if isinstance(o, BooleanObject):
            return BooleanObject(o.value)
        return NullObject() if isinstance(o, NullObject) else type(o)(o)

    @staticmethod
    def _shell(o):
        if isinstance(o, StreamObject):
            c = type(o)()
            c._data = o._data
            return c
        return ArrayObject() if isinstance(o, ArrayObject) else DictionaryObject()

    def value(self, v, key=None):
        """값 베끼기. 끊긴 것은 None"""
        if not isinstance(v, (IndirectObject, DictionaryObject, ArrayObject)):
            return v
        r = v if isinstance(v, IndirectObject) else getattr(v, "indirect_reference", None)
        if r is not None:
            return self.ref(r, key)
        c = self._shell(v)
        self.fill(v, c, key)
        return c

    def fill(self, o, c, key=None, skip=()):
        if isinstance(o, ArrayObject):
            for v in items(o):
                if key in LISTS and deref(v) is None:
                    continue
                if self.tags is not None and key == "/K" and self._lost_mark(v):
                    continue
                n = self.value(v, key)
                if n is None and key in LISTS:
                    continue
                c.append(NullObject() if n is None else n)
            return c
        for k in o:
            if k in skip or (not self.main and k in ("/StructParent", "/StructParents")):
                continue
            v = raw(o, k)
            if self.tags is not None and k == "/K" and "/S" in o and self._lost_page(o) and isinstance(deref(v), (ArrayObject, int)):
                v = ArrayObject([x for x in (items(deref(v)) if isinstance(deref(v), ArrayObject) else [v]) if not isinstance(deref(x), int)])
            n = self.value(v, k)
            if n is not None:
                c[NameObject(k)] = n
        return c

    def _lost_page(self, o):
        p = dict.get(o, "/Pg")
        return isinstance(p, IndirectObject) and self.b.num.get(p.idnum) not in self.keep

    def _lost_mark(self, v):
        """지운 쪽의 글 자리를 가리키는 꼬리표 조각"""
        v = deref(v)
        return isinstance(v, DictionaryObject) and "/S" not in v and self._lost_page(v)

    def run(self):
        while self.todo:
            self.fill(*self.todo.pop())
        for c, dest in self.later:
            c[NameObject("/Dest")] = self.value(dest)
        self.later = []
        while self.todo:
            self.fill(*self.todo.pop())

    # ---- 쪽
    def add_pages(self, idxs):
        b, w = self.b, self.w
        for i in idxs:
            p = b.pages[i]
            n = pypdf.PageObject(w)
            r = w._add_object(n)
            n.indirect_reference = r
            self.keep[i] = n
            if p.indirect_reference is not None:
                self.map[p.indirect_reference.idnum] = r
        self.dropped = [i for i in range(len(b.pages)) if i not in self.keep]
        mine = {a.idnum for i in idxs for a in b.annots(i) if isinstance(a, IndirectObject)}
        for i in self.dropped:
            for a in b.annots(i):
                if isinstance(a, IndirectObject) and a.idnum not in mine:
                    self.map[a.idnum] = None
        for f in rows_of(deref(b.root.get("/AcroForm")), "/Fields"):
            self._dead_field(f)
        if self.dropped and self.main and "/StructTreeRoot" in b.root:
            self._live_tags()
        for i in idxs:
            p, n = b.pages[i], self.keep[i]
            self.fill(p, n, skip=("/Parent", "/Annots") + (("/B",) if self.dropped else ()))
            n[NameObject("/Type")] = NameObject("/Page")
            n[NameObject("/Parent")] = w._pages
            an = self._annots(b.annots(i))
            if an:
                n[NameObject("/Annots")] = an

    def _annots(self, src):
        out = ArrayObject()
        for a in src:
            o = deref(a)
            if not isinstance(o, DictionaryObject):
                continue
            dest, fix = action_dest(o), None
            if dest is not None:
                pg, arr = self.b.where(dest)
                if pg is None:
                    if not self.main:
                        pg = -1       # 끼운 문서의 모르는 이름
                elif not self.main or (arr is not None and isinstance(list.__getitem__(arr, 0), int)):
                    if pg in self.keep:
                        fix = ArrayObject([self.b.pages[pg].indirect_reference] + list(items(arr))[1:])
                if pg is not None and pg not in self.keep:
                    if o.get("/Subtype") == "/Link":
                        if isinstance(a, IndirectObject):
                            self.map[a.idnum] = None
                        continue
                    dest = None
            c = self.value(a)
            if c is None:
                continue
            if fix is not None or (dest is None and action_dest(o) is not None):
                n = c.get_object()
                if isinstance(a, IndirectObject):   # 아직 안 채운 것 → 지금 채움
                    self.todo = [t for t in self.todo if t[1] is not n]
                    self.fill(o, n, skip=("/Dest", "/A"))
                else:
                    n.pop("/Dest", None), n.pop("/A", None)
                if fix is not None:
                    self.later.append((n, fix))
            out.append(c)
        return out

    def _dead_field(self, f, depth=0):
        """칸이 모두 지운 쪽에 있던 양식 칸 → 끊음. 돌려줌: 죽었나"""
        o = deref(f)
        if not isinstance(o, DictionaryObject) or depth > 32:
            return False
        if isinstance(f, IndirectObject) and self.map.get(f.idnum, 0) is None:
            return True
        kids = rows_of(o, "/Kids")
        if kids and all([self._dead_field(k, depth + 1) for k in kids]):
            if isinstance(f, IndirectObject):
                self.map[f.idnum] = None
            return True
        return False

    def _live_tags(self):
        """남은 쪽에서 닿는 꼬리표와 그 윗것들"""
        pt, live = self.b.parent_tree(), set()
        for i in self.keep:
            keys = [self.b.pages[i].get("/StructParents")] + [deref(a).get("/StructParent") for a in self.b.annots(i) if isinstance(deref(a), DictionaryObject)]
            for k in keys:
                v = pt.get(k) if k is not None else None
                o = deref(v)
                for e in (items(o) if isinstance(o, ArrayObject) else [v]):
                    while isinstance(e, IndirectObject) and e.idnum not in live:
                        live.add(e.idnum)
                        o = deref(e)
                        e = dict.get(o, "/P") if isinstance(o, DictionaryObject) else None
        self.tags = live

    # ---- 문서 뿌리
    def copy_root(self):
        b, w, root = self.b, self.w, self.b.root
        new = w._root_object
        cut = bool(self.dropped)
        skip = {"/Type", "/Pages", "/Perms", "/PageLabels"}    # /Perms = 서명으로 잠근 정보(새로 저장하면 맞지 않음)
        if cut:
            skip |= {"/Outlines", "/Names", "/Dests", "/Threads", "/StructTreeRoot"}
        pg, _ = b.where(action_dest({"/Dest": raw(root, "/OpenAction")}) if isinstance(deref(root.get("/OpenAction")), ArrayObject) else
                        action_dest({"/A": deref(root["/OpenAction"])})) if "/OpenAction" in root else (None, None)
        if pg is not None and pg not in self.keep:
            skip.add("/OpenAction")
        self.fill(root, new, skip=skip)
        if cut:
            self._names(root, new)
            self._outlines(root, new)
            self._struct(root, new)

    def _names(self, root, new):
        old = deref(root.get("/Names"))
        if isinstance(old, DictionaryObject):
            nd = DictionaryObject()
            self.fill(old, nd, skip=("/Dests",))
            flat = ArrayObject()
            for k, v in tree(old.get("/Dests"), "/Names"):
                if b_in(self.b.where(v)[0], self.keep):
                    flat += [k, self.value(v)]
            if flat:
                nd[NameObject("/Dests")] = DictionaryObject({NameObject("/Names"): flat})
            if nd:
                new[NameObject("/Names")] = self.w._add_object(nd)
        old = deref(root.get("/Dests"))
        if isinstance(old, DictionaryObject):
            new[NameObject("/Dests")] = DictionaryObject({NameObject(k): self.value(raw(old, k)) for k in old if b_in(self.b.where(raw(old, k))[0], self.keep)})

    def _outlines(self, root, new):
        top = deref(root.get("/Outlines"))
        if not isinstance(top, DictionaryObject):
            return
        seen, w = set(), self.w

        def walk(node, depth):
            out, r = [], dict.get(node, "/First")
            while isinstance(r, IndirectObject) and r.idnum not in seen:
                seen.add(r.idnum)
                o = deref(r)
                if not isinstance(o, DictionaryObject):
                    break
                kids = walk(o, depth + 1) if depth < 60 else []
                d = action_dest(o)
                gone = d is not None and not b_in(self.b.where(d)[0], self.keep)
                if not gone or kids:
                    out.append((r, o, kids, gone))
                r = dict.get(o, "/Next")
            return out
        rows = walk(top, 0)
        if not rows:
            return
        ref0 = w._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Outlines")}))

        def make(rows, parent):
            """돌려줌: 펼쳤을 때 보이는 개수"""
            refs = []
            for r, o, kids, gone in rows:
                self.map[r.idnum] = w._add_object(DictionaryObject())
                refs.append(self.map[r.idnum])
            total = len(rows)
            for i, (r, o, kids, gone) in enumerate(rows):
                n = refs[i].get_object()
                self.fill(o, n, skip=("/First", "/Last", "/Next", "/Prev", "/Parent", "/Count", "/SE") + (("/Dest", "/A") if gone else ()))
                n[NameObject("/Parent")] = parent
                if i:
                    n[NameObject("/Prev")] = refs[i - 1]
                if i + 1 < len(refs):
                    n[NameObject("/Next")] = refs[i + 1]
                if kids:
                    c, open_ = make(kids, refs[i]), int(o.get("/Count", 0) or 0) > 0
                    n[NameObject("/Count")] = NumberObject(c if open_ else -c)
                    total += c if open_ else 0
            p = parent.get_object()
            p[NameObject("/First")], p[NameObject("/Last")] = refs[0], refs[-1]
            return total
        ref0.get_object()[NameObject("/Count")] = NumberObject(make(rows, ref0))
        new[NameObject("/Outlines")] = ref0

    def _struct(self, root, new):
        st = deref(root.get("/StructTreeRoot"))
        if not isinstance(st, DictionaryObject) or not self.tags:
            return
        nd = DictionaryObject()
        r = self.w._add_object(nd)
        sr = dict.get(root, "/StructTreeRoot")
        if isinstance(sr, IndirectObject):
            self.map[sr.idnum] = r
        self.fill(st, nd, skip=("/ParentTree", "/IDTree"))
        keys = set()
        for i in self.keep:
            keys |= {self.b.pages[i].get("/StructParents")} | {deref(a).get("/StructParent") for a in self.b.annots(i) if isinstance(deref(a), DictionaryObject)}
        pt, nums = self.b.parent_tree(), ArrayObject()
        for k in sorted(k for k in keys if k is not None and k in pt):
            v = self.value(pt[k])
            if v is not None:
                nums += [NumberObject(k), v]
        nd[NameObject("/ParentTree")] = self.w._add_object(DictionaryObject({NameObject("/Nums"): nums}))
        new[NameObject("/StructTreeRoot")] = r


def b_in(pg, keep):
    return pg is None or pg in keep


# ================================================================ 문서 합치기
def new_doc(books, plan):
    """books = {열쇠: Book}, plan = [(열쇠, 쪽 번호)]. 첫 열쇠가 바탕 문서(책갈피·첨부·제목 등을 이어받음).
    돌려줌: (PdfWriter, [새 쪽])"""
    w = pypdf.PdfWriter()
    main = next(iter(books))
    w._info_obj = None
    w._objects[0] = None     # pypdf 가 넣는 문서 정보 대신 원래 것
    cps, first = [], {}
    for at, (key, i) in enumerate(plan):
        c = next((c for c in cps if c["key"] == key and i not in c["at"]), None)
        if c is None:
            c = {"key": key, "at": {}}
            cps.append(c)
        c["at"][i] = at
    pages = [None] * len(plan)
    for c in cps:
        c["cp"] = cp = Copier(w, books[c["key"]], c["key"] == main and not any(x is not c and x["key"] == main and "cp" in x for x in cps))
        cp.add_pages(list(c["at"]))
        for i, at in c["at"].items():
            pages[at] = cp.keep[i]
        if cp.main:
            first["cp"] = cp
            cp.copy_root()
        cp.run()
    root, pg = w._root_object, w._pages.get_object()
    pg[NameObject("/Kids")] = ArrayObject([p.indirect_reference for p in pages])
    pg[NameObject("/Count")] = NumberObject(len(pages))
    w.flattened_pages = list(pages)
    _labels(w, books, plan, main)
    for c in cps:
        if not c["cp"].main:
            _merge_layers(w, c["cp"])
            _merge_forms(w, c["cp"])
    m, cp = books[main], first.get("cp")
    inf = deref(m.r.trailer.get("/Info"))
    if isinstance(inf, DictionaryObject) and cp is not None:
        nd = DictionaryObject()
        cp.fill(inf, nd)
        cp.run()
        w._info_obj = w._add_object(nd)
    ids = deref(m.r.trailer.get("/ID"))
    if isinstance(ids, ArrayObject) and len(ids) == 2:
        w._ID = ArrayObject([ByteStringObject(x.original_bytes) if isinstance(x, (TextStringObject, ByteStringObject)) else x for x in ids])
    head = m.r.pdf_header if isinstance(m.r.pdf_header, str) else "%PDF-1.7"
    w.pdf_header = head if "%PDF-1.5" <= head[:8] < "%PDF-3" else "%PDF-1.7"
    if "/AcroForm" in root and isinstance(root["/AcroForm"], DictionaryObject):
        af = root["/AcroForm"]
        if "/SigFlags" in af:   # '덧붙여 저장만 하라'는 표시는 새로 쓴 파일에 안 맞음
            af[NameObject("/SigFlags")] = NumberObject(int(af["/SigFlags"]) & ~2)
    log.info("새 문서: 쪽 %d개 (문서 %d개), 개체 %d개, 바탕에서 뺀 쪽 %d개", len(pages), len(books), len(w._objects), len(cp.dropped) if cp else 0)
    return w, pages


def _label_of(rows, i):
    """(모양, 앞글, 번호)"""
    hit = None
    for k, v in rows:
        if isinstance(k, int) and k <= i:
            hit = (k, deref(v))
    if hit is None or not isinstance(hit[1], DictionaryObject):
        return None
    return hit[1].get("/S"), hit[1].get("/P"), int(hit[1].get("/St", 1) or 1) + i - hit[0]


def _labels(w, books, plan, main):
    """쪽 이름표: 원래 쪽은 원래 이름을 들고 다님. 끼운 쪽은 그냥 쪽 번호"""
    rows = sorted(tree(books[main].root.get("/PageLabels"), "/Nums"), key=lambda t: t[0] if isinstance(t[0], int) else 0)
    if not rows:
        return
    nums, prev = ArrayObject(), None
    for at, (key, i) in enumerate(plan):
        s, p, n = (_label_of(rows, i) if key == main else None) or ("/D", None, at + 1)
        if prev is None or (s, p) != prev[:2] or (s is not None and n != prev[2] + 1):
            d = DictionaryObject()
            if s is not None:
                d[NameObject("/S")] = NameObject(s)
            if p is not None:
                d[NameObject("/P")] = TextStringObject(p)
            if n != 1:
                d[NameObject("/St")] = NumberObject(n)
            nums += [NumberObject(at), d]
        prev = (s, p, n)
    w._root_object[NameObject("/PageLabels")] = DictionaryObject({NameObject("/Nums"): nums})


def _merge_layers(w, cp):
    """끼운 문서의 레이어와 켬·끔 상태"""
    oc = deref(cp.b.root.get("/OCProperties"))
    if not isinstance(oc, DictionaryObject):
        return
    d = deref(oc.get("/D")) or {}
    ids = lambda k: {r.idnum for r in rows_of(d, k) if isinstance(r, IndirectObject)}
    on, off, base_off = ids("/ON"), ids("/OFF"), d.get("/BaseState") == "/OFF"
    all_, hide = ArrayObject(), ArrayObject()
    for r in rows_of(oc, "/OCGs"):
        if isinstance(r, IndirectObject) and cp.map.get(r.idnum) is not None:   # 끼운 쪽이 쓰는 것만
            all_.append(cp.map[r.idnum])
            if r.idnum in off or (base_off and r.idnum not in on):
                hide.append(cp.map[r.idnum])
    if not all_:
        return
    root = w._root_object
    if "/OCProperties" not in root:
        root[NameObject("/OCProperties")] = DictionaryObject({NameObject("/OCGs"): ArrayObject(), NameObject("/D"): DictionaryObject()})
    new = root["/OCProperties"]
    nd = new["/D"]
    _add(new, "/OCGs", all_)
    _add(nd, "/OFF", hide)
    if nd.get("/BaseState") == "/OFF":
        _add(nd, "/ON", [r for r in all_ if r not in hide])


def _add(d, key, refs):
    if refs:
        d[NameObject(key)] = ArrayObject(rows_of(d, key)) + ArrayObject(refs)


def _merge_forms(w, cp):
    """끼운 문서의 양식 칸을 문서 칸 목록에. 같은 이름이 있으면 이름 뒤에 번호 (값이 서로 섞이지 않게)"""
    af = deref(cp.b.root.get("/AcroForm"))
    refs = [cp.map[f.idnum] for f in rows_of(af, "/Fields") if isinstance(f, IndirectObject) and cp.map.get(f.idnum) is not None]
    if not refs:
        return
    root = w._root_object
    if not isinstance(deref(dict.get(root, "/AcroForm")), DictionaryObject):
        root[NameObject("/AcroForm")] = w._add_object(DictionaryObject({NameObject("/Fields"): ArrayObject()}))
    new = root["/AcroForm"]
    names = {str(deref(r).get("/T")) for r in rows_of(new, "/Fields") if isinstance(deref(r), DictionaryObject)}
    for r in refs:
        o = r.get_object()
        t, k = str(o.get("/T", "")), 2
        if t and t in names:
            while f"{t}_{k}" in names:
                k += 1
            cp.w._renamed = getattr(cp.w, "_renamed", []) + [(o, f"{t}_{k}")]   # 값을 넣은 다음에 바꿈 (값은 원래 이름으로 찾음)
            t = f"{t}_{k}"
        names.add(t)
        for key in ("/DA", "/Q"):
            if key in af and key not in o and af.get(key) != new.get(key):
                o[NameObject(key)] = cp.value(raw(af, key))
    _add(new, "/Fields", refs)
    for key in ("/DA", "/Q", "/NeedAppearances"):
        if key in af and key not in new:
            new[NameObject(key)] = cp.value(raw(af, key))
    dr = deref(af.get("/DR"))
    if isinstance(dr, DictionaryObject):
        nd = new["/DR"] if "/DR" in new else DictionaryObject()
        for k in dr:
            o = deref(dr[k])
            if not isinstance(o, DictionaryObject):
                continue
            sub = DictionaryObject({NameObject(x): raw(nd[k], x) for x in nd[k]}) if k in nd else DictionaryObject()
            for x in o:
                if x not in sub:
                    sub[NameObject(x)] = cp.value(raw(o, x))
            nd[NameObject(k)] = sub
        new[NameObject("/DR")] = nd
    cp.run()


def rename_fields(w):
    for o, t in getattr(w, "_renamed", []):
        o[NameObject("/T")] = TextStringObject(t)


def drop_old_xfa(w):
    """칸 값·쪽이 바뀌면 XFA 사본은 옛 내용 → 뺌 (칸이 하나도 없는 XFA 전용 문서는 그대로)"""
    af = deref(w._root_object.get("/AcroForm"))
    if isinstance(af, DictionaryObject) and "/XFA" in af and rows_of(af, "/Fields"):
        del af[NameObject("/XFA")]
        log.info("옛 XFA 사본 뺌")


def move_tags(w, moved):
    """moved = {옛 묶음 번호: 글을 뺀 새 묶음}. 옛 묶음을 가리키던 꼬리표를 새 묶음으로 (안 그러면 옛 글이 든 묶음이 파일에 남음)"""
    for o in w._objects if moved else ():
        if not isinstance(o, DictionaryObject) or "/S" not in o or "/K" not in o:
            continue
        k = deref(dict.get(o, "/K"))
        for c in map(deref, items(k) if isinstance(k, ArrayObject) else [k]):
            f = dict.get(c, "/Stm") if isinstance(c, DictionaryObject) else None
            if isinstance(f, IndirectObject) and f.idnum in moved:
                c[NameObject("/Stm")] = moved[f.idnum]


def forget_tags(w, marks):
    """지운 글을 읽어 주는 꼬리표(태그)의 글 사본 빼기. marks = {꼬리표 목록 번호(쪽·묶음의 /StructParents): 지운 글이 들어 있던 표시 번호들}"""
    st = deref(w._root_object.get("/StructTreeRoot"))
    if not marks or not isinstance(st, DictionaryObject):
        return 0
    if getattr(w, "_ptree", None) is None:
        w._ptree = dict(tree(st.get("/ParentTree"), "/Nums"))
    n, seen = 0, set()
    for key, mcids in marks.items():
        arr = deref(w._ptree.get(key))
        if not isinstance(arr, ArrayObject):
            continue
        for m in mcids:
            e = list.__getitem__(arr, m) if 0 <= m < len(arr) else None
            while isinstance(e, IndirectObject) and e.idnum not in seen:
                seen.add(e.idnum)
                o = deref(e)
                if not isinstance(o, DictionaryObject) or "/S" not in o:
                    break
                for k in OLD_TEXT:
                    if k in o:
                        del o[k]
                        n += 1
                e = dict.get(o, "/P")
    return n


# ================================================================ 저장 전 검사
def _sum(s):
    return hashlib.blake2b(s._data if isinstance(s._data, bytes) else bytes(s._data), digest_size=16).digest()


def page_streams(page):
    """쪽 내용 조각들"""
    c = deref(dict.get(page, "/Contents"))
    return [x for x in (map(deref, items(c)) if isinstance(c, ArrayObject) else [c]) if isinstance(x, StreamObject) and len(x._data) > 24]


def banned(books, plan, changed):
    """남으면 안 되는 쪽 내용의 지문: 지운 쪽 + 글을 지운 쪽(changed = plan 안의 자리)의 원래 내용. 그대로 쓰는 쪽과 같은 내용은 뺌"""
    bad, ok, used = {}, set(), set()
    for at, (key, i) in enumerate(plan):
        used.add((key, i))
        for s in page_streams(books[key].pages[i]):
            if at in changed:
                bad[_sum(s)] = (key, i)
            else:
                ok.add(_sum(s))
    for key, b in books.items():
        for i, p in enumerate(b.pages):
            if (key, i) not in used:
                bad.update({_sum(s): (key, i) for s in page_streams(p)})
    return set(bad) - ok


def check(w, n, bad):
    """파일에 쓸 개체를 모두 세어 봄. 어긋나면 SaveCheckError"""
    ids = {r.idnum for r in items(w._pages.get_object()["/Kids"])}
    extra = left = 0
    for i, o in enumerate(w._objects):
        if not isinstance(o, DictionaryObject):
            continue
        if o.get("/Type") == "/Page" and i + 1 not in ids:
            extra += 1
        if bad and isinstance(o, StreamObject) and len(o._data) > 24 and _sum(o) in bad:
            left += 1
    log.info("저장 전 검사: 쪽 %d개, 목록에 없는 쪽 %d개, 남은 옛 내용 %d개 (찾은 지문 %d개)", len(ids), extra, left, len(bad))
    if extra or left or len(ids) != n:
        raise SaveCheckError(f"쪽 {len(ids)}/{n}, 숨은 쪽 {extra}, 옛 내용 {left}")


# ================================================================ 암호·제한 그대로
def keep_lock(w, reader):
    """원래 걸린 암호·제한을 그대로 (여는 암호·관리 암호를 몰라도 — 파일을 잠근 열쇠와 암호 정보를 그대로 씀)"""
    enc = reader._encryption
    old = deref(reader.trailer["/Encrypt"])
    nd = DictionaryObject()

    def cp(v):
        v = deref(v)
        if isinstance(v, DictionaryObject):
            return DictionaryObject({NameObject(k): cp(raw(v, k)) for k in v})
        if isinstance(v, ArrayObject):
            return ArrayObject([cp(x) for x in items(v)])
        return ByteStringObject(v.original_bytes) if isinstance(v, (TextStringObject, ByteStringObject)) else Copier._plain(v)
    nd.update(cp(old))
    w._add_object(nd)
    w._encrypt_entry = nd
    w._encryption = enc if enc.EncryptMetadata else _PlainMeta(enc)
    w._ID = ArrayObject([ByteStringObject(enc.id1_entry), ByteStringObject(enc.id1_entry)])   # 열쇠를 만든 값이라 원래 것이어야 함


class _PlainMeta:
    """문서 정보(XMP)는 잠그지 않는 문서"""

    def __init__(self, enc):
        self.enc = enc

    def encrypt_object(self, o, n, g):
        if isinstance(o, StreamObject) and o.get("/Type") == "/Metadata":
            return o
        return self.enc.encrypt_object(o, n, g)


def lock_state(reader):
    """(암호·제한이 걸렸나, 사용 제한이 있나)"""
    if not reader.is_encrypted:
        return False, False
    p = reader._encryption.P
    return True, (p & 0xF3C) != 0xF3C   # 인쇄·고치기·복사·쪽지·양식·읽어 주기·모으기·고화질 인쇄 가운데 하나라도 막힘


def signed(reader):
    """전자서명이 들어 있나"""
    root = deref(reader.trailer["/Root"]) or {}
    if "/Perms" in root and "/DocMDP" in root["/Perms"]:
        return True

    def any_sig(f, ft, depth=0):
        o = deref(f)
        if not isinstance(o, DictionaryObject) or depth > 32:
            return False
        ft = o.get("/FT", ft)
        if ft == "/Sig" and isinstance(deref(o.get("/V")), DictionaryObject):
            return True
        return any(any_sig(k, ft, depth + 1) for k in rows_of(o, "/Kids"))
    return any(any_sig(f, None) for f in rows_of(deref(root.get("/AcroForm")), "/Fields"))
