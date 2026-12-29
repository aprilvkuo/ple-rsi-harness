#!/usr/bin/env python3
"""Coordinated overhead MEP model for data hall dc_model / hall_seed000_d000.

Rebuilds the hall (structure, racks, CRAHs, PDUs, access floor, containment,
sprinklers) from the seven-sheet drawing set and routes three overhead
services (chilled water, power busway, telecom tray) clashing with nothing.

All geometry is baked in as literals read off the drawings.  IFC4 is written
in millimetres; placement-matrix translations are metres (ifcopenshell 0.8.4
convention).  Deterministic, headless, no network, no image access.
"""
import sys
import math

import numpy as np
import ifcopenshell
import ifcopenshell.api
import ifcopenshell.util.element as elem_util

OUT_PATH = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"


# ---------------------------------------------------------------------------
# Baked drawing data (mm)
# ---------------------------------------------------------------------------
# Elevation datum (A-301 sections, A-602 general arrangement):
#   +/-0    TOP OF ACCESS-FLOOR PANEL (finished floor)
#   -35     panel thickness (600 tile, 35 THK)
#   -900    top of structural slab / bottom of the 865 plenum
#   +3600   underside of structure (soffit)
#   +2000   containment roof soffit (roof underside), roof 55.5 thk
#   +3575   sprinkler deflector plane (25.4 below soffit)
#   +1890   in-aisle sprinkler deflector (hangs from the roof soffit)
#   +2600   ANSI/TIA-942 clear height (nothing below)
#   +3115   top of overhead pathway zone (2600 + 515), 460 clear below
#           the deflector plane
ROOM_X = 27000.0
ROOM_Y = 21000.0
SOFFIT_Z = 3600.0          # underside of structure, above finished floor
SLAB_TOP = -900.0          # top of structural slab (plenum is 865 deep)
RAISED_FLOOR = 900.0       # finished floor to top of structural slab
FLOOR_TILE_T = 35.0        # access-floor panel thickness
PLENUM_H = 865.0
STRUCT_T = 200.0           # structural slab thickness (below SLAB_TOP)

# Rack rows (A-101 / A-601): six rows A..F (south to north), 128 cabinets in
# total: A22, B23, C18, D23, E22, F20, at 600 mm pitch (C1 600 wide, N1 800
# wide distributor).  Row centre lines measured off the A-101 plan.
ROW_Y = [2930.0, 5897.0, 8370.0, 11338.0, 13772.0, 16778.0]
ROW_NAMES = ["A", "B", "C", "D", "E", "F"]
ROW_COUNTS = [22, 23, 18, 23, 22, 20]
RACK_DEPTH = 1200.0
RACK_HEIGHT = 2000.0       # A-301 "2000 CABINET"
RACK_W = 600.0             # C1
N1_W = 800.0               # N1 distributor (A-601 cabinet type schedule)
N_RACKS = sum(ROW_COUNTS)
ROW_X0 = 1800.0            # tile D (bijective base-26 tile code) -> 1800
FACING = [0.0, 180.0, 0.0, 180.0, 0.0, 180.0]   # degrees about Z (about footprint centre)

# Bay sequence per row, read west to east from the A-601 bay sequence
# table.  C1 = 600 cabinet, N1 = 800 distributor, CU = in-row CRAH
# (600 wide), SP = spare bay (left empty), -600 / 2-600 = bay omitted for
# structure, CA = cold-aisle gap (width solves the row to the drawn end
# tile: 1600 on A/C/E, 1400 on B/D/F).  Totals: 119 C1 + 9 N1 = 128,
# 18 CU in-row CRAHs.
SEQ = {
    "A": "4C1 CU 3C1 N1 3C1 CU CA 6C1 SP CU 5C1",
    "B": "4C1 CU 5C1 2N1 CU CA 7C1 SP CU 5C1",
    "C": "3C1 CU 6C1 2-600 CU CA N1 4C1 CU SP C1 2-600 3C1",
    "D": "4C1 CU 3C1 2N1 2C1 CU CA 7C1 SP CU 5C1",
    "E": "4C1 CU 5C1 N1 C1 CU CA 6C1 SP CU 5C1",
    "F": "4C1 CU 5C1 2-600 CU CA 2N1 5C1 SP -600 CU 4C1",
}
ROW_END_TILE = {"A": "AF", "B": "AG", "C": "AF", "D": "AG", "E": "AF", "F": "AG"}


