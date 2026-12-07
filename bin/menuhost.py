# -*- coding: utf-8 -*-
"""menuhost v9 (0.9.172 빌드 11: 켤 때 도우미 미리 붙잡기 prehold() — 도우미 하나 = 'keep' 작업 하나, 대기열에 다른 일(우클릭 등)이 있으면 그것 먼저)
menuhost v8 (0.9.172 빌드 10: 메뉴 만들기 전 도우미 목록 → 메뉴 닫힌 뒤 menukeep 으로 새로 뜬 우클릭 도우미 붙잡기 — 쉬었다 우클릭 4.5초 → 0.8초)
menuhost v7 (0.9.172 빌드 4, 12/7 사용자 '한번에 뜨는걸로': 기다림 0.5초 → 5초 — 탐색기처럼 모래시계 뒤 완성된 윈도우 메뉴 한 번, 5초 넘게 멈출 때만 4Dir 메뉴 먼저)
menuhost v6 (0.9.171 빌드 2 리뷰: 속성 창·셸 동사 등 메뉴 스레드 일도 막기 등록(run(unblocked=True) 는 해제) · 끝날 때 OleUninitialize 전에 해제 · 막힘 횟수 이름별·이 스레드만 · job.tail(맨 아래 우리 항목))
menuhost v5 (0.9.171 빌드 2 오른쪽 메뉴 항목 끄기: 만들기 전에 이 스레드에 menublock 등록 · job.unblocked = 끈 항목까지 (전체 보기) · 만들 때마다 '막은 확장 N개' 로그)
menuhost v4 (0.9.171 빌드 1 리뷰: 메뉴 항목 기록은 기다리는 쪽을 풀어 준 뒤 · 하위 메뉴 기록 단계 이름 · 알림은 만들기·하위 메뉴 요약만(stacksample notice))
menuhost v3 (0.9.171 빌드 1 느린 순간 기록: 만들기 0.5초 넘으면 메뉴 항목 한 줄 · 메뉴 스레드 작업마다 0.5초 넘으면 네이티브 스택 표본(stacksample) → job.stacks ·
시험 지연은 time.sleep 대신 DLL 안에서 기다림(kernel32.Sleep / dwmapi.DwmFlush))
menuhost v2 (0.9.171 빌드 1 리뷰: 늦은 메뉴는 4Dir 이 앞일 때만 · 복사·잘라내기는 4Dir 이 직접 · 실행 중='invoke' 상태 ·
화면 스레드 묻기 시간 넘으면 늦은 실행 안 함 · 기다리던 메뉴는 새 우클릭에 취소 · 안 만든 작업 로그 칸 채움)
menuhost v1 (0.9.171 빌드 1, 12/6 중국 사용자 0.9.170 보고 — D:\\下载(로컬, OneDrive 아님) png 우클릭이 평소 0.2~0.3초,
50분 쉰 뒤 한 번 '항목채우기(셸 확장)' 7849ms → 화면 8초 멈춤. 바로 뒤 따로 재 보니 확장 33개 각각 0~60ms → 언제 느려질지 모름)

윈도우 우클릭 메뉴(셸 확장)를 화면 스레드가 아닌 '메뉴 전용 상주 스레드'(STA + 숨은 창 + 메시지 반복)에서
만들고(GetUIObjectOf·QueryContextMenu)·띄우고(TrackPopupMenu)·하위 메뉴 메시지를 넘기고(IContextMenu3)·실행하고(InvokeCommand)·해제한다.
→ 셸 확장이 몇 초 걸려도 4Dir 화면은 멈추지 않음. 부르는 쪽(main.context_menu)은 최대 0.5초만 기다리고, 넘으면 4Dir 메뉴를 먼저 띄움.

- 복사·잘라내기 동사는 이 스레드에서 클립보드에 자료를 올리므로(OleSetClipboard) 스레드는 4Dir 이 켜져 있는 동안 상주.
  데몬 스레드라 4Dir 종료를 막지 않음. stop() 은 1초까지만 기다림.
- 메뉴를 띄울 때 숨은 창을 앞으로(SetForegroundWindow) + 닫힌 뒤 WM_NULL (바깥을 누르면 메뉴가 닫히게, 윈도우 문서 KB135788).
  메뉴가 닫히고 숨은 창이 앞이면 4Dir 창을 다시 앞으로.
- 결과(이름 바꾸기·4Dir 항목 등)는 job.on_done 으로 부르는 쪽이 화면 스레드에서 처리.
작업 하나 = Job. 상태: queued → building → ready → (show_q → showing) → done
"""
import collections
import ctypes
import ctypes.wintypes as wt
import logging
import os
import threading
import time

import win32api
import win32con
import win32gui

