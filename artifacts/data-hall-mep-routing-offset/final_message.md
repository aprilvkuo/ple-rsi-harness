All deliverables are in place at `output/solution.py`, `output/model.ifc`, `output/reconciliation.json`.

**Summary of delivered state**

- `output/solution.py` — self-contained IFC4 generator (ifcopenshell 0.8.4 + numpy), deterministic, ~0.9 s.
- `output/model.ifc` — 10,543 entities, schema-validated with `express_rules=True` (0 errors).
- `output/reconciliation.json` — 21 note entries, 3 documented conflicts, services and counts.

**Round-2 fixes applied**
1. In-row CRAH "03" units moved east to x = 17,900 mm in all four rows (measured from A-101 green CRAH squares at ≈17.83 m and M-101 boxes ≈17.90 m, x-scale 101.3 mm/px, wall px 503; perimeter CRAH calibration bias ≈ +120 mm). Rack bays re-flowed (A SP 600→1800, B 2‑600 1200→2800, C 600→1800, D 600→1000) so rows now end at 21,800 mm (matching the drawn ≈21.6 m row end), rack counts unchanged at 26/21/20/27.
2. Reconciliation note added recording the A-101/M-101 measurement.

**Verification re-run after the change**
- 0 hard clashes; 94 racks, 16 CRAH, 4 PDU, 16 columns, 104 sprinklers.
- tray/bus/pipe each a single connected network; 100 % of racks within range; CHW plan distance 0 to all 16 CRAHs; CHW clear of the 1800 mm PDU zone; min clear below sprinkler deflector 3019 mm.
- Panel clearance held: tray top −55, CHW top −55 → 20.0 mm below the −35 panel.
- Determinism confirmed (only the FILE_NAME timestamp differs).
- Tray↔busway separation is 271 mm at riser/entry crossings (geometric max of the 565 mm plenum: 565−20−127−147) — documented in `reconciliation.json` conflicts; parallel row runs are 554 mm apart in plan.