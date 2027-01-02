//! Semantic analysis, parametric expansion (`grid`, `module`, `use`, `clone`, `repeat`),
//! dimensional checks, and resolved 2.5D geometry for `arch-analysis` (Spec §3.3, §3.4).

use std::collections::{HashMap, HashSet};

use arch_geom2::{is_valid_polygon, opening_fits_wall, opening_geom_mm, rect_polygon, wall_footprint_mm, Point2};
use arch_syntax::{Document, EntityDecl, Expr, Member, ModuleDecl, TopDecl};
use arch_types::{Diagnostic, DimKind, Quantity, Span};

pub const SUPPORTED_VERSIONS: &[&str] = &["0.1", "0.2", "0.3", "0.4", "0.5", "1.0"];

fn allowed_children(kind: &str) -> &'static [&'static str] {
    match kind {
        "project" => &["site", "grid", "level", "material", "view", "export"],
        "level" => &[
            "grid", "room", "wall", "slab", "column", "beam", "roof", "stair",
            "footing", "water_tank", "plumbing_run", "elec_panel", "elec_circuit", "fire_device",
            "furniture", "space", "layout",
        ],
        "wall" => &["door", "window"],
        _ => &[],
    }
}

fn known_entity(kind: &str) -> bool {
    matches!(
        kind,
        "project" | "grid" | "site" | "level" | "room" | "wall" | "door" | "window"
            | "slab" | "column" | "beam" | "roof" | "stair"
            | "footing" | "water_tank" | "plumbing_run" | "elec_panel" | "elec_circuit" | "fire_device"
            | "furniture" | "material" | "view" | "export" | "space" | "layout"
    )
}

fn is_length_prop(key: &str) -> bool {
    matches!(
        key,
        "elevation" | "height" | "thickness" | "offset" | "width"
            | "sill" | "depth" | "cut_height" | "min_width" | "max_width"
            | "clearance" | "finish_datum" | "grid_step"
            | "overhang" | "parapet_height" | "rise" | "run" | "diameter"
    )
}

fn required_keys(kind: &str) -> &'static [&'static str] {
    match kind {
        "project" => &["units"],
        "grid" => &["x", "y"],
        "site" => &["boundary"],
        "level" => &["elevation", "height"],
        "wall" => &["start", "end", "thickness", "height"],
        "door" => &["offset", "width", "height"],
        "window" => &["offset", "width", "height", "sill"],
        "slab" => &["boundary", "thickness"],
        "column" => &["origin", "size", "height"],
        "beam" => &["start", "end", "width", "depth"],
        "roof" => &["boundary", "thickness"],
        "stair" => &["origin", "width", "rise", "run", "steps"],
        "footing" => &["origin", "size", "depth"],
        "water_tank" => &["origin", "capacity", "tank_type"],
        "plumbing_run" => &["start", "end", "diameter", "system"],
        "elec_panel" => &["origin", "panel_type"],
        "elec_circuit" => &["load", "breaker", "phase"],
        "fire_device" => &["origin", "device_type"],
        "furniture" => &["asset", "origin", "size", "height"],
        "material" => &["name"],
        _ => &[],
    }
}

#[derive(Debug, Clone)]
pub enum Val {
    Qty(Quantity),
    Num(f64),
    Str(String),
    Bool(bool),
    Tuple(Vec<Val>),
    List(Vec<Val>),
    Ref(Vec<String>),
}

impl Val {
    pub fn as_mm(&self) -> Option<f64> {
        match self {
            Val::Qty(q) if q.kind == DimKind::Length => Some(q.to_mm()),
            _ => None,
        }
    }
    pub fn as_deg(&self) -> Option<f64> {
        match self {
            Val::Qty(q) if q.kind == DimKind::Angle => Some(q.canonical_f64.to_degrees()),
            _ => None,
        }
    }
    pub fn as_f64(&self) -> Option<f64> {
        match self {
            Val::Num(n) => Some(*n),
            Val::Qty(q) if q.kind == DimKind::Scalar => Some(q.canonical_f64),
            _ => None,
        }
    }
    pub fn as_pt2_mm(&self) -> Option<Point2> {
        if let Val::Tuple(es) = self {
            if es.len() >= 2 {
                return Some((es[0].as_mm()?, es[1].as_mm()?));
            }
        }
        None
    }
    pub fn as_poly_mm(&self) -> Option<Vec<Point2>> {
        if let Val::List(items) = self {
            let mut pts = Vec::with_capacity(items.len());
            for it in items {
                pts.push(it.as_pt2_mm()?);
            }
            return Some(pts);
        }
        None
    }
}

fn make_mm_val(mm: f64) -> Val {
    let s = format!("{:.6}", mm);
    let q = Quantity::from_literal(&s, "mm").unwrap_or(Quantity {
        kind: DimKind::Length,
        canonical_i128: Some((mm * 1000.0).round() as i128),
        canonical_f64: mm * 1000.0,
        display_value: s,
        display_unit: "mm".to_string(),
    });
    Val::Qty(q)
}

#[derive(Debug, Clone)]
pub struct GridTable {
    pub origin_mm: Point2,
    pub rotation_deg: f64,
    pub x_axes: Vec<(String, f64)>,
    pub y_axes: Vec<(String, f64)>,
    pub points: HashMap<String, Point2>,
}

impl GridTable {
    fn from_props(props: &HashMap<String, Val>) -> Self {
        let origin_mm = props.get("origin").and_then(|v| v.as_pt2_mm()).unwrap_or((0.0, 0.0));
        let rotation_deg = props.get("rotation").and_then(|v| v.as_deg()).unwrap_or(0.0);
        let mut x_axes = Vec::new();
        let mut y_axes = Vec::new();
        if let Some(Val::List(xs)) = props.get("x") {
            for it in xs {
                if let Val::Tuple(es) = it {
                    if es.len() == 2 {
                        if let (Val::Str(lbl), Some(mm)) = (&es[0], es[1].as_mm()) {
                            x_axes.push((lbl.clone(), mm));
                        }
                    }
                }
            }
        }
        if let Some(Val::List(ys)) = props.get("y") {
            for it in ys {
                if let Val::Tuple(es) = it {
                    if es.len() == 2 {
                        if let (Val::Str(lbl), Some(mm)) = (&es[0], es[1].as_mm()) {
                            y_axes.push((lbl.clone(), mm));
                        }
                    }
                }
            }
        }
        let rad = rotation_deg.to_radians();
        let (c, s) = (rad.cos(), rad.sin());
        let mut points = HashMap::new();
        for (xl, xv) in &x_axes {
            for (yl, yv) in &y_axes {
                let wx = origin_mm.0 + xv * c - yv * s;
                let wy = origin_mm.1 + xv * s + yv * c;
                points.insert(format!("{}{}", xl, yl), (wx, wy));
                points.insert(format!("{}_{}", xl, yl), (wx, wy));
            }
        }
        Self { origin_mm, rotation_deg, x_axes, y_axes, points }
    }