import menublock
import menukeep
import shellops
import stacksample

VERSION = "menuhost v9"
log = logging.getLogger("QE.menuhost")
_TEST_DELAY_MS = 0          # 시험용: 메뉴 만들기 전에 이만큼 쉼 (느린 셸 확장 흉내)
_TEST_DELAY_DLL = "kernel32"   # v3: 쉬는 곳 — 'kernel32'(Sleep) 또는 'dwmapi'(DwmFlush 반복 = 윈도우 기본 아닌 DLL 안)
WAIT_MS = 5000              # 부르는 쪽이 윈도우 메뉴를 기다리는 최대 시간 (넘으면 4Dir 메뉴 먼저). v7: 500→5000 (쉬었다 누를 때 1~2초는 기다려 한 번에)
WM_APP_WAKE = 0x8000 + 0x41
WM_APP_END = 0x8000 + 0x42
WM_APP_QUIT = 0x8000 + 0x43
_DRIVE = {0: "모름", 1: "없음", 2: "이동식", 3: "고정", 4: "네트워크", 5: "CD", 6: "램"}

_u32 = ctypes.windll.user32
_u32.SetForegroundWindow.argtypes = [wt.HWND]
_u32.GetForegroundWindow.restype = wt.HWND
_u32.PostMessageW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
_u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_u32.GetClipboardOwner.restype = wt.HWND
_u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_u32.IsWindow.argtypes = [wt.HWND]
_u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]

_lock = threading.RLock()
_live = []                  # 아직 안 끝난 Job (새 우클릭 때 기다리던 것 취소용)
_q = collections.deque()
_st = {"thread": None, "hwnd": 0, "tid": 0, "cur": None, "post": None, "menu": None,
       "draining": False, "quit": False, "last_build": 0.0, "up": threading.Event(), "watch": None, "watch_job": None}


class Job:
    """윈도우 우클릭 메뉴 하나. 부르는 쪽(화면 스레드)이 만들어 submit()"""
    _n = 0

    def __init__(self, owner, folder, names, x, y, extras=(), extended=False, newfolder=None, after_open=False):
        Job._n += 1
        self.id = Job._n
        self.owner = int(owner or 0)          # 4Dir 창 (메뉴 닫힌 뒤 다시 앞으로)
        self.folder, self.names, self.x, self.y = folder, list(names), int(x), int(y)
        self.extras, self.extended, self.newfolder, self.after_open = extras, extended, newfolder, after_open
        self.openwith = None                  # (앱 글자) → True 면 부른 쪽이 대신 엶 — 화면 스레드에서 부름
        self.copy = None                      # (잘라내기?) → True 면 윈도우 복사·잘라내기 대신 4Dir 가 직접 (화면 스레드, 리뷰 2)
        self.on_ready = None                  # want_show 인데 늦게 다 만들어졌을 때 (메뉴 스레드에서 부름 → 부른 쪽이 화면 스레드로 넘김)
        self.on_done = None                   # 끝(띄움·취소·버림·실패) — 한 번만 (메뉴 스레드에서 부름)
        self.built = threading.Event()        # 다 만들었거나 끝났음
        self.state = "queued"
        self.want_show = False
        self.cancelled = False
        self.menu = None
        self.timing = {}
        self.result = None
        self.discarded = ""
        self.diag = ""
        self.t_submit = time.perf_counter()
        self.t_built = None
        self.info = {}                        # 부른 쪽 메모
        self.stacks = []                      # v3: 느린 순간 요약 (stacksample, 0.5초 넘은 단계만)
        self.unblocked = False                # v5: True = 끈 항목(menublock)까지 다 (윈도우 메뉴 전체 보기)
        self.blocked = []                     # v5: 이번 만들기에서 막아 둔 확장 이름
        self.block_hits = 0                   # v5: 셸이 그 확장을 만들려다 막힌 횟수 (v6: 이 메뉴 스레드에서만)
        self.block_detail = {}                # v6: 이름 → 막힌 횟수
        self.tail = ()                        # v6: 윈도우 메뉴 맨 아래 우리 항목 (끈 항목 있을 때 '윈도우 메뉴 전체 보기')


# ---------------------------------------------------------------- 화면 스레드에서 부르는 것
def start(post):
    """post(fn) = fn 을 화면 스레드에서 실행해 주는 함수 (main.MAIN_CALL). 처음 한 번 스레드를 띄움"""
    _st["post"] = post
    with _lock:
        t = _st["thread"]
        if t is not None and t.is_alive() and not _st["quit"]:
            return True
        _st["quit"] = False
        _st["up"].clear()
        shellops._brand_bitmap()   # 우리 항목 4Dir 아이콘(HBITMAP)은 화면 스레드에서 미리 만듦
        t = threading.Thread(target=_main, name="menu-host", daemon=True)
        _st["thread"] = t
        t.start()
    ok = _st["up"].wait(3.0)
    log.info("메뉴 스레드 시작 %s (%s)", "됨" if ok and _st["hwnd"] else "실패", VERSION)
    return bool(ok and _st["hwnd"])


