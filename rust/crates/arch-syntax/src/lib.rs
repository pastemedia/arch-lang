//! Lossless UTF-8 lexer, recursive-descent parser, AST, and canonical formatter (Spec §3.1, §3.2).

use arch_types::{lookup_unit, Diagnostic, Span, UNITS};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TokenKind {
    AtVersion,
    VersionNum,
    Import,
    As,
    Let,
    Require,
    Prefer,
    Weight,
    True,
    False,
    Ident,
    Number,
    Unit,
    StringLit,
    At,
    LBrace,
    RBrace,
    LParen,
    RParen,
    LBracket,
    RBracket,
    Colon,
    Semicolon,
    Comma,
    Dot,
    Eq,
    EqEq,
    Neq,
    Lt,
    Lte,
    Gt,
    Gte,
    Plus,
    Minus,
    Star,
    Slash,
    Bang,
    Eof,
}

#[derive(Debug, Clone)]
pub struct Trivia {
    pub kind: &'static str,
    pub text: String,
    pub span: Span,
}

#[derive(Debug, Clone)]
pub struct Token {
    pub kind: TokenKind,
    pub text: String,
    pub span: Span,
    pub leading_trivia: Vec<Trivia>,
}

pub fn tokenize(src: &str, file: &str, diags: &mut Vec<Diagnostic>) -> Vec<Token> {
    let bytes = src.as_bytes();
    let len = bytes.len();
    let mut pos = 0usize;
    let mut line = 1usize;
    let mut col = 1usize;
    let mut expect_version = false;
    let mut tokens: Vec<Token> = Vec::new();

    let advance_ch = |p: &mut usize, l: &mut usize, c: &mut usize| -> Option<char> {
        if *p >= len {
            return None;
        }
        let ch = src[*p..].chars().next()?;
        *p += ch.len_utf8();
        if ch == '\n' {
            *l += 1;
            *c = 1;
        } else {
            *c += 1;
        }
        Some(ch)
    };

    let make_span = |sp: usize, sl: usize, sc: usize, ep: usize, el: usize, ec: usize| Span {
        file: file.to_string(),
        start_byte: sp,
        end_byte: ep,
        start_line: sl,
        start_col: sc,
        end_line: el,
        end_col: ec,
    };

    loop {
        let mut trivia: Vec<Trivia> = Vec::new();
        while pos < len {
            let b = bytes[pos];
            if b == b' ' || b == b'\t' || b == b'\r' || b == b'\n' {
                let (sp, sl, sc) = (pos, line, col);
                while pos < len && matches!(bytes[pos], b' ' | b'\t' | b'\r' | b'\n') {
                    advance_ch(&mut pos, &mut line, &mut col);
                }
                trivia.push(Trivia {
                    kind: "ws",
                    text: src[sp..pos].to_string(),
                    span: make_span(sp, sl, sc, pos, line, col),
                });
            } else if pos + 1 < len && bytes[pos] == b'/' && bytes[pos + 1] == b'/' {
                let (sp, sl, sc) = (pos, line, col);
                while pos < len && bytes[pos] != b'\n' {
                    advance_ch(&mut pos, &mut line, &mut col);
                }
                trivia.push(Trivia {
                    kind: "line_comment",
                    text: src[sp..pos].to_string(),
                    span: make_span(sp, sl, sc, pos, line, col),
                });
            } else if pos + 1 < len && bytes[pos] == b'/' && bytes[pos + 1] == b'*' {
                let (sp, sl, sc) = (pos, line, col);
                advance_ch(&mut pos, &mut line, &mut col);
                advance_ch(&mut pos, &mut line, &mut col);
                let mut closed = false;
                while pos < len {
                    if pos + 1 < len && bytes[pos] == b'*' && bytes[pos + 1] == b'/' {
                        advance_ch(&mut pos, &mut line, &mut col);
                        advance_ch(&mut pos, &mut line, &mut col);
                        closed = true;
                        break;
                    }
                    advance_ch(&mut pos, &mut line, &mut col);
                }
                let spn = make_span(sp, sl, sc, pos, line, col);
                if !closed {
                    diags.push(Diagnostic::error("E1002", "Unterminated block comment", Some(spn.clone())));
                }
                trivia.push(Trivia { kind: "block_comment", text: src[sp..pos].to_string(), span: spn });
            } else {
                break;
            }
        }

        let (sp, sl, sc) = (pos, line, col);
        if pos >= len {
            tokens.push(Token {
                kind: TokenKind::Eof,
                text: String::new(),
                span: make_span(sp, sl, sc, pos, line, col),
                leading_trivia: trivia,
            });
            break;
        }

        let ch = src[pos..].chars().next().unwrap();

        if expect_version && ch.is_ascii_digit() {
            expect_version = false;
            while pos < len && bytes[pos].is_ascii_digit() {
                advance_ch(&mut pos, &mut line, &mut col);
            }
            if pos < len && bytes[pos] == b'.' {
                advance_ch(&mut pos, &mut line, &mut col);
                while pos < len && bytes[pos].is_ascii_digit() {
                    advance_ch(&mut pos, &mut line, &mut col);
                }
                if pos < len && bytes[pos] == b'.' {
                    advance_ch(&mut pos, &mut line, &mut col);
                    while pos < len && bytes[pos].is_ascii_digit() {
                        advance_ch(&mut pos, &mut line, &mut col);
                    }
                }
            }
            tokens.push(Token {
                kind: TokenKind::VersionNum,
                text: src[sp..pos].to_string(),
                span: make_span(sp, sl, sc, pos, line, col),
                leading_trivia: trivia,
            });
            continue;
        }

        if ch == '@' {
            if src[pos..].starts_with("@version") {
                let end = pos + 8;
                let ok = end >= len || !(bytes[end].is_ascii_alphanumeric() || bytes[end] == b'_');
                if ok {
                    for _ in 0..8 {
                        advance_ch(&mut pos, &mut line, &mut col);
                    }
                    expect_version = true;
                    tokens.push(Token {
                        kind: TokenKind::AtVersion,
                        text: "@version".to_string(),
                        span: make_span(sp, sl, sc, pos, line, col),
                        leading_trivia: trivia,
                    });
                    continue;
                }
            }
            advance_ch(&mut pos, &mut line, &mut col);
            tokens.push(Token {
                kind: TokenKind::At,
                text: "@".to_string(),
                span: make_span(sp, sl, sc, pos, line, col),
                leading_trivia: trivia,
            });
            continue;
        }

        if ch == '"' {
            advance_ch(&mut pos, &mut line, &mut col);
            let mut esc = false;
            let mut closed = false;
            while let Some(c) = advance_ch(&mut pos, &mut line, &mut col) {
                if esc {
                    esc = false;
                } else if c == '\\' {
                    esc = true;
                } else if c == '"' {
                    closed = true;
                    break;
                } else if c == '\n' {
                    break;
                }
            }
            let spn = make_span(sp, sl, sc, pos, line, col);
            if !closed {
                diags.push(Diagnostic::error("E1002", "Unterminated string literal", Some(spn.clone())));
            }
            tokens.push(Token {
                kind: TokenKind::StringLit,
                text: src[sp..pos].to_string(),
                span: spn,
                leading_trivia: trivia,
            });
            continue;
        }

        if ch.is_ascii_digit() {
            while pos < len && bytes[pos].is_ascii_digit() {
                advance_ch(&mut pos, &mut line, &mut col);
            }
            if pos + 1 < len && bytes[pos] == b'.' && bytes[pos + 1].is_ascii_digit() {
                advance_ch(&mut pos, &mut line, &mut col);
                while pos < len && bytes[pos].is_ascii_digit() {
                    advance_ch(&mut pos, &mut line, &mut col);
                }
            }
            tokens.push(Token {
                kind: TokenKind::Number,
                text: src[sp..pos].to_string(),
                span: make_span(sp, sl, sc, pos, line, col),
                leading_trivia: trivia,
            });
            if let Some(u) = match_unit_at(src, pos) {
                let (usp, usl, usc) = (pos, line, col);
                for _ in 0..u.len() {
                    advance_ch(&mut pos, &mut line, &mut col);
                }
                tokens.push(Token {
                    kind: TokenKind::Unit,
                    text: u.to_string(),
                    span: make_span(usp, usl, usc, pos, line, col),
                    leading_trivia: Vec::new(),
                });
            }
            continue;
        }

        if tokens.last().map(|t| &t.kind) == Some(&TokenKind::Number) {
            if let Some(u) = match_unit_at(src, pos) {
                if u != "%" {
                    for _ in 0..u.len() {
                        advance_ch(&mut pos, &mut line, &mut col);
                    }
                    tokens.push(Token {
                        kind: TokenKind::Unit,
                        text: u.to_string(),
                        span: make_span(sp, sl, sc, pos, line, col),
                        leading_trivia: trivia,
                    });
                    continue;
                }
            }
        }

        if ch.is_ascii_alphabetic() || ch == '_' {
            while pos < len && (bytes[pos].is_ascii_alphanumeric() || bytes[pos] == b'_') {
                advance_ch(&mut pos, &mut line, &mut col);
            }
            let text = &src[sp..pos];
            let kind = match text {
                "import" => TokenKind::Import,
                "as" => TokenKind::As,
                "let" => TokenKind::Let,
                "require" => TokenKind::Require,
                "prefer" => TokenKind::Prefer,
                "weight" => TokenKind::Weight,
                "true" => TokenKind::True,
                "false" => TokenKind::False,
                _ => TokenKind::Ident,
            };
            tokens.push(Token {
                kind,
                text: text.to_string(),
                span: make_span(sp, sl, sc, pos, line, col),
                leading_trivia: trivia,
            });
            continue;
        }

        let two = if pos + 1 < len { &src[pos..pos + 2] } else { "" };
        let two_kind = match two {
            "==" => Some(TokenKind::EqEq),
            "!=" => Some(TokenKind::Neq),
            "<=" => Some(TokenKind::Lte),
            ">=" => Some(TokenKind::Gte),
            _ => None,
        };
        if let Some(tk) = two_kind {
            advance_ch(&mut pos, &mut line, &mut col);
            advance_ch(&mut pos, &mut line, &mut col);
            tokens.push(Token {
                kind: tk,
                text: two.to_string(),
                span: make_span(sp, sl, sc, pos, line, col),
                leading_trivia: trivia,
            });
            continue;
        }

        let one_kind = match ch {
            '{' => Some(TokenKind::LBrace),
            '}' => Some(TokenKind::RBrace),
            '(' => Some(TokenKind::LParen),
            ')' => Some(TokenKind::RParen),
            '[' => Some(TokenKind::LBracket),
            ']' => Some(TokenKind::RBracket),
            ':' => Some(TokenKind::Colon),
            ';' => Some(TokenKind::Semicolon),
            ',' => Some(TokenKind::Comma),
            '.' => Some(TokenKind::Dot),
            '=' => Some(TokenKind::Eq),
            '<' => Some(TokenKind::Lt),
            '>' => Some(TokenKind::Gt),
            '+' => Some(TokenKind::Plus),
            '-' => Some(TokenKind::Minus),
            '*' => Some(TokenKind::Star),
            '/' => Some(TokenKind::Slash),
            '!' => Some(TokenKind::Bang),
            _ => None,
        };
        if let Some(ok) = one_kind {
            advance_ch(&mut pos, &mut line, &mut col);
            tokens.push(Token {
                kind: ok,
                text: ch.to_string(),
                span: make_span(sp, sl, sc, pos, line, col),
                leading_trivia: trivia,
            });
            continue;
        }

        advance_ch(&mut pos, &mut line, &mut col);
        diags.push(Diagnostic::error(
            "E1002",
            format!("Unexpected character '{}'", ch),
            Some(make_span(sp, sl, sc, pos, line, col)),
        ));
    }
    tokens
}