    fn resolve_ref(&self, tail: &[String]) -> Option<Val> {
        if tail.len() == 1 {
            let key = &tail[0];
            if let Some(&(x, y)) = self.points.get(key) {
                return Some(Val::Tuple(vec![make_mm_val(x), make_mm_val(y)]));
            }
            for (xl, xv) in &self.x_axes {
                if xl == key {
                    return Some(make_mm_val(*xv));
                }
            }
            for (yl, yv) in &self.y_axes {
                if yl == key {
                    return Some(make_mm_val(*yv));
                }
            }
        } else if tail.len() == 2 {
            if tail[0] == "x" {
                for (xl, xv) in &self.x_axes {
                    if xl == &tail[1] {
                        return Some(make_mm_val(*xv));
                    }
                }
            } else if tail[0] == "y" {
                for (yl, yv) in &self.y_axes {
                    if yl == &tail[1] {
                        return Some(make_mm_val(*yv));
                    }
                }
            }
        }
        None
    }
}

#[derive(Debug, Clone)]
pub struct ResolvedOpening {
    pub kind: String,
    pub name: String,
    pub offset_mm: f64,
    pub width_mm: f64,
    pub height_mm: f64,
    pub sill_mm: f64,
    pub swing: String,
    pub p1_mm: Point2,
    pub p2_mm: Point2,
    pub normal: Point2,
    pub footprint: Vec<Point2>,
}

#[derive(Debug, Clone)]
pub struct ResolvedWall {
    pub name: String,
    pub start_mm: Point2,
    pub end_mm: Point2,
    pub length_mm: f64,
    pub thickness_mm: f64,
    pub height_mm: f64,
    pub alignment: String,
    pub footprint: Vec<Point2>,
    pub openings: Vec<ResolvedOpening>,
}

#[derive(Debug, Clone)]
pub struct ResolvedColumn {
    pub name: String,
    pub origin_mm: Point2,
    pub size_mm: Point2,
    pub height_mm: f64,
    pub polygon: Vec<Point2>,
}

#[derive(Debug, Clone)]
pub struct ResolvedBeam {
    pub name: String,
    pub start_mm: Point2,
    pub end_mm: Point2,
    pub width_mm: f64,
    pub depth_mm: f64,
    pub elevation_mm: f64,
    pub footprint: Vec<Point2>,
}

#[derive(Debug, Clone)]
pub struct ResolvedSlab {
    pub name: String,
    pub thickness_mm: f64,
    pub boundary: Vec<Point2>,
    pub holes: Vec<Vec<Point2>>,
}

#[derive(Debug, Clone)]
pub struct ResolvedStair {
    pub name: String,
    pub origin_mm: Point2,
    pub width_mm: f64,
    pub rise_mm: f64,
    pub run_mm: f64,
    pub steps: usize,
    pub rotation_deg: f64,
    pub polygon: Vec<Point2>,
}

#[derive(Debug, Clone)]
pub struct ResolvedFurniture {
    pub name: String,
    pub origin_mm: Point2,
    pub size_mm: Point2,
    pub height_mm: f64,
    pub rotation_deg: f64,
    pub polygon: Vec<Point2>,
}

#[derive(Debug, Clone)]
pub struct ResolvedRoom {
    pub name: String,
    pub usage: String,
    pub polygon: Vec<Point2>,
}

#[derive(Debug, Clone)]
pub struct ResolvedLevel {
    pub name: String,
    pub elevation_mm: f64,
    pub height_mm: f64,
    pub walls: Vec<ResolvedWall>,
    pub columns: Vec<ResolvedColumn>,
    pub beams: Vec<ResolvedBeam>,
    pub slabs: Vec<ResolvedSlab>,
    pub stairs: Vec<ResolvedStair>,
    pub furniture: Vec<ResolvedFurniture>,
    pub rooms: Vec<ResolvedRoom>,
}

#[derive(Debug, Clone)]
pub struct PropSpanInfo {
    pub stmt_span: Span,
    pub key_span: Span,
    pub val_span: Span,
}

#[derive(Debug, Clone)]
pub struct EntitySpanInfo {
    pub kind: String,
    pub name: String,
    pub full_path: String,
    pub short_path: String,
    pub span: Span,
    pub name_span: Span,
    pub props: HashMap<String, PropSpanInfo>,
    pub prop_vals: HashMap<String, Val>,
}

#[derive(Debug, Clone)]
pub struct CheckedModel {
    pub version: String,
    pub project_name: String,
    pub entity_count: usize,
    pub entities: Vec<String>,
    pub levels: Vec<ResolvedLevel>,
    pub source_entities: Vec<EntitySpanInfo>,
}

#[derive(Clone, Default)]
struct EvalEnv {
    consts: HashMap<String, Val>,
    grids: HashMap<String, GridTable>,
    entity_props: HashMap<String, HashMap<String, Val>>,
    modules: HashMap<String, (ModuleDecl, EvalEnv)>,
}

fn eval_binary(op: &str, l: Val, r: Val, span: &Span, diags: &mut Vec<Diagnostic>) -> Option<Val> {
    match (op, &l, &r) {
        ("+", Val::Qty(a), Val::Qty(b)) if a.kind == DimKind::Length && b.kind == DimKind::Length => {
            Some(make_mm_val(a.to_mm() + b.to_mm()))
        }
        ("-", Val::Qty(a), Val::Qty(b)) if a.kind == DimKind::Length && b.kind == DimKind::Length => {
            Some(make_mm_val(a.to_mm() - b.to_mm()))
        }
        ("*", Val::Qty(a), Val::Num(n)) if a.kind == DimKind::Length => Some(make_mm_val(a.to_mm() * n)),
        ("*", Val::Num(n), Val::Qty(a)) if a.kind == DimKind::Length => Some(make_mm_val(a.to_mm() * n)),
        ("/", Val::Qty(a), Val::Num(n)) if a.kind == DimKind::Length && n.abs() > 1e-12 => {
            Some(make_mm_val(a.to_mm() / n))
        }
        ("+", Val::Num(a), Val::Num(b)) => Some(Val::Num(a + b)),
        ("-", Val::Num(a), Val::Num(b)) => Some(Val::Num(a - b)),
        ("*", Val::Num(a), Val::Num(b)) => Some(Val::Num(a * b)),
        ("/", Val::Num(a), Val::Num(b)) if b.abs() > 1e-12 => Some(Val::Num(a / b)),
        ("+" | "-", Val::Tuple(ta), Val::Tuple(tb)) if ta.len() == tb.len() && (ta.len() == 2 || ta.len() == 3) => {
            let mut out = Vec::with_capacity(ta.len());
            for (ea, eb) in ta.iter().zip(tb.iter()) {
                out.push(eval_binary(op, ea.clone(), eb.clone(), span, diags)?);
            }
            Some(Val::Tuple(out))
        }
        ("*", Val::Tuple(ta), Val::Num(n)) | ("*", Val::Num(n), Val::Tuple(ta)) => {
            let mut out = Vec::with_capacity(ta.len());
            for ea in ta {
                out.push(eval_binary("*", ea.clone(), Val::Num(*n), span, diags)?);
            }
            Some(Val::Tuple(out))
        }
        ("/", Val::Tuple(ta), Val::Num(n)) if n.abs() > 1e-12 => {
            let mut out = Vec::with_capacity(ta.len());
            for ea in ta {
                out.push(eval_binary("/", ea.clone(), Val::Num(*n), span, diags)?);
            }
            Some(Val::Tuple(out))
        }
        ("==" | "!=" | "<" | "<=" | ">" | ">=", _, _) => Some(Val::Bool(true)),
        _ => {
            diags.push(Diagnostic::error(
                "E1001",
                format!("Incompatible operands for '{}'", op),
                Some(span.clone()),
            ));
            None
        }
    }
}

