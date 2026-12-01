# -*- coding: utf-8 -*-
"""PDF 프리젠터 — 멀티 디스플레이 PDF 프레젠테이션 도구.

발표자 화면: 현재/다음 슬라이드, 레이저 포인터, 펜, 형광펜, 지우개, 타이머.
청중 화면: 현재 슬라이드 전체화면 (주석·레이저 실시간 미러링).

실행:  pythonw pdf_presenter.py [열_PDF_경로]
"""

import hashlib
import html
import os
import re
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass, field

import pymupdf
from PyQt6.QtCore import (
    QEvent, QObject, QPointF, QRectF, QSettings, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QActionGroup, QBrush, QColor, QFont, QIcon, QImage, QKeySequence,
    QPainter, QPainterPath, QPalette, QPen, QPixmap, QPointingDevice,
    QRadialGradient, QGuiApplication,
)
from PyQt6.QtWidgets import (
    QApplication, QBoxLayout, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QInputDialog, QLineEdit, QPushButton, QSizePolicy, QSpinBox, QSplitter,
    QStatusBar, QTextBrowser, QToolBar, QToolButton, QVBoxLayout, QWidget,
)


def _swatch_icon(color, size=20):
    """팔레트용 색상 아이콘. 선택(On) 상태에는 흰 테두리."""
    icon = QIcon()
    for on in (False, True):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QBrush(color))
        if on:
            p.setPen(QPen(QColor(255, 255, 255, 235), 2.0))
        else:
            p.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
        p.drawRoundedRect(QRectF(1.5, 1.5, size - 3, size - 3), 5, 5)
        p.end()
        icon.addPixmap(pm, QIcon.Mode.Normal,
                       QIcon.State.On if on else QIcon.State.Off)
    return icon

TOOL_LASER = "laser"
TOOL_PEN = "pen"
TOOL_HIGHLIGHT = "highlight"
TOOL_ERASER = "eraser"

PEN_WIDTH = 0.00224       # 페이지 폭 대비 획 두께 (필압 곡선의 기준값)
HIGHLIGHT_WIDTH = 0.0264
HIGHLIGHT_ALPHA = 110     # 형광펜 불투명도 (0~255)
LASER_RADIUS = 0.011
ERASE_DISTANCE = 0.015
MOUSE_PRESSURE = 0.5      # 마우스 입력의 가상 필압

# 펜·형광펜 색상 팔레트 (단축키 1~4)
PALETTE = [
    ("빨강", QColor(230, 40, 40)),
    ("파랑", QColor(40, 80, 230)),
    ("오렌지", QColor(255, 140, 0)),
    ("초록", QColor(30, 160, 70)),
]


def pressure_factor(p):
    """필압(0~1) → 획 두께 배율. 0.5(마우스)일 때 1.0배."""
    return 0.35 + 1.3 * max(0.0, min(1.0, p))


def extract_notes(doc):
    """페이지별 발표 스크립트 추출: PDF 텍스트 주석(스티키 노트)의 내용.

    LaTeX의 pdfcomment / pdfpc 노트 등이 이 형식으로 저장된다. 화면에 보이는
    노트 아이콘은 (메모리상에서만) 숨겨 청중 화면에 나타나지 않게 한다.
    """
    notes = {}
    for i in range(doc.page_count):
        try:
            page = doc.load_page(i)
            parts = []
            for a in page.annots(types=[pymupdf.PDF_ANNOT_TEXT]) or []:
                text = (a.info.get("content") or "").strip()
                if text:
                    parts.append(text)
                if not a.flags & pymupdf.PDF_ANNOT_IS_HIDDEN:
                    a.set_flags(a.flags | pymupdf.PDF_ANNOT_IS_HIDDEN)
                    a.update()
            if parts:
                notes[i] = "\n\n".join(parts)
        except Exception:
            continue
    return notes


