//! Native Rust 2.5D multi-discipline clash detector and lossless Compact Patch engine.
//!
//! Pure `std` (zero external dependencies) so it compiles identically to native x86_64/ARM64
//! shared libraries (`ctypes` FFI) and `wasm32-unknown-unknown` for in-browser ArchStudio.

use arch_geom2::{
    opening_geom_mm, point_strictly_in_polygon, polygon_area, polygon_intersection_area, Point2,
};
use arch_ir::model_to_canonical_json;
use arch_sema::{analyze, CheckedModel, EntitySpanInfo, ResolvedLevel, ResolvedOpening, ResolvedWall};
use arch_syntax::parse_source;
use arch_types::{Quantity, Severity};

#[derive(Debug, Clone)]
pub struct FixHint {
    pub action: String,
    pub target: String,
    pub feasible_intervals_mm: Vec<(f64, f64)>,
    pub recommended_offset_mm: Option<f64>,
    pub suggested_patch: String,
}

#[derive(Debug, Clone)]
pub struct ClashFinding {
    pub code: &'static str,
    pub severity: &'static str,
    pub level: String,
    pub element_a: String,
    pub element_b: String,
    pub overlap_area_mm2: f64,
    pub clearance_mm: Option<f64>,
    pub message: String,
    pub fix_hint: Option<FixHint>,
}

#[derive(Debug, Clone)]
pub struct ClashReport {
    pub project: String,
    pub errors: usize,
    pub warnings: usize,
    pub info: usize,
    pub findings: Vec<ClashFinding>,
}

fn json_esc(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c => out.push(c),
        }
    }
    out
}

pub fn extract_revision_id(ir_json: &str) -> String {
    if let Some(idx) = ir_json.find("\"revision_id\": \"") {
        let rest = &ir_json[idx + 16..];
        if let Some(end) = rest.find('"') {
            return rest[..end].to_string();
        }
    }
    "r-000000000000".to_string()
}

fn door_swing_sector(op: &ResolvedOpening) -> Vec<Point2> {
    let sign = if op.swing.contains("out") { -1.0 } else { 1.0 };
    let r = op.width_mm;
    let (hinge, closed) = if op.swing.contains("right") {
        (op.p2_mm, op.p1_mm)
    } else {
        (op.p1_mm, op.p2_mm)
    };
    let open_tip = (hinge.0 + op.normal.0 * sign * r, hinge.1 + op.normal.1 * sign * r);
    let ang0 = (closed.1 - hinge.1).atan2(closed.0 - hinge.0);
    let ang1 = (open_tip.1 - hinge.1).atan2(open_tip.0 - hinge.0);
    let mut diff = ang1 - ang0;
    while diff > std::f64::consts::PI {
        diff -= 2.0 * std::f64::consts::PI;
    }
    while diff < -std::f64::consts::PI {
        diff += 2.0 * std::f64::consts::PI;
    }
    let mut pts = Vec::with_capacity(11);
    pts.push(hinge);
    for k in 0..=8 {
        let a = ang0 + diff * (k as f64 / 8.0);
        pts.push((hinge.0 + r * a.cos(), hinge.1 + r * a.sin()));
    }
    pts
}

fn compute_feasible_opening_hint(
    rev: &str,
    lvl: &ResolvedLevel,
    w: &ResolvedWall,
    op: &ResolvedOpening,
) -> Option<FixHint> {
    let step = 50.0;
    let max_off = (w.length_mm - op.width_mm).floor();
    if max_off < 0.0 {
        return None;
    }
    let mut feasible_pts: Vec<f64> = Vec::new();
    let mut cand = 0.0;
    while cand <= max_off + 1e-6 {
        let (_, _, _, fp) = opening_geom_mm(w.start_mm, w.end_mm, w.thickness_mm, cand, op.width_mm);
        let mut ok = true;
        // Clear of other openings on same wall (with 50mm jamb margin)
        for other in &w.openings {
            if other.name == op.name {
                continue;
            }
            if cand < other.offset_mm + other.width_mm + 50.0 && cand + op.width_mm + 50.0 > other.offset_mm {
                ok = false;
                break;
            }
        }
        if ok {
            for col in &lvl.columns {
                if polygon_intersection_area(&fp, &col.polygon) > 5.0 {
                    ok = false;
                    break;
                }
            }
        }
        if ok {
            feasible_pts.push(cand);
        }
        cand += step;
    }
    if feasible_pts.is_empty() {
        return None;
    }
    let mut intervals: Vec<(f64, f64)> = Vec::new();
    let mut s = feasible_pts[0];
    let mut prev = feasible_pts[0];
    for &x in &feasible_pts[1..] {
        if (x - prev - step).abs() < 1.0 {
            prev = x;
        } else {
            intervals.push((s, prev));
            s = x;
            prev = x;
        }
    }
    intervals.push((s, prev));

    let best = feasible_pts
        .iter()
        .copied()
        .min_by(|a, b| (a - op.offset_mm).abs().partial_cmp(&(b - op.offset_mm).abs()).unwrap())?;
    let target = format!("{}.{}.{}", lvl.name, w.name, op.name);
    let patch = format!("@{} set {}.offset = {:.0}mm;", rev, target, best);
    Some(FixHint {
        action: "shift_opening_offset".to_string(),
        target,
        feasible_intervals_mm: intervals,
        recommended_offset_mm: Some(best),
        suggested_patch: patch,
    })
}