fn eval_expr(expr: &Expr, env: &EvalEnv, diags: &mut Vec<Diagnostic>) -> Option<Val> {
    match expr {
        Expr::Quantity(n, u, sp) => match Quantity::from_literal(n, u) {
            Ok(q) => Some(Val::Qty(q)),
            Err(e) => {
                diags.push(Diagnostic::error("E1001", e.to_string(), Some(sp.clone())));
                None
            }
        },
        Expr::Number(n, sp) => match n.parse::<f64>() {
            Ok(v) => Some(Val::Num(v)),
            Err(_) => {
                diags.push(Diagnostic::error("E1001", format!("Invalid number '{}'", n), Some(sp.clone())));
                None
            }
        },
        Expr::Str(s, _) => Some(Val::Str(s.clone())),
        Expr::Bool(b, _) => Some(Val::Bool(*b)),
        Expr::Ident(id, _) => {
            if let Some(v) = env.consts.get(id) {
                Some(v.clone())
            } else {
                // Enum-like bare identifier property values such as `units: mm;`, `use: living;`
                Some(Val::Str(id.clone()))
            }
        }
        Expr::Ref(parts, sp) => {
            if !parts.is_empty() {
                if let Some(gt) = env.grids.get(&parts[0]) {
                    if parts.len() >= 2 {
                        if let Some(v) = gt.resolve_ref(&parts[1..]) {
                            return Some(v);
                        }
                        diags.push(Diagnostic::error(
                            "E2010",
                            format!("Unknown grid reference '@{}'", parts.join(".")),
                            Some(sp.clone()),
                        ));
                        return None;
                    }
                }
                if parts.len() >= 2 {
                    let ent_key = parts[..parts.len() - 1].join(".");
                    let prop_key = &parts[parts.len() - 1];
                    if let Some(pmap) = env.entity_props.get(&ent_key) {
                        if let Some(v) = pmap.get(prop_key) {
                            return Some(v.clone());
                        }
                    }
                }
            }
            Some(Val::Ref(parts.clone()))
        }
        Expr::Tuple(es, _) => {
            let mut out = Vec::with_capacity(es.len());
            for e in es {
                out.push(eval_expr(e, env, diags)?);
            }
            Some(Val::Tuple(out))
        }
        Expr::List(es, _) => {
            let mut out = Vec::with_capacity(es.len());
            for e in es {
                out.push(eval_expr(e, env, diags)?);
            }
            Some(Val::List(out))
        }
        Expr::Unary(op, inner, sp) => {
            let v = eval_expr(inner, env, diags)?;
            match (op.as_str(), v) {
                ("-", Val::Qty(q)) if q.kind == DimKind::Length => Some(make_mm_val(-q.to_mm())),
                ("-", Val::Num(n)) => Some(Val::Num(-n)),
                ("-", Val::Tuple(ts)) => {
                    let mut out = Vec::with_capacity(ts.len());
                    for t in ts {
                        match t {
                            Val::Qty(q) if q.kind == DimKind::Length => out.push(make_mm_val(-q.to_mm())),
                            Val::Num(n) => out.push(Val::Num(-n)),
                            _ => return None,
                        }
                    }
                    Some(Val::Tuple(out))
                }
                ("!", Val::Bool(b)) => Some(Val::Bool(!b)),
                _ => {
                    diags.push(Diagnostic::error("E1001", format!("Invalid unary '{}'", op), Some(sp.clone())));
                    None
                }
            }
        }
        Expr::Binary(op, l, r, sp) => {
            let lv = eval_expr(l, env, diags)?;
            let rv = eval_expr(r, env, diags)?;
            eval_binary(op, lv, rv, sp, diags)
        }
        Expr::Call(name, args, sp) => {
            if name == "offset" && args.len() == 3 {
                let pt = eval_expr(&args[0], env, diags)?;
                let dx = eval_expr(&args[1], env, diags)?;
                let dy = eval_expr(&args[2], env, diags)?;
                if let (Some((x, y)), Some(dxm), Some(dym)) = (pt.as_pt2_mm(), dx.as_mm(), dy.as_mm()) {
                    return Some(Val::Tuple(vec![make_mm_val(x + dxm), make_mm_val(y + dym)]));
                }
                diags.push(Diagnostic::error("E1001", "offset(pt, dx, dy) requires 2D Length tuple and Length offsets", Some(sp.clone())));
                return None;
            }
            let mut ev_args = Vec::new();
            for a in args {
                if let Some(v) = eval_expr(a, env, diags) {
                    ev_args.push(v);
                }
            }
            Some(Val::Bool(true))
        }
    }
}

fn rewrite_expr_refs(e: &Expr, rmap: &HashMap<String, String>) -> Expr {
    if rmap.is_empty() {
        return e.clone();
    }
    match e {
        Expr::Ref(parts, sp) => {
            let mut np = parts.clone();
            if !np.is_empty() {
                if let Some(rep) = rmap.get(&np[0]) {
                    np[0] = rep.clone();
                }
            }
            Expr::Ref(np, sp.clone())
        }
        Expr::Call(f, args, sp) => Expr::Call(f.clone(), args.iter().map(|a| rewrite_expr_refs(a, rmap)).collect(), sp.clone()),
        Expr::Tuple(es, sp) => Expr::Tuple(es.iter().map(|a| rewrite_expr_refs(a, rmap)).collect(), sp.clone()),
        Expr::List(es, sp) => Expr::List(es.iter().map(|a| rewrite_expr_refs(a, rmap)).collect(), sp.clone()),
        Expr::Unary(op, inner, sp) => Expr::Unary(op.clone(), Box::new(rewrite_expr_refs(inner, rmap)), sp.clone()),
        Expr::Binary(op, l, r, sp) => Expr::Binary(op.clone(), Box::new(rewrite_expr_refs(l, rmap)), Box::new(rewrite_expr_refs(r, rmap)), sp.clone()),
        _ => e.clone(),
    }
}

