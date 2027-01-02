"""ISO-10303-21 IFC4 STEP physical file exporter with stable deterministic GUIDs (Spec §7.1, §14)."""

from __future__ import annotations

import math
import uuid

from .geom2d import ProjectGeom

# Official buildingSMART 64-character base64 alphabet for 22-char IFC GlobalId
_IFC_B64 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"


def uuid_to_ifc_guid(uid_str: str) -> str:
    """Convert a stable UUIDv5 into a deterministic 22-character IFC compressed GlobalId."""
    u = uuid.UUID(uid_str).int
    # First 2 characters encode top 8 bits (2 bits + 6 bits), remaining 20 encode 120 bits
    chars: list[str] = []
    # Split 128-bit integer into [top 2 bits] + 21 groups of 6 bits = 22 chars
    for shift in range(126, -1, -6):
        if shift == 126:
            chars.append(_IFC_B64[(u >> 126) & 0x3])
        else:
            chars.append(_IFC_B64[(u >> shift) & 0x3F])
    return "".join(chars)


class _StepBuilder:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.next_id = 1

    def add(self, expr: str) -> int:
        eid = self.next_id
        self.next_id += 1
        self.lines.append(f"#{eid}={expr};")
        return eid


def _esc(s: str) -> str:
    return s.replace("'", "''")


