"""
prod.py
=======
Skateboard production line. Supports variants that share the same four
components (deck, trucks, wheels, bearings) with configurable part grades
and full component/board traceability:

  BoardType.STANDARD  — standard setup (higher trucks defect rate: 8 %)
  BoardType.PRO       — pro setup      (lower  trucks defect rate: 2 %)

Backward-compatible with hmi.py:
  - ProductionLine.COMPONENT_NAMES is a class attribute
  - ProductionLine() works with zero arguments
  - AssemblyStation.process(parts) works with defaults
"""

from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Deque, Dict, Iterable, List, Optional, Tuple


# ---------------------------------------------------------------------------
# 1. Domain model
# ---------------------------------------------------------------------------

class Quality(Enum):
    OK        = auto()
    DEFECTIVE = auto()


class BoardType(Enum):
    STANDARD = "Standard"
    PRO      = "Pro"


COMPONENT_NAMES: Tuple[str, ...] = ("deck", "trucks", "wheels", "bearings")

TRUCKS_DEFECT_RATE: Dict[BoardType, float] = {
    BoardType.STANDARD: 0.08,
    BoardType.PRO:      0.02,
}


@dataclass
class Component:
    name:          str
    serial:        int
    quality:       Quality = Quality.OK
    defect_reason: str     = ""
    # Traceability — part variant, producing machine ID, and UNIX timestamp.
    variant:       str     = ""
    machine:       str     = ""
    timestamp:     float   = field(default_factory=time.time)


@dataclass
class Skateboard:
    serial:        int
    board_type:    BoardType            = BoardType.STANDARD
    components:    Dict[str, Component] = field(default_factory=dict)
    quality:       Quality              = Quality.OK
    defect_reason: str                  = ""
    packaged:      bool                 = False
    # Traceability — work order metadata and UNIX timestamp.
    order_number:  int                  = 0
    order_name:    str                  = ""
    timestamp:     float                = field(default_factory=time.time)

    def is_complete(self) -> bool:
        return all(self.components.get(n) for n in COMPONENT_NAMES)


# ---------------------------------------------------------------------------
# 2. Stations
# ---------------------------------------------------------------------------

class Station(ABC):
    def __init__(self, name: str, defect_rate: float = 0.0) -> None:
        self.name        = name
        self.defect_rate = defect_rate
        self.processed   = 0
        self.rejected    = 0

    @abstractmethod
    def process(self, item):
        ...

    def _maybe_defect(self, reasons: Iterable[str]) -> tuple[Quality, str]:
        if random.random() < self.defect_rate:
            return Quality.DEFECTIVE, random.choice(tuple(reasons))
        return Quality.OK, ""

    def log(self, message: str) -> None:
        print(f"[{self.name:<20}] {message}")


class ComponentMaker(Station):
    COMPONENT_REASONS = {
        "deck":     ("Warped deck", "Cracked laminate", "Incorrect deck length"),
        "trucks":   ("Loose truck geometry", "Bent hanger", "Damaged mounting hole"),
        "wheels":   ("Out-of-round wheel", "Urethane tread crack", "Incorrect durometer"),
        "bearings": ("Bearing corrosion", "Excessive bearing play", "Damaged seal"),
    }

    def __init__(
        self,
        component_name: str,
        defect_rate: float = 0.05,
        variant: str = "",
        machine_id: str = "",
    ) -> None:
        super().__init__(name=f"Make {component_name}", defect_rate=defect_rate)
        self.component_name = component_name
        self.variant        = variant
        self.machine_id     = machine_id or f"MKR-{component_name.upper()}-1"
        self._counter       = 0

    def process(self, _ignored=None) -> Component:
        self._counter += 1
        self.processed += 1
        quality, reason = self._maybe_defect(self.COMPONENT_REASONS[self.component_name])
        part = Component(
            name=self.component_name,
            serial=self._counter,
            quality=quality,
            defect_reason=reason,
            variant=self.variant,
            machine=self.machine_id,
            timestamp=time.time(),
        )
        self.log(f"produced {part.name}#{part.serial} -> {part.quality.name}")
        return part


class QualityControl(Station):
    def process(self, item: Component) -> Optional[Component]:
        self.processed += 1
        if item.quality is Quality.DEFECTIVE:
            self.rejected += 1
            reason = item.defect_reason or "Defective component"
            self.log(f"REJECT {item.name}#{item.serial} ({reason})")
            return None
        self.log(f"pass   {item.name}#{item.serial}")
        return item