/// Execute deterministic 2D & 2.5D multi-discipline clash detection in native Rust.
pub fn detect_clashes(model: &CheckedModel) -> ClashReport {
    let rev = extract_revision_id(&model_to_canonical_json(model));
    let mut findings: Vec<ClashFinding> = Vec::new();

    let mut sorted_levels = model.levels.clone();
    sorted_levels.sort_by(|a, b| a.elevation_mm.partial_cmp(&b.elevation_mm).unwrap());

    for (l_idx, lvl) in sorted_levels.iter().enumerate() {
        // 1. Column vs Opening (CLASH-STR-01) & Beam soffit vs Opening top (CLASH-STR-05)
        for w in &lvl.walls {
            for op in &w.openings {
                for col in &lvl.columns {
                    let area = polygon_intersection_area(&col.polygon, &op.footprint);
                    if area > 25.0 {
                        let hint = compute_feasible_opening_hint(&rev, lvl, w, op);
                        findings.push(ClashFinding {
                            code: "CLASH-STR-01",
                            severity: "error",
                            level: lvl.name.clone(),
                            element_a: format!("{}.{}", lvl.name, col.name),
                            element_b: format!("{}.{}.{}", lvl.name, w.name, op.name),
                            overlap_area_mm2: area,
                            clearance_mm: None,
                            message: format!(
                                "Structural column '{}' intersects {} '{}' on wall '{}' ({:.0} mm2)",
                                col.name, op.kind, op.name, w.name, area
                            ),
                            fix_hint: hint,
                        });
                    }
                }
                for bm in &lvl.beams {
                    let soffit = bm.elevation_mm - bm.depth_mm;
                    let op_top = op.sill_mm + op.height_mm;
                    if op_top > soffit + 1.0 {
                        let area = polygon_intersection_area(&bm.footprint, &op.footprint);
                        if area > 25.0 {
                            findings.push(ClashFinding {
                                code: "CLASH-STR-05",
                                severity: "warning",
                                level: lvl.name.clone(),
                                element_a: format!("{}.{}", lvl.name, bm.name),
                                element_b: format!("{}.{}.{}", lvl.name, w.name, op.name),
                                overlap_area_mm2: area,
                                clearance_mm: Some(soffit - op_top),
                                message: format!(
                                    "Beam '{}' soffit ({:.0} mm) intrudes into {} '{}' head ({:.0} mm)",
                                    bm.name, soffit, op.kind, op.name, op_top
                                ),
                                fix_hint: None,
                            });
                        }
                    }
                }
                if op.kind == "door" && op.swing != "sliding" && op.swing != "none" {
                    let sector = door_swing_sector(op);
                    for furn in &lvl.furniture {
                        let area = polygon_intersection_area(&sector, &furn.polygon);
                        if area > 200.0 {
                            findings.push(ClashFinding {
                                code: "CLASH-ARC-01",
                                severity: "warning",
                                level: lvl.name.clone(),
                                element_a: format!("{}.{}.{}", lvl.name, w.name, op.name),
                                element_b: format!("{}.{}", lvl.name, furn.name),
                                overlap_area_mm2: area,
                                clearance_mm: None,
                                message: format!(
                                    "Door '{}' swing arc collides with furniture '{}' ({:.0} mm2)",
                                    op.name, furn.name, area
                                ),
                                fix_hint: None,
                            });
                        }
                    }
                }
            }
        }

        // 2. Stair clashes: vs Column (STR-02), vs Upper Slab Headroom (STR-03), vs Beam (STR-04), vs Wall (ARC-02)
        for st in &lvl.stairs {
            for col in &lvl.columns {
                let area = polygon_intersection_area(&col.polygon, &st.polygon);
                if area > 25.0 {
                    findings.push(ClashFinding {
                        code: "CLASH-STR-02",
                        severity: "error",
                        level: lvl.name.clone(),
                        element_a: format!("{}.{}", lvl.name, col.name),
                        element_b: format!("{}.{}", lvl.name, st.name),
                        overlap_area_mm2: area,
                        clearance_mm: None,
                        message: format!(
                            "Column '{}' intrudes into stair flight '{}' ({:.0} mm2)",
                            col.name, st.name, area
                        ),
                        fix_hint: None,
                    });
                }
            }

            for w in &lvl.walls {
                let area = polygon_intersection_area(&w.footprint, &st.polygon);
                if area > 500.0 {
                    findings.push(ClashFinding {
                        code: "CLASH-ARC-02",
                        severity: "error",
                        level: lvl.name.clone(),
                        element_a: format!("{}.{}", lvl.name, w.name),
                        element_b: format!("{}.{}", lvl.name, st.name),
                        overlap_area_mm2: area,
                        clearance_mm: None,
                        message: format!(
                            "Wall '{}' cuts across stair flight '{}' ({:.0} mm2)",
                            w.name, st.name, area
                        ),
                        fix_hint: None,
                    });
                }
            }

            let rad = st.rotation_deg.to_radians();
            let (ux, uy) = (rad.cos(), rad.sin());
            let (nx, ny) = (-uy, ux);
            let n_steps = st.steps.max(1);

            // Check 3D stair steps against same-level beams (CLASH-STR-04)
            for bm in &lvl.beams {
                let overlap_2d = polygon_intersection_area(&bm.footprint, &st.polygon);
                if overlap_2d > 25.0 {
                    let soffit_world = lvl.elevation_mm + bm.elevation_mm - bm.depth_mm;
                    let mut min_hr = f64::INFINITY;
                    for k in 0..n_steps {
                        let t_mid = (k as f64 + 0.5) / (n_steps as f64);
                        let step_z = lvl.elevation_mm + st.rise_mm * ((k + 1) as f64 / n_steps as f64);
                        for wf in [0.2, 0.5, 0.8] {
                            let px = st.origin_mm.0 + ux * (st.run_mm * t_mid) + nx * (st.width_mm * wf);
                            let py = st.origin_mm.1 + uy * (st.run_mm * t_mid) + ny * (st.width_mm * wf);
                            if point_strictly_in_polygon((px, py), &bm.footprint) {
                                let hr = soffit_world - step_z;
                                if hr < min_hr {
                                    min_hr = hr;
                                }
                            }
                        }
                    }
                    if min_hr < 2100.0 {
                        findings.push(ClashFinding {
                            code: "CLASH-STR-04",
                            severity: "error",
                            level: lvl.name.clone(),
                            element_a: format!("{}.{}", lvl.name, st.name),
                            element_b: format!("{}.{}", lvl.name, bm.name),
                            overlap_area_mm2: overlap_2d,
                            clearance_mm: Some(min_hr),
                            message: format!(
                                "3D stair '{}' has insufficient headroom ({:.0} mm < 2100 mm) under beam '{}'",
                                st.name, min_hr, bm.name
                            ),
                            fix_hint: None,
                        });
                    }
                }
            }

            // Check 3D stair steps against upper level slabs (CLASH-STR-03, respecting slab cutouts!)
            if let Some(upper) = sorted_levels.get(l_idx + 1) {
                for slab in &upper.slabs {
                    let slab_soffit = upper.elevation_mm - slab.thickness_mm;
                    let mut min_hr = f64::INFINITY;
                    let mut hit_steps = 0usize;
                    for k in 0..n_steps {
                        let t_mid = (k as f64 + 0.5) / (n_steps as f64);
                        let step_z = lvl.elevation_mm + st.rise_mm * ((k + 1) as f64 / n_steps as f64);
                        let hr = slab_soffit - step_z;
                        if hr >= 2100.0 {
                            continue;
                        }
                        let mut step_hits_solid = false;
                        for wf in [0.2, 0.5, 0.8] {
                            let px = st.origin_mm.0 + ux * (st.run_mm * t_mid) + nx * (st.width_mm * wf);
                            let py = st.origin_mm.1 + uy * (st.run_mm * t_mid) + ny * (st.width_mm * wf);
                            let in_outer = point_strictly_in_polygon((px, py), &slab.boundary);
                            let in_hole = slab.holes.iter().any(|h| point_strictly_in_polygon((px, py), h));
                            if in_outer && !in_hole {
                                step_hits_solid = true;
                                break;
                            }
                        }
                        if step_hits_solid {
                            hit_steps += 1;
                            if hr < min_hr {
                                min_hr = hr;
                            }
                        }
                    }
                    if hit_steps > 0 && min_hr < 2100.0 {
                        let step_area = (st.run_mm / n_steps as f64) * st.width_mm * (hit_steps as f64);
                        findings.push(ClashFinding {
                            code: "CLASH-STR-03",
                            severity: "error",
                            level: lvl.name.clone(),
                            element_a: format!("{}.{}", lvl.name, st.name),
                            element_b: format!("{}.{}", upper.name, slab.name),
                            overlap_area_mm2: step_area,
                            clearance_mm: Some(min_hr),
                            message: format!(
                                "3D stair '{}' strikes upper slab '{}.{}' (min headroom {:.0} mm < 2100 mm; stairwell cutout required)",
                                st.name, upper.name, slab.name, min_hr
                            ),
                            fix_hint: None,
                        });
                    }
                }
            }
        }

        // 3. Duplicate collinear walls (CLASH-ARC-03)
        for i in 0..lvl.walls.len() {
            for j in (i + 1)..lvl.walls.len() {
                let w1 = &lvl.walls[i];
                let w2 = &lvl.walls[j];
                let u1 = ((w1.end_mm.0 - w1.start_mm.0) / w1.length_mm, (w1.end_mm.1 - w1.start_mm.1) / w1.length_mm);
                let u2 = ((w2.end_mm.0 - w2.start_mm.0) / w2.length_mm, (w2.end_mm.1 - w2.start_mm.1) / w2.length_mm);
                let dot = (u1.0 * u2.0 + u1.1 * u2.1).abs();
                if dot > 0.995 {
                    let inter = polygon_intersection_area(&w1.footprint, &w2.footprint);
                    let min_a = polygon_area(&w1.footprint).min(polygon_area(&w2.footprint)).max(1.0);
                    let max_t = w1.thickness_mm.max(w2.thickness_mm);
                    // Exclude legitimate L/T/X corner overlap (~thk^2) by requiring overlap length > 1.8 * max_thickness
                    if inter > max_t * max_t * 1.8 && inter / min_a > 0.35 {
                        findings.push(ClashFinding {
                            code: "CLASH-ARC-03",
                            severity: "warning",
                            level: lvl.name.clone(),
                            element_a: format!("{}.{}", lvl.name, w1.name),
                            element_b: format!("{}.{}", lvl.name, w2.name),
                            overlap_area_mm2: inter,
                            clearance_mm: None,
                            message: format!(
                                "Duplicate collinear walls '{}' and '{}' overlap along shared segment ({:.0} mm2)",
                                w1.name, w2.name, inter
                            ),
                            fix_hint: None,
                        });
                    }
                }
            }
        }
    }

    let errors = findings.iter().filter(|f| f.severity == "error").count();
    let warnings = findings.iter().filter(|f| f.severity == "warning").count();
    let info = findings.iter().filter(|f| f.severity == "info").count();

    ClashReport {
        project: model.project_name.clone(),
        errors,
        warnings,
        info,
        findings,
    }
}

