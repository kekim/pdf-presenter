# -*- coding: utf-8 -*-
"""PDF 프리젠터 — 멀티 디스플레이 PDF 프레젠테이션 도구.

발표자 화면: 현재/다음 슬라이드, 레이저 포인터, 펜, 형광펜, 지우개, 타이머.
청중 화면: 현재 슬라이드 전체화면 (주석·레이저 실시간 미러링).

실행:  pythonw pdf_presenter.py [열_PDF_경로]
"""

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
    QApplication, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QInputDialog, QLineEdit, QPushButton, QSizePolicy, QSpinBox, QSplitter,
    QStatusBar, QToolBar, QToolButton, QVBoxLayout, QWidget,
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


@dataclass
class Stroke:
    tool: str
    color: QColor
    width: float
    points: list = field(default_factory=list)  # (nx, ny, pressure) 목록


class RenderCache:
    """페이지 → QImage 렌더 캐시 (줌 단계별)."""

    def __init__(self, doc):
        self.doc = doc
        self._cache = OrderedDict()
        self._limit = 24

    def render(self, index, avail_w, avail_h):
        """avail 픽셀 안에 맞는 페이지 이미지를 반환 (비율 유지)."""
        if avail_w < 8 or avail_h < 8:
            return None
        page = self.doc.load_page(index)
        rect = page.rect
        zoom = min(avail_w / rect.width, avail_h / rect.height)
        key = (index, round(zoom * 500))
        img = self._cache.get(key)
        if img is not None:
            self._cache.move_to_end(key)
            return img
        mat = pymupdf.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride,
                     QImage.Format.Format_RGB888).copy()
        self._cache[key] = img
        while len(self._cache) > self._limit:
            self._cache.popitem(last=False)
        return img


