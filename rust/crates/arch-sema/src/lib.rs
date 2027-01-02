//! Semantic analysis, schema validation, dimensional checks, and geometry rules (Spec §3.3, §3.4).

use std::collections::HashSet;

use arch_geom2::{is_valid_polygon, opening_fits_wall};
use arch_syntax::{Document, EntityDecl, Expr, Member, TopDecl};
use arch_types::{Diagnostic, DimKind, Quantity};

const SUPPORTED_VERSIONS: &[&str] = &["0.1", "0.2", "0.3"];

fn allowed_children(kind: &str) -> &'static [&'static str] {
    match kind {
        "project" => &["site", "level", "material", "view", "export"],
        "level" => &[
            "room", "wall", "slab", "column", "beam", "roof", "stair",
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
        "project" | "site" | "level" | "room" | "wall" | "door" | "window"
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
    )
}

#[derive(Debug, Clone)]
pub struct CheckedModel {
    pub version: String,
    pub entity_count: usize,
    pub entities: Vec<String>,
}

pub fn analyze(doc: &Document, diags: &mut Vec<Diagnostic>) -> CheckedModel {
    if !SUPPORTED_VERSIONS.contains(&doc.version.as_str()) {
        diags.push(Diagnostic::error(
            "E1003",
            format!("Unsupported @version '{}'", doc.version),
            Some(doc.version_span.clone()),
        ));
    }

    let mut seen_top: HashSet<String> = HashSet::new();
    let mut all_paths: Vec<String> = Vec::new();
    for decl in &doc.declarations {
        if let TopDecl::Entity(e) = decl {
            if !seen_top.insert(e.name.clone()) {
                diags.push(Diagnostic::error(
                    "E1005",
                    format!("Duplicate entity identifier '{}'", e.name),
                    Some(e.span.clone()),
                ));
            }
            check_entity(e, "", &mut all_paths, diags);
        }
    }

    CheckedModel {
        version: doc.version.clone(),
        entity_count: all_paths.len(),
        entities: all_paths,
    }
}

fn required_keys(kind: &str) -> &'static [&'static str] {
    match kind {
        "project" => &["units"],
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
        "material" => &["name"],
        _ => &[],
    }
}

