# -*- coding: utf-8 -*-
r"""envdiag 1.0.0 — 문제 보고용 PC 환경 정보 (0.9.178 빌드 3)

12/13 중국 사용자 '켜자마자 30초 넘게 멈춤' — 4Dir 폴더가 D:\OneDrive 안. 메일에 zip 을 안 붙여 여러 번 주고받음
(사용자 '로그만 볼 거냐, 최대한 정보를 얻어 와라' → '넣어 (빌드 3)').
로그로는 알 수 없던 것을 4Dir 가 직접 확인해 문제 보고 zip(정보.txt·환경.json)과 메일 본문에 넣음:
  · PC 를 켠 지 얼마 뒤 4Dir 를 켰는지 (켠 직후엔 원드라이브·백신이 디스크를 많이 씀)
  · 4Dir 폴더가 원드라이브 안인지, 그 안 파일 중 '온라인 전용'(구름)·'항상 이 장치에 유지' 개수
  · 4Dir·데이터·열어 둔 폴더가 있는 드라이브의 종류 (SSD/하드디스크, 연결 방식)
  · 백신 이름·켜짐 (윈도우 보안 센터), 원드라이브·백신 같은 상주 프로그램 실행 여부
  · 윈도우 판(미리보기 판인지), 메모리
  · 최근 멈춤 요약 (4Dir.log 의 '화면 멈춤 있었음', hang.log 의 멈춘 위치, 마지막 시작 시간)
전부 뒤 스레드에서 부를 것 (백신 질의는 PowerShell 최대 6초).
파일은 열지 않음: 온라인 전용 확인은 폴더 목록(FindFirstFile) 속성만 읽음 → 원드라이브가 파일을 내려받지 않음."""
import os
import re
import time
import ctypes
import logging
import subprocess
from ctypes import wintypes

VERSION = "1.0.1"
log = logging.getLogger("QE.envdiag")
# 1.0.1: 4Dir 안 다른 파일과 함수 설정(argtypes)을 나눠 쓰지 않게 따로 연결 — windll.kernel32 는 모두가 같이 씀
_K = ctypes.WinDLL("kernel32", use_last_error=True)
_K.CloseHandle.argtypes = [wintypes.HANDLE]
_K.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
_K.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
_K.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_K.OpenProcess.restype = wintypes.HANDLE
_K.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
_K.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                               wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
_K.GlobalMemoryStatusEx.argtypes = [ctypes.c_void_p]

# 켤 때 꼭 읽는 파일 (4Dir 폴더 기준) — 이것들이 '온라인 전용'이면 켤 때마다 클라우드에서 받느라 멈출 수 있음
KEY_FILES = [r"runtime\pythonw.exe", r"runtime\python313.dll", r"runtime\python313.zip",
             r"runtime\Lib\site-packages\PySide6\Qt6Core.dll", r"runtime\Lib\site-packages\PySide6\Qt6Gui.dll",
             r"runtime\Lib\site-packages\PySide6\Qt6Widgets.dll", r"bin\main.py", r"bin\4Dir_settings.json",
             r"bin\4Dir_state.json", r"bin\log\4Dir.log", r"4Dir.exe", r"4Dir.vbs"]

ATTR_REPARSE = 0x400
ATTR_OFFLINE = 0x1000
ATTR_RECALL_ON_OPEN = 0x40000
ATTR_PINNED = 0x80000          # 항상 이 장치에 유지
ATTR_UNPINNED = 0x100000       # 공간 확보(온라인 전용으로 바꿈)
ATTR_RECALL_ON_DATA = 0x400000  # 읽을 때 클라우드에서 받음 = 온라인 전용
ONLINE_MASK = ATTR_OFFLINE | ATTR_RECALL_ON_OPEN | ATTR_RECALL_ON_DATA

