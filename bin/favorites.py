# -*- coding: utf-8 -*-
"""즐겨찾기 목록 (즐겨찾기 바·사이드바·우클릭 메뉴가 같은 목록 하나를 공유)

파일: bin\\4Dir_favorites.json  [{"name":..., "path":..., "group": 묶음 이름(없으면 맨 위)}, ...]
묶음(group): 같은 묶음 항목은 목록에서 항상 붙어 있음(normalize). 바·메뉴에서는 묶음 하나 = 버튼/하위메뉴 하나.
즐겨찾기는 사용자가 직접 등록한 것만 (윈도우 탐색기 즐겨찾기와 별개). 처음엔 비어 있음.
윈도우 탐색기 '즐겨찾기(고정 항목)'은 메뉴에서 원할 때만 가져온다(읽기만).

2.0.0 (0.9.160 b2, 사용자 11/29 '집 PC 에 회사 즐겨찾기 — PC 마다 따로'): 파일 하나에 PC 이름(COMPUTERNAME)별 목록
  {"ver": 2, "pcs": {"<PC>": {"items": [...], "saved": "YYYY-MM-DD HH:MM:SS"}, ...}}
  items = 이 PC 목록. 저장할 때 파일을 다시 읽어 다른 PC 몫은 그대로 두고 이 PC 몫만 바꿈.
  옛 형식(목록 하나)은 처음 읽을 때 이 PC 몫으로 옮김(옛 파일은 4Dir_favorites_옛형식_백업.json 으로 남김).
  PC 이름은 환경변수 QE_PC 로 바꿀 수 있음(시험용).
"""
import os
import json
import time
import shutil
import logging

FAVORITES_VER = "2.2.1"   # 2.2.1: 알림 목록을 복사본으로 돎 — 닫힌 창 탐색 창이 알림 중 자기를 빼면 다음 창 즐겨찾기 줄을 건너뛰던 것(0.9.179 빌드 3, 사용자 12/14 '왼쪽엔 나오는데 위 줄엔 안 나옴') / 2.2.0: 백업에서 즐겨찾기만 불러오기 / 2.1.0: PC 별명 (사용자 11/29) / 2.0.0: PC 별 목록
log = logging.getLogger("QE.fav")
BIN_DIR = os.path.dirname(os.path.abspath(__file__))
from datadir import DATA_DIR  # 0.9.114
FAV_FILE = os.path.join(DATA_DIR, "4Dir_favorites.json")


def pc_name():
    return (os.environ.get("QE_PC") or os.environ.get("COMPUTERNAME") or "PC").strip() or "PC"


def read_file(path):
    """파일 → {"pcs": {...}} (옛 형식은 {"old": [...]}, 없거나 깨지면 None)"""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return {"old": [d for d in data if isinstance(d, dict) and d.get("path")]}
    if isinstance(data, dict) and isinstance(data.get("pcs"), dict):
        pcs = {}
        for k, v in data["pcs"].items():
            its = v.get("items") if isinstance(v, dict) else v
            pcs[str(k)] = {"items": [d for d in (its or []) if isinstance(d, dict) and d.get("path")],
                           "saved": (v.get("saved") if isinstance(v, dict) else "") or ""}
            if isinstance(v, dict) and v.get("label"):   # 2.1.0 별명 (화면에만, 키는 컴퓨터 이름 그대로)
                pcs[str(k)]["label"] = str(v["label"])
        return {"pcs": pcs}
    raise ValueError("알 수 없는 즐겨찾기 형식")


