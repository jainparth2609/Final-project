"""
hmi.py
======
Tkinter HMI for the skateboard production line.

Features:
  - Clear 7-stage live pipeline diagram (Make -> Part QC -> Ready Bin
    -> Assembly -> Final QC -> Package -> Shipped) for Deck, Trucks,
    Wheels, and Bearings
  - Live plain-English step banner, speed selector (0.5x to 4x), and
    Add Work Order batch queueing
  - E10 Deck Press Resin Curing Control: PID-controlled electrical heater
    with live temperature/output readouts, manual toggle, simulated heater
    trip & thermal fault alarm (< 55 °C) that halts production until
    recovered and acknowledged
  - Background InfluxDB telemetry writer (writes to bucket `factory` when
    InfluxDB is running; fails silently if offline)
  - Download PDF Report button for overall production recorded so far

Run:
    python hmi.py
"""

from __future__ import annotations

import math
import os
import queue
import random
import sys
import threading
import tkinter as tk
from datetime import datetime, timezone
from tkinter import filedialog, messagebox, ttk
from typing import Callable

sys.path.insert(0, os.path.dirname(__file__))
from mes import LineData, LineStatus
from prod import BoardType, ProductionLine, Skateboard
from report_pdf import generate_hmi_report_pdf
from work_orders import AddWorkOrderDialog, WorkOrder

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
GREEN          = "#22c55e"
GREEN_HOVER    = "#16a34a"
RED            = "#ef4444"
RED_HOVER      = "#dc2626"
AMBER          = "#f59e0b"
INDIGO         = "#6366f1"
INDIGO_HOVER   = "#4f46e5"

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

# ---------------------------------------------------------------------------
# Pipeline canvas layout
# ---------------------------------------------------------------------------
_CW, _CH = 980, 224

_LANE_Y = {
    "deck":     60,
    "trucks":   102,
    "wheels":   144,
    "bearings": 186,
}
_CTR_Y = 123

_X_LABEL = 58
_X_MAKE  = 176
_X_QC    = 304
_X_BIN   = 432
_X_ASSM  = 576
_X_FQC   = 702
_X_PACK  = 818
_X_SHIP  = 924

_ASSM_IN_Y = {
    "deck":     _CTR_Y - 45,
    "trucks":   _CTR_Y - 15,
    "wheels":   _CTR_Y + 15,
    "bearings": _CTR_Y + 45,
}

# ---------------------------------------------------------------------------
# Timing & Thermal PID parameters (Deck Press Resin Curing Heater)
# ---------------------------------------------------------------------------
STEP_DELAY = 0.40
SPEED_OPTIONS = (
    ("0.5x Slow", 0.5),
    ("1x Normal", 1.0),
    ("2x Fast",   2.0),
    ("4x Turbo",  4.0),
)

TEMP_SETPOINT   = 65.0   # °C — target deck laminating press resin temp
TEMP_MIN_FAULT  = 55.0   # °C — fault threshold below which curing fails
COOLING_RATE    = 0.30   # °C/s passive heat loss
HEATER_GAIN     = 0.50   # °C/s gain at 100 % heater output
HEATER_FAIL_AT  = 60     # simulated hardware heater trip tick
HEATER_FAIL_DUR = 120

# ---------------------------------------------------------------------------
# Internal event protocol (worker threads -> UI thread via queue)
# ---------------------------------------------------------------------------
EVT_ASSEMBLED      = "assembled"
EVT_REJECTED       = "rejected"
EVT_STAGE          = "stage"
EVT_BINS           = "bins"
EVT_STATUS         = "status"
EVT_STOPPED        = "stopped"
EVT_TEMP           = "temp"
EVT_FAULT          = "fault"
EVT_RECOVERED      = "recovered"
EVT_HEATER_TRIPPED = "heater_tripped"

# ---------------------------------------------------------------------------
# InfluxDB / Grafana settings (match e10/docker-compose.yml)
# ---------------------------------------------------------------------------
INFLUX_URL    = os.getenv("INFLUX_URL", "http://localhost:8086")
INFLUX_TOKEN  = os.getenv("INFLUX_TOKEN", "my-super-secret-token")
INFLUX_ORG    = os.getenv("INFLUX_ORG", "lecture")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "factory")
INFLUX_LINE   = os.getenv("INFLUX_LINE", "skateboard-hmi")


def _rounded_rect_points(
    x0: float, y0: float, x1: float, y1: float, radius: float = 8.0
) -> list[float]:
    """Return polygon vertices forming a smooth rounded rectangle."""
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
# InfluxDB writer (background thread)
# ---------------------------------------------------------------------------

class InfluxDBWriter(threading.Thread):
    """Forwards HMI/MES telemetry to InfluxDB without blocking the UI thread."""

    def __init__(self, line_tag: str = INFLUX_LINE) -> None:
        super().__init__(daemon=True, name=f"InfluxDBWriter-{line_tag}")
        self._line_tag = line_tag
        self._q: queue.Queue = queue.Queue(maxsize=120)

    def push(self, data: dict) -> None:
        try:
            self._q.put_nowait(data)
        except queue.Full:
            pass

    def stop(self) -> None:
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass

    def run(self) -> None:
        try:
            from influxdb_client import InfluxDBClient, Point
            from influxdb_client.client.write_api import SYNCHRONOUS

            client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
            write_api = client.write_api(write_options=SYNCHRONOUS)
        except Exception:
            return

        try:
            while True:
                data = self._q.get()
                if data is None:
                    break
                try:
                    point = (
                        Point("machine")
                        .tag("line", self._line_tag)
                        .field("temperature",   float(data.get("temperature", TEMP_SETPOINT)))
                        .field("temp_setpoint", float(TEMP_SETPOINT))
                        .field("heater_output", float(data.get("heater_output", 60.0)))
                        .field("heater_ok",     int(data.get("manual_on", True)))
                        .field("heater_on",     int(data.get("manual_on", True)))
                        .field("fault",         int(data.get("fault", False)))
                        .field("parts_total",   int(data.get("parts_total", 0)))
                        .field("rejects",       int(data.get("rejects", 0)))
                        .field("yield_pct",     float(data.get("yield_pct", 100.0)))
                        .field("state",         str(data.get("state", "Standby")))
                        .time(datetime.now(timezone.utc))
                    )
                    write_api.write(bucket=INFLUX_BUCKET, record=point)
                except Exception:
                    pass
        finally:
            try:
                client.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# PID Controller & Thermal Controller thread
# ---------------------------------------------------------------------------

class PIDController:
    """Discrete PID controller with anti-windup integral clamping."""

    def __init__(
        self,
        kp: float,
        ki: float,
        kd: float,
        setpoint: float,
        out_min: float = 0.0,
        out_max: float = 100.0,
        initial_integral: float = 0.0,
    ) -> None:
        self.kp, self.ki, self.kd = kp, ki, kd
        self.setpoint = setpoint
        self.out_min, self.out_max = out_min, out_max
        self._integral   = initial_integral
        self._prev_error = 0.0

    def compute(self, measured: float, dt: float) -> float:
        error = self.setpoint - measured
        self._integral = max(-100.0, min(100.0, self._integral + error * dt))
        derivative = (error - self._prev_error) / dt if dt > 0 else 0.0
        self._prev_error = error
        output = self.kp * error + self.ki * self._integral + self.kd * derivative
        return max(self.out_min, min(self.out_max, output))


