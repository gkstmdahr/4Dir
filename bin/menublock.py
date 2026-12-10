# -*- coding: utf-8 -*-
"""menublock v5 (0.9.175 빌드 1, 12/9 사용자 '옵션 켜있는데 왜 리스트에 안 뜨지? 전체 보기 누르면 나온다'): 글자 줄 중 '전체 보기' 때만 보인 것 = 위 목록에서 꺼진 프로그램 항목 (from_off)
menublock v4 (0.9.172 빌드 2, 12/7 사용자 '왜 여기는 아이콘이 없냐': 글자 줄 아이콘 = 메뉴 항목 그림 픽셀)
menublock v3 (0.9.172 빌드 1, 12/7 사용자: 등록된 명령(정적 동사·윈도우 11 명령)도 글자로 숨기기 · 윈도우 기본 = 윈도우 폴더 안 · 메뉴 확장 DLL 이름 목록)
menublock v2 (0.9.171 빌드 2 리뷰: 빈 공장은 CLSID 마다 하나 두고 안 지움 · CLSID 글자 먼저 확인 · 등록 실패면 다음에 다시 ·
목록은 흔한 파일 형식 자리(확장자·ProgID·SystemFileAssociations)와 재 본 CLSID 까지 · 네트워크 경로 DLL 은 파일 정보 안 읽음 · 막힘 횟수 이름별)
menublock v1 (0.9.171 빌드 2, 12/6 사용자 '메뉴에서 빼면 호출을 안 해야 되는 거 아닌가… 4dir에서만 일단 구현해봐. 속도 체크 해보고.')
우클릭 메뉴 항목 끄기 (4Dir 안에서만). 시험 _dev\\qe352_ext_block_spike.py 의 '방법 D':
메뉴를 만드는 STA 스레드에서 끈 확장의 CLSID 를 CoRegisterClassObject(CLSCTX_INPROC_SERVER, REGCLS_MULTIPLEUSE) 로
'빈 공장' 에 등록 → 셸이 그 확장을 만들려 하면 CreateInstance 가 CLASS_E_CLASSNOTAVAILABLE → 그 DLL 은 아예 안 올라옴(호출 없음).
레지스트리는 안 바꿈 · 윈도우 탐색기 등 다른 프로그램엔 영향 없음 · 등록한 스레드(아파트)에서만 막힘 (다른 STA 스레드는 그대로 만들어짐, qe353).

- handlers(measured, info): 우클릭 메뉴에 붙는 확장 목록 — kind 'menu' 끌 수 있음 / 'cmd' 끌 수 없음(윈도우 11 새 메뉴 명령)
- set_off(clsids, names): 끈 목록 바꿈 (설정 ctx_ext_off). 스레드마다 다음 apply 때 다시 등록·해제.
- apply_on_this_thread(): 지금 스레드에 막기 등록 (이미 같은 목록이면 아무것도 안 함). 반환: 막은 이름 목록
- revoke_on_this_thread(): 지금 스레드의 막기 해제 ('윈도우 메뉴 전체 보기' · 예전 방식 화면 스레드는 메뉴 끝나면 · 스레드 끝날 때)
- blocked_calls(): CLSID → 셸이 만들려다 막힌 횟수(모든 스레드) / thread_hits()·hits_since(snap): 지금 스레드에서 이름 → 그 뒤 막힌 횟수
"""
import ctypes
import ctypes.wintypes as wt
import logging
import os
import threading
import winreg

VERSION = "menublock v5"
log = logging.getLogger("QE.block")

KEYS = ["*", "AllFilesystemObjects", "Directory", "Directory\\Background", "Folder", "Drive"]
# v2: 흔한 형식 — 확장자 자리·ProgID·SystemFileAssociations\.확장자·\<인식 종류> 에 붙은 확장까지 (menuprobe.class_keys 와 같은 자리)
COMMON_EXTS = [".jpg", ".png", ".gif", ".bmp", ".webp", ".heic", ".psd", ".mp4", ".mkv", ".avi", ".mov", ".mp3", ".wav", ".flac",
               ".txt", ".log", ".md", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp", ".zip", ".7z", ".rar",
               ".exe", ".msi", ".lnk", ".html", ".svg"]
PERCEIVED = ["image", "video", "audio", "text", "document", "compressed"]
_ole = ctypes.WinDLL("ole32")   # 따로 불러 argtypes 가 다른 모듈과 안 섞이게


class GUID(ctypes.Structure):
    _fields_ = [("d1", wt.DWORD), ("d2", wt.WORD), ("d3", wt.WORD), ("d4", ctypes.c_ubyte * 8)]


