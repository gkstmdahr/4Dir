# -*- coding: utf-8 -*-
"""4Dir — 4분할 + 탭 파일 관리자 (3ds Max 안전형)

설계 원칙 (맥스 안전):
  1. 목록은 os.scandir 로 직접 읽음. 윈도우 셸 뷰·썸네일·오버레이(SVN/구글드라이브)·속성 핸들러를 부르지 않음.
  2. 파일·일반 폴더 아이콘은 확장자 기준(파일을 열지 않음). 드라이브·특수폴더만 실제 아이콘(작업 스레드, 시간 제한).
  3. 폴더 변경 감시는 화면에 보이는 탭만, 0.5초 묶어서 다시 읽기.
  4. 우클릭 셸 메뉴는 누를 때만.
  5. 유휴 시 타이머·폴링 없음. 애니메이션 없음.

로그: bin\\log\\4Dir.log
"""
QE_VERSION = "0.9.190"   #★공개 번호 — 공개 배포할 때만 +1 (v0.9.108 사용자 11/5: 공개 목록이 0.9.99→0.9.101→0.9.107 처럼 건너뛰지 않게)
QE_BUILD = 1            #★빌드 번호 — 고칠 때마다 +1, 공개한 뒤 다음 고침에서 QE_VERSION+1 · QE_BUILD=1. exe 파일 버전 4번째 자리

import os
import sys
import json
import glob   # 0.9.115 기록 지우기
import re
import time
import bisect   # 0.9.157 목록 보기 줄 경계
import stat
import logging
import logging.handlers
import traceback
import ctypes
import subprocess
import ctypes.wintypes
import threading
import math
import shutil  # 0.9.124 드라이브 용량 (disk_usage)
import zlib

from PySide6 import QtCore, QtGui, QtWidgets
import shiboken6   # 0.9.137 빌드 4 지워진 칸 확인
from PySide6.QtCore import Qt

BIN_DIR = os.path.dirname(os.path.abspath(__file__))
if BIN_DIR not in sys.path:   # 배포판 휴대용 파이썬(._pth)은 스크립트 폴더를 자동으로 안 넣음(실측)
    sys.path.insert(0, BIN_DIR)
import datadir  # noqa: E402  0.9.114 빌드 2 (MS 스토어판 1단계): 사용자 데이터 폴더 — 압축판 = bin 그대로, 스토어판 = %LOCALAPPDATA%\4Dir
DATA_DIR = datadir.DATA_DIR
LOG_DIR = os.environ.get("QE_LOG_DIR") or os.path.join(DATA_DIR, "log")   # 시험은 따로 (실제 로그에 섞이지 않게)
STATE_FILE = os.path.join(DATA_DIR, "4Dir_state.json")
os.makedirs(LOG_DIR, exist_ok=True)

log = logging.getLogger("QE")
log.setLevel(logging.DEBUG)
class _SafeRotatingHandler(logging.handlers.RotatingFileHandler):
    """4Dir 를 여러 개 띄우면(창 여러 개 허용) 다른 쪽이 로그 파일을 열고 있어 이름 바꾸기(회전)가 실패함
    → 오류 대신 그냥 이어 쓰고 1분 뒤 다시 시도 (예전엔 매 줄마다 오류 출력)"""
    _retry_at = 0.0

    def shouldRollover(self, record):
        return time.time() >= self._retry_at and super().shouldRollover(record)

    def doRollover(self):
        try:
            super().doRollover()
        except PermissionError:
            self._retry_at = time.time() + 60
            if self.stream is None:
                self.stream = self._open()


_FILE_LOG = [None]


def set_file_log(on):
    """로그 파일(4Dir.log) 쓰기 켜고 끄기 — 0.9.118 기록 안 남기기면 끔 (사용자 메일 11/7 Ben: 로그도 쓰면 안 됨)"""
    # 0.9.175 빌드 8 (12/10 화면 23초 멈춤: 3.4GB 를 하드디스크 F: 로 복사하는 동안 윈도우가 F: 쓰기를 모두 세워
    # 화면 스레드가 4Dir.log 한 줄 쓰다 묶임 — NtWriteFile 표본 15/15): 파일 쓰기는 뒤 스레드(QueueListener)로, 화면은 줄만 넘김
    cur = _FILE_LOG[0]
    if on and cur is None:
        import queue as _queue
        h = _SafeRotatingHandler(os.path.join(LOG_DIR, "4Dir.log"), maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)s [%(name)s] %(message)s", "%H:%M:%S"))
        q = _queue.SimpleQueue()
        lis = logging.handlers.QueueListener(q, h)
        lis.start()
        qh = logging.handlers.QueueHandler(q)
        log.addHandler(qh)
        _FILE_LOG[0] = (qh, lis, h)
    elif not on and cur is not None:
        qh, lis, h = cur
        log.removeHandler(qh)
        lis.stop()   # 남은 줄 다 쓰고 멈춤
        h.close()
        _FILE_LOG[0] = None
        if not log.handlers:
            log.addHandler(logging.NullHandler())


def _private_at_start():
    """설정 파일을 미리 엿봐 '기록 안 남기기'면 처음부터 로그 파일을 안 만듦 (설정을 정식으로 읽기 전 줄도 남지 않게)"""
    if os.environ.get("QE_LOG_DIR"):
        return False
    try:
        import ui_parts as _up
        with open(_up.SETTINGS_FILE, encoding="utf-8") as f:
            return bool(json.load(f).get("private_mode"))
    except Exception:
        return False


if not log.handlers:
    if _private_at_start():
        log.addHandler(logging.NullHandler())
    else:
        set_file_log(True)


def _excepthook(t, v, tb):
    log.error("처리 안 된 예외:\n%s", "".join(traceback.format_exception(t, v, tb)))


def _log_flush_at_exit():
    """빌드 8: 끝날 때 기록 대기줄을 다 쓰고 닫음"""
    if _FILE_LOG[0] is not None:
        try:
            _FILE_LOG[0][1].stop()
        except Exception:
            pass


import atexit as _atexit  # noqa: E402
_atexit.register(_log_flush_at_exit)


sys.excepthook = _excepthook

# ---- 멈춤 감시 (10/6: 밤사이 '응답 없음'으로 윈도우가 강제로 닫았는데 로그엔 원인이 없었음) ----
import faulthandler  # noqa: E402
HANG_SEC = 8
# 0.9.167 빌드 2 (토론 #27 재보고: 꺼짐 4번 모두 hang.log 가 줄 중간에서 끊기고 access violation): faulthandler 가 '모든 스레드' 위치를
# 읽는 동안 화면 스레드가 파이썬을 계속 돌리면 읽던 자리가 바뀌어 4Dir 가 죽음. → 8초 기록은 파이썬 감시 스레드(_hang_py_watch)가
# 파이썬 잠금을 쥐고 안전하게 씀. faulthandler 는 HANG_C_SEC 동안 그 감시 스레드조차 못 돈 경우(화면이 잠금 쥔 채 굳음 = 안 움직임)만
HANG_C_SEC = 20
HANG_SAMPLE_SEC = 4.0   # 0.9.171 빌드 1: 화면이 이만큼 안 돌면 화면 스레드 네이티브 스택 표본 시작 (stacksample, 풀리면 요약)
_hang = {"file": None, "last": 0.0}


def start_hang_watch(app):
    """화면(메인 스레드)이 HANG_SEC 초 넘게 멈추면 그 순간 모든 스레드의 위치를 log\\hang.log 에 남김.
    faulthandler 감시는 파이썬 잠금 없이 C 스레드로 돌아서, 메인이 윈도우 함수 안에서 굳어도 기록됨.
    3초마다 '살아 있음' 재무장만 함 (유휴 CPU 부담 없음). 풀리면 4Dir.log 에 몇 초 멈췄는지 남김.
    PC 절전에서 깨어날 때도 '멈춤'으로 한 번 기록될 수 있음."""
    p = os.path.join(LOG_DIR, "hang.log")
    try:
        if os.path.exists(p) and os.path.getsize(p) > 1_000_000:
            os.replace(p, p + ".1")
        f = open(p, "a", encoding="utf-8")
        f.write(f"\n=== 4Dir v{QE_VERSION} (빌드 {QE_BUILD}) pid={os.getpid()} 시작 {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        f.flush()
        # 프로그램이 통째로 죽는 충돌도 위치 기록. all_threads=False (v0.9.57): 윈도우 셸(속성 창·끌기 등)이 안에서
        # 일부러 던지고 스스로 받는 COM 오류(0x8001010e)도 이 기록 장치가 잡는데, 그때마다 '모든 스레드' 위치를 훑다가
        # 다른 스레드가 움직이는 중이라 기록 장치 자체가 접근 위반으로 4Dir 를 죽임(10/21 실측: 속성 누른 순간 종료,
        # hang.log 가 줄 중간에서 끊기고 윈도우 오류 기록 = python313.dll c0000005). 지금 스레드만 기록하면 안전.
        # 멈춤 감시(dump_traceback_later)는 그대로 모든 스레드 기록.
        faulthandler.enable(file=f, all_threads=False)
        faulthandler.dump_traceback_later(HANG_C_SEC, exit=False, file=f)
    except Exception:
        log.exception("멈춤 감시 시작 실패")
        return
    _hang["file"] = f
    threading.Thread(target=_hang_py_watch, name="hang_watch", daemon=True).start()   # 0.9.167 빌드 2
    _hang["last"] = _awake_now()
    t = QtCore.QTimer(app)
    t.setInterval(3000)
    t.timeout.connect(_hang_tick)
    t.start()
    app._hang_timer = t
    log.info("멈춤 감시 시작 (%d초 넘게 멈추면 위치 기록: %s)", HANG_SEC, p)


def _awake_now():
    """PC 절전 시간을 뺀 시계(초). 절전에서 깨어난 걸 멈춤으로 착각하지 않게"""
    v = ctypes.c_ulonglong()
    if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(v)):
        return v.value / 1e7
    return time.monotonic()


SYS_EVT = {"last": "", "t": 0.0, "hwnds": set()}   # 0.9.181 빌드 1: 마지막 윈도우 신호(절전·잠금·화면·설정)와 그 시각(_awake_now)
_PBT = {4: "절전 들어감", 7: "절전에서 깨어남", 0x12: "깨어남(자동)", 0xA: "전원 상태 바뀜(배터리·충전기)"}
_WTS = {1: "콘솔 연결", 2: "콘솔 끊김", 3: "원격 연결", 4: "원격 끊김", 5: "로그온", 6: "로그오프", 7: "화면 잠금", 8: "잠금 해제"}
_DISPLAY_GUID = bytes.fromhex("5695e66f4a70a0478f24c28d936fda47")   # GUID_CONSOLE_DISPLAY_STATE 6FE69556-704A-47A0-8F24-C28D936FDA47 (메모리 순서)
SYS_MSGS = (0x0218, 0x02B1, 0x001A, 0x007E, 0x031A)   # 절전·전원 / 세션(잠금) / 시스템 설정 / 해상도 / 테마


def sys_event_text(msg):
    """윈도우 신호 → 사람이 읽을 글 (모르면 번호)"""
    m, wp, lp = msg.message, msg.wParam or 0, msg.lParam or 0
    if m == 0x0218:
        if wp == 0x8013 and lp:   # PBT_POWERSETTINGCHANGE — 등록한 '화면 켜짐/꺼짐'
            if ctypes.string_at(lp, 16) == _DISPLAY_GUID:
                v = ctypes.c_uint32.from_address(lp + 20).value
                return {0: "화면 꺼짐", 1: "화면 켜짐", 2: "화면 어두워짐"}.get(v, f"화면 상태 {v}")
            return "전원 설정 바뀜"
        return _PBT.get(wp, f"전원 신호 {wp:#x}")
    if m == 0x02B1:
        return _WTS.get(wp, f"세션 신호 {wp}")
    if m == 0x001A:
        area = ""
        if lp:
            try:
                area = ctypes.wstring_at(lp)[:60]
            except Exception:
                area = "?"
        return f"시스템 설정 바뀜 ({area or wp})"
    if m == 0x007E:
        return f"화면 해상도 바뀜 {lp & 0xFFFF}x{(lp >> 16) & 0xFFFF}"
    return "테마 바뀜"


def sys_event(msg):
    """0.9.181 빌드 1 (중국 사용자 12/14 '한동안 안 쓰다 돌아오니 멈춤 알림'): 윈도우 신호를 기록 — 멈춤 원인 확정용.
    창이 여러 개면 같은 신호를 창마다 받음 → 1초 안 같은 글은 한 번만"""
    try:
        what = sys_event_text(msg)
    except Exception as ex:
        what = f"신호 {msg.message:#x} 읽기 실패 {ex}"
    now = _awake_now()
    if SYS_EVT["last"] == what and now - SYS_EVT["t"] < 1.0:
        return
    SYS_EVT["last"], SYS_EVT["t"] = what, now
    log.info("윈도우 신호: %s", what)


def sys_watch_register(w):
    """창마다 한 번: 잠금·잠금 해제(WTS)와 화면 켜짐·꺼짐(전원 설정) 신호 받기 등록. 해상도·설정·테마·절전은 등록 없이 옴"""
    hwnd = int(w.winId())
    if hwnd in SYS_EVT["hwnds"]:
        return
    SYS_EVT["hwnds"].add(hwnd)
    try:
        ok1 = ctypes.windll.wtsapi32.WTSRegisterSessionNotification(ctypes.c_void_p(hwnd), 0)   # NOTIFY_FOR_THIS_SESSION
        u = ctypes.windll.user32
        u.RegisterPowerSettingNotification.restype = ctypes.c_void_p
        g = ctypes.create_string_buffer(_DISPLAY_GUID, 16)
        ok2 = u.RegisterPowerSettingNotification(ctypes.c_void_p(hwnd), g, 0)   # DEVICE_NOTIFY_WINDOW_HANDLE
        log.info("윈도우 신호 받기 등록 hwnd=%#x 잠금=%s 화면=%s", hwnd, bool(ok1), bool(ok2))
    except Exception:
        log.exception("윈도우 신호 받기 등록 실패")


def _user_state():
    """(4Dir 창이 맨 앞인가, 마지막 키보드·마우스 입력 뒤 몇 초) — 멈춤 알림을 띄울지 정할 때 씀"""
    u = ctypes.windll.user32
    pid = ctypes.wintypes.DWORD()
    u.GetWindowThreadProcessId(u.GetForegroundWindow(), ctypes.byref(pid))

    class LII(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint32)]
    li = LII(ctypes.sizeof(LII), 0)
    idle = 0.0
    if u.GetLastInputInfo(ctypes.byref(li)):
        idle = ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0
    return pid.value == os.getpid(), idle


HANG_QUIET_IDLE = 30.0   # 0.9.181 빌드 1: 멈추기 직전 4Dir 가 뒤에 있었고 이만큼(초) 조작이 없었으면 알림 없이 기록만


def _hang_pause(on):
    """끌어다 놓기 동안 멈춤 감시 끔 (바깥 프로그램이 처리하는 시간은 4Dir 멈춤이 아님)"""
    _hang["paused"] = on
    if on:
        faulthandler.cancel_dump_traceback_later()
        return
    _hang["last"] = _awake_now()
    if _hang["file"] is not None:
        faulthandler.dump_traceback_later(HANG_C_SEC, exit=False, file=_hang["file"])


def window_program_at_cursor():
    """마우스 아래 창의 프로그램 이름 (끌어다 놓은 곳 기록용). 모르면 '?'"""
    try:
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        pt = ctypes.wintypes.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.WindowFromPoint.argtypes = [ctypes.wintypes.POINT]
        u.WindowFromPoint.restype = ctypes.c_void_p
        h = u.GetAncestor(ctypes.c_void_p(u.WindowFromPoint(pt)), 2)   # GA_ROOT
        pid = ctypes.wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        ph = k.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not ph:
            return f"? (pid {pid.value})"
        try:
            buf = ctypes.create_unicode_buffer(520)
            n = ctypes.wintypes.DWORD(520)
            ok = k.QueryFullProcessImageNameW(ph, 0, buf, ctypes.byref(n))
        finally:
            k.CloseHandle(ph)
        return os.path.basename(buf.value) if ok else f"? (pid {pid.value})"
    except Exception as ex:
        return f"? ({ex})"


def _hang_tick():
    if _hang.get("paused"):
        return
    now = _awake_now()
    gap = now - _hang["last"]
    _hang["last"] = now
    f = _hang["file"]
    prev = _hang.get("user")   # 멈추기 직전 틱에서 잰 (앞인가, 조작 없던 초)
    try:
        _hang["user"] = _user_state()
    except Exception:
        _hang["user"] = None
    if gap > HANG_SEC:
        # 0.9.182 빌드 1 (사용자 12/14 '멈춤 알림은 꼭 필요할 때만'): 알림 = 직전에 4Dir 를 쓰던 중(맨 앞 + 30초 안 조작)이고
        # 멈춘 동안 실제로 키보드·마우스를 누름(느낀 멈춤). 아니면 기록만. 직전 상태 모름(시작 직후)이면 '누름'만 봄
        cur = _hang["user"]
        active = prev is None or (prev[0] and prev[1] < HANG_QUIET_IDLE)
        touched = cur is not None and cur[1] < gap
        quiet = not (active and touched)
        extra = ""
        if SYS_EVT["last"]:
            extra += f" · 최근 윈도우 신호 '{SYS_EVT['last']}' {now - SYS_EVT['t']:.0f}초 전"
        if prev:
            extra += f" · 직전 4Dir {'맨 앞' if prev[0] else '뒤'}, 조작 없던 {prev[1]:.0f}초"
        if cur is not None:
            extra += f" · 멈춘 동안 누름 {'있음' if touched else '없음'}"
        if quiet:
            extra += " · 알림 안 띄움(" + ("쓰지 않던 중" if not active else "멈춘 동안 누르지 않음") + ")"
        log.warning("화면 멈춤 있었음 %.1f초 (풀린 시각 %s, 멈춘 위치는 log\\hang.log)%s", gap, time.strftime("%H:%M:%S"), extra)
        try:
            f.write(f"--- 위 기록 뒤 풀림: 약 {gap:.0f}초 멈춤, 풀린 시각 {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
            f.flush()
        except Exception:
            pass
        w = next((x for x in WINDOWS if x.isVisible()), None)   # 알림 + '문제 보고 만들기' 버튼
        if w is not None and not quiet:
            # 알림은 닫을 때까지 남으므로 언제 멈췄는지 시각을 앞에 붙임 (10/7 사용자 요청) — 번역 문구는 그대로
            w.show_notice(time.strftime("[%H:%M] ") + T("⚠ 4Dir 화면이 약 {0}초 멈췄었습니다. 멈춘 위치를 기록해 두었습니다  ✕").format(f"{gap:.0f}"),
                          sticky=True, action=(T("문제 보고 만들기"), w.save_report))
    faulthandler.dump_traceback_later(HANG_C_SEC, exit=False, file=f)


def _hang_stack_text(gap):
    """모든 스레드 위치 (파이썬 잠금을 쥔 채 읽음 → 읽는 동안 다른 스레드가 안 움직여 안전). 경로는 폴더/파일 두 단계만 (사용자 이름 안 남김)"""
    me, main_id = threading.get_ident(), threading.main_thread().ident
    out = [f"Timeout ({gap:.0f}s, 파이썬 감시)!\n"]
    for tid, fr in sorted(sys._current_frames().items(), key=lambda x: x[0] == main_id):
        if tid == me:
            continue
        out.append(f"Thread 0x{tid:08x}{' (화면)' if tid == main_id else ''} (most recent call first):\n")
        for fs in reversed(traceback.extract_stack(fr)):
            fn = os.path.join(os.path.basename(os.path.dirname(fs.filename)), os.path.basename(fs.filename))
            out.append(f'  File "{fn}", line {fs.lineno} in {fs.name}\n')
        out.append("\n")
    return "".join(out)


def _hang_sample_end(sw, f, gap):
    """0.9.171 빌드 1: 화면 멈춤 동안 잰 네이티브 스택 요약 → hang.log 와 4Dir.log"""
    s = sw.stop(min_n=5)   # 0.5초 미만 = 멈춤 아님(3초 시계 틈) — 리뷰: 파일 쓰기 전에 버림
    if not s:
        return
    log.warning("화면 멈춤 느린 순간 (약 %.0f초): %s", gap, s["line"])
    for x in s["stacks"]:
        log.warning("  %s", x)
    try:
        f.write(f"--- 화면 멈춤 네이티브 스택 (약 {gap:.0f}초, 원본 표본 log\\slow_stacks.log): {s['line']}\n")
        for x in s["stacks"]:
            f.write("  " + x + "\n")
        f.flush()
    except Exception:
        pass


def _hang_py_watch():
    """0.9.167 빌드 2: 2초마다 — 화면이 HANG_SEC 넘게 멈췄으면 한 번 위치 기록, 그리고 faulthandler 비상 기록을 HANG_C_SEC 뒤로 미룸
    (이 스레드가 돈다 = 파이썬 잠금이 풀려 있음 = faulthandler 가 나설 필요 없음)
    0.9.171 빌드 1: HANG_SAMPLE_SEC 넘게 안 돌면 화면 스레드 네이티브 스택 표본(stacksample) — 그동안은 0.5초마다 풀렸는지 봄"""
    sw, sw_last = None, 0.0
    while True:
        time.sleep(0.5 if sw is not None else 2.0)
        f = _hang["file"]
        if f is None:
            continue
        try:
            last = _hang["last"]
            if sw is not None and (last != sw_last or _hang.get("paused")):
                _hang_sample_end(sw, f, last - sw_last)
                sw = None
            elif sw is None and not _hang.get("paused") and _awake_now() - last > HANG_SAMPLE_SEC:
                sw, sw_last = stacksample.watch(threading.main_thread().native_id, "화면 멈춤", delay=0, allow_ui=True), last
        except Exception:
            log.exception("화면 멈춤 스택 표본 실패")
            if sw is not None:
                try:
                    sw.stop()   # 표본이 계속 돌지 않게
                except Exception:
                    pass
            sw = None
        if _hang.get("paused"):
            continue
        try:
            faulthandler.dump_traceback_later(HANG_C_SEC, exit=False, file=f)
            last = _hang["last"]
            gap = _awake_now() - last
            if gap > HANG_SEC and _hang.get("py_dumped") != last:
                _hang["py_dumped"] = last
                f.write(_hang_stack_text(gap))
                f.flush()
        except Exception:
            log.exception("멈춤 위치 기록 실패")


def size_short(b):
    """탐색기 상태줄과 같은 짧은 크기 글자 (윈도우 StrFormatByteSizeW — 탐색기가 쓰는 것, 언어 따라감)"""
    buf = ctypes.create_unicode_buffer(32)
    try:
        if ctypes.windll.shlwapi.StrFormatByteSizeW(ctypes.c_longlong(int(b)), buf, 32):
            return buf.value
    except Exception:
        pass
    return f"{b:,}B"


# ---- 새 버전 알림 (웹에서 받은 사람용). 버전 정보 파일 하나만 읽고, 자동 설치는 안 함. 보내는 정보 없음(4Dir 버전 글자만)
# 파일 형식: {"version": "0.9.30", "page": "https://.../download", "notes": "", "notes_i18n": {"ko": "바뀐 점 한 줄", "en": ...}}
# v0.9.65: 바뀐 점은 화면 언어별(notes_i18n, 앱 언어 코드) — 없으면 notes(옛 형식). notes 는 옛 4Dir 가 영어로 띄우지 않게 비워 둠
# ★공개 사이트 주소 (v0.9.48) — 비어 있으면 홈페이지·후원 메뉴를 숨기고 새 버전 확인도 안 함
SITE_URL = "https://4dir.net/"   # 공개 사이트 (10/22 개인 도메인, 깃허브 무료 페이지). 끝에 / 붙일 것. 옛 gkstmdahr.github.io/4Dir/ 는 깃허브가 여기로 넘김
DONATE_URL = "https://ko-fi.com/4dirofficial"   # 후원 페이지 (10/21 개설). 비어 있으면 사이트의 후원 칸(#donate)
TRANSLATE_URL = "https://github.com/gkstmdahr/4Dir/blob/main/TRANSLATING.md"   # 0.9.152: 번역 고치기 안내 (공개 저장소, make_public 이 씀)
SUPPORT_EMAIL = "support@4dir.net"   # 문제 보고 받는 주소 (10/22, 클라우드플레어 메일 전달 → 개발자 지메일)
UPDATE_URL = SITE_URL + "version.json" if SITE_URL else ""


def open_link(url, what):
    log.info("링크 열기 %s %s", what, url)
    QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))


# 새 버전 알림 '받으러 가기'가 열어도 되는 곳 (v0.9.68): version.json 은 바깥에서 받는 파일 → 사이트가 털려
# page 가 file://…exe 나 다른 사이트로 바뀌어도 누르는 순간 PC 프로그램이 실행되지 않게 (10/29 사용자 승인)
SAFE_PAGE_HOSTS = {"4dir.net": "/", "www.4dir.net": "/", "github.com": "/gkstmdahr/"}


def safe_update_page(page):
    """https + 우리 사이트·우리 깃허브 주소만 그대로, 그 밖은 SITE_URL 로 바꿔 열고 기록"""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(str(page or "").strip())
        prefix = SAFE_PAGE_HOSTS.get((u.hostname or "").lower())
        if u.scheme == "https" and prefix and (u.path or "/").startswith(prefix) and not u.username and not u.password \
                and u.port in (None, 443):
            return u.geturl()
    except ValueError:
        pass
    log.warning("새 버전 알림: 허용 안 된 주소 %r → %s 를 대신 엶", page, SITE_URL)
    return SITE_URL


class _UpdateSig(QtCore.QObject):
    done = QtCore.Signal(object, object, bool)   # 결과 dict | None, 오류 글자 | None, 수동 여부


_UPD = {"sig": None, "busy": False}


def _ver_tuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().lstrip("v").split("."))
    except ValueError:
        return ()


def start_update_check(w, manual=False, report=None):
    """manual = 도구 메뉴에서 누름 (결과를 항상 알려줌). 자동은 설정 켜짐 + 오늘 아직 안 했을 때만, 새 버전 있을 때만 알림.
    report(글자, 받는 주소 또는 None) = 0.9.125 사용자 '설정에서 눌렀는데 그 자리에 결과가 안 보여 응?': 누른 곳(설정 창)에도 결과"""
    _UPD["report"] = report
    if report:
        report(T("확인 중…"), None)
    today = time.strftime("%Y-%m-%d")
    if datadir.PACKAGED:   # 0.9.114 빌드 2: 스토어판은 스토어가 업데이트함
        log.info("새 버전 확인: 스토어판이라 건너뜀 (스토어가 업데이트)")
        if manual:
            w.show_notice(T("스토어판은 Microsoft Store 가 새 버전을 자동으로 설치합니다  ✕"), ms=6000)
            _update_report(T("스토어판은 Microsoft Store 가 새 버전을 자동으로 설치합니다"))
        return
    if not UPDATE_URL:
        log.info("새 버전 확인: 주소가 아직 없음 (UPDATE_URL)")
        if manual:
            w.show_notice(T("새 버전 확인 주소가 아직 없습니다 (배포 사이트 준비 중)  ✕"))
        return
    if not manual and (not SETTINGS["update_check"] or SETTINGS["update_last"] == today):
        _UPD["report"] = None
        return
    if _UPD["busy"]:
        return
    if _UPD["sig"] is None:
        _UPD["sig"] = _UpdateSig()
        _UPD["sig"].done.connect(_update_done)
    _UPD["busy"] = True
    _UPD["win"] = w
    import threading
    import urllib.request

    def run():
        t0 = time.time()
        try:
            req = urllib.request.Request(UPDATE_URL, headers={"User-Agent": f"4Dir/{QE_VERSION}"})
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.loads(r.read(65536).decode("utf-8-sig"))
            log.info("새 버전 확인 %s → %s (%.0fms)", UPDATE_URL, data.get("version"), (time.time() - t0) * 1000)
            _UPD["sig"].done.emit(data, None, manual)
        except Exception as e:
            log.warning("새 버전 확인 실패 %s: %s", UPDATE_URL, e)
            _UPD["sig"].done.emit(None, str(e), manual)
    threading.Thread(target=run, daemon=True, name="update-check").start()


def _update_report(text, page=None):
    """설정 창 '새 버전 확인' 단추 옆 결과 (창이 닫혔으면 무시)"""
    rp = _UPD.get("report")
    if rp:
        try:
            rp(text, page)
        except RuntimeError:
            _UPD["report"] = None


def _update_done(data, err, manual):
    _UPD["busy"] = False
    w = _UPD.get("win")
    if w is None or w not in WINDOWS:
        w = next((x for x in WINDOWS if x.isVisible()), None)
    if data is not None:
        SETTINGS["update_last"] = time.strftime("%Y-%m-%d")
    if w is None:
        return
    if err is not None:
        if manual:
            w.show_notice(T("⚠ 새 버전을 확인하지 못했습니다 (인터넷 연결 확인)  ✕"))
        _update_report("⚠ " + T("새 버전을 확인하지 못했습니다 (인터넷 연결 확인)"))   # 설정 창에서 눌렀을 때만 (report 있을 때)
        return
    new = str(data.get("version", ""))
    page = data.get("page") or ""
    if _ver_tuple(new) > _ver_tuple(QE_VERSION):
        ni = data.get("notes_i18n") or {}
        notes = ni.get(i18n.lang) or (ni.get("en") if i18n.lang != "ko" else "") or data.get("notes") or ""   # 0.9.137 빌드 10: 사이트에 없는 언어(it·pl·nl·tr·uk·id)는 영어 바뀐 점
        log.info("새 버전 있음 v%s (지금 v%s) %s 건너뛴버전=%r", new, QE_VERSION, page, SETTINGS["update_skip"])
        if not manual and SETTINGS["update_skip"] == new:
            log.info("새 버전 팝업 생략: 사용자가 v%s 를 건너뛰기로 함", new)
            return
        show_update_notice(w, new, notes, page)
        if True:   # 설정 창에서 눌렀으면 그 자리에도 (자동 확인이 먼저 돌던 중이어도)
            _update_report("★ " + T("새 버전 4Dir v{0} 이 나왔습니다 (지금 v{1})").format(new, QE_VERSION), safe_update_page(page) if page else None)
    else:
        if manual:
            w.show_notice(T("지금 최신 버전입니다 (v{0})").format(QE_VERSION))
        _update_report("✔ " + T("지금 최신 버전입니다 (v{0})").format(QE_VERSION))


def show_update_notice(w, new, notes, page):
    """v0.9.63: 새 버전 알림 = 위쪽 알림 줄 (10/22 사용자 요청: 작업 중 팝업은 불편) — 작업을 막지 않고 누를 때까지 남음.
    받으러 가기 = 페이지 열기 / 이 버전 건너뛰기 = 그 버전은 자동 확인 때 다시 안 알림 / 알림 글자(✕) 누름 = 나중에(다음 날 다시)"""
    def get():
        url = safe_update_page(page)
        log.info("새 버전 알림: 받으러 가기 v%s %s", new, url)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))

    def skip():
        log.info("새 버전 알림: v%s 건너뛰기", new)
        SETTINGS["update_skip"] = new
    text = T("새 버전 4Dir v{0} 이 나왔습니다 (지금 v{1})").format(new, QE_VERSION)
    text += "  ★ " + T("GitHub 별을 눌러 주시면 힘이 됩니다")   # 0.9.148 (사용자 11/24: SignPath 심사용 별)
    # 0.9.148 빌드 2 (사용자 11/24 '빼라'): 바뀐 점은 알림 줄에 안 붙임 — 길어서 잘림, 받으러 가기 사이트에 있음
    log.info("새 버전 알림: 바뀐 점(알림 줄엔 안 보임) %r", notes[:200])
    w.show_notice(text + "  ✕", sticky=True, action=(T("받으러 가기"), get) if page else None,
                  action2=(T("이 버전 건너뛰기"), skip))


class _UndoSig(QtCore.QObject):
    done = QtCore.Signal(str)


class _ReportSig(QtCore.QObject):
    """0.9.178 빌드 3: 문제 보고 zip 을 뒤 스레드에서 다 만듦 → (경로, 오류, 메일용 짧은 줄 json)"""
    done = QtCore.Signal(str, str, str)


REPORT_ENV_SEC = 12   # 문제 보고의 PC 환경 모으기 최대 기다림 (원드라이브가 응답 없어도 zip 은 만들게)


_UNDO_SIG = []


def _undo_signal():
    """뒤에서 끝난 되돌리기 결과 → 보이는 첫 창의 알림 줄 (화면 스레드에서 처음 부를 것)"""
    if not _UNDO_SIG:
        sg = _UndoSig()
        sg.done.connect(lambda msg: next((w for w in WINDOWS if w.isVisible()), None) and
                        next(w for w in WINDOWS if w.isVisible()).show_notice(msg))
        _UNDO_SIG.append(sg)
    return _UNDO_SIG[0]


def scroll_by(view, sb, delta):
    """0.9.152 빌드 3 (토론 #18 'Smooth scrolling in Panels'): 휠로 delta 만큼 — 설정 smooth_scroll 이면 미끄러지듯(0.16초).
    휠을 연달아 굴리면 가던 목표에 이어 더함 (한 칸 = 한 줄은 그대로)"""
    mode = view.horizontalScrollMode() if sb is view.horizontalScrollBar() else view.verticalScrollMode()   # 0.9.155 목록 보기 = 가로
    if not SETTINGS["smooth_scroll"] or mode != QtWidgets.QAbstractItemView.ScrollPerPixel:
        sb.setValue(sb.value() + delta)
        return
    an = getattr(view, "_smooth_an", None)
    if an is None or an.targetObject() is not sb:
        an = QtCore.QPropertyAnimation(sb, b"value", view)
        an.setEasingCurve(QtCore.QEasingCurve.OutCubic)
        view._smooth_an = an
    base = an.endValue() if an.state() == QtCore.QAbstractAnimation.Running else sb.value()
    tgt = max(sb.minimum(), min(sb.maximum(), int(base) + delta))
    an.stop()
    an.setStartValue(sb.value())
    an.setEndValue(tgt)
    an.setDuration(160)
    an.start()


def scroll_base(view, sb):
    """0.9.155: 휠을 연달아 굴릴 때 기준 = 미끄러지는 중이면 가던 목표, 아니면 지금 값 (scroll_by 와 같은 기준)"""
    an = getattr(view, "_smooth_an", None)
    if an is not None and an.targetObject() is sb and an.state() == QtCore.QAbstractAnimation.Running:
        return int(an.endValue())
    return sb.value()


def wheel_rows():
    """0.9.155 토론 #18: 설정 '휠 한 칸에 움직일 줄 수' (1~10)"""
    try:
        return max(1, min(10, int(SETTINGS["wheel_rows"] or 1)))
    except Exception:
        return 1


def real_path(p):
    """0.9.150 빌드 2: 파일의 실제 경로 (스토어판은 %LOCALAPPDATA% 쓰기를 윈도우가 Packages\\<앱>\\LocalCache 로 돌림 —
    4Dir 안에서 보이는 경로를 탐색기에 주면 탐색기에는 없는 경로라 '문서' 폴더가 열렸음). 못 구하면 그대로"""
    try:
        import ctypes
        from ctypes import wintypes as W
        k = ctypes.windll.kernel32
        k.CreateFileW.restype = W.HANDLE
        h = k.CreateFileW(str(p), 0, 7, None, 3, 0x02000000, None)   # 읽기 권한 없이 열기 · 공유 전부 · OPEN_EXISTING · BACKUP_SEMANTICS
        if not h or h == W.HANDLE(-1).value:
            return p
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = k.GetFinalPathNameByHandleW(W.HANDLE(h), buf, 1024, 0)
        finally:
            k.CloseHandle(W.HANDLE(h))
        if not n or n >= 1024:
            return p
        r = buf.value
        if r.startswith("\\\\?\\UNC\\"):
            r = "\\\\" + r[8:]
        elif r.startswith("\\\\?\\"):
            r = r[4:]
        if os.path.normcase(r) != os.path.normcase(str(p)):
            log.info("실제 경로 %s → %s", p, r)
        return r
    except Exception:
        log.exception("실제 경로 못 구함 %s", p)
        return p


def open_data_dir(p):
    """0.9.151 빌드 1 (이슈 #16 '자동 기록 폴더 열기 → 빈 창이 뜨고 안 사라짐'): 4Dir 데이터 폴더(로그·자동 기록)를 탐색기로 —
    스토어판은 4Dir 안에서 보이는 경로가 실제 위치(Packages 밑 LocalCache)와 달라 탐색기가 빈 창이 됐음 → real_path"""
    r = real_path(p)
    log.info("데이터 폴더 열기 %s%s", p, "" if r == p else f" → 실제 {r}")
    try:
        os.startfile(r)
    except Exception:
        log.exception("데이터 폴더 열기 실패 %s", r)


def report_dir():
    """문제 보고 zip 저장 폴더: <4Dir 폴더>
eports (쓰기 안 되면 %LOCALAPPDATA%Dir
eports)"""
    for d in (os.path.join(os.path.dirname(BIN_DIR), "reports"),
              os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "4Dir", "reports")):
        try:
            os.makedirs(d, exist_ok=True)
            t = os.path.join(d, ".write_test")
            open(t, "w").close()
            os.remove(t)
            return d
        except OSError:
            log.warning("문제 보고 폴더 쓰기 안 됨 %s", d)
    return os.path.expanduser("~")


# ---- 작업표시줄 고정 (10/6: 창을 고정하면 빈 pythonw 가 고정돼 눌러도 안 켜졌음) ----
APP_ID = "4Dir.FileManager"


def _app_ico():
    """창 아이콘을 .ico 파일로 (작업표시줄 고정 아이콘용). 이미 있으면 그대로. PNG 를 담는 ICO 형식."""
    p = os.path.join(BIN_DIR, "4Dir.ico")
    if os.path.exists(p):
        return p
    p = os.path.join(DATA_DIR, "4Dir.ico")   # 0.9.114 빌드 2: 프로그램 폴더가 읽기 전용(스토어판)이면 데이터 폴더에
    if os.path.exists(p):
        return p
    import struct
    icon = ui_parts.app_icon()
    imgs = []
    for s in (16, 24, 32, 48, 256):
        ba = QtCore.QByteArray()
        buf = QtCore.QBuffer(ba)
        buf.open(QtCore.QIODevice.WriteOnly)
        icon.pixmap(s, s).save(buf, "PNG")
        buf.close()
        imgs.append((s, bytes(ba)))
    head = struct.pack("<HHH", 0, 1, len(imgs))
    off = 6 + 16 * len(imgs)
    ents, data = b"", b""
    for s, b in imgs:
        ents += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(b), off + len(data))
        data += b
    with open(p, "wb") as f:
        f.write(head + ents + data)
    return p


PIN_STUB = '''' 4Dir taskbar pin launcher (made by 4Dir {ver}) - do not edit, 4Dir rewrites it
' Runs the 4Dir that was started last (path in install.txt), so a taskbar pin survives new version folders.
Option Explicit
Dim fso, sh, d, t, f
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
d = fso.GetParentFolderName(WScript.ScriptFullName)
t = ""
If fso.FileExists(d & "\\install.txt") Then
  Set f = fso.OpenTextFile(d & "\\install.txt", 1, False, -1)
  If Not f.AtEndOfStream Then t = Trim(f.ReadLine)
  f.Close
End If
If t <> "" And fso.FileExists(t) Then
  ' hand off to explorer: wscript started directly by this wscript is held by some security products (11/10 measured: never starts)
  sh.Run """" & sh.ExpandEnvironmentStrings("%SystemRoot%") & "\\explorer.exe"" """ & t & """", 1, False
ElseIf GetLocale() = 1042 Then
  MsgBox "4Dir 폴더를 찾을 수 없습니다 (옮겼거나 지움)." & vbCrLf & "새 4Dir 폴더의 4Dir.vbs 를 한 번 실행해 주세요.", vbExclamation, "4Dir"
Else
  MsgBox "4Dir folder was not found (moved or deleted)." & vbCrLf & "Please run 4Dir.vbs in the new 4Dir folder once.", vbExclamation, "4Dir"
End If
'''


def _pin_home(vbs, ico):
    """0.9.127: 작업표시줄 고정이 새 버전 폴더·폴더 이동에도 안 깨지게 — 버전과 상관없는 고정 위치(%LOCALAPPDATA%\\4Dir\\pin)에
    실행기·아이콘을 두고, 켤 때마다 '지금 4Dir.vbs 위치'만 갱신. 실패하면 (None, None) → 예전처럼 폴더 안 것을 씀.
    (문의: 고정 아이콘이 흰 문서로 바뀜 = 고정한 폴더의 아이콘 파일이 사라진 것, 11/9 재현)"""
    try:
        # 빌드 3 (11/10 실측): %LOCALAPPDATA%\4Dir\pin 은 회사 보안 규칙에 걸림 — 탐색기·작업 표시줄이 띄운 wscript 가
        # 'AppData\Local\<폴더>' 스크립트를 '찾을 수 없음'으로 막음. 사용자별 프로그램 표준 위치 Programs 아래는 됨
        home = pinfix.pin_dir()
        os.makedirs(home, exist_ok=True)

        def put_file(name, data):   # 내용이 같으면 다시 쓰지 않음 (파일을 매번 새로 만들지 않게)
            p = os.path.join(home, name)
            try:
                with open(p, "rb") as f:
                    if f.read() == data:
                        return p
            except OSError:
                pass
            with open(p, "wb") as f:
                f.write(data)
            log.info("작업표시줄 고정용 파일 갱신 %s", p)
            return p
        stub = put_file("4Dir_pin.vbs", PIN_STUB.format(ver=QE_VERSION).replace("\n", "\r\n").encode("utf-16"))
        put_file("install.txt", (vbs + "\r\n").encode("utf-16"))
        pico = None
        if ico:
            with open(ico, "rb") as f:
                pico = put_file("4Dir.ico", f.read())
        return stub, pico
    except Exception:
        log.exception("작업표시줄 고정용 고정 위치 준비 실패 — 폴더 안 실행기 사용")
        return None, None


# 0.9.136 빌드 2 (받은 문의 11/13 'vbs 실행기 고정이 안 켜져 4Dir.exe 로 바꿔도 다시 vbs 로'): 4Dir.exe 실행기(1.2.0~)로 켰는지
#   실행기가 QE_LAUNCHED_BY=exe:<4Dir.exe 경로> 를 넘김 → 고정·고정 고치기를 exe 로. 자식 프로그램에 안 넘기게 지움
LAUNCH_EXE = ""
_lb = os.environ.pop("QE_LAUNCHED_BY", "")
if _lb.lower().startswith("exe:") and os.path.isfile(_lb[4:]):
    LAUNCH_EXE = _lb[4:]
log.info("시작 방법: %s", ("4Dir.exe " + LAUNCH_EXE) if LAUNCH_EXE else "vbs 또는 직접")


def set_taskbar_relaunch(w):
    """창에 '다시 실행할 명령'을 달아 둠 → 작업표시줄에 고정하면 4Dir.vbs + 4Dir 아이콘으로 고정됨 (윈도우 표준 방식)
    0.9.127: 고정 대상 = %LOCALAPPDATA%\\4Dir\\pin 의 실행기·아이콘 (_pin_home)"""
    if datadir.PACKAGED:   # 0.9.114 빌드 2: 스토어판은 윈도우가 앱 정보로 고정 (vbs 없음)
        return
    try:
        from win32com.propsys import propsys, pscon
        import pythoncom
        vbs = os.path.join(os.path.dirname(BIN_DIR), "4Dir.vbs")
        if not os.path.exists(vbs):
            log.info("작업표시줄 고정 정보 건너뜀: 실행기 없음 %s", vbs)
            return
        wscript = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wscript.exe")
        cmd = f'"{wscript}" "{vbs}"'
        try:
            ico = _app_ico()
        except Exception:
            log.exception("아이콘 파일 만들기 실패")
            ico = None
        stub, pico = _pin_home(vbs, ico)
        if stub:
            cmd = f'"{wscript}" "{stub}"'
            ico = pico or ico
        if LAUNCH_EXE:   # 0.9.136 빌드 2: 4Dir.exe 로 켰으면 고정도 4Dir.exe (vbs 실행기가 안 켜지는 PC)
            cmd = f'"{LAUNCH_EXE}"'
        store = propsys.SHGetPropertyStoreForWindow(int(w.winId()), propsys.IID_IPropertyStore)

        def put(key, val):
            store.SetValue(key, propsys.PROPVARIANTType(val, pythoncom.VT_LPWSTR))
        put(pscon.PKEY_AppUserModel_ID, APP_ID)
        put(pscon.PKEY_AppUserModel_RelaunchCommand, cmd)
        put(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, "4Dir")
        if ico:
            put(pscon.PKEY_AppUserModel_RelaunchIconResource, ico + ",0")
        store.Commit()
        log.info("작업표시줄 고정 정보 설정: %s (아이콘 %s)", cmd, ico)
    except Exception:
        log.exception("작업표시줄 고정 정보 설정 실패")

import backup  # noqa: E402  (v0.9.94 설정 가져오기 — 준비된 백업을 설정 읽기 전에 바꿔 넣음)
RESTORED = backup.apply_pending(DATA_DIR)
import carryover  # noqa: E402  (v0.9.87 새 버전 폴더 첫 실행 때 이전 버전 설정 가져오기 — 설정 읽는 모듈보다 먼저)
if not datadir.PACKAGED:   # 스토어판은 설정이 버전 폴더 밖이라 이어받기 필요 없음
    carryover.run(BIN_DIR)
import shellops  # noqa: E402  (로그 설정 뒤에 import)
import favorg  # noqa: E402
import favorites  # noqa: E402
import frecent  # noqa: E402  0.9.116 자주 간 폴더
import imginspect  # noqa: E402  0.9.116 그림 자세히 보기·스포이트·두 그림 비교
import sequence  # noqa: E402  0.9.116 연번 그림 묶기·재생·MP4/GIF
import sheets  # noqa: E402  0.9.116 스프라이트 시트·자르기·밀착 인화
import pdftools  # noqa: E402  0.9.116 PDF 합치기·나누기·그림→PDF·쪽 수
import pdfedit  # noqa: E402  0.9.122 PDF 편집 (쪽 돌리기·지우기·순서·끼워 넣기 + 펜·형광펜·글상자 주석)
import datefolders  # noqa: E402  0.9.116 날짜별 폴더 정리
import oplog  # noqa: E402  0.9.116 작업 기록 보기
import gitstat  # noqa: E402  0.9.116 Git 상태 (SVN 과 같은 자리)
import grepsearch  # noqa: E402  0.9.116 파일 내용 찾기
import doctext  # noqa: E402  0.9.145 문서에서 글자 꺼내기 (엑셀·워드·한글·PDF)
import winsearch  # noqa: E402  0.9.145 윈도우 검색 색인으로 문서 내용 찾기
import locksmith  # noqa: E402  0.9.116 파일을 잡고 있는 프로그램
import textdiff  # noqa: E402  0.9.116 두 글자 파일 비교
import imgedit  # noqa: E402  0.9.118 그림 편집 창
imgedit.NEW_CAPTURE = lambda ed: imgedit_new_capture(ed)   # (아래에 정의 — 누를 때 찾음) 0.9.178 빌드 2 그리기 창 [+ 새 캡처]
imgedit.LAST_DIR = (lambda: SETTINGS["imgedit_last_dir"], lambda d: SETTINGS.__setitem__("imgedit_last_dir", d))   # 0.9.173 빌드 9 다른 이름으로 저장 = 마지막 저장 폴더
import fileutil  # noqa: E402  0.9.116 링크·경로 형식·구조만 복사·나누기/합치기
import session  # noqa: E402
import ui_parts  # noqa: E402
import keymap  # noqa: E402
import search_index  # noqa: E402
import svnstat  # noqa: E402
import menuprobe  # noqa: E402  (0.9.169 느린 우클릭 셸 확장 재기)
import menuwarm  # noqa: E402  (0.9.170 동기화 폴더 우클릭 메뉴 미리 데우기·4Dir 메뉴 먼저)
import menukeep  # noqa: E402  (0.9.172 빌드 10 우클릭 도우미 붙잡아 두기)
import menuhost  # noqa: E402  (0.9.171 기다리지 않는 우클릭 — 윈도우 메뉴는 메뉴 전용 스레드에서)
import menublock  # noqa: E402  (0.9.171 빌드 2 우클릭 메뉴 항목 끄기 — 4Dir 안에서만)
import stacksample  # noqa: E402  (0.9.171 빌드 1 느린 순간 기록 — 0.5초 넘게 묶인 스레드의 네이티브 스택 표본 → 느린 DLL 이름)
stacksample.configure(LOG_DIR, own_dirs=(sys.base_prefix, sys.prefix, os.path.dirname(sys.executable), os.path.dirname(BIN_DIR)),
                      ui_tid=threading.main_thread().native_id)
menuhost.shellops.STAGE[0] = stacksample.set_stage   # (shellops 이름은 아래에서 가져옴)
import thumbs  # noqa: E402
import shellprops  # noqa: E402  (v0.9.75 정렬용 셸 속성)
import propcols  # noqa: E402  (0.9.147 자세히 보기 윈도우 속성 열)
import vfiles  # noqa: E402  (v0.9.75 아웃룩 첨부 등 가상 파일 끌어 놓기)
import olehook  # noqa: E402  (v0.9.78 끌어 놓기 원래 데이터 직접 받기 — 웹 아웃룩 본문 이미지·여러 개)
import overlays  # noqa: E402
import i18n  # noqa: E402
import foldersize  # noqa: E402  (v0.9.89 폴더 크기)
import labels  # noqa: E402  (v0.9.89 색 라벨·탭 색)
import cloud  # noqa: E402  (v0.9.94 원드라이브 등 동기화 폴더 상태 열)
import palette  # noqa: E402  (v0.9.89 명령 찾기)
import hashview  # noqa: E402  (v0.9.89 확인값 SHA256)
import dupes  # noqa: E402  (빌드 20 중복 파일 찾기)
import archives  # noqa: E402  (빌드 20 압축 파일을 폴더처럼)
import video  # noqa: E402  (빌드 21 미리보기 동영상 — 부품은 처음 고를 때 불러옴)
import contentcmp  # noqa: E402  (v0.9.107 두 칸 비교 — 내용까지)
import memo  # noqa: E402  (v0.9.108 메모 창)
import devices  # noqa: E402  (v0.9.108 빌드 4 휴대폰 등 드라이브 글자 없는 장치)
# 0.9.109 빌드 3 (사용자 11/6 '추가 기능 전부'): 경쟁 앱 조사 후보 10개
import hexview  # noqa: E402  글자·16진수 보기 (F3)
import syncdirs  # noqa: E402  폴더 맞추기
import winhook  # noqa: E402  Win+E 로 4Dir
import ptlink  # noqa: E402  0.9.119 PowerToys 로 Win+E (26H2)
import imgbatch  # noqa: E402  그림 일괄 크기·형식
import spacemap  # noqa: E402  디스크 사용량 트리맵
import tags  # noqa: E402  태그·가상 그룹
import fileattrs  # noqa: E402  날짜·속성 일괄
import userbtns  # noqa: E402  사용자 단추
import shellnew  # noqa: E402  0.9.130 윈도우 '새로 만들기' 형식을 기능으로 (단축키·My메뉴·기능 검색)
import ftpfs  # noqa: E402  FTP (archives 를 거쳐 폴더처럼)
import calc  # noqa: E402  0.9.111 계산기 (일반·회계·공학·단위)
import mediaedit  # noqa: E402  0.9.111 동영상·GIF 편집 (ffmpeg)
import toolicons  # noqa: E402  0.9.111 빌드 4 도구 아이콘
# 0.9.116 새 모듈 아이콘 (우클릭 윈도우 메뉴에서도 쓰게)
toolicons.register("imginspect", imginspect.tool_icon)
toolicons.register("imgcompare", imginspect.compare_icon)
toolicons.register("sequence", sequence.tool_icon)
toolicons.register("sheetpack", sheets.pack_icon)
toolicons.register("sheetslice", sheets.slice_icon)
toolicons.register("contact", sheets.contact_icon)
toolicons.register("pdf", pdftools.tool_icon)
toolicons.register("datefolders", datefolders.tool_icon)
toolicons.register("oplog", oplog.tool_icon)
toolicons.register("imgedit", imgedit.tool_icon)
imginspect.PREF_GET = lambda k, d=None: SETTINGS.data.get(k, d)   # 0.9.118 미리보기 상세보기 열림 상태 기억
imginspect.PREF_SET = lambda k, v: SETTINGS.__setitem__(k, v)
toolicons.register("grep", grepsearch.grep_icon)
toolicons.register("lock", locksmith.lock_icon)
toolicons.register("diff", textdiff.diff_icon)
toolicons.register("link", fileutil.link_icon)
toolicons.register("split", fileutil.split_icon)
import pinfix  # noqa: E402  0.9.112 고정 바로가기 새 버전 폴더로
import gdrive  # noqa: E402  0.9.114 구글 드라이브 백업
import envdiag  # noqa: E402  0.9.178 빌드 3 문제 보고용 PC 환경 정보 (원드라이브·디스크 종류·백신·로그인 뒤 시간)
import funcdesc  # noqa: E402  0.9.113 빌드 2 기능 설명 (메뉴 풍선 도움말·기능 검색)
import fileicons  # noqa: E402  0.9.112 exe 등 파일마다 다른 아이콘


def ti(label, name):
    """우클릭(윈도우 메뉴) 항목 글자 + 도구 아이콘 (0.9.111 빌드 4)"""
    return {"t": label, "bmp": toolicons.hbitmap(name), "ico": name}   # ico: 0.9.170 4Dir 메뉴 먼저(QMenu)용


TOOL_ICON_KEYS = [("계산기", "calc"), ("폴더 맞추기", "sync"), ("디스크 사용량 트리맵", "treemap"), ("FTP 연결", "ftp"),
                  ("태그로 보기", "tag"), ("가상 그룹", "group"), ("My메뉴 편집", "userbtn"), ("중복 파일 찾기", "dupes"),
                  ("하위 폴더 펼쳐 보기", "flat"), ("두 칸 비교", "compare"), ("패턴으로 고르기", "pattern"), ("이름 일괄 변경", "rename"),
                  ("Explorer Check", "check"), ("기능 검색", "palette")]


ACTION_ICONS = {"toggle_calc": "calc", "sync_dirs": "sync", "space_map": "treemap", "ftp_connect": "ftp", "find_dupes": "dupes",
                "flat_view": "flat", "compare": "compare", "same_folder": "compare", "select_pattern": "pattern", "batch_rename": "rename",
                "explorer_check": "check", "palette": "palette", "user_buttons": "userbtn", "img_batch": "imgbatch", "file_attrs": "attrs",
                "sha256": "sha", "view_file": "hexview",
                "cap_region": "capture", "cap_scroll": "capture", "cap_last": "capture", "cap_color": "capture", "cap_pin": "capture"}   # 0.9.173 빌드 3


def action_icon(a):
    """0.9.113 기능 id → 아이콘 (My메뉴·기능 고르기). 없으면 None"""
    try:
        if a in ACTION_ICONS:
            return toolicons.icon(ACTION_ICONS[a], 16)
        if a == "toggle_memo":
            return memo_icon()
        if a.startswith("layout_") and a != "layout_custom":
            return layout_icon(a[7:])
        if a == "layout_custom":
            return layout_icon("4")
        if a == "toggle_preview":
            return preview_icon()
        if a == "toggle_chips":
            return chips_icon()
        if a == "rename":
            return toolicons.icon("rename", 16)
        if a.startswith("newf."):   # 0.9.130 새로 만들기 = 그 형식 아이콘
            return shellops.icon_for("x" + a[4:], False, 16)
        n = toolicons.action_name(a)   # 0.9.116 빌드 2 (게시판: My메뉴 4Dir 기능 단추에 아이콘 없음)
        if n:
            return toolicons.icon(n, 16)
        return app_icon_small()   # 그래도 없으면 4Dir 아이콘 (빈 단추 없게)
    except Exception:
        log.exception("기능 아이콘 %s", a)
    return None


def app_icon_small():
    ic = QtGui.QIcon(os.path.join(BIN_DIR, "4Dir.ico"))
    return ic if not ic.isNull() else None


userbtns.ACTION_ICON = action_icon


# 0.9.116 빌드 2 — 깃허브 이슈 #9 (도구 ▸ 창 저장/불러오기 하위 메뉴가 안 펼쳐짐, QMenu already deleted)
# 원인(재현 qe195): PySide6 6.11 에서 m.addMenu("이름") 이 돌려준 하위 메뉴가 파이썬 소유로 잡힘.
# 'sm.aboutToShow.connect(lambda: fill(sm))' 처럼 자기 신호가 자기를 잡으면 순환 참조 → 파이썬 메모리 정리(gc)가 돌 때
# 실제 메뉴까지 지워짐 (gc.collect() 한 번에 isValid False 확인). 기능 검색이 모은 하위 메뉴 항목(QAction)도 같은 이유로 지워졌음.
# → 이름으로 만드는 하위 메뉴는 부모 메뉴를 주고 직접 만들어 붙임 (부모가 지움 = 윈도우·Qt 기본과 같음). 모든 메뉴에 한 번에 적용.
_QMENU_ADD = QtWidgets.QMenu.addMenu


def _qmenu_add(self, *a):
    if a and isinstance(a[-1], str) and (len(a) == 1 or (len(a) == 2 and isinstance(a[0], QtGui.QIcon))):
        sm = QtWidgets.QMenu(a[-1], self)
        if len(a) == 2:
            sm.setIcon(a[0])
        _QMENU_ADD(self, sm)
        return sm
    return _QMENU_ADD(self, *a)


QtWidgets.QMenu.addMenu = _qmenu_add


class _MenuTipFilter(QtCore.QObject):
    """메뉴 풍선 도움말: 설명이 있는 항목만 (Qt 기본은 설명 없으면 항목 이름을 또 보여 줌)"""

    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.ToolTip and isinstance(obj, QtWidgets.QMenu):
            a = obj.actionAt(ev.pos())
            tip = a.property("qe_tip") if a is not None else None
            if tip:
                QtWidgets.QToolTip.showText(ev.globalPos(), tip, obj, obj.actionGeometry(a))
            else:
                QtWidgets.QToolTip.hideText()
            return True
        return False


_MENU_TIP_FILTER = None


def set_menu_tips(m):
    """0.9.113 빌드 2 (사용자 11/6 '각 메뉴에도 툴팁, 무슨 기능인지 모르겠다'): 메뉴 항목에 한 줄 설명 (하위 메뉴까지)"""
    global _MENU_TIP_FILTER
    if _MENU_TIP_FILTER is None:
        _MENU_TIP_FILTER = _MenuTipFilter(QtWidgets.QApplication.instance())
    if not m.property("qe_tips"):
        m.setProperty("qe_tips", True)
        m.installEventFilter(_MENU_TIP_FILTER)
    for a in m.actions():
        if a.isSeparator():
            continue
        tip = funcdesc.tip_for(a.text(), keymap.LABEL)
        a.setProperty("qe_tip", tip or None)
        if a.menu() is not None and a.menu() is not m:
            set_menu_tips(a.menu())


def set_menu_icons(m):
    """Qt 메뉴(도구 메뉴 등) 항목 앞 글자로 도구 아이콘 붙임"""
    keys = [(T(k).replace("&", ""), n) for k, n in TOOL_ICON_KEYS]
    for a in m.actions():
        t = a.text().split("\t")[0].replace("&", "")
        for k, n in keys:
            if t.startswith(k):
                a.setIcon(toolicons.icon(n, 16))
                break
DEV_MIME = "application/x-4dir-devpaths"   # 휴대폰 안 항목 끌기 (파일 주소가 없어 4Dir 안에서만)
DEV_CLIP = {"paths": None, "cut": False, "seq": -1}   # 휴대폰 항목 복사/잘라내기 — 4Dir 안 붙여넣기용 (윈도우 클립보드엔 셸 데이터로도 넣음)
RDRAG = {"on": False, "end": 0.0}   # 0.9.179 빌드 3 (사용자 건의 12/14): 4Dir 에서 오른쪽 버튼으로 끌기 시작함 → 놓을 때 복사·이동 메뉴
DEV_DRAG = {"paths": None}   # 4Dir 에서 끌기 시작한 휴대폰 항목 (4Dir 칸에 놓으면 이것으로 복사)
DEV_LIST = {"busy": False, "again": False}   # 0.9.181 빌드 1: 장치 목록을 뒤에서 읽는 중인가 / 읽는 동안 또 바뀌었나


class DevSig(QtCore.QObject):
    """휴대폰 작업이 끝남(작업 스레드) → 화면 스레드에서 그 폴더를 보고 있는 칸 다시 읽기"""
    done = QtCore.Signal(str, bool, str, str)   # 다시 읽을 경로, 됐는지, 오류, 새로 생긴 이름(편집할 것)
    listed = QtCore.Signal(object, object)   # 0.9.181 빌드 1: 뒤에서 읽은 장치 목록 (창, 이름 묶음)

    def __init__(self):
        super().__init__()
        self.done.connect(self._apply, Qt.QueuedConnection)
        self.listed.connect(self._listed, Qt.QueuedConnection)

    def _listed(self, w, now):
        DEV_LIST["busy"] = False
        if w in WINDOWS:
            w._devices_listed(now)
        if DEV_LIST["again"] and WINDOWS:   # 읽는 동안 또 바뀜 → 한 번 더
            DEV_LIST["again"] = False
            WINDOWS[0]._devices_changed()

    def _apply(self, path, ok, err, edit):
        n = 0
        for w in list(WINDOWS):
            for p in w.panes:
                for v in p.views():
                    if v.path == path:
                        if edit and ok:
                            v.pending_edit = edit
                        v.reload("dev")
                        n += 1
                        if not ok and err:
                            v.status.emit("⚠ " + err)
        log.info("장치 작업 끝 → 칸 %d개 다시 읽음 (ok=%s)", n, ok)
        if n and ok:   # 빌드 18: 휴대폰(MTP)은 새 파일이 목록에 늦게 나옴(바로 읽으면 빠짐, qe177 실측) → 1.5초 뒤 한 번 더
            QtCore.QTimer.singleShot(1500, lambda: [v.reload("dev2") for w in list(WINDOWS) for p in w.panes for v in p.views() if v.path == path])


DEV_SIG = DevSig()


class QueueSig(QtCore.QObject):
    """복사 대기열이 바뀜 (빌드 20) — 작업 스레드에서 와도 화면 스레드에서 단추를 고침"""
    changed = QtCore.Signal()


QUEUE_SIG = QueueSig()
shellops.on_queue_change[0] = QUEUE_SIG.changed.emit
MEMOS = None   # memo.MemoStore — 첫 메모 창을 열 때 만듦 (모든 창 공용)
MEMO_WIN = None   # 빌드 8: 메모 창은 4Dir 창 밖 따로 창 하나 (모든 창 공용)
CALC_WIN = None   # 0.9.111 계산기 창 (모든 창 공용)
def preview_showing():
    """0.9.147: 미리보기가 지금 보이는가 (붙인 칸이든 따로 창이든)"""
    if not SETTINGS["preview_pane"] or PREVIEW_WIN is None:
        return False
    if SETTINGS["preview_dock"]:
        return PREVIEW_WIN.pane.isVisible()
    return PREVIEW_WIN.isVisible()


PREVIEW_WIN = None   # 빌드 18: 미리보기도 4Dir 창 밖 따로 창 하나 (모든 창 공용, 마지막으로 쓴 창의 고른 파일)


def memo_store():
    global MEMOS
    if MEMOS is None:
        MEMOS = memo.MemoStore(DATA_DIR)
        MEMOS.remind.connect(_memo_remind)
    return MEMOS


def _memo_remind(m):
    """메모 알림 시각 (빌드 13): 메모 창을 앞으로 + 그 메모 강조 + 작업 표시줄 깜빡임 + 알림 줄"""
    w = MEMO_WIN.main if MEMO_WIN is not None and MEMO_WIN.main in WINDOWS else (WINDOWS[0] if WINDOWS else None)
    if w is None:
        return
    w.set_memo(True)
    MEMO_WIN.bring_front()
    MEMO_WIN.panel.reveal(m["id"])
    QtWidgets.QApplication.alert(MEMO_WIN, 0)
    w.show_notice(T("⏰ 메모 알림: {0}").format(m.get("title") or ""), sticky=True)


class TipGate(QtCore.QObject):
    """풍선 도움말 끄기 (빌드 13 사용자: 모든 기능에 툴팁 + 옵션에서 끌 수 있게). 도구줄 » 단추(Qt 가 만듦)에도 설명"""

    LAG_SEC = 1.0   # 0.9.163 빌드 2 느린 입력 기록 (사용자 11/30 '왼쪽 누를 때 가끔 몇 초' + '오른쪽 눌렀을 때도 재라')
    LAG_KINDS = {QtCore.QEvent.MouseButtonPress: "누름", QtCore.QEvent.MouseButtonRelease: "뗌",
                 QtCore.QEvent.MouseButtonDblClick: "두 번 누름", QtCore.QEvent.ContextMenu: "우클릭 메뉴",
                 QtCore.QEvent.KeyPress: "키", QtCore.QEvent.Wheel: "휠"}
    _lag = None

    def _lag_start(self, obj, ev):
        """입력 하나가 들어오면 시각을 적고, 이벤트 처리가 끝나 다시 돌아오는 순간(0초 타이머) 걸린 시간을 잼.
        입력 때만 재므로 가만히 있을 땐 아무것도 안 함. 1초 넘으면 4Dir.log 에 '느린 입력' 한 줄"""
        kind = self.LAG_KINDS[ev.type()]
        if ev.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseButtonDblClick):
            b = ev.button()
            kind = ("왼쪽 " if b == Qt.LeftButton else "오른쪽 " if b == Qt.RightButton else "가운데·옆 ") + kind
        elif ev.type() == QtCore.QEvent.KeyPress:
            kind += " " + QtGui.QKeySequence(ev.keyCombination()).toString()
        self._lag = (time.perf_counter(), kind, type(obj).__name__, obj.objectName())
        QtCore.QTimer.singleShot(0, self._lag_done)

    def _lag_done(self):
        lag, self._lag = self._lag, None
        if not lag:
            return
        dt = time.perf_counter() - lag[0]
        if dt >= self.LAG_SEC:
            log.warning("느린 입력 %.1f초: %s (%s%s)", dt, lag[1], lag[2], f" {lag[3]}" if lag[3] else "")

    _side_t = 0.0

    def eventFilter(self, obj, ev):
        if self._lag is None and ev.type() in self.LAG_KINDS and isinstance(obj, QtWidgets.QWidget):
            self._lag_start(obj, ev)
        if ev.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick) and isinstance(obj, QtWidgets.QWidget) and ev.button() in (Qt.BackButton, Qt.ForwardButton)                 and time.perf_counter() - self._side_t > 0.05:   # 0.9.163 빌드 3 진단: 본창 필터가 처리하면 여기까지 안 옴 → 이 줄 = 받았는데 처리 못 한 것
            self._side_t = time.perf_counter()
            win = obj.window() if isinstance(obj, QtWidgets.QWidget) else None
            log.info("사이드 버튼 받았지만 4Dir 뒤로/앞으로 처리 안 됨: %s (위젯 %s, 창 %s, 열린 팝업 %s)", "뒤로" if ev.button() == Qt.BackButton else "앞으로",
                     type(obj).__name__, type(win).__name__ if win is not None else type(obj).__name__,
                     type(QtWidgets.QApplication.activePopupWidget()).__name__ if QtWidgets.QApplication.activePopupWidget() else "없음")
        if ev.type() == QtCore.QEvent.MouseButtonRelease and DEFER_ACT["win"] is not None and ev.button() == Qt.LeftButton:
            w, DEFER_ACT["win"] = DEFER_ACT["win"], None   # 0.9.163 빌드 9: 뒤 창 항목을 누르고 끌지 않고 뗌 → 이제 앞으로 (탐색기처럼)
            log.info("뒤 창 항목 뗌(끌지 않음) → 앞으로")
            QtCore.QTimer.singleShot(0, lambda: (w.raise_(), w.activateWindow()) if w in WINDOWS else None)
        if ev.type() == QtCore.QEvent.ToolTip:
            if not SETTINGS["tooltips"]:
                return True
            if isinstance(obj, QtWidgets.QToolButton) and obj.objectName() == "qt_toolbar_ext_button" and not obj.toolTip():
                obj.setToolTip(T("가려진 메뉴 더 보기"))
        elif ev.type() == QtCore.QEvent.DragEnter and isinstance(obj, QtWidgets.QWidget):   # 0.9.160 b1 진단: 엣지 다운로드 목록 끌기 X (사용자 11/29) — 어느 위젯이 받는지
            md = ev.mimeData()
            log.info("끌기 진단 위젯 %s(%s) 부모 %s 형식=%s 주소=%s 가능=%s 제안=%s",
                     type(obj).__name__, obj.objectName(), type(obj.parent()).__name__, list(md.formats())[:10],
                     [u.toString()[:120] for u in md.urls()[:2]], int(ev.possibleActions().value if hasattr(ev.possibleActions(), "value") else ev.possibleActions()),
                     int(ev.proposedAction().value if hasattr(ev.proposedAction(), "value") else ev.proposedAction()))
        return False


TIP_GATE = TipGate()
DEFER_ACT = {"win": None}
LAST_OPEN = {"t": 0.0}
BOOT = {"t0": 0.0, "prev": 0.0, "done": False}   # 0.9.165 빌드 1: 시작 단계별 시간 (받은 문제 보고 12/2 '아이콘 눌러 시작할 때 느림')


def boot_step(name):
    """시작 단계 시간 기록 — 단계 사이가 오래 걸린 곳을 로그로 찾기 위함 (첫 창이 다 뜬 뒤로는 안 찍음)"""
    if BOOT["done"] or not BOOT["t0"]:
        return
    now = time.perf_counter()
    d = (now - BOOT["prev"]) * 1000
    BOOT["prev"] = now
    (log.warning if d >= 1000 else log.info)("시작 단계 %s %.0fms (누적 %.0fms)", name, d, (now - BOOT["t0"]) * 1000)   # 0.9.164 빌드 1: 마지막으로 파일을 연 때 (이름 고치기 진단 기록용)   # 0.9.163 빌드 9: 뒤에 있던 창의 항목을 눌러 아직 앞으로 안 올린 창 (끌기 시작하면 None — 끌어 놓는 동안·뒤에도 안 올림)
from i18n import T  # noqa: E402  (화면 문구 번역)
RTL = i18n.is_rtl()  # 0.9.162 오른쪽→왼쪽 언어(아랍어·우르두어) — 화면 좌우 뒤집힘

VIEW_KEYS = {}   # 파일 목록 단축키 {키: 기능} — Main.apply_keys 가 채움


def key_text(action):
    """기능의 지금 단축키(사용자 설정 반영) 첫 번째 → 화면 글자 (없으면 '')"""
    ks = keymap.current(SETTINGS["keys"]).get(action) or []
    # 탐색기 표기처럼 Return → Enter
    return QtGui.QKeySequence(ks[0]).toString(QtGui.QKeySequence.NativeText).replace("Return", "Enter") if ks else ""


def mlabel(text, action=None, mn=None):
    """메뉴 글자: 탐색기처럼 '새 폴더(N)' 밑줄 글자 + 오른쪽에 단축키 (10/8 사용자 요청).
    밑줄 글자 '(&N)' 는 탐색기가 그렇게 쓰는 한·중·일 언어에서만"""
    if mn and i18n.lang in ("ko", "ja", "zh_CN", "zh_TW"):
        text = f"{text}(&{mn})"
    k = key_text(action) if action else ""
    return f"{text}\t{k}" if k else text

THIS_PC = "내 PC"
HIDDEN_MASK = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
WATCH_DELAY_MS = 500

# 전역 보기 옵션 (모든 칸 공통)
OPTS = {"show_hidden": False, "show_ext": True, "checkboxes": False,
        "date_folders_first": False,
        "date_groups": False,   # v0.9.90 날짜별로 묶기 (오늘·어제·이번 주…, 윈도우 탐색기 '그룹화' 와 같게)
        "type_groups": False,   # 빌드 17 형식별로 묶기 (폴더·JPG·PNG…) — 날짜별 묶기와 둘 중 하나
        "type_chips": True,     # 빌드 17 칸 위 형식 단추 줄 [전체][폴더][JPG][PSD]… 누르면 그 형식만
        "chips_global": True,   # 0.9.122 사용자 11/10: 형식 단추를 칸마다 말고 맨 위 한 줄로 → 모든 칸에 같이 적용 (끄면 칸마다)
        "chip_counts": False,   # 0.9.122 사용자 11/10: 단추에 개수 표시 (기본 안 씀)
        "type_badges": True,    # 빌드 17 아이콘 보기 그림 미리보기 왼쪽 위 형식 딱지 (PSD·PNG·GIF…)
        "folder_covers": True,  # 빌드 17 아이콘 보기 폴더에 안에 든 첫 그림을 겹쳐 보여 줌 (네트워크 드라이브 제외)
        "svn_status": True,
        "thumbnails": True,
        "vcs_overlay": True}   # vcs_overlay = SVN 아닌 폴더에서 윈도우 겹침 아이콘(Git·Perforce 등) 표시   # thumbnails = 아이콘 보기에서 그림 미리보기 / 날짜 정렬 때 폴더를 위로 모을지 (기본: 섞어서 날짜순 = 윈도우와 같음)
NPANES = 6   # 단축키로 바로 가는 칸 수 (위 줄 0,1,4 / 아래 줄 2,3,5). 칸은 배치에 쓰일 때 만듦 (0.9.184 — 전엔 시작할 때 6칸 모두)
MAX_COLS, MAX_ROWS = 5, 4   # 직접 지정 최대 가로 5 x 세로 4 = 20칸
# 칸별 보기 방식
BOLD_SLACK = 8   # 0.9.175 빌드 9 토론 #34: 굵은 이름은 고른 상태로 그릴 때 몇 px 더 필요 (q34 캡처 실측)
LIST_MAX_W = 360   # 0.9.149 토론 #13: 목록 보기 한 칸 최대 폭 (더 긴 이름은 … — 탐색기도 아주 긴 이름은 줄임)
VIEW_MODES = [("details", T("자세히"), 16), ("list", T("목록"), 16), ("small", T("작은 아이콘"), 16),
              ("medium", T("보통 아이콘"), 48), ("large", T("큰 아이콘"), 96), ("xlarge", T("아주 큰 아이콘"), 256)]
MODE_PX = {k: px for k, _, px in VIEW_MODES}
# 0.9.161 끌어 온 파일을 놓으면 그 파일들을 인자로 실행하는 파일 (탐색기와 같음 — 사용자 11/29 SURV_upload_art.bat)
RUN_DROP_EXT = {".exe", ".bat", ".cmd", ".com", ".vbs", ".js", ".wsf", ".lnk"}
# 정렬 기준 메뉴 (v0.9.75 사용자 의견 — 탐색기 순서). 10 이상 = 열이 없는 정렬(셸 속성, shellprops.py), 4 = 위치 열
SORT_COLS = [(0, T("이름")), (5, T("날짜")), (2, T("유형")), (3, T("크기")), (6, T("길이")), (7, T("만든 날짜")),
             (1, T("수정한 날짜")), (4, T("파일 위치")), (8, T("미디어 작성 날짜")), (9, T("사진 크기")), (12, T("별점")), (13, T("쪽 수"))]
# v0.9.76: 정렬 기준 = 열 번호 (열 5~9 추가, 머리글 우클릭으로 보이기). 0.9.75 에 저장된 열 없는 정렬 번호 10~14 → 새 열 번호
OLD_SORT = {}   # 0.9.138 빌드 5: 13 = 쪽 수 열 · 14 = 특성 열이라 13→8·14→9 변환도 뺌 (0.9.75 는 공개 안 함) · 0.9.116: 12 는 이제 별점 열 (12→7 변환은 공개 안 한 0.9.75 것이라 뺌)
#   # 0.9.109: 11 은 이제 태그 열   # v0.9.94: 10 은 이제 상태 열 — 0.9.75(공개 안 함) 의 10(날짜) 변환은 뺌
PROP_SORTS = {5: "item_date", 6: "duration", 8: "media_date", 9: "pixels", 13: "pages"}   # 뒤에서 셸 속성을 읽어야 하는 정렬
PROP_COLS = {5: "item_date", 6: "duration", 8: "media_date", 9: "dims", 13: "pages"}       # 그 값을 보여 주는 열
OPT_COLS = [10, 1, 2, 14, 3, 5, 6, 7, 8, 9, 11, 12, 13]   # 14 = 특성 (0.9.138 빌드 4, 기본 숨김)   # 12 = 별점 · 13 = 쪽 수 (0.9.116)
#   # 11 = 태그 (0.9.109)   # 10 = 상태(v0.9.94, 동기화 폴더에서만 보임 — 설정 status_col)   # 머리글 우클릭에서 켜고 끄는 열 (이름은 항상, 위치는 검색 결과에서만)
FAV = favorites.Favorites()
# 우클릭 메뉴에서 윈도우 자체의 '즐겨찾기에 추가(F)'(탐색기 빠른 실행 고정)와 헷갈리지 않게 ★QE 표시
QE_FAV = T("★ 4Dir 즐겨찾기")
QE_FAV_ADD = T("★ 4Dir 즐겨찾기에 추가")
SETTINGS = ui_parts.Settings()   # 색상·즐겨찾기 바 펼침·항상 위 (세션과 무관한 전역 설정)
if SETTINGS["private_mode"] and not os.environ.get("QE_LOG_DIR"):   # 0.9.118 기록 안 남기기 = 로그 파일도 안 씀 (시험 로그는 그대로)
    log.info("기록 안 남기기 켜짐 → 로그 파일 쓰기 끔")
    set_file_log(False)
WS_DIR = os.path.join(DATA_DIR, "workspaces")   # 이름 붙여 저장한 창 구성
SINGLE_NAME = "4Dir_single_" + os.environ.get("USERNAME", "user")   # 하나만 실행용 통신 이름
if datadir.PACKAGED:   # 0.9.114 빌드 3: 스토어판과 압축판이 같이 깔려 있어도 서로 넘기지 않게 (설정 폴더가 달라서)
    SINGLE_NAME += "_store"


SEARCH_PREFIX = "🔎 "   # 검색 결과 탭의 '경로' 표시: "🔎 검색어" (전체 검색) / "🔎 검색어 @ 폴더" (그 폴더 아래 찾기)
SEARCH = None          # search_index.SearchIndex (첫 창이 만듦, 모든 창이 같이 씀)
WINDOWS = []           # 열린 4Dir 창들 (Main). 순서 = 마지막에 쓴 창이 맨 뒤


def window_title():
    """0.9.115 (사용자 11/7 '제목 표시줄에 구글 로그인 상태인지 게스트인지'): 연결됨 = ☁ 메일 / 안 됨 = 게스트.
    구글 연결 준비(gdrive_client.json)가 없는 판이면 버전만"""
    t = f"4Dir v{QE_VERSION}"
    try:
        if gdrive.client(BIN_DIR) is None:
            return t
        acct = gdrive.account()
    except Exception:
        log.exception("제목: 구글 연결 상태 읽기 실패")
        return t
    return t + ("   ·   ☁ " + acct + " " + T("백업 중") if acct else "   ·   " + T("게스트 (구글 백업 안 함)"))


def gdrive_offer(w):
    """처음 한 번만: 구글 드라이브 백업 권유 창 (로그인 안 해도 모두 쓸 수 있음을 함께)"""
    try:
        if SETTINGS["gdrive_asked"] or gdrive.client(BIN_DIR) is None or gdrive.account():
            SETTINGS["gdrive_asked"] = True
            return None
    except Exception:
        log.exception("구글 백업 권유: 상태 읽기 실패")
        return None
    SETTINGS["gdrive_asked"] = True
    dlg = QtWidgets.QDialog(w)
    dlg.setWindowTitle(T("구글 드라이브 자동 백업 (선택)"))
    dlg.setAttribute(Qt.WA_DeleteOnClose)
    lay = QtWidgets.QVBoxLayout(dlg)
    lay.setContentsMargins(20, 18, 20, 14)
    lay.setSpacing(12)
    head = QtWidgets.QLabel(T("설정·메모를 구글 드라이브에 백업할까요?"))
    f = head.font()
    f.setPointSizeF(f.pointSizeF() + 2)
    f.setBold(True)
    head.setFont(f)
    lay.addWidget(head)
    # 빌드 3 (사용자 11/7 '줄바꿈하고 간결하게, 개발자에게는 아무것도 전송되지 않습니다 맨 앞에 ### 빨간 글씨')
    body = QtWidgets.QLabel("\n".join("• " + T(x) for x in (
        "로그인하지 않아도 4Dir 는 모두 쓸 수 있습니다.",
        "설정·메모·즐겨찾기·태그는 이 PC 에만 있어서, 포맷하거나 PC 를 바꾸면 사라집니다.",
        "로그인하면 하루 한 번 내 구글 드라이브에 백업하고, 새 PC 에서 되살립니다.")))
    body.setWordWrap(True)
    body.setFixedWidth(460)
    lay.addWidget(body)
    red = QtWidgets.QLabel("### " + T("개발자에게는 아무것도 전송되지 않습니다."))
    red.setStyleSheet("color:#d32f2f; font-weight:bold;")
    lay.addWidget(red)
    tip = QtWidgets.QLabel(T("구글 화면에서 '구글 드라이브' 항목에 꼭 체크하세요.") + "\n" + T("나중에 하려면: 설정 → 백업"))
    tip.setWordWrap(True)
    tip.setStyleSheet("color:#6b7480;")
    lay.addWidget(tip)
    row = QtWidgets.QHBoxLayout()
    row.addStretch(1)
    later = QtWidgets.QPushButton(T("나중에"))
    go = QtWidgets.QPushButton(T("구글로 로그인…"))
    go.setDefault(True)
    row.addWidget(later)
    row.addWidget(go)
    lay.addLayout(row)
    later.clicked.connect(lambda: (log.info("구글 백업 권유: 나중에"), dlg.close()))
    go.clicked.connect(lambda: (log.info("구글 백업 권유: 로그인"), dlg.close(), w.gdrive_login()))
    log.info("구글 백업 권유 창 (처음 한 번)")
    dlg.show()
    return dlg


def refresh_titles():
    t = window_title()
    for w in list(WINDOWS):
        try:
            w.setWindowTitle(t)
        except RuntimeError:
            pass
    log.info("제목 표시줄: %s", t)
SSIG = None            # 검색 색인 알림 (모든 창이 받음)
CLOSED = []            # 다른 창이 남은 채 닫힌 창들 [(시각, 연 순서, 상태)] — 한꺼번에 닫힐 때 원래 메인 고르기 · 0.9.135 Ctrl+Shift+T 로 창 다시 열기
TAB_CLOSED_AT = [0.0]  # 0.9.135 마지막으로 탭을 닫은 시각 (Ctrl+Shift+T: 창·탭 중 더 나중에 닫은 것부터)
_ORDER = [0]           # 창을 연 순서 번호
UNDO = []              # 되돌리기(Ctrl+Z) 기록 [(종류, 자료, 설명)] — 이름 바꾸기·새 폴더·이동·복사 (삭제는 휴지통에서)
SERVER = None          # 하나만 실행용 통신 (창이 아니라 프로그램 소유 → 첫 창을 닫아도 유지)
THUMBS = None          # 그림 미리보기 (thumbs.Thumbs, 처음 필요할 때 만듦, 모든 창이 같이 씀)
THUMB_MODES = ("small", "medium", "large", "xlarge")   # 미리보기를 보여줄 보기 방식 (자세히·목록은 안 함)
MODELS = []            # 미리보기 완성 알림을 받을 목록 모델들 (약한 참조 대신 닫힐 때 빠짐)
TAGS = tags.Store(os.path.join(DATA_DIR, "4Dir_tags.json"))   # 0.9.109 태그·묶음 — 4Dir 안에만 저장
VIEWMEM = frecent.ViewMem(os.path.join(DATA_DIR, "4Dir_viewmem.json"))   # 0.9.116 폴더마다 보기 기억
FRECENT = frecent.Store(os.path.join(DATA_DIR, "4Dir_frecent.json"))   # 0.9.116 자주 간 폴더 (주소줄 후보)
RATINGS = labels.Ratings(os.path.join(DATA_DIR, "4Dir_ratings.json"))   # 0.9.116 별점 1~5
LABELS = labels.Store(os.path.join(DATA_DIR, "4Dir_labels.json"))   # 색 라벨 (v0.9.89) — 4Dir 안에만 저장
import colorrules  # noqa: E402  0.9.127 빌드 5 파일 색 규칙
COLOR_RULES = colorrules.Rules()
COLOR_RULES.load(SETTINGS["color_rules"])


def thumbs_service():
    global THUMBS
    if THUMBS is None:
        THUMBS = thumbs.Thumbs()
        THUMBS.ready.connect(_thumb_ready)
        if not SETTINGS["search_index"]:
            THUMBS.set_lite(True)   # 0.9.158 빌드 4 가볍게 쓰기 보관 상한
        try:   # 빌드 6: 폴더 표지 바탕 = 윈도우 폴더 아이콘 (탐색기처럼) — 화면 스레드에서 한 번
            thumbs.set_folder_base(shellops.icon_for("folder", True, 256).pixmap(256, 256).toImage())
        except Exception:
            log.exception("폴더 아이콘 바탕 못 받음")
    return THUMBS


OVL = None            # 버전 관리 표시(윈도우 겹침 아이콘) overlays.Overlays


def overlay_service():
    global OVL
    if OVL is None:
        OVL = overlays.Overlays()
        OVL.ready.connect(_ovl_ready)
        if not SETTINGS["search_index"]:
            OVL.set_lite(True)
    return OVL


def apply_lite_caches(on):
    """0.9.158 빌드 4 (사용자 11/28 '가볍게 198MB 더 줄이기' → 2): 그림 미리보기·겹침 아이콘 보관 상한을 가볍게/보통으로, 줄일 땐 바로 비움"""
    thumbs.set_limits(on)
    if THUMBS is not None:
        THUMBS.set_lite(on)
    if OVL is not None:
        OVL.set_lite(on)
    mem_report("가볍게 쓰기 " + ("켬" if on else "끔"))


def mem_report(why=""):
    """0.9.158 빌드 4: 메모리 쓰는 곳 보고(로그) — 전용 메모리·미리보기 보관·겹침 아이콘·열린 탭·항목 수"""
    try:
        import ctypes.wintypes as wt

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("a", wt.DWORD)] + [(f"s{i}", ctypes.c_size_t) for i in range(9)]
        c = PMC(); c.cb = ctypes.sizeof(c)
        k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = ctypes.c_void_p
        ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD]
        ctypes.windll.psapi.GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(c), c.cb)
        priv, ws = c.s8 / 1048576, c.s1 / 1048576
    except Exception:
        priv = ws = -1
    tabs = rows = 0
    for w in list(WINDOWS):
        for p in getattr(w, "panes", []):
            for v in p.views():
                tabs += 1
                rows += len(getattr(v.model_, "all", []) or [])
    info = {"전용MB": round(priv), "작업집합MB": round(ws), "미리보기": THUMBS.stats() if THUMBS else None,
            "겹침": OVL.stats() if OVL else None, "탭": tabs, "탭 항목": rows, "색인": SEARCH.count() if SEARCH else 0}
    log.info("메모리 보고 %s %s", why, info)
    return info


FICON = None          # 0.9.112 exe 등 파일마다 다른 아이콘 fileicons.FileIcons


def ficon_service():
    global FICON
    if FICON is None:
        FICON = fileicons.FileIcons()
        FICON.ready.connect(_ficon_ready)
    return FICON


def _ficon_ready(path):
    folder = os.path.dirname(path)
    for m in list(MODELS):
        try:
            m.icon_ready(path, folder)
        except RuntimeError:
            MODELS.remove(m)


def _ovl_ready(path, px):
    folder = os.path.dirname(path)
    for m in list(MODELS):
        try:
            m.thumb_ready(path, folder, px, overlay=True)
        except RuntimeError:
            MODELS.remove(m)


def _thumb_ready(path, px):
    folder = os.path.dirname(path)
    for m in list(MODELS):
        try:
            m.thumb_ready(path, folder, px)
        except RuntimeError:   # 지워진 모델
            MODELS.remove(m)


LIST_TEXT = {False: (QtGui.QColor("#000000"), QtGui.QColor("#6d6d6d")),   # 밝게: 이름, 그 밖의 칸
             True: (QtGui.QColor("#ffffff"), QtGui.QColor("#a0a0a0"))}     # 어둡게 (탐색기 어둡게는 아직 실측 안 함)


def tortoise_overlay_icons():
    """TortoiseSVN 이 탐색기에 그리는 겹침 아이콘 그림(설치돼 있으면) → {상태: QIcon}. 4Dir 배지를 탐색기와 같은 그림으로
    (10/6 사용자: 아이콘 채도·명도가 다름 — 실측 채도 0.51 vs 0.36, 차이는 4Dir 가 직접 그린 평평한 배지)"""
    global _TSVN_ICONS
    if _TSVN_ICONS is None:
        _TSVN_ICONS = {}
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\TortoiseOverlays") as k:
                for st, val in (("normal", "NormalIcon"), ("modified", "ModifiedIcon"), ("added", "AddedIcon"),
                                ("conflict", "ConflictIcon"), ("deleted", "DeletedIcon")):
                    try:
                        p = winreg.QueryValueEx(k, val)[0]
                    except OSError:
                        continue
                    if p and os.path.isfile(p):
                        ic = QtGui.QIcon(p)
                        if not ic.isNull():
                            _TSVN_ICONS[st] = ic
        except OSError:
            pass
        log.info("TortoiseSVN 겹침 아이콘 그림 %d개 %s", len(_TSVN_ICONS), sorted(_TSVN_ICONS))
    return _TSVN_ICONS


_TSVN_ICONS = None


class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [(n, ctypes.wintypes.WORD) for n in ("y", "m", "dow", "d", "h", "mi", "s", "ms")]


_DT_CACHE = {}


def win_datetime(ts):
    """탐색기와 같은 날짜·시각 글자 — 윈도우 사용자 지역 설정(짧은 날짜 + 시각, 초 없음). 예: 2026-10-01(목) 오후 9:24
    (10/6 탐색기 캡처와 비교해 맞춤. 같은 분은 한 번만 만듦)"""
    key = int(ts) // 60
    v = _DT_CACHE.get(key)
    if v is None:
        t = time.localtime(ts)
        st = _SYSTEMTIME(t.tm_year, t.tm_mon, (t.tm_wday + 1) % 7, t.tm_mday, t.tm_hour, t.tm_min, 0, 0)
        b = ctypes.create_unicode_buffer(80)
        try:
            k = ctypes.windll.kernel32
            k.GetDateFormatEx(None, 1, ctypes.byref(st), None, b, 80, None)        # DATE_SHORTDATE
            d = b.value
            k.GetTimeFormatEx(None, 2, ctypes.byref(st), None, b, 80)              # TIME_NOSECONDS
            v = f"{d} {b.value}"
        except Exception:
            v = time.strftime("%Y-%m-%d %H:%M", t)
        if len(_DT_CACHE) > 20000:
            _DT_CACHE.clear()
        _DT_CACHE[key] = v
    return v


def win_kbsize(n):
    """탐색기 '크기' 열과 같은 글자 (StrFormatKBSizeW): 1,190KB"""
    b = ctypes.create_unicode_buffer(40)
    try:
        if ctypes.windll.shlwapi.StrFormatKBSizeW(ctypes.c_longlong(int(n)), b, 40):
            return b.value
    except Exception:
        pass
    return f"{(n + 1023) // 1024:,} KB"


def is_search(p):
    return bool(p) and p.startswith(SEARCH_PREFIX)


FLAT_Q = "⤵*"   # 빌드 20: 하위 폴더 펼쳐 보기 = 그 폴더 아래 모든 파일 (폴더 아래 찾기와 같은 길, 파일만)
HOME_Q = "⌂home"   # 0.9.134 홈 = 윈도우 탐색기 홈(즐겨찾기 + 최근 항목). 태그 보기처럼 검색 결과 길(전체 경로·위치 열)을 씀
WIN_HOME = "shell:::{f874310e-b6b7-47dc-bc84-b9e6b38f5903}"   # 윈도우 11 탐색기 '홈' (고정·자주 쓰는 폴더 + 최근 파일, 탐색기와 같은 순서)
WIN_HOME_10 = "shell:::{679f85cb-0220-4080-b29b-5540cc05aab6}"   # 0.9.150 빌드 3: 윈도우 10 탐색기 첫 화면 '즐겨찾기'(자주 쓰는 폴더 + 최근 파일)
HOME_INDENT = 16  # 빌드 8 홈 묶음 안 항목 들여쓰기 (px)
HOME_WAIT = 2.0   # 읽기 일꾼이 홈 목록을 기다리는 초. 넘으면 일꾼은 놓아주고, 다 읽히는 대로 저절로 보여 줌 (0.9.184 — 전엔 버려서 빈 홈이던 것)
HOME_DEAD = 30.0  # 0.9.184: 이만큼 지나도 답이 없으면 안내 (끊긴 네트워크 폴더가 고정돼 있으면 셸이 멈춤)
HOME_LATE = object()   # home_entries 가 돌려주는 "아직 읽는 중"
HOME_RUN = {"lk": threading.Lock(), "b": None}   # 0.9.184: 지금(마지막) 홈 읽기 하나 — 같은 때 온 요청은 같이 씀
CONTENT_HITS = {}   # 0.9.145 전체 검색의 '내용에서 찾음' 결과: (검색 글자, normcase 경로) → 찾은 문장 조각 (없으면 "")
CONTENT_SNIP_N = 40     # 조각을 미리 읽어 둘 결과 수 (뒤 스레드, 시간 제한 CONTENT_SNIP_SEC)
CONTENT_SNIP_SEC = 1.5
WINIDX_BG_SEC = 15   # 0.9.178 빌드 2: 윈도우 색인을 뒤에서 읽는 일의 시간 제한(초) — 넘으면 포기 (윈도우 검색 서비스가 답을 안 할 때)
WINIDX_PANELS = []   # 0.9.178 빌드 2: 열려 있는 검색 범위 판들 — '문서 내용 결과' 설정이 바뀌면 윈도우 색인 줄들을 맞춤 (toggle_setting)


def winidx_add_with_junk(paths, skip_junk=True, metas=()):
    """0.9.150 빌드 6: 윈도우 색인에 넣기 + (옵션) 그 아래 쓸모없는 폴더 빼기 → winsearch.add_scopes 결과. 뒤 스레드에서
    빌드 9: metas = 다시 넣는 작업 폴더 안 .svn·.git (늘 뺌)"""
    ex = winsearch.sys_excludes(paths) + list(metas)   # 빌드 7: C:\ 통째로 넣을 때 Program Files 두 개는 늘 뺌 (옵션과 상관없이)
    if skip_junk and SEARCH is not None:
        try:
            ex += [p for p, _n in winsearch.junk_folders(SEARCH.base, paths)]
        except Exception:
            log.warning("뺄 폴더 찾기 실패 — 빼기 없이 넣음", exc_info=True)
    return winsearch.add_scopes(paths, excludes=ex)


def content_query_start(q):
    """0.9.178 빌드 2 (12/12 사용자 '분리해' — 빠른 검색 색인을 꺼도 문서 내용 결과는 나오게): 전체 검색의 문서 내용 질의(윈도우 색인)를
    뒤 스레드로 시작 → (상자, 스레드). '문서 내용 결과' 설정이 꺼졌거나 찾을 낱말이 없으면 None. 색인 켬·꺼짐 두 길이 같이 씀"""
    if not SETTINGS["content_search"] or not winsearch.terms_of(q):
        return None
    wbox = {}
    wth = threading.Thread(target=lambda: wbox.update(r=winsearch.query(q)), name="winsearch-q", daemon=True)
    wth.start()
    return wbox, wth


def content_query_merge(q, entries, started, cancel, n_name, tag=""):
    """content_query_start 의 결과를 이름 결과(entries) 뒤에 더함 — 이름 결과와 겹치는 것은 빼고, 본문 조각은 CONTENT_HITS 에.
    → 안내 글자에 붙일 말. tag = 로그 구분('(색인 꺼짐)').
    취소됐으면(새 글자를 침·탭 닫음) 기다리지 않고 바로 None — 내용 줄·조각도 안 넣음. 기다릴 때도 0.05초씩 나눠 취소를 봄"""
    wbox, wth = started
    t_end = time.perf_counter() + 3.5
    while True:
        if cancel():
            log.info("전체 검색%s %r: 취소됨 — 내용 결과는 안 기다림", tag, q)
            return None
        if not wth.is_alive() or time.perf_counter() >= t_end:
            break
        wth.join(0.05)
    crows, cms, cerr = wbox.get("r", ([], 0.0, "timeout"))
    for k in [k for k in list(CONTENT_HITS) if k[0] == q]:   # 같은 글자로 다시 찾음 → 옛 조각은 지우고 새로
        CONTENT_HITS.pop(k, None)
    names = {os.path.normcase(e[5]) for e in entries if e[5]}
    add = [r for r in crows if os.path.normcase(r[0]) not in names]
    terms = winsearch.terms_of(q)
    t_snip = time.perf_counter()
    n_snip = 0
    for i, (pth, nm, sz, mt) in enumerate(add):
        snip = ""
        if i < CONTENT_SNIP_N and time.perf_counter() - t_snip < CONTENT_SNIP_SEC and not cancel():
            snip = doctext.snippet(doctext.extract(pth, max_chars=300000) or "", terms, 50)
            n_snip += 1
        CONTENT_HITS[(q, os.path.normcase(pth))] = snip
        entries.append([nm, False, sz, mt, 0, pth, None, None])
    log.info("전체 검색%s %r: 이름 %d개 · 내용 %d개 (윈도우 색인 %.0fms%s, 겹쳐 뺀 것 %d, 조각 %d개 %.0fms)",
             tag, q, n_name, len(add), cms, f" 오류 {cerr[:80]}" if cerr else "", len(crows) - len(add),
             n_snip, (time.perf_counter() - t_snip) * 1000)
    return T("내용 {0:,}개 (윈도우 색인)").format(len(add)) if not cerr else T("내용 검색 안 됨 (윈도우 검색 서비스)")


def content_hits_prune():
    """0.9.178 빌드 2: 새 검색을 시작할 때(화면 스레드) — 지금 열려 있는 검색 탭의 글자가 아닌 옛 조각은 지움 (검색할수록 쌓이지 않게)"""
    if not CONTENT_HITS:
        return
    live = set()
    try:
        for w in list(WINDOWS):
            for p in getattr(w, "panes", []):
                if shiboken6.isValid(p):
                    live.update(parse_search(v.path)[0] for v in p.views() if is_search(v.path))
    except Exception:
        log.debug("내용 조각 정리 실패", exc_info=True)
        return
    old = [k for k in list(CONTENT_HITS) if k[0] not in live]
    for k in old:
        CONTENT_HITS.pop(k, None)
    if old:
        log.info("내용 조각 정리: 옛 검색 %d개 지움 · 남은 %d개 (열린 검색 %d개)", len(old), len(CONTENT_HITS), len(live))


def winidx_progress_bg():
    """0.9.178 빌드 2: 뒤 스레드에서 윈도우 색인 진행률 읽기 → (읽음, 남음). winindex_add.progress 가 그 스레드에서 연 COM 을 닫아 줌"""
    import winindex_add
    try:
        return winindex_add.progress()
    finally:
        try:
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass


def content_snip(q, e):
    """이 검색(q)의 내용 결과면 조각 글자("" 가능), 아니면 None"""
    return CONTENT_HITS.get((q, os.path.normcase(e[5] or "")))


HOME_FAV = set()   # 홈 목록 중 즐겨찾기(탐색기 '즐겨찾기' = 고정·자주 쓰는 폴더) 경로 (normcase). 나머지 = 최근 항목 (최근 항목에 폴더도 있음 — 실측 'test')


def is_home(p):
    return bool(p) and p.startswith(SEARCH_PREFIX) and p[len(SEARCH_PREFIX):] == HOME_Q


def _home_read():
    """윈도우 셸로 홈 목록 읽기 → (즐겨찾기 경로들, entry 목록). 홈 읽기 스레드(win-home)에서만"""
    fav = set()
    out = []
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        sh = win32com.client.Dispatch("Shell.Application")
        qa = sh.NameSpace(favorites.QUICK_ACCESS)   # 즐겨찾기 묶음 = 이 목록에 있는 것 (홈은 최근 항목이 먼저, 폴더·파일로는 못 가름)
        fav = {os.path.normcase(x.Path) for x in (qa.Items() if qa else []) if x.Path}
        try:
            ns = sh.NameSpace(WIN_HOME)
        except Exception:
            ns = None
        if ns is None:   # 0.9.150 빌드 3: 윈도우 10 엔 '홈'이 없음(0x80070490) → 탐색기 10 의 첫 화면 '즐겨찾기'(자주 쓰는 폴더 + 최근 파일) — 집 PC 실측 28개(폴더 8 · 파일 20)
            log.info("홈 없음(윈도우 10) → 탐색기 즐겨찾기 목록으로")
            ns = sh.NameSpace(WIN_HOME_10)
        for it in (ns.Items() if ns else []):
            try:
                pth = it.Path or ""
                if not pth or pth.startswith("::") or pth.lower().startswith("shell:"):
                    continue
                isd = bool(it.IsFolder)
                when = 0.0
                if not isd:
                    try:
                        d = it.ExtendedProperty("System.DateAccessed")
                        when = d.timestamp() if d else 0.0
                    except Exception:
                        when = 0.0
                name = it.Name if isd else (os.path.basename(pth) or it.Name)
                idx = None
                if isd and not pth.startswith("\\\\"):   # 빌드 6: 문서·다운로드 등 특수 폴더 아이콘 (네트워크 폴더는 끊겼으면 멈출 수 있어 기본 그림)
                    idx = fileicons.sys_index(pth)
                    idx = idx if idx is not None and idx >= 0 else None
                out.append([name, isd, -1 if isd else int(getattr(it, "Size", 0) or 0), when, 0, pth, idx, None])
            except Exception:
                log.debug("홈 항목 하나 못 읽음", exc_info=True)
        del ns
    except Exception:
        log.exception("홈 목록 읽기 실패")
    return fav, out


def _home_run(b):
    fav, out = _home_read()
    r = [e for e in out if os.path.normcase(e[5]) in fav] + [e for e in out if os.path.normcase(e[5]) not in fav]   # 즐겨찾기 먼저
    with HOME_RUN["lk"]:
        HOME_FAV.clear()
        HOME_FAV.update(fav)
        b["r"], b["t1"], late = r, time.monotonic(), b["late"]
    n = sum(1 for e in r if os.path.normcase(e[5]) in fav)
    log.info("홈 목록 %d개 (즐겨찾기 %d · 최근 항목 %d) %.0fms%s", len(r), n, len(r) - n, (b["t1"] - b["t0"]) * 1000, " — 늦게 옴 → 홈 탭에 저절로 보여 줌" if late else "")
    b["ev"].set()
    if late:
        _home_ready()


def _home_ready():
    try:
        HOME_SIG.ready.emit()
    except RuntimeError:   # 끝내는 중
        pass


def _home_dead(b):
    """읽기 시작 HOME_DEAD 초 뒤 한 번: 아직도 답이 없으면 홈 탭에 안내가 뜨게"""
    if not b["ev"].is_set():
        log.warning("홈 목록 %.0f초 동안 응답 없음 (끊긴 네트워크 고정 폴더 의심)", HOME_DEAD)
        _home_ready()


def home_entries(timeout=HOME_WAIT):
    """윈도우 탐색기 홈 목록 → entry 목록 (즐겨찾기 먼저, 그다음 최근 항목 — HOME_FAV 로 가름).
    timeout 초 안에 못 읽으면 HOME_LATE (다 읽히면 HOME_SIG 로 알림 → 홈 탭이 다시 물어 그 결과를 받음), HOME_DEAD 초가 지나도 답이 없으면 None.
    0.9.134 실측(회사 PC): 42개(폴더 22 · 파일 20) 0.35초, 탐색기 홈 '42개 항목' 과 같음.
    0.9.184 실측: 창을 여는 중엔 화면 만들기와 겹쳐 2.5~7초 → 2초에 버려 빈 홈이던 것 (12/15·12/16 사용자 PC)"""
    now = time.monotonic()
    with HOME_RUN["lk"]:
        b = HOME_RUN["b"]
        if b is not None and "r" in b:
            keep = b["late"] and now - b["t1"] < 5   # 늦게 온 결과는 알림 받은 홈 탭들이 나눠 씀
        else:
            keep = b is not None and not (b["told"] and now - b["told"] > 3)   # 응답 없음을 알린 뒤 다시 누르면 새로 읽기
        if not keep:
            b = HOME_RUN["b"] = {"t0": now, "t1": 0.0, "ev": threading.Event(), "late": False, "told": 0.0}
            threading.Thread(target=_home_run, args=(b,), daemon=True, name="win-home").start()
    b["ev"].wait(min(timeout, max(0.0, b["t0"] + HOME_DEAD - now)))
    with HOME_RUN["lk"]:
        if "r" in b:
            return [list(e) for e in b["r"]]
        first, b["late"] = not b["late"], True
        if time.monotonic() - b["t0"] >= HOME_DEAD - 0.05:
            b["told"] = b["told"] or time.monotonic()
            return None
    if first:
        log.info("홈 목록 %.1f초 넘음 → 일꾼은 놓아주고 다 읽히면 보여 줌", timeout)
        t = threading.Timer(max(0.1, b["t0"] + HOME_DEAD - time.monotonic()), _home_dead, (b,))
        t.daemon = True
        t.start()
    return HOME_LATE


def is_home_fav(e):
    return os.path.normcase(e[5] or "") in HOME_FAV


def search_path(q, folder=None):
    return SEARCH_PREFIX + q.strip() + (f" @ {folder}" if folder else "")


HOME = search_path(HOME_Q)   # 0.9.134


def parse_search(p):
    body = p[len(SEARCH_PREFIX):]
    if tags.is_view(body):   # 0.9.110 점검: 태그·가상 그룹 이름에 ' @ ' 가 있으면 폴더로 잘려 빈 목록이던 것
        return body, None
    if " @ " in body:
        q, f = body.rsplit(" @ ", 1)
        return q, f
    return body, None


def norm(p):
    return os.path.normpath(p) if p and p != THIS_PC and not is_search(p) and not devices.is_dev(p) and not archives.is_arc(p) and not ftpfs.is_url(p) else p


def disp_path(p):
    """주소줄에 보여줄 글자 ('내 PC' 표식만 번역, 실제 경로는 그대로)"""
    if devices.is_dev(p):   # 휴대폰: 셸 ID 대신 '기기 › 내장 저장공간 › DCIM'
        return devices.friendly(p)
    if archives.is_arc(p):   # 빌드 20 압축 안: F:\a.zip\그림
        return archives.friendly(p)
    if is_home(p):
        return T("홈")
    return T(THIS_PC) if p == THIS_PC else p


def name_matcher(text):
    """빠른 필터·강조 필터 공용 맞춤: 이름에 글자 포함(대소문자 무시), * ? 가 있으면 와일드카드 (e[7] = 보이는 이름)"""
    f = text.strip().lower()
    if "*" in f or "?" in f:
        import fnmatch
        pat = f if ("*" in f[0] + f[-1]) else f"*{f}*"
        return lambda e: fnmatch.fnmatch((e[7] or e[0]).lower(), pat)
    return lambda e: f in (e[7] or e[0]).lower()


HL_BG = ("#fff2a8", "#5c4f10")   # 강조 필터 배경 (밝게, 어둡게)


def new_tab_path(cur):
    """새 탭(Ctrl+T·+ 단추·탭 줄 빈 곳 두 번 누르기)으로 열 폴더 — 0.9.162 빌드 6 토론 #23.
    설정 new_tab_dir: "" = 지금 폴더(예전처럼), "home" = 홈(빌드 10), THIS_PC = 내 PC, 그 밖 = 그 폴더 (없어졌으면 지금 폴더)"""
    d = SETTINGS["new_tab_dir"]
    cur = cur or THIS_PC
    if not d:
        return cur
    if d == "home":   # 0.9.162 빌드 10 사용자 11/30 '홈은 선택지로만' (기본은 지금 폴더 그대로)
        return HOME
    if d == THIS_PC or os.path.isdir(d):
        return d
    log.warning("새 탭 폴더 %s 없음 → 지금 폴더 %s", d, cur)
    return cur


def tab_title(p):
    if p == THIS_PC:
        return T(THIS_PC)
    if is_home(p):
        return "⌂ " + T("홈")
    if devices.is_dev(p):
        return devices.name_of(p)
    if archives.is_ftp(p):   # 0.9.109
        return "🌐 " + archives.name_of(p)
    if archives.is_arc(p):
        return "🗜 " + archives.name_of(p)
    if is_search(p):
        q, f = parse_search(p)
        if q == FLAT_Q:
            return "⤵ " + T("펼쳐 보기") + (f" — {tab_title(f)}" if f else "")
        if q.startswith(tags.TAG_Q):   # 0.9.109 태그로 보기
            return "🏷 " + q[len(tags.TAG_Q):]
        if q.startswith(tags.SET_Q):   # 0.9.109 묶음
            return "📚 " + q[len(tags.SET_Q):]
        return f"🔎 {q}" + (T(' ({0} 아래)').format(tab_title(f)) if f else "")
    b = os.path.basename(p.rstrip("\\/"))
    return b or p


# ================================================================ 폴더 읽기 (작업 스레드)
class ScanSignals(QtCore.QObject):
    done = QtCore.Signal(int, str, list, float, str)  # gen, path, entries, ms, error
    partial = QtCore.Signal(int, list)                 # gen, entries (폴더 아래 찾기 중간 결과)
    info = QtCore.Signal(int, str)                     # gen, 검색 요약
    svn = QtCore.Signal(int, str, object)              # gen, path, {이름: SVN 상태}


class SvnJob(QtCore.QRunnable):
    """폴더 목록을 다 보여준 뒤 SVN 상태를 따로 읽음 (목록 표시를 늦추지 않음)"""
    def __init__(self, gen, path, names, signals):
        super().__init__()
        self.gen, self.path, self.names, self.sig = gen, path, names, signals

    def run(self):
        try:
            st = svnstat.folder_status(self.path, [n for n, _d in self.names])
            if not st:   # 0.9.116 SVN 이 아니면 Git (git.exe 가 있을 때만, 없으면 None)
                g = gitstat.folder_status(self.path, [n for n, _d in self.names])
                if g:
                    st = dict(g)
                    b = gitstat.branch(self.path)
                    if b:
                        st["\0branch"] = b
                    self.sig.svn.emit(self.gen, self.path, st)
                    return
            root = svnstat.wc_root(self.path) if st else None
            if root:
                # 폴더 배지 = '안쪽 어딘가 변경' (TortoiseSVN 같은 뜻). 작업 폴더 전체 감시는 처음 들어올 때 만듦
                w = svnstat.watch_for(root, lambda r: SVN_SIG.changed.emit(r))
                if w.state != "ready" and any(isd and st.get(n) == "normal" for n, isd in self.names):
                    w.quick_scan(self.path)   # 전체 훑기 기다리지 않고 보고 있는 폴더 안쪽만 먼저 확인
                for n, isd in self.names:
                    if isd and st.get(n) == "normal":
                        dd = w.folder_dirty(os.path.join(self.path, n))
                        if dd is None:
                            st.pop(n, None)          # 아직 모름(큰 폴더, 전체 훑는 중) → 배지 없음 + 상태줄 'SVN 확인 중'
                            st["\0pending"] = True
                        elif dd:
                            st[n] = "modified"
        except Exception:
            log.exception("SVN 상태 읽기 실패 %s", self.path)
            st = {}
        self.sig.svn.emit(self.gen, self.path, st)


class FavSvnJob(QtCore.QRunnable):
    """즐겨찾기 바 폴더들의 SVN 상태 (10/19 사용자: 탐색기 즐겨찾기처럼 SVN 폴더 표시).
    목록 배지와 같은 뜻: 안쪽 어딘가 변경 = modified(빨강), 없음 = normal(초록), 아직 모름(처음 훑는 중) = 없음.
    작업 스레드에서 — 네트워크 드라이브 즐겨찾기가 느려도 화면 안 멈춤"""
    def __init__(self, paths, done):
        super().__init__()
        self.paths, self.done = paths, done

    def run(self):
        out = {}
        for p in self.paths:
            try:
                root = svnstat.wc_root(p) if os.path.isdir(p) else None
                if not root:
                    continue
                w = svnstat.watch_for(root, lambda r: SVN_SIG.changed.emit(r))
                dd = w.folder_dirty(p)
                if dd is not None:
                    out[p] = "modified" if dd else "normal"
            except Exception:
                log.exception("즐겨찾기 SVN 상태 실패 %s", p)
        try:
            self.done.emit(out)
        except RuntimeError:   # 그사이 창이 닫힘
            pass


class FavSvnSig(QtCore.QObject):
    done = QtCore.Signal(dict)


class SvnSig(QtCore.QObject):
    changed = QtCore.Signal(str)    # 작업 폴더 뿌리 — 그 안을 보는 탭은 SVN 배지 다시 읽기


SVN_SIG = SvnSig()


class TreeSig(QtCore.QObject):
    """폴더가 옮겨지거나 복사됨 → 왼쪽 탐색 창들이 그 자리 하위 목록을 다시 읽음 (작업 스레드에서도 보냄)"""
    changed = QtCore.Signal(list)


TREE_SIG = TreeSig()


class OwnSig(QtCore.QObject):
    """0.9.139 (이슈 11): 4Dir 가 직접 한 복사·이동·삭제·이름 바꾸기·새로 만들기가 끝남 → 그 폴더를 보는 칸이 다시 읽음.
    '다른 프로그램 변경 반영(auto_refresh)'을 꺼도 반영됨 (작업 스레드에서도 보냄)"""
    changed = QtCore.Signal(list, str)


OWN_SIG = OwnSig()


class HomeSig(QtCore.QObject):
    """0.9.184: 늦게 읽힌 홈 목록이 준비됨(또는 끝내 답이 없음) → 홈을 보고 있는 탭이 다시 물음"""
    ready = QtCore.Signal()


HOME_SIG = HomeSig()


class MainCall(QtCore.QObject):
    """0.9.141: 뒤 스레드 → 메인 스레드에서 함수 실행 (가상 파일 비동기 받기 진행·끝)"""
    call = QtCore.Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._run)

    def _run(self, fn):
        try:
            fn()
        except Exception:
            log.exception("메인 스레드 호출 실패")


MAIN_CALL = MainCall()


QUICK_FIRST_MS = 1500   # 0.9.182 빌드 2 (12/15 사용자 'svn 안나옴' — 회사 보안 clpbm64.dll 이 메뉴 만들 때 1.26~1.32초 붙잡아 1초를 넘김) · 0.9.172 빌드 9 (12/7 사용자 '윈도우 전체 메뉴 눌러야 보임' — 평소 0.51~0.60초라 0.5초면 매번 4Dir 메뉴) · 0.9.172 빌드 5: 설정 '윈도우 메뉴가 늦으면 4Dir 메뉴 먼저'(ctx_quick_menu, 빌드 6 부터 기본 켬) 일 때 기다림


def menu_async():
    """0.9.171 빌드 1 (12/6 중국 사용자 0.9.170: 쉬었다 우클릭 한 번 항목채우기 7.8초 → 화면 8초 멈춤): True = 기다리지 않는 우클릭
    (윈도우 메뉴는 메뉴 전용 스레드 menuhost 에서, 0.5초 넘으면 4Dir 메뉴 먼저). 설정 ▸ 일반 '예전처럼 … 기다림' 이면 False = 0.9.170 그대로"""
    return not SETTINGS["ctx_menu_wait"]


menukeep.ENABLED[0] = bool(SETTINGS["ctx_keep_helpers"])   # 0.9.172 빌드 10
menukeep.load(os.path.join(LOG_DIR if os.environ.get("QE_LOG_DIR") else DATA_DIR, "4Dir_menuhelpers.json"))   # 0.9.172 빌드 11: 붙잡았던 도우미 목록 (시험은 시험 로그 폴더)


def menu_keep_start(why="켤 때"):
    """0.9.172 빌드 11 (사용자 결정 '켤 때 미리 붙잡기 후 공개'): 저장해 둔 우클릭 도우미를 메뉴 스레드에서 미리 붙잡음.
    설정 ctx_keep_helpers 켬 + 기다리지 않는 우클릭(ctx_menu_wait 끔)일 때만. 반환 True = 맡김"""
    if not SETTINGS["ctx_keep_helpers"] or not menu_async():
        log.info("도우미 미리 붙잡기 안 함 (%s · 붙잡아 두기 %s · 예전 방식 %s)", why, SETTINGS["ctx_keep_helpers"], SETTINGS["ctx_menu_wait"])
        return False
    n = len(menukeep.saved())
    if not n:
        log.info("도우미 미리 붙잡기 안 함 (%s · 저장된 목록 없음)", why)
        return False
    if not menuhost.start(MAIN_CALL.call.emit):
        log.warning("도우미 미리 붙잡기: 메뉴 스레드 못 띄움")
        return False
    log.info("도우미 미리 붙잡기 맡김 (%s · 목록 %d개)", why, n)
    return menuhost.prehold()
menuprobe.load(os.path.join(LOG_DIR if os.environ.get("QE_LOG_DIR") else DATA_DIR, "4Dir_menutimes.json"))   # 시험은 시험 로그 폴더에 (실제 bin 안 건드림)   # 0.9.172 빌드 7 (12/7 사용자 '시간 안나오는데'): 다시 켜도 잰 시간 보이게


def slow_probe(timing, path):
    """0.9.169 (12/5 중국 사용자 '우클릭하면 오래 멈춤', 셸 확장 항목채우기 7.9초): 윈도우 셸 확장이 메뉴를 채우는 데
    menuprobe.SLOW_MS 넘게 걸렸으면, 그 항목에 붙는 확장을 별도 프로세스에서 하나씩 재서 로그에 남기고
    1초 넘는 확장이 있으면 이름을 로그에 (0.9.182 빌드 4 부터 알림 없음, 같은 종류는 한 번 켠 동안 한 번만)"""
    ms = (timing or {}).get("항목채우기(셸 확장)", 0)
    if ms < menuprobe.SLOW_MS or not path or not os.path.exists(path):
        return
    total = ms / 1000

    def done(res):
        for d in sorted(res, key=lambda d: -d.get("ms", 0)):   # 0.9.171 빌드 1: 재기 프로세스 안 느린 순간 기록에 범인 DLL 이 나왔으면 그걸로
            if slow_stack_notice(d.get("stack"), total):
                return
        slow = [d for d in res if d.get("ms", 0) >= 1000 and d.get("kind") != "whole"   # whole = 윈도우 메뉴 전체(0.9.170, 로그만)
                and os.path.basename(d.get("dll") or "").lower() not in _SLOW_DLL_SHOWN]   # 리뷰: 같은 DLL 알림은 켠 동안 한 번
        if not slow:
            return
        for d in slow[:2]:
            if d.get("dll"):
                _SLOW_DLL_SHOWN.add(os.path.basename(d["dll"]).lower())
        names = ", ".join(f"{d['name']} ({d['ms'] / 1000:.1f}s)" for d in slow[:2])
        log.warning("우클릭 메뉴 느림 %.1f초 — 느린 항목 %s (알림 안 띄움)", total, names)   # 0.9.182 빌드 4 (12/15 사용자 '늦게 뜨는 건 다 빼고 멈춤·이슈만'): 알림 없이 기록만
    menuprobe.start(path, done, whole=ms >= 3000)   # 0.9.172 빌드 9: 메뉴 전체 재기는 3초 넘었을 때만 (다음 우클릭 안 느리게)


# ---------------------------------------------------------------- 0.9.171 빌드 2 우클릭 메뉴 항목 끄기 (4Dir 안에서만)
CTX_EXT_SLOW_MS = 100     # '느린 것만 보기' 기준 (재 본 시간, 0.1초)


def ctx_ext_off():
    """설정 ctx_ext_off = {CLSID: 이름} (예전 목록 형식도 받음). 리뷰 11: 그 밖의 모양이면 빈 목록"""
    v = SETTINGS.data.get("ctx_ext_off") or {}
    if isinstance(v, list):
        v = {c: c for c in v if isinstance(c, str)}
    if not isinstance(v, dict):
        log.warning("설정 ctx_ext_off 모양이 이상함(%s) → 빈 목록으로", type(v).__name__)
        return {}
    out = {}
    for c, n in v.items():
        c2 = menublock.norm(c)
        if c2 and len(c2) == 38:
            out[c2] = str(n) if isinstance(n, (str, int, float)) else c2
    return out


def apply_ctx_ext_off():
    """설정의 끈 목록을 menublock 에 — 메뉴 스레드·데우기 스레드·화면 스레드는 다음 메뉴 만들 때 다시 등록"""
    try:
        d = ctx_ext_off()
        menublock.set_off(list(d), d)
    except Exception:
        log.exception("우클릭 메뉴 끈 항목 불러오기 실패")
    try:   # 0.9.172 빌드 1: 글자로 숨기기 (등록된 명령 등)
        v = SETTINGS.data.get("ctx_text_off") or []
        menublock.set_text_off([t for t in v if isinstance(t, str)] if isinstance(v, list) else [])
    except Exception:
        log.exception("우클릭 메뉴 글자로 숨기기 불러오기 실패")


def ctx_menu_any_off():
    """끈 항목(확장 막기 또는 글자로 숨기기)이 하나라도 있나 — 메뉴 맨 아래 '끈 항목까지 모두 보기'"""
    return bool(menublock.off_list() or menublock.text_off())


def _ctx_text_icon(k):
    """0.9.172 빌드 2 (12/7 사용자 '왜 여기는 아이콘이 없냐'): 글자 줄 아이콘 = 메뉴 항목에 붙어 있던 그림.
    이번 실행에서 본 그림이면 그것(데이터 폴더 ctx_icons\\ 에 PNG 로 남김), 아니면 남겨 둔 PNG, 둘 다 없으면 None"""
    import hashlib
    d = os.path.join(DATA_DIR, "ctx_icons")
    f = os.path.join(d, hashlib.md5(k.encode("utf-8")).hexdigest()[:16] + ".png")
    px = menublock.seen_icons().get(k)
    try:
        if px:
            w, h, raw = px
            if not any(raw[3::4]):   # 알파 없는 그림(24비트식) → 불투명으로
                raw = bytes(x if (j & 3) != 3 else 255 for j, x in enumerate(raw))
            img = QtGui.QImage(raw, w, h, w * 4, QtGui.QImage.Format_ARGB32_Premultiplied).copy()
            if not img.isNull():
                if not os.path.isfile(f):
                    os.makedirs(d, exist_ok=True)
                    img.save(f, "PNG")
                return QtGui.QIcon(QtGui.QPixmap.fromImage(img))
        if os.path.isfile(f):
            ic = QtGui.QIcon(f)
            if not ic.isNull():
                return ic
    except Exception:
        log.exception("항목 고르기 글자 아이콘 실패: %s", k)
    return None


def ctx_text_rows():
    """설정 창 '그 밖의 항목' 줄: 우클릭 메뉴에 보였던 글자(이번 실행 + 설정에 남긴 것) + 숨긴 글자. [(비교 글자, 보인 글자)]"""
    saved = SETTINGS.data.get("ctx_text_seen") or {}
    if not isinstance(saved, dict):
        saved = {}
    d = {k: v for k, v in saved.items() if isinstance(k, str) and isinstance(v, str)}
    d.update(menublock.seen_texts())
    for k in menublock.text_off():
        d.setdefault(k, k)
    if d != saved:
        SETTINGS["ctx_text_seen"] = dict(list(d.items())[-menublock.SEEN_MAX:])
    return sorted(d.items(), key=lambda kv: kv[1].lower())


def ctx_text_from_off():
    """0.9.175 빌드 1 (12/9 사용자 '옵션 켜있는데 왜 리스트에 안 뜨지?'): '끈 항목까지 모두 보기' 때만 보인 글자
    = 위 목록에서 꺼 둔 프로그램이 붙이는 항목 (설정 ctx_text_from_off 에 남김)"""
    saved = SETTINGS.data.get("ctx_text_from_off") or []
    if not isinstance(saved, list):
        saved = []
    out = menublock.from_off_merge(saved)
    if sorted(out) != sorted(k for k in saved if isinstance(k, str)):
        SETTINGS["ctx_text_from_off"] = sorted(out)[-menublock.SEEN_MAX:]
    return out


def _ctx_ext_warn(parent, name):
    """윈도우 기본 항목을 끌 때 한 번 묻기 (시험은 이 함수를 바꿔 끼움). 반환 True = 끔"""
    return QtWidgets.QMessageBox.warning(
        parent, T("우클릭 메뉴 항목 고르기"),
        T("'{0}' 은(는) 윈도우 기본 항목입니다. 끄면 4Dir 우클릭 메뉴에서 윈도우 기능 일부가 안 보일 수 있습니다. 끌까요?").format(name),
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No) == QtWidgets.QMessageBox.Yes


def ctx_ext_label(e):
    """목록 이름 칸: 다른 프로그램은 '파일 설명 (등록 이름)' (쉬운 말 검사: 설명을 앞에)"""
    nm, d = e["name"], (e.get("desc") or "").strip()
    if not e["windows"] and d and d.lower() != nm.lower():
        return f"{d} ({nm})"
    return nm


_CTX_ICON = {}


def _ctx_ext_icon(e):
    """0.9.171 빌드 4 (12/6 사용자 '아이콘도 같이'): 항목 고르기 창 이름 칸 아이콘.
    1) 다른 프로그램: 그 DLL 안 첫 아이콘 → 없으면 같은 폴더 실행 파일 아이콘 2) 윈도우 기본·못 찾음: 파일 종류 아이콘.
    네트워크·없는 드라이브는 건너뜀(menublock._local). 같은 DLL 은 창 열 때마다 다시 안 읽음"""
    dll = e.get("dll") or ""
    if dll in _CTX_ICON:
        return _CTX_ICON[dll]
    ico, how = None, "없음"
    try:
        import win32gui
        if dll and menublock._local(dll) and os.path.isfile(dll):
            cands = [] if e.get("windows") else [dll]
            if not e.get("windows"):
                d = os.path.dirname(dll)
                try:
                    exes = sorted(f for f in os.listdir(d) if f.lower().endswith(".exe") and "unins" not in f.lower())[:6]
                except OSError:
                    exes = []
                cands += [os.path.join(d, f) for f in exes]
            for src in cands:
                try:
                    large, small = win32gui.ExtractIconEx(src, 0, 1)
                except Exception:
                    continue
                hs = list(small) + list(large)
                try:
                    if hs:
                        img = QtGui.QImage.fromHICON(int(hs[0]))
                        if not img.isNull():
                            ico, how = QtGui.QIcon(QtGui.QPixmap.fromImage(img)), os.path.basename(src)
                finally:
                    for h in hs:
                        try:
                            win32gui.DestroyIcon(h)
                        except Exception:
                            pass
                if ico:
                    break
            if ico is None:
                ico, how = QtWidgets.QFileIconProvider().icon(QtCore.QFileInfo(dll)), "파일 종류"
    except Exception:
        log.exception("항목 고르기 아이콘 실패: %s", dll)
    _CTX_ICON[dll] = ico
    log.debug("항목 고르기 아이콘 %s ← %s", e.get("name"), how)
    return ico


def ctx_ext_dialog(parent):
    """설정 ▸ 일반 ▸ 우클릭 메뉴 ▸ '우클릭 메뉴 항목 고르기…' 창 (exec 는 부른 쪽). 저장 = accept"""
    t0 = time.perf_counter()
    rows = menublock.handlers(dict(menuprobe.LAST), dict(menuprobe.LAST_INFO))
    off = ctx_ext_off()
    dlg = QtWidgets.QDialog(parent)
    dlg.setObjectName("ctxExtDialog")
    dlg.setWindowTitle(T("우클릭 메뉴 항목 고르기"))
    dlg.resize(860, 520)
    v = QtWidgets.QVBoxLayout(dlg)
    tip = QtWidgets.QLabel(T("우클릭 메뉴에 붙은 다른 프로그램 항목입니다. 끈 항목은 4Dir 에서만 빠져서 메뉴가 빨리 뜹니다. 윈도우 탐색기에는 그대로 나옵니다.")
                           + "\n" + T("우클릭 메뉴 맨 아래 '{0}' 을(를) 누르면 끈 항목까지 다 나옵니다.").format(T("끈 항목까지 모두 보기")))
    tip.setWordWrap(True)
    v.addWidget(tip)
    tbl = QtWidgets.QTableWidget(len(rows), 5)
    tbl.setObjectName("ctxExtTable")
    tbl.setHorizontalHeaderLabels([T("켜기"), T("이름"), T("프로그램(회사)"), T("파일"), T("걸린 시간")])
    tbl.verticalHeader().setVisible(False)
    tbl.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    tbl.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    tbl.setSortingEnabled(False)   # 0.9.172 빌드 6: 머리줄 누르면 칸마다 정렬 — 확장 줄·글자 줄 묶음 안에서 따로 (sort_by)
    st = {"warned": False, "busy": False, "changes": 0, "saved": False, "col": None, "asc": True}
    by_clsid = {e["clsid"]: e for e in rows}   # 0.9.172 빌드 6: 정렬하면 줄 번호 ≠ rows 순서 → 첫 칸 UserRole(CLSID) 로 찾음
    for r, e in enumerate(rows):
        it = QtWidgets.QTableWidgetItem()
        it.setData(Qt.UserRole, e["clsid"])
        if e["kind"] == "menu":
            it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            it.setCheckState(Qt.Unchecked if e["clsid"] in off else Qt.Checked)
        else:
            it.setText(T("끌 수 없음"))
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            it.setToolTip(T("윈도우 11 새 메뉴 방식 항목이라 여기서 끌 수 없습니다"))
        tbl.setItem(r, 0, it)
        comp = e["company"] or "-"
        if e["windows"]:
            comp += " · " + T("윈도우 기본 항목")
        ms = e.get("ms")
        cells = [ctx_ext_label(e), comp, e["file"] or "-", (T("{0:.2f}초").format(ms / 1000) if ms is not None else "-")]
        for c, txt in enumerate(cells, 1):
            ci = QtWidgets.QTableWidgetItem(txt)
            ci.setToolTip(f"{e['dll'] or '-'}\n{e['clsid']}")   # 참고용 (경로·등록 번호)
            if c == 2 and e["windows"]:   # 0.9.172 빌드 1 (12/7 사용자 '윈도우 기본 항목이 뭔지 모르겠다')
                ci.setToolTip(T("윈도우에 처음부터 들어 있는 항목입니다 (윈도우 폴더 안 파일)") + f"\n{e['dll'] or '-'}")
            if c == 4 and ms is not None:
                ci.setData(Qt.UserRole, float(ms))
            if c == 1:
                ico = _ctx_ext_icon(e)
                if ico is not None:
                    ci.setIcon(ico)
            tbl.setItem(r, c, ci)
    # 0.9.172 빌드 1 (12/7 사용자 '체크한 툴은 어떻게 안 보이게'): 확장 목록에 없는 항목(등록된 명령·윈도우 11 명령) = 글자로 숨기기
    trows = ctx_text_rows()
    toff = menublock.text_off()
    hdr = tbl.rowCount()
    tbl.setRowCount(hdr + 1 + max(1, len(trows)))
    hi = QtWidgets.QTableWidgetItem(T("메뉴에 보인 그 밖의 항목 (프로그램이 등록한 명령 등) — 끄면 4Dir 메뉴에서 이 글자의 항목을 숨깁니다"))
    hi.setFlags(Qt.ItemIsEnabled)
    f = hi.font()
    f.setBold(True)
    hi.setFont(f)
    tbl.setItem(hdr, 0, hi)
    tbl.setSpan(hdr, 0, 1, 5)
    trow0 = hdr + 1
    if not trows:
        ei = QtWidgets.QTableWidgetItem(T("아직 없습니다. 우클릭을 한 번 하면 그 메뉴에 나온 항목이 여기 생깁니다."))
        ei.setFlags(Qt.ItemIsEnabled)
        tbl.setItem(trow0, 0, ei)
        tbl.setSpan(trow0, 0, 1, 5)
    n_ico = 0
    # 0.9.175 빌드 1: '끈 항목까지 모두 보기' 때만 보인 글자 = 위에서 꺼 둔 프로그램 항목 → 회색 + 안내 (위에서 끈 게 하나도 없으면 표시 안 함)
    foff = ctx_text_from_off() if off else set()
    grey = tbl.palette().color(QtGui.QPalette.Disabled, QtGui.QPalette.Text)
    n_foff = 0
    for j, (k, shown) in enumerate(trows):
        r = trow0 + j
        it = QtWidgets.QTableWidgetItem()
        it.setData(Qt.UserRole, "text:" + k)
        it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        it.setCheckState(Qt.Unchecked if k in toff else Qt.Checked)
        tbl.setItem(r, 0, it)
        is_foff = k in foff
        n_foff += is_foff
        for c, txt in enumerate([shown, T("위 목록에서 꺼 둔 프로그램 항목") if is_foff else T("메뉴 글자로 숨김"), "-", "-"], 1):
            ci = QtWidgets.QTableWidgetItem(txt)
            if is_foff:
                ci.setForeground(grey)
                ci.setToolTip(T("위 목록에서 꺼 둔 프로그램이 붙이는 항목이라, 여기 체크와 상관없이 메뉴에 안 나옵니다.") + "\n"
                              + T("메뉴에 나오게 하려면 위 목록에서 그 프로그램을 켜세요."))
            else:
                ci.setToolTip(T("4Dir 우클릭 메뉴에서 이 글자의 항목만 숨깁니다. 메뉴 뜨는 속도는 그대로입니다."))
            if c == 1:
                ico = _ctx_text_icon(k)   # 0.9.172 빌드 2
                if ico is not None:
                    ci.setIcon(ico)
                    n_ico += 1
                else:   # 그림 없는 항목도 글자 줄 맞춤
                    _bl = QtGui.QPixmap(16, 16)
                    _bl.fill(Qt.transparent)
                    ci.setIcon(QtGui.QIcon(_bl))
            tbl.setItem(r, c, ci)
    log.info("항목 고르기 글자 줄 %d개 (아이콘 %d개 · 꺼 둔 프로그램 항목 %d개)", len(trows), n_ico, n_foff)
    hh = tbl.horizontalHeader()
    hh.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
    for c in (0, 2, 3, 4):
        hh.setSectionResizeMode(c, QtWidgets.QHeaderView.ResizeToContents)
    v.addWidget(tbl, 1)

    def changed(it):
        if st["busy"] or it.column() != 0 or not (it.flags() & Qt.ItemIsUserCheckable):
            return
        if str(it.data(Qt.UserRole)).startswith("text:"):   # 0.9.172 빌드 1 글자로 숨기기 줄
            st["changes"] += 1
            log.info("우클릭 메뉴 항목 고르기: 글자 '%s' %s", tbl.item(it.row(), 1).text(), "보임" if it.checkState() == Qt.Checked else "숨김")
            return
        e = by_clsid.get(it.data(Qt.UserRole))
        if e is None:
            return
        if it.checkState() == Qt.Unchecked and e["windows"] and not st["warned"]:
            st["warned"] = True   # 윈도우 기본 항목은 창 하나에 한 번만 묻기
            if not _ctx_ext_warn(dlg, e["name"]):
                st["busy"] = True
                it.setCheckState(Qt.Checked)
                st["busy"] = False
                st["warned"] = False
                log.info("우클릭 메뉴 항목 고르기: 윈도우 기본 '%s' 끄기 취소", e["name"])
                return
        st["changes"] += 1
        log.info("우클릭 메뉴 항목 고르기: %s %s", e["name"], "켬" if it.checkState() == Qt.Checked else "끔")
    tbl.itemChanged.connect(changed)
    row = QtWidgets.QHBoxLayout()
    b_all = QtWidgets.QPushButton(T("모두 켜기"))
    b_slow = QtWidgets.QPushButton(T("느린 것만 보기"))
    b_slow.setCheckable(True)
    b_slow.setToolTip(T("우클릭이 느렸을 때 4Dir 가 잰 시간이 0.1초 넘는 항목만 보여 줍니다"))
    note = QtWidgets.QLabel("")
    row.addWidget(b_all)
    row.addWidget(b_slow)
    row.addWidget(note, 1)
    bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
    bb.button(QtWidgets.QDialogButtonBox.Save).setText(T("저장"))
    bb.button(QtWidgets.QDialogButtonBox.Cancel).setText(T("닫기"))
    row.addWidget(bb)
    v.addLayout(row)

    def all_on():
        st["busy"] = True
        for r in range(tbl.rowCount()):
            it = tbl.item(r, 0)
            if it.flags() & Qt.ItemIsUserCheckable and it.checkState() != Qt.Checked:
                it.setCheckState(Qt.Checked)
                st["changes"] += 1
        st["busy"] = False
        log.info("우클릭 메뉴 항목 고르기: 모두 켜기")

    def slow_only(on):
        n = 0
        for r in range(len(rows)):
            e = by_clsid.get(tbl.item(r, 0).data(Qt.UserRole)) or {}
            hide = bool(on) and not (e.get("ms") is not None and e["ms"] >= CTX_EXT_SLOW_MS)
            tbl.setRowHidden(r, hide)
            n += not hide
        for r in range(len(rows), tbl.rowCount()):   # 0.9.172 빌드 1: 글자 줄은 잰 시간이 없음
            tbl.setRowHidden(r, bool(on))
        if not on:
            note.setText("")
        elif n:
            note.setText(T("느린 항목 {0}개").format(n))
        elif menuprobe.LAST:   # 리뷰 10: 잰 적은 있는데 0.1초 넘는 것이 없음
            note.setText(T("0.1초 넘게 걸린 항목이 없습니다 (잰 항목 {0}개)").format(len(menuprobe.LAST)))
        else:
            note.setText(T("아직 잰 적이 없습니다. 우클릭이 0.1초 넘게 걸리면 4Dir 가 항목마다 시간을 잽니다"))
        log.info("우클릭 메뉴 항목 고르기: 느린 것만 보기 %s (보이는 줄 %d · 잰 항목 %d)", "켬" if on else "끔", n, len(menuprobe.LAST))
    b_all.clicked.connect(lambda *_: all_on())
    b_slow.toggled.connect(slow_only)

    def sort_by(col):
        """0.9.172 빌드 6 (12/7 사용자 '걸린 시간, 이름, 프로그램 파일등으로 누르면 정렬되게'): 같은 칸 다시 누르면 반대로.
        걸린 시간은 처음 누르면 느린 것부터. 값 없는 줄('-')은 늘 맨 아래. 확장 줄·글자 줄은 섞지 않고 묶음 안에서만"""
        asc = (not st["asc"]) if st["col"] == col else (col != 4)
        st["col"], st["asc"] = col, asc

        def key(items):
            it = items[col]
            if it is None:
                return None
            if col == 0:
                return (it.flags() & Qt.ItemIsUserCheckable and it.checkState() == Qt.Checked, it.text())
            if col == 4:
                v = it.data(Qt.UserRole)
                return float(v) if v is not None else None
            t = it.text().strip()
            return t.casefold() if t and t != "-" else None

        def reorder(a, b):
            if b - a < 2:
                return
            got = [[tbl.takeItem(r, c) for c in range(5)] for r in range(a, b)]
            has = [g for g in got if key(g) is not None]
            no = [g for g in got if key(g) is None]
            has.sort(key=key, reverse=not asc)
            for r, g in enumerate(has + no, a):
                for c, it in enumerate(g):
                    if it is not None:
                        tbl.setItem(r, c, it)
        st["busy"] = True
        try:
            reorder(0, len(rows))
            if trows:
                reorder(trow0, trow0 + len(trows))
        finally:
            st["busy"] = False
        hh.setSortIndicator(col, Qt.AscendingOrder if asc else Qt.DescendingOrder)
        if b_slow.isChecked():
            slow_only(True)
        log.info("우클릭 메뉴 항목 고르기: 정렬 '%s' %s", tbl.horizontalHeaderItem(col).text(), "오름" if asc else "내림")
    hh.setSectionsClickable(True)
    hh.setSortIndicatorShown(True)
    hh.setSortIndicator(-1, Qt.AscendingOrder)
    hh.sectionClicked.connect(sort_by)
    dlg.ctx_sort = sort_by

    def save():
        new = {}
        for r in range(len(rows)):   # 0.9.172 빌드 6: 정렬돼도 맞게 CLSID 로
            it = tbl.item(r, 0)
            e = by_clsid.get(it.data(Qt.UserRole))
            if e and (it.flags() & Qt.ItemIsUserCheckable) and it.checkState() == Qt.Unchecked:
                new[e["clsid"]] = e["name"]
        for c, n in off.items():   # 지금 목록에 없는 (지운 프로그램) 끈 항목은 그대로 둠
            if not any(e["clsid"] == c for e in rows):
                new[c] = n
        texts = []
        for r in range(len(rows), tbl.rowCount()):   # 0.9.172 빌드 1 글자로 숨기기
            it = tbl.item(r, 0)
            if it is not None and (it.flags() & Qt.ItemIsUserCheckable) and it.checkState() == Qt.Unchecked:
                texts.append(str(it.data(Qt.UserRole))[5:])
        SETTINGS["ctx_text_off"] = sorted(texts)
        log.info("설정 ctx_text_off 저장 %d개: %s", len(texts), ", ".join(texts) or "없음")
        SETTINGS["ctx_ext_off"] = new
        apply_ctx_ext_off()
        st["saved"] = True
        log.info("설정 ctx_ext_off 저장 %d개: %s", len(new), ", ".join(new.values()) or "없음")
        dlg.accept()

    def finished(_r):
        if not st["saved"]:   # 리뷰 13 (0.9.172: 글자 줄 포함)
            log.info("우클릭 메뉴 항목 고르기 창: 저장 안 하고 닫음 (바꾼 것 %d번은 버림)", st["changes"])
    bb.accepted.connect(save)
    bb.rejected.connect(dlg.reject)
    dlg.finished.connect(finished)
    dlg.ctx_rows, dlg.ctx_table, dlg.ctx_all, dlg.ctx_slow, dlg.ctx_save, dlg.ctx_note = rows, tbl, b_all, b_slow, save, note
    log.info("우클릭 메뉴 항목 고르기 창: 항목 %d개 (끌 수 있는 것 %d · 끌 수 없음 %d · 꺼 둔 것 %d · 잰 것 %d) 목록 읽기 %.0fms",
             len(rows), sum(e["kind"] == "menu" for e in rows), sum(e["kind"] != "menu" for e in rows), len(off),
             sum(e.get("ms") is not None for e in rows), (time.perf_counter() - t0) * 1000)
    return dlg


def open_ctx_ext_dialog(parent):
    try:
        dlg = ctx_ext_dialog(parent)
    except Exception:
        log.exception("우클릭 메뉴 항목 고르기 창 실패")
        return
    dlg.exec()


_SLOW_DLL_SHOWN = set()


def slow_stack_notice(s, secs=None):
    """0.9.171 빌드 1: 느린 순간 기록(stacksample)의 범인 후보가 윈도우 기본이 아닌 DLL 이고 50% 이상이면
    로그에 '파일설명(DLL이름)' (0.9.182 빌드 4 부터 알림 없음, 같은 DLL 은 켠 동안 한 번). 아무 스레드에서 불러도 됨"""
    try:
        nt = (s or {}).get("notice")   # 리뷰: 만들기·하위 메뉴·재기 단계 표본만, 5개 이상 (띄우기·실행·속성 등은 기록만)
        if not nt or nt.get("pct", 0) < 50:
            return False
        k = nt["cand"].lower()
        if k in _SLOW_DLL_SHOWN:
            return False
        try:   # 0.9.172 빌드 1 (12/7 사용자 '목록에 sysfer.dll 이 없다'): 백신처럼 모든 프로그램에 끼는 DLL 은 끌 수 없음 → 기록만
            menu_dlls = menublock.menu_dll_names()
        except Exception:
            menu_dlls = frozenset()
        if k not in menu_dlls:
            log.info("느린 순간: 범인 후보 %s 는 우클릭 메뉴 항목이 아님(끌 수 없음) → 알림 안 함 (%d%%, %s)", nt["cand"], nt.get("pct", 0), s.get("label"))
            return False
        _SLOW_DLL_SHOWN.add(k)
        total = secs if secs is not None else s["secs"]   # 메뉴가 떠 있던 시간은 뺀 초
        txt = nt.get("text") or nt["cand"]
        log.warning("우클릭 메뉴 느림(알림 안 띄움): %s %d%% 표본 %d개 (%.1f초, %s)", txt, nt["pct"], nt["n"], total, s.get("label"))
        return True
    except Exception:
        log.exception("느린 순간 알림 실패")
        return False


stacksample.ON_SLOW[0] = slow_stack_notice


class VFileProgress(QtWidgets.QDialog):
    """0.9.141 빌드 2 (사용자 11/20 '아무 반응이 없으니 복사가 안 되는 줄 알 듯'): 끌어 놓은 파일을 뒤에서 받는 동안
    윈도우 '복사 중' 창처럼 작은 창. 0.4초 넘게 걸릴 때만 뜨고 끝나면 저절로 닫힘.
    TortoiseSVN 은 서버에서 다 받은 뒤에야 내용을 주므로(GetData 한 번에 몇 초) 몇 % 인지 알 수 없음 → 움직이는 막대.
    취소 단추 없음: 받는 중인 GetData 는 중간에 끊을 수 없음. 창을 닫아도 받기는 계속됨"""

    def __init__(self, parent, tgt):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowFlags(Qt.Dialog | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle(T("복사 중"))
        self.setWindowIcon(QtWidgets.QApplication.windowIcon())
        # 빌드 3 (사용자 11/20 '윈도우랑 비슷한 디자인, 진행바가 너무 얇아 눈에 안 띔'): 윈도우 복사 창처럼
        # 위 띠(그라데이션 + 큰 파란 글자) · 대상 줄 · 굵은 초록 막대 · 아래 회색 띠
        dark = self.palette().color(QtGui.QPalette.Window).lightness() < 128
        c = (dict(bg="#202020", fg="#e6e6e6", band="qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #2b3a52, stop:1 #16223a)", head="#cfe0ff", foot="#2b2b2b", line="#3c3c3c")
             if dark else
             dict(bg="#ffffff", fg="#1a1a1a", band="qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #ffffff, stop:0.55 #e3edf8, stop:1 #1c3f73)", head="#0f3b7a", foot="#f0f0f0", line="#dfdfdf"))
        self.setObjectName("vfp")
        self.setStyleSheet(f"#vfp {{ background:{c['bg']}; }} #vfpBand {{ background:{c['band']}; }} #vfpHead {{ color:{c['head']}; background:transparent; }}"
                           f" #vfpDst {{ color:{c['fg']}; }} #vfpFoot {{ background:{c['foot']}; border-top:1px solid {c['line']}; }}")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        band = QtWidgets.QFrame(); band.setObjectName("vfpBand")
        bl = QtWidgets.QVBoxLayout(band); bl.setContentsMargins(16, 12, 16, 12)
        self.head = QtWidgets.QLabel(); self.head.setObjectName("vfpHead")
        f = self.head.font(); f.setPointSizeF(f.pointSizeF() * 1.45); self.head.setFont(f)
        bl.addWidget(self.head)
        lay.addWidget(band)
        body = QtWidgets.QVBoxLayout(); body.setContentsMargins(16, 14, 16, 18); body.setSpacing(14)
        self.dst = QtWidgets.QLabel(); self.dst.setObjectName("vfpDst")
        self.dst.setText(self.dst.fontMetrics().elidedText(T("대상: {0}").format(tgt), Qt.ElideMiddle, 440))
        self.dst.setToolTip(tgt)
        body.addWidget(self.dst)
        self.bar = _Marquee(dark)
        body.addWidget(self.bar)
        lay.addLayout(body)
        foot = QtWidgets.QFrame(); foot.setObjectName("vfpFoot"); foot.setFixedHeight(22)
        lay.addWidget(foot)
        self.setFixedWidth(500)

    def set_item(self, i, n, nm):
        txt = T("'{0}' 받는 중").format(nm) if n <= 1 else T("'{0}' 받는 중 ({1}/{2})").format(nm, i, n)
        self.head.setText(self.head.fontMetrics().elidedText(txt, Qt.ElideMiddle, 460))

    def show_on(self, gpos):
        """끌어 놓은 자리(전체 화면 좌표)가 있는 모니터 한가운데에 띄움"""
        scr = QtGui.QGuiApplication.screenAt(gpos) or self.screen()
        self.adjustSize()
        g = scr.availableGeometry()
        self.move(g.center().x() - self.width() // 2, g.center().y() - self.height() // 2)
        self.show()
        fg = self.frameGeometry()   # 제목줄까지 포함해 다시 가운데 (보이기 전엔 제목줄 높이를 모름)
        self.move(self.x() + g.center().x() - fg.center().x(), self.y() + g.center().y() - fg.center().y())
        log.info("받는 중 창 위치 모니터=%s %s 창=%s", scr.name(), g.getRect(), self.geometry().getRect())


class _Marquee(QtWidgets.QWidget):
    """윈도우 복사 창처럼 굵은(18px) 초록 막대. 몇 % 인지 모르므로 초록 덩어리가 왼→오 로 계속 흐름.
    타이머는 창이 보일 때만 돎 (닫히면 같이 사라짐)"""

    def __init__(self, dark):
        super().__init__()
        self.setFixedHeight(18)
        self.dark = dark
        self.pos_ = 0.0
        self.tm = QtCore.QTimer(self)
        self.tm.timeout.connect(self._tick)

    def showEvent(self, ev):
        self.tm.start(30)
        super().showEvent(ev)

    def hideEvent(self, ev):
        self.tm.stop()
        super().hideEvent(ev)

    def _tick(self):
        self.pos_ = (self.pos_ + 0.012) % 1.0
        self.update()

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        r = self.rect().adjusted(0, 0, -1, -1)
        p.setPen(QtGui.QColor("#5a5a5a" if self.dark else "#bcbcbc"))
        p.setBrush(QtGui.QColor("#333333" if self.dark else "#e6e6e6"))
        p.drawRect(r)
        w = r.width() - 2
        bw = max(40, int(w * 0.3))
        x = int(-bw + (w + bw) * self.pos_)
        p.setClipRect(r.adjusted(1, 1, 0, 0))
        p.fillRect(QtCore.QRect(r.x() + 1 + x, r.y() + 1, bw, r.height() - 1), QtGui.QColor("#16c60c" if self.dark else "#06b025"))
        p.end()


RENAMES = {}   # 0.9.139 최근 이름 바꾸기 normcase(옛 전체 경로) → (normcase(새 전체 경로), 시각) — 순서 유지 때 제자리에 둠
KEEP_ORDER_REASONS = {"watch", "own", "rename", "after-edit", "newfolder", "newfile", "paste_image", "batch-rename", "undo",
                      "vfile", "dev", "dev2", "attrs", "datefolders", "sync", "edit", "imgedit", "show", "tag", "set"}   # F5·이동·주소 입력 등은 늘 다시 정렬


def own_changed(dirs, why, renames=()):
    """0.9.139 이슈 11: 4Dir 작업 결과 반영 요청 (dirs = 바뀐 폴더들, renames = [(옛 경로, 새 경로)])"""
    now = time.time()
    for k in [k for k, (_n, t) in RENAMES.items() if now - t > 60]:
        del RENAMES[k]
    for a, b in renames:
        RENAMES[os.path.normcase(os.path.normpath(a))] = (os.path.normcase(os.path.normpath(b)), now)
    ds = sorted({os.path.normcase(os.path.normpath(d)) for d in dirs if d})
    log.info("자체 작업 반영 %s 폴더 %s 이름바꿈 %d", why, ds, len(renames))
    try:
        OWN_SIG.changed.emit(ds, why)
    except RuntimeError:
        pass


class ScanJob(QtCore.QRunnable):
    """entry = [name, is_dir, size, mtime, attrs, full_path, sysidx, label]"""

    def __init__(self, gen, path, signals, cancel=None):
        super().__init__()
        self.gen, self.path, self.sig = gen, path, signals
        self.cancel = cancel or (lambda: False)

    def run(self):
        t0 = time.perf_counter()
        entries, err = [], ""
        try:
            if self.path == THIS_PC:
                entries = this_pc_entries()
            elif devices.is_dev(self.path):   # 휴대폰 안 (셸로 읽음)
                entries = devices.list_dir(self.path, self.cancel)
            elif archives.is_arc(self.path):   # 빌드 20 압축 파일 안 (읽기 전용)
                entries = archives.list_dir(self.path, self.cancel)
            elif is_search(self.path):
                q, folder = parse_search(self.path)

                def rows(lst):
                    return [[n, d, s, m, 0, pth, None, None] for pth, n, d, s, m in lst]
                if q == HOME_Q:   # 0.9.134 홈
                    r = home_entries()
                    if r is HOME_LATE:   # 0.9.184: '읽는 중…' 그대로 두고, 다 읽히면 HOME_SIG 로 다시
                        return
                    if r is None:
                        err = T("홈 목록이 응답하지 않습니다 (끊긴 네트워크 폴더?) — 새로 고침(F5)으로 다시 읽기")
                        self.sig.info.emit(self.gen, err)
                    else:
                        entries = r
                        self.sig.info.emit(self.gen, T("즐겨찾기 {0}개 · 최근 항목 {1}개").format(sum(1 for e in r if is_home_fav(e)), sum(1 for e in r if not is_home_fav(e))))
                elif tags.is_view(q):   # 0.9.109 태그·그룹 보기 (4Dir 안에 저장한 목록)
                    entries = rows(TAGS.rows(q))
                    self.sig.info.emit(self.gen, T('{0:,}개').format(len(entries)))   # 0.9.110: '찾는 중…' 에 멈춰 있던 것
                elif folder:   # 색인 없이 그 폴더 아래를 바로 훑기 (중간 결과를 계속 보냄)
                    flat = q == FLAT_Q   # 빌드 20 하위 폴더 펼쳐 보기: 파일만, 더 많이
                    total, scanned = search_index.folder_search(
                        folder, "*" if flat else q, self.cancel, lambda b: self.sig.partial.emit(self.gen, rows(b)),
                        limit=50000 if flat else 5000, files_only=flat)
                    self.sig.info.emit(self.gen, T('{0:,}개 찾음 (훑은 항목 {1:,}개)').format(total, scanned) + (T(" — 취소됨") if self.cancel() else ""))
                elif not SETTINGS["search_index"]:   # 0.9.158 색인 꺼짐(가볍게) → 검색 범위를 바로 훑음 (느림, 메모리 안 씀)
                    total = scanned = 0
                    t0 = time.perf_counter()
                    roots = [r["path"] for r in (SETTINGS["search_roots"] or []) if r.get("on")]
                    wq = content_query_start(q)   # 0.9.178 빌드 2: 색인을 꺼도 문서 내용(윈도우 색인)은 이름 훑기와 동시에 찾음

                    def got(b):   # 중간 결과를 바로 보여 주고, 끝에 전부를 목록으로 (전체 검색 탭은 끝날 때 목록을 통째로 바꿈)
                        rr = rows(b)
                        entries.extend(rr)
                        self.sig.partial.emit(self.gen, rr)
                    for rt in roots:
                        if self.cancel() or total >= 5000:
                            break
                        n, sc = search_index.folder_search(rt, q, self.cancel, got, limit=5000 - total)
                        total += n
                        scanned += sc
                    log.info("전체 검색(색인 꺼짐) %r: %d개 · 훑은 %d개 · %.1f초 · 범위 %s", q, total, scanned, time.perf_counter() - t0, roots)
                    msg = T('{0:,}개 찾음 (색인 꺼짐 — 직접 훑은 항목 {1:,}개)').format(total, scanned)
                    extra = content_query_merge(q, entries, wq, self.cancel, total, "(색인 꺼짐)") if wq is not None else None
                    if extra:
                        msg += " · " + extra
                    self.sig.info.emit(self.gen, msg + (T(" — 취소됨") if self.cancel() else ""))
                elif SEARCH is not None:
                    # 0.9.145 (사용자 11/22 '내용까지 검색'): 이름 색인 검색과 동시에 윈도우 색인으로 문서 내용 질의
                    wq = content_query_start(q)   # 0.9.178 빌드 2: 색인 꺼짐 길과 같은 도우미
                    res, total, ms, more = SEARCH.search(q, cancel=self.cancel, stop=True)   # 0.9.150 빌드 2: 5,000개 찾으면 멈춤 · 새 글자 치면 끊음
                    entries = rows(res)
                    note = "" if SEARCH.state == "ready" else T(" (색인 만드는 중 — 결과가 덜 나올 수 있음)")
                    msg = T('{0:,}개').format(total) + ("+" if more else "") + f" · {ms:.0f}ms" + note
                    extra = content_query_merge(q, entries, wq, self.cancel, len(res)) if wq is not None else None
                    if extra:
                        msg += " · " + extra
                    self.sig.info.emit(self.gen, msg)
            else:
                # DirEntry.stat() 은 윈도우에서 FindFirstFile 결과를 재사용 → 파일을 열지 않음
                with os.scandir(self.path) as it:
                    for de in it:
                        try:
                            st = de.stat(follow_symlinks=False)
                            isd = de.is_dir(follow_symlinks=False)
                            entries.append([de.name, isd, -1 if isd else st.st_size, st.st_mtime,
                                            st.st_file_attributes, None, None, None])
                        except OSError:
                            entries.append([de.name, False, -1, 0, 0, None, None, None])
        except Exception as e:
            err = str(e)
        self.sig.done.emit(self.gen, self.path, entries, (time.perf_counter() - t0) * 1000, err)


def _on_drive(path, d):
    return os.path.splitdrive(path or "")[0].upper() == d


def release_drive(d):
    """Windows 가 드라이브 d('K:')를 꺼내도 되냐고 물음 (v0.9.96) → 4Dir 가 잡고 있는 것 모두 놓음: 폴더 변경 감시·폴더 크기 재기·꺼내기 알림 핸들.
    탭은 그대로 두고, 실제로 빠지면 refresh_drives 가 내 PC 로 옮김. 취소되면 rewatch_drive 로 되돌림"""
    n = 0
    for w in list(WINDOWS):
        for p in w.panes:
            for v in p.views():
                if _on_drive(v.path, d):
                    if v.watcher is not None and v.watcher.directories():
                        v.watcher.removePaths(v.watcher.directories())
                        n += 1
                    if v._fsize_job is not None:
                        v._fsize_job.cancel()
                        v._fsize_job = None
        w._drop_note(d)
    if SEARCH is not None:
        SEARCH.release_drive(d)   # 검색 색인 실시간 감시도 (외장하드도 NTFS 로컬이면 기본 범위에 듦)
    log.info("꺼내기 요청 %s → 감시 %d개 풂, 폴더 크기 재기 멈춤", d, n)


def rewatch_drive(d):
    """꺼내기가 취소됨 → 보이는 탭의 감시 다시"""
    for w in list(WINDOWS):
        for p in w.panes:
            for v in p.views():
                if v.active and _on_drive(v.path, d):
                    v._watch(v.path, v.path)
    if SEARCH is not None:
        SEARCH.rewatch()
    log.info("꺼내기 취소 %s → 감시 다시", d)


def isdir_quick(path, timeout=1.0):
    """os.path.isdir 를 timeout 초만 기다림 (v0.9.96) — 응답 없으면 None (막 꽂은 외장하드·잠든 네트워크 드라이브)"""
    box = {}

    def run():
        box["v"] = os.path.isdir(path)
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(timeout)
    return box.get("v")


PC_TILE = QtCore.QSize(300, 62)   # 내 PC 타일 크기 (탐색기 타일 캡처 비슷하게)
PC_SPACE = {}   # 0.9.124 사용자 '내 PC 에 탐색기처럼 용량': 드라이브 → (전체, 남은) 바이트
PC_INFO = {}    # 드라이브 → (종류 글자, 파일 시스템, 네트워크?) — 탐색기 '자세히·타일·내용' 처럼
DRIVE_KIND = {2: "이동식 디스크", 3: "로컬 디스크", 4: "네트워크 드라이브", 5: "CD 드라이브", 6: "RAM 디스크"}


def drive_space(d, timeout=1.5):
    """드라이브 전체·남은 크기 (바이트) + 종류·파일 시스템(PC_INFO). 응답 없는 네트워크 드라이브는 timeout 초 뒤 포기(None) — 작업 스레드에서"""
    box = []

    def run():
        try:
            k = ctypes.windll.kernel32.GetDriveTypeW(d)
            fs = ctypes.create_unicode_buffer(32)
            ctypes.windll.kernel32.GetVolumeInformationW(d, None, 0, None, None, None, fs, 32)
            PC_INFO[d] = (DRIVE_KIND.get(k, "로컬 디스크"), fs.value, k == 4)
        except Exception:
            pass
        try:
            u = shutil.disk_usage(d)
            box.append((u.total, u.free))
        except OSError:
            box.append(None)
    t = threading.Thread(target=run, daemon=True, name="drive_space")
    t.start()
    t.join(timeout)
    return box[0] if box else None


def fmt_bytes(n):
    """탐색기처럼 GB·TB (소수 둘째 자리까지 3자리 숫자)"""
    for unit, k in (("TB", 1 << 40), ("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= k:
            v = n / k   # 탐색기처럼 반올림 대신 버림 (C: 999.99GB → 999GB)
            d = 0 if v >= 100 else 1 if v >= 10 else 2
            v = math.floor(v * 10 ** d) / 10 ** d
            return f"{v:.{d}f}" + unit
    return f"{n}B"


def this_pc_entries():
    """내 PC: 특수 폴더 + 드라이브 (실제 이름·아이콘). 작업 스레드에서 호출."""
    out = []   # 0.9.124 사용자: 바탕 화면·다운로드 등 폴더는 빼고 드라이브만 (윈도우 11 탐색기 내 PC 와 같게, 탐색 창엔 그대로)
    t0 = time.perf_counter()
    for d in os.listdrives():
        name, idx = shellops.real_info(d)
        out.append([d, True, -1, 0, 0, d, idx, name])
        sp = drive_space(d)
        if sp and sp[0] > 0:
            PC_SPACE[d] = sp
        else:
            PC_SPACE.pop(d, None)
    log.debug("내 PC 드라이브 용량 %d개 %.0fms", len(PC_SPACE), (time.perf_counter() - t0) * 1000)
    for name, p in devices.list_devices():   # 빌드 4: 휴대폰·카메라 등 (드라이브 글자 없음)
        out.append([name, True, -1, 0, 0, p, devices.icon_index(p), name])
    return out


class _PoolJob(QtCore.QRunnable):
    """0.9.144 빌드 3 (사용자 11/22 '내 PC 10초'): 일꾼 작업 하나를 감싸 기다린 시간·걸린 시간을 잼.
    로그(실측): 내 PC 읽기 자체는 0.06초인데 일꾼 차례를 35초 기다림 — 무엇이 일꾼 4개를 잡았는지 기록이 없었음."""

    def __init__(self, job, pool):
        super().__init__()
        self.job, self.pool = job, pool
        self.desc = pool._desc(job)
        self.t_in = time.perf_counter()
        self.started = False

    def run(self):
        pl = self.pool
        t0 = time.perf_counter()
        self.started = True
        wait = t0 - self.t_in
        key = id(self)
        with pl._lk:
            pl._run[key] = (self.desc, t0, threading.get_ident())
        if wait >= 1.0:
            log.warning("[일꾼] %s 차례를 %.1f초 기다렸다가 시작", self.desc, wait)
        try:
            self.job.run()
        finally:
            dur = time.perf_counter() - t0
            with pl._lk:
                pl._run.pop(key, None)
            if dur >= 3.0:
                log.warning("[일꾼] 오래 걸린 작업 %s %.1f초 (기다림 %.1f초)", self.desc, dur, wait)
            self.job = None


class _LoggedPool(QtCore.QThreadPool):
    """QThreadPool + 기록. 일꾼이 다 차 있을 때 넣은 작업만 2초 뒤 한 번 확인(상시 감시 없음):
    아직 못 시작했으면 그때 돌던 작업과 그 일꾼의 호출 위치를 남김(호출 위치는 10초에 한 번)"""

    def __init__(self):
        super().__init__()
        self._lk = threading.Lock()
        self._run = {}
        self._last_dump = 0.0

    @staticmethod
    def _desc(job):
        n = type(job).__name__
        for a in ("path", "p"):
            v = getattr(job, a, None)
            if isinstance(v, str) and v:
                return f"{n}({v})"
        return n

    def start(self, job, priority=0):
        w = _PoolJob(job, self)
        full = self.activeThreadCount() >= self.maxThreadCount()
        super().start(w, priority)
        if full:
            t = threading.Timer(2.0, self._check, (w,))
            t.daemon = True
            t.start()

    def _check(self, w):
        if w.started:
            return
        try:
            now = time.perf_counter()
            with self._lk:
                running = sorted(((now - t0, d, tid) for d, t0, tid in self._run.values()), reverse=True)
            log.warning("[일꾼] %s 가 %.1f초째 차례 못 받음 · 일꾼 %d/%d 사용 중: %s", w.desc, now - w.t_in,
                        self.activeThreadCount(), self.maxThreadCount(),
                        ", ".join(f"{d} {el:.1f}초" for el, d, _ in running) or "없음")
            if now - self._last_dump < 10:
                return
            self._last_dump = now
            frames = sys._current_frames()
            for el, d, tid in running:
                if tid in frames:
                    st = "".join(traceback.format_stack(frames[tid], limit=8))
                    log.warning("[일꾼] 도는 중 %s (%.1f초) 호출 위치: %s", d, el, "\n" + st)
        except Exception:
            log.exception("[일꾼] 기다림 확인 실패")


POOL = _LoggedPool()
POOL.setMaxThreadCount(4)


def _fmt_mb(n):
    return f"{n / 1073741824:.1f} GB" if n >= 1073741824 else f"{n / 1048576:.0f} MB"


def run_extract(parent, paths):
    """0.9.144 빌드 4 (사용자 11/22 문제 보고 '압축 복사 먹통·python 응답 없음'): 압축 안 항목 꺼내기를 따로 스레드에서 돌리고
    화면은 그동안 계속 그림. 0.4초 넘으면 진행 창(푼 크기 / 전체, 취소 단추). 꺼내는 동안만 0.3초마다 갱신. 결과 = 진짜 경로 목록
    (실패는 예외 그대로, 취소는 archives.Cancelled)"""
    cancel = threading.Event()
    prog = {"done": 0, "total": 0, "name": ""}
    box = {}

    def work():
        try:
            box["r"] = archives.extract_temp(paths, cancel=cancel, progress=prog)
        except BaseException as ex:   # noqa: BLE001 — 화면 스레드로 넘김
            box["e"] = ex

    th = threading.Thread(target=work, name="arc-extract", daemon=True)
    t0 = time.perf_counter()
    th.start()
    th.join(0.4)   # 작은 것은 창 없이 끝
    if th.is_alive():
        top = parent.window() if parent is not None else None
        dlg = QtWidgets.QProgressDialog(T("압축에서 꺼내는 중…"), T("취소"), 0, 0, top)
        dlg.setWindowTitle("4Dir")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.canceled.connect(cancel.set)
        loop = QtCore.QEventLoop()
        tm = QtCore.QTimer()
        tm.setInterval(300)

        def tick():
            if not th.is_alive():
                loop.quit()
                return
            d, tot = prog.get("done", 0), prog.get("total", 0)
            if tot > 0:
                dlg.setMaximum(1000)
                dlg.setValue(min(999, int(d * 1000 / tot)))
            el = time.perf_counter() - t0
            dlg.setLabelText(T("압축에서 꺼내는 중: {0}").format(prog.get("name", "")) + "\n"
                             + (f"{_fmt_mb(d)} / {_fmt_mb(tot)}" if tot > 0 else _fmt_mb(d)) + f" · {el:.0f}s"
                             + ("\n" + T("취소하는 중…") if cancel.is_set() else ""))

        tm.timeout.connect(tick)
        tm.start()
        dlg.show()
        log.info("압축 꺼내기 진행 창 띄움 (%d개)", len(paths))
        loop.exec()
        tm.stop()
        dlg.close()
        dlg.deleteLater()
    th.join()
    log.info("압축 꺼내기 끝 %.1f초 %s", time.perf_counter() - t0,
             "취소" if isinstance(box.get("e"), archives.Cancelled) else "실패" if "e" in box else f"{len(box.get('r') or [])}개")
    if "e" in box:
        raise box["e"]
    return box.get("r") or []


# ================================================================ 목록 모델
COLS = [T("이름"), T("수정한 날짜"), T("유형"), T("크기"), T("위치"),   # 위치 = 검색 결과에서만 보임
        T("날짜"), T("길이"), T("만든 날짜"), T("미디어 작성 날짜"), T("사진 크기"),   # v0.9.76: 머리글 우클릭으로 보이기 (기본 숨김)
        T("상태"), T("태그"), T("별점"), T("쪽 수"), T("특성")]   # 특성 = 0.9.138 빌드 4 (A·R·H·S, 유형과 크기 사이)   # 별점 0.9.116 (처음 별점을 주면 저절로 보임)
#   # 상태 v0.9.94 · 태그 0.9.109 (처음 태그를 붙이면 저절로 보임)   # v0.9.94: 원드라이브 등 동기화 폴더 상태 (탐색기처럼 이름 바로 오른쪽)
COL_WIDTH = (322, 145, 120, 80, 320, 145, 80, 145, 145, 100, 46, 140, 84, 60, 56)
PROP_BASE = len(COLS)   # 0.9.147 윈도우 속성 열 자리: 열 번호 PROP_BASE ~ PROP_BASE+propcols.MAX_COLS-1 (고른 순서대로, 안 쓰는 자리는 숨김)


def prop_names():
    """고른 윈도우 속성 이름 목록 (예 System.Comment)"""
    return list(SETTINGS["prop_cols"] or [])[:propcols.MAX_COLS]


def prop_of(c):
    """열 번호 → 그 자리의 속성 이름 (없으면 None)"""
    n = prop_names()
    i = c - PROP_BASE
    return n[i] if 0 <= i < len(n) else None


ATTR_LETTERS = ((0x1, "R"), (0x2, "H"), (0x4, "S"), (0x20, "A"))   # 0.9.138 빌드 4 특성 열 — 탐색기와 같은 글자·순서


def attr_text(a):
    """파일 특성 숫자 → 'RA' 처럼 (탐색기 특성 열과 같게)"""
    return "".join(ch for bit, ch in ATTR_LETTERS if (a or 0) & bit)


def fmt_duration(sec):
    """길이 표시 (탐색기와 같은 시:분:초)"""
    s = int(round(sec))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


# 두 칸 비교 (v0.9.89): 결과 → (글자색, 풍선 도움말). 이쪽에만·이쪽이 새것 = 굵게 + 골라 둠 (F6 으로 반대쪽에 복사)
CMP_KIND = {"only": ("#1a7f37", T("두 칸 비교: 이쪽에만 있음")),
            "newer": ("#c2410c", T("두 칸 비교: 이쪽이 더 새것")),
            "older": ("#8a8f98", T("두 칸 비교: 반대쪽이 더 새것")),
            "diff": ("#7c3aed", T("두 칸 비교: 날짜는 같고 크기가 다름")),
            "content": ("#dc2626", T("두 칸 비교: 이름·크기는 같은데 내용이 다름")),     # v0.9.107 내용까지 비교
            "dateonly": ("#8a8f98", T("두 칸 비교: 날짜만 다름 (내용은 같음)"))}


GROUP_MARK = "\0"   # 날짜 묶음 제목 줄 (v0.9.90): 이름 앞 글자 — 파일 이름엔 못 쓰는 글자라 실제 파일과 안 겹침
class QR:
    """0.9.167 빌드 1 (토론 #27 재보고 'WinSxS 목록 보기에서 멈추고 꺼짐'): 표시 역할 번호를 정수로 미리 둠.
    PySide6 6.11 에서 Qt.DisplayRole 같은 이름은 한 번 읽을 때마다 약 3us (정수 비교 0.04us) — FileModel._data 는 호출마다
    20번쯤 비교해서, 목록 보기(항목마다 크기)는 1.7만 개 × 역할 8개 = 배치 한 번 12초 멈춤 (12/3 실측)"""
    Display = int(Qt.DisplayRole)
    Decoration = int(Qt.DecorationRole)
    Edit = int(Qt.EditRole)
    ToolTip = int(Qt.ToolTipRole)
    Font = int(Qt.FontRole)
    TextAlignment = int(Qt.TextAlignmentRole)
    Background = int(Qt.BackgroundRole)
    Foreground = int(Qt.ForegroundRole)


def is_group(e):
    return e[0][:1] == GROUP_MARK


def kind_of(e):
    """형식 단추·형식 묶기용 종류: 폴더 '/', 파일은 소문자 확장명('.jpg'), 확장명 없으면 ''"""
    if e[1]:
        return "/"
    return os.path.splitext(e[0])[1].lower()


def kind_label(k):
    return T("폴더") if k == "/" else (k[1:].upper() if k else T("확장명 없음"))


def type_bucket(e):
    """형식별 묶기 (빌드 17): (순서, 묶음 이름) — 폴더 먼저, 그다음 확장명 가나다(ABC)순, 확장명 없음은 끝"""
    k = kind_of(e)
    return (0, "", kind_label(k)) if k == "/" else ((2, "", kind_label(k)) if not k else (1, k, kind_label(k)))


def date_bucket(ts, now=None):
    """수정한 날짜 → (순서, 묶음 이름). 윈도우 탐색기 '날짜별 그룹' 과 같은 칸: 오늘·어제·이번 주·지난주·이번 달·지난달·올해·오래전.
    주 시작 요일은 윈도우 지역 설정(QLocale)"""
    if not ts:
        return 8, T("날짜 없음")
    now = time.time() if now is None else now
    lt = time.localtime(now)
    today = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    day = 86400
    first = QtCore.QLocale().firstDayOfWeek().value   # 1=월 … 7=일
    back = (lt.tm_wday + 1 - first) % 7               # 오늘이 주 시작에서 며칠째
    week = today - back * day
    month = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    pm = (lt.tm_year, lt.tm_mon - 1) if lt.tm_mon > 1 else (lt.tm_year - 1, 12)
    last_month = time.mktime((pm[0], pm[1], 1, 0, 0, 0, 0, 0, -1))
    year = time.mktime((lt.tm_year, 1, 1, 0, 0, 0, 0, 0, -1))
    for i, (start, name) in enumerate(((today, T("오늘")), (today - day, T("어제")), (week, T("이번 주")),
                                       (week - 7 * day, T("지난주")), (month, T("이번 달")), (last_month, T("지난달")),
                                       (year, T("올해")))):
        if ts >= start:
            return i, name
    return 7, T("오래전")


IN_USE_ASK = None   # 시험용: 정해 두면 창 대신 이 함수가 답함 (True = 다시 시도)


def ask_remote_delete(parent, ps):
    """0.9.187 빌드 1 (사용자 12/17 '4dir 이 잡는 경우가 없어야'): 네트워크 파일이 있으면 4Dir 가 한 번만 묻고 윈도우 확인 창은 안 띄움.
    윈도우가 숨김·시스템 파일(Thumbs.db)을 다시 묻는 창은 그 파일을 4Dir 안에서 열어 둠 → '파일이 Python 에서 열려 있으므로' 로 삭제 실패(재현함).
    반환: None = 네트워크 아님(원래대로) · True = 완전히 삭제(묻지 않고) · False = 취소"""
    remote = [p for p in ps if foldersize.is_remote(os.path.normpath(p))]
    if not remote:
        return None
    box = QtWidgets.QMessageBox(parent)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle(T("삭제"))
    names = [os.path.basename(os.path.normpath(p)) for p in ps[:5]] + (["…"] if len(ps) > 5 else [])
    box.setText(T("{0}개 항목을 완전히 삭제할까요?").format(len(ps)) + "\n" + T("휴지통으로 가지 않아 되돌릴 수 없습니다.") + "\n\n" + "\n".join(names))
    pb = box.addButton(T("영구 삭제"), QtWidgets.QMessageBox.DestructiveRole)
    cb = box.addButton(T("취소"), QtWidgets.QMessageBox.RejectRole)
    box.setDefaultButton(pb)   # 윈도우 확인 창도 Enter = 예
    box.setEscapeButton(cb)
    box.exec()
    yes = box.clickedButton() is pb
    log.info("삭제: 네트워크 경로 %d/%d개 → 휴지통 없음, 4Dir 확인 창 → %s", len(remote), len(ps), "완전히 삭제" if yes else "취소")
    return yes


def in_use_dialog(src, app=None):
    """0.9.163 빌드 10 (사용자 12/1 '탐색기랑 똑같이'): 탐색기 '사용 중인 파일' 창과 같은 모양 —
    ⚠ '파일이 Excel에서 열려 있으므로 이 작업을 완료할 수 없습니다.' / '파일을 닫고 다시 시도하십시오.' /
    파일 아이콘 + 이름·유형·만든 이·크기·수정한 날짜(윈도우 세부 정보와 같은 글자) / [다시 시도(R)] [취소]. 다시 시도 = Accepted"""
    import inuse
    src = os.path.normpath(src)   # 윈도우 속성 읽기는 / 경로를 거부함
    app = app or inuse.app_name(src)
    d = QtWidgets.QDialog(QtWidgets.QApplication.activeWindow())
    d.setWindowTitle(T("사용 중인 파일"))
    d.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
    lay = QtWidgets.QVBoxLayout(d)
    lay.setContentsMargins(20, 18, 16, 14)
    top = QtWidgets.QHBoxLayout()
    warn = QtWidgets.QLabel()
    warn.setPixmap(d.style().standardIcon(QtWidgets.QStyle.SP_MessageBoxWarning).pixmap(32, 32))
    warn.setAlignment(Qt.AlignTop)
    top.addWidget(warn)
    top.addSpacing(10)
    body = QtWidgets.QVBoxLayout()
    msg = (T("파일이 {0}에서 열려 있으므로 이 작업을 완료할 수 없습니다.").format(app) if app
           else T("파일이 다른 프로그램에서 열려 있으므로 이 작업을 완료할 수 없습니다."))
    m1 = QtWidgets.QLabel(msg)
    m1.setObjectName("inUseMsg")
    body.addWidget(m1)
    body.addSpacing(8)
    body.addWidget(QtWidgets.QLabel(T("파일을 닫고 다시 시도하십시오.")))
    body.addSpacing(10)
    info = QtWidgets.QHBoxLayout()
    name = os.path.basename(src)
    ic = shellops.icon_for(name, False, 48)
    ic = ic if isinstance(ic, QtGui.QIcon) else QtGui.QIcon(ic)
    il = QtWidgets.QLabel()
    il.setPixmap(ic.pixmap(48, 48))
    il.setAlignment(Qt.AlignTop)
    info.addWidget(il)
    info.addSpacing(8)
    rows = [name]
    try:
        pv = propcols.read(src, ["System.ItemTypeText", "System.Author", "System.Size", "System.DateModified"])
        for k in ("System.ItemTypeText", "System.Author", "System.Size", "System.DateModified"):
            if pv.get(k, ("", None))[0]:
                rows.append(f"{propcols.display_name(k)}: {pv[k][0]}")
    except Exception:
        log.exception("사용 중 파일 정보 못 읽음 %s", src)
    det = QtWidgets.QLabel("\n".join(rows))
    det.setObjectName("inUseInfo")
    det.setTextInteractionFlags(Qt.TextSelectableByMouse)
    info.addWidget(det)
    info.addStretch(1)
    body.addLayout(info)
    top.addLayout(body)
    lay.addLayout(top)
    lay.addSpacing(12)
    bb = QtWidgets.QHBoxLayout()
    bb.addStretch(1)
    retry = QtWidgets.QPushButton(T("다시 시도(&R)"))
    retry.setDefault(True)
    retry.setAutoDefault(True)
    cancel = QtWidgets.QPushButton(T("취소"))
    for b in (retry, cancel):
        b.setMinimumWidth(96)
        bb.addWidget(b)
    retry.clicked.connect(d.accept)
    cancel.clicked.connect(d.reject)
    lay.addLayout(bb)
    d.retry_btn, d.cancel_btn = retry, cancel
    log.info("사용 중인 파일 창: %s / %s", msg, " · ".join(rows))
    return d


def in_use_retry(src, old, new, idx, model):
    """0.9.163 빌드 8 (사용자 12/1 메일 '탐색기는 사용 중인 파일 이름을 바꾸면 입력값이 남고, 파일을 닫으면 바뀜'):
    탐색기 '사용 중인 파일' 창처럼 — 묻는 동안 목록엔 새 이름을 보여 주고, 다시 시도 = True, 취소 = 원래 이름으로 돌림"""
    log.info("이름변경: 다른 프로그램이 사용 중 → 다시 시도/취소 묻기 %s -> %s", src, new)
    e = model.rows[idx.row()] if idx.row() < len(model.rows) else None
    if e is not None:
        e[0] = new
        model.dataChanged.emit(idx, idx)
    if IN_USE_ASK is not None:
        again = IN_USE_ASK(src, new)
    else:
        again = in_use_dialog(src).exec() == QtWidgets.QDialog.Accepted
    log.info("이름변경 사용 중 → %s", "다시 시도" if again else "취소")
    if e is not None and idx.row() < len(model.rows) and model.rows[idx.row()] is e:
        e[0] = old   # 다시 시도면 성공한 뒤 setData 가 새 이름으로 바꿈
        model.dataChanged.emit(idx, idx)
    return again


class DirModel(QtCore.QAbstractTableModel):
    renamed = QtCore.Signal(str, str)
    rename_failed = QtCore.Signal(str)   # 0.9.136 이름 바꾸기 실패한 그 파일(전체 경로) → 목록이 다시 고름

    def __init__(self, parent=None):
        super().__init__(parent)
        self.path = ""
        self.all = []      # 폴더의 전체 항목 (정렬됨)
        self.rows = []     # 화면에 보이는 항목 (빠른 필터 적용)
        self.filter = ""
        self.hl = ""       # 0.9.162 빌드 9 토론 #22 강조 필터 글자 (맞는 이름만 배경색, 나머지도 보임)
        self._hl_ok = None
        self.sort_col, self.sort_order = 0, Qt.AscendingOrder
        self.icon_px = 16
        self.svn = {}      # 이름 → SVN 상태 (svnstat.folder_status, 따로 늦게 채움)
        self.cmp = {}      # 이름 → 두 칸 비교 결과 (v0.9.89, Main.compare_panes) — 다시 읽으면 지움
        self.cloud = None       # 동기화 폴더(원드라이브 등) 안이면 그 등록 이름 (v0.9.94 상태 열)
        self.group_on = False   # 자세히 보기일 때만 날짜 묶음 (v0.9.90, Page.set_mode) — 아이콘 보기는 묶지 않음
        self.n_groups = 0       # rows 안 묶음 제목 줄 수 (항목 수 셀 때 뺌)
        self.folded = set()     # 0.9.134 빌드 7 홈: 접은 묶음 (GROUP_MARK+제목)
        self.n_folded = 0       # 접혀 안 보이는 항목 수 (항목 수에는 셈)
        self.thumbs_on = False   # 아이콘 보기 + 미리보기 켬 → 그림 파일은 미리보기 (thumbs.py)
        self.covers_ok = False   # 빌드 17 폴더 표지 가능한 폴더 (네트워크·휴대폰·내 PC 아님)
        self.thumb_px = 16       # 실제 화면 픽셀 크기 (배율 반영)
        self.ovl_on = False      # SVN 아닌 폴더 + 설정 켬 → 윈도우 겹침 아이콘(Git·Perforce 등) (overlays.py)
        self.multi = None        # 0.9.190 여러 개 탐색기처럼 이름 바꾸기: 고치는 동안 고른 경로들 [고치는 것, 나머지…]
        self.only = None         # 0.9.127 빌드 5 고른 것만 보기: 보일 이름들 (None = 모두)
        MODELS.append(self)
        self.destroyed.connect(lambda *_a, m=self: MODELS.remove(m) if m in MODELS else None)   # 탭 닫으면 빠짐

    def thumb_ready(self, path, folder, px, overlay=False):
        """미리보기·겹침 아이콘 하나 완성 → 그 줄만 다시 그림"""
        if (not self.ovl_on if overlay else not self.thumbs_on) or px != self.thumb_px:
            return
        same = os.path.normcase(folder) == os.path.normcase(self.path)
        low = path.lower()
        for r, e in enumerate(self.rows):
            if (same and not e[5] and os.path.join(self.path, e[0]).lower() == low) or (e[5] and e[5].lower() == low):
                ix = self.index(r, 0)
                self.dataChanged.emit(ix, ix, [Qt.DecorationRole])
                return

    def icon_ready(self, path, folder):
        """0.9.112 파일 고유 아이콘 하나 받음 → 그 줄만 다시 그림"""
        same = os.path.normcase(folder) == os.path.normcase(self.path or "")
        low = path.lower()
        for r, e in enumerate(self.rows):
            if (same and not e[5] and os.path.join(self.path, e[0]).lower() == low) or (e[5] and e[5].lower() == low):
                ix = self.index(r, 0)
                self.dataChanged.emit(ix, ix, [Qt.DecorationRole])
                return

    def full(self, e):
        return e[5] or os.path.join(self.path, e[0])

    def svn_status(self, row):
        if not self.svn or row >= len(self.rows):
            return None
        e = self.rows[row]
        return self.svn.get(e[5] if is_home(self.path) and e[5] else e[0])   # 0.9.135 빌드 3 홈: 전체 경로로 (즐겨찾기 바·탐색 창과 같은 4Dir SVN 표시)

    def _merged(self, entries):
        """0.9.139 이슈 11 '자동 재정렬 끔': 있던 항목은 그 자리(내용만 새것), 없어진 것은 빠지고, 새 항목은 맨 아래 (새로 읽은 순서)"""
        key = lambda e: os.path.normcase(e[5] or os.path.join(self.path, e[0]))
        new = {key(e): e for e in entries}
        out, used = [], set()
        for e in self.all:
            if is_group(e):
                continue
            k = key(e)
            if k not in new and k in RENAMES and RENAMES[k][0] in new:   # 4Dir 에서 이름 바꾼 것 → 그 자리
                k = RENAMES[k][0]
            if k in new and k not in used:
                out.append(new[k])
                used.add(k)
        added = [e for e in entries if key(e) not in used]
        log.info("순서 유지 합치기 %s 그대로 %d 빠짐 %d 새로 %d", self.path, len(out), len(self.all) - len(out), len(added))
        return out + added

    def set_entries(self, path, entries, keep_order=False):
        keep_order = keep_order and path == self.path and bool(self.all)
        merged = self._merged(entries) if keep_order else None   # self.all 이 바뀌기 전에 (있던 순서 기준)
        self.beginResetModel()
        self.cmp = {}   # 두 칸 비교 표시는 목록이 바뀌면 지움 (복사 뒤 등)
        if path != self.path:
            self.svn = {}   # 같은 폴더 다시 읽기면 새 상태가 올 때까지 이전 표시 유지(깜빡임 방지)
        # 버전 관리 표시(윈도우): SVN 작업 폴더는 4Dir 배지를 쓰므로 제외. 다시 읽을 때마다 그 폴더 결과는 새로 물어봄(커밋 등)
        self.ovl_on = bool(OPTS["vcs_overlay"] and path and ((path != THIS_PC and not is_search(path) and svnstat.wc_root(path) is None)
                                                         or is_home(path)))   # 0.9.134 빌드 6 홈: 탐색기 홈처럼 SVN 표시(셸 겹침 아이콘, 항목마다 실제 경로)
        if self.ovl_on and OVL is not None:
            OVL.forget(path)
        pc_changed = (self.path == THIS_PC) != (path == THIS_PC)
        self.path, self.all = path, entries
        if pc_changed:   # 내 PC ↔ 폴더: 머리글 이름이 바뀜
            # 0.9.137 빌드 4: 받는 쪽을 self 로 — 창을 바로 닫아 모델이 지워지면 Qt 가 취소 (예전: 'Signal source has been deleted' 오류)
            QtCore.QTimer.singleShot(0, self, lambda: self.headerDataChanged.emit(Qt.Horizontal, 0, len(COLS) - 1))
        self.cloud = cloud.root_of(path) if path and path != THIS_PC and not is_search(path) else None
        if self.cloud:   # 0.9.142 빌드 2: 폴더(와 항목 200개 이하면 전부) 상태는 원드라이브에 물어 봄 — 탐색기와 같게
            self._cloud_ask(path, entries)
            # 0.9.170 (12/5 중국 사용자: OneDrive 폴더 첫 우클릭 11.7초): 폴더 하나·파일 하나의 윈도우 우클릭 메뉴를 뒤에서 미리 만들어 봄
            # 파일은 이 PC 에 있는 것만 (클라우드 전용 파일은 확장이 읽으면 받기가 일어남 — 폴더 표지와 같은 이유)
            warm = [next((e[0] for e in entries if e[1] and not e[7]), None),
                    next((e[0] for e in entries if not e[1] and not e[7] and cloud.state(e[4]) != "cloud"), None)]
            menuwarm.request(path, [n for n in warm if n])
        else:
            self.cstate = {}
        # 폴더 표지는 폴더 안을 훑고 첫 그림을 읽으므로 네트워크·클라우드(받기 일어남)·휴대폰·검색 결과는 제외
        self.covers_ok = bool(path and path != THIS_PC and not is_search(path) and not devices.is_dev(path) and not archives.is_arc(path)
                              and self.cloud is None and not foldersize.is_remote(path))
        if keep_order:   # 0.9.139 이슈 11: 다시 정렬 안 함 (F5·머리글 누르면 정렬)
            self.all = merged
            self.rows = self._grouped(self._filtered(self.all))
        else:
            self._sort()
        self.endResetModel()

    def _cstate(self, e):
        """동기화 상태: 원드라이브에 물어 본 값(폴더 등) → 없으면 속성 (0.9.142 빌드 2)
        빌드 3: 원드라이브는 '항상 유지' 폴더도 '이 PC 에 있음'(2)으로 알려 줌(실측) → 속성에 PINNED 가 있으면 항상 유지"""
        v = getattr(self, "cstate", {}).get(e[0])
        if v == "local" and (e[4] or 0) & cloud.A_PINNED:
            return "pinned"
        return v or cloud.state(e[4])

    def _cloud_ask(self, path, entries, again=0):
        """뒤 스레드에서 cloud.folder_states → 메인 스레드에서 상태 열만 다시 그림. 같은 폴더 다시 읽기면 전 값 유지(깜빡임 방지)
        빌드 3 (사용자 11/20 '항상 유지 누르면 파란 화살표 → 들어갔다 나오니 바뀜'): 원드라이브가 받기를 끝내도 폴더 속성은 안 바뀌어
        다시 읽기가 안 일어남 → '동기화 중' 이 하나라도 있으면 2초 뒤 다시 물어 봄 (최대 30번 = 1분, 다른 폴더로 가면 멈춤)"""
        if getattr(self, "_cstate_path", None) != path:
            self.cstate = {}
        self._cstate_path = path
        names = [e[0] for e in entries if e[1] and not e[7]]
        if len(entries) <= 200:
            names += [e[0] for e in entries if not e[1] and not e[7]]
        if not names:
            return
        self._cstate_gen = getattr(self, "_cstate_gen", 0) + 1
        gen = self._cstate_gen
        paths = [os.path.join(path, n) for n in names]

        def run():
            st = cloud.folder_states(paths)

            def apply():
                try:
                    if gen != self._cstate_gen or self.path != path:
                        return
                    self.cstate = {os.path.basename(p): v for p, v in st.items()}
                    if self.rows:
                        self.dataChanged.emit(self.index(0, 10), self.index(len(self.rows) - 1, 10))
                    # 동기화 중이면 계속, 끝난 뒤에도 3번 더(원드라이브가 '이 PC' → '항상 유지' 로 한 번 더 바꿈, 실측)
                    if "sync" in self.cstate.values():
                        self._cstate_tail = 3
                    elif again:
                        self._cstate_tail = getattr(self, "_cstate_tail", 0) - 1
                    if again < 30 and ("sync" in self.cstate.values() or (again and self._cstate_tail > 0)):
                        QtCore.QTimer.singleShot(2000, self, lambda: (gen == self._cstate_gen and self.path == path
                                                                      and self._cloud_ask(path, self.all, again + 1)))
                    elif again:
                        log.info("동기화 중 다시 묻기 끝 %d번 %s → %s", again, path, self.cstate)
                except RuntimeError:   # 칸이 닫힘
                    pass
            MAIN_CALL.call.emit(apply)
        threading.Thread(target=run, daemon=True, name="cloud-state").start()

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(COLS) + propcols.MAX_COLS   # 0.9.147 속성 열 자리 고정 (켜고 끌 때 모델 다시 안 만듦)

    PC_HEAD = {1: "종류" if i18n.lang == "ko" else T("유형"), 2: T("전체 크기"), 3: T("사용 가능한 공간")}   # 0.9.124 내 PC 자세히 = 탐색기와 같은 열 ('종류' 번역은 Category 라 다른 언어는 '유형')

    def headerData(self, s, o, role=Qt.DisplayRole):
        if o == Qt.Horizontal and role == Qt.DisplayRole:
            if self.path == THIS_PC and s in self.PC_HEAD:
                return self.PC_HEAD[s]
            if s >= PROP_BASE:   # 0.9.147 윈도우 속성 열 (4Dir 열과 이름 같으면 ' (Windows)')
                nm = prop_of(s)
                return propcols.label(nm, COLS) if nm else ""
            return COLS[s]
        if role == Qt.InitialSortOrderRole and o == Qt.Horizontal and s in (1, 5, 7, 8) and self.path != THIS_PC:
            return _ord(Qt.DescendingOrder)   # 0.9.186 빌드 3 (사용자 12/17): 날짜 머리글을 처음 누르면 최신순 (또 누르면 반대로)
        return None

    def data(self, idx, role=Qt.DisplayRole):
        r = self._data(idx, role)
        if role == QR.Display and RTL and r and isinstance(r, str):   # 0.9.162 오른쪽→왼쪽 화면: 이름·날짜·크기 글자 순서 안 섞이게 묶음
            return i18n.ltr(r)
        return r

    def _data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid():
            return None
        e, c = self.rows[idx.row()], idx.column()
        if e[0][:1] == GROUP_MARK:   # 날짜 묶음 제목 줄 — 글자는 CheckDelegate.paint 가 그림
            return e[7] if role == QR.Display and c == 0 else None
        if c >= PROP_BASE and role in (QR.Display, QR.ToolTip):   # 0.9.147 윈도우 속성 열 (풍선 = 전체 글)
            return self._pprop_text(e, c)
        if role == QR.Display and self.path == THIS_PC and c in (1, 2, 3):   # 0.9.124 내 PC: 종류 · 전체 크기 · 사용 가능한 공간
            if c == 1:
                return T(PC_INFO[e[5]][0]) if e[5] in PC_INFO else (T("파일 폴더") if e[1] and not e[0].endswith(":\\") else "")
            sp = PC_SPACE.get(e[5])
            return fmt_bytes(sp[0 if c == 2 else 1]) if sp else ""
        if role == QR.Display:
            if c == 0:
                if e[7]:
                    return e[7]
                if not OPTS["show_ext"] and not e[1]:
                    return os.path.splitext(e[0])[0] or e[0]
                return e[0]
            if c == 1:
                return win_datetime(e[3]) if e[3] else ""
            if c == 2:
                if e[5] and e[0].endswith(":\\"):
                    return T("드라이브")
                return shellops.type_for(e[0], e[1])
            if c == 3:
                if e[2] < 0 and self.path == THIS_PC and e[5] in PC_SPACE:   # 0.9.124 드라이브 남은 크기 (막대는 CheckDelegate)
                    return T("{0} 남음").format(fmt_bytes(PC_SPACE[e[5]][1]))
                return "" if e[2] < 0 else win_kbsize(e[2])
            if c == 4:
                return os.path.dirname(e[5]) if e[5] and not e[7] else ""
            if c == 14:   # 0.9.138 빌드 4 특성 (A·R·H·S)
                return "" if e[7] or self.path == THIS_PC else attr_text(e[4])
            if c == 11:   # 0.9.109 태그
                return ", ".join(TAGS.tags_of(self.full(e))) if TAGS.files and not e[7] else ""
            if c == 12:   # 0.9.116 별점
                return labels.Ratings.text(RATINGS.get(self.full(e))) if RATINGS.data and not e[7] else ""
            if c == 7:
                ct = 0 if e[7] else shellprops.created(self.full(e), e[3])
                return win_datetime(ct) if ct else ""
            if c in PROP_COLS:   # v0.9.76 셸 속성 열 — 아직 안 읽었으면 빈칸 + 뒤에서 읽기
                if e[1] or e[7]:
                    return win_datetime(e[3]) if c == 5 and e[3] else ""
                d = shellprops.cached(self.full(e), e[3])
                if d is None:
                    self._want_props()
                    return win_datetime(e[3]) if c == 5 and e[3] else ""
                v = d.get(PROP_COLS[c])
                if c == 5:
                    return win_datetime(v or e[3]) if (v or e[3]) else ""
                if v is None:
                    return ""
                if c == 6:
                    return fmt_duration(v)
                if c == 8:
                    return win_datetime(v)
                if c == 13:   # 0.9.116 쪽 수
                    return f"{v:,}"
                return f"{v[0]} x {v[1]}"
        elif role == QR.Edit and c == 0:
            return e[0]
        elif c == 10 and self.cloud and role in (QR.Decoration, QR.ToolTip):   # 동기화 상태 (v0.9.94)
            st = self._cstate(e)
            return cloud.icon(st, self.icon_px if self.icon_px <= 20 else 16) if role == QR.Decoration else cloud.STATES[st][1]
        elif role == QR.Decoration and c == 0:
            if e[1] and e[6] is None and fileicons.wants(e[0], True, e[4]):   # 0.9.149 토론 #15: desktop.ini 로 바꾼 폴더 아이콘 (표지보다 먼저 — 탐색기와 같게)
                fp = self.full(e)
                if not (devices.is_dev(fp) or archives.is_arc(fp) or ftpfs.is_url(fp)):
                    idx = ficon_service().get(fp, e[3])
                    if idx is not None and idx >= 0 and idx != shellops.ext_index(e[0], True):
                        return shellops.icon_for(e[0], e[1], self.icon_px, idx)
            if self.thumbs_on and not e[1] and thumbs.has_preview(e[0]) and not devices.is_dev(self.full(e)) and not archives.is_arc(self.full(e)):   # 휴대폰 사진 미리보기는 2차 · 0.9.121 PDF 첫 쪽
                pm = thumbs_service().get(self.full(e), e[3], self.thumb_px)
                if pm is not None:
                    pm.setDevicePixelRatio(self.thumb_px / max(1, self.icon_px))
                    return pm
            elif self.thumbs_on and e[1] and OPTS["folder_covers"] and self.icon_px >= 48 and self.covers_ok:   # 폴더 표지 (빌드 17)
                pm = thumbs_service().get(self.full(e), e[3], self.thumb_px)
                if pm is not None:
                    pm.setDevicePixelRatio(self.thumb_px / max(1, self.icon_px))
                    return pm
            if self.ovl_on and not (e[5] and e[0].endswith(":\\")) and not (e[1] and is_home(self.path)):   # 빌드 3: 홈 폴더 = 4Dir SVN 표시
                pm = overlay_service().get(self.full(e), e[3], self.thumb_px)
                if pm:
                    pm.setDevicePixelRatio(max(1.0, pm.width() / max(1, self.icon_px)))
                    return pm
            if e[6] is None and fileicons.wants(e[0], e[1]):   # 0.9.112 exe 등은 그 파일의 아이콘 (받기 전엔 기본 그림)
                fp = self.full(e)
                if not (devices.is_dev(fp) or archives.is_arc(fp)):
                    idx = ficon_service().get(fp, e[3])
                    if idx is not None and idx >= 0:
                        return shellops.icon_for(e[0], e[1], self.icon_px, idx)
            if e[1] and e[6] is None and self.thumbs_on and OPTS["folder_covers"] and self.icon_px >= 48 and self.covers_ok and thumbs.FOLDER_BASE is None:
                pm = QtGui.QPixmap(thumbs.empty_folder(self.thumb_px))   # 빌드 4: 표지가 직접 그린 폴더일 때만 빈 폴더도 같은 모양 (빌드 6 부터 보통은 윈도우 아이콘 바탕이라 윈도우 아이콘 그대로)
                pm.setDevicePixelRatio(self.thumb_px / max(1, self.icon_px))
                return pm
            return shellops.icon_for(e[0], e[1], self.icon_px, e[6])
        elif role == QR.TextAlignment and c == 2 and self.path == THIS_PC:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        elif role == QR.TextAlignment and c in (3, 6, 13):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        elif role == QR.Foreground and self.cmp and e[0] in self.cmp:
            return QtGui.QColor(CMP_KIND[self.cmp[e[0]]][0])
        elif role == QR.Font and self.cmp and self.cmp.get(e[0]) in ("only", "newer"):
            f = QtGui.QFont()
            f.setBold(True)
            return f
        elif (role == QR.Font and COLOR_RULES.any_bold and not e[7] and self.path != THIS_PC
              and COLOR_RULES.bold(e[0], e[1], e[3])):   # 0.9.175 빌드 6 파일 색 규칙 '굵게'
            f = QtGui.QFont()
            f.setBold(True)
            return f
        elif role == QR.Background and self._hl_ok is not None and self._hl_ok(e):   # 0.9.162 빌드 9 강조 필터
            return QtGui.QColor(HL_BG[bool(SETTINGS["dark"])])
        elif role == QR.Background and LABELS.data:
            lc = LABELS.get(self.full(e))
            b = labels.bg(lc, SETTINGS["dark"]) if lc else ""
            if b:
                return QtGui.QColor(b)
        elif role == QR.ToolTip and c == 0 and self.cmp and e[0] in self.cmp:
            return CMP_KIND[self.cmp[e[0]]][1]
        elif role == QR.Foreground and c == 12:   # 별점 = 금색
            return QtGui.QColor("#d99a00")
        elif role == QR.Foreground and c == 11 and TAGS.files and TAGS.tags_of(self.full(e)):   # 태그 = 첫 태그 색
            return QtGui.QColor(TAGS.color(TAGS.tags_of(self.full(e))[0]))
        elif (role == QR.Foreground and COLOR_RULES.rules and not e[7] and self.path != THIS_PC
              and (rc := COLOR_RULES.color(e[0], e[1], e[3])) is not None):   # 0.9.127 빌드 5 파일 색 규칙
            return rc
        elif role == QR.Foreground and (e[4] & HIDDEN_MASK):
            return QtGui.QColor(140, 140, 140)
        elif role == QR.Foreground:
            # 탐색기와 같게: 이름 = 진한 검정, 날짜·유형·크기 = 회색 (10/6 탐색기 캡처 실측 #000000 / #6d6d6d)
            return LIST_TEXT[bool(SETTINGS["dark"])][0 if c == 0 else 1]
        elif role == QR.ToolTip and self.path == THIS_PC and e[5] in PC_SPACE:
            tot, free = PC_SPACE[e[5]]
            return f"{e[7] or e[5]}\n" + T("{0} 중 {1} 사용 가능").format(fmt_bytes(tot), fmt_bytes(free))
        elif role == QR.ToolTip and c == 0 and e[5]:
            if CONTENT_HITS and is_search(self.path):   # 0.9.145 내용 결과: 찾은 문장 조각
                sn = content_snip(parse_search(self.path)[0], e)
                if sn is not None:
                    return e[5] + "\n\n" + (sn or T("(문서 내용에서 찾음)"))
            return e[5]
        return None

    # v0.9.94: Qt 가 폴더 열 때 줄마다 flags 를 부름(3만 줄 = 6만 번, 실측) — 매번 enum OR 하면 1.4초 → 미리 만든 값 돌려줌
    _F_ROW = Qt.ItemIsSelectable | Qt.ItemIsEnabled | Qt.ItemNeverHasChildren | Qt.ItemIsDragEnabled
    _F_NAME = _F_ROW | Qt.ItemIsEditable

    def flags(self, idx):
        r = idx.row()
        if r < 0:
            return Qt.NoItemFlags
        rows = self.rows
        if r < len(rows) and rows[r][0][:1] == GROUP_MARK:
            return Qt.NoItemFlags   # 묶음 제목: 못 고름·키보드 이동도 건너뜀
        return self._F_NAME if idx.column() == 0 and self.path != THIS_PC else self._F_ROW

    def setData(self, idx, value, role=Qt.EditRole):
        if role != Qt.EditRole or idx.column() != 0:
            return False
        e = self.rows[idx.row()]
        new = str(value).strip()
        if not new or new == e[0]:
            return False
        src = self.full(e)
        multi, self.multi = self.multi, None
        if multi and multi[0] == src:
            return self._rename_multi(multi, new)
        if archives.is_ftp(src):   # 0.9.109 FTP 이름 바꾸기 — 0.9.110: 뒤 스레드로 (서버가 느리면 화면이 멈추던 것)
            here = self.path

            def run():
                try:
                    ftpfs.rename(src, new)
                    DEV_SIG.done.emit(here, True, "", "")
                except Exception as ex:
                    log.warning("FTP 이름 바꾸기 실패 %s: %s", src, ex)
                    DEV_SIG.done.emit(here, False, T('이름을 바꿀 수 없습니다.\n{0}').format(ex), "")
            threading.Thread(target=run, daemon=True, name="ftp-rename").start()
            e[0] = new
            self.dataChanged.emit(idx, idx)
            return True
        if archives.is_arc(src):   # 압축 안: 읽기 전용
            return False
        if devices.is_dev(src):   # 휴대폰: 셸로 이름 바꾸고 다시 읽음
            here = self.path
            log.info("휴대폰 이름 바꾸기 %s -> %s", e[0], new)
            devices.run_op("rename", 0, [src], new_name=new, done=lambda ok, err: DEV_SIG.done.emit(here, ok, err, ""))
            e[0] = new
            self.dataChanged.emit(idx, idx)
            return True
        dst = os.path.join(os.path.dirname(src), new)   # 검색 결과는 항목마다 폴더가 다름
        while True:
            try:
                os.rename(src, dst)
                break
            except OSError as ex:
                log.warning("이름변경 실패 %s -> %s : %s (winerror=%s)", src, dst, ex, getattr(ex, "winerror", None))
                if getattr(ex, "winerror", None) in (32, 33) and in_use_retry(src, e[0], new, idx, self):   # 0.9.163 빌드 8 탐색기처럼 '다시 시도'
                    continue
                if getattr(ex, "winerror", None) not in (32, 33):
                    QtWidgets.QMessageBox.warning(None, T("이름 바꾸기"), T('이름을 바꿀 수 없습니다.\n{0}').format(ex))
                self.rename_failed.emit(src)   # 0.9.136 사용자 11/12: 다른 파일 눌러 끝냈어도 실패하면 그 파일로 돌아감
                return False
        log.info("이름변경 %s -> %s", src, new)
        own_changed([os.path.dirname(src)], "rename", [(src, dst)])   # 0.9.139 같은 폴더를 보는 다른 칸도
        push_undo("rename", (dst, src), T('이름 바꾸기 ({0} → {1})').format(os.path.basename(src), new))
        e[0] = new
        if e[5]:
            e[5] = dst
        self.dataChanged.emit(idx, idx)
        self.renamed.emit(src, dst)
        if TAGS.files or TAGS.sets:
            TAGS.rename(src, dst)   # 0.9.109 태그·묶음도 따라감
        if RATINGS.data:
            RATINGS.rename(src, dst)   # 0.9.116 별점도
        return True

    def _rename_multi(self, paths, new):
        """0.9.190 받은 의견: 여러 개 고르고 F2 → 탐색기처럼 '이름 (1)', '이름 (2)'… (확장명은 각자 그대로, 고친 것이 1번).
        고르지 않은 파일이 쓰는 번호는 건너뜀. 하나라도 안 되면 모두 원래대로, Ctrl+Z 한 번에 되돌림"""
        import batchrename
        at = {self.full(e): e for e in self.rows if not is_group(e)}
        paths = [p for p in paths if p in at]
        ext = "" if at[paths[0]][1] else os.path.splitext(at[paths[0]][0])[1]
        stem = new[:-len(ext)] if ext and new.lower().endswith(ext.lower()) else batchrename.split_ext(new, at[paths[0]][1])[0]
        stem = stem.strip()
        if not stem:
            return False
        mine, moves, n = {os.path.normcase(p) for p in paths}, [], 0
        for p in paths:
            ex = "" if at[p][1] else os.path.splitext(at[p][0])[1]
            while True:
                n += 1
                dst = os.path.join(os.path.dirname(p), f"{stem} ({n}){ex}")
                if os.path.normcase(dst) in mine or not os.path.lexists(dst):
                    break
            moves.append((p, dst))
        log.info("여러 개 이름 바꾸기(탐색기처럼) %d개 '%s' 첫 %s -> %s", len(moves), stem, *moves[0])
        pairs = batchrename.rename_all(moves)
        if pairs is None:
            QtWidgets.QMessageBox.warning(None, T("이름 바꾸기"), T("바꾸다가 오류가 나서 원래대로 되돌렸습니다. 로그를 확인하세요."))
            self.rename_failed.emit(paths[0])
            return False
        push_undo("batch", pairs, T('이름 일괄 변경 {0}개').format(len(pairs)))
        for src, dst in moves:
            e = at[src]
            e[0] = os.path.basename(dst)
            if e[5]:
                e[5] = dst
            if TAGS.files or TAGS.sets:
                TAGS.rename(src, dst)
            if RATINGS.data:
                RATINGS.rename(src, dst)
        own_changed({os.path.dirname(p) for p in paths}, "batch-rename", moves)
        self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0))
        self.renamed.emit(*moves[0])
        return True

    def sort(self, col, order=Qt.AscendingOrder):
        """0.9.143 이슈 #12: 순서를 바꾼 뒤 '옛 줄 → 새 줄'을 Qt 에 알려 줌(changePersistentIndexList)
        → 현재 파일·여러 개 선택·Shift 기준점이 줄 번호가 아니라 파일을 따라감. 열 머리글·정렬 메뉴·자동 다시 정렬
        (크기순 폴더 크기 다 잼, 셸 속성 읽음, 묶기 설정) 모두 이 한 곳을 지남. 열쇠 = 전체 경로(검색 결과는 다른 폴더 같은 이름이 섞임)"""
        self.sort_col, self.sort_order = col, order
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        keys = [(self._row_key(i.row()), i.column()) for i in old]
        self._sort()
        pos = {}
        for r in range(len(self.rows)):
            pos.setdefault(self._row_key(r), r)
        new = [self.index(pos[k], c) if k is not None and k in pos else QtCore.QModelIndex() for k, c in keys]
        self.changePersistentIndexList(old, new)
        self.layoutChanged.emit()

    def _row_key(self, r):
        """줄 → 그 항목 열쇠 (정렬 전후 짝짓기). 묶음 제목 줄은 제목 글자, 범위 밖은 None"""
        if r < 0 or r >= len(self.rows):
            return None
        e = self.rows[r]
        if e[0][:1] == GROUP_MARK:
            return ("group", e[7])
        return os.path.normcase(self.full(e))

    def _sort(self):
        self.all = self._sorted(self.all)
        self.rows = self._grouped(self._filtered(self.all))

    def _grouped(self, rows):
        """날짜별로 묶기 (v0.9.90): 묶음 제목 줄을 끼움. 묶음 안 순서는 지금 정렬 그대로.
        묶음 순서는 새것부터 — 수정한 날짜 오름차순 정렬일 때만 오래된 것부터"""
        self.n_groups = 0
        self.n_folded = 0   # 0.9.145 검색 묶음도 접기 — 다른 경로에서 남은 값이 항목 수에 섞이지 않게
        if self.path == THIS_PC and self.group_on and rows:   # 0.9.124 탐색기처럼 (자세히 보기)
            order = [T("폴더"), T("장치 및 드라이브"), T("네트워크 위치"), T("휴대용 장치")]
            buckets = {}
            for e in rows:
                if devices.is_dev(e[5] or ""):
                    k = 3
                elif e[0].endswith(":\\") or (e[5] or "").endswith(":\\"):
                    k = 2 if PC_INFO.get(e[5], ("", "", False))[2] else 1
                else:
                    k = 0
                buckets.setdefault(k, []).append(e)
            out = []
            for k in sorted(buckets):
                out.append([GROUP_MARK + order[k], False, -1, 0, 0, "", 0, f"{order[k]}  ({len(buckets[k]):,})"])
                out.extend(buckets[k])
            self.n_groups = len(buckets)
            return out
        if is_home(self.path) and rows:   # 0.9.134 홈: 즐겨찾기(폴더) · 최근 항목(파일) — 보기 방식과 상관없이
            out = []
            hidden = 0
            for title, part in ((T("즐겨찾기"), [e for e in rows if is_home_fav(e)]), (T("최근 항목"), [e for e in rows if not is_home_fav(e)])):
                if part:
                    shut = (GROUP_MARK + title) in self.folded   # 빌드 7: 제목 누르면 접기·펴기 (▾ 펼침 / ▸ 접힘)
                    out.append([GROUP_MARK + title, False, -1, 0, 0, "", 0, ("▸ " if shut else "▾ ") + f"{title}  ({len(part):,})"])
                    if shut:
                        hidden += len(part)
                    else:
                        out.extend(part)
                    self.n_groups += 1
            self.n_folded = hidden
            return out
        if is_search(self.path) and rows and CONTENT_HITS:   # 0.9.145 이름에서 찾음 · 내용에서 찾음 (제목 누르면 접기)
            q, folder = parse_search(self.path)
            if not folder:
                cont = [e for e in rows if content_snip(q, e) is not None]
                if cont:
                    name_part = [e for e in rows if content_snip(q, e) is None]
                    out, hidden = [], 0
                    for title, part in ((T("이름에서 찾음"), name_part), (T("내용에서 찾음 — 문서 안 글자 (윈도우 색인)"), cont)):
                        if not part:
                            continue
                        shut = (GROUP_MARK + title) in self.folded
                        out.append([GROUP_MARK + title, False, -1, 0, 0, "", 0, ("▸ " if shut else "▾ ") + f"{title}  ({len(part):,})"])
                        if shut:
                            hidden += len(part)
                        else:
                            out.extend(part)
                        self.n_groups += 1
                    self.n_folded = hidden
                    return out
        by_type = OPTS["type_groups"]
        if not ((OPTS["date_groups"] or by_type) and self.group_on and rows and self.path and self.path != THIS_PC
                and not is_search(self.path)):
            return rows
        now = time.time()
        buckets = {}
        for e in rows:
            buckets.setdefault(type_bucket(e) if by_type else date_bucket(e[3], now), []).append(e)
        keys = sorted(buckets) if by_type else sorted(buckets, reverse=self.sort_col == 1 and self.sort_order == Qt.AscendingOrder)
        out = []
        for k in keys:
            n = len(buckets[k])
            out.append([GROUP_MARK + k[-1], False, -1, 0, 0, "", 0, f"{k[-1]}  ({n:,})"])
            out.extend(buckets[k])
        self.n_groups = len(keys)
        return out

    def count(self):
        """실제 항목 수 (묶음 제목 줄 뺌, 접은 묶음 안 것은 셈)"""
        return len(self.rows) - self.n_groups + (self.n_folded if is_home(self.path) or is_search(self.path) else 0)

    def toggle_fold(self, key):
        """0.9.134 빌드 7 홈 묶음 접기·펴기 (탭마다, 다시 읽어도 유지)"""
        if key in self.folded:
            self.folded.discard(key)
        else:
            self.folded.add(key)
        log.info("홈 묶음 %s %s", key[1:], "접음" if key in self.folded else "펼침")
        self.beginResetModel()
        self.rows = self._grouped(self._filtered(self.all))
        self.endResetModel()

    # ---- 0.9.147 윈도우 속성 열 (파일 속성 '설명'의 메모·제목 등, 탐색기 '세부 정보 선택'과 같은 목록)
    ppropsLoaded = QtCore.Signal(str)

    def _pprops_ok(self):
        """읽어도 되는 폴더 — 내 PC·휴대폰·압축 안·FTP 는 안 읽음"""
        p = self.path or ""
        return bool(p) and p != THIS_PC and not is_home(p) and not devices.is_dev(p) and not archives.is_arc(p) and not ftpfs.is_ftp(p)

    def _pprop_text(self, e, c):
        nm = prop_of(c)
        if not nm or e[1] or e[7] or not self._pprops_ok():
            return ""
        v = propcols.cached(self.full(e), e[3], nm)
        if v is None:
            self._want_pprops()
            return ""
        return v[0]

    def _want_pprops(self):
        """속성 열이 보이는데 아직 안 읽은 파일 → 이 폴더 파일을 한 번에 뒤에서 읽기 (열을 하나도 안 골랐으면 아무것도 안 읽음)"""
        names = prop_names()
        if not names or getattr(self, "_pprops_busy", None) == self.path or not self._pprops_ok():
            return
        items = [(self.full(e), e[3]) for e in self.all if not e[1] and not e[7]
                 and any(propcols.cached(self.full(e), e[3], n) is None for n in names)]
        if items:
            self._load_pprops(items, names)

    def _load_pprops(self, items, names):
        if getattr(self, "_pprops_busy", None) == self.path:
            return
        self._pprops_busy = path = self.path
        if not getattr(self, "_pprops_hooked", False):
            self._pprops_hooked = True
            self.ppropsLoaded.connect(self._pprops_done)
        log.info("속성 열 뒤에서 읽기 시작 %s %d파일 %s", path, len(items), names)

        def gone():
            try:
                return self.path != path
            except RuntimeError:
                return True

        def prog():   # 0.4초마다 읽은 만큼 보이게
            MAIN_CALL.call.emit(lambda: self._pprops_paint(path))

        def work():
            try:
                propcols.prefetch(items, names, cancel=gone, progress=prog)
            except Exception:
                log.exception("속성 열 읽기 실패")
            try:
                self.ppropsLoaded.emit(path)
            except RuntimeError:   # 탭이 닫혀 모델이 없어짐
                pass
        threading.Thread(target=work, daemon=True, name="propcols").start()

    def _pprops_paint(self, path):
        try:
            if path == self.path and self.rows:
                self.dataChanged.emit(self.index(0, PROP_BASE), self.index(len(self.rows) - 1, PROP_BASE + propcols.MAX_COLS - 1), [Qt.DisplayRole])
        except RuntimeError:
            pass

    def _pprops_done(self, path):
        self._pprops_busy = None
        if path != self.path:
            return
        if self.sort_col >= PROP_BASE and prop_of(self.sort_col):
            log.info("속성 열 다 읽음 → 다시 정렬 %s", path)
            self.sort(self.sort_col, self.sort_order)
        else:
            self._pprops_paint(path)

    propsLoaded = QtCore.Signal(str, int)

    def _load_props(self, items):
        """정렬용 셸 속성을 뒤 스레드에서 읽고 → 같은 폴더·같은 정렬이면 다시 정렬 (v0.9.75)"""
        if getattr(self, "_props_busy", None) == self.path:
            return
        self._props_busy = path = self.path
        col = self.sort_col
        if not getattr(self, "_props_hooked", False):
            self._props_hooked = True
            self.propsLoaded.connect(self._props_done)
        log.info("정렬용 속성 뒤에서 읽기 시작 %s %d개 (정렬 %d)", path, len(items), col)
        import threading

        def work():
            try:
                shellprops.prefetch(items)
            except Exception:
                log.exception("정렬용 속성 읽기 실패")
            try:
                self.propsLoaded.emit(path, col)
            except RuntimeError:   # 탭이 닫혀 모델이 없어짐
                pass
        threading.Thread(target=work, daemon=True, name="sortprops").start()

    def _props_done(self, path, col):
        self._props_busy = None
        if path != self.path:
            return
        if self.sort_col in PROP_SORTS:
            log.info("정렬용 속성 다 읽음 → 다시 정렬 %s", path)
            self.sort(self.sort_col, self.sort_order)
        elif self.rows:   # 열 표시만 (v0.9.76)
            self.dataChanged.emit(self.index(0, 5), self.index(len(self.rows) - 1, len(COLS) - 1), [Qt.DisplayRole])

    def _want_props(self):
        """속성 열이 보이는데 아직 안 읽은 파일 → 이 폴더 미디어 파일을 한 번에 뒤에서 읽기 (v0.9.76)"""
        if getattr(self, "_props_busy", None) == self.path:
            return
        items = [(self.full(e), e[3]) for e in self.all if not e[1] and not e[7]
                 and shellprops.cached(self.full(e), e[3]) is None]
        if items:
            self._load_props(items)

    def _filtered(self, rows):
        """빠른 필터: 이름에 글자 포함(대소문자 무시). * ? 가 있으면 와일드카드. 형식 단추(빌드 17)를 고르면 그 형식만"""
        kinds = getattr(self, "ext_filter", None)
        if kinds:
            rows = [e for e in rows if kind_of(e) in kinds]
        if self.only is not None:   # 0.9.127 빌드 5 고른 것만 보기
            rows = [e for e in rows if e[0] in self.only]
        if not self.filter.strip():
            return list(rows)
        ok = name_matcher(self.filter)
        return [e for e in rows if ok(e)]

    def set_hl(self, text):
        """0.9.162 빌드 9 토론 #22: 강조 필터 — 줄은 그대로, 맞는 이름만 배경색 (다시 그리기만)"""
        self.hl = text or ""
        self._hl_ok = name_matcher(self.hl) if self.hl.strip() else None
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, self.columnCount() - 1), [Qt.BackgroundRole])

    def hl_count(self):
        ok = self._hl_ok
        return sum(1 for e in self.rows if ok(e)) if ok else 0

    def append_rows(self, rows):
        """폴더 아래 찾기 중간 결과 추가"""
        self.all.extend(rows)
        new = self._filtered(rows)
        if new:
            self.beginInsertRows(QtCore.QModelIndex(), len(self.rows), len(self.rows) + len(new) - 1)
            self.rows.extend(new)
            self.endInsertRows()

    def set_filter(self, text):
        self.filter = text or ""
        self.beginResetModel()
        self.rows = self._grouped(self._filtered(self.all))
        self.endResetModel()

    def _sorted(self, rows):
        if self.path == THIS_PC or is_home(self.path):   # 홈: 탐색기와 같은 순서 그대로
            return list(rows)
        c, rev = self.sort_col, self.sort_order == Qt.DescendingOrder
        if c >= PROP_BASE:   # 0.9.147 윈도우 속성 열: 읽어 둔 정렬 값, 없는 것은 오름·내림 모두 뒤, 폴더 먼저, 빠진 건 뒤에서 읽고 다시 정렬
            nm = prop_of(c)
            if not nm or not self._pprops_ok():
                return sorted(rows, key=lambda e: (not e[1], shellops.natural_key(e[0])))
            missing = []

            def pkey(e):
                v = None
                if not e[1] and not e[7]:
                    d = propcols.cached(self.full(e), e[3], nm)
                    if d is None:
                        missing.append((self.full(e), e[3]))
                    else:
                        v = d[1]
                none = v is None
                return ((none if not rev else not none), (isinstance(v, str), v if v is not None else 0), shellops.natural_key(e[0]))
            out = sorted((e for e in rows if e[1]), key=lambda e: shellops.natural_key(e[0]), reverse=rev) + sorted((e for e in rows if not e[1]), key=pkey, reverse=rev)
            if missing:
                self._load_pprops(missing, prop_names())
            return out
        if c in PROP_SORTS:   # v0.9.75: 날짜·길이·미디어 작성 날짜·사진 크기 — 읽어 둔 값으로 정렬, 없는 건 뒤에서 읽고 다시 정렬
            field, missing = PROP_SORTS[c], []

            def key(e, field=field, missing=missing):
                if e[1]:
                    v = None
                else:
                    p = self.full(e)
                    d = shellprops.cached(p, e[3])
                    if d is None:
                        missing.append((p, e[3]))
                        d = {}
                    v = d.get(field)
                if c == 5:
                    return v or e[3]   # 날짜: 찍은 날짜 등 (없으면 수정한 날짜) = 탐색기 '날짜'
                # 값 없는 파일(폴더·문서 등)은 오름·내림 모두 맨 뒤
                return ((v is None) if not rev else (v is not None)), v or 0, shellops.natural_key(e[0])
            dated = c == 5
            out = (sorted(rows, key=key, reverse=rev) if dated and not OPTS["date_folders_first"] else
                   sorted((e for e in rows if e[1]), key=key, reverse=rev) + sorted((e for e in rows if not e[1]), key=key, reverse=rev))
            if missing:
                self._load_props(missing)
            return out
        if c == 7:   # 만든 날짜
            key = lambda e: shellprops.created(self.full(e), e[3])
            if not OPTS["date_folders_first"]:
                return sorted(rows, key=key, reverse=rev)
        elif c == 1:
            key = lambda e: e[3]
        elif c == 2:
            key = lambda e: (shellops.type_for(e[0], e[1]).lower(), shellops.natural_key(e[0]))
        elif c == 3:
            key = lambda e: e[2]
        elif c == 4:
            key = lambda e: ((os.path.dirname(e[5]) if e[5] else "").lower(), shellops.natural_key(e[0]))
        elif c == 14:   # 0.9.138 빌드 4 특성
            key = lambda e: (attr_text(e[4]), shellops.natural_key(e[0]))
        elif c == 12:   # 0.9.116 별점 (오름차순 = 별 많은 것 먼저가 아니라 적은 것 먼저 — 탐색기 숫자 정렬과 같게, 없는 것은 0)
            key = lambda e: (RATINGS.get(self.full(e)), shellops.natural_key(e[0]))
        elif c == 11:   # 0.9.109 태그 (없는 것은 뒤로)
            key = lambda e: (", ".join(TAGS.tags_of(self.full(e))).lower() or "\uffff", shellops.natural_key(e[0]))
        elif c == 10:   # 상태: 클라우드에만 → 이 PC → 항상 유지
            key = lambda e: (cloud.STATES[self._cstate(e)][0], shellops.natural_key(e[0]))
        else:
            key = lambda e: shellops.natural_key(e[0])
        if c == 1 and not OPTS["date_folders_first"]:
            # 수정한 날짜 정렬: 윈도우 탐색기처럼 폴더·파일을 섞어서 날짜순 (기본)
            return sorted(rows, key=key, reverse=rev)
        dirs = sorted((e for e in rows if e[1]), key=key, reverse=rev)
        files = sorted((e for e in rows if not e[1]), key=key, reverse=rev)
        return dirs + files  # 이름·유형·크기 정렬은 폴더가 위

    def mimeTypes(self):
        return ["text/uri-list"]

    def mimeData(self, idxs):
        md = QtCore.QMimeData()
        rows = sorted({i.row() for i in idxs})
        ps = [self.full(self.rows[r]) for r in rows]
        if any(devices.is_dev(p) for p in ps):   # 휴대폰 항목: 파일 주소가 없음 → 4Dir 칸끼리만
            md.setData(DEV_MIME, "\n".join(ps).encode("utf-8"))
            return md
        md.setUrls([QtCore.QUrl.fromLocalFile(p) for p in ps])
        return md

    def supportedDragActions(self):
        return Qt.CopyAction | Qt.MoveAction | Qt.LinkAction


# ================================================================ 항목 확인란 (선택 상태를 체크박스로 표시)
class _SelArrows(QtCore.QObject):
    """이름 편집칸: 고른 글자가 있을 때 → = 고른 끝(마지막 글자 바로 뒤), ← = 고른 처음 (윈도우 탐색기와 같게).
    Qt 기본은 커서에서 한 칸 더 가서 F2 뒤 → 를 누르면 '.' 오른쪽에 붙었음 (10/6 사용자 지적)"""

    def eventFilter(self, ed, ev):
        if (ev.type() == QtCore.QEvent.KeyPress and ev.key() in (Qt.Key_Up, Qt.Key_Down)
                and not (ev.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier))
                and isinstance(ed, QtWidgets.QLineEdit)):
            return self._edit_next(ed, -1 if ev.key() == Qt.Key_Up else 1)
        if (ev.type() == QtCore.QEvent.KeyPress and ev.key() in (Qt.Key_Right, Qt.Key_Left)
                and not (ev.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier))
                and isinstance(ed, QtWidgets.QLineEdit) and ed.hasSelectedText()):
            a = ed.selectionStart()
            b = a + len(ed.selectedText())
            ed.deselect()
            ed.setCursorPosition(b if ev.key() == Qt.Key_Right else a)
            return True
        return False

    def _edit_next(self, ed, step):
        """이름 편집 중 ↑↓ = 지금 이름 확정 + 위/아래 항목 이름 편집 (10/7 사용자 요청).
        이름 바꾸기(setData)는 줄 순서를 안 바꾸고, 편집 중 목록 다시 읽기는 끝날 때까지 미뤄지므로 줄 번호 그대로 씀"""
        vp = ed.parentWidget()
        view = vp.parentWidget() if vp is not None else None
        if not isinstance(view, QtWidgets.QAbstractItemView):
            return False
        cur = view.currentIndex()
        m = view.model()
        row = cur.row() + step
        if not cur.isValid() or not (0 <= row < m.rowCount()):
            return True   # 맨 위·맨 아래: 편집 그대로
        dl = view.itemDelegate()
        page = getattr(view, "page", None)
        dl.commitData.emit(ed)   # 이름 바꾸기 → 목록 다시 읽기 요청은 편집 중이라 미뤄짐
        log.info("이름 편집 %s → 다음 항목 %d", "↑" if step < 0 else "↓", row)
        # 편집칸을 닫으면 미룬 다시 읽기가 바로 돌아 다음 편집칸을 닫아버림 → 다음 편집이 끝날 때까지 계속 미룸
        pend = page.reload_after_edit if page is not None else False
        if page is not None:
            page.reload_after_edit = False
        dl.closeEditor.emit(ed, QtWidgets.QAbstractItemDelegate.NoHint)
        nxt = m.index(row, 0)
        view.setCurrentIndex(nxt)
        view.selectionModel().select(nxt, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
        view.scrollTo(nxt)
        view.edit(nxt)
        if page is not None:
            page.reload_after_edit = page.reload_after_edit or pend
            if not page.editing() and page.reload_after_edit:   # 다음 항목 편집 못 열면 바로 다시 읽기
                page.editor_closed()
        return True


_SEL_ARROWS = _SelArrows()


def paint_svn_badge(p, r, cell, st):
    """아이콘 자리 r 에 SVN 배지 (목록·즐겨찾기 바 공용). cell = 잘리지 않게 맞출 바깥 칸"""
    mode = SETTINGS["vcs_normal"] if st == "normal" else "check"
    if mode == "hide":
        return
    if mode == "dot":   # 이슈 #38: 16px → 6px 점, 오른쪽 아래 (왼쪽 아래는 엑셀 X 로고 자리)
        d = max(6, min(14, int(min(r.width(), r.height()) * 0.25)))
        p.save()
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1))
        p.setBrush(QtGui.QColor(CheckDelegate.SVN_BADGE[st][0]))
        p.drawEllipse(QtCore.QRectF(r.right() + 0.5 - d, min(r.bottom() + 0.5, cell.bottom()) - d, d, d))
        p.restore()
        return
    ts = tortoise_overlay_icons().get(st)
    if ts is not None:   # TortoiseSVN 그림이 있으면 탐색기와 똑같이: 아이콘 크기 그대로 겹쳐 그림(그림 안에서 왼쪽 아래)
        ts.paint(p, r, Qt.AlignCenter)
        return
    # 16px 아이콘 → 11px (9px 는 모양이 안 보였음, 사용자 지적), 큰 아이콘은 26px 까지.
    # 아이콘 안쪽 왼쪽 아래에 그림 — 칸 왼쪽 끝 밖으로 나가 잘리지 않게
    d = max(11, min(26, int(min(r.width(), r.height()) * 0.42)))
    x = max(r.left(), cell.left() + 1)
    y = min(r.bottom() - d + 2, cell.bottom() - d)
    badge = QtCore.QRectF(x, y, d, d)
    col, ch = CheckDelegate.SVN_BADGE[st]
    p.save()
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1))
    p.setBrush(QtGui.QColor(col))
    p.drawEllipse(badge)
    # 기호는 글자 대신 선으로 그림 — 작은 크기에서도 모양이 또렷하게
    pen = QtGui.QPen(QtGui.QColor("#ffffff"), max(1.6, d * 0.16), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    cx, cy, k = badge.center().x(), badge.center().y(), d * 0.26
    L = QtCore.QLineF
    if ch == "✓":
        p.drawPolyline([QtCore.QPointF(cx - k, cy), QtCore.QPointF(cx - k * 0.25, cy + k * 0.8), QtCore.QPointF(cx + k, cy - k * 0.8)])
    elif ch == "+":
        p.drawLine(L(cx - k, cy, cx + k, cy))
        p.drawLine(L(cx, cy - k, cx, cy + k))
    elif ch == "×":
        p.drawLine(L(cx - k * 0.8, cy - k * 0.8, cx + k * 0.8, cy + k * 0.8))
        p.drawLine(L(cx - k * 0.8, cy + k * 0.8, cx + k * 0.8, cy - k * 0.8))
    elif ch == "!":
        p.drawLine(L(cx, cy - k * 1.05, cx, cy + k * 0.2))
        p.drawPoint(QtCore.QPointF(cx, cy + k * 0.95))
    else:   # ?
        f = p.font()
        f.setBold(True)
        f.setPixelSize(max(8, int(d * 0.85)))
        p.setFont(f)
        p.drawText(badge, Qt.AlignCenter, ch)
    p.restore()


class CheckDelegate(QtWidgets.QStyledItemDelegate):
    _LV_LIST = QtWidgets.QListView.ListMode   # 0.9.167 빌드 2: 열거형 이름은 읽을 때마다 느려서(약 3us) 미리 둠
    _LV_TTB = QtWidgets.QListView.TopToBottom

    def __init__(self, sel, parent=None):
        super().__init__(parent)
        self.sel = sel
        self._lw = None   # 0.9.167 빌드 2 목록 보기 칸: (기준 키, 아이콘·여백 폭, 줄 높이)

    def sizeHint(self, opt, idx):
        # 줄 높이를 탐색기와 같게 = 글자 높이 + 5 (100% 배율에서 21px — 10/6 탐색기 캡처 실측, 예전 4Dir 20px)
        if getattr(idx.model(), "path", None) == THIS_PC and isinstance(opt.widget, QtWidgets.QListView):   # 0.9.124 내 PC 타일·내용
            rows = getattr(idx.model(), "rows", None)
            if rows and idx.row() < len(rows) and is_group(rows[idx.row()]):   # 묶음 제목 = 한 줄 전체
                return QtCore.QSize(max(300, opt.widget.viewport().width() - 12), 30)
            if opt.widget.viewMode() == QtWidgets.QListView.ListMode:
                return QtCore.QSize(max(300, opt.widget.viewport().width() - 4), 50)
            return QtCore.QSize(PC_TILE)
        # 0.9.167 빌드 2 (토론 #27 재보고): 목록 보기는 배치 때마다 모든 항목 크기를 물음 → Qt 기본 계산(역할 8개 읽기)은 1.7만 개에 2.5초.
        # 폭 = 아이콘·여백(기준 항목 하나로 한 번 잼) + 이름 글자 폭, 높이 = 같음. 굵은 글자(폴더 비교)·묶음 제목 줄은 원래 계산
        w, m = opt.widget, idx.model()
        if (isinstance(w, QtWidgets.QListView) and w.viewMode() == self._LV_LIST and w.flow() == self._LV_TTB and w.isWrapping()
                and not getattr(m, "cmp", None) and getattr(m, "rows", None) and idx.row() < len(m.rows) and not is_group(m.rows[idx.row()])):
            fm = opt.fontMetrics
            key = (id(w), opt.font.key(), w.iconSize().width(), OPTS["checkboxes"])
            c = self._lw
            if c is None or c[0] != key:
                sz = super().sizeHint(opt, idx)
                c = self._lw = (key, sz.width() - fm.horizontalAdvance(m.data(idx, QR.Display) or ""), sz.height())
            e = m.rows[idx.row()]
            if COLOR_RULES.any_bold and not e[7] and m.path != THIS_PC and COLOR_RULES.bold(e[0], e[1], e[3]):
                bf = QtGui.QFont(opt.font)   # 0.9.175 빌드 9 토론 #34: 색 규칙 '굵게' 이름은 굵은 글자 폭으로 (보통 폭으로 재면 … 로 잘림)
                bf.setBold(True)
                fm = QtGui.QFontMetrics(bf)
                tw = c[1] + fm.horizontalAdvance(m.data(idx, QR.Display) or "") + BOLD_SLACK
            else:
                tw = c[1] + fm.horizontalAdvance(m.data(idx, QR.Display) or "")
            return QtCore.QSize(tw if SETTINGS["list_full_names"] else min(tw, LIST_MAX_W), c[2])
        sz = super().sizeHint(opt, idx)
        if isinstance(opt.widget, QtWidgets.QTreeView):
            sz.setHeight(max(sz.height(), opt.fontMetrics.height() + 5))
        elif (isinstance(opt.widget, QtWidgets.QListView) and opt.widget.viewMode() == QtWidgets.QListView.ListMode
              and opt.widget.flow() == QtWidgets.QListView.TopToBottom and opt.widget.isWrapping()):   # 0.9.149 토론 #13 목록 보기
            if not SETTINGS["list_full_names"]:   # 0.9.166 빌드 4 토론 #29: 켜면 긴 이름도 줄이지 않음
                sz.setWidth(min(sz.width(), LIST_MAX_W))
        elif (isinstance(opt.widget, QtWidgets.QListView) and opt.widget.viewMode() == QtWidgets.QListView.ListMode
              and opt.widget.flow() == QtWidgets.QListView.LeftToRight and opt.widget.gridSize().isValid()):
            # 0.9.175 빌드 9 토론 #34: 작은 아이콘 = 칸(격자) 200 인데 항목은 글자 폭(예 80) → 고르면 그 폭에서 … 로 잘림. 칸 폭에 맞춤
            sz.setWidth(opt.widget.gridSize().width() - 4)
        elif isinstance(opt.widget, QtWidgets.QListView) and opt.widget.viewMode() == QtWidgets.QListView.IconMode:
            # v0.9.96: 아이콘 보기는 모든 칸 같은 크기(uniformItemSizes) → 칸 크기를 격자에 맞춤. 전엔 Qt 가 고른 한 항목의 크기를 다 같이 써서
            # 그 항목이 낮으면(예: K:\ 의 .psd 43px) 모든 이름이 잘림 (11/5 사용자 제보 '외장하드 최상위 보통 아이콘', 재현 rect 90x43)
            g = opt.widget.gridSize()
            if g.isValid():
                return QtCore.QSize(g.width() - 4, g.height() - 4)
        return sz

    def initStyleOption(self, opt, idx):
        super().initStyleOption(opt, idx)
        if OPTS["checkboxes"] and idx.column() == 0 and idx.flags() & Qt.ItemIsSelectable:
            opt.features |= QtWidgets.QStyleOptionViewItem.HasCheckIndicator
            opt.checkState = Qt.Checked if self.sel.isSelected(idx) else Qt.Unchecked
        if idx.column() == 0:   # 0.9.138 빌드 4: Insert 로 표시한 줄 = ▶ (고른 상태인 동안)
            m = idx.model()
            mk = getattr(m, "marks", None)
            rows = getattr(m, "rows", None)
            if mk and mk[1] and mk[0] == m.path and rows and idx.row() < len(rows) and rows[idx.row()][0] in mk[1] and self.sel.isSelected(idx):
                opt.text = "▶ " + opt.text

    def createEditor(self, parent, opt, idx):
        ed = super().createEditor(parent, opt, idx)
        if isinstance(ed, QtWidgets.QLineEdit) and idx.column() == 0:
            # 탐색기처럼 파일 이름에 못 쓰는 글자는 입력이 안 되고 풍선 안내
            ed.setValidator(QtGui.QRegularExpressionValidator(QtCore.QRegularExpression('[^\\\\/:*?"<>|]*'), ed))
            ed.inputRejected.connect(lambda ed=ed: QtWidgets.QToolTip.showText(
                ed.mapToGlobal(QtCore.QPoint(0, ed.height())),
                T("파일 이름에는 다음 문자를 사용할 수 없습니다:") + '\n\\ / : * ? " < > |', ed))
            ed.installEventFilter(_SEL_ARROWS)
            # 0.9.121: 윈도우 11 스타일 편집칸은 반투명이라 칸 뒤 원래 이름(확장명)이 비쳐 보임 → 불투명 바탕
            base = ed.palette().color(QtGui.QPalette.Base)
            base.setAlpha(255)
            ed.setStyleSheet(f"QLineEdit{{background:{base.name()};}}")
        return ed

    def setEditorData(self, ed, idx):
        """이름 바꾸기(F2): 윈도우 탐색기처럼 파일은 확장자 앞까지만 선택 (폴더·확장자 없는 이름은 전체).
        0.9.121 (사용자 문의 '이름 바꾸기 때 확장자 안 보이게'): 설정 rename_hide_ext(기본 켬)면 칸에 이름만 — 확장명은 저장할 때 다시 붙임"""
        super().setEditorData(ed, idx)
        if not isinstance(ed, QtWidgets.QLineEdit) or idx.column() != 0:
            return
        rows = getattr(idx.model(), "rows", None)
        isdir = rows[idx.row()][1] if rows and idx.row() < len(rows) else True
        ed.setProperty("hidden_ext", "")
        if SETTINGS["rename_hide_ext"] and not isdir:
            stem, ext = os.path.splitext(ed.text())
            if stem and ext:
                ed.setProperty("hidden_ext", ext)
                ed.setText(stem)
                QtCore.QTimer.singleShot(0, lambda: ed.selectAll() if ed is not None else None)
                return
        stem = os.path.splitext(ed.text())[0]
        if not isdir and 0 < len(stem) < len(ed.text()):
            def sel():   # 보기가 편집칸을 띄운 뒤 '전체 선택'을 하므로 그 다음에 다시 고름
                try:
                    ed.setSelection(0, len(stem))
                except RuntimeError:
                    pass
            QtCore.QTimer.singleShot(0, sel)

    def setModelData(self, ed, model, idx):
        ext = ed.property("hidden_ext") if isinstance(ed, QtWidgets.QLineEdit) else ""
        if ext and idx.column() == 0:   # 숨겨 둔 확장명 다시 붙임 (0.9.121)
            stem = ed.text().strip()
            if stem:
                model.setData(idx, stem + ext, Qt.EditRole)
            return
        super().setModelData(ed, model, idx)

    # SVN 상태 배지 (TortoiseSVN 과 비슷한 색): 정상 초록✓ · 수정 빨강! · 추가 파랑+ · 충돌 주황! · 삭제 빨강× · 밖 회색?
    # 폴더: 안쪽 어딘가 변경 = 빨강!, 없음 = 초록✓ (작업 폴더 전체 감시 svnstat.WcWatch, 처음 훑는 동안은 배지 없음)
    SVN_BADGE = {"normal": ("#2e9d4b", "✓"), "modified": ("#d93025", "!"), "added": ("#1a73e8", "+"),
                 "conflict": ("#f29900", "!"), "deleted": ("#d93025", "×"), "unversioned": ("#8a939c", "?")}

    def _paint_pc(self, p, opt, idx, e):
        """내 PC 타일(아이콘 보기)·내용(목록): 아이콘 · 이름 · 사용량 막대 · '999GB 중 434GB 사용 가능' (탐색기 캡처 기준)"""
        w = opt.widget
        o = QtWidgets.QStyleOptionViewItem(opt)
        self.initStyleOption(o, idx)
        icon = QtGui.QIcon(o.icon)   # 복사 (아래서 o.icon 을 비우면 같이 비던 것)
        o.text = ""
        o.icon = QtGui.QIcon()
        o.features &= ~QtWidgets.QStyleOptionViewItem.HasCheckIndicator
        w.style().drawControl(QtWidgets.QStyle.CE_ItemViewItem, o, p, w)   # 선택·마우스 올림 배경
        r = opt.rect
        sp = PC_SPACE.get(e[5])
        info = PC_INFO.get(e[5])
        dark = bool(SETTINGS["dark"])
        sel = bool(opt.state & QtWidgets.QStyle.State_Selected)
        fg = QtGui.QColor(LIST_TEXT[dark][0])   # 0.9.150 사용자 11/25: 골라도 글자색 그대로 (탐색기처럼 연한 파랑 배경 + 검은 글자, 흰 글자는 안 보였음)
        sub = QtGui.QColor(LIST_TEXT[dark][1])
        name = idx.data(Qt.DisplayRole) or ""
        content = w.viewMode() == QtWidgets.QListView.ListMode
        isz = 32 if content else 48
        icon.paint(p, QtCore.QRect(r.left() + 6, r.top() + (r.height() - isz) // 2, isz, isz))
        x = r.left() + 6 + isz + 8
        fm = QtGui.QFontMetrics(opt.font)
        p.save()
        p.setFont(opt.font)
        if content:
            right_w = 190
            tw = r.right() - x - right_w - 8
            p.setPen(fg)
            p.drawText(QtCore.QRect(x, r.top() + 4, tw, fm.height()), int(Qt.AlignLeft | Qt.AlignVCenter), fm.elidedText(name, Qt.ElideRight, tw))
            if sp:
                self._drive_bar(p, QtCore.QRect(x, r.top() + 6 + fm.height(), tw, 14), *sp)
            p.setPen(sub)
            rx = r.right() - right_w
            lines = [info[1] if info and info[1] else "", T("{0} 중 {1} 사용 가능").format(fmt_bytes(sp[0]), fmt_bytes(sp[1])) if sp else
                     (T("파일 폴더") if not info else T(info[0]))]
            for i, t in enumerate(lines):
                p.drawText(QtCore.QRect(rx, r.top() + 4 + i * fm.height(), right_w, fm.height()), int(Qt.AlignLeft | Qt.AlignVCenter), t)
            p.setPen(QtGui.QColor(0, 0, 0, 40) if not dark else QtGui.QColor(255, 255, 255, 30))
            p.drawLine(r.left() + 4, r.bottom(), r.right() - 4, r.bottom())   # 줄 사이 선 (탐색기 '내용')
        else:
            tw = r.right() - x - 6
            p.setPen(fg)
            top = r.top() + (4 if sp else (r.height() - fm.height()) // 2)
            p.drawText(QtCore.QRect(x, top, tw, fm.height()), int(Qt.AlignLeft | Qt.AlignVCenter), fm.elidedText(name, Qt.ElideRight, tw))
            if sp:
                self._drive_bar(p, QtCore.QRect(x, top + fm.height() + 2, tw, 14), *sp)
                p.setPen(sub)
                p.drawText(QtCore.QRect(x, top + fm.height() + 18, tw, fm.height()), int(Qt.AlignLeft | Qt.AlignVCenter),
                           fm.elidedText(T("{0} 중 {1} 사용 가능").format(fmt_bytes(sp[0]), fmt_bytes(sp[1])), Qt.ElideRight, tw))
        p.restore()

    def _drive_bar(self, p, r, tot, free):
        """탐색기 같은 드라이브 사용량 막대 (90% 넘게 차면 빨강)"""
        used = max(0.0, min(1.0, (tot - free) / tot))
        p.save()
        p.setPen(QtGui.QPen(QtGui.QColor("#9aa0a6"), 1))
        p.setBrush(QtGui.QColor("#e6e6e6"))
        p.drawRect(r.adjusted(0, 0, -1, -1))
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor("#d93025" if used >= 0.9 else "#2a7fd4"))
        p.drawRect(QtCore.QRect(r.left() + 1, r.top() + 1, max(0, round((r.width() - 2) * used)), r.height() - 2))
        p.restore()

    def paint(self, p, opt, idx):
        rows = getattr(idx.model(), "rows", None)
        if rows and idx.row() < len(rows) and is_group(rows[idx.row()]):
            self._paint_group(p, opt, rows[idx.row()][7])
            return
        m0 = idx.model()
        if idx.column() == 0 and is_home(getattr(m0, "path", "")) and isinstance(opt.widget, QtWidgets.QTreeView):
            # 0.9.134 빌드 8 (사용자 11/12): 홈 묶음 안 항목 들여쓰기 — 바탕(선택·마우스 올림)은 칸 전체, 아이콘·글자만 오른쪽으로
            bg = QtWidgets.QStyleOptionViewItem(opt)
            self.initStyleOption(bg, idx)
            bg.text, bg.icon = "", QtGui.QIcon()
            opt.widget.style().drawPrimitive(QtWidgets.QStyle.PE_PanelItemViewItem, bg, p, opt.widget)
            opt = QtWidgets.QStyleOptionViewItem(opt)
            opt.rect = opt.rect.adjusted(HOME_INDENT, 0, 0, 0)
        if rows and idx.row() < len(rows) and getattr(m0, "path", None) == THIS_PC and isinstance(opt.widget, QtWidgets.QListView) and idx.column() == 0:
            self._paint_pc(p, opt, idx, rows[idx.row()])   # 0.9.124 내 PC 타일·내용 (탐색기처럼)
            return
        sp = None   # 0.9.124: 자세히 보기는 탐색기처럼 숫자 열만 (막대 없음)
        if sp:
            w = opt.widget
            if isinstance(w, QtWidgets.QTreeView) and idx.column() == 3:
                r = QtCore.QRect(opt.rect.left() + 4, opt.rect.bottom() - 5, opt.rect.width() - 8, 5)   # 얇은 막대는 아래, 글자는 위 (글자가 막대에 묻히지 않게)
                tr = opt.rect.adjusted(4, 0, -4, -6)
                o = QtWidgets.QStyleOptionViewItem(opt)
                self.initStyleOption(o, idx)
                o.text = ""   # 글자는 막대 위에 따로
                opt.widget.style().drawControl(QtWidgets.QStyle.CE_ItemViewItem, o, p, opt.widget)   # 선택·마우스 올림 배경
                self._drive_bar(p, r, *sp)
                p.save()
                p.setPen(opt.palette.color(QtGui.QPalette.HighlightedText) if opt.state & QtWidgets.QStyle.State_Selected
                         else QtGui.QColor(LIST_TEXT[bool(SETTINGS["dark"])][1]))
                f = QtGui.QFont(opt.font)
                f.setPointSizeF(max(6.0, f.pointSizeF() - 1))
                p.setFont(f)
                p.drawText(tr, int(Qt.AlignRight | Qt.AlignVCenter), T("{0} 남음").format(fmt_bytes(sp[1])))
                p.restore()
                return
            if isinstance(w, QtWidgets.QListView) and w.viewMode() == QtWidgets.QListView.IconMode and idx.column() == 0:
                super().paint(p, opt, idx)
                o = QtWidgets.QStyleOptionViewItem(opt)
                self.initStyleOption(o, idx)
                ir = w.style().subElementRect(QtWidgets.QStyle.SE_ItemViewItemDecoration, o, w)
                bw = max(40, min(opt.rect.width() - 12, ir.width() + 8))
                r = QtCore.QRect(opt.rect.center().x() - bw // 2, ir.bottom() - 7, bw, 7)
                self._drive_bar(p, r, *sp)
                return
        super().paint(p, opt, idx)
        if idx.column() != 0 or not OPTS["svn_status"]:
            return
        m = idx.model()
        st = m.svn_status(idx.row()) if hasattr(m, "svn_status") else None
        if not st or st not in self.SVN_BADGE:
            return
        o = QtWidgets.QStyleOptionViewItem(opt)
        self.initStyleOption(o, idx)
        w = opt.widget
        r = (w.style() if w else QtWidgets.QApplication.style()).subElementRect(
            QtWidgets.QStyle.SE_ItemViewItemDecoration, o, w)
        if r.width() <= 0:
            return
        paint_svn_badge(p, r, opt.rect, st)

    def _paint_group(self, p, opt, text):
        """날짜 묶음 제목 (v0.9.90): 탐색기처럼 파란 글자 + 오른쪽으로 옅은 선"""
        dark = SETTINGS["dark"]
        col = QtGui.QColor("#7fb2ff" if dark else "#1e5fb4")
        r = opt.rect.adjusted(6, 0, -6, 0)
        f = QtGui.QFont(opt.font)
        f.setPointSizeF(f.pointSizeF() * 1.08 if f.pointSizeF() > 0 else 10)
        p.save()
        p.setFont(f)
        p.setPen(col)
        fm = QtGui.QFontMetrics(f)
        p.drawText(r, int(Qt.AlignLeft | Qt.AlignVCenter), text)
        x = r.left() + fm.horizontalAdvance(text) + 10
        if x < r.right():
            line = QtGui.QColor(col)
            line.setAlpha(70)
            p.setPen(line)
            y = r.center().y() + 1
            p.drawLine(x, y, r.right(), y)
        p.restore()

    def editorEvent(self, ev, model, opt, idx):
        if OPTS["checkboxes"] and idx.column() == 0 and ev.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick):
            o = QtWidgets.QStyleOptionViewItem(opt)
            self.initStyleOption(o, idx)
            w = opt.widget
            r = (w.style() if w else QtWidgets.QApplication.style()).subElementRect(
                QtWidgets.QStyle.SE_ItemViewItemCheckIndicator, o, w)
            if r.contains(ev.position().toPoint()):
                self.sel.select(idx, QtCore.QItemSelectionModel.Toggle | QtCore.QItemSelectionModel.Rows)
                return True
        return super().editorEvent(ev, model, opt, idx)


# ================================================================ 보기(자세히/아이콘) — 이벤트는 Page 가 처리
DROP_HINT = None   # 끌고 있을 때 커서 옆 '→ 폴더(으)로 이동' 안내 (프로그램에 하나)


def drop_hint(text=None, gpos=None):
    """text 가 None 이면 숨김"""
    global DROP_HINT
    if text is None:
        if DROP_HINT is not None:
            DROP_HINT.hide()
        return
    if DROP_HINT is None:
        DROP_HINT = QtWidgets.QLabel(None, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput)
        DROP_HINT.setAttribute(Qt.WA_ShowWithoutActivating)
        DROP_HINT.setObjectName("dropHint")
    t = SETTINGS[SETTINGS.theme_key()]
    dark = SETTINGS["dark"]
    DROP_HINT.setStyleSheet("QLabel#dropHint{background:%s; color:%s; border:1px solid %s; padding:2px 6px;}"
                            % ("#2b2b2b" if dark else "#ffffff", "#e8e8e8" if dark else "#1f1f1f",
                               ui_parts.qcolor(t.get("sel_border", "#3f94dcff")).name()))
    DROP_HINT.setText(text)
    DROP_HINT.adjustSize()
    DROP_HINT.move(gpos + QtCore.QPoint(16, 6))
    DROP_HINT.show()
    DROP_HINT.raise_()


def phys_pt(gp):
    """Qt 화면 좌표(논리) → 윈도우 물리 픽셀. 0.9.166 빌드 3 (이슈 #26: 배율 다른 보조 모니터에서 우클릭 메뉴가 오른쪽 끝에 뜸):
    예전엔 전체 좌표에 배율을 곱해 모니터 시작점(예: x=1920)까지 곱해짐. Qt 는 모니터 시작점을 물리 픽셀 그대로 두므로
    시작점 + (점 - 시작점) × 그 모니터 배율"""
    scr = QtGui.QGuiApplication.screenAt(gp) or QtGui.QGuiApplication.primaryScreen()
    o, d = scr.geometry().topLeft(), scr.devicePixelRatio()
    x, y = int(round(o.x() + (gp.x() - o.x()) * d)), int(round(o.y() + (gp.y() - o.y()) * d))
    log.info("메뉴 자리 논리 %d,%d → 물리 %d,%d (모니터 %s 시작 %d,%d 배율 %.2f)", gp.x(), gp.y(), x, y, scr.name(), o.x(), o.y(), d)
    return x, y


def drag_pixmap(icon, n, dpr, thumb=False):
    """윈도우 탐색기 같은 끌기 그림: 반투명 상자 + 큰 아이콘 + (여러 개면) 파란 개수 표시. 커서는 상자 아래.
    thumb=True 면 그림 미리보기라 상자를 거의 꽉 채움 (v0.9.67)"""
    W, H, B = 96, 96, 14     # 상자 크기, 상자 아래 여백(커서 자리)
    pm = QtGui.QPixmap(int(W * dpr), int((H + B) * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 70), 1))
    p.setBrush(QtGui.QColor(255, 255, 255, 190))
    p.drawRoundedRect(QtCore.QRectF(0.5, 0.5, W - 1, H - 1), 4, 4)
    if icon is not None and not icon.isNull():
        s_ = 84 if thumb else 56
        icon.paint(p, QtCore.QRect((W - s_) // 2, (H - s_) // 2, s_, s_))
    if n > 1:
        f = p.font()
        f.setBold(True)
        f.setPixelSize(13)
        p.setFont(f)
        txt = str(n)
        bw = max(20, QtGui.QFontMetrics(f).horizontalAdvance(txt) + 10)
        r = QtCore.QRect((W - bw) // 2, (H - 20) // 2, bw, 20)
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor("#0067c0"))
        p.drawRect(r)
        p.setPen(QtGui.QColor("#ffffff"))
        p.drawText(r, Qt.AlignCenter, txt)
    p.end()
    return pm, QtCore.QPoint(W // 2, H + B - 2)


class DragScrollMixin:
    """끄는 중 위/아래 자동 스크롤 (파일 목록·왼쪽 탐색 창 공용). 스크롤 뒤 _drag_retarget() 으로 커서 밑 대상 갱신"""
    _as_timer = None  # 끄는 중 위/아래 자동 스크롤 (탐색기처럼: 넓은 구역 + 가장자리일수록 빠르게 + 열 제목 위 = 위로)
    _as_dir = 0
    AS_ZONE = 48      # 위·아래 가장자리에서 이 안쪽이면 스크롤 (Qt 기본 16 은 너무 좁아 '뜨문뜨문' — 10/5 사용자 보고)

    def _autoscroll(self, y):
        """끄는 중 커서 y(목록 안 좌표, 열 제목 위면 음수) → 스크롤 방향·속도"""
        h = self.viewport().height()
        zone = min(self.AS_ZONE, max(16, h // 4))
        if y < zone:
            d, dist = -1, max(0, y)
        elif y > h - zone:
            d, dist = 1, max(0, h - y)
        else:
            self._stop_autoscroll()
            return
        sb = self.verticalScrollBar()
        if (d < 0 and sb.value() <= sb.minimum()) or (d > 0 and sb.value() >= sb.maximum()):
            self._stop_autoscroll()
            return
        frac = 1.0 - min(dist, zone) / zone          # 0(구역 끝) ~ 1(가장자리·열 제목)
        if self._as_timer is None:
            self._as_timer = QtCore.QTimer(self)
            self._as_timer.timeout.connect(self._autoscroll_tick)
        self._as_dir = d
        self._as_timer.setInterval(int(170 - 140 * frac))   # 170ms → 30ms
        if not self._as_timer.isActive():
            self._as_timer.start()

    def _autoscroll_tick(self):
        sb = self.verticalScrollBar()
        step = 1 if self.verticalScrollMode() == QtWidgets.QAbstractItemView.ScrollPerItem else max(8, sb.singleStep())
        old = sb.value()
        sb.setValue(old + self._as_dir * step)
        if sb.value() == old:
            self._stop_autoscroll()
            return
        # 목록이 움직였으니 커서 밑 대상을 다시 진하게 (커서는 그대로)
        pos = getattr(self, "_as_pos", None)
        if pos is not None and pos.y() >= 0:
            self._drag_retarget(pos)

    def _drag_retarget(self, pos):
        pass

    def _stop_autoscroll(self):
        if self._as_timer is not None and self._as_timer.isActive():
            self._as_timer.stop()
        self._as_dir = 0



class ViewMixin(DragScrollMixin):
    page = None
    _drop_row = -1   # 끌어서 놓을 폴더 줄 (진하게 표시)

    def _drag_retarget(self, pos):
        idx = self.indexAt(pos)
        rows = self.model().rows
        self._set_drop_row(idx.row() if idx.isValid() and idx.row() < len(rows) and rows[idx.row()][1] else -1)

    def eventFilter(self, obj, ev):
        """열 제목(헤더) 위로 끌고 올라가도 계속 위로 스크롤 (탐색기와 같게). 놓는 건 무시"""
        t = ev.type()
        if t in (QtCore.QEvent.DragEnter, QtCore.QEvent.DragMove) and ev.mimeData().hasUrls():
            ev.setDropAction(Qt.IgnoreAction)
            ev.accept()
            self._as_pos = QtCore.QPoint(10, 0)   # 맨 위 줄 기준
            self._autoscroll(-1)
            return True
        if t in (QtCore.QEvent.DragLeave, QtCore.QEvent.Drop):
            self._stop_autoscroll()
            if t == QtCore.QEvent.Drop:
                ev.ignore()
                return True
        return False

    def startDrag(self, actions):
        """Qt 기본은 고른 줄 전체를 그림으로 끌어 폴더를 가림 → 작은 상자 그림(탐색기와 같게)"""
        idxs = [i for i in self.selectionModel().selectedIndexes() if i.column() == 0]
        self._drag_started = True
        DEFER_ACT["win"] = None   # 0.9.163 빌드 9: 뒤 창에서 끌기 시작 = 앞으로 안 올림(놓는 창이 가려지지 않게)
        log.info("끌기 시작 %s %d개", type(self).__name__, len(idxs))   # 10/24 '하나 끌었는데 여러 개 선택됨' 진단
        if not idxs:
            return
        dps = [self.model().full(self.model().rows[i.row()]) for i in idxs]
        if any(archives.is_arc(p) for p in dps):   # 빌드 20 압축 안: 임시 폴더에 풀어 진짜 파일로 끌기 (복사만)
            real = self.page._arc_real(dps)
            if real:
                md = QtCore.QMimeData()
                md.setUrls([QtCore.QUrl.fromLocalFile(p) for p in real])
                drag = QtGui.QDrag(self)
                drag.setMimeData(md)
                log.info("압축 안에서 끌기 %d개 (임시 폴더에 풂)", len(real))
                drag.exec(Qt.CopyAction, Qt.CopyAction)
            return
        if all(devices.is_dev(p) for p in dps):   # 빌드 6: 휴대폰 항목 → 윈도우 셸 끌기 (탐색기·바탕화면에 놓으면 복사됨)
            DEV_DRAG["paths"] = dps
            try:
                devices.shell_drag(dps)
            finally:
                DEV_DRAG["paths"] = None
            return
        md = self.model().mimeData(idxs)
        if md is None:
            return
        cur = self.currentIndex()
        base = cur.row() if cur.isValid() and any(i.row() == cur.row() for i in idxs) else idxs[0].row()
        e = self.model().rows[base]
        # v0.9.67: 그림 파일은 이미 만들어 둔 미리보기를 끌기 그림으로 (사용자 요청: 빈 jpg 아이콘 대신 원래 그림).
        # 새로 읽지 않음(큰 PSD·max 는 멈칫함) — 없으면 예전처럼 종류 아이콘
        tpm = thumbs_service().peek(self.model().full(e), e[3]) if not e[1] and thumbs.is_image(e[0]) and OPTS["thumbnails"] and not devices.is_dev(self.model().full(e)) and not archives.is_arc(self.model().full(e)) else None
        if tpm is not None and not tpm.isNull():
            icon = QtGui.QIcon(tpm)
        else:
            icon = shellops.icon_for(e[0], e[1], 48, e[6])
            icon = icon if isinstance(icon, QtGui.QIcon) else QtGui.QIcon(icon)
        pm, hot = drag_pixmap(icon, len(idxs), self.devicePixelRatioF(), thumb=tpm is not None)
        log.info("끌기 그림 %s", "미리보기" if tpm is not None else "종류 아이콘")
        hot = self._grab_hotspot(base, hot)
        drag = QtGui.QDrag(self)
        drag.setMimeData(md)
        drag.setPixmap(pm)
        drag.setHotSpot(hot)
        log.info("끌기 시작 %d개 (%s)", len(idxs), e[0])
        # 바깥 프로그램에 놓으면 그 프로그램이 처리를 끝낼 때까지 윈도우가 4Dir 를 붙잡음(맥스가 .max 여는 동안 등).
        # → 끌기 중엔 멈춤 기록·알림을 끄고, 끝나면 '받는 프로그램 대기 시간'을 로그에만 남김 (10/7 사용자 승인)
        _hang_pause(True)
        t0 = _awake_now()
        last = [t0]
        tick = QtCore.QTimer()
        tick.setInterval(200)   # 끌고 있는 동안만 (윈도우 끌기 루프 안에서도 돎). 받는 쪽 처리 중엔 안 돎
        tick.timeout.connect(lambda: last.__setitem__(0, _awake_now()))
        tick.start()
        res = None
        try:
            res = drag.exec(actions, Qt.CopyAction)
        finally:
            tick.stop()
            end = _awake_now()
            _hang_pause(False)
            drop_hint(None)
            self._set_drop_row(-1)
            self._stop_autoscroll()
        wait = end - last[0]
        if drag.target() is None:   # 4Dir 밖에 놓음 (4Dir 칸에 놓은 건 '드롭 …' 로그가 따로 남음)
            prog = window_program_at_cursor()
            log.info("끌기 끝 → 바깥 프로그램 %s, 결과=%s, 받는 쪽 처리 대기 %.1f초 (끌기 전체 %.1f초)",
                     prog, getattr(res, "name", res), wait, end - t0)
            if wait > HANG_SEC:
                log.warning("바깥 프로그램 %s 가 놓은 파일을 처리하는 동안 %.1f초 기다림 — 4Dir 멈춤 아님, 알림 안 띄움", prog, wait)

    def _set_drop_row(self, r):
        if r != self._drop_row:
            self._drop_row = r
            self.viewport().update()

    def keyPressEvent(self, ev):
        if not self.page.handle_key(self, ev):
            super().keyPressEvent(ev)

    def _grab_hotspot(self, row, default):
        """끌기 그림의 커서 자리 = 처음 누른 곳이 항목 안에서 있던 자리 (v0.9.67, 10/24 사용자: 탐색기는 잡은 아이콘 자리에서
        따라오는데 4Dir 는 그림이 마우스 위로 올라감). 그림 상자 96x96 안으로 비율을 옮김. 누른 곳을 모르면 예전 자리"""
        pos = getattr(self, "_press_pos", None)
        if pos is None:
            return default
        r = self.visualRect(self.model().index(row, 0))
        if not r.isValid() or r.width() <= 0 or r.height() <= 0:
            return default
        W, H = 96, 96
        dx, dy = pos.x() - r.left(), pos.y() - r.top()
        if isinstance(self, QtWidgets.QTreeView):   # 자세히: 줄은 낮고 넓음 → 가로는 왼쪽(아이콘 쪽)부터 그대로, 세로는 가운데 기준
            hx = max(4, min(W - 4, dx))
            hy = max(4, min(H - 4, H // 2 + dy - r.height() // 2))
        else:   # 아이콘·목록: 항목 칸 안의 비율 그대로
            hx = max(4, min(W - 4, int(dx * W / r.width())))
            hy = max(4, min(H - 4, int(dy * H / r.height())))
        return QtCore.QPoint(hx, hy)

    def timerEvent(self, e):
        """0.9.167 빌드 3: 느린 누름으로 예약된 이름 고치기는 Qt 타이머가 켬 — 그 안에서 온 edit 인지 표시"""
        self._in_timer = True
        try:
            super().timerEvent(e)
        finally:
            self._in_timer = False

    def edit(self, index, trigger=None, event=None):
        """0.9.164 빌드 1 진단(받은 메일 12/2 '더블클릭하면 이름 고치기까지 켜지면서 파일이 실행됨'): 이름 고치기가 켜질 때 무엇 때문인지·마지막 열기 뒤 몇 ms 인지 기록"""
        if trigger is None:
            return super().edit(index)
        # 0.9.164 빌드 2 (사용자 12/2 '3번 다다닥 누르니 이름 고치기'): 더블클릭 바로 뒤 세 번째 누름은 천천히 누름이 아님 —
        # 탐색기처럼 바로 앞 누름과 더블클릭 간격 안이면 이름 고치기 안 켬 (로그: 열기 118~277ms 뒤 SelectedClicked → 0.5초 뒤 켜짐)
        if trigger == QtWidgets.QAbstractItemView.SelectedClicked:
            gap = getattr(self, "_t_press", 0.0) - getattr(self, "_t_press_prev", 0.0)
            if gap * 1000 < QtWidgets.QApplication.styleHints().mouseDoubleClickInterval():
                log.info("이름 고치기 안 켬 — 바로 앞 누름과 %dms (더블클릭에 이어 누름)", int(gap * 1000))
                return False
        # 0.9.166 빌드 3 (사용자 12/3 로그: 느린 누름으로 예약된 이름 고치기 타이머가 더블클릭 열기 106~432ms 뒤 켜짐):
        # 예약(SelectedClicked) 뒤에 또 누르거나 파일을 열었으면 타이머(AllEditTriggers, event 없음)로는 안 켬
        # 0.9.167 빌드 3 (사용자 12/3 'F2 눌러도 이름 바꾸기 안 뜸'): F2·메뉴 '이름 바꾸기'도 edit(idx) = AllEditTriggers·event 없음이라
        # 같이 막혔음 → Qt 의 예약 타이머(timerEvent 안)에서 온 것만 막음
        if trigger == QtWidgets.QAbstractItemView.AllEditTriggers and event is None and getattr(self, "_in_timer", False):
            t0 = getattr(self, "_t_sel_sched", 0.0)
            if getattr(self, "_t_press", 0.0) > t0 or LAST_OPEN["t"] > t0:
                log.info("이름 고치기 안 켬 — 예약 뒤 누름/열기 있음 (예약 뒤 누름 %s, 열기 %s)",
                         getattr(self, "_t_press", 0.0) > t0, LAST_OPEN["t"] > t0)
                return False
        ok = super().edit(index, trigger, event)
        if ok and trigger == QtWidgets.QAbstractItemView.SelectedClicked:
            self._t_sel_sched = time.time()
        if ok and trigger not in (QtWidgets.QAbstractItemView.NoEditTriggers,):
            m0 = self.model()
            nm = m0.rows[index.row()][0] if index.isValid() and index.row() < len(getattr(m0, "rows", [])) else "?"
            log.info("이름 고치기 켬 %s 항목=%s 까닭=%s 상태=%s 창활성=%s 마지막 열기 뒤 %dms", type(self).__name__, nm,
                     getattr(trigger, "name", trigger), self.state().name, self.window().isActiveWindow(), int((time.time() - LAST_OPEN["t"]) * 1000))
        return ok

    def mousePressEvent(self, ev):
        self._rpress = ev.position().toPoint() if ev.button() == Qt.RightButton else None   # 0.9.179 빌드 3 오른쪽 버튼 끌기
        # 진단 기록 (10/24 사용자: 파일 하나를 끌었는데 여러 개가 선택됨) — 누른 곳이 항목인지, 이미 골라져 있었는지
        if ev.button() == Qt.LeftButton:
            self._t_press_prev, self._t_press = getattr(self, "_t_press", 0.0), time.time()   # 0.9.164 빌드 2: 누른 때 (더블클릭에 이은 누름 가리기)
            pos = ev.position().toPoint()
            idx = self.indexAt(pos)
            m0 = self.model()
            if (idx.isValid() and (is_home(getattr(m0, "path", "")) or is_search(getattr(m0, "path", "")))
                    and idx.row() < len(m0.rows) and is_group(m0.rows[idx.row()])):   # 0.9.145 검색 묶음도
                m0.toggle_fold(m0.rows[idx.row()][0])   # 0.9.134 빌드 7 홈 묶음 제목 누르면 접기·펴기 (탐색기처럼)
                return
            sm = self.selectionModel()
            self._drag_started = False
            self._press_pos = pos   # 끌기 그림을 잡은 자리 기준으로 (v0.9.67, 탐색기와 같게)
            self._press_sel = len(sm.selectedRows()) if sm else 0
            log.info("마우스 누름 %s 위치=%d,%d 항목=%s 이미골라짐=%s 고른수=%d", type(self).__name__, pos.x(), pos.y(),
                     self.model().rows[idx.row()][0] if idx.isValid() and idx.row() < len(self.model().rows) else "(빈 곳)",
                     bool(idx.isValid() and sm and sm.isSelected(self.model().index(idx.row(), 0))), self._press_sel)
        if not self.page.handle_mouse(self, ev):
            super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        if getattr(self, "_eat_release", None) == ev.button():
            self._eat_release = None   # 마우스 버튼 지정으로 처리한 누름의 뗌 (v0.9.83)
            return
        super().mouseReleaseEvent(ev)
        if ev.button() == Qt.LeftButton and hasattr(self, "_press_sel"):
            sm = self.selectionModel()
            n = len(sm.selectedRows()) if sm else 0
            if n != self._press_sel or getattr(self, "_drag_started", False):
                log.info("마우스 뗌 %s 고른수 %d (누를 때 %d) 끌기=%s", type(self).__name__, n, self._press_sel, getattr(self, "_drag_started", False))

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._t_press_prev, self._t_press = getattr(self, "_t_press", 0.0), time.time()   # 0.9.164 빌드 2: 더블클릭의 두 번째 누름도 누름
        if keymap.mouse_action(SETTINGS["mouse"], keymap.mouse_combo(ev.button(), ev.modifiers())) != keymap.BUILTIN:
            return   # 마우스 버튼 지정(v0.9.83): 빠르게 두 번 눌러도 기능은 한 번만
        # 빈 곳 더블클릭 → 상위 폴더 (옵션, v0.9.81 사용자 의견: 한 번 클릭은 선택 해제로 씀 → 더블클릭으로)
        if (ev.button() == Qt.LeftButton and SETTINGS["empty_click_up"] and ev.modifiers() == Qt.NoModifier
                and not self.indexAt(ev.position().toPoint()).isValid()
                and self.state() != QtWidgets.QAbstractItemView.EditingState and not is_search(self.page.path)):
            log.info("빈 곳 더블클릭 → 상위 폴더 %s", self.page.path)
            QtCore.QTimer.singleShot(0, self.page.go_up)
            return
        super().mouseDoubleClickEvent(ev)

    def mouseMoveEvent(self, ev):
        """0.9.179 빌드 3 (사용자 건의 12/14 '탐색기처럼 우클릭 끌기 → 복사·이동 메뉴'): 고른 항목을 오른쪽 버튼으로 끌면 끌기 시작"""
        rp = getattr(self, "_rpress", None)
        if rp is not None and ev.buttons() == Qt.RightButton:
            if (ev.position().toPoint() - rp).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                self._rpress = None
                idx = self.indexAt(rp)
                sm = self.selectionModel()
                if idx.isValid() and sm is not None and sm.isSelected(self.model().index(idx.row(), 0)):
                    log.info("오른쪽 버튼 끌기 시작 %s", type(self).__name__)
                    RDRAG["on"] = True
                    try:
                        self.startDrag(Qt.CopyAction | Qt.MoveAction | Qt.LinkAction)
                    finally:
                        RDRAG["on"] = False
                        RDRAG["end"] = time.time()
            return
        super().mouseMoveEvent(ev)

    def contextMenuEvent(self, ev):
        if ev.reason() != QtGui.QContextMenuEvent.Keyboard and time.time() - RDRAG["end"] < 0.6:
            log.info("오른쪽 버튼 끌기 뒤 우클릭 메뉴 안 띄움")   # 0.9.179 빌드 3: 끌기를 끝낸 뗌이 메뉴로 이어지지 않게
            return
        if getattr(self, "_eat_ctx", False) and ev.reason() != QtGui.QContextMenuEvent.Keyboard:
            self._eat_ctx = False   # 오른쪽 버튼에 다른 기능 지정 (v0.9.83)
            return
        if ev.reason() == QtGui.QContextMenuEvent.Keyboard:
            cur = self.currentIndex()
            if cur.isValid() and self.selectionModel().isSelected(cur):
                r = self.visualRect(cur)
                pos = QtCore.QPoint(r.left() + min(40, r.width() // 2), r.center().y())
            else:
                pos = QtCore.QPoint(10, 10)   # 고른 것 없음 → 빈 곳 메뉴
            ev = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Keyboard, pos, self.viewport().mapToGlobal(pos))
        self.page.context_menu(self, ev)

    def wheelEvent(self, ev):
        """Ctrl+휠 = 보기 크기 바꾸기 (탐색기와 같게: 위로 = 크게)"""
        if ev.modifiers() & Qt.ControlModifier:
            pane = self.page.pane()
            order = [k for k, _, _ in VIEW_MODES]
            if pane is not None and ev.angleDelta().y():
                i = order.index(pane.mode) if pane.mode in order else 0
                i = max(0, min(len(order) - 1, i + (1 if ev.angleDelta().y() > 0 else -1)))
                if order[i] != pane.mode:
                    pane.set_mode(order[i])
                    log.info("Ctrl+휠 보기 → %s", order[i])
            ev.accept()
            return
        super().wheelEvent(ev)

    _diag_n = 0

    def dragEnterEvent(self, ev):
        md = ev.mimeData()
        self._diag_n = 0
        self._rdrag_ext = bool(ev.buttons() & Qt.RightButton)   # 0.9.179 빌드 3: 탐색기 등에서 오른쪽 버튼으로 끌어 옴
        if (md.hasUrls() or vfiles.has_virtual(md)) and self.page.path != THIS_PC and not is_search(self.page.path):   # v0.9.75 아웃룩 첨부 등 가상 파일
            if vfiles.has_virtual(md):   # 0.9.140 진단: TortoiseSVN 끌기 처음에 X 표시 (사용자 11/19)
                log.info("끌기 들어옴(가상 파일) 제안=%s 형식 %d개", ev.proposedAction(), len(md.formats()))
            ev.acceptProposedAction()
        else:
            if not md.hasUrls():
                log.info("끌기 받지 않음 — 형식 %s", list(md.formats())[:12])   # 아웃룩 등 실측용
            ev.ignore()

    def dragMoveEvent(self, ev):
        md = ev.mimeData()
        if not (md.hasUrls() or vfiles.has_virtual(md)) or self.page.path == THIS_PC or is_search(self.page.path):
            ev.ignore()
            drop_hint(None)
            self._set_drop_row(-1)
            return
        super().dragMoveEvent(ev)  # Qt 기본 (가장자리 16px)
        if ev.buttons() & Qt.RightButton:
            self._rdrag_ext = True
        self._as_pos = ev.position().toPoint()
        self._autoscroll(self._as_pos.y())   # 넓은 구역 + 가장자리일수록 빠르게
        act = self.page.drop_action(self, ev)
        ev.setDropAction(act)
        ev.accept()
        if self._diag_n < 3:   # 0.9.160 b1 진단: 고른 동작과 받은 상태 (끌기마다 처음 3번만)
            self._diag_n += 1
            v = lambda a: int(a.value if hasattr(a, "value") else a)
            log.info("끌기 진단 목록 %s 동작=%s 가능=%s 받음=%s 결과=%s 대상=%s", type(self).__name__, v(act), v(ev.possibleActions()), ev.isAccepted(), v(ev.dropAction()), self.page.path)
        # 놓을 곳: 폴더 줄 위면 그 폴더(진하게), 아니면 지금 폴더
        pos = ev.position().toPoint()
        idx = self.indexAt(pos)
        srcs = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        run = self.page._run_target(self, ev)   # 0.9.161: 실행 파일(bat·exe…) 위 → 그 프로그램에 넘겨 실행 (탐색기와 같게)
        if run:
            ev.setDropAction(Qt.CopyAction)   # 원본은 그대로 (보내는 쪽이 지우지 않게)
            ev.accept()
            self._set_drop_row(idx.row())
            drop_hint(T("→ {0}(으)로 열기").format(os.path.basename(run)), self.viewport().mapToGlobal(pos))
            return
        row = idx.row() if idx.isValid() and self.model().rows[idx.row()][1] else -1
        if row >= 0 and any(os.path.normcase(s) == os.path.normcase(self.model().full(self.model().rows[row])) for s in srcs):
            row = -1   # 끌고 있는 폴더 자기 자신 위
        self._set_drop_row(row)
        tgt = self.page._drop_target(self, ev) if row >= 0 else self.page.path
        same = srcs and all(os.path.normcase(os.path.dirname(s)) == os.path.normcase(tgt) for s in srcs)
        if same:   # 원래 있던 폴더 → 안내 없음 (탐색기와 같게)
            drop_hint(None)
        else:
            name = os.path.basename(tgt.rstrip("\\")) or tgt
            fmt = (T("→ {0}에 바로 가기 만들기") if act == Qt.LinkAction else
                   T("→ {0}(으)로 이동") if act == Qt.MoveAction else T("→ {0}(으)로 복사"))
            drop_hint(fmt.format(name), self.viewport().mapToGlobal(pos))

    def dragLeaveEvent(self, ev):
        drop_hint(None)
        self._set_drop_row(-1)
        # 열 제목으로 나간 거면(위로 스크롤 계속) 멈추지 않음 — 헤더가 이어받음
        hdr = self.header() if hasattr(self, "header") else None
        if hdr is None or not hdr.rect().contains(hdr.mapFromGlobal(QtGui.QCursor.pos())):
            self._stop_autoscroll()
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev):
        drop_hint(None)
        self._set_drop_row(-1)
        self._stop_autoscroll()
        self.page.drop(self, ev)

    def closeEditor(self, editor, hint):
        super().closeEditor(editor, hint)
        self.page.model_.multi = None   # Esc 로 그만둔 여러 개 이름 바꾸기가 다음 고치기에 안 남게
        self.page.editor_closed()


def _ord(o):
    """Qt.SortOrder → 0/1"""
    return int(o.value if hasattr(o, "value") else o)


def view_sequences(v):
    """칸 목록(이미 읽은 이름)에서 연번 묶음 — 디스크를 다시 읽지 않음. 목록이 바뀌기 전까지 기억 (0.9.116)"""
    rows = v.model_.rows
    key = (v.path, hash(tuple(e[0] for e in rows)))   # 목록 이름이 같으면 다시 안 셈 (id 는 지운 목록 번호를 다시 쓸 수 있어 안 씀)
    c = getattr(v, "_seq_cache", None)
    if c and c[0] == key:
        return c[1]
    t0 = time.time()
    seqs = sequence.find_sequences([e[0] for e in rows if not e[1] and not e[7]], v.path) if v.path and os.path.isdir(v.path) else []
    v._seq_cache = (key, seqs)
    if seqs:
        log.info("연번 묶음 %d개 %s (%.0fms)", len(seqs), v.path, (time.time() - t0) * 1000)
    return seqs


def seq_in_view(v, path):
    b = os.path.basename(path)
    return next((q for q in view_sequences(v) if b in q.names), None)


def copy_text(t):
    QtWidgets.QApplication.clipboard().setText(t)
    log.info("글자 복사 %d자", len(t))


def textdiff_ok(p):
    """글자 비교 메뉴를 보일지 — 확장자로 그림·영상·압축 등은 뺌 (실제 이진 판정은 창이 함)"""
    return os.path.splitext(p)[1].lower() not in (thumbs.IMAGE_EXT if hasattr(thumbs, "IMAGE_EXT") else set()) | {
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".psd", ".tga", ".exr", ".dds", ".mp4", ".mov", ".avi", ".mkv", ".mp3", ".wav",
        ".zip", ".7z", ".rar", ".exe", ".dll", ".pdf", ".docx", ".xlsx", ".pptx", ".hwp", ".max", ".fbx", ".iso"}


def open_tool(fn, *a, **k):
    """0.9.116 새 도구 창 열기 — 창 테마(스타일) 맞추고 실패하면 로그·알림"""
    try:
        w = fn(*a, **k)
        par = a[0] if a and isinstance(a[0], QtWidgets.QWidget) else None
        if w is not None and par is not None and not w.styleSheet():
            w.setStyleSheet(par.window().styleSheet())
        return w
    except Exception as ex:
        log.exception("도구 창 실패 %s", getattr(fn, "__qualname__", fn))
        QtWidgets.QMessageBox.warning(None, "4Dir", T("열지 못했습니다: {0}").format(ex))
        return None


def refresh_ratings_ui(show_col=False):
    """별점을 주거나 뺌 (0.9.116) → 처음이면 별점 열을 켜고 모든 칸의 별점 칸을 다시 그림"""
    if show_col and 12 not in SETTINGS["columns"]:
        toggle_column(12)
    for w in WINDOWS:
        for p in w.panes:
            for v in p.views():
                m = v.model_
                if m.rows:
                    m.dataChanged.emit(m.index(0, 12), m.index(len(m.rows) - 1, 12))


def refresh_tags_ui(show_col=False):
    """태그를 붙이거나 뗌 (0.9.109) → 처음이면 태그 열을 켜고, 모든 칸의 태그 칸을 다시 그림"""
    if show_col and 11 not in SETTINGS["columns"]:
        toggle_column(11)
    for w in WINDOWS:
        for p in w.panes:
            for v in p.views():
                m = v.model_
                if m.rows:
                    m.dataChanged.emit(m.index(0, 11), m.index(len(m.rows) - 1, 11))


def open_img_edit(path, parent=None):
    """그림 편집 창 (0.9.118). 저장하면 그 폴더 칸을 다시 읽고 새 파일을 고름 + 미리보기 새로"""
    def done(dst):
        d, nm = os.path.dirname(dst), os.path.basename(dst)
        for w in WINDOWS:
            for p in w.panes:
                for v in p.views():
                    if v.path and os.path.normcase(v.path) == os.path.normcase(d):
                        v.pending_select = nm
                        v.reload("imgedit")
        if PREVIEW_WIN is not None and PREVIEW_WIN.pane.isVisible():
            QtCore.QTimer.singleShot(600, PREVIEW_WIN.pane.schedule)
    return open_tool(imgedit.open_editor, parent, path, on_saved=done)


def open_media_edit(path, start=0, parent=None):
    """동영상·GIF 편집 창 (0.9.111). 저장하면 그 폴더를 보는 칸에서 새 파일을 고름"""
    def done(dst):
        d, nm = os.path.dirname(dst), os.path.basename(dst)
        for w in WINDOWS:
            for p in w.panes:
                for v in p.views():
                    if v.path and os.path.normcase(v.path) == os.path.normcase(d):
                        v.pending_select = nm
                        v.reload("edit")
    dlg = mediaedit.EditDialog(path, start, done, parent)
    if parent is not None:
        dlg.setStyleSheet(parent.styleSheet())
    dlg.show()
    return dlg


def remember_ftp(site):
    """최근 FTP 사이트 (0.9.109, 비밀번호는 저장 안 함 — 기억은 윈도우 자격 증명)"""
    SETTINGS["ftp_sites"] = ([site] + [s for s in SETTINGS["ftp_sites"] if s != site])[:10]


def toggle_column(c):
    """머리글 우클릭에서 열 켜고 끄기 → 모든 창·칸·탭에 (v0.9.76). 10(상태)은 설정 status_col 로 (v0.9.94)"""
    if c == 10:
        SETTINGS["status_col"] = not SETTINGS["status_col"]
    else:
        cols = [x for x in SETTINGS["columns"] if x != c] if c in SETTINGS["columns"] else SETTINGS["columns"] + [c]
        SETTINGS["columns"] = [x for x in OPT_COLS if x in cols and x != 10]
    log.info("보일 열 %s", SETTINGS["columns"])
    for w in WINDOWS:
        for p in w.panes:
            for v in p.views():
                v.apply_columns()


def apply_prop_cols(before=None):
    """0.9.147 속성 열 바꿈 → 모든 창·칸·탭: 보일 자리·머리글·값. 정렬하던 속성이 빠지거나 자리가 바뀌면 이름순"""
    for w in WINDOWS:
        for p in w.panes:
            for v in p.views():
                try:
                    m = v.model_
                    if m.sort_col >= PROP_BASE and before is not None:
                        old = before[m.sort_col - PROP_BASE] if m.sort_col - PROP_BASE < len(before) else None
                        if old != prop_of(m.sort_col):
                            v.set_sort(0, Qt.AscendingOrder)
                    v.apply_columns()
                    m.headerDataChanged.emit(Qt.Horizontal, PROP_BASE, PROP_BASE + propcols.MAX_COLS - 1)
                    if m.rows:
                        m.dataChanged.emit(m.index(0, PROP_BASE), m.index(len(m.rows) - 1, PROP_BASE + propcols.MAX_COLS - 1), [Qt.DisplayRole])
                except RuntimeError:
                    pass


def toggle_prop_col(nm):
    """머리글 우클릭에서 속성 열 하나 켜고 끄기"""
    before = prop_names()
    names = [x for x in before if x != nm] if nm in before else (before + [nm])[:propcols.MAX_COLS]
    SETTINGS["prop_cols"] = names
    log.info("속성 열 %s → %s", nm, names)
    apply_prop_cols(before)


def pick_prop_cols(view):
    """'다른 열 더 고르기' → 전체 목록 창 (탐색기 '세부 정보 선택')"""
    before = prop_names()
    r = propcols.pick(view, before, COLS)
    if r is None or r == before:
        return
    SETTINGS["prop_cols"] = r[:propcols.MAX_COLS]
    log.info("속성 열 고름 → %s", SETTINGS["prop_cols"])
    apply_prop_cols(before)


def _in_active_pane(w):
    while w is not None and not isinstance(w, Pane):
        w = w.parentWidget()
    return bool(w is not None and w.property("active"))


def _paint_read_err(view):
    """0.9.187 빌드 3 (사용자 12/18 '네트워크 폴더에서 다른 거 하고 오니 빈 화면'): 폴더를 못 읽어 목록이 비었으면
    빈 목록만 보이지 않게 가운데에 까닭을 그림 (전엔 아래 상태 줄에만 ⚠ — 못 봄)"""
    pg = getattr(view, "page", None)
    msg = getattr(pg, "read_err_msg", "") if pg is not None else ""
    if not msg or view.model() is None or view.model().rowCount() > 0:
        return
    p = QtGui.QPainter(view.viewport())
    r = view.viewport().rect().adjusted(24, 40, -24, -24)
    p.setPen(view.palette().color(QtGui.QPalette.PlaceholderText))
    p.drawText(r, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, msg)
    p.end()


def _drop_paint(view, painter, r):
    """끌어서 놓을 폴더 표시: 선택 색을 섞어 칠하고(글자는 그대로 진하게 — 밝게=곱하기, 어둡게=스크린) 진한 테두리"""
    t = SETTINGS[SETTINGS.theme_key()]
    painter.save()
    painter.setCompositionMode(QtGui.QPainter.CompositionMode_Screen if SETTINGS["dark"]
                               else QtGui.QPainter.CompositionMode_Multiply)
    painter.fillRect(r, ui_parts.qcolor(t.get("sel", "#cce8ffff")))
    painter.setCompositionMode(QtGui.QPainter.CompositionMode_SourceOver)
    painter.setPen(QtGui.QPen(ui_parts.qcolor(t.get("sel_border", "#3f94dcff")), 2))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(r.adjusted(1, 1, -1, -1))
    painter.restore()


def header_text_color(h):
    """머리줄 글자 = 밝게는 탐색기와 같은 파란 회색 (실측 #4c607a), 어둡게·Nord 는 프로그램 색 그대로.
    0.9.166 빌드 4: 전엔 만들 때 한 번만 칠해 밝게 → 어둡게·Nord 로 바꾸면 어두운 바탕에 파란 회색 글자가 남아 안 보였음 → 테마 바꿀 때마다 다시"""
    if SETTINGS["dark"]:
        h.setPalette(QtWidgets.QApplication.palette())
        return
    pal = QtGui.QPalette(QtWidgets.QApplication.palette())
    for role in (QtGui.QPalette.ButtonText, QtGui.QPalette.WindowText, QtGui.QPalette.Text):
        pal.setColor(role, QtGui.QColor("#4c607a"))
    h.setPalette(pal)


class HoverHeader(QtWidgets.QHeaderView):
    """목록 머리줄: 마우스 올린 열 칸 바탕색 (탐색기와 같게, 10/8 사용자 요청 — 탐색기 캡처 실측 #d9ebf9).
    윈도우11 스타일은 머리줄 마우스 올림을 안 그려서 직접 칠함. 밝게 = '어둡게 섞기'(min)로 칠해 글자·정렬 표시는 그대로"""
    HOVER_LIGHT = QtGui.QColor("#d9ebf9")

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._hover = -1
        self.setMouseTracking(True)
        # QTreeView 가 기본 머리줄에 해 주던 설정 그대로 (setHeader 로 바꾸면 안 해 줌)
        self.setSectionsMovable(True)
        self.setStretchLastSection(True)
        self.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)

    def _set_hover(self, i):
        if i != self._hover:
            self._hover = i
            self.viewport().update()

    def mouseMoveEvent(self, ev):
        self._set_hover(self.logicalIndexAt(ev.position().toPoint()) if not ev.buttons() else -1)
        super().mouseMoveEvent(ev)

    def viewportEvent(self, ev):
        if ev.type() in (QtCore.QEvent.Leave, QtCore.QEvent.HoverLeave):   # 마우스 이벤트는 머리줄 viewport 로 옴
            self._set_hover(-1)
        return super().viewportEvent(ev)

    def paintSection(self, painter, rect, logical):
        super().paintSection(painter, rect, logical)
        if logical != self._hover:
            return
        painter.save()
        if SETTINGS["dark"]:   # 어둡게: 바탕보다 조금 밝게, 밝게 섞기(max) — 어둡게 탐색기는 아직 실측 전
            painter.setCompositionMode(QtGui.QPainter.CompositionMode_Lighten)
            col = self.palette().button().color().lighter(135)
        else:
            painter.setCompositionMode(QtGui.QPainter.CompositionMode_Darken)
            col = self.HOVER_LIGHT
        painter.fillRect(rect, col)
        painter.restore()


class DetailView(ViewMixin, QtWidgets.QTreeView):
    # 탐색기처럼 목록 왼쪽·머리줄 아래에 빈 띠 → 파일이 꽉 차도 빈 곳을 눌러 폴더 메뉴(커밋 등)·선택 해제 가능 (10/6 사용자 요청)
    # v0.9.89 사용자: 열이 스크롤바까지 차면 오른쪽 빈 곳이 없음 → 오른쪽에도 같은 띠 (빈 곳 더블클릭 = 상위 폴더)
    # 0.9.175 빌드 5 (12/10 사용자 '좌우 여백 좁아서 빈 곳 클릭 어렵다 · 아래 빈 곳은 스크롤바가 두꺼워지며 가려 우클릭 안 됨'):
    # 양옆 14→24 · 아래 띠 16 (목록과 가로 스크롤바 사이 — 목록이 꽉 차도 아래 빈 곳 우클릭)
    GUTTER_L, GUTTER_T, GUTTER_R, GUTTER_B = 16, 10, 16, 6   # 0.9.176 빌드 1 (12/10 사용자 비교 캡처 뒤 '좌우 16 위 10 아래 6')
    _wacc = 0

    def wheelEvent(self, ev):
        """0.9.152 빌드 1 (사용자 11/26 '자세히 보기 휠 2줄씩 — 한 줄씩 고쳐라'): 휠 한 칸(120) = 한 줄.
        전엔 윈도우 휠 설정(보통 3줄)을 그대로 썼음. 고운 휠은 모아서, Ctrl+휠(보기 크기)·Shift+휠·터치패드는 그대로"""
        dy = ev.angleDelta().y()
        if not (ev.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)) and dy and ev.pixelDelta().isNull():
            self._wacc += dy
            n = int(self._wacc / 120)
            if n:
                self._wacc -= n * 120
                sb = self.verticalScrollBar()
                step = 1 if self.verticalScrollMode() == QtWidgets.QAbstractItemView.ScrollPerItem else max(1, self.sizeHintForRow(0))
                scroll_by(self, sb, -n * step * wheel_rows())   # 0.9.152 빌드 3 부드러운 스크롤 · 0.9.155 줄 수 설정
            ev.accept()
            return
        super().wheelEvent(ev)

    def updateGeometries(self):
        super().updateGeometries()
        if getattr(self, "_gutter_busy", False):
            return
        self._gutter_busy = True
        try:
            if not self.autoFillBackground():   # 빈 띠도 목록 바탕색(Base)으로 — 안 하면 어둡게 테마에서 띠만 밝게 보임(실측 #26292e vs #1e1f22)
                self.setBackgroundRole(QtGui.QPalette.Base)
                self.setAutoFillBackground(True)
            h = self.header()
            hh = h.height() if not h.isHidden() else 0
            m = self.viewportMargins()
            want = (self.GUTTER_L, hh + self.GUTTER_T, self.GUTTER_R, self.GUTTER_B)
            if (m.left(), m.top(), m.right(), m.bottom()) != want:
                self.setViewportMargins(*want)
            vg = self.viewport().geometry()
            if not h.isHidden():
                h.setGeometry(vg.left(), vg.top() - self.GUTTER_T - hh, vg.width(), hh)
        finally:
            self._gutter_busy = False

    def _in_gutter(self, pos):
        """pos(이 위젯 좌표)가 목록 바깥 빈 띠인지 (머리줄·스크롤바 제외)"""
        if self.viewport().geometry().contains(pos) or self.header().geometry().contains(pos):
            return False
        for sb in (self.verticalScrollBar(), self.horizontalScrollBar()):
            if sb.isVisible() and sb.geometry().contains(sb.parentWidget().mapFrom(self, pos)):
                return False
        return self.rect().contains(pos)

    def event(self, ev):
        t = ev.type()
        if t == QtCore.QEvent.ContextMenu and ev.reason() != QtGui.QContextMenuEvent.Keyboard and self._in_gutter(ev.pos()):
            if getattr(self, "_eat_ctx", False):
                self._eat_ctx = False
                return True
            log.debug("목록 빈 띠 우클릭 → 폴더 메뉴")
            self.page.context_menu(self, ev)   # 빈 곳 = 폴더 메뉴
            return True
        if t == QtCore.QEvent.MouseButtonPress and self._in_gutter(ev.position().toPoint()):
            if self.page.mouse_override(self, ev, QtCore.QPoint(-1, -1)):   # 빈 띠 = 빈 곳
                return True
            if ev.button() == Qt.LeftButton and not (ev.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)):
                self.selectionModel().clearSelection()   # 탐색기: 빈 곳 클릭 = 선택 해제
            if ev.button() == Qt.LeftButton:   # 0.9.130 양옆 빈 띠에서 끌어도 여러 개 고르기
                self._band_arm(self.viewport().mapFrom(self, ev.position().toPoint()), ev.modifiers(), "빈 띠")
            self.setFocus()
            return True
        if t == QtCore.QEvent.MouseMove and self._band is not None:   # 빈 띠에서 시작한 끌기 (마우스는 이 위젯이 잡음)
            self._band_move(self.viewport().mapFrom(self, ev.position().toPoint()))
            return True
        if t == QtCore.QEvent.MouseButtonRelease and self._band is not None and ev.button() == Qt.LeftButton:
            self._band_end()
            return True
        if t == QtCore.QEvent.MouseButtonDblClick and self._in_gutter(ev.position().toPoint()):
            # v0.9.89: 왼쪽·오른쪽 빈 띠도 빈 곳 — 더블클릭하면 상위 폴더 (목록 안 빈 곳과 같은 조건)
            if (ev.button() == Qt.LeftButton and SETTINGS["empty_click_up"] and ev.modifiers() == Qt.NoModifier
                    and keymap.mouse_action(SETTINGS["mouse"], keymap.mouse_combo(ev.button(), ev.modifiers())) == keymap.BUILTIN
                    and self.state() != QtWidgets.QAbstractItemView.EditingState and not is_search(self.page.path)):
                log.info("빈 띠 더블클릭 → 상위 폴더 %s", self.page.path)
                QtCore.QTimer.singleShot(0, self.page.go_up)
            return True
        return super().event(ev)

    # ------------------------------------------------ 0.9.130 끌어서 여러 개 고르기 (받은 의견 11/10, 탐색기와 같게)
    # 이름 글자·아이콘 위에서 끌면 파일 옮기기(그대로), 그 밖(이름 옆 빈 곳·다른 열·아래 빈 곳·양옆 빈 띠)에서 끌면 파란 사각형으로 고르기.
    # Ctrl/Shift 를 누른 채 끌면 원래 고른 것에 더함. 끌지 않고 떼면 원래 클릭 그대로(그 줄 고르기·빈 곳 = 해제)
    _band = None

    def name_hit(self, pos):
        """pos(viewport 좌표)에서 끌면 파일 옮기기인지 (아니면 끌어서 고르기) — 탐색기 자세히 보기와 같게.
        0.9.137 빌드 7 (받은 영상 프레임으로 확인 + 사용자 11/14 '고르지 않은 줄 빈 곳에서 끌면 여러 개 고르기'):
        - 아이콘·이름 글자 위 = 언제나 파일 끌기
        - 이름 글자 오른쪽 빈 곳 = 그 줄이 이미 골라져 있으면 파일 끌기, 아니면 끌어서 고르기
        - 날짜·유형 등 다른 열 = 언제나 파일 끌기 (빌드 8)
        - 줄 없는 곳(양옆 빈 띠·아래 빈 곳·마지막 열 오른쪽) = 끌어서 고르기
        ★mousePressEvent 가 누르기 처리(고르기 바뀜) 전에 불러야 함"""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return False
        sm = self.selectionModel()
        if sm is not None and sm.isRowSelected(idx.row(), idx.parent()):
            return True
        i0 = idx.sibling(idx.row(), 0)
        r = self.visualRect(i0)
        if not r.contains(QtCore.QPoint(pos.x(), r.center().y())):
            return True   # 0.9.137 빌드 8 (사용자 11/14 캡처 '탐색기는 수정한 날짜·유형 열에서 끌면 파일 이동'): 이름 칸 밖 다른 열 = 언제나 파일 끌기
        txt = str(self.model().data(i0, Qt.DisplayRole) or "")
        w = self.iconSize().width() + 10 + self.fontMetrics().horizontalAdvance(txt) + 8
        if OPTS["checkboxes"]:
            w += 22
        return pos.x() <= r.left() + w

    def _band_arm(self, vpos, mods, why):
        """누른 자리 기억 — 실제로 끌기 시작하면(_band_move) 사각형"""
        sm = self.selectionModel()
        self._band = {"o": QtCore.QPoint(vpos.x() + self.horizontalOffset(), vpos.y() + self.verticalOffset()),
                      "vp": QtCore.QPoint(vpos), "add": bool(mods & (Qt.ControlModifier | Qt.ShiftModifier)),
                      "base": QtCore.QItemSelection(sm.selection()) if sm else None, "on": False, "why": why, "rb": None, "last": None}

    def _band_rows(self, y1, y2):
        m = self.model()
        n = m.rowCount() if m else 0
        if not n:
            return None
        rh = max(1, self.rowHeight(m.index(0, 0)) or self.sizeHintForRow(0))
        a, b = max(0, y1 // rh), min(n - 1, y2 // rh)
        return (a, b) if a <= b and y2 >= 0 and y1 < n * rh else None

    def _band_move(self, vpos):
        b = self._band
        if b is None:
            return
        if not b["on"]:
            if (vpos - b["vp"]).manhattanLength() < QtWidgets.QApplication.startDragDistance():
                return
            b["on"] = True
            b["rb"] = QtWidgets.QRubberBand(QtWidgets.QRubberBand.Rectangle, self.viewport())
            if not b["add"]:
                self.selectionModel().clearSelection()
            log.info("끌어서 고르기 시작 (%s, 더하기=%s)", b["why"], b["add"])
        b["cur"] = QtCore.QPoint(vpos)
        cur = QtCore.QPoint(vpos.x() + self.horizontalOffset(), vpos.y() + self.verticalOffset())
        rc = QtCore.QRect(b["o"], cur).normalized()
        b["rb"].setGeometry(rc.translated(-self.horizontalOffset(), -self.verticalOffset()).intersected(self.viewport().rect().adjusted(-1, -1, 1, 1)))
        b["rb"].show()
        rows = self._band_rows(rc.top(), rc.bottom())
        if rows != b["last"]:
            b["last"] = rows
            sel = QtCore.QItemSelection(b["base"]) if b["add"] and b["base"] is not None else QtCore.QItemSelection()
            m = self.model()
            if rows:
                sel.merge(QtCore.QItemSelection(m.index(rows[0], 0), m.index(rows[1], max(0, m.columnCount() - 1))), QtCore.QItemSelectionModel.Select)
            self.selectionModel().select(sel, QtCore.QItemSelectionModel.ClearAndSelect)
            if rows:
                self.selectionModel().setCurrentIndex(m.index(rows[1] if cur.y() >= b["o"].y() else rows[0], 0), QtCore.QItemSelectionModel.NoUpdate)
        # 위·아래 끝 밖으로 나가면 굴림 (타이머가 계속)
        h = self.viewport().height()
        if vpos.y() < 0 or vpos.y() > h:
            if b.get("t") is None:
                b["t"] = QtCore.QTimer(self)
                b["t"].timeout.connect(self._band_tick)
                b["t"].start(40)
        elif b.get("t") is not None:
            b["t"].stop()
            b["t"] = None

    def _band_tick(self):
        b = self._band
        if b is None or "cur" not in b:
            return
        y, h = b["cur"].y(), self.viewport().height()
        d = (y - h) if y > h else y
        sb = self.verticalScrollBar()
        step = 1 if self.verticalScrollMode() == QtWidgets.QAbstractItemView.ScrollPerItem else max(8, min(80, abs(d)))
        sb.setValue(sb.value() + (step if d > 0 else -step))
        self._band_move(b["cur"])

    def _band_end(self):
        b, self._band = self._band, None
        if b is None:
            return False
        if b.get("t") is not None:
            b["t"].stop()
        if b["rb"] is not None:
            b["rb"].hide()
            b["rb"].deleteLater()
        if b["on"]:
            n = len(self.selectionModel().selectedRows())
            log.info("끌어서 고르기 끝 → %d개 (%s)", n, b["why"])
            self.page._emit_status()
        return b["on"]

    def mousePressEvent(self, ev):
        pos = ev.position().toPoint()
        arm = (ev.button() == Qt.LeftButton and self.state() != QtWidgets.QAbstractItemView.EditingState
               and keymap.mouse_action(SETTINGS["mouse"], keymap.mouse_combo(ev.button(), ev.modifiers())) == keymap.BUILTIN
               and not self.name_hit(pos))
        super().mousePressEvent(ev)
        self._band = None
        if arm and getattr(self, "_eat_release", None) is None:
            self._band_arm(pos, ev.modifiers(), "목록 안" if self.indexAt(pos).isValid() else "빈 곳")

    def mouseMoveEvent(self, ev):
        if self._band is not None and ev.buttons() & Qt.LeftButton:
            self._band_move(ev.position().toPoint())   # Qt 기본(파일 끌기·자체 고르기) 대신
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._band is not None and ev.button() == Qt.LeftButton:
            if self._band_end():   # 끌어서 고른 것 — Qt 기본 뗌이 누른 줄 하나로 바꾸지 않게
                sm = self.selectionModel()
                keep = QtCore.QItemSelection(sm.selection())
                cur = self.currentIndex()
                super().mouseReleaseEvent(ev)
                sm.select(keep, QtCore.QItemSelectionModel.ClearAndSelect)
                sm.setCurrentIndex(cur, QtCore.QItemSelectionModel.NoUpdate)
                return
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev):   # 0.9.187 빌드 3: 못 읽은 폴더 안내
        super().paintEvent(ev)
        _paint_read_err(self)

    def drawRow(self, painter, option, index):
        if index.row() == self._drop_row:
            r = QtCore.QRect(option.rect)
            r.setLeft(0)
            r.setRight(self.header().length() - self.header().offset() - 1)   # 탐색기처럼 마지막 열 끝까지 (창 끝까지 아님)
            super().drawRow(painter, option, index)
            _drop_paint(self, painter, r)
            return
        super().drawRow(painter, option, index)
        # 윈도우 탐색기처럼 선택한 줄 전체에 테두리 (칸마다 아니라 줄 하나로) — 10/2 사용자 요청
        if self.selectionModel() is not None and self.selectionModel().isSelected(index):
            t = SETTINGS[SETTINGS.theme_key()]
            col = ui_parts.qcolor(t.get("sel_border" if _in_active_pane(self) else "sel_border_off", "#66b2eaff"))
            painter.save()
            painter.setPen(QtGui.QPen(col, 1))
            painter.setBrush(Qt.NoBrush)
            r = QtCore.QRect(option.rect)
            r.setLeft(0)
            r.setRight(self.header().length() - self.header().offset() - 1)   # 탐색기처럼 마지막 열 끝까지 (창 끝까지 아님)
            painter.drawRect(r.adjusted(0, 0, -1, -1))
            painter.restore()


class _ColLefts:
    """목록 보기 세로 줄 왼쪽 x 목록(필요한 칸만 읽고 기억). c 번째 줄 = c*per 번째 항목. 읽을 때 앞 항목과 같은 줄이면 broken"""
    def __init__(self, left, n, per):
        self.left, self.n, self.per, self.memo, self.broken = left, n, per, {}, False

    def __len__(self):
        return -(-self.n // self.per) if self.per else 0

    def __getitem__(self, c):
        if isinstance(c, slice):
            return [self[i] for i in range(*c.indices(len(self)))]
        if c < 0:
            c += len(self)
        if not 0 <= c < len(self):
            raise IndexError(c)
        v = self.memo.get(c)
        if v is None:
            i = c * self.per
            v = self.left(i)
            if c and self.left(i - 1) >= v:   # 앞 항목이 같은 줄 → 줄당 개수가 다름
                self.broken = True
            self.memo[c] = v
        return v


class IconView(ViewMixin, QtWidgets.QListView):
    _wacc = 0

    def _row_step(self):
        """휠 한 칸 = 아이콘 한 줄 (0.9.112 빌드 2 사용자 11/6: 3줄씩 내려가 어디까지 봤는지 헷갈림)"""
        if self.viewMode() == QtWidgets.QListView.ListMode and self.verticalScrollMode() == QtWidgets.QAbstractItemView.ScrollPerItem:
            return 1   # 줄 단위 스크롤바 (작은 아이콘)
        g = self.gridSize()
        if g.isValid() and g.height() > 0:
            return g.height()
        m = self.model()
        if m is not None and m.rowCount():
            return max(1, self.visualRect(m.index(0, 0)).height() + self.spacing())
        return max(1, self.verticalScrollBar().singleStep())

    def wheelEvent(self, ev):
        dy = ev.angleDelta().y()
        if (not (ev.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)) and dy and ev.pixelDelta().isNull()
                and self.flow() == QtWidgets.QListView.LeftToRight):   # 위아래로 넘기는 보기만 (목록 보기는 옆으로)
            self._wacc += dy
            n = int(self._wacc / 120)   # 고운 휠·터치패드는 조금씩 모아 120 마다 한 줄
            if n:
                self._wacc -= n * 120
                sb = self.verticalScrollBar()
                scroll_by(self, sb, -n * self._row_step() * wheel_rows())   # 0.9.152 빌드 3 부드러운 스크롤 · 0.9.155 줄 수 설정
            ev.accept()
            return
        if (not (ev.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)) and dy and ev.pixelDelta().isNull()
                and self.flow() == QtWidgets.QListView.TopToBottom and self.isWrapping()):   # 0.9.155 토론 #18: 목록 보기 = 옆으로 세로 줄 단위
            self._wacc += dy
            n = int(self._wacc / 120)
            if n:
                self._wacc -= n * 120
                self._wheel_cols(-n * wheel_rows())
            ev.accept()
            return
        super().wheelEvent(ev)

    def _col_lefts(self):
        """목록 보기 세로 줄들의 왼쪽 x (내용 기준, 차례로 커짐). 0.9.157 토론 #18 (System32 4,666개 휠 한 칸 2초 멈춤):
        이름마다 폭이 다른 목록 보기는 visualRect 한 번이 느림(약 0.4ms) → 전엔 휠마다 모든 줄을 이분 탐색(5천 번 넘게).
        이제 세로 줄마다 항목 수가 같다는 점(줄 높이 같음)을 써서, 필요한 줄만 그때 읽는 목록(_ColLefts)을 돌려줌.
        배치가 바뀌면(항목 수·막대 최대·창 크기·아이콘·글꼴) 새로 만듦. 줄당 개수가 안 맞으면 예전처럼 전부 계산."""
        m = self.model()
        n = m.rowCount() if m is not None else 0
        sb = self.horizontalScrollBar()
        key = (id(m), n, sb.maximum(), self.viewport().width(), self.viewport().height(),
               self.iconSize().width(), self.spacing(), self.font().key())
        c = getattr(self, "_cols_cache", None)
        if c is not None and self._cols_key == key and not c.broken:
            return c
        left = lambda i: self.visualRect(m.index(i, 0)).left() + sb.value()
        t0 = time.perf_counter()
        per = 0
        if n:
            L, lo, hi = left(0), 1, n
            while lo < hi:
                mid = (lo + hi) // 2
                if left(mid) > L:
                    hi = mid
                else:
                    lo = mid + 1
            per = lo
        c = _ColLefts(left, n, per)
        self._cols_key, self._cols_cache = key, c
        log.debug("목록 보기 줄 경계 준비: 항목 %d · 줄당 %d · 세로 줄 %d · %.1fms", n, per, len(c), (time.perf_counter() - t0) * 1000)
        return c

    def _col_lefts_full(self):
        """줄당 개수가 고르지 않을 때(예외) 쓰는 예전 방식 — 모든 줄 이분 탐색"""
        m = self.model()
        n = m.rowCount() if m is not None else 0
        off = self.horizontalScrollBar().value()
        left = lambda i: self.visualRect(m.index(i, 0)).left() + off
        cols, i = [], 0
        while i < n and len(cols) < 5000:
            L = left(i)
            cols.append(L)
            lo, hi = i + 1, n
            while lo < hi:
                mid = (lo + hi) // 2
                if left(mid) > L:
                    hi = mid
                else:
                    lo = mid + 1
            i = lo
        return cols

    def _wheel_cols(self, k):
        """목록 보기: k 세로 줄 (+ = 오른쪽). 줄 폭이 이름마다 달라 실제 줄 경계로 맞춤"""
        sb = self.horizontalScrollBar()
        if self.horizontalScrollMode() == QtWidgets.QAbstractItemView.ScrollPerItem:
            scroll_by(self, sb, k)   # 막대 값 = 줄 번호
            return
        base = scroll_base(self, sb)
        t0 = time.perf_counter()
        cols = self._col_lefts()
        if not len(cols):
            return
        def pick(cols):
            if k > 0:
                a = bisect.bisect_right(cols, base + 1)          # 처음으로 base+1 보다 큰 줄
                return cols[min(a + k, len(cols)) - 1] if a < len(cols) else sb.maximum()
            a = bisect.bisect_left(cols, base - 1)               # base-1 보다 작은 줄 개수
            return cols[max(0, a + k)] if a else 0
        tgt = pick(cols)
        if cols.broken:   # 줄당 개수가 안 맞음 → 예전 방식
            log.debug("목록 보기 줄당 개수 고르지 않음 → 전부 계산")
            cols = self._col_lefts_full()
            tgt = pick(cols)
        tgt = max(sb.minimum(), min(sb.maximum(), tgt))
        log.debug("목록 보기 휠 %+d줄 %d → %d (줄 %d개, %.1fms)", k, base, tgt, len(cols), (time.perf_counter() - t0) * 1000)
        scroll_by(self, sb, tgt - base)

    def paintEvent(self, ev):
        super().paintEvent(ev)
        if self._drop_row >= 0:
            p = QtGui.QPainter(self.viewport())
            _drop_paint(self, p, self.visualRect(self.model().index(self._drop_row, 0)))
            p.end()
        _paint_read_err(self)


def _setup_view(v, page):
    v.page = page
    v.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
    # F2(키표) + 선택된 항목을 천천히 한 번 더 클릭 → 이름 바꾸기 (탐색기와 같게)
    v.setEditTriggers(QtWidgets.QAbstractItemView.EditKeyPressed | QtWidgets.QAbstractItemView.SelectedClicked)
    v.setDragEnabled(True)
    v.setAcceptDrops(True)
    v.setDropIndicatorShown(False)
    if isinstance(v, QtWidgets.QTreeView):   # 열 제목 위로 끌어도 위로 스크롤
        for hw in (v.header(), v.header().viewport()):   # 끌기 이벤트는 헤더의 viewport 로 옴
            hw.setAcceptDrops(True)
            hw.installEventFilter(v)   # Qt 기본 얇은 상자 대신 _drop_paint 로 줄 전체 진하게
    v.setDragDropMode(QtWidgets.QAbstractItemView.DragDrop)
    v.setDefaultDropAction(Qt.CopyAction)
    v.setFrameShape(QtWidgets.QFrame.NoFrame)


# ================================================================ 탭 하나 = 폴더 보기
class Page(QtWidgets.QWidget):
    pathChanged = QtCore.Signal(str)
    status = QtCore.Signal(str)
    openInNewTab = QtCore.Signal(str)
    openLocation = QtCore.Signal(str, str)   # v0.9.94 Ctrl+Enter: 파일의 폴더 위치를 새 탭으로 (폴더, 고를 이름)
    lockedNav = QtCore.Signal(str, object)   # v0.9.95 잠긴 탭에서 다른 폴더로 가려 함 → 새 탭으로 (폴더, 고를 이름)
    lockChanged = QtCore.Signal()            # v0.9.95 탭 잠금이 바뀜 → 탭 글자(🔒) 다시
    navWaitDone = QtCore.Signal(int, bool, object)   # v0.9.96 응답 늦은 드라이브 확인 끝 (번호, 폴더인가, 이동 인자)
    fsizeFound = QtCore.Signal(int, str, object)   # (gen, 폴더 이름, 크기) — 폴더 크기 작업 스레드에서 (v0.9.89)
    typesChanged = QtCore.Signal()   # 빌드 17: 폴더를 다 읽음 → 형식 단추 줄 다시
    fsizeDone = QtCore.Signal(int)

    def __init__(self, path, mode="details", parent=None):
        super().__init__(parent)
        self.model_ = DirModel(self)
        self.sel = QtCore.QItemSelectionModel(self.model_)
        self.delegate = CheckDelegate(self.sel, self)
        self.path = ""
        self.mode = "details"
        self.back, self.fwd = [], []
        self.gen = 0
        self.active = False           # 화면에 보이는 탭인가 (감시 대상)
        self.pending_select = None    # 다음 읽기 후 선택할 이름
        self.new_from = None          # (그때 있던 이름들, 시각, 방식, 폴더) — 붙여넣기 등으로 새로 생긴 것 선택
        self.pending_edit = None      # 다음 읽기 후 이름편집 시작할 이름
        self.keep_sel = None
        self.reload_after_edit = False
        self.last_ms = 0.0
        self.scan_count = 0
        self.sig = ScanSignals()
        self.sig.done.connect(self._on_scanned)
        self._home_svn = FavSvnSig(self)   # 0.9.135 빌드 3 홈 폴더 SVN 표시 (즐겨찾기 바·탐색 창과 같은 FavSvnJob)
        self._home_svn.done.connect(self._home_svn_apply)
        SVN_SIG.changed.connect(self._home_svn_changed)
        self.sig.partial.connect(self._on_partial)
        self.sig.info.connect(self._on_info)
        self.sig.svn.connect(self._on_svn)
        self.fsizeFound.connect(self._on_fsize)
        self.fsizeDone.connect(self._on_fsize_done)
        self._fsize_job = None
        self.tab_color = ""   # 탭 색 (v0.9.89, labels.TAB_COLORS 이름 또는 '#rrggbb') — 탭 상태에 저장
        self.locked = False   # 탭 잠금 (v0.9.95, 사용자 의견 '토탈 커맨더처럼') — 다른 폴더는 새 탭으로, 탭 상태에 저장
        self._nav_wait = 0          # 응답 늦은 드라이브 기다림 번호 (v0.9.96) — 그사이 다른 곳으로 가면 버림
        self._pc_retry = 0          # 내 PC 에서 드라이브 정보가 늦을 때 다시 읽은 횟수 (v0.9.96)
        self.navWaitDone.connect(self._on_nav_wait)
        self.from_locked = False   # 잠긴 탭 때문에 열린 새 탭 — 다른 폴더로 갈 때까지 상태줄 앞에 안내
        self.search_info = ""
        self._token = [False]   # 진행 중인 읽기/찾기 취소용
        self.watcher = None
        self.watch_timer = QtCore.QTimer(self)
        self.watch_timer.setSingleShot(True)
        self.watch_timer.setInterval(WATCH_DELAY_MS)
        self.watch_timer.timeout.connect(self._watch_fire)
        self._watch_t = 0.0   # 0.9.173 빌드 6: 마지막 '바뀜 → 다시 읽기' 시각 (조용하다 처음 바뀐 건 바로, 연달아면 0.5초 묶음)

        self.tree = DetailView()
        self.tree.setHeader(HoverHeader(self.tree))
        self.tree.setModel(self.model_)
        self.tree.setSelectionModel(self.sel)
        self._spanned = []
        for sig in (self.model_.modelReset, self.model_.layoutChanged, self.model_.rowsInserted):
            sig.connect(self._span_groups)
        _setup_view(self.tree, self)
        self.tree.setItemDelegate(self.delegate)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.AscendingOrder)
        h = self.tree.header()
        h.setStretchLastSection(False)
        for c, w in enumerate(COL_WIDTH):   # 탐색기 기본 폭과 같게 (10/6 캡처 실측: 이름 322·날짜 145·유형 120·크기 80)
            h.resizeSection(c, w)
        h.setContextMenuPolicy(Qt.CustomContextMenu)   # v0.9.76: 머리글 우클릭 = 보일 열 고르기 (탐색기와 같게)
        h.customContextMenuRequested.connect(self._header_menu)
        h.sectionResized.connect(self._prop_resized)   # 0.9.147
        header_text_color(h)
        self.tree.setColumnHidden(4, True)   # '위치' 열 = 검색 결과에서만
        h.moveSection(h.visualIndex(10), 1)  # 상태 열은 탐색기처럼 이름 바로 오른쪽 (v0.9.94)
        h.moveSection(h.visualIndex(14), h.visualIndex(3))   # 0.9.138 빌드 4 특성 열 = 유형과 크기 사이
        self.apply_columns()
        self.tree.doubleClicked.connect(self._activate)

        self.icons = IconView()
        self.icons.setModel(self.model_)
        self.icons.setSelectionModel(self.sel)
        _setup_view(self.icons, self)
        self.icons.setItemDelegate(self.delegate)
        self.icons.setMovement(QtWidgets.QListView.Static)
        self.icons.setResizeMode(QtWidgets.QListView.Adjust)
        self.icons.setUniformItemSizes(True)
        self.icons.doubleClicked.connect(self._activate)

        self.stack = QtWidgets.QStackedLayout(self)
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self.tree)
        self.stack.addWidget(self.icons)

        self.model_.renamed.connect(lambda a, b: self.reload(reason="rename"))
        OWN_SIG.changed.connect(self._on_own_changed)   # 0.9.139 이슈 11
        HOME_SIG.ready.connect(self._on_home_ready)   # 0.9.184
        self.model_.rename_failed.connect(lambda p: QtCore.QTimer.singleShot(0, lambda: self._focus_failed(p)))   # 누른 다른 파일 선택이 끝난 뒤
        self.sel.selectionChanged.connect(lambda *_: self._emit_status())
        self.sel.selectionChanged.connect(self._unmark)   # 0.9.138 빌드 4: 선택이 풀린 줄은 ▶ 표시도 뗌
        self.set_mode(mode)
        self.navigate(path, record=False)

    def view(self):
        return self.stack.currentWidget()

    def _span_groups(self, *_):
        """날짜 묶음 제목 줄은 열 전체에 걸쳐 그림 (v0.9.90). 예전 줄 번호 풀고 새로"""
        rows = self.model_.rows
        root = QtCore.QModelIndex()
        for r in self._spanned:
            if r < len(rows):
                self.tree.setFirstColumnSpanned(r, root, False)
        self._spanned = [r for r, e in enumerate(rows) if is_group(e)] if self.model_.n_groups else []
        for r in self._spanned:
            self.tree.setFirstColumnSpanned(r, root, True)

    # ---------------------------------------------------------- 보기 방식
    def set_mode(self, mode):
        if mode not in MODE_PX:
            mode = "details"
        self.mode = mode
        pc = self.path == THIS_PC
        grp = mode == "details" or pc   # 날짜 묶음은 자세히 보기에서만 (v0.9.90) · 0.9.124 내 PC 는 타일·내용에서도 (탐색기처럼)
        if grp != self.model_.group_on:
            self.model_.group_on = grp
            if OPTS["date_groups"] or OPTS["type_groups"] or pc:
                self.model_.sort(self.model_.sort_col, self.model_.sort_order)
        px = MODE_PX[mode]
        self.model_.icon_px = px
        self.model_.thumbs_on = mode in THUMB_MODES and OPTS["thumbnails"]
        self.model_.thumb_px = int(round(px * (self.devicePixelRatioF() or 1.0)))
        if pc and mode != "details":   # 0.9.124 내 PC: 탐색기 '타일'(아이콘 보기)·'내용'(목록)처럼 — 그림은 CheckDelegate
            self.model_.icon_px = 48 if mode != "list" else 32
            self.model_.thumbs_on = False
        if mode == "details":
            self.stack.setCurrentWidget(self.tree)
        elif pc:
            v = self.icons
            if mode == "list":   # 내용: 한 줄씩 꽉 차게
                v.setViewMode(QtWidgets.QListView.ListMode)
                v.setFlow(QtWidgets.QListView.TopToBottom)
                v.setWrapping(False)
                v.setGridSize(QtCore.QSize())
                v.setSpacing(0)
                v.setIconSize(QtCore.QSize(32, 32))
            else:                # 타일 — 칸 크기는 항목마다(묶음 제목은 한 줄 전체), 격자 없이
                v.setViewMode(QtWidgets.QListView.IconMode)
                v.setFlow(QtWidgets.QListView.LeftToRight)
                v.setWrapping(True)
                v.setWordWrap(False)
                v.setSpacing(3)
                v.setGridSize(QtCore.QSize())
                v.setIconSize(QtCore.QSize(48, 48))
            v.setUniformItemSizes(False)
            v.setMovement(QtWidgets.QListView.Static)
            v.setDragEnabled(True)
            v.setDragDropMode(QtWidgets.QAbstractItemView.DragDrop)
            v.viewport().setAcceptDrops(True)   # 0.9.160 b1: setMovement(Static)·setViewMode 가 뷰포트 놓기 받기를 끔 → 바깥 끌기 X (사용자 11/29)
            v.setDefaultDropAction(Qt.CopyAction)
            self.stack.setCurrentWidget(v)
        else:
            v = self.icons
            v.setUniformItemSizes(True)   # 내 PC 타일에서 끈 것 되돌림
            if mode == "list":
                v.setViewMode(QtWidgets.QListView.ListMode)
                v.setFlow(QtWidgets.QListView.TopToBottom)
                v.setWrapping(True)
                v.setGridSize(QtCore.QSize())
                v.setSpacing(1)
                # 0.9.149 토론 #13: 같은 크기(uniformItemSizes)는 Qt 가 고른 한 항목(첫 이름)의 폭을 모두에 써서 긴 이름이 잘림
                # → 항목마다 크기, 세로 줄마다 그 줄에서 가장 긴 이름 폭 (탐색기 '목록'과 같게, 너무 긴 이름은 LIST_MAX_W 에서 … )
                v.setUniformItemSizes(False)
            elif mode == "small":
                v.setViewMode(QtWidgets.QListView.ListMode)
                v.setFlow(QtWidgets.QListView.LeftToRight)
                v.setWrapping(True)
                v.setGridSize(QtCore.QSize(200, 22))
                v.setSpacing(0)
            else:
                v.setViewMode(QtWidgets.QListView.IconMode)
                v.setFlow(QtWidgets.QListView.LeftToRight)
                v.setWrapping(True)
                v.setWordWrap(True)
                v.setSpacing(4)
                v.setGridSize(QtCore.QSize(max(px + 40, 90), px + 44))
            v.setWordWrap(mode not in ("list", "small"))
            v.setSelectionRectVisible(True)   # 0.9.175 빌드 9 토론 #31: 목록·작은 아이콘(ListMode)은 Qt 기본이 사각형 안 그림 → 끌어 고를 때 사각형 안 보였음
            v.setIconSize(QtCore.QSize(px, px))
            # v0.9.67: setMovement(Static)·setViewMode 가 Qt 안에서 '끌기'를 꺼 버림 → 아이콘·목록 보기에서 파일을 끌면
            # 끌기 대신 사각형 선택이 됨(10/24 사용자 제보 '하나 끌었는데 여러 개 선택', 재현: dragEnabled=False 실측). 다시 켬
            v.setMovement(QtWidgets.QListView.Static)   # 아이콘 자리 옮기기는 계속 막음
            v.setDragEnabled(True)
            v.setDragDropMode(QtWidgets.QAbstractItemView.DragDrop)
            # 0.9.160 b1: setMovement(Static)·setViewMode 가 뷰포트의 '놓기 받기'까지 끔 → 큰·아주 큰·목록·작은 아이콘에서
            # 바깥(엣지 다운로드 등) 끌기가 목록에 안 닿고 X (사용자 11/29 실측, 처음 켠 보통 아이콘만 됨). 다시 켬
            v.viewport().setAcceptDrops(True)
            v.setDefaultDropAction(Qt.CopyAction)
            self.stack.setCurrentWidget(v)
        self.model_.layoutChanged.emit()
        log.debug("보기 방식 %s path=%s", mode, self.path)

    def set_sort(self, col, order):
        self.tree.sortByColumn(col, order)   # 0.9.116: 옛 번호 변환(OLD_SORT)은 상태 복원에서만 (여기서 하면 별점 열 12 가 7 로 바뀜)  # 모델 정렬 + 머리글 표시 (숨긴 열이면 표시만 안 보임)

    def _vm_ok(self, path=None):
        path = self.path if path is None else path
        return bool(SETTINGS["folder_view_memory"]) and bool(path) and path != THIS_PC and not is_search(path)             and not archives.is_arc(path) and not devices.is_dev(path)

    def _vm_sorted(self, *_a):
        """정렬이 바뀜(머리글 누름·메뉴) → 이 폴더 정렬 기억 (복원·기억 적용 중엔 안 함)"""
        if getattr(self, "_vm_quiet", False):
            return
        QtCore.QTimer.singleShot(0, self, self._scroll_top)   # 0.9.186 빌드 2 (사용자 12/17): 정렬을 바꾸면 고른 파일과 상관없이 맨 위 (고른 것은 그대로). 0.9.143~185 는 고른 파일이 보이게 따라갔음
        self._vm_remember_sort()

    def _scroll_top(self):
        try:
            v = self.view()
            v.scrollToTop()
            if v is not self.tree:   # '목록' 보기는 옆으로 흐름
                v.horizontalScrollBar().setValue(v.horizontalScrollBar().minimum())
        except RuntimeError:
            pass

    def _vm_remember_sort(self):
        if getattr(self, "_vm_quiet", False):
            return
        if not self._vm_ok():
            self._vm_default_sort = (self.model_.sort_col, _ord(self.model_.sort_order))   # 내 PC·검색 결과 등 = 탭 기본 정렬
            return
        VIEWMEM.remember(self.path, sort=(self.model_.sort_col, _ord(self.model_.sort_order)))

    def apply_view_memory(self, path):
        """0.9.116: 기억한 폴더면 그 보기·정렬로, 아니면 칸의 기본 보기·이 탭의 기본 정렬로 (윈도우 탐색기처럼)"""
        if not SETTINGS["folder_view_memory"]:
            return
        mem = (VIEWMEM.get(path) if self._vm_ok(path) else None) or {}
        pane = getattr(self, "pane_ref", None)
        mode = mem.get("mode") or getattr(pane, "base_mode", None) or self.mode
        cur = (self.model_.sort_col, _ord(self.model_.sort_order))
        srt = tuple(mem["sort"]) if mem.get("sort") else getattr(self, "_vm_default_sort", (0, 0))
        self._vm_quiet = True
        try:
            if mode != self.mode:
                self.set_mode(mode)
                log.info("폴더 보기 %s 보기=%s (%s)", path, mode, "기억" if mem.get("mode") else "칸 기본")
            if (int(srt[0]), int(srt[1])) != cur:
                self.set_sort(int(srt[0]), Qt.SortOrder(int(srt[1])))
                log.info("폴더 보기 %s 정렬=%s (%s)", path, srt, "기억" if mem.get("sort") else "탭 기본")
        finally:
            self._vm_quiet = False

    def apply_columns(self):
        """보일 열 (전역 설정 columns, v0.9.76 머리글 우클릭). 위치(4)는 검색 결과에서만"""
        shown = set(SETTINGS["columns"])
        for c in OPT_COLS:
            if c != 10:
                self.tree.setColumnHidden(c, c not in shown)
        self.tree.setColumnHidden(4, not is_search(getattr(self, "path", "")))
        # 상태 열: 동기화 폴더(원드라이브 등) 안에서만, 설정 status_col 켬일 때 (탐색기와 같게 그 폴더에서만 보임)
        self.tree.setColumnHidden(10, not (SETTINGS["status_col"] and self.model_.cloud))
        # 0.9.147 윈도우 속성 열: 고른 수만큼 자리 보이기, 자리에 든 속성이 바뀌면 그 속성의 기억한 폭
        names = prop_names()
        slot = self.__dict__.setdefault("_prop_slot", {})
        h = self.tree.header()
        self._prop_resizing = True
        try:
            for i in range(propcols.MAX_COLS):
                c = PROP_BASE + i
                self.tree.setColumnHidden(c, i >= len(names))
                if i < len(names) and slot.get(i) != names[i]:
                    h.resizeSection(c, int((SETTINGS["prop_col_w"] or {}).get(names[i], 160)))
                    slot[i] = names[i]
        finally:
            self._prop_resizing = False

    def _prop_resized(self, c, _old, new):
        """속성 열 폭을 바꾸면 그 속성 이름으로 기억 (모든 탭·칸이 같은 폭)"""
        if c < PROP_BASE or getattr(self, "_prop_resizing", False) or new <= 10:
            return
        nm = prop_of(c)
        if nm:
            d = dict(SETTINGS["prop_col_w"] or {})
            if d.get(nm) != new:
                d[nm] = new
                SETTINGS["prop_col_w"] = d

    def _header_menu(self, pos):
        self.header_menu().exec(self.tree.header().mapToGlobal(pos))

    def header_menu(self):
        """머리글 우클릭 메뉴 (보일 열 고르기) — 띄우지 않고 만들기만 (시험에서도 씀)"""
        m = QtWidgets.QMenu(self)
        shown = set(SETTINGS["columns"])
        for c in OPT_COLS:
            a = m.addAction(T("상태 (원드라이브 등 동기화 폴더에서)") if c == 10 else COLS[c], lambda c=c: toggle_column(c))
            a.setCheckable(True)
            a.setChecked(bool(SETTINGS["status_col"]) if c == 10 else c in shown)
        a = m.addAction(COLS[0])   # 이름은 항상 (탐색기와 같게 끌 수 없음)
        a.setCheckable(True)
        a.setChecked(True)
        a.setEnabled(False)
        m.insertAction(m.actions()[0], a)
        # 0.9.147 윈도우 속성 열: 설명 묶음(메모·제목·주제·태그·만든 이) + 고른 다른 것 + 전체 목록에서 고르기
        m.addSection(T("파일 속성 열"))
        chosen = prop_names()
        for nm in propcols.COMMON + [x for x in chosen if x not in propcols.COMMON]:
            a = m.addAction(propcols.label(nm, COLS), lambda nm=nm: toggle_prop_col(nm))
            a.setCheckable(True)
            a.setChecked(nm in chosen)
        m.addAction(T("다른 열 더 고르기"), lambda: pick_prop_cols(self))
        m.addSeparator()   # 0.9.124
        mw = main_of(self)
        if mw is not None:
            m.addAction(mlabel(T("열 너비 자동 맞춤 (긴 이름도 다 보이게)"), "fit_columns"), lambda: mw.fit_columns(self))
        return m

    # ---------------------------------------------------------- 탭별 정렬·열 너비 (다시 켜도·자동 기록에서도 그대로)
    def view_state(self):
        h = self.tree.header()
        return {"sort": [self.model_.sort_col, int(self.model_.sort_order.value)],
                "cols": [h.sectionSize(c) for c in range(h.count())], "color": self.tab_color, "locked": self.locked}

    def set_locked(self, on):
        on = bool(on)
        if on != self.locked:
            self.locked = on
            log.info("탭 %s %s", "잠금" if on else "잠금 해제", self.path)
            self.lockChanged.emit()

    def apply_scroll_mode(self):
        """0.9.152 빌드 3: 부드러운 스크롤이 켜지면 줄 단위 스크롤(자세히·작은 아이콘)을 픽셀 단위로 — 끄면 원래대로"""
        for w in (self.tree, self.icons):
            if not hasattr(w, "_scroll_default"):
                w._scroll_default = w.verticalScrollMode()
            w.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel if SETTINGS["smooth_scroll"] else w._scroll_default)
            if not hasattr(w, "_hscroll_default"):   # 0.9.155 목록 보기(옆으로 넘김)도
                w._hscroll_default = w.horizontalScrollMode()
            w.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel if SETTINGS["smooth_scroll"] else w._hscroll_default)

    def apply_view_state(self, vs):
        if not vs:
            return
        if labels.tab_hex(vs.get("color")):   # 이름 또는 직접 고른 '#rrggbb' (v0.9.90)
            self.tab_color = vs["color"]
        if vs.get("locked"):
            self.set_locked(True)
        try:
            h = self.tree.header()
            old_default = {0: 280, 1: 125, 3: 85}    # v0.9.30 까지 기본 폭 → 손대지 않은 열이면 탐색기 기본 폭으로 (날짜가 길어져 잘리지 않게)
            new_default = {0: 322, 1: 145, 3: 80}
            for c, w in enumerate(vs.get("cols") or []):
                if c >= PROP_BASE:   # 0.9.147 속성 열 폭은 속성 이름으로 따로 기억 (prop_col_w)
                    break
                if c < h.count() and w > 10:
                    if old_default.get(c) == int(w):
                        w = new_default[c]
                    h.resizeSection(c, int(w))
            col, order = vs.get("sort") or [0, 0]
            col = OLD_SORT.get(int(col), int(col))   # 0.9.75 저장 번호 10~14 → 열 5~9
            if col >= PROP_BASE and not prop_of(col):   # 0.9.147 빈 속성 열 자리로 정렬돼 있었으면 이름순
                col, order = 0, 0
            if 0 <= col < h.count():
                self._vm_quiet = True
                try:
                    self.set_sort(int(col), Qt.SortOrder(int(order)))
                    self._vm_default_sort = (int(col), int(order))
                finally:
                    self._vm_quiet = False
        except Exception:
            log.exception("탭 정렬·열 너비 복원 실패 %s", vs)

    # ---------------------------------------------------------- 이동
    def navigate(self, path, record=True, select=None, force=False, checked=False):
        path = norm(path) or THIS_PC
        if ftpfs.is_url(path):   # 0.9.109 주소줄 ftp://사용자@서버/경로
            st, pth, pw0 = ftpfs.from_url(path)
            if pw0 is not None:
                try:
                    ftpfs.login(st, pw0)
                except Exception as ex:
                    self.status.emit(f"⚠ FTP: {ex}")
                    return False
            path = ftpfs.make(st, pth)
        if ftpfs.is_ftp(path) and not ftpfs.ready(ftpfs.split(path)[0]):   # 비밀번호 모름 → 연결 창
            r = ftpfs.login_dialog(self, ftpfs.split(path)[0], ftpfs.split(path)[1], SETTINGS["ftp_sites"])
            if not r:
                return False
            path = ftpfs.make(*r)
        if ftpfs.is_ftp(path):
            remember_ftp(ftpfs.split(path)[0])
        if archives.is_arc(path):   # 빌드 20 압축 안: 그 압축 파일이 있고 안쪽이 폴더일 때만
            ok = archives.is_dir(path) and archives.exists(path)
        else:
            ok = True if checked or path == THIS_PC or is_search(path) or devices.is_dev(path) else isdir_quick(path)   # checked = 뒤에서 이미 확인함
        if ok is None:
            # v0.9.96: 막 꽂은 외장하드처럼 응답이 늦은 드라이브 — 화면을 멈추지 않고 뒤에서 기다렸다가 이동
            # (전엔 os.path.isdir 에서 39.6초 '응답 없음', 11/5 사용자 제보·hang.log 확인)
            self._nav_wait += 1
            wid = self._nav_wait
            log.info("드라이브 응답 기다림 → 뒤에서 확인 후 이동 %s", path)
            self.status.emit(T("⏳ 드라이브가 응답하기를 기다리는 중: {0}").format(path))
            args = (path, record, select, force)

            def wait_dir():
                r = os.path.isdir(path)
                self.navWaitDone.emit(wid, r, args)
            threading.Thread(target=wait_dir, daemon=True).start()
            return False
        if not ok:
            log.info("이동 실패(폴더 아님) %s", path)
            self.status.emit(T('⚠ 폴더를 찾을 수 없습니다: {0}').format(path))
            return False
        if self.locked and not force and self.path and path != self.path:   # 잠긴 탭은 그 폴더에 그대로 → 새 탭으로 (v0.9.95)
            log.info("잠긴 탭 %s → 새 탭으로 %s", self.path, path)
            self.lockedNav.emit(path, select)
            return False
        if record and self.path and self.path != path:
            self.back.append(self.path)
            self.fwd.clear()
        old = self.path
        self.path = path
        self.pending_select = select
        if (old == THIS_PC) != (path == THIS_PC) and hasattr(self, "icons"):   # 0.9.124 내 PC 타일·내용 ↔ 보통 보기
            QtCore.QTimer.singleShot(0, lambda: self.set_mode(self.mode))
        if old != path:
            if old:
                self.from_locked = False
            self.model_.filter = ""   # 다른 폴더로 가면 빠른 필터 해제
            self.model_.hl, self.model_._hl_ok = "", None   # 강조 필터도 (0.9.162 빌드 9)
            self.model_.ext_filter = set()   # 형식 단추도 (빌드 17)
            self.model_.only = None   # 고른 것만 보기도 (0.9.127 빌드 5)
            if THUMBS is not None and old:
                THUMBS.drop_pending(old)   # 떠난 폴더의 아직 안 만든 미리보기 요청은 버림
        if self.active:
            self._watch(old, path)
        log.info("이동 %s -> %s", old, path)
        if old != path and path != THIS_PC and not is_search(path) and not archives.is_arc(path) and not devices.is_dev(path):
            FRECENT.visit(path)   # 0.9.116 자주 간 폴더
        if old != path:
            self.apply_view_memory(path)   # 0.9.116 폴더마다 보기 기억
            self.git_branch = None   # 새 폴더의 Git 상태가 올 때까지 가지 이름 지움
        self.pathChanged.emit(path)
        if old and old != path:   # 0.9.127 빌드 5 두 칸 같이 이동
            mw = main_of(self)
            if mw is not None and getattr(mw, "sync_pair", None):
                mw.sync_follow(self, old, path)
        self.reload(reason="nav")
        return True

    def _on_nav_wait(self, wid, ok, args):
        if wid != self._nav_wait:
            return   # 그사이 다시 기다리기 시작함
        path, record, select, force = args
        log.info("드라이브 응답 옴 %s → %s", path, "이동" if ok else "폴더 아님")
        if ok:
            self.navigate(path, record, select, force, checked=True)
        else:
            self.status.emit(T('⚠ 폴더를 찾을 수 없습니다: {0}').format(path))

    def go_back(self):
        if self.back and self.locked:   # 잠긴 탭: 기록은 그대로 두고 그 폴더를 새 탭으로
            return self.navigate(self.back[-1], record=False)
        if self.back:
            cur = self.path
            p = self.back.pop()
            self.fwd.append(cur)
            self.navigate(p, record=False, select=os.path.basename(cur) if os.path.dirname(cur) == p else None)
        elif not self.locked:   # 0.9.163 빌드 5: 뒤로 기록이 없으면(새 탭·4Dir 다시 켬) 상위 폴더로 (사용자 11/30 '뒤로 = 상위 폴더 갈 때 안 됨')
            log.info("뒤로 기록 없음 → 상위 폴더로 (%s)", self.path)
            self.go_up()

    def go_fwd(self):
        if self.fwd and self.locked:
            return self.navigate(self.fwd[-1], record=False)
        if self.fwd:
            self.back.append(self.path)
            self.navigate(self.fwd.pop(), record=False)

    def go_up(self):
        if self.path == THIS_PC or is_home(self.path):
            return
        if devices.is_dev(self.path):   # 휴대폰: 셸 부모 (맨 위면 내 PC)
            self.navigate(devices.parent_of(self.path) or THIS_PC, select=devices.name_of(self.path))
            return
        if archives.is_arc(self.path):   # 압축 안: 한 단계 위 (맨 위면 압축 파일이 있는 폴더, 그 파일 고름)
            self.navigate(archives.parent_of(self.path), select=archives.name_of(self.path))
            return
        parent = os.path.dirname(self.path.rstrip("\\"))
        if not parent or parent == self.path or (len(self.path) <= 3 and self.path.endswith(":\\")):
            self.navigate(THIS_PC, select=self.path)
        else:
            self.navigate(parent, select=os.path.basename(self.path.rstrip("\\")))

    # ---------------------------------------------------------- 읽기
    def editing(self):
        return self.view().state() == QtWidgets.QAbstractItemView.EditingState

    def reload(self, reason="manual"):
        if reason in ("key", "menu", "button") and self.path:   # 0.9.168 빌드 1 이슈 30: F5·새로 고침은 탐색 창의 그 폴더도 (탐색기처럼)
            TREE_SIG.changed.emit([self.path])
        # 이름 편집 중에 목록을 새로 읽으면 편집창이 닫힘 → 편집 끝날 때까지 미룸
        if self.editing():
            self.reload_after_edit = True
            log.debug("읽기 보류(이름 편집 중) reason=%s", reason)
            return
        if self.keep_sel is None and self.model_.path == self.path:
            self.keep_sel = self._sel_snapshot()
        self.gen += 1
        self.scan_reason = reason   # 0.9.139 다시 정렬할지 판단 (KEEP_ORDER_REASONS)
        self.scan_count += 1
        if self._fsize_job is not None:   # 폴더 크기 재던 것 중단 (다 읽으면 다시)
            self._fsize_job.cancel()
            self._fsize_job = None
        log.debug("읽기 요청 gen=%d reason=%s path=%s", self.gen, reason, self.path)
        self._token[0] = True               # 이전 찾기 취소
        self._token = tok = [False]
        srch = is_search(self.path)
        self.tree.setColumnHidden(4, not srch)   # '위치' 열은 검색 결과에서만
        if srch:
            content_hits_prune()   # 0.9.178 빌드 2: 옛 검색의 내용 조각 정리 (열린 검색 탭 것은 둠)
            self.search_info = T("읽는 중…") if is_home(self.path) else T("찾는 중…")
            if parse_search(self.path)[1]:      # 폴더 아래 찾기: 중간 결과를 바로 채우므로 먼저 비움
                self.keep_sel = None
                self.model_.set_entries(self.path, [])
                self.read_err_msg = T("찾는 중…")   # 0.9.189: 빈 화면 대신
            self._emit_status()
        POOL.start(ScanJob(self.gen, self.path, self.sig, cancel=lambda: tok[0]))

    def _on_home_ready(self):
        if self.active and is_home(self.path):
            self.reload("home-late")

    def _home_svn_start(self):
        paths = [e[5] for e in self.model_.all if e[1] and e[5]]
        if OPTS["svn_status"] and paths:
            POOL.start(FavSvnJob(paths, self._home_svn.done))

    def _home_svn_apply(self, st):
        if not is_home(self.path):
            return
        self.model_.svn = st
        log.info("홈 SVN 표시 %d개", len(st))
        if self.model_.rows:
            self.model_.dataChanged.emit(self.model_.index(0, 0), self.model_.index(len(self.model_.rows) - 1, 0), [Qt.DecorationRole])

    def _home_svn_changed(self, root):
        if is_home(self.path):
            rc = os.path.normcase(root)
            if any(os.path.normcase(e[5] or "").startswith(rc) for e in self.model_.all if e[1]):
                self._home_svn_start()

    def _sel_snapshot(self):
        cur = self.view().currentIndex()
        return (self.selected_names(), self.view().verticalScrollBar().value(),
                self.model_.rows[cur.row()][0] if cur.isValid() and cur.row() < len(self.model_.rows) else None,
                cur.row() if cur.isValid() else -1)

    def cancel_jobs(self):
        self._token[0] = True
        if self._fsize_job is not None:
            self._fsize_job.cancel()

    def _on_partial(self, gen, rows):
        if gen == self.gen:
            self.model_.append_rows(rows)
            self.search_info = T('찾는 중… {0:,}개').format(len(self.model_.all))
            self._emit_status()

    def _on_info(self, gen, text):
        if gen == self.gen:
            self.search_info = text

    def _read_err_ui(self, path, err, entries):
        """0.9.187 빌드 3: 폴더를 못 읽었을 때. 없어진 폴더(옮겨짐·지워짐, WinError 2·3) → 탐색기처럼 남아 있는 상위 폴더로 옮김(True).
        접근 거부 등 → 목록 가운데에 까닭(read_err_msg). 잘 읽히면 지움"""
        old = getattr(self, "read_err_msg", "")
        self.read_err_msg = ""
        if is_search(path) and not err and not is_home(path) and not self.model_.all:   # 0.9.189 하위 폴더에도 없음
            q, f = parse_search(path)
            if f and q != FLAT_Q:
                self.read_err_msg = T("하위 폴더에도 없습니다: {0}").format(q)
                self.view().viewport().update()
                return False
        if not err or entries or is_search(path) or is_home(path) or path == THIS_PC:
            if old:
                self.view().viewport().update()
            return False
        if "[WinError 2]" in err or "[WinError 3]" in err:
            cur = path.rstrip("\\")
            for _ in range(40):
                up = os.path.dirname(cur)
                if not up or up == cur:
                    break
                cur = up
                if os.path.isdir(cur):
                    log.info("읽던 폴더가 없어짐 → 상위 폴더로 %s → %s", path, cur)
                    self.navigate(cur, select=os.path.basename(path.rstrip("\\")))
                    main = main_of(self)
                    if main is not None:
                        main.show_notice(T("폴더가 없어져(옮겨지거나 지워짐) 상위 폴더로 왔습니다: {0}  ✕").format(path), sticky=False, ms=10000)
                    return True
            self.read_err_msg = T("폴더를 찾을 수 없습니다 (옮겨지거나 지워졌을 수 있습니다)")
        elif "[WinError 5]" in err:
            self.read_err_msg = T("이 폴더를 읽을 수 없습니다: 접근 권한이 없습니다") + "\n" + T("(다른 사람이 옮기거나 지우는 중일 수도 있습니다)")
        else:
            self.read_err_msg = T("이 폴더를 읽을 수 없습니다: {0}").format(err)
        log.info("빈 목록에 안내 %s : %s", path, self.read_err_msg.replace("\n", " "))
        self.view().viewport().update()
        return False

    def _on_scanned(self, gen, path, entries, ms, err):
        if gen != self.gen:
            return  # 이미 다른 폴더로 이동함
        self.last_ms = ms
        if err:
            log.warning("읽기 에러 %s : %s", path, err)
            self.status.emit(f"⚠ {err}")
        if self._read_err_ui(path, err, entries):
            return
        if not OPTS["show_hidden"]:
            entries = [e for e in entries if not (e[4] & HIDDEN_MASK)]
        log.info("읽기 완료 path=%s n=%d %.1fms", path, len(entries), ms)
        if path == THIS_PC:   # v0.9.96: 막 꽂은 드라이브는 이름·아이콘이 늦게 옴(시간 초과 → 폴더 그림) → 5·10·15·20초 뒤 다시
            late = [e[0] for e in entries if e[6] is None]
            if late and self._pc_retry < 4:
                self._pc_retry += 1
                log.info("내 PC 드라이브 정보 늦음 %s → %d초 뒤 다시 읽기 (%d번째)", late, 5 * self._pc_retry, self._pc_retry)
                QtCore.QTimer.singleShot(5000 * self._pc_retry, lambda: self.path == THIS_PC and self.reload(reason="pc_retry"))
            elif not late:
                self._pc_retry = 0
        keep = self.keep_sel if self.model_.path == path else None
        if keep is not None and self.model_.rows:
            # 읽는 동안 사용자가 고른 것(예: 이름 바꾸고 바로 다른 파일 클릭)을 살림 — 요청 때가 아니라 지금 선택 기준
            keep = self._sel_snapshot()
        self.keep_sel = None
        if is_search(path) and parse_search(path)[1]:
            self.model_.sort(self.model_.sort_col, self.model_.sort_order)   # 폴더 아래 찾기: 다 모은 뒤 정렬
        else:
            no_sort = (not SETTINGS["auto_resort"] and getattr(self, "scan_reason", "") in KEEP_ORDER_REASONS
                       and self.model_.path == path and path != THIS_PC and not is_search(path) and not is_home(path))
            if no_sort:
                log.info("다시 정렬 안 함(설정) reason=%s", self.scan_reason)
            self.model_.set_entries(path, entries, keep_order=no_sort)
            if is_home(path):
                self._home_svn_start()
            self.apply_columns()   # 상태 열: 동기화 폴더에서만 (v0.9.94)
            if is_search(path) and not entries and not err and not tags.is_view(parse_search(path)[0]) and not is_home(path):   # 0.9.110: 빈 태그·그룹엔 검색 범위 안내 안 함
                # 빠른 검색 0개: 네트워크·구글드라이브 등은 처음엔 검색 범위 밖이라 '고장'처럼 보임 → 이유와 범위 설정 안내 (v0.9.68, 10/29)
                main = main_of(self)
                log.info("전체 검색 0개 '%s' → 범위 안내", parse_search(path)[0])
                miss = []
                try:
                    if main is not None and SETTINGS["content_search"]:   # 0.9.178 빌드 2: '문서 내용 결과' 가 꺼져 있으면 윈도우 색인을 안 읽음
                        miss = winsearch.missing(main.search_roots_enabled())
                except Exception:
                    log.debug("윈도우 색인 빠진 곳 확인 실패", exc_info=True)
                if main is not None and miss:   # 0.9.150 빌드 4: 내용 검색이 안 되는 드라이브가 있으면 그걸 먼저 알림 (사용자 11/25 G: 메모장 내용 못 찾음)
                    log.info("  내용 검색 안 되는 곳(윈도우 색인 없음) %s → 안내", miss)
                    main.show_notice(T("'{0}' 을(를) 찾지 못했습니다. 파일 내용 검색이 안 되는 곳이 있습니다 (윈도우 색인에 없음): {1}  ✕")
                                     .format(parse_search(path)[0], "  ".join(m.rstrip("\\") for m in miss)), sticky=False, ms=12000,
                                     action=(T("내용 검색에도 넣기…"), main.open_search_roots))
                elif main is not None:
                    main.show_notice(T("'{0}' 을(를) 찾지 못했습니다. 네트워크·구글드라이브 같은 곳은 처음엔 검색 범위에 없습니다  ✕")
                                     .format(parse_search(path)[0]), sticky=False, ms=12000,
                                     action=(T("검색 범위 설정…"), main.open_search_roots))
        names = {e[0]: i for i, e in enumerate(self.model_.rows)}
        v, sm = self.view(), self.sel
        if self.pending_edit and self.pending_edit in names:
            idx = self.model_.index(names[self.pending_edit], 0)
            v.setCurrentIndex(idx)
            v.scrollTo(idx)
            v.edit(idx)
        elif self.pending_select and self.pending_select in names:
            idx = self.model_.index(names[self.pending_select], 0)
            v.setCurrentIndex(idx)
            v.scrollTo(idx, QtWidgets.QAbstractItemView.PositionAtCenter)
        elif self.new_from is not None and time.time() - self.new_from[1] < 30 and \
                os.path.normcase(self.new_from[3]) == os.path.normcase(path) and \
                [n for n in names if n not in self.new_from[0] and not n.startswith(GROUP_MARK)]:
            # 0.9.175 빌드 3 (12/10 중국 사용자 '새 폴더 만들면 이름 바꾸기 상태가 안 됨'): 날짜 묶음 제목 줄(今天 등)도 새로 생긴 것으로 세어 2개 → 이름 편집 안 됐음
            # ★붙여넣은 그 폴더에서만 (10/13: 같은 이름 덮어쓰기라 새 것이 없으면 기다림이 남아, 30초 안에 다른 폴더로 들어가면 전부 선택됐음)
            # 붙여넣기·끌어 놓기·다른 칸으로 보내기 → 새로 생긴 것을 선택 (탐색기와 같게)
            new = [n for n in names if n not in self.new_from[0] and not n.startswith(GROUP_MARK)]
            edit = len(self.new_from) > 2 and self.new_from[2] == "edit" and len(new) == 1
            self.new_from = None
            if edit:   # 새로 만들기로 생긴 것 → 이름 편집
                idx = self.model_.index(names[new[0]], 0)
                v.setCurrentIndex(idx)
                v.scrollTo(idx)
                v.edit(idx)
                log.info("새로 생긴 것 이름 편집 %s", new[0])
                self.pending_edit = self.pending_select = None
                self._emit_status()
                self.refresh_svn(entries)
                self._start_fsize()
                return
            sm.clearSelection()
            for n in new:
                sm.select(self.model_.index(names[n], 0), QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows)
            first = self.model_.index(min(names[n] for n in new), 0)
            sm.setCurrentIndex(first, QtCore.QItemSelectionModel.NoUpdate)
            v.scrollTo(first)
            log.info("새로 생긴 것 선택 %d개 %s", len(new), new[:3])
        elif keep:
            selnames, scroll, cur, cur_row = keep
            hit = 0
            for n in selnames:
                if n in names:
                    hit += 1
                    sm.select(self.model_.index(names[n], 0),
                              QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows)
            if cur in names:
                sm.setCurrentIndex(self.model_.index(names[cur], 0), QtCore.QItemSelectionModel.NoUpdate)
            elif selnames and not hit and cur_row >= 0 and self.model_.rows:
                # 고른 것이 지워짐 → 그 자리(다음) 항목 선택 (탐색기와 같게)
                i = self.model_.index(min(cur_row, len(self.model_.rows) - 1), 0)
                sm.setCurrentIndex(i, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
            v.verticalScrollBar().setValue(scroll)
        elif self.model_.rows:
            sm.setCurrentIndex(self.model_.index(0, 0), QtCore.QItemSelectionModel.NoUpdate)
        self.pending_edit = self.pending_select = None
        self._emit_status()
        self.refresh_svn(entries)
        self._start_fsize()
        self.typesChanged.emit()

    # ---------------------------------------------------------- 폴더 크기 (v0.9.89 사용자 11/4)
    def _start_fsize(self):
        """하위 폴더 크기를 뒤에서 재서 크기 칸에 하나씩 (네트워크 드라이브는 안 함). 잰 값은 5분 기억"""
        if self._fsize_job is not None:
            self._fsize_job.cancel()
            self._fsize_job = None
        p = self.path
        if not SETTINGS["folder_size"] or p == THIS_PC or is_search(p) or devices.is_dev(p) or archives.is_arc(p) or foldersize.is_remote(p):
            return
        names = [e[0] for e in self.model_.all if e[1] and not e[5]]
        if not names:
            return
        gen = self.gen
        self._fsize_job = foldersize.Job(p, names, lambda n, sz, g=gen: self.fsizeFound.emit(g, n, sz),
                                         lambda g=gen: self.fsizeDone.emit(g))
        self._fsize_job.start()

    def _on_fsize(self, gen, name, size):
        """0.9.166 빌드 3 (토론 #27 WinSxS 시작 15초 멈춤): 결과 1개마다 전체 목록을 두 번 훑던 것(17,103 × 17,105) →
        모아 두었다가 0.1초마다 한 번에 넣음 (목록 한 번 훑기 + 크기 칸 dataChanged 한 번)"""
        if gen != self.gen:
            return
        pend = getattr(self, "_fsize_pend", None)
        if pend is None or pend[0] != gen:
            pend = self._fsize_pend = [gen, {}]
        pend[1][name] = size
        t = getattr(self, "_fsize_timer", None)
        if t is None:
            t = self._fsize_timer = QtCore.QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._fsize_flush)
        if not t.isActive():
            t.start(100)

    def _fsize_flush(self):
        pend, self._fsize_pend = getattr(self, "_fsize_pend", None), None
        if not pend or pend[0] != self.gen or not pend[1]:
            return
        got, t0 = pend[1], time.time()
        for e in self.model_.all:
            if e[1] and e[0] in got:
                e[2] = got[e[0]]
        for e in self.model_.rows:   # 보이는 줄이 다른 목록(묶음 등)이어도 같은 값
            if e[1] and e[0] in got:
                e[2] = got[e[0]]
        n = len(self.model_.rows)
        if n:
            self.model_.dataChanged.emit(self.model_.index(0, 3), self.model_.index(n - 1, 3), [Qt.DisplayRole])
        dt = time.time() - t0
        if dt > 0.05:
            log.info("폴더 크기 %d개 한 번에 넣음 %.0fms (목록 %d줄)", len(got), dt * 1000, n)

    def _on_fsize_done(self, gen):
        self._fsize_job = None
        self._fsize_flush()   # 0.9.166 빌드 3: 남은 것 먼저 넣고 (크기순 다시 정렬 전에)
        if gen == self.gen and self.model_.sort_col == 3:   # 크기순이면 다 잰 뒤 한 번 다시 정렬
            self.model_.sort(3, self.model_.sort_order)

    # ---------------------------------------------------------- SVN 상태 (TortoiseSVN 겹침 아이콘 대신 장부 직접 읽기)
    def refresh_svn(self, entries=None):
        p = self.path
        if not OPTS["svn_status"] or p == THIS_PC or is_search(p) or devices.is_dev(p) or archives.is_arc(p) or not os.path.isdir(p):
            if self.model_.svn:
                self.model_.svn = {}
                self.view().viewport().update()
            return
        names = [(e[0], bool(e[1])) for e in (entries if entries is not None else self.model_.all)]
        self.svn_root = None
        POOL.start(SvnJob(self.gen, p, names, self.sig))

    def _on_svn(self, gen, path, st):
        if gen != self.gen or path != self.path:
            return
        self.svn_pending = bool(st.pop("\0pending", False))
        self.git_branch = st.pop("\0branch", None)   # 0.9.116 Git 가지 이름 (상태줄)
        self.model_.svn = st
        self._emit_status()
        root = svnstat.wc_root(path) if st and not self.git_branch else None
        self.svn_root, self.svn_mtime = root, (svnstat.wc_db_mtime(root) if root else 0.0)
        self.view().viewport().update()

    def svn_changed(self):
        """커밋·업데이트는 이 폴더 파일이 아니라 장부(wc.db)만 바꿈 → 창이 다시 활성화될 때 장부 시각으로 확인"""
        r = getattr(self, "svn_root", None)
        if r and OPTS["svn_status"] and svnstat.wc_db_mtime(r) != self.svn_mtime:
            log.info("SVN 장부 바뀜 → 상태 다시 읽음 %s", self.path)
            self.refresh_svn()

    def set_ext_filter(self, kinds):
        """형식 단추 (빌드 17): kinds = {'.jpg', '/'(폴더) …}, 빈 것 = 전체"""
        self.model_.ext_filter = set(kinds)
        self.model_.set_filter(self.model_.filter)   # 0.9.168 빌드 2: 강조 필터 방식은 모델을 다시 안 걸러서 형식 단추가 안 먹었음(12/5 중국 사용자 보고)
        self.set_filter(self.model_.filter)
        log.info("형식 거르기 %s → %d/%d", sorted(kinds) or "전체", self.model_.count(), len(self.model_.all))

    def set_filter(self, text):
        if SETTINGS["filter_hl"]:   # 0.9.162 빌드 9 토론 #22: 강조 — 줄은 그대로, 맞는 것만 색칠 + 처음 맞는 줄로
            if self.model_.filter:
                self.model_.set_filter("")
            self.model_.set_hl(text)
            ok = self.model_._hl_ok
            r = next((i for i, e in enumerate(self.model_.rows) if ok(e)), -1) if ok else -1
            log.debug("강조 필터 '%s' → %d/%d", text, self.model_.hl_count(), len(self.model_.rows))
            if r >= 0:
                ix = self.model_.index(r, 0)
                self.sel.setCurrentIndex(ix, QtCore.QItemSelectionModel.NoUpdate)
                self.view().scrollTo(ix)
            self._emit_status()
            return
        if self.model_.hl:
            self.model_.set_hl("")
        self.model_.set_filter(text)
        log.debug("빠른 필터 '%s' → %d/%d", text, len(self.model_.rows), len(self.model_.all))
        if self.model_.rows:
            self.sel.setCurrentIndex(self.model_.index(0, 0), QtCore.QItemSelectionModel.NoUpdate)
        self._emit_status()

    def _emit_status(self):
        n = self.model_.count()
        sr = self.selected_rows()
        s = len(sr)
        txt = T('{0:,}개 항목').format(n)   # 탐색기 상태줄과 같은 말 (읽기 ms 는 상태줄 풍선 도움말로)
        if is_home(self.path):   # 0.9.134
            txt = "⌂ " + T("홈") + f": {self.search_info}"
        elif is_search(self.path):
            q, f = parse_search(self.path)
            txt = f"🔎 '{q}'" + (T(' ({0} 아래)').format(f) if f else T(" (전체)")) + f": {self.search_info}"
        elif self.model_.filter:
            txt = T("필터 '{0}': {1:,} / 전체 {2:,}개").format(self.model_.filter, n, len(self.model_.all))
        elif self.model_.hl.strip():   # 0.9.162 빌드 9 강조 필터
            txt = T("강조 '{0}': {1:,}개 맞음 / 전체 {2:,}개").format(self.model_.hl, self.model_.hl_count(), n)
        elif getattr(self.model_, "ext_filter", None):
            txt = T("형식 {0}: {1:,} / 전체 {2:,}개").format(" · ".join(kind_label(k) for k in sorted(self.model_.ext_filter)), n, len(self.model_.all))
        if s:
            txt += T('    {0:,}개 항목 선택함').format(s)
            fs = [self.model_.rows[r][2] for r in sr if not self.model_.rows[r][1] and self.model_.rows[r][2] >= 0]
            if fs:   # 탐색기처럼 선택한 파일들 크기 합 (폴더는 빼고)
                txt += "  " + size_short(sum(fs))
        self.status_tip = T('읽기 {0:.0f}ms').format(self.last_ms)
        if getattr(self, "svn_pending", False):
            txt += T("   |   SVN 확인 중…")
        if getattr(self, "git_branch", None):
            txt += "   |   " + T("Git 가지: {0}").format(self.git_branch)
        self.status.emit(txt)

    def editor_closed(self):
        if self.reload_after_edit:
            self.reload_after_edit = False
            self.reload(reason="after-edit")

    # ---------------------------------------------------------- 감시 (보이는 탭만)
    def set_active(self, on):
        if on == self.active:
            return
        self.active = on
        if on:
            self._watch(None, self.path)
            self.reload(reason="show")  # 숨어 있던 사이 바뀐 것 반영
        else:
            self._watch(self.path, None)
            self.watch_timer.stop()

    def _watch(self, old, new):
        if self.watcher is None:
            self.watcher = QtCore.QFileSystemWatcher(self)
            self.watcher.directoryChanged.connect(self._on_dir_changed)
        if self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())
        if new and new != THIS_PC and not is_search(new) and not devices.is_dev(new) and not archives.is_arc(new):   # 휴대폰·압축은 감시 못 함 → F5
            self.watcher.addPath(new)
            m = main_of(self)
            if m is not None:
                m.note_drive(new)   # v0.9.96 꺼내기 전에 감시를 풀 수 있게
        log.debug("감시 %s -> %s", old, new)

    def _on_own_changed(self, dirs, why):
        """0.9.139 이슈 11: 4Dir 자체 작업 → 보고 있는 폴더면 다시 읽음 (외부 변경 반영 설정과 상관없이)"""
        try:
            if not self.path or self.path == THIS_PC or is_search(self.path):
                return
            if os.path.normcase(os.path.normpath(self.path)) in dirs:
                log.info("자체 작업(%s) 반영 → 바로 다시 읽기 %s", why, self.path)
                self.watch_timer.start(0)   # 0.9.173 빌드 6 (12/8 사용자 '복붙·삭제 때 탐색기보다 늦게 뜸'): 0.5초를 처음부터 다시 기다리던 것(약 0.9초 늦음) → 바로
        except RuntimeError:   # 칸이 닫힘
            pass

    def _on_dir_changed(self, p):
        log.debug("변경감지 %s", p)
        if not SETTINGS["auto_refresh"]:   # 0.9.137 빌드 2 → 0.9.139: 다른 프로그램 변경 반영 끔 (4Dir 작업은 OWN_SIG 로 반영)
            log.debug("외부 변경 반영 꺼짐 — 다시 읽지 않음 %s", p)
            return
        if not self.watch_timer.isActive():
            gap = (time.monotonic() - self._watch_t) * 1000
            # 0.9.173 빌드 6: 조용하다 처음 바뀐 것 = 0.05초 뒤 (탐색기처럼 바로), 연달아 바뀌는 중 = 지난 읽기부터 0.5초 간격 (큰 복사 때 너무 자주 안 읽게)
            self.watch_timer.start(50 if gap >= WATCH_DELAY_MS else max(50, int(WATCH_DELAY_MS - gap)))

    def _watch_fire(self):
        self._watch_t = time.monotonic()
        self.reload(reason="watch")

    # ---------------------------------------------------------- 선택
    def _focus_failed(self, path):
        """0.9.136 이름 바꾸기 실패(이름 겹침 등) → 이름을 바꾸려던 그 파일만 골라 보여 줌"""
        try:
            k = os.path.normcase(path)
            m = self.model_
            r = next((i for i, e in enumerate(m.rows) if not is_group(e) and os.path.normcase(m.full(e)) == k), None)
            if r is None:
                log.info("이름 바꾸기 실패 → 그 파일이 목록에 없음 %s", path)
                return
            idx = m.index(r, 0)
            self.sel.setCurrentIndex(idx, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
            self.view().scrollTo(idx)
            self.view().setFocus()
            log.info("이름 바꾸기 실패 → 그 파일 다시 고름 %s (줄 %d)", os.path.basename(path), r)
        except RuntimeError:
            pass

    def selected_rows(self):
        return sorted({i.row() for i in self.sel.selectedIndexes() if i.row() < len(self.model_.rows)})

    def selected_names(self):
        return [self.model_.rows[r][0] for r in self.selected_rows()]

    def selected_paths(self):
        return [self.model_.full(self.model_.rows[r]) for r in self.selected_rows()]

    # ---------------------------------------------------------- 열기
    def _activate(self, idx):
        if not idx.isValid():
            return
        e = self.model_.rows[idx.row()]
        if is_group(e):
            return
        fp = self.model_.full(e)
        if e[1]:
            self.navigate(fp)
            return
        if archives.is_arc(fp):   # 빌드 20 압축 안 파일: 임시 폴더에 풀어서 엶
            self.status.emit(T("압축에서 꺼내는 중: {0}").format(e[0]))
            real = self._arc_real([fp]) or []   # 0.9.144 빌드 4: 진행 창·취소 (화면 안 멈춤)
            if real:
                log.info("압축 안 파일 열기 %s → %s", fp, real[0])
                try:
                    open_file(real[0])
                except OSError as ex:
                    self.status.emit(f"⚠ {ex}")
            return
        if SETTINGS["arc_browse"] and archives.is_archive_file(fp) and os.path.isfile(fp):   # 압축 파일 → 4Dir 안에서 폴더처럼 (설정에서 끔)
            log.info("압축 파일 안으로 %s", fp)
            self.navigate(archives.make(fp))
            return
        if devices.is_dev(fp):   # 휴대폰 안 파일: 임시 폴더로 받아서 엶 (탐색기와 같게)
            self.status.emit(T("휴대폰에서 받는 중: {0}").format(e[0]))
            devices.open_file(self.hwnd(), fp, e[0],
                              done=lambda ok, err, loc: DEV_SIG.done.emit("", ok, err or "", ""))
            return
        if fp.lower().endswith(".lnk"):   # 폴더 바로 가기 → 탐색기처럼 이 칸에서 그 폴더로 (v0.9.55, 사용자 요청)
            tgt = os.path.expandvars(shellops.link_target(fp))
            if tgt and os.path.isdir(tgt):
                log.info("폴더 바로 가기 %s → %s", fp, tgt)
                self.navigate(tgt)
                return
            log.info("바로 가기 대상이 폴더 아님(%s) → 윈도우로 열기", tgt or "경로 없음")
        log.info("파일 열기 %s", fp)
        LAST_OPEN["t"] = time.time()   # 0.9.164 빌드 1 진단: 이름 고치기가 열기 직후 켜지는지
        try:
            open_file(fp)
        except OSError as ex:
            log.warning("열기 실패 %s : %s", fp, ex)
            self.status.emit(f"⚠ {ex}")

    def open_selected(self):
        rows = self.selected_rows()
        cur = self.view().currentIndex()
        if not rows and cur.isValid():
            rows = [cur.row()]
        if len(rows) == 1:
            self._activate(self.model_.index(rows[0], 0))
        else:
            for r in rows:
                if not self.model_.rows[r][1]:
                    self._activate(self.model_.index(r, 0))

    # ---------------------------------------------------------- 파일 작업
    def hwnd(self):
        return int(self.window().winId())

    def _arc_real(self, ps):
        """압축 안 항목 → 임시 폴더에 푼 진짜 경로 (보통 경로는 그대로). 실패·취소하면 None
        0.9.144 빌드 4: 꺼내기는 일꾼 스레드 + 진행 창(취소) — 전엔 화면 스레드에서 풀어 큰 압축이면 '응답 없음'(사용자 11/22)"""
        if not any(archives.is_arc(p) for p in ps):
            return ps
        self.status.emit(T("압축에서 꺼내는 중… {0}개").format(len(ps)))
        arcs = [p for p in ps if archives.is_arc(p)]
        try:
            real = run_extract(self, arcs) + [p for p in ps if not archives.is_arc(p)]
        except archives.Cancelled as ex:
            log.info("압축에서 꺼내기 멈춤: %s", ex)
            self.status.emit(T("압축에서 꺼내기를 취소했습니다"))
            return None
        except Exception as ex:
            log.exception("압축에서 꺼내기 실패")
            self.status.emit(f"⚠ {ex}")
            return None
        return real

    def do_copy(self, cut=False):
        ps = self.selected_paths()
        if ps and any(archives.is_arc(p) for p in ps):   # 빌드 20 압축 안: 임시 폴더에 풀어 진짜 파일로 클립보드 (탐색기에도 붙여넣기 됨, 잘라내기는 복사로)
            real = self._arc_real(ps)
            if real:
                DEV_CLIP["paths"] = None
                shellops.set_clipboard(real, False)
                self.status.emit(T('{0}개 {1} 됨').format(len(real), T('복사')) + (T(" (압축 안은 잘라내기 대신 복사)") if cut else ""))
            return
        if ps and any(devices.is_dev(p) for p in ps):   # 휴대폰 항목: 윈도우 클립보드에 셸 데이터(탐색기·바탕화면 붙여넣기) + 4Dir 안 붙여넣기용 기억
            on_clip = devices.to_clipboard(ps) if all(devices.is_dev(p) for p in ps) else False
            DEV_CLIP.update(paths=list(ps), cut=cut, seq=shellops.clipboard_info()["seq"])
            log.info("휴대폰 항목 %s %d개 (윈도우 클립보드 %s)", "잘라내기" if cut else "복사", len(ps), on_clip)
            self.status.emit(T('{0}개 {1} 됨').format(len(ps), T('잘라내기') if cut else T('복사')))
            return
        DEV_CLIP["paths"] = None
        if ps and self.path != THIS_PC:
            shellops.set_clipboard(ps, cut)
            self.status.emit(T('{0}개 {1} 됨').format(len(ps), T('잘라내기') if cut else T('복사')))

    def do_paste(self):
        if self.path == THIS_PC or is_search(self.path):
            return
        if archives.is_arc(self.path) and not archives.is_ftp(self.path):   # FTP 는 올리기 (0.9.109)
            self.status.emit(T("⚠ 압축 파일 안은 읽기 전용입니다 (넣기·지우기·이름 바꾸기 안 됨)"))
            return
        if DEV_CLIP["paths"] and DEV_CLIP["seq"] == shellops.clipboard_info()["seq"]:   # 휴대폰에서 복사한 것 (그 뒤 다른 복사 없음)
            ps, cut = list(DEV_CLIP["paths"]), DEV_CLIP["cut"]
            if cut:
                DEV_CLIP["paths"] = None
            log.info("휴대폰 항목 붙여넣기 %d개 → %s", len(ps), self.path)
            self.file_op(ps, self.path, cut, select_in=self)
            return
        ps, cut = shellops.get_clipboard()
        if ps:
            log.info("붙여넣기 %d개 → %s", len(ps), self.path)
            self.file_op(ps, self.path, cut, select_in=self)
        elif self.paste_virtual():   # 0.9.138 빌드 1 (받은 의견 11/16: 팀뷰어에서 복사한 파일이 안 붙음 — 가상 파일로 옴)
            return
        elif self.paste_image():   # 0.9.116 빌드 3 (사용자 11/8 #7): 캡처한 그림 → 지금 폴더에 PNG 파일
            return
        else:   # 예전엔 조용히 끝남 → 원인 확정용으로 클립보드 상태 기록 (10/8 '붙여넣기 안 됨' 간헐)
            info = shellops.clipboard_info()
            changed = info["seq"] != shellops._CLIP_SEQ[0]
            log.warning("붙여넣기: 클립보드에 파일 없음 — %s, 마지막 복사 뒤 바뀜=%s (순번 %d → %d)",
                        info, changed, shellops._CLIP_SEQ[0], info["seq"])
            self.status.emit(T("⚠ 클립보드에 파일이 없습니다"))

    def paste_virtual(self):
        """클립보드에 진짜 경로 없이 가상 파일(FileGroupDescriptorW + FileContents)만 있으면 내용을 받아 지금 폴더에 저장.
        팀뷰어 파일 복사·아웃룩 첨부 복사가 이 형식. 끌어 놓기와 같은 vfiles 사용 (원래 IDataObject = OleGetClipboard)"""
        md = QtGui.QGuiApplication.clipboard().mimeData()
        if not vfiles.has_virtual(md):
            return False
        if devices.is_dev(self.path) or not os.path.isdir(self.path):
            log.warning("가상 파일 붙여넣기: 저장할 수 없는 곳 %s", self.path)
            self.status.emit(T("⚠ 붙여 넣은 파일을 저장하지 못했습니다 (로그에 기록)"))
            return True
        obj = None
        try:
            import pythoncom
            obj = pythoncom.OleGetClipboard()
        except Exception:
            log.exception("가상 파일 붙여넣기: OleGetClipboard 실패 — Qt 방식으로")
        log.info("가상 파일 붙여넣기 → %s (클립보드 %s)", self.path, shellops.clipboard_info())
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)   # 팀뷰어는 내용을 그때 받아 옴 — 큰 파일은 잠깐 걸림
        try:
            saved, why = vfiles.save(md, self.path, obj=obj)
        except Exception as ex:
            log.exception("가상 파일 붙여넣기 실패 → %s", self.path)
            saved, why = [], str(ex)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self._vfile_done(self.path, saved, why, paste=True)
        return True

    def _vfile_async(self, md, tgt, gpos=None):
        """0.9.141 (사용자 11/19 '진행해'): 보내는 쪽이 비동기 받기를 지원하면(TortoiseSVN 저장소 브라우저 등) 놓기는 바로 끝내고
        내용은 뒤 스레드에서 받음 + 상태 줄에 '받는 중 n/전체' → True. 지원 안 하면 False (예전처럼 그 자리에서 받음).
        탐색기와 같은 방식 — 전엔 서버에서 받는 동안(51MB 약 5초) 4Dir 창이 멈췄음"""
        tok = olehook.async_begin()
        if not tok:
            return False
        try:
            import pythoncom
            obj = olehook.current()
            items, hints = vfiles.prepare(md, tgt, obj)
            if not items:
                raise ValueError("이름표 비어 있음")
            stream = pythoncom.CoMarshalInterThreadInterfaceInStream(pythoncom.IID_IDataObject, obj)
        except Exception:
            log.exception("비동기 받기 준비 실패 → 그 자리에서 받기")
            olehook.async_end(tok, False)
            return False
        status, t0 = self.status, time.time()
        msg = T("끌어 놓은 파일 받는 중 {0}/{1} — {2}")
        dlg = VFileProgress(self.window(), tgt)   # 빌드 2: 윈도우 '복사 중' 창처럼 (0.4초 넘으면 보임)
        box = {"dlg": dlg, "last": (1, 1, "")}
        if gpos is None:   # 빌드 3: 놓은 자리 → 그 모니터 한가운데
            gpos = self.mapToGlobal(self.rect().center())

        def show_dlg():
            d = box["dlg"]
            if d is not None:
                try:
                    d.set_item(*box["last"]); d.show_on(gpos)
                    log.info("받는 중 창 띄움 %s", box["last"])
                except RuntimeError:
                    box["dlg"] = None
        QtCore.QTimer.singleShot(400, show_dlg)

        def prog(i, n, nm):
            def ui():
                status.emit(msg.format(i, n, nm))
                box["last"] = (i, n, nm)
                d = box["dlg"]
                if d is not None:
                    try:
                        d.set_item(i, n, nm)
                    except RuntimeError:   # 사용자가 창을 닫음 — 받기는 계속
                        box["dlg"] = None
            MAIN_CALL.call.emit(ui)

        def run():
            try:
                saved, why = vfiles.fetch(stream, items, tgt, hints, prog)
            except Exception as ex:
                log.exception("비동기 받기 실패 → %s", tgt)
                saved, why = [], str(ex)

            def done():
                d, box["dlg"] = box["dlg"], None
                if d is not None:
                    try:
                        d.hide(); d.deleteLater()   # 0.4초 전에 끝나 안 뜬 창도 지움
                    except RuntimeError:
                        pass
                olehook.async_end(tok, bool(saved))
                log.info("비동기 받기 끝 %.1f초 저장 %d개", time.time() - t0, len(saved))
                try:
                    self._vfile_done(tgt, saved, why)
                    if os.path.normcase(tgt) != os.path.normcase(self.path):
                        self._emit_status()   # 다른 폴더(하위 폴더 위)에 놓았으면 '받는 중' 글자를 지움
                except RuntimeError:
                    log.info("비동기 받기 끝났는데 칸이 닫힘 — 파일만 저장됨 %s", saved[:5])
            MAIN_CALL.call.emit(done)
        prog(1, len({it[0].lower() for it in items if not it[2]}) or 1, items[0][0].split(chr(92))[-1])
        threading.Thread(target=run, daemon=True, name="vfile-fetch").start()
        log.info("비동기 받기 시작 → %s (%d개) — 놓기는 바로 끝냄", tgt, len(items))
        return True

    def _vfile_done(self, tgt, saved, why, paste=False):
        """가상 파일 저장 결과 → 상태 줄 안내 + 저장한 파일 골라 둠 (끌어 놓기·붙여넣기 공용, 0.9.138 빌드 1 에서 끌어 놓기 코드를 옮김)"""
        log.info("가상 파일 결과 %s : 저장 %d개 %s, 안내=%s", "붙여넣기" if paste else "끌어 놓기", len(saved), [os.path.basename(p) for p in saved[:10]], why)
        if why == "multi":
            self.status.emit(T("⚠ 여러 개를 한꺼번에 끌어 놓을 수 없습니다 — 하나씩 끌어 놓아 주세요"))
        elif why == "partial":   # v0.9.78: 여러 개 중 일부만 내용을 못 받음
            self.status.emit(T("⚠ 일부 파일은 내용을 받지 못해 저장하지 않았습니다 (로그에 기록)"))
        elif why == "preview":   # v0.9.81: 웹 아웃룩 첨부를 끌면 원본 대신 미리보기 그림(png)만 옴 → v0.9.82 저장 안 함. 다른 파일과 같이 끌면 상태 줄이 덮이므로 알림 줄로
            msg = T("⚠ 웹 메일 첨부는 원본을 받을 수 없어 저장하지 않았습니다 — 메일에서 다운로드하세요")
            self.status.emit(msg)
            main = main_of(self)
            if main is not None:
                main.show_notice(msg, sticky=False, ms=12000)
        elif why == "empty":   # v0.9.77: 웹 아웃룩 본문 이미지 등 — 내용이 비어 옴
            self.status.emit(T("⚠ 내용을 받지 못해 저장하지 않았습니다 — 웹 메일 본문 이미지는 우클릭 → 다른 이름으로 저장"))
        elif why:
            self.status.emit(T("⚠ 붙여 넣은 파일을 저장하지 못했습니다 (로그에 기록)") if paste else T("⚠ 끌어 놓은 파일을 저장하지 못했습니다 (로그에 기록)"))
        if saved and os.path.normcase(tgt) == os.path.normcase(self.path):
            # 저장한 파일을 골라 둠 — 붙여넣기(file_op)와 같은 new_from 방식 (keep_sel 은 다 읽을 때 지금 선택으로 바뀌어 안 먹었음, 0.9.138 빌드 1 시험으로 확인)
            self.new_from = ({e[0] for e in self.model_.all}, time.time(), "select", self.path)
            self.reload("vfile")

    def paste_image(self):
        """클립보드에 파일은 없고 그림만 있으면(캡처·그림 프로그램에서 복사) 지금 폴더에 PNG 로 저장하고 이름 편집 (Files·Directory Opus 처럼)"""
        if archives.is_arc(self.path) or devices.is_dev(self.path) or not os.path.isdir(self.path):
            return False
        md = QtWidgets.QApplication.clipboard().mimeData()
        if md is None or not md.hasImage():
            return False
        img = QtGui.QImage(md.imageData())
        if img.isNull():
            log.warning("붙여넣기: 클립보드 그림을 읽지 못함 (형식 %s)", md.formats()[:8])
            return False
        base = T("붙여넣은 그림") + time.strftime("_%Y%m%d_%H%M%S")
        name, k = base + ".png", 1
        while os.path.exists(os.path.join(self.path, name)):
            name, k = f"{base} ({k}).png", k + 1
        dest = os.path.join(self.path, name)
        t0 = time.time()
        if not img.save(dest, "PNG"):
            log.error("붙여넣기: 그림 저장 실패 %s", dest)
            self.status.emit(T("⚠ 그림을 저장하지 못했습니다: {0}").format(dest))
            return True
        log.info("클립보드 그림 → %s (%dx%d, %d바이트, %.2f초)", dest, img.width(), img.height(), os.path.getsize(dest), time.time() - t0)
        self.status.emit(T("클립보드 그림을 저장했습니다: {0} ({1}×{2})").format(name, img.width(), img.height()))
        self.pending_edit = name
        self.reload(reason="paste_image")
        return True

    def do_compress(self, fmt):
        """선택 항목 압축 (윈도우 내장 tar.exe, 뒤 스레드). 끝나면 알림 — 새 파일은 폴더 감시로 목록에 나타남 (v0.9.54)"""
        folder, names = self.path, self.selected_names()
        if not names or folder == THIS_PC or is_search(folder):
            return
        sg = _undo_signal()   # 화면 스레드에서 만들어 둠 (뒤 스레드는 emit 만)
        self.status.emit(T("압축 중: {0}…").format(names[0] if len(names) == 1 else T("{0} 외 {1}개").format(names[0], len(names) - 1)))
        import threading

        def run():
            try:
                out, sec = shellops.compress(folder, names, fmt)
                sg.done.emit(T("압축 완료: {0} ({1}초)  ✕").format(os.path.basename(out), f"{sec:.1f}"))
            except Exception as ex:
                log.exception("압축 실패")
                sg.done.emit(T("⚠ 압축하지 못했습니다: {0}  ✕").format(ex))
        threading.Thread(target=run, daemon=True, name="compress").start()

    def do_convert(self, paths, fmt):
        """WebP 변환 (v0.9.66, 사용자 요청: webp → png·jpg). webp 만 대상(메뉴 이름과 맞춤). 원본은 그대로, 같은 폴더에 새 파일. 뒤 스레드 → 끝나면 알림"""
        import imgconvert
        todo = imgconvert.targets_for(imgconvert.webp_only(paths), fmt)
        if not todo:
            return
        sg = _undo_signal()
        self.status.emit(T("변환 중: {0}…").format(os.path.basename(todo[0]) if len(todo) == 1 else T("{0} 외 {1}개").format(os.path.basename(todo[0]), len(todo) - 1)))
        log.info("변환 시작 %s %d개: %s", fmt, len(todo), todo[:5])
        import threading

        def run():
            made, anim, fails = imgconvert.convert_many(todo, fmt)
            msg = T("변환 완료: {0} {1}개 만듦").format(fmt.upper(), len(made))
            if anim:
                msg += T(" (움직이는 그림 {0}개는 첫 장면만)").format(anim)
            if fails:
                msg = ("⚠ " + msg + T(" · 실패 {0}개: {1}").format(len(fails), os.path.basename(fails[0][0]))) if made else T("⚠ 변환하지 못했습니다: {0}").format(fails[0][1])
            sg.done.emit(msg + "  ✕")
        threading.Thread(target=run, daemon=True, name="convert").start()

    def do_verb(self, paths, verb):
        """윈도우 셸 동사(즐겨찾기에 고정·시작 화면에 고정) — 실패하면 알림"""
        if menu_async() and menuhost.start(MAIN_CALL.call.emit):   # 0.9.171: 윈도우가 안에서 우클릭 메뉴를 만듦 → 메뉴 전용 스레드에서
            def work(_h, ps=list(paths)):
                for p in ps:
                    try:
                        shellops.shell_verb(p, verb)
                    except OSError:
                        return p
                return None

            def done(bad, _err):
                if bad:
                    self.status.emit(T("⚠ 이 윈도우에서는 지원되지 않습니다: {0}").format(os.path.basename(bad) or bad))
            menuhost.run(work, "셸 동사 " + verb, owner=self.hwnd(), done=done, unblocked=True)   # 0.9.171 빌드 2 리뷰 3: 끈 항목 막기 풀고
            return
        for p in paths:
            try:
                shellops.shell_verb(p, verb)
            except OSError:
                self.status.emit(T("⚠ 이 윈도우에서는 지원되지 않습니다: {0}").format(os.path.basename(p) or p))
                return

    def send_to_other(self, move=False, target=None):
        """선택 항목을 다른 칸(기본: 직전에 쓰던 칸)의 현재 폴더로 복사/이동"""
        ps = self.selected_paths()
        main = main_of(self)
        if not ps or self.path == THIS_PC or main is None:
            return
        if target is None:
            tp = main.other_pane(self.pane())
            target = tp.view() if tp else None
        if target is None or target.path == THIS_PC or is_search(target.path):
            self.status.emit(T("⚠ 보낼 칸이 없습니다 (다른 칸에서 폴더를 열어 두세요)"))
            return
        if os.path.normcase(target.path) == os.path.normcase(self.path):
            self.status.emit(T("⚠ 같은 폴더입니다"))
            return
        log.info("다른 칸으로 %s n=%d -> %s", "이동" if move else "복사", len(ps), tab_title(target.path))
        self.file_op(ps, target.path, move, select_in=target)
        self.status.emit(T('{0}개 {1} → {2}').format(len(ps), T('이동') if move else T('복사'), disp_path(target.path)))

    def do_delete(self, permanent=False):
        ps = self.selected_paths()
        if archives.is_ftp(self.path):   # 0.9.109 FTP: 휴지통 없음 → 확인 후 서버에서 지움
            if ps and QtWidgets.QMessageBox.question(self, T("FTP 지우기"), T("서버에서 {0}개를 지웁니다 (휴지통 없음). 계속할까요?").format(len(ps))) == QtWidgets.QMessageBox.Yes:
                self._ftp_bg(lambda: ftpfs.delete(ps), self.path, T("FTP 지움 {0}개").format(len(ps)))
            return
        if archives.is_arc(self.path):
            self.status.emit(T("⚠ 압축 파일 안은 읽기 전용입니다 (넣기·지우기·이름 바꾸기 안 됨)"))
            return
        if ps and any(devices.is_dev(p) for p in ps):   # 휴대폰: 휴지통 없음 → 윈도우가 영구 삭제를 물어봄
            here = self.path
            devices.run_op("delete", self.hwnd(), ps, done=lambda ok, err: DEV_SIG.done.emit(here, ok, err, ""))
            return
        if ps and self.path != THIS_PC:   # 검색 결과에서도 됨 (전체 경로)
            silent = False
            # 네트워크(서버·네트워크 드라이브)는 휴지통이 없어 늘 완전 삭제, 되돌리기 기록도 안 남김 (0.9.163 빌드 7).
            # 섞여 있어도(검색 결과) 전부 완전 삭제. 0.9.187 빌드 1: 윈도우 확인 창 대신 4Dir 가 한 번만 물음
            remote = ask_remote_delete(self, ps)
            if remote is False:
                return
            if remote:
                permanent = silent = True
            if SETTINGS["delete_confirm"] and not permanent and not remote:   # 0.9.138 빌드 4 받은 의견: 휴지통·영구 삭제·취소 묻기
                ch = self.ask_delete(ps)
                log.info("삭제 묻기 %d개 → %s", len(ps), ch)
                if ch is None:
                    return
                permanent, silent = ch == "perm", True   # 여기서 물었으니 윈도우 확인 창은 안 띄움
            def done(res, aborted, ps=ps):   # 작업 스레드에서 불림
                gone = [p for p in ps if not os.path.exists(p)]
                own_changed([os.path.dirname(os.path.normpath(p)) for p in ps], "delete")   # 0.9.139 이슈 11
                if gone and not permanent:   # 휴지통으로 간 것 → Ctrl+Z 로 복원 (탐색기와 같게, 10/6 사용자 요청)
                    push_undo("delete", gone, T('삭제 {0}개 ({1})').format(len(gone), os.path.basename(gone[0])))
            shellops.delete(self.hwnd(), ps, permanent, done=done, silent=silent)

    def ask_delete(self, ps):
        """0.9.138 빌드 4: [휴지통으로] [영구 삭제] [취소] → "recycle" / "perm" / None"""
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Question)
        box.setWindowTitle(T("삭제"))
        names = [os.path.basename(os.path.normpath(p)) for p in ps[:5]] + (["…"] if len(ps) > 5 else [])
        box.setText(T("{0}개 항목을 어떻게 지울까요?").format(len(ps)) + "\n\n" + "\n".join(names))
        rb = box.addButton(T("휴지통으로"), QtWidgets.QMessageBox.AcceptRole)
        pb = box.addButton(T("영구 삭제"), QtWidgets.QMessageBox.DestructiveRole)
        cb = box.addButton(T("취소"), QtWidgets.QMessageBox.RejectRole)
        box.setDefaultButton(rb)
        box.setEscapeButton(cb)
        self._del_box = box   # 시험용
        box.exec()
        b = box.clickedButton()
        self._del_box = None
        return "recycle" if b is rb else "perm" if b is pb else None

    def file_op(self, srcs, tgt, move, select_in=None):
        """복사·이동 (셸 작업) + 되돌리기 기록 + 보고 있는 칸이면 새로 생긴 것 선택"""
        if archives.is_ftp(tgt):   # 0.9.109 FTP 로 올리기 (압축·FTP 안 것은 먼저 꺼내서) — 이동도 복사로
            real = self._arc_real(list(srcs))
            if real:
                log.info("FTP 올리기 %d개 → %s", len(real), archives.friendly(tgt))
                self._ftp_bg(lambda: ftpfs.upload(real, tgt), tgt, T("FTP 올림 {0}개 → {1}").format(len(real), archives.friendly(tgt)))
            return
        if archives.is_arc(tgt):   # 빌드 20: 압축 안에는 못 넣음
            self.status.emit(T("⚠ 압축 파일 안은 읽기 전용입니다 (넣기·지우기·이름 바꾸기 안 됨)"))
            return
        if any(archives.is_arc(x) for x in srcs):   # 압축 안 → 임시 폴더에 풀어 보통 복사 (이동은 복사로)
            real = self._arc_real(list(srcs))
            if not real:
                return
            log.info("압축에서 꺼내 %s → %s (%d개)", "복사" if not move else "복사(이동 대신)", tgt, len(real))
            srcs, move = real, False
        if devices.is_dev(tgt) or any(devices.is_dev(s) for s in srcs):   # 휴대폰이 끼면 IFileOperation (되돌리기 기록 없음)
            src_dir = devices.parent_of(srcs[0]) if devices.is_dev(srcs[0]) else os.path.dirname(os.path.normpath(srcs[0]))

            def done(ok, err):
                DEV_SIG.done.emit(tgt, ok, err, "")
                if move and src_dir:
                    DEV_SIG.done.emit(src_dir, ok, "", "")
            devices.run_op("move" if move else "copy", self.hwnd(), list(srcs), tgt, done=done)
            return
        try:
            before = set(os.listdir(tgt))
        except OSError:
            before = None
        if select_in is not None and before is not None:
            select_in.new_from = ({e[0] for e in select_in.model_.all}, time.time(), "select", select_in.path)
        src_by_name = {os.path.basename(os.path.normpath(s)).lower(): os.path.normpath(s) for s in srcs}
        has_dir = any(os.path.isdir(x) for x in srcs)

        def done(res, aborted):   # 작업 스레드에서 불림 — 기록 + 0.9.139 보는 칸 반영
            own_changed([tgt] + ([os.path.dirname(os.path.normpath(x)) for x in srcs] if move else []), "move" if move else "copy")
            if has_dir:   # 폴더가 움직임 → 탐색 창 트리도 고침
                TREE_SIG.changed.emit([tgt] + ([os.path.dirname(os.path.normpath(x)) for x in srcs] if move else []))
            if before is None or res != 0:
                return
            try:
                new = sorted(set(os.listdir(tgt)) - before)
            except OSError:
                return
            if not new:
                return
            if move:
                pairs = [(os.path.join(tgt, n), src_by_name[n.lower()]) for n in new if n.lower() in src_by_name]
                if pairs:
                    push_undo("move", pairs, T('이동 {0}개').format(len(pairs)))
            else:
                push_undo("copy", [os.path.join(tgt, n) for n in new], T('복사 {0}개').format(len(new)))
        shellops.copy_or_move(self.hwnd(), srcs, tgt, move, done=done)

    def copy_path(self):
        """Ctrl+Shift+C: 고른 것의 전체 경로를 따옴표로 묶어 복사 (윈도우 11 '경로로 복사'와 같게). 없으면 지금 폴더"""
        ps = self.selected_paths() or ([self.path] if self.path != THIS_PC and not is_search(self.path) else [])
        if ps:
            QtWidgets.QApplication.clipboard().setText("\r\n".join(f'"{p}"' for p in ps))
            self.status.emit(T('경로 복사: {0}개').format(len(ps)))
            log.info("경로 복사 %d개 %s", len(ps), ps[:2])

    def show_properties(self):
        """Alt+Enter: 속성 창 (여러 개면 묶음, 없으면 지금 폴더)"""
        if self.path == THIS_PC or is_search(self.path):
            ps = self.selected_paths()
            if ps:
                self._properties(os.path.dirname(ps[0]), [os.path.basename(ps[0])])
            return
        self._properties(self.path, self.selected_names())

    def _properties(self, folder, names):
        """0.9.171: 속성 창도 메뉴 전용 스레드에서 (안에서 윈도우 우클릭 메뉴를 만들므로 셸 확장이 느리면 화면이 멈췄음)"""
        if menu_async() and menuhost.start(MAIN_CALL.call.emit):
            b = menuhost.busy()
            log.info("속성 창 → 메뉴 스레드%s", f" (바쁨 {b[0]} {b[1]:.1f}초째 — 끝나면 뜸)" if b else "")
            menuhost.run(lambda h, f=folder, ns=list(names): shellops.properties(h, f, ns), "속성 창", owner=self.hwnd())
            return
        shellops.properties(self.hwnd(), folder, names)

    def multi_inline(self):
        """여러 개 F2 를 탐색기처럼 할지 — 설정 + 이 PC 폴더 (휴대폰·FTP·내 PC 는 아님)"""
        return SETTINGS["multi_rename"] == "explorer" and self.path != THIS_PC and not devices.is_dev(self.path) and not archives.is_arc(self.path)

    def do_rename(self):
        ps = self.selected_paths()
        if archives.is_arc(self.path) and not archives.is_ftp(self.path):
            self.status.emit(T("⚠ 압축 파일 안은 읽기 전용입니다 (넣기·지우기·이름 바꾸기 안 됨)"))
            return
        if len(ps) > 1 and self.multi_inline():   # 0.9.190 설정 '탐색기처럼': 지금 항목 이름 칸에서 고치면 나머지는 번호
            rows = self.selected_rows()
            cur = self.view().currentIndex().row()
            cur = cur if cur in rows else rows[0]
            idx = self.model_.index(cur, 0)
            self.sel.setCurrentIndex(idx, QtCore.QItemSelectionModel.NoUpdate)
            self.view().scrollTo(idx)
            first = self.model_.full(self.model_.rows[cur])
            self.model_.multi = [first] + [p for p in ps if p != first]
            self.view().edit(idx)
            return
        if len(ps) > 1:   # 여러 개 → 이름 일괄 변경 창 (하나면 그 자리에서)
            m = main_of(self)
            if m is not None:
                m.open_batch_rename(ps)
            return
        idx = self.view().currentIndex()
        if idx.isValid() and self.path != THIS_PC:
            self.view().edit(self.model_.index(idx.row(), 0))

    def do_new_folder(self):
        if archives.is_ftp(self.path):   # 0.9.109 FTP 새 폴더
            name, ok = QtWidgets.QInputDialog.getText(self, T("새 폴더"), T("이름"), text=T("새 폴더"))
            if ok and name.strip():
                here = self.path
                self._ftp_bg(lambda: ftpfs.mkdir(here, name.strip()), here, T("FTP 새 폴더: {0}").format(name.strip()))
            return
        if archives.is_arc(self.path):
            self.status.emit(T("⚠ 압축 파일 안은 읽기 전용입니다 (넣기·지우기·이름 바꾸기 안 됨)"))
            return
        if self.path == THIS_PC:
            self.status.emit(T("⚠ 내 PC 에는 새 폴더를 만들 수 없습니다"))
            return
        if is_search(self.path):
            self.status.emit(T("⚠ 검색 결과에는 새 폴더를 만들 수 없습니다"))
            return
        base, n = T("새 폴더"), 1
        name = base
        if devices.is_dev(self.path):   # 휴대폰 안 새 폴더
            have = {e[0].lower() for e in self.model_.all}
            while name.lower() in have:
                n += 1
                name = f"{base} ({n})"
            here = self.path
            log.info("휴대폰 새 폴더 %s", name)
            devices.run_op("newfolder", self.hwnd(), [], here, name, done=lambda ok, err: DEV_SIG.done.emit(here, ok, err, name))
            return
        while os.path.exists(os.path.join(self.path, name)):
            n += 1
            name = f"{base} ({n})"
        try:
            os.mkdir(os.path.join(self.path, name))
        except OSError as ex:
            self.status.emit(f"⚠ {ex}")
            return
        log.info("새 폴더 %s", os.path.join(self.path, name))
        push_undo("newfolder", os.path.join(self.path, name), T('새 폴더 ({0})').format(name))
        own_changed([self.path], "newfolder")   # 0.9.139 같은 폴더를 보는 다른 칸도
        self.pending_edit = name
        self.reload(reason="newfolder")

    def do_new_file(self, ext):
        """0.9.130 윈도우 '새로 만들기' 형식(ext='.txt' 등)으로 새 파일 → 이름 편집 (탐색기와 같게 '새 텍스트 문서.txt')"""
        why = None
        if archives.is_ftp(self.path) or devices.is_dev(self.path):
            why = T("⚠ 여기에는 새 파일을 만들 수 없습니다")
        elif archives.is_arc(self.path):
            why = T("⚠ 압축 파일 안은 읽기 전용입니다 (넣기·지우기·이름 바꾸기 안 됨)")
        elif self.path == THIS_PC or is_search(self.path) or not os.path.isdir(self.path):
            why = T("⚠ 여기에는 새 파일을 만들 수 없습니다")
        t = shellnew.find(ext)
        if why is None and t is None:
            why = T("⚠ 이 PC 에 없는 새로 만들기 형식입니다: {0}").format(ext)
        if why:
            log.info("새 파일 %s 안 만듦: %s (%s)", ext, why, self.path)
            self.status.emit(why)
            return
        try:
            p = shellnew.create(self.path, ext, T("새 {0}").format(t[1]))
        except OSError as ex:
            log.exception("새 파일 만들기 실패 %s %s", ext, self.path)
            self.status.emit(f"⚠ {ex}")
            return
        push_undo("newfile", (p, os.path.getsize(p)), T("새 파일 ({0})").format(os.path.basename(p)))
        own_changed([os.path.dirname(p)], "newfile")   # 0.9.139
        self.pending_edit = os.path.basename(p)
        self.reload(reason="newfile")

    # ---------------------------------------------------------- 키보드·마우스
    def handle_key(self, view, ev):
        """파일 목록 단축키 — 키 → 기능은 keymap(보기 > 단축키 설정에서 변경)"""
        if self.editing():
            return False
        if ev.text() and ev.text() != " " and ev.text().isprintable():
            self._typed_at = time.time()   # 이름 첫 글자로 찾는 중이면 스페이스는 글자로 (빌드 20)
        act = VIEW_KEYS.get(keymap.event_key(ev))
        if act == "quick_preview" and time.time() - getattr(self, "_typed_at", 0) < 1.0:
            act = None   # 이름 찾는 중의 스페이스는 글자
        if not act:
            return self.type_ahead(view, ev)
        return self.run_action(act)

    TYPE_MS = 1000   # 0.9.124 사용자 '탐색기처럼 de 빠르게 치면 debug': Qt 기본은 0.4초·처리 시각 기준이라 첫 글자 처리(미리보기 등)가 늦으면 끊겼음(재현 확인)

    def mark_toggle(self):
        """0.9.138 빌드 4: 지금 줄을 고름(▶ 표시)/풂 → 다음 줄로. 고른 것과 같아 복사·삭제·F6 그대로"""
        v, m = self.view(), self.model_
        n = len(m.rows)
        if not n or self.path == THIS_PC:
            return
        cur = v.currentIndex()
        r = cur.row() if cur.isValid() else 0
        e = m.rows[r]
        if not is_group(e):
            mk = getattr(m, "marks", None)
            if not mk or mk[0] != m.path:
                m.marks = mk = (m.path, set())
            i0 = m.index(r, 0)
            if self.sel.isSelected(i0):
                mk[1].discard(e[0])
                self.sel.select(i0, QtCore.QItemSelectionModel.Deselect | QtCore.QItemSelectionModel.Rows)
                log.debug("표시 풂 %s", e[0])
            else:
                mk[1].add(e[0])
                self.sel.select(i0, QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows)
                log.debug("표시 %s", e[0])
        nx = r + 1
        while nx < n and is_group(m.rows[nx]):
            nx += 1
        if nx >= n:
            nx = r
        ni = m.index(nx, 0)
        self.sel.setCurrentIndex(ni, QtCore.QItemSelectionModel.NoUpdate)
        v.scrollTo(ni)
        v.viewport().update()

    def _unmark(self, _sel, desel):
        mk = getattr(self.model_, "marks", None)
        if not mk or not mk[1]:
            return
        rows = self.model_.rows
        for i in desel.indexes():
            if i.column() == 0 and i.row() < len(rows):
                mk[1].discard(rows[i.row()][0])

    def type_ahead(self, view, ev):
        """이름 앞부분 글자로 찾기 (탐색기처럼): 1초 안에 이어 치면 이어 붙여 찾음. 시간은 키를 누른 시각(ev.timestamp) 기준.
        같은 글자만 거듭 치면(d d d) 그 글자로 시작하는 다음 항목으로 돌아감"""
        t = ev.text()
        if not t or not t.isprintable() or ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            return False
        if t == " " and not getattr(self, "_ta_buf", ""):
            return False
        ts = ev.timestamp() or int(time.time() * 1000)
        if t in (",", ".") and ts - getattr(self, "_ta_ts", 0) > self.TYPE_MS and PREVIEW_WIN is not None and PREVIEW_WIN.isVisible() and PREVIEW_WIN.pane.movie is not None:
            log.debug("목록에서 누른 %s → 미리보기 한 장면", t)   # 0.9.186 빌드 4 (사용자 12/17): 따로 창 미리보기인데 초점이 목록에 있을 때. 이름을 치던 중이면 글자로
            PREVIEW_WIN.pane._gif_step(1 if t == "." else -1)
            return True
        buf = getattr(self, "_ta_buf", "")
        if ts - getattr(self, "_ta_ts", 0) > self.TYPE_MS:
            buf = ""
        buf += t
        self._ta_buf, self._ta_ts = buf, ts
        m = self.model_
        n = len(m.rows)
        if not n:
            return True
        cur = view.currentIndex().row() if view.currentIndex().isValid() else -1
        same = len(buf) > 1 and len(set(buf.casefold())) == 1
        key = buf[0] if same else buf
        start = cur + 1 if (len(buf) == 1 or same) else max(cur, 0)
        k = key.casefold()
        for i in range(n):
            r = (start + i) % n
            e = m.rows[r]
            if is_group(e):
                continue
            name = str(m.data(m.index(r, 0), Qt.DisplayRole) or "").strip("\u2068\u2069")   # 0.9.162 오른쪽→왼쪽 묶음 글자 빼고
            if name.casefold().startswith(k):
                idx = m.index(r, 0)
                view.setCurrentIndex(idx)
                self.sel.select(idx, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
                view.scrollTo(idx)
                log.debug("글자로 찾기 %r → %s", buf, name)
                return True
        log.debug("글자로 찾기 %r → 없음", buf)
        return True

    def run_action(self, act):
        """파일 목록 기능 실행 (단축키·마우스 버튼 공용) → 처리했으면 True"""
        if act == "open":
            self.open_selected()
        elif act == "open_new_tab":
            for p in self.selected_paths():
                if os.path.isdir(p):
                    self.openInNewTab.emit(p)
            self.open_location(new_tab=True, files_only=True)   # v0.9.94: 파일이면 그 폴더 위치 (Everything 경로 열기처럼)
        elif act == "up":
            self.go_up()
        elif act == "back":
            self.go_back()
        elif act == "fwd":
            self.go_fwd()
        elif act == "refresh":
            self.reload(reason="key")
        elif act in ("send_copy", "send_move"):
            self.send_to_other(move=act == "send_move")
        elif act == "rename":
            self.do_rename()
        elif act in ("delete", "delete_perm"):
            self.do_delete(permanent=act == "delete_perm")
        elif act == "new_folder":
            self.do_new_folder()
        elif act in ("copy", "cut"):
            self.do_copy(act == "cut")
        elif act == "paste":
            self.do_paste()
        elif act == "undo":
            m = main_of(self)
            if m is not None:
                m.undo(self)
        elif act == "copy_path":
            self.copy_path()
        elif act == "properties":
            self.show_properties()
        elif act == "select_pattern":
            self.select_pattern()
        elif act == "sha256":
            self.show_sha256()
        elif act == "quick_preview":   # 빌드 20 스페이스: 미리보기 창 켜기/끄기 (고른 파일)
            m = main_of(self)
            if m is not None:
                m.set_preview(not preview_showing())
        elif act == "mark_toggle":   # 0.9.138 빌드 4 (받은 의견): Insert = 표시하고 다음 줄로
            self.mark_toggle()
        elif act == "flat_view":
            self.flat_view()
        elif act == "show_selected":
            self.show_selected_only()
        elif act == "find_dupes":
            m = main_of(self)
            if m is not None:
                m.find_dupes(self)
        elif act == "view_file":   # 0.9.109
            self.view_file()
        elif act == "file_attrs":
            ps = self.selected_paths()
            if ps and self.path != THIS_PC and not archives.is_arc(self.path):
                self.file_attrs(ps)
        elif act == "img_batch":
            ps = [p for p in self.selected_paths() if imgbatch.is_image(p)]
            if ps:
                self.img_batch(ps)
        elif act == "space_map":
            ds = [p for p in self.selected_paths() if os.path.isdir(p)]
            self.space_map(ds[0] if ds else self.path)
        elif act.startswith("newf."):   # 0.9.130 윈도우 '새로 만들기' 형식
            self.do_new_file(act[4:])
        else:
            return False
        return True

    # ---------------------------------------------------------- 0.9.109 빌드 3 추가 기능 (칸)
    def view_file(self):
        """F3 글자·16진수 보기 (압축·FTP 안 파일은 꺼내서)"""
        cur = self.selected_paths()
        ps = [p for p in cur if not archives.is_arc(p) and os.path.isfile(p)]
        if not ps and cur and archives.is_arc(cur[0]):
            ps = [p for p in (self._arc_real(cur[:1]) or []) if os.path.isfile(p)]
        if not ps:
            self.status.emit(T("⚠ 파일을 고르세요"))
            return
        dlg = hexview.ViewerDialog(ps[0], self.window())
        dlg.setStyleSheet(self.window().styleSheet())
        dlg.show()
        return dlg

    def set_rating(self, paths, n):
        """별점 주기 (0.9.116) — n=0 이면 빼기"""
        paths = [p for p in (paths or self.selected_paths()) if not archives.is_arc(p) and not devices.is_dev(p)]
        if not paths:
            self.status.emit(T("⚠ 파일을 고르세요"))
            return
        RATINGS.set(paths, n)
        refresh_ratings_ui(show_col=bool(n))
        self.status.emit((T("별점 {0}: {1}개").format(labels.Ratings.text(n), len(paths))) if n else T("별점 뺌: {0}개").format(len(paths)))

    def more_tools(self, paths, dirs):
        """0.9.116 (사용자 11/8 새 기능 33개): 우클릭 '4Dir 도구 ▸' 에 더할 것 [(글자, 함수 또는 하위 목록)]"""
        out = []
        files = [p for p in paths if os.path.isfile(p)]
        imgs = [p for p in files if imginspect.can_open(p)]
        if len(imgs) == 1:
            out.append((ti(T("그림 자세히 보기…"), "imginspect"), lambda: open_tool(imginspect.open_viewer, self.window(), imgs[0])))
        if len(files) == 1 and imgedit.can_edit(files[0]):   # 0.9.118
            out.append((ti(T("그림 편집…"), "imgedit"), lambda: open_img_edit(files[0], self.window())))
        if len(imgs) == 2:
            out.append((ti(T("두 그림 비교…"), "imgcompare"), lambda: open_tool(imginspect.open_compare, self.window(), imgs[0], imgs[1])))
        pics = [p for p in files if thumbs.is_image(os.path.basename(p))]
        if len(files) == 1 and seq_in_view(self, files[0]) is not None:
            out.append((ti(T("연번 그림 재생…"), "sequence"), lambda: open_tool(sequence.open_player, self.window(), os.path.dirname(files[0]), files[0])))
        if len(pics) >= 2:
            out.append((ti(T("스프라이트 시트 만들기…"), "sheetpack"), lambda: open_tool(sheets.open_pack, self.window(), pics)))
            out.append((ti(T("밀착 인화 (검수용 한 장)…"), "contact"), lambda: open_tool(sheets.open_contact, self.window(), pics)))
        if len(pics) == 1:
            out.append((ti(T("시트 자르기…"), "sheetslice"), lambda: open_tool(sheets.open_slice, self.window(), pics[0])))
        loc = main_of(self).open_loc if main_of(self) is not None else None
        pdfs = [p for p in files if p.lower().endswith(".pdf")]
        if len(pdfs) >= 2 or (pdfs and len(pics) and len(pdfs) + len(pics) == len(files)):
            out.append((ti(T("PDF 합치기…"), "pdf"), lambda: open_tool(pdftools.open_merge, self.window(), pdfs + pics if len(pdfs) + len(pics) == len(files) else pdfs, open_loc=loc)))
        if len(pdfs) == 1 and len(files) == 1:
            out.append((ti(T("PDF 편집 (쪽·주석·나누기)…"), "pdf"), lambda: open_tool(pdfedit.open_editor, self.window(), pdfs[0], open_loc=loc)))   # 0.9.123 나누기 창을 합침 (사용자 11/10)
        if pics and not pdfs:
            out.append((ti(T("그림을 PDF 한 파일로 묶기…"), "pdf"), lambda: open_tool(pdftools.open_images_to_pdf, self.window(), pics, open_loc=loc)))
        if len(files) == 2 and all(textdiff_ok(p) for p in files):
            out.append((ti(T("두 글자 파일 비교…"), "diff"), lambda: open_tool(textdiff.open_dialog, self.window(), files[0], files[1])))
        real = [p for p in paths if os.path.exists(p) and not archives.is_arc(p) and not devices.is_dev(p)]
        if real:
            out.append((ti(T("이 파일을 잡고 있는 프로그램…"), "lock"), lambda: open_tool(locksmith.open_dialog, self.window(), real)))
            other = main_of(self).other_pane(main_of(self).pane()) if main_of(self) is not None else None
            ov = other.view() if other is not None else None
            dest = ov.path if ov is not None and ov.path and os.path.isdir(ov.path) and not archives.is_arc(ov.path) else self.path
            out.append((ti(T("링크 만들기 (다른 칸에)…") if dest != self.path else T("링크 만들기…"), "link"),
                        lambda: open_tool(fileutil.make_link, self.window(), real, dest)))
        if dirs and len(dirs) == 1:
            out.append((ti(T("내용 찾기 (이 폴더 안 파일 속 글자)…"), "grep"), lambda: self.grep_here(dirs[0])))
            other = main_of(self).other_pane(main_of(self).pane()) if main_of(self) is not None else None
            ov = other.view() if other is not None else None
            # 빌드 4 (사용자: 메뉴가 안 나온다 — 다른 칸이 '내 PC' 면 숨겼음) → 늘 보이고, 다른 칸에 폴더가 없으면 넣을 곳을 고름
            if ov is not None and ov.path and os.path.isdir(ov.path) and not archives.is_arc(ov.path):
                out.append((ti(T("폴더 구조만 복사 (파일 없이) → 다른 칸"), "flat"), lambda: self.copy_structure(dirs[0], ov.path)))
            else:
                out.append((ti(T("폴더 구조만 복사 (파일 없이)…"), "flat"), lambda: self.copy_structure_pick(dirs[0])))
        if len(files) == 1:
            if files[0].lower().endswith(".001"):
                out.append((ti(T("조각 파일 합치기…"), "split"), lambda: open_tool(fileutil.open_join, self.window(), files[0])))
            else:
                out.append((ti(T("파일 나누기 (메일 첨부용 조각)…"), "split"), lambda: open_tool(fileutil.open_split, self.window(), files[0])))
        if files and os.path.isdir(self.path) and not archives.is_arc(self.path):
            out.append((ti(T("날짜별 폴더로 정리…"), "datefolders"),
                        lambda: open_tool(datefolders.open_dialog, self.window(), files, self.path, on_done=lambda: self.reload("datefolders"))))
        if files:
            out.append((ti(T("여러 파일 한 번에 인쇄…"), "print"), lambda: self.print_files(files)))
        return out

    def content_search_here(self, q, paths=None):
        """0.9.145: 전체 검색 글자로 '파일 내용 찾기'(문서 안까지) 열기 — 폴더는 고른 결과의 폴더, 없으면 이 탭에서 마지막으로 본 폴더"""
        folder = os.path.dirname(paths[0]) if paths else ""
        if not folder:
            for p in reversed(getattr(self, "back", []) or []):
                if p and not is_search(p) and p != THIS_PC and os.path.isdir(p):
                    folder = p
                    break
        folder = folder or os.path.expanduser("~")
        log.info("문서 내용까지 찾기 창 %r 폴더 %s (색인 범위 %s)", q, folder, winsearch.covered(folder))
        m = main_of(self)
        return open_tool(grepsearch.open_dialog, self.window(), folder,
                         open_cb=(lambda p, line=None: m.open_loc(p, line)) if m else None, text=q, run=False)

    def grep_here(self, folder=None):
        folder = folder or self.path
        m = main_of(self)
        return open_tool(grepsearch.open_dialog, self.window(), folder, open_cb=(lambda p, line=None: m.open_loc(p, line)) if m else None)

    def copy_structure_pick(self, src):
        """넣을 폴더를 골라 구조만 복사 (다른 칸에 폴더가 없을 때)"""
        dst = QtWidgets.QFileDialog.getExistingDirectory(self.window(), T("폴더 구조를 넣을 곳 고르기"), os.path.dirname(src))
        log.info("구조만 복사 넣을 곳 고름 %s → %r", src, dst)
        if dst:
            self.copy_structure(src, os.path.normpath(dst))

    def copy_structure(self, src, dst_parent):
        """폴더 구조만 복사 (0.9.116 #20) — 뒤 스레드, 끝나면 알림"""
        sg = _undo_signal()
        self.status.emit(T("폴더 구조 복사 중: {0}…").format(os.path.basename(src)))

        def run():
            try:
                n = fileutil.copy_tree_only(src, dst_parent)
                sg.done.emit(T("폴더 구조만 복사함: 폴더 {0}개 → {1}").format(n, dst_parent) + "  ✕")
            except Exception as ex:
                log.exception("구조만 복사 실패 %s → %s", src, dst_parent)
                sg.done.emit(T("⚠ 복사하지 못했습니다: {0}").format(ex) + "  ✕")
        threading.Thread(target=run, daemon=True, name="copytree").start()

    def more_tools_here(self):
        """0.9.116: 빈 곳 우클릭 '4Dir 도구 ▸' 에 더할 것 (지금 폴더 대상)"""
        out = []
        folder = self.path if self.path and os.path.isdir(self.path) and not archives.is_arc(self.path) else None
        if folder:
            out.append((ti(T("내용 찾기 (파일 속 글자)…"), "grep"), lambda: self.grep_here(folder)))
            seqs = view_sequences(self)
            if seqs:
                out.append((ti(T("연번 그림 재생…"), "sequence"),
                            [(f"{q.display}  ({q.count})", (lambda q=q: open_tool(sequence.open_player, self.window(), folder, q)))
                             for q in seqs[:20]]))
        return out

    def print_files(self, paths):
        """고른 문서·그림을 기본 프린터로 차례대로 (윈도우 '인쇄' 동작 — 프로그램마다 다르게 처리). 확인 받고 보냄"""
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            return
        names = "\n".join("• " + os.path.basename(p) for p in paths[:12]) + ("\n…" if len(paths) > 12 else "")
        if QtWidgets.QMessageBox.question(self.window(), T("여러 파일 한 번에 인쇄"),
                                          T("파일 {0}개를 기본 프린터로 보냅니다.\n\n{1}\n\n파일마다 그 파일을 여는 프로그램이 잠깐 열릴 수 있습니다.").format(len(paths), names)) \
                != QtWidgets.QMessageBox.Yes:
            log.info("인쇄 취소 (%d개)", len(paths))
            return
        ok, fails = 0, []
        for p in paths:
            try:
                os.startfile(p, "print")
                ok += 1
            except OSError as ex:
                fails.append((p, ex))
                log.warning("인쇄 실패 %s: %s", p, ex)
        log.info("인쇄 보냄 %d개 / 실패 %d개", ok, len(fails))
        msg = T("인쇄로 보냄: {0}개").format(ok)
        if fails:
            msg = "⚠ " + msg + T(" · 인쇄할 수 없는 파일 {0}개 (예: {1})").format(len(fails), os.path.basename(fails[0][0]))
        self.status.emit(msg)

    def list_rows(self, selected_only=False):
        """지금 목록(거른 그대로 보이는 순서) → [(이름, 전체 경로, 크기, 수정 시각, 폴더인지)]"""
        m = self.model_
        sel = set(os.path.normcase(p) for p in self.selected_paths()) if selected_only else None
        out = []
        for e in m.rows:
            if e[0] is None or (len(e) > 7 and e[7]):   # 묶음 머리줄·내 PC 항목
                continue
            full = m.full(e)
            if sel is not None and os.path.normcase(full) not in sel:
                continue
            out.append((e[0], full, e[2], e[3], bool(e[1])))
        return out

    def export_list(self, kind, selected_only=False, dest=None):
        """파일 목록 내보내기 (0.9.116 #23): names·paths = 클립보드, table = 탭 나눈 표 클립보드(엑셀에 붙여넣기), csv = 파일로 저장"""
        rows = self.list_rows(selected_only)
        if not rows:
            self.status.emit(T("⚠ 내보낼 항목이 없습니다"))
            return None
        if kind == "names":
            text = "\r\n".join(r[0] for r in rows)
        elif kind == "paths":
            text = "\r\n".join(r[1] for r in rows)
        else:
            head = [T("이름"), T("크기(바이트)"), T("수정한 날짜"), T("종류"), T("전체 경로")]
            lines = [head] + [[r[0], "" if r[4] or r[2] < 0 else str(r[2]),
                               time.strftime("%Y-%m-%d %H:%M", time.localtime(r[3])) if r[3] else "",
                               T("폴더") if r[4] else (os.path.splitext(r[0])[1].lstrip(".").upper() or T("파일")), r[1]] for r in rows]
            if kind == "csv":
                import csv
                if dest is None:
                    base = os.path.basename(self.path.rstrip("\\")) or "list"
                    start = os.path.join(os.path.expanduser("~"), "Documents", f"{base}_{T('파일 목록').replace(' ', '_')}_{time.strftime('%Y%m%d')}.csv")
                    dest, _f = QtWidgets.QFileDialog.getSaveFileName(self.window(), T("파일 목록 저장"), start, "CSV (*.csv)")
                    if not dest:
                        return None
                try:
                    with open(dest, "w", encoding="utf-8-sig", newline="") as f:   # 엑셀이 한글을 바로 읽게 BOM
                        csv.writer(f).writerows(lines)
                except OSError as ex:
                    log.exception("목록 저장 실패 %s", dest)
                    self.status.emit(T("⚠ 저장하지 못했습니다: {0}").format(ex))
                    return None
                log.info("파일 목록 CSV 저장 %s (%d줄)", dest, len(rows))
                self.status.emit(T("파일 목록 {0}개를 저장했습니다: {1}").format(len(rows), dest))
                return dest
            text = "\r\n".join("\t".join(c.replace("\t", " ") for c in ln) for ln in lines)
        QtWidgets.QApplication.clipboard().setText(text)
        log.info("파일 목록 복사 %s %d개", kind, len(rows))
        self.status.emit(T("파일 목록 {0}개를 복사했습니다").format(len(rows)))
        return text

    def export_menu_items(self):
        sel = len(self.selected_paths()) > 1
        return [(T("이름만 복사"), lambda: self.export_list("names", sel)), (T("전체 경로 복사"), lambda: self.export_list("paths", sel)),
                (T("표로 복사 (엑셀에 붙여넣기)"), lambda: self.export_list("table", sel)), ("-", None),
                (T("CSV 파일로 저장…"), lambda: self.export_list("csv", sel))]

    def toggle_tag(self, paths, tag):
        on = not all(tag in TAGS.tags_of(p) for p in paths)
        TAGS.toggle(paths, tag, on)
        refresh_tags_ui(show_col=on)
        self.status.emit(T("태그 '{0}' {1}: {2}개").format(tag, T("붙임") if on else T("뗌"), len(paths)))

    def new_tag(self, paths):
        name, ok = QtWidgets.QInputDialog.getText(self, T("새 태그"), T("태그 이름 (예: 검수, 최종, 참고)"))
        if ok and name.strip():
            TAGS.new_tag(name.strip())
            TAGS.toggle(paths, name.strip(), True)
            refresh_tags_ui(show_col=True)
            self.status.emit(T("태그 '{0}' {1}: {2}개").format(name.strip(), T("붙임"), len(paths)))

    def clear_tags(self, paths):
        TAGS.clear(paths)
        refresh_tags_ui()

    def add_to_set(self, name, paths):
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, T("새 가상 그룹"), T("가상 그룹 이름 (흩어진 파일을 한곳에 모아 보기 — 진짜 파일은 그대로)"))
            if not ok or not name.strip():
                return
            name = name.strip()
        n = TAGS.add_to_set(name, paths)
        self.status.emit(T("가상 그룹 '{0}' 에 {1}개 넣음 (도구 ▸ 가상 그룹 에서 열기)").format(name, n))

    def file_attrs(self, paths):
        dlg = fileattrs.AttrDialog(paths, lambda n: self.reload("attrs"), self.window())
        dlg.setStyleSheet(self.window().styleSheet())
        dlg.exec()

    def img_batch(self, paths):
        dlg = imgbatch.ImgBatchDialog(paths, None, self.window())
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.setStyleSheet(self.window().styleSheet())
        dlg.show()
        return dlg

    def space_map(self, root):
        m = main_of(self)
        if m is not None:
            return m.space_map(root)

    def _ftp_bg(self, fn, path, msg):
        """FTP 작업(올리기·지우기·새 폴더)을 뒤 스레드에서 → 끝나면 그 폴더를 보는 칸 다시 읽기 + 알림"""
        self.status.emit("⏳ FTP…")
        sg = _undo_signal()

        def run():
            try:
                fn()
                DEV_SIG.done.emit(path, True, "", "")
                sg.done.emit(msg + "  ✕")
            except Exception as ex:
                log.exception("FTP 작업 실패")
                DEV_SIG.done.emit(path, False, f"FTP: {ex}", "")
        threading.Thread(target=run, daemon=True, name="ftp").start()

    def flat_view(self):
        """하위 폴더 펼쳐 보기 (빌드 20): 이 폴더 아래 모든 파일을 한 목록으로 새 탭에 (위치 열 보임, 색인 없이 바로 훑음)"""
        folder = self.path
        if folder == THIS_PC or is_search(folder) or devices.is_dev(folder) or archives.is_arc(folder) or not os.path.isdir(folder):
            self.status.emit(T("⚠ 폴더 안에서만 쓸 수 있습니다 (내 PC·검색 결과 제외)"))
            return
        m = main_of(self)
        pane = next((p for p in m.panes if self in p.views()), None) if m is not None else None
        log.info("하위 폴더 펼쳐 보기 %s", folder)
        if pane is not None:
            pane.add_tab(search_path(FLAT_Q, folder), activate=True)
        else:
            self.openInNewTab.emit(search_path(FLAT_Q, folder))

    def show_selected_only(self):
        """고른 것만 보기 (0.9.127 빌드 5, 토탈 커맨더 참고): 고른 것만 남기고 나머지 숨김 — 다시 누르거나 다른 폴더로 가면 모두"""
        m = self.model_
        if m.only is not None:
            m.only = None
            m.set_filter(m.filter)
            log.info("고른 것만 보기 끔 %s", self.path)
            self.status.emit(T("모두 보기"))
            return
        names = set(self.selected_names())
        if not names:
            self.status.emit(T("⚠ 고른 것이 없습니다 — 먼저 파일을 고르세요"))
            return
        m.only = names
        m.set_filter(m.filter)
        self.view().selectAll()   # 남은 것 = 고른 것 → 다시 골라 둠 (F6 등 바로 이어서)
        log.info("고른 것만 보기 %d개 %s", len(names), self.path)
        self.status.emit(T("고른 {0:,}개만 보기 — 다시 누르면 모두 보기").format(len(names)))

    def select_pattern(self):
        """패턴으로 고르기 (v0.9.89): 맞는 것만 골라 둠 — 필터와 달리 다른 항목도 그대로 보임"""
        txt, ok = QtWidgets.QInputDialog.getText(
            self, T("패턴으로 고르기"),
            T("고를 이름 (* = 아무 글자, 여러 개는 ; 로)\n예:  *.max      *_stand*; *.psd"),
            text=SETTINGS["select_pattern"] or "*.max")
        if not ok or not txt.strip():
            return
        SETTINGS["select_pattern"] = txt.strip()
        n = self.select_by_pattern(txt)
        self.status.emit(T("'{0}' 에 맞는 것 {1:,}개 고름").format(txt.strip(), n) if n else T("⚠ '{0}' 에 맞는 것이 없습니다").format(txt.strip()))

    def select_by_pattern(self, txt):
        import fnmatch
        pats = [x.strip().lower() for x in txt.split(";") if x.strip()]
        pats = [x if ("*" in x or "?" in x) else f"*{x}*" for x in pats]
        sel = QtCore.QItemSelection()
        first = None
        for r, e in enumerate(self.model_.rows):
            if is_group(e):
                continue
            nm = (e[7] or e[0]).lower()
            if any(fnmatch.fnmatch(nm, x) for x in pats):
                sel.select(self.model_.index(r, 0), self.model_.index(r, 0))
                first = r if first is None else first
        self.sel.select(sel, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
        if first is not None:
            ix = self.model_.index(first, 0)
            self.sel.setCurrentIndex(ix, QtCore.QItemSelectionModel.NoUpdate)
            self.view().scrollTo(ix)
        n = len(self.selected_rows())
        log.info("패턴으로 고르기 '%s' → %d개 (%s)", txt, n, self.path)
        return n

    def show_sha256(self):
        """확인값(SHA256) 보기 (v0.9.89) — 고른 파일들, 뒤에서 계산"""
        ps = [p for p in self.selected_paths() if os.path.isfile(p)]
        if not ps:
            self.status.emit(T("⚠ 확인값을 볼 파일을 고르세요"))
            return
        dlg = hashview.HashDialog(ps, main_of(self) or self)
        dlg.show()

    def location_of(self, p):
        """파일의 '폴더 위치' (v0.9.94): 바로 가기(.lnk) = 대상이 있는 폴더·대상 이름, 검색 결과 = 그 파일 폴더·이름.
        지금 폴더 안 일반 파일이면 None (이미 그 위치)"""
        if p.lower().endswith(".lnk"):
            tgt = os.path.expandvars(shellops.link_target(p) or "")
            if tgt and os.path.exists(tgt):
                return (tgt, None) if os.path.isdir(tgt) else (os.path.dirname(tgt), os.path.basename(tgt))
            return None
        loc = os.path.dirname(p)
        if self.path and os.path.normcase(loc) == os.path.normcase(self.path):
            return None
        return loc, os.path.basename(p)

    def open_location(self, new_tab=False, files_only=False):
        """고른 파일의 폴더 위치 열기 + 그 파일 고름 (v0.9.94 사용자 의견: Everything '경로 열기')"""
        ps = [p for p in self.selected_paths() if not (files_only and os.path.isdir(p))]
        loc = next((x for x in (self.location_of(p) for p in ps) if x), None)
        if loc is None:
            return False
        log.info("폴더 위치 열기 %s → %s (새 탭 %s)", ps[:1], loc, new_tab)
        if new_tab:
            self.openLocation.emit(loc[0], loc[1] or "")
        else:
            self.navigate(loc[0], select=loc[1])
        return True

    def pick_label(self, paths):
        """색 라벨 직접 고르기 (v0.9.90) — 탭 색과 같은 윈도우 색 고르기 창"""
        start = QtGui.QColor(labels.tab_hex(LABELS.get(paths[0]) if paths else "") or "#3e63dd")
        c = QtWidgets.QColorDialog.getColor(start, self, T("색 라벨"))
        if c.isValid():
            self.set_label(paths, c.name())
        else:
            log.info("색 라벨 직접 고르기 취소")

    def set_label(self, paths, color):
        LABELS.set(paths, color)
        for m in MODELS:   # 같은 폴더를 연 다른 탭·칸도 바로
            if m.rows:
                m.dataChanged.emit(m.index(0, 0), m.index(len(m.rows) - 1, m.columnCount() - 1), [Qt.BackgroundRole])

    def mouse_override(self, view, ev, pos):
        """v0.9.83 마우스 버튼 지정: 이 조합에 기능이 지정돼 있으면 실행하고 True (기본 동작이면 False).
        pos = 목록 안 누른 자리(그 자리 파일을 고르고 실행) / None = 목록 밖(지금 고른 것 그대로)"""
        combo = keymap.mouse_combo(ev.button(), ev.modifiers())
        act = keymap.mouse_action(SETTINGS["mouse"], combo)
        if act == keymap.BUILTIN:
            return False
        if pos is not None:
            idx = view.indexAt(pos)
            if idx.isValid():
                if not self.sel.isSelected(self.model_.index(idx.row(), 0)):   # 누른 파일을 고름 (탐색기 우클릭과 같게)
                    self.sel.select(self.model_.index(idx.row(), 0), QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
                self.sel.setCurrentIndex(self.model_.index(idx.row(), 0), QtCore.QItemSelectionModel.NoUpdate)   # view.setCurrentIndex 는 고른 것을 그 하나로 바꿈(실측)
            else:
                self.sel.clearSelection()   # 빈 곳 = 지금 폴더에 (새 폴더·붙여넣기 등)
        log.info("마우스 %s → %s (자리 %s, 고른 것 %d)", combo, act, None if pos is None else (pos.x(), pos.y()), len(self.selected_paths()))
        view._eat_release = ev.button()   # 뒤따라오는 뗌도 버림 (Qt 가 뗄 때 그 자리 하나만 다시 고름 — 실측)
        if ev.button() == Qt.RightButton:
            view._eat_ctx = True   # 뒤따라오는 우클릭 메뉴 신호는 버림
        if act == keymap.MENU:
            gp = view.viewport().mapToGlobal(pos if pos is not None else QtCore.QPoint(10, 10))
            cev = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, view.viewport().mapFromGlobal(gp), gp)
            QtCore.QTimer.singleShot(0, lambda: self.context_menu(view, cev))
        elif act != keymap.NONE:
            def run():
                if keymap.SCOPE.get(act) == "window":
                    m = main_of(self)
                    fn = m.win_actions.get(act) if m is not None else None
                    if fn:
                        fn()
                elif not self.run_action(act):
                    log.warning("마우스 기능 실행 못 함 %s", act)
            QtCore.QTimer.singleShot(0, run)   # 누름 처리 안에서 대화상자(삭제 확인 등)를 띄우지 않게
        return True

    def handle_mouse(self, view, ev):
        # 마우스 뒤로/앞으로는 Main.eventFilter 가 창 전체에서 처리
        if self.mouse_override(view, ev, ev.position().toPoint()):
            return True
        if ev.button() == Qt.MiddleButton:
            idx = view.indexAt(ev.position().toPoint())
            if idx.isValid() and self.model_.rows[idx.row()][1]:
                self.openInNewTab.emit(self.model_.full(self.model_.rows[idx.row()]))
            return True
        return False

    # ---------------------------------------------------------- 우클릭
    def _dev_menu(self, gp, paths):
        """휴대폰 안 우클릭 메뉴 (빌드 4) — 윈도우 메뉴는 셸 경로가 없어 못 띄움"""
        m = QtWidgets.QMenu(self)
        here = self.path
        if paths:
            if len(paths) == 1:
                m.addAction(mlabel(T("열기"), "open"), self.open_selected)
            if devices.is_dev(here):
                m.addAction(mlabel(T("잘라내기"), "cut"), lambda: self.do_copy(cut=True))
            m.addAction(mlabel(T("복사"), "copy"), self.do_copy)
            m.addSeparator()
            m.addAction(mlabel(T("다른 칸으로 복사"), "send_copy"), lambda: self.send_to_other(False))
            if devices.is_dev(here):
                m.addAction(mlabel(T("다른 칸으로 이동"), "send_move"), lambda: self.send_to_other(True))
                m.addSeparator()
                m.addAction(mlabel(T("이름 바꾸기"), "rename"), self.do_rename)
                m.addAction(mlabel(T("삭제"), "delete"), self.do_delete)
        else:
            m.addAction(mlabel(T("붙여넣기"), "paste"), self.do_paste)
            m.addAction(mlabel(T("새 폴더"), "new_folder"), self.do_new_folder)
            m.addSeparator()
            m.addAction(mlabel(T("새로 고침"), "refresh"), lambda: self.reload("menu"))
        m.exec(gp)

    def _arc_menu(self, gp, paths):
        """압축 파일 안 우클릭 (빌드 20) — 읽기 전용: 열기·복사·다른 칸으로 꺼내기"""
        m = QtWidgets.QMenu(self)
        if paths:
            if len(paths) == 1:
                m.addAction(mlabel(T("열기"), "open"), self.open_selected)
            m.addAction(mlabel(T("복사"), "copy"), self.do_copy)
            m.addSeparator()
            m.addAction(mlabel(T("다른 칸으로 꺼내기 (복사)"), "send_copy"), lambda: self.send_to_other(False))
            if archives.is_ftp(self.path):   # 0.9.109 FTP 는 고치기도 됨
                m.addSeparator()
                m.addAction(mlabel(T("이름 바꾸기"), "rename"), self.do_rename)
                m.addAction(mlabel(T("삭제 (서버에서)"), "delete"), self.do_delete)
        elif archives.is_ftp(self.path):
            m.addAction(mlabel(T("붙여넣기 (올리기)"), "paste"), self.do_paste)
            m.addAction(mlabel(T("새 폴더"), "new_folder"), self.do_new_folder)
            m.addSeparator()
            m.addAction(mlabel(T("새로 고침"), "refresh"), lambda: self.reload("menu"))
            m.addAction(T("FTP 연결 끊기"), lambda: (ftpfs.close_all(), self.navigate(THIS_PC)))
        else:
            arc = archives.split(self.path)[0]
            m.addAction(T("압축 파일 전체를 다른 칸으로 풀기"), lambda: self._arc_extract_all(arc))
            m.addSeparator()
            m.addAction(mlabel(T("새로 고침"), "refresh"), lambda: self.reload("menu"))
        m.exec(gp)

    def _arc_extract_all(self, arc):
        main = main_of(self)
        tp = main.other_pane(self.pane()) if main is not None else None
        tv = tp.view() if tp else None
        if tv is None or tv.path == THIS_PC or is_search(tv.path) or archives.is_arc(tv.path):
            self.status.emit(T("⚠ 보낼 칸이 없습니다 (다른 칸에서 폴더를 열어 두세요)"))
            return
        top = [e[5] for e in archives.list_dir(archives.make(arc))]
        log.info("압축 전체 풀기 %s → %s", arc, tv.path)
        self.file_op(top, tv.path, False, select_in=tv)

    def context_menu(self, view, ev):
        _t0 = time.perf_counter()   # 0.9.123 우클릭 지연 진단 (4Dir 항목 준비 시간)
        vpt = view.viewport().mapFromGlobal(ev.globalPos())
        # 0.9.175 빌드 5: 목록 칸 밖(양옆·아래 빈 띠) = 빈 곳 — indexAt 은 칸 밖 아래 자리도 가려진 줄 번호를 돌려줌(실측 10번째 줄)
        idx = view.indexAt(vpt) if view.viewport().rect().contains(vpt) else QtCore.QModelIndex()
        if idx.isValid() and not self.sel.isSelected(self.model_.index(idx.row(), 0)):
            self.sel.select(self.model_.index(idx.row(), 0), QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
            view.setCurrentIndex(self.model_.index(idx.row(), 0))
        if not idx.isValid():
            self.sel.clearSelection()
        paths = self.selected_paths() if idx.isValid() else []
        names = self.selected_names() if idx.isValid() else []
        gp = ev.globalPos()
        x, y = phys_pt(gp)   # 화면 배율 보정 (Qt 논리좌표 → 물리 픽셀). 0.9.166 빌드 3: 모니터 시작점 기준 (이슈 #26 보조 모니터에서 메뉴가 오른쪽 끝)
        pane = self.pane()

        if is_search(self.path):
            self._search_menu(gp, x, y, paths)
            return
        if devices.is_dev(self.path) or any(devices.is_dev(p) for p in paths):   # 휴대폰: 윈도우 우클릭 메뉴 대신 4Dir 메뉴
            self._dev_menu(gp, paths)
            return
        if archives.is_arc(self.path):   # 빌드 20 압축 안: 읽기 전용 4Dir 메뉴
            self._arc_menu(gp, paths)
            return

        if self.path == THIS_PC and not paths:
            # 내 PC 빈 곳: 윈도우 메뉴가 없으므로 기본 메뉴를 직접 보여줌 (아무것도 안 뜨면 고장처럼 보임)
            m = QtWidgets.QMenu(self)
            if pane:
                pane.fill_view_menu(m.addMenu(mlabel(T("보기"), None, "V")))
                pane.fill_sort_menu(m.addMenu(mlabel(T("정렬 기준"), None, "O")))
            m.addAction(mlabel(T("새로 고침"), "refresh", "E"), lambda: self.reload("menu"))
            m.addSeparator()
            fill_fav_menu(m.addMenu(QE_FAV), self.navigate, None)
            m.addSeparator()
            for label, uri in WIN_SETTINGS:
                m.addAction(label, lambda uri=uri: open_settings(uri))
            m.addAction(T("속성 (시스템 정보)"), lambda: open_settings("ms-settings:about"))
            m.exec(gp)
            return

        # 윈도우 메뉴 맨 위에 끼워 넣는 우리 항목: [(표시, 콜백) 또는 (표시, [(하위표시, 콜백)…])]
        extras = []
        # 0.9.109 빌드 5 (사용자 11/6 '오른쪽 메뉴 정리'): 자주 쓰는 것만 위에, 나머지 4Dir 기능은 '4Dir 도구 ▸' 하나로
        #   순서: 대상 위치 · 새 탭 · 다른 칸으로 복사/이동 · 압축/WebP · 색 라벨/태그/가상 그룹 · 4Dir 도구 ▸ · 윈도우 고정·경로 복사 · 터미널 · ★즐겨찾기
        if paths:
            dirs = [p for p in paths if os.path.isdir(p)]
            if dirs:
                extras.append((mlabel(T("새 탭에서 열기"), "open_new_tab"), lambda: [self.openInNewTab.emit(p) for p in dirs]))
            main = main_of(self)
            if self.path != THIS_PC and main is not None:
                tg = [(T('칸 {0}: {1}').format(p.idx + 1, p.view().path), p.view()) for p in main.panes
                      if p.isVisible() and p is not pane and p.view() and p.view().path != THIS_PC]
                if tg:
                    extras.append((mlabel(T("다른 칸으로 복사"), "send_copy"), [(t, (lambda v=v: self.send_to_other(False, v))) for t, v in tg]))
                    extras.append((mlabel(T("다른 칸으로 이동"), "send_move"), [(t, (lambda v=v: self.send_to_other(True, v))) for t, v in tg]))
            # 윈도우 11 새 메뉴에만 있는 것 (v0.9.54, 사용자 제보) — "unless" = 윈도우 메뉴에 그 동사가 있으면 우리 것은 숨김
            if self.path != THIS_PC:
                extras.append((mlabel(T("압축"), None), [(T("ZIP 파일"), lambda: self.do_compress("zip")),
                                                         (T("7z 파일"), lambda: self.do_compress("7z")),
                                                         (T("TAR 파일"), lambda: self.do_compress("tar"))]))
                import imgconvert   # WebP 변환 (v0.9.66) — webp 를 골랐을 때만 (사용자: '그림 변환' 은 뭔지 모름 → 이름·대상을 webp 로)
                conv = [(lbl, (lambda f=f: self.do_convert(paths, f))) for f, lbl in (("png", T("PNG로 저장")), ("jpg", T("JPG로 저장")))
                        if imgconvert.targets_for(imgconvert.webp_only(paths), f)]
                if conv and not is_search(self.path):
                    extras.append((mlabel(T("WebP 변환"), None), conv))
            if len(paths) == 1 and paths[0].lower().endswith(".lnk") and self.location_of(paths[0]):   # v0.9.94
                extras.insert(0, (mlabel(T("대상 위치 열기"), None), lambda: self.open_location(new_tab=False)))
            if self.path != THIS_PC:   # 색 라벨 (v0.9.89) — 4Dir 안에만 저장
                cur = {LABELS.get(p) for p in paths}
                own = next(iter(cur)) if len(cur) == 1 and next(iter(cur)) and next(iter(cur)) not in labels.TAB_HEX else ""
                extras.append((T("색 라벨"), [({"t": lbl, "chk": cur == {k}}, (lambda k=k: self.set_label(paths, k))) for k, lbl, _s in labels.TAB_COLORS]
                               + [("-", None), ({"t": T("다른 색 고르기…"), "chk": bool(own)}, lambda: self.pick_label(paths)),
                                  (T("색 라벨 지우기"), lambda: self.set_label(paths, None))]))
                rcur = {RATINGS.get(p) for p in paths}   # 0.9.116 별점
                extras.append((ti(T("별점"), "star"), [({"t": labels.Ratings.text(k) + mlabel("", f"rate_{k}"), "chk": rcur == {k}}, (lambda k=k: self.set_rating(paths, k))) for k in range(5, 0, -1)]
                               + [("-", None), (T("별점 빼기"), lambda: self.set_rating(paths, 0))]))
                tg_items = [({"t": t, "chk": all(t in TAGS.tags_of(p) for p in paths)}, (lambda t=t: self.toggle_tag(paths, t))) for t in TAGS.all_tags()]
                extras.append((ti(T("태그"), "tag"), tg_items + ([("-", None)] if tg_items else []) + [(T("새 태그…"), lambda: self.new_tag(paths))]
                               + ([(T("태그 모두 떼기"), lambda: self.clear_tags(paths))] if any(TAGS.tags_of(p) for p in paths) else [])))
                st_items = [(n, (lambda n=n: self.add_to_set(n, paths))) for n in TAGS.all_sets()]
                extras.append((ti(T("가상 그룹에 넣기"), "group"), st_items + ([("-", None)] if st_items else []) + [(T("새 가상 그룹…"), lambda: self.add_to_set(None, paths))]))
                tools = []   # 4Dir 도구 ▸
                if main is not None:
                    tools.append((ti(mlabel(T("이름 일괄 변경…"), "rename" if len(paths) > 1 and not self.multi_inline() else None), "rename"), lambda: main.open_batch_rename(self.selected_paths())))
                tools.append((ti(mlabel(T("날짜·속성 바꾸기…"), "file_attrs"), "attrs"), lambda: self.file_attrs(paths)))
                if any(imgbatch.is_image(p) for p in paths):
                    tools.append((ti(mlabel(T("그림 크기·형식 바꾸기…"), "img_batch"), "imgbatch"), lambda: self.img_batch(paths)))
                if any(os.path.isfile(p) for p in paths):
                    tools.append((ti(mlabel(T("확인값(SHA256) 보기"), "sha256"), "sha"), self.show_sha256))
                if len(paths) == 1 and os.path.isfile(paths[0]):
                    tools.append((ti(mlabel(T("글자·16진수로 보기"), "view_file"), "hexview"), self.view_file))
                if dirs:
                    tools.append((ti(mlabel(T("디스크 사용량 트리맵"), "space_map"), "treemap"), lambda: self.space_map(dirs[0])))
                if len(paths) == 1 and mediaedit.can_edit(paths[0]):   # 0.9.111
                    tools.append((ti(T("동영상·GIF 편집…"), "mediaedit"), lambda p=paths[0]: open_media_edit(p, 0, self.window())))
                if main is not None:   # 0.9.112 빌드 3: 파일·폴더 우클릭에도 (사용자: 메뉴가 없다)
                    tools.append((ti(mlabel(same_folder_label(), "same_folder"), "compare"), main.same_folder_other))
                tools += self.more_tools(paths, dirs)   # 0.9.116 새 도구들
                extras.append((T("4Dir 도구"), tools))
            if dirs:
                extras.append(({"t": T("윈도우 즐겨찾기에 고정"), "unless": {"pintohome"}}, lambda: self.do_verb(dirs, "pintohome")))
                extras.append(({"t": T("시작 화면에 고정"), "unless": {"pintostartscreen"}}, lambda: self.do_verb(dirs, "pintostartscreen")))
            extras.append(({"t": T("경로로 복사"), "unless": {"copyaspath"}}, lambda: shellops.copy_as_path(paths)))
            extras.append((T("경로 복사 형식"), [(f"{nm}   {txt.splitlines()[0][:60]}", (lambda txt=txt: copy_text(txt)))
                                                for nm, txt in fileutil.path_formats(paths)]))   # 0.9.116 #18
            if len(paths) == 1 and archives.is_archive_file(paths[0]) and os.path.isfile(paths[0]):   # 빌드 20
                extras.append((T("압축 파일 보기"), lambda p=paths[0]: self.navigate(archives.make(p))))
            if len(paths) == 1 and dirs:
                extras.append((T("터미널에서 열기"), lambda: shellops.open_terminal(dirs[0])))
            if len(paths) == 1 and not (devices.is_dev(paths[0]) or archives.is_arc(paths[0])) and os.path.exists(paths[0]):   # 0.9.128
                extras.append((T("윈도우 탐색기에서 열기"), lambda p=paths[0]: reveal_in_explorer(p)))
        favs =[((f"{d['group']} ▸ {d['name']}" if d.get("group") else d["name"]), (lambda p=d["path"]: open_fav_entry(p, self.navigate))) for d in FAV.items]
        if not paths and self.path != THIS_PC:
            favs += [("-", None), (mlabel(T("이 폴더를 ★4Dir 즐겨찾기에 추가"), "add_fav"), lambda: FAV.add(self.path))]
        fav_entry = (QE_FAV, favs or [(T("(비어 있음)"), lambda: None)])
        newfolder = None
        if paths:
            # 0.9.109 빌드 6 (사용자 11/6): ★ 즐겨찾기 둘은 맨 위로 모으고, 나머지는 많이 쓰는 순
            order = [T("대상 위치 열기"), T("새 탭에서 열기"), T("다른 칸으로 복사"), T("다른 칸으로 이동"), T("경로로 복사"), T("경로 복사 형식"),
                     T("압축"), T("WebP 변환"), T("터미널에서 열기"), T("윈도우 탐색기에서 열기"), T("압축 파일 보기"), T("색 라벨"), T("별점"), T("태그"),
                     T("가상 그룹에 넣기"), T("4Dir 도구"), T("윈도우 즐겨찾기에 고정"), T("시작 화면에 고정")]

            def rank(e):
                t = e[0]["t"] if isinstance(e[0], dict) else e[0]
                t = t.split("	")[0].replace("&", "")
                return next((i for i, o in enumerate(order) if t.startswith(o.replace("&", ""))), len(order))
            files = [p for p in paths if p not in dirs and os.path.isfile(p)]   # 0.9.114 파일도 즐겨찾기에 (이슈 #8)
            extras = [fav_entry] + ([(QE_FAV_ADD, lambda: [FAV.add(p) for p in dirs] + [FAV.add(p, file=True) for p in files])]
                                    if dirs or files else []) + sorted(extras, key=rank)
        else:
            # 빈 곳: 윈도우 탐색기 빈 곳 메뉴 순서 (0.9.149 토론 #14 + 사용자 11/24 '웬만한 건 탐색기와 비슷한 위치')
            # 보기 · 정렬 기준 · 새로 고침 ─ 붙여넣기 · 되돌리기(=실행 취소) ─ 4Dir 항목 ─ 윈도우 항목들(추가 프로그램 · 새 폴더 · 새로 만들기 ▸ · 속성)
            # 4Dir '새 폴더'(만들고 바로 이름 편집)는 윈도우 '새 폴더' 자리에 (전: 맨 위 — 10/8 순서)
            v = self
            if pane:
                extras.append((mlabel(T("보기"), None, "V"), [({"t": lbl, "chk": pane.mode == k}, (lambda k=k: pane.set_mode(k))) for k, lbl, _ in VIEW_MODES]))
            srt = [({"t": lbl, "chk": c == v.model_.sort_col}, (lambda c=c: v.set_sort(c, v.model_.sort_order))) for c, lbl in SORT_COLS]
            srt += [("-", None)] + [({"t": lbl, "chk": o == v.model_.sort_order}, (lambda o=o: v.set_sort(v.model_.sort_col, o)))
                                    for o, lbl in ((Qt.AscendingOrder, T("오름차순")), (Qt.DescendingOrder, T("내림차순")))]
            extras.append((mlabel(T("정렬 기준"), None, "O"), srt))
            extras.append((mlabel(T("새로 고침"), "refresh", "E"), lambda: self.reload("menu")))
            extras.append(("-", None))
            extras.append(({"t": mlabel(T("붙여넣기"), "paste", "P"), "off": not shellops.get_clipboard()[0] and not QtWidgets.QApplication.clipboard().mimeData().hasImage()}, self.do_paste))
            main = main_of(self)
            undo_t = mlabel(T("되돌리기"), None, "U") + (" — " + UNDO[-1][2].replace("&", "&&") if UNDO else "")
            undo_t += ("\t" + key_text("undo")) if key_text("undo") else ""
            extras.append(({"t": undo_t, "off": not UNDO}, lambda: main.undo(self) if main is not None else None))
            extras.append(("-", None))
            if pane and not pane.tabrow.isVisibleTo(pane):   # v0.9.78: 탭 줄을 숨겨 + 버튼이 없을 때만 (마우스로도 새 탭)
                extras.append((mlabel(T("새 탭"), "new_tab"), lambda: pane.add_tab(new_tab_path(self.path), focus=True)))
            tools = [(ti(mlabel(T("패턴으로 고르기…"), "select_pattern"), "pattern"), self.select_pattern),   # 0.9.109 빌드 5: 빈 곳도 '4Dir 도구 ▸' 하나로
                     (ti(mlabel(T("하위 폴더 펼쳐 보기"), "flat_view"), "flat"), self.flat_view)]
            if main_of(self) is not None:
                tools.append((ti(mlabel(T("두 칸 비교"), "compare"), "compare"), main_of(self).compare_panes))
                tools.append((ti(mlabel(same_folder_label(), "same_folder"), "compare"), main_of(self).same_folder_other))   # 0.9.112
                tools.append((ti(mlabel(T("중복 파일 찾기…"), "find_dupes"), "dupes"), lambda: main_of(self).find_dupes(self)))
            tools.append((ti(mlabel(T("디스크 사용량 트리맵"), "space_map"), "treemap"), lambda: self.space_map(self.path)))
            tools += self.more_tools_here()   # 0.9.116 새 도구들 (지금 폴더 대상)
            extras.append((T("4Dir 도구"), tools))
            extras.append((T("터미널에서 열기"), lambda: shellops.open_terminal(self.path)))   # 윈도우 11 빈 곳 메뉴처럼 (v0.9.54)
            extras.append((ti(T("파일 목록 내보내기"), "export"), self.export_menu_items()))   # 0.9.116 #23
            extras.append(fav_entry)
            newfolder = (mlabel(T("새 폴더"), "new_folder", "N"),
                         {T("새 폴더"), "새 폴더", "new folder"},   # 윈도우 '새 폴더' 항목 글자 (윈도우 언어) → 그 자리에 4Dir 새 폴더
                         self.do_new_folder)

        spec, calls = [], []
        for label, cb in extras:
            if label == "-":
                spec.append("-")
            elif isinstance(cb, list):
                spec.append((label, [t for t, _ in cb]))
                calls += [c for t, c in cb if t != "-"]
            else:
                spec.append(label)
                calls.append(cb)
        if newfolder:
            calls.append(newfolder[2])
        folder, items = (self.path, names) if self.path != THIS_PC else ("", paths)
        before = {e[0] for e in self.model_.all}
        log.info("우클릭 4Dir 항목 준비 %.0fms (고른 것 %d개)", (time.perf_counter() - _t0) * 1000, len(paths))
        shift = bool(QtWidgets.QApplication.keyboardModifiers() & Qt.ShiftModifier)
        if menu_async() and self._ctx_menu_async(gp, x, y, extras, spec, calls, newfolder, folder, items, paths, names, before, shift):
            return
        log.info("우클릭 예전 방식 (다 뜰 때까지 기다림)")
        unblock = False   # 0.9.171 빌드 2: True = 끈 항목까지 (윈도우 메뉴 전체 보기)
        if not shift and self.path != THIS_PC and menuwarm.need_quick(self.path):
            # 0.9.170: 윈도우 메뉴가 오래 걸리는 폴더(데우는 중·이번에 3초 넘었던 곳) → 4Dir 메뉴 바로, 윈도우 메뉴는 맨 아래 항목으로
            log.info("우클릭 4Dir 메뉴 먼저 (폴더 상태 %s): %s", menuwarm.state(self.path), self.path)
            if not self._quick_menu(gp, extras, newfolder, paths):
                return
            log.info("4Dir 메뉴 → 윈도우 메뉴 전체 보기")
            unblock = True
        while True:   # 0.9.171 빌드 2 리뷰 6: 끈 항목이 있으면 메뉴 맨 아래 '윈도우 메뉴 전체 보기' → 고르면 막기 없이 한 번 더
            r, again = self._ctx_menu_old(gp, names, paths, folder, items, x, y, spec, calls, newfolder, unblock)
            if not again:
                break
            log.info("우클릭(예전 방식) 메뉴 맨 아래 '전체 보기' → 끈 항목까지 다시 띄움")
            unblock = True
        if r and r[0] == "rename":
            self.do_rename()
        elif r and r[0] == "extra":
            calls[r[1]]()
        elif r and r[0] == "invoked" and not paths and (r[1] == "NewFolder" or r[1].startswith(".")):
            # '새로 만들기 ▸ 폴더/텍스트 문서…' → 생긴 항목을 이름 편집 상태로 (탐색기와 같게, 10/8 사용자 요청)
            self.new_from = (before, time.time(), "edit", self.path)
            log.info("새로 만들기(%s) → 생기면 이름 편집", r[1])

    def _ctx_menu_old(self, gp, names, paths, folder, items, x, y, spec, calls, newfolder, unblock):
        """예전 방식 윈도우 메뉴 한 번 (화면 스레드). 반환: (결과, 맨 아래 '전체 보기' 골랐는지) — 결과의 extra 번호는 calls 기준"""
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)   # 0.9.169: 윈도우 셸 확장이 메뉴를 채우는 동안 모래시계 (12/5 중국 사용자 7.9초)
        cur = [True]

        def _ready():
            if cur[0]:
                cur[0] = False
                QtWidgets.QApplication.restoreOverrideCursor()
        shellops.ShellMenu.last_timing = {}
        sw = stacksample.watch(threading.get_native_id(), "화면 스레드 우클릭(예전 방식)", allow_ui=True)   # 0.9.171 빌드 1 느린 순간 기록
        t_b = time.perf_counter()   # 0.9.171 빌드 2: 끈 확장을 화면 스레드에 막기 등록 → 메뉴 닫히면 해제
        try:
            blk = [] if unblock else menublock.apply_on_this_thread()
        except Exception:
            log.exception("우클릭(예전 방식) 끈 항목 막기 실패")
            blk = []
        t_b = (time.perf_counter() - t_b) * 1000
        h0 = menublock.thread_hits()
        n_ex = len(calls) - (1 if newfolder else 0)   # extras 콜백 수 = tail 첫 번호
        # 맨 아래(속성 밑): 늘 '우클릭 메뉴 항목 고르기…'(12/6 사용자) + 끈 항목이 막혔으면 '윈도우 메뉴 전체 보기'
        tail = (T("우클릭 메뉴 항목 고르기…"),) + ((T("끈 항목까지 모두 보기"),) if (blk or (not unblock and menublock.text_off())) else ())   # 0.9.172 빌드 1
        try:
            try:
                r = shellops.ShellMenu.show(self.hwnd(), folder, items, x, y, extras=spec, ready=_ready, tail=tail,
                                            newfolder=newfolder[:2] if newfolder else None, after_open=bool(paths),   # 0.9.149 파일 메뉴 = '열기' 묶음 아래
                                            extended=bool(QtWidgets.QApplication.keyboardModifiers() & Qt.ShiftModifier),
                                            openwith=(lambda app, ps=list(paths): open_with_handoff(ps, app)) if paths else None)
            finally:
                ss = sw.stop()
                t_r = time.perf_counter()
                try:
                    menublock.revoke_on_this_thread()
                except Exception:
                    log.exception("우클릭(예전 방식) 막기 해제 실패")
                if blk or unblock:
                    hits = menublock.hits_since(h0)
                    log.info("우클릭(예전 방식) 막은 확장 %d개(%s) · 막힘 %s · 화면 스레드 등록 %.2fms 해제 %.2fms%s", len(blk), ", ".join(blk[:12]),
                             ", ".join(f"{n} {k}번" for n, k in hits.items()) or "없음",
                             t_b, (time.perf_counter() - t_r) * 1000, " · 전체 보기(끈 항목까지)" if unblock else "")
                if ss:
                    log.info("우클릭(예전 방식) %s", ss["line"])
                    for x_ in ss["stacks"]:
                        log.info("  %s", x_)
                    slow_stack_notice(ss)
        except Exception:
            _ready()
            log.exception("셸메뉴 실패 → 기본 메뉴")
            r = self._fallback_menu(gp, names)
        _ready()   # 메뉴 쪽이 못 불렀어도 커서는 반드시 되돌림
        if "항목채우기(셸 확장)" in shellops.ShellMenu.last_timing and self.path != THIS_PC:   # 0.9.170: 다음 우클릭을 4Dir 메뉴 먼저로 할지 (메뉴를 다 만든 때만)
            menuwarm.mark(self.path, shellops.ShellMenu.last_timing["항목채우기(셸 확장)"], synced=bool(self.model_.cloud))
        slow_probe(shellops.ShellMenu.last_timing, paths[0] if paths else self.path)
        if tail and r and r[0] == "extra":
            if r[1] == n_ex:
                self._open_ctx_ext_from_menu()
                return None, False
            if len(tail) > 1 and r[1] == n_ex + 1:
                return None, True
            if r[1] >= n_ex + len(tail):   # 새 폴더 콜백은 tail 다음 번호
                r = ("extra", r[1] - len(tail))
        return r, False

    def _new_menu_job(self, folder, items, x, y, spec, shift, newfolder=None, after_open=False, openwith_paths=None):
        """0.9.171: 메뉴 전용 스레드에 맡길 윈도우 메뉴 하나 (결과는 화면 스레드의 _menu_late·_menu_done)"""
        job = menuhost.Job(self.hwnd(), folder, items, x, y, extras=spec, extended=shift, newfolder=newfolder, after_open=after_open)
        if openwith_paths:
            job.openwith = lambda app, ps=list(openwith_paths): open_with_handoff(ps, app)
            job.copy = lambda cut, j=job: self._menu_copy(j, cut)
        job.on_ready = lambda j: MAIN_CALL.call.emit(lambda: self._menu_late(j))
        job.on_done = lambda j: MAIN_CALL.call.emit(lambda: self._menu_done(j))
        return job

    @staticmethod
    def _menu_cursor(job, on):
        """메뉴 하나에 모래시계 한 번만 켜고 한 번만 되돌림"""
        if on and not job.info.get("cursor"):
            job.info["cursor"] = True
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
        elif not on and job.info.get("cursor"):
            job.info["cursor"] = False
            QtWidgets.QApplication.restoreOverrideCursor()

    def _menu_busy_check(self):
        """메뉴 스레드 상태. 윈도우 메뉴가 떠 있는데 다시 우클릭이면 그 메뉴를 닫고 '한가함'으로 봄"""
        b = menuhost.busy()
        if b and b[0] == "show":
            log.info("윈도우 메뉴가 떠 있는데 다시 우클릭 → 그 메뉴 닫기 (%.1f초째 떠 있었음)", b[1])
            menuhost.end_menu()
            t0 = time.perf_counter()
            while menuhost.busy() and menuhost.busy()[0] == "show" and time.perf_counter() - t0 < 0.3:
                time.sleep(0.01)
            b = menuhost.busy()
            if b and b[0] == "show":
                b = None   # 닫히는 중 — 곧 비므로 기다려 봄
        return b

    def _ctx_menu_async(self, gp, x, y, extras, spec, calls, newfolder, folder, items, paths, names, before, shift):
        """0.9.171 빌드 1 기다리지 않는 우클릭 (12/6 중국 사용자 0.9.170: D:\\下载 png 우클릭, 평소 0.2~0.3초 · 50분 쉰 뒤 한 번 7.8초 멈춤).
        윈도우 메뉴는 메뉴 전용 스레드(menuhost)가 만들고, 화면은 최대 0.5초만 기다림 → 넘으면 4Dir 메뉴(_quick_menu)를 먼저.
        0.9.172 빌드 4 (12/7 사용자 '한번에 뜨는걸로'): 기다림 menuhost.WAIT_MS 5초 — 보통 1~2초 늦어도 완성된 윈도우 메뉴 한 번.
        Shift = 기다림 없이 윈도우 메뉴(준비되면 뜸). 폴더 상태(menuwarm)가 느린 곳·메뉴 스레드가 바쁠 때 = 바로 4Dir 메뉴.
        반환 False = 메뉴 스레드를 못 띄움 → 부른 쪽이 예전 방식으로"""
        if not menuhost.start(MAIN_CALL.call.emit):
            log.warning("메뉴 스레드 못 띄움 → 예전 방식")
            return False
        menuhost.cancel_waiting("새 우클릭")   # 리뷰 나: 준비되면 띄우려던 앞 메뉴는 취소
        b = self._menu_busy_check()
        job = self._new_menu_job(folder, items, x, y, spec, shift, newfolder=newfolder[:2] if newfolder else None,
                                 after_open=bool(paths), openwith_paths=paths)
        job.info = {"kind": "ctx", "path": self.path, "paths": list(paths), "names": list(names), "calls": calls, "before": before,
                    "cloud": bool(self.model_.cloud), "busy": b, "wait": 0.0, "route": "", "gp": gp,
                    "rebuild": (folder, items, x, y, spec, shift, newfolder, paths, calls)}
        self._menu_add_full_tail(job)
        if shift:
            job.info["route"] = "Shift(기다림 없이 윈도우 메뉴)"
            self._menu_cursor(job, True)
            job.want_show = True
            menuhost.submit(job)
            log.info("우클릭 #%d %s · 메뉴 스레드 %s", job.id, job.info["route"], f"바쁨({b[0]} {b[1]:.1f}초째)" if b else "한가")
            return True
        route = None
        if b and b[0] not in ("build", "대기", "keep"):   # 0.9.172 빌드 11: 켤 때 도우미 미리 붙잡기(keep)도 기다림 · 0.9.172 빌드 10: 앞 메뉴를 만드는 중이면 바로 4Dir 메뉴 대신 기준 시간까지 기다림 (12/7 로그 #3·#4: 0.1~0.4초면 됐는데 4Dir 메뉴)
            route = f"메뉴 스레드 바쁨({b[0]} {b[1]:.1f}초째) → 4Dir 메뉴 먼저"
        elif self.path != THIS_PC and menuwarm.need_quick(self.path):
            route = f"폴더 상태 {menuwarm.state(self.path)} → 4Dir 메뉴 먼저"
        menuhost.submit(job)
        wait_ms = QUICK_FIRST_MS if SETTINGS["ctx_quick_menu"] else menuhost.WAIT_MS   # 0.9.172 빌드 6: 기본 0.5초 (끄면 5초까지 기다렸다 한 번에)
        if route is None:
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                job.built.wait(wait_ms / 1000)
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            job.info["wait"] = (time.perf_counter() - job.t_submit) * 1000
            if job.state == "ready" and menuhost.show(job):
                job.info["route"] = "바로 윈도우 메뉴"
                log.info("우클릭 #%d 바로 윈도우 메뉴 (기다림 %.0fms)", job.id, job.info["wait"])
                return True
            if job.state == "done" and job.result and job.result[0] == "error":
                job.info["route"] = "만들기 실패 → 기본 메뉴"
                log.info("우클릭 #%d 셸메뉴 실패 → 기본 메뉴", job.id)
                self._fallback_menu(gp, names)
                return True
            route = f"{wait_ms}ms 넘음 → 4Dir 메뉴 먼저"
        job.info["route"] = route
        log.info("우클릭 #%d %s (기다림 %.0fms): %s", job.id, route, job.info["wait"], self.path)
        full = self._quick_menu(gp, extras, newfolder, paths,
                                tip=T("윈도우 메뉴가 늦어 4Dir 메뉴를 먼저 보여 줍니다. Shift 를 누른 채 우클릭하면 윈도우 메뉴를 기다려 띄웁니다."), job=job)
        if not full:
            menuhost.cancel(job, "4Dir 메뉴에서 끝남")
            return True
        job.info["t_full"] = time.perf_counter()
        if menublock.off_list() and not job.info.get("auto_swap"):   # 저절로 바뀐 것(빌드 3)은 끈 항목 없는 평소 메뉴 그대로 · 0.9.171 빌드 2: 끈 항목이 있으면 막기 없이 새로 만들어 띄움 (만들던 것은 버림)
            if job.state == "ready" and job.block_hits == 0:   # 리뷰 4: 이번 메뉴엔 막힌 확장이 없었음 → 그대로
                log.info("우클릭 #%d 전체 보기 — 막힌 확장 없음 → 만든 것 그대로", job.id)
            else:
                menuhost.cancel(job, "전체 보기 — 끈 항목까지 다시 만듦")
                self._menu_rebuild_unblocked(job, route + " → 전체 보기(끈 항목까지)")
                return True
        if job.state == "done":
            log.info("우클릭 #%d 전체 보기 — 윈도우 메뉴 만들기 실패 → 기본 메뉴", job.id)
            self._fallback_menu(gp, names)
            return True
        if job.state == "ready":
            job.info["full_wait"] = 0.0
            log.info("우클릭 #%d 전체 보기 → 준비돼 있어 바로", job.id)
        else:
            self._menu_cursor(job, True)
            self.status.emit(T("윈도우 메뉴 준비 중…"))
            log.info("우클릭 #%d 전체 보기 → 아직 준비 중 (모래시계, 준비되면 같은 자리에)", job.id)
        menuhost.show(job)
        return True

    def _menu_add_full_tail(self, job):
        """0.9.171 빌드 2 윈도우 메뉴 맨 아래(속성 밑) 우리 항목 (콜백은 extras 다음·새 폴더 앞 번호):
        늘 '우클릭 메뉴 항목 고르기…'(12/6 사용자 요청) + 끈 항목이 있으면 '윈도우 메뉴 전체 보기'(리뷰 6)"""
        if "rebuild" not in job.info:
            return
        base = job.info["calls"]
        k = len(base) - (1 if job.newfolder else 0)
        labels = [T("우클릭 메뉴 항목 고르기…")]
        cbs = [lambda: self._open_ctx_ext_from_menu()]
        if not job.unblocked and ctx_menu_any_off():   # 0.9.172 빌드 1: 글자로 숨긴 것도 · 이름 '끈 항목까지 모두 보기'
            labels.append(T("끈 항목까지 모두 보기"))
            cbs.append(lambda j=job: self._menu_rebuild_unblocked(j, "메뉴 맨 아래 전체 보기(끈 항목까지)"))
        job.tail = tuple(labels)
        job.info["calls"] = base[:k] + cbs + base[k:]

    def _open_ctx_ext_from_menu(self):
        log.info("우클릭 메뉴 맨 아래 '우클릭 메뉴 항목 고르기' → 창 열기")
        open_ctx_ext_dialog(self.window())

    def _menu_rebuild_unblocked(self, job, route):
        """끈 항목까지 다 (막기 없이) 같은 대상 메뉴를 새로 만들어 준비되면 띄움 — 화면 스레드"""
        folder, items, x, y, spec, shift, newfolder, paths, calls = job.info["rebuild"]
        job2 = self._new_menu_job(folder, items, x, y, spec, shift, newfolder=newfolder[:2] if newfolder else None,
                                  after_open=bool(paths), openwith_paths=paths)
        job2.unblocked = True
        job2.info = dict(job.info)
        job2.info.pop("cursor", None)
        job2.info["calls"] = calls
        self._menu_add_full_tail(job2)   # 다시 만든 메뉴에도 '항목 고르기' (전체 보기는 빠짐 — unblocked)
        job2.info["route"] = route
        self._menu_cursor(job2, True)
        self.status.emit(T("윈도우 메뉴 준비 중…"))
        job2.want_show = True
        menuhost.submit(job2)
        log.info("우클릭 #%d %s → #%d 로 다시 만듦 (끈 것 %d개)", job.id, route, job2.id, len(menublock.off_list()))
        return job2

    def _menu_why(self, job):
        """늦게 준비된 메뉴(또는 그 대신 뜰 기본 메뉴)를 지금 띄우면 안 되는 이유. 빈 글자 = 띄워도 됨"""
        try:
            if not self.isVisible():
                return "칸이 안 보임(탭·창 바뀜)"
            if self.path != job.info["path"]:
                return "폴더 바뀜"
            if self.selected_paths() != job.info["paths"]:
                return "선택 바뀜"
            if QtWidgets.QApplication.activePopupWidget() is not None:
                return "다른 메뉴가 떠 있음"
            if not menuhost.fg_is_ours():   # 리뷰 1: 그새 다른 프로그램을 앞으로 → 그 위에 메뉴가 갑자기 뜨지 않게
                return "4Dir 이 앞이 아님"
        except RuntimeError:
            return "칸 닫힘"
        return ""

    def _menu_copy(self, job, cut):
        """리뷰 2: 윈도우 메뉴 '복사·잘라내기' 를 4Dir 가 직접(화면 스레드 클립보드). 선택이 메뉴 대상과 같을 때만 True"""
        try:
            if self.path != job.info["path"] or not job.info["paths"] or self.selected_paths() != job.info["paths"]:
                return False
        except RuntimeError:
            return False
        self.do_copy(cut)
        return True

    def _menu_late(self, job):
        """메뉴 스레드가 늦게 다 만듦(전체 보기·Shift 를 기다리던 것) — 같은 칸·같은 폴더·같은 선택이면 띄우고, 아니면 버림 (화면 스레드)"""
        self._menu_cursor(job, False)
        if job.state != "ready" or job.cancelled:
            return
        if job.info.get("t_full"):
            job.info["full_wait"] = (time.perf_counter() - job.info["t_full"]) * 1000
        why = self._menu_why(job)
        if why:
            log.info("늦은 윈도우 메뉴 버림 #%d (%s)", job.id, why)
            menuhost.cancel(job, "늦은 메뉴 버림: " + why)
            return
        log.info("늦은 윈도우 메뉴 띄움 #%d (전체 보기 기다림 %s)", job.id,
                 f"{job.info['full_wait']:.0f}ms" if job.info.get("full_wait") is not None else "-")
        menuhost.show(job)

    def _menu_done(self, job):
        """메뉴 스레드의 윈도우 메뉴 하나가 끝남(고름·취소·버림·실패) — 결과 처리는 여기서(화면 스레드)"""
        self._menu_cursor(job, False)
        info, t, r = job.info, job.timing, job.result
        b = info.get("busy")
        stages = " · ".join(f"{k} {v:.0f}ms" for k, v in t.items() if k != "전체")
        fw = info.get("full_wait")
        log.info("우클릭 #%d 끝: 길=%s · 기다림 %.0fms · 메뉴 스레드 %s · %s · 전체 보기 기다림 %s · 결과 %s%s · %s",
                 job.id, info.get("route"), info.get("wait", 0), f"바빴음({b[0]} {b[1]:.1f}초째)" if b else "한가",
                 stages or "단계 없음", f"{fw:.0f}ms" if fw is not None else "-", r,
                 f" · 버림/취소: {job.discarded}" if job.discarded else "", job.diag)
        for s_ in job.stacks:   # 0.9.171 빌드 1 느린 순간 기록 (0.5초 넘은 메뉴 스레드 단계만)
            log.info("우클릭 #%d 느린 순간 [%s] %s", job.id, s_["label"], s_["line"])
            for x_ in s_["stacks"]:
                log.info("우클릭 #%d   %s", job.id, x_)
        fill = t.get("항목채우기(셸 확장)")
        if info.get("kind") == "ctx":
            if fill is not None and info["path"] != THIS_PC:   # 다음 우클릭을 4Dir 메뉴 먼저로 할지 (메뉴를 다 만든 때만)
                menuwarm.mark(info["path"], fill, synced=info.get("cloud", False))
            slow_probe(t, info["paths"][0] if info["paths"] else info["path"])
        try:
            if r and r[0] == "error":
                if job.want_show:   # 기다리던(Shift·전체 보기·검색 결과) 메뉴가 실패 → 예전처럼 기본 메뉴 (리뷰 라: 늦은 메뉴 버림 조건을 거쳐)
                    why = self._menu_why(job)
                    if why:
                        log.info("우클릭 #%d 실패 뒤 기본 메뉴도 버림 (%s)", job.id, why)
                    elif info.get("kind") == "search":   # 리뷰 5: 검색 결과는 검색 전용 기본 메뉴
                        self._search_basic_menu(info["gp"], info.get("extras", []))
                    else:
                        self._fallback_menu(info["gp"], info.get("names", []))
            elif r and r[0] == "rename":
                self.do_rename()
            elif r and r[0] == "extra":
                info["calls"][r[1]]()
            elif (r and r[0] == "invoked" and info.get("kind") == "ctx" and not info["paths"]
                  and (r[1] == "NewFolder" or r[1].startswith("."))):
                # '새로 만들기 ▸ 폴더/텍스트 문서…' → 생긴 항목을 이름 편집 상태로 (탐색기와 같게, 10/8 사용자 요청)
                self.new_from = (info["before"], time.time(), "edit", info["path"])
                log.info("새로 만들기(%s) → 생기면 이름 편집", r[1])
        except RuntimeError:
            log.info("우클릭 #%d 결과 — 칸이 닫혀 처리 안 함", job.id)

    def _search_menu(self, gp, x, y, paths):
        """검색 결과 우클릭: 맨 위 '폴더 위치 열기' + (같은 폴더 항목이면) 윈도우 메뉴"""
        q0, folder0 = parse_search(self.path)
        deep = None
        if not folder0 and not is_home(self.path) and not tags.is_view(q0) and winsearch.terms_of(q0):   # 0.9.145
            deep = (T("문서 내용까지 찾기 (폴더 골라서 직접 읽기)…"), lambda: self.content_search_here(q0, paths))
        if not paths:
            m = QtWidgets.QMenu(self)
            m.addAction(T("다시 검색"), lambda: self.reload("menu"))
            if deep:
                m.addAction(grepsearch.grep_icon(16), deep[0], deep[1])
            m.exec(gp)
            return
        first = paths[0]
        loc, nm = os.path.dirname(first), os.path.basename(first)
        extras = [(T("폴더 위치 열기"), lambda: self.navigate(loc, select=nm)),
                  (T("새 탭에서 폴더 위치 열기"), lambda: self.openInNewTab.emit(loc))]
        if main_of(self) is not None:
            extras.append((mlabel(T("이름 일괄 변경…"), "rename" if len(paths) > 1 and not self.multi_inline() else None), lambda: main_of(self).open_batch_rename(self.selected_paths())))
        if deep:
            extras.append(deep)
        q = parse_search(self.path)[0]
        if q.startswith(tags.SET_Q):   # 0.9.109 묶음 보기: 진짜 파일은 그대로, 목록에서만 뺌
            extras.insert(0, (T("가상 그룹에서 빼기"), lambda: (TAGS.remove_from_set(q[len(tags.SET_Q):], paths), self.reload("set"))))
        elif q.startswith(tags.TAG_Q):
            extras.insert(0, (T("이 태그 떼기"), lambda: (TAGS.toggle(paths, q[len(tags.TAG_Q):], False), refresh_tags_ui(), self.reload("tag"))))
        parents = {os.path.normcase(os.path.dirname(pth)) for pth in paths}
        if len(parents) == 1 and menu_async() and menuhost.start(MAIN_CALL.call.emit):
            # 0.9.171: 검색 결과도 메뉴 전용 스레드에서 (준비되면 뜸, 그동안 화면 안 멈춤)
            menuhost.cancel_waiting("새 우클릭")
            b = self._menu_busy_check()
            shift = bool(QtWidgets.QApplication.keyboardModifiers() & Qt.ShiftModifier)
            job = self._new_menu_job(loc, [os.path.basename(pth) for pth in paths], x, y, [t for t, _ in extras], shift)
            job.copy = lambda cut, j=job: self._menu_copy(j, cut)
            job.info = {"kind": "search", "path": self.path, "paths": list(paths), "names": [], "calls": [cb for _, cb in extras], "extras": extras,
                        "busy": b, "wait": 0.0, "route": "검색 결과(준비되면 윈도우 메뉴)", "gp": gp}
            self._menu_cursor(job, True)
            job.want_show = True
            menuhost.submit(job)
            log.info("우클릭 #%d %s · 메뉴 스레드 %s", job.id, job.info["route"], f"바쁨({b[0]} {b[1]:.1f}초째)" if b else "한가")
            return
        if len(parents) == 1:
            try:
                r = shellops.ShellMenu.show(self.hwnd(), loc, [os.path.basename(pth) for pth in paths], x, y,
                                            extras=[t for t, _ in extras],
                                            extended=bool(QtWidgets.QApplication.keyboardModifiers() & Qt.ShiftModifier))
                if r and r[0] == "rename":
                    self.do_rename()
                elif r and r[0] == "extra":
                    extras[r[1]][1]()
                return
            except Exception:
                log.exception("검색 결과 셸메뉴 실패 → 기본 메뉴")
        # 여러 폴더의 항목을 한꺼번에 고르면 윈도우 메뉴를 만들 수 없어 기본 메뉴
        self._search_basic_menu(gp, extras)

    def _search_basic_menu(self, gp, extras):
        """검색 결과 기본 메뉴(폴더 위치 열기 등 + 열기·복사·잘라내기·삭제) — 윈도우 메뉴를 못 만들 때 (0.9.171 리뷰 5: 함수로)"""
        m = QtWidgets.QMenu(self)
        for t, cb in extras:
            m.addAction(t, cb)
        m.addSeparator()
        m.addAction(T("열기"), self.open_selected)
        m.addAction(T("복사"), lambda: self.do_copy(False))
        m.addAction(T("잘라내기"), lambda: self.do_copy(True))
        m.addAction(T("삭제 (휴지통)"), self.do_delete)
        m.exec(gp)
        m.deleteLater()

    def _quick_menu(self, gp, extras, newfolder, paths, tip=None, job=None):
        """0.9.170 (12/5 중국 사용자 OneDrive 폴더 우클릭 7.9~11.7초): 윈도우 메뉴를 만들지 않고 4Dir 메뉴를 바로 띄움.
        extras = context_menu 가 윈도우 메뉴에 끼워 넣으려던 우리 항목 그대로 + 탐색기 기본(열기·잘라내기·복사·삭제·이름 바꾸기·속성)
        + 맨 아래 '윈도우 메뉴 전체 보기'. 반환: True = 윈도우 메뉴 전체를 띄워야 함"""
        m = QtWidgets.QMenu(self)
        chosen = []

        def add(menu, label, cb):
            if label == "-":
                menu.addSeparator()
                return
            d = label if isinstance(label, dict) else {"t": label}
            ico = None
            if d.get("ico"):
                try:
                    ico = toolicons.icon(d["ico"], 16)
                except Exception:
                    ico = None
            if isinstance(cb, list):
                sm = menu.addMenu(ico, d["t"]) if ico else menu.addMenu(d["t"])
                for l2, c2 in cb:
                    add(sm, l2, c2)
                return
            a = menu.addAction(d["t"])
            if ico:
                a.setIcon(ico)
            if "chk" in d:
                a.setCheckable(True)
                a.setChecked(bool(d["chk"]))
            if d.get("off"):
                a.setEnabled(False)
            a.triggered.connect(lambda _=False, cb=cb: chosen.append(cb))
        head = m.addAction(T("4Dir 메뉴 (윈도우 메뉴가 늦어 먼저 뜸)"))   # 0.9.172 빌드 1 (12/7 사용자 '이게 4Dir 메뉴냐')
        head.setEnabled(False)
        m.addSeparator()
        for label, cb in extras:
            add(m, label, cb)
        m.addSeparator()
        if paths:
            for lbl, cb in ((mlabel(T("열기"), "open", "O"), self.open_selected),
                            (mlabel(T("잘라내기"), "cut", "T"), lambda: self.do_copy(True)),
                            (mlabel(T("복사"), "copy", "C"), lambda: self.do_copy(False)),
                            (mlabel(T("삭제"), "delete", "D"), self.do_delete),
                            (mlabel(T("이름 바꾸기"), "rename", "M"), self.do_rename),
                            (mlabel(T("속성"), "properties", "R"), self.show_properties)):
                add(m, lbl, cb)
        elif newfolder:
            add(m, newfolder[0], newfolder[2])
            add(m, mlabel(T("속성"), "properties", "R"), self.show_properties)
        m.addSeparator()
        add(m, T("우클릭 메뉴 항목 고르기…"), self._open_ctx_ext_from_menu)   # 12/6 사용자: 속성 밑
        full = m.addAction(T("윈도우 메뉴 보기 (다른 프로그램 항목 포함)"))   # 0.9.172 빌드 1: 예전 이름 '윈도우 메뉴 전체 보기'
        full.setIcon(QtWidgets.QApplication.style().standardIcon(QtWidgets.QStyle.SP_ArrowForward))
        set_menu_tips(m)   # 리뷰: 항목을 다 넣은 뒤 (부르는 순간 있는 항목에만 설명이 붙음, 하위 메뉴까지)
        full.setProperty("qe_tip", tip or T("이 폴더는 윈도우 우클릭 메뉴가 오래 걸려 4Dir 메뉴를 먼저 보여 줍니다. Shift 를 누른 채 우클릭하면 바로 윈도우 메뉴가 뜹니다."))
        full.triggered.connect(lambda: chosen.append("full"))
        tm = self._quick_swap_timer(m, job, chosen) if job is not None else None
        m.exec(gp)
        if tm is not None:
            tm.stop()
        m.deleteLater()   # 우클릭마다 칸 자식으로 쌓이지 않게
        if not chosen:
            log.info("4Dir 메뉴 먼저: 취소")
            return False
        if chosen[0] == "full":
            return True
        try:
            chosen[0]()
        except Exception:
            log.exception("4Dir 메뉴 먼저: 항목 실행 실패")
        return False

    @staticmethod
    def _quick_swap_timer(m, job, chosen):
        """0.9.182 빌드 3 (12/15 사용자 '준비되면 저절로 바꾸기'): 4Dir 메뉴가 떠 있는 동안 윈도우 메뉴가 준비되면 4Dir 메뉴를 닫고 같은 자리에 윈도우 메뉴.
        항목 위에 마우스가 있거나 하위 메뉴가 열려 있으면 미룸(엉뚱한 항목이 눌리지 않게) → 항목에서 0.3초 벗어나면 바꿈. 타이머는 메뉴가 떠 있는 동안만"""
        tm = QtCore.QTimer(m)
        tm.setInterval(100)
        st = {"held": False, "free": 0}

        def tick():
            if chosen or job.cancelled or job.state == "done":   # 이미 고름·취소·만들기 실패 → 4Dir 메뉴 그대로
                tm.stop()
                return
            if job.state != "ready":
                return
            if m.activeAction() is not None or QtWidgets.QApplication.activePopupWidget() is not m or not menuhost.fg_is_ours():
                if not st["held"]:
                    log.info("우클릭 #%d 윈도우 메뉴 준비됨 — 4Dir 메뉴 항목을 보는 중이라 바꾸기 미룸", job.id)
                st["held"], st["free"] = True, 0
                return
            st["free"] += 1
            if st["held"] and st["free"] < 3:
                return
            tm.stop()
            job.info["auto_swap"] = True
            log.info("우클릭 #%d 윈도우 메뉴 준비됨 → 저절로 바꿈 (미뤘음 %s)", job.id, st["held"])
            chosen.append("full")
            m.close()
        tm.timeout.connect(tick)
        tm.start()
        return tm

    def _fallback_menu(self, pos, names):
        m = QtWidgets.QMenu(self)
        if names:
            m.addAction(mlabel(T("열기"), "open", "O"), self.open_selected)
            m.addAction(mlabel(T("복사"), "copy", "C"), lambda: self.do_copy(False))
            m.addAction(mlabel(T("잘라내기"), "cut", "T"), lambda: self.do_copy(True))
            m.addAction(mlabel(T("삭제"), "delete", "D"), self.do_delete)
            m.addAction(mlabel(T("이름 바꾸기"), "rename", "M"), self.do_rename)
        m.addAction(mlabel(T("붙여넣기"), "paste", "P"), self.do_paste)
        m.addAction(mlabel(T("새 폴더"), "new_folder", "N"), self.do_new_folder)
        m.exec(pos)
        return None

    def pane(self):
        w = self.parentWidget()
        while w is not None and not isinstance(w, Pane):
            w = w.parentWidget()
        return w

    # ---------------------------------------------------------- 드래그 앤 드롭
    def _drop_target(self, view, ev):
        idx = view.indexAt(ev.position().toPoint())
        if idx.isValid():
            e = self.model_.rows[idx.row()]
            if e[1]:
                return self.model_.full(e)
        return self.path

    def _run_target(self, view, ev):
        """0.9.161 (사용자 11/29 'SURV_upload_art.bat 에 끌어 놓기가 안 됨'): 놓는 곳이 실행 파일(RUN_DROP_EXT, 바로 가기는 그 대상)이면
        그 경로, 아니면 None. 끄는 파일 자기 자신 위는 None. 탐색기처럼 끌어 온 파일들을 인자로 넘겨 실행"""
        idx = view.indexAt(ev.position().toPoint())
        if not idx.isValid() or not ev.mimeData().hasUrls():
            return None
        e = self.model_.rows[idx.row()]
        if e[1] or is_group(e):
            return None
        full = self.model_.full(e)
        ext = os.path.splitext(full)[1].lower()
        if ext == ".lnk":
            key = (full, e[3] if len(e) > 3 else None)
            cache = getattr(self, "_lnk_run", None)
            if cache is None or cache[0] != key:   # 끌기 움직임마다 셸에 묻지 않게 한 번만
                try:
                    t = shellops.link_target(full) or ""
                except Exception:
                    t = ""
                self._lnk_run = cache = (key, t if os.path.splitext(t)[1].lower() in RUN_DROP_EXT - {".lnk"} else "")
            if not cache[1]:
                return None
        elif ext not in RUN_DROP_EXT:
            return None
        srcs = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        if not srcs or any(os.path.normcase(s) == os.path.normcase(full) for s in srcs):
            return None
        return full

    def run_drop(self, prog, srcs):
        """실행 파일에 놓기: prog 를 srcs 경로들을 인자로 실행 (작업 폴더 = prog 폴더). 탐색기와 같게 경로마다 따옴표"""
        srcs = [os.path.normpath(s) for s in srcs]   # Qt 는 C:/a 꼴 → 탐색기처럼 C:\a (bat 등이 \ 를 기대)
        args = subprocess.list2cmdline(srcs)
        try:
            os.startfile(prog, "open", args, os.path.dirname(prog))
            log.info("실행 파일에 놓기 %s ← %d개 %s", prog, len(srcs), [os.path.basename(s) for s in srcs[:5]])
            return True
        except OSError as ex:
            log.exception("실행 파일에 놓기 실패 %s", prog)
            main = self.window()
            if hasattr(main, "show_notice"):
                main.show_notice(T("⚠ 실행하지 못했습니다: {0}  ✕").format(ex), ms=8000)
            return False

    def drop_action(self, view, ev):
        m = ev.modifiers()
        # 0.9.162 빌드 7 토론 #24: Alt (또는 Ctrl+Shift) = 바로 가기 만들기 (탐색기와 같게)
        if m & Qt.AltModifier or (m & Qt.ControlModifier and m & Qt.ShiftModifier):
            return Qt.LinkAction
        if m & Qt.ControlModifier:
            return Qt.CopyAction
        if m & Qt.ShiftModifier:
            return Qt.MoveAction
        srcs = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        tgt = self._drop_target(view, ev)
        same_drive = srcs and os.path.normcase(os.path.splitdrive(srcs[0])[0]) == os.path.normcase(os.path.splitdrive(tgt)[0])   # 0.9.163 빌드 6: 파일 서버 경로는 끌기로 오면 슬래시 방향이 달라 .lower() 만으론 다른 드라이브로 봐 복사했음
        return Qt.MoveAction if same_drive else Qt.CopyAction

    def right_drop_menu(self, view, ev, default, tgt):
        """0.9.179 빌드 3 (사용자 건의 12/14): 오른쪽 버튼으로 끌어 놓으면 탐색기처럼 복사·이동·바로 가기·취소 메뉴.
        왼쪽 버튼으로 끌었을 때 할 동작(같은 드라이브=이동, 다른 드라이브=복사, Ctrl·Shift·Alt)을 굵게(기본). 고른 동작 / 취소면 None"""
        drop_hint(None)
        self._stop_autoscroll() if hasattr(self, "_stop_autoscroll") else None
        m = QtWidgets.QMenu(view)
        acts = {}
        for a, txt in ((Qt.CopyAction, T("여기에 복사(&C)")), (Qt.MoveAction, T("여기로 이동(&M)")), (Qt.LinkAction, T("여기에 바로 가기 만들기(&S)"))):
            x = m.addAction(txt)
            acts[x] = a
            if a == Qt.LinkAction and not os.path.isdir(tgt):
                x.setEnabled(False)
            if a == default:
                m.setDefaultAction(x)   # 굵게 (탐색기와 같게)
        m.addSeparator()
        m.addAction(T("취소"))
        pos = view.viewport().mapToGlobal(ev.position().toPoint())
        ch = m.exec(pos)
        res = acts.get(ch)
        name = {Qt.CopyAction: "복사", Qt.MoveAction: "이동", Qt.LinkAction: "바로 가기"}
        log.info("오른쪽 버튼 끌기 메뉴 기본=%s 고름=%s → %s", name.get(default, default), name.get(res, "취소"), tgt)
        return res

    def drop(self, view, ev):
        srcs = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        run = self._run_target(view, ev)   # 0.9.161 실행 파일 위에 놓기
        if run and srcs:
            self.run_drop(run, srcs)
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            return
        tgt = self._drop_target(view, ev)
        if ev.mimeData().hasFormat(DEV_MIME):   # 휴대폰 항목을 끌어 옴
            srcs = bytes(ev.mimeData().data(DEV_MIME)).decode("utf-8").split("\n")
        elif DEV_DRAG["paths"]:   # 빌드 6: 4Dir 에서 시작한 휴대폰 셸 끌기를 4Dir 칸에 놓음
            srcs = list(DEV_DRAG["paths"])
        if srcs and (devices.is_dev(tgt) or any(devices.is_dev(s) for s in srcs)):
            move = self.drop_action(view, ev) == Qt.MoveAction
            srcs = [s for s in srcs if s and s != tgt]
            log.info("드롭(휴대폰) %s n=%d -> %s", "이동" if move else "복사", len(srcs), tab_title(tgt))
            if srcs and tgt != THIS_PC:
                self.file_op(srcs, tgt, move)
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            return
        if not srcs and vfiles.has_virtual(ev.mimeData()):   # v0.9.75: 아웃룩 첨부 등 가상 파일 → 내용을 받아 저장
            if self._vfile_async(ev.mimeData(), tgt, view.viewport().mapToGlobal(ev.position().toPoint())):   # 0.9.141: TortoiseSVN 등 — 뒤에서 받음 (창 안 멈춤)
                ev.setDropAction(Qt.CopyAction)
                ev.accept()
                return
            try:
                saved, why = vfiles.save(ev.mimeData(), tgt)
            except Exception as ex:
                log.exception("가상 파일 저장 실패 → %s", tgt)
                saved, why = [], str(ex)
            self._vfile_done(tgt, saved, why)
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            return
        act = self.drop_action(view, ev)
        srcs = [s for s in srcs if os.path.normcase(os.path.normpath(s)) != os.path.normcase(tgt)]
        if srcs and (RDRAG["on"] or getattr(view, "_rdrag_ext", False)):   # 0.9.179 빌드 3 오른쪽 버튼 끌기 → 메뉴로 고름
            view._rdrag_ext = False
            act = self.right_drop_menu(view, ev, act, tgt)
            if act is None:
                ev.ignore()
                return
        move = act == Qt.MoveAction
        if act == Qt.LinkAction and srcs and os.path.isdir(tgt):   # 0.9.162 빌드 7 토론 #24 Alt+끌어 놓기 = 바로 가기
            made = shellops.make_links(srcs, tgt)
            log.info("드롭 바로 가기 %d/%d개 -> %s", len(made), len(srcs), tgt)
            if made:
                push_undo("copy", made, T("바로 가기 {0}개").format(len(made)))
                if os.path.normcase(tgt) == os.path.normcase(self.path):
                    self.pending_select = os.path.basename(made[0])
                own_changed([tgt], "own")   # 그 폴더를 보는 칸 모두 다시 읽음 (다른 프로그램 변경 반영을 꺼도)
            if len(made) < len(srcs):
                main_of(self) and main_of(self).show_notice(T("바로 가기를 만들지 못한 항목이 있습니다 ({0}개). 로그를 확인하세요").format(len(srcs) - len(made)))
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            return
        log.info("드롭 %s n=%d -> %s", "이동" if move else "복사", len(srcs), tgt)
        if not srcs:   # v0.9.79: 받을 파일이 없는 끌기(웹 이미지 등) — 무엇이 왔는지 남김
            md = ev.mimeData()
            log.info("드롭할 파일 없음 — 형식 %s / 주소 %s", md.formats(), [u.toString()[:200] for u in md.urls()[:3]])
        if srcs:
            self.file_op(srcs, tgt, move, select_in=self if os.path.normcase(tgt) == os.path.normcase(self.path) else None)
        # 원본 쪽(탐색기 등)이 따로 지우지 않도록 '복사'로 응답 — 이동은 우리가 직접 처리함
        ev.setDropAction(Qt.CopyAction)
        ev.accept()


# 예전 이름 호환(테스트 스크립트 등)
FileView = Page


WIN_SETTINGS = [(T("디스플레이 설정"), "ms-settings:display"), (T("개인 설정"), "ms-settings:personalization")]


def open_settings(uri):
    log.info("윈도우 설정 열기 %s", uri)
    try:
        os.startfile(uri)
    except OSError:
        log.exception("설정 열기 실패 %s", uri)


def fill_fav_menu(menu, go, new_tab):
    """즐겨찾기 하위메뉴 채우기. go(path) = 이동, new_tab(path) = 새 탭(없으면 생략)"""
    menu.clear()
    if not FAV.items:
        a = menu.addAction(T("(비어 있음)"))
        a.setEnabled(False)
    menu.setToolTipsVisible(True)
    for start, end, g in FAV.entries():
        target = menu.addMenu(favorg.group_icon(16), g) if g else menu   # 묶음 = 하위 메뉴
        if g:
            target.setToolTipsVisible(True)
        for d in FAV.items[start:end]:
            a = target.addAction(fav_deco_icon(d, fav_icon(d)), fav_text(d))   # 0.9.130 꾸미기
            if d.get("bold"):
                f = a.font()
                f.setBold(True)
                a.setFont(f)
            a.setToolTip(d["path"])
            a.triggered.connect(lambda _=False, p=d["path"]: open_fav_entry(p, go))
    return menu


# ---------------------------------------------------------------- 파일 즐겨찾기 (0.9.114, GitHub 이슈 #8)
# 파일·바로가기를 즐겨찾기 바에 끌어 놓으면 등록(경로만 기억) → 누르면 윈도우에서 '열기'한 것처럼 연결 프로그램으로.
# 폴더를 가리키는 바로가기는 폴더 즐겨찾기처럼 칸에서 그 폴더로 (목록에서 두 번 누를 때와 같게)
FAV_OWN_ICON = fileicons.OWN_EXT | {".lnk"}   # 파일마다 아이콘이 다른 종류 → 실제 파일에 물어봄(작업 스레드)


def fav_item(path):
    n = os.path.normcase(os.path.normpath(path))
    return next((d for d in FAV.items if os.path.normcase(d["path"]) == n), None)


FAV_EMOJIS = ["⭐", "📌", "🔥", "❗", "✅", "💡", "💼", "🏠", "📁", "🗂", "📝", "🎨", "🎬", "🎵", "📷", "🎮", "🧪", "🚀", "💖", "🔒"]


def fav_text(d):
    """0.9.130 꾸미기: 이모지가 있으면 이름 앞에 (빌드 3 사용자 11/11: 항목마다 이름 뒤도 고를 수 있게 — emoji_tail)"""
    if not d.get("emoji"):
        return d["name"]
    return f"{d['name']} {d['emoji']}" if d.get("emoji_tail") else f"{d['emoji']} {d['name']}"


def fav_colors(d):
    """0.9.130 꾸미기 색 → (진한 색, 바탕색) — 없으면 (None, None)"""
    h = labels.tab_hex(d.get("color"))
    if not h:
        return None, None
    dark = bool(SETTINGS["dark"])
    fg = labels._mix(h, "#ffffff", 0.35) if dark else labels._mix(h, "#000000", 0.25)
    return fg, labels.bg(d["color"], dark)


def fav_deco_icon(d, base):
    """메뉴용: 꾸민 색이면 아이콘 오른쪽 아래에 색 점"""
    fg, _bg = fav_colors(d)
    if not fg:
        return base
    pm = QtGui.QPixmap(16, 16)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    base.paint(p, QtCore.QRect(0, 0, 16, 16))
    p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1))
    p.setBrush(QtGui.QColor(labels.tab_hex(d["color"])))
    p.drawEllipse(8, 8, 7, 7)
    p.end()
    return QtGui.QIcon(pm)


def fav_deco_menu(menu, i, parent):
    """즐겨찾기 우클릭 '꾸미기 ▸' — 색·이모지·굵게·없애기 (i = FAV.items 번호)"""
    d = FAV.items[i]
    dm = menu.addMenu(T("꾸미기"))
    cm = dm.addMenu(T("색"))
    a = cm.addAction(T("없음"), lambda: FAV.set_deco(i, color=None))
    a.setCheckable(True)
    a.setChecked(not d.get("color"))
    for k, lbl, hx in labels.TAB_COLORS:
        a = cm.addAction(color_dot(hx), lbl, lambda k=k: FAV.set_deco(i, color=k))
        a.setCheckable(True)
        a.setChecked(d.get("color") == k)
    em = dm.addMenu(T("이모지"))
    grid = QtWidgets.QWidget()   # 이모지는 한 줄씩 말고 격자로 (누르면 바로)
    gl = QtWidgets.QGridLayout(grid)
    gl.setContentsMargins(6, 4, 6, 4)
    gl.setSpacing(2)
    for n, e in enumerate(FAV_EMOJIS):
        b = QtWidgets.QToolButton()
        b.setText(e)
        b.setAutoRaise(True)
        f = b.font()
        f.setPointSizeF(f.pointSizeF() * 1.3)
        b.setFont(f)
        b.setFixedSize(30, 28)
        b.setCheckable(True)
        b.setChecked(d.get("emoji") == e)
        b.clicked.connect(lambda _=False, e=e: (FAV.set_deco(i, emoji=e), menu.close()))
        gl.addWidget(b, n // 5, n % 5)
    wa = QtWidgets.QWidgetAction(em)
    wa.setDefaultWidget(grid)
    em.addAction(wa)
    em.addSeparator()

    def typed():
        t, ok = QtWidgets.QInputDialog.getText(parent, T("이모지"), T("이름 앞에 붙일 글자 (윈도우 키 + . 으로 이모지 고르기)"), text=d.get("emoji", ""))
        if ok:
            FAV.set_deco(i, emoji=t.strip()[:8])
    em.addAction(T("직접 넣기…"), typed)
    em.addSeparator()   # 빌드 3: 이모지 자리 (이름 앞 / 이름 뒤)
    for tail, lbl in ((False, T("이름 앞에")), (True, T("이름 뒤에"))):
        a = em.addAction(lbl, lambda tail=tail: FAV.set_deco(i, emoji_tail=tail))
        a.setCheckable(True)
        a.setChecked(bool(d.get("emoji_tail")) == tail)
    em.addSeparator()
    em.addAction(T("없애기"), lambda: FAV.set_deco(i, emoji=None, emoji_tail=None)).setEnabled(bool(d.get("emoji")))
    a = dm.addAction(T("굵게"), lambda: FAV.set_deco(i, bold=not d.get("bold")))
    a.setCheckable(True)
    a.setChecked(bool(d.get("bold")))
    dm.addSeparator()
    dm.addAction(T("꾸미기 모두 없애기"), lambda: FAV.set_deco(i, color=None, emoji=None, bold=None, emoji_tail=None)).setEnabled(
        any(d.get(k) for k in FAV.DECO_KEYS))
    return dm


FOLDER_IDX = {}        # 0.9.135 빌드 2: 폴더 경로(normcase) → 시스템 아이콘 번호 (-1 = 못 얻음). 문서·다운로드 등 특수 폴더 아이콘
_FOLDER_WANT = []
_FOLDER_BUSY = [False]
_FOLDER_LOCK = threading.Lock()   # 다 읽고 끝나는 순간 들어온 요청을 놓치지 않게 (qe273 에서 잡음)
_FOLDER_SIG = []


class _FolderIdxSig(QtCore.QObject):
    done = QtCore.Signal()


def folder_idx_sig():
    """폴더 아이콘 번호를 다 받으면 알림 (즐겨찾기 바·탐색 창이 다시 그림). 처음 부르는 곳 = 화면 스레드"""
    if not _FOLDER_SIG:
        _FOLDER_SIG.append(_FolderIdxSig())
    return _FOLDER_SIG[0]


def folder_sysidx(path):
    """폴더의 시스템 아이콘 번호 (모르면 None — 뒤에서 받아 두고 folder_idx_sig 로 알림).
    디스크를 읽으므로(desktop.ini) 화면 스레드에서 안 함 — 끊긴 네트워크 폴더가 화면을 멈추지 않게"""
    k = os.path.normcase(path or "")
    if not k:
        return None
    if k in FOLDER_IDX:
        v = FOLDER_IDX[k]
        return v if v >= 0 else None
    folder_idx_sig()
    with _FOLDER_LOCK:
        if path not in _FOLDER_WANT:
            _FOLDER_WANT.append(path)
        start = not _FOLDER_BUSY[0]
        _FOLDER_BUSY[0] = True
    if start:
        threading.Thread(target=_folder_idx_run, daemon=True, name="fav-icons").start()
    return None


def _folder_idx_run():
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        pass
    t0, n = time.time(), 0
    while True:
        with _FOLDER_LOCK:
            if not _FOLDER_WANT:
                _FOLDER_BUSY[0] = False
                break
            _FOLDER_WANT.sort(key=lambda x: x.startswith("\\\\"))   # 네트워크 폴더는 맨 뒤 (느려도 로컬부터)
            pth = _FOLDER_WANT.pop(0)
        v = -1
        for _try in range(2):   # 새 스레드 첫 호출이 가끔 실패(-1) — 실측 E:\Domcuments(문서) → 한 번 더
            try:
                v = fileicons.sys_index(pth)
            except Exception:
                v = -1
            if v is not None and v >= 0:
                break
        FOLDER_IDX[os.path.normcase(pth)] = v if v is not None else -1
        n += 1
    log.info("즐겨찾기 폴더 아이콘 %d개 받음 %.0fms", n, (time.time() - t0) * 1000)
    try:
        folder_idx_sig().done.emit()
    except RuntimeError:
        pass


def svn_badged(base, st, dpr=1.0):
    """아이콘에 SVN 배지(목록·즐겨찾기 바와 같은 그림). st = 'modified'/'normal'/None"""
    if not st or not OPTS["svn_status"]:
        return base
    pm = QtGui.QPixmap(int(16 * dpr), int(16 * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    base.paint(p, QtCore.QRect(0, 0, 16, 16))
    paint_svn_badge(p, QtCore.QRect(0, 0, 16, 16), QtCore.QRect(0, 0, 16, 16), st)
    p.end()
    return QtGui.QIcon(pm)


def fav_icon(d, size=16):
    if not d.get("file"):
        return shellops.icon_for("", True, size, folder_sysidx(d.get("path")))   # 0.9.135 빌드 2 특수 폴더 아이콘
    p = d["path"]
    if os.path.splitext(p)[1].lower() in FAV_OWN_ICON:
        idx = ficon_service().get(p, 0)   # 없으면 요청만 → 받으면 즐겨찾기 바가 다시 그림(FavPanel._ficon)
        if idx is not None and idx >= 0:
            return shellops.icon_for(p, False, size, sysidx=idx)
    return shellops.icon_for(os.path.basename(p), False, size)


def _fav_notice(text):
    w = QtWidgets.QApplication.activeWindow()
    while w is not None and not hasattr(w, "show_notice"):
        w = w.parentWidget()
    if w is None:
        w = next((x for x in QtWidgets.QApplication.topLevelWidgets() if hasattr(x, "show_notice") and x.isVisible()), None)
    if w is not None:
        w.show_notice(text)


def open_fav_entry(path, go, notice=None):
    """즐겨찾기 열기: 폴더 → go(path) / 파일 → 연결 프로그램 / 폴더 바로가기 → go(대상)"""
    d = fav_item(path)
    if not (d and d.get("file")):
        go(path)
        return
    notice = notice or _fav_notice
    if path.lower().endswith(".lnk"):
        tgt = os.path.expandvars(shellops.link_target(path) or "")
        if tgt and os.path.isdir(tgt):
            log.info("즐겨찾기 폴더 바로가기 %s → %s", path, tgt)
            go(tgt)
            return
    if not os.path.exists(path):
        log.warning("즐겨찾기 파일 없음 %s", path)
        notice(T("⚠ 즐겨찾기 파일을 찾을 수 없습니다 (옮겨졌거나 지워짐): {0}  ✕").format(path))
        return
    log.info("즐겨찾기 파일 열기 %s", path)
    try:
        open_file(path)
    except OSError as ex:
        log.warning("즐겨찾기 파일 열기 실패 %s : %s", path, ex)
        notice(f"⚠ {ex}  ✕")


favorg.ITEM_ICON = fav_icon   # 즐겨찾기 정리 창도 같은 아이콘
session.PRIVATE = lambda: bool(SETTINGS["private_mode"])   # 0.9.115 기록 안 남기기
frecent.PRIVATE = session.PRIVATE   # 0.9.116 자주 간 폴더·폴더 보기 기억도


# ================================================================ 사이드바 (탐색 창)
class SideSignals(QtCore.QObject):
    pc = QtCore.Signal(list)              # [(label, path, sysidx)]
    subdirs = QtCore.Signal(object, list)  # item, [names]
    pinned = QtCore.Signal(object)         # 윈도우 고정 폴더 [{name, path}] / None(응답 없음)


class PinnedJob(QtCore.QRunnable):
    """윈도우 탐색기에 고정한 폴더 읽기 (2초 안에 답 없으면 None)"""
    def __init__(self, sig):
        super().__init__()
        self.sig = sig

    def run(self):
        self.sig.pinned.emit(favorites.windows_pinned(2.0))


class PcInfoJob(QtCore.QRunnable):
    def __init__(self, sig):
        super().__init__()
        self.sig = sig

    def run(self):
        rows = [(e[7], e[5], e[6]) for e in this_pc_entries()]
        self.sig.pc.emit(rows)


class SubdirJob(QtCore.QRunnable):
    def __init__(self, sig, item, path):
        super().__init__()
        self.sig, self.item, self.path = sig, item, path

    def run(self):
        out = []
        if devices.is_dev(self.path):   # 휴대폰: 하위 폴더 (이름, 셸 경로)
            try:
                out = [(e[0], e[5]) for e in devices.list_dir(self.path) if e[1]]
            except OSError:
                log.warning("탐색 창 휴대폰 폴더 못 읽음")
            out.sort(key=lambda x: shellops.natural_key(x[0]))
            self.sig.subdirs.emit(self.item, out)
            return
        try:
            with os.scandir(self.path) as it:
                for de in it:
                    try:
                        if de.is_dir(follow_symlinks=False) and not (de.stat(follow_symlinks=False).st_file_attributes & HIDDEN_MASK and not OPTS["show_hidden"]):
                            out.append(de.name)
                    except OSError:
                        pass
        except OSError:
            pass
        out.sort(key=shellops.natural_key)
        self.sig.subdirs.emit(self.item, out)


PATH_ROLE = Qt.UserRole + 1
DUMMY = "…"


FAV_FILE_ROLE = Qt.UserRole + 41   # 탐색 창 4Dir 즐겨찾기 중 파일 항목 (0.9.122)


class SidePinBar(QtWidgets.QWidget):
    """탐색 창 위 '📌 폴더 고정' (0.9.124 사용자, 유니티 프로젝트 창 잠금처럼): 켜면 다른 폴더로 옮겨도 탐색 창이 따라 펼치지 않음
    → 탐색 창에서 1번 폴더 펼쳐 둔 채 파일을 고르고 2번 폴더로 끌어 놓기 편함. 끄면 지금 폴더까지 다시 따라감"""

    def __init__(self, main_getter):
        super().__init__()
        self.main_getter = main_getter
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.addStretch(1)
        b = QtWidgets.QToolButton()
        b.setObjectName("sidePinBtn")
        b.setText("📌 " + T("폴더 고정"))
        b.setCheckable(True)
        b.setChecked(bool(SETTINGS["side_pin"]))
        b.setToolTip(T("켜면 다른 폴더로 옮겨도 탐색 창이 따라 펼치지 않습니다 — 펼쳐 둔 폴더로 파일을 끌어 옮길 때"))
        b.setFocusPolicy(Qt.NoFocus)
        b.toggled.connect(self._toggled)
        lay.addWidget(b)
        self.btn = b

    def _toggled(self, on):
        if bool(SETTINGS["side_pin"]) != on:
            set_side_pin(on)


def set_side_pin(on):
    """폴더 고정 켜고 끄기 — 모든 탐색 창 단추 맞춤, 끄면 지금 폴더까지 다시 따라감"""
    SETTINGS["side_pin"] = bool(on)
    for w in QtWidgets.QApplication.allWidgets():
        if isinstance(w, SidePinBar) and w.btn.isChecked() != bool(on):
            w.btn.blockSignals(True)
            w.btn.setChecked(bool(on))
            w.btn.blockSignals(False)
    log.info("탐색 창 폴더 고정 %s", on)
    if not on:
        for mw in WINDOWS:
            for p in mw.panes:
                p.sync_sidebar()


def set_side_favs(mode):
    """설정 → 열린 모든 탐색 창에 바로 적용"""
    SETTINGS["side_favs"] = mode
    n = 0
    for w in QtWidgets.QApplication.allWidgets():
        if isinstance(w, Sidebar):
            w.apply_side_favs()
            n += 1
    log.info("탐색 창 즐겨찾기 = %s (탐색 창 %d개)", mode, n)


def set_vcs_normal(mode):
    """이슈 #38 변경 없는 항목 표시(check/dot/hide) → 열린 모든 창의 목록·즐겨찾기 바·탐색 창에 바로"""
    SETTINGS["vcs_normal"] = mode
    for w in QtWidgets.QApplication.allWidgets():
        if isinstance(w, Sidebar):
            w._side_icons()
    for w in WINDOWS:
        w.favbar._svn_apply(w.favbar.svn, force=True)
        for p in w.all_panes():
            for v in p.views():
                v.view().viewport().update()
    log.info("변경 없는 항목 표시 = %s", mode)


class LtrNameDelegate(QtWidgets.QStyledItemDelegate):
    """0.9.162: 오른쪽→왼쪽 화면에서 폴더·파일 이름(.android · C:)의 글자 순서가 안 뒤집히게 그릴 때만 묶음 (항목 글자 자체는 그대로)"""

    def initStyleOption(self, opt, idx):
        super().initStyleOption(opt, idx)
        opt.text = i18n.ltr(opt.text)


class Sidebar(DragScrollMixin, QtWidgets.QTreeWidget):
    go = QtCore.Signal(str)
    goNewTab = QtCore.Signal(str)
    _drop_item = None    # 끌어서 놓을 폴더 (진하게 표시)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        if RTL:   # 0.9.162
            self.setItemDelegate(LtrNameDelegate(self))
        self.setHeaderHidden(True)
        self.setIndentation(14)
        self.setUniformRowHeights(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setExpandsOnDoubleClick(False)
        self.sig = SideSignals()
        self.sig.pc.connect(self._fill_pc)
        self.sig.subdirs.connect(self._fill_sub)
        self.sig.pinned.connect(self._fill_pinned)
        self._pinned_at = 0.0
        bold = self.font()
        bold.setBold(True)
        self.qe_root = QtWidgets.QTreeWidgetItem([T("즐겨찾기 (4Dir)")])   # 0.9.122 받은 의견: 4Dir 즐겨찾기도 탐색 창에 (설정 side_favs)
        self.fav_root = QtWidgets.QTreeWidgetItem([T("즐겨찾기 (Windows)")])   # 윈도우 탐색기 고정 폴더
        self.pc_root = QtWidgets.QTreeWidgetItem([T(THIS_PC)])
        self.home_root = QtWidgets.QTreeWidgetItem([T("홈")])   # 0.9.134 윈도우 탐색기처럼 맨 위
        self.home_root.setData(0, PATH_ROLE, HOME)
        self.home_root.setToolTip(0, T("윈도우 탐색기 홈과 같은 목록 — 즐겨찾기 폴더와 최근에 연 파일"))
        self.home_root.setFont(0, bold)
        self.addTopLevelItem(self.home_root)
        # 0.9.142 (사용자 11/20 '원드라이브 탐색 창에 넣어'): 탐색기처럼 홈 바로 밑에 원드라이브 등 동기화 폴더 (펼치면 하위 폴더)
        self.cloud_items = []
        for cp, cname in cloud.nav_roots():
            it = self._folder_item(cname, cp, cloud.nav_icon(cp) or fav_icon({"path": cp}))   # 탐색기처럼 원드라이브 파란 구름 (못 읽으면 폴더 아이콘)
            it.setFont(0, bold)
            self.addTopLevelItem(it)
            self.cloud_items.append(it)
        for r in (self.qe_root, self.fav_root, self.pc_root):
            r.setFont(0, bold)
            r.setFlags(Qt.ItemIsEnabled)
            self.addTopLevelItem(r)
        self.pc_root.setData(0, PATH_ROLE, THIS_PC)
        self.pc_root.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        self.itemExpanded.connect(self._on_expand)
        self.itemClicked.connect(self._on_click)
        self.fav_root.setToolTip(0, T("윈도우 탐색기에 고정한 폴더 (고정·해제는 윈도우 탐색기에서) · 접었다 펼치면 다시 읽음"))
        self.qe_root.setToolTip(0, T("4Dir 즐겨찾기 (위 즐겨찾기 바와 같은 목록) · 우클릭 > ★ 4Dir 즐겨찾기에 추가 · Ctrl+D"))
        self.refresh_pinned()
        self.refresh_qe_favs()
        FAV.listeners.append(self.refresh_qe_favs)
        self.apply_side_favs()
        self.qe_root.setExpanded(True)
        self.fav_root.setExpanded(True)
        self.pc_root.setExpanded(True)
        POOL.start(PcInfoJob(self.sig))
        # 파일·폴더를 끌어다 트리의 폴더에 놓기 (윈도우 탐색기처럼) — 표시는 파일 목록과 같게
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self._expand_timer = QtCore.QTimer(self)
        self._expand_timer.setSingleShot(True)
        self._expand_timer.setInterval(700)     # 접힌 폴더 위에 잠깐 머물면 펼침
        self._expand_timer.timeout.connect(self._hover_expand)
        self.setDragEnabled(True)               # 트리의 폴더를 끌어 다른 폴더·칸으로 (탐색기처럼)
        TREE_SIG.changed.connect(self._refresh_paths)
        OWN_SIG.changed.connect(self._on_own_changed)   # 0.9.168 빌드 1 이슈 30: 새 폴더·이름 바꾸기·삭제도 탐색 창에 반영

    def startDrag(self, actions):
        DEFER_ACT["win"] = None   # 0.9.163 빌드 9 (목록과 같게)
        it = self.currentItem()
        path = it.data(0, PATH_ROLE) if it is not None else None
        if not path or path == THIS_PC or not os.path.isdir(path) or len(os.path.normpath(path)) <= 3:
            return   # '내 PC'·드라이브·그룹 제목은 못 끎
        md = QtCore.QMimeData()
        md.setUrls([QtCore.QUrl.fromLocalFile(path)])
        icon = it.icon(0) if not it.icon(0).isNull() else shellops.icon_for("", True, 48)
        pm, hot = drag_pixmap(icon, 1, self.devicePixelRatioF())
        drag = QtGui.QDrag(self)
        drag.setMimeData(md)
        drag.setPixmap(pm)
        drag.setHotSpot(hot)
        log.info("탐색 창에서 끌기 시작 %s", path)
        try:
            drag.exec(Qt.CopyAction | Qt.MoveAction | Qt.LinkAction, Qt.CopyAction)
        finally:
            drop_hint(None)
            self._set_drop_item(None)
            self._stop_autoscroll()

    def _on_own_changed(self, dirs, why):
        """0.9.168 빌드 1 이슈 30: 4Dir 작업(새 폴더·이름 바꾸기·삭제·붙여넣기)이 끝나면 그 폴더의 트리 항목을 다시 읽음.
        일괄 이름 바꾸기는 dirs 가 비어 있어 최근 이름 바꿈(RENAMES)의 부모 폴더도 넣음"""
        ds = list(dirs)
        if "rename" in why:
            ds += [os.path.dirname(k) for k in RENAMES]
        self._refresh_paths(ds)

    def _refresh_paths(self, paths):
        """그 폴더들의 하위 목록을 이미 읽어 둔 항목만 다시 읽음 (폴더가 옮겨진 뒤)"""
        want = {self._nc(x) for x in paths if x}
        stack = [self.invisibleRootItem()]
        n = 0
        while stack:
            it = stack.pop()
            for i in range(it.childCount()):
                c = it.child(i)
                p = c.data(0, PATH_ROLE)
                loaded = not (c.childCount() == 1 and c.child(0).text(0) == DUMMY)
                if p and p != THIS_PC and loaded and self._nc(p) in want:
                    POOL.start(SubdirJob(self.sig, c, p))
                    n += 1
                if loaded:
                    stack.append(c)
        if n:
            log.info("탐색 창 다시 읽기 %d곳 %s", n, list(want)[:3])

    # ---------------------------------------------------------- 끌어 놓기 (트리의 폴더 안으로)
    def _target(self, pos, md):
        """놓을 폴더 항목 (못 놓는 곳이면 None)"""
        it = self.itemAt(pos)
        path = it.data(0, PATH_ROLE) if it is not None else None
        if not path or path == THIS_PC or not os.path.isdir(path):
            return it, None
        srcs = [os.path.normcase(os.path.normpath(u.toLocalFile())) for u in md.urls() if u.isLocalFile()]
        t = os.path.normcase(os.path.normpath(path))
        if any(t == x or t.startswith(x.rstrip("\\") + "\\") for x in srcs):
            return it, None          # 자기 자신·자기 안쪽으로는 못 놓음
        if srcs and all(os.path.dirname(x) == t for x in srcs):
            return it, None          # 원래 있던 폴더 (탐색기처럼 아무 일 없음)
        return it, path

    @staticmethod
    def _action(ev, tgt):
        m = ev.modifiers()
        if m & Qt.ControlModifier:
            return Qt.CopyAction
        if m & Qt.ShiftModifier:
            return Qt.MoveAction
        srcs = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        same = srcs and os.path.normcase(os.path.splitdrive(srcs[0])[0]) == os.path.normcase(os.path.splitdrive(tgt)[0])   # 0.9.163 빌드 6: 파일 서버 슬래시 방향 차이
        return Qt.MoveAction if same else Qt.CopyAction

    def _set_drop_item(self, it):
        if it is not self._drop_item:
            self._drop_item = it
            self.viewport().update()

    def _drag_retarget(self, pos):
        md = getattr(self, "_drag_md", None)
        if md is not None:
            self._set_drop_item(self._target(pos, md)[1] and self.itemAt(pos))

    def _hover_expand(self):
        it = getattr(self, "_hover_item", None)
        if it is not None and it.childCount() and not it.isExpanded():
            it.setExpanded(True)

    def drawRow(self, painter, option, index):
        super().drawRow(painter, option, index)
        if self._drop_item is not None and self.itemFromIndex(index) is self._drop_item:
            r = QtCore.QRect(option.rect)
            r.setLeft(0)
            r.setRight(self.viewport().width() - 1)
            _drop_paint(self, painter, r)

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragMoveEvent(self, ev):
        md = ev.mimeData()
        if not md.hasUrls():
            ev.ignore()
            return
        pos = ev.position().toPoint()
        self._drag_md, self._as_pos = md, pos
        self._autoscroll(pos.y())
        it, path = self._target(pos, md)
        if it is not getattr(self, "_hover_item", None):
            self._hover_item = it
            self._expand_timer.start()
        if path is None:
            self._set_drop_item(None)
            drop_hint(None)
            ev.ignore()
            return
        self._set_drop_item(it)
        act = self._action(ev, path)
        ev.setDropAction(act)
        ev.accept()
        fmt = T("→ {0}(으)로 이동") if act == Qt.MoveAction else T("→ {0}(으)로 복사")
        drop_hint(fmt.format(it.text(0)), self.viewport().mapToGlobal(pos))

    def dragLeaveEvent(self, ev):
        self._set_drop_item(None)
        self._stop_autoscroll()
        self._expand_timer.stop()
        drop_hint(None)

    def dropEvent(self, ev):
        pos = ev.position().toPoint()
        it, path = self._target(pos, ev.mimeData())
        self._set_drop_item(None)
        self._stop_autoscroll()
        self._expand_timer.stop()
        drop_hint(None)
        if path is None:
            ev.ignore()
            return
        srcs = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        move = self._action(ev, path) == Qt.MoveAction
        w = self.parentWidget()
        while w is not None and not isinstance(w, Pane):
            w = w.parentWidget()
        if w is None:   # 0.9.124 받은 의견 '탐색 창에 넣으면 이동/복사 안 됨': 공용 탐색 창은 칸 안에 없어 작업할 칸을 못 찾았음 → 지금 칸으로
            mw = main_of(self)
            w = mw.pane() if mw is not None else None
        v = w.view() if w is not None else None
        log.info("탐색 창으로 놓기 %s n=%d -> %s (작업 칸 %s)", "이동" if move else "복사", len(srcs), path, "있음" if v is not None else "없음")
        if v is not None and srcs:
            v.file_op(srcs, path, move, select_in=v if os.path.normcase(v.path) == os.path.normcase(path) else None)
        ev.setDropAction(Qt.CopyAction)   # 원본 쪽이 따로 지우지 않게 (이동은 우리가 처리)
        ev.accept()

    def _folder_item(self, label, path, icon):
        it = QtWidgets.QTreeWidgetItem([label])
        it.setData(0, PATH_ROLE, path)
        it.setToolTip(0, label if devices.is_dev(path) else path)   # 휴대폰은 셸 ID 대신 이름
        it.setIcon(0, icon)
        it.addChild(QtWidgets.QTreeWidgetItem([DUMMY]))  # 펼칠 수 있게 (펼칠 때 읽음)
        return it

    def apply_side_favs(self):
        """설정 side_favs: both / 4dir / windows → 보일 즐겨찾기 묶음"""
        mode = SETTINGS["side_favs"] if SETTINGS["side_favs"] in ("both", "4dir", "windows") else "both"
        self.qe_root.setHidden(mode == "windows")
        self.fav_root.setHidden(mode == "4dir")

    def refresh_qe_favs(self):
        """4Dir 즐겨찾기 → 탐색 창 (낱개 = 폴더처럼 펼침, 묶음 = 묶음 아래에, 파일 = 누르면 연결 프로그램)"""
        try:
            root = self.qe_root
            was = {(root.child(i).text(0), root.child(i).isExpanded()) for i in range(root.childCount())}
            root.takeChildren()
        except RuntimeError:   # 탐색 창이 닫혀 지워짐 → 목록에서 빠짐
            if self.refresh_qe_favs in FAV.listeners:
                FAV.listeners.remove(self.refresh_qe_favs)
            return
        opened = {t for t, e in was if e}

        def deco(it, d):   # 0.9.130 꾸미기 (글자색·바탕·굵게·이모지)
            fg, bg = fav_colors(d)
            if fg:
                it.setForeground(0, QtGui.QColor(fg))
                it.setBackground(0, QtGui.QColor(bg))
            if d.get("bold"):
                f = it.font(0)
                f.setBold(True)
                it.setFont(0, f)
            return it

        def entry(d):
            if d.get("file"):
                it = QtWidgets.QTreeWidgetItem([fav_text(d)])
                it.setData(0, PATH_ROLE, d["path"])
                it.setData(0, FAV_FILE_ROLE, True)
                it.setToolTip(0, d["path"])
                it.setIcon(0, fav_icon(d))
                return deco(it, d)
            return deco(self._folder_item(fav_text(d), d["path"], fav_icon(d)), d)
        for start, end, group in FAV.entries():
            if group:
                g = QtWidgets.QTreeWidgetItem([group])
                g.setIcon(0, favorg.group_icon(16))
                g.setFlags(Qt.ItemIsEnabled)
                for d in FAV.items[start:end]:
                    g.addChild(entry(d))
                root.addChild(g)
                if group in opened:
                    g.setExpanded(True)
            else:
                root.addChild(entry(FAV.items[start]))
        if not FAV.items:
            root.addChild(QtWidgets.QTreeWidgetItem([T("(비어 있음 — 우클릭 > ★ 4Dir 즐겨찾기에 추가)")]))
        log.debug("탐색 창 4Dir 즐겨찾기 %d개", len(FAV.items))
        self._side_svn_start()   # 0.9.135 빌드 2

    # ---- 0.9.135 빌드 2: 탐색 창 즐겨찾기 = 즐겨찾기 바와 같게 (특수 폴더 아이콘 + SVN 표시)
    def _side_fav_items(self):
        out = []
        for root in (self.qe_root, self.fav_root):
            stack = [root.child(i) for i in range(root.childCount())]
            while stack:
                it = stack.pop(0)
                p = it.data(0, PATH_ROLE)
                if p and not it.data(0, FAV_FILE_ROLE):
                    out.append((it, p))
                elif not p:   # 4Dir 즐겨찾기 묶음 → 그 아래
                    stack.extend(it.child(i) for i in range(it.childCount()))
        return out

    def _side_svn_start(self):
        if not hasattr(self, "_side_sig"):
            self._side_st = {}
            self._side_sig = FavSvnSig(self)
            self._side_sig.done.connect(self._side_svn_apply)
            folder_idx_sig().done.connect(self._side_icons)
            SVN_SIG.changed.connect(self._side_svn_changed)
        self._side_icons()
        if OPTS["svn_status"]:
            paths = sorted({p for _, p in self._side_fav_items()})
            if paths:
                POOL.start(FavSvnJob(paths, self._side_sig.done))

    def _side_svn_changed(self, root):
        rc = os.path.normcase(root)
        if any(os.path.normcase(p).startswith(rc) for _, p in self._side_fav_items()):
            self._side_svn_start()

    def _side_svn_apply(self, st):
        self._side_st = st
        log.info("탐색 창 즐겨찾기 SVN 표시 %d개", len(st))
        self._side_icons()

    def _side_icons(self):
        try:
            dpr = self.devicePixelRatioF() or 1.0
            for it, p in self._side_fav_items():
                it.setIcon(0, svn_badged(fav_icon(fav_item(p) or {"path": p}), self._side_st.get(p), dpr))
            for it in getattr(self, "cloud_items", []):   # 0.9.142 원드라이브 등
                it.setIcon(0, cloud.nav_icon(it.data(0, PATH_ROLE)) or fav_icon({"path": it.data(0, PATH_ROLE)}))
        except RuntimeError:   # 탐색 창이 닫혀 지워짐
            pass

    def refresh_pinned(self):
        self._pinned_at = time.time()
        POOL.start(PinnedJob(self.sig))

    def _fill_pinned(self, items):
        try:
            self.fav_root.takeChildren()
        except RuntimeError:
            return
        if items is None:
            self.fav_root.addChild(QtWidgets.QTreeWidgetItem([T("(응답 없음 — 접었다 펼치면 다시 읽음)")]))
            return
        if not items:
            self.fav_root.addChild(QtWidgets.QTreeWidgetItem([T("(비어 있음)")]))
        for d in items:
            self.fav_root.addChild(self._folder_item(d["name"], d["path"], fav_icon({"path": d["path"]})))
        self._side_svn_start()   # 0.9.135 빌드 2

    def refresh_pc(self):
        POOL.start(PcInfoJob(self.sig))

    def _fill_pc(self, rows):
        # 다시 읽을 때(드라이브 꽂기/빼기, v0.9.95)는 그대로인 항목을 남겨 펼쳐 둔 것이 접히지 않게
        old = {self.pc_root.child(i).data(0, PATH_ROLE): self.pc_root.child(i) for i in range(self.pc_root.childCount())}
        exp = [p for p, it in old.items() if it.isExpanded()]
        self.pc_root.takeChildren()
        for label, path, idx in rows:
            it = old.get(path)
            self.pc_root.addChild(it if it is not None else self._folder_item(label, path, shellops.icon_for("", True, 16, idx)))
            if it is not None and it.text(0) != label:
                it.setText(0, label)
            if it is not None and idx is not None:
                it.setIcon(0, shellops.icon_for("", True, 16, idx))
        late = [path for label, path, idx in rows if idx is None]
        self._pc_retry = getattr(self, "_pc_retry", 0)
        if late and self._pc_retry < 4:   # v0.9.96 막 꽂은 드라이브 정보 늦음 → 다시
            self._pc_retry += 1
            QtCore.QTimer.singleShot(5000 * self._pc_retry, self.refresh_pc)
        elif not late:
            self._pc_retry = 0
        for p in exp:
            if p in old and old[p].treeWidget() is self:
                old[p].setExpanded(True)
        if getattr(self, "_reveal_path", None):
            self.reveal(self._reveal_path)       # 내 PC 목록이 늦게 와서 미뤄 둔 것

    # ---------------------------------------------------------- 지금 폴더까지 펼치기 (칸과 동기화)
    @staticmethod
    def _nc(p):
        return os.path.normcase(os.path.normpath(p)).rstrip("\\")

    def reveal(self, path):
        """'내 PC' 아래에서 path 까지 한 단계씩 펼치고 선택. 하위 목록은 펼칠 때 읽으므로 비동기로 이어감"""
        if SETTINGS["side_pin"]:   # 0.9.124 폴더 고정: 탐색 창은 그대로 (펼침·선택·스크롤 안 바꿈)
            log.debug("탐색 창 폴더 고정 → 따라가지 않음 %s", path)
            return
        self._reveal_path = path
        self._reveal_wait = None
        if devices.is_dev(path) or archives.is_arc(path):   # 휴대폰·압축 안은 트리 자동 펼치기 안 함
            self._reveal_path = None
            return
        if not path or path == THIS_PC or is_search(path):
            if path == THIS_PC:
                self._select(self.pc_root)
            elif is_home(path):
                self._select(self.home_root)
            self._reveal_path = None
            return
        tgt = self._nc(path)
        best, blen = None, -1
        for i in range(self.pc_root.childCount()):       # 가장 길게 겹치는 시작점 (예: E:\Downloads\x → '다운로드')
            it = self.pc_root.child(i)
            ip = it.data(0, PATH_ROLE)
            if not ip or it.text(0) == DUMMY:
                continue
            n = self._nc(ip)
            if (tgt == n or tgt.startswith(n + "\\")) and len(n) > blen:
                best, blen = it, len(n)
        if best is None:
            return                                         # 내 PC 목록 아직 → _fill_pc 가 다시 부름
        self._reveal_step(best)

    def _reveal_step(self, it):
        tgt = self._nc(self._reveal_path or "")
        if not tgt:
            return
        if self._nc(it.data(0, PATH_ROLE)) == tgt:
            self._select(it)
            self._reveal_path = None
            return
        if it.childCount() == 1 and it.child(0).text(0) == DUMMY:
            self._reveal_wait = it                         # 하위 읽기 끝나면(_fill_sub) 이어서
            if it.isExpanded():
                self._on_expand(it)
            else:
                it.setExpanded(True)
            return
        it.setExpanded(True)
        for i in range(it.childCount()):
            c = it.child(i)
            cp = c.data(0, PATH_ROLE)
            if cp and (tgt == self._nc(cp) or tgt.startswith(self._nc(cp) + "\\")):
                self._reveal_step(c)
                return
        # 0.9.124 사용자 'C:\ProgramData\…\_res 가 왼쪽에서 안 열림': 숨김 폴더(ProgramData 등)는 목록에 없어 여기서 멈췄음
        # → 탐색기처럼 지금 가는 길의 숨김 폴더만 흐리게 끼워 넣고 계속 따라감
        base = it.data(0, PATH_ROLE) or ""
        orig = self._reveal_path or ""
        if base and orig and self._nc(orig).startswith(self._nc(base).rstrip("\\") + "\\"):
            seg = orig[len(base.rstrip("\\")) + 1:].split("\\")[0]
            nxt = os.path.join(base, seg)
            if seg and os.path.isdir(nxt) and not any(self._nc(it.child(i).data(0, PATH_ROLE) or "") == self._nc(nxt) for i in range(it.childCount())):
                c = self._folder_item(seg, nxt, shellops.icon_for("", True, 16))
                c.setForeground(0, QtGui.QBrush(QtGui.QColor("#8a939c")))   # 숨김 = 흐리게 (탐색기처럼)
                pos = 0
                while pos < it.childCount() and shellops.natural_key(it.child(pos).text(0)) < shellops.natural_key(seg):
                    pos += 1
                it.insertChild(pos, c)
                log.info("탐색 창: 숨김 폴더를 길에 끼워 넣음 %s", nxt)
                self._reveal_step(c)
                return
        self._select(it)                                   # 그래도 없음 → 가장 가까운 곳
        self._reveal_path = None

    def _select(self, it):
        self.blockSignals(True)
        self.setCurrentItem(it)
        self.blockSignals(False)
        self.scrollToItem(it, QtWidgets.QAbstractItemView.PositionAtCenter)

    def reset_devices(self):
        """휴대폰 항목 아래를 다시 읽게 (빌드 6) — 펼쳐 두었으면 바로 다시 읽음"""
        for i in range(self.pc_root.childCount()):
            it = self.pc_root.child(i)
            if devices.is_dev(it.data(0, PATH_ROLE) or ""):
                was = it.isExpanded()
                it.takeChildren()
                it.addChild(QtWidgets.QTreeWidgetItem([DUMMY]))
                if was:
                    it.setExpanded(False)
                    it.setExpanded(True)

    def _on_expand(self, it):
        if it is self.fav_root:
            if time.time() - self._pinned_at > 3:   # 펼칠 때마다 윈도우 고정 목록 다시 읽음 (연달아 누르면 한 번)
                self.refresh_pinned()
            return
        if it.childCount() == 1 and it.child(0).text(0) == DUMMY:
            p = it.data(0, PATH_ROLE)
            if p and p != THIS_PC:
                POOL.start(SubdirJob(self.sig, it, p))

    def _fill_sub(self, it, names):
        try:
            p = it.data(0, PATH_ROLE)
            # 다시 읽을 때 펼쳐져 있던 하위 폴더는 다시 펼침 (폴더 옮긴 뒤 트리가 접히지 않게)
            was_open = {self._nc(it.child(i).data(0, PATH_ROLE)) for i in range(it.childCount())
                        if it.child(i).isExpanded() and it.child(i).data(0, PATH_ROLE)}
            it.takeChildren()
        except RuntimeError:
            return
        icon = shellops.icon_for("", True, 16)
        reopen = []
        for n in names:
            n, cp = n if isinstance(n, tuple) else (n, os.path.join(p, n))   # 휴대폰은 (이름, 셸 경로)
            c = self._folder_item(n, cp, icon)
            it.addChild(c)
            if not devices.is_dev(cp) and self._nc(cp) in was_open:
                reopen.append(c)
        for c in reopen:
            c.setExpanded(True)   # 펼치면 그 안을 다시 읽음
        if getattr(self, "_reveal_wait", None) is it and self._reveal_path:
            self._reveal_wait = None
            self._reveal_step(it)

    def _on_click(self, it, col):
        p = it.data(0, PATH_ROLE)
        if p and it.data(0, FAV_FILE_ROLE):   # 4Dir 즐겨찾기 파일 → 연결 프로그램 (즐겨찾기 바와 같게)
            open_fav_entry(p, self.go.emit)
            return
        if p:
            if QtWidgets.QApplication.mouseButtons() & Qt.MiddleButton:
                self.goNewTab.emit(p)
            else:
                self.go.emit(p)
                if SETTINGS["side_click_expand"] and not SETTINGS["side_pin"] and it.childCount() and not it.isExpanded() and p != THIS_PC:   # 0.9.124 사용자: 누르면 펼치기 (폴더 고정 중엔 안 펼침 — 사용자 '고정했는데 내 문서가 밑으로 밀림')
                    it.setExpanded(True)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MiddleButton:
            it = self.itemAt(ev.position().toPoint())
            if it and it.data(0, PATH_ROLE):
                self.goNewTab.emit(it.data(0, PATH_ROLE))
            return
        super().mousePressEvent(ev)

    def contextMenuEvent(self, ev):
        it = self.itemAt(ev.pos())
        if not it or not it.data(0, PATH_ROLE):
            return
        p = it.data(0, PATH_ROLE)
        m = QtWidgets.QMenu(self)
        m.addAction(T("열기"), lambda: self.go.emit(p))
        m.addAction(T("새 탭에서 열기"), lambda: self.goNewTab.emit(p))
        if p != THIS_PC:
            m.addAction(QE_FAV_ADD, lambda: FAV.add(p))
        par = it.parent()   # 0.9.130 탐색 창 '즐겨찾기 (4Dir)' 항목이면 꾸미기도 (바와 같은 메뉴)
        if par is not None and (par is self.qe_root or par.parent() is self.qe_root):
            n = os.path.normcase(os.path.normpath(p))
            i = next((k for k, d in enumerate(FAV.items) if os.path.normcase(d["path"]) == n), None)
            if i is not None:
                m.addSeparator()
                fav_deco_menu(m, i, self)
        m.exec(ev.globalPos())


# ================================================================ 경로 버튼 (브레드크럼, 옵션)
CRUMB_ROOM = 8    # 0.9.149 빌드 4: 40→24→12→8 (사용자 11/24 "10픽셀도 충분, 8픽셀이어도 상관없을듯") · 경로 버튼 줄 오른쪽에 늘 비워 둘 폭(px) — 클릭해서 주소 입력·복사할 자리
CRUMB_LEFT = 10   # 0.9.149: 경로 버튼 줄 왼쪽 빈 곳(px) — 앞쪽에서도 클릭해 입력칸 (사용자 11/24 '앞뒤로 여유')


CRUMB_SEP = "‹" if RTL else "›"   # 0.9.162 오른쪽→왼쪽 화면은 조각이 오른쪽부터 → 구분 화살표도 왼쪽으로


class Crumbs(QtWidgets.QFrame):
    """'D: > 000.작업 > (c8)...' 버튼 줄. 버튼=그 폴더로 이동, 빈 곳 클릭=입력칸으로 전환. 넘치면 앞부분을 '…' 메뉴로."""
    go = QtCore.Signal(str)
    edit = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("crumbs")
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.setCursor(Qt.IBeamCursor)
        self.lay = QtWidgets.QHBoxLayout(self)
        self.lay.setContentsMargins(CRUMB_LEFT, 0, 2, 0)   # 0.9.149 왼쪽 2→CRUMB_LEFT: 앞쪽도 빈 곳 클릭 자리
        self.lay.setSpacing(0)
        self.path = ""

    @staticmethod
    def segments(p):
        if not p or p == THIS_PC:
            return [(T(THIS_PC), THIS_PC)]
        if is_home(p):   # 0.9.134 홈 = 맨 위 (탐색기처럼 '홈' 하나)
            return [(T("홈"), p)]
        if is_search(p):   # 검색 탭: 드라이브 조각 없이 검색어 하나
            return [(T(THIS_PC), THIS_PC), (tab_title(p), p)]
        if devices.is_dev(p):   # 휴대폰: 기기 › 내장 저장공간 › …
            return [(T(THIS_PC), THIS_PC)] + devices.chain(p)
        if archives.is_ftp(p):   # 0.9.109 FTP: 내 PC › 🌐 서버 › 폴더
            return [(T(THIS_PC), THIS_PC)] + archives.chain(p)
        if archives.is_arc(p):   # 압축 안: 압축 파일이 있는 폴더까지 + 압축 › 안쪽
            return Crumbs.segments(os.path.dirname(archives.split(p)[0])) + archives.chain(p)
        out = [(T(THIS_PC), THIS_PC)]
        drive, rest = os.path.splitdrive(p)
        acc = drive + "\\"
        out.append((drive, acc))
        for part in [x for x in rest.split("\\") if x]:
            acc = os.path.join(acc, part)
            out.append((part, acc))
        return out

    def set_path(self, p):
        self.path = p
        self._rebuild()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._rebuild()

    def _rebuild(self):
        while self.lay.count():
            it = self.lay.takeAt(0)
            if it.widget():
                it.widget().hide()          # 지워지기 전까지 겹쳐 보이지 않게 즉시 숨김
                it.widget().deleteLater()
        segs = self.segments(self.path)
        # 버튼·구분자 실제 폭으로 계산 (예전엔 글자폭+22 로 어림해 실제로는 오른쪽 끝까지 꽉 참)
        # 오른쪽에 CRUMB_ROOM 만큼은 항상 비워 둠 → 빈 곳 클릭으로 경로 입력칸(전체 주소 복사)이 쉬움 (10/6 사용자 요청)
        btns = []
        for lbl, p in segs:
            b = QtWidgets.QToolButton(self)   # 부모를 먼저 줘야 스타일(여백)이 들어간 실제 폭이 나옴
            b.hide()
            b.setText(i18n.ltr(lbl))   # 0.9.162 오른쪽→왼쪽 화면에서 'C:' 가 ':C' 로 안 뒤집히게
            b.setAutoRaise(True)
            b.setCursor(Qt.ArrowCursor)
            b.setToolTip(disp_path(p))
            b.clicked.connect(lambda _=False, p=p: self.go.emit(p))
            btns.append(b)
        probe = QtWidgets.QLabel(CRUMB_SEP, self)
        probe.setStyleSheet("color:#8a939c; padding:0 1px;")
        probe.hide()
        probe.ensurePolished()
        sep_w = probe.sizeHint().width()
        probe.deleteLater()
        for b in btns:
            b.ensurePolished()
        widths = [b.sizeHint().width() + sep_w for b in btns]
        # 0.9.149 빌드 3 (사용자 11/24 '아직 넓다'): 오른쪽 빈 곳 = 늘 CRUMB_ROOM 하나로, 마지막 이름은 남은 폭을 꽉 채우게 줄임
        inner = self.width() - CRUMB_LEFT - 2 - CRUMB_ROOM   # 칩이 쓸 수 있는 폭 (2 = 오른쪽 테두리 여백)
        tiny = self.width() < 160   # 아주 좁은 칸: 앞쪽 '…' 단추를 빼고 그 자리를 이름에
        more_w = 0 if tiny else 30
        start = 0
        if sum(widths) - sep_w > inner:
            while start < len(segs) - 1 and more_w + sum(widths[start:]) - (sep_w if tiny else 0) > inner:
                start += 1
        lead = more_w if start else 0   # 앞쪽 '…' 폭
        lim = inner - lead - sum(widths[start:-1]) - (sep_w if (lead or len(segs) - start > 1) else 0)
        b = btns[-1]
        if b.sizeHint().width() > lim:   # 마지막 이름이 남은 폭보다 길면 가운데를 줄여 딱 맞춤
            full, fm = b.text(), b.fontMetrics()
            pad = b.sizeHint().width() - fm.horizontalAdvance(full)
            tw = max(12, lim - pad + 16)   # 조금 크게 시작해 1px 씩 줄여 들어가는 가장 긴 글자로 (글자 단위라 몇 px 차이는 남음)
            b.setText(fm.elidedText(full, Qt.ElideMiddle, tw))
            while tw > 12 and b.sizeHint().width() > lim:
                tw -= 1
                b.setText(fm.elidedText(full, Qt.ElideMiddle, tw))
            log.debug("경로 칩 마지막 이름 줄임 → %d (남은 폭 %d)", b.sizeHint().width(), lim)
        for b in btns[:start]:
            b.deleteLater()
        if start and more_w:
            more = QtWidgets.QToolButton()
            more.setText("…")
            more.setAutoRaise(True)
            more.setCursor(Qt.ArrowCursor)
            mm = QtWidgets.QMenu(more)
            for lbl, p in segs[:start]:
                mm.addAction(lbl, lambda p=p: self.go.emit(p))
            more.setMenu(mm)
            more.setPopupMode(QtWidgets.QToolButton.InstantPopup)
            self.lay.addWidget(more)
        for k, b in enumerate(btns[start:]):
            if k or (start and more_w):
                sep = QtWidgets.QLabel(CRUMB_SEP)
                sep.setStyleSheet("color:#8a939c; padding:0 1px;")
                self.lay.addWidget(sep)
            self.lay.addWidget(b)
            b.show()
        self.lay.addStretch(1)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.edit.emit()   # 빈 곳 클릭 → 경로 입력칸
        super().mousePressEvent(ev)


def state_panes(st):
    """저장 상태에서 보이던 칸 번호들 (자동 기록 목록 표시용)"""
    rows = layout_rows(st.get("layout", "4")) or LAYOUT_ROWS["4"]
    return sorted({i for row in rows for i in row})


def push_undo(kind, data, label):
    UNDO.append((kind, data, label))
    del UNDO[:-30]
    log.info("되돌리기 기록 %s %s (쌓인 %d)", kind, label, len(UNDO))


def open_in_explorer(path):
    """윈도우 탐색기 새 창으로 그 폴더 열기 (4Dir 이 탐색기와 다르게 동작하는 일을 할 때)"""
    target = "shell:MyComputerFolder" if path == THIS_PC else path
    log.info("윈도우 탐색기로 열기 %s", target)
    try:
        subprocess.Popen(["explorer.exe", target])
    except OSError:
        log.exception("탐색기 열기 실패 %s", target)


def reveal_in_explorer(path):
    """0.9.128 (사용자 11/10): 파일·폴더 우클릭 '윈도우 탐색기에서 열기' — 폴더는 그 폴더를, 파일은 그 파일을 고른 채로 탐색기 새 창"""
    if os.path.isdir(path):
        return open_in_explorer(path)
    log.info("윈도우 탐색기에서 고른 채로 열기 %s", path)
    try:
        subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(path)])
    except OSError:
        log.exception("탐색기 열기 실패 %s", path)


def view_scope():
    """보기 방식 범위: folder(폴더마다 기억) / pane(칸마다) / all(모든 칸·폴더 같게)"""
    return "all" if SETTINGS["view_all"] else ("folder" if SETTINGS["folder_view_memory"] else "pane")


def set_view_scope(key, main=None):
    """설정 창·보기 메뉴 공용 (0.9.126). all 로 켜면 지금 칸 보기로 모두 맞춤"""
    SETTINGS["folder_view_memory"] = key == "folder"
    SETTINGS["view_all"] = key == "all"
    log.info("보기 방식 범위 = %s", key)
    if key == "all" and main is not None and main.pane() is not None:
        p = main.pane()
        p.set_mode(p.mode)


SCRIPT_EXTS = {".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".bat", ".cmd"}   # 0.9.134 .bat·.cmd (사용자 11/12 빌드_배포.bat: 4Dir 에서 열면 cmd 가 4분 넘게 붙잡힘, 탐색기로는 5초 — 실측)


def norm_exts(text):
    """'ps1, *.EXE;py' → ['.ps1', '.exe', '.py'] (순서 그대로, 겹침 없이)"""
    out = []
    for t in str(text or "").replace(",", " ").replace(";", " ").split():
        t = t.strip().lower().lstrip("*")
        t = t if t.startswith(".") else "." + t
        if len(t) > 1 and t not in out:
            out.append(t)
    return out


def explorer_exts():
    """탐색기에게 넘겨 열 확장자 = 기본(SCRIPT_EXTS) + 설정 > 파일 목록 에서 더한 것 (0.9.134 사용자 '늘 때마다 빌드하지 않게')"""
    return SCRIPT_EXTS | set(norm_exts(SETTINGS["explorer_exts"]))


def _assoc_open_command(ext):
    """확장자의 '열기' 명령 줄 (레지스트리 연결, 예: .bat → "%1" %*, .vbs → "...WScript.exe" "%1" %*). 없으면 '' """
    try:
        n = ctypes.c_ulong(0)
        f = ctypes.windll.shlwapi.AssocQueryStringW
        f(0x20, 1, ext, "open", None, ctypes.byref(n))   # ASSOCF_NOTRUNCATE, ASSOCSTR_COMMAND — 길이 먼저
        if not n.value:
            return ""
        b = ctypes.create_unicode_buffer(n.value + 1)
        if f(0x20, 1, ext, "open", b, ctypes.byref(n)) != 0:
            return ""
        return b.value
    except Exception:
        log.exception("연결 명령 읽기 실패 %s", ext)
        return ""


SCRIPT_STARTUPINFO = None   # 시험용: 숨긴 창으로 띄우는 STARTUPINFO (시험이 사용자 화면에 cmd 창을 띄우지 않게)


def run_script_in_folder(path):
    """0.9.187 빌드 2 (이슈 #36 '.bat 을 두 번 누르면 작업 폴더가 System32'): 스크립트를 탐색기에게 넘기면 탐색기는 4Dir 의
    작업 폴더(System32, neutral_cwd)를 그대로 씀(cwd 를 줘도 무시 — 실측). 탐색기가 직접 두 번 누를 때 하는 것과 같이
    연결된 명령 줄을 파일 폴더를 작업 폴더로 해서 직접 띄움. 못 띄우면 False → 예전처럼 탐색기에게"""
    ext = os.path.splitext(path)[1].lower()
    cmd = _assoc_open_command(ext)
    low = cmd.lower()
    if not cmd or not any(k in low for k in ("%1", "%l")):
        log.info("스크립트 직접 실행 안 함 — 연결 명령 없음(%r) %s", cmd, path)
        return False
    line = os.path.expandvars(cmd)
    for k in ('"%1"', '"%L"', '"%l"'):
        line = line.replace(k, '"' + path + '"')
    for k in ("%1", "%L", "%l"):
        line = line.replace(k, '"' + path + '"')
    line = line.replace("%*", "").strip()
    folder = os.path.dirname(path)
    try:
        p = subprocess.Popen(line, cwd=folder, creationflags=0x00000010, close_fds=True, startupinfo=SCRIPT_STARTUPINFO)   # CREATE_NEW_CONSOLE (.bat 은 cmd 창)
        log.info("스크립트 직접 실행 pid=%s 작업 폴더=%s 명령=%s", p.pid, folder, line)
        return True
    except OSError as ex:
        log.warning("스크립트 직접 실행 실패 → 탐색기로 %s : %s (명령 %s)", path, ex, line)
        return False


def open_file(path):
    """파일 열기 (연결 프로그램). 0.9.126 사용자 'VideoTag.vbs 가 4Dir 에서 안 열림':
    4Dir 를 4Dir.vbs 로 띄운 줄기(탐색기 → wscript → pythonw)에서 os.startfile 로 스크립트(.vbs 등)를 열면 새 wscript 가
    실행 시작 전에 붙잡혀 멈춤(모듈 0개, 보안 프로그램 추정 — 재현 확인). 탐색기에게 넘기면 정상 → 스크립트만 탐색기로"""
    if os.path.splitext(path)[1].lower() in explorer_exts():
        if run_script_in_folder(path):
            return
        log.info("스크립트 파일은 탐색기에게 넘겨 엶 %s", path)
        subprocess.Popen(["explorer.exe", path])
        return
    if default_is_store_app(path) and open_via_handoff(path):   # 0.9.128 빌드 5 사진 앱 아래 목록에 폴더 전부
        return
    _open_bg(path)


_OPEN_LAST = {}   # 0.9.174 빌드 1: 경로(소문자) → 마지막으로 연 시각


def _open_bg(path):
    """0.9.174 빌드 1 (중국 사용자 12/9 보고 '9초 멈춤'): os.startfile(=ShellExecute)을 화면 스레드에서 부르면
    엑셀처럼 늦게 뜨는 프로그램이 다 뜰 때까지 4Dir 화면이 굳음(로그: 열기 3번 겹쳐 9초). 탐색기처럼 뒤 스레드에서 엶.
    늦게 뜨는 동안 같은 파일을 또 누르면 여러 번 열리므로 2초 안 같은 파일은 한 번만. 실패는 알림 줄로"""
    key = os.path.normcase(os.path.abspath(path))
    now = time.time()
    last = _OPEN_LAST.get(key, 0)
    if now - last < 2.0:
        log.info("파일 열기 건너뜀 — 같은 파일을 %.2f초 전에 열기 시작함 %s", now - last, path)
        return
    _OPEN_LAST[key] = now
    sig = _undo_signal()   # 화면 스레드에서 미리 만들어 둠 (뒤 스레드는 emit 만)

    def run():
        t0 = time.time()
        co = False
        try:
            co = ctypes.windll.ole32.CoInitializeEx(None, 0x2 | 0x4) in (0, 1)   # STA | DISABLE_OLE1DDE (ShellExecute 권장)
        except Exception:
            log.exception("열기 스레드 CoInitializeEx 실패")
        try:
            os.startfile(path)
            log.info("파일 열기 끝 %.2f초 (뒤 스레드) %s", time.time() - t0, path)
        except OSError as ex:
            log.warning("열기 실패 %.2f초 %s : %s", time.time() - t0, path, ex)
            _OPEN_LAST.pop(key, None)
            sig.done.emit(f"⚠ {ex}  ✕")
        finally:
            if co:
                ctypes.windll.ole32.CoUninitialize()

    threading.Thread(target=run, name="open_file", daemon=True).start()


def open_via_handoff(path):
    """탐색기 → bin\\4Dir_open.vbs 가 대신 열고 바로 끝남 (사진 앱이 폴더를 직접 읽게). 못 하면 False → 보통 열기.
    rundll32 를 바로 띄우는 길은 회사 보안이 붙잡음(모듈 0개, 실측) → 작업표시줄 고정과 같은 '탐색기 넘김'만 씀"""
    if not _handoff_line(os.path.normpath(path)):
        return False
    log.info("스토어 앱 기본 → 탐색기·4Dir_open.vbs 넘겨 엶 (사진 앱이 폴더 전체를 목록에) %s", path)
    return True


def _handoff_line(line):
    """bin\\4Dir_open.tmp 에 한 줄 적고 탐색기로 4Dir_open.vbs 실행 → True. 스토어판·vbs 없음·쓰기 실패면 False"""
    vbs = os.path.join(BIN_DIR, "4Dir_open.vbs")
    if datadir.PACKAGED or not os.path.isfile(vbs):
        return False
    req = os.path.join(BIN_DIR, "4Dir_open.tmp")   # .tmp = 배포판에 안 들어감
    try:
        new = not os.path.exists(req)
        with open(req, "a", encoding="utf-16-le", newline="") as f:
            f.write(("\ufeff" if new else "") + line + "\r\n")
        subprocess.Popen([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe"), vbs])
    except OSError:
        log.exception("넘김 실패 %s", line[:200])
        return False
    return True


def open_with_handoff(paths, app_text):
    """0.9.131 빌드 2 (사용자 11/11 문의 '연결 프로그램 ▸ 사진으로 열면 1장만'): 우클릭 '연결 프로그램 ▸ 앱' 을
    4Dir 안에서 실행하지 않고 탐색기 → 4Dir_open.vbs → 도우미(openwith.py, 열고 바로 끝남)로. 스토어 앱(사진 등)만 — 보통 프로그램은 False(윈도우가 그대로)"""
    import openwith
    files = [p for p in paths if os.path.isfile(p)]
    if not files or len(files) != len(paths) or len({os.path.normcase(os.path.dirname(p)) for p in files}) != 1:
        return False
    name = openwith.find(os.path.splitext(files[0])[1], app_text)
    if not name or openwith.is_path_app(name):
        log.info("연결 프로그램 '%s' → %s (윈도우가 그대로 엶)", app_text, "앱 못 찾음" if not name else "보통 프로그램")
        return False
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pyw):
        pyw = sys.executable
    helper = os.path.abspath(openwith.__file__)
    pid = openwith.progid_for(os.path.splitext(files[0])[1], app_text) if len(files) == 1 else None
    if not pid:   # 빌드 3: 파일 하나 + 앱 ProgId 일 때만 (데이터 객체로 넘기면 도우미가 끝난 뒤 사진 창이 25초 늦게 뜸 — 실측).
        log.info("연결 프로그램 '%s' 파일 %d개 → 윈도우가 그대로 엶 (여러 개면 고른 것들을 사진 앱이 묶어 보여 줌)", app_text, len(files))
        return False
    name = "class:" + pid
    if any("\t" in s for s in [pyw, helper, name] + files):
        return False
    ok = _handoff_line("\t".join(["openwith", pyw, helper, name] + [os.path.normpath(p) for p in files]))
    log.info("연결 프로그램 '%s'(%s) %d개 → 넘김 %s", app_text, name, len(files), "됨" if ok else "실패")
    return ok


def default_is_store_app(path):
    """그 확장자의 기본 앱이 스토어(AppX) 앱인지 — 사진·미디어 플레이어 등. 0.9.128 빌드 4 (사용자 11/10 문의):
    4Dir 처럼 계속 켜져 있는 프로그램이 직접 열면 사진 앱은 연 프로그램에게 '같은 폴더 파일 목록'을 받으려다 못 받아 1장만 보여 줌.
    여는 프로그램이 바로 끝나면 사진 앱이 폴더를 직접 읽어 전부 보여 줌 (실측: 바로 끝남 10장 / 1초 살아 있음 1장 / explorer 넘김 1장 / rundll32 10장이지만 보안에 붙잡힘 / 탐색기→vbs 10장)"""
    ext = os.path.splitext(path)[1].lower()
    if not ext:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts" + "\\" + ext + r"\UserChoice") as k:
            prog = winreg.QueryValueEx(k, "ProgId")[0]
    except OSError:
        return False
    return str(prog).startswith("AppX")


def same_folder_label():
    """'다른 칸에 같은 폴더' 메뉴 글자 — 설정(새 탭/지금 탭)에 맞게 (0.9.124)"""
    return T("다른 칸 지금 탭을 같은 폴더로") if SETTINGS["same_folder_current"] else T("다른 칸 새 탭에 같은 폴더")


def main_of(w):
    """w 가 들어 있는 4Dir 창 (Main). 창이 여러 개여도 각자 자기 창"""
    win = w.window()
    return win if isinstance(win, Main) else None


# ================================================================ 뒤로·앞으로·위로 화살표 (윈도우 탐색기처럼 같은 굵기·크기, 방향만 다름)
class ArrowIcon(QtGui.QIconEngine):
    """선 화살표를 그릴 때마다 현재 글자색으로 그림 → 밝게/어둡게 테마를 바꿔도 자동으로 맞음, 고해상도 화면도 선명"""
    ANGLE = {"back": 0, "up": 90, "fwd": 180}

    def __init__(self, way):
        super().__init__()
        self.way = way

    def clone(self):
        return ArrowIcon(self.way)

    def paint(self, p, rect, mode, state):
        pal = QtWidgets.QApplication.palette()
        grp = QtGui.QPalette.Disabled if mode == QtGui.QIcon.Disabled else QtGui.QPalette.Active
        s = min(rect.width(), rect.height())
        p.save()
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.translate(QtCore.QRectF(rect).center())
        p.rotate(self.ANGLE[{"back": "fwd", "fwd": "back"}.get(self.way, self.way) if RTL else self.way])   # 0.9.162 오른쪽→왼쪽 화면은 뒤로 = 오른쪽 화살표
        pen = QtGui.QPen(pal.color(grp, QtGui.QPalette.ButtonText), max(1.3, s * 0.085))
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        h = s * 0.34   # 왼쪽을 가리키는 화살표를 기준으로 그리고 돌림
        p.drawLine(QtCore.QPointF(h, 0), QtCore.QPointF(-h, 0))
        p.drawPolyline([QtCore.QPointF(-h + s * 0.30, -s * 0.30), QtCore.QPointF(-h, 0), QtCore.QPointF(-h + s * 0.30, s * 0.30)])
        p.restore()

    def scaledPixmap(self, size, mode, state, scale):
        pm = QtGui.QPixmap(size * scale)
        pm.fill(Qt.transparent)
        p = QtGui.QPainter(pm)
        self.paint(p, QtCore.QRect(QtCore.QPoint(0, 0), size * scale), mode, state)
        p.end()
        pm.setDevicePixelRatio(scale)
        return pm

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)


def flash_pane(pane, color="#f76b15", times=3, ms=170):
    """칸 테두리 잠깐 깜빡임 (v0.9.90 두 칸 비교). 마우스는 통과, 끝나면 스스로 지움"""
    f = QtWidgets.QFrame(pane)
    f.setObjectName("flash")
    f.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    f.setStyleSheet("QFrame#flash{border:3px solid %s; background:transparent;}" % color)
    f.setGeometry(pane.rect())
    f.show()
    f.raise_()
    left = [times * 2 - 1]
    t = QtCore.QTimer(f)

    def step():
        left[0] -= 1
        if left[0] < 0:
            t.stop()
            f.deleteLater()
            return
        f.setVisible(not f.isVisible())
    t.timeout.connect(step)
    t.start(ms)
    pane._flash = f   # 시험용
    return f


def gif_icon(kind, fg="#333333", sz=20):
    """GIF 조작 단추 아이콘 (빌드 18, 사용자 참고 그림): prev |◀ · play ▶ · pause ⏸ · stop ■ · next ▶| · save 💾 — 직접 그림"""
    dpr = 2
    pm = QtGui.QPixmap(sz * dpr, sz * dpr)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.scale(dpr * sz / 20.0, dpr * sz / 20.0)
    c = QtGui.QColor(fg)
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    P = QtCore.QPointF
    tri = lambda pts: p.drawPolygon(QtGui.QPolygonF([P(x, y) for x, y in pts]))
    if kind == "prev":
        p.drawRect(QtCore.QRectF(4, 4.5, 2.2, 11))
        tri([(15.5, 4.5), (15.5, 15.5), (7.2, 10)])
    elif kind == "next":
        p.drawRect(QtCore.QRectF(13.8, 4.5, 2.2, 11))
        tri([(4.5, 4.5), (4.5, 15.5), (12.8, 10)])
    elif kind == "play":
        tri([(6, 4), (6, 16), (16, 10)])
    elif kind == "pause":
        p.drawRect(QtCore.QRectF(5.5, 4.5, 3, 11))
        p.drawRect(QtCore.QRectF(11.5, 4.5, 3, 11))
    elif kind == "stop":
        p.drawRoundedRect(QtCore.QRectF(5, 5, 10, 10), 1.2, 1.2)
    elif kind == "autoplay":   # 빌드 28 자동 재생 — 돌아가는 화살표 안에 재생 세모
        p.setBrush(Qt.NoBrush)
        p.setPen(QtGui.QPen(c, 1.6, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(QtCore.QRectF(2.5, 2.5, 15, 15), 60 * 16, 290 * 16)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        tri([(13.2, 1.2), (17.8, 3.2), (13.8, 6.4)])   # 화살촉
        tri([(8, 6.5), (8, 13.5), (13.5, 10)])
    elif kind in ("sound", "mute"):   # 빌드 24 소리 켜짐/꺼짐 — 스피커 + 물결 / 스피커 + X
        p.drawPolygon(QtGui.QPolygonF([P(3, 7.5), P(6.5, 7.5), P(10.5, 4), P(10.5, 16), P(6.5, 12.5), P(3, 12.5)]))
        p.setBrush(Qt.NoBrush)
        p.setPen(QtGui.QPen(c, 1.6, Qt.SolidLine, Qt.RoundCap))
        if kind == "sound":
            p.drawArc(QtCore.QRectF(9.5, 6.5, 5, 7), -60 * 16, 120 * 16)
            p.drawArc(QtCore.QRectF(9.5, 4, 8.5, 12), -60 * 16, 120 * 16)
        else:
            p.drawLine(P(13, 7.5), P(17.5, 12.5))
            p.drawLine(P(17.5, 7.5), P(13, 12.5))
    elif kind == "edit":   # 0.9.111 가위 (편집)
        p.setBrush(Qt.NoBrush)
        p.setPen(QtGui.QPen(c, 1.6))
        p.drawEllipse(QtCore.QRectF(3, 12, 5, 5))
        p.drawEllipse(QtCore.QRectF(12, 12, 5, 5))
        p.drawLine(QtCore.QPointF(7, 12.5), QtCore.QPointF(15.5, 3))
        p.drawLine(QtCore.QPointF(13, 12.5), QtCore.QPointF(4.5, 3))
    elif kind == "save":
        body = QtGui.QPainterPath()   # 디스켓: 오른쪽 위 모서리를 깎은 몸통 + 위 셔터 + 아래 이름표
        body.moveTo(3.5, 3.5); body.lineTo(13.5, 3.5); body.lineTo(16.5, 6.5); body.lineTo(16.5, 16.5); body.lineTo(3.5, 16.5); body.closeSubpath()
        p.drawPath(body)
        p.setCompositionMode(QtGui.QPainter.CompositionMode_Clear)   # 셔터·이름표는 구멍으로 (밝게·어둡게 둘 다 보이게)
        p.drawRect(QtCore.QRectF(6.5, 4.5, 5.5, 3.5))
        p.drawRect(QtCore.QRectF(6, 11, 8, 4.5))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return QtGui.QIcon(pm)


def color_dot(hexcol, d=12):
    """메뉴용 색 동그라미 (탭 색)"""
    pm = QtGui.QPixmap(d, d)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QtGui.QColor(hexcol))
    p.drawEllipse(1, 1, d - 2, d - 2)
    p.end()
    return QtGui.QIcon(pm)


def arrow_icon(way):
    return QtGui.QIcon(ArrowIcon(way))


# ================================================================ 칸 하나 = 머리줄 + (사이드바 | 탭들) + 상태줄
class PaneTabBar(QtWidgets.QTabBar):
    """칸의 탭줄. 닫기 단추(×)를 탭 안쪽으로 4px (v0.9.56, 사용자: '× 가 탭 밖으로 나갔다').
    윈도우 스타일은 단추를 탭 칸 오른쪽 끝 1px 안에 두는데, 우리 탭은 칸 사이 간격(margin-right 2px)이 있어 실제
    테두리가 2px 안쪽 → 단추가 테두리 위에 걸쳐 밖으로 보였음(측정: 칸 0~79, 단추 63~78, 테두리 77).
    스타일시트 QTabBar::close-button 위치 규칙·앱 스타일 대리 모두 이 단추엔 안 먹음(실측) → 배치가 끝날 때마다 옮김"""
    CLOSE_SHIFT = 4
    countChanged = QtCore.Signal()   # 탭 수가 바뀜 (v0.9.75: 탭 하나면 탭줄 숨김 옵션)

    # 0.9.123 여러 줄 탭: 탭 목록·신호·우클릭·끌어 떼기는 QTabBar 그대로, '놓는 자리·그리기·누르기·끌어 순서 바꾸기'만 직접.
    # tabAt·tabRect 를 파이썬에서 덮어써서 Pane 의 + 단추 자리·가운데 클릭·두 번 누르기·우클릭 메뉴가 그대로 새 자리를 씀
    multi = False

    def __init__(self, *a):
        super().__init__(*a)
        # 탭 선택·추가 때 Qt 가 전체 배치 없이 그 탭 단추만 다시 놓음(실측) → 그 직후에도 옮김
        self.currentChanged.connect(self._fix_later)
        self._rects = []
        self._rows = 1
        self._hover = -1
        self._press = None    # (누른 탭 번호, 누른 자리) — 여러 줄에서 끌어 순서 바꾸기
        # 0.9.127 빌드 2 (사용자 11/9 '기본은 계속 늘어나고, 최대 줄 수는 옵션'): 최대 줄 수(0 = 자동, 계속 늘어남).
        # 넘치면 그 줄 수만 보이고 오른쪽 ▲▼ 로 한 줄씩 넘김(휠도), 고른 탭이 바뀌면 그 탭 줄이 보이게
        self._max = 0
        self._top = 0          # 보이는 첫 줄
        self._all_rows = 1
        self._follow = True    # 다음 배치 때 고른 탭 줄로 따라감
        self._ub = self._db = None
        self.currentChanged.connect(self._on_cur)

    def _on_cur(self, *_):
        if self.multi:
            self._follow = True
            self._relayout()

    def set_max_rows(self, n):
        n = max(0, int(n or 0))
        if n == self._max:
            return
        self._max = n
        self._follow = True
        log.info("탭 최대 줄 수 %s", n or "자동")
        self._relayout()

    def _scroll_btns(self):
        if self._ub is None:
            self._ub, self._db = QtWidgets.QToolButton(self), QtWidgets.QToolButton(self)
            for b, way, tip, d in ((self._ub, "up", T("위 줄 탭 보기"), -1), (self._db, "down", T("아래 줄 탭 보기"), 1)):
                b.setArrowType(Qt.UpArrow if way == "up" else Qt.DownArrow)
                b.setToolTip(tip)
                b.setAutoRaise(True)
                b.setFocusPolicy(Qt.NoFocus)
                b.clicked.connect(lambda _=False, d=d: self.scroll_rows(d))
        return self._ub, self._db

    def scroll_rows(self, d):
        """보이는 줄을 d 줄 옮김 (넘칠 때만)"""
        vis = self._rows
        new = min(max(0, self._top + d), max(0, self._all_rows - vis))
        if new != self._top:
            self._top = new
            self._follow = False
            self._relayout()
            log.debug("탭 줄 넘김 → 첫 줄 %d / 전체 %d", new, self._all_rows)

    def set_multi(self, on):
        on = bool(on)
        if on == self.multi:
            return
        self.multi = on
        self.setUsesScrollButtons(not on)
        self.setMouseTracking(on)
        self._relayout()
        log.info("탭 여러 줄 %s", on)

    def _relayout(self):
        """여러 줄: 탭을 왼쪽부터 놓고 넘치면 다음 줄 (탭 순서 그대로)"""
        if not self.multi:
            self._rects = []
            self._rows = 1
            self.updateGeometry()
            self.update()
            return
        BW = 18   # 넘칠 때 오른쪽 ▲▼ 자리

        def place(W):
            x = y = 0
            rh = 0
            rects = []
            for i in range(self.count()):
                sz = QtWidgets.QTabBar.tabSizeHint(self, i)
                w = min(sz.width(), W)
                rh = max(rh, sz.height())
                if x and x + w > W:
                    x = 0
                    y += 1
                rects.append([x, y, w])
                x += w
            return rects, rh, (rects[-1][1] + 1) if rects else 1

        W = max(60, self.width())
        rects, rh, total = place(W)
        over = bool(self._max) and total > self._max
        if over:   # ▲▼ 자리만큼 좁혀 다시 놓음
            rects, rh, total = place(max(40, W - BW))
            over = total > self._max
        rh = rh or 26
        self._rh = rh
        vis = min(total, self._max) if self._max else total
        self._all_rows = total
        if self._follow and 0 <= self.currentIndex() < len(rects):   # 고른 탭 줄이 보이게
            r = rects[self.currentIndex()][1]
            if r < self._top:
                self._top = r
            elif r >= self._top + vis:
                self._top = r - vis + 1
        self._follow = False
        self._top = min(max(0, self._top), max(0, total - vis))
        top = self._top
        self._rects = [QtCore.QRect(x, (y - top) * rh, w, rh) if top <= y < top + vis else QtCore.QRect() for x, y, w in rects]
        if vis != self._rows:
            self._rows = vis
            self.updateGeometry()
        if over or self._ub is not None:
            ub, db = self._scroll_btns()
            for b in (ub, db):
                b.setVisible(over)
            if over:
                hh = max(10, vis * rh // 2)
                ub.setGeometry(W - BW, 0, BW, hh)
                db.setGeometry(W - BW, hh, BW, max(10, vis * rh - hh))
                ub.setEnabled(top > 0)
                db.setEnabled(top + vis < total)
                ub.raise_(); db.raise_()
        self._fix_close_buttons()
        self.update()

    def tabRect(self, i):
        if self.multi:
            return QtCore.QRect(self._rects[i]) if 0 <= i < len(self._rects) else QtCore.QRect()
        return super().tabRect(i)

    def tabAt(self, pos):
        if self.multi:
            for i, r in enumerate(self._rects):
                if r.contains(pos):
                    return i
            return -1
        return super().tabAt(pos)

    def sizeHint(self):
        s = super().sizeHint()
        if self.multi:
            return QtCore.QSize(min(s.width(), 200), max(1, self._rows) * getattr(self, "_rh", s.height()))
        return s

    def minimumSizeHint(self):
        s = super().minimumSizeHint()
        if self.multi:
            return QtCore.QSize(60, max(1, self._rows) * getattr(self, "_rh", s.height()))
        return s

    def mousePressEvent(self, ev):
        if not self.multi:
            return super().mousePressEvent(ev)
        i = self.tabAt(ev.position().toPoint())
        if ev.button() == Qt.LeftButton:
            if i >= 0:
                self._press = (i, ev.position().toPoint())
                self.setCurrentIndex(i)
            self.tabBarClicked.emit(i)
        elif i >= 0 and ev.button() != Qt.RightButton:
            self.tabBarClicked.emit(i)

    def mouseMoveEvent(self, ev):
        if not self.multi:
            return super().mouseMoveEvent(ev)
        pt = ev.position().toPoint()
        h = self.tabAt(pt)
        if h != self._hover:
            self._hover = h
            self.update()
        if self._press and ev.buttons() & Qt.LeftButton and self.isMovable():
            i, p0 = self._press
            if (pt - p0).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                j = self.tabAt(pt)
                if j >= 0 and j != i:
                    self.moveTab(i, j)   # tabMoved 신호 · 현재 탭 번호도 Qt 가 맞춤
                    self._press = (j, pt)
                    self._relayout()

    def mouseReleaseEvent(self, ev):
        if not self.multi:
            return super().mouseReleaseEvent(ev)
        self._press = None

    def mouseDoubleClickEvent(self, ev):
        if not self.multi:
            return super().mouseDoubleClickEvent(ev)
        i = self.tabAt(ev.position().toPoint())
        if i >= 0:
            self.tabBarDoubleClicked.emit(i)

    def leaveEvent(self, ev):
        super().leaveEvent(ev)
        if self.multi and self._hover != -1:
            self._hover = -1
            self.update()

    def wheelEvent(self, ev):
        if not self.multi:
            return super().wheelEvent(ev)
        if self._all_rows > self._rows:   # 최대 줄 수를 넘었으면 휠 = 줄 넘김
            d = ev.angleDelta().y()
            if d:
                self.scroll_rows(-1 if d > 0 else 1)
            ev.accept()
            return
        ev.ignore()   # 여러 줄에선 휠로 탭 바꾸지 않음 (줄이 많아 헷갈림)

    def _paint_multi(self):
        p = QtWidgets.QStylePainter(self)
        cur = self.currentIndex()
        for i in list(range(self.count())):
            if i == cur or self.tabRect(i).isNull():   # 넘겨서 안 보이는 줄의 탭은 안 그림
                continue
            self._paint_tab(p, i)
        if 0 <= cur < self.count() and not self.tabRect(cur).isNull():
            self._paint_tab(p, cur)   # 고른 탭은 마지막에 (테두리가 위로)
        p.end()

    def _paint_tab(self, p, i):
        opt = QtWidgets.QStyleOptionTab()
        self.initStyleOption(opt, i)
        opt.rect = self.tabRect(i)
        opt.state &= ~QtWidgets.QStyle.State_MouseOver
        if i == self._hover:
            opt.state |= QtWidgets.QStyle.State_MouseOver
        # 모양(배경·테두리)만 스타일로, 글자·아이콘은 직접 — 스타일의 글자 그리기는 Qt 안쪽 한 줄 자리를 써서 잘리고 밀렸음(실제 화면 캡처로 확인)
        opt.text = ""
        opt.icon = QtGui.QIcon()
        p.drawControl(QtWidgets.QStyle.CE_TabBarTabShape, opt)
        r = opt.rect.adjusted(9, 0, -6, 0)
        cb = self.tabButton(i, QtWidgets.QTabBar.RightSide)
        if cb is not None:
            r.setRight(opt.rect.right() - self.CLOSE_SHIFT - cb.width() - 3)
        ic = self.tabIcon(i)
        if not ic.isNull():
            isz = self.iconSize()
            ic.paint(p, QtCore.QRect(r.left(), r.top() + (r.height() - isz.height()) // 2, isz.width(), isz.height()))
            r.setLeft(r.left() + isz.width() + 4)
        sel = i == self.currentIndex()
        f = QtGui.QFont(self.font())
        f.setBold(sel)
        p.setFont(f)
        dark = self.palette().color(QtGui.QPalette.Window).lightness() < 128
        fx = ui_parts.fixed(dark)
        p.setPen(QtGui.QColor(fx["tab_sel_text"] if sel else fx["tab_text"]))
        txt = QtGui.QFontMetrics(f).elidedText(self.tabText(i), self.elideMode() if self.elideMode() != Qt.ElideNone else Qt.ElideRight, max(10, r.width()))
        p.drawText(r, int(Qt.AlignVCenter | Qt.AlignLeft), txt)

    def _fix_later(self, *_):
        QtCore.QTimer.singleShot(0, self._fix_close_buttons)

    def tabLayoutChange(self):
        super().tabLayoutChange()
        if self.multi:
            self._relayout()
        self._fix_close_buttons()

    def tabInserted(self, index):
        super().tabInserted(index)
        self._fix_later()
        self.countChanged.emit()

    def tabRemoved(self, index):
        super().tabRemoved(index)
        self._fix_later()
        self.countChanged.emit()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.multi:
            self._relayout()
        self._fix_later()

    color_of = staticmethod(lambda i: "")   # Pane 이 바꿔 끼움: 탭 i 의 색 이름 (v0.9.89)

    def paintEvent(self, ev):
        if self.multi:
            self._paint_multi()
        else:
            super().paintEvent(ev)
        cols = [(i, self.color_of(i)) for i in range(self.count())]
        cols = [(i, labels.tab_hex(c)) for i, c in cols if labels.tab_hex(c)]   # v0.9.90 직접 고른 색도
        if not cols:
            return
        p = QtGui.QPainter(self)
        for i, c in cols:
            if self.tabRect(i).isNull():
                continue
            r = self.tabRect(i).adjusted(1, 0, -3, 0)   # 탭 사이 간격(오른쪽 2px) 빼고
            col = QtGui.QColor(c)
            tint = QtGui.QColor(col)
            tint.setAlpha(70 if i == self.currentIndex() else 45)
            p.fillRect(r, tint)
            p.fillRect(QtCore.QRect(r.left(), r.top(), r.width(), 3), col)   # 위쪽 진한 띠
        p.end()

    def _fix_close_buttons(self):
        for i in range(self.count()):
            b = self.tabButton(i, QtWidgets.QTabBar.RightSide)
            if b is not None:
                r = self.tabRect(i)
                if self.multi:   # 여러 줄: 줄 높이 가운데로, Qt 가 화면 밖이라 숨긴 단추도 보이게
                    if r.isNull():   # 넘겨서 안 보이는 줄
                        b.hide()
                        continue
                    b.move(r.right() - self.CLOSE_SHIFT - b.width(), r.top() + (r.height() - b.height()) // 2)
                    if not b.isVisible() and self.isVisible():
                        b.show()
                else:
                    b.move(r.right() - self.CLOSE_SHIFT - b.width(), b.y())


class ChipBar(QtWidgets.QWidget):
    """형식 단추 줄 (빌드 17, galleryV8 참고): [전체 n] [폴더 n] [JPG n] [PSD n]… 많은 순 + 들어가지 않는 것은 '+N ▾'.
    누르면 그 형식만, Ctrl+누르기 = 여러 개. 형식이 2가지 이상일 때만 보임. 폴더를 옮기면 전체로.
    빌드 18 (사용자 11/5): 단추는 절대 안 눌림(글자 '…' 금지) → 폭에 들어가는 만큼만 보이고 나머지는 '+N ▾',
    15% 작게, 형식마다 색(형식 딱지와 같은 thumbs.BADGE_COLORS, 폴더 노랑, 없는 형식은 확장명으로 정해지는 고정 색)"""
    SCALE = 0.85
    FOLDER = "#d9a520"
    OTHER = ["#5c6bc0", "#00897b", "#c0392b", "#7b1fa2", "#0277bd", "#558b2f", "#ad1457", "#6d4c41", "#00838f", "#ef6c00"]

    def __init__(self, pane):
        super().__init__()
        self.pane = pane
        self.setObjectName("chipBar")
        self.lay = QtWidgets.QHBoxLayout(self)
        self.lay.setContentsMargins(4, 2, 4, 2)
        self.lay.setSpacing(3)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)   # 좁으면 단추를 줄이지 않고 '+N ▾' 로 (창 축소를 막지 않게)
        self.sig = None
        self.chips = []      # [(형식 키, 단추, 고름?)] — 키 None = 전체
        self.more = None
        self.counts = {}
        self.v = None
        self.setVisible(False)

    @classmethod
    def color_of(cls, k):
        if k is None:
            return "#2f6fd0"
        if k == "/":
            return cls.FOLDER
        c = thumbs.BADGE_COLORS.get(k)
        return c or cls.OTHER[zlib.crc32((k or "-").encode()) % len(cls.OTHER)]

    def _style(self, b, k, on):
        c = QtGui.QColor(self.color_of(k))
        dark = self.palette().color(QtGui.QPalette.Window).lightness() < 128
        fg = c.lighter(170) if dark else c.darker(115)
        if on:
            css = f"background:{c.name()}; color:white; border:1px solid {c.name()};"
        else:
            css = (f"background:rgba({c.red()},{c.green()},{c.blue()},{40 if dark else 28}); color:{fg.name()};"
                   f" border:1px solid rgba({c.red()},{c.green()},{c.blue()},170);")
        b.setStyleSheet(f"QToolButton{{{css} border-radius:8px; padding:0px 7px; margin:0;}}"
                        f"QToolButton:hover{{background:rgba({c.red()},{c.green()},{c.blue()},80);}}"
                        "QToolButton::menu-indicator{image:none; width:0;}")
        f = b.font()
        f.setPointSizeF(max(6.0, QtWidgets.QApplication.font().pointSizeF() * self.SCALE))
        b.setFont(f)
        b.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)

    def _clear(self):
        while self.lay.count():
            it = self.lay.takeAt(0)
            if it.widget():
                it.widget().hide()   # 0.9.122: 지워지기 전까지 새 단추와 겹쳐 그려지지 않게
                it.widget().deleteLater()
        self.chips, self.more = [], None

    def refresh(self, v, force=False):
        if v is None or not OPTS["type_chips"] or OPTS["chips_global"] or v.path == THIS_PC or devices.is_dev(v.path):
            self.setVisible(False)
            self.sig = None
            return
        m = v.model_
        counts = {}
        for e in m.all:
            k = kind_of(e)
            counts[k] = counts.get(k, 0) + 1
        sel = set(getattr(m, "ext_filter", set()) or ())
        sig = (id(v), v.path, tuple(sorted(counts.items())), tuple(sorted(sel)))
        if sig == self.sig and not force:
            return
        self.sig = sig
        self._clear()
        if len(counts) < 2 and not sel:
            self.setVisible(False)
            return
        self.v, self.counts = v, counts
        order = (["/"] if "/" in counts else []) + sorted((k for k in counts if k != "/"), key=lambda k: (-counts[k], k))
        self._chip(v, T("전체"), None, len(m.all), not sel)
        for k in order:
            self._chip(v, kind_label(k), k, counts[k], k in sel)
        b = QtWidgets.QToolButton()
        b.setObjectName("chipMore")
        b.setToolTip(T("나머지 형식"))
        b.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        b.setFocusPolicy(Qt.NoFocus)
        self._style(b, None, False)
        mm = QtWidgets.QMenu(b)
        mm.aboutToShow.connect(lambda mm=mm: self._fill_more(mm))
        b.setMenu(mm)
        self.lay.addWidget(b)
        self.more = b
        self.lay.addStretch(1)
        self.setVisible(True)
        self._fit()

    def _chip(self, v, label, k, n, on):
        b = QtWidgets.QToolButton()
        b.setObjectName("chip")
        b.setText(f"{label} {n:,}" if OPTS["chip_counts"] else label)   # 0.9.122: 개수는 옵션 (기본 안 씀)
        if not OPTS["chip_counts"]:
            b.setToolTip(f"{label}  ({n:,})")
        b.setCheckable(True)
        b.setChecked(on)
        b.setToolTip((b.toolTip() + "\n" if b.toolTip() else "") + (T("전체 보기") if k is None else T("{0} 만 보기 — Ctrl+누르기 = 여러 형식").format(label)))
        b.setFocusPolicy(Qt.NoFocus)
        self._style(b, k, on)
        b.setMinimumSize(b.sizeHint())   # 0.9.122: 아주 좁아도 1px 도 눌리지 않게 (넘치면 잘림, 글자 '…' 없음)
        b.clicked.connect(lambda *_: self._pick(v, k, bool(QtWidgets.QApplication.keyboardModifiers() & Qt.ControlModifier)))
        self.lay.addWidget(b)
        self.chips.append((k, b, on))
        return b

    def _fit(self):
        """폭에 들어가는 단추만 보임 ('전체'·고른 단추는 항상), 나머지 수는 '+N ▾' (빌드 18)"""
        if not self.chips or self.more is None:
            return
        sp = self.lay.spacing()
        m = self.lay.contentsMargins()
        avail = self.width() - m.left() - m.right()
        must = [i for i, (k, b, on) in enumerate(self.chips) if k is None or on]
        used = sum(self.chips[i][1].sizeHint().width() + sp for i in must)
        show = set(must)
        rest = [i for i in range(len(self.chips)) if i not in show]
        for n_hidden_after, i in enumerate(rest):
            w = self.chips[i][1].sizeHint().width() + sp
            left = len(rest) - n_hidden_after - 1
            self.more.setText(f"+{left} ▾")
            mw = self.more.sizeHint().width() + sp if left else 0
            if used + w + mw > avail:
                break
            used += w
            show.add(i)
        hidden = [i for i in range(len(self.chips)) if i not in show]
        for i, (k, b, on) in enumerate(self.chips):
            b.setVisible(i in show)
        self.more.setText(f"+{len(hidden)} ▾")
        self.more.setVisible(bool(hidden))
        self._hidden = [self.chips[i][0] for i in hidden]

    def _fill_more(self, mm):
        mm.clear()
        sel = set(getattr(self.v.model_, "ext_filter", set()) or ()) if self.v else set()
        for k in getattr(self, "_hidden", []):
            a = mm.addAction(color_dot(self.color_of(k)), f"{kind_label(k)}  ({self.counts.get(k, 0):,})",
                             lambda k=k: self._pick(self.v, k, False))
            a.setCheckable(True)
            a.setChecked(k in sel)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()

    def _pick(self, v, k, add):
        cur = set(getattr(v.model_, "ext_filter", set()) or ())
        if k is None:
            new = set()
        elif add:
            new = cur ^ {k}
        else:
            new = set() if cur == {k} else {k}   # 고른 것을 다시 누르면 전체로
        v.set_ext_filter(new)
        self.refresh(v, force=True)


class GlobalChipBar(ChipBar):
    """형식 단추 맨 위 한 줄 (0.9.122, 사용자 11/10 '칸마다 말고 상단으로 뽑아 전체 적용'): 보이는 모든 칸의 지금 폴더 형식을 합쳐 보여 주고,
    누르면 모든 칸에 같은 형식 거르기. 고른 형식은 폴더를 옮겨도 유지('전체'를 누를 때까지) — main.chip_sel"""

    def __init__(self, main):
        super().__init__(None)
        self.main = main
        self.lay.setContentsMargins(6, 2, 6, 2)

    def views(self):
        out = []
        for p in getattr(self.main, "panes", []):
            if not shiboken6.isValid(p):   # 0.9.137 빌드 4: 창을 바로 닫아 칸이 이미 지워졌으면 건너뜀
                continue
            if not p.isHidden() and p.view() is not None and p.view().path and p.view().path != THIS_PC and not devices.is_dev(p.view().path):
                out.append(p.view())
        return out

    def refresh_all(self, force=False):
        if not OPTS["type_chips"] or not OPTS["chips_global"]:
            self.setVisible(False)
            self.sig = None
            return
        vs = self.views()
        counts = {}
        for v in vs:
            for e in v.model_.all:
                k = kind_of(e)
                counts[k] = counts.get(k, 0) + 1
        sel = set(self.main.chip_sel)
        for k in sel:
            counts.setdefault(k, 0)
        sig = (tuple(id(v) for v in vs), tuple(v.path for v in vs), tuple(sorted(counts.items())), tuple(sorted(sel)), OPTS["chip_counts"])
        if sig == self.sig and not force:
            return
        self.sig = sig
        self._clear()
        if len(counts) < 2 and not sel:
            self.setVisible(False)
            return
        self.v, self.counts = None, counts
        order = (["/"] if "/" in counts else []) + sorted((k for k in counts if k != "/"), key=lambda k: (-counts[k], k))
        self._chip(None, T("전체"), None, sum(counts.values()), not sel)
        for k in order:
            self._chip(None, kind_label(k), k, counts[k], k in sel)
        b = QtWidgets.QToolButton()
        b.setObjectName("chipMore")
        b.setToolTip(T("나머지 형식"))
        b.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        b.setFocusPolicy(Qt.NoFocus)
        self._style(b, None, False)
        mm = QtWidgets.QMenu(b)
        mm.aboutToShow.connect(lambda mm=mm: self._fill_more(mm))
        b.setMenu(mm)
        self.lay.addWidget(b)
        self.more = b
        self.lay.addStretch(1)
        self.setVisible(True)
        self._fit()

    def _fill_more(self, mm):
        mm.clear()
        for k in getattr(self, "_hidden", []):
            a = mm.addAction(color_dot(self.color_of(k)), f"{kind_label(k)}  ({self.counts.get(k, 0):,})", lambda k=k: self._pick(None, k, False))
            a.setCheckable(True)
            a.setChecked(k in self.main.chip_sel)

    def _pick(self, v, k, add):
        cur = set(self.main.chip_sel)
        if k is None:
            new = set()
        elif add:
            new = cur ^ {k}
        else:
            new = set() if cur == {k} else {k}
        self.main.chip_sel = new
        for vv in self.views():
            vv.set_ext_filter(new)
        log.info("형식 단추(맨 위) %s → 칸 %d개", sorted(new) or "전체", len(self.views()))
        self.refresh_all(force=True)

    def apply_to(self, v):
        """폴더를 새로 읽은 칸에도 맨 위에서 고른 형식을 그대로"""
        if OPTS["type_chips"] and OPTS["chips_global"] and self.main.chip_sel and v.path != THIS_PC:
            if set(getattr(v.model_, "ext_filter", set()) or ()) != set(self.main.chip_sel):
                v.set_ext_filter(set(self.main.chip_sel))


class Pane(QtWidgets.QFrame):
    changed = QtCore.Signal()

    def __init__(self, idx, parent=None):
        super().__init__(parent)
        self.idx = idx
        self.shown = True
        self.base_mode = "details"   # 0.9.116: 칸 기본 보기 (새 탭·기억 없는 폴더). self.mode = 지금 탭이 실제로 보이는 보기
        self.pages = {}
        self.setObjectName("pane")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ---- 머리줄: 뒤로 앞으로 위로 새로고침 새폴더 | 주소 | 보기 | 탐색창
        head = QtWidgets.QWidget()
        head.setObjectName("paneHead")
        # 칸이 좁아지면 머리줄 끝이 가려지게(창 가로 축소를 막지 않도록)
        head.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        bar = QtWidgets.QHBoxLayout(head)
        bar.setContentsMargins(4, 3, 4, 3)
        bar.setSpacing(2)
        st = self.style()

        def btn(icon, tip, fn, text=None):
            b = QtWidgets.QToolButton()
            if icon is not None:
                b.setIcon(st.standardIcon(icon) if isinstance(icon, QtWidgets.QStyle.StandardPixmap) else icon)
            if text:
                b.setText(text)
                b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if icon is not None else Qt.ToolButtonTextOnly)
            b.setToolTip(tip)
            b.setAutoRaise(True)
            if fn:
                b.clicked.connect(fn)
            bar.addWidget(b)
            return b

        self.btn_side = btn(None, T("탐색 창 보이기/숨기기"), self.toggle_sidebar, "☰")
        self.btn_side.setCheckable(True)
        btn(arrow_icon("back"), T("뒤로 (Alt+←)"), lambda: self.view() and self.view().go_back())
        btn(arrow_icon("fwd"), T("앞으로 (Alt+→)"), lambda: self.view() and self.view().go_fwd())
        btn(arrow_icon("up"), T("상위 폴더 (Backspace)"), lambda: self.view() and self.view().go_up())
        btn(QtWidgets.QStyle.SP_FileDialogNewFolder, T("새 폴더 (Ctrl+Shift+N)"), lambda: self.view() and self.view().do_new_folder())
        btn(QtWidgets.QStyle.SP_BrowserReload, T("새로 고침 (F5)"), lambda: self.view() and self.view().reload("button"))
        # 주소: 전체 경로 입력칸(기본) 또는 경로 버튼(브레드크럼, 옵션) — 버튼 모드에서 빈 곳 클릭하면 입력칸
        self.addr = QtWidgets.QLineEdit()
        self.addr.setLayoutDirection(Qt.LeftToRight)   # 0.9.162 경로 입력칸은 오른쪽→왼쪽 언어에서도 왼쪽→오른쪽
        self.addr.setPlaceholderText(T("경로 입력 후 Enter (Ctrl+L)"))
        self.addr.returnPressed.connect(self._addr_go)
        self.addr.installEventFilter(self)
        # 0.9.116 (사용자 11/8 #21): 몇 글자 치면 자주·최근 간 폴더 후보 / 경로를 치면 그 아래 폴더 후보
        self._addr_model = QtCore.QStringListModel(self)
        self._addr_comp = QtWidgets.QCompleter(self._addr_model, self)
        self._addr_comp.setCompletionMode(QtWidgets.QCompleter.UnfilteredPopupCompletion)
        self._addr_comp.setMaxVisibleItems(12)
        self._addr_comp.setWidget(self.addr)
        self._addr_comp.activated[str].connect(self._addr_pick)
        self.addr.textEdited.connect(self._addr_suggest)
        self.crumbs = Crumbs()
        self.crumbs.go.connect(lambda p: self.go(p))
        self.crumbs.edit.connect(self._crumb_edit)
        self.addr_stack = QtWidgets.QStackedWidget()
        self.addr_stack.addWidget(self.addr)
        self.addr_stack.addWidget(self.crumbs)
        self.addr_stack.setFixedHeight(self.addr.sizeHint().height())
        self.addr_stack.setMinimumWidth(60)
        self.crumbs.setMinimumWidth(0)
        bar.addWidget(self.addr_stack, 1)
        # 빠른 필터 (현재 폴더에서 이름으로 거르기)
        self.filt = QtWidgets.QLineEdit()
        self.filt.setPlaceholderText(T("🔍 필터 (Ctrl+F)"))
        self.filt.setClearButtonEnabled(True)
        self.filt.setMinimumWidth(50)
        self.filt.setMaximumWidth(150)
        self.filt.setToolTip(T("현재 폴더에서 이름에 이 글자가 든 것만 보기 (* ? 와일드카드 가능) · Esc 로 지우기")
                             + "\n" + T("없으면 하위 폴더까지 저절로 찾음 · Enter = 바로 하위 폴더까지"))
        self._pre = ""   # 0.9.189: 한글 조합 중인 글자 (아직 filt.text() 에 없음)
        self._keep_filt = False
        self._deep_t = QtCore.QTimer(self)
        self._deep_t.setSingleShot(True)
        self._deep_t.timeout.connect(self._deep_auto)
        self.filt.textChanged.connect(self._on_filter)
        self.filt.installEventFilter(self)
        # 평소엔 🔍 버튼만 (주소줄을 넓게) → 누르거나 Ctrl+F 면 필터칸이 펼쳐짐 (10/2 사용자 제안)
        self.btn_find = btn(None, T("빠른 필터 (Ctrl+F)"), self.open_filter, "🔍")
        bar.addWidget(self.filt)
        self.btn_deep = btn(None, T("이 폴더 아래 전부에서 찾기 — 필터 글자로 (필터칸에서 Shift+Enter)"), self.folder_search, "⤵")
        # 0.9.162 빌드 9 토론 #22: 필터 방식 — 맞는 것만 보기(기본) / 강조(맞는 이름만 색칠, 나머지도 보임). 모든 칸 같이
        self.btn_hl = btn(None, T("강조: 맞는 이름만 색칠하고 나머지도 그대로 보이기 (끄면 맞는 것만 보기)"), self.toggle_filter_hl, "🖍")
        self.btn_hl.setCheckable(True)
        self.btn_hl.setChecked(bool(SETTINGS["filter_hl"]))
        self.btn_hl.setVisible(False)
        self.filt.setVisible(False)
        self.btn_deep.setVisible(False)
        self.btn_view = btn(None, T("보기 방식·표시 옵션"), None, T("보기"))
        self.btn_view.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        vm = QtWidgets.QMenu(self.btn_view)
        vm.aboutToShow.connect(lambda: self.fill_view_menu(vm))
        self.btn_view.setMenu(vm)
        lay.addWidget(head)

        # ---- 본문: 사이드바 | (탭 줄 + 탭 내용)
        self.body = QtWidgets.QSplitter(Qt.Horizontal)
        self.body.setChildrenCollapsible(False)
        self.body.setHandleWidth(3)
        self.side = None   # 처음 보일 때 생성(가볍게)
        self.side_host = QtWidgets.QWidget()
        self.side_host.setObjectName("sideHost")
        QtWidgets.QVBoxLayout(self.side_host).setContentsMargins(0, 0, 0, 0)
        self.body.addWidget(self.side_host)

        right = QtWidgets.QWidget()
        rl = QtWidgets.QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        tabrow = QtWidgets.QWidget()
        tabrow.setObjectName("tabRow")
        tl = QtWidgets.QHBoxLayout(tabrow)
        tl.setContentsMargins(4, 3, 4, 0)
        tl.setSpacing(2)
        self.bar = PaneTabBar()
        self.bar.setTabsClosable(True)
        self.bar.setMovable(True)
        self.bar.setExpanding(False)
        self.bar.setDrawBase(False)
        self.bar.setElideMode(Qt.ElideRight)
        self.bar.setUsesScrollButtons(True)
        self.bar.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.bar.color_of = lambda i: getattr(self.pages.get(self.bar.tabData(i)), "tab_color", "")
        self.bar.set_max_rows(SETTINGS["tab_max_rows"])   # 0.9.127 최대 줄 수 (0 = 자동)
        self.bar.set_multi(SETTINGS["tab_multirow"])   # 0.9.123 여러 줄 탭
        tl.addWidget(self.bar)
        tl.addSpacing(36)   # + 버튼 자리(탭이 넘칠 때)
        # + 버튼: 마지막 탭 바로 오른쪽에 붙어 다님 (_place_plus)
        plus = QtWidgets.QToolButton(tabrow)
        plus.setObjectName("plusTab")
        plus.setText("+")
        plus.setToolTip(T("새 탭 (Ctrl+T)"))
        plus.setAutoRaise(True)
        plus.setFixedSize(34, 26)   # 예전 24x22 는 너무 작음 (10/5 사용자 요청)
        plus.clicked.connect(lambda: self.add_tab(new_tab_path(self.view().path if self.view() else THIS_PC), focus=True))
        self.plus = plus
        rl.addWidget(tabrow)
        self.chips = ChipBar(self)   # 빌드 17: [전체][폴더][JPG][PSD]… (galleryV8 참고)
        rl.addWidget(self.chips)
        self.stack = QtWidgets.QStackedWidget()
        rl.addWidget(self.stack, 1)
        self.body.addWidget(right)
        self.body.setStretchFactor(1, 1)
        self.body.splitterMoved.connect(lambda *_: self.changed.emit())
        lay.addWidget(self.body, 1)

        self.bar.tabCloseRequested.connect(self.close_tab)
        self.bar.currentChanged.connect(self._on_tab_changed)
        # 탭을 누르면 그 칸이 활성 + 목록에 키보드 포커스 (탭줄은 클릭해도 포커스를 안 가져가 칸이 안 바뀌었음, 10/13 사용자 지적)
        # 바로 하면 탭 바뀜(currentChanged)보다 먼저라 이전 탭 목록에 포커스 → 다음 차례에
        self.bar.tabBarClicked.connect(lambda i: QtCore.QTimer.singleShot(0, self._focus_current))
        self.bar.tabMoved.connect(lambda *_: self.changed.emit())
        self.bar.installEventFilter(self)
        tabrow.installEventFilter(self)
        self.tabrow = tabrow
        self.bar.countChanged.connect(self.update_tabrow)

        self.bar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.bar.customContextMenuRequested.connect(self._tab_menu)

        self.stat = QtWidgets.QLabel()
        self.stat.setObjectName("paneStatus")
        self.stat.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)   # 긴 상태 글자가 창 축소를 막지 않게
        lay.addWidget(self.stat)
        self.stat.setVisible(bool(SETTINGS["show_pane_status"]))   # 0.9.180 이슈 #35 상태줄 숨기기
        # 0.9.153 토론 #17: 이 칸을 미리보기로 쓸 때의 자리 (머리줄 '미리보기 [✕ 파일 목록으로]' + 미리보기)
        self.prev_slot = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(self.prev_slot)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(0)
        self.slot_hdr = QtWidgets.QWidget()   # 0.9.154 빌드 2 (사용자 11/26 '저 위에는 남겨야지'): '내용만 보기' 여도 머리줄은 그대로
        sh = QtWidgets.QHBoxLayout(self.slot_hdr)
        sh.setContentsMargins(8, 3, 4, 3)
        sh.addWidget(QtWidgets.QLabel(T("미리보기")))
        sh.addStretch(1)
        self.bare_btn = QtWidgets.QToolButton()   # 빌드 2: 켜는 곳을 찾기 쉽게 머리줄에도 (우클릭 메뉴와 같은 것)
        self.bare_btn.setText(T("내용만 보기"))
        self.bare_btn.setToolTip(T("내용만 보기 (도구·정보 숨김)"))
        self.bare_btn.setCheckable(True)
        self.bare_btn.setAutoRaise(True)
        self.bare_btn.setChecked(bool(SETTINGS["preview_bare"]))
        self.bare_btn.toggled.connect(lambda on: PREVIEW_WIN is not None and PREVIEW_WIN.pane.set_bare(on))
        sh.addWidget(self.bare_btn)
        back = QtWidgets.QToolButton()
        back.setText(T("✕ 파일 목록으로"))
        back.setAutoRaise(True)
        back.clicked.connect(lambda *_: main_of(self) and main_of(self).set_preview_slot(None))
        sh.addWidget(back)
        sl.addWidget(self.slot_hdr)
        self.prev_slot.setVisible(False)
        lay.addWidget(self.prev_slot, 1)
        self.is_preview_slot = False
        self._slot_hidden = []
        self._prev = None
        self.set_sidebar(False, save=False)
        self.set_breadcrumb(SETTINGS["breadcrumb"])

    # ---------------------------------------------------------- 주소: 경로 버튼(브레드크럼) / 입력칸
    def set_breadcrumb(self, on):
        self.breadcrumb = on
        self.addr_stack.setCurrentWidget(self.crumbs if on else self.addr)

    def _crumb_edit(self):
        self.addr_stack.setCurrentWidget(self.addr)
        self.addr.setFocus()
        self.addr.selectAll()

    def _crumb_back(self):
        if self.breadcrumb:
            self.addr_stack.setCurrentWidget(self.crumbs)

    def refresh_chips(self, v):
        """형식 단추: 칸마다 줄 또는 맨 위 한 줄 (0.9.122)"""
        self.chips.refresh(v)
        mw = main_of(self)
        g = getattr(mw, "global_chips", None) if mw is not None else None
        if g is not None:
            g.apply_to(v)
            QtCore.QTimer.singleShot(0, g, g.refresh_all)   # 0.9.137 빌드 4: g 가 지워지면 Qt 가 취소

    # ---------------------------------------------------------- 빠른 필터
    # ---- 0.9.189 (사용자 12/23 '합치고, 없으면 자동으로 하위 폴더까지'): 필터칸 하나로 지금 폴더 거르기 + 하위 폴더 찾기
    #      같은 탭에서 '폴더 아래 찾기' 로 옮기고 필터칸·커서·한글 조합은 그대로 둠. 글자를 다 지우면 원래 폴더로
    DEEP_MS = 700   # 글자를 멈춘 뒤 이만큼 지나면 (치는 도중에 하위 폴더를 훑지 않게)

    def _filt_text(self):
        """필터칸 글자 + 조합 중인 한글 (마지막 글자는 다음 글자를 치기 전까지 text() 에 안 들어옴)"""
        t = self.filt.text()
        if self._pre:
            c = self.filt.cursorPosition()
            t = t[:c] + self._pre + t[c:]
        return t.strip()

    @staticmethod
    def _deep_of(v):
        """v 가 필터칸에서 시작한 하위 폴더 찾기를 보여 주는 중이면 (원래 폴더, 글자)"""
        d = getattr(v, "deep", None) if v is not None else None
        return d if d and v.path == search_path(d[1], d[0]) else None

    def _deep_ok(self, v):
        """하위 폴더를 훑을 수 있는 보통 폴더인지 (잠긴 탭은 그 폴더에 있어야 하므로 제외 → Shift+Enter 새 탭)"""
        return bool(v is not None and v.path and v.path != THIS_PC and not v.locked and not is_search(v.path)
                    and not devices.is_dev(v.path) and not archives.is_arc(v.path) and not ftpfs.is_ftp(v.path))

    def _on_filter(self, text):
        v = self.view()
        if not v:
            return
        if self._deep_of(v):
            if self._filt_text():
                self._deep_t.start(self.DEEP_MS)
            else:
                self._deep_home(v)
            return
        v.set_filter(text)
        if self._filt_text() and self._deep_ok(v):
            self._deep_t.start(self.DEEP_MS)
        else:
            self._deep_t.stop()

    def _deep_home(self, v):
        """글자를 다 지움 → 찾기 전 폴더로 (기록에 남긴 것도 되돌림)"""
        self._deep_t.stop()
        src = v.deep[0]
        v.deep = None
        if v.back and v.back[-1] == src:
            v.back.pop()
        log.info("필터칸 비움 → 찾기 전 폴더로 %s", src)
        self._keep_filt = self.filt.hasFocus()   # 이어서 다른 글자를 칠 수 있게 필터칸은 열어 둠
        try:
            v.navigate(src, record=False)
        finally:
            self._keep_filt = False

    def _deep_auto(self):
        """글자를 멈춤: 지금 폴더에 맞는 이름이 하나도 없으면 하위 폴더까지"""
        v, q = self.view(), self._filt_text()
        d = self._deep_of(v)
        if d:
            if not q:
                self._deep_home(v)
            elif q != d[1]:
                self._deep_go(v, q)
            return
        if not q or not self._deep_ok(v) or v.editing():
            return
        if len(q) < 2 and q.isascii():   # 영문 한 글자는 너무 많이 나옴
            return
        m = v.model_
        if m.path != v.path:   # 아직 읽는 중
            self._deep_t.start(self.DEEP_MS)
            return
        ok = name_matcher(q)
        if any(ok(e) for e in m.all) or not any(e[1] for e in m.all):   # 맞는 것이 있음(형식 단추로 가려진 것 포함) / 하위 폴더 없음
            return
        self._deep_go(v, q, "자동")

    def _deep_go(self, v, q, why="Enter"):
        self._deep_t.stop()
        d = self._deep_of(v)
        src = d[0] if d else v.path
        v.deep = (src, q)
        log.info("필터칸 → 하위 폴더까지 찾기(%s) '%s' @ %s", why if not d else why + "·글자 바뀜", q, src)
        v.navigate(search_path(q, src), record=not d)

    def _deep_enter(self):
        """필터칸 Enter: 바로 하위 폴더까지. 이미 그 글자로 찾았으면 결과 목록으로 커서"""
        v, q = self.view(), self._filt_text()
        if not v or not q:
            return
        d = self._deep_of(v)
        if d and d[1] == q:
            v.view().setFocus()
            if v.model_.rows:
                v.view().setCurrentIndex(v.model_.index(0, 0))
        elif d or self._deep_ok(v):
            self._deep_go(v, q)
        elif v.locked:
            self.folder_search()

    def toggle_filter_hl(self):
        """0.9.162 빌드 9 토론 #22: 필터 방식 바꾸기 (모든 창·칸) → 지금 필터 글자를 새 방식으로 다시 걸기"""
        SETTINGS["filter_hl"] = not SETTINGS["filter_hl"]
        log.info("필터 방식 = %s", "강조" if SETTINGS["filter_hl"] else "맞는 것만 보기")
        for w in WINDOWS:
            for p in w.all_panes():
                p.btn_hl.setChecked(bool(SETTINGS["filter_hl"]))
                v = p.view()
                if v is not None and not p._deep_of(v) and (p.filt.text() or v.model_.filter or v.model_.hl):
                    v.set_filter(p.filt.text())
        self.filt.setFocus()

    def folder_search(self):
        """필터 글자로 지금 폴더 아래 전부를 바로 훑어 찾기 (색인 없이) → 새 탭"""
        q = self._filt_text()
        v = self.view()
        d = self._deep_of(v)
        self._deep_t.stop()
        if d and q:   # 0.9.189: 필터칸에서 이미 하위까지 찾는 중 → 같은 폴더에서 새 탭으로
            self.add_tab(search_path(q, d[0]))
            return
        if not q:
            self.focus_filter()
            self.stat.setText(T("필터칸에 찾을 글자를 쓰고 ⤵ (또는 Shift+Enter)"))
            return
        if not v or v.path == THIS_PC or is_search(v.path):
            self.stat.setText(T("⚠ 폴더 안에서만 쓸 수 있습니다 (내 PC·검색 결과 제외)"))
            return
        folder = v.path
        self.filt.blockSignals(True)
        self.filt.clear()
        self.filt.blockSignals(False)
        v.set_filter("")
        log.info("폴더 아래 찾기 '%s' @ %s", q, folder)
        self.add_tab(search_path(q, folder))

    def focus_filter(self):
        self.open_filter()

    def open_filter(self):
        self.btn_find.setVisible(False)
        self.filt.setVisible(True)
        self.btn_deep.setVisible(True)
        self.btn_hl.setVisible(True)
        self.filt.setFocus()
        self.filt.selectAll()

    def sync_filter_visibility(self):
        if self.filt.text():
            self.btn_find.setVisible(False)
            self.filt.setVisible(True)
            self.btn_deep.setVisible(True)
            self.btn_hl.setVisible(True)
        elif not self.filt.hasFocus():
            self.close_filter_if_empty()

    def close_filter_if_empty(self):
        """필터 글자가 없으면 접고 🔍 버튼만 (글자가 있으면 걸려 있다는 걸 보이게 열어 둠)"""
        if self.filt.text():
            return
        if self.btn_hl.underMouse():   # 강조 단추를 누르려고 필터칸을 떠난 것 → 접지 않음
            return
        self.filt.setVisible(False)
        self.btn_deep.setVisible(False)
        self.btn_hl.setVisible(False)
        self.btn_find.setVisible(True)

    # ---------------------------------------------------------- 탭줄 우클릭
    def _tab_menu(self, pos):
        i = self.bar.tabAt(pos)
        m = QtWidgets.QMenu(self)
        m.addAction(mlabel(T("새 탭"), "new_tab"), lambda: self.add_tab(new_tab_path(self.view().path if self.view() else THIS_PC)))
        if i >= 0:
            m.addAction(mlabel(T("탭 복제"), "dup_tab"), lambda: self.dup_tab(i))   # 0.9.152 빌드 3 토론 #19
            m.addAction(mlabel(T("이 탭 닫기"), "close_tab"), lambda: self.close_tab(i))

            def close_others():
                keep = self.bar.tabData(i)
                for j in reversed(range(self.bar.count())):
                    k = self.bar.tabData(j)
                    if k != keep and not self.pages[k].locked:   # 잠긴 탭은 남김 (v0.9.95)
                        self.close_tab(j)
            m.addAction(T("다른 탭 모두 닫기 (잠긴 탭은 남김)"), close_others)
            pg = self.pages.get(self.bar.tabData(i))
            if pg is not None:   # 탭 잠금 (v0.9.95) — 잠긴 탭에서 다른 폴더를 열면 새 탭으로
                a = m.addAction(mlabel(T("탭 잠금 (다른 폴더는 새 탭으로)"), "lock_tab"), lambda: self.toggle_lock(i))
                a.setCheckable(True)
                a.setChecked(pg.locked)
            if pg is not None:   # 탭 색 (v0.9.89 사용자 11/4)
                cm = m.addMenu(T("탭 색"))
                for k, lbl, strong in labels.TAB_COLORS:   # v0.9.90 13색 + 직접 고르기
                    a = cm.addAction(color_dot(strong), lbl, lambda k=k: self.set_tab_color(pg, k))
                    a.setCheckable(True)
                    a.setChecked(pg.tab_color == k)
                cm.addSeparator()
                own = pg.tab_color if pg.tab_color and pg.tab_color not in labels.TAB_HEX else ""
                a = cm.addAction(color_dot(own) if own else QtGui.QIcon(), T("다른 색 고르기…"),
                                 lambda: self.pick_tab_color(pg))
                a.setCheckable(True)
                a.setChecked(bool(own))
                cm.addAction(T("색 없음"), lambda: self.set_tab_color(pg, ""))
        main = main_of(self)
        if main is not None and i >= 0:
            m.addSeparator()
            tp = self.pages[self.bar.tabData(i)].path
            m.addAction(T("새 창으로 열기"), lambda: main.open_window(tp))
            a = m.addAction(T("윈도우 탐색기에서 열기"), lambda: open_in_explorer(tp))   # 0.9.128 이름 맞춤
            a.setEnabled(not is_search(tp))   # 검색 결과는 탐색기로 못 엶

            def add_fav(tp=tp):   # 0.9.175 빌드 2 (12/10 사용자 '탭에는 즐겨찾기 추가가 없네?')
                ok = FAV.add(tp)
                log.info("탭 우클릭 즐겨찾기 추가 %s → %s", tp, "추가" if ok else "이미 있음")
            a = m.addAction(mlabel(T("이 폴더를 ★4Dir 즐겨찾기에 추가"), "add_fav"), add_fav)
            a.setEnabled(tp != THIS_PC and not is_search(tp))
        if main is not None:
            m.addSeparator()
            rec = m.addMenu(T("최근 닫은 탭 (Ctrl+Shift+T)"))
            if not main.closed_tabs:
                a = rec.addAction(T("(없음)"))
                a.setEnabled(False)
            for k, (pidx, p) in enumerate(reversed(main.closed_tabs)):
                rec.addAction(f"{tab_title(p)}   —   {p}", lambda k=k: main.reopen_tab(len(main.closed_tabs) - 1 - k, self))
        m.exec(self.bar.mapToGlobal(pos))

    # ---------------------------------------------------------- 탭
    def pick_tab_color(self, pg):
        """탭 색 직접 고르기 (v0.9.90) — 윈도우 색 고르기 창, 고른 색은 '#rrggbb' 로 저장"""
        start = QtGui.QColor(labels.tab_hex(pg.tab_color) or "#3e63dd")
        c = QtWidgets.QColorDialog.getColor(start, self, T("탭 색"))
        if c.isValid():
            self.set_tab_color(pg, c.name())
        else:
            log.info("탭 색 직접 고르기 취소")

    def set_tab_color(self, pg, color):
        pg.tab_color = color or ""
        log.info("탭 색 pane=%d %s → %s", self.idx, pg.path, color or "없음")
        self.bar.update()
        self.changed.emit()

    def view(self):
        return self.stack.currentWidget()

    def views(self):
        return [self.pages[self.bar.tabData(i)] for i in range(self.bar.count())]

    def add_tab(self, path, activate=True, focus=False):
        v = Page(path, self.base_mode)
        v.apply_scroll_mode()   # 0.9.152 빌드 3
        key = id(v)
        self.pages[key] = v
        v.pathChanged.connect(lambda p, v=v: self._on_path(v, p))
        v.typesChanged.connect(lambda v=v: v is self.view() and self.refresh_chips(v))
        v.status.connect(lambda s, v=v: v is self.view() and (self.stat.setText(T("🔒 잠긴 탭이라 새 탭으로 열었습니다") + "  ·  " + s if v.from_locked else s),
                                                             self.stat.setToolTip(getattr(v, "status_tip", ""))))
        v.status.connect(lambda s, v=v: v is self.view() and self._poke_preview())   # 선택·폴더가 바뀌면 상태 글자가 바뀜 (v0.9.58)
        v.openInNewTab.connect(lambda p: self.add_tab(p, activate=False))
        v.openLocation.connect(self._open_location_tab)
        v.lockedNav.connect(lambda p, s, v=v: self._locked_open(v, p, s))
        v.lockChanged.connect(lambda v=v: (self._on_path(v, v.path), self.changed.emit()))
        hd = v.tree.header()   # 정렬·열 너비가 바뀌면 상태 저장 예약(2초 뒤 한 번)
        hd.sortIndicatorChanged.connect(lambda *_: self.changed.emit())
        hd.sortIndicatorChanged.connect(v._vm_sorted)   # 0.9.116 폴더마다 정렬 기억
        v.pane_ref = self
        hd.sectionResized.connect(lambda *_: self.changed.emit())
        self.stack.addWidget(v)
        i = self.bar.addTab(self.tab_text(v))   # 0.9.162 b2: 처음 이름도 오른쪽→왼쪽 묶음 ('_res' 가 'res_' 로 보이던 것)
        self.bar.setTabData(i, key)
        self.bar.setTabToolTip(i, disp_path(v.path))
        if activate or self.bar.count() == 1:
            self.bar.setCurrentIndex(i)
            self._on_tab_changed(i)
        if focus:   # + 버튼·Ctrl+T: 바로 새 탭 목록에서 방향키·Enter
            v.tree.setFocus(Qt.OtherFocusReason)
        log.info("탭 추가 pane=%d path=%s (탭 %d개)", self.idx, v.path, self.bar.count())
        self.changed.emit()
        return v

    @staticmethod
    def tab_text(v):
        return ("🔒 " if v.locked else "") + i18n.ltr(tab_title(v.path))   # 0.9.162 오른쪽→왼쪽 화면에서 이름 글자 순서 그대로

    def _locked_open(self, v, path, select=None):
        """잠긴 탭에서 다른 폴더로 가려 함 (v0.9.95) → 그 탭 바로 오른쪽에 새 탭으로 열고 그쪽으로"""
        i = next((k for k in range(self.bar.count()) if self.bar.tabData(k) == id(v)), -1)
        nv = self.add_tab(path, activate=True)
        nv.pending_select = select
        if 0 <= i < self.bar.count() - 2:
            self.bar.moveTab(self.bar.count() - 1, i + 1)
        nv.tree.setFocus(Qt.OtherFocusReason)
        nv.from_locked = True
        self.stat.setText(T("🔒 잠긴 탭이라 새 탭으로 열었습니다"))

    def dup_tab(self, i=None):
        """0.9.152 빌드 3 (토론 #19 'Duplicate Tab'): 탭 복제 — 바로 오른쪽에 같은 폴더 + 뒤로/앞으로 기록·정렬·열 너비·탭 색 (잠금은 안 따라감)"""
        i = self.bar.currentIndex() if i is None else i
        v = self.pages.get(self.bar.tabData(i))
        if v is None:
            return None
        nv = self.add_tab(v.path, activate=True)
        vs = dict(v.view_state())
        vs["locked"] = False
        nv.apply_view_state(vs)
        nv.back, nv.fwd = list(v.back), list(v.fwd)
        j = self.bar.count() - 1
        if i + 1 < j:
            self.bar.moveTab(j, i + 1)
        nv.tree.setFocus(Qt.OtherFocusReason)
        log.info("탭 복제 pane=%d %s → 자리 %d (기록 뒤 %d·앞 %d)", self.idx, v.path, i + 1, len(nv.back), len(nv.fwd))
        self.changed.emit()
        return nv

    def toggle_lock(self, i=None):
        i = self.bar.currentIndex() if i is None else i
        v = self.pages.get(self.bar.tabData(i))
        if v is not None:
            v.set_locked(not v.locked)

    def _open_location_tab(self, folder, name):
        """Ctrl+Enter 로 파일의 폴더 위치를 새 탭으로 (v0.9.94) — 그 탭으로 가서 파일 고름"""
        v = self.add_tab(folder, activate=True)
        v.pending_select = name or None

    def tab_drag(self, key, press):
        """탭을 마우스에 붙여 끌기. 놓은 곳(커서 위치)으로 판단: 다른 칸 → 그 칸으로 옮김, 4Dir 창 밖 → 새 창"""
        if key not in self.pages:
            return
        i = next((k for k in range(self.bar.count()) if self.bar.tabData(k) == key), -1)
        if i < 0:
            return
        # QTabBar 자체 '순서 바꾸기 끌기'를 끝냄 (안 하면 탭이 떠 있는 채로 남음)
        gp = self.bar.mapToGlobal(press)
        QtWidgets.QApplication.sendEvent(self.bar, QtGui.QMouseEvent(
            QtCore.QEvent.MouseButtonRelease, QtCore.QPointF(press), QtCore.QPointF(gp), Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        i = next((k for k in range(self.bar.count()) if self.bar.tabData(k) == key), i)
        pm = self._tab_image(i)
        img = QtGui.QPixmap(pm.size())
        img.setDevicePixelRatio(pm.devicePixelRatio())
        img.fill(Qt.transparent)
        p = QtGui.QPainter(img)
        p.setOpacity(0.85)
        p.drawPixmap(0, 0, pm)
        p.end()
        md = QtCore.QMimeData()
        md.setData(TAB_MIME, str(key).encode())
        drag = QtGui.QDrag(self.bar)
        drag.setMimeData(md)
        drag.setPixmap(img)
        drag.setHotSpot(QtCore.QPoint(min(30, img.width() // 2), img.height() // 2))
        log.info("탭 끌기 시작 pane=%d %s", self.idx, self.pages[key].path)
        tm = QtCore.QTimer()
        tm.setInterval(40)   # 끄는 동안만 (끝나면 멈춤) — 커서 옆 안내
        tm.timeout.connect(lambda: self._tab_drag_hint(key))
        tm.start()
        try:
            drag.exec(Qt.MoveAction)
        finally:
            tm.stop()
            drop_hint(None)
        self.finish_tab_drop(key, QtGui.QCursor.pos())

    def _tab_image(self, i):
        """끌 때 마우스에 붙는 탭 그림. 탭줄을 그대로 찍으면 QTabBar 가 옮기던 탭이 비켜 그려져 왼쪽 빈칸·잘림(10/6 사용자 보고)
        → 같은 모양 탭줄을 따로 하나 만들어 그 탭만 그림"""
        tmp = PaneTabBar(self.tabrow)   # 같은 부모 = 같은 스타일 (닫기 단추 위치도 같게)
        tmp.setDrawBase(False)
        tmp.setExpanding(False)   # 진짜 탭줄과 같게 (안 하면 탭 옆에 빈 회색 칸이 붙음 — 실측 100px vs 80px)
        tmp.setTabsClosable(self.bar.tabsClosable())
        tmp.setFont(self.bar.font())
        tmp.addTab(self.bar.tabIcon(i), self.bar.tabText(i))
        tmp.setCurrentIndex(0)
        tmp.resize(tmp.sizeHint())
        pm = tmp.grab(tmp.tabRect(0))
        tmp.deleteLater()
        return pm

    def _tab_target(self, gpos):
        """('pane', 칸, 탭줄 끼울 자리) | ('new', None, None) 4Dir 창 밖 | ('none', ...) 4Dir 창 안의 다른 곳·같은 칸"""
        w = QtWidgets.QApplication.widgetAt(gpos)
        if w is DROP_HINT:
            w = None
        x = w
        while x is not None and not isinstance(x, Pane):
            x = x.parentWidget()
        if x is not None and isinstance(x.window(), Main):
            if x is self:
                return ("none", None, None)
            at = x.bar.tabAt(x.bar.mapFromGlobal(gpos))
            return ("pane", x, at)
        if w is not None and isinstance(w.window(), Main):
            return ("none", None, None)
        if any(m.isVisible() and m.frameGeometry().contains(gpos) for m in WINDOWS):
            return ("none", None, None)
        return ("new", None, None)

    def _tab_drag_hint(self, key):
        gp = QtGui.QCursor.pos()
        kind, tgt, _ = self._tab_target(gp)
        if kind == "new":
            drop_hint(T("＋ 새 창으로 열기"), gp)
        elif kind == "pane":
            main = main_of(tgt)
            same = main is main_of(self)
            drop_hint((T("→ 칸 {0} 에 탭 추가").format(tgt.idx + 1) if same else T("→ 다른 창의 칸 {0} 에 탭 추가").format(tgt.idx + 1)), gp)
        else:
            drop_hint(None)

    def finish_tab_drop(self, key, gpos):
        kind, tgt, at = self._tab_target(gpos)
        v = self.pages.get(key)
        if v is None:
            return
        log.info("탭 놓기 pane=%d %s → %s", self.idx, v.path, kind if kind != "pane" else f"칸 {tgt.idx}")
        if kind == "new":
            return self.tear_off(key, gpos)
        if kind != "pane":
            return
        nv = tgt.add_tab(v.path, activate=True)
        nv.tab_color = v.tab_color   # 탭 색도 따라감 (v0.9.89)
        nv.set_locked(v.locked)      # 잠금도 (v0.9.95)
        if 0 <= at < tgt.bar.count() - 1:
            tgt.bar.moveTab(tgt.bar.count() - 1, at)
        main = main_of(tgt)
        if main is not None:
            main.active_pane = tgt
            main._paint_active()
            main.activateWindow()
        nv.view().setFocus()
        for i in range(self.bar.count()):
            if self.bar.tabData(i) == key and self.bar.count() > 1:   # 칸의 마지막 탭이면 남김
                self.close_tab(i)
                break
        tgt.changed.emit()
        return nv

    def tear_off(self, key, gpos):
        """탭을 창 밖에 놓음 → 그 폴더로 새 창(놓은 자리), 원래 탭은 닫음(칸의 마지막 탭이면 남김)"""
        main = main_of(self)
        v = self.pages.get(key)
        if main is None or v is None:
            return
        log.info("탭 끌어내기 → 새 창 pane=%d %s at %s", self.idx, v.path, gpos.toTuple())
        w = main.open_window(v.path)
        w.move(gpos.x() - 60, gpos.y() - 15)
        if v.tab_color and w.pane().view() is not None:
            w.pane().view().tab_color = v.tab_color
        if v.locked and w.pane().view() is not None:
            w.pane().view().set_locked(True)
        for i in range(self.bar.count()):
            if self.bar.tabData(i) == key and self.bar.count() > 1:
                self.close_tab(i)
                break
        return w

    def update_tabrow(self):
        """탭이 하나뿐이면 탭줄 숨김 (옵션, v0.9.75). 새 탭은 Ctrl+T · 가운데 클릭 · 우클릭 '새 탭에서 열기'"""
        show = not (SETTINGS["hide_single_tab"] and self.bar.count() <= 1)
        if self.tabrow.isVisibleTo(self) != show:
            self.tabrow.setVisible(show)

    def close_tab(self, i):
        if self.bar.count() <= 1:
            return  # 칸마다 최소 1개
        key = self.bar.tabData(i)
        v = self.pages.pop(key)
        v.set_active(False)
        v.cancel_jobs()   # 진행 중인 폴더 아래 찾기 멈춤
        self.bar.removeTab(i)
        self.stack.removeWidget(v)
        log.info("탭 닫기 pane=%d path=%s", self.idx, v.path)
        main = main_of(self)
        if main is not None:
            main.closed_tabs.append((self.idx, v.path))   # Ctrl+Shift+T 로 다시 열기
            del main.closed_tabs[:-20]
            TAB_CLOSED_AT[0] = time.time()
        v.deleteLater()
        self._on_tab_changed(self.bar.currentIndex())
        self.changed.emit()

    def close_all(self):
        for v in self.views():
            v.set_active(False)
            self.stack.removeWidget(v)
            v.deleteLater()
        self.pages.clear()
        self._prev = None
        while self.bar.count():
            self.bar.removeTab(0)

    def _on_path(self, v, p):
        if v is self.view():
            QtCore.QTimer.singleShot(0, lambda p=p: getattr(self.window(), "folder_memo_check", lambda _p: None)(p))
        for i in range(self.bar.count()):
            if self.bar.tabData(i) == id(v):
                self.bar.setTabText(i, self.tab_text(v))
                self.bar.setTabToolTip(i, disp_path(p))
                self.bar.updateGeometry()
        if v is self.view():
            self.addr.setText(disp_path(p))
            self.crumbs.set_path(p)
            self.sync_sidebar()
            d = self._deep_of(v)
            if d:   # 0.9.189 필터칸에서 시작한 찾기: 글자·커서 그대로 (뒤로·앞으로로 돌아온 때만 글자를 다시 넣음)
                if not self._filt_text():
                    self.filt.blockSignals(True)
                    self.filt.setText(d[1])
                    self.filt.blockSignals(False)
                self.sync_filter_visibility()
                self.changed.emit()
                return
            self._deep_t.stop()
            if self.filt.text():
                self.filt.blockSignals(True)
                self.filt.clear()   # 다른 폴더로 가면 필터 해제 (Page.navigate 도 비움)
                self.filt.blockSignals(False)
            if not self._keep_filt:
                self.close_filter_if_empty()   # 폴더를 옮기면 필터칸에 커서가 있어도 접음
        self.changed.emit()

    def _focus_current(self):
        v = self.view()
        if v is not None:
            v.view().setFocus(Qt.MouseFocusReason)

    def _on_tab_changed(self, i):
        # 탭 추가·닫기·바꾸기 뒤 탭줄 크기 다시 계산 — 안 하면 가끔 탭줄 높이가 0으로 남아 탭이 사라짐
        # (10/6 사용자 보고, 저장 상태로 열 때 재현: 탭 2개+두 번째가 현재 탭인 칸, updateGeometry 로 23px 복구 실측)
        self.bar.updateGeometry()
        if i < 0 or self.bar.tabData(i) not in self.pages:
            return
        v = self.pages[self.bar.tabData(i)]
        if self._prev is not None and self._prev is not v:
            try:
                self._prev.set_active(False)
            except RuntimeError:
                pass
        self.stack.setCurrentWidget(v)
        self._prev = v
        self.refresh_chips(v)
        self.addr.setText(disp_path(v.path))
        self.crumbs.set_path(v.path)
        self.sync_sidebar()
        self.filt.blockSignals(True)
        self._deep_t.stop()
        d = self._deep_of(v)
        self.filt.setText(d[1] if d else v.model_.filter)   # 탭마다 자기 필터
        self.filt.blockSignals(False)
        self.sync_filter_visibility()
        v.set_active(self.shown)
        v._emit_status()
        self.changed.emit()

    def set_shown(self, on):
        self.shown = on
        if self.view():
            self.view().set_active(on)

    def addr_candidates(self, t):
        """주소줄 글자 → 후보 폴더 목록 (0.9.116). 경로 모양이면 그 폴더의 하위 폴더, 아니면 자주 간 폴더"""
        t = t.strip().strip('"')
        if len(t) < 2:
            return []
        if ":" in t[:3] or t.startswith("\\\\") or t.startswith("%"):
            t2 = os.path.expandvars(t)
            if t2.startswith("\\\\") and t2.count("\\") < 4:   # 네트워크 서버 이름만 친 것 → 훑지 않음 (느림)
                return []
            parent, pre = (t2, "") if t2.endswith(("\\", "/")) else os.path.split(t2)
            if not parent or not isdir_quick(parent):
                return []
            out = []
            try:
                with os.scandir(parent) as it:
                    for e in it:
                        if len(out) >= 40:
                            break
                        if e.name.lower().startswith(pre.lower()) and e.is_dir() and (OPTS["show_hidden"] or not e.name.startswith(".")):
                            out.append(os.path.join(parent, e.name))
            except OSError as ex:
                log.info("주소 후보: 폴더 못 읽음 %s (%s)", parent, ex)
            return sorted(out, key=lambda p: shellops.natural_key(os.path.basename(p)))
        return FRECENT.match(t)

    def _addr_suggest(self, t):
        c = self.addr_candidates(t)
        self._addr_model.setStringList(c)
        if c:
            self._addr_comp.complete()
        else:
            self._addr_comp.popup().hide()

    def _addr_pick(self, p):
        self.addr.setText(p)
        log.info("주소 후보 고름 %s", p)
        self._addr_go()

    def _addr_go(self):
        t = os.path.expandvars(self.addr.text().strip().strip('"'))
        v = self.view()
        if not v:
            return
        if (devices.is_dev(v.path) or archives.is_arc(v.path)) and t == disp_path(v.path):   # 휴대폰·압축: 주소줄 글자는 보여 주기용 → 그대로면 새로 고침
            v.reload("addr")
            self._crumb_back()
            return
        cmd = t.lower()
        if cmd.endswith(".exe"):
            cmd = cmd[:-4]
        if cmd in ("cmd", "powershell", "pwsh") and not os.path.exists(t):   # 탐색기처럼 주소창에 cmd → 지금 폴더에서 (v0.9.70)
            here = v.path if os.path.isdir(v.path) else os.path.expanduser("~")
            shellops.open_console(cmd, here)
            self.addr.setText(disp_path(v.path))
            self._crumb_back()
            return
        if not t or t in (THIS_PC, T(THIS_PC)):
            v.navigate(THIS_PC)
        elif t.lower() in ("홈", "home", T("홈").lower()):   # 0.9.134
            v.navigate(HOME)
        elif os.path.isfile(t):
            v.navigate(os.path.dirname(t), select=os.path.basename(t))
        else:
            v.navigate(t)
        self._crumb_back()
        v.view().setFocus()

    def go(self, path, new_tab=False):
        if new_tab:
            self.add_tab(path)
        elif self.view():
            self.view().navigate(path)
            self.view().view().setFocus()

    def _place_plus(self):
        n = self.bar.count()
        if not n:
            return
        r = self.bar.tabRect(n - 1)
        if r.isNull():   # 0.9.127: 마지막 탭이 넘겨서 안 보이는 줄이면 + 는 보이는 맨 아래 줄 오른쪽 끝에
            rh = getattr(self.bar, "_rh", 26)
            r = QtCore.QRect(self.bar.width(), max(0, self.bar.height() - rh), 0, rh)
        x = self.bar.mapTo(self.tabrow, r.topRight()).x() + 3
        x = min(x, self.tabrow.width() - self.plus.width() - 2)
        y = self.bar.mapTo(self.tabrow, r.topLeft()).y() + (r.height() - self.plus.height()) // 2
        self.plus.move(x, max(y, 0))
        self.plus.raise_()

    def eventFilter(self, obj, ev):
        if not (hasattr(self, "filt") and hasattr(self, "bar") and hasattr(self, "tabrow")):   # 만드는 중에 불린 이벤트
            return super().eventFilter(obj, ev)
        if (obj is self.filt and ev.type() == QtCore.QEvent.KeyPress and ev.key() in (Qt.Key_Return, Qt.Key_Enter)
                and ev.modifiers() & Qt.ShiftModifier):
            self.folder_search()
            return True
        if obj is self.filt and ev.type() == QtCore.QEvent.KeyPress and ev.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._deep_enter()
            return True
        if obj is self.filt and ev.type() == QtCore.QEvent.InputMethod:   # 한글 조합: 글자가 아직 안 들어와도 멈추면 그 글자까지 넣어 찾음
            self._pre = ev.preeditString()
            if self._deep_ok(self.view()) or self._deep_of(self.view()):
                self._deep_t.start(self.DEEP_MS)
        if obj is self.filt and ev.type() == QtCore.QEvent.KeyPress and ev.key() == Qt.Key_Escape:
            self.filt.clear()
            self.close_filter_if_empty()
            if self.view():
                self.view().view().setFocus()
            return True
        if obj is self.filt and ev.type() == QtCore.QEvent.FocusOut:
            # ⤵ 버튼을 누르러 가는 중이면 닫지 않음 (글자가 없으면 ⤵ 도 할 일이 없으니 그냥 닫힘)
            QtCore.QTimer.singleShot(0, self.close_filter_if_empty)
        if obj is self.addr:
            # 처음 클릭 = 경로 전체 선택 (탐색기와 같음). 이미 입력 중이면 보통 클릭(커서 위치 이동).
            # Qt 는 누름 이벤트 전에 포커스부터 줌(실측) → '클릭으로 포커스가 들어옴'을 표시해 두고 바로 다음 누름에서 전체 선택
            if ev.type() == QtCore.QEvent.FocusIn and ev.reason() == Qt.MouseFocusReason:
                self._addr_first_click = True
            elif ev.type() == QtCore.QEvent.MouseButtonPress and getattr(self, "_addr_first_click", False):
                self._addr_first_click = False
                if ev.button() == Qt.LeftButton:
                    self.addr.selectAll()
                    return True
            elif ev.type() == QtCore.QEvent.FocusOut:
                self._addr_first_click = False
            if ev.type() == QtCore.QEvent.KeyPress and ev.key() == Qt.Key_Escape:
                self.addr.setText(disp_path(self.view().path) if self.view() else "")
                self._crumb_back()
                if self.view():
                    self.view().view().setFocus()
                return True
            if ev.type() == QtCore.QEvent.FocusOut:
                QtCore.QTimer.singleShot(0, self._crumb_back)
        # 탭 추가·닫기·이동·글자 변경·크기 변경 모두 탭줄 다시 그리기로 이어짐 → 그때 + 위치 맞춤(같은 위치면 아무 일 없음)
        if obj is self.bar and ev.type() == QtCore.QEvent.Paint:
            self._place_plus()
        # 탭 끌기 (윈도우 탐색기처럼): 탭줄 안 좌우 = 순서 바꾸기(QTabBar), 위아래로 벗어나면 탭이 마우스에 붙어 다님
        #   → 다른 칸에 놓기 = 그 칸에 탭 추가 / 4Dir 창 밖에 놓기 = 새 창 / 커서 옆에 어떻게 될지 안내
        if obj is self.bar and ev.type() == QtCore.QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            i = self.bar.tabAt(ev.position().toPoint())
            self._tear = (self.bar.tabData(i), ev.position().toPoint()) if i >= 0 else None
        elif obj is self.bar and ev.type() == QtCore.QEvent.MouseMove and getattr(self, "_tear", None) and ev.buttons() & Qt.LeftButton:
            # 탭줄을 위아래로 벗어나거나, 좌우로 탭줄 끝을 넘어가면(다른 창·화면 밖으로 바로 끌 때) 탭이 떨어짐 (10/6 사용자: 탭줄 높이로 옆 창에 끌면 순서만 바뀜)
            pt = ev.position().toPoint()
            if not self.bar.rect().adjusted(-TAB_DETACH, -TAB_DETACH, TAB_DETACH, TAB_DETACH).contains(pt):
                key, press = self._tear
                self._tear = None
                QtCore.QTimer.singleShot(0, lambda k=key, p=press: self.tab_drag(k, p))
                return True
        elif obj is self.bar and ev.type() == QtCore.QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton:
            self._tear = None
        if obj is self.bar and ev.type() == QtCore.QEvent.MouseButtonRelease and ev.button() == Qt.MiddleButton:
            i = self.bar.tabAt(ev.position().toPoint())
            if i >= 0:
                self.close_tab(i)
                return True
        if ev.type() == QtCore.QEvent.MouseButtonDblClick and (obj is self.tabrow or (obj is self.bar and self.bar.tabAt(ev.position().toPoint()) < 0)):
            self.add_tab(new_tab_path(self.view().path if self.view() else THIS_PC))
            return True
        if ev.type() == QtCore.QEvent.MouseButtonDblClick and obj is self.bar and ev.button() == Qt.LeftButton:   # 0.9.112 빌드 4: 탭 두 번 누르기 = 닫기 (사용자 11/6)
            i = self.bar.tabAt(ev.position().toPoint())
            if i >= 0:
                log.info("탭 두 번 누름 → 닫기 pane=%d tab=%d", self.idx, i)
                self.close_tab(i)
                return True
        return super().eventFilter(obj, ev)

    # ---------------------------------------------------------- 보기
    @property
    def mode(self):
        """지금 탭이 실제로 보이는 보기 (메뉴 체크·Ctrl+휠 순서). 칸 기본은 base_mode (0.9.116)"""
        v = self.view() if hasattr(self, "stack") else None
        return v.mode if v is not None else self.base_mode

    @mode.setter
    def mode(self, m):
        self.base_mode = m

    def set_mode(self, mode):
        if SETTINGS["view_all"]:   # 0.9.126 모든 칸·폴더 같게: 열린 모든 창·칸·탭을 같은 보기로
            n = 0
            for w in WINDOWS or [main_of(self)]:
                if w is None:
                    continue
                for p in w.panes:
                    p.base_mode = mode
                    for v in p.views():
                        v.set_mode(mode)
                        n += 1
                    p.changed.emit()
            log.info("보기 방식 %s (모든 칸·탭 %d개)", mode, n)
            return
        cur = self.view()
        if cur is not None and cur._vm_ok():   # 0.9.116 폴더마다 보기 기억: 그 폴더만 바꾸고 기억 (칸 기본은 그대로)
            VIEWMEM.remember(cur.path, mode=mode)
            cur.set_mode(mode)
            log.info("보기 방식 pane=%d %s (이 폴더만: %s)", self.idx, mode, cur.path)
            self.changed.emit()
            return
        self.base_mode = mode
        for v in self.views():
            v.set_mode(mode)
        log.info("보기 방식 pane=%d %s", self.idx, mode)
        self.changed.emit()

    def _poke_preview(self):
        m = main_of(self)
        if m is not None and getattr(m, "preview", None) is not None and m.active_pane is self:
            m.preview.schedule(m)

    def show_preview_slot(self, widget):
        """0.9.153 토론 #17: widget(미리보기)을 이 칸 자리에 — None 이면 원래 파일 목록으로"""
        lay = self.layout()
        if widget is not None:
            if not self.is_preview_slot:
                self._slot_hidden = []
                for i in range(lay.count()):
                    w = lay.itemAt(i).widget()
                    if w is not None and w is not self.prev_slot and not w.isHidden():
                        w.setVisible(False)
                        self._slot_hidden.append(w)
            if widget.parent() is not self.prev_slot:
                self.prev_slot.layout().addWidget(widget, 1)
                widget.show()
            self.prev_slot.setVisible(True)
            self.is_preview_slot = True
            log.info("칸 %d = 미리보기", self.idx)
        elif self.is_preview_slot:
            self.prev_slot.setVisible(False)
            for w in self._slot_hidden:
                w.setVisible(True)
            self._slot_hidden = []
            self.is_preview_slot = False
            log.info("칸 %d = 파일 목록으로", self.idx)

    def fill_view_menu(self, m):
        m.clear()
        mw = main_of(self)   # 0.9.153 토론 #17
        if mw is not None and len([p for p in mw.panes if not p.isHidden()]) > 1:
            a = m.addAction(T("이 칸을 미리보기로 (다른 칸에서 고른 파일)"), lambda: mw.set_preview_slot(self))
            m.addSeparator()
        g = QtGui.QActionGroup(m)
        for k, lbl, _ in VIEW_MODES:
            a = m.addAction(lbl, lambda k=k: self.set_mode(k))
            a.setCheckable(True)
            a.setChecked(self.mode == k)
            g.addAction(a)
        # 0.9.126 사용자 '폴더마다 보기 기억 관련된 게 보기 메뉴에도': 보기 방식 범위 셋 중 하나
        sc = m.addMenu(T("보기 방식 범위"))
        g3 = QtGui.QActionGroup(sc)
        cur = view_scope()
        for key, lbl in (("folder", T("폴더마다 기억")), ("pane", T("칸마다 따로")), ("all", T("모든 칸·폴더 같게"))):
            a = sc.addAction(lbl, lambda key=key: set_view_scope(key, main_of(self)))
            a.setCheckable(True)
            a.setChecked(cur == key)
            g3.addAction(a)
        m.addSeparator()
        self.fill_sort_menu(m.addMenu(T("정렬 기준")))
        show = m.addMenu(T("표시"))
        main = main_of(self)
        if SETTINGS["side_shared"]:   # v0.9.100 공용 탐색 창을 쓰는 중 → v0.9.101 여기서는 숨기기/보이기
            a = show.addAction(T("공용 탐색 창 (창 왼쪽)"), lambda: main.toggle_shared_visible() if main is not None else None)
            a.setCheckable(True)
            a.setChecked(not SETTINGS["side_shared_hidden"])
        else:
            a = show.addAction(T("탐색 창"), lambda: self.toggle_sidebar())
            a.setCheckable(True)
            a.setChecked(bool(getattr(self, "side_on", False)))
        # v0.9.104: 자주 켜고 끄는 것만 (경로 버튼·날짜 정렬 폴더 위로·SVN·그림 미리보기·버전 관리 표시는 설정 창)
        for key, lbl in (("checkboxes", T("항목 확인란")), ("show_ext", T("파일 확장명")), ("show_hidden", T("숨긴 항목")),
                         ("date_groups", T("날짜별로 묶기 (오늘·어제·이번 주…)")), ("type_groups", T("형식별로 묶기 (폴더·JPG·PNG…)")),
                         ("type_chips", T("형식 단추 줄 ([전체][JPG][PSD]…)"))):
            a = show.addAction(lbl, lambda key=key: main.toggle_opt(key) if main is not None else None)
            a.setCheckable(True)
            a.setChecked(OPTS[key])
        set_menu_tips(m)

        # v0.9.103: '탭이 하나면 탭 줄 숨기기' 등 동작 설정은 메뉴줄 '설정'으로 옮김 (사용자 11/5)

    def fill_sort_menu(self, m):
        m.clear()
        v = self.view()
        cur = v.model_.sort_col if v else 0
        order = v.model_.sort_order if v else Qt.AscendingOrder
        g = QtGui.QActionGroup(m)
        for c, lbl in SORT_COLS:
            a = m.addAction(lbl, lambda c=c: v and v.set_sort(c, v.model_.sort_order))
            a.setCheckable(True)
            a.setChecked(c == cur)
            g.addAction(a)
        m.addSeparator()
        g2 = QtGui.QActionGroup(m)
        for o, lbl in ((Qt.AscendingOrder, T("오름차순")), (Qt.DescendingOrder, T("내림차순"))):
            a = m.addAction(lbl, lambda o=o: v and v.set_sort(v.model_.sort_col, o))
            a.setCheckable(True)
            a.setChecked(o == order)
            g2.addAction(a)

    # ---------------------------------------------------------- 사이드바
    def sync_sidebar(self):
        """왼쪽 탐색 창을 지금 폴더까지 펼치고 선택 (탐색기의 '현재 폴더까지 확장'과 같음, 10/2 사용자 요청)"""
        if self.side is not None and self.side_host.isVisible() and self.view() is not None:
            self.side.reveal(self.view().path)
        main = main_of(self)
        if main is not None and getattr(main, "active_pane", None) is self:   # v0.9.100 공용 탐색 창은 대상 칸 폴더를 따라감
            main.sync_shared_side()

    def set_sidebar(self, on, save=True):
        """칸별 탐색 창 (v0.9.100: side_on = 사용자 설정, 공용 탐색 창이 켜져 있으면 설정은 남기고 화면만 숨김)"""
        self.side_on = bool(on)
        shared = bool(SETTINGS["side_shared"])
        on = self.side_on and not shared
        if on and self.side is None:
            self.side = Sidebar()
            self.side.go.connect(lambda p: self.go(p))
            self.side.goNewTab.connect(lambda p: self.go(p, new_tab=True))
            self.side_host.layout().addWidget(SidePinBar(lambda: main_of(self)))   # 0.9.124 폴더 고정
            self.side_host.layout().addWidget(self.side)
        if not on and self.side_host.isVisibleTo(self) and self.body.sizes()[0] >= 60:   # 이슈 #5: 숨기기 전 폭 기억 (공용 모드로 바꿀 때 등)
            self._side_w = self.body.sizes()[0]
        self.side_host.setVisible(on)
        if on and self.body.sizes()[0] < 60:
            total = sum(self.body.sizes()) or 800
            w = int(getattr(self, "_side_w", 0) or 200)
            self.body.setSizes([w, max(total - w, 200)])
        # v0.9.101: 공용 모드에서도 ☰ 보임 → 누르면 공용 탐색 창 숨기기/보이기 (체크 = 공용 창 보임)
        self.btn_side.setChecked(on if not shared else not SETTINGS["side_shared_hidden"])
        self.btn_side.setToolTip(T("공용 탐색 창 보이기/숨기기") if shared else T("탐색 창 보이기/숨기기"))
        if on:
            self.sync_sidebar()
        if save:
            log.info("탐색 창 pane=%d %s", self.idx, on)
            self.changed.emit()

    def _body_sizes(self):
        """저장용 탐색 창·목록 폭 — 숨겨져 0 이면 숨기기 전 폭으로 (이슈 #5)"""
        s = self.body.sizes()
        if s and s[0] < 60 and getattr(self, "_side_w", 0) and len(s) > 1:
            return [self._side_w, max(sum(s) - self._side_w, 200)]
        return s

    def toggle_sidebar(self):
        main = main_of(self)
        if SETTINGS["side_shared"] and main is not None:   # v0.9.101 공용 모드면 공용 탐색 창을 숨기기/보이기
            main.toggle_shared_visible()
            return
        self.set_sidebar(not getattr(self, "side_on", False))

    def state(self):
        return {"tabs": [v.path for v in self.views()], "current": self.bar.currentIndex(), "mode": self.base_mode,
                "sidebar": bool(getattr(self, "side_on", False)), "body": self._body_sizes(),
                "views": [v.view_state() for v in self.views()]}   # 탭별 정렬·열 너비 (v0.7.1)


# ================================================================ 즐겨찾기 패널 (여러 줄 줄바꿈, 접기/펼치기 — 칸을 아래로 밀어내므로 겹치지 않음)
FAV_MIME = "application/x-qe-fav"
TAB_MIME = "application/x-4dir-tab"
TAB_DETACH = 25   # 탭을 탭줄 위아래로 이만큼(px) 벗어나게 끌면 탭이 떨어져 마우스에 붙음


class FavPanel(QtWidgets.QFrame):
    """상단 즐겨찾기 바. 버튼 = 낱개 즐겨찾기 또는 묶음(눌러서 목록). 버튼마다 favStart/favEnd = FAV.items 구간"""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setObjectName("favPanel")
        self.setAcceptDrops(True)
        self._press = None
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 4, 2)
        lay.setSpacing(4)
        # v0.9.102 사용자 11/5: 메뉴줄 '즐겨찾기'는 빼고 이 글자를 누르면 즐겨찾기 메뉴
        lbl = QtWidgets.QToolButton()
        lbl.setText(T("즐겨찾기"))   # 화살표는 메뉴 버튼이 붙여 줌(위 메뉴줄과 같은 모양)
        lbl.setToolTip(T("즐겨찾기 메뉴 (추가·정리·윈도우 탐색기에서 가져오기)"))
        lbl.setAutoRaise(True)
        lbl.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        lbl.setCursor(Qt.PointingHandCursor)
        fm = QtWidgets.QMenu(lbl)
        fm.aboutToShow.connect(lambda: (fm.clear(), self.main._fill_fav_menu(fm)))
        lbl.setMenu(fm)
        self.lbl = lbl
        lbl.setObjectName("favLabel")
        lbl.setFixedHeight(25)   # 버튼 한 줄 높이와 맞춤
        lbl.setContextMenuPolicy(Qt.CustomContextMenu)
        lbl.customContextMenuRequested.connect(lambda _p: self._bar_menu(QtGui.QCursor.pos()))
        lay.addWidget(lbl, 0, Qt.AlignTop)
        self.box = QtWidgets.QWidget()
        self.box.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)   # 창 가로 축소를 막지 않게
        self.box.setContextMenuPolicy(Qt.CustomContextMenu)
        self.box.customContextMenuRequested.connect(lambda _p: self._bar_menu(QtGui.QCursor.pos()))
        self.flow = ui_parts.FlowLayout(self.box, spacing=2)
        lay.addWidget(self.box, 1)
        self.btn_fold = QtWidgets.QToolButton()
        self.btn_fold.setAutoRaise(True)
        self.btn_fold.clicked.connect(self.toggle)
        lay.insertWidget(0, self.btn_fold, 0, Qt.AlignTop)   # v0.9.105 사용자 11/5: 메뉴줄 ▲ 처럼 왼쪽 끝
        self.buttons = []
        self.svn = {}   # 즐겨찾기 경로 → SVN 상태 (FavSvnJob)
        self._svn_sig = FavSvnSig(self)
        self._svn_sig.done.connect(self._svn_apply)
        folder_idx_sig().done.connect(self._on_folder_icons)   # 0.9.135 빌드 2 특수 폴더 아이콘 받음 → 다시 그림 (메서드로 — 창 닫히면 자동으로 끊김)
        self._svn_timer = QtCore.QTimer(self)
        self._svn_timer.setSingleShot(True)
        self._svn_timer.setInterval(400)   # 실시간 변경이 몰려도 한 번만
        self._svn_timer.timeout.connect(self._svn_start)
        SVN_SIG.changed.connect(self._svn_changed)
        FAV.listeners.append(self.rebuild)
        ficon_service().ready.connect(self._ficon)   # 0.9.114 파일 즐겨찾기 아이콘
        self.rebuild()
        self.set_expanded(SETTINGS["fav_expanded"], save=False)

    def fav_buttons(self):
        return [b for b in self.buttons if b.property("favStart") is not None]

    def rebuild(self):
        try:
            for b in self.buttons:
                self.flow.removeWidget(b)
                b.hide()          # deleteLater 는 나중에 지워져 그 사이 새 버튼과 겹쳐 보임(첫 즐겨찾기 추가 때 안내 글자 겹침 실측)
                b.deleteLater()
        except RuntimeError as ex:
            log.warning("즐겨찾기 줄 다시 그리기 중단 (버튼 %d개): %s", len(self.buttons), ex)   # 0.9.179 빌드 3 진단
            return
        self.buttons = []
        for start, end, group in FAV.entries():
            b = QtWidgets.QToolButton(self.box)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setAutoRaise(True)
            b.setProperty("favStart", start)
            b.setProperty("favEnd", end)
            if group:
                b.setIcon(favorg.group_icon(16))
                b.setText(f"{group} ▾")
                b.setProperty("favGroup", group)
                b.setToolTip(T('묶음 {0} ({1}개)\n클릭: 목록 · 끌어서 순서 변경 · 우클릭: 즐겨찾기 정리').format(group, end - start))
                b.clicked.connect(lambda _=False, b=b: self._group_popup(b))
            else:
                d = FAV.items[start]
                b.setIcon(self._fav_icon(fav_icon(d), self.svn.get(d["path"])))
                b.setText(i18n.ltr(fav_text(d)))   # 0.9.130 꾸미기 · 0.9.162 오른쪽→왼쪽 화면 글자 순서 묶음
                b.setProperty("favIndex", start)
                fg, bg = fav_colors(d)
                if fg or d.get("bold"):
                    css = "QToolButton { border-radius:4px; padding:1px 5px; border:1px solid transparent;"
                    if fg:
                        css += f" color:{fg}; background:{bg};"
                    if d.get("bold"):
                        css += " font-weight:bold;"
                    css += " }"
                    if fg:
                        css += f" QToolButton:hover {{ border:1px solid {labels.tab_hex(d['color'])}; }}"
                    b.setStyleSheet(css)
                if d.get("file"):   # 0.9.114 이슈 #8
                    b.setToolTip(T('{0}\n클릭: 연결 프로그램으로 열기 · 끌어서 순서 변경 · 우클릭: 이름/삭제').format(d['path']))
                else:
                    b.setToolTip(T('{0}\n클릭: 선택된 칸에서 열기 · Ctrl+클릭: 새 탭 · 끌어서 순서 변경 · 우클릭: 이름/삭제').format(d['path']))
                b.clicked.connect(lambda _=False, p=d["path"]: self.main.open_fav(p))
            b.installEventFilter(self)
            self.flow.addWidget(b)
            self.buttons.append(b)
        if not FAV.items:
            b = QtWidgets.QLabel(T("  폴더·파일을 여기로 끌어다 놓기 · 우클릭 > ★ 4Dir 즐겨찾기에 추가 · Ctrl+D"))
            b.setStyleSheet("color:#8a939c;")
            self.flow.addWidget(b)
            self.buttons.append(b)
        self._apply_height()
        self._svn_timer.start()
        QtCore.QTimer.singleShot(300, self._log_layout)   # 0.9.179 빌드 3 진단 (사용자 12/14 '추가했는데 위 줄에 안 나옴', 재현 실패)

    def _log_layout(self):
        """다시 그린 뒤 줄 높이·필요 높이·맨 끝 버튼 자리 기록 — 새 버튼이 줄 밖(잘림)인지 로그로 판단"""
        try:
            last = self.buttons[-1] if self.buttons else None
            g = last.geometry() if last is not None else None
            need = self.flow.heightForWidth(self.box.width())
            log.info("즐겨찾기 줄 다시 그림 %d개 펼침=%s 보임=%s 줄 너비 %d 높이 %d (필요 %d) 맨 끝 '%s' %s%s",
                     len(self.fav_buttons()), getattr(self, "expanded", None), self.isVisible(), self.box.width(), self.box.height(), need,
                     last.text() if hasattr(last, "text") else "", g and (g.x(), g.y(), g.width(), g.height()),
                     " ★맨 끝 버튼이 줄 밖(잘림)" if g is not None and g.bottom() >= self.box.height() else "")
        except RuntimeError:
            pass

    # ---------------------------------------------------------- SVN 표시 (탐색기 즐겨찾기처럼, 10/19)
    def _fav_icon(self, base, st):
        return svn_badged(base, st, self.devicePixelRatioF() or 1.0)   # 0.9.135 빌드 2: 탐색 창과 같은 함수

    def _on_folder_icons(self):
        self._svn_apply(self.svn, force=True)

    def _svn_start(self):
        if not OPTS["svn_status"]:
            if self.svn:
                self._svn_apply({}, force=True)
            return
        paths = [d["path"] for d in FAV.items]
        if paths:
            POOL.start(FavSvnJob(paths, self._svn_sig.done))

    def _svn_changed(self, root):
        rc = os.path.normcase(root)
        if any(os.path.normcase(d["path"]).startswith(rc) for d in FAV.items):
            self._svn_timer.start()

    def _svn_apply(self, st, force=False):
        if not force and st == self.svn and all(b.property("svnDone") for b in self.fav_buttons() if b.property("favIndex") is not None):
            return
        self.svn = st
        for b in self.fav_buttons():
            i = b.property("favIndex")
            if i is not None and i < len(FAV.items):
                b.setIcon(self._fav_icon(fav_icon(FAV.items[i]), st.get(FAV.items[i]["path"])))
                b.setProperty("svnDone", True)
        log.info("즐겨찾기 SVN 표시 %d개 %s", len(st), {os.path.basename(k.rstrip("\\\\")): v for k, v in list(st.items())[:6]})

    def _ficon(self, path):
        """파일 즐겨찾기(exe·바로가기 등) 진짜 아이콘을 받으면 그 버튼만 다시 그림 (0.9.114)"""
        n = os.path.normcase(path)
        for b in self.fav_buttons():
            i = b.property("favIndex")
            if i is not None and i < len(FAV.items) and os.path.normcase(FAV.items[i]["path"]) == n:
                b.setIcon(self._fav_icon(fav_icon(FAV.items[i]), self.svn.get(FAV.items[i]["path"])))

    def _group_popup(self, b):
        g = b.property("favGroup")
        m = QtWidgets.QMenu(self)
        for d in FAV.items[b.property("favStart"):b.property("favEnd")]:
            a = m.addAction(self._fav_icon(fav_icon(d), self.svn.get(d["path"])), d["name"])
            a.setToolTip(d["path"])
            a.triggered.connect(lambda _=False, p=d["path"]: self.main.open_fav(p))
        m.setToolTipsVisible(True)
        m.addSeparator()
        m.addAction(T("즐겨찾기 정리…"), lambda: self.main.open_fav_organizer(select_group=g))
        log.info("즐겨찾기 묶음 열기 %s", g)
        m.exec(b.mapToGlobal(QtCore.QPoint(0, b.height())))
        b.setDown(False)

    # ---------------------------------------------------------- 접기/펼치기
    def set_expanded(self, on, save=True):
        self.expanded = on
        self.btn_fold.setText("▲" if on else "▼")
        self.btn_fold.setToolTip(T("즐겨찾기 접기 (한 줄만)") if on else T("즐겨찾기 펼치기 (전부 보기)"))
        self._apply_height()
        if save:
            SETTINGS["fav_expanded"] = on
            log.info("즐겨찾기 바 %s", "펼침" if on else "접힘")

    def toggle(self):
        self.set_expanded(not self.expanded)

    def _apply_height(self):
        if not hasattr(self, "expanded"):
            return
        one = self.flow.row_height()
        if one < 10:   # 0.9.160 b4: 막 만든 버튼은 크기 계산 전(-1) → 접힌 바 높이 0 으로 고정돼 버튼이 안 보임 (사용자 11/29 빈 바에 첫 즐겨찾기)
            one = 25
            QtCore.QTimer.singleShot(0, self._apply_height)   # 그려질 준비가 되면 실제 높이로 다시
        if self.expanded:
            self.box.setMaximumHeight(16777215)
            self.box.setMinimumHeight(self.flow.heightForWidth(max(self.box.width(), 200)))
        else:
            self.box.setMinimumHeight(one)
            self.box.setMaximumHeight(one)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.expanded:
            h = self.flow.heightForWidth(self.box.width())
            if h != self.box.minimumHeight():
                self.box.setMinimumHeight(h)

    # ---------------------------------------------------------- 끌어서 순서 변경 / 폴더 끌어다 추가
    def _index_at(self, pt):
        """패널 좌표 pt → 끼워 넣을 즐겨찾기 자리(FAV.items 번호, 여러 줄 고려)"""
        p = self.box.mapFrom(self, pt)
        for b in self.fav_buttons():
            g = b.geometry()
            if p.y() < g.top():
                return b.property("favStart")
            if g.top() <= p.y() <= g.bottom() and ((p.x() > g.center().x()) if RTL else (p.x() < g.center().x())):   # 0.9.162 오른쪽→왼쪽은 오른쪽이 앞
                return b.property("favStart")
        return len(FAV.items)

    def eventFilter(self, obj, ev):
        start = obj.property("favStart") if isinstance(obj, QtWidgets.QWidget) else None
        if start is not None:
            t = ev.type()
            if t == QtCore.QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                self._press = (obj, ev.position().toPoint())
            elif t == QtCore.QEvent.MouseMove and self._press and self._press[0] is obj \
                    and (ev.position().toPoint() - self._press[1]).manhattanLength() > 8:
                md = QtCore.QMimeData()
                md.setData(FAV_MIME, f"{obj.property('favStart')}:{obj.property('favEnd')}".encode())
                drag = QtGui.QDrag(obj)
                drag.setMimeData(md)
                drag.setPixmap(obj.grab())
                self._press = None
                obj.setDown(False)
                log.info("즐겨찾기 끌기 시작 [%s:%s] %s", obj.property("favStart"), obj.property("favEnd"), obj.text())
                r = drag.exec(Qt.MoveAction)
                log.info("즐겨찾기 끌기 끝 결과=%s", r)
                return True
            elif t == QtCore.QEvent.MouseButtonRelease:
                self._press = None
            elif t == QtCore.QEvent.ContextMenu:
                if obj.property("favGroup"):
                    self._bar_menu(ev.globalPos(), group=obj.property("favGroup"))
                else:
                    self._fav_menu(start, ev.globalPos())
                return True
        return super().eventFilter(obj, ev)

    def _bar_menu(self, pos, group=None):
        """즐겨찾기 바 빈 곳·묶음 버튼 우클릭"""
        m = QtWidgets.QMenu(self)
        m.addAction(T("즐겨찾기 정리…"), lambda: self.main.open_fav_organizer(select_group=group))
        m.addSeparator()
        m.addAction(T("즐겨찾기 줄 숨기기"), self.hide_line)   # 0.9.116 빌드 2
        m.exec(pos)

    def hide_line(self):
        """즐겨찾기를 안 쓰는 사람: 줄째 숨김 (다시: 보기 → 즐겨찾기 줄 보이기)"""
        if SETTINGS["show_favbar"]:
            self.main.toggle_setting("show_favbar")
        self.main.show_notice(T("즐겨찾기 줄을 숨겼습니다. 다시 보려면: 보기 → 즐겨찾기 줄 보이기") + "  ✕", ms=8000,
                              action=(T("되돌리기"), lambda: self.main.toggle_setting("show_favbar")))

    def _fav_menu(self, i, pos):
        d = FAV.items[i]
        m = QtWidgets.QMenu(self)
        if d.get("file"):   # 0.9.114 파일 즐겨찾기
            m.addAction(T("열기"), lambda: self.main.open_fav(d["path"]))
            m.addAction(T("파일 위치 열기"), lambda: self.main.pane().go(os.path.dirname(d["path"]), new_tab=True))
        else:
            m.addAction(T("선택된 칸에서 열기"), lambda: self.main.open_fav(d["path"]))
            m.addAction(T("새 탭에서 열기"), lambda: self.main.pane().go(d["path"], new_tab=True))
        m.addSeparator()

        def rename():
            t, ok = QtWidgets.QInputDialog.getText(self, T("즐겨찾기 이름 바꾸기"), T("이름:"), text=d["name"])
            if ok and t.strip():
                FAV.rename(i, t.strip())
        m.addAction(T("이름 바꾸기"), rename)
        fav_deco_menu(m, i, self)   # 0.9.130 꾸미기
        m.addAction(T("삭제"), lambda: FAV.remove(i))
        m.addSeparator()
        m.addAction(T("즐겨찾기 정리…"), lambda: self.main.open_fav_organizer())
        m.exec(pos)

    # 끌어 놓을 자리 표시 (윈도우 탐색기처럼): 즐겨찾기 가운데 = 그 폴더(묶음) 안으로(진하게), 가장자리·사이 = 끼워 넣기(파란 세로줄)
    def _drop_spot(self, ev):
        """('into', 버튼) | ('gap', FAV.items 자리) | None"""
        md = ev.mimeData()
        p = self.box.mapFrom(self, ev.position().toPoint())
        fav = md.hasFormat(FAV_MIME)
        if not fav and not md.hasUrls():
            return None
        # 0.9.114 이슈 #8: 파일·바로가기도 등록 (전엔 폴더만). 즐겨찾기 폴더 버튼 '가운데'만 그 폴더로 복사·이동(진하게 표시),
        #   가장자리·사이·빈 곳 = 즐겨찾기 등록(파란 세로줄 + '즐겨찾기에 추가')
        has_dir = fav or any(os.path.exists(u.toLocalFile()) for u in md.urls() if u.isLocalFile())
        for b in self.fav_buttons():
            if not b.geometry().contains(p):
                continue
            g = b.geometry()
            x = p.x() - g.left()
            if not fav and g.width() * 0.25 <= x <= g.width() * 0.75:
                if b.property("favGroup"):
                    if has_dir:
                        return ("into", b)   # 폴더·파일 → 그 묶음에 추가
                elif not FAV.items[b.property("favStart")].get("file"):
                    # 0.9.160 b1: 여기서 os.path.isdir 하던 것 뺌 — 끌고 지나갈 때마다(메인 스레드) 불려서, 닿지 않는 네트워크 폴더
                    #   (집에서 회사 \\서버 즐겨찾기)면 40초 넘게 창이 멈춤 (사용자 11/29 hang.log 실측). 파일 아닌 즐겨찾기 = 폴더로 봄,
                    #   없는 폴더면 놓을 때 파일 작업이 알려 줌
                    return ("into", b)
            if not has_dir:
                return None   # 등록할 수 있는 것(실제 폴더·파일) 없음
            front = (x >= g.width() / 2) if RTL else (x < g.width() / 2)   # 0.9.162 오른쪽→왼쪽은 버튼 오른쪽 절반이 앞
            return ("gap", b.property("favStart") if front else b.property("favEnd"))
        if not has_dir:
            return None
        return ("gap", self._index_at(ev.position().toPoint()))

    def _show_spot(self, spot, ev=None):
        t = SETTINGS[SETTINGS.theme_key()]
        col = ui_parts.qcolor(t.get("sel_border", "#3f94dcff")).name()
        sel = ui_parts.qcolor(t.get("sel", "#cce8ffff")).name()
        for b in self.fav_buttons():
            want = bool(spot and spot[0] == "into" and b is spot[1])
            if bool(b.property("dropInto")) != want:
                b.setProperty("dropInto", want)
                b.setStyleSheet(f"QToolButton{{background:{sel}; border:2px solid {col}; border-radius:3px;}}" if want else "")
        if not hasattr(self, "_line"):
            self._line = QtWidgets.QFrame(self.box)
            self._line.setFixedWidth(3)
        if spot and spot[0] == "gap":
            btns = self.fav_buttons()
            if btns:
                after = [b for b in btns if b.property("favStart") >= spot[1]]
                if after:
                    g = after[0].geometry()
                    x = g.right() + 1 if RTL else g.left() - 3   # 0.9.162 오른쪽→왼쪽은 버튼 오른쪽이 앞
                else:
                    g = btns[-1].geometry()
                    x = g.left() - 3 if RTL else g.right() + 1
                self._line.setGeometry(max(0, min(x, self.box.width() - 3)), g.top(), 3, g.height())
            else:
                self._line.setGeometry(self.box.width() - 3 if RTL else 0, 0, 3, self.flow.row_height())
            self._line.setStyleSheet(f"background:{col}; border-radius:1px;")
            self._line.show()
            self._line.raise_()
        else:
            self._line.hide()
        # 커서 옆 안내
        if ev is None or not spot or ev.mimeData().hasFormat(FAV_MIME):
            drop_hint(None)
        elif spot[0] == "into":
            b = spot[1]
            if b.property("favGroup"):
                drop_hint(T("↗ 묶음 {0} 에 추가").format(b.property("favGroup")), self.mapToGlobal(ev.position().toPoint()))
            else:
                d = FAV.items[b.property("favStart")]
                fmt = T("→ {0}(으)로 이동") if self._drop_action(ev, d["path"]) == Qt.MoveAction else T("→ {0}(으)로 복사")
                drop_hint(fmt.format(d["name"]), self.mapToGlobal(ev.position().toPoint()))
        else:
            drop_hint(T("↗ 즐겨찾기에 추가"), self.mapToGlobal(ev.position().toPoint()))

    @staticmethod
    def _drop_action(ev, tgt):
        m = ev.modifiers()
        if m & Qt.ControlModifier:
            return Qt.CopyAction
        if m & Qt.ShiftModifier:
            return Qt.MoveAction
        srcs = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        same = srcs and os.path.normcase(os.path.splitdrive(srcs[0])[0]) == os.path.normcase(os.path.splitdrive(tgt)[0])   # 0.9.163 빌드 6: 파일 서버 슬래시 방향 차이
        return Qt.MoveAction if same else Qt.CopyAction

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasFormat(FAV_MIME) or ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        spot = self._drop_spot(ev)
        self._show_spot(spot, ev)
        if spot is None:
            ev.ignore()
            return
        if spot[0] == "into" and not spot[1].property("favGroup"):
            ev.setDropAction(self._drop_action(ev, FAV.items[spot[1].property("favStart")]["path"]))
        else:
            ev.setDropAction(Qt.MoveAction if ev.mimeData().hasFormat(FAV_MIME) else Qt.LinkAction
                             if ev.possibleActions() & Qt.LinkAction else Qt.CopyAction)
        ev.accept()

    def dragLeaveEvent(self, ev):
        self._show_spot(None)
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev):
        spot = self._drop_spot(ev)
        self._show_spot(None)
        md = ev.mimeData()
        log.info("즐겨찾기 바에 놓기 spot=%s 순서바꾸기=%s", (spot[0], spot[1] if spot and spot[0] == "gap" else spot and spot[1].text()) if spot else None,
                 md.hasFormat(FAV_MIME))
        if spot and spot[0] == "into" and spot[1].property("favGroup"):
            g = spot[1].property("favGroup")
            for u in md.urls():
                p = u.toLocalFile()
                if p and os.path.exists(p):
                    FAV.add(p, group=g, file=not os.path.isdir(p))
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            return
        if spot and spot[0] == "into":
            tgt = FAV.items[spot[1].property("favStart")]["path"]
            srcs = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            srcs = [x for x in srcs if os.path.normcase(os.path.normpath(x)) != os.path.normcase(os.path.normpath(tgt))]
            move = self._drop_action(ev, tgt) == Qt.MoveAction
            v = self.main.pane().view() if self.main.pane() else None
            log.info("즐겨찾기 폴더로 놓기 %s n=%d -> %s", "이동" if move else "복사", len(srcs), tgt)
            if srcs and v is not None:
                v.file_op(srcs, tgt, move)
            ev.setDropAction(Qt.CopyAction)   # 원본 쪽이 따로 지우지 않게 (이동은 우리가 처리)
            ev.accept()
            return
        if spot is None:
            ev.ignore()
            return
        pos = spot[1]
        if md.hasFormat(FAV_MIME):
            a, b = (int(x) for x in bytes(md.data(FAV_MIME)).decode().split(":"))
            FAV.move_block(a, b, pos)
        else:
            for u in md.urls():
                p = u.toLocalFile()
                if p and os.path.exists(p):
                    if FAV.add(p, pos=pos, file=not os.path.isdir(p)):
                        pos += 1
        ev.setDropAction(Qt.CopyAction)
        ev.accept()


# ================================================================ 레이아웃 아이콘 (코드로 그림)
LAYOUTS = [("1", T("1칸")), ("2h", T("2칸 좌우")), ("2v", T("2칸 상하")),
           ("2t", T("2칸 상하 (위 작게)")), ("2b", T("2칸 상하 (아래 작게)")),
           ("3r", T("3칸 (왼쪽 2 + 오른쪽 1)")), ("3l", T("3칸 (왼쪽 1 + 오른쪽 2)")),
           ("3", T("3칸 (위 2 + 아래 1)")), ("3b", T("3칸 (위 1 + 아래 2)")),
           ("4l", T("4칸 (왼쪽 3 + 오른쪽 1)")), ("4r", T("4칸 (왼쪽 1 + 오른쪽 3)")),
           ("4t", T("4칸 (위 3 + 아래 1)")), ("4b", T("4칸 (위 1 + 아래 3)")), ("4", T("4칸")),
           ("3h", T("3칸 가로")), ("6", T("6칸 (3 x 2)"))]
# 0.9.113 (사용자 11/6 '단축키에 기능이 전부 없더라'): 메뉴에만 있던 기능 → 단축키·마우스·기능 검색·My메뉴 공용 기능 표에 더함
SHOW_OPTS = [("checkboxes", T("항목 확인란")), ("show_ext", T("파일 확장명")),
             ("date_groups", T("날짜별로 묶기 (오늘·어제·이번 주…)")), ("type_groups", T("형식별로 묶기 (폴더·JPG·PNG…)"))]
SET_TOGGLES = [("hide_single_tab", T("탭이 하나면 탭 줄 숨기기 (새 탭: Ctrl+T)")), ("empty_click_up", T("빈 곳을 더블클릭하면 상위 폴더로")),
               ("arc_browse", T("압축 파일(ZIP·7Z·RAR…)을 두 번 누르면 4Dir 안에서 폴더처럼 열기")),
               ("content_search", T("전체 검색에 문서 내용 결과도 보이기 (윈도우 색인)")),
               ("preview_dock", T("미리보기 창을 4Dir 창 오른쪽 칸에 붙이기 (끄면 따로 창)")),   # 0.9.147
               ("folder_size", T("폴더 크기 계산 (크기 칸 — 네트워크 드라이브 제외)")), ("keep_favbar", T("메뉴줄을 접어도 즐겨찾기 줄은 보이기")),
               ("show_favbar", T("즐겨찾기 줄 보이기")),
               ("show_pane_status", T("칸 아래 상태줄 보이기 (항목 수·선택한 수)")),   # 0.9.180 이슈 #35
               ("folder_view_memory", T("폴더마다 보기 기억")),
               ("auto_refresh", T("탐색기 등 다른 프로그램에서 바뀐 것도 보이기")),
               ("auto_resort", T("바뀌면 다시 정렬 (윈도우 기본, 끄면 새 파일은 맨 아래, F5 로 정렬)")),   # 0.9.139 이슈 11
               ("delete_confirm", T("삭제할 때 휴지통으로 버릴지 영구 삭제할지 묻기")),
               ("list_full_names", T("목록 보기: 긴 이름도 줄이지 않고 전부 보이기")), ("dim_inactive", T("선택 안 된 칸 바탕을 다른 색으로"))]   # 0.9.138 빌드 4   # 0.9.137 빌드 2   # 0.9.116 빌드 2 (사용자 게시판: 안 쓰면 줄째 숨기기)
THEMES = [("system", T("시스템 설정 따름")), ("light", T("밝게 (Light)")), ("dark", T("어둡게 (Dark)")), ("nord", T("Nord (어두운 푸른 회색)"))]


def _extra_actions():
    w = "window"
    out = [(f"view_{k}", T("보기: {0}").format(lbl), "", w, "view") for k, lbl, _px in VIEW_MODES]
    out += [(f"show_{k}", T("표시: {0}").format(lbl), "", w, "view") for k, lbl in SHOW_OPTS]
    out += [(f"sort_{c}", T("정렬: {0}").format(lbl), "", w, "sort") for c, lbl in SORT_COLS]
    out += [("sort_asc", T("정렬: {0}").format(T("오름차순")), "", w, "sort"), ("sort_desc", T("정렬: {0}").format(T("내림차순")), "", w, "sort")]
    out += [(f"layout_{k}", T("레이아웃: {0}").format(lbl), "", w, "layout") for k, lbl in LAYOUTS]
    out += [("layout_custom", T("레이아웃: {0}").format(T("직접 지정 (가로 x 세로)…")), "", w, "layout")]
    out += [("side_shared", T("탐색 창 공용/칸마다 바꾸기"), "", w, "panel"), ("toggle_favbar", T("즐겨찾기 바 펼치기"), "", w, "panel"),
            ("toggle_sysmon", T("CPU·GPU 사용량 표시"), "", w, "panel"), ("toggle_on_top", T("항상 위"), "", w, "panel")]
    out += [(f"rate_{k}", T("별점 주기: {0}").format("★" * k) if k else T("별점 빼기"), "", w, "file") for k in range(6)]   # 0.9.116
    out += [("batch_rename", T("이름 일괄 변경…"), "", w, "tools"), ("explorer_check", T("Explorer Check (탐색기 점검)"), "", w, "tools")]
    out += [("fav_organize", T("즐겨찾기 정리…"), "", w, "fav"), ("fav_import", T("윈도우 탐색기 즐겨찾기 가져오기 (선택)"), "", w, "fav"),
            ("ws_save", T("현재 창 구성 저장…"), "", w, "fav")]
    out += [("keys_settings", T("단축키 설정…"), "", w, "settings"), ("color_settings", T("색상 설정…"), "", w, "settings"),
            ("search_roots", T("검색 범위 설정…"), "", w, "settings")]
    out += [(f"theme_{k}", T("화면 테마: {0}").format(lbl), "", w, "settings") for k, lbl in THEMES]
    out += [(f"set_{k}", T("설정: {0}").format(lbl), "", w, "settings") for k, lbl in SET_TOGGLES]
    out += [("set_allow_multi", T("설정: {0}").format(T("창 여러 개 열기 허용")), "", w, "settings"),
            ("overlay_order", T("겹침 아이콘 순서 정리 (윈도우)…"), "", w, "settings"),
            ("export_settings", T("설정 내보내기 (백업 파일로 저장)…"), "", w, "settings"),
            ("import_settings", T("설정 가져오기 (백업 파일에서 되돌리기)…"), "", w, "settings"),
            ("guide", T("사용법…"), "", w, "settings"), ("check_update", T("새 버전 확인"), "", w, "settings"),
            ("open_logs", T("로그 폴더 열기"), "", w, "settings"), ("save_report", T("문제 보고용 로그 저장… (4Dir 폴더의 reports 에 zip)"), "", w, "settings")]
    if SUPPORT_EMAIL:
        out.append(("mail_support", T("메일 보내기"), "", w, "settings"))
    return out


keymap.register(_extra_actions())
# 0.9.130 빌드 1 (받은 의견 11/10 '단축키로 빈 txt'): 윈도우 '새로 만들기' 형식마다 기능 'newf.txt' 등 — 기본 키 없음, 단축키 설정·My메뉴에서
try:
    keymap.register([(f"newf{e}", T("새로 만들기: {0}").format(n), "", "view", "file") for e, n, _h in shellnew.types()])
except Exception:
    log.exception("새로 만들기 기능 등록 실패")

# 레이아웃 고르기 창의 줄 (v0.9.92 사용자 11/4 '맥스처럼 전부 + 버튼 하나 눌러 팝업') — 맥스 순서 7개씩, 마지막 줄 + 직접 지정
LAYOUT_POPUP_ROWS = [["1", "2h", "2v", "2t", "2b", "3r", "3l"], ["3", "3b", "4l", "4r", "4t", "4b", "4"], ["3h", "6"]]
# 줄마다 보일 칸 번호. 위 줄 = 0,1,4 / 아래 줄 = 2,3,5 (예전 4칸·6칸 저장 상태와 번호 호환)
LAYOUT_ROWS = {"1": [[0]], "2h": [[0, 1]], "2v": [[0], [2]], "3": [[0, 1], [2]],
               "3h": [[0, 1, 4]], "4": [[0, 1], [2, 3]], "6": [[0, 1, 4], [2, 3, 5]],
               "3l": [[0], [1, 3]], "3r": [[0, 2], [1]], "4l": [[0, 4, 2], [1]], "4r": [[0], [1, 5, 3]],
               "2t": [[0], [2]], "2b": [[0], [2]], "3b": [[0], [2, 3]], "4t": [[0, 1, 4], [2]], "4b": [[0], [2, 3, 5]]}
# 세로 줄(열) 단위 배치 (v0.9.90 사용자 의견 '왼쪽 긴 1칸 + 오른쪽 2칸'): 위 목록이 '줄' 대신 '열' — 분할 방향만 바꿔 씀.
# 칸 번호는 4칸 자리와 맞춤 (왼쪽=0 왼쪽 위, 오른쪽 위=1, 오른쪽 아래=3) → 4칸 ↔ 이 배치 오가도 폴더가 제자리
COL_LAYOUTS = {"3l", "3r", "4l", "4r"}
LAYOUT_RATIO = {"2t": (1, 2), "2b": (2, 1)}   # 줄(열) 크기 비율 — 없으면 같게
# 직접 지정(가로x세로)의 칸 번호: 기존 6칸 자리는 그대로, 나머지는 위→아래, 왼→오 순서로 6번부터
_SLOT = [(0, 0), (0, 1), (1, 0), (1, 1), (0, 2), (1, 2)]
_SLOT += [(r, c) for r in range(MAX_ROWS) for c in range(MAX_COLS) if (r, c) not in _SLOT]
SLOT_OF = {rc: i for i, rc in enumerate(_SLOT)}


def grid_key(cols, rows):
    return f"g{cols}x{rows}"


def parse_grid(key):
    """'g5x2' → (5, 2), 아니면 None"""
    m = re.fullmatch(r"g(\d)x(\d)", key or "")
    if not m:
        return None
    c, r = int(m.group(1)), int(m.group(2))
    return (c, r) if 1 <= c <= MAX_COLS and 1 <= r <= MAX_ROWS else None


def layout_rows(key):
    """레이아웃 → 줄마다 칸 번호 목록 (없는 키면 None)"""
    if key in LAYOUT_ROWS:
        return LAYOUT_ROWS[key]
    g = parse_grid(key)
    if g:
        cols, rows = g
        return [[SLOT_OF[(r, c)] for c in range(cols)] for r in range(rows)]
    return None


def layout_icon(key, w=22, h=18):
    pm = QtGui.QPixmap(w, h)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, False)
    p.setPen(QtGui.QPen(QtGui.QColor("#3a4652"), 1))
    p.setBrush(QtGui.QColor("#ffffff"))
    r = QtCore.QRect(1, 1, w - 3, h - 3)
    p.drawRect(r)
    p.fillRect(QtCore.QRect(2, 2, w - 4, 3), QtGui.QColor("#5b8ed6"))   # 제목줄 느낌
    g = parse_grid(key)
    if g:   # 직접 지정: 가로 cols, 세로 rows 로 나눈 선
        cols, rows = g
        for i in range(1, cols):
            x = 1 + i * (w - 3) // cols
            p.drawLine(x, 5, x, h - 2)
        for j in range(1, rows):
            y = 5 + j * (h - 7) // rows
            p.drawLine(1, y, w - 2, y)
        p.end()
        return QtGui.QIcon(pm)
    rows = layout_rows(key) or [[0]]   # v0.9.92: 칸 목록으로 그림 (줄/열·비율 공통)
    x0, y0, x1, y1 = 1, 5, w - 2, h - 2
    cols = key in COL_LAYOUTS
    ratio = LAYOUT_RATIO.get(key) or (1,) * len(rows)
    a0, a1 = (x0, x1) if cols else (y0, y1)
    edges, acc = [a0], 0
    for r in ratio:
        acc += r
        edges.append(a0 + round((a1 - a0) * acc / sum(ratio)))
    for i, row in enumerate(rows):
        s0, s1 = edges[i], edges[i + 1]
        if i:
            p.drawLine(s0, y0, s0, y1) if cols else p.drawLine(x0, s0, x1, s0)
        b0, b1 = (y0, y1) if cols else (x0, x1)
        for j in range(1, len(row)):
            t = b0 + round((b1 - b0) * j / len(row))
            p.drawLine(s0, t, s1, t) if cols else p.drawLine(t, s0, t, s1)
    p.end()
    return QtGui.QIcon(pm)


class LayoutPopup(QtWidgets.QFrame):
    """레이아웃 고르기 창 (v0.9.92): Main.layout_actions 를 그림 버튼으로 (지금 배치는 눌린 표시). 누르면 바로 바뀌고 닫힘"""

    def __init__(self, main):
        super().__init__(main, Qt.Popup)
        self.setObjectName("layoutPopup")
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        lay = QtWidgets.QGridLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)
        self.buttons = {}
        for r, keys in enumerate(LAYOUT_POPUP_ROWS):
            for c, k in enumerate(keys):
                lay.addWidget(self._btn(main.layout_actions[k], k), r, c)
        gb = self._btn(main.act_grid, "grid")
        gb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        last = len(LAYOUT_POPUP_ROWS) - 1
        lay.addWidget(gb, last, len(LAYOUT_POPUP_ROWS[-1]), 1, 7 - len(LAYOUT_POPUP_ROWS[-1]), Qt.AlignLeft)

    def _btn(self, act, key):
        b = QtWidgets.QToolButton(self)
        b.setDefaultAction(act)
        b.setIconSize(QtCore.QSize(40, 32))
        b.setAutoRaise(True)
        b.setObjectName("layoutPick")
        act_cb = lambda *_: self.close()
        b.clicked.connect(act_cb)
        self.buttons[key] = b
        return b


def preview_icon(w=22, h=18):
    """미리보기 창 버튼 그림 (v0.9.59): 레이아웃 아이콘과 같은 창 모양 — 왼쪽 목록 줄 + 오른쪽 그림 칸(산·해)"""
    pm = QtGui.QPixmap(w, h)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, False)
    p.setPen(QtGui.QPen(QtGui.QColor("#3a4652"), 1))
    p.setBrush(QtGui.QColor("#ffffff"))
    p.drawRect(QtCore.QRect(1, 1, w - 3, h - 3))
    p.fillRect(QtCore.QRect(2, 2, w - 4, 3), QtGui.QColor("#5b8ed6"))   # 제목줄
    sx = 1 + (w - 3) * 5 // 9                                           # 목록 | 미리보기 경계
    p.drawLine(sx, 5, sx, h - 2)
    for y in range(7, h - 3, 3):                                         # 왼쪽 목록 줄
        p.drawLine(3, y, sx - 2, y)
    pic = QtCore.QRect(sx + 2, 7, w - sx - 5, h - 11)                    # 오른쪽 그림 칸
    p.fillRect(pic, QtGui.QColor("#cfe3ff"))
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QtGui.QColor("#3c8d4a"))                                 # 산
    p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(pic.left(), pic.bottom() + 1), QtCore.QPoint(pic.left() + pic.width() // 2, pic.top() + 2),
                                  QtCore.QPoint(pic.right() + 1, pic.bottom() + 1)]))
    p.setBrush(QtGui.QColor("#f2b01e"))                                 # 해
    p.drawEllipse(QtCore.QPoint(pic.right() - 1, pic.top() + 1), 1, 1)
    p.end()
    return QtGui.QIcon(pm)


def chips_icon(sz=20):
    """형식 단추 줄 켜기/끄기 단추 아이콘 (빌드 27, 빌드 28 사용자 '캡슐 하나를 대각선으로 반반'): 파랑 | 주황 캡슐"""
    dpr = 2
    pm = QtGui.QPixmap(sz * dpr, sz * dpr)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.scale(dpr * sz / 20.0, dpr * sz / 20.0)
    cap = QtGui.QPainterPath()
    cap.addRoundedRect(QtCore.QRectF(1.5, 6, 17, 8), 4, 4)
    P = QtCore.QPointF
    left = QtGui.QPainterPath()
    left.addPolygon(QtGui.QPolygonF([P(0, 0), P(12.5, 0), P(7.5, 20), P(0, 20)]))
    p.setPen(Qt.NoPen)
    p.setBrush(QtGui.QColor("#e07b00"))
    p.drawPath(cap)
    p.setBrush(QtGui.QColor("#2f6fd0"))
    p.drawPath(cap.intersected(left))
    p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 230), 1.2))   # 가운데 대각선 흰 금
    p.drawLine(P(11.5, 6.3), P(8.5, 13.7))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return QtGui.QIcon(pm)


def memo_icon(sz=20):
    """메모 창 버튼 그림 (빌드 7 사용자 11/5 '포스트잇 같은 노란색에 빨간 펜'): 노란 메모지(접힌 귀·줄) + 빨간 펜"""
    dpr = 2
    pm = QtGui.QPixmap(sz * dpr, sz * dpr)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.scale(dpr, dpr)
    s = sz / 20.0
    # 메모지 (오른쪽 아래 귀 접힘)
    note = QtGui.QPainterPath()
    note.moveTo(2 * s, 3 * s)
    note.lineTo(15 * s, 3 * s)
    note.lineTo(15 * s, 13 * s)
    note.lineTo(11 * s, 17 * s)
    note.lineTo(2 * s, 17 * s)
    note.closeSubpath()
    p.setPen(QtGui.QPen(QtGui.QColor("#c9a200"), 1.0 * s))
    p.setBrush(QtGui.QColor("#ffd84d"))
    p.drawPath(note)
    p.setBrush(QtGui.QColor("#e6b800"))   # 접힌 귀
    p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(15 * s, 13 * s), QtCore.QPointF(11 * s, 13 * s), QtCore.QPointF(11 * s, 17 * s)]))
    p.setPen(QtGui.QPen(QtGui.QColor("#b38f00"), 1.0 * s))   # 글 줄
    for y in (7, 10, 13):
        p.drawLine(QtCore.QPointF(4.5 * s, y * s), QtCore.QPointF((10 if y == 13 else 12.5) * s, y * s))
    # 빨간 펜 (오른쪽 위 → 메모지 위로 비스듬히)
    p.save()
    p.translate(14.5 * s, 7.5 * s)
    p.rotate(45)
    p.setPen(QtGui.QPen(QtGui.QColor("#8e1b1b"), 0.8 * s))
    p.setBrush(QtGui.QColor("#e53935"))
    p.drawRoundedRect(QtCore.QRectF(-1.6 * s, -8.5 * s, 3.2 * s, 10 * s), 0.8 * s, 0.8 * s)   # 몸통
    p.setBrush(QtGui.QColor("#f2d0a4"))
    p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(-1.6 * s, 1.5 * s), QtCore.QPointF(1.6 * s, 1.5 * s), QtCore.QPointF(0, 4.6 * s)]))   # 깎은 부분
    p.setPen(Qt.NoPen)
    p.setBrush(QtGui.QColor("#e53935"))
    p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(-0.6 * s, 3.4 * s), QtCore.QPointF(0.6 * s, 3.4 * s), QtCore.QPointF(0, 4.6 * s)]))   # 펜 끝
    p.restore()
    p.end()
    pm.setDevicePixelRatio(dpr)
    return QtGui.QIcon(pm)


class MemoWindow(QtWidgets.QWidget):
    """메모 창 (빌드 8): 4Dir 창 밖 따로 창, 처음엔 4Dir 창 바로 오른쪽(화면 밖이면 안쪽 끝).
    빌드 10 사용자: 다른 창 뒤로 숨으면 찾기 힘듦 → 작업 표시줄에 나오는 보통 창 + 항상 위(📌).
    닫기 = 메모 창 끄기. 위치·크기는 설정 memo_geo 에 기억"""

    def __init__(self, main):
        super().__init__(None, Qt.Window)
        self._deact = 0.0   # 마지막으로 메모 창이 앞에서 내려간 시각 (4Dir 버튼: 보고 있던 중이면 끄기, 뒤에 숨었으면 앞으로)
        self.setWindowTitle(T("메모") + " — 4Dir")
        self.setWindowIcon(memo_icon(32))
        self.main = main
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.panel = memo.MemoPanel(memo_store(), lambda: bool(SETTINGS["dark"]), on_side=None,
                                    on_close=lambda: self._close_from_panel())
        lay.addWidget(self.panel)
        self.panel.fill_settings = self._fill_settings
        self.panel.on_pin = lambda on: self._toggle_top(on)
        self.panel.open_path = self._open_path        # 빌드 13: Ctrl+클릭 링크
        self.panel.cur_folder = self._cur_folder      # 빌드 13: 폴더 메모
        self.panel.btn_pin.setChecked(bool(SETTINGS["memo_top"]))
        self.setMinimumSize(200, 200)
        self._placed = False
        if SETTINGS["memo_top"]:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        QtGui.QShortcut(QtGui.QKeySequence("Alt+M"), self, lambda: main.set_memo(False))   # 메모 창에서도 Alt+M = 끄기

    def changeEvent(self, ev):
        if ev.type() == QtCore.QEvent.ActivationChange and not self.isActiveWindow():
            self._deact = time.time()
        super().changeEvent(ev)

    def was_front(self):
        """4Dir 버튼을 누르기 바로 전까지 메모 창을 보고 있었나 (누르는 순간 4Dir 로 활성이 넘어감)"""
        return self.isVisible() and not self.isMinimized() and (self.isActiveWindow() or time.time() - self._deact < 0.6)

    def bring_front(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def _fill_settings(self, m):
        """메모 ⚙ 메뉴 (빌드 9)"""
        a = m.addAction(T("항상 위에 표시"), lambda: self._toggle_top(not SETTINGS["memo_top"]))
        a.setCheckable(True)
        a.setChecked(bool(SETTINGS["memo_top"]))
        m.addAction(T("메모 파일 위치 열기"), self._open_file_loc)

    def _front_main(self):
        w = self.main if self.main in WINDOWS else (WINDOWS[0] if WINDOWS else self.main)
        return w

    def _cur_folder(self):
        v = self._front_main().pane().view()
        p = getattr(v, "path", "") if v is not None else ""
        return p if p and p != THIS_PC and not is_search(p) and not devices.is_dev(p) and not archives.is_arc(p) else None

    def _open_path(self, path):
        """메모 링크: 폴더 = 4Dir 새 탭, 파일 = 그 폴더 새 탭 + 파일 고름 (없으면 알림)"""
        w = self._front_main()
        path = os.path.normpath(path)
        if os.path.isdir(path):
            w.pane().add_tab(path, activate=True)
        elif os.path.exists(path):
            v = w.pane().add_tab(os.path.dirname(path), activate=True)
            v.pending_select = os.path.basename(path)
        else:
            w.show_notice(T("⚠ 경로를 찾을 수 없습니다: {0}").format(path))
            return
        w.raise_()
        w.activateWindow()

    def _open_file_loc(self):
        """4Dir 새 탭으로 bin 폴더 + 메모 파일 고름"""
        w = WINDOWS[0] if WINDOWS else self.main
        v = w.pane().add_tab(BIN_DIR, activate=True)
        v.pending_select = memo.FILE
        w.raise_()
        w.activateWindow()

    def _toggle_top(self, on):
        SETTINGS["memo_top"] = bool(on)
        if self.windowHandle() is not None:   # 창을 다시 만들지 않고 깜빡임 없이 (메인 '항상 위'와 같은 방식)
            self.windowHandle().setFlag(Qt.WindowStaysOnTopHint, bool(on))
        else:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(on))
        self.panel.btn_pin.setChecked(bool(on))
        log.info("메모 창 항상 위 %s", on)

    def _on_screen(self):
        """제목줄까지 화면 안에 들어오게 (빌드 9 사용자 '처음 열었을 때 위가 화면 밖이라 못 움직임')"""
        fg = self.frameGeometry()
        scr = (QtGui.QGuiApplication.screenAt(fg.center()) or self.main.screen() or QtWidgets.QApplication.primaryScreen()).availableGeometry()
        top_pad = self.geometry().top() - fg.top()   # 제목줄 높이
        x = min(max(fg.left(), scr.left()), max(scr.left(), scr.right() - fg.width()))
        y = min(max(fg.top(), scr.top()), max(scr.top(), scr.bottom() - 100))
        h = min(self.height(), scr.height() - top_pad - 8)
        if (x, y) != (fg.left(), fg.top()) or h != self.height():
            self.move(x, y)
            self.resize(self.width(), max(200, h))
            log.info("메모 창 화면 안으로 %s", self.frameGeometry().getRect())

    def show_near(self, main):
        if not self._placed:
            self._placed = True
            geo = SETTINGS["memo_geo"]
            ok = False
            if geo:
                try:
                    ok = self.restoreGeometry(QtCore.QByteArray.fromHex(geo.encode()))
                    scr = QtGui.QGuiApplication.screenAt(self.frameGeometry().center())
                    ok = ok and scr is not None   # 그 모니터가 없어졌으면 다시 자리 잡음
                except Exception:
                    ok = False
            if not ok:
                fg = main.frameGeometry()
                scr = (main.screen() or QtWidgets.QApplication.primaryScreen()).availableGeometry()
                w, h = 300, max(400, min(fg.height(), scr.height()))
                x = fg.right() + 2
                if x + w > scr.right():
                    x = max(scr.left(), scr.right() - w)   # 오른쪽에 자리가 없으면 화면 안쪽 끝
                self.setGeometry(x, max(scr.top(), fg.top()), w, h)
            log.info("메모 창 자리 %s (기억 %s)", self.geometry().getRect(), bool(ok))
        self.show()
        self._on_screen()   # 창 테두리·제목줄이 생긴 뒤 화면 안으로
        self.raise_()

    def save_geo(self):
        if self.isVisible() or self._placed:
            SETTINGS["memo_geo"] = bytes(self.saveGeometry().toHex()).decode()

    def _close_from_panel(self):
        self.close()

    def closeEvent(self, ev):
        self.save_geo()
        if MEMOS is not None:
            MEMOS.save_now()
        ev.accept()
        if SETTINGS["memo_on"] and self.main is not None:
            m = WINDOWS[0] if WINDOWS else self.main
            QtCore.QTimer.singleShot(0, lambda: m.set_memo(False))


class PreviewWindow(QtWidgets.QWidget):
    """미리보기 창 (빌드 18, 사용자 11/5 '메모 창처럼 따로 창'): 4Dir 창 밖, 작업 표시줄에 나오는 보통 창, 처음엔 4Dir 창 오른쪽.
    켜도 칸 크기가 안 바뀜. 위치·크기 preview_geo, 항상 위 preview_top(우클릭). 닫기 = 미리보기 끄기. 숨거나 최소화하면 GIF 멈춤"""

    def __init__(self, main):
        super().__init__(None, Qt.Window)
        self._deact = 0.0
        self._placed = False
        self.setWindowTitle(T("미리보기") + " — 4Dir")
        self.setWindowIcon(preview_icon())
        self.main = main
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.pane = PreviewPane(main)
        lay.addWidget(self.pane)
        self.setMinimumSize(200, 240)
        if SETTINGS["preview_top"]:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        QtGui.QShortcut(QtGui.QKeySequence("Alt+P"), self, lambda: (self.pane.main or main).set_preview(False))
        # 스페이스 = 재생/멈춤 (GIF·동영상). ← → 와 < > 는 PreviewPane (0.9.186)
        sc = QtGui.QShortcut(QtGui.QKeySequence("Space"), self, self._space)
        sc.setContext(Qt.WindowShortcut)

    def _space(self):
        """미리보기 창의 스페이스: GIF·동영상이면 재생/멈춤, 아니면 창 닫기 (0.9.109 빌드 4 — 스페이스로 연 창이 앞으로 와 키를 가져가서
        두 번째 스페이스로 안 닫히던 것, qe181 실패 원인)"""
        if self.pane.movie is not None:
            self.pane._gif_toggle()
        else:
            log.info("미리보기 창 스페이스 → 닫기")
            m = self.pane.main or next(iter(WINDOWS), None)
            if m is not None:
                m.set_preview(False)

    def changeEvent(self, ev):
        if ev.type() == QtCore.QEvent.ActivationChange and not self.isActiveWindow():
            self._deact = time.time()
        if ev.type() == QtCore.QEvent.WindowStateChange:
            self.pane.pause_movie(self.isMinimized())   # 최소화 = GIF 멈춤
            if not self.isMinimized():
                self.pane.schedule()   # 되살리면 지금 고른 파일로 다시
        super().changeEvent(ev)

    def was_front(self):
        return self.isVisible() and not self.isMinimized() and (self.isActiveWindow() or time.time() - self._deact < 0.6)

    def bring_front(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def contextMenuEvent(self, ev):
        self.pane.contextMenuEvent(ev)

    def _toggle_top(self, on):
        SETTINGS["preview_top"] = bool(on)
        if self.windowHandle() is not None:
            self.windowHandle().setFlag(Qt.WindowStaysOnTopHint, bool(on))
        else:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(on))
        log.info("미리보기 창 항상 위 %s", on)

    def show_near(self, main):
        if not self._placed:
            self._placed = True
            ok = False
            geo = SETTINGS["preview_geo"]
            if geo:
                try:
                    ok = self.restoreGeometry(QtCore.QByteArray.fromHex(geo.encode()))
                    ok = ok and QtGui.QGuiApplication.screenAt(self.frameGeometry().center()) is not None
                except Exception:
                    ok = False
            if not ok:
                fg = main.frameGeometry()
                scr = (main.screen() or QtWidgets.QApplication.primaryScreen()).availableGeometry()
                w = max(220, int(SETTINGS["preview_w"] or 300) + 40)   # 옛 칸 너비(preview_w)는 처음 크기로만
                h = max(400, min(fg.height(), scr.height()))
                x = fg.right() + 2
                if x + w > scr.right():
                    x = max(scr.left(), scr.right() - w)
                self.setGeometry(x, max(scr.top(), fg.top()), w, h)
            log.info("미리보기 창 자리 %s (기억 %s)", self.geometry().getRect(), bool(ok))
        self.show()
        fg = self.frameGeometry()   # 제목줄까지 화면 안 (메모 창과 같게)
        scr = (QtGui.QGuiApplication.screenAt(fg.center()) or main.screen() or QtWidgets.QApplication.primaryScreen()).availableGeometry()
        x = min(max(fg.left(), scr.left()), max(scr.left(), scr.right() - fg.width()))
        y = min(max(fg.top(), scr.top()), max(scr.top(), scr.bottom() - 100))
        if (x, y) != (fg.left(), fg.top()):
            self.move(x, y)
        self.raise_()

    def save_geo(self):
        if self.isVisible() or self._placed:
            SETTINGS["preview_geo"] = bytes(self.saveGeometry().toHex()).decode()

    def closeEvent(self, ev):
        self.save_geo()
        ev.accept()
        if SETTINGS["preview_pane"]:
            m = self.pane.main if self.pane.main in WINDOWS else (WINDOWS[0] if WINDOWS else self.main)
            QtCore.QTimer.singleShot(0, lambda: m.set_preview(False))


def gear_icon(sz=18, color="#76838f"):   # 밝게·어둡게 둘 다 보이는 회색
    """설정 버튼 그림 (v0.9.104 사용자 11/5 '설정은 아이콘으로'): 톱니바퀴"""
    dpr = 2
    pm = QtGui.QPixmap(sz * dpr, sz * dpr)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.scale(dpr, dpr)
    c = sz / 2.0
    col = QtGui.QColor(color)
    p.setPen(Qt.NoPen)
    p.setBrush(col)
    for k in range(8):   # 이 8개
        p.save()
        p.translate(c, c)
        p.rotate(k * 45)
        p.drawRoundedRect(QtCore.QRectF(-sz * 0.09, -sz * 0.48, sz * 0.18, sz * 0.22), 1, 1)
        p.restore()
    p.drawEllipse(QtCore.QPointF(c, c), sz * 0.34, sz * 0.34)
    p.setCompositionMode(QtGui.QPainter.CompositionMode_Clear)
    p.drawEllipse(QtCore.QPointF(c, c), sz * 0.14, sz * 0.14)   # 가운데 구멍
    p.end()
    pm.setDevicePixelRatio(dpr)
    return QtGui.QIcon(pm)


def apply_ui_font(app):
    """0.9.133 (사용자 11/12): 설정 > 일반 의 글꼴·글자 크기를 프로그램 전체에"""
    i18n.apply_font(app, SETTINGS["ui_font"] or None, SETTINGS["ui_font_pt"] or 0)


class SettingsDialog(QtWidgets.QDialog):
    """설정 창 (v0.9.104 사용자 11/5: 설정은 팝업 창에 카테고리로) — 왼쪽 카테고리 · 오른쪽 내용. 바꾸면 바로 적용(메뉴와 같은 함수 호출)"""

    PAGES = ("general", "list", "action", "nav",   # 0.9.156 빌드 2 action(동작) — 아래 페이지 목록과 순서 같게
             "vcs", "keys", "colors", "search", "backup", "about")

    def __init__(self, main):
        super().__init__(main)
        t_open = time.perf_counter()
        self.main = main
        self.setWindowTitle(T("설정 (Settings)"))
        self.resize(820, 640)   # 0.9.125 사용자 '너무 넓다' (예전 1000x700 이 실제론 1016x973 — 일반 페이지 높이·단축키 버튼 한 줄 때문)
        self.setAttribute(Qt.WA_DeleteOnClose)
        outer = QtWidgets.QHBoxLayout(self)
        self.cats = QtWidgets.QListWidget()
        self.cats.setObjectName("settingsCats")
        self.cats.setFixedWidth(170)
        self.cats.setFrameShape(QtWidgets.QFrame.NoFrame)
        f = self.cats.font()
        f.setPointSizeF(f.pointSizeF() + 1)
        self.cats.setFont(f)
        self.stack = QtWidgets.QStackedWidget()
        left = QtWidgets.QVBoxLayout()   # v0.9.106 사용자 11/5: 카테고리 아래 빈 곳에 후원
        # 0.9.175 빌드 10 (토론 #32 + 사용자 12/10 '설정창에 검색 칸 추가'): 글자 치면 모든 페이지 항목에서 찾아 카테고리 자리에 결과
        self.find = QtWidgets.QLineEdit()
        self.find.setObjectName("settingsFind")
        self.find.setPlaceholderText("🔍 " + T("설정 찾기"))
        self.find.setClearButtonEnabled(True)
        self.find.setFixedWidth(170)
        self.find.setFont(f)   # 0.9.176 빌드 2 (12/10 사용자 '설정 찾기 칸이 작다 넓혀줘'): 카테고리와 같은 글자 크기 + 높이 32
        self.find.setFixedHeight(32)
        self.find_res = QtWidgets.QListWidget()
        self.find_res.setObjectName("settingsFindRes")
        self.find_res.setFixedWidth(170)
        self.find_res.setWordWrap(True)
        self.find_res.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.find_res.setSpacing(3)
        self.find_res.setAlternatingRowColors(True)
        self.find_res.hide()
        self.find_res.itemClicked.connect(self._find_go)
        self.find_res.itemActivated.connect(self._find_go)
        self._find_t = QtCore.QTimer(self)
        self._find_t.setSingleShot(True)
        self._find_t.setInterval(200)
        self._find_t.timeout.connect(self._find_run)
        self.find.textChanged.connect(lambda *_: self._find_t.start())
        self.find.returnPressed.connect(self._find_first)
        left.addWidget(self.find)
        left.addWidget(self.find_res, 1)
        left.addWidget(self.cats)   # 높이는 항목 수만큼 (아래 _fit_cats) → 바로 밑에 후원
        if SITE_URL or DONATE_URL:
            don = QtWidgets.QPushButton(T("♥ 후원하기"))
            don.setObjectName("donateBtn")
            don.setCursor(Qt.PointingHandCursor)
            don.setStyleSheet("QPushButton#donateBtn{background:#e2446b; color:#ffffff; font-weight:bold; border:none;"
                              " border-radius:6px; padding:8px 16px;} QPushButton#donateBtn:hover{background:#c9365b;}")
            don.setFixedWidth(170)
            don.clicked.connect(lambda *_: open_link(DONATE_URL or SITE_URL + "#donate", "후원"))
            self.donate = don
            left.addSpacing(10)
            left.addWidget(don)
        if SITE_URL:   # 0.9.124 사용자: 후원하기 밑에 홈페이지 주소
            host = SITE_URL.split("//", 1)[-1].rstrip("/")
            home = QtWidgets.QPushButton(f'{T("홈페이지")}: {host}')   # 0.9.124 사용자: 후원하기 단추만 한 크기로
            home.setObjectName("homeLink")
            home.setCursor(Qt.PointingHandCursor)
            home.setStyleSheet("QPushButton#homeLink{background:transparent; color:#2a7fd4; font-weight:bold; border:1px solid #2a7fd4;"
                               " border-radius:6px; padding:8px 10px;} QPushButton#homeLink:hover{background:rgba(42,127,212,30);}")
            home.setFixedWidth(170)
            home.setToolTip(SITE_URL)
            home.clicked.connect(lambda *_: open_link(SITE_URL, "홈페이지"))
            self.home_link = home
            left.addSpacing(6)
            left.addWidget(home)
        self._left_stretch = QtWidgets.QWidget()   # 찾기 결과 안 보일 때만 빈 곳 차지
        left.addWidget(self._left_stretch, 1)
        outer.addLayout(left)
        right = QtWidgets.QVBoxLayout()
        right.addWidget(self.stack, 1)
        row = QtWidgets.QHBoxLayout()
        note = QtWidgets.QLabel(T("바꾸면 바로 적용됩니다."))
        note.setObjectName("favLabel")
        self.note = note   # 단축키·검색 페이지는 저장·적용 버튼이 따로 있어 숨김
        row.addWidget(note, 1)
        b = QtWidgets.QPushButton(T("닫기"))
        b.clicked.connect(self.close)
        row.addWidget(b)
        right.addLayout(row)
        outer.addLayout(right, 1)
        self.checks = {}
        for key, title, build in (("general", T("일반"), self._p_general), ("list", T("파일 목록"), self._p_list),
                                  ("action", T("동작"), self._p_action),   # 0.9.156 빌드 2 파일 목록에서 나눔
                                  ("nav", T("탐색 창"), self._p_nav), ("vcs", T("버전 관리"), self._p_vcs),
                                  ("keys", T("단축키·마우스"), self._p_keys), ("colors", T("색상"), self._p_colors),
                                  ("search", T("검색"), self._p_search), ("backup", T("백업"), self._p_backup),
                                  ("about", T("정보"), self._p_about)):
            w = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(w)
            lay.setContentsMargins(16, 8, 8, 8)
            lay.setSpacing(8)
            h = QtWidgets.QLabel(title)
            hf = h.font()
            hf.setPointSizeF(hf.pointSizeF() + 4)
            hf.setBold(True)
            h.setFont(hf)
            lay.addWidget(h)
            if key in ("keys", "search"):
                # 0.9.126 설정 창이 열릴 때 1.4초 중 1초가 단축키 쪽(입력칸 수백 개) → 처음 볼 때 만듦
                # 0.9.178 빌드 2 (12/12 실측: 설정 창 첫 열기 4.7초 = 검색 쪽의 윈도우 색인 확인): 검색 쪽도 처음 볼 때 만듦.
                #   둘 다 창을 넣는 쪽(_embed 가 참을 돌려줌)이라 전과 같이 스크롤 영역 없이 꽉 채움 — 스크롤 영역에 넣으면 기본 너비에서 오른쪽 단추가 잘림
                self._lazy = dict(getattr(self, "_lazy", {}), **{key: (lay, build)})
                self.stack.addWidget(w)
            elif not build(lay):   # 안에 창을 넣는 페이지는 아래 여백 없이 꽉 채움
                lay.addStretch(1)
                sc = QtWidgets.QScrollArea()   # 0.9.125 사용자 '설정 창이 너무 넓다': 항목이 많은 페이지(일반 903px)가 창 높이를 붙잡던 것 → 넘치면 스크롤
                sc.setWidgetResizable(True)
                sc.setFrameShape(QtWidgets.QFrame.NoFrame)
                sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                sc.setWidget(w)
                self.stack.addWidget(sc)
            else:
                self.stack.addWidget(w)
            it = QtWidgets.QListWidgetItem(title)
            it.setData(Qt.UserRole, key)
            it.setSizeHint(QtCore.QSize(160, 32))
            self.cats.addItem(it)
        self.cats.setFixedHeight(sum(self.cats.sizeHintForRow(i) for i in range(self.cats.count())) + 6)
        self.cats.currentRowChanged.connect(self._ensure_page)
        self.cats.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.cats.currentRowChanged.connect(lambda r: self.note.setVisible(self.PAGES[r] not in ("keys", "search")))
        self.cats.setCurrentRow(0)
        self._make_copyable()
        log.info("설정 창 열기 %.0fms (늦게 만드는 쪽 %s)", (time.perf_counter() - t_open) * 1000, sorted(getattr(self, "_lazy", {})))

    # ---- 0.9.175 빌드 10 설정 찾기 ----
    @staticmethod
    def _find_text(wd):
        if isinstance(wd, QtWidgets.QLabel):
            t = wd.text()
            if "<" in t and ">" in t:   # 서식 글자(링크 등)
                t = QtGui.QTextDocumentFragment.fromHtml(t).toPlainText()
        elif isinstance(wd, QtWidgets.QAbstractButton):
            t = wd.text().replace("&&", "\0").replace("&", "").replace("\0", "&")
        elif isinstance(wd, QtWidgets.QGroupBox):
            t = wd.title()
        else:
            return ""
        return " ".join(t.split())

    def _find_run(self):
        q = " ".join(self.find.text().split()).casefold()
        if not q:
            self.find_res.hide()
            self.cats.show()
            self._left_stretch.show()
            return
        lz = getattr(self, "_lazy", {})
        for key in list(lz):   # 늦게 만드는 페이지(단축키)도 찾으려면 만들어 둠 (처음 한 번)
            self._ensure_page(self.PAGES.index(key))
        t0 = time.perf_counter()
        self.find_res.clear()
        n = 0
        for row in range(self.stack.count()):
            page = self.stack.widget(row)
            title = self.cats.item(row).text()
            seen = set()
            hits = []
            kids = page.findChildren(QtWidgets.QWidget)
            off = set()   # 0.9.178 빌드 2: 꺼져 있어 숨긴 묶음(검색 쪽 윈도우 색인 줄들) 안은 찾지 않음 — 눌러도 안 보이는 곳으로 감
            for wd in kids:
                if wd.property("findSkip"):
                    off.update(wd.findChildren(QtWidgets.QWidget))
            for wd in kids:
                if wd in off:
                    continue
                if isinstance(wd, QtWidgets.QTableWidget):   # 단축키 표 등: 첫 칸(기능 이름)
                    for r in range(wd.rowCount()):
                        ti = wd.item(r, 0)
                        if ti is not None:
                            hits.append((" ".join(ti.text().split()), (wd, r)))
                    continue
                hits.append((self._find_text(wd), wd))
            for t, wd in hits:
                if not t or q not in t.casefold() or t in seen:
                    continue
                seen.add(t)
                it = QtWidgets.QListWidgetItem((t if len(t) <= 70 else t[:68] + "…") + "\n› " + title)
                it.setToolTip(t)
                it.setData(Qt.UserRole, (row, wd))
                self.find_res.addItem(it)
                n += 1
                if n >= 200:
                    break
            if n >= 200:
                break
        if not n:
            it = QtWidgets.QListWidgetItem(T("찾은 설정 없음"))
            it.setFlags(Qt.NoItemFlags)
            self.find_res.addItem(it)
        self.cats.hide()
        self._left_stretch.hide()
        self.find_res.show()
        log.info("설정 찾기 %r → %d개 %.0fms", q, n, (time.perf_counter() - t0) * 1000)

    def _find_first(self):
        it = self.find_res.item(0)
        if it is not None and it.data(Qt.UserRole):
            self._find_go(it)

    def _find_go(self, it):
        d = it.data(Qt.UserRole) if it is not None else None
        if not d:
            return
        row, wd = d
        self.cats.setCurrentRow(row)
        c = wd[0] if isinstance(wd, tuple) else wd   # 페이지 안 탭(키보드·마우스 등)이 다른 탭이면 그 탭으로
        while shiboken6.isValid(c) and c.parentWidget() is not None and c is not self.stack:
            par = c.parentWidget()
            if isinstance(par, QtWidgets.QStackedWidget) and par is not self.stack:
                tw = par.parentWidget()
                if isinstance(tw, QtWidgets.QTabWidget):
                    tw.setCurrentWidget(c)   # 탭 줄 표시까지 같이
                else:
                    par.setCurrentWidget(c)
            c = par
        if isinstance(wd, tuple):   # 표의 한 줄
            tbl, r = wd
            if shiboken6.isValid(tbl):
                tbl.setCurrentCell(r, 1 if tbl.columnCount() > 1 else 0)   # 이름 칸은 고를 수 없음 → 키 칸
                tbl.scrollToItem(tbl.item(r, 0), QtWidgets.QAbstractItemView.PositionAtCenter)
                log.info("설정 찾기 → %s 페이지 표 %d번째 줄 %r", self.PAGES[row], r, tbl.item(r, 0).text()[:60])
            return
        try:
            p = wd.parentWidget()
            while p is not None and not isinstance(p, QtWidgets.QScrollArea):
                p = p.parentWidget()
            if p is not None:
                p.ensureWidgetVisible(wd, 40, 60)
            old = wd.styleSheet()
            wd.setStyleSheet(old + ";background:#fff1a8;color:#000000;")
            QtCore.QTimer.singleShot(1800, lambda w=wd, o=old: w.setStyleSheet(o) if shiboken6.isValid(w) else None)
        except RuntimeError:
            return
        log.info("설정 찾기 → %s 페이지 %r", self.PAGES[row], self._find_text(wd)[:60])

    def _make_copyable(self, root=None):
        """설정 창 글자 복사 (0.9.120 빌드 3 사용자 11/10 '글자가 복사가 안 돼서 매번 쳐야 됨'):
        글자 칸은 마우스로 끌어 고르고 Ctrl+C, 체크·단추는 우클릭 '글자 복사'. root = 늦게 만든 쪽만 (0.9.178 빌드 2 검색)"""
        n = 0
        root = root or self
        for lb in root.findChildren(QtWidgets.QLabel):
            if lb.text() and not lb.pixmap():
                lb.setTextInteractionFlags(lb.textInteractionFlags() | Qt.TextSelectableByMouse)
                n += 1
        for b in root.findChildren(QtWidgets.QAbstractButton):
            if b.contextMenuPolicy() == Qt.DefaultContextMenu and b.text().strip():
                b.setContextMenuPolicy(Qt.CustomContextMenu)
                b.customContextMenuRequested.connect(lambda pos, b=b: self._copy_menu(b, pos))
        log.debug("설정 창 글자 복사 가능하게 %d칸", n)

    def _copy_menu(self, w, pos):
        m = QtWidgets.QMenu(self)
        t = w.text().replace("&&", "&").strip()
        m.addAction(T("글자 복사"), lambda: QtWidgets.QApplication.clipboard().setText(t))
        m.exec(w.mapToGlobal(pos))

    def show_page(self, key):
        if key in self.PAGES:
            self.cats.setCurrentRow(self.PAGES.index(key))

    # ---- 부품
    def _check(self, lay, key, label, get, toggle, tip=""):
        cb = QtWidgets.QCheckBox(label)
        cb.setChecked(bool(get()))
        if tip:
            cb.setToolTip(tip)

        def flip(*_):
            if bool(get()) != cb.isChecked():
                toggle()
            cb.setChecked(bool(get()))
            log.info("설정 창: %s = %s", key, bool(get()))
        cb.clicked.connect(flip)
        self.checks[key] = cb
        lay.addWidget(cb)
        return cb

    def _opt(self, lay, key, label, tip=""):
        return self._check(lay, key, label, lambda: OPTS[key], lambda: self.main.toggle_opt(key), tip)

    def _set(self, lay, key, label, tip=""):
        return self._check(lay, key, label, lambda: SETTINGS[key], lambda: self.main.toggle_setting(key), tip)

    def _btn(self, lay, label, fn, desc=""):
        if desc:
            d = QtWidgets.QLabel(desc)
            d.setWordWrap(True)
            lay.addWidget(d)
        b = QtWidgets.QPushButton(label)
        b.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        b.clicked.connect(lambda *_: fn())
        lay.addWidget(b)
        return b

    def _embed(self, lay, make):
        """기존 설정 창(단축키·색상·검색 범위)을 따로 띄우지 않고 이 페이지 안에 (v0.9.105 사용자 11/5).
        저장·적용·취소로 끝나면 같은 자리에 새로 만들어 지금 값으로 다시 보여 줌"""
        box = QtWidgets.QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(box, 1)
        self.embedded = getattr(self, "embedded", {})

        def build():
            dlg, done = make()
            dlg.setWindowFlags(Qt.Widget)
            box.addWidget(dlg)
            self.embedded[make.__name__] = dlg

            def fin(r):
                if done:
                    done(r)
                box.removeWidget(dlg)
                dlg.deleteLater()
                QtCore.QTimer.singleShot(0, build)
            dlg.finished.connect(fin)
            dlg.show()
        build()
        return True

    def _ensure_page(self, row):
        """늦게 만드는 페이지(단축키)를 처음 볼 때 만듦"""
        key = self.PAGES[row] if 0 <= row < len(self.PAGES) else None
        lz = getattr(self, "_lazy", {})
        if key in lz:
            lay, build = lz.pop(key)
            t0 = time.perf_counter()
            QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                if not build(lay):
                    lay.addStretch(1)
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            if key == "search":   # 0.9.178 빌드 2: 전에는 창을 만들 때 같이 되던 글자 복사
                self._make_copyable(self.stack.widget(row))
                if not self.isMaximized():   # 전에는 창을 만들 때 이 쪽 너비만큼 창이 넓게 열렸음 → 처음 만들 때 맞춤
                    self.resize(self.size().expandedTo(self.minimumSizeHint()))
            log.info("설정 창 %s 페이지 처음 만듦 %.0fms", key, (time.perf_counter() - t0) * 1000)

    def _card(self, lay, title):
        """설정 묶음 상자 (0.9.126): 굵은 제목 + 옅은 테두리 안에 항목 → 어떤 항목이 어느 설정에 속하는지 한눈에. 돌려줌: 안쪽 줄 배치"""
        box = QtWidgets.QFrame()
        box.setObjectName("setCard")
        box.setStyleSheet("#setCard{border:1px solid rgba(128,128,128,70); border-radius:6px;}")
        bl = QtWidgets.QVBoxLayout(box)
        bl.setContentsMargins(12, 8, 12, 10)
        bl.setSpacing(6)
        t = QtWidgets.QLabel(title)
        f = t.font()
        f.setBold(True)
        t.setFont(f)
        bl.addWidget(t)
        lay.addSpacing(4)
        lay.addWidget(box)
        return bl

    def _set_view_scope(self, key):
        set_view_scope(key, self.main)   # 보기 메뉴와 같은 함수

    def _set_ctx_wait(self, wait):
        if bool(SETTINGS["ctx_menu_wait"]) != wait:
            SETTINGS["ctx_menu_wait"] = wait
            log.info("설정 ctx_menu_wait=%s (%s)", wait, "예전처럼 다 뜰 때까지 기다림" if wait else "기다리지 않음")

    def _set_same_folder(self, cur):
        if bool(SETTINGS["same_folder_current"]) != cur:
            SETTINGS["same_folder_current"] = cur
            log.info("설정 same_folder_current=%s", cur)

    # ---- 탐색기에게 넘겨 열 확장자 (0.9.134)
    def _exp_fill(self, select=None):
        lw = self.exp_list
        lw.clear()
        rh = lw.fontMetrics().height() + 6   # 빌드 3 사용자 '줄 간격 좁게' (전 약 30px)
        user = norm_exts(SETTINGS["explorer_exts"])
        for e in user:   # 사용자가 등록한 것 먼저 (지울 수 있음)
            it = QtWidgets.QListWidgetItem(e)
            it.setData(Qt.UserRole, e)
            it.setSizeHint(QtCore.QSize(0, rh))
            lw.addItem(it)
            if e == select:
                lw.setCurrentItem(it)
        for e in sorted(SCRIPT_EXTS - set(user)):   # 기본 = 흐리게, 고를 수 없음
            it = QtWidgets.QListWidgetItem(f"{e}   ({T('기본')})")
            it.setFlags(Qt.ItemIsEnabled)
            it.setForeground(QtGui.QBrush(QtGui.QColor(128, 128, 128)))
            it.setToolTip(T("기본으로 들어 있는 확장자 (지울 수 없음)"))
            it.setSizeHint(QtCore.QSize(0, rh))
            lw.addItem(it)
        h = rh
        lw.setFixedHeight(min(16, max(lw.count(), 4)) * h + 2 * lw.frameWidth() + 4)
        self._exp_sync_btn()

    def _exp_sync_btn(self):
        self.exp_del.setEnabled(bool(self.exp_list.selectedItems()))

    def _exp_add(self):
        new = norm_exts(self.exp_in.text())
        if not new:
            return
        user = norm_exts(SETTINGS["explorer_exts"])
        added = [e for e in new if e not in user and e not in SCRIPT_EXTS]
        SETTINGS["explorer_exts"] = " ".join(user + added)
        log.info("탐색기 넘김 확장자 등록 %s (이미 있음 %s) → %s", added, [e for e in new if e not in added], SETTINGS["explorer_exts"])
        self.exp_in.clear()
        self._exp_fill(select=(added or new)[-1])

    def _exp_del(self):
        gone = [it.data(Qt.UserRole) for it in self.exp_list.selectedItems() if it.data(Qt.UserRole)]
        if not gone:
            return
        SETTINGS["explorer_exts"] = " ".join(e for e in norm_exts(SETTINGS["explorer_exts"]) if e not in gone)
        log.info("탐색기 넘김 확장자 삭제 %s → %r", gone, SETTINGS["explorer_exts"])
        self._exp_fill()

    def _font_pt(self):
        return float(SETTINGS["ui_font_pt"] or i18n.base_pt())

    def _font_sync(self):
        cur = SETTINGS["ui_font"] or i18n.font_family()
        self.font_cb.blockSignals(True)
        self.font_cb.setCurrentFont(QtGui.QFont(cur))
        self.font_cb.blockSignals(False)
        self.font_pt.setText(memo.size_text(self._font_pt()))

    def _set_font(self, fam):
        if fam and fam == (SETTINGS["ui_font"] or ""):
            return
        if fam == i18n.font_family():
            fam = ""   # 기본 글꼴을 고르면 '기본' 으로 (언어 바꾸면 따라가게)
        SETTINGS["ui_font"] = fam
        log.info("설정 글꼴 = %r", fam or "(기본)")
        self._apply_font()
        self._font_sync()

    def _set_font_pt(self, pt):
        pt = 0 if not pt else round(max(5.0, min(36.0, float(pt))), 1)
        if pt and abs(pt - i18n.base_pt()) < 0.05:
            pt = 0   # 윈도우 기본과 같으면 '기본' 으로 저장
        if pt != (SETTINGS["ui_font_pt"] or 0):
            SETTINGS["ui_font_pt"] = pt
            log.info("설정 글자 크기 = %s (0 = 기본 %.1fpt)", pt, i18n.base_pt())
            self._apply_font()
        self._font_sync()

    def _apply_font(self):
        app = QtWidgets.QApplication.instance()
        apply_ui_font(app)
        self.main.setStyleSheet(self.main.styleSheet())   # 스타일 다시 계산 → 크기 바뀐 글자로 줄 높이 다시
        self.setStyleSheet(self.main.styleSheet())
        for w in app.topLevelWidgets():
            if w.isVisible():
                w.updateGeometry()
                w.update()

    def _sub(self, lay, text):
        l = QtWidgets.QLabel(text)
        l.setObjectName("favLabel")
        lay.addSpacing(6)
        lay.addWidget(l)

    # ---- 페이지
    def _p_general(self, lay):
        m = self.main
        form = QtWidgets.QFormLayout()
        self.lang = QtWidgets.QComboBox()
        self.lang.addItem(T("윈도우 언어 따름") + f"  ({dict(i18n.LANGS).get(i18n.windows_lang(), 'English')})", None)
        for code, name in i18n.LANGS:
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(SETTINGS["lang"])))
        self.lang.currentIndexChanged.connect(lambda i: m.set_language(self.lang.itemData(i)))
        lr = QtWidgets.QHBoxLayout()   # 0.9.152 (사용자 11/26): 언어 옆 [번역 고치기…] — 사용자 번역 폴더(lang_user)
        lr.addWidget(self.lang)
        fixb = QtWidgets.QPushButton(T("번역 고치기…"))
        fixb.clicked.connect(lambda *_: m.open_translation_fix(self))
        lr.addWidget(fixb)
        lr.addStretch(1)
        form.addRow(T("언어 (Language)"), lr)
        self.theme = QtWidgets.QComboBox()
        for mode, label in THEMES:   # 0.9.166 빌드 4: Nord 포함
            self.theme.addItem(label, mode)
        self.theme.setCurrentIndex(max(0, self.theme.findData(SETTINGS["theme_mode"])))
        self.theme.currentIndexChanged.connect(lambda i: (m.set_theme_mode(self.theme.itemData(i)), self.setStyleSheet(m.styleSheet())))
        form.addRow(T("화면 테마"), self.theme)
        # 0.9.133 (사용자 11/12 '전체 폰트 크기 조절 + 폰트 설정'): 바꾸면 바로 적용, 일부(설정 창 왼쪽 목록 등)는 창을 다시 열면
        # 빌드 2 (사용자 '한 줄에, 리스트 클 필요 없음, % 말고 폰트 사이즈로 — 메모 창 − 10 + 처럼'): 글꼴 [목록] 크기 − [9] + [기본으로]
        fr = QtWidgets.QHBoxLayout()
        fr.setSpacing(4)
        self.font_cb = QtWidgets.QFontComboBox()
        self.font_cb.setEditable(True)   # 이름을 쳐서 찾기
        self.font_cb.setMaxVisibleItems(20)
        self.font_cb.setFixedWidth(200)
        self.font_cb.setToolTip(T("화면 글꼴 — 이름을 쳐서 찾을 수 있음"))
        fr.addWidget(self.font_cb)
        fr.addSpacing(14)
        fr.addWidget(QtWidgets.QLabel(T("글자 크기")))
        fg = "#d6dbe1" if SETTINGS["dark"] else "#3a4652"

        def step_btn(kind, tip, d):   # 메모 창 글자 크기와 같은 모양 (memo.fmt_icon)
            x = QtWidgets.QToolButton()
            x.setIcon(memo.fmt_icon(kind, fg, sz=memo.ICON))
            x.setIconSize(QtCore.QSize(memo.ICON, memo.ICON))
            x.setAutoRaise(True)
            x.setFocusPolicy(Qt.NoFocus)
            x.setFixedSize(24, memo.BTN)
            x.setToolTip(tip)
            x.clicked.connect(lambda *_: self._set_font_pt(self._font_pt() + d))
            return x
        fr.addWidget(step_btn("minus", T("글자 작게"), -1))
        self.font_pt = QtWidgets.QLineEdit()
        self.font_pt.setToolTip(T("글자 크기 (pt) — 숫자를 치고 Enter"))
        self.font_pt.setAlignment(Qt.AlignCenter)
        self.font_pt.setFixedSize(36, memo.BTN - 6)
        self.font_pt.setStyleSheet("QLineEdit{border:1px solid #9aa0a6; border-radius:4px; background:transparent;}")
        self.font_pt.setValidator(QtGui.QDoubleValidator(5, 36, 1))
        self.font_pt.returnPressed.connect(lambda: self._set_font_pt(float(self.font_pt.text() or i18n.base_pt())))
        fr.addWidget(self.font_pt)
        fr.addWidget(step_btn("plus_small", T("글자 크게"), +1))
        fr.addSpacing(10)
        fdef = QtWidgets.QPushButton(T("기본으로"))
        fdef.setToolTip(T("언어별 기본 글꼴·윈도우 기본 크기로 (한국어 = 맑은 고딕 9, 윈도우 탐색기와 같음)"))
        fr.addWidget(fdef)
        fr.addStretch(1)
        self._font_sync()
        self.font_cb.currentFontChanged.connect(lambda f: self._set_font(f.family()))
        fdef.clicked.connect(lambda *_: (self._set_font(""), self._set_font_pt(0)))
        form.addRow(T("글꼴"), fr)
        lay.addLayout(form)
        # 0.9.158 빌드 2~5 (사용자 11/28 '가벼운 모드 찾기 쉽게' → '맨 위로 올리고 따로 구분' → 빌드 5 '언어·테마·글꼴 아래로'):
        # 설정 ▸ 검색 '빠른 검색 색인 사용' 의 반대값
        c = self._card(lay, T("가볍게 쓰기"))
        self._check(c, "lite_mode", T("가볍게 쓰기 — 빠른 검색 색인을 끄고 메모리를 덜 씀 (전체 검색은 느려짐)"),
                    lambda: not SETTINGS["search_index"], lambda: m.set_search_index(not SETTINGS["search_index"]),
                    T("색인은 항목 100만 개에 메모리 약 110MB 입니다. 끄면 전체 검색이 그때그때 검색 범위를 직접 훑습니다. 다시 켜면 저장된 색인을 바로 불러오고 뒤에서 새로 훑습니다."))
        # 0.9.126 사용자 '정리해 달라 — Ctrl+= 밑 두 개만 해당되는데 다음 줄과 안 나뉘어 헷갈림': 주제별 상자로 묶음
        c = self._card(lay, T("우클릭 메뉴"))   # 0.9.171 빌드 1 기다리지 않는 우클릭 — 되돌리기 스위치
        g3 = QtWidgets.QButtonGroup(self)
        self.ctx_wait_radio = {}
        for val, lbl in ((False, T("윈도우 메뉴를 기다렸다 한 번에 띄움 (기본) — 5초 넘게 멈추면 4Dir 메뉴")),
                         (True, T("예전처럼 윈도우 메뉴가 다 뜰 때까지 기다림"))):
            r = QtWidgets.QRadioButton(lbl)
            r.setChecked(bool(SETTINGS["ctx_menu_wait"]) == val)
            r.toggled.connect(lambda on, val=val: on and self._set_ctx_wait(val))
            g3.addButton(r)
            c.addWidget(r)
            self.ctx_wait_radio[val] = r
        # 0.9.172 빌드 5 (12/7 사용자 '이전버전처럼 4dir 만 먼저 넣는 옵션을 넣고 옵션을 꺼라 쓰고 싶은 사람만 키게')
        qf = self._set(c, "ctx_quick_menu", T("윈도우 메뉴가 늦으면(1.5초 넘음) 4Dir 메뉴를 먼저 띄움"),
                       T("쉬었다 우클릭할 때 1~3초 걸리는 PC 에서 바로 메뉴를 보고 싶을 때 켜세요. 윈도우 메뉴는 4Dir 메뉴 맨 아래 '윈도우 메뉴 보기' 로 엽니다."))
        c.removeWidget(qf)
        c.insertWidget(c.indexOf(self.ctx_wait_radio[False]) + 1, qf)   # 첫 선택지(기본) 바로 밑 — 그 선택지의 하위 옵션
        qf.setStyleSheet("QCheckBox { margin-left: 18px; }")
        qf.setEnabled(not SETTINGS["ctx_menu_wait"])
        self.ctx_wait_radio[False].toggled.connect(qf.setEnabled)
        kh = self._set(c, "ctx_keep_helpers", T("우클릭 메뉴 도우미 붙잡아 두기 (메모리 약 100MB 더 씀)"),   # 0.9.172 빌드 10
                  T("사진·그림판·PowerToys·VS Code 같은 우클릭 항목은 도우미 프로그램이 따로 뜨고, 잠깐 안 쓰면 꺼집니다.") + "\n"
                  + T("켜 두면 4Dir 가 도우미를 붙잡아 두어, 쉬었다 우클릭해도 메뉴가 빨리 뜹니다 (예: 4.5초 → 0.8초)."))
        kh.setEnabled(not SETTINGS["ctx_menu_wait"])   # 예전 방식은 메뉴 스레드를 안 써서 붙잡기 없음
        self.ctx_wait_radio[False].toggled.connect(kh.setEnabled)
        row = QtWidgets.QHBoxLayout()   # 0.9.171 빌드 2 우클릭 메뉴 항목 끄기 (4Dir 안에서만)
        self.ctx_ext_btn = QtWidgets.QPushButton(T("우클릭 메뉴 항목 고르기…"))
        self.ctx_ext_btn.setToolTip(T("우클릭 메뉴에 붙은 다른 프로그램 항목을 4Dir 에서만 끕니다 (윈도우 탐색기는 그대로)"))
        self.ctx_ext_btn.clicked.connect(lambda *_: open_ctx_ext_dialog(self))
        row.addWidget(self.ctx_ext_btn)
        row.addStretch(1)
        c.addLayout(row)
        c = self._card(lay, T("창"))
        self._check(c, "allow_multi", T("창 여러 개 열기 허용"), lambda: SETTINGS["allow_multi"], m.toggle_multi,
                    T("끄면 4Dir 는 하나만 실행되고, 다시 실행하면 기존 창이 앞으로 나옵니다"))
        row = QtWidgets.QHBoxLayout()   # 0.9.162 빌드 8 토론 #25 알림 자리
        row.addWidget(QtWidgets.QLabel(T("알림 자리")))
        cb = QtWidgets.QComboBox()
        for k, lbl in NOTICE_POS:
            cb.addItem(lbl, k)
        cb.setCurrentIndex(max(0, cb.findData(NoticeBox.mode())))
        cb.setToolTip(T("복원·새 버전 같은 알림이 뜨는 곳입니다.\n구석에 뜨는 알림은 칸 위에 떠서 파일 목록이 밀리지 않습니다"))

        def notice_pos(_i, cb=cb):
            SETTINGS.data["notice_pos_set"] = True   # 0.9.166 빌드 2: 직접 고름 — 옛 기본 옮기기에서 빼기
            SETTINGS["notice_pos"] = cb.currentData()
            log.info("설정 창: 알림 자리 = %s", SETTINGS["notice_pos"])
            for w in WINDOWS:
                w.notice_box.apply_mode()
            self.main.show_notice(T("알림은 여기에 뜹니다"))
        cb.currentIndexChanged.connect(notice_pos)
        row.addWidget(cb)
        row.addStretch(1)
        c.addLayout(row)
        self.notice_pos_cb = cb
        self._set(c, "close_confirm", T("마지막 창을 닫을 때 확인 묻기"),
                  T("닫기 단추나 Alt+F4 로 4Dir 를 끌 때 '4Dir 를 닫을까요?' 를 묻습니다. 창이 여러 개면 마지막 창에서만 묻습니다"))
        self._check(c, "resume_after_reboot", T("재부팅 후 다시 열기 (켜 둔 채 윈도우를 끄면 다음 로그인 때)"),
                    lambda: SETTINGS["resume_after_reboot"], lambda: SETTINGS.__setitem__("resume_after_reboot", not SETTINGS["resume_after_reboot"]))
        self._check(c, "private_mode", T("기록 안 남기기 — 열었던 폴더·탭을 저장하지 않고, 켤 때마다 처음 폴더로"),
                    lambda: SETTINGS["private_mode"], m.toggle_private,
                    T("켜면 지금까지 저장된 창 상태와 자동 기록도 지웁니다. 즐겨찾기·메모·설정은 그대로입니다"))
        c = self._card(lay, T("상단 도구줄"))   # 0.9.128 (사용자 11/10) — 상단 줄 빈 곳 우클릭과 같음
        d = QtWidgets.QLabel(T("보일 항목만 체크 (보기·도구 메뉴와 설정 톱니는 항상 보임). 상단 줄 빈 곳 우클릭으로도 바꿀 수 있음"))
        d.setWordWrap(True)
        c.addWidget(d)
        for k, name in m.top_items():
            self._check(c, "top_" + k, name, lambda k=k: m.top_item_shown(k), lambda k=k: m.toggle_top_item(k))
        c = self._card(lay, T("탭"))
        self._set(c, "hide_single_tab", T("탭이 하나면 탭 줄 숨기기 (새 탭: Ctrl+T)"))
        self._set(c, "tab_multirow", T("탭이 넘치면 여러 줄로"), T("끄면 한 줄 + 좌우 화살표"))
        row = QtWidgets.QHBoxLayout()   # 0.9.127 최대 줄 수
        row.setContentsMargins(22, 0, 0, 0)
        row.addWidget(QtWidgets.QLabel(T("최대 줄 수")))
        cb = QtWidgets.QComboBox()
        for n in (0, 2, 3, 4, 5, 6, 8):
            cb.addItem(T("자동 (계속 늘어남)") if n == 0 else T("탭 {0}줄").format(n), n)
        cb.setCurrentIndex(max(0, cb.findData(int(SETTINGS["tab_max_rows"] or 0))))
        cb.setToolTip(T("정한 줄 수를 넘으면 그 줄 수만 보이고 오른쪽 ▲▼(또는 휠)로 넘깁니다"))
        cb.currentIndexChanged.connect(lambda _i, cb=cb: self.main.set_tab_max_rows(cb.currentData()))
        row.addWidget(cb)
        row.addStretch(1)
        c.addLayout(row)
        self.tab_max_cb = cb
        # 0.9.162 빌드 6 토론 #23: 새 탭으로 열 폴더
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(T("새 탭(Ctrl+T)으로 열 폴더")))
        cb = QtWidgets.QComboBox()
        cb.addItem(T("지금 폴더 (기본)"), "")
        cb.addItem(T("홈"), "home")   # 0.9.162 빌드 10
        cb.addItem(T(THIS_PC), THIS_PC)
        cb.addItem(T("폴더 지정"), "dir")
        ed = QtWidgets.QLineEdit()
        ed.setPlaceholderText(T("폴더 경로"))
        ed.setLayoutDirection(Qt.LeftToRight)
        br = QtWidgets.QPushButton(T("찾아보기…"))
        br.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        d0 = SETTINGS["new_tab_dir"]
        cb.setCurrentIndex(max(0, cb.findData(d0 if d0 in ("", "home", THIS_PC) else "dir")))
        ed.setText(d0 if d0 not in ("", "home", THIS_PC) else "")
        row.addWidget(cb)
        row.addWidget(ed, 1)
        row.addWidget(br)
        c.addLayout(row)

        def nt_save(*_):
            k = cb.currentData()
            if k == "dir":
                p = ed.text().strip().strip('"')
                SETTINGS["new_tab_dir"] = os.path.normpath(p) if p else ""
            else:
                SETTINGS["new_tab_dir"] = k
            ed.setVisible(k == "dir")
            br.setVisible(k == "dir")
            log.info("설정 창: 새 탭 폴더 = %r", SETTINGS["new_tab_dir"])

        def nt_browse():
            d = QtWidgets.QFileDialog.getExistingDirectory(self, T("새 탭으로 열 폴더 고르기"), ed.text() or os.path.expanduser("~"))
            if d:
                ed.setText(os.path.normpath(d))
                nt_save()
        cb.currentIndexChanged.connect(nt_save)
        ed.editingFinished.connect(nt_save)
        br.clicked.connect(lambda *_: nt_browse())
        ed.setVisible(cb.currentData() == "dir")
        br.setVisible(cb.currentData() == "dir")
        self.new_tab_cb, self.new_tab_ed = cb, ed
        # 0.9.125 사용자 '이 문장 이해가 안 된다': 체크 한 줄 → 제목 + 둘 중 고르기 · 0.9.126 상자로 따로
        c = self._card(lay, T("Ctrl+= 누르면 옆 칸에도 지금 폴더 열기"))
        g = QtWidgets.QButtonGroup(self)
        self.same_folder_radio = {}
        for cur, lbl in ((False, T("옆 칸에 새 탭을 만들어 열기 (기본)")), (True, T("옆 칸에서 보고 있던 탭을 이 폴더로 바꾸기"))):
            r = QtWidgets.QRadioButton(lbl)
            r.setChecked(bool(SETTINGS["same_folder_current"]) == cur)
            r.toggled.connect(lambda c_, cur=cur: c_ and self._set_same_folder(cur))
            g.addButton(r)
            c.addWidget(r)
            self.same_folder_radio[cur] = r
        c = self._card(lay, T("즐겨찾기 줄"))
        self._set(c, "show_favbar", T("즐겨찾기 줄 보이기"), T("끄면 즐겨찾기 줄이 통째로 사라집니다. 다시 켜려면: 보기 → 즐겨찾기 줄 보이기"))
        self._set(c, "keep_favbar", T("메뉴줄을 접어도 즐겨찾기 줄은 보이기"))
        c = self._card(lay, T("상태줄"))   # 0.9.180 이슈 #35
        self._set(c, "show_pane_status", T("칸 아래 상태줄 보이기 (항목 수·선택한 수)"), T("끄면 칸마다 아래쪽 'N개 항목 · N개 항목 선택함' 줄이 사라집니다. 다시 켜려면: 보기 → 하단 상태줄 보이기"))
        c = self._card(lay, T("보기 방식 (자세히·아이콘 등)"))   # 0.9.126 사용자 '전체 통일 옵션이 없다'
        g2 = QtWidgets.QButtonGroup(self)
        self.view_scope_radio = {}
        cur_scope = view_scope()
        for key, lbl in (("folder", T("폴더마다 기억 — 그 폴더에서 바꾼 보기·정렬을 다음에도 그대로")),
                         ("pane", T("칸마다 따로 — 칸에서 바꾼 보기가 그 칸의 모든 폴더에")),
                         ("all", T("모든 칸·폴더 같게 — 한 곳에서 바꾸면 전부 같은 보기"))):
            r = QtWidgets.QRadioButton(lbl)
            r.setChecked(key == cur_scope)
            r.toggled.connect(lambda c_, key=key: c_ and self._set_view_scope(key))
            g2.addButton(r)
            c.addWidget(r)
            self.view_scope_radio[key] = r
        c = self._card(lay, T("도움말"))
        self._set(c, "tooltips", T("풍선 도움말(툴팁) 보이기 — 단추에 마우스를 올리면 설명"))
        self._sub(lay, T("윈도우"))   # 0.9.109
        # 0.9.120 빌드 2 (사용자 11/10): 두 방식 칸을 다 보여 주고, 이 윈도우에 안 맞는 칸은 흐리게(눌러 볼 수는 있음 — 시험용).
        # 맨 위 체크 = 켜면 이 윈도우에 맞는 방식, 끄면 둘 다 끊음
        self.win_info = QtWidgets.QLabel()
        self.win_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.win_info)
        self._check(lay, "win_e", T("Win+E 를 누르면 탐색기 대신 4Dir 열기"), m.winE_on, lambda: (m.toggle_winE(), self._pt_state()),
                    T("켜면 이 윈도우에 맞는 방식으로 연결, 끄면 두 방식 모두 끊습니다 — 이 사용자 계정에만 적용"))

        def section(title):
            box = QtWidgets.QFrame()
            box.setObjectName("winEBox")
            box.setStyleSheet("#winEBox{border:1px solid rgba(128,128,128,90); border-radius:6px;}")
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(10, 8, 10, 8)
            hr = QtWidgets.QHBoxLayout()
            t = QtWidgets.QLabel(title)
            f = t.font()
            f.setBold(True)
            t.setFont(f)
            hr.addWidget(t)
            tag = QtWidgets.QLabel()
            hr.addWidget(tag)
            hr.addStretch(1)
            bl.addLayout(hr)
            lay.addWidget(box)
            return box, bl, tag

        # ---- 기본 방식 (24H2 이하)
        self.reg_box, rl, self.reg_tag = section(T("기본 방식 — 윈도우 11 24H2 이하"))
        d = QtWidgets.QLabel(T("윈도우 설정(레지스트리)에 'Win+E = 4Dir' 를 적어 둡니다. 따로 설치할 것이 없습니다."))
        d.setWordWrap(True)
        rl.addWidget(d)
        r = QtWidgets.QHBoxLayout()
        self.reg_st = QtWidgets.QLabel()
        r.addWidget(self.reg_st, 1)
        self.reg_btn = QtWidgets.QPushButton()
        self.reg_btn.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        self.reg_btn.clicked.connect(lambda *_: (m.reg_toggle(), self._pt_state()))
        r.addWidget(self.reg_btn)
        rl.addLayout(r)

        # ---- PowerToys 방식 (26H2 이상)
        self.pt_box, bl, self.pt_tag = section(T("PowerToys 방식 — 윈도우 11 26H2 이상"))
        why = QtWidgets.QLabel(T("윈도우 11 26H2 부터는 윈도우가 Win+E 를 다른 프로그램에 넘기는 기본 방식을 막습니다. "
                                 "그래서 마이크로소프트의 무료 도구 PowerToys 의 '키보드 관리자'가 Win+E 를 받아 4Dir 를 엽니다."))
        why.setWordWrap(True)
        bl.addWidget(why)
        self.pt_rows = {}
        for key, label in (("inst", T("PowerToys 설치")), ("kbm", T("키보드 관리자(Keyboard Manager) 켜기")), ("link", T("Win+E → 4Dir 연결"))):
            r = QtWidgets.QHBoxLayout()
            st = QtWidgets.QLabel()
            r.addWidget(st, 1)
            b = QtWidgets.QPushButton()
            b.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
            r.addWidget(b)
            bl.addLayout(r)
            self.pt_rows[key] = (st, b, label)
        self.pt_rows["inst"][1].setText(T("PowerToys 받기"))
        self.pt_rows["inst"][1].clicked.connect(lambda *_: QtGui.QDesktopServices.openUrl(QtCore.QUrl(ptlink.STORE_URL)))
        self.pt_rows["kbm"][1].setText(T("키보드 관리자 켜러 가기"))
        self.pt_rows["kbm"][1].setToolTip(T("PowerToys 설정의 Keyboard Manager 화면을 엽니다 — 'Keyboard Manager 켜기'를 켜 주세요"))
        self.pt_rows["kbm"][1].clicked.connect(lambda *_: (ptlink.open_kbm_settings(), QtCore.QTimer.singleShot(4000, self._pt_state)))
        self.pt_rows["link"][1].setToolTip(T("PowerToys 키보드 관리자에 'Win+E → 4Dir 새 창'을 넣습니다 (원래 설정은 보관). 넣는 값은 이 PC 의 4Dir 위치로 정해집니다"))
        self.pt_rows["link"][1].clicked.connect(lambda *_: (m.pt_toggle(), self._pt_state()))
        gb = QtWidgets.QHBoxLayout()
        g = QtWidgets.QPushButton("🖼 " + T("그림 안내 (손으로 설정하는 법)"))
        g.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        g.clicked.connect(lambda *_: (m.open_pt_guide(self), self._pt_state()))
        gb.addWidget(g)
        rf = QtWidgets.QPushButton(T("상태 다시 보기"))
        rf.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        rf.clicked.connect(lambda *_: self._pt_state())
        gb.addWidget(rf)
        gb.addStretch(1)
        bl.addLayout(gb)
        self._pt_state()

    def _pt_state(self):
        """윈도우 버전 · 두 방식 칸 상태 — 이 윈도우에 맞는 칸은 진하게(✔ 이 PC), 안 맞는 칸은 흐리게(그래도 눌러 볼 수 있음)"""
        txt, build = ptlink.windows_info()
        use_pt = self.main.winE_method() == "pt"
        self.win_info.setText(T("현재 윈도우: {0}").format(txt))
        if "win_e" in self.checks:
            self.checks["win_e"].setChecked(self.main.winE_on())
        for box, tag, fit in ((self.reg_box, self.reg_tag, not use_pt), (self.pt_box, self.pt_tag, use_pt)):
            # 빌드 3 사용자: 흐리게·'필요 없음' 빼고, 안 맞는 칸엔 언제 쓰는지만
            if fit:
                tag.setText("✔ " + T("이 PC 에 맞는 방식"))
                tag.setStyleSheet("color:#1e8e3e; font-weight:bold;")
            else:
                tag.setText(T("— 기본 방식이 안 되면 이 방법을 쓰세요") if box is self.pt_box else "")   # 기본 칸은 제목에 이미 '24H2 이하
                tag.setStyleSheet("")
        on = winhook.ours()
        self.reg_st.setText(("✅ " + T("연결됨 — Win+E 를 누르면 4Dir 새 창")) if on else ("⬜ " + T("연결 안 됨")))
        self.reg_btn.setText(T("끊기") if on else T("연결"))
        inst = ptlink.exe_path() is not None
        kbm = ptlink.kbm_enabled() if inst else None
        lk = inst and ptlink.linked()
        states = {"inst": inst, "kbm": inst and kbm is not False, "link": lk}
        for key, (st, b, label) in self.pt_rows.items():
            ok = states[key]
            st.setText(("✅ " if ok else "⬜ ") + label)
            if key == "link":
                b.setText(T("끊기") if ok else "⚡ " + T("지금 연결"))
                b.setVisible(inst)
            else:
                b.setVisible(not ok and (key == "inst" or inst))
        if lk and not ptlink.running():
            self.pt_rows["link"][0].setText(self.pt_rows["link"][0].text() + "  ·  ⚠ " + T("PowerToys 를 실행해야 동작합니다"))

    def _p_list(self, lay):
        self._sub(lay, T("표시"))
        self._opt(lay, "show_ext", T("파일 확장명"))
        self._opt(lay, "show_hidden", T("숨긴 항목"))
        self._opt(lay, "checkboxes", T("항목 확인란"))
        self._opt(lay, "thumbnails", T("그림 미리보기 (아이콘 보기)"))
        self._set(lay, "list_full_names", T("목록 보기: 긴 이름도 줄이지 않고 전부 보이기"))   # 0.9.166 빌드 4 토론 #29
        self._set(lay, "dim_inactive", T("선택 안 된 칸 바탕을 다른 색으로"))   # 0.9.166 빌드 4 이슈 #26
        self._check(lay, "preview_dock", T("미리보기 창을 4Dir 창 오른쪽 칸에 붙이기 (끄면 따로 창)"), lambda: SETTINGS["preview_dock"],
                    lambda: self.main.set_preview_dock(not SETTINGS["preview_dock"]))   # 0.9.147
        self._check(lay, "breadcrumb", T("경로를 버튼으로 (브레드크럼)"), lambda: SETTINGS["breadcrumb"], self.main.toggle_breadcrumb)
        self._sub(lay, T("정렬·묶기"))
        self._opt(lay, "date_folders_first", T("날짜 정렬 때 폴더를 위로 모으기"))
        self._opt(lay, "date_groups", T("날짜별로 묶기 (오늘·어제·이번 주…)"))
        self._opt(lay, "type_groups", T("형식별로 묶기 (폴더·JPG·PNG…)"), T("날짜별 묶기와 둘 중 하나만 — 자세히 보기에서"))
        self._sub(lay, T("형식·그림"))
        self._opt(lay, "type_chips", T("형식 단추 줄 ([전체][JPG][PSD]…)"), T("목록 위 단추를 누르면 그 형식만 보임 (Ctrl+누르기 = 여러 개)"))
        self._opt(lay, "chips_global", T("  형식 단추를 맨 위 한 줄로 — 모든 칸에 같이 적용"), T("끄면 칸마다 따로 단추 줄"))
        self._opt(lay, "chip_counts", T("  형식 단추에 개수 표시"))
        self._opt(lay, "type_badges", T("그림 미리보기에 형식 딱지 (PSD·PNG·GIF…)"), T("보통 아이콘 이상에서"))
        self._opt(lay, "folder_covers", T("폴더 표지 — 폴더 안 첫 그림을 겹쳐 보기"), T("아이콘 보기에서, 네트워크 드라이브 제외"))
        cd = QtWidgets.QLabel(T("*.max 는 파랑, 오늘 바뀐 파일은 빨강처럼 규칙에 맞는 파일 글자색을 바꿉니다"))   # 0.9.155 빌드 2 (사용자 11/27): 도구 메뉴에만 있던 것 설정에도 — 설명 위, 단추 아래
        cd.setWordWrap(True)
        lay.addSpacing(4)
        lay.addWidget(cd)
        crow = QtWidgets.QHBoxLayout()
        crow.setContentsMargins(0, 0, 0, 0)
        cb_ = QtWidgets.QPushButton(T("파일 색 규칙…"))
        cb_.setMinimumWidth(220)   # 0.9.156 빌드 1 (사용자 11/27 '눈에 잘 안 띔 — 테두리 칠하고 길게')
        cb_.setStyleSheet("QPushButton{border:2px solid palette(highlight); border-radius:5px; padding:5px 18px; font-weight:bold;}"
                          "QPushButton:hover{background:palette(highlight); color:palette(highlighted-text);}")
        cb_.clicked.connect(lambda: self.main.edit_color_rules(self))
        crow.addWidget(cb_)
        crow.addStretch(1)
        lay.addLayout(crow)
        self.color_rules_btn = cb_
        lay.addSpacing(4)
        self._set(lay, "folder_size", T("폴더 크기 계산 (크기 칸 — 네트워크 드라이브 제외)"))
        return False

    def _p_action(self, lay):
        """0.9.156 빌드 2 (사용자 11/27 '파일 목록쪽 복잡 — 카테고리 하나 더'): 누르고 굴리고 열 때 — 파일 목록에서 옮김"""
        self._sub(lay, T("마우스"))
        self._set(lay, "empty_click_up", T("빈 곳을 더블클릭하면 상위 폴더로"))
        self._set(lay, "smooth_scroll", T("부드러운 스크롤 — 휠 한 칸에 한 줄씩 미끄러지듯 움직임"))   # 0.9.152 빌드 3 토론 #18
        row = QtWidgets.QHBoxLayout()   # 0.9.155 토론 #18 '휠 한 칸에 몇 줄'
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QtWidgets.QLabel(T("휠 한 칸에 움직일 줄 수")))
        sp = QtWidgets.QSpinBox()
        sp.setRange(1, 10)
        sp.setValue(wheel_rows())
        sp.setToolTip(T("목록 보기에서는 세로 줄 수 (옆으로 넘김)"))
        sp.valueChanged.connect(lambda v: (SETTINGS.__setitem__("wheel_rows", int(v)), log.info("설정 wheel_rows=%s", v)))
        row.addWidget(sp)
        row.addStretch(1)
        lay.addLayout(row)
        self.wheel_sp = sp
        self._sub(lay, T("열기"))
        self._set(lay, "arc_browse", T("압축 파일(ZIP·7Z·RAR…)을 두 번 누르면 4Dir 안에서 폴더처럼 열기"))   # 빌드 20
        # 0.9.134 (사용자 11/12): 4Dir 에서 열면 실행이 붙잡히는 파일 → 탐색기에게 넘겨 열 확장자 더하기 (빌드 없이)
        # 빌드 2 (사용자 '한 줄에 하나씩 목록, 입력칸 + 등록, 목록에서 골라 삭제')
        d = QtWidgets.QLabel("※ " + T("4Dir 에서 두 번 눌러도 안 열리거나 한참 뒤에 열리는 파일은 탐색기에게 넘겨서 엽니다. 확장자를 등록하세요."))
        d.setWordWrap(True)
        d.setObjectName("expNote")
        d.setStyleSheet("#expNote{color:#e5484d; font-weight:bold;}")   # 빌드 3 사용자 '앞에 ※ + 빨강·연두처럼 강조' (밝게·어둡게 둘 다 읽히는 빨강)
        lay.addWidget(d)
        row = QtWidgets.QHBoxLayout()
        self.exp_in = QtWidgets.QLineEdit()
        self.exp_in.setPlaceholderText(T("예: .ps1"))
        self.exp_in.setFixedWidth(200)
        self.exp_add = QtWidgets.QPushButton(T("등록"))
        self.exp_del = QtWidgets.QPushButton(T("삭제"))
        row.addWidget(self.exp_in)
        row.addWidget(self.exp_add)
        row.addWidget(self.exp_del)
        row.addStretch(1)
        lay.addLayout(row)
        self.exp_list = QtWidgets.QListWidget()
        self.exp_list.setFixedWidth(300)
        self.exp_list.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        lay.addWidget(self.exp_list)
        self.exp_in.returnPressed.connect(self._exp_add)
        self.exp_add.clicked.connect(lambda *_: self._exp_add())
        self.exp_del.clicked.connect(lambda *_: self._exp_del())
        sc = QtGui.QShortcut(QtGui.QKeySequence.Delete, self.exp_list)
        sc.setContext(Qt.WidgetShortcut)
        sc.activated.connect(self._exp_del)
        self.exp_list.itemSelectionChanged.connect(self._exp_sync_btn)
        self._exp_fill()
        self._sub(lay, T("파일 작업"))
        self._set(lay, "rename_hide_ext", T("이름 바꾸기(F2) 때 확장명 숨기기 — 이름만 고치고 확장명은 그대로"))
        row = QtWidgets.QHBoxLayout()   # 0.9.190 받은 의견
        row.addWidget(QtWidgets.QLabel(T("여러 개 고르고 F2")))
        cb = QtWidgets.QComboBox()
        self.multi_rename = cb
        for key, lbl in (("batch", "%s (%s)" % (T("이름 일괄 변경"), T("기본"))), ("explorer", T("탐색기처럼 — 이름 (1), 이름 (2)"))):
            cb.addItem(lbl, key)
        cb.setCurrentIndex(max(0, cb.findData(SETTINGS["multi_rename"])))

        def multi_rename(_i, cb=cb):
            SETTINGS["multi_rename"] = cb.currentData()
            log.info("설정 창: 여러 개 F2 = %s", SETTINGS["multi_rename"])
        cb.currentIndexChanged.connect(multi_rename)
        row.addWidget(cb)
        row.addStretch(1)
        lay.addLayout(row)
        self._set(lay, "delete_confirm", T("삭제할 때 휴지통으로 버릴지 영구 삭제할지 묻기"))   # 0.9.138 빌드 4 받은 의견
        self._sub(lay, T("새로 고침"))
        rf = QtWidgets.QLabel(T("목록 새로 고침 — 4Dir 에서 한 복사·삭제·이름 바꾸기는 언제나 바로 보입니다"))   # 0.9.139 빌드 2 사용자: 두 설정을 묶고 설명은 위에 한 줄
        rf.setWordWrap(True)
        lay.addWidget(rf)
        self._set(lay, "auto_refresh", "  " + T("탐색기 등 다른 프로그램에서 바뀐 것도 보이기"))   # 0.9.137 빌드 2 받은 의견 · 0.9.139 이슈 11
        self._set(lay, "auto_resort", "  " + T("바뀌면 다시 정렬 (윈도우 기본, 끄면 새 파일은 맨 아래, F5 로 정렬)"))   # 0.9.139 이슈 11
        self._sub(lay, T("화면 캡처"))   # 0.9.173 빌드 1 (12/8 사용자 'ShareX 처럼 우리툴에 통합')
        km = keymap.current(SETTINGS["keys"])
        hk = QtWidgets.QLabel(T("찍은 그림은 윈도우 스크린샷 폴더(사진 › 스크린샷)에 PNG 로 저장합니다.") + "\n"
                              + T("단축키: 영역 {0} · 스크롤 {1} (단축키·마우스에서 바꿈)").format(
                                  ", ".join(km.get("cap_region") or []).replace("Print", "PrtSc") or "-",
                                  ", ".join(km.get("cap_scroll") or []).replace("Print", "PrtSc") or "-"))
        hk.setWordWrap(True)
        lay.addWidget(hk)
        self._set(lay, "cap_to_pane", T("대신 지금 열린 4Dir 폴더에 저장"))   # 0.9.173 빌드 9 (기본 끔)
        self._set(lay, "cap_copy", T("찍으면 클립보드에도 복사"))
        self._set(lay, "cap_edit", T("찍은 뒤 그리기 창 열기 (펜·화살표·글자·모자이크)"))
        self._set(lay, "cap_cursor", T("마우스 커서 같이 찍기"))
        self._set(lay, "cap_sound", T("찍을 때 소리"))
        self._set(lay, "cap_keys_off", T("캡처 단축키 잠시 끄기"))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(T("파일 이름 앞부분")))
        pe = QtWidgets.QLineEdit(SETTINGS["cap_prefix"] or "")
        pe.setPlaceholderText(T("캡처"))
        pe.setFixedWidth(160)
        pe.textChanged.connect(lambda t: (SETTINGS.__setitem__("cap_prefix", t), log.info("설정 cap_prefix=%r", t)))
        row.addWidget(pe)
        row.addWidget(QtWidgets.QLabel(time.strftime("_%Y%m%d_%H%M%S.png")))   # 예시 (날짜_시간)
        row.addStretch(1)
        lay.addLayout(row)
        self.cap_prefix_edit = pe
        return False

    def _p_nav(self, lay):
        m = self.main
        g = QtWidgets.QButtonGroup(self)
        self.nav_radio = {}
        for on, lbl in ((False, T("칸마다 (각 칸 왼쪽, ☰ 버튼)")), (True, T("공용 (창 왼쪽 하나, 고른 칸으로 열림)"))):
            r = QtWidgets.QRadioButton(lbl)
            r.setChecked(bool(SETTINGS["side_shared"]) == on)
            r.toggled.connect(lambda c, on=on: c and (m.set_shared_side(on), self._nav_sync()))
            g.addButton(r)
            lay.addWidget(r)
            self.nav_radio[on] = r
        self.nav_vis = self._check(lay, "side_shared_visible", T("공용 탐색 창 보이기"),
                                   lambda: SETTINGS["side_shared"] and not SETTINGS["side_shared_hidden"], m.toggle_shared_visible)
        self._nav_sync()
        # 0.9.122 받은 의견: 탐색 창 즐겨찾기 — 4Dir / Windows / 둘 다
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(T("탐색 창 즐겨찾기")))
        cb = QtWidgets.QComboBox()
        self.side_favs = cb
        for key, lbl in (("both", T("둘 다 (4Dir 위 · Windows 아래)")), ("4dir", T("4Dir 즐겨찾기만")), ("windows", T("Windows 즐겨찾기만"))):
            cb.addItem(lbl, key)
        cb.setCurrentIndex(max(0, cb.findData(SETTINGS["side_favs"])))
        cb.currentIndexChanged.connect(lambda *_: set_side_favs(cb.currentData()))
        row.addWidget(cb)
        row.addStretch(1)
        lay.addLayout(row)
        self._set(lay, "side_click_expand", T("탐색 창에서 폴더를 누르면 펼치기"), T("끄면 그 폴더로 이동만"))   # 0.9.124

    def _nav_sync(self):
        self.nav_vis.setEnabled(bool(SETTINGS["side_shared"]))
        self.nav_vis.setChecked(bool(SETTINGS["side_shared"]) and not SETTINGS["side_shared_hidden"])

    def _p_vcs(self, lay):
        self._opt(lay, "svn_status", T("Git/SVN 상태 표시"))
        row = QtWidgets.QHBoxLayout()   # 0.9.189 빌드 2 이슈 #38
        row.addWidget(QtWidgets.QLabel(T("변경 없는 항목")))
        cb = QtWidgets.QComboBox()
        self.vcs_normal = cb
        for key, lbl in (("check", "✓ (%s)" % T("기본")), ("dot", T("작은 점")), ("hide", T("숨김"))):
            cb.addItem(lbl, key)
        cb.setCurrentIndex(max(0, cb.findData(SETTINGS["vcs_normal"])))
        cb.currentIndexChanged.connect(lambda *_: set_vcs_normal(cb.currentData()))
        row.addWidget(cb)
        row.addStretch(1)
        lay.addLayout(row)
        self._opt(lay, "vcs_overlay", T("버전 관리 표시 — Git·Perforce 등 (윈도우 겹침 아이콘)"))
        lay.addSpacing(8)
        self._btn(lay, T("겹침 아이콘 순서 정리 (윈도우)…"), self.main.open_overlay_order,
                  T("윈도우 겹침 아이콘(OneDrive·SVN 등)이 많아 일부가 안 보일 때 순서를 정리합니다."))

    def _p_keys(self, lay):
        return self._embed(lay, self.main.keys_panel)

    def _p_colors(self, lay):
        return self._embed(lay, self.main.colors_panel)

    def _p_search(self, lay):
        # 0.9.178 빌드 1 (12/12 사용자 '빠른 검색 색인 사용 을 맨 위로 — 제일 중요한 메뉴'): 그 체크 바로 밑에 '문서 내용 결과' 체크
        def search_panel():
            return self.main.search_panel(after_idx=lambda l: self._set(
                l, "content_search", T("전체 검색에 문서 내용 결과도 보이기 (윈도우 색인)")))   # 0.9.145 · 0.9.156 빌드 2 파일 목록에서 옮김
        return self._embed(lay, search_panel)

    def _p_backup(self, lay):
        self._gdrive_box(lay)   # 0.9.114 구글 드라이브 (선택)
        sep = QtWidgets.QFrame()
        sep.setFrameShape(QtWidgets.QFrame.HLine)
        lay.addWidget(sep)
        self._btn(lay, T("설정 내보내기 (백업 파일로 저장)…"), self.main.export_settings,
                  T("보기·단축키·즐겨찾기·창과 탭(탭 색 포함)·색 라벨·저장한 창 구성을 zip 하나로 저장합니다. 포맷 뒤 되돌리기용."))
        self._btn(lay, T("설정 가져오기 (백업 파일에서 되돌리기)…"), self.main.import_settings)

    def _gdrive_box(self, lay):
        """구글 드라이브 백업 (0.9.114, 선택 사항 — 사용자 11/6 '필수 아님 표시, 포맷하면 메모 등이 날아간다 정도로')"""
        g = QtWidgets.QGroupBox(T("구글 드라이브 자동 백업 (선택)"))
        gl = QtWidgets.QVBoxLayout(g)
        info = QtWidgets.QLabel(T("로그인하지 않아도 4Dir 는 모두 그대로 쓸 수 있습니다. 다만 설정·메모·즐겨찾기·태그는 이 PC 에만 있어서, "
                                  "윈도우를 포맷하거나 PC 를 바꾸면 사라집니다. 구글로 로그인하면 내 구글 드라이브의 4Dir 전용 숨은 공간에 "
                                  "하루 한 번 백업해 두고, 새 PC 에서 그대로 되살릴 수 있습니다. (개발자에게는 아무것도 전송되지 않습니다)"))
        info.setWordWrap(True)
        gl.addWidget(info)
        self.gd_state = QtWidgets.QLabel()
        self.gd_state.setOpenExternalLinks(True)   # 0.9.116 준비 안 된 판: 홈페이지 링크
        self.gd_state.setWordWrap(True)
        gl.addWidget(self.gd_state)
        row = QtWidgets.QHBoxLayout()
        self.gd_login = QtWidgets.QPushButton(T("구글로 로그인…"))
        self.gd_logout = QtWidgets.QPushButton(T("연결 끊기"))
        self.gd_now = QtWidgets.QPushButton(T("지금 백업"))
        self.gd_restore = QtWidgets.QPushButton(T("구글 드라이브에서 되살리기…"))
        for b, fn in ((self.gd_login, self.main.gdrive_login), (self.gd_logout, self.main.gdrive_logout),
                      (self.gd_now, lambda: self.main.gdrive_backup(manual=True)), (self.gd_restore, self.main.gdrive_restore)):
            b.clicked.connect(lambda *_, fn=fn: fn())
            row.addWidget(b)
        row.addStretch(1)
        gl.addLayout(row)
        self.gd_auto = QtWidgets.QCheckBox(T("하루 한 번 자동 백업 (최근 10개 보관)"))
        self.gd_auto.setChecked(bool(SETTINGS["gdrive_auto"]))
        self.gd_auto.toggled.connect(lambda on: (SETTINGS.__setitem__("gdrive_auto", on), log.info("구글 드라이브 자동 백업 %s", on)))
        gl.addWidget(self.gd_auto)
        lay.addWidget(g)
        self.main.gdrive_changed.connect(self._gdrive_refresh)
        self._gdrive_refresh()

    def _gdrive_refresh(self, *_):
        try:
            ready = gdrive.client(BIN_DIR) is not None
            mail = gdrive.account() if ready else ""
            busy = bool(getattr(self.main, "_gd_busy", None))
        except RuntimeError:
            return
        if not ready:   # 0.9.116 (사용자 11/7): 소스로 받은 판 등 → 공식 배포판을 받으라고 안내
            st = T("구글 백업은 홈페이지에서 받은 4Dir 에서 쓸 수 있습니다.") + f' <a href="{SITE_URL}">{SITE_URL.rstrip("/")}</a>'
        elif not mail and not gdrive._cred_read():
            st = T("연결 안 됨")
        else:
            last = SETTINGS["gdrive_last"]
            st = T("연결됨: {0}").format(mail or "?") + "   ·   " + (
                T("마지막 백업: {0}").format(time.strftime("%Y-%m-%d %H:%M", time.localtime(last))) if last else T("아직 백업 없음"))
        if busy:
            st += "   ·   " + str(self.main._gd_busy)
        self.gd_state.setText(st)
        on = ready and bool(gdrive._cred_read())
        self.gd_login.setVisible(ready and not on)
        for b in (self.gd_logout, self.gd_now, self.gd_restore, self.gd_auto):
            b.setVisible(on)
        for b in (self.gd_login, self.gd_logout, self.gd_now, self.gd_restore):
            b.setEnabled(not busy)

    def _p_about(self, lay):
        m = self.main
        v = QtWidgets.QLabel(f"4Dir v{QE_VERSION}  " + T("(빌드 {0})").format(QE_BUILD) + "  ·  "
                             + (T("Microsoft Store 판") if datadir.PACKAGED else T("웹 다운로드(zip) 판")))   # 0.9.150 빌드 2 사용자 11/25
        vf = v.font()
        vf.setPointSizeF(vf.pointSizeF() + 2)
        v.setFont(vf)
        lay.addWidget(v)
        wv = QtWidgets.QLabel(T("윈도우: {0}").format(ptlink.windows_info()[0]))   # 0.9.120 사용자: 윈도우 버전을 4Dir 에서 바로
        wv.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(wv)
        # 후원 버튼은 v0.9.106 부터 왼쪽 카테고리 아래 (모든 페이지에서 보임)
        if SITE_URL:   # 홈페이지 - 4dir.net (링크)
            host = SITE_URL.split("//", 1)[-1].strip("/")
            hp = QtWidgets.QLabel(T("홈페이지") + f' - <a href="{SITE_URL}">{host}</a>')
            hp.setObjectName("homeLink")
            hp.setTextFormat(Qt.RichText)
            hp.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
            hp.linkActivated.connect(lambda *_: open_link(SITE_URL, "홈페이지"))
            lay.addWidget(hp)
        if SUPPORT_EMAIL:   # 0.9.138 빌드 1 (사용자 11/16: 툴에 메일 주소가 없어 바로 못 보냄)
            ml = QtWidgets.QLabel(T("메일") + f' - <a href="mailto:{SUPPORT_EMAIL}">{SUPPORT_EMAIL}</a>')
            ml.setObjectName("mailLink")
            ml.setTextFormat(Qt.RichText)
            ml.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.TextSelectableByMouse)
            ml.linkActivated.connect(lambda *_: m.mail_support())
            lay.addWidget(ml)
        lay.addSpacing(6)
        upd_row = QtWidgets.QHBoxLayout()
        b_upd = QtWidgets.QPushButton(T("새 버전 확인"))
        b_upd.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        self.upd_result = QtWidgets.QLabel()   # 0.9.125 결과를 누른 자리에도 (사용자 '응??')
        self.upd_result.setObjectName("updResult")
        self.upd_result.setTextFormat(Qt.RichText)
        self.upd_result.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.upd_result.linkActivated.connect(lambda url: open_link(url, "새 버전"))

        def show_result(text, page, lbl=self.upd_result):
            import html as _h
            t = _h.escape(text)
            if page:
                t += f'  <a href="{_h.escape(page)}">{_h.escape(T("받으러 가기"))}</a>'
            lbl.setText(t)
        b_upd.clicked.connect(lambda *_: start_update_check(m, manual=True, report=show_result))
        upd_row.addWidget(b_upd)
        upd_row.addWidget(self.upd_result, 1)
        lay.addLayout(upd_row)
        self._check(lay, "update_check", T("시작할 때 새 버전 확인 (하루 한 번)"), lambda: SETTINGS["update_check"],
                    lambda: SETTINGS.__setitem__("update_check", not SETTINGS["update_check"]))
        self._sub(lay, T("도움말"))
        gb = QtWidgets.QPushButton("📖 " + T("사용법"))   # 0.9.126 사용자: 네이버 초록 · 크게 · 0.9.138 빌드 3: … 뺌
        gb.setObjectName("guideBtn")
        gb.setCursor(Qt.PointingHandCursor)
        gb.setStyleSheet("QPushButton#guideBtn{background:#03C75A; color:#ffffff; font-weight:bold; font-size:14px; border:none;"
                         " border-radius:6px; padding:10px 28px;} QPushButton#guideBtn:hover{background:#02b350;}")
        gb.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        gb.clicked.connect(lambda *_: m.open_guide())
        self.guide_btn = gb
        lay.addWidget(gb)
        self._sub(lay, T("문제가 있을 때"))
        if SUPPORT_EMAIL:
            self._btn(lay, T("메일 보내기"), m.mail_support)
        self._btn(lay, T("문제 보고용 로그 저장"), m.save_report)   # 0.9.138 빌드 2 사용자: 정보 페이지 단추 글자 간단히 (… · 괄호 설명 뺌)
        self._btn(lay, T("로그 폴더 열기"), lambda: open_data_dir(LOG_DIR))


# 화면 색상은 ui_parts.build_style(SETTINGS[theme 또는 theme_dark]) 로 만든다 (보기 > 색상 설정에서 변경)


class DblClickLabel(QtWidgets.QLabel):
    """더블클릭 신호가 있는 글자 칸 (0.9.138 빌드 3: CPU 사용량 → 작업 관리자)"""
    doubleClicked = QtCore.Signal()

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        # 0.9.144 빌드 1 (사용자 11/22): 마우스를 올려도 반응이 없어 누를 수 있는 줄 모름 → 손 모양 + 옅은 바탕
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setStyleSheet("QLabel{padding:1px 6px;border-radius:4px;}"
                           "QLabel:hover{background:rgba(128,128,128,0.22);}")

    # 0.9.144 빌드 2 (사용자 11/22 '눌렀는데 반응이 없냐'): 버튼처럼 보이니 한 번 눌러도 열림.
    # 두 번 누르면 두 번째 누름은 건너뜀(두 번 열지 않게). 신호 이름은 그대로 둠.
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            ev.accept()
            if getattr(self, "_skip_rel", False):
                self._skip_rel = False
            elif self.rect().contains(ev.position().toPoint()):
                self.doubleClicked.emit()
            return
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._skip_rel = True
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)


class SearchSig(QtCore.QObject):
    ev = QtCore.Signal(str, object)   # 색인 작업 스레드 → 화면 (kind, info)


def drive_list():
    """[(드라이브, 표시이름, 기본 색인 여부)] — 로컬+NTFS/ReFS 만 기본 켬"""
    out = []
    k = ctypes.windll.kernel32
    kinds = {2: T("이동식"), 3: T("로컬"), 4: T("네트워크"), 5: "CD"}
    for d in os.listdrives():
        t = k.GetDriveTypeW(d)
        vol, fs = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(32)
        ok = k.GetVolumeInformationW(d, vol, 64, None, None, None, fs, 32) if t != 4 else 0   # 네트워크는 응답 대기 피함
        on = t == 3 and ok and fs.value.upper() in ("NTFS", "REFS")
        out.append((d, f"{d}  {vol.value}  [{kinds.get(t, '?')}{(' ' + fs.value) if fs.value else ''}]", bool(on)))
    return out


def default_search_roots():
    """0.9.158 (사용자 11/28 '라이트 — 기본 색인 범위 좁히기', 실측 736만 개 색인 = 메모리 약 805MB):
    처음 쓰는 사람 = 사용자 폴더(바탕 화면·문서·다운로드 등)만 켬, 드라이브는 목록에만(꺼짐).
    이미 색인 저장본이 있는 사람(전부터 쓰던 사람) = 예전 기본(로컬 NTFS 드라이브 켬) — 업데이트로 검색 범위가 줄지 않게"""
    old_user = os.path.exists(os.path.join(DATA_DIR, "index", "index.bin"))
    drives = [{"path": d, "on": bool(default_on and old_user)} for d, _label, default_on in drive_list()]
    if old_user:
        log.info("검색 범위 기본: 전부터 쓰던 사람 → 로컬 드라이브 %s", [r["path"] for r in drives if r["on"]])
        return drives
    home = os.path.normpath(os.path.expanduser("~"))
    log.info("검색 범위 기본: 처음 → 사용자 폴더만 %s (드라이브는 꺼 둠)", home)
    return [{"path": home, "on": True}] + drives


# ================================================================ 메인 창
class PreviewPane(QtWidgets.QFrame):
    """오른쪽 미리보기 창 (v0.9.58, 사용자 요청 — 자세히 보기에서도 그림을 크게).
    지금 칸에서 고른 파일 하나를 크게: 그림 파일(.max·.psd 포함)은 미리보기(thumbs, 뒤 스레드), 나머지는 큰 아이콘 + 정보.
    선택이 바뀔 때만 120ms 묶어 다시 그림(유휴 시 타이머 없음). 숨겨져 있으면 아무것도 안 함."""
    PX = 512   # 미리보기 요청 크기 (창에 맞춰 줄여 그림, 2배 넘게는 안 늘림)

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setObjectName("previewPane")
        self.setMinimumWidth(160)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)
        self.pic = QtWidgets.QLabel()
        self.pic.setAlignment(Qt.AlignCenter)
        self.pic.setMinimumHeight(120)
        self.pic.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Expanding)
        self.sep = QtWidgets.QFrame()   # 0.9.117 빌드 2: 미리보기와 정보 사이 가는 선
        self.sep.setFrameShape(QtWidgets.QFrame.HLine)
        self.sep.setFrameShadow(QtWidgets.QFrame.Plain)
        self.sep.setStyleSheet("QFrame{color:palette(midlight);}")
        self.name = QtWidgets.QLabel()
        self.name.setWordWrap(True)
        self.name.setTextFormat(Qt.PlainText)
        self.name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.name.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        f = self.name.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() + 1.5)
        self.name.setFont(f)
        self.info = QtWidgets.QLabel()   # 0.9.117 빌드 2: '이름표 | 값' 표 (사용자: 정신없으니 가독성 좋게)
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.RichText)
        self.info.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._rows = []
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        # 0.9.129 (사용자 11/10 '형식마다 따로 말고 같게'): 가운데 칸 + 양옆 공용 ◀ ▶ (폴더의 모든 파일)
        self.center = QtWidgets.QVBoxLayout()
        self.center.setContentsMargins(0, 0, 0, 0)
        self.center.setSpacing(6)
        self.center.addWidget(self.pic, 1)
        self.zview = imginspect.View()   # GIF·동영상 장면 = 그림 미리보기와 같은 캔버스 (휠 확대·끌기)
        self.zcanvas = imginspect.Canvas(self.zview)
        self.zcanvas.setCursor(Qt.OpenHandCursor)
        self.zcanvas.setToolTip(T("휠 = 확대·축소, 끌기 = 이동"))
        self.zcanvas.setVisible(False)
        self.center.addWidget(self.zcanvas, 1)
        self.zbar = QtWidgets.QWidget()
        zl = QtWidgets.QHBoxLayout(self.zbar)
        zl.setContentsMargins(0, 0, 0, 0)
        zl.setSpacing(3)
        for b in imginspect.zoom_buttons(self.zview, self.zcanvas):
            zl.addWidget(b)
        zl.addStretch(1)
        self.zbar.setStyleSheet(imginspect.PREVIEW_STYLE)
        self.zbar.setVisible(False)
        mid = QtWidgets.QHBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(3)
        self.f_prev = QtWidgets.QToolButton()
        self.f_next = QtWidgets.QToolButton()
        for b, txt, tip, d in ((self.f_prev, "◀", T("이전 파일 (←)"), -1), (self.f_next, "▶", T("다음 파일 (→)"), 1)):
            b.setObjectName("navBtn")
            b.setText(txt)
            b.setToolTip(tip)
            b.setFixedSize(16, 40)   # 0.9.153 빌드 4 (사용자 11/26 '버튼 사이즈 작게'): 22x64 → 16x40
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(imginspect.PREVIEW_STYLE)
            b.clicked.connect(lambda _=False, d=d: self._go(d))
            sp = b.sizePolicy()
            sp.setRetainSizeWhenHidden(True)   # 한쪽이 숨어도 내용 폭·위치 그대로
            b.setSizePolicy(sp)
            b.setVisible(False)
        # 0.9.129 빌드 4 (사용자 'gif 와 png 에서 위치가 다르다 — 항상 고정'): 단추는 창 위에 띄워 높이 40% 자리 고정(_place_nav),
        # 자리는 그림 칸 옆만 비움 — 칸으로 넣으면 아래 재생 조작줄까지 좁아져 좁은 창에서 장면 막대가 짓눌림(qe182 실측 38px)
        mid.addSpacing(self.NAV_W)
        mid.addLayout(self.center, 1)
        mid.addSpacing(self.NAV_W)
        for b in (self.f_prev, self.f_next):
            b.setParent(self)
        # 0.9.186 (사용자 12/17 '화살표는 다음 파일, < > 는 다음 프레임'): ← → = 이전/다음 파일, , . = 한 장면 (GIF·동영상, 빌드 2: < > 는 Shift 를 눌러야 해서 , . 로)
        # ← → 범위: 따로 창 = 그 창 어디서든 / 오른쪽 칸에 붙임 = 미리보기 안에 초점이 있을 때만 (파일 목록의 ← → 를 안 뺏게)
        self._arrow_sc = []
        for k, d in ((Qt.Key_Left, -1), (Qt.Key_Right, 1)):
            sc = QtGui.QShortcut(QtGui.QKeySequence(k), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda d=d: self._arrow(d))
            self._arrow_sc.append(sc)
        self._frame_sc = []
        for k, d in ((Qt.Key_Comma, -1), (Qt.Key_Period, 1)):
            sc = QtGui.QShortcut(QtGui.QKeySequence(k), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(lambda d=d: self._gif_step(d))
            sc.setEnabled(False)
            self._frame_sc.append(sc)
        QtWidgets.QApplication.instance().focusChanged.connect(self._arrow_focus)
        # 0.9.132 빌드 5: 폴더 미리보기에서 고른 파일을 보는 중 → 맨 위 '◀ 폴더 목록으로' (스크롤 위치 그대로 돌아감)
        self._fold = None        # {"w": 숨겨 둔 폴더 미리보기, "key": 폴더 키, "paths": 순서, "k": 지금}
        self._fold_reuse = None  # 돌아갈 때 다시 붙일 폴더 미리보기
        self.btn_fold = QtWidgets.QPushButton()
        self.btn_fold.setObjectName("foldBack")
        self.btn_fold.setCursor(Qt.PointingHandCursor)
        self.btn_fold.setToolTip(T("폴더 미리보기 목록으로 돌아가기 (Esc)"))
        self.btn_fold.clicked.connect(self._fold_back)
        self.btn_fold.setVisible(False)
        lay.addWidget(self.btn_fold, 0, Qt.AlignLeft)
        sc = QtGui.QShortcut(QtGui.QKeySequence(Qt.Key_Escape), self)
        sc.setContext(Qt.WidgetWithChildrenShortcut)
        sc.activated.connect(lambda: self._fold is not None and self._fold_back())
        lay.addLayout(mid, 1)
        lay.addWidget(self.zbar)   # 확대 줄·재생 조작줄은 ◀ ▶ 아래 창 전체 폭 (좁은 창에서 장면 막대가 짓눌리지 않게)
        # 0.9.128 (사용자 11/10): 그림을 여러 개 고르면 아래에 고른 그림 썸네일 줄 — 누르거나 ←→ 로 위 큰 그림이 바뀜
        self.film = QtWidgets.QListWidget()
        self.film.setObjectName("previewFilm")
        self.film.setViewMode(QtWidgets.QListView.IconMode)
        self.film.setFlow(QtWidgets.QListView.LeftToRight)
        self.film.setWrapping(False)
        self.film.setMovement(QtWidgets.QListView.Static)
        self.film.setIconSize(QtCore.QSize(self.FILM_PX, self.FILM_PX))
        self.film.setGridSize(QtCore.QSize(self.FILM_PX + 10, self.FILM_PX + 10))
        self.film.setFixedHeight(self.FILM_PX + 30)   # 아래 가로 스크롤 막대 자리 포함
        self.film.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.film.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.film.setVisible(False)
        self.film.currentRowChanged.connect(self._film_pick)
        self.film_items = []   # [(경로, mtime, 이름)] 지금 썸네일 줄
        self.film_k = 0
        self.gifbar = self._build_gifbar()   # 빌드 17: GIF 장면 조작 (galleryV8 참고)
        lay.insertWidget(lay.indexOf(self.zbar) + 1, self.gifbar)
        self.extra = None   # 0.9.116 형식별 미리보기 (코드·글꼴·소리·PSD 레이어·엑셀) — 고를 때마다 새로 만들고 버림
        self.extra_lay = QtWidgets.QVBoxLayout()
        self.extra_lay.setContentsMargins(0, 0, 0, 0)
        self.center.addLayout(self.extra_lay, 0)
        lay.addWidget(self.film)   # 0.9.129 그림 화면 아래
        lay.addWidget(self.sep)
        lay.addWidget(self.name)
        self.name.setVisible(False)   # 0.9.153 빌드 3 (사용자 11/26 '밑에 부분 한줄로'): 이름은 정보 줄 맨 앞에 굵게 — 따로 줄 안 씀
        lay.addWidget(self.info)
        self.btn_inspect = QtWidgets.QPushButton(T("🔍 그림 자세히 보기 (확대·스포이트)"))   # 0.9.116 #1 #2
        self.btn_inspect.setVisible(False)
        self.btn_inspect.clicked.connect(self._open_inspect)
        lay.addWidget(self.btn_inspect, 0, Qt.AlignHCenter)
        self.btn_seq = QtWidgets.QPushButton(T("▶ 연번 그림 재생"))   # 0.9.116 #3
        self.btn_seq.setVisible(False)
        self.btn_seq.clicked.connect(lambda: self.cur and open_tool(sequence.open_player, self.window(), os.path.dirname(self.cur[0]), self.cur[0]))
        lay.addWidget(self.btn_seq, 0, Qt.AlignHCenter)
        lay.addStretch(0)
        self.cur = None      # (경로, mtime) — 지금 보여주는 그림 파일
        self.src = None      # 지금 그림 (QPixmap, 창 크기 바뀌면 다시 맞춤)
        self.movie = None    # 움직이는 GIF 재생 (v0.9.64, 사용자 요청) — 고른 파일이 바뀌거나 창이 숨으면 멈추고 버림
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self.refresh)
        # 0.9.154 '내용만 보기' 때 숨길 것 — 0.9.156 빌드 4 (사용자 11/27 '영상·GIF 는 슬라이드 바가 있어야, 확장자마다 정해야 되냐'):
        #   재생 줄(▶·막대·편집)은 '재생 중인 것'이면 형식 상관없이 남기고, 장면 띠·장면 글자·용량 경고만 숨김
        self._bare_ws = (self.sep, self.info, self.zbar, self.gif_strip, self.gif_lbl, self.gif_warn, self.film, self.btn_inspect, self.btn_seq)
        for w in self._bare_ws:
            w.installEventFilter(self)
        if self.bare():
            QtCore.QTimer.singleShot(0, self._apply_bare)

    def shown_path(self):
        """0.9.175 빌드 10 토론 #33: 지금 미리보기 중인 파일·폴더 하나 (없거나 사라졌으면 None)"""
        p = getattr(self, "_shown", None)
        return p if p and os.path.exists(p) else None

    _DBL_SKIP = (QtWidgets.QAbstractButton, QtWidgets.QAbstractSlider, QtWidgets.QLineEdit, QtWidgets.QComboBox,
                 QtWidgets.QAbstractSpinBox, QtWidgets.QScrollBar, QtWidgets.QTabBar)

    def _hook_dbl(self):
        """0.9.175 빌드 10 토론 #33: 미리보기 안 그림·이름 등은 더블클릭을 스스로 받아 버림(Canvas 실측) → 가로채서 열기.
        단추·막대·입력칸·글자 편집 칸(단어 고르기)·목록(장면 띠)은 원래대로"""
        hooked = self.__dict__.setdefault("_dbl_hooked", set())
        for wd in [self] + self.findChildren(QtWidgets.QWidget):
            k = id(wd)
            if k in hooked or isinstance(wd, self._DBL_SKIP):
                continue
            par = wd.parentWidget()
            if isinstance(par, (QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit, QtWidgets.QAbstractItemView)) or isinstance(wd, (QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit, QtWidgets.QAbstractItemView)):
                continue
            wd.installEventFilter(self)
            hooked.add(k)

    def mouseDoubleClickEvent(self, ev):
        """0.9.175 빌드 10 토론 #33: 미리보기 내용 더블클릭 = 그 파일 열기 (폴더는 그 폴더로 이동)"""
        p = self.shown_path()
        if ev.button() != Qt.LeftButton or not p:
            return super().mouseDoubleClickEvent(ev)
        self._open_shown()

    def _open_shown(self):
        p = self.shown_path()
        if not p:
            return
        main = self.main if self.main in WINDOWS else next(iter(WINDOWS), None)
        if os.path.isdir(p):
            log.info("미리보기 → 폴더 열기 %s", p)
            if main is not None and main.pane() is not None:
                main.pane().go(p)
        else:
            log.info("미리보기 → 파일 열기 %s", p)
            open_file(p)

    def _open_with_shown(self):
        """연결 프로그램 고르기 (윈도우 '연결 프로그램' 창) — 뒤 스레드에서 (창이 뜰 때까지 화면 안 굳게)"""
        p = self.shown_path()
        if not p:
            return
        log.info("미리보기 → 연결 프로그램 고르기 %s", p)
        try:   # 4Dir(앞에 있는 창)가 띄우는 OpenWith.exe 창이 앞으로 나올 수 있게 (안 넘기면 창이 안 보이고 남음 — 뒤 프로세스로 시험 실측)
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass

        def run():
            try:
                from win32com.shell import shell as _sh, shellcon as _sc
                _sh.ShellExecuteEx(fMask=_sc.SEE_MASK_INVOKEIDLIST | _sc.SEE_MASK_FLAG_NO_UI, lpVerb="openas", lpFile=p, nShow=1)
            except Exception as ex:
                log.warning("연결 프로그램 창 실패 %s: %s", p, ex)
        threading.Thread(target=run, name="openas", daemon=True).start()

    def _reveal_shown(self):
        """해당 경로 열기: 지금 칸을 그 파일이 있는 폴더로 옮기고 그 파일을 고름"""
        p = self.shown_path()
        main = self.main if self.main in WINDOWS else next(iter(WINDOWS), None)
        if not p or main is None or main.pane() is None:
            return
        d = os.path.dirname(p.rstrip("\\")) or p
        log.info("미리보기 → 해당 경로 열기 %s", p)
        main.pane().view().navigate(d, select=os.path.basename(p.rstrip("\\")))

    def contextMenuEvent(self, ev):
        """0.9.147: 붙인 칸·따로 창 같은 메뉴 — 따로 창으로 떼기 / 4Dir 창에 붙이기, 항상 위(따로 창일 때), 닫기
        0.9.175 빌드 10 토론 #33: 맨 위에 열기 · 연결 프로그램 · 해당 경로 열기 (미리보기 중인 것이 하나일 때)"""
        m = QtWidgets.QMenu(self)
        main = self.main if self.main in WINDOWS else next(iter(WINDOWS), None)
        if main is None:
            return
        sp = self.shown_path()
        if sp:
            m.addAction(T("열기"), self._open_shown)
            if os.path.isfile(sp):
                m.addAction(T("연결 프로그램…"), self._open_with_shown)
            m.addAction(T("해당 경로 열기"), self._reveal_shown)
            a = m.addAction(T("윈도우 탐색기에서 열기"), lambda p=sp: (log.info("미리보기 → 윈도우 탐색기에서 열기 %s", p), reveal_in_explorer(p)))   # 0.9.179 빌드 3 사용자 건의 12/14
            a.setEnabled(os.path.exists(sp))   # 압축 안·휴대폰 항목은 탐색기로 못 엶
            m.addSeparator()
        if SETTINGS["preview_dock"]:
            m.addAction(T("따로 창으로 떼기"), lambda: main.set_preview_dock(False))
        else:
            m.addAction(T("4Dir 창 오른쪽에 붙이기"), lambda: main.set_preview_dock(True))
            a = m.addAction(T("항상 위에 표시"), lambda: PREVIEW_WIN._toggle_top(not SETTINGS["preview_top"]))
            a.setCheckable(True)
            a.setChecked(bool(SETTINGS["preview_top"]))
        m.addSeparator()
        a = m.addAction(T("내용만 보기 (도구·정보 숨김)"), lambda: self.set_bare(not self.bare()))   # 0.9.154 빌드 1
        a.setCheckable(True)
        a.setChecked(bool(self.bare()))
        m.addSeparator()
        m.addAction(T("미리보기 닫기") + "\tAlt+P", lambda: main.set_preview(False))
        m.exec(ev.globalPos())

    def _bare_key(self):
        """0.9.156 빌드 5: 칸 미리보기면 preview_bare(머리줄 단추), 따로 창·오른쪽 칸이면 preview_bare_win(우클릭) — 서로 따로 기억"""
        a = self.parentWidget()
        while a is not None:
            if getattr(a, "is_preview_slot", False):
                return "preview_bare"
            a = a.parentWidget()
        return "preview_bare_win"

    def bare(self):
        return bool(SETTINGS[self._bare_key()])

    def set_bare(self, on, save=True):
        """0.9.154 빌드 1 (사용자 11/26 '실제 내용만 보이고 나머지 다 숨기는 옵션'): 그림·글 내용만 — 아래 정보 줄·확대 줄·재생 줄·
        썸네일 줄·형식별 도구(그림 도구·찾기 칸) 숨김, ◀ ▶ 는 마우스가 미리보기 위에 있을 때만. 칸 미리보기 머리줄은 남김(빌드 2)"""
        on = bool(on)
        if save:
            SETTINGS[self._bare_key()] = on   # 0.9.156 빌드 5 칸 / 따로 창 따로
        log.info("미리보기 내용만 보기 %s", "켬" if on else "끔")
        self._apply_bare()
        if not on:   # 형식마다 보일 것(확대 줄·재생 줄·정보)을 다시 정하게
            self.cur = None
            self.refresh()
            if self.movie is not None:   # 0.9.156 빌드 4: 재생 중이면 refresh 가 바로 끝나 숨긴 줄이 안 돌아오던 것
                self.gifbar.setVisible(True)
                self.gif_lbl.setVisible(True)
                self.gif_strip.setVisible(self.gif_strip.count() > 0)
                self.gif_warn.setVisible(not getattr(self, "gif_seekable", True))
                if self.zcanvas.isVisible():
                    self.zbar.setVisible(True)
                log.info("내용만 보기 끔 — 재생 중이라 재생 줄·확대 줄 되돌림 (장면 띠 %d장)", self.gif_strip.count())
        for w in WINDOWS if self._bare_key() == "preview_bare" else ():   # 칸 머리줄 단추는 칸 미리보기 설정만
            for p in getattr(w, "panes", []):
                b = getattr(p, "bare_btn", None)
                if b is not None and b.isChecked() != on:
                    b.blockSignals(True)
                    b.setChecked(on)
                    b.blockSignals(False)

    def _apply_bare(self):
        on = self.bare()
        self._bare_shown = on
        self.setAttribute(Qt.WA_Hover, True)
        for w in (self.sep, self.info):
            w.setVisible(not on)
        if on:   # 0.9.156 빌드 4: 재생 줄(gifbar)은 남김 — 안의 장면 띠·글자만
            for w in (self.zbar, self.gif_strip, self.gif_lbl, self.gif_warn, self.film, self.btn_inspect, self.btn_seq):
                w.setVisible(False)
        if self.extra is not None and hasattr(self.extra, "set_bare"):
            try:
                self.extra.set_bare(on)
            except Exception:
                log.exception("형식별 미리보기 내용만 보기 실패")
        self._upd_nav()

    def enterEvent(self, ev):
        super().enterEvent(ev)
        if self.bare():
            self._upd_nav()

    def leaveEvent(self, ev):
        super().leaveEvent(ev)
        if self.bare():
            self.f_prev.setVisible(False)
            self.f_next.setVisible(False)

    def schedule(self, main=None):
        try:   # 0.9.118 빌드 3: 누가 다시 그리라고 했는지 (반복될 때 로그에 남김)
            import traceback as _tb
            self._last_callers = (getattr(self, "_last_callers", [])
                                  + [" <- ".join(f"{f.name}:{f.lineno}" for f in _tb.extract_stack(limit=6)[:-1])])[-4:]
        except Exception:
            pass
        if main is not None and main in WINDOWS + [self.main]:
            self.main = main   # 빌드 18: 마지막으로 쓴 4Dir 창의 고른 파일을 보여 줌
        if self.isVisible() and not self.window().isMinimized():   # 빌드 18: 최소화한 미리보기 창은 안 그림 (되살리면 다시)
            self.timer.start()

    def showEvent(self, ev):
        super().showEvent(ev)
        thumbs_service().ready.connect(self._on_ready, Qt.UniqueConnection)
        self.refresh()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()
        if hasattr(self, "f_prev"):
            self._place_nav()

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self._stop_movie()
        self._drop_extra()   # 0.9.116 숨으면 소리 재생 등도 멈춤

    # 0.9.116: 형식별 미리보기 모듈 (can_handle(path) · make_widget(path, parent)). 처음 쓸 때 불러옴 (시작 속도 그대로)
    EXTRA_MODS = ("folderprev", "arcprev", "pdfprev", "fontprev", "audioprev", "xlsxprev", "codeview", "imginspect")   # 0.9.121 PDF 직접 그림   # 0.9.117 폴더 = 안 그림·개수·크기   # 빌드 4: 그림도 창 안에서 확대·스포이트
    KEEP_PIC = ()   # 그림(윈도우 미리보기)은 그대로 두고 아래에 붙일 모듈 (PSD 는 0.9.186 부터 imginspect = PNG 와 같은 화면)

    def _drop_extra(self):
        w, self.extra = self.extra, None
        self._extra_key = None
        if w is not None:
            if hasattr(w, "stop"):   # 폴더 세기 등 뒤 작업 멈춤
                w.stop()
            self.extra_lay.removeWidget(w)
            w.hide()
            w.deleteLater()
        lay = self.center
        lay.setStretchFactor(self.pic, 1)
        lay.setStretchFactor(self.extra_lay, 0)
        self.pic.setVisible(True)

    def _try_extra(self, path):
        """형식별 미리보기가 맡으면 위젯을 붙이고 True"""
        import importlib
        for name in self.EXTRA_MODS:
            if name == "imginspect" and not OPTS["thumbnails"]:
                continue
            try:
                mod = importlib.import_module(name)
            except ImportError:
                continue
            try:
                if not mod.can_handle(path):
                    continue
                t0 = time.time()
                if name == "imginspect":
                    pv = self.main.pane().view() if self.main.pane() else None
                    sq = (lambda p=path: open_tool(sequence.open_player, self.window(), os.path.dirname(p), p)) \
                        if pv is not None and seq_in_view(pv, path) is not None else None
                    w = mod.make_widget(path, self, nav=self._nav_any, own_nav=False, seq=sq, size_cb=self._img_size,   # 0.9.153 빌드 4 해상도 → 아래 정보 줄
                                        edit=(lambda p: open_img_edit(p, self.window())) if imgedit.can_edit(path) else None)
                    self.btn_seq.setVisible(False)   # 0.9.118 빌드 2: 연번 재생은 색상 도구 칸 안으로
                elif name == "folderprev":
                    rw, self._fold_reuse = self._fold_reuse, None
                    if rw is not None and os.path.normcase(rw.path) == os.path.normcase(path):   # 빌드 5: 파일 보다가 돌아옴 → 숨겨 둔 것 그대로
                        w = rw
                        w.resume()
                        w.setVisible(True)
                    else:
                        if rw is not None:
                            rw.stop()
                            rw.deleteLater()
                        w = mod.make_widget(path, self, thumb=thumbs_service() if OPTS["thumbnails"] else None, open_cb=self._open_from_folder,
                                            icon_for=lambda n, d: shellops.icon_for(n, d, 16), info_cb=self._folder_count,
                                            opts=SETTINGS["folder_prev"], save_cb=SETTINGS.save,   # 0.9.132 빌드 2 하위 폴더까지·칸 수
                                            pick_cb=self._fold_open)   # 빌드 5 누르면 원래 파일 화면
                elif name == "arcprev":   # 0.9.186 빌드 5 압축 안 목록
                    w = mod.make_widget(path, self, icon_for=lambda n, d: shellops.icon_for(n, d, 16), info_cb=self._arc_count)
                else:
                    w = mod.make_widget(path, self)
            except Exception:
                log.exception("미리보기 %s 실패 %s", name, path)
                continue
            if w is None:
                continue
            log.info("미리보기 %s %s (%.0fms)", name, os.path.basename(path), (time.time() - t0) * 1000)
            self.extra = w
            self.extra_lay.addWidget(w)
            if self.bare() and hasattr(w, "set_bare"):   # 0.9.154 '내용만 보기'
                w.set_bare(True)
            keep = name in self.KEEP_PIC
            self.pic.setVisible(keep)
            lay = self.center
            lay.setStretchFactor(self.pic, 1 if keep else 0)
            lay.setStretchFactor(self.extra_lay, 2 if keep else 1)
            return keep or True
        return False

    def _set_rows(self, rows):
        """정보 표: [(이름표, 값)] → 왼쪽 회색 이름표 · 오른쪽 값 (빈 값 줄은 뺌)"""
        import html as _h
        self._rows = [(k, v) for k, v in rows if v]
        pal = self.palette()   # 이름표 = 글자색과 바탕색의 중간 (밝은·어두운 테마 둘 다)
        t, bg = pal.color(QtGui.QPalette.WindowText), pal.color(QtGui.QPalette.Window)
        dim = QtGui.QColor((t.red() + bg.red()) // 2, (t.green() + bg.green()) // 2, (t.blue() + bg.blue()) // 2).name()
        trs = "".join(f'<tr><td style="color:{dim}; padding:1px 12px 1px 0; white-space:nowrap;">{_h.escape(k)}</td>'
                      f'<td style="padding:1px 0;">{_h.escape(v)}</td></tr>' for k, v in self._rows)
        # 0.9.153 빌드 3: 한 줄 = 굵은 이름 + 회색 '종류 · 크기 · 날짜' (뜻이 뻔한 칸은 이름표 없이 값만, 좁으면 자연히 줄바꿈)
        bare = {T("종류"), T("크기"), T("해상도"), T("수정한 날짜"), T("전체 크기")}
        vals = " · ".join(_h.escape(i18n.ltr(v) if k in bare else f"{k} {i18n.ltr(v)}") for k, v in self._rows)   # 0.9.162 값 글자 순서 묶음
        nm = _h.escape(i18n.ltr(self.name.text()))
        line = (f"<b>{nm}</b>" if nm else "") + ("&nbsp;&nbsp;" if nm and vals else "") + (f'<span style="color:{dim};">{vals}</span>' if vals else "")
        if RTL and line:   # 0.9.162 오른쪽→왼쪽 화면: 이름이 영어여도 오른쪽부터
            line = f'<div dir="rtl">{line}</div>'
        self.info.setText(line)
        self.info.setToolTip(f'<table cellspacing="0" cellpadding="0">{trs}</table>' if trs else "")   # 이름표 붙은 표는 마우스 올리면

    def _img_size(self, w, h):
        """0.9.153 빌드 4 (사용자 11/26 '맨밑에 용량 옆에 해상도만'): 그림 미리보기가 읽은 해상도 → 정보 줄 크기 바로 뒤"""
        rows = [(k, v) for k, v in self._rows if k != T("해상도")]
        i = next((n + 1 for n, (k, _v) in enumerate(rows) if k == T("크기")), len(rows))
        rows.insert(i, (T("해상도"), f"{w} x {h}"))
        self._set_rows(rows)

    def _set_row(self, key, val):
        rows = list(self._rows)
        for i, (k, _v) in enumerate(rows):
            if k == key:
                rows[i] = (k, val)
                break
        else:
            rows.append((key, val))
        self._set_rows(rows)

    def _folder_count(self, files, dirs, size, state):
        """폴더 미리보기가 센 결과 → 표의 '내용'·'전체 크기' 줄"""
        tail = "" if state == 1 else ("  " + (T("(세는 중…)") if state == 0 else T("(너무 많아 여기까지만 셈)")))
        self._set_row(T("내용"), T("파일 {0}개 · 폴더 {1}개").format(f"{files:,}", f"{dirs:,}") + tail)
        self._set_row(T("전체 크기"), size_short(size) if size_short else str(size))

    def _arc_count(self, files, dirs, size):
        self._set_row(T("내용"), T("파일 {0}개 · 폴더 {1}개").format(f"{files:,}", f"{dirs:,}"))
        self._set_row(T("풀었을 때"), size_short(size) if size_short else str(size))

    def _open_from_folder(self, p):
        """폴더 미리보기에서 두 번 누름 (0.9.117): 폴더면 지금 칸에서 열고, 파일이면 기본 프로그램으로"""
        if os.path.isdir(p):
            pane = self.main.pane()
            if pane and pane.view():
                pane.view().navigate(p)
            return
        try:
            open_file(p)
        except OSError as ex:
            log.warning("폴더 미리보기 파일 열기 실패 %s: %s", p, ex)

    def _nav_any(self, d):
        """◀ ▶ · ←→ 공용 (0.9.129): 썸네일 줄 모드면 고른 그림 안, 아니면 폴더의 모든 파일 (탐색기처럼, 형식 상관없이)"""
        if self._fold is not None:   # 0.9.132 빌드 5 폴더 미리보기 목록 순서
            return self._fold_nav(d)
        if self.film_items and self.film.isVisible():
            return self._film_nav(d)
        return self._nav_file(d)

    # --- 0.9.186 ← → = 이전/다음 파일
    def event(self, ev):
        if ev.type() == QtCore.QEvent.ParentChange and getattr(self, "_arrow_sc", None):
            own = isinstance(self.window(), PreviewWindow)
            for sc in self._arrow_sc:
                sc.setContext(Qt.WindowShortcut if own else Qt.WidgetWithChildrenShortcut)
        return super().event(ev)

    def _arrow_focus(self, _old, now):
        """미리보기 안의 표·폴더 목록에서는 ← → 를 그 표가 씀 (장면 띠·썸네일 줄은 파일 넘기기)"""
        try:
            inside = now is not None and (now is self or self.isAncestorOf(now))
            on = not (inside and isinstance(now, QtWidgets.QAbstractItemView) and now not in (getattr(self, "film", None), getattr(self, "gif_strip", None)))
            for sc in self._arrow_sc:
                sc.setEnabled(on)
            if now is not None and not inside:
                imginspect._PSTATE["focus"] = False   # 목록으로 돌아갔으면 다음 그림이 초점을 가져오지 않게
        except RuntimeError:   # 끝낼 때 이미 지워진 위젯
            pass

    def _arrow(self, d):
        f = QtWidgets.QApplication.focusWidget()
        if f is not None and (f is self or self.isAncestorOf(f)):   # 지금 화면은 곧 지워짐 → 초점을 미리보기에 남겨 계속 넘길 수 있게
            canvas = f is getattr(self.extra, "canvas", self)
            self.setFocus()
            imginspect._PSTATE["focus"] = canvas
        self._go(d)

    def mousePressEvent(self, ev):
        self.setFocus()   # 붙인 칸에서 그림·영상·빈 곳을 누르면 ← → 가 파일 넘기기
        super().mousePressEvent(ev)

    def keyPressEvent(self, ev):
        """붙인 칸에 초점이 있어도 나머지 키(↑↓·Del·F2·글자)는 파일 목록이 받음"""
        pane = self.main.pane() if not isinstance(self.window(), PreviewWindow) else None
        v = pane.view() if pane else None
        if v is not None and self.hasFocus():
            QtWidgets.QApplication.sendEvent(v.view(), ev)
            return
        super().keyPressEvent(ev)

    def _go(self, d):
        r = self._nav_any(d)
        log.info("미리보기 %s 파일 → %s", "다음" if d > 0 else "이전", r)

    NAV_W = 18   # 0.9.153 빌드 4: 24 → 18 / ◀ ▶ 단추 자리 (그림 칸 양옆)

    def _upd_nav(self):
        """창 양끝 ◀ ▶ (모든 형식 같은 자리, 0.9.129 빌드 4). 맨 앞·맨 뒤면 그쪽 단추 숨김"""
        r = self._nav_any(0)
        hover_ok = not self.bare() or self.underMouse()   # 0.9.154 '내용만 보기' = 마우스 올렸을 때만
        self.f_prev.setVisible(hover_ok and bool(r) and r[0] > 0)
        self.f_next.setVisible(hover_ok and bool(r) and r[0] < r[1] - 1)
        self._place_nav()

    def _place_nav(self):
        """창 높이 40% · 양끝 (내용과 상관없이 같은 자리)"""
        m = self.layout().contentsMargins()
        y = max(m.top(), int(self.height() * 0.4) - self.f_prev.height() // 2)
        self.f_prev.move(m.left(), y)
        self.f_next.move(self.width() - m.right() - self.f_next.width(), y)
        self.f_prev.raise_()
        self.f_next.raise_()

    def _nav_file(self, d):
        """0.9.129: 지금 칸 목록 순서대로 폴더가 아닌 모든 파일 d 칸 옮겨 선택 → (순번, 전체). d=0 이면 옮기지 않음"""
        pane = self.main.pane()
        v = pane.view() if pane else None
        if v is None:
            return None
        sel = v.selected_rows()
        if len(sel) != 1:
            return None
        rows = v.model_.rows
        files = [i for i, e in enumerate(rows) if not e[1] and not is_group(e)]
        if sel[0] not in files:
            return None
        k = files.index(sel[0])
        if d:
            j = min(max(k + d, 0), len(files) - 1)
            if j != k:
                idx = v.model_.index(files[j], 0)
                v.sel.setCurrentIndex(idx, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
                v.view().scrollTo(idx)
                k = j
        return k, len(files)

    def _nav_image(self, d):
        """미리보기 그림 이전/다음 (빌드 5): 지금 칸 목록에서 그림 파일끼리 d 칸 옮겨 선택. 반환 (순번, 전체) — d=0 이면 옮기지 않음"""
        pane = self.main.pane()
        v = pane.view() if pane else None
        if v is None:
            return None
        sel = v.selected_rows()
        if len(sel) != 1:
            return None
        rows = v.model_.rows
        imgs = [i for i, e in enumerate(rows) if not e[1] and imginspect.can_open(e[0])]
        if sel[0] not in imgs:
            return None
        k = imgs.index(sel[0])
        if d:
            j = min(max(k + d, 0), len(imgs) - 1)
            if j != k:
                idx = v.model_.index(imgs[j], 0)
                v.sel.setCurrentIndex(idx, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
                v.view().scrollTo(idx)
                k = j
        return k, len(imgs)

    def _open_inspect(self):
        if self.cur:
            open_tool(imginspect.open_viewer, self.window(), self.cur[0])

    GIF_MAX = 64 * 1048576   # 이보다 큰 GIF 는 움직임 없이 첫 장만 (메모리·CPU)
    GIF_SEEK_MAX = 24 * 1048576   # (파일 크기) 이 크기까지는 모든 장면을 기억
    GIF_CACHE_MAX = 400 * 1048576  # 0.9.118: 또는 풀어 놓은 장면 전체(장면 수 x 가로 x 세로 x 4)가 이만큼까지면 기억. 넘으면 '차례로 풀어 이동'(느린 이동)
    # 빌드 17: 윈도우 미리보기(썸네일 처리기)가 있는 문서·영상은 첫 장면/첫 쪽을 크게 (LibreOffice 없이 — 윈도우·오피스가 주는 것)
    DOC_PREVIEW = {".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".hwp", ".hwpx", ".mp4", ".mov", ".avi", ".mkv",
                   ".wmv", ".webm", ".m4v", ".fbx", ".obj", ".3mf", ".stl", ".glb", ".svg", ".heic", ".avif", ".raw", ".cr2", ".nef"}

    def _build_gifbar(self):
        """GIF 장면 조작줄: ⏮ ◀ ⏯ ▶ · 장면 막대 · 5/55 · 60ms · 이 장면 PNG 저장"""
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(2)

        def b(text, tip, fn):
            x = QtWidgets.QToolButton()
            x.setText(text)
            x.setToolTip(tip)
            x.setAutoRaise(True)
            x.clicked.connect(fn)
            row.addWidget(x)
            return x
        # 빌드 18 (사용자 11/5 참고 그림): |◀ 이전 · ▶/⏸ 재생 · ■ 정지 · ▶| 다음 — 글자 대신 직접 그린 아이콘 (비슷한 글자가 겹쳐 보이지 않게)
        self.gif_btns = {}
        for kind, tip, fn in (("prev", T("이전 장면 (멈춤)") + "   ,", lambda: self._gif_step(-1)),
                              ("play", T("재생 / 멈춤"), self._gif_toggle),
                              ("stop", T("정지 (첫 장면)"), self._gif_stop),
                              ("next", T("다음 장면 (멈춤)") + "   .", lambda: self._gif_step(+1))):
            x = b("", tip, fn)
            x.setIcon(gif_icon(kind, self._gif_fg()))
            x.setIconSize(QtCore.QSize(20, 20))
            self.gif_btns[kind] = x
        self.gif_play = self.gif_btns["play"]
        self.gif_slider = QtWidgets.QSlider(Qt.Horizontal)
        self.gif_slider.setToolTip(T("장면 고르기 (끌면 그 장면에서 멈춤)"))
        self.gif_slider.valueChanged.connect(lambda n: self._gif_seek(n))   # 빌드 22: 끌기뿐 아니라 누르기·화살표 키도 (_gif_ui 가 고칠 땐 신호 막음)
        self.gif_slider.installEventFilter(self)   # 빌드 22: 막대 아무 데나 누르면 그 자리로 (기본은 한 칸씩만)
        self.gif_slider.setMinimumWidth(60)   # 0.9.156 빌드 4·5(80→60, 좁은 따로 창에서 1x 를 덮음): 배속 단추가 생겨도 막대가 너무 좁아지지 않게
        row.addWidget(self.gif_slider, 1)
        self._speed = 1.0   # 0.9.156 빌드 4 (사용자 11/27 '영상에 배속 재생') — 다음 파일에도 이어짐
        self.gif_speed = QtWidgets.QToolButton()
        self.gif_speed.setText("1x")
        self.gif_speed.setToolTip(T("속도"))
        self.gif_speed.setAutoRaise(True)
        self.gif_speed.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        sm = QtWidgets.QMenu(self.gif_speed)
        for r in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0):
            sm.addAction(f"{r:g}x", lambda r=r: self.set_speed(r))
        self.gif_speed.setMenu(sm)
        row.addWidget(self.gif_speed)
        ap = b("", T("자동 재생 — 켜면 GIF·동영상을 고르자마자 재생, 끄면 첫 장면에서 멈춘 채"), self._toggle_autoplay)   # 빌드 28 (사용자 11/6 '유저가 선택')
        ap.setIcon(gif_icon("autoplay", self._gif_fg()))
        ap.setIconSize(QtCore.QSize(20, 20))
        ap.setCheckable(True)
        ap.setChecked(bool(SETTINGS["preview_autoplay"]))
        self.gif_btns["autoplay"] = ap
        snd = b("", T("소리 켜기/끄기"), self._toggle_sound)   # 빌드 24 동영상만 보임
        snd.setIconSize(QtCore.QSize(20, 20))
        snd.setVisible(False)
        self.gif_btns["sound"] = snd
        sv = b("", T("지금 장면을 PNG 로 저장"), self._gif_save)
        sv.setIcon(gif_icon("save", self._gif_fg()))
        sv.setIconSize(QtCore.QSize(20, 20))
        self.gif_btns["save"] = sv
        ed = b("", T("편집 — 구간 자르기·화면 자르기·크기·속도·GIF 만들기"), self._open_edit)   # 0.9.111
        ed.setIcon(gif_icon("edit", self._gif_fg()))
        ed.setIconSize(QtCore.QSize(20, 20))
        self.gif_btns["edit"] = ed
        v.addLayout(row)
        self.gif_warn = QtWidgets.QLabel(T("용량이 큰 GIF 라 장면을 옮길 때 잠깐 멈출 수 있습니다"))
        self.gif_warn.setToolTip(T("메모리를 아끼려고 처음부터 차례로 풀어서 찾아갑니다"))
        self.gif_warn.setStyleSheet("QLabel{color:#d32f2f; font-weight:bold;}")   # 0.9.118 빌드 6 (사용자: 렉 생긴다고 빨간 글씨로)
        self.gif_warn.setVisible(False)
        v.addWidget(self.gif_warn)
        self.gif_lbl = QtWidgets.QLabel()
        self.gif_lbl.setAlignment(Qt.AlignHCenter)
        v.addWidget(self.gif_lbl)
        self.gif_strip = QtWidgets.QListWidget()   # 장면 띠 (작은 그림, 누르면 그 장면)
        self.gif_strip.setViewMode(QtWidgets.QListView.IconMode)
        self.gif_strip.setFlow(QtWidgets.QListView.LeftToRight)
        self.gif_strip.setWrapping(False)
        self.gif_strip.setIconSize(QtCore.QSize(48, 48))
        # 빌드 18: 아래 가로 막대 50% 굵게 → 빌드 23 사용자 '너무 두껍다' → Windows 기본 굵기
        sb_h = self.style().pixelMetric(QtWidgets.QStyle.PM_ScrollBarExtent)
        self.gif_strip.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.gif_strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.gif_strip.setFixedHeight(48 + self.fontMetrics().height() + 16 + sb_h)   # 그림 + 장면 번호 글자가 안 잘리게
        self.gif_strip.setMovement(QtWidgets.QListView.Static)
        self.gif_strip.setToolTip(T("장면 띠 — 누르면 그 장면, 끌면 옆으로 밀림"))
        self._strip_drag = None   # 빌드 18: 끌어서 밀기 (눌렀던 x, 그때 스크롤 값, 끄는 중?)
        self.gif_strip.viewport().installEventFilter(self)
        self.gif_strip.installEventFilter(self)   # 빌드 23: 띠에 초점이 있어도 ← → 는 장면 이동 (띠 칸만 움직이던 것)
        self.gif_strip.itemClicked.connect(lambda it: self._gif_seek(it.data(Qt.UserRole)))
        v.addWidget(self.gif_strip)
        w.setVisible(False)
        return w

    def set_speed(self, r):
        """0.9.156 빌드 4: 재생 속도 (동영상 = 재생 속도, GIF = 장면 속도 %) — 다음 파일에도 이어짐"""
        self._speed = float(r)
        self.gif_speed.setText(f"{self._speed:g}x")
        self._apply_speed()
        log.info("미리보기 재생 속도 %gx", self._speed)

    def _apply_speed(self):
        m = self.movie
        r = getattr(self, "_speed", 1.0)
        try:
            if isinstance(m, QtGui.QMovie):
                m.setSpeed(int(round(r * 100)))
            elif m is not None and hasattr(m, "pl"):
                m.pl.setPlaybackRate(r)
        except Exception:
            log.exception("재생 속도 바꾸기 실패")

    def _gif_seek(self, n):
        m = self.movie
        if m is None:
            return
        if not self.gif_seekable:   # 0.9.118 (사용자: 슬라이더를 움직여도 장면이 안 움직임) — 큰 GIF 는 멈춘 뒤 차례로 풀어 이동 (끄는 동안은 0.15초 모아서)
            self._seek_target = int(n)
            if not hasattr(self, "_seek_tm"):
                self._seek_tm = QtCore.QTimer(self)
                self._seek_tm.setSingleShot(True)
                self._seek_tm.timeout.connect(self._gif_seek_slow)
            self._seek_tm.start(150)
            return
        n = max(0, min(int(n), m.frameCount() - 1))
        m.setPaused(True)
        ok = m.jumpToFrame(n)
        if not ok:   # 아직 안 지나간 장면은 바로 못 감 (GIF 는 앞에서부터 풀어야 함) → 처음부터 차례로
            steps = 0
            if m.currentFrameNumber() > n:
                m.jumpToFrame(0)
            while m.currentFrameNumber() < n and steps < 5000 and m.jumpToNextFrame():
                steps += 1
            ok = m.currentFrameNumber() == n
        log.debug("GIF 장면 이동 %s → %s (지금 %d)", n, ok, m.currentFrameNumber())
        self._gif_ui()

    def _gif_seek_slow(self):
        m = self.movie
        if m is None:
            return
        t0 = time.time()
        n = max(0, min(self._seek_target, m.frameCount() - 1))
        m.setPaused(True)
        self._seeking = True   # 지나가는 장면은 화면에 안 그림
        try:
            if m.currentFrameNumber() > n:
                m.stop()
                m.start()
                m.setPaused(True)
            steps = 0
            while m.currentFrameNumber() < n and steps < 5000 and m.jumpToNextFrame():
                steps += 1
        finally:
            self._seeking = False
        self._set_pic(m.currentPixmap())
        log.info("GIF 느린 장면 이동 → %d (지금 %d, %d장 풂, %.0fms)", n, m.currentFrameNumber(), steps, (time.time() - t0) * 1000)
        self._gif_ui()

    def _movie_keys(self):
        """, . 은 GIF·동영상일 때만 켬 (아니면 목록의 이름 찾기가 받음)"""
        for sc in self._frame_sc:
            sc.setEnabled(self.movie is not None)

    def _gif_step(self, d):
        m = self.movie
        if m is None:
            return
        if m.state() == QtGui.QMovie.Running:
            m.setPaused(True)
        if d > 0 and not self.gif_seekable:
            m.jumpToNextFrame()
        else:
            self._gif_seek((m.currentFrameNumber() + d) % max(1, m.frameCount()))
        self._gif_ui()

    def _toggle_autoplay(self):
        on = self.gif_btns["autoplay"].isChecked()
        SETTINGS["preview_autoplay"] = on
        log.info("미리보기 자동 재생 %s", "켬" if on else "끔")

    def _toggle_sound(self):
        m = self.movie
        if not isinstance(m, video.VideoMovie):
            return
        on = m.muted()   # 꺼져 있었으면 켬
        m.set_muted(not on)
        SETTINGS["video_sound"] = on
        log.info("미리보기 동영상 소리 %s", "켬" if on else "끔")
        self._gif_ui()

    def _gif_fg(self):
        return self.palette().color(QtGui.QPalette.WindowText).name()

    def _gif_stop(self):
        """■ 정지 = 멈추고 첫 장면 (빌드 18)"""
        m = self.movie
        if m is None:
            return
        m.setPaused(True)
        self._gif_seek(0)
        self._gif_ui()

    def _strip_event(self, ev):
        """장면 띠 끌어서 밀기 (빌드 18): 누르고 움직이면 가로 스크롤을 손으로 밀듯, 놓을 때 장면 이동 안 함. 안 움직이고 놓으면 그 장면"""
        t = ev.type()
        sb = self.gif_strip.horizontalScrollBar()
        if t == QtCore.QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            self._strip_drag = [ev.position().x(), sb.value(), False]
        elif t == QtCore.QEvent.MouseMove and self._strip_drag and ev.buttons() & Qt.LeftButton:
            dx = ev.position().x() - self._strip_drag[0]
            if not self._strip_drag[2] and abs(dx) >= QtWidgets.QApplication.startDragDistance():
                self._strip_drag[2] = True
                self.gif_strip.viewport().setCursor(Qt.ClosedHandCursor)
            if self._strip_drag[2]:
                sb.setValue(int(self._strip_drag[1] - dx))
                return True
        elif t == QtCore.QEvent.MouseButtonRelease and self._strip_drag:
            dragged = self._strip_drag[2]
            self._strip_drag = None
            self.gif_strip.viewport().unsetCursor()
            if dragged:
                log.debug("장면 띠 끌어 밂 → 스크롤 %d", sb.value())
                return True   # 장면 이동 안 함
        return False

    def eventFilter(self, obj, ev):
        if (ev.type() == QtCore.QEvent.MouseButtonDblClick and obj is not self and ev.button() == Qt.LeftButton
                and id(obj) in self.__dict__.get("_dbl_hooked", ()) and self.shown_path()):
            self._open_shown()   # 0.9.175 빌드 10 토론 #33
            return True
        if ev.type() == QtCore.QEvent.Show and self.bare() and obj in getattr(self, "_bare_ws", ()):
            QtCore.QTimer.singleShot(0, obj.hide)   # 0.9.154 '내용만 보기': 형식마다 다시 보이게 하는 곳이 많아 보일 때 바로 숨김
        if ev.type() == QtCore.QEvent.KeyPress and self.movie is not None and obj in (getattr(self, "gif_strip", None), getattr(self, "gif_slider", None)):
            k = ev.key()   # 빌드 23: 띠·막대에서 스페이스 = 재생/멈춤 (← → 는 0.9.186 부터 이전/다음 파일)
            if k == Qt.Key_Space and not ev.modifiers():
                self._gif_toggle()
                return True
        if getattr(self, "gif_strip", None) is not None and obj is self.gif_strip.viewport():
            if self._strip_event(ev):
                return True
        if obj is getattr(self, "gif_slider", None) and ev.type() == QtCore.QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            sl = self.gif_slider   # 누른 자리 값으로 바로 (손잡이를 누른 거면 그대로 끌기)
            opt = QtWidgets.QStyleOptionSlider()
            sl.initStyleOption(opt)
            hr = sl.style().subControlRect(QtWidgets.QStyle.CC_Slider, opt, QtWidgets.QStyle.SC_SliderHandle, sl)
            if not hr.contains(ev.position().toPoint()):
                gr = sl.style().subControlRect(QtWidgets.QStyle.CC_Slider, opt, QtWidgets.QStyle.SC_SliderGroove, sl)
                x = int(ev.position().x()) - gr.x() - hr.width() // 2
                v = QtWidgets.QStyle.sliderValueFromPosition(sl.minimum(), sl.maximum(), x, max(1, gr.width() - hr.width()))
                log.debug("장면 막대 누름 → %d", v)
                sl.setValue(v)
        return super().eventFilter(obj, ev)

    def _gif_toggle(self):
        m = self.movie
        if m is None:
            return
        m.setPaused(m.state() == QtGui.QMovie.Running)
        self._gif_ui()

    def _gif_ui(self):
        m = self.movie
        if m is None:
            return
        n, tot = m.currentFrameNumber(), m.frameCount()
        self.gif_play.setIcon(gif_icon("pause" if m.state() == QtGui.QMovie.Running else "play", self._gif_fg()))
        self.gif_slider.blockSignals(True)
        self.gif_slider.setRange(0, max(0, tot - 1))
        self.gif_slider.setValue(max(0, n))
        self.gif_slider.blockSignals(False)
        if isinstance(m, video.VideoMovie):   # 빌드 21: 장면 + 시각 + fps
            ms = int(m.currentTime() - (m._t0 or 0))   # 첫 장면을 0초로 (첫 장면이 0.032초에서 시작하는 영상도 있음)
            tm = lambda x: f"{x // 60000:02d}:{x // 1000 % 60:02d}.{x % 1000:03d}"
            # 빌드 24 (사용자 11/6 '지금 시간인지 전체 시간인지 헷갈림'): 지금 시각 / 전체 길이
            # 빌드 26 (사용자 11/6 '심플하게 49 / 92 frame'): 장면 / 전체 frame · 지금 시각 / 전체 길이 · fps (어느 언어나 같은 글자)
            self.gif_lbl.setText(f"{n + 1} / {tot} frame  ·  {tm(ms)} / {tm(int(m.duration()))}  ·  {m.display_fps()}fps")
            sb = self.gif_btns.get("sound")
            if sb is not None:
                sb.setVisible(m.has_audio())
                sb.setIcon(gif_icon("mute" if m.muted() else "sound", self._gif_fg()))
                sb.setToolTip(T("소리 켜기") if m.muted() else T("소리 끄기"))
        else:
            self.gif_lbl.setText(f"{n + 1} / {tot} frame  ·  {max(0, m.nextFrameDelay())}ms")   # 빌드 26 동영상과 같은 모양
        if self.gif_strip.count() and m.state() != QtGui.QMovie.Running:
            # 빌드 23: 띠 칸 = 장면 번호(동영상은 고르게 뽑아 칸 순서 ≠ 장면 — 전엔 28 을 눌렀는데 82 칸이 골라져 보임, 11/6 사용자)
            row = 0
            for r in range(self.gif_strip.count()):
                if (self.gif_strip.item(r).data(Qt.UserRole) or 0) <= n:
                    row = r
                else:
                    break
            if self.gif_strip.currentRow() != row:
                self.gif_strip.blockSignals(True)
                self.gif_strip.setCurrentRow(row)
                self.gif_strip.blockSignals(False)
            self.gif_strip.scrollToItem(self.gif_strip.item(row))

    def _open_edit(self):
        """0.9.111: 지금 GIF·동영상을 편집 창으로 (지금 장면에서 시작, 미리보기는 멈춤)"""
        m = self.movie
        if m is None:
            return
        path, n = m.fileName(), m.currentFrameNumber()
        try:
            m.setPaused(True)
        except Exception:
            pass
        main = self.main or next(iter(WINDOWS), None)
        open_media_edit(path, n, self.window())

    def _gif_save(self):
        m = self.movie
        if m is None:
            return
        img = m.currentImage()
        base = os.path.splitext(m.fileName())[0]
        dst, _ = QtWidgets.QFileDialog.getSaveFileName(self, T("장면 저장"), f"{base}_{m.currentFrameNumber() + 1:03d}.png", "PNG (*.png)")
        if dst:
            ok = img.save(dst, "PNG")
            log.info("GIF 장면 저장 %s 장면 %d → %s (%s)", m.fileName(), m.currentFrameNumber() + 1, dst, ok)
            self.main.show_notice((T("장면을 저장했습니다: {0}") if ok else T("⚠ 장면 저장 실패: {0}")).format(dst))

    def _gif_strip_fill(self, path):
        """장면 띠: 뒤 스레드에서 장면마다 작은 그림 → 화면 스레드로 (300장까지)"""
        self.gif_strip.clear()
        gen = self._strip_gen = getattr(self, "_strip_gen", 0) + 1
        sig = self._strip_sig

        def work():
            rd = QtGui.QImageReader(path)
            out, i = [], 0
            while i < 300:
                im = rd.read()
                if im.isNull():
                    break
                out.append(im.scaled(48, 48, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                i += 1
            try:
                sig.emit(gen, out)
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True, name="gifstrip").start()

    def _on_strip(self, gen, imgs):
        if gen != getattr(self, "_strip_gen", 0) or self.movie is None:
            return
        for i, im in enumerate(imgs):
            if isinstance(im, tuple):   # 동영상 (빌드 21): 고르게 뽑은 장면 = (장면 번호, 그림)
                i, im = im
            it = QtWidgets.QListWidgetItem(QtGui.QIcon(QtGui.QPixmap.fromImage(im)), str(i + 1))
            it.setData(Qt.UserRole, i)
            self.gif_strip.addItem(it)
        self.gif_strip.setEnabled(True)   # 0.9.118: 큰 GIF 도 장면 띠로 이동 (느린 이동, 사용자 '하단 슬라이드 선택이 안 됨')
        if self.gif_strip.count() and not self.bare():
            self.gif_strip.setVisible(True)   # 0.9.156 빌드 4: 장면이 들어오기 전엔 숨겨 둠 (빈 흰 칸이 그림 자리를 먹던 것)

    def _stop_movie(self):
        if hasattr(self, "zcanvas"):   # 0.9.129 확대 캔버스 정리 (다음 GIF 는 다시 맞춤부터)
            if self.zcanvas.isVisible():
                self.zcanvas.setVisible(False)
                self.zbar.setVisible(False)
                self.pic.setVisible(True)
            self.zcanvas.pm = None
            self.zview.auto_fit = True
        if hasattr(self, "gif_warn"):
            self.gif_warn.setVisible(False)
        if self.movie is not None:
            self.movie.stop()
            self.movie.deleteLater()
            self.movie = None
            self._movie_keys()
        vs = getattr(self, "_vstrip", None)
        if vs is not None:   # 빌드 21 동영상 장면 띠 재생기
            vs.close()
            vs.deleteLater()
            self._vstrip = None
        if hasattr(self, "gifbar"):
            self.gifbar.setVisible(False)
        if hasattr(self, "gif_btns") and "sound" in self.gif_btns:
            self.gif_btns["sound"].setVisible(False)   # GIF 엔 소리 단추 없음

    def pause_movie(self, paused):
        """창 최소화 = 멈춤 (보이지 않는데 돌 필요 없음), 다시 열면 이어서"""
        if self.movie is not None:
            self.movie.setPaused(paused)

    def _play_video(self, path, mtime):
        """동영상: 재생(소리 없음, 끝나면 처음부터) + GIF 와 같은 조작줄 (빌드 21). 부품이 없으면 False → 첫 장면 그림"""
        if not video.available():
            return False
        m = video.VideoMovie(path, self, muted=not SETTINGS["video_sound"])
        self.movie = m
        self._movie_keys()
        self.gif_seekable = True
        m.frameChanged.connect(lambda _i, m=m: m is self.movie and not getattr(self, "_seeking", False) and (self._set_pic(m.currentPixmap()), self._gif_ui()))
        m.ready.connect(lambda m=m: m is self.movie and (self._gif_ui(), self._video_strip(m)))
        m.failed.connect(lambda _s, m=m, p=path, t=mtime: m is self.movie and self._video_failed(p, t))
        pm = thumbs_service().get(path, mtime, self.PX)   # 첫 장면이 오기 전엔 윈도우 미리보기 그림
        if pm is not None:
            self._set_pic(pm)
        self.gif_strip.clear()
        self.gif_strip.setVisible(False)   # 0.9.156 빌드 4 장면 오면 _on_strip 이 보임
        self.gifbar.setVisible(True)
        self._apply_speed()   # 0.9.156 빌드 4 배속
        if SETTINGS["preview_autoplay"]:
            m.start()
        else:   # 빌드 28: 첫 장면에서 멈춘 채 (▶ 로 재생)
            m.ready.connect(lambda m=m: m is self.movie and m.jumpToFrame(0))
            m.pl.pause()
        log.info("미리보기 동영상 %s (자동 재생 %s)", path, bool(SETTINGS["preview_autoplay"]))
        return True

    def _video_strip(self, m):
        old = getattr(self, "_vstrip", None)
        if old is not None:
            old.close()
            old.deleteLater()
        gen = self._strip_gen = getattr(self, "_strip_gen", 0) + 1
        if not hasattr(self, "_strip_sig"):
            class _S(QtCore.QObject):
                done = QtCore.Signal(int, list)
            self._strip_sig_obj = _S()
            self._strip_sig = self._strip_sig_obj.done
            self._strip_sig.connect(self._on_strip)
        self._vstrip = video.VideoStrip(m.fileName(), m.frameCount(), m.fms, parent=self)
        self._vstrip.done.connect(lambda lst, gen=gen: self._on_strip(gen, lst))

    def _video_failed(self, path, mtime):
        log.info("동영상 재생 못 함 → 첫 장면 그림 %s", path)
        self._stop_movie()
        pm = thumbs_service().get(path, mtime, self.PX)
        self.cur = (path, mtime)
        if pm is not None:
            self._set_pic(pm)

    def _play_gif(self, path, size):
        """움직이는 GIF 면 재생하고 True. 한 장짜리·깨진 파일·너무 큰 파일·재생 부품(qgif) 없음 → False (보통 미리보기로)"""
        if size > self.GIF_MAX or b"gif" not in [bytes(f) for f in QtGui.QMovie.supportedFormats()]:
            return False
        m = QtGui.QMovie(path)
        dim = QtGui.QImageReader(path).size()
        est = max(1, m.frameCount()) * max(1, dim.width()) * max(1, dim.height()) * 4   # 풀어 놓은 장면 전체 크기 추정
        self.gif_seekable = size <= self.GIF_SEEK_MAX or est <= self.GIF_CACHE_MAX
        self._seeking = False
        log.info("GIF 장면 기억 판단 %s 파일 %s · 풀면 약 %s (%dx%d x %d장) → %s", os.path.basename(path), size_short(size), size_short(est),
                 dim.width(), dim.height(), m.frameCount(), "전부 기억" if self.gif_seekable else "차례로 풀어 이동")
        m.setCacheMode(QtGui.QMovie.CacheAll if self.gif_seekable else QtGui.QMovie.CacheNone)   # 다 기억해야 아무 장면으로 이동
        self.gif_warn.setVisible(not self.gif_seekable)
        if not m.isValid() or m.frameCount() == 1:
            m.deleteLater()
            return False
        self.movie = m
        self._movie_keys()
        m.frameChanged.connect(lambda _i, m=m: m is self.movie and not getattr(self, "_seeking", False) and (self._set_pic(m.currentPixmap()), self._gif_ui()))
        m.start()
        if not SETTINGS["preview_autoplay"]:   # 빌드 28: 첫 장면에서 멈춘 채
            m.setPaused(True)
        if not hasattr(self, "_strip_sig"):
            class _S(QtCore.QObject):
                done = QtCore.Signal(int, list)
            self._strip_sig_obj = _S()
            self._strip_sig = self._strip_sig_obj.done
            self._strip_sig.connect(self._on_strip)
        self.gif_strip.clear()
        self.gif_strip.setVisible(False)   # 0.9.156 빌드 4 장면 오면 _on_strip 이 보임
        self.gifbar.setVisible(True)
        self._apply_speed()   # 0.9.156 빌드 4 배속
        self._gif_strip_fill(path)
        self._gif_ui()
        log.info("미리보기 GIF 재생 %s (장면 %d, %s, 장면 이동 %s)", path, m.frameCount(), size_short(size), self.gif_seekable)
        return True

    FILM_PX = 64   # 0.9.128 썸네일 줄 그림 크기

    def _film_show(self, rows, v):
        """여러 개 고름 → 그 안의 그림을 썸네일 줄로. 그림이 하나도 없으면 False (예전처럼 개수·크기만)"""
        es = [v.model_.rows[r] for r in rows]
        items = [(v.model_.full(e), e[3], e[7] or e[0]) for e in es if not e[1] and thumbs.is_image(e[0])]
        if not items or not OPTS["thumbnails"]:
            return False
        keys = [(os.path.normcase(a), b) for a, b, _n in items]
        if keys != [(os.path.normcase(a), b) for a, b, _n in self.film_items]:   # 고른 것이 바뀜 → 줄 새로
            cur = v.view().currentIndex()   # 마지막으로 누른 파일이 그림이면 그걸 크게
            ck = None
            if cur.isValid() and 0 <= cur.row() < len(v.model_.rows):
                ck = os.path.normcase(v.model_.full(v.model_.rows[cur.row()]))
            self.film_items = items
            self.film_k = next((i for i, (a, _b) in enumerate(keys) if a == ck), 0)
            self.film.blockSignals(True)
            self.film.clear()
            svc = thumbs_service()
            for a, b, n in items:
                it = QtWidgets.QListWidgetItem(n)
                it.setToolTip(n)
                pm = svc.get(a, b, self.FILM_PX)   # 없으면 요청 → _on_ready 가 아이콘 채움
                it.setIcon(QtGui.QIcon(pm) if pm is not None else shellops.icon_for(n, False, 48))
                it.setText("")
                self.film.addItem(it)
            self.film.setCurrentRow(self.film_k)
            self.film.blockSignals(False)
            log.info("미리보기 썸네일 줄 %d장 (고른 것 %d개), 크게 %d번", len(items), len(rows), self.film_k + 1)
        self.film.setVisible(True)
        self._film_big(rows, es)
        return True

    def _film_big(self, rows=None, es=None):
        """썸네일 줄에서 고른 한 장을 위에 크게 + 이름·순번"""
        if not self.film_items:
            return
        k = min(max(self.film_k, 0), len(self.film_items) - 1)
        path, mtime, name = self.film_items[k]
        self.cur = (path, mtime)
        if not (self.extra is not None and getattr(self, "_film_shown", None) == (path, mtime)):
            self._drop_extra()
            self._film_shown = None
            # 0.9.129 (사용자 11/10 '여러 개 고르면 해상도가 떨어짐'): 한 장 고를 때와 같은 원본 그림 화면 (휠 확대·◀ ▶)
            if imginspect.can_handle(path) and self._try_extra(path) and self.extra is not None:
                self._film_shown = (path, mtime)
            else:
                pm = thumbs_service().get(path, mtime, self.PX)
                if pm is None:
                    pm = shellops.icon_for(name, False, 256).pixmap(128, 128)
                self._set_pic(pm)
        self.name.setText(name)
        if es is not None:
            fs = [e[2] for e in es if not e[1] and e[2] >= 0]
            nd = sum(1 for e in es if e[1])
            self._film_rows = [(T("선택"), T('    {0:,}개 항목 선택함').format(len(es)).strip()),
                               (T("폴더"), f"{nd:,}" if nd else ""), (T("크기"), size_short(sum(fs)) if fs else "")]
        self._set_rows([(T("그림"), f"{k + 1} / {len(self.film_items)}")] + getattr(self, "_film_rows", []))
        self.btn_inspect.setVisible(imginspect.can_open(path))
        self._upd_nav()   # 0.9.129

    def _film_nav(self, d):
        """그림 화면 ◀ ▶ · ←→ (썸네일 줄 모드): 고른 그림 안에서 d 칸 → (순번, 전체)"""
        n = len(self.film_items)
        if not n:
            return None
        if d:
            j = min(max(self.film_k + d, 0), n - 1)
            if j != self.film_k:
                QtCore.QTimer.singleShot(0, lambda j=j: self.film.setCurrentRow(j))   # 그림 화면이 자기 단추 처리 중에 지워지지 않게 다음 차례에
                return j, n
        return self.film_k, n

    def _film_pick(self, k):
        if 0 <= k < len(self.film_items) and k != self.film_k:
            self.film_k = k
            log.info("미리보기 썸네일 줄 %d번 → 크게 %s", k + 1, self.film_items[k][0])
            self._film_big()

    def _film_hide(self):
        self._film_shown = None
        if self.film.isVisible() or self.film_items:
            self.film.setVisible(False)
            self.film.clear()
            self.film_items = []

    def _on_ready(self, path, px):
        if px == self.FILM_PX and self.film_items and self.isVisible():   # 0.9.128 썸네일 줄 그림 도착
            nc = os.path.normcase(path)
            for i, (a, b, _n) in enumerate(self.film_items):
                if os.path.normcase(a) == nc:
                    pm = thumbs_service().get(a, b, self.FILM_PX)
                    if pm is not None and self.film.item(i) is not None:
                        self.film.item(i).setIcon(QtGui.QIcon(pm))
            return
        if self.cur and self.film_items and px == self.PX and os.path.normcase(path) == os.path.normcase(self.cur[0]) and self.isVisible():
            if getattr(self, "_film_shown", None) is None:   # 원본 그림 화면이면 이미 다 그림
                self._film_big()   # 썸네일 줄 보는 중 큰 그림 도착 — 줄은 그대로
            return
        if self.cur and px == self.PX and os.path.normcase(path) == os.path.normcase(self.cur[0]) and self.isVisible():
            self.refresh()

    def _set_pic(self, pm):
        self.src = pm
        if self.movie is not None and pm is not None and not pm.isNull():   # 0.9.129 GIF·동영상 = 확대 캔버스
            if not self.zcanvas.isVisible():
                self.pic.setVisible(False)
                self.zcanvas.setVisible(True)
                self.zbar.setVisible(True)
            self.zcanvas.set_pixmap(pm)
            return
        self._fit()

    def _fit(self):
        if self.src is None or self.src.isNull():
            self.pic.clear()
            return
        w, h = max(1, self.pic.width() - 4), max(1, self.pic.height() - 4)
        sw, sh = self.src.width(), self.src.height()
        k = min(w / sw, h / sh, 2.0)   # 작은 그림(PSD 내장 160px 등)은 2배까지만 키움
        self.pic.setPixmap(self.src.scaled(max(1, int(sw * k)), max(1, int(sh * k)), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def refresh(self):
        try:
            self._refresh()
        finally:
            if self._fold_reuse is not None:   # 돌아갈 폴더가 아닌 것을 고름 → 버림
                w, self._fold_reuse = self._fold_reuse, None
                w.stop()
                w.deleteLater()
            if self.isVisible():
                self._upd_nav()

    # ---- 0.9.132 빌드 5: 폴더 미리보기에서 누른 파일 = 원래 파일 화면 ----
    def _fold_open(self, path, paths):
        w = self.extra
        if w is None or not hasattr(w, "park"):
            return
        key = getattr(self, "_extra_key", None)
        w.park()
        self.extra_lay.removeWidget(w)
        w.hide()
        self.extra = None
        self._extra_key = None
        k = next((i for i, p in enumerate(paths) if os.path.normcase(p) == os.path.normcase(path)), 0)
        self._fold = {"w": w, "key": key, "paths": list(paths), "k": k}
        self.btn_fold.setText("◀ " + T("폴더 목록으로") + "  (" + os.path.basename(w.path.rstrip("\\/")) + ")")
        log.info("폴더 미리보기 → 파일 화면 %s (%d/%d)", path, k + 1, len(paths))
        self._fold_show(k)

    def _fold_show(self, k):
        f = self._fold
        p = f["paths"][k]
        f["k"] = k
        self._stop_movie()
        self._drop_extra()
        self.btn_inspect.setVisible(False)
        self.btn_seq.setVisible(False)
        self._film_hide()
        try:
            st = os.stat(p)
            e = [os.path.basename(p), False, st.st_size, st.st_mtime, getattr(st, "st_file_attributes", 0), p, None, None]
        except OSError as ex:
            log.info("폴더 미리보기 파일 못 읽음 %s: %s", p, ex)
            e = [os.path.basename(p), False, -1, 0, 0, p, None, None]
        self._extra_key = (os.path.normcase(p), e[3])
        self.btn_fold.setVisible(True)
        self._show_one(e, p, None)   # 칸 목록과 무관한 파일 (연번 재생 단추 안 씀)
        self._upd_nav()

    def _fold_nav(self, d):
        f = self._fold
        k, n = f["k"], len(f["paths"])
        if d:
            j = min(max(k + d, 0), n - 1)
            if j != k:
                self._fold_show(j)
                k = j
        return k, n

    def _fold_back(self):
        f, self._fold = self._fold, None
        self.btn_fold.setVisible(False)
        if f is None:
            return
        log.info("파일 화면 → 폴더 미리보기 목록")
        self._fold_reuse = f["w"]
        f["w"].focus_path = f["paths"][f["k"]] if f["paths"] else None
        self._extra_key = None
        self.refresh()

    def _fold_discard(self):
        f, self._fold = self._fold, None
        self.btn_fold.setVisible(False)
        if f is not None:
            f["w"].stop()
            f["w"].deleteLater()

    def _refresh(self):
        if not self.isVisible() or self.window().isMinimized():
            return
        pane = self.main.pane()
        v = pane.view() if pane else None
        if v is None:
            return
        rows = v.selected_rows()
        if len(rows) == 1 and self.movie is not None and os.path.normcase(self.movie.fileName()) == os.path.normcase(v.model_.full(v.model_.rows[rows[0]])):
            return   # 같은 GIF 가 재생 중 (선택 글자만 다시 그려진 경우) — 처음부터 다시 틀지 않음
        if len(rows) == 1:   # 0.9.118 빌드 3 (사용자: 그림 미리보기가 계속 깜박임) — 같은 파일·같은 수정 시각이면 형식별 화면을 다시 만들지 않음
            e0 = v.model_.rows[rows[0]]
            key = (os.path.normcase(v.model_.full(e0)), e0[3])
            now = time.time()
            self._rf = [t for t in getattr(self, "_rf", []) if now - t < 1.5] + [now]
            if len(self._rf) == 5:
                log.warning("미리보기 다시 그리기가 몰림 (1.5초에 5번) %s — 부른 곳: %s", key[0], " | ".join(getattr(self, "_last_callers", [])))
            if self.extra is not None and getattr(self, "_extra_key", None) == key and self.extra.isVisible():
                return
        if self._fold is not None:   # 0.9.132 빌드 5
            if len(rows) == 1 and key == self._fold["key"]:
                return   # 같은 폴더 그대로 — 폴더 미리보기에서 고른 파일 화면 유지
            log.info("폴더 미리보기 파일 보기 끝 (다른 것 고름)")
            self._fold_discard()
        ekey = key if len(rows) == 1 else None
        self._stop_movie()
        self._drop_extra()
        self._extra_key = ekey   # _drop_extra 가 지우므로 그 뒤에
        self.btn_inspect.setVisible(False)
        self.btn_seq.setVisible(False)
        if len(rows) != 1:
            self._shown = None   # 0.9.175 빌드 10: 여러 개·없음 = 열기 항목 없음 (썸네일 줄로 먼저 빠지는 경우 포함)
        if len(rows) > 1 and self._film_show(rows, v):   # 0.9.128 그림 여러 개 → 썸네일 줄
            return
        self._film_hide()
        if len(rows) != 1:
            self.cur = None
            self._shown = None
            self._set_pic(None)
            if rows:
                es = [v.model_.rows[r] for r in rows]
                self.name.setText(T('    {0:,}개 항목 선택함').format(len(rows)).strip())   # 상태줄과 같은 문구
                fs = [e[2] for e in es if not e[1] and e[2] >= 0]
                nd = sum(1 for e in es if e[1])
                self._set_rows([(T("파일"), f"{len(es) - nd:,}" if len(es) - nd else ""), (T("폴더"), f"{nd:,}" if nd else ""),
                                (T("크기"), size_short(sum(fs)) if fs else "")])
            else:
                self.name.setText("")
                self._rows = []
                self.info.setText(T("파일을 고르면 여기에 미리보기가 나옵니다"))
                self.info.setToolTip("")
            return
        e = v.model_.rows[rows[0]]
        path = v.model_.full(e)
        self._show_one(e, path, v)

    def _show_one(self, e, path, v):
        """파일·폴더 하나 화면 (형식별 미리보기·정보 표) — 칸에서 고른 것 / 폴더 미리보기에서 누른 것(0.9.132 빌드 5) 공용"""
        self._shown = path   # 0.9.175 빌드 10 토론 #33 더블클릭·우클릭 열기
        QtCore.QTimer.singleShot(0, self._hook_dbl)   # 형식별 화면(아래에서 새로 생김)까지 더블클릭 가로채기
        self.name.setText(e[7] or e[0])
        rows = [(T("종류"), shellops.type_for(e[0], e[1]))]
        if e[1] and os.path.isdir(path) and not (devices.is_dev(path) or archives.is_arc(path)):
            rows += [(T("내용"), T("세는 중…")), (T("전체 크기"), "…")]
        if not e[1] and e[2] >= 0:
            rows.append((T("크기"), win_kbsize(e[2])))
        if e[3]:
            rows.append((T("수정한 날짜"), win_datetime(e[3])))
        self._set_rows(rows)
        pm = None
        if devices.is_dev(path) or archives.is_arc(path):   # 휴대폰·압축 안 파일: 그림 없이 정보만
            self.cur = None
            self._set_pic(None)
            return
        if not e[1] and video.is_video(e[0]) and OPTS["thumbnails"] and self._play_video(path, e[3]):   # 빌드 21 동영상 = GIF 처럼
            self.cur = None
            return
        if not e[1] and e[0].lower().endswith(".gif") and OPTS["thumbnails"] and self._play_gif(path, e[2]):
            self.cur = None
            return
        self.btn_seq.setVisible(not e[1] and thumbs.is_image(e[0]) and v is not None and seq_in_view(v, path) is not None)
        if (not e[1] or os.path.isdir(path)) and self._try_extra(path):   # 0.9.116 + 0.9.117 폴더 코드·글꼴·소리·PSD 레이어·엑셀·그림(확대·스포이트)
            if not self.pic.isVisible():
                self.cur = None
                self._set_pic(None)
                return
        if not e[1] and OPTS["thumbnails"] and (thumbs.is_image(e[0]) or os.path.splitext(e[0])[1].lower() in self.DOC_PREVIEW
                                                 or thumbs.has_shell_thumb(e[0])):   # 0.9.166 빌드 4 토론 #28: 처리기 등록된 형식도
            self.cur = (path, e[3])
            pm = thumbs_service().get(path, e[3], self.PX)   # 없으면 요청 → 다 되면 _on_ready (문서·영상은 윈도우 미리보기, 없으면 아이콘)
        else:
            self.cur = None
        if pm is None:
            pm = shellops.icon_for(e[0], e[1], 256, e[6]).pixmap(128, 128)
        self._set_pic(pm)
        self.btn_inspect.setVisible(not e[1] and imginspect.can_open(path))


class _GdSig(QtCore.QObject):
    done = QtCore.Signal(str, object, object)   # 일 이름, 결과, 오류 글자(없으면 None)


GD_DUE = 20 * 3600   # 자동 백업 간격 (하루 한 번 — 20시간 지나면)


def gd_result_page(ok, title, msg):
    """구글 로그인 뒤 브라우저에 보이는 결과 페이지 (0.9.119 사용자 11/10: 큰 글자 한 줄은 전문성이 없어 보임)
    — 가운데 카드 · 4Dir 아이콘 · 결과 표시(✓/!) · 제목 · 안내 · 아래 4dir.net. 밝게/어둡게 자동, 바깥 파일 안 씀"""
    import html as _h
    import base64
    icon = ""
    try:
        ba = QtCore.QByteArray()
        buf = QtCore.QBuffer(ba)
        buf.open(QtCore.QIODevice.WriteOnly)
        ui_parts.app_icon().pixmap(96, 96).save(buf, "PNG")
        icon = f"<img class='logo' alt='4Dir' src='data:image/png;base64,{base64.b64encode(bytes(ba)).decode()}'>"
    except Exception:
        log.exception("결과 페이지 아이콘 실패")
    mark = ("<svg viewBox='0 0 24 24' width='22' height='22'><path d='M5 12.5l4.2 4.2L19 7' fill='none' stroke='#fff' stroke-width='2.6' "
            "stroke-linecap='round' stroke-linejoin='round'/></svg>") if ok else            ("<svg viewBox='0 0 24 24' width='22' height='22'><path d='M12 6v8' stroke='#fff' stroke-width='2.6' stroke-linecap='round'/>"
            "<circle cx='12' cy='18' r='1.6' fill='#fff'/></svg>")
    return f"""<!doctype html><html><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><title>4Dir</title><style>
:root{{--bg:#f3f5f8;--card:#fff;--fg:#1f2328;--sub:#59636e;--line:#e3e7ec;--ok:#1e8e3e;--bad:#d93025}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16181c;--card:#202329;--fg:#e8eaed;--sub:#a0a8b2;--line:#30353c}}}}
*{{box-sizing:border-box}}html,body{{height:100%;margin:0}}
body{{background:var(--bg);color:var(--fg);font-family:'Segoe UI','Malgun Gothic',system-ui,sans-serif;display:flex;align-items:center;justify-content:center;padding:24px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 8px 30px rgba(0,0,0,.08);width:100%;max-width:420px;padding:36px 32px 26px;text-align:center}}
.logo{{width:56px;height:56px;display:block;margin:0 auto 18px}}
.mark{{width:44px;height:44px;border-radius:50%;background:var({'--ok' if ok else '--bad'});display:flex;align-items:center;justify-content:center;margin:0 auto 16px}}
h1{{font-size:20px;font-weight:600;margin:0 0 8px;letter-spacing:-.2px;word-break:keep-all}}p{{font-size:14px;line-height:1.55;color:var(--sub);margin:0;word-break:keep-all}}
.foot{{margin-top:26px;padding-top:14px;border-top:1px solid var(--line);font-size:12px;color:var(--sub)}}.foot a{{color:inherit;text-decoration:none}}
</style></head><body><div class='card'>{icon}<div class='mark'>{mark}</div><h1>{_h.escape(title)}</h1><p>{_h.escape(msg)}</p>
<div class='foot'>4Dir &middot; <a href='https://4dir.net'>4dir.net</a></div></div></body></html>"""


NOTICE_POS = [("tr", T("위 오른쪽 (기본)")), ("tc", T("위 가운데")), ("tl", T("위 왼쪽")),   # 0.9.166 빌드 2 기본 = 위 오른쪽
              ("br", T("아래 오른쪽")), ("bl", T("아래 왼쪽")), ("bc", T("아래 가운데")),
              ("bar", T("메뉴줄 아래 한 줄 (뜰 때 칸이 아래로 밀림)"))]


class NoticeBox(QtWidgets.QFrame):
    """0.9.162 빌드 8 토론 #25 (사용자도 '밀리는 게 거슬렸다'): 알림 줄을 칸 위에 떠 있는 상자로 — 뜨고 사라질 때 칸이 밀리지 않음.
    anchor(칸 영역) 의 구석에 붙고, anchor 크기가 바뀌면 따라감. 'bar' = 예전처럼 메뉴줄 아래 한 줄(레이아웃 안)"""

    def __init__(self, cl, after, anchor):
        super().__init__(cl.parentWidget())
        self.setObjectName("noticeBox")
        self.cl, self.after, self.anchor = cl, after, anchor
        self.lay = QtWidgets.QHBoxLayout(self)
        self.lay.setSpacing(4)
        anchor.installEventFilter(self)
        self.setVisible(False)

    @staticmethod
    def mode():
        m = SETTINGS["notice_pos"]
        return m if m in dict(NOTICE_POS) else "tr"

    def eventFilter(self, o, ev):
        if o is self.anchor and ev.type() in (QtCore.QEvent.Resize, QtCore.QEvent.Move) and self.isVisible():
            self.place()
        return False

    def apply_mode(self):
        bar = self.mode() == "bar"
        shown = self.isVisible()
        in_lay = self.cl.indexOf(self) >= 0
        if bar and not in_lay:
            self.cl.insertWidget(self.cl.indexOf(self.after) + 1, self)
        elif not bar and in_lay:
            self.cl.removeWidget(self)
            self.setParent(self.cl.parentWidget())
        self.setProperty("float", "false" if bar else "true")
        self.lay.setContentsMargins(*((0, 0, 0, 0) if bar else (6, 4, 4, 4)))
        self.style().unpolish(self)
        self.style().polish(self)
        self.setVisible(shown)
        self.place()

    def place(self):
        if self.mode() == "bar" or not self.isVisible():
            return
        a = self.anchor.geometry()
        kids = [self.lay.itemAt(i).widget() for i in range(self.lay.count())]
        kids = [k for k in kids if k is not None and not k.isHidden()]
        m = self.lay.contentsMargins()
        want = sum(k.sizeHint().width() for k in kids) + self.lay.spacing() * max(0, len(kids) - 1) + m.left() + m.right() + 8
        w = max(160, min(want, a.width() - 24))
        h = max([k.sizeHint().height() for k in kids] + [20]) + m.top() + m.bottom()
        pos, gap = self.mode(), 12
        x = (a.left() + gap if pos[1] == "l" else a.right() - w - gap if pos[1] == "r" else a.left() + (a.width() - w) // 2)
        y = a.top() + gap if pos[0] == "t" else a.bottom() - h - gap
        self.setGeometry(x, y, w, h)
        self.raise_()


class Main(QtWidgets.QMainWindow):
    gdrive_changed = QtCore.Signal()   # 0.9.114 구글 드라이브 백업 상태 바뀜 (설정 창이 다시 그림)

    def __init__(self, crashed=False, open_path=None, src=None, open_state=None, restore_geometry=False):
        """open_path 가 있으면 '새 창으로 열기' — 저장 상태 대신 칸 1개 + 그 폴더로 시작 (src = 연 창, 위치 기준)
        open_state 가 있으면 그 기록(자동 기록 복구·지난번 함께 열려 있던 창)으로 새 창. restore_geometry = 그때 위치·크기"""
        super().__init__()
        self._is_new_win = src is not None and not restore_geometry   # 0.9.156 빌드 3: Win+E·새 창으로 연 창만 닫을 때 자리 기억
        _ORDER[0] += 1
        self.order = _ORDER[0]
        self.setAttribute(Qt.WA_DeleteOnClose)   # 창이 여러 개일 때 닫은 창 메모리 반환
        self.setWindowTitle(window_title())
        self.gdrive_changed.connect(refresh_titles)   # 0.9.115 제목 표시줄에 구글 백업 연결 상태
        self.resize(1400, 850)
        self.layout_mode = "4"
        self.crashed = crashed
        self.closed_tabs = []    # [(칸 번호, 경로)] 최근 닫은 탭 (최대 20)
        self.prev_pane = None    # 직전에 쓰던 칸 (F6 대상)
        self.sessions = session.Sessions()
        self.save_timer = QtCore.QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(2000)
        self.save_timer.timeout.connect(self.save_state)
        self._drive_timer = QtCore.QTimer(self)   # 드라이브 꽂기/빼기 알림을 0.6초 묶어 '내 PC' 다시 읽기 (v0.9.95)
        self._drive_timer.setSingleShot(True)
        self._drive_timer.setInterval(600)
        self._drive_timer.timeout.connect(self.refresh_drives)
        self._dev_notes = {}   # 드라이브 'K:' → (열어 둔 핸들, 알림 등록) — 꺼내기 요청을 받으려고 (v0.9.96)
        self.setWindowIcon(ui_parts.app_icon())
        self.setAcceptDrops(True)   # 끌고 온 탭 받기 (목록·사이드바가 안 받는 끌기는 여기까지 올라옴)
        self.apply_theme(app_wide=not WINDOWS)
        hints = QtWidgets.QApplication.instance().styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._on_system_scheme)
        SVN_SIG.changed.connect(self._on_svn_changed)

        # 칸 배치: 세로 분할(self.vert) 안에 줄(self.rows[0..3], 가로 분할). 칸은 레이아웃에 따라 줄 사이를 옮겨 다님
        self.panes = []
        self.vert = QtWidgets.QSplitter(Qt.Vertical)
        self.rows = [QtWidgets.QSplitter(Qt.Horizontal) for _ in range(MAX_ROWS)]
        for s in self.rows:
            self.vert.addWidget(s)
        for s in self.rows + [self.vert]:
            s.setChildrenCollapsible(False)
            s.setHandleWidth(5)
            s.splitterMoved.connect(lambda *_: self.save_timer.start())
        self.top, self.bot = self.rows[0], self.rows[1]   # 예전 이름 (테스트·저장 호환)
        boot_step("창 뼈대")
        self._later = []   # 0.9.184: 저장돼 있지만 아직 안 만든 칸(안 보이는 칸)의 상태 — self.panes 바로 다음 칸부터. 만들 때 되살리고, 저장할 땐 그대로 같이 씀
        self._ensure_panes(1)
        boot_step("첫 칸 만듦")
        self._build_top_bar()
        boot_step("맨 위 메뉴줄")
        central = QtWidgets.QWidget()
        central.setObjectName("central")
        cl = QtWidgets.QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.favbar = FavPanel(self)       # 즐겨찾기: 칸 위에 자리 차지 → 펼쳐도 칸과 안 겹침
        # 접었을 때만 보이는 얇은 줄 — 누르면 메뉴·즐겨찾기 다시 펼침
        self.chrome_strip = QtWidgets.QPushButton("▼")
        self.chrome_strip.setObjectName("chromeStrip")
        self.chrome_strip.setFlat(True)
        self.chrome_strip.setFixedHeight(14)
        self.chrome_strip.setCursor(Qt.PointingHandCursor)
        self.chrome_strip.setStyleSheet("QPushButton{font-size:10px; padding:0; border:none; border-bottom:1px solid rgba(128,128,128,90);} QPushButton:hover{background:rgba(47,111,208,40);}")
        self.chrome_strip.setToolTip(T("메뉴·즐겨찾기 펼치기") + " (Ctrl+Shift+M)")
        self.chrome_strip.clicked.connect(lambda: self.set_chrome_collapsed(False))
        self.chrome_strip.setVisible(False)
        cl.addWidget(self.chrome_strip)
        self._notice_cl = cl   # 0.9.162 빌드 8: 알림 상자(NoticeBox)는 본문(body)을 만든 뒤에 — 떠 있는 상자는 본문 구석에 붙음
        cl.addWidget(self.favbar)
        self.chip_sel = set()   # 맨 위 형식 단추에서 고른 형식 (0.9.122)
        self.global_chips = GlobalChipBar(self)
        cl.addWidget(self.global_chips)
        body = QtWidgets.QWidget()
        bl = QtWidgets.QVBoxLayout(body)
        bl.setContentsMargins(4, 4, 4, 4)
        # 칸들 | 오른쪽 미리보기 창 (v0.9.58)
        self.hsplit = QtWidgets.QSplitter(Qt.Horizontal)
        self.hsplit.setChildrenCollapsible(False)
        self.hsplit.setHandleWidth(5)
        global PREVIEW_WIN
        if PREVIEW_WIN is None:   # 빌드 18: 미리보기는 따로 창 (켜도 칸 크기 그대로) — 처음 창이 만들고 모두 같이 씀
            PREVIEW_WIN = PreviewWindow(self)
        self.preview = PREVIEW_WIN.pane
        self.hsplit.addWidget(self.vert)
        # 0.9.147 (사용자 11/23 '탐색기처럼 오른쪽 끝에 붙기, 떼는 건 옵션'): 미리보기 칸 자리 — 칸은 앱에 하나라 지금 쓰는 창으로 옮겨 붙임
        self.prev_host = QtWidgets.QWidget()
        self.prev_host.setObjectName("previewDockHost")
        QtWidgets.QVBoxLayout(self.prev_host).setContentsMargins(0, 0, 0, 0)
        self.prev_host.setVisible(False)
        self.hsplit.addWidget(self.prev_host)
        self.hsplit.setStretchFactor(0, 1)
        self.hsplit.setStretchFactor(1, 0)
        self.hsplit.splitterMoved.connect(self._prev_moved)
        if SETTINGS["preview_pane"] and not preview_showing():
            QtCore.QTimer.singleShot(0, lambda: self.set_preview(True))
        # v0.9.100 이슈 #3: 창 왼쪽 전체 높이 공용 탐색 창 | (칸들 | 미리보기)
        self.lsplit = QtWidgets.QSplitter(Qt.Horizontal)
        self.lsplit.setChildrenCollapsible(False)
        self.lsplit.setHandleWidth(5)
        self.shared_side = None   # 처음 켤 때 만듦
        self.shared_host = QtWidgets.QWidget()
        self.shared_host.setObjectName("sharedSideHost")
        QtWidgets.QVBoxLayout(self.shared_host).setContentsMargins(0, 0, 0, 0)
        self.shared_host.setVisible(False)
        self.lsplit.addWidget(self.shared_host)
        self.lsplit.addWidget(self.hsplit)
        self.lsplit.setStretchFactor(0, 0)
        self.lsplit.setStretchFactor(1, 1)
        self.lsplit.splitterMoved.connect(self._shared_moved)
        bl.addWidget(self.lsplit)
        cl.addWidget(body, 1)
        self.setCentralWidget(central)
        # 알림 + (필요할 때) 오른쪽 버튼 — 예: '문제 보고 만들기'. 0.9.162 빌드 8 토론 #25: 칸 위에 떠 있는 상자 (설정에서 자리 고름)
        pend = [not x.isHidden() for x in (self.notice, self.notice_act, self.notice_act2)]   # 상자 만들기 전에 온 알림
        self.notice_box = NoticeBox(cl, self.chrome_strip, body)
        nrow = self.notice_box.lay
        nrow.addWidget(self.notice, 1)
        nrow.addWidget(self.notice_act)
        nrow.addWidget(self.notice_act2)
        nrow.addWidget(self.notice_close)
        self.notice.setVisible(True)   # 상자째 보이고 숨김 (안의 단추 둘은 show_notice 가 고름)
        self.notice_close.setVisible(True)
        self.notice_act.setVisible(pend[1])
        self.notice_act2.setVisible(pend[2])
        self.notice_box.setVisible(pend[0])
        self.notice_box.apply_mode()
        self.set_chrome_collapsed(bool(SETTINGS["chrome_collapsed"]), save=False)   # 0.9.178 빌드 3 (토론 #2 12/11: 즐겨찾기 줄 끈 채 다시 켜면 보였음 — 펼친 상태면 안 불렀음)
        self.memo_panel = None
        if getattr(Main, "_last_devices", None) is None:   # 빌드 5: 휴대폰 꽂기/빼기 비교 기준 (뒤에서, 시작 안 늦추게)
            Main._last_devices = ()
            threading.Thread(target=lambda: setattr(Main, "_last_devices", tuple(sorted(n for n, _p in devices.list_devices()))),
                             daemon=True).start()
        if SETTINGS["memo_on"]:   # v0.9.108 메모 창 켜 둔 채 끝냈으면 그대로
            self.set_memo(True, save=False)
        if SETTINGS["side_shared"]:   # v0.9.100 공용 탐색 창 켜 둔 채 끝냈으면 그대로
            self.set_shared_side(True, save=False)
        if SETTINGS["on_top"]:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)

        # 창 전체 단축키 (keymap, 보기 > 단축키 설정에서 변경)
        def add_fav():
            v = self.pane().view()
            if v and v.path != THIS_PC:
                FAV.add(v.path)

        def focus_addr():
            p = self.pane()
            p._crumb_edit() if p.breadcrumb else (p.addr.setFocus(), p.addr.selectAll())
        self.win_actions = {
            "new_tab": lambda: self.pane().add_tab(new_tab_path(self.pane().view().path), focus=True),
            "new_window": lambda: self.open_window(self.pane().view().path if self.pane().view() else THIS_PC),
            "close_tab": lambda: self.pane().close_tab(self.pane().bar.currentIndex()),
            "dup_tab": lambda: self.pane().dup_tab(),   # 0.9.152 빌드 3
            "lock_tab": lambda: self.pane().toggle_lock(),
            "toggle_chips": lambda: self.toggle_opt("type_chips"),   # 빌드 27
            "sync_browse": lambda: self.toggle_sync_browse(),   # 0.9.127 빌드 5
            "color_rules": lambda: self.edit_color_rules(),
            "reopen_tab": lambda: self.reopen_last(),
            "focus_filter": lambda: self.pane().focus_filter(),
            "global_search": lambda: self.focus_global_search(),
            "next_tab": lambda: self._cycle_tab(1),
            "prev_tab": lambda: self._cycle_tab(-1),
            "focus_addr": focus_addr,
            "toggle_hidden": lambda: self.toggle_opt("show_hidden"),
            "add_fav": add_fav,
            "toggle_chrome": lambda: self.set_chrome_collapsed(not SETTINGS["chrome_collapsed"]),
            "toggle_preview": lambda: self.toggle_preview(),
            "toggle_nav": lambda: self.pane().toggle_sidebar(),
            "toggle_calc": lambda: self.toggle_calc(),   # 0.9.111 계산기
            "cap_region": lambda: capture_action("cap_region", 300),   # 0.9.173 빌드 1 화면 캡처 (기능 검색에서)
            "cap_scroll": lambda: capture_action("cap_scroll", 300),
            "cap_last": lambda: capture_action("cap_last", 300),
            "cap_color": lambda: capture_action("cap_color", 300),
            "cap_pin": lambda: capture_action("cap_pin", 300),
            "toggle_memo": lambda: self.toggle_memo(),   # v0.9.108 메모 창 (빌드 10: 뒤에 숨었으면 앞으로)   # v0.9.101 공용이면 공용 창, 칸마다면 지금 칸
            "compare": lambda: self.compare_panes(),
            "same_folder": lambda: self.same_folder_other(),   # 0.9.112
            "fit_columns": lambda: self.fit_columns(),   # 0.9.124
            "sync_dirs": lambda: self.sync_dirs(),   # 0.9.109
            "ftp_connect": lambda: self.ftp_connect(),
            "user_buttons": lambda: self.edit_user_buttons(),
            "palette": lambda: self.open_palette(),
            "settings": lambda: self.open_settings(),   # v0.9.104
            "ws_latest": lambda: self.load_ws_latest(),   # v0.9.98 이슈 #1 창 구성 단축키
            "ws_slot1": lambda: self.load_ws_slot(1),
            "ws_slot2": lambda: self.load_ws_slot(2),
        }
        for i in range(NPANES):
            self.win_actions[f"pane{i + 1}"] = (lambda i=i: self._focus_pane(i))
        self.win_actions.update(self._extra_win_actions())   # 0.9.113 메뉴에만 있던 기능
        self.shortcuts = []
        self.apply_keys()
        # 마우스 뒤로/앞으로: 창 어디서 눌러도(주소줄·탭줄·사이드바 포함) 그 칸에서 동작.
        # 버튼 신호(XButton)와 '브라우저 뒤로' 키 신호(일부 마우스 드라이버) 둘 다 받음
        QtWidgets.QApplication.instance().installEventFilter(self)

        self.active_pane = self.panes[0]
        QtWidgets.QApplication.instance().focusChanged.connect(self._on_focus)

        if open_path or open_state:
            st0 = dict(open_state) if open_state else {"layout": "1", "panes": [{"tabs": [open_path]}]}
            st0["opts"] = dict(OPTS)   # 보기 옵션은 지금 것 그대로 (기록 속 옵션으로 다른 창까지 바꾸지 않음)
            self.apply_state(st0, geometry=restore_geometry and bool(st0.get("geometry")))
            if src is not None and not restore_geometry:
                self._place_new_window(src)   # 0.9.137 빌드 3 (사용자 11/13 '새 창이 화면 구석에') — 예전: 원래 창 +40,+40 (큰 창이면 화면 밖으로)
            saved = ""
        else:
            boot_step("탐색 창·메모 등")
            saved = self.load_state()
            boot_step("지난 탭·폴더 복원")
        if self.crashed:
            self.show_notice(T("⚠ 지난번에 비정상 종료됨 — 마지막 저장 상태({0})로 복원했습니다. 다른 시점은 '세션 복구' 메뉴  ✕").format(saved or '?'),
                             action=(T("문제 보고 만들기"), self.save_report))
            log.warning("비정상 종료 후 복원 (저장 %s)", saved)
        self.sessions.snapshot(self.collect_state(), force=True)
        self._init_done = True
        # 빠른 전체 검색 색인: 창이 뜬 뒤 2초 후 시작 (저장본 즉시 불러오고 뒤에서 갱신)
        global SEARCH, SSIG
        if SSIG is None:
            SSIG = SearchSig()
        SSIG.ev.connect(self._on_index_event)
        if SEARCH is None:   # 첫 창만 색인을 만듦, 다음 창들은 같이 씀
            SEARCH = search_index.SearchIndex(os.path.join(DATA_DIR, "index"),
                                              notify=lambda k, i: SSIG.ev.emit(k, i))
            QtCore.QTimer.singleShot(2000, lambda: SEARCH and SEARCH.start(self.index_roots()))
        elif SEARCH.state == "ready":
            self._on_index_event("ready", None)
        WINDOWS.append(self)
        log.info("창 열기 (열린 창 %d개)%s", len(WINDOWS), f" 새 창 {open_path}" if open_path else "")

    # ---------------------------------------------------------- 빠른 전체 검색
    def search_roots_enabled(self):
        return [r["path"] for r in self.search_roots() if r.get("on")]

    def index_roots(self):
        """0.9.158 빠른 검색 색인을 만들 범위 — 색인을 꺼 두면(가볍게) 없음"""
        return self.search_roots_enabled() if SETTINGS["search_index"] else []

    def set_search_index(self, on):
        """0.9.158 빌드 2 가볍게 쓰기 켜고 끄기 (설정 ▸ 일반) — 바로 적용"""
        on = bool(on)
        if on == bool(SETTINGS["search_index"]):
            return
        SETTINGS["search_index"] = on
        log.info("빠른 검색 색인 %s (설정 ▸ 일반)", "켬" if on else "끔 (가볍게)")
        # 빌드 4 (사용자 11/28 '198MB 더 줄이기' → 1): 가볍게 쓰기 = CPU·GPU 표시도 끔(실측 17MB), 되돌리면 전 상태로
        if not on:
            SETTINGS["cpu_before_lite"] = bool(SETTINGS["sysmon"])
            for w in list(WINDOWS):
                w.set_sysmon(False)
                w.drop_sysmon()
        elif SETTINGS["cpu_before_lite"]:
            for w in list(WINDOWS):
                w.set_sysmon(True)
        if on:
            SETTINGS["cpu_before_lite"] = None
        apply_lite_caches(not on)
        if SEARCH is not None:
            self.idx_btn.setText(T("색인 만드는 중") if on else T("색인 꺼짐"))
            SEARCH.set_roots(self.index_roots())

    def search_roots(self):
        """[{path, on}] — 설정에 없으면 기본: 로컬 NTFS 드라이브 켬, 나머지(구글드라이브·네트워크·이동식) 끔"""
        roots = SETTINGS["search_roots"]
        if roots is None:
            roots = default_search_roots()
            SETTINGS["search_roots"] = roots   # 0.9.158 처음 정한 기본을 저장 (나중에 색인이 생겨도 기본이 바뀌지 않게)
        return roots

    def _on_index_event(self, kind, info):
        if kind == "progress":
            n, root = info
            self.idx_btn.setText(T('색인 중 {0:.0f}만').format(n / 10000))
        elif kind == "building":
            if SEARCH and SEARCH.state == "ready":
                self.idx_btn.setText(T('색인 {0:,} (갱신 중)').format(SEARCH.count()))
            else:
                self.idx_btn.setText(T("색인 만드는 중"))
        elif kind == "ready":
            if not SETTINGS["search_index"]:   # 0.9.158
                self.idx_btn.setText(T("색인 꺼짐"))
            else:
                self.idx_btn.setText(T('색인 {0:,}').format(SEARCH.count()) if SEARCH else T("색인"))
            # 이미 열린 전체 검색 탭은 새 색인으로 다시 검색
            for p in self.panes:
                for v in p.views():
                    if is_search(v.path) and not parse_search(v.path)[1] and v.active and not is_home(v.path):   # 빌드 6: 홈은 색인과 상관없음 (셸 다시 읽기 낭비)
                        v.reload("index-ready")

    def do_global_search(self, text):
        q = text.strip()
        if not q:
            return
        pane = self.pane()
        v = pane.view()
        if v and is_search(v.path) and not parse_search(v.path)[1]:
            v.navigate(search_path(q), record=False)     # 지금 검색 탭을 새 검색어로 (기록 안 쌓음)
        else:
            pane.add_tab(search_path(q))
        log.info("전체 검색 '%s' (칸 %d)", q, pane.idx + 1)

    def focus_global_search(self):
        if not self.searchbar.isVisible():   # 메뉴줄을 접어 둔 상태면 펼쳐야 검색칸에 커서가 들어감
            self.set_chrome_collapsed(False)
        if not self.act_gsearch.isVisible():   # 0.9.128 숨겨 둔 검색칸 → 잠깐 꺼냄 (다 쓰면 _gsearch_done 이 다시 숨김)
            self.act_gsearch.setVisible(True)
            self._tidy_top_seps()
        self.gsearch.setFocus()
        self.gsearch.selectAll()

    def winidx_check_once(self):
        """0.9.150 빌드 6 (사용자 11/25 '다른 사람들이 툴을 열었을 때 파일(내용) 검색이 안 되는 게 문제'): 처음 켤 때 한 번,
        검색 범위로 체크한 곳이 윈도우 색인에 없으면 알림 + '내용 검색에도 넣기…'. 같은 빠진 곳으로는 다시 안 물음"""
        # 0.9.178 빌드 2: '문서 내용 결과' 가 꺼져 있으면 안 함 · 켜져 있으면 뒤 스레드에서 읽고 결과만 화면 스레드에서 (0.1초 타이머, 끝나면 없앰)
        if not SETTINGS["content_search"]:
            log.info("윈도우 색인 빠진 곳 확인 건너뜀 — '문서 내용 결과' 가 꺼져 있음")
            return
        if getattr(self, "_winidx_chk", None) is not None:   # 확인 중
            return
        roots = self.search_roots_enabled()
        job = {"t0": time.perf_counter()}
        self._winidx_chk = job

        def run():
            try:
                job["r"] = winsearch.missing(roots)
            except Exception:
                log.debug("윈도우 색인 확인 실패", exc_info=True)
                job["r"] = None
        threading.Thread(target=run, daemon=True, name="winidx-once").start()
        tm = QtCore.QTimer(self)
        tm.setInterval(100)

        def poll():
            if "r" not in job:
                if time.perf_counter() - job["t0"] < WINIDX_BG_SEC:
                    return
                log.warning("윈도우 색인 빠진 곳 확인: %d초 넘어 포기", WINIDX_BG_SEC)
            tm.stop()
            tm.deleteLater()
            self._winidx_chk = None
            if job.get("r") is not None:
                self._winidx_notice(job["r"], (time.perf_counter() - job["t0"]) * 1000)
        tm.timeout.connect(poll)
        tm.start()

    def _winidx_notice(self, miss, ms):
        key = sorted(m.lower() for m in miss)
        log.info("윈도우 색인 빠진 곳 %s (전에 알린 것 %s) — 뒤에서 %.0fms", miss, SETTINGS["winidx_asked"], ms)
        if not miss or key == SETTINGS["winidx_asked"]:
            return
        SETTINGS["winidx_asked"] = key
        self.show_notice(T("이 드라이브는 파일 내용 검색이 안 됩니다 (윈도우 색인에 없음): {0}  ✕").format("  ".join(m.rstrip("\\") for m in miss)),
                         sticky=False, ms=20000, action=(T("내용 검색에도 넣기…"), self.open_search_roots))

    def open_search_roots(self):
        return self.open_settings("search")   # v0.9.105 설정 창 안에서

    def search_panel(self, after_idx=None):
        """설정 창 '검색' 안에 넣는 검색 범위 설정 (v0.9.105) → (창, 끝났을 때).
        0.9.178 빌드 1: '빠른 검색 색인 사용' 을 맨 위로, after_idx(lay) = 그 밑에 넣을 것(설정 창의 '문서 내용 결과' 체크).
        빌드 2 (12/12 실측 — 설정 창 첫 열기 4.7초: 윈도우 색인 규칙 641개 읽기 + SVN·git 폴더 285곳을 디스크에서 확인):
        윈도우 색인 확인은 화면 스레드에서 안 함 — 처음 채우기는 뒤 스레드, '문서 내용 결과' 가 꺼져 있으면 아예 안 하고 그 줄들을 숨김.
        창.winidx_sync(까닭) = 설정이 바뀌었을 때 다시 맞춤 · 창.winidx = 상태(시험용)"""
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(T("검색 범위 설정 (Search Scope)"))
        dlg.resize(520, 420)
        lay = QtWidgets.QVBoxLayout(dlg)
        # 0.9.158 (사용자 11/28 '라이트 버전' — 실측 736만 개 색인 = 메모리 약 805MB): 색인 끄기 = 가볍게
        idx_chk = QtWidgets.QCheckBox(T("빠른 검색 색인 사용 (끄면 메모리를 덜 씀 — 대신 전체 검색은 아래 범위를 그때그때 직접 훑어 느림)"))
        idx_chk.setChecked(bool(SETTINGS["search_index"]))
        idx_first = idx_chk.isChecked()   # 빌드 2: 이 창에서 바꾼 경우만 적용 (설정 ▸ 일반 '가볍게 쓰기'로 바꾼 값을 되돌리지 않게)
        idx_chk.setToolTip(T("색인 크기는 항목 100만 개에 메모리 약 110MB 입니다. 범위를 사용자 폴더처럼 좁혀도 줄어듭니다."))
        lay.addWidget(idx_chk)
        if after_idx:
            after_idx(lay)
        box = {}
        lay.addWidget(QtWidgets.QLabel(T("체크한 드라이브·폴더의 파일 이름을 색인합니다 (내용은 안 읽음). 관리자 권한 없이 실시간 반영.\n"
                                       "구글드라이브·네트워크 드라이브는 느리거나 연결이 끊기면 오래 걸릴 수 있어 기본 꺼짐.")))
        lst = QtWidgets.QListWidget()
        labels = {d: lbl for d, lbl, _on in drive_list()}
        for r in self.search_roots():
            it = QtWidgets.QListWidgetItem(labels.get(r["path"], r["path"]))
            it.setData(Qt.UserRole, r["path"])
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if r.get("on") else Qt.Unchecked)
            lst.addItem(it)
        lay.addWidget(lst, 1)
        row = QtWidgets.QHBoxLayout()

        def add_folder():
            d = QtWidgets.QFileDialog.getExistingDirectory(dlg, T("색인할 폴더 고르기"))
            if d:
                d = os.path.normpath(d)
                it = QtWidgets.QListWidgetItem(d)
                it.setData(Qt.UserRole, d)
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked)
                lst.addItem(it)

        def remove():
            for it in lst.selectedItems():
                if len(it.data(Qt.UserRole)) > 3:   # 드라이브는 지우지 않고 체크만 끔
                    lst.takeItem(lst.row(it))
        b1 = QtWidgets.QPushButton(T("폴더 추가…"))
        b1.clicked.connect(add_folder)
        b2 = QtWidgets.QPushButton(T("선택한 폴더 빼기"))
        b2.clicked.connect(remove)
        b3 = QtWidgets.QPushButton(T("지금 색인 다시 만들기"))
        b3.clicked.connect(lambda: (SEARCH.rebuild(), self.idx_btn.setText(T("색인 갱신 중"))))
        for b in (b1, b2, b3):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        info = QtWidgets.QLabel(T("지금 색인: {0:,}개 · 실시간 변경 알림 {1:,}건 · 저장 위치 bin\\index").format(SEARCH.count(), SEARCH.events) if SEARCH else "")
        info.setStyleSheet("color:#888;")
        lay.addWidget(info)
        # 0.9.150 빌드 4: 파일 내용 검색 = 윈도우 색인. 체크한 곳이 윈도우 색인에 없으면 내용이 안 찾아짐 → 알려 주고 넣기 (사용자 11/25)
        # 0.9.178 빌드 2: 윈도우 색인 줄들(빠진 곳·진행률·쓸모없는 폴더 빼기·뺀 폴더 수)은 한 묶음 — 통째로 숨기고 보임
        wwrap = QtWidgets.QWidget()
        wlay = QtWidgets.QVBoxLayout(wwrap)
        wlay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(wwrap)
        wrow = QtWidgets.QHBoxLayout()
        wlbl = QtWidgets.QLabel()
        wlbl.setWordWrap(True)
        wbtn = QtWidgets.QPushButton(T("내용 검색에도 넣기"))
        wbtn.setToolTip(T("윈도우 색인(Windows Search)에 넣어 파일 내용으로도 찾게 합니다. 관리자 허락 창이 한 번 뜹니다. 처음 색인은 몇 시간 걸릴 수 있습니다."))
        wbtn.setVisible(False)   # 빌드 2: 확인이 끝나 빠진 곳이 있을 때만 보임
        wrow.addWidget(wlbl, 1)
        wrow.addWidget(wbtn)
        wlay.addLayout(wrow)
        # 0.9.150 빌드 10 (사용자 11/26 '몇 퍼센트 남았는지'): 윈도우 색인 진행률 — 설정 창이 보일 때만 3초마다 (6ms, 관리자 권한 불필요)
        plbl = QtWidgets.QLabel()
        plbl.setStyleSheet("color:#888;")
        wlay.addWidget(plbl)
        ptm = QtCore.QTimer(dlg)

        def apply_p(done_n, left):
            if left <= 0:
                plbl.setText(T("윈도우 색인: 다 읽음 ({0:,}개)").format(done_n))
            else:
                pct = int(done_n * 100 / max(1, done_n + left))
                plbl.setText(T("윈도우 색인 진행: {0}% (읽음 {1:,} · 남음 {2:,}) — 처음엔 파일을 찾는 동안 남은 수가 늘어날 수 있음").format(pct, done_n, left))
            if not box.get("p_logged"):
                box["p_logged"] = True
                log.info("윈도우 색인 진행 읽음 %d · 남음 %d", done_n, left)

        def fail_p(ex):
            plbl.setText(T("윈도우 색인 진행을 읽지 못했습니다: {0}").format(ex))
            ptm.stop()

        def refresh_p():
            if not plbl.isVisible() and ptm.isActive() and plbl.text():
                return
            start_p()   # 0.9.178 빌드 2: 뒤 스레드에서 읽고 글자만 넣음
        ptm.timeout.connect(refresh_p)
        wjunk =QtWidgets.QCheckBox(T("넣을 때 내용 검색에 쓸모없는 폴더는 빼기 (유니티 Library · .svn · .git · venv · node_modules 등 — 처음 색인이 빨라짐)"))
        wjunk.setChecked(bool(SETTINGS["winidx_skip_junk"]))
        wjunk.toggled.connect(lambda on: SETTINGS.__setitem__("winidx_skip_junk", bool(on)))
        wlay.addWidget(wjunk)
        # 0.9.150 빌드 8 (사용자 11/26 '제외하는 폴더 정보가 없음'): 내용 검색에서 빠지는 폴더 수 + 목록 창
        xrow = QtWidgets.QHBoxLayout()
        xlbl = QtWidgets.QLabel()
        xlbl.setStyleSheet("color:#888;")
        xbtn = QtWidgets.QPushButton(T("뺀 폴더 보기…"))
        xrow.addWidget(xlbl, 1)
        xrow.addWidget(xbtn)
        wlay.addLayout(xrow)

        def calc_x():   # 위젯을 안 건드림 → 뒤 스레드에서도 부름
            user, dflt = winsearch.excluded()
            return user, dflt, winsearch.ours_excluded()

        def apply_x(user, dflt, ours):
            n4 = sum(1 for p in user if p.lower() in ours)
            xlbl.setText(T("내용 검색에서 빠지는 폴더: 4Dir 가 뺀 것 {0}개 · 그 밖에 뺀 것 {1}개 · 윈도우 기본 {2}개").format(n4, len(user) - n4, len(dflt)))
            log.info("윈도우 색인 뺀 폴더: 4Dir %d · 그 밖 %d · 기본 %d", n4, len(user) - n4, len(dflt))
            return user, dflt, ours

        def show_x():
            # 0.9.178 빌드 2: 화면 스레드에서 안 읽음 — 뒤 확인이 가져온 최근 목록으로 바로 엶, 아직 없으면 뒤에서 확인한 뒤 엶
            if box.get("x") is None:
                if not box.get("x_wait"):
                    box["x_wait"] = True
                    xbtn.setEnabled(False)

                    def opened(_left):
                        box.pop("x_wait", None)
                        xbtn.setEnabled(True)
                        if box.get("x") is not None:
                            show_x()
                    look("뺀 폴더 보기", after=opened)
                return
            user, dflt, ours = box["x"]
            log.info("뺀 폴더 보기 창: 4Dir·그 밖 %d · 기본 %d (최근 확인한 목록)", len(user), len(dflt))
            d = QtWidgets.QDialog(dlg)
            d.setWindowTitle(T("내용 검색에서 빠지는 폴더"))
            d.resize(720, 520)
            v = QtWidgets.QVBoxLayout(d)
            v.addWidget(QtWidgets.QLabel(T("이 폴더 안 파일은 이름으로는 찾아지지만 내용으로는 안 찾아집니다. 바꾸려면 윈도우 '색인 옵션'에서 고칩니다.")))
            tr = QtWidgets.QTreeWidget()
            tr.setHeaderHidden(True)
            groups = [(T("4Dir 가 뺀 것"), [p for p in user if p.lower() in ours]),
                      (T("그 밖에 뺀 것 (윈도우·다른 프로그램·사용자)"), [p for p in user if p.lower() not in ours]),
                      (T("윈도우 기본"), dflt)]
            for title, items in groups:
                g = QtWidgets.QTreeWidgetItem([f"{title}  ({len(items)})"])
                f = g.font(0); f.setBold(True); g.setFont(0, f)
                for p in items:
                    g.addChild(QtWidgets.QTreeWidgetItem([p]))
                tr.addTopLevelItem(g)
                g.setExpanded(len(items) <= 50)
            v.addWidget(tr, 1)
            hb = QtWidgets.QHBoxLayout()
            bopt = QtWidgets.QPushButton(T("윈도우 색인 옵션 열기"))
            bopt.clicked.connect(lambda: subprocess.Popen(["control.exe", "srchadmin.dll"]))
            bcopy = QtWidgets.QPushButton(T("목록 복사"))
            bcopy.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(
                "\r\n".join(f"[{t}]\r\n" + "\r\n".join(it) for t, it in groups)))
            bclose = QtWidgets.QPushButton(T("닫기"))
            bclose.clicked.connect(d.accept)
            for b in (bopt, bcopy):
                hb.addWidget(b)
            hb.addStretch(1)
            hb.addWidget(bclose)
            v.addLayout(hb)
            d.exec()
        xbtn.clicked.connect(show_x)

        def checked_paths():
            return [lst.item(i).data(Qt.UserRole) for i in range(lst.count()) if lst.item(i).checkState() == Qt.Checked]

        def calc_w(paths):   # 위젯을 안 건드림 → 뒤 스레드에서도 부름
            miss = winsearch.missing(paths)
            # 빌드 9 (사용자 11/26 '.svn 은 빼도 svn 자체를 빼면 작업 데이터 검색이 안 되잖아'): 통째로 빠진 SVN·git 작업 폴더
            repos = []
            try:
                repos = winsearch.excluded_repos(paths)
            except Exception:
                log.debug("빠진 작업 폴더 찾기 실패", exc_info=True)
            return miss, repos

        def apply_w(miss, repos):
            box["metas"] = [m for _p, ms in repos for m in ms]
            if miss:
                wlbl.setText(T("파일 내용 검색이 안 되는 곳 (윈도우 색인에 없음): {0}").format("  ".join(m.rstrip("\\") for m in miss)))
                wlbl.setStyleSheet("color:#c0392b;")
            elif repos:
                wlbl.setText(T("SVN·git 작업 폴더 {0}개가 내용 검색에서 통째로 빠져 있음 — 넣으면 .svn·.git 만 빼고 넣음").format(len(repos)))
                wlbl.setStyleSheet("color:#c0392b;")
            else:
                wlbl.setText(T("파일 내용 검색: 체크한 곳 모두 윈도우 색인에 들어 있음"))
                wlbl.setStyleSheet("color:#2e7d32;")
            wbtn.setVisible(bool(miss or repos))
            log.info("내용 검색 빠진 곳 %d · 통째로 빠진 작업 폴더 %d", len(miss), len(repos))
            return miss + [p for p, _ms in repos]

        # ---- 0.9.178 빌드 2: 윈도우 색인을 읽는 일은 전부 뒤 스레드 (처음 채우기 · 범위 체크 바꿈 · 3초마다 진행률 · 단추 두 개).
        #   일(job)마다 결과를 상자에 담고 이 창의 타이머(btm — 일이 있을 때만 40ms)가 꺼내 화면에 넣음
        #   → 계산 중에 창이 닫히면 타이머도 같이 없어져 아무 일도 안 일어남. WINIDX_BG_SEC(15초) 넘게 안 끝나면 포기(스레드는 혼자 끝남).
        #   확인(look)은 일련번호를 매겨 마지막 것만 화면에 넣음 (옛 계산이 '넣기' 직후의 새 글자를 덮지 않게)
        jobs = []
        btm = QtCore.QTimer(dlg)
        btm.setInterval(40)

        def start_job(name, fn, then, limit=WINIDX_BG_SEC):
            job = {"name": name, "then": then, "t0": time.perf_counter(), "limit": limit}

            def run():
                try:
                    job["r"] = fn()
                except Exception as ex:
                    log.warning("윈도우 색인 뒤 작업 실패 (%s)", name, exc_info=True)
                    job["ex"] = ex
            threading.Thread(target=run, daemon=True, name="winidx-" + name).start()
            jobs.append(job)
            btm.start()
            return job

        def poll_jobs():
            now = time.perf_counter()
            for job in list(jobs):
                if "r" in job or "ex" in job:
                    jobs.remove(job)
                    job["then"](job.get("r"), job.get("ex"))
                elif job["limit"] and now - job["t0"] > job["limit"]:
                    jobs.remove(job)
                    log.warning("윈도우 색인 뒤 작업 (%s): %d초 넘어 포기", job["name"], job["limit"])
                    job["then"](None, "timeout")
            if not jobs:
                btm.stop()
        btm.timeout.connect(poll_jobs)

        def calc_all(paths):   # 뒤 스레드
            t0 = time.perf_counter()
            r = {"x": calc_x(), "w": calc_w(paths)}
            try:
                r["p"] = winidx_progress_bg()
            except Exception as ex:
                r["p_err"] = ex
            r["ms"] = (time.perf_counter() - t0) * 1000
            return r

        def look(why, after=None, force=False):
            """윈도우 색인 확인을 뒤에서 시작 → 끝나면 글자에 넣고 after(남은 빠진 곳 목록, 못 했으면 None).
            이미 확인 중이면 끝난 뒤 한 번 더(again), force 면 바로 새로 시작하고 옛 것은 버림"""
            if not SETTINGS["content_search"]:
                if after:
                    after(None)
                return
            if after:
                box.setdefault("after", []).append(after)
            if box.get("looking") and not force:
                box["again"] = why
                return
            box["seq"] = seq = box.get("seq", 0) + 1
            box["looking"] = True
            box.pop("again", None)
            paths = checked_paths()
            if not wlbl.text():
                wlbl.setText(T("확인 중…"))
                wlbl.setStyleSheet("color:#888;")
            start_job("look", lambda: calc_all(paths), lambda r, err: look_done(seq, r, err))
            box["bg_runs"] = box.get("bg_runs", 0) + 1
            log.info("윈도우 색인 확인 시작(뒤) %d번째 — %s · 체크한 곳 %d", seq, why, len(paths))

        def look_done(seq, r, err):
            if seq != box.get("seq"):
                log.info("윈도우 색인 확인(뒤) %d번째 결과 버림 — 더 새 확인(%d번째)이 있음", seq, box.get("seq"))
                return
            box["looking"] = False
            left = None
            if not SETTINGS["content_search"]:   # 계산하는 사이 꺼짐
                log.info("윈도우 색인 확인(뒤) — 그 사이 꺼져 버림")
            elif err is not None:
                if wlbl.text() == T("확인 중…"):
                    wlbl.setText("")
                if err == "timeout":   # 윈도우 검색 서비스가 답을 안 함 → 진행률 타이머도 멈춤 (다시 켜거나 범위를 바꾸면 다시 해 봄)
                    fail_p(f"{WINIDX_BG_SEC}s")
                log.info("윈도우 색인 확인(뒤) 실패: %s", str(err)[:200])
            else:
                box["x"] = r["x"]
                user, dflt, ours = apply_x(*r["x"])
                miss, repos = r["w"]
                left = apply_w(miss, repos)
                if "p" in r:
                    apply_p(*r["p"])
                else:
                    fail_p(r.get("p_err"))
                n4 = sum(1 for p in user if p.lower() in ours)
                log.info("윈도우 색인 확인(뒤) %.0fms: 빠진 곳 %d · 작업 폴더 %d · 뺀 폴더 4Dir %d · 그 밖 %d · 기본 %d",
                         r["ms"], len(miss), len(repos), n4, len(user) - n4, len(dflt))
            box["bg_done"] = box.get("bg_done", 0) + 1
            for fn in box.pop("after", []):
                fn(left)
            again = box.pop("again", None)
            if again:
                look(again)

        def start_p():   # 3초마다 진행률 (뒤에서 읽음). 확인 중이면 그쪽이 같이 읽어 오므로 쉼
            if box.get("looking") or box.get("p_busy"):
                return
            box["p_busy"] = True

            def then(r, err):
                box["p_busy"] = False
                if not SETTINGS["content_search"]:
                    return
                if err is not None:
                    fail_p(f"{WINIDX_BG_SEC}s" if err == "timeout" else err)
                else:
                    apply_p(*r)
            start_job("progress", winidx_progress_bg, then)

        def sync_content(why="처음"):
            """'문서 내용 결과' 설정대로 윈도우 색인 줄들을 보이거나 숨김. 켜져 있으면 뒤에서 확인 + 진행률 3초 타이머, 꺼져 있으면 아무것도 안 읽음"""
            on = bool(SETTINGS["content_search"])
            if box.get("on") is on:   # 그대로면 아무것도 안 함
                return
            box["on"] = on
            wwrap.setVisible(on)
            wwrap.setProperty("findSkip", not on)   # 설정 찾기가 숨긴 줄로 데려가지 않게
            if on:
                ptm.start(3000)
                look(why)
            else:
                ptm.stop()
                log.info("윈도우 색인 확인 건너뜀 — '문서 내용 결과' 가 꺼져 있음 (%s)", why)
        dlg.winidx_sync = sync_content
        dlg.winidx = box
        WINIDX_PANELS[:] = [p for p in WINIDX_PANELS if shiboken6.isValid(p)] + [dlg]
        dlg.destroyed.connect(lambda *_: WINIDX_PANELS.__setitem__(slice(None), [p for p in WINIDX_PANELS if p is not dlg]))   # 닫히면 뺌
        for lb in (wlbl, plbl, xlbl):   # 나중에 채워지는 글자도 마우스로 끌어 복사 (설정 창의 글자 복사는 만들 때 글자가 있는 칸만 잡음)
            lb.setTextInteractionFlags(lb.textInteractionFlags() | Qt.TextSelectableByMouse)
        box["ui"] = {"wrap": wwrap, "wlbl": wlbl, "xlbl": xlbl, "plbl": plbl, "wbtn": wbtn, "xbtn": xbtn, "ptm": ptm, "btm": btm, "list": lst, "jobs": jobs}

        def add_w():
            # 0.9.178 빌드 2: 빠진 곳 다시 읽기 + 넣기를 한 스레드에서, 끝나면 뒤에서 다시 확인(옛 확인은 버림)한 뒤 알림
            if box.get("busy"):
                return
            box["busy"] = True
            wbtn.setEnabled(False)
            wbtn.setText(T("넣는 중…"))
            skip = wjunk.isChecked()
            paths = checked_paths()

            def work():
                miss, repos = calc_w(paths)
                targets = miss + [p for p, _ms in repos]
                if not targets:
                    return None
                return winidx_add_with_junk(targets, skip, [m for _p, ms in repos for m in ms])

            def added(res, err):
                def shown(left):
                    box["busy"] = False
                    wbtn.setEnabled(True)
                    wbtn.setText(T("내용 검색에도 넣기"))
                    if res is None and err is None:   # 그 사이 넣을 것이 없어짐
                        return
                    _ok, msg = res if res is not None else (False, str(err))
                    if msg == "cancel":
                        self.show_notice(T("관리자 허락을 하지 않아 윈도우 색인에 넣지 않았습니다  ✕"), ms=5000)
                    elif left is not None and not left:
                        self.show_notice(T("윈도우 색인에 넣었습니다. 처음 색인은 몇 시간 걸릴 수 있습니다  ✕"), ms=8000)
                    else:
                        self.show_notice(T("윈도우 색인에 넣지 못했습니다: {0}  ✕").format(msg), ms=8000)
                log.info("윈도우 색인에 넣기 끝: %s%s → 뒤에서 다시 확인", res, f" 오류 {err}" if err is not None else "")
                look("넣은 뒤", after=shown, force=True)
            start_job("add", work, added, limit=0)   # 관리자 허락 창을 기다리므로 시간 제한 없음 (add_scopes 안에 120초 제한)
        wbtn.clicked.connect(add_w)
        lst.itemChanged.connect(lambda _it: look("범위 체크 바꿈"))
        sync_content()
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.button(QtWidgets.QDialogButtonBox.Ok).setText(T("적용"))
        bb.button(QtWidgets.QDialogButtonBox.Cancel).setText(T("되돌리기"))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)

        def done(r):
            if not r:
                return
            roots = [{"path": lst.item(i).data(Qt.UserRole), "on": lst.item(i).checkState() == Qt.Checked} for i in range(lst.count())]
            old = self.index_roots()
            SETTINGS["search_roots"] = roots
            if idx_chk.isChecked() != idx_first and bool(idx_chk.isChecked()) != bool(SETTINGS["search_index"]):
                self.set_search_index(idx_chk.isChecked())   # 빌드 4: CPU 표시도 같이 (가볍게 쓰기와 같은 길)
                self.show_notice(T("검색 범위를 저장했습니다  ✕"), ms=1500)
                return
            new = self.index_roots()
            log.info("검색 범위 %s → %s", old, new)
            if [x.lower() for x in old] != [x.lower() for x in new]:
                self.idx_btn.setText(T("색인 만드는 중"))
                SEARCH.set_roots(new)
            self.show_notice(T("검색 범위를 저장했습니다  ✕"), ms=1500)
        return dlg, done

    # ---------------------------------------------------------- 상단 메뉴 + 레이아웃 아이콘
    def _build_top_bar(self):
        tb = QtWidgets.QToolBar(T("메뉴"))
        tb.setObjectName("topBar")
        tb.setMovable(False)
        tb.setIconSize(QtCore.QSize(22, 18))
        self.addToolBar(tb)
        self.topbar = tb
        # 맨 앞 = 접기 버튼 (맨 끝에 두면 창이 좁을 때 '…' 안으로 밀림)
        fold = tb.addAction("▲", lambda: self.set_chrome_collapsed(True))
        fold.setToolTip(T("메뉴·즐겨찾기 접기") + " (Ctrl+Shift+M)")
        #   메뉴줄 맨 앞 앱 아이콘은 뺌 — 창 제목줄 아이콘과 중복(10/2 사용자 지시)

        self.top_menus = []   # (이름, 채우는 함수) — 명령 찾기가 메뉴 항목도 모음 (v0.9.89)

        def menu_btn(text, filler, tip=""):
            self.top_menus.append((text, filler))
            b = QtWidgets.QToolButton()
            b.setText(text)
            b.setToolTip(tip)   # 빌드 13 사용자: 모든 메뉴·기능에 풍선 도움말
            b.setPopupMode(QtWidgets.QToolButton.InstantPopup)
            b.setAutoRaise(True)
            m = QtWidgets.QMenu(b)
            m.aboutToShow.connect(lambda: filler(m))
            b.setMenu(m)
            tb.addWidget(b)
            return b

        menu_btn(T("보기"), self._fill_main_view_menu, T("보기 — 칸 나누기 · 탐색 창 · 미리보기 · 항상 위 등 화면 표시"))
        # v0.9.93 사용자 11/4: 글자 메뉴 '레이아웃'은 빼고 도구줄 레이아웃 버튼(고르기 창)만 — 명령 찾기에는 계속 나오게 목록만 남김
        self.top_menus.append((T("레이아웃"), self._fill_layout_menu))
        self.top_menus.append((T("즐겨찾기"), self._fill_fav_menu))   # v0.9.102 메뉴줄에서 뺌(즐겨찾기 바 글자로) — 명령 찾기엔 남김
        self.top_menus.append((T("창 저장/불러오기"), self._fill_session_menu))   # v0.9.103 사용자 11/5: 도구 메뉴 안으로 (명령 찾기엔 남김)
        menu_btn(T("도구"), self._fill_tool_menu, T("도구 — 메모 창 · 창 저장/불러오기 · 폴더 비교 · 찾기 등"))
        self.top_menus.append((T("설정"), self._fill_settings_menu))   # 명령 찾기용 목록 (v0.9.103)
        # v0.9.104 사용자 11/5: 설정은 톱니 아이콘 → 카테고리 설정 창
        self.btn_settings = QtWidgets.QToolButton()
        self.btn_settings.setIcon(gear_icon())
        self.btn_settings.setAutoRaise(True)
        self.btn_settings.setToolTip(T("설정") + "  (Ctrl+,)")
        self.btn_settings.clicked.connect(lambda: self.open_settings())
        # 미리보기 창 켜기/끄기 — 도구 오른쪽 (v0.9.59, 사용자 요청)
        self.act_preview = tb.addAction(preview_icon(), T("미리보기 창"), lambda: self.toggle_preview())
        self.act_preview.setCheckable(True)
        self.act_preview.setChecked(bool(SETTINGS["preview_pane"]))
        # v0.9.108 메모 창 켜기/끄기 (미리보기 버튼 옆)
        self.btn_memo = QtWidgets.QToolButton()
        self.btn_memo.setIcon(memo_icon())   # 빌드 7: 글자 📝 대신 그린 노란 메모지 + 빨간 펜 (작고 흐려 안 보였음)
        self.btn_memo.setCheckable(True)
        self.btn_memo.setAutoRaise(True)
        self.btn_memo.setToolTip(T("메모 창") + "  (Alt+M)")
        self.btn_memo.clicked.connect(lambda: self.toggle_memo())
        self.act_memo = tb.addWidget(self.btn_memo)
        self.btn_calc = QtWidgets.QToolButton()   # 0.9.111 빌드 4 (사용자 '계산기도 아이콘')
        self.btn_calc.setIcon(toolicons.icon("calc", 20))
        self.btn_calc.setAutoRaise(True)
        self.btn_calc.setToolTip(T("계산기") + "  (Alt+C)")
        self.btn_calc.clicked.connect(lambda: self.toggle_calc())
        self.act_calc = tb.addWidget(self.btn_calc)
        # 0.9.173 빌드 3 (사용자 12/8 '화면 캡처 아이콘 추가'): 누르면 영역 캡처, 옆 ▾ = 캡처 메뉴 전부
        self.btn_cap = QtWidgets.QToolButton()
        self.btn_cap.setIcon(toolicons.icon("capture", 20))
        self.btn_cap.setAutoRaise(True)
        self.btn_cap.setPopupMode(QtWidgets.QToolButton.MenuButtonPopup)
        cap_m = QtWidgets.QMenu(self.btn_cap)
        cap_m.aboutToShow.connect(lambda: self._fill_cap_menu(cap_m))
        self.btn_cap.setMenu(cap_m)
        self.btn_cap.clicked.connect(lambda: capture_action("cap_region", 150))
        self._cap_tip()
        self.act_cap = tb.addWidget(self.btn_cap)
        # 빌드 27 (사용자 11/6): 형식 단추 줄(데이터 종류 칩) 켜기/끄기 — 모든 창·칸에 적용
        self.btn_chips = QtWidgets.QToolButton()
        self.btn_chips.setIcon(chips_icon())
        self.btn_chips.setCheckable(True)
        self.btn_chips.setChecked(bool(OPTS["type_chips"]))
        self.btn_chips.setAutoRaise(True)
        self.btn_chips.setToolTip(T("형식 단추 줄 보이기/숨기기 ([전체][JPG][PSD]…) — 모든 칸"))
        self.btn_chips.clicked.connect(lambda: self.toggle_opt("type_chips"))
        self.act_chips = tb.addWidget(self.btn_chips)
        # 0.9.109 빌드 3 사용자 단추 (도구 ▸ 사용자 단추 편집…) — 없으면 안 보임
        self.ubar = QtWidgets.QWidget()
        self.ubar_lay = QtWidgets.QHBoxLayout(self.ubar)
        self.ubar_lay.setContentsMargins(0, 0, 0, 0)
        self.ubar_lay.setSpacing(2)
        self.act_ubar = tb.addWidget(self.ubar)
        self.build_user_buttons()
        # 빌드 20 복사 대기열: 복사·이동이 여러 개면 하나씩 — 기다리는 게 있을 때만 '⏳ 대기 n' 이 보임 (누르면 목록·취소·멈춤)
        self.btn_queue = QtWidgets.QToolButton()
        self.btn_queue.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.btn_queue.setAutoRaise(True)
        self.btn_queue.setToolTip(T("복사 대기열 — 복사·이동을 하나씩 차례로 (기다리는 것 취소·멈춤)"))
        qm = QtWidgets.QMenu(self.btn_queue)
        qm.aboutToShow.connect(lambda qm=qm: self._fill_queue_menu(qm))
        self.btn_queue.setMenu(qm)
        self.act_queue = tb.addWidget(self.btn_queue)
        self.act_queue.setVisible(False)
        QUEUE_SIG.changed.connect(self._queue_ui)
        self.act_preview.setToolTip(T("미리보기 창") + (f" ({key_text('toggle_preview')})" if key_text("toggle_preview") else ""))
        tb.addSeparator()
        # v0.9.92 사용자 11/4: 레이아웃이 많아져 도구줄엔 버튼 하나(지금 배치 그림) → 누르면 고르기 창(LayoutPopup)
        self.layout_group = QtGui.QActionGroup(self)
        self.layout_actions = {}
        for key, label in LAYOUTS:
            a = QtGui.QAction(layout_icon(key, 40, 32), label, self)
            a.triggered.connect(lambda _c=False, k=key: self.set_layout(k, equalize=True))
            a.setToolTip(label)
            a.setCheckable(True)
            self.layout_group.addAction(a)
            self.layout_actions[key] = a
        self.act_grid = QtGui.QAction(layout_icon(grid_key(3, 3), 40, 32), T("직접 지정"), self)
        self.act_grid.triggered.connect(self.open_grid_dialog)
        self.act_grid.setToolTip(T("레이아웃: 직접 지정 (가로 x 세로)…"))
        self.act_grid.setCheckable(True)
        self.layout_group.addAction(self.act_grid)
        self.layout_btn = QtWidgets.QToolButton()
        self.layout_btn.setObjectName("layoutBtn")
        self.layout_btn.setAutoRaise(True)
        self.layout_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.layout_btn.setText(T("레이아웃") + " ▾")
        self.layout_btn.clicked.connect(self.show_layout_popup)
        self.act_layout = tb.addWidget(self.layout_btn)
        tb.addSeparator()
        self.act_top = tb.addAction(T("📌 항상 위"), self.toggle_on_top)
        self.act_top.setCheckable(True)
        self.act_top.setChecked(SETTINGS["on_top"])
        self.act_top.setToolTip(T("다른 창 위에 항상 표시 (켜기/끄기)"))
        tb.addWidget(self.btn_settings)   # 0.9.109 빌드 1 (사용자 11/6): 설정 톱니는 '항상 위' 뒤로
        # 알림 줄 (비정상 종료 복원·언어 바꿈 등) — 클릭하면 닫힘.
        # 상단 메뉴줄 안에 두면 창이 좁을 때 '…' 안으로 밀려 안 보임(10/2 사용자 지적, 1168px 재현) → 메뉴줄 아래 한 줄로
        self.notice = QtWidgets.QPushButton()
        self.notice.setObjectName("notice")
        self.notice.setFlat(True)
        self.notice.setCursor(Qt.PointingHandCursor)
        self.notice.setStyleSheet("text-align:left;")
        self.notice.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.notice.clicked.connect(self.hide_notice)
        self.notice.setVisible(False)
        self.notice_act = QtWidgets.QPushButton()   # 알림 옆 버튼 (비정상 종료·멈춤 → 문제 보고 만들기)
        self.notice_act.setObjectName("noticeAct")
        self.notice_act.setCursor(Qt.PointingHandCursor)
        self.notice_act.setVisible(False)
        self.notice_act.clicked.connect(self._notice_act_clicked)
        self.notice_act2 = QtWidgets.QPushButton()   # 보조 버튼 (예: 새 버전 '이 버전 건너뛰기', v0.9.63)
        self.notice_act2.setObjectName("noticeAct2")
        self.notice_act2.setCursor(Qt.PointingHandCursor)
        self.notice_act2.setVisible(False)
        self.notice_act2.clicked.connect(self._notice_act2_clicked)
        self.notice_close = QtWidgets.QToolButton()   # v0.9.96 알림 닫기 ✕ (11/5 사용자: 글 끝의 ✕ 가 안 보여 어딜 눌러 닫는지 몰랐음)
        self.notice_close.setObjectName("noticeClose")
        self.notice_close.setText("✕")
        self.notice_close.setToolTip(T("닫기"))
        self.notice_close.setAutoRaise(True)
        self.notice_close.setStyleSheet("QToolButton{font-size:15px; font-weight:bold; padding:0 8px;}")
        self.notice_close.setCursor(Qt.PointingHandCursor)
        self.notice_close.setVisible(False)
        self.notice_close.clicked.connect(lambda: (log.info("알림 닫기 ✕"), self.hide_notice()))
        self._notice_fn2 = None
        self._notice_fn = None
        # 전체 검색칸부터 끝까지는 따로 된 줄(같은 높이 오른쪽) — 창이 좁아도 검색칸이 '»' 안으로 숨지 않게 (v0.9.70: Ctrl+Alt+F 로 불러도 커서를 못 넣던 문제)
        tb = QtWidgets.QToolBar(T("전체 검색"))
        tb.setObjectName("topBar")
        tb.setMovable(False)
        tb.setIconSize(QtCore.QSize(22, 18))
        self.addToolBar(tb)
        self.searchbar = tb
        self.gsearch = QtWidgets.QLineEdit()
        self.gsearch.setObjectName("gsearch")
        self.gsearch.setPlaceholderText(T("🔎 전체 검색 (Ctrl+Shift+F)"))
        self.gsearch.setClearButtonEnabled(True)
        self.gsearch.setMinimumWidth(110)
        self.gsearch.setMaximumWidth(260)
        self.gsearch.setToolTip(T("색인한 드라이브·폴더에서 이름으로 바로 찾기\n"
                                "여러 단어 = 모두 포함 · *.max 같은 와일드카드 · .txt = 확장자 · \\anim\\ = 경로에 포함\n"
                                "결과는 선택된 칸의 '🔎' 탭에 · Esc = 지우기"))
        self.gs_timer = QtCore.QTimer(self)
        self.gs_timer.setSingleShot(True)
        self.gs_timer.setInterval(350)
        self.gs_timer.timeout.connect(lambda: self.do_global_search(self.gsearch.text()))
        self.gsearch.textChanged.connect(lambda _t: self.gs_timer.start())
        self.gsearch.returnPressed.connect(lambda: (self.gs_timer.stop(), self.do_global_search(self.gsearch.text())))
        self.act_gsearch = tb.addWidget(self.gsearch)
        self.idx_btn = QtWidgets.QToolButton()
        self.idx_btn.setObjectName("idxStatus")
        self.idx_btn.setAutoRaise(True)
        self.idx_btn.setText(T("색인 준비 중"))
        self.idx_btn.setToolTip(T("검색 색인 상태 — 눌러서 검색 범위 설정"))
        self.idx_btn.clicked.connect(self.open_search_roots)
        self.act_idx = tb.addWidget(self.idx_btn)
        # v0.9.93 사용자 11/4: 탐색기 점검 ↔ 전체 검색칸 자리 바꿈 → 검색칸·색인 오른쪽으로
        tb.addSeparator()
        self.act_check = tb.addAction(T("Explorer Check (탐색기 점검)"), self.open_check)
        sp = QtWidgets.QWidget()
        sp.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        self._top_sp = tb.addWidget(sp)   # 0.9.128 구분선 정리 때 '항목' 으로 안 셈
        # CPU·GPU 사용량 (1초마다, 창 최소화·표시 끔이면 멈춤)
        self.mon_label = DblClickLabel()   # 0.9.138 빌드 3 사용자: 더블클릭 → 작업 관리자
        self.mon_label.setObjectName("sysmon")
        self.mon_label.setToolTip(T("누르면 작업 관리자를 엽니다"))
        self.mon_label.doubleClicked.connect(self.open_taskmgr)
        self.mon_label.setTextFormat(Qt.RichText)
        self.mon_act = tb.addWidget(self.mon_label)
        self.mon = None
        self.mon_timer = QtCore.QTimer(self)
        self.mon_timer.setInterval(1000)   # 0.9.132 작업 관리자처럼 1초 (전엔 1.5초 — 사용자 '반응이 느림')
        self.mon_timer.timeout.connect(self._update_mon)
        # 0.9.109 빌드 2 (사용자 11/6): 메뉴 막대 끝 버전 글자 뺌 — 제목 표시줄에 이미 있음
        self.set_sysmon(SETTINGS["sysmon"], save=False)
        # 0.9.128 (사용자 11/10): 상단 줄 빈 곳 우클릭 = 보일 항목 고르기 (보기·도구·설정 톱니는 고정)
        for bar in (self.topbar, self.searchbar):
            bar.setContextMenuPolicy(Qt.CustomContextMenu)
            bar.customContextMenuRequested.connect(lambda pos, bar=bar: self._top_items_menu(bar.mapToGlobal(pos)))
        self.gsearch.editingFinished.connect(self._gsearch_done)
        self.apply_top_hidden()

    # ---------------------------------------------------------- 상단 도구줄 항목 보이기/숨기기 (0.9.128)
    def top_items(self):
        """(키, 이름) — 숨길 수 있는 상단 항목. 보기·도구 메뉴와 설정 톱니는 숨기지 못함(설정으로 돌아갈 길)"""
        return [("preview", T("미리보기 창 버튼")), ("memo", T("메모 창 버튼")), ("calc", T("계산기 버튼")), ("capture", T("화면 캡처 버튼")),
                ("chips", T("형식 단추 줄 버튼")), ("ubar", T("My메뉴 단추")), ("layout", T("레이아웃 버튼")),
                ("on_top", T("📌 항상 위")), ("search", T("전체 검색칸")), ("idx", T("검색 색인 상태")),
                ("check", T("Explorer Check (탐색기 점검)")), ("sysmon", T("CPU·GPU 사용량"))]

    def _top_act(self, key):
        return {"preview": self.act_preview, "memo": self.act_memo, "calc": self.act_calc, "capture": self.act_cap, "chips": self.act_chips,
                "ubar": self.act_ubar, "layout": self.act_layout, "on_top": self.act_top, "search": self.act_gsearch,
                "idx": self.act_idx, "check": self.act_check, "sysmon": self.mon_act}.get(key)

    def top_item_shown(self, key):
        if key == "sysmon":
            return bool(SETTINGS["sysmon"])
        return key not in (SETTINGS["top_hidden"] or [])

    def toggle_top_item(self, key):
        if key == "sysmon":   # CPU·GPU 는 원래 있던 설정(sysmon) 그대로 — 꺼지면 측정도 멈춤
            self.set_sysmon(not SETTINGS["sysmon"])
        else:
            hid = [k for k in (SETTINGS["top_hidden"] or []) if k != key]
            if self.top_item_shown(key):
                hid.append(key)
            SETTINGS["top_hidden"] = hid
        log.info("상단 도구줄 %s → %s (숨김 %s)", key, "보임" if self.top_item_shown(key) else "숨김", SETTINGS["top_hidden"])
        for w in (WINDOWS or [self]):
            w.apply_top_hidden()

    def show_all_top_items(self):
        SETTINGS["top_hidden"] = []
        if not SETTINGS["sysmon"]:
            self.set_sysmon(True)
        log.info("상단 도구줄 모두 보이기")
        for w in (WINDOWS or [self]):
            w.apply_top_hidden()

    def apply_top_hidden(self):
        hid = set(SETTINGS["top_hidden"] or [])
        for k, _n in self.top_items():
            if k in ("ubar", "sysmon"):   # My메뉴 = 단추가 있을 때만, CPU = set_sysmon 이 정함
                continue
            a = self._top_act(k)
            if a is not None:
                a.setVisible(k not in hid)
        self.build_user_buttons()
        self._tidy_top_seps()

    def _tidy_top_seps(self):
        """숨긴 항목 때문에 구분선이 겹치거나 맨 앞·뒤에 홀로 남지 않게"""
        for bar in (self.topbar, self.searchbar):
            seen, last = False, None
            for a in bar.actions():
                if a.isSeparator():
                    a.setVisible(seen)
                    if seen:
                        last = a
                    seen = False
                elif a.isVisible() and a is not getattr(self, "_top_sp", None):
                    seen = True
            if last is not None and not seen:   # 마지막 구분선 뒤에 보이는 게 없음
                last.setVisible(False)

    def fill_top_items_menu(self, m):
        h = m.addAction(T("상단 도구줄에 보일 항목"))
        h.setEnabled(False)
        for k, name in self.top_items():
            a = m.addAction(name, lambda k=k: self.toggle_top_item(k))
            a.setCheckable(True)
            a.setChecked(self.top_item_shown(k))
        m.addSeparator()
        m.addAction(T("모두 보이기"), self.show_all_top_items)

    def _top_items_menu(self, gpos):
        m = QtWidgets.QMenu(self)
        self.fill_top_items_menu(m)
        m.exec(gpos)

    def _gsearch_done(self):
        """검색칸을 숨겨 둔 채 Ctrl+Shift+F 로 잠깐 꺼냈으면, 다 쓰고 나서 다시 숨김"""
        if not self.top_item_shown("search") and self.act_gsearch.isVisible() and not self.gsearch.hasFocus():
            self.act_gsearch.setVisible(False)
            self._tidy_top_seps()

    def set_preview(self, on):
        """미리보기 창 켜기/끄기 — 빌드 18 (사용자 11/5): 메모 창처럼 4Dir 창 밖 따로 창, 켜도 칸 크기 그대로. 위치·크기 기억"""
        on = bool(on)
        dock = bool(SETTINGS["preview_dock"])
        slot = self._slot_pane()   # 0.9.153 토론 #17 칸 하나를 미리보기로
        for p in self.panes:
            if p.is_preview_slot and (not on or p is not slot):
                p.show_preview_slot(None)
        if PREVIEW_WIN is not None:
            pane = PREVIEW_WIN.pane
            if on:
                self.preview.main = self
                if slot is not None:
                    if PREVIEW_WIN.isVisible():
                        PREVIEW_WIN.save_geo()
                        PREVIEW_WIN.hide()
                    for w in WINDOWS + ([self] if self not in WINDOWS else []):
                        w.prev_host.setVisible(False)
                    slot.show_preview_slot(pane)
                    if self.active_pane is slot:   # 미리보기 칸은 '지금 칸'이 되지 않음 — 고른 파일은 다른 칸에서
                        o = self.other_pane(slot)
                        if o is not None:
                            self.active_pane = o
                            self._paint_active()
                elif dock:   # 0.9.147 오른쪽 칸
                    if PREVIEW_WIN.isVisible():
                        PREVIEW_WIN.save_geo()
                        PREVIEW_WIN.hide()
                    self._dock_preview()
                else:
                    for w in WINDOWS:
                        w.prev_host.setVisible(False)
                    if pane.parent() is not PREVIEW_WIN:
                        PREVIEW_WIN.layout().addWidget(pane)
                        pane.show()
                    PREVIEW_WIN.setStyleSheet(self.styleSheet())
                    PREVIEW_WIN.show_near(self)
                if getattr(pane, "_bare_shown", None) != pane.bare():   # 0.9.156 빌드 5: 자리마다 따로 기억한 '내용만 보기'
                    pane._bare_shown = pane.bare()
                    pane.set_bare(pane._bare_shown, save=False)
                self.preview.schedule(self)
            else:
                PREVIEW_WIN.save_geo()
                PREVIEW_WIN.hide()
                for w in WINDOWS + ([self] if self not in WINDOWS else []):
                    w.prev_host.setVisible(False)
                pane._stop_movie()
        SETTINGS["preview_pane"] = on
        for w in list(WINDOWS) + ([self] if self not in WINDOWS else []):
            if getattr(w, "act_preview", None) is not None:
                w.act_preview.setChecked(on)   # 메뉴·Alt+P 로 바꿔도 버튼 눌림 표시 맞춤
        log.info("미리보기 %s (%s)", "켬" if on else "끔", f"칸 {slot.idx}" if slot is not None else ("오른쪽 칸" if dock else "따로 창"))

    def _slot_pane(self):
        """0.9.153: 미리보기를 놓을 칸 (설정 preview_slot, 숨은 칸·칸 하나뿐이면 None → 오른쪽 칸/따로 창)"""
        k = SETTINGS["preview_slot"]
        if k is None or not isinstance(k, int) or not (0 <= k < len(self.panes)):
            return None
        p = self.panes[k]
        if p.isHidden() or len([q for q in self.panes if not q.isHidden()]) < 2:
            return None
        return p

    def set_preview_slot(self, pane):
        """0.9.153 토론 #17: 칸 하나를 미리보기로 (pane=None 이면 그 칸을 파일 목록으로 되돌리고 미리보기 끔)"""
        if pane is None:
            SETTINGS["preview_slot"] = None
            log.info("미리보기 칸 해제")
            self.set_preview(False)
        else:
            SETTINGS["preview_slot"] = self.panes.index(pane)
            log.info("미리보기 칸 = %d", SETTINGS["preview_slot"])
            self.set_preview(True)
        self.save_timer.start()

    def _dock_preview(self):
        """0.9.147: 미리보기 칸을 이 창 오른쪽 자리로 옮겨 붙임 (다른 창 자리는 숨김)"""
        pane = PREVIEW_WIN.pane
        moved = pane.parent() is not self.prev_host
        if moved:
            self.prev_host.layout().addWidget(pane)
            pane.show()
        for w in WINDOWS:
            if w is not self:
                w.prev_host.setVisible(False)
        self.prev_host.setVisible(True)
        self._apply_prev_w()
        if moved:
            log.info("미리보기 칸 붙임 → 창 %s (폭 %s)", WINDOWS.index(self) if self in WINDOWS else "-", SETTINGS["preview_dock_w"])

    def _apply_prev_w(self):
        w = max(180, int(SETTINGS["preview_dock_w"] or 340))
        total = sum(self.hsplit.sizes()) or max(self.width(), 1000)
        w = min(w, max(180, total - 300))
        self.hsplit.setSizes([max(total - w, 300), w])

    def _prev_moved(self, *_):
        if self.prev_host.isVisible():
            SETTINGS["preview_dock_w"] = self.hsplit.sizes()[1]
            self.save_timer.start()

    def set_preview_dock(self, dock):
        """0.9.147: 오른쪽 칸 ↔ 따로 창 (미리보기 우클릭·설정 창)"""
        SETTINGS["preview_dock"] = bool(dock)
        log.info("미리보기 붙이기 %s", "오른쪽 칸" if dock else "따로 창")
        if SETTINGS["preview_pane"]:
            self.set_preview(True)
        self.save_timer.start()

    def _queue_ui(self):
        q = shellops.QUEUE
        n = len(q["pending"])
        busy = q["running"] is not None
        self.act_queue.setVisible(bool(n) or (busy and (n or q["paused"])) or q["paused"])
        self.btn_queue.setText(("⏸ " if q["paused"] else "⏳ ") + T("대기 {0}").format(n))

    def _fill_queue_menu(self, m):
        m.clear()
        q = shellops.QUEUE
        if q["running"] is not None:
            a = m.addAction(T("지금: {0}").format(q["running"]["desc"]))
            a.setEnabled(False)
        if q["pending"]:
            m.addSeparator()
        for j in list(q["pending"]):
            sm = m.addMenu(T("기다림: {0}").format(j["desc"]))
            sm.addAction(T("이 작업 취소"), lambda jid=j["id"]: shellops.queue_cancel(jid))
        m.addSeparator()
        if q["paused"]:
            m.addAction(T("▶ 이어서 하기"), lambda: shellops.queue_pause(False))
        else:
            m.addAction(T("⏸ 다음 작업 멈춤 (지금 것은 계속)"), lambda: shellops.queue_pause(True))

    # ---------------------------------------------------------- 0.9.109 빌드 3 추가 기능 (창)
    def sync_dirs(self):
        """폴더 맞추기: 지금 칸(A)과 다른 칸(B) — 하위 폴더까지 비교 후 복사"""
        a = self.pane()
        b = self.other_pane(a) if a else None
        va, vb = (a.view() if a else None), (b.view() if b else None)
        bad = lambda v: v is None or v.path == THIS_PC or is_search(v.path) or devices.is_dev(v.path) or archives.is_arc(v.path) or not os.path.isdir(v.path)
        if bad(va) or bad(vb):
            self.show_notice(T("⚠ 폴더 맞추기: 두 칸에 폴더를 열어 두세요  ✕"), ms=6000)
            return None
        if os.path.normcase(va.path) == os.path.normcase(vb.path):
            self.show_notice(T("⚠ 두 칸이 같은 폴더입니다  ✕"), ms=5000)
            return None

        def trash(ps, after):
            net = ask_remote_delete(dlg, ps)   # 0.9.187 빌드 1
            if net is False:
                after()
                return
            shellops.delete(self.hwnd_int(), ps, permanent=bool(net), silent=bool(net), done=lambda res, ab: after())
        dlg = syncdirs.SyncDialog(va.path, vb.path, trash, lambda: [x.reload("sync") for x in (va, vb)], self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.setStyleSheet(self.styleSheet())
        dlg.show()
        log.info("폴더 맞추기 열기 %s ↔ %s", va.path, vb.path)
        return dlg

    def space_map(self, root=None):
        v = self.pane().view() if self.pane() else None
        root = root or (v.path if v else None)
        if not root or root == THIS_PC or is_search(root) or devices.is_dev(root) or archives.is_arc(root) or not os.path.isdir(root):
            self.show_notice(T("⚠ 디스크 사용량 트리맵: 폴더(또는 드라이브)에서 쓰세요  ✕"), ms=5000)
            return None

        def open_cb(path, is_file):
            nv = self.pane().add_tab(os.path.dirname(path) if is_file else path, activate=True)
            if is_file:
                nv.pending_select = os.path.basename(path)
            self.raise_()
            self.activateWindow()
        dlg = spacemap.SpaceMapDialog(root, open_cb, self)
        dlg.setStyleSheet(self.styleSheet())
        dlg.show()
        return dlg

    def ftp_connect(self):
        r = ftpfs.login_dialog(self, None, "/", SETTINGS["ftp_sites"])
        if r:
            remember_ftp(r[0])
            self.pane().add_tab(ftpfs.make(*r), activate=True)

    def edit_user_buttons(self):
        groups = [(cname, [(a, lbl) for a, lbl, _k, _s in rows]) for _c, cname, rows in keymap.grouped(("view", "window"))]   # 0.9.113 4Dir 기능도
        km = keymap.current(SETTINGS["keys"])   # 0.9.130 My메뉴 단축키가 겹치는지 보여 줄 표 {키 글자: 기능 이름}
        taken = {QtGui.QKeySequence(k).toString(): keymap.LABEL.get(a, a) for a, ks in km.items() for k in ks}
        dlg = userbtns.EditDialog(SETTINGS["user_buttons"], self, groups=groups, taken=taken)
        dlg.setStyleSheet(self.styleSheet())
        if dlg.exec():
            SETTINGS["user_buttons"] = dlg.result_items()
            ub = SETTINGS["user_buttons"]
            log.info("My메뉴 %d개 저장 (4Dir 기능 %d개, 구분선 %d개, 사용자 아이콘 %d개, 아이콘만 %d개, 단축키 %s)", len(ub), sum(1 for x in ub if x.get("action")),
                     sum(1 for x in ub if x.get("sep")), sum(1 for x in ub if x.get("icon")), sum(1 for x in ub if x.get("icon_only")),
                     {x.get("name"): x.get("key") for x in ub if x.get("key")})
            for w in WINDOWS:
                w.build_user_buttons()
                w.apply_keys()

    def build_user_buttons(self):
        """위쪽 도구줄의 사용자 단추 다시 만들기"""
        if not hasattr(self, "ubar_lay"):
            return
        while self.ubar_lay.count():
            it = self.ubar_lay.takeAt(0)
            if it.widget():
                it.widget().hide()   # 0.9.159: 지워지기 전까지 새 단추와 겹쳐 보이지 않게
                it.widget().deleteLater()
        items = SETTINGS["user_buttons"] or []
        for item in items:
            if item.get("sep"):   # 0.9.159 (받은 메일 11/28): 구분선 = 세로 줄
                ln = QtWidgets.QFrame()
                ln.setFrameShape(QtWidgets.QFrame.VLine)
                ln.setFixedWidth(9)
                ln.setStyleSheet("QFrame{color:%s}" % ("#5a636c" if SETTINGS["dark"] else "#b8bfc6"))
                ln.setContextMenuPolicy(Qt.CustomContextMenu)
                ln.customContextMenuRequested.connect(lambda _p: self.edit_user_buttons())
                self.ubar_lay.addWidget(ln)
                continue
            b = QtWidgets.QToolButton()
            b.setAutoRaise(True)
            ic = userbtns.icon_for(item)
            if not ic.isNull():
                b.setIcon(ic)
            txt = userbtns.show_text(item, not ic.isNull())   # 0.9.159: 아이콘만 표시 (이름 비우면 '?' 붙던 것)
            b.setText(txt)
            b.setToolButtonStyle(Qt.ToolButtonIconOnly if not txt else Qt.ToolButtonTextBesideIcon if not ic.isNull() else Qt.ToolButtonTextOnly)
            tip = keymap.LABEL.get(item["action"], item["action"]) if item.get("action") else f"{item.get('cmd', '')} {item.get('args', '')}".strip()
            if not txt and (item.get("name") or "").strip():
                tip = item["name"].strip() + "\n" + tip
            if item.get("key"):   # 0.9.130 My메뉴 자기 단축키
                tip += f"  ({item['key']})"
            elif item.get("action") and key_text(item["action"]):
                tip += f"  ({key_text(item['action'])})"
            b.setToolTip(tip + "\n" + T("우클릭 = My메뉴 편집"))
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda _p: self.edit_user_buttons())
            b.clicked.connect(lambda _c=False, item=item: self.run_user_button(item))
            self.ubar_lay.addWidget(b)
        self.act_ubar.setVisible(bool(items) and "ubar" not in (SETTINGS["top_hidden"] or []))   # 0.9.128 숨기기

    def run_user_button(self, item):
        if item.get("action"):   # 0.9.113 My메뉴의 4Dir 기능
            try:
                if not self.run_named(item["action"]):
                    self.show_notice(T("⚠ 이 기능은 이 버전에 없습니다: {0}  ✕").format(item.get("name") or item["action"]), ms=6000)
            except Exception as ex:
                log.exception("My메뉴 기능 실행 실패 %s", item["action"])
                self.show_notice(T("⚠ 실행하지 못했습니다: {0}  ✕").format(ex), ms=8000)
            return
        v = self.pane().view() if self.pane() else None
        files = [p for p in (v.selected_paths() if v else []) if not archives.is_arc(p) and not devices.is_dev(p)]
        folder = v.path if v and os.path.isdir(v.path) else ""
        op = self.other_pane(self.pane()) if self.pane() else None
        other = op.view().path if op and op.view() and os.path.isdir(op.view().path) else ""
        try:
            userbtns.run(item, {"files": files, "folder": folder, "other": other})
        except Exception as ex:
            log.exception("사용자 단추 실행 실패")
            self.show_notice(T("⚠ 실행하지 못했습니다: {0}  ✕").format(ex), ms=8000)

    def _pt_cmd(self):
        return winhook.launch_command(os.path.dirname(BIN_DIR))

    @staticmethod
    def winE_method():
        """Win+E 방식 (0.9.120, 사용자 11/10 '체크 하나로'): 윈도우 11 26H2(빌드 26300) 이상 = PowerToys, 그 밑 = 기본(레지스트리)"""
        return "pt" if datadir.PACKAGED or ptlink.registry_may_fail() else "reg"   # 0.9.183: 스토어판은 레지스트리 방식이 안 됨 → 늘 PowerToys

    def _store_unlink_notice(self):
        """0.9.183 빌드 1: 스토어판이 쓴 파일은 앱 전용 사본에만 남아 PowerToys 에는 안 지워짐 → 끊은 척하지 않고 직접 지우게 안내"""
        log.info("스토어판: PowerToys 연결은 PowerToys 에서 직접 지우도록 안내")
        self.show_notice(T("스토어판에서는 여기서 끊을 수 없습니다 — PowerToys 키보드 관리자의 편집기에서 Win+E 항목을 지워 주세요  ✕"), ms=15000,
                         action=(T("키보드 관리자 켜러 가기"), ptlink.open_kbm_settings))

    @staticmethod
    def winE_on():
        """체크 표시 = 어느 방식이든 지금 4Dir 가 Win+E 를 받게 되어 있나"""
        try:
            return bool(winhook.ours() or ptlink.linked())
        except Exception:
            log.exception("Win+E 상태 읽기 실패")
            return False

    def pt_link(self):
        """PowerToys 키보드 관리자에 Win+E → 4Dir 새 창 (0.9.119). 없으면 받는 곳, 키보드 관리자가 꺼져 있으면 그 화면 열기"""
        if datadir.PACKAGED:   # 스토어판은 앱 밖 설정 파일을 못 씀 → 그림 안내로 손으로
            self.show_notice(T("스토어판에서는 자동 연결을 할 수 없습니다 — 그림 안내대로 PowerToys 에서 직접 넣어 주세요  ✕"), ms=9000)
            self.open_pt_guide()
            return False
        if ptlink.exe_path() is None:
            self.show_notice(T("PowerToys 가 없습니다 — 설치한 뒤 다시 누르세요  ✕"), ms=9000,
                             action=(T("PowerToys 받기"), lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(ptlink.STORE_URL))))
            return False
        try:
            ok, why = ptlink.link(os.path.dirname(BIN_DIR), self._pt_cmd())
        except Exception as ex:
            log.exception("PowerToys 연결 실패")
            self.show_notice(T("⚠ PowerToys 연결 실패: {0}  ✕").format(ex), ms=10000)
            return False
        if not ok:
            msg = {"admin": T("4Dir 가 관리자 권한으로 실행 중이라 PowerToys 설정을 바꾸지 않았습니다 — 보통 권한으로 다시 켜 주세요")}.get(why, why)
            self.show_notice("⚠ " + msg + "  ✕", ms=10000)
            return False
        if ptlink.kbm_enabled() is False:
            self.show_notice(T("연결했습니다. PowerToys 설정에서 '키보드 관리자'를 켜야 동작합니다  ✕"), ms=15000,
                             action=(T("키보드 관리자 켜러 가기"), ptlink.open_kbm_settings))
        elif not ptlink.running():
            self.show_notice(T("연결했습니다. PowerToys 를 실행하면 Win+E 가 4Dir 를 엽니다  ✕"), ms=12000)
        else:
            self.show_notice(T("연결했습니다 — 이제 Win+E 를 누르면 4Dir 새 창이 열립니다  ✕"), ms=9000)
        return True

    def reg_toggle(self):
        """기본 방식 칸의 [연결]/[끊기] (0.9.120 빌드 2 — 두 칸을 따로 시험할 수 있게)"""
        try:
            if winhook.ours():
                winhook.disable()
                self.show_notice(T("기본 방식 Win+E 연결을 끊었습니다  ✕"), ms=6000)
            elif datadir.PACKAGED:
                self.show_notice(T("스토어판에서는 아직 Win+E 연결을 쓸 수 없습니다  ✕"), ms=6000)
            else:
                winhook.enable(os.path.dirname(BIN_DIR))
                self.show_notice(T("이제 Win+E 를 누르면 4Dir 가 열립니다  ✕"), ms=6000)
        except Exception as ex:
            log.exception("기본 방식 Win+E 바꾸기 실패")
            self.show_notice(T("⚠ 바꾸지 못했습니다: {0}  ✕").format(ex), ms=8000)

    def pt_toggle(self):
        """PowerToys 칸의 [지금 연결]/[끊기]"""
        if datadir.PACKAGED and ptlink.linked():
            self._store_unlink_notice()
            return
        if ptlink.linked():
            try:
                ptlink.unlink()
                self.show_notice(T("PowerToys 에서 Win+E 연결을 지웠습니다  ✕"), ms=6000)
            except Exception as ex:
                log.exception("PowerToys 연결 끊기 실패")
                self.show_notice(T("⚠ 바꾸지 못했습니다: {0}  ✕").format(ex), ms=8000)
            return
        self.pt_link()

    def open_pt_guide(self, parent=None):
        import ptguide
        if datadir.PACKAGED:   # 0.9.183 빌드 1 (스토어판 사용자 12/15): 설치 폴더 안 pythonw.exe 는 밖에서 실행 거부됨
            prog, args, start = ptlink.store_parts()
        else:
            prog, args, start = ptlink.launch_parts(os.path.dirname(BIN_DIR), self._pt_cmd())
        dlg = ptguide.PtGuide(parent or self, prog, args, start, on_auto=None if datadir.PACKAGED else self.pt_link)
        dlg.exec()

    def toggle_winE(self):
        """체크 하나 (0.9.120): 켜기 = 윈도우 버전에 맞는 방식 하나, 끄기 = 두 방식 모두 끊음 (사용자 11/10 '체크만 끄면 끊어져야')"""
        root = os.path.dirname(BIN_DIR)
        try:
            if datadir.PACKAGED and ptlink.linked():
                self._store_unlink_notice()
                return
            if self.winE_on():
                a = winhook.disable() if winhook.ours() else False
                b = ptlink.unlink() if ptlink.exe_path() or ptlink.linked() else False
                log.info("Win+E 끔 (기본 방식 %s, PowerToys %s)", a, b)
                self.show_notice(T("Win+E 는 다시 윈도우 탐색기를 엽니다  ✕"), ms=6000)
                return
            method = self.winE_method()
            log.info("Win+E 켬 — 윈도우 %s → 방식 %s", ptlink.windows_info()[0], method)
            if method == "pt":
                self.pt_link()
                return
            if datadir.PACKAGED:   # 0.9.114 빌드 2: 스토어판은 레지스트리가 앱 안에 갇혀 Win+E 연결이 안 됨
                self.show_notice(T("스토어판에서는 아직 Win+E 연결을 쓸 수 없습니다  ✕"), ms=6000)
                return
            winhook.enable(root)
            self.show_notice(T("이제 Win+E 를 누르면 4Dir 가 열립니다  ✕"), ms=6000)
        except Exception as ex:
            log.exception("Win+E 설정 실패")
            self.show_notice(T("⚠ 바꾸지 못했습니다: {0}  ✕").format(ex), ms=8000)

    def open_tag_view(self, tag):
        return self.pane().add_tab(search_path(tags.TAG_Q + tag), activate=True)

    def open_set_view(self, name):
        return self.pane().add_tab(search_path(tags.SET_Q + name), activate=True)

    def _fill_tags_menu(self, tm):
        tm.clear()
        for t in TAGS.all_tags():
            tm.addAction(f"{t}  ({TAGS.count(t)})", lambda t=t: self.open_tag_view(t))
        if not TAGS.tags:
            a = tm.addAction(T("(태그 없음 — 파일 우클릭 ▸ 태그)"))
            a.setEnabled(False)
            return
        tm.addSeparator()
        dm = tm.addMenu(T("태그 지우기"))
        for t in TAGS.all_tags():
            dm.addAction(t, lambda t=t: (TAGS.delete_tag(t), refresh_tags_ui()))

    def _fill_sets_menu(self, sm):
        sm.clear()
        for n in TAGS.all_sets():
            sm.addAction(f"📚 {n}  ({len(TAGS.sets[n])})", lambda n=n: self.open_set_view(n))
        if TAGS.sets:
            sm.addSeparator()
        sm.addAction(T("새 가상 그룹…"), self._new_set)
        if TAGS.sets:
            dm = sm.addMenu(T("가상 그룹 지우기 (파일은 그대로)"))
            for n in TAGS.all_sets():
                dm.addAction(n, lambda n=n: TAGS.delete_set(n))

    def _new_set(self):
        name, ok = QtWidgets.QInputDialog.getText(self, T("새 가상 그룹"), T("가상 그룹 이름 (흩어진 파일을 한곳에 모아 보기 — 진짜 파일은 그대로)"))
        if ok and name.strip():
            TAGS.new_set(name.strip())
            self.open_set_view(name.strip())

    def open_loc(self, p, line=None):
        """0.9.116 새 도구들 공통: 그 파일이 있는 폴더를 새 탭으로 열고 파일 고르기 (폴더면 그 폴더). line 은 무시"""
        if not p:
            return
        if os.path.isdir(p):
            self.pane().add_tab(p, activate=True)
        else:
            nv = self.pane().add_tab(os.path.dirname(p), activate=True)
            nv.pending_select = os.path.basename(p)
        log.info("도구에서 위치 열기 %s", p)
        self.raise_()
        self.activateWindow()

    def open_oplog(self):
        return open_tool(oplog.open_dialog, self, LOG_DIR, open_loc=self.open_loc)

    def find_dupes(self, v=None):
        """중복 파일 찾기 (빌드 20): 고른 폴더들(없으면 지금 폴더) 아래에서 내용이 같은 파일 → 창에서 골라 휴지통으로"""
        v = v or (self.pane().view() if self.pane() else None)
        if v is None or v.path == THIS_PC or is_search(v.path) or devices.is_dev(v.path) or archives.is_arc(v.path) or not os.path.isdir(v.path):
            self.show_notice(T("⚠ 폴더 안에서만 쓸 수 있습니다 (내 PC·검색 결과 제외)"))
            return
        roots = [p for p in v.selected_paths() if os.path.isdir(p)] or [v.path]

        open_loc = self.open_loc

        def trash(ps, after):
            net = ask_remote_delete(dlg, ps)   # 0.9.187 빌드 1
            if net is False:
                after()
                return
            shellops.delete(self.hwnd_int(), ps, permanent=bool(net), silent=bool(net), done=lambda res, ab: after())
        dlg = dupes.DupeDialog(roots, open_loc, trash, self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.setStyleSheet(self.styleSheet())
        dlg.show()

    def hwnd_int(self):
        try:
            return int(self.winId())
        except Exception:
            return 0

    def toggle_preview(self):
        """미리보기 버튼·Alt+P (메모와 같게): 꺼져 있으면 켬, 다른 창 뒤에 숨어 있으면 앞으로, 보고 있던 중이면 끔"""
        if SETTINGS["preview_pane"] and not SETTINGS["preview_dock"] and PREVIEW_WIN is not None and PREVIEW_WIN.isVisible() and not PREVIEW_WIN.was_front():
            PREVIEW_WIN.bring_front()
            if getattr(self, "act_preview", None) is not None:
                self.act_preview.setChecked(True)
            log.info("미리보기 창 앞으로")
            return
        self.set_preview(not preview_showing())

    # ---------------------------------------------------------- 메모 창 (v0.9.108)
    def folder_memo_check(self, path):
        """폴더 메모 (빌드 13): 그 폴더에 붙인 메모가 있으면 알림 줄 + [메모 보기]"""
        if not path or MEMOS is None and not os.path.exists(os.path.join(DATA_DIR, memo.FILE)):
            return
        ms = memo_store().for_folder(path)
        if not ms:
            return
        log.info("폴더 메모 %s → %d장", path, len(ms))
        mid = ms[0]["id"]

        def show():
            self.set_memo(True)
            MEMO_WIN.bring_front()
            MEMO_WIN.panel.reveal(mid)
        names = ", ".join((m.get("title") or "") for m in ms[:3])
        self.show_notice(T("📝 이 폴더 메모: {0}").format(names), action=(T("메모 보기"), show))

    def toggle_calc(self):
        """계산기 창 (0.9.111): 없으면 열고, 뒤에 숨었으면 앞으로, 앞에 있으면 닫기"""
        global CALC_WIN
        if CALC_WIN is not None and CALC_WIN.isVisible():
            if CALC_WIN.isActiveWindow():
                CALC_WIN.close()
                log.info("계산기 닫음")
                return
            CALC_WIN.raise_()
            CALC_WIN.activateWindow()
            return
        if CALC_WIN is None:
            CALC_WIN = calc.CalcWindow(SETTINGS)
            CALC_WIN.setWindowIcon(self.windowIcon())
        CALC_WIN.apply_theme(bool(SETTINGS["dark"]))   # 빌드 6: 4Dir 양식을 덮어씌우면 계산기 디자인이 지워짐(회색 기본 단추) → 계산기 것만
        if not (SETTINGS["calc_geo"] and len(SETTINGS["calc_geo"]) == 5):   # 빌드 6: 예전 크기면 4Dir 창 옆에 새로
            g = self.geometry()
            CALC_WIN.move(g.right() - CALC_WIN.width() - 40, g.top() + 80)
        CALC_WIN.show()
        CALC_WIN.raise_()
        CALC_WIN.activateWindow()
        CALC_WIN.expr.setFocus()
        log.info("계산기 열기")
        return CALC_WIN

    def toggle_memo(self):
        """📌 버튼·Alt+M·도구 메뉴 (빌드 10 사용자 '뒤에 숨으면 껐다 켜야 올라옴'): 꺼져 있으면 켬, 뒤에 숨어 있으면 앞으로, 보고 있던 중이면 끔"""
        if SETTINGS["memo_on"] and MEMO_WIN is not None and MEMO_WIN.isVisible() and not MEMO_WIN.was_front():
            MEMO_WIN.bring_front()
            self.btn_memo.setChecked(True)
            log.info("메모 창 앞으로")
            return
        self.set_memo(not SETTINGS["memo_on"])

    def set_memo(self, on, save=True):
        """메모 창 켜기/끄기 — 빌드 8 사용자 11/5 '아예 밖으로 빼자, 열 때 칸 크기가 바뀌는 건 싫다' → 4Dir 창 옆 따로 창 하나.
        모든 4Dir 창이 같은 메모 창을 씀. 위치·크기 기억"""
        global MEMO_WIN
        on = bool(on)
        if on and MEMO_WIN is None:
            MEMO_WIN = MemoWindow(self)
        if MEMO_WIN is not None:
            if on:
                MEMO_WIN.setStyleSheet(self.styleSheet())
                MEMO_WIN.show_near(self)
                MEMO_WIN.bring_front()
            else:
                MEMO_WIN.hide()
        SETTINGS["memo_on"] = on
        for w in list(WINDOWS) + ([self] if self not in WINDOWS else []):   # 만드는 중인 창(아직 목록에 없음)도
            w.btn_memo.setChecked(on)
            w.memo_panel = MEMO_WIN.panel if MEMO_WIN is not None else None
        if save:
            log.info("메모 창 %s", on)
            self.save_timer.start()

    # ---------------------------------------------------------- 공용 탐색 창 (v0.9.100 이슈 #3)
    def set_shared_side(self, on, save=True):
        """창 왼쪽 전체 높이 탐색 창 하나 — 고른 폴더는 마지막으로 고른 칸(active_pane)으로. 켜면 칸별 탐색 창은 숨김(설정은 남김)"""
        on = bool(on)
        if on and self.shared_side is None:
            self.shared_side = Sidebar()
            self.shared_side.go.connect(lambda p: self._shared_go(p, False))
            self.shared_side.goNewTab.connect(lambda p: self._shared_go(p, True))
            self.shared_host.layout().addWidget(SidePinBar(lambda: self))   # 0.9.124 폴더 고정
            self.shared_host.layout().addWidget(self.shared_side)
        SETTINGS["side_shared"] = on
        if on and save:   # 메뉴에서 '공용'을 고르면 숨김 풀고 보임
            SETTINGS["side_shared_hidden"] = False
        self.shared_host.setVisible(on and not SETTINGS["side_shared_hidden"])
        if on and self.shared_host.isVisibleTo(self):   # 이슈 #4: 시작 때는 창이 아직 안 보여 isVisible() 이 거짓 → 폭 적용을 건너뛰던 것
            self._apply_shared_w()
        for p in self.panes:
            p.set_sidebar(getattr(p, "side_on", False), save=False)
        if on:
            self.sync_shared_side()
        if save:
            log.info("공용 탐색 창 %s (폭 %s, 숨김 %s)", on, SETTINGS["side_shared_w"], SETTINGS["side_shared_hidden"])
            for w in list(WINDOWS):   # 다른 창도 같게 (전역 설정)
                if w is not self:
                    w.set_shared_side(on, save=False)
            self.save_timer.start()

    def _apply_shared_w(self):
        """공용 탐색 창 폭 = 저장한 값 (창 폭이 허락하는 만큼). 창이 아직 안 보이면 처음 보일 때 다시 (showEvent)"""
        w = max(120, int(SETTINGS["side_shared_w"] or 240))
        total = sum(self.lsplit.sizes())
        if not self.isVisible() or total <= 0:
            self._shared_w_pending = True
            total = total or max(self.width(), 1000)
        w = min(w, max(120, total - 200))
        self.lsplit.setSizes([w, max(total - w, 200)])

    def toggle_shared_visible(self):
        """공용 모드인 채로 공용 탐색 창만 숨기기/보이기 (v0.9.101 사용자 11/5) — 모든 창 같이"""
        if not SETTINGS["side_shared"]:
            return
        SETTINGS["side_shared_hidden"] = not SETTINGS["side_shared_hidden"]
        log.info("공용 탐색 창 %s", "숨김" if SETTINGS["side_shared_hidden"] else "보임")
        for w in list(WINDOWS) or [self]:
            w.set_shared_side(True, save=False)
        if self not in WINDOWS:
            self.set_shared_side(True, save=False)
        self.save_timer.start()

    def _shared_moved(self, *_):
        sizes = self.lsplit.sizes()
        if self.shared_host.isVisible():
            SETTINGS["side_shared_w"] = sizes[self.lsplit.indexOf(self.shared_host)]


    def _shared_go(self, path, new_tab):
        """공용 탐색 창에서 고른 폴더 → 대상 칸(마지막으로 고른 보이는 칸). 잠긴 탭은 칸의 이동 규칙대로 새 탭"""
        p = self.active_pane if (self.active_pane in self.panes and self.active_pane.isVisible()) else \
            next((x for x in self.panes if x.isVisible()), self.panes[0])
        log.info("공용 탐색 창 -> 칸 %d %s%s", p.idx, path, " (새 탭)" if new_tab else "")
        p.go(path, new_tab=new_tab)

    def sync_shared_side(self):
        if self.shared_side is not None and self.shared_host.isVisibleTo(self):   # 0.9.110: 창 보이기 전(시작 때 apply_state)에도 (#6 점검)
            ap = getattr(self, "active_pane", None)   # 0.9.110: 시작 중(활성 칸 정하기 전)에도 불림
            v = ap.view() if ap is not None else None
            if v is not None:
                self.shared_side.reveal(v.path)

    def _fill_main_view_menu(self, m):
        self.pane().fill_view_menu(m)
        m.addSeparator()
        sm = m.addMenu(T("탐색 창"))   # v0.9.100 칸마다 / 공용
        g = QtGui.QActionGroup(sm)
        for on, lbl in ((False, T("칸마다 (각 칸 왼쪽, ☰ 버튼)")), (True, T("공용 (창 왼쪽 하나, 고른 칸으로 열림)"))):
            a = sm.addAction(lbl, lambda on=on: self.set_shared_side(on))
            a.setCheckable(True)
            a.setChecked(bool(SETTINGS["side_shared"]) == on)
            g.addAction(a)
        sm.addSeparator()   # v0.9.101 공용 모드인 채로 숨기기
        a = sm.addAction(mlabel(T("공용 탐색 창 보이기"), "toggle_nav"), self.toggle_shared_visible)
        a.setCheckable(True)
        a.setChecked(bool(SETTINGS["side_shared"]) and not SETTINGS["side_shared_hidden"])
        a.setEnabled(bool(SETTINGS["side_shared"]))
        pv = m.addAction(T("미리보기 창") + (("	" + key_text("toggle_preview")) if key_text("toggle_preview") else ""),
                         lambda: self.toggle_preview())
        pv.setCheckable(True)
        pv.setChecked(self.preview.isVisible())
        fav = m.addAction(T("즐겨찾기 바 펼치기"), self.favbar.toggle)
        fav.setCheckable(True)
        fav.setChecked(self.favbar.expanded)
        fav.setEnabled(bool(SETTINGS["show_favbar"]))
        fl = m.addAction(T("즐겨찾기 줄 보이기"), lambda: self.toggle_setting("show_favbar"))   # 0.9.116 빌드 2
        fl.setCheckable(True)
        fl.setChecked(bool(SETTINGS["show_favbar"]))
        st = m.addAction(T("하단 상태줄 보이기"), lambda: self.toggle_setting("show_pane_status"))   # 0.9.180 이슈 #35 (빌드 2 이름: 사용자 '하단 상태줄 보이기')
        st.setCheckable(True)
        st.setChecked(bool(SETTINGS["show_pane_status"]))
        mon = m.addAction(T("CPU·GPU 사용량 표시"), lambda: self.set_sysmon(not SETTINGS["sysmon"]))
        mon.setCheckable(True)
        mon.setChecked(SETTINGS["sysmon"])
        top = m.addAction(T("항상 위"), self.toggle_on_top)
        top.setCheckable(True)
        top.setChecked(SETTINGS["on_top"])
        set_menu_tips(m)
        # v0.9.103: 화면 테마·언어·색상·창 여러 개 열기는 '설정' 메뉴로

    def open_settings(self, page=None):
        """설정 창 (v0.9.104) — 창마다 하나, 이미 열려 있으면 앞으로"""
        dlg = getattr(self, "settings_dlg", None)
        try:
            alive = dlg is not None and dlg.isVisible()
        except RuntimeError:
            alive = False
        t0 = time.perf_counter()
        if not alive:
            dlg = SettingsDialog(self)
            dlg.setStyleSheet(self.styleSheet())
            self.settings_dlg = dlg
            dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if page:
            dlg.show_page(page)
        log.info("설정 창 띄움 %.0fms (새로 만듦 %s · 쪽 %s)", (time.perf_counter() - t0) * 1000, not alive, page)   # 0.9.178 빌드 2
        return dlg

    def _fill_settings_menu(self, m):
        """메뉴줄 '설정' (v0.9.103 사용자 11/5: 설정 관련은 한곳에) — 보기·도구에 흩어져 있던 설정을 모음"""
        m.clear()
        m.addAction(T("단축키 설정…"), self.open_keys)
        m.addAction(T("색상 설정…"), self.open_colors)
        m.addAction(T("검색 범위 설정…"), self.open_search_roots)
        tm = m.addMenu(T("화면 테마"))
        grp = QtGui.QActionGroup(tm)
        for mode, label in THEMES:   # 0.9.166 빌드 4: Nord 포함
            a = tm.addAction(label, lambda md=mode: self.set_theme_mode(md))
            a.setCheckable(True)
            a.setChecked(SETTINGS["theme_mode"] == mode)
            grp.addAction(a)
        lm = m.addMenu(T("언어") + " (Language)" if i18n.lang != "en" else "Language")
        lg = QtGui.QActionGroup(lm)
        cur = SETTINGS["lang"]
        a = lm.addAction(T("윈도우 언어 따름") + f"  ({dict(i18n.LANGS).get(i18n.windows_lang(), 'English')})",
                         lambda: self.set_language(None))
        a.setCheckable(True)
        a.setChecked(cur is None)
        lg.addAction(a)
        lm.addSeparator()
        for code, name in i18n.LANGS:
            a = lm.addAction(name, lambda c=code: self.set_language(c))
            a.setCheckable(True)
            a.setChecked(cur == code)
            lg.addAction(a)
        m.addSeparator()   # 동작
        for key, lbl in (("hide_single_tab", T("탭이 하나면 탭 줄 숨기기 (새 탭: Ctrl+T)")),
                         ("tab_multirow", T("탭이 넘치면 여러 줄로")),
                         ("empty_click_up", T("빈 곳을 더블클릭하면 상위 폴더로")),
                         ("auto_refresh", T("탐색기 등 다른 프로그램에서 바뀐 것도 보이기")),
                         ("auto_resort", T("바뀌면 다시 정렬 (윈도우 기본, 끄면 새 파일은 맨 아래, F5 로 정렬)")),
                         ("delete_confirm", T("삭제할 때 휴지통으로 버릴지 영구 삭제할지 묻기")),
                         ("arc_browse", T("압축 파일(ZIP·7Z·RAR…)을 두 번 누르면 4Dir 안에서 폴더처럼 열기")),
                         ("folder_size", T("폴더 크기 계산 (크기 칸 — 네트워크 드라이브 제외)")),
                         ("keep_favbar", T("메뉴줄을 접어도 즐겨찾기 줄은 보이기"))):
            a = m.addAction(lbl, lambda key=key: self.toggle_setting(key))
            a.setCheckable(True)
            a.setChecked(bool(SETTINGS[key]))
        multi = m.addAction(T("창 여러 개 열기 허용"), self.toggle_multi)
        multi.setCheckable(True)
        multi.setChecked(SETTINGS["allow_multi"])
        multi.setToolTip(T("끄면 4Dir 는 하나만 실행되고, 다시 실행하면 기존 창이 앞으로 나옵니다"))
        a = m.addAction(T("시작할 때 새 버전 확인 (하루 한 번)"))
        a.setCheckable(True)
        a.setChecked(bool(SETTINGS["update_check"]))
        a.toggled.connect(lambda on: SETTINGS.__setitem__("update_check", on))
        a = m.addAction(T("재부팅 후 다시 열기 (켜 둔 채 윈도우를 끄면 다음 로그인 때)"))
        a.setCheckable(True)
        a.setChecked(bool(SETTINGS["resume_after_reboot"]))
        a.toggled.connect(lambda on: (SETTINGS.__setitem__("resume_after_reboot", on), log.info("재부팅 후 다시 열기 %s", on)))
        m.addAction(T("겹침 아이콘 순서 정리 (윈도우)…"), self.open_overlay_order)
        m.addSeparator()   # 백업
        m.addAction(T("설정 내보내기 (백업 파일로 저장)…"), self.export_settings)
        m.addAction(T("설정 가져오기 (백업 파일에서 되돌리기)…"), self.import_settings)
        m.addSeparator()   # v0.9.104 정보 (메뉴줄엔 안 보이지만 명령 찾기가 이 목록을 씀)
        m.addAction(T("사용법…"), self.open_guide)
        m.addAction(T("새 버전 확인"), lambda: start_update_check(self, manual=True))
        m.addAction(T("로그 폴더 열기"), lambda: open_data_dir(LOG_DIR))
        m.addAction(T("문제 보고용 로그 저장… (4Dir 폴더의 reports 에 zip)"), self.save_report)
        if SUPPORT_EMAIL:
            m.addAction(T("메일 보내기"), self.mail_support)
        set_menu_tips(m)

    # ---------------------------------------------------------- CPU·GPU 사용량
    def open_taskmgr(self):
        """0.9.138 빌드 3: CPU·GPU 사용량 더블클릭 → 윈도우 작업 관리자 (ShellExecute — 관리자 권한 요구 프로그램이라 Popen 은 740 오류)"""
        log.info("작업 관리자 열기 (사용량 누름)")
        try:
            os.startfile("taskmgr.exe")
        except OSError as e:
            log.exception("작업 관리자 열기 실패")
            self.show_notice(T("작업 관리자를 열지 못했습니다: {0}  ✕").format(e), sticky=False, ms=8000)

    def set_sysmon(self, on, save=True):
        if on and self.mon is None and not getattr(self, "_mon_loading", False):
            # 0.9.165 빌드 1 (받은 문제 보고 12/2): PDH 카운터·NVIDIA 드라이버 준비가 어떤 PC 에서 12~17초 → 화면 멈춤.
            # 뒤 스레드에서 만들고, 다 되면 _update_mon 이 받아 씀 (그 전엔 사용량 칸 비어 있음)
            self._mon_loading = True
            self._mon_gen = getattr(self, "_mon_gen", 0) + 1
            gen = self._mon_gen

            def _make():
                t0 = time.perf_counter()
                try:
                    import sysmon
                    m = sysmon.SysMon()
                    m.cpu()   # 첫 기준값
                except Exception:
                    log.exception("사용량 측정기 준비 실패")
                    m = None
                log.info("사용량 측정기 뒤에서 준비 %.0fms", (time.perf_counter() - t0) * 1000)
                self._mon_ready = (gen, m)
            threading.Thread(target=_make, daemon=True, name="sysmon-init").start()
        self.mon_act.setVisible(on)
        if on and not self.isMinimized():
            self.mon_timer.start()
            QtCore.QTimer.singleShot(300, self._update_mon)
        else:
            self.mon_timer.stop()
        if save:
            SETTINGS["sysmon"] = on
            log.info("사용량 표시 %s", on)

    def drop_sysmon(self):
        """빌드 4 가볍게 쓰기: 사용량 측정기(PDH·GPU 질의)를 놓음 — 다시 켜면 set_sysmon 이 새로 만듦"""
        self._mon_gen = getattr(self, "_mon_gen", 0) + 1   # 0.9.165 빌드 1: 뒤에서 준비 중이던 것은 버림
        self._mon_loading = False
        mon, self.mon = self.mon, None
        if mon is not None:
            try:
                getattr(mon, "close", lambda: None)()
            except Exception:
                log.debug("사용량 측정기 닫기 실패", exc_info=True)
            log.info("사용량 측정기 놓음")

    def _update_mon(self):
        rd = getattr(self, "_mon_ready", None)
        if rd is not None:   # 0.9.165 빌드 1: 뒤 스레드에서 준비 끝남
            self._mon_ready = None
            self._mon_loading = False
            gen, m = rd
            if gen == getattr(self, "_mon_gen", 0) and self.mon is None:
                self.mon = m
            elif m is not None:
                getattr(m, "close", lambda: None)()
        if not self.mon:   # 준비 중이면 다음 갱신(1.5초) 때 다시 봄
            return
        t0 = time.perf_counter()

        def col(v):
            if SETTINGS["dark"]:
                return "#ff6b6b" if v >= 85 else ("#ffb74d" if v >= 60 else "#66d17a")
            return "#c62828" if v >= 85 else ("#e08a00" if v >= 60 else "#2e7d32")
        parts = []
        c = self.mon.cpu()
        if c is not None:
            parts.append(f"CPU <b style='color:{col(c)}'>{c:3.0f}%</b>")
        g = self.mon.gpu()
        if g:
            u, used, total = g
            parts.append(f"GPU <b style='color:{col(u)}'>{u:3d}%</b>")
            parts.append(f"VRAM <b style='color:{col(used * 100 / total)}'>{used:.1f}</b>/{total:.0f}GB")
        self.mon_label.setText("&nbsp;&nbsp;".join(parts) + "&nbsp;&nbsp;")
        if self.mon.gpu_name:
            self.mon_label.setToolTip(T('{0}\n1.5초마다 갱신 · 보기 메뉴에서 끄기').format(self.mon.gpu_name) + "\n" + T("누르면 작업 관리자를 엽니다"))
        ms = (time.perf_counter() - t0) * 1000
        if ms > 20:
            log.warning("사용량 갱신 느림 %.1fms", ms)

    def changeEvent(self, ev):
        # 최소화하면 사용량 갱신·GIF 재생 멈춤 (보이지 않는데 돌 필요 없음)
        if ev.type() == QtCore.QEvent.ActivationChange and self.isActiveWindow() and getattr(self, "preview", None) is not None:
            if (SETTINGS["preview_pane"] and PREVIEW_WIN is not None and self.preview.window() is not self
                    and (SETTINGS["preview_dock"] or self._slot_pane() is not None)):
                self.set_preview(True)   # 0.9.147 붙인 칸은 지금 쓰는 창으로 · 0.9.153 빌드 2: 미리보기 칸에 둔 것은 빼 가지 않음(전엔 오른쪽 칸으로 옮김)
            self.preview.schedule(self)   # 빌드 18: 다른 4Dir 창을 쓰면 미리보기도 그 창의 고른 파일로
        if ev.type() == QtCore.QEvent.WindowStateChange and hasattr(self, "mon_timer"):
            if self.isMinimized():
                self.mon_timer.stop()
            elif SETTINGS["sysmon"]:
                self.mon_timer.start()
        # 창이 다시 활성화됨(TortoiseSVN 커밋·업데이트 창에서 돌아옴 등) → 보이는 탭의 SVN 장부가 바뀌었으면 상태만 다시 읽음
        if ev.type() == QtCore.QEvent.ActivationChange and self.isActiveWindow() and self in WINDOWS:
            WINDOWS.remove(self)
            WINDOWS.append(self)
        if ev.type() == QtCore.QEvent.ActivationChange and self.isActiveWindow() and hasattr(self, "panes"):
            for p in self.panes:
                v = p.view() if p.isVisible() else None
                if v is not None:
                    v.svn_changed()
        super().changeEvent(ev)

    # ---------------------------------------------------------- 마우스 뒤로/앞으로 (앱 전체 이벤트 필터)
    def eventFilter(self, obj, ev):
        t = ev.type()
        if t != QtCore.QEvent.MouseButtonPress and t != QtCore.QEvent.KeyPress and not (
                t == QtCore.QEvent.MouseButtonDblClick and ev.button() in (Qt.BackButton, Qt.ForwardButton)):   # 빌드 4 사이드 버튼 두 번 누름
            return False
        if t == QtCore.QEvent.KeyPress and (ev.modifiers() & Qt.AltModifier or ev.nativeScanCode() == 0x0D) \
                and obj is QtWidgets.QApplication.focusWidget() and isinstance(obj, QtWidgets.QWidget) and obj.window() is self:
            # 0.9.112 빌드 4 진단: Alt+= 반응 없음 → 기록에 vk=0x17(입력기 전자/반자) 확인 → 빌드 5 기본 키 Ctrl+= (단축키로 처리되면 여기 안 옴)
            log.info("Alt·= 키 입력 %s (key=0x%x vk=0x%x scan=0x%x 글자=%r, 위젯 %s)", keymap.event_key(ev), ev.key(),
                     ev.nativeVirtualKey(), ev.nativeScanCode(), ev.text(), type(obj).__name__)
        if t == QtCore.QEvent.KeyPress and ev.key() == Qt.Key_Escape and obj is getattr(self, "gsearch", None):
            self.gsearch.clear()
            v = self.pane().view()
            if v:
                v.view().setFocus()
            return True
        # 검색(필터)칸이 열려 있을 때 그 밖 어디든(탭줄·머리줄·다른 칸 등) 누르면 접음 (글자가 있으면 그대로)
        if t == QtCore.QEvent.MouseButtonPress and isinstance(obj, QtWidgets.QWidget) and hasattr(self, "panes"):
            for p in self.panes:
                if p.filt.isVisible() and not any(x is obj or x.isAncestorOf(obj) for x in (p.filt, p.btn_find, p.btn_deep)):
                    p.close_filter_if_empty()
        side_press = t in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick)   # 0.9.163 빌드 4: 빨리 두 번 누르면 두 번째는 '두 번 누름'으로 옴 → 그것도 뒤로/앞으로 (예전엔 목록이 두 번 누름으로 받아 커서 아래 파일이 열림, 사용자 11/30)
        if side_press and ev.button() in (Qt.BackButton, Qt.ForwardButton) and \
                keymap.mouse_action(SETTINGS["mouse"], keymap.mouse_combo(ev.button(), ev.modifiers())) != keymap.BUILTIN:
            w = obj if isinstance(obj, QtWidgets.QWidget) else None
            if w is None or w.window() is not self:
                return super().eventFilter(obj, ev)
            p = w
            while p is not None and not isinstance(p, Pane):
                p = p.parentWidget()
            pg = (p or self.pane()).view()
            if pg is None:
                return True
            lv = pg.view()
            vp = lv.viewport()
            inside = vp is w or vp.isAncestorOf(w)   # 목록 안에서 눌렀으면 그 자리 파일에, 밖이면 지금 고른 것에
            pg.mouse_override(lv, ev, vp.mapFromGlobal(ev.globalPosition().toPoint()) if inside else None)
            return True
        if side_press and ev.button() in (Qt.BackButton, Qt.ForwardButton):
            kind, back = T("마우스 버튼"), ev.button() == Qt.BackButton
        elif t == QtCore.QEvent.KeyPress and ev.key() in (Qt.Key_Back, Qt.Key_Forward):
            kind, back = T("브라우저 키"), ev.key() == Qt.Key_Back
        else:
            return super().eventFilter(obj, ev)
        w = obj if isinstance(obj, QtWidgets.QWidget) else None
        if w is None or w.window() is not self:
            if w is not None and w.window() is w and not isinstance(w.window(), Main):   # 빌드 3 진단: 다른 창(팝업·미리보기 등)에 들어가 안 씀
                log.info("사이드 버튼: 4Dir 본창이 아닌 %s 에 들어가 뒤로/앞으로 안 함", type(w).__name__)
            return super().eventFilter(obj, ev)
        p = w
        while p is not None and not isinstance(p, Pane):
            p = p.parentWidget()
        pane = p or self.pane()
        log.info("뒤로/앞으로 입력: %s %s (위젯 %s) → 칸 %d", kind, "뒤로" if back else "앞으로", type(obj).__name__, pane.idx + 1)
        v = pane.view()
        if v:
            v.go_back() if back else v.go_fwd()
        return True

    # ---------------------------------------------------------- 단축키
    def _fill_cap_menu(self, cm):
        """화면 캡처 메뉴 (도구 ▸ 화면 캡처 · 상단 캡처 단추 ▾ 공용, 0.9.173 빌드 3)"""
        cm.clear()
        for act in ("cap_region", "cap_scroll", "cap_last", "cap_color", "cap_pin"):   # 이름은 단축키 표와 같게
            cm.addAction(mlabel(keymap.LABEL[act], act).replace("Print", "PrtSc"), lambda a=act: capture_action(a, 300))
        cm.addAction(T("클립보드 그림 띄워 두기"), lambda: capture_action("pin_clip"))
        cm.addAction(T("띄운 그림 모두 닫기"), lambda: capture_action("pin_close"))
        cm.addAction(T("윈도우 캡처(Win+Shift+S) 안 될 때 고치기"), lambda: snip_fix(self))   # 0.9.178 빌드 1
        cm.addSeparator()
        ko = cm.addAction(T("캡처 단축키 잠시 끄기"), lambda: self.toggle_setting("cap_keys_off"))
        ko.setCheckable(True)
        ko.setChecked(bool(SETTINGS["cap_keys_off"]))
        cm.addAction(T("화면 캡처 설정…"), lambda: self.open_settings("action"))

    def _cap_tip(self):
        k = key_text("cap_region").replace("Print", "PrtSc")
        self.btn_cap.setToolTip(T("화면 캡처") + (f"  ({k})" if k else ""))

    def apply_keys(self):
        """설정의 단축키를 적용 (창 전체 = QShortcut, 파일 목록 = VIEW_KEYS 표)"""
        km = keymap.current(SETTINGS["keys"])
        if hasattr(self, "btn_cap"):
            self._cap_tip()   # 0.9.173 빌드 3 캡처 단추 풍선말 단축키
        for s in self.shortcuts:
            s.setEnabled(False)
            s.deleteLater()
        self.shortcuts = []
        VIEW_KEYS.clear()
        ukeys = {}   # 0.9.130 My메뉴 항목 단축키 (같은 키면 My메뉴가 먼저 — 편집 창에서 빨갛게 알림)
        for item in SETTINGS["user_buttons"] or []:
            for k in keymap.split(item.get("key", "")):
                ukeys.setdefault(QtGui.QKeySequence(k).toString(), item)
        for a, keys in km.items():
            for k in keys:
                if QtGui.QKeySequence(k).toString() in ukeys:
                    log.info("단축키 %s 는 My메뉴 '%s' 가 씀 → 기능 %s 에는 안 붙임", k, ukeys[QtGui.QKeySequence(k).toString()].get("name"), a)
                    continue
                if keymap.SCOPE[a] == "view":
                    VIEW_KEYS[k] = a
                elif keymap.SCOPE[a] == "global":   # 0.9.173 빌드 1: 어디서나 키는 RegisterHotKey 로만 (창 단축키와 두 번 안 불리게)
                    continue
                elif a in self.win_actions:
                    s = QtGui.QShortcut(QtGui.QKeySequence(k), self, self.win_actions[a])
                    self.shortcuts.append(s)
        for k, item in ukeys.items():
            s = QtGui.QShortcut(QtGui.QKeySequence(k), self, lambda item=item: self.run_user_button(item))
            self.shortcuts.append(s)
        log.info("단축키 적용: 창 %d개, 목록 %d개, My메뉴 %d개 %s, 바꾼 것 %s", len(self.shortcuts), len(VIEW_KEYS), len(ukeys),
                 {k: v.get("name") for k, v in ukeys.items()}, SETTINGS["keys"])

    def open_keys(self):
        return self.open_settings("keys")   # v0.9.105 사용자 11/5: 따로 띄우지 않고 설정 창 안에서

    def keys_panel(self):
        """설정 창 '단축키·마우스' 안에 넣는 단축키 창 (v0.9.105) → (창, 끝났을 때)"""
        umenu = {}   # 0.9.130 빌드 2: My메뉴 항목 키 → 단축키 창에서 겹침 알림
        for item in SETTINGS["user_buttons"] or []:
            for k in keymap.split(item.get("key", "")):
                umenu.setdefault(QtGui.QKeySequence(k).toString(), item.get("name") or "?")
        dlg = keymap.KeyDialog(SETTINGS["keys"], self, mouse=SETTINGS["mouse"], umenu=umenu)

        def done(r):
            if r and dlg.result_keys is not None:
                SETTINGS["keys"] = dlg.result_keys
                SETTINGS["mouse"] = dlg.result_mouse or {}
                log.info("마우스 버튼 지정 %s", SETTINGS["mouse"])
                for w in WINDOWS or [self]:
                    w.apply_keys()
                hotkey_register()   # 어디서나 단축키도 새 키로
                self.show_notice(T("단축키를 저장했습니다  ✕"), ms=1000)
        return dlg, done

    def toggle_breadcrumb(self):
        SETTINGS["breadcrumb"] = not SETTINGS["breadcrumb"]
        for p in self.all_panes():
            p.set_breadcrumb(SETTINGS["breadcrumb"])
        log.info("경로 버튼(브레드크럼) %s", SETTINGS["breadcrumb"])

    # ---------------------------------------------------------- 닫은 탭 다시 열기 / 다른 칸
    def note_drive(self, path):
        """그 드라이브의 '꺼내도 되나?' 알림을 받게 등록 (v0.9.96, 11/5 사용자: 4Dir 가 외장하드를 잡고 있어 '사용 중' 꺼내기 실패).
        탐색기처럼 드라이브 뿌리에 빈 핸들 하나 열고 RegisterDeviceNotification → 알림 오면 release_drive 로 감시를 풂"""
        d = os.path.splitdrive(path)[0].upper()
        if len(d) != 2 or d[1] != ":" or d in self._dev_notes or d == os.environ.get("SystemDrive", "C:").upper():
            return
        k = ctypes.windll.kernel32
        if k.GetDriveTypeW(d + "\\") not in (2, 3):   # 이동식·고정만 (네트워크·CD 제외)
            return
        k.CreateFileW.restype = ctypes.c_void_p
        h = k.CreateFileW(d + "\\", 0, 7, None, 3, 0x02000000, None)   # 권한 없이 열기만, 공유 전부, OPEN_EXISTING, BACKUP_SEMANTICS
        if not h or h == ctypes.c_void_p(-1).value:
            log.info("꺼내기 알림 등록 못 함 %s (열기 실패)", d)
            return

        class DBH(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("type", ctypes.c_uint32), ("res", ctypes.c_uint32),
                        ("handle", ctypes.c_void_p), ("notify", ctypes.c_void_p), ("guid", ctypes.c_byte * 16),
                        ("nameoff", ctypes.c_long), ("data", ctypes.c_byte * 1)]
        f = DBH(ctypes.sizeof(DBH), 6, 0, h)
        u = ctypes.windll.user32
        u.RegisterDeviceNotificationW.restype = ctypes.c_void_p
        n = u.RegisterDeviceNotificationW(ctypes.c_void_p(int(self.winId())), ctypes.byref(f), 0)
        if not n:
            k.CloseHandle(ctypes.c_void_p(h))
            log.info("꺼내기 알림 등록 실패 %s", d)
            return
        self._dev_notes[d] = (h, n)
        log.info("꺼내기 알림 등록 %s", d)

    def _drop_note(self, d):
        v = self._dev_notes.pop(d, None)
        if v:
            ctypes.windll.user32.UnregisterDeviceNotification(ctypes.c_void_p(v[1]))
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(v[0]))

    def refresh_drives(self):
        """드라이브가 생기거나 없어짐 (v0.9.95) → '내 PC' 를 보고 있는 탭과 탐색 창의 '내 PC' 아래를 다시 읽음"""
        n, gone = 0, []
        have = {d.upper() for d in os.listdrives()}
        for p in self.panes:
            for v in p.views():
                if v.path == THIS_PC:
                    v.reload(reason="drive")
                    n += 1
                    continue
                d = os.path.splitdrive(v.path)[0]
                if len(d) == 2 and d[1] == ":" and not is_search(v.path) and (d.upper() + "\\") not in have:
                    # v0.9.96: 뺀 드라이브에 있던 탭 → 내 PC (전엔 옛 목록이 그대로 남아 폴더를 열면 '찾을 수 없음', 11/5 사용자 제보)
                    gone.append(v.path)
                    v.navigate(THIS_PC, select=d.upper() + "\\", force=True)
            if p.side is not None:
                p.side.refresh_pc()
        if self.shared_side is not None:   # v0.9.100 공용 탐색 창
            self.shared_side.refresh_pc()
        if SEARCH is not None:
            SEARCH.rewatch()   # 다시 꽂은 드라이브의 검색 감시
        log.info("드라이브 바뀜 → 내 PC 탭 %d개 다시 읽음, 뺀 드라이브 탭 → 내 PC %s, 드라이브 %s", n, gone, os.listdrives())


    def _devnode_check(self):
        """장치 연결이 바뀜 → 1.5초·5초 뒤 휴대폰 목록을 보고, 달라졌으면 내 PC 다시 읽기 (빌드 5, 사용자 '휴대폰 다시 연결했는데 안 보임')"""
        if not hasattr(self, "_devnode_timer"):
            self._devnode_timer = QtCore.QTimer(self)
            self._devnode_timer.setSingleShot(True)
            self._devnode_timer.timeout.connect(self._devices_changed)
            self._devnode_late = QtCore.QTimer(self)
            self._devnode_late.setSingleShot(True)
            self._devnode_late.timeout.connect(self._devices_changed)
        self._devnode_timer.start(1500)   # 휴대폰은 잠금 풀고 '파일 전송'을 고른 뒤에야 셸에 나타남 → 두 번 봄
        self._devnode_late.start(5000)

    def _devices_changed(self):
        if self is not (WINDOWS[0] if WINDOWS else self):
            return   # 창이 여러 개면 한 창만 확인 (refresh_drives 가 모든 창을 다시 읽음)
        # 0.9.181 빌드 1 (중국 사용자 문제 보고 12/14): 장치 목록은 '내 PC' 아래를 셸로 훑음 → '장치로 캐스트'(dlnashext) 확장이
        # 네트워크를 기다리며 화면을 몇 초 멈춤(멈춤 표본 실측) → 뒤에서 읽고 결과만 화면 스레드(_devices_listed)로
        if DEV_LIST["busy"]:
            DEV_LIST["again"] = True
            return
        DEV_LIST["busy"], DEV_LIST["again"] = True, False

        def work():
            t0 = time.perf_counter()
            now = tuple(sorted(n for n, _p in devices.list_devices()))
            log.info("장치 목록 뒤에서 읽음 %.0fms %s", (time.perf_counter() - t0) * 1000, list(now))
            DEV_SIG.listed.emit(self, now)
        threading.Thread(target=work, name="dev_list", daemon=True).start()

    def _devices_listed(self, now):
        old = getattr(Main, "_last_devices", None)
        Main._last_devices = now
        if now == old:
            # 빌드 6 사용자: '파일 전송'을 고르기 전엔 저장공간이 없음 → 고른 뒤에도 이름은 같아 다시 안 읽었음.
            # 장치 연결이 바뀌었으니 휴대폰을 보고 있는 칸·탐색 창의 휴대폰 아래는 다시 읽음
            if now:
                n = 0
                for w in list(WINDOWS):
                    for p in w.panes:
                        for v in p.views():
                            if devices.is_dev(v.path) and v.active:
                                v.reload("devnode")
                                n += 1
                    for sb in [p.side for p in w.panes] + [getattr(w, "shared_side", None)]:
                        if sb is not None:
                            sb.reset_devices()
                log.info("장치 연결 바뀜(이름 같음) → 휴대폰 칸 %d개 다시 읽음", n)
            return
        log.info("휴대폰 등 장치 바뀜 %s → %s", list(old), list(now))
        if len(now) < len(old):   # 빠진 장치 → 휴대폰 안을 보던 탭은 내 PC 로 (드라이브 뺄 때와 같게)
            for w in list(WINDOWS):
                for p in w.panes:
                    for v in p.views():
                        if devices.is_dev(v.path):
                            v.navigate(THIS_PC, force=True)
        for w in list(WINDOWS) or [self]:
            w.refresh_drives()

    def reopen_last(self):
        """0.9.135 (사용자 11/12 '메인 창을 실수로 닫았는데 Ctrl+Shift+T 로 탭만 돌아옴'): 크롬처럼 가장 나중에 닫은 것부터 —
        창이면 그 창을 칸 배치·탭 그대로 새 창으로, 탭이면 지금처럼 탭"""
        if CLOSED and (not self.closed_tabs or CLOSED[-1][0] >= TAB_CLOSED_AT[0]):
            t, order, st = CLOSED.pop()
            log.info("닫은 창 다시 열기 (%.0f초 전에 닫음, 칸 %d개 · 탭 %d개, 남은 닫은 창 %d개)", time.time() - t, len(st.get("panes", [])),
                     sum(len(p.get("tabs", [])) for p in st.get("panes", [])), len(CLOSED))
            w = Main(open_state=st, src=self)
            w.show()
            w.activateWindow()
            return w
        return self.reopen_tab()

    def reopen_tab(self, k=None, pane=None):
        if not self.closed_tabs:
            return
        k = len(self.closed_tabs) - 1 if k is None else k
        pidx, path = self.closed_tabs[k]
        del self.closed_tabs[k]
        target = pane or (self.panes[pidx] if pidx < len(self.panes) and self.panes[pidx].isVisible() else self.pane())
        if path != THIS_PC and not is_home(path) and not os.path.isdir(path):   # 0.9.135 홈 탭도
            self.show_notice(T('⚠ 폴더가 없어 다시 열 수 없습니다: {0}  ✕').format(path))
            return
        log.info("닫은 탭 다시 열기 pane=%d %s", target.idx, path)
        target.add_tab(path)

    def open_guide(self):
        """사용법 창 (그림 + 설명, 페이지 넘기기)"""
        import guide
        g = guide.GuideWindow()
        g.setStyleSheet(self.styleSheet())
        fg = self.frameGeometry()
        g.move(fg.center() - QtCore.QPoint(g.width() // 2, g.height() // 2))
        g.show()
        g.activateWindow()
        return g

    def open_overlay_order(self):
        """윈도우 겹침 아이콘 순서 정리 창 — .reg 를 만들어 주고 탐색기로 보여줌 (적용은 사용자가 더블클릭)"""
        import overlayorder
        for tw in QtWidgets.QApplication.topLevelWidgets():
            if isinstance(tw, overlayorder.OverlayOrder) and tw.isVisible():
                tw.raise_()
                tw.activateWindow()
                return tw
        out = os.path.join(os.path.dirname(report_dir()), "overlay_reg")

        def saved(path):
            try:
                subprocess.Popen(["explorer.exe", "/select,", path])
            except OSError:
                log.exception("탐색기 열기 실패 %s", path)
        w = overlayorder.OverlayOrder(out, on_saved=saved)
        w.setStyleSheet(self.styleSheet())
        w.show()
        w.activateWindow()
        return w

    def open_fav_organizer(self, select_group=None):
        """즐겨찾기 정리 창 (하나만). 띄워 둔 채로 4Dir 계속 사용 가능"""
        for tw in QtWidgets.QApplication.topLevelWidgets():
            if isinstance(tw, favorg.FavOrganizer) and tw.isVisible():
                tw.raise_()
                tw.activateWindow()
                return tw
        w = favorg.FavOrganizer(FAV, SETTINGS, select_group=select_group)
        w.gdrive_pick = self.gdrive_pick_backup   # 0.9.160 b5 '백업에서 불러오기 ▸ 구글 드라이브'
        w.setStyleSheet(self.styleSheet())
        w.show()
        w.activateWindow()
        return w

    def open_batch_rename(self, paths):
        """이름 일괄 변경 창 (BatchNamer 방식). 적용하면 되돌리기 기록 + 보이는 칸 새로 읽기"""
        import batchrename
        if any(archives.is_arc(p) or devices.is_dev(p) for p in paths):   # 0.9.110 점검: FTP·압축 안 경로를 os.rename 하려다 전부 실패하던 것
            self.show_notice(T("⚠ 이름 일괄 변경은 이 PC 폴더에서만 됩니다 (FTP·압축 안·휴대폰 제외)  ✕"), ms=6000)
            return

        def done(pairs):
            push_undo("batch", pairs, T('이름 일괄 변경 {0}개').format(len(pairs)))
            own_changed([], "batch-rename", [(old, new) for new, old in pairs])   # 0.9.139 순서 유지 때 제자리
            for p in self.all_panes():
                v = p.view()
                if v is not None and v.active and v.path != THIS_PC:
                    v.reload("batch-rename")
        def undone(pairs):   # 0.9.166 일괄 변경 창 [◀ 뒤로] 로 적용 취소 → 본창 Ctrl+Z 기록에서도 뺌
            for i in range(len(UNDO) - 1, -1, -1):
                if UNDO[i][0] == "batch" and UNDO[i][1] is pairs:
                    del UNDO[i]
                    break
            own_changed([], "batch-rename", list(pairs))
            for p in self.all_panes():
                v = p.view()
                if v is not None and v.active and v.path != THIS_PC:
                    v.reload("batch-rename-undo")
        w = batchrename.BatchRename(paths, SETTINGS, on_done=done, on_undo=undone)
        w.setStyleSheet(self.styleSheet())
        w.show()
        w.activateWindow()
        log.info("이름 일괄 변경 창 %d개", len(paths))
        return w

    def undo(self, page):
        """Ctrl+Z: 마지막 작업 되돌리기 (탐색기처럼 창 상관없이 프로그램 전체 기록에서)"""
        if not UNDO:
            page.status.emit(T("되돌릴 작업이 없습니다"))
            return
        kind, data, label = UNDO.pop()
        hwnd = page.hwnd()
        log.info("되돌리기 %s %s", kind, label)
        try:
            if kind == "rename":
                new, old = data
                if os.path.exists(new) and not os.path.exists(old):
                    os.rename(new, old)
                else:
                    raise OSError(T("파일이 바뀌어 되돌릴 수 없습니다"))
            elif kind == "newfolder":
                if os.path.isdir(data) and not os.listdir(data):
                    shellops.delete(hwnd, [data], silent=True)
                else:
                    raise OSError(T("폴더가 비어 있지 않아 되돌리지 않습니다"))
            elif kind == "newfile":   # 0.9.130 새로 만들기 파일 — 내용이 그대로일 때만 휴지통으로
                fp, size = data
                if os.path.isfile(fp) and os.path.getsize(fp) == size:
                    shellops.delete(hwnd, [fp], silent=True)
                else:
                    raise OSError(T("파일이 바뀌어 되돌릴 수 없습니다"))
            elif kind == "move":
                by_dir = {}
                for cur, orig in data:
                    if os.path.exists(cur):
                        by_dir.setdefault(os.path.dirname(orig), []).append(cur)
                for d, items in by_dir.items():
                    shellops.copy_or_move(hwnd, items, d, True)
            elif kind == "batch":
                import batchrename
                if not all(os.path.exists(new) for new, _old in data):
                    raise OSError(T("파일이 바뀌어 되돌릴 수 없습니다"))
                if batchrename.rename_all(list(data)) is None:
                    raise OSError(T("되돌리다 오류 — 로그 확인"))
            elif kind == "copy":
                items = [p for p in data if os.path.exists(p)]
                net = ask_remote_delete(page, items) if items else None   # 0.9.187 빌드 1
                if items and net is not False:
                    shellops.delete(hwnd, items, permanent=bool(net), silent=bool(net))   # 휴지통 (윈도우 확인 창은 설정대로)
            elif kind == "delete":
                # 휴지통에서 복원: 휴지통 훑기가 수 초 걸릴 수 있어(실측 2.6초) 뒤에서. 끝나면 상태줄에 결과 (감시가 목록 갱신)
                page.status.emit(T("↶ 휴지통에서 되돌리는 중… {0}").format(label))

                sig = _undo_signal()

                def run(paths=list(data), label=label):
                    ok, miss = shellops.restore_from_recycle(paths)
                    # 상태줄은 복원 직후 목록 새로고침이 덮어써서 안 보임 → 알림 줄로 (화면 스레드에서)
                    sig.done.emit(T('↶ 되돌림: {0}').format(label) if not miss else
                                  T('⚠ 휴지통에서 {0}개를 찾지 못했습니다 (휴지통을 비웠거나 이미 복원됨)').format(len(miss)))
                import threading
                threading.Thread(target=run, daemon=True, name="undo-delete").start()
                return
            page.status.emit(T('↶ 되돌림: {0}').format(label))
        except OSError as ex:
            log.warning("되돌리기 실패 %s: %s", label, ex)
            page.status.emit(T('⚠ 되돌리기 실패: {0} — {1}').format(label, ex))
        for p in self.all_panes():   # 감시가 꺼진 칸도 곧바로 보이게
            v = p.view()
            if v is not None and v.active and v.path != THIS_PC and not is_search(v.path):
                v.reload("undo")

    def all_panes(self):
        """열린 모든 창의 칸 (보기 옵션처럼 프로그램 전체에 걸리는 설정을 바꿀 때)"""
        return [p for w in WINDOWS for p in getattr(w, "panes", [])] or self.panes

    def _place_new_window(self, src):
        """0.9.137 빌드 3: 새 창 자리 — 탐색기처럼 마지막에 닫은 창 자리·크기(화면 안일 때), 없으면 원래 창이 있는 화면 가운데.
        다른 창과 똑같은 자리면 조금(+32) 비킴, 제목 줄까지 언제나 화면(작업 표시줄 뺀) 안에 들어오게.
        좌표는 창 안쪽(geometry) 기준, 제목 줄·테두리 두께는 원래 창에서 잼"""
        g = src.normalGeometry() if src.isMaximized() else src.geometry()
        if src.isMaximized() or src.frameGeometry() == src.geometry():
            ml, mt, mr, mb = 8, 31, 8, 8   # 윈도우 기본 테두리·제목 줄 (최대화면 못 잼)
        else:
            fg, cg = src.frameGeometry(), src.geometry()
            ml, mt, mr, mb = cg.left() - fg.left(), cg.top() - fg.top(), fg.right() - cg.right(), fg.bottom() - cg.bottom()
        why = "원래 창 화면 가운데"
        rect, self._want_max = None, False
        lg = SETTINGS["last_win_geo"]
        if isinstance(lg, (list, tuple)) and len(lg) >= 4:
            r = QtCore.QRect(int(lg[0]), int(lg[1]), int(lg[2]), int(lg[3]))
            if QtGui.QGuiApplication.screenAt(r.center()) is not None and r.width() >= 300 and r.height() >= 200:
                rect, self._want_max, why = r, bool(lg[4]) if len(lg) > 4 else False, "마지막에 닫은 창 자리"
        scr = (QtGui.QGuiApplication.screenAt(rect.center()) if rect is not None else None) or src.screen() or QtGui.QGuiApplication.primaryScreen()
        av = scr.availableGeometry()
        room = av.adjusted(ml, mt, -mr, -mb)   # 창 안쪽이 들어갈 수 있는 곳
        if rect is None:
            w, h = min(g.width(), int(room.width() * 0.85)), min(g.height(), int(room.height() * 0.85))
            rect = QtCore.QRect(room.x() + (room.width() - w) // 2, room.y() + (room.height() - h) // 2, w, h)
        for _ in range(8):   # 열려 있는 창과 같은 자리면 비킴
            if not any((x.normalGeometry() if x.isMaximized() else x.geometry()).topLeft() == rect.topLeft() for x in WINDOWS if x is not self):
                break
            rect.translate(32, 32)
        rect.setWidth(min(rect.width(), room.width()))
        rect.setHeight(min(rect.height(), room.height()))
        rect.moveLeft(max(room.left(), min(rect.left(), room.right() - rect.width() + 1)))
        rect.moveTop(max(room.top(), min(rect.top(), room.bottom() - rect.height() + 1)))
        self.setGeometry(rect)
        log.info("새 창 자리 %s (%s, 최대화 %s) — 원래 창 %s, 화면 %s, 테두리 %s", rect.getRect(), why, self._want_max, g.getRect(), av.getRect(), (ml, mt, mr, mb))

    def open_window(self, path):
        """탭 우클릭 '새 창으로 열기' — 이 창과 똑같은 창, 칸 1개 + 그 폴더 (같은 프로그램 안 → 바로 열림)"""
        t0 = time.perf_counter()
        w = Main(open_path=path, src=self)
        if getattr(w, "_want_max", False):   # 0.9.137 빌드 3 마지막에 닫은 창이 최대화였으면
            w.showMaximized()
        w.show()
        w.activateWindow()
        log.info("새 창 열기 %.0fms %s", (time.perf_counter() - t0) * 1000, path)
        return w

    def compare_panes(self):
        """두 칸 비교 (v0.9.89 사용자 11/4): 지금 칸과 다른 칸(직전에 쓰던 칸) 폴더를 이름으로 맞춰 봄 (하위 폴더 안까지는 안 봄).
        이쪽에만·이쪽이 새것 = 굵은 색 글자 + 골라 둠 → F6 이면 그것만 반대쪽으로 복사. 목록을 다시 읽으면 표시가 지워짐"""
        a = self.pane()
        b = self.other_pane(a) if a else None
        va, vb = (a.view() if a else None), (b.view() if b else None)
        bad = lambda v: v is None or v.path == THIS_PC or is_search(v.path)
        if bad(va) or bad(vb):
            self.show_notice(T("⚠ 비교할 다른 칸이 없습니다 — 두 칸에 폴더를 열어 두세요  ✕"), ms=6000)
            return
        if os.path.normcase(va.path) == os.path.normcase(vb.path):
            self.show_notice(T("⚠ 두 칸이 같은 폴더입니다  ✕"), ms=5000)
            return

        def kind(x, y):
            if y is None:
                return "only"
            if x[1] or y[1]:
                return None if x[1] and y[1] else "diff"   # 폴더끼리는 이름만, 폴더↔파일이면 다름
            if abs(x[3] - y[3]) <= 2:   # FAT·네트워크 드라이브는 2초 단위
                return None if x[2] == y[2] else "diff"
            return "newer" if x[3] > y[3] else "older"
        res = []
        A = {e[0].lower(): e for e in va.model_.all}
        B = {e[0].lower(): e for e in vb.model_.all}
        for v, mine, other in ((va, A, B), (vb, B, A)):
            m = v.model_
            m.cmp = {e[0]: k for key, e in mine.items() if (k := kind(e, other.get(key)))}
            sel = QtCore.QItemSelection()
            for r, e in enumerate(m.rows):
                if m.cmp.get(e[0]) in ("only", "newer"):
                    sel.select(m.index(r, 0), m.index(r, 0))
            v.sel.select(sel, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
            if m.rows:
                m.dataChanged.emit(m.index(0, 0), m.index(len(m.rows) - 1, m.columnCount() - 1))
            cnt = {k: sum(1 for x in m.cmp.values() if x == k) for k in CMP_KIND}
            res.append(cnt)
            v.status.emit(T("비교: 이쪽에만 {0} · 이쪽이 새것 {1} · 반대쪽이 새것 {2} · 크기 다름 {3}  (골라 둔 {4}개 → F6 = 반대쪽에 복사)")
                          .format(cnt["only"], cnt["newer"], cnt["older"], cnt["diff"], cnt["only"] + cnt["newer"]))
        log.info("두 칸 비교 %s ↔ %s : %s / %s", va.path, vb.path, res[0], res[1])
        self._cmp_ctx = {"va": va, "vb": vb, "pa": va.path, "pb": vb.path, "A": A, "B": B}   # v0.9.107 내용까지 비교용
        flash_pane(a)
        flash_pane(b)   # 무엇끼리 비교했는지 보이게 (v0.9.90 사용자 11/4 '헷갈림')
        same = not any(any(c.values()) for c in res)
        self.show_notice((T("두 칸 비교: 차이 없음 (이름·날짜·크기 같음)") if same else
                          T("두 칸 비교: 칸 {0} 이쪽에만 {1}·새것 {2} / 칸 {3} 이쪽에만 {4}·새것 {5} — 골라 둔 것을 F6 으로 반대쪽에 복사")
                          .format(a.idx + 1, res[0]["only"], res[0]["newer"], b.idx + 1, res[1]["only"], res[1]["newer"])) + "  ✕",
                         ms=15000, action=(T("내용까지 비교"), self.compare_contents))

    def _cmp_pairs(self):
        """내용 비교할 짝: 양쪽에 같은 이름 파일이고 크기가 같은 것 (크기가 다르면 내용도 다름)"""
        c = self._cmp_ctx
        out = []
        for key, e in c["A"].items():
            o = c["B"].get(key)
            if o is not None and not e[1] and not o[1] and e[2] == o[2]:
                out.append((key, os.path.join(c["pa"], e[0]), os.path.join(c["pb"], o[0]), e[2] or 0))
        return out

    def compare_contents(self):
        """두 칸 비교 뒤 '내용까지 비교' (v0.9.107 사용자 11/5): 이름·크기 같은 파일을 실제로 읽어 맞춰 봄.
        내용 다름 = 빨강, 날짜만 다르고 내용 같음 = 회색('날짜만 다름', F6 고르기에서 뺌). 뒤 스레드 + 멈추기"""
        c = getattr(self, "_cmp_ctx", None)
        if not c or c["va"].path != c["pa"] or c["vb"].path != c["pb"]:
            self.show_notice(T("⚠ 두 칸 비교를 먼저 하세요 (Shift+F2)  ✕"), ms=6000)
            return None
        old = getattr(self, "_cmp_job", None)
        if old is not None:
            old.cancel()
        pairs = self._cmp_pairs()
        if not pairs:
            self.show_notice(T("내용 비교: 이름·크기가 같은 파일이 없습니다  ✕"), ms=6000)
            return None
        job = contentcmp.ContentCompare(pairs, self)
        self._cmp_job = job
        log.info("내용 비교 시작 %s ↔ %s : %d짝 %.1fMB", c["pa"], c["pb"], len(pairs), job.total / 1048576)

        def prog(n, total, done_b, total_b):
            if self._cmp_job is job:
                self.show_notice(T("내용 비교 중 {0}/{1}개 · {2} / {3}").format(n, total, size_short(done_b), size_short(total_b)),
                                 sticky=True, action=(T("멈추기"), job.cancel))
        job.progress.connect(prog)
        job.finished.connect(lambda res, stopped: self._cmp_apply(job, res, stopped))
        job.start()
        return job

    def _cmp_apply(self, job, res, stopped):
        if self._cmp_job is not job:
            return
        self._cmp_job = None
        c = self._cmp_ctx
        n_content = n_date = 0
        for v, mine, path in ((c["va"], c["A"], c["pa"]), (c["vb"], c["B"], c["pb"])):
            m = v.model_
            if v.path != path:   # 그새 다른 폴더로 감
                continue
            for key, r in res.items():
                e = mine.get(key)
                if e is None:
                    continue
                if r == "content" and m.cmp.get(e[0]) is None:   # 날짜·크기 같은데 내용 다름 (날짜가 다르면 '새것' 표시·F6 고르기 그대로)
                    m.cmp[e[0]] = "content"
                    n_content += 1
                elif r == "same" and m.cmp.get(e[0]) in ("newer", "older"):
                    m.cmp[e[0]] = "dateonly"
                    n_date += 1
            sel = QtCore.QItemSelection()
            for row, e in enumerate(m.rows):
                if m.cmp.get(e[0]) in ("only", "newer"):
                    sel.select(m.index(row, 0), m.index(row, 0))
            v.sel.select(sel, QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows)
            if m.rows:
                m.dataChanged.emit(m.index(0, 0), m.index(len(m.rows) - 1, m.columnCount() - 1))
        n_same = sum(1 for v in res.values() if v == "same")
        n_err = sum(1 for v in res.values() if v == "error")
        self.show_notice(T("내용 비교{0}: 내용 다름 {1} (빨강) · 날짜만 다름 {2} (내용 같음) · 같음 {3}{4}").format(
            T(" (멈춤)") if stopped else "", n_content // 2, n_date // 2, n_same,
            T(" · 못 읽음 {0}").format(n_err) if n_err else "") + "  ✕", ms=15000)
        self.last_cmp_result = res

    def _extra_win_actions(self):
        """0.9.113 메뉴에만 있던 기능의 실행 (keymap.register 로 더한 id 와 짝)"""
        cv = lambda: self.pane().view() if self.pane() else None

        def sort(col=None, order=None):
            v = cv()
            if v:
                v.set_sort(v.model_.sort_col if col is None else col, v.model_.sort_order if order is None else order)

        def fav_import():
            n = FAV.reimport()
            self.show_notice(T('윈도우 탐색기 즐겨찾기에서 {0}개 가져옴 (이미 있던 것은 건너뜀)  ✕').format(n))
        acts = {}
        for k, _l, _px in VIEW_MODES:
            acts[f"view_{k}"] = (lambda k=k: self.pane().set_mode(k))
        for k, _l in SHOW_OPTS:
            acts[f"show_{k}"] = (lambda k=k: self.toggle_opt(k))
        for c, _l in SORT_COLS:
            acts[f"sort_{c}"] = (lambda c=c: sort(col=c))
        acts["sort_asc"] = lambda: sort(order=Qt.AscendingOrder)
        acts["sort_desc"] = lambda: sort(order=Qt.DescendingOrder)
        for k, _l in LAYOUTS:
            acts[f"layout_{k}"] = (lambda k=k: self.set_layout(k, equalize=True))
        acts["layout_custom"] = self.open_grid_dialog
        acts["side_shared"] = lambda: self.set_shared_side(not SETTINGS["side_shared"])
        acts["toggle_favbar"] = lambda: self.favbar.toggle()
        for k in range(6):   # 0.9.116 별점 (단축키는 '단축키 설정'에서)
            acts[f"rate_{k}"] = lambda k=k: self.pane().view() and self.pane().view().set_rating(None, k)
        acts["toggle_sysmon"] = lambda: self.set_sysmon(not SETTINGS["sysmon"])
        acts["toggle_on_top"] = lambda: self.toggle_on_top()
        acts["batch_rename"] = lambda: self.open_batch_rename(cv().selected_paths() if cv() else [])
        acts["explorer_check"] = lambda: self.open_check()
        acts["fav_organize"] = lambda: self.open_fav_organizer()
        acts["fav_import"] = fav_import
        acts["ws_save"] = lambda: self.save_workspace()
        acts["keys_settings"] = lambda: self.open_keys()
        acts["color_settings"] = lambda: self.open_colors()
        acts["search_roots"] = lambda: self.open_search_roots()
        for k, _l in THEMES:
            acts[f"theme_{k}"] = (lambda k=k: self.set_theme_mode(k))
        for k, _l in SET_TOGGLES:
            acts[f"set_{k}"] = (lambda k=k: self.toggle_setting(k))
        acts["set_allow_multi"] = lambda: self.toggle_multi()
        acts["overlay_order"] = lambda: self.open_overlay_order()
        acts["export_settings"] = lambda: self.export_settings()
        acts["import_settings"] = lambda: self.import_settings()
        acts["guide"] = lambda: self.open_guide()
        acts["check_update"] = lambda: start_update_check(self, manual=True)
        acts["open_logs"] = lambda: open_data_dir(LOG_DIR)
        acts["save_report"] = lambda: self.save_report()
        acts["mail_support"] = lambda: self.mail_support()
        return acts

    def run_named(self, a):
        """기능 id 하나 실행 (My메뉴·기능 검색 공용). 처리했으면 True"""
        sc = keymap.SCOPE.get(a)
        log.info("기능 실행 %s (%s)", a, sc)
        if sc == "view":
            v = self.pane().view() if self.pane() else None
            return bool(v) and v.run_action(a) is not False
        fn = self.win_actions.get(a)
        if fn is None:
            log.warning("기능 실행: 모르는 기능 %s", a)
            return False
        fn()
        return True

    def open_palette(self):
        """명령 찾기 (v0.9.89, Ctrl+Shift+P): 단축키 기능 + 위 메뉴 항목 전부"""
        dlg = getattr(self, "palette_dlg", None)   # 0.9.113 빌드 2: 따로 창 — 이미 열려 있으면 앞으로
        try:
            if dlg is not None and dlg.isVisible():
                dlg.raise_()
                dlg.activateWindow()
                dlg.edit.setFocus()
                dlg.edit.selectAll()
                return
        except RuntimeError:
            pass
        items, seen = [], set()
        descs = funcdesc.by_action()
        km = keymap.current(SETTINGS["keys"])
        for a, lbl, _k, sc in keymap.ACTIONS:
            if sc == "view":
                fn = (lambda a=a: self.pane().view() and self.pane().view().run_action(a))
            elif sc == "window" and a in self.win_actions and a != "palette":
                fn = self.win_actions[a]
            else:
                continue
            cat = dict(keymap.CATS).get(keymap.CAT.get(a, "tools"), "")
            items.append((lbl, ", ".join(km.get(a, [])), fn, cat, descs.get(a, "")))
            seen.add(lbl)
            if ": " in lbl:   # '보기: 큰 아이콘' 이 있으면 메뉴의 '큰 아이콘' 은 겹치니 뺌
                seen.add(lbl.split(": ", 1)[1])
            seen.add(lbl.split(" (")[0].rstrip("…"))
        self._pal_menus = []   # 메뉴 항목을 실행할 때까지 메뉴를 살려 둠

        def collect(menu, where):
            for act in menu.actions():
                if act.isSeparator() or not act.isEnabled() or not act.isVisible():
                    continue
                name = act.text().split("\t")[0].replace("&&", "\0").replace("&", "").replace("\0", "&").strip()
                if act.menu() is not None:
                    collect(act.menu(), f"{where} ▸ {name}")
                elif name and name not in seen:
                    seen.add(name)
                    items.append((name, "", act.trigger, where, funcdesc.tip_for(name, keymap.LABEL)))
        for title, filler in getattr(self, "top_menus", []):
            mm = QtWidgets.QMenu(self)
            try:
                filler(mm)
            except Exception:
                log.exception("명령 찾기: 메뉴 모으기 실패 %s", title)
                continue
            self._pal_menus.append(mm)
            collect(mm, title)
        order = {n: i for i, (_c, n) in enumerate(keymap.CATS)}   # 분류 순서대로 (메뉴에서 모은 것은 뒤)
        items.sort(key=lambda x: order.get(x[3], len(order)))
        dlg = palette.Palette(items, self)
        dlg.setStyleSheet(self.styleSheet())
        dlg.move(self.mapToGlobal(QtCore.QPoint(max(0, (self.width() - dlg.width()) // 2), 50)))
        log.info("기능 검색 열기 (항목 %d개)", len(items))
        self.palette_dlg = dlg
        dlg.show()
        dlg.edit.setFocus()

    def same_folder_other(self):
        """0.9.112 다른 칸에 지금 칸과 같은 폴더를 새 탭으로 (사용자 제보 11/6 '양쪽 폴더 위치 일치')"""
        a = self.pane()
        b = self.other_pane(a) if a else None
        va = a.view() if a else None
        if va is None or not va.path:
            return
        if b is None:
            self.show_notice(T("⚠ 다른 칸이 없습니다 — 칸을 둘 이상 보이게 하세요  ✕"), ms=6000)
            return
        cur = bool(SETTINGS["same_folder_current"]) and b.view() is not None   # 0.9.124 받은 의견: 지금 탭에서 (설정)
        log.info("다른 칸에 같은 폴더 %s (칸 %d → %d, %s)", va.path, a.idx + 1, b.idx + 1, "지금 탭" if cur else "새 탭")
        if cur:
            b.view().navigate(va.path)
        else:
            b.add_tab(va.path)   # 빌드 4 (사용자 11/6): 다른 칸 지금 폴더는 그대로 두고 새 탭으로 더함
        self.active_pane = a
        self._paint_active()
        va.view().setFocus()
        self.show_notice((T("다른 칸 지금 탭을 같은 폴더로 옮겼습니다  ✕") if cur else T("다른 칸 새 탭에 같은 폴더를 열었습니다  ✕")), ms=3000)

    def fit_columns(self, v=None):
        """0.9.124 받은 의견: 열 너비 자동 맞춤 — 이름 열은 화면에 보이는 줄만이 아니라 이 폴더 모든 항목 기준"""
        v = v or (self.pane().view() if self.pane() else None)
        if v is None:
            return
        if v.mode != "details":
            self.show_notice(T("열 너비 맞춤은 자세히 보기에서 씁니다  ✕"), ms=3000)
            return
        t0 = time.perf_counter()
        tree = v.tree
        hd = tree.header()
        m = v.model_
        fm = tree.fontMetrics()
        widest = 0
        for r in range(m.rowCount()):
            t = m.data(m.index(r, 0), Qt.DisplayRole)
            if t:
                widest = max(widest, fm.horizontalAdvance(str(t)))
        icon = tree.iconSize().width() if tree.iconSize().width() > 0 else 16
        w0 = widest + icon + tree.indentation() + 34   # 아이콘·들여쓰기·여백·확인란
        w0 = max(hd.sectionSizeHint(0), min(w0, 3000))
        hd.resizeSection(0, w0)
        for c in range(1, hd.count()):
            if not hd.isSectionHidden(c):
                tree.resizeColumnToContents(c)
        log.info("열 너비 맞춤 %s: 이름 %dpx (가장 긴 글자 %dpx, %d개) %.0fms", v.path, w0, widest, m.rowCount(), (time.perf_counter() - t0) * 1000)

    # ---------------------------------------------------------- 0.9.127 빌드 5 두 칸 같이 이동 (토탈 커맨더 참고)
    sync_pair = None
    _sync_busy = False

    def toggle_sync_browse(self):
        """켜면 지금 칸과 다른 칸이 짝 — 한쪽에서 폴더를 들어가거나 나오면 다른 쪽도 같은 이름의 폴더로"""
        if self.sync_pair:
            self.sync_pair = None
            log.info("두 칸 같이 이동 끔")
            self.show_notice(T("두 칸 같이 이동 끔  ✕"), ms=4000)
            return
        a = self.pane()
        b = self.other_pane(a) if a else None
        if a is None or b is None or a.view() is None or b.view() is None:
            self.show_notice(T("⚠ 같이 이동할 다른 칸이 없습니다 — 두 칸에 폴더를 열어 두세요  ✕"), ms=6000)
            return
        self.sync_pair = (a, b)
        self.sync_roots = [a.view().path, b.view().path]   # 기준점: 켤 때 두 칸 폴더
        log.info("두 칸 같이 이동 켬 %s <-> %s", a.view().path, b.view().path)
        self.show_notice(T("🔗 두 칸 같이 이동 켬 — 한쪽에서 폴더를 들어가거나 나오면 다른 칸도 따라갑니다 (도구 메뉴에서 끔)  ✕"), ms=8000)

    def sync_follow(self, page, old, new):
        """page 가 new 로 이동함 → 짝 칸은 '기준점(켤 때 두 폴더)에서 같은 상대 위치'로 (없으면 알림만, 짝은 그대로)
        기준점 기준이라 한쪽에만 있는 폴더에 들어갔다 나와도 어긋나지 않음. 기준점보다 위로 가면 기준점도 같이 올림"""
        if self._sync_busy or not self.sync_pair:
            return
        a, b = self.sync_pair
        try:
            alive = a.isVisible() and b.isVisible()
        except RuntimeError:
            alive = False
        if not alive:
            self.sync_pair = None
            log.info("두 칸 같이 이동 끔 (칸이 안 보임)")
            return
        me = 0 if a.view() is page else 1 if b.view() is page else None
        if me is None:
            return
        ov = (b, a)[me].view()
        if ov is None:
            return
        ra, rb = self.sync_roots[me], self.sync_roots[1 - me]

        def real(p):
            return bool(p) and p != THIS_PC and not is_search(p) and not archives.is_arc(p) and not devices.is_dev(p) and not ftpfs.is_ftp(p)
        if not (real(new) and real(ra) and real(rb)):
            return
        try:
            common = os.path.commonpath([ra, new])
        except ValueError:   # 다른 드라이브
            log.info("같이 이동: 기준점과 다른 드라이브라 따라가지 않음 %s (기준 %s)", new, ra)
            return
        up_rel = os.path.relpath(ra, common)
        up = 0 if up_rel == "." else len(up_rel.split(os.sep))
        nb = rb
        for _ in range(up):   # 기준점보다 위로 감 → 짝 기준점도 같은 만큼 위로
            t2 = os.path.dirname(nb.rstrip("\\")) if len(nb.rstrip("\\")) > 2 else nb
            if os.path.normcase(t2) == os.path.normcase(nb):
                self.show_notice(T("⚠ 같이 이동: 다른 칸은 더 올라갈 폴더가 없습니다  ✕"), ms=5000)
                return
            nb = t2
        down = os.path.relpath(new, common)
        t = nb if down == "." else os.path.join(nb, down)
        if up:
            self.sync_roots[me], self.sync_roots[1 - me] = common, nb
        if os.path.normcase(norm(t)) == os.path.normcase(norm(ov.path)):
            return
        if not os.path.isdir(t):
            log.info("같이 이동: 다른 칸에 없음 %s", t)
            self.show_notice(T("⚠ 같이 이동: 다른 칸에 같은 폴더가 없습니다 — {0}  ✕").format(t), ms=6000)
            return
        if getattr(ov, "locked", False):
            self.show_notice(T("⚠ 같이 이동: 다른 칸 탭이 잠겨 있어 따라가지 않았습니다  ✕"), ms=5000)
            return
        log.info("같이 이동 %s -> %s (짝 %s -> %s, 기준 %s)", old, new, ov.path, t, self.sync_roots)
        self._sync_busy = True
        try:
            sel = os.path.basename(ov.path.rstrip("\\")) if os.path.normcase(os.path.dirname(ov.path.rstrip("\\"))) == os.path.normcase(t.rstrip("\\")) else None
            ov.navigate(t, select=sel)
        finally:
            self._sync_busy = False

    def edit_color_rules(self, parent=None):
        """파일 색 규칙 편집 (0.9.127 빌드 5) → 저장하고 열린 목록 모두 다시 그림. parent = 설정 창에서 열면 그 위에 (0.9.155 빌드 2)"""
        log.info("파일 색 규칙 창 열기 (%s)", "설정 창" if isinstance(parent, QtWidgets.QWidget) else "도구 메뉴")
        d = colorrules.RulesDialog(parent if isinstance(parent, QtWidgets.QWidget) else self, SETTINGS["color_rules"],
                                   on_apply=self._apply_color_rules)   # 0.9.175 빌드 6 적용 단추
        if d.exec() != QtWidgets.QDialog.Accepted:
            return
        self._apply_color_rules(d.result_rules())

    def _apply_color_rules(self, rules):
        """색 규칙 저장 + 열린 목록 모두 다시 그림 (저장·적용 단추 공용)"""
        SETTINGS["color_rules"] = rules
        COLOR_RULES.load(SETTINGS["color_rules"])
        log.info("파일 색 규칙 저장 %d개", len(rules))
        for md in list(MODELS):
            n = md.rowCount()
            if n:
                md.dataChanged.emit(md.index(0, 0), md.index(n - 1, md.columnCount() - 1), [Qt.ForegroundRole])

    def other_pane(self, cur):
        """다른 칸으로 보낼 대상: 직전에 쓰던 칸(보이면), 아니면 보이는 다른 칸 중 첫 번째"""
        if self.prev_pane is not None and self.prev_pane is not cur and self.prev_pane.isVisible():
            return self.prev_pane
        for p in self.panes:
            if p is not cur and p.isVisible():
                return p
        return None

    def toggle_multi(self):
        SETTINGS["allow_multi"] = not SETTINGS["allow_multi"]
        log.info("창 여러 개 허용 %s", SETTINGS["allow_multi"])
        self.show_notice((T("창 여러 개 열기 허용: 다시 실행하면 새 창이 열립니다") if SETTINGS["allow_multi"]
                          else T("창 하나만: 다시 실행하면 이 창이 앞으로 나옵니다")) + "  ✕")

    # ---------------------------------------------------------- 하나만 실행: 두 번째 실행이 보낸 신호 받기
    def start_single_server(self):
        """하나만 실행용 통신 시작 (프로그램에 하나 — 창을 닫아도 유지)"""
        global SERVER
        if SERVER is not None:
            return
        from PySide6 import QtNetwork
        SERVER = QtNetwork.QLocalServer(QtWidgets.QApplication.instance())
        if not SERVER.listen(SINGLE_NAME):
            QtNetwork.QLocalServer.removeServer(SINGLE_NAME)   # 비정상 종료로 남은 이름 정리
            if not SERVER.listen(SINGLE_NAME):
                log.warning("단일 실행 서버 시작 실패: %s", SERVER.errorString())
                return
        SERVER.newConnection.connect(_on_second_launch)
        log.info("단일 실행 서버 대기 %s", SINGLE_NAME)

    def bring_front(self, path=None):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        try:
            ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
        except Exception:
            pass
        if path and os.path.isdir(path):
            self.pane().add_tab(path)

    # ---------------------------------------------------------- 색상·항상 위
    def apply_theme(self, app_wide=True):
        """app_wide=False: 프로그램 전체 색(팔레트)은 이미 맞음 → 이 창 스타일만 (새 창 열 때 0.6초 절약, 실측)"""
        mode = SETTINGS["theme_mode"]
        dark = ui_parts.system_dark() if mode == "system" else mode in ("dark", "nord")
        SETTINGS.data["dark"] = dark
        ui_parts.NORD = mode == "nord"   # 0.9.166 빌드 4 이슈 #26
        app = QtWidgets.QApplication.instance()
        # Qt 기본 스타일도 같은 쪽으로 (윈도우가 어둡게인데 '밝게'를 고른 경우 등)
        hints = app.styleHints()
        if app_wide and hasattr(hints, "setColorScheme"):
            hints.setColorScheme(Qt.ColorScheme.Unknown if mode == "system" else
                                 Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
        if app_wide:
            ui_parts.apply_palette(app, dark)
            apply_ui_font(app)   # 스타일을 바꾸면 메뉴 글꼴이 윈도우 기본으로 돌아감(실측)
        self.setStyleSheet(ui_parts.build_style(SETTINGS[SETTINGS.theme_key()], dark, dim=SETTINGS["dim_inactive"]))
        for tv in self.findChildren(QtWidgets.QTreeView):   # 0.9.166 빌드 4: 머리줄 글자색도 테마 따라
            if isinstance(tv.header(), HoverHeader):
                header_text_color(tv.header())
        if getattr(self, "mon", None):
            self._update_mon()
        if MEMO_WIN is not None:   # v0.9.108 메모지 색도 밝게/어둡게 (빌드 8: 따로 창)
            MEMO_WIN.setStyleSheet(self.styleSheet())
            MEMO_WIN.panel.restyle()
        if PREVIEW_WIN is not None:   # 빌드 18
            PREVIEW_WIN.setStyleSheet(self.styleSheet())

    def _on_svn_changed(self, root):
        """작업 폴더 안 변경(실시간)·처음 훑기 끝 → 그 안을 보고 있는 탭의 SVN 배지만 다시 읽음"""
        rc = os.path.normcase(root)
        for p in self.panes:   # 창마다 이 신호를 따로 받음 → 자기 칸만
            v = p.view() if p.isVisible() else None
            if v is not None and v.path and os.path.normcase(v.path).startswith(rc) and OPTS["svn_status"]:
                v.refresh_svn()

    def set_chrome_collapsed(self, on, save=True):
        """상단 메뉴줄 + 즐겨찾기 바 접기 → 칸 위에 얇은 줄 하나만 (누르거나 Ctrl+Shift+M 으로 다시 펼침)"""
        self.topbar.setVisible(not on)
        self.searchbar.setVisible(not on)
        self.favbar.setVisible(bool(SETTINGS["show_favbar"]) and (not on or bool(SETTINGS["keep_favbar"])))   # v0.9.75: 접어도 즐겨찾기는 남길 수 있음 · 0.9.116: 줄째 숨기기
        self.chrome_strip.setVisible(on)
        if save:
            SETTINGS["chrome_collapsed"] = on
            log.info("메뉴·즐겨찾기 %s", "접음" if on else "펼침")

    def set_theme_mode(self, mode):
        SETTINGS["theme_mode"] = mode
        for k, w in enumerate(WINDOWS or [self]):
            w.apply_theme(app_wide=k == 0)
        log.info("화면 테마 %s → 어둡게=%s", mode, SETTINGS["dark"])

    def _on_system_scheme(self, *_):
        """윈도우 '앱 모드'가 바뀜 → '시스템 설정 따름'일 때만 따라감"""
        if SETTINGS["theme_mode"] == "system" and ui_parts.system_dark() != SETTINGS["dark"]:
            for k, w in enumerate(WINDOWS or [self]):   # 창이 여러 개면 처음 받은 창이 모두 바꿈
                w.apply_theme(app_wide=k == 0)
            log.info("윈도우 앱 모드 바뀜 → 어둡게=%s", SETTINGS["dark"])

    def set_language(self, code):
        """화면 언어 저장 → 다시 시작하면 적용 (None = 윈도우 표시 언어 따름)"""
        SETTINGS["lang"] = code
        new = code or i18n.windows_lang()
        log.info("언어 선택 %s (적용될 언어 %s, 지금 %s)", code, new, i18n.lang)
        if new != i18n.lang:
            # 안내는 '새 언어'로 (사용자가 읽을 수 있게) — 그 언어 파일에서 직접 찾음
            ko = "4Dir 를 다시 시작하면 언어가 바뀝니다  ✕"
            nd, en = ({} if new == "ko" else i18n._load(new)), i18n._load("en")

            def pick(k):   # 새 언어 글자 + 영어 같이 (사용자 11/30 '영문 같이 표기 — 모든 언어에'), 영어로 바꿀 땐 영어만
                a = (k if new == "ko" else nd.get(k) or en.get(k) or k).replace("  ✕", "").strip()
                b = (en.get(k) or k).replace("  ✕", "").strip()
                if new in i18n.RTL_LANGS:   # 번역 속 4Dir 도 i18n 처럼 왼쪽→오른쪽 묶음
                    a = a.replace("4Dir", "\u20664Dir\u2069")
                iso = lambda t: "\u2068" + t + "\u2069"   # 0.9.162 b2: 왼쪽→오른쪽·오른쪽→왼쪽 글자가 섞여도 각자 방향 (아랍어 '4 … Dir' 쪼개짐)
                return iso(a) if a == b else iso(a) + " (" + iso(b) + ")"
            msg = pick(ko) + "  ✕"
            rl = pick("지금 다시 시작")   # 0.9.162 b2 (사용자 11/30 '언어 바꾸면 자동으로 다시 시작')
            log.info("언어 바꿈 안내 %r / 단추 %r", msg, rl)
            self.show_notice(msg, sticky=True, action=(rl, self._restart_for_lang))   # 다시 시작해야 하는 안내 — 남겨 둠

    def _restart_for_lang(self):
        log.info("언어 바꿈 → 지금 다시 시작 (lang=%s)", SETTINGS["lang"])
        restart_app()

    def open_translation_fix(self, parent=None):
        """0.9.152 (사용자 11/26 '유저가 언어 팩 고쳐 올리기'): 사용자 번역 폴더(i18n.USER_LANG_DIR)에 지금 언어 파일을 복사해 두고
        폴더를 열어 줌 → 메모장으로 고치고 다시 시작하면 그 문구가 이김(i18n._load). 깃허브 안내(TRANSLATE_URL)로 보내 달라고 안내"""
        parent = parent or self
        code = i18n.lang
        if code == "ko":
            QtWidgets.QMessageBox.information(parent, T("번역 고치기"), T("한국어는 원문이라 고칠 번역 파일이 없습니다.\n다른 언어를 고르면 그 언어의 번역을 고칠 수 있습니다."))
            return
        dst = os.path.join(i18n.USER_LANG_DIR, code + ".json")
        try:
            os.makedirs(i18n.USER_LANG_DIR, exist_ok=True)
            if not os.path.exists(dst):
                shutil.copy2(os.path.join(i18n.LANG_DIR, code + ".json"), dst)
                log.info("번역 고치기: %s 복사", dst)
            else:
                log.info("번역 고치기: 이미 있음 %s", dst)
        except Exception as e:
            log.exception("번역 고치기 준비 실패")
            QtWidgets.QMessageBox.warning(parent, T("번역 고치기"), T('저장하지 못했습니다:\n{0}').format(e))
            return
        open_data_dir(i18n.USER_LANG_DIR)
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Information, T("번역 고치기"),
                                    T("방금 연 폴더의 {0} 파일을 메모장으로 고친 뒤 4Dir 를 다시 시작하면 고친 번역이 쓰입니다.\n업데이트해도 그대로 남습니다.\n\n고친 파일을 깃허브로 보내 주시면 다음 버전에 넣겠습니다.").format(code + ".json"),
                                    QtWidgets.QMessageBox.Close, parent)
        gh = box.addButton(T("깃허브 안내 열기"), QtWidgets.QMessageBox.ActionRole)
        box.exec()
        if box.clickedButton() is gh:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(TRANSLATE_URL))

    def toggle_dark(self):
        self.set_theme_mode("light" if SETTINGS["dark"] else "dark")

    def open_colors(self):
        return self.open_settings("colors")   # v0.9.105 설정 창 안에서

    def colors_panel(self):
        """설정 창 '색상' 안에 넣는 색상 설정 (v0.9.105) → (창, 끝났을 때 없음) — 바꾸면 바로 적용"""
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(T("색상 설정 (Colors)"))
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.addWidget(QtWidgets.QLabel(T("각 영역 색을 바꿉니다. 색 선택 창 아래 '알파'로 투명도도 바꿀 수 있습니다. 바로 적용됩니다.")))
        grid = QtWidgets.QGridLayout()
        lay.addLayout(grid)
        tk = SETTINGS.theme_key()   # 지금 켜진 테마(밝게/어둡게)의 색을 고침
        theme = dict(SETTINGS[tk])
        swatches = {}

        def paint(key):
            q = ui_parts.qcolor(theme[key])
            swatches[key].setStyleSheet(
                f"background:{ui_parts.css(theme[key])}; border:1px solid #888; min-width:70px; min-height:20px;")
            swatches[key].setText(f"{q.name()}  α{q.alpha()}")

        def pick(key):
            q = QtWidgets.QColorDialog.getColor(ui_parts.qcolor(theme[key]), dlg, ui_parts.THEME_KEYS[key][0],
                                                QtWidgets.QColorDialog.ShowAlphaChannel)
            if q.isValid():
                theme[key] = ui_parts.hexa(q)
                paint(key)
                SETTINGS[tk] = dict(theme)
                self.apply_theme()
                log.info("색상 변경 %s=%s", key, theme[key])

        for r, (key, (label, _l, _d)) in enumerate(ui_parts.THEME_KEYS.items()):
            grid.addWidget(QtWidgets.QLabel(label), r, 0)
            b = QtWidgets.QPushButton()
            b.clicked.connect(lambda _=False, k=key: pick(k))
            swatches[key] = b
            grid.addWidget(b, r, 1)
            paint(key)

        def reset():
            theme.update({k: (ui_parts.NORD_THEME.get(k, v[2]) if ui_parts.NORD else v[2] if SETTINGS["dark"] else v[1]) for k, v in ui_parts.THEME_KEYS.items()})
            for k in swatches:
                paint(k)
            SETTINGS[tk] = dict(theme)
            self.apply_theme()
            log.info("색상 기본값 복원")
        row = QtWidgets.QHBoxLayout()
        rb = QtWidgets.QPushButton(T("기본값으로"))
        rb.clicked.connect(reset)
        row.addWidget(rb)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        return dlg, None

    def toggle_on_top(self):
        on = not SETTINGS["on_top"]
        SETTINGS["on_top"] = on
        # QWidget.setWindowFlag 는 창을 숨기고 새로 만들어 깜박임 → 떠 있는 창(QWindow)의 속성만 바로 바꿈
        self.windowHandle().setFlag(Qt.WindowStaysOnTopHint, on)
        self.act_top.setChecked(on)
        log.info("항상 위 %s", on)

    # ---------------------------------------------------------- 작업 공간(이름 붙인 창 구성) 저장/불러오기
    def _ws_list(self):
        os.makedirs(WS_DIR, exist_ok=True)
        out = []
        for fn in sorted(os.listdir(WS_DIR), key=lambda n: os.path.getmtime(os.path.join(WS_DIR, n)), reverse=True):
            if fn.endswith(".json"):
                out.append((fn[:-5], os.path.join(WS_DIR, fn)))
        return out

    def save_workspace(self):
        name, ok = QtWidgets.QInputDialog.getText(self, T("현재 창 구성 저장"), T("이름 (같은 이름이면 덮어씀):"),
                                                  text=time.strftime(T("작업_%m%d_%H%M")))
        name = "".join(c for c in name.strip() if c not in '\\/:*?"<>|')
        if not ok or not name:
            return
        os.makedirs(WS_DIR, exist_ok=True)
        p = os.path.join(WS_DIR, name + ".json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(self.collect_state(), f, ensure_ascii=False, indent=1)
        log.info("작업 공간 저장 %s", p)
        self.show_notice(T("창 구성 '{0}' 저장됨  ✕").format(name), ms=1000)   # 저장 알림은 1초 (10/5 사용자 요청)

    def load_workspace(self, name, path):
        try:
            with open(path, encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            log.exception("작업 공간 읽기 실패 %s", path)
            self.show_notice(T("창 구성 '{0}' 을(를) 읽지 못했습니다 (지금 구성은 그대로)  ✕").format(name))   # v0.9.98
            return False
        self.sessions.snapshot(self.collect_state(), force=True)   # 불러오기 전 지금 상태 보관
        log.info("작업 공간 불러오기 %s", path)
        self.apply_state(st, geometry=False)
        self.save_state()
        self.show_notice(T("창 구성 '{0}' 불러옴 (이전 상태는 '자동 기록'에 보관)  ✕").format(name))
        return True

    # v0.9.98 이슈 #1: 단축키로 창 구성 바로 전환 — 최근 저장한 것 · 지정 1 · 지정 2 (불러오기는 메뉴와 같은 load_workspace)
    def _ws_path(self, name):
        return os.path.join(WS_DIR, name + ".json")

    def load_ws_latest(self):
        """최근 저장한 창 구성 = 저장 파일 수정 시각 최신 (불러오기·이름 변경으로는 안 바뀜, 메뉴 목록 순서와 같음)"""
        ws = self._ws_list()
        if not ws:
            log.info("최근 창 구성 단축키: 저장본 없음")
            self.show_notice(T("저장된 창 구성이 없습니다. '창 저장/불러오기 ▸ 현재 창 구성 저장'으로 먼저 저장하세요  ✕"))
            return False
        log.info("최근 창 구성 단축키 → %s", ws[0][0])
        return self.load_workspace(*ws[0])

    def load_ws_slot(self, n):
        name = (SETTINGS["ws_slots"] or {}).get(str(n))
        if not name:
            log.info("지정 %d 단축키: 미지정", n)
            self.show_notice(T("지정 {0} 에 연결된 창 구성이 없습니다. '창 저장/불러오기 ▸ 지정 {0}(으)로 설정'에서 고르세요  ✕").format(n))
            return False
        p = self._ws_path(name)
        if not os.path.isfile(p):   # 다른 저장본으로 대신하지 않음
            log.info("지정 %d 단축키: 파일 없음 %s", n, p)
            self.show_notice(T("지정 {0} 의 창 구성 '{1}' 을(를) 찾을 수 없습니다 (지워졌거나 밖에서 이름이 바뀜)  ✕").format(n, name))
            return False
        log.info("지정 %d 단축키 → %s", n, name)
        return self.load_workspace(name, p)

    def set_ws_slot(self, n, name):
        slots = dict(SETTINGS["ws_slots"] or {})
        if name:
            slots[str(n)] = name
        else:
            slots.pop(str(n), None)
        SETTINGS["ws_slots"] = slots
        log.info("지정 %d = %s", n, name)
        self.show_notice((T("지정 {0} = '{1}'  ✕").format(n, name)) if name else T("지정 {0} 해제  ✕").format(n), ms=2000)

    def rename_workspace(self, name, path, new=None):
        """저장된 창 구성 이름 변경 — 같은 이름이 있으면 덮어쓰지 않음, 지정 1·2 연결은 따라감, 파일 시각 그대로(최근 순서 안 바뀜)"""
        if new is None:
            new, ok = QtWidgets.QInputDialog.getText(self, T("창 구성 이름 변경"), T("새 이름:"), text=name)
            if not ok:
                return False
        new = "".join(c for c in new.strip() if c not in '\\/:*?"<>|')
        if not new or new == name:
            return False
        dst = self._ws_path(new)
        if os.path.exists(dst) and os.path.normcase(dst) != os.path.normcase(path):
            log.info("창 구성 이름 변경 거부(같은 이름 있음) %s → %s", name, new)
            QtWidgets.QMessageBox.warning(self, T("창 구성 이름 변경"), T("같은 이름의 창 구성 '{0}' 이(가) 이미 있습니다. 다른 이름을 쓰세요.").format(new))
            return False
        os.rename(path, dst)
        slots = dict(SETTINGS["ws_slots"] or {})
        for k, v in list(slots.items()):
            if v == name:
                slots[k] = new
        SETTINGS["ws_slots"] = slots
        log.info("창 구성 이름 변경 %s → %s (지정 %s)", name, new, slots)
        self.show_notice(T("창 구성 이름 변경: '{0}' → '{1}'  ✕").format(name, new), ms=2000)
        return True

    def delete_workspace(self, name, path):
        if QtWidgets.QMessageBox.question(self, T("삭제"), T("저장된 창 구성 '{0}' 을(를) 지울까요?").format(name)) == QtWidgets.QMessageBox.Yes:
            os.remove(path)
            log.info("작업 공간 삭제 %s", path)

    def _fill_layout_menu(self, m):
        m.clear()
        for key, label in LAYOUTS:
            a = m.addAction(layout_icon(key), label, lambda k=key: self.set_layout(k, equalize=True))
            a.setCheckable(True)
            a.setChecked(self.layout_mode == key)
        m.addSeparator()
        g = parse_grid(self.layout_mode)
        a = m.addAction(layout_icon(self.layout_mode if g else grid_key(3, 3)),
                        T('직접 지정 (지금 가로 {0} x 세로 {1})…').format(g[0], g[1]) if g else T("직접 지정 (가로 x 세로)…"), self.open_grid_dialog)
        a.setCheckable(True)
        a.setChecked(bool(g))

    def show_layout_popup(self):
        """레이아웃 고르기 창 (v0.9.92): 맥스 뷰포트 레이아웃처럼 그림 버튼 격자. 고르면 닫힘"""
        pop = LayoutPopup(self)
        b = self.layout_btn
        pop.adjustSize()
        gp = b.mapToGlobal(QtCore.QPoint(0, b.height()))
        scr = (b.screen() or QtWidgets.QApplication.primaryScreen()).availableGeometry()
        gp.setX(max(scr.left(), min(gp.x(), scr.right() - pop.width())))
        pop.move(gp)
        pop.show()
        self.layout_popup = pop   # 시험용
        log.info("레이아웃 고르기 창 (지금 %s)", self.layout_mode)
        return pop

    def open_grid_dialog(self):
        """가로 x 세로 칸 수를 입력받아 나눔 (최대 5 x 4)"""
        g = parse_grid(self.layout_mode)
        if not g:   # 지금 미리 정한 배치면 그 모양에 가까운 값으로 시작
            rows = layout_rows(self.layout_mode) or [[0]]
            g = (max(len(r) for r in rows), len(rows))
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(T("칸 나누기 직접 지정 (Custom Layout)"))
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.addWidget(QtWidgets.QLabel(T('가로(왼쪽→오른쪽) 칸 수와 세로(위→아래) 줄 수를 정합니다. 최대 가로 {0} x 세로 {1}.').format(MAX_COLS, MAX_ROWS)))
        form = QtWidgets.QFormLayout()
        sc, sr = QtWidgets.QSpinBox(), QtWidgets.QSpinBox()
        sc.setRange(1, MAX_COLS)
        sr.setRange(1, MAX_ROWS)
        sc.setValue(g[0])
        sr.setValue(g[1])
        form.addRow(T("가로 칸 수 (Columns)"), sc)
        form.addRow(T("세로 줄 수 (Rows)"), sr)
        lay.addLayout(form)
        prev = QtWidgets.QLabel()
        prev.setAlignment(Qt.AlignCenter)
        lay.addWidget(prev)

        def upd():
            prev.setPixmap(layout_icon(grid_key(sc.value(), sr.value()), 110, 86).pixmap(110, 86))
            prev.setToolTip(T('총 {0}칸').format(sc.value() * sr.value()))
            ok.setText(T('적용 (총 {0}칸)').format(sc.value() * sr.value()))
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        ok = bb.button(QtWidgets.QDialogButtonBox.Ok)
        ok.setMinimumWidth(130)
        bb.button(QtWidgets.QDialogButtonBox.Cancel).setText(T("취소"))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        sc.valueChanged.connect(upd)
        sr.valueChanged.connect(upd)
        upd()
        if dlg.exec():
            log.info("레이아웃 직접 지정 가로 %d x 세로 %d", sc.value(), sr.value())
            self.set_layout(grid_key(sc.value(), sr.value()), equalize=True)
        else:   # 취소 → 툴바 체크를 원래 레이아웃으로
            self.set_layout(self.layout_mode)

    def _fill_fav_menu(self, m):
        fill_fav_menu(m, self.open_fav, None)
        m.addSeparator()
        v = self.pane().view()
        a = m.addAction(T("현재 폴더를 즐겨찾기에 추가 (Ctrl+D)"), lambda: FAV.add(v.path))
        a.setEnabled(bool(v) and v.path != THIS_PC)

        def reimport():
            n = FAV.reimport()
            self.show_notice(T('윈도우 탐색기 즐겨찾기에서 {0}개 가져옴 (이미 있던 것은 건너뜀)  ✕').format(n))
        m.addSeparator()
        m.addAction(T("즐겨찾기 정리…"), self.open_fav_organizer)
        m.addAction(T("윈도우 탐색기 즐겨찾기 가져오기 (선택)"), reimport)

    def _fill_session_menu(self, m):
        m.clear()
        m.addAction(T("현재 창 구성 저장…"), self.save_workspace)
        ws = self._ws_list()
        load = m.addMenu(T("불러오기"))
        dele = m.addMenu(T("삭제"))
        if not ws:
            for mm in (load, dele):
                a = mm.addAction(T("(저장된 창 구성 없음)"))
                a.setEnabled(False)
        slots = SETTINGS["ws_slots"] or {}
        mark = {v: k for k, v in sorted(slots.items(), reverse=True)}
        for name, path in ws:
            tag = T("  [지정 {0}]").format(mark[name]) if name in mark else ""
            load.addAction(name + tag, lambda n=name, p=path: self.load_workspace(n, p))
            dele.addAction(name, lambda n=name, p=path: self.delete_workspace(n, p))
        # v0.9.98 이슈 #1: 단축키로 바로 불러오기 (키는 '단축키 설정'에서 정함)
        m.addSeparator()
        a = m.addAction(mlabel(T("최근 저장한 구성 불러오기 ({0})").format(ws[0][0] if ws else T("없음")), "ws_latest"), self.load_ws_latest)
        a.setEnabled(bool(ws))
        for n in (1, 2):
            m.addAction(mlabel(T("지정 {0} 불러오기 ({1})").format(n, slots.get(str(n)) or T("미지정")), f"ws_slot{n}"),
                        lambda n=n: self.load_ws_slot(n))
        for n in (1, 2):
            sm = m.addMenu(T("지정 {0}(으)로 설정").format(n))
            for name, path in ws:
                a = sm.addAction(name, lambda n=n, nm=name: self.set_ws_slot(n, nm))
                a.setCheckable(True)
                a.setChecked(slots.get(str(n)) == name)
            if not ws:
                sm.addAction(T("(저장된 창 구성 없음)")).setEnabled(False)
            sm.addSeparator()
            a = sm.addAction(T("지정 해제"), lambda n=n: self.set_ws_slot(n, None))
            a.setEnabled(bool(slots.get(str(n))))
        ren = m.addMenu(T("이름 변경"))
        for name, path in ws:
            ren.addAction(name, lambda n=name, p=path: self.rename_workspace(n, p))
        if not ws:
            ren.addAction(T("(저장된 창 구성 없음)")).setEnabled(False)
        m.addSeparator()
        auto = m.addMenu(T("자동 기록에서 복구 (크래시 대비)"))
        snaps = self.sessions.list(visible=state_panes)
        if not snaps:
            a = auto.addAction(T("(보관된 기록 없음)"))
            a.setEnabled(False)
        for label, path in snaps:
            auto.addAction(label, lambda p=path: self.restore_session(p))
        auto.addSeparator()
        auto.addAction(T("자동 기록 폴더 열기"), lambda: open_data_dir(session.SESS_DIR))

    def _fill_tool_menu(self, m):
        m.clear()
        mm = m.addAction(memo_icon(), mlabel(T("메모 창"), "toggle_memo"), lambda: self.toggle_memo())   # 빌드 9: 도구 맨 위
        mm.setCheckable(True)
        mm.setChecked(bool(SETTINGS["memo_on"]))
        m.addAction(mlabel(T("계산기"), "toggle_calc"), self.toggle_calc)   # 0.9.111
        cm = m.addMenu(toolicons.icon("capture", 16), T("화면 캡처"))   # 0.9.173 빌드 1 (빌드 3: 아이콘, 상단 단추와 같은 메뉴)
        self._fill_cap_menu(cm)
        m.addSeparator()
        sm = m.addMenu(T("창 저장/불러오기"))   # v0.9.103 메뉴줄에서 여기로
        sm.aboutToShow.connect(lambda: self._fill_session_menu(sm))
        m.addSeparator()
        m.addAction(T("Explorer Check (탐색기 점검)"), self.open_check)
        m.addAction(T("이름 일괄 변경…"), lambda: self.open_batch_rename(self.pane().view().selected_paths() if self.pane().view() else []))
        m.addAction(mlabel(T("두 칸 비교"), "compare"), self.compare_panes)
        m.addAction(mlabel(same_folder_label(), "same_folder"), self.same_folder_other)   # 0.9.112
        sb = m.addAction(mlabel(T("두 칸 같이 이동"), "sync_browse"), self.toggle_sync_browse)   # 0.9.127 빌드 5
        sb.setCheckable(True)
        sb.setChecked(bool(self.sync_pair))
        m.addAction(mlabel(T("패턴으로 고르기…"), "select_pattern"), lambda: self.pane().view() and self.pane().view().select_pattern())
        m.addAction(mlabel(T("고른 것만 보기"), "show_selected"), lambda: self.pane().view() and self.pane().view().show_selected_only())   # 0.9.127 빌드 5
        m.addAction(mlabel(T("파일 색 규칙…"), "color_rules"), self.edit_color_rules)   # 0.9.127 빌드 5
        m.addAction(mlabel(T("하위 폴더 펼쳐 보기"), "flat_view"), lambda: self.pane().view() and self.pane().view().flat_view())   # 빌드 20
        m.addAction(mlabel(T("중복 파일 찾기…"), "find_dupes"), lambda: self.find_dupes(self.pane().view()))   # 빌드 20
        m.addSeparator()   # 0.9.109 빌드 3
        m.addAction(mlabel(T("폴더 맞추기 (두 칸)…"), "sync_dirs"), self.sync_dirs)
        m.addAction(mlabel(T("디스크 사용량 트리맵"), "space_map"), lambda: self.space_map())
        m.addAction(mlabel(T("FTP 연결…"), "ftp_connect"), self.ftp_connect)
        m.addAction(toolicons.icon("oplog", 16), T("작업 기록 (복사·이동·삭제)…"), self.open_oplog)   # 0.9.116
        m.addAction(toolicons.icon("grep", 16), T("내용 찾기 (파일 속 글자)…"), lambda: self.pane().view() and self.pane().view().grep_here())
        tm = m.addMenu(T("태그로 보기"))
        tm.aboutToShow.connect(lambda: self._fill_tags_menu(tm))
        self._fill_tags_menu(tm)
        sm2 = m.addMenu(T("가상 그룹"))
        sm2.aboutToShow.connect(lambda: self._fill_sets_menu(sm2))
        self._fill_sets_menu(sm2)
        m.addAction(mlabel(T("My메뉴 편집…"), "user_buttons"), self.edit_user_buttons)   # 0.9.113 이름 (사용자 단추 → My메뉴)
        m.addSeparator()
        m.addAction(mlabel(T("기능 검색…"), "palette"), self.open_palette)   # 0.9.113 이름 (명령 찾기 → 기능 검색)
        set_menu_icons(m)   # 0.9.111 빌드 4 도구 아이콘
        set_menu_tips(m)
        # v0.9.104 사용자 11/5: 사용법·로그·문제 보고·새 버전·홈페이지·후원은 설정 창 '정보'로

    def export_settings(self, dest=None):
        """설정 전체 내보내기 (v0.9.94): 보기·단축키·즐겨찾기·창과 탭(탭 색 포함)·색 라벨·창 구성 → zip 하나"""
        self.save_state()
        if dest is None:
            start = os.path.join(os.path.expanduser("~"), "Documents", time.strftime("4Dir_settings_%Y%m%d.zip"))
            dest, _f = QtWidgets.QFileDialog.getSaveFileName(self, T("설정 내보내기"), start, "zip (*.zip)")
            if not dest:
                return None
        try:
            n = backup.export_zip(DATA_DIR, dest, QE_VERSION)
        except Exception as ex:
            log.exception("설정 내보내기 실패 %s", dest)
            QtWidgets.QMessageBox.warning(self, T("설정 내보내기"), T("저장하지 못했습니다.\n{0}").format(ex))
            return None
        self.show_notice(T("설정을 저장했습니다 ({0}개 파일): {1}").format(n, dest) + "  ✕", ms=10000)
        return dest

    # ---------------------------------------------------------- 0.9.114 구글 드라이브 백업 (선택)
    def _gd_run(self, kind, fn, status):
        """뒤 스레드에서 fn() → _gd_done(kind, 결과, 오류)"""
        if getattr(self, "_gd_busy", None):
            log.info("구글 드라이브: 이미 진행 중 (%s) → %s 건너뜀", self._gd_busy, kind)
            return False
        if not hasattr(self, "_gd_sig"):
            self._gd_sig = _GdSig(self)
            self._gd_sig.done.connect(self._gd_done)
        self._gd_busy = status
        self.gdrive_changed.emit()
        sig = self._gd_sig

        def work():
            try:
                r = fn()
                sig.done.emit(kind, r, None)
            except Exception as ex:
                log.exception("구글 드라이브 %s 실패", kind)
                sig.done.emit(kind, None, str(ex) or type(ex).__name__)
        threading.Thread(target=work, daemon=True, name="gdrive-" + kind).start()
        return True

    def _gd_done(self, kind, r, err):
        self._gd_busy = None
        if err == gdrive.NO_DRIVE:   # 0.9.115 구글 화면에서 드라이브 권한 체크를 끄고 넘어감 → 연결 풀고 다시 로그인 안내
            log.warning("구글 드라이브 권한 없음 (%s) → 연결 끊고 다시 로그인 안내", kind)
            gdrive._cred_delete()
            self.show_notice(T("⚠ 구글 드라이브 권한이 빠졌습니다. 다시 '구글로 로그인'을 누르고, 구글 화면에서 '구글 드라이브' 항목에 체크한 뒤 계속을 누르세요  ✕"), sticky=True)
            self.gdrive_changed.emit()
            return
        if kind == "login":
            if err:
                self.show_notice(T("⚠ 구글 로그인을 마치지 못했습니다: {0}  ✕").format(err), ms=10000)
            else:
                self.show_notice(T("구글 드라이브에 연결했습니다: {0} — 바로 첫 백업을 합니다  ✕").format(r or "?"), ms=8000)
                QtCore.QTimer.singleShot(200, lambda: self.gdrive_backup(manual=True))
        elif kind in ("backup", "auto"):
            if err:
                if kind == "backup":
                    self.show_notice(T("⚠ 구글 드라이브 백업 실패: {0}  ✕").format(err), ms=10000)
            else:
                SETTINGS["gdrive_last"], SETTINGS["gdrive_last_name"] = time.time(), r[0]
                log.info("구글 드라이브 백업 완료 %s (%d바이트, %s)", r[0], r[1], "수동" if kind == "backup" else "자동")
                if kind == "backup":
                    self.show_notice(T("구글 드라이브에 백업했습니다 ({0} KB)  ✕").format(max(1, r[1] // 1024)), ms=5000)
        elif kind == "list":
            if err:
                self.show_notice(T("⚠ 구글 드라이브 백업 목록을 받지 못했습니다: {0}  ✕").format(err), ms=10000)
            else:
                self._gd_pick(r)
        elif kind == "download":
            if err:
                self.show_notice(T("⚠ 백업을 받지 못했습니다: {0}  ✕").format(err), ms=10000)
            else:
                after, self._gd_after = getattr(self, "_gd_after", None), None
                if after:   # 0.9.160 b5: 즐겨찾기만 불러오기 (설정은 안 바꿈)
                    after(r)
                else:
                    self.import_settings(r)
        elif kind == "logout":
            self.show_notice(T("구글 드라이브 연결을 끊었습니다 (드라이브에 있던 백업은 그대로)  ✕"), ms=6000)
        self.gdrive_changed.emit()

    def gdrive_login(self):
        if not gdrive.client(BIN_DIR):
            self.show_notice(T("구글 백업은 홈페이지에서 받은 4Dir 에서 쓸 수 있습니다.") + "  ✕", ms=10000,
                             action=(T("홈페이지 열기"), lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(SITE_URL))))
            return
        stop = self._gd_stop = threading.Event()
        ok = gd_result_page(True, T("구글 드라이브에 연결했습니다"), T("이 탭을 닫고 4Dir 로 돌아가세요. 설정 백업이 곧 시작됩니다."))
        bad = gd_result_page(False, T("연결하지 못했습니다"), T("이 탭을 닫고 4Dir 에서 다시 시도해 주세요."))
        if self._gd_run("login", lambda: gdrive.login(BIN_DIR, done_html=ok, fail_html=bad, stop=stop), T("브라우저에서 로그인 중…")):
            self.show_notice(T("브라우저에서 구글 계정으로 로그인하고 '허용'을 누르세요 (5분 안에)  ✕"), ms=15000)

    def gdrive_logout(self):
        if QtWidgets.QMessageBox.question(self, T("연결 끊기"), T("구글 드라이브 연결을 끊을까요?\n드라이브에 저장된 백업은 지워지지 않습니다.")) != QtWidgets.QMessageBox.Yes:
            return
        self._gd_run("logout", lambda: gdrive.logout(BIN_DIR), T("연결 끊는 중…"))

    def gdrive_backup(self, manual=False):
        """지금 백업 (manual) / 자동 백업 (하루 한 번, 로그인했고 켜 둔 때만)"""
        if not gdrive.client(BIN_DIR) or not gdrive._cred_read():
            return False
        if not manual and (not SETTINGS["gdrive_auto"] or time.time() - float(SETTINGS["gdrive_last"] or 0) < GD_DUE):
            return False
        self.save_state()
        log.info("구글 드라이브 %s 백업 시작", "수동" if manual else "자동")
        return self._gd_run("backup" if manual else "auto", lambda: gdrive.backup_now(BIN_DIR, QE_VERSION, data_dir=DATA_DIR), T("백업 중…"))

    def gdrive_restore(self):
        self._gd_after = None
        self._gd_run("list", lambda: gdrive.list_backups(BIN_DIR), T("백업 목록 받는 중…"))

    def gdrive_pick_backup(self, after):
        """0.9.160 b5: 구글 드라이브 백업을 골라 받기만 → after(zip 경로). 즐겨찾기 정리 창 '백업에서 불러오기' (설정은 안 바꿈).
        로그인 안 돼 있으면 False"""
        if not gdrive.client(BIN_DIR) or not gdrive._cred_read():
            return False
        if self._gd_run("list", lambda: gdrive.list_backups(BIN_DIR), T("백업 목록 받는 중…")):
            self._gd_after = after
        return True

    def _gd_pick(self, files):
        favs = bool(getattr(self, "_gd_after", None))
        if not files:
            self._gd_after = None
            QtWidgets.QMessageBox.information(self, T("구글 드라이브에서 되살리기"), T("구글 드라이브에 4Dir 백업이 아직 없습니다."))
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(T("구글 드라이브 백업에서 즐겨찾기 불러오기") if favs else T("구글 드라이브에서 되살리기"))
        dlg.resize(560, 360)
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.addWidget(QtWidgets.QLabel(T("즐겨찾기를 불러올 백업을 고르세요 (새것부터). 즐겨찾기만 읽고 다른 설정은 바꾸지 않습니다.") if favs else
                                       T("되살릴 백업을 고르세요 (새것부터). 고르면 지금 설정을 따로 보관한 뒤 바꾸고 4Dir 를 다시 시작합니다.")))
        lst = QtWidgets.QListWidget()
        for f in files:
            m = re.match(r"4Dir_backup_(\d{8})_(\d{6})_(.*)\.zip$", f.get("name", ""))
            when = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:]} {m.group(2)[:2]}:{m.group(2)[2:4]}" if m else f.get("createdTime", "")
            it = QtWidgets.QListWidgetItem(f"{when}   ·   {m.group(3) if m else f.get('name')}   ·   {max(1, int(f.get('size', 0) or 0) // 1024)} KB")
            it.setData(Qt.UserRole, f.get("id"))
            lst.addItem(it)
        lst.setCurrentRow(0)
        lst.itemDoubleClicked.connect(lambda *_: dlg.accept())
        lay.addWidget(lst, 1)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.button(QtWidgets.QDialogButtonBox.Ok).setText(T("불러오기") if favs else T("되살리기"))
        bb.button(QtWidgets.QDialogButtonBox.Cancel).setText(T("취소"))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        self._gd_pick_dlg = dlg   # 시험용
        if not dlg.exec() or lst.currentItem() is None:
            self._gd_after = None
            return
        fid = lst.currentItem().data(Qt.UserRole)
        import tempfile
        dest = os.path.join(tempfile.gettempdir(), "4Dir_gdrive_favs.zip" if favs else "4Dir_gdrive_restore.zip")
        log.info("구글 드라이브 백업 되살리기 고름 %s", lst.currentItem().text())
        self._gd_run("download", lambda: gdrive.download(BIN_DIR, fid, dest), T("백업 받는 중…"))

    def import_settings(self, src=None, restart=True):
        """설정 가져오기 (v0.9.94): 백업 zip → 다음 시작 때 적용 → 4Dir 다시 시작. 지금 설정은 bin\\restore_backup 에 보관"""
        if src is None:
            src, _f = QtWidgets.QFileDialog.getOpenFileName(self, T("설정 가져오기"), os.path.join(os.path.expanduser("~"), "Documents"),
                                                            "zip (*.zip)")
            if not src:
                return False
        info = backup.read_manifest(src)
        if info is None:
            QtWidgets.QMessageBox.warning(self, T("설정 가져오기"), T("4Dir 설정 백업 파일이 아닙니다.\n{0}").format(src))
            return False
        if restart and QtWidgets.QMessageBox.question(
                self, T("설정 가져오기"),
                T("이 백업으로 모든 설정을 바꾸고 4Dir 를 다시 시작합니다.\n\n백업: v{0} · {1}\n\n지금 설정은 4Dir 폴더의 bin\\restore_backup 에 따로 보관합니다.")
                .format(info.get("version", "?"), info.get("saved", "?"))) != QtWidgets.QMessageBox.Yes:
            return False
        backup.stage_restore(DATA_DIR, src)
        if restart:
            restart_app()
        return True

    def save_report(self):
        """로그·설정·화면 상태·버전 정보를 zip 하나로 4Dir 폴더의 reports 에 저장 → 사용자는 이 파일만 보내면 됨.
        (10/6 사용자: 바탕 화면에 두면 지저분함) 프로그램 폴더에 못 쓰면(예: Program Files) 내 로컬 앱 데이터Dir
eports.
        색인(검색 이름 목록)·즐겨찾기·세션 기록은 넣지 않음"""
        import zipfile
        import platform
        desk = report_dir()
        name = T('4Dir_문제보고_v{0}_{1}.zip').format(QE_VERSION, time.strftime('%Y%m%d_%H%M%S'))
        out = os.path.join(desk, name)
        if getattr(self, "_report_busy", False):
            log.info("문제 보고: 이미 만드는 중 → 건너뜀")
            return
        # 0.9.178 빌드 3: PC 환경(원드라이브·디스크 종류·백신·로그인 뒤 시간)도 넣음 → 안내 글에 한 줄 더
        if QtWidgets.QMessageBox.question(
                self, T("문제 보고용 로그 저장"),
                T('다음을 zip 하나로 저장합니다.\n\n  · 실행 기록(로그)\n  · 설정과 지금 칸·탭 구성 (열어 둔 폴더 경로가 들어 있습니다)\n  · 4Dir·윈도우·파이썬 버전, 화면 배율\n  · PC 환경 (원드라이브 사용 여부, 디스크 종류, 백신 이름, 로그인한 뒤 지난 시간)\n\n검색 색인·즐겨찾기·파일 내용은 넣지 않습니다.\n\n저장 위치: {0}').format(out)) != QtWidgets.QMessageBox.Yes:
            return
        try:
            self.save_state()
            scr = self.screen()
            info = [f"4Dir {QE_VERSION} build {QE_BUILD}", f"저장 시각 {time.strftime('%Y-%m-%d %H:%M:%S')}",
                    f"윈도우 {platform.platform()} ({platform.version()})", f"파이썬 {sys.version.split()[0]} {sys.executable}",
                    f"Qt {QtCore.qVersion()}", f"실행 위치 {BIN_DIR}", f"데이터 {DATA_DIR} (스토어판 {datadir.PACKAGED})",
                    f"화면 {scr.size().width()}x{scr.size().height()} 배율 {scr.devicePixelRatio():.2f} DPI {scr.logicalDotsPerInch():.0f}" if scr else "화면 ?",
                    f"레이아웃 {self.layout_mode}, 칸 {len(self.panes)}개", f"화면 테마 {SETTINGS['theme_mode']} 어둡게={SETTINGS['dark']}",
                    f"검색 색인 {SEARCH.state if SEARCH else '-'} {SEARCH.count() if SEARCH else 0}개"]
            # 설정은 파일이 없을 수도 있으니(아무것도 안 바꾼 경우) 지금 쓰는 값을 그대로 기록 — 화면 스레드에서 글로 만들어 둠
            settings_txt = json.dumps(SETTINGS.data, ensure_ascii=False, indent=1)
            folders = []

            def walk(v):   # 칸·탭 상태에서 폴더 경로만 (드라이브 종류·원드라이브 여부를 보려고)
                if isinstance(v, dict):
                    for x in v.values():
                        walk(x)
                elif isinstance(v, (list, tuple)):
                    for x in v:
                        walk(x)
                elif isinstance(v, str) and len(v) >= 3 and (v[1:3] == ":\\" or v.startswith("\\\\")) and v not in folders:
                    folders.append(v)
            walk(self.collect_state())
        except Exception as e:
            log.exception("문제 보고용 로그 저장 실패 (준비)")
            QtWidgets.QMessageBox.warning(self, T("문제 보고용 로그 저장"), T('저장하지 못했습니다:\n{0}').format(e))
            return
        if not hasattr(self, "_report_sig"):
            self._report_sig = _ReportSig(self)
            self._report_sig.done.connect(self._report_done)
        sig = self._report_sig
        self._report_busy = True
        self.show_notice(T("문제 보고 파일 만드는 중… (PC 환경 확인, 최대 15초)"), ms=15000)
        log.info("문제 보고 만들기 시작 %s (열린 폴더 %d개)", out, len(folders))

        def work():
            # 0.9.178 빌드 3: PC 환경은 뒤 스레드 (백신 질의 PowerShell·원드라이브 안 파일 속성 훑기). 12초 넘으면 없이 저장
            t0 = time.perf_counter()
            box = {}
            th = threading.Thread(target=lambda: box.update(d=envdiag.collect(
                os.path.dirname(BIN_DIR), DATA_DIR, folders[:60], log_dir=LOG_DIR)), daemon=True, name="envdiag-report")
            th.start()
            th.join(REPORT_ENV_SEC)
            d = box.get("d")
            env_lines = envdiag.lines(d) if d else ["", "[PC 환경] %d초 안에 못 모음 (원드라이브·디스크가 응답 없음?)" % REPORT_ENV_SEC]
            short = envdiag.short(d) if d else ["Env: timeout %ds" % REPORT_ENV_SEC]
            for ln in env_lines:
                if ln:
                    log.info("문제 보고 환경 | %s", ln)
            try:
                n = 0
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                    z.writestr("정보.txt", "\r\n".join(info + env_lines))
                    if d:
                        z.writestr("환경.json", json.dumps(d, ensure_ascii=False, indent=1, default=str))
                    for f in sorted(os.listdir(LOG_DIR)):
                        if f.lower().startswith("4dir") or f.lower().endswith(".log") or ".log." in f.lower():
                            z.write(os.path.join(LOG_DIR, f), "log/" + f)
                            n += 1
                    z.writestr("4Dir_settings.json", settings_txt)
                    if os.path.exists(STATE_FILE):
                        z.write(STATE_FILE, "4Dir_state.json")
                log.info("문제 보고용 로그 저장 %s (로그 %d개, %.0fKB, 환경 %s, %.1f초)", out, n, os.path.getsize(out) / 1024,
                         "있음" if d else "시간 초과", time.perf_counter() - t0)
                sig.done.emit(out, "", json.dumps(short))
            except Exception as e:
                log.exception("문제 보고용 로그 저장 실패")
                sig.done.emit(out, str(e) or type(e).__name__, "[]")
        threading.Thread(target=work, daemon=True, name="save-report").start()

    def _report_done(self, out, err, short_json):
        """문제 보고 zip 을 뒤에서 다 만든 뒤 (화면 스레드): 탐색기에 보여 주고 경로 복사·메일 단추 알림"""
        self._report_busy = False
        if err:
            QtWidgets.QMessageBox.warning(self, T("문제 보고용 로그 저장"), T('저장하지 못했습니다:\n{0}').format(err))
            return
        try:
            self._report_short = json.loads(short_json)   # 메일 본문에 넣음 (zip 을 안 붙여도 핵심이 오게)
        except ValueError:
            self._report_short = []
        out = real_path(out)   # 0.9.150 빌드 2 (사용자 11/25 받은 의견 '탐색기가 문서 폴더로 열림'): 스토어판 실제 위치
        # 저장한 파일을 윈도우 탐색기 새 창에서 선택해 보여줌 (10/6 사용자: 쓰던 탭을 건드리지 말 것)
        log.info("문제 보고 파일을 탐색기에서 보여줌 %s", out)
        try:
            subprocess.Popen(["explorer.exe", "/select,", out])
        except OSError:
            log.exception("탐색기 열기 실패 %s", out)
        QtWidgets.QApplication.clipboard().setText(out)   # 경로를 바로 붙여 넣을 수 있게 (메일·대화창)
        # v0.9.61: 깃허브 계정 없이도 보낼 수 있게 '메일로 보내기' (support@4dir.net) — 메일 창 + 탐색기에서 zip 끌어 넣기
        self.show_notice(T('저장했고 파일 경로를 복사했습니다: {0} — 이 파일을 {1} 로 보내 주세요  ✕').format(out, SUPPORT_EMAIL), sticky=True,
                         action=(T("메일로 보내기"), lambda: self.mail_report(out)))

    def mail_support(self):
        """0.9.138 빌드 1: 문제·의견 메일 창 (첨부 없음). 메일 프로그램이 없으면 주소를 복사하고 알림"""
        import platform
        from urllib.parse import quote
        subject = f"[4Dir] v{QE_VERSION}"
        body = (chr(13) + chr(10)).join([T("어떤 문제가 있었나요? (무엇을 하다가, 어떻게 됐는지)"), "", "", "----",
                                         f"4Dir {QE_VERSION} ({QE_BUILD}) / {platform.platform()}",
                                         T("로그가 필요하면: 설정 → 정보 → 문제 보고용 로그 저장")])
        url = f"mailto:{SUPPORT_EMAIL}?subject={quote(subject)}&body={quote(body)}"
        ok = QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
        log.info("메일 보내기 창 열기 %s → %s", SUPPORT_EMAIL, ok)
        if not ok:
            QtWidgets.QApplication.clipboard().setText(SUPPORT_EMAIL)
            self.show_notice(T("메일 프로그램을 열지 못했습니다. 주소를 복사했습니다: {0}  ✕").format(SUPPORT_EMAIL), sticky=True)
        return ok

    def mail_report(self, path):
        """문제 보고 메일 창 열기 (mailto). 첨부는 메일 프로그램 규칙상 자동으로 못 넣음 → 탐색기에 zip 을 보여 주고 끌어 넣게 안내.
        메일 프로그램이 없으면 주소를 복사하고 알림"""
        import platform
        from urllib.parse import quote
        subject = f"[4Dir] v{QE_VERSION} problem report"   # 빌드 3: 받은 편지함에서 [4Dir] 말머리로 구분 (사용자 11/5)
        # 0.9.178 빌드 3 (12/13 중국 사용자가 zip 없이 보냄): 첨부 안내를 맨 위에 크게 + 아래에 PC 환경·최근 멈춤 요약
        # (zip 을 안 붙여도 원드라이브·디스크·백신·멈춘 위치는 메일 본문으로 옴)
        body = (chr(13) + chr(10)).join([T("★ 꼭 첨부해 주세요: {0}").format(os.path.basename(path)),
                             T("이 zip 파일이 없으면 원인을 찾을 수 없습니다. 탐색기에 선택된 이 파일을 메일 창에 끌어다 놓아 주세요."),
                             "", T("어떤 문제가 있었나요? (무엇을 하다가, 어떻게 됐는지)"), "", "", "----",
                             f"4Dir {QE_VERSION} b{QE_BUILD} / {platform.platform()}"]
                            + list(getattr(self, "_report_short", None) or [])[:8])
        url = f"mailto:{SUPPORT_EMAIL}?subject={quote(subject)}&body={quote(body)}"
        ok = QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
        log.info("문제 보고 메일 창 열기 %s → %s", SUPPORT_EMAIL, ok)
        try:
            subprocess.Popen(["explorer.exe", "/select,", path])
        except OSError:
            log.exception("탐색기 열기 실패 %s", path)
        if not ok:
            QtWidgets.QApplication.clipboard().setText(SUPPORT_EMAIL)
            self.show_notice(T("메일 프로그램을 열지 못했습니다. 주소를 복사했습니다: {0} — 쓰시는 메일에서 zip 을 첨부해 보내 주세요  ✕").format(SUPPORT_EMAIL), sticky=True)

    def toggle_private(self):
        on = not SETTINGS["private_mode"]
        SETTINGS["private_mode"] = on
        log.info("기록 안 남기기 %s", "켬" if on else "끔")
        if on:
            n = clear_history()
            self.save_state()   # 0.9.118: 화면 설정은 남김 (폴더·탭만 뺀 상태로 다시 씀)
            set_file_log(False)
            n += clear_logs()
            self.show_notice(T("기록 안 남기기를 켰습니다 — 열었던 폴더·탭·자동 기록·로그 {0}개를 지웠습니다. 칸 배치·열 너비 같은 화면 설정은 그대로입니다  ✕").format(n), ms=9000)
        else:
            set_file_log(True)
            log.info("기록 안 남기기 끔 → 로그 파일 다시 씀")
            self.save_state()
            self.show_notice(T("기록 안 남기기를 껐습니다 — 다음부터 지난번 폴더·탭으로 다시 엽니다  ✕"), ms=6000)

    def open_fav(self, path):
        new_tab = bool(QtWidgets.QApplication.keyboardModifiers() & Qt.ControlModifier)
        log.info("즐겨찾기 열기 pane=%d %s new_tab=%s", self.pane().idx, path, new_tab)
        open_fav_entry(path, lambda p: self.pane().go(p, new_tab=new_tab), self.show_notice)   # 0.9.114 파일이면 연결 프로그램

    def restore_session(self, path):
        """자동 기록 복구 → 그 시점 창 구성을 새 창으로 (지금 창은 그대로)"""
        try:
            st = self.sessions.read(path)
        except Exception:
            log.exception("세션 읽기 실패 %s", path)
            self.show_notice(T("⚠ 기록을 읽을 수 없습니다  ✕"))
            return
        log.info("세션 복구 → 새 창 %s (레이아웃 %s)", path, st.get("layout"))
        w = Main(open_state=st, src=self)
        w.show()
        w.activateWindow()
        return w

    # ---------------------------------------------------------- 활성 칸
    def pane(self):
        return self.active_pane

    def _on_focus(self, old, new):
        w = new
        while w is not None and not isinstance(w, Pane):
            w = w.parentWidget()
        if w is not None and getattr(w, "is_preview_slot", False):   # 0.9.153 미리보기 칸 눌러도 고른 파일은 원래 칸 그대로
            return
        if w is not None and w is not self.active_pane and w.window() is self:
            self.prev_pane = self.active_pane   # F6 '다른 칸으로' 대상
            self.active_pane = w
            self._paint_active()
            self.sync_shared_side()   # v0.9.100 공용 탐색 창이 새 대상 칸 폴더까지 펼침
            if getattr(self, "preview", None) is not None:   # 미리보기 창: 다른 칸으로 옮기면 그 칸의 선택으로 (v0.9.58)
                self.preview.schedule(self)

    def _paint_active(self):
        for p in self.panes:
            on = p is self.active_pane
            if p.property("active") == on:
                continue
            p.setProperty("active", on)
            p.style().unpolish(p)
            p.style().polish(p)
            # 선택색(진하게/옅게)이 칸의 active 속성에 달려 있어 목록 보기도 다시 입힘
            for v in p.findChildren(QtWidgets.QAbstractItemView):
                v.style().unpolish(v)
                v.style().polish(v)
                v.viewport().update()

    def _focus_pane(self, i):
        if i >= len(self.panes):   # 0.9.184 아직 안 만든 칸 = 안 보이는 칸
            return
        p = self.panes[i]
        if p.isVisible() and p.view():
            p.view().view().setFocus()

    def _cycle_tab(self, d):
        b = self.pane().bar
        if b.count() > 1:
            b.setCurrentIndex((b.currentIndex() + d) % b.count())

    def open_check(self):
        import explorer_check
        if getattr(self, "_check_dlg", None) is None:
            self._check_dlg = explorer_check.make_dialog(self)
        self._check_dlg.show()
        self._check_dlg.raise_()
        log.info("탐색기 점검 창 열기")

    # ---------------------------------------------------------- 레이아웃·보기 옵션
    def _ensure_panes(self, n):
        """칸을 n 개까지 만듦 (배치에 칸이 늘 때). 저장된 탭이 있으면(self._later) 되살리고, 없으면 '내 PC' 탭 하나. 처음엔 숨김"""
        while len(self.panes) < n:
            i = len(self.panes)
            p = Pane(i)
            if SETTINGS["view_all"] and self.panes:   # 0.9.126 모든 칸 같은 보기 → 새 칸도
                p.base_mode = self.panes[0].base_mode
            p.changed.connect(self.save_timer.start)
            self.rows[_SLOT[i][0]].addWidget(p)
            p.hide()
            p.set_shown(False)
            self.panes.append(p)
            ps = self._later.pop(0) if self._later else None
            if ps is not None:
                self._restore_pane(p, dict(ps, mode=p.base_mode) if SETTINGS["view_all"] else ps)
                p.set_shown(False)
            elif getattr(self, "_init_done", False):
                p.add_tab(THIS_PC, activate=False)
                p.set_shown(False)
            log.info("칸 %d 만듦 (전체 %d)%s", i + 1, len(self.panes), f" — 저장된 탭 {p.bar.count()}개 되살림" if ps is not None else "")

    def set_layout(self, key, equalize=False):
        rows = layout_rows(key)
        if rows is None:
            key, rows = "4", LAYOUT_ROWS["4"]
        changed = key != self.layout_mode
        self.layout_mode = key
        cols = key in COL_LAYOUTS   # 열 단위 배치면 분할 방향을 바꿈 (v0.9.90)
        if (self.vert.orientation() == Qt.Horizontal) != cols:
            self.vert.setOrientation(Qt.Horizontal if cols else Qt.Vertical)
            for sp in self.rows:
                sp.setOrientation(Qt.Vertical if cols else Qt.Horizontal)
            log.info("칸 분할 방향 %s", "열(왼쪽·오른쪽)" if cols else "줄(위·아래)")
        self._ensure_panes(max(i for row in rows for i in row) + 1)
        used = {i for row in rows for i in row}
        # 쓰는 칸을 해당 줄 앞쪽 순서대로 옮김 (insertWidget = 이미 있으면 자리 이동)
        for r, row in enumerate(rows):
            for pos, i in enumerate(row):
                if self.rows[r].indexOf(self.panes[i]) != pos:
                    self.rows[r].insertWidget(pos, self.panes[i])
        for i, p in enumerate(self.panes):
            on = i in used
            p.setVisible(on)
            p.set_shown(on)
        for r, s in enumerate(self.rows):
            s.setVisible(r < len(rows))
        if equalize and changed:
            # 메뉴로 레이아웃을 바꾸면 보이는 칸을 같은 너비·높이로
            for r, row in enumerate(rows):
                sp = self.rows[r]
                total = max(self.vert.height() if cols else self.vert.width(), 300)
                sp.setSizes([total // len(row) if not sp.widget(j).isHidden() else 0 for j in range(sp.count())])
            h = max(self.vert.width() if cols else self.vert.height(), 300)
            ratio = LAYOUT_RATIO.get(key) or (1,) * len(rows)   # v0.9.92 위 작게·아래 작게
            self.vert.setSizes([h * ratio[r] // sum(ratio) if r < len(rows) else 0 for r in range(MAX_ROWS)])
        if key in self.layout_actions:
            self.layout_actions[key].setChecked(True)
        else:
            self.act_grid.setIcon(layout_icon(key, 40, 32))
            self.act_grid.setChecked(True)
        g = parse_grid(key)
        self.act_grid.setToolTip(T('레이아웃: 직접 지정 (지금 가로 {0} x 세로 {1})').format(g[0], g[1]) if g else T("레이아웃: 직접 지정 (가로 x 세로)…"))
        if getattr(self, "layout_btn", None) is not None:   # 도구줄 버튼 = 지금 배치 그림
            self.layout_btn.setIcon(layout_icon(key))
            self.layout_btn.setToolTip(T('레이아웃: 직접 지정 (지금 가로 {0} x 세로 {1})').format(g[0], g[1]) if g else
                                       T('레이아웃: {0}').format(dict(LAYOUTS).get(key, key)))
        if not self.active_pane.isVisible():
            self.active_pane = self.panes[0]
        self._paint_active()
        if getattr(self, "global_chips", None) is not None:   # 새로 보이는 칸에도 맨 위에서 고른 형식 (0.9.122)
            for p in self.panes:
                if not p.isHidden() and p.view() is not None:
                    self.global_chips.apply_to(p.view())
            QtCore.QTimer.singleShot(0, self.global_chips, self.global_chips.refresh_all)   # 0.9.137 빌드 4
        if SETTINGS["preview_pane"] and SETTINGS["preview_slot"] is not None and getattr(self, "preview", None) is not None:
            self.set_preview(True)   # 0.9.153: 미리보기 칸이 숨겨지면 오른쪽 칸/따로 창으로, 다시 보이면 그 칸으로
        log.info("레이아웃 %s", key)
        self.save_timer.start()

    def set_tab_max_rows(self, n):
        """탭 최대 줄 수 (0 = 자동) — 열린 모든 창·칸에 바로"""
        SETTINGS["tab_max_rows"] = int(n or 0)
        log.info("설정 tab_max_rows=%s", SETTINGS["tab_max_rows"])
        for w in WINDOWS:
            for p in w.all_panes():
                p.bar.set_max_rows(SETTINGS["tab_max_rows"])
                p._place_plus()

    def toggle_setting(self, key):
        """켜고 끄는 전역 설정 (v0.9.75 사용자 의견: 탭 하나면 탭줄 숨김 · 빈 곳 클릭 상위 폴더 · 메뉴줄 접어도 즐겨찾기 남김)"""
        SETTINGS[key] = not SETTINGS[key]
        log.info("설정 %s=%s", key, SETTINGS[key])
        if key == "folder_view_memory" and SETTINGS["folder_view_memory"]:   # 0.9.126 메뉴로 켜면 '모든 칸 같게'는 끔 (둘 중 하나)
            SETTINGS["view_all"] = False
        if key == "hide_single_tab":
            for p in self.all_panes():
                p.update_tabrow()
        elif key == "cap_keys_off":   # 0.9.173 빌드 1
            cap_hotkeys_register()
        elif key == "ctx_keep_helpers":   # 0.9.172 빌드 10
            menukeep.ENABLED[0] = bool(SETTINGS["ctx_keep_helpers"])
            if not SETTINGS["ctx_keep_helpers"] and menuhost.alive():
                menuhost.run(lambda _h: menukeep.release_all("설정 끔"), "도우미 놓기")
            elif SETTINGS["ctx_keep_helpers"]:   # 0.9.172 빌드 11: 다시 켜면 저장된 목록으로 바로 미리 붙잡기
                menu_keep_start("설정 켬")
        elif key == "content_search":   # 0.9.178 빌드 2: 열려 있는 설정 ▸ 검색의 윈도우 색인 줄들 보이기·숨기기 (켜면 그때 확인)
            for pn in list(WINIDX_PANELS):
                try:
                    if shiboken6.isValid(pn):
                        pn.winidx_sync("설정 바꿈")
                    else:
                        WINIDX_PANELS.remove(pn)
                except Exception:
                    log.debug("검색 쪽 윈도우 색인 줄 맞추기 실패", exc_info=True)
        elif key == "dim_inactive":   # 0.9.166 빌드 4 이슈 #26
            self.set_theme_mode(SETTINGS["theme_mode"])
        elif key == "list_full_names":   # 0.9.166 빌드 4 토론 #29: 목록 보기 칸 폭 다시 계산
            for p in self.all_panes():
                for v in p.views():
                    v.icons.doItemsLayout()
        elif key == "smooth_scroll":   # 0.9.152 빌드 3
            for p in self.all_panes():
                for v in p.views():
                    v.apply_scroll_mode()
        elif key == "tab_multirow":   # 0.9.123
            for p in self.all_panes():
                p.bar.set_multi(SETTINGS["tab_multirow"])
                p._place_plus()
        elif key == "folder_size":   # 바로 다시 읽어 크기 칸 채우기/비우기
            for p in self.all_panes():
                for v in p.views():
                    v.reload("folder_size")
        elif key == "show_pane_status":   # 0.9.180 이슈 #35
            for p in self.all_panes():
                p.stat.setVisible(bool(SETTINGS["show_pane_status"]))
        elif key in ("keep_favbar", "show_favbar"):
            for w in WINDOWS or [self]:
                w.set_chrome_collapsed(bool(SETTINGS["chrome_collapsed"]), save=False)
        elif key == "preview_dock":   # 0.9.147 (기능 검색에서 바꿈)
            if SETTINGS["preview_pane"]:
                self.set_preview(True)

    def toggle_opt(self, key):
        OPTS[key] = not OPTS[key]
        if OPTS[key] and key in ("date_groups", "type_groups"):   # 묶기는 둘 중 하나
            OPTS["type_groups" if key == "date_groups" else "date_groups"] = False
        thumbs.BADGES, thumbs.COVERS = OPTS["type_badges"], OPTS["folder_covers"]
        if key in ("type_badges", "folder_covers"):
            thumbs_service().clear()   # 딱지·표지는 미리보기에 그려 넣으므로 다시 만듦
        log.info("보기 옵션 %s=%s", key, OPTS[key])
        if key == "type_chips":   # 빌드 27 위쪽 단추 눌림 표시도 모든 창
            for w in list(WINDOWS) + ([self] if self not in WINDOWS else []):
                if getattr(w, "btn_chips", None) is not None:
                    w.btn_chips.setChecked(bool(OPTS["type_chips"]))
        if key in ("type_chips", "chips_global", "chip_counts"):   # 맨 위 형식 단추 줄 (0.9.122)
            for w in WINDOWS:
                if key != "chip_counts":
                    w.chip_sel = set()
                QtCore.QTimer.singleShot(0, w.global_chips, lambda w=w: w.global_chips.refresh_all(force=True))   # 0.9.137 빌드 4
        if key == "svn_status":   # 즐겨찾기 바 SVN 표시도 같이 켜고 끔
            for w in WINDOWS:
                w.favbar._svn_timer.start()
        for p in self.all_panes():
            for v in p.views():
                if key == "show_hidden":
                    if v.active:
                        v.reload("hidden")
                    else:
                        v.keep_sel = None
                        v.model_.path = ""  # 다시 보일 때 새로 읽음
                elif key in ("date_folders_first", "date_groups", "type_groups"):
                    v.model_.sort(v.model_.sort_col, v.model_.sort_order)   # 다시 정렬 (묶기도 여기서)
                elif key in ("type_chips", "chips_global", "chip_counts"):
                    if key != "chip_counts" and getattr(v.model_, "ext_filter", None):
                        v.set_ext_filter(set())   # 방식이 바뀌면 거르기는 풂
                    if v is p.view():
                        p.chips.refresh(v, force=True)
                elif key in ("type_badges", "folder_covers"):
                    v.view().viewport().update()
                elif key == "svn_status":
                    v.refresh_svn() if v.active else setattr(v.model_, "svn", {})
                elif key == "thumbnails":
                    v.set_mode(v.mode)
                    v.view().viewport().update()
                elif key == "vcs_overlay":
                    v.model_.ovl_on = bool(OPTS["vcs_overlay"] and v.path and v.path != THIS_PC and not is_search(v.path)
                                           and svnstat.wc_root(v.path) is None)
                    v.model_.layoutChanged.emit()
                    v.view().viewport().update()
                else:
                    v.model_.layoutChanged.emit()
                    v.view().viewport().update()
        self.save_timer.start()

    # ---------------------------------------------------------- 상태 저장/복원
    def collect_state(self):
        return {
            "version": QE_VERSION,
            "saved": time.strftime("%Y-%m-%d %H:%M:%S"),
            "layout": self.layout_mode,
            "geometry": bytes(self.saveGeometry().toHex()).decode(),
            # [세로 분할, 줄1, 줄2, ...] — 줄 안 순서는 레이아웃이 정함(보이는 칸이 앞)
            "splitters": [self.vert.sizes()] + [s.sizes() for s in self.rows],
            "opts": dict(OPTS),
            # 독립 창 칸이 활성이면 저장은 메인 칸 기준 (직전 메인 칸, 없으면 1번)
            "active": self.panes.index(self.active_pane if self.active_pane in self.panes else
                                       self.prev_pane if self.prev_pane in self.panes else self.panes[0]),
            "panes": [p.state() for p in self.panes] + self._later,   # 0.9.184: 아직 안 만든 칸의 탭도 잃지 않게
        }

    def save_state(self, st=None):
        if st is None and SESSION_END["on"]:
            return   # 윈도우 종료 중: 창 전부 묶음을 이미 저장함 → 남은 창의 자동 저장이 덮어쓰지 않게
        private = SETTINGS["private_mode"]
        st = st or self.collect_state()
        if private:   # 0.9.118 (Ben 11/7 '설정이 전부 기본값으로 돌아감'): 화면 설정(칸 배치·열 너비·보기·창 위치)은 저장, 열었던 폴더·탭만 뺌
            st = strip_history(st)
        try:
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
            os.replace(tmp, STATE_FILE)
            log.debug("상태 저장%s", " (기록 뺌)" if private else "")
            if not private:
                self.sessions.snapshot(st)
        except Exception:
            log.exception("상태 저장 실패")

    def load_state(self):
        st = {}
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, encoding="utf-8") as f:
                    st = json.load(f)
                log.info("상태 불러옴 %s (저장 %s)", STATE_FILE, st.get("saved"))
            except Exception:
                log.exception("상태 파일 깨짐 → 최근 세션에서 복원 시도")
                snaps = self.sessions.list()
                if snaps:
                    try:
                        st = self.sessions.read(snaps[0][1])
                    except Exception:
                        st = {}
        if SETTINGS["private_mode"] and st:   # 화면 설정만 쓰고 폴더·탭은 처음 폴더로
            st = strip_history(st)
            log.info("기록 안 남기기 켜짐 → 화면 설정만 불러옴 (폴더·탭은 처음 폴더)")
        self.pending_windows = list(st.get("windows") or [])   # 지난번 함께 열려 있던 창들 → main() 이 엶
        self.apply_state(st, geometry=True)
        return st.get("saved", "")[11:]

    def show_notice(self, text, sticky=None, ms=5000, action=None, action2=None):
        """알림 줄. 보통 알림은 5초 뒤 저절로 닫힘, ⚠ 경고는 눌러서 닫을 때까지 남음.
        action=(버튼 글자, 함수) 이면 알림 오른쪽에 버튼 (누르면 알림 닫고 함수 실행). action2 = 그 옆 보조 버튼 (v0.9.63)"""
        text = text.rstrip()
        if text.endswith("✕"):   # 글 끝의 ✕ 대신 오른쪽 닫기 단추 (v0.9.96)
            text = text[:-1].rstrip()
        self.notice.setText(text)
        self.notice.setToolTip(text)   # 떠 있는 상자가 좁아 글이 잘려도 다 보이게
        self.notice.setVisible(True)
        self.notice_close.setVisible(True)
        self._notice_fn = action[1] if action else None
        self.notice_act.setText(action[0] if action else "")
        self.notice_act.setVisible(bool(action))
        self._notice_fn2 = action2[1] if action2 else None
        self.notice_act2.setText(action2[0] if action2 else "")
        self.notice_act2.setVisible(bool(action2))
        if hasattr(self, "notice_box"):   # 창을 만드는 중(상자 전)에 온 알림은 상자가 생길 때 보임
            self.notice_box.setVisible(True)
            self.notice_box.place()
        log.info("알림 (%s) %s", NoticeBox.mode(), text[:120])
        if not hasattr(self, "notice_timer"):
            self.notice_timer = QtCore.QTimer(self)
            self.notice_timer.setSingleShot(True)
            self.notice_timer.timeout.connect(self.hide_notice)
        if sticky is None:
            sticky = text.lstrip().startswith("⚠")
        if sticky:
            self.notice_timer.stop()
        else:
            self.notice_timer.start(ms)

    def hide_notice(self):
        if hasattr(self, "notice_box"):
            self.notice_box.setVisible(False)
        self.notice.setVisible(False)
        self.notice_act.setVisible(False)
        self.notice_act2.setVisible(False)
        self.notice_close.setVisible(False)

    def _notice_act_clicked(self):
        fn = self._notice_fn
        self.hide_notice()
        if fn:
            log.info("알림 버튼 누름: %s", self.notice_act.text())
            fn()

    def _notice_act2_clicked(self):
        fn = self._notice_fn2
        self.hide_notice()
        if fn:
            log.info("알림 보조 버튼 누름: %s", self.notice_act2.text())
            fn()

    def _restore_pane(self, p, ps):
        """저장된 칸 상태(ps)를 칸 p 에 되살림 (0.9.184 apply_state 에서 떼어 냄 — 나중에 만드는 칸도 같이 씀)"""
        p.close_all()
        p.mode = ps.get("mode", "details") if ps.get("mode") in MODE_PX else "details"
        tabs = ps.get("tabs") or [THIS_PC]
        vstates = ps.get("views") or []
        for k, t in enumerate(tabs):
            if t != THIS_PC and not is_home(t) and not os.path.isdir(t):   # 0.9.134 빌드 5: 홈도 그대로 (빌드 4 Win+E 새 창이 여기서 내 PC 로 바뀜 — 로그 실측)
                log.info("저장된 탭 경로 없음 → 내 PC: %s", t)
                t = THIS_PC
            pg = p.add_tab(t, activate=False)
            if pg is not None and k < len(vstates):
                pg.apply_view_state(vstates[k])
        cur = min(max(ps.get("current", 0), 0), p.bar.count() - 1)
        p.bar.setCurrentIndex(cur)
        p._on_tab_changed(cur)
        if ps.get("body"):
            p.body.setSizes(ps["body"])
            if ps["body"][0] >= 60:
                p._side_w = ps["body"][0]   # 이슈 #5: 공용 모드라 숨긴 채 시작해도 칸별 폭 기억
        p.set_sidebar(bool(ps.get("sidebar", False)), save=False)

    def apply_state(self, st, geometry=True):
        o = st.get("opts") or {}
        OPTS["show_hidden"] = bool(o.get("show_hidden", st.get("show_hidden", False)))
        OPTS["show_ext"] = bool(o.get("show_ext", True))
        OPTS["checkboxes"] = bool(o.get("checkboxes", False))
        OPTS["date_folders_first"] = bool(o.get("date_folders_first", False))
        OPTS["date_groups"] = bool(o.get("date_groups", False))
        OPTS["type_groups"] = bool(o.get("type_groups", False)) and not OPTS["date_groups"]
        for k in ("type_chips", "type_badges", "folder_covers", "chips_global"):
            OPTS[k] = bool(o.get(k, True))
        OPTS["chip_counts"] = bool(o.get("chip_counts", False))
        thumbs.BADGES, thumbs.COVERS = OPTS["type_badges"], OPTS["folder_covers"]
        if getattr(self, "btn_chips", None) is not None:   # 빌드 27 저장된 켬/끔을 위쪽 단추에도
            self.btn_chips.setChecked(OPTS["type_chips"])
        OPTS["svn_status"] = bool(o.get("svn_status", True))
        OPTS["thumbnails"] = bool(o.get("thumbnails", True))
        OPTS["vcs_overlay"] = bool(o.get("vcs_overlay", True))
        panes = st.get("panes") or []
        lr = layout_rows(st.get("layout", "4")) or LAYOUT_ROWS["4"]
        self._later = []
        self._ensure_panes(max(i for row in lr for i in row) + 1)   # 0.9.184: 보이는 칸까지만 (창을 열 때마다 안 쓰는 칸 4~5개를 만들던 것)
        for i, p in enumerate(self.panes):
            self._restore_pane(p, panes[i] if i < len(panes) else {})
        self._later = [dict(x) for x in panes[len(self.panes):]]
        if geometry and st.get("geometry"):
            self.restoreGeometry(QtCore.QByteArray.fromHex(st["geometry"].encode()))
        self.set_layout(st.get("layout", "4"))
        sp = st.get("splitters")
        if sp and len(sp) >= 3:   # 예전(v0.6.4 이전) = [세로, 위 줄, 아래 줄], 지금 = [세로, 줄1..줄4]
            vs = list(sp[0]) + [0] * (MAX_ROWS - len(sp[0]))
            self.vert.setSizes(vs[:MAX_ROWS])
            for s, sizes in zip(self.rows, sp[1:]):
                if sizes:
                    s.setSizes(sizes)
        a = st.get("active", 0)
        if 0 <= a < len(self.panes) and self.panes[a].isVisible():
            self.active_pane = self.panes[a]
        self._paint_active()
        if SETTINGS["side_shared"]:
            self.sync_shared_side()   # 이슈 #6: 불러온 뒤 공용 탐색 창 선택도 활성 칸 폴더로

    # 끌고 온 탭: 커서 모양만 '놓을 수 있음'으로. 실제 옮기기는 끌기를 시작한 칸이 놓은 위치로 처리 (Pane.finish_tab_drop)
    def dragEnterEvent(self, ev):
        if ev.mimeData().hasFormat(TAB_MIME):
            ev.acceptProposedAction()
        else:
            super().dragEnterEvent(ev)

    def dragMoveEvent(self, ev):
        if ev.mimeData().hasFormat(TAB_MIME):
            ev.acceptProposedAction()
        else:
            super().dragMoveEvent(ev)

    def dropEvent(self, ev):
        if ev.mimeData().hasFormat(TAB_MIME):
            ev.acceptProposedAction()
        else:
            super().dropEvent(ev)

    def showEvent(self, ev):
        super().showEvent(ev)
        if not getattr(self, "_relaunch_set", False):   # 작업표시줄 고정 → 4Dir 실행기로 (창마다 한 번)
            self._relaunch_set = True
            set_taskbar_relaunch(self)
        olehook.install(int(self.winId()))   # v0.9.78: 창이 다시 만들어지면(항상 위 등) 새 창에 다시 끼움
        sys_watch_register(self)   # 0.9.181 빌드 1: 잠금·화면 켜짐/꺼짐 신호 (새 창 핸들마다 한 번)
        if getattr(self, "_shared_w_pending", False):   # 이슈 #4: 처음 보일 때 공용 탐색 창 폭 복원
            self._shared_w_pending = False
            QtCore.QTimer.singleShot(0, lambda: SETTINGS["side_shared"] and self.shared_host.isVisible() and self._apply_shared_w())

    def closeEvent(self, ev):
        last = not [w for w in WINDOWS if w is not self]
        # 0.9.162 빌드 5 토론 #21: 사용자가 닫기 단추·Alt+F4·작업표시줄로 마지막 창을 닫을 때만 묻기
        #   (spontaneous = 윈도우에서 온 닫기. 4Dir 가 스스로 닫는 다시 시작·모든 창 닫기는 아님, 윈도우 종료 중·swap_live 표시(wParam)도 안 물음)
        if (last and ev.spontaneous() and SETTINGS["close_confirm"] and not SESSION_END["on"]
                and not getattr(self, "_close_no_ask", False)):
            ans = QtWidgets.QMessageBox.question(self, T("4Dir 닫기"), T("4Dir 를 닫을까요?"))
            log.info("닫기 확인 → %s", "닫음" if ans == QtWidgets.QMessageBox.Yes else "취소")
            if ans != QtWidgets.QMessageBox.Yes:
                ev.ignore()
                return
        self._close_no_ask = False
        # 0.9.137 빌드 3: 새 창이 이 자리에 (탐색기처럼 마지막에 닫은 창)
        # 0.9.156 빌드 3 (사용자 11/27 'Win+E 새 창 위치가 자꾸 초기화'): 메인 창(처음 뜬 창)을 닫을 때는 안 덮어씀 — 업데이트·하루 끝에 메인 창이 닫히면
        #   메인 창 자리가 기억돼 다음 Win+E 창이 메인 창 옆(+32)에 떴음(로그 11/27 14:25). 메인 창 자리는 세션 저장이 따로 복원
        if not self.isMinimized() and not SESSION_END["on"] and getattr(self, "_is_new_win", False):
            g = self.normalGeometry() if self.isMaximized() else self.geometry()
            if g.width() > 0 and g.height() > 0:
                SETTINGS["last_win_geo"] = [g.x(), g.y(), g.width(), g.height(), bool(self.isMaximized())]
                log.info("닫은 창 자리 기억 %s", SETTINGS["last_win_geo"])
        elif not getattr(self, "_is_new_win", False):
            log.info("메인 창 닫음 — 새 창 자리는 그대로 %s", SETTINGS["last_win_geo"])
        if MEMOS is not None:   # v0.9.108 메모는 닫을 때 바로 저장 (0.6초 기다리지 않음)
            MEMOS.save_now()
        if last:   # 빌드 20: 압축에서 꺼낸 임시 폴더 정리 (이 프로그램 것만)
            try:
                archives.cleanup()
            except Exception:
                log.exception("압축 임시 폴더 정리 실패")
        if MEMO_WIN is not None:
            MEMO_WIN.save_geo()
            if last:   # 마지막 4Dir 창을 닫으면 메모 창도 닫음 (켜 둔 상태는 기억 → 다음에 다시 열림)
                MEMO_WIN.hide()
        if last and CALC_WIN is not None:   # 0.9.111 계산기도 같이 닫음 (위치 기억)
            CALC_WIN.save_geo()
            CALC_WIN.close()
        if PREVIEW_WIN is not None:   # 빌드 18 미리보기 따로 창도 같게
            PREVIEW_WIN.save_geo()
            pane = PREVIEW_WIN.pane
            if pane.parent() is self.prev_host:   # 0.9.147 붙인 칸은 창과 같이 지워지지 않게 먼저 빼 둠
                pane._stop_movie()
                PREVIEW_WIN.layout().addWidget(pane)
            if last:
                pane._stop_movie()
                PREVIEW_WIN.hide()
            elif pane.main is self:
                other = next(w for w in WINDOWS if w is not self)
                pane.main = other
                if SETTINGS["preview_pane"] and SETTINGS["preview_dock"]:
                    QtCore.QTimer.singleShot(0, other._dock_preview)
        st = self.collect_state()
        now = time.time()
        if SESSION_END["on"]:
            pass   # 윈도우 종료 중: 열린 창 전부를 on_session_end 가 이미 한 묶음으로 저장함 (덮어쓰지 않음)
        elif not last:
            CLOSED.append((now, self.order, st))
            del CLOSED[:-10]
            self.save_state(st)   # 하나씩 닫으면 마지막에 닫은 창이 다음 실행 때 복원됨
        else:
            # 여러 창이 한꺼번에(2초 안) 닫힘(프로그램 교체·윈도우 종료·'모든 창 닫기') → 먼저 연 창(원래 메인) 기준
            cand = sorted([c for c in CLOSED if now - c[0] < 2.0] + [(now, self.order, st)], key=lambda c: c[1])
            st = dict(cand[0][2])   # 먼저 연 창 = 메인
            if len(cand) > 1:
                # 한꺼번에 닫힘(업데이트·윈도우 종료·모든 창 닫기) → 나머지 창도 다음에 같이 다시 엶 (10/5 사용자 요청)
                st["windows"] = [c[2] for c in cand[1:]]
                log.info("한꺼번에 닫힘(%d개) → 먼저 연 창(%d번)이 메인, 나머지 %d개도 다음에 같이 엶",
                         len(cand), cand[0][1], len(cand) - 1)
            self.save_state(st)
        if not SESSION_END["on"]:
            self.sessions.snapshot(st, force=True)
            if last:
                runonce_set(False)   # 사용자가 직접 끔 → 다음 로그인 때 다시 열지 않음 (종료가 취소됐던 흔적 정리)
        for p in self.panes:
            for v in p.views():
                v.set_active(False)
        self.mon_timer.stop()
        if self.mon:
            self.mon.close()
        for p in self.panes:
            for v in p.views():
                v.cancel_jobs()
        if self.favbar.rebuild in FAV.listeners:
            FAV.listeners.remove(self.favbar.rebuild)
        if self in WINDOWS:
            WINDOWS.remove(self)
        if int(self.winId()) in (HOTKEY["hwnd"], CAP_REG["hwnd"]):   # 어디서나 단축키를 받던 창 → 남은 창으로 옮김 (마지막 창이면 해제)
            hotkey_register()
        if last:   # 마지막 창 → 프로그램 전체 정리 (색인·SVN 감시)
            for tw in QtWidgets.QApplication.topLevelWidgets():   # 이름 일괄 변경·사용법 창도 같이 (남은 프로세스 없게)
                if tw.__class__.__name__ in ("BatchRename", "GuideWindow", "FavOrganizer", "OverlayOrder") and tw.isVisible():
                    tw.close()
            global SEARCH
            mem_report("종료")   # 0.9.158 빌드 4
            if SEARCH:
                SEARCH.stop(keep=True)   # 0.9.158 변경분 저장 → 다음에 켤 때 다시 훑지 않음
                SEARCH = None   # 같은 프로그램에서 창을 다시 만들면 새로 시작
            svnstat.stop_all()
            log.info("종료 (마지막 창)")
        else:
            log.info("창 닫기 (남은 창 %d개)", len(WINDOWS))
        super().closeEvent(ev)

    def _item_under(self, gpos):
        """0.9.163 빌드 9: 화면 좌표 gpos 아래가 이 창의 목록·탐색 창 항목(끌 수 있는 것)인가 — 빈 곳·단추·탭은 아님"""
        w = self.childAt(self.mapFromGlobal(gpos))   # 이 창 안에서만 (WM_MOUSEACTIVATE 는 커서 아래 창에만 옴)
        while w is not None and not isinstance(w, QtWidgets.QAbstractItemView):
            w = w.parentWidget()
        if w is None or w.window() is not self:
            return False
        idx = w.indexAt(w.viewport().mapFromGlobal(gpos))
        return idx.isValid() and bool(idx.flags() & Qt.ItemIsDragEnabled)

    # ---------------------------------------------------------- 우클릭 메뉴의 하위메뉴(새로 만들기·보내기·연결 프로그램) 채우기
    def nativeEvent(self, et, message):
        try:
            m = ctypes.wintypes.MSG.from_address(int(message)).message
            if m == 0x0021:      # WM_MOUSEACTIVATE — 0.9.163 빌드 9 탐색기처럼: 뒤에 있는 창의 항목을 누르면 앞으로 안 올림(뗄 때 올림)
                lp = ctypes.wintypes.MSG.from_address(int(message)).lParam
                if (lp & 0xFFFF) == 1 and (lp >> 16) & 0xFFFF == 0x0201 and not self.isActiveWindow() and self._item_under(QtGui.QCursor.pos()):
                    DEFER_ACT["win"] = self   # HTCLIENT + WM_LBUTTONDOWN
                    log.info("뒤 창 항목 누름 → 앞으로 안 올림(끌어 놓기용, 끌지 않고 떼면 올림)")
                    return True, 3   # MA_NOACTIVATE
                DEFER_ACT["win"] = None
            elif m in SYS_MSGS:   # 0.9.181 빌드 1: 절전·잠금·화면 켜짐/꺼짐·설정·해상도·테마 → 기록만 (멈춤 원인 확정용)
                sys_event(ctypes.wintypes.MSG.from_address(int(message)))
            elif m == 0x0011:      # WM_QUERYENDSESSION — 윈도우 종료·재부팅·로그오프 (Qt commitDataRequest 와 함께, 먼저 오는 쪽)
                on_session_end()
            elif m == 0x0010 and ctypes.wintypes.MSG.from_address(int(message)).wParam == 0x4D44:   # WM_CLOSE + '4D' 표시 = 개발용 교체(swap_live) → 닫기 확인 안 물음
                self._close_no_ask = True
            elif m == 0x0016 and not ctypes.wintypes.MSG.from_address(int(message)).wParam:   # WM_ENDSESSION(FALSE) = 취소됨
                on_session_end_cancelled()
            elif m == WM_HOTKEY and ctypes.wintypes.MSG.from_address(int(message)).wParam == HOTKEY["id"]:
                QtCore.QTimer.singleShot(0, on_hotkey)
                return True, 0
            elif m == WM_HOTKEY and ctypes.wintypes.MSG.from_address(int(message)).wParam in CAP_IDS.values():   # 0.9.173 빌드 1 화면 캡처
                wp = ctypes.wintypes.MSG.from_address(int(message)).wParam
                act = next(a for a, i in CAP_IDS.items() if i == wp)
                QtCore.QTimer.singleShot(0, lambda a=act: capture_action(a))
                return True, 0
            elif m == 0x0219:    # WM_DEVICECHANGE — USB·외장 드라이브 꽂기/빼기 (v0.9.95, 사용자 의견 '내 PC에 외장 드라이브 안 보임')
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.wParam in (0x8000, 0x8004) and msg.lParam and ctypes.c_uint32.from_address(msg.lParam + 4).value == 2:   # 도착/제거 완료, 볼륨
                    mask = ctypes.c_uint32.from_address(msg.lParam + 12).value
                    log.info("드라이브 %s %s", "꽂음" if msg.wParam == 0x8000 else "뺌",
                             "".join(chr(65 + i) for i in range(26) if mask >> i & 1))
                    self._drive_timer.start(600 if msg.wParam == 0x8000 else 0)   # 뺌은 바로 (11/5 사용자 '느리다'), 꽂음은 0.6초 묶음
                elif msg.wParam == 0x0007:   # DBT_DEVNODES_CHANGED — 휴대폰처럼 드라이브 글자 없는 장치는 볼륨 신호가 안 옴 (빌드 5)
                    self._devnode_check()
                elif msg.wParam in (0x8001, 0x8003, 0x8004) and msg.lParam and ctypes.c_uint32.from_address(msg.lParam + 4).value == 6:
                    # DBT_DEVTYP_HANDLE: 꺼내도 되나(8001) / 꺼내기 취소(8003) / 빠짐(8004) — 우리가 등록한 드라이브 핸들
                    h = ctypes.c_void_p.from_address(msg.lParam + 16).value
                    d = next((k for k, v in self._dev_notes.items() if v[0] == h), None)
                    if d:
                        if msg.wParam == 0x8001:
                            release_drive(d)
                        elif msg.wParam == 0x8003:
                            rewatch_drive(d)
                        else:
                            self._drop_note(d)
                        return True, 1
        except Exception:
            log.exception("종료 알림 처리 실패")
        if shellops.ShellMenu.current is not None:
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message in shellops.MENU_MSGS:
                    handled, res = shellops.ShellMenu.forward(msg.message, msg.wParam, msg.lParam)
                    if handled and msg.message != shellops.WM_INITMENUPOPUP:
                        return True, res
            except Exception:
                log.exception("메뉴 메시지 전달 실패")
        return super().nativeEvent(et, message)


# ---------------------------------------------------------------- 어디서나 단축키 (v0.9.68, 10/29 사용자: Everything 처럼 키 하나로 불러 검색)
HOTKEY = {"hwnd": 0, "id": 0x4D31, "key": ""}
WM_HOTKEY = 0x0312
_HK_MODS = {Qt.ControlModifier: 0x2, Qt.AltModifier: 0x1, Qt.ShiftModifier: 0x4, Qt.MetaModifier: 0x8}


def _hotkey_vk(seq):
    """'Ctrl+Alt+F' → (MOD_*, VK). 글자·숫자·F1~F24·Space 만 (그 밖은 None)"""
    ks = QtGui.QKeySequence(seq)
    if ks.isEmpty():
        return None
    kc = ks[0]
    key, mods = kc.key(), kc.keyboardModifiers()
    m = 0
    for q, w_ in _HK_MODS.items():
        if mods & q:
            m |= w_
    k = int(key.value if hasattr(key, "value") else key)
    if Qt.Key_A.value <= k <= Qt.Key_Z.value or Qt.Key_0.value <= k <= Qt.Key_9.value:
        vk = k
    elif Qt.Key_F1.value <= k <= Qt.Key_F24.value:
        vk = 0x70 + (k - Qt.Key_F1.value)
    elif k == Qt.Key_Space.value:
        vk = 0x20
    elif k == Qt.Key_Print.value:   # 0.9.173 빌드 1 화면 캡처 (PrintScreen)
        vk = 0x2C
    else:
        return None
    return (m, vk) if m or vk == 0x2C else None   # 조합키 없는 전역 단축키는 다른 프로그램 입력을 가로채므로 안 받음 (PrtSc 만 예외 — 12/8 캡처 기본키)


def hotkey_register():
    """보이는 첫 창에 전역 단축키 등록 (창이 닫히거나 키를 바꾸면 다시). 실패(다른 프로그램이 이미 씀)는 기록만"""
    u = ctypes.windll.user32
    cap_hotkeys_register()   # 0.9.173 빌드 1 화면 캡처 키 (같은 창에)
    if HOTKEY["hwnd"]:
        u.UnregisterHotKey(ctypes.c_void_p(HOTKEY["hwnd"]), HOTKEY["id"])
        HOTKEY["hwnd"] = 0
    keys = keymap.current(SETTINGS["keys"]).get("global_hotkey") or []
    w = next((x for x in WINDOWS if x.isVisible()), None)
    if not keys or w is None:
        HOTKEY["key"] = ""
        log.info("어디서나 단축키 없음 (키 %s, 창 %s)", keys, bool(w))
        return False
    mv = _hotkey_vk(keys[0])
    if mv is None:
        log.warning("어디서나 단축키 %s 는 쓸 수 없는 조합 (Ctrl/Alt/Shift/Win + 글자·숫자·F키·Space)", keys[0])
        return False
    hwnd = int(w.winId())
    ok = bool(u.RegisterHotKey(ctypes.c_void_p(hwnd), HOTKEY["id"], mv[0] | 0x4000, mv[1]))   # 0x4000 = MOD_NOREPEAT
    if ok:
        HOTKEY.update(hwnd=hwnd, key=keys[0])
    log.info("어디서나 단축키 %s 등록 %s%s", keys[0], "성공" if ok else "실패",
             "" if ok else f" (다른 프로그램이 이미 쓰는 중, 오류 {ctypes.GetLastError()})")
    return ok


CAP_IDS = {"cap_region": 0x4D32, "cap_scroll": 0x4D33, "cap_last": 0x4D34, "cap_color": 0x4D35, "cap_pin": 0x4D36}
CAP_REG = {"hwnd": 0, "ok": {}}


def cap_hotkeys_register():
    """0.9.173 빌드 1 화면 캡처 단축키 (어디서나) — 설정 '캡처 단축키 잠시 끄기' 면 안 함. 실패(다른 프로그램이 씀)는 기록"""
    u = ctypes.windll.user32
    if CAP_REG["hwnd"]:
        for i in CAP_IDS.values():
            u.UnregisterHotKey(ctypes.c_void_p(CAP_REG["hwnd"]), i)
        CAP_REG.update(hwnd=0, ok={})
    w = next((x for x in WINDOWS if x.isVisible()), None)
    if w is None or SETTINGS["cap_keys_off"]:
        log.info("캡처 단축키 없음 (창 %s · 잠시 끄기 %s)", bool(w), SETTINGS["cap_keys_off"])
        return {}
    km = keymap.current(SETTINGS["keys"])
    hwnd = int(w.winId())
    ok = {}
    for act, i in CAP_IDS.items():
        keys = km.get(act) or []
        if not keys:
            continue
        mv = _hotkey_vk(keys[0])
        if mv is None:
            log.warning("캡처 단축키 %s=%s 는 쓸 수 없는 조합", act, keys[0])
            continue
        r = bool(u.RegisterHotKey(ctypes.c_void_p(hwnd), i, mv[0] | 0x4000, mv[1]))
        ok[act] = (keys[0], r, 0 if r else ctypes.GetLastError())
    CAP_REG.update(hwnd=hwnd, ok=ok)
    log.info("캡처 단축키 등록 %s", {a: (k, "성공" if r else f"실패 {e} (다른 프로그램이 쓰는 중)") for a, (k, r, e) in ok.items()})
    return ok


def shots_folder():
    """윈도우 스크린샷 폴더 (사진\\스크린샷 — 윈도우 PrtSc 자동 저장과 같은 곳). 윈도우10 처럼 없으면 만듦 (0.9.173 빌드 9)"""
    path = ""
    try:
        import uuid
        g = uuid.UUID("{b7bede81-df94-4682-a7d8-57a52620b86f}")   # FOLDERID_Screenshots
        guid = (ctypes.c_byte * 16).from_buffer_copy(g.bytes_le)
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0x8000, None, ctypes.byref(out)) == 0:   # KF_FLAG_CREATE
            path = out.value or ""
            ctypes.windll.ole32.CoTaskMemFree(out)
    except Exception:
        log.exception("스크린샷 폴더 찾기 실패")
    if not path:
        pics = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.PicturesLocation) or os.path.expanduser("~")
        path = os.path.join(pics, "Screenshots")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        log.exception("스크린샷 폴더 만들기 실패 %s", path)
    return path


def capture_folder():
    """찍은 그림 저장 폴더 = 윈도우 스크린샷 폴더 · 설정 cap_to_pane 이면 마지막에 쓴 창의 지금 칸 폴더 (진짜 폴더가 아니면 스크린샷 폴더)"""
    w = next((x for x in WINDOWS if x.isActiveWindow()), None) or (WINDOWS[-1] if WINDOWS else None)
    if not SETTINGS["cap_to_pane"]:   # 0.9.173 빌드 9 사용자: 작업 폴더에 막 저장하면 '이게 왜 여깄지' → 기본은 스크린샷 폴더
        return shots_folder(), w
    v = w.pane().view() if w is not None and w.pane() is not None else None
    path = getattr(v, "path", "") or ""
    if path and os.path.isdir(path):
        return path, w
    path, pics = path, shots_folder()
    log.info("캡처 저장: 지금 칸 %r 이 폴더가 아님 → %s", path, pics)
    return pics, w


def capture_deliver(img, kind):
    """찍은 그림 → 열린 폴더에 PNG 저장 · 클립보드 · 그리기 창 (설정대로)"""
    t0 = time.perf_counter()
    folder, w = capture_folder()
    pre = (SETTINGS["cap_prefix"] or "").strip() or T("캡처")
    pre = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in pre)
    base = f"{pre}_{time.strftime('%Y%m%d_%H%M%S')}"
    path = os.path.join(folder, base + ".png")
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base}_{n}.png")
        n += 1
    ok = img.save(path, "PNG")
    if not ok:   # 읽기 전용 폴더 등 → 사진 폴더에 다시
        pics = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.PicturesLocation) or os.path.expanduser("~")
        log.warning("캡처 저장 실패 %s → 사진 폴더 %s 에 다시", path, pics)
        folder = pics
        path = os.path.join(pics, os.path.basename(path))
        ok = img.save(path, "PNG")
    if SETTINGS["cap_copy"]:   # 0.9.178 빌드 2: 붙여넣기 빠르게 — 미리 만든 두 형식만 (방금 저장한 PNG 그대로)
        png = None
        if ok:
            try:
                with open(path, "rb") as f:
                    png = f.read()
            except OSError:
                pass
        imgedit.set_clipboard_image(img, png)
    if SETTINGS["cap_sound"]:
        try:
            import winsound
            winsound.MessageBeep(0x40)
        except Exception:
            pass
    log.info("캡처 %s → %s %s %dx%d · 클립보드 %s · 그리기 창 %s (%.0fms)", kind, path, "저장" if ok else "저장 실패", img.width(), img.height(),
             SETTINGS["cap_copy"], SETTINGS["cap_edit"], (time.perf_counter() - t0) * 1000)
    if not ok:
        if w is not None:
            w.show_notice(T("캡처를 저장하지 못했습니다: {0}").format(path))
        return None
    for ww in WINDOWS:
        for p in ww.panes:
            for v in p.views():
                if v.path and os.path.normcase(v.path) == os.path.normcase(folder):
                    v.pending_select = os.path.basename(path)
                    v.reload("capture")
    if SETTINGS["cap_edit"]:
        open_img_edit(path, w)
    elif w is not None:
        w.show_notice(T("캡처 저장: {0}").format(os.path.basename(path)), ms=3000)
    return path


def _snip_pids():
    """떠 있는 윈도우 캡처 도구(SnippingTool.exe) pid 목록"""
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SnippingTool.exe", "/FO", "CSV", "/NH"], capture_output=True,
                       creationflags=0x08000000)
    out = r.stdout.decode("mbcs", "replace")
    return [int(x.split('","')[1]) for x in out.splitlines() if x.lower().startswith('"snippingtool.exe"')]


def snip_fix(parent=None):
    """0.9.178 빌드 1: 윈도우 캡처(Win+Shift+S·PrtSc) 먹통 고치기 — 창 없이 쌓인 SnippingTool 을 모두 끔 (예전 캡처복구 SnipFix 0.1.0 과 같은 동작, 9/22·12/11 실측: 끄면 바로 돌아옴)"""
    t0 = time.perf_counter()
    before = _snip_pids()
    log.info("윈도우 캡처 고치기: SnippingTool %d개 %s", len(before), before)
    if before:
        r = subprocess.run(["taskkill", "/F", "/IM", "SnippingTool.exe"], capture_output=True, creationflags=0x08000000)
        log.info("윈도우 캡처 고치기: taskkill rc=%s", r.returncode)
        time.sleep(1.0)
    after = _snip_pids()
    log.info("윈도우 캡처 고치기: 남은 것 %d개 %s (%.0fms)", len(after), after, (time.perf_counter() - t0) * 1000)
    if not before:
        msg = T("남아 있는 윈도우 캡처 도구가 없습니다.") + "\n" + T("Win+Shift+S 가 안 되면 다른 원인입니다.")
    elif not after:
        msg = T("윈도우 캡처 도구 {0}개를 정리했습니다.").format(len(before)) + "\n" + T("이제 Win+Shift+S 를 눌러 보세요.")
    else:
        msg = T("윈도우 캡처 도구 {0}개 중 {1}개가 남았습니다.").format(len(before), len(after))
    QtWidgets.QMessageBox.information(parent, T("윈도우 캡처 고치기"), msg)
    return len(before), len(after)


def imgedit_new_capture(ed):
    """0.9.178 빌드 2: 그리기 창 [+ 새 캡처] — 창을 숨기고 영역 캡처. 찍으면 새 그림을 그리기 창으로 열고,
    예전 창은 바꾼 것이 없으면 닫음(윈도우 캡처 도구처럼 바뀜) · 바꾼 게 있으면 다시 보임. 취소(Esc)면 예전 창 다시 보임"""
    import capture
    capture.CFG["cursor"] = bool(SETTINGS["cap_cursor"])
    capture.CFG["debug_dir"] = os.path.join(LOG_DIR, "capture_debug")
    log.info("그리기 창 새 캡처 (바꾼 것 없음=%s)", ed.undo.isClean())
    ed.hide()

    def back():
        if not ed.isVisible():
            ed.show(); ed.raise_(); ed.activateWindow()

    def deliver(img, kind):
        path = capture_deliver(img, kind)
        if path and not SETTINGS["cap_edit"]:   # 설정에서 그리기 창을 꺼 둔 사람도 이 단추로 찍으면 그리기 창으로
            open_img_edit(path, next(iter(WINDOWS), None))
        if ed.undo.isClean():
            ed.close()
        else:
            back()
        log.info("그리기 창 새 캡처 끝 %s → %s", kind, path)

    def go():
        w = next(iter(WINDOWS), None)
        note = (lambda t: w.show_notice(t, ms=4000)) if w is not None else (lambda t: None)
        if not capture.start("region", deliver, note, on_cancel=back):
            back()
    QtCore.QTimer.singleShot(250, go)   # 창이 화면에서 사라진 뒤 얼림


def capture_action(act, delay=0):
    """단축키·메뉴 → 캡처 (메뉴에서 부르면 메뉴가 사라진 뒤 찍게 delay)"""
    if delay:
        QtCore.QTimer.singleShot(delay, lambda: capture_action(act))
        return
    import capture   # 쓸 때 처음 불러옴 (안 쓰면 메모리 0)
    capture.CFG["cursor"] = bool(SETTINGS["cap_cursor"])
    capture.CFG["debug_dir"] = os.path.join(LOG_DIR, "capture_debug")   # 스크롤 이어 붙이기 실패 그림 (빌드 2)
    w = next((x for x in WINDOWS if x.isActiveWindow()), None) or (WINDOWS[-1] if WINDOWS else None)
    note = (lambda t: w.show_notice(t, ms=4000)) if w is not None else (lambda t: None)
    log.info("캡처 단축키/메뉴 %s", act)
    if act == "cap_last":
        capture.capture_last(capture_deliver, note)
    elif act == "pin_clip":
        capture.pin_clipboard(capture_deliver, note)
    elif act == "pin_close":
        capture.close_pins()
    else:
        capture.start({"cap_region": "region", "cap_scroll": "scroll", "cap_color": "color", "cap_pin": "pin"}[act], capture_deliver, note)


def restart_app():
    """4Dir 다시 시작 (v0.9.94 설정 가져오기): 이 프로세스가 끝나길 기다렸다 같은 방법으로 다시 띄우는 작은 도우미 → 창 전부 닫음.
    도우미는 띄우고 바로 끝남(남는 프로세스 없음)"""
    exe, script = sys.executable, os.path.abspath(sys.argv[0])
    code = ("import ctypes,subprocess,sys;k=ctypes.windll.kernel32;h=k.OpenProcess(0x100000,0,%d);"
            "h and k.WaitForSingleObject(h,30000);subprocess.Popen([%r,%r],cwd=%r)") % (os.getpid(), exe, script, BIN_DIR)
    try:
        subprocess.Popen([exe, "-c", code], cwd=BIN_DIR, creationflags=0x00000008 | 0x00000200)   # DETACHED | NEW_GROUP
        log.info("다시 시작 도우미 띄움 %s %s", exe, script)
    except Exception:
        log.exception("다시 시작 도우미 실패 — 창만 닫음")
    for w in list(WINDOWS):
        w.close()


def on_hotkey():
    """마지막에 쓴 창을 앞으로 + 전체 검색칸 (글자 전체 선택 → 바로 입력)"""
    w = WINDOWS[-1] if WINDOWS else None
    if w is None:
        return
    log.info("어디서나 단축키 → 창 앞으로 + 전체 검색칸")
    w.bring_front()
    w.focus_global_search()


# ---------------------------------------------------------------- 윈도우 종료·재부팅 (10/12 사용자: 켜 둔 채 재부팅하면 다시 열려야 함)
SESSION_END = {"on": False}
RUNONCE_KEY = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
RUNONCE_NAME = "4Dir_resume"


def runonce_set(on):
    """다음 로그인 때 4Dir 한 번 실행 (윈도우 RunOnce — 실행되면 윈도우가 스스로 지움, 늘 남는 시작프로그램 아님)"""
    if datadir.PACKAGED:   # 0.9.114 빌드 2: 스토어판은 레지스트리가 앱 안에 갇혀 RunOnce 가 안 먹음 → 2단계(StartupTask)에서
        log.info("다음 로그인 때 다시 열기: 스토어판이라 건너뜀 (%s)", on)
        return
    import winreg
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUNONCE_KEY) as k:
            if on:
                vbs = os.path.join(os.path.dirname(BIN_DIR), "4Dir.vbs")
                cmd = f'"{os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wscript.exe")}" "{vbs}"'
                winreg.SetValueEx(k, RUNONCE_NAME, 0, winreg.REG_SZ, cmd)
                log.info("다음 로그인 때 다시 열기 등록 (RunOnce) %s", cmd)
            else:
                try:
                    winreg.DeleteValue(k, RUNONCE_NAME)
                    log.info("다음 로그인 때 다시 열기 등록 지움")
                except FileNotFoundError:
                    pass
    except OSError:
        log.exception("RunOnce %s 실패", "등록" if on else "지우기")


def on_session_end(*_):
    """윈도우가 끈다고 알려 옴(WM_QUERYENDSESSION) → 열린 창 전부를 한 묶음으로 저장 + 정상 종료 표시 + 다음 로그인 때 다시 열기.
    (예전: 창이 하나씩 몇 초 간격으로 닫혀 '한꺼번에(2초)' 판정이 빠지고, 정리 중에 꺼져 비정상 종료로 오판)"""
    if SESSION_END["on"]:
        return
    SESSION_END["on"] = True
    ws = sorted(WINDOWS, key=lambda w: w.order)
    if ws:
        st = dict(ws[0].collect_state())
        if len(ws) > 1:
            st["windows"] = [w.collect_state() for w in ws[1:]]
        ws[0].save_state(st)
        ws[0].sessions.snapshot(st, force=True)
    session.mark_shutdown()
    again = bool(SETTINGS["resume_after_reboot"])   # 도구 > 재부팅 후 다시 열기
    if again:
        runonce_set(True)
    log.info("윈도우 종료·로그오프 알림 → 창 %d개 저장, 다음 로그인 때 다시 열기=%s", len(ws), again)


def on_session_end_cancelled():
    """다른 프로그램이 종료를 막아 윈도우가 안 꺼짐 → 원래대로"""
    if not SESSION_END["on"]:
        return
    SESSION_END["on"] = False
    runonce_set(False)
    session.start_running()
    log.info("윈도우 종료 취소됨 → 다시 열기 등록 지움")


def _on_second_launch():
    """다시 실행됨 → 마지막에 쓴 창을 앞으로 (경로가 오면 그 창에 새 탭)"""
    c = SERVER.nextPendingConnection()
    if c is None:
        return
    # 0.9.163 빌드 8: 0.5초 한 번만 읽던 것 → 내용이 다 올 때까지(최대 3초) 읽고 '받음' 답. 빈 내용이면 Win+E 가 새 창 대신 '앞으로'만 하던 것
    # (실사용 로그 12/1 11:35 — 4Dir 가 바깥 프로그램 끌어 놓기를 117초 기다리는 중 Win+E, 38초 뒤 받았는데 내용 {})
    buf, t0, msg = b"", time.time(), None
    while msg is None:
        buf += bytes(c.readAll())
        try:
            msg = json.loads(buf.decode("utf-8")) if buf else None
        except ValueError:
            msg = None
        if msg is None and time.time() - t0 > 3:
            log.warning("다시 실행 신호 내용 못 받음 (%d바이트, %.1f초) %r", len(buf), time.time() - t0, buf[:200])
            msg = {}
        elif msg is None:
            c.waitForReadyRead(200)
    if not isinstance(msg, dict):
        msg = {}
    try:
        c.write(b"ok")
        c.flush()
        c.waitForBytesWritten(300)
    except Exception:
        log.exception("다시 실행 '받음' 답 실패")
    c.disconnectFromServer()
    log.info("다시 실행 감지 → 마지막에 쓴 창 앞으로 %s (창 %d개)", msg, len(WINDOWS))
    if WINDOWS and msg.get("new_window"):   # 0.9.109 빌드 5 Win+E: 빈 새 창 (칸 1개 · 내 PC) — 사용자 11/6 '새로운 빈 창'
        w = WINDOWS[-1].open_window(HOME)   # 0.9.134 사용자 11/12 '탐색기처럼 즐겨찾기·최근 항목' (전엔 내 PC)
        w.bring_front()
        return
    if WINDOWS:
        WINDOWS[-1].bring_front(msg.get("path"))


def hand_off_to_running(arg_path, new_window=False):
    """창 하나만 모드: 이미 실행 중이면 그 창에 알리고 True (이 프로세스는 종료)"""
    from PySide6 import QtNetwork
    s = QtNetwork.QLocalSocket()
    s.connectToServer(SINGLE_NAME)
    if not s.waitForConnected(400):
        return False
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # 기존 창이 앞으로 나올 수 있게 허락
    except Exception:
        pass
    s.write(json.dumps({"path": arg_path, "new_window": new_window}).encode("utf-8"))
    s.flush()
    s.waitForBytesWritten(500)
    # 0.9.163 빌드 8: 받았다는 답이 올 때까지 끊지 않음 — 켜져 있는 4Dir 가 바쁘면(바깥 끌어 놓기 대기 등) 나중에 읽는데,
    # 그 전에 끊고 끝나면 내용이 사라져 Win+E 가 새 창 없이 '앞으로'만 했음. 이 프로세스는 창이 없어 기다려도 안 보임
    t0, got = time.time(), b""
    while b"ok" not in got and time.time() - t0 < 60 and s.state() == QtNetwork.QLocalSocket.ConnectedState:
        if s.waitForReadyRead(500):
            got += bytes(s.readAll())
    log.info("다시 실행 신호 보냄 new_window=%s path=%s → 받음 답 %s (%.1f초)", new_window, arg_path, b"ok" in got, time.time() - t0)
    s.disconnectFromServer()
    return True


def strip_history(st):
    """상태에서 열었던 폴더·탭·다른 창 목록만 뺀 사본 (칸 배치·나눔 크기·창 위치·보기 옵션·칸 보기 방식·열 너비·정렬은 그대로)"""
    st = json.loads(json.dumps(st))
    st.pop("windows", None)
    for ps in st.get("panes") or []:
        vs = ps.get("views") or []
        cur = min(max(0, ps.get("current", 0) or 0), len(vs) - 1) if vs else 0
        ps["views"] = [dict(vs[cur], color="", locked=False)] if vs else []   # 보던 탭의 정렬·열 너비만
        ps["tabs"] = []          # → 처음 폴더(내 PC)
        ps["current"] = 0
    return st


def clear_logs():
    """로그 파일 지우기 (기록 안 남기기를 켤 때) — 지운 개수"""
    n = 0
    for f in glob.glob(os.path.join(LOG_DIR, "4Dir.log*")):
        try:
            os.remove(f)
            n += 1
        except OSError:
            pass
    return n


def clear_history():
    """기록 안 남기기를 켤 때: 지난 창 상태(4Dir_state.json)와 자동 기록(sessions\\session_*.json) 지움. 지운 개수"""
    n = 0
    for p in [STATE_FILE, STATE_FILE + ".tmp"] + glob.glob(os.path.join(session.SESS_DIR, "session_*.json")):
        try:
            if os.path.exists(p):
                os.remove(p)
                n += 1
        except OSError:
            log.exception("기록 지우기 실패 %s", p)
    FRECENT.clear()   # 0.9.116 자주 간 폴더도
    VIEWMEM.clear()
    log.info("기록 지움 %d개 (창 상태·자동 기록) + 자주 간 폴더", n)
    return n


def neutral_cwd():
    """0.9.115 (사용자 메일 11/7): 실행기가 4Dir 설치 폴더를 작업 폴더로 넘겨줌 → 4Dir 가 띄우는 프로그램(우클릭 메뉴 처리기가 띄운
    AcroTray 등)이 그대로 물려받아 4Dir 를 닫아도 설치 폴더를 잡고 있음(이름 바꾸기·옮기기 안 됨).
    윈도우 탐색기처럼 System32 로 옮김 (모든 경로는 절대 경로라 영향 없음)"""
    before = os.getcwd()
    for d in (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"), os.path.expanduser("~")):
        try:
            os.chdir(d)
            log.info("작업 폴더 %s → %s (띄우는 프로그램이 설치 폴더를 잡지 않게)", before, d)
            return d
        except OSError:
            continue
    log.warning("작업 폴더 옮기기 실패 (그대로 %s)", before)
    return None


def main():
    log.info("=" * 60)
    log.info("데이터 폴더 %s (스토어판 %s)", DATA_DIR, datadir.PACKAGED)
    log.info("4Dir v%s (빌드 %s) 시작 python=%s pid=%d", QE_VERSION, QE_BUILD, sys.version.split()[0], os.getpid())
    BOOT["t0"] = BOOT["prev"] = time.perf_counter()
    # 0.9.178 빌드 3 (12/13 중국 사용자 '켜자마자 30초 멈춤', 4Dir 가 원드라이브 안): 로그인·PC 켠 지 얼마 뒤 켰는지·원드라이브 안인지 → 로그
    envdiag.mark_start()

    def _env_line():
        try:
            log.info("환경 %s", envdiag.startup_line(os.path.dirname(BIN_DIR)))
        except Exception:
            log.exception("환경 한 줄 실패")
    threading.Thread(target=_env_line, daemon=True, name="envdiag-start").start()
    arg_path = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else None
    neutral_cwd()
    try:  # 작업표시줄에 파이썬 아이콘 대신 4Dir 아이콘이 보이게
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass
    QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QtWidgets.QApplication(sys.argv)
    boot_step("Qt 준비")
    app.installEventFilter(TIP_GATE)   # 빌드 13: 풍선 도움말 끄기
    if "--new-window" in sys.argv[1:] and hand_off_to_running(None, new_window=True):   # Win+E (빌드 5): 켜져 있으면 그 안에 빈 새 창
        log.info("Win+E: 이미 실행 중 → 그 안에 빈 새 창 열고 종료")
        return
    if not SETTINGS["allow_multi"] and hand_off_to_running(arg_path):
        log.info("창 하나만 모드: 이미 실행 중 → 기존 창으로 넘기고 종료")
        return
    crashed = session.start_running()
    runonce_set(False)   # 남은 '다음 로그인 때 다시 열기' 정리 (RunOnce 로 켜졌으면 윈도우가 이미 지움)
    app.commitDataRequest.connect(on_session_end)   # 윈도우 종료·로그오프 알림 (Qt 세션 관리)
    stacksample.set_enabled(SETTINGS.data.get("stack_sample", True))   # 0.9.171 빌드 1 리뷰 9: 끄는 방법 (설정 파일·QE_NO_STACK_SAMPLE=1)
    apply_ctx_ext_off()   # 0.9.171 빌드 2 우클릭 메뉴 끈 항목
    start_hang_watch(app)
    app.setApplicationName("4Dir")
    app.setWindowIcon(ui_parts.app_icon())
    apply_ui_font(app)   # 언어별 글꼴 (목록·메뉴 등 종류별 글꼴까지) + 0.9.133 사용자 글꼴·크기
    FAV.load()
    boot_step("글꼴·즐겨찾기")
    w = Main(crashed=crashed)
    boot_step("창 만듦(끝)")
    w.show()
    boot_step("창 보임")

    def _boot_done():
        boot_step("첫 화면 그림 → 손 쓸 수 있음")
        BOOT["done"] = True
    QtCore.QTimer.singleShot(0, _boot_done)
    if RESTORED:   # v0.9.94 설정 가져오기 적용됨
        msg = T("설정을 가져왔습니다. 이전 설정은 bin\\restore_backup 에 보관했습니다  ✕")
        if backup.LAST_OTHERS:   # 0.9.160 b2 즐겨찾기 PC 별
            msg = msg.replace("  ✕", "") + " · " + T("다른 PC 즐겨찾기 {0}개 — 즐겨찾기 정리에서 가져올 수 있습니다").format(backup.LAST_OTHERS) + "  ✕"
        w.show_notice(msg, ms=12000)
    try:
        if not datadir.PACKAGED:
            winhook.refresh(os.path.dirname(BIN_DIR))   # 0.9.109 Win+E 를 켜 뒀으면 지금 4Dir 경로로
    except Exception:
        log.exception("Win+E 경로 갱신 실패")

    def _pinfix():   # 0.9.112 작업 표시줄 고정 바로가기가 지운 옛 버전 폴더를 가리키면 지금 폴더로 (뒤 스레드)
        if datadir.PACKAGED:   # 스토어판은 경로가 안 바뀌어 필요 없음
            return
        import pythoncom
        pythoncom.CoInitialize()
        try:
            pinfix.fix(os.path.dirname(BIN_DIR), QE_VERSION, prefer_exe=bool(LAUNCH_EXE))   # 0.9.136 빌드 2
        except Exception:
            log.exception("고정 바로가기 고치기 실패")
        finally:
            pythoncom.CoUninitialize()
    threading.Thread(target=_pinfix, daemon=True, name="pinfix").start()
    w.start_single_server()   # 먼저 뜬 창이 이름을 차지 → 다음 실행(창 하나만 모드)이 이 창을 앞으로 부름
    hotkey_register()         # 어디서나 단축키 (v0.9.68)

    def _gd_tick():   # 0.9.114 구글 드라이브 자동 백업 (로그인·자동 켬·20시간 지남일 때만)
        try:
            if WINDOWS:
                WINDOWS[-1].gdrive_backup(manual=False)
        except Exception:
            log.exception("구글 드라이브 자동 백업 확인 실패")
    gd_timer = QtCore.QTimer(app)
    gd_timer.setInterval(6 * 3600 * 1000)
    gd_timer.timeout.connect(_gd_tick)
    gd_timer.start()
    QtCore.QTimer.singleShot(120 * 1000, _gd_tick)
    if arg_path:
        w.pane().add_tab(arg_path)
    for ws in getattr(w, "pending_windows", []):   # 지난번 한꺼번에 닫힌 창들도 그대로 다시
        try:
            x = Main(open_state=ws, restore_geometry=True)
            x.show()
        except Exception:
            log.exception("함께 닫힌 창 다시 열기 실패")
    if getattr(w, "pending_windows", None):
        log.info("지난번 창 %d개 더 다시 엶", len(w.pending_windows))
        w.raise_()
        w.activateWindow()
    if os.path.exists(os.path.join(DATA_DIR, memo.FILE)):   # 빌드 13: 메모 알림은 메모 창을 안 열어도 울림
        QtCore.QTimer.singleShot(3000, memo_store)
    QtCore.QTimer.singleShot(3000, lambda: menu_keep_start("켤 때"))   # 0.9.172 빌드 11: 우클릭 도우미 미리 붙잡기 (시작을 늦추지 않게 3초 뒤, 메뉴 스레드에서)
    QtCore.QTimer.singleShot(10000, lambda: WINDOWS and start_update_check(WINDOWS[0]))   # 새 버전 확인 (하루 한 번, 뒤에서)
    QtCore.QTimer.singleShot(15000, lambda: WINDOWS and WINDOWS[0].winidx_check_once())   # 0.9.150 빌드 6: 체크한 드라이브가 윈도우 색인에 없으면 한 번 알림 (내용 검색)
    first_run = not SETTINGS["guide_shown"]
    # 0.9.115 (사용자 11/7): 처음 한 번 '구글 드라이브에 백업할까요?' 권유 (필수 아님, 나중에 = 설정 → 백업). 사용법 창이 뜨는 첫 실행이면 그 뒤에
    if not SETTINGS["gdrive_asked"] and not os.environ.get("QE_NO_PROMPT"):
        QtCore.QTimer.singleShot(9000 if first_run else 2500, lambda: WINDOWS and gdrive_offer(WINDOWS[0]))
    if not SETTINGS["guide_shown"]:   # 처음 실행 → 사용법 한 번 (다시 보기: 도구 > 사용법)
        def first_guide():
            SETTINGS["guide_shown"] = True
            log.info("처음 실행 — 사용법 보여줌")
            w.open_guide()
        QtCore.QTimer.singleShot(900, first_guide)
    rc = app.exec()
    FRECENT.flush()   # 0.9.116 자주 간 폴더 남은 저장
    VIEWMEM.flush()
    menu_stopped = menuhost.stop(1.0)   # 0.9.171 메뉴 전용 스레드 (그 스레드가 올린 클립보드 자료는 거기서 확정) — 1초까지만 기다림
    # 복사해 둔 파일 목록을 창을 닫은 뒤에도 붙여넣을 수 있게 클립보드에 확정 (탐색기와 동일 동작)
    try:
        log.info("클립보드 확정 hr=%s", ctypes.windll.ole32.OleFlushClipboard())
    except Exception:
        log.exception("클립보드 확정 실패")
    POOL.waitForDone(3000)
    if THUMBS is not None:
        THUMBS.stop()
    if OVL is not None:
        OVL.stop()
    session.stop_running()
    log.info("프로세스 종료 rc=%s", rc)
    busy = POOL.activeThreadCount()
    if busy or not menu_stopped:   # 느린 네트워크 즐겨찾기 SVN 확인 등이 아직 응답 대기 → 기다리면 창 닫은 뒤 1분 넘게 남음 (11/4 재현 72초)
        # 0.9.171 리뷰 다: 메뉴 스레드가 셸 확장 안에서 1초 넘게 막혀 있어도 바로 끝냄
        log.info("작업 %d개 아직 도는 중%s → 기다리지 않고 바로 끝냄", busy, "" if menu_stopped else " · 메뉴 스레드 막힘")
        logging.shutdown()
        os._exit(rc)
    sys.exit(rc)


if __name__ == "__main__":
    main()
