"""Dimensional type system & exact unit conversions (Spec §3.2, §3.3).

Lengths use exact fixed-point micrometres (1 mm = 1_000 um, 1 m = 1_000_000 um,
1 in = 25_400 um, 1 ft = 304_800 um) so 1000mm == 1m and 1in == 25.4mm hold
with zero floating-point drift.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any


class DimKind(str, Enum):
    LENGTH = "length"
    AREA = "area"
    VOLUME = "volume"
    ANGLE = "angle"
    MASS = "mass"
    TEMPERATURE = "temperature"
    MONEY = "money"
    SCALAR = "scalar"
    POWER = "power"
    CURRENT = "current"


# Exact conversion factors to canonical base units:
# - LENGTH -> micrometres (Decimal exact)
# - AREA -> square micrometres (Decimal exact)
# - VOLUME -> cubic metres (Decimal exact)
# - ANGLE -> radians (float/Decimal)
# - MASS -> kg
# - TEMPERATURE -> K
# - MONEY -> INR (Decimal minor units)
# - SCALAR -> ratio (1% = 0.01)
# - POWER -> Watts (W)
# - CURRENT -> Amperes (A)

UNIT_TABLE: dict[str, tuple[DimKind, Decimal]] = {
    "mm": (DimKind.LENGTH, Decimal("1000")),
    "cm": (DimKind.LENGTH, Decimal("10000")),
    "m": (DimKind.LENGTH, Decimal("1000000")),
    "in": (DimKind.LENGTH, Decimal("25400")),
    "ft": (DimKind.LENGTH, Decimal("304800")),
    "mm2": (DimKind.AREA, Decimal("1000000")),
    "m2": (DimKind.AREA, Decimal("1000000000000")),
    "ft2": (DimKind.AREA, Decimal("92903040000")),  # 304800^2 exact
    "m3": (DimKind.VOLUME, Decimal("1")),
    "L": (DimKind.VOLUME, Decimal("0.001")),
    "deg": (DimKind.ANGLE, Decimal(str(math.pi)) / Decimal("180")),
    "rad": (DimKind.ANGLE, Decimal("1")),
    "kg": (DimKind.MASS, Decimal("1")),
    "K": (DimKind.TEMPERATURE, Decimal("1")),
    "INR": (DimKind.MONEY, Decimal("1")),
    "%": (DimKind.SCALAR, Decimal("0.01")),
    "kW": (DimKind.POWER, Decimal("1000")),
    "W": (DimKind.POWER, Decimal("1")),
    "A": (DimKind.CURRENT, Decimal("1")),
}

# Longest-match unit tokens for lexer
ALL_UNITS: tuple[str, ...] = tuple(
    sorted(UNIT_TABLE.keys(), key=len, reverse=True)
)

# Max extent: 100 km in micrometres to guard against overflow
MAX_LENGTH_UM = 100_000 * 1_000_000


@dataclass(frozen=True)
class Quantity:
    """Typed dimensional quantity preserving original display unit."""

    kind: DimKind
    canonical: Decimal  # um for LENGTH, um2 for AREA, m3 for VOLUME, rad for ANGLE, INR for MONEY
    display_value: Decimal
    display_unit: str

    @classmethod
    def from_literal(cls, value: Decimal | float | int | str, unit: str) -> "Quantity":
        if unit not in UNIT_TABLE:
            raise ValueError(f"Unknown unit: {unit}")
        kind, factor = UNIT_TABLE[unit]
        dec_val = Decimal(str(value))
        canonical = dec_val * factor
        if kind == DimKind.LENGTH and abs(canonical) > MAX_LENGTH_UM:
            raise OverflowError(f"Length {value}{unit} exceeds 100 km extent limit")
        return cls(kind=kind, canonical=canonical, display_value=dec_val, display_unit=unit)

    @classmethod
    def length_mm(cls, mm: Decimal | float | int) -> "Quantity":
        return cls.from_literal(mm, "mm")

    @classmethod
    def length_um(cls, um: int | Decimal, display_unit: str = "mm") -> "Quantity":
        dec_um = Decimal(um)
        _, factor = UNIT_TABLE[display_unit]
        return cls(
            kind=DimKind.LENGTH,
            canonical=dec_um,
            display_value=dec_um / factor,
            display_unit=display_unit,
        )

    @classmethod
    def area_m2(cls, m2: Decimal | float) -> "Quantity":
        return cls.from_literal(m2, "m2")

    @classmethod
    def volume_m3(cls, m3: Decimal | float) -> "Quantity":
        return cls.from_literal(m3, "m3")

    def to_mm(self) -> float:
        if self.kind != DimKind.LENGTH:
            raise TypeError(f"Expected LENGTH, got {self.kind.value}")
        return float(self.canonical / Decimal("1000"))

    def to_m(self) -> float:
        if self.kind != DimKind.LENGTH:
            raise TypeError(f"Expected LENGTH, got {self.kind.value}")
        return float(self.canonical / Decimal("1000000"))

    def to_um(self) -> int:
        if self.kind != DimKind.LENGTH:
            raise TypeError(f"Expected LENGTH, got {self.kind.value}")
        return int(self.canonical.to_integral_value())

    def to_m2(self) -> float:
        if self.kind != DimKind.AREA:
            raise TypeError(f"Expected AREA, got {self.kind.value}")
        return float(self.canonical / Decimal("1000000000000"))

    def to_m3(self) -> float:
        if self.kind != DimKind.VOLUME:
            raise TypeError(f"Expected VOLUME, got {self.kind.value}")
        return float(self.canonical)

    def to_rad(self) -> float:
        if self.kind != DimKind.ANGLE:
            raise TypeError(f"Expected ANGLE, got {self.kind.value}")
        return float(self.canonical)

    def to_deg(self) -> float:
        if self.kind != DimKind.ANGLE:
            raise TypeError(f"Expected ANGLE, got {self.kind.value}")
        return math.degrees(float(self.canonical))

    def to_inr(self) -> Decimal:
        if self.kind != DimKind.MONEY:
            raise TypeError(f"Expected MONEY, got {self.kind.value}")
        return self.canonical

    def to_scalar(self) -> float:
        if self.kind != DimKind.SCALAR:
            raise TypeError(f"Expected SCALAR, got {self.kind.value}")
        return float(self.canonical)

    def __neg__(self) -> "Quantity":
        return Quantity(
            kind=self.kind,
            canonical=-self.canonical,
            display_value=-self.display_value,
            display_unit=self.display_unit,
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Quantity):
            return False
        if self.kind != other.kind:
            return False
        return self.canonical == other.canonical

    def __lt__(self, other: "Quantity") -> bool:
        if self.kind != other.kind:
            raise TypeError(f"Cannot compare {self.kind.value} with {other.kind.value}")
        return self.canonical < other.canonical

    def __le__(self, other: "Quantity") -> bool:
        if self.kind != other.kind:
            raise TypeError(f"Cannot compare {self.kind.value} with {other.kind.value}")
        return self.canonical <= other.canonical

    def __gt__(self, other: "Quantity") -> bool:
        if self.kind != other.kind:
            raise TypeError(f"Cannot compare {self.kind.value} with {other.kind.value}")
        return self.canonical > other.canonical

    def __ge__(self, other: "Quantity") -> bool:
        if self.kind != other.kind:
            raise TypeError(f"Cannot compare {self.kind.value} with {other.kind.value}")
        return self.canonical >= other.canonical

    def add(self, other: "Quantity") -> "Quantity":
        if self.kind != other.kind:
            raise TypeError(f"Cannot add {self.kind.value} and {other.kind.value}")
        total = self.canonical + other.canonical
        _, factor = UNIT_TABLE[self.display_unit]
        return Quantity(
            kind=self.kind,
            canonical=total,
            display_value=total / factor,
            display_unit=self.display_unit,
        )

    def sub(self, other: "Quantity") -> "Quantity":
        if self.kind != other.kind:
            raise TypeError(f"Cannot subtract {other.kind.value} from {self.kind.value}")
        diff = self.canonical - other.canonical
        _, factor = UNIT_TABLE[self.display_unit]
        return Quantity(
            kind=self.kind,
            canonical=diff,
            display_value=diff / factor,
            display_unit=self.display_unit,
        )

    def mul_scalar(self, factor: Decimal) -> "Quantity":
        new_can = self.canonical * factor
        _, ufac = UNIT_TABLE[self.display_unit]
        return Quantity(
            kind=self.kind,
            canonical=new_can,
            display_value=new_can / ufac,
            display_unit=self.display_unit,
        )

    def div_scalar(self, factor: Decimal) -> "Quantity":
        if factor == 0:
            raise ZeroDivisionError("Division by zero")
        new_can = self.canonical / factor
        _, ufac = UNIT_TABLE[self.display_unit]
        return Quantity(
            kind=self.kind,
            canonical=new_can,
            display_value=new_can / ufac,
            display_unit=self.display_unit,
        )

    def mul_quantity(self, other: "Quantity") -> "Quantity":
        if self.kind == DimKind.SCALAR:
            return other.mul_scalar(self.canonical)
        if other.kind == DimKind.SCALAR:
            return self.mul_scalar(other.canonical)
        if self.kind == DimKind.LENGTH and other.kind == DimKind.LENGTH:
            um2 = self.canonical * other.canonical
            return Quantity(
                kind=DimKind.AREA,
                canonical=um2,
                display_value=um2 / Decimal("1000000000000"),
                display_unit="m2",
            )
        if self.kind == DimKind.AREA and other.kind == DimKind.LENGTH:
            m3 = (self.canonical / Decimal("1000000000000")) * (
                other.canonical / Decimal("1000000")
            )
            return Quantity(kind=DimKind.VOLUME, canonical=m3, display_value=m3, display_unit="m3")
        if self.kind == DimKind.LENGTH and other.kind == DimKind.AREA:
            return other.mul_quantity(self)
        raise TypeError(f"Unsupported multiplication: {self.kind.value} * {other.kind.value}")

    def div_quantity(self, other: "Quantity") -> Decimal | "Quantity":
        if other.canonical == 0:
            raise ZeroDivisionError("Division by zero")
        if other.kind == DimKind.SCALAR:
            return self.div_scalar(other.canonical)
        if self.kind == other.kind:
            return self.canonical / other.canonical
        if self.kind == DimKind.AREA and other.kind == DimKind.LENGTH:
            um = self.canonical / other.canonical
            return Quantity.length_um(um, "m")
        if self.kind == DimKind.VOLUME and other.kind == DimKind.AREA:
            m = self.canonical / (other.canonical / Decimal("1000000000000"))
            return Quantity.from_literal(m, "m")
        raise TypeError(f"Unsupported division: {self.kind.value} / {other.kind.value}")

    def to_ir_dict(self) -> dict[str, Any]:
        return {
            "type": self.kind.value,
            "canonical": str(self.canonical.normalize()),
            "display_value": float(self.display_value),
            "unit": self.display_unit,
        }

    def format_canonical(self) -> str:
        val = self.display_value.normalize()
        s = format(val, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        if self.display_unit == "INR":
            return f"{s} INR"
        return f"{s}{self.display_unit}"


@dataclass(frozen=True)
class Ratio:
    numerator: Decimal
    denominator: Decimal

    @property
    def factor(self) -> float:
        return float(self.numerator / self.denominator)

    def to_ir_dict(self) -> dict[str, Any]:
        return {
            "type": "ratio",
            "numerator": float(self.numerator),
            "denominator": float(self.denominator),
        }


@dataclass(frozen=True)
class RefValue:
    path: tuple[str, ...]
    resolved_id: str | None = None

    def to_ir_dict(self) -> dict[str, Any]:
        return {
            "type": "reference",
            "path": ".".join(self.path),
            "resolved_id": self.resolved_id,
        }