def _tile_index(code):
    """Bijective base-26 tile column code (A=0, .., Z=25, AA=26, ..)."""
    n = 0
    for ch in code:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _seq_layout(name):
    """Accumulate the bay sequence from the west end; returns (racks,
    crahs) as lists of (x0, width) and the row x-span."""
    toks = SEQ[name].split()
    x = ROW_X0
    x_end = (_tile_index(ROW_END_TILE[name]) + 1) * 600.0
    ca_w = None
    for t in toks:
        w = 0.0
        if t == "CA":
            # solve CA from the drawn row end
            fixed = 0.0
            for t2 in toks:
                if t2 == "CA":
                    continue
                fixed += _tok_width(t2)
            ca_w = x_end - ROW_X0 - fixed
            w = ca_w
        else:
            w = _tok_width(t)
        x += w
    racks, crahs = [], []
    x = ROW_X0
    for t in toks:
        if t == "CA":
            x += ca_w
            continue
        w = _tok_width(t)
        if t.endswith("C1"):
            n = int(t[:-2]) if t[:-2].isdigit() else 1
            for _ in range(n):
                racks.append((x, RACK_W, "C1"))
                x += RACK_W
            continue
        if t.endswith("N1"):
            n = int(t[:-2]) if t[:-2].isdigit() else 1
            for _ in range(n):
                racks.append((x, N1_W, "N1"))
                x += N1_W
            continue
        if t == "CU":
            crahs.append((x, 600.0))
            x += 600.0
            continue
        x += w
    return racks, crahs, (ROW_X0, x_end)


def _tok_width(t):
    if t.endswith("C1"):
        n = int(t[:-2]) if t[:-2].isdigit() else 1
        return n * RACK_W
    if t.endswith("N1"):
        n = int(t[:-2]) if t[:-2].isdigit() else 1
        return n * N1_W
    if t == "CU":
        return 600.0
    if t == "SP":
        return 600.0
    if t == "CA":
        return 0.0
    if t.endswith("-600"):
        n = int(t.split("-")[0]) if t.split("-")[0].isdigit() else 1
        return n * 600.0
    return 0.0


# Structural columns (E-101 / A-101): 450 x 450 at the structural grid.
COL_SIZE = 450.0
COLUMNS = [(8428.0, 8370.0), (16837.0, 8370.0), (25246.0, 8370.0),
           (8428.0, 16739.0), (16837.0, 16739.0), (25246.0, 16739.0)]

# CRAH units: 4 perimeter CRAHs 1200 x 900 (schedule, A-601), on the south
# wall (M-101), y 0..900; 18 in-row CRAHs 600 x 1200 from the bay
# sequences (CU tokens).  Height 2000 per schedule.
CRAH_H = 2000.0
PERIM_CRAH = [(610.0, 0.0), (9029.0, 0.0), (16847.0, 0.0), (25237.0, 0.0)]
PERIM_CRAH_W = 1200.0
PERIM_CRAH_D = 900.0
INROW_CRAH_W = 600.0
INROW_CRAH_D = 1200.0

# PDUs (E-101 / A-601): six floor mounted units 762 x 813, height 1959.
PDUS = [
    (21097.0, 2401.0),
    (21669.0, 5755.0),
    (21288.0, 7775.0),
    (21669.0, 11167.0),
    (21097.0, 13187.0),
    (22087.0, 16579.0),
]
PDU_W = 762.0
PDU_D = 813.0
PDU_H = 1959.0
PDU_DEDICATED = 1800.0

# Containment roofs over each rack row (A-301 / A-602): 1400 wide roof
# strip (1200 aisle + overhang), roof underside +2000, 55.5 thk.
CONTAIN_W = 1400.0
CONTAIN_ROOF_Z = 2000.0
CONTAIN_ROOF_T = 55.5

# Sprinkler heads (F-101): 63 ceiling heads on the 3.0 x 3.0 m grid with
# deflector plane 25.4 below soffit (+3575), plus 16 in-aisle heads at
# deflector +1890 hanging from the containment roof soffit.
SPRINKLERS = []
for _x in [1500.0 + 3000.0 * k for k in range(9)]:
    for _y in [1500.0 + 3000.0 * k for k in range(7)]:
        SPRINKLERS.append((_x, _y))
SPRINKLER_DEFLECT_Z = SOFFIT_Z - 25.4

IN_AISLE_SPRINKLERS = []
_AISLE_X = [1967.0, 4657.0, 7344.0, 10034.0, 11896.0, 13995.0, 16694.0, 19377.0]
for _y in (7335.0, 12960.0):
    for _x in _AISLE_X:
        IN_AISLE_SPRINKLERS.append((_x, _y))
IN_AISLE_DEFLECT_Z = 1890.0