pub fn clash_report_to_json(rep: &ClashReport) -> String {
    let items: Vec<String> = rep
        .findings
        .iter()
        .map(|f| {
            let clr = match f.clearance_mm {
                Some(c) => format!("{:.1}", c),
                None => "null".to_string(),
            };
            let hint_json = match &f.fix_hint {
                Some(h) => {
                    let ivs: Vec<String> = h
                        .feasible_intervals_mm
                        .iter()
                        .map(|(a, b)| format!("[{:.1}, {:.1}]", a, b))
                        .collect();
                    let rec = h
                        .recommended_offset_mm
                        .map(|r| format!("{:.1}", r))
                        .unwrap_or_else(|| "null".to_string());
                    format!(
                        "{{\"action\": \"{}\", \"target\": \"{}\", \"feasible_intervals_mm\": [{}], \"recommended_offset_mm\": {}, \"suggested_patch\": \"{}\"}}",
                        json_esc(&h.action),
                        json_esc(&h.target),
                        ivs.join(", "),
                        rec,
                        json_esc(&h.suggested_patch)
                    )
                }
                None => "null".to_string(),
            };
            format!(
                "    {{\"code\": \"{}\", \"severity\": \"{}\", \"level\": \"{}\", \"element_a\": \"{}\", \"element_b\": \"{}\", \"overlap_area_mm2\": {:.1}, \"clearance_mm\": {}, \"message\": \"{}\", \"fix_hint\": {}}}",
                f.code,
                f.severity,
                json_esc(&f.level),
                json_esc(&f.element_a),
                json_esc(&f.element_b),
                f.overlap_area_mm2,
                clr,
                json_esc(&f.message),
                hint_json
            )
        })
        .collect();

    format!(
        "{{\n  \"schema\": \"archclash/0.2\",\n  \"engine\": \"rust-native\",\n  \"project\": \"{}\",\n  \"summary\": {{\"errors\": {}, \"warnings\": {}, \"info\": {}, \"total\": {}}},\n  \"findings\": [\n{}\n  ]\n}}\n",
        json_esc(&rep.project),
        rep.errors,
        rep.warnings,
        rep.info,
        rep.findings.len(),
        items.join(",\n")
    )
}

