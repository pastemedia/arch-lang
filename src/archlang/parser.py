"""Recursive-descent parser for ArchLang EBNF (Spec §3.2)."""

from __future__ import annotations

import json
from typing import Optional

from .ast_nodes import (
    BinaryExpr,
    BoolExpr,
    CallExpr,
    ConstDecl,
    ConstraintDecl,
    Document,
    EntityDecl,
    Expr,
    IdentExpr,
    ImportDecl,
    ListExpr,
    Member,
    NumberExpr,
    ParenExpr,
    PropertyDecl,
    QuantityExpr,
    RefExpr,
    StringExpr,
    TopDecl,
    TupleExpr,
    UnaryExpr,
)
from .diagnostics import DiagnosticBag, Span
from .lexer import Lexer, Token, TokenKind


def _merge_span(a: Span, b: Span) -> Span:
    return Span(
        file=a.file,
        start_byte=a.start_byte,
        end_byte=b.end_byte,
        start_line=a.start_line,
        start_col=a.start_col,
        end_line=b.end_line,
        end_col=b.end_col,
    )


class Parser:
    def __init__(
        self, tokens: list[Token], source: str, filename: str, diags: DiagnosticBag
    ) -> None:
        self.tokens = tokens
        self.source = source
        self.filename = filename
        self.diags = diags
        self.idx = 0

    def _cur(self) -> Token:
        return self.tokens[self.idx]

    def _peek(self, offset: int = 1) -> Token:
        pos = min(self.idx + offset, len(self.tokens) - 1)
        return self.tokens[pos]

    def _advance(self) -> Token:
        tok = self.tokens[self.idx]
        if self.idx < len(self.tokens) - 1:
            self.idx += 1
        return tok

    def _expect(self, kind: TokenKind, msg: str) -> Optional[Token]:
        if self._cur().kind == kind:
            return self._advance()
        self.diags.error(
            "E1002",
            f"Expected {msg}, found {self._cur().text or self._cur().kind.value!r}",
            self._cur().span,
        )
        return None

    def _sync_to_stmt(self, *, consume_rbrace: bool = False) -> None:
        while self._cur().kind not in (
            TokenKind.SEMICOLON,
            TokenKind.RBRACE,
            TokenKind.EOF,
        ):
            self._advance()
        if self._cur().kind == TokenKind.SEMICOLON:
            self._advance()
        elif consume_rbrace and self._cur().kind == TokenKind.RBRACE:
            self._advance()

    def parse_document(self) -> Document:
        ver_str = "0.1"
        ver_span = self._cur().span
        ver_leading: tuple = ()
        if self._cur().kind == TokenKind.AT_VERSION:
            at_tok = self._advance()
            ver_leading = at_tok.leading_trivia
            vtok = self._expect(TokenKind.VERSION_NUM, "version number (e.g. 0.1)")
            semi = self._expect(TokenKind.SEMICOLON, "';'")
            if vtok:
                ver_str = vtok.text
                ver_span = _merge_span(at_tok.span, (semi or vtok).span)
        else:
            self.diags.error(
                "E1002",
                "Document must begin with '@version <major>.<minor>;'",
                self._cur().span,
            )

        decls: list[TopDecl] = []
        while self._cur().kind != TokenKind.EOF:
            decl = self._parse_top_decl()
            if decl is not None:
                decls.append(decl)
            else:
                self._sync_to_stmt(consume_rbrace=True)

        eof_tok = self._cur()
        return Document(
            version=ver_str,
            version_span=ver_span,
            declarations=decls,
            source=self.source,
            filename=self.filename,
            version_leading_trivia=ver_leading,
            trailing_trivia=eof_tok.leading_trivia,
        )

    def _parse_top_decl(self) -> Optional[TopDecl]:
        k = self._cur().kind
        if k == TokenKind.IMPORT:
            return self._parse_import()
        if k == TokenKind.LET:
            return self._parse_const()
        if k == TokenKind.IDENT:
            return self._parse_entity()
        self.diags.error(
            "E1002",
            f"Unexpected token {self._cur().text!r} at top level",
            self._cur().span,
        )
        return None

    def _parse_import(self) -> Optional[ImportDecl]:
        kw = self._advance()
        str_tok = self._expect(TokenKind.STRING, "import path string")
        self._expect(TokenKind.AS, "'as'")
        alias_tok = self._expect(TokenKind.IDENT, "import alias identifier")
        semi = self._expect(TokenKind.SEMICOLON, "';'")
        if not str_tok or not alias_tok:
            return None
        try:
            path_val = json.loads(str_tok.text)
        except json.JSONDecodeError:
            path_val = str_tok.text.strip('"')
        return ImportDecl(
            path=path_val,
            alias=alias_tok.text,
            span=_merge_span(kw.span, (semi or alias_tok).span),
            leading_trivia=kw.leading_trivia,
        )

    def _parse_const(self) -> Optional[ConstDecl]:
        kw = self._advance()
        name_tok = self._expect(TokenKind.IDENT, "constant identifier")
        self._expect(TokenKind.EQ, "'='")
        val = self._parse_expr()
        semi = self._expect(TokenKind.SEMICOLON, "';'")
        if not name_tok or val is None:
            return None
        return ConstDecl(
            name=name_tok.text,
            value=val,
            span=_merge_span(kw.span, (semi or name_tok).span),
            leading_trivia=kw.leading_trivia,
        )

    def _parse_entity(self) -> Optional[EntityDecl]:
        kind_tok = self._advance()
        name_tok = self._expect(TokenKind.IDENT, f"entity identifier after '{kind_tok.text}'")
        lbrace = self._expect(TokenKind.LBRACE, "'{'")
        if not name_tok or not lbrace:
            return None
        members: list[Member] = []
        while self._cur().kind not in (TokenKind.RBRACE, TokenKind.EOF):
            m = self._parse_member()
            if m is not None:
                members.append(m)
            else:
                self._sync_to_stmt()
        rbrace = self._expect(TokenKind.RBRACE, "'}'")
        end_span = rbrace.span if rbrace else self._cur().span
        return EntityDecl(
            kind=kind_tok.text,
            name=name_tok.text,
            members=members,
            span=_merge_span(kind_tok.span, end_span),
            leading_trivia=kind_tok.leading_trivia,
            closing_trivia=rbrace.leading_trivia if rbrace else (),
        )

    def _parse_member(self) -> Optional[Member]:
        k = self._cur().kind
        if k == TokenKind.LET:
            return self._parse_const()
        if k in (TokenKind.REQUIRE, TokenKind.PREFER):
            return self._parse_constraint()
        if k == TokenKind.IDENT:
            nxt = self._peek().kind
            if nxt == TokenKind.COLON:
                return self._parse_property()
            if nxt == TokenKind.IDENT:
                return self._parse_entity()
            self.diags.error(
                "E1002",
                f"Expected ':' or entity name after '{self._cur().text}'",
                self._peek().span,
            )
            return None
        self.diags.error(
            "E1002",
            f"Unexpected token {self._cur().text!r} inside entity block",
            self._cur().span,
        )
        return None

    def _parse_property(self) -> Optional[PropertyDecl]:
        key_tok = self._advance()
        self._expect(TokenKind.COLON, "':'")
        val = self._parse_expr()
        semi = self._expect(TokenKind.SEMICOLON, "';'")
        if val is None:
            return None
        return PropertyDecl(
            key=key_tok.text,
            value=val,
            span=_merge_span(key_tok.span, semi.span if semi else val.span),
            leading_trivia=key_tok.leading_trivia,
        )

    def _parse_constraint(self) -> Optional[ConstraintDecl]:
        kw = self._advance()
        expr = self._parse_expr()
        weight_txt: str | None = None
        if self._cur().kind == TokenKind.WEIGHT:
            self._advance()
            num_tok = self._expect(TokenKind.NUMBER, "numeric weight")
            if num_tok:
                weight_txt = num_tok.text
        semi = self._expect(TokenKind.SEMICOLON, "';'")
        if expr is None:
            return None
        return ConstraintDecl(
            kind=kw.text,
            expr=expr,
            weight=weight_txt,
            span=_merge_span(kw.span, semi.span if semi else expr.span),
            leading_trivia=kw.leading_trivia,
        )

    # Expressions (Spec §3.2)
    def _parse_expr(self) -> Optional[Expr]:
        return self._parse_equality()

    def _parse_equality(self) -> Optional[Expr]:
        left = self._parse_comparison()
        if left is None:
            return None
        while self._cur().kind in (TokenKind.EQEQ, TokenKind.NEQ):
            op = self._advance().text
            right = self._parse_comparison()
            if right is None:
                return None
            left = BinaryExpr(op, left, right, _merge_span(left.span, right.span))
        return left

    def _parse_comparison(self) -> Optional[Expr]:
        left = self._parse_sum()
        if left is None:
            return None
        while self._cur().kind in (
            TokenKind.LT,
            TokenKind.LTE,
            TokenKind.GT,
            TokenKind.GTE,
        ):
            op = self._advance().text
            right = self._parse_sum()
            if right is None:
                return None
            left = BinaryExpr(op, left, right, _merge_span(left.span, right.span))
        return left

    def _parse_sum(self) -> Optional[Expr]:
        left = self._parse_product()
        if left is None:
            return None
        while self._cur().kind in (TokenKind.PLUS, TokenKind.MINUS):
            op = self._advance().text
            right = self._parse_product()
            if right is None:
                return None
            left = BinaryExpr(op, left, right, _merge_span(left.span, right.span))
        return left

    def _parse_product(self) -> Optional[Expr]:
        left = self._parse_unary()
        if left is None:
            return None
        while self._cur().kind in (TokenKind.STAR, TokenKind.SLASH):
            op = self._advance().text
            right = self._parse_unary()
            if right is None:
                return None
            left = BinaryExpr(op, left, right, _merge_span(left.span, right.span))
        return left

    def _parse_unary(self) -> Optional[Expr]:
        if self._cur().kind in (TokenKind.MINUS, TokenKind.BANG):
            op_tok = self._advance()
            operand = self._parse_unary()
            if operand is None:
                return None
            return UnaryExpr(op_tok.text, operand, _merge_span(op_tok.span, operand.span))
        return self._parse_primary()

    def _parse_primary(self) -> Optional[Expr]:
        tok = self._cur()
        if tok.kind == TokenKind.NUMBER:
            self._advance()
            if self._cur().kind == TokenKind.UNIT:
                utok = self._advance()
                return QuantityExpr(tok.text, utok.text, _merge_span(tok.span, utok.span))
            return NumberExpr(tok.text, tok.span)

        if tok.kind == TokenKind.STRING:
            self._advance()
            try:
                val = json.loads(tok.text)
            except json.JSONDecodeError:
                val = tok.text.strip('"')
            return StringExpr(tok.text, val, tok.span)

        if tok.kind == TokenKind.TRUE:
            self._advance()
            return BoolExpr(True, tok.span)

        if tok.kind == TokenKind.FALSE:
            self._advance()
            return BoolExpr(False, tok.span)

        if tok.kind == TokenKind.AT:
            at_tok = self._advance()
            first = self._expect(TokenKind.IDENT, "identifier after '@'")
            if not first:
                return None
            parts = [first.text]
            end_span = first.span
            while self._cur().kind == TokenKind.DOT:
                self._advance()
                nxt = self._expect(TokenKind.IDENT, "identifier after '.'")
                if not nxt:
                    return None
                parts.append(nxt.text)
                end_span = nxt.span
            return RefExpr(parts, _merge_span(at_tok.span, end_span))

        if tok.kind == TokenKind.IDENT:
            self._advance()
            if self._cur().kind == TokenKind.LPAREN:
                self._advance()
                args: list[Expr] = []
                if self._cur().kind != TokenKind.RPAREN:
                    first_arg = self._parse_expr()
                    if first_arg is None:
                        return None
                    args.append(first_arg)
                    while self._cur().kind == TokenKind.COMMA:
                        self._advance()
                        arg = self._parse_expr()
                        if arg is None:
                            return None
                        args.append(arg)
                rparen = self._expect(TokenKind.RPAREN, "')'")
                return CallExpr(
                    tok.text,
                    args,
                    _merge_span(tok.span, rparen.span if rparen else tok.span),
                )
            return IdentExpr(tok.text, tok.span)

        if tok.kind == TokenKind.LPAREN:
            lp = self._advance()
            first = self._parse_expr()
            if first is None:
                return None
            if self._cur().kind == TokenKind.COMMA:
                elems = [first]
                while self._cur().kind == TokenKind.COMMA:
                    self._advance()
                    el = self._parse_expr()
                    if el is None:
                        return None
                    elems.append(el)
                rp = self._expect(TokenKind.RPAREN, "')'")
                return TupleExpr(elems, _merge_span(lp.span, rp.span if rp else first.span))
            rp = self._expect(TokenKind.RPAREN, "')'")
            return ParenExpr(first, _merge_span(lp.span, rp.span if rp else first.span))

        if tok.kind == TokenKind.LBRACKET:
            lb = self._advance()
            elems: list[Expr] = []
            if self._cur().kind != TokenKind.RBRACKET:
                first = self._parse_expr()
                if first is None:
                    return None
                elems.append(first)
                while self._cur().kind == TokenKind.COMMA:
                    self._advance()
                    if self._cur().kind == TokenKind.RBRACKET:
                        break
                    el = self._parse_expr()
                    if el is None:
                        return None
                    elems.append(el)
            rb = self._expect(TokenKind.RBRACKET, "']'")
            return ListExpr(elems, _merge_span(lb.span, rb.span if rb else lb.span))

        self.diags.error(
            "E1002",
            f"Expected expression, found {tok.text or tok.kind.value!r}",
            tok.span,
        )
        return None


def parse_source(source: str, filename: str, diags: DiagnosticBag) -> Document:
    lexer = Lexer(source, filename, diags)
    tokens = lexer.tokenize()
    parser = Parser(tokens, source, filename, diags)
    return parser.parse_document()
