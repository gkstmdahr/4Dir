# -*- coding: utf-8 -*-
"""화면 캡처 (CAPTURE_VER 1.0.0, 4Dir 0.9.173 빌드 1 — 12/8 사용자 'ShareX 처럼 스크롤 캡처를 우리툴에 통합, ★ 범위로')

참고한 공개 프로젝트(동작 방식만, 코드 복사 없음 — ShareX 는 GPL): ShareX 영역 캡처(창 자동 잡기·돋보기)·스크롤 캡처·화면에 띄워 두기(Pin to screen).

기능
- 영역: 키를 누른 순간 모든 모니터를 얼려 찍고(grabWindow) 그 위에 어두운 막(Overlay). 끌면 영역, 끌지 않고 누르면 마우스 밑 창,
  F = 모든 모니터 전체, M = 이 모니터, Esc·우클릭 = 취소. 돋보기(8배)·좌표·색 표시.
- 마지막 영역 다시: 막 없이 같은 물리 좌표를 바로 찍음.
- 스크롤: 고른 영역을 자동으로 스크롤(1순위 PostMessage WM_MOUSEWHEEL → 안 움직이면 SendInput 휠, 커서는 끝나면 되돌림)
  → 화면이 멈출 때까지 기다려 찍고 → 줄(가로 한 줄) 지문으로 앞 장과 겹친 만큼 찾아 아래만 이어 붙임.
  위·아래 고정 줄(웹페이지 고정 머리줄·바닥줄)은 같은 자리에서 안 바뀌는 줄로 찾아 한 번만 넣음. 스크롤 막대 자리(오른쪽)는 지문에서 뺌.
  끝: 더 안 움직임 · 최대 길이 · [멈춤]/Esc. 진행 창은 캡처에 안 찍힘(WDA_EXCLUDEFROMCAPTURE).
- 화면 색 찍기: 누른 곳 색 '#RRGGBB' 클립보드.
- 화면에 띄워 두기: 고른 영역을 항상 위 작은 창으로 (끌어 옮기기·휠 크기·Ctrl+휠 투명도·두 번 누르기/Esc 닫기·우클릭 메뉴).
결과 처리(저장·클립보드·그리기 창)는 main 이 넘긴 deliver(QImage, 종류) 가 함.
다른 프로그램은 창 목록·창 위치·창 제목만 읽음(EnumWindows·DWM), 스레드·메모리는 안 건드림.
쓸 때 처음 불러옴(import) → 안 쓰면 메모리 0. 찍는 동안의 그림은 끝나면 놓음.
로그: bin\\log\\4Dir.log [QE.capture]
"""
import ctypes
import ctypes.wintypes as wt
import logging
import time
from collections import Counter

from i18n import T
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

CAPTURE_VER = "1.1.4"   # 1.1.4: 일부만 계속 바뀌는 화면(네이버 증시 칸)도 멈춘 것으로 봄 · 직접 스크롤은 0.3초만 기다림 (12/8 실사용 900줄 건너뜀) · 1.1.3: 클립보드 그림 띄우기에 복사한 그림 파일도 · 1.1.2: 띄운 그림 두꺼운 테두리·✕ 닫기·테두리 끌어 크기·질문 창 뜨면 숨김(12/8 멈춤) · 1.1.1: 안 움직이는 세로 띠(덮은 창·틀) 빼고 비교 · 1.1.0: 못 찾으면 올렸다 작게 다시 · 실패 그림 저장 · 사용자 휠 → 직접 스크롤 (12/8 실사용)
log = logging.getLogger("QE.capture")
CFG = {"cursor": False}          # main 이 설정값을 넣음
LAST = {"rect": None}            # 마지막 영역 (물리 좌표 x, y, w, h)
PINS = []
_GRAVE = []                      # deleteLater 한 객체 — 자기 이벤트 처리 중에 파이썬 참조가 먼저 사라져 C++ 가 바로 지워지지 않게 (지워지면 뺌)


def _bury(obj):
    """obj.deleteLater() + 실제로 지워질 때까지 참조 유지"""
    _GRAVE.append(obj)
    obj.destroyed.connect(lambda *_: _GRAVE.remove(obj) if obj in _GRAVE else None)
    obj.deleteLater()


_ACTIVE = {"s": None}            # 지금 진행 중인 캡처 (겹쳐 시작 안 함)

_u = ctypes.windll.user32
_dwm = ctypes.windll.dwmapi
_u.WindowFromPoint.restype = wt.HWND
_u.WindowFromPoint.argtypes = [wt.POINT]
_u.GetAncestor.restype = wt.HWND
_u.GetAncestor.argtypes = [wt.HWND, ctypes.c_uint]
_u.PostMessageW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
_u.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
WM_MOUSEWHEEL = 0x020A
MAX_H = 40000      # 스크롤 캡처 최대 높이(장치 화소) — 넘으면 거기서 끝 (메모리 약 300MB 아래)
MAX_FRAMES = 300
MAX_BYTES = 200 * 1024 * 1024   # 이어 붙인 그림 최대 크기 (폭 3840 이면 높이 약 13600 줄)


# ---------------------------------------------------------------- 좌표 (Qt 6: 모니터 왼쪽 위는 물리 좌표 그대로, 크기는 배율로 나눈 값)
def _origin(scr):
    return scr.geometry().topLeft()


def phys_to_local(scr, x, y):
    o, d = _origin(scr), scr.devicePixelRatio()
    return QtCore.QPointF((x - o.x()) / d, (y - o.y()) / d)


def local_to_phys(scr, p):
    o, d = _origin(scr), scr.devicePixelRatio()
    return int(round(o.x() + p.x() * d)), int(round(o.y() + p.y() * d))


def screen_at_phys(x, y):
    for s in QtGui.QGuiApplication.screens():
        o, d = _origin(s), s.devicePixelRatio()
        g = s.geometry()
        if o.x() <= x < o.x() + g.width() * d and o.y() <= y < o.y() + g.height() * d:
            return s
    return QtGui.QGuiApplication.primaryScreen()


def grab(scr):
    """모니터 하나 전체 (장치 화소 그대로)"""
    return scr.grabWindow(0)


# ---------------------------------------------------------------- 창 목록 (마우스 밑 창 잡기)
def _windows():
    """보이는 최상위 창 (위에 있는 것부터) → [(hwnd, 제목, (x, y, w, h) 물리)]"""
    out = []
    own = {int(w.winId()) for w in QtWidgets.QApplication.topLevelWidgets() if w.isVisible() and isinstance(w, Overlay)}

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(h, _):
        try:
            if not _u.IsWindowVisible(h) or _u.IsIconic(h) or int(h or 0) in own:
                return True
            ex = _u.GetWindowLongW(h, -20)   # GWL_EXSTYLE
            if ex & 0x20:                    # WS_EX_TRANSPARENT (클릭이 통과하는 덮개 창)
                return True
            if ex & 0x80000:                 # WS_EX_LAYERED 인데 완전 투명
                a, fl = ctypes.c_ubyte(255), wt.DWORD(0)
                if _u.GetLayeredWindowAttributes(h, None, ctypes.byref(a), ctypes.byref(fl)) and (fl.value & 2) and a.value == 0:
                    return True
            cl = ctypes.c_int(0)
            if _dwm.DwmGetWindowAttribute(h, 14, ctypes.byref(cl), 4) == 0 and cl.value:   # DWMWA_CLOAKED (숨은 UWP 창)
                return True
            r = wt.RECT()
            if _dwm.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:   # DWMWA_EXTENDED_FRAME_BOUNDS (그림자 뺀 실제 테두리)
                _u.GetWindowRect(h, ctypes.byref(r))
            w, hh = r.right - r.left, r.bottom - r.top
            if w < 20 or hh < 20:
                return True
            buf = ctypes.create_unicode_buffer(200)
            _u.GetWindowTextW(h, buf, 200)
            out.append((int(h), buf.value, (r.left, r.top, w, hh)))
        except Exception:
            pass
        return True
    _u.EnumWindows(cb, 0)
    return out