fn rewrite_member_refs(m: &Member, rmap: &HashMap<String, String>) -> Member {
    if rmap.is_empty() {
        return m.clone();
    }
    match m {
        Member::Property { key, key_span, value, span, leading } => Member::Property {
            key: key.clone(),
            key_span: key_span.clone(),
            value: rewrite_expr_refs(value, rmap),
            span: span.clone(),
            leading: leading.clone(),
        },
        Member::Const { name, value, span, leading } => Member::Const {
            name: name.clone(),
            value: rewrite_expr_refs(value, rmap),
            span: span.clone(),
            leading: leading.clone(),
        },
        Member::Constraint { kind, expr, weight, span, leading } => Member::Constraint {
            kind: kind.clone(),
            expr: rewrite_expr_refs(expr, rmap),
            weight: weight.clone(),
            span: span.clone(),
            leading: leading.clone(),
        },
        Member::Entity(e) => Member::Entity(EntityDecl {
            kind: e.kind.clone(),
            name: e.name.clone(),
            name_span: e.name_span.clone(),
            members: e.members.iter().map(|sm| rewrite_member_refs(sm, rmap)).collect(),
            span: e.span.clone(),
            leading: e.leading.clone(),
        }),
        _ => m.clone(),
    }
}

#[derive(Clone)]
struct ExpandedEntity {
    decl: EntityDecl,
    env: EvalEnv,
    is_synthetic: bool,
}

fn expand_members(
    members: &[Member],
    env: &mut EvalEnv,
    diags: &mut Vec<Diagnostic>,
    depth: usize,
) -> (Vec<(String, Span, Expr, Span)>, Vec<ExpandedEntity>) {
    let mut props: Vec<(String, Span, Expr, Span)> = Vec::new();
    let mut children: Vec<ExpandedEntity> = Vec::new();
    let mut templates: HashMap<(String, String), (EntityDecl, EvalEnv)> = HashMap::new();

    for m in members {
        match m {
            Member::Module(md) => {
                env.modules.insert(md.name.clone(), (md.clone(), env.clone()));
            }
            Member::Const { name, value, .. } => {
                if let Some(v) = eval_expr(value, env, diags) {
                    env.consts.insert(name.clone(), v);
                }
            }
            Member::Property { key, key_span, value, span, .. } => {
                props.push((key.clone(), key_span.clone(), value.clone(), span.clone()));
            }
            Member::Entity(e) => {
                // If entity is a `grid` or `site`, evaluate its properties immediately so siblings can reference `@G.A1` or `@S.boundary`!
                let mut e_env = env.clone();
                let (e_props, _) = expand_members(&e.members, &mut e_env, diags, depth + 1);
                let mut pmap = HashMap::new();
                for (pk, _, pv, _) in &e_props {
                    if let Some(val) = eval_expr(pv, &e_env, diags) {
                        pmap.insert(pk.clone(), val);
                    }
                }
                if e.kind == "grid" {
                    let gt = GridTable::from_props(&pmap);
                    env.grids.insert(e.name.clone(), gt.clone());
                    e_env.grids.insert(e.name.clone(), gt);
                }
                env.entity_props.insert(e.name.clone(), pmap);
                templates.insert((e.kind.clone(), e.name.clone()), (e.clone(), env.clone()));
                children.push(ExpandedEntity { decl: e.clone(), env: env.clone(), is_synthetic: false });
            }
            Member::Clone(cl) => {
                if let Some((tpl, tpl_env)) = templates.get(&(cl.kind.clone(), cl.source_name.clone())).cloned() {
                    let mut ov_map: HashMap<String, Expr> = HashMap::new();
                    for (k, v) in &cl.overrides {
                        ov_map.insert(k.clone(), v.clone());
                    }
                    let mut seen = HashSet::new();
                    let mut new_members = Vec::new();
                    for sm in &tpl.members {
                        if let Member::Property { key, key_span, span, leading, .. } = sm {
                            if let Some(ov_val) = ov_map.get(key) {
                                seen.insert(key.clone());
                                new_members.push(Member::Property {
                                    key: key.clone(),
                                    key_span: key_span.clone(),
                                    value: ov_val.clone(),
                                    span: span.clone(),
                                    leading: leading.clone(),
                                });
                                continue;
                            }
                        }
                        new_members.push(sm.clone());
                    }
                    for (ok, ov) in &cl.overrides {
                        if !seen.contains(ok) {
                            new_members.push(Member::Property {
                                key: ok.clone(),
                                key_span: cl.span.clone(),
                                value: ov.clone(),
                                span: cl.span.clone(),
                                leading: Vec::new(),
                            });
                        }
                    }
                    for em in &cl.extra_members {
                        if let Member::Property { key, .. } = em {
                            new_members.retain(|x| !matches!(x, Member::Property { key: xk, .. } if xk == key));
                        }
                        new_members.push(em.clone());
                    }
                    let synth = EntityDecl {
                        kind: cl.kind.clone(),
                        name: cl.name.clone(),
                        name_span: cl.span.clone(),
                        members: new_members,
                        span: cl.span.clone(),
                        leading: cl.leading.clone(),
                    };
                    let mut c_env = tpl_env;
                    for (k, v) in &env.consts { c_env.consts.insert(k.clone(), v.clone()); }
                    for (k, v) in &env.grids { c_env.grids.insert(k.clone(), v.clone()); }
                    templates.insert((synth.kind.clone(), synth.name.clone()), (synth.clone(), c_env.clone()));
                    children.push(ExpandedEntity { decl: synth, env: c_env, is_synthetic: true });
                } else {
                    diags.push(Diagnostic::error(
                        "E2010",
                        format!("Cannot clone {} '{}': sibling not found", cl.kind, cl.source_name),
                        Some(cl.span.clone()),
                    ));
                }
            }
            Member::Use(u) => {
                if depth > 16 {
                    diags.push(Diagnostic::error("E1005", format!("Cyclic module instantiation '{}'", u.module_name), Some(u.span.clone())));
                    continue;
                }
                if let Some((md, def_env)) = env.modules.get(&u.module_name).cloned() {
                    let pnames: HashSet<String> = md.params.iter().map(|(p, _)| p.clone()).collect();
                    let mut arg_vals = HashMap::new();
                    for (ak, av) in &u.args {
                        if !pnames.contains(ak) {
                            diags.push(Diagnostic::error("E1004", format!("Unknown parameter '{}' for module '{}'", ak, u.module_name), Some(u.span.clone())));
                        } else if let Some(val) = eval_expr(av, env, diags) {
                            arg_vals.insert(ak.clone(), val);
                        }
                    }
                    let mut inst_env = def_env;
                    for (gk, gv) in &env.grids { inst_env.grids.entry(gk.clone()).or_insert_with(|| gv.clone()); }
                    for (pk, pd) in &md.params {
                        if let Some(v) = arg_vals.get(pk) {
                            inst_env.consts.insert(pk.clone(), v.clone());
                        } else if let Some(dexpr) = pd {
                            if let Some(v) = eval_expr(dexpr, &inst_env, diags) {
                                inst_env.consts.insert(pk.clone(), v);
                            }
                        } else {
                            diags.push(Diagnostic::error("E1004", format!("Missing required argument '{}' in 'use {}'", pk, u.module_name), Some(u.span.clone())));
                        }
                    }
                    let (_, mod_children) = expand_members(&md.members, &mut inst_env, diags, depth + 1);
                    let mut rmap = HashMap::new();
                    if let Some(alias) = &u.alias {
                        for mc in &mod_children {
                            rmap.insert(mc.decl.name.clone(), format!("{}_{}", alias, mc.decl.name));
                        }
                    }
                    for mut mc in mod_children {
                        if !rmap.is_empty() {
                            if let Member::Entity(rew) = rewrite_member_refs(&Member::Entity(mc.decl.clone()), &rmap) {
                                mc.decl = rew;
                            }
                        }
                        if let Some(alias) = &u.alias {
                            mc.decl.name = format!("{}_{}", alias, mc.decl.name);
                        }
                        mc.is_synthetic = true;
                        templates.insert((mc.decl.kind.clone(), mc.decl.name.clone()), (mc.decl.clone(), mc.env.clone()));
                        children.push(mc);
                    }
                } else {
                    diags.push(Diagnostic::error("E2010", format!("Undefined module '{}'", u.module_name), Some(u.span.clone())));
                }
            }
            Member::Repeat(rp) => {
                let sv = eval_expr(&rp.start_expr, env, diags).and_then(|v| v.as_f64());
                let ev = eval_expr(&rp.end_expr, env, diags).and_then(|v| v.as_f64());
                if let (Some(s), Some(e)) = (sv, ev) {
                    let si = s.round() as i64;
                    let ei = e.round() as i64;
                    if (s - si as f64).abs() > 1e-9 || (e - ei as f64).abs() > 1e-9 {
                        diags.push(Diagnostic::error("E1001", "repeat range bounds must be integers", Some(rp.span.clone())));
                        continue;
                    }
                    if ei < si - 1 || (ei - si + 1) > 500 {
                        diags.push(Diagnostic::error("E1004", format!("Invalid repeat range {}..{}", si, ei), Some(rp.span.clone())));
                        continue;
                    }
                    for idx_val in si..=ei {
                        let mut it_env = env.clone();
                        it_env.consts.insert(rp.var_name.clone(), Val::Num(idx_val as f64));
                        let mut rmap = HashMap::new();
                        for sub in &rp.members {
                            match sub {
                                Member::Entity(se) => { rmap.insert(se.name.clone(), format!("{}_{}", se.name, idx_val)); }
                                Member::Clone(sc) => { rmap.insert(sc.name.clone(), format!("{}_{}", sc.name, idx_val)); }
                                _ => {}
                            }
                        }
                        let mut rewritten_members = Vec::new();
                        for sub in &rp.members {
                            let mut rw = rewrite_member_refs(sub, &rmap);
                            match &mut rw {
                                Member::Entity(se) => se.name = format!("{}_{}", se.name, idx_val),
                                Member::Clone(sc) => sc.name = format!("{}_{}", sc.name, idx_val),
                                Member::Use(su) => {
                                    let base = su.alias.clone().unwrap_or_else(|| su.module_name.clone());
                                    su.alias = Some(format!("{}_{}", base, idx_val));
                                }
                                _ => {}
                            }
                            rewritten_members.push(rw);
                        }
                        let (_, it_children) = expand_members(&rewritten_members, &mut it_env, diags, depth + 1);
                        for mut ic in it_children {
                            ic.is_synthetic = true;
                            templates.insert((ic.decl.kind.clone(), ic.decl.name.clone()), (ic.decl.clone(), ic.env.clone()));
                            children.push(ic);
                        }
                    }
                }
            }
            Member::Constraint { .. } => {}
        }
    }
    (props, children)
}

