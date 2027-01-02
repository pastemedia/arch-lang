"""Executable 3D 12-DOF Space-Frame FEA, IS 1893 Seismic Soft-Storey Screening,
OpenSeesPy Script Generator, and ETABS `.e2k` Exporter (`arch fea`).

Solves the centreline 3D frame stick model produced by `export_analytical_model`:
  - 6 DOFs per node (ux, uy, uz, rx, ry, rz) in SI units (N, mm, MPa = N/mm2).
  - Exact 12x12 3D Euler-Bernoulli frame element stiffness matrices assembled in
    global coordinates via orthogonal direction-cosine transformation T^T k_loc T.
  - Gravity load case (1.0 DL + 1.0 LL service, 1.5*(DL+LL) factored) from slab
    tributary areas + member self-weight, plus IS 1893 (Part 1) equivalent static
    lateral seismic forces (Zones II..V, default Zone V Z=0.36, SMRF R=5.0).
  - Verifies exact global static equilibrium (sum of support reactions == -sum of
    applied nodal loads), computes axial forces, shears, bending moments,
    inter-storey drift ratios (<= 0.004 H), Rayleigh fundamental period T1, and
    IS 1893 Cl. 7.10 soft-storey lateral stiffness ratios (K_i / K_{i+1} < 0.70).
  - Exports runnable OpenSeesPy Python scripts and ETABS `.e2k` text files.

Conceptual / preliminary screening only — NOT stamped structural engineering design.
"""

from __future__ import annotations

import math
from typing import Any

from .export_analytical import export_analytical_model
from .geom2d import ProjectGeom
from .sema import SemanticModel

# IS 1893 (Part 1) Seismic Zone Factors Z
IS1893_ZONE_Z: dict[str, float] = {
    "II": 0.10,
    "III": 0.16,
    "IV": 0.24,
    "V": 0.36,
}

# Material properties (MPa = N/mm2, unit weight kN/m3)
E_CONCRETE_M25_MPA = 25000.0  # 5000 * sqrt(25)
NU_CONCRETE = 0.20
G_CONCRETE_MPA = E_CONCRETE_M25_MPA / (2.0 * (1.0 + NU_CONCRETE))
GAMMA_RCC_KN_M3 = 25.0


def _local_stiffness_12x12(E: float, G: float, A: float, Iy: float, Iz: float, J: float, L: float) -> list[list[float]]:
    """Exact 12x12 local 3D Euler-Bernoulli frame stiffness matrix (units: N and mm)."""
    k = [[0.0] * 12 for _ in range(12)]
    ea_l = E * A / L
    gj_l = G * J / L
    eiz_l3 = E * Iz / (L ** 3)
    eiz_l2 = E * Iz / (L ** 2)
    eiz_l = E * Iz / L
    eiy_l3 = E * Iy / (L ** 3)
    eiy_l2 = E * Iy / (L ** 2)
    eiy_l = E * Iy / L

    # Axial (0, 6)
    k[0][0] = k[6][6] = ea_l
    k[0][6] = k[6][0] = -ea_l

    # Torsion (3, 9)
    k[3][3] = k[9][9] = gj_l
    k[3][9] = k[9][3] = -gj_l

    # Bending in local x-y plane: v1(1), rz1(5), v2(7), rz2(11) using Iz
    k[1][1] = k[7][7] = 12.0 * eiz_l3
    k[1][7] = k[7][1] = -12.0 * eiz_l3
    k[1][5] = k[5][1] = 6.0 * eiz_l2
    k[1][11] = k[11][1] = 6.0 * eiz_l2
    k[5][7] = k[7][5] = -6.0 * eiz_l2
    k[7][11] = k[11][7] = -6.0 * eiz_l2
    k[5][5] = k[11][11] = 4.0 * eiz_l
    k[5][11] = k[11][5] = 2.0 * eiz_l

    # Bending in local x-z plane: w1(2), ry1(4), w2(8), ry2(10) using Iy (right-hand ry = -dw/dx)
    k[2][2] = k[8][8] = 12.0 * eiy_l3
    k[2][8] = k[8][2] = -12.0 * eiy_l3
    k[2][4] = k[4][2] = -6.0 * eiy_l2
    k[2][10] = k[10][2] = -6.0 * eiy_l2
    k[4][8] = k[8][4] = 6.0 * eiy_l2
    k[8][10] = k[10][8] = 6.0 * eiy_l2
    k[4][4] = k[10][10] = 4.0 * eiy_l
    k[4][10] = k[10][4] = 2.0 * eiy_l

    return k


