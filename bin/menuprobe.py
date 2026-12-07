# -*- coding: utf-8 -*-
"""menuprobe v10 (0.9.172 빌드 9, 12/7 사용자 '윈도우 전체 메뉴 눌러야 보임': 메뉴 전체 두 번 재기는 3초 넘은 우클릭(whole=True)일 때만 — 0.1초마다 돌면 다음 우클릭이 4초) · v9 (0.9.172 빌드 8: SLOW_MS 3초 → 0.1초 — 지금 재기 단추 대신) · v8 (0.9.172 빌드 7, 12/7 사용자 '시간 안나오는데': 잰 시간을 파일(STORE)에 남겨 다시 켜도 보이게 · start(force=True) = 항목 고르기 창 '지금 재기') · v7 (리뷰: LAST_INFO[CLSID] = 종류·이름·자리 — 목록 자리에 없던 확장도 고르기 창에) · v6 (0.9.171 빌드 2: 확장마다 마지막으로 잰 시간 LAST[CLSID] = ms — 설정 ▸ 오른쪽 메뉴 항목 고르기 '측정 시간' 칸) · v5 (0.9.171 빌드 1 리뷰: 재기 표본 단계 이름 '재기' — 알림 가능 단계) · v4 (0.9.171 빌드 1 느린 순간 기록: 확장 하나·메뉴 전체 재기가 0.5초 넘으면 이 프로세스 안에서 네이티브 스택 표본 → JSON "stack") · v3 (리뷰: 메뉴 전체 재기를 확장별 재기 뒤로 — 확장별 시간이 처음 값이 되게 · 다시 재기 실패면 두 오류 다) · v2 (0.9.170: 윈도우 메뉴 전체 시간(따로 프로세스, 처음·두 번째) + 초기화 안 되는 확장(OneDrive 등)은 명령 처리기로 다시 잼) · v1 (0.9.169, 12/5 중국 사용자 '우클릭하면 오래 멈춤' — 셸 확장 항목채우기 7.9초)
우클릭 메뉴가 느렸을 때, 그 항목에 붙는 윈도우 셸 확장(우클릭 처리기·명령 처리기)을 하나씩 따로 불러 시간을 잰다.
4Dir 본체가 아니라 별도 작업 프로세스에서 실행(확장이 멈추거나 죽어도 본체는 안전, 끝나면 확장 DLL 도 같이 내려감).

본체 쪽:  start(path, on_done)  → 뒤 스레드가 프로세스를 띄우고 줄마다 로그, 끝나면 on_done(결과 목록) (뒤 스레드에서 부름)
작업 쪽:  python menuprobe.py --probe <경로>   → 표준 출력에 JSON 한 줄씩 {"name","clsid","dll","kind","ms","err"}
"""
import json
import logging
import os
import sys
import threading
import time

log = logging.getLogger("QE.probe")
SLOW_MS = 100           # 우클릭 항목채우기가 이보다 오래 걸리면 잰다 (v9 0.9.172 빌드 8, 12/7 사용자 '0.1초 넘어가는건 다 체크하면 유저가 알아서 끄것지' — 예전 3000)
_done_keys = set()      # 한 번 켠 동안 같은 종류(확장자 · 폴더)는 한 번만
_lock = threading.Lock()
LAST = {}               # v6: CLSID(대문자 중괄호) → 마지막으로 잰 ms (한 번 켠 동안)
LAST_INFO = {}          # v7: CLSID → {"kind", "name", "where"}
STORE = None            # v8: 잰 시간 파일 (본체가 DATA_DIR/4Dir_menutimes.json 로 정함) — 다시 켜도 고르기 창에 시간
_running = threading.Event()   # v8: 재는 중


def load(path):
    """v8: 지난번 잰 시간 읽기 (본체 시작 때)"""
    global STORE
    STORE = path
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        for c, v in (d.get("ms") or {}).items():
            LAST.setdefault(c, float(v))
        for c, v in (d.get("info") or {}).items():
            LAST_INFO.setdefault(c, v)
        log.info("셸 확장 잰 시간 읽음 %d개 (%s)", len(LAST), path)
    except FileNotFoundError:
        log.info("셸 확장 잰 시간 파일 없음 (아직 잰 적 없음): %s", path)
    except Exception:
        log.exception("셸 확장 잰 시간 읽기 실패: %s", path)