def export_project_ifc(
    pgeom: ProjectGeom,
    *,
    model: Any | None = None,
    schema: str = "IFC4",
) -> str:
    """Export ProjectGeom (and optional SemanticModel MEP/foundation entities) to ISO-10303-21 IFC4 / IFC4X3_ADD2."""
    sb = _StepBuilder()
    schema_tag = schema.upper() if schema.upper() in ("IFC4", "IFC4X3_ADD2") else "IFC4"
    model_levels: dict[str, Any] = {}
    if model is not None and hasattr(model, "by_uid"):
        for ent in model.by_uid.values():
            if ent.kind == "level":
                model_levels[ent.name] = ent

    # Shared geometric context
    origin = sb.add("IFCCARTESIANPOINT((0.,0.,0.))")
    dir_z = sb.add("IFCDIRECTION((0.,0.,1.))")
    dir_x = sb.add("IFCDIRECTION((1.,0.,0.))")
    wcs = sb.add(f"IFCAXIS2PLACEMENT3D(#{origin},#{dir_z},#{dir_x})")

    len_unit = sb.add("IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.)")
    area_unit = sb.add("IFCSIUNIT(*,.AREAUNIT.,$,.SQUARE_METRE.)")
    vol_unit = sb.add("IFCSIUNIT(*,.VOLUMEUNIT.,$,.CUBIC_METRE.)")
    ang_unit = sb.add("IFCSIUNIT(*,.PLANEANGLEUNIT.,$,.RADIAN.)")
    units = sb.add(f"IFCUNITASSIGNMENT((#{len_unit},#{area_unit},#{vol_unit},#{ang_unit}))")

    ctx = sb.add(
        f"IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-05,#{wcs},$)"
    )
    body_subctx = sb.add(
        f"IFCGEOMETRICREPRESENTATIONSUBCONTEXT('Body','Model',*,*,*,*,#{ctx},$,.MODEL_VIEW.,$)"
    )

    # Spatial hierarchy: Project -> Site -> Building -> Storeys
    proj_guid = uuid_to_ifc_guid(pgeom.project_uid)
    proj_id = sb.add(
        f"IFCPROJECT('{proj_guid}',$,'{_esc(pgeom.project_label)}',$,$,$,$,(#{ctx}),#{units})"
    )

    site_place = sb.add(f"IFCLOCALPLACEMENT($,#{wcs})")
    site_guid = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(pgeom.project_uid), "site")))
    site_id = sb.add(
        f"IFCSITE('{site_guid}',$,'Site',$,$,#{site_place},$,$,.ELEMENT.,$,$,$,$,$)"
    )
    sb.add(
        f"IFCRELAGGREGATES('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(pgeom.project_uid), 'rel_site')))}',$,$,$,#{proj_id},(#{site_id}))"
    )

    bldg_place = sb.add(f"IFCLOCALPLACEMENT(#{site_place},#{wcs})")
    bldg_guid = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(pgeom.project_uid), "building")))
    bldg_id = sb.add(
        f"IFCBUILDING('{bldg_guid}',$,'{_esc(pgeom.project_label)}',$,$,#{bldg_place},$,$,.ELEMENT.,$,$,$)"
    )
    sb.add(
        f"IFCRELAGGREGATES('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(pgeom.project_uid), 'rel_bldg')))}',$,$,$,#{site_id},(#{bldg_id}))"
    )

    storey_ids: list[int] = []
    for lvl in pgeom.levels:
        lp_pt = sb.add(f"IFCCARTESIANPOINT((0.,0.,{lvl.elevation_mm:.3f}))")
        lp_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{lp_pt},#{dir_z},#{dir_x})")
        storey_place = sb.add(f"IFCLOCALPLACEMENT(#{bldg_place},#{lp_ax})")
        st_guid = uuid_to_ifc_guid(lvl.uid)
        storey_id = sb.add(
            f"IFCBUILDINGSTOREY('{st_guid}',$,'{_esc(lvl.label)}',$,$,#{storey_place},$,$,.ELEMENT.,{lvl.elevation_mm:.3f})"
        )
        storey_ids.append(storey_id)

        contained: list[int] = []
        space_ids: list[int] = []

        # Rooms -> IFCSPACE (preserve arbitrary polygon profiles)
        for r in lvl.rooms:
            coords = list(r.polygon.exterior.coords)
            if len(coords) >= 4 and coords[0] == coords[-1]:
                coords = coords[:-1]
            rp_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{wcs})")
            pt_ids = [sb.add(f"IFCCARTESIANPOINT(({x:.3f},{y:.3f}))") for x, y in coords]
            pt_ids.append(pt_ids[0])  # closed polyline
            pline = sb.add(f"IFCPOLYLINE(({','.join(f'#{i}' for i in pt_ids)}))")
            prof = sb.add(f"IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,#{pline})")
            solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{prof},#{wcs},#{dir_z},{lvl.height_mm:.3f})")
            srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{solid}))")
            prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{srep}))")
            sp_id = sb.add(
                f"IFCSPACE('{uuid_to_ifc_guid(r.uid)}',$,'{_esc(r.name)}','{_esc(r.label)}',$,#{rp_place},#{prep},$,.ELEMENT.,.INTERNAL.,0.)"
            )
            space_ids.append(sp_id)

        if space_ids:
            refs = ",".join(f"#{i}" for i in space_ids)
            rel_sp = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(lvl.uid), "spaces")))
            sb.add(f"IFCRELAGGREGATES('{rel_sp}',$,$,$,#{storey_id},({refs}))")

        # Slabs -> IFCSLAB
        for s in lvl.slabs:
            coords = list(s.polygon.exterior.coords)
            if len(coords) >= 4 and coords[0] == coords[-1]:
                coords = coords[:-1]
            sl_pt = sb.add(f"IFCCARTESIANPOINT((0.,0.,{-s.thickness_mm:.3f}))")
            sl_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{sl_pt},#{dir_z},#{dir_x})")
            sl_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{sl_ax})")
            pt_ids = [sb.add(f"IFCCARTESIANPOINT(({x:.3f},{y:.3f}))") for x, y in coords]
            pt_ids.append(pt_ids[0])
            pline = sb.add(f"IFCPOLYLINE(({','.join(f'#{i}' for i in pt_ids)}))")
            void_plines: list[int] = []
            for ring in s.polygon.interiors:
                rc = list(ring.coords)
                if len(rc) >= 4 and rc[0] == rc[-1]:
                    rc = rc[:-1]
                if len(rc) >= 3:
                    v_pts = [sb.add(f"IFCCARTESIANPOINT(({vx:.3f},{vy:.3f}))") for vx, vy in rc]
                    v_pts.append(v_pts[0])
                    void_plines.append(sb.add(f"IFCPOLYLINE(({','.join(f'#{i}' for i in v_pts)}))"))
            if void_plines:
                vrefs = ",".join(f"#{i}" for i in void_plines)
                prof = sb.add(f"IFCARBITRARYPROFILEDEFWITHVOIDS(.AREA.,$,#{pline},({vrefs}))")
            else:
                prof = sb.add(f"IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,#{pline})")
            solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{prof},#{wcs},#{dir_z},{s.thickness_mm:.3f})")
            srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{solid}))")
            prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{srep}))")
            s_id = sb.add(
                f"IFCSLAB('{uuid_to_ifc_guid(s.uid)}',$,'{_esc(s.name)}',$,$,#{sl_place},#{prep},$,.FLOOR.)"
            )
            sp_lb = sb.add("IFCPROPERTYSINGLEVALUE('LoadBearing',$,IFCBOOLEAN(.T.),$)")
            sp_th = sb.add(f"IFCPROPERTYSINGLEVALUE('Thickness',$,IFCLENGTHMEASURE({s.thickness_mm:.3f}),$)")
            s_pset = sb.add(
                f"IFCPROPERTYSET('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(s.uid), 'pset_slab')))}',$,'Pset_SlabCommon',$,(#{sp_lb},#{sp_th}))"
            )
            sb.add(
                f"IFCRELDEFINESBYPROPERTIES('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(s.uid), 'rel_pset_slab')))}',$,$,$,(#{s_id}),#{s_pset})"
            )
            contained.append(s_id)

        # Columns -> IFCCOLUMN
        for c in lvl.columns:
            cx = c.origin_mm[0] + c.size_mm[0] / 2.0
            cy = c.origin_mm[1] + c.size_mm[1] / 2.0
            c_pt = sb.add(f"IFCCARTESIANPOINT(({cx:.3f},{cy:.3f},0.))")
            c_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{c_pt},#{dir_z},#{dir_x})")
            c_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{c_ax})")
            c_prof = sb.add(
                f"IFCRECTANGLEPROFILEDEF(.AREA.,$,$,{c.size_mm[0]:.3f},{c.size_mm[1]:.3f})"
            )
            c_solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{c_prof},#{wcs},#{dir_z},{c.height_mm:.3f})")
            c_srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{c_solid}))")
            c_prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{c_srep}))")
            c_id = sb.add(
                f"IFCCOLUMN('{uuid_to_ifc_guid(c.uid)}',$,'{_esc(c.name)}',$,$,#{c_place},#{c_prep},$,.COLUMN.)"
            )
            contained.append(c_id)

        # Beams -> IFCBEAM
        for b in lvl.beams:
            bdx = b.end_mm[0] - b.start_mm[0]
            bdy = b.end_mm[1] - b.start_mm[1]
            blen = math.hypot(bdx, bdy)
            if blen <= 1e-6:
                continue
            bux, buy = bdx / blen, bdy / blen
            b_pt = sb.add(f"IFCCARTESIANPOINT(({b.start_mm[0]:.3f},{b.start_mm[1]:.3f},{b.elevation_mm:.3f}))")
            b_dir = sb.add(f"IFCDIRECTION(({bux:.6f},{buy:.6f},0.))")
            b_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{b_pt},#{dir_z},#{b_dir})")
            b_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{b_ax})")
            bp_pt = sb.add(f"IFCCARTESIANPOINT(({blen / 2.0:.3f},0.))")
            bp_ax = sb.add(f"IFCAXIS2PLACEMENT2D(#{bp_pt},$)")
            b_prof = sb.add(f"IFCRECTANGLEPROFILEDEF(.AREA.,$,#{bp_ax},{blen:.3f},{b.width_mm:.3f})")
            b_solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{b_prof},#{wcs},#{dir_z},{b.depth_mm:.3f})")
            b_srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{b_solid}))")
            b_prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{b_srep}))")
            b_id = sb.add(
                f"IFCBEAM('{uuid_to_ifc_guid(b.uid)}',$,'{_esc(b.name)}',$,$,#{b_place},#{b_prep},$,.BEAM.)"
            )
            contained.append(b_id)

        # Roofs -> IFCROOF
        for rf in lvl.roofs:
            coords = list(rf.polygon.exterior.coords)
            if len(coords) >= 4 and coords[0] == coords[-1]:
                coords = coords[:-1]
            rf_pt = sb.add(f"IFCCARTESIANPOINT((0.,0.,{rf.elevation_mm:.3f}))")
            rf_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{rf_pt},#{dir_z},#{dir_x})")
            rf_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{rf_ax})")
            pt_ids = [sb.add(f"IFCCARTESIANPOINT(({x:.3f},{y:.3f}))") for x, y in coords]
            pt_ids.append(pt_ids[0])
            pline = sb.add(f"IFCPOLYLINE(({','.join(f'#{i}' for i in pt_ids)}))")
            prof = sb.add(f"IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,#{pline})")
            solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{prof},#{wcs},#{dir_z},{rf.thickness_mm:.3f})")
            srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{solid}))")
            prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{srep}))")
            rf_type = {
                "flat": ".FLAT_ROOF.",
                "gable": ".GABLE_ROOF.",
                "hip": ".HIP_ROOF.",
                "shed": ".SHED_ROOF.",
            }.get(rf.roof_type, ".FLAT_ROOF.")
            rf_id = sb.add(
                f"IFCROOF('{uuid_to_ifc_guid(rf.uid)}',$,'{_esc(rf.name)}',$,$,#{rf_place},#{prep},$,{rf_type})"
            )
            contained.append(rf_id)

        # Stairs -> IFCSTAIR
        for st in lvl.stairs:
            rad = math.radians(st.rotation_deg)
            st_dir = sb.add(f"IFCDIRECTION(({math.cos(rad):.6f},{math.sin(rad):.6f},0.))")
            st_pt = sb.add(f"IFCCARTESIANPOINT(({st.origin_mm[0] + st.run_mm / 2.0:.3f},{st.origin_mm[1] + st.width_mm / 2.0:.3f},0.))")
            st_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{st_pt},#{dir_z},#{st_dir})")
            st_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{st_ax})")
            st_prof = sb.add(f"IFCRECTANGLEPROFILEDEF(.AREA.,$,$,{st.run_mm:.3f},{st.width_mm:.3f})")
            st_solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{st_prof},#{wcs},#{dir_z},{st.rise_mm:.3f})")
            st_srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{st_solid}))")
            st_prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{st_srep}))")
            st_id = sb.add(
                f"IFCSTAIR('{uuid_to_ifc_guid(st.uid)}',$,'{_esc(st.name)}',$,$,#{st_place},#{st_prep},$,.STRAIGHT_RUN_STAIR.)"
            )
            contained.append(st_id)

        # Walls -> IFCWALLSTANDARDCASE + hosted openings/doors/windows + Qto_WallBaseQuantities + IFCMATERIAL
        for w in lvl.walls:
            dx = w.end_mm[0] - w.start_mm[0]
            dy = w.end_mm[1] - w.start_mm[1]
            ux, uy = dx / w.length_mm, dy / w.length_mm
            w_pt = sb.add(f"IFCCARTESIANPOINT(({w.start_mm[0]:.3f},{w.start_mm[1]:.3f},0.))")
            w_dir = sb.add(f"IFCDIRECTION(({ux:.6f},{uy:.6f},0.))")
            w_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{w_pt},#{dir_z},#{w_dir})")
            w_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{w_ax})")

            # Honor wall alignment (left/right/center) in local Y offset
            if w.alignment == "left":
                y_off = w.thickness_mm / 2.0
            elif w.alignment == "right":
                y_off = -w.thickness_mm / 2.0
            else:
                y_off = 0.0

            prof_pt = sb.add(f"IFCCARTESIANPOINT(({w.length_mm / 2.0:.3f},{y_off:.3f}))")
            prof_ax = sb.add(f"IFCAXIS2PLACEMENT2D(#{prof_pt},$)")
            prof = sb.add(
                f"IFCRECTANGLEPROFILEDEF(.AREA.,$,#{prof_ax},{w.length_mm:.3f},{w.thickness_mm:.3f})"
            )
            solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{prof},#{wcs},#{dir_z},{w.height_mm:.3f})")
            srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{solid}))")
            prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{srep}))")
            w_id = sb.add(
                f"IFCWALLSTANDARDCASE('{uuid_to_ifc_guid(w.uid)}',$,'{_esc(w.name)}',$,$,#{w_place},#{prep},$,.STANDARD.)"
            )
            contained.append(w_id)

            # Attach Qto_WallBaseQuantities (GrossVolume / NetVolume / Length / Height / Width)
            gross_m3 = (w.length_mm / 1000.0) * (w.height_mm / 1000.0) * (w.thickness_mm / 1000.0)
            op_m3 = sum((o.width_mm / 1000.0) * (o.height_mm / 1000.0) * (w.thickness_mm / 1000.0) for o in w.openings)
            net_m3 = max(0.0, gross_m3 - op_m3)
            q_len = sb.add(f"IFCQUANTITYLENGTH('Length',$,$,{w.length_mm:.3f},$)")
            q_ht = sb.add(f"IFCQUANTITYLENGTH('Height',$,$,{w.height_mm:.3f},$)")
            q_wid = sb.add(f"IFCQUANTITYLENGTH('Width',$,$,{w.thickness_mm:.3f},$)")
            q_gv = sb.add(f"IFCQUANTITYVOLUME('GrossVolume',$,$,{gross_m3:.6f},$)")
            q_nv = sb.add(f"IFCQUANTITYVOLUME('NetVolume',$,$,{net_m3:.6f},$)")
            qto = sb.add(
                f"IFCELEMENTQUANTITY('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(w.uid), 'qto')))}',$,'Qto_WallBaseQuantities',$,'ArchLang',(#{q_len},#{q_ht},#{q_wid},#{q_gv},#{q_nv}))"
            )
            sb.add(
                f"IFCRELDEFINESBYPROPERTIES('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(w.uid), 'rel_qto')))}',$,$,$,(#{w_id}),#{qto})"
            )
            wp_ref = sb.add(f"IFCPROPERTYSINGLEVALUE('Reference',$,IFCLABEL('{_esc(w.name)}'),$)")
            wp_lb = sb.add("IFCPROPERTYSINGLEVALUE('LoadBearing',$,IFCBOOLEAN(.T.),$)")
            wp_pset = sb.add(
                f"IFCPROPERTYSET('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(w.uid), 'pset_wall')))}',$,'Pset_WallCommon',$,(#{wp_ref},#{wp_lb}))"
            )
            sb.add(
                f"IFCRELDEFINESBYPROPERTIES('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(w.uid), 'rel_pset_wall')))}',$,$,$,(#{w_id}),#{wp_pset})"
            )
            if w.material:
                mat_id = sb.add(f"IFCMATERIAL('{_esc(w.material)}',$,$)")
                sb.add(
                    f"IFCRELASSOCIATESMATERIAL('{uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(w.uid), 'rel_mat')))}',$,$,$,(#{w_id}),#{mat_id})"
                )

            for o in w.openings:
                op_pt = sb.add(
                    f"IFCCARTESIANPOINT(({o.offset_mm + o.width_mm / 2.0:.3f},{y_off:.3f},{o.sill_mm:.3f}))"
                )
                op_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{op_pt},#{dir_z},#{dir_x})")
                op_place = sb.add(f"IFCLOCALPLACEMENT(#{w_place},#{op_ax})")
                op_prof = sb.add(
                    f"IFCRECTANGLEPROFILEDEF(.AREA.,$,$,{o.width_mm:.3f},{w.thickness_mm + 20.0:.3f})"
                )
                op_solid = sb.add(
                    f"IFCEXTRUDEDAREASOLID(#{op_prof},#{wcs},#{dir_z},{o.height_mm:.3f})"
                )
                op_srep = sb.add(
                    f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{op_solid}))"
                )
                op_prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{op_srep}))")
                op_guid = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(o.uid), "opening")))
                op_id = sb.add(
                    f"IFCOPENINGELEMENT('{op_guid}',$,'{_esc(o.name)}_opening',$,$,#{op_place},#{op_prep},$,.OPENING.)"
                )
                void_guid = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(o.uid), "voids")))
                sb.add(f"IFCRELVOIDSELEMENT('{void_guid}',$,$,$,#{w_id},#{op_id})")

                fill_place = sb.add(f"IFCLOCALPLACEMENT(#{op_place},#{wcs})")
                if o.kind == "door":
                    fill_id = sb.add(
                        f"IFCDOOR('{uuid_to_ifc_guid(o.uid)}',$,'{_esc(o.name)}',$,$,#{fill_place},$,$,{o.height_mm:.3f},{o.width_mm:.3f},.DOOR.,$,$)"
                    )
                else:
                    fill_id = sb.add(
                        f"IFCWINDOW('{uuid_to_ifc_guid(o.uid)}',$,'{_esc(o.name)}',$,$,#{fill_place},$,$,{o.height_mm:.3f},{o.width_mm:.3f},.WINDOW.,$,$)"
                    )
                fill_rel_guid = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(o.uid), "fills")))
                sb.add(f"IFCRELFILLSELEMENT('{fill_rel_guid}',$,$,$,#{op_id},#{fill_id})")
                contained.append(fill_id)

        # Furniture -> IFCFURNISHINGELEMENT (with rotation_deg support)
        for f in lvl.furniture:
            fx = f.origin_mm[0] + f.size_mm[0] / 2.0
            fy = f.origin_mm[1] + f.size_mm[1] / 2.0
            rad = math.radians(f.rotation_deg)
            f_dir = sb.add(f"IFCDIRECTION(({math.cos(rad):.6f},{math.sin(rad):.6f},0.))")
            f_pt = sb.add(f"IFCCARTESIANPOINT(({fx:.3f},{fy:.3f},0.))")
            f_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{f_pt},#{dir_z},#{f_dir})")
            f_place = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{f_ax})")
            f_prof = sb.add(
                f"IFCRECTANGLEPROFILEDEF(.AREA.,$,$,{f.size_mm[0]:.3f},{f.size_mm[1]:.3f})"
            )
            f_solid = sb.add(f"IFCEXTRUDEDAREASOLID(#{f_prof},#{wcs},#{dir_z},{f.height_mm:.3f})")
            f_srep = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{f_solid}))")
            f_prep = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{f_srep}))")
            f_id = sb.add(
                f"IFCFURNISHINGELEMENT('{uuid_to_ifc_guid(f.uid)}',$,'{_esc(f.name)}','{_esc(f.asset)}',$,#{f_place},#{f_prep},$)"
            )
            contained.append(f_id)

        # Optional Foundation & MEP Distribution Elements when SemanticModel is supplied
        mlvl = model_levels.get(lvl.name)
        if mlvl is not None:
            for ch in getattr(mlvl, "children", ()):
                props = getattr(ch, "properties", {})
                if ch.kind == "footing":
                    orig_p = props.get("origin")
                    sz_p = props.get("size")
                    dp_p = props.get("depth")
                    el_p = props.get("elevation")
                    if isinstance(orig_p, tuple) and isinstance(sz_p, tuple) and hasattr(dp_p, "to_mm"):
                        fw, fd = sz_p[0].to_mm(), sz_p[1].to_mm()
                        fdep = dp_p.to_mm()
                        ftop = el_p.to_mm() if hasattr(el_p, "to_mm") else -1500.0
                        fcx = orig_p[0].to_mm() + fw * 0.5
                        fcy = orig_p[1].to_mm() + fd * 0.5
                        ft_pt = sb.add(f"IFCCARTESIANPOINT(({fcx:.3f},{fcy:.3f},{ftop - fdep:.3f}))")
                        ft_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{ft_pt},#{dir_z},#{dir_x})")
                        ft_pl = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{ft_ax})")
                        ft_pr = sb.add(f"IFCRECTANGLEPROFILEDEF(.AREA.,$,$,{fw:.3f},{fd:.3f})")
                        ft_so = sb.add(f"IFCEXTRUDEDAREASOLID(#{ft_pr},#{wcs},#{dir_z},{fdep:.3f})")
                        ft_sr = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{ft_so}))")
                        ft_pd = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{ft_sr}))")
                        ft_id = sb.add(
                            f"IFCFOOTING('{uuid_to_ifc_guid(ch.uid)}',$,'{_esc(ch.name)}',$,$,#{ft_pl},#{ft_pd},$,.PAD_FOOTING.)"
                        )
                        contained.append(ft_id)

                elif ch.kind == "plumbing_run":
                    s_p = props.get("start")
                    e_p = props.get("end")
                    d_p = props.get("diameter")
                    el_p = props.get("elevation")
                    if isinstance(s_p, tuple) and isinstance(e_p, tuple):
                        sx, sy = s_p[0].to_mm(), s_p[1].to_mm()
                        ex, ey = e_p[0].to_mm(), e_p[1].to_mm()
                        plen = math.hypot(ex - sx, ey - sy)
                        if plen > 1.0:
                            rad = (d_p.to_mm() * 0.5) if hasattr(d_p, "to_mm") else 37.5
                            pz = el_p.to_mm() if hasattr(el_p, "to_mm") else 0.0
                            pux, puy = (ex - sx) / plen, (ey - sy) / plen
                            # Extrude circle along horizontal pipe axis
                            p_pt = sb.add(f"IFCCARTESIANPOINT(({sx:.3f},{sy:.3f},{pz:.3f}))")
                            p_axis = sb.add(f"IFCDIRECTION(({pux:.6f},{puy:.6f},0.))")
                            p_ref = sb.add(f"IFCDIRECTION(({-puy:.6f},{pux:.6f},0.))")
                            p_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{p_pt},#{p_axis},#{p_ref})")
                            p_pl = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{p_ax})")
                            p_pr = sb.add(f"IFCCIRCLEPROFILEDEF(.AREA.,$,$,{rad:.3f})")
                            p_so = sb.add(f"IFCEXTRUDEDAREASOLID(#{p_pr},#{wcs},#{dir_z},{plen:.3f})")
                            p_sr = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{p_so}))")
                            p_pd = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{p_sr}))")
                            p_id = sb.add(
                                f"IFCPIPESEGMENT('{uuid_to_ifc_guid(ch.uid)}',$,'{_esc(ch.name)}',$,$,#{p_pl},#{p_pd},$,.RIGIDSEGMENT.)"
                            )
                            contained.append(p_id)

                elif ch.kind == "water_tank":
                    orig_p = props.get("origin")
                    if isinstance(orig_p, tuple):
                        tx, ty = orig_p[0].to_mm(), orig_p[1].to_mm()
                        el_p = props.get("elevation")
                        tz = el_p.to_mm() if hasattr(el_p, "to_mm") else 0.0
                        t_pt = sb.add(f"IFCCARTESIANPOINT(({tx:.3f},{ty:.3f},{tz:.3f}))")
                        t_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{t_pt},#{dir_z},#{dir_x})")
                        t_pl = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{t_ax})")
                        t_pr = sb.add("IFCRECTANGLEPROFILEDEF(.AREA.,$,$,1200.000,1200.000)")
                        t_so = sb.add(f"IFCEXTRUDEDAREASOLID(#{t_pr},#{wcs},#{dir_z},1200.000)")
                        t_sr = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{t_so}))")
                        t_pd = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{t_sr}))")
                        t_id = sb.add(
                            f"IFCFLOWSTORAGEDEVICE('{uuid_to_ifc_guid(ch.uid)}',$,'{_esc(ch.name)}',$,$,#{t_pl},#{t_pd},$)"
                        )
                        contained.append(t_id)

                elif ch.kind == "elec_panel":
                    orig_p = props.get("origin")
                    if isinstance(orig_p, tuple):
                        px, py = orig_p[0].to_mm(), orig_p[1].to_mm()
                        e_pt = sb.add(f"IFCCARTESIANPOINT(({px:.3f},{py:.3f},1200.000))")
                        e_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{e_pt},#{dir_z},#{dir_x})")
                        e_pl = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{e_ax})")
                        e_pr = sb.add("IFCRECTANGLEPROFILEDEF(.AREA.,$,$,600.000,200.000)")
                        e_so = sb.add(f"IFCEXTRUDEDAREASOLID(#{e_pr},#{wcs},#{dir_z},800.000)")
                        e_sr = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{e_so}))")
                        e_pd = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{e_sr}))")
                        e_id = sb.add(
                            f"IFCELECTRICDISTRIBUTIONBOARD('{uuid_to_ifc_guid(ch.uid)}',$,'{_esc(ch.name)}',$,$,#{e_pl},#{e_pd},$,.DISTRIBUTIONBOARD.)"
                        )
                        contained.append(e_id)

                elif ch.kind == "fire_device":
                    orig_p = props.get("origin")
                    if isinstance(orig_p, tuple):
                        fx, fy = orig_p[0].to_mm(), orig_p[1].to_mm()
                        fd_pt = sb.add(f"IFCCARTESIANPOINT(({fx:.3f},{fy:.3f},1500.000))")
                        fd_ax = sb.add(f"IFCAXIS2PLACEMENT3D(#{fd_pt},#{dir_z},#{dir_x})")
                        fd_pl = sb.add(f"IFCLOCALPLACEMENT(#{storey_place},#{fd_ax})")
                        fd_pr = sb.add("IFCCIRCLEPROFILEDEF(.AREA.,$,$,120.000)")
                        fd_so = sb.add(f"IFCEXTRUDEDAREASOLID(#{fd_pr},#{wcs},#{dir_z},250.000)")
                        fd_sr = sb.add(f"IFCSHAPEREPRESENTATION(#{body_subctx},'Body','SweptSolid',(#{fd_so}))")
                        fd_pd = sb.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,(#{fd_sr}))")
                        fd_id = sb.add(
                            f"IFCALARM('{uuid_to_ifc_guid(ch.uid)}',$,'{_esc(ch.name)}',$,$,#{fd_pl},#{fd_pd},$,.USERDEFINED.)"
                        )
                        contained.append(fd_id)

        if contained:
            crefs = ",".join(f"#{i}" for i in contained)
            c_guid = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(lvl.uid), "contained")))
            sb.add(f"IFCRELCONTAINEDINSPATIALSTRUCTURE('{c_guid}',$,$,$,({crefs}),#{storey_id})")

    if storey_ids:
        srefs = ",".join(f"#{i}" for i in storey_ids)
        rel_st = uuid_to_ifc_guid(str(uuid.uuid5(uuid.UUID(pgeom.project_uid), "storeys")))
        sb.add(f"IFCRELAGGREGATES('{rel_st}',$,$,$,#{bldg_id},({srefs}))")

    from . import __version__

    header = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('ViewDefinition [CoordinationView_V2.0]'),'2;1');",
        f"FILE_NAME('{_esc(pgeom.project_name)}.ifc','2027-01-01T00:00:00',('ArchLang'),('Omega AI-native visual computing'),'ArchLang v{__version__}','ArchLang {schema_tag} Exporter','');",
        f"FILE_SCHEMA(('{schema_tag}'));",
        "ENDSEC;",
        "DATA;",
    ]
    footer = ["ENDSEC;", "END-ISO-10303-21;"]
    return "\n".join(header + sb.lines + footer) + "\n"

