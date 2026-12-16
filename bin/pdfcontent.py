# -*- coding: utf-8 -*-
"""PDF 내용 고치기 엔진 (PDFCONTENT_VER 1.0.1, 0.9.185 — PDF 편집 2.0). 화면(위젯) 없는 함수만.

하는 일
- 찾기·그리기: pypdfium2(PDFium, BSD/Apache). 처음 쓸 때만 불러옴. PDFium 은 한 번에 한 스레드만 → LOCK
- 지우기: pypdf 로 쪽 내용에서 '그 글자 명령만' 뺌 (strip_page)
  ★PDFium 의 FPDFPage_GenerateContent 로 만든 내용은 저장에 쓰지 않음 — 같은 쪽의 로고·낱말 간격이 망가짐(12/16 실측)
  · PDFium 글자 개체 k 번째 = 쪽 내용의 k 번째 '글자 쓰기' 명령. 개수가 다르면 지우지 않고 덮어쓰기로 돌림
  · 묶음(Form XObject) 안 글자는 그 쪽에서 쓰는 것만 사본을 만들어 고침 → 같은 묶음을 쓰는 다른 자리는 그대로
  · 조각의 일부만 덮이면 덮인 글자만 뺌: ("part", 조각 자리, 글자 번호들). 글자를 하나씩 나눌 수 없는 글꼴이면 지우지 않고 알림
  · 지운 쪽을 다시 그려 쪽 전체를 비교(check_strip). 다르면 그 줄은 지우지 않고 덮어쓰기 + 로그
- 얹기: 새 글자·그림·도형·쪽 번호·워터마크는 QPdfWriter 로 같은 크기 쪽을 만들어 pypdf 로 합침 → 검색·복사되는 진짜 글자
- 화면과 저장이 같은 함수(paint_obj)로 그림

좌표
- 넣은 것은 '자기 좌표'(왼쪽 위 0, 아래로 +, 단위 pt) + 자기 좌표 → PDF 좌표 변환 m=(a,b,c,d,e,f) 로 들고 있음 → 쪽을 나중에 돌려도 따라감
- 문서 글 내용은 로그에 남기지 않음(글자 수만)
로그: bin\\log\\4Dir.log [QE.pdfcontent]
"""
import collections
import ctypes
import difflib
import html
import io
import logging
import math
import re
import threading
import time
import unicodedata

import pdftools  # vendor 경로를 잡아 줌
import pypdf
from pypdf.generic import (ArrayObject, ByteStringObject, ContentStream, DecodedStreamObject, DictionaryObject, FloatObject,
                           IndirectObject, NameObject, NumberObject, TextStringObject)
from PySide6 import QtCore, QtGui
from PySide6.QtCore import Qt

PDFCONTENT_VER = "1.0.3"   # 1.0.3: 가리기 상자 배경 그대로(AUTO) / 1.0.2: 시작 위치가 깨지고 다른 PDF 가 첨부된 문서는 안 엶, 쪽지에서 짧은 글 지울 때 다른 숫자 안 건드림 / 1.0.1: 쪽지·문서 정보(XMP)·묶음 꼬리표의 덮은 글, 반투명, 크롬 세로 글, 시작 위치 깨진 문서
log = logging.getLogger("QE.pdfcontent")
LOCK = threading.RLock()     # PDFium 은 스레드 안전이 아님 (화면 ↔ 저장·검사 스레드)
SC = 20                      # 글자를 이 배율로 크게 짜서 줄여 그림 → 화면과 PDF 의 글자 폭이 같음
CHECK_PX = 1200              # 지운 뒤 쪽 전체 비교 그림의 긴 변
DIFF_TH, DIFF_N = 30, 12     # 이만큼 다른 점이 이 개수를 넘으면 '달라짐'
COVER_PART = 0.5             # 글자 하나의 이만큼이 덮이면 지움
TOUCH = 0.01                 # 이보다 많이 덮였는데 안 지운 글자는 알림
ALL = 0.995                  # 이만큼 덮이면 완전히 덮인 것
MAX_DEEP = 28                # 묶음 속의 묶음을 들어가 보는 깊이
DEFAULT_FONT = "Malgun Gothic"
TEXTY = ("text", "edit", "pagenum")
_pf = None


class StripError(Exception):
    """쪽 내용에서 글자만 뺄 수 없음 (개수가 안 맞음 등) → 덮어쓰기"""


def pdfium():
    """pypdfium2 (처음 부를 때만 불러옴 — PDF 편집에서 글자를 고치거나 덮지 않으면 메모리 0)"""
    global _pf
    if _pf is None:
        with LOCK:
            if _pf is None:
                t = time.perf_counter()
                import pypdfium2
                _pf = pypdfium2
                log.info("pypdfium2 불러옴 %s %.0fms", pypdfium2.PYPDFIUM_INFO, (time.perf_counter() - t) * 1000)
    return _pf


# ================================================================ 변환
def mul(m, n):
    """m 다음에 n (점 p → n(m(p)))"""
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F)


def apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def inverse(m):
    a, b, c, d, e, f = m
    k = a * d - b * c
    if abs(k) < 1e-12:
        raise ValueError("뒤집을 수 없는 변환")
    return (d / k, -b / k, -c / k, a / k, (c * f - d * e) / k, (b * e - a * f) / k)


def qtf(m):
    return QtGui.QTransform(*m)


def frame(item, dx, dy, R=None):
    """보이는 자리 (dx,dy) 를 왼쪽 위로 하는 똑바른 자기 좌표 → PDF 좌표"""
    ox, oy = item.d2n(dx, dy, R)
    ax, ay = item.d2n(dx + 1, dy, R)
    bx, by = item.d2n(dx, dy + 1, R)
    return (ax - ox, ay - oy, bx - ox, by - oy, ox, oy)


def view(item, k=1.0, R=None):
    """PDF 좌표 → 보이는 자리(px = pt * k)"""
    return tuple(v * k for v in inverse(frame(item, 0, 0, R)))


def quad(o):
    """자기 상자의 네 귀퉁이 (PDF 좌표)"""
    return [apply(o["m"], x, y) for x, y in ((0, 0), (o["w"], 0), (o["w"], o["h"]), (0, o["h"]))]


def bbox(pts):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def covered(box, covers):
    """box 가운데 여러 상자(covers)를 합쳐 덮인 비율 (0~1). 넓이가 0 이면 가운데 점으로"""
    near = [c for c in covers if c[0] <= box[2] and box[0] <= c[2] and c[1] <= box[3] and box[1] <= c[3]]
    if len(near) < 2:
        return overlap(box, near[0]) if near else 0.0
    if (box[2] - box[0]) * (box[3] - box[1]) <= 1e-6:
        return max(overlap(box, c) for c in near)
    xs = sorted({box[0], box[2]} | {min(max(v, box[0]), box[2]) for c in near for v in (c[0], c[2])})
    ys = sorted({box[1], box[3]} | {min(max(v, box[1]), box[3]) for c in near for v in (c[1], c[3])})
    s = 0.0
    for x0, x1 in zip(xs, xs[1:]):
        for y0, y1 in zip(ys, ys[1:]):
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
            if any(c[0] <= x <= c[2] and c[1] <= y <= c[3] for c in near):
                s += (x1 - x0) * (y1 - y0)
    return s / ((box[2] - box[0]) * (box[3] - box[1]))


def overlap(a, b):
    """a 상자 가운데 b 에 덮인 비율 (0~1). 넓이가 0 인 조각(빈칸)은 가운데 점으로"""
    w, h = a[2] - a[0], a[3] - a[1]
    if w * h <= 1e-6:
        cx, cy = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
        return 1.0 if b[0] <= cx <= b[2] and b[1] <= cy <= b[3] else 0.0
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, ix) * max(0.0, iy) / (w * h)


# ================================================================ 글꼴
_FAMS = None
_STYLE = re.compile(r"(extrabold|ultrabold|semibold|demibold|boldmt|bold|heavy|black|italicmt|italic|obliquemt|oblique|regular|"
                    r"medium|light|psmt|mt|ps)$")


def _norm(s):
    return re.sub(r"[\s\-_,.]", "", s or "").lower()


def match_font(*names):
    """PDF 글꼴 이름들 → 설치된 글꼴 이름. 없으면 맑은 고딕"""
    global _FAMS
    if _FAMS is None:
        _FAMS = {_norm(f.split(" [")[0]): f for f in QtGui.QFontDatabase.families()}
    for name in names:
        n = re.sub(r"^[A-Z]{6}\+", "", name or "")
        if not n:
            continue
        cand = [_norm(n)]
        while True:
            s = _STYLE.sub("", cand[-1])
            if s == cand[-1] or not s:
                break
            cand.append(s)
        for c in cand:
            if c in _FAMS:
                return _FAMS[c]
        # 한국어 윈도우는 목록에 '맑은 고딕' 처럼 나옴 → 영어 이름을 띄어 써서 윈도우에 물어봄
        base = re.split(r"[-,]", n)[0]
        spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base)
        plain = re.sub(r"(?i)(\s*(bold|italic|regular|light|mt))+$", "", spaced).strip()
        for c in (base, spaced, plain):
            if c and QtGui.QFont(c).exactMatch():
                return QtGui.QFontInfo(QtGui.QFont(c)).family()
    return DEFAULT_FONT


def qfont(o, px=None):
    f = QtGui.QFont(o.get("font") or DEFAULT_FONT)
    f.setPixelSize(max(1, round(o["size"] * SC if px is None else px)))
    f.setBold(bool(o.get("bold")))
    f.setItalic(bool(o.get("italic")))
    f.setHintingPreference(QtGui.QFont.PreferNoHinting)
    return f


def layout(o):
    """글 → ([(줄, x, 바탕선 y)], 폭, 높이, 첫 줄 바탕선) 단위 pt. o['wrap'] 이 있으면 그 폭에서 줄바꿈"""
    f = qfont(o)
    fm = QtGui.QFontMetricsF(f)
    lh, asc = fm.height() / SC, fm.ascent() / SC
    out, w, y = [], 0.0, 0.0
    wrap = o.get("wrap")
    for para in (o["text"] or "").replace("\t", "    ").split("\n"):
        rows = [para]
        if wrap and para:
            tl = QtGui.QTextLayout(para, f)
            opt = QtGui.QTextOption()
            opt.setWrapMode(QtGui.QTextOption.WrapAtWordBoundaryOrAnywhere)
            tl.setTextOption(opt)
            cut = []
            tl.beginLayout()
            while True:
                ln = tl.createLine()
                if not ln.isValid():
                    break
                ln.setLineWidth(max(wrap * SC, 1))
                cut.append((ln.textStart(), ln.textLength()))
            tl.endLayout()
            u = para.encode("utf-16-le")   # Qt 의 글자 자리는 UTF-16 기준 (그림 글자 대비)
            rows = [u[a * 2:(a + n) * 2].decode("utf-16-le", "replace").rstrip() for a, n in cut]
        for r in rows:
            out.append((r, 0.0, y + asc))
            w = max(w, fm.horizontalAdvance(r) / SC)
            y += lh
    return out, w, y, asc


def sized(o):
    """글자 개체의 w·h 를 글·글꼴에 맞게 다시 잰 새 사본"""
    _, w, h, _ = layout(o)
    o = dict(o, w=max(w, 1.0), h=max(h, 1.0))
    if o.get("right"):   # 오른쪽에서 왼쪽으로 쓰는 글: 오른쪽 끝을 붙잡고 왼쪽으로 늘어남
        o["m"] = mul((1, 0, 0, 1, -o["w"], 0), o["right"])
    return o


def is_rtl(s):
    return any(unicodedata.bidirectional(ch) in ("R", "AL") for ch in s)


_EMOJI = re.compile("[\u2300-\u23ff\u2600-\u27bf\u2b00-\u2bff\ufe0f\U0001f000-\U0001faff]")


# ================================================================ 그리기 (화면·저장 공용)
def _paint_text(p, o):
    c = QtGui.QColor(o["color"])
    if "alpha" in o:
        c.setAlphaF(max(0.0, min(1.0, o["alpha"])))
    p.save()
    p.setFont(qfont(o))
    p.setPen(c)
    p.scale(1.0 / SC, 1.0 / SC)
    screen = p.paintEngine().type() != QtGui.QPaintEngine.Type.Pdf
    for s, x, y in layout(o)[0]:
        if s and screen and _EMOJI.search(s):   # 그림 이모지: PDF 에는 한 가지 색으로 들어감 → 화면도 그 모양으로
            path = QtGui.QPainterPath()
            path.addText(QtCore.QPointF(x * SC, y * SC), qfont(o), s)
            p.fillPath(path, c)
        elif s:
            p.drawText(QtCore.QPointF(x * SC, y * SC), s)
    p.restore()


def faded(img, alpha):
    """그림을 흐리게 (워터마크). 투명은 유지"""
    out = QtGui.QImage(img.size(), QtGui.QImage.Format_ARGB32)
    out.fill(Qt.transparent)
    q = QtGui.QPainter(out)
    q.setOpacity(alpha)
    q.drawImage(0, 0, img)
    q.end()
    return out


