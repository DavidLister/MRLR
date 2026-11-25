#!/usr/bin/env python3
"""Interactive recipe-graph viewer (PySide6 + pyqtgraph).

Left: the recipe graph as a vertical node/edge chain. Right: setpoint
trajectories over time with a channel checklist. The two views are coupled:
clicking an edge (step) highlights its time span in the plot; clicking a node
marks its instant; clicking the plot selects the step under the cursor.

    python3 viewer.py <IPBUILDER.CFG> <recipe.rcp> [datalog.csv]
                      [--screenshot out.png] [--select-step N]

This module is the imperative shell (Qt widgets are inherently stateful).
Pure view-model helpers are grouped at the top; everything below the
"shell" marker holds Qt state and delegates decisions to the pure part.
"""

from __future__ import annotations

import argparse
import colorsys
import json
import os
import sys

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QGraphicsScene,
                               QGraphicsView, QListWidget, QListWidgetItem,
                               QMainWindow, QSplitter, QVBoxLayout, QLabel,
                               QWidget)

from model import RAMP_LINEAR, RecipeGraph, Timeline
from project import align_rows, expect, sample_analog, smi_to_graph
from smi import (SMI_TICK_S, impure_read_cfg, impure_read_datalog,
                 impure_read_rcp)

# --------------------------------------------------------------------------- #
# Pure view-model helpers
# --------------------------------------------------------------------------- #

# Device kinds checked by default when they vary: temperature, pressure and
# rotation set the growth regime; flows are many, so they start unchecked.
PREFERRED_KINDS = ("TEMP", "PC", "PRESS", "Press", "ROT")


def varying_channels(timeline: Timeline) -> tuple[int, ...]:
    """Indices into timeline.analog whose value changes during the run."""
    return tuple(i for i, tr in enumerate(timeline.analog)
                 if max(tr.values) != min(tr.values))


def default_checked(timeline: Timeline) -> tuple[int, ...]:
    varying = set(varying_channels(timeline))
    return tuple(i for i, tr in enumerate(timeline.analog)
                 if i in varying and tr.channel.kind in PREFERRED_KINDS)


def label_color(label: str) -> tuple[int, int, int]:
    """Deterministic pastel per nominal-step label."""
    h = (hash(label) % 360) / 360.0
    r, g, b = colorsys.hsv_to_rgb(h, 0.35, 0.95)
    return int(r * 255), int(g * 255), int(b * 255)


def channel_color(k: int, n: int) -> tuple[int, int, int]:
    """Distinct saturated colors for plot traces."""
    r, g, b = colorsys.hsv_to_rgb((k * 0.61803) % 1.0, 0.85, 0.9)
    return int(r * 255), int(g * 255), int(b * 255)


def edge_summary(graph: RecipeGraph, k: int) -> str:
    """Short description of what edge k does: ramps / jumps / state changes."""
    e = graph.edges[k]
    a, b = graph.nodes[e.from_node], graph.nodes[e.to_node]
    ramps = jumps = switches = 0
    for i, ch in enumerate(graph.channels):
        if ch.is_analog and a.analog[i] != b.analog[i]:
            if e.ramps[i] == RAMP_LINEAR:
                ramps += 1
            else:
                jumps += 1
        if ch.states and a.state[i] != b.state[i]:
            switches += 1
    parts = []
    if ramps:
        parts.append("%d ramp" % ramps)
    if jumps:
        parts.append("%d jump" % jumps)
    if switches:
        parts.append("%d valve" % switches)
    return " · ".join(parts) if parts else "hold"


def normalized(values: tuple[float, ...]) -> tuple[float, ...]:
    """Scale to [0, 1]; flat traces map to 0."""
    lo, hi = min(values), max(values)
    if hi == lo:
        return tuple(0.0 for _ in values)
    return tuple((v - lo) / (hi - lo) for v in values)


def scaled_like(values: tuple[float, ...],
                ref: tuple[float, ...]) -> tuple[float, ...]:
    """Scale with the reference trace's [min, max] -> [0, 1].

    Overlays (real setpoint/readback) must share the expected trace's scale,
    otherwise lag and overshoot are normalized away.
    """
    lo, hi = min(ref), max(ref)
    if hi == lo:
        return normalized(values)
    return tuple((v - lo) / (hi - lo) for v in values)


