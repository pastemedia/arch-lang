# ArchLang Real-World Pilot & Sign-Off Checklist

Use this checklist when piloting ArchLang with a **licensed architect**, **structural engineer**, and **contractor** before moving any project toward construction or tender.

## 1. Architectural & Bylaw Review
- [ ] Run `arch rules <project>.arch --pack rules/india_nbc2016_manipur.archrule`
- [ ] Confirm **every** `MANUAL_REVIEW` item (`MAN-SEIS-01`, `MAN-BYLAW-01`) with a licensed professional
- [ ] Verify plot setbacks, FAR/FSI, ground coverage, parking, fire egress, and ventilation against current **official** NBC 2016 and local municipal bylaws
- [ ] Verify stair riser/tread/headroom dimensions (confirm zero `W3301` warnings or obtain approved exception)

## 2. Structural & Seismic Safety (Zone V)
- [ ] Confirm column/beam placements are treated as **conceptual geometry only** — NOT approved structural sizing
- [ ] Obtain certified structural design, foundation design, and ductile detailing (`IS 1893 Part 1`, `IS 13920`)

## 3. Interoperability Check
- [ ] Run `python scripts/validate_exports.py`
- [ ] Open exported `.ifc` in **Bonsai (BlenderBIM)** or **FreeCAD** and inspect `IFCSPACE`, `IFCSLAB`, `IFCCOLUMN`, `IFCBEAM`, `IFCROOF`, `IFCSTAIR`, and `Qto_WallBaseQuantities`
- [ ] Validate `.glb` with the official **Khronos `glTF-Validator`**
- [ ] Print exported `*_plan.pdf` at `100%` scale and verify the **`100 mm calibration bar`** measures exactly `100 mm` with a ruler

## 4. BOQ & Local Rate Verification
- [ ] Run `arch quantities <project>.arch --csv boq.csv` and `arch scenarios <project>.arch`
- [ ] Replace conceptual rates in `libraries/india_cpwd_rates.json` with current local supplier/contractor quotes
- [ ] Resolve every `UNKNOWN` rate (`W5002`) before tender

## 5. AI Benchmark Verification (§9)
- [ ] Run `python benchmarks/ai_benchmark.py`
- [ ] Re-measure token counts using your production frozen LLM tokenizer (replacing the regex proxy) and verify first-pass parse/semantic validity on held-out briefs
