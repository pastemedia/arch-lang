"""Lossless lexer with trivia (comments & whitespace) and exact spans (Spec §3.2)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum

from .diagnostics import DiagnosticBag, Span
from .units import ALL_UNITS


class TokenKind(str, Enum):
    AT_VERSION = "AT_VERSION"
    VERSION_NUM = "VERSION_NUM"
    IMPORT = "IMPORT"
    AS = "AS"
    LET = "LET"
    REQUIRE = "REQUIRE"
    PREFER = "PREFER"
    WEIGHT = "WEIGHT"
    TRUE = "TRUE"
    FALSE = "FALSE"
    IDENT = "IDENT"
    NUMBER = "NUMBER"
    UNIT = "UNIT"
    STRING = "STRING"
    AT = "AT"
    LBRACE = "LBRACE"
    RBRACE = "RBRACE"
    LPAREN = "LPAREN"
    RPAREN = "RPAREN"
    LBRACKET = "LBRACKET"
    RBRACKET = "RBRACKET"
    COLON = "COLON"
    SEMICOLON = "SEMICOLON"
    COMMA = "COMMA"
    DOT = "DOT"
    DOTDOT = "DOTDOT"
    EQ = "EQ"
    EQEQ = "EQEQ"
    NEQ = "NEQ"
    LT = "LT"
    LTE = "LTE"
    GT = "GT"
    GTE = "GTE"
    PLUS = "PLUS"
    MINUS = "MINUS"
    STAR = "STAR"
    SLASH = "SLASH"
    BANG = "BANG"
    EOF = "EOF"


KEYWORDS: dict[str, TokenKind] = {
    "import": TokenKind.IMPORT,
    "as": TokenKind.AS,
    "let": TokenKind.LET,
    "require": TokenKind.REQUIRE,
    "prefer": TokenKind.PREFER,
    "weight": TokenKind.WEIGHT,
    "true": TokenKind.TRUE,
    "false": TokenKind.FALSE,
}


@dataclass(frozen=True)
class Trivia:
    kind: str  # "ws" | "line_comment" | "block_comment"
    text: str
    span: Span


@dataclass(frozen=True)
class Token:
    kind: TokenKind
    text: str
    span: Span
    leading_trivia: tuple[Trivia, ...] = field(default_factory=tuple)


class Lexer:
    """Lossless UTF-8 lexer for ArchLang."""

    def __init__(self, source: str, filename: str, diags: DiagnosticBag) -> None:
        self.src = source
        self.filename = filename
        self.diags = diags
        self.pos = 0
        self.line = 1
        self.col = 1
        self.length = len(source)
        self._expect_version = False

    def _peek(self, offset: int = 0) -> str:
        idx = self.pos + offset
        if idx >= self.length:
            return ""
        return self.src[idx]

    def _advance(self, count: int = 1) -> str:
        out = self.src[self.pos : self.pos + count]
        for ch in out:
            if ch == "\n":
                self.line += 1
                self.col = 1
            else:
                self.col += 1
        self.pos += count
        return out

    def _make_span(
        self, start_pos: int, start_line: int, start_col: int
    ) -> Span:
        return Span(
            file=self.filename,
            start_byte=start_pos,
            end_byte=self.pos,
            start_line=start_line,
            start_col=start_col,
            end_line=self.line,
            end_col=self.col,
        )

    def _consume_trivia(self) -> tuple[Trivia, ...]:
        trivia: list[Trivia] = []
        while self.pos < self.length:
            ch = self._peek()
            if ch in " \t\r\n":
                sp, sl, sc = self.pos, self.line, self.col
                while self.pos < self.length and self._peek() in " \t\r\n":
                    self._advance()
                trivia.append(
                    Trivia("ws", self.src[sp : self.pos], self._make_span(sp, sl, sc))
                )
            elif ch == "/" and self._peek(1) == "/":
                sp, sl, sc = self.pos, self.line, self.col
                while self.pos < self.length and self._peek() != "\n":
                    self._advance()
                trivia.append(
                    Trivia(
                        "line_comment",
                        self.src[sp : self.pos],
                        self._make_span(sp, sl, sc),
                    )
                )
            elif ch == "/" and self._peek(1) == "*":
                sp, sl, sc = self.pos, self.line, self.col
                self._advance(2)
                closed = False
                while self.pos < self.length:
                    if self._peek() == "*" and self._peek(1) == "/":
                        self._advance(2)
                        closed = True
                        break
                    self._advance()
                span = self._make_span(sp, sl, sc)
                if not closed:
                    self.diags.error("E1002", "Unterminated block comment", span)
                trivia.append(Trivia("block_comment", self.src[sp : self.pos], span))
            else:
                break
        return tuple(trivia)

    def _match_unit_at(self, idx: int) -> str | None:
        for u in ALL_UNITS:
            if self.src.startswith(u, idx):
                end = idx + len(u)
                if u == "%":
                    return u
                # Unit must not be immediately followed by identifier char
                if end < self.length and (
                    self.src[end].isalnum() or self.src[end] == "_"
                ):
                    continue
                return u
        return None

    def tokenize(self) -> list[Token]:
        tokens: list[Token] = []
        while True:
            trivia = self._consume_trivia()
            sp, sl, sc = self.pos, self.line, self.col
            if self.pos >= self.length:
                tokens.append(
                    Token(
                        TokenKind.EOF,
                        "",
                        self._make_span(sp, sl, sc),
                        trivia,
                    )
                )
                break

            ch = self._peek()

            # Version literal immediately after @version
            if self._expect_version and ch.isdigit():
                self._expect_version = False
                while self.pos < self.length and self._peek().isdigit():
                    self._advance()
                if self._peek() == ".":
                    self._advance()
                    while self.pos < self.length and self._peek().isdigit():
                        self._advance()
                    if self._peek() == ".":
                        self._advance()
                        while self.pos < self.length and self._peek().isdigit():
                            self._advance()
                tokens.append(
                    Token(
                        TokenKind.VERSION_NUM,
                        self.src[sp : self.pos],
                        self._make_span(sp, sl, sc),
                        trivia,
                    )
                )
                continue

            # @version or @ reference
            if ch == "@":
                if self.src.startswith("@version", self.pos) and (
                    self.pos + 8 >= self.length
                    or not (
                        self.src[self.pos + 8].isalnum()
                        or self.src[self.pos + 8] == "_"
                    )
                ):
                    self._advance(8)
                    self._expect_version = True
                    tokens.append(
                        Token(
                            TokenKind.AT_VERSION,
                            "@version",
                            self._make_span(sp, sl, sc),
                            trivia,
                        )
                    )
                else:
                    self._advance()
                    tokens.append(
                        Token(
                            TokenKind.AT,
                            "@",
                            self._make_span(sp, sl, sc),
                            trivia,
                        )
                    )
                continue

            # String literal (JSON escapes)
            if ch == '"':
                self._advance()
                escaped = False
                closed = False
                while self.pos < self.length:
                    c = self._advance()
                    if escaped:
                        escaped = False
                    elif c == "\\":
                        escaped = True
                    elif c == '"':
                        closed = True
                        break
                    elif c == "\n":
                        break
                raw = self.src[sp : self.pos]
                span = self._make_span(sp, sl, sc)
                if not closed:
                    self.diags.error("E1002", "Unterminated string literal", span)
                else:
                    try:
                        json.loads(raw)
                    except json.JSONDecodeError as exc:
                        self.diags.error(
                            "E1002", f"Invalid string escape sequence: {exc.msg}", span
                        )
                tokens.append(Token(TokenKind.STRING, raw, span, trivia))
                continue

            # Number (and optional attached unit)
            if ch.isdigit():
                while self.pos < self.length and self._peek().isdigit():
                    self._advance()
                if self._peek() == "." and self._peek(1).isdigit():
                    self._advance()
                    while self.pos < self.length and self._peek().isdigit():
                        self._advance()
                num_span = self._make_span(sp, sl, sc)
                tokens.append(
                    Token(TokenKind.NUMBER, self.src[sp : self.pos], num_span, trivia)
                )
                # Check immediately attached unit (including %)
                unit = self._match_unit_at(self.pos)
                if unit is not None:
                    usp, usl, usc = self.pos, self.line, self.col
                    self._advance(len(unit))
                    tokens.append(
                        Token(
                            TokenKind.UNIT,
                            unit,
                            self._make_span(usp, usl, usc),
                            (),
                        )
                    )
                continue

            # Standalone unit token after whitespace (Spec §3.2: whitespace may separate number and unit except %)
            if tokens and tokens[-1].kind == TokenKind.NUMBER:
                unit = self._match_unit_at(self.pos)
                if unit is not None and unit != "%":
                    self._advance(len(unit))
                    tokens.append(
                        Token(
                            TokenKind.UNIT,
                            unit,
                            self._make_span(sp, sl, sc),
                            trivia,
                        )
                    )
                    continue

            # Identifier / keyword
            if ch.isalpha() or ch == "_":
                while self.pos < self.length and (
                    self._peek().isalnum() or self._peek() == "_"
                ):
                    self._advance()
                text = self.src[sp : self.pos]
                kind = KEYWORDS.get(text, TokenKind.IDENT)
                tokens.append(
                    Token(kind, text, self._make_span(sp, sl, sc), trivia)
                )
                continue

            # Two-char operators
            two = self.src[self.pos : self.pos + 2]
            two_map = {
                "==": TokenKind.EQEQ,
                "!=": TokenKind.NEQ,
                "<=": TokenKind.LTE,
                ">=": TokenKind.GTE,
                "..": TokenKind.DOTDOT,
            }
            if two in two_map:
                self._advance(2)
                tokens.append(
                    Token(two_map[two], two, self._make_span(sp, sl, sc), trivia)
                )
                continue

            # Single-char punctuation & operators
            one_map = {
                "{": TokenKind.LBRACE,
                "}": TokenKind.RBRACE,
                "(": TokenKind.LPAREN,
                ")": TokenKind.RPAREN,
                "[": TokenKind.LBRACKET,
                "]": TokenKind.RBRACKET,
                ":": TokenKind.COLON,
                ";": TokenKind.SEMICOLON,
                ",": TokenKind.COMMA,
                ".": TokenKind.DOT,
                "=": TokenKind.EQ,
                "<": TokenKind.LT,
                ">": TokenKind.GT,
                "+": TokenKind.PLUS,
                "-": TokenKind.MINUS,
                "*": TokenKind.STAR,
                "/": TokenKind.SLASH,
                "!": TokenKind.BANG,
            }
            if ch in one_map:
                self._advance()
                tokens.append(
                    Token(one_map[ch], ch, self._make_span(sp, sl, sc), trivia)
                )
                continue

            self._advance()
            self.diags.error(
                "E1002",
                f"Unexpected character {ch!r}",
                self._make_span(sp, sl, sc),
            )

        return tokens