def overlay_series(datalog, timeline: Timeline, cmap: dict) -> dict:
    """channel id -> {"ao"/"ai": (times, values)} from a mapped real log.

    Uses align_rows (Layer + within-step row index) for the time base; values
    are engineering units (scale 1.0 for this tool's command echoes).
    """
    kept, times = align_rows(datalog.layer, timeline, SMI_TICK_S)
    out: dict[str, dict] = {}
    for section, columns in (("ao", datalog.analog_out),
                             ("ai", datalog.analog_in)):
        for col_name, entry in cmap.get(section, {}).items():
            col = int(col_name[2:]) - 1
            values = tuple(columns[r][col] for r in kept)
            # Mirror pairs are recorded as "A,B": one signal, two channels.
            for chan_id in entry["channel"].split(","):
                out.setdefault(chan_id, {})[section] = (times, values)
    return out


def step_at_time(timeline: Timeline, t: float) -> int | None:
    for s in timeline.spans:
        if s.t0 <= t < s.t1:
            return s.edge_index
    return None


def fmt_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return "%d:%02d" % (m, s) if m else "%ds" % s


# --------------------------------------------------------------------------- #
# Imperative shell: Qt widgets
# --------------------------------------------------------------------------- #

NODE_R = 7          # node dot radius, px
EDGE_H = 46         # edge box height, px
EDGE_W = 190        # edge box width, px
X0, Y0 = 60, 14     # chain origin in scene coords


class GraphPane(QGraphicsView):
    """Vertical chain: node dots joined by edge boxes (one per step)."""

    def __init__(self, graph: RecipeGraph, timeline: Timeline, on_select):
        super().__init__()
        self._on_select = on_select
        self._edge_items = {}
        self._node_items = {}
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setScene(self._build_scene(graph, timeline))

    def _build_scene(self, graph: RecipeGraph, timeline: Timeline):
        scene = QGraphicsScene()
        span_label = {s.edge_index: s.label for s in timeline.spans}
        y = Y0
        for k in range(len(graph.nodes)):
            node = graph.nodes[k]
            dot = scene.addEllipse(X0 - NODE_R, y - NODE_R,
                                   2 * NODE_R, 2 * NODE_R,
                                   QPen(QColor(60, 60, 60)),
                                   QBrush(QColor(230, 230, 230)))
            dot.setData(0, ("node", k))
            self._node_items[k] = dot
            txt = scene.addText(node.id)
            txt.setPos(X0 - 55, y - 11)
            if node.labels:
                lab = scene.addText("▶ " + node.labels[0])
                lab.setDefaultTextColor(QColor(20, 20, 20))
                f = lab.font()
                f.setBold(True)
                lab.setFont(f)
                lab.setPos(X0 + EDGE_W + 16, y - 11)

            if k < len(graph.edges):
                e = graph.edges[k]
                color = QColor(*label_color(span_label.get(k, "")))
                box = scene.addRect(X0 + 16, y + 4, EDGE_W, EDGE_H,
                                    QPen(QColor(120, 120, 120)), QBrush(color))
                box.setData(0, ("edge", k))
                self._edge_items[k] = box
                line1 = "step %d · %s" % (k + 1, fmt_duration(e.duration_s))
                line2 = edge_summary(graph, k)
                t1 = scene.addText(line1)
                t1.setPos(X0 + 20, y + 4)
                t2 = scene.addText(line2)
                t2.setDefaultTextColor(QColor(70, 70, 70))
                t2.setPos(X0 + 20, y + 22)
                scene.addLine(X0, y + NODE_R, X0, y + EDGE_H + 12 - NODE_R,
                              QPen(QColor(60, 60, 60), 2))
                y += EDGE_H + 12
        return scene

    def mousePressEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        while item is not None and item.data(0) is None:
            item = item.parentItem()
        if item is not None:
            kind, k = item.data(0)
            self._on_select(kind, k)
        super().mousePressEvent(event)

    def highlight_edge(self, k: int | None):
        for i, box in self._edge_items.items():
            pen = (QPen(QColor(200, 30, 30), 3) if i == k
                   else QPen(QColor(120, 120, 120)))
            box.setPen(pen)
        if k is not None and k in self._edge_items:
            self.ensureVisible(self._edge_items[k])


