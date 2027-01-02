//! Native 2D planar geometry predicates, polygon clipping, footprints, and opening checks (Spec §5.1).

pub type Point2 = (f64, f64);

/// Signed area via shoelace formula (positive for CCW winding).
pub fn signed_area(pts: &[Point2]) -> f64 {
    if pts.len() < 3 {
        return 0.0;
    }
    let mut sum = 0.0;
    for i in 0..pts.len() {
        let (x1, y1) = pts[i];
        let (x2, y2) = pts[(i + 1) % pts.len()];
        sum += x1 * y2 - x2 * y1;
    }
    sum * 0.5
}

pub fn polygon_area(pts: &[Point2]) -> f64 {
    signed_area(pts).abs()
}

pub fn polygon_bounds(pts: &[Point2]) -> (f64, f64, f64, f64) {
    if pts.is_empty() {
        return (0.0, 0.0, 0.0, 0.0);
    }
    let mut minx = f64::INFINITY;
    let mut miny = f64::INFINITY;
    let mut maxx = f64::NEG_INFINITY;
    let mut maxy = f64::NEG_INFINITY;
    for &(x, y) in pts {
        if x < minx { minx = x; }
        if y < miny { miny = y; }
        if x > maxx { maxx = x; }
        if y > maxy { maxy = y; }
    }
    (minx, miny, maxx, maxy)
}

fn orient(a: Point2, b: Point2, c: Point2) -> f64 {
    (b.0 - a.0) * (c.1 - a.1) - (b.1 - a.1) * (c.0 - a.0)
}

fn on_segment(a: Point2, b: Point2, p: Point2) -> bool {
    let eps = 1e-9;
    p.0 >= a.0.min(b.0) - eps
        && p.0 <= a.0.max(b.0) + eps
        && p.1 >= a.1.min(b.1) - eps
        && p.1 <= a.1.max(b.1) + eps
}

/// Exact-style proper/improper segment intersection predicate.
pub fn segments_intersect(a: Point2, b: Point2, c: Point2, d: Point2) -> bool {
    let o1 = orient(a, b, c);
    let o2 = orient(a, b, d);
    let o3 = orient(c, d, a);
    let o4 = orient(c, d, b);
    let eps = 1e-9;

    if (o1 > eps && o2 < -eps || o1 < -eps && o2 > eps)
        && (o3 > eps && o4 < -eps || o3 < -eps && o4 > eps)
    {
        return true;
    }
    if o1.abs() <= eps && on_segment(a, b, c) {
        return true;
    }
    if o2.abs() <= eps && on_segment(a, b, d) {
        return true;
    }
    if o3.abs() <= eps && on_segment(c, d, a) {
        return true;
    }
    if o4.abs() <= eps && on_segment(c, d, b) {
        return true;
    }
    false
}

/// Strict interior segment crossing (excludes endpoint/boundary touching).
pub fn segments_properly_cross(a: Point2, b: Point2, c: Point2, d: Point2) -> bool {
    let o1 = orient(a, b, c);
    let o2 = orient(a, b, d);
    let o3 = orient(c, d, a);
    let o4 = orient(c, d, b);
    let eps = 1e-5;
    (o1 > eps && o2 < -eps || o1 < -eps && o2 > eps)
        && (o3 > eps && o4 < -eps || o3 < -eps && o4 > eps)
}

/// Point strictly inside polygon (returns false on boundary within `eps`).
pub fn point_strictly_in_polygon(p: Point2, poly: &[Point2]) -> bool {
    if poly.len() < 3 {
        return false;
    }
    let eps = 1e-4;
    for i in 0..poly.len() {
        let a = poly[i];
        let b = poly[(i + 1) % poly.len()];
        let dx = b.0 - a.0;
        let dy = b.1 - a.1;
        let len2 = dx * dx + dy * dy;
        if len2 > 1e-12 {
            let t = (((p.0 - a.0) * dx + (p.1 - a.1) * dy) / len2).clamp(0.0, 1.0);
            let px = a.0 + t * dx;
            let py = a.1 + t * dy;
            if ((p.0 - px).powi(2) + (p.1 - py).powi(2)).sqrt() <= eps {
                return false;
            }
        }
    }
    let mut inside = false;
    let mut j = poly.len() - 1;
    for i in 0..poly.len() {
        let (xi, yi) = poly[i];
        let (xj, yj) = poly[j];
        let intersect = ((yi > p.1) != (yj > p.1))
            && (p.0 < (xj - xi) * (p.1 - yi) / (yj - yi + 1e-30) + xi);
        if intersect {
            inside = !inside;
        }
        j = i;
    }
    inside
}