def alive():
    t = _st["thread"]
    return bool(t is not None and t.is_alive() and _st["hwnd"] and not _st["quit"])


def fg_is_ours():
    """지금 앞 창이 이 프로세스(4Dir) 것인가 — 늦게 준비된 메뉴는 4Dir 이 앞일 때만 띄움 (리뷰 1)"""
    h = _u32.GetForegroundWindow()
    if not h:
        return False
    pid = wt.DWORD()
    _u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return pid.value == os.getpid()


def cancel_waiting(why="새 우클릭"):
    """준비되면 띄우려고 기다리던(Shift·전체 보기·검색 결과) 메뉴 취소 — 새 우클릭 때 (리뷰 나)"""
    with _lock:
        jobs = [j for j in _live if j.want_show and not j.cancelled and j.state in ("queued", "building", "ready")]
    for j in jobs:
        log.info("기다리던 윈도우 메뉴 #%d 취소 (%s)", j.id, why)
        cancel(j, "기다리다 취소: " + why)
    return len(jobs)


def busy():
    """None = 한가함. ('build'|'show'|'invoke'|'call'|'cancel'|'keep'|'대기', 초) = 앞 작업 진행 중. invoke = 메뉴는 닫혔고 고른 명령 실행 중.
    v9 keep = 켤 때 도우미 미리 붙잡기 하나 (짧음 — 우클릭은 그 뒤 바로)"""
    with _lock:
        cur = _st["cur"]
        if cur is not None:
            return cur[0], time.perf_counter() - cur[1]
        if _q:
            return "대기", 0.0
    return None


def submit(job):
    """메뉴 만들기 맡김. 아직 시작 안 한 앞 만들기는 버림(대기 작업은 마지막 하나)"""
    drop = []
    with _lock:
        keep = collections.deque()
        for task in _q:
            if task[0] == "build":
                drop.append(task[1])
            else:
                keep.append(task)
        _q.clear()
        _q.extend(keep)
        _q.append(("build", job))
        _live.append(job)
    for j in drop:
        j.cancelled = True
        _finish(j, None, "뒤 우클릭에 밀림(안 만듦)")
    _wake()
    return job


def show(job):
    """다 만들었으면 바로 띄우기, 아직이면 다 만들어지는 대로(on_ready 로 부른 쪽이 확인한 뒤 다시 show)"""
    with _lock:
        if job.cancelled or job.state == "done":
            return False
        if job.state == "ready":
            job.state = "show_q"
            _q.append(("show", job))
        else:
            job.want_show = True
            return True
    _wake()
    return True


def cancel(job, why="취소"):
    """안 띄우고 해제 (해제는 메뉴 스레드에서)"""
    with _lock:
        if job.state == "done":
            return
        job.cancelled = True
        job.discarded = job.discarded or why
        if job.state == "ready":
            job.state = "cancel_q"
            _q.append(("cancel", job))
        else:
            return   # 만드는 중·대기 중: 만들기 끝에서 보고 해제
    _wake()


def run(fn, what, owner=0, done=None, unblocked=False):
    """fn(숨은 창) 을 메뉴 스레드에서 (속성 창·셸 동사 등 셸 확장을 부르는 일). done(결과, 오류글) 은 화면 스레드에서.
    v6: 메뉴처럼 끈 확장 막기를 건 채 실행. unblocked=True 면 막기 풀고 (예: 4Dir 의 '시작 화면에 고정' — 윈도우 항목을 꺼서 대신 뜬 것)"""
    with _lock:
        _q.append(("call", fn, what, int(owner or 0), done, bool(unblocked)))
    _wake()


def prehold():
    """v9 화면 스레드에서: 저장해 둔 도우미를 메뉴 스레드에서 차례로 미리 붙잡기 (4Dir 켠 뒤 몇 초). 목록 짜기도 메뉴 스레드에서"""
    with _lock:
        if any(t[0] == "keep" for t in _q):
            return False
        _q.append(("keep", None, "도우미 미리 붙잡기 준비"))
    _wake()
    return True


def end_menu():
    """떠 있는 윈도우 메뉴 닫기 (본창을 다시 우클릭했을 때)"""
    h = _st["hwnd"]
    if h:
        _u32.PostMessageW(h, WM_APP_END, 0, 0)