// ---------------------------------------------------------------------------
// Native Compact Patch DSL Parser & Byte-Span Applier
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
enum CompactOp {
    Set { entity_path: String, prop: String, value_src: String },
    Delete { entity_path: String },
    Rename { entity_path: String, new_name: String },
    Move { entity_path: String, is_delta: bool, dx_mm: f64, dy_mm: f64 },
    Add { parent_path: String, kind: String, name: String, body_src: String },
}

fn parse_qty_mm(s: &str) -> Result<f64, String> {
    let t = s.trim();
    let mut split_idx = t.len();
    for (i, ch) in t.char_indices() {
        if i > 0 && (ch.is_ascii_alphabetic() || ch == '%') {
            split_idx = i;
            break;
        }
    }
    if split_idx == t.len() {
        return Err(format!("Missing length unit in '{}'", t));
    }
    let num = t[..split_idx].trim();
    let unit = t[split_idx..].trim();
    let q = Quantity::from_literal(num, unit).map_err(|e| e.to_string())?;
    Ok(q.to_mm())
}

fn parse_coord_pair_mm(s: &str) -> Result<(f64, f64), String> {
    let t = s.trim();
    let inner = t
        .strip_prefix('(')
        .and_then(|x| x.strip_suffix(')'))
        .ok_or_else(|| format!("Expected '(x, y)' coordinate tuple, got '{}'", t))?;
    let (a, b) = inner
        .split_once(',')
        .ok_or_else(|| format!("Expected comma in coordinate tuple '{}'", t))?;
    Ok((parse_qty_mm(a)?, parse_qty_mm(b)?))
}

