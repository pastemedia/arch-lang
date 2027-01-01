"""Diagnostics contract, source spans, and CLI exit codes (Spec §4.3, §10)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class ExitCode(int, Enum):
    SUCCESS = 0
    PARSE_OR_TYPE_ERROR = 2
    INVALID_MODEL = 3
    UNSUPPORTED_EXPORT = 4
    IO_ERROR = 5
    CANCELLED_OR_TIMEOUT = 6


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class Span:
    file: str
    start_byte: int
    end_byte: int
    start_line: int
    start_col: int
    end_line: int
    end_col: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "start_byte": self.start_byte,
            "end_byte": self.end_byte,
            "start_line": self.start_line,
            "start_col": self.start_col,
            "end_line": self.end_line,
            "end_col": self.end_col,
        }

    def format_short(self) -> str:
        return f"{self.file}:{self.start_line}:{self.start_col}"


@dataclass
class Diagnostic:
    code: str
    severity: Severity
    message: str
    span: Optional[Span] = None
    related_spans: list[Span] = field(default_factory=list)
    object_id: Optional[str] = None
    formula: Optional[str] = None
    suggested_patch: Optional[dict[str, Any]] = None
    blocks_export: bool = True

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "blocks_export": self.blocks_export,
        }
        if self.span is not None:
            d["span"] = self.span.to_dict()
        if self.related_spans:
            d["related_spans"] = [s.to_dict() for s in self.related_spans]
        if self.object_id is not None:
            d["object_id"] = self.object_id
        if self.formula is not None:
            d["formula"] = self.formula
        if self.suggested_patch is not None:
            d["suggested_patch"] = self.suggested_patch
        return d

    def format_human(self) -> str:
        loc = f" at {self.span.format_short()}" if self.span else ""
        obj = f" [{self.object_id}]" if self.object_id else ""
        base = f"{self.severity.value.upper()} {self.code}{loc}{obj}: {self.message}"
        if self.formula:
            base += f" (formula: {self.formula})"
        return base


class DiagnosticBag:
    def __init__(self) -> None:
        self.items: list[Diagnostic] = []

    def add(self, diag: Diagnostic) -> None:
        self.items.append(diag)

    def error(
        self,
        code: str,
        message: str,
        span: Optional[Span] = None,
        *,
        object_id: Optional[str] = None,
        formula: Optional[str] = None,
        suggested_patch: Optional[dict[str, Any]] = None,
        related_spans: Optional[list[Span]] = None,
        blocks_export: bool = True,
    ) -> None:
        self.items.append(
            Diagnostic(
                code=code,
                severity=Severity.ERROR,
                message=message,
                span=span,
                related_spans=related_spans or [],
                object_id=object_id,
                formula=formula,
                suggested_patch=suggested_patch,
                blocks_export=blocks_export,
            )
        )

    def warning(
        self,
        code: str,
        message: str,
        span: Optional[Span] = None,
        *,
        object_id: Optional[str] = None,
        formula: Optional[str] = None,
        blocks_export: bool = False,
    ) -> None:
        self.items.append(
            Diagnostic(
                code=code,
                severity=Severity.WARNING,
                message=message,
                span=span,
                object_id=object_id,
                formula=formula,
                blocks_export=blocks_export,
            )
        )

    def has_errors(self) -> bool:
        return any(d.severity == Severity.ERROR for d in self.items)

    def blocks_export(self) -> bool:
        return any(d.severity == Severity.ERROR and d.blocks_export for d in self.items)

    def exit_code(self) -> ExitCode:
        if not self.has_errors():
            return ExitCode.SUCCESS
        for d in self.items:
            if d.severity == Severity.ERROR and (
                d.code.startswith("E1") or d.code.startswith("E2")
            ):
                return ExitCode.PARSE_OR_TYPE_ERROR
        return ExitCode.INVALID_MODEL

    def to_list(self) -> list[dict[str, Any]]:
        return [d.to_dict() for d in self.items]