def _save():
    if not STORE:
        return
    try:
        tmp = STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ms": LAST, "info": LAST_INFO, "when": time.strftime("%Y-%m-%d %H:%M:%S")}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STORE)
        log.info("셸 확장 잰 시간 저장 %d개", len(LAST))
    except Exception:
        log.exception("셸 확장 잰 시간 저장 실패: %s", STORE)


def running():
    return _running.is_set()


def kind_key(path):
    return "<폴더>" if os.path.isdir(path) else (os.path.splitext(path)[1].lower() or "<확장자 없음>")


def start(path, on_done=None, force=False, whole=False):
    """느렸던 우클릭 대상 path 로 재기 시작. 이미 잰 종류면 아무것도 안 함(force=True 면 다시 잼 — v8 '지금 재기'). 반환: 시작했는지"""
    key = kind_key(path)
    with _lock:
        if _running.is_set() or (key in _done_keys and not force):
            return False
        _done_keys.add(key)
        _running.set()
    threading.Thread(target=_run_worker, args=(path, key, on_done, whole), daemon=True, name="menu-probe").start()
    return True


def _run_worker(path, key, on_done, whole=False):
    import subprocess
    cmd = [sys.executable, "-B", "-X", "utf8", os.path.abspath(__file__), "--probe", path] + (["--whole"] if whole else [])   # v10
    env = dict(os.environ)
    try:   # v4: 재기 프로세스의 원본 표본도 같은 slow_stacks.log 로
        import stacksample
        if stacksample._cfg["log_dir"]:
            env["QE_STACK_LOG_DIR"] = stacksample._cfg["log_dir"]
    except Exception:
        pass
    log.info("셸 확장 재기 시작 (%s)%s: %s", key, " + 메뉴 전체" if whole else "", path)
    t0 = time.time()
    res = []
    p = None
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             creationflags=0x08000000 | 0x00004000,   # 창 없음 + 낮은 우선순위
                             encoding="utf-8", errors="replace", env=env)
        killer = threading.Timer(90, lambda: _kill(p))   # 확장 하나가 영영 안 돌아오면 90초 뒤 정리
        killer.daemon = True
        killer.start()
        for line in p.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                log.info("셸 확장 재기 출력: %s", line[:300])
                continue
            res.append(d)
            c = (d.get("clsid") or "").strip().upper()
            if c.startswith("{") and d.get("kind") in ("menu", "command"):   # v6
                LAST[c] = d.get("ms", 0)
                LAST_INFO[c] = {"kind": d.get("kind"), "name": d.get("name") or c, "where": d.get("where") or ""}
            log.info("셸 확장 %7.0fms %-8s %s %s %s%s", d.get("ms", 0), d.get("kind", ""), d.get("name", ""),
                     d.get("clsid", ""), d.get("dll", ""), (" 오류 " + d["err"]) if d.get("err") else "")
            st = d.get("stack")
            if st:   # v4
                log.info("셸 확장 재기 느린 순간 [%s] %s", st.get("label", ""), st.get("line", ""))
                for x in st.get("stacks", []):
                    log.info("  %s", x)
        p.wait(5)
        killer.cancel()
    except Exception:
        log.exception("셸 확장 재기 실패")
    finally:
        if p is not None and p.poll() is None:
            _kill(p)
    res.sort(key=lambda d: -d.get("ms", 0))
    top = ", ".join(f"{d.get('name')} {d.get('ms', 0):.0f}ms" for d in res[:3])
    log.info("셸 확장 재기 끝 (%s) %d개 %.1f초 · 느린 순: %s", key, len(res), time.time() - t0, top or "없음")
    _save()   # v8
    _running.clear()
    if on_done:
        try:
            on_done(res)
        except Exception:
            log.exception("셸 확장 재기 결과 처리 실패")


def _kill(p):
    try:
        if p.poll() is None:
            p.kill()
            log.warning("셸 확장 재기 프로세스 시간 초과 → 종료")
    except Exception:
        pass


# ======================================================================== 작업 프로세스 쪽
def _reg_default(root, sub):
    import winreg
    try:
        with winreg.OpenKey(root, sub) as k:
            return winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None


