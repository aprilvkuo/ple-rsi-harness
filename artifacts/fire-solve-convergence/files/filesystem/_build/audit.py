#!/usr/bin/env python3
"""Self-audit: re-read the deliverable, recompute the key numbers from the input files, check coverage."""
import re, math, sys, docx

DOC = "/filesystem/CFDME-2025-041_transient_solve_disposition_revA.docx"
d = docx.Document(DOC)
text = "\n".join(p.text for p in d.paragraphs)
for t in d.tables:
    for r in t.rows:
        for c in r.cells:
            text += "\n" + c.text

def has(s, why):
    ok = s in text
    print(("OK   " if ok else "MISS ") + why + ("  <" + s[:60] + ">"))
    return ok

fails = 0
def chk(cond, why):
    global fails
    print(("OK   " if cond else "FAIL ") + why)
    if not cond:
        fails += 1

# ---- required identifiers / sections
for s in ["10/10/2025", "Marguerite Falk, PE", "AZ PE #42798", "Gordon Selby, PE", "AZ PE #48213",
          "CFD thermal analysis only. Fire-resistance rating certified separately by others",
          "Cover", "stamp", "Reviewer"]:
    chk(s.lower() in text.lower(), "contains: " + s)
for s in ["0.87 Hz", "1.15 s", "1.15 s", "0.05 %", "23.00 s", "0.0400 s", "maxCo", "0.9", "maxDeltaT", "0.01 s",
          "adjustTimeStep", "adjustableRunTime", "fireFoam", "11 214 862", "D*/dx", "7.52", "84 %",
          "atmBoundaryLayerInletVelocity", "8.0 m/s", "6.1 m", "0.03 m", "240"]:
    chk(s in text, "contains: " + s)

# ---- recompute the numbers from the raw inputs
lbl = open("/filesystem/Projects/CFDME-2025-041_Ocotillo_WUI/Case/logs/log.solve_20251009_attempt3.txt").read()
t3 = re.search(r"Wall clock\s*:\s*(\d+)h (\d+)m", lbl)
wall3 = int(t3.group(1)) * 3600 + int(t3.group(2)) * 60
chk(wall3 == 24060, f"attempt3 wall clock {wall3} s = 6 h 41 m")
chk("6 h 41 m" in text, "note states 6 h 41 m")

# fine-grid run: 40 s simulated / 5 h 45 m
fine_wall = 5 * 3600 + 45 * 60
rate = 40.0 / fine_wall
case_s = 23.0 / rate
chk(abs(case_s - 11902.5) < 1, f"23 s at fine rate = {case_s:.0f} s = {case_s/3600:.2f} h")
chk("3 h 19 m" in text, "note states 3 h 19 m")
chk("19 h 51 m" in text, "note states 19 h 51 m")
chk(abs(6 * case_s / 3600 - 19.8375) < 0.01, "matrix hours 19.84")
chk(abs(wall3 / case_s - 2.02) < 0.01, f"attempt3 / authorized case = {wall3/case_s:.2f}")
chk("2.02" in text, "note states 2.02x")

# frequency / period
f = 1.5 * 3.0 ** -0.5
T = 1 / f
chk(abs(f - 0.866) < 0.01, f"f = {f:.4f} Hz -> 0.87")
chk(abs(T - 1.1547) < 0.001, f"T = {T:.4f} s -> 1.15")
chk(abs((0.8696 - 0.87) / 0.87 * 100) < 0.06, "agreement 0.05 % (0.8696 vs 0.87)")

# D*
Q, rho, cp, Tinf, g = 30.1e6, 1.204, 1005, 293.15, 9.81
Ds = (Q / (rho * cp * Tinf * math.sqrt(g))) ** 0.4
chk(abs(Ds - 3.76) < 0.02, f"D* = {Ds:.3f} m -> 3.76")
chk(abs(Ds / 0.5 - 7.52) < 0.05, f"D*/dx = {Ds/0.5:.2f}")

# mesh count in the snappy log
sn = open("/filesystem/Projects/CFDME-2025-041_Ocotillo_WUI/Case/logs/log.snappyHexMesh_20251009.txt").read()
chk("11 214 862" in sn and "11 214 862" in lbl, "mesh 11 214 862 in both logs")
chk("11 214 862" in text, "note states 11 214 862")

# control dict delivered values
cd = open("/filesystem/Projects/CFDME-2025-041_Ocotillo_WUI/Case/system/controlDict").read()
for s in ["endTime         2000", "deltaT          0.01", "adjustTimeStep  no", "writeControl    timeStep",
          "writeInterval   100", "writePrecision  6"]:
    chk(s in cd, "delivered controlDict has: " + s)

# no placeholders
for bad in ["TBD", "TODO", "XXX", "placeholder", "None"]:
    chk(bad not in text, "no placeholder: " + bad)

# tables present
chk(len(d.tables) >= 7, f"tables: {len(d.tables)}")


# ---- clock arithmetic consistency (single clock: ~1150 iterations per 1.15 s probe pseudo-time)
chk("18.4 s" not in text, "no stale 18.4 s figure")
chk("62.5 iterations" not in text, "no stale 62.5 iterations figure")
chk("65 iterations" not in text, "no stale 65 iterations figure")
chk("12 samples" not in text, "no stale 12 samples figure")
chk("1150" in text, "note cites the log's ~1150 iterations per 1.15 s")
chk(abs(800 / 1150 - 0.6957) < 0.01, "800 iterations = 0.70 of a period at 1150/cycle")
chk(abs(800 / 1150 * 1.15 - 0.80) < 0.001, "800 iterations = 0.80 s of probe pseudo-time")
chk(abs(1150 / 50) == 23, "50-iteration probe spacing = 23 samples per period")
chk("23 samples" in text and "0.80 s" in text and "70 %" in text, "note states 0.80 s, 70 % of a period, 23 samples")

print("\nFAILS:", fails)
sys.exit(1 if fails else 0)