class Viewer(QMainWindow):
    def __init__(self, graph: RecipeGraph, timeline: Timeline,
                 overlays: dict | None = None):
        super().__init__()
        self._graph = graph
        self._timeline = timeline
        self._overlays = overlays or {}
        self._curves = {}
        self._overlay_items = {}
        self.setWindowTitle("MRLR recipe graph — %s" % graph.name)

        self._graph_pane = GraphPane(graph, timeline, self._on_graph_select)
        self._graph_pane.setMinimumWidth(330)

        self._plot = pg.PlotWidget()
        self._plot.setBackground("w")
        self._plot.setLabel("bottom", "time", units="s")
        self._plot.addLegend(offset=(10, 10))
        self._plot.showGrid(x=True, y=True, alpha=0.2)

        for s in timeline.spans:
            line = pg.InfiniteLine(pos=s.t0, angle=90,
                                   pen=pg.mkPen((150, 150, 150, 90),
                                                style=Qt.DashLine))
            self._plot.addItem(line)
            band = pg.LinearRegionItem(values=(s.t0, s.t1), movable=False,
                                       brush=pg.mkBrush(
                                           *label_color(s.label), 28),
                                       pen=pg.mkPen(None))
            band.setZValue(-20)
            self._plot.addItem(band)

        self._region = pg.LinearRegionItem(movable=False,
                                           brush=pg.mkBrush(255, 200, 0, 50))
        self._region.setZValue(-10)
        self._region.hide()
        self._plot.addItem(self._region)

        self._marker = pg.InfiniteLine(pos=0, angle=90,
                                       pen=pg.mkPen((200, 30, 30), width=2))
        self._marker.hide()
        self._plot.addItem(self._marker)

        self._status = QLabel("")
        self._plot.scene().sigMouseClicked.connect(self._on_plot_click)
        self._plot.scene().sigMouseMoved.connect(self._on_plot_move)

        self._channel_list = QListWidget()
        checked = set(default_checked(timeline))
        varying = varying_channels(timeline)
        order = list(varying) + [i for i in range(len(timeline.analog))
                                 if i not in set(varying)]
        for i in order:
            tr = timeline.analog[i]
            name = tr.channel.id + (" (%s)" % tr.channel.unit
                                    if tr.channel.unit else "")
            if i not in set(varying):
                name += "  [flat]"
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if i in checked else Qt.Unchecked)
            item.setData(Qt.UserRole, i)
            self._channel_list.addItem(item)
        self._channel_list.itemChanged.connect(self._on_channel_toggle)

        self._normalize = QCheckBox("Normalize traces (0–1 per channel)")
        self._normalize.setChecked(True)
        self._normalize.toggled.connect(self._on_normalize_toggle)

        right = QWidget()
        lay = QVBoxLayout(right)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._normalize)
        lay.addWidget(self._plot, stretch=1)
        lay.addWidget(self._status)

        split = QSplitter()
        split.addWidget(self._graph_pane)
        split.addWidget(right)
        split.addWidget(self._channel_list)
        split.setSizes([360, 900, 260])
        self.setCentralWidget(split)
        self.resize(1600, 950)

        for i in checked:
            self._show_channel(i)

    # ---- channel curves ---------------------------------------------------

    def _show_channel(self, i: int):
        tr = self._timeline.analog[i]
        color = channel_color(i, len(self._timeline.analog))
        name = tr.channel.id + (" (%s)" % tr.channel.unit
                                if tr.channel.unit else "")
        norm = self._normalize.isChecked()
        values = normalized(tr.values) if norm else tr.values
        self._curves[i] = self._plot.plot(
            tr.times, values, pen=pg.mkPen(color, width=2), name=name)

        # Real-log overlays: AO (real setpoint) dashed, AI (readback) dotted,
        # scaled with the expected trace so lag/overshoot stay visible.
        styles = {"ao": Qt.DashLine, "ai": Qt.DotLine}
        items = []
        for section, (times, values) in self._overlays.get(
                tr.channel.id, {}).items():
            shown = scaled_like(values, tr.values) if norm else values
            items.append(self._plot.plot(
                times, shown,
                pen=pg.mkPen(color, width=1, style=styles[section])))
        if items:
            self._overlay_items[i] = items

    def _hide_overlays(self, i: int):
        for item in self._overlay_items.pop(i, ()):
            self._plot.removeItem(item)

    def _on_normalize_toggle(self, _checked: bool):
        for i in list(self._curves):
            self._hide_channel(i)
            self._show_channel(i)

    def _hide_channel(self, i: int):
        curve = self._curves.pop(i, None)
        if curve is not None:
            self._plot.removeItem(curve)
            legend = self._plot.plotItem.legend
            if legend is not None:
                legend.removeItem(curve)
        self._hide_overlays(i)

    def _on_channel_toggle(self, item: QListWidgetItem):
        i = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked and i not in self._curves:
            self._show_channel(i)
        elif item.checkState() != Qt.Checked:
            self._hide_channel(i)

    # ---- coupling ---------------------------------------------------------

    def plot_widget(self):
        return self._plot

    def set_xrange(self, t0: float, t1: float):
        self._plot.setXRange(t0, t1, padding=0)
        self._plot.enableAutoRange(axis="y")
        self._plot.setAutoVisible(y=True)

    def select_step(self, k: int | None):
        self._graph_pane.highlight_edge(k)
        if k is None:
            self._region.hide()
            return
        span = self._timeline.spans[k]
        self._region.setRegion((span.t0, span.t1))
        self._region.show()
        self._marker.hide()
        self._status.setText(
            "step %d · %s · %s–%s · %s" % (
                k + 1, span.label, fmt_duration(span.t0),
                fmt_duration(span.t1), edge_summary(self._graph, k)))

    def _on_graph_select(self, kind: str, k: int):
        if kind == "edge":
            self.select_step(k)
        else:  # node: mark its instant on the time axis
            t = self._timeline.spans[k].t0 if k < len(self._timeline.spans) \
                else self._timeline.duration_s
            self._marker.setPos(t)
            self._marker.show()
            self._region.hide()
            self._graph_pane.highlight_edge(None)
            self._status.setText("node n%02d · t=%s" % (k, fmt_duration(t)))

    def _on_plot_click(self, ev):
        vb = self._plot.plotItem.vb
        t = vb.mapSceneToView(ev.scenePos()).x()
        k = step_at_time(self._timeline, t)
        if k is not None:
            self.select_step(k)

    def _on_plot_move(self, pos):
        vb = self._plot.plotItem.vb
        t = vb.mapSceneToView(pos).x()
        k = step_at_time(self._timeline, t)
        if k is None:
            return
        span = self._timeline.spans[k]
        vals = "  ".join(
            "%s=%.6g" % (self._timeline.analog[i].channel.id,
                         sample_analog(self._timeline.analog[i], t))
            for i in sorted(self._curves))
        self._status.setText("t=%s · step %d (%s)   %s"
                             % (fmt_duration(t), k + 1, span.label, vals))


