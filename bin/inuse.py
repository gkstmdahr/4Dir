# -*- coding: utf-8 -*-
"""inuse 0.1.1 (4Dir 0.9.163 빌드 11 — RM 다음 실행 파일의 보이는 이름; 0.1.0 = 빌드 10): 파일을 잡고 있는 프로그램 이름 — 탐색기 '사용 중인 파일' 창과 같은 순서
 1) IFileIsInUse (실행 중인 개체 목록 ROT 에 파일을 올려 둔 프로그램: 엑셀·워드·파워포인트 등) → 'Excel'
 2) Restart Manager (윈도우가 아는, 파일을 연 프로세스) → 'Adobe Acrobat' 등
 3) 못 찾으면 None ('다른 프로그램')
ctypes 만 씀 (pywin32 에 IFileIsInUse 없음). 부르는 스레드에서 COM 준비(CoInitialize)는 여기서 함."""
import ctypes, os, logging
from ctypes import wintypes

log = logging.getLogger("QE")
_ole = ctypes.OleDLL("ole32")
_ole.CoTaskMemFree.restype = None
_ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_IID_IFileIsInUse = (ctypes.c_byte * 16).from_buffer_copy(
    bytes.fromhex("f0cba164" "1a3a" "6144" "9158376969693950"))   # {64a1cbf0-3a1a-4461-9158-376969693950} (앞 세 묶음은 거꾸로)


def _vt(ptr, i, restype, *argtypes):
    """COM 포인터의 i 번째 함수"""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[i])


def _release(p):
    if p:
        _vt(p, 2, ctypes.c_ulong)(p)


def long_path(p):
    b = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetLongPathNameW(p, b, 1024)
    return b.value if 0 < n < 1024 else p


def _from_rot(path):
    want = os.path.normcase(os.path.normpath(long_path(path)))
    rot = ctypes.c_void_p(); ctx = ctypes.c_void_p(); en = ctypes.c_void_p()
    try:
        _ole.GetRunningObjectTable(0, ctypes.byref(rot))
        _ole.CreateBindCtx(0, ctypes.byref(ctx))
        _vt(rot, 9, ctypes.HRESULT, ctypes.POINTER(ctypes.c_void_p))(rot, ctypes.byref(en))   # EnumRunning
        nxt = _vt(en, 3, ctypes.c_long, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_ulong))
        for _ in range(2000):
            mk = ctypes.c_void_p(); got = ctypes.c_ulong()
            if nxt(en, 1, ctypes.byref(mk), ctypes.byref(got)) != 0 or not got.value:
                break
            try:
                nm = ctypes.c_wchar_p()
                if _vt(mk, 20, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p))(mk, ctx, None, ctypes.byref(nm)) != 0 or not nm.value:
                    continue
                disp = nm.value
                _ole.CoTaskMemFree(ctypes.cast(nm, ctypes.c_void_p))
                if os.path.normcase(os.path.normpath(disp)) != want:
                    continue
                obj = ctypes.c_void_p()
                if _vt(rot, 6, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(rot, mk, ctypes.byref(obj)) != 0 or not obj:
                    continue
                fiu = ctypes.c_void_p()
                try:
                    if _vt(obj, 0, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(obj, ctypes.byref(_IID_IFileIsInUse), ctypes.byref(fiu)) != 0 or not fiu:
                        continue
                    an = ctypes.c_wchar_p()
                    if _vt(fiu, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_wchar_p))(fiu, ctypes.byref(an)) == 0 and an.value:
                        name = an.value
                        _ole.CoTaskMemFree(ctypes.cast(an, ctypes.c_void_p))
                        return name
                finally:
                    _release(fiu); _release(obj)
            finally:
                _release(mk)
    except Exception:
        log.exception("사용 중 프로그램(ROT) 찾기 실패 %s", path)
    finally:
        _release(en); _release(ctx); _release(rot)
    return None


class _RMUP(ctypes.Structure):
    _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]


class _RMPI(ctypes.Structure):
    _fields_ = [("Process", _RMUP), ("strAppName", ctypes.c_wchar * 256), ("strServiceShortName", ctypes.c_wchar * 64),
                ("ApplicationType", ctypes.c_int), ("AppStatus", wintypes.ULONG), ("TSSessionId", wintypes.DWORD), ("bRestartable", wintypes.BOOL)]


def _exe_of(pid):
    k = ctypes.windll.kernel32
    hp = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not hp:
        return None
    try:
        b = ctypes.create_unicode_buffer(1024); n = wintypes.DWORD(1024)
        return b.value if k.QueryFullProcessImageNameW(hp, 0, b, ctypes.byref(n)) else None
    finally:
        k.CloseHandle(hp)


def _friendly(exe):
    """실행 파일 전체 경로 → 윈도우에 등록된 보이는 이름 ('Excel'·'메모장'·'Python'), 없으면 None"""
    if not exe:
        return None
    b = ctypes.create_unicode_buffer(260); n = wintypes.DWORD(260)
    hr = ctypes.windll.shlwapi.AssocQueryStringW(0x2, 4, exe, None, b, ctypes.byref(n))   # ASSOCF_INIT_BYEXENAME, ASSOCSTR_FRIENDLYAPPNAME
    return (b.value.strip() or None) if hr == 0 else None


def _from_rm(path):
    rm = ctypes.windll.rstrtmgr
    h = wintypes.DWORD(); key = ctypes.create_unicode_buffer(64)
    if rm.RmStartSession(ctypes.byref(h), 0, key) != 0:
        return None
    try:
        arr = (ctypes.c_wchar_p * 1)(long_path(path))
        if rm.RmRegisterResources(h, 1, arr, 0, None, 0, None) != 0:
            return None
        need = wintypes.UINT(0); n = wintypes.UINT(8); infos = (_RMPI * 8)(); reason = wintypes.DWORD()
        if rm.RmGetList(h, ctypes.byref(need), ctypes.byref(n), infos, ctypes.byref(reason)) != 0:
            return None
        for i in range(n.value):
            pid = infos[i].Process.dwProcessId
            if pid == os.getpid():
                continue
            # 0.1.1: 탐색기와 같은 이름 = 실행 파일에 등록된 보이는 이름(FriendlyAppName) — RM 이름은 'Microsoft Excel', 탐색기는 'Excel' (12/1 실측)
            fr = _friendly(_exe_of(pid))
            log.info("사용 중 프로세스 pid=%d RM=%r 보이는 이름=%r", pid, infos[i].strAppName, fr)
            if fr or infos[i].strAppName:
                return fr or infos[i].strAppName
        return None
    except Exception:
        log.exception("사용 중 프로그램(Restart Manager) 찾기 실패 %s", path)
        return None
    finally:
        rm.RmEndSession(h)


def app_name(path):
    """파일을 잡고 있는 프로그램의 이름 (탐색기 창 문구와 같은 것) — 모르면 None"""
    try:
        _ole.CoInitializeEx(None, 2)   # 이미 준비돼 있으면 S_FALSE·다른 방식이면 오류 — 둘 다 그대로 씀
    except OSError:
        pass
    name = _from_rot(path)
    how = "ROT"
    if not name:
        name, how = _from_rm(path), "RM"
    log.info("사용 중 프로그램 %s → %s (%s)", path, name, how if name else "모름")
    return name