fn split_compact_statements(dsl: &str) -> (Option<String>, Vec<String>) {
    let mut expected_rev: Option<String> = None;
    let mut rest = dsl.trim();
    if rest.starts_with('@') {
        let end = rest
            .find(|c: char| c.is_whitespace() || c == ';')
            .unwrap_or(rest.len());
        let tok = rest[1..end].trim();
        if !tok.is_empty() {
            expected_rev = Some(tok.to_string());
        }
        rest = rest[end..].trim_start_matches(';').trim();
    }

    let mut stmts = Vec::new();
    let mut buf = String::new();
    let mut brace_depth = 0i32;
    let mut in_str = false;
    let mut esc = false;
    for ch in rest.chars() {
        if in_str {
            buf.push(ch);
            if esc {
                esc = false;
            } else if ch == '\\' {
                esc = true;
            } else if ch == '"' {
                in_str = false;
            }
            continue;
        }
        match ch {
            '"' => {
                in_str = true;
                buf.push(ch);
            }
            '{' => {
                brace_depth += 1;
                buf.push(ch);
            }
            '}' => {
                brace_depth -= 1;
                buf.push(ch);
                if brace_depth == 0 {
                    // Allow optional trailing semicolon after `add ... { ... }`
                }
            }
            ';' if brace_depth <= 0 => {
                let s = buf.trim().to_string();
                if !s.is_empty() {
                    stmts.push(s);
                }
                buf.clear();
            }
            _ => buf.push(ch),
        }
    }
    let tail = buf.trim().to_string();
    if !tail.is_empty() {
        stmts.push(tail);
    }
    (expected_rev, stmts)
}

fn parse_compact_ops(dsl: &str) -> Result<(Option<String>, Vec<CompactOp>), String> {
    let (rev, stmts) = split_compact_statements(dsl);
    if stmts.is_empty() {
        return Err("Compact patch contains no operations".to_string());
    }
    let mut ops = Vec::new();
    for st in stmts {
        let mut parts = st.splitn(2, char::is_whitespace);
        let verb = parts.next().unwrap_or("").trim();
        let body = parts.next().unwrap_or("").trim();
        match verb {
            "set" => {
                let (lhs, rhs) = body
                    .split_once('=')
                    .ok_or_else(|| format!("Expected '=' in set operation: '{}'", st))?;
                let lhs = lhs.trim();
                let (ent, prop) = lhs
                    .rsplit_once('.')
                    .ok_or_else(|| format!("Expected '<entity>.<property>' in set: '{}'", lhs))?;
                ops.push(CompactOp::Set {
                    entity_path: ent.trim().to_string(),
                    prop: prop.trim().to_string(),
                    value_src: rhs.trim().to_string(),
                });
            }
            "delete" => {
                if body.is_empty() {
                    return Err("Missing target path in delete".to_string());
                }
                ops.push(CompactOp::Delete { entity_path: body.to_string() });
            }
            "rename" => {
                let (lhs, rhs) = body
                    .split_once('=')
                    .ok_or_else(|| format!("Expected '=' in rename: '{}'", st))?;
                ops.push(CompactOp::Rename {
                    entity_path: lhs.trim().to_string(),
                    new_name: rhs.trim().to_string(),
                });
            }
            "move" => {
                if let Some((lhs, rhs)) = body.split_once(" by ") {
                    let (dx, dy) = parse_coord_pair_mm(rhs)?;
                    ops.push(CompactOp::Move {
                        entity_path: lhs.trim().to_string(),
                        is_delta: true,
                        dx_mm: dx,
                        dy_mm: dy,
                    });
                } else if let Some((lhs, rhs)) = body.split_once('=') {
                    let (x, y) = parse_coord_pair_mm(rhs)?;
                    ops.push(CompactOp::Move {
                        entity_path: lhs.trim().to_string(),
                        is_delta: false,
                        dx_mm: x,
                        dy_mm: y,
                    });
                } else {
                    return Err(format!("Expected 'by (dx, dy)' or '= (x, y)' in move: '{}'", st));
                }
            }
            "add" => {
                let brace_pos = body
                    .find('{')
                    .ok_or_else(|| format!("Expected '{{ ... }}' body in add: '{}'", st))?;
                let head = body[..brace_pos].trim();
                let inner = body[brace_pos + 1..]
                    .trim()
                    .strip_suffix('}')
                    .ok_or_else(|| format!("Unclosed '{{' in add: '{}'", st))?
                    .trim()
                    .to_string();
                let htokens: Vec<&str> = head.split_whitespace().collect();
                if htokens.len() != 3 {
                    return Err(format!("Expected 'add <parent> <kind> <name> {{ ... }}', got '{}'", head));
                }
                ops.push(CompactOp::Add {
                    parent_path: htokens[0].to_string(),
                    kind: htokens[1].to_string(),
                    name: htokens[2].to_string(),
                    body_src: inner,
                });
            }
            _ => return Err(format!("Unknown compact patch verb '{}'", verb)),
        }
    }
    Ok((rev, ops))
}