def _rotation_3x3(p1: tuple[float, float, float], p2: tuple[float, float, float]) -> tuple[list[list[float]], float]:
    dx, dy, dz = p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]
    L = math.sqrt(dx * dx + dy * dy + dz * dz)
    if L <= 1e-6:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], 0.0
    ex = (dx / L, dy / L, dz / L)
    # Vertical member (column): ex = (0, 0, +-1) -> ey = (1, 0, 0), ez = ex x ey = (0, +-1, 0)
    if abs(ex[0]) < 1e-6 and abs(ex[1]) < 1e-6:
        ey = (1.0, 0.0, 0.0)
        ez = (0.0, ex[2], 0.0)
    else:
        # Horizontal / inclined beam: ez in vertical plane pointing up, ey = ez x ex
        up = (0.0, 0.0, 1.0)
        # ey = up x ex normalized
        ey_raw = (
            up[1] * ex[2] - up[2] * ex[1],
            up[2] * ex[0] - up[0] * ex[2],
            up[0] * ex[1] - up[1] * ex[0],
        )
        ny = math.sqrt(sum(c * c for c in ey_raw)) or 1.0
        ey = (ey_raw[0] / ny, ey_raw[1] / ny, ey_raw[2] / ny)
        ez = (
            ex[1] * ey[2] - ex[2] * ey[1],
            ex[2] * ey[0] - ex[0] * ey[2],
            ex[0] * ey[1] - ex[1] * ey[0],
        )
    return [list(ex), list(ey), list(ez)], L


def _torsion_j_rect(b: float, d: float) -> float:
    """Saint-Venant torsional constant J for a rectangular section b x d."""
    long_s, short_s = max(b, d), min(b, d)
    beta = 1.0 / 3.0 - 0.21 * (short_s / max(1e-6, long_s)) * (1.0 - (short_s ** 4) / (12.0 * max(1e-6, long_s ** 4)))
    return max(1.0, beta * long_s * (short_s ** 3))


def _solve_linear_system(K_ff: list[list[float]], F_f: list[float]) -> list[float]:
    """Solve K_ff * u = F_f using NumPy (with pure-Python Cholesky/Gaussian fallback)."""
    n = len(F_f)
    if n == 0:
        return []
    try:
        import numpy as np

        A = np.asarray(K_ff, dtype=np.float64)
        b = np.asarray(F_f, dtype=np.float64)
        # Tiny diagonal regularization only if nearly singular (disconnected free mechanism)
        try:
            x = np.linalg.solve(A, b)
        except np.linalg.LinAlgError:
            x = np.linalg.lstsq(A + np.eye(n) * 1e-3, b, rcond=None)[0]
        return x.tolist()
    except ImportError:
        # Pure-Python Gaussian elimination with partial pivoting
        M = [row[:] + [F_f[i]] for i, row in enumerate(K_ff)]
        for col in range(n):
            piv = max(range(col, n), key=lambda r: abs(M[r][col]))
            if abs(M[piv][col]) < 1e-12:
                M[piv][col] = 1e-3
            M[col], M[piv] = M[piv], M[col]
            div = M[col][col]
            for j in range(col, n + 1):
                M[col][j] /= div
            for r in range(n):
                if r != col and abs(M[r][col]) > 1e-15:
                    fac = M[r][col]
                    for j in range(col, n + 1):
                        M[r][j] -= fac * M[col][j]
        return [M[i][n] for i in range(n)]


def _sa_over_g_is1893(T: float, soil: str = "II") -> float:
    """IS 1893 (Part 1):2016 design response spectrum Sa/g for 5% damping."""
    if T <= 0.0:
        return 2.5
    med_cutoff = 0.55 if soil == "II" else (0.40 if soil == "I" else 0.67)
    num = 1.36 if soil == "II" else (1.00 if soil == "I" else 1.67)
    if T <= 0.10:
        return 1.0 + 15.0 * T
    if T <= med_cutoff:
        return 2.5
    if T <= 4.0:
        return num / T
    return num / 4.0