_ole.CLSIDFromString.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(GUID)]
_ole.CLSIDFromString.restype = ctypes.c_long
_ole.CoRegisterClassObject.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.DWORD)]
_ole.CoRegisterClassObject.restype = ctypes.c_long
_ole.CoRevokeClassObject.argtypes = [wt.DWORD]
_ole.CoRevokeClassObject.restype = ctypes.c_long


def _guid(s):
    g = GUID()
    hr = _ole.CLSIDFromString(s, ctypes.byref(g))
    if hr < 0:
        raise OSError(f"CLSID 글자 이상 {s} hr=0x{hr & 0xFFFFFFFF:08X}")
    return g


IID_IUnknown = bytes(_guid("{00000000-0000-0000-C000-000000000046}"))
IID_IClassFactory = bytes(_guid("{00000001-0000-0000-C000-000000000046}"))
CLASS_E_CLASSNOTAVAILABLE = 0x80040111 - (1 << 32)
E_NOINTERFACE = 0x80004002 - (1 << 32)

QI_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
REF_T = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
CI_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
LS_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)


class _VT(ctypes.Structure):
    _fields_ = [("qi", QI_T), ("addref", REF_T), ("release", REF_T), ("create", CI_T), ("lock", LS_T)]


class _OBJ(ctypes.Structure):
    _fields_ = [("vt", ctypes.POINTER(_VT))]


_lock = threading.Lock()
_off = {}            # CLSID(대문자, 중괄호) → 이름
_gen = [0]           # 목록이 바뀔 때마다 +1
_fact = {}           # v2: CLSID → (_OBJ, 주소, GUID) — 한 번 만들면 프로세스 끝까지 둠 (해제 실패해도 COM 이 가리키는 곳이 살아 있게)
_by_addr = {}        # 공장 주소 → CLSID
_calls = {}          # CLSID → 막은 횟수 (CreateInstance 불림)
_tls = threading.local()


def _qi(this, riid, ppv):
    if bytes(riid.contents) in (IID_IUnknown, IID_IClassFactory):
        ppv[0] = this
        return 0
    ppv[0] = None
    return E_NOINTERFACE


def _addref(this):
    return 2


def _release(this):
    return 1


def _create(this, outer, riid, ppv):
    c = _by_addr.get(this, "?")
    _calls[c] = _calls.get(c, 0) + 1
    h = getattr(_tls, "hits", None)   # 이 스레드에서 막힌 횟수 (STA 등록이라 부르는 스레드 = 등록한 스레드)
    if h is None:
        h = _tls.hits = {}
    h[c] = h.get(c, 0) + 1
    if ppv:
        ppv[0] = None
    return CLASS_E_CLASSNOTAVAILABLE


def _lockserver(this, f):
    return 0


_VTBL = _VT(QI_T(_qi), REF_T(_addref), REF_T(_release), CI_T(_create), LS_T(_lockserver))


def norm(clsid):
    c = (clsid or "").strip().upper() if isinstance(clsid, str) else ""
    if c and not c.startswith("{"):
        c = "{" + c + "}"
    return c


def _factory(c):
    """CLSID 하나에 빈 공장 하나 (처음 부를 때 만들고 계속 씀). CLSID 글자가 이상하면 OSError"""
    with _lock:
        f = _fact.get(c)
        if f is None:
            g = _guid(c)   # v2: 글자 먼저 확인 (이상하면 공장도 안 만듦)
            o = _OBJ(ctypes.pointer(_VTBL))
            addr = ctypes.addressof(o)
            f = _fact[c] = (o, addr, g)
            _by_addr[addr] = c
        return f


def set_off(clsids, names=None):
    """끈 CLSID 목록 (설정 ctx_ext_off). names: CLSID → 이름 (로그용)"""
    d = {}
    for c in clsids or ():
        c = norm(c)
        if c:
            d[c] = (names or {}).get(c) or c
    with _lock:
        if d != _off:
            _off.clear()
            _off.update(d)
            _gen[0] += 1
            for k in [k for k, v in _from_off.items() if v is False]:   # v5: 끈 목록이 바뀌면 '보통 메뉴에 보임' 기록은 다시 봄
                _from_off.pop(k)
            log.info("우클릭 메뉴 끈 항목 %d개: %s (%s)", len(d), ", ".join(d.values()) or "없음", VERSION)


def off_list():
    with _lock:
        return dict(_off)