fn find_source_entity<'a>(model: &'a CheckedModel, path: &str) -> Option<&'a EntitySpanInfo> {
    let clean = path.trim_start_matches('@');
    model
        .source_entities
        .iter()
        .find(|e| e.short_path == clean || e.full_path == clean || (clean == "project" && e.kind == "project"))
}

fn fmt_mm_clean(v: f64) -> String {
    if (v - v.round()).abs() < 1e-4 {
        format!("{:.0}mm", v.round())
    } else {
        format!("{:.2}mm", v)
    }
}

fn indent_of_byte(src: &str, byte_pos: usize) -> String {
    let prefix = &src[..byte_pos.min(src.len())];
    if let Some(nl) = prefix.rfind('\n') {
        let line_start = &prefix[nl + 1..];
        line_start.chars().take_while(|c| *c == ' ' || *c == '\t').collect()
    } else {
        String::new()
    }
}

fn apply_single_op(src: &str, op: &CompactOp) -> Result<String, String> {
    let mut diags = Vec::new();
    let doc = parse_source(src, "model.arch", &mut diags);
    if diags.iter().any(|d| d.severity == Severity::Error) {
        return Err(format!("Base document has errors: {}", diags[0].message));
    }
    let model = analyze(&doc, &mut diags);
    if diags.iter().any(|d| d.severity == Severity::Error) {
        return Err(format!("Base document has semantic errors: {}", diags[0].message));
    }

    match op {
        CompactOp::Set { entity_path, prop, value_src } => {
            let ent = find_source_entity(&model, entity_path)
                .ok_or_else(|| format!("Target entity '{}' not found in explicit source", entity_path))?;
            if let Some(ps) = ent.props.get(prop) {
                let mut out = String::with_capacity(src.len() + value_src.len());
                out.push_str(&src[..ps.val_span.start_byte]);
                out.push_str(value_src);
                out.push_str(&src[ps.val_span.end_byte..]);
                Ok(out)
            } else {
                // Insert new property just before entity closing '}'
                let close_pos = ent.span.end_byte.saturating_sub(1);
                if src.as_bytes().get(close_pos) != Some(&b'}') {
                    return Err(format!("Cannot locate closing brace for '{}'", entity_path));
                }
                let ent_indent = indent_of_byte(src, ent.span.start_byte);
                let prop_indent = format!("{}  ", ent_indent);
                let insertion = format!("{}{}: {};\n{}", prop_indent, prop, value_src, ent_indent);
                // Trim trailing spaces right before '}'
                let mut trim_start = close_pos;
                while trim_start > 0 && matches!(src.as_bytes()[trim_start - 1], b' ' | b'\t') {
                    trim_start -= 1;
                }
                let mut out = String::with_capacity(src.len() + insertion.len() + 4);
                out.push_str(&src[..trim_start]);
                if trim_start > 0 && src.as_bytes()[trim_start - 1] != b'\n' {
                    out.push('\n');
                }
                out.push_str(&insertion);
                out.push_str(&src[close_pos..]);
                Ok(out)
            }
        }
        CompactOp::Delete { entity_path } => {
            let ent = find_source_entity(&model, entity_path)
                .ok_or_else(|| format!("Target entity '{}' not found", entity_path))?;
            let mut start = ent.span.start_byte;
            while start > 0 && matches!(src.as_bytes()[start - 1], b' ' | b'\t') {
                start -= 1;
            }
            let mut end = ent.span.end_byte;
            if src.as_bytes().get(end) == Some(&b'\r') {
                end += 1;
            }
            if src.as_bytes().get(end) == Some(&b'\n') {
                end += 1;
            }
            let mut out = String::with_capacity(src.len());
            out.push_str(&src[..start]);
            out.push_str(&src[end..]);
            Ok(out)
        }
        CompactOp::Rename { entity_path, new_name } => {
            let ent = find_source_entity(&model, entity_path)
                .ok_or_else(|| format!("Target entity '{}' not found", entity_path))?;
            let mut out = String::with_capacity(src.len() + new_name.len());
            out.push_str(&src[..ent.name_span.start_byte]);
            out.push_str(new_name);
            out.push_str(&src[ent.name_span.end_byte..]);
            Ok(out)
        }
        CompactOp::Move { entity_path, is_delta, dx_mm, dy_mm } => {
            let ent = find_source_entity(&model, entity_path)
                .ok_or_else(|| format!("Target entity '{}' not found", entity_path))?;
            if ent.props.contains_key("origin") {
                let cur = ent
                    .prop_vals
                    .get("origin")
                    .and_then(|v| v.as_pt2_mm())
                    .unwrap_or((0.0, 0.0));
                let (nx, ny) = if *is_delta {
                    (cur.0 + dx_mm, cur.1 + dy_mm)
                } else {
                    (*dx_mm, *dy_mm)
                };
                let new_val = format!("({}, {})", fmt_mm_clean(nx), fmt_mm_clean(ny));
                apply_single_op(
                    src,
                    &CompactOp::Set {
                        entity_path: entity_path.clone(),
                        prop: "origin".to_string(),
                        value_src: new_val,
                    },
                )
            } else if ent.props.contains_key("start") && ent.props.contains_key("end") {
                let cs = ent.prop_vals.get("start").and_then(|v| v.as_pt2_mm()).unwrap_or((0.0, 0.0));
                let ce = ent.prop_vals.get("end").and_then(|v| v.as_pt2_mm()).unwrap_or((0.0, 0.0));
                let (ddx, ddy) = if *is_delta {
                    (*dx_mm, *dy_mm)
                } else {
                    (*dx_mm - cs.0, *dy_mm - cs.1)
                };
                let s1 = apply_single_op(
                    src,
                    &CompactOp::Set {
                        entity_path: entity_path.clone(),
                        prop: "start".to_string(),
                        value_src: format!("({}, {})", fmt_mm_clean(cs.0 + ddx), fmt_mm_clean(cs.1 + ddy)),
                    },
                )?;
                apply_single_op(
                    &s1,
                    &CompactOp::Set {
                        entity_path: entity_path.clone(),
                        prop: "end".to_string(),
                        value_src: format!("({}, {})", fmt_mm_clean(ce.0 + ddx), fmt_mm_clean(ce.1 + ddy)),
                    },
                )
            } else if let Some(poly) = ent.prop_vals.get("polygon").and_then(|v| v.as_poly_mm()) {
                let ref_pt = poly.first().copied().unwrap_or((0.0, 0.0));
                let (ddx, ddy) = if *is_delta {
                    (*dx_mm, *dy_mm)
                } else {
                    (*dx_mm - ref_pt.0, *dy_mm - ref_pt.1)
                };
                let pts_str: Vec<String> = poly
                    .iter()
                    .map(|(px, py)| format!("({}, {})", fmt_mm_clean(px + ddx), fmt_mm_clean(py + ddy)))
                    .collect();
                apply_single_op(
                    src,
                    &CompactOp::Set {
                        entity_path: entity_path.clone(),
                        prop: "polygon".to_string(),
                        value_src: format!("[{}]", pts_str.join(", ")),
                    },
                )
            } else {
                Err(format!("Entity '{}' has no movable origin, start/end, or polygon property", entity_path))
            }
        }
        CompactOp::Add { parent_path, kind, name, body_src } => {
            let parent = find_source_entity(&model, parent_path)
                .ok_or_else(|| format!("Parent entity '{}' not found", parent_path))?;
            let close_pos = parent.span.end_byte.saturating_sub(1);
            if src.as_bytes().get(close_pos) != Some(&b'}') {
                return Err(format!("Cannot locate closing brace for '{}'", parent_path));
            }
            let p_indent = indent_of_byte(src, parent.span.start_byte);
            let c_indent = format!("{}  ", p_indent);
            let block = format!("{}{} {} {{ {} }}\n{}", c_indent, kind, name, body_src, p_indent);
            let mut trim_start = close_pos;
            while trim_start > 0 && matches!(src.as_bytes()[trim_start - 1], b' ' | b'\t') {
                trim_start -= 1;
            }
            let mut out = String::with_capacity(src.len() + block.len() + 4);
            out.push_str(&src[..trim_start]);
            if trim_start > 0 && src.as_bytes()[trim_start - 1] != b'\n' {
                out.push('\n');
            }
            out.push_str(&block);
            out.push_str(&src[close_pos..]);
            Ok(out)
        }
    }
}

