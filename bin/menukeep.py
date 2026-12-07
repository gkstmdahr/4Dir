# -*- coding: utf-8 -*-
"""menukeep v2 (0.9.172 빌드 11, 사용자 결정 '켤 때 미리 붙잡기 후 공개': 붙잡은 도우미 GUID·이름을 4Dir_menuhelpers.json 에 저장 →
4Dir 켤 때 메뉴 스레드에서 차례로 미리 붙잡음(prehold_plan·prehold_one·prehold_done). ClassIndex 에 없는(앱 지움)·실패한 것은 파일에서 뺌)
menukeep v1 (0.9.172 빌드 10, 12/7 사용자 '미리 구웠다가 못 펼치나?' → '붙잡아 두기를 옵션으로 넣고 기본체크 해라')

윈도우 11 새 방식 우클릭 항목(사진·그림판·Clipchamp·PowerToys·VS Code·OneDrive·TortoiseSVN 새 메뉴 등)은
항목마다 도우미 프로그램(dllhost.exe /Processid:{CLSID})이 따로 뜨고, 몇 초 안 쓰면 스스로 꺼진다.
쉬었다 우클릭하면 10개 남짓이 차례로 다시 떠서 4초 (12/7 실측: 40초 쉼 4.5초 → 붙잡아 두면 0.74~0.81초, 전용 메모리 약 93MB).

메뉴 스레드(menuhost, STA)가 메뉴를 만들기 전·후 dllhost 목록을 비교해, 새로 뜬 도우미 중 패키지 COM 클래스
(HKCR\\PackagedCom\\ClassIndex 에 있는 것)를 CoCreateInstance 로 하나 만들어 들고 있는다 → 도우미가 안 꺼짐.
4Dir 가 끝나면 프로세스와 함께 놓임. 설정을 끄면 release_all().
다른 프로그램은 실행 파일 이름(스냅숏)과 명령줄(NtQueryInformationProcess 60)만 읽음 — 스레드·메모리는 안 건드림.
모든 함수는 메뉴 스레드에서만 부른다 (COM 객체가 그 스레드 것).
"""
import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import re
import time
import winreg

log = logging.getLogger("QE.menukeep")
VERSION = "menukeep v2"
ENABLED = [True]        # 설정 ctx_keep_helpers (main 이 넣음)
_held = {}              # GUID(대문자) → (객체, 이름, pid)
_failed = {}            # GUID → 오류 (켠 동안 다시 안 함)
_pkg = None             # GUID → 패키지 이름
STORE = None            # v2: 붙잡았던 목록 파일 (본체가 DATA_DIR/4Dir_menuhelpers.json, 시험은 LOG_DIR)
_saved = {}             # v2: GUID → 이름 (파일 내용, 설정을 꺼도 지우지 않음)
_pre = {}               # v2: 켤 때 미리 붙잡기 진행 (메뉴 스레드에서만)

_k32 = ctypes.windll.kernel32
_nt = ctypes.windll.ntdll
TH32CS_SNAPPROCESS = 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _PE(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wt.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


_k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
_k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PE)]
_k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PE)]
_k32.OpenProcess.restype = wt.HANDLE
_k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_k32.CloseHandle.argtypes = [wt.HANDLE]
_nt.NtQueryInformationProcess.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG)]


def snap():
    """지금 떠 있는 dllhost.exe pid 집합 (스냅숏 한 번, 몇 ms). 끄면 None"""
    if not ENABLED[0]:
        return None
    out = set()
    h = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not h or h == wt.HANDLE(-1).value:
        return out
    try:
        pe = _PE()
        pe.dwSize = ctypes.sizeof(_PE)
        ok = _k32.Process32FirstW(h, ctypes.byref(pe))
        while ok:
            if pe.szExeFile.lower() == "dllhost.exe":
                out.add(pe.th32ProcessID)
            ok = _k32.Process32NextW(h, ctypes.byref(pe))
    finally:
        _k32.CloseHandle(h)
    return out