def stop(timeout=1.0):
    """4Dir 끝날 때: 떠 있는 메뉴 닫고 스레드 끝냄 (timeout 초까지만 기다림 — 셸 확장 안에서 막혀 있어도 4Dir 는 끝남)"""
    t = _st["thread"]
    if t is None or not t.is_alive():
        return True
    t0 = time.perf_counter()
    _st["quit"] = True
    h = _st["hwnd"]
    if h:
        _u32.PostMessageW(h, WM_APP_END, 0, 0)
        _u32.PostMessageW(h, WM_APP_QUIT, 0, 0)
    t.join(timeout)
    log.info("메뉴 스레드 끝 %s %.0fms", "됨" if not t.is_alive() else "안 기다림(작업 중)", (time.perf_counter() - t0) * 1000)
    return not t.is_alive()


def _wake():
    h = _st["hwnd"]
    if h:
        _u32.PostMessageW(h, WM_APP_WAKE, 0, 0)


def _post_ui(fn):
    p = _st["post"]
    if p is None:
        fn()
        return
    try:
        p(fn)
    except Exception:
        log.exception("화면 스레드로 넘기기 실패")


def _ask_ui(fn, timeout=10.0):
    """메뉴 스레드에서: fn 을 화면 스레드에서 실행하고 결과를 기다림 (최대 timeout 초, 넘으면 None)"""
    ev, box = threading.Event(), {}

    def call():
        if box.get("late"):   # 리뷰 6: 시간 넘어 메뉴 스레드가 이미 윈도우 쪽으로 처리함 → 늦게 실행하지 않음(두 번 열림 방지)
            log.info("화면 스레드 묻기가 늦게 도착 — 실행 안 함")
            return
        try:
            box["r"] = fn()
        except Exception:
            log.exception("화면 스레드 묻기 실패")
        finally:
            ev.set()
    _post_ui(call)
    if not ev.wait(timeout):
        box["late"] = True
        if ev.is_set():   # 막 끝남
            return box.get("r")
        log.warning("화면 스레드 대답 없음 %.0f초 → 윈도우가 그대로 (늦게 오면 실행 안 함)", timeout)
        return None
    return box.get("r")


# ---------------------------------------------------------------- 메뉴 스레드
def _main():
    ole = ctypes.windll.ole32
    hr = ole.OleInitialize(None)   # STA + 클립보드·끌기용 OLE
    try:
        wc = win32gui.WNDCLASS()
        wc.lpszClassName = "4DirMenuHost"
        wc.lpfnWndProc = _wndproc
        wc.hInstance = win32api.GetModuleHandle(None)
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error:
            pass   # 이미 등록됨 (같은 프로세스에서 다시 시작)
        h = win32gui.CreateWindowEx(win32con.WS_EX_TOOLWINDOW, "4DirMenuHost", "4Dir menu", win32con.WS_POPUP,
                                    0, 0, 1, 1, 0, 0, wc.hInstance, None)
        _st["hwnd"], _st["tid"] = h, win32api.GetCurrentThreadId()
        log.info("메뉴 스레드 숨은 창 0x%x tid=%d OleInitialize hr=0x%08X", h, _st["tid"], hr & 0xFFFFFFFF)
    except Exception:
        log.exception("메뉴 스레드 숨은 창 만들기 실패")
        _st["hwnd"] = 0
        _st["up"].set()
        return
    _st["up"].set()
    try:
        win32gui.PumpMessages()
    except Exception:
        log.exception("메뉴 스레드 메시지 반복 실패")
    finally:
        _st["hwnd"] = 0
        with _lock:
            left = [t[1] for t in _q if t[0] in ("build", "show", "cancel")]
            _q.clear()
        for j in left:
            _finish(j, None, "4Dir 끝남")
        try:   # v9 리뷰: 붙잡은 도우미는 이 스레드에서, OleUninitialize 전에 놓음
            menukeep.release_all("4Dir 끝남")
        except Exception:
            log.exception("메뉴 스레드 끝 도우미 놓기 실패")
        try:
            try:   # v6: 막기 등록을 먼저 해제 (공장은 menublock 이 계속 들고 있음)
                n = menublock.revoke_on_this_thread()
                log.info("메뉴 스레드 끝: 막기 해제 %d개 → OleUninitialize", n)
            except Exception:
                log.exception("메뉴 스레드 끝 막기 해제 실패")
            ole.OleUninitialize()
        except Exception:
            pass