# --------------------------------------------------------------------------- #


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cfg")
    ap.add_argument("rcp")
    ap.add_argument("datalog", nargs="?")
    ap.add_argument("--channel-map", metavar="JSON",
                    default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "..", "..", "local", "channel_map.json"),
                    help="datalog column <-> channel map for overlays "
                         "(tool-specific; kept out of the repo, default "
                         "local/channel_map.json)")
    ap.add_argument("--screenshot", metavar="PNG",
                    help="render offscreen, save a screenshot, exit")
    ap.add_argument("--select-step", type=int, default=None,
                    help="pre-select step N (1-based), for screenshots")
    ap.add_argument("--xrange", metavar="T0:T1",
                    help="initial time-axis range in seconds, e.g. 500:900")
    ap.add_argument("--plot-only", action="store_true",
                    help="with --screenshot: grab only the plot pane")
    args = ap.parse_args(argv)

    app = QApplication(sys.argv[:1])
    graph = smi_to_graph(impure_read_rcp(args.rcp), impure_read_cfg(args.cfg),
                         name=args.rcp.rsplit("/", 1)[-1], tick_s=SMI_TICK_S)
    timeline = expect(graph)

    overlays = None
    if args.datalog:
        with open(args.channel_map, "r", encoding="utf-8") as fh:
            cmap = json.load(fh)
        overlays = overlay_series(impure_read_datalog(args.datalog),
                                  timeline, cmap)

    win = Viewer(graph, timeline, overlays)
    if args.select_step is not None:
        win.select_step(args.select_step - 1)
    if args.xrange:
        t0, t1 = (float(v) for v in args.xrange.split(":"))
        win.set_xrange(t0, t1)
    win.show()

    if args.screenshot:
        app.processEvents()
        target = win.plot_widget() if args.plot_only else win
        target.grab().save(args.screenshot)
        print("saved %s" % args.screenshot)
        return 0
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