# 상주 프로그램 (이름 소문자 → 보이는 이름). 디스크를 많이 쓰거나 파일을 가로채는 것들
WATCH_PROCS = {
    "onedrive.exe": "OneDrive", "googledrivefs.exe": "Google Drive", "dropbox.exe": "Dropbox",
    "baidunetdisk.exe": "百度网盘", "wpscloudsvr.exe": "WPS 云",
    "hipsdaemon.exe": "火绒(Huorong)", "hipstray.exe": "火绒(Huorong)", "usysdiag.exe": "火绒(Huorong)",
    "360tray.exe": "360", "360sd.exe": "360", "qqpcrtp.exe": "腾讯电脑管家", "qqpctray.exe": "腾讯电脑管家",
    "msmpeng.exe": "Microsoft Defender", "avp.exe": "Kaspersky", "ekrn.exe": "ESET", "avastsvc.exe": "Avast",
    "avgsvc.exe": "AVG", "bdagent.exe": "Bitdefender", "mcshield.exe": "McAfee", "v3lite.exe": "V3 Lite",
    "asdsvc.exe": "V3", "alyac.exe": "알약", "powertoys.exe": "PowerToys", "everything.exe": "Everything",
    "searchindexer.exe": "Windows Search",
}

BUS = {1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "1394", 5: "SSA", 6: "Fibre", 7: "USB", 8: "RAID", 9: "iSCSI",
       10: "SAS", 11: "SATA", 12: "SD", 13: "MMC", 14: "Virtual", 15: "FileBackedVirtual", 16: "Spaces",
       17: "NVMe", 18: "SCM", 19: "UFS"}

_START_UPTIME = None


def uptime_s():
    """PC 를 켠 뒤 지난 초 (잠자기 시간 포함)"""
    k = _K
    k.GetTickCount64.restype = ctypes.c_ulonglong
    return k.GetTickCount64() / 1000.0


def mark_start():
    """4Dir 시작 때 한 번 — PC 켠 지 몇 초 뒤 켰는지 기억 (가벼움)"""
    global _START_UPTIME, _START_WALL
    if _START_UPTIME is None:
        _START_UPTIME = uptime_s()
        _START_WALL = time.time()
    return _START_UPTIME


_START_WALL = None


