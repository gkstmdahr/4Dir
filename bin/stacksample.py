# -*- coding: utf-8 -*-
"""stacksample v2 (0.9.171 빌드 1 리뷰: 보호 타이머 60ms·한 번 터지면 그 기록 중단·늦은 정지 표본 버림·프레임마다 시간 검사 ·
알림은 만들기·하위 메뉴·재기 단계 표본 5개 이상만(떠 있던 시간 뺀 초) · 실제 장치 x64 아니면 끔 · 범인 후보 윈도우 폴더 밖 1순위 ·
원본 표본 300개 상한·모듈 폴더(%USERPROFILE% 가림) · 끄기: 설정 stack_sample / QE_NO_STACK_SAMPLE=1 · 핸들은 watch() 때 열고 우리 프로세스 확인)
stacksample v1 (0.9.171 빌드 1, 12/6 사용자 '왜 자꾸 와리가리? 모든 상황을 가정해서 한 번에 모든 로그를 받자')
느린 순간 기록: 어떤 스레드(메뉴 스레드·화면 스레드·재기 프로세스)가 0.5초 넘게 한 일에 묶여 있으면,
감시 스레드가 100ms 마다 그 스레드를 잠깐 멈추고(SuspendThread) 네이티브 호출 위치(스택)를 읽고 바로 다시 돌린다(ResumeThread).
끝나면 '어느 프로그램 파일(DLL) 안에서 시간을 썼는지' 요약 → 중국 사용자 다음 보고 한 번으로 느린 DLL 이름이 나오게.

쓰는 법:  w = watch(native_tid, "메뉴 스레드 만들기")   ...느릴 수 있는 일...   s = w.stop()   → None(0.5초 안에 끝남) 또는 요약 dict
          set_stage("항목채우기")  — 지금 스레드의 기록에 단계 이름 (shellops 가 부름). set_stage("메뉴 떠 있음", pause=True) = 그동안 안 잼
안전:
- 정지 중에는 로그·잠금·모듈 열거·버전 정보 같은 API 를 부르지 않음. 프레임 주소만 고정 배열에 담고, 다시 돌린 뒤 해석.
- 정지·되감기 호출은 파이썬 잠금(GIL)을 쥔 채(ctypes.PyDLL) — 대상 스레드가 GIL 을 쥔 채 멈추는 일이 없게.
- 혹시 정지 중 되감기가 막혀도 윈도우 타이머(파이썬 없이)가 250ms 뒤 대상 스레드를 다시 돌림.
- 자기 자신(감시 스레드)은 대상이 안 됨. 화면 스레드는 allow_ui=True 로 부른 경우만(멈춤 감시·예전 방식).
- 32비트 파이썬·x64 아닌 PC 면 꺼짐. 실패는 조용히 로그만.
"""
import bisect
import collections
import ctypes
import ctypes.wintypes as wt
import logging
import os
import platform
import struct
import sys
import threading
import time

VERSION = "stacksample v2"
log = logging.getLogger("QE.stack")
DELAY = 0.5             # 이보다 오래 걸린 일만 잰다
INTERVAL = 0.1          # 표본 간격
MAX_FRAMES = 40         # 표본 하나에 담는 프레임
SHOW_FRAMES = 25        # 요약 스택에 보이는 프레임
MAX_SAMPLES = 3000      # 한 기록에 담는 최대 표본 (5분)
GUARD_MS = 60           # v2: 정지가 이보다 길면 윈도우 타이머가 다시 돌림 (한 번이라도 터지면 그 기록 중단)
RAW_SAMPLES = 300       # v2: 기록 하나당 원본 표본 줄 상한
NOTICE_MIN = 5          # v2: 알림은 표본 이만큼 이상일 때만
NOTICE_STAGES = {"디스크 확인", "시험 지연", "만들기 객체", "항목채우기", "하위 메뉴", "재기"}   # v2: 알림을 낼 수 있는 단계 (만들기·하위 메뉴·재기)
RAW_MAX = 2_000_000     # slow_stacks.log 크기 제한 (넘으면 .1 로 회전)

def _native_x64():
    """v2: 실제 장치가 x64 인가 (ARM64 PC 의 x64 흉내 실행이면 False). IsWow64Process2 없으면(옛 윈도우 10) platform 으로"""
    try:
        k = ctypes.windll.kernel32
        f = k.IsWow64Process2
        f.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
        pm, nm = ctypes.c_ushort(), ctypes.c_ushort()
        k.GetCurrentProcess.restype = wt.HANDLE
        if f(k.GetCurrentProcess(), ctypes.byref(pm), ctypes.byref(nm)):
            return nm.value == 0x8664
    except Exception:
        pass
    return platform.machine().upper() in ("AMD64", "X86_64")