pub fn analyze(doc: &Document, diags: &mut Vec<Diagnostic>) -> CheckedModel {
    let base_file = doc.version_span.file.clone();
    analyze_with_loader(doc, diags, &|rel_path| {
        #[cfg(not(target_arch = "wasm32"))]
        {
            let base = std::path::Path::new(&base_file)
                .parent()
                .unwrap_or_else(|| std::path::Path::new("."));
            let full = base.join(rel_path);
            std::fs::read_to_string(full).ok()
        }
        #[cfg(target_arch = "wasm32")]
        {
            let _ = (&base_file, rel_path);
            None
        }
    })
}

pub fn analyze_with_loader(
    doc: &Document,
    diags: &mut Vec<Diagnostic>,
    loader: &dyn Fn(&str) -> Option<String>,
) -> CheckedModel {
    if !SUPPORTED_VERSIONS.contains(&doc.version.as_str()) {
        diags.push(Diagnostic::error(
            "E1003",
            format!("Unsupported @version '{}'", doc.version),
            Some(doc.version_span.clone()),
        ));
    }

    let mut root_env = EvalEnv::default();
    let mut all_paths: Vec<String> = Vec::new();
    let mut source_entities: Vec<EntitySpanInfo> = Vec::new();
    let mut levels: Vec<ResolvedLevel> = Vec::new();
    let mut project_name = String::from("project");

    for decl in &doc.declarations {
        match decl {
            TopDecl::Import { path, alias, .. } => {
                if let Some(imp_src) = loader(path) {
                    let mut imp_diags = Vec::new();
                    let imp_doc = arch_syntax::parse_source(&imp_src, path, &mut imp_diags);
                    for d in imp_doc.declarations {
                        match d {
                            TopDecl::Const { name, value, .. } => {
                                if let Some(v) = eval_expr(&value, &root_env, diags) {
                                    root_env.consts.insert(format!("{}_{}", alias, name), v.clone());
                                    root_env.consts.entry(name).or_insert(v);
                                }
                            }
                            TopDecl::Module(md) => {
                                let snap = root_env.clone();
                                root_env.modules.insert(format!("{}_{}", alias, md.name), (md.clone(), snap.clone()));
                                root_env.modules.entry(md.name.clone()).or_insert((md, snap));
                            }
                            TopDecl::Entity(_) | TopDecl::Import { .. } => {}
                        }
                    }
                }
            }
            TopDecl::Const { name, value, .. } => {
                if let Some(v) = eval_expr(value, &root_env, diags) {
                    root_env.consts.insert(name.clone(), v);
                }
            }
            TopDecl::Module(md) => {
                root_env.modules.insert(md.name.clone(), (md.clone(), root_env.clone()));
            }
            TopDecl::Entity(_) => {}
        }
    }

    let mut seen_top: HashSet<String> = HashSet::new();
    for decl in &doc.declarations {
        if let TopDecl::Entity(e) = decl {
            if !seen_top.insert(e.name.clone()) {
                diags.push(Diagnostic::error(
                    "E1005",
                    format!("Duplicate entity identifier '{}'", e.name),
                    Some(e.span.clone()),
                ));
            }
            if e.kind == "project" {
                project_name = e.name.clone();
            }
            let mut ctx = CheckCtx {
                project_name: &project_name,
                all_paths: &mut all_paths,
                source_entities: &mut source_entities,
                levels: &mut levels,
                diags,
            };
            check_expanded_entity(
                &ExpandedEntity { decl: e.clone(), env: root_env.clone(), is_synthetic: false },
                "",
                &mut ctx,
            );
        }
    }

    CheckedModel {
        version: doc.version.clone(),
        project_name,
        entity_count: all_paths.len(),
        entities: all_paths,
        levels,
        source_entities,
    }
}