def logon_age_s():
    """로그인한 지 몇 초 — 탐색기(explorer.exe) 중 가장 먼저 뜬 것의 시작 시각 기준.
    윈도우 '빠른 시작'이 켜져 있으면 끄고 켜도 PC 켠 시간(uptime)이 이어지므로 이쪽이 실제 '켠 직후'를 보여 줌"""
    k = _K
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.CreateToolhelp32Snapshot(2, 0)
    if h in (None, 0, wintypes.HANDLE(-1).value):
        return None
    pids = []
    try:
        e = _PE32()
        e.dwSize = ctypes.sizeof(_PE32)
        ok = k.Process32FirstW(h, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == "explorer.exe":
                pids.append(e.th32ProcessID)
            ok = k.Process32NextW(h, ctypes.byref(e))
    finally:
        k.CloseHandle(h)
    best = None
    for pid in pids:
        ph = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not ph:
            continue
        try:
            c, x, kt, ut = (wintypes.FILETIME() for _ in range(4))
            if k.GetProcessTimes(ph, ctypes.byref(c), ctypes.byref(x), ctypes.byref(kt), ctypes.byref(ut)):
                ft = (c.dwHighDateTime << 32) | c.dwLowDateTime
                t = ft / 1e7 - 11644473600   # 1601 → 1970
                best = t if best is None else min(best, t)
        finally:
            k.CloseHandle(ph)
    return None if best is None else max(0.0, time.time() - best)


def file_attrs(path):
    """GetFileAttributesW — 파일을 열지 않음. 실패면 None"""
    f = _K.GetFileAttributesW
    f.argtypes = [wintypes.LPCWSTR]
    f.restype = wintypes.DWORD
    a = f(path)
    return None if a == 0xFFFFFFFF else a


def attr_words(a):
    if a is None:
        return "?"
    w = []
    if a & ATTR_PINNED:
        w.append("항상 유지")
    if a & ATTR_UNPINNED:
        w.append("공간 확보")
    if a & ONLINE_MASK:
        w.append("온라인 전용")
    if a & ATTR_REPARSE:
        w.append("재분석 지점")
    return ",".join(w) or "보통"


def onedrive_roots():
    """원드라이브 폴더들 (환경 변수 + 레지스트리 계정별 UserFolder)"""
    roots = set()
    for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        v = os.environ.get(k)
        if v:
            roots.add(os.path.normcase(os.path.abspath(v)))
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts") as acc:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(acc, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(acc, name) as sk:
                        uf = winreg.QueryValueEx(sk, "UserFolder")[0]
                        if uf:
                            roots.add(os.path.normcase(os.path.abspath(uf)))
                except OSError:
                    pass
    except OSError:
        pass
    return sorted(roots)


def in_onedrive(path, roots):
    """path 가 원드라이브 안이면 그 원드라이브 폴더, 아니면 None. 레지스트리에 없어도 경로에 \\OneDrive 가 있으면 '이름상'"""
    p = os.path.normcase(os.path.abspath(path))
    for r in roots:
        if p == r or p.startswith(r.rstrip("\\") + "\\"):
            return r
    if re.search(r"\\onedrive( - [^\\]+)?(\\|$)", p):
        return "(이름상) " + p
    return None


def cloud_scan(root, max_files=40000, max_sec=4.0):
    """root 아래 파일 속성 세기 (열지 않음). 온라인 전용·항상 유지·공간 확보 개수와 온라인 전용 예 5개"""
    n = online = pinned = unpinned = dirs = 0
    samples = []
    stack = [root]
    t0 = time.perf_counter()
    cut = False
    while stack and not cut:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_symlink() or getattr(e, "is_junction", lambda: False)():
                        continue
                    a = e.stat(follow_symlinks=False).st_file_attributes
                    isdir = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if isdir:
                    dirs += 1
                    stack.append(e.path)
                    continue
                n += 1
                if a & ONLINE_MASK:
                    online += 1
                    if len(samples) < 5:
                        samples.append(os.path.relpath(e.path, root))
                if a & ATTR_PINNED:
                    pinned += 1
                if a & ATTR_UNPINNED:
                    unpinned += 1
                if n >= max_files or time.perf_counter() - t0 > max_sec:
                    cut = True
                    break
    return {"files": n, "dirs": dirs, "online_only": online, "pinned": pinned, "unpinned": unpinned,
            "samples": samples, "cut": cut, "ms": round((time.perf_counter() - t0) * 1000)}


class _SPQ(ctypes.Structure):
    _fields_ = [("PropertyId", ctypes.c_int), ("QueryType", ctypes.c_int), ("Additional", ctypes.c_ubyte * 4)]


def _ioctl_query(h, prop_id, size):
    k = _K
    q = _SPQ(prop_id, 0)
    buf = ctypes.create_string_buffer(size)
    got = wintypes.DWORD()
    ok = k.DeviceIoControl(h, 0x2D1400, ctypes.byref(q), ctypes.sizeof(q), buf, size, ctypes.byref(got), None)
    return buf.raw[:got.value] if ok else None


def disk_kind(path):
    """드라이브 종류: 'SSD · NVMe · 제품명' / '하드디스크 · SATA' / 'USB' / '네트워크' … (관리자 권한 없이)"""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if not drive or drive.startswith("\\\\"):
        return "네트워크 경로"
    k = _K
    k.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    dt = k.GetDriveTypeW(drive + "\\")
    if dt == 4:
        return "네트워크 드라이브"
    if dt == 5:
        return "CD/DVD"
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    h = k.CreateFileW("\\\\.\\" + drive, 0, 3, None, 3, 0, None)
    if h in (None, 0, wintypes.HANDLE(-1).value):
        return "?(드라이브 열기 실패)" + (" · 이동식" if dt == 2 else "")
    try:
        parts = []
        sp = _ioctl_query(h, 7, 64)   # StorageDeviceSeekPenaltyProperty
        if sp and len(sp) >= 9:
            parts.append("하드디스크" if sp[8] else "SSD")
        dd = _ioctl_query(h, 0, 1024)   # StorageDeviceProperty
        if dd and len(dd) >= 32:
            bus = int.from_bytes(dd[28:32], "little")
            parts.append(BUS.get(bus, "bus%d" % bus))
            pid = int.from_bytes(dd[16:20], "little")
            if 0 < pid < len(dd):
                prod = dd[pid:dd.index(b"\0", pid)] if b"\0" in dd[pid:] else dd[pid:]
                prod = prod.decode("ascii", "replace").strip()
                if prod:
                    parts.append(prod)
        if dt == 2:
            parts.append("이동식")
        return " · ".join(parts) or "?"
    finally:
        k.CloseHandle(h)


def antivirus(timeout=6.0):
    """윈도우 보안 센터에 등록된 백신 [(이름, 켜짐 True/False/None, 상태 16진)] — PowerShell(창 없음), 최대 timeout 초"""
    ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
          "Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct -ErrorAction Stop | "
          "ForEach-Object { $_.displayName + '|' + $_.productState }")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps],
                           capture_output=True, timeout=timeout, creationflags=0x08000000)
    except subprocess.TimeoutExpired:
        return [("(시간 초과 %.0f초)" % timeout, None, "")]
    except OSError as e:
        return [("(PowerShell 실행 실패 %s)" % e, None, "")]
    out = r.stdout.decode("utf-8", "replace")
    res = []
    for ln in out.splitlines():
        if "|" not in ln:
            continue
        name, st = ln.rsplit("|", 1)
        try:
            s = int(st.strip())
            on = ((s >> 12) & 0xF) == 1   # 가운데 바이트 0x10/0x11 = 실시간 검사 켜짐
            res.append((name.strip(), on, "0x%06X" % s))
        except ValueError:
            res.append((name.strip(), None, st.strip()))
    if not res and r.returncode != 0:
        res.append(("(질의 실패 %s)" % r.stderr.decode("utf-8", "replace").strip()[:120], None, ""))
    return res


