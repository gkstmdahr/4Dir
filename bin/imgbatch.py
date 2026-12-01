# -*- coding: utf-8 -*-
"""그림 일괄 크기·형식 바꾸기 (IMGBATCH_VER 2.0.0)

1.0.0 (0.9.109 빌드 3 — 사용자 11/6 '추가 기능 전부', 경쟁 앱 조사 '이미지 일괄 크기·형식')
2.0.0 (0.9.163 빌드 1 — 사용자 11/30 다른 변환기 캡처 3장 + '빠진거 다 넣어라'):
  회전(왼쪽·오른쪽 90°·180°·EXIF 자동) · 크기 '여백 붙이기·꽉 채우고 자르기·늘리기' · 다른 폴더에 저장(찾아보기) ·
  이름 앞에 붙일 글자 · 저장될 이름 표시 · 결과 미리 보기(파일 고르기)

- 고른 그림들(PNG·JPG·WebP·BMP·GIF 첫 장면) → 회전 → 크기 → 형식(그대로·JPG·PNG·WebP·BMP, JPG·WebP 품질)
- 크기: 그대로 / 긴 쪽 최대 N px / 비율 % / 가로×세로 안에 맞춤 / 가로×세로 여백 붙이기(색) / 가로×세로 꽉 채우고 자르기 / 가로×세로로 늘리기
- 저장: 원본 옆 새 폴더(기본 '변환됨') / 같은 폴더에 이름 뒤 글자 붙여서 / 다른 폴더. 원본은 절대 덮어쓰지 않음, 같은 이름이면 'name (1)'
- 작게만: 원본이 더 작으면 키우지 않음(기본 켬, 자르기·늘리기는 정한 크기 그대로). JPG·BMP 로 바꿀 때 투명한 곳은 흰 바탕
- Qt 그림 읽기·쓰기만 씀(QImage — 뒤 스레드에서 안전). 프로그램 실행 없음
로그: bin\\log\\4Dir.log [QE.imgbatch]
"""
import os
import time
import logging
import threading

from i18n import T
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

IMGBATCH_VER = "2.0.0"
log = logging.getLogger("QE.imgbatch")
SRC_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
FORMATS = [("same", None), ("jpg", ".jpg"), ("png", ".png"), ("webp", ".webp"), ("bmp", ".bmp")]
ROTS = {"none": 0, "left": -90, "right": 90, "180": 180, "exif": 0}
PAD = {"white": QtGui.QColor(255, 255, 255), "black": QtGui.QColor(0, 0, 0), "clear": QtGui.QColor(0, 0, 0, 0)}
BOX_MODES = ("box", "pad", "crop", "stretch")
PREVIEW = 420


def is_image(p):
    return os.path.splitext(p)[1].lower() in SRC_EXT


def new_size(w, h, mode, a, b, shrink_only):
    """mode: keep / long(a px) / pct(a %) / box(a×b 안에 맞춤) — 맞춤 크기 (여백·자르기·늘리기는 render 가 따로)"""
    if mode == "long":
        s = a / max(w, h)
    elif mode == "pct":
        s = a / 100.0
    elif mode == "box":
        s = min(a / w, b / h)
    else:
        s = 1.0
    if shrink_only and s > 1:
        s = 1.0
    return max(1, round(w * s)), max(1, round(h * s))