class ThermalController(threading.Thread):
    """Simulates skateboard deck press curing temp with a PID electrical heater."""

    _SS_INTEGRAL = COOLING_RATE / HEATER_GAIN * 100.0 / 2.0  # 30.0

    def __init__(
        self,
        event_queue: queue.Queue,
        thermal_stop: threading.Event,
        heater_enabled: threading.Event,
    ) -> None:
        super().__init__(daemon=True, name="ThermalController")
        self._q              = event_queue
        self._stop           = thermal_stop
        self._heater_enabled = heater_enabled
        self._pid = PIDController(
            kp=10.0, ki=2.0, kd=0.5,
            setpoint=TEMP_SETPOINT,
            initial_integral=self._SS_INTEGRAL,
        )
        self.temperature   = TEMP_SETPOINT
        self.heater_output = COOLING_RATE / HEATER_GAIN * 100.0
        self._fault        = False
        self._tick         = 0
        self._hw_tripped   = False

    def run(self) -> None:
        while not self._stop.is_set():
            self._tick += 1
            dt = 1.0

            if self._tick == HEATER_FAIL_AT and not self._hw_tripped:
                self._hw_tripped = True
                self._heater_enabled.clear()
                self._q.put({"type": EVT_HEATER_TRIPPED})

            manual_on      = self._heater_enabled.is_set()
            effective_gain = HEATER_GAIN if manual_on else 0.0

            self.heater_output = self._pid.compute(self.temperature, dt)
            dT = (
                -COOLING_RATE
                + effective_gain * (self.heater_output / 100.0)
                + random.uniform(-0.05, 0.05)
            )
            self.temperature = max(-10.0, self.temperature + dT)

            if not self._fault:
                if self.temperature < TEMP_MIN_FAULT:
                    self._fault        = True
                    self.heater_output = 0.0
                    self._q.put({"type": EVT_FAULT, "temp": self.temperature})
            else:
                if self.temperature >= TEMP_MIN_FAULT:
                    self._fault = False
                    self._q.put({"type": EVT_RECOVERED, "temp": self.temperature})

            self._q.put({
                "type":      EVT_TEMP,
                "temp":      self.temperature,
                "heater":    self.heater_output,
                "fault":     self._fault,
                "manual_on": manual_on,
            })

            if self._stop.wait(timeout=dt):
                break


# ---------------------------------------------------------------------------
# Instrumented production line
# ---------------------------------------------------------------------------

class InstrumentedLine(ProductionLine):
    """ProductionLine emitting stage/counter events with optional WorkOrder target."""

    def __init__(
        self,
        event_queue: queue.Queue,
        stop_event: threading.Event,
        get_delay: Callable[[], float] | None = None,
        work_order: WorkOrder | None = None,
    ) -> None:
        if work_order is not None:
            super().__init__(
                board_type=BoardType.STANDARD,
                order_number=work_order.order_number,
                order_name=work_order.name,
                part_variants=work_order.parts,
                defect_multipliers=work_order.multipliers(),
            )
            self._target: int | None = work_order.quantity
        else:
            super().__init__()
            self._target = None
        self._q         = event_queue
        self._stop      = stop_event
        self._get_delay = get_delay or (lambda: STEP_DELAY)

    def _prefix(self) -> str:
        return f"Order #{self.order_number} ({self.order_name}) · " if self.order_number else ""

    def _wait_step(self, factor: float = 1.0) -> bool:
        delay = max(0.03, self._get_delay() * factor)
        return not self._stop.wait(timeout=delay)

    def _stage(
        self,
        key: str,
        component: str,
        detail: str,
        outcome: str = "active",
        factor: float = 1.0,
    ) -> bool:
        if self._stop.is_set():
            return False
        self._q.put({
            "type":      EVT_STAGE,
            "stage":     key,
            "component": component,
            "detail":    detail,
            "outcome":   outcome,
        })
        return self._wait_step(factor)

    def _emit_bins(self) -> None:
        self._q.put({
            "type": EVT_BINS,
            "bins": {n: len(self.bins[n]) for n in self.COMPONENT_NAMES},
        })

    def _refill_bins(self) -> None:
        for name in self.COMPONENT_NAMES:
            label = name.capitalize()
            while not self.bins[name]:
                if self._stop.is_set():
                    return

                raw = self.makers[name].process()
                if not self._stage(
                    f"make_{name}",
                    name,
                    f"{self._prefix()}Step 1 · Make {label} — Creating {label} #{raw.serial}...",
                ):
                    return

                if not self._stage(
                    f"qc_{name}",
                    name,
                    f"{self._prefix()}Step 2 · Part QC — Inspecting {label} #{raw.serial} for defects...",
                ):
                    return

                inspected = self.qcs[name].process(raw)
                if inspected is None:
                    reason = raw.defect_reason or f"Defective {name} failed part inspection"
                    self._q.put({
                        "type":         EVT_REJECTED,
                        "kind":         "part",
                        "order_number": self.order_number,
                        "order_name":   self.order_name if self.order_number else "Standard Run",
                        "item":         f"{label} #{raw.serial}",
                        "station":      f"Part QC · {label}",
                        "reason":       reason,
                    })
                    if not self._stage(
                        f"qc_{name}",
                        "reject",
                        f"REJECTED · {label} #{raw.serial} failed Part QC ({reason}) — making replacement.",
                        outcome="reject",
                        factor=1.15,
                    ):
                        return
                else:
                    self.bins[name].append(inspected)
                    self._emit_bins()
                    count = len(self.bins[name])
                    if not self._stage(
                        f"bin_{name}",
                        name,
                        f"Step 3 · Ready Bin — {label} #{raw.serial} passed QC ({count} waiting for assembly).",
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
                f"{self._prefix()}Step 4 · Assembly — Combining Deck #{parts['deck'].serial}, "
                f"Trucks #{parts['trucks'].serial}, Wheels #{parts['wheels'].serial}, "
                f"Bearings #{parts['bearings'].serial} into Skateboard #{board.serial}..."
            ),
        ):
            return None

        if not self._stage(
            "final_qc",
            "skateboard",
            f"{self._prefix()}Step 5 · Final QC — Inspecting assembled Skateboard #{board.serial}...",
        ):
            return None

        board_ok = self.final_qc.process(board)
        if board_ok is None:
            reason = board.defect_reason or "Assembly defect detected during final inspection"
            self._q.put({
                "type":         EVT_REJECTED,
                "kind":         "board",
                "order_number": self.order_number,
                "order_name":   self.order_name if self.order_number else "Standard Run",
                "item":         f"Skateboard #{board.serial}",
                "station":      "Final QC",
                "reason":       reason,
            })
            self._stage(
                "final_qc",
                "reject",
                f"REJECTED · Skateboard #{board.serial} failed Final QC ({reason}) — discarded.",
                outcome="reject",
                factor=1.15,
            )
            return None

        if not self._stage(
            "packaging",
            "skateboard",
            f"{self._prefix()}Step 6 · Package — Wrapping Skateboard #{board.serial} for shipment...",
        ):
            return None

        result = self.packaging.process(board_ok)
        self._q.put({
            "type":         EVT_ASSEMBLED,
            "serial":       result.serial,
            "board":        result,
            "order_number": self.order_number,
        })

        self._stage(
            "shipped",
            "skateboard",
            f"{self._prefix()}Step 7 · Shipped — Skateboard #{result.serial} completed and shipped!",
        )
        return result

    def run_until_stopped(self) -> None:
        msg = f"RUNNING #{self.order_number}" if self.order_number else "RUNNING"
        self._q.put({"type": EVT_STATUS, "state": "running", "msg": msg})
        while not self._stop.is_set() and (self._target is None or len(self.shipped) < self._target):
            self._refill_bins()
            if self._stop.is_set():
                break
            board = self._assemble_one()
            if board is not None:
                self.shipped.append(board)
        completed = self._target is not None and len(self.shipped) >= self._target
        status_msg = (
            f"DONE #{self.order_number} · {len(self.shipped)}/{self._target}"
            if completed
            else f"STOPPED · {len(self.shipped)} shipped"
        )
        self._q.put({
            "type":  EVT_STATUS,
            "state": "running" if completed else "stopped",
            "msg":   status_msg,
        })
        self._q.put({
            "type":         EVT_STOPPED,
            "completed":    completed,
            "order_number": self.order_number,
        })