def _cmdline(pid):
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        need = wt.ULONG(0)
        _nt.NtQueryInformationProcess(h, 60, None, 0, ctypes.byref(need))   # ProcessCommandLineInformation
        if not need.value:
            return ""
        buf = ctypes.create_string_buffer(need.value)
        if _nt.NtQueryInformationProcess(h, 60, buf, need.value, ctypes.byref(need)) != 0:
            return ""
        n = ctypes.c_ushort.from_buffer(buf, 0).value            # UNICODE_STRING.Length (바이트)
        p = ctypes.c_void_p.from_buffer(buf, ctypes.sizeof(ctypes.c_void_p)).value
        return ctypes.wstring_at(p, n // 2) if p else ""
    finally:
        _k32.CloseHandle(h)


def _packaged():
    global _pkg
    if _pkg is None:
        _pkg = {}
        try:
            k = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"PackagedCom\ClassIndex")
            i = 0
            while True:
                try:
                    c = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                try:
                    _pkg[c.upper()] = winreg.EnumKey(winreg.OpenKey(k, c), 0).split("_")[0]
                except OSError:
                    _pkg[c.upper()] = "?"
        except OSError:
            log.info("패키지 COM 목록 없음 (HKCR\\PackagedCom\\ClassIndex)")
    return _pkg


def after_build(before, tag=""):
    """메뉴 만든 뒤(메뉴 스레드): 그동안 새로 뜬 도우미를 붙잡음. 반환 새로 붙잡은 수"""
    if before is None or not ENABLED[0]:
        return 0
    t0 = time.perf_counter()
    try:
        new = snap() - before
    except Exception:
        log.exception("도우미 목록 실패")
        return 0
    if not new:
        return 0
    import pythoncom
    pk = _packaged()
    got, seen = [], []
    for pid in sorted(new):
        try:
            cl = _cmdline(pid)
        except Exception:
            cl = ""
        m = re.search(r"/processid:(\{[0-9a-f-]{36}\})", cl, re.I)
        if not m:
            seen.append(f"pid {pid} 명령줄 모름")
            continue
        g = m.group(1).upper()
        name = pk.get(g)
        if name is None:
            seen.append(f"{g} 패키지 아님")
            continue
        if g in _held or g in _failed:
            continue
        try:
            o = pythoncom.CoCreateInstance(g, None, pythoncom.CLSCTX_LOCAL_SERVER, pythoncom.IID_IUnknown)
            _held[g] = (o, name, pid)
            got.append(name)
            _saved[g] = name   # v2
        except Exception as e:
            _failed[g] = str(e)[:120]
            log.info("도우미 붙잡기 실패 %s %s: %s", name, g, _failed[g])
    if got:
        _save()
    log.info("도우미 %s 새로 뜸 %d개 → 붙잡음 %d개 %s · 지금 붙잡은 것 %d개 (%.0fms)%s", tag, len(new), len(got), got, len(_held),
             (time.perf_counter() - t0) * 1000, (" · 안 잡음 " + ", ".join(seen)) if seen else "")
    return len(got)


def release_all(why=""):
    n = len(_held)
    names = [v[1] for v in _held.values()]
    _held.clear()
    _failed.clear()
    if n:
        log.info("도우미 놓음 %d개 (%s): %s", n, why, names)
    return n


def held():
    return [(g, v[1]) for g, v in _held.items()]


# ---------------------------------------------------------------- v2: 목록 파일 · 켤 때 미리 붙잡기
def load(path):
    """본체 시작 때(화면 스레드): 지난번 붙잡았던 목록 읽기. 반환 개수"""
    global STORE
    STORE = path
    _saved.clear()
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            for g, n in (d.get("helpers") or {}).items():
                if re.fullmatch(r"\{[0-9A-Fa-f-]{36}\}", g or ""):
                    _saved[g.upper()] = str(n)
        log.info("도우미 목록 읽음 %d개 (%s)", len(_saved), path)
    except Exception:
        log.exception("도우미 목록 읽기 실패: %s", path)
    return len(_saved)