class State(QObject):
    """두 창이 공유하는 프레젠테이션 상태."""

    doc_changed = pyqtSignal()
    page_changed = pyqtSignal()
    annos_changed = pyqtSignal()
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
        self.active_stroke = None  # 그리는 중인 획
        self.laser = (0.0, 0.0, False)
        self.black = False

    # ---- 문서 ----
    def load(self, path, password=None):
        doc = pymupdf.open(path)
        if doc.needs_pass:
            if password is None or not doc.authenticate(password):
                doc.close()
                raise ValueError("password")
        self.doc = doc
        self.cache = RenderCache(doc)
        self.path = path
        self.count = doc.page_count
        self.page = 0
        self.strokes = {}
        self.active_stroke = None
        self.black = False
        self.doc_changed.emit()
        self.page_changed.emit()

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
        self.annos_changed.emit()

    def extend_stroke(self, point):
        if self.active_stroke is not None:
            self.active_stroke.points.append(point)
            self.annos_changed.emit()

    def end_stroke(self):
        s = self.active_stroke
        self.active_stroke = None
        if s is not None and s.points:
            self.strokes.setdefault(self.page, []).append(s)
        self.annos_changed.emit()

    def undo_stroke(self):
        lst = self.strokes.get(self.page)
        if lst:
            lst.pop()
            self.annos_changed.emit()

    def clear_page(self):
        if self.strokes.pop(self.page, None) is not None:
            self.annos_changed.emit()

    def erase_at(self, nx, ny):
        lst = self.strokes.get(self.page, [])
        for s in reversed(lst):
            if _hit_stroke(s, nx, ny, ERASE_DISTANCE):
                lst.remove(s)
                self.annos_changed.emit()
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
        self.setAutoFillBackground(False)
        if interactive:
            self.setMouseTracking(True)
        state.doc_changed.connect(self.update)
        state.page_changed.connect(self.update)
        state.annos_changed.connect(self.update)
        state.black_changed.connect(self.update)
        if mirror_laser:
            state.laser_changed.connect(self.update)

    # ---------- 그리기 ----------
    def paintEvent(self, event):
        st = self.state
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(12, 12, 14))
        if st.doc is None:
            self._hint(p, "PDF 파일을 여세요  (Ctrl+O 또는 끌어다 놓기)")
            return
        if self.respect_black and st.black:
            return
        index = st.page + self.page_offset
        if index >= st.count:
            self._hint(p, "마지막 슬라이드입니다")
            return
        dpr = self.devicePixelRatioF()
        img = st.cache.render(index, int(self.width() * dpr), int(self.height() * dpr))
        if img is None:
            return
        w, h = img.width() / dpr, img.height() / dpr
        x, y = (self.width() - w) / 2.0, (self.height() - h) / 2.0
        rect = QRectF(x, y, w, h)
        self._page_rect = rect
        p.drawImage(rect, img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.page_offset == 0:
            self._draw_strokes(p, rect, index)
            if self.mirror_laser:
                self._draw_laser(p, rect)

    def _hint(self, p, text):
        p.setPen(QColor(150, 150, 155))
        f = QFont(self.font())
        f.setPointSizeF(max(11.0, self.height() / 30.0))
        p.setFont(f)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)

    def _draw_strokes(self, p, rect, index):
        strokes = list(self.state.page_strokes(index))
        if self.state.active_stroke is not None:
            strokes.append(self.state.active_stroke)
        for s in strokes:
            color = QColor(s.color)
            if s.tool == TOOL_HIGHLIGHT:
                color.setAlpha(110)
            base = max(1.2, s.width * rect.width())
            pen = QPen(color, base, Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            pts = [QPointF(rect.x() + pt[0] * rect.width(),
                           rect.y() + pt[1] * rect.height()) for pt in s.points]
            if len(pts) == 1:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(color))
                r = base * pressure_factor(s.points[0][2]) / 2
                p.drawEllipse(pts[0], r, r)
                p.setBrush(Qt.BrushStyle.NoBrush)
            elif s.tool == TOOL_PEN:
                # 필압 반영: 구간별로 두께를 바꿔 그림
                for i in range(len(pts) - 1):
                    pr = (s.points[i][2] + s.points[i + 1][2]) / 2
                    pen.setWidthF(max(1.0, base * pressure_factor(pr)))
                    p.setPen(pen)
                    p.drawLine(pts[i], pts[i + 1])
            else:
                p.setPen(pen)
                path = QPainterPath(pts[0])
                for q in pts[1:]:
                    path.lineTo(q)
                p.drawPath(path)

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
        lbl = QLabel("다음 슬라이드")
        lbl.setStyleSheet("color:#aaa; font-weight:bold;")
        rl.addWidget(lbl)
        rl.addWidget(self.next_view, stretch=3)

        clock_font = QFont("Consolas", 30, QFont.Weight.Bold)

        cap_elapsed = QLabel("경과 시간")
        cap_elapsed.setStyleSheet("color:#888;")
        rl.addWidget(cap_elapsed)
        self.elapsed_label = QLabel("00:00:00")
        self.elapsed_label.setFont(clock_font)
        self.elapsed_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.elapsed_label.setStyleSheet("color:#e8e8e8;")
        rl.addWidget(self.elapsed_label)

        tb = QHBoxLayout()
        self.btn_timer = QPushButton("타이머 시작")
        self.btn_timer.clicked.connect(self.toggle_timer)
        btn_reset = QPushButton("초기화")
        btn_reset.clicked.connect(self.reset_timer)
        tb.addWidget(self.btn_timer)
        tb.addWidget(btn_reset)
        rl.addLayout(tb)

        cap_clock = QLabel("현재 시각")
        cap_clock.setStyleSheet("color:#888;")
        rl.addWidget(cap_clock)
        self.clock_label = QLabel("")
        self.clock_label.setFont(clock_font)
        self.clock_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clock_label.setStyleSheet("color:#e8e8e8;")
        rl.addWidget(self.clock_label)
        rl.addStretch(1)

        split = QSplitter()
        split.addWidget(self.current_view)
        split.addWidget(right)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        split.setSizes([900, 320])
        self.setCentralWidget(split)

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
        import os
        self.settings.setValue("last_dir", os.path.dirname(path))

    def dragEnterEvent(self, e):
        urls = e.mimeData().urls()
        if urls and urls[0].toLocalFile().lower().endswith(".pdf"):
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.load_pdf(e.mimeData().urls()[0].toLocalFile())

    def _on_doc_changed(self):
        import os
        st = self.state
        self.setWindowTitle(f"PDF 프리젠터 — {os.path.basename(st.path)}")
        self.page_spin.setEnabled(True)
        self.page_spin.setRange(1, st.count)
        self.count_label.setText(f" / {st.count}  ")
        self.act_black.setChecked(False)
        self.reset_timer()
        # 화면이 2개 이상이면 청중 화면 자동 시작
        if len(QGuiApplication.screens()) > 1 and not self.audience.isVisible():
            self.show_audience()

    def _on_page_changed(self):
        st = self.state
        self.page_spin.blockSignals(True)
        self.page_spin.setValue(st.page + 1)
        self.page_spin.blockSignals(False)
        self.page_label.setText(f"{st.page + 1} / {st.count}")
        # 다음 페이지 미리 렌더 (청중 화면 크기)
        if st.page + 1 < st.count and self.audience.isVisible():
            aud = self.audience
            dpr = aud.devicePixelRatioF()
            QTimer.singleShot(60, lambda: st.cache.render(
                st.page + 1, int(aud.width() * dpr), int(aud.height() * dpr))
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