fn match_unit_at(src: &str, idx: usize) -> Option<&'static str> {
    let tail = &src[idx..];
    for u in UNITS {
        if tail.starts_with(u.name) {
            if u.name == "%" {
                return Some(u.name);
            }
            let after = &tail[u.name.len()..];
            if let Some(c) = after.chars().next() {
                if c.is_ascii_alphanumeric() || c == '_' {
                    continue;
                }
            }
            if lookup_unit(u.name).is_some() {
                return Some(u.name);
            }
        }
    }
    None
}

// --- AST ---

#[derive(Debug, Clone)]
pub enum Expr {
    Quantity(String, String, Span),
    Number(String, Span),
    Str(String, Span),
    Bool(bool, Span),
    Ident(String, Span),
    Ref(Vec<String>, Span),
    Call(String, Vec<Expr>, Span),
    Tuple(Vec<Expr>, Span),
    List(Vec<Expr>, Span),
    Unary(String, Box<Expr>, Span),
    Binary(String, Box<Expr>, Box<Expr>, Span),
}

#[derive(Debug, Clone)]
pub enum Member {
    Property { key: String, value: Expr, span: Span, leading: Vec<String> },
    Entity(EntityDecl),
    Const { name: String, value: Expr, span: Span, leading: Vec<String> },
    Constraint { kind: String, expr: Expr, weight: Option<String>, span: Span, leading: Vec<String> },
}

