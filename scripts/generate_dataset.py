"""Generate the starting dataset in data/seed.

    uv run python scripts/generate_dataset.py          # write the files
    uv run python scripts/generate_dataset.py --check  # compare without writing

Everything is invented: brand, models, vehicles, people and dealers. The random
seed is fixed, so the same version of this script always writes the same files.

Each fault has a known root cause that moves a few specific parameters away from
their nominal range. Root causes are stored only in the resolved cases
(interventions/), never in the reports of the vehicles still to be diagnosed.

Faults are simulated: the ranges below are plausible, not measured on real cars.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from vehicle_diagnostics.domain import TechnicalParametersVector, _area_status
from vehicle_diagnostics.storage import SEED_DIR

RANDOM_SEED = 20261203
FIRST_TEST_DAY = date(2025, 1, 7)
TEST_DAYS = 400  # every inspection happens within this many days of the first one

MODELS = ["Lepus", "Sciurus", "Martes", "Lutra", "Capreolus"]
BASE_PRICE_EUR = {
    "Lepus": 15500,
    "Sciurus": 17900,
    "Martes": 22400,
    "Lutra": 26800,
    "Capreolus": 31200,
}
TECHNICIANS = [f"Technician {n:02d}" for n in range(1, 6)]
CUSTOMERS = [(f"CUST-{n:03d}", f"Customer {n:03d}") for n in range(1, 11)]
DEALERS = [f"Ferus {place}" for place in ("North", "South", "East", "West", "Centre")]

SERIAL_LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"  # no I, O, Q: easy to misread
# Real vehicle identification numbers never contain I, O or Q, so this prefix
# cannot belong to a real manufacturer.
VIN_PREFIX = "RIQ"

# (low, high, decimals) of a healthy vehicle. All inside the GREEN thresholds.
NOMINAL: dict[str, dict[str, tuple[float, float, int]]] = {
    "powertrain": {
        "engine_compression_bar": (12.3, 13.8, 2),
        "idle_rpm": (765, 835, 0),
        "throttle_response_ms": (85, 140, 0),
        "exhaust_co_ppm": (300, 470, 0),
    },
    "electrical": {
        "battery_voltage_v": (12.45, 12.8, 2),
        "battery_soh_pct": (87, 99, 0),
        "alternator_output_v": (13.85, 14.35, 2),
        "can_bus_error_count": (0, 0, 0),
    },
    "chassis": {
        "brake_pressure_bar": (104, 120, 0),
        "brake_balance_pct": (60.5, 64.5, 1),
        "steering_play_deg": (1.5, 4.5, 2),
        "suspension_drop_mm": (1.5, 7.0, 2),
    },
    "adas": {
        "headlight_alignment_mrad": (1.0, 8.5, 2),
        "abs_response_ms": (40, 74, 0),
        "ecu_fault_codes": (0, 0, 0),
        "adas_calibration_score": (96, 100, 0),
    },
}


@dataclass(frozen=True)
class Fault:
    cause: str
    area: str
    effects: dict[str, tuple[float, float, int]]  # replaces the nominal range
    actions: tuple[str, ...]
    symptoms: str


FAULTS = {
    f.cause: f
    for f in (
        Fault(
            "worn_injectors",
            "powertrain",
            {"throttle_response_ms": (205, 270, 0), "exhaust_co_ppm": (720, 920, 0)},
            ("Replace injectors",),
            "Slow throttle response and high CO.",
        ),
        Fault(
            "low_compression",
            "powertrain",
            {"engine_compression_bar": (7.5, 9.8, 2), "idle_rpm": (690, 740, 0)},
            ("Adjust valves", "Repeat compression test"),
            "Low compression and unstable idle.",
        ),
        Fault(
            "egr_fouling",
            "powertrain",
            {"idle_rpm": (955, 990, 0), "exhaust_co_ppm": (710, 880, 0)},
            ("Clean EGR valve",),
            "High idle speed and high CO.",
        ),
        Fault(
            "weak_battery",
            "electrical",
            {"battery_voltage_v": (11.2, 11.9, 2), "battery_soh_pct": (45, 68, 0)},
            ("Replace battery",),
            "Low battery voltage and health, alternator normal.",
        ),
        Fault(
            "alternator_failure",
            "electrical",
            {
                "alternator_output_v": (12.4, 13.3, 2),
                "battery_voltage_v": (11.8, 12.3, 2),
            },
            ("Replace alternator",),
            "Low charging voltage, battery health normal.",
        ),
        Fault(
            "can_bus_fault",
            "electrical",
            {"can_bus_error_count": (3, 9, 0)},
            ("Repair CAN bus wiring", "Clear error counters"),
            "Repeated CAN bus errors.",
        ),
        Fault(
            "brake_fluid_leak",
            "chassis",
            {"brake_pressure_bar": (58, 83, 0), "brake_balance_pct": (55.5, 59.5, 1)},
            ("Replace brake hose", "Bleed brake circuit"),
            "Low brake pressure, balance shifted.",
        ),
        Fault(
            "steering_rack_wear",
            "chassis",
            {"steering_play_deg": (8.5, 13.0, 2)},
            ("Replace steering rack",),
            "Excessive steering play.",
        ),
        Fault(
            "worn_dampers",
            "chassis",
            {"suspension_drop_mm": (12.5, 19.0, 2), "steering_play_deg": (5.2, 7.5, 2)},
            ("Replace dampers",),
            "Excessive suspension drop and some steering play.",
        ),
        Fault(
            "headlight_misalignment",
            "adas",
            {"headlight_alignment_mrad": (16.0, 26.0, 2)},
            ("Realign headlights",),
            "Headlights out of alignment.",
        ),
        Fault(
            "abs_sensor_failure",
            "adas",
            {"abs_response_ms": (105, 160, 0), "ecu_fault_codes": (2, 4, 0)},
            ("Replace ABS sensor", "Clear ECU fault codes"),
            "Slow ABS response with fault codes.",
        ),
        Fault(
            "adas_decalibration",
            "adas",
            {"adas_calibration_score": (60, 83, 0)},
            ("Update ADAS firmware", "Recalibrate ADAS camera"),
            "Low ADAS calibration score.",
        ),
    )
}

# One resolved case per root cause, plus a few repeated ones.
RESOLVED_CAUSES = [
    *FAULTS,
    "weak_battery",
    "weak_battery",
    "brake_fluid_leak",
    "worn_injectors",
]
# Vehicles still to be diagnosed: two per functional area.
OPEN_CAUSES = [
    "weak_battery",
    "brake_fluid_leak",
    "worn_injectors",
    "abs_sensor_failure",
    "can_bus_fault",
    "worn_dampers",
    "egr_fouling",
    "adas_decalibration",
]
MANUFACTURED_COUNT = 20
SOLD_COUNT = 16


def draw(rng: random.Random, spec: tuple[float, float, int]) -> float | int:
    low, high, decimals = spec
    return (
        rng.randint(int(low), int(high))
        if decimals == 0
        else round(rng.uniform(low, high), decimals)
    )


def parameters(rng: random.Random, fault: Fault | None = None) -> dict:
    """Draw the 16 parameters; a fault replaces the range of the ones it affects."""
    effects = fault.effects if fault else {}
    return {
        area: {
            name: draw(
                rng, effects.get(name, spec) if fault and area == fault.area else spec
            )
            for name, spec in specs.items()
        }
        for area, specs in NOMINAL.items()
    }


def expect(tp: dict, expected: dict[str, str]) -> dict:
    """Stop if the server would not give each area the expected traffic light."""
    found = {area: _area_status(area, tp[area]).status for area in NOMINAL}
    wanted = {area: expected.get(area, "GREEN") for area in NOMINAL}
    if found != wanted:
        raise ValueError(f"expected {wanted}, the server says {found}: {tp}")
    return tp


class Builder:
    def __init__(self) -> None:
        self.rng = random.Random(RANDOM_SEED)
        self.serials: set[str] = {"GRN001AA", "YLW002BB"}
        self.files: dict[str, dict] = {}

    def serial(self) -> str:
        while True:
            letters = "".join(self.rng.choices(SERIAL_LETTERS, k=3))
            tail = "".join(self.rng.choices(SERIAL_LETTERS, k=2))
            value = f"{letters}{self.rng.randint(0, 999):03d}{tail}"
            if value not in self.serials:
                self.serials.add(value)
                return value

    def report(
        self,
        folder: str,
        serial: str,
        model: str,
        status: str,
        day: date,
        tp: dict,
        notes: str,
        history: list[dict],
        passed_on: date | None = None,
    ) -> None:
        report: dict[str, Any] = {
            "vin": f"{VIN_PREFIX}{model[:3].upper()}000{serial}",
            "model": model,
            "serial_number": serial,
            "status": status,
            "inspection_date": day.isoformat(),
        }
        if passed_on:
            report["pass_date"] = passed_on.isoformat()
        report |= {
            "technician": self.rng.choice(TECHNICIANS),
            "technical_parameters": tp,
            "diagnostic_notes": notes,
            "intervention_history": history,
        }
        self.files[f"{folder}/{model}_{serial}/diagnostic_report.json"] = report

    def manufactured(self) -> None:
        sold = set(self.rng.sample(range(MANUFACTURED_COUNT), SOLD_COUNT))
        causes = RESOLVED_CAUSES + [None] * (MANUFACTURED_COUNT - len(RESOLVED_CAUSES))
        self.rng.shuffle(causes)
        for i, cause in enumerate(causes):
            model, serial = MODELS[i % len(MODELS)], self.serial()
            day = FIRST_TEST_DAY + timedelta(days=self.rng.randint(0, TEST_DAYS))
            passed_on, history = day, []
            if cause:
                fault = FAULTS[cause]
                passed_on = day + timedelta(days=self.rng.randint(1, 14))
                history = [
                    {
                        "date": passed_on.isoformat(),
                        "primary_area": fault.area,
                        "actions_taken": list(fault.actions),
                        "outcome": "PASS",
                        "technician_notes": fault.symptoms,
                    }
                ]
                self.files[f"interventions/{serial}_{fault.area}_history.json"] = {
                    "serial_number": serial,
                    "model": model,
                    "resolved_date": passed_on.isoformat(),
                    "technician": self.rng.choice(TECHNICIANS),
                    "primary_area": fault.area,
                    "root_cause": fault.cause,
                    "actions_taken": list(fault.actions),
                    "outcome": "PASS",
                    "technical_parameters_at_failure": expect(
                        parameters(self.rng, fault), {fault.area: "RED"}
                    ),
                }
            self.report(
                "manufactured",
                serial,
                model,
                "PASS",
                day,
                expect(parameters(self.rng), {}),
                "All parameters within nominal range. Vehicle approved.",
                history,
                passed_on,
            )
            self.files[f"manufactured/{model}_{serial}/sales_record.json"] = (
                self.sale(serial, model, passed_on)
                if i in sold
                else {
                    "serial_number": serial,
                    "sold": False,
                    "sale_date": None,
                    "customer_name": None,
                    "customer_id": None,
                    "sale_price_eur": None,
                    "dealer": None,
                    "warranty_years": None,
                }
            )

    def sale(self, serial: str, model: str, passed_on: date) -> dict:
        customer_id, customer_name = self.rng.choice(CUSTOMERS)
        return {
            "serial_number": serial,
            "sold": True,
            "sale_date": (
                passed_on + timedelta(days=self.rng.randint(5, 120))
            ).isoformat(),
            "customer_name": customer_name,
            "customer_id": customer_id,
            "sale_price_eur": BASE_PRICE_EUR[model] + 100 * self.rng.randint(0, 30),
            "dealer": self.rng.choice(DEALERS),
            "warranty_years": self.rng.choice([2, 3, 5]),
        }

    def in_diagnostic(self) -> None:
        for i, cause in enumerate(OPEN_CAUSES):
            fault = FAULTS[cause]
            day = FIRST_TEST_DAY + timedelta(days=TEST_DAYS + i)
            self.report(
                "diagnostic",
                self.serial(),
                MODELS[i % len(MODELS)],
                "FAIL",
                day,
                expect(parameters(self.rng, fault), {fault.area: "RED"}),
                fault.symptoms,
                [],
            )

    def special(self) -> None:
        """Two vehicles with fixed serial numbers, used by the walkthrough in docs/."""
        day = FIRST_TEST_DAY + timedelta(days=TEST_DAYS + 10)
        self.report(
            "diagnostic",
            "GRN001AA",
            "Lepus",
            "FAIL",
            day,
            expect(parameters(self.rng), {}),
            "All areas GREEN: ready for promotion.",
            [],
        )
        tp = parameters(self.rng)
        tp["chassis"].update(brake_pressure_bar=92, brake_balance_pct=57.0)
        self.report(
            "diagnostic",
            "YLW002BB",
            "Sciurus",
            "FAIL",
            day,
            expect(tp, {"chassis": "YELLOW"}),
            "Brake pressure and balance YELLOW, everything else nominal.",
            [],
        )

    def build(self) -> dict[str, str]:
        self.manufactured()
        self.in_diagnostic()
        self.special()
        for data in self.files.values():
            if "technical_parameters" in data:
                assert (
                    len(TechnicalParametersVector(data["technical_parameters"])) == 16
                )
        return {
            path: json.dumps(data, indent=2) + "\n"
            for path, data in sorted(self.files.items())
        }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate the starting dataset in data/seed."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare with the files on disk, write nothing",
    )
    args = parser.parse_args()
    files = Builder().build()

    if args.check:
        on_disk = {
            p.relative_to(SEED_DIR).as_posix(): p.read_text(encoding="utf-8")
            for p in SEED_DIR.rglob("*.json")
        }
        different = sorted(
            p for p in files.keys() | on_disk.keys() if files.get(p) != on_disk.get(p)
        )
        for path in different:
            print("different:", path)
        print(
            f"{len(files)} files expected, {len(on_disk)} on disk, {len(different)} different"
        )
        return 1 if different else 0

    if SEED_DIR.exists():
        shutil.rmtree(SEED_DIR)
    for path, text in files.items():
        target = SEED_DIR / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    print(
        f"{len(files)} files written to {SEED_DIR.relative_to(SEED_DIR.parent.parent).as_posix()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