def paint_obj(p, o):
    """p 의 좌표 = PDF 좌표. 넣은 것 하나를 그림 (화면과 저장이 같은 함수)"""
    k = o["kind"]
    p.save()
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
    if k == "edit" and o.get("cover"):   # 옛 글자 자리 덮기 (PDF 좌표의 네 귀퉁이)
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor(o["bg"]))
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(*q) for q in o["patch"]]))
    if k in TEXTY:
        if o["text"]:
            p.setTransform(qtf(o["m"]), True)
            _paint_text(p, o)
    elif k == "image":
        p.setTransform(qtf(o["m"]), True)
        p.setRenderHint(QtGui.QPainter.LosslessImageRendering, not o.get("jpg"))
        p.drawImage(QtCore.QRectF(0, 0, o["w"], o["h"]), o["img"])
    elif k == "cover":
        p.setTransform(qtf(o["m"]), True)
        p.fillRect(QtCore.QRectF(0, 0, o["w"], o["h"]), QtGui.QColor(o["color"]))
    elif k in ("rect", "ellipse"):
        p.setTransform(qtf(o["m"]), True)
        p.setPen(QtGui.QPen(QtGui.QColor(o["color"]), o["width"], Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
        p.setBrush(QtGui.QColor(o["fill"]) if o.get("fill") else Qt.NoBrush)
        (p.drawRect if k == "rect" else p.drawEllipse)(QtCore.QRectF(0, 0, o["w"], o["h"]))
    elif k in ("line", "arrow", "underline", "strike"):
        c = QtGui.QColor(o["color"])
        for (x1, y1), (x2, y2) in o["segs"]:
            p.setPen(QtGui.QPen(c, o["width"], Qt.SolidLine, Qt.FlatCap))
            if k != "arrow":
                p.drawLine(QtCore.QPointF(x1, y1), QtCore.QPointF(x2, y2))
                continue
            L = math.hypot(x2 - x1, y2 - y1) or 1e-6
            ux, uy = (x2 - x1) / L, (y2 - y1) / L
            hl = min(max(8.0, o["width"] * 4), L)
            hw = hl * 0.45
            bx, by = x2 - ux * hl, y2 - uy * hl
            p.drawLine(QtCore.QPointF(x1, y1), QtCore.QPointF(bx + ux * 0.2, by + uy * 0.2))
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x2, y2), QtCore.QPointF(bx - uy * hw, by + ux * hw), QtCore.QPointF(bx + uy * hw, by - ux * hw)]))
    elif k == "wmark":
        base = p.transform()
        for m in o["places"]:
            p.setTransform(qtf(m) * base)
            if o.get("img") is not None:
                p.drawImage(QtCore.QRectF(0, 0, o["w"], o["h"]), o["img"])
            else:
                _paint_text(p, o)
    p.restore()


# ================================================================ 넣을 것 만들기
def make_text(item, text, dx, dy, size, color, font=DEFAULT_FONT, bold=False, wrap=None):
    return sized({"kind": "text", "text": text, "size": float(size), "color": color, "font": font, "bold": bold, "wrap": wrap,
                  "m": frame(item, dx, dy)})


def make_box(item, kind, x1, y1, x2, y2, **kw):
    """보이는 자리 두 점 → 상자(덮는 상자·네모·동그라미·그림)"""
    x, y = min(x1, x2), min(y1, y2)
    return dict({"kind": kind, "m": frame(item, x, y), "w": max(abs(x2 - x1), 1.0), "h": max(abs(y2 - y1), 1.0)}, **kw)


PN_POS = ("tl", "tc", "tr", "bl", "bc", "br")
PN_STYLE = ("{n}", "{n}/{t}", "- {n} -")
PN_MARGIN = 24.0


def make_pagenum(item, n, total, pos="bc", style=0, size=10.0, color="#212121"):
    o = sized({"kind": "pagenum", "text": PN_STYLE[style].format(n=n, t=total), "size": float(size), "color": color, "font": DEFAULT_FONT,
               "bold": False, "wrap": None, "m": (1, 0, 0, -1, 0, 0)})
    W, H = item.disp_size()
    x = PN_MARGIN if pos[1] == "l" else W - PN_MARGIN - o["w"] if pos[1] == "r" else (W - o["w"]) / 2
    y = PN_MARGIN - o["h"] / 4 if pos[0] == "t" else H - PN_MARGIN - o["h"] * 3 / 4
    o["m"] = frame(item, x, y)
    return o


def make_wmark(item, text=None, img=None, size=60.0, alpha=0.2, angle=45.0, tile=False, back=False, color="#e53935"):
    """워터마크. 글: size = 글자 크기(pt), 그림: size = 쪽 너비의 몇 %. angle = 왼쪽 아래에서 오른쪽 위로 기울기(도)"""
    W, H = item.disp_size()
    o = {"kind": "wmark", "back": back, "color": color, "size": float(size), "font": DEFAULT_FONT, "bold": True, "wrap": None, "m": (1, 0, 0, 1, 0, 0)}
    if img is not None:
        o["img"] = img   # 이미 흐리게 한 그림(faded) — 쪽마다 같은 그림을 나눠 써서 PDF 에 한 번만 들어감
        o["w"] = max(4.0, W * size / 100.0)
        o["h"] = max(4.0, o["w"] * img.height() / max(1, img.width()))
    else:
        o = sized(dict(o, text=text, alpha=alpha))
    w, h = o["w"], o["h"]
    t = -math.radians(angle)
    cs, sn = math.cos(t), math.sin(t)

    def place(u, v):   # 쪽 가운데에서 기울인 방향으로 (u,v) 떨어진 자리
        return mul((1, 0, 0, 1, -w / 2, -h / 2), (cs, sn, -sn, cs, W / 2 + u * cs - v * sn, H / 2 + u * sn + v * cs))
    spots = [place(0, 0)]
    if tile:
        sx, sy = w + max(24.0, w * 0.35), h + max(36.0, h * 1.2)
        D = math.hypot(W, H) / 2
        nx, ny = min(40, int((D + w / 2) / sx) + 1), min(40, int((D + h / 2) / sy) + 1)
        spots = []
        for j in range(-ny, ny + 1):
            for i in range(-nx, nx + 1):
                loc = place(i * sx + (sx / 2 if j % 2 else 0), j * sy)
                x0, y0, x1, y1 = bbox([apply(loc, *q) for q in ((0, 0), (w, 0), (w, h), (0, h))])
                if x1 > 0 and y1 > 0 and x0 < W and y0 < H:
                    spots.append(loc)
    f0 = frame(item, 0, 0)
    o["places"] = [mul(loc, f0) for loc in spots]
    return o


# ================================================================ 줄 묶기
class Piece:
    """글자 조각 하나 (PDFium 글자 개체). path = 쪽 안 순서 자리 (묶음 안이면 (묶음, 안쪽))"""
    __slots__ = ("path", "text", "box", "org", "ang", "size", "hs", "font", "weight", "italic", "color", "hidden", "adv", "alpha", "unit", "vert")


class Line:
    """한 줄: 조각들 + 줄 방향 좌표(u 글 방향, v 위)에서의 상자"""
    __slots__ = ("pieces", "ang", "u0", "u1", "v0", "v1", "base", "size", "text")

    def frame(self):
        """왼쪽 위가 (u0, v1) 인 자기 좌표 → PDF 좌표"""
        c, s = math.cos(self.ang), math.sin(self.ang)
        return (c, s, s, -c, self.u0 * c - self.v1 * s, self.u0 * s + self.v1 * c)

    def quad(self, pad=0.0):
        m = self.frame()
        w, h = self.u1 - self.u0, self.v1 - self.v0
        return [apply(m, x, y) for x, y in ((-pad, -pad), (w + pad, -pad), (w + pad, h + pad), (-pad, h + pad))]

    def contains(self, x, y, tol=0.0):
        u, v = apply(inverse(self.frame()), x, y)
        return -tol <= u <= self.u1 - self.u0 + tol and -tol <= v <= self.v1 - self.v0 + tol


GAP = 0.8   # 이어진 조각 사이 최대 간격 (글자 크기의 배수) — 표의 옆 칸은 안 묶임


def _same_line(a, b):
    """두 줄 조각이 한 줄인가 → 사이 간격, 아니면 None"""
    if abs(a["ang"] - b["ang"]) > 0.01 or max(a["size"], b["size"]) > 2.2 * min(a["size"], b["size"]):
        return None
    ov = min(a["v1"], b["v1"]) - max(a["v0"], b["v0"])
    if ov < 0.5 * min(a["v1"] - a["v0"], b["v1"] - b["v0"]):
        return None
    gap = max(a["u0"] - b["u1"], b["u0"] - a["u1"])
    return gap if gap <= GAP * max(a["size"], b["size"]) else None


def _join(a, b):
    a["ps"] += b["ps"]
    for k, fn in (("u0", min), ("u1", max), ("v0", min), ("v1", max)):
        a[k] = fn(a[k], b[k])


def group_lines(pieces):
    """조각 → 줄. 같은 방향 + 세로로 절반 넘게 겹침 + 사이가 가까움"""
    lines, blanks = [], []
    for p in pieces:
        c, s = math.cos(p.ang), math.sin(p.ang)
        us = [x * c + y * s for x, y in ((p.box[0], p.box[1]), (p.box[2], p.box[1]), (p.box[2], p.box[3]), (p.box[0], p.box[3]))]
        u0, u1 = min(us), max(us)
        org = p.org[0] * c + p.org[1] * s
        base = -p.org[0] * s + p.org[1] * c
        if abs(s) > 0.02 and abs(c) > 0.02:   # 비스듬한 글: 가로세로 상자에서 글 길이를 되돌려 잼
            u0, u1 = org, org + max(p.size * 0.3, ((p.box[2] - p.box[0]) - p.size * 0.8 * abs(s)) / abs(c))
        if u1 - u0 < 1e-3:
            u0 = u1 = org
            if not p.text.strip():
                blanks.append((p, org, base))
                continue
        d = {"ang": p.ang, "v0": base - 0.25 * p.size, "v1": base + 0.85 * p.size, "u0": u0, "u1": u1, "size": p.size,
             "ps": [(u0 if p.adv < 0 else min(u0, org), max(u1, min(org + abs(p.adv), u1 + 0.4 * p.size)), p)]}
        if p.italic and abs(p.adv) > 0.6 * (u1 - org):   # 기운 글씨: 획이 오른쪽으로 삐져나와 빈칸이 안 보임 → 글자 폭으로
            d["ps"][0] = (d["ps"][0][0], org + abs(p.adv), p)
        if p.adv < 0 and not (abs(s) > 0.02 and abs(c) > 0.02):    # 상자가 앞의 빈칸까지 덮음 → 끝에서 거꾸로 재어 빈칸 다음 글자의 자리로
            d["ps"][0] = (max(u0, u1 - abs(p.adv)), d["ps"][0][1], p)
        best = None
        for ln in lines:
            gap = _same_line(ln, d)
            if gap is not None and (best is None or gap < best[0]):
                best = (gap, ln)
        if best is None:
            lines.append(d)
        else:
            _join(best[1], d)
    i = 0
    while i < len(lines):   # 순서가 뒤섞인 문서: 따로 만들어진 이웃 줄 합치기
        hit = next((b for b in lines[i + 1:] if _same_line(lines[i], b) is not None), None)
        if hit is None:
            i += 1
        else:
            _join(lines[i], hit)
            lines = [x for x in lines if x is not hit]
    out = []
    for d in lines:
        d["ps"].sort(key=lambda t: (round(t[0], 2), t[1]))
        txt, end, prev = "", None, None
        for u0, u1, p in d["ps"]:
            if prev is not None and p.text == prev[1].text and abs(u0 - prev[0]) < 0.15 * p.size:   # 같은 자리에 두 번 찍은 글(그림자·굵게) → 지우기만
                continue
            if end is not None and u0 - end > 0.18 * p.size and not txt.endswith((" ", " ")) and not p.text.startswith((" ", " ")):
                txt += " "
            txt += p.text
            end = u1 if end is None else max(u1, end)
            prev = (u0, p)
        txt = txt.replace("\r", "").replace("\n", " ").strip()
        if not txt and all(not p.text.strip() for _, _, p in d["ps"]) and all(p.text for _, _, p in d["ps"]):
            continue   # 빈칸뿐인 줄
        ln = Line()
        ln.ang, ln.u0, ln.u1, ln.v0, ln.v1, ln.text = d["ang"], d["u0"], d["u1"], d["v0"], d["v1"], txt
        first = next((p for _, _, p in d["ps"] if p.text.strip()), d["ps"][0][2])
        ln.size, ln.base = first.size, -first.org[0] * math.sin(ln.ang) + first.org[1] * math.cos(ln.ang)
        ps = [p for _, _, p in d["ps"]]
        ps += [p for p, u, base in blanks   # 너비 0 인 빈칸은 닿은 줄에 붙임
               if abs(p.ang - ln.ang) < 0.01 and ln.u0 - 1 <= u <= ln.u1 + 0.5 * p.size and ln.v0 <= base <= ln.v1]
        ln.pieces = [first] + [p for p in ps if p is not first]
        out.append(ln)
    return out


def stacked(pieces):
    """한 글자씩 아래로 쌓아 쓴 세로 글의 조각들 (3자 이상, 옆 글자보다 아래 글자가 더 가까움). 크롬은 사이 빈칸을 돌린 빈 조각으로 적음"""
    flat = [p for p in pieces if p.ang == 0 and p.text.strip()]
    one = sorted((p for p in flat if len(p.text) == 1 and p.text.isalpha()), key=lambda p: -p.org[1])
    blank = [p.org for p in pieces if not p.text.strip()]
    side = {}

    def room(p):
        """옆 글자까지의 거리"""
        if id(p) not in side:
            side[id(p)] = min((max(q.box[0] - p.box[2], p.box[0] - q.box[2]) for q in flat if q is not p and abs(q.org[1] - p.org[1]) < 0.4 * p.size), default=1e9)
        return side[id(p)]
    out, used = [], set()
    for first in one:
        if id(first) in used:
            continue
        run = [first]
        for q in one:
            p = run[-1]
            step, mid = p.org[1] - q.org[1], (p.box[0] + p.box[2]) / 2
            if id(q) in used or step <= 0.5 * p.size or abs(mid - (q.box[0] + q.box[2]) / 2) >= 0.3 * p.size:
                continue
            far = 1.35 if not any(q.org[1] < y < p.org[1] and abs(x - mid) < p.size for x, y in blank) else 2.2
            if step < far * p.size and min(room(p), room(q)) > max(0.25 * p.size, step - p.size):
                run.append(q)
        if len(run) >= 3:
            out.append(run)
            used.update(id(q) for q in run)
    for run in out:   # 바로 옆 줄의 남은 글자 (한두 자만 넘어간 마지막 줄)
        for q in one:
            if id(q) not in used and any(abs(q.org[1] - p.org[1]) < 0.4 * p.size and abs(q.box[0] + q.box[2] - p.box[0] - p.box[2]) < 4.4 * p.size for p in run):
                run.append(q)
                used.add(id(q))
    return [p for run in out for p in run]