struct CheckCtx<'a> {
    project_name: &'a str,
    all_paths: &'a mut Vec<String>,
    source_entities: &'a mut Vec<EntitySpanInfo>,
    levels: &'a mut Vec<ResolvedLevel>,
    diags: &'a mut Vec<Diagnostic>,
}

fn check_expanded_entity(
    exp: &ExpandedEntity,
    prefix: &str,
    ctx: &mut CheckCtx<'_>,
) -> HashMap<String, Val> {
    let e = &exp.decl;
    if !known_entity(&e.kind) {
        ctx.diags.push(Diagnostic::error("E1004", format!("Unknown entity type '{}'", e.kind), Some(e.span.clone())));
        return HashMap::new();
    }
    let qpath = if prefix.is_empty() { e.name.clone() } else { format!("{}.{}", prefix, e.name) };
    ctx.all_paths.push(qpath.clone());

    let mut local_env = exp.env.clone();
    let (prop_exprs, children) = expand_members(&e.members, &mut local_env, ctx.diags, 0);

    let mut seen_props: HashSet<String> = HashSet::new();
    let mut prop_vals: HashMap<String, Val> = HashMap::new();
    let mut prop_spans: HashMap<String, PropSpanInfo> = HashMap::new();

    for (key, key_span, vexpr, stmt_span) in &prop_exprs {
        if !seen_props.insert(key.clone()) {
            ctx.diags.push(Diagnostic::error("E1005", format!("Duplicate property '{}' on '{}'", key, e.name), Some(stmt_span.clone())));
        }
        if matches!(vexpr, Expr::Number(_, _)) && is_length_prop(key) {
            ctx.diags.push(Diagnostic::error("E1001", format!("Bare number not allowed for Length property '{}'", key), Some(stmt_span.clone())));
            continue;
        }
        if let Some(val) = eval_expr(vexpr, &local_env, ctx.diags) {
            if is_length_prop(key) {
                match &val {
                    Val::Qty(q) if q.kind == DimKind::Length => {}
                    Val::Ref(_) => {}
                    _ => {
                        ctx.diags.push(Diagnostic::error("E1001", format!("Property '{}' requires a Length quantity", key), Some(stmt_span.clone())));
                    }
                }
            }
            if (key == "polygon" || key == "boundary") && matches!(val, Val::List(_)) {
                if let Some(pts) = val.as_poly_mm() {
                    if !pts.is_empty() && !is_valid_polygon(&pts) {
                        ctx.diags.push(Diagnostic::error("E3101", format!("Invalid or self-intersecting {} polygon on '{}'", key, e.name), Some(stmt_span.clone())));
                    }
                }
            }
            prop_vals.insert(key.clone(), val);
            prop_spans.insert(
                key.clone(),
                PropSpanInfo {
                    stmt_span: stmt_span.clone(),
                    key_span: key_span.clone(),
                    val_span: vexpr.span().clone(),
                },
            );
        }
    }

    for rk in required_keys(&e.kind) {
        if !seen_props.contains(*rk) {
            ctx.diags.push(Diagnostic::error(
                "E1004",
                format!("Missing required property '{}' on {} '{}'", rk, e.kind, e.name),
                Some(e.span.clone()),
            ));
        }
    }
    if e.kind == "room" && !seen_props.contains("polygon") && !(seen_props.contains("origin") && seen_props.contains("size")) {
        ctx.diags.push(Diagnostic::error(
            "E1004",
            format!("Room '{}' must define either 'polygon' or both 'origin' and 'size'", e.name),
            Some(e.span.clone()),
        ));
    }

    if !exp.is_synthetic {
        let short_path = qpath
            .strip_prefix(&format!("{}.", ctx.project_name))
            .unwrap_or(&qpath)
            .to_string();
        ctx.source_entities.push(EntitySpanInfo {
            kind: e.kind.clone(),
            name: e.name.clone(),
            full_path: qpath.clone(),
            short_path,
            span: e.span.clone(),
            name_span: e.name_span.clone(),
            props: prop_spans,
            prop_vals: prop_vals.clone(),
        });
    }

    let allowed = allowed_children(&e.kind);
    let mut seen_children: HashSet<String> = HashSet::new();
    let mut child_props_list: Vec<(String, String, Span, HashMap<String, Val>)> = Vec::new();

    // If this entity is a `level`, prepare a `ResolvedLevel`
    let mut cur_level = if e.kind == "level" {
        Some(ResolvedLevel {
            name: e.name.clone(),
            elevation_mm: prop_vals.get("elevation").and_then(|v| v.as_mm()).unwrap_or(0.0),
            height_mm: prop_vals.get("height").and_then(|v| v.as_mm()).unwrap_or(3000.0),
            walls: Vec::new(),
            columns: Vec::new(),
            beams: Vec::new(),
            slabs: Vec::new(),
            stairs: Vec::new(),
            furniture: Vec::new(),
            rooms: Vec::new(),
        })
    } else {
        None
    };

    for ch in &children {
        if !allowed.contains(&ch.decl.kind.as_str()) {
            ctx.diags.push(Diagnostic::error(
                "E1004",
                format!("Entity '{}' not allowed inside '{}'", ch.decl.kind, e.kind),
                Some(ch.decl.span.clone()),
            ));
        }
        if !seen_children.insert(ch.decl.name.clone()) {
            ctx.diags.push(Diagnostic::error(
                "E1005",
                format!("Duplicate entity identifier '{}' in '{}'", ch.decl.name, e.name),
                Some(ch.decl.span.clone()),
            ));
        }
        if e.kind == "level" && ch.decl.kind == "wall" {
            let (rw, cvals) = check_wall_entity(ch, &qpath, cur_level.as_ref().map(|l| l.height_mm).unwrap_or(3000.0), ctx);
            if let (Some(lvl), Some(w)) = (cur_level.as_mut(), rw) {
                lvl.walls.push(w);
            }
            child_props_list.push((ch.decl.kind.clone(), ch.decl.name.clone(), ch.decl.span.clone(), cvals));
        } else {
            let cvals = check_expanded_entity(ch, &qpath, ctx);
            if let Some(lvl) = cur_level.as_mut() {
                populate_level_child(lvl, &ch.decl.kind, &ch.decl.name, &cvals);
            }
            child_props_list.push((ch.decl.kind.clone(), ch.decl.name.clone(), ch.decl.span.clone(), cvals));
        }
    }

    // If check_expanded_entity was called directly on a standalone `wall` (e.g. unit test), validate openings too
    if e.kind == "wall" {
        validate_wall_openings(&e.name, &prop_vals, &child_props_list, ctx.diags);
    }

    if let Some(lvl) = cur_level {
        ctx.levels.push(lvl);
    }

    prop_vals
}

