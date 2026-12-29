Confirmed the QA defect against the U–Tv series solution and corrected the memo in place.

**Defect confirmed and fixed (time factor T₉₀)**

- The memo's earlier `T90 = log10(2.25) = 0.352` was wrong: the series solution gives U = 66 % at Tv = 0.352, and **U = 90 % at Tv = 0.848**.
- Table 2 (Finding 4.4) now states `T90 = 0.848` (series solution U(Tv) = 1 − Σ 2/M²·e^(−M²·Tv), M = (2m+1)π/2, giving U = 90.0 % at Tv = 0.848), and `t90 = 0.848 × 81 / 0.042 = 1635 days = 4.5 yr` (cv = 0.040: 1717 days = 4.7 yr).
- Secondary-compression line corrected to the right anchor: from t90 (4.5 yr) to 5 yr ≈ **0.1 in**; 4.5 yr to 10 yr ≈ 0.7 in (was 0.9 in from a 1.9-yr t90).
- Finding 4.4 heading now carries "(t90 ≈ 4.5 yr)"; §5 now says 90 % consolidation is reached about **4.5 years** after loading, with roughly four to four-and-a-half years of primary consolidation remaining (was "about two years").
- Unchanged and re-verified: Tv = 0.102 at 196 days and U ≈ 36 % (correct), Sc = 5.42 in (5.12 in with the 50-psf margin), predicted total 6.0–6.3 in, monitoring 0.61 in at MP-7 and differential 0.30 in, 78 days remaining at the current rate, all 12 monitoring points, loads/sizes, Sheet 4 blank finding, and the S-201 Rev.4 footing conflict.
- Stale figures (`0.352`, `679 days`, `1.9 yr`, "two years") are gone from the rendered document; self-audit re-run: **0 failures of 57 checks** (including U(0.848) = 0.9000 and t90 = 1635 d).

Deliverable: `/filesystem/Thelbridge_Verification_Memo_Item051_BlockC.docx` — 9 pages, all five template sections, 5 tables, signature block (Rahul Nimkar, Geotechnical Reviewer, 07/17/2026), To Adrian Vance, Copy Rachel Marlbeck; disposition NOT VERIFIED, item Open, with the actions-before-closure and producers (Calloway Braddock / G. Nash PE; Rowan Bay Survey Crew 3 / D. Halloran PLS) as before.