pub fn apply_compact_patch_json(source: &str, patch_dsl: &str, host_revision: Option<&str>) -> String {
    let mut base_diags = Vec::new();
    let base_doc = parse_source(source, "model.arch", &mut base_diags);
    let base_model = analyze(&base_doc, &mut base_diags);
    let rust_rev = extract_revision_id(&model_to_canonical_json(&base_model));
    let active_rev = host_revision.unwrap_or(&rust_rev);

    let (expected_rev, ops) = match parse_compact_ops(patch_dsl) {
        Ok(x) => x,
        Err(msg) => {
            return format!(
                "{{\"ok\": false, \"code\": \"PATCH_SYNTAX_ERROR\", \"old_revision\": \"{}\", \"error\": \"{}\"}}\n",
                json_esc(active_rev),
                json_esc(&msg)
            );
        }
    };

    if let Some(exp) = &expected_rev {
        if exp != "*" && exp != "HEAD" && exp != active_rev && exp != &rust_rev {
            return format!(
                "{{\"ok\": false, \"code\": \"REVISION_MISMATCH\", \"old_revision\": \"{}\", \"expected_revision\": \"{}\", \"error\": \"Revision mismatch: expected {}, current is {}\"}}\n",
                json_esc(active_rev),
                json_esc(exp),
                json_esc(exp),
                json_esc(active_rev)
            );
        }
    }

    let mut working = source.to_string();
    for op in &ops {
        match apply_single_op(&working, op) {
            Ok(next) => working = next,
            Err(err) => {
                return format!(
                    "{{\"ok\": false, \"code\": \"PATCH_TARGET_ERROR\", \"old_revision\": \"{}\", \"error\": \"{}\"}}\n",
                    json_esc(active_rev),
                    json_esc(&err)
                );
            }
        }
    }

    let mut post_diags = Vec::new();
    let post_doc = parse_source(&working, "model.arch", &mut post_diags);
    let post_model = analyze(&post_doc, &mut post_diags);
    if post_diags.iter().any(|d| d.severity == Severity::Error) {
        let errs: Vec<String> = post_diags
            .iter()
            .filter(|d| d.severity == Severity::Error)
            .map(|d| format!("{}: {}", d.code, d.message))
            .collect();
        return format!(
            "{{\"ok\": false, \"code\": \"VALIDATION_FAILED\", \"old_revision\": \"{}\", \"error\": \"{}\"}}\n",
            json_esc(active_rev),
            json_esc(&errs.join("; "))
        );
    }

    let new_rev = extract_revision_id(&model_to_canonical_json(&post_model));
    let clash_rep = detect_clashes(&post_model);
    format!(
        "{{\"ok\": true, \"engine\": \"rust-native\", \"old_revision\": \"{}\", \"new_revision\": \"{}\", \"ops_applied\": {}, \"clash_summary\": {{\"errors\": {}, \"warnings\": {}}}, \"patched_source\": \"{}\"}}\n",
        json_esc(active_rev),
        json_esc(&new_rev),
        ops.len(),
        clash_rep.errors,
        clash_rep.warnings,
        json_esc(&working)
    )
}