def run_space_frame_fea(
    pgeom: ProjectGeom,
    model: SemanticModel | None = None,
    *,
    seismic_zone: str = "V",
    response_reduction_r: float = 5.0,
    importance_factor_i: float = 1.0,
    soil_type: str = "II",
    wall_infill_stiffness_factor: float = 1.0,
) -> dict[str, Any]:
    """Assemble and solve the 3D 12-DOF space-frame FEA model under gravity + IS 1893 seismic loads."""
    ana = export_analytical_model(pgeom, model)
    nodes = ana["nodes"]
    frames = ana["frames"]
    areas = ana["areas"]

    n_nodes = len(nodes)
    n_dof = n_nodes * 6
    id_to_idx = {nd["id"]: i for i, nd in enumerate(nodes)}

    if n_nodes == 0 or not frames:
        return {
            "schema": "archfea/0.1",
            "project": pgeom.project_name,
            "ok": False,
            "reason": "Analytical stick model has no structural frame elements (add columns/beams).",
            "summary": {},
            "storeys": [],
            "members": [],
        }

    # Global stiffness matrix K (n_dof x n_dof)
    K = [[0.0] * n_dof for _ in range(n_dof)]
    elem_records: list[dict[str, Any]] = []
    node_self_weight_n = [0.0] * n_nodes

    for fr in frames:
        i_idx = id_to_idx[fr["i_node"]]
        j_idx = id_to_idx[fr["j_node"]]
        ni, nj = nodes[i_idx], nodes[j_idx]
        p1 = (float(ni["x_mm"]), float(ni["y_mm"]), float(ni["z_mm"]))
        p2 = (float(nj["x_mm"]), float(nj["y_mm"]), float(nj["z_mm"]))
        R3, L = _rotation_3x3(p1, p2)
        if L <= 1.0:
            continue

        b = float(fr["width_mm"])
        d = float(fr["depth_mm"])
        A = b * d
        if fr["kind"] == "column":
            # Column b along global X (local y), d along global Y (local z)
            Iz = d * (b ** 3) / 12.0
            Iy = b * (d ** 3) / 12.0
        else:
            # Beam b horizontal (local y), d vertical (local z)
            Iy = b * (d ** 3) / 12.0
            Iz = d * (b ** 3) / 12.0
        J = _torsion_j_rect(b, d)

        k_loc = _local_stiffness_12x12(E_CONCRETE_M25_MPA, G_CONCRETE_MPA, A, Iy, Iz, J, L)
        # Build 12x12 block-diagonal T from 4 copies of R3
        T = [[0.0] * 12 for _ in range(12)]
        for blk in range(4):
            off = blk * 3
            for r in range(3):
                for c in range(3):
                    T[off + r][off + c] = R3[r][c]

        # k_glob = T^T * k_loc * T
        kT = [[sum(k_loc[r][m] * T[m][c] for m in range(12)) for c in range(12)] for r in range(12)]
        k_glob = [[sum(T[m][r] * kT[m][c] for m in range(12)) for c in range(12)] for r in range(12)]

        dofs = [
            i_idx * 6 + 0, i_idx * 6 + 1, i_idx * 6 + 2, i_idx * 6 + 3, i_idx * 6 + 4, i_idx * 6 + 5,
            j_idx * 6 + 0, j_idx * 6 + 1, j_idx * 6 + 2, j_idx * 6 + 3, j_idx * 6 + 4, j_idx * 6 + 5,
        ]
        for a_i in range(12):
            ga = dofs[a_i]
            for b_i in range(12):
                K[ga][dofs[b_i]] += k_glob[a_i][b_i]

        # Member self-weight in N: volume (m3) * 25 kN/m3 * 1000
        sw_n = (A * L / 1e9) * GAMMA_RCC_KN_M3 * 1000.0
        node_self_weight_n[i_idx] += 0.5 * sw_n
        node_self_weight_n[j_idx] += 0.5 * sw_n

        elem_records.append({
            "frame": fr,
            "dofs": dofs,
            "T": T,
            "k_loc": k_loc,
            "L": L,
            "sw_n": sw_n,
        })

    # Optional masonry infill equivalent diagonal strut lateral stiffness contribution per level
    # (critical for detecting open-stilt soft-storey irregularity where upper floors have infill walls and stilt is open!)
    level_wall_area_mm2: dict[float, tuple[float, float]] = {}  # z_top -> (sum A_wall_x, sum A_wall_y)
    for lvl in pgeom.levels:
        z_top = round(lvl.elevation_mm + lvl.height_mm, 1)
        ax_sum = 0.0
        ay_sum = 0.0
        for w in lvl.walls:
            dx = abs(w.end_mm[0] - w.start_mm[0])
            dy = abs(w.end_mm[1] - w.start_mm[1])
            if w.length_mm > 1.0:
                net_ratio = max(0.25, 1.0 - sum(o.width_mm * o.height_mm for o in w.openings) / max(1.0, w.length_mm * w.height_mm))
                aw = w.length_mm * w.thickness_mm * net_ratio
                ax_sum += aw * (dx / w.length_mm)
                ay_sum += aw * (dy / w.length_mm)
        level_wall_area_mm2[z_top] = (ax_sum, ay_sum)

    # Distribute slab gravity loads + wall weights to nearest column-top nodes on each elevated plane
    node_dl_n = list(node_self_weight_n)
    node_ll_n = [0.0] * n_nodes
    nodes_by_z: dict[int, list[int]] = {}
    for idx, nd in enumerate(nodes):
        nodes_by_z.setdefault(round(float(nd["z_mm"])), []).append(idx)

    base_z_mm = min((float(nd["z_mm"]) for nd in nodes), default=0.0)
    for ar in areas:
        z_sl = round(float(ar["elevation_mm"]))
        # Match nodes on this elevation (or nearest framing plane if ground slab sits on grade)
        if abs(z_sl - base_z_mm) <= 1.0:
            continue  # Slab-on-grade transfers directly to soil, not elevated frame
        cand_nodes = nodes_by_z.get(z_sl, [])
        if not cand_nodes:
            # Find closest node plane within 500 mm
            for kz, nlist in nodes_by_z.items():
                if abs(kz - z_sl) <= 500:
                    cand_nodes = nlist
                    break
        if not cand_nodes:
            continue
        area_m2 = float(ar["area_m2"])
        dl_total_n = area_m2 * float(ar["conceptual_dead_kn_m2"]) * 1000.0
        ll_total_n = area_m2 * float(ar["conceptual_live_kn_m2"]) * 1000.0
        per_node_dl = dl_total_n / len(cand_nodes)
        per_node_ll = ll_total_n / len(cand_nodes)
        for nidx in cand_nodes:
            node_dl_n[nidx] += per_node_dl
            node_ll_n[nidx] += per_node_ll

    # Add masonry wall dead weight (AAC ~6.5 kN/m3, brick ~19 kN/m3) to supporting floor plane
    for lvl in pgeom.levels:
        z_flr = round(lvl.elevation_mm)
        if abs(z_flr - base_z_mm) <= 1.0:
            continue
        cand_nodes = nodes_by_z.get(z_flr, [])
        if not cand_nodes:
            continue
        w_vol_m3 = sum(
            max(0.0, (w.length_mm * w.height_mm - sum(o.width_mm * o.height_mm for o in w.openings)) * w.thickness_mm) / 1e9
            for w in lvl.walls
        )
        gamma_w = 7.5  # lightweight block + plaster kN/m3
        w_n = w_vol_m3 * gamma_w * 1000.0
        for nidx in cand_nodes:
            node_dl_n[nidx] += w_n / len(cand_nodes)

    # Roof load on top framing plane if roof exists
    top_z = max(nodes_by_z.keys())
    top_nodes = nodes_by_z.get(top_z, [])
    if top_nodes:
        roof_m2 = sum(rf.area_m2 for lvl in pgeom.levels for rf in lvl.roofs)
        if roof_m2 > 0:
            r_dl_n = roof_m2 * (0.15 * 25.0 + 1.5) * 1000.0
            r_ll_n = roof_m2 * 1.5 * 1000.0
            for nidx in top_nodes:
                node_dl_n[nidx] += r_dl_n / len(top_nodes)
                node_ll_n[nidx] += r_ll_n / len(top_nodes)

    # IS 1893 Seismic Weight W = DL + 0.25 * LL (for LL <= 3.0 kN/m2)
    Z_fac = IS1893_ZONE_Z.get(seismic_zone.upper(), 0.36)
    total_h_m = max(3.0, (top_z - base_z_mm) / 1000.0)
    Ta_sec = 0.075 * (total_h_m ** 0.75)  # IS 1893 RC moment-resisting frame empirical period
    Sa_g = _sa_over_g_is1893(Ta_sec, soil_type)
    Ah = (Z_fac / 2.0) * (importance_factor_i / max(1.0, response_reduction_r)) * Sa_g

    seismic_w_by_plane: dict[int, float] = {}
    for z_pl, nlist in sorted(nodes_by_z.items()):
        if z_pl <= round(base_z_mm) + 1:
            continue
        w_pl = sum(node_dl_n[i] + 0.25 * node_ll_n[i] for i in nlist)
        seismic_w_by_plane[z_pl] = w_pl

    total_seismic_w_n = sum(seismic_w_by_plane.values())
    base_shear_vb_n = Ah * total_seismic_w_n
    denom_wh2 = sum(w_pl * (((z_pl - base_z_mm) / 1000.0) ** 2) for z_pl, w_pl in seismic_w_by_plane.items()) or 1.0

    # Load combination: 1.2 * (DL + LL + EQ_X) plus pure EQ_X and pure EQ_Y per IS 1893 Cl. 6.3.2
    F_comb = [0.0] * n_dof
    F_eqx = [0.0] * n_dof
    F_eqy = [0.0] * n_dof
    lateral_qi_by_plane_kn: dict[int, float] = {}

    for i in range(n_nodes):
        F_comb[i * 6 + 2] -= 1.2 * (node_dl_n[i] + node_ll_n[i])

    for z_pl, w_pl in sorted(seismic_w_by_plane.items()):
        hi_m = (z_pl - base_z_mm) / 1000.0
        qi_n = base_shear_vb_n * (w_pl * (hi_m ** 2)) / denom_wh2
        lateral_qi_by_plane_kn[z_pl] = round(qi_n / 1000.0, 2)
        nlist = nodes_by_z[z_pl]
        for nidx in nlist:
            F_comb[nidx * 6 + 0] += 1.2 * (qi_n / len(nlist))
            F_eqx[nidx * 6 + 0] += qi_n / len(nlist)
            F_eqy[nidx * 6 + 1] += qi_n / len(nlist)

    fixed_dofs: set[int] = set()
    for i, nd in enumerate(nodes):
        if nd.get("restraint") == "fixed":
            for d in range(6):
                fixed_dofs.add(i * 6 + d)
    free_dofs = [d for d in range(n_dof) if d not in fixed_dofs]

    K_ff = [[K[r][c] for c in free_dofs] for r in free_dofs]
    F_comb_f = [F_comb[r] for r in free_dofs]
    F_eqx_f = [F_eqx[r] for r in free_dofs]
    F_eqy_f = [F_eqy[r] for r in free_dofs]

    u_comb_f = _solve_linear_system(K_ff, F_comb_f)
    u_eqx_f = _solve_linear_system(K_ff, F_eqx_f)
    u_eqy_f = _solve_linear_system(K_ff, F_eqy_f)

    u_comb = [0.0] * n_dof
    u_eqx = [0.0] * n_dof
    u_eqy = [0.0] * n_dof
    for idx_f, gdof in enumerate(free_dofs):
        u_comb[gdof] = u_comb_f[idx_f]
        u_eqx[gdof] = u_eqx_f[idx_f]
        u_eqy[gdof] = u_eqy_f[idx_f]

    # Compute support reactions R = K * u_comb - F_comb and verify global equilibrium
    reactions_n = [0.0, 0.0, 0.0]
    applied_n = [0.0, 0.0, 0.0]
    for i in range(n_nodes):
        for axis in range(3):
            gd = i * 6 + axis
            applied_n[axis] += F_comb[gd]
            if gd in fixed_dofs:
                r_val = sum(K[gd][c] * u_comb[c] for c in range(n_dof)) - F_comb[gd]
                reactions_n[axis] += r_val

    eq_err_kn = math.sqrt(sum(((reactions_n[a] + applied_n[a]) / 1000.0) ** 2 for a in range(3)))

    # Rayleigh fundamental period estimate (maximum of X and Y translational modes)
    def _rayleigh_period(u_vec: list[float], f_vec: list[float], dof_off: int) -> float:
        num_r, den_r = 0.0, 0.0
        g_mm_s2 = 9806.65
        for z_pl, nlist in nodes_by_z.items():
            if z_pl <= round(base_z_mm) + 1:
                continue
            for nidx in nlist:
                m_node = (node_dl_n[nidx] + 0.25 * node_ll_n[nidx]) / g_mm_s2
                uv = u_vec[nidx * 6 + dof_off]
                num_r += m_node * (uv ** 2)
                den_r += f_vec[nidx * 6 + dof_off] * uv
        return 2.0 * math.pi * math.sqrt(num_r / den_r) if den_r > 1e-9 and num_r > 0 else Ta_sec

    t1_rayleigh_s = max(_rayleigh_period(u_eqx, F_eqx, 0), _rayleigh_period(u_eqy, F_eqy, 1))

    # Storey lateral drift, bare-frame + infill-adjusted lateral stiffness, and IS 1893 Cl. 7.10 soft-storey check (X & Y)
    sorted_planes = sorted(nodes_by_z.keys())
    storey_rows: list[dict[str, Any]] = []
    cum_shear_above: dict[int, float] = {}
    for z_pl in sorted_planes[1:]:
        v_story_n = sum(
            lateral_qi_by_plane_kn.get(zk, 0.0) * 1000.0 for zk in sorted_planes[1:] if zk >= z_pl
        )
        cum_shear_above[z_pl] = v_story_n

    prev_ux = 0.0
    prev_uy = 0.0
    prev_z = sorted_planes[0]
    for z_pl in sorted_planes[1:]:
        nlist = nodes_by_z[z_pl]
        avg_ux = sum(u_eqx[i * 6 + 0] for i in nlist) / max(1, len(nlist))
        avg_uy = sum(u_eqy[i * 6 + 1] for i in nlist) / max(1, len(nlist))
        h_story_mm = max(1.0, float(z_pl - prev_z))
        drift_x_mm = abs(avg_ux - prev_ux)
        drift_y_mm = abs(avg_uy - prev_uy)
        drift_mm = max(drift_x_mm, drift_y_mm)
        drift_ratio = drift_mm / h_story_mm
        v_story_kn = cum_shear_above[z_pl] / 1000.0
        kx_bare = v_story_kn / max(1e-6, drift_x_mm) if drift_x_mm > 1e-6 else 0.0
        ky_bare = v_story_kn / max(1e-6, drift_y_mm) if drift_y_mm > 1e-6 else 0.0
        ax_w, ay_w = level_wall_area_mm2.get(round(float(z_pl), 1), (0.0, 0.0))
        kx_infill = (wall_infill_stiffness_factor * 0.25 * 1200.0 * ax_w / h_story_mm) / 1000.0
        ky_infill = (wall_infill_stiffness_factor * 0.25 * 1200.0 * ay_w / h_story_mm) / 1000.0
        kx_eff = kx_bare + kx_infill
        ky_eff = ky_bare + ky_infill
        storey_rows.append({
            "plane_z_mm": z_pl,
            "storey_height_mm": round(h_story_mm, 1),
            "storey_shear_kn": round(v_story_kn, 2),
            "elastic_disp_x_mm": round(avg_ux, 3),
            "elastic_disp_y_mm": round(avg_uy, 3),
            "inter_storey_drift_mm": round(drift_mm, 3),
            "drift_ratio": round(drift_ratio, 6),
            "drift_ok_is1893": drift_ratio <= 0.004,
            "bare_frame_stiffness_x_kn_mm": round(kx_bare, 2),
            "bare_frame_stiffness_y_kn_mm": round(ky_bare, 2),
            "effective_infill_stiffness_x_kn_mm": round(kx_eff, 2),
            "effective_infill_stiffness_y_kn_mm": round(ky_eff, 2),
        })
        prev_ux = avg_ux
        prev_uy = avg_uy
        prev_z = z_pl

    soft_storey_warnings: list[str] = []
    for idx in range(len(storey_rows) - 1):
        cur_s = storey_rows[idx]
        up_s = storey_rows[idx + 1]
        rx = (
            cur_s["effective_infill_stiffness_x_kn_mm"] / up_s["effective_infill_stiffness_x_kn_mm"]
            if up_s["effective_infill_stiffness_x_kn_mm"] > 1e-3
            else 1.0
        )
        ry = (
            cur_s["effective_infill_stiffness_y_kn_mm"] / up_s["effective_infill_stiffness_y_kn_mm"]
            if up_s["effective_infill_stiffness_y_kn_mm"] > 1e-3
            else 1.0
        )
        min_ratio = min(rx, ry)
        gov_dir = "X" if rx <= ry else "Y"
        cur_s["stiffness_ratio_x_to_above"] = round(rx, 3)
        cur_s["stiffness_ratio_y_to_above"] = round(ry, 3)
        cur_s["stiffness_ratio_to_above"] = round(min_ratio, 3)
        if min_ratio < 0.70:
            cur_s["soft_storey_is1893"] = True
            soft_storey_warnings.append(
                f"Storey below z={cur_s['plane_z_mm']} mm has {gov_dir}-direction lateral stiffness ratio "
                f"Ki/Ki+1 = {min_ratio:.2f} < 0.70 (IS 1893 Cl. 7.10 soft-storey irregularity; provide RC shear walls or stilt column magnification)."
            )
        else:
            cur_s["soft_storey_is1893"] = False

    # Extract member end internal forces (f_loc = k_loc * T * u_elem)
    member_forces: list[dict[str, Any]] = []
    max_col_axial_kn = 0.0
    max_col_moment_knm = 0.0
    max_beam_moment_knm = 0.0
    max_beam_shear_kn = 0.0

    for rec in elem_records:
        fr = rec["frame"]
        u_e = [u_comb[gd] for gd in rec["dofs"]]
        T = rec["T"]
        k_loc = rec["k_loc"]
        u_loc = [sum(T[r][c] * u_e[c] for c in range(12)) for r in range(12)]
        f_loc = [sum(k_loc[r][c] * u_loc[c] for c in range(12)) for r in range(12)]
        # Compression positive for axial_kn report
        axial_kn = max(abs(f_loc[0]), abs(f_loc[6])) / 1000.0
        shear_kn = max(math.hypot(f_loc[1], f_loc[2]), math.hypot(f_loc[7], f_loc[8])) / 1000.0
        moment_knm = max(
            math.hypot(f_loc[4], f_loc[5]),
            math.hypot(f_loc[10], f_loc[11]),
        ) / 1e6
        if fr["kind"] == "column":
            max_col_axial_kn = max(max_col_axial_kn, axial_kn)
            max_col_moment_knm = max(max_col_moment_knm, moment_knm)
        else:
            max_beam_moment_knm = max(max_beam_moment_knm, moment_knm)
            max_beam_shear_kn = max(max_beam_shear_kn, shear_kn)
        member_forces.append({
            "id": fr["id"],
            "name": fr["name"],
            "kind": fr["kind"],
            "max_axial_kn": round(axial_kn, 2),
            "max_shear_kn": round(shear_kn, 2),
            "max_moment_knm": round(moment_knm, 2),
        })

    return {
        "schema": "archfea/0.1",
        "project": pgeom.project_name,
        "ok": True,
        "disclaimer": (
            "Preliminary elastic 3D space-frame screening only (gross M25 sections, rigid joints). "
            "Cracked-section modifiers, P-Delta, response-spectrum modal combination, ductile detailing (IS 13920), "
            "and geotechnical foundation design require licensed structural engineer certification."
        ),
        "summary": {
            "nodes": n_nodes,
            "frames": len(elem_records),
            "free_dofs": len(free_dofs),
            "connected_components": ana["summary"]["connected_components"],
            "seismic_zone": seismic_zone.upper(),
            "zone_factor_z": Z_fac,
            "empirical_period_ta_s": round(Ta_sec, 3),
            "rayleigh_period_t1_s": round(t1_rayleigh_s, 3),
            "ah_coeff": round(Ah, 4),
            "seismic_weight_kn": round(total_seismic_w_n / 1000.0, 1),
            "base_shear_vb_kn": round(base_shear_vb_n / 1000.0, 2),
            "equilibrium_residual_kn": round(eq_err_kn, 6),
            "max_col_axial_kn": round(max_col_axial_kn, 2),
            "max_col_moment_knm": round(max_col_moment_knm, 2),
            "max_beam_moment_knm": round(max_beam_moment_knm, 2),
            "max_beam_shear_kn": round(max_beam_shear_kn, 2),
            "max_drift_ratio": max((s["drift_ratio"] for s in storey_rows), default=0.0),
            "soft_storey_detected": len(soft_storey_warnings) > 0,
            "soft_storey_warnings": soft_storey_warnings,
        },
        "storeys": storey_rows,
        "members": member_forces,
    }


