"""Backend logic for the skateboard manufacturing production line."""

from __future__ import annotations

import random
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Callable, Deque, Dict, Iterable, Optional


class Quality(Enum):
    OK = auto()
    DEFECTIVE = auto()


class MachineState(Enum):
    IDLE = auto()
    RUNNING = auto()
    STOPPED = auto()
    FAULTED = auto()


@dataclass
class Component:
    name: str
    serial: int
    quality: Quality = Quality.OK
    defect_reason: str = ""


@dataclass
class Skateboard:
    serial: int
    deck: Optional[Component] = None
    trucks: Optional[Component] = None
    wheels: Optional[Component] = None
    bearings: Optional[Component] = None
    quality: Quality = Quality.OK
    defect_reason: str = ""
    packaged: bool = False

    def is_complete(self) -> bool:
        return all((self.deck, self.trucks, self.wheels, self.bearings))


@dataclass
class RejectRecord:
    item: str
    station: str
    reason: str


class Station(ABC):
    def __init__(self, name: str, defect_rate: float = 0.0) -> None:
        self.name = name
        self.defect_rate = defect_rate
        self.processed = 0
        self.rejected = 0

    @abstractmethod
    def process(self, item):
        raise NotImplementedError

    def maybe_defect(self, reasons: Iterable[str]) -> tuple[Quality, str]:
        if random.random() < self.defect_rate:
            return Quality.DEFECTIVE, random.choice(tuple(reasons))
        return Quality.OK, ""

    def log(self, message: str) -> None:
        print(f"[{self.name:<20}] {message}")


class ComponentMaker(Station):
    COMPONENT_REASON = {
        "deck": ("Warped deck", "Cracked deck", "Incorrect deck length"),
        "trucks": ("Loose truck geometry", "Bent truck hanger", "Damaged mounting hole"),
        "wheels": ("Out-of-round wheel", "Wheel tread crack", "Incorrect wheel hardness"),
        "bearings": ("Bearing corrosion", "Excessive bearing clearance", "Bearing seal damage"),
    }

    def __init__(self, component_name: str, defect_rate: float = 0.055) -> None:
        super().__init__(f"Make {component_name}", defect_rate)
        self.component_name = component_name
        self._counter = 0

    def process(self, _ignored=None) -> Component:
        self._counter += 1
        self.processed += 1
        quality, reason = self.maybe_defect(self.COMPONENT_REASON[self.component_name])
        component = Component(self.component_name, self._counter, quality, reason)
        self.log(
            f"produced {component.name}#{component.serial}"
            f" -> {component.quality.name}"
        )
        return component


class ComponentQualityControl(Station):
    def process(self, item: Component) -> Optional[Component]:
        self.processed += 1
        if item.quality is Quality.DEFECTIVE:
            self.rejected += 1
            self.log(f"REJECT {item.name}#{item.serial}: {item.defect_reason}")
            return None
        self.log(f"pass {item.name}#{item.serial}")
        return item


class AssemblyStation(Station):
    def __init__(self, defect_rate: float = 0.025) -> None:
        super().__init__("Assembly", defect_rate)
        self._counter = 0

    def process(self, parts: Dict[str, Component]) -> Skateboard:
        self._counter += 1
        self.processed += 1
        quality, reason = self.maybe_defect(
            ("Truck misalignment", "Wheel mounting fault", "Loose bearing fit")
        )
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
    def __init__(self, name: str = "Final QC", defect_rate: float = 0.0) -> None:
        super().__init__(name, defect_rate)

    def process(self, board: Skateboard) -> Optional[Skateboard]:
        self.processed += 1
        if not board.is_complete():
            board.quality = Quality.DEFECTIVE
            board.defect_reason = "Incomplete skateboard assembly"
        if board.quality is Quality.DEFECTIVE:
            self.rejected += 1
            self.log(f"REJECT Skateboard#{board.serial}: {board.defect_reason}")
            return None
        self.log(f"pass Skateboard#{board.serial}")
        return board


class Packaging(Station):
    def process(self, board: Skateboard) -> Skateboard:
        self.processed += 1
        board.packaged = True
        self.log(f"packaged Skateboard#{board.serial}")
        return board


