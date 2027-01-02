//! Exact fixed-point dimensional types and unit conversions (Spec §3.2, §3.3).
//!
//! Lengths use exact integer micrometres (`i128`):
//! 1 mm = 1_000 um, 1 m = 1_000_000 um, 1 in = 25_400 um, 1 ft = 304_800 um.

use std::fmt;

/// Maximum site coordinate extent: 100 km in micrometres.
pub const MAX_LENGTH_UM: i128 = 100_000 * 1_000_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum DimKind {
    Length,
    Area,
    Volume,
    Angle,
    Mass,
    Temperature,
    Money,
    Scalar,
    Power,
    Current,
}

impl DimKind {
    pub fn as_str(self) -> &'static str {
        match self {
            DimKind::Length => "length",
            DimKind::Area => "area",
            DimKind::Volume => "volume",
            DimKind::Angle => "angle",
            DimKind::Mass => "mass",
            DimKind::Temperature => "temperature",
            DimKind::Money => "money",
            DimKind::Scalar => "scalar",
            DimKind::Power => "power",
            DimKind::Current => "current",
        }
    }
}

/// Canonical unit descriptor.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct UnitInfo {
    pub name: &'static str,
    pub kind: DimKind,
    /// Exact integer factor to canonical base unit (for LENGTH: um, AREA: um^2).
    pub exact_factor: Option<i128>,
    /// Floating factor fallback for non-integer units (angles, volume, etc.).
    pub float_factor: f64,
}

pub const UNITS: &[UnitInfo] = &[
    UnitInfo { name: "mm2", kind: DimKind::Area, exact_factor: Some(1_000_000), float_factor: 1e6 },
    UnitInfo { name: "ft2", kind: DimKind::Area, exact_factor: Some(92_903_040_000), float_factor: 92_903_040_000.0 },
    UnitInfo { name: "INR", kind: DimKind::Money, exact_factor: Some(100), float_factor: 100.0 },
    UnitInfo { name: "deg", kind: DimKind::Angle, exact_factor: None, float_factor: std::f64::consts::PI / 180.0 },
    UnitInfo { name: "rad", kind: DimKind::Angle, exact_factor: None, float_factor: 1.0 },
    UnitInfo { name: "mm", kind: DimKind::Length, exact_factor: Some(1_000), float_factor: 1_000.0 },
    UnitInfo { name: "cm", kind: DimKind::Length, exact_factor: Some(10_000), float_factor: 10_000.0 },
    UnitInfo { name: "in", kind: DimKind::Length, exact_factor: Some(25_400), float_factor: 25_400.0 },
    UnitInfo { name: "ft", kind: DimKind::Length, exact_factor: Some(304_800), float_factor: 304_800.0 },
    UnitInfo { name: "m2", kind: DimKind::Area, exact_factor: Some(1_000_000_000_000), float_factor: 1e12 },
    UnitInfo { name: "m3", kind: DimKind::Volume, exact_factor: None, float_factor: 1.0 },
    UnitInfo { name: "kW", kind: DimKind::Power, exact_factor: None, float_factor: 1000.0 },
    UnitInfo { name: "kg", kind: DimKind::Mass, exact_factor: None, float_factor: 1.0 },
    UnitInfo { name: "m", kind: DimKind::Length, exact_factor: Some(1_000_000), float_factor: 1_000_000.0 },
    UnitInfo { name: "L", kind: DimKind::Volume, exact_factor: None, float_factor: 0.001 },
    UnitInfo { name: "W", kind: DimKind::Power, exact_factor: None, float_factor: 1.0 },
    UnitInfo { name: "A", kind: DimKind::Current, exact_factor: None, float_factor: 1.0 },
    UnitInfo { name: "K", kind: DimKind::Temperature, exact_factor: None, float_factor: 1.0 },
    UnitInfo { name: "%", kind: DimKind::Scalar, exact_factor: None, float_factor: 0.01 },
];

pub fn lookup_unit(name: &str) -> Option<UnitInfo> {
    UNITS.iter().copied().find(|u| u.name == name)
}

#[derive(Debug, Clone, PartialEq)]
pub enum TypeError {
    UnknownUnit(String),
    InvalidNumber(String),
    Overflow(String),
}

impl fmt::Display for TypeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            TypeError::UnknownUnit(u) => write!(f, "Unknown unit '{}'", u),
            TypeError::InvalidNumber(n) => write!(f, "Invalid numeric literal '{}'", n),
            TypeError::Overflow(msg) => write!(f, "{}", msg),
        }
    }
}