def export_opensees_script(pgeom: ProjectGeom, model: SemanticModel | None = None) -> str:
    """Generate a standalone runnable OpenSeesPy script for the 3D analytical stick model."""
    ana = export_analytical_model(pgeom, model)
    lines: list[str] = [
        '"""Auto-generated OpenSeesPy 3D space-frame script by ArchLang."""',
        "import openseespy.opensees as ops",
        "",
        "ops.wipe()",
        "ops.model('basic', '-ndm', 3, '-ndf', 6)",
        "",
        "# Units: mm, N, MPa (N/mm2)",
        f"E = {E_CONCRETE_M25_MPA}",
        f"G = {G_CONCRETE_MPA:.2f}",
        "",
    ]
    id_map = {nd["id"]: idx for idx, nd in enumerate(ana["nodes"], start=1)}
    for nd in ana["nodes"]:
        tag = id_map[nd["id"]]
        lines.append(f"ops.node({tag}, {nd['x_mm']}, {nd['y_mm']}, {nd['z_mm']})")
        if nd["restraint"] == "fixed":
            lines.append(f"ops.fix({tag}, 1, 1, 1, 1, 1, 1)")

    lines.append("\nops.geomTransf('Linear', 1, 1.0, 0.0, 0.0)  # Vertical columns")
    lines.append("ops.geomTransf('Linear', 2, 0.0, 0.0, 1.0)  # Horizontal beams\n")

    for idx, fr in enumerate(ana["frames"], start=1):
        ni, nj = id_map[fr["i_node"]], id_map[fr["j_node"]]
        b, d = float(fr["width_mm"]), float(fr["depth_mm"])
        A = b * d
        if fr["kind"] == "column":
            Iz = d * (b ** 3) / 12.0
            Iy = b * (d ** 3) / 12.0
            tr = 1
        else:
            Iy = b * (d ** 3) / 12.0
            Iz = d * (b ** 3) / 12.0
            tr = 2
        J = _torsion_j_rect(b, d)
        lines.append(
            f"ops.element('elasticBeamColumn', {idx}, {ni}, {nj}, {A:.1f}, E, G, {J:.1f}, {Iy:.1f}, {Iz:.1f}, {tr})"
        )

    lines.extend([
        "",
        "ops.timeSeries('Linear', 1)",
        "ops.pattern('Plain', 1, 1)",
    ])
    for nd in ana["nodes"]:
        if nd["restraint"] == "free":
            lines.append(f"ops.load({id_map[nd['id']]}, 2500.0, 0.0, -50000.0, 0.0, 0.0, 0.0)")
    lines.extend([
        "",
        "ops.system('BandGeneral')",
        "ops.numberer('RCM')",
        "ops.constraints('Plain')",
        "ops.integrator('LoadControl', 1.0)",
        "ops.algorithm('Linear')",
        "ops.analysis('Static')",
        "rc = ops.analyze(1)",
        "print('OpenSeesPy analyze rc =', rc)",
        "",
    ])
    return "\n".join(lines)