#[derive(Debug, Clone)]
pub struct EntityDecl {
    pub kind: String,
    pub name: String,
    pub members: Vec<Member>,
    pub span: Span,
    pub leading: Vec<String>,
}

#[derive(Debug, Clone)]
pub enum TopDecl {
    Import { path: String, alias: String, span: Span, leading: Vec<String> },
    Const { name: String, value: Expr, span: Span, leading: Vec<String> },
    Entity(EntityDecl),
}

#[derive(Debug, Clone)]
pub struct Document {
    pub version: String,
    pub version_span: Span,
    pub version_leading: Vec<String>,
    pub declarations: Vec<TopDecl>,
    pub trailing: Vec<String>,
}

fn comments_from(trivia: &[Trivia]) -> Vec<String> {
    trivia
        .iter()
        .filter(|t| t.kind == "line_comment" || t.kind == "block_comment")
        .map(|t| t.text.trim().to_string())
        .collect()
}

pub fn parse_source(src: &str, file: &str, diags: &mut Vec<Diagnostic>) -> Document {
    let tokens = tokenize(src, file, diags);
    let mut p = Parser { tokens, idx: 0, diags, file: file.to_string() };
    p.parse_document()
}

struct Parser<'a> {
    tokens: Vec<Token>,
    idx: usize,
    diags: &'a mut Vec<Diagnostic>,
    file: String,
}

