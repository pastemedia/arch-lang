"""Comment-preserving canonical formatter for ArchLang (Spec §3.1, §10)."""

from __future__ import annotations

from .ast_nodes import (
    BinaryExpr,
    BoolExpr,
    CallExpr,
    CloneDecl,
    ConstDecl,
    ConstraintDecl,
    Document,
    EntityDecl,
    Expr,
    IdentExpr,
    ImportDecl,
    ListExpr,
    Member,
    ModuleDecl,
    NumberExpr,
    ParenExpr,
    PropertyDecl,
    QuantityExpr,
    RefExpr,
    RepeatDecl,
    StringExpr,
    TupleExpr,
    UnaryExpr,
    UseDecl,
)
from .lexer import Trivia


def _format_comments(trivia: tuple[Trivia, ...], indent: str) -> list[str]:
    lines: list[str] = []
    for t in trivia:
        if t.kind in ("line_comment", "block_comment"):
            lines.append(f"{indent}{t.text.strip()}")
    return lines


def _format_expr(expr: Expr) -> str:
    if isinstance(expr, QuantityExpr):
        if expr.unit == "INR":
            return f"{expr.number_text} INR"
        return f"{expr.number_text}{expr.unit}"
    if isinstance(expr, NumberExpr):
        return expr.text
    if isinstance(expr, StringExpr):
        return expr.raw
    if isinstance(expr, BoolExpr):
        return "true" if expr.value else "false"
    if isinstance(expr, IdentExpr):
        return expr.name
    if isinstance(expr, RefExpr):
        return "@" + ".".join(expr.parts)
    if isinstance(expr, CallExpr):
        args = ", ".join(_format_expr(a) for a in expr.args)
        return f"{expr.callee}({args})"
    if isinstance(expr, TupleExpr):
        els = ", ".join(_format_expr(e) for e in expr.elements)
        return f"({els})"
    if isinstance(expr, ListExpr):
        els = ", ".join(_format_expr(e) for e in expr.elements)
        return f"[{els}]"
    if isinstance(expr, UnaryExpr):
        return f"{expr.op}{_format_expr(expr.operand)}"
    if isinstance(expr, BinaryExpr):
        return f"{_format_expr(expr.left)} {expr.op} {_format_expr(expr.right)}"
    if isinstance(expr, ParenExpr):
        return f"({_format_expr(expr.inner)})"
    raise TypeError(f"Unhandled expr type: {type(expr)}")


def _format_member(member: Member, depth: int) -> list[str]:
    indent = "  " * depth
    out = _format_comments(member.leading_trivia, indent)
    if isinstance(member, ConstDecl):
        out.append(f"{indent}let {member.name} = {_format_expr(member.value)};")
    elif isinstance(member, PropertyDecl):
        out.append(f"{indent}{member.key}: {_format_expr(member.value)};")
    elif isinstance(member, ConstraintDecl):
        w = f" weight {member.weight}" if member.weight is not None else ""
        out.append(f"{indent}{member.kind} {_format_expr(member.expr)}{w};")
    elif isinstance(member, ModuleDecl):
        params_str = ""
        if member.params:
            parts = [
                f"{pname}: {_format_expr(pdef)}" if pdef is not None else pname
                for pname, pdef in member.params
            ]
            params_str = f"({', '.join(parts)})"
        out.append(f"{indent}module {member.name}{params_str} {{")
        for sub in member.members:
            out.extend(_format_member(sub, depth + 1))
        out.extend(_format_comments(member.closing_trivia, "  " * (depth + 1)))
        out.append(f"{indent}}}")
    elif isinstance(member, UseDecl):
        alias_part = f" as {member.alias}" if member.alias else ""
        args_part = ""
        if member.args:
            args_part = "(" + ", ".join(f"{k}: {_format_expr(v)}" for k, v in member.args) + ")"
        out.append(f"{indent}use {member.module_name}{alias_part}{args_part};")
    elif isinstance(member, CloneDecl):
        ov_parts = [member.source_name] + [f"{k}: {_format_expr(v)}" for k, v in member.overrides]
        head = f"{indent}{member.kind} {member.name} = clone({', '.join(ov_parts)})"
        if member.extra_members or member.closing_trivia:
            out.append(f"{head} {{")
            for sub in member.extra_members:
                out.extend(_format_member(sub, depth + 1))
            out.extend(_format_comments(member.closing_trivia, "  " * (depth + 1)))
            out.append(f"{indent}}}")
        else:
            out.append(f"{head};")
    elif isinstance(member, RepeatDecl):
        out.append(
            f"{indent}repeat {member.var_name} in {_format_expr(member.start_expr)}..{_format_expr(member.end_expr)} {{"
        )
        for sub in member.members:
            out.extend(_format_member(sub, depth + 1))
        out.extend(_format_comments(member.closing_trivia, "  " * (depth + 1)))
        out.append(f"{indent}}}")
    elif isinstance(member, EntityDecl):
        out.append(f"{indent}{member.kind} {member.name} {{")
        for sub in member.members:
            out.extend(_format_member(sub, depth + 1))
        out.extend(_format_comments(member.closing_trivia, "  " * (depth + 1)))
        out.append(f"{indent}}}")
    return out


def format_document(doc: Document) -> str:
    lines: list[str] = _format_comments(doc.version_leading_trivia, "")
    lines.append(f"@version {doc.version};")
    for decl in doc.declarations:
        if isinstance(decl, ImportDecl):
            lines.extend(_format_comments(decl.leading_trivia, ""))
            lines.append(f'import "{decl.path}" as {decl.alias};')
        elif isinstance(decl, ConstDecl):
            lines.extend(_format_comments(decl.leading_trivia, ""))
            lines.append(f"let {decl.name} = {_format_expr(decl.value)};")
        elif isinstance(decl, (EntityDecl, ModuleDecl)):
            lines.extend(_format_member(decl, 0))
    lines.extend(_format_comments(doc.trailing_trivia, ""))
    return "\n".join(lines) + "\n"