# Services (A-602 pathway section schedule, E-101 notes)
CHW_OD = 114.3          # CHW-1 DN100 pipe outside diameter
CHW_INSUL = 25.4        # 25 MIN insulation -> envelope 165.1
CHW_W = CHW_OD + 2 * CHW_INSUL
BUSWAY_W = 128.0        # BW-1
BUSWAY_H = 147.0
TRAY_W = 683.0          # CT-1
TRAY_H = 127.0
TRAY_BUSWAY_SEP = 300.0

# Elevations (tiers) in mm above finished floor: all inside the overhead
# pathway zone 2600..3115; tray and busway separated 300 on the y axis
# (they share the 2600 bottom; CHW-1 is stacked above them).
Z_CHW = 2765.0             # CHW-1 stacked above the tray (2600..2727) and
                           # busway (2600..2747); top 2930 <= 3115
Z_BUSWAY = 2600.0
Z_TRAY = 2600.0

# Entry (E-101): dimensioned 9000 from the south wall, west wall.
ENTRY_X = 200.0
ENTRY_Y = 9000.0


# ---------------------------------------------------------------------------
# IFC helpers
# ---------------------------------------------------------------------------
def make_guid(i):
    """Deterministic, valid IFC GlobalId (22-char base64)."""
    n = i * 2654435761 % (2 ** 128)
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"
    out = []
    for _ in range(22):
        out.append(chars[n % 64])
        n //= 64
    return "".join(reversed(out))