# ================================================================ 읽는 쪽 (PDFium)
class Live:
    """원본 하나를 PDFium 으로 (처음 쓸 때 엶). 원본 바이트는 그대로 두고 화면 그림에서만 글자를 빼 봄"""

    def __init__(self, data, password=None):
        self.data, self.password = data, password
        self.doc = None
        self.closed = False
        self._pg = None          # (번호, 쪽) 마지막 하나만 열어 둠
        self._pieces = {}        # 쪽 → (조각들, 순서표)
        self._lines = {}
        self._vert = {}          # 쪽 → 세로로 쓴 줄들 (고치기에서 뺌)
        self._cells, self._shapes, self._regions = {}, {}, {}   # _regions 는 화면과 저장 스레드가 같이 씀 → 한 번에 읽고 한 번에 넣기만
        self._pics, self.around, self.seen = {}, {}, {}   # 쪽 → 그림들의 자리 / (쪽, 상자) → 주변 색 / 글자를 빼면 바뀌는 넓이
        self.bad = {}            # 쪽 → 지울 수 없는 조각 자리들
        self.good = {}           # 쪽 → [확인 끝난 조각 묶음]
        self._reader = None      # 검사용 (저장용 reader 와 따로 — 두 스레드가 같이 읽지 않게)
        self._strip_lock = threading.Lock()

    def open(self):
        if self.closed:
            raise RuntimeError("닫힌 문서")
        if self.doc is None:
            t = time.perf_counter()
            self.doc = pdfium().PdfDocument(self.data, password=self.password)
            if pdfium().raw.FPDF_GetFormType(self.doc.raw):   # 양식 칸은 이것이 있어야 그려짐 (쪽을 열기 전에)
                self.doc.init_forms()
            log.info("PDFium 문서 엶 %d쪽 %.0fms", len(self.doc), (time.perf_counter() - t) * 1000)
        return self.doc

    def page(self, idx):
        d = self.open()
        if self._pg is None or self._pg[0] != idx:
            if self._pg is not None:
                self._pg[1].close()
            self._pg = (idx, d[idx])
        return self._pg[1]

    def close(self):
        with LOCK:
            self.closed = True
            if self._pg is not None:
                self._pg[1].close()
                self._pg = None
            if self.doc is not None:
                self.doc.close()
                self.doc = None
        for d in (self._pieces, self._lines, self._vert, self._cells, self._shapes, self._regions, self._pics, self.around, self.seen, self.good):
            d.clear()
        self._reader = self.data = None

    # ---- 글자 조각
    def _scan(self, idx):
        if idx in self._pieces:
            return self._pieces[idx]
        c = pdfium().raw
        t = time.perf_counter()
        out, order = [], {}
        mt, fl, col = c.FS_MATRIX(), ctypes.c_float(), [ctypes.c_uint() for _ in range(4)]

        def walk(holder, form, prefix, outer, alpha=1.0):
            seq = order.setdefault(prefix, [])
            n = c.FPDFFormObj_CountObjects(holder) if form else c.FPDFPage_CountObjects(holder)
            for k in range(n):
                o = c.FPDFFormObj_GetObject(holder, k) if form else c.FPDFPage_GetObject(holder, k)
                ty = c.FPDFPageObj_GetType(o)
                if ty not in (c.FPDF_PAGEOBJ_FORM, c.FPDF_PAGEOBJ_TEXT):
                    continue
                c.FPDFPageObj_GetMatrix(o, mt)
                m = (mt.a, mt.b, mt.c, mt.d, mt.e, mt.f)
                if ty == c.FPDF_PAGEOBJ_FORM:
                    seq.append(("f", k, None))
                    if len(prefix) < MAX_DEEP:
                        c.FPDFPageObj_GetFillColor(o, *col)      # 묶음에 걸린 투명도 (안쪽 글자에는 안 적혀 있음)
                        walk(o, True, prefix + (k,), mul(m, outer), alpha * col[3].value / 255.0)
                else:
                    c.FPDFTextObj_GetFontSize(o, fl)
                    seq.append(("t", k, m + (fl.value,)))
                    out.append(self._piece(c, o, tp, prefix + (k,), mul(m, outer), fl.value, outer))
                    out[-1].alpha *= alpha
        with LOCK:
            pg = self.page(idx)
            tp = c.FPDFText_LoadPage(pg.raw)
            try:
                walk(pg.raw, False, (), (1, 0, 0, 1, 0, 0))
            finally:
                c.FPDFText_ClosePage(tp)
        self._pieces[idx] = (out, order)
        log.info("%d쪽 글자 조각 %d개 (보이지 않는 글자 %d개) %.1fms", idx + 1, len(out), sum(1 for p in out if p.hidden), (time.perf_counter() - t) * 1000)
        return self._pieces[idx]

    @staticmethod
    def _piece(c, o, tp, path, m, fs, outer):
        p = Piece()
        p.path = path
        n = c.FPDFTextObj_GetText(o, tp, None, 0)
        p.text = ""
        if n > 2:
            b = ctypes.create_string_buffer(n)
            c.FPDFTextObj_GetText(o, tp, ctypes.cast(b, ctypes.POINTER(c.FPDF_WCHAR)), n)
            p.text = b.raw[: n - 2].decode("utf-16-le", "replace").replace("\x00", "")
        l, bt, r, t = (ctypes.c_float() for _ in range(4))
        c.FPDFPageObj_GetBounds(o, l, bt, r, t)
        p.box = bbox([apply(outer, x, y) for x, y in ((l.value, bt.value), (r.value, bt.value), (r.value, t.value), (l.value, t.value))])
        p.org = (m[4], m[5])
        sx, sy = math.hypot(m[0], m[1]), math.hypot(m[2], m[3])
        p.ang = math.atan2(m[1], m[0]) if sx > 1e-9 else 0.0
        for q in (-math.pi, -math.pi / 2, 0.0, math.pi / 2, math.pi):
            if abs(p.ang - q) < 0.02:
                p.ang = math.pi if q == -math.pi else q
        p.size = max(0.5, abs(fs) * sy)
        p.hs = sx / sy if sy > 1e-9 else 1.0
        fo = c.FPDFTextObj_GetFont(o)
        names = []
        for fn in (c.FPDFFont_GetBaseFontName, c.FPDFFont_GetFamilyName):
            b = ctypes.create_string_buffer(256)
            names.append(b.value.decode("utf-8", "replace") if fn(fo, b, 256) else "")
        p.font = tuple(names)
        low = " ".join(names).lower()
        num = re.search(r"-(\d{3})$", names[0])   # 'MalgunGothic-0-700' 처럼 굵기가 숫자로 붙은 이름
        rm = c.FPDFTextObj_GetTextRenderMode(o)
        p.weight = 700 if (c.FPDFFont_GetWeight(fo) >= 600 or "bold" in low or "heavy" in low or "black" in low or rm == 2
                          or (num and int(num.group(1)) >= 600)) else 400
        p.italic = "italic" in low or "oblique" in low
        col = [ctypes.c_uint() for _ in range(4)]
        (c.FPDFPageObj_GetStrokeColor if rm == 1 else c.FPDFPageObj_GetFillColor)(o, *col)
        p.color = "#%02x%02x%02x" % tuple(v.value for v in col[:3])
        p.hidden = rm in (3, 7) or col[3].value == 0
        p.alpha = col[3].value / 255.0
        p.unit = sx * fs if fs > 0 else 0.0
        if abs(m[0] * m[2] + m[1] * m[3]) > 0.1 * sx * sy:   # 기울여 그린 글씨
            p.italic = True
        along, across = (p.box[2] - p.box[0], p.box[3] - p.box[1])[:: 1 if abs(m[0]) >= abs(m[1]) else -1]
        p.vert = len(p.text.strip()) > 1 and across > 1.6 * p.size and along < 1.6 * p.size and (abs(m[0]) < 0.02 * sx or abs(m[1]) < 0.02 * sx)
        p.adv, fl = 0.0, ctypes.c_float()   # 글자 폭의 합 (빈칸이 있었는지 판단용 — 보이는 획이 아니라 글자가 차지하는 폭)
        lead = p.text[:1].isspace()
        p.text = p.text.strip()   # PDFium 이 지어낸 빈칸이 섞여 있음(돌린 쪽에서 특히) → 낱말 사이는 group_lines 가 거리로 판단
        for ch in p.text:
            if ord(ch) < 65536 and c.FPDFFont_GetGlyphWidth(fo, ord(ch), abs(fs) or 1.0, fl):
                p.adv += fl.value * sx
        if lead:
            p.adv = -p.adv        # 앞에 빈칸이 있던 조각 표시 (시작을 글자 자리가 아니라 획 자리로 봄)
        return p

    def pieces(self, idx):
        return self._scan(idx)[0]

    def to_dev(self, idx, x, y, W, H):
        """PDF 좌표 → 쪽 그림(W×H)의 점"""
        c = pdfium().raw
        a, b = ctypes.c_int(), ctypes.c_int()
        with LOCK:
            c.FPDF_PageToDevice(self.page(idx).raw, 0, 0, W, H, 0, x, y, a, b)
        return a.value, b.value

    def cells(self, idx):
        """글자 하나하나의 자리 {조각 자리: [(글 방향 자리, 상자, 원점, 보이는 글자인가, 글자)]} — 조각의 일부만 덮을 때만 잼"""
        if idx in self._cells:
            return self._cells[idx]
        ps = {p.path: p for p in self.pieces(idx)}
        c = pdfium().raw
        t = time.perf_counter()
        out = {}
        x, y, l, r, b, tp_ = (ctypes.c_double() for _ in range(6))
        with LOCK:
            pg = self.page(idx)
            ptr = {}
            for path in ps:
                o = c.FPDFPage_GetObject(pg.raw, path[0])
                for k in path[1:]:
                    o = c.FPDFFormObj_GetObject(o, k)
                ptr[ctypes.cast(o, ctypes.c_void_p).value] = path
            tp = c.FPDFText_LoadPage(pg.raw)
            try:
                for i in range(c.FPDFText_CountChars(tp)):
                    if c.FPDFText_IsGenerated(tp, i) == 1:
                        continue
                    path = ptr.get(ctypes.cast(c.FPDFText_GetTextObject(tp, i), ctypes.c_void_p).value)
                    if path is None or not c.FPDFText_GetCharOrigin(tp, i, x, y) or not c.FPDFText_GetCharBox(tp, i, l, r, b, tp_):
                        continue
                    u = x.value * math.cos(ps[path].ang) + y.value * math.sin(ps[path].ang)
                    ch = chr(c.FPDFText_GetUnicode(tp, i) or 32)
                    out.setdefault(path, []).append((u, (min(l.value, r.value), min(b.value, tp_.value), max(l.value, r.value), max(b.value, tp_.value)),
                                                     (x.value, y.value), not ch.isspace(), ch))
            finally:
                c.FPDFText_ClosePage(tp)
        for path, cs in out.items():
            cs.sort(key=lambda q: q[0])
            one = []
            for q in cs:   # 한 글자 모양이 여러 글자인 것(ffi 등)은 원점이 같음 → 하나로
                if one and abs(q[0] - one[-1][0]) < 1e-3:
                    one[-1] = one[-1][:3] + (one[-1][3] or q[3], one[-1][4] + q[4])
                else:
                    one.append(q)
            out[path] = one
        self._cells[idx] = out
        log.info("%d쪽 글자 자리 재기 %d자 %.1fms", idx + 1, sum(map(len, out.values())), (time.perf_counter() - t) * 1000)
        return out

    def cuts(self, idx, paths):
        """일부만 지울 조각마다 글자 시작 자리 (글자 크기의 1/1000, 첫 글자 = 0)"""
        out = {}
        unit = {p.path: p.unit for p in self.pieces(idx)} if any(is_part(t) for t in paths) else {}
        for t in paths:
            if is_part(t):
                s, cs = unit[t[1]], self.cells(idx).get(t[1], ())
                out[t[1]] = [(q[0] - cs[0][0]) / s * 1000 for q in cs] if s > 0 else None
        return out

    def region(self, idx, covers):
        """상자들에 덮인 글자: (지울 것들, 덮였는데 남는 글자 {(조각 자리, 번호)}, 보이는 글자가 그림·도형인 자리가 있나, 지울 글자들의 글)"""
        key = (idx, tuple(tuple(round(v, 2) for v in c) for c in covers))
        got = self._regions.get(key)
        if got is not None:
            return got
        kill, left, hidden, text = set(), set(), False, []
        for p in self.pieces(idx):
            f = covered(p.box, covers)
            if f <= 0.0:
                continue
            blank = not p.text.strip()
            if f >= 0.999 or (blank and f >= COVER_PART):
                kill.add(p.path)
                hidden |= p.hidden and not blank
                text.append(p.text)
                continue
            if blank:
                continue
            cs = self.cells(idx).get(p.path)
            if not cs or p.vert:
                if f >= 0.98:
                    kill.add(p.path)
                    text.append(p.text)
                elif f > TOUCH:
                    left.add((p.path, 0))
                continue
            fs = [covered(q[1], covers) for q in cs]
            hit = tuple(i for i, v in enumerate(fs) if v >= COVER_PART)
            left |= {(p.path, i) for i, v in enumerate(fs) if TOUCH < v < COVER_PART and cs[i][3]}
            if any(cs[i][3] for i in hit):
                hidden |= p.hidden
                text.append("".join(cs[i][4] for i in hit))
                kill.add(p.path if all(i in hit or not cs[i][3] for i in range(len(cs))) else ("part", p.path, hit))
        if not hidden:
            hidden = any(covered(b, covers) >= 0.2 for b in self.outlines(idx))
        got = (frozenset(kill), frozenset(left), hidden, "".join(text))
        if len(self._regions) > 200:
            self._regions.clear()
        self._regions[key] = got
        return got

    def outlines(self, idx):
        """글자처럼 생긴 도형들의 상자 (곡선·꼭짓점이 많고 작은 것)"""
        if idx not in self._shapes:
            c = pdfium().raw
            out, mt = [], c.FS_MATRIX()
            l, b, r, t = (ctypes.c_float() for _ in range(4))
            fill, stroke = ctypes.c_int(), ctypes.c_int()

            def walk(holder, form, m0, depth):
                n = c.FPDFFormObj_CountObjects(holder) if form else c.FPDFPage_CountObjects(holder)
                for k in range(n):
                    o = c.FPDFFormObj_GetObject(holder, k) if form else c.FPDFPage_GetObject(holder, k)
                    ty = c.FPDFPageObj_GetType(o)
                    if ty == c.FPDF_PAGEOBJ_FORM and depth < MAX_DEEP:
                        c.FPDFPageObj_GetMatrix(o, mt)
                        walk(o, True, mul((mt.a, mt.b, mt.c, mt.d, mt.e, mt.f), m0), depth + 1)
                    elif ty == c.FPDF_PAGEOBJ_PATH and c.FPDFPath_CountSegments(o) >= 8:
                        c.FPDFPath_GetDrawMode(o, fill, stroke)
                        c.FPDFPageObj_GetBounds(o, l, b, r, t)
                        bx = bbox([apply(m0, *q) for q in ((l.value, b.value), (r.value, b.value), (r.value, t.value), (l.value, t.value))])
                        if (fill.value or stroke.value) and bx[3] - bx[1] < 100:
                            out.append(bx)
            with LOCK:
                walk(self.page(idx).raw, False, (1, 0, 0, 1, 0, 0), 0)
            self._shapes[idx] = out
        return self._shapes[idx]

    def pictures(self, idx, box):
        """상자가 30% 넘게 덮은 그림이 있나 (쪽 절반이 넘는 그림은 배경으로 봄)"""
        if idx not in self._pics:
            c = pdfium().raw
            out, mt = [], c.FS_MATRIX()
            l, b, r, t = (ctypes.c_float() for _ in range(4))

            def walk(holder, form, m0, depth):
                n = c.FPDFFormObj_CountObjects(holder) if form else c.FPDFPage_CountObjects(holder)
                for k in range(n):
                    o = c.FPDFFormObj_GetObject(holder, k) if form else c.FPDFPage_GetObject(holder, k)
                    ty = c.FPDFPageObj_GetType(o)
                    if ty == c.FPDF_PAGEOBJ_FORM and depth < MAX_DEEP:
                        c.FPDFPageObj_GetMatrix(o, mt)
                        walk(o, True, mul((mt.a, mt.b, mt.c, mt.d, mt.e, mt.f), m0), depth + 1)
                    elif ty == c.FPDF_PAGEOBJ_IMAGE:
                        c.FPDFPageObj_GetBounds(o, l, b, r, t)
                        out.append(bbox([apply(m0, *q) for q in ((l.value, b.value), (r.value, b.value), (r.value, t.value), (l.value, t.value))]))
            with LOCK:
                walk(self.page(idx).raw, False, (1, 0, 0, 1, 0, 0), 0)
            W, H = self.size(idx)
            self._pics[idx] = [q for q in out if 0 < (q[2] - q[0]) * (q[3] - q[1]) < W * H * 0.5]
        return any(covered(q, [box]) > 0.3 for q in self._pics[idx])

    def lines(self, idx):
        if idx not in self._lines:
            t = time.perf_counter()
            ps = self.pieces(idx)
            stack = stacked([p for p in ps if not p.vert])
            down = {id(p) for p in stack}
            self._vert[idx] = [p.box for p in ps if p.vert or id(p) in down]
            self._lines[idx] = group_lines([p for p in ps if not p.vert and id(p) not in down])
            log.info("%d쪽 줄 묶기 %d줄, 세로로 쓴 자리 %d곳 %.1fms", idx + 1, len(self._lines[idx]), len(self._vert[idx]), (time.perf_counter() - t) * 1000)
        return self._lines[idx]

    def vertical_at(self, idx, x, y):
        """세로로 쓴 글자인가 (줄로 고칠 수 없음)"""
        self.lines(idx)
        return any(b[0] - 1 <= x <= b[2] + 1 and b[1] - 1 <= y <= b[3] + 1 for b in self._vert[idx])

    def line_at(self, idx, x, y):
        hit = [ln for ln in self.lines(idx) if ln.contains(x, y, 0.5)]
        return min(hit, key=lambda ln: (ln.u1 - ln.u0) * (ln.v1 - ln.v0)) if hit else None

    # ---- 그리기
    def render(self, idx, w, h, removed=(), hide=(), states=None, annots=True, only_annots=False, crop=None):
        """쪽 그림 (투명 바탕, 원래 /Rotate 반영). removed = 안 그릴 글자 자리, hide = 안 그릴 주석 번호,
        states = {주석 번호: 체크 상태}, crop = (x, y, cw, ch) 전체 w×h 가운데 일부만"""
        c = pdfium().raw
        x, y, cw, ch = crop or (0, 0, w, h)
        img = QtGui.QImage(max(1, cw), max(1, ch), QtGui.QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        states = states or {}
        with LOCK:
            pg = self.page(idx)
            objs, undo = [], []
            if only_annots:
                objs = [c.FPDFPage_GetObject(pg.raw, k) for k in range(c.FPDFPage_CountObjects(pg.raw))]
            else:
                for path in removed:
                    o = c.FPDFPage_GetObject(pg.raw, path[0])
                    for k in path[1:]:
                        o = c.FPDFFormObj_GetObject(o, k)
                    objs.append(o)
            try:
                for o in objs:
                    c.FPDFPageObj_SetIsActive(o, False)
                for i in set(hide) | set(states):
                    a = c.FPDFPage_GetAnnot(pg.raw, i)
                    if not a:
                        continue
                    if i in hide:
                        fl = c.FPDFAnnot_GetFlags(a)
                        undo.append((a, "flags", fl))
                        c.FPDFAnnot_SetFlags(a, fl | 2)
                    else:
                        undo.append((a, "as", self._annot_str(c, a, b"AS")))
                        self._set_annot_str(c, a, b"AS", states[i])
                buf = (ctypes.c_char * img.sizeInBytes()).from_buffer(img.bits())
                bm = c.FPDFBitmap_CreateEx(img.width(), img.height(), c.FPDFBitmap_BGRA, buf, img.bytesPerLine())
                c.FPDF_RenderPageBitmap(bm, pg.raw, -x, -y, w, h, 0, c.FPDF_ANNOT if (annots or only_annots) else 0)
                if (annots or only_annots) and self.doc.formenv is not None:
                    c.FPDF_FFLDraw(self.doc.formenv.raw, bm, pg.raw, -x, -y, w, h, 0, c.FPDF_ANNOT)
                c.FPDFBitmap_Destroy(bm)
                del buf
            finally:
                for o in objs:
                    c.FPDFPageObj_SetIsActive(o, True)
                for a, kind, v in undo:
                    if kind == "flags":
                        c.FPDFAnnot_SetFlags(a, v)
                    else:
                        self._set_annot_str(c, a, b"AS", v)
                    c.FPDFPage_CloseAnnot(a)
        return img

    @staticmethod
    def _annot_str(c, a, key):
        n = c.FPDFAnnot_GetStringValue(a, key, None, 0)
        if n <= 2:
            return ""
        b = ctypes.create_string_buffer(n)
        c.FPDFAnnot_GetStringValue(a, key, ctypes.cast(b, ctypes.POINTER(c.FPDF_WCHAR)), n)
        return b.raw[: n - 2].decode("utf-16-le", "replace")

    @staticmethod
    def _set_annot_str(c, a, key, s):
        b = ctypes.create_string_buffer((s or "").encode("utf-16-le") + b"\0\0")
        c.FPDFAnnot_SetStringValue(a, key, ctypes.cast(b, ctypes.POINTER(c.FPDF_WCHAR)))

    def size(self, idx):
        c = pdfium().raw
        with LOCK:
            pg = self.page(idx)
            return c.FPDF_GetPageWidthF(pg.raw), c.FPDF_GetPageHeightF(pg.raw)

    # ---- 자리 하나 들여다보기 (배경색·글자색·지우면 보이는 게 바뀌는지)
    def _crop(self, item, pts, size, pad):
        """PDF 좌표 점들 둘레를 크게 그릴 (w, h, crop, 배율)"""
        W, H = self.size(item.idx)
        k = max(1.0, min(8.0, 30.0 / max(size, 1.0)))
        x0, y0, x1, y1 = bbox([item.n2d(*q, R=item.r0) for q in pts])
        x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad)
        k = min(k, 3000.0 / max(x1 - x0, y1 - y0, 1.0))
        return round(W * k), round(H * k), (int(x0 * k), int(y0 * k), max(2, int((x1 - x0) * k) + 1), max(2, int((y1 - y0) * k) + 1)), k

    def look(self, item, pts, size):
        """(배경색, 글자색으로 보이는 색 또는 None) — 자리 둘레에서 가장 많은 색, 안쪽에서 배경과 가장 다른 색"""
        pad = max(2.0, size * 0.25)
        w, h, crop, k = self._crop(item, pts, size, pad)
        im = on_white(self.render(item.idx, w, h, crop=crop))
        W, H = im.width(), im.height()
        raw, bpl = bytes(im.constBits()), im.bytesPerLine()
        step = max(1, int(math.sqrt(W * H / 20000.0)))
        ring, inner = collections.Counter(), collections.Counter()
        m = max(1, int(pad * k * 0.7))
        for y in range(0, H, step):
            for x in range(0, W, step):
                i = y * bpl + x * 4
                (inner if m <= x < W - m and m <= y < H - m else ring)[raw[i:i + 3]] += 1
        bg = (ring or inner).most_common(1)[0][0]

        def dist(q):
            return sum(abs(a - b) for a, b in zip(q, bg))
        far = max((dist(q) for q in inner), default=0)
        ink = collections.Counter({q: n for q, n in inner.items() if far > 60 and dist(q) >= far * 0.8})
        hx = "#{0[2]:02x}{0[1]:02x}{0[0]:02x}".format
        return hx(bg), hx(ink.most_common(1)[0][0]) if ink else None

    def visible_change(self, item, pieces, size):
        """이 조각들을 빼고 그리면 화면이 얼마나 바뀌나 (바뀐 넓이 / 조각 넓이). 0 에 가까우면 보이는 글자는 도형·그림"""
        pts = [q for p in pieces for q in ((p.box[0], p.box[1]), (p.box[2], p.box[3]))]
        w, h, crop, k = self._crop(item, pts, size, 1.0)
        a = on_white(self.render(item.idx, w, h, crop=crop))
        b = on_white(self.render(item.idx, w, h, removed=[p.path for p in pieces], crop=crop))
        area = sum(max((p.box[2] - p.box[0]) * (p.box[3] - p.box[1]), 0.01) for p in pieces) * k * k
        return diff_count(a, b) / max(area, 1.0)

    # ---- 지워도 되는지 검사
    def check_strip(self, idx, groups):
        """groups(지울 것 묶음들)를 정말 지워 본 쪽과 '그 글자만 안 그린' 그림을 쪽 전체로 비교.
        다르면 묶음을 반씩 나눠 보며 안 되는 것만 bad 에 넣음(→ 덮어쓰기). 돌려줌: 새로 생긴 bad 가 있으면 True"""
        with self._strip_lock:
            bad = set(self.bad.get(idx, ()))
            before = len(bad)
            groups = [g for g in (frozenset(g) - bad for g in groups) if g]
            want = frozenset().union(*groups)
            if not want or want in self.good.get(idx, []):
                return False
            t = time.perf_counter()
            tries = [0]

            def narrow(g):
                """되는 것만 돌려줌"""
                if not g:
                    return g
                tries[0] += 1
                w = self._try(idx, g)
                if not w:
                    return g
                if len(g) == 1 or tries[0] > 24:
                    bad.update(g)
                    log.info("%d쪽 글자 %d조각은 지우지 않고 덮어쓰기: %s", idx + 1, len(g), w)
                    return frozenset()
                one = sorted(g, key=repr)
                return narrow(frozenset(one[: len(one) // 2])) | narrow(frozenset(one[len(one) // 2:]))
            if self._try(idx, want):
                rest = [narrow(g) for g in groups]
                want = frozenset().union(*rest)
                if sum(1 for g in rest if g) > 1:
                    why = self._try(idx, want)
                    if why:
                        bad |= want
                        log.info("%d쪽 글자 %d조각은 지우지 않고 덮어쓰기(같이 지울 때): %s", idx + 1, len(want), why)
                        want = frozenset()
            if want:
                self.good.setdefault(idx, []).append(want)
            self.bad[idx] = bad
            log.info("%d쪽 지우기 검사: 지움 %d조각, 못 지움 %d조각 %.0fms", idx + 1, len(want), len(bad), (time.perf_counter() - t) * 1000)
            return len(bad) > before

    def _try(self, idx, paths):
        """지운 쪽을 만들어 비교. 괜찮으면 None, 아니면 이유"""
        try:
            order = self._scan(idx)[1]
            if self._reader is None:
                self._reader = open_reader(self.data, self.password)
            w = pypdf.PdfWriter()
            pg = w.add_page(self._reader.pages[idx])
            oc = self._reader.trailer["/Root"].get("/OCProperties")
            if oc is not None:   # 숨긴 레이어가 보이게 되지 않게
                w._root_object[NameObject("/OCProperties")] = oc.get_object().clone(w)
            paths = norm(paths)
            whole, parts = [p for p in paths if not is_part(p)], [p for p in paths if is_part(p)]
            strip_page(w, pg, paths, order, self.cuts(idx, paths))
            b = io.BytesIO()
            w.write(b)
            w.close()
            w._objects.clear()
            W, H = self.size(idx)
            k = CHECK_PX / max(W, H)
            W, H = max(1, round(W * k)), max(1, round(H * k))
            want = on_white(self.render(idx, W, H, removed=whole, annots=False))
            tmp = Live(b.getvalue())
            try:
                got = on_white(tmp.render(0, W, H, annots=False))
                if parts:
                    cells = self.cells(idx)
                    dead = [cells[p[1]][i] for p in parts for i in p[2]]
                    gone = {(round(c[2][0], 1), round(c[2][1], 1), c[4]) for c in dead if c[3]}
                    for cs in tmp.cells(0).values():
                        if any((round(c[2][0], 1), round(c[2][1], 1), c[4]) in gone for c in cs):
                            return "지운 자리에 글자가 남음"
                    for im in (want, got):   # 일부만 지운 조각: 지운 글자 자리만 빼고 비교
                        q = QtGui.QPainter(im)
                        for _, bx, _, _, _ in dead:
                            e = max(0.5, (bx[3] - bx[1]) * 0.12)
                            x0, y0 = self.to_dev(idx, bx[0] - e, bx[1] - e, W, H)
                            x1, y1 = self.to_dev(idx, bx[2] + e, bx[3] + e, W, H)
                            q.fillRect(QtCore.QRect(QtCore.QPoint(min(x0, x1), min(y0, y1)), QtCore.QPoint(max(x0, x1), max(y0, y1))), Qt.black)
                        q.end()
            finally:
                tmp.close()
            n = diff_count(want, got)
            return f"지운 뒤 다른 곳이 달라짐({n}점)" if n > DIFF_N else None
        except StripError as ex:
            return str(ex)
        except Exception as ex:
            if self.closed:
                return "창을 닫음"
            log.exception("지우기 검사 오류")
            return type(ex).__name__

class Reader(pypdf.PdfReader):
    """개체를 처음부터 훑어 찾을 때(위치 표시가 깨진 문서), 안에 다른 PDF 가 첨부돼 있으면 안 엶 — 첨부의 쪽이 본문 자리에 들어감"""

    def _rebuild_xref_table(self, stream):
        at = stream.tell()
        stream.seek(0)
        n = stream.read().count(b"%PDF-")
        stream.seek(at)
        if n > 1:
            log.info("위치 표시가 깨졌고 안에 다른 PDF 가 들어 있음 → 안 엶")
            raise pypdf.errors.PdfReadError("embedded PDF")
        super()._rebuild_xref_table(stream)


def open_reader(data, password=None):
    """pypdf 로 읽기 (암호가 있으면 풀어서). 암호가 틀리면 pdftools.Locked"""
    import pdfcrypt
    pdfcrypt.install()   # PdfReader 를 만들 때 이미 암호를 풀어 보므로 그 전에
    try:
        r = Reader(io.BytesIO(data), strict=False)
        if "/Root" not in r.trailer:
            raise pypdf.errors.PdfReadError("/Root")
    except pypdf.errors.PdfReadError:
        if b"startxref" not in data[-2048:]:      # 끝이 잘린 문서는 안 엶
            raise
        log.info("PDF 끝의 시작 위치 표시가 깨짐 → 개체를 훑어서 엶")   # 0 을 적어 주면 pypdf 가 처음부터 훑음
        r = Reader(io.BytesIO(data + b"\nstartxref\n0\n%%EOF\n"), strict=False)
        if "/Root" not in r.trailer:   # 목차까지 압축한 문서: 마지막 목차 개체에 적힌 것으로
            at = {off: n for n, off in r.xref.get(0, {}).items() if b"/XRef" in data[off: off + 400]}
            o = r.get_object(at[max(at)]) if at else {}
            if "/Root" not in o or "/Encrypt" in o:
                raise
            r.trailer.update({NameObject(k): dict.__getitem__(o, k) for k in ("/Root", "/Info", "/ID", "/Size") if k in o})
    if r.is_encrypted:
        if not r.decrypt(password or ""):
            raise pdftools.Locked("")
        enc = r._encryption
        if not enc.EncryptMetadata:   # 문서 정보(XMP)만 안 잠근 문서: 풀지 않고 그대로 읽어 둠
            md = r.trailer["/Root"].get("/Metadata", NumberObject(0))
            try:
                r._encryption = None
                md.get_object()
            finally:
                r._encryption = enc
    return r


def on_white(im):
    out = QtGui.QImage(im.size(), QtGui.QImage.Format_RGB32)
    out.fill(Qt.white)
    p = QtGui.QPainter(out)
    p.drawImage(0, 0, im)
    p.end()
    return out


_TH = bytes(1 if v > DIFF_TH else 0 for v in range(256))


def diff_count(a, b):
    """두 그림에서 눈에 띄게 다른 점의 수 (numpy 없이 — 그리기 '차이' 방식)"""
    d = a.convertToFormat(QtGui.QImage.Format_RGB32)
    p = QtGui.QPainter(d)
    p.setCompositionMode(QtGui.QPainter.CompositionMode_Difference)
    p.drawImage(0, 0, b)
    p.end()
    raw = bytes(d.constBits())
    t = [int.from_bytes(raw[i::4].translate(_TH), "big") for i in range(3)]
    return (t[0] | t[1] | t[2]).bit_count()


# ================================================================ 줄 고치기
VISIBLE_MIN = 0.08   # 글자를 빼도 그림이 이보다 적게 바뀌면 보이는 글자는 도형·그림 → 덮어쓰기


def edit_from_line(item, ln):
    """줄 → 고칠 글 개체(글꼴·크기·색·굵게 이어받음). cover=True 면 배경색으로 덮고 새로 씀"""
    live, f = item.src.live, ln.pieces[0]
    bg, ink = live.look(item, ln.quad(), ln.size)
    ch = live.visible_change(item, ln.pieces, ln.size)
    hidden = ch < VISIBLE_MIN
    bad = any(p.path in live.bad.get(item.idx, ()) for p in ln.pieces)
    o = {"kind": "edit", "text": ln.text, "size": round(ln.size, 2), "font": match_font(*f.font), "bold": f.weight >= 600, "italic": f.italic,
         "color": (ink or "#000000") if hidden or f.hidden else f.color, "wrap": None, "removes": [p.path for p in ln.pieces],
         "cover": hidden or bad, "bg": bg, "patch": ln.quad(ln.size * 0.06), "shape": hidden}
    if 0.0 < f.alpha < 0.995 and not hidden and not f.hidden:
        o["alpha"] = f.alpha
    rtl = is_rtl(ln.text)
    if rtl:   # 파일 속 순서와 읽는 순서가 달라 옛 글을 채우면 뒤섞임 → 빈 칸에서 새로
        o["text"] = ""
    asc = layout(o)[3]
    c, s = math.cos(ln.ang), math.sin(ln.ang)
    top = ln.base + asc
    hs = f.hs if abs(f.hs - 1) > 0.02 and 0.2 < f.hs < 5 else 1.0   # 장평
    if rtl:
        o["right"] = (c * hs, s * hs, s, -c, ln.u1 * c - top * s, ln.u1 * s + top * c)
    o["m"] = (c * hs, s * hs, s, -c, ln.u0 * c - top * s, ln.u0 * s + top * c)
    log.info("%d쪽 줄 고르기: 조각 %d개 %d자 %.1fpt 글꼴 %s → %s%s, 지우면 바뀌는 넓이 %.2f%s", item.idx + 1, len(ln.pieces), len(ln.text), ln.size,
             f.font[0], o["font"], " 굵게" if o["bold"] else "", ch, " → 덮어쓰기(보이는 글자가 도형·그림)" if hidden else " → 덮어쓰기(지울 수 없는 글자)" if bad else "")
    return sized(o)


def edit_from_area(item, x1, y1, x2, y2):
    """끌어서 잡은 자리(보이는 좌표) → 배경색으로 덮고 새로 쓸 글 개체. 그 자리의 글자 조각은 지움"""
    b = make_box(item, "cover", x1, y1, x2, y2)
    q = quad(b)
    h = b["h"]
    size = max(5.0, min(96.0, round(h * 0.66, 1)))
    bg, ink = item.src.live.look(item, q, size)
    kill, _, shape, _ = item.src.live.region(item.idx, [bbox(q)])
    ps = sorted(kill, key=repr)
    o = {"kind": "edit", "text": "", "size": size, "font": DEFAULT_FONT, "bold": False, "italic": False, "color": ink or "#000000", "wrap": None,
         "removes": ps, "cover": True, "bg": bg, "patch": q, "area": bbox(q), "shape": shape}
    o["m"] = frame(item, min(x1, x2), min(y1, y2) + (h - layout(dict(o, text="가"))[2]) / 2)
    log.info("%d쪽 자리 잡아 덮어쓰기 %.0fx%.0fpt, 밑의 글자 %d조각", item.idx + 1, b["w"], h, len(ps))
    return sized(o)


# ================================================================ 지우기 (pypdf — 쪽 내용에서 그 글자 명령만)
_SHOW = (b"Tj", b"TJ", b"'", b'"')
_MOVE = (b"Td", b"TD", b"Tm", b"T*", b"BT", b"ET", b"'", b'"')
_OLD_TEXT = ("/ActualText", "/Alt", "/E")


def _has_text(args, op):
    if op == b"TJ":
        return any(isinstance(x, (TextStringObject, ByteStringObject)) and len(x) for x in args[0])
    return len(args[-1]) > 0


def _advance(t, nxt):
    """지운 글자 폭만큼 다음 글자를 옮기는 TJ 숫자 (글자 크기의 1/1000)"""
    (a, b, c, d, e, f, fs), (e2, f2) = t, nxt[4:6]
    sx, sy = math.hypot(a, b), math.hypot(c, d)
    along = ((e2 - e) * a + (f2 - f) * b) / sx if sx else 0.0
    down = ((e2 - e) * c + (f2 - f) * d) / sy if sy else 0.0   # 세로쓰기
    v, s = (along, sx * fs) if abs(along) >= abs(down) else (down, sy * fs)
    return -v / s * 1000 if s else 0.0


def _split_show(args, op, pos, hit, end):
    """글자 쓰기 명령 하나에서 hit 번째 글자들만 빼고 TJ 목록으로. pos = 글자 시작 자리들, end = 다음 명령의 시작 자리(이어질 때만)"""
    arr = list(list.__iter__(args[0])) if op == b"TJ" else [args[-1]]
    parts = [(bytes(x.original_bytes) if isinstance(x, (TextStringObject, ByteStringObject)) else float(x)) for x in arr]
    total = sum(len(x) for x in parts if isinstance(x, bytes))
    if not pos or total % len(pos) or total // len(pos) not in (1, 2):
        raise StripError("글자를 하나씩 나눌 수 없음")
    size = total // len(pos)
    out, i, run = [], 0, None

    def add(b):
        if out and isinstance(out[-1], bytes):
            out[-1] += b
        else:
            out.append(b)
    for x in parts:
        if not isinstance(x, bytes):
            if run is None:
                out.append(x)
            continue
        for k in range(0, len(x), size):
            if i in hit:
                run = i if run is None else run
            else:
                if run is not None:
                    out.append(-(pos[i] - pos[run]))
                    run = None
                add(x[k: k + size])
            i += 1
    if run is not None and end is not None:
        out.append(-(end - pos[run]))
    return ArrayObject([ByteStringObject(x) if isinstance(x, bytes) else FloatObject(round(x, 3)) for x in out])


def _strip_ops(w, ops, res, order, prefix, paths, cuts=None, marks=None, moved=None, key=None):
    """명령 목록에서 paths 글자 빼기. 돌려줌: (새 명령, {새 묶음 이름: 사본}, {새 표시 이름: 사전})
    marks = {꼬리표 목록 번호: 지운 글의 표시 번호들} · moved = {옛 묶음 번호: 사본} 에 채워 넣음. key = 지금 묶음(쪽)의 꼬리표 목록 번호"""
    seq = order.get(prefix, [])
    texts = [s for s in seq if s[0] == "t"]
    forms = [s for s in seq if s[0] == "f"]
    shows = [i for i, (a, op) in enumerate(ops) if op in _SHOW and _has_text(a, op)]
    if len(shows) != len(texts):
        raise StripError(f"글자 명령 수가 다름(파일 {len(shows)}, 그리기 {len(texts)})")
    n = len(prefix)
    whole = {p for p in paths if not is_part(p)}
    part = {p[1]: p[2] for p in paths if is_part(p)}
    at = [p for p in list(whole) + list(part) if p[:n] == prefix]
    kill = {p[n] for p in whole if p[:n] == prefix and len(p) == n + 1}
    some = {p[n]: (p, hit) for p, hit in part.items() if p[:n] == prefix and len(p) == n + 1}
    deep = {p[n] for p in at if len(p) > n + 1}
    put = {}                       # 명령 번호 → 바꿀 명령들
    for j, i in enumerate(shows):
        k = texts[j][1]
        if k not in kill and k not in some:
            continue
        args, op = ops[i]
        new = []
        if op == b'"':
            new += [([args[0]], b"Tw"), ([args[1]], b"Tc")]
        if op in (b"'", b'"'):
            new.append(([], b"T*"))
        adj = None
        if j + 1 < len(shows) and not any(o in _MOVE for _, o in ops[i + 1: shows[j + 1] + 1]):   # 다음 글자가 바로 뒤에 이어짐
            adj = _advance(texts[j][2], texts[j + 1][2])
        if k in some:
            path, hit = some[k]
            new.append(([_split_show(args, op, (cuts or {}).get(path), set(hit), None if adj is None else -adj)], b"TJ"))
        elif adj is not None and abs(adj) > 1e-4:
            new.append(([ArrayObject([FloatObject(round(adj, 4))])], b"TJ"))
        put[i] = new
    copies = {}
    if deep:
        xo = (res or {}).get("/XObject")
        xo = xo.get_object() if xo is not None else {}
        dos = [i for i, (a, op) in enumerate(ops) if op == b"Do" and a[0] in xo and xo[a[0]].get_object().get("/Subtype") == "/Form"]
        if len(dos) != len(forms):
            raise StripError(f"묶음 수가 다름(파일 {len(dos)}, 그리기 {len(forms)})")
        for j, i in enumerate(dos):
            k = forms[j][1]
            if k not in deep:
                continue
            src = xo[ops[i][0][0]].get_object()
            fres = src.get("/Resources")
            fres = fres.get_object() if fres is not None else res
            fops, fcop, fprop = _strip_ops(w, ContentStream(src, w).operations, fres, order, prefix + (k,), paths, cuts, marks, moved, src.get("/StructParents"))
            s = _encode(fops)
            for key, v in src.items():
                if key in ("/Type", "/Subtype", "/BBox", "/Matrix", "/Group", "/OC", "/FormType", "/StructParents"):
                    s[NameObject(key)] = dict.__getitem__(src, key)
            s[NameObject("/Resources")] = _own_resources(fres, fcop, fops, fprop)
            name = f"/QEf{len(w._objects)}"
            copies[name] = w._add_object(s)
            if moved is not None and src.indirect_reference is not None:
                moved[src.indirect_reference.idnum] = copies[name]
            put[i] = [([NameObject(name)], b"Do")]
    props = {}
    if put:   # 지운 글자를 감싼 '실제 글' 표시(/ActualText)에도 옛 글이 남음 → 그 표시만 뺌 (이름으로 붙은 것은 이 쪽만의 사본으로)
        stack = []
        named = (res or {}).get("/Properties")
        named = named.get_object() if named is not None else {}
        for i, (a, op) in enumerate(ops):
            if op in (b"BDC", b"BMC"):
                stack.append(i)
            elif op == b"EMC":
                if stack:
                    stack.pop()
            elif i in put:
                for q in stack:
                    qa, qo = ops[q]
                    if qo != b"BDC":
                        continue
                    by_name = isinstance(qa[1], NameObject)
                    d = named[qa[1]].get_object() if by_name and qa[1] in named else qa[1]
                    if not isinstance(d, DictionaryObject):
                        continue
                    if marks is not None and key is not None and isinstance(d.get("/MCID"), int):
                        marks.setdefault(key, set()).add(int(d["/MCID"]))
                    if q in put or not any(x in d for x in _OLD_TEXT):
                        continue
                    new = DictionaryObject({NameObject(x): dict.__getitem__(d, x) for x in d if x not in _OLD_TEXT})
                    if by_name:
                        name = f"/QEp{q}"
                        props[name], new = new, NameObject(name)
                    put[q] = [([qa[0], new], qo)]
    out = []
    for i, o in enumerate(ops):
        if i in put:
            out += put[i]
        else:
            out.append(o)
    return out, copies, props


def _encode(ops):
    cs = ContentStream(None, None)
    cs.operations = ops
    s = DecodedStreamObject()
    s.set_data(cs.get_data())
    return s.flate_encode()


def _own_resources(res, copies=None, ops=None, props=None):
    """다른 쪽과 나눠 쓰는 자원 목록을 이 쪽만의 사본으로 + 새 묶음·표시 이름. 바꾼 것이 있으면 더 안 쓰는 옛것은 뺌"""
    new = DictionaryObject()
    for k in (res or {}):
        o = res[k]
        new[NameObject(k)] = DictionaryObject({x: dict.__getitem__(o, x) for x in o}) if type(o) is DictionaryObject else dict.__getitem__(res, k)
    if copies:
        xo = new["/XObject"]
        used = {a[0] for a, op in ops if op == b"Do"}
        for k in [k for k in xo if k not in used and xo[k].get("/Subtype") == "/Form"]:
            del xo[k]
        for k, r in copies.items():
            xo[NameObject(k)] = r
    if props:
        pr = new["/Properties"]
        used = {a[1] for a, op in ops if op == b"BDC" and isinstance(a[1], NameObject)}
        for k in [k for k in pr if k not in used]:
            del pr[k]
        for k, d in props.items():
            pr[NameObject(k)] = d
    return new


def own_resources(page):
    """얹기 전에: 이 쪽만의 자원 목록 (같은 목록을 쓰는 다른 쪽에 새 글꼴이 섞이지 않게)"""
    res = page.get("/Resources")
    page[NameObject("/Resources")] = _own_resources(res.get_object() if res is not None else None)


def strip_page(w, page, paths, order, cuts=None):
    """쓰는 쪽(PdfWriter 의 쪽)에서 paths 글자를 진짜로 지움. 안 되면 StripError.
    cuts = {조각 자리: [글자 시작 자리들]} 일부만 지울 조각. 돌려줌: (지운 글이 들어 있던 꼬리표 번호들, {옛 묶음 번호: 사본})"""
    if "/Contents" not in page:
        raise StripError("쪽 내용 없음")
    cs = ContentStream(page["/Contents"].get_object(), w)
    res = page.get("/Resources")
    res = res.get_object() if res is not None else None
    if len(order.get((), [])) == 0:
        raise StripError("글자 없음")
    marks, moved = {}, {}
    ops, copies, props = _strip_ops(w, cs.operations, res, order, (), norm(paths), cuts, marks, moved, page.get("/StructParents"))
    page[NameObject("/Contents")] = w._add_object(_encode(ops))
    page[NameObject("/Resources")] = _own_resources(res, copies, ops, props)
    for k in ("/Thumb", "/PieceInfo"):   # 옛 모습이 들어 있을 수 있는 덤
        if k in page:
            del page[k]
    return marks, moved


def drop_unused(w):
    """아무 데서도 안 쓰는 것(지운 글자가 든 옛 쪽 내용 등)을 파일에서 뺌. 돌려줌: 뺀 개수"""
    seen = set()
    todo = [w.root_object, getattr(w, "_info", None), w._encrypt_entry]
    while todo:
        o = todo.pop()
        if isinstance(o, IndirectObject):
            if o.idnum in seen or o.pdf is not w:
                continue
            seen.add(o.idnum)
            o = o.get_object()
        elif getattr(o, "indirect_reference", None) is not None and o.indirect_reference.pdf is w:
            seen.add(o.indirect_reference.idnum)
        if isinstance(o, DictionaryObject):
            todo += [dict.__getitem__(o, k) for k in o]
        elif isinstance(o, ArrayObject):
            todo += list(list.__iter__(o))
    n = 0
    for i, o in enumerate(w._objects):
        if o is not None and i + 1 not in seen:
            w._objects[i] = None
            n += 1
    return n


# ================================================================ 얹기 (QPdfWriter → pypdf)
def is_part(t):
    """조각의 일부만 지우는 것: ("part", 조각 자리, 글자 번호들)"""
    return t[0] == "part"


def norm(tokens):
    """같은 조각을 여러 번 가리키는 것 합치기 (통째로 지우는 것이 있으면 그것만)"""
    whole, part = {t for t in tokens if not is_part(t)}, {}
    for t in tokens:
        if is_part(t) and t[1] not in whole:
            part[t[1]] = part.get(t[1], set()) | set(t[2])
    return frozenset(whole) | {("part", p, tuple(sorted(v))) for p, v in part.items()}


class Left:
    """가렸는데 파일에 남는 글자 수 (이유별) + 값을 지운 양식 칸 수"""

    def __init__(self):
        self.why, self.fields = {}, 0

    def add(self, kind, n):
        if n:
            self.why[kind] = self.why.get(kind, 0) + n

    def __int__(self):
        return sum(self.why.values())

    def __bool__(self):
        return bool(self.why)

    def __repr__(self):
        return f"{int(self)}{self.why}" + (f" 칸 {self.fields}" if self.fields else "")


def overlay_pdf(pages):
    """[(폭, 높이, 그리기함수(painter))] → PDF 바이트. 그리기함수의 좌표 = 왼쪽 아래 0, 위로 +, 단위 pt"""
    ba = QtCore.QByteArray()
    buf = QtCore.QBuffer(ba)
    buf.open(QtCore.QIODevice.WriteOnly)
    wr = QtGui.QPdfWriter(buf)
    wr.setResolution(1440)
    wr.setCreator("4Dir")
    p = None
    for W, H, fn in pages:
        W, H = max(3, math.ceil(W)), max(3, math.ceil(H))   # 정수 크기 쪽: 반올림으로 자리가 밀리지 않게 (남는 곳은 위·오른쪽)
        ps = QtGui.QPageSize(QtCore.QSizeF(W, H), QtGui.QPageSize.Point, "", QtGui.QPageSize.ExactMatch)
        wr.setPageLayout(QtGui.QPageLayout(ps, QtGui.QPageLayout.Portrait, QtCore.QMarginsF(0, 0, 0, 0), QtGui.QPageLayout.Point))
        if p is None:
            p = QtGui.QPainter()
            if not p.begin(wr):
                raise IOError("QPdfWriter")
        else:
            wr.newPage()
        p.save()
        p.setTransform(QtGui.QTransform(20, 0, 0, -20, 0, H * 20))
        fn(p)
        p.restore()
    if p is not None:
        p.end()
    del wr
    buf.close()
    return bytes(ba)


AUTO = "auto"   # 가리기 상자 색: 배경 그대로 (글자만 지움)


def box_fill(item, i):
    """i 번째 가리기 상자를 칠할 색 (None = 안 칠함). '배경 그대로'는 밑에 지울 글자만 있을 때 안 칠하고,
    그림 속 글자·지울 수 없는 글자·이 창에서 넣은 것이 밑에 있으면 주변 색으로 덮음"""
    o = item.annots[i]
    if o["color"] != AUTO:
        return o["color"]
    live, q = item.src.live, quad(o)
    b = bbox(q)
    kill, _, hidden, text = live.region(item.idx, [b])
    bad = live.bad.get(item.idx, ())
    under = any(a["kind"] not in ("cover", "ink", "hl", "wmark") and overlap(obj_box(a), b) > 0 for a in item.annots[:i]) \
        or any(overlap(r, b) > 0 for r in item.src.annot_rects(item.idx).values())   # 원래 주석·양식 칸
    key = (item.idx, tuple(round(v, 1) for v in b))
    if text.strip() and not hidden and not under and not any(t in bad or (is_part(t) and t[1] in bad) for t in kill) and not live.pictures(item.idx, b):
        ch = live.seen.get(key)
        if ch is None:
            if len(live.seen) > 500:
                live.seen.clear()
            hit = {t[1] if is_part(t) else t for t in kill}
            ps = [p for p in live.pieces(item.idx) if p.path in hit and p.text.strip()]
            ch = live.seen[key] = live.visible_change(item, ps, min(24.0, o["h"])) if ps else 0.0
        if ch >= VISIBLE_MIN:   # 글자를 빼면 정말 안 보이게 되나 (스캔 그림 밑에 깔린 글자는 빼도 그림에 남음)
            return None
    c = live.around.get(key)
    if c is None:
        if len(live.around) > 500:
            live.around.clear()
        c = live.around[key] = live.look(item, q, min(24.0, o["h"]))[0]
    return c


def covers_of(item, after=-1):
    """가리기 상자들 (after 번째보다 나중에 넣은 것만)"""
    return [bbox(quad(o)) for o in item.annots[after + 1:] if o["kind"] == "cover"]


def ink_boxes(o, chars=False):
    """넣은 글의 줄(또는 글자)마다 잉크가 닿는 상자 (PDF 좌표)"""
    fm = QtGui.QFontMetricsF(qfont(o))
    out = []
    for m in (o["places"] if o["kind"] == "wmark" else [o["m"]]):
        for s, x, y in layout(o)[0]:
            if not s.strip():
                continue
            r = fm.tightBoundingRect(s)
            y0, y1 = y + r.top() / SC, y + r.bottom() / SC
            spans = [(x + r.left() / SC, x + r.right() / SC)]
            if chars:
                spans = [(x + fm.horizontalAdvance(s[:i]) / SC, x + fm.horizontalAdvance(s[: i + 1]) / SC) for i, ch in enumerate(s) if not ch.isspace()]
            out += [bbox([apply(m, u, v) for u in (x0, x1) for v in (y0, y1)]) for x0, x1 in spans]
    return out


def obj_box(a):
    """넣은 것이 차지하는 자리 (PDF 좌표, 가로세로 상자)"""
    if a["kind"] in ("line", "arrow", "underline", "strike"):
        x0, y0, x1, y1 = bbox([q for s in a["segs"] for q in s])
        e = a["width"] / 2 + (4 if a["kind"] == "arrow" else 0)
        return x0 - e, y0 - e, x1 + e, y1 + e
    if a["kind"] in ("ink", "hl"):
        x0, y0, x1, y1 = bbox(a["pts"])
        e = a["width"] / 2
        return x0 - e, y0 - e, x1 + e, y1 + e
    if a["kind"] == "wmark":
        return bbox([apply(m, x, y) for m in a["places"] for x, y in ((0, 0), (a["w"], 0), (a["w"], a["h"]), (0, a["h"]))])
    pts = quad(a) + (list(a["patch"]) if a.get("cover") else [])
    x0, y0, x1, y1 = bbox(pts)
    e = a["width"] / 2 if a["kind"] in ("rect", "ellipse") else 0
    return x0 - e, y0 - e, x1 + e, y1 + e


def buried(o, covers):
    """나중에 그린 가리기 상자들에 완전히 덮였나"""
    if not covers or o["kind"] == "cover":
        return False
    if o["kind"] in TEXTY or (o["kind"] == "wmark" and o.get("img") is None):
        return bool(o["text"]) and all(covered(b, covers) >= ALL for b in ink_boxes(o))
    if o["kind"] == "wmark":
        return all(covered(bbox([apply(m, x, y) for x, y in ((0, 0), (o["w"], 0), (o["w"], o["h"]), (0, o["h"]))]), covers) >= ALL for m in o["places"])
    if o["kind"] in ("ink", "hl"):
        e = o["width"] / 2
        return all(any(c[0] <= x - e and x + e <= c[2] and c[1] <= y - e and y + e <= c[3] for c in covers) for x, y in o["pts"])
    if o["kind"] in ("line", "arrow", "underline", "strike"):
        return all(covered(obj_box(dict(o, segs=[s])), covers) >= ALL for s in o["segs"])
    return covered(obj_box(o), covers) >= ALL


def effective(item):
    """저장·화면에 실제로 나오는 것 (펜·형광펜 빼고): 나중에 그린 가리기 상자에 완전히 덮인 것은 빠짐, 지울 수 없던 줄은 덮어쓰기로"""
    bad = item.src.live.bad.get(item.idx, ())
    out = []
    for i, o in enumerate(item.annots):
        if o["kind"] in ("ink", "hl"):
            continue
        covers = covers_of(item, -1 if o["kind"] == "wmark" and o["back"] else i)
        if covers and buried(o, covers):
            if o["kind"] != "edit":
                continue
            o = dict(o, text="")
        if o["kind"] == "edit" and not o["cover"] and any(p in bad for p in o["removes"]):
            o = dict(o, cover=True)
        if o["kind"] == "cover" and o["color"] == AUTO:
            c = box_fill(item, i)
            if c is None:
                continue
            o = dict(o, color=c)
        out.append(o)
    return out


def pens(item):
    """저장·화면에 나오는 펜·형광펜: [(것, 나중에 그려 겹친 가리기 상자들)]"""
    out = []
    for i, a in enumerate(item.annots):
        if a["kind"] in ("ink", "hl"):
            b = obj_box(a)
            cs = [c for c in covers_of(item, i) if c[0] < b[2] and b[0] < c[2] and c[1] < b[3] and b[1] < c[3]]
            if not (cs and buried(a, cs)):
                out.append((a, cs))
    return out


def clip_ops(box, covers):
    """PDF 명령: box 안에서 상자들 자리를 빼고 그리기"""
    x0, y0, x1, y1 = box
    return "\n".join(f"{x0 - 5:.2f} {y0 - 5:.2f} {x1 - x0 + 10:.2f} {y1 - y0 + 10:.2f} re {c[0]:.2f} {c[1]:.2f} {c[2] - c[0]:.2f} {c[3] - c[1]:.2f} re W* n"
                     for c in ((max(q[0], x0 - 4), max(q[1], y0 - 4), min(q[2], x1 + 4), min(q[3], y1 + 4)) for q in covers) if c[0] < c[2] and c[1] < c[3])


def removal(item):
    """이 쪽에서 지울 원래 글자: (묶음 목록, Left = 가렸는데 파일에 남는 것)
    묶음 = 고친 줄마다 하나, 가리기 상자마다 하나. 지울 것 = 조각 자리 또는 ("part", 조각 자리, 글자 번호들)"""
    live, idx = item.src.live, item.idx
    edits = [o for o in item.annots if o["kind"] == "edit"]
    groups = [frozenset(o["removes"]) for o in edits if o["removes"]]
    left, note = set(), Left()
    shapes = sum(1 for o in edits if o.get("shape"))
    for o in edits:
        if o.get("area"):
            left |= live.region(idx, [o["area"]])[1]
    covers = covers_of(item)
    if covers:
        kill, l2, _, _ = live.region(idx, covers)
        left |= l2
        shapes += sum(1 for c in covers if live.region(idx, [c])[2])
        boxes = {p.path: p.box for p in live.pieces(idx)}
        by = [set() for _ in covers]
        for t in kill:
            b = boxes[t[1] if is_part(t) else t]
            by[max(range(len(covers)), key=lambda i: overlap(b, covers[i]))].add(t)
        groups += [frozenset(g) for g in by if g]
    all_ = norm(frozenset().union(*groups))
    bad = live.bad.get(idx, set())
    whole = {t for t in all_ if not is_part(t)} - bad
    cut = {(t[1], i) for t in all_ if is_part(t) and t not in bad for i in t[2]}
    note.add("part", len({x for x in left if x[0] not in whole} - cut))
    note.add("fixed", sum(len(t[2]) if is_part(t) else 1 for t in all_ & bad))
    note.add("shape", shapes)
    for i, o in enumerate(item.annots):   # 이번에 넣은 글의 일부만 덮임
        cs = covers_of(item, i) if o["kind"] in TEXTY and o["text"] else []
        if cs and covered(obj_box(o), cs) > 0 and not buried(o, cs):
            note.add("part", sum(1 for b in ink_boxes(o, chars=True) if covered(b, cs) > TOUCH))
    return groups, note


def has_removal(item):
    return any(o["kind"] == "cover" or (o["kind"] == "edit" and o["removes"]) for o in item.annots)


def killed(item):
    """정말 지울 것 (지울 수 없다고 판정된 것은 빼고)"""
    if not has_removal(item):
        return frozenset()
    return norm(frozenset().union(*removal(item)[0]) - item.src.live.bad.get(item.idx, set()))


def removed_paths(item):
    """통째로 지우는 글자 조각"""
    return frozenset(t for t in killed(item) if not is_part(t))


def covered_fields(item):
    """가리기 상자에 절반 넘게 덮인 양식 칸 이름 (값을 지울 것)"""
    covers = covers_of(item)
    return {f["name"] for f in item.src.fields(item.idx) if covered(f["rect"], covers) >= COVER_PART} if covers else set()


def covered_annots(item, page):
    """가리기 상자에 완전히 덮인 원래 주석·양식 칸과 절반 넘게 덮인 링크(주소가 글로 들어 있음)의 번호 → 파일에서 뺌"""
    covers = covers_of(item)
    an = page.get("/Annots") if covers else None
    out = []
    for i, a in enumerate(an.get_object() if an is not None else []):
        a = a.get_object()
        if not isinstance(a, DictionaryObject) or a.get("/Subtype") == "/Popup" or "/Rect" not in a:
            continue
        if covered(_rect(a), covers) >= (COVER_PART if a.get("/Subtype") == "/Link" else ALL):
            out.append(i)
    return out


def cover_annots(w, page, item):
    """쓰는 쪽에서: 완전히 덮인 주석·칸은 빼고, 일부만 덮인 것은 상자 자리를 잘라 냄 (주석은 쪽 내용보다 위에 그려지기 때문). 돌려줌: ({겉모양을 새로 만들 칸: 값(None = 지움)}, 값을 지우는 칸 이름들, 일부만 덮여 글이 남는 개수)"""
    covers = covers_of(item)
    if not covers or "/Annots" not in page:
        return {}, set(), 0
    names, left, fields = covered_fields(item), 0, form_fields(page)
    _forget_notes(page, item, covers)
    now = {f["name"]: item.src.form.get(f["name"], f["value"]) for f in fields}
    refs = list(list.__iter__(page["/Annots"]))
    gone = set(covered_annots(item, page))
    dead = [refs[j].get_object() for j in gone]
    keep = []
    for j, r in enumerate(refs):
        o = r.get_object()
        if j in gone or (o.get("/Subtype") == "/Popup" and "/Parent" in o and any(o["/Parent"] is d for d in dead)):   # 딸린 쪽지 창도 같이
            o[NameObject("/QEgone")] = NumberObject(1)
            continue
        keep.append(r)
        b = _rect(o) if "/Rect" in o else None
        cs = [c for c in covers if b and overlap(b, c) > 0.001] if o.get("/Subtype") not in ("/Link", "/Popup") else []
        if cs:
            o[NameObject("/QEclip")] = ArrayObject([FloatObject(round(v, 2)) for c in cs for v in c])
        if cs and (o.get("/Subtype") == "/FreeText" or (o.get("/Subtype") == "/Widget" and any(f["obj"] is o and f["name"] not in names and now[f["name"]] not in ("", [], "/Off") for f in fields))):
            left += covered(b, covers) > TOUCH      # 일부만 덮인 글상자·칸의 글은 남음
    page[NameObject("/Annots")] = ArrayObject(keep)
    clear = {n for n in names if now.get(n) not in ("", [], None, "/Off")}
    # 겉모양이 없는 칸은 여는 프로그램이 상자 위에 새로 그림 → 우리가 만들어 넣고 잘라 냄
    vals = {f["name"]: now[f["name"]] for f in fields if "/QEclip" in f["obj"] and not ("/AP" in f["obj"] and "/N" in f["obj"]["/AP"])}
    return {**vals, **{n: None for n in names}}, clear, left


def _flat(s):
    return re.sub(r"\s", "", s).lower()


def _joined(a, b):
    """두 글자가 한 숫자나 한 영어 낱말로 이어지는지 (한글은 조사가 붙으므로 안 봄)"""
    return (a.isdigit() and b.isdigit()) or (a.isascii() and b.isascii() and a.isalpha() and b.isalpha())


def _cut_copy(s, gone):
    """s 에서 지운 글(gone = 빈칸 없이 이어 쓴 글들)과 같은 부분을 뺌 (띄어쓰기·줄바꿈은 달라도 같은 글로 봄)"""
    at = [i for i, ch in enumerate(s) if not ch.isspace()]
    low = [s[i].lower() for i in at]
    dead = set()
    for g in gone:
        if len(g) < 2:
            continue
        t = "".join(x if len(x) == 1 else x[0] for x in low)
        if len(g) <= 3 or g.isdigit():   # 짧은 글·숫자: 더 긴 숫자·영어 낱말의 한 토막이면 다른 글 (2012 속 12)
            for k in (k for k in range(len(t) - len(g) + 1) if t.startswith(g, k)):
                a, b = at[k], at[k + len(g) - 1]
                if not (_joined(s[a - 1: a], s[a]) or _joined(s[b], s[b + 1: b + 2])):
                    dead.update(range(a, b + 1))
            continue
        m = difflib.SequenceMatcher(None, t, g, False)
        for a, _, n in m.get_matching_blocks():
            if n >= min(8, len(g)) or (n >= 3 and n == len(t)):
                dead.update(range(at[a], at[a + n - 1] + 1))
        k = t.find(g)
        while k >= 0:
            dead.update(range(at[k], at[k + len(g) - 1] + 1))
            k = t.find(g, k + len(g))
    return "".join(ch for i, ch in enumerate(s) if i not in dead)


def _forget_notes(page, item, covers):
    """가린 자리에 걸친 형광펜·쪽지 등에 적힌 글 가운데 지운 글과 같은 부분을 뺌 (형광펜은 칠한 글을 그대로 적어 두는 일이 많음). 딸린 쪽지 창·답글도"""
    gone = [_flat(item.src.live.region(item.idx, [c])[3]) for c in covers]
    objs = [a.get_object() for a in list.__iter__(page["/Annots"])]
    hit = [o for o in objs if "/Rect" in o and o.get("/Subtype") not in ("/Popup", "/Widget") and covered(_rect(o), covers) > 0]
    hit += [o for o in objs if not any(o is h for h in hit) and any(k in o and any(o[k] is h for h in hit) for k in ("/Parent", "/IRT"))]
    for o in hit:
        for k in ("/Contents", "/Subj"):
            if k in o and isinstance(o[k], (str, bytes)):
                old = _txt(o[k])
                new = _cut_copy(old, gone)
                if new != old:
                    o[NameObject(k)] = TextStringObject(new)
                    o.pop("/RC", None)      # 꾸민 글 사본
                    log.info("가린 글과 같은 쪽지 글 %d자 뺌", len(old) - len(new))
        if "/RC" in o:
            rc = o["/RC"]
            old = html.unescape(re.sub(r"<[^>]*>", "", _txt(rc.get_data() if hasattr(rc, "get_data") else rc)))
            if _cut_copy(old, gone) != old:
                del o["/RC"]


def _clip_ap(w, o):
    """주석의 겉모양에서 가린 자리를 잘라 낸 사본으로"""
    v = [float(x) for x in o.pop("/QEclip")]
    covers = [tuple(v[i: i + 4]) for i in range(0, len(v), 4)]
    ap = o["/AP"]["/N"] if "/AP" in o and "/N" in o["/AP"] else None
    if ap is None:
        return
    rect = _rect(o)

    def wrap(ref):
        f = ref.get_object()
        if not hasattr(f, "get_data"):
            return ref
        bb = [float(x) for x in f.get("/BBox", (0, 0, 1, 1))]
        m = tuple(float(x) for x in f.get("/Matrix", (1, 0, 0, 1, 0, 0)))
        x0, y0, x1, y1 = bbox([apply(m, x, y) for x in (bb[0], bb[2]) for y in (bb[1], bb[3])])
        sx, sy = (rect[2] - rect[0]) / ((x1 - x0) or 1), (rect[3] - rect[1]) / ((y1 - y0) or 1)
        s = DecodedStreamObject()
        s.set_data(f"q {clip_ops(rect, covers)}\n{sx:.6f} 0 0 {sy:.6f} {rect[0] - x0 * sx:.4f} {rect[1] - y0 * sy:.4f} cm /X0 Do Q".encode())
        s.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"), NameObject("/BBox"): ArrayObject([FloatObject(round(x, 3)) for x in rect]),
                  NameObject("/Resources"): DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/X0"): ref if isinstance(ref, IndirectObject) else w._add_object(ref)})})})
        return w._add_object(s)
    new = DictionaryObject({NameObject(k): dict.__getitem__(o["/AP"], k) for k in o["/AP"]})
    if hasattr(ap, "get_data"):
        new[NameObject("/N")] = wrap(dict.__getitem__(o["/AP"], "/N"))
    else:
        new[NameObject("/N")] = DictionaryObject({NameObject(k): wrap(dict.__getitem__(ap, k)) for k in ap})
    o[NameObject("/AP")] = new


def prune_fields(w):
    """가려서 뺀 칸을 문서의 칸 목록에서도 빼고, 일부만 가린 주석의 겉모양을 잘라 냄 (값을 넣은 다음에)"""
    for o in list(w._objects):
        if isinstance(o, DictionaryObject) and "/QEclip" in o:
            _clip_ap(w, o)

    def alive(r, depth=0):
        o = r.get_object()
        if not isinstance(o, DictionaryObject) or depth > 32:
            return True
        if "/QEgone" in o:
            return False
        if isinstance(o.get("/Kids"), ArrayObject):
            old = list(list.__iter__(o["/Kids"]))
            kids = [k for k in old if alive(k, depth + 1)]
            if not kids and old:
                return False
            if len(kids) != len(old):
                o[NameObject("/Kids")] = ArrayObject(kids)
        return True
    af = w._root_object.get("/AcroForm")
    af = af.get_object() if af is not None else None
    if isinstance(af, DictionaryObject):
        for k in ("/Fields", "/CO"):
            if isinstance(af.get(k), ArrayObject):
                af[NameObject(k)] = ArrayObject([r for r in list.__iter__(af[k]) if alive(r)])


def still_named(w, item):
    """가리기 상자로 지운 글이 책갈피 이름·문서 정보(옛 방식 Info 와 새 방식 XMP)에 그대로 있나"""
    covers = covers_of(item)
    if not covers:
        return False
    flat = _flat
    gone = [flat(item.src.live.region(item.idx, [c])[3]) for c in covers]
    info = w._info or {}
    names = [flat(_txt(o["/Title"])) for o in w._objects if isinstance(o, DictionaryObject) and "/Title" in o and "/Parent" in o and "/Kids" not in o]
    names += [flat(_txt(info[k])) for k in ("/Title", "/Subject", "/Author", "/Keywords") if k in info]
    names += [flat(x) for x in _xmp_names(w)]
    return any(g and n and ((len(g) >= 2 and g in n) or (len(n) >= 3 and n in g)) for g in gone for n in names)


def _xmp_names(w):
    """문서 정보(XMP)에 적힌 제목·설명·지은이·찾을 말"""
    md = w._root_object.get("/Metadata")
    md = md.get_object() if md is not None else None
    if not hasattr(md, "get_data"):
        return []
    b = md.get_data()
    s = b.decode("utf-16" if b[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-16-be" if b[:1] == b"\0" else "utf-16-le" if b[1:2] == b"\0" else "utf-8", "replace")
    tag = r"(?:dc:(?:title|description|subject|creator)|pdf:Keywords|photoshop:Headline)"
    out = []
    for m in re.finditer(rf"<({tag})\b[^>]*>(.*?)</\1\s*>", s, re.S):
        out += re.split(r"<[^>]*>", m.group(2))
    out += [m.group(2) for m in re.finditer(rf"\b{tag}\s*=\s*([\"'])(.*?)\1", s, re.S)]
    return [html.unescape(x) for x in out if x.strip()]


def _rect(a):
    r = [float(v) for v in a["/Rect"]]
    return min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3])


# ================================================================ 양식 (AcroForm)
def _inh(o, key):
    """칸 → 윗칸으로 올라가며 값 찾기"""
    n = 0
    while o is not None and n < 32:
        if key in o:
            return o[key]
        o = o["/Parent"] if "/Parent" in o else None
        n += 1
    return None


def _txt(v):
    if v is None:
        return ""
    return bytes(v).decode("latin-1") if isinstance(v, (bytes, ByteStringObject)) else str(v)


def _mkcolor(a):
    """칸 바탕·테두리 색 배열 → QColor"""
    try:
        return _color_of([float(v) for v in a])
    except (TypeError, ValueError):
        return None


def _color_of(v):
    v = [max(0.0, min(1.0, x)) for x in v]
    if len(v) == 1:
        return QtGui.QColor.fromRgbF(v[0], v[0], v[0])
    if len(v) == 3:
        return QtGui.QColor.fromRgbF(*v)
    if len(v) == 4:
        return QtGui.QColor.fromCmykF(*v).toRgb()
    return None


def _da_color(da):
    for n, op in ((3, "rg"), (4, "k"), (1, "g")):
        m = re.search(r"((?:[\d.]+\s+){%d})%s(?![a-zA-Z])" % (n, op), da)
        if m:
            return _color_of([float(x) for x in m.group(1).split()]).name()
    return "#000000"


def _on_state(a):
    try:
        for k in a["/AP"]["/N"]:
            if k != "/Off":
                return str(k)
    except Exception:
        pass
    v = a.get("/AS")
    return str(v) if v not in (None, "/Off") else "/Yes"


def _has_state_ap(a, st):
    try:
        return bool(a["/AP"]["/N"][st].get_data().strip())
    except Exception:
        return False


def form_fields(page):
    """쪽의 양식 칸들 (누름 단추·서명 칸 빼고). 읽는 쪽·쓰는 쪽 모두에 씀"""
    out = []
    an = page.get("/Annots")
    for i, ref in enumerate(an.get_object() if an is not None else []):
        a = ref.get_object()
        if not isinstance(a, DictionaryObject) or a.get("/Subtype") != "/Widget" or "/Rect" not in a:
            continue
        ft, ff = _inh(a, "/FT"), int(_inh(a, "/Ff") or 0)
        kind = {"/Tx": "text", "/Ch": "combo" if ff & (1 << 17) else "list"}.get(ft)
        if ft == "/Btn":
            kind = None if ff & (1 << 16) else "radio" if ff & (1 << 15) else "check"
        if kind is None:
            continue
        names, o, field, n = [], a, a, 0
        while o is not None and n < 32:
            if "/T" in o:
                names.append(_txt(o["/T"]))
                if len(names) == 1:
                    field = o
            o = o["/Parent"] if "/Parent" in o else None
            n += 1
        mk = a["/MK"] if "/MK" in a else {}
        f = {"i": i, "name": ".".join(reversed(names)), "kind": kind, "rect": _rect(a), "ff": ff, "readonly": bool(ff & 1),
             "rot": int(mk.get("/R", 0) or 0) % 360, "obj": a, "field": field, "bg": _mkcolor(mk["/BG"]) if "/BG" in mk else None,
             "bc": _mkcolor(mk["/BC"]) if "/BC" in mk else None, "q": int(_inh(a, "/Q") or 0), "max": int(_inh(a, "/MaxLen") or 0)}
        f["bw"] = float((a["/BS"].get("/W", 1) if "/BS" in a else 1) or 0) if f["bc"] else 0.0
        da = _txt(_inh(a, "/DA"))
        m = re.search(r"([\d.]+)\s+Tf", da)
        f["size"], f["color"] = float(m.group(1)) if m else 0.0, _da_color(da)
        v = _inh(a, "/V")
        if kind in ("check", "radio"):
            f["on"] = _on_state(a)
            f["value"] = _txt(v if v is not None else a.get("/AS", "/Off") if kind == "check" else "/Off")
        elif kind in ("combo", "list"):
            f["opts"] = []
            for x in (_inh(a, "/Opt") or []):
                x = x.get_object()
                f["opts"].append((_txt(x[0]), _txt(x[1])) if isinstance(x, ArrayObject) and len(x) >= 2 else (_txt(x), _txt(x)))
            f["value"] = [_txt(x) for x in v] if isinstance(v, ArrayObject) else ([_txt(v)] if v not in (None, "") else [])
        else:
            f["value"] = _txt(v.get_data() if hasattr(v, "get_data") else v).replace("\r\n", "\n").replace("\r", "\n")
        out.append(f)
    return out


def form_state(reader):
    """(채울 칸이 있는 문서인가, XFA 전용이라 못 채우는가)"""
    try:
        af = reader.trailer["/Root"]["/AcroForm"]
        n = len(af.get("/Fields", ArrayObject()).get_object())
        return n > 0, n == 0 and "/XFA" in af
    except Exception:
        return False, False


def field_frame(f):
    """칸 → (자기 좌표 변환, 폭, 높이). 자기 좌표는 칸 글이 똑바로 보이는 방향"""
    x0, y0, x1, y1 = f["rect"]
    w, h = x1 - x0, y1 - y0
    if f["rot"] == 90:
        return (0, 1, 1, 0, x0, y0), h, w
    if f["rot"] == 180:
        return (-1, 0, 0, 1, x1, y0), w, h
    if f["rot"] == 270:
        return (0, -1, -1, 0, x1, y1), h, w
    return (1, 0, 0, -1, x0, y1), w, h


def field_own_ap(f):
    """체크·동그라미 칸에 문서가 준 모양이 있으면 True (그 모양을 그대로 씀)"""
    return f["kind"] in ("check", "radio") and _has_state_ap(f["obj"], f["on"])


def is_multi(f):
    return f["kind"] == "text" and bool(f["ff"] & (1 << 12))


def field_font_size(f, text, w, h):
    if f["size"] > 0:
        return f["size"]
    pad = 2 + f["bw"]
    if is_multi(f):
        s = 12.0
        while s > 4 and layout({"text": text, "size": s, "wrap": w - pad * 2})[2] > h - pad:
            s -= 0.5
        return s
    s = max(4.0, min(12.0, (h - 2) * 0.72))
    tw = layout({"text": text or " ", "size": s})[1]
    return max(3.0, s * min(1.0, (w - pad * 2) / tw)) if tw > 0 else s


def show_value(f, value):
    """칸에 보일 글 (목록은 보이는 이름, 암호 칸은 별표)"""
    if f["kind"] == "combo":
        v = value[0] if value else ""
        return next((d for e, d in f["opts"] if e == v), v)
    return "*" * len(value) if f["ff"] & (1 << 13) else value


def paint_field(p, f, value):
    """칸의 겉모양 (p 좌표 = 자기 좌표, 왼쪽 위 0). 화면과 저장이 같은 함수"""
    _, w, h = field_frame(f)

    def put(o, x, y):
        p.save()
        p.translate(x, y)
        _paint_text(p, o)
        p.restore()
    p.save()
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    r = QtCore.QRectF(0, 0, w, h)
    if f["kind"] == "radio":
        d = min(w, h) - 1
        e = QtCore.QRectF((w - d) / 2, (h - d) / 2, d, d)
        p.setPen(QtGui.QPen(f["bc"], max(0.5, f["bw"])) if f["bc"] else Qt.NoPen)
        p.setBrush(f["bg"] if f["bg"] else Qt.NoBrush)
        p.drawEllipse(e)
        if value == f["on"]:
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(f["color"]))
            p.drawEllipse(e.adjusted(d * 0.25, d * 0.25, -d * 0.25, -d * 0.25))
        p.restore()
        return
    if f["bg"]:
        p.fillRect(r, f["bg"])
    if f["bw"] > 0:
        p.setPen(QtGui.QPen(f["bc"], f["bw"], Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
        p.setBrush(Qt.NoBrush)
        b = f["bw"] / 2
        p.drawRect(r.adjusted(b, b, -b, -b))
    p.setClipRect(r.adjusted(f["bw"], f["bw"], -f["bw"], -f["bw"]))
    pad = 2 + f["bw"]
    col = f["color"]
    if f["kind"] == "check":
        if value == f["on"]:
            p.setPen(QtGui.QPen(QtGui.QColor(col), max(1.0, min(w, h) * 0.12), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline([QtCore.QPointF(w * 0.22, h * 0.52), QtCore.QPointF(w * 0.43, h * 0.74), QtCore.QPointF(w * 0.78, h * 0.26)])
    elif f["kind"] == "list":
        y = f["bw"] + 1
        for ex, disp in f["opts"]:
            o = {"text": disp, "size": f["size"] or 10.0, "color": col}
            lh = layout(o)[2]
            if y > h:
                break
            if ex in value or disp in value:
                p.fillRect(QtCore.QRectF(f["bw"], y, w - 2 * f["bw"], lh), QtGui.QColor("#99c1da"))
            put(o, pad, y)
            y += lh
    else:
        text = show_value(f, value)
        multi = is_multi(f)
        if not multi:
            text = text.replace("\n", " ")
        s = field_font_size(f, text, w, h)
        if f["kind"] == "text" and f["ff"] & (1 << 24) and f["max"]:   # 한 칸에 한 글자
            cw = w / f["max"]
            cells = [(ch, cw * i, cw) for i, ch in enumerate(text[: f["max"]])]
            for ch, x, cw in cells:
                o = {"text": ch, "size": s, "color": col}
                _, tw, th, _ = layout(o)
                put(o, x + (cw - tw) / 2, (h - th) / 2)
        else:
            lines, _, th, asc = layout({"text": text, "size": s, "wrap": w - pad * 2 if multi else None})
            y = pad if multi else (h - th) / 2
            for ln, _, yb in lines:
                o = {"text": ln, "size": s, "color": col}
                lw = layout(o)[1]
                put(o, pad if f["q"] == 0 else w - pad - lw if f["q"] == 2 else (w - lw) / 2, y + yb - asc)
    p.restore()


def apply_forms(w, jobs):
    """jobs = [(쓰는 쪽, {칸 이름: 값})]. 값과 겉모양(AP)을 넣음. 돌려줌: 바꾼 칸 수"""
    todo, n = [], 0
    for page, vals in jobs:
        for f in (form_fields(page) if vals else []):
            if f["name"] not in vals:
                continue
            v, a, fld = vals[f["name"]], f["obj"], f["field"]
            n += 1
            if v is None:   # 가리기 상자로 가린 칸 → 값 지우기
                v = "/Off" if f["kind"] in ("check", "radio") else [] if f["kind"] in ("combo", "list") else ""
                for o in (a, fld):
                    o.pop("/DV", None)
            if f["kind"] in ("check", "radio"):
                fld[NameObject("/V")] = NameObject(v)
                a[NameObject("/AS")] = NameObject(v if v == f["on"] else "/Off")
                if not field_own_ap(f):
                    todo += [(f, f["on"], f["on"]), (f, "/Off", "/Off")]
                continue
            if f["kind"] == "text":
                fld[NameObject("/V")] = TextStringObject(v)
            else:
                fld[NameObject("/V")] = TextStringObject(v[0] if v else "") if len(v) < 2 else ArrayObject([TextStringObject(x) for x in v])
                idx = [i for i, (e, d) in enumerate(f["opts"]) if e in v or d in v]
                fld.pop("/I", None)
                if idx and f["kind"] == "list":
                    fld[NameObject("/I")] = ArrayObject([NumberObject(i) for i in idx])
            fld.pop("/RV", None)   # 꾸민 글 사본은 옛 값이라 뺌
            todo.append((f, v, None))
    if not todo:
        return n

    def job(f, v):
        _, fw, fh = field_frame(f)

        def fn(p):
            p.setTransform(QtGui.QTransform(1, 0, 0, -1, 0, fh), True)
            paint_field(p, f, v)
        return fw, fh, fn
    ov = pypdf.PdfReader(io.BytesIO(overlay_pdf([job(f, v) for f, v, _ in todo])))
    for (f, v, st), op in zip(todo, ov.pages):
        _, fw, fh = field_frame(f)
        s = DecodedStreamObject()
        s.set_data(op.get_contents().get_data())
        s = s.flate_encode()
        mat = {90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}.get(f["rot"], (1, 0, 0, 1))
        s.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
                  NameObject("/BBox"): ArrayObject([FloatObject(round(x, 3)) for x in (0, 0, fw, fh)]),
                  NameObject("/Matrix"): ArrayObject([NumberObject(x) for x in mat + (0, 0)]),
                  NameObject("/Resources"): op["/Resources"].clone(w)})
        ref, a = w._add_object(s), f["obj"]
        if st is None:
            a[NameObject("/AP")] = DictionaryObject({NameObject("/N"): ref})
        else:
            try:
                nn = DictionaryObject({k: dict.__getitem__(a["/AP"]["/N"], k) for k in a["/AP"]["/N"]})
            except Exception:
                nn = DictionaryObject()
            nn[NameObject(st)] = ref
            a[NameObject("/AP")] = DictionaryObject({NameObject("/N"): nn})
    return n