fn check_wall_entity(
    exp: &ExpandedEntity,
    prefix: &str,
    level_h_mm: f64,
    ctx: &mut CheckCtx<'_>,
) -> (Option<ResolvedWall>, HashMap<String, Val>) {
    let e = &exp.decl;
    let qpath = format!("{}.{}", prefix, e.name);
    ctx.all_paths.push(qpath.clone());

    let mut local_env = exp.env.clone();
    let (prop_exprs, children) = expand_members(&e.members, &mut local_env, ctx.diags, 0);
    let mut seen_props = HashSet::new();
    let mut prop_vals = HashMap::new();
    let mut prop_spans = HashMap::new();

    for (key, key_span, vexpr, stmt_span) in &prop_exprs {
        if !seen_props.insert(key.clone()) {
            ctx.diags.push(Diagnostic::error("E1005", format!("Duplicate property '{}' on '{}'", key, e.name), Some(stmt_span.clone())));
        }
        if matches!(vexpr, Expr::Number(_, _)) && is_length_prop(key) {
            ctx.diags.push(Diagnostic::error("E1001", format!("Bare number not allowed for Length property '{}'", key), Some(stmt_span.clone())));
            continue;
        }
        if let Some(val) = eval_expr(vexpr, &local_env, ctx.diags) {
            if is_length_prop(key) && !matches!(val, Val::Qty(ref q) if q.kind == DimKind::Length) {
                ctx.diags.push(Diagnostic::error("E1001", format!("Property '{}' requires a Length quantity", key), Some(stmt_span.clone())));
            }
            prop_vals.insert(key.clone(), val);
            prop_spans.insert(
                key.clone(),
                PropSpanInfo {
                    stmt_span: stmt_span.clone(),
                    key_span: key_span.clone(),
                    val_span: vexpr.span().clone(),
                },
            );
        }
    }
    for rk in required_keys("wall") {
        if !seen_props.contains(*rk) {
            ctx.diags.push(Diagnostic::error("E1004", format!("Missing required property '{}' on wall '{}'", rk, e.name), Some(e.span.clone())));
        }
    }
    if !exp.is_synthetic {
        let short_path = qpath
            .strip_prefix(&format!("{}.", ctx.project_name))
            .unwrap_or(&qpath)
            .to_string();
        ctx.source_entities.push(EntitySpanInfo {
            kind: "wall".into(),
            name: e.name.clone(),
            full_path: qpath.clone(),
            short_path,
            span: e.span.clone(),
            name_span: e.name_span.clone(),
            props: prop_spans,
            prop_vals: prop_vals.clone(),
        });
    }

    let mut seen_children = HashSet::new();
    let mut child_props = Vec::new();
    for ch in &children {
        if ch.decl.kind != "door" && ch.decl.kind != "window" {
            ctx.diags.push(Diagnostic::error("E1004", format!("Entity '{}' not allowed inside 'wall'", ch.decl.kind), Some(ch.decl.span.clone())));
        }
        if !seen_children.insert(ch.decl.name.clone()) {
            ctx.diags.push(Diagnostic::error("E1005", format!("Duplicate entity identifier '{}' in '{}'", ch.decl.name, e.name), Some(ch.decl.span.clone())));
        }
        let cvals = check_expanded_entity(ch, &qpath, ctx);
        child_props.push((ch.decl.kind.clone(), ch.decl.name.clone(), ch.decl.span.clone(), cvals));
    }

    let resolved = validate_wall_openings(&e.name, &prop_vals, &child_props, ctx.diags).map(|(start, end, len, thk, ht, align, ops)| {
        let fp = wall_footprint_mm(start, end, thk, &align);
        let _ = level_h_mm;
        ResolvedWall {
            name: e.name.clone(),
            start_mm: start,
            end_mm: end,
            length_mm: len,
            thickness_mm: thk,
            height_mm: ht,
            alignment: align,
            footprint: fp,
            openings: ops,
        }
    });

    (resolved, prop_vals)
}

fn validate_wall_openings(
    wall_name: &str,
    prop_vals: &HashMap<String, Val>,
    children: &[(String, String, Span, HashMap<String, Val>)],
    diags: &mut Vec<Diagnostic>,
) -> Option<(Point2, Point2, f64, f64, f64, String, Vec<ResolvedOpening>)> {
    let start = prop_vals.get("start")?.as_pt2_mm()?;
    let end = prop_vals.get("end")?.as_pt2_mm()?;
    let thk = prop_vals.get("thickness").and_then(|v| v.as_mm()).unwrap_or(230.0);
    let ht = prop_vals.get("height").and_then(|v| v.as_mm())?;
    let align = match prop_vals.get("alignment") {
        Some(Val::Str(s)) => s.clone(),
        _ => "center".to_string(),
    };
    let wl = ((end.0 - start.0).powi(2) + (end.1 - start.1).powi(2)).sqrt();
    if wl <= 1e-6 {
        diags.push(Diagnostic::error("E3001", format!("Zero-length wall '{}'", wall_name), None));
        return None;
    }

    let mut intervals: Vec<(f64, f64, String)> = Vec::new();
    let mut ops = Vec::new();
    for (kind, name, sp, cvals) in children {
        if kind != "door" && kind != "window" {
            continue;
        }
        let off = cvals.get("offset").and_then(|v| v.as_mm()).unwrap_or(0.0);
        let wid = cvals.get("width").and_then(|v| v.as_mm()).unwrap_or(0.0);
        let oht = cvals.get("height").and_then(|v| v.as_mm()).unwrap_or(0.0);
        let sill = cvals.get("sill").and_then(|v| v.as_mm()).unwrap_or(0.0);
        let swing = match cvals.get("swing") {
            Some(Val::Str(s)) => s.clone(),
            _ => "left_in".to_string(),
        };
        if !opening_fits_wall(wl, ht, off, wid, sill, oht) {
            diags.push(Diagnostic::error(
                "E3004",
                format!("{} '{}' exceeds host wall '{}' bounds", kind, name, wall_name),
                Some(sp.clone()),
            ));
        } else {
            for (ps, pe, pn) in &intervals {
                if off < *pe - 1e-6 && (off + wid) > *ps + 1e-6 {
                    diags.push(Diagnostic::error(
                        "E3004",
                        format!("{} '{}' overlaps '{}' on host wall '{}'", kind, name, pn, wall_name),
                        Some(sp.clone()),
                    ));
                }
            }
            intervals.push((off, off + wid, name.clone()));
            let (p1, p2, normal, fp) = opening_geom_mm(start, end, thk, off, wid);
            ops.push(ResolvedOpening {
                kind: kind.clone(),
                name: name.clone(),
                offset_mm: off,
                width_mm: wid,
                height_mm: oht,
                sill_mm: sill,
                swing,
                p1_mm: p1,
                p2_mm: p2,
                normal,
                footprint: fp,
            });
        }
    }
    Some((start, end, wl, thk, ht, align, ops))
}