class _PE32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


def running_names():
    """실행 중인 프로그램 이름(소문자) 집합 — CreateToolhelp32Snapshot"""
    k = _K
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    h = k.CreateToolhelp32Snapshot(2, 0)
    names = set()
    if h in (None, 0, wintypes.HANDLE(-1).value):
        return names
    try:
        e = _PE32()
        e.dwSize = ctypes.sizeof(_PE32)
        ok = k.Process32FirstW(h, ctypes.byref(e))
        while ok:
            names.add(e.szExeFile.lower())
            ok = k.Process32NextW(h, ctypes.byref(e))
    finally:
        k.CloseHandle(h)
    return names


def watched_running(names=None):
    names = running_names() if names is None else names
    seen = []
    for exe, label in WATCH_PROCS.items():
        if exe in names and label not in seen:
            seen.append(label)
    return seen


def windows_info():
    d = {}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            for n in ("ProductName", "DisplayVersion", "CurrentBuild", "UBR", "BuildLabEx", "EditionID"):
                try:
                    d[n] = winreg.QueryValueEx(k, n)[0]
                except OSError:
                    pass
    except OSError:
        pass
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\WindowsSelfHost\Applicability") as k:
            d["InsiderBranch"] = winreg.QueryValueEx(k, "BranchName")[0]
    except OSError:
        pass
    lab = str(d.get("BuildLabEx", "")).lower()
    d["insider"] = bool(d.get("InsiderBranch")) or "prerelease" in lab or "canary" in lab
    return d


class _MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def memory():
    m = _MEMSTAT()
    m.dwLength = ctypes.sizeof(m)
    if not _K.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    return {"total_gb": round(m.ullTotalPhys / 2 ** 30, 1), "avail_gb": round(m.ullAvailPhys / 2 ** 30, 1), "load": m.dwMemoryLoad}


# ---------------- 최근 멈춤 요약 (로그에서) ----------------

_RE_FREEZE = re.compile(r"^(\d\d:\d\d:\d\d)\.\d+ WARNING .*화면 멈춤 있었음 ([\d.]+)초")
_RE_START = re.compile(r"^(\d\d:\d\d:\d\d)\.\d+ INFO .*4Dir v(\S+) \(빌드 (\S+)\) 시작")
_RE_STEP = re.compile(r"시작 단계 (.+?) (\d+)ms \(누적 (\d+)ms\)")
_RE_HANG_END = re.compile(r"^--- 위 기록 뒤 풀림: 약 (\d+)초 멈춤, 풀린 시각 (.+?) ---\s*$")
_RE_FRAME = re.compile(r'^\s+File "([^"]+)", line (\d+) in (\S+)')


