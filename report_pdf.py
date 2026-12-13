"""
report_pdf.py
=============
Generates formatted PDF reports summarizing overall skateboard production
recorded so far (from either `mes_hmi.py` or `hmi.py`).
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import datetime
from typing import Any, Dict, Iterable, List, Sequence

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from prod import COMPONENT_NAMES

_NAVY   = colors.HexColor("#0f172a")
_SLATE  = colors.HexColor("#1e293b")
_ACCENT = colors.HexColor("#0284c7")
_BORDER = colors.HexColor("#cbd5e1")
_STRIPE = colors.HexColor("#f8fafc")
_MUTED  = colors.HexColor("#475569")
_GREEN  = colors.HexColor("#15803d")
_RED    = colors.HexColor("#b91c1c")


def _styles() -> Dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "eyebrow": ParagraphStyle(
            "Eyebrow", parent=base["Normal"],
            fontName="Helvetica-Bold", fontSize=8.5, textColor=_ACCENT, spaceAfter=2,
        ),
        "title": ParagraphStyle(
            "Title", parent=base["Heading1"],
            fontName="Helvetica-Bold", fontSize=18, textColor=_NAVY, spaceAfter=4,
        ),
        "meta": ParagraphStyle(
            "Meta", parent=base["Normal"],
            fontName="Helvetica", fontSize=9, textColor=_MUTED, spaceAfter=10,
        ),
        "h2": ParagraphStyle(
            "H2", parent=base["Heading2"],
            fontName="Helvetica-Bold", fontSize=12, textColor=_SLATE,
            spaceBefore=12, spaceAfter=6,
        ),
        "cell": ParagraphStyle(
            "Cell", parent=base["Normal"],
            fontName="Helvetica", fontSize=8, leading=10, textColor=_NAVY,
        ),
        "cell_bold": ParagraphStyle(
            "CellBold", parent=base["Normal"],
            fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=_NAVY,
        ),
        "empty": ParagraphStyle(
            "Empty", parent=base["Normal"],
            fontName="Helvetica-Oblique", fontSize=9, textColor=_MUTED,
            spaceBefore=4, spaceAfter=8,
        ),
    }


def _styled_table(
    rows: List[List[Any]],
    col_widths: Sequence[float],
    header_bg: colors.Color = _SLATE,
) -> Table:
    tbl = Table(rows, colWidths=list(col_widths), repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, 0),  header_bg),
        ("TEXTCOLOR",     (0, 0), (-1, 0),  colors.white),
        ("FONTNAME",      (0, 0), (-1, 0),  "Helvetica-Bold"),
        ("FONTSIZE",      (0, 0), (-1, 0),  8.5),
        ("BOTTOMPADDING", (0, 0), (-1, 0),  6),
        ("TOPPADDING",    (0, 0), (-1, 0),  6),
        ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, _STRIPE]),
        ("GRID",          (0, 0), (-1, -1), 0.5, _BORDER),
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING",   (0, 0), (-1, -1), 6),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 6),
        ("TOPPADDING",    (0, 1), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 4),
    ]))
    return tbl


def _fmt_ts(ts: Any) -> str:
    if isinstance(ts, str):
        return ts
    if isinstance(ts, (int, float)) and ts > 0:
        return time.strftime("%H:%M:%S", time.localtime(ts))
    return "—"


def _build_pdf(
    output_path: str,
    mode_label: str,
    line_status: str,
    total_produced: int,
    total_rejected: int,
    part_rejects: int,
    board_rejects: int,
    qc_passed: int,
    total_qc: int,
    qc_pass_rate: float,
    orders: Iterable[Any],
    rejects: List[Dict[str, Any]],
    genealogy: List[Dict[str, Any]],
) -> str:
    st = _styles()
    doc = SimpleDocTemplate(
        output_path,
        pagesize=A4,
        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,
        topMargin=1.5 * cm,
        bottomMargin=1.5 * cm,
        title="Skateboard Production Line — Overall Production Report",
    )

    story: List[Any] = []
    story.append(Paragraph("SKATEBOARD MANUFACTURING · PRODUCTION REPORT", st["eyebrow"]))
    story.append(Paragraph("Overall Production Summary", st["title"]))
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    story.append(Paragraph(
        f"Generated: {now_str} &nbsp;|&nbsp; Mode: {mode_label} &nbsp;|&nbsp; Status: {line_status}",
        st["meta"],
    ))
    story.append(HRFlowable(width="100%", thickness=1, color=_ACCENT, spaceAfter=10))

    # ── 1. Executive KPI Summary ───────────────────────────────────────────
    story.append(Paragraph("1. Overall Production Metrics (Up to Now)", st["h2"]))
    pass_rate_text = f"{qc_pass_rate:.1f}%" if total_qc else "—"
    kpi_rows = [
        ["Shipped Skateboards", "Total Rejects", "QC Checks Passed", "Overall QC Pass Rate"],
        [
            Paragraph(f"<b>{total_produced}</b>", st["cell_bold"]),
            Paragraph(f"<b>{total_rejected}</b> ({part_rejects} parts, {board_rejects} boards)", st["cell"]),
            Paragraph(f"<b>{qc_passed}</b> / {total_qc}", st["cell"]),
            Paragraph(f"<b>{pass_rate_text}</b>", st["cell_bold"]),
        ],
    ]
    story.append(_styled_table(kpi_rows, [4.0 * cm, 5.5 * cm, 4.2 * cm, 4.3 * cm]))

    # ── 2. Work Orders Summary (MES mode) ──────────────────────────────────
    order_list = list(orders)
    if order_list:
        story.append(Paragraph("2. Work Orders Breakdown", st["h2"]))
        wo_rows: List[List[Any]] = [[
            "Order #", "Order Name", "Status", "Target", "Produced", "Rejected", "Yield", "Selected Parts",
        ]]
        for o in order_list:
            parts_txt = ", ".join(
                f"{c.capitalize()}: {o.parts.get(c, '—')}" for c in COMPONENT_NAMES
            )
            status_val = o.status.value if hasattr(o.status, "value") else str(o.status)
            yield_val = f"{o.yield_pct():.1f}%" if (o.produced + o.rejected) else "—"
            wo_rows.append([
                Paragraph(str(o.order_number), st["cell"]),
                Paragraph(o.name, st["cell_bold"]),
                Paragraph(status_val, st["cell"]),
                Paragraph(str(o.target), st["cell"]),
                Paragraph(str(o.produced), st["cell"]),
                Paragraph(str(o.rejected), st["cell"]),
                Paragraph(yield_val, st["cell"]),
                Paragraph(parts_txt, st["cell"]),
            ])
        story.append(_styled_table(
            wo_rows,
            [1.4 * cm, 2.7 * cm, 1.6 * cm, 1.3 * cm, 1.6 * cm, 1.5 * cm, 1.4 * cm, 6.5 * cm],
        ))

    # ── 3. Quality Rejections ──────────────────────────────────────────────
    sec_num = 3 if order_list else 2
    story.append(Paragraph(f"{sec_num}. Quality Rejections Summary & Log", st["h2"]))
    if not rejects:
        story.append(Paragraph("No rejections recorded up to report generation.", st["empty"]))
    else:
        station_counts = Counter(r["station"] for r in rejects)
        summary_rows: List[List[Any]] = [["Inspection Station", "Reject Count", "Share of Rejects"]]
        for station, cnt in station_counts.most_common():
            share = cnt / len(rejects) * 100.0
            summary_rows.append([
                Paragraph(station, st["cell"]),
                Paragraph(str(cnt), st["cell_bold"]),
                Paragraph(f"{share:.1f}%", st["cell"]),
            ])
        story.append(_styled_table(summary_rows, [8.0 * cm, 4.5 * cm, 5.5 * cm]))
        story.append(Spacer(1, 8))

        rej_rows: List[List[Any]] = [["#", "Time", "Order", "Item", "Station", "Defect Reason"]]
        for idx, r in enumerate(rejects, start=1):
            rej_rows.append([
                Paragraph(str(idx), st["cell"]),
                Paragraph(_fmt_ts(r.get("timestamp")), st["cell"]),
                Paragraph(r.get("order", "—"), st["cell"]),
                Paragraph(r.get("item", "—"), st["cell_bold"]),
                Paragraph(r.get("station", "—"), st["cell"]),
                Paragraph(r.get("reason", "—"), st["cell"]),
            ])
        story.append(_styled_table(
            rej_rows,
            [1.0 * cm, 1.9 * cm, 3.0 * cm, 3.0 * cm, 3.4 * cm, 5.7 * cm],
            header_bg=_RED,
        ))

    # ── 4. Shipped Skateboards Genealogy / Traceability ────────────────────
    sec_num += 1
    story.append(Paragraph(f"{sec_num}. Shipped Skateboards & Traceability", st["h2"]))
    if not genealogy:
        story.append(Paragraph("No skateboards shipped up to report generation.", st["empty"]))
    else:
        gen_rows: List[List[Any]] = [[
            "Board #", "Order", "Time", "Deck", "Trucks", "Wheels", "Bearings",
        ]]
        for g in genealogy:
            gen_rows.append([
                Paragraph(f"#{g['serial']}", st["cell_bold"]),
                Paragraph(g.get("order", "—"), st["cell"]),
                Paragraph(_fmt_ts(g.get("timestamp")), st["cell"]),
                Paragraph(g.get("deck", "—"), st["cell"]),
                Paragraph(g.get("trucks", "—"), st["cell"]),
                Paragraph(g.get("wheels", "—"), st["cell"]),
                Paragraph(g.get("bearings", "—"), st["cell"]),
            ])
        story.append(_styled_table(
            gen_rows,
            [1.5 * cm, 2.7 * cm, 1.8 * cm, 3.0 * cm, 3.0 * cm, 3.0 * cm, 3.0 * cm],
            header_bg=_GREEN,
        ))

    doc.build(story)
    return output_path


def generate_mes_report_pdf(
    output_path: str,
    snapshot: Dict[str, Any],
    line_status: str = "Idle",
) -> str:
    """Build a PDF report from an `MES.snapshot()` dictionary."""
    orders = [*snapshot.get("archived_orders", []), *snapshot.get("active_orders", [])]
    rejects = [
        {
            "timestamp": r.timestamp,
            "order":     f"#{r.order_number} {r.order_name}".strip(),
            "item":      r.item,
            "station":   r.station,
            "reason":    r.reason,
        }
        for r in snapshot.get("rejects", [])
    ]

    genealogy = []
    for board in snapshot.get("genealogy", []):
        row: Dict[str, Any] = {
            "serial":    board.serial,
            "order":     f"#{board.order_number} {board.order_name}".strip() if board.order_number else (board.order_name or "Standard"),
            "timestamp": board.timestamp,
        }
        for cname in COMPONENT_NAMES:
            comp = board.components.get(cname)
            if comp is None:
                row[cname] = "—"
            else:
                variant = comp.variant or cname.capitalize()
                row[cname] = f"{variant}\n(#{comp.serial}, {comp.machine})"
        genealogy.append(row)

    return _build_pdf(
        output_path=output_path,
        mode_label="MES Queue",
        line_status=line_status,
        total_produced=snapshot["total_produced"],
        total_rejected=snapshot["total_rejected"],
        part_rejects=snapshot["part_rejects"],
        board_rejects=snapshot["board_rejects"],
        qc_passed=snapshot["qc_passed"],
        total_qc=snapshot["total_qc"],
        qc_pass_rate=snapshot["qc_pass_rate"],
        orders=orders,
        rejects=rejects,
        genealogy=genealogy,
    )


def generate_hmi_report_pdf(output_path: str, summary: Dict[str, Any]) -> str:
    """Build a PDF report from the standalone `hmi.py` session state."""
    return _build_pdf(
        output_path=output_path,
        mode_label="Standard Operator HMI",
        line_status=summary.get("line_status", "Idle"),
        total_produced=summary["total_produced"],
        total_rejected=summary["total_rejected"],
        part_rejects=summary["part_rejects"],
        board_rejects=summary["board_rejects"],
        qc_passed=summary["qc_passed"],
        total_qc=summary["total_qc"],
        qc_pass_rate=summary["qc_pass_rate"],
        orders=summary.get("orders", []),
        rejects=summary.get("rejects", []),
        genealogy=summary.get("genealogy", []),
    )