fn populate_level_child(lvl: &mut ResolvedLevel, kind: &str, name: &str, p: &HashMap<String, Val>) {
    match kind {
        "column" => {
            if let (Some(orig), Some(sz)) = (p.get("origin").and_then(|v| v.as_pt2_mm()), p.get("size").and_then(|v| v.as_pt2_mm())) {
                let ht = p.get("height").and_then(|v| v.as_mm()).unwrap_or(lvl.height_mm);
                lvl.columns.push(ResolvedColumn {
                    name: name.to_string(),
                    origin_mm: orig,
                    size_mm: sz,
                    height_mm: ht,
                    polygon: rect_polygon(orig, sz, 0.0),
                });
            }
        }
        "beam" => {
            if let (Some(s), Some(e)) = (p.get("start").and_then(|v| v.as_pt2_mm()), p.get("end").and_then(|v| v.as_pt2_mm())) {
                let w = p.get("width").and_then(|v| v.as_mm()).unwrap_or(230.0);
                let d = p.get("depth").and_then(|v| v.as_mm()).unwrap_or(350.0);
                let el = p.get("elevation").and_then(|v| v.as_mm()).unwrap_or(lvl.height_mm);
                lvl.beams.push(ResolvedBeam {
                    name: name.to_string(),
                    start_mm: s,
                    end_mm: e,
                    width_mm: w,
                    depth_mm: d,
                    elevation_mm: el,
                    footprint: wall_footprint_mm(s, e, w, "center"),
                });
            }
        }
        "slab" => {
            if let Some(bnd) = p.get("boundary").and_then(|v| v.as_poly_mm()) {
                let thk = p.get("thickness").and_then(|v| v.as_mm()).unwrap_or(150.0);
                let mut holes = Vec::new();
                if let Some(Val::List(hs)) = p.get("holes") {
                    for h in hs {
                        if let Some(hp) = h.as_poly_mm() {
                            holes.push(hp);
                        }
                    }
                }
                lvl.slabs.push(ResolvedSlab {
                    name: name.to_string(),
                    thickness_mm: thk,
                    boundary: bnd,
                    holes,
                });
            }
        }
        "stair" => {
            if let Some(orig) = p.get("origin").and_then(|v| v.as_pt2_mm()) {
                let wid = p.get("width").and_then(|v| v.as_mm()).unwrap_or(1000.0);
                let rise = p.get("rise").and_then(|v| v.as_mm()).unwrap_or(lvl.height_mm);
                let run = p.get("run").and_then(|v| v.as_mm()).unwrap_or(3000.0);
                let steps = p.get("steps").and_then(|v| v.as_f64()).unwrap_or(16.0).round().max(1.0) as usize;
                let rot = p.get("rotation").and_then(|v| v.as_deg()).unwrap_or(0.0);
                // Note: stair runs along `run_mm` along `rot` and spans `width_mm` perpendicular (`rect_polygon(orig, (run, wid), rot)`)
                lvl.stairs.push(ResolvedStair {
                    name: name.to_string(),
                    origin_mm: orig,
                    width_mm: wid,
                    rise_mm: rise,
                    run_mm: run,
                    steps,
                    rotation_deg: rot,
                    polygon: rect_polygon(orig, (run, wid), rot),
                });
            }
        }
        "furniture" => {
            if let (Some(orig), Some(sz)) = (p.get("origin").and_then(|v| v.as_pt2_mm()), p.get("size").and_then(|v| v.as_pt2_mm())) {
                let ht = p.get("height").and_then(|v| v.as_mm()).unwrap_or(800.0);
                let rot = p.get("rotation").and_then(|v| v.as_deg()).unwrap_or(0.0);
                lvl.furniture.push(ResolvedFurniture {
                    name: name.to_string(),
                    origin_mm: orig,
                    size_mm: sz,
                    height_mm: ht,
                    rotation_deg: rot,
                    polygon: rect_polygon(orig, sz, rot),
                });
            }
        }
        "room" => {
            let poly = if let Some(pts) = p.get("polygon").and_then(|v| v.as_poly_mm()) {
                Some(pts)
            } else if let (Some(orig), Some(sz)) = (p.get("origin").and_then(|v| v.as_pt2_mm()), p.get("size").and_then(|v| v.as_pt2_mm())) {
                Some(rect_polygon(orig, sz, 0.0))
            } else {
                None
            };
            if let Some(polygon) = poly {
                let usage = match p.get("use") {
                    Some(Val::Str(s)) => s.clone(),
                    _ => String::new(),
                };
                lvl.rooms.push(ResolvedRoom {
                    name: name.to_string(),
                    usage,
                    polygon,
                });
            }
        }
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use arch_syntax::parse_source;

    #[test]
    fn analyzes_parametric_grid_module_clone_repeat() {
        let src = "@version 1.0;\nproject p {\n  units: mm;\n  let h = 3000mm;\n  grid G { x: [(\"A\", 0mm), (\"B\", 4000mm)]; y: [(\"1\", 0mm)]; }\n  module cols(ch: 3000mm) {\n    column C_A1 { origin: @G.A1; size: (300mm, 300mm); height: ch; }\n    column C_B1 { origin: (@G.B1 + (-300mm, 0mm)); size: (300mm, 300mm); height: ch; }\n  }\n  level l1 {\n    elevation: 0mm;\n    height: h;\n    use cols(ch: h) as f;\n    repeat i in 0..1 {\n      furniture box { asset: \"chair\"; origin: (500mm + i * 600mm, 500mm); size: (450mm, 450mm); height: 800mm; }\n    }\n  }\n  level l2 = clone(l1, elevation: 3000mm);\n}\n";
        let mut diags = Vec::new();
        let doc = parse_source(src, "test.arch", &mut diags);
        let model = analyze(&doc, &mut diags);
        assert!(diags.is_empty(), "{:?}", diags);
        assert_eq!(model.levels.len(), 2);
        assert_eq!(model.levels[0].columns.len(), 2);
        assert_eq!(model.levels[1].columns.len(), 2);
        assert_eq!(model.levels[0].furniture.len(), 2);
        assert!((model.levels[1].elevation_mm - 3000.0).abs() < 1e-6);
    }
}