/// Parse a decimal literal string `num_str` multiplied by integer `scale` exactly into `i128`.
fn parse_scaled_i128(num_str: &str, scale: i128) -> Result<i128, TypeError> {
    let s = num_str.trim();
    let (neg, rest) = if let Some(r) = s.strip_prefix('-') {
        (true, r)
    } else {
        (false, s)
    };
    let (int_part, frac_part) = match rest.split_once('.') {
        Some((a, b)) => (a, b),
        None => (rest, ""),
    };
    let whole: i128 = if int_part.is_empty() {
        0
    } else {
        int_part.parse().map_err(|_| TypeError::InvalidNumber(s.to_string()))?
    };
    let mut total = whole
        .checked_mul(scale)
        .ok_or_else(|| TypeError::Overflow(format!("Numeric overflow on '{}'", s)))?;
    if !frac_part.is_empty() {
        let mut frac_scale = scale;
        for ch in frac_part.chars() {
            let d = ch
                .to_digit(10)
                .ok_or_else(|| TypeError::InvalidNumber(s.to_string()))? as i128;
            if frac_scale >= 10 {
                frac_scale /= 10;
                total = total
                    .checked_add(d * frac_scale)
                    .ok_or_else(|| TypeError::Overflow(format!("Numeric overflow on '{}'", s)))?;
            }
        }
    }
    Ok(if neg { -total } else { total })
}

#[derive(Debug, Clone, PartialEq)]
pub struct Quantity {
    pub kind: DimKind,
    /// Exact integer value in canonical base units (um for Length, um^2 for Area, paise for Money).
    pub canonical_i128: Option<i128>,
    /// Canonical float value (always populated for geometry/export convenience).
    pub canonical_f64: f64,
    pub display_value: String,
    pub display_unit: String,
}

impl Quantity {
    pub fn from_literal(num_str: &str, unit: &str) -> Result<Self, TypeError> {
        let info = lookup_unit(unit).ok_or_else(|| TypeError::UnknownUnit(unit.to_string()))?;
        let val_f: f64 = num_str
            .parse()
            .map_err(|_| TypeError::InvalidNumber(num_str.to_string()))?;
        let canonical_i128 = match info.exact_factor {
            Some(fac) => {
                let v = parse_scaled_i128(num_str, fac)?;
                if info.kind == DimKind::Length && v.abs() > MAX_LENGTH_UM {
                    return Err(TypeError::Overflow(format!(
                        "Length {}{} exceeds 100 km extent limit",
                        num_str, unit
                    )));
                }
                Some(v)
            }
            None => None,
        };
        Ok(Self {
            kind: info.kind,
            canonical_i128,
            canonical_f64: val_f * info.float_factor,
            display_value: num_str.to_string(),
            display_unit: unit.to_string(),
        })
    }

    pub fn to_mm(&self) -> f64 {
        match self.canonical_i128 {
            Some(um) if self.kind == DimKind::Length => (um as f64) / 1_000.0,
            _ => self.canonical_f64 / 1_000.0,
        }
    }

    pub fn exact_eq(&self, other: &Self) -> bool {
        if self.kind != other.kind {
            return false;
        }
        match (self.canonical_i128, other.canonical_i128) {
            (Some(a), Some(b)) => a == b,
            _ => (self.canonical_f64 - other.canonical_f64).abs() < 1e-12,
        }
    }
}

/// Source span with true UTF-8 byte offsets and 1-based line/column positions.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Span {
    pub file: String,
    pub start_byte: usize,
    pub end_byte: usize,
    pub start_line: usize,
    pub start_col: usize,
    pub end_line: usize,
    pub end_col: usize,
}

impl Span {
    pub fn zero(file: &str) -> Self {
        Self {
            file: file.to_string(),
            start_byte: 0,
            end_byte: 0,
            start_line: 1,
            start_col: 1,
            end_line: 1,
            end_col: 1,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Severity {
    Error,
    Warning,
    Info,
}

impl Severity {
    pub fn as_str(self) -> &'static str {
        match self {
            Severity::Error => "error",
            Severity::Warning => "warning",
            Severity::Info => "info",
        }
    }
}

#[derive(Debug, Clone)]
pub struct Diagnostic {
    pub code: String,
    pub severity: Severity,
    pub message: String,
    pub span: Option<Span>,
    pub blocks_export: bool,
}

impl Diagnostic {
    pub fn error(code: &str, message: impl Into<String>, span: Option<Span>) -> Self {
        Self {
            code: code.to_string(),
            severity: Severity::Error,
            message: message.into(),
            span,
            blocks_export: true,
        }
    }

    pub fn warning(code: &str, message: impl Into<String>, span: Option<Span>) -> Self {
        Self {
            code: code.to_string(),
            severity: Severity::Warning,
            message: message.into(),
            span,
            blocks_export: false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_unit_equivalence() {
        let a = Quantity::from_literal("1000", "mm").unwrap();
        let b = Quantity::from_literal("1", "m").unwrap();
        assert!(a.exact_eq(&b));

        let inch = Quantity::from_literal("1", "in").unwrap();
        let mm = Quantity::from_literal("25.4", "mm").unwrap();
        assert!(inch.exact_eq(&mm));

        let ft = Quantity::from_literal("1", "ft").unwrap();
        let ft_mm = Quantity::from_literal("304.8", "mm").unwrap();
        assert!(ft.exact_eq(&ft_mm));
    }

    #[test]
    fn overflow_rejected() {
        assert!(Quantity::from_literal("150000", "m").is_err());
    }
}