impl<'a> Parser<'a> {
    fn cur(&self) -> &Token {
        &self.tokens[self.idx.min(self.tokens.len() - 1)]
    }
    fn peek_kind(&self, off: usize) -> TokenKind {
        self.tokens[(self.idx + off).min(self.tokens.len() - 1)].kind.clone()
    }
    fn advance(&mut self) -> Token {
        let t = self.cur().clone();
        if self.idx + 1 < self.tokens.len() {
            self.idx += 1;
        }
        t
    }
    fn expect(&mut self, kind: TokenKind, msg: &str) -> Option<Token> {
        if self.cur().kind == kind {
            Some(self.advance())
        } else {
            let sp = self.cur().span.clone();
            let found = self.cur().text.clone();
            self.diags.push(Diagnostic::error("E1002", format!("Expected {}, found '{}'", msg, found), Some(sp)));
            None
        }
    }
    fn sync(&mut self) {
        while !matches!(self.cur().kind, TokenKind::Semicolon | TokenKind::RBrace | TokenKind::Eof) {
            self.advance();
        }
        if self.cur().kind == TokenKind::Semicolon {
            self.advance();
        }
    }
    fn sync_top(&mut self) {
        self.sync();
        if self.cur().kind == TokenKind::RBrace {
            self.advance();
        }
    }

    fn parse_document(&mut self) -> Document {
        let mut version = "0.1".to_string();
        let mut version_span = Span::zero(&self.file);
        let mut version_leading = Vec::new();
        if self.cur().kind == TokenKind::AtVersion {
            let at = self.advance();
            version_leading = comments_from(&at.leading_trivia);
            if let Some(vt) = self.expect(TokenKind::VersionNum, "version number") {
                version = vt.text;
                version_span = at.span.clone();
                if let Some(s) = self.expect(TokenKind::Semicolon, "';'") {
                    version_span.end_byte = s.span.end_byte;
                }
            }
        } else {
            self.diags.push(Diagnostic::error("E1002", "Document must begin with '@version <major>.<minor>;'", Some(self.cur().span.clone())));
        }

        let mut declarations = Vec::new();
        while self.cur().kind != TokenKind::Eof {
            match self.cur().kind {
                TokenKind::Import => {
                    let kw = self.advance();
                    let leading = comments_from(&kw.leading_trivia);
                    let path = self.expect(TokenKind::StringLit, "import path").map(|t| t.text.trim_matches('"').to_string()).unwrap_or_default();
                    self.expect(TokenKind::As, "'as'");
                    let alias = self.expect(TokenKind::Ident, "alias").map(|t| t.text).unwrap_or_default();
                    let end = self.expect(TokenKind::Semicolon, "';'").map(|t| t.span.end_byte).unwrap_or(kw.span.end_byte);
                    let mut sp = kw.span;
                    sp.end_byte = end;
                    declarations.push(TopDecl::Import { path, alias, span: sp, leading });
                }
                TokenKind::Let => {
                    if let Some(Member::Const { name, value, span, leading }) = self.parse_const() {
                        declarations.push(TopDecl::Const { name, value, span, leading });
                    }
                }
                TokenKind::Ident => {
                    if let Some(e) = self.parse_entity() {
                        declarations.push(TopDecl::Entity(e));
                    } else {
                        self.sync_top();
                    }
                }
                _ => {
                    self.diags.push(Diagnostic::error("E1002", format!("Unexpected token '{}' at top level", self.cur().text), Some(self.cur().span.clone())));
                    self.sync_top();
                }
            }
        }
        let trailing = comments_from(&self.cur().leading_trivia);
        Document { version, version_span, version_leading, declarations, trailing }
    }