def notes_to_html(text, pt):
    """스크립트 → 리치 텍스트. 빈 줄로 문단 구분, 문단 첫머리의 [머리표]는 강조."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # 문장 끝 뒤에 이어지는 [머리표]는 새 문단으로 분리. E[Y|X] 같은 수식은
    # 앞에 공백이 없거나 | = 를 포함하므로 걸리지 않는다.
    text = re.sub(r"(?<=[.!?)])[ \t]+(?=\[[^\]|=]{2,80}\])", "\n\n", text)
    out = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        esc = html.escape(para).replace("\n", "<br>")
        esc = re.sub(r"^\[([^\]|=]{1,80})\]",
                     r'<span style="color:#8ab4f8; font-weight:bold;">[\1]</span>', esc)
        out.append(f'<p style="margin:0 0 {int(pt * 0.8)}px 0; line-height:145%;">{esc}</p>')
    return f'<div style="font-size:{pt}pt; color:#e6e6e8;">{"".join(out)}</div>'


def file_signature(path):
    """(수정 시각, 크기) — 파일 변경 감지용. 파일이 없으면 None."""
    try:
        s = os.stat(path)
    except OSError:
        return None
    return (s.st_mtime_ns, s.st_size)


@dataclass
class Stroke:
    tool: str
    color: QColor
    width: float
    points: list = field(default_factory=list)  # (nx, ny, pressure) 목록
    bbox: tuple = None  # 완료 시 계산: (minx, miny, maxx, maxy), 지우개 판정 가속용


class RenderCache:
    """페이지 → QPixmap 렌더 캐시.

    화면 네이티브 포맷의 QPixmap에 뷰의 DPR을 지정해 두므로, 그릴 때마다
    포맷 변환이나 스케일링이 일어나지 않는다 (필기 중 매 프레임 호출됨).
    """

    BUDGET = 384 * 1024 * 1024  # 캐시 메모리 상한 (바이트)

    def __init__(self, doc):
        self.doc = doc
        self.sizes = [(p.rect.width, p.rect.height) for p in doc]
        self._cache = OrderedDict()
        self._bytes = 0

    def render(self, index, avail_w, avail_h, dpr=1.0):
        """avail 장치 픽셀 안에 맞는 페이지 픽스맵을 반환 (비율 유지)."""
        if avail_w < 8 or avail_h < 8 or not 0 <= index < len(self.sizes):
            return None
        pw, ph = self.sizes[index]
        zoom = min(avail_w / pw, avail_h / ph)
        key = (index, round(zoom * 500), round(dpr * 100))
        pm = self._cache.get(key)
        if pm is not None:
            self._cache.move_to_end(key)
            return pm
        page = self.doc.load_page(index)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                     QImage.Format.Format_RGB888)
        pm = QPixmap.fromImage(img)  # 네이티브 포맷으로 변환되며 자체 버퍼를 가짐
        pm.setDevicePixelRatio(dpr)
        self._cache[key] = pm
        self._bytes += pm.width() * pm.height() * 4
        while self._bytes > self.BUDGET and len(self._cache) > 1:
            _, old = self._cache.popitem(last=False)
            self._bytes -= old.width() * old.height() * 4
        return pm


class State(QObject):
    """두 창이 공유하는 프레젠테이션 상태."""

    doc_changed = pyqtSignal()       # 새 문서를 엶 (페이지·필기·타이머 초기화)
    doc_reloaded = pyqtSignal()      # 같은 파일이 바뀌어 다시 불러옴 (발표 상태 유지)
    page_changed = pyqtSignal()
    annos_changed = pyqtSignal()     # 완료된 획 집합이 바뀜 (지우기/되돌리기 등) → 전체 갱신
    stroke_changed = pyqtSignal()    # 그리는 중인 획에 점 추가 → 그 주변만 부분 갱신
    stroke_committed = pyqtSignal()  # 획 완료 → 잉크 레이어에 합침
    laser_changed = pyqtSignal()
    black_changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.doc = None
        self.cache = None
        self.path = ""
        self.page = 0
        self.count = 0
        self.strokes = {}          # page_index -> [Stroke]
        self.ink_rev = 0           # 완료된 획 집합의 버전 (뷰의 잉크 레이어 캐시 키)
        self.last_committed = None
        self.notes = {}            # page_index -> 발표 스크립트 텍스트
        self.active_stroke = None  # 그리는 중인 획
        self.laser = (0.0, 0.0, False)
        self.black = False
        self.password = None
        self.file_sig = None       # 불러온 파일의 (수정 시각, 크기)
        self.digest = None         # 불러온 파일 내용의 해시
        self._pending_sig = None   # 변경이 감지되어 쓰기 완료를 기다리는 서명

    # ---- 문서 ----
    @staticmethod
    def _open(data, password):
        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.needs_pass:
            if password is None or not doc.authenticate(password):
                doc.close()
                raise ValueError("password")
        return doc

    def load(self, path, password=None):
        # 파일 전체를 메모리로 읽고 바로 닫는다. 경로로 열면 MuPDF가 핸들을 계속
        # 쥐고 있어서, 발표 중에 LaTeX 재컴파일 등으로 PDF를 교체·삭제할 수 없고
        # 덮어쓰면 열린 문서가 깨진다.
        sig = file_signature(path)  # 읽기 전 서명: 읽는 도중 바뀌면 나중에 재감지됨
        with open(path, "rb") as f:
            data = f.read()
        doc = self._open(data, password)
        self.notes = extract_notes(doc)  # 렌더 캐시 생성 전에 (아이콘 숨김 반영)
        self.doc = doc
        self.cache = RenderCache(doc)
        self.path = path
        self.password = password
        self.file_sig, self.digest, self._pending_sig = sig, hashlib.sha1(data).digest(), None
        self.count = doc.page_count
        self.page = 0
        self.strokes = {}
        self.ink_rev += 1
        self.active_stroke = None
        self.black = False
        self.doc_changed.emit()
        self.page_changed.emit()

    def check_file(self):
        """열린 PDF가 다른 프로세스에 의해 바뀌었으면 다시 불러온다 (주기적으로 호출).

        바뀐 것을 처음 본 시점에는 기다렸다가, 다음 호출에서도 서명이 그대로일
        때(쓰기가 끝났을 때)만 읽는다. 다시 불러왔으면 True.
        """
        if self.doc is None or not self.path:
            return False
        sig = file_signature(self.path)
        if sig is None or sig == self.file_sig:  # 교체·삭제 중이거나 변화 없음
            self._pending_sig = None
            return False
        if sig != self._pending_sig:
            self._pending_sig = sig
            return False
        self._pending_sig = None
        try:
            with open(self.path, "rb") as f:
                data = f.read()
        except OSError:
            return False  # 쓰는 쪽이 잠금 중 — 다음 확인 때 재시도
        # 이 버전은 결과와 상관없이 다시 시도하지 않음 (파일이 또 바뀌면 재시도)
        self.file_sig = sig
        digest = hashlib.sha1(data).digest()
        if digest == self.digest:  # 다시 컴파일했지만 내용이 같음
            return False
        if not (data.startswith(b"%PDF") and b"%%EOF" in data[-2048:]):
            return False  # 아직 쓰는 중이거나 깨진 파일
        try:
            doc = self._open(data, self.password)
        except Exception:
            return False
        if doc.page_count == 0:
            return False
        self.notes = extract_notes(doc)
        self.doc = doc
        self.cache = RenderCache(doc)
        self.digest = digest
        self.count = doc.page_count
        self.page = min(self.page, self.count - 1)
        # 필기는 페이지 번호 기준으로 유지, 사라진 페이지의 필기만 버림
        self.strokes = {i: s for i, s in self.strokes.items() if i < self.count}
        self.ink_rev += 1
        self.doc_reloaded.emit()
        return True

    # ---- 탐색 ----
    def set_page(self, index):
        if self.doc is None:
            return
        index = max(0, min(self.count - 1, index))
        if index != self.page:
            self.page = index
            self.laser = (0, 0, False)
            self.page_changed.emit()

    def next(self):
        self.set_page(self.page + 1)

    def prev(self):
        self.set_page(self.page - 1)

    # ---- 주석 ----
    def page_strokes(self, index):
        return self.strokes.get(index, [])

    def begin_stroke(self, tool, color, width, point):
        self.active_stroke = Stroke(tool, QColor(color), width, [point])
        self.stroke_changed.emit()

    def extend_stroke(self, point):
        if self.active_stroke is not None:
            self.active_stroke.points.append(point)
            self.stroke_changed.emit()

    def end_stroke(self):
        s = self.active_stroke
        self.active_stroke = None
        if s is None or not s.points:
            return
        xs = [pt[0] for pt in s.points]
        ys = [pt[1] for pt in s.points]
        s.bbox = (min(xs), min(ys), max(xs), max(ys))
        self.strokes.setdefault(self.page, []).append(s)
        self.last_committed = s
        self.ink_rev += 1
        self.stroke_committed.emit()

    def _ink_changed(self):
        self.ink_rev += 1
        self.annos_changed.emit()

    def undo_stroke(self):
        lst = self.strokes.get(self.page)
        if lst:
            lst.pop()
            self._ink_changed()

    def clear_page(self):
        if self.strokes.pop(self.page, None) is not None:
            self._ink_changed()

    def erase_at(self, nx, ny):
        lst = self.strokes.get(self.page, [])
        d = ERASE_DISTANCE
        for s in reversed(lst):
            b = s.bbox
            if b is not None and not (b[0] - d <= nx <= b[2] + d and b[1] - d <= ny <= b[3] + d):
                continue
            if _hit_stroke(s, nx, ny, d):
                lst.remove(s)
                self._ink_changed()
                return

    # ---- 레이저 / 검은 화면 ----
    def set_laser(self, nx, ny, visible):
        self.laser = (nx, ny, visible)
        self.laser_changed.emit()

    def toggle_black(self):
        self.black = not self.black
        self.black_changed.emit()


def _hit_stroke(stroke, nx, ny, dist):
    pts = stroke.points
    if len(pts) == 1:
        dx, dy = pts[0][0] - nx, pts[0][1] - ny
        return (dx * dx + dy * dy) ** 0.5 <= dist
    for a, b in zip(pts, pts[1:]):
        if _seg_dist(nx, ny, a[0], a[1], b[0], b[1]) <= dist:
            return True
    return False


def _seg_dist(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    if dx == 0 and dy == 0:
        return ((px - x1) ** 2 + (py - y1) ** 2) ** 0.5
    t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    cx, cy = x1 + t * dx, y1 + t * dy
    return ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5


class SlideView(QWidget):
    """슬라이드 한 페이지를 그리는 뷰. 발표자용(입력 가능)/청중용(표시 전용) 겸용."""

    def __init__(self, state, page_offset=0, interactive=False,
                 mirror_laser=True, respect_black=False, presenter=None):
        super().__init__()
        self.state = state
        self.page_offset = page_offset
        self.interactive = interactive
        self.mirror_laser = mirror_laser
        self.respect_black = respect_black
        self.presenter = presenter
        self._page_rect = QRectF()
        self._drawing = False
        # 필기 반응속도를 위한 레이어 캐시 (모두 페이지 픽스맵과 같은 크기·DPR)
        self._ink_pm = None       # 완료된 획 전체를 미리 그려 둔 투명 레이어
        self._ink_key = None      # (페이지, 폭, 높이, ink_rev)
        self._live_pm = None      # 그리는 중인 획: 새 구간만 증분으로 그림
        self._live_id = None
        self._live_count = 0
        self._laser_rect = QRectF()
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        if interactive:
            self.setMouseTracking(True)
        state.doc_changed.connect(self.update)
        state.doc_reloaded.connect(self.update)
        state.page_changed.connect(self.update)
        state.black_changed.connect(self.update)
        if page_offset == 0:  # 다음 슬라이드 미리보기는 잉크·레이저와 무관
            state.annos_changed.connect(self.update)
            state.stroke_changed.connect(self._on_stroke_changed)
            state.stroke_committed.connect(self._on_stroke_committed)
            if mirror_laser:
                state.laser_changed.connect(self._on_laser_changed)

    # ---------- 그리기 ----------
    def _layout_page(self):
        """현재 표시할 페이지의 (픽스맵, 화면상 위치) — 없으면 (None, None)."""
        st = self.state
        if st.doc is None:
            return None, None
        index = st.page + self.page_offset
        if index >= st.count:
            return None, None
        dpr = self.devicePixelRatioF()
        pm = st.cache.render(index, int(self.width() * dpr), int(self.height() * dpr), dpr)
        if pm is None:
            return None, None
        w, h = pm.width() / dpr, pm.height() / dpr
        # 장치 픽셀 격자에 맞춰 배치 (레이어 합성이 어긋나지 않도록)
        x = round((self.width() - w) / 2.0 * dpr) / dpr
        y = round((self.height() - h) / 2.0 * dpr) / dpr
        self._page_rect = QRectF(x, y, w, h)
        return pm, self._page_rect

    def paintEvent(self, event):
        st = self.state
        p = QPainter(self)
        p.fillRect(event.rect(), QColor(12, 12, 14))
        if st.doc is None:
            self._hint(p, "PDF 파일을 여세요  (Ctrl+O 또는 끌어다 놓기)")
            return
        if self.respect_black and st.black:
            return
        if st.page + self.page_offset >= st.count:
            self._hint(p, "마지막 슬라이드입니다")
            return
        pm, rect = self._layout_page()
        if pm is None:
            return
        origin = rect.topLeft()
        p.drawPixmap(origin, pm)
        if self.page_offset != 0:
            return
        ink = self._ink_layer(pm, st.page)
        if ink is not None:
            p.drawPixmap(origin, ink)
        s = st.active_stroke
        if s is not None:
            self._sync_live(pm)
            if s.tool == TOOL_HIGHLIGHT:
                p.setOpacity(HIGHLIGHT_ALPHA / 255.0)
            p.drawPixmap(origin, self._live_pm)
            p.setOpacity(1.0)
        if self.mirror_laser:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._draw_laser(p, rect)

    def _hint(self, p, text):
        p.setPen(QColor(150, 150, 155))
        f = QFont(self.font())
        f.setPointSizeF(max(11.0, self.height() / 30.0))
        p.setFont(f)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)

    # ----- 잉크 레이어 -----
    @staticmethod
    def _blank_layer(pm, reuse=None):
        """pm과 같은 크기·DPR의 투명 픽스맵 (가능하면 reuse를 재활용)."""
        if (reuse is None or reuse.size() != pm.size()
                or reuse.devicePixelRatio() != pm.devicePixelRatio()):
            reuse = QPixmap(pm.size())
            reuse.setDevicePixelRatio(pm.devicePixelRatio())
        reuse.fill(Qt.GlobalColor.transparent)
        return reuse

    def _ink_layer(self, pm, index):
        """완료된 획을 모두 그려 둔 레이어. 획 집합이 바뀐 경우에만 다시 그린다."""
        strokes = self.state.page_strokes(index)
        if not strokes:
            return None
        key = (index, pm.width(), pm.height(), self.state.ink_rev)
        if self._ink_key != key:
            layer = self._blank_layer(pm, self._ink_pm)
            dpr = pm.devicePixelRatio()
            w, h = pm.width() / dpr, pm.height() / dpr
            qp = QPainter(layer)
            qp.setRenderHint(QPainter.RenderHint.Antialiasing)
            for s in strokes:
                self._paint_stroke(qp, s, w, h)
            qp.end()
            self._ink_pm, self._ink_key = layer, key
        return self._ink_pm

    @staticmethod
    def _paint_stroke(qp, s, w, h, start=0, opaque=False):
        """획 s를 (w×h 논리 크기의) 레이어에 그린다.

        start: 이미 그려진 점의 수 (그 뒤 구간만 그림 — 라이브 레이어용).
        opaque: 형광펜을 불투명으로 그림. 라이브 레이어는 구간별로 나눠 그리므로
                반투명으로 그리면 이음매가 겹쳐 얼룩지기 때문에, 불투명으로 그린 뒤
                레이어를 합성할 때 투명도를 준다.
        """
        color = QColor(s.color)
        if s.tool == TOOL_HIGHLIGHT and not opaque:
            color.setAlpha(HIGHLIGHT_ALPHA)
        base = max(1.2, s.width * w)
        pts = s.points
        n = len(pts)
        if n == 1:
            if start == 0:
                qp.setPen(Qt.PenStyle.NoPen)
                qp.setBrush(QBrush(color))
                r = base * pressure_factor(pts[0][2]) / 2
                qp.drawEllipse(QPointF(pts[0][0] * w, pts[0][1] * h), r, r)
                qp.setBrush(Qt.BrushStyle.NoBrush)
            return
        pen = QPen(color, base, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        first = max(start - 1, 0)
        if s.tool == TOOL_PEN:
            # 필압 반영: 구간별로 두께를 바꿔 그림
            for i in range(first, n - 1):
                a, b = pts[i], pts[i + 1]
                pen.setWidthF(max(1.0, base * pressure_factor((a[2] + b[2]) / 2)))
                qp.setPen(pen)
                qp.drawLine(QPointF(a[0] * w, a[1] * h), QPointF(b[0] * w, b[1] * h))
        else:
            qp.setPen(pen)
            path = QPainterPath(QPointF(pts[first][0] * w, pts[first][1] * h))
            for q in pts[first + 1:]:
                path.lineTo(QPointF(q[0] * w, q[1] * h))
            qp.drawPath(path)

    def _sync_live(self, pm):
        """그리는 중인 획의 새 구간을 라이브 레이어에 반영. 바뀐 영역(페이지 기준)을 반환."""
        s = self.state.active_stroke
        if s is None:
            return None
        if (self._live_pm is None or self._live_id != id(s)
                or self._live_pm.size() != pm.size()
                or self._live_pm.devicePixelRatio() != pm.devicePixelRatio()):
            self._live_pm = self._blank_layer(pm, self._live_pm)
            self._live_id = id(s)
            self._live_count = 0
        n = len(s.points)
        if n <= self._live_count:
            return None
        dpr = pm.devicePixelRatio()
        w, h = pm.width() / dpr, pm.height() / dpr
        qp = QPainter(self._live_pm)
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_stroke(qp, s, w, h, start=self._live_count, opaque=True)
        qp.end()
        new = s.points[max(self._live_count - 1, 0):]
        self._live_count = n
        return self._points_bounds(new, s, w, h)

    @staticmethod
    def _points_bounds(points, s, w, h):
        xs = [pt[0] * w for pt in points]
        ys = [pt[1] * h for pt in points]
        pad = max(1.2, s.width * w) * pressure_factor(1.0) / 2 + 2
        return QRectF(min(xs) - pad, min(ys) - pad,
                      max(xs) - min(xs) + 2 * pad, max(ys) - min(ys) + 2 * pad)

    def _update_page_area(self, area, origin):
        self.update(area.translated(origin).toAlignedRect())

    def _on_stroke_changed(self):
        if not self.isVisible() or (self.respect_black and self.state.black):
            return
        pm, rect = self._layout_page()
        if pm is None:
            return
        area = self._sync_live(pm)
        if area is not None:
            self._update_page_area(area, rect.topLeft())

    def _on_stroke_committed(self):
        st = self.state
        s = st.last_committed
        self._live_id = None
        if not self.isVisible() or s is None:
            return
        pm, rect = self._layout_page()
        if pm is None:
            return
        dpr = pm.devicePixelRatio()
        w, h = pm.width() / dpr, pm.height() / dpr
        # 잉크 레이어가 직전 버전으로 유효하면 새 획만 덧그림 (전체 재생성 회피)
        if (self._ink_pm is not None
                and self._ink_key == (st.page, pm.width(), pm.height(), st.ink_rev - 1)):
            qp = QPainter(self._ink_pm)
            qp.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._paint_stroke(qp, s, w, h)
            qp.end()
            self._ink_key = (st.page, pm.width(), pm.height(), st.ink_rev)
        self._update_page_area(self._points_bounds(s.points, s, w, h), rect.topLeft())

    def _laser_bounds(self):
        nx, ny, visible = self.state.laser
        r = self._page_rect
        if not visible or r.isEmpty():
            return QRectF()
        rad = max(5.0, LASER_RADIUS * r.width()) + 2
        return QRectF(r.x() + nx * r.width() - rad, r.y() + ny * r.height() - rad,
                      2 * rad, 2 * rad)

    def _on_laser_changed(self):
        new = self._laser_bounds()
        dirty = self._laser_rect.united(new)
        self._laser_rect = new
        if not dirty.isEmpty():
            self.update(dirty.toAlignedRect())

    def _draw_laser(self, p, rect):
        nx, ny, visible = self.state.laser
        if not visible:
            return
        cx = rect.x() + nx * rect.width()
        cy = rect.y() + ny * rect.height()
        r = max(5.0, LASER_RADIUS * rect.width())
        g = QRadialGradient(QPointF(cx, cy), r)
        g.setColorAt(0.0, QColor(255, 70, 70, 235))
        g.setColorAt(0.55, QColor(255, 40, 40, 180))
        g.setColorAt(1.0, QColor(255, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(QPointF(cx, cy), r, r)

    # ---------- 입력 (발표자 뷰만) ----------
    def _norm(self, pos):
        r = self._page_rect
        if r.width() <= 0 or r.height() <= 0:
            return None
        nx = (pos.x() - r.x()) / r.width()
        ny = (pos.y() - r.y()) / r.height()
        return (max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny)))

    def _begin_draw(self, tool, nx, ny, pressure):
        self._drawing = True
        if tool == TOOL_PEN:
            self.state.begin_stroke(TOOL_PEN, self.presenter.pen_color, PEN_WIDTH,
                                    (nx, ny, pressure))
        else:
            self.state.begin_stroke(TOOL_HIGHLIGHT, self.presenter.highlight_color,
                                    HIGHLIGHT_WIDTH, (nx, ny, pressure))

    def mousePressEvent(self, e):
        if not self.interactive or self.state.doc is None:
            return
        pt = self._norm(e.position())
        if pt is None:
            return
        tool = self.presenter.tool
        if e.button() == Qt.MouseButton.LeftButton:
            if tool in (TOOL_PEN, TOOL_HIGHLIGHT):
                self._begin_draw(tool, pt[0], pt[1], MOUSE_PRESSURE)
            elif tool == TOOL_ERASER:
                self._drawing = True
                self.state.erase_at(*pt)
            elif tool == TOOL_LASER:
                self.presenter.go_next()
        elif e.button() == Qt.MouseButton.RightButton and tool == TOOL_LASER:
            self.presenter.go_prev()

    def mouseMoveEvent(self, e):
        if not self.interactive or self.state.doc is None:
            return
        pt = self._norm(e.position())
        if pt is None:
            return
        tool = self.presenter.tool
        if self._drawing and tool in (TOOL_PEN, TOOL_HIGHLIGHT):
            self.state.extend_stroke((pt[0], pt[1], MOUSE_PRESSURE))
        elif self._drawing and tool == TOOL_ERASER:
            self.state.erase_at(*pt)
        elif tool == TOOL_LASER:
            self.state.set_laser(pt[0], pt[1], True)

    def mouseReleaseEvent(self, e):
        if not self.interactive:
            return
        if self._drawing:
            self._drawing = False
            if self.presenter.tool in (TOOL_PEN, TOOL_HIGHLIGHT):
                self.state.end_stroke()

    def tabletEvent(self, e):
        """스타일러스 입력: 필압으로 펜 두께 조절, 펜 뒤 지우개 지원.

        펜/형광펜(또는 스타일러스 지우개)일 때만 이벤트를 소비하고,
        나머지는 무시해 Qt가 합성하는 마우스 이벤트(레이저·클릭 진행)에 맡긴다.
        """
        if not self.interactive or self.state.doc is None:
            return
        tool = self.presenter.tool
        if e.pointerType() == QPointingDevice.PointerType.Eraser:
            tool = TOOL_ERASER
        if tool not in (TOOL_PEN, TOOL_HIGHLIGHT, TOOL_ERASER):
            return
        pt = self._norm(e.position())
        if pt is None:
            return
        t = e.type()
        pressure = max(0.05, e.pressure())
        if t == QEvent.Type.TabletPress:
            if tool == TOOL_ERASER:
                self._drawing = True
                self.state.erase_at(*pt)
            else:
                self._begin_draw(tool, pt[0], pt[1], pressure)
            e.accept()
        elif t == QEvent.Type.TabletMove and self._drawing:
            if tool == TOOL_ERASER:
                self.state.erase_at(*pt)
            else:
                self.state.extend_stroke((pt[0], pt[1], pressure))
            e.accept()
        elif t == QEvent.Type.TabletRelease and self._drawing:
            self._drawing = False
            if tool in (TOOL_PEN, TOOL_HIGHLIGHT):
                self.state.end_stroke()
            e.accept()

    def leaveEvent(self, e):
        if self.interactive and self.state.laser[2]:
            self.state.set_laser(0, 0, False)

    def wheelEvent(self, e):
        if not self.interactive:
            return
        if e.angleDelta().y() < 0:
            self.presenter.go_next()
        elif e.angleDelta().y() > 0:
            self.presenter.go_prev()


class AudienceWindow(SlideView):
    """청중 화면: 현재 슬라이드 전체화면 표시.

    터치스크린·스타일러스가 달린 화면(전자교탁 등)이면 여기에 직접
    펜·형광펜·레이저 입력이 가능하고, 발표자 화면에 실시간 미러링된다.
    """

    def __init__(self, state, presenter):
        super().__init__(state, page_offset=0, interactive=True,
                         mirror_laser=True, respect_black=True, presenter=presenter)
        self.setWindowTitle("PDF 프리젠터 — 청중 화면")
        self.setCursor(Qt.CursorShape.BlankCursor)

    def keyPressEvent(self, e):
        self.presenter.handle_key(e)

    def closeEvent(self, e):
        self.presenter.on_audience_closed()
        super().closeEvent(e)


class PresenterWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.state = State()
        self.tool = TOOL_LASER
        self.pen_color = QColor(PALETTE[0][1])       # 빨강
        self.highlight_color = QColor(PALETTE[2][1])  # 오렌지
        self.settings = QSettings("kekim", "pdf-presenter")
        try:
            self.notes_pt = int(self.settings.value("notes_font_pt", 12))
        except (TypeError, ValueError):
            self.notes_pt = 12
        self._elapsed_base = 0.0     # 누적 초
        self._timer_running = False
        self._timer_started_at = 0.0
        self.audience_screen = None

        self.setWindowTitle("PDF 프리젠터")
        self.resize(1280, 760)

        self.audience = AudienceWindow(self.state, self)

        self._build_ui()
        self._build_actions()
        self.state.doc_changed.connect(self._on_doc_changed)
        self.state.page_changed.connect(self._on_page_changed)
        self.setAcceptDrops(True)

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(500)

        # 열린 PDF가 다른 프로세스(LaTeX 재컴파일, 편집기, 동기화)로 바뀌면 자동 새로고침.
        # 교체 저장(rename)과 클라우드 동기화에도 확실히 반응하도록 이벤트 대신 폴링.
        self.state.doc_reloaded.connect(self._on_doc_reloaded)
        self._watch = QTimer(self)
        self._watch.timeout.connect(self.state.check_file)
        self._watch.start(700)

        QGuiApplication.instance().screenAdded.connect(self._screens_changed)
        QGuiApplication.instance().screenRemoved.connect(self._screens_changed)

    # ---------- UI ----------
    def _build_ui(self):
        self.current_view = SlideView(self.state, 0, interactive=True,
                                      mirror_laser=True, presenter=self)
        self.next_view = SlideView(self.state, 1, interactive=False, mirror_laser=False)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 8, 8, 8)
        rl.setSpacing(6)
        # 다음 슬라이드 ↕ 스크립트 (세로 분할, 드래그로 비율 조절)
        next_box = QWidget()
        nl = QVBoxLayout(next_box)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.setSpacing(6)
        lbl = QLabel("다음 슬라이드")
        lbl.setStyleSheet("color:#aaa; font-weight:bold;")
        nl.addWidget(lbl)
        nl.addWidget(self.next_view, stretch=1)

        self.notes_box = QWidget()
        ml = QVBoxLayout(self.notes_box)
        ml.setContentsMargins(0, 4, 0, 0)
        ml.setSpacing(4)
        head = QHBoxLayout()
        nlbl = QLabel("스크립트")
        nlbl.setStyleSheet("color:#aaa; font-weight:bold;")
        head.addWidget(nlbl)
        head.addStretch(1)
        for text, delta, tip in (("A−", -1, "스크립트 글자 작게 (Ctrl+-)"),
                                 ("A+", +1, "스크립트 글자 크게 (Ctrl+=)")):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.setAutoRaise(True)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _, d=delta: self.zoom_notes(d))
            head.addWidget(b)
        ml.addLayout(head)
        self.notes_view = QTextBrowser()
        self.notes_view.setOpenLinks(False)
        # 포커스를 받지 않게 해서 방향키·Space 등 단축키를 가로채지 않도록
        self.notes_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.notes_view.setStyleSheet(
            "QTextBrowser { background:#16171a; border:1px solid #33353a;"
            " border-radius:4px; padding:6px; }")
        ml.addWidget(self.notes_view, stretch=1)
        self.notes_box.hide()  # 스크립트가 있는 PDF를 열 때만 표시

        self.side_split = QSplitter(Qt.Orientation.Vertical)
        self.side_split.addWidget(next_box)
        self.side_split.addWidget(self.notes_box)
        self.side_split.setStretchFactor(0, 2)
        self.side_split.setStretchFactor(1, 3)
        self.side_split.setChildrenCollapsible(False)
        rl.addWidget(self.side_split, stretch=1)

        clock_font = QFont("Consolas", 30, QFont.Weight.Bold)

        elapsed_box = QWidget()
        el = QVBoxLayout(elapsed_box)
        el.setContentsMargins(0, 0, 0, 0)
        el.setSpacing(4)
        cap_elapsed = QLabel("경과 시간")
        cap_elapsed.setStyleSheet("color:#888;")
        el.addWidget(cap_elapsed)
        self.elapsed_label = QLabel("00:00:00")
        self.elapsed_label.setFont(clock_font)
        self.elapsed_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.elapsed_label.setStyleSheet("color:#e8e8e8;")
        el.addWidget(self.elapsed_label)
        tb = QHBoxLayout()
        self.btn_timer = QPushButton("타이머 시작")
        self.btn_timer.clicked.connect(self.toggle_timer)
        btn_reset = QPushButton("초기화")
        btn_reset.clicked.connect(self.reset_timer)
        tb.addWidget(self.btn_timer)
        tb.addWidget(btn_reset)
        el.addLayout(tb)

        clock_box = QWidget()
        cl = QVBoxLayout(clock_box)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(4)
        cap_clock = QLabel("현재 시각")
        cap_clock.setStyleSheet("color:#888;")
        cl.addWidget(cap_clock)
        self.clock_label = QLabel("")
        self.clock_label.setFont(clock_font)
        self.clock_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clock_label.setStyleSheet("color:#e8e8e8;")
        cl.addWidget(self.clock_label)
        cl.addStretch(1)

        # 스크립트가 있으면 가로로 나란히(세로 공간 확보), 없으면 세로로 쌓음
        self.clock_row = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.clock_row.setSpacing(8)
        self.clock_row.addWidget(elapsed_box)
        self.clock_row.addWidget(clock_box)
        rl.addLayout(self.clock_row)

        self.main_split = QSplitter()
        self.main_split.addWidget(self.current_view)
        self.main_split.addWidget(right)
        self.main_split.setStretchFactor(0, 4)
        self.main_split.setStretchFactor(1, 1)
        self.main_split.setSizes([900, 320])
        self.setCentralWidget(self.main_split)

        sb = QStatusBar()
        self.setStatusBar(sb)
        self.page_label = QLabel("—")
        sb.addPermanentWidget(self.page_label)
        sb.showMessage("PDF를 열고 F5로 청중 화면을 시작하세요. "
                       "클릭=다음, 오른쪽 클릭=이전 (레이저 모드)")

    def _build_actions(self):
        tb = QToolBar("도구")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(tb)

        def act(text, slot, shortcut=None, checkable=False, tip=None):
            a = QAction(text, self)
            if shortcut:
                a.setShortcuts([QKeySequence(s) for s in shortcut]
                               if isinstance(shortcut, list) else [QKeySequence(shortcut)])
            # 청중 창이 포커스여도 단축키가 듣도록 앱 범위로
            a.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
            a.setCheckable(checkable)
            a.triggered.connect(slot)
            if tip:
                a.setToolTip(tip)
            tb.addAction(a)
            return a

        act("📂 열기(Ctrl+O)", self.open_pdf, "Ctrl+O")
        tb.addSeparator()
        act("◀ 이전", self.go_prev, tip="이전 슬라이드")
        act("다음 ▶", self.go_next, tip="다음 슬라이드")

        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, 1)
        self.page_spin.setEnabled(False)
        self.page_spin.editingFinished.connect(
            lambda: self.state.set_page(self.page_spin.value() - 1))
        tb.addWidget(self.page_spin)
        self.count_label = QLabel(" / —  ")
        tb.addWidget(self.count_label)
        tb.addSeparator()

        group = QActionGroup(self)
        group.setExclusive(True)

        def tool_act(text, tool, key):
            a = QAction(f"{text}({key})", self)
            a.setCheckable(True)
            a.setShortcut(QKeySequence(key))
            a.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
            a.setToolTip(f"{text} ({key})")
            a.triggered.connect(lambda _, t=tool: self.set_tool(t))
            group.addAction(a)
            tb.addAction(a)
            return a

        self.act_laser = tool_act("🔴 레이저", TOOL_LASER, "L")
        self.act_pen = tool_act("✏️ 펜", TOOL_PEN, "P")
        self.act_high = tool_act("🖍️ 형광펜", TOOL_HIGHLIGHT, "H")
        self.act_erase = tool_act("⌫ 지우개", TOOL_ERASER, "E")
        self.act_laser.setChecked(True)

        # 색상 팔레트 (현재 도구의 색을 바꿈; 1~4 단축키)
        color_group = QActionGroup(self)
        color_group.setExclusive(True)
        self.color_actions = []
        for i, (name, color) in enumerate(PALETTE):
            a = QAction(_swatch_icon(color), name, self)
            a.setCheckable(True)
            a.setShortcut(QKeySequence(str(i + 1)))
            a.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
            a.setToolTip(f"{name} ({i + 1})")
            a.triggered.connect(lambda _, c=color: self.choose_color(c))
            color_group.addAction(a)
            self.addAction(a)  # 툴바 밖에서도 단축키가 살도록 창에 등록
            btn = QToolButton()
            btn.setDefaultAction(a)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            btn.setAutoRaise(True)
            tb.addWidget(btn)
            self.color_actions.append((QColor(color), a))
        self._sync_swatches()

        act("전체 지움(Ctrl+Del)", self.state.clear_page, "Ctrl+Delete",
            tip="현재 페이지 주석 삭제")
        act("되돌리기(Ctrl+Z)", self.state.undo_stroke, "Ctrl+Z", tip="마지막 획 취소")
        tb.addSeparator()

        self.act_black = act("⬛ 검은 화면(B)", self.toggle_black, "B", checkable=True,
                             tip="청중 화면을 검게 (B)")
        self.act_show = act("🖥️ 청중 화면(F5)", self.toggle_audience, "F5", checkable=True,
                            tip="청중 화면 표시/숨김 (F5)")
        act("⇄ 화면 교체(F6)", self.swap_screens, "F6", tip="발표자/청중 화면 교체 (F6)")

        # 탐색 단축키 (툴바에 없는 것)
        for keys, slot in [
            (["Right", "Down", "Space", "PgDown"], self.go_next),
            (["Left", "Up", "Backspace", "PgUp"], self.go_prev),
            (["Home"], lambda: self.state.set_page(0)),
            (["End"], lambda: self.state.set_page(self.state.count - 1)),
            (["Ctrl+=", "Ctrl++"], lambda: self.zoom_notes(+1)),
            (["Ctrl+-"], lambda: self.zoom_notes(-1)),
            (["Shift+Down"], lambda: self.scroll_notes(+1)),
            (["Shift+Up"], lambda: self.scroll_notes(-1)),
        ]:
            a = QAction(self)
            a.setShortcuts([QKeySequence(k) for k in keys])
            a.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
            a.triggered.connect(slot)
            self.addAction(a)

    # ---------- 도구 ----------
    def set_tool(self, tool):
        self.tool = tool
        cur = {TOOL_LASER: Qt.CursorShape.ArrowCursor,
               TOOL_PEN: Qt.CursorShape.CrossCursor,
               TOOL_HIGHLIGHT: Qt.CursorShape.CrossCursor,
               TOOL_ERASER: Qt.CursorShape.PointingHandCursor}[tool]
        self.current_view.setCursor(cur)
        # 청중 화면: 레이저는 커서를 숨기고(빨간 점이 커서 역할) 그 외엔 동일
        self.audience.setCursor(Qt.CursorShape.BlankCursor
                                if tool == TOOL_LASER else cur)
        if tool != TOOL_LASER:
            self.state.set_laser(0, 0, False)
        self._sync_swatches()

    def choose_color(self, color):
        """팔레트 클릭: 현재 도구(펜/형광펜)의 색을 바꿈. 다른 도구면 펜으로 전환."""
        if self.tool == TOOL_HIGHLIGHT:
            self.highlight_color = QColor(color)
        else:
            self.pen_color = QColor(color)
            if self.tool not in (TOOL_PEN, TOOL_HIGHLIGHT):
                self.act_pen.setChecked(True)
                self.set_tool(TOOL_PEN)
        self._sync_swatches()

    def _sync_swatches(self):
        """현재 도구의 색과 일치하는 팔레트 버튼을 체크 상태로."""
        current = (self.highlight_color if self.tool == TOOL_HIGHLIGHT
                   else self.pen_color)
        for color, action in self.color_actions:
            action.setChecked(color.rgb() == current.rgb())

    # ---------- 스크립트 ----------
    def _update_notes(self):
        """현재 페이지의 스크립트를 패널에 표시 (발표자 화면 전용)."""
        text = self.state.notes.get(self.state.page, "")
        if text:
            self.notes_view.setHtml(notes_to_html(text, self.notes_pt))
        else:
            self.notes_view.setHtml(
                f'<div style="font-size:{self.notes_pt}pt; color:#777;">'
                "(이 슬라이드에는 스크립트가 없습니다)</div>")
        self.notes_view.verticalScrollBar().setValue(0)

    def zoom_notes(self, delta):
        self.notes_pt = max(8, min(40, self.notes_pt + delta))
        self.settings.setValue("notes_font_pt", self.notes_pt)
        bar = self.notes_view.verticalScrollBar()
        pos = bar.value()
        self._update_notes()
        bar.setValue(pos)

    def scroll_notes(self, direction):
        bar = self.notes_view.verticalScrollBar()
        bar.setValue(bar.value() + direction * int(self.notes_view.viewport().height() * 0.6))

    # ---------- 탐색 ----------
    def go_next(self):
        if self.state.doc is not None and not self._timer_running \
                and self._elapsed_base == 0:
            self.toggle_timer()  # 첫 진행 시 타이머 자동 시작
        self.state.next()

    def go_prev(self):
        self.state.prev()

    def toggle_black(self):
        self.state.toggle_black()
        self.act_black.setChecked(self.state.black)

    def handle_key(self, e):
        """청중 창에서 눌린 키 처리 (프레젠테이션 리모컨 지원)."""
        k = e.key()
        if k in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Space,
                 Qt.Key.Key_PageDown):
            self.go_next()
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_Backspace,
                   Qt.Key.Key_PageUp):
            self.go_prev()
        elif k == Qt.Key.Key_B:
            self.toggle_black()
        elif k == Qt.Key.Key_Escape:
            self.hide_audience()
        elif k == Qt.Key.Key_Home:
            self.state.set_page(0)
        elif k == Qt.Key.Key_End:
            self.state.set_page(self.state.count - 1)

    # ---------- 파일 ----------
    def open_pdf(self):
        last = self.settings.value("last_dir", "")
        path, _ = QFileDialog.getOpenFileName(self, "PDF 열기", last, "PDF 파일 (*.pdf)")
        if path:
            self.load_pdf(path)

    def load_pdf(self, path):
        try:
            try:
                self.state.load(path)
            except ValueError:
                pw, ok = QInputDialog.getText(self, "암호 필요", "PDF 암호:",
                                              QLineEdit.EchoMode.Password)
                if not ok:
                    return
                self.state.load(path, pw)
        except ValueError:
            QMessageBox.warning(self, "PDF 프리젠터", "암호가 올바르지 않습니다.")
            return
        except Exception as ex:
            QMessageBox.warning(self, "PDF 프리젠터", f"PDF를 열 수 없습니다:\n{ex}")
            return
        self.settings.setValue("last_dir", os.path.dirname(path))

    def dragEnterEvent(self, e):
        urls = e.mimeData().urls()
        if urls and urls[0].toLocalFile().lower().endswith(".pdf"):
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.load_pdf(e.mimeData().urls()[0].toLocalFile())

    def _apply_notes_layout(self):
        """스크립트 유무에 따라 패널을 보이거나 숨기고 오른쪽 열을 재배치."""
        has_notes = bool(self.state.notes)
        self.notes_box.setVisible(has_notes)
        self.clock_row.setDirection(QBoxLayout.Direction.LeftToRight if has_notes
                                    else QBoxLayout.Direction.TopToBottom)
        if has_notes:
            self.main_split.setSizes([640, 360])
            self.side_split.setSizes([330, 670])
        else:
            self.main_split.setSizes([740, 260])

    def _on_doc_changed(self):
        st = self.state
        self.setWindowTitle(f"PDF 프리젠터 — {os.path.basename(st.path)}")
        self.page_spin.setEnabled(True)
        self.page_spin.setRange(1, st.count)
        self.count_label.setText(f" / {st.count}  ")
        self.act_black.setChecked(False)
        self.reset_timer()
        self._apply_notes_layout()
        if st.notes:
            self.statusBar().showMessage(
                f"스크립트 {len(st.notes)}개 페이지 로드됨 · 글자 크기 Ctrl+= / Ctrl+- · "
                "스크롤 Shift+↓ / Shift+↑")
        # 화면이 2개 이상이면 청중 화면 자동 시작
        if len(QGuiApplication.screens()) > 1 and not self.audience.isVisible():
            self.show_audience()

    def _on_doc_reloaded(self):
        """파일이 바뀌어 다시 불러옴: 페이지·타이머·검은 화면·패널 크기는 그대로."""
        st = self.state
        self.page_spin.setRange(1, st.count)
        self.count_label.setText(f" / {st.count}  ")
        if bool(st.notes) == self.notes_box.isHidden():  # 스크립트 유무가 바뀐 경우만
            self._apply_notes_layout()
        bar = self.notes_view.verticalScrollBar()
        pos = bar.value()
        self._on_page_changed()
        bar.setValue(pos)
        self.statusBar().showMessage(
            time.strftime("PDF 파일이 바뀌어 다시 불러왔습니다 (%H:%M:%S)"), 10000)

    def _on_page_changed(self):
        st = self.state
        self.page_spin.blockSignals(True)
        self.page_spin.setValue(st.page + 1)
        self.page_spin.blockSignals(False)
        self.page_label.setText(f"{st.page + 1} / {st.count}")
        self._update_notes()
        # 다음 페이지 미리 렌더 (청중 화면 크기)
        if st.page + 1 < st.count and self.audience.isVisible():
            aud = self.audience
            dpr = aud.devicePixelRatioF()
            QTimer.singleShot(60, lambda: st.cache.render(
                st.page + 1, int(aud.width() * dpr), int(aud.height() * dpr), dpr)
                if st.doc is not None else None)

    # ---------- 청중 화면 / 디스플레이 ----------
    def _pick_audience_screen(self):
        screens = QGuiApplication.screens()
        mine = self.screen()
        for s in screens:
            if s is not mine:
                return s
        return screens[0]

    def show_audience(self):
        scr = self.audience_screen
        if scr is None or scr not in QGuiApplication.screens():
            scr = self._pick_audience_screen()
            self.audience_screen = scr
        self.audience.setScreen(scr)
        self.audience.setGeometry(scr.geometry())
        self.audience.showFullScreen()
        self.act_show.setChecked(True)
        self.activateWindow()  # 키 입력은 발표자 창이 계속 받도록

    def hide_audience(self):
        self.audience.hide()
        self.act_show.setChecked(False)

    def toggle_audience(self):
        if self.audience.isVisible():
            self.hide_audience()
        else:
            self.show_audience()

    def on_audience_closed(self):
        self.act_show.setChecked(False)

    def swap_screens(self):
        """발표자 창과 청중 창의 디스플레이를 서로 교체."""
        screens = QGuiApplication.screens()
        if len(screens) < 2:
            return
        p_scr = self.screen()
        a_scr = self.audience_screen or self._pick_audience_screen()
        # 발표자 → 청중 화면이 있던 자리
        geo = a_scr.availableGeometry()
        was_max = self.isMaximized()
        self.showNormal()
        self.setGeometry(geo.adjusted(60, 40, -60, -40))
        if was_max:
            self.showMaximized()
        # 청중 → 발표자가 있던 자리
        self.audience_screen = p_scr
        if self.audience.isVisible():
            self.show_audience()

    def _screens_changed(self, *args):
        screens = QGuiApplication.screens()
        if self.audience_screen not in screens:
            self.audience_screen = None
        if self.audience.isVisible():
            if len(screens) > 1:
                self.show_audience()
            else:
                self.hide_audience()

    # ---------- 타이머 ----------
    def toggle_timer(self):
        now = time.monotonic()
        if self._timer_running:
            self._elapsed_base += now - self._timer_started_at
            self._timer_running = False
            self.btn_timer.setText("타이머 시작")
        else:
            self._timer_started_at = now
            self._timer_running = True
            self.btn_timer.setText("일시정지")

    def reset_timer(self):
        self._elapsed_base = 0.0
        self._timer_started_at = time.monotonic()
        if not self._timer_running:
            self.btn_timer.setText("타이머 시작")
        self._tick()

    def _tick(self):
        secs = self._elapsed_base
        if self._timer_running:
            secs += time.monotonic() - self._timer_started_at
        secs = int(secs)
        self.elapsed_label.setText(f"{secs // 3600:02d}:{secs % 3600 // 60:02d}:{secs % 60:02d}")
        self.clock_label.setText(time.strftime("%H:%M:%S"))

    def closeEvent(self, e):
        self.audience.close()
        super().closeEvent(e)


def apply_dark_theme(app):
    app.setStyle("Fusion")
    pal = QPalette()
    base = QColor(30, 31, 34)
    text = QColor(228, 228, 230)
    pal.setColor(QPalette.ColorRole.Window, base)
    pal.setColor(QPalette.ColorRole.WindowText, text)
    pal.setColor(QPalette.ColorRole.Base, QColor(22, 23, 25))
    pal.setColor(QPalette.ColorRole.AlternateBase, base)
    pal.setColor(QPalette.ColorRole.Text, text)
    pal.setColor(QPalette.ColorRole.Button, QColor(45, 46, 50))
    pal.setColor(QPalette.ColorRole.ButtonText, text)
    pal.setColor(QPalette.ColorRole.Highlight, QColor(42, 110, 200))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(50, 50, 55))
    pal.setColor(QPalette.ColorRole.ToolTipText, text)
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(140, 140, 145))
    disabled = QColor(120, 120, 125)
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, disabled)
    app.setPalette(pal)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("PDF 프리젠터")
    apply_dark_theme(app)
    win = PresenterWindow()
    win.showMaximized()
    if len(sys.argv) > 1:
        win.load_pdf(sys.argv[1])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