class AssemblyStation(Station):
    ASSEMBLY_REASONS = (
        "Truck misalignment",
        "Wheel mounting fault",
        "Loose bearing fit",
    )

    def __init__(self, defect_rate: float = 0.02) -> None:
        super().__init__(name="Assembly", defect_rate=defect_rate)
        self._counter = 0

    def process(
        self,
        parts: dict,
        board_type: BoardType = BoardType.STANDARD,
        order_number: int = 0,
        order_name: str = "",
    ) -> Skateboard:
        self._counter += 1
        self.processed += 1
        quality, reason = self._maybe_defect(self.ASSEMBLY_REASONS)
        board = Skateboard(
            serial=self._counter,
            board_type=board_type,
            components=parts,
            quality=quality,
            defect_reason=reason,
            order_number=order_number,
            order_name=order_name or board_type.value,
            timestamp=time.time(),
        )
        self.log(f"assembled {board.board_type.value} Skateboard#{board.serial} -> {board.quality.name}")
        return board


class FinalInspection(Station):
    def process(self, board: Skateboard) -> Optional[Skateboard]:
        self.processed += 1
        if not board.is_complete():
            board.quality = Quality.DEFECTIVE
            board.defect_reason = "Incomplete skateboard assembly"
        if board.quality is Quality.DEFECTIVE:
            self.rejected += 1
            reason = board.defect_reason or "Assembly defect"
            self.log(f"REJECT {board.board_type.value} Skateboard#{board.serial} ({reason})")
            return None
        self.log(f"pass   {board.board_type.value} Skateboard#{board.serial}")
        return board


class Packaging(Station):
    def __init__(self) -> None:
        super().__init__(name="Packaging")

    def process(self, board: Skateboard) -> Skateboard:
        self.processed += 1
        board.packaged = True
        self.log(f"packaged {board.board_type.value} Skateboard#{board.serial}")
        return board


# ---------------------------------------------------------------------------
# 3. Production line
# ---------------------------------------------------------------------------

class ProductionLine:
    """Orchestrates one work order's skateboard manufacturing stations."""

    COMPONENT_NAMES = COMPONENT_NAMES

    def __init__(
        self,
        board_type: BoardType = BoardType.STANDARD,
        order_number: int = 0,
        order_name: str = "",
        part_variants: Optional[Dict[str, str]] = None,
        defect_multipliers: Optional[Dict[str, float]] = None,
    ) -> None:
        self.board_type   = board_type
        self.order_number = order_number
        self.order_name   = order_name or board_type.value

        part_variants      = part_variants or {}
        defect_multipliers = defect_multipliers or {}

        trucks_rate = TRUCKS_DEFECT_RATE[board_type]
        self.makers: Dict[str, ComponentMaker] = {
            n: ComponentMaker(
                n,
                defect_rate=(trucks_rate if n == "trucks" else 0.05) * defect_multipliers.get(n, 1.0),
                variant=part_variants.get(n, ""),
                machine_id=f"MKR-{n.upper()}-{order_number or 1}",
            )
            for n in self.COMPONENT_NAMES
        }
        self.qcs: Dict[str, QualityControl] = {
            n: QualityControl(name=f"QC {n}") for n in self.COMPONENT_NAMES
        }
        self.bins: Dict[str, Deque[Component]] = {
            n: deque() for n in self.COMPONENT_NAMES
        }
        self.assembly  = AssemblyStation()
        self.final_qc  = FinalInspection(name="Final QC")
        self.packaging = Packaging()
        self.shipped:  List[Skateboard] = []

    def _refill_bins(self) -> None:
        for name in self.COMPONENT_NAMES:
            while not self.bins[name]:
                raw = self.makers[name].process()
                inspected = self.qcs[name].process(raw)
                if inspected is not None:
                    self.bins[name].append(inspected)

    def _assemble_one(self) -> Optional[Skateboard]:
        parts = {n: self.bins[n].popleft() for n in self.COMPONENT_NAMES}
        board = self.assembly.process(parts, self.board_type, self.order_number, self.order_name)
        board = self.final_qc.process(board)
        if board is None:
            return None
        return self.packaging.process(board)

    def run(self, target: int) -> None:
        print(f"\n=== {self.board_type.value} Skateboard: target = {target} ===\n")
        while len(self.shipped) < target:
            self._refill_bins()
            board = self._assemble_one()
            if board is not None:
                self.shipped.append(board)
        self._report()

    def _report(self) -> None:
        print(f"\n=== {self.board_type.value} Skateboard — Production Report ===")
        stations: List[Station] = [
            *self.makers.values(),
            *self.qcs.values(),
            self.assembly,
            self.final_qc,
            self.packaging,
        ]
        for s in stations:
            print(f"  {s.name:<20} processed={s.processed:<4} rejected={s.rejected}")
        print(f"\n  Shipped: {len(self.shipped)}")


# ---------------------------------------------------------------------------
# 4. Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    random.seed(42)
    ProductionLine(BoardType.STANDARD).run(target=5)
    random.seed(42)
    ProductionLine(BoardType.PRO).run(target=5)