def _reg_value(root, sub, name):
    import winreg
    try:
        with winreg.OpenKey(root, sub) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _subkeys(root, sub):
    import winreg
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


def class_keys(path):
    """윈도우가 이 항목 우클릭 메뉴에 확장을 찾는 HKCR 아래 자리들"""
    import winreg
    R = winreg.HKEY_CLASSES_ROOT
    if os.path.isdir(path):
        return ["Directory", "Folder", "AllFilesystemObjects"]
    ext = os.path.splitext(path)[1].lower()
    keys = ["*", "AllFilesystemObjects"]
    if ext:
        keys += [ext, "SystemFileAssociations\\" + ext]
        prog = _reg_default(R, ext)
        if prog:
            keys.append(prog)
        perc = _reg_value(R, ext, "PerceivedType")
        if perc:
            keys.append("SystemFileAssociations\\" + perc)
    return keys


def handlers(path):
    """[(종류, 이름, clsid, 자리)] — 우클릭 처리기(shellex\\ContextMenuHandlers) + 명령 처리기(shell\\<동사> ExplorerCommandHandler)"""
    import winreg
    R = winreg.HKEY_CLASSES_ROOT
    out, seen = [], set()
    for key in class_keys(path):
        base = key + "\\shellex\\ContextMenuHandlers"
        for name in _subkeys(R, base):
            clsid = name if name.startswith("{") else (_reg_default(R, base + "\\" + name) or "")
            clsid = clsid.strip()
            if not clsid.startswith("{") or clsid.upper() in seen:
                continue
            seen.add(clsid.upper())
            out.append(("menu", name, clsid, key))
        for verb in _subkeys(R, key + "\\shell"):
            clsid = _reg_value(R, key + "\\shell\\" + verb, "ExplorerCommandHandler")
            if clsid and clsid.startswith("{") and clsid.upper() not in seen:
                seen.add(clsid.upper())
                out.append(("command", verb, clsid, key))
    return out


def _dll_of(clsid):
    import winreg
    R = winreg.HKEY_CLASSES_ROOT
    dll = _reg_default(R, "CLSID\\" + clsid + "\\InprocServer32") or ""
    title = _reg_default(R, "CLSID\\" + clsid) or ""
    return dll, title


class _Done(Exception):
    """명령 처리기로 다시 재서 끝남 (오류 아님)"""