    fn parse_const(&mut self) -> Option<Member> {
        let kw = self.advance();
        let leading = comments_from(&kw.leading_trivia);
        let name = self.expect(TokenKind::Ident, "constant name")?.text;
        self.expect(TokenKind::Eq, "'='");
        let value = self.parse_expr()?;
        let s = self.expect(TokenKind::Semicolon, "';'");
        let mut span = kw.span;
        if let Some(semi) = s {
            span.end_byte = semi.span.end_byte;
        }
        Some(Member::Const { name, value, span, leading })
    }

    fn parse_entity(&mut self) -> Option<EntityDecl> {
        let kind_tok = self.advance();
        let leading = comments_from(&kind_tok.leading_trivia);
        let name = self.expect(TokenKind::Ident, "entity identifier")?.text;
        self.expect(TokenKind::LBrace, "'{'")?;
        let mut members = Vec::new();
        while !matches!(self.cur().kind, TokenKind::RBrace | TokenKind::Eof) {
            match self.cur().kind {
                TokenKind::Let => {
                    if let Some(m) = self.parse_const() {
                        members.push(m);
                    } else {
                        self.sync();
                    }
                }
                TokenKind::Require | TokenKind::Prefer => {
                    let kw = self.advance();
                    let lead = comments_from(&kw.leading_trivia);
                    if let Some(expr) = self.parse_expr() {
                        let weight = if self.cur().kind == TokenKind::Weight {
                            self.advance();
                            self.expect(TokenKind::Number, "weight number").map(|t| t.text)
                        } else {
                            None
                        };
                        let end = self.expect(TokenKind::Semicolon, "';'").map(|t| t.span.end_byte).unwrap_or(kw.span.end_byte);
                        let mut span = kw.span;
                        span.end_byte = end;
                        members.push(Member::Constraint { kind: kw.text, expr, weight, span, leading: lead });
                    } else {
                        self.sync();
                    }
                }
                TokenKind::Ident => {
                    match self.peek_kind(1) {
                        TokenKind::Colon => {
                            let kt = self.advance();
                            let lead = comments_from(&kt.leading_trivia);
                            self.advance(); // ':'
                            if let Some(val) = self.parse_expr() {
                                let end = self.expect(TokenKind::Semicolon, "';'").map(|t| t.span.end_byte).unwrap_or(kt.span.end_byte);
                                let mut span = kt.span;
                                span.end_byte = end;
                                members.push(Member::Property { key: kt.text, value: val, span, leading: lead });
                            } else {
                                self.sync();
                            }
                        }
                        TokenKind::Ident => {
                            if let Some(e) = self.parse_entity() {
                                members.push(Member::Entity(e));
                            } else {
                                self.sync();
                            }
                        }
                        _ => {
                            self.diags.push(Diagnostic::error("E1002", format!("Expected ':' or entity name after '{}'", self.cur().text), Some(self.cur().span.clone())));
                            self.sync();
                        }
                    }
                }
                _ => {
                    self.diags.push(Diagnostic::error("E1002", format!("Unexpected token '{}' in entity", self.cur().text), Some(self.cur().span.clone())));
                    self.sync();
                }
            }
        }
        let rb = self.expect(TokenKind::RBrace, "'}'");
        let mut span = kind_tok.span;
        if let Some(r) = rb {
            span.end_byte = r.span.end_byte;
        }
        Some(EntityDecl { kind: kind_tok.text, name, members, span, leading })
    }

