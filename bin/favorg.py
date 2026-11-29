# -*- coding: utf-8 -*-
"""즐겨찾기 정리 창 — 여러 개 삭제, 순서 바꾸기(끌기·위/아래), 이름 바꾸기, 묶음(폴더처럼 모으기), 없는 폴더 찾기

- 목록 맨 위 = 낱개 즐겨찾기와 묶음. 묶음 안 = 즐겨찾기 (묶음 안에 묶음은 없음).
- [확인] 을 눌러야 적용, [취소]·닫기 = 그대로. 띄워 둔 채 4Dir 를 계속 쓸 수 있음(창 모달 아님).
- 없는 폴더 확인은 뒤에서(끊긴 네트워크 경로가 창을 멈추지 않게).
- 1.2.0 (0.9.160 b2): 즐겨찾기가 PC 별 → 맨 위 'PC' 고르기. 다른 PC 목록은 읽기만 + 이 PC 로 가져오기·그 PC 몫 지우기
  (이것도 [확인] 을 눌러야 적용).
"""
import os
import logging
import threading

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from i18n import T
import shellops

log = logging.getLogger("QE.favorg")
VERSION = "1.4.0"   # 1.4.0: 백업에서 즐겨찾기만 불러오기 / 1.3.0: PC 별명 (사용자 11/29) / 1.2.0: PC 별 즐겨찾기 / 1.1.0 1.1.0 (0.9.114 이슈 #8): 파일 즐겨찾기 아이콘·있는지 확인
ITEM_ICON = None   # main 이 넣음: 즐겨찾기 dict → QIcon
PATH_ROLE = Qt.UserRole + 1     # 즐겨찾기 경로 (묶음은 None)
KIND_ROLE = Qt.UserRole + 2     # "fav" / "group"
FILE_ROLE = Qt.UserRole + 3     # 0.9.114 파일 즐겨찾기 표시 (정리 뒤에도 유지)
DECO_ROLE = Qt.UserRole + 4     # 0.9.130 꾸미기(색·이모지·굵게) — 정리 뒤에도 유지
SRC_ROLE = Qt.UserRole + 5      # 1.2.0 다른 PC 목록 항목의 원래 dict


class _Sig(QtCore.QObject):
    exists = QtCore.Signal(str, bool)


class FavTree(QtWidgets.QTreeWidget):
    """끌어서 순서 바꾸기. 묶음 안에 묶음·즐겨찾기 아래에 무엇을 넣는 것은 막음"""

    def dropEvent(self, ev):
        tgt = self.itemAt(ev.position().toPoint())
        pos = self.dropIndicatorPosition()
        moving = self.selectedItems()
        has_group = any(it.data(0, KIND_ROLE) == "group" for it in moving)
        into_group = tgt is not None and (
            (tgt.data(0, KIND_ROLE) == "group" and pos == QtWidgets.QAbstractItemView.OnItem)
            or (tgt.parent() is not None and pos != QtWidgets.QAbstractItemView.OnItem))
        if tgt is not None and tgt.data(0, KIND_ROLE) == "fav" and pos == QtWidgets.QAbstractItemView.OnItem:
            ev.ignore()   # 즐겨찾기 위에 겹쳐 놓기 = 안 됨
            return
        if has_group and into_group:
            ev.ignore()   # 묶음 안에 묶음 = 안 됨
            return
        super().dropEvent(ev)
        for it in moving:
            self._fix_flags(it)
            if it.data(0, KIND_ROLE) == "group":
                it.setExpanded(True)
        log.info("정리 창: 끌어서 옮김 %d개", len(moving))

    @staticmethod
    def _fix_flags(it):
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled | Qt.ItemIsEditable
        if it.data(0, KIND_ROLE) == "group":
            it.setFlags(base | Qt.ItemIsDropEnabled)
        else:
            it.setFlags(base)


