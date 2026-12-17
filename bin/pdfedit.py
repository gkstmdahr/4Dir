# -*- coding: utf-8 -*-
"""PDF 편집 (PDFEDIT_VER 2.0.0, 0.9.185 — 사용자 12/16 '1단계 + 2단계 전부'. 처음 만든 것은 0.9.122)

한 창에 세 탭:
- 쪽(Pages): 쪽 그림 목록 — 끌어서 순서 바꾸기, 왼쪽·오른쪽 돌리기, 지우기(Del), 다른 PDF·그림 끼워 넣기(바깥에서 끌어 넣기도), 고른 쪽 빼서 새 파일
- 편집(Edit): 글자 고치기 · 글자 넣기 · 그림 · 가리기 상자 · 도형(네모·동그라미·선·화살표·밑줄·취소선) · 펜 · 형광펜 · 지우개 · 고르기 ·
  양식 채우기 · 쪽 번호 · 워터마크, 되돌리기(Ctrl+Z)/다시 하기(Ctrl+Y)
- 나누기(Split): 쪽마다 한 파일 / 원하는 쪽만 한 파일 / 몇 쪽씩 — 지금 편집한 상태 그대로
저장: [다른 이름으로 저장] (기본 '이름_편집.pdf') / [원본에 저장] (확인 후 임시 파일 → 바꿔치기) / [암호…]

구현 메모
- 읽기: pypdf(BSD) + QtPdf(그림 그리기). 원본은 바이트로 읽어 메모리에서 다룸 → 원본 파일을 붙잡지 않아 원본에 저장 가능
- 저장은 pdfsave 가 원본 뿌리부터 새로 지음(책갈피·첨부·링크·레이어 유지, 숨은 쪽 없음, 저장 전 검사). 누른 순간의 사본(Snapshot)과 새로 연 원본으로만
- 원래 글자 찾기·지우기·얹기·양식은 pdfcontent(엔진). pypdfium2 는 글자를 고치거나 덮을 때 처음 불러옴
- 펜·형광펜은 PDF 표준 주석(/Ink) + 겉모양(/AP), 나머지는 쪽 내용에 진짜 글자·그림·도형으로 얹음
- 넣은 것(dict)은 한 번 만들면 고치지 않고 새 사본으로 바꿈 → 되돌리기는 목록을 통째로 바꿔 끼우면 됨
- 무거운 일(저장·나누기·지우기 검사)은 뒤 스레드. 저장 중에는 누르기·단축키·편집을 막고 창은 살아 있음
- 좌표: 화면(보이는 방향, 위 왼쪽 0, 단위 pt) ↔ PDF 원래 좌표(쪽 /Rotate + 이번에 돌린 각도 반영) — d2n / n2d
- 문서 글 내용·암호는 로그에 남기지 않음
로그: bin\\log\\4Dir.log [QE.pdfedit] [QE.pdfcontent] [QE.pdfsave] [QE.pdfcrypt]
"""
import copy
import gc
import io
import math
import os
import re
import stat
import time
import uuid
import logging
import tempfile
import threading

from i18n import T
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

import imgedit
import pdftools
from pdftools import pypdf
import pdfcontent as pc
import pdfsave
from pypdf import Transformation
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject,
                           NumberObject, TextStringObject)

try:
    from PySide6.QtPdf import QPdfDocument, QPdfDocumentRenderOptions
    HAVE_QTPDF = True
except Exception:   # 배포판에 QtPdf 가 없으면 창 대신 안내
    HAVE_QTPDF = False

PDFEDIT_VER = "2.0.4"   # 2.0.4: 편집 탭에서 ← → = 이전·다음 쪽 (탭 줄은 자판으로 안 넘어감) / 2.0.3: 옵션 줄 높이 고정(도구를 바꿔도 문서가 안 움직임), 체크 표시 도구(양식 채우기는 칸이 있는 문서에서만), [ ]·Alt+오른쪽 끌기 = 크기 / 2.0.2: 도구를 왼쪽 아이콘으로(그림 편집 창과 같은 그림), 가리기 = 배경 그대로, 안내 한 줄 / 2.0.1: 최대화 단추, 단추 설명 자세히, 고르기→옮기기, 워터마크 종류·내용 이름 (사용자 12/16) / 2.0.0: 기존 글자 고치기·진짜 글자 넣기·그림·가리기 상자·도형·고르기·다시 하기·쪽 번호·워터마크·양식·암호 / 1.1.0: 나누기 탭(우클릭 따로 있던 나누기 창을 합침, 편집한 쪽 그대로 나눔), 열 때 탭·쪽 지정, 저장하면 미리보기 다시 그림
log = logging.getLogger("QE.pdfedit")
THUMB = 150          # 쪽 목록 그림 긴 변(px)
HL_ALPHA = 0.35
TMP_HEAD = "~4dir_"      # 저장하는 동안만 있는 임시 파일
COLORS = ["#e53935", "#1e88e5", "#212121", "#43a047", "#fdd835", "#fb8c00", "#ffffff"]
TOOL_CSS = ("QToolButton{padding:3px 1px; border:1px solid transparent; border-radius:4px;} QToolButton:hover{border-color:palette(mid);}"
            "QToolButton:checked{background:#1e88e5; color:#ffffff;}")   # 고른 도구가 밝은·어두운 화면 모두에서 보이게
SHAPES = ("rect", "ellipse", "line", "arrow", "underline", "strike")
PENS = ("ink", "hl")
LINES = ("line", "arrow", "underline", "strike")
PICKABLE = ("text", "edit", "image", "cover") + SHAPES   # 고르기 도구로 잡히는 것


# ================================================================ 문서·쪽 모델
def drop_reader(r):
    """읽던 문서 놓기 (개체들이 서로 물고 있어 그냥 두면 메모리가 한참 뒤에야 돌아옴)"""
    if r is not None:
        r.resolved_objects.clear()
        r.xref.clear()
        r.trailer.clear()
        r.flattened_pages = None
        r.stream.close()


def annot_boxes(page, idx):
    """원래 들어 있던 보이는 주석·양식 칸 ({번호: 자리}, 양식 칸이 있나)"""
    out, form = {}, False
    try:
        an = page.get("/Annots")
        for i, a in enumerate(an.get_object() if an is not None else []):
            a = a.get_object()
            if isinstance(a, DictionaryObject) and a.get("/Subtype") not in ("/Link", "/Popup") and "/Rect" in a:
                out[i] = pc._rect(a)
                form |= a.get("/Subtype") == "/Widget"
    except Exception:
        log.exception("주석 읽기 실패 %d쪽", idx + 1)
    return out, form


class Src:
    """원본 파일 하나 (편집 대상 또는 끼워 넣은 파일)"""

    def __init__(self, data, name, password=None, main=False):
        self.name = name
        self.data = data
        self.password = password
        self.main = main         # 편집하려고 연 문서 (끼워 넣은 것이 아님)
        self.reader = pc.open_reader(data, password)
        self.live = pc.Live(data, password)
        self.lock, self.limited = pdfsave.lock_state(self.reader)   # 암호·제한이 걸림, 사용 제한이 있음
        self.signed = pdfsave.signed(self.reader)
        self.form = {}           # 채운 양식 {칸 이름: 값} (고칠 때마다 새 dict)
        self._fields = {}
        self._annots = {}
        self._widgets = set()
        self.qdoc = None
        if HAVE_QTPDF:
            self.buf = QtCore.QBuffer()
            self.buf.setData(QtCore.QByteArray(data))
            self.buf.open(QtCore.QIODevice.ReadOnly)
            self.qdoc = QPdfDocument()
            if password:
                self.qdoc.setPassword(password)
            self.qdoc.load(self.buf)

    def fields(self, idx):
        """그 쪽의 양식 칸"""
        if idx not in self._fields:
            try:
                self._fields[idx] = pc.form_fields(self.reader.pages[idx])
            except Exception:
                log.exception("양식 읽기 실패 %d쪽", idx + 1)
                self._fields[idx] = []
        return self._fields[idx]

    def has_fields(self, idx):
        """양식 칸(단추·서명 칸 포함)이 있는 쪽인가 — QtPdf 는 칸을 안 그려서 PDFium 으로 그려야 함"""
        self.annot_rects(idx)
        return idx in self._widgets

    def annot_rects(self, idx):
        """원래 들어 있던 보이는 주석·양식 칸 {번호: 자리}"""
        if idx not in self._annots:
            self._annots[idx], form = annot_boxes(self.reader.pages[idx], idx)
            if form:
                self._widgets.add(idx)
        return self._annots[idx]

    def close(self):
        try:
            self.live.close()
            if self.qdoc is not None:
                self.qdoc.close()
            if getattr(self, "buf", None) is not None:
                self.buf.close()
                self.buf.setData(QtCore.QByteArray())
        except Exception:
            log.exception("원본 놓기 실패")
        drop_reader(self.reader)
        self.reader = self.qdoc = self.buf = self.data = self.password = None
        self._fields, self._annots, self.form = {}, {}, {}

class PageItem:
    """편집 중인 쪽 하나: 어느 원본의 몇 쪽 + 더 돌린 각도 + 이번에 넣은 것(annots)"""

    def __init__(self, src, idx):
        self.src, self.idx = src, idx
        self.rot = 0
        self.annots = []
        pg = src.reader.pages[idx]
        cb, mb = pg.cropbox, pg.mediabox
        x0, y0 = max(float(cb.left), float(mb.left)), max(float(cb.bottom), float(mb.bottom))   # 보이는 자리 = 두 상자가 겹친 곳 (PDF 규칙)
        x1, y1 = min(float(cb.right), float(mb.right)), min(float(cb.top), float(mb.top))
        if x1 - x0 < 1 or y1 - y0 < 1:
            x0, y0, x1, y1 = (float(v) for v in (mb.left, mb.bottom, mb.right, mb.top))
        self.x0, self.y0, self.w, self.h = x0, y0, x1 - x0, y1 - y0
        self.r0 = int(pg.get("/Rotate", 0) or 0) % 360

    @property
    def R(self):
        return (self.r0 + self.rot) % 360

    def disp_size(self, R=None):
        R = self.R if R is None else R
        return (self.w, self.h) if R in (0, 180) else (self.h, self.w)

    def d2n(self, dx, dy, R=None):
        """화면 좌표(pt, 위 왼쪽 0) → PDF 좌표"""
        R = self.R if R is None else R
        x0, y0, w, h = self.x0, self.y0, self.w, self.h
        if R == 0:
            return x0 + dx, y0 + h - dy
        if R == 90:
            return x0 + dy, y0 + dx
        if R == 180:
            return x0 + w - dx, y0 + dy
        return x0 + w - dy, y0 + h - dx

    def n2d(self, x, y, R=None):
        R = self.R if R is None else R
        x0, y0, w, h = self.x0, self.y0, self.w, self.h
        if R == 0:
            return x - x0, h - (y - y0)
        if R == 90:
            return y - y0, x - x0
        if R == 180:
            return w - (x - x0), y - y0
        return h - (y - y0), w - (x - x0)


def field_marks(item):
    """채운 양식 → (안 그릴 주석 번호, {번호: 체크 상태}, 우리가 그릴 [(칸, 값)]). 가리기 상자에 가린 칸은 빈 값"""
    form = item.src.form
    blank = pc.covered_fields(item) if any(a["kind"] == "cover" for a in item.annots) else ()
    if not form and not blank:
        return frozenset(), {}, []
    hide, states, paint = set(), {}, []
    for f in item.src.fields(item.idx):
        if f["name"] not in form and f["name"] not in blank:
            continue
        v = form.get(f["name"])
        if f["name"] in blank:
            v = "/Off" if f["kind"] in ("check", "radio") else [] if f["kind"] in ("combo", "list") else ""
        if pc.field_own_ap(f):
            states[f["i"]] = (v if v == f["on"] else "/Off").lstrip("/")
        else:
            hide.add(f["i"])
            paint.append((f, v))
    return frozenset(hide), states, paint


def base_key(item):
    """바탕 그림이 달라지는 조건 (같으면 다시 안 그림)"""
    hide, states, _ = field_marks(item)
    cov = pc.covered_annots(item, item.src.reader.pages[item.idx]) if any(a["kind"] == "cover" for a in item.annots) else ()
    back = tuple(id(a) for a in item.annots if a["kind"] == "wmark" and a["back"])
    return pc.killed(item), hide | frozenset(cov), tuple(sorted(states.items())), back


def render_base(item, long_px):
    """바탕 그림: 흰 종이 + 글 뒤 워터마크 + 원본 쪽(지운 글자·바꾼 칸은 빼고). 원래 /Rotate 반영, 이번 회전 전. 긴 변 long_px"""
    if item.src.qdoc is None:
        return QtGui.QImage()
    sz = item.src.qdoc.pagePointSize(item.idx)
    if sz.width() <= 0 or sz.height() <= 0:
        return QtGui.QImage()
    k = long_px / max(sz.width(), sz.height())
    W, H = max(1, round(sz.width() * k)), max(1, round(sz.height() * k))
    killed, hide, states, back = base_key(item)
    view0 = pc.qtf(pc.view(item, W / item.disp_size(item.r0)[0], item.r0))
    if killed or hide or states or item.src.has_fields(item.idx):
        live, parts = item.src.live, [t for t in killed if pc.is_part(t)]
        whole = [t for t in killed if not pc.is_part(t)]
        kw = dict(hide=hide, states=dict(states))
        im = live.render(item.idx, W, H, removed=whole + [t[1] for t in parts], **kw)
        if parts:   # 일부만 지우는 조각: 남는 글자 자리만 원래 그림에서 가져옴
            keep = QtGui.QPainterPath()
            keep.setFillRule(Qt.WindingFill)
            for _, path, hit in parts:
                for i, c in enumerate(live.cells(item.idx)[path]):
                    if i not in hit:
                        keep.addRect(QtCore.QRectF(c[1][0] - .3, c[1][1] - .3, c[1][2] - c[1][0] + .6, c[1][3] - c[1][1] + .6))
            p = QtGui.QPainter(im)
            p.setClipPath(view0.map(keep))
            p.setCompositionMode(QtGui.QPainter.CompositionMode_Source)
            p.drawImage(0, 0, live.render(item.idx, W, H, removed=whole, **kw))
            p.end()
    else:
        opt = QPdfDocumentRenderOptions()
        opt.setRenderFlags(QPdfDocumentRenderOptions.RenderFlag.Annotations)
        im = item.src.qdoc.render(item.idx, QtCore.QSize(W, H), opt)
    if im.isNull():
        return im
    out = QtGui.QImage(im.size(), QtGui.QImage.Format_RGB32)
    out.fill(Qt.white)   # PDF 배경이 투명이면 흰 종이로
    p = QtGui.QPainter(out)
    if back:
        p.save()
        p.setTransform(view0, True)
        for a in pc.effective(item):
            if a["kind"] == "wmark" and a["back"]:
                pc.paint_obj(p, a)
        p.restore()
    p.drawImage(0, 0, im)
    p.end()
    return out


def framed(img, box):
    """쪽 그림을 같은 크기 칸 가운데에 + 테두리·그림자 (흰 쪽이 배경과 섞이지 않게, 쪽 번호 줄이 가지런하게)"""
    out = QtGui.QImage(box, box, QtGui.QImage.Format_ARGB32)
    out.fill(Qt.transparent)
    if img.isNull():
        return out
    m = 6
    sc = img.scaled(box - m * 2, box - m * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    x = (box - sc.width()) // 2
    y = (box - sc.height()) // 2
    p = QtGui.QPainter(out)
    p.fillRect(x + 3, y + 3, sc.width(), sc.height(), QtGui.QColor(0, 0, 0, 50))
    p.drawImage(x, y, sc)
    p.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 110), 1))
    p.drawRect(x, y, sc.width() - 1, sc.height() - 1)
    p.end()
    return out


def rotated(img, deg):
    if not deg or img.isNull():
        return img
    return img.transformed(QtGui.QTransform().rotate(deg), Qt.SmoothTransformation)


def make_text_annot(item, text, dx, dy, size, color, max_w=None):
    """화면 좌표 (dx,dy) 에 넣을 글 (사용법 영상 만들기가 씀)"""
    return pc.make_text(item, text, dx, dy, size, color, wrap=max_w)


# ================================================================ 저장 (pypdf)
def _rgb(c):
    q = QtGui.QColor(c)
    return [FloatObject(round(q.redF(), 4)), FloatObject(round(q.greenF(), 4)), FloatObject(round(q.blueF(), 4))]


def _num(v):
    return FloatObject(round(float(v), 3))


def _stream(w, data, extra):
    s = DecodedStreamObject()
    s.set_data(data)
    for k, v in extra.items():
        s[NameObject(k)] = v
    s = s.flate_encode()
    return w._add_object(s)


def _annot_common(a, sub, rect):
    d = DictionaryObject()
    d[NameObject("/Type")] = NameObject("/Annot")
    d[NameObject("/Subtype")] = NameObject(sub)
    d[NameObject("/Rect")] = ArrayObject([_num(v) for v in rect])
    d[NameObject("/F")] = NumberObject(4)   # 인쇄
    d[NameObject("/NM")] = TextStringObject("4Dir-" + a["id"])
    d[NameObject("/T")] = TextStringObject("4Dir")
    d[NameObject("/M")] = TextStringObject(time.strftime("D:%Y%m%d%H%M%S"))
    d[NameObject("/C")] = ArrayObject(_rgb(a["color"]))
    return d


def ink_annot(w, a, covers=()):
    """펜·형광펜 주석. covers = 뒤에 그린 가리기 상자들 (그 자리는 안 보이게 잘라 냄)"""
    pts = a["pts"]
    hw = a["width"] / 2 + 1
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    rect = [min(xs) - hw, min(ys) - hw, max(xs) + hw, max(ys) + hw]
    hl = a["kind"] == "hl"
    r, g, b = (float(x) for x in _rgb(a["color"]))
    ops = ["q", pc.clip_ops(rect, covers), "/GS0 gs" if hl else "", f"{r:.4f} {g:.4f} {b:.4f} RG", f"{a['width']:.2f} w", "1 J 1 j"]
    ops.append(f"{pts[0][0]:.2f} {pts[0][1]:.2f} m")
    for x, y in (pts[1:] or [(pts[0][0] + 0.01, pts[0][1])]):
        ops.append(f"{x:.2f} {y:.2f} l")
    ops += ["S", "Q"]
    res = DictionaryObject()
    if hl:
        gs = DictionaryObject({NameObject("/Type"): NameObject("/ExtGState"), NameObject("/CA"): FloatObject(HL_ALPHA),
                               NameObject("/ca"): FloatObject(HL_ALPHA), NameObject("/BM"): NameObject("/Multiply")})
        res[NameObject("/ExtGState")] = DictionaryObject({NameObject("/GS0"): gs})
    ap = _stream(w, "\n".join(o for o in ops if o).encode("latin-1"), {
        "/Type": NameObject("/XObject"), "/Subtype": NameObject("/Form"),
        "/BBox": ArrayObject([_num(v) for v in rect]), "/Resources": res})
    d = _annot_common(a, "/Ink", rect)
    runs = [[]]
    for p in pts:   # 가린 자리의 점은 빼고 나눠 적음
        if any(c[0] <= p[0] <= c[2] and c[1] <= p[1] <= c[3] for c in covers):
            runs.append([])
        else:
            runs[-1].append(p)
    d[NameObject("/InkList")] = ArrayObject([ArrayObject([_num(v) for p in run for v in p]) for run in runs if run] or [ArrayObject([_num(v) for v in pts[0]])])
    d[NameObject("/BS")] = DictionaryObject({NameObject("/W"): _num(a["width"])})
    if hl:
        d[NameObject("/CA")] = FloatObject(HL_ALPHA)
        d[NameObject("/IT")] = NameObject("/InkHighlight")   # 형광펜 표시 (읽는 프로그램 참고용)
    d[NameObject("/AP")] = DictionaryObject({NameObject("/N"): ap})
    return d