def _wndproc(h, msg, wp, lp):
    try:
        if msg == WM_APP_WAKE:
            _drain()
            return 0
        if msg == WM_APP_END:
            if _st["menu"] is not None:
                log.info("떠 있는 윈도우 메뉴 닫기(EndMenu)")
                _u32.EndMenu()
            return 0
        if msg == WM_APP_QUIT:
            if _st["draining"]:
                return 0   # 작업이 끝나면 _drain 이 끝냄
            _quit(h)
            return 0
        m = _st["menu"]
        if m is not None and msg in shellops.MENU_MSGS:   # 하위 메뉴(새로 만들기·보내기·연결 프로그램) 채우기·그리기
            w = stacksample.watch_here("메뉴 스레드 하위 메뉴", stage="하위 메뉴") if msg == shellops.WM_INITMENUPOPUP else None
            try:
                handled, res = m.handle(msg, wp, lp)
            finally:
                if w is not None:
                    _watch_result(w.stop(), _st["watch_job"], "하위 메뉴")
            if handled and msg != shellops.WM_INITMENUPOPUP:
                return res
    except Exception:
        log.exception("메뉴 스레드 창 메시지 처리 실패 msg=0x%x", msg)
    return win32gui.DefWindowProc(h, msg, wp, lp)


def _quit(h):
    try:   # 복사·잘라내기로 이 스레드가 올린 클립보드 자료는 4Dir 이 끝난 뒤에도 붙여넣을 수 있게 확정
        own = _u32.GetClipboardOwner()
        if own and _u32.GetWindowThreadProcessId(own, ctypes.POINTER(wt.DWORD)()) == _st["tid"]:
            log.info("메뉴 스레드 클립보드 확정 hr=%s", ctypes.windll.ole32.OleFlushClipboard())
    except Exception:
        log.exception("메뉴 스레드 클립보드 확정 실패")
    try:
        win32gui.DestroyWindow(h)
    except Exception:
        pass
    win32gui.PostQuitMessage(0)


def _drain():
    if _st["draining"]:   # 메뉴가 떠 있는 동안(TrackPopupMenu 안) 들어온 일은 메뉴가 닫힌 뒤
        return
    _st["draining"] = True
    try:
        while True:
            with _lock:
                if not _q or _st["quit"]:   # 끝내는 중이면 남은 일은 _main 끝에서 '4Dir 끝남'으로 정리
                    break
                task = None
                if _q[0][0] == "keep":   # v9: 미리 붙잡기는 다른 일(우클릭·속성 창 등)이 없을 때만 — 우클릭이 그 뒤에 줄 서지 않게
                    for i, t_ in enumerate(_q):
                        if t_[0] != "keep":
                            task = t_
                            del _q[i]
                            break
                if task is None:
                    task = _q.popleft()
                _st["cur"] = (task[0], time.perf_counter())
            _watch_begin(task)
            try:
                if task[0] == "build":
                    _do_build(task[1])
                elif task[0] == "show":
                    _do_show(task[1])
                elif task[0] == "cancel":
                    _finish(task[1], None, task[1].discarded or "취소")
                elif task[0] == "call":
                    _do_call(*task[1:])
                elif task[0] == "keep":
                    _do_keep(task[1])
            except Exception:
                log.exception("메뉴 스레드 작업 실패 %s", task[0])
                if task[0] in ("build", "show", "cancel"):
                    _finish(task[1], ("error", "작업 실패"))
            finally:
                _watch_end()
                with _lock:
                    _st["cur"] = None
    finally:
        _st["draining"] = False
        with _lock:
            _st["cur"] = None
    if _st["quit"] and _st["hwnd"]:
        _quit(_st["hwnd"])


def _do_keep(arg):
    """v9: None = 목록 짜서 도우미마다 'keep' 작업으로 줄 세움 · (GUID, 이름) = 하나 붙잡기 · 'end' = 요약 로그"""
    if arg is None:
        todo = menukeep.prehold_plan()
        with _lock:
            for g, n in todo:
                _q.append(("keep", (g, n), "도우미 미리 붙잡기"))
            _q.append(("keep", "end", "도우미 미리 붙잡기 끝"))
        log.debug("도우미 미리 붙잡기 %d개 줄 세움", len(todo))
    elif arg == "end":
        menukeep.prehold_done()
    else:
        menukeep.prehold_one(*arg)


def _diag(job):
    """원인 가르기용: 첫 항목 디스크 확인 시간 · 드라이브 종류 · 직전 우클릭 뒤 쉰 시간"""
    p = os.path.join(job.folder, job.names[0]) if job.names and job.folder else (job.names[0] if job.names else job.folder)
    t = time.perf_counter()
    try:
        os.stat(p)
        st = ""
    except OSError as e:
        st = f" (없음 {e.winerror or e.errno})"
    ms = (time.perf_counter() - t) * 1000
    drv = os.path.splitdrive(p or "")[0]
    if drv.startswith("\\\\"):
        kind = "네트워크"
    elif drv:
        kind = _DRIVE.get(ctypes.windll.kernel32.GetDriveTypeW(drv + "\\"), "?")
    else:
        kind = "?"
    now = time.time()
    last, _st["last_build"] = _st["last_build"], now
    if not last:
        rest = "첫 우클릭"
    else:
        s = now - last
        rest = f"{s / 60:.0f}분" if s >= 60 else f"{s:.0f}초"
    return f"디스크 확인 {ms:.0f}ms{st} 드라이브 {drv or '-'} {kind} 쉼 {rest}"


