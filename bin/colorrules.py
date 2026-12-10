# -*- coding: utf-8 -*-
"""파일 색 규칙 (COLORRULES_VER 1.3.0 — 0.9.175 빌드 6 사용자 12/10 '볼드체 할건지도 옵션에 — 색 + 볼드': 규칙마다 굵게(bold) · 1.2.0 — 0.9.175 빌드 6 사용자 12/10 '저장 왼쪽에 적용 단추 — 색 바꾸고 적용해 확인한 뒤 저장으로 닫기': on_apply · 1.1.1 — 0.9.175 빌드 4 사용자 12/10 '추가 하면 이름패턴에 자동으로 커서가 안 간다': 추가 → 새 줄 이름 패턴 바로 입력 · 1.1.0 0.9.155 빌드 1 받은 메일 '10일 지난 파일은 회색': 날짜 조건 [N일 안에 바뀐 것만 / N일 넘게 지난 것만] · 1.0.0 0.9.127 빌드 5 — 사용자 11/10 토탈 커맨더 '파일 종류별 색' 참고)

- 규칙 = 이름 패턴(* ? , 여러 개는 ;) + 대상(파일/폴더/모두) + 최근 N일 안에 바뀐 것만(0 = 상관없음) + 글자색
- 위에 있는 규칙부터 보고 처음 맞는 것의 색. 맞는 게 없으면 원래 색
- 목록 그릴 때마다 불리므로 (이름, 폴더?, 수정 시각) → 색 을 기억해 둠 (규칙이 바뀌거나 1시간 지나면 비움)
설정: SETTINGS["color_rules"] = [{"on", "pat", "target", "days", "age"(new|old, 1.1.0), "color", "bold"(1.3.0)}]
로그: bin\\log\\4Dir.log [QE.colors]
"""
import time
import fnmatch
import logging

from i18n import T
from PySide6 import QtGui, QtWidgets
from PySide6.QtCore import Qt

COLORRULES_VER = "1.3.0"
AGES = (("new", "안에 바뀐 것만"), ("old", "넘게 지난 것만"))   # 1.1.0 수정한 날짜 기준
log = logging.getLogger("QE.colors")
TARGETS = (("file", "파일"), ("dir", "폴더"), ("all", "파일·폴더"))