    fn parse_expr(&mut self) -> Option<Expr> { self.parse_eq() }
    fn parse_eq(&mut self) -> Option<Expr> {
        let mut left = self.parse_cmp()?;
        while matches!(self.cur().kind, TokenKind::EqEq | TokenKind::Neq) {
            let op = self.advance();
            let right = self.parse_cmp()?;
            left = Expr::Binary(op.text, Box::new(left), Box::new(right), op.span);
        }
        Some(left)
    }
    fn parse_cmp(&mut self) -> Option<Expr> {
        let mut left = self.parse_sum()?;
        while matches!(self.cur().kind, TokenKind::Lt | TokenKind::Lte | TokenKind::Gt | TokenKind::Gte) {
            let op = self.advance();
            let right = self.parse_sum()?;
            left = Expr::Binary(op.text, Box::new(left), Box::new(right), op.span);
        }
        Some(left)
    }
    fn parse_sum(&mut self) -> Option<Expr> {
        let mut left = self.parse_prod()?;
        while matches!(self.cur().kind, TokenKind::Plus | TokenKind::Minus) {
            let op = self.advance();
            let right = self.parse_prod()?;
            left = Expr::Binary(op.text, Box::new(left), Box::new(right), op.span);
        }
        Some(left)
    }
    fn parse_prod(&mut self) -> Option<Expr> {
        let mut left = self.parse_unary()?;
        while matches!(self.cur().kind, TokenKind::Star | TokenKind::Slash) {
            let op = self.advance();
            let right = self.parse_unary()?;
            left = Expr::Binary(op.text, Box::new(left), Box::new(right), op.span);
        }
        Some(left)
    }
    fn parse_unary(&mut self) -> Option<Expr> {
        if matches!(self.cur().kind, TokenKind::Minus | TokenKind::Bang) {
            let op = self.advance();
            let inner = self.parse_unary()?;
            return Some(Expr::Unary(op.text, Box::new(inner), op.span));
        }
        self.parse_primary()
    }
    fn parse_primary(&mut self) -> Option<Expr> {
        let tok = self.cur().clone();
        match tok.kind {
            TokenKind::Number => {
                self.advance();
                if self.cur().kind == TokenKind::Unit {
                    let u = self.advance();
                    let mut sp = tok.span;
                    sp.end_byte = u.span.end_byte;
                    Some(Expr::Quantity(tok.text, u.text, sp))
                } else {
                    Some(Expr::Number(tok.text, tok.span))
                }
            }
            TokenKind::StringLit => {
                self.advance();
                let inner = tok.text.trim_matches('"').to_string();
                Some(Expr::Str(inner, tok.span))
            }
            TokenKind::True => { self.advance(); Some(Expr::Bool(true, tok.span)) }
            TokenKind::False => { self.advance(); Some(Expr::Bool(false, tok.span)) }
            TokenKind::At => {
                let at = self.advance();
                let first = self.expect(TokenKind::Ident, "identifier after '@'")?;
                let mut parts = vec![first.text];
                while self.cur().kind == TokenKind::Dot {
                    self.advance();
                    let nxt = self.expect(TokenKind::Ident, "identifier after '.'")?;
                    parts.push(nxt.text);
                }
                Some(Expr::Ref(parts, at.span))
            }
            TokenKind::Ident => {
                self.advance();
                if self.cur().kind == TokenKind::LParen {
                    self.advance();
                    let mut args = Vec::new();
                    if self.cur().kind != TokenKind::RParen {
                        args.push(self.parse_expr()?);
                        while self.cur().kind == TokenKind::Comma {
                            self.advance();
                            args.push(self.parse_expr()?);
                        }
                    }
                    self.expect(TokenKind::RParen, "')'");
                    Some(Expr::Call(tok.text, args, tok.span))
                } else {
                    Some(Expr::Ident(tok.text, tok.span))
                }
            }
            TokenKind::LParen => {
                let lp = self.advance();
                let first = self.parse_expr()?;
                if self.cur().kind == TokenKind::Comma {
                    let mut elems = vec![first];
                    while self.cur().kind == TokenKind::Comma {
                        self.advance();
                        elems.push(self.parse_expr()?);
                    }
                    self.expect(TokenKind::RParen, "')'");
                    Some(Expr::Tuple(elems, lp.span))
                } else {
                    self.expect(TokenKind::RParen, "')'");
                    Some(first)
                }
            }
            TokenKind::LBracket => {
                let lb = self.advance();
                let mut elems = Vec::new();
                if self.cur().kind != TokenKind::RBracket {
                    elems.push(self.parse_expr()?);
                    while self.cur().kind == TokenKind::Comma {
                        self.advance();
                        if self.cur().kind == TokenKind::RBracket { break; }
                        elems.push(self.parse_expr()?);
                    }
                }
                self.expect(TokenKind::RBracket, "']'");
                Some(Expr::List(elems, lb.span))
            }
            _ => {
                self.diags.push(Diagnostic::error("E1002", format!("Expected expression, found '{}'", tok.text), Some(tok.span)));
                None
            }
        }
    }
}

