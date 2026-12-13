"""
anim.py
=======
Visual conveyor animation for the skateboard production line (`prod.py`).

Shows the line as an animated conveyor:
  - Components (deck, trucks, wheels, bearings) are spawned at Make stations
    and travel right.
  - At Part QC, defective parts fall off the belt; good ones land in their Bin.
  - When all four bins have at least one part, four components travel
    diagonally into the Assembly station.
  - An assembled skateboard leaves Assembly and rides through Final QC and
    Packaging into the Shipped tray.
  - Live counters at the bottom track made parts, rejects, and shipped boards.

Run:
    python anim.py
Writes `skateboard_production_line.gif` next to this script.
"""

from __future__ import annotations

import os
import random
from PIL import Image, ImageDraw, ImageFont

random.seed(42)

# ---------------------------------------------------------------------------
# Layout & style constants
# ---------------------------------------------------------------------------
WIDTH, HEIGHT = 960, 440
TOTAL_FRAMES = 260
FRAME_DURATION_MS = 50
SPEED = 8.0

COMPONENT_TYPES = ("deck", "trucks", "wheels", "bearings")
COLORS = {
    "deck":       "#38bdf8",
    "trucks":     "#a855f7",
    "wheels":     "#22c55e",
    "bearings":   "#fb7185",
    "skateboard": "#f59e0b",
}

BG = "#0f172a"
SURFACE = "#1e293b"
SURFACE_ALT = "#263348"
BORDER = "#475569"
LINE_COL = "#64748b"
TEXT_COL = "#f1f5f9"
MUTED_COL = "#94a3b8"
GREEN = "#22c55e"
RED = "#ef4444"

X_MAKER, X_QC, X_BIN = 105, 235, 365
X_ASSEMBLY, X_FINAL_QC, X_PACKAGING, X_SHIPPED = 525, 655, 775, 890
LANE_Y = {"deck": 100, "trucks": 168, "wheels": 236, "bearings": 304}
BOARD_Y = 202


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf")
        if bold
        else ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf")
    )
    for name in candidates:
        for path in (name, os.path.join(r"C:\Windows\Fonts", name)):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


FONT_TITLE = _load_font(22, bold=True)
FONT_STATION = _load_font(12, bold=True)
FONT_SMALL = _load_font(11, bold=True)
FONT_COUNTER = _load_font(13, bold=True)


def _draw_box(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    w: float,
    h: float,
    label: str,
    fill: str,
    outline: str = BORDER,
) -> None:
    x0, y0, x1, y1 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
    draw.rounded_rectangle((x0, y0, x1, y1), radius=8, fill=fill, outline=outline, width=2)
    draw.multiline_text(
        (cx, cy), label, fill=TEXT_COL, font=FONT_STATION, anchor="mm", align="center"
    )


def _make_background() -> Image.Image:
    """Render static conveyor track and station boxes once."""
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img)

    draw.text(
        (WIDTH / 2, 34),
        "Skateboard Production Line",
        fill=TEXT_COL,
        font=FONT_TITLE,
        anchor="mm",
    )

    for ct in COMPONENT_TYPES:
        y = LANE_Y[ct]
        draw.line((X_MAKER + 45, y, X_BIN - 38, y), fill=LINE_COL, width=2)
        draw.line((X_BIN + 38, y, X_ASSEMBLY - 55, BOARD_Y), fill=LINE_COL, width=2)

        _draw_box(draw, X_MAKER, y, 92, 42, f"Make\n{ct.capitalize()}", SURFACE_ALT, COLORS[ct])
        _draw_box(draw, X_QC, y, 74, 42, "Part QC", SURFACE)
        _draw_box(draw, X_BIN, y, 76, 42, "Bin", SURFACE)

    draw.line((X_ASSEMBLY + 55, BOARD_Y, X_SHIPPED - 48, BOARD_Y), fill=LINE_COL, width=2)

    _draw_box(draw, X_ASSEMBLY, BOARD_Y, 110, 236, "Assembly\n\n4 Parts\n-> 1 Board", SURFACE_ALT)
    _draw_box(draw, X_FINAL_QC, BOARD_Y, 86, 52, "Final\nQC", SURFACE)
    _draw_box(draw, X_PACKAGING, BOARD_Y, 82, 52, "Package", SURFACE)
    _draw_box(draw, X_SHIPPED, BOARD_Y, 96, 260, "Shipped", SURFACE, GREEN)

    return img


# ---------------------------------------------------------------------------
# Simulation state
# ---------------------------------------------------------------------------
items: list[dict] = []
bins: dict[str, int] = {ct: 0 for ct in COMPONENT_TYPES}
spawn_timers: dict[str, int] = {ct: random.randint(0, 15) for ct in COMPONENT_TYPES}
arrivals_at_assembly = 0
counters = {
    "made": {ct: 0 for ct in COMPONENT_TYPES},
    "rejected": 0,
    "shipped": 0,
}