def _do_build(job):
    with _lock:
        if job.cancelled:
            pass
        else:
            job.state = "building"
    if job.cancelled:
        _finish(job, None, job.discarded or "취소(만들기 전)")
        return
    stacksample.set_stage("디스크 확인")
    job.diag = _diag(job)
    if _TEST_DELAY_MS:
        stacksample.set_stage("시험 지연")
        _test_delay(_TEST_DELAY_MS)
    _block_begin(job)
    try:   # v8
        keep0 = menukeep.snap()
    except Exception:
        log.exception("도우미 목록 실패")
        keep0 = None
    try:
        m = shellops.ShellMenu(_st["hwnd"], job.folder, job.names, job.extras, job.extended, tuple(job.tail or ()), job.newfolder,
                               after_open=job.after_open)
    except Exception as e:
        _block_end(job)
        log.exception("메뉴 #%d 만들기 실패 %s %s", job.id, job.folder, job.names[:3])
        _finish(job, ("error", str(e)[:200]))
        return
    _block_end(job)
    job.menu = m
    job.keep0 = keep0   # v8: 도우미 붙잡기는 메뉴가 닫힌 뒤(_finish) — 메뉴 띄우기를 늦추지 않게
    job.timing = dict(m.timing)
    cur = _st["cur"]
    el = time.perf_counter() - cur[1] if cur else 0
    shellops.ShellMenu.last_timing = dict(m.timing)
    with _lock:
        job.t_built = time.perf_counter()
        canc, want = job.cancelled, job.want_show
        job.state = "ready"
    log.info("메뉴 #%d 만듦 %.0fms (맡긴 뒤) · %s · 항목채우기 %.0fms", job.id, (job.t_built - job.t_submit) * 1000, job.diag,
             job.timing.get("항목채우기(셸 확장)", -1))
    _watch_end()   # v3: 만들기 기록은 여기서 끝 (준비 알림·끝 알림 전에 job.stacks 에)
    job.built.set()
    if el >= stacksample.DELAY:   # v3: 만들기가 0.5초 넘었으면 그때 메뉴 항목 한 줄 (스크린샷 대신) — 리뷰: 기다리는 쪽을 풀어 준 뒤
        try:
            n_, ms_ = m.log_items(f"#{job.id} 만들기 {el:.1f}초")
            job.timing["항목 읽기"] = ms_
        except Exception:
            log.exception("메뉴 항목 기록 실패")
    if canc:
        _finish(job, None, job.discarded or "취소")
    elif want and job.on_ready is not None:
        try:
            job.on_ready(job)
        except Exception:
            log.exception("메뉴 준비 알림 실패")


def _block_begin(job):
    """v5: 끈 확장을 이 스레드에 막기 등록 (전체 보기면 해제). 실패해도 메뉴는 만듦"""
    try:
        if job.unblocked:
            n = menublock.revoke_on_this_thread()
            job.blocked = []
            if n or menublock.off_list():
                log.info("메뉴 #%d 끈 항목까지 다 (전체 보기) — 막기 해제 %d개", job.id, n)
        else:
            job.blocked = menublock.apply_on_this_thread()
    except Exception:
        log.exception("메뉴 #%d 끈 항목 막기 실패 (그냥 다 만듦)", job.id)
        job.blocked = []
    job._hits0 = menublock.thread_hits()


def _block_end(job):
    job.block_detail = menublock.hits_since(getattr(job, "_hits0", {}))
    job.block_hits = sum(job.block_detail.values())
    if job.blocked:
        det = ", ".join(f"{n} {k}번" for n, k in job.block_detail.items()) or "없음"
        log.info("메뉴 #%d 막은 확장 %d개(%s) · 셸이 부르려다 막힘 %d번 (%s)", job.id, len(job.blocked),
                 ", ".join(job.blocked[:12]) + (" …" if len(job.blocked) > 12 else ""), job.block_hits, det)


def _place(h, x, y):
    _u32.SetWindowPos(h, None, int(x), int(y), 1, 1, 0x0014)   # SWP_NOZORDER | SWP_NOACTIVATE (보이지 않음 — 대화 상자·속성 창이 이 근처에)


