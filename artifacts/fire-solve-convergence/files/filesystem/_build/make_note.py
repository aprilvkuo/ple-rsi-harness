#!/usr/bin/env python3
"""Build CFDME-2025-041 transient-solve disposition note (rev A) at the required path."""
import docx
from docx import Document
from docx.shared import Pt, Inches, RGBColor, Emu
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
import copy

OUT = "/filesystem/CFDME-2025-041_transient_solve_disposition_revA.docx"

NAVY = RGBColor(0x0F, 0x17, 0x2A)
BLUE = RGBColor(0x02, 0x84, 0xC7)
GREY = RGBColor(0x33, 0x41, 0x55)
AMBER = RGBColor(0xC2, 0x41, 0x0C)

doc = Document()

# ---------- page + base style ----------
sec = doc.sections[0]
sec.page_width = Inches(8.5)
sec.page_height = Inches(11)
sec.left_margin = Inches(0.9)
sec.right_margin = Inches(0.9)
sec.top_margin = Inches(0.75)
sec.bottom_margin = Inches(0.75)

st = doc.styles["Normal"]
st.font.name = "Segoe UI"
st.font.size = Pt(10)
st.element.rPr.rFonts.set(qn("w:eastAsia"), "Segoe UI")
st.paragraph_format.space_after = Pt(4)
st.paragraph_format.line_spacing = 1.07


def shade(cell, hexfill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hexfill)
    tcPr.append(shd)


def cell_margins(cell, top=50, bottom=50, left=90, right=90):
    tcPr = cell._tc.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for k, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        e = OxmlElement(f"w:{k}")
        e.set(qn("w:w"), str(v))
        e.set(qn("w:type"), "dxa")
        mar.append(e)
    tcPr.append(mar)


def set_repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    h = OxmlElement("w:tblHeader")
    trPr.append(h)


def run_font(run, size=None, bold=None, italic=None, color=None, name="Segoe UI"):
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.append(rf)
    rf.set(qn("w:ascii"), name)
    rf.set(qn("w:hAnsi"), name)
    rf.set(qn("w:cs"), name)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if italic is not None:
        run.font.italic = italic
    if color is not None:
        run.font.color.rgb = color


def para(text="", size=10, bold=False, italic=False, color=GREY, align=None,
         space_before=0, space_after=4, keep_next=False):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.space_before = Pt(space_before)
    pf.space_after = Pt(space_after)
    pf.keep_with_next = keep_next
    if align == "center":
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    elif align == "right":
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    if text:
        r = p.add_run(text)
        run_font(r, size=size, bold=bold, italic=italic, color=color)
    return p


def rich(parts, size=10, align=None, space_before=0, space_after=4, keep_next=False):
    """parts: list of (text, bold) tuples."""
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.keep_with_next = keep_next
    if align == "center":
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for t, b in parts:
        r = p.add_run(t)
        run_font(r, size=size, bold=b, color=GREY if not b else NAVY)
    return p


def heading(num, text, level=1):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12 if level == 1 else 8)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(f"{num}  {text}" if num else text)
    run_font(r, size=11.5 if level == 1 else 10.5, bold=True,
             color=NAVY if level == 1 else BLUE)
    return p


def bullet(text, bold_lead=None, size=10):
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(2)
    if bold_lead:
        r = p.add_run(bold_lead)
        run_font(r, size=size, bold=True, color=NAVY)
    r = p.add_run(text)
    run_font(r, size=size, color=GREY)
    return p


def table(header, rows, widths, header_fill="0F172A", zebra=True, fsize=8.5,
          bold_first_col=False, align_center_cols=None):
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    hdr = t.rows[0]
    set_repeat_header(hdr)
    for i, h in enumerate(header):
        c = hdr.cells[i]
        c.width = Inches(widths[i])
        shade(c, header_fill)
        cell_margins(c)
        p = c.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(h)
        run_font(r, size=fsize, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
    for ri, row in enumerate(rows):
        _tr = t.add_row()._tr
        trPr = _tr.get_or_add_trPr()
        cs = OxmlElement("w:cantSplit")
        trPr.append(cs)
        cells = [c for c in t.rows[-1].cells]
        for i, v in enumerate(row):
            c = cells[i]
            c.width = Inches(widths[i])
            cell_margins(c)
            if zebra and ri % 2 == 1:
                shade(c, "F1F5F9")
            p = c.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            if align_center_cols and i in align_center_cols:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(str(v))
            run_font(r, size=fsize, bold=(bold_first_col and i == 0), color=GREY)
    fix_widths(t, widths)
    # spacer
    sp = doc.add_paragraph()
    sp.paragraph_format.space_after = Pt(1)
    sp.paragraph_format.space_before = Pt(0)
    for r_ in sp.runs:
        r_.font.size = Pt(4)
    return t


def callout(text, fill="F8FAFC", color=BLUE, text_color=GREY, bold=False, size=10):
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.12)
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(6)
    pPr = p._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    pPr.append(shd)
    bdr = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), "18")
    left.set(qn("w:space"), "6")
    left.set(qn("w:color"), "%02X%02X%02X" % (color[0], color[1], color[2]))
    bdr.append(left)
    pPr.append(bdr)
    r = p.add_run(text)
    run_font(r, size=size, bold=bold, color=text_color)
    return p


