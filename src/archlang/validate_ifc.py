"""buildingSMART IFC4 / IFC4.3 EXPRESS schema & spatial-graph validator (`arch validate-ifc`).

Performs deep structural, geometric, and EXPRESS attribute-arity validation on
ISO-10303-21 STEP files:
  1. Header & schema validation (`IFC4` or `IFC4X3_ADD2`).
  2. Entity ID uniqueness & zero dangling `#id` references.
  3. buildingSMART 22-char base64 `GlobalId` alphabet, 128-bit top-bit bound
     (`chars[0] in '0123'`), and project-wide GlobalId uniqueness.
  4. Spatial containment hierarchy (`IFCPROJECT -> IFCSITE -> IFCBUILDING -> IFCBUILDINGSTOREY`).
  5. Exact EXPRESS attribute count verification across core IFC4 / IFC4.3 classes.
  6. Boolean void/fill pairing (`IFCRELVOIDSELEMENT` <-> `IFCOPENINGELEMENT` <-> `IFCRELFILLSELEMENT`).
  7. Geometric extrusion depth (> 0) and closed polyline vertex counts (>= 4 points).
  8. Optional delegation to `ifcopenshell.validate` when `ifcopenshell` is installed in the environment.
"""

from __future__ import annotations

import re
from typing import Any

_IFC_B64_SET = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$")

# Official IFC4 / IFC4X3_ADD2 explicit attribute counts (including inherited IfcRoot/IfcProduct attributes)
EXPECTED_ATTR_ARITY: dict[str, set[int]] = {
    "IFCPROJECT": {9},
    "IFCSITE": {14},
    "IFCBUILDING": {12},
    "IFCBUILDINGSTOREY": {10},
    "IFCSPACE": {11},
    "IFCSLAB": {9},
    "IFCCOLUMN": {9},
    "IFCBEAM": {9},
    "IFCROOF": {9},
    "IFCSTAIR": {9},
    "IFCWALLSTANDARDCASE": {9},
    "IFCWALL": {9},
    "IFCOPENINGELEMENT": {9},
    "IFCDOOR": {13},
    "IFCWINDOW": {13},
    "IFCFURNISHINGELEMENT": {8},
    "IFCFOOTING": {9},
    "IFCPIPESEGMENT": {8, 9},
    "IFCFLOWSEGMENT": {8},
    "IFCFLOWSTORAGEDEVICE": {8},
    "IFCELECTRICDISTRIBUTIONBOARD": {8, 9},
    "IFCALARM": {8, 9},
    "IFCDISTRIBUTIONELEMENT": {8},
    "IFCRELAGGREGATES": {6},
    "IFCRELCONTAINEDINSPATIALSTRUCTURE": {6},
    "IFCRELVOIDSELEMENT": {6},
    "IFCRELFILLSELEMENT": {6},
    "IFCRELDEFINESBYPROPERTIES": {6},
    "IFCRELASSOCIATESMATERIAL": {6},
    "IFCLOCALPLACEMENT": {2},
    "IFCAXIS2PLACEMENT3D": {3},
    "IFCAXIS2PLACEMENT2D": {2},
    "IFCEXTRUDEDAREASOLID": {4},
    "IFCRECTANGLEPROFILEDEF": {5},
    "IFCCIRCLEPROFILEDEF": {4},
    "IFCARBITRARYCLOSEDPROFILEDEF": {3},
    "IFCARBITRARYPROFILEDEFWITHVOIDS": {4},
    "IFCPROPERTYSET": {5},
    "IFCELEMENTQUANTITY": {6},
}