def apply_on_this_thread():
    """지금 스레드(STA)에 막기 등록. 반환: 막은 이름 목록 (지금 이 스레드에 걸려 있는 것).
    v2: 하나라도 등록 실패면 세대를 기록하지 않음 → 다음 apply 때 다시 해 봄
    v3: 글자로 숨기기도 이 스레드에서 켬 (revoke 때 끔)"""
    _tls.hide_text = True
    st = getattr(_tls, "st", None)
    if st is None:
        st = _tls.st = {"gen": -1, "cookies": []}
    with _lock:
        gen, want = _gen[0], dict(_off)
    if st["gen"] == gen:
        return [n for _c, n, _k in st["cookies"]]
    _revoke(st)
    fails = 0
    for c, n in want.items():
        try:
            _o, addr, g = _factory(c)
            cookie = wt.DWORD()
            hr = _ole.CoRegisterClassObject(ctypes.byref(g), addr, 1, 1, ctypes.byref(cookie))   # INPROC_SERVER · MULTIPLEUSE
            if hr < 0:
                fails += 1
                log.warning("우클릭 메뉴 항목 끄기 등록 실패 %s %s hr=0x%08X (스레드 %d)", n, c, hr & 0xFFFFFFFF, threading.get_native_id())
                continue
            st["cookies"].append((c, n, cookie.value))
        except Exception as e:
            fails += 1
            log.warning("우클릭 메뉴 항목 끄기 등록 실패 %s %s: %s", n, c, e)
    st["gen"] = gen if not fails else -1
    if want:
        log.info("우클릭 메뉴 끄기 등록 %d/%d개 (스레드 %d)%s", len(st["cookies"]), len(want), threading.get_native_id(),
                 f" · 실패 {fails}개는 다음 메뉴 때 다시" if fails else "")
    return [n for _c, n, _k in st["cookies"]]


def _revoke(st):
    for c, n, cookie in st["cookies"]:
        hr = _ole.CoRevokeClassObject(cookie)
        if hr < 0:   # 공장은 _fact 에 그대로 있으므로 COM 이 계속 가리켜도 안전
            log.warning("우클릭 메뉴 끄기 해제 실패 %s hr=0x%08X (스레드 %d)", n, hr & 0xFFFFFFFF, threading.get_native_id())
    st["cookies"] = []
    st["gen"] = -1


def revoke_on_this_thread():
    """지금 스레드의 막기 해제 (다음 apply 때 다시 등록). 반환: 해제한 수. v3: 글자로 숨기기도 끔"""
    _tls.hide_text = False
    st = getattr(_tls, "st", None)
    if st is None or not st["cookies"]:
        if st is not None:
            st["gen"] = -1
        return 0
    n = len(st["cookies"])
    _revoke(st)
    return n


def blocked_calls():
    """막은 횟수 (확장 CLSID → 셸이 만들려다 막힌 횟수)"""
    return dict(_calls)


def thread_hits():
    """지금 스레드에서 막힌 횟수 {CLSID: 횟수} (복사본) — hits_since 의 기준점"""
    return dict(getattr(_tls, "hits", None) or {})


def hits_since(snap):
    """snap(= thread_hits() 앞서 찍은 것) 뒤로 지금 스레드에서 막힌 횟수 {이름: 횟수} (0 은 빼고)"""
    names = off_list()
    out = {}
    for c, k in thread_hits().items():
        d = k - snap.get(c, 0)
        if d > 0:
            out[names.get(c, c)] = d
    return out


# ---------------------------------------------------------------- v3 글자로 숨기기 (등록된 명령 · 윈도우 11 명령 등 확장 목록에 없는 것)
_text_off = set()     # 숨길 메뉴 글자 (shellops._menu_plain 모양: 단축 글자·& 빼고 소문자)
_seen = {}            # 우클릭 메뉴 맨 윗단에 나온 글자 → 보인 글자 그대로 (설정 창 목록용)
_seen_icon = {}       # v4: 글자 → (폭, 높이, BGRA 바이트) — 메뉴 항목에 붙은 그림 (없으면 안 넣음)
SEEN_MAX = 300


def set_text_off(texts):
    """설정 ctx_text_off (글자 목록)"""
    d = {str(t).strip().lower() for t in (texts or ()) if str(t).strip()}
    with _lock:
        if d != _text_off:
            _text_off.clear()
            _text_off.update(d)
            log.info("우클릭 메뉴 글자로 숨기기 %d개: %s", len(d), ", ".join(sorted(d)) or "없음")


def text_off():
    with _lock:
        return set(_text_off)


def hiding_texts():
    """지금 스레드에서 글자로 숨기기를 할지 (apply 뒤 · revoke 전, '전체 보기' 면 안 함)"""
    return bool(getattr(_tls, "hide_text", False)) and bool(_text_off)