def _stack_setup():
    """v4: 이 재기 프로세스 안 느린 순간 기록 준비 (실패하면 None — 재기는 그대로)"""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:   # 배포판 파이썬(._pth)은 스크립트 폴더를 안 넣음
            sys.path.insert(0, here)
        import stacksample
        stacksample.configure(os.environ.get("QE_STACK_LOG_DIR", ""),
                              own_dirs=(sys.base_prefix, sys.prefix, os.path.dirname(sys.executable),
                                        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        return stacksample
    except Exception as e:
        print("느린 순간 기록 준비 실패:", repr(e), flush=True)
        return None


def _stack_end(sw):
    if sw is None:
        return None
    try:
        return sw.stop()
    except Exception as e:
        return {"line": f"느린 순간 기록 실패 {e!r}", "stacks": []}


def probe(path):
    import pythoncom
    import winreg
    import win32gui
    from win32com.shell import shell
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    path = os.path.abspath(path)
    parent, name = os.path.split(path)
    desk = shell.SHGetDesktopFolder()
    pidl_parent = shell.SHParseDisplayName(parent, 0)[0]
    pidl_item = shell.SHParseDisplayName(path, 0)[0]
    folder = desk.BindToObject(pidl_parent, None, shell.IID_IShellFolder)
    child = pidl_item[len(pidl_parent):]
    dobj = folder.GetUIObjectOf(0, [child], pythoncom.IID_IDataObject, 0)[1]
    items = shell.SHCreateShellItemArrayFromIDLists([pidl_item])
    ss = _stack_setup()
    td = int(os.environ.get("QE_PROBE_TEST_DELAY_MS") or 0)   # v4 시험용: 윈도우 기본 아닌 DLL(dwmapi) 안에서 기다리는 가짜 확장
    if td:
        import ctypes
        sw = ss.watch_here("재기 시험 지연", stage="재기") if ss else None
        t0 = time.perf_counter()
        while (time.perf_counter() - t0) * 1000 < td:
            if ctypes.windll.dwmapi.DwmFlush() != 0:
                ctypes.windll.kernel32.Sleep(20)
        print(json.dumps({"kind": "test", "name": "시험 지연(dwmapi)", "clsid": "", "dll": "dwmapi.dll", "where": "",
                          "ms": round((time.perf_counter() - t0) * 1000, 1), "err": "", "stack": _stack_end(sw)}, ensure_ascii=False), flush=True)
    for kind, hname, clsid, key in handlers(path):
        dll, title = _dll_of(clsid)
        err = ""
        sw = ss.watch_here(f"재기 {hname}", stage="재기") if ss else None
        t0 = time.perf_counter()
        try:
            if kind == "menu":
                ext = pythoncom.CoCreateInstance(clsid, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellExtInit)
                hk = None
                try:
                    hk = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, key)
                except OSError:
                    pass
                try:
                    ext.Initialize(pidl_parent, dobj, hk.handle if hk else 0)
                except pythoncom.com_error as ie:
                    # v2: OneDrive(FileSyncEx) 처럼 초기화를 안 받는 확장 = 명령 처리기일 수 있음 → 그 방식으로 다시
                    try:
                        ec = ext.QueryInterface(shell.IID_IExplorerCommand)
                    except pythoncom.com_error:
                        ec = pythoncom.CoCreateInstance(clsid, None, pythoncom.CLSCTX_INPROC_SERVER | pythoncom.CLSCTX_LOCAL_SERVER,
                                                        shell.IID_IExplorerCommand)
                    try:
                        ec.GetState(items, False)
                    except pythoncom.com_error as ge:
                        raise RuntimeError(f"초기화 {ie} / 명령 처리기 {ge}") from ge
                    kind = "menu→cmd"
                    raise _Done() from ie
                cm = ext.QueryInterface(shell.IID_IContextMenu)
                hm = win32gui.CreatePopupMenu()
                try:
                    cm.QueryContextMenu(hm, 0, 1, 0x7FFF, 0)
                finally:
                    win32gui.DestroyMenu(hm)
            else:
                ec = pythoncom.CoCreateInstance(clsid, None, pythoncom.CLSCTX_INPROC_SERVER | pythoncom.CLSCTX_LOCAL_SERVER,
                                                shell.IID_IExplorerCommand)
                ec.GetState(items, False)
        except _Done:
            pass
        except Exception as e:
            err = str(e)[:200]
        ms = (time.perf_counter() - t0) * 1000
        print(json.dumps({"kind": kind, "name": hname if not title else f"{hname} ({title})", "clsid": clsid,
                          "dll": dll, "where": key, "ms": round(ms, 1), "err": err, "stack": _stack_end(sw)}, ensure_ascii=False), flush=True)
    # v2·v3(확장별 재기 뒤): 윈도우가 실제로 만드는 메뉴 전체 (스토어 앱 항목·윈도우 기본 클라우드 항목까지) — 이 프로세스에선 처음이라 '처음' 값이 중요
    for nth in (("처음", "두 번째") if "--whole" in sys.argv else ()):   # v10: 3초 넘은 우클릭만
        err, cnt = "", 0
        sw = ss.watch_here(f"재기 메뉴 전체 {nth}", stage="재기") if ss else None
        t0 = time.perf_counter()
        try:
            cm = folder.GetUIObjectOf(0, [child], shell.IID_IContextMenu, 0)[1]
            hm = win32gui.CreatePopupMenu()
            try:
                cm.QueryContextMenu(hm, 0, 1, 0x7FFF, 0x14)
                cnt = win32gui.GetMenuItemCount(hm)
            finally:
                win32gui.DestroyMenu(hm)
            cm = None
        except Exception as e:
            err = str(e)[:200]
        print(json.dumps({"kind": "whole", "name": f"윈도우 메뉴 전체 {nth} (항목 {cnt})", "clsid": "", "dll": "", "where": "",
                          "ms": round((time.perf_counter() - t0) * 1000, 1), "err": err, "stack": _stack_end(sw)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--probe":
        try:
            probe(sys.argv[2])
        except Exception as e:
            print("probe 실패:", repr(e), flush=True)
        os._exit(0)
