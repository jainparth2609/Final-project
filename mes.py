"""
mes.py
======
MES data layer — tracks work-order targets, live counters, rejection log
records, and genealogy / traceability records across the entire session.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List

from prod import Skateboard
from work_orders import WorkOrder


class LineStatus(Enum):
    IDLE    = "Idle"
    RUNNING = "Running"
    DONE    = "Done"
    STOPPED = "Stopped"


@dataclass
class LineData:
    order_number: int        = 0
    name:         str        = ""
    target:       int        = 0
    produced:     int        = 0
    rejected:     int        = 0
    status:       LineStatus = LineStatus.IDLE
    parts:        Dict[str, str] = field(default_factory=dict)

    def yield_pct(self) -> float:
        total = self.produced + self.rejected
        return round(self.produced / total * 100.0, 1) if total else 0.0

    def target_met(self) -> bool:
        return self.target > 0 and self.produced >= self.target


@dataclass
class RejectRecord:
    order_number: int
    order_name:   str
    item:         str
    station:      str
    reason:       str
    kind:         str   = "part"
    timestamp:    float = field(default_factory=time.time)


class MES:
    """Thread-safe MES state written by production threads and read by UI/reports."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.lines: Dict[int, LineData] = {}
        self.archived_lines: List[LineData] = []
        self.genealogy: List[Skateboard] = []
        self.rejects: List[RejectRecord] = []
        self.qc_passed_total: int = 0

    # ── Configuration ──────────────────────────────────────────────────────

    def configure(self, work_orders: List[WorkOrder]) -> None:
        """Configure active work orders while preserving prior run history."""
        with self._lock:
            for line in self.lines.values():
                if line.produced > 0 or line.rejected > 0:
                    self.archived_lines.append(
                        LineData(
                            order_number=line.order_number,
                            name=line.name,
                            target=line.target,
                            produced=line.produced,
                            rejected=line.rejected,
                            status=line.status,
                            parts=dict(line.parts),
                        )
                    )
            self.lines = {
                wo.order_number: LineData(
                    order_number=wo.order_number,
                    name=wo.name,
                    target=wo.quantity,
                    parts=dict(wo.parts),
                )
                for wo in work_orders
            }

    def set_target(self, order_number: int, target: int) -> None:
        with self._lock:
            self.lines[order_number].target = target

    def add_order(self, work_order: WorkOrder) -> None:
        """Append a single new work order into active MES tracking."""
        with self._lock:
            self.lines[work_order.order_number] = LineData(
                order_number=work_order.order_number,
                name=work_order.name,
                target=work_order.quantity,
                parts=dict(work_order.parts),
            )

    def reset_line(self, order_number: int) -> None:
        with self._lock:
            d = self.lines[order_number]
            d.produced = 0
            d.rejected = 0
            d.status   = LineStatus.IDLE

    # ── Production thread updates ──────────────────────────────────────────

    def record_qc_pass(self) -> None:
        with self._lock:
            self.qc_passed_total += 1

    def record_produced(self, order_number: int) -> bool:
        """Increment produced count; return True when the order target is met."""
        with self._lock:
            d = self.lines[order_number]
            d.produced += 1
            if d.target_met():
                d.status = LineStatus.DONE
                return True
            return False

    def record_rejected(
        self,
        order_number: int,
        order_name: str = "",
        item: str = "",
        station: str = "",
        reason: str = "",
        kind: str = "part",
    ) -> None:
        with self._lock:
            d = self.lines[order_number]
            d.rejected += 1
            if item or station or reason:
                self.rejects.append(
                    RejectRecord(
                        order_number=order_number,
                        order_name=order_name or d.name,
                        item=item,
                        station=station,
                        reason=reason,
                        kind=kind,
                    )
                )

    def set_status(self, order_number: int, status: LineStatus) -> None:
        with self._lock:
            self.lines[order_number].status = status

    def record_genealogy(self, board: Skateboard) -> None:
        """Record a shipped skateboard and its four traced components."""
        with self._lock:
            self.genealogy.append(board)

    # ── Thread-safe reads & report snapshots ───────────────────────────────

    def data(self, order_number: int) -> LineData:
        with self._lock:
            d = self.lines[order_number]
            return LineData(
                order_number=d.order_number,
                name=d.name,
                target=d.target,
                produced=d.produced,
                rejected=d.rejected,
                status=d.status,
                parts=dict(d.parts),
            )

    def snapshot(self) -> dict:
        """Return an atomic snapshot of overall MES production to date."""
        with self._lock:
            active_orders = [
                LineData(
                    order_number=d.order_number,
                    name=d.name,
                    target=d.target,
                    produced=d.produced,
                    rejected=d.rejected,
                    status=d.status,
                    parts=dict(d.parts),
                )
                for d in self.lines.values()
            ]
            archived_orders = [
                LineData(
                    order_number=d.order_number,
                    name=d.name,
                    target=d.target,
                    produced=d.produced,
                    rejected=d.rejected,
                    status=d.status,
                    parts=dict(d.parts),
                )
                for d in self.archived_lines
            ]
            genealogy = list(self.genealogy)
            rejects   = list(self.rejects)
            qc_passed = self.qc_passed_total

        total_produced = len(genealogy)
        total_rejected = len(rejects) if rejects else sum(
            o.rejected for o in (*archived_orders, *active_orders)
        )
        part_rejects  = sum(1 for r in rejects if r.kind == "part")
        board_rejects = sum(1 for r in rejects if r.kind == "board")
        total_qc      = qc_passed + total_rejected
        qc_pass_rate  = round((qc_passed / total_qc) * 100.0, 1) if total_qc else 0.0

        return {
            "total_produced":  total_produced,
            "total_rejected":  total_rejected,
            "part_rejects":    part_rejects,
            "board_rejects":   board_rejects,
            "qc_passed":       qc_passed,
            "total_qc":        total_qc,
            "qc_pass_rate":    qc_pass_rate,
            "archived_orders": archived_orders,
            "active_orders":   active_orders,
            "rejects":         rejects,
            "genealogy":       genealogy,
        }