/// Ensure CCW vertex ordering for Sutherland-Hodgman convex clipping.
fn ensure_ccw(pts: &[Point2]) -> Vec<Point2> {
    let mut out = pts.to_vec();
    if signed_area(&out) < 0.0 {
        out.reverse();
    }
    out
}

fn is_convex_ccw(pts: &[Point2]) -> bool {
    if pts.len() < 3 {
        return false;
    }
    for i in 0..pts.len() {
        let a = pts[i];
        let b = pts[(i + 1) % pts.len()];
        let c = pts[(i + 2) % pts.len()];
        if orient(a, b, c) < -1e-6 {
            return false;
        }
    }
    true
}

fn line_intersect(p1: Point2, p2: Point2, a: Point2, b: Point2) -> Point2 {
    let dx1 = p2.0 - p1.0;
    let dy1 = p2.1 - p1.1;
    let dx2 = b.0 - a.0;
    let dy2 = b.1 - a.1;
    let denom = dx1 * dy2 - dy1 * dx2;
    if denom.abs() < 1e-12 {
        return p2;
    }
    let t = ((a.0 - p1.0) * dy2 - (a.1 - p1.1) * dx2) / denom;
    (p1.0 + t * dx1, p1.1 + t * dy1)
}

/// Exact convex-polygon clip via Sutherland-Hodgman; falls back to dense sampling for concave polygons.
pub fn polygon_intersection_area(subject: &[Point2], clip: &[Point2]) -> f64 {
    if subject.len() < 3 || clip.len() < 3 {
        return 0.0;
    }
    let (ax0, ay0, ax1, ay1) = polygon_bounds(subject);
    let (bx0, by0, bx1, by1) = polygon_bounds(clip);
    let ix0 = ax0.max(bx0);
    let iy0 = ay0.max(by0);
    let ix1 = ax1.min(bx1);
    let iy1 = ay1.min(by1);
    if ix1 <= ix0 + 1e-6 || iy1 <= iy0 + 1e-6 {
        return 0.0;
    }

    let sub_ccw = ensure_ccw(subject);
    let clip_ccw = ensure_ccw(clip);
    if is_convex_ccw(&sub_ccw) && is_convex_ccw(&clip_ccw) {
        let mut output = sub_ccw;
        for i in 0..clip_ccw.len() {
            let a = clip_ccw[i];
            let b = clip_ccw[(i + 1) % clip_ccw.len()];
            let input = output;
            output = Vec::new();
            if input.is_empty() {
                break;
            }
            let mut s = *input.last().unwrap();
            for &e in &input {
                let e_in = orient(a, b, e) >= -1e-9;
                let s_in = orient(a, b, s) >= -1e-9;
                if e_in {
                    if !s_in {
                        output.push(line_intersect(s, e, a, b));
                    }
                    output.push(e);
                } else if s_in {
                    output.push(line_intersect(s, e, a, b));
                }
                s = e;
            }
        }
        return polygon_area(&output);
    }

    // Concave fallback: 32x32 supersampled intersection box integration
    let nx = 32usize;
    let ny = 32usize;
    let dx = (ix1 - ix0) / (nx as f64);
    let dy = (iy1 - iy0) / (ny as f64);
    let mut hits = 0usize;
    for ix in 0..nx {
        let px = ix0 + (ix as f64 + 0.5) * dx;
        for iy in 0..ny {
            let py = iy0 + (iy as f64 + 0.5) * dy;
            if point_strictly_in_polygon((px, py), subject)
                && point_strictly_in_polygon((px, py), clip)
            {
                hits += 1;
            }
        }
    }
    (hits as f64) * dx * dy
}

/// Build an axis-rotated rectangle polygon from `origin`, `(w, d)`, and `rot_deg`.
pub fn rect_polygon(origin: Point2, size: Point2, rot_deg: f64) -> Vec<Point2> {
    let rad = rot_deg.to_radians();
    let (c, s) = (rad.cos(), rad.sin());
    let (ox, oy) = origin;
    let (w, d) = size;
    let corners = [(0.0, 0.0), (w, 0.0), (w, d), (0.0, d)];
    corners
        .iter()
        .map(|&(lx, ly)| (ox + lx * c - ly * s, oy + lx * s + ly * c))
        .collect()
}