def _do_show(job):
    with _lock:
        if job.state not in ("ready", "show_q") and not job.cancelled:
            return
        canc = job.cancelled
        if not canc:
            job.state = "showing"
    if canc:   # 리뷰 가: 취소된 채 띄우기 차례가 옴 → 해제·끝 알림
        _finish(job, None, job.discarded or "취소")
        return
    m, h = job.menu, _st["hwnd"]
    stacksample.set_stage("띄우기 직전")
    if job.want_show and not fg_is_ours():   # 리뷰 1: 늦게 준비된 메뉴 — 그새 다른 프로그램이 앞이면 안 띄움
        log.info("늦은 윈도우 메뉴 버림 #%d (4Dir 이 앞이 아님 — 띄우기 직전)", job.id)
        _finish(job, None, "늦은 메뉴 버림: 4Dir 이 앞이 아님")
        return
    was_ours = fg_is_ours()
    _place(h, job.x, job.y)
    fg = _u32.SetForegroundWindow(h)   # 바깥을 누르면 닫히게 (메뉴를 띄우는 스레드의 창이 앞이어야 함)
    _st["menu"] = m
    t = time.perf_counter()
    stacksample.set_stage("메뉴 떠 있음", pause=True)   # 사용자가 고르는 시간은 재지 않음 (하위 메뉴 채우기는 따로)
    try:
        cmd = shellops.win32gui.TrackPopupMenu(m.hmenu, win32con.TPM_RETURNCMD | win32con.TPM_RIGHTBUTTON,
                                               job.x, job.y, 0, h, None)
    finally:
        _st["menu"] = None
        _u32.PostMessageW(h, 0, 0, 0)   # WM_NULL
    job.timing["띄우기"] = (time.perf_counter() - t) * 1000
    stacksample.set_stage("고른 뒤")
    with _lock:
        if cmd:   # 리뷰 3: 메뉴는 닫혔고 명령 실행 중 — 'show' 와 구분 (다시 우클릭하면 EndMenu 없이 바로 4Dir 메뉴)
            _st["cur"] = ("invoke", time.perf_counter())
    fg_after = _u32.GetForegroundWindow()
    job.info_fg = "숨은 창" if fg_after == h else ("4Dir 창" if fg_after == job.owner else f"다른 창 0x{fg_after or 0:x}")
    if job.owner and fg_after == h and was_ours and _u32.IsWindow(job.owner):   # 리뷰 1: 띄우기 전 앞 창이 4Dir 였을 때만
        ok = _u32.SetForegroundWindow(job.owner)   # 숨은 창이 앞에 남지 않게 4Dir 창으로
        job.info_fg += f" → 4Dir 창으로 되돌림 {'됨' if ok else '실패'}"
    elif fg_after == h:
        job.info_fg += " (띄우기 전 앞 창이 4Dir 아님 → 안 되돌림)"
    log.info("메뉴 #%d 띄움 (앞으로=%s) 고른 id=%s · 닫힌 때 앞 창 %s", job.id, bool(fg), cmd, job.info_fg)
    ow = None
    if job.openwith is not None:
        ow = lambda app: bool(_ask_ui(lambda: job.openwith(app)))   # noqa: E731 — 화면 스레드에서 판단
    t = time.perf_counter()
    r = None
    if job.copy is not None and 0 < cmd < shellops.ShellMenu.ALT_BASE:
        verb = m.verb(cmd - 1).lower()
        if verb in ("copy", "cut"):   # 리뷰 2: 이 스레드가 클립보드 주인이 되지 않게 4Dir 이 화면 스레드에서 직접
            if _ask_ui(lambda: job.copy(verb == "cut"), 5.0):
                log.info("메뉴 #%d 윈도우 '%s' → 4Dir 가 직접 (화면 스레드)", job.id, verb)
                r = ("invoked", "4dir_" + verb)
            else:
                log.info("메뉴 #%d 윈도우 '%s' → 선택이 달라 윈도우가 그대로", job.id, verb)
    if r is None:
        r = shellops.ShellMenu.result(m, cmd, h, job.folder, job.x, job.y, openwith=ow)
    job.timing["실행"] = (time.perf_counter() - t) * 1000
    _finish(job, r)