class SnapSrc:
    """저장용 원본: 바이트에서 새로 연 것 (화면이 쓰는 것과 섞이지 않게). 양식 값은 그때의 사본"""

    def __init__(self, src):
        self.name, self.data, self.password, self.live, self.form, self.main = src.name, src.data, src.password, src.live, dict(src.form), src.main
        self._book = self._fields = None
        self._annots = {}

    @property
    def book(self):
        if self._book is None:
            self._book = pdfsave.Book(pc.open_reader(self.data, self.password))
        return self._book

    @property
    def reader(self):
        return self.book.r

    def fields(self, idx):
        if self._fields is None:
            self._fields = {}
        if idx not in self._fields:
            self._fields[idx] = pc.form_fields(self.book.pages[idx])
        return self._fields[idx]

    def annot_rects(self, idx):
        if idx not in self._annots:
            self._annots[idx] = annot_boxes(self.book.pages[idx], idx)[0]
        return self._annots[idx]

    def close(self):
        if self._book is not None:
            drop_reader(self._book.r)
        self._book = self._fields = self.data = self.password = self.live = self.form = None

class Snapshot(list):
    """저장할 쪽들의 사본 (누른 순간의 모습). 넣은 것(dict)은 고치지 않고 바꿔 끼우는 방식이라 목록만 베끼면 됨"""

    def __init__(self, items=()):
        super().__init__()
        srcs = {}
        for it in items:
            s = copy.copy(it)
            s.__dict__.pop("_thumb", None), s.__dict__.pop("_top", None)
            s.annots = list(it.annots)
            s.src = srcs.setdefault(id(it.src), None) or SnapSrc(it.src)
            srcs[id(it.src)] = s.src
            s.origin = it
            self.append(s)

    def part(self, idx):
        new = Snapshot()
        new.extend(self[i] for i in idx)
        return new

    def close(self):
        for s in {id(it.src): it.src for it in self}.values():
            s.close()
        self.clear()

def split_items(items, path, mode, arg=None, password=None, step=None, report=None, lock=None):
    """편집한 쪽 목록 나누기. mode='each' | 'range'(arg='1-3,5') | 'every'(arg=N). 돌려줌: 만든 파일 목록 (pdftools.split 과 같은 이름 규칙)"""
    n = len(items)
    stem = os.path.splitext(os.path.basename(path))[0]
    folder = os.path.dirname(path)
    log.info("나누기 %s (%d쪽) mode=%s arg=%r", path, n, mode, arg)
    if mode == "range":
        idx = pdftools.parse_ranges(str(arg), n)
        jobs = [(idx, pdftools.unique_path(os.path.join(folder, f"{stem}_{T('쪽')}{pdftools._range_label(idx)}.pdf")))]
    else:
        k = 1 if mode == "each" else max(1, int(arg or 1))
        out_dir = pdftools.unique_path(os.path.join(folder, f"{stem}_{T('나눔')}"), is_dir=True)
        try:
            os.makedirs(out_dir)
        except PermissionError as ex:
            ex.folder = True
            raise
        wd = len(str(n))
        jobs = []
        for a in range(0, n, k):
            b = min(n, a + k)
            lab = str(a + 1).zfill(wd) if b - a == 1 else f"{str(a + 1).zfill(wd)}-{str(b).zfill(wd)}"
            jobs.append((list(range(a, b)), os.path.join(out_dir, f"{stem}_{T('쪽')}{lab}.pdf")))
    made, snap = [], Snapshot(items)
    for j, (idx, out) in enumerate(jobs):
        build_pdf(snap.part(idx), out, password=password, report=report, lock=lock)
        made.append(out)
        if step:
            step(j + 1, len(jobs))
    log.info("나누기 끝 %d개 (첫 %s)", len(made), made[:1])
    return made