def step_components(to_remove: list[dict]) -> None:
    """Advance every component one tick along its lane."""
    global arrivals_at_assembly
    for it in items:
        if it["kind"] != "component":
            continue
        stage = it["stage"]
        if stage == "to_qc":
            it["x"] += SPEED
            if it["x"] >= X_QC:
                it["stage"] = "falling" if it["defective"] else "to_bin"
        elif stage == "to_bin":
            it["x"] += SPEED
            if it["x"] >= X_BIN:
                bins[it["type"]] += 1
                to_remove.append(it)
        elif stage == "falling":
            it["y"] += SPEED * 1.35
            if it["y"] > HEIGHT - 50:
                counters["rejected"] += 1
                to_remove.append(it)
        elif stage == "to_assembly":
            tx, ty = X_ASSEMBLY - 40, BOARD_Y
            dx, dy = tx - it["x"], ty - it["y"]
            dist = (dx * dx + dy * dy) ** 0.5
            if dist < SPEED:
                arrivals_at_assembly += 1
                to_remove.append(it)
            else:
                it["x"] += SPEED * dx / dist
                it["y"] += SPEED * dy / dist


def step_boards(to_remove: list[dict]) -> None:
    """Advance assembled skateboards through Final QC, Packaging, and Shipped."""
    next_stage = {
        "to_final_qc":  ("to_packaging", X_FINAL_QC),
        "to_packaging": ("to_shipped",   X_PACKAGING),
        "to_shipped":   ("done",         X_SHIPPED),
    }
    for it in items:
        if it["kind"] != "skateboard":
            continue
        stage = it["stage"]
        nxt, target = next_stage[stage]
        it["x"] += SPEED
        if it["x"] >= target:
            if stage == "to_final_qc" and it.get("defective"):
                counters["rejected"] += 1
                to_remove.append(it)
            elif nxt == "done":
                counters["shipped"] += 1
                to_remove.append(it)
            else:
                it["stage"] = nxt


def maybe_spawn_components() -> None:
    for ct in COMPONENT_TYPES:
        spawn_timers[ct] -= 1
        if spawn_timers[ct] <= 0:
            counters["made"][ct] += 1
            items.append({
                "type": ct,
                "kind": "component",
                "x": float(X_MAKER),
                "y": float(LANE_Y[ct]),
                "defective": random.random() < 0.05,
                "stage": "to_qc",
            })
            spawn_timers[ct] = random.randint(22, 38)


def maybe_dispatch_assembly(frame: int) -> None:
    in_flight = sum(
        1 for i in items if i["kind"] == "component" and i["stage"] == "to_assembly"
    )
    ready = all(bins[ct] >= 1 for ct in COMPONENT_TYPES)
    if in_flight == 0 and ready and frame % 12 == 0:
        for ct in COMPONENT_TYPES:
            bins[ct] -= 1
            items.append({
                "type": ct,
                "kind": "component",
                "x": float(X_BIN),
                "y": float(LANE_Y[ct]),
                "defective": False,
                "stage": "to_assembly",
            })


def maybe_emit_board() -> None:
    global arrivals_at_assembly
    if arrivals_at_assembly >= 4:
        arrivals_at_assembly -= 4
        items.append({
            "type": "skateboard",
            "kind": "skateboard",
            "x": float(X_ASSEMBLY + 40),
            "y": float(BOARD_Y),
            "defective": random.random() < 0.02,
            "stage": "to_final_qc",
        })


def render_frame(base: Image.Image, frame: int) -> Image.Image:
    maybe_spawn_components()
    to_remove: list[dict] = []
    step_components(to_remove)
    step_boards(to_remove)
    for it in to_remove:
        if it in items:
            items.remove(it)

    maybe_dispatch_assembly(frame)
    maybe_emit_board()

    img = base.copy()
    draw = ImageDraw.Draw(img)

    # Bin stock counts and dots
    for ct in COMPONENT_TYPES:
        y = LANE_Y[ct]
        for i in range(min(bins[ct], 4)):
            cx = X_BIN - 18 + (i % 2) * 14
            cy = y + 10 - (i // 2) * 12
            draw.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=COLORS[ct], outline=BG)
        if bins[ct]:
            draw.text(
                (X_BIN, y + 29), f"x{bins[ct]}", fill=TEXT_COL, font=FONT_SMALL, anchor="mm"
            )

    # Shipped board badges inside Shipped tray
    for idx in range(counters["shipped"]):
        col, row = idx % 3, idx // 3
        sx = X_SHIPPED - 24 + col * 24
        sy = BOARD_Y - 88 + row * 24
        if sy < BOARD_Y + 115:
            draw.ellipse(
                (sx - 6, sy - 6, sx + 6, sy + 6),
                fill=COLORS["skateboard"],
                outline=BG,
            )

    # Moving items
    for it in items:
        r = 12 if it["kind"] == "skateboard" else 9
        col = RED if it["stage"] == "falling" else COLORS[it["type"]]
        x, y = it["x"], it["y"]
        draw.ellipse((x - r, y - r, x + r, y + r), fill=col, outline=BG, width=2)

    # Bottom counter bar
    m = counters["made"]
    summary = (
        f"Made:  decks {m['deck']}   trucks {m['trucks']}   "
        f"wheels {m['wheels']}   bearings {m['bearings']}      |      "
        f"Rejected: {counters['rejected']}      Shipped: {counters['shipped']}"
    )
    draw.text((WIDTH / 2, HEIGHT - 28), summary, fill=MUTED_COL, font=FONT_COUNTER, anchor="mm")
    return img


def generate_gif(out_path: str = "skateboard_production_line.gif") -> None:
    base = _make_background()
    frames = [render_frame(base, f) for f in range(TOTAL_FRAMES)]
    frames[0].save(
        out_path,
        save_all=True,
        append_images=frames[1:],
        duration=FRAME_DURATION_MS,
        loop=0,
    )
    print(f"Saved animation to {out_path}")


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skateboard_production_line.gif")
    generate_gif(out)