pub fn format_expr(e: &Expr) -> String {
    match e {
        Expr::Quantity(n, u, _) => if u == "INR" { format!("{} INR", n) } else { format!("{}{}", n, u) },
        Expr::Number(n, _) => n.clone(),
        Expr::Str(s, _) => format!("\"{}\"", s),
        Expr::Bool(b, _) => if *b { "true".into() } else { "false".into() },
        Expr::Ident(id, _) => id.clone(),
        Expr::Ref(parts, _) => format!("@{}", parts.join(".")),
        Expr::Call(f, args, _) => format!("{}({})", f, args.iter().map(format_expr).collect::<Vec<_>>().join(", ")),
        Expr::Tuple(es, _) => format!("({})", es.iter().map(format_expr).collect::<Vec<_>>().join(", ")),
        Expr::List(es, _) => format!("[{}]", es.iter().map(format_expr).collect::<Vec<_>>().join(", ")),
        Expr::Unary(op, inner, _) => format!("{}{}", op, format_expr(inner)),
        Expr::Binary(op, l, r, _) => format!("{} {} {}", format_expr(l), op, format_expr(r)),
    }
}

fn fmt_entity(e: &EntityDecl, depth: usize, out: &mut Vec<String>) {
    let ind = "  ".repeat(depth);
    for c in &e.leading { out.push(format!("{}{}", ind, c)); }
    out.push(format!("{}{} {} {{", ind, e.kind, e.name));
    let sub = "  ".repeat(depth + 1);
    for m in &e.members {
        match m {
            Member::Property { key, value, leading, .. } => {
                for c in leading { out.push(format!("{}{}", sub, c)); }
                out.push(format!("{}{}: {};", sub, key, format_expr(value)));
            }
            Member::Const { name, value, leading, .. } => {
                for c in leading { out.push(format!("{}{}", sub, c)); }
                out.push(format!("{}let {} = {};", sub, name, format_expr(value)));
            }
            Member::Constraint { kind, expr, weight, leading, .. } => {
                for c in leading { out.push(format!("{}{}", sub, c)); }
                let w = weight.as_ref().map(|x| format!(" weight {}", x)).unwrap_or_default();
                out.push(format!("{}{} {}{};", sub, kind, format_expr(expr), w));
            }
            Member::Entity(ch) => fmt_entity(ch, depth + 1, out),
        }
    }
    out.push(format!("{}}}", ind));
}

pub fn format_document(doc: &Document) -> String {
    let mut out = doc.version_leading.clone();
    out.push(format!("@version {};", doc.version));
    for d in &doc.declarations {
        match d {
            TopDecl::Import { path, alias, leading, .. } => {
                out.extend(leading.clone());
                out.push(format!("import \"{}\" as {};", path, alias));
            }
            TopDecl::Const { name, value, leading, .. } => {
                out.extend(leading.clone());
                out.push(format!("let {} = {};", name, format_expr(value)));
            }
            TopDecl::Entity(e) => fmt_entity(e, 0, &mut out),
        }
    }
    out.extend(doc.trailing.clone());
    out.join("\n") + "\n"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_and_formats_preserving_header_comment() {
        let src = "// header\n@version 0.3;\nproject p {\n  units: mm;\n}\n";
        let mut diags = Vec::new();
        let doc = parse_source(src, "test.arch", &mut diags);
        assert!(diags.is_empty(), "{:?}", diags);
        let fmt = format_document(&doc);
        assert!(fmt.starts_with("// header\n@version 0.3;"));
    }
}