def build_pdf(items, out_path, password=None, step=None, report=None, lock=None):
    """쪽 목록 → 새 PDF 파일 (임시에 쓴 뒤 바꿔치기). 돌려줌: 쪽 수.
    password = 여는 암호(AES-256). lock = 원본(Src): 거기 걸린 암호·제한 그대로. step(끝난 쪽, 전체).
    report(list) = 알릴 것 [(쪽 항목, pc.Left)] — 파일에 남은 글자 수와 이유, 지운 양식 칸"""
    t0 = time.time()
    if not isinstance(items, Snapshot):
        items = Snapshot(items)
        try:
            return build_pdf(items, out_path, password, step, report, lock)
        finally:
            items.close()
    n = len(items)
    for it in items:   # 지울 수 있는지 먼저 확인 → 안 되는 줄은 덮어쓰기로 (화면도 같은 판정을 씀)
        if pc.has_removal(it):
            it.src.live.check_strip(it.idx, pc.removal(it)[0])
    jobs, plan = [], []
    for it in items:
        eff = [a for a in pc.effective(it) if a["kind"] != "edit" or a["text"] or a["cover"]]
        mine = []
        for over, objs in ((False, [a for a in eff if a["kind"] == "wmark" and a["back"]]), (True, [a for a in eff if not (a["kind"] == "wmark" and a["back"])])):
            if objs:
                def fn(p, it=it, objs=objs):
                    p.translate(-it.x0, -it.y0)
                    for a in objs:
                        pc.paint_obj(p, a)
                mine.append((over, len(jobs)))
                jobs.append((it.w, it.h, fn))
        plan.append(mine)
    ov = pypdf.PdfReader(io.BytesIO(pc.overlay_pdf(jobs))) if jobs else None
    main = next((it.src for it in items if it.src.main), items[0].src)
    books = {id(main): main.book}
    for it in items:
        books.setdefault(id(it.src), it.src.book)
    where = [(id(it.src), it.idx) for it in items]
    w, pages = pdfsave.new_doc(books, where)
    n_ann = n_cut = 0
    swapped = {}               # 글자를 뺀 묶음: 옛 번호 → 새 사본
    changed, notes = set(), [pc.Left() for _ in items]
    blank = {}                 # 원본 → {가려서 겉모양을 새로 만들 칸: 값 (None = 지움)}
    try:
        for i, (it, pg, mine) in enumerate(zip(items, pages, plan)):
            if it.rot:
                pg.rotate(it.rot)
            cut = pc.killed(it)
            if cut:
                marks, mv = pc.strip_page(w, pg, cut, it.src.live._scan(it.idx)[1], it.src.live.cuts(it.idx, cut))
                pdfsave.forget_tags(w, marks)
                swapped.update(mv)
                n_cut += len(cut)
                changed.add(i)
            if pc.has_removal(it):
                notes[i] = pc.removal(it)[1]
                vals, clear, rest = pc.cover_annots(w, pg, it)
                notes[i].add("part", rest)
                notes[i].fields += len(clear)
                old = blank.setdefault(id(it.src), {})
                old.update({k: v for k, v in vals.items() if v is None or k not in old})
            if mine:
                pc.own_resources(pg)
                for over, j in mine:
                    pg.merge_transformed_page(ov.pages[j], Transformation().translate(it.x0, it.y0), over=over)
                pg.compress_content_streams()
            for a, covers in pc.pens(it):
                w.add_annotation(i, ink_annot(w, a, covers))
            n_ann += len(it.annots)
            if step:
                step(i + 1, n)
        forms = {}
        for it in items:
            forms[id(it.src)] = {**it.src.form, **blank.get(id(it.src), {})}
        n_form = pc.apply_forms(w, [(pg, forms[id(it.src)]) for pg, it in zip(pages, items)])
        pc.prune_fields(w)
        pdfsave.rename_fields(w)
        pdfsave.move_tags(w, swapped)
        if n_form or len(books) > 1 or any(len(set(i for k, i in where if k == key)) < len(b.pages) for key, b in books.items()):
            pdfsave.drop_old_xfa(w)
        if password:
            import pdfcrypt
            w.encrypt(user_password=password, algorithm=pdfcrypt.ALGORITHM)
        elif lock:
            locker = next((it.src.reader for it in items if it.src.main), None) or pc.open_reader(lock.data, lock.password)
            pdfsave.keep_lock(w, locker)
        log.info("안 쓰는 옛 내용 %d개 뺌", pc.drop_unused(w))
        pdfsave.check(w, n, pdfsave.banned(books, where, changed))
        for i, it in enumerate(items):
            if changed and i in changed and pc.still_named(w, it):
                notes[i].add("title", 1)
            if report is not None and (notes[i] or notes[i].fields):
                report.append((it.origin, notes[i]))
                log.info("%d번째 쪽: 가렸지만 파일에 남은 글자 %s, 값을 지운 칸 %d개", i + 1, dict(notes[i].why), notes[i].fields)
        folder = os.path.dirname(out_path) or "."
        try:
            fd, tmp = tempfile.mkstemp(prefix=TMP_HEAD, suffix=".pdf", dir=folder)
        except PermissionError as ex:
            ex.folder = True       # 폴더에 쓸 수 없음 (파일이 쓰이는 중인 것과 다름)
            raise
        os.close(fd)
        try:
            with open(tmp, "wb") as f:
                w.write(f)
            os.replace(tmp, out_path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    finally:
        w.close()
        w._objects.clear()     # 서로 물린 참조 끊기 (큰 문서 메모리가 바로 돌아오게)
        w.flattened_pages = []
    log.info("저장 %d쪽 넣은 것 %d개, 지운 글자 %d조각, 양식 %d칸, 암호 %s %.2f초 → %s", n, n_ann, n_cut, n_form,
             "있음" if password else "원래대로" if lock else "없음", time.time() - t0, out_path)
    return n


# ================================================================ 넣은 것 그리기 (화면)
def _box_path(item, k, rects, pad=0.0):
    """PDF 좌표 상자들 → 화면 자리"""
    out = QtGui.QPainterPath()
    out.setFillRule(Qt.WindingFill)
    for r in rects:
        x0, y0, x1, y1 = pc.bbox([item.n2d(r[0], r[1]), item.n2d(r[2], r[3])])
        out.addRect(QtCore.QRectF(x0 * k - pad, y0 * k - pad, (x1 - x0) * k + pad * 2, (y1 - y0) * k + pad * 2))
    return out


def paint_annots(p, item, k):
    """펜·형광펜을 화면 그림 위에 (k = px/pt). 나중에 그린 가리기 상자 자리는 안 그림"""
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    for a, covers in pc.pens(item):
        path = QtGui.QPainterPath()
        for i, (x, y) in enumerate(a["pts"]):
            dx, dy = item.n2d(x, y)
            (path.moveTo if i == 0 else path.lineTo)(dx * k, dy * k)
        if len(a["pts"]) == 1:
            path.lineTo(path.currentPosition() + QtCore.QPointF(0.01, 0))
        c = QtGui.QColor(a["color"])
        p.save()
        if covers:
            p.setClipPath(_box_path(item, k, [pc.obj_box(a)], 4).subtracted(_box_path(item, k, covers)))
        if a["kind"] == "hl":
            c.setAlphaF(HL_ALPHA)
            p.setCompositionMode(QtGui.QPainter.CompositionMode_Multiply)
        p.setPen(QtGui.QPen(c, a["width"] * k, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.restore()


obj_box = pc.obj_box


def paint_item(p, item, k):
    """바탕 그림 위에 넣은 것 모두 (저장한 파일에서 보이는 순서: 쪽 내용에 얹은 것 → 원래 주석 → 양식 → 펜. 가리기 상자는 모두를 가림)"""
    v = pc.qtf(pc.view(item, k))
    objs = [a for a in pc.effective(item) if not (a["kind"] == "wmark" and a["back"])]
    for a in objs:
        p.save()
        p.setTransform(v, True)
        pc.paint_obj(p, a)
        p.restore()
    covers = pc.covers_of(item)
    rects = item.src.annot_rects(item.idx) if objs else {}
    if rects:   # 원래 들어 있던 주석은 쪽 내용보다 위에 그려짐 → 얹은 것과 겹친 자리만 다시 위로
        _, hide, states, _ = base_key(item)
        hit = [r for i, r in rects.items() if i not in hide and any(_touch(r, obj_box(a)) for a in objs)]
        if hit:
            R0 = item.disp_size(item.r0)
            key = (hide, states, round(R0[0] * k), item.rot)
            if getattr(item, "_top", (None, None))[0] != key:   # 끄는 동안 매번 다시 그리지 않게
                im = item.src.live.render(item.idx, max(1, round(R0[0] * k)), max(1, round(R0[1] * k)), hide=hide, states=dict(states), only_annots=True)
                item._top = (key, rotated(im, item.rot))
            im = item._top[1]
            reg = _box_path(item, k, hit, 1)
            p.save()
            p.setClipPath(reg.subtracted(_box_path(item, k, covers)) if covers else reg)
            p.drawImage(0, 0, im)
            p.restore()
    for f, val in field_marks(item)[2]:
        if covers and pc.covered(f["rect"], covers) >= pc.ALL:
            continue
        p.save()
        if covers:
            p.setClipPath(_box_path(item, k, [f["rect"]], 1).subtracted(_box_path(item, k, covers)))
        p.setTransform(v, True)
        p.setTransform(pc.qtf(pc.field_frame(f)[0]), True)
        pc.paint_field(p, f, val)
        p.restore()
    paint_annots(p, item, k)


def _touch(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def page_image(item, long_px):
    """지금 편집한 그대로의 쪽 그림 (보이는 방향)"""
    img = rotated(render_base(item, long_px), item.rot)
    if img.isNull() or not (item.annots or item.src.form):
        return img
    img = img.copy()
    p = QtGui.QPainter(img)
    paint_item(p, item, img.width() / item.disp_size()[0])
    p.end()
    return img


def sweep_temp(folder):
    """강제로 꺼져 남은 임시 파일(문서 내용이 들어 있음) 가운데 하루 넘은 것 지우기"""
    n = 0
    for d, pat in ((folder, r"~4dir_[a-z0-9_]{8}\.pdf"), (tempfile.gettempdir(), r"4dir_img_[a-z0-9_]{8}\.pdf")):
        try:
            with os.scandir(d) as it:
                for e in it:
                    if re.fullmatch(pat, e.name) and e.is_file() and time.time() - e.stat().st_mtime > 86400:
                        os.remove(e.path)
                        n += 1
        except OSError as ex:
            log.info("남은 임시 파일 지우기 실패 %s", ex)
    if n:
        log.info("남아 있던 임시 파일 %d개 지움 (%s)", n, folder)
    return n


def _seg_dist(x, y, a, b):
    L2 = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((x - a[0]) * (b[0] - a[0]) + (y - a[1]) * (b[1] - a[1])) / L2))
    return math.hypot(x - a[0] - t * (b[0] - a[0]), y - a[1] - t * (b[1] - a[1]))


def hit_annot(item, x, y, tol, kinds=PICKABLE + PENS):
    """PDF 좌표 (x,y) 에 닿은 마지막 것"""
    for a in reversed(item.annots):
        k = a["kind"]
        if k not in kinds or (k == "edit" and not a["text"] and not a["cover"]):
            continue
        if k in PENS:
            t = max(tol, a["width"] / 2 + 2)
            if any((px - x) ** 2 + (py - y) ** 2 <= t * t for px, py in a["pts"]):
                return a
        elif k in LINES:
            if any(_seg_dist(x, y, *s) <= max(tol, a["width"] / 2 + 1) for s in a["segs"]):
                return a
        else:
            u, v = pc.apply(pc.inverse(a["m"]), x, y)
            if -tol <= u <= a["w"] + tol and -tol <= v <= a["h"] + tol:
                return a
    return None


def _d_fix(p, c):
    """글자 T + 연필"""
    f = QtGui.QFont("Times New Roman")
    f.setPixelSize(15)
    f.setBold(True)
    p.setFont(f)
    p.setPen(c)
    p.drawText(QtCore.QRectF(0, 0, 12, 14), Qt.AlignCenter, "T")
    p.translate(6.5, 6.5)
    p.scale(0.68, 0.68)
    imgedit._d_pen(p, c)


def _d_image(p, c):
    p.setPen(imgedit._pn(c, 1.6))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QtCore.QRectF(2, 3.5, 16, 13), 1.5, 1.5)
    p.drawPolyline([QtCore.QPointF(*q) for q in ((2.5, 14.5), (7, 9.5), (10.5, 13), (13, 10.8), (17.5, 14.8))])
    p.setBrush(c)
    p.drawEllipse(QtCore.QRectF(12.2, 6, 2.4, 2.4))


def _d_cover(p, c):
    """글줄 + 가운데를 덮은 검은 막대"""
    p.setPen(imgedit._pn(c, 1.5))
    p.drawLine(QtCore.QPointF(3, 4), QtCore.QPointF(17, 4))
    p.drawLine(QtCore.QPointF(3, 16), QtCore.QPointF(12, 16))
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    p.drawRect(QtCore.QRectF(2, 7, 16, 6))


def _d_shape(p, c):
    """네모와 동그라미"""
    p.setPen(imgedit._pn(c, 1.7))
    p.setBrush(Qt.NoBrush)
    p.drawRect(QtCore.QRectF(2, 2.5, 10, 9))
    p.drawEllipse(QtCore.QRectF(8, 8, 10, 10))


def _d_erase(p, c):
    """비스듬한 지우개 + 바닥 선"""
    p.setPen(imgedit._pn(c, 1.4))
    p.drawLine(QtCore.QPointF(7, 17.5), QtCore.QPointF(18, 17.5))
    p.translate(9.5, 9.2)
    p.rotate(-45)
    p.drawRoundedRect(QtCore.QRectF(-7.5, -4, 15, 8), 1.3, 1.3)
    p.setBrush(c)
    p.drawRoundedRect(QtCore.QRectF(-7.5, -4, 6, 8), 1.3, 1.3)


def _d_form(p, c):
    """체크한 칸과 글 칸"""
    p.setPen(imgedit._pn(c, 1.5))
    p.setBrush(Qt.NoBrush)
    p.drawRect(QtCore.QRectF(2, 3, 5.5, 5.5))
    p.drawRect(QtCore.QRectF(2, 12, 5.5, 5.5))
    p.drawPolyline([QtCore.QPointF(*q) for q in ((3.2, 5.6), (4.6, 7.2), (8.2, 2))])
    p.drawLine(QtCore.QPointF(10.5, 6.5), QtCore.QPointF(18, 6.5))
    p.drawLine(QtCore.QPointF(10.5, 15.5), QtCore.QPointF(18, 15.5))


def _d_check(p, c):
    """네모 칸에 V"""
    p.setPen(imgedit._pn(c, 1.5))
    p.setBrush(Qt.NoBrush)
    p.drawPolyline([QtCore.QPointF(*q) for q in ((13, 4), (3, 4), (3, 17), (16, 17), (16, 11))])
    p.setPen(imgedit._pn(c, 2.2))
    p.drawPolyline([QtCore.QPointF(*q) for q in ((6.2, 9.5), (9.6, 13), (17.5, 3.5))])


def _d_page(p, c):
    p.setPen(imgedit._pn(c, 1.5))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(QtCore.QRectF(3.5, 1.5, 13, 17), 1.3, 1.3)


def _d_pagenum(p, c):
    """쪽 아래의 번호"""
    _d_page(p, c)
    f = QtGui.QFont("Segoe UI")
    f.setPixelSize(9)
    f.setBold(True)
    p.setFont(f)
    p.drawText(QtCore.QRectF(3.5, 8, 13, 10), Qt.AlignCenter, "1")
    p.drawLine(QtCore.QPointF(6.5, 5), QtCore.QPointF(13.5, 5))


def _d_wmark(p, c):
    """쪽에 비스듬히 깐 글자"""
    _d_page(p, c)
    f = QtGui.QFont("Segoe UI")
    f.setPixelSize(9)
    f.setBold(True)
    p.setFont(f)
    p.translate(10, 10)
    p.rotate(-50)
    p.drawText(QtCore.QRectF(-10, -6, 20, 12), Qt.AlignCenter, "ABC")


def _d_under(p, c, mid=False):
    """밑줄·취소선"""
    p.save()
    p.translate(0, 0 if mid else -1.5)
    imgedit._d_text(p, c)
    p.restore()
    p.setPen(imgedit._pn(c, 1.8))
    y = 10.5 if mid else 17.8
    p.drawLine(QtCore.QPointF(2.5, y), QtCore.QPointF(17.5, y))


TOOL_DRAW = {"select": "select", "text": "text", "ink": "pen", "hl": "marker", "rect": "rect", "ellipse": "ellipse", "line": "line", "arrow": "arrow",   # 그림 편집 창과 같은 그림
             "fix": _d_fix, "image": _d_image, "cover": _d_cover, "shape": _d_shape, "erase": _d_erase, "form": _d_form, "pagenum": _d_pagenum, "wmark": _d_wmark,
             "check": _d_check, "underline": _d_under, "strike": lambda p, c: _d_under(p, c, True)}


def tool_icon(key, fg, sz=22):
    """도구 아이콘 (고른 상태 = 파란 바탕 위 흰색)"""
    d = TOOL_DRAW[key]
    fn = imgedit.TOOL_DRAW[d] if isinstance(d, str) else d
    ic = imgedit._ic(fn, fg, sz)
    on = imgedit._ic(fn, "#ffffff", sz).pixmap(sz, sz)
    for m in (QtGui.QIcon.Normal, QtGui.QIcon.Active):
        ic.addPixmap(on, m, QtGui.QIcon.On)
    return ic


class FlowLayout(QtWidgets.QLayout):
    """왼쪽부터 놓고 자리가 모자라면 다음 줄로 (언어마다 글 길이가 달라도 잘리지 않게)"""

    def __init__(self, gap=4):
        super().__init__()
        self._it = []
        self._gap = gap
        self.reserve = []     # 위젯 묶음들: 이 가운데 가장 높은 것만큼 늘 자리를 비워 둠 (고르는 것이 바뀌어도 아래가 안 움직이게)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, it):
        self._it.append(it)

    def first(self, ws):
        """이 위젯들을 이 순서로 맨 앞에"""
        rank = {id(w): i for i, w in enumerate(ws)}
        self._it.sort(key=lambda it: rank.get(id(it.widget()), len(ws)))

    def count(self):
        return len(self._it)

    def itemAt(self, i):
        return self._it[i] if 0 <= i < len(self._it) else None

    def takeAt(self, i):
        return self._it.pop(i) if 0 <= i < len(self._it) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return max([self._do(QtCore.QRect(0, 0, w, 0), False)] + [self._height([x.sizeHint().expandedTo(x.minimumSize()) for x in ws], w) for ws in self.reserve])

    def _height(self, sizes, width):
        """이 크기들을 폭 width 에 놓으면 몇 px 높이인가"""
        x = row = y = 0
        for s in sizes:
            if x and x + s.width() > width:
                y, x, row = y + row + self._gap, 0, 0
            x += s.width() + self._gap
            row = max(row, s.height())
        return y + row

    def setGeometry(self, r):
        super().setGeometry(r)
        self._do(r, True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QtCore.QSize()
        for it in self._it:
            if not it.isEmpty():
                s = s.expandedTo(it.minimumSize())
        return s

    def _do(self, r, place):
        rows, row, x = [], [], 0
        for it in self._it:
            if it.isEmpty():
                continue
            sz = it.sizeHint()
            if row and x + sz.width() > r.width():
                rows.append(row)
                row, x = [], 0
            row.append((it, x, sz))
            x += sz.width() + self._gap
        if row:
            rows.append(row)
        y = r.y()
        for row in rows:
            h = max(sz.height() for _, _, sz in row)
            if place:
                for it, x, sz in row:
                    it.setGeometry(QtWidgets.QStyle.visualRect(self.parentWidget().layoutDirection() if self.parentWidget() else Qt.LeftToRight, r,
                                                               QtCore.QRect(QtCore.QPoint(r.x() + x, y + (h - sz.height()) // 2), sz)))
            y += h + self._gap
        return max(0, y - self._gap - r.y())


class _Done(QtCore.QObject):
    ok = QtCore.Signal()
    step = QtCore.Signal(int, int)
    checked = QtCore.Signal(object, int, bool)


class _Swallow(QtCore.QObject):
    """뒤에서 저장하는 동안 누르기·자판을 막음 (화면 다시 그리기는 그대로 → 멈춰 보이지 않음)"""
    EAT = {QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseButtonDblClick, QtCore.QEvent.KeyPress,
           QtCore.QEvent.KeyRelease, QtCore.QEvent.Shortcut, QtCore.QEvent.ShortcutOverride, QtCore.QEvent.Wheel, QtCore.QEvent.Close,
           QtCore.QEvent.ContextMenu, QtCore.QEvent.DragEnter, QtCore.QEvent.Drop}

    def __init__(self, win):
        super().__init__()
        self.win = win

    def eventFilter(self, obj, ev):
        if ev.type() in self.EAT and isinstance(obj, QtWidgets.QWidget) and obj.window() is self.win:
            ev.ignore()
            return True
        return False


def run_busy(win, text, fn):
    """fn(step) 을 뒤 스레드에서 돌리고 끝날 때까지 기다림. 0.4초 넘으면 진행 막대. 예외는 그대로 올림"""
    box = {}
    sig = _Done()
    loop = QtCore.QEventLoop()
    sig.ok.connect(loop.quit)
    bar = QtWidgets.QProgressDialog(text, "", 0, 0, win)
    bar.setCancelButton(None)
    bar.setWindowTitle(win.windowTitle())
    bar.setAutoClose(False)
    bar.setAutoReset(False)
    bar.setMinimumDuration(10 ** 8)   # 저절로 뜨지 않게 — 아래 타이머로만

    def on_step(a, b):
        bar.setMaximum(max(1, b))
        bar.setValue(a)
    sig.step.connect(on_step)

    def work():
        try:
            box["r"] = fn(lambda a, b: sig.step.emit(a, b))
        except BaseException as ex:
            box["e"] = ex
        finally:
            sig.ok.emit()
    eat = _Swallow(win)
    app = QtWidgets.QApplication.instance()
    app.installEventFilter(eat)
    tm = QtCore.QTimer()
    tm.setSingleShot(True)
    tm.timeout.connect(lambda: bar.show() if win.isVisible() else None)
    tm.start(400)
    th = threading.Thread(target=work, daemon=True, name="pdfedit")
    try:
        th.start()
        loop.exec()
        th.join()
    finally:
        tm.stop()
        app.removeEventFilter(eat)
        bar.close()
        bar.deleteLater()
    if "e" in box:
        raise box["e"]
    return box.get("r")


HANDLES = {"box": ((0, 0), (.5, 0), (1, 0), (1, .5), (1, 1), (.5, 1), (0, 1), (0, .5)), "image": ((0, 0), (1, 0), (1, 1), (0, 1)),
           "text": ((0, 0), (1, 0), (1, .5), (1, 1), (0, 1))}


def handles(a):
    """크기 조절 점: [(이름, PDF 좌표)]"""
    if a["kind"] in ("line", "arrow"):
        return [(0, a["segs"][0][0]), (1, a["segs"][0][1])]
    if a["kind"] in ("underline", "strike"):
        return []
    hs = HANDLES["image" if a["kind"] == "image" else "text" if a["kind"] in pc.TEXTY else "box"]
    return [(h, pc.apply(a["m"], h[0] * a["w"], h[1] * a["h"])) for h in hs]


def moved(a, dx, dy):
    """PDF 좌표로 (dx,dy) 옮긴 사본"""
    if a["kind"] in LINES:
        return dict(a, segs=[((p[0] + dx, p[1] + dy), (q[0] + dx, q[1] + dy)) for p, q in a["segs"]])
    new = {k: a[k][:4] + (a[k][4] + dx, a[k][5] + dy) for k in ("m", "right") if a.get(k)}
    return dict(a, **new)


def resized(a, h, x, y, free=False):
    """조절 점 h 를 PDF 좌표 (x,y) 로 끌었을 때의 사본. 그림은 비율 유지(free=True 면 자유), 글은 모서리 = 글자 크기, 오른쪽 점 = 줄바꿈 폭"""
    if a["kind"] in LINES:
        s = list(a["segs"][0])
        s[h] = (x, y)
        return dict(a, segs=[tuple(s)])
    u, v = pc.apply(pc.inverse(a["m"]), x, y)
    w, t = a["w"], a["h"]
    x0, y0, x1, y1 = 0.0, 0.0, w, t
    if h[0] == 0:
        x0 = min(u, w - 4)
    elif h[0] == 1:
        x1 = max(u, 4)
    if h[1] == 0:
        y0 = min(v, t - 4)
    elif h[1] == 1:
        y1 = max(v, 4)
    if a["kind"] in pc.TEXTY:
        a = dict(a, right=None)
        if h == (1, .5):
            return pc.sized(dict(a, wrap=max(x1, a["size"])))
        r = max((x1 - x0) / w, (y1 - y0) / t) if (x1 - x0) * (y1 - y0) > w * t else min((x1 - x0) / w, (y1 - y0) / t)
        size = round(max(4.0, min(400.0, a["size"] * r)), 1)
        b = pc.sized(dict(a, size=size, wrap=a["wrap"] * size / a["size"] if a.get("wrap") else None))
        x0, y0 = (w - b["w"] if h[0] == 0 else 0), (t - b["h"] if h[1] == 0 else 0)
        return dict(b, m=pc.mul((1, 0, 0, 1, x0, y0), a["m"]))
    if a["kind"] == "image" and not free:
        r = max((x1 - x0) / w, (y1 - y0) / t)
        nw, nh = w * r, t * r
        x0, x1 = (w - nw, w) if h[0] == 0 else (0, nw)
        y0, y1 = (t - nh, t) if h[1] == 0 else (0, nh)
    return dict(a, m=pc.mul((1, 0, 0, 1, x0, y0), a["m"]), w=x1 - x0, h=y1 - y0)


class PageCanvas(QtWidgets.QWidget):
    """편집 탭의 쪽 그림 + 도구 동작"""

    def __init__(self, dlg):
        super().__init__()
        self.setLayoutDirection(Qt.LeftToRight)   # 0.9.162 오른쪽→왼쪽 언어에서도 왼쪽→오른쪽 고정 (코드·숫자·그림 화면)
        self.dlg = dlg
        self.item = None
        self.base = QtGui.QImage()
        self._key = None
        self.k = 1.0
        self.cur = None       # 그리는 중인 것
        self.sel = None       # 고른 것
        self.swap = None      # 끌고 있는 것 (원래, 지금)
        self.drag = None      # 끌기 상태
        self.hover = None     # 마우스 밑의 줄
        self.editor = None    # [입력칸, {"obj", "old"}]
        self.boxes = []       # 양식 입력칸 [(위젯, 칸)]
        self._form_key = None
        self._flushing = False
        self.sizing = None    # Alt+오른쪽 끌기: (누른 x, 그때 굵기)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)

    # ---- 보이기
    def set_item(self, item, width_px):
        self.commit_text()
        if item is not self.item:
            self.sel = self.hover = None
        self.item = item
        self._key = None
        if item is None:
            self.base = QtGui.QImage()
            self.setFixedSize(10, 10)
            self.update()
            return
        dw, dh = item.disp_size()
        self.k = max(0.2, width_px / dw)
        self.setFixedSize(round(dw * self.k), round(dh * self.k))
        self.show_brush()
        self.refresh()

    def refresh(self):
        """지운 글자·뒤 워터마크 등이 바뀌었으면 바탕을 다시 그리고, 넣은 것을 다시 그림"""
        if self.item is None:
            return
        try:
            key = (base_key(self.item), self.item.rot, self.size())
            if key != self._key:
                dw, dh = self.item.disp_size()
                img = render_base(self.item, min(max(dw, dh) * self.k * self.devicePixelRatioF(), 4000))
                self.base = rotated(img, self.item.rot)
                self._key = key
        except Exception:
            log.exception("쪽 그림 다시 그리기 실패")
        if self.sel is not None and not any(a is self.sel for a in self.item.annots):
            self.sel = None
        self._fill_form()
        self.update()

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), Qt.white)
        if not self.base.isNull():
            p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
            p.drawImage(QtCore.QRectF(self.rect()), self.base)
        if self.item is not None:
            keep = self.item.annots
            show = keep
            if self.swap is not None:
                show = [self.swap[1] if a is self.swap[0] else a for a in show]
            if self.editor is not None and self.editor[1]["old"] is not None:
                old = self.editor[1]["old"]
                show = [dict(a, text="") if a is old else a for a in show]
            if self.cur is not None and self.cur["kind"] in PICKABLE + PENS:
                show = show + [self.cur]
            show = show + self.dlg.ghosts(self.item)
            self.item.annots = show
            try:
                paint_item(p, self.item, self.k)
            finally:
                self.item.annots = keep
            self._paint_marks(p)
        p.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 60), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()

    def _px(self, x, y):
        dx, dy = self.item.n2d(x, y)
        return QtCore.QPointF(dx * self.k, dy * self.k)

    def _paint_marks(self, p):
        """고른 표시·마우스 밑 줄·끌어 잡는 자리 (저장되지 않음)"""
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        blue = QtGui.QColor("#1e88e5")
        p.setBrush(Qt.NoBrush)
        if self.hover is not None and self.dlg.tool == "fix" and self.editor is None:
            p.setPen(QtGui.QPen(blue, 1.2))
            p.setBrush(QtGui.QColor(30, 136, 229, 28))
            p.drawPolygon(QtGui.QPolygonF([self._px(*q) for q in self.hover.quad(1.0)]))
            p.setBrush(Qt.NoBrush)
        if self.drag is not None and self.drag["type"] == "area" and self.drag.get("now") is not None:
            p.setPen(QtGui.QPen(blue, 1.2, Qt.DashLine))
            p.drawRect(QtCore.QRectF(self.drag["at"], self.drag["now"]).normalized())
        if self.dlg.tool in ("cover", "select", "erase"):   # 배경 그대로 둔 가리기 상자는 안 보이므로 자리만 점선으로
            for o in self.item.annots + ([self.cur] if self.cur is not None else []):
                if o["kind"] == "cover" and o["color"] == pc.AUTO and not (self.swap is not None and o is self.swap[0]):
                  for pen in (QtGui.QPen(Qt.white, 1), QtGui.QPen(QtGui.QColor("#424242"), 1, Qt.DashLine)):   # 흰 선 위 점선 = 어떤 배경에서도 보임
                    p.setPen(pen)
                    p.drawPolygon(QtGui.QPolygonF([self._px(*q) for q in pc.quad(o)]))
        a = self.swap[1] if self.swap is not None else self.sel
        if a is not None and self.editor is None:
            p.setPen(QtGui.QPen(blue, 1.2, Qt.DashLine))
            if a["kind"] in LINES:
                for s in a["segs"]:
                    p.drawLine(self._px(*s[0]), self._px(*s[1]))
            else:
                p.drawPolygon(QtGui.QPolygonF([self._px(*q) for q in pc.quad(a)]))
            p.setPen(QtGui.QPen(blue, 1.2))
            p.setBrush(Qt.white)
            for _, q in handles(a):
                c = self._px(*q)
                p.drawRect(QtCore.QRectF(c.x() - 4, c.y() - 4, 8, 8))

    # ---- 마우스
    def _n(self, pos):
        return self.item.d2n(pos.x() / self.k, pos.y() / self.k)

    def mousePressEvent(self, ev):
        if self.item is not None and ev.button() == Qt.RightButton and ev.modifiers() & Qt.AltModifier and self.dlg.tool in PENS:   # 포토샵: Alt + 오른쪽 끌기 = 크기
            self.sizing = (ev.position().x(), self.dlg.width_for(self.dlg.tool))
            return
        if self.item is None or ev.button() != Qt.LeftButton:
            return super().mousePressEvent(ev)
        tool, pos = self.dlg.tool, ev.position()
        self.setFocus()
        if self.dlg.picking:
            return self.dlg.picked(self.grab(QtCore.QRect(pos.toPoint(), QtCore.QSize(1, 1))).toImage().pixelColor(0, 0).name())
        if self.editor is not None:
            self.commit_text()
            if tool in ("text", "fix"):   # 다른 곳 누름 = 끝내기만
                return
        n = self._n(pos)
        if tool in PENS:
            self.cur = {"kind": tool, "pts": [n], "color": self.dlg.color_for(tool), "width": self.dlg.width_for(tool), "id": uuid.uuid4().hex[:12]}
        elif tool == "erase":
            self._erase(pos)
        elif tool == "text":
            self.open_editor(pos)
        elif tool == "check":
            self._check_at(pos, n)
        elif tool == "image":
            self.dlg.pick_image(pos.x() / self.k, pos.y() / self.k)
        elif tool == "select":
            self._grab(pos, n)
        elif tool == "fix" or tool == "cover" or tool in SHAPES:
            self.drag = {"type": "area" if tool == "fix" else "make", "at": pos, "now": None}

    def _grab(self, pos, n):
        """고르기: 조절 점 → 크기, 개체 → 옮기기, 빈 곳 → 고르기 풀기"""
        if self.sel is not None:
            for h, q in handles(self.sel):
                c = self._px(*q)
                if abs(c.x() - pos.x()) <= 7 and abs(c.y() - pos.y()) <= 7:
                    self.drag = {"type": "size", "h": h, "at": pos}
                    return
        a = hit_annot(self.item, *n, 4 / self.k, PICKABLE)
        self.select(a)
        if a is not None:
            self.drag = {"type": "move", "at": pos, "n": n}

    def select(self, a):
        self.sel = a
        self.dlg.sync_opts()
        self.update()

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        if self.item is None:
            return
        if self.sizing is not None:
            self.dlg.sp_width.setValue(self.sizing[1] + (pos.x() - self.sizing[0]) / self.k)
            return
        left = ev.buttons() & Qt.LeftButton
        if self.cur is not None and left and self.cur["kind"] in PENS:
            n = self._n(pos)
            last = self.cur["pts"][-1]
            if (n[0] - last[0]) ** 2 + (n[1] - last[1]) ** 2 >= (0.6 / max(self.k, 0.1)) ** 2 * 4:
                self.cur["pts"].append(n)
                self.update()
        elif self.dlg.tool == "erase" and left:
            self._erase(pos)
        elif self.drag is not None and left:
            d = self.drag
            if d["type"] in ("make", "area"):
                if (pos - d["at"]).manhattanLength() >= 5 or d["now"] is not None:
                    d["now"] = pos
                    if d["type"] == "make":
                        self.cur = self._shape(d["at"], pos, bool(ev.modifiers() & Qt.ShiftModifier))
            elif d["type"] == "move":
                if self.swap is not None or (pos - d["at"]).manhattanLength() >= 4:
                    n = self._n(pos)
                    self.swap = (self.sel, moved(self.sel, n[0] - d["n"][0], n[1] - d["n"][1]))
            else:
                self.swap = (self.sel, resized(self.sel, d["h"], *self._n(pos), free=bool(ev.modifiers() & Qt.ShiftModifier)))
            self.update()
        elif self.dlg.tool == "fix" and not left and self.editor is None:
            ln = self.item.src.live.line_at(self.item.idx, *self._n(pos))
            if ln is not self.hover:
                self.hover = ln
                self.setCursor(Qt.IBeamCursor if ln is not None else Qt.CrossCursor)
                self.update()

    def leaveEvent(self, ev):
        if self.hover is not None:
            self.hover = None
            self.update()

    def show_brush(self):
        """펜·형광펜: 크기만 한 동그라미 커서"""
        if self.dlg.tool in PENS:
            self.setCursor(imgedit.brush_cursor(self.dlg.width_for(self.dlg.tool) * self.k, self.devicePixelRatioF()))

    def _check_at(self, pos, n):
        """체크 표시: 누른 자리가 V 의 가운데. 이미 있는 것을 누르면 지움"""
        a = hit_annot(self.item, *n, 0, ("text",))
        if a is not None and a.get("check"):
            return self.dlg.remove_annot(self.item, a)
        o = pc.make_text(self.item, "\u2713", pos.x() / self.k, pos.y() / self.k, self.dlg.sizes["check"], self.dlg.color_for("check"), "Segoe UI Symbol", True)
        o["check"] = True
        x0, y0, x1, y1 = pc.ink_boxes(o)[0]
        self.dlg.add_annot(self.item, moved(o, n[0] - (x0 + x1) / 2, n[1] - (y0 + y1) / 2))

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.RightButton and self.sizing is not None:
            log.info("굵기 %s → %s (Alt+오른쪽 끌기)", self.sizing[1], self.dlg.width_for(self.dlg.tool))
            self.sizing = None
            return
        if ev.button() != Qt.LeftButton:
            return
        d, self.drag = self.drag, None
        if self.cur is not None:
            a, self.cur = self.cur, None
            self.dlg.add_annot(self.item, a)
        elif self.swap is not None:
            old, new = self.swap
            self.swap = None
            self.sel = new
            self.dlg.replace(self.item, old, new, "옮기기" if d and d["type"] == "move" else "크기")
        elif d is not None and d["type"] == "area":
            if d["now"] is not None:
                self._fix_area(d["at"], d["now"])
            else:
                self._fix_at(d["at"])
        elif d is not None and d["type"] == "make" and self.dlg.tool in ("underline", "strike"):   # 누르기만 = 그 줄 전체
            a = self._shape(d["at"], None, False)
            if a is not None:
                self.dlg.add_annot(self.item, a)
        self.update()

    def mouseDoubleClickEvent(self, ev):
        if self.item is not None and self.dlg.tool == "select" and ev.button() == Qt.LeftButton:
            a = hit_annot(self.item, *self._n(ev.position()), 4 / self.k, PICKABLE)
            if a is not None and a["kind"] in pc.TEXTY:
                self.drag = None
                self.edit_obj(a, old=a)
                return
        self.mousePressEvent(ev)

    def _erase(self, pos):
        a = hit_annot(self.item, *self._n(pos), 4 / self.k)
        if a is not None:
            self.dlg.remove_annot(self.item, a)

    # ---- 도형
    def _shape(self, p0, p1, shift):
        """끌어서 만드는 것 (보이는 px 두 점). p1=None 은 누르기만(밑줄·취소선)"""
        tool, dlg, k = self.dlg.tool, self.dlg, self.k
        col = dlg.color_for(tool)
        if tool in ("underline", "strike"):
            segs = self._text_segs(self._n(p0), self._n(p1) if p1 is not None else None, tool)
            if not segs and p1 is not None:
                segs = [(self._n(p0), self._n(QtCore.QPointF(p1.x(), p0.y())))]
            return {"kind": tool, "segs": segs, "color": col, "width": dlg.width_for(tool)} if segs else None
        x0, y0, x1, y1 = p0.x() / k, p0.y() / k, p1.x() / k, p1.y() / k
        if tool in ("line", "arrow"):
            if shift:   # 가로·세로·45도
                ang = round(math.atan2(y1 - y0, x1 - x0) / (math.pi / 4)) * math.pi / 4
                L = math.hypot(x1 - x0, y1 - y0)
                x1, y1 = x0 + L * math.cos(ang), y0 + L * math.sin(ang)
            return {"kind": tool, "segs": [(self.item.d2n(x0, y0), self.item.d2n(x1, y1))], "color": col, "width": dlg.width_for(tool)}
        if tool == "cover":
            return pc.make_box(self.item, "cover", x0, y0, x1, y1, color=col)
        if shift:   # 정사각형·동그란 원
            s = max(abs(x1 - x0), abs(y1 - y0))
            x1, y1 = x0 + math.copysign(s, x1 - x0), y0 + math.copysign(s, y1 - y0)
        return pc.make_box(self.item, tool, x0, y0, x1, y1, color=col, width=dlg.width_for(tool), fill=dlg.fill_for())

    def _text_segs(self, a, b, kind):
        """밑줄·취소선: 끈 자리의 글줄에 맞춘 선들. 글줄이 없으면 빈 목록"""
        live, idx = self.item.src.live, self.item.idx
        la = live.line_at(idx, *a)
        lb = live.line_at(idx, *b) if b is not None else la
        if la is None and lb is None:
            return []
        la, lb = la or lb, lb or la

        def seg(ln, u0, u1):
            v = ln.base + ln.size * (-0.12 if kind == "underline" else 0.3)
            c, s = math.cos(ln.ang), math.sin(ln.ang)
            return ((u0 * c - v * s, u0 * s + v * c), (u1 * c - v * s, u1 * s + v * c))
        if b is None:
            return [seg(la, la.u0, la.u1)]
        c, s = math.cos(la.ang), math.sin(la.ang)
        ua, ub = a[0] * c + a[1] * s, b[0] * c + b[1] * s
        if la is lb:
            u0, u1 = max(la.u0, min(ua, ub)), min(la.u1, max(ua, ub))
            return [seg(la, u0, u1)] if u1 - u0 > 0.5 else []
        if abs(la.ang - lb.ang) > 0.01:
            return []
        if la.base < lb.base:   # 위 줄부터
            la, lb, ua, ub = lb, la, ub, ua
        lo, hi = min(la.u0, lb.u0), max(la.u1, lb.u1)
        mid = [ln for ln in live.lines(idx) if abs(ln.ang - la.ang) < 0.01 and lb.base + 0.5 < ln.base < la.base - 0.5 and ln.u1 > lo and ln.u0 < hi]
        out = [(la, max(la.u0, ua), la.u1)] + [(ln, ln.u0, ln.u1) for ln in mid] + [(lb, lb.u0, min(lb.u1, ub))]
        return [seg(*t) for t in out if t[2] - t[1] > 0.5]

    # ---- 글자 고치기
    def _fix_at(self, pos):
        n = self._n(pos)
        a = hit_annot(self.item, *n, 2 / self.k, pc.TEXTY)
        if a is not None:   # 이번에 넣거나 고친 글이면 그것을 다시
            return self.edit_obj(a, old=a)
        ln = self.item.src.live.line_at(self.item.idx, *n)
        if ln is None:
            if self.item.src.live.vertical_at(self.item.idx, *n):
                self.dlg.tell(T("세로로 쓴 글자는 눌러서 고칠 수 없습니다. 끌어서 덮고 새로 쓰세요."))
            return
        gone = {t[1] if pc.is_part(t) else t for t in pc.killed(self.item)}
        if any(p.path in gone for p in ln.pieces):   # 이미 고치거나 덮은 줄
            return
        self.hover = None
        o = pc.edit_from_line(self.item, ln)
        self.edit_obj(o)
        if o.get("right"):
            self.dlg.tell(T("오른쪽에서 왼쪽으로 쓰는 글자입니다. 새로 쓰세요. 비워 두면 그대로입니다."))

    def _fix_area(self, p0, p1):
        k = self.k
        if abs(p1.x() - p0.x()) < 6 or abs(p1.y() - p0.y()) < 6:
            return
        self.edit_obj(pc.edit_from_area(self.item, p0.x() / k, p0.y() / k, p1.x() / k, p1.y() / k), area=(p0, p1))

    def open_editor(self, pos):
        """글자 넣기: 누른 자리에 빈 입력칸"""
        size = self.dlg.text_size()
        x, y = pos.x() / self.k, pos.y() / self.k
        W = self.item.disp_size()[0]
        o = pc.make_text(self.item, "", x, y, size, self.dlg.color_for("text"), self.dlg.font_name(), self.dlg.bold(), wrap=max(40.0, min(260.0, W - x - 4)))
        self.edit_obj(o)

    def edit_obj(self, o, old=None, area=None):
        """글 개체 o 를 그 자리에서 고치는 입력칸을 엶 (old = 이미 넣은 것을 다시 고칠 때)"""
        self.commit_text()
        self.sel = None
        e = QtWidgets.QPlainTextEdit(self)
        e.setObjectName("pdfTextEditor")
        e.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        e.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        e.setLineWrapMode(QtWidgets.QPlainTextEdit.WidgetWidth if o.get("wrap") else QtWidgets.QPlainTextEdit.NoWrap)
        e.document().setDocumentMargin(1)
        e.setPlainText(o["text"])
        self.editor = [e, {"obj": o, "old": old, "first": dict(o), "area": area}]
        self._dress_editor()
        e.textChanged.connect(self._fit_editor)
        e.installEventFilter(self)
        e.show()
        e.setFocus()
        e.selectAll()
        self.dlg.sync_opts()
        self.update()

    def _dress_editor(self):
        e, st = self.editor
        o = st["obj"]
        e.setFont(pc.qfont(o, px=o["size"] * self.k))
        bg = QtGui.QColor(o["bg"]) if o["kind"] == "edit" else QtGui.QColor(255, 255, 255, 200)
        if abs(bg.lightness() - QtGui.QColor(o["color"]).lightness()) < 40:   # 글자색과 바탕이 비슷하면 안 보임
            bg = QtGui.QColor("#ffffff" if QtGui.QColor(o["color"]).lightness() < 128 else "#424242")
        e.setStyleSheet(f"QPlainTextEdit{{background:rgba({bg.red()},{bg.green()},{bg.blue()},{bg.alpha()}); color:{o['color']};"
                        " border:1px dashed #1e88e5; padding:0px; selection-background-color:#90caf9; selection-color:#000000;}")
        self._fit_editor()

    def _fit_editor(self):
        if self.editor is None:
            return
        e, st = self.editor
        o = st["obj"]
        b = pc.sized(dict(o, text=e.toPlainText() or "가"))
        pts = [self._px(*q) for q in pc.quad(b)] + ([self._px(*q) for q in o["patch"]] if o["kind"] == "edit" else [])
        x0, y0 = min(q.x() for q in pts), min(q.y() for q in pts)
        x1, y1 = max(q.x() for q in pts), max(q.y() for q in pts)
        w = (o["wrap"] * self.k + 8) if o.get("wrap") else x1 - x0 + o["size"] * self.k + 10
        w, h = max(40, min(round(w), self.width())), max(round(o["size"] * self.k * 1.6), round(y1 - y0) + 6)
        if o.get("right"):
            x0 = x1 + 6 - w
        e.setGeometry(max(0, min(round(x0) - 3, self.width() - w)), max(0, min(round(y0) - 3, self.height() - h)), w, min(h, self.height()))

    def restyle(self, **kw):
        """입력 중인 글의 글꼴·크기·색·굵게"""
        st = self.editor[1]
        st["obj"] = dict(st["obj"], **kw)
        self._dress_editor()

    def eventFilter(self, obj, ev):
        if self.editor is not None and obj is self.editor[0] and ev.type() == QtCore.QEvent.KeyPress:
            if ev.key() == Qt.Key_Escape:
                self.commit_text(cancel=True)
                return True
            if ev.key() in (Qt.Key_Return, Qt.Key_Enter) and ev.modifiers() & Qt.ControlModifier:
                self.commit_text()
                return True
        return super().eventFilter(obj, ev)

    def commit_text(self, cancel=False):
        if self.editor is None:
            return
        (e, st), self.editor = self.editor, None
        text = "\n".join(s.rstrip() for s in e.toPlainText().rstrip().split("\n"))
        e.hide()
        e.deleteLater()
        self.dlg.sync_opts()
        self.update()
        o, old, first = st["obj"], st["old"], st["first"]
        same = text == first["text"] and all(o[k] == first[k] for k in ("font", "size", "color", "bold"))
        if cancel or self.item is None or same:
            return
        new = pc.sized(dict(o, text=text if text.strip() else ""))
        if old is not None:
            if new["text"] or old["kind"] == "edit":
                self.dlg.replace(self.item, old, new, "글 다시 고치기")
            else:
                self.dlg.remove_annot(self.item, old)
        elif new["text"] or (o["kind"] == "edit" and st["area"] is None and not o.get("right")):
            self.dlg.add_annot(self.item, new)

    # ---- 양식
    def _fill_form(self):
        """양식 도구일 때 칸 위에 진짜 입력칸을 얹음. 같은 쪽이면 다시 만들지 않고 값만 맞춤(초점이 안 사라지게)"""
        key = (self.item.src, self.item.idx, self.item.R, self.width(), self.height()) if self.dlg.tool == "form" and self.item is not None else None
        if key is not None and key == self._form_key:
            for w, f in self.boxes:
                w.show_value(self._form_value(f))
            return
        self.flush_form()
        for w, _ in self.boxes:
            w.blockSignals(True)
            w.hide()
            w.deleteLater()
        self.boxes = []
        self._form_key = key
        if key is None:
            return
        for f in self.item.src.fields(self.item.idx):
            if f["readonly"]:
                continue
            x0, y0, x1, y1 = f["rect"]
            r = QtCore.QRectF(self._px(x0, y0), self._px(x1, y1)).normalized().toAlignedRect()
            w = self._field_widget(self.item.src, f, r)
            w.setObjectName("pdfField")
            w.setToolTip(f["name"])
            w.setGeometry(r)
            w.show_value(self._form_value(f))
            w.show()
            self.boxes.append((w, f))

    def _form_value(self, f):
        return self.item.src.form.get(f["name"], f["value"])

    def _field_widget(self, src, f, r):
        """칸 종류에 맞는 입력칸. w.show_value(값) = 값 보이기, w.typed() = 지금 적혀 있는 (문서, 칸 이름, 값)"""
        def put(val):
            self.flush_form()   # 다른 칸에 쓰던 글부터 넣음 (값을 맞출 때 지워지지 않게)
            self.dlg.set_field(src, f["name"], val)

        def px(v):
            s = pc.show_value(f, v) if f["kind"] in ("text", "combo") else "가"
            return max(7, round(pc.field_font_size(f, s, *pc.field_frame(f)[1:]) * self.k))

        def css(v):
            return ("background:#eaf3ff; color:#111111; border:1px solid #64a0e0; font-family:'Malgun Gothic'; padding:0px 1px; margin:0px; min-height:0px;"
                    f" font-size:{px(v)}px;")
        kind = f["kind"]
        if kind == "text":
            multi = pc.is_multi(f)
            w = QtWidgets.QPlainTextEdit(self) if multi else QtWidgets.QLineEdit(self)
            get = w.toPlainText if multi else w.text
            put_text = w.setPlainText if multi else w.setText

            def show(v):
                if get() != v:
                    w.blockSignals(True)
                    put_text(v)
                    w.blockSignals(False)
                w.setStyleSheet(type(w).__name__ + "{" + css(v) + "}")
            w.typed = lambda: (src, f["name"], get())
            if multi:
                w.document().setDocumentMargin(1)
                w.installEventFilter(_LeaveSave(w, self.flush_form))
            else:
                if f["max"]:
                    w.setMaxLength(f["max"])
                if f["ff"] & (1 << 13):
                    w.setEchoMode(QtWidgets.QLineEdit.Password)
                w.setAlignment({1: Qt.AlignHCenter, 2: Qt.AlignRight}.get(f["q"], Qt.AlignLeft) | Qt.AlignVCenter)
                w.editingFinished.connect(self.flush_form)
        elif kind in ("check", "radio"):
            w = QtWidgets.QToolButton(self)
            d = min(r.width(), r.height())
            w.setStyleSheet(f"QToolButton{{background:#eaf3ff; color:#111111; border:1px solid #64a0e0; border-radius:{0 if kind == 'check' else d // 2}px;"
                            f" font-size:{max(7, round(d * 0.7))}px; padding:0px; margin:0px;}}")

            def show(v):
                w.setText(("✓" if kind == "check" else "●") if v == f["on"] else "")
            w.clicked.connect(lambda *_: put("/Off" if kind == "check" and w.text() else f["on"]))
        elif kind == "combo":
            w = QtWidgets.QComboBox(self)
            w.addItem("", "")
            for ex, disp in f["opts"]:
                w.addItem(disp, ex)
            w.setEditable(bool(f["ff"] & (1 << 18)))   # 직접 쓸 수 있는 목록

            def show(v):
                w.blockSignals(True)
                i = next((i for i in range(w.count()) if v and v[0] in (w.itemData(i), w.itemText(i))), 0)
                w.setCurrentIndex(i)
                if v and i == 0 and w.isEditable():
                    w.setEditText(v[0])
                w.blockSignals(False)
                w.setStyleSheet("QComboBox{" + css(v) + "}")

            def typed():
                i = w.findText(w.currentText())
                val = w.itemData(i) if i >= 0 else w.currentText()
                return src, f["name"], [val] if val else []
            w.typed = typed
            w.activated.connect(lambda *_: self.flush_form())
            if w.isEditable():
                w.lineEdit().editingFinished.connect(self.flush_form)
        else:
            w = QtWidgets.QListWidget(self)
            if f["ff"] & (1 << 21):
                w.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
            for ex, disp in f["opts"]:
                QtWidgets.QListWidgetItem(disp, w).setData(Qt.UserRole, ex)
            w.setStyleSheet("QListWidget{" + css([]) + "}")

            def show(v):
                w.blockSignals(True)
                for i in range(w.count()):
                    w.item(i).setSelected(w.item(i).data(Qt.UserRole) in v or w.item(i).text() in v)
                w.blockSignals(False)
            w.itemSelectionChanged.connect(lambda: put([i.data(Qt.UserRole) for i in w.selectedItems()]))
        w.show_value = show
        return w

    def flush_form(self):
        """입력하던 칸의 값을 넣음 (저장·도구 바꾸기 직전)"""
        if self._flushing:
            return
        self._flushing = True
        try:
            for src, name, val in [w.typed() for w, _ in self.boxes if hasattr(w, "typed")]:   # 먼저 모두 읽고 나서 넣음
                self.dlg.set_field(src, name, val)
        finally:
            self._flushing = False

    # ---- 자판·끌어 넣기
    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.sel is not None:
            self.dlg.remove_annot(self.item, self.sel)
        elif ev.key() == Qt.Key_Escape and (self.sel is not None or self.dlg.picking):
            self.dlg.stop_pick()
            self.select(None)
        else:
            super().keyPressEvent(ev)

    def dragEnterEvent(self, ev):
        if self.item is not None and self.dlg.images_from(ev.mimeData(), peek=True):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        got = self.dlg.images_from(ev.mimeData())
        if got:
            ev.acceptProposedAction()
            self.dlg.add_images(got, ev.position().x() / self.k, ev.position().y() / self.k)


class _LeaveSave(QtCore.QObject):
    """여러 줄 칸: 다른 곳을 누르면 값을 넣음"""

    def __init__(self, w, fn):
        super().__init__(w)
        self.fn = fn

    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.FocusOut:
            QtCore.QTimer.singleShot(0, self, self.fn)
        return False


# ================================================================ 암호 창
class PasswordDialog(QtWidgets.QDialog):
    """저장할 때 걸 암호. result_keep = 지금 걸린 것 그대로, result_pw: None = 암호 없이, 글 = 그 암호로. 암호는 로그·설정에 남기지 않음"""

    def __init__(self, parent, has, locked=False, keep=False):
        super().__init__(parent)
        self.setWindowTitle(T("PDF 암호") + " — 4Dir")
        self.result_pw = None
        self.result_keep = False
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel(T("암호를 아는 사람만 파일을 열 수 있습니다.\n암호를 잊으면 파일을 열 수 없습니다.\n저장해야 적용됩니다.")))
        self.r_keep = QtWidgets.QRadioButton(T("지금 걸린 암호·제한 그대로"))
        self.r_keep.setVisible(locked)
        self.r_set = QtWidgets.QRadioButton(T("암호 걸기"))
        self.r_none = QtWidgets.QRadioButton(T("암호 없이 저장"))
        g = QtWidgets.QGridLayout()
        self.e1, self.e2 = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        for i, (t, e) in enumerate(((T("암호"), self.e1), (T("암호 다시 입력"), self.e2))):
            e.setEchoMode(QtWidgets.QLineEdit.Password)
            e.textEdited.connect(lambda *_: self.r_set.setChecked(True))
            g.addWidget(QtWidgets.QLabel(t), i, 0)
            g.addWidget(e, i, 1)
        lay.addWidget(self.r_keep)
        lay.addWidget(self.r_set)
        lay.addLayout(g)
        lay.addWidget(self.r_none)
        self.msg = QtWidgets.QLabel()
        self.msg.setStyleSheet("color:#e53935;")
        lay.addWidget(self.msg)
        bb = QtWidgets.QDialogButtonBox()
        ok = bb.addButton(T("확인"), QtWidgets.QDialogButtonBox.AcceptRole)
        bb.addButton(T("취소"), QtWidgets.QDialogButtonBox.RejectRole)
        ok.clicked.connect(self.done_ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        (self.r_keep if keep else self.r_none if has else self.r_set).setChecked(True)
        self.e1.setFocus()

    def done_ok(self):
        if self.r_set.isChecked():
            if not self.e1.text():
                return self.msg.setText(T("암호를 적어 주세요"))
            if self.e1.text() != self.e2.text():
                return self.msg.setText(T("두 암호가 다릅니다"))
            if len(self.e1.text().encode("utf-8")) > 127:   # PDF 규격: 127바이트까지만 씀
                return self.msg.setText(T("암호가 너무 깁니다"))
            self.result_pw = self.e1.text()
        self.result_keep = self.r_keep.isChecked()
        self.accept()


# ================================================================ 쪽 목록
class PageList(QtWidgets.QListWidget):
    dropped = QtCore.Signal(list, int)   # (바깥 파일들, 넣을 자리)
    reordered = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setViewMode(QtWidgets.QListView.IconMode)
        self.setIconSize(QtCore.QSize(THUMB, THUMB))
        self.setGridSize(QtCore.QSize(THUMB + 24, THUMB + 34))
        self.setResizeMode(QtWidgets.QListView.Adjust)
        self.setMovement(QtWidgets.QListView.Snap)
        self.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.setAcceptDrops(True)
        self.setWordWrap(True)
        self.setSpacing(4)

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls() and ev.source() is not self:
            ev.acceptProposedAction()
        else:
            super().dragEnterEvent(ev)

    def dragMoveEvent(self, ev):
        if ev.mimeData().hasUrls() and ev.source() is not self:
            ev.acceptProposedAction()
        else:
            super().dragMoveEvent(ev)

    def dropEvent(self, ev):
        if ev.mimeData().hasUrls() and ev.source() is not self:
            it = self.itemAt(ev.position().toPoint())
            row = self.row(it) + 1 if it is not None else self.count()
            self.dropped.emit([u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()], row)
            ev.acceptProposedAction()
            return
        super().dropEvent(ev)
        self.reordered.emit()


# ================================================================ 창
class PdfEditDialog(QtWidgets.QDialog):
    def __init__(self, parent, path, open_loc=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.path = os.path.normpath(path)
        self.open_loc = open_loc
        self.setWindowTitle(T("PDF 편집") + " — " + os.path.basename(self.path) + " — 4Dir")
        self.setWindowIcon(pdftools.tool_icon(20))
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)   # 최대화 단추 (사용자 12/16)
        self.resize(1000, 760)
        self.srcs = []
        self.items = []
        self.dirty = False
        self.busy = False
        self.password = None  # 저장할 때 걸 암호 (메모리에만)
        self.lock = False     # 원래 걸린 암호·제한을 그대로 두고 저장
        self._ver = 0         # 편집할 때마다 +1 (저장하는 동안 바뀌었는지 봄)
        self._agreed = set()  # 이미 확인받은 것
        self.left_text = ""
        self.pn_how = None       # 넣어 둔 쪽 번호의 모양 (되돌리기에 같이 들어감). None = 안 넣음
        self._undo, self._redo = [], []   # [{"parts": [(대상, 이름, 전, 후)], "label", "tag"}]
        self.tool = "ink"
        self.picking = False
        self.colors = {"ink": COLORS[0], "hl": COLORS[4], "text": COLORS[2], "cover": pc.AUTO, "check": COLORS[2], "pagenum": COLORS[2], "wmark": COLORS[0],
                       "shape": COLORS[0]}   # 도형끼리는 색·굵기를 같이 씀
        self.widths = {"ink": 2.0, "hl": 12.0, "shape": 2.0, "mark": 1.0}
        self.sizes = {"text": 12.0, "check": 18.0, "pagenum": 10.0, "wmark": 60.0}
        self.fill, self.fill_color = False, "#fff59d"
        self.text_font, self.text_bold = None, False
        self.shape = "rect"
        self.wm_img = None    # 워터마크 그림 (원래, 흐리게 한 것, 그때 진하기)
        self.cur = 0
        self._thumb_q = []
        self._want = None     # 암호를 푼 뒤 열 (탭, 쪽)
        self._sig = _Done()
        self._sig.checked.connect(self._on_checked)
        self._pool = QtCore.QThreadPool()
        self._pool.setMaxThreadCount(1)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self._build_lock())
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_pages(), T("쪽 (Pages)"))
        self.tabs.addTab(self._build_annot(), T("편집 (Edit)"))
        self.tabs.addTab(self._build_split(), T("나누기 (Split)"))
        self.tabs.tabBar().setFocusPolicy(Qt.NoFocus)   # ← → 로 탭이 넘어가지 않게 (사용자 12/17)
        self.tabs.currentChanged.connect(self._on_tab)
        self.info = QtWidgets.QLabel()
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.info.setWordWrap(True)
        bot = QtWidgets.QHBoxLayout()
        bot.addWidget(self.info, 1)
        self.btn_pw = QtWidgets.QPushButton(T("암호…"))
        self.btn_pw.setToolTip(T("파일을 열 때 묻는 암호를 걸거나 없앱니다"))
        self.btn_pw.clicked.connect(self.ask_password)
        self.btn_saveas = QtWidgets.QPushButton(T("다른 이름으로 저장…"))
        self.btn_saveas.setToolTip(T("원본은 그대로 두고 새 파일로 저장합니다."))
        self.btn_saveas.setStyleSheet("font-weight:bold;")
        self.btn_saveas.clicked.connect(self.save_as)
        self.btn_save = QtWidgets.QPushButton(T("원본에 저장"))
        self.btn_save.setToolTip(T("지금 열려 있는 파일에 덮어씁니다."))
        self.btn_save.clicked.connect(self.save_over)
        close = QtWidgets.QPushButton(T("닫기"))
        close.clicked.connect(self.close)
        for b in (self.btn_pw, self.btn_saveas, self.btn_save, close):
            b.setAutoDefault(False)
            bot.addWidget(b)
        lay.addLayout(bot)
        self._thumb_timer = QtCore.QTimer(self)
        self._thumb_timer.setInterval(0)
        self._thumb_timer.timeout.connect(self._thumb_step)
        QtGui.QShortcut(QtGui.QKeySequence.Undo, self, self.undo_last)
        for s in ("Ctrl+Y", "Ctrl+Shift+Z"):
            QtGui.QShortcut(QtGui.QKeySequence(s), self, self.redo_last)
        for k, up in (("[", False), ("]", True)):   # 포토샵처럼
            QtGui.QShortcut(QtGui.QKeySequence(k), self.tabs.widget(1), lambda up=up: self._key_size(up), context=Qt.WidgetWithChildrenShortcut)
        self._page_sc = []   # ← → = 쪽 넘기기: 편집 탭일 때만 (글 쓰는 칸·숫자 칸에서는 그 칸이 씀)
        for k, b in ((Qt.Key_Left, self.b_prev), (Qt.Key_Right, self.b_next)):
            sc = QtGui.QShortcut(QtGui.QKeySequence(k), self)
            sc.activated.connect(lambda b=b: self.canvas.cur is None and self.canvas.drag is None and b.click())   # 그리거나 끄는 중엔 안 넘김
            sc.setEnabled(False)
            self._page_sc.append(sc)
        QtGui.QShortcut(QtGui.QKeySequence.Paste, self.tabs.widget(1), self.paste_image, context=Qt.WidgetWithChildrenShortcut)
        self.ok = self._load()
        log.info("PDF 편집 창 열기 %s (%d쪽) PDFEDIT_VER %s", self.path, len(self.items), PDFEDIT_VER)

    # ---------------------------------------------------- 만들기
    def _build_lock(self):
        """암호 걸린 PDF: 암호를 넣는 줄 (평소엔 숨김)"""
        self.lock_box = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(self.lock_box)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(QtWidgets.QLabel(T("암호가 걸린 PDF 입니다.\n암호를 넣으면 열 수 있습니다.")))
        self.e_pw = QtWidgets.QLineEdit()
        self.e_pw.setEchoMode(QtWidgets.QLineEdit.Password)
        self.e_pw.returnPressed.connect(self.unlock)
        self.b_unlock = QtWidgets.QPushButton(T("열기"))
        self.b_unlock.setAutoDefault(False)
        self.b_unlock.clicked.connect(self.unlock)
        h.addWidget(self.e_pw, 1)
        h.addWidget(self.b_unlock)
        self.lock_box.setVisible(False)
        return self.lock_box

    def _build_pages(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        left = QtWidgets.QVBoxLayout()
        left.addWidget(QtWidgets.QLabel(T("끌어서 순서 바꾸기 · Ctrl/Shift 로 여러 쪽 · 바깥에서 PDF·그림을 끌어 넣으면 그 자리에 끼워 넣기")))
        self.list = PageList()
        self.list.dropped.connect(self.insert_files)
        self.list.reordered.connect(self._sync_order)
        self.list.itemDoubleClicked.connect(lambda it: self.goto(self.list.row(it), annotate=True))
        QtGui.QShortcut(QtGui.QKeySequence.Delete, self.list, self.delete_sel, context=Qt.WidgetShortcut)
        left.addWidget(self.list, 1)
        lay.addLayout(left, 1)
        col = QtWidgets.QVBoxLayout()
        for text, fn in ((T("⟲ 왼쪽으로 돌리기"), lambda: self.rotate_sel(-90)), (T("⟳ 오른쪽으로 돌리기"), lambda: self.rotate_sel(90)),
                         (T("쪽 지우기 (Del)"), self.delete_sel), (T("PDF·그림 끼워 넣기…"), self.insert_dialog),
                         (T("고른 쪽 빼서 새 파일…"), self.extract_sel)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            b.setAutoDefault(False)
            b.setMinimumWidth(b.sizeHint().width() + 8)   # 글자 잘리지 않게
            col.addWidget(b)
        col.addStretch(1)
        lay.addLayout(col)
        return w

    def _build_split(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.split_info = QtWidgets.QLabel()
        self.split_info.setWordWrap(True)
        lay.addWidget(self.split_info)
        box = QtWidgets.QGroupBox(T("어떻게 나눌까요?"))
        g = QtWidgets.QGridLayout(box)
        self.r_each = QtWidgets.QRadioButton(T("쪽마다 한 파일"))
        self.r_range = QtWidgets.QRadioButton(T("원하는 쪽만 빼서 한 파일로"))
        self.r_every = QtWidgets.QRadioButton(T("몇 쪽씩 나누기"))
        self.r_range.setChecked(True)
        self.e_range = QtWidgets.QLineEdit()
        self.e_range.setPlaceholderText(T("예: 1-3,5,8-   (8- 는 8쪽부터 끝까지)"))
        self.e_range.textChanged.connect(lambda *_: self.r_range.setChecked(True))
        self.sp_every = QtWidgets.QSpinBox()
        self.sp_every.setRange(1, 9999)
        self.sp_every.setValue(2)
        self.sp_every.setSuffix(T("쪽씩"))
        self.sp_every.valueChanged.connect(lambda *_: self.r_every.setChecked(True))
        g.addWidget(self.r_each, 0, 0)
        g.addWidget(QtWidgets.QLabel(T("→ '{0}' 폴더에 쪽마다 파일").format(os.path.splitext(os.path.basename(self.path))[0] + "_" + T("나눔"))), 0, 1)
        g.addWidget(self.r_range, 1, 0)
        g.addWidget(self.e_range, 1, 1)
        g.addWidget(self.r_every, 2, 0)
        g.addWidget(self.sp_every, 2, 1)
        lay.addWidget(box)
        lay.addWidget(QtWidgets.QLabel(T("지금 편집한 상태(돌림·순서·주석) 그대로 나눕니다. 원본 파일은 바뀌지 않고, 새 파일은 같은 폴더에 만듭니다.")))
        row = QtWidgets.QHBoxLayout()
        self.btn_split = QtWidgets.QPushButton(T("나누기"))
        self.btn_split.setStyleSheet("font-weight:bold;")
        self.btn_split.clicked.connect(self.do_split)
        self.btn_split_show = QtWidgets.QPushButton(T("만든 파일 위치 열기"))
        self.btn_split_show.setVisible(False)
        self.btn_split_show.clicked.connect(self._show_split)
        row.addWidget(self.btn_split)
        row.addWidget(self.btn_split_show)
        row.addStretch(1)
        lay.addLayout(row)
        self.split_result = QtWidgets.QLabel()
        self.split_result.setWordWrap(True)
        self.split_result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.split_result)
        lay.addStretch(1)
        self._split_out = None
        return w

    def do_split(self):
        self._finish_input()
        if self.r_each.isChecked():
            mode, arg = "each", None
        elif self.r_every.isChecked():
            mode, arg = "every", self.sp_every.value()
        else:
            mode, arg = "range", self.e_range.text()
            try:
                pdftools.parse_ranges(arg, len(self.items))
            except ValueError as ex:
                QtWidgets.QMessageBox.warning(self, self.windowTitle(), str(ex))
                return
        if self.busy or not self._agree():
            return
        left, snap, how = [], Snapshot(self.items), self._how()
        try:
            made = self._run(T("파일을 만드는 중…"), lambda step: split_items(snap, self.path, mode, arg, step=step, report=left, **how))
        except Exception as ex:
            self._fail_save(ex, self.path)
            return
        finally:
            snap.close()
        self._split_out = made[0] if made else None
        where = made[0] if len(made) == 1 else os.path.dirname(made[0])
        self.split_result.setText(T("✔ 파일 {0}개를 만들었습니다:\n{1}").format(len(made), where))
        self.btn_split_show.setVisible(bool(made))
        self.split_made = made
        self._tell_left(left)

    def _show_split(self):
        if not self._split_out:
            return
        if self.open_loc:
            self.open_loc(self._split_out)
        else:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.dirname(self._split_out)))

    # ---- 편집 탭
    def _iconize(self, b, key, text, tip):
        """그림만 있는 단추. 이름은 설명 첫 줄과 읽어 주는 이름에"""
        b.setText(text)
        b.setIcon(tool_icon(key, self.palette().color(QtGui.QPalette.ButtonText).name()))
        b.setIconSize(QtCore.QSize(22, 22))
        b.setToolButtonStyle(Qt.ToolButtonIconOnly)
        b.setToolTip(text + "\n" + tip)
        b.setAccessibleName(text)
        b.setCheckable(True)

    def _tool_btn(self, key, text, tip):
        b = QtWidgets.QToolButton()
        self._iconize(b, key, text, tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(lambda *_: self.set_tool(self.shape if key == "shape" else key))
        self.tool_btns[key] = b
        return b

    def _build_annot(self):
        w = QtWidgets.QWidget()
        # 왼쪽: 도구 (그림 편집 창과 같은 자리·같은 아이콘), 오른쪽: 설명 한 줄 → 옵션 → 쪽
        row = QtWidgets.QHBoxLayout(w)
        tw = QtWidgets.QWidget()
        fl = QtWidgets.QVBoxLayout(tw)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(2)
        tw.setStyleSheet(TOOL_CSS)
        row.addWidget(tw)
        lay = QtWidgets.QVBoxLayout()
        lay.setSpacing(4)
        row.addLayout(lay, 1)
        bar = QtWidgets.QHBoxLayout()
        self.tool_btns = {}
        for key, text, tip in (
                ("select", T("옮기기"), T("이 창에서 넣은 글자·그림·상자를 옮기거나 크기를 바꿉니다.\n문서에 원래 있던 것은 옮길 수 없습니다.")),
                ("fix", T("글자 고치기"), T("문서에 원래 있던 글자를 고치거나 지웁니다.")),
                ("text", T("글자 넣기"), T("원하는 곳을 눌러 새 글자를 씁니다.")),
                ("image", T("그림 넣기"), T("그림 파일이나 복사한 그림을 넣습니다.")),
                ("cover", T("가리기 상자"), T("글자를 숨기고, 저장할 때 파일에서도 지웁니다.\n그림 속 글자는 가려지기만 합니다.")),
                ("shape", T("도형"), T("네모·동그라미·선·화살표·밑줄·취소선을 그립니다.\n밑에 있는 글자는 지워지지 않습니다.")),
                ("ink", T("펜"), T("마우스로 자유롭게 그립니다.") + "\n" + imgedit.size_tip()),
                ("hl", T("형광펜"), T("글자 위에 투명한 색을 칠합니다.") + "\n" + imgedit.size_tip()),
                ("erase", T("지우개"), T("이 창에서 넣은 것을 눌러 지웁니다.\n문서에 원래 있던 것은 지워지지 않습니다.")),
                ("check", T("체크 표시"), T("누른 자리에 V 표시를 넣습니다.")),
                ("form", T("양식 채우기"), T("신청서 같은 문서의 빈칸을 채웁니다.")),   # 채울 칸이 있는 문서에서만 보임
                ("pagenum", T("쪽 번호"), T("쪽마다 번호를 넣습니다.")),
                ("wmark", T("워터마크"), T("쪽마다 흐린 글자나 그림을 넣습니다.\n예: 대외비, 회사 로고"))):
            if key in ("cover", "check"):
                fl.addSpacing(8)
            fl.addWidget(self._tool_btn(key, text, tip))
        fl.addStretch(1)
        self.desc_name = QtWidgets.QLabel()
        self.desc_name.setStyleSheet("font-weight:bold;")
        self.desc = QtWidgets.QLabel()
        self.desc.setWordWrap(True)
        self.desc.setFixedHeight(self.desc.fontMetrics().lineSpacing() * 2 + 2)   # 안내가 길어져도 아래가 안 움직이게
        bar.addWidget(self.desc_name)
        bar.addWidget(self.desc, 1)
        side = QtWidgets.QHBoxLayout()
        side.setSpacing(3)
        self.b_undo, self.b_redo = QtWidgets.QToolButton(), QtWidgets.QToolButton()
        fg = self.palette().color(QtGui.QPalette.ButtonText).name()
        for b, redo, tip, fn in ((self.b_undo, False, T("되돌리기") + " (Ctrl+Z)", self.undo_last), (self.b_redo, True, T("다시 하기") + " (Ctrl+Y)", self.redo_last)):
            b.setIcon(imgedit.undo_icon(fg, redo=redo))
            b.setIconSize(QtCore.QSize(20, 20))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            side.addWidget(b)
        side.addSpacing(8)
        self.b_prev = QtWidgets.QToolButton()
        self.b_prev.setText("◀")
        self.b_prev.setToolTip(T("이전 쪽") + " (←)")
        self.b_prev.clicked.connect(lambda: self.goto(self.cur - 1))
        self.lbl_page = QtWidgets.QLabel()
        self.b_next = QtWidgets.QToolButton()
        self.b_next.setText("▶")
        self.b_next.setToolTip(T("다음 쪽") + " (→)")
        self.b_next.clicked.connect(lambda: self.goto(self.cur + 1))
        for x in (self.b_prev, self.lbl_page, self.b_next):
            side.addWidget(x)
        bar.addLayout(side)
        lay.addLayout(bar)
        # 아랫줄: 고른 도구의 옵션
        self.optw = QtWidgets.QWidget()
        self.optw.setObjectName("pdfOpts")
        of = FlowLayout(5)
        self.optw.setLayout(of)
        self.opts = {}        # 이름 → 위젯

        def add(name, wd):
            self.opts[name] = wd
            of.addWidget(wd)
            return wd

        def group(name, *ws):
            g = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(g)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(3)
            for x in ws:
                h.addWidget(QtWidgets.QLabel(x if x.endswith(":") else x + ":") if isinstance(x, str) else x)
            return add(name, g)

        def button(text, fn, tip=""):
            b = QtWidgets.QPushButton(text)
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda *_: fn())
            if tip:
                b.setToolTip(tip)
            return b
        self.shape_btns = {}
        sb = []
        for key, text in (("rect", T("네모")), ("ellipse", T("동그라미")), ("line", T("선")), ("arrow", T("화살표")), ("underline", T("밑줄")), ("strike", T("취소선"))):
            b = QtWidgets.QToolButton()
            self._iconize(b, key, text, self._desc(key, None))
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda *_, key=key: self.set_tool(key))
            self.shape_btns[key] = b
            sb.append(b)
        group("shapes", *sb).setStyleSheet(TOOL_CSS)
        self.color_btns = []
        cb = []
        for c in COLORS:
            b = QtWidgets.QToolButton()
            b.setCheckable(True)
            b.setFixedSize(22, 22)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(T("색 고르기"))
            b.setStyleSheet(f"QToolButton{{background:{c}; border:1px solid #9e9e9e; border-radius:11px;}}"
                            "QToolButton:checked{border:3px solid #1e88e5;}")
            b.clicked.connect(lambda *_, c=c: self.set_color(c))
            cb.append(b)
            self.color_btns.append((c, b))
        self.b_color = QtWidgets.QToolButton()
        self.b_color.setText(T("다른 색…"))
        self.b_color.setToolTip(T("색 고르기"))
        self.b_color.setFocusPolicy(Qt.NoFocus)
        self.b_color.clicked.connect(self.ask_color)
        self.b_auto = QtWidgets.QToolButton()   # 가리기 상자: 글자만 지우고 배경은 그대로
        self.b_auto.setText(T("배경 그대로"))
        self.b_auto.setToolTip(T("글자만 지우고 배경은 그대로 둡니다.\n그림 속 글자는 주변 색으로 덮습니다."))
        self.b_auto.setCheckable(True)
        self.b_auto.setFocusPolicy(Qt.NoFocus)
        self.b_auto.setStyleSheet(TOOL_CSS.replace("padding:3px 1px; border:1px solid transparent", "padding:3px 6px; border:1px solid palette(mid)"))
        self.b_auto.clicked.connect(lambda: self.set_color(pc.AUTO))
        add("auto", self.b_auto)
        group("color", *cb, self.b_color)
        self.b_pick = QtWidgets.QToolButton()
        self.b_pick.setText(T("문서에서 색 고르기"))
        self.b_pick.setToolTip(T("이 단추를 누른 다음, 문서에서 원하는 색을 누르세요"))
        self.b_pick.setCheckable(True)
        self.b_pick.setFocusPolicy(Qt.NoFocus)
        self.b_pick.clicked.connect(self.start_pick)
        add("pick", self.b_pick)
        self.ck_fill = QtWidgets.QCheckBox(T("안쪽 색 채우기"))
        self.ck_fill.setFocusPolicy(Qt.NoFocus)
        self.ck_fill.toggled.connect(lambda on: self._set_fill(on=on))
        self.b_fill = QtWidgets.QToolButton()
        self.b_fill.setFixedSize(22, 22)
        self.b_fill.setFocusPolicy(Qt.NoFocus)
        self.b_fill.setToolTip(T("안쪽 색"))
        self.b_fill.clicked.connect(self._ask_fill)
        group("fill", self.ck_fill, self.b_fill)
        self.sp_width = QtWidgets.QDoubleSpinBox()
        self.sp_width.setRange(0.5, 40)
        self.sp_width.setSingleStep(0.5)
        self.sp_width.setSuffix(" pt")
        self.sp_width.setToolTip(imgedit.size_tip())
        self.sp_width.valueChanged.connect(lambda v: self._opt("width", float(v)))
        group("width", T("굵기"), self.sp_width)
        self.font_host = QtWidgets.QWidget()
        self.font_host.setMinimumWidth(170)   # 글꼴 목록은 처음 보일 때 만듦 (창이 바로 열리게)
        fh = QtWidgets.QHBoxLayout(self.font_host)
        fh.setContentsMargins(0, 0, 0, 0)
        self.cb_font = None
        add("font", self.font_host)
        self.sp_text = QtWidgets.QDoubleSpinBox()
        self.sp_text.setDecimals(1)
        self.sp_text.setRange(4, 400)
        self.sp_text.setSuffix(" pt")
        self.sp_text.valueChanged.connect(lambda v: self._opt("size", float(v)))
        self.lb_text = QtWidgets.QLabel(T("글자 크기") + ":")
        group("size", self.lb_text, self.sp_text)
        self.ck_bold = QtWidgets.QCheckBox(T("굵게"))
        self.ck_bold.setFocusPolicy(Qt.NoFocus)
        self.ck_bold.toggled.connect(lambda on: self._opt("bold", bool(on)))
        add("bold", self.ck_bold)
        self.b_del = add("del", button(T("지우기 (Del)"), lambda: self.remove_annot(self.canvas.item, self.canvas.sel) if self.canvas.sel is not None else None))
        add("imgfile", button(T("그림 고르기…"), lambda: self.pick_image()))
        add("imgpaste", button(T("붙여넣기 (Ctrl+V)"), lambda: self.paste_image()))
        # 쪽 번호
        self.pn_pos, self.pn_style = QtWidgets.QComboBox(), QtWidgets.QComboBox()
        for key, t in (("tl", T("위 왼쪽")), ("tc", T("위 가운데")), ("tr", T("위 오른쪽")), ("bl", T("아래 왼쪽")), ("bc", T("아래 가운데")), ("br", T("아래 오른쪽"))):
            self.pn_pos.addItem(t, key)
        self.pn_pos.setCurrentIndex(4)
        self.pn_style.addItems(["1", "1/10", "- 1 -"])
        self.pn_start = QtWidgets.QSpinBox()
        self.pn_start.setRange(0, 99999)
        self.pn_start.setValue(1)
        group("pn_pos", T("위치"), self.pn_pos)
        group("pn_style", T("모양"), self.pn_style)
        group("pn_start", T("시작 번호"), self.pn_start)
        for x in (self.pn_pos, self.pn_style):
            x.currentIndexChanged.connect(lambda *_: self._relive("pagenum"))
        self.pn_start.valueChanged.connect(lambda *_: self._relive("pagenum"))
        # 워터마크
        self.wm_kind = QtWidgets.QComboBox()
        self.wm_kind.addItem(T("글자"), "text")
        self.wm_kind.addItem(T("그림"), "image")
        self.wm_text = QtWidgets.QLineEdit(T("대외비"))
        self.wm_text.setFixedWidth(180)
        self.wm_text.setPlaceholderText(T("여기에 글자를 적으세요"))
        self.wm_file = button(T("그림 고르기…"), self._pick_wm_image)
        self.wm_size = QtWidgets.QSpinBox()
        self.wm_size.setRange(5, 200)
        self.wm_size.setValue(50)
        self.wm_size.setSuffix(" %")
        self.wm_alpha = QtWidgets.QSpinBox()
        self.wm_alpha.setRange(3, 100)
        self.wm_alpha.setValue(20)
        self.wm_alpha.setSuffix(" %")
        self.wm_angle = QtWidgets.QSpinBox()
        self.wm_angle.setRange(-90, 90)
        self.wm_angle.setValue(45)
        self.wm_angle.setSuffix(" °")
        self.wm_tile, self.wm_back = QtWidgets.QComboBox(), QtWidgets.QComboBox()
        self.wm_tile.addItems([T("하나만"), T("여러 개")])
        self.wm_back.addItems([T("글자 앞에 겹치기"), T("글자 뒤에 겹치기")])
        self.wm_alpha.setToolTip(T("숫자가 작을수록 흐려집니다."))
        self.wm_tile.setToolTip(T("쪽마다 하나만 넣을지, 여러 개를 깔지 고릅니다."))
        group("wm_kind", T("종류:"), self.wm_kind)
        group("wm_text", T("내용:"), self.wm_text)
        add("wm_file", self.wm_file)
        group("wm_size", T("크기"), self.wm_size)
        group("wm_alpha", T("진하기"), self.wm_alpha)
        group("wm_angle", T("기울기"), self.wm_angle)
        add("wm_tile", self.wm_tile)
        add("wm_back", self.wm_back)
        for x in (self.wm_tile, self.wm_back):
            x.currentIndexChanged.connect(lambda *_: self._relive("wmark"))
        self.wm_kind.currentIndexChanged.connect(lambda *_: (self._show_opts(), self._relive("wmark")))
        for x in (self.wm_size, self.wm_alpha, self.wm_angle):
            x.valueChanged.connect(lambda *_: self._relive("wmark"))
        self.wm_text.textChanged.connect(lambda *_: self._relive("wmark"))
        # 쪽 번호·워터마크 공통: 적용할 쪽 + 넣기·빼기
        self.ranges = {}
        for key in ("pagenum", "wmark"):
            e = QtWidgets.QLineEdit()
            e.setPlaceholderText(T("전체"))
            e.setToolTip(T("비워 두면 모든 쪽에 넣습니다.\n예: 1-3,5,8-\n8- 는 8쪽부터 끝까지입니다."))
            e.setFixedWidth(90)
            e.textChanged.connect(lambda *_, key=key: self._relive(key))
            self.ranges[key] = e
            group("range_" + key, T("넣을 쪽"), e)
        self.b_put = add("put", button(T("넣기"), lambda: self.put_marks(self.tool), T("정한 모양을 문서에 넣습니다.")))
        self.b_put.setStyleSheet("font-weight:bold;")
        self.b_take = add("take", button(T("넣은 것 모두 빼기"), lambda: self.take_marks(self.tool), T("이 창에서 넣은 것만 뺍니다.")))
        of.first([self.opts[n] for n in ("shapes", "wm_kind", "wm_text", "wm_file", "pn_pos", "pn_style", "pn_start", "font", "size", "bold")])   # 무엇을 → 어떻게 순서
        sets = [self._opts_of(t) for t in self.tool_btns if t != "shape"] + [self._opts_of("rect")] + [self._opts_of("select", k) for k in ("text", "cover", "rect")] \
            + [self._opts_of("wmark", img=True)]
        of.reserve = [[it.widget() for it in of._it if any(self.opts[n] is it.widget() for n in ns)] for ns in sets if ns]
        lay.addWidget(self.optw)
        self.sc = QtWidgets.QScrollArea()
        self.sc.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.sc.setBackgroundRole(QtGui.QPalette.Dark)
        self.canvas = PageCanvas(self)
        self.sc.setWidget(self.canvas)
        lay.addWidget(self.sc, 1)
        self.set_tool("ink")
        self._sync_undo()
        return w

    # ---------------------------------------------------- 읽기
    def _load(self, password=None):
        try:
            data = open(self.path, "rb").read()
            s = Src(data, os.path.basename(self.path), password, main=True)
            if not len(s.reader.pages):
                raise ValueError("쪽이 없음")
        except pdftools.Locked:
            self._fail(T("암호가 맞지 않습니다") if password else T("암호가 걸린 PDF 입니다"))
            self.lock_box.setVisible(True)
            self.e_pw.setFocus()
            return False
        except Exception as ex:
            log.info("PDF 편집: 못 읽음 %s %s %s", self.path, type(ex).__name__, ex)
            self._fail(T("PDF 를 읽을 수 없습니다 (파일이 깨졌을 수 있음)") + "\n" + os.path.basename(self.path))
            return False
        if not HAVE_QTPDF:
            self._fail(T("PDF 그림 부품(QtPdf)이 없어 편집할 수 없습니다"))
            return False
        self.srcs.append(s)
        self.items = [PageItem(s, i) for i in range(len(s.reader.pages))]
        self.password, self.lock = password, s.lock   # 잠긴 문서는 원래 암호·제한 그대로 저장이 기본
        sweep_temp(os.path.dirname(self.path))
        self.lock_box.setVisible(False)
        self._enable(True)
        self._fill_list()
        self._update_info()
        return True

    def unlock(self):
        pw = self.e_pw.text()
        if not pw or self.ok:
            return
        self.ok = self._load(pw)
        log.info("암호 넣고 열기: %s", "됨" if self.ok else "안 됨")
        self.e_pw.clear()
        if self.ok and self._want:
            self._open_at(*self._want)

    def _enable(self, on):
        for x in (self.tabs, self.btn_save, self.btn_saveas, self.btn_pw):
            x.setEnabled(on)

    def _fail(self, msg):
        self.info.setText("⚠ " + msg)
        self._enable(False)

    def _run(self, text, fn):
        """저장처럼 오래 걸리는 일 (그동안 창은 살아 있고 누르기·단축키만 막음)"""
        self.busy = True
        keys = [s for s in self.findChildren(QtGui.QShortcut) if s.isEnabled()]
        for s in keys:
            s.setEnabled(False)
        try:
            return run_busy(self, text, fn)
        finally:
            self.busy = False
            for s in keys:
                s.setEnabled(True)
            self.canvas.refresh()

    # ---------------------------------------------------- 쪽 목록
    def _fill_list(self, select=None):
        self.list.clear()
        ph = QtGui.QPixmap(THUMB, THUMB)
        ph.fill(QtGui.QColor("#eeeeee"))
        for i, it in enumerate(self.items):
            li = QtWidgets.QListWidgetItem(QtGui.QIcon(ph), self._label(i, it))
            li.setData(Qt.UserRole, id(it))
            li.setTextAlignment(Qt.AlignHCenter)
            self.list.addItem(li)
        self._thumb_q = list(range(len(self.items)))
        self._thumb_timer.start()
        if select:
            for r in select:
                if 0 <= r < self.list.count():
                    self.list.item(r).setSelected(True)

    def _label(self, i, it):
        extra = []
        if it.src is not self.srcs[0]:
            extra.append("+")
        if it.annots:
            extra.append("✎")
        return f"{i + 1}" + (" " + "".join(extra) if extra else "")

    def _thumb_step(self):
        if not self._thumb_q:
            self._thumb_timer.stop()
            return
        r = self._thumb_q.pop(0)
        if r < self.list.count() and r < len(self.items):
            self._set_thumb(r)

    def _set_thumb(self, r):
        it = self.items[r]
        state = (tuple(id(a) for a in it.annots), it.rot, id(it.src.form), len(it.src.live.bad.get(it.idx, ())))
        if getattr(it, "_thumb", (None, None))[0] != state:
            keep = list(it.annots)   # 같은 id 가 다시 쓰이지 않게 붙잡아 둠
            it._thumb = (state, page_image(it, THUMB * 2), keep, it.src.form)
        pm = QtGui.QPixmap.fromImage(framed(it._thumb[1], THUMB * 2))
        pm.setDevicePixelRatio(2)
        self.list.item(r).setIcon(QtGui.QIcon(pm))
        self.list.item(r).setText(self._label(r, it))

    def _sync_order(self):
        """끌어서 순서 바꾼 뒤 목록 순서를 쪽 목록에 반영"""
        if self.busy:
            return self._fill_list()
        by_id = {id(it): it for it in self.items}
        new = [by_id[self.list.item(r).data(Qt.UserRole)] for r in range(self.list.count())]
        if [id(x) for x in new] != [id(x) for x in self.items]:
            self.items = new
            self._mark()
            log.info("쪽 순서 바꿈")
            for r in range(self.list.count()):
                self.list.item(r).setText(self._label(r, self.items[r]))
            self._pages_changed()

    def _pages_changed(self):
        """쪽이 바뀐 뒤(순서·지우기·끼워 넣기·되돌리기): 넣어 둔 쪽 번호를 지금 순서대로 다시 매김 (번호 넣기를 되돌렸으면 끼운 쪽에 저절로 붙은 것도 뺌)"""
        has = [next((a for a in it.annots if a["kind"] == "pagenum"), None) for it in self.items]
        how = self.pn_how
        idx = [i for i, a in enumerate(has) if how and (how["all"] or a is not None)]
        n = 0
        for i, it in enumerate(self.items):
            old = has[i]
            if i not in idx:
                if old is not None:
                    it.annots = [a for a in it.annots if a is not old]
                    n += 1
                continue
            m = self._number(it, idx.index(i), len(idx), how)
            if old is not None and old["text"] == m["text"]:
                continue
            it.annots = [m if a is old else a for a in it.annots] if old is not None else it.annots + [m]
            n += 1
        if n:
            log.info("쪽 번호 다시 매김 %d쪽", n)
            if self.tabs.currentIndex() == 0:
                self._thumb_q = list(range(self.list.count()))
                self._thumb_timer.start()

    @staticmethod
    def _number(item, k, n, how):
        """n 쪽 가운데 k 번째의 쪽 번호. how = 만들 때 고른 것"""
        return pc.make_pagenum(item, how["start"] + k, how["start"] + n - 1, how["pos"], how["style"], how["size"], how["color"])

    def sel_rows(self):
        return sorted(self.list.row(i) for i in self.list.selectedItems())

    def rotate_sel(self, deg):
        if self.busy:
            return
        rows = self.sel_rows() or ([self.list.currentRow()] if self.list.currentRow() >= 0 else [])
        for r in rows:
            self.items[r].rot = (self.items[r].rot + deg) % 360
            self._set_thumb(r)
        if rows:
            self._mark()
            log.info("쪽 돌리기 %+d° %s", deg, [r + 1 for r in rows])

    def delete_sel(self):
        rows = self.sel_rows()
        if not rows or self.busy:
            return
        if len(rows) >= len(self.items):
            QtWidgets.QMessageBox.information(self, self.windowTitle(), T("쪽을 모두 지울 수는 없습니다"))
            return
        self.items = [it for r, it in enumerate(self.items) if r not in set(rows)]
        log.info("쪽 지우기 %s", [r + 1 for r in rows])
        self._pages_changed()
        self._fill_list(select=[min(rows[0], len(self.items) - 1)])
        self._mark()

    def insert_dialog(self):
        fs, _ = QtWidgets.QFileDialog.getOpenFileNames(self, T("PDF·그림 끼워 넣기"), os.path.dirname(self.path),
                                                       T("PDF·그림") + " (*.pdf *.jpg *.jpeg *.png *.bmp *.webp *.tif *.tiff *.gif)")
        if fs:
            rows = self.sel_rows()
            self.insert_files(fs, rows[-1] + 1 if rows else len(self.items))

    def insert_files(self, paths, at):
        new = []
        for p in paths if not self.busy else ():
            try:
                if pdftools.is_pdf(p):
                    s = Src(open(p, "rb").read(), os.path.basename(p))
                    if s.limited and QtWidgets.QMessageBox.question(
                            self, self.windowTitle(), T("이 문서에는 인쇄·복사 같은 제한이 걸려 있습니다.\n끼워 넣으면 그 제한은 적용되지 않습니다.\n그래도 넣을까요?")
                            + "\n" + os.path.basename(p)) != QtWidgets.QMessageBox.Yes:
                        log.info("끼워 넣기 그만둠(제한 걸린 문서) %s", p)
                        s.close()
                        continue
                elif pdftools.is_image(p):
                    fd, tp = tempfile.mkstemp(prefix="4dir_img_", suffix=".pdf")
                    os.close(fd)
                    try:
                        if pdftools.images_to_pdf([p], tp) <= 0:
                            raise IOError(T("그림을 읽을 수 없습니다: {0}").format(os.path.basename(p)))
                        s = Src(open(tp, "rb").read(), os.path.basename(p))
                    finally:
                        try:
                            os.remove(tp)
                        except OSError:
                            pass
                else:
                    continue
            except pdftools.Locked:
                log.info("끼워 넣기 실패(암호) %s", p)
                QtWidgets.QMessageBox.warning(self, self.windowTitle(), T("암호가 걸린 PDF 는 다룰 수 없습니다:\n{0}").format(os.path.basename(p)))
                continue
            except Exception as ex:
                log.info("끼워 넣기 실패 %s %s", p, ex)
                QtWidgets.QMessageBox.warning(self, self.windowTitle(), pdftools._err_text(ex) + "\n" + os.path.basename(p))
                continue
            self.srcs.append(s)
            new += [PageItem(s, i) for i in range(len(s.reader.pages))]
        if not new:
            return
        at = max(0, min(at, len(self.items)))
        self.items[at:at] = new
        self._pages_changed()
        log.info("끼워 넣기 %d쪽 @%d (%s)", len(new), at + 1, [os.path.basename(p) for p in paths])
        self._fill_list(select=list(range(at, at + len(new))))
        self._mark()

    def extract_sel(self):
        self._finish_input()
        rows = self.sel_rows()
        if not rows:
            QtWidgets.QMessageBox.information(self, self.windowTitle(), T("뺄 쪽을 먼저 고르세요"))
            return
        if self.busy or not self._agree():
            return
        stem = os.path.splitext(self.path)[0]
        out = pdftools.unique_path(f"{stem}_{T('쪽')}{pdftools._range_label(rows)}.pdf")
        left, snap, how = [], Snapshot([self.items[r] for r in rows]), self._how()
        try:
            self._run(T("파일을 만드는 중…"), lambda step: build_pdf(snap, out, step=step, report=left, **how))
        except Exception as ex:
            self._fail_save(ex, out)
            return
        finally:
            snap.close()
        self.info.setText(T("✔ {0}쪽을 새 파일로 뺐습니다: {1}").format(len(rows), out))
        self._tell_left(left)

    # ---------------------------------------------------- 도구·옵션
    def set_tool(self, key):
        if hasattr(self, "canvas"):
            self._finish_input()
        self.stop_pick()
        if key in SHAPES:
            self.shape = key
        self.tool = key
        for k, b in self.tool_btns.items():
            b.setChecked(k == key or (k == "shape" and key in SHAPES))
        for k, b in self.shape_btns.items():
            b.setChecked(k == key)
        cv = self.canvas
        cv.sel = cv.hover = None
        cv.setCursor({"text": Qt.IBeamCursor, "erase": Qt.PointingHandCursor, "select": Qt.ArrowCursor, "form": Qt.ArrowCursor, "pagenum": Qt.ArrowCursor,
                      "wmark": Qt.ArrowCursor, "image": Qt.PointingHandCursor}.get(key, Qt.CrossCursor))
        if cv.item is not None and key == "fix":
            try:
                QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
                cv.item.src.live.lines(cv.item.idx)
            except Exception:
                log.exception("글자 찾기 실패")
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
        self.sync_opts()
        cv.show_brush()
        if cv.item is not None:
            cv.refresh()

    def _key_size(self, up):
        """[ ] 키: 펜·형광펜·도형의 굵기, 체크 표시의 크기"""
        sp = self.sp_width if not self.opts["width"].isHidden() else self.sp_text if self.tool == "check" else None
        if sp is not None:
            sp.setValue(imgedit.next_size(sp.value(), up, sp.minimum(), sp.maximum(), 0.5))

    def _target(self):
        """옵션이 가리키는 것: 입력 중인 글 → 고른 것 → (없으면) 도구의 기본값"""
        cv = getattr(self, "canvas", None)
        if cv is None:
            return None
        if cv.editor is not None:
            return cv.editor[1]["obj"]
        return cv.sel if self.tool == "select" else None

    def sync_opts(self):
        """옵션 칸에 지금 대상의 값을 보여 줌"""
        a, t = self._target(), self.tool
        for w, v in ((self.sp_width, a.get("width") if a else self.widths.get(self._wkey(t))), (self.sp_text, a.get("size") if a else self.sizes.get(t))):
            if v is not None:
                w.blockSignals(True)
                w.setValue(v)
                w.blockSignals(False)
        for w, v in ((self.ck_bold, a.get("bold") if a else self.text_bold), (self.ck_fill, bool(a.get("fill")) if a else self.fill)):
            w.blockSignals(True)
            w.setChecked(bool(v))
            w.blockSignals(False)
        self._show_opts()
        if self.cb_font is not None:
            fam = (a.get("font") if a else None) or self.font_name()
            self.cb_font.blockSignals(True)
            self.cb_font.setCurrentFont(QtGui.QFont(QtGui.QFontInfo(QtGui.QFont(fam)).family()))
            self.cb_font.blockSignals(False)
        c = a.get("color") if a else self.colors.get("shape" if t in SHAPES else t)
        for cc, b in self.color_btns:
            b.setChecked(cc == c)
        self.b_auto.setChecked(c == pc.AUTO)
        if c == pc.AUTO:
            self.b_color.setStyleSheet("QToolButton{border:1px solid #9e9e9e; border-radius:3px; padding:2px 6px;}")
        elif c:
            lum = QtGui.qGray(QtGui.QColor(c).rgb())
            self.b_color.setStyleSheet(f"QToolButton{{background:{c}; color:{'#000000' if lum > 150 else '#ffffff'}; border:1px solid #9e9e9e; border-radius:3px; padding:2px 6px;}}")
        self.b_fill.setStyleSheet(f"QToolButton{{background:{(a.get('fill') if a else None) or self.fill_color}; border:1px solid #9e9e9e; border-radius:3px;}}")

    def _show_opts(self):
        """고른 도구에 맞는 옵션만 + 설명 한 줄"""
        a, t = self._target(), self.tool
        k = a["kind"] if a else None
        show = self._opts_of(t, "check" if a and a.get("check") else k, self.wm_kind.currentData() == "image")
        if "font" in show and self.cb_font is None:
            self.cb_font = QtWidgets.QFontComboBox()
            self.cb_font.setFixedWidth(170)
            self.cb_font.setEditable(False)
            self.cb_font.currentFontChanged.connect(lambda f: self._opt("font", f.family()))
            self.font_host.layout().addWidget(self.cb_font)
        for name, w in self.opts.items():
            w.setVisible(name in show)
        self.lb_text.setText((T("크기") if t == "check" or (a and a.get("check")) else T("글자 크기")) + ":")
        self.tool_btns["form"].setVisible(t == "form" or self._has_form())
        self.optw.updateGeometry()
        self.desc.setStyleSheet("")
        self.desc.setText(self._desc(t, k))
        self.desc_name.setText(self.tool_btns["shape" if t in SHAPES else t].text())

    def _has_form(self):
        """채울 칸이 있는 문서인가 (여기서 못 채우는 양식도 안내하려고 포함)"""
        for s in {id(it.src): it.src for it in self.items}.values():
            if not hasattr(s, "has_form"):
                s.has_form = any(pc.form_state(s.reader))
            if s.has_form:
                return True
        return False

    @staticmethod
    def _opts_of(t, k=None, img=False):
        """도구 t (고른 것의 종류 k, 워터마크가 그림인가) 에서 보일 옵션 이름들"""
        show = set()
        if t in SHAPES:
            show |= {"shapes", "color", "width"} | ({"fill"} if t in ("rect", "ellipse") else set())
        elif t in PENS:
            show |= {"color", "width"}
        elif t == "text":
            show |= {"font", "size", "bold", "color"}
        elif t == "check" or (t == "select" and k == "check"):
            show |= {"size", "color"} | ({"del"} if k else set())
        elif t == "fix" and k:
            show |= {"font", "size", "bold", "color"}
        elif t == "cover":
            show |= {"auto", "color", "pick"}
        elif t == "image":
            show |= {"imgfile", "imgpaste"}
        elif t == "select" and k:
            show |= {"del"}
            if k in pc.TEXTY:
                show |= {"font", "size", "bold", "color"}
            elif k != "image":
                show |= {"color"} | ({"width"} if k in SHAPES else {"pick", "auto"}) | ({"fill"} if k in ("rect", "ellipse") else set())
        elif t == "pagenum":
            show |= {"pn_pos", "pn_style", "pn_start", "size", "color", "range_pagenum", "put", "take"}
        elif t == "wmark":
            show |= {"wm_kind", "wm_alpha", "wm_angle", "wm_tile", "wm_back", "range_wmark", "put", "take"}
            show |= {"wm_text", "size", "color"} if not img else {"wm_file", "wm_size"}
        return show

    def tell(self, msg):
        """도구 설명 자리에 잠깐 알림"""
        self.desc.setText(msg)
        self.desc.setStyleSheet("color:#e53935;")

    def _desc(self, t, k):
        """고른 도구에서 할 일 — 한 줄로 (사용자 12/16 '간단 명료하게 한줄로'). 자세한 것은 단추 설명에"""
        it = self.canvas.item if hasattr(self, "canvas") else None
        if t == "select":
            return T("넣은 것을 끌어서 옮기세요. 글자는 두 번 누르면 고칩니다.") if k is None else T("끌면 옮겨지고, 모서리를 끌면 크기가 바뀝니다.")
        if t == "fix":
            ed = self.canvas.editor if it is not None else None
            if ed is not None and ed[1]["old"] is None:
                return T("다 쓰면 다른 곳을 누르세요. 취소는 Esc 입니다.") if ed[1]["area"] is not None else T("다 고치면 다른 곳을 누르세요. 모두 지우면 줄이 없어집니다.")
            if it is not None and ed is None and not it.src.live.lines(it.idx):
                return T("이 쪽의 글자는 그림입니다. 고칠 자리를 끌어서 덮고 새로 쓰세요.")
            return T("고칠 줄을 누르세요. 그림 속 글자는 끌어서 덮고 새로 쓰세요.")
        if t == "form":
            if it is not None:
                has, xfa = pc.form_state(it.src.reader)
                if xfa:
                    return T("이 양식은 여기서 채울 수 없습니다. 어도비 리더(Adobe Reader)로 여세요.")
                if not it.src.fields(it.idx):
                    return T("이 쪽에는 채울 칸이 없습니다.") if has else T("이 문서에는 채울 칸이 없습니다. [글자 넣기]로 쓰세요.")
            return T("파란 칸을 눌러 채우세요.")
        pic = hasattr(self, "wm_kind") and self.wm_kind.currentData() == "image"
        return {"check": T("체크할 곳을 누르세요. 다시 누르면 지워집니다."), "cover": T("숨길 글자를 끌어서 덮으세요. 저장하면 파일에서도 지워집니다."),
                "text": T("글자를 넣을 곳을 누르세요."), "image": T("그림을 넣을 곳을 누르세요. Ctrl+V 로도 넣습니다."),
                "ink": T("누른 채 끌어서 그리세요. [ 와 ] 키로 크기를 바꿉니다."), "hl": T("글자 위를 끌어서 칠하세요. [ 와 ] 키로 크기를 바꿉니다."), "erase": T("이 창에서 넣은 것을 누르면 지워집니다."),
                "underline": T("글자 위를 끌어서 밑줄을 그으세요."), "strike": T("글자 위를 끌어서 취소선을 그으세요."),
                "pagenum": T("모양을 정하고 [넣기]를 누르세요."),
                "wmark": T("그림을 고르고 [넣기]를 누르세요.") if pic else T("내용을 적고 [넣기]를 누르세요.")}.get(t, T("끌어서 그리세요. Shift 를 누르면 반듯해집니다."))

    def _opt(self, key, v):
        """굵기·크기·글꼴·굵게·색이 바뀜 → 입력 중인 글 / 고른 것 / 기본값"""
        a, t = self._target(), self.tool
        if a is not None:
            if key not in a or a[key] == v:
                return
            if self.canvas.editor is not None:
                self.canvas.restyle(**{key: v})
            else:
                b = dict(a, **{key: v})
                if b["kind"] in pc.TEXTY:
                    b = pc.sized(b)
                self.canvas.sel = b
                self.replace(self.canvas.item, a, b, "모양", tag=("opt", key))
            self.sync_opts()
            return
        if key == "width" and self._wkey(t) in self.widths:
            self.widths[self._wkey(t)] = v
        elif key == "size" and t in self.sizes:
            self.sizes[t] = v
        elif key == "color" and (t in self.colors or t in SHAPES):
            self.colors["shape" if t in SHAPES else t] = v
        elif key == "font":
            self.text_font = v
        elif key == "bold":
            self.text_bold = v
        self.sync_opts()
        self.canvas.show_brush()
        self._relive(t)

    def set_color(self, c):
        self._opt("color", c)
        self.sync_opts()

    def ask_color(self):
        a = self._target()
        now = (a or {}).get("color") or self.color_for(self.tool)
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor("#ffffff" if now == pc.AUTO else now), self, T("색 고르기"))
        if c.isValid():
            self.set_color(c.name())

    def _set_fill(self, on=None, color=None):
        a = self._target()
        if color:
            self.fill_color = color
        now = self.fill if a is None else bool(a.get("fill"))
        on = now if on is None else on
        if a is not None and a["kind"] in ("rect", "ellipse"):
            b = dict(a, fill=self.fill_color if on else None)
            self.canvas.sel = b
            self.replace(self.canvas.item, a, b, "속 채우기", tag=("opt", "fill"))
        elif a is None:
            self.fill = on
        self.sync_opts()

    def _ask_fill(self):
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor(self.fill_color), self, T("색 고르기"))
        if c.isValid():
            self._set_fill(on=True, color=c.name())

    def fill_for(self):
        return self.fill_color if self.fill else None

    def start_pick(self):
        self.picking = True
        self.b_pick.setChecked(True)
        self.canvas.setCursor(Qt.CrossCursor)

    def stop_pick(self):
        self.picking = False
        self.b_pick.setChecked(False)

    def picked(self, c):
        self.stop_pick()
        log.info("화면에서 색 찍기 %s", c)
        self.set_color(c)

    def color_for(self, tool):
        return self.colors.get("shape" if tool in SHAPES else tool, COLORS[0])

    @staticmethod
    def _wkey(t):
        return "mark" if t in ("underline", "strike") else "shape" if t in SHAPES else t

    def width_for(self, tool):
        return float(self.widths.get(self._wkey(tool), 2.0))

    def text_size(self):
        return float(self.sizes["text"])

    def font_name(self):
        return self.text_font or pc.DEFAULT_FONT

    def bold(self):
        return self.text_bold

    # ---------------------------------------------------- 바꾸기·되돌리기
    def change(self, parts, label, tag=None):
        """parts = [(대상, 속성 이름, 새 값)]. 되돌릴 수 있게 전 값을 들고 바꿈. tag 가 바로 앞과 같으면 한 번으로 묶음"""
        if self.busy:
            return
        rec = [(o, n, getattr(o, n), v) for o, n, v in parts]
        for o, n, _, v in rec:
            setattr(o, n, v)
        top = self._undo[-1] if self._undo else None
        if tag is not None and top is not None and top["tag"] == tag and [(id(o), n) for o, n, _, _ in top["parts"]] == [(id(o), n) for o, n, _, _ in rec]:
            top["parts"] = [(o, n, old, new) for (o, n, old, _), (_, _, _, new) in zip(top["parts"], rec)]
        else:
            self._undo.append({"parts": rec, "label": label, "tag": tag})
        self._redo.clear()
        self._changed([o for o, *_ in rec])

    def _changed(self, objs):
        self._mark()
        self._sync_undo()
        for o in objs:
            if isinstance(o, PageItem) and pc.has_removal(o):
                self._check_later(o)
        self.canvas.refresh()

    def _sync_undo(self):
        self.b_undo.setEnabled(bool(self._undo))
        self.b_redo.setEnabled(bool(self._redo))

    def _no(self, item):
        return self.items.index(item) + 1 if item in self.items else 0

    def add_annot(self, item, a):
        self.change([(item, "annots", item.annots + [a])], "넣기")
        b = obj_box(a) if a["kind"] not in PENS else (0, 0, 0, 0)
        log.info("넣기 %s %d쪽 (%s)", a["kind"], self._no(item), f"{len(a['pts'])}점" if "pts" in a else
                 f"자리 {b[0]:.0f},{b[1]:.0f} {b[2] - b[0]:.0f}x{b[3] - b[1]:.0f}" + (f" {len(a['text'])}자" if a.get("text") else "")
                 + (f" 옛 글자 {len(a['removes'])}조각{' 덮어쓰기' if a['cover'] else ' 지움'}" if a["kind"] == "edit" else ""))

    def replace(self, item, old, new, label, tag=None):
        if not any(a is old for a in item.annots):
            return
        self.change([(item, "annots", [new if a is old else a for a in item.annots])], label, tag=tag)
        log.info("%s %s %d쪽", label, new["kind"], self._no(item))

    def remove_annot(self, item, a):
        if a is not None and any(x is a for x in item.annots):
            self.change([(item, "annots", [x for x in item.annots if x is not a])], "지우기")
            self.canvas.sel = None
            self.sync_opts()
            log.info("넣은 것 지우기 %s %d쪽", a["kind"], self._no(item))

    def set_field(self, src, name, v):
        """양식 칸 값"""
        if self.busy:
            return
        old = src.form.get(name, next((f["value"] for i in range(len(src.reader.pages)) for f in src.fields(i) if f["name"] == name), None))
        if old == v:
            return
        self.change([(src, "form", {**src.form, name: v})], "양식")
        log.info("양식 칸 채우기 (%d자)", len(v))

    def undo_last(self):
        self._step(self._undo, self._redo, 2, "되돌리기")

    def redo_last(self):
        self._step(self._redo, self._undo, 3, "다시 하기")

    def _step(self, src, dst, which, label):
        if self.busy:
            return
        self.canvas.commit_text(cancel=True)
        self.canvas.flush_form()
        while src:
            c = src.pop()
            parts = [q for q in c["parts"] if not isinstance(q[0], PageItem) or q[0] in self.items]
            if not parts:   # 지운 쪽의 것
                continue
            for q in parts:
                setattr(q[0], q[1], q[which])
            self._pages_changed()
            c["tag"] = None
            dst.append(c)
            log.info("%s %s", label, c["label"])
            pages = [q[0] for q in parts if isinstance(q[0], PageItem)]
            if pages and self.canvas.item not in pages and self.tabs.currentIndex() == 1:
                self.goto(self.items.index(pages[0]))
            self._changed([q[0] for q in parts])
            self.sync_opts()
            return
        self._sync_undo()

    def _check_later(self, item):
        """뒤 스레드에서: 정말 지워지는지 쪽 전체를 비교 → 안 되면 덮어쓰기로 바꿔 다시 그림"""
        live, idx = item.src.live, item.idx
        groups = pc.removal(item)[0]
        if not groups or frozenset().union(*groups) - live.bad.get(idx, set()) in live.good.get(idx, []):
            return

        def work(sig=self._sig):
            if not live.closed and live.check_strip(idx, groups):
                try:
                    sig.checked.emit(live, idx, True)
                except RuntimeError:
                    pass
        self._pool.start(work)

    def _on_checked(self, live, idx, _):
        if self.canvas.item is not None and self.canvas.item.src.live is live and self.canvas.item.idx == idx:
            self.canvas.refresh()

    # ---------------------------------------------------- 그림 넣기
    def images_from(self, md, peek=False):
        """끌어 온 것·복사한 것에서 그림들 [(QImage, jpg 인가)]. peek=True 면 있는지만"""
        files = [u.toLocalFile() for u in md.urls() if u.isLocalFile() and pdftools.is_image(u.toLocalFile())] if md.hasUrls() else []
        if peek:
            return bool(files) or md.hasImage()
        out = []
        for f in files:
            im = pdftools._read_image(f)
            if im.isNull():
                QtWidgets.QMessageBox.warning(self, self.windowTitle(), T("그림을 읽을 수 없습니다: {0}").format(os.path.basename(f)))
            else:
                out.append((im, f.lower().endswith((".jpg", ".jpeg"))))
        if not files and md.hasImage():
            im = QtGui.QImage(md.imageData())
            if not im.isNull():
                out.append((im, False))
        return out

    def add_images(self, imgs, x=None, y=None):
        """쪽에 그림 넣기. (x,y) = 그림 가운데가 올 보이는 자리(pt), 없으면 지금 보이는 곳 가운데"""
        it, cv = self.canvas.item, self.canvas
        if it is None or not imgs:
            return
        self._finish_input()
        W, H = it.disp_size()
        if x is None:
            r = cv.visibleRegion().boundingRect()
            c = r.center() if not r.isEmpty() else cv.rect().center()
            x, y = c.x() / cv.k, c.y() / cv.k
        new = []
        for i, (im, jpg) in enumerate(imgs):
            w, h = im.width() * 0.75, im.height() * 0.75   # 96dpi 기준 크기, 쪽의 절반까지만
            s = min(1.0, W * 0.5 / w, H * 0.5 / h)
            w, h = max(4.0, w * s), max(4.0, h * s)
            cx = max(w / 2, min(W - w / 2, x + i * 14))
            cy = max(h / 2, min(H - h / 2, y + i * 14))
            new.append(pc.make_box(it, "image", cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, img=im, jpg=jpg))
            log.info("그림 넣기 %d쪽 %dx%d", self._no(it), im.width(), im.height())
        self.change([(it, "annots", it.annots + new)], "그림")
        self.set_tool("select")
        cv.select(new[-1])
        cv.setFocus()

    def pick_image(self, x=None, y=None):
        fs, _ = QtWidgets.QFileDialog.getOpenFileNames(self, T("그림 넣기"), os.path.dirname(self.path), T("그림") + " (*.png *.jpg *.jpeg *.webp *.bmp)")
        if fs:
            md = QtCore.QMimeData()
            md.setUrls([QtCore.QUrl.fromLocalFile(f) for f in fs])
            self.add_images(self.images_from(md), x, y)

    def paste_image(self, md=None):
        got = self.images_from(md or QtWidgets.QApplication.clipboard().mimeData())
        if got:
            self.add_images(got)
        elif self.tool == "image":
            self.desc.setText(T("복사해 둔 그림이 없습니다"))

    # ---------------------------------------------------- 쪽 번호·워터마크
    def _range(self, key):
        """적용할 쪽 번호들(0부터). 잘못 적었으면 None + 안내"""
        s = self.ranges[key].text().strip()
        if not s:
            return list(range(len(self.items)))
        try:
            return pdftools.parse_ranges(s, len(self.items))
        except ValueError as ex:
            self.desc.setText("⚠ " + str(ex))
            self.desc.setStyleSheet("color:#e53935;")
            return None

    def _how_number(self):
        """지금 고른 쪽 번호 모양"""
        return dict(start=self.pn_start.value(), pos=self.pn_pos.currentData(), style=self.pn_style.currentIndex(),
                    size=self.sizes["pagenum"], color=self.colors["pagenum"], all=not self.ranges["pagenum"].text().strip())

    def _make_mark(self, key, i, idx):
        it = self.items[i]
        if key == "pagenum":
            return self._number(it, idx.index(i), len(idx), self._how_number())
        al = self.wm_alpha.value() / 100.0
        kw = dict(alpha=al, angle=self.wm_angle.value(), tile=self.wm_tile.currentIndex() == 1, back=self.wm_back.currentIndex() == 1)
        if self.wm_kind.currentData() == "image":
            if self.wm_img is None:
                return None
            if self.wm_img[2] != al:
                self.wm_img = (self.wm_img[0], pc.faded(self.wm_img[0], al), al)
            return pc.make_wmark(it, img=self.wm_img[1], size=self.wm_size.value(), **kw)
        s = self.wm_text.text().strip()
        return pc.make_wmark(it, text=s, size=self.sizes["wmark"], color=self.colors["wmark"], **kw) if s else None

    def has_marks(self, key):
        return any(a["kind"] == key for it in self.items for a in it.annots)

    def put_marks(self, key, tag=None):
        """쪽 번호·워터마크를 적용할 쪽에 넣기 (있던 것은 바꿈)"""
        if key == "wmark" and self.wm_kind.currentData() == "image" and self.wm_img is None:
            self._pick_wm_image()
            if self.wm_img is None:
                return
        self._show_opts()
        idx = self._range(key)
        if idx is None:
            return
        want, parts, n = set(idx), [], 0
        for i, it in enumerate(self.items):
            old = [a for a in it.annots if a["kind"] != key]
            m = self._make_mark(key, i, idx) if i in want else None
            if m is None and len(old) == len(it.annots):
                continue
            n += m is not None
            parts.append((it, "annots", old + ([m] if m is not None else [])))
        if parts:
            if key == "pagenum":
                parts.append((self, "pn_how", self._how_number()))
            self.change(parts, "쪽 번호" if key == "pagenum" else "워터마크", tag=tag)
            log.info("%s 넣기 %d쪽", key, n)

    def take_marks(self, key):
        parts = [(it, "annots", [a for a in it.annots if a["kind"] != key]) for it in self.items if any(a["kind"] == key for a in it.annots)]
        if parts:
            if key == "pagenum":
                parts.append((self, "pn_how", None))
            self.change(parts, "빼기")
            log.info("%s 빼기 %d쪽", key, len(parts))

    def _relive(self, key):
        """옵션이 바뀜 → 이미 넣었으면 바로 바꾸고, 아직이면 미리 보기만"""
        if self.tool != key or key not in ("pagenum", "wmark") or not self.items:
            return
        if self.has_marks(key):
            self.put_marks(key, tag=("marks", key))
        else:
            self._show_opts()
            self._range(key)
            self.canvas.update()

    def ghosts(self, item):
        """아직 넣지 않은 쪽 번호·워터마크의 미리 보기"""
        if self.tool not in ("pagenum", "wmark") or item not in self.items or self.has_marks(self.tool):
            return []
        s = self.ranges[self.tool].text().strip()
        try:
            idx = pdftools.parse_ranges(s, len(self.items)) if s else list(range(len(self.items)))
        except ValueError:
            return []
        i = self.items.index(item)
        m = self._make_mark(self.tool, i, idx) if i in idx else None
        return [dict(m, back=False)] if m is not None and m["kind"] == "wmark" else [m] if m is not None else []

    def _pick_wm_image(self):
        f, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("그림 넣기"), os.path.dirname(self.path), T("그림") + " (*.png *.jpg *.jpeg *.webp *.bmp)")
        if f:
            self.set_wm_image(f)

    def set_wm_image(self, f):
        im = pdftools._read_image(f)
        if im.isNull():
            QtWidgets.QMessageBox.warning(self, self.windowTitle(), T("그림을 읽을 수 없습니다: {0}").format(os.path.basename(f)))
            return
        self.wm_img = (im, None, None)
        self._relive("wmark")

    # ---------------------------------------------------- 쪽 보기
    def _finish_input(self):
        """쓰던 글·칸을 끝냄"""
        self.canvas.commit_text()
        self.canvas.flush_form()

    def goto(self, i, annotate=False):
        if not self.items:
            return
        self.cur = max(0, min(i, len(self.items) - 1))
        if annotate and self.tabs.currentIndex() != 1:
            self.tabs.setCurrentIndex(1)   # → _on_tab 이 보여 줌
            return
        self._show_page()

    def _on_tab(self, i):
        self._finish_input()
        for sc in self._page_sc:
            sc.setEnabled(i == 1)
        (self.list, self.canvas, self.tabs.widget(2))[i].setFocus()
        if i == 2:
            self.split_info.setText(T("모두 {0}쪽").format(len(self.items)) + ("  · " + T("저장 안 한 편집도 반영") if self.dirty else ""))
        if i == 1:
            rows = self.sel_rows()
            if rows and not (0 <= self.cur < len(self.items) and self.cur in rows):
                self.cur = rows[0]
            QtCore.QTimer.singleShot(0, self, self._show_page)
        else:
            self._thumb_q = list(range(self.list.count()))
            self._thumb_timer.start()

    def _show_page(self):
        if not self.items:
            return
        self.cur = max(0, min(self.cur, len(self.items) - 1))
        wpx = max(200, self.sc.viewport().width() - 24)
        it = self.items[self.cur]
        dw, dh = it.disp_size()
        if dh / dw * wpx > self.sc.viewport().height() * 1.6:   # 세로가 아주 길면 높이에 맞춤 쪽으로
            wpx = max(200, min(wpx, (self.sc.viewport().height() - 24) * dw / dh * 1.6))
        self.canvas.set_item(it, wpx)
        self.lbl_page.setText(f" {self.cur + 1} / {len(self.items)} ")
        self.b_prev.setEnabled(self.cur > 0)
        self.b_next.setEnabled(self.cur < len(self.items) - 1)
        self.sync_opts()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.tabs.currentIndex() == 1 and self.items:
            QtCore.QTimer.singleShot(0, self, self._show_page)

    # ---------------------------------------------------- 저장
    def _mark(self):
        self.dirty = True
        self._ver += 1
        self._update_info()

    def _update_info(self):
        n_ann = sum(len(it.annots) for it in self.items) + sum(len(s.form) for s in self.srcs)
        lock = T("암호·제한 그대로 저장") if self.lock else T("저장하면 암호가 걸림") if self.password else ""
        self.info.setText(T("모두 {0}쪽 · 넣거나 고친 것 {1}개").format(len(self.items), n_ann) + ("  · " + lock if lock else "")
                          + ("  · " + T("저장 안 함") if self.dirty else ""))

    def ask_password(self):
        d = PasswordDialog(self, bool(self.password), self.srcs[0].lock, self.lock)
        if d.exec() == QtWidgets.QDialog.Accepted:
            if d.result_keep:
                self.keep_lock()
            else:
                self.set_password(d.result_pw)

    def set_password(self, pw):
        if self.busy:
            return
        if (pw or None) != self.password or self.lock:
            self.password = pw or None
            self.lock = False
            self._mark()
        log.info("저장할 때 암호: %s", "걸기" if self.password else "없음")

    def keep_lock(self):
        """원래 걸려 있던 암호·제한 그대로"""
        if not self.lock:
            self.lock, self.password = True, self.srcs[0].password
            self._mark()
        log.info("저장할 때 암호: 원래대로")

    def _agree(self):
        """저장하면 없어지는 것을 먼저 알리고 확인받기 (한 번 확인하면 이 창에서는 다시 안 물음)"""
        s = self.srcs[0]
        for key, on, text in (("sign", s.signed, T("이 문서에는 전자서명이 있습니다.\n저장하면 서명이 무효가 됩니다.\n그래도 저장할까요?")),
                              ("limit", s.limited and not self.lock, T("이 문서에는 인쇄·복사 같은 제한이 걸려 있습니다.\n이대로 저장하면 제한이 없어집니다.\n그래도 저장할까요?"))):
            if on and key not in self._agreed:
                yes = QtWidgets.QMessageBox.question(self, self.windowTitle(), text) == QtWidgets.QMessageBox.Yes
                log.info("저장 전 확인 %s: %s", key, "예" if yes else "아니요")
                if not yes:
                    return False
                self._agreed.add(key)
        return True

    def _how(self):
        """저장할 때 걸 암호 (build_pdf 에 넘길 것)"""
        return dict(password=None if self.lock else self.password, lock=self.srcs[0] if self.lock else None)

    def save_as(self):
        self._finish_input()
        stem = os.path.splitext(self.path)[0]
        sug = pdftools.unique_path(f"{stem}_{T('편집')}.pdf")
        out, _ = QtWidgets.QFileDialog.getSaveFileName(self, T("다른 이름으로 저장"), sug, "PDF (*.pdf)")
        if out:
            self._save(out)

    def save_over(self):
        self._finish_input()
        if not self._can_write(self.path):
            return
        if QtWidgets.QMessageBox.question(self, self.windowTitle(), T("원본 파일을 바꿉니다. 되돌릴 수 없습니다.\n{0}\n\n저장할까요?").format(self.path)) \
                != QtWidgets.QMessageBox.Yes:
            return
        self._save(self.path)

    def _can_write(self, out):
        if not os.path.exists(out) or os.stat(out).st_mode & stat.S_IWRITE:
            return True
        log.info("저장 못 함(읽기 전용) %s", out)
        QtWidgets.QMessageBox.warning(self, self.windowTitle(), T("읽기 전용 파일이라 바꿀 수 없습니다.\n[다른 이름으로 저장…]을 누르세요.") + "\n" + out)
        return False

    def _save(self, out):
        if self.busy:
            return False
        self._finish_input()
        if not self._can_write(out) or not self._agree():
            return False
        left, snap, ver, how = [], Snapshot(self.items), self._ver, self._how()
        try:
            n = self._run(T("저장하는 중…"), lambda step: build_pdf(snap, out, step=step, report=left, **how))
        except Exception as ex:
            self._fail_save(ex, out)
            return False
        finally:
            snap.close()
        self.dirty = self._ver != ver
        self._update_info()
        self.info.setText(self.info.text() + "  ·  " + T("✔ 저장했습니다: {0}").format(out))
        self.saved = out
        try:   # 미리보기 창이 이 파일을 보고 있으면 새 내용으로
            import pdfprev
            pdfprev.reload(out)
        except Exception:
            log.exception("미리보기 다시 그리기 실패")
        self._tell_left(left)
        return n

    def _fail_save(self, ex, out):
        """저장하지 못한 까닭을 사실대로"""
        if isinstance(ex, PermissionError) and getattr(ex, "folder", False):
            msg = T("이 폴더에는 파일을 저장할 수 없습니다.\n다른 폴더에 저장하세요.") + "\n" + (os.path.dirname(out) or out)
        elif isinstance(ex, PermissionError):
            msg = T("파일을 다른 프로그램이 쓰고 있어 저장하지 못했습니다:\n{0}").format(out)
        elif isinstance(ex, pdfsave.SaveCheckError):
            msg = T("지운 글자가 파일에 남아 있어 저장하지 않았습니다.\n원본 파일은 그대로입니다.")
        else:
            log.error("저장 실패", exc_info=ex)
            return QtWidgets.QMessageBox.warning(self, self.windowTitle(), pdftools._err_text(ex))
        log.info("저장 실패(%s %s) %s", type(ex).__name__, ex, out)
        QtWidgets.QMessageBox.warning(self, self.windowTitle(), msg)

    def _tell_left(self, left):
        """가렸지만 파일에는 남은 글자, 값을 지운 양식 칸이 있으면 꼭 알림"""
        if not left:
            return
        why = {}
        for _, lf in left:
            for k, v in lf.why.items():
                why[k] = why.get(k, 0) + v
        pages = sorted({self._no(it) for it, lf in left if lf})
        rows = []
        if why:
            rows = [T("가린 글자 {0}곳이 파일에 남아 있습니다.\n쪽: {1}").format(sum(why.values()), ", ".join(map(str, pages)))]
            rows += [t for k, t in (("part", T("일부만 덮인 글자는 상자를 넓혀 모두 덮고 다시 저장하세요.")),
                                    ("shape", T("그림이나 도형으로 된 글자는 가려지기만 하고 파일에 남습니다.")),
                                    ("fixed", T("이 문서에는 지울 수 없는 방식으로 적힌 글자가 있습니다.")),
                                    ("title", T("책갈피나 문서 제목에 같은 글자가 있습니다."))) if k in why]
        n = sum(lf.fields for _, lf in left)
        if n:
            rows.append(T("가린 양식 칸 {0}개의 값을 지웠습니다.").format(n))
        self.left_text = "\n".join(rows)
        log.info("남은 글자 알림: %s쪽 %s, 값을 지운 칸 %d개", pages, why, n)
        QtWidgets.QMessageBox.warning(self, self.windowTitle(), self.left_text)

    def closeEvent(self, ev):
        if self.busy:
            ev.ignore()
            return
        self._finish_input()
        if self.dirty:
            r = QtWidgets.QMessageBox.question(self, self.windowTitle(), T("저장하지 않은 편집이 있습니다. 저장하지 않고 닫을까요?"),
                                               QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
            if r != QtWidgets.QMessageBox.Yes:
                ev.ignore()
                return
        self._thumb_timer.stop()
        self.hide()
        self.password = None
        self._pool.clear()
        for s in self.srcs:
            s.live.closed = True
        self._pool.waitForDone(5000)
        cv = self.canvas
        cv.item = cv.sel = cv.hover = cv.swap = cv.cur = cv._key = cv._form_key = None
        cv.base = QtGui.QImage()
        self.list.clear()
        self._undo.clear()
        self._redo.clear()
        for s in self.srcs:
            s.close()
        for it in self.items:   # 그림·원본을 서로 물고 있는 것을 끊음 → 큰 문서도 닫으면 바로 메모리가 돌아옴
            it.__dict__.clear()
        self.srcs, self.items, self.wm_img = [], [], None
        log.info("PDF 편집 창 닫기 %s", self.path)
        super().closeEvent(ev)
        QtCore.QTimer.singleShot(0, gc.collect)

    def _open_at(self, tab, page):
        self.cur = max(0, min(int(page or 0), len(self.items) - 1))
        if 0 <= self.cur < self.list.count():
            self.list.clearSelection()
            self.list.item(self.cur).setSelected(True)
            self.list.setCurrentRow(self.cur)
            self.list.scrollToItem(self.list.item(self.cur))
        self.tabs.setCurrentIndex({"pages": 0, "annot": 1, "split": 2}.get(tab, 0))


def open_editor(parent, path, open_loc=None, tab="pages", page=0):
    """tab = 'pages' | 'annot' | 'split', page = 처음 볼 쪽(0부터) — 미리보기 단추에서 그 탭·그 쪽으로"""
    d = PdfEditDialog(parent, path, open_loc)
    if d.ok and d.items:
        d._open_at(tab, page)
    else:
        d._want = (tab, page)
    d.show()
    log.info("PDF 편집 열기 탭=%s 쪽=%d", tab, (page or 0) + 1)
    return d