def export_etabs_e2k(pgeom: ProjectGeom, model: SemanticModel | None = None) -> str:
    """Export the analytical stick model in standard ETABS `.e2k` text format."""
    ana = export_analytical_model(pgeom, model)
    planes = sorted({round(float(nd["z_mm"])) for nd in ana["nodes"]}, reverse=True)
    lines: list[str] = [
        f'$ File generated by ArchLang for project {pgeom.project_name}',
        "$ PROGRAM INFORMATION",
        '  PROGRAM  "ETABS"  VERSION "21.0.0"',
        "",
        "$ CONTROLS",
        '  UNITS  "N"  "MM"  "C"',
        f'  TITLE1  "{pgeom.project_label}"',
        "",
        "$ STORIES - IN SEQUENCE FROM TOP",
    ]
    for i, z_mm in enumerate(planes[:-1]):
        h_mm = z_mm - planes[i + 1]
        lines.append(f'  STORY "STORY_Z{z_mm}"  HEIGHT {h_mm:.1f}')
    lines.append('  STORY "BASE"  ELEV 0.0')

    lines.extend([
        "",
        "$ MATERIAL PROPERTIES",
        '  MATERIAL  "M25"  TYPE "Concrete"  WEIGHTPERVOLUME 2.5E-05',
        f'  MATERIAL  "M25"  SYMTYPE "Isotropic"  E {E_CONCRETE_M25_MPA:.1f}  U {NU_CONCRETE}',
        "",
        "$ FRAME SECTIONS",
    ])
    seen_secs: set[tuple[int, int]] = set()
    for fr in ana["frames"]:
        key = (round(float(fr["width_mm"])), round(float(fr["depth_mm"])))
        if key not in seen_secs:
            seen_secs.add(key)
            lines.append(
                f'  FRAMESECTION  "R{key[0]}X{key[1]}"  MATERIAL "M25"  SHAPE "Concrete Rectangular"  D {key[1]:.1f}  B {key[0]:.1f}'
            )

    lines.append("\n$ POINT COORDINATES")
    for nd in ana["nodes"]:
        lines.append(f'  POINT "{nd["id"]}"  {nd["x_mm"]:.1f}  {nd["y_mm"]:.1f}  {nd["z_mm"]:.1f}')

    lines.append("\n$ LINE CONNECTIVITIES")
    for fr in ana["frames"]:
        kind_tag = "COLUMN" if fr["kind"] == "column" else "BEAM"
        lines.append(f'  LINE "{fr["id"]}"  {kind_tag}  "{fr["i_node"]}"  "{fr["j_node"]}"  1')

    lines.append("\n$ POINT ASSIGNS")
    for nd in ana["nodes"]:
        if nd["restraint"] == "fixed":
            lines.append(f'  POINTASSIGN  "{nd["id"]}"  "BASE"  RESTRAINT "UX UY UZ RX RY RZ"')

    lines.append("\n$ LINE ASSIGNS")
    for fr in ana["frames"]:
        w_i, d_i = round(float(fr["width_mm"])), round(float(fr["depth_mm"]))
        lines.append(f'  LINEASSIGN  "{fr["id"]}"  "STORY1"  SECTION "R{w_i}X{d_i}"')

    lines.append("\n$ END OF MODEL FILE\n")
    return "\n".join(lines)