ENABLED = struct.calcsize("P") == 8 and _native_x64()
ON_SLOW = [None]        # 메뉴 스레드 쪽 요약이 나오면 부름 (main 이 알림 — 같은 DLL 은 한 번)
_ENV_OFF = os.environ.get("QE_NO_STACK_SAMPLE", "") == "1"
_cfg = {"log_dir": os.environ.get("QE_STACK_LOG_DIR", ""), "own_dirs": [], "ui_tid": 0,
        "on": os.environ.get("QE_NO_STACK_SAMPLE", "") != "1"}

# 윈도우 기본(범인 후보에서 뺌) — 시스템 폴더 안의 이 이름들만
BASIC = {
    "ntdll.dll", "kernel32.dll", "kernelbase.dll", "combase.dll", "rpcrt4.dll", "win32u.dll", "user32.dll", "gdi32.dll",
    "gdi32full.dll", "shell32.dll", "windows.storage.dll", "ole32.dll", "oleaut32.dll", "shlwapi.dll", "shcore.dll",
    "sechost.dll", "advapi32.dll", "msvcrt.dll", "ucrtbase.dll", "msvcp_win.dll", "bcryptprimitives.dll", "cfgmgr32.dll",
    "propsys.dll", "comctl32.dll", "uxtheme.dll", "profapi.dll", "kernel.appcore.dll", "coremessaging.dll",
    "coreuicomponents.dll", "msctf.dll", "imm32.dll", "clbcatq.dll", "wintypes.dll", "cryptbase.dll", "sspicli.dll",
    "version.dll", "powrprof.dll", "umpdc.dll", "bcrypt.dll", "crypt32.dll", "msasn1.dll", "wldp.dll", "textinputframework.dll",
}
_RPC = ("NtAlpcSendWaitReceivePort", "NtRequestWaitReplyPort", "NtAlpcConnectPort", "NtSecureConnectPort", "NtConnectPort",
        "ZwAlpcSendWaitReceivePort")
_FILE = ("NtReadFile", "NtWriteFile", "NtCreateFile", "NtOpenFile", "NtQueryAttributesFile", "NtQueryFullAttributesFile",
         "NtQueryDirectoryFile", "NtQueryDirectoryFileEx", "NtQueryInformationFile", "NtSetInformationFile", "NtFsControlFile",
         "NtDeviceIoControlFile", "NtQueryVolumeInformationFile", "NtFlushBuffersFile", "NtQueryEaFile", "NtQuerySecurityObject",
         "NtCreateSection", "NtMapViewOfSection")
_REG = ("NtOpenKey", "NtOpenKeyEx", "NtQueryValueKey", "NtEnumerateKey", "NtEnumerateValueKey", "NtQueryKey", "NtQueryMultipleValueKey")
_SLEEP = ("NtDelayExecution",)
_WAIT = ("NtWaitForSingleObject", "NtWaitForMultipleObjects", "NtWaitForAlertByThreadId", "NtRemoveIoCompletion",
         "NtRemoveIoCompletionEx", "NtWaitForWorkViaWorkerFactory", "NtUserMsgWaitForMultipleObjectsEx", "NtUserWaitMessage",
         "NtUserGetMessage", "NtWaitForKeyedEvent", "NtSignalAndWaitForSingleObject")