def _free(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def load(src, exif=False):
    """그림 읽기. exif=True 면 사진의 EXIF 방향대로 세움 (2.0.0)"""
    r = QtGui.QImageReader(src)
    r.setAutoTransform(bool(exif))
    img = r.read()
    if img.isNull():
        raise OSError(T("그림을 읽을 수 없습니다"))
    return img


def render(img, opt):
    """회전 → 크기 → (JPG·BMP 면 흰 바탕) 한 결과 QImage (2.0.0, 미리 보기와 저장이 같이 씀)"""
    s0 = (img.width(), img.height())   # 원래 크기 (회전 전)
    deg = ROTS.get(opt.get("rot", "none"), 0)
    if deg:
        img = img.transformed(QtGui.QTransform().rotate(deg), Qt.SmoothTransformation)
    w, h = img.width(), img.height()
    mode, a, b = opt["mode"], max(1, int(opt["a"])), max(1, int(opt.get("b") or 1))
    if mode == "stretch":
        img = img.scaled(a, b, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    elif mode == "crop":
        s = max(a / w, b / h)
        sw, sh = max(a, round(w * s)), max(b, round(h * s))
        img = img.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).copy((sw - a) // 2, (sh - b) // 2, a, b)
    elif mode == "pad":
        s = min(a / w, b / h)
        if opt.get("shrink") and s > 1:
            s = 1.0
        sw, sh = max(1, round(w * s)), max(1, round(h * s))
        small = img.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if (sw, sh) != (w, h) else img
        canvas = QtGui.QImage(a, b, QtGui.QImage.Format_ARGB32)
        canvas.fill(PAD.get(opt.get("pad", "white"), PAD["white"]))
        p = QtGui.QPainter(canvas)
        p.drawImage((a - sw) // 2, (b - sh) // 2, small)
        p.end()
        img = canvas
    else:
        nw, nh = new_size(w, h, mode, a, b, opt.get("shrink"))
        if (nw, nh) != (w, h):
            img = img.scaled(nw, nh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return img, s0


def out_ext(src, opt):
    ext = dict(FORMATS)[opt["fmt"]] or os.path.splitext(src)[1].lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext == ".gif":   # Qt 는 GIF 를 쓰지 못함 → PNG
        ext = ".png"
    return ext


def dst_path(src, opt):
    """저장할 경로 (같은 이름 피하기 전) — 저장될 이름 표시도 이걸 씀"""
    ext = out_ext(src, opt)
    name = opt.get("prefix", "") + os.path.splitext(os.path.basename(src))[0]
    out = opt["out"]
    if out == "folder":
        d = os.path.join(os.path.dirname(src), opt["folder"])
    elif out == "dir":   # 2.0.0 다른 폴더
        d = opt.get("dir") or os.path.dirname(src)
    else:   # "suffix" = 같은 폴더, 이름 뒤에 글자
        d = os.path.dirname(src)
        name += opt["suffix"]
    dst = os.path.join(d, name + ext)
    if os.path.normcase(os.path.abspath(dst)) == os.path.normcase(os.path.abspath(src)):
        dst = os.path.join(d, name + "_1" + ext)   # 원본은 절대 덮어쓰지 않음
    return dst


def convert_one(src, opt):
    """opt = {rot, mode, a, b, pad, shrink, fmt, quality, out: 'folder'|'suffix'|'dir', folder, suffix, dir, prefix} → (저장한 경로, 원래 크기, 새 크기)"""
    img, s0 = render(load(src, opt.get("rot") == "exif"), opt)
    ext = out_ext(src, opt)
    if ext in (".jpg", ".bmp") and img.hasAlphaChannel():
        bg = QtGui.QImage(img.size(), QtGui.QImage.Format_RGB32)
        bg.fill(Qt.white)
        p = QtGui.QPainter(bg)
        p.drawImage(0, 0, img)
        p.end()
        img = bg
    dst = dst_path(src, opt)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    dst = _free(dst)
    wr = QtGui.QImageWriter(dst, ext[1:].encode())
    if ext in (".jpg", ".webp"):
        wr.setQuality(int(opt["quality"]))
    if not wr.write(img):
        raise OSError(wr.errorString())
    return dst, s0, (img.width(), img.height())


class _Sig(QtCore.QObject):
    progress = QtCore.Signal(int, str)
    finished = QtCore.Signal(list, list, float)


def _group(title):
    g = QtWidgets.QGroupBox(title)
    return g, QtWidgets.QVBoxLayout(g)


class ImgBatchDialog(QtWidgets.QDialog):
    def __init__(self, paths, done_cb=None, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Window)
        self.paths = [p for p in paths if is_image(p) and os.path.isfile(p)]
        self.done_cb = done_cb
        self.sig = _Sig()
        self.sig.progress.connect(self._on_progress)
        self.sig.finished.connect(self._on_finished)
        self.stop = False
        self._src_cache = {}
        self.setWindowTitle(T("그림 크기·형식 바꾸기") + f" — {len(self.paths)}")
        top = QtWidgets.QHBoxLayout()
        left = QtWidgets.QVBoxLayout()

        # 회전 (2.0.0)
        g, gl = _group(T("회전"))
        self.rot = QtWidgets.QComboBox()
        for k, t in (("none", T("회전 안 함")), ("left", T("왼쪽으로 90°")), ("right", T("오른쪽으로 90°")),
                     ("180", "180°"), ("exif", T("사진 정보(EXIF)대로 자동"))):
            self.rot.addItem(t, k)
        gl.addWidget(self.rot)
        left.addWidget(g)

        # 크기
        g, gl = _group(T("크기"))
        self.mode = QtWidgets.QComboBox()
        for k, t in (("keep", T("그대로")), ("long", T("긴 쪽 최대 (px)")), ("pct", T("비율 (%)")), ("box", T("가로×세로 안에 맞춤 (px)")),
                     ("pad", T("가로×세로 여백 붙이기 (px)")), ("crop", T("가로×세로 꽉 채우고 자르기 (px)")), ("stretch", T("가로×세로로 늘리기 (px)"))):
            self.mode.addItem(t, k)
        self.mode.setCurrentIndex(1)
        gl.addWidget(self.mode)
        self.a = QtWidgets.QSpinBox()
        self.a.setRange(1, 20000)
        self.a.setValue(1920)
        self.b = QtWidgets.QSpinBox()
        self.b.setRange(1, 20000)
        self.b.setValue(1080)
        szr = QtWidgets.QHBoxLayout()
        szr.addWidget(self.a)
        self.x_lbl = QtWidgets.QLabel("×")
        szr.addWidget(self.x_lbl)
        szr.addWidget(self.b)
        szr.addStretch(1)
        gl.addLayout(szr)
        pr = QtWidgets.QHBoxLayout()
        self.pad_lbl = QtWidgets.QLabel(T("여백 색"))
        self.pad = QtWidgets.QComboBox()
        for k, t in (("white", T("흰색")), ("black", T("검은색")), ("clear", T("투명 (PNG·WebP)"))):
            self.pad.addItem(t, k)
        pr.addWidget(self.pad_lbl)
        pr.addWidget(self.pad)
        pr.addStretch(1)
        gl.addLayout(pr)
        self.shrink = QtWidgets.QCheckBox(T("원본보다 크게 키우지 않음"))
        self.shrink.setChecked(True)
        gl.addWidget(self.shrink)
        left.addWidget(g)

        # 형식
        g, gl = _group(T("형식"))
        self.fmt = QtWidgets.QComboBox()
        for k, t in (("same", T("원본 형식 그대로")), ("jpg", "JPG"), ("png", "PNG"), ("webp", "WebP"), ("bmp", "BMP")):
            self.fmt.addItem(t, k)
        self.quality = QtWidgets.QSpinBox()
        self.quality.setRange(1, 100)
        self.quality.setValue(90)
        fr = QtWidgets.QHBoxLayout()
        fr.addWidget(self.fmt)
        fr.addWidget(QtWidgets.QLabel(T("품질 (JPG·WebP)")))
        fr.addWidget(self.quality)
        gl.addLayout(fr)
        left.addWidget(g)

        # 저장
        g, gl = _group(T("저장"))
        self.out_folder = QtWidgets.QRadioButton(T("새 폴더에:"))
        self.out_folder.setChecked(True)
        self.folder = QtWidgets.QLineEdit(T("변환됨"))
        self.out_suffix = QtWidgets.QRadioButton(T("같은 폴더, 이름 뒤에:"))
        self.suffix = QtWidgets.QLineEdit("_small")
        self.out_dir = QtWidgets.QRadioButton(T("다른 폴더에:"))
        self.dir = QtWidgets.QLineEdit()
        self.dir.setPlaceholderText(T("폴더 경로"))
        self.dir.setLayoutDirection(Qt.LeftToRight)
        self.b_dir = QtWidgets.QPushButton(T("찾아보기…"))
        for rb, ed, extra in ((self.out_folder, self.folder, None), (self.out_suffix, self.suffix, None), (self.out_dir, self.dir, self.b_dir)):
            row = QtWidgets.QHBoxLayout()
            row.addWidget(rb)
            row.addWidget(ed, 1)
            if extra is not None:
                row.addWidget(extra)
            gl.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(T("이름 앞에 붙일 글자")))
        self.prefix = QtWidgets.QLineEdit()
        row.addWidget(self.prefix, 1)
        gl.addLayout(row)
        left.addWidget(g)
        left.addStretch(1)
        top.addLayout(left)

        # 미리 보기 (2.0.0)
        g, gl = _group(T("미리 보기"))
        self.pv_file = QtWidgets.QComboBox()
        for p in self.paths:
            self.pv_file.addItem(os.path.basename(p), p)
        self.pv_file.setVisible(len(self.paths) > 1)
        gl.addWidget(self.pv_file)
        self.pv = QtWidgets.QLabel()
        self.pv.setAlignment(Qt.AlignCenter)
        self.pv.setMinimumSize(PREVIEW, PREVIEW)
        self.pv.setStyleSheet("background: palette(mid);")
        gl.addWidget(self.pv, 1)
        self.pv_size = QtWidgets.QLabel()
        gl.addWidget(self.pv_size)
        gl.addWidget(QtWidgets.QLabel(T("저장될 파일 이름")))
        self.pv_name = QtWidgets.QLineEdit()
        self.pv_name.setReadOnly(True)
        self.pv_name.setLayoutDirection(Qt.LeftToRight)
        gl.addWidget(self.pv_name)
        top.addWidget(g, 1)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(top, 1)
        lay.addWidget(QtWidgets.QLabel(T("원본은 바꾸지 않습니다. 같은 이름이 있으면 '이름 (1)' 로 저장합니다.")))
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, max(1, len(self.paths)))
        self.bar.setValue(0)
        lay.addWidget(self.bar)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        bot = QtWidgets.QHBoxLayout()
        bot.addStretch(1)
        self.b_run = QtWidgets.QPushButton(T("바꾸기"))
        self.b_run.setDefault(True)
        self.b_close = QtWidgets.QPushButton(T("닫기"))
        bot.addWidget(self.b_run)
        bot.addWidget(self.b_close)
        lay.addLayout(bot)

        self._pv_timer = QtCore.QTimer(self)
        self._pv_timer.setSingleShot(True)
        self._pv_timer.setInterval(150)
        self._pv_timer.timeout.connect(self.update_preview)
        for w in (self.rot, self.mode, self.pad, self.fmt, self.pv_file):
            w.currentIndexChanged.connect(self._changed)
        for w in (self.a, self.b, self.quality):
            w.valueChanged.connect(self._changed)
        for w in (self.folder, self.suffix, self.dir, self.prefix):
            w.textChanged.connect(self._changed)
        for w in (self.shrink, self.out_folder, self.out_suffix, self.out_dir):
            w.toggled.connect(self._changed)
        self.b_dir.clicked.connect(lambda *_: self._browse())
        self.b_run.clicked.connect(self.run)
        self.b_close.clicked.connect(self.close)
        self._last_mode = self.mode.currentData()
        self._mode_ui()
        if not self.paths:
            self.info.setText(T("바꿀 수 있는 그림이 없습니다 (PNG·JPG·WebP·BMP·GIF)"))
            self.b_run.setEnabled(False)
        else:
            self.update_preview()
        log.info("그림 일괄 창 v%s 열기 %d개", IMGBATCH_VER, len(self.paths))

    def _browse(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, T("저장할 폴더 고르기"),
                                                       self.dir.text() or (os.path.dirname(self.paths[0]) if self.paths else ""))
        if d:
            self.dir.setText(os.path.normpath(d))
            self.out_dir.setChecked(True)

    def _changed(self, *_):
        self._mode_ui()
        self._pv_timer.start()

    def _mode_ui(self):
        m = self.mode.currentData()
        box = m in BOX_MODES
        self.a.setVisible(m != "keep")
        self.b.setVisible(box)
        self.x_lbl.setVisible(box)
        self.pad_lbl.setVisible(m == "pad")
        self.pad.setVisible(m == "pad")
        self.shrink.setEnabled(m not in ("crop", "stretch"))
        self.a.setSuffix(" %" if m == "pct" else " px")
        if m != self._last_mode:
            if m == "pct" and self.a.value() > 1000:
                self.a.setValue(50)
            if m != "pct" and self.a.value() <= 100:
                self.a.setValue(1920)
            self._last_mode = m
        self.quality.setEnabled(self.fmt.currentData() in ("jpg", "webp", "same"))

    def options(self):
        out = "folder" if self.out_folder.isChecked() else "dir" if self.out_dir.isChecked() else "suffix"
        return {"rot": self.rot.currentData(), "mode": self.mode.currentData(), "a": self.a.value(), "b": self.b.value(),
                "pad": self.pad.currentData(), "shrink": self.shrink.isChecked() and self.shrink.isEnabled(),
                "fmt": self.fmt.currentData(), "quality": self.quality.value(), "out": out,
                "folder": self.folder.text().strip() or T("변환됨"), "suffix": self.suffix.text() or "_1",
                "dir": os.path.normpath(self.dir.text().strip().strip('"')) if self.dir.text().strip() else "",
                "prefix": self.prefix.text()}

    def update_preview(self):
        """고른 파일 하나를 지금 설정대로 바꿔 보여 줌 (저장 안 함)"""
        src = self.pv_file.currentData()
        if not src:
            return
        opt = self.options()
        try:
            key = (src, opt["rot"] == "exif")
            if key not in self._src_cache:
                self._src_cache = {key: load(src, key[1])}
            img, (w, h) = render(self._src_cache[key], opt)
            pm = QtGui.QPixmap.fromImage(img)
            if pm.width() > PREVIEW or pm.height() > PREVIEW:
                pm = pm.scaled(PREVIEW, PREVIEW, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.pv.setPixmap(pm)
            self.pv_size.setText(f"{w}x{h}  →  {img.width()}x{img.height()}")
            if opt["out"] == "dir" and not opt["dir"]:
                self.pv_name.setText(T("다른 폴더를 고르세요"))
            else:
                self.pv_name.setText(_free(dst_path(src, opt)))
            self.b_run.setEnabled(bool(self.paths) and not (opt["out"] == "dir" and not opt["dir"]))
        except Exception as ex:
            self.pv.setText(str(ex))
            log.warning("미리 보기 실패 %s: %s", src, ex)

    def run(self):
        opt = self.options()
        if opt["out"] == "dir" and not opt["dir"]:
            self.info.setText(T("다른 폴더를 고르세요"))
            return
        self.b_run.setEnabled(False)
        self.stop = False
        log.info("그림 일괄 바꾸기 %d개 %s", len(self.paths), opt)

        def work():
            t0 = time.time()
            done, errs = [], []
            for i, p in enumerate(self.paths):
                if self.stop:
                    break
                self.sig.progress.emit(i, os.path.basename(p))
                try:
                    dst, s0, s1 = convert_one(p, opt)
                    done.append(dst)
                    log.info("  %s %dx%d → %s %dx%d", os.path.basename(p), s0[0], s0[1], dst, s1[0], s1[1])
                except Exception as ex:
                    errs.append(f"{os.path.basename(p)}: {ex}")
                    log.warning("  실패 %s: %s", p, ex)
            self.sig.finished.emit(done, errs, time.time() - t0)
        threading.Thread(target=work, daemon=True).start()

    def _on_progress(self, i, name):
        self.bar.setValue(i)
        self.info.setText(f"{i + 1}/{len(self.paths)}  {name}")

    def _on_finished(self, done, errs, sec):
        self.bar.setValue(len(self.paths))
        msg = T("{0}개 저장 ({1:.1f}초)").format(len(done), sec)
        if done:
            msg += "\n" + os.path.dirname(done[0])
        if errs:
            msg += "\n" + T("실패 {0}개").format(len(errs)) + ":\n" + "\n".join(errs[:10])
        self.info.setText(msg)
        self.b_run.setEnabled(True)
        self.update_preview()
        if self.done_cb and done:
            self.done_cb(done)

    def closeEvent(self, ev):
        self.stop = True
        self._src_cache = {}
        super().closeEvent(ev)