def _save():
    if not STORE:
        return False
    try:
        tmp = STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"helpers": dict(sorted(_saved.items())), "when": time.strftime("%Y-%m-%d %H:%M:%S"), "by": VERSION},
                      f, ensure_ascii=False, indent=1)
        os.replace(tmp, STORE)
        log.info("도우미 목록 저장 %d개", len(_saved))
        return True
    except Exception:
        log.exception("도우미 목록 저장 실패: %s", STORE)
        return False


def saved():
    return dict(_saved)


def prehold_plan():
    """메뉴 스레드: 켤 때 미리 붙잡을 목록 [(GUID, 이름)]. ClassIndex 에 없는 것(앱 지움)은 파일에서 뺌"""
    _pre.clear()
    _pre.update({"t0": time.perf_counter(), "ms": 0.0, "n": 0, "ok": [], "fail": [], "skip": [], "gone": []})
    if not ENABLED[0]:
        return []
    pk = _packaged()
    todo = []
    for g, n in list(_saved.items()):
        if g not in pk:
            _saved.pop(g, None)
            _pre["gone"].append(n)
        elif g in _held:
            _pre["skip"].append(f"{n} 이미 붙잡음")
        elif g in _failed:
            _pre["skip"].append(f"{n} 전에 실패")
        else:
            todo.append((g, pk.get(g) or n))
    _pre["n"] = len(todo)
    if _pre["gone"]:
        log.info("도우미 목록에서 뺌 (지금 패키지 COM 에 없음 — 앱 지움): %s", _pre["gone"])
        _save()
    return todo


def prehold_one(g, name):
    """메뉴 스레드: 하나 붙잡기. 반환 True/False (꺼져 있거나 이미 붙잡음이면 None)"""
    if not ENABLED[0]:
        _pre.setdefault("skip", []).append(f"{name} 설정 꺼짐")
        return None
    if g in _held:
        return None
    import pythoncom
    t = time.perf_counter()
    try:
        o = pythoncom.CoCreateInstance(g, None, pythoncom.CLSCTX_LOCAL_SERVER, pythoncom.IID_IUnknown)
        _held[g] = (o, name, None)
        _pre.setdefault("ok", []).append(name)
        r = True
    except Exception as e:
        _failed[g] = str(e)[:120]
        _saved.pop(g, None)
        _pre.setdefault("fail", []).append(name)
        log.info("켤 때 도우미 붙잡기 실패 %s %s: %s → 목록에서 뺌", name, g, _failed[g])
        _save()
        r = False
    ms = (time.perf_counter() - t) * 1000
    _pre["ms"] = _pre.get("ms", 0.0) + ms
    log.debug("켤 때 도우미 %s %s %.0fms", name, "붙잡음" if r else "실패", ms)
    return r


def prehold_done():
    """메뉴 스레드: 요약 한 줄. 반환 (목록 수, 붙잡은 수)"""
    p = _pre
    if not p:
        return 0, 0
    wall = (time.perf_counter() - p.get("t0", time.perf_counter())) * 1000
    skip = p.get("skip", []) + [f"{n} 앱 없음" for n in p.get("gone", [])] + [f"{n} 실패" for n in p.get("fail", [])]
    log.info("켤 때 도우미 미리 붙잡기 %d개 중 %d개 (%s) %.0fms (걸린 시간 %.0fms) · 지금 붙잡은 것 %d개%s", p.get("n", 0), len(p.get("ok", [])),
             ", ".join(p.get("ok", [])) or "없음", p.get("ms", 0.0), wall, len(_held), (" · 건너뜀 " + ", ".join(skip)) if skip else "")
    return p.get("n", 0), len(p.get("ok", []))