# ---------------------------------------------------------------- 윈도우 함수 (x64 만)
_ok = False
if ENABLED:
    try:
        _pk = ctypes.PyDLL("kernel32.dll")     # GIL 을 쥔 채 부름 (정지 구간용)
        _pn = ctypes.PyDLL("ntdll.dll")
        _pk.SuspendThread.argtypes = [wt.HANDLE]
        _pk.SuspendThread.restype = wt.DWORD
        _pk.ResumeThread.argtypes = [wt.HANDLE]
        _pk.ResumeThread.restype = wt.DWORD
        _pk.GetThreadContext.argtypes = [wt.HANDLE, ctypes.c_void_p]
        _pk.GetThreadContext.restype = wt.BOOL
        _pk.GetExitCodeThread.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        _pk.GetExitCodeThread.restype = wt.BOOL
        _pk.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
        _pk.ReadProcessMemory.restype = wt.BOOL
        _pn.RtlLookupFunctionEntry.argtypes = [ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint64), ctypes.c_void_p]
        _pn.RtlLookupFunctionEntry.restype = ctypes.c_void_p
        _pn.RtlVirtualUnwind.argtypes = [wt.DWORD, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint64), ctypes.c_void_p]
        _pn.RtlVirtualUnwind.restype = ctypes.c_void_p
        _k = ctypes.WinDLL("kernel32", use_last_error=True)   # 정지 구간 밖 (GIL 풀어도 됨)
        _k.OpenThread.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        _k.OpenThread.restype = wt.HANDLE
        _k.CloseHandle.argtypes = [wt.HANDLE]
        _k.GetCurrentProcess.restype = wt.HANDLE
        _k.GetModuleFileNameW.argtypes = [wt.HMODULE, wt.LPWSTR, wt.DWORD]
        _k.GetSystemDirectoryW.argtypes = [wt.LPWSTR, wt.UINT]
        _k.GetWindowsDirectoryW.argtypes = [wt.LPWSTR, wt.UINT]
        _k.GetProcessIdOfThread.argtypes = [wt.HANDLE]
        _k.GetProcessIdOfThread.restype = wt.DWORD
        _k.CreateTimerQueueTimer.argtypes = [ctypes.POINTER(wt.HANDLE), wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                             wt.DWORD, wt.DWORD, ctypes.c_ulong]
        _k.CreateTimerQueueTimer.restype = wt.BOOL
        _k.DeleteTimerQueueTimer.argtypes = [wt.HANDLE, wt.HANDLE, wt.HANDLE]
        _k.DeleteTimerQueueTimer.restype = wt.BOOL
        _k.GetProcAddress.argtypes = [wt.HMODULE, ctypes.c_char_p]
        _k.GetProcAddress.restype = ctypes.c_void_p
        _k.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        _k.GetModuleHandleW.restype = wt.HMODULE
        _psapi = ctypes.WinDLL("psapi")
        _psapi.EnumProcessModulesEx.argtypes = [wt.HANDLE, ctypes.POINTER(wt.HMODULE), wt.DWORD, ctypes.POINTER(wt.DWORD), wt.DWORD]
        _psapi.GetModuleInformation.argtypes = [wt.HANDLE, wt.HMODULE, ctypes.c_void_p, wt.DWORD]
        _ntq = ctypes.WinDLL("ntdll").NtQueryInformationThread
        _ntq.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.ULONG, ctypes.c_void_p]
        _ntq.restype = ctypes.c_long
        _RESUME_ADDR = _k.GetProcAddress(_k.GetModuleHandleW("kernel32"), b"ResumeThread")
        _PROC = _k.GetCurrentProcess()
        _ok = bool(_RESUME_ADDR)
    except Exception:
        log.exception("느린 순간 기록 준비 실패 (끔)")
        _ok = False

CTX_SIZE = 1232
CTX_FULL = 0x10000B          # CONTEXT_AMD64 | CONTROL | INTEGER | FLOATING_POINT
OFF_FLAGS, OFF_RSP, OFF_RIP = 0x30, 0x98, 0xF8
STILL_ACTIVE = 259


def configure(log_dir=None, own_dirs=(), ui_tid=None):
    """main 이 시작 때: 원본 표본 파일 폴더 · 4Dir 자체 폴더(범인 후보에서 뺌) · 화면 스레드 id"""
    if log_dir:
        _cfg["log_dir"] = log_dir
    _cfg["own_dirs"] = [os.path.normcase(os.path.abspath(d)).rstrip("\\") + "\\" for d in own_dirs if d]
    if ui_tid:
        _cfg["ui_tid"] = ui_tid


def available():
    return _ok and _cfg["on"]


def set_enabled(on):
    """v2: 설정 stack_sample (끄면 재기 프로세스도 끄게 환경 변수도)"""
    if _ENV_OFF:   # 사용자가 환경 변수로 끔 → 설정과 상관없이 끔
        on = False
    _cfg["on"] = bool(on)
    if not _cfg["on"]:
        os.environ["QE_NO_STACK_SAMPLE"] = "1"   # 재기 프로세스도 끄게
    elif os.environ.get("QE_NO_STACK_SAMPLE") == "1":
        del os.environ["QE_NO_STACK_SAMPLE"]   # 우리가 넣은 것만 (위 _ENV_OFF 가 아니면)
    log.info("느린 순간 기록 %s (%s, 장치 x64=%s)", "켬" if available() else "끔", VERSION, ENABLED)