class Rules:
    def __init__(self):
        self.rules = []     # [(패턴들, 대상, 초, 지난 것?, QColor, 굵게?)]
        self.any_bold = False   # 1.3.0 굵게 규칙이 하나라도 있나 (없으면 글꼴 묻기 건너뜀)
        self._cache = {}
        self._hour = 0

    def load(self, data):
        out = []
        for r in data or []:
            try:
                if not r.get("on", True):
                    continue
                pats = [x.strip().lower() for x in (r.get("pat") or "").split(";") if x.strip()]
                pats = [x if ("*" in x or "?" in x) else f"*{x}*" for x in pats] or ["*"]
                c = QtGui.QColor(r.get("color") or "")
                if not c.isValid():
                    continue
                out.append((pats, r.get("target") or "file", max(0, int(r.get("days") or 0)) * 86400, r.get("age") == "old", c, bool(r.get("bold"))))
            except Exception:
                log.exception("색 규칙 읽기 실패 %r", r)
        self.rules = out
        self.any_bold = any(x[5] for x in out)
        self._cache = {}
        log.info("파일 색 규칙 %d개 켬 %s", len(out), [(p[:2], t, s // 86400, "지난" if o else "안에", c.name(), "굵게" if b else "") for p, t, s, o, c, b in out])

    def color(self, name, is_dir, mtime):
        """맞는 규칙의 색 (없으면 None)"""
        st = self.style(name, is_dir, mtime)
        return st[0] if st else None

    def bold(self, name, is_dir, mtime):
        """1.3.0 맞는 규칙이 굵게인가"""
        st = self.style(name, is_dir, mtime)
        return bool(st and st[1])

    def style(self, name, is_dir, mtime):
        """맞는 규칙의 (색, 굵게?) (없으면 None)"""
        h = int(time.time() // 3600)
        if h != self._hour:
            self._hour, self._cache = h, {}
        k = (name, is_dir, mtime)
        if k in self._cache:
            return self._cache[k]
        low, now, res = name.lower(), time.time(), None
        for pats, tgt, secs, old, c, b in self.rules:
            if (tgt == "file" and is_dir) or (tgt == "dir" and not is_dir):
                continue
            if secs and not old and (not mtime or now - mtime > secs):
                continue
            if secs and old and (not mtime or now - mtime <= secs):   # 1.1.0 N일 넘게 지난 것만
                continue
            if any(fnmatch.fnmatch(low, p) for p in pats):
                res = (c, b)
                break
        if len(self._cache) > 50000:
            self._cache = {}
        self._cache[k] = res
        return res


class RulesDialog(QtWidgets.QDialog):
    """규칙 표 편집: 사용 · 이름 패턴 · 대상 · 수정한 날짜(N일 안에/넘게 지난) · 색"""

    def __init__(self, parent, data, on_apply=None):
        """on_apply(rules): 1.2.0 적용 단추 — 창은 열어 둔 채 지금 규칙을 저장·다시 그림 (없으면 단추 안 보임)"""
        super().__init__(parent)
        self.on_apply = on_apply
        self.setWindowTitle(T("파일 색 규칙"))
        self.resize(720, 380)
        lay = QtWidgets.QVBoxLayout(self)
        tip = QtWidgets.QLabel(T("이름 패턴에 맞는 파일·폴더의 글자색을 바꿉니다. 위에 있는 규칙이 먼저 적용됩니다.\n"
                                 "패턴 예:  *.max      *.psd; *.png      *_final*      (비워 두면 전부)"))
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.tbl = QtWidgets.QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels([T("사용"), T("이름 패턴"), T("적용 대상"), T("수정한 날짜"), T("색"), T("굵게")])
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        for c in (0, 2, 3, 4, 5):
            hh.setSectionResizeMode(c, QtWidgets.QHeaderView.ResizeToContents)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        lay.addWidget(self.tbl, 1)
        bl = QtWidgets.QHBoxLayout()
        for txt, fn in ((T("추가"), self.add_new), (T("지우기"), self.del_row),
                        (T("위로"), lambda: self.move_row(-1)), (T("아래로"), lambda: self.move_row(1))):
            b = QtWidgets.QPushButton(txt)
            b.clicked.connect(fn)
            bl.addWidget(b)
        bl.addStretch(1)
        lay.addLayout(bl)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.button(QtWidgets.QDialogButtonBox.Ok).setText(T("저장"))
        bb.button(QtWidgets.QDialogButtonBox.Cancel).setText(T("취소"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        if on_apply is not None:   # 1.2.0 저장 왼쪽
            self.btn_apply = QtWidgets.QPushButton(T("적용"))
            self.btn_apply.setAutoDefault(False)
            self.btn_apply.clicked.connect(self.apply_now)
            row.addWidget(self.btn_apply)
        row.addWidget(bb)
        lay.addLayout(row)
        for r in data or []:
            self.add_row(r)

    def _color_btn(self, color):
        b = QtWidgets.QPushButton()
        b.setFixedWidth(70)
        b.setProperty("color", color)

        def paint():
            b.setText(b.property("color"))
            b.setStyleSheet(f"QPushButton {{ color: {b.property('color')}; font-weight: bold; }}")

        def pick():
            c = QtWidgets.QColorDialog.getColor(QtGui.QColor(b.property("color")), self, T("색"))
            if c.isValid():
                b.setProperty("color", c.name())
                paint()
        b.clicked.connect(pick)
        paint()
        return b

    def apply_now(self):
        """적용: 창은 닫지 않고 지금 표 규칙을 저장·목록 다시 그림"""
        rules = self.result_rules()
        log.info("색 규칙 적용 (창 열어 둠) %d개", len(rules))
        self.on_apply(rules)

    def add_new(self):
        """추가 단추: 빈 줄 + 이름 패턴 칸 바로 입력 (1.1.1)"""
        self.add_row({})
        i = self.tbl.rowCount() - 1
        it = self.tbl.item(i, 1)
        self.tbl.setCurrentCell(i, 1)
        self.tbl.setFocus()
        self.tbl.editItem(it)
        log.info("색 규칙 추가 → %d번째 줄 이름 패턴 입력", i + 1)

    def add_row(self, r):
        i = self.tbl.rowCount()
        self.tbl.insertRow(i)
        self._set_row(i, r)
        self.tbl.selectRow(i)

    def _set_row(self, i, r):
        on = QtWidgets.QTableWidgetItem()
        on.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        on.setCheckState(Qt.Checked if r.get("on", True) else Qt.Unchecked)
        self.tbl.setItem(i, 0, on)
        self.tbl.setItem(i, 1, QtWidgets.QTableWidgetItem(r.get("pat", "")))
        cb = QtWidgets.QComboBox()
        for k, lbl in TARGETS:
            cb.addItem(T(lbl), k)
        cb.setCurrentIndex(max(0, [k for k, _ in TARGETS].index(r.get("target", "file")) if r.get("target", "file") in [k for k, _ in TARGETS] else 0))
        self.tbl.setCellWidget(i, 2, cb)
        cell = QtWidgets.QWidget()   # 1.1.0 [10 일][안에 바뀐 것만 ▾ / 넘게 지난 것만]
        cl = QtWidgets.QHBoxLayout(cell)
        cl.setContentsMargins(2, 0, 2, 0)
        cl.setSpacing(3)
        sp = QtWidgets.QSpinBox()
        sp.setRange(0, 3650)
        sp.setSpecialValueText(T("상관없음"))
        sp.setSuffix(" " + T("일"))
        sp.setValue(int(r.get("days") or 0))
        ag = QtWidgets.QComboBox()
        for k, lbl in AGES:
            ag.addItem(T(lbl), k)
        ag.setCurrentIndex(1 if r.get("age") == "old" else 0)
        ag.setEnabled(sp.value() > 0)
        sp.valueChanged.connect(lambda v, ag=ag: ag.setEnabled(v > 0))
        cl.addWidget(sp)
        cl.addWidget(ag)
        cell.days, cell.age = sp, ag
        self.tbl.setCellWidget(i, 3, cell)
        self.tbl.setCellWidget(i, 4, self._color_btn(r.get("color") or "#1f6fd0"))
        bd = QtWidgets.QTableWidgetItem()   # 1.3.0 굵게
        bd.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        bd.setCheckState(Qt.Checked if r.get("bold") else Qt.Unchecked)
        self.tbl.setItem(i, 5, bd)

    def row_data(self, i):
        it = self.tbl.item(i, 1)
        return {"on": self.tbl.item(i, 0).checkState() == Qt.Checked, "pat": it.text().strip() if it else "",
                "target": self.tbl.cellWidget(i, 2).currentData(), "days": self.tbl.cellWidget(i, 3).days.value(),
                "age": self.tbl.cellWidget(i, 3).age.currentData(),
                "color": self.tbl.cellWidget(i, 4).property("color"),
                "bold": self.tbl.item(i, 5).checkState() == Qt.Checked}

    def del_row(self):
        i = self.tbl.currentRow()
        if i >= 0:
            self.tbl.removeRow(i)

    def move_row(self, d):
        i = self.tbl.currentRow()
        j = i + d
        if i < 0 or not (0 <= j < self.tbl.rowCount()):
            return
        a = self.row_data(i)   # 줄을 빼서 새 자리에 다시 넣음 (칸 안 위젯을 덮어쓰면 옛 위젯 그림이 남음 — qe258 캡처)
        self.tbl.removeRow(i)
        self.tbl.insertRow(j)
        self._set_row(j, a)
        self.tbl.selectRow(j)

    def result_rules(self):
        return [self.row_data(i) for i in range(self.tbl.rowCount())]