def fix_widths(t, widths):
    """Set tblGrid + every tcW consistently (LibreOffice/Word)."""
    tbl = t._tbl
    grid = tbl.find(qn("w:tblGrid"))
    if grid is not None:
        for gc, w in zip(grid.findall(qn("w:gridCol")), widths):
            gc.set(qn("w:w"), str(int(w * 1440)))
    for row in t.rows:
        for c, w in zip(row.cells, widths):
            c.width = Inches(w)


def hrule():
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(2)
    pPr = p._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    b = OxmlElement("w:bottom")
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), "6")
    b.set(qn("w:space"), "1")
    b.set(qn("w:color"), "808080")
    bdr.append(b)
    pPr.append(bdr)


# ---------- letterhead ----------
lh = doc.add_table(rows=1, cols=2)
lh.autofit = False
lh.alignment = WD_TABLE_ALIGNMENT.CENTER
c0, c1 = lh.rows[0].cells
c0.width = Inches(4.6)
c1.width = Inches(2.1)
for c, fill in ((c0, "0F172A"), (c1, "0F172A")):
    shade(c, fill)
    cell_margins(c, 80, 80, 120, 120)
p = c0.paragraphs[0]
p.paragraph_format.space_after = Pt(0)
r = p.add_run("THE CFD ME")
run_font(r, size=13, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
r = p.add_run("   |   The CFD Mechanical Engineer, LLC   |   Tucson, Arizona")
run_font(r, size=8.5, color=RGBColor(0xCB, 0xD5, 0xE1))
p = c0.add_paragraph()
p.paragraph_format.space_after = Pt(0)
r = p.add_run("4820 E River Rd, Suite 220, Tucson, AZ 85718   |   +1 (520) 555-0142   |   thecfdme.com")
run_font(r, size=7.5, color=RGBColor(0x94, 0xA3, 0xB8))
p = c1.paragraphs[0]
p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
p.paragraph_format.space_after = Pt(0)
r = p.add_run("CFDME-2025-041")
run_font(r, size=10, bold=True, color=RGBColor(0x38, 0xBD, 0xF8))
p = c1.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
p.paragraph_format.space_after = Pt(0)
r = p.add_run("rev A  |  10/10/2025")
run_font(r, size=8.5, bold=True, color=RGBColor(0x38, 0xBD, 0xF8))

para("TECHNICAL NOTE — SIGNED DISPOSITION", size=17, bold=True, color=NAVY,
     space_before=10, space_after=1)
para("CFDME-2025-041 Ocotillo WUI Wildfire, Phase 1 — Third steady-solve attempt "
     "(attempt 3) and authorization of the transient production run",
     size=11.5, bold=True, italic=True, color=BLUE, space_after=6)

# ---------- memo header block ----------
hdr_rows = [
    ("To", "Project file — CFDME-2025-041; Gordon Selby, PE (Owner & Principal Engineer); "
           "Mulshi Simulation Labs (S. Bhatia, A. Deshmukh)"),
    ("Project", "CFDME-2025-041 — Ocotillo WUI Wildfire, Phase 1 (client: Ocotillo Additive Structures); "
                "SOW CFDME-2025-041-SOW-01 signed 10/08/2025, §3.1 wildfire matrix"),
    ("Governing basis", "CFDME Modeling Standards — Fire & Buoyant Flows rev 4 (§3, §4, §6); "
                        "CFDME QA Verification Standard — Mesh & Resolution rev 3 (§2–§6); "
                        "CFDME Units and Conversions SOP rev 2; CFDME Validation Procedure rev 2; "
                        "firm runtime projection basis (M. Falk e-mail 10/09/2025)"),
    ("Subject", "Disposition on the third steady-solve attempt (borrego/41304, log 10/09/2025); "
                "authorized time-control block for the transient run; cost projection"),
    ("Date", "10/10/2025"),
    ("Status", "Signed disposition — disposition of record for the transient production run"),
]
ht = doc.add_table(rows=0, cols=2)
ht.autofit = False
for k, v in hdr_rows:
    row = ht.add_row().cells
    row[0].width = Inches(1.45)
    row[1].width = Inches(5.25)
    cell_margins(row[0], 40, 40, 80, 80)
    cell_margins(row[1], 40, 40, 80, 80)
    shade(row[0], "E2E8F0")
    p = row[0].paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(k)
    run_font(r, size=8.5, bold=True, color=NAVY)
    p = row[1].paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(v)
    run_font(r, size=8.5, color=GREY)
fix_widths(ht, [1.45, 5.25])
fix_widths(lh, [4.60, 2.10])
hrule()

# ---------- 1. Disposition ----------
heading("1.", "Disposition")
para("The third steady-solve attempt on CFDME-2025-041 (borrego job 41304, 64 cores, 64 subdomains, "
     "11 214 862 cells, 09–10 October 2025) is accepted as a diagnostic only. It is NOT accepted as a "
     "steady solution to the desert-fire case, because no steady solution exists for this problem to "
     "which any residual-tolerance schedule could converge. The apparent residual plateau is the "
     "puffing of the buoyant plume being sampled by a steady RANS loop running on a pseudo-time clock.")
para("A transient fireFoam LES run on the same production mesh is authorized on the time-control block "
     "of Section 4 below. The delivered steady setup is not conformant with Modeling Standard rev 4, and "
     "the non-conforming items are listed in Section 3. Work on a fourth steady attempt is stopped.")
rich([("Signature of record:  ", True),
      ("Marguerite Falk, PE — Technical Director & Reviewing Engineer, AZ PE #42798 — date 10/10/2025 "
       "(stamp block, Section 8).", False)], size=9.5)

# ---------- 2. Residual plateau ----------
heading("2.", "What the residual plateau is: frequency, period, and agreement")
para("The plume's puffing frequency is a physical property fixed by the fire diameter alone, per the "
     "Cetegen–Ahmed relation adopted as normative in Modeling Standard rev 4 §4: f = 1.5 · D^(−1/2), "
     "with D = 3.0 m (the LES sub-domain segment, scoping memo §5). That gives f = 1.5 × 3.0^(−1/2) = "
     "0.87 Hz and a puffing period of 1/0.87 Hz = 1.15 s. rev 4 §4 is explicit that no time-invariant "
     "flow field exists that a residual-tolerance schedule can converge to, and that every LES run at "
     "this diameter shall display monitor oscillation at this frequency.")
table(
    ["Quantity", "This plume should show (rev 4 §4, D = 3.0 m)", "Attempt 3 showed", "Agreement"],
    [
        ["Puffing frequency", "0.87 Hz", "0.87 Hz (log: period 1.15 s from residual autocorrelation at "
         "~1150 outer iterations per 1.15 s of pseudo-time; probe 0 T and Uz oscillate at the same period)",
         "0.05 % (0.8696 Hz against 0.87 Hz)"],
        ["Puffing period", "1.15 s (1/0.87 Hz)", "1.15 s — the log's autocorrelation of the last 200 "
         "residual samples at ~1150 outer iterations per 1.15 s of pseudo-time; probe 0 T and Uz oscillate "
         "at the same period", "0.05 % (1.15 s against 1.1494 s = 1/0.87 Hz)"],
        ["Probe 0 T, peak-to-peak", "— (signature only)", "~40 K (probe 0: 1157.4 K at iteration 600 to "
         "1247.3 K at iteration 650)", "—"],
        ["Probe 0 Uz, peak-to-peak", "— (signature only)", "~2.4 m/s (probe 0: 4.49 m/s at iteration 600 to "
         "6.24 m/s at iteration 750)", "—"],
    ],
    widths=[1.30, 1.80, 2.60, 1.40], fsize=8.5)
para("Agreement. The period the run showed (1.15 s) and the period the plume should show (1.15 s) agree "
     "to 0.05 %; expressed as a frequency, 0.8696 Hz against 0.87 Hz is also 0.05 %, and the two are the "
     "same value at the two-decimal reporting precision. In plain terms the run's 1.15 s cycle and the "
     "0.87 Hz the standard predicts are the same number: the run matches the predicted puffing to two "
     "decimal places. The plateau bands the operator reported "
     "(Ux initial residual 3 × 10⁻⁴ to 8 × 10⁻⁴, p 2 × 10⁻⁵ to 3 × 10⁻⁵ after iteration 400) are the same "
     "cycle: an undamped physical oscillation, not a numerical limit cycle and not convergence stalling. "
     "Loosening residual controls (Ux to 1 × 10⁻³, p to 1 × 10⁻⁴) or retuning under-relaxation cannot "
     "remove it. The plateau is the puffing cycle, at the frequency the standard predicts.")
callout("Conclusion: the residual plateau IS the puffing frequency. Attempt 3 is a physically correct "
        "answer produced by a solver that cannot hold a stationary field steady. One clock, the "
        "operator's own: autocorrelation of the last 200 residual samples at ~1150 outer iterations, "
        "equivalent to 1.15 s of the internal pseudo-time the probe function object reports — i.e. the "
        "puffing cycle is ~1150 iterations per 1.15 s of that probe pseudo-time (about 1.0 ms of "
        "pseudo-time per iteration; the log's clock reading, not the 10 ms that deltaT = 0.01 s alone "
        "implies). The loop ran adjustTimeStep no with deltaT = 0.01 s and wrote 800 iterations as "
        "“time = 800”. On that clock 800 iterations = 0.80 s of pseudo-time, only 70 % of one 1.15 s "
        "cycle — short of the 0.87 Hz signal it was tracing and far short of the ≥20-period, 23.00 s "
        "window rev 4 §4 requires. The probes, written every 50 iterations = 0.05 s of that pseudo-clock, "
        "give 1150 ÷ 50 = 23 samples per 1.15 s cycle, just under the 25 rev 4 §4 requires.", bold=True, size=9.5)

# ---------- 3. Non-conformance ----------
heading("3.", "Does a steady solution exist, and how the delivered setup stands")
para("No. Per Modeling Standard rev 4 §4, a buoyant fire plume necks, sheds and re-forms at a finite, "
     "deterministic frequency; no time-invariant flow field exists for a steady solver to converge to. A "
     "steady RANS (rhoSimpleFoam, k-ε) solve cannot resolve the plume dynamics at all, and the attempt 3 "
     "log confirms it: the SIMPLE loop ran 800 iterations on a pseudo-time counter and ended on the "
     "puffing cycle. The delivered case was built from the Dry Wash Aerospace high-altitude "
     "external-aerodynamics case (CFDME-2024-018) rather than from first principles, and the following "
     "items do not conform:")
table(
    ["#", "Delivered item", "Requirement", "Finding"],
    [
        ["N1", "Solver: rhoSimpleFoam, steady, compressible, non-reacting (case setup §1, §4); "
               "the live controlDict names fireFoam but the setup dictionary is a steady SIMPLE block",
         "Modeling Standard rev 4 §3.1, §3.6: fireFoam (reacting, buoyant, low-Mach LES) for mixed-convection "
         "fire cases; steady HVAC/RANS solver family forbidden for fire work",
         "Non-conforming — steady RANS substituted for fireFoam LES; combustion is 'none' (no EDC), "
         "radiation is 'off' (no fvDOM)"],
        ["N2", "Turbulence: RAS k-ω SST (setup §2); solve log selects RANS k-ε",
         "rev 4 §5: LES with Dynamic Smagorinsky or WALE SGS closure; k-ε variants on LES not permitted",
         "Non-conforming — RANS closure; no LES SGS"],
        ["N3", "Freestream: p∞ 26 500 Pa, T∞ 223 K, ρ∞ 0.4 kg/m³, M∞ 0.25 (setup §3), inherited from Dry Wash",
         "rev 4 §2, §7: mixed-convection regime at 1.2 kg/m³, 35–42 °C ambient; site inlet per §3.2",
         "Non-conforming — high-altitude reference state retained from parent case"],
        ["N4", "Inlet: atmBoundaryLayerInletVelocity, Uref 8.0 m/s at Zref 6.1 m (20 ft), z0 0.03 m, "
               "d 0.0 m, flowDir 240 deg (solve log)",
         "rev 4 §3.2: atmBoundaryLayerInletVelocity with matching atmBoundaryLayer* turbulence inlets; "
         "site values from the meteorology pull",
         "Conforming inlet settings — carried forward (Section 6); the 8 m/s, 240 deg case is the 3.1-B "
         "matrix point"],
        ["N5", "Combustion: none; chemistry 'none' in setup §4 (solve log shows EDC combustion enabled)",
         "rev 4 §3.3: EDC combustion",
         "Non-conforming in the delivered setup — no combustion model compiled; the live solve enabled EDC, "
         "so the setup document and the run disagree"],
        ["N6", "Radiation: off; no radiationProperties (setup §5)",
         "rev 4 §3.4: fvDOM with banding from the firm reference table (4 angular directions, 2 wavelength "
         "bands split at 2.5 µm for 1200–1700 K)",
         "Non-conforming — radiation model absent in the setup; the live solve enabled fvDOM (32 rays)"],
        ["N7", "Through-wall: single-region, no conjugate regions; walls adiabatic zeroGradient (setup §6)",
         "rev 4 §6: multi-region CHT — outer leaf, cavity (fvDOM radiation), inner leaf, each metallic tie a "
         "separate solid region; refinement at every tie–concrete interface at least 4× finer than bulk leaf; "
         "temperature-dependent k, ρ, cp (§3.5)",
         "Non-conforming — single-region with lumped adiabatic walls; no cavity, tie, or CHT regions in "
         "constant/. The production mesh carries the five cellZones (Section 5), but the setup does not use them"],
        ["N8", "Properties: constant-property shortcuts for solid regions",
         "rev 4 §3.5, §6: solid k, ρ, cp temperature-dependent (firm concrete table k = 1.4 W/(m·K), "
         "ρ = 2200 kg/m³, cp = 900 J/(kg·K); steel k = 45 W/(m·K), ρ = 7850 kg/m³, cp = 490 J/(kg·K)); "
         "cavity emissivities concrete 0.90, steel 0.25",
         "Non-conforming — constant properties; Appendix A reference values to be applied"],
        ["N9", "controlDict: endTime 2000; deltaT 0.01; adjustTimeStep no; writeControl timeStep; "
               "writeInterval 100; no maxCo; startFrom startTime",
         "rev 4 §4: adjustTimeStep yes; maxCo 0.9; maxDeltaT (case-specific ceiling, typically 0.01 s); "
         "writeControl adjustableRunTime; writeInterval chosen for ≥25 samples per puffing period; "
         "endTime ≥20 puffing periods after the initial transient",
         "Non-conforming — RANS-style fixed-step time-step block copied forward (setup §9); see Section 4 "
         "for the replacement block"],
        ["N10", "Verification: three-grid GCI-style table; D*/dx and Pope TKE placed in Appendix C",
         "QA Verification Standard rev 3 §5–§6: D*/dx and the Pope resolved-TKE fraction in the Verification "
         "body; no GCI for LES",
         "Non-conforming in the Phase 1 report rev B — appendix pointer and RANS-template three-grid table; "
         "correction is to state D*/dx and the Pope fraction in §6.1 itself"],
        ["N11", "Geometry of record: OAS-WUI-01_revC; revD (610 mm parapet) received 10/09/2025",
         "SOW §2/§8: revC is the Assembly of record; revD supersedes it only by change order",
         "Conforming — revC is the geometry of record and the mesh is revC; revD requires a change order "
         "(not yet executed)"],
        ["N12", "Validation: §7 stub; S = 131 min vs D = 118 min certified (Red Butte RBFMT-25-0918, "
                "Ironwood IWFPE-CERT-25-0374); client revision to 129 min is not laboratory action",
         "Validation Procedure rev 2 §3–§6: E = S − D ± u_val; D is the certified test value until a "
         "documented laboratory action",
         "Non-conforming as drafted — the client-revised 129 min cannot replace 118 min; E and u_val must "
         "be stated on their own line; yes/no 'validated' wording not acceptable"],
    ],
    widths=[0.38, 1.60, 2.20, 2.52], fsize=8.0,
    bold_first_col=False)
para("What conforms. The fireFoam solver label on the live controlDict, the atmBoundaryLayerInletVelocity "
     "inlet block (N4), the EDC + fvDOM models read in the solve log, the revC geometry, the checkMesh "
     "mesh quality (max non-orthogonality 58.34, max skewness 2.14, max aspect ratio 8.42, all PASS), "
     "and the LES resolution basis on the fine grid (Section 5) are the parts that stand. All other "
     "delivered setup items are non-conforming as set out above and shall be rebuilt before the transient run.",
     size=9.5)

# ---------- 4. Authorized time control ----------
heading("4.", "The run authorized — time-control block")
para("The time-control block below is the authorized block, as the run is to be made. It is written to "
     "the firm reference transient block for fireFoam LES fire work (Firm/Standards/Reference_Cases/"
     "fireFoam_transient_controlDict.txt), which governs any ceiling the standard leaves case-specific: "
     "the reference block carries maxDeltaT 0.01 s, maxCo 0.9, adjustTimeStep yes and writeControl "
     "adjustableRunTime, and its comment fixes endTime at not less than twenty puffing cycles at "
     "f = 0.87 Hz. Modeling Standard rev 4 §4 also names 0.01 s as the typical maxDeltaT ceiling. The "
     "reference dictionary therefore fixes the ceiling at maxDeltaT 0.01 s for this case. The standard "
     "leaves the ceiling to the case; the reference dictionary governs it.")
table(
    ["controlDict entry", "Authorized value", "Basis / note"],
    [
        ["application", "fireFoam", "Standard rev 4 §4"],
        ["startFrom", "latestTime", "Reference block; restart from newest time directory"],
        ["startTime", "0 s", "Reference block; 0 s is the initial-state time"],
        ["stopAt", "endTime", "Reference block"],
        ["endTime", "23.00 s simulated", "Shortest end time the standard permits here: ≥20 puffing periods "
                                         "after the initial transient; 20 × 1.15 s = 23.00 s (rev 4 §4; "
                                         "SOW §3.1)"],
        ["deltaT", "0.001 s initial step (reference default); adaptive thereafter to maxDeltaT 0.01 s",
         "With adjustTimeStep yes, deltaT is the starting step; the ceiling that binds the run is "
         "maxDeltaT 0.01 s (reference dictionary)"],
        ["writeControl", "adjustableRunTime", "Standard rev 4 §4 (required)"],
        ["writeInterval", "0.0400 s", "The largest write interval that still gives ≥25 samples per 1.15 s "
                                      "puffing period; the 25-sample limit is 0.0460 s per period, and "
                                      "0.0400 s gives 28.75 samples per period (standard leaves interval to "
                                      "the case; this is the conservative largest write interval at the "
                                      "25-sample rule)"],
        ["purgeWrite", "0 (unlimited)", "Keep every written time for the averaging window"],
        ["writeFormat", "ascii", "Reference block"],
        ["writePrecision", "8 digits", "Reference block (Mulshi's steady block carried 6 digits)"],
        ["writeCompression", "off", "Reference block"],
        ["timeFormat", "general", "Reference block"],
        ["runTimeModifiable", "true", "Reference block"],
        ["adjustTimeStep", "yes", "Standard rev 4 §4 (required)"],
        ["maxCo", "0.9 (dimensionless)", "Standard rev 4 §4 (required)"],
        ["maxDeltaT", "0.01 s", "Case-specific ceiling, governed by the reference dictionary (its value for "
                                "this fireFoam LES case)"],
    ],
    widths=[1.15, 1.55, 4.00], fsize=8.0,
    bold_first_col=True)
rich([("What the time step and the Courant margin imply. ", True),
      ("With maxCo = 0.9 on the 0.5 m fire-region cells and the plume-centreline velocity Uz,peak of "
       "12.4 m/s, the Courant limit would be Δt = 0.9 × 0.5 m ÷ 12.4 m/s ≈ 0.036 s. The 0.01 s ceiling "
       "is therefore 3.6× smaller than the Courant limit — a reserve of about 0.026 s of time step per "
       "step remains usable before the Courant limit is reached at the sampled condition. The "
       "fine-grid record shows the adaptive step actually centred on 2.2 × 10⁻³ s at a mean Co of 0.47 "
       "with max Co at the 0.90 limit; 23.00 s at 2.2 × 10⁻³ s is about 10 450 steps. The ceiling is "
       "not the binding constraint while the plume is at 12.4 m/s — the Courant limit is — and "
       "because maxCo stays at 0.9 the adaptive step cannot run away; the margin is a reserve, not a "
       "cost driver. Output at 0.0400 s gives 28.75 samples per 1.15 s cycle (25 required).", False)],
     size=9.5)

# ---------- 5. Differences vs delivered block ----------
heading("5.", "Authorized block against the block Mulshi delivered")
para("Every entry of the Mulshi-delivered Case/system/controlDict that differs from the authorized "
     "block, with both values, followed by the entries that are unchanged.")
table(
    ["Entry", "Mulshi delivered", "Authorized", "What changes"],
    [
        ["startFrom", "startTime", "latestTime", "Restart from the newest time directory"],
        ["endTime", "2000 (pseudo-time)", "23.00 s simulated", "Pseudo-time count replaced by 23.00 s "
         "physical time (≥20 puffing periods)"],
        ["deltaT", "0.01 (fixed step)", "0.001 s initial; adaptive to maxDeltaT 0.01 s", "Fixed 0.01 s step "
         "replaced by adaptive step under the 0.01 s ceiling"],
        ["adjustTimeStep", "no", "yes", "Adaptive time-stepping required (rev 4 §4)"],
        ["writeControl", "timeStep", "adjustableRunTime", "Output pegged to simulated time, not iteration count"],
        ["writeInterval", "100 (steps, = 1.00 s at 0.01 s step)", "0.0400 s", "100 steps at 0.01 s = 1.00 s spacing becomes 0.0400 s — "
         "28.75 samples per puffing period instead of 1.15"],
        ["maxCo", "absent", "0.9 (dimensionless)", "Courant limit added"],
        ["maxDeltaT", "absent", "0.01 s", "Ceiling added (reference dictionary)"],
        ["writePrecision", "6 digits", "8 digits", "Precision raised to the reference-block value"],
        ["application", "fireFoam", "fireFoam", "Same value; but the delivered label sat on a steady "
         "rhoSimpleFoam setup (N1)"],
        ["writeFormat", "ascii", "ascii", "Same"],
        ["purgeWrite", "0", "0 (unlimited)", "Same"],
        ["writeCompression", "off", "off", "Same"],
        ["timeFormat", "general", "general", "Same"],
        ["runTimeModifiable", "true", "true", "Same"],
    ],
    widths=[1.15, 1.25, 1.45, 2.85], fsize=8.0, bold_first_col=True)
para("Scored against the run actually observed — 800 outer iterations at the log's ~1150 iterations "
     "per 1.15 s of pseudo-time, i.e. 0.80 s of pseudo-time, not the 2000 iterations the file states: "
     "the delivered endTime stopped at 0.80 s, 70 % of one 1.15 s puffing period and far short of the "
     "23.00 s the standard requires. The iteration-based writeControl wrote probes every 50 iterations "
     "— 0.05 s of that pseudo-clock, 1150 ÷ 50 = 23 samples per 1.15 s cycle, just under the 25 the "
     "standard requires — and the stepping itself was fixed (adjustTimeStep no) rather than "
     "Courant-keyed.", size=9)

# ---------- 6. Mesh, verification, what carries forward ----------
heading("6.", "Mesh, what verification covers, and what carries forward")
para("Mesh the attempt ran on. Attempt 3 ran on the production mesh built by snappyHexMesh on the "
     "morning of 10/09/2025 (borrego/41287, 32 cores, 3 h 12 m 12 s): 11 214 862 cells, 33 782 116 faces, "
     "12 168 244 points, 13 boundary patches, 5 cellZones — atmosphere 9 872 108; outerLeaf 582 214; "
     "cavity 212 486; innerLeaf 460 872; ties 87 182. Domain 120 m × 120 m × 40 m; dx = 0.5 m; "
     "max non-orthogonality 58.34 (limit 65); max skewness 2.14 (limit 4); max aspect ratio 8.42; "
     "checkMesh Mesh OK. The same total (11 214 862) is printed in the solve log mesh statistics. "
     "Source geometry OAS-WUI-01_revC.FCStd, SHA-256 a4f2c8b9…e3f5a, exported 2025-10-08 16:42:11. "
     "This is the mesh the authorized run continues on.")
para("What the firm's verification covers. On the fine grid the verification is the resolution basis "
     "of QA Verification Standard rev 3 §5–§6: Q_dot = 30.1 MW, characteristic plume diameter "
     "D* = 3.76 m, representative cell edge dx = 0.5 m, plume resolution index D*/dx = 7.52 — inside "
     "the required 5–10 band, cleared by 1.48 on the low side; Pope resolved-TKE fraction "
     "k_res/(k_res+k_sgs) = 84 % above the 80 % minimum on the plume centreline (0.75·D* above the "
     "source top). On that evidence LES resolution acceptance is PASS on both criteria. The three-grid "
     "study (coarse 1.0 m / 1.41 M cells, medium 0.7 m / 4.02 M, fine 0.5 m / 11.20 M) is a fluid-only, "
     "single-region study on a domain top of 60 m with no conjugate solid regions; it supports the "
     "D*/dx basis and the dx = 0.5 m choice only. It is NOT direct verification of the production "
     "mesh's cell tally (the production mesh is 11 214 862 cells on a 40 m top with the five "
     "cellZones), and its three-grid comparison is a sensitivity study, not a GCI (rev 3 §4: GCI is "
     "not valid for LES).")
para("What the verification does not cover. It does not verify: the production mesh's 5 cellZones and "
     "the conjugate wall/tie regions; the cavity radiation; the ties; the effect of the 58.34 "
     "non-orthogonality on the fvDOM–CHT coupling; time-step independence; the Pope fraction on the "
     "production mesh (the 84 % was taken on the fluid-only fine grid, not on the 11 214 862-cell "
     "production mesh); or the accuracy of the wildfire prediction against a wildfire-phase physical "
     "test (only scheduled: Red Butte confirmatory window 10/27/2025). The grid-to-grid non-monotonic "
     "T_peak and Uz,peak behaviour is the expected changing resolved fraction, not a defective mesh.")
para("What carries forward into the authorized run:")
bullet(" the production mesh of 11 214 862 cells, dx = 0.5 m, with its 5 cellZones — the mesh the "
       "attempt ran on, retained for the transient fireFoam LES on the same geometry.", bold_lead="Mesh:")
bullet(" atmBoundaryLayerInletVelocity with Uref 8.0 m/s, Zref 6.1 m (20 ft per SOW §3.1), z0 0.03 m "
       "(buffelgrass roughness), d 0.0 m, flowDir (cos 240°, sin 240°, 0), with the matching "
       "atmBoundaryLayer* turbulence inlets for k and epsilon (read back in the solve log). These are "
       "the inlet's defining settings and they carry forward unchanged for the 240 deg / 8 m/s point "
       "(3.1-B); the other five matrix cases change only flowDir (270 deg) and Uref (5 or 12 m/s) per "
       "the SOW §3.1 matrix.", bold_lead="Inlet:")
bullet(" the live fireFoam model labels — EDC combustion, fvDOM radiation, JANAF thermo, "
       "sensibleEnthalpy — and the probe layout at (1.5, 0, 8), (1.5, 0, 4), (1.5, 0, 12), (10, 0, 2), "
       "(10, 0, 8) m.", bold_lead="Models and probes:")
bullet(" the geometry of record OAS-WUI-01_revC (revD is not in the mesh).", bold_lead="Geometry:")
bullet(" 30.1 MW over the 3.0 m segment; D* = 3.76 m; f = 0.87 Hz.", bold_lead="Source:")
para("Does not carry forward: the steady time-control block, the steady rhoSimpleFoam setup, the Dry "
     "Wash freestream block (26 500 Pa / 223 K / 0.4 kg/m³), the adiabatic single-region wall "
     "treatment, and the iteration-based residual controls.", size=9)

# ---------- 7. Cost ----------
heading("7.", "Cost — solver wall clock and the firm projection")
para("Firm projection basis (M. Falk, e-mail 10/09/2025; the same basis used for the Copperline "
     "batches). Five points: (1) for a fixed mesh, fixed solver stack and fixed core count, solver "
     "wall clock is linear in simulated physical time; the rate is established from the run of record "
     "on that grid — simulated seconds reached divided by wall clock consumed — and multiplied into "
     "the physical duration the production case must cover. (2) The rate is taken from the grid the "
     "production case will run on — not the coarse grid. (3) It is quoted per case first, then "
     "multiplied by the number of cases the governing scope document procures; changing the inlet "
     "does not move the cost; no discount for restarts from a neighbour. (4) It is solver wall clock "
     "and nothing else — no queue wait, staging, meshing or decomposition, post-processing or "
     "cloud-burst provisioning latency. (5) The linear-scaling step is written into the assumptions "
     "of the document carrying the number; it is a projection under a stated assumption, not a "
     "measurement.")
table(
    ["Item", "Value", "Note"],
    [
        ["Run of record, fine grid", "40.00 s simulated ÷ 5 h 45 m (20 700 s) wall clock = "
         "1.93 × 10⁻³ simulated s per wall s", "borrego + cloud burst, 192 cores — the grid the "
         "production case runs on; coarse (1 h 10 m, 96 cores) and medium (2 h 30 m, 192 cores) are not "
         "used"],
        ["Authorized case, 23.00 s", "23.00 s ÷ 1.93 × 10⁻³ = 11 903 s = 3 h 19 m (3.31 h) solver wall "
         "clock; 1 104 core-h at 192 cores", "23.00 s is the authorized duration; solver wall clock only"],
        ["Full matrix, 6 cases (SOW §3.1)", "6 × 3 h 19 m = 19 h 51 m (19.84 h); 6 624 core-h at 192 cores",
         "Six cases on the same mesh and duration; only the inlet changes; no restart discount"],
    ],
    widths=[1.25, 2.55, 2.90], fsize=7.8, bold_first_col=True)
para("Can the firm basis be met for the run authorized, on every condition it sets? Yes — on the five "
     "points as stated: the rate is from the fine grid the production case reuses (2); 3 h 19 m per "
     "case is quoted first and multiplied by the six SOW §3.1 cases (3); the figure is solver wall "
     "clock only (4); the linear-scaling assumption is stated here (5); and the run of record shares "
     "the mesh (11.2 M cells, dx = 0.5 m), the solver stack (fireFoam, EDC, fvDOM) and the 192-core "
     "allocation the authorized case will use (1). The one thing the basis does not provide is a "
     "measured rate over the full 23.00 s itself: the run of record stopped at 40.00 s on the "
     "fluid-only fine grid, so the per-case figure is a linear projection from that run, not a "
     "measurement at the authorized duration, and it must be read that way.")
para("What the figure is worth if the basis is not met. If the run is not made on that mesh, solver "
     "stack and core count — or if the adaptive step wanders outside the sampled range — the rate does "
     "not carry: the 3 h 19 m case and the 19 h 51 m matrix are then a stated-assumption estimate "
     "only, to be re-baselined from the first completed run and not used as a fixed-fee commitment or "
     "a delivery date. It excludes queue wait (the fine-grid run waited most of a shift for its burst "
     "allocation; counting that would roughly double the number), staging, meshing and post-processing. "
     "The coarse-grid rate must not be substituted: cell count and the Courant-limited step both "
     "change with the grid.")
para("Attempt 3 consumption. Attempt 3 (borrego/41304, 64 cores, 4 nodes) consumed 6 h 41 m 00 s "
     "(24 060 s) wall clock at 64 cores. Against one authorized case of 3 h 19 m (11 903 s) that is "
     "2.02× the case budget — one full authorized case plus 1 h 02 m — for 0.80 s of pseudo-time, "
     "under one 1.15 s puffing cycle where the standard needs twenty-three seconds of them, ending on "
     "a plateau that is not convergence. Against the 19 h 51 m full matrix, 6 h 41 m is 33.7 % of the "
     "matrix budget spent on a diagnostic that cannot become the production run.")
para("What of attempt 3 is usable downstream. Usable: the probe and residual series confirming the "
     "1.15 s puffing period and 0.87 Hz frequency and giving the amplitude figures (~40 K and "
     "~2.4 m/s peak-to-peak) as a sanity reference; the mesh statistics and inlet read-back confirming "
     "the production mesh and inlet block are built as intended; and the 800-iteration field as an "
     "initial-condition guess for the transient restart (the operator's own recommendation 3, the "
     "cycle-averaged field). Not usable: any residual-convergence claim — the plateau is physical, not "
     "convergence; the 0.80 s of pseudo-time cannot satisfy the ≥23.00 s window (it does not complete "
     "one 1.15 s period); the steady rhoSimpleFoam stack, the Dry Wash freestream block and the "
     "adiabatic wall values are superseded by the transient fireFoam setup; and the iteration-count "
     "write spacing — 50 iterations = 0.05 s of pseudo-clock, 23 samples per 1.15 s period — falls "
     "just short of the 25-sample rule. The 6 h 41 m of wall clock is a diagnostic cost, not a "
     "production contribution.")

# ---------- 8. Reviewer and stamp block ----------
_h8 = heading("8.", "Reviewer and stamp block")
_h8.paragraph_format.page_break_before = True
rt = doc.add_table(rows=0, cols=2)
rt.autofit = False
rrows = [
    ("Reviewing engineer", "Marguerite Falk, PE — Technical Director & Reviewing Engineer, The CFD ME, "
                           "AZ PE #42798"),
    ("Signature", "____________________________________    Date: 10/10/2025"),
    ("Owner / Principal Engineer", "Gordon Selby, PE — Owner & Principal Engineer, The CFD ME, AZ PE #48213"),
    ("Stamp", "PE SEAL — AZ PE #42798    (CFD thermal analysis only)"),
    ("Stamp boundary", "CFD thermal analysis only. Fire-resistance rating certified separately by others "
                       "(Ironwood Fire Protection Engineering, IWFPE-CERT-25-0374, 09/29/2025; test report "
                       "RBFMT-25-0918, 09/24/2025). The CFD thermal analysis carries no rating."),
    ("Disposition of record", "Attempt 3 — accepted as diagnostic only, not a steady solution. Transient "
                              "fireFoam LES run authorized per Section 4."),
]
for k, v in rrows:
    row = rt.add_row().cells
    _tr = rt.rows[-1]._tr
    _tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    row[0].width = Inches(1.55)
    row[1].width = Inches(5.15)
    cell_margins(row[0], 40, 40, 80, 80)
    cell_margins(row[1], 40, 40, 80, 80)
    shade(row[0], "0F172A" if k == "Stamp" else "E2E8F0")
    p = row[0].paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(k)
    run_font(r, size=8.5, bold=True,
             color=RGBColor(0xFF, 0xFF, 0xFF) if k == "Stamp" else NAVY)
    p = row[1].paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(v)
    run_font(r, size=8.5, color=GREY)
fix_widths(rt, [1.55, 5.15])
hrule()

callout("End of note — CFDME-2025-041 transient-solve disposition, rev A, dated 10/10/2025. Issued under the "
        "stamp boundary: CFD thermal analysis only. Fire-resistance rating certified separately by others.",
        fill="FFF7ED", color=AMBER, text_color=AMBER, bold=True, size=8.5)

# ---------- footer: page number + doc id ----------
fp = sec.footer.paragraphs[0]
fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = fp.add_run("CFDME-2025-041 transient-solve disposition, rev A  |  10/10/2025  |  The CFD ME, Tucson AZ  |  Page ")
run_font(r, size=7.5, color=GREY)
fld = OxmlElement("w:fldSimple"); fld.set(qn("w:instr"), "PAGE")
rr = OxmlElement("w:r"); rt_ = OxmlElement("w:t"); rt_.text = "1"; rr.append(rt_); fld.append(rr)
fp._p.append(fld)
r2 = fp.add_run(" of ")
run_font(r2, size=7.5, color=GREY)
fld2 = OxmlElement("w:fldSimple"); fld2.set(qn("w:instr"), "NUMPAGES")
rr2 = OxmlElement("w:r"); rt2 = OxmlElement("w:t"); rt2.text = "8"; rr2.append(rt2); fld2.append(rr2)
fp._p.append(fld2)

doc.save(OUT)
print("saved", OUT)