# ---------------------------------------------------------------- 모듈 표 (정지 구간 밖에서만)
class _Mods:
    def __init__(self):
        self.starts, self.ents = [], []     # ents: (base, end, name, path)
        self.desc = {}                      # 이름 → (설명, 회사)
        self.exports = {}                   # 이름 → (rva 정렬 목록, 이름 목록)
        self.last_refresh = 0.0
        self.sysdir = ""
        self.windir = ""
        self.sxs = ""
        self.lock = threading.Lock()

    def refresh(self):
        if not _ok:
            return
        if not self.sysdir:
            b = ctypes.create_unicode_buffer(300)
            _k.GetSystemDirectoryW(b, 300)
            self.sysdir = os.path.normcase(b.value).rstrip("\\") + "\\"
            _k.GetWindowsDirectoryW(b, 300)
            self.windir = os.path.normcase(b.value).rstrip("\\") + "\\"
            self.sxs = self.windir + "winsxs\\"
        n = 1024
        while True:
            arr = (wt.HMODULE * n)()
            need = wt.DWORD()
            if not _psapi.EnumProcessModulesEx(_PROC, arr, ctypes.sizeof(arr), ctypes.byref(need), 3):
                return
            if need.value <= ctypes.sizeof(arr):
                break
            n = need.value // ctypes.sizeof(wt.HMODULE) + 16
        mi = (ctypes.c_void_p * 3)()        # MODULEINFO: base, size(DWORD), entry
        ents = []
        buf = ctypes.create_unicode_buffer(600)
        for i in range(need.value // ctypes.sizeof(wt.HMODULE)):
            h = arr[i]
            if not h:
                continue
            if not _psapi.GetModuleInformation(_PROC, h, mi, ctypes.sizeof(mi)):
                continue
            base = mi[0] or 0
            size = ctypes.cast(ctypes.byref(mi, 8), ctypes.POINTER(wt.DWORD))[0]
            _k.GetModuleFileNameW(h, buf, 600)
            p = buf.value
            ents.append((base, base + size, os.path.basename(p), p))
        ents.sort()
        with self.lock:
            self.ents = ents
            self.starts = [e[0] for e in ents]
            self.last_refresh = time.monotonic()

    def find(self, a):
        with self.lock:
            i = bisect.bisect_right(self.starts, a) - 1
            if i >= 0 and self.ents[i][0] <= a < self.ents[i][1]:
                return self.ents[i]
        return None

    def lookup(self, a):
        """주소 → (base, end, 이름, 경로) 또는 None. 못 찾으면 표를 다시 만듦(1초에 한 번까지)"""
        e = self.find(a)
        if e is None and time.monotonic() - self.last_refresh > 1.0:
            try:
                self.refresh()
            except Exception:
                log.exception("모듈 표 갱신 실패")
            e = self.find(a)
        return e

    def describe(self, name, path):
        """파일 설명·회사 (버전 정보) — 모듈마다 한 번"""
        k = name.lower()
        if k in self.desc:
            return self.desc[k]
        d = ("", "")
        try:
            ver = ctypes.WinDLL("version")
            sz = ver.GetFileVersionInfoSizeW(path, None)
            if sz:
                data = ctypes.create_string_buffer(sz)
                if ver.GetFileVersionInfoW(path, 0, sz, data):
                    p, ln = ctypes.c_void_p(), wt.UINT()
                    langs = []
                    if ver.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(ln)) and ln.value >= 4:
                        for j in range(ln.value // 4):
                            lo, hi = struct.unpack_from("<HH", ctypes.string_at(p.value + j * 4, 4))
                            langs.append(f"{lo:04x}{hi:04x}")
                    langs += ["040904b0", "040904e4", "080404b0", "000004b0"]

                    def q(field):
                        for lg in langs:
                            if ver.VerQueryValueW(data, f"\\StringFileInfo\\{lg}\\{field}", ctypes.byref(p), ctypes.byref(ln)) and ln.value:
                                return ctypes.wstring_at(p.value, ln.value).rstrip("\0").strip()
                        return ""
                    d = (q("FileDescription"), q("CompanyName"))
        except Exception:
            log.exception("모듈 설명 읽기 실패 %s", name)
        self.desc[k] = d
        return d

    def symbol(self, ent, a):
        """윈도우 기본 모듈만: 가장 가까운 내보낸 함수 이름 (대기 종류 가르기용)"""
        name = ent[2].lower()
        if name not in BASIC:
            return ""
        tab = self.exports.get(name)
        if tab is None:
            tab = self.exports[name] = _read_exports(ent[0])
        rvas, names = tab
        rva = a - ent[0]
        i = bisect.bisect_right(rvas, rva) - 1
        return f"{names[i]}+0x{rva - rvas[i]:x}" if i >= 0 else ""   # 가장 가까운 내보낸 함수 + 거리 (안쪽 함수면 이름이 다를 수 있음)

    def kind(self, ent):
        """'basic' 윈도우 기본 · 'own' 4Dir 자체(파이썬·Qt 등) · 'other' 범인 후보(윈도우 폴더 밖, 1순위) · 'win' 윈도우 폴더 안 기본 아님(2순위)"""
        p = os.path.normcase(ent[3])
        if ent[2].lower() in BASIC and (p.startswith(self.sysdir) or (self.sxs and p.startswith(self.sxs))):
            return "basic"
        if any(p.startswith(d) for d in _cfg["own_dirs"]):
            return "own"
        if self.windir and p.startswith(self.windir):
            return "win"
        return "other"


def _read_exports(base):
    """메모리에 올라온 PE 의 내보내기 표 → (rva 정렬, 이름). 정지 구간 밖에서만"""
    try:
        sa = ctypes.string_at
        e_lfanew = struct.unpack("<I", sa(base + 0x3C, 4))[0]
        nt = base + e_lfanew
        if sa(nt, 4) != b"PE\0\0":
            return [], []
        exp_rva, exp_size = struct.unpack("<II", sa(nt + 0x18 + 0x70, 8))
        if not exp_rva:
            return [], []
        ed = base + exp_rva
        nfun, nname, afun, aname, aord = struct.unpack("<IIIII", sa(ed + 0x14, 20))
        funcs = struct.unpack(f"<{nfun}I", sa(base + afun, nfun * 4))
        names = struct.unpack(f"<{nname}I", sa(base + aname, nname * 4))
        ords = struct.unpack(f"<{nname}H", sa(base + aord, nname * 2))
        out = {}
        for nr, o in zip(names, ords):
            r = funcs[o]
            if exp_rva <= r < exp_rva + exp_size:
                continue   # 다른 DLL 로 넘김
            out.setdefault(r, ctypes.string_at(base + nr).decode("ascii", "replace"))
        items = sorted(out.items())
        return [x[0] for x in items], [x[1] for x in items]
    except Exception:
        log.exception("내보내기 표 읽기 실패 0x%x", base)
        return [], []


MODS = _Mods()


# ---------------------------------------------------------------- 기록 하나
class Watch:
    def __init__(self, tid, label, delay=DELAY, allow_ui=False, stage=""):
        self.tid, self.label, self.delay = int(tid), label, delay
        self.t0 = time.monotonic()
        self.next = self.t0 + delay
        self.stage = stage
        self.paused = False
        self.paused_since = 0.0
        self.paused_total = 0.0       # v2: 메뉴가 떠 있던 시간 (표시 초에서 뺌)
        self.dropped = 0              # v2: 버린 표본 (정지가 늦게 됨·되감기 시간 넘음)
        self.stopped = False
        self.dead = ""
        self.samples = []            # (경과초, 단계, (프레임 주소...))
        self.susp_total = 0.0
        self.susp_max = 0.0
        self.guard_fired = 0
        self.fail = ""
        self.h = None
        self.teb = 0
        self.lock = threading.Lock()
        self.allow_ui = allow_ui
        self.summary = None

    def _open(self):
        h = _k.OpenThread(0x0002 | 0x0008 | 0x0040, False, self.tid)   # 정지·문맥·정보
        if not h:
            self.dead = f"스레드 열기 실패 {ctypes.get_last_error()}"
            return False
        pid = _k.GetProcessIdOfThread(h)
        if pid != os.getpid():   # v2: 다른 프로세스 스레드(번호 재사용)는 안 멈춤
            _k.CloseHandle(h)
            self.dead = f"우리 프로세스 스레드 아님 (pid {pid})"
            return False
        tbi = (ctypes.c_byte * 48)()
        if _ntq(h, 0, tbi, 48, None) >= 0:
            self.teb = struct.unpack_from("<Q", bytes(tbi), 8)[0]
        self.h = h
        self._ctx = (ctypes.c_byte * (CTX_SIZE + 16))()
        a = ctypes.addressof(self._ctx)
        self._ca = (a + 15) & ~15
        self._flags = ctypes.c_uint32.from_address(self._ca + OFF_FLAGS)
        self._rip = ctypes.c_uint64.from_address(self._ca + OFF_RIP)
        self._rsp = ctypes.c_uint64.from_address(self._ca + OFF_RSP)
        self._fr = (ctypes.c_uint64 * MAX_FRAMES)()
        self._ib = ctypes.c_uint64()
        self._hd = ctypes.c_void_p()
        self._ef = ctypes.c_uint64()
        self._rd = ctypes.c_uint64()
        self._sb = (ctypes.c_uint64 * 2)()   # TEB StackBase · StackLimit
        self._ec = wt.DWORD()
        self._timer = wt.HANDLE()
        return True

    def take(self):
        """감시 스레드에서: 표본 하나. 정지 구간에선 로그·큰 할당·잠금·모듈 API 없음.
        v2: 보호 타이머(GUARD_MS)가 정지보다 먼저 터질 수 있게 늦게 정지되면 바로 풀고 버림 · 프레임마다 시간 검사 ·
        우리 Resume 이 0 을 돌려주면(= 타이머가 먼저 돌림) 그 표본 버리고 이 기록 중단"""
        if self.h is None:
            return
        if len(self.samples) >= MAX_SAMPLES:
            self.dead = f"표본 {MAX_SAMPLES}개 넘음"
            return
        h, ca, fr = self.h, self._ca, self._fr
        lim = GUARD_MS / 1000 * 0.8
        n, bad = 0, ""
        pc = time.perf_counter
        t_g = pc()   # 보호 타이머를 거는 시각 — 여기부터 GUARD_MS 뒤 윈도우가 대상 스레드를 다시 돌림 (파이썬 없이)
        guard = _k.CreateTimerQueueTimer(ctypes.byref(self._timer), None, _RESUME_ADDR, h, GUARD_MS, 0, 0x20 | 0x08)
        if not guard:
            self.dead = "보호 타이머 못 만듦"
            return
        t_s = pc()
        prev = _pk.SuspendThread(h)
        if prev == 0xFFFFFFFF:
            _k.DeleteTimerQueueTimer(None, self._timer, wt.HANDLE(-1))
            self.dead = "정지 실패(끝남?)"
            return
        try:
            if pc() - t_g > GUARD_MS / 2000:
                bad = "늦은 정지"   # 타이머 거는 데 오래 걸림 → 곧 터짐: 바로 풀고 버림
            else:
                _pk.GetExitCodeThread(h, ctypes.byref(self._ec))
                if self._ec.value != STILL_ACTIVE:
                    self.dead = "대상 스레드 끝남"
                    bad = "끝남"
                else:
                    self._flags.value = CTX_FULL
                    if _pk.GetThreadContext(h, ca):
                        hi = lo = 0
                        if self.teb and _pk.ReadProcessMemory(_PROC, self.teb + 8, self._sb, 16, None):
                            hi, lo = self._sb[0], self._sb[1]
                        while n < MAX_FRAMES:
                            if pc() - t_g > lim:
                                bad = "되감기 시간 넘음"
                                break
                            rip = self._rip.value
                            if not rip:
                                break
                            fr[n] = rip
                            n += 1
                            rsp = self._rsp.value
                            if hi and not (lo <= rsp < hi):
                                break
                            fe = _pn.RtlLookupFunctionEntry(rip, ctypes.byref(self._ib), None)
                            if fe:
                                _pn.RtlVirtualUnwind(0, self._ib.value, rip, fe, ca, ctypes.byref(self._hd), ctypes.byref(self._ef), None)
                            elif n == 1:   # 맨 위 잎 함수: 돌아갈 주소가 바로 스택 위
                                if not _pk.ReadProcessMemory(_PROC, rsp, ctypes.byref(self._rd), 8, None):
                                    break
                                self._rip.value = self._rd.value
                                self._rsp.value = rsp + 8
                            else:
                                break
                            if self._rsp.value <= rsp:
                                break   # 스택이 위로 안 감 (되감기 끝·이상)
        except OSError:
            pass   # 되감기 중 잘못된 주소 (ctypes 가 잡음) — 그 표본은 받은 데까지
        finally:
            r = _pk.ResumeThread(h)
            d = pc() - t_s
            _k.DeleteTimerQueueTimer(None, self._timer, wt.HANDLE(-1))   # 이미 돌렸으면 아무 일 없음
        self.susp_total += d
        if d > self.susp_max:
            self.susp_max = d
        if r == 0 and prev == 0:   # 우리가 풀기 전에 이미 풀려 있었음 = 보호 타이머가 먼저 돌림
            self.guard_fired += 1
            self.dead = "보호 타이머로 중단"
            bad = bad or "보호 타이머"
        if bad and bad != "끝남":
            self.dropped += 1
            return
        if n and not bad:
            self.samples.append((time.monotonic() - self.t0, self.stage, tuple(fr[:n])))

    def stop(self, min_n=1):
        """기록 끝. 0.5초 안에 끝났으면(표본 없음)·표본이 min_n 개 미만이면 None(파일도 안 씀). 아니면 요약 dict (원본 표본은 slow_stacks.log)"""
        try:
            return self._stop(min_n)
        except Exception:
            log.exception("느린 순간 기록 끝내기 실패")
            return None

    def _stop(self, min_n):
        with _cv:
            if self in _sessions:
                _sessions.remove(self)
        with self.lock:   # 표본 받는 중이면 끝날 때까지
            self.stopped = True
            h, self.h = self.h, None
        if h:
            _k.CloseHandle(h)
        if self.paused:
            self.paused_total += time.monotonic() - self.paused_since
            self.paused = False
        if len(self.samples) < max(1, min_n):
            return None
        try:
            self.summary = summarize(self)
        except Exception:
            log.exception("느린 순간 요약 실패")
            return None
        return self.summary


_cv = threading.Condition()
_sessions = []
_th = {"t": None, "tid": 0}


def watch(tid, label, delay=DELAY, allow_ui=False, stage=""):
    """tid(네이티브 스레드 id)를 delay 초 뒤부터 잼. 반환 Watch (stop() 으로 끝). 꺼져 있거나 대상이 안 되면 빈 기록"""
    w = Watch(tid, label, delay, allow_ui, stage)
    try:
        if not available() or not tid:
            w.stopped = True
            return w
        if tid == _th["tid"] or (tid == _cfg["ui_tid"] and not allow_ui):
            w.stopped = True
            return w
        if not w._open():   # v2: 핸들은 지금(대상 스레드가 살아 있는 동안) 열고 우리 프로세스인지 확인
            log.info("느린 순간 기록 안 함 (%s): %s", label, w.dead)
            w.stopped = True
            return w
        return _add(w)
    except Exception:
        log.exception("느린 순간 기록 시작 실패 (%s)", label)
        w.stopped = True
        return w


def _add(w):
    with _cv:
        if _th["t"] is None or not _th["t"].is_alive():
            t = threading.Thread(target=_loop, name="stack-sample", daemon=True)
            _th["t"] = t
            t.start()
        _sessions.append(w)
        _cv.notify()
    return w


def watch_here(label, delay=DELAY, stage=""):
    """지금 스레드를 잼 (메뉴 스레드·재기 프로세스에서)"""
    try:
        return watch(threading.get_native_id(), label, delay, allow_ui=False, stage=stage)
    except Exception:
        log.exception("느린 순간 기록 시작 실패")
        w = Watch(0, label)
        w.stopped = True
        return w


def set_stage(name, pause=False):
    """지금 스레드의 기록에 단계 이름. pause=True 면 그동안 안 잼(메뉴가 떠서 사용자를 기다림), 풀리면 0.5초 다시"""
    if not _sessions:
        return
    tid = threading.get_native_id()
    now = time.monotonic()
    with _cv:
        for w in _sessions:
            if w.tid == tid:
                w.stage = name
                if pause:
                    if not w.paused:
                        w.paused, w.paused_since = True, now
                elif w.paused:
                    w.paused = False
                    w.paused_total += now - w.paused_since
                    w.next = max(w.next, now + w.delay)
        _cv.notify()


def _loop():
    _th["tid"] = threading.get_native_id()
    try:
        MODS.refresh()
    except Exception:
        log.exception("모듈 표 만들기 실패")
    while True:
        with _cv:
            act = [w for w in _sessions if not w.paused and not w.dead]
            now = time.monotonic()
            if not act:
                _cv.wait()
                continue
            nxt = min(w.next for w in act)
            if nxt > now:
                _cv.wait(nxt - now)
                continue
            due = [w for w in act if w.next <= now]
        for w in due:
            with w.lock:
                if w.stopped or w.dead:
                    continue
                try:
                    w.take()
                except Exception as e:
                    w.dead = f"표본 실패 {e}"
                    log.warning("느린 순간 표본 실패 (%s): %s", w.label, e)
                w.next = time.monotonic() + INTERVAL


# ---------------------------------------------------------------- 요약
def _frame_text(a):
    e = MODS.lookup(a)
    if e is None:
        return f"?0x{a:x}", None
    s = MODS.symbol(e, a)
    if s:
        return f"{e[2]}!{s}", e
    return f"{e[2]}+0x{a - e[0]:x}", e


def _wait_kind(top_sym, names_in_stack):
    s = (top_sym or "").split("+0x")[0]
    if any(s.endswith(x) for x in _RPC):
        return "RPC 기다림(다른 프로그램에 물어보고 기다림)"
    if any(s.endswith(x) for x in _FILE):
        return "파일 읽기 대기(디스크·네트워크)"
    if any(s.endswith(x) for x in _REG):
        return "레지스트리 읽기"
    if any(s.endswith(x) for x in _SLEEP):
        return "쉼(Sleep)"
    if any(s.endswith(x) for x in _WAIT):
        if "rpcrt4.dll" in names_in_stack:
            return "RPC 기다림(다른 프로그램에 물어보고 기다림)"
        return "기다림(잠금·신호)"
    if s.startswith(("ntdll.dll!Nt", "ntdll.dll!Zw", "win32u.dll!Nt")):
        return "윈도우 호출 안(" + s.split("!", 1)[1] + ")"
    return "CPU 사용"


def describe_name(name):
    """'파일설명(DLL이름)' 또는 'DLL이름'"""
    for e in MODS.ents:
        if e[2].lower() == name.lower():
            d, _c = MODS.describe(e[2], e[3])
            return f"{d}({e[2]})" if d else e[2]
    return name


def _cand_of(mods):
    """v2: 범인 후보 = 윈도우 폴더 밖 첫 모듈(1순위), 없으면 윈도우 폴더 안 기본 아닌 첫 모듈(2순위)"""
    c = next((m for m in mods if m and MODS.kind(m) == "other"), None)
    if c is None:
        c = next((m for m in mods if m and MODS.kind(m) == "win"), None)
    return c


def _pick(samples):
    """표본들 → (후보 이름, 수, 후보 모듈 표)"""
    cands, ents = collections.Counter(), {}
    for mods in samples:
        c = _cand_of(mods)
        if c is not None:
            cands[c[2]] += 1
            ents[c[2]] = c
        else:
            cands["(윈도우·4Dir 만)"] += 1
    if not cands:
        return "", 0, ents
    name, cnt = cands.most_common(1)[0]
    return name, cnt, ents


def summarize(w):
    n = len(w.samples)
    dur = max(time.monotonic() - w.t0 - w.paused_total, w.samples[-1][0] - w.paused_total, 0.0)   # v2: 메뉴가 떠 있던 시간은 뺌
    tops = collections.Counter()
    waits = collections.Counter()
    stages = collections.Counter()
    stacks = collections.Counter()
    all_mods, note_mods, seen = [], [], {}
    for _t, st, fr in w.samples:
        stages[st or "-"] += 1
        texts, mods = [], []
        for a in fr:
            tx, e = _frame_text(a)
            texts.append(tx)
            mods.append(e)
            if e is not None:
                seen[e[2]] = e
        all_mods.append(mods)
        if st in NOTICE_STAGES:
            note_mods.append(mods)
        top_e = mods[0]
        tops[top_e[2] if top_e else "?"] += 1
        names = {m[2].lower() for m in mods if m}
        wk = _wait_kind(texts[0], names)
        if wk == "기다림(잠금·신호)":   # 파이썬 코드를 돌리는 스레드는 표본 순간 파이썬 차례(GIL)를 기다리는 것으로 보임
            nb = next((m for m in mods if m and MODS.kind(m) != "basic"), None)
            if nb is not None and nb[2].lower().startswith("python3"):
                wk = "파이썬 차례 기다림(파이썬 코드 실행 중)"
        waits[wk] += 1
        stacks[tuple(texts[:SHOW_FRAMES])] += 1
    pct = lambda cnt, tot=n: round(cnt * 100 / max(tot, 1))   # noqa: E731
    cname, ccnt, ents = _pick(all_mods)
    desc, comp = ("", "")
    if cname in ents:
        desc, comp = MODS.describe(cname, ents[cname][3])
    ctext = f"{cname}({desc or comp})" if (desc or comp) else cname
    second = " (윈도우 폴더 안)" if cname in ents and MODS.kind(ents[cname]) == "win" else ""
    wname, _wc = waits.most_common(1)[0]
    tname, tcnt = tops.most_common(1)[0]
    stg = "·".join(f"{k} {v}" for k, v in stages.most_common())
    line = (f"느린 순간 {dur:.1f}초 표본 {n}개: 범인 후보 {ctext}{second} {pct(ccnt)}% · 대기={wname} · 맨 위 {tname} {pct(tcnt)}%"
            f" · 단계 {stg} · 정지 합계 {w.susp_total * 1000:.1f}ms 최대 {w.susp_max * 1000:.2f}ms"
            + (f" · 메뉴 떠 있던 {w.paused_total:.1f}초 뺌" if w.paused_total >= 0.05 else "")
            + (f" · 버린 표본 {w.dropped}" if w.dropped else "")
            + (f" · 보호 타이머 {w.guard_fired}번" if w.guard_fired else "") + (f" · {w.dead}" if w.dead else ""))
    top2 = []
    for st, cnt in stacks.most_common(2):
        top2.append(f"스택 {cnt}개({pct(cnt)}%): " + " < ".join(st))
    # v2: 알림용 — 만들기·하위 메뉴·재기 단계 표본만, 5개 이상
    nn, ncnt, nents = _pick(note_mods)
    notice = None
    if len(note_mods) >= NOTICE_MIN and nn in nents:
        notice = {"cand": nn, "pct": pct(ncnt, len(note_mods)), "n": len(note_mods), "text": describe_name(nn)}
    s = {"label": w.label, "secs": dur, "n": n, "line": line, "stacks": top2,
         "cand": cname if cname in ents else "", "cand_pct": pct(ccnt), "cand_text": describe_name(cname) if cname in ents else "",
         "notice": notice, "wait": wname, "top": tname, "top_pct": pct(tcnt), "susp_total_ms": w.susp_total * 1000,
         "susp_max_ms": w.susp_max * 1000, "guard": w.guard_fired, "dropped": w.dropped, "stages": dict(stages)}
    _write_raw(w, s, seen)
    return s


def _mask(p):
    """원본 표본에 남기는 폴더 — 사용자 이름은 %USERPROFILE% 로"""
    up = os.environ.get("USERPROFILE", "")
    if up and os.path.normcase(p).startswith(os.path.normcase(up)):
        return "%USERPROFILE%" + p[len(up):]
    return p


def _write_raw(w, s, seen):
    d = _cfg["log_dir"]
    if not d:
        return
    try:
        p = os.path.join(d, "slow_stacks.log")
        try:
            if os.path.exists(p) and os.path.getsize(p) > RAW_MAX:
                os.replace(p, p + ".1")
        except OSError:
            pass   # 다른 4Dir 가 쥐고 있음 등 — 그냥 이어 씀
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} tid={w.tid} [{w.label}] {VERSION}\n{s['line']}\n")
            for x in s["stacks"]:
                f.write(x + "\n")
            f.write("모듈: " + " · ".join(f"{e[2]}={_mask(os.path.dirname(e[3]))}" for e in sorted(seen.values())) + "\n")
            for t, st, fr in w.samples[:RAW_SAMPLES]:
                f.write(f"{t * 1000:7.0f}ms [{st or '-'}] " + " < ".join(_frame_text(a)[0] for a in fr) + "\n")
            if len(w.samples) > RAW_SAMPLES:
                f.write(f"… 표본 {len(w.samples) - RAW_SAMPLES}개 더 (생략)\n")
    except Exception:
        log.exception("slow_stacks.log 쓰기 실패")
