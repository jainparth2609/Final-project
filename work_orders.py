"""
work_orders.py
==============
Work-order configuration for the Skateboard MES: the component variant
catalog (deck, trucks, wheels, bearings), the WorkOrder record, and JSON
persistence for saved part combinations ("recipes") in wo_presets.json.
"""

from __future__ import annotations

import json
import os
import tkinter as tk
from dataclasses import dataclass, field
from tkinter import messagebox, simpledialog, ttk
from typing import Callable, Dict, List

COMPONENT_NAMES: tuple = ("deck", "trucks", "wheels", "bearings")

# Base defect rate for each component before applying the variant multiplier.
BASE_DEFECT_RATE: Dict[str, float] = {
    "deck":     0.05,
    "trucks":   0.08,
    "wheels":   0.05,
    "bearings": 0.05,
}

# Variant catalog: component -> { variant label -> defect-rate multiplier }.
# Lower multiplier = tighter manufacturing tolerance (fewer QC rejects).
PART_CATALOG: Dict[str, Dict[str, float]] = {
    "deck": {
        "Standard Maple Deck":   1.0,
        "Pro 7-Ply Canadian":    0.5,
        "Carbon Composite Deck": 0.3,
    },
    "trucks": {
        "Standard Cast Trucks":  1.0,
        "Forged Hollow Trucks":  0.4,
        "Titanium Pro Trucks":   0.2,
    },
    "wheels": {
        "Street 99A Wheels":     1.0,
        "Pro Urethane 101A":     0.5,
        "Cruiser Soft 78A":      0.7,
    },
    "bearings": {
        "ABEC-5 Steel":          1.0,
        "ABEC-7 Precision":      0.5,
        "Ceramic Pro":           0.2,
    },
}

DEFAULT_PARTS: Dict[str, str] = {
    "deck":     "Standard Maple Deck",
    "trucks":   "Standard Cast Trucks",
    "wheels":   "Street 99A Wheels",
    "bearings": "ABEC-5 Steel",
}

PRESETS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wo_presets.json")

_BUILTIN_PRESETS: Dict[str, Dict[str, str]] = {
    "Street Complete": dict(DEFAULT_PARTS),
    "Pro Park Setup": {
        "deck":     "Pro 7-Ply Canadian",
        "trucks":   "Forged Hollow Trucks",
        "wheels":   "Pro Urethane 101A",
        "bearings": "ABEC-7 Precision",
    },
    "Carbon Elite Setup": {
        "deck":     "Carbon Composite Deck",
        "trucks":   "Titanium Pro Trucks",
        "wheels":   "Pro Urethane 101A",
        "bearings": "Ceramic Pro",
    },
}


@dataclass
class WorkOrder:
    """One configured skateboard work order in the MES queue."""

    order_number: int
    name:         str
    quantity:     int
    parts:        Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PARTS))

    def part(self, component: str) -> str:
        return self.parts.get(component, DEFAULT_PARTS[component])

    def defect_multiplier(self, component: str) -> float:
        variant = self.part(component)
        return PART_CATALOG[component].get(variant, 1.0)

    def multipliers(self) -> Dict[str, float]:
        return {c: self.defect_multiplier(c) for c in COMPONENT_NAMES}

    def parts_summary(self) -> str:
        return "  |  ".join(f"{c.capitalize()}: {self.part(c)}" for c in COMPONENT_NAMES)


# ---------------------------------------------------------------------------
# Saved combinations ("recipes") — persisted to disk as JSON
# ---------------------------------------------------------------------------

