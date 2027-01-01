//! Native 2D planar geometry predicates, polygon validation, and opening checks (Spec §5.1).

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
            // Skip adjacent edges (they share a vertex)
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
    fn opening_fit_checks() {
        assert!(opening_fits_wall(6000.0, 3000.0, 1200.0, 900.0, 0.0, 2100.0));
        assert!(!opening_fits_wall(6000.0, 3000.0, 1200.0, 5500.0, 0.0, 2100.0));
    }
}