pub fn check_source_json(source: &str) -> String {
    let mut diags = Vec::new();
    let doc = parse_source(source, "model.arch", &mut diags);
    let model = analyze(&doc, &mut diags);
    let has_err = diags.iter().any(|d| d.severity == Severity::Error);
    let rev = extract_revision_id(&model_to_canonical_json(&model));
    let clashes = if !has_err {
        Some(detect_clashes(&model))
    } else {
        None
    };
    let d_json: Vec<String> = diags
        .iter()
        .map(|d| {
            let (line, col) = d.span.as_ref().map(|s| (s.start_line, s.start_col)).unwrap_or((1, 1));
            format!(
                "{{\"code\": \"{}\", \"severity\": \"{}\", \"line\": {}, \"col\": {}, \"message\": \"{}\"}}",
                json_esc(&d.code),
                d.severity.as_str(),
                line,
                col,
                json_esc(&d.message)
            )
        })
        .collect();
    let (ce, cw) = clashes.map(|c| (c.errors, c.warnings)).unwrap_or((0, 0));
    format!(
        "{{\"ok\": {}, \"engine\": \"rust-native\", \"version\": \"{}\", \"project\": \"{}\", \"revision_id\": \"{}\", \"entity_count\": {}, \"levels\": {}, \"clash_errors\": {}, \"clash_warnings\": {}, \"diagnostics\": [{}]}}\n",
        !has_err,
        json_esc(&model.version),
        json_esc(&model.project_name),
        json_esc(&rev),
        model.entity_count,
        model.levels.len(),
        ce,
        cw,
        d_json.join(", ")
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_column_opening_clash_and_applies_compact_patch() {
        let src = "@version 1.0;\nproject demo {\n  units: mm;\n  level g {\n    elevation: 0mm;\n    height: 3000mm;\n    column C1 { origin: (1000mm, 0mm); size: (300mm, 300mm); height: 3000mm; }\n    wall W1 {\n      start: (0mm, 115mm);\n      end: (5000mm, 115mm);\n      thickness: 230mm;\n      height: 3000mm;\n      door D1 { offset: 950mm; width: 900mm; height: 2100mm; }\n    }\n  }\n}\n";
        let mut diags = Vec::new();
        let doc = parse_source(src, "demo.arch", &mut diags);
        let model = analyze(&doc, &mut diags);
        assert!(diags.is_empty());
        let rep = detect_clashes(&model);
        assert_eq!(rep.errors, 1);
        assert_eq!(rep.findings[0].code, "CLASH-STR-01");
        let hint = rep.findings[0].fix_hint.as_ref().expect("expected fix hint");
        let res_json = apply_compact_patch_json(src, &hint.suggested_patch, None);
        assert!(res_json.contains("\"ok\": true"), "{}", res_json);
        assert!(res_json.contains("\"errors\": 0"), "{}", res_json);
    }
}