_last_normal = set()  # v5: 마지막 보통 메뉴(막기 건 것) 맨 윗단 글자
_from_off = {}        # v5: 글자 → True(전체 보기 때만 보임 = 꺼진 프로그램 항목) / False(보통 메뉴에도 보임). 이번 실행에서 본 것만


def note_seen(items):
    """items = [(비교 글자, 보인 글자)] 또는 [(비교 글자, 보인 글자, 아이콘)] — 메뉴를 만들 때마다 (아무 스레드)
    v5: 보통 메뉴면 그 글자들 = 꺼진 프로그램 항목 아님. 전체 보기 메뉴면 바로 앞 보통 메뉴(같은 선택)에 없던 글자 = 꺼진 프로그램 항목"""
    items = list(items)
    normal = bool(getattr(_tls, "hide_text", False))
    keys = {it[0] for it in items if it[0]}
    with _lock:
        if normal:
            _last_normal.clear()
            _last_normal.update(keys)
            for k in keys:
                _from_off[k] = False
        else:
            cand = {k for k in keys - _last_normal if _from_off.get(k) is not False}   # 보통 메뉴에 한 번이라도 보였으면 아님 (윈도우 11 항목이 처음 메뉴에만 늦게 붙는 것 대비)
            new = sorted(k for k in cand if _from_off.get(k) is not True)
            for k in cand:
                _from_off[k] = True
            if new:
                log.info("전체 보기 때만 보인 글자 (꺼진 프로그램 항목) %d개: %s", len(new), ", ".join(new))
        for it in items:
            k, shown = it[0], it[1]
            if k and k not in _seen:
                if len(_seen) >= SEEN_MAX:
                    old = next(iter(_seen))
                    _seen.pop(old)
                    _seen_icon.pop(old, None)
                _seen[k] = shown
            if k and len(it) > 2 and it[2] and k not in _seen_icon:
                _seen_icon[k] = it[2]


def has_icon(k):
    with _lock:
        return k in _seen_icon


def seen_icons():
    with _lock:
        return dict(_seen_icon)


def seen_texts():
    with _lock:
        return dict(_seen)


def from_off_merge(saved):
    """v5: 설정에 남긴 목록(saved) + 이번 실행에서 본 것 → 꺼진 프로그램 항목 글자 모음 (보통 메뉴에 보인 건 뺌)"""
    with _lock:
        d = dict(_from_off)
    out = {k for k in (saved or ()) if isinstance(k, str) and d.get(k) is not False}
    out.update(k for k, v in d.items() if v)
    return out


_dll_cache = {"t": 0.0, "names": frozenset()}


def menu_dll_names(max_age=600):
    """우클릭 메뉴 확장 DLL 파일 이름(소문자) 모음 — 느린 순간 알림이 '끌 수 있는 항목' 일 때만 뜨게 (10분 저장)"""
    import time as _t
    if _t.time() - _dll_cache["t"] < max_age and _dll_cache["names"]:
        return _dll_cache["names"]
    out = set()
    R = winreg.HKEY_CLASSES_ROOT
    for key in class_keys():
        for hname in _subkeys(R, key + "\\shellex\\ContextMenuHandlers"):
            v = _reg_default(R, f"{key}\\shellex\\ContextMenuHandlers\\{hname}") or ""
            c = norm(v if str(v).startswith("{") else hname)
            if c.startswith("{") and len(c) == 38:
                p, _t2 = _dll(c)
                if p:
                    out.add(os.path.basename(p).lower())
    _dll_cache.update(t=_t.time(), names=frozenset(out))
    return _dll_cache["names"]


# ---------------------------------------------------------------- 목록 (설정 창)
def _reg_default(root, sub):
    try:
        with winreg.OpenKey(root, sub) as k:
            return winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None


def _reg_value(root, sub, name):
    try:
        with winreg.OpenKey(root, sub) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _subkeys(root, sub):
    out = []
    try:
        with winreg.OpenKey(root, sub) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except OSError:
        pass
    return out


def _dll(clsid):
    p = _reg_default(winreg.HKEY_CLASSES_ROOT, f"CLSID\\{clsid}\\InprocServer32")
    if p:
        p = os.path.expandvars(str(p)).strip('"')
    title = _reg_default(winreg.HKEY_CLASSES_ROOT, f"CLSID\\{clsid}") or ""
    return p or "", str(title)


_WINDIR = os.path.normcase(os.environ.get("SystemRoot") or os.environ.get("windir") or "C:\\Windows").rstrip("\\") + "\\"
_k32 = ctypes.WinDLL("kernel32")
_k32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
_k32.GetDriveTypeW.restype = ctypes.c_uint


