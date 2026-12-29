Verified all three reported defects against the source documents and outputs, fixed them in the generation sources, regenerated all deliverables, and rebuilt the submission archive.

### Confirmed fixes
1. **FHWA GEC 13 area replacement ratio citation**
   - Corrected `constraint_register.xlsx` row `R047` to cite **FHWA GEC 13 Vol. 1 §4.2.1 Design Considerations**, where the 0.33 minimum replacement ratio for rammed aggregate piers is stated.
   - Also aligned related rows `R048` and `R049` to §4.2.1 for consistency.

2. **CR-P6 spread-only narrative inconsistency**
   - Updated `design_basis.md` to state that CR-P6’s compliant shallow Stratum I spread alternative is feasible but requires very large footings and is much more expensive than rammed aggregate piers.
   - Confirmed the $271,504 CR-P6 spread-only cost is consistent across `design_basis.md`, `foundation_feasibility_matrix.md`, and `work/summary.json`.
   - Clarified that only CR-P1 and CR-P2 use the deepened Stratum II spread alternative.

3. **UFC 3-301-01 reinforcement clause**
   - Corrected the narrative citation in `design_basis.md` from nonexistent `§1808.8.7` to the actual **UFC 3-301-01 §1808.8.2.1** for the 0.0015 thick-footing minimum reinforcement value.

### Verification
- Re-ran the full `build_submission.py` generation and `make_register.py`.
- Re-ran the end-to-end audit: **0 errors**.
- Rebuilt `/filesystem/dc_structural__foundation_strategy__blind/output/submission.zip` with exactly six root-level files.
- Confirmed all six archived files match the on-disk deliverables byte-for-byte.
- Final programme unchanged: improved spread at **CR-P1, CR-P2, CR-P4, CR-P6**; spread at **CR-P3, CR-P5**; 2 rigs; campus total **$467,770.52** including $80,000 mobilisation.