/// Build wall footprint polygon in mm matching Python `geom2d._wall_footprint`.
pub fn wall_footprint_mm(start: Point2, end: Point2, thickness: f64, alignment: &str) -> Vec<Point2> {
    let dx = end.0 - start.0;
    let dy = end.1 - start.1;
    let len = (dx * dx + dy * dy).sqrt();
    if len <= 1e-6 {
        return Vec::new();
    }
    let (ux, uy) = (dx / len, dy / len);
    let (nx, ny) = (-uy, ux);
    let (d_right, d_left) = match alignment {
        "left" => (-thickness, 0.0),
        "right" => (0.0, thickness),
        _ => (-thickness * 0.5, thickness * 0.5),
    };
    vec![
        (start.0 + nx * d_right, start.1 + ny * d_right),
        (end.0 + nx * d_right, end.1 + ny * d_right),
        (end.0 + nx * d_left, end.1 + ny * d_left),
        (start.0 + nx * d_left, start.1 + ny * d_left),
    ]
}

/// Compute opening centerline endpoints, outward normal, and buffered footprint matching Python `geom2d`.
pub fn opening_geom_mm(
    wall_start: Point2,
    wall_end: Point2,
    wall_thickness: f64,
    offset_mm: f64,
    width_mm: f64,
) -> (Point2, Point2, Point2, Vec<Point2>) {
    let dx = wall_end.0 - wall_start.0;
    let dy = wall_end.1 - wall_start.1;
    let len = (dx * dx + dy * dy).sqrt().max(1e-6);
    let (ux, uy) = (dx / len, dy / len);
    let (nx, ny) = (-uy, ux);
    let p1 = (wall_start.0 + ux * offset_mm, wall_start.1 + uy * offset_mm);
    let p2 = (
        wall_start.0 + ux * (offset_mm + width_mm),
        wall_start.1 + uy * (offset_mm + width_mm),
    );
    let half = wall_thickness * 0.5 + 2.0;
    let poly = vec![
        (p1.0 - nx * half, p1.1 - ny * half),
        (p2.0 - nx * half, p2.1 - ny * half),
        (p2.0 + nx * half, p2.1 + ny * half),
        (p1.0 + nx * half, p1.1 + ny * half),
    ];
    (p1, p2, (nx, ny), poly)
}

/// Validate that a simple polygon has >= 3 vertices, non-zero area, and no self-intersections.
pub fn is_valid_polygon(pts: &[Point2]) -> bool {
    let n = pts.len();
    if n < 3 || polygon_area(pts) <= 1e-6 {
        return false;
    }
    for i in 0..n {
        let a = pts[i];
        let b = pts[(i + 1) % n];
        for j in (i + 1)..n {
            if j == i || j == (i + 1) % n || (j + 1) % n == i {
                continue;
            }
            let c = pts[j];
            let d = pts[(j + 1) % n];
            if segments_intersect(a, b, c, d) {
                return false;
            }
        }
    }
    true
}

/// Validate an opening interval [offset, offset + width] and [sill, sill + height] on a host wall.
pub fn opening_fits_wall(
    wall_len_mm: f64,
    wall_height_mm: f64,
    offset_mm: f64,
    width_mm: f64,
    sill_mm: f64,
    height_mm: f64,
) -> bool {
    let eps = 1e-6;
    width_mm > 0.0
        && height_mm > 0.0
        && offset_mm >= -eps
        && offset_mm + width_mm <= wall_len_mm + eps
        && sill_mm >= -eps
        && sill_mm + height_mm <= wall_height_mm + eps
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rect_area_and_bowtie_rejected() {
        let rect = [(0.0, 0.0), (6000.0, 0.0), (6000.0, 4000.0), (0.0, 4000.0)];
        assert!(is_valid_polygon(&rect));
        assert!((polygon_area(&rect) / 1e6 - 24.0).abs() < 1e-9);

        let bowtie = [(0.0, 0.0), (4000.0, 4000.0), (4000.0, 0.0), (0.0, 4000.0)];
        assert!(!is_valid_polygon(&bowtie));
    }

    #[test]
    fn convex_clip_area_exact() {
        let a = [(0.0, 0.0), (300.0, 0.0), (300.0, 300.0), (0.0, 300.0)];
        let b = [(150.0, 0.0), (450.0, 0.0), (450.0, 200.0), (150.0, 200.0)];
        assert!((polygon_intersection_area(&a, &b) - 30_000.0).abs() < 1e-6);
    }

    #[test]
    fn opening_fit_checks() {
        assert!(opening_fits_wall(6000.0, 3000.0, 1200.0, 900.0, 0.0, 2100.0));
        assert!(!opening_fits_wall(6000.0, 3000.0, 1200.0, 5500.0, 0.0, 2100.0));
    }
}