def _local(path):
    """v2: 네트워크(\\\\서버·연결 드라이브)·없는 드라이브면 False — 파일 확인·버전 정보 읽기로 멈추지 않게"""
    if not path or path.startswith("\\\\") or path.startswith("//"):
        return False
    drv = os.path.splitdrive(path)[0]
    if not drv:
        return False
    return _k32.GetDriveTypeW(drv + "\\") in (2, 3, 6)   # 이동식·고정·램 (4 네트워크·5 CD·1 없음은 건너뜀)


def is_windows(path, company):
    """윈도우 기본 항목인가 — 끌 때 한 번 묻기.
    v3 (12/7 사용자 'PowerToys 가 윈도우 기본?'): 윈도우 폴더 안 + 회사가 Microsoft(또는 정보 없음).
    Program Files 의 Microsoft 프로그램(PowerToys 등)은 다른 프로그램, 윈도우 폴더 안이라도 회사가 다르면(NVIDIA) 다른 프로그램"""
    c = (company or "").strip().lower()
    if c and not c.startswith("microsoft"):
        return False
    return os.path.normcase(path or "").startswith(_WINDIR)


def class_keys():
    """v2: 목록을 찾는 HKCR 자리 — 기본 자리 + 흔한 확장자의 확장자·ProgID·SystemFileAssociations\\.확장자·\\<인식 종류>"""
    R = winreg.HKEY_CLASSES_ROOT
    keys = list(KEYS)
    for ext in COMMON_EXTS:
        keys += [ext, "SystemFileAssociations\\" + ext]
        prog = _reg_default(R, ext)
        if prog:
            keys.append(str(prog))
        perc = _reg_value(R, ext, "PerceivedType")
        if perc:
            keys.append("SystemFileAssociations\\" + str(perc))
    keys += ["SystemFileAssociations\\" + p for p in PERCEIVED]
    out, seen = [], set()
    for k in keys:
        if k.lower() not in seen:
            seen.add(k.lower())
            out.append(k)
    return out


def _entry(c, name, title, where, kind, measured, stacksample):
    dll, t2 = _dll(c)
    title = title or t2
    desc, comp = "", ""
    if dll and _local(dll) and os.path.exists(dll):
        desc, comp = stacksample.MODS.describe(os.path.basename(dll), dll)
    if kind == "cmd" and not desc:
        desc = title
    nm = name if not name.startswith("{") else (title or desc or name)
    return {"name": nm, "clsid": c, "dll": dll, "file": os.path.basename(dll), "company": comp, "desc": desc,
            "windows": is_windows(dll, comp), "where": [where], "kind": kind, "ms": (measured or {}).get(c)}


def handlers(measured=None, info=None):
    """우클릭 메뉴 확장 목록 [{name, clsid, dll, file, company, desc, windows, where, kind, ms}] — kind: 'menu' 끌 수 있음 / 'cmd' 끌 수 없음.
    measured: CLSID → ms (menuprobe.LAST) · info: CLSID → {kind, name, where} (menuprobe.LAST_INFO — 목록 자리에 없던 것도 넣음)"""
    import stacksample
    R = winreg.HKEY_CLASSES_ROOT
    seen, out = {}, []
    for key in class_keys():
        for hname in _subkeys(R, key + "\\shellex\\ContextMenuHandlers"):
            v = _reg_default(R, f"{key}\\shellex\\ContextMenuHandlers\\{hname}") or ""
            c = norm(v if str(v).startswith("{") else hname)
            if not c.startswith("{") or len(c) != 38:
                continue
            if c in seen:
                if key not in seen[c]["where"]:
                    seen[c]["where"].append(key)
                continue
            seen[c] = e = _entry(c, hname, "", key, "menu", measured, stacksample)
            out.append(e)
        for verb in _subkeys(R, key + "\\shell"):
            v = _reg_value(R, f"{key}\\shell\\{verb}", "ExplorerCommandHandler")
            if not v:
                continue
            c = norm(str(v))
            if c in seen or len(c) != 38:
                continue
            seen[c] = e = _entry(c, verb, "", key, "cmd", measured, stacksample)
            out.append(e)
    for c, d in (info or {}).items():   # v2: 재 본 것 중 목록 자리에 없던 것
        c = norm(c)
        if c in seen or len(c) != 38:
            continue
        k = "cmd" if d.get("kind") == "command" else "menu"
        seen[c] = e = _entry(c, d.get("name") or c, "", d.get("where") or "?", k, measured, stacksample)
        out.append(e)
    out.sort(key=lambda e: (e["kind"] != "menu", e["windows"], e["name"].lower()))
    return out
