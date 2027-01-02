"""AST / lossless CST nodes for ArchLang (Spec §3.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Union

from .diagnostics import Span
from .lexer import Trivia


@dataclass
class QuantityExpr:
    number_text: str
    unit: str
    span: Span


@dataclass
class NumberExpr:
    text: str
    span: Span


@dataclass
class StringExpr:
    raw: str
    value: str
    span: Span


@dataclass
class BoolExpr:
    value: bool
    span: Span


@dataclass
class IdentExpr:
    name: str
    span: Span


@dataclass
class RefExpr:
    parts: list[str]
    span: Span


@dataclass
class CallExpr:
    callee: str
    args: list["Expr"]
    span: Span


@dataclass
class TupleExpr:
    elements: list["Expr"]
    span: Span


@dataclass
class ListExpr:
    elements: list["Expr"]
    span: Span


@dataclass
class UnaryExpr:
    op: str
    operand: "Expr"
    span: Span


@dataclass
class BinaryExpr:
    op: str
    left: "Expr"
    right: "Expr"
    span: Span


@dataclass
class ParenExpr:
    inner: "Expr"
    span: Span


Expr = Union[
    QuantityExpr,
    NumberExpr,
    StringExpr,
    BoolExpr,
    IdentExpr,
    RefExpr,
    CallExpr,
    TupleExpr,
    ListExpr,
    UnaryExpr,
    BinaryExpr,
    ParenExpr,
]


@dataclass
class ImportDecl:
    path: str
    alias: str
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class ConstDecl:
    name: str
    value: Expr
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class PropertyDecl:
    key: str
    value: Expr
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class ConstraintDecl:
    kind: str  # "require" | "prefer"
    expr: Expr
    weight: str | None
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class EntityDecl:
    kind: str
    name: str
    members: list["Member"]
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)
    closing_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class ModuleDecl:
    name: str
    params: list[tuple[str, Expr | None]]
    members: list["Member"]
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)
    closing_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class UseDecl:
    module_name: str
    alias: str | None
    args: list[tuple[str, Expr]]
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class CloneDecl:
    kind: str
    name: str
    source_name: str
    overrides: list[tuple[str, Expr]]
    extra_members: list["Member"]
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)
    closing_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


@dataclass
class RepeatDecl:
    var_name: str
    start_expr: Expr
    end_expr: Expr
    members: list["Member"]
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)
    closing_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


Member = Union[PropertyDecl, EntityDecl, ConstDecl, ConstraintDecl, ModuleDecl, UseDecl, CloneDecl, RepeatDecl]
TopDecl = Union[ImportDecl, ConstDecl, EntityDecl, ModuleDecl]


@dataclass
class Document:
    version: str
    version_span: Span
    declarations: list[TopDecl]
    source: str
    filename: str
    version_leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)
    trailing_trivia: tuple[Trivia, ...] = field(default_factory=tuple)

