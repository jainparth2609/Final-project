"""
e10/producer.py
===============
Generates live Skateboard production & Deck Press Curing Heater (PID)
telemetry and writes samples every second to InfluxDB (`bucket='factory'`).

Runs automatically inside the `table-e10` Docker container or standalone on
the host:
    python e10/producer.py

Open Grafana at http://localhost:3000 (admin / admin) to view the dashboard.
"""

from __future__ import annotations

import os
import random
import time
from datetime import datetime, timezone

from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS

# --- Connection settings (match docker-compose.yml) -----------------------

URL    = os.getenv("INFLUX_URL", "http://localhost:8086")
TOKEN  = os.getenv("INFLUX_TOKEN", "my-super-secret-token")
ORG    = os.getenv("INFLUX_ORG", "lecture")
BUCKET = os.getenv("INFLUX_BUCKET", "factory")
LINE   = os.getenv("INFLUX_LINE", "table-e10")

# --- Machine states -------------------------------------------------------

STATES        = ["Productive", "Standby", "Unscheduled Downtime"]
STATE_WEIGHTS = [0.85, 0.10, 0.05]

# --- Thermal / deck-press curing parameters -------------------------------

TEMP_SETPOINT  = 65.0   # °C — target deck laminating press resin temperature
TEMP_MIN_FAULT = 55.0   # °C — below this threshold a curing fault is declared
COOLING_RATE   = 0.30   # °C/s — passive heat loss
HEATER_GAIN    = 0.50   # °C/s — output at 100 % heater power

PID_KP, PID_KI, PID_KD = 10.0, 2.0, 0.5

TRIP_PROB      = 0.008  # periodic heater trip so Grafana shows recovery dynamics
TRIP_MIN_TICKS = 35
TRIP_MAX_TICKS = 55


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


def next_state(current: str) -> str:
    if random.random() < 0.92:
        return current
    return random.choices(STATES, weights=STATE_WEIGHTS)[0]


def connect_with_retry() -> InfluxDBClient:
    while True:
        client = InfluxDBClient(url=URL, token=TOKEN, org=ORG)
        try:
            if client.ping():
                return client
        except Exception:
            pass
        client.close()
        print(f"Waiting for InfluxDB at {URL}...")
        time.sleep(2)


def main() -> None:
    print(f"Sending skateboard telemetry to {URL} (bucket={BUCKET}, line={LINE}).")
    client    = connect_with_retry()
    write_api = client.write_api(write_options=SYNCHRONOUS)

    parts_total = 0
    rejects     = 0
    state       = "Productive"
    t           = 0

    ss_integral = COOLING_RATE / HEATER_GAIN * 100.0 / PID_KI
    pid = PIDController(
        PID_KP, PID_KI, PID_KD, TEMP_SETPOINT, initial_integral=ss_integral
    )
    temperature           = TEMP_SETPOINT
    heater_trip_remaining = 0

    try:
        while True:
            dt = 1.0

            if heater_trip_remaining > 0:
                heater_ok = False
                heater_trip_remaining -= 1
            elif random.random() < TRIP_PROB:
                heater_ok = False
                heater_trip_remaining = random.randint(TRIP_MIN_TICKS, TRIP_MAX_TICKS) - 1
            else:
                heater_ok = True

            heater_output  = pid.compute(temperature, dt)
            effective_gain = HEATER_GAIN if heater_ok else 0.0
            dT = (
                -COOLING_RATE
                + effective_gain * (heater_output / 100.0)
                + random.uniform(-0.05, 0.05)
            )
            temperature = max(-10.0, temperature + dT)
            fault = temperature < TEMP_MIN_FAULT

            state = next_state(state)
            effective_state = "Fault" if fault else state
            if state == "Productive" and not fault:
                if random.random() < 0.55:
                    parts_total += 1
                elif random.random() < 0.08:
                    rejects += 1

            total_items = parts_total + rejects
            yield_pct = round((parts_total / total_items) * 100.0, 1) if total_items else 100.0

            point = (
                Point("machine")
                .tag("line", LINE)
                .field("temperature",   float(temperature))
                .field("temp_setpoint", float(TEMP_SETPOINT))
                .field("heater_output", float(heater_output))
                .field("heater_ok",     int(heater_ok))
                .field("heater_on",     int(heater_ok))
                .field("fault",         int(fault))
                .field("parts_total",   int(parts_total))
                .field("rejects",       int(rejects))
                .field("yield_pct",     float(yield_pct))
                .field("state",         effective_state)
                .time(datetime.now(timezone.utc))
            )
            write_api.write(bucket=BUCKET, record=point)

            status = "FAULT" if fault else ("TRIP" if not heater_ok else "OK  ")
            print(
                f"t={t:5d}  T={temperature:5.2f}°C  SP={TEMP_SETPOINT:.1f}°C"
                f"  Heater={heater_output:5.1f}%  [{status}]"
                f"  boards={parts_total:4d}  rejects={rejects:3d}  state={effective_state}"
            )

            t += 1
            time.sleep(1)

    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        client.close()


if __name__ == "__main__":
    main()
