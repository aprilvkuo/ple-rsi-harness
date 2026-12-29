Confirmed defect against Nordeck B-36 Tables 5-1 and 5-3 and fixed it in the generated register:

- **`constraint_register.xlsx` row for Z5:** updated from 22 gage 36/7 SCREW-10 `ns=3` values to `ns=4` values — **Sn = 864 plf, G′ = 22.0 kip/in**.
- **`constraint_register.xlsx` row for Z4:** updated from 18 gage 36/7 SCREW-10 `ns=3` values to `ns=4` values — **Sn = 1,293 plf, G′ = 33.8 kip/in**.

Rebuilt the full submission and re-ran the self-audit. Verified the final ZIP at:

`/filesystem/final_batch4__structural_task7_roof_deck_design__blind/output/submission.zip`

It contains exactly:
- `deck_design.xlsx`
- `roof_deck_plan.dxf`
- `constraint_register.xlsx`
- `design_basis.md`

The design remains unchanged and consistent across files: 5 zones, 14 rectangles covering all 1,200 deck cells without overlap, 2 gages, 3 attachment patterns, register 113 rows with no stale `ns=3` values, and installed cost **$226,425.84**.