class InfluxWriter:
    """Optional InfluxDB v2 line-protocol writer."""

    def __init__(
        self,
        url: str = "http://localhost:8086",
        token: str = "skateboard-super-secret-token",
        org: str = "skateboard",
        bucket: str = "production",
    ) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.org = org
        self.bucket = bucket

    def write(self, measurement: str, fields: Dict[str, float], tags: Optional[Dict[str, str]] = None) -> bool:
        tag_text = ""
        if tags:
            tag_text = "," + ",".join(
                f"{key}={str(value).replace(' ', '\\ ')}"
                for key, value in tags.items()
            )
        field_text = ",".join(
            f"{key}={value}" if isinstance(value, (int, float))
            else f"{key}=\"{value}\""
            for key, value in fields.items()
        )
        body = f"{measurement}{tag_text} {field_text}".encode("utf-8")
        endpoint = (
            f"{self.url}/api/v2/write?org={self.org}"
            f"&bucket={self.bucket}&precision=s"
        )
        request = urllib.request.Request(
            endpoint,
            data=body,
            headers={
                "Authorization": f"Token {self.token}",
                "Content-Type": "text/plain",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=1.0) as response:
                return 200 <= response.status < 300
        except (urllib.error.URLError, TimeoutError, OSError):
            return False


class ProductionLine:
    COMPONENT_NAMES = ("deck", "trucks", "wheels", "bearings")

    def __init__(
        self,
        stop_event: Optional[threading.Event] = None,
        on_event: Optional[Callable[[dict], None]] = None,
        influx: Optional[InfluxWriter] = None,
        stage_delay: float = 0.35,
    ) -> None:
        self.stop_event = stop_event or threading.Event()
        self.on_event = on_event or (lambda _event: None)
        self.influx = influx
        self.stage_delay = stage_delay
        self.state = MachineState.IDLE
        self.temperature = 24.0
        self.makers = {
            name: ComponentMaker(name)
            for name in self.COMPONENT_NAMES
        }
        self.qcs = {
            name: ComponentQualityControl(f"QC {name}")
            for name in self.COMPONENT_NAMES
        }
        self.bins: Dict[str, Deque[Component]] = {
            name: deque() for name in self.COMPONENT_NAMES
        }
        self.assembly = AssemblyStation()
        self.final_qc = FinalInspection("Final QC")
        self.packaging = Packaging("Packaging")
        self.shipped: list[Skateboard] = []
        self.rejects: list[RejectRecord] = []

    def emit(self, event_type: str, **values) -> None:
        event = {"type": event_type, **values}
        self.on_event(event)

    def stage(self, key: str, component: str) -> bool:
        if self.stop_event.is_set():
            return False
        self.emit("stage", stage=key, component=component)
        time.sleep(self.stage_delay)
        return not self.stop_event.is_set()

    def refill_bins(self) -> bool:
        for name in self.COMPONENT_NAMES:
            while not self.bins[name]:
                if not self.stage(f"make_{name}", name):
                    return False
                raw = self.makers[name].process()

                if not self.stage(f"qc_{name}", name):
                    return False
                inspected = self.qcs[name].process(raw)

                if inspected is None:
                    record = RejectRecord(
                        item=f"{name.capitalize()} #{raw.serial}",
                        station=f"QC - {name}",
                        reason=raw.defect_reason,
                    )
                    self.rejects.append(record)
                    self.emit("rejected", item=record.item, station=record.station, reason=record.reason)
                    self.write_metrics()
                else:
                    if not self.stage(f"bin_{name}", name):
                        return False
                    self.bins[name].append(inspected)
        return True

    def assemble_one(self) -> Optional[Skateboard]:
        if not self.stage("assembly", "skateboard"):
            return None
        parts = {name: self.bins[name].popleft() for name in self.COMPONENT_NAMES}
        board = self.assembly.process(parts)

        if not self.stage("final_qc", "skateboard"):
            return None
        inspected = self.final_qc.process(board)
        if inspected is None:
            record = RejectRecord(
                item=f"Skateboard #{board.serial}",
                station="Final QC",
                reason=board.defect_reason,
            )
            self.rejects.append(record)
            self.emit("rejected", item=record.item, station=record.station, reason=record.reason)
            self.write_metrics()
            return None

        if not self.stage("packaging", "skateboard"):
            return None
        board = self.packaging.process(inspected)

        if not self.stage("shipped", "skateboard"):
            return board
        self.shipped.append(board)
        self.emit("assembled", serial=board.serial)
        self.write_metrics()
        return board

    def write_metrics(self) -> None:
        if self.influx is None:
            return
        self.temperature = max(20.0, min(42.0, self.temperature + random.uniform(-0.35, 0.35)))
        state_value = {
            MachineState.IDLE: 0.0,
            MachineState.RUNNING: 1.0,
            MachineState.STOPPED: 2.0,
            MachineState.FAULTED: 3.0,
        }[self.state]
        self.influx.write(
            "machine",
            {
                "state": state_value,
                "parts_produced": float(len(self.shipped)),
                "rejects": float(len(self.rejects)),
                "temperature": float(self.temperature),
            },
        )

    def run_until_stopped(self) -> None:
        self.state = MachineState.RUNNING
        self.emit("status", msg="● Running")
        self.write_metrics()
        while not self.stop_event.is_set():
            if not self.refill_bins():
                break
            self.assemble_one()

        self.state = MachineState.STOPPED
        self.emit("status", msg=f"■ Stopped — {len(self.shipped)} skateboards shipped")
        self.write_metrics()
        self.emit("stopped")

    def report(self) -> None:
        print("\n=== Skateboard Production Report ===")
        stations = [
            *self.makers.values(),
            *self.qcs.values(),
            self.assembly,
            self.final_qc,
            self.packaging,
        ]
        for station in stations:
            print(
                f"{station.name:<20} processed={station.processed:<4}"
                f" rejected={station.rejected}"
            )
        print(f"Shipped skateboards: {len(self.shipped)}")
        print(f"Reject records: {len(self.rejects)}")


if __name__ == "__main__":
    random.seed(42)
    line = ProductionLine(stage_delay=0.05)
    line.stop_event.clear()
    timer = threading.Timer(2.0, line.stop_event.set)
    timer.start()
    line.run_until_stopped()
    timer.join()
    line.report()
