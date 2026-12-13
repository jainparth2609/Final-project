"""
mes_hmi.py
==========
Skateboard MES HMI — single physical skateboard production line fed by a
queue of configurable work orders. Each work order chooses its own part
variants (Deck, Trucks, Wheels, Bearings) and target quantity.

Features:
  - Work Order Setup dialog with recipe presets saved to wo_presets.json
  - Animated 7-stage skateboard pipeline with live bin counts & plain-English
    step narration
  - Auto-advancing work-order queue with Start / Stop / Reset Queue & speed
    controls (0.5x to 4x)
  - Shared Quality Rejection Log, Genealogy & Traceability tree, and live
    Work Orders Queue overview
  - "Download PDF Report" button exporting an overall production report of
    all production recorded up to that moment

Run:
    python mes_hmi.py
"""

from __future__ import annotations

import math
import os
import queue
import random 
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable, List

sys.path.insert(0, os.path.dirname(__file__))
from mes import LineStatus, MES
from hmi import InfluxDBWriter
from prod import BoardType, ProductionLine, Skateboard
from report_pdf import generate_mes_report_pdf
from work_orders import (
    AddWorkOrderDialog,
    COMPONENT_NAMES,
    DEFAULT_PARTS,
    PART_CATALOG,
    WorkOrder,
    default_work_orders,
    load_presets,
    save_preset,
)

# ---------------------------------------------------------------------------
# Theme & colour palette
# ---------------------------------------------------------------------------
BG             = "#0f172a"
SURFACE        = "#1e293b"
SURFACE_ALT    = "#263348"
SURFACE_HEADER = "#131c2e"
BORDER         = "#334155"
BORDER_BRIGHT  = "#475569"

FG             = "#f1f5f9"
FG_DIM         = "#94a3b8"
FG_MUTED       = "#64748b"

ACCENT         = "#38bdf8"
INDIGO         = "#6366f1"
INDIGO_HOVER   = "#4f46e5"
GREEN          = "#22c55e"
GREEN_HOVER    = "#16a34a"
RED            = "#ef4444"
RED_HOVER      = "#dc2626"
AMBER          = "#f59e0b"

COMP_COLORS = {
    "deck":       "#38bdf8",
    "trucks":     "#a855f7",
    "wheels":     "#22c55e",
    "bearings":   "#fb7185",
    "skateboard": "#f59e0b",
}

COMP_CONTRAST = {
    "deck":       "#0f172a",
    "trucks":     "#ffffff",
    "wheels":     "#0f172a",
    "bearings":   "#0f172a",
    "skateboard": "#0f172a",
    "reject":     "#ffffff",
}

FONT_UI   = "Segoe UI"
FONT_MONO = "Consolas"

MAX_ORDERS = 12
STEP_DELAY = 0.40
SPEED_OPTIONS = (
    ("0.5x", 0.5),
    ("1x",   1.0),
    ("2x",   2.0),
    ("4x",   4.0),
)

# ---------------------------------------------------------------------------
# Pipeline canvas layout
# ---------------------------------------------------------------------------
_CW, _CH = 980, 232

_LANE_Y = {
    "deck":     62,
    "trucks":   106,
    "wheels":   150,
    "bearings": 194,
}
_CTR_Y = 128

_X_LABEL = 58
_X_MAKE  = 176
_X_QC    = 304
_X_BIN   = 432
_X_ASSM  = 576
_X_FQC   = 702
_X_PACK  = 818
_X_SHIP  = 924

_ASSM_IN_Y = {
    "deck":     _CTR_Y - 48,
    "trucks":   _CTR_Y - 16,
    "wheels":   _CTR_Y + 16,
    "bearings": _CTR_Y + 48,
}

# ---------------------------------------------------------------------------
# Event types
# ---------------------------------------------------------------------------
EVT_ASSEMBLED = "assembled"
EVT_REJECTED  = "rejected"
EVT_STAGE     = "stage"
EVT_BINS      = "bins"
EVT_STATUS    = "status"
EVT_STOPPED   = "stopped"


