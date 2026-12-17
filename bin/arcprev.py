# -*- coding: utf-8 -*-
"""압축 파일 미리보기 (ARCPREV_VER 1.0.0, 4Dir 0.9.186 빌드 5 — 사용자 12/17 'zip 파일은 미리보기가 없는데 가능하냐')

- 미리보기 창에서 압축 파일(archives.EXTS: zip·7z·rar·tar·cab·iso)을 고르면 안의 폴더·파일을 펼쳐 보는 목록으로 (이름 · 크기)
- 목록 읽기는 archives._index (압축을 폴더처럼 여는 것과 같은 길, 같은 기억). 풀지 않음 — 디스크에 아무것도 안 만듦
- 읽기는 뒤 스레드, 다른 파일을 고르면 그만둠(tar.exe 도 끔). 폴더 안 줄은 펼칠 때 만듦 (6만 개짜리도 바로)
- 처음엔 안이 폴더 하나뿐이면 그 안까지 펼침. 폴더 크기 = 안의 파일 합
- 파일 수·폴더 수·풀었을 때 크기는 info_cb(files, dirs, size) → 미리보기 창 아래 정보 줄
- 목록은 초점을 안 받음 → ← → 는 이전·다음 파일 그대로
로그: bin\\log\\4Dir.log [QE.arcprev]
"""
import os
import time
import logging
import threading

import archives
from folderprev import _natkey, size_text
from i18n import T
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

ARCPREV_VER = "1.0.0"
log = logging.getLogger("QE.arcprev")
BATCH = 5000          # 한 폴더에 바로 보일 줄 수 (넘으면 끝에 '…')


def can_handle(path):
    return archives.is_archive_file(path or "") and os.path.isfile(path)


def make_widget(path, parent=None, icon_for=None, info_cb=None):
    return ArcPreview(path, parent, icon_for, info_cb)


def build_tree(idx):
    """{안쪽 경로: (폴더?, 크기, …)} → ({폴더 경로: [(이름, 경로, 폴더?, 크기)]} 폴더 먼저·이름 순, 파일 수, 폴더 수, 전체 크기)"""
    sums, kids, files, dirs, total = {}, {}, 0, 0, 0
    for n, v in idx.items():
        if v[0]:
            dirs += 1
            continue
        files += 1
        sz = max(0, v[1])
        total += sz
        d = n
        while "/" in d:
            d = d.rsplit("/", 1)[0]
            sums[d] = sums.get(d, 0) + sz
    for n, v in idx.items():
        d, _, name = n.rpartition("/")
        kids.setdefault(d, []).append((name, n, v[0], sums.get(n, 0) if v[0] else max(0, v[1])))
    for k in kids.values():
        k.sort(key=lambda e: (not e[2], _natkey(e[0])))
    return kids, files, dirs, total


class _Sig(QtCore.QObject):
    done = QtCore.Signal(object)


class ArcPreview(QtWidgets.QWidget):
    def __init__(self, path, parent=None, icon_for=None, info_cb=None):
        super().__init__(parent)
        self.path, self.icon_for, self.info_cb = path, icon_for, info_cb
        self.alive = True
        self.kids = {}
        self._icons = {}
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.msg = QtWidgets.QLabel(T("읽는 중…"))
        self.msg.setAlignment(Qt.AlignCenter)
        self.msg.setWordWrap(True)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels([T("이름"), T("크기")])
        self.tree.setUniformRowHeights(True)
        self.tree.setFocusPolicy(Qt.NoFocus)
        self.tree.viewport().installEventFilter(self)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        h.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        h.setSectionsMovable(False)
        self.tree.headerItem().setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        self.tree.itemExpanded.connect(self._fill)
        self.tree.itemClicked.connect(lambda it, _c: it.setExpanded(not it.isExpanded()) if it.childCount() else None)   # 폴더 줄 아무 데나 누르면 펼침
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.hide()
        lay.addWidget(self.msg, 1)
        lay.addWidget(self.tree, 1)
        self.sig = _Sig()
        self.sig.done.connect(self._done)
        threading.Thread(target=self._work, daemon=True, name="arcprev").start()

    def _work(self):
        t0 = time.time()
        try:
            res = build_tree(archives._index(self.path, cancel=lambda: not self.alive))
        except archives.Cancelled:
            return
        except Exception as ex:   # 깨진 파일·모르는 방식
            res = ex
        if not self.alive:
            return
        log.info("압축 미리보기 %s : %s (%.0fms)", os.path.basename(self.path),
                 f"실패 {res}" if isinstance(res, Exception) else f"파일 {res[1]}개 폴더 {res[2]}개 {res[3]}바이트", (time.time() - t0) * 1000)
        try:
            self.sig.done.emit(res)
        except RuntimeError:
            pass

    def _done(self, res):
        if not self.alive:
            return
        if isinstance(res, Exception):
            self.msg.setText(T("목록을 읽지 못했습니다: {0}").format(os.path.basename(self.path)))
            return
        self.kids, files, dirs, total = res
        self.msg.hide()
        self.tree.show()
        self._add(self.tree.invisibleRootItem(), "")
        it = self.tree.invisibleRootItem()
        while it.childCount() == 1 and it.child(0).childCount():   # 폴더 하나뿐이면 그 안까지
            it = it.child(0)
            it.setExpanded(True)
        if self.info_cb:
            self.info_cb(files, dirs, total)

    def _icon(self, name, isd):
        key = "" if isd else os.path.splitext(name)[1].lower()
        if key not in self._icons:
            ic = self.icon_for(name, isd) if self.icon_for else None
            self._icons[key] = ic if isinstance(ic, QtGui.QIcon) else QtGui.QIcon(ic) if ic is not None else QtGui.QIcon()
        return self._icons[key]

    def _add(self, parent, d):
        rows = []
        all_ = self.kids.get(d, [])
        for name, full, isd, size in all_[:BATCH]:
            it = QtWidgets.QTreeWidgetItem([name, size_text(size)])
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            it.setIcon(0, self._icon(name, isd))
            it.setToolTip(0, name)
            if isd and self.kids.get(full):
                it.setData(0, Qt.UserRole, full)
                it.addChild(QtWidgets.QTreeWidgetItem())   # 펼칠 때 진짜 줄로 바꿈
            rows.append(it)
        if len(all_) > BATCH:
            rows.append(QtWidgets.QTreeWidgetItem([f"… +{len(all_) - BATCH:,}", ""]))
        parent.addChildren(rows)

    def _fill(self, it):
        d = it.data(0, Qt.UserRole)
        if d:
            it.setData(0, Qt.UserRole, None)
            it.takeChildren()
            self._add(it, d)

    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.MouseButtonPress and self.parentWidget() is not None:
            self.parentWidget().setFocus()   # 목록을 누르면 초점은 미리보기 창 → ← → 가 파일 넘기기 (setFocusProxy 는 이 화면이 사라질 때 초점이 같이 없어짐)
        return super().eventFilter(obj, ev)

    def stop(self):
        self.alive = False