fn check_entity(e: &EntityDecl, prefix: &str, all_paths: &mut Vec<String>, diags: &mut Vec<Diagnostic>) {
    if !known_entity(&e.kind) {
        diags.push(Diagnostic::error("E1004", format!("Unknown entity type '{}'", e.kind), Some(e.span.clone())));
        return;
    }
    let qpath = if prefix.is_empty() { e.name.clone() } else { format!("{}.{}", prefix, e.name) };
    all_paths.push(qpath.clone());

    let mut seen_children: HashSet<String> = HashSet::new();
    let mut seen_props: HashSet<String> = HashSet::new();
    let allowed = allowed_children(&e.kind);

    let mut wall_len_mm: Option<f64> = None;
    let mut wall_ht_mm: Option<f64> = None;
    let mut wall_start: Option<(f64, f64)> = None;
    let mut wall_end: Option<(f64, f64)> = None;

    for m in &e.members {
        match m {
            Member::Property { key, value, span, .. } => {
                seen_props.insert(key.clone());
                if is_length_prop(key) {
                    match value {
                        Expr::Quantity(n, u, _) => match Quantity::from_literal(n, u) {
                            Ok(q) if q.kind == DimKind::Length => {
                                if e.kind == "wall" && key == "height" {
                                    wall_ht_mm = Some(q.to_mm());
                                }
                            }
                            Ok(_) => diags.push(Diagnostic::error("E1001", format!("Property '{}' requires a Length quantity", key), Some(span.clone()))),
                            Err(err) => diags.push(Diagnostic::error("E1001", err.to_string(), Some(span.clone()))),
                        },
                        Expr::Number(_, _) => diags.push(Diagnostic::error("E1001", format!("Bare number not allowed for Length property '{}'", key), Some(span.clone()))),
                        _ => {}
                    }
                }
                if e.kind == "wall" && (key == "start" || key == "end") {
                    if let Expr::Tuple(elems, _) = value {
                        if elems.len() >= 2 {
                            if let (Expr::Quantity(xn, xu, _), Expr::Quantity(yn, yu, _)) = (&elems[0], &elems[1]) {
                                if let (Ok(qx), Ok(qy)) = (Quantity::from_literal(xn, xu), Quantity::from_literal(yn, yu)) {
                                    if key == "start" { wall_start = Some((qx.to_mm(), qy.to_mm())); }
                                    else { wall_end = Some((qx.to_mm(), qy.to_mm())); }
                                }
                            }
                        }
                    }
                }
                if (key == "polygon" || key == "boundary") && matches!(value, Expr::List(_, _)) {
                    if let Expr::List(items, _) = value {
                        let mut pts = Vec::new();
                        for it in items {
                            if let Expr::Tuple(elems, _) = it {
                                if elems.len() == 2 {
                                    if let (Expr::Quantity(xn, xu, _), Expr::Quantity(yn, yu, _)) = (&elems[0], &elems[1]) {
                                        if let (Ok(qx), Ok(qy)) = (Quantity::from_literal(xn, xu), Quantity::from_literal(yn, yu)) {
                                            pts.push((qx.to_mm(), qy.to_mm()));
                                        }
                                    }
                                }
                            }
                        }
                        if !pts.is_empty() && !is_valid_polygon(&pts) {
                            diags.push(Diagnostic::error("E3101", format!("Invalid or self-intersecting {} polygon on '{}'", key, e.name), Some(span.clone())));
                        }
                    }
                }
            }
            Member::Entity(ch) => {
                if !allowed.contains(&ch.kind.as_str()) {
                    diags.push(Diagnostic::error("E1004", format!("Entity '{}' not allowed inside '{}'", ch.kind, e.kind), Some(ch.span.clone())));
                }
                if !seen_children.insert(ch.name.clone()) {
                    diags.push(Diagnostic::error("E1005", format!("Duplicate entity identifier '{}' in '{}'", ch.name, e.name), Some(ch.span.clone())));
                }
                check_entity(ch, &qpath, all_paths, diags);
            }
            _ => {}
        }
    }

    if let (Some(a), Some(b)) = (wall_start, wall_end) {
        wall_len_mm = Some(((b.0 - a.0).powi(2) + (b.1 - a.1).powi(2)).sqrt());
    }
    if let (Some(wl), Some(wh)) = (wall_len_mm, wall_ht_mm) {
        let mut intervals: Vec<(f64, f64, String)> = Vec::new();
        for m in &e.members {
            if let Member::Entity(op) = m {
                if op.kind == "door" || op.kind == "window" {
                    let (mut off, mut wid, mut sill, mut ht) = (0.0, 0.0, 0.0, 0.0);
                    for pm in &op.members {
                        if let Member::Property { key, value: Expr::Quantity(n, u, _), .. } = pm {
                            if let Ok(q) = Quantity::from_literal(n, u) {
                                match key.as_str() {
                                    "offset" => off = q.to_mm(),
                                    "width" => wid = q.to_mm(),
                                    "sill" => sill = q.to_mm(),
                                    "height" => ht = q.to_mm(),
                                    _ => {}
                                }
                            }
                        }
                    }
                    if !opening_fits_wall(wl, wh, off, wid, sill, ht) {
                        diags.push(Diagnostic::error(
                            "E3004",
                            format!("{} '{}' exceeds host wall '{}' bounds", op.kind, op.name, e.name),
                            Some(op.span.clone()),
                        ));
                    } else {
                        for (ps, pe, pn) in &intervals {
                            if off < *pe - 1e-6 && (off + wid) > *ps + 1e-6 {
                                diags.push(Diagnostic::error(
                                    "E3004",
                                    format!("{} '{}' overlaps '{}' on host wall '{}'", op.kind, op.name, pn, e.name),
                                    Some(op.span.clone()),
                                ));
                            }
                        }
                        intervals.push((off, off + wid, op.name.clone()));
                    }
                }
            }
        }
    }

    for rk in required_keys(&e.kind) {
        if !seen_props.contains(*rk) {
            diags.push(Diagnostic::error(
                "E1004",
                format!("Missing required property '{}' on {} '{}'", rk, e.kind, e.name),
                Some(e.span.clone()),
            ));
        }
    }
}
