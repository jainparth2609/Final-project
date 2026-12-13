"""Tkinter HMI for the skateboard production line."""

from __future__ import annotations

import os
import queue
import random
import threading
import tkinter as tk
from tkinter import ttk

from prod import InfluxWriter, ProductionLine

BG = "#17212b"
PANEL = "#22303c"
HEADER = "#101820"
ACCENT = "#35d6ed"
GREEN = "#65d46e"
RED = "#f15b64"
AMBER = "#ffb454"
FG = "#edf5f7"
FG_DIM = "#91a7b3"

COMPONENT_COLORS = {
    "deck": "#e63946",
    "trucks": "#9b59b6",
    "wheels": "#35d6ed",
    "bearings": "#65d46e",
    "skateboard": "#ffb454",
}


class HMI(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Skateboard Manufacturing Line - HMI")
        self.configure(bg=BG)
        self.resizable(False, False)

        self.events: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.stop_event.set()
        self.worker: threading.Thread | None = None
        self.assembled = 0
        self.rejected = 0
        self.active_stage: str | None = None
        self.stage_items: dict[str, tuple[int, int]] = {}
        self._build_ui()
        self._poll()

    def _build_ui(self) -> None:
        header = tk.Frame(self, bg=HEADER, pady=10)
        header.pack(fill="x")
        tk.Label(
            header,
            text="SKATEBOARD MANUFACTURING LINE",
            bg=HEADER,
            fg=ACCENT,
            font=("Courier New", 15, "bold"),
        ).pack()

        middle = tk.Frame(self, bg=BG, padx=20, pady=14)
        middle.pack(fill="x")

        self.assembled_var = tk.StringVar(value="0")
        self.rejected_var = tk.StringVar(value="0")
        self._counter_tile("Shipped Boards", self.assembled_var, GREEN, middle, 0)
        self._counter_tile("Rejected Items", self.rejected_var, RED, middle, 1)

        controls = tk.Frame(middle, bg=BG)
        controls.grid(row=0, column=2, padx=30)
        self.start_button = tk.Button(
            controls,
            text="▶  START",
            command=self.start,
            bg=GREEN,
            fg="#102010",
            activebackground="#45b65a",
            font=("Courier New", 12, "bold"),
            width=12,
            relief="flat",
        )
        self.start_button.pack(pady=5)
        self.stop_button = tk.Button(
            controls,
            text="■  STOP",
            command=self.stop,
            bg=RED,
            fg="#fff",
            activebackground="#c7424a",
            font=("Courier New", 12, "bold"),
            width=12,
            relief="flat",
            state="disabled",
        )
        self.stop_button.pack(pady=5)
        reset_button = tk.Button(
            controls,
            text="↺  RESET",
            command=self.reset,
            bg=AMBER,
            fg="#202020",
            font=("Courier New", 10, "bold"),
            width=12,
            relief="flat",
        )
        reset_button.pack(pady=5)

        self.status_var = tk.StringVar(value="■ Idle")
        tk.Label(
            self,
            textvariable=self.status_var,
            bg=BG,
            fg=AMBER,
            font=("Courier New", 10),
        ).pack(anchor="w", padx=22, pady=(0, 6))

        pipeline_frame = tk.Frame(self, bg=BG)
        pipeline_frame.pack(fill="x", padx=10)
        tk.Label(
            pipeline_frame,
            text="PRODUCTION PIPELINE",
            bg=BG,
            fg=FG_DIM,
            font=("Courier New", 9, "bold"),
        ).pack(anchor="w", padx=10, pady=(0, 3))
        self._build_pipeline(pipeline_frame)

        tk.Frame(self, bg=ACCENT, height=2).pack(fill="x")
        log_area = tk.Frame(self, bg=BG, padx=20, pady=10)
        log_area.pack(fill="both", expand=True)
        tk.Label(
            log_area,
            text="REJECTION LOG",
            bg=BG,
            fg=FG_DIM,
            font=("Courier New", 9, "bold"),
        ).pack(anchor="w", pady=(0, 4))

        style = ttk.Style(self)
        style.theme_use("default")
        style.configure(
            "HMI.Treeview",
            background=PANEL,
            foreground=FG,
            fieldbackground=PANEL,
            rowheight=22,
            font=("Courier New", 9),
        )
        style.configure(
            "HMI.Treeview.Heading",
            background=HEADER,
            foreground=ACCENT,
            font=("Courier New", 9, "bold"),
        )

        wrap = tk.Frame(log_area, bg=BG)
        wrap.pack(fill="both", expand=True)
        columns = ("Item", "Station", "Reason")
        self.tree = ttk.Treeview(
            wrap,
            columns=columns,
            show="headings",
            style="HMI.Treeview",
            height=10,
        )
        widths = (170, 190, 260)
        for column, width in zip(columns, widths):
            self.tree.heading(column, text=column)
            self.tree.column(column, width=width, anchor="w")
        scrollbar = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

    def _counter_tile(self, label, var, color, parent, column) -> None:
        tile = tk.Frame(parent, bg=PANEL, padx=22, pady=10)
        tile.grid(row=0, column=column, padx=10)
        tk.Label(
            tile, text=label, bg=PANEL, fg=FG_DIM,
            font=("Courier New", 9),
        ).pack()
        tk.Label(
            tile, textvariable=var, bg=PANEL, fg=color,
            font=("Courier New", 30, "bold"),
        ).pack()

    def _build_pipeline(self, parent: tk.Frame) -> None:
        canvas = tk.Canvas(
            parent, bg=PANEL, width=650, height=168, highlightthickness=0
        )
        canvas.pack(padx=10, pady=(0, 8))
        self.canvas = canvas
        lane_y = {"deck": 26, "trucks": 68, "wheels": 110, "bearings": 152}
        center_y = 89
        make_x, qc_x, bin_x = 50, 145, 240
        assembly_x, final_qc_x, pack_x, ship_x = 345, 435, 520, 610

        def box(cx, cy, label, key):
            x0, y0, x1, y1 = cx - 30, cy - 13, cx + 30, cy + 13
            rect = canvas.create_rectangle(
                x0, y0, x1, y1, fill=PANEL, outline=FG_DIM, width=1
            )
            text = canvas.create_text(
                cx, cy, text=label, fill=FG_DIM,
                font=("Courier New", 7, "bold"), justify="center"
            )
            self.stage_items[key] = (rect, text)

        def arrow(x1, y1, x2, y2):
            canvas.create_line(
                x1, y1, x2, y2, fill=FG_DIM, width=1,
                arrow=tk.LAST, arrowshape=(5, 7, 3)
            )

        abbreviations = {
            "deck": "DECK",
            "trucks": "TRUCK",
            "wheels": "WHEEL",
            "bearings": "BEAR",
        }
        for name, y in lane_y.items():
            abbreviation = abbreviations[name]
            box(make_x, y, f"MAKE\n{abbreviation}", f"make_{name}")
            box(qc_x, y, f"QC\n{abbreviation}", f"qc_{name}")
            box(bin_x, y, f"BIN\n{abbreviation}", f"bin_{name}")
            arrow(make_x + 30, y, qc_x - 30, y)
            arrow(qc_x + 30, y, bin_x - 30, y)
            arrow(bin_x + 30, y, assembly_x - 30, center_y)

        box(assembly_x, center_y, "ASSEMBLY", "assembly")
        box(final_qc_x, center_y, "FINAL\nQC", "final_qc")
        box(pack_x, center_y, "PACK", "packaging")
        box(ship_x, center_y, "SHIP", "shipped")
        arrow(assembly_x + 30, center_y, final_qc_x - 30, center_y)
        arrow(final_qc_x + 30, center_y, pack_x - 30, center_y)
        arrow(pack_x + 30, center_y, ship_x - 30, center_y)

    def highlight_stage(self, stage: str, component: str) -> None:
        if self.active_stage in self.stage_items:
            rect, text = self.stage_items[self.active_stage]
            self.canvas.itemconfig(rect, fill=PANEL, outline=FG_DIM)
            self.canvas.itemconfig(text, fill=FG_DIM)
        self.active_stage = stage
        if stage not in self.stage_items:
            return
        rect, text = self.stage_items[stage]
        color = COMPONENT_COLORS.get(component, ACCENT)
        self.canvas.itemconfig(rect, fill=color, outline=color)
        self.canvas.itemconfig(text, fill="#101820")

    def reset_pipeline(self) -> None:
        for rect, text in self.stage_items.values():
            self.canvas.itemconfig(rect, fill=PANEL, outline=FG_DIM)
            self.canvas.itemconfig(text, fill=FG_DIM)
        self.active_stage = None

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.assembled = 0
        self.rejected = 0
        self.assembled_var.set("0")
        self.rejected_var.set("0")
        self.tree.delete(*self.tree.get_children())
        self.status_var.set("● Running")
        self.reset_pipeline()
        self.stop_event.clear()
        random.seed()
        line = ProductionLine(
            stop_event=self.stop_event,
            on_event=self.events.put,
            influx=InfluxWriter(),
            stage_delay=0.35,
        )
        self.worker = threading.Thread(target=line.run_until_stopped, daemon=True)
        self.worker.start()
        self.start_button.config(state="disabled")
        self.stop_button.config(state="normal")

    def stop(self) -> None:
        self.stop_event.set()
        self.stop_button.config(state="disabled")

    def reset(self) -> None:
        self.stop_event.set()
        self.assembled = 0
        self.rejected = 0
        self.assembled_var.set("0")
        self.rejected_var.set("0")
        self.tree.delete(*self.tree.get_children())
        self.status_var.set("■ Reset - Idle")
        self.reset_pipeline()
        self.start_button.config(state="normal")
        self.stop_button.config(state="disabled")

    def _poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                event_type = event["type"]
                if event_type == "assembled":
                    self.assembled += 1
                    self.assembled_var.set(str(self.assembled))
                elif event_type == "rejected":
                    self.rejected += 1
                    self.rejected_var.set(str(self.rejected))
                    self.tree.insert(
                        "", "end",
                        values=(event["item"], event["station"], event["reason"]),
                    )
                    self.tree.yview_moveto(1.0)
                elif event_type == "stage":
                    self.highlight_stage(event["stage"], event["component"])
                elif event_type == "status":
                    self.status_var.set(event["msg"])
                elif event_type == "stopped":
                    self.reset_pipeline()
                    self.start_button.config(state="normal")
                    self.stop_button.config(state="disabled")
        except queue.Empty:
            pass
        self.after(50, self._poll)


if __name__ == "__main__":
    HMI().mainloop()