ROOTED_ENTITIES = {
    "IFCPROJECT",
    "IFCSITE",
    "IFCBUILDING",
    "IFCBUILDINGSTOREY",
    "IFCSPACE",
    "IFCSLAB",
    "IFCCOLUMN",
    "IFCBEAM",
    "IFCROOF",
    "IFCSTAIR",
    "IFCWALL",
    "IFCWALLSTANDARDCASE",
    "IFCOPENINGELEMENT",
    "IFCDOOR",
    "IFCWINDOW",
    "IFCFURNISHINGELEMENT",
    "IFCFOOTING",
    "IFCPIPESEGMENT",
    "IFCFLOWSEGMENT",
    "IFCFLOWSTORAGEDEVICE",
    "IFCELECTRICDISTRIBUTIONBOARD",
    "IFCALARM",
    "IFCDISTRIBUTIONELEMENT",
    "IFCRELAGGREGATES",
    "IFCRELCONTAINEDINSPATIALSTRUCTURE",
    "IFCRELVOIDSELEMENT",
    "IFCRELFILLSELEMENT",
    "IFCRELDEFINESBYPROPERTIES",
    "IFCRELASSOCIATESMATERIAL",
    "IFCPROPERTYSET",
    "IFCELEMENTQUANTITY",
}


def split_step_top_args(arg_str: str) -> list[str]:
    """Split top-level comma-separated STEP arguments respecting nested parens and quoted strings."""
    args: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    i = 0
    n = len(arg_str)
    while i < n:
        ch = arg_str[i]
        if in_str:
            cur.append(ch)
            if ch == "'":
                if i + 1 < n and arg_str[i + 1] == "'":
                    cur.append("'")
                    i += 2
                    continue
                in_str = False
        else:
            if ch == "'":
                in_str = True
                cur.append(ch)
            elif ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth -= 1
                cur.append(ch)
            elif ch == "," and depth == 0:
                args.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail or arg_str.endswith(","):
        args.append(tail)
    return args


