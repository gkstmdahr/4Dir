# -*- coding: utf-8 -*-
"""menuwarm v3 (0.9.171 빌드 2: 데우기 스레드에도 끈 오른쪽 메뉴 항목 막기(menublock) — 실제 메뉴와 같게, 끈 확장은 안 불림) · v2 (리뷰: 기다리는 줄 최근 4개 · 동기화 아닌 폴더는 3초 넘기 두 번 연속일 때만 slow · 초기화 실패·예외 때 상태 되돌림) · v1 (0.9.170, 12/5 중국 사용자 0.9.169 보고 — OneDrive 폴더 첫 우클릭 11.7초)
로그로 본 것: 다른 프로그램 셸 확장 21개는 따로 재면 합 0.4초. 느린 건 'OneDrive 폴더 + 그 폴더 첫 우클릭' (같은 폴더 두 번째는 0.3~1.6초).

1) 미리 데우기: 동기화(OneDrive 등) 폴더를 열면 뒤 스레드(낮은 우선순위)가 그 폴더 항목(폴더 1개·파일 1개)의
   윈도우 우클릭 메뉴를 한 번 만들어 보고 버림 → 사용자가 누를 때는 이미 한 번 불린 상태.
2) 4Dir 메뉴 먼저: 데우기가 아직 안 끝난 폴더, 또는 이번에 켠 동안 윈도우 메뉴가 SLOW_MS 넘게 걸린 폴더는
   부르는 쪽(main.context_menu)이 4Dir 메뉴를 바로 띄우고 윈도우 메뉴는 '윈도우 메뉴 전체 보기' 로.
상태(폴더마다): 'wait'(데우기 줄 섬) · 'warming' · 'done' · 'slow'.  한 번 켠 동안만 기억.
"""
import logging
import os
import threading
import time

VERSION = "menuwarm v3"
log = logging.getLogger("QE.warm")
SLOW_MS = 3000        # 진짜 우클릭 메뉴가 이보다 오래 걸린 폴더는 다음부터 4Dir 메뉴 먼저
STUCK_S = 30          # 데우기 하나가 이보다 오래 안 끝나면 막힌 것으로 보고 로그 (그 폴더는 계속 4Dir 메뉴 먼저)
_lock = threading.Lock()
_state = {}           # 폴더 키 → 상태
_pending = []        # 기다리는 데우기 [(folder, [이름…])] — 최근 PENDING_MAX 개 (여러 칸·탭이 다른 동기화 폴더를 열어도)
PENDING_MAX = 4
_slow_once = set()   # 동기화 아닌 폴더: 3초 넘은 적 한 번 (두 번 연속이면 slow)
_worker = {"on": False, "folder": None, "t": 0.0}


def key(folder):
    return os.path.normcase(os.path.normpath(folder or ""))


def state(folder):
    return _state.get(key(folder))


def need_quick(folder):
    """True = 이 폴더는 윈도우 메뉴가 오래 걸릴 수 있음 → 4Dir 메뉴 먼저"""
    return _state.get(key(folder)) in ("wait", "warming", "slow")


def request(folder, names):
    """동기화 폴더를 열었을 때 부름 (메인 스레드). names = 데울 항목 이름 (폴더 하나·파일 하나 정도)"""
    if not folder or not names:
        return False
    k = key(folder)
    with _lock:
        if k in _state:
            return False
        _state[k] = "wait"
        _pending.append((folder, list(names)[:2]))
        while len(_pending) > PENDING_MAX:
            old = _pending.pop(0)
            if _state.get(key(old[0])) == "wait":
                del _state[key(old[0])]   # 안 데운 채 밀려남 → 다시 열면 그때 데움
        if _worker["on"]:
            busy = time.time() - _worker["t"]
            if busy > STUCK_S:
                log.warning("메뉴 데우기 %.0f초째 안 끝남 (%s) — 새 폴더는 기다림, 그동안 4Dir 메뉴 먼저", busy, _worker["folder"])
            return True
        _worker["on"] = True
    threading.Thread(target=_run, daemon=True, name="menu-warm").start()
    return True


def mark(folder, ms, synced=True):
    """진짜 윈도우 우클릭 메뉴를 띄운 뒤 부름: 걸린 시간으로 그 폴더 상태를 정함.
    synced=False(동기화 아닌 폴더): 켠 뒤 첫 메뉴는 DLL 올리느라 느리기 쉬움 → 3초 넘기 두 번 연속일 때만 slow"""
    k = key(folder)
    with _lock:
        old = _state.get(k)
        if ms >= SLOW_MS and not synced and k not in _slow_once and old != "slow":
            _slow_once.add(k)
        elif ms >= SLOW_MS:
            _state[k] = "slow"
        else:
            _slow_once.discard(k)
            if old is not None:
                _state[k] = "done"
        new = _state.get(k)
    if old != new:
        log.info("우클릭 메뉴 %.0fms → 폴더 상태 %s → %s: %s", ms, old, new, folder)


def _run():
    co = False
    k = None
    try:
        import pythoncom
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        co = True
        try:
            import win32api
            win32api.SetThreadPriority(win32api.GetCurrentThread(), -1)   # THREAD_PRIORITY_BELOW_NORMAL
        except Exception:
            pass
        while True:
            with _lock:
                job = _pending.pop() if _pending else None   # 마지막에 연 폴더부터
                if job is None:
                    _worker["on"] = False
                    return
                folder, names = job
                k = key(folder)
                if _state.get(k) != "wait":
                    continue
                _state[k] = "warming"
                _worker["folder"], _worker["t"] = folder, time.time()
            t0 = time.perf_counter()
            parts = []
            try:   # v3: 끈 항목은 데우기에서도 안 부름 (목록이 바뀌었으면 다시 등록)
                import menublock
                blk = menublock.apply_on_this_thread()
                if blk:
                    parts.append(f"막은 확장 {len(blk)}개")
            except Exception:
                log.exception("메뉴 데우기 끈 항목 막기 실패")
            for n in names:
                t1 = time.perf_counter()
                try:
                    cnt = warm_one(folder, n)
                    parts.append(f"{n} {(time.perf_counter() - t1) * 1000:.0f}ms 항목 {cnt}")
                except Exception as e:
                    parts.append(f"{n} {(time.perf_counter() - t1) * 1000:.0f}ms 실패 {str(e)[:120]}")
            ms = (time.perf_counter() - t0) * 1000
            with _lock:
                if _state.get(k) == "warming":
                    _state[k] = "done"
            log.info("메뉴 데우기 %.0fms %s · %s", ms, folder, " / ".join(parts))
    except Exception:
        log.exception("메뉴 데우기 스레드 실패")
        with _lock:
            _worker["on"] = False
            if k is not None and _state.get(k) == "warming":
                del _state[k]   # 4Dir 메뉴 먼저에 머물지 않게
            for f, _n in _pending:
                if _state.get(key(f)) == "wait":
                    del _state[key(f)]
            _pending.clear()
    finally:
        if co:
            try:
                import menublock
                menublock.revoke_on_this_thread()
            except Exception:
                log.exception("메뉴 데우기 막기 해제 실패")
            pythoncom.CoUninitialize()


def warm_one(folder, name):
    """folder 안 name 항목의 윈도우 우클릭 메뉴를 만들고(QueryContextMenu) 바로 버림. 반환: 메뉴 항목 수"""
    import win32gui
    from win32com.shell import shell
    desk = shell.SHGetDesktopFolder()
    pidl_parent = shell.SHParseDisplayName(folder, 0)[0]
    pidl_item = shell.SHParseDisplayName(os.path.join(folder, name), 0)[0]
    sf = desk.BindToObject(pidl_parent, None, shell.IID_IShellFolder)
    child = pidl_item[len(pidl_parent):]
    cm = sf.GetUIObjectOf(0, [child], shell.IID_IContextMenu, 0)[1]
    hm = win32gui.CreatePopupMenu()
    try:
        cm.QueryContextMenu(hm, 0, 1, 0x7FFF, 0x14)   # CMF_NORMAL | CMF_EXPLORE | CMF_CANRENAME (4Dir 우클릭과 같게)
        return win32gui.GetMenuItemCount(hm)
    finally:
        win32gui.DestroyMenu(hm)
        cm = sf = None