class Model:
    def __init__(self):
        self.f = ifcopenshell.file(schema="IFC4")
        self._guid = 0
        self._ctx = None
        self._body = None

    def guid(self):
        self._guid += 1
        return make_guid(self._guid)

    def add(self, cls, **kw):
        e = self.f.create_entity(cls, GlobalId=self.guid(), **kw)
        return e

    # -- geometry helpers ------------------------------------------------
    def pt(self, x, y, z=0.0, dim=3):
        if dim == 3:
            return self.f.createIfcCartesianPoint([float(x), float(y), float(z)])
        return self.f.createIfcCartesianPoint([float(x), float(y)])

    def dir3(self, x, y, z):
        return self.f.createIfcDirection([float(x), float(y), float(z)])

    def axis(self, p, z=(0, 0, 1), x=(1, 0, 0)):
        return self.f.createIfcAxis2Placement3D(
            self.pt(*p), self.dir3(*z), self.dir3(*x))

    def mat(self, origin=(0.0, 0.0, 0.0), z=(0.0, 0.0, 1.0), x=(1.0, 0.0, 0.0)):
        o = self.pt(*origin)
        return self.f.createIfcCartesianTransformationOperator3D(
            axis1=self.dir3(*x),
            axis2=self.dir3(*z),
            axis3=self.dir3(*[(0, 0, 0)] if False else (0, 0, 0)) if False else None,
            localOrigin=o,
        )

    def placement(self, x_mm, y_mm, z_mm, rot_deg=0.0):
        """ObjectPlacement with translations in metres."""
        ox, oy, oz = x_mm / 1000.0, y_mm / 1000.0, z_mm / 1000.0
        ang = math.radians(rot_deg)
        # RefDirection is the local X axis; orientation 0 -> +X
        rx, ry = math.cos(ang), math.sin(ang)
        ax = self.f.createIfcAxis2Placement3D(
            self.pt(ox, oy, oz),
            self.dir3(0.0, 0.0, 1.0),
            self.dir3(rx, ry, 0.0),
        )
        return self.f.createIfcLocalPlacement(
            self._storey_placement, ax)

    def box(self, sx, sy, sz, x=0.0, y=0.0, z=0.0):
        """Solid box of full size (sx,sy,sz) with its near corner at (x,y,z)
        in local part coordinates (mm).  2D profile only."""
        p2d = self.f.createIfcAxis2Placement2D(
            self.pt(x + sx / 2.0, y + sy / 2.0, 2.0, dim=2), self.dir2(1.0, 0.0))
        prof = self.f.createIfcRectangleProfileDef(
            "AREA", None, p2d, sx, sy)
        solid = self.f.createIfcExtrudedAreaSolid(
            prof, self.axis((0.0, 0.0, z)), self.dir3(0.0, 0.0, 1.0), sz)
        return solid

    def dir2(self, x, y):
        return self.f.createIfcDirection([float(x), float(y)])

    def shape(self, solid):
        rep = self.f.createIfcShapeRepresentation(
            self._ctx, "Body", "SweptSolid", [solid])
        return self.f.createIfcProductDefinitionShape(None, None, [rep])

    def add_pset(self, el, name, props):
        """props: list of (name, value, type)"""
        pp = []
        for pname, val, ptype in props:
            if ptype == "IfcReal":
                v = self.f.createIfcReal(float(val))
            elif ptype == "IfcInteger":
                v = self.f.createIfcInteger(int(val))
            elif ptype == "IfcBoolean":
                v = self.f.createIfcBoolean(bool(val))
            else:
                v = self.f.createIfcLabel(str(val))
            pp.append(self.f.createIfcPropertySingleValue(pname, None, v, None))
        ps = self.f.createIfcPropertySet(self.guid(), None, name, None, pp)
        self.f.createIfcRelDefinesByProperties(self.guid(), None, None, None, [el], ps)
        return ps


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
def build():
    m = Model()
    f = m.f

    # --- spatial structure ------------------------------------------------
    proj = f.createIfcProject(
        GlobalId=m.guid(), Name="Data Hall dc_model hall_seed000_d000",
        RepresentationContexts=[], UnitsInContext=None)
    length_unit = f.createIfcSIUnit(None, "LENGTHUNIT", "MILLI", "METRE")
    area_unit = f.createIfcSIUnit(None, "AREAUNIT", None, "SQUARE_METRE")
    vol_unit = f.createIfcSIUnit(None, "VOLUMEUNIT", None, "CUBIC_METRE")
    units = f.createIfcUnitAssignment([length_unit, area_unit, vol_unit])
    proj.UnitsInContext = units

    ctx = f.createIfcGeometricRepresentationContext(
        None, "Model", 3, 1.0e-5,
        f.createIfcAxis2Placement3D(m.pt(0.0, 0.0, 0.0), m.dir3(0, 0, 1), m.dir3(1, 0, 0)),
        m.dir2(0, 1))
    m._ctx = ctx
    body = f.createIfcGeometricRepresentationSubContext(
        "Body", "Model", None, None, None, None, ctx, None, "MODEL_VIEW", None)
    m._body = body
    m._ctx = body
    proj.RepresentationContexts = [ctx]
    proj.UnitsInContext = units

    site = f.createIfcSite(GlobalId=m.guid(), Name="Site",
                           ObjectPlacement=None, Representation=None)
    bldg = f.createIfcBuilding(GlobalId=m.guid(), Name="Data Hall",
                               ObjectPlacement=None, Representation=None)
    storey = f.createIfcBuildingStorey(GlobalId=m.guid(), Name="Level 0",
                                       ObjectPlacement=None, Representation=None,
                                       Elevation=0.0)
    f.createIfcRelAggregates(m.guid(), None, None, None, proj, [site])
    f.createIfcRelAggregates(m.guid(), None, None, None, site, [bldg])
    f.createIfcRelAggregates(m.guid(), None, None, None, bldg, [storey])

    storey_placement = f.createIfcLocalPlacement(
        None, f.createIfcAxis2Placement3D(m.pt(0.0, 0.0, 0.0), m.dir3(0, 0, 1), m.dir3(1, 0, 0)))
    m._storey_placement = storey_placement
    storey.ObjectPlacement = storey_placement

    # storey containment list
    contained = []

    def place(el, x, y, z, rot=0.0):
        el.ObjectPlacement = m.placement(x, y, z, rot)
        contained.append(el)

    # --- shell: structural slab, ceiling slab, 4 walls -----------------
    slab = f.createIfcSlab(GlobalId=m.guid(), Name="Floor slab",
                           ObjectType="Slab", PredefinedType="FLOOR")
    # structural slab: top at -900 (PLENUM 865 below the -35 access panel)
    slab.Representation = m.shape(
        m.box(ROOM_X, ROOM_Y, STRUCT_T, 0, 0, SLAB_TOP - STRUCT_T))
    place(slab, 0, 0, 0)

    ceil = f.createIfcSlab(GlobalId=m.guid(), Name="Ceiling slab",
                           ObjectType="Ceiling", PredefinedType="ROOF")
    # underside of structure at +3600
    ceil.Representation = m.shape(
        m.box(ROOM_X, ROOM_Y, 200.0, 0, 0, SOFFIT_Z))
    place(ceil, 0, 0, 0)

    # walls: 200 thick, from top of structural slab to soffit
    walls = [
        ("South wall", 0, 0, ROOM_X, 200),
        ("North wall", 0, ROOM_Y - 200, ROOM_X, 200),
        ("West wall", 0, 200, 200, ROOM_Y - 400),
        ("East wall", ROOM_X - 200, 200, 200, ROOM_Y - 400),
    ]
    for nm, x, y, sx, sy in walls:
        w = f.createIfcWall(GlobalId=m.guid(), Name=nm, ObjectType="Wall",
                            PredefinedType="STANDARD")
        w.Representation = m.shape(
            m.box(sx, sy, SOFFIT_Z - SLAB_TOP, 0, 0, SLAB_TOP))
        place(w, x, y, 0)

    # --- raised access floor: 900 void, 865 plenum, 35 panel ------------
    # plenum void object (0 .. -900) and 35 mm panel (0 .. -35)
    pln = f.createIfcBuildingElementProxy(
        GlobalId=m.guid(), Name="Underfloor plenum", ObjectType="Plenum")
    pln.Representation = m.shape(
        m.box(ROOM_X - 400, ROOM_Y - 400, PLENUM_H, 200, 200, SLAB_TOP))
    place(pln, 0, 0, 0)
    afl = f.createIfcBuildingElementProxy(
        GlobalId=m.guid(), Name="Access floor", ObjectType="AccessFloor")
    afl.Representation = m.shape(
        m.box(ROOM_X - 400, ROOM_Y - 400, FLOOR_TILE_T, 200, 200, -FLOOR_TILE_T))
    place(afl, 0, 0, 0)
    m.add_pset(afl, "Pset_DCM_AccessFloor", [
        ("Height", RAISED_FLOOR, "IfcReal"),
        ("TileSize", 600.0, "IfcReal"),
        ("PanelThickness", FLOOR_TILE_T, "IfcReal"),
        ("Plenum", PLENUM_H, "IfcReal"),
    ])

    # --- structural columns ---------------------------------------------
    # 450 x 450, full height: from top of structural slab to soffit
    for (cx, cy) in COLUMNS:
        c = f.createIfcColumn(GlobalId=m.guid(), Name="Column",
                              ObjectType="Column", PredefinedType="COLUMN")
        c.Representation = m.shape(
            m.box(COL_SIZE, COL_SIZE, SOFFIT_Z - SLAB_TOP,
                  -COL_SIZE / 2, -COL_SIZE / 2, SLAB_TOP))
        place(c, cx, cy, 0)

    # --- racks: bay sequence per row (A-601), C1 600 / N1 800 ----------
    rack_count = 0
    row_spans = []
    all_crah = []          # (cx, cy, cw, cd)
    for iy, ry in enumerate(ROW_Y):
        racks, cu_list, (rx0, rx1) = _seq_layout(ROW_NAMES[iy])
        for (x0, w, rtype) in racks:
            el = f.createIfcFurniture(GlobalId=m.guid(), Name="Rack",
                                      ObjectType="Rack", PredefinedType="USERDEFINED")
            el.Representation = m.shape(
                m.box(w, RACK_DEPTH, RACK_HEIGHT, -w / 2, -RACK_DEPTH / 2, 0))
            place(el, x0 + w / 2, ry, 0.0, FACING[iy])
            m.add_pset(el, "Pset_DCM_Rack", [
                ("RowIndex", iy, "IfcInteger"),
                ("RackIndex", rack_count, "IfcInteger"),
                ("Row", ROW_NAMES[iy], "IfcLabel"),
                ("Type", rtype, "IfcLabel"),
                ("Height", RACK_HEIGHT, "IfcReal"),
                ("Depth", RACK_DEPTH, "IfcReal"),
                ("Width", w, "IfcReal"),
            ])
            rack_count += 1
        for (cx, cw) in cu_list:
            all_crah.append((cx + cw / 2.0, ry, cw, INROW_CRAH_D))
        row_spans.append((rx0, rx1))

    # --- CRAHs: 18 in-row (600 x 1200) + 4 perimeter (1200 x 900) ------
    for (cx, cy, cw, cd) in all_crah:
        el = f.createIfcBuildingElementProxy(
            GlobalId=m.guid(), Name="CRAH", ObjectType="CRAH")
        el.Representation = m.shape(m.box(cw, cd, CRAH_H, -cw / 2, -cd / 2, 0))
        place(el, cx, cy, 0.0)
        m.add_pset(el, "Pset_DCM_CRAH", [
            ("Height", CRAH_H, "IfcReal"),
            ("Width", cw, "IfcReal"),
            ("Depth", cd, "IfcReal"),
            ("Type", "InRow", "IfcLabel"),
        ])
    for (px, py) in PERIM_CRAH:
        el = f.createIfcBuildingElementProxy(
            GlobalId=m.guid(), Name="CRAH", ObjectType="CRAH")
        el.Representation = m.shape(
            m.box(PERIM_CRAH_W, PERIM_CRAH_D, CRAH_H,
                  -PERIM_CRAH_W / 2, -PERIM_CRAH_D / 2, 0))
        place(el, px + PERIM_CRAH_W / 2, py + PERIM_CRAH_D / 2, 0.0)
        m.add_pset(el, "Pset_DCM_CRAH", [
            ("Height", CRAH_H, "IfcReal"),
            ("Width", PERIM_CRAH_W, "IfcReal"),
            ("Depth", PERIM_CRAH_D, "IfcReal"),
            ("Type", "Perimeter", "IfcLabel"),
        ])

    # --- PDUs: 762 x 813, 1959 high ------------------------------------
    for (px, py) in PDUS:
        el = f.createIfcBuildingElementProxy(
            GlobalId=m.guid(), Name="PDU", ObjectType="PDU")
        el.Representation = m.shape(m.box(PDU_W, PDU_D, PDU_H,
                                          -PDU_W / 2, -PDU_D / 2, 0))
        place(el, px + PDU_W / 2, py + PDU_D / 2, 0.0)
        m.add_pset(el, "Pset_DCM_PDU", [
            ("Height", PDU_H, "IfcReal"),
            ("Width", PDU_W, "IfcReal"),
            ("Depth", PDU_D, "IfcReal"),
            ("DedicatedSpace", PDU_DEDICATED, "IfcReal"),
        ])

    # --- containment: roof strip over each rack row ---------------------
    # 1400 wide, soffit at +2000, 55.5 thick (A-301 detail 3)
    for iy, ry in enumerate(ROW_Y):
        (rx0, rx1) = row_spans[iy]
        # cut the roof strip around columns that pass through it
        cuts = []
        for (cx, cy) in COLUMNS:
            if abs(cy - ry) < CONTAIN_W / 2.0:
                cuts.append((cx - COL_SIZE / 2.0 - 20.0,
                             cx + COL_SIZE / 2.0 + 20.0))
        cuts.sort()
        pieces = []
        cur = rx0
        for (c0, c1) in cuts:
            if c0 > cur:
                pieces.append((cur, min(c0, rx1)))
            cur = max(cur, c1)
        if cur < rx1:
            pieces.append((cur, rx1))
        for (p0, p1) in pieces:
            if p1 - p0 < 50.0:
                continue
            el = f.createIfcBuildingElementProxy(
                GlobalId=m.guid(), Name="Containment roof",
                ObjectType="ContainmentRoof")
            el.Representation = m.shape(
                m.box(p1 - p0, CONTAIN_W, CONTAIN_ROOF_T, 0, -CONTAIN_W / 2, 0))
            place(el, p0, ry, CONTAIN_ROOF_Z)

    # --- sprinkler heads ------------------------------------------------
    for (sx, sy) in SPRINKLERS:
        el = f.createIfcBuildingElementProxy(
            GlobalId=m.guid(), Name="Sprinkler head",
            ObjectType="SprinklerHead")
        el.Representation = m.shape(
            m.box(80.0, 80.0, 150.0, -40.0, -40.0, 0))
        place(el, sx, sy, SPRINKLER_DEFLECT_Z)
        m.add_pset(el, "Pset_DCM_Sprinkler", [
            ("DeflectorZ", SPRINKLER_DEFLECT_Z, "IfcReal"),
            ("DeflectorDiameter", 80.0, "IfcReal"),
            ("Class", "Ceiling", "IfcLabel"),
        ])
    for (sx, sy) in IN_AISLE_SPRINKLERS:
        el = f.createIfcBuildingElementProxy(
            GlobalId=m.guid(), Name="Sprinkler head (in-aisle)",
            ObjectType="SprinklerHead")
        el.Representation = m.shape(
            m.box(80.0, 80.0, CONTAIN_ROOF_Z - IN_AISLE_DEFLECT_Z,
                  -40.0, -40.0, 0))
        place(el, sx, sy, IN_AISLE_DEFLECT_Z)
        m.add_pset(el, "Pset_DCM_Sprinkler", [
            ("DeflectorZ", IN_AISLE_DEFLECT_Z, "IfcReal"),
            ("DeflectorDiameter", 80.0, "IfcReal"),
            ("Class", "InAisle", "IfcLabel"),
        ])

    # --- overhead services ----------------------------------------------
    # Overhead pathway zone 2600..3115 (A-602): clear height 2600 below,
    # sprinkler standoff 460 below the deflector plane 3575 above.
    # CHW-1 sits on the aisle centre line at 2765..2930 (above the tray);
    # the tray runs on the aisle centre line at 2600..2727 and the busway
    # on the aisle centre line shifted south by 300 clear of the tray at
    # 2600..2747 (300 separation on the y axis).
    RUN_YS = [4413.5, 9854.0, 15275.0]      # aisle centre lines
    CHW_SOUTH_Y = 1500.0
    X_CONN_CHW = 1500.0
    X_CONN_BUS = 700.0
    XA = 20200.0         # tray connector, aisle 1 -> aisle 2 (east)
    XB = 23000.0         # tray connector, aisle 2 -> aisle 3 (east)
    BUS_Y_OFF = -(TRAY_W / 2.0 + TRAY_BUSWAY_SEP + BUSWAY_W / 2.0)
    T_END = 19800.0
    CHW_END = 26200.0

    def seg_box(el, x0, y0, x1, y1, z_bot, w, h):
        if abs(y1 - y0) < 1.0:
            xs, ys = min(x0, x1), y0 - w / 2.0
            sx, sy = abs(x1 - x0), w
        else:
            xs, ys = x0 - w / 2.0, min(y0, y1)
            sx, sy = w, abs(y1 - y0)
        el.Representation = m.shape(m.box(sx, sy, h, xs, ys, z_bot))

    def add_seg(name, x0, y0, x1, y1, z_bot, w, h, obj_type, pset):
        if obj_type == "CHWPipe":
            el = f.createIfcPipeSegment(GlobalId=m.guid(), Name=name,
                                        ObjectType=obj_type,
                                        PredefinedType="RIGIDSEGMENT")
        elif obj_type == "Busway":
            el = f.createIfcCableSegment(GlobalId=m.guid(), Name=name,
                                         ObjectType=obj_type,
                                         PredefinedType="BUSBARSEGMENT")
        elif obj_type == "CableTray":
            el = f.createIfcCableCarrierSegment(GlobalId=m.guid(), Name=name,
                                                ObjectType=obj_type,
                                                PredefinedType="CABLETRAYSEGMENT")
        else:
            el = f.createIfcBuildingElementProxy(
                GlobalId=m.guid(), Name=name, ObjectType=obj_type)
        seg_box(el, x0, y0, x1, y1, z_bot, w, h)
        place(el, 0.0, 0.0, 0.0)
        m.add_pset(el, pset[0], pset[1])
        m.add_pset(el, "Pset_DCM_Identity", [
            ("Category", obj_type, "IfcLabel"),
            ("ObjectType", obj_type, "IfcLabel"),
            ("Name", name, "IfcLabel"),
        ])
        m.add_pset(el, "Pset_DCM_Elevation", [
            ("BottomElevation", z_bot, "IfcReal"),
            ("TopElevation", z_bot + h, "IfcReal"),
            ("Tier", z_bot, "IfcReal"),
        ])
        m.add_pset(el, "Pset_DCM_Routing", [
            ("Service", obj_type, "IfcLabel"),
            ("Width", w, "IfcReal"),
            ("Height", h, "IfcReal"),
            ("BottomElevation", z_bot, "IfcReal"),
            ("TopElevation", z_bot + h, "IfcReal"),
            ("Clears2600", True, "IfcBoolean"),
            ("PathwayZoneTop", 3115.0, "IfcReal"),
        ])
        return el

    chw_pset = ("Pset_DCM_CHW", [("Diameter", CHW_OD, "IfcReal"),
                                 ("Insulation", CHW_INSUL, "IfcReal"),
                                 ("Tag", "CHW-1", "IfcLabel")])
    bus_pset = ("Pset_DCM_Busway", [("Width", BUSWAY_W, "IfcReal"),
                                    ("Height", BUSWAY_H, "IfcReal"),
                                    ("Tag", "BW-1", "IfcLabel")])
    tray_pset = ("Pset_DCM_Tray", [("Width", TRAY_W, "IfcReal"),
                                   ("Height", TRAY_H, "IfcReal"),
                                   ("Tag", "CT-1", "IfcLabel")])

    # --- CHW: west connector on the aisle centre line, three aisle runs,
    # south run to the perimeter CRAHs and a west-wall entry spur.
    cw = CHW_W / 2.0
    chw_segs = [("CHW connector", X_CONN_CHW, CHW_SOUTH_Y,
                 X_CONN_CHW, RUN_YS[-1]),
                ("CHW south run", X_CONN_CHW, CHW_SOUTH_Y,
                 CHW_END, CHW_SOUTH_Y),
                ("CHW entry", ENTRY_X, ENTRY_Y,
                 X_CONN_CHW - cw, ENTRY_Y)]
    for i, ry in enumerate(RUN_YS):
        chw_segs.append((f"CHW run {i+1}", X_CONN_CHW + cw, ry, T_END, ry))
    for (nm, x0, y0, x1, y1) in chw_segs:
        add_seg(nm, x0, y0, x1, y1, Z_CHW, CHW_W, CHW_W, "CHWPipe", chw_pset)

    # --- Busway: west connector (x = X_CONN_BUS), three aisle runs ending
    # clear of the tray's east connectors, west-wall entry spur.
    bw = BUSWAY_W / 2.0
    by = [ry + BUS_Y_OFF for ry in RUN_YS]
    bus_segs = [("Busway connector", X_CONN_BUS, by[0], X_CONN_BUS, by[-1]),
                ("Busway entry", ENTRY_X, ENTRY_Y,
                 X_CONN_BUS - bw, ENTRY_Y),
                ("Busway run 1", X_CONN_BUS + bw, by[0], T_END, by[0]),
                ("Busway run 2", X_CONN_BUS + bw, by[1], XA - TRAY_W/2.0, by[1]),
                ("Busway run 3", X_CONN_BUS + bw, by[2], XB - TRAY_W/2.0, by[2])]
    for (nm, x0, y0, x1, y1) in bus_segs:
        add_seg(nm, x0, y0, x1, y1, Z_BUSWAY, BUSWAY_W, BUSWAY_H,
                "Busway", bus_pset)

    # --- Cable tray: three aisle runs on the aisle centre line, linked by
    # two east connectors (aisle 1..2 at XA, aisle 2..3 at XB) clear of
    # the busway runs; a south run along y 1500 and a west strip to the
    # west-wall entry (the tray is entered from the west wall as drawn).
    hw = TRAY_W / 2.0
    tray_segs = [
        ("Cable tray connector A", XA, RUN_YS[0] + hw, XA, RUN_YS[1] - hw),
        ("Cable tray connector B", XB, RUN_YS[1] + hw, XB, RUN_YS[2] - hw),
        ("Cable tray run 1", 800.0, RUN_YS[0], XA + hw, RUN_YS[0]),
        ("Cable tray run 2", 800.0, RUN_YS[1], XB + hw, RUN_YS[1]),
        ("Cable tray run 3", 800.0, RUN_YS[2], XB + hw, RUN_YS[2]),
        ("Cable tray west strip", 0.0 + hw, CHW_SOUTH_Y + hw, 0.0 + hw, ENTRY_Y),
        ("Cable tray south run", 0.0 + hw, CHW_SOUTH_Y, XA + hw, CHW_SOUTH_Y),
        ("Cable tray south riser", XA, CHW_SOUTH_Y + hw, XA, RUN_YS[0] - hw),
    ]
    for (nm, x0, y0, x1, y1) in tray_segs:
        add_seg(nm, x0, y0, x1, y1, Z_TRAY, TRAY_W, TRAY_H,
                "CableTray", tray_pset)

    # Hangers/supports at ~1200 mm spacing (diagnostic only): each service
    # hangs from the soffit, offset so the vertical hangers miss the other
    # services.
    _hanger_pos = set()
    def add_hangers(points, z_bot):
        for hx, hy in points:
            key = (round(hx / 50.0), round(hy / 50.0), round(z_bot))
            if key in _hanger_pos:
                continue
            _hanger_pos.add(key)
            el = f.createIfcBuildingElementProxy(
                GlobalId=m.guid(), Name="Hanger", ObjectType="Hanger")
            el.Representation = m.shape(
                m.box(40.0, 40.0, SOFFIT_Z - z_bot, -20.0, -20.0, z_bot))
            place(el, hx, hy, 0.0)

    def hanger_line(x0, y0, x1, y1, z_bot, step=1200.0):
        L = abs(x1 - x0) + abs(y1 - y0)
        n = max(1, int(L // step))
        return [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n)
                for k in range(n + 1)]

    hp = []
    for ry in RUN_YS:
        hp += hanger_line(1000.0, ry + 300.0, T_END, ry + 300.0, 0)
    hp += hanger_line(hw, CHW_SOUTH_Y + 300.0, XA, CHW_SOUTH_Y + 300.0, 0)
    add_hangers(hp, Z_TRAY + TRAY_H)
    hp = []
    for ry in by:
        hp += hanger_line(900.0, ry, T_END, ry, 0)
    add_hangers(hp, Z_BUSWAY + BUSWAY_H)
    hp = []
    for ry in RUN_YS:
        hp += hanger_line(1000.0, ry, T_END, ry, 0)
    hp += hanger_line(X_CONN_CHW, CHW_SOUTH_Y, X_CONN_CHW, RUN_YS[-1], 0)
    hp += hanger_line(300.0, ENTRY_Y, X_CONN_CHW, ENTRY_Y, 0)
    add_hangers(hp, Z_CHW + CHW_W)

    return m, storey, contained


def main():
    m, storey, contained = build()
    m.f.createIfcRelContainedInSpatialStructure(
        m.guid(), None, None, None, contained, storey)
    m.f.write(OUT_PATH)
    print("wrote", OUT_PATH)


if __name__ == "__main__":
    main()