class FavOrganizer(QtWidgets.QWidget):
    def __init__(self, fav, settings=None, select_group=None):
        super().__init__(None, Qt.Window)
        self.fav = fav
        self.setWindowTitle(T("즐겨찾기 정리"))
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(760, 560)
        self.sig = _Sig()
        self.sig.exists.connect(self._mark_exists)
        self._missing = set()
        lay = QtWidgets.QVBoxLayout(self)
        tip = QtWidgets.QLabel(T("끌어서 순서 바꾸기·묶음에 넣기 · 여러 개 선택(Ctrl·Shift) 후 Delete · F2 이름 바꾸기 · [확인]을 눌러야 적용됩니다"))
        tip.setWordWrap(True)
        lay.addWidget(tip)
        # 1.2.0 PC 고르기 (다른 PC 몫이 있을 때만)
        self._others = fav.pcs() if hasattr(fav, "pcs") else []
        self._drop_pcs = set()
        pr = QtWidgets.QHBoxLayout()
        pr.setContentsMargins(0, 0, 0, 0)
        pr.addWidget(QtWidgets.QLabel(T("PC:")))
        self.pc_box = QtWidgets.QComboBox()
        self._fill_pcs()
        self.pc_box.currentIndexChanged.connect(self._pc_changed)
        pr.addWidget(self.pc_box, 1)
        b_lab = QtWidgets.QPushButton(T("별명…"))
        b_lab.setToolTip(T("고른 PC 에 알아보기 쉬운 이름을 붙입니다 (예: 집·회사). 컴퓨터 이름은 그대로"))
        b_lab.clicked.connect(self.rename_pc)
        pr.addWidget(b_lab)
        b_bk = QtWidgets.QToolButton()   # 1.4.0 백업에서 즐겨찾기만 불러오기 (사용자 11/29)
        b_bk.setText(T("백업에서 불러오기"))
        b_bk.setToolTip(T("다른 PC 의 백업에서 즐겨찾기만 읽어 PC 목록에 넣습니다. 다른 설정은 바꾸지 않습니다"))
        b_bk.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        bm = QtWidgets.QMenu(b_bk)
        bm.addAction(T("백업 파일(zip)에서…"), self.load_backup_file)
        bm.addAction(T("구글 드라이브 백업에서…"), self.load_backup_gdrive)
        b_bk.setMenu(bm)
        pr.addWidget(b_bk)
        self.gdrive_pick = None   # main 이 넣음: gdrive_pick(after) — 로그인 안 돼 있으면 False
        self.pc_row = QtWidgets.QWidget()
        self.pc_row.setLayout(pr)
        lay.addWidget(self.pc_row)
        row = QtWidgets.QHBoxLayout()
        self.tree = FavTree()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([T("이름"), T("경로")])
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.tree.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
        self.tree.setDefaultDropAction(Qt.MoveAction)
        self.tree.setEditTriggers(QtWidgets.QAbstractItemView.EditKeyPressed)
        self.tree.header().resizeSection(0, 260)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        self.other = QtWidgets.QTreeWidget()   # 1.2.0 다른 PC 목록 (읽기만)
        self.other.setColumnCount(2)
        self.other.setHeaderLabels([T("이름"), T("경로")])
        self.other.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.other.header().resizeSection(0, 260)
        self.other.itemSelectionChanged.connect(self._update_buttons)
        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self.tree)
        self.stack.addWidget(self.other)
        row.addWidget(self.stack, 1)
        side_w = QtWidgets.QWidget()
        side = QtWidgets.QVBoxLayout(side_w)
        side.setContentsMargins(0, 0, 0, 0)

        def btn(text, fn, tip=None):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            if tip:
                b.setToolTip(tip)
            side.addWidget(b)
            return b
        self.b_up = btn(T("▲ 위로"), lambda: self.move_sel(-1))
        self.b_down = btn(T("▼ 아래로"), lambda: self.move_sel(1))
        side.addSpacing(8)
        self.b_ren = btn(T("이름 바꾸기 (F2)"), self.rename_sel)
        self.b_del = btn(T("삭제 (Delete)"), self.delete_sel)
        side.addSpacing(8)
        btn(T("새 묶음…"), self.new_group, T("선택한 즐겨찾기를 새 묶음으로 모읍니다 (선택 없으면 빈 묶음)"))
        self.b_out = btn(T("묶음에서 빼기"), self.take_out, T("선택한 즐겨찾기를 묶음 밖(맨 위 목록)으로"))
        self.b_ungroup = btn(T("묶음 풀기"), self.ungroup, T("묶음을 없애고 안의 즐겨찾기는 그 자리에 남김"))
        side.addSpacing(8)
        self.b_missing = btn(T("없는 폴더 선택"), self.select_missing, T("지워졌거나 옮겨진 폴더 (회색)"))
        side.addStretch(1)
        side2_w = QtWidgets.QWidget()   # 1.2.0 다른 PC 를 볼 때 단추
        side2 = QtWidgets.QVBoxLayout(side2_w)
        side2.setContentsMargins(0, 0, 0, 0)

        def btn2(text, fn, tip=None):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            if tip:
                b.setToolTip(tip)
            side2.addWidget(b)
            return b
        self.b_take = btn2(T("고른 것 이 PC로 가져오기"), lambda: self.take_other(False), T("이미 이 PC 에 있는 경로는 건너뜁니다"))
        self.b_take_all = btn2(T("전부 이 PC로 가져오기"), lambda: self.take_other(True), T("이미 이 PC 에 있는 경로는 건너뜁니다"))
        side2.addSpacing(8)
        self.b_drop_pc = btn2(T("이 목록 지우기"), self.drop_other, T("이 PC 이름의 즐겨찾기 목록을 파일에서 지웁니다 (그 PC 에서 4Dir 를 쓰면 다시 생김)"))
        side2.addStretch(1)
        self.side_stack = QtWidgets.QStackedWidget()
        self.side_stack.addWidget(side_w)
        self.side_stack.addWidget(side2_w)
        row.addWidget(self.side_stack)
        lay.addLayout(row, 1)
        bot = QtWidgets.QHBoxLayout()
        self.info = QtWidgets.QLabel()
        bot.addWidget(self.info, 1)
        ok = QtWidgets.QPushButton(T("확인"))
        ok.setDefault(True)
        ok.clicked.connect(self.apply)
        cancel = QtWidgets.QPushButton(T("취소"))
        cancel.clicked.connect(self.close)
        bot.addWidget(ok)
        bot.addWidget(cancel)
        lay.addLayout(bot)
        QtGui.QShortcut(QtGui.QKeySequence(Qt.Key_Delete), self.tree, self.delete_sel)
        self.load(select_group)
        log.info("즐겨찾기 정리 창 열기 %d개 (v%s)", len(fav.items), VERSION)

    # ---------------------------------------------------------- 목록
    def _fav_item(self, d):
        it = QtWidgets.QTreeWidgetItem([d["name"], d["path"]])
        it.setIcon(0, ITEM_ICON(d) if ITEM_ICON else shellops.icon_for("", True, 16))   # 0.9.114 파일 즐겨찾기는 파일 아이콘
        it.setData(0, PATH_ROLE, d["path"])
        it.setData(0, KIND_ROLE, "fav")
        it.setData(0, FILE_ROLE, bool(d.get("file")))
        it.setData(0, DECO_ROLE, {k: d[k] for k in ("color", "emoji", "bold", "emoji_tail") if d.get(k)})
        it.setToolTip(1, d["path"])
        FavTree._fix_flags(it)
        return it

    def _group_item(self, name):
        it = QtWidgets.QTreeWidgetItem([name, ""])
        it.setIcon(0, group_icon(16))
        f = it.font(0)
        f.setBold(True)
        it.setFont(0, f)
        it.setData(0, KIND_ROLE, "group")
        FavTree._fix_flags(it)
        return it

    def load(self, select_group=None):
        self.tree.clear()
        for start, end, g in self.fav.entries():
            if g:
                gi = self._group_item(g)
                self.tree.addTopLevelItem(gi)
                for d in self.fav.items[start:end]:
                    gi.addChild(self._fav_item(d))
                gi.setExpanded(True)
                if g == select_group:
                    gi.setSelected(True)
                    self.tree.scrollToItem(gi)
            else:
                self.tree.addTopLevelItem(self._fav_item(self.fav.items[start]))
        paths = [d["path"] for d in self.fav.items]
        threading.Thread(target=self._check_exists, args=(paths,), daemon=True, name="fav-exists").start()
        self._update_buttons()

    # ---------------------------------------------------------- 1.2.0 다른 PC
    @staticmethod
    def _disp(name, label):
        return f"{label} ({name})" if label else name

    def _fill_pcs(self, keep=None):
        """1.3.0 PC 고르기 목록 (별명 반영). keep = 다시 고를 PC (None = 이 PC)"""
        import favorites
        me = favorites.pc_name()
        self._labels = {me: self.fav.label_of(me) if hasattr(self.fav, "label_of") else ""}
        self.pc_box.blockSignals(True)
        self.pc_box.clear()
        self.pc_box.addItem(T("이 PC ({0})").format(self._disp(me, self._labels[me])), None)
        for name, n, saved, label in self._others:
            self._labels[name] = label
            self.pc_box.addItem(T("{0} · {1}개 · {2}").format(self._disp(name, label), n, (saved or "")[:10]), name)
        i = self.pc_box.findData(keep) if keep else 0
        self.pc_box.setCurrentIndex(max(i, 0))
        self.pc_box.blockSignals(False)

    def rename_pc(self):
        """1.3.0 고른 PC 별명 붙이기 (바로 저장 — 목록 편집과 따로)"""
        import favorites
        pc = self.pc_box.currentData() or favorites.pc_name()
        t, ok = QtWidgets.QInputDialog.getText(self, T("PC 별명"), T("{0} 의 별명 (비우면 컴퓨터 이름만):").format(pc), text=self._labels.get(pc, ""))
        if not ok:
            return
        self.fav.set_label(pc, t)
        self._others = self.fav.pcs()
        self._fill_pcs(self.pc_box.currentData())
        self._update_buttons()

    def load_backup_file(self):
        p, _f = QtWidgets.QFileDialog.getOpenFileName(self, T("백업에서 즐겨찾기 불러오기"),
                                                     os.path.join(os.path.expanduser("~"), "Documents"), "zip (*.zip)")
        if p:
            self.load_backup(p)

    def load_backup_gdrive(self):
        if not self.gdrive_pick or not self.gdrive_pick(self.load_backup):
            QtWidgets.QMessageBox.information(self, T("백업에서 즐겨찾기 불러오기"),
                                              T("구글 드라이브에 연결돼 있지 않습니다. 설정 ▸ 백업에서 구글로 로그인한 뒤 다시 해 주세요."))

    def load_backup(self, path):
        """1.4.0 백업 zip → 즐겨찾기만 다른 PC 목록으로 (바로 저장 — 이 PC 목록·다른 설정은 그대로)"""
        try:
            added = self.fav.import_backup(path)
        except Exception as ex:
            log.exception("백업에서 즐겨찾기 불러오기 실패 %s", path)
            QtWidgets.QMessageBox.warning(self, T("백업에서 즐겨찾기 불러오기"), T("불러오지 못했습니다: {0}").format(ex))
            return []
        try:
            if not added:
                QtWidgets.QMessageBox.information(self, T("백업에서 즐겨찾기 불러오기"), T("이 백업에는 불러올 즐겨찾기가 없습니다."))
                return []
            self._others = self.fav.pcs()
            self._fill_pcs(added[0])
            self.pc_row.setVisible(True)
            self._pc_changed()
            log.info("정리 창: 백업에서 PC 목록 %s 불러옴", added)
        except RuntimeError:   # 받는 동안 창을 닫음
            pass
        return added

    def _pc_changed(self, *_):
        pc = self.pc_box.currentData()
        self.stack.setCurrentIndex(1 if pc else 0)
        self.side_stack.setCurrentIndex(1 if pc else 0)
        if pc:
            self.other.clear()
            items = [] if pc in self._drop_pcs else self.fav.items_of(pc)
            groups = {}
            for d in items:
                it = self._fav_item(d)
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                it.setData(0, SRC_ROLE, dict(d))
                g = d.get("group")
                if g:
                    if g not in groups:
                        gi = self._group_item(g)
                        gi.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                        self.other.addTopLevelItem(gi)
                        gi.setExpanded(True)
                        groups[g] = gi
                    groups[g].addChild(it)
                else:
                    self.other.addTopLevelItem(it)
            for p in {d["path"] for d in items} & self._missing:   # 이미 확인한 없는 폴더는 바로 회색
                self._mark_exists(p, False)
            threading.Thread(target=self._check_exists, args=([d["path"] for d in items],), daemon=True, name="fav-exists-pc").start()
            log.info("정리 창: 다른 PC %s 목록 %d개 보기", pc, len(items))
        self._update_buttons()

    def _other_tree_items(self):
        out = []
        for i in range(self.other.topLevelItemCount()):
            t = self.other.topLevelItem(i)
            out += [t.child(k) for k in range(t.childCount())] if t.data(0, KIND_ROLE) == "group" else [t]
        return out

    def _other_items(self, only_sel):
        out = []
        for c in self._other_tree_items():
            p = c.parent()
            if not only_sel or c.isSelected() or (p is not None and p.isSelected()):
                out.append(c.data(0, SRC_ROLE))
        return out

    def take_other(self, all_):
        """다른 PC 즐겨찾기 → 이 PC 목록(창 안)에 덧붙임. 같은 경로는 건너뜀, 묶음 이름 유지 ([확인] 해야 저장)"""
        pc = self.pc_box.currentData()
        src = self._other_items(not all_)
        have = {os.path.normcase(it.data(0, PATH_ROLE)) for it in self._all_fav_items()}
        n = 0
        for d in src:
            if os.path.normcase(d["path"]) in have:
                continue
            have.add(os.path.normcase(d["path"]))
            it = self._fav_item(d)
            g = d.get("group")
            if g:
                gi = next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())
                           if self.tree.topLevelItem(i).data(0, KIND_ROLE) == "group" and self.tree.topLevelItem(i).text(0) == g), None)
                if gi is None:
                    gi = self._group_item(g)
                    self.tree.addTopLevelItem(gi)
                    gi.setExpanded(True)
                gi.addChild(it)
            else:
                self.tree.addTopLevelItem(it)
            n += 1
        self.taken = getattr(self, "taken", 0) + n
        log.info("정리 창: PC %s 에서 %d개 가져옴 (고른 것 %d, 건너뜀 %d)", pc, n, len(src), len(src) - n)
        threading.Thread(target=self._check_exists, args=([d["path"] for d in src],), daemon=True, name="fav-exists").start()
        self._update_buttons()
        self.info.setText(T("{0}개를 이 PC 목록에 넣었습니다 ([확인]을 눌러야 저장)").format(n))

    def drop_other(self):
        pc = self.pc_box.currentData()
        if not pc:
            return
        self._drop_pcs.add(pc)
        self.other.clear()
        log.info("정리 창: PC %s 목록 지우기 예약 ([확인] 때)", pc)
        self._update_buttons()
        self.info.setText(T("{0} 목록을 지웁니다 ([확인]을 눌러야 적용)").format(self._labels.get(pc) or pc))

    def _check_exists(self, paths):
        for p in sorted(paths, key=lambda x: x.startswith("\\\\")):   # 1.2.0: 네트워크(\\서버)는 맨 뒤 — 닿지 않으면 20초씩 걸려 나머지 표시가 늦어짐
            try:
                ok = os.path.exists(p)   # 0.9.114 파일 즐겨찾기도 (전엔 폴더만)
            except OSError:
                ok = False
            self.sig.exists.emit(p, ok)

    def _all_fav_items(self):
        out = []
        for i in range(self.tree.topLevelItemCount()):
            t = self.tree.topLevelItem(i)
            if t.data(0, KIND_ROLE) == "group":
                out += [t.child(k) for k in range(t.childCount())]
            else:
                out.append(t)
        return out

    def _mark_exists(self, path, ok):
        try:
            for it in self._all_fav_items() + self._other_tree_items():
                if it.data(0, PATH_ROLE) == path:
                    gray = QtGui.QBrush(QtGui.QColor("#9aa0a6"))
                    for c in (0, 1):
                        it.setForeground(c, gray if not ok else QtGui.QBrush())
                    it.setToolTip(0, T("없는 폴더: {0}").format(path) if not ok else path)
            if not ok:
                self._missing.add(path)
            self._update_buttons()
        except RuntimeError:   # 창이 이미 닫힘
            pass

    def _update_buttons(self):
        if self.pc_box.currentData():   # 1.2.0 다른 PC 보기
            sel = self.other.selectedItems()
            items = self._other_tree_items()
            self.b_take.setEnabled(bool(sel))
            self.b_take_all.setEnabled(bool(items))
            self.b_drop_pc.setEnabled(bool(items))
            miss = sum(1 for it in items if it.data(0, PATH_ROLE) in self._missing)
            pc = self.pc_box.currentData()
            self.info.setText(T("{0}의 즐겨찾기 {1}개 · 이 PC에 없는 것 {2}개").format(self._labels.get(pc) or pc, len(items), miss))
            return
        sel = self.tree.selectedItems()
        self.b_up.setEnabled(bool(sel))
        self.b_down.setEnabled(bool(sel))
        self.b_ren.setEnabled(len(sel) == 1)
        self.b_del.setEnabled(bool(sel))
        self.b_out.setEnabled(any(it.parent() is not None for it in sel))
        self.b_ungroup.setEnabled(any(it.data(0, KIND_ROLE) == "group" for it in sel))
        favs = self._all_fav_items()
        n = len(favs)
        miss = sum(1 for it in favs if it.data(0, PATH_ROLE) in self._missing)
        self.b_missing.setEnabled(bool(miss))
        g = sum(1 for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).data(0, KIND_ROLE) == "group")
        self.info.setText(T("즐겨찾기 {0}개 · 묶음 {1}개 · 없는 폴더 {2}개").format(n, g, miss))

    # ---------------------------------------------------------- 편집
    def _parent_list(self, it):
        p = it.parent()
        return (p.childCount, p.indexOfChild, p.takeChild, p.insertChild) if p else \
            (self.tree.topLevelItemCount, self.tree.indexOfTopLevelItem, self.tree.takeTopLevelItem, self.tree.insertTopLevelItem)

    def move_sel(self, step):
        sel = self.tree.selectedItems()
        if not sel:
            return
        sel.sort(key=lambda it: self._parent_list(it)[1](it), reverse=step > 0)
        for it in sel:
            count, index, take, insert = self._parent_list(it)
            i = index(it)
            j = i + step
            if 0 <= j < count():
                exp = it.isExpanded()
                take(i)
                insert(j, it)
                it.setExpanded(exp)
        self.tree.clearSelection()
        for it in sel:
            it.setSelected(True)
        self.tree.scrollToItem(sel[0])

    def rename_sel(self):
        sel = self.tree.selectedItems()
        if len(sel) == 1:
            self.tree.editItem(sel[0], 0)

    def delete_sel(self):
        sel = self.tree.selectedItems()
        for it in sel:
            try:
                p = it.parent()
                if p is not None:
                    p.removeChild(it)
                else:
                    self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
            except RuntimeError:
                pass
        log.info("정리 창: 삭제 %d개", len(sel))
        self._update_buttons()

    def _unique_group(self, base):
        names = {self.tree.topLevelItem(i).text(0) for i in range(self.tree.topLevelItemCount())
                 if self.tree.topLevelItem(i).data(0, KIND_ROLE) == "group"}
        n, k = base, 2
        while n in names:
            n, k = f"{base} {k}", k + 1
        return n

    def new_group(self):
        name, ok = QtWidgets.QInputDialog.getText(self, T("새 묶음"), T("묶음 이름:"), text=self._unique_group(T("새 묶음")))
        if not ok or not name.strip():
            return
        name = self._unique_group(name.strip())
        favs = [it for it in self.tree.selectedItems() if it.data(0, KIND_ROLE) == "fav"]
        gi = self._group_item(name)
        if favs:   # 첫 선택 자리에 묶음
            count, index, take, insert = self._parent_list(favs[0])
            pos_top = favs[0] if favs[0].parent() is None else favs[0].parent()
            at = self.tree.indexOfTopLevelItem(pos_top)
            self.tree.insertTopLevelItem(at, gi)
            for it in favs:
                (it.parent().removeChild(it) if it.parent() else self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it)))
                gi.addChild(it)
        else:
            self.tree.addTopLevelItem(gi)
        gi.setExpanded(True)
        self.tree.clearSelection()
        gi.setSelected(True)
        log.info("정리 창: 새 묶음 %s (%d개)", name, len(favs))
        self._update_buttons()

    def take_out(self):
        for it in [x for x in self.tree.selectedItems() if x.parent() is not None]:
            g = it.parent()
            g.removeChild(it)
            self.tree.insertTopLevelItem(self.tree.indexOfTopLevelItem(g) + 1, it)
            it.setSelected(True)
        self._update_buttons()

    def ungroup(self):
        for g in [x for x in self.tree.selectedItems() if x.data(0, KIND_ROLE) == "group"]:
            at = self.tree.indexOfTopLevelItem(g)
            kids = g.takeChildren()
            self.tree.takeTopLevelItem(at)
            for k, it in enumerate(kids):
                self.tree.insertTopLevelItem(at + k, it)
        self._update_buttons()

    def select_missing(self):
        self.tree.clearSelection()
        for it in self._all_fav_items():
            if it.data(0, PATH_ROLE) in self._missing:
                it.setSelected(True)
        self.tree.setFocus()

    # ---------------------------------------------------------- 적용
    def result_items(self):
        out = []
        for i in range(self.tree.topLevelItemCount()):
            t = self.tree.topLevelItem(i)
            if t.data(0, KIND_ROLE) == "group":
                g = t.text(0).strip() or T("묶음")
                for k in range(t.childCount()):
                    c = t.child(k)
                    out.append(self._out(c, g))
            else:
                out.append(self._out(t, None))
        return out

    @staticmethod
    def _out(it, g):
        d = {"name": it.text(0).strip() or os.path.basename(it.data(0, PATH_ROLE)), "path": it.data(0, PATH_ROLE)}
        if g:
            d["group"] = g
        if it.data(0, FILE_ROLE):
            d["file"] = True
        d.update(it.data(0, DECO_ROLE) or {})
        return d

    def apply(self):
        items = self.result_items()
        self.fav.replace_all(items)
        for pc in self._drop_pcs:   # 1.2.0
            self.fav.drop_pc(pc)
        self.close()


def group_icon(px):
    """묶음 아이콘: 폴더 두 장 겹침 (코드로 그림)"""
    base = shellops.icon_for("", True, px).pixmap(px, px)
    dpr = base.devicePixelRatio() or 1.0
    pm = QtGui.QPixmap(int(px * dpr), int(px * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    s = px * 0.8
    p.drawPixmap(QtCore.QRectF(px - s, 0, s, s), base, QtCore.QRectF(base.rect()))
    p.drawPixmap(QtCore.QRectF(0, px - s, s, s), base, QtCore.QRectF(base.rect()))
    p.end()
    return QtGui.QIcon(pm)