# ---------------------------------------------------------------- 마우스 커서 (설정 '커서 같이 찍기')
class _CI(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hCursor", wt.HANDLE), ("pt", wt.POINT)]


class _II(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD), ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


def cursor_shot():
    """(QImage, 물리 x, 물리 y) — 커서 그림의 왼쪽 위. 실패하면 None"""
    try:
        ci = _CI()
        ci.cbSize = ctypes.sizeof(ci)
        if not _u.GetCursorInfo(ctypes.byref(ci)) or not (ci.flags & 1) or not ci.hCursor:
            return None
        ii = _II()
        _u.GetIconInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_II)]
        if not _u.GetIconInfo(ci.hCursor, ctypes.byref(ii)):
            return None
        for b in (ii.hbmMask, ii.hbmColor):
            if b:
                ctypes.windll.gdi32.DeleteObject(b)
        img = QtGui.QImage.fromHICON(int(ci.hCursor))
        if img.isNull():
            return None
        return img, ci.pt.x - ii.xHotspot, ci.pt.y - ii.yHotspot
    except Exception:
        log.exception("커서 그림 실패")
        return None


def _draw_cursor(img, cur, ox, oy):
    """img(장치 화소, 물리 좌표 ox, oy 에서 시작) 위에 커서"""
    if not cur:
        return
    ci, cx, cy = cur
    if ox <= cx < ox + img.width() and oy <= cy < oy + img.height():
        p = QtGui.QPainter(img)
        p.drawImage(cx - ox, cy - oy, ci)
        p.end()


# ---------------------------------------------------------------- 시작
def busy():
    return _ACTIVE["s"] is not None


def start(mode, deliver, notice=None, on_cancel=None):
    """mode: region · scroll · color · pin. deliver(QImage, 종류) / notice(글자) / on_cancel() = Esc 등으로 취소 (4Dir 0.9.178 빌드 2 편집 창 새 캡처)"""
    if busy():
        log.info("캡처 %s 무시 — 이미 진행 중 (%s)", mode, _ACTIVE["s"].mode)
        return False
    t0 = time.perf_counter()
    try:
        s = _Session(mode, deliver, notice or (lambda t: None))
        s.on_cancel = on_cancel
        _ACTIVE["s"] = s
        s.open()
    except Exception:
        log.exception("캡처 %s 시작 실패", mode)
        if _ACTIVE["s"] is not None and hasattr(_ACTIVE["s"], "close"):
            _ACTIVE["s"].close()
        _ACTIVE["s"] = None
        return False
    log.info("캡처 %s 시작 (모니터 %d개 얼림 · 창 %d개 · %.0fms)", mode, len(s.shots), len(s.wins), (time.perf_counter() - t0) * 1000)
    return True


def capture_last(deliver, notice=None):
    r = LAST["rect"]
    if not r:
        (notice or (lambda t: None))(T("아직 찍은 영역이 없습니다"))
        log.info("마지막 영역 없음")
        return False
    x, y, w, h = r
    scr = screen_at_phys(x, y)
    pm = grab(scr)
    o, d = _origin(scr), pm.devicePixelRatio()
    img = pm.copy(QtCore.QRect(x - o.x(), y - o.y(), w, h)).toImage()
    img.setDevicePixelRatio(1)
    if CFG["cursor"]:
        _draw_cursor(img, cursor_shot(), x, y)
    log.info("마지막 영역 다시 %s (모니터 %s 배율 %.2f) → %dx%d", r, scr.name(), d, img.width(), img.height())
    deliver(img, "last")
    return True


class _Session:
    def __init__(self, mode, deliver, notice):
        self.mode, self.deliver, self.notice = mode, deliver, notice
        self.cursor = cursor_shot() if CFG["cursor"] else None
        self.shots = [(s, grab(s)) for s in QtGui.QGuiApplication.screens()]   # 막을 띄우기 전에 먼저 얼림
        self.wins = _windows() if mode in ("region", "pin", "scroll") else []
        self.overlays = []

    def open(self):
        for scr, pm in self.shots:
            ov = Overlay(self, scr, pm)
            self.overlays.append(ov)
            ov.show()
        cur = QtGui.QCursor.pos()
        for ov in self.overlays:   # 커서가 있는 모니터 막이 키를 받게
            if ov.geometry().contains(cur):
                ov.activateWindow()
                ov.raise_()
                ov.setFocus()

    def close(self):
        ovs, self.overlays = self.overlays, []
        for ov in ovs:
            ov.closing = True
            ov.hide()
            _bury(ov)
        if _ACTIVE["s"] is self:
            _ACTIVE["s"] = None

    def cancel(self, why):
        log.info("캡처 %s 취소 (%s)", self.mode, why)
        self.close()
        self.shots = []
        cb, self.on_cancel = getattr(self, "on_cancel", None), None
        if cb is not None:
            cb()

    def pick_color(self, ov, lp):
        c = ov.color_at(lp)
        txt = c.name().upper()
        QtWidgets.QApplication.clipboard().setText(txt)
        log.info("화면 색 %s rgb(%d, %d, %d)", txt, c.red(), c.green(), c.blue())
        self.close()
        self.shots = []
        self.notice(T("색 코드를 복사했습니다: {0}  (rgb {1}, {2}, {3})").format(txt, c.red(), c.green(), c.blue()))

    def finish(self, ov, lrect, how):
        """ov 모니터의 지역 좌표 사각형(논리) → 물리·장치 화소로 잘라 넘김"""
        scr, pm = ov.scr, ov.pm
        d = pm.devicePixelRatio()
        dev = QtCore.QRect(int(round(lrect.x() * d)), int(round(lrect.y() * d)), int(round(lrect.width() * d)), int(round(lrect.height() * d)))
        dev = dev.intersected(QtCore.QRect(0, 0, pm.width(), pm.height()))
        if dev.width() < 2 or dev.height() < 2:
            return self.cancel("영역이 너무 작음")
        o = _origin(scr)
        px, py = o.x() + dev.x(), o.y() + dev.y()   # 다른 모니터로 끌어 나가도 잘린 뒤 자리 기준
        LAST["rect"] = (px, py, dev.width(), dev.height())
        log.info("캡처 %s 영역 %s: 지역 %s → 장치 %s · 물리 %s (모니터 %s 배율 %.2f)", self.mode, how,
                 (round(lrect.x()), round(lrect.y()), round(lrect.width()), round(lrect.height())),
                 (dev.x(), dev.y(), dev.width(), dev.height()), LAST["rect"], scr.name(), d)
        if self.mode == "scroll":
            self.close()
            self.shots = []
            ScrollJob(scr, dev, LAST["rect"], self.deliver, self.notice).begin()
            return
        img = pm.copy(dev).toImage()
        img.setDevicePixelRatio(1)
        _draw_cursor(img, self.cursor, px, py)
        self.close()
        self.shots = []
        if self.mode == "pin":
            pin_image(img, scr.geometry().topLeft() + QtCore.QPoint(int(dev.x() / d), int(dev.y() / d)), self.deliver)   # 찍은 자리 그대로
            return
        self.deliver(img, "region")

    def finish_all(self):
        """F: 모든 모니터를 물리 좌표대로 한 장"""
        rects = []
        for scr, pm in self.shots:
            o = _origin(scr)
            rects.append((o.x(), o.y(), pm.width(), pm.height(), pm))
        x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
        x1, y1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
        img = QtGui.QImage(x1 - x0, y1 - y0, QtGui.QImage.Format_ARGB32)
        img.fill(0xff000000)
        p = QtGui.QPainter(img)
        for x, y, w, h, pm in rects:
            im = pm.toImage()
            im.setDevicePixelRatio(1)   # 배율 1.5 모니터가 2/3 크기로 그려지지 않게
            p.drawImage(x - x0, y - y0, im)
        p.end()
        LAST["rect"] = None if len(rects) > 1 else (x0, y0, x1 - x0, y1 - y0)
        _draw_cursor(img, self.cursor, x0, y0)
        log.info("캡처 %s 전체 화면 (모니터 %d개) → %dx%d", self.mode, len(rects), img.width(), img.height())
        self.close()
        self.shots = []
        if self.mode == "pin":
            pin_image(img, QtCore.QPoint(0, 0), self.deliver)
        else:
            self.deliver(img, "full")