# ---------------------------------------------------------------------------
# HMI window
# ---------------------------------------------------------------------------

class HMI(tk.Tk):
    """Interactive operator dashboard for the skateboard production line."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Skateboard Production Line — Operator HMI (E10)")
        self.configure(bg=BG)
        self.geometry("1100x920")
        self.minsize(1020, 780)

        self._q                  : queue.Queue             = queue.Queue()
        self._stop_event         : threading.Event         = threading.Event()
        self._thermal_stop_event : threading.Event         = threading.Event()
        self._heater_enabled     : threading.Event         = threading.Event()
        self._heater_enabled.set()

        self._thread         : threading.Thread | None = None
        self._thermal_thread : threading.Thread | None = None
        self._speed_mult     : float                   = 1.0

        self._thermal_fault  = False
        self._current_temp   = TEMP_SETPOINT
        self._machine_state  = "Standby"
        self._influx         = InfluxDBWriter(line_tag=INFLUX_LINE)
        self._influx.start()

        self._n_assembled     = 0
        self._n_part_rej      = 0
        self._n_board_rej     = 0
        self._n_passed_qc     = 0
        self._bin_counts      = {n: 0 for n in ProductionLine.COMPONENT_NAMES}
        self._reject_records: list[dict] = []
        self._shipped_records: list[dict] = []

        self._orders: list[WorkOrder] = []
        self._pending_orders: list[WorkOrder] = []
        self._current_wo: WorkOrder | None = None
        self._order_progress: dict[int, LineData] = {}

        self._active_stage : str | None             = None
        self._stage_items  : dict[str, tuple]       = {}
        self._bin_texts    : dict[str, int]         = {}
        self._ship_text_id : int                    = 0
        self._speed_btns   : dict[float, tk.Button] = {}
        self._poll_id      : str | None             = None

        self._build_ui()
        self._poll()

    def destroy(self) -> None:
        self._stop_event.set()
        self._thermal_stop_event.set()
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
        self._build_metrics_and_controls(shell)
        self._build_work_order_bar(shell)
        self._build_thermal_panel(shell)
        self._build_pipeline_section(shell)
        self._build_rejection_log(shell)

    def _build_header(self, parent: tk.Frame) -> None:
        hdr = tk.Frame(parent, bg=BG)
        hdr.pack(fill="x", pady=(0, 6))

        left = tk.Frame(hdr, bg=BG)
        left.pack(side="left", anchor="w")
        tk.Label(
            left,
            text="MANUFACTURING CONTROL DASHBOARD · E10",
            bg=BG, fg=ACCENT, font=(FONT_UI, 8, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="Skateboard Production Line",
            bg=BG, fg=FG, font=(FONT_UI, 18, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="Makes 4 parts (deck, trucks, wheels, bearings) → checks quality → cures deck press & packages boards",
            bg=BG, fg=FG_DIM, font=(FONT_UI, 9),
        ).pack(anchor="w")

        right = tk.Frame(hdr, bg=BG)
        right.pack(side="right", anchor="ne", pady=4)

        tk.Button(
            right, text="📄  Download PDF Report",
            command=self._download_pdf_report,
            bg=INDIGO, fg="#ffffff",
            activebackground=INDIGO_HOVER, activeforeground="#ffffff",
            font=(FONT_UI, 9, "bold"),
            padx=11, pady=6, relief="flat", cursor="hand2",
        ).pack(side="left", padx=(0, 8))

        badge = tk.Frame(
            right, bg=SURFACE, padx=14, pady=7,
            highlightthickness=1, highlightbackground=BORDER,
        )
        badge.pack(side="left")
        self._status_dot = tk.Label(
            badge, text="●", bg=SURFACE, fg=AMBER, font=(FONT_UI, 11, "bold")
        )
        self._status_dot.pack(side="left", padx=(0, 7))
        self._status_var = tk.StringVar(value="IDLE")
        tk.Label(
            badge, textvariable=self._status_var,
            bg=SURFACE, fg=FG, font=(FONT_UI, 10, "bold"),
        ).pack(side="left")

    def _build_metrics_and_controls(self, parent: tk.Frame) -> None:
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(0, 8))

        self._assembled_var  = tk.StringVar(value="0")
        self._rejected_var   = tk.StringVar(value="0")
        self._reject_sub_var = tk.StringVar(value="0 parts · 0 boards")
        self._yield_var      = tk.StringVar(value="—")
        self._yield_sub_var  = tk.StringVar(value="0 / 0 QC checks passed")

        self._kpi_card(
            row, "SHIPPED BOARDS", self._assembled_var,
            tk.StringVar(value="Passed final QC & packaged"), GREEN,
        ).pack(side="left", fill="both", expand=True, padx=(0, 8))

        self._kpi_card(
            row, "TOTAL REJECTS", self._rejected_var,
            self._reject_sub_var, RED,
        ).pack(side="left", fill="both", expand=True, padx=(0, 8))

        self._kpi_card(
            row, "QC PASS RATE", self._yield_var,
            self._yield_sub_var, ACCENT,
        ).pack(side="left", fill="both", expand=True, padx=(0, 10))

        ctrl = tk.Frame(
            row, bg=SURFACE, padx=12, pady=8,
            highlightthickness=1, highlightbackground=BORDER,
        )
        ctrl.pack(side="right", fill="y")

        btn_row = tk.Frame(ctrl, bg=SURFACE)
        btn_row.pack(fill="x", pady=(0, 6))

        self._btn_start = tk.Button(
            btn_row, text="▶  Start",
            bg=GREEN, fg="#06210f",
            activebackground=GREEN_HOVER, activeforeground="#ffffff",
            disabledforeground="#3b5e47",
            font=(FONT_UI, 10, "bold"),
            width=9, pady=4, relief="flat", cursor="hand2",
            command=self._start,
        )
        self._btn_start.pack(side="left", padx=(0, 6))

        self._btn_stop = tk.Button(
            btn_row, text="■  Stop",
            bg=RED, fg="#ffffff",
            activebackground=RED_HOVER, activeforeground="#ffffff",
            disabledforeground="#8a4b4f",
            font=(FONT_UI, 10, "bold"),
            width=9, pady=4, relief="flat", cursor="hand2",
            state="disabled",
            command=self._stop_all,
        )
        self._btn_stop.pack(side="left", padx=(0, 6))

        self._btn_reset = tk.Button(
            btn_row, text="↺ Reset",
            bg=SURFACE_ALT, fg=FG,
            activebackground=BORDER_BRIGHT, activeforeground=FG,
            disabledforeground=FG_MUTED,
            font=(FONT_UI, 9, "bold"),
            width=8, pady=4, relief="flat", cursor="hand2",
            command=self._reset_all,
        )
        self._btn_reset.pack(side="left")

        spd_row = tk.Frame(ctrl, bg=SURFACE)
        spd_row.pack(fill="x")
        tk.Label(
            spd_row, text="Speed:", bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 8, "bold")
        ).pack(side="left", padx=(0, 6))

        for label, mult in SPEED_OPTIONS:
            btn = tk.Button(
                spd_row, text=label, font=(FONT_UI, 8, "bold"),
                padx=7, pady=2, relief="flat", cursor="hand2",
                command=lambda m=mult: self._set_speed(m),
            )
            btn.pack(side="left", padx=2)
            self._speed_btns[mult] = btn
        self._refresh_speed_buttons()

    def _kpi_card(
        self,
        parent: tk.Frame,
        title: str,
        value_var: tk.StringVar,
        sub_var: tk.StringVar,
        color: str,
    ) -> tk.Frame:
        card = tk.Frame(
            parent, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER
        )
        tk.Frame(card, bg=color, height=3).pack(fill="x")
        body = tk.Frame(card, bg=SURFACE, padx=12, pady=5)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=title, bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 8, "bold")).pack(anchor="w")
        tk.Label(body, textvariable=value_var, bg=SURFACE, fg=color, font=(FONT_MONO, 19, "bold")).pack(anchor="w")
        tk.Label(body, textvariable=sub_var, bg=SURFACE, fg=FG_MUTED, font=(FONT_UI, 8)).pack(anchor="w")
        return card

    def _build_work_order_bar(self, parent: tk.Frame) -> None:
        bar = tk.Frame(
            parent, bg=SURFACE, padx=12, pady=6,
            highlightthickness=1, highlightbackground=BORDER,
        )
        bar.pack(fill="x", pady=(0, 8))

        self._btn_add_wo = tk.Button(
            bar, text="+  Add Work Order",
            command=self._open_add_work_order_dialog,
            bg=GREEN, fg="#06210f",
            activebackground=GREEN_HOVER, activeforeground="#ffffff",
            font=(FONT_UI, 9, "bold"),
            padx=10, pady=3, relief="flat", cursor="hand2",
        )
        self._btn_add_wo.pack(side="left", padx=(0, 8))

        self._btn_clear_wo = tk.Button(
            bar, text="Clear Orders",
            command=self._clear_orders,
            bg=SURFACE_ALT, fg=FG_DIM,
            activebackground=BORDER_BRIGHT, activeforeground=FG,
            disabledforeground=FG_MUTED,
            font=(FONT_UI, 8, "bold"),
            padx=9, pady=3, relief="flat", cursor="hand2",
            state="disabled",
        )
        self._btn_clear_wo.pack(side="left", padx=(0, 12))

        self._wo_bar_var = tk.StringVar(
            value="Mode: Continuous run (until Stop) — click '+ Add Work Order' to queue specific batches"
        )
        tk.Label(
            bar, textvariable=self._wo_bar_var,
            bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 9), anchor="w",
        ).pack(side="left", fill="x", expand=True)

    def _build_thermal_panel(self, parent: tk.Frame) -> None:
        card = tk.Frame(
            parent, bg=SURFACE, padx=12, pady=7,
            highlightthickness=1, highlightbackground=BORDER,
        )
        card.pack(fill="x", pady=(0, 8))

        top = tk.Frame(card, bg=SURFACE)
        top.pack(fill="x", pady=(0, 5))
        tk.Label(
            top, text="DECK PRESS RESIN CURING HEATER (PID)",
            bg=SURFACE, fg=FG, font=(FONT_UI, 9, "bold"),
        ).pack(side="left")
        tk.Label(
            top,
            text=f"Setpoint: {TEMP_SETPOINT:.1f} °C  |  Fault threshold: < {TEMP_MIN_FAULT:.0f} °C (halted until recovered)",
            bg=SURFACE, fg=FG_MUTED, font=(FONT_UI, 8),
        ).pack(side="right")

        row = tk.Frame(card, bg=SURFACE)
        row.pack(fill="x")

        t_box = tk.Frame(row, bg=SURFACE_HEADER, padx=12, pady=4, highlightthickness=1, highlightbackground=BORDER)
        t_box.pack(side="left", padx=(0, 8))
        tk.Label(t_box, text="TEMPERATURE", bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_UI, 7, "bold")).pack(anchor="w")
        self._temp_var = tk.StringVar(value="—")
        self._temp_label = tk.Label(t_box, textvariable=self._temp_var, bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_MONO, 14, "bold"))
        self._temp_label.pack(anchor="w")

        h_box = tk.Frame(row, bg=SURFACE_HEADER, padx=12, pady=4, highlightthickness=1, highlightbackground=BORDER)
        h_box.pack(side="left", padx=(0, 8))
        tk.Label(h_box, text="HEATER OUTPUT", bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_UI, 7, "bold")).pack(anchor="w")
        h_sub = tk.Frame(h_box, bg=SURFACE_HEADER)
        h_sub.pack(anchor="w")
        self._heater_var = tk.StringVar(value="—")
        self._heater_label = tk.Label(h_sub, textvariable=self._heater_var, bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_MONO, 14, "bold"))
        self._heater_label.pack(side="left")
        self._heater_hw_var = tk.StringVar(value="")
        self._heater_hw_label = tk.Label(h_sub, textvariable=self._heater_hw_var, bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_UI, 8, "bold"))
        self._heater_hw_label.pack(side="left", padx=(8, 0))

        p_box = tk.Frame(row, bg=SURFACE_HEADER, padx=12, pady=4, highlightthickness=1, highlightbackground=BORDER)
        p_box.pack(side="left", padx=(0, 8))
        tk.Label(p_box, text="PID STATUS", bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_UI, 7, "bold")).pack(anchor="w")
        self._pid_var = tk.StringVar(value="IDLE")
        self._pid_label = tk.Label(p_box, textvariable=self._pid_var, bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_UI, 10, "bold"))
        self._pid_label.pack(anchor="w", pady=2)

        self._heater_btn = tk.Button(
            row, text="● HEATER ON",
            bg=GREEN, fg="#06210f",
            activebackground=GREEN_HOVER, activeforeground="#ffffff",
            font=(FONT_UI, 9, "bold"),
            width=14, pady=6, relief="flat", cursor="hand2",
            command=self._toggle_heater,
        )
        self._heater_btn.pack(side="left", padx=(0, 10))

        self._alarm_bar = tk.Frame(
            row, bg=SURFACE_HEADER, padx=10, pady=6,
            highlightthickness=1, highlightbackground=BORDER,
        )
        self._alarm_bar.pack(side="left", fill="both", expand=True)
        self._alarm_var = tk.StringVar(value="THERMAL: IDLE")
        self._alarm_label = tk.Label(
            self._alarm_bar, textvariable=self._alarm_var,
            bg=SURFACE_HEADER, fg=FG_DIM, font=(FONT_UI, 8, "bold"), anchor="w",
        )
        self._alarm_label.pack(side="left", fill="x", expand=True)
        self._reset_btn = tk.Button(
            self._alarm_bar, text="RESET ALARM",
            bg=AMBER, fg="#0f172a", activebackground="#d97706",
            font=(FONT_UI, 8, "bold"),
            padx=8, pady=2, relief="flat", cursor="hand2",
            state="disabled",
            command=self._reset_alarm,
        )
        self._reset_btn.pack(side="right", padx=(6, 0))

    def _build_pipeline_section(self, parent: tk.Frame) -> None:
        card = tk.Frame(
            parent, bg=SURFACE, padx=12, pady=8,
            highlightthickness=1, highlightbackground=BORDER,
        )
        card.pack(fill="x", pady=(0, 8))

        top = tk.Frame(card, bg=SURFACE)
        top.pack(fill="x", pady=(0, 6))
        tk.Label(top, text="LIVE PRODUCTION FLOW", bg=SURFACE, fg=FG, font=(FONT_UI, 10, "bold")).pack(side="left")

        legend = tk.Frame(top, bg=SURFACE)
        legend.pack(side="right")
        for name, col in (
            ("Deck",       COMP_COLORS["deck"]),
            ("Trucks",     COMP_COLORS["trucks"]),
            ("Wheels",     COMP_COLORS["wheels"]),
            ("Bearings",   COMP_COLORS["bearings"]),
            ("Skateboard", COMP_COLORS["skateboard"]),
            ("Rejected",   RED),
        ):
            tk.Label(legend, text="●", bg=SURFACE, fg=col, font=(FONT_UI, 9, "bold")).pack(side="left", padx=(7, 2))
            tk.Label(legend, text=name, bg=SURFACE, fg=FG_DIM, font=(FONT_UI, 8)).pack(side="left")

        banner = tk.Frame(card, bg=SURFACE_HEADER, highlightthickness=1, highlightbackground=BORDER)
        banner.pack(fill="x", pady=(0, 8))
        self._banner_stripe = tk.Frame(banner, bg=ACCENT, width=5)
        self._banner_stripe.pack(side="left", fill="y")

        self._step_var = tk.StringVar(
            value="Ready — Press Start to watch parts get made, inspected, binned, pressed, assembled, and shipped."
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
            (_X_MAKE,  "1. MAKE",      "5% defect rate"),
            (_X_QC,    "2. PART QC",   "reject bad parts"),
            (_X_BIN,   "3. READY BIN", "wait for full set"),
            (_X_ASSM,  "4. ASSEMBLY",  "4 parts -> 1 board"),
            (_X_FQC,   "5. FINAL QC",  "2% defect rate"),
            (_X_PACK,  "6. PACKAGE",   "wrap board"),
            (_X_SHIP,  "7. SHIPPED",   "done"),
        )
        for hx, title, sub in headers:
            c.create_text(hx, 14, text=title, fill=FG, font=(FONT_UI, 8, "bold"))
            c.create_text(hx, 27, text=sub, fill=FG_MUTED, font=(FONT_UI, 7))
        c.create_line(14, 37, _CW - 14, 37, fill=BORDER, width=1)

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
            pill = _rounded_rect_points(_X_LABEL - 44, y - 13, _X_LABEL + 44, y + 13, 8)
            c.create_polygon(pill, fill=SURFACE, outline=BORDER, width=1)
            c.create_oval(_X_LABEL - 35, y - 5, _X_LABEL - 25, y + 5, fill=color, outline="")
            c.create_text(_X_LABEL - 19, y, text=title, anchor="w", fill=FG, font=(FONT_UI, 9, "bold"))
            c.create_line(_X_LABEL + 44, y, _X_MAKE - 50, y, fill=BORDER, width=1, dash=(3, 3))

            stage_box(_X_MAKE, y, 100, 32, f"Make\n{title}", f"make_{name}")
            stage_box(_X_QC,   y,  96, 32, "Part QC",        f"qc_{name}")
            self._bin_texts[name] = stage_box(_X_BIN, y, 100, 32, "Bin · 0\nempty", f"bin_{name}")

            arrow(_X_MAKE + 50, y, _X_QC  - 48, y)
            arrow(_X_QC   + 48, y, _X_BIN - 50, y)
            arrow(_X_BIN  + 50, y, _X_ASSM - 52, _ASSM_IN_Y[name])

        stage_box(_X_ASSM, _CTR_Y, 104, 158, "Assembly\n\n4 Parts\n→ 1 Board", "assembly")
        stage_box(_X_FQC,  _CTR_Y, 96, 50, "Final QC\nInspect Board", "final_qc")
        stage_box(_X_PACK, _CTR_Y, 88, 50, "Package\nWrap Board",     "packaging")
        self._ship_text_id = stage_box(_X_SHIP, _CTR_Y, 80, 50, "Shipped\n0 boards", "shipped")

        arrow(_X_ASSM + 52, _CTR_Y, _X_FQC  - 48, _CTR_Y)
        arrow(_X_FQC  + 48, _CTR_Y, _X_PACK - 44, _CTR_Y)
        arrow(_X_PACK + 44, _CTR_Y, _X_SHIP - 40, _CTR_Y)

    def _build_rejection_log(self, parent: tk.Frame) -> None:
        card = tk.Frame(
            parent, bg=SURFACE, padx=12, pady=8,
            highlightthickness=1, highlightbackground=BORDER,
        )
        card.pack(fill="both", expand=True)

        hdr = tk.Frame(card, bg=SURFACE)
        hdr.pack(fill="x", pady=(0, 6))
        tk.Label(hdr, text="QUALITY REJECTION LOG", bg=SURFACE, fg=FG, font=(FONT_UI, 9, "bold")).pack(side="left")

        self._log_count_var = tk.StringVar(value="0 entries")
        tk.Label(hdr, textvariable=self._log_count_var, bg=SURFACE_ALT, fg=FG_DIM, font=(FONT_UI, 8, "bold"), padx=8, pady=2).pack(side="right")
        tk.Label(hdr, text="Every item rejected at Part QC or Final QC appears here", bg=SURFACE, fg=FG_MUTED, font=(FONT_UI, 8)).pack(side="right", padx=(0, 10))

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("HMI.Treeview", background=SURFACE_HEADER, foreground=FG, fieldbackground=SURFACE_HEADER, borderwidth=0, rowheight=23, font=(FONT_UI, 9))
        style.configure("HMI.Treeview.Heading", background=SURFACE_ALT, foreground=ACCENT, borderwidth=0, relief="flat", font=(FONT_UI, 9, "bold"), padding=(8, 4))
        style.map("HMI.Treeview", background=[("selected", "#1e3a5f")], foreground=[("selected", FG)])

        wrap = tk.Frame(card, bg=SURFACE_HEADER, highlightthickness=1, highlightbackground=BORDER)
        wrap.pack(fill="both", expand=True)

        cols = ("#", "Time", "Item", "Station", "Reason")
        self._tree = ttk.Treeview(wrap, columns=cols, show="headings", style="HMI.Treeview", height=4)
        for col, w, anc in zip(cols, (48, 86, 150, 180, 420), ("center", "center", "w", "w", "w")):
            self._tree.heading(col, text=col, anchor=anc)
            self._tree.column(col, width=w, minwidth=w, anchor=anc)
        self._tree.tag_configure("odd", background=SURFACE_HEADER)
        self._tree.tag_configure("even", background="#172236")

        sb = ttk.Scrollbar(wrap, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=sb.set)
        self._tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self._empty_log = tk.Label(
            wrap,
            text="No rejections recorded yet — all inspected parts and boards passed.",
            bg=SURFACE_HEADER, fg=FG_MUTED, font=(FONT_UI, 9, "italic"),
        )
        self._empty_log.place(relx=0.49, rely=0.58, anchor="center")

    # ------------------------------------------------------------------
    # Pipeline & KPI state helpers
    # ------------------------------------------------------------------

    def _default_box_style(self, stage: str) -> tuple[str, str, float, str]:
        if stage.startswith("bin_"):
            name = stage[4:]
            if self._bin_counts.get(name, 0) > 0:
                return SURFACE_ALT, COMP_COLORS[name], 1.8, FG
        if stage == "shipped" and self._n_assembled > 0:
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
        for key in self._stage_items:
            self._restore_stage(key)

    def _current_yield_pct(self) -> float:
        total_rej = self._n_part_rej + self._n_board_rej
        total_qc  = self._n_passed_qc + total_rej
        return round((self._n_passed_qc / total_qc) * 100.0, 1) if total_qc else 100.0

    def _update_yield_metrics(self) -> None:
        total_rej = self._n_part_rej + self._n_board_rej
        total_qc  = self._n_passed_qc + total_rej
        self._rejected_var.set(str(total_rej))
        self._reject_sub_var.set(f"{self._n_part_rej} parts · {self._n_board_rej} boards")
        if total_qc == 0:
            self._yield_var.set("—")
            self._yield_sub_var.set("0 / 0 QC checks passed")
        else:
            pct = (self._n_passed_qc / total_qc) * 100.0
            self._yield_var.set(f"{pct:.1f}%")
            self._yield_sub_var.set(f"{self._n_passed_qc} / {total_qc} QC checks passed")

    # ------------------------------------------------------------------
    # Controls & Work Orders
    # ------------------------------------------------------------------

    def _set_speed(self, mult: float) -> None:
        self._speed_mult = mult
        self._refresh_speed_buttons()

    def _refresh_speed_buttons(self) -> None:
        for mult, btn in self._speed_btns.items():
            if mult == self._speed_mult:
                btn.config(bg=ACCENT, fg="#0f172a", activebackground=ACCENT)
            else:
                btn.config(bg=SURFACE_ALT, fg=FG_DIM, activebackground=BORDER_BRIGHT)

    def _clear_run_state(self) -> None:
        self._n_assembled = 0
        self._n_part_rej  = 0
        self._n_board_rej = 0
        self._n_passed_qc = 0
        self._bin_counts  = {n: 0 for n in ProductionLine.COMPONENT_NAMES}
        self._reject_records.clear()
        self._shipped_records.clear()

        self._assembled_var.set("0")
        self._update_yield_metrics()
        self._pipe_canvas.itemconfig(self._ship_text_id, text="Shipped\n0 boards")
        self._update_bins(self._bin_counts)
        self._reset_pipeline()

        self._tree.delete(*self._tree.get_children())
        self._log_count_var.set("0 entries")
        self._empty_log.place(relx=0.49, rely=0.58, anchor="center")

    def _open_add_work_order_dialog(self) -> None:
        next_num = max((w.order_number for w in self._orders), default=0) + 1
        AddWorkOrderDialog(self, next_num, self.add_work_order)

    def add_work_order(self, wo: WorkOrder) -> None:
        """Append a work order to the queue so Start runs queued batches."""
        self._orders.append(wo)
        self._pending_orders.append(wo)
        self._order_progress[wo.order_number] = LineData(
            order_number=wo.order_number,
            name=wo.name,
            target=wo.quantity,
            parts=dict(wo.parts),
        )
        self._refresh_wo_bar()
        if not (self._thread and self._thread.is_alive()):
            self._btn_clear_wo.config(state="normal")
            self._banner_stripe.config(bg=ACCENT)
            self._step_label.config(fg=FG)
            self._step_var.set(
                f"Added Work Order #{wo.order_number} ({wo.name}, qty {wo.quantity}) — press Start to run queue."
            )

    def _clear_orders(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._orders.clear()
        self._pending_orders.clear()
        self._order_progress.clear()
        self._current_wo = None
        self._btn_clear_wo.config(state="disabled")
        self._refresh_wo_bar()

    def _refresh_wo_bar(self) -> None:
        if not self._orders:
            self._wo_bar_var.set(
                "Mode: Continuous run (until Stop) — click '+ Add Work Order' to queue specific batches"
            )
            return
        parts: list[str] = []
        if self._current_wo is not None:
            d = self._order_progress.get(self._current_wo.order_number)
            prog = f"{d.produced}/{d.target}" if d else f"0/{self._current_wo.quantity}"
            parts.append(f"Active: #{self._current_wo.order_number} {self._current_wo.name} ({prog})")
        if self._pending_orders:
            queued = ", ".join(f"#{w.order_number} {w.name} ({w.quantity})" for w in self._pending_orders)
            parts.append(f"Queued: {queued}")
        elif self._current_wo is None:
            done_summary = ", ".join(
                f"#{w.order_number} {w.name} ({self._order_progress[w.order_number].produced}/{w.quantity})"
                for w in self._orders
            )
            parts.append(f"Orders: {done_summary}")
        self._wo_bar_var.set("   |   ".join(parts))

    def _launch_next_order(self) -> None:
        if not self._pending_orders:
            self._current_wo = None
            self._machine_state = "Standby"
            self._reset_pipeline()
            self._update_start_btn()
            self._btn_reset.config(state="normal")
            self._btn_clear_wo.config(state="normal" if self._orders else "disabled")
            self._btn_stop.config(state="disabled")
            self._status_var.set(f"DONE · {self._n_assembled} shipped")
            self._status_dot.config(fg=GREEN)
            self._banner_stripe.config(bg=GREEN)
            self._step_label.config(fg=FG)
            self._step_var.set(
                f"All queued work orders complete — {self._n_assembled} skateboards shipped!"
            )
            self._refresh_wo_bar()
            return

        wo = self._pending_orders.pop(0)
        self._current_wo = wo
        d = self._order_progress[wo.order_number]
        d.produced = 0
        d.rejected = 0
        d.status = LineStatus.RUNNING
        self._refresh_wo_bar()

        line = InstrumentedLine(
            self._q,
            self._stop_event,
            get_delay=lambda: STEP_DELAY / self._speed_mult,
            work_order=wo,
        )
        self._thread = threading.Thread(target=line.run_until_stopped, daemon=True)
        self._thread.start()

    def _start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        if self._thermal_fault or self._current_temp < TEMP_MIN_FAULT:
            return

        self._clear_run_state()
        self._status_var.set("RUNNING")
        self._status_dot.config(fg=GREEN)
        self._banner_stripe.config(bg=ACCENT)
        self._step_label.config(fg=FG)
        self._step_var.set("Starting skateboard production line...")

        self._thermal_fault = False
        self._temp_var.set(f"{self._current_temp:.1f} °C")
        self._heater_var.set("60.0 %")
        self._heater_hw_var.set("HEATER OK")
        self._pid_var.set("PID ACTIVE")
        self._temp_label.config(fg=GREEN)
        self._heater_label.config(fg=ACCENT)
        self._heater_hw_label.config(fg=GREEN)
        self._pid_label.config(fg=GREEN)
        self._alarm_var.set("THERMAL STATUS: OK")
        self._alarm_bar.config(bg=SURFACE_HEADER)
        self._alarm_label.config(bg=SURFACE_HEADER, fg=GREEN)
        self._reset_btn.config(state="disabled")

        self._heater_enabled.set()
        self._heater_btn.config(text="● HEATER ON", bg=GREEN, fg="#06210f", activebackground=GREEN_HOVER)

        self._machine_state = "Productive"
        self._stop_event.clear()
        random.seed(42)

        self._btn_start.config(state="disabled")
        self._btn_reset.config(state="disabled")
        self._btn_clear_wo.config(state="disabled")
        self._btn_stop.config(state="normal")

        if self._orders:
            for wo in self._orders:
                d = self._order_progress[wo.order_number]
                d.produced = 0
                d.rejected = 0
                d.status = LineStatus.IDLE
            self._pending_orders = list(self._orders)
            self._launch_next_order()
        else:
            self._current_wo = None
            line = InstrumentedLine(
                self._q,
                self._stop_event,
                get_delay=lambda: STEP_DELAY / self._speed_mult,
            )
            self._thread = threading.Thread(target=line.run_until_stopped, daemon=True)
            self._thread.start()

        if self._thermal_thread is None or not self._thermal_thread.is_alive():
            self._thermal_stop_event.clear()
            self._thermal_thread = ThermalController(
                self._q, self._thermal_stop_event, self._heater_enabled
            )
            self._thermal_thread.start()

    def _stop_line_only(self) -> None:
        self._stop_event.set()
        self._btn_stop.config(state="disabled")

    def _stop_all(self) -> None:
        self._machine_state = "Standby"
        self._stop_event.set()
        self._thermal_stop_event.set()
        self._btn_stop.config(state="disabled")
        self._status_var.set("STOPPING...")
        self._status_dot.config(fg=AMBER)

    def _update_start_btn(self) -> None:
        prod_running = self._thread is not None and self._thread.is_alive()
        if not prod_running and not self._thermal_fault and self._current_temp >= TEMP_MIN_FAULT:
            self._btn_start.config(state="normal")
        else:
            self._btn_start.config(state="disabled")

    def _toggle_heater(self) -> None:
        if self._heater_enabled.is_set():
            self._heater_enabled.clear()
            self._heater_btn.config(text="■ HEATER OFF", bg=RED, fg="#ffffff", activebackground=RED_HOVER)
        else:
            self._heater_enabled.set()
            self._heater_btn.config(text="● HEATER ON", bg=GREEN, fg="#06210f", activebackground=GREEN_HOVER)

    def _reset_alarm(self) -> None:
        self._thermal_fault = False
        self._machine_state = "Standby"
        self._alarm_var.set("THERMAL STATUS: OK")
        self._alarm_bar.config(bg=SURFACE_HEADER)
        self._alarm_label.config(bg=SURFACE_HEADER, fg=GREEN)
        self._reset_btn.config(state="disabled")
        self._status_var.set("IDLE")
        self._status_dot.config(fg=AMBER)
        self._update_start_btn()

    def _reset_all(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._clear_run_state()
        self._current_wo = None
        if self._orders:
            for wo in self._orders:
                d = self._order_progress[wo.order_number]
                d.produced = 0
                d.rejected = 0
                d.status = LineStatus.IDLE
            self._pending_orders = list(self._orders)
        self._refresh_wo_bar()
        self._status_var.set("IDLE")
        self._status_dot.config(fg=AMBER)
        self._banner_stripe.config(bg=ACCENT)
        self._step_label.config(fg=FG)
        self._step_var.set(
            "Ready — Press Start to watch parts get made, inspected, binned, pressed, assembled, and shipped."
        )

    # ------------------------------------------------------------------
    # Thermal event handlers
    # ------------------------------------------------------------------

    def _handle_temp_event(self, evt: dict) -> None:
        temp      = evt["temp"]
        heater    = evt["heater"]
        fault     = evt["fault"]
        manual_on = evt.get("manual_on", True)

        self._current_temp = temp
        self._temp_var.set(f"{temp:.1f} °C")
        self._heater_var.set(f"{heater:.1f} %")
        self._update_start_btn()

        total_rej = self._n_part_rej + self._n_board_rej
        self._influx.push({
            "temperature":   temp,
            "heater_output": heater,
            "manual_on":     manual_on,
            "fault":         fault,
            "parts_total":   self._n_assembled,
            "rejects":       total_rej,
            "yield_pct":     self._current_yield_pct(),
            "state":         self._machine_state,
        })

        if fault:
            self._temp_label.config(fg=RED)
            self._heater_label.config(fg=RED)
            self._heater_hw_var.set("OFFLINE")
            self._heater_hw_label.config(fg=RED)
            self._pid_var.set("FAULT")
            self._pid_label.config(fg=RED)
        elif not manual_on:
            color = RED if temp < TEMP_SETPOINT - 5 else AMBER
            self._temp_label.config(fg=color)
            self._heater_label.config(fg=FG_DIM)
            self._heater_hw_var.set("HEATER OFF")
            self._heater_hw_label.config(fg=AMBER)
            self._pid_var.set("STANDBY")
            self._pid_label.config(fg=AMBER)
        elif abs(temp - TEMP_SETPOINT) <= 2.0:
            self._temp_label.config(fg=GREEN)
            self._heater_label.config(fg=ACCENT)
            self._heater_hw_var.set("HEATER OK")
            self._heater_hw_label.config(fg=GREEN)
            self._pid_var.set("PID ACTIVE")
            self._pid_label.config(fg=GREEN)
        else:
            self._temp_label.config(fg=AMBER)
            self._heater_label.config(fg=AMBER)
            self._heater_hw_var.set("HEATER OK")
            self._heater_hw_label.config(fg=AMBER)
            self._pid_var.set("ADJUSTING")
            self._pid_label.config(fg=AMBER)

    def _handle_fault_event(self, evt: dict) -> None:
        temp = evt["temp"]
        self._thermal_fault = True
        self._machine_state = "Fault"
        self._alarm_var.set(
            f"⚠ ALARM — PRESS TEMP TOO LOW: {temp:.1f} °C (< {TEMP_MIN_FAULT:.0f} °C) — Turn heater ON"
        )
        self._alarm_bar.config(bg=RED)
        self._alarm_label.config(bg=RED, fg="#ffffff")
        self._status_var.set("FAULT — TEMP LOW")
        self._status_dot.config(fg=RED)
        self._stop_line_only()

    def _handle_recovered_event(self) -> None:
        self._alarm_var.set(
            f"⚠ ALARM ACTIVE — Temp recovered >= {TEMP_MIN_FAULT:.0f} °C — press RESET ALARM"
        )
        self._reset_btn.config(state="normal")
        self._status_var.set("RECOVERED — RESET ALARM")
        self._status_dot.config(fg=AMBER)

    # ------------------------------------------------------------------
    # PDF Report export
    # ------------------------------------------------------------------

    def export_report_pdf(self, output_path: str) -> str:
        total_rej = self._n_part_rej + self._n_board_rej
        total_qc = self._n_passed_qc + total_rej
        pass_rate = round((self._n_passed_qc / total_qc) * 100.0, 1) if total_qc else 0.0
        orders = [
            self._order_progress[w.order_number]
            for w in self._orders
            if w.order_number in self._order_progress
        ]
        summary = {
            "line_status":    f"{self._status_var.get()} (Press Temp: {self._current_temp:.1f} °C)",
            "total_produced": self._n_assembled,
            "total_rejected": total_rej,
            "part_rejects":   self._n_part_rej,
            "board_rejects":  self._n_board_rej,
            "qc_passed":      self._n_passed_qc,
            "total_qc":       total_qc,
            "qc_pass_rate":   pass_rate,
            "orders":         orders,
            "rejects":        list(self._reject_records),
            "genealogy":      list(self._shipped_records),
        }
        return generate_hmi_report_pdf(output_path, summary)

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
            messagebox.showerror("PDF Export Failed", f"Could not generate PDF report:\n{exc}", parent=self)
            return
        messagebox.showinfo("Report Saved", f"Overall production report saved to:\n{path}", parent=self)

    # ------------------------------------------------------------------
    # Event pump (UI thread, every 40 ms)
    # ------------------------------------------------------------------

    def _poll(self) -> None:
        try:
            while True:
                evt = self._q.get_nowait()
                t = evt["type"]
                if t == EVT_ASSEMBLED:
                    self._n_assembled += 1
                    self._n_passed_qc += 1
                    self._assembled_var.set(str(self._n_assembled))
                    ord_num = evt.get("order_number", 0)
                    if ord_num and ord_num in self._order_progress:
                        d = self._order_progress[ord_num]
                        d.produced += 1
                        if d.target_met():
                            d.status = LineStatus.DONE
                        self._refresh_wo_bar()
                    board: Skateboard | None = evt.get("board")
                    if board is not None:
                        order_label = (
                            f"#{board.order_number} {board.order_name}".strip()
                            if board.order_number
                            else "Standard Run"
                        )
                        rec: dict = {
                            "serial":    board.serial,
                            "order":     order_label,
                            "timestamp": board.timestamp,
                        }
                        for cname in ProductionLine.COMPONENT_NAMES:
                            comp = board.components.get(cname)
                            if comp is None:
                                rec[cname] = "—"
                            elif comp.variant:
                                rec[cname] = f"{comp.variant} (#{comp.serial})"
                            else:
                                rec[cname] = f"{cname.capitalize()} #{comp.serial}"
                        self._shipped_records.append(rec)
                    unit = "board" if self._n_assembled == 1 else "boards"
                    self._pipe_canvas.itemconfig(
                        self._ship_text_id,
                        text=f"Shipped\n{self._n_assembled} {unit}",
                    )
                    self._update_yield_metrics()
                elif t == EVT_BINS:
                    prev_total = sum(self._bin_counts.values())
                    new_total  = sum(evt["bins"].values())
                    if new_total > prev_total:
                        self._n_passed_qc += new_total - prev_total
                        self._update_yield_metrics()
                    self._update_bins(evt["bins"])
                elif t == EVT_REJECTED:
                    if evt.get("kind") == "board":
                        self._n_board_rej += 1
                    else:
                        self._n_part_rej += 1
                    ord_num = evt.get("order_number", 0)
                    if ord_num and ord_num in self._order_progress:
                        self._order_progress[ord_num].rejected += 1
                    total_rej = self._n_part_rej + self._n_board_rej
                    self._update_yield_metrics()
                    self._empty_log.place_forget()
                    now_str = datetime.now().strftime("%H:%M:%S")
                    order_label = (
                        f"#{ord_num} {evt.get('order_name', '')}".strip()
                        if ord_num
                        else evt.get("order_name", "Standard Run")
                    )
                    self._reject_records.append({
                        "timestamp": now_str,
                        "order":     order_label,
                        "item":      evt["item"],
                        "station":   evt["station"],
                        "reason":    evt["reason"],
                    })
                    tag = "even" if total_rej % 2 == 0 else "odd"
                    self._tree.insert(
                        "", "end",
                        values=(total_rej, now_str, evt["item"], evt["station"], evt["reason"]),
                        tags=(tag,),
                    )
                    self._log_count_var.set(f"{total_rej} {'entry' if total_rej == 1 else 'entries'}")
                    self._tree.yview_moveto(1.0)
                elif t == EVT_STAGE:
                    self._highlight_stage(
                        evt["stage"],
                        evt["component"],
                        evt.get("detail", ""),
                        evt.get("outcome", "active"),
                    )
                elif t == EVT_STATUS:
                    if not self._thermal_fault:
                        self._status_var.set(evt["msg"])
                        self._status_dot.config(
                            fg=GREEN if evt.get("state") == "running" else AMBER
                        )
                elif t == EVT_STOPPED:
                    if self._current_wo is not None:
                        ord_num = evt.get("order_number", 0)
                        if evt.get("completed"):
                            if ord_num in self._order_progress:
                                self._order_progress[ord_num].status = LineStatus.DONE
                            self._launch_next_order()
                            continue
                        if ord_num in self._order_progress:
                            self._order_progress[ord_num].status = LineStatus.STOPPED
                        self._current_wo = None
                        self._refresh_wo_bar()
                    self._machine_state = "Fault" if self._thermal_fault else "Standby"
                    self._reset_pipeline()
                    self._update_start_btn()
                    self._btn_reset.config(state="normal")
                    self._btn_clear_wo.config(state="normal" if self._orders else "disabled")
                    self._btn_stop.config(state="disabled")
                    self._banner_stripe.config(bg=RED if self._thermal_fault else AMBER)
                    self._step_label.config(fg=FG)
                    unit = "board" if self._n_assembled == 1 else "boards"
                    rej_total = self._n_part_rej + self._n_board_rej
                    rej_unit = "item" if rej_total == 1 else "items"
                    self._step_var.set(
                        f"Production stopped — {self._n_assembled} {unit} shipped, "
                        f"{rej_total} {rej_unit} rejected."
                    )
                elif t == EVT_TEMP:
                    self._handle_temp_event(evt)
                elif t == EVT_FAULT:
                    self._handle_fault_event(evt)
                elif t == EVT_RECOVERED:
                    self._handle_recovered_event()
                elif t == EVT_HEATER_TRIPPED:
                    self._heater_btn.config(
                        text="■ HEATER OFF", bg=RED, fg="#ffffff", activebackground=RED_HOVER
                    )
        except queue.Empty:
            pass
        self._poll_id = self.after(40, self._poll)


if __name__ == "__main__":
    HMI().mainloop()
