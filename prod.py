"""
prod.py
=======
Simulate a skateboard manufacturing production line in Python.

Concepts demonstrated:
- Dataclasses for plain data (components, skateboards)
- Enums for fixed sets of states
- Abstract base classes (ABCs) for a common station interface
- Composition: a ProductionLine is built from Stations
- Queues to pass work between stations
- Simple statistics / quality control with realistic defect reasons
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from enum import Enum, auto
from typing import Deque, Dict, Iterable, List, Optional


# ---------------------------------------------------------------------------
# 1. Domain model: what *is* a skateboard?
# ---------------------------------------------------------------------------

class Quality(Enum):
    """Quality grade assigned by inspection stations."""
    OK = auto()
    DEFECTIVE = auto()


@dataclass
class Component:
    """A part that goes into a skateboard (deck, trucks, wheels, bearings)."""
    name: str
    serial: int
    quality: Quality = Quality.OK
    defect_reason: str = ""


@dataclass
class Skateboard:
    """Finished or in-progress skateboard: a composition of components."""
    serial: int
    deck: Optional[Component] = None
    trucks: Optional[Component] = None
    wheels: Optional[Component] = None
    bearings: Optional[Component] = None
    quality: Quality = Quality.OK
    defect_reason: str = ""
    packaged: bool = False

    def is_complete(self) -> bool:
        """Has every component been installed?"""
        return all((self.deck, self.trucks, self.wheels, self.bearings))


# ---------------------------------------------------------------------------
# 2. Stations: each step on the line is its own class
# ---------------------------------------------------------------------------

class Station(ABC):
    """Abstract base for any station on the line.

    Every concrete station must implement `process`, which takes one item
    from its input and returns the (possibly transformed) item, or None
    if the item should be discarded (e.g., failed QC).
    """

    def __init__(self, name: str, defect_rate: float = 0.0) -> None:
        self.name = name
        self.defect_rate = defect_rate
        self.processed = 0
        self.rejected = 0

    @abstractmethod
    def process(self, item):
        ...

    def _maybe_defect(self, reasons: Iterable[str]) -> tuple[Quality, str]:
        """Helper: simulate manufacturing variance with a specific defect reason."""
        if random.random() < self.defect_rate:
            return Quality.DEFECTIVE, random.choice(tuple(reasons))
        return Quality.OK, ""

    def log(self, message: str) -> None:
        print(f"[{self.name:<18}] {message}")


class ComponentMaker(Station):
    """Manufactures one type of skateboard component."""

    COMPONENT_REASONS = {
        "deck":     ("Warped deck", "Cracked laminate", "Incorrect deck length"),
        "trucks":   ("Loose truck geometry", "Bent hanger", "Damaged mounting hole"),
        "wheels":   ("Out-of-round wheel", "Urethane tread crack", "Incorrect durometer"),
        "bearings": ("Bearing corrosion", "Excessive bearing play", "Damaged seal"),
    }

    def __init__(self, component_name: str, defect_rate: float = 0.05) -> None:
        super().__init__(name=f"Make {component_name}", defect_rate=defect_rate)
        self.component_name = component_name
        self._counter = 0

    def process(self, _ignored=None) -> Component:
        self._counter += 1
        self.processed += 1
        quality, reason = self._maybe_defect(self.COMPONENT_REASONS[self.component_name])
        part = Component(
            name=self.component_name,
            serial=self._counter,
            quality=quality,
            defect_reason=reason,
        )
        self.log(f"produced {part.name}#{part.serial} -> {part.quality.name}")
        return part


class QualityControl(Station):
    """Discards defective components before they reach assembly."""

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
    """Combines four good components into a single skateboard."""

    ASSEMBLY_REASONS = (
        "Truck misalignment",
        "Wheel mounting fault",
        "Loose bearing fit",
    )

    def __init__(self, defect_rate: float = 0.02) -> None:
        super().__init__(name="Assembly", defect_rate=defect_rate)
        self._counter = 0

    def process(self, parts: Dict[str, Component]) -> Skateboard:
        self._counter += 1
        self.processed += 1
        quality, reason = self._maybe_defect(self.ASSEMBLY_REASONS)
        board = Skateboard(
            serial=self._counter,
            deck=parts["deck"],
            trucks=parts["trucks"],
            wheels=parts["wheels"],
            bearings=parts["bearings"],
            quality=quality,
            defect_reason=reason,
        )
        self.log(f"assembled Skateboard#{board.serial} -> {board.quality.name}")
        return board


class FinalInspection(Station):
    """Final QC: a skateboard must be complete *and* non-defective."""

    def process(self, board: Skateboard) -> Optional[Skateboard]:
        self.processed += 1
        if not board.is_complete():
            board.quality = Quality.DEFECTIVE
            board.defect_reason = "Incomplete skateboard assembly"
        if board.quality is Quality.DEFECTIVE:
            self.rejected += 1
            reason = board.defect_reason or "Assembly defect"
            self.log(f"REJECT Skateboard#{board.serial} ({reason})")
            return None
        self.log(f"pass   Skateboard#{board.serial}")
        return board


class Packaging(Station):
    """Wraps the finished skateboard — the last step before shipping."""

    def __init__(self) -> None:
        super().__init__(name="Packaging")

    def process(self, board: Skateboard) -> Skateboard:
        self.processed += 1
        board.packaged = True
        self.log(f"packaged Skateboard#{board.serial}")
        return board


# ---------------------------------------------------------------------------
# 3. The production line: orchestrates the stations
# ---------------------------------------------------------------------------

class ProductionLine:
    """Runs the whole skateboard line for a target number of boards."""

    COMPONENT_NAMES = ("deck", "trucks", "wheels", "bearings")

    def __init__(self) -> None:
        self.makers = {n: ComponentMaker(n) for n in self.COMPONENT_NAMES}
        self.qcs = {n: QualityControl(name=f"QC {n}") for n in self.COMPONENT_NAMES}
        self.bins: Dict[str, Deque[Component]] = {
            n: deque() for n in self.COMPONENT_NAMES
        }
        self.assembly = AssemblyStation()
        self.final_qc = FinalInspection(name="Final QC")
        self.packaging = Packaging()
        self.shipped: List[Skateboard] = []

    # -- internal helpers ----------------------------------------------------

    def _refill_bins(self) -> None:
        """Make + inspect components until each bin has at least one."""
        for name in self.COMPONENT_NAMES:
            while not self.bins[name]:
                raw = self.makers[name].process()
                inspected = self.qcs[name].process(raw)
                if inspected is not None:
                    self.bins[name].append(inspected)

    def _assemble_one(self) -> Optional[Skateboard]:
        parts = {n: self.bins[n].popleft() for n in self.COMPONENT_NAMES}
        board = self.assembly.process(parts)
        board = self.final_qc.process(board)
        if board is None:
            return None
        return self.packaging.process(board)

    # -- public API ----------------------------------------------------------

    def run(self, target: int) -> None:
        """Produce `target` shippable skateboards."""
        print(f"\n=== Starting skateboard production: target = {target} boards ===\n")
        while len(self.shipped) < target:
            self._refill_bins()
            board = self._assemble_one()
            if board is not None:
                self.shipped.append(board)
        self._report()

    def _report(self) -> None:
        print("\n=== Production report ===")
        all_stations: list[Station] = [
            *self.makers.values(),
            *self.qcs.values(),
            self.assembly,
            self.final_qc,
            self.packaging,
        ]
        for s in all_stations:
            print(
                f"{s.name:<18} processed={s.processed:<4} rejected={s.rejected}"
            )
        print(f"\nShipped skateboards: {len(self.shipped)}")


# ---------------------------------------------------------------------------
# 4. Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    random.seed(42)  # reproducible classroom output
    ProductionLine().run(target=5)