def _finish(job, r, discarded=""):
    """해제(메뉴 스레드) + 끝 알림. 한 번만"""
    with _lock:
        if job.state == "done":
            return
        job.state = "done"
    if job.menu is not None and getattr(job, "keep0", None) is not None and win32api.GetCurrentThreadId() == _st["tid"]:
        try:   # v8: 메뉴가 닫힌 뒤·해제 전 (도우미가 아직 떠 있을 때)
            menukeep.after_build(job.keep0, f"#{job.id}")
        except Exception:
            log.exception("도우미 붙잡기 실패")
        job.keep0 = None
    if job.menu is not None:
        t = time.perf_counter()
        try:
            job.menu.close()
        except Exception:
            log.exception("메뉴 #%d 해제 실패", job.id)
        job.timing["해제"] = (time.perf_counter() - t) * 1000
        job.menu = None
    job.result = r
    if discarded:
        job.discarded = discarded
    if not job.diag:   # 시험 지적: 만들기 전에 끝난 작업도 로그 칸을 채움
        last = _st["last_build"]
        s_ = time.time() - last if last else 0
        rest = ("첫 우클릭" if not last else (f"{s_ / 60:.0f}분" if s_ >= 60 else f"{s_:.0f}초"))
        job.diag = f"안 만듦(디스크 확인·드라이브 없음) 쉼 {rest}"
    with _lock:
        if job in _live:
            _live.remove(job)
    if _st["watch_job"] is job:
        _watch_end()   # v3: 해제까지 잰 기록을 끝 알림 전에 job.stacks 에
    job.built.set()
    if job.on_done is not None:
        try:
            job.on_done(job)
        except Exception:
            log.exception("메뉴 끝 알림 실패")


def _test_delay(ms):
    """시험용 느린 셸 확장 흉내 — 파이썬 time.sleep 이 아니라 DLL 안에서 기다림 (느린 순간 기록이 그 DLL 을 잡는지)"""
    if _TEST_DELAY_DLL == "dwmapi":
        end = time.perf_counter() + ms / 1000
        f = ctypes.windll.dwmapi.DwmFlush
        while time.perf_counter() < end:
            if f() != 0:   # 화면 합성 꺼짐 등 → Sleep 으로
                ctypes.windll.kernel32.Sleep(max(1, int((end - time.perf_counter()) * 1000)))
    else:
        ctypes.windll.kernel32.Sleep(int(ms))


_LABEL = {"build": "만들기", "show": "띄우기·실행", "cancel": "해제", "keep": "도우미 미리 붙잡기"}


def _watch_begin(task):
    """작업 시작: 0.5초 뒤 표본 시작 예약 (그 안에 끝나면 기록 없음)"""
    try:
        job = task[1] if task[0] in ("build", "show", "cancel") else None
        what = _LABEL.get(task[0]) or task[2]
        _st["watch"] = stacksample.watch_here(f"메뉴 스레드 {what}" + (f" #{job.id}" if job else ""))
        _st["watch_job"] = job
        if job is None:
            stacksample.set_stage(what)
    except Exception:
        log.exception("느린 순간 기록 시작 실패")
        _st["watch"], _st["watch_job"] = None, None


def _watch_end():
    w, job = _st["watch"], _st["watch_job"]
    _st["watch"], _st["watch_job"] = None, None
    if w is None:
        return
    try:
        _watch_result(w.stop(), job, w.label)
    except Exception:
        log.exception("느린 순간 기록 끝내기 실패")


def _watch_result(s, job, label):
    if not s:
        return
    if job is not None:
        job.stacks.append(s)   # main._menu_done 이 '우클릭 #N 끝' 줄 다음에 남김
    else:
        log.info("%s %s", label, s["line"])
        for x in s["stacks"]:
            log.info("  %s", x)
    f = stacksample.ON_SLOW[0]
    if f is not None:
        try:
            f(s)
        except Exception:
            log.exception("느린 순간 알림 실패")


def _do_call(fn, what, owner, done, unblocked=False):
    h = _st["hwnd"]
    try:   # v6: 메뉴 만들기와 같게 끈 확장은 막은 채 (unblocked = 풀고)
        if unblocked:
            n = menublock.revoke_on_this_thread()
            if n or menublock.off_list():
                log.info("메뉴 스레드 %s — 끈 항목 막기 풀고 실행 (해제 %d개)", what, n)
        else:
            menublock.apply_on_this_thread()
    except Exception:
        log.exception("메뉴 스레드 %s 막기 준비 실패", what)
    h0 = menublock.thread_hits()
    if owner:
        rc = wt.RECT()
        if _u32.GetWindowRect(owner, ctypes.byref(rc)):
            _place(h, (rc.left + rc.right) // 2 - 200, (rc.top + rc.bottom) // 2 - 250)   # 속성 창 등이 4Dir 창 근처(같은 모니터)에 뜨게
    t = time.perf_counter()
    res, err = None, ""
    try:
        res = fn(h)
    except Exception as e:
        err = str(e) or type(e).__name__
        log.warning("메뉴 스레드 %s 실패: %s", what, err)
    hits = menublock.hits_since(h0)
    log.info("메뉴 스레드 %s %.0fms%s", what, (time.perf_counter() - t) * 1000,
             (" · 막힘 " + ", ".join(f"{n} {k}번" for n, k in hits.items())) if hits else "")
    if done is not None:
        _post_ui(lambda: done(res, err))