def merge_restored(local_path, restored_path, backup_pc=None, label=None):
    """2.0.0 설정 가져오기(복원): 백업의 즐겨찾기를 PC 별로 합쳐 local_path 에 씀 (통째로 덮어쓰지 않음) → 다른 PC 몫 항목 수
    새 형식: 이 PC 몫이 백업에 있으면 그것(포맷 뒤 자기 백업), 없으면 지금 것 유지. 다른 PC 몫은 백업 것, 백업에 없는 PC 는 그대로.
    옛 형식(목록 하나): 이 PC 목록이 비었으면 이 PC 로, 아니면 백업 PC 이름(없으면 label) 몫으로."""
    me = pc_name()
    try:
        cur = read_file(local_path)
    except Exception:
        log.exception("복원 합치기: 지금 즐겨찾기 읽기 실패 → 빈 것으로")
        cur = None
    pcs = dict(cur["pcs"]) if cur and "pcs" in cur else ({me: {"items": cur["old"], "saved": ""}} if cur and "old" in cur else {})
    new = read_file(restored_path)
    if not new:
        return 0
    if "pcs" in new:
        for k, v in new["pcs"].items():
            if not v.get("label") and (pcs.get(k) or {}).get("label"):
                v["label"] = pcs[k]["label"]   # 2.1.0 백업에 별명이 없으면 지금 별명 유지
            pcs[k] = v
        how = "새 형식, 이 PC 몫 " + ("백업 것" if me in new["pcs"] else "그대로")
    else:
        mine = (pcs.get(me) or {}).get("items") or []
        if not mine:
            pcs[me] = {"items": new["old"], "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
            how = "옛 형식 → 이 PC (비어 있었음)"
        else:
            key = backup_pc if backup_pc and backup_pc != me else (label or time.strftime("가져온 목록 %Y-%m-%d"))
            pcs[key] = {"items": new["old"], "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
            how = f"옛 형식 → {key} 몫 (이 PC 목록 {len(mine)}개 유지)"
    write_file(local_path, pcs)
    others = sum(len(v["items"]) for k, v in pcs.items() if k != me)
    log.info("복원 즐겨찾기 합치기: %s · PC %s · 다른 PC 항목 %d", how, {k: len(v["items"]) for k, v in pcs.items()}, others)
    return others


def write_file(path, pcs):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"ver": 2, "pcs": pcs}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
QUICK_ACCESS = "shell:::{3936E9E4-D92C-4EEE-A85A-BC16D5EA0819}"   # 즐겨찾기(고정+자주 쓰는 폴더)


class Favorites:
    def __init__(self, path=FAV_FILE):
        self.path = path
        self.items = []
        self.listeners = []

    # ---------------------------------------------------------- 읽기/쓰기
    def load(self):
        pc = pc_name()
        try:
            data = read_file(self.path)
        except Exception:
            log.exception("즐겨찾기 파일 깨짐 → 빈 목록 (깨진 파일은 .broken 으로 남김)")
            try:
                shutil.copy2(self.path, self.path + ".broken")
            except Exception:
                pass
            data = None
        if data and "old" in data:   # 옛 형식 → 이 PC 몫
            self.items = data["old"]
            bak = os.path.join(os.path.dirname(self.path), "4Dir_favorites_옛형식_백업.json")
            try:
                if not os.path.exists(bak):
                    shutil.copy2(self.path, bak)
            except Exception:
                log.exception("옛 즐겨찾기 백업 실패")
            log.info("즐겨찾기 옛 형식 %d개 → 이 PC(%s) 몫으로 옮김 (백업 %s)", len(self.items), pc, bak)
            self.save()
            return
        if data:
            self.items = (data["pcs"].get(pc) or {}).get("items", [])
            log.info("즐겨찾기 %d개 불러옴 (PC %s, 다른 PC %s)", len(self.items), pc,
                     {k: len(v["items"]) for k, v in data["pcs"].items() if k != pc})
            return
        self.items = []
        self.save()

    # ---------------------------------------------------------- 2.0.0 PC 별
    def _pcs(self):
        """파일의 PC 별 목록 (옛 형식·없음 = 빈 것)"""
        try:
            data = read_file(self.path)
        except Exception:
            log.exception("즐겨찾기 파일 읽기 실패")
            data = None
        return dict(data["pcs"]) if data and "pcs" in data else {}

    def pcs(self):
        """다른 PC 목록 [(PC 이름, 개수, 저장 시각, 별명)] (이 PC 는 빼고, 최근 저장 먼저)"""
        me = pc_name()
        out = [(k, len(v["items"]), v.get("saved", ""), v.get("label", "")) for k, v in self._pcs().items() if k != me]
        return sorted(out, key=lambda x: x[2], reverse=True)

    def label_of(self, pc):
        """2.1.0 PC 별명 (없으면 '')"""
        return (self._pcs().get(pc) or {}).get("label", "")

    def set_label(self, pc, label):
        """2.1.0 PC 별명 붙이기·지우기 (빈 글자 = 지움). 목록·컴퓨터 이름은 그대로, 화면에 보이는 이름만"""
        pcs = self._pcs()
        ent = pcs.setdefault(pc, {"items": list(self.items) if pc == pc_name() else [], "saved": time.strftime("%Y-%m-%d %H:%M:%S")})
        label = (label or "").strip()
        if label:
            ent["label"] = label
        else:
            ent.pop("label", None)
        write_file(self.path, pcs)
        log.info("즐겨찾기 PC 별명 %s → %r", pc, label)

    def items_of(self, pc):
        if pc == pc_name():
            return list(self.items)
        return list((self._pcs().get(pc) or {}).get("items", []))

    def import_from(self, pc, items=None):
        """다른 PC 즐겨찾기를 이 PC 로 (items 없으면 전부). 이미 있는 경로는 건너뜀, 묶음 유지 → 가져온 개수"""
        src = self.items_of(pc) if items is None else items
        have = {os.path.normcase(d["path"]) for d in self.items}
        n = 0
        for d in src:
            if os.path.normcase(d["path"]) in have:
                continue
            self.items.append(dict(d))
            have.add(os.path.normcase(d["path"]))
            n += 1
        log.info("즐겨찾기 가져오기 PC %s → 이 PC: %d개 (건너뜀 %d)", pc, n, len(src) - n)
        if n:
            self.save()
        return n

    def drop_pc(self, pc):
        """다른 PC 몫 지우기 (이 PC 는 안 됨)"""
        if pc == pc_name():
            return False
        pcs = self._pcs()
        if pc not in pcs:
            return False
        n = len(pcs.pop(pc)["items"])
        write_file(self.path, pcs)
        log.info("즐겨찾기 다른 PC 몫 지움 %s (%d개)", pc, n)
        return True

    def import_backup(self, zip_path):
        """2.2.0 백업 zip 에서 즐겨찾기만 → 다른 PC 몫으로 추가 (다른 설정·이 PC 목록은 안 건드림) → 추가한 PC 이름 목록
        새 형식: 이 PC 가 아닌 PC 몫은 그대로(같은 이름이 있으면 백업 것으로 바꿈), 이 PC 몫은 '<이 PC> (백업 날짜)' 로.
        옛 형식: 백업을 만든 PC 이름(백업 정보·파일 이름) 몫, 모르면 zip 이름."""
        import zipfile
        import re
        import tempfile
        me = pc_name()
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            if "4Dir_favorites.json" not in names:
                log.info("백업에 즐겨찾기 없음 %s", zip_path)
                return []
            raw = z.read("4Dir_favorites.json")
            try:
                info = json.loads(z.read("4Dir_backup.json").decode("utf-8")) if "4Dir_backup.json" in names else {}
            except Exception:
                info = {}
        tmp = os.path.join(tempfile.gettempdir(), "4Dir_fav_from_backup.json")
        with open(tmp, "wb") as f:
            f.write(raw)
        try:
            new = read_file(tmp)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        stamp = (info.get("saved") or time.strftime("%Y-%m-%d"))[:10]
        m = re.match(r"4Dir_backup_\d{8}_\d{6}_(.+)\.zip$", os.path.basename(zip_path), re.I)
        src_pc = info.get("pc") or (m.group(1) if m else None)
        add = {}
        if new and "pcs" in new:
            for k, v in new["pcs"].items():
                if v["items"]:
                    add[k if k != me else f"{me} ({stamp})"] = v
        elif new and new.get("old"):
            k = src_pc or os.path.splitext(os.path.basename(zip_path))[0]
            add[k if k != me else f"{me} ({stamp})"] = {"items": new["old"], "saved": info.get("saved") or time.strftime("%Y-%m-%d %H:%M:%S")}
        if not add:
            log.info("백업에 가져올 즐겨찾기 없음 %s", zip_path)
            return []
        pcs = self._pcs()
        for k, v in add.items():
            if not v.get("label") and (pcs.get(k) or {}).get("label"):
                v["label"] = pcs[k]["label"]
            pcs[k] = v
        if me not in pcs:
            pcs[me] = {"items": list(self.items), "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
        write_file(self.path, pcs)
        log.info("백업에서 즐겨찾기만 불러옴 %s → %s", os.path.basename(zip_path), {k: len(v["items"]) for k, v in add.items()})
        return list(add)

    def move_mine_to(self, pc):
        """이 PC 목록을 다른 PC 이름 몫으로 넘기고 이 PC 는 비움 (집 PC 에 들어온 회사 목록 정리용)"""
        pcs = self._pcs()
        pcs[pc] = {"items": list(self.items), "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
        pcs[pc_name()] = {"items": [], "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
        write_file(self.path, pcs)
        log.info("즐겨찾기 이 PC(%s) 목록 %d개 → %s 몫으로 넘김", pc_name(), len(self.items), pc)
        self.items = []
        self.save()

    def normalize(self):
        """같은 묶음 항목을 그 묶음 첫 항목 자리에 모음 (순서는 유지)"""
        out, seen = [], set()
        for d in self.items:
            g = d.get("group") or ""
            if not g:
                d.pop("group", None)
                out.append(d)
            elif g not in seen:
                seen.add(g)
                out += [x for x in self.items if (x.get("group") or "") == g]
        self.items = out

    def entries(self):
        """바·메뉴용: [(start, end, 묶음 이름 or None)] — 낱개는 end = start + 1"""
        out, i = [], 0
        while i < len(self.items):
            g = self.items[i].get("group") or ""
            j = i + 1
            if g:
                while j < len(self.items) and (self.items[j].get("group") or "") == g:
                    j += 1
            out.append((i, j, g or None))
            i = j
        return out

    def groups(self):
        return [g for _, _, g in self.entries() if g]

    def save(self):
        self.normalize()
        pcs = self._pcs()   # 2.0.0: 다른 PC 몫은 파일 그대로 (같은 폴더를 여러 PC 가 써도 서로 안 지움)
        lab = (pcs.get(pc_name()) or {}).get("label")
        pcs[pc_name()] = {"items": self.items, "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
        if lab:
            pcs[pc_name()]["label"] = lab
        write_file(self.path, pcs)
        for fn in list(self.listeners):   # 2.2.1 복사본: 알림 받는 쪽이 목록에서 자기를 빼도 다음 것을 안 건너뜀
            try:
                fn()
            except Exception:
                log.exception("즐겨찾기 갱신 알림 실패")

    # ---------------------------------------------------------- 편집
    def add(self, path, name=None, pos=None, group=None, file=False):
        """file=True: 파일·바로가기 즐겨찾기 (0.9.114 이슈 #8) — 누르면 연결 프로그램으로 엶. 경로만 기억(원본은 안 건드림)"""
        path = os.path.normpath(path)
        if any(os.path.normcase(d["path"]) == os.path.normcase(path) for d in self.items):
            log.info("즐겨찾기 이미 있음 %s", path)
            return False
        base = os.path.basename(path.rstrip("\\")) or path
        if file and base.lower().endswith(".lnk"):
            base = base[:-4]
        d = {"name": name or base, "path": path}
        if file:
            d["file"] = True
        if group:   # 묶음 안으로 → 그 묶음 맨 끝
            d["group"] = group
            last = max((k for k, x in enumerate(self.items) if x.get("group") == group), default=None)
            if last is not None:
                pos = last + 1
        if pos is None:
            self.items.append(d)
        else:
            self.items.insert(pos, d)
        log.info("즐겨찾기 추가 %s%s", path, " (파일)" if file else "")
        self.save()
        return True

    def remove(self, i):
        d = self.items.pop(i)
        log.info("즐겨찾기 삭제 %s", d["path"])
        self.save()

    def rename(self, i, name):
        self.items[i]["name"] = name
        self.save()

    DECO_KEYS = ("color", "emoji", "bold", "emoji_tail")   # emoji_tail = 이모지를 이름 뒤에 (0.9.130 빌드 3)   # 0.9.130 꾸미기 (받은 의견 11/10 '즐겨찾기 폴더를 색·이모지로 강조')

    def set_deco(self, i, **kw):
        """꾸미기: color = 색 이름(labels.TAB_COLORS) 또는 '#rrggbb', emoji = 글자, bold = True. 값이 없으면(None·''·False) 뺌"""
        d = self.items[i]
        for k, v in kw.items():
            if k in self.DECO_KEYS:
                if v:
                    d[k] = v
                else:
                    d.pop(k, None)
        log.info("즐겨찾기 꾸미기 %s → %s", d["path"], {k: d[k] for k in self.DECO_KEYS if k in d})
        self.save()

    def move(self, i, j):
        d = self.items.pop(i)
        self.items.insert(j, d)
        self.save()

    def move_block(self, start, end, pos):
        """items[start:end] (낱개 또는 묶음 하나)를 pos(옮기기 전 기준 자리) 앞으로. 제자리면 False"""
        if start <= pos <= end:
            return False
        blk = self.items[start:end]
        rest = self.items[:start] + self.items[end:]
        k = pos if pos < start else pos - (end - start)
        self.items = rest[:k] + blk + rest[k:]
        log.info("즐겨찾기 순서 [%d:%d] -> %d", start, end, k)
        self.save()
        return True

    def replace_all(self, items):
        """정리 창에서 확인 → 목록 통째로 바꿈"""
        self.items = [dict(d) for d in items if d.get("path")]
        log.info("즐겨찾기 정리 적용: %d개, 묶음 %s", len(self.items),
                 sorted({d["group"] for d in self.items if d.get("group")}))
        self.save()

    def reimport(self):
        added = 0
        for d in import_windows_pinned():
            if self.add(d["path"], d["name"]):
                added += 1
        return added


def windows_pinned(timeout=2.0):
    """왼쪽 탐색 창용: 윈도우 탐색기에 고정한 폴더 목록 (읽기만).
    끊긴 네트워크 폴더가 고정돼 있으면 셸이 멈출 수 있어 따로 돌리고 timeout 초 안에 답이 없으면 None"""
    import threading
    box = {}
    th = threading.Thread(target=lambda: box.setdefault("r", import_windows_pinned()), daemon=True, name="win-pinned")
    t0 = time.time()
    th.start()
    th.join(timeout)
    if "r" not in box:
        log.warning("윈도우 고정 폴더 읽기 %.1f초 안에 응답 없음 → 건너뜀", timeout)
        return None
    log.info("윈도우 고정 폴더 %d개 (%.0fms)", len(box["r"]), (time.time() - t0) * 1000)
    return box["r"]


def import_windows_pinned():
    """윈도우 탐색기 즐겨찾기 중 '고정된' 폴더만 (System.Home.IsPinned=True)"""
    out = []
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        sh = win32com.client.Dispatch("Shell.Application")
        ns = sh.NameSpace(QUICK_ACCESS)
        for it in (ns.Items() if ns else []):
            try:
                pinned = it.ExtendedProperty("System.Home.IsPinned")
            except Exception:
                pinned = None
            if it.IsFolder and pinned and it.Path and not it.Path.startswith("::"):
                out.append({"name": it.Name, "path": it.Path})
        del ns, sh
    except Exception:
        log.exception("윈도우 즐겨찾기 가져오기 실패")
    log.info("윈도우 고정 즐겨찾기 %d개 가져옴", len(out))
    return out