# ---------------------------------------------------------------- 어두운 막
class Overlay(QtWidgets.QWidget):
    HINT = {"region": "끌어서 영역 · 창을 누르면 그 창 · F 모든 화면 · M 이 모니터 · Esc 취소",
            "pin": "화면에 띄워 둘 곳을 끌어서 고르세요 · 창을 누르면 그 창 · Esc 취소",
            "scroll": "스크롤할 곳(웹페이지 본문·PDF 페이지)만 끌어서 고르세요 · 창을 누르면 그 창 · Esc 취소",
            "color": "누르면 그 색 코드(#RRGGBB)를 복사합니다 · Esc 취소"}

    def __init__(self, sess, scr, pm):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.sess, self.scr, self.pm = sess, scr, pm
        self.img = pm.toImage()
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.closing = False
        self.setGeometry(scr.geometry())
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.p0 = None
        self.sel = None
        self.hover = None
        self.mouse = None
        o = _origin(scr)
        d = pm.devicePixelRatio()
        g = scr.geometry()
        self.wins = []   # 이 모니터에 걸친 창 (지역 좌표 논리 사각형)
        for h, title, (x, y, w, hh) in sess.wins:
            lr = QtCore.QRectF((x - o.x()) / d, (y - o.y()) / d, w / d, hh / d)
            lr = lr.intersected(QtCore.QRectF(0, 0, g.width(), g.height()))
            if lr.width() > 4 and lr.height() > 4:
                self.wins.append((lr, title))

    def color_at(self, lp):
        d = self.pm.devicePixelRatio()
        x = min(max(int(lp.x() * d), 0), self.img.width() - 1)
        y = min(max(int(lp.y() * d), 0), self.img.height() - 1)
        return QtGui.QColor(self.img.pixel(x, y))

    def _win_at(self, lp):
        for r, t in self.wins:
            if r.contains(lp):
                return r
        return None

    def closeEvent(self, e):
        if not self.closing:   # Alt+F4 등 — 진행 중 표시가 남아 다음 캡처가 막히지 않게
            self.sess.cancel("막 창 닫힘")
        super().closeEvent(e)

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            self.sess.cancel("Esc")
        elif k == Qt.Key_F and self.sess.mode in ("region", "pin"):
            self.sess.finish_all()
        elif k == Qt.Key_M and self.sess.mode in ("region", "pin", "scroll"):
            self.sess.finish(self, QtCore.QRectF(self.rect()), "이 모니터")
        else:
            super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            return self.sess.cancel("우클릭")
        if e.button() != Qt.LeftButton:
            return
        lp = e.position()
        if self.sess.mode == "color":
            return self.sess.pick_color(self, lp)
        self.p0 = lp
        self.sel = None

    def mouseMoveEvent(self, e):
        lp = e.position()
        self.mouse = lp
        if self.p0 is not None and (lp - self.p0).manhattanLength() > 3:
            self.sel = QtCore.QRectF(self.p0, lp).normalized()
        elif self.p0 is None and self.sess.mode != "color":
            self.hover = self._win_at(lp)
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or self.p0 is None:
            return
        lp = e.position()
        if self.sel is not None and self.sel.width() >= 3 and self.sel.height() >= 3:
            r = QtCore.QRectF(self.sel.topLeft(), self.sel.bottomRight())
            self.p0 = self.sel = None
            return self.sess.finish(self, r, "끌기")
        self.p0 = self.sel = None
        w = self._win_at(lp)
        if w is not None:
            return self.sess.finish(self, w, "창")
        self.sess.finish(self, QtCore.QRectF(self.rect()), "모니터")

    def leaveEvent(self, e):
        self.mouse = None
        self.update()

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.drawPixmap(self.rect(), self.pm)
        r = self.sel if self.sel is not None else self.hover
        veil = QtGui.QColor(0, 0, 0, 110)
        if r is not None and self.sess.mode != "color":
            path = QtGui.QPainterPath()
            path.addRect(QtCore.QRectF(self.rect()))
            path.addRect(r)
            p.fillPath(path, veil)
            p.setPen(QtGui.QPen(QtGui.QColor("#2a9df4"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r)
            d = self.pm.devicePixelRatio()
            txt = f"{round(r.width() * d)} × {round(r.height() * d)}"
            f = p.font()
            f.setBold(True)
            p.setFont(f)
            fm = p.fontMetrics()
            tw, th = fm.horizontalAdvance(txt) + 12, fm.height() + 6
            ty = r.top() - th - 2 if r.top() > th + 4 else r.top() + 4
            box = QtCore.QRectF(r.left(), ty, tw, th)
            p.fillRect(box, QtGui.QColor(20, 20, 20, 210))
            p.setPen(Qt.white)
            p.drawText(box, Qt.AlignCenter, txt)
        elif self.sess.mode != "color":
            p.fillRect(self.rect(), veil)
        self._hint(p)
        if self.mouse is not None:
            self._magnifier(p, self.mouse)
        p.end()

    def _hint(self, p):
        if not self.rect().contains(self.mapFromGlobal(QtGui.QCursor.pos())) and self.mouse is None:
            return
        txt = T(self.HINT[self.sess.mode])
        f = p.font()
        f.setPointSizeF(f.pointSizeF() + 1)
        p.setFont(f)
        fm = p.fontMetrics()
        w, h = fm.horizontalAdvance(txt) + 28, fm.height() + 14
        box = QtCore.QRectF((self.width() - w) / 2, 18, w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor(20, 20, 20, 220))
        p.drawRoundedRect(box, 8, 8)
        p.setPen(Qt.white)
        p.drawText(box, Qt.AlignCenter, txt)

    def _magnifier(self, p, lp):
        d = self.pm.devicePixelRatio()
        cx, cy = int(lp.x() * d), int(lp.y() * d)
        n, z = 15, 8                       # 15x15 화소를 8배
        src = self.img.copy(cx - n // 2, cy - n // 2, n, n)
        size = n * z
        x = lp.x() + 22
        y = lp.y() + 22
        if x + size > self.width():
            x = lp.x() - 22 - size
        if y + size + 40 > self.height():
            y = lp.y() - 22 - size - 40
        box = QtCore.QRectF(x, y, size, size)
        p.setBrush(Qt.NoBrush)   # 안내 상자의 채우기 색이 남아 돋보기를 덮지 않게
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, False)
        p.drawImage(box, src)
        p.setPen(QtGui.QPen(QtGui.QColor(255, 60, 60), 1))
        c = QtCore.QRectF(x + (n // 2) * z, y + (n // 2) * z, z, z)
        p.drawRect(c)
        p.setPen(QtGui.QPen(Qt.white, 2))
        p.drawRect(box)
        col = self.color_at(lp)
        px, py = local_to_phys(self.scr, lp)
        txt = f"{px}, {py}   {col.name().upper()}"
        tb = QtCore.QRectF(x, y + size + 2, size, 22)
        p.fillRect(tb, QtGui.QColor(20, 20, 20, 220))
        p.fillRect(QtCore.QRectF(tb.left() + 4, tb.top() + 5, 12, 12), col)
        p.setPen(Qt.white)
        f = p.font()
        f.setPointSizeF(max(7.5, f.pointSizeF() - 2))
        p.setFont(f)
        p.drawText(tb.adjusted(20, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, txt)


# ---------------------------------------------------------------- 이어 붙이기
def row_prints(img, margin_l=None, margin_r=None):
    """가로 줄마다 지문(hash). 왼쪽·오른쪽 끝(스크롤 막대 자리)은 뺌"""
    w, h = img.width(), img.height()
    ml = 4 if margin_l is None else margin_l
    mr = max(24, int(w * 0.03)) if margin_r is None else margin_r
    if w - ml - mr < 16:
        ml, mr = 0, 0
    bpl = img.bytesPerLine()
    mv = memoryview(img.constBits()).cast("B")
    a, b = ml * 4, (w - mr) * 4
    return [hash(mv[y * bpl + a: y * bpl + b].tobytes()) for y in range(h)]


def _find_d(ha, hb, top, bot, H, last_d=0, need=0.75):
    """줄 지문 두 벌에서 B[y] == A[y + d] 인 d 찾기 → (d, 맞은 비율, 후보 투표) · 못 찾으면 (None, 0, 투표)"""
    K = max(4, min(32, (H - top - bot) // 8))
    wa = [hash(tuple(ha[i:i + K])) for i in range(top, H - bot - K + 1)]
    cnt = Counter(wa)
    idx = {v: top + j for j, v in enumerate(wa) if cnt[v] == 1}
    votes = Counter()
    for y in range(top, H - bot - K + 1):
        i = idx.get(hash(tuple(hb[y:y + K])))
        if i is not None and i > y:
            votes[i - y] += 1
    cands = [d for d, _ in votes.most_common(6)]
    if last_d and last_d not in cands:
        cands.append(last_d)
    best = None
    for d in cands:
        n = H - bot - d - top
        if n < 8:
            continue
        m = sum(1 for y in range(top, H - bot - d) if hb[y] == ha[y + d])
        sc = m / n
        if sc >= need and (best is None or sc > best[1] or (sc == best[1] and votes[d] > votes[best[0]])):
            best = (d, sc)
    return (best[0], best[1], votes) if best else (None, 0, votes)


def _diff_ratio(a, b):
    """두 그림이 다른 정도(0~1) — 1/8 로 줄여 점마다 비교. 작은 칸 하나만 바뀌면 작게 나옴"""
    if a.size() != b.size():
        return 1.0
    w, h = max(1, a.width() // 8), max(1, a.height() // 8)
    f = QtGui.QImage.Format_RGB32
    sa = a.scaled(w, h, Qt.IgnoreAspectRatio, Qt.FastTransformation).convertToFormat(f)
    sb = b.scaled(w, h, Qt.IgnoreAspectRatio, Qt.FastTransformation).convertToFormat(f)
    ma = memoryview(sa.constBits()).cast("I")
    mb = memoryview(sb.constBits()).cast("I")
    n = len(ma)
    return sum(1 for x, y in zip(ma, mb) if x != y) / max(1, n)


def _strip_prints(img, x0, w):
    return row_prints(img.copy(x0, 0, w, img.height()), 0, 0)


class Stitcher:
    """앞 장(A)과 새 장(B): B[y] == A[y + d] 인 d(올라간 줄 수)를 찾고, 이미 넣은 곳(e) 다음부터 바닥 고정줄 위까지만 붙임"""

    def __init__(self, first):
        self.first = first.convertToFormat(QtGui.QImage.Format_RGB32)
        self.prev = self.first
        self.ph = row_prints(self.prev)
        self.W, self.H = self.prev.width(), self.prev.height()
        self.parts = []
        self.e = None          # 앞 장에서 이미 넣은 줄 끝 (None = 아직 한 장)
        self.last_d = 0
        self.height = self.H
        self.info = []

    def add(self, img):
        """반환: 올라간 줄 수(0 = 안 움직임) · None = 맞는 자리 못 찾음"""
        img = img.convertToFormat(QtGui.QImage.Format_RGB32)
        if img.width() != self.W or img.height() != self.H:
            return None
        hb_full, H = row_prints(img), self.H
        ha, hb = self.ph, hb_full
        same = [ha[y] == hb[y] for y in range(H)]
        if all(same):
            return 0
        top = next(i for i, s in enumerate(same) if not s)
        bot = next(i for i, s in enumerate(reversed(same)) if not s)
        # 한 줄 지문은 단색 덩어리·빈 줄에서 겹침 → 연속 K줄 묶음 지문(경계가 들어간 묶음은 거의 하나뿐)으로 자리 찾기
        d0, sc0, votes = _find_d(ha, hb, top, bot, H, self.last_d)
        best = (d0, sc0) if d0 is not None else None
        if best is None:
            best = self._by_strips(img, top, bot)
        if best is None and sum(same) >= H * 0.92:   # 자리는 못 찾았는데 거의 그대로 (슬라이드·시계처럼 일부만 바뀜) = 안 움직임
            log.info("이어 붙이기: 거의 그대로 (같은 줄 %d/%d) → 안 움직임으로 봄", sum(same), H)
            return 0
        if best is None:
            log.info("이어 붙이기: 맞는 자리 못 찾음 (위 고정 %d · 아래 고정 %d · 후보 %s)", top, bot, votes.most_common(4))
            return None
        d = best[0]
        if self.e is None:
            self.parts.append(self.prev.copy(0, 0, self.W, H - bot))
            self.e = H - bot
        s0, s1 = self.e - d, H - bot
        if s0 < 0:   # 한 번에 너무 많이 내려가 겹친 곳이 없음 — 일어나면 안 됨(후보 d 는 겹침 8줄 이상)
            log.warning("이어 붙이기: 빈틈 %d줄", -s0)
            s0 = 0
        if s1 > s0:
            self.parts.append(img.copy(0, s0, self.W, s1 - s0))
        self.e = max(s1, s0)   # 바닥 고정 줄 수가 장마다 달라도 이미 넣은 곳이 뒤로 물러나지 않게 (중복 방지)
        self.prev, self.ph, self.last_d = img, hb_full, d
        self.height = sum(p.height() for p in self.parts) + (H - self.e)
        self.info.append((d, round(best[1], 3), top, bot))
        return d

    def _by_strips(self, img, top, bot):
        """1.1.1 (12/8 실사용 '빠르게 안 했는데 계속 놓침'): 다른 창·다른 프로그램 틀이 영역 일부를 덮으면 그 자리는 안 움직여
        가로 한 줄 전체로는 어디도 안 맞음 → 세로 칸으로 나눠 칸마다 자리를 찾고, 가장 많은 칸이 고른 자리를 씀"""
        H, W = self.H, self.W
        n = max(4, min(16, W // 100))   # 칸이 좁아야 덮인 곳·세로 줄 하나에 안 걸리는 칸이 많음
        sw = W // n
        found = Counter()
        score = {}
        moved = 0
        for k in range(n):
            x0 = k * sw
            w = sw if k < n - 1 else W - x0
            ha, hb = _strip_prints(self.prev, x0, w), _strip_prints(img, x0, w)
            if ha == hb:
                continue
            moved += 1
            d, sc, _v = _find_d(ha, hb, top, bot, H, self.last_d, 0.8)
            if d is not None:
                found[d] += 1
                score[d] = max(score.get(d, 0), sc)
        if not found:
            log.info("이어 붙이기(칸 %d개로 나눠): 맞는 칸 없음", n)
            return None
        (d, c), *rest = found.most_common()
        if rest and rest[0][1] == c:   # 칸 수가 같으면 못 정함
            log.info("이어 붙이기(칸 %d개로 나눠): 자리 갈림 %s → 못 찾음", n, found.most_common(4))
            return None
        if c < max(2, -(-moved * 2 // 5)):   # 몇 칸만 맞으면 우연(시험 10: 겹침 없는 700줄 이동에 2/6칸이 150 오답) → 2칸 이상 · 바뀐 칸의 40% 이상 (실측 네이버 8~11/15칸)
            log.info("이어 붙이기(칸 %d개로 나눠): %d줄 맞은 칸 %d개 / 바뀐 칸 %d개 → 적어서 안 믿음", n, d, c, moved)
            return None
        log.info("이어 붙이기(칸 %d개로 나눠): %d줄 · 맞은 칸 %d개 %s (가려진 곳 있음)", n, d, c, found.most_common(4))
        return (d, score[d])

    def result(self):
        if self.e is None:
            return self.prev.copy()
        parts = self.parts + ([self.prev.copy(0, self.e, self.W, self.H - self.e)] if self.e < self.H else [])
        out = QtGui.QImage(self.W, sum(p.height() for p in parts), QtGui.QImage.Format_RGB32)
        p = QtGui.QPainter(out)
        y = 0
        for part in parts:
            p.drawImage(0, y, part)
            y += part.height()
        p.end()
        return out


# ---------------------------------------------------------------- 스크롤 캡처
class _MI(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _IN(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MI), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def wheel_post(hwnd, x, y, notches):
    delta = (-120 * notches) & 0xFFFF
    _u.PostMessageW(hwnd, WM_MOUSEWHEEL, delta << 16, (y & 0xFFFF) << 16 | (x & 0xFFFF))


def wheel_input(notches):
    i = _IN()
    i.type = 0
    i.mi.mouseData = (-120 * notches) & 0xFFFFFFFF
    i.mi.dwFlags = 0x0800   # MOUSEEVENTF_WHEEL
    ctypes.windll.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(i))


class _RID(ctypes.Structure):
    _fields_ = [("usUsagePage", ctypes.c_ushort), ("usUsage", ctypes.c_ushort), ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


def _raw_mouse(hwnd, on):
    """마우스 원시 입력 받기(RIDEV_INPUTSINK — 다른 창이 앞이어도) / 끄기. 휠을 사용자가 굴렸는지만 봄 (위치·버튼은 안 봄)"""
    r = _RID(1, 2, 0x100 if on else 0x1, hwnd if on else None)   # HID 마우스 · INPUTSINK / REMOVE
    try:
        return bool(_u.RegisterRawInputDevices(ctypes.byref(r), 1, ctypes.sizeof(r)))
    except Exception:
        log.exception("원시 입력 등록 실패")
        return False


_HDR = 8 + 2 * ctypes.sizeof(ctypes.c_void_p)   # RAWINPUTHEADER (dwType, dwSize, hDevice, wParam)


def _raw_is_user_wheel(lparam):
    """WM_INPUT 이 실제 장치의 휠이면 True (SendInput 으로 넣은 우리 휠은 장치 hDevice 가 0 → 아님)"""
    n = wt.UINT(0)
    _u.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
    _u.GetRawInputData(lparam, 0x10000003, None, ctypes.byref(n), _HDR)
    if not n.value or n.value > 256:
        return False
    buf = ctypes.create_string_buffer(n.value)
    if _u.GetRawInputData(lparam, 0x10000003, buf, ctypes.byref(n), _HDR) != n.value:
        return False
    typ = ctypes.c_uint32.from_buffer(buf, 0).value
    dev = ctypes.c_void_p.from_buffer(buf, 8).value
    flags = ctypes.c_ushort.from_buffer(buf, _HDR + 4).value   # RAWMOUSE.usButtonFlags
    return typ == 0 and bool(dev) and bool(flags & 0x0400)


class ScrollPanel(QtWidgets.QWidget):
    """진행 창 (캡처에 안 찍힘) — [멈춤] · Esc(찍는 동안만 어디서나)"""
    HK = 0x4D3F

    def __init__(self, job):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.job = job
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet("QWidget{background:#202020; color:#ffffff;} QPushButton{background:#c0392b; border:none; padding:5px 12px; border-radius:4px;}")
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 8)
        self.lab = QtWidgets.QLabel(T("스크롤 캡처 중… {0}장 · 높이 {1}").format(1, 0))
        lay.addWidget(self.lab)
        b = QtWidgets.QPushButton(T("멈춤 (Esc)"))
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(lambda *_: job.stop("멈춤 단추"))
        lay.addWidget(b)
        self.btn = b
        self.hk = False
        self.raw = False

    def set_manual(self):
        self.btn.setText(T("끝 (Esc)"))
        self.btn.setStyleSheet("background:#2a9df4;")
        self.adjustSize()

    def place(self, scr, lrect):
        self.adjustSize()
        g = scr.geometry()
        x = g.left() + lrect.center().x() - self.width() / 2
        y = g.top() + lrect.bottom() + 10   # 고른 곳 아래 → 없으면 위 → 없으면 화면 아래 가운데 (어차피 캡처에 안 찍힘)
        if y + self.height() > g.bottom():
            y = g.top() + lrect.top() - self.height() - 10
            if y < g.top():
                y = g.bottom() - self.height() - 40
        self.move(int(max(g.left(), min(x, g.right() - self.width()))), int(y))

    def showEvent(self, e):
        super().showEvent(e)
        h = int(self.winId())
        ok = _u.SetWindowDisplayAffinity(h, 0x11)   # WDA_EXCLUDEFROMCAPTURE (윈도우 10 2004+)
        self.hk = bool(_u.RegisterHotKey(ctypes.c_void_p(h), self.HK, 0x4000, 0x1B))
        self.raw = _raw_mouse(h, True)   # 사용자가 휠을 굴리면 알기 (다른 창 위에서도) — 직접 스크롤로 바꿈
        log.info("스크롤 진행 창: 캡처 제외 %s · Esc 단축키 %s · 휠 감지 %s", bool(ok), self.hk, self.raw)

    def nativeEvent(self, et, message):
        try:
            m = wt.MSG.from_address(int(message))
            if m.message == 0x0312 and m.wParam == self.HK:
                QtCore.QTimer.singleShot(0, lambda: self.job.stop("Esc"))
                return True, 0
            if m.message == 0x00FF and _raw_is_user_wheel(m.lParam):   # WM_INPUT
                self.job.user_wheel()
        except Exception:
            pass
        return super().nativeEvent(et, message)

    def done(self):
        if self.hk:
            _u.UnregisterHotKey(ctypes.c_void_p(int(self.winId())), self.HK)
            self.hk = False
        if self.raw:
            _raw_mouse(0, False)
            self.raw = False
        self.hide()
        _bury(self)


class ScrollJob(QtCore.QObject):
    """한 단계씩 타이머로 (창이 멈추지 않게). grab_fn·scroll_fn 은 시험에서 바꿔 끼움"""
    STABLE_MS = 90
    STABLE_MAX = 25

    def __init__(self, scr, dev, phys, deliver, notice, grab_fn=None, scroll_fn=None, panel=True):
        super().__init__()
        self.scr, self.dev, self.phys, self.deliver, self.notice = scr, dev, phys, deliver, notice
        x, y, w, h = phys
        self.cx, self.cy = x + w // 2, y + h // 2
        self.hwnd = _u.WindowFromPoint(wt.POINT(self.cx, self.cy)) if scroll_fn is None else 0
        self.grab_fn = grab_fn or self._grab
        self.scroll_fn = scroll_fn or self._scroll
        self.method = "post"
        self.notches = 3
        self.frames = 0
        self.stopped = None
        self.manual = False       # 사용자가 휠을 굴리면 True → 자동 스크롤 멈추고 바뀔 때마다 찍음
        self.fails = 0
        self.moving_small = 0     # 작은 곳만 바뀌어도 멈춘 것으로 본 횟수 (로그용)
        self.dumps = 0
        self.cur0 = None
        self.t0 = time.perf_counter()
        self.panel = ScrollPanel(self) if panel else None
        self.gen = None
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._step)
        _ACTIVE["s"] = self
        self.mode = "scroll"

    def _grab(self):
        img = grab(self.scr).toImage().copy(self.dev)
        img.setDevicePixelRatio(1)
        return img

    def _scroll(self, n):
        if self.method == "post":
            wheel_post(self.hwnd, self.cx, self.cy, n)
        else:
            if self.cur0 is None:
                p = wt.POINT()
                _u.GetCursorPos(ctypes.byref(p))
                self.cur0 = (p.x, p.y)
            _u.SetCursorPos(self.cx, self.cy)
            wheel_input(n)

    def begin(self):
        cls = ctypes.create_unicode_buffer(128)
        if self.hwnd:
            _u.GetClassNameW(self.hwnd, cls, 128)
        log.info("스크롤 캡처 시작: 물리 %s · 장치 %s · 대상 창 %s (%s)", self.phys, (self.dev.x(), self.dev.y(), self.dev.width(), self.dev.height()),
                 self.hwnd, cls.value)
        if self.panel:
            lr = QtCore.QRectF(phys_to_local(self.scr, self.phys[0], self.phys[1]),
                               QtCore.QSizeF(self.phys[2] / self.scr.devicePixelRatio(), self.phys[3] / self.scr.devicePixelRatio()))
            self.panel.place(self.scr, lr)
            self.panel.show()
        self.gen = self._run()
        self.timer.start(250)   # 막이 사라지고 화면이 다시 그려질 때까지

    def stop(self, why):
        if self.stopped is None:
            self.stopped = why
            log.info("스크롤 캡처 멈춤 요청: %s", why)

    def user_wheel(self):
        """사용자가 휠을 굴림 → 직접 스크롤 (원하는 곳에서 Esc·[끝])"""
        if self.manual or self.stopped:
            return
        self.manual = True
        log.info("사용자 휠 → 직접 스크롤로 바꿈 (%d장째)", self.frames)
        if self.panel:
            self.panel.set_manual()
            self.panel.lab.setText(T("직접 스크롤 — 원하는 곳에서 Esc"))

    def _dump(self, a, b, why):
        """이어 붙이기 실패 순간의 두 장 → 로그 폴더 capture_debug (최근 것만, 원인 확인용)"""
        d = CFG.get("debug_dir")
        if not d or self.dumps >= 4:
            return
        try:
            import os
            os.makedirs(d, exist_ok=True)
            old = sorted(f for f in os.listdir(d) if f.endswith(".png"))
            for f in old[:-20]:
                os.remove(os.path.join(d, f))
            tag = time.strftime("%Y%m%d_%H%M%S") + f"_{self.dumps}"
            a.save(os.path.join(d, f"{tag}_A.png"))
            b.save(os.path.join(d, f"{tag}_B.png"))
            self.dumps += 1
            log.info("이어 붙이기 실패 그림 저장 (%s): %s\\%s_A.png · _B.png", why, d, tag)
        except Exception:
            log.exception("실패 그림 저장 실패")

    def _step(self):
        try:
            ms = next(self.gen)
        except StopIteration:
            return
        except Exception:
            log.exception("스크롤 캡처 오류")
            self.stopped = self.stopped or "오류"
            self._end(None)
            return
        self.timer.start(ms)

    STILL = 0.06   # 이만큼(6%)보다 적게 바뀌면 멈춘 것 — 돌아가는 광고·증시 칸 같은 작은 곳은 무시

    def _stable(self, tries=None):
        """화면이 멈출 때까지(거의 같은 그림 두 번) — 부드러운 스크롤·늦게 뜨는 그림 대비"""
        tries = tries or self.STABLE_MAX
        a = self.grab_fn()
        r = 1.0
        for i in range(tries):
            yield self.STABLE_MS
            b = self.grab_fn()
            r = 0.0 if b == a else _diff_ratio(a, b)
            if r < self.STILL:
                if r:
                    self.moving_small += 1
                self._last = b
                return
            a = b
        log.info("화면이 계속 바뀜 (%.1f초 · 마지막 차이 %.0f%%) → 마지막 그림 씀", self.STABLE_MS * tries / 1000, r * 100)
        self._last = a

    def _full(self, st):
        return st.height >= min(MAX_H, MAX_BYTES // (4 * max(1, st.W))) or self.frames >= MAX_FRAMES

    def _show(self, st):
        if self.panel:
            fmt = T("직접 스크롤 — {0}장 · 높이 {1} · 원하는 곳에서 Esc") if self.manual else T("스크롤 캡처 중… {0}장 · 높이 {1}")
            self.panel.lab.setText(fmt.format(self.frames, st.height))
            self.panel.adjustSize()

    def _run(self):
        yield from self._stable()
        st = Stitcher(self._last)
        self.frames = 1
        tried_input = False
        while not self.stopped:
            if self.manual:
                yield from self._manual(st)
                break
            n = self.notches
            self.scroll_fn(n)
            yield 60
            yield from self._stable()
            if self.manual:   # 그사이 사용자가 굴림 → 이 그림은 맞으면 붙이고 직접 스크롤로
                if st.add(self._last):
                    self.frames += 1
                continue
            prev = st.prev
            d = st.add(self._last)
            if d == 0:
                if self.frames == 1 and self.method == "post" and not tried_input:
                    log.info("창 메시지 휠로 안 움직임 → 실제 휠(SendInput)로 바꿔 다시")
                    self.method, tried_input = "input", True
                    continue
                self.stopped = self.stopped or ("끝까지 내려감" if self.frames > 1 else "스크롤이 안 됨")
                break
            if d is None:
                self._dump(prev, self._last, f"휠 {n}칸")
                if n > 1 and self.fails < 6:   # 12/8 실사용: 한 번에 7칸 → 겹친 곳 없음 → 그만큼 올리고 작게 다시
                    self.fails += 1
                    self.scroll_fn(-n)
                    yield 60
                    yield from self._stable()
                    self.notches = max(1, n // 3)
                    log.info("이어 붙일 자리 못 찾음 → %d칸 올리고 %d칸씩 다시 (%d번째)", n, self.notches, self.fails)
                    continue
                self.stopped = self.stopped or "이어 붙일 자리를 못 찾음"
                break
            self.frames += 1
            if self.frames == 2 and not self.fails:   # 첫 이동으로 한 칸 크기를 재서, 한 번에 보이는 곳의 40% 쯤 내려가게
                per = d / n
                top, bot = st.info[-1][2], st.info[-1][3]
                self.notches = max(1, min(25, int((st.H - top - bot) * 0.4 / max(per, 1))))
                log.info("휠 한 칸 = %.0f줄 · 움직이는 곳 %d줄 → 한 번에 %d칸 (방법 %s)", per, st.H - top - bot, self.notches, self.method)
            self._show(st)
            if self._full(st):
                self.stopped = "최대 길이"
                break
        self._end(st)

    def _manual(self, st):
        """직접 스크롤: 화면이 바뀌면(멈춘 뒤) 이어 붙임. Esc·[끝]·최대 길이까지. 찍는 동안만 0.12초마다 봄"""
        self.cur0 = None   # 사용자가 마우스를 쓰는 중 → 끝나도 커서를 옮기지 않음
        self._show(st)
        lost = False
        while not self.stopped:
            yield 120
            g = self.grab_fn()
            if g == st.prev or _diff_ratio(g, st.prev) < self.STILL:
                continue
            yield from self._stable(3)   # 사용자가 계속 굴리는 중이면 0.3초 안에 찍어야 겹치는 곳이 남음
            prev = st.prev
            d = st.add(self._last)
            if d is None:   # 너무 많이 내렸거나 위로 올림 → 겹치는 곳까지 돌아오면 다시 붙음
                if not lost:
                    self._dump(prev, self._last, "직접 스크롤")
                    log.info("직접 스크롤: 이어 붙일 곳 놓침 — 사용자가 조금 올리면 다시 붙음")
                    if self.panel:
                        self.panel.lab.setText(T("이어 붙일 곳을 놓쳤습니다 — 조금 위로 올려 주세요"))
                        self.panel.adjustSize()
                lost = True
                continue
            if d:
                lost = False
                self.frames += 1
                self._show(st)
                if self._full(st):
                    self.stopped = "최대 길이"

    def _end(self, st):
        if self.cur0 is not None:
            _u.SetCursorPos(*self.cur0)
        if self.panel:
            self.panel.done()
            self.panel = None
        _ACTIVE["s"] = None
        if st is None:
            self.notice(T("스크롤 캡처 실패 — 로그를 보세요"))
            return
        img = st.result()
        log.info("스크롤 캡처 끝: %s · %d장 · 결과 %dx%d · 방법 %s · %.1f초 · 작은 곳 바뀜 무시 %d번 · 이동 %s", self.stopped, self.frames, img.width(), img.height(),
                 self.method, time.perf_counter() - self.t0, self.moving_small, st.info[:40])
        if self.stopped == "스크롤이 안 됨":
            self.notice(T("이 곳은 스크롤되지 않아 한 화면만 찍었습니다"))
        elif self.stopped == "이어 붙일 자리를 못 찾음":
            self.notice(T("이어 붙일 자리를 못 찾아 거기까지만 저장했습니다"))
        self.deliver(img, "scroll")
        _bury(self)


# ---------------------------------------------------------------- 화면에 띄워 두기
class PinWindow(QtWidgets.QWidget):
    def __init__(self, img, pos, deliver):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.img, self.deliver = img, deliver
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.zoom = 1.0
        self.drag = None
        scr = QtGui.QGuiApplication.screenAt(pos) or QtGui.QGuiApplication.primaryScreen()
        self.dpr = scr.devicePixelRatio()
        self.pm = QtGui.QPixmap.fromImage(img)
        self._fit()
        self.move(pos)
        self.setToolTip(T("끌어서 옮기기 · 휠 = 크기 · Ctrl+휠 = 투명도 · 두 번 누르기/Esc = 닫기 · 우클릭 = 메뉴"))
        self.sizing = None
        self.setMouseTracking(True)

    B = 4   # 1.1.2 (12/8 사용자 '띄우고 나서 4Dir 이 멈춘 듯'): 창 그림을 제자리에 띄우면 진짜 화면과 구분이 안 됨 → 두꺼운 테두리 + ✕

    def _fit(self):
        self.resize(max(8, int(self.img.width() / self.dpr * self.zoom)) + 2 * self.B,
                    max(8, int(self.img.height() / self.dpr * self.zoom)) + 2 * self.B)

    def _xrect(self):
        return QtCore.QRect(self.width() - self.B - 26, self.B + 2, 24, 24)

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, self.zoom < 1)
        p.fillRect(self.rect(), QtGui.QColor("#2a9df4"))
        p.drawPixmap(self.rect().adjusted(self.B, self.B, -self.B, -self.B), self.pm)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        x = self._xrect()
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor(220, 38, 38, 230))
        p.drawEllipse(x)
        p.setPen(QtGui.QPen(QtGui.QColor("white"), 2.2, Qt.SolidLine, Qt.RoundCap))
        c = x.adjusted(7, 7, -7, -7)
        p.drawLine(c.topLeft(), c.bottomRight())
        p.drawLine(c.topRight(), c.bottomLeft())
        p.end()

    def _edge(self, pt):
        """테두리 가까이면 (왼, 위, 오른, 아래) 중 잡힌 변 · 아니면 None (12/8 사용자 '사이즈 조절 필요')"""
        g = self.B + 6
        l, t = pt.x() <= g, pt.y() <= g
        r, b = pt.x() >= self.width() - g, pt.y() >= self.height() - g
        return (l, t, r, b) if (l or t or r or b) else None

    _CUR = {(True, True, False, False): Qt.SizeFDiagCursor, (False, False, True, True): Qt.SizeFDiagCursor,
            (False, True, True, False): Qt.SizeBDiagCursor, (True, False, False, True): Qt.SizeBDiagCursor,
            (True, False, False, False): Qt.SizeHorCursor, (False, False, True, False): Qt.SizeHorCursor,
            (False, True, False, False): Qt.SizeVerCursor, (False, False, False, True): Qt.SizeVerCursor}

    def mousePressEvent(self, e):
        pt = e.position().toPoint()
        if e.button() == Qt.LeftButton and self._xrect().contains(pt):
            self.close()
            return
        if e.button() == Qt.LeftButton:
            ed = self._edge(pt)
            if ed:
                self.sizing = (ed, e.globalPosition().toPoint(), self.geometry(), self.zoom)
                return
            self.drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        pt = e.position().toPoint()
        sz = getattr(self, "sizing", None)
        if sz is not None and e.buttons() & Qt.LeftButton:
            (l, t, r, b), g0, geo, z0 = sz
            d = e.globalPosition().toPoint() - g0
            w0, h0 = geo.width() - 2 * self.B, geo.height() - 2 * self.B
            fw = (w0 + (d.x() if r else -d.x() if l else 0)) / max(w0, 1)
            fh = (h0 + (d.y() if b else -d.y() if t else 0)) / max(h0, 1)
            f = fw if (l or r) and not (t or b) else fh if (t or b) and not (l or r) else max(fw, fh)   # 비율은 그대로
            self.zoom = min(4.0, max(0.05, z0 * f))
            self._fit()
            x = geo.right() + 1 - self.width() if l else geo.x()
            y = geo.bottom() + 1 - self.height() if t else geo.y()
            self.move(x, y)
            self.update()
            return
        if self.drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self.drag)
            return
        ed = self._edge(pt)
        self.setCursor(Qt.PointingHandCursor if self._xrect().contains(pt) else self._CUR.get(ed, Qt.SizeAllCursor) if ed else Qt.SizeAllCursor)

    def mouseReleaseEvent(self, e):
        if getattr(self, "sizing", None) is not None:
            log.info("띄운 그림 크기 %d%%", round(self.zoom * 100))
        self.drag = None
        self.sizing = None

    def mouseDoubleClickEvent(self, e):
        self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()

    def wheelEvent(self, e):
        up = e.angleDelta().y() > 0
        if e.modifiers() & Qt.ControlModifier:
            self.setWindowOpacity(min(1.0, max(0.2, self.windowOpacity() + (0.1 if up else -0.1))))
        else:
            self.zoom = min(4.0, max(0.1, self.zoom * (1.1 if up else 1 / 1.1)))
            self._fit()
            self.update()

    def contextMenuEvent(self, e):
        m = QtWidgets.QMenu(self)
        m.addAction(T("복사"), lambda: QtWidgets.QApplication.clipboard().setImage(self.img))
        m.addAction(T("저장 (지금 열린 폴더)"), lambda: self.deliver(self.img.copy(), "pin"))
        m.addAction(T("원래 크기"), lambda: (setattr(self, "zoom", 1.0), self._fit(), self.update()))
        m.addSeparator()
        m.addAction(T("닫기"), self.close)
        m.addAction(T("띄운 그림 모두 닫기"), close_pins)
        m.exec(e.globalPos())

    def closeEvent(self, e):
        if self in PINS:
            PINS.remove(self)
            _GRAVE.append(self)   # WA_DeleteOnClose 가 지울 때까지 참조 유지
            self.destroyed.connect(lambda *_: _GRAVE.remove(self) if self in _GRAVE else None)
        log.info("띄운 그림 닫음 (남은 %d개)", len(PINS))
        super().closeEvent(e)


class _ModalGuard(QtCore.QObject):
    """12/8 14:24 실사용 멈춤: 그리기 창 '저장할까요?' 같은 질문 창(앱 전체를 막음)이 항상 맨 위인 띄운 그림 밑에 깔려 안 보임
    → 4Dir 창·띄운 그림 다 막혀 아무것도 안 됨 (qe364 재현). 질문 창이 뜨면 띄운 그림을 숨기고, 다 닫히면 다시 보임"""
    def __init__(self):
        super().__init__()
        self.hidden = []

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QtCore.QEvent.Show and isinstance(obj, QtWidgets.QWidget) and obj.isWindow() and obj.isModal() and not isinstance(obj, PinWindow):
            vis = [p for p in PINS if p.isVisible()]
            if vis:
                for p in vis:
                    p.hide()
                self.hidden += vis
                log.info("질문 창 뜸 (%s) → 띄운 그림 %d개 잠깐 숨김", type(obj).__name__, len(vis))
        elif t == QtCore.QEvent.Hide and self.hidden and isinstance(obj, QtWidgets.QWidget) and obj.isWindow() and obj.isModal():
            QtCore.QTimer.singleShot(0, self._restore)
        return False

    def _restore(self):
        if QtWidgets.QApplication.activeModalWidget() is not None or not self.hidden:
            return
        back, self.hidden = [p for p in self.hidden if p in PINS], []
        for p in back:
            p.show()
        log.info("질문 창 닫힘 → 띄운 그림 %d개 다시 보임", len(back))


_GUARD = {"g": None}


def pin_image(img, pos, deliver):
    if _GUARD["g"] is None:
        _GUARD["g"] = _ModalGuard()
        QtWidgets.QApplication.instance().installEventFilter(_GUARD["g"])
    w = PinWindow(img, pos, deliver)
    PINS.append(w)
    w.show()
    w.activateWindow()
    log.info("화면에 띄움 %dx%d 위치 %s (지금 %d개)", img.width(), img.height(), (pos.x(), pos.y()), len(PINS))
    return w


def pin_clipboard(deliver, notice=None):
    """클립보드 그림 띄우기. 1.1.3 (12/8 사용자 '이미지 자체를 복사해서 띄우는 기능 아닌가'): 탐색기·4Dir 에서 그림 '파일'을
    Ctrl+C 한 것(클립보드엔 파일 경로만)도 그 파일을 읽어 띄움 — 여러 개면 조금씩 비켜서 하나씩"""
    cb = QtWidgets.QApplication.clipboard()
    img = cb.image()
    pos = QtGui.QCursor.pos()
    if not img.isNull():
        return pin_image(img, pos, deliver)
    md = cb.mimeData()
    files = [u.toLocalFile() for u in (md.urls() if md is not None and md.hasUrls() else []) if u.isLocalFile()]
    shown, skipped = [], []
    for f in files:
        rd = QtGui.QImageReader(f)
        rd.setAutoTransform(True)
        im = rd.read() if rd.canRead() else QtGui.QImage()
        if im.isNull():
            skipped.append(f)
            continue
        shown.append(pin_image(im, pos + QtCore.QPoint(30, 30) * len(shown), deliver))
    log.info("클립보드 파일 %d개 → 띄움 %d개 · 그림 아님 %s", len(files), len(shown), skipped[:5])
    if not shown:
        (notice or (lambda t: None))(T("클립보드에 그림이 없습니다"))
        return None
    return shown[0]


def close_pins():
    n = len(PINS)
    for w in list(PINS):
        w.close()
    log.info("띄운 그림 모두 닫기 %d개", n)
    return n
