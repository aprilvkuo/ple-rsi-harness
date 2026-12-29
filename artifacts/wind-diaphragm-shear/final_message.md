Confirmed both Round 2 defects against the input documents and disk files, fixed them, regenerated all deliverables, re-zipped `submission.zip`, and re-ran the self-audit with **0 errors**.

## Fixes applied

1. **Governing wind scenario table corrected**
   - `design_basis.md` now defines the governing scenario for each wall line as the scenario producing the largest absolute ASD roof-level wall-line load under EOR §6.4.
   - Updated governing scenarios:
     - `S → W05`
     - `E → W03`
     - `N1 → W01`
     - `W → W07`
     - `N2 → W01`
     - `E2 → W07`
   - Verified against the 12-scenario DIAPH-MT line loads; the six values match the independently recomputed governing line-load scenarios.

2. **Joist spacing versus deck span conflict documented**
   - Added conflict entry **#9** to `design_basis.md` resolving SJ-201 Note 1’s 5 ft joist spacing / 6 ft stated deck span inconsistency:
     - Default roof zones use the CDS-B36 tabulated 6 ft-span `G′` with no adjustment.
     - Z22 uses the 1.15 stiffness adjustment for its 4 ft deck span.
     - Smeared diaphragm axial rigidity uses the 5 ft joist spacing and 2.4 in² chord area, giving `EAy = 13,920 kip/ft` (`17,400 kip/ft` in Z22), per EOR §9.2.
   - Added the same resolution to `calculations.pdf` §§7 and 8 so the calculation package and design-basis narrative agree.

## Deliverable status

Regenerated package:

`/filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/output/submission.zip`

Contains exactly:

- `lateral_schedule.xlsx`
- `diaphragm_plan.dxf`
- `constraint_register.xlsx`
- `calculations.pdf`
- `design_basis.md`

Self-audit result: **0 errors**. All prior checks remain passing, including schedule completeness, register row/value checks, deck capacities, drift and pier-drift limits, chord allowables, convergence, cost cap, DXF layers/labels, PDF sections, design-basis tables/conflicts, and archive contents.