def _rounded_rect_points(
    x0: float, y0: float, x1: float, y1: float, radius: float = 8.0
) -> list[float]:
    r = min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0)
    pts: list[float] = []
    corners = (
        (x1 - r, y0 + r, -90,   0),
        (x1 - r, y1 - r,   0,  90),
        (x0 + r, y1 - r,  90, 180),
        (x0 + r, y0 + r, 180, 270),
    )
    for cx, cy, start_deg, end_deg in corners:
        for step in range(6):
            angle = math.radians(start_deg + (end_deg - start_deg) * step / 5.0)
            pts.extend((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    return pts


# ---------------------------------------------------------------------------
# Instrumented production line (MES-aware)
# ---------------------------------------------------------------------------

class InstrumentedLine(ProductionLine):
    """Runs one WorkOrder until target is met or stopped, posting UI/MES events."""

    def __init__(
        self,
        work_order: WorkOrder,
        target: int,
        event_q: queue.Queue,
        stop_event: threading.Event,
        mes: MES,
        get_delay: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            board_type=BoardType.STANDARD,
            order_number=work_order.order_number,
            order_name=work_order.name,
            part_variants=work_order.parts,
            defect_multipliers=work_order.multipliers(),
        )
        self._work_order = work_order
        self._target     = target
        self._q          = event_q
        self._stop       = stop_event
        self._mes        = mes
        self._get_delay  = get_delay or (lambda: STEP_DELAY)

    def _wait_step(self, factor: float = 1.0) -> bool:
        delay = max(0.03, self._get_delay() * factor)
        return not self._stop.wait(timeout=delay)

    def _stage(
        self,
        key: str,
        comp: str,
        detail: str,
        outcome: str = "active",
        factor: float = 1.0,
    ) -> bool:
        if self._stop.is_set():
            return False
        self._q.put({
            "type":         EVT_STAGE,
            "order_number": self.order_number,
            "stage":        key,
            "component":    comp,
            "detail":       detail,
            "outcome":      outcome,
        })
        return self._wait_step(factor)

    def _emit_bins(self) -> None:
        self._q.put({
            "type":         EVT_BINS,
            "order_number": self.order_number,
            "bins":         {n: len(self.bins[n]) for n in self.COMPONENT_NAMES},
        })

    def _refill_bins(self) -> None:
        for name in self.COMPONENT_NAMES:
            label = name.capitalize()
            variant = self._work_order.part(name)
            while not self.bins[name]:
                if self._stop.is_set():
                    return

                raw = self.makers[name].process()
                if not self._stage(
                    f"make_{name}",
                    name,
                    f"Order #{self.order_number} · Make {label} #{raw.serial} ({variant})...",
                ):
                    return

                if not self._stage(
                    f"qc_{name}",
                    name,
                    f"Order #{self.order_number} · Inspecting {label} #{raw.serial} at Part QC...",
                ):
                    return

                inspected = self.qcs[name].process(raw)
                if inspected is None:
                    reason = raw.defect_reason or f"Defective {name} failed part inspection"
                    item_lbl = f"{label} #{raw.serial}"
                    station_lbl = f"Part QC · {label}"
                    self._mes.record_rejected(
                        self.order_number,
                        order_name=self.order_name,
                        item=item_lbl,
                        station=station_lbl,
                        reason=reason,
                        kind="part",
                    )
                    self._q.put({
                        "type":         EVT_REJECTED,
                        "order_number": self.order_number,
                        "order_name":   self.order_name,
                        "item":         item_lbl,
                        "station":      station_lbl,
                        "reason":       reason,
                    })
                    if not self._stage(
                        f"qc_{name}",
                        "reject",
                        f"REJECTED · {item_lbl} failed Part QC ({reason}) — making replacement.",
                        outcome="reject",
                        factor=1.15,
                    ):
                        return
                else:
                    self._mes.record_qc_pass()
                    self.bins[name].append(inspected)
                    self._emit_bins()
                    count = len(self.bins[name])
                    if not self._stage(
                        f"bin_{name}",
                        name,
                        f"Ready Bin · {label} #{raw.serial} passed QC ({count} queued for assembly).",
                    ):
                        return

    def _assemble_one(self):
        if self._stop.is_set():
            return None

        parts = {n: self.bins[n].popleft() for n in self.COMPONENT_NAMES}
        self._emit_bins()
        board = self.assembly.process(
            parts, self.board_type, self.order_number, self.order_name
        )

        if not self._stage(
            "assembly",
            "skateboard",
            (
                f"Order #{self.order_number} · Assembling Skateboard #{board.serial} "
                f"(Deck #{parts['deck'].serial}, Trucks #{parts['trucks'].serial}, "
                f"Wheels #{parts['wheels'].serial}, Bearings #{parts['bearings'].serial})..."
            ),
        ):
            return None

        if not self._stage(
            "final_qc",
            "skateboard",
            f"Order #{self.order_number} · Inspecting Skateboard #{board.serial} at Final QC...",
        ):
            return None

        board_ok = self.final_qc.process(board)
        if board_ok is None:
            reason = board.defect_reason or "Assembly defect detected during final inspection"
            item_lbl = f"{self.order_name} Board #{board.serial}"
            self._mes.record_rejected(
                self.order_number,
                order_name=self.order_name,
                item=item_lbl,
                station="Final QC",
                reason=reason,
                kind="board",
            )
            self._q.put({
                "type":         EVT_REJECTED,
                "order_number": self.order_number,
                "order_name":   self.order_name,
                "item":         item_lbl,
                "station":      "Final QC",
                "reason":       reason,
            })
            self._stage(
                "final_qc",
                "reject",
                f"REJECTED · {item_lbl} failed Final QC ({reason}) — discarded.",
                outcome="reject",
                factor=1.15,
            )
            return None

        self._mes.record_qc_pass()
        if not self._stage(
            "packaging",
            "skateboard",
            f"Order #{self.order_number} · Packaging Skateboard #{board.serial}...",
        ):
            return None

        result = self.packaging.process(board_ok)
        self._mes.record_genealogy(result)
        target_met = self._mes.record_produced(self.order_number)
        self._q.put({
            "type":         EVT_ASSEMBLED,
            "order_number": self.order_number,
            "board":        result,
        })

        self._stage(
            "shipped",
            "skateboard",
            f"Shipped · {self.order_name} Skateboard #{result.serial} complete!",
        )
        return result, target_met

    def run_until_done(self) -> None:
        self._mes.set_status(self.order_number, LineStatus.RUNNING)
        self._q.put({
            "type":         EVT_STATUS,
            "order_number": self.order_number,
            "state":        "running",
            "msg":          "RUNNING",
        })

        while not self._stop.is_set() and len(self.shipped) < self._target:
            self._refill_bins()
            if self._stop.is_set():
                break
            result = self._assemble_one()
            if result is not None:
                board, target_met = result
                self.shipped.append(board)
                if target_met:
                    break

        if len(self.shipped) >= self._target:
            final_status = LineStatus.DONE
            state = "done"
        else:
            final_status = LineStatus.STOPPED
            state = "stopped"
            self._mes.set_status(self.order_number, final_status)

        self._q.put({
            "type":         EVT_STATUS,
            "order_number": self.order_number,
            "state":        state,
            "msg":          f"{final_status.value.upper()} · {len(self.shipped)}/{self._target}",
        })
        self._q.put({"type": EVT_STOPPED, "order_number": self.order_number})


# ---------------------------------------------------------------------------
# Work-order configuration dialog
# ---------------------------------------------------------------------------

class OrderRow:
    """One editable row inside the Work Order Setup dialog."""

    def __init__(
        self,
        parent: tk.Widget,
        index: int,
        work_order: WorkOrder,
        preset_names: list[str],
        on_preset_saved: Callable[[], None],
        on_remove: Callable[["OrderRow"], None] | None = None,
    ) -> None:
        self._on_preset_saved = on_preset_saved
        self._on_remove = on_remove

        self.frame = tk.Frame(parent, bg=SURFACE, pady=4, padx=6)
        self.frame.pack(fill="x", pady=2)

        self._idx_lbl = tk.Label(
            self.frame, text=f"#{index}", bg=SURFACE, fg=ACCENT, width=3,
            font=(FONT_MONO, 9, "bold"),
        )
        self._idx_lbl.grid(row=0, column=0, padx=3)

        self.name_var = tk.StringVar(value=work_order.name)
        tk.Entry(
            self.frame, textvariable=self.name_var, width=16,
            bg=SURFACE_HEADER, fg=FG, insertbackground=FG,
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
            font=(FONT_UI, 9),
        ).grid(row=0, column=1, padx=4, ipady=3)

        self.qty_var = tk.StringVar(value=str(work_order.quantity))
        tk.Entry(
            self.frame, textvariable=self.qty_var, width=5, justify="center",
            bg=SURFACE_HEADER, fg=FG, insertbackground=FG,
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
            font=(FONT_MONO, 9),
        ).grid(row=0, column=2, padx=4, ipady=3)

        self.part_vars: dict[str, tk.StringVar] = {}
        col = 3
        for comp in COMPONENT_NAMES:
            var = tk.StringVar(value=work_order.part(comp))
            ttk.Combobox(
                self.frame, textvariable=var, width=19, state="readonly",
                values=list(PART_CATALOG[comp].keys()),
                font=(FONT_UI, 8),
            ).grid(row=0, column=col, padx=3)
            self.part_vars[comp] = var
            col += 1

        self.preset_var = tk.StringVar()
        self.preset_box = ttk.Combobox(
            self.frame, textvariable=self.preset_var, width=15, state="readonly",
            values=preset_names, font=(FONT_UI, 8),
        )
        self.preset_box.grid(row=0, column=col, padx=(8, 3))
        col += 1

        tk.Button(
            self.frame, text="Load", command=self._load_preset,
            bg=ACCENT, fg="#0f172a", font=(FONT_UI, 8, "bold"),
            relief="flat", width=5, cursor="hand2",
        ).grid(row=0, column=col, padx=2)
        col += 1

        tk.Button(
            self.frame, text="Save As…", command=self._save_preset,
            bg=AMBER, fg="#0f172a", font=(FONT_UI, 8, "bold"),
            relief="flat", width=8, cursor="hand2",
        ).grid(row=0, column=col, padx=2)
        col += 1

        if on_remove is not None:
            tk.Button(
                self.frame, text="✕", command=lambda: on_remove(self),
                bg=SURFACE_ALT, fg=RED, font=(FONT_UI, 8, "bold"),
                relief="flat", width=3, cursor="hand2",
            ).grid(row=0, column=col, padx=(4, 0))

    def set_index(self, index: int) -> None:
        self._idx_lbl.config(text=f"#{index}")

    def _load_preset(self) -> None:
        name = self.preset_var.get()
        if not name:
            return
        parts = load_presets().get(name)
        if not parts:
            return
        for comp, var in self.part_vars.items():
            var.set(parts.get(comp, DEFAULT_PARTS[comp]))
        if not self.name_var.get().strip() or self.name_var.get().startswith("Order "):
            self.name_var.set(name)

    def _save_preset(self) -> None:
        name = simpledialog.askstring(
            "Save skateboard setup",
            'Name for this parts combination\n(e.g. "Street Pro Setup"):',
            parent=self.frame,
        )
        if not name or not name.strip():
            return
        parts = {c: v.get() for c, v in self.part_vars.items()}
        save_preset(name.strip(), parts)
        self._on_preset_saved()

    def set_preset_names(self, names: list[str]) -> None:
        self.preset_box.configure(values=names)

    def to_work_order(self, order_number: int) -> WorkOrder:
        name = self.name_var.get().strip() or f"Order {order_number}"
        try:
            qty = int(self.qty_var.get())
        except ValueError:
            qty = 0
        parts = {c: v.get() for c, v in self.part_vars.items()}
        return WorkOrder(order_number, name, qty, parts)

    def destroy(self) -> None:
        self.frame.destroy()


class WorkOrderDialog(tk.Toplevel):
    """Lets the operator configure queued skateboard work orders & recipes."""

    def __init__(
        self,
        parent: tk.Widget,
        work_orders: list[WorkOrder],
        on_apply: Callable[[list[WorkOrder]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Configure Skateboard Work Orders")
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()
        self._on_apply = on_apply
        self._rows: list[OrderRow] = []

        tk.Label(
            self, text="WORK ORDER QUEUE SETUP", bg=BG, fg=ACCENT,
            font=(FONT_UI, 12, "bold"),
        ).pack(pady=(12, 2))
        tk.Label(
            self,
            text="Choose how many skateboard orders to run, name each order, set target quantity, and pick part grades.",
            bg=BG, fg=FG_DIM, font=(FONT_UI, 9),
        ).pack(pady=(0, 10))

        count_row = tk.Frame(self, bg=BG)
        count_row.pack(pady=(0, 10))
        tk.Label(
            count_row, text="Number of work orders:", bg=BG, fg=FG,
            font=(FONT_UI, 9, "bold"),
        ).pack(side="left", padx=4)
        self._count_var = tk.StringVar(value=str(max(1, len(work_orders))))
        tk.Spinbox(
            count_row, from_=1, to=MAX_ORDERS, width=4,
            textvariable=self._count_var, bg=SURFACE, fg=FG,
            buttonbackground=SURFACE_ALT, font=(FONT_MONO, 10), justify="center",
            command=self._resize_rows,
        ).pack(side="left", padx=6)
        tk.Button(
            count_row, text="Apply Count", command=self._resize_rows,
            bg=ACCENT, fg="#0f172a", font=(FONT_UI, 9, "bold"),
            relief="flat", padx=8, pady=2, cursor="hand2",
        ).pack(side="left", padx=6)
        tk.Button(
            count_row, text="+ Add Order", command=self._append_order,
            bg=GREEN, fg="#06210f", font=(FONT_UI, 9, "bold"),
            relief="flat", padx=8, pady=2, cursor="hand2",
        ).pack(side="left", padx=4)

        header = tk.Frame(self, bg=BG)
        header.pack(fill="x", padx=14)
        cols = (
            ("#", 3), ("Order Name", 16), ("Qty", 5),
            ("Deck", 19), ("Trucks", 19), ("Wheels", 19), ("Bearings", 19),
            ("Recipe Preset", 15), ("", 5), ("", 8), ("", 3),
        )
        for i, (text, w) in enumerate(cols):
            tk.Label(
                header, text=text, bg=BG, fg=FG_DIM, width=w, anchor="w",
                font=(FONT_UI, 8, "bold"),
            ).grid(row=0, column=i, padx=3)

        self._rows_frame = tk.Frame(self, bg=BG, padx=14)
        self._rows_frame.pack(fill="both", expand=True)

        for wo in (work_orders or [WorkOrder(1, "Street Complete", 5, dict(DEFAULT_PARTS))]):
            self._add_row(wo)

        btn_row = tk.Frame(self, bg=BG, pady=12)
        btn_row.pack()
        tk.Button(
            btn_row, text="Apply Queue", command=self._apply,
            bg=GREEN, fg="#06210f", font=(FONT_UI, 10, "bold"),
            width=12, pady=4, relief="flat", cursor="hand2",
        ).pack(side="left", padx=6)
        tk.Button(
            btn_row, text="Cancel", command=self.destroy,
            bg=SURFACE_ALT, fg=FG, font=(FONT_UI, 10, "bold"),
            width=10, pady=4, relief="flat", cursor="hand2",
        ).pack(side="left", padx=6)

    def _preset_names(self) -> list[str]:
        return sorted(load_presets().keys())

    def _add_row(self, work_order: WorkOrder) -> None:
        row = OrderRow(
            self._rows_frame, len(self._rows) + 1, work_order,
            self._preset_names(), self._refresh_preset_lists,
            on_remove=self._remove_row,
        )
        self._rows.append(row)

    def _append_order(self) -> None:
        if len(self._rows) >= MAX_ORDERS:
            messagebox.showinfo(
                "Limit reached", f"Up to {MAX_ORDERS} work orders are supported in the setup dialog.", parent=self
            )
            return
        idx = len(self._rows) + 1
        self._add_row(WorkOrder(idx, f"Order {idx}", 5, dict(DEFAULT_PARTS)))
        self._count_var.set(str(len(self._rows)))

    def _remove_row(self, row: OrderRow) -> None:
        if len(self._rows) <= 1:
            messagebox.showinfo("Minimum reached", "At least one work order is required.", parent=self)
            return
        self._rows.remove(row)
        row.destroy()
        for idx, r in enumerate(self._rows, start=1):
            r.set_index(idx)
        self._count_var.set(str(len(self._rows)))

    def _refresh_preset_lists(self) -> None:
        names = self._preset_names()
        for row in self._rows:
            row.set_preset_names(names)

    def _resize_rows(self) -> None:
        try:
            n = max(1, min(MAX_ORDERS, int(self._count_var.get())))
        except ValueError:
            n = len(self._rows)
        self._count_var.set(str(n))

        while len(self._rows) < n:
            idx = len(self._rows) + 1
            self._add_row(WorkOrder(idx, f"Order {idx}", 5, dict(DEFAULT_PARTS)))
        while len(self._rows) > n:
            self._rows.pop().destroy()

    def _apply(self) -> None:
        work_orders: List[WorkOrder] = []
        for i, row in enumerate(self._rows, start=1):
            wo = row.to_work_order(i)
            if wo.quantity <= 0:
                messagebox.showerror(
                    "Invalid quantity",
                    f"Order #{i} ({wo.name}) needs a positive quantity.",
                    parent=self,
                )
                return
            work_orders.append(wo)
        self._on_apply(work_orders)
        self.destroy()


# ---------------------------------------------------------------------------
# Main MES HMI window
# ---------------------------------------------------------------------------

class MesHMI(tk.Tk):
    """Unified Skateboard MES Operator Dashboard."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Skateboard MES — Manufacturing Execution System")
        self.configure(bg=BG)
        self.geometry("1150x835")
        self.minsize(1135, 740)

        self._mes: MES = MES()
        self._shared_q: queue.Queue = queue.Queue()
        self._work_orders: list[WorkOrder] = default_work_orders()
        self._mes.configure(self._work_orders)

        self._pending: list[WorkOrder] = []
        self._current_wo: WorkOrder | None = None
        self._stop_event: threading.Event = threading.Event()
        self._thread: threading.Thread | None = None
        self._speed_mult: float = 1.0
        self._influx = InfluxDBWriter(line_tag="skateboard-mes")
        self._influx.start()

        self._bin_counts = {n: 0 for n in COMPONENT_NAMES}
        self._active_stage: str | None = None
        self._stage_items: dict[str, tuple] = {}
        self._bin_texts: dict[str, int] = {}
        self._ship_text_id: int = 0
        self._speed_btns: dict[float, tk.Button] = {}
        self._n_shipped_session = 0
        self._n_rejects_session = 0
        self._poll_id: str | None = None

        self._build_ui()
        self._reset_queue()
        self._poll()

    def destroy(self) -> None:
        self._stop_event.set()
        self._influx.stop()
        if self._poll_id is not None:
            try:
                self.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None
        super().destroy()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        shell = tk.Frame(self, bg=BG, padx=18, pady=10)
        shell.pack(fill="both", expand=True)

        self._build_header(shell)
        self._build_toolbar(shell)
        self._build_kpi_and_controls(shell)
        self._build_pipeline_section(shell)
        self._build_bottom_tabs(shell)

    def _build_header(self, parent: tk.Frame) -> None:
        hdr = tk.Frame(parent, bg=BG)
        hdr.pack(fill="x", pady=(0, 6))

        left = tk.Frame(hdr, bg=BG)
        left.pack(side="left", anchor="w")
        tk.Label(
            left,
            text="SKATEBOARD MES · MANUFACTURING EXECUTION SYSTEM",
            bg=BG, fg=ACCENT, font=(FONT_UI, 8, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="Skateboard Production Line — MES",
            bg=BG, fg=FG, font=(FONT_UI, 17, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="Queue custom skateboard orders, watch live part-to-board flow, inspect traceability, and export overall PDF reports",
            bg=BG, fg=FG_DIM, font=(FONT_UI, 9),
        ).pack(anchor="w")

        badge = tk.Frame(
            hdr, bg=SURFACE, padx=12, pady=7,
            highlightthickness=1, highlightbackground=BORDER,
        )
        badge.pack(side="right", anchor="ne", pady=4)
        self._status_dot = tk.Label(
            badge, text="●", bg=SURFACE, fg=AMBER, font=(FONT_UI, 11, "bold")
        )
        self._status_dot.pack(side="left", padx=(0, 6))
        self._status_var = tk.StringVar(value="IDLE")
        tk.Label(
            badge, textvariable=self._status_var,
            bg=SURFACE, fg=FG, font=(FONT_UI, 9, "bold"),
        ).pack(side="left")

    def _build_toolbar(self, parent: tk.Frame) -> None:
        bar = tk.Frame(
            parent, bg=SURFACE, padx=12, pady=7,
            highlightthickness=1, highlightbackground=BORDER,
        )
        bar.pack(fill="x", pady=(0, 8))

        self._btn_add_wo = tk.Button(
            bar, text="+  Add Work Order",
            command=self._open_add_work_order_dialog,
            bg=GREEN, fg="#06210f", activebackground=GREEN_HOVER, activeforeground="#ffffff",
            font=(FONT_UI, 9, "bold"), padx=10, pady=4,
            relief="flat", cursor="hand2",
        )
        self._btn_add_wo.pack(side="left", padx=(0, 8))

        self._btn_configure = tk.Button(
            bar, text="⚙  Configure Work Orders",
            command=self._open_work_order_dialog,
            bg=ACCENT, fg="#0f172a", activebackground="#0ea5e9",
            font=(FONT_UI, 9, "bold"), padx=10, pady=4,
            relief="flat", cursor="hand2",
        )
        self._btn_configure.pack(side="left", padx=(0, 8))

        self._btn_reset_q = tk.Button(
            bar, text="↺ Reset Queue",
            command=self._reset_queue,
            bg=SURFACE_ALT, fg=FG, activebackground=BORDER_BRIGHT,
            font=(FONT_UI, 9, "bold"), padx=10, pady=4,
            relief="flat", cursor="hand2",
        )
        self._btn_reset_q.pack(side="left", padx=(0, 8))

        self._btn_pdf = tk.Button(
            bar, text="📄  Download PDF Report",
            command=self._download_pdf_report,
            bg=INDIGO, fg="#ffffff", activebackground=INDIGO_HOVER, activeforeground="#ffffff",
            font=(FONT_UI, 9, "bold"), padx=11, pady=4,
            relief="flat", cursor="hand2",
        )
        self._btn_pdf.pack(side="left")

        spd_box = tk.Frame(bar, bg=SURFACE)
        spd_box.pack(side="right")
        tk.Label(
            spd_box, text="Speed:", bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 8, "bold")
        ).pack(side="left", padx=(0, 4))
        for label, mult in SPEED_OPTIONS:
            btn = tk.Button(
                spd_box, text=label, font=(FONT_UI, 8, "bold"),
                padx=6, pady=2, relief="flat", cursor="hand2",
                command=lambda m=mult: self._set_speed(m),
            )
            btn.pack(side="left", padx=2)
            self._speed_btns[mult] = btn
        self._refresh_speed_buttons()

        self._queue_summary_var = tk.StringVar(value="")
        tk.Label(
            bar, textvariable=self._queue_summary_var,
            bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 9),
        ).pack(side="right", padx=14)

    def _build_kpi_and_controls(self, parent: tk.Frame) -> None:
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(0, 8))

        self._cur_order_var  = tk.StringVar(value="— Idle —")
        self._cur_prog_var   = tk.StringVar(value="0 / 0 boards · Yield —")
        self._tot_prod_var   = tk.StringVar(value="0")
        self._tot_prod_sub   = tk.StringVar(value="Total shipped across all orders")
        self._tot_rej_var    = tk.StringVar(value="0")
        self._tot_rej_sub    = tk.StringVar(value="0 parts · 0 boards · Pass —")
        self._next_name_var  = tk.StringVar(value="— None queued —")
        self._next_parts_var = tk.StringVar(value="")

        self._kpi_card(row, "CURRENT ORDER", self._cur_order_var, self._cur_prog_var, ACCENT, small_val=True).pack(
            side="left", fill="both", expand=True, padx=(0, 8)
        )
        self._kpi_card(row, "OVERALL PRODUCED", self._tot_prod_var, self._tot_prod_sub, GREEN).pack(
            side="left", fill="both", expand=True, padx=(0, 8)
        )
        self._kpi_card(row, "OVERALL REJECTS", self._tot_rej_var, self._tot_rej_sub, RED).pack(
            side="left", fill="both", expand=True, padx=(0, 8)
        )
        self._kpi_card(row, "NEXT IN QUEUE", self._next_name_var, self._next_parts_var, AMBER, small_val=True).pack(
            side="left", fill="both", expand=True, padx=(0, 10)
        )

        ctrl = tk.Frame(
            row, bg=SURFACE, padx=12, pady=8,
            highlightthickness=1, highlightbackground=BORDER,
        )
        ctrl.pack(side="right", fill="y")

        self._btn_start = tk.Button(
            ctrl, text="▶  Start Queue",
            command=self._start_queue,
            bg=GREEN, fg="#06210f",
            activebackground=GREEN_HOVER, activeforeground="#ffffff",
            disabledforeground="#3b5e47",
            font=(FONT_UI, 9, "bold"),
            width=12, pady=4, relief="flat", cursor="hand2",
        )
        self._btn_start.pack(pady=(2, 5))

        self._btn_stop = tk.Button(
            ctrl, text="■  Stop",
            command=self._stop_queue,
            bg=RED, fg="#ffffff",
            activebackground=RED_HOVER, activeforeground="#ffffff",
            disabledforeground="#8a4b4f",
            font=(FONT_UI, 9, "bold"),
            width=12, pady=4, relief="flat", cursor="hand2",
            state="disabled",
        )
        self._btn_stop.pack()

    def _kpi_card(
        self,
        parent: tk.Frame,
        title: str,
        val_var: tk.StringVar,
        sub_var: tk.StringVar,
        color: str,
        small_val: bool = False,
    ) -> tk.Frame:
        card = tk.Frame(
            parent, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER
        )
        tk.Frame(card, bg=color, height=3).pack(fill="x")
        body = tk.Frame(card, bg=SURFACE, padx=12, pady=6)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=title, bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 8, "bold")).pack(anchor="w")
        val_font = (FONT_UI, 12, "bold") if small_val else (FONT_MONO, 20, "bold")
        tk.Label(body, textvariable=val_var, bg=SURFACE, fg=color, font=val_font).pack(anchor="w", pady=(2, 1))
        tk.Label(
            body, textvariable=sub_var, bg=SURFACE, fg=FG_MUTED,
            font=(FONT_UI, 8), wraplength=215, justify="left",
        ).pack(anchor="w")
        return card

    def _build_pipeline_section(self, parent: tk.Frame) -> None:
        card = tk.Frame(
            parent, bg=SURFACE, padx=12, pady=8,
            highlightthickness=1, highlightbackground=BORDER,
        )
        card.pack(fill="x", pady=(0, 8))

        top = tk.Frame(card, bg=SURFACE)
        top.pack(fill="x", pady=(0, 6))
        tk.Label(
            top, text="LIVE PRODUCTION FLOW", bg=SURFACE, fg=FG, font=(FONT_UI, 9, "bold")
        ).pack(side="left")

        self._active_parts_var = tk.StringVar(value="")
        tk.Label(
            top, textvariable=self._active_parts_var,
            bg=SURFACE, fg=ACCENT, font=(FONT_UI, 8, "bold"),
        ).pack(side="left", padx=12)

        legend = tk.Frame(top, bg=SURFACE)
        legend.pack(side="right")
        for name, col in (
            ("Deck", COMP_COLORS["deck"]),
            ("Trucks", COMP_COLORS["trucks"]),
            ("Wheels", COMP_COLORS["wheels"]),
            ("Bearings", COMP_COLORS["bearings"]),
            ("Board", COMP_COLORS["skateboard"]),
            ("Rejected", RED),
        ):
            tk.Label(legend, text="●", bg=SURFACE, fg=col, font=(FONT_UI, 9, "bold")).pack(side="left", padx=(6, 1))
            tk.Label(legend, text=name, bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 8)).pack(side="left")

        banner = tk.Frame(
            card, bg=SURFACE_HEADER, highlightthickness=1, highlightbackground=BORDER
        )
        banner.pack(fill="x", pady=(0, 8))
        self._banner_stripe = tk.Frame(banner, bg=ACCENT, width=5)
        self._banner_stripe.pack(side="left", fill="y")

        self._step_var = tk.StringVar(
            value="Ready — Configure work orders if needed, then press Start Queue."
        )
        self._step_label = tk.Label(
            banner, textvariable=self._step_var,
            bg=SURFACE_HEADER, fg=FG, font=(FONT_UI, 9, "bold"),
            padx=10, pady=5, anchor="w",
        )
        self._step_label.pack(fill="x")

        self._build_pipeline_canvas(card)

    def _build_pipeline_canvas(self, parent: tk.Frame) -> None:
        c = tk.Canvas(
            parent, bg=SURFACE_HEADER, width=_CW, height=_CH,
            highlightthickness=1, highlightbackground=BORDER,
        )
        c.pack(anchor="center")
        self._pipe_canvas = c

        headers = (
            (_X_LABEL, "COMPONENT",    "4 part types"),
            (_X_MAKE,  "1. MAKE",      "variant tolerance"),
            (_X_QC,    "2. PART QC",   "reject bad parts"),
            (_X_BIN,   "3. READY BIN", "wait for full set"),
            (_X_ASSM,  "4. ASSEMBLY",  "4 parts -> 1 board"),
            (_X_FQC,   "5. FINAL QC",  "check assembly"),
            (_X_PACK,  "6. PACKAGE",   "wrap board"),
            (_X_SHIP,  "7. SHIPPED",   "session total"),
        )
        for hx, title, sub in headers:
            c.create_text(hx, 14, text=title, fill=FG, font=(FONT_UI, 8, "bold"))
            c.create_text(hx, 27, text=sub, fill=FG_MUTED, font=(FONT_UI, 7))
        c.create_line(14, 38, _CW - 14, 38, fill=BORDER, width=1)

        def stage_box(cx: float, cy: float, w: float, h: float, label: str, key: str) -> int:
            pts = _rounded_rect_points(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, 8)
            poly = c.create_polygon(pts, fill=SURFACE_ALT, outline=BORDER_BRIGHT, width=1.4)
            txt = c.create_text(cx, cy, text=label, fill=FG_DIM, font=(FONT_UI, 8, "bold"), justify="center")
            self._stage_items[key] = (poly, txt)
            return txt

        def arrow(x1: float, y1: float, x2: float, y2: float) -> None:
            c.create_line(x1, y1, x2, y2, fill=FG_MUTED, width=1.6, arrow=tk.LAST, arrowshape=(6, 8, 3.5))

        for name, y in _LANE_Y.items():
            title = name.capitalize()
            color = COMP_COLORS[name]
            pill = _rounded_rect_points(_X_LABEL - 44, y - 14, _X_LABEL + 44, y + 14, 8)
            c.create_polygon(pill, fill=SURFACE, outline=BORDER, width=1)
            c.create_oval(_X_LABEL - 35, y - 5, _X_LABEL - 25, y + 5, fill=color, outline="")
            c.create_text(_X_LABEL - 19, y, text=title, anchor="w", fill=FG, font=(FONT_UI, 9, "bold"))
            c.create_line(_X_LABEL + 44, y, _X_MAKE - 50, y, fill=BORDER, width=1, dash=(3, 3))

            stage_box(_X_MAKE, y, 100, 34, f"Make\n{title}", f"make_{name}")
            stage_box(_X_QC,   y,  96, 34, "Part QC",        f"qc_{name}")
            self._bin_texts[name] = stage_box(_X_BIN, y, 100, 34, "Bin · 0\nempty", f"bin_{name}")

            arrow(_X_MAKE + 50, y, _X_QC  - 48, y)
            arrow(_X_QC   + 48, y, _X_BIN - 50, y)
            arrow(_X_BIN  + 50, y, _X_ASSM - 52, _ASSM_IN_Y[name])

        stage_box(_X_ASSM, _CTR_Y, 104, 166, "Assembly\n\n4 Parts\n→ 1 Board", "assembly")
        stage_box(_X_FQC,  _CTR_Y, 96, 52, "Final QC\nInspect Board", "final_qc")
        stage_box(_X_PACK, _CTR_Y, 88, 52, "Package\nWrap Board",     "packaging")
        self._ship_text_id = stage_box(_X_SHIP, _CTR_Y, 80, 52, "Shipped\n0 boards", "shipped")

        arrow(_X_ASSM + 52, _CTR_Y, _X_FQC  - 48, _CTR_Y)
        arrow(_X_FQC  + 48, _CTR_Y, _X_PACK - 44, _CTR_Y)
        arrow(_X_PACK + 44, _CTR_Y, _X_SHIP - 40, _CTR_Y)

    def _build_bottom_tabs(self, parent: tk.Frame) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "MES.TNotebook", background=BG, borderwidth=0, tabmargins=[0, 0, 0, 0],
        )
        style.configure(
            "MES.TNotebook.Tab",
            background=SURFACE_ALT, foreground=FG_DIM,
            padding=(14, 6), font=(FONT_UI, 9, "bold"), borderwidth=0,
        )
        style.map(
            "MES.TNotebook.Tab",
            background=[("selected", SURFACE)],
            foreground=[("selected", ACCENT)],
        )
        style.configure(
            "MES.Treeview",
            background=SURFACE_HEADER, foreground=FG, fieldbackground=SURFACE_HEADER,
            borderwidth=0, rowheight=23, font=(FONT_UI, 9),
        )
        style.configure(
            "MES.Treeview.Heading",
            background=SURFACE_ALT, foreground=ACCENT,
            borderwidth=0, relief="flat", font=(FONT_UI, 9, "bold"), padding=(8, 4),
        )
        style.map(
            "MES.Treeview",
            background=[("selected", "#1e3a5f")],
            foreground=[("selected", FG)],
        )

        self._nb = ttk.Notebook(parent, style="MES.TNotebook")
        self._nb.pack(fill="both", expand=True)

        # Tab 1: Rejection Log
        tab_rej = tk.Frame(self._nb, bg=SURFACE, padx=10, pady=8)
        self._nb.add(tab_rej, text="Quality Rejection Log (0)")
        self._tab_rej = tab_rej

        wrap_rej = tk.Frame(tab_rej, bg=SURFACE_HEADER, highlightthickness=1, highlightbackground=BORDER)
        wrap_rej.pack(fill="both", expand=True)
        cols_rej = ("#", "Time", "Order #", "Order", "Item", "Station", "Defect Reason")
        self._tree = ttk.Treeview(wrap_rej, columns=cols_rej, show="headings", style="MES.Treeview", height=5)
        for col, w, anc in zip(
            cols_rej,
            (42, 78, 68, 150, 155, 150, 340),
            ("center", "center", "center", "w", "w", "w", "w"),
        ):
            self._tree.heading(col, text=col, anchor=anc)
            self._tree.column(col, width=w, minwidth=w, anchor=anc)
        self._tree.tag_configure("odd", background=SURFACE_HEADER)
        self._tree.tag_configure("even", background="#172236")
        sb1 = ttk.Scrollbar(wrap_rej, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=sb1.set)
        self._tree.pack(side="left", fill="both", expand=True)
        sb1.pack(side="right", fill="y")

        self._empty_rej = tk.Label(
            wrap_rej, text="No rejections recorded yet.",
            bg=SURFACE_HEADER, fg=FG_MUTED, font=(FONT_UI, 9, "italic"),
        )
        self._empty_rej.place(relx=0.49, rely=0.55, anchor="center")

        # Tab 2: Genealogy & Traceability
        tab_gen = tk.Frame(self._nb, bg=SURFACE, padx=10, pady=8)
        self._nb.add(tab_gen, text="Genealogy & Traceability (0)")
        self._tab_gen = tab_gen

        wrap_gen = tk.Frame(tab_gen, bg=SURFACE_HEADER, highlightthickness=1, highlightbackground=BORDER)
        wrap_gen.pack(fill="both", expand=True)
        cols_gen = ("Variant", "Machine", "Timestamp", "Order #")
        self._gen_tree = ttk.Treeview(wrap_gen, columns=cols_gen, show="tree headings", style="MES.Treeview", height=5)
        self._gen_tree.heading("#0", text="Skateboard / Component", anchor="w")
        self._gen_tree.column("#0", width=260, minwidth=200, anchor="w")
        for col, w, anc in zip(cols_gen, (230, 180, 120, 80), ("w", "w", "center", "center")):
            self._gen_tree.heading(col, text=col, anchor=anc)
            self._gen_tree.column(col, width=w, minwidth=w, anchor=anc)
        sb2 = ttk.Scrollbar(wrap_gen, orient="vertical", command=self._gen_tree.yview)
        self._gen_tree.configure(yscrollcommand=sb2.set)
        self._gen_tree.pack(side="left", fill="both", expand=True)
        sb2.pack(side="right", fill="y")

        # Tab 3: Work Orders Queue Overview
        tab_wo = tk.Frame(self._nb, bg=SURFACE, padx=10, pady=8)
        self._nb.add(tab_wo, text="Work Orders Queue (0)")
        self._tab_wo = tab_wo

        wrap_wo = tk.Frame(tab_wo, bg=SURFACE_HEADER, highlightthickness=1, highlightbackground=BORDER)
        wrap_wo.pack(fill="both", expand=True)
        cols_wo = ("Order #", "Name", "Status", "Target", "Produced", "Rejected", "Yield %", "Parts Configuration")
        self._wo_tree = ttk.Treeview(wrap_wo, columns=cols_wo, show="headings", style="MES.Treeview", height=5)
        for col, w, anc in zip(
            cols_wo,
            (66, 145, 85, 65, 76, 76, 72, 430),
            ("center", "w", "center", "center", "center", "center", "center", "w"),
        ):
            self._wo_tree.heading(col, text=col, anchor=anc)
            self._wo_tree.column(col, width=w, minwidth=w, anchor=anc)
        sb3 = ttk.Scrollbar(wrap_wo, orient="vertical", command=self._wo_tree.yview)
        self._wo_tree.configure(yscrollcommand=sb3.set)
        self._wo_tree.pack(side="left", fill="both", expand=True)
        sb3.pack(side="right", fill="y")

    # ------------------------------------------------------------------
    # Pipeline & KPI display helpers
    # ------------------------------------------------------------------

    def _default_box_style(self, stage: str) -> tuple[str, str, float, str]:
        if stage.startswith("bin_"):
            name = stage[4:]
            if self._bin_counts.get(name, 0) > 0:
                return SURFACE_ALT, COMP_COLORS[name], 1.8, FG
        if stage == "shipped" and self._n_shipped_session > 0:
            return SURFACE_ALT, GREEN, 1.8, FG
        return SURFACE_ALT, BORDER_BRIGHT, 1.4, FG_DIM

    def _restore_stage(self, stage: str) -> None:
        if stage not in self._stage_items:
            return
        poly, txt = self._stage_items[stage]
        fill, outline, width, fg = self._default_box_style(stage)
        self._pipe_canvas.itemconfig(poly, fill=fill, outline=outline, width=width)
        self._pipe_canvas.itemconfig(txt, fill=fg)

    def _highlight_stage(self, stage: str, component: str, detail: str, outcome: str) -> None:
        if self._active_stage and self._active_stage != stage:
            self._restore_stage(self._active_stage)
        self._active_stage = stage
        if stage in self._stage_items:
            poly, txt = self._stage_items[stage]
            if outcome == "reject":
                fill, fg, outl = RED, COMP_CONTRAST["reject"], "#fca5a5"
            else:
                fill = COMP_COLORS.get(component, ACCENT)
                fg   = COMP_CONTRAST.get(component, "#0f172a")
                outl = FG
            self._pipe_canvas.itemconfig(poly, fill=fill, outline=outl, width=2.2)
            self._pipe_canvas.itemconfig(txt, fill=fg)
        if detail:
            self._step_var.set(detail)
            stripe = RED if outcome == "reject" else COMP_COLORS.get(component, ACCENT)
            self._banner_stripe.config(bg=stripe)
            self._step_label.config(fg="#fecaca" if outcome == "reject" else FG)

    def _update_bins(self, bins: dict[str, int]) -> None:
        self._bin_counts = dict(bins)
        for name, count in self._bin_counts.items():
            label = f"Bin · {count}\nready" if count > 0 else "Bin · 0\nempty"
            self._pipe_canvas.itemconfig(self._bin_texts[name], text=label)
            key = f"bin_{name}"
            if self._active_stage != key:
                self._restore_stage(key)

    def _reset_pipeline(self) -> None:
        self._active_stage = None
        self._update_bins({n: 0 for n in COMPONENT_NAMES})
        for key in self._stage_items:
            self._restore_stage(key)

    def _set_speed(self, mult: float) -> None:
        self._speed_mult = mult
        self._refresh_speed_buttons()

    def _refresh_speed_buttons(self) -> None:
        for mult, btn in self._speed_btns.items():
            if mult == self._speed_mult:
                btn.config(bg=ACCENT, fg="#0f172a", activebackground=ACCENT)
            else:
                btn.config(bg=SURFACE_ALT, fg=FG_DIM, activebackground=BORDER_BRIGHT)

    def _push_telemetry(self, state: str = "Standby") -> None:
        snap = self._mes.snapshot()
        self._influx.push({
            "temperature":   65.0,
            "heater_output": 60.0,
            "manual_on":     True,
            "fault":         False,
            "parts_total":   snap["total_produced"],
            "rejects":       snap["total_rejected"],
            "yield_pct":     snap["qc_pass_rate"] if snap["total_qc"] else 100.0,
            "state":         state,
        })

    def _refresh_overall_kpis(self) -> None:
        snap = self._mes.snapshot()
        self._n_shipped_session = snap["total_produced"]
        self._n_rejects_session = snap["total_rejected"]
        self._tot_prod_var.set(str(snap["total_produced"]))
        self._tot_rej_var.set(str(snap["total_rejected"]))
        pass_txt = f"{snap['qc_pass_rate']:.1f}%" if snap["total_qc"] else "—"
        self._tot_rej_sub.set(
            f"{snap['part_rejects']} parts · {snap['board_rejects']} boards · Pass {pass_txt}"
        )
        unit = "board" if self._n_shipped_session == 1 else "boards"
        self._pipe_canvas.itemconfig(
            self._ship_text_id, text=f"Shipped\n{self._n_shipped_session} {unit}"
        )
        self._nb.tab(self._tab_rej, text=f"Quality Rejection Log ({snap['total_rejected']})")
        self._nb.tab(self._tab_gen, text=f"Genealogy & Traceability ({snap['total_produced']})")
        self._refresh_wo_table()

    def _refresh_wo_table(self) -> None:
        self._wo_tree.delete(*self._wo_tree.get_children())
        for wo in self._work_orders:
            d = self._mes.data(wo.order_number)
            yield_str = f"{d.yield_pct():.1f}%" if (d.produced + d.rejected) else "—"
            self._wo_tree.insert("", "end", values=(
                wo.order_number, wo.name, d.status.value,
                d.target, d.produced, d.rejected, yield_str, wo.parts_summary(),
            ))
        self._nb.tab(self._tab_wo, text=f"Work Orders Queue ({len(self._work_orders)})")

    # ------------------------------------------------------------------
    # Queue orchestration
    # ------------------------------------------------------------------

    def _reset_queue(self) -> None:
        if self._current_wo is not None:
            return
        self._pending = list(self._work_orders)
        for wo in self._work_orders:
            self._mes.reset_line(wo.order_number)
        self._current_wo = None
        self._cur_order_var.set("— Idle —")
        self._cur_prog_var.set("0 / 0 boards · Yield —")
        self._active_parts_var.set("")
        self._status_var.set("IDLE")
        self._status_dot.config(fg=AMBER)
        self._reset_pipeline()
        self._advance_preview()
        self._sync_controls()
        self._update_queue_summary()
        self._refresh_overall_kpis()

    def _advance_preview(self) -> None:
        nxt = self._pending[0] if self._pending else None
        if nxt is None:
            self._next_name_var.set("— None queued —")
            self._next_parts_var.set("")
        else:
            self._next_name_var.set(f"{nxt.name} (#{nxt.order_number}) · Qty {nxt.quantity}")
            self._next_parts_var.set(nxt.parts_summary())

    def _update_queue_summary(self) -> None:
        boards = sum(w.quantity for w in self._pending)
        self._queue_summary_var.set(
            f"Queue: {len(self._pending)} order(s) pending ({boards} boards)"
        )

    def _sync_controls(self) -> None:
        running = self._current_wo is not None
        self._btn_start.config(state="normal" if (not running and bool(self._pending)) else "disabled")
        self._btn_stop.config(state="normal" if running else "disabled")
        self._btn_configure.config(state="disabled" if running else "normal")
        self._btn_reset_q.config(state="disabled" if running else "normal")

    def _open_add_work_order_dialog(self) -> None:
        next_num = max((w.order_number for w in self._work_orders), default=0) + 1
        AddWorkOrderDialog(self, next_num, self.add_work_order)

    def add_work_order(self, wo: WorkOrder) -> None:
        """Append a single work order to the configured list and pending queue."""
        self._work_orders.append(wo)
        self._mes.add_order(wo)
        self._pending.append(wo)
        self._advance_preview()
        self._update_queue_summary()
        self._refresh_wo_table()
        self._sync_controls()
        if self._current_wo is None:
            self._banner_stripe.config(bg=ACCENT)
            self._step_label.config(fg=FG)
            self._step_var.set(
                f"Added Order #{wo.order_number} ({wo.name}, qty {wo.quantity}) — press Start Queue to run."
            )

    def _open_work_order_dialog(self) -> None:
        if self._current_wo is not None:
            messagebox.showwarning(
                "Order running",
                "Stop the production line before reconfiguring work orders.",
                parent=self,
            )
            return
        WorkOrderDialog(self, list(self._work_orders), self._apply_work_orders)

    def _apply_work_orders(self, work_orders: list[WorkOrder]) -> None:
        self._work_orders = work_orders
        self._mes.configure(work_orders)
        self._reset_queue()

    def _start_queue(self) -> None:
        if self._current_wo is not None:
            return
        if not self._pending:
            messagebox.showinfo(
                "Queue empty", "Configure or reset work orders first.", parent=self
            )
            return
        random.seed(42)
        self._launch_next()

    def _launch_next(self) -> None:
        if not self._pending:
            self._current_wo = None
            self._cur_order_var.set("✓ Queue Complete")
            self._active_parts_var.set("")
            self._status_var.set("QUEUE COMPLETE")
            self._status_dot.config(fg=GREEN)
            self._banner_stripe.config(bg=GREEN)
            self._step_label.config(fg=FG)
            self._step_var.set(
                f"All queued orders complete — {self._n_shipped_session} total skateboards shipped!"
            )
            self._reset_pipeline()
            self._sync_controls()
            self._update_queue_summary()
            self._refresh_overall_kpis()
            return

        wo = self._pending.pop(0)
        self._current_wo = wo
        self._mes.reset_line(wo.order_number)
        self._mes.set_target(wo.order_number, wo.quantity)
        self._stop_event = threading.Event()

        self._cur_order_var.set(f"#{wo.order_number} {wo.name}")
        self._cur_prog_var.set(f"0 / {wo.quantity} boards · Yield —")
        self._active_parts_var.set(wo.parts_summary())
        self._status_var.set(f"RUNNING #{wo.order_number}")
        self._status_dot.config(fg=GREEN)

        self._reset_pipeline()
        self._advance_preview()
        self._sync_controls()
        self._update_queue_summary()
        self._refresh_wo_table()

        line = InstrumentedLine(
            wo,
            wo.quantity,
            self._shared_q,
            self._stop_event,
            self._mes,
            get_delay=lambda: STEP_DELAY / self._speed_mult,
        )
        self._thread = threading.Thread(target=line.run_until_done, daemon=True)
        self._thread.start()

    def _stop_queue(self) -> None:
        self._stop_event.set()
        self._btn_stop.config(state="disabled")
        self._status_var.set("STOPPING...")
        self._status_dot.config(fg=AMBER)

    def _on_order_stopped(self, order_number: int) -> None:
        if self._current_wo is None or self._current_wo.order_number != order_number:
            return
        d = self._mes.data(order_number)
        self._current_wo = None
        self._cur_prog_var.set(f"{d.produced} / {d.target} boards · Yield {d.yield_pct()}%")
        self._refresh_overall_kpis()

        if d.status == LineStatus.DONE:
            self._launch_next()
        else:
            self._status_var.set("STOPPED")
            self._status_dot.config(fg=AMBER)
            self._banner_stripe.config(bg=AMBER)
            self._step_label.config(fg=FG)
            self._step_var.set(
                f"Stopped during Order #{order_number} ({d.name}) — "
                f"{self._n_shipped_session} total skateboards shipped so far."
            )
            self._reset_pipeline()
            self._sync_controls()
            self._update_queue_summary()

    # ------------------------------------------------------------------
    # PDF Report export
    # ------------------------------------------------------------------

    def export_report_pdf(self, output_path: str) -> str:
        """Generate an overall production PDF report up to this moment."""
        snap = self._mes.snapshot()
        return generate_mes_report_pdf(output_path, snap, line_status=self._status_var.get())

    def _download_pdf_report(self) -> None:
        default_name = f"skateboard_production_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Save Overall Production Report PDF",
            initialfile=default_name,
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            self.export_report_pdf(path)
        except Exception as exc:
            messagebox.showerror(
                "PDF Export Failed",
                f"Could not generate PDF report:\n{exc}",
                parent=self,
            )
            return
        messagebox.showinfo(
            "Report Saved",
            f"Overall production report saved to:\n{path}",
            parent=self,
        )

    # ------------------------------------------------------------------
    # Genealogy & event pump
    # ------------------------------------------------------------------

    def _insert_genealogy(self, board: Skateboard) -> None:
        ts = time.strftime("%H:%M:%S", time.localtime(board.timestamp))
        parent = self._gen_tree.insert(
            "", 0,
            text=f"Skateboard #{board.serial}  —  {board.order_name}",
            values=("", "ASSEMBLY", ts, board.order_number),
            open=True,
        )
        for name in COMPONENT_NAMES:
            comp = board.components.get(name)
            if comp is None:
                continue
            cts = time.strftime("%H:%M:%S", time.localtime(comp.timestamp))
            self._gen_tree.insert(
                parent, "end",
                text=f"    {name.capitalize()} #{comp.serial}",
                values=(comp.variant or "—", comp.machine, cts, board.order_number),
            )
        for old in self._gen_tree.get_children("")[200:]:
            self._gen_tree.delete(old)

    def _poll(self) -> None:
        try:
            while True:
                evt          = self._shared_q.get_nowait()
                t            = evt["type"]
                order_number = evt.get("order_number")
                is_current   = (
                    self._current_wo is not None
                    and self._current_wo.order_number == order_number
                )

                if t == EVT_STAGE and is_current:
                    self._highlight_stage(
                        evt["stage"],
                        evt["component"],
                        evt.get("detail", ""),
                        evt.get("outcome", "active"),
                    )
                elif t == EVT_BINS and is_current:
                    self._update_bins(evt["bins"])
                elif t == EVT_STATUS and is_current:
                    self._status_var.set(evt["msg"])
                    self._status_dot.config(
                        fg=GREEN if evt.get("state") in ("running", "done") else AMBER
                    )
                elif t == EVT_ASSEMBLED:
                    if is_current:
                        d = self._mes.data(order_number)
                        self._cur_prog_var.set(
                            f"{d.produced} / {d.target} boards · Yield {d.yield_pct()}%"
                        )
                    self._insert_genealogy(evt["board"])
                    self._refresh_overall_kpis()
                    self._push_telemetry("Productive")
                elif t == EVT_REJECTED:
                    if is_current:
                        d = self._mes.data(order_number)
                        self._cur_prog_var.set(
                            f"{d.produced} / {d.target} boards · Yield {d.yield_pct()}%"
                        )
                    self._empty_rej.place_forget()
                    row_num = self._mes.snapshot()["total_rejected"]
                    tag = "even" if row_num % 2 == 0 else "odd"
                    self._tree.insert(
                        "", "end",
                        values=(
                            row_num,
                            datetime.now().strftime("%H:%M:%S"),
                            order_number if order_number is not None else "?",
                            evt.get("order_name", "?"),
                            evt["item"],
                            evt["station"],
                            evt["reason"],
                        ),
                        tags=(tag,),
                    )
                    self._tree.yview_moveto(1.0)
                    self._refresh_overall_kpis()
                    self._push_telemetry("Productive")
                elif t == EVT_STOPPED:
                    self._on_order_stopped(order_number)
        except queue.Empty:
            pass
        self._poll_id = self.after(40, self._poll)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    MesHMI().mainloop()
