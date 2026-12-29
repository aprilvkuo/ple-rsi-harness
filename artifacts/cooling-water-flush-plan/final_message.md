Confirmed all three Round 2 defects against the input documents and current deliverables, fixed them, regenerated the full package, and re-ran the build and verification scripts.

**Fixes applied**
1. **Portable holding tank MOP scope** — Added explicit cl.3.10(f) scope treatment to `MOP.md`: the portable holding tank needed to move each cascaded displacement between tie-in locations is Contractor-provided within the lump-sum mobilisation, excluded from the priced comparison, carries no price line, and is used for every cascade transfer. Also referenced it in the cascade design-basis and execution sections.

2. **Turnover strainer removal and register conflict** — 
   - Added eight `STRAINER_REMOVAL` activities to `schedule.csv`, one per circuit, immediately following each circuit’s `FINAL_FILL`/turnover recirculation; all complete by **841.7003 h**, before TM-3 and TM-4.
   - Updated all `FINAL_FILL` protection fields in `flush_plan.csv` to state the strainer is fitted during fill/turnover recirculation and **removed at turnover/TM-4**.
   - Updated `MOP.md` to state strainer baskets are cleaned at every drain including after chemical cleaning, then removed at turnover/TM-4 and recorded under CX-03 item 11.
   - Corrected register row `R125` to remove the conflicting “remove after CHEM_CLEAN” wording; it now agrees with `R223` that removal occurs at TM-4 before turnover.

3. **ST-601 temperature limit** — Corrected `MOP.md` from `150 psig/150 F` to **`150 psig/140 F`**, matching M-602.

**Updated verified deliverable**
- Path: `/filesystem/final_batch4__mechanical_task5_pcw_flush_mop__blind/output/submission.zip`
- Contains exactly: `flush_plan.csv`, `chemistry_plan.csv`, `acceptance_matrix.csv`, `schedule.csv`, `resources.json`, `constraint_register.csv`, `MOP.md`
- Schedule: 65 activities; max finish **841.7003 h**
- Cost: **$55,783.08** (27 crew shifts, 20 skid unit-days)
- Water: **607,259.4 gal** total; softened top-ups remain staged at 4,700 / 4,030 / 4,530 gal across days 33–35, each below the 5,225 gal/day SF-1 capacity
- Sewer: **496,283.9 gal** against the 500,000 gal cap (margin 0.00743); haul **26,466.3 gal**
- Zip integrity, fatal-placeholder audit, cross-file consistency, and end-to-end cost/resource checks all pass.