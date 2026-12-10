# -*- coding: utf-8 -*-
"""4Dir 윈도우 셸 연동 부품.

맥스 안전 원칙:
- 파일/일반 폴더 아이콘·종류 이름은 SHGFI_USEFILEATTRIBUTES 로 '확장자만' 보고 가져온다 (파일을 열지 않음 → 썸네일/아이콘 핸들러 호출 없음).
- 실제 대상을 읽는 아이콘은 드라이브와 특수 폴더(바탕 화면·문서 등)뿐, 작업 스레드에서 시간 제한을 두고 읽는다.
- 우클릭 셸 메뉴는 사용자가 누를 때만 만든다.
- 파일 복사/이동/삭제는 윈도우 기본 SHFileOperation (진행창·휴지통·되돌리기 지원), 별도 스레드에서 실행.
"""
import os
import re
import logging
from i18n import T   # 화면 문구 번역
import threading
import time
import ctypes
import struct
import subprocess
import functools
import winreg

from PySide6 import QtGui
from win32com.shell import shell, shellcon
import win32con
import win32gui

log = logging.getLogger("QE.shell")

FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_NORMAL = 0x80

# ---------------------------------------------------------------- 시스템 아이콘 목록 (크기별)
_IMAGELIST_IID = None
_imagelists = {}          # shil -> IImageList 포인터
_SHIL = {16: 1, 32: 0, 48: 2, 256: 4}   # SHIL_SMALL, SHIL_LARGE, SHIL_EXTRALARGE, SHIL_JUMBO


def _shil_for(size):
    for s in (16, 32, 48, 256):
        if size <= s:
            return s
    return 256