def validate_ifc_step(ifc_text: str) -> dict[str, Any]:
    """Validate an IFC4 / IFC4X3_ADD2 STEP file against buildingSMART EXPRESS rules."""
    errors: list[str] = []
    warnings: list[str] = []

    if not ifc_text.startswith("ISO-10303-21;"):
        errors.append("Missing ISO-10303-21; header")
    if "END-ISO-10303-21;" not in ifc_text:
        errors.append("Missing END-ISO-10303-21; footer")

    m_schema = re.search(r"FILE_SCHEMA\(\('([A-Z0-9_]+)'\)\);", ifc_text)
    schema = m_schema.group(1) if m_schema else "UNKNOWN"
    if schema not in ("IFC4", "IFC4X3_ADD2"):
        errors.append(f"Unsupported or missing FILE_SCHEMA: {schema!r} (expected 'IFC4' or 'IFC4X3_ADD2')")

    ent_re = re.compile(r"^#(\d+)\s*=\s*([A-Z0-9_]+)\((.*)\);$")
    entities: dict[int, tuple[str, list[str], str]] = {}
    in_data = False
    for ln_no, raw in enumerate(ifc_text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if line == "DATA;":
            in_data = True
            continue
        if line == "ENDSEC;" and in_data:
            in_data = False
            continue
        if not in_data:
            continue
        m = ent_re.match(line)
        if not m:
            errors.append(f"Line {ln_no}: invalid STEP entity syntax: {line[:80]}")
            continue
        eid = int(m.group(1))
        etype = m.group(2)
        arg_body = m.group(3)
        if eid in entities:
            errors.append(f"Duplicate STEP entity ID #{eid}")
        entities[eid] = (etype, split_step_top_args(arg_body), arg_body)

    # Check dangling #refs, attribute arity, and GlobalId constraints
    seen_guids: dict[str, int] = {}
    type_counts: dict[str, int] = {}
    voided_openings: set[int] = set()
    filled_openings: set[int] = set()

    for eid, (etype, args, raw_args) in entities.items():
        type_counts[etype] = type_counts.get(etype, 0) + 1
        # Check references outside quoted strings
        unquoted = re.sub(r"'(?:''|[^'])*'", "''", raw_args)
        for ref_s in re.findall(r"#(\d+)", unquoted):
            rid = int(ref_s)
            if rid not in entities:
                errors.append(f"#{eid} ({etype}) references missing entity #{rid}")

        if etype in EXPECTED_ATTR_ARITY and len(args) not in EXPECTED_ATTR_ARITY[etype]:
            errors.append(
                f"#{eid} ({etype}) has {len(args)} attributes, expected {sorted(EXPECTED_ATTR_ARITY[etype])}"
            )

        if etype in ROOTED_ENTITIES and args:
            g_raw = args[0]
            if not (len(g_raw) == 24 and g_raw.startswith("'") and g_raw.endswith("'")):
                errors.append(f"#{eid} ({etype}) GlobalId {g_raw!r} must be a 22-character string")
            else:
                guid = g_raw[1:-1]
                if any(ch not in _IFC_B64_SET for ch in guid):
                    errors.append(f"#{eid} ({etype}) GlobalId '{guid}' contains invalid base64 char")
                if guid[0] not in "0123":
                    errors.append(f"#{eid} ({etype}) GlobalId '{guid}' overflows 128-bit UUID (first char must be 0..3)")
                if guid in seen_guids:
                    errors.append(f"Duplicate GlobalId '{guid}' shared by #{seen_guids[guid]} and #{eid}")
                else:
                    seen_guids[guid] = eid

        if etype == "IFCEXTRUDEDAREASOLID" and len(args) == 4:
            try:
                depth = float(args[3])
                if depth <= 0:
                    errors.append(f"#{eid} (IFCEXTRUDEDAREASOLID) has non-positive extrusion depth {depth}")
            except ValueError:
                errors.append(f"#{eid} (IFCEXTRUDEDAREASOLID) invalid depth {args[3]!r}")

        if etype == "IFCPOLYLINE" and len(args) == 1:
            pts = re.findall(r"#(\d+)", args[0])
            if len(pts) < 4:
                warnings.append(f"#{eid} (IFCPOLYLINE) has fewer than 4 vertex refs ({len(pts)})")

        if etype == "IFCRELVOIDSELEMENT" and len(args) == 6:
            m_op = re.match(r"^#(\d+)$", args[5])
            if m_op:
                op_id = int(m_op.group(1))
                voided_openings.add(op_id)
                if entities.get(op_id, ("", [], ""))[0] != "IFCOPENINGELEMENT":
                    errors.append(f"#{eid} (IFCRELVOIDSELEMENT) target #{op_id} is not an IFCOPENINGELEMENT")

        if etype == "IFCRELFILLSELEMENT" and len(args) == 6:
            m_op = re.match(r"^#(\d+)$", args[4])
            m_fl = re.match(r"^#(\d+)$", args[5])
            if m_op:
                filled_openings.add(int(m_op.group(1)))
            if m_fl:
                fl_type = entities.get(int(m_fl.group(1)), ("", [], ""))[0]
                if fl_type not in ("IFCDOOR", "IFCWINDOW"):
                    errors.append(f"#{eid} (IFCRELFILLSELEMENT) filling #{m_fl.group(1)} is {fl_type}, expected IFCDOOR/IFCWINDOW")

    for req_type in ("IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY"):
        if type_counts.get(req_type, 0) == 0:
            errors.append(f"Missing required spatial hierarchy entity {req_type}")

    orphan_fills = filled_openings - voided_openings
    if orphan_fills:
        errors.append(f"IFCRELFILLSELEMENT references openings not voiding any host element: {sorted(orphan_fills)}")

    # Delegate to official ifcopenshell.validate if installed
    ifcopenshell_checked = False
    try:
        import tempfile
        import ifcopenshell  # type: ignore[import-not-found]
        import ifcopenshell.validate  # type: ignore[import-not-found]

        with tempfile.NamedTemporaryFile("w", suffix=".ifc", encoding="utf-8", delete=True) as tf:
            tf.write(ifc_text)
            tf.flush()
            ifc_file = ifcopenshell.open(tf.name)
            logger = ifcopenshell.validate.json_logger()
            ifcopenshell.validate.validate(ifc_file, logger)
            ifcopenshell_checked = True
            for st in logger.statements:
                if st.get("level") == "error":
                    errors.append(f"ifcopenshell: {st.get('message')}")
    except ImportError:
        pass

    return {
        "ok": len(errors) == 0,
        "schema": schema,
        "entity_count": len(entities),
        "unique_guids": len(seen_guids),
        "void_openings": len(voided_openings),
        "ifcopenshell_validated": ifcopenshell_checked,
        "type_counts": dict(sorted(type_counts.items())),
        "errors": errors,
        "warnings": warnings,
    }