def _tail_lines(path, max_bytes=3_000_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def freeze_summary(log_dir):
    """{'freezes': [(시각, 초)…최근 5], 'start': {...마지막 시작}, 'hang': {...hang.log 마지막 멈춤 위치}}"""
    out = {"freezes": [], "start": None, "hang": None}
    lines = _tail_lines(os.path.join(log_dir, "4Dir.log.1"), 1_000_000) + _tail_lines(os.path.join(log_dir, "4Dir.log"))
    st = None
    runs = 0   # 로그 줄엔 날짜가 없음 → 몇 번째 실행 때 멈췄는지로 구분 (0 = 이번 실행, -1 = 바로 전 실행 …)
    for ln in lines:
        m = _RE_START.match(ln)
        if m:
            runs += 1
            st = {"time": m.group(1), "ver": m.group(2) + " b" + m.group(3), "total_ms": None, "slowest": None, "steps": []}
            continue
        if st is not None:
            m = _RE_STEP.search(ln)
            if m:
                st["steps"].append((m.group(1), int(m.group(2))))
                st["total_ms"] = int(m.group(3))
        m = _RE_FREEZE.match(ln)
        if m:
            out["freezes"].append((m.group(1), float(m.group(2)), runs))
    out["freezes"] = [(t, s, r - runs) for t, s, r in out["freezes"]]
    if st:
        if st["steps"]:
            st["slowest"] = max(st["steps"], key=lambda s: s[1])
        st.pop("steps")
        out["start"] = st
    out["freezes"] = out["freezes"][-5:]
    # hang.log: 마지막 '풀림' 앞 기록에서 화면(메인) 스레드의 맨 위 4Dir 위치
    hl = _tail_lines(os.path.join(log_dir, "hang.log"), 400_000)
    end_i = None
    for i in range(len(hl) - 1, -1, -1):
        if _RE_HANG_END.match(hl[i]):
            end_i = i
            break
    if end_i is not None:
        m = _RE_HANG_END.match(hl[end_i])
        # 그 기록 앞쪽으로 스레드 묶음들을 모음
        blocks, cur = [], []
        for ln in hl[max(0, end_i - 400):end_i]:
            if ln.startswith("Thread ") or ln.startswith("Current thread ") or ln.startswith("==="):
                if cur:
                    blocks.append(cur)
                cur = []
                if ln.startswith("==="):
                    blocks = []   # 앞 시작 줄 이전 것은 버림
                continue
            fm = _RE_FRAME.match(ln)
            if fm:
                cur.append((os.path.basename(fm.group(1)), int(fm.group(2)), fm.group(3)))
        if cur:
            blocks.append(cur)
        main_b = next((b for b in reversed(blocks) if any(f[2] in ("main", "<module>") for f in b)), None)
        where = None
        if main_b:
            mine = [f for f in main_b if f[0].endswith(".py") and not f[0] in ("threading.py",)]
            if mine:
                where = "%s:%d %s" % mine[0]
            stack = " < ".join("%s:%d %s" % f for f in main_b[:6])
        else:
            stack = ""
        out["hang"] = {"sec": int(m.group(1)), "when": m.group(2).strip(), "where": where, "stack": stack}
    return out


# ---------------- 모으기 · 글로 만들기 ----------------

def collect(prog_root, data_dir, folders=(), log_dir=None, av=True, scan=True):
    """전부 모음 (뒤 스레드에서). folders = 열어 둔 폴더 경로들 (드라이브 종류만 봄)"""
    t0 = time.perf_counter()
    d = {"envdiag": VERSION}

    def step(name, fn):
        t = time.perf_counter()
        try:
            d[name] = fn()
        except Exception as e:   # 한 항목 실패가 보고 전체를 막지 않게
            log.exception("환경 정보 %s 실패", name)
            d[name] = "(실패 %s)" % e
        d.setdefault("_ms", {})[name] = round((time.perf_counter() - t) * 1000)

    step("uptime_now_s", lambda: round(uptime_s()))
    step("uptime_at_start_s", lambda: round(_START_UPTIME) if _START_UPTIME is not None else None)
    step("logon_now_s", lambda: (lambda a: round(a) if a is not None else None)(logon_age_s()))
    la = d.get("logon_now_s")
    d["logon_at_start_s"] = (round(la - (time.time() - _START_WALL)) if isinstance(la, (int, float)) and _START_WALL else None)
    roots = onedrive_roots()
    d["onedrive_roots"] = roots
    step("prog_in_onedrive", lambda: in_onedrive(prog_root, roots))
    step("data_in_onedrive", lambda: in_onedrive(data_dir, roots))
    step("prog_attr", lambda: attr_words(file_attrs(prog_root)))
    if d.get("prog_in_onedrive"):
        def keyf():
            r = {}
            for rel in KEY_FILES:
                p = os.path.join(prog_root, rel)
                a = file_attrs(p)
                if a is not None:
                    r[rel] = attr_words(a)
            return r
        step("key_files", keyf)
        if scan:
            step("prog_cloud", lambda: cloud_scan(prog_root))
    drives = []
    for p in [prog_root, data_dir] + list(folders):
        dr = os.path.splitdrive(os.path.abspath(p))[0].upper() if p else ""
        if dr and dr not in drives and not dr.startswith("\\\\"):
            drives.append(dr)
    step("disks", lambda: {dr: disk_kind(dr + "\\") for dr in drives[:8]})
    nf = [p for p in folders if p and in_onedrive(p, roots)]
    d["open_in_onedrive"] = "%d/%d" % (len(nf), len([p for p in folders if p]))
    step("running", watched_running)
    if av:
        step("antivirus", antivirus)
    step("windows", windows_info)
    step("memory", memory)
    try:
        d["cpus"] = os.cpu_count()
    except Exception:
        pass
    if log_dir:
        step("freeze", lambda: freeze_summary(log_dir))
    d["_ms"]["total"] = round((time.perf_counter() - t0) * 1000)
    return d


def _mins(s):
    if s is None or not isinstance(s, (int, float)):
        return "?"
    return "%.1f분" % (s / 60) if s < 7200 else "%.1f시간" % (s / 3600)


def lines(d):
    """정보.txt 에 넣을 한국어 줄 (내가 읽음)"""
    L = ["", "[PC 환경 envdiag %s, 모으는 데 %sms]" % (d.get("envdiag"), d.get("_ms", {}).get("total"))]
    L.append("PC 켠 지: 지금 %s · 4Dir 시작 때 %s (빠른 시작이면 끄고 켜도 안 줄어듦)" % (_mins(d.get("uptime_now_s")), _mins(d.get("uptime_at_start_s"))))
    L.append("로그인한 지(탐색기 시작 기준): 지금 %s · 4Dir 시작 때 %s" % (_mins(d.get("logon_now_s")), _mins(d.get("logon_at_start_s"))))
    L.append("원드라이브 폴더: %s" % (d.get("onedrive_roots") or "없음"))
    L.append("4Dir 폴더 원드라이브 안: %s · 폴더 상태 %s" % (d.get("prog_in_onedrive") or "아니오", d.get("prog_attr")))
    c = d.get("prog_cloud")
    if isinstance(c, dict):
        L.append("  4Dir 폴더 파일 %d개 (폴더 %d) · 온라인 전용 %d · 항상 유지 %d · 공간 확보 %d%s · %dms" % (
            c["files"], c["dirs"], c["online_only"], c["pinned"], c["unpinned"], " · 중간에 끊음" if c["cut"] else "", c["ms"]))
        for s in c.get("samples", []):
            L.append("    온라인 전용 예: " + s)
    kf = d.get("key_files")
    if isinstance(kf, dict) and kf:
        L.append("  켤 때 읽는 파일: " + " · ".join("%s=%s" % (os.path.basename(k), v) for k, v in kf.items()))
    L.append("데이터 폴더 원드라이브 안: %s" % (d.get("data_in_onedrive") or "아니오"))
    L.append("열어 둔 폴더 중 원드라이브: %s" % d.get("open_in_onedrive"))
    dk = d.get("disks")
    if isinstance(dk, dict):
        for dr, kind in dk.items():
            L.append("드라이브 %s: %s" % (dr, kind))
    run = d.get("running")
    L.append("실행 중인 상주 프로그램: %s" % ((", ".join(run) or "없음") if isinstance(run, list) else run))
    av = d.get("antivirus")
    if isinstance(av, list):
        L.append("백신 (보안 센터): " + ("; ".join("%s %s %s" % (n, {True: "켜짐", False: "꺼짐", None: "?"}[on], st) for n, on, st in av) or "없음"))
    w = d.get("windows")
    if isinstance(w, dict):
        L.append("윈도우: %s %s %s 빌드 %s.%s%s · %s" % (w.get("ProductName", "?"), w.get("EditionID", ""), w.get("DisplayVersion", ""),
                                                  w.get("CurrentBuild", "?"), w.get("UBR", "?"),
                                                  " · ★미리보기(인사이더) 판 %s" % (w.get("InsiderBranch") or "") if w.get("insider") else "",
                                                  w.get("BuildLabEx", "")))
    m = d.get("memory")
    if isinstance(m, dict):
        L.append("메모리: 전체 %sGB · 남음 %sGB · 사용 %s%% · CPU %s개" % (m["total_gb"], m["avail_gb"], m["load"], d.get("cpus")))
    f = d.get("freeze")
    if isinstance(f, dict):
        s = f.get("start")
        if s:
            L.append("마지막 시작: %s v%s · 손 쓸 수 있을 때까지 %sms · 가장 느린 단계 %s" % (s["time"], s["ver"], s["total_ms"], s["slowest"]))
        L.append("최근 화면 멈춤: " + (", ".join("%s %.1f초 (%s)" % (t, s, "이번 실행" if r == 0 else "%d번 전 실행" % -r)
                                                  for t, s, r in f.get("freezes", [])) or "없음"))
        h = f.get("hang")
        if h:
            L.append("hang.log 마지막: %s초 (%s) 위치 %s" % (h["sec"], h["when"], h["where"]))
            if h.get("stack"):
                L.append("  " + h["stack"])
    L.append("걸린 시간(ms): %s" % d.get("_ms"))
    return L


def short(d):
    """메일 본문용 짧은 줄 (zip 을 안 붙여도 핵심이 오게). 항목 이름은 영어 (어느 언어 사용자든 그대로), 백신·제품 이름은 원래 글자"""
    S = []
    c = d.get("prog_cloud")
    od = "OneDrive: 4Dir in OneDrive=%s" % ("yes" if d.get("prog_in_onedrive") else "no")
    if isinstance(c, dict):
        od += " (online-only %d/%d files)" % (c["online_only"], c["files"])
    kf = d.get("key_files")
    if isinstance(kf, dict) and kf:
        od += " key-files online-only %d/%d, pinned %d" % (sum("온라인 전용" in v for v in kf.values()), len(kf),
                                                           sum("항상 유지" in v for v in kf.values()))
    od += ", open folders in OneDrive %s" % d.get("open_in_onedrive")
    S.append(od)
    dk = d.get("disks")
    if isinstance(dk, dict):
        kinds = {"하드디스크": "HDD", "이동식": "removable", "네트워크 드라이브": "network", "네트워크 경로": "network"}
        parts = []
        for dr, kind in dk.items():
            k = str(kind).replace(" · ", ", ")
            for a, b in kinds.items():
                k = k.replace(a, b)
            k = re.sub(r"[^\x20-\x7e]", "", k).strip(" ·") or "?"
            parts.append("%s %s" % (dr, k))
        S.append("Disk: " + "; ".join(parts))
    av = d.get("antivirus")
    run = d.get("running") if isinstance(d.get("running"), list) else []
    S.append("AV: %s | running: %s" % (
        ", ".join("%s(%s)" % (n, {True: "on", False: "off", None: "?"}[on]) for n, on, _ in av) if isinstance(av, list) else "-",
        ", ".join(run) or "-"))
    w = d.get("windows") if isinstance(d.get("windows"), dict) else {}
    def mn(k):
        v = d.get(k)
        return round(v / 60, 1) if isinstance(v, (int, float)) else "?"
    S.append("Logon->4Dir start %s min (boot %s min) | build %s.%s%s | RAM %s" % (
        mn("logon_at_start_s"), mn("uptime_at_start_s"), w.get("CurrentBuild", "?"), w.get("UBR", "?"),
        " insider" if w.get("insider") else "",
        "%s/%sGB" % (d["memory"]["avail_gb"], d["memory"]["total_gb"]) if isinstance(d.get("memory"), dict) else "?"))
    f = d.get("freeze")
    if isinstance(f, dict):
        s = f.get("start")
        if s:
            S.append("Last start: %s ms (slowest %s ms)" % (s["total_ms"], s["slowest"][1] if s["slowest"] else "?"))
        if f.get("freezes"):
            S.append("Freezes: " + ", ".join("%s %.0fs (run %d)" % x for x in f["freezes"]))
        h = f.get("hang")
        if h:
            S.append("Hang: %ss at %s (%s)" % (h["sec"], h["where"], h["when"]))
    return [re.sub(r"[\x00-\x1f]", " ", x) for x in S]   # 백신 이름(火绒安全软件 등)은 그대로 — 지우면 이름이 통째로 빠짐


def startup_line(prog_root):
    """시작 로그 한 줄 (가벼운 것만: 켠 지·원드라이브 안·원드라이브 실행) — 뒤 스레드에서"""
    roots = onedrive_roots()
    names = running_names()
    la = logon_age_s()
    if la is not None and _START_WALL:
        la -= time.time() - _START_WALL
    return "로그인한 지 %s 뒤 시작 (PC 켠 지 %s) · 4Dir 폴더 원드라이브 안=%s · 상주 %s" % (
        _mins(la), _mins(_START_UPTIME), in_onedrive(prog_root, roots) or "아니오", ", ".join(watched_running(names)) or "없음")