def _imagelist(px):
    """IImageList 포인터 (shell32 #727 SHGetImageList)"""
    global _IMAGELIST_IID
    if px in _imagelists:
        return _imagelists[px]
    if _IMAGELIST_IID is None:
        _IMAGELIST_IID = _guid("{46EB5926-582E-4017-9FDF-E8998DAA0950}")
    f = ctypes.windll.shell32[727]
    f.argtypes = [ctypes.c_int, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    f.restype = ctypes.c_long
    p = ctypes.c_void_p()
    hr = f(_SHIL[px], ctypes.byref(_IMAGELIST_IID), ctypes.byref(p))
    _imagelists[px] = p.value if hr >= 0 else None
    if hr < 0:
        log.warning("SHGetImageList(%d) 실패 hr=0x%08X", px, hr & 0xFFFFFFFF)
    return _imagelists[px]


_icon_by_idx = {}         # (sysidx, px) -> QIcon


def icon_by_index(idx, size=16):
    """시스템 아이콘 번호 → QIcon (GUI 스레드에서만)"""
    px = _shil_for(size)
    key = (idx, px)
    if key in _icon_by_idx:
        return _icon_by_idx[key]
    icon = QtGui.QIcon()
    il = _imagelist(px)
    if il and idx is not None and idx >= 0:
        h = ctypes.c_void_p()
        # IImageList::GetIcon (vtable 10), ILD_TRANSPARENT=1
        if _com(il, 10, [ctypes.c_int, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], idx, 1, ctypes.byref(h)) >= 0 and h.value:
            icon = QtGui.QIcon(QtGui.QPixmap.fromImage(QtGui.QImage.fromHICON(h.value)))
            win32gui.DestroyIcon(h.value)
    _icon_by_idx[key] = icon
    return icon


# ---------------------------------------------------------------- 확장자 기준 아이콘/종류 (파일을 열지 않음)
_ext_info = {}            # key -> (sysidx, 종류이름)


def _ext_key(name, is_dir):
    if is_dir:
        return "<dir>"
    ext = os.path.splitext(name)[1].lower()
    return ext or "<noext>"


def _query(key):
    if key == "<dir>":
        fake, attr = "folder", FILE_ATTRIBUTE_DIRECTORY
    elif key == "<noext>":
        fake, attr = "file", FILE_ATTRIBUTE_NORMAL
    else:
        fake, attr = "file" + key, FILE_ATTRIBUTE_NORMAL
    flags = shellcon.SHGFI_USEFILEATTRIBUTES | shellcon.SHGFI_SYSICONINDEX | shellcon.SHGFI_TYPENAME
    idx, tname = -1, ""
    try:
        ret, info = shell.SHGetFileInfo(fake, attr, flags)
        _h, idx, _a, _d, tname = info
    except Exception:
        log.exception("SHGetFileInfo 실패 key=%s", key)
    _ext_info[key] = (idx, tname or (key.lstrip(".").upper() + T(" 파일") if key.startswith(".") else ""))


def ext_index(name, is_dir):
    key = _ext_key(name, is_dir)
    if key not in _ext_info:
        _query(key)
    return _ext_info[key][0]


def icon_for(name, is_dir, size=16, sysidx=None):
    return icon_by_index(sysidx if sysidx is not None else ext_index(name, is_dir), size)


def type_for(name, is_dir):
    key = _ext_key(name, is_dir)
    if key not in _ext_info:
        _query(key)
    return _ext_info[key][1]


# ---------------------------------------------------------------- 드라이브·특수 폴더 (실제 대상 읽음 → 작업 스레드 전용)
_KNOWN = [  # (FOLDERID, 기본 이름, User Shell Folders 값 이름)
    ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "바탕 화면", "Desktop"),
    ("{374DE290-123F-4565-9164-39C4925E467B}", "다운로드", "{374DE290-123F-4565-9164-39C4925E467B}"),
    ("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "문서", "Personal"),
    ("{33E28130-4E1E-4676-835A-98395C3BC3BB}", "사진", "My Pictures"),
    ("{18989B1D-99B5-455B-841C-AB7C74E4DDFC}", "동영상", "My Video"),
    ("{4BD8D571-6D19-48D3-BE97-422220080E43}", "음악", "My Music"),
]


def _user_shell_folder(name):
    """레지스트리의 현재 위치 (HKCU ...\\User Shell Folders) — 매번 읽음. 없으면 ''"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            return os.path.expandvars(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return ""


def known_folders():
    """[(이름, 경로)] — 리디렉션된 실제 경로 (예: 다운로드 = E:\\Downloads).
    v0.9.55: 레지스트리를 먼저 매번 읽음 — SHGetKnownFolderPath 는 프로세스 안에 위치를 기억해서, 4Dir 가 켜진 뒤
    다른 프로그램이 위치를 바꾸면 옛 위치를 계속 줌(10/21 실측: 다운로드가 바탕 화면으로 잘못 가 있던 때 켠 4Dir 가
    고친 뒤에도 '내 PC'에 바탕 화면 두 개). 레지스트리 값이 없을 때만 SHGetKnownFolderPath"""
    out = []
    f = ctypes.windll.shell32.SHGetKnownFolderPath
    f.argtypes = [ctypes.POINTER(_GUID), ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    for gid, label, regname in _KNOWN:
        fp = _user_shell_folder(regname)
        if not fp:
            p = ctypes.c_wchar_p()
            if f(ctypes.byref(_guid(gid)), 0, None, ctypes.byref(p)) >= 0 and p.value:
                fp = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
        if fp:
            out.append((label, fp))
    return out


def _net_remote(letter):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Network\\" + letter[0]) as k:
            return winreg.QueryValueEx(k, "RemotePath")[0]
    except OSError:
        return ""


def real_info(path, timeout=2.0):
    """(표시이름, 시스템아이콘번호) — 드라이브/특수폴더용. 작업 스레드에서 호출. 응답 없으면 (대체이름, None)"""
    box = {}

    def run():
        import pythoncom
        pythoncom.CoInitialize()
        try:
            _r, info = shell.SHGetFileInfo(path, 0, shellcon.SHGFI_SYSICONINDEX | shellcon.SHGFI_DISPLAYNAME)
            box["v"] = (info[3], info[1])
        except Exception as e:
            box["e"] = e
        finally:
            pythoncom.CoUninitialize()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(timeout)
    if "v" in box:
        return box["v"]
    fallback = path
    if len(path) <= 3 and path[1:2] == ":":
        remote = _net_remote(path)
        fallback = f"{os.path.basename(remote.rstrip(chr(92))) or remote} ({path[:2]})" if remote else f"({path[:2]})"
    log.warning("대상 정보 응답 없음/실패 %s (%s) → %s", path, box.get("e", "시간 초과"), fallback)
    return fallback, None


# ---------------------------------------------------------------- 정렬 (탐색기와 같은 자연 정렬)
_StrCmpLogicalW = ctypes.windll.shlwapi.StrCmpLogicalW
_StrCmpLogicalW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
_StrCmpLogicalW.restype = ctypes.c_int
natural_key = functools.cmp_to_key(_StrCmpLogicalW)


# ---------------------------------------------------------------- 파일 작업
FO_NAMES = {shellcon.FO_COPY: "copy", shellcon.FO_MOVE: "move",
            shellcon.FO_DELETE: "delete", shellcon.FO_RENAME: "rename"}


# ---- 복사 대기열 (빌드 20, 사용자 11/5 '추천 5개 다' — 여러 복사가 동시에 돌면 서로 느려짐)
# 복사·이동은 한 줄로 세워 하나씩 (지우기·이름 바꾸기는 바로). 지금 것은 윈도우 진행 창에서 멈춤·취소, 기다리는 것은 4Dir 에서 취소·대기열 멈춤
QUEUE = {"running": None, "pending": [], "paused": False, "seq": 0}
_qcv = threading.Condition()
_qthread = [None]
on_queue_change = [lambda: None]   # main 이 끼움 (작업 스레드에서 불림 → 신호로 화면에)


def _qchanged():
    try:
        on_queue_change[0]()
    except Exception:
        log.exception("대기열 알림 실패")


def _queue_worker():
    while True:
        with _qcv:
            while not QUEUE["pending"] or QUEUE["paused"]:
                _qcv.wait()
            job = QUEUE["pending"].pop(0)
            QUEUE["running"] = job
        _qchanged()
        log.info("대기열: 시작 #%d %s (남은 %d)", job["id"], job["desc"], len(QUEUE["pending"]))
        try:
            job["run"]()
        finally:
            with _qcv:
                QUEUE["running"] = None
            _qchanged()


def queue_cancel(job_id):
    """기다리는 작업 취소 (이미 시작한 것은 윈도우 진행 창의 취소로)"""
    with _qcv:
        before = len(QUEUE["pending"])
        QUEUE["pending"] = [j for j in QUEUE["pending"] if j["id"] != job_id]
        hit = len(QUEUE["pending"]) != before
    if hit:
        log.info("대기열: 취소 #%d", job_id)
        _qchanged()
    return hit


def queue_pause(on):
    with _qcv:
        QUEUE["paused"] = bool(on)
        _qcv.notify_all()
    log.info("대기열: %s", "멈춤 (지금 것 다음부터)" if on else "이어서")
    _qchanged()


def _enqueue(desc, run):
    with _qcv:
        QUEUE["seq"] += 1
        job = {"id": QUEUE["seq"], "desc": desc, "run": run, "t": time.time()}
        QUEUE["pending"].append(job)
        if _qthread[0] is None:
            _qthread[0] = threading.Thread(target=_queue_worker, daemon=True, name="copy-queue")
            _qthread[0].start()
        busy = QUEUE["running"] is not None or len(QUEUE["pending"]) > 1 or QUEUE["paused"]
        _qcv.notify_all()
    if busy:
        log.info("대기열: 기다림 #%d %s", job["id"], desc)
    _qchanged()
    return job["id"]


def _watch_op_window(stop):
    """0.9.175 빌드 7 (사용자 12/10 '파일 바꾸기 또는 건너뛰기 창을 못 봤다 — 최상단으로 안 올라옴'):
    윈도우 진행 창(OperationStatusWindow)은 주인 창이 없어 4Dir '항상 위'·앞에 있는 탐색기 뒤에 깔림.
    작업 도는 동안만 0.3초마다 이 프로세스의 진행 창을 보고, 제목에 % 가 없는 확인·오류 상태(처음 제목 '진행률' 제외)면
    맨 위로 올리고(활성화 없이) 작업 표시줄 깜빡임, 진행 중으로 돌아오면 맨 위 풂."""
    import win32process
    pid = os.getpid()
    first, up = {}, set()
    while not stop.wait(0.3):
        try:
            hs = []
            win32gui.EnumWindows(lambda h, _: hs.append(h) if win32gui.GetClassName(h) == "OperationStatusWindow"
                                 and win32process.GetWindowThreadProcessId(h)[1] == pid else None, None)
            for h in hs:
                t = win32gui.GetWindowText(h)
                first.setdefault(h, t)
                ask = win32gui.IsWindowVisible(h) and t != first[h] and "%" not in t
                if ask and h not in up:
                    win32gui.SetWindowPos(h, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                                          win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
                    try:
                        win32gui.FlashWindowEx(h, win32con.FLASHW_ALL | win32con.FLASHW_TIMERNOFG, 0, 0)
                    except Exception:
                        pass
                    up.add(h)
                    log.info("파일작업 확인 창 맨 위로: %r", t)
                elif not ask and h in up and win32gui.IsWindow(h):
                    win32gui.SetWindowPos(h, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
                                          win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
                    up.discard(h)
                    log.info("파일작업 확인 끝 → 맨 위 풂: %r", t)
        except Exception:
            log.exception("진행 창 살피기 실패")
            return


def file_op(hwnd, func, srcs, dst=None, flags=0, done=None):
    """SHFileOperation 을 별도 스레드에서 실행 (UI 멈춤 방지). done(result, aborted) 콜백은 작업 스레드에서 호출됨.
    빌드 20: 복사·이동은 대기열(하나씩), 지우기·이름 바꾸기는 바로"""
    srcs = [os.path.normpath(s) for s in srcs]

    def run():
        name = FO_NAMES.get(func, str(func))
        log.info("파일작업 시작 %s n=%d dst=%s flags=0x%x first=%s", name, len(srcs), dst, flags, srcs[:1])
        res, aborted = -1, False
        stop = threading.Event()
        threading.Thread(target=_watch_op_window, args=(stop,), daemon=True, name="op-window").start()
        try:
            res, aborted = shell.SHFileOperation((hwnd, func, "\0".join(srcs), dst, flags))
        except Exception:
            log.exception("SHFileOperation 예외")
        finally:
            stop.set()
        log.info("파일작업 끝 %s result=%s aborted=%s", name, res, aborted)
        if done:
            try:
                done(res, aborted)
            except Exception:
                log.exception("file_op done 콜백 예외")

    if func in (shellcon.FO_COPY, shellcon.FO_MOVE):
        nm = T("{0} 외 {1}개").format(os.path.basename(srcs[0]), len(srcs) - 1) if len(srcs) > 1 else os.path.basename(srcs[0])
        _enqueue(T("이동: {0} → {1}" if func == shellcon.FO_MOVE else "복사: {0} → {1}").format(nm, dst), run)   # 0.9.109 빌드 3: 10개 언어
        return
    threading.Thread(target=run, daemon=True).start()


def copy_or_move(hwnd, srcs, dst_dir, move, done=None):
    flags = shellcon.FOF_ALLOWUNDO
    # 같은 폴더에 붙여넣기 = 탐색기처럼 '- 복사본' 으로 이름 바꿔 복사
    if not move and any(os.path.normcase(os.path.dirname(os.path.normpath(s))) == os.path.normcase(os.path.normpath(dst_dir)) for s in srcs):
        flags |= shellcon.FOF_RENAMEONCOLLISION
    if move:
        srcs = [s for s in srcs if os.path.normcase(os.path.dirname(os.path.normpath(s))) != os.path.normcase(os.path.normpath(dst_dir))]
        if not srcs:
            log.info("이동 생략: 같은 폴더")
            return
    file_op(hwnd, shellcon.FO_MOVE if move else shellcon.FO_COPY, srcs, dst_dir, flags, done)


def delete(hwnd, srcs, permanent=False, done=None, silent=False):
    flags = 0 if permanent else shellcon.FOF_ALLOWUNDO
    if silent:   # 되돌리기로 방금 만든 빈 폴더 지울 때 (휴지통, 묻지 않음)
        flags |= shellcon.FOF_NOCONFIRMATION
    file_op(hwnd, shellcon.FO_DELETE, srcs, None, flags, done)


def restore_from_recycle(paths):
    """휴지통에 버린 것을 원래 자리로 (탐색기의 Ctrl+Z 삭제 되돌리기와 같은 '복원' 동사). (복원한 경로, 못 찾은 경로)
    같은 경로가 여러 번 버려졌으면 가장 최근 것. 작업 스레드에서 부름(휴지통 훑기 수 초)."""
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    want = {os.path.normcase(os.path.normpath(p)): p for p in paths}
    best = {}
    t0 = time.time()
    try:
        rb = win32com.client.Dispatch("Shell.Application").NameSpace(10)
        for it in rb.Items():
            try:
                frm = it.ExtendedProperty("System.Recycle.DeletedFrom") or ""
                fn = it.ExtendedProperty("System.FileName") or it.Name
                when = str(it.ExtendedProperty("System.Recycle.DateDeleted") or "")
            except Exception:
                continue
            k = os.path.normcase(os.path.normpath(os.path.join(frm, fn)))
            if k in want and (k not in best or when > best[k][0]):
                best[k] = (when, it)
        done = []
        for k, (_w, it) in best.items():
            if os.path.exists(want[k]):
                log.warning("복원 건너뜀(같은 이름이 이미 있음) %s", want[k])
                continue
            it.InvokeVerb("undelete")
            done.append(want[k])
        miss = [p for k, p in want.items() if p not in done]
        log.info("휴지통 복원 %d개, 못 찾음 %d개 (%.0fms)", len(done), len(miss), (time.time() - t0) * 1000)
        return done, miss
    except Exception:
        log.exception("휴지통 복원 실패")
        return [], list(paths)
    finally:
        pythoncom.CoUninitialize()


# ---------------------------------------------------------------- 클립보드 (탐색기와 호환)
DROPEFFECT_COPY, DROPEFFECT_MOVE = 1, 2
_PDE_MIME = 'application/x-qt-windows-mime;value="Preferred DropEffect"'


_CLIP_SEQ = [0]   # 우리가 복사한 직후 윈도우 클립보드 순번 (붙여넣기 때 다른 프로그램이 바꿨는지 비교)


def clipboard_info():
    """진단용: 윈도우 클립보드 순번·파일(CF_HDROP) 있음·마지막에 바꾼 프로그램·형식 몇 개 (10/8 붙여넣기 안 됨 간헐 — 원인 확정용)"""
    u = ctypes.windll.user32
    info = {"seq": u.GetClipboardSequenceNumber(), "files": bool(u.IsClipboardFormatAvailable(15)), "owner": "?", "formats": []}
    try:
        h = u.GetClipboardOwner()
        if h:
            pid = _wt.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            info["owner"] = "4Dir" if pid.value == os.getpid() else _proc_name(pid.value)
        else:
            info["owner"] = "(없음)"
        u.GetClipboardFormatNameW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_int]
        f, n = 0, 0
        if u.OpenClipboard(None):
            try:
                while n < 12:
                    f = u.EnumClipboardFormats(f)
                    if not f:
                        break
                    b = ctypes.create_unicode_buffer(64)
                    info["formats"].append(b.value if u.GetClipboardFormatNameW(f, b, 64) else str(f))
                    n += 1
            finally:
                u.CloseClipboard()
        else:
            info["formats"] = ["(열기 실패 — 다른 프로그램이 잡고 있음)"]
    except Exception as ex:
        info["err"] = str(ex)
    return info


def _proc_name(pid):
    k = ctypes.windll.kernel32
    ph = k.OpenProcess(0x1000, False, pid)
    if not ph:
        return f"pid {pid}"
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = _wt.DWORD(520)
        return os.path.basename(buf.value) if k.QueryFullProcessImageNameW(ph, 0, buf, ctypes.byref(n)) else f"pid {pid}"
    finally:
        k.CloseHandle(ph)


def _set_clipboard_qt(paths, cut):
    """예전 방식(Qt 자료): 파일 목록(CF_HDROP)+주소(URL) 형식뿐 — 윈도우 셸 방식이 실패할 때만"""
    from PySide6 import QtCore
    md = QtCore.QMimeData()
    md.setUrls([QtCore.QUrl.fromLocalFile(p) for p in paths])
    md.setData(_PDE_MIME, QtCore.QByteArray((DROPEFFECT_MOVE if cut else DROPEFFECT_COPY).to_bytes(4, "little")))
    QtGui.QGuiApplication.clipboard().setMimeData(md)


def _set_hglobal(do, cf, data, what):
    """자료 객체 do 에 형식 cf 의 메모리 자료를 넣음 (IDataObject::SetData, fRelease=TRUE → 자료 객체가 메모리 해제)"""
    k32 = ctypes.windll.kernel32
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = k32.GlobalFree.argtypes = [ctypes.c_void_p]
    hg = k32.GlobalAlloc(0x0042, len(data))   # GMEM_MOVEABLE | GMEM_ZEROINIT
    ctypes.memmove(k32.GlobalLock(hg), data, len(data))
    k32.GlobalUnlock(hg)
    fe = _FORMATETC(cf, None, 1, -1, 1)   # DVASPECT_CONTENT, TYMED_HGLOBAL
    sm = _STGMEDIUM(1, hg, None)
    hr = _com(do.value, 7, [ctypes.POINTER(_FORMATETC), ctypes.POINTER(_STGMEDIUM), _wt.BOOL],
              ctypes.byref(fe), ctypes.byref(sm), True)
    if hr < 0:
        k32.GlobalFree(hg)
    _check(hr, what)


def _set_clipboard_shell(paths, cut):
    """윈도우 탐색기와 같은 방식 (v0.9.53): 셸이 만든 파일 자료 객체를 그대로 클립보드에.
    → Shell IDList Array·FileNameW·FileContents 등 탐색기와 같은 형식 (10/21 사용자: 4Dir 에서 복사한 apk 가
    다른 프로그램에 안 붙음, 탐색기 복사는 됨 — 형식 비교로 원인 확정). 같은 폴더면 그 폴더의 GetUIObjectOf
    (탐색기와 동일), 여러 폴더(검색 결과)면 SHCreateDataObject(바탕화면 기준 전체 경로). 잘라내기 표시는 SetData."""
    pidls, kids, psf, do = [], [], ctypes.c_void_p(), ctypes.c_void_p()
    try:
        for p in paths:
            pidls.append(_parse(os.path.normpath(p)))
        same = len({os.path.dirname(os.path.normcase(os.path.normpath(p))) for p in paths}) == 1
        if same:
            for i, pidl in enumerate(pidls):
                sf, child = ctypes.c_void_p(), ctypes.c_void_p()
                _check(_shell32.SHBindToParent(pidl, ctypes.byref(IID_IShellFolder), ctypes.byref(sf), ctypes.byref(child)), "상위폴더")
                kids.append(child.value)
                if i == 0:
                    psf = sf
                else:
                    _release(sf.value)
            arr = (ctypes.c_void_p * len(kids))(*kids)
            _check(_com(psf.value, 10, [_wt.HWND, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(_GUID),
                                        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                        None, len(kids), arr, ctypes.byref(IID_IDataObject), None, ctypes.byref(do)), "GetUIObjectOf(자료)")
        else:
            arr = (ctypes.c_void_p * len(pidls))(*[x.value for x in pidls])
            _check(_shell32.SHCreateDataObject(None, len(pidls), arr, None, ctypes.byref(IID_IDataObject), ctypes.byref(do)),
                   "SHCreateDataObject")
            # 바탕화면 기준 자료 객체는 파일 목록(CF_HDROP)을 안 만듦(실측) → 직접 넣음 (DROPFILES, 유니코드)
            body = ("\0".join(os.path.normpath(p) for p in paths) + "\0\0").encode("utf-16-le")
            _set_hglobal(do, 15, struct.pack("<IiiII", 20, 0, 0, 0, 1) + body, "SetData(CF_HDROP)")
            # 셸 항목 목록(Shell IDList Array = CIDA): 부모 = 바탕화면(빈 목록), 항목 = 전체 경로 항목
            items = [ctypes.string_at(x.value, _shell32.ILGetSize(x)) for x in pidls]
            head = 4 * (len(items) + 2)
            offs, cur = [head], head + 2
            for it in items:
                offs.append(cur)
                cur += len(it)
            cida = struct.pack(f"<{len(items) + 2}I", len(items), *offs) + b"\0\0" + b"".join(items)
            _set_hglobal(do, ctypes.windll.user32.RegisterClipboardFormatW("Shell IDList Array"), cida, "SetData(Shell IDList Array)")
        # 잘라내기/복사 표시 (Preferred DropEffect, DWORD) — 탐색기 붙여넣기가 이걸 보고 이동/복사를 정함
        _set_hglobal(do, ctypes.windll.user32.RegisterClipboardFormatW("Preferred DropEffect"),
                     struct.pack("<I", DROPEFFECT_MOVE if cut else DROPEFFECT_COPY), "SetData(Preferred DropEffect)")
        _check(_ole32.OleSetClipboard(do), "OleSetClipboard")   # 클립보드가 참조를 따로 잡음
    finally:
        _release(do.value)
        _release(psf.value)
        for x in pidls:
            _ole32.CoTaskMemFree(x)


def set_clipboard(paths, cut):
    try:
        _set_clipboard_shell(paths, cut)
        how = "탐색기 방식"
    except Exception as ex:
        log.warning("클립보드 탐색기 방식 실패 → 예전 방식: %s", ex)
        _set_clipboard_qt(paths, cut)
        how = "예전 방식"
    info = clipboard_info()
    _CLIP_SEQ[0] = info["seq"]
    if info["files"] and info["owner"] == "4Dir":
        log.info("클립보드 %s n=%d %s (윈도우 확인: 파일 있음, 순번 %d)", "잘라내기" if cut else "복사", len(paths), how, info["seq"])
    else:   # 윈도우 클립보드에 안 들어감 — 다른 프로그램이 잡고 있었거나 바로 덮어씀
        log.warning("클립보드 %s n=%d 실패? 윈도우 확인: %s", "잘라내기" if cut else "복사", len(paths), info)
    return info["files"]


def get_clipboard():
    """(경로목록, 잘라내기여부)"""
    md = QtGui.QGuiApplication.clipboard().mimeData()
    if md is None or not md.hasUrls():
        return [], False
    paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
    cut = False
    if md.hasFormat(_PDE_MIME):
        b = bytes(md.data(_PDE_MIME))
        if len(b) >= 4:
            cut = bool(int.from_bytes(b[:4], "little") & DROPEFFECT_MOVE)
    return paths, cut


# ---------------------------------------------------------------- 윈도우 11 새 메뉴에만 있는 기능 (v0.9.54)
# 4Dir 우클릭은 윈도우 클래식 메뉴라 윈도우 11 의 '압축·즐겨찾기에 고정·경로로 복사·터미널에서 열기'가 안 보임(사용자 제보)
TAR_EXE = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe")   # 윈도우 내장 bsdtar(libarchive) — 윈도우 11 압축과 같은 엔진
_ARC_OPTS = {"zip": ["--options", "zip:hdrcharset=UTF-8"],   # 없으면 한글 이름이 CP949 로 들어감(실측)
             "7z": [], "tar": ["--options", "hdrcharset=UTF-8"]}


def compress(folder, names, fmt):
    """folder 안의 names 를 <첫 항목 이름>.<fmt> 로 압축 (같은 이름 있으면 ' (2)'). 반환 (만든 경로, 걸린 초). 실패 시 OSError"""
    t0 = time.time()
    first = names[0]
    stem = os.path.splitext(first)[0] if os.path.isfile(os.path.join(folder, first)) else first
    out, i = os.path.join(folder, f"{stem}.{fmt}"), 2
    while os.path.exists(out):
        out, i = os.path.join(folder, f"{stem} ({i}).{fmt}"), i + 1
    log.info("압축 시작 %s ← %d개 %s (%s)", out, len(names), names[:5], fmt)
    if os.path.exists(TAR_EXE):
        r = subprocess.run([TAR_EXE, *_ARC_OPTS[fmt], "-a", "-c", "-f", out, "--", *names], cwd=folder,
                           capture_output=True, creationflags=0x08000000)   # CREATE_NO_WINDOW
        if r.returncode != 0:
            err = (r.stderr or b"").decode("mbcs", "replace").strip()
            if os.path.exists(out):
                os.remove(out)
            log.warning("압축 실패 rc=%d %s", r.returncode, err[:500])
            raise OSError(err.splitlines()[0] if err else f"tar rc={r.returncode}")   # 첫 줄 = 어떤 파일이 왜 실패했는지
    elif fmt == "zip":   # tar.exe 없는 윈도우(1803 이전) → 파이썬 zip
        import zipfile
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for nm in names:
                p = os.path.join(folder, nm)
                if os.path.isdir(p):
                    for a, _, fs in os.walk(p):
                        for f in fs:
                            z.write(os.path.join(a, f), os.path.relpath(os.path.join(a, f), folder))
                else:
                    z.write(p, nm)
    else:
        raise OSError(T("이 윈도우에는 압축 도구(tar.exe)가 없습니다"))
    sec = time.time() - t0
    log.info("압축 완료 %s %.1fMB %.1f초", out, os.path.getsize(out) / 1048576, sec)
    return out, sec


def link_target(lnk):
    """바로 가기(.lnk)의 대상 경로 (v0.9.55). 찾아다니기(Resolve) 안 함 — 적힌 경로만 읽음(빠름, 창 안 뜸).
    경로가 없는 특수 대상(제어판 등)이거나 읽기 실패면 '' """
    import pythoncom
    try:
        sl = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        sl.QueryInterface(pythoncom.IID_IPersistFile).Load(lnk, 0)
        return sl.GetPath(shell.SLGP_RAWPATH)[0] or ""
    except Exception as ex:
        log.warning("바로 가기 읽기 실패 %s: %s", lnk, ex)
        return ""


def make_links(srcs, folder):
    """0.9.162 빌드 7 토론 #24: folder 에 srcs 각각의 바로 가기(.lnk) 만들기 (Alt+끌어 놓기, 탐색기와 같은 이름 '이름 - 바로 가기').
    같은 이름이 있으면 ' (2)'… 붙임. 만든 경로 목록을 돌려줌 (실패한 것은 로그만)"""
    import pythoncom
    out = []
    for src in srcs:
        src = os.path.normpath(src)
        base = os.path.basename(src.rstrip("\\")) or src[:1]   # 드라이브(C:\) 는 'C'
        stem = T("{0} - 바로 가기").format(base)
        dst = os.path.join(folder, stem + ".lnk")
        n = 2
        while os.path.exists(dst):
            dst = os.path.join(folder, "%s (%d).lnk" % (stem, n))
            n += 1
        try:
            sl = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
            sl.SetPath(src)
            wd = src if os.path.isdir(src) else os.path.dirname(src)
            sl.SetWorkingDirectory(wd)
            sl.QueryInterface(pythoncom.IID_IPersistFile).Save(dst, 0)
            out.append(dst)
            log.info("바로 가기 만듦 %s → %s", dst, src)
        except Exception as ex:
            log.warning("바로 가기 만들기 실패 %s → %s: %s", src, folder, ex)
    return out


def copy_as_path(paths):
    """탐색기 '경로로 복사'와 같은 글자: 따옴표로 감싼 전체 경로, 여러 개면 줄바꿈"""
    QtGui.QGuiApplication.clipboard().setText("\r\n".join(f'"{os.path.normpath(p)}"' for p in paths))
    log.info("경로로 복사 %d개", len(paths))


def shell_verb(path, verb):
    """윈도우 셸 동사 실행(예: pintohome, pintostartscreen). 실패하면 OSError"""
    try:
        shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_INVOKEIDLIST | 0x400, lpVerb=verb, lpFile=path, nShow=win32con.SW_SHOWNORMAL)   # 0x400 = 오류 창 안 띄움
        log.info("셸 동사 %s %s", verb, path)
    except Exception as ex:
        log.warning("셸 동사 실패 %s %s: %s", verb, path, ex)
        raise OSError(str(ex))


def open_terminal(folder):
    """윈도우 터미널(있으면) 또는 파워셸을 그 폴더에서 엶"""
    import shutil
    wt = shutil.which("wt.exe")
    if wt:
        subprocess.Popen([wt, "-d", folder.rstrip("\\") + "\\."])   # 끝 \ 가 따옴표를 먹는 wt 문제 피함
    else:
        subprocess.Popen(["powershell.exe", "-NoExit"], cwd=folder, creationflags=0x00000010)   # CREATE_NEW_CONSOLE
    log.info("터미널 열기 %s (%s)", folder, "wt" if wt else "powershell")


def open_console(kind, folder):
    """주소창에 cmd / powershell / pwsh 입력 → 그 프로그램을 그 폴더에서 새 창으로 (윈도우 탐색기와 같음)"""
    import shutil
    sysd = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    exe = {"cmd": os.path.join(sysd, "cmd.exe"),   # 지금 폴더의 같은 이름 exe 를 잡지 않게 시스템 경로로 (which 는 현재 폴더부터 찾음)
           "powershell": os.path.join(sysd, "WindowsPowerShell", "v1.0", "powershell.exe")}.get(kind) \
        or shutil.which(kind + ".exe", path=os.environ.get("PATH", ""))
    if not exe or not os.path.isfile(exe):
        log.warning("주소창 명령 %s: 실행 파일 없음", kind)
        return False
    args = [exe] if kind == "cmd" else [exe, "-NoExit"]
    # 기본 터미널이 윈도우 터미널이면 4Dir(pythonw)에서 새 콘솔로 띄울 때 창이 안 생김(10/29 실측: 프로세스만 살고 창·conhost 없음)
    # → wt 가 있으면 wt 로 띄움 (탐색기 주소창 cmd 도 윈도우 터미널에서 열림)
    wt = shutil.which("wt.exe", path=os.environ.get("PATH", ""))
    if wt:
        subprocess.Popen([wt, "-d", folder.rstrip("\\") + "\\."] + args)   # 끝 \ 가 따옴표를 먹는 wt 문제 피함
    else:
        subprocess.Popen(args, cwd=folder, creationflags=0x00000010)   # CREATE_NEW_CONSOLE
    log.info("주소창 명령 %s → %s 에서 실행 (%s)", kind, folder, "wt" if wt else "새 콘솔")
    return True


# ---------------------------------------------------------------- 우클릭 셸 메뉴 (ctypes COM 직접 호출)
# pywin32 는 IContextMenu2/3 클라이언트가 없어(실측) '새로 만들기/보내기/연결 프로그램' 하위메뉴를 못 채움 → ctypes 로 vtable 직접 호출
from ctypes import wintypes as _wt

_ole32 = ctypes.windll.ole32
_shell32 = ctypes.windll.shell32


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


def _guid(s):
    g = _GUID()
    _ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
    return g


IID_IShellFolder = _guid("{000214E6-0000-0000-C000-000000000046}")
IID_IContextMenu = _guid("{000214E4-0000-0000-C000-000000000046}")
IID_IContextMenu2 = _guid("{000214F4-0000-0000-C000-000000000046}")
IID_IContextMenu3 = _guid("{BCFCE0A0-EC17-11D0-8D10-00A0C90F2719}")

_shell32.SHParseDisplayName.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                        ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
_shell32.SHParseDisplayName.restype = ctypes.c_long
_shell32.SHBindToParent.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
                                    ctypes.POINTER(ctypes.c_void_p)]
_shell32.SHBindToParent.restype = ctypes.c_long
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
IID_IDataObject = _guid("{0000010E-0000-0000-C000-000000000046}")
_shell32.SHCreateDataObject.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
                                        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
_shell32.SHCreateDataObject.restype = ctypes.c_long
_shell32.ILGetSize.argtypes = [ctypes.c_void_p]
_shell32.ILGetSize.restype = ctypes.c_uint
_ole32.OleSetClipboard.argtypes = [ctypes.c_void_p]
_ole32.OleSetClipboard.restype = ctypes.c_long


class _FORMATETC(ctypes.Structure):
    _fields_ = [("cfFormat", ctypes.c_ushort), ("ptd", ctypes.c_void_p), ("dwAspect", _wt.DWORD),
                ("lindex", ctypes.c_long), ("tymed", _wt.DWORD)]


class _STGMEDIUM(ctypes.Structure):
    _fields_ = [("tymed", _wt.DWORD), ("hGlobal", ctypes.c_void_p), ("pUnkForRelease", ctypes.c_void_p)]


def _com(ptr, idx, argtypes, *args):
    """COM 객체 ptr 의 vtable[idx] 호출, HRESULT 반환"""
    vt = ctypes.cast(ctypes.c_void_p.from_address(ptr).value, ctypes.POINTER(ctypes.c_void_p))
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vt[idx])
    return fn(ptr, *args)


def _release(ptr):
    if ptr:
        _com(ptr, 2, [])


def _check(hr, what):
    if hr < 0:
        raise OSError(f"{what} 실패 hr=0x{hr & 0xFFFFFFFF:08X}")


class _CMICEX(ctypes.Structure):
    _fields_ = [("cbSize", _wt.DWORD), ("fMask", _wt.DWORD), ("hwnd", _wt.HWND),
                ("lpVerb", ctypes.c_void_p), ("lpParameters", ctypes.c_char_p), ("lpDirectory", ctypes.c_char_p),
                ("nShow", ctypes.c_int), ("dwHotKey", _wt.DWORD), ("hIcon", _wt.HANDLE),
                ("lpTitle", ctypes.c_char_p), ("lpVerbW", ctypes.c_void_p), ("lpParametersW", ctypes.c_wchar_p),
                ("lpDirectoryW", ctypes.c_wchar_p), ("lpTitleW", ctypes.c_wchar_p), ("ptInvoke", _wt.POINT)]


CMIC_MASK_UNICODE, CMIC_MASK_PTINVOKE = 0x4000, 0x20000000
WM_INITMENUPOPUP, WM_DRAWITEM, WM_MEASUREITEM, WM_MENUCHAR = 0x0117, 0x002B, 0x002C, 0x0120
MENU_MSGS = (WM_INITMENUPOPUP, WM_DRAWITEM, WM_MEASUREITEM, WM_MENUCHAR)


def _menu_spec(x):
    """메뉴 항목 표기 통일: "-" → None(구분선), "글자" → {"t"}, ("글자", [하위]) → {"t", "sub"}, dict 그대로"""
    if x == "-":
        return None
    if isinstance(x, str):
        return {"t": x}
    if isinstance(x, tuple):
        if isinstance(x[0], dict):   # 0.9.111: 글자 자리에 {"t", "bmp"…} (도구 아이콘)
            d = dict(x[0])
            d["sub"] = x[1]
            return d
        return {"t": x[0], "sub": x[1]}
    return x


def _set_bmp(hmenu, pos, bmp):
    """메뉴 pos 번째 항목 그림 (0.9.111 도구 아이콘 — 없으면 4Dir 표시)"""
    if not bmp:
        return _mark_brand(hmenu, pos)
    mii = _MII(ctypes.sizeof(_MII), 0x80)   # MIIM_BITMAP
    mii.hbmpItem = bmp
    u = ctypes.windll.user32
    u.SetMenuItemInfoW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.POINTER(_MII)]
    return bool(u.SetMenuItemInfoW(hmenu, pos, True, ctypes.byref(mii)))


def _get_bmp(hmenu, pos):
    """메뉴 pos 번째 항목 그림 핸들 (없으면 0). HBMMENU_CALLBACK(-1) 은 그리기 메시지를 alt 메뉴로 넘겨 그림"""
    mii = _MII(ctypes.sizeof(_MII), 0x80)   # MIIM_BITMAP
    u = ctypes.windll.user32
    u.GetMenuItemInfoW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.POINTER(_MII)]
    if not u.GetMenuItemInfoW(hmenu, pos, True, ctypes.byref(mii)):
        return 0
    return mii.hbmpItem or 0


def _menu_flags(s):
    return (win32con.MF_STRING | (win32con.MF_GRAYED if s.get("off") else 0)
            | (win32con.MF_CHECKED if s.get("chk") else 0))


_BRAND = {"bmp": None, "tried": False}


def _brand_bitmap():
    """우클릭 메뉴의 4Dir 항목 표시용 작은 4Dir 아이콘 (v0.9.66, 사용자 요청: 4Dir 가 넣은 항목을 구분).
    4Dir.ico → 32비트 투명 그림(HBITMAP). 한 번 만들고 계속 씀(16x16 몇 KB). 실패하면 None (아이콘 없이 글자만)"""
    if _BRAND["tried"]:
        return _BRAND["bmp"]
    _BRAND["tried"] = True
    try:
        u, g = ctypes.windll.user32, ctypes.windll.gdi32
        sz = u.GetSystemMetrics(49) or 16   # SM_CXSMICON (화면 배율 반영)
        ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "4Dir.ico")
        u.LoadImageW.restype = ctypes.c_void_p
        u.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        hicon = u.LoadImageW(None, ico, 1, sz, sz, 0x10)   # IMAGE_ICON, LR_LOADFROMFILE
        if not hicon:
            raise OSError("아이콘 읽기 실패")

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                        ("biSizeImage", ctypes.c_uint32), ("x", ctypes.c_int32), ("y", ctypes.c_int32),
                        ("c1", ctypes.c_uint32), ("c2", ctypes.c_uint32)]
        bih = BIH(ctypes.sizeof(BIH), sz, -sz, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        g.CreateDIBSection.restype = ctypes.c_void_p
        g.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint]
        g.CreateCompatibleDC.restype = ctypes.c_void_p
        g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        g.SelectObject.restype = ctypes.c_void_p
        g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        g.DeleteDC.argtypes = [ctypes.c_void_p]
        u.DrawIconEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        u.DestroyIcon.argtypes = [ctypes.c_void_p]
        dc = g.CreateCompatibleDC(None)
        bmp = g.CreateDIBSection(dc, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
        old = g.SelectObject(dc, bmp)
        u.DrawIconEx(dc, 0, 0, hicon, sz, sz, 0, None, 3)   # DI_NORMAL — 빈(투명) 바탕에 그려 투명도 그대로
        g.SelectObject(dc, old)
        g.DeleteDC(dc)
        u.DestroyIcon(hicon)
        _BRAND["bmp"] = bmp
        log.info("우클릭 메뉴 4Dir 아이콘 %dpx", sz)
    except Exception as ex:
        log.warning("우클릭 메뉴 4Dir 아이콘 못 만듦: %s", ex)
    return _BRAND["bmp"]


class _MII(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("fMask", ctypes.c_uint), ("fType", ctypes.c_uint), ("fState", ctypes.c_uint),
                ("wID", ctypes.c_uint), ("hSubMenu", ctypes.c_void_p), ("hbmpChecked", ctypes.c_void_p),
                ("hbmpUnchecked", ctypes.c_void_p), ("dwItemData", ctypes.c_void_p), ("dwTypeData", ctypes.c_void_p),
                ("cch", ctypes.c_uint), ("hbmpItem", ctypes.c_void_p)]


def _mark_brand(hmenu, pos):
    """메뉴 pos 번째 항목 왼쪽에 4Dir 아이콘 (체크 표시 칸과는 따로)"""
    bmp = _brand_bitmap()
    if not bmp:
        return False
    mii = _MII(ctypes.sizeof(_MII), 0x80)   # MIIM_BITMAP
    mii.hbmpItem = bmp
    u = ctypes.windll.user32
    u.SetMenuItemInfoW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.POINTER(_MII)]
    return bool(u.SetMenuItemInfoW(hmenu, pos, True, ctypes.byref(mii)))


def _menu_text(h, i):
    b = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetMenuStringW(h, i, b, 256, win32con.MF_BYPOSITION)
    return b.value


class _MII(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("fMask", ctypes.c_uint), ("fType", ctypes.c_uint), ("fState", ctypes.c_uint), ("wID", ctypes.c_uint),
                ("hSubMenu", ctypes.c_void_p), ("hbmpChecked", ctypes.c_void_p), ("hbmpUnchecked", ctypes.c_void_p), ("dwItemData", ctypes.c_size_t),
                ("dwTypeData", ctypes.c_wchar_p), ("cch", ctypes.c_uint), ("hbmpItem", ctypes.c_void_p)]


class _BMI(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32), ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]


def _menu_item_pixels(h, i):
    """0.9.172 빌드 2: 메뉴 항목(위치 i)에 붙은 그림(hbmpItem)을 (폭, 높이, 위→아래 BGRA 바이트) 로. 없거나 시스템 그림(HBMMENU_*)이면 None.
    그림은 셸·확장이 가진 것 — 읽기만 하고 지우지 않음"""
    try:
        m = _MII()
        m.cbSize = ctypes.sizeof(_MII)
        m.fMask = 0x80   # MIIM_BITMAP
        if not ctypes.windll.user32.GetMenuItemInfoW(ctypes.c_void_p(h), i, True, ctypes.byref(m)):
            return None
        hb = m.hbmpItem or 0
        if hb in (0,) or (hb & 0xFFFFFFFFFFFFFFFF) >= 0xFFFFFFFFFFFFFFF0 or hb <= 11:   # 없음 · HBMMENU_CALLBACK(-1) · 시스템 그림 1~11
            return None
        g = ctypes.windll.gdi32
        bm = (ctypes.c_byte * 32)()
        if g.GetObjectW(ctypes.c_void_p(hb), 32, bm) <= 0:
            return None
        w, ht = struct.unpack_from("<ii", bytes(bm), 4)
        if not (0 < w <= 64 and 0 < abs(ht) <= 64):
            return None
        ht = abs(ht)
        bi = _BMI()
        bi.biSize = ctypes.sizeof(_BMI)
        bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -ht, 1, 32   # 위→아래
        buf = ctypes.create_string_buffer(w * ht * 4)
        dc = ctypes.windll.user32.GetDC(None)
        try:
            n = g.GetDIBits(ctypes.c_void_p(dc), ctypes.c_void_p(hb), 0, ht, buf, ctypes.byref(bi), 0)
        finally:
            ctypes.windll.user32.ReleaseDC(None, ctypes.c_void_p(dc))
        if n != ht:
            return None
        return (w, ht, buf.raw)
    except Exception as e:
        log.debug("메뉴 항목 그림 읽기 실패 %s", e)
        return None


def _menu_plain(s):
    """'새 폴더(&N)' → '새 폴더' (단축 글자·& 빼고 소문자)"""
    return re.sub(r"\s*\(&?\w\)\s*$", "", s.split("\t")[0]).replace("&", "").strip().lower()


def _parse(path):
    pidl = ctypes.c_void_p()
    _check(_shell32.SHParseDisplayName(path, None, ctypes.byref(pidl), 0, None), "경로해석 " + path)
    return pidl


STAGE = [None]   # 0.9.171 빌드 1: 느린 순간 기록(stacksample.set_stage) — 셸 메뉴 단계 이름을 알려 줌


def _stage(name, pause=False):
    f = STAGE[0]
    if f is not None:
        try:
            f(name, pause)
        except Exception:
            pass


def _is_sep(st):
    """GetMenuState 값이 구분선인지. 하위 메뉴(MF_POPUP) 줄은 위 바이트가 항목 수라 아래 바이트만 봄 (0.9.175 빌드 1)"""
    if st == 0xFFFFFFFF:
        return False
    if st & win32con.MF_POPUP:
        st &= 0xFF
    return bool(st & win32con.MF_SEPARATOR)


class ShellMenu:
    """윈도우 클래식 우클릭 메뉴(TortoiseSVN·압축·새로 만들기·보내기·연결 프로그램 포함).
    메뉴가 떠 있는 동안 current 에 자신을 두고, 메인창 nativeEvent 가 하위메뉴 메시지를 forward() 로 넘긴다."""
    EXTRA_BASE = 0x8000  # 우리 항목 id (셸 항목 1~0x7FFF 와 겹치지 않음)
    ALT_BASE = 0x6000    # 0.9.109 빈 곳 메뉴의 빈 하위 메뉴를 채울 '폴더 자체' 메뉴 id (빈 곳 셸 항목은 1~0x5FFF)
    current = None
    last_timing = {}

    def __init__(self, hwnd, folder, names, extras=(), extended=False, tail=(), newfolder=None, id_first=1, id_last=None, after_open=False):
        self.cm = None
        self.id_first = id_first
        self.alt = None        # 빈 곳 메뉴: 하위 메뉴가 비면 '폴더 자체' 우클릭 메뉴의 같은 이름 하위 메뉴로 채움 (handle)
        self.alt_tried = False
        self.hwnd_ = hwnd
        self.folder_ = folder
        self.background = not names
        self._stems = [os.path.splitext(str(n))[0].lower() for n in (names or ())][:20]   # 0.9.172: 파일 이름이 든 메뉴 글자는 목록에 안 남김
        self.newfolder_id = None   # 윈도우 '새 폴더' 자리에 넣은 우리 항목 id
        self.cm_hi = None   # (ptr, 3|2)  IContextMenu3 또는 2
        self.hmenu = None
        self._pidls = []
        _stage("만들기 객체")
        _t0 = time.perf_counter()   # 0.9.123 우클릭 지연(사용자: 1~2초) 단계별 시간 → 로그 '셸메뉴 시간'
        self.timing = {}
        psf = ctypes.c_void_p()
        cm = ctypes.c_void_p()
        try:
            if names:
                kids = []
                for i, n in enumerate(names):
                    pidl = _parse(os.path.join(folder, n))
                    self._pidls.append(pidl)
                    sf, child = ctypes.c_void_p(), ctypes.c_void_p()
                    _check(_shell32.SHBindToParent(pidl, ctypes.byref(IID_IShellFolder), ctypes.byref(sf), ctypes.byref(child)), "상위폴더")
                    kids.append(child.value)
                    if i == 0:
                        psf = sf
                    else:
                        _release(sf.value)
                arr = (ctypes.c_void_p * len(kids))(*kids)
                _check(_com(psf.value, 10, [_wt.HWND, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(_GUID),
                                            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                            hwnd, len(kids), arr, ctypes.byref(IID_IContextMenu), None, ctypes.byref(cm)), "GetUIObjectOf")
            else:
                pidl = _parse(folder)
                self._pidls.append(pidl)
                parent, child = ctypes.c_void_p(), ctypes.c_void_p()
                _check(_shell32.SHBindToParent(pidl, ctypes.byref(IID_IShellFolder), ctypes.byref(parent), ctypes.byref(child)), "상위폴더")
                try:
                    _check(_com(parent.value, 5, [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                                child, None, ctypes.byref(IID_IShellFolder), ctypes.byref(psf)), "BindToObject")
                finally:
                    _release(parent.value)
                _check(_com(psf.value, 8, [_wt.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                            hwnd, ctypes.byref(IID_IContextMenu), ctypes.byref(cm)), "CreateViewObject")
        except Exception:
            self.close()
            raise
        finally:
            _release(psf.value)
        self.timing["객체"] = (time.perf_counter() - _t0) * 1000
        self.cm = cm.value
        for iid, lvl in ((IID_IContextMenu3, 3), (IID_IContextMenu2, 2)):
            p = ctypes.c_void_p()
            if _com(self.cm, 0, [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(iid), ctypes.byref(p)) >= 0 and p.value:
                self.cm_hi = (p.value, lvl)
                break
        self.hmenu = win32gui.CreatePopupMenu()
        flags = shellcon.CMF_NORMAL | shellcon.CMF_EXPLORE | shellcon.CMF_CANRENAME
        if extended:
            flags |= shellcon.CMF_EXTENDEDVERBS
        if id_last is None:
            id_last = ShellMenu.ALT_BASE - 1 if not names else 0x7FFF
        _stage("항목채우기")
        _tq = time.perf_counter()
        _check(_com(self.cm, 3, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint],
                    self.hmenu, 0, id_first, id_last, flags), "QueryContextMenu")
        self.timing["항목채우기(셸 확장)"] = (time.perf_counter() - _tq) * 1000
        self.hidden_texts = self._hide_texts()   # 0.9.172 빌드 1: 글자로 숨기기 (우리 항목 넣기 전 = 윈도우·다른 프로그램 항목만)
        # 우리 항목 id 는 펼친 순서대로 EXTRA_BASE+n : extras → tail → newfolder (부르는 쪽 콜백 목록도 같은 순서)
        n = 0
        if extras:
            # extras 항목: "글자" | "-"(구분선) | ("글자", [하위…]) | {"t": 글자, "off": 흐림, "chk": 체크, "sub": [하위…],
            #   "unless": {"verb", …}}  ← 윈도우 메뉴에 이 동사가 이미 있으면 우리 항목은 숨김(번호는 그대로 소비, v0.9.54
            #   윈도우 11 클래식 메뉴엔 없는 '즐겨찾기에 고정·경로로 복사' 등을 넣되 윈도우 10 에선 겹치지 않게)
            #   하위: "-" | "글자" | {"t", "off", "chk"}
            shell_verbs = set()
            for i in range(win32gui.GetMenuItemCount(self.hmenu)):
                idc = ctypes.windll.user32.GetMenuItemID(self.hmenu, i)
                if 0 < idc < ShellMenu.EXTRA_BASE:
                    v = self.verb(idc - 1)
                    if v:
                        shell_verbs.add(v.lower())
            base = 0
            if after_open:   # 0.9.149 (사용자 11/24 '탐색기와 비슷한 위치'): 파일 메뉴는 윈도우 '열기' 묶음(첫 구분선) 아래에 4Dir 항목
                for i in range(win32gui.GetMenuItemCount(self.hmenu)):
                    if ctypes.windll.user32.GetMenuState(self.hmenu, i, win32con.MF_BYPOSITION) & win32con.MF_SEPARATOR:
                        base = i + 1
                        break
            win32gui.InsertMenu(self.hmenu, base, win32con.MF_BYPOSITION | win32con.MF_SEPARATOR, 0, None)
            pos = base - 1
            for ex in extras:
                pos += 1
                ex = _menu_spec(ex)
                if ex is not None and {v.lower() for v in ex.get("unless", ())} & shell_verbs:
                    log.info("셸메뉴 우리 항목 숨김 (윈도우에 이미 있음) %s", ex["t"])
                    n += len([t for t in ex["sub"] if _menu_spec(t) is not None]) if "sub" in ex else 1
                    pos -= 1
                    continue
                if ex is None:
                    win32gui.InsertMenu(self.hmenu, pos, win32con.MF_BYPOSITION | win32con.MF_SEPARATOR, 0, None)
                elif "sub" in ex:
                    sub = win32gui.CreatePopupMenu()
                    for t in ex["sub"]:
                        t = _menu_spec(t)
                        if t is None:
                            if win32gui.GetMenuItemCount(sub):   # 맨 앞 구분선은 생략
                                win32gui.AppendMenu(sub, win32con.MF_SEPARATOR, 0, "")   # None 은 pywin32 가 거부(10/2 실제 오류)
                        else:
                            win32gui.AppendMenu(sub, _menu_flags(t), ShellMenu.EXTRA_BASE + n, t["t"])
                            if t.get("bmp"):
                                _set_bmp(sub, win32gui.GetMenuItemCount(sub) - 1, t["bmp"])
                            n += 1
                    win32gui.InsertMenu(self.hmenu, pos, win32con.MF_BYPOSITION | win32con.MF_POPUP, sub, ex["t"])
                    _set_bmp(self.hmenu, pos, ex.get("bmp"))   # v0.9.66: 4Dir 가 넣은 항목 표시 (0.9.111: 도구 아이콘이 있으면 그것)
                else:
                    win32gui.InsertMenu(self.hmenu, pos, win32con.MF_BYPOSITION | _menu_flags(ex),
                                        ShellMenu.EXTRA_BASE + n, ex["t"])
                    if not ex.get("chk"):   # 체크 항목은 체크 표시와 겹치지 않게 아이콘 생략
                        _set_bmp(self.hmenu, pos, ex.get("bmp"))
                    n += 1
        if tail:
            # 메뉴 맨 아래에 붙이는 우리 항목
            win32gui.AppendMenu(self.hmenu, win32con.MF_SEPARATOR, 0, "")
            for t in tail:
                win32gui.AppendMenu(self.hmenu, win32con.MF_STRING, ShellMenu.EXTRA_BASE + n, t)
                _mark_brand(self.hmenu, win32gui.GetMenuItemCount(self.hmenu) - 1)
                n += 1
        if newfolder:
            # 윈도우 빈 곳 메뉴의 '새 폴더' (verb 없음 — 글자로 찾음) 를 빼고 그 자리에 우리 항목(예: 되돌리기)
            # — '새 폴더' 는 우리가 맨 위에 따로 둠(이름 편집 상태로 만들기 위해). 못 찾으면 셸 항목 끝에 붙임
            spec, names_ = _menu_spec(newfolder[0]), {_menu_plain(s) for s in newfolder[1]}
            pos = None
            for i in range(win32gui.GetMenuItemCount(self.hmenu)):
                idc = ctypes.windll.user32.GetMenuItemID(self.hmenu, i)
                if 0 < idc < ShellMenu.EXTRA_BASE and _menu_plain(_menu_text(self.hmenu, i)) in names_ and not self.verb(idc - 1):
                    pos = i
                    win32gui.DeleteMenu(self.hmenu, i, win32con.MF_BYPOSITION)
                    break
            self.newfolder_id = ShellMenu.EXTRA_BASE + n
            if pos is None:
                win32gui.AppendMenu(self.hmenu, _menu_flags(spec), self.newfolder_id, spec["t"])
            else:
                win32gui.InsertMenu(self.hmenu, pos, win32con.MF_BYPOSITION | _menu_flags(spec), self.newfolder_id, spec["t"])
            log.info("셸메뉴 윈도우 '새 폴더' %s", f"{pos}번째 자리를 바꿈" if pos is not None else "못 찾음 → 끝에 붙임")
        log.info("셸메뉴 구성 folder=%s n=%d 항목=%d 하위메뉴지원=IContextMenu%s", folder, len(names),
                 win32gui.GetMenuItemCount(self.hmenu), self.cm_hi[1] if self.cm_hi else "없음")
        self.timing["전체"] = (time.perf_counter() - _t0) * 1000
        log.info("셸메뉴 시간 %s", " · ".join(f"{k} {v:.0f}ms" for k, v in self.timing.items()))

    def _hide_texts(self):
        """0.9.172 빌드 1 (12/7 사용자 '체크한 툴은 어떻게 안 보이게'): 맨 윗단 항목 글자를 menublock 에 알리고(설정 창 목록),
        숨길 글자면 지움 — 등록된 명령(Code 로 열기·Git Bash 등)·윈도우 11 명령은 확장 막기로 못 끄므로 글자로.
        '전체 보기'(menublock.hiding_texts False) 면 알리기만. 지운 뒤 겹친·맨 앞·맨 끝 구분선 정리. 반환: 숨긴 글자"""
        hidden = []
        try:
            import menublock
            u = ctypes.windll.user32
            u.GetMenuState.restype = ctypes.c_uint
            h = self.hmenu
            off = menublock.text_off() if menublock.hiding_texts() else set()
            seen = []
            for i in range(win32gui.GetMenuItemCount(h) - 1, -1, -1):
                st = u.GetMenuState(h, i, win32con.MF_BYPOSITION)
                if _is_sep(st):   # 0.9.175 빌드 1: 하위 메뉴 줄은 위 바이트가 항목 수라 MF_SEPARATOR 로 잘못 읽혔음 (TortoiseSVN 등 기록 빠짐)
                    continue
                raw = _menu_text(h, i)
                k = _menu_plain(raw)
                if not k:
                    continue
                if not any(st_ + "." in k or (len(st_) >= 3 and st_ in k) for st_ in self._stems):   # 'abc.zip으로 압축하기' 처럼 파일마다 다른 글자는 빼고
                    ico = None if menublock.has_icon(k) else _menu_item_pixels(h, i)   # 0.9.172 빌드 2: 항목 고르기 창 아이콘 (글자마다 한 번)
                    seen.append((k, re.sub(r"\s*\(&?\w\)\s*$", "", raw.split("\t")[0]).replace("&", "").strip(), ico))
                if k in off:
                    win32gui.DeleteMenu(h, i, win32con.MF_BYPOSITION)
                    hidden.append(k)
            menublock.note_seen(reversed(seen))
            if hidden:
                prev_sep = True   # 맨 앞 구분선도 지움
                i = 0
                while i < win32gui.GetMenuItemCount(h):
                    st = u.GetMenuState(h, i, win32con.MF_BYPOSITION)
                    sep = _is_sep(st)
                    if sep and prev_sep:
                        win32gui.DeleteMenu(h, i, win32con.MF_BYPOSITION)
                        continue
                    prev_sep = sep
                    i += 1
                n = win32gui.GetMenuItemCount(h)
                if n and _is_sep(u.GetMenuState(h, n - 1, win32con.MF_BYPOSITION)):
                    win32gui.DeleteMenu(h, n - 1, win32con.MF_BYPOSITION)
                log.info("셸메뉴 글자로 숨김 %d개: %s", len(hidden), ", ".join(hidden))
        except Exception:
            log.exception("셸메뉴 글자로 숨기기 실패 (그대로 둠)")
        return hidden

    def openwith_text(self, cmd):
        """cmd 가 윈도우 '연결 프로그램' 하위 메뉴(그 안에 'openas' = 다른 앱 선택 이 있는 하위 메뉴)의 항목이면 그 글자, 아니면 None.
        글자로 메뉴 이름을 찾지 않음 — 윈도우 언어와 상관없이"""
        u32 = ctypes.windll.user32
        for i in range(win32gui.GetMenuItemCount(self.hmenu)):
            sub = u32.GetSubMenu(self.hmenu, i)
            if not sub:
                continue
            ids = [u32.GetMenuItemID(sub, k) for k in range(win32gui.GetMenuItemCount(sub))]
            if cmd not in ids:
                continue
            if not any(0 < c < ShellMenu.EXTRA_BASE and self.verb(c - 1).lower() == "openas" for c in ids):
                return None
            return _menu_text(sub, ids.index(cmd)) or None
        return None

    def _own_sub(self, hsub):
        """hsub 가 이 메뉴 맨 위 항목의 하위 메뉴면 그 글자"""
        for i in range(win32gui.GetMenuItemCount(self.hmenu)):
            if ctypes.windll.user32.GetSubMenu(self.hmenu, i) == hsub:
                return _menu_text(self.hmenu, i)
        return None

    def _fill_from_alt(self, hsub, text):
        """빈 곳 메뉴의 하위 메뉴가 비었음 ('액세스 권한 부여 ▸' 처럼 탐색기 창 정보를 요구하는 확장 — 사용자 제보 11/6)
        → 같은 폴더를 항목으로 우클릭한 메뉴의 같은 이름 하위 메뉴를 펼쳐 그 항목들을 복사 (id 는 ALT_BASE 범위 → show 가 alt 로 실행)"""
        if self.alt is None and not self.alt_tried:
            self.alt_tried = True
            try:
                self.alt = ShellMenu(self.hwnd_, self.folder_, [""], id_first=ShellMenu.ALT_BASE, id_last=ShellMenu.EXTRA_BASE - 1)
            except Exception:
                log.exception("빈 곳 하위 메뉴 대신 채울 폴더 메뉴 만들기 실패 %s", self.folder_)
        if self.alt is None:
            return 0
        want = _menu_plain(text)
        src = None
        for i in range(win32gui.GetMenuItemCount(self.alt.hmenu)):
            h = ctypes.windll.user32.GetSubMenu(self.alt.hmenu, i)
            if h and _menu_plain(_menu_text(self.alt.hmenu, i)) == want:
                src = h
                self.alt.handle(WM_INITMENUPOPUP, h, i)
                break
        if not src:
            log.info("빈 곳 하위 메뉴 '%s' 비었음 — 폴더 메뉴에도 같은 이름 없음", text)
            return 0
        n = nb = 0
        for j in range(win32gui.GetMenuItemCount(src)):
            t = _menu_text(src, j)
            idc = ctypes.windll.user32.GetMenuItemID(src, j)
            st = ctypes.windll.user32.GetMenuState(src, j, win32con.MF_BYPOSITION)
            if st & win32con.MF_SEPARATOR or (not t and idc in (0, 0xFFFFFFFF)):
                win32gui.AppendMenu(hsub, win32con.MF_SEPARATOR, 0, "")
            elif idc == 0xFFFFFFFF:   # 더 깊은 하위 메뉴는 옮기지 않음
                continue
            else:
                win32gui.AppendMenu(hsub, win32con.MF_STRING | (st & (win32con.MF_GRAYED | win32con.MF_CHECKED)), idc, t)
                n += 1
                bmp = _get_bmp(src, j)   # 0.9.112 아이콘도 옮김 (사용자 제보 11/6: 채운 항목에 아이콘 없음)
                if bmp:
                    if _set_bmp(hsub, win32gui.GetMenuItemCount(hsub) - 1, bmp):
                        nb += 1
        log.info("빈 곳 하위 메뉴 '%s' 비었음 → 폴더 메뉴에서 %d개 채움 (아이콘 %d개)", text, n, nb)
        return n

    def handle(self, msg, wparam, lparam):
        """하위메뉴 메시지를 셸 메뉴에 전달. 반환 (처리됨, 결과)"""
        if self.background and msg == WM_INITMENUPOPUP and self.cm_hi:
            text = self._own_sub(wparam)
            if text is not None:
                r = self._handle(msg, wparam, lparam)
                if win32gui.GetMenuItemCount(wparam) == 0:
                    self._fill_from_alt(wparam, text)
                return r
        if self.alt is not None and msg in (WM_INITMENUPOPUP, WM_DRAWITEM, WM_MEASUREITEM, WM_MENUCHAR):
            if msg == WM_INITMENUPOPUP and self._own_sub(wparam) is None and self.alt._own_sub(wparam) is not None:
                return self.alt._handle(msg, wparam, lparam)
            if msg in (WM_DRAWITEM, WM_MEASUREITEM) and lparam:   # 0.9.112 옮겨 온 항목 그림(HBMMENU_CALLBACK)은 alt 가 그림
                item_id = ctypes.c_uint.from_address(lparam + 8).value   # MEASUREITEMSTRUCT·DRAWITEMSTRUCT 세 번째 칸 = itemID
                if ShellMenu.ALT_BASE <= item_id < ShellMenu.EXTRA_BASE:
                    return self.alt._handle(msg, wparam, lparam)
        return self._handle(msg, wparam, lparam)

    def _handle(self, msg, wparam, lparam):
        if not self.cm_hi:
            return False, 0
        ptr, lvl = self.cm_hi
        try:
            if lvl == 3:
                res = ctypes.c_ssize_t(0)
                hr = _com(ptr, 7, [ctypes.c_uint, _wt.WPARAM, _wt.LPARAM, ctypes.POINTER(ctypes.c_ssize_t)],
                          msg, wparam, lparam, ctypes.byref(res))
                return hr >= 0, res.value
            hr = _com(ptr, 6, [ctypes.c_uint, _wt.WPARAM, _wt.LPARAM], msg, wparam, lparam)
            return hr >= 0, 0
        except Exception:
            log.exception("HandleMenuMsg 실패 msg=0x%x", msg)
            return False, 0

    def log_items(self, why):
        """0.9.171 빌드 1: 메뉴 만들기가 느렸을 때 그때 메뉴에 무엇이 있었는지 한 줄 (글자·동사·하위 메뉴, 항목 수, 읽은 시간).
        동사는 셸 확장에 물어봄(GetCommandString) → 읽는 시간도 같이 남김"""
        _stage("항목 기록")
        t = time.perf_counter()
        u = ctypes.windll.user32
        u.GetMenuState.restype = ctypes.c_uint
        out, cnt, vt, skipped = [], 0, 0.0, 0
        try:
            h = self.hmenu
            for i in range(win32gui.GetMenuItemCount(h)):
                st = u.GetMenuState(h, i, win32con.MF_BYPOSITION)
                if st != 0xFFFFFFFF and st & win32con.MF_SEPARATOR:   # restype c_uint (부호 없음)
                    if out and out[-1] != "|":
                        out.append("|")
                    continue
                cnt += 1
                txt = _menu_text(h, i).replace("&", "").split("\t")[0] or "(글자 없음)"
                sub = u.GetSubMenu(h, i)
                if sub:
                    kids = [_menu_text(sub, k).replace("&", "").split("\t")[0] for k in range(win32gui.GetMenuItemCount(sub))]
                    kids = [k for k in kids if k]
                    out.append(f"{txt} ▸[{', '.join(kids[:12])}{' …' if len(kids) > 12 else ''}]" if kids else f"{txt} ▸")
                    continue
                idc = u.GetMenuItemID(h, i)
                if idc >= ShellMenu.EXTRA_BASE:
                    out.append(f"{txt} [4Dir]")
                elif self.cm and self.id_first <= idc < ShellMenu.ALT_BASE:
                    if vt < 0.2:   # 동사는 셸 확장에 묻는 것 — 합계 200ms 넘으면 그만 물음
                        tv = time.perf_counter()
                        v = self.verb(idc - self.id_first)
                        vt += time.perf_counter() - tv
                        out.append(f"{txt} ({v})" if v else txt)
                    else:
                        skipped += 1
                        out.append(txt)
                else:
                    out.append(txt)
        except Exception as e:
            out.append(f"(읽기 실패 {e})")
        ms = (time.perf_counter() - t) * 1000
        log.info("우클릭 메뉴 항목 (%s) %d개 · 읽기 %.0fms (동사 묻기 %.0fms%s): %s", why, cnt, ms, vt * 1000,
                 f", 200ms 넘어 {skipped}개 동사 생략" if skipped else "", " · ".join(out))
        return cnt, ms

    def verb(self, idcmd):
        buf = ctypes.create_unicode_buffer(256)
        try:
            if _com(self.cm, 5, [ctypes.c_size_t, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint],
                    idcmd, shellcon.GCS_VERBW, None, ctypes.cast(buf, ctypes.c_void_p), 256) >= 0:
                return buf.value
        except Exception:
            pass
        return ""

    def invoke(self, hwnd, idcmd, folder, x, y):
        ci = _CMICEX()
        ci.cbSize = ctypes.sizeof(_CMICEX)
        ci.fMask = CMIC_MASK_UNICODE | CMIC_MASK_PTINVOKE
        ci.hwnd = hwnd
        ci.lpVerb = idcmd
        ci.lpVerbW = idcmd
        ci.lpDirectoryW = folder
        ci.nShow = win32con.SW_SHOWNORMAL
        ci.ptInvoke = _wt.POINT(x, y)
        _stage("실행 InvokeCommand")
        hr = _com(self.cm, 4, [ctypes.POINTER(_CMICEX)], ctypes.byref(ci))
        log.info("셸메뉴 실행 id=%d hr=0x%08X", idcmd, hr & 0xFFFFFFFF)

    def close(self):
        _stage("해제")
        if self.alt is not None:
            self.alt.close()
            self.alt = None
        if self.hmenu:
            win32gui.DestroyMenu(self.hmenu)
            self.hmenu = None
        if self.cm_hi:
            _release(self.cm_hi[0])
            self.cm_hi = None
        if self.cm:
            _release(self.cm)
            self.cm = None
        for p in self._pidls:
            _ole32.CoTaskMemFree(p)
        self._pidls = []

    # ------------------------------------------------------------ 메인창에서 부르는 진입점
    @staticmethod
    def show(hwnd, folder, names, x, y, extras=(), extended=False, tail=(), newfolder=None, openwith=None, after_open=False, ready=None):
        """반환: ('extra', 번호) | ('rename', None) | ('invoked', verb) | None(취소)
        openwith(앱 글자) → True 면 '연결 프로그램 ▸ 앱' 을 부른 쪽이 대신 엶 (0.9.131 사진 앱 폴더 전체)"""
        log.info("셸메뉴 folder=%s names=%s", folder, names[:5])
        try:
            m = ShellMenu(hwnd, folder, names, extras, extended, tail, newfolder, after_open=after_open)
        finally:
            if ready:   # 0.9.169: 메뉴를 다 채웠으면(실패해도) 부른 쪽이 모래시계 커서를 되돌림
                ready()
        ShellMenu.last_timing = dict(m.timing)   # 0.9.169: 느렸으면 부른 쪽이 셸 확장을 따로 재 봄(menuprobe)
        if m.timing.get("전체", 0) >= 500:   # 0.9.171 빌드 1: 느렸으면 그때 메뉴 항목 한 줄
            m.log_items(f"예전 방식 만들기 {m.timing['전체'] / 1000:.1f}초")
        ShellMenu.current = m
        try:
            _stage("메뉴 떠 있음", pause=True)   # 사용자가 고르는 시간은 재지 않음
            cmd = win32gui.TrackPopupMenu(m.hmenu, win32con.TPM_RETURNCMD | win32con.TPM_RIGHTBUTTON,
                                          x, y, 0, hwnd, None)
            ShellMenu.current = None
            _stage("고른 뒤")
            return ShellMenu.result(m, cmd, hwnd, folder, x, y, openwith)
        finally:
            ShellMenu.current = None
            m.close()

    @staticmethod
    def result(m, cmd, hwnd, folder, x, y, openwith=None):
        """고른 항목(cmd) 처리 — 0.9.171: show 와 메뉴 전용 스레드(menuhost)가 같이 씀.
        반환: ('extra', 번호) | ('rename', None) | ('invoked', verb) | None(취소)"""
        if not cmd:
            log.info("셸메뉴 취소")
            return None
        if cmd >= ShellMenu.EXTRA_BASE:
            log.info("셸메뉴 우리항목 %d", cmd - ShellMenu.EXTRA_BASE)
            return ("extra", cmd - ShellMenu.EXTRA_BASE)
        if m.alt is not None and cmd >= ShellMenu.ALT_BASE:   # 빈 곳 메뉴에 채워 넣은 '폴더 자체' 항목
            verb = m.alt.verb(cmd - ShellMenu.ALT_BASE)
            log.info("셸메뉴 선택(빈 곳 → 폴더 메뉴) id=%d verb=%s", cmd - ShellMenu.ALT_BASE, verb)
            m.alt.invoke(hwnd, cmd - ShellMenu.ALT_BASE, folder, x, y)
            return ("invoked", verb)
        verb = m.verb(cmd - 1)
        log.info("셸메뉴 선택 id=%d verb=%s", cmd - 1, verb)
        if verb.lower() == "rename":
            return ("rename", None)
        app = m.openwith_text(cmd) if openwith is not None and not verb else None
        if app:
            log.info("셸메뉴 '연결 프로그램 ▸ %s' 고름", app)
            try:
                if openwith(app):
                    return ("invoked", "openwith")
            except Exception:
                log.exception("연결 프로그램 넘김 실패 → 윈도우로 실행")
        m.invoke(hwnd, cmd - 1, folder, x, y)
        return ("invoked", verb)

    @staticmethod
    def forward(msg, wparam, lparam):
        """메인창 nativeEvent 에서 호출. 반환 (처리됨, 결과)"""
        m = ShellMenu.current
        if m is None or msg not in MENU_MSGS:
            return False, 0
        return m.handle(msg, wparam, lparam)


def properties(hwnd, folder, names):
    """속성 창 (Alt+Enter). 여러 개면 탐색기처럼 하나의 묶음 속성 창. names 가 없으면 폴더 자체.
    우클릭 메뉴를 띄우지 않고 그 안의 'properties' 명령만 실행"""
    sm = None
    try:
        sm = ShellMenu(hwnd, folder, names)
        target = None
        for pos in range(win32gui.GetMenuItemCount(sm.hmenu)):
            idc = win32gui.GetMenuItemID(sm.hmenu, pos)
            if 0 < idc < ShellMenu.EXTRA_BASE and sm.verb(idc - 1).lower() == "properties":
                target = idc - 1
                break
        log.info("속성 창 folder=%s n=%d verb번호=%s", folder, len(names), target)
        if target is not None:
            sm.invoke(hwnd, target, folder, 0, 0)
            return True
    except Exception:
        log.exception("속성 창 실패 %s %s", folder, names[:3])
    finally:
        if sm is not None:
            sm.close()
    return False