def load_presets() -> Dict[str, Dict[str, str]]:
    """Built-in skateboard setups overlaid with user-saved JSON recipes."""
    presets = dict(_BUILTIN_PRESETS)
    if os.path.exists(PRESETS_FILE):
        try:
            with open(PRESETS_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                presets.update(data)
        except (OSError, json.JSONDecodeError):
            pass
    return presets


def save_preset(name: str, parts: Dict[str, str]) -> None:
    presets = load_presets()
    presets[name] = {c: parts.get(c, DEFAULT_PARTS[c]) for c in COMPONENT_NAMES}
    with open(PRESETS_FILE, "w", encoding="utf-8") as fh:
        json.dump(presets, fh, indent=2)


def delete_preset(name: str) -> None:
    presets = load_presets()
    if name in presets:
        del presets[name]
        with open(PRESETS_FILE, "w", encoding="utf-8") as fh:
            json.dump(presets, fh, indent=2)


def default_work_orders() -> List[WorkOrder]:
    """Starting work-order queue shown on first launch."""
    presets = load_presets()
    return [
        WorkOrder(1, "Street Complete",    5, dict(presets.get("Street Complete", DEFAULT_PARTS))),
        WorkOrder(2, "Pro Park Setup",     5, dict(presets.get("Pro Park Setup", DEFAULT_PARTS))),
        WorkOrder(3, "Carbon Elite Setup", 5, dict(presets.get("Carbon Elite Setup", DEFAULT_PARTS))),
    ]


# ---------------------------------------------------------------------------
# Shared UI dialog to add a single work order (used by hmi.py & mes_hmi.py)
# ---------------------------------------------------------------------------

class AddWorkOrderDialog(tk.Toplevel):
    """Modal dialog to configure and append a single skateboard work order."""

    _BG      = "#0f172a"
    _SURFACE = "#1e293b"
    _HDR     = "#131c2e"
    _BORDER  = "#334155"
    _FG      = "#f1f5f9"
    _DIM     = "#94a3b8"
    _ACCENT  = "#38bdf8"
    _GREEN   = "#22c55e"
    _AMBER   = "#f59e0b"
    _COMP_COLORS = {
        "deck":     "#38bdf8",
        "trucks":   "#a855f7",
        "wheels":   "#22c55e",
        "bearings": "#fb7185",
    }

    def __init__(
        self,
        parent: tk.Widget,
        order_number: int,
        on_add: Callable[[WorkOrder], None],
    ) -> None:
        super().__init__(parent)
        self.title(f"Add Work Order #{order_number}")
        self.configure(bg=self._BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self._order_number = order_number
        self._on_add = on_add

        self._name_var = tk.StringVar(value=f"Order {order_number}")
        self._qty_var  = tk.StringVar(value="5")
        self._preset_var = tk.StringVar(value="Street Complete")
        self._part_vars: Dict[str, tk.StringVar] = {
            c: tk.StringVar(value=DEFAULT_PARTS[c]) for c in COMPONENT_NAMES
        }

        self._build()
        self.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", lambda _e: self.destroy())

    def _build(self) -> None:
        shell = tk.Frame(self, bg=self._BG, padx=18, pady=14)
        shell.pack(fill="both", expand=True)

        tk.Label(
            shell, text=f"ADD WORK ORDER #{self._order_number}",
            bg=self._BG, fg=self._ACCENT, font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w")
        tk.Label(
            shell, text="Configure batch name, target skateboard quantity, and part variants.",
            bg=self._BG, fg=self._DIM, font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(1, 10))

        # Quick recipe preset selector
        preset_card = tk.Frame(
            shell, bg=self._SURFACE, padx=10, pady=8,
            highlightthickness=1, highlightbackground=self._BORDER,
        )
        preset_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            preset_card, text="Recipe Preset:",
            bg=self._SURFACE, fg=self._DIM, font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=(0, 6))
        self._preset_box = ttk.Combobox(
            preset_card, textvariable=self._preset_var, width=20, state="readonly",
            values=sorted(load_presets().keys()), font=("Segoe UI", 9),
        )
        self._preset_box.pack(side="left", padx=(0, 6))
        self._preset_box.bind("<<ComboboxSelected>>", lambda _e: self._load_preset())
        tk.Button(
            preset_card, text="Apply", command=self._load_preset,
            bg=self._ACCENT, fg="#0f172a", font=("Segoe UI", 8, "bold"),
            padx=8, pady=2, relief="flat", cursor="hand2",
        ).pack(side="left", padx=(0, 4))
        tk.Button(
            preset_card, text="Save As…", command=self._save_preset,
            bg=self._AMBER, fg="#0f172a", font=("Segoe UI", 8, "bold"),
            padx=8, pady=2, relief="flat", cursor="hand2",
        ).pack(side="left")

        # Order Name & Quantity
        meta_card = tk.Frame(
            shell, bg=self._SURFACE, padx=12, pady=10,
            highlightthickness=1, highlightbackground=self._BORDER,
        )
        meta_card.pack(fill="x", pady=(0, 10))

        tk.Label(
            meta_card, text="Order Name", bg=self._SURFACE, fg=self._DIM,
            font=("Segoe UI", 8, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 10))
        tk.Label(
            meta_card, text="Quantity (boards)", bg=self._SURFACE, fg=self._DIM,
            font=("Segoe UI", 8, "bold"),
        ).grid(row=0, column=1, sticky="w")

        self._name_entry = tk.Entry(
            meta_card, textvariable=self._name_var, width=26,
            bg=self._HDR, fg=self._FG, insertbackground=self._FG,
            relief="flat", highlightthickness=1, highlightbackground=self._BORDER,
            font=("Segoe UI", 9),
        )
        self._name_entry.grid(row=1, column=0, sticky="ew", padx=(0, 10), pady=(3, 0), ipady=4)
        self._name_entry.focus_set()

        tk.Spinbox(
            meta_card, from_=1, to=500, width=8, textvariable=self._qty_var,
            bg=self._HDR, fg=self._FG, buttonbackground=self._SURFACE,
            justify="center", font=("Consolas", 10),
        ).grid(row=1, column=1, sticky="w", pady=(3, 0), ipady=2)

        # Component variant selectors
        parts_card = tk.Frame(
            shell, bg=self._SURFACE, padx=12, pady=10,
            highlightthickness=1, highlightbackground=self._BORDER,
        )
        parts_card.pack(fill="x", pady=(0, 12))
        tk.Label(
            parts_card, text="COMPONENT VARIANTS", bg=self._SURFACE, fg=self._DIM,
            font=("Segoe UI", 8, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        for idx, comp in enumerate(COMPONENT_NAMES, start=1):
            lbl_row = tk.Frame(parts_card, bg=self._SURFACE)
            lbl_row.grid(row=idx, column=0, sticky="w", padx=(0, 12), pady=3)
            tk.Label(
                lbl_row, text="●", bg=self._SURFACE, fg=self._COMP_COLORS[comp],
                font=("Segoe UI", 9, "bold"),
            ).pack(side="left", padx=(0, 5))
            tk.Label(
                lbl_row, text=comp.capitalize(), bg=self._SURFACE, fg=self._FG,
                font=("Segoe UI", 9, "bold"),
            ).pack(side="left")

            ttk.Combobox(
                parts_card, textvariable=self._part_vars[comp], width=25, state="readonly",
                values=list(PART_CATALOG[comp].keys()), font=("Segoe UI", 9),
            ).grid(row=idx, column=1, sticky="ew", pady=3)

        # Buttons
        btns = tk.Frame(shell, bg=self._BG)
        btns.pack(fill="x")
        tk.Button(
            btns, text="Cancel", command=self.destroy,
            bg=self._SURFACE, fg=self._FG, font=("Segoe UI", 9, "bold"),
            width=10, pady=5, relief="flat", cursor="hand2",
        ).pack(side="right")
        tk.Button(
            btns, text="+ Add Work Order", command=self._submit,
            bg=self._GREEN, fg="#06210f", font=("Segoe UI", 9, "bold"),
            padx=14, pady=5, relief="flat", cursor="hand2",
        ).pack(side="right", padx=(0, 8))

    def _load_preset(self) -> None:
        preset_name = self._preset_var.get()
        parts = load_presets().get(preset_name)
        if not parts:
            return
        for comp, var in self._part_vars.items():
            var.set(parts.get(comp, DEFAULT_PARTS[comp]))
        cur_name = self._name_var.get().strip()
        if not cur_name or cur_name.startswith("Order ") or cur_name in load_presets():
            self._name_var.set(preset_name)

    def _save_preset(self) -> None:
        name = simpledialog.askstring(
            "Save recipe preset",
            'Name for this skateboard parts recipe\n(e.g. "Park Pro Setup"):',
            parent=self,
        )
        if not name or not name.strip():
            return
        clean_name = name.strip()
        save_preset(clean_name, {c: v.get() for c, v in self._part_vars.items()})
        self._preset_box.configure(values=sorted(load_presets().keys()))
        self._preset_var.set(clean_name)

    def _submit(self) -> None:
        name = self._name_var.get().strip() or f"Order {self._order_number}"
        try:
            qty = int(self._qty_var.get())
        except ValueError:
            qty = 0
        if qty <= 0:
            messagebox.showerror(
                "Invalid quantity",
                "Please enter a positive integer quantity (1 or more).",
                parent=self,
            )
            return
        parts = {c: v.get() for c, v in self._part_vars.items()}
        wo = WorkOrder(self._order_number, name, qty, parts)
        self._on_add(wo)
        self.destroy()
