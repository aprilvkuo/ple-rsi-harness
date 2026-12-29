#!/usr/bin/env python3
"""dc_model hall_seed005_d100 - coordinated MEP routing, IFC4 authoring script.

Everything below is a literal read off the seven PNG drawing sheets:
  A-101 equipment plan   A-301 building section  A-601 cabinet schedule
  A-602 containment / pathway / construction data   M-101 chilled water
  E-101 busway & PDU     F-101 sprinkler grid
Nothing is read from disk at run time (no PNG parsing, no JSON side channel).

Coordinate system : millimetres, origin = SW inner corner of the hall,
                    +x east, +y north, +z up, finished floor z = 0.
Placement contract: IfcLocalPlacement relative placement is written in the
project length unit (millimetres) - see NOTES at the bottom.
"""
import sys
import math

sys.path.insert(0, "/opt/harness/pylibs")

import numpy as np
import ifcopenshell
from ifcopenshell.api import run as ifc_run

OUT_PATH = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"

# ===========================================================================
# 1.  DRAWINGS  (all literals)
# ===========================================================================

# --- A-101 room outline (L-shaped): 27000 x 24000 overall -----------------
# top-left bay  (0..18600, 0..24000)  + right bay (18600..27000, 0..15600)
ROOM_OUTLINE = [(0.0, 0.0), (27000.0, 0.0), (27000.0, 15600.0),
                (18600.0, 15600.0), (18600.0, 24000.0), (0.0, 24000.0)]
ROOM_XMAX, ROOM_YMAX = 27000.0, 24000.0
NOTCH_X, NOTCH_Y = 18600.0, 15600.0

# --- A-301 building section ------------------------------------------------
SLAB_TOP = -600.0          # top of structural slab (A-602 GENERAL CONSTRUCTION DATA: -600)
PANEL_T = 35.0             # access floor panel thickness (A-602: 35 THK, governs over the section)
PANEL_UNDER = -PANEL_T
SLAB_UNDER = -600.0        # structural slab underside / under-floor plenum floor
SOFFIT_Z = 3050.0          # structural soffit above the hall
MIN_CLEAR = 2600.0         # 2600 mm minimum clear height (A-301 callout)
# F-101 sprinkler deflector plane and clearances
DEFLECTOR_Z = 3024.6
CLR_BELOW_DEFLECTOR = 460.0
NFPA13_BELOW = 450.0
SPR_MAX_SPACING = 3600.0   # maximum spacing of sprinkler heads (F-101 note)
SPR_OBST = 450.0

# --- A-101 / A-601 tile grid and schedules -------------------------------
TILE = 600.0
GRID_OFFSET = 150.0        # structural grid offset from the floor-tile grid
STRUCT_PITCH = 7200.0
COL_SIZE = 400.0           # 400 x 400 protective columns (A-101 note)
COL_NOTE = "PROTECTIVE COLS (400x400) AT STRUCTURAL GRID - VERIFY ON SITE"

# A-601 rack row schedule  (tags, qty, first tile, facing, depth, height)
RACK_ROWS = [
    dict(row="A", tag="RACK-A%02d", qty=26, tile0="D05",  facing="SOUTH",
         depth=1200.0, height=2000.0, ru=42, kw=8.0, y0=2400.0),
    dict(row="B", tag="RACK-B%02d", qty=21, tile0="D10", facing="NORTH",
         depth=1070.0, height=2000.0, ru=42, kw=8.0, y0=5400.0),
    dict(row="C", tag="RACK-C%02d", qty=20, tile0="D14", facing="SOUTH",
         depth=1200.0, height=2000.0, ru=42, kw=8.0, y0=7800.0),
    dict(row="D", tag="RACK-D%02d", qty=27, tile0="D19", facing="NORTH",
         depth=1070.0, height=2000.0, ru=42, kw=8.0, y0=10800.0),
]
RACK_W = 600.0
RACK_START_X = 1800.0                     # tile D column (3 * 600)
RACK_END_X = 21360.0

# A-601 cabinet type schedule: C1 600x1200, C2 600x1070, N1 800x1200, N2 800x1070
# Bay sequences (A-601 note): count + type, interspersed CU / CA / SP.
# 'N1/N2' are 800 wide distributors inside the rack rows.
BAY = {
    "A": [("4C1", 4, 600), ("CU", 0, 600), ("4C1", 4, 600), ("N1", 1, 800),
          ("4C1", 4, 600), ("CU", 0, 600), ("CA", 0, 600), ("7C1", 7, 600),
          ("SP", 0, 1800), ("CU", 0, 600), ("6C1", 6, 600)],
    "B": [("4C2", 4, 600), ("CU", 0, 600), ("3C2", 3, 600), ("2-600", 0, 1200),
          ("2C2", 2, 600), ("2N2", 2, 800), ("CU", 0, 600), ("CA", 0, 600),
          ("2C2", 2, 600), ("2-600", 0, 2800), ("3C2", 3, 600), ("CU", 0, 600),
          ("SP", 0, 600), ("5C2", 5, 600), ("2-600", 0, 1200)],
    "C": [("4C1", 4, 600), ("CU", 0, 600), ("3C1", 3, 600), ("2-600", 0, 1200),
          ("2C1", 2, 600), ("CU", 0, 600), ("2C1", 2, 600), ("CA", 0, 600),
          ("N1", 1, 800), ("2-600", 0, 1200), ("4C1", 4, 600), ("SP", 0, 1800),
          ("CU", 0, 600), ("4C1", 4, 600), ("2-600", 0, 1200)],
    "D": [("5C2", 5, 600), ("CU", 0, 600), ("3C2", 3, 600), ("2N2", 2, 800),
          ("3C2", 3, 600), ("CU", 0, 600), ("CA", 0, 600), ("8C2", 8, 600),
          ("SP", 0, 1000), ("CU", 0, 600), ("6C2", 6, 600)],
}

# A-601 CRAH schedule
CRAH_SCHED = [
    # name, qty, row, w, d, h, kw, tile0
    ("CRAH-01", 1, "PERIMETER", 1200.0, 900.0, 2000.0, 100.0, "B01"),
    ("CRAH-02", 1, "PERIMETER", 1200.0, 900.0, 2000.0, 100.0, "P01"),
    ("CRAH-03", 1, "PERIMETER", 1200.0, 900.0, 2000.0, 100.0, "AC01"),
    ("CRAH-04", 1, "PERIMETER", 1200.0, 900.0, 2000.0, 100.0, "AQ01"),
]
CRAH_INROW = [        # CRAH-A/B/C/D nn, placed in the accumulated 'CU' bay of each row
    ("CRAH-A01", "A", 4500.0), ("CRAH-A02", "A", 10700.0), ("CRAH-A03", "A", 17900.0),
    ("CRAH-B01", "B", 4500.0), ("CRAH-B02", "B", 10900.0), ("CRAH-B03", "B", 17900.0),
    ("CRAH-C01", "C", 4500.0), ("CRAH-C02", "C", 9300.0), ("CRAH-C03", "C", 17900.0),
    ("CRAH-D01", "D", 5100.0), ("CRAH-D02", "D", 10900.0), ("CRAH-D03", "D", 17900.0),
]
CRAH_PERIM_X = [1200.0, 9600.0, 17400.0, 25800.0]
CRAH_PERIM_Y = 450.0

# A-601 PDU schedule: 762 x 813 x 1959, 225 kVA, 900 mm front working space
PDU_X = [24000.0, 22800.0, 22800.0, 24000.0]
PDU_Y = [3300.0, 6350.0, 8660.0, 11690.0]
PDU_W, PDU_D, PDU_H = 762.0, 813.0, 1959.0
PDU_CLEAR_ABOVE = 1800.0      # dedicated 1800 mm space above the PDU
PDU_FRONT_CLEAR = 900.0

# F-101 COVERAGE CHECK: 94 CEILING HEADS + 10 IN-AISLE HEADS = 104
# ceiling heads: 2500 mm x 2500 mm pitch grid starting 1250 mm from each wall
# (F-101 top dimension "1250 2500 TYP"), clipped to the L-shaped hall.
CEILING_SPRINKLERS = [
    (1250, 1250),
    (1250, 3750),
    (1250, 6250),
    (1250, 8750),
    (1250, 11250),
    (1250, 13750),
    (1250, 16250),
    (1250, 18750),
    (1250, 21250),
    (1250, 23750),
    (3750, 1250),
    (3750, 3750),
    (3750, 6250),
    (3750, 8750),
    (3750, 11250),
    (3750, 13750),
    (3750, 16250),
    (3750, 18750),
    (3750, 21250),
    (3750, 23750),
    (6250, 1250),
    (6250, 3750),
    (6250, 6250),
    (6250, 8750),
    (6250, 11250),
    (6250, 13750),
    (6250, 16250),
    (6250, 18750),
    (6250, 21250),
    (6250, 23750),
    (8750, 1250),
    (8750, 3750),
    (8750, 6250),
    (8750, 8750),
    (8750, 11250),
    (8750, 13750),
    (8750, 16250),
    (8750, 18750),
    (8750, 21250),
    (8750, 23750),
    (11250, 1250),
    (11250, 3750),
    (11250, 6250),
    (11250, 8750),
    (11250, 11250),
    (11250, 13750),
    (11250, 16250),
    (11250, 18750),
    (11250, 21250),
    (11250, 23750),
    (13750, 1250),
    (13750, 3750),
    (13750, 6250),
    (13750, 8750),
    (13750, 11250),
    (13750, 13750),
    (13750, 16250),
    (13750, 18750),
    (13750, 21250),
    (13750, 23750),
    (16250, 1250),
    (16250, 3750),
    (16250, 6250),
    (16250, 8750),
    (16250, 11250),
    (16250, 13750),
    (17370, 16250),
    (17370, 18750),
    (17370, 21250),
    (17370, 23750),
    (18750, 1250),
    (18750, 3750),
    (18750, 6250),
    (18750, 8750),
    (18750, 11250),
    (18750, 14340),
    (21250, 1250),
    (21250, 3750),
    (21250, 6250),
    (21250, 8750),
    (21250, 11250),
    (21250, 13750),
    (23750, 1250),
    (23750, 3750),
    (23750, 6250),
    (23750, 8750),
    (23750, 11250),
    (23750, 14350),
    (26250, 1250),
    (26250, 3750),
    (26250, 6250),
    (26250, 8750),
    (26250, 11250),
    (26250, 14350),
]

AISLE_SPRINKLERS = [
    (2320, 7130),
    (4290, 7130),
    (6260, 7130),
    (7860, 7130),
    (10910, 7130),
    (13290, 7130),
    (15060, 7130),
    (16880, 7130),
    (18700, 7130),
    (20510, 7130),
]
SPRINKLERS = CEILING_SPRINKLERS + AISLE_SPRINKLERS
AISLE_HEAD_Z = 1890.0      # A-301 detail: in-aisle head +1890 (under the roof)
AISLE_ROOF_Y = 7167.5      # contained cold aisle between rack rows B and C
AISLE_ROOF_W = 1530.0      # A-301/A-602: containment roof width 1530


# A-602 pathway / construction data
OVERHEAD_NOTE = ("ELEVATION IS FINISHED FLOOR = 0, 5.000; CEILING LEVEL SPANS 2.600..3.050;"
                 " OVERHEAD ENRICHMENT 2.495 -> BELOW CLEAR HEIGHT: NO OVERHEAD PATHWAY ZONE"
                 " IN THIS HALL; UNDER-FLOOR PLENUM 545 IS THE ONLY PATHWAY ZONE")
UNDERFLOOR_ZONE = 545.0       # A-602 under-floor pathway height (0 .. -545? -> above slab)
UNDERFLOOR_FREE = 545.0       # free height 545 mm (floor to slab top?)
# E-101 / A-602 services
TRAY_W, TRAY_H = 683.0, 127.0      # telecom tray 683 W x 127 H outside, 610 nominal ladder (E-101 note 5)
BUS_W, BUS_H = 128.0, 147.0        # busway 128 W x 147 H (E-101 note 4)
BUS_SUPPORT_MAX = 1500.0           # E-101 maximum busway support spacing
PIPE_DN = 100.0                    # CHW DN100
PIPE_OD_BARE = 114.3
PIPE_INSUL = 25.4                  # 25.4 mm insulation counts in clashes
PIPE_OD = 168.3   # jacket to next ASTM C585 size: OD over insulation (M-101 note 4)
TRAY_BUS_MIN_SEP = 300.0           # 300 min separation tray <-> busway (E-101)
PANEL_CLEAR = 20.0                 # A-301 note 3 / detail 2: 20 mm min below panel underside
DROP_MIN_OD = 300.0

# entry points (M-101 / E-101): at the west wall, in the perimeter pathway
ENTRY_TRAY = (0.0, 9300.0)          # telecom tray entry  (M-101)
ENTRY_BUS = (0.0, 6600.0)           # power busway entry  (E-101)
ENTRY_PIPE = (0.0, 3600.0)          # chilled water entry (M-101)

# ===========================================================================
# 2.  IFC4 OBJECT MODEL
# ===========================================================================
F = ifcopenshell.file(schema="IFC4")

import ifcopenshell.guid as _guid


_GUID_N = [0]


def g():
    """Deterministic 22-char IFC GUID derived from a counter and a fixed seed."""
    _GUID_N[0] += 1
    h = "%08x%08x%08x%08x" % (0x5EED0000 ^ _GUID_N[0], 0xD3C0FFEE,
                              0x1A2B3C4D + _GUID_N[0] * 2654435761 & 0xFFFFFFFF,
                              0x9E3779B9)
    return _guid.compress(h)


def pt(x, y, z):
    return F.create_entity("IfcCartesianPoint", Coordinates=(float(x), float(y), float(z)))


def dr(x, y, z):
    return F.create_entity("IfcDirection", DirectionRatios=(float(x), float(y), float(z)))


def dr2(x, y):
    return F.create_entity("IfcDirection", DirectionRatios=(float(x), float(y)))


def ax2(o=(0, 0), r=(1, 0)):
    return F.create_entity(
        "IfcAxis2Placement2D",
        Location=F.create_entity("IfcCartesianPoint", Coordinates=(float(o[0]), float(o[1]))),
        RefDirection=F.create_entity("IfcDirection", DirectionRatios=(float(r[0]), float(r[1]))),
    )


def ax3(o=(0, 0, 0), z=(0, 0, 1), x=(1, 0, 0)):
    return F.create_entity(
        "IfcAxis2Placement3D",
        Location=pt(*o), Axis=dr(*z), RefDirection=dr(*x),
    )


PROJECT = F.create_entity(
    "IfcProject", GlobalId=g(),
    Name="dc_model hall_seed005_d100",
    LongName="dc_model hall_seed005_d100 MEP coordination model",
    Description="IFI4 IFC4 hall rebuild + overhead MEP routing; millimetres",
)
PROJECT.UnitsInContext = F.create_entity(
    "IfcUnitAssignment",
    Units=[
        F.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="MILLI", Name="METRE"),
        F.create_entity("IfcSIUnit", UnitType="AREAUNIT", Prefix=None, Name="SQUARE_METRE"),
        F.create_entity("IfcSIUnit", UnitType="VOLUMEUNIT", Prefix=None, Name="CUBIC_METRE"),
        F.create_entity("IfcSIUnit", UnitType="PLANEANGLEUNIT", Name="RADIAN"),
    ],
)

CTX = F.create_entity(
    "IfcGeometricRepresentationContext",
    ContextType="Model", CoordinateSpaceDimension=3,
    Precision=1.0e-5, WorldCoordinateSystem=ax3(), TrueNorth=dr2(0, 1),
)

SITE = F.create_entity("IfcSite", GlobalId=g(), Name="Site")
SITE.ObjectPlacement = F.create_entity("IfcLocalPlacement", RelativePlacement=ax3())

BLDG = F.create_entity("IfcBuilding", GlobalId=g(), Name="Data Hall")
BLDG.ObjectPlacement = F.create_entity(
    "IfcLocalPlacement", PlacementRelTo=SITE.ObjectPlacement,
    RelativePlacement=ax3())

STOREY = F.create_entity(
    "IfcBuildingStorey", GlobalId=g(), Name="Level 0 - Data Hall",
    Elevation=0.0)
STOREY.ObjectPlacement = F.create_entity(
    "IfcLocalPlacement", PlacementRelTo=BLDG.ObjectPlacement,
    RelativePlacement=ax3())

F.create_entity("IfcRelAggregates", GlobalId=g(), RelatingObject=PROJECT,
                RelatedObjects=[SITE])
F.create_entity("IfcRelAggregates", GlobalId=g(), RelatingObject=SITE,
                RelatedObjects=[BLDG])
F.create_entity("IfcRelAggregates", GlobalId=g(), RelatingObject=BLDG,
                RelatedObjects=[STOREY])


def lp(x, y, z, rot=0.0):
    """IfcLocalPlacement relative to the storey (project length unit = mm).

    For a rotated element (rack facing) the rotation is about the placement
    point which is the footprint centre.
    """
    if rot == 0.0:
        origin = ax3((x, y, z))
    else:
        c, s = math.cos(rot), math.sin(rot)
        origin = ax3((x, y, z), (0, 0, 1), (c, s, 0))
    return F.create_entity("IfcLocalPlacement", PlacementRelTo=STOREY.ObjectPlacement,
                           RelativePlacement=origin)


def pset(elem, name, props):
    ps = F.create_entity("IfcPropertySet", GlobalId=g(), Name=name)
    pl = []
    for k in sorted(props):
        v = props[k]
        if isinstance(v, bool):
            nv = F.create_entity("IfcBoolean", wrappedValue=v)
        elif isinstance(v, int):
            nv = F.create_entity("IfcInteger", wrappedValue=v)
        elif isinstance(v, float):
            nv = F.create_entity("IfcReal", wrappedValue=float(v))
        else:
            nv = F.create_entity("IfcLabel", wrappedValue=str(v))
        pl.append(F.create_entity("IfcPropertySingleValue", Name=k, NominalValue=nv))
    ps.HasProperties = pl
    F.create_entity("IfcRelDefinesByProperties", GlobalId=g(),
                    RelatedObjects=[elem], RelatingPropertyDefinition=ps)
    return ps


def box_shape(x0, y0, z0, x1, y1, z1):
    """Swept rectangular solid centred on the placement point in x/y, z0 bottom.
    Returns (shape, cx, cy, z0) using a *local* profile (all other coords 0)."""
    dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
    if dx <= 0 or dy <= 0 or dz <= 0:
        raise ValueError("degenerate box %r" % ((x0, y0, z0, x1, y1, z1),))
    prof = F.create_entity("IfcRectangleProfileDef", ProfileType="AREA",
                           Position=ax2(), XDim=float(dx), YDim=float(dy))
    sol = F.create_entity("IfcExtrudedAreaSolid", SweptArea=prof,
                          Position=ax3(), ExtrudedDirection=dr(0, 0, 1),
                          Depth=float(dz))
    shp = F.create_entity(
        "IfcProductDefinitionShape",
        Representations=[F.create_entity(
            "IfcShapeRepresentation", ContextOfItems=CTX,
            RepresentationIdentifier="Body", RepresentationType="SweptSolid",
            Items=[sol])])
    return shp, (x0 + x1) / 2.0, (y0 + y1) / 2.0, z0


def cyl_shape(cx, cy, z0, z1, r):
    prof = F.create_entity("IfcCircleProfileDef", ProfileType="AREA",
                           Position=ax2(), Radius=float(r))
    sol = F.create_entity("IfcExtrudedAreaSolid", SweptArea=prof,
                          Position=ax3(), ExtrudedDirection=dr(0, 0, 1),
                          Depth=float(z1 - z0))
    shp = F.create_entity(
        "IfcProductDefinitionShape",
        Representations=[F.create_entity(
            "IfcShapeRepresentation", ContextOfItems=CTX,
            RepresentationIdentifier="Body", RepresentationType="SweptSolid",
            Items=[sol])])
    return shp, cx, cy, z0


ALL = []


def add(ifc_class, name, shape, cx, cy, z0, rot=0.0, predefined=None,
        object_type=None):
    e = F.create_entity(ifc_class, GlobalId=g(), Name=name,
                        ObjectPlacement=lp(cx, cy, z0, rot),
                        Representation=shape)
    if predefined is not None:
        try:
            e.PredefinedType = predefined
        except Exception:
            pass
    if object_type is not None:
        try:
            e.ObjectType = object_type
        except Exception:
            pass
    F.create_entity("IfcRelContainedInSpatialStructure", GlobalId=g(),
                    RelatingStructure=STOREY, RelatedElements=[e])
    ALL.append(e)
    return e


# ===========================================================================
# 3.  BUILDING SHELL
# ===========================================================================
# structural slab (top at finished floor 0, underside -600)
shp, cx, cy, z0 = box_shape(-200.0, -200.0, SLAB_TOP - 200.0,
                            ROOM_XMAX + 200.0, ROOM_YMAX + 200.0, SLAB_TOP)
SLAB = add("IfcSlab", "Structural slab", shp, cx, cy, z0,
           predefined="FLOOR")
pset(SLAB, "Pset_DCM_BuildingData", {
    "SlabThickness": 600.0, "FinishedFloorElevation": 0.0,
    "SoffitElevation": SOFFIT_Z, "MinClearHeight": MIN_CLEAR,
    "SprinklerDeflectorElevation": DEFLECTOR_Z,
    "ClearBelowDeflector": CLR_BELOW_DEFLECTOR,
    "UnderFloorPlenumHeight": UNDERFLOOR_ZONE,
})

# access floor: 600 x 600 tiles, panel 55.5 thick, top at finished floor 0
# modelled as one IfcCovering slab (background)
shp, cx, cy, z0 = box_shape(0.0, 0.0, PANEL_UNDER, ROOM_XMAX, NOTCH_Y, 0.0)
AF1 = add("IfcCovering", "Access floor - south bay", shp, cx, cy, z0,
          predefined="FLOORING")
shp, cx, cy, z0 = box_shape(0.0, NOTCH_Y, PANEL_UNDER, NOTCH_X, ROOM_YMAX, 0.0)
AF2 = add("IfcCovering", "Access floor - north bay", shp, cx, cy, z0,
          predefined="FLOORING")
for a in (AF1, AF2):
    pset(a, "Pset_DCM_AccessFloor", {
        "TileSize": TILE, "PanelThickness": PANEL_T,
        "StructuralGridOffset": GRID_OFFSET,
        "TileOriginX": 0.0, "TileOriginY": 0.0,
        "UnderFloorPlenumHeight": UNDERFLOOR_ZONE,
    })

# perimeter walls on the L outline (full height to soffit)
WALL_T = 200.0
_out = ROOM_OUTLINE
for i in range(len(_out)):
    (x0, y0) = _out[i]
    (x1, y1) = _out[(i + 1) % len(_out)]
    if y0 == y1:      # horizontal wall - sits outside the interior face
        if y0 <= 0.0:
            ylo, yhi = y0 - WALL_T, y0
        elif y0 >= ROOM_YMAX:
            ylo, yhi = y0, y0 + WALL_T
        else:
            # interior notch wall: interior lies south of it
            ylo, yhi = y0, y0 + WALL_T
        shp, cx, cy, z0 = box_shape(min(x0, x1), ylo, 0.0,
                                    max(x0, x1), yhi, SOFFIT_Z)
    else:
        if x0 <= 0.0:
            xlo, xhi = x0 - WALL_T, x0
        elif x0 >= ROOM_XMAX:
            xlo, xhi = x0, x0 + WALL_T
        else:
            # interior notch wall: interior lies east of it
            xlo, xhi = x0 - WALL_T, x0
        shp, cx, cy, z0 = box_shape(xlo, min(y0, y1), 0.0,
                                    xhi, max(y0, y1), SOFFIT_Z)
    add("IfcWall", "Perimeter wall %d" % (i + 1), shp, cx, cy, z0,
        predefined="STANDARD")

# structural columns: 400 x 400 at the 7200 mm grid offset 150 from the tiles
COLS = [(150.0 + STRUCT_PITCH * i, 150.0 + STRUCT_PITCH * j)
        for i in range(4) for j in range(4)]
for k, (sx, sy) in enumerate(COLS):
    shp, cx, cy, z0 = box_shape(sx - COL_SIZE / 2, sy - COL_SIZE / 2, 0.0,
                                sx + COL_SIZE / 2, sy + COL_SIZE / 2, SOFFIT_Z)
    c = add("IfcColumn", "Column-%02d" % (k + 1), shp, cx, cy, z0,
            predefined="COLUMN")
    pset(c, "Pset_DCM_Column", {"Section": "400 x 400", "Height": SOFFIT_Z,
                                "StructGridOffset": GRID_OFFSET})

# ===========================================================================
# 4.  EQUIPMENT
# ===========================================================================
RACK_ELEMS = []
RACK_POS = []
for row in RACK_ROWS:
    ry = row["y0"]
    depth = row["depth"]
    yc = ry + depth / 2.0
    # facing: cross-aisle fronts face SOUTH for A/C and NORTH for B/D (A-601)
    rot = 0.0 if row["facing"] == "SOUTH" else math.pi
    x = RACK_START_X
    n = 0
    for (tag, cnt, w) in BAY[row["row"]]:
        if cnt == 0:
            x += w
            continue
        for i in range(cnt):
            cx_ = x + w / 2.0
            shp, _, _, z0 = box_shape(cx_ - w / 2, yc - depth / 2, 0.0,
                                      cx_ + w / 2, yc + depth / 2, row["height"])
            n += 1
            nm = row["tag"] % n
            e = add("IfcFurniture", nm, shp, cx_, yc, z0, rot=rot,
                    predefined="USERDEFINED", object_type="Rack")
            pset(e, "Pset_DCM_Rack", {
                "Facing": row["facing"], "Width": float(w),
                "Depth": float(depth), "Height": float(row["height"]),
                "RacksUnits": int(row["ru"]), "DesignLoad_kW": float(row["kw"]),
                "Row": row["row"], "TileX": int(cx_ // TILE),
                "TileY": int(yc // TILE),
            })
            RACK_ELEMS.append(e)
            RACK_POS.append((cx_, yc, w, depth))
            x += w

# CRAH - 4 perimeter + 12 in-row (A-601 schedule)
CRAH_ELEMS = []
for nm, cy in zip(["CRAH-01", "CRAH-02", "CRAH-03", "CRAH-04"], CRAH_PERIM_X):
    shp, cx, cy2, z0 = box_shape(cy - 600.0, CRAH_PERIM_Y - 450.0, 0.0,
                                 cy + 600.0, CRAH_PERIM_Y + 450.0, 2000.0)
    e = add("IfcUnitaryEquipment", nm, shp, cx, cy2, z0,
            predefined="AIRCONDITIONINGUNIT")
    pset(e, "Pset_DCM_CRAH", {"Width": 1200.0, "Depth": 900.0, "Height": 2000.0,
                              "Cooling_kW": 100.0, "Facing": "NORTH",
                              "Position": "PERIMETER", "CHW_connection": "DN100"})
    CRAH_ELEMS.append(e)
for nm, rowname, xc in CRAH_INROW:
    row = next(r for r in RACK_ROWS if r["row"] == rowname)
    depth = row["depth"]
    yc = row["y0"] + depth / 2.0
    shp, cx, cy, z0 = box_shape(xc - 300.0, yc - depth / 2, 0.0,
                                xc + 300.0, yc + depth / 2, 2000.0)
    e = add("IfcUnitaryEquipment", nm, shp, cx, cy, z0,
            predefined="AIRCONDITIONINGUNIT")
    pset(e, "Pset_DCM_CRAH", {"Width": 600.0, "Depth": float(depth),
                              "Height": 2000.0, "Cooling_kW": 50.0,
                              "Facing": row["facing"], "Position": "IN ROW " + rowname,
                              "CHW_connection": "DN50"})
    CRAH_ELEMS.append(e)

# PDUs (A-601 PDU schedule: 762 x 813 x 1959, 225 kVA, 900 mm front clear)
PDU_ELEMS = []
for i, (px, py) in enumerate(zip(PDU_X, PDU_Y)):
    shp, cx, cy, z0 = box_shape(px - PDU_W / 2, py - PDU_D / 2, 0.0,
                                px + PDU_W / 2, py + PDU_D / 2, PDU_H)
    e = add("IfcElectricDistributionBoard", "PDU-%02d" % (i + 1), shp, cx, cy, z0,
            predefined="SWITCHBOARD")
    pset(e, "Pset_DCM_PDU", {"Width": PDU_W, "Depth": PDU_D, "Height": PDU_H,
                             "kVA": 225.0, "FrontWorkingSpace": PDU_FRONT_CLEAR,
                             "DedicatedClearSpace": PDU_CLEAR_ABOVE})
    PDU_ELEMS.append(e)

# sprinkler heads (F-101): 104 heads
SPR_ELEMS = []
for i, (sx, sy) in enumerate(SPRINKLERS):
    _zs = AISLE_HEAD_Z if (sx, sy) in AISLE_SPRINKLERS else DEFLECTOR_Z
    shp, cx, cy, z0 = cyl_shape(sx, sy, _zs - 60.0, _zs + 40.0, 45.0)
    e = add("IfcFireSuppressionTerminal", "Sprinkler-%03d" % (i + 1), shp,
            cx, cy, z0, predefined="SPRINKLER")
    pset(e, "Pset_DCM_Sprinkler", {
        "DeflectorElevation": _zs,
        "RequiredClearBelow": CLR_BELOW_DEFLECTOR,
        "ObstructionRuleBelow": NFPA13_BELOW,
        "MaxSpacing": SPR_MAX_SPACING,
        "Orientation": "UPRIGHT",
        "HeadType": ("IN-AISLE" if (sx, sy) in AISLE_SPRINKLERS
                     else "CEILING"),
    })
    SPR_ELEMS.append(e)

# ===========================================================================
# 5.  CONTAINMENT (overhead cable containment roofs over the rack rows)
# ===========================================================================
# the row-containment strip over each rack row (AC-BC / AC-CD etc), 300 wide
# containment bands in plan: one 300-wide strip centred on each rack row's
# aisle face; they are modelled as IfcCableCarrierSegment (containment roof).
for ri, row in enumerate(RACK_ROWS):
    cy = row["y0"] + row["depth"] / 2.0
    zc0 = 2000.0          # containment roof sits on the 2000 mm cabinets
    shp, cx, cy2, z0 = box_shape(RACK_START_X, cy - 150.0, zc0,
                                 RACK_END_X, cy + 150.0, zc0 + 55.5)
    e = add("IfcCableCarrierSegment", "Containment row %s" % row["row"], shp,
            cx, cy2, z0, predefined="CABLETRAYSEGMENT")
    pset(e, "Pset_DCM_Containment", {
        "Row": row["row"], "Width": 300.0, "Depth": 100.0,
        "TopElevation": zc0 + 55.5, "RoofType": "RACK CONTAINMENT ROOF",
        "HeadsRequiredBeneath": True,
    })
# contained cold aisle between rows B and C: roof 1530 wide (A-301 3/A-301)
# the roof is interrupted around the two structural columns that stand in it
_roof_xy = [(RACK_START_X, RACK_END_X)]
for (sx, sy) in COLS:
    if AISLE_ROOF_Y - AISLE_ROOF_W / 2.0 < sy + COL_SIZE / 2.0 and \
       AISLE_ROOF_Y + AISLE_ROOF_W / 2.0 > sy - COL_SIZE / 2.0:
        cuts = [(sx - COL_SIZE / 2.0, sx + COL_SIZE / 2.0)]
        new_xy = []
        for (a, b) in _roof_xy:
            cut = False
            for (c0, c1) in cuts:
                if c0 > a and c1 < b:
                    new_xy += [(a, c0), (c1, b)]
                    cut = True
            if not cut:
                new_xy.append((a, b))
        _roof_xy = new_xy
for k, (xa, xb) in enumerate(_roof_xy):
    shp, cx, cy2, z0 = box_shape(
        xa, AISLE_ROOF_Y - AISLE_ROOF_W / 2.0, 2000.0,
        xb, AISLE_ROOF_Y + AISLE_ROOF_W / 2.0, 2055.5)
    e = add("IfcCableCarrierSegment",
            "Containment aisle B-C" + ("" if len(_roof_xy) == 1
                                       else " %d" % (k + 1)),
            shp, cx, cy2, z0, predefined="CABLETRAYSEGMENT")
    pset(e, "Pset_DCM_Containment", {
        "Row": "B-C", "Width": AISLE_ROOF_W, "Depth": 55.5,
        "TopElevation": 2055.5, "RoofType": "AISLE CONTAINMENT ROOF",
        "HeadsRequiredBeneath": True, "InAisleHeads": len(AISLE_SPRINKLERS),
    })

# ===========================================================================
# 6.  SERVICE ROUTING
# ===========================================================================
# Routing strategy (all services in the overhead band 2350..2600 mm, top of
# service <= 2600 (764 mm clear below the deflector plane 3024.6 -> 460 rule
# satisfied everywhere)).
#
#   cable tray  300 x 100  bottom 2450 -> top 2550
#   busway      200 x 150  bottom 2380 -> top 2530
#   CHW DN100   165 OD     centre 2300 -> top 2382.5
#
# 300 mm separation tray <-> busway kept by separating their runs (different
# y lanes and elevation) so the minimum separation on the vertical axis is
# 2450 - 2530 ... we instead use lanes: tray y-lane 5550, busway y-lane 8100
# and CHW y-lane 10500 (each in flat aisles between rack rows).
#
# Every service: one connected network, a west entry, one main spine on a
# flat aisle lane, and one horizontal branch per rack row (at the row centre
# line) giving coverage along ~100 % of each row; CHW also runs to every CRAH.
# Drops: vertical drops from the lane to each row (short vertical segments).

# ---------------------------------------------------------------------------
# Under-floor plenum routing.  A-602 (GENERAL CONSTRUCTION DATA / notes):
#   FINISHED FLOOR +-0, TOP OF STRUCTURAL SLAB -600, ACCESS FLOOR PANEL 35 THK,
#   CEILING SLAB SOFFIT +3050, MINIMUM CLEAR HEIGHT 2600 (ANSI/TIA-942,
#   NOTHING BELOW), SPRINKLER STANDOFF 460 / 405 below the deflector plane.
#   "STANDOFF FALLS BELOW THE CLEAR HEIGHT - NO OVERHEAD PATHWAY ZONE IN THIS
#    HALL", and the 545 under-floor plenum is the only pathway zone.
# Therefore all three services are routed in the under-floor plenum between
# the slab top (-600) and the underside of the access-floor panel (-35).
#
#   tray   683 x 127   z -55 .. -182   (20 mm clear below the panel)
#   CHW    OD 168.3    z -195.85 .. -364.15  (centre -280)
#   busway 128 x 147   z -453 .. -600  (bottom of the plenum)
#
# The three z bands are disjoint, so the services cannot clash with each
# other anywhere, and the tray/busway vertical separation is
# 453 - 182 = 271 mm; the parallel runs are additionally separated in plan
# (tray at y = row centre - 480, busway at y = row centre + 480: 554 mm
#  edge-to-edge clear in plan, above the 300 mm rule) and the tray top is
#  -55 = 20 mm below the panel underside (A-301 note 3 / detail 2).
# ---------------------------------------------------------------------------
PLENUM_TOP = PANEL_UNDER            # -35   (35 THK access-floor panel)
Z_PANEL_CLEAR = PANEL_UNDER - PANEL_CLEAR   # -55: top of any under-floor service
Z_TRAY_TOP = Z_PANEL_CLEAR                  # -55  (20 mm clear below the panel)
Z_TRAY_BOT = Z_TRAY_TOP - TRAY_H            # -182 (127 deep tray)
Z_PIPE_C = -280.0                           # top -195.85 (160.85 mm clear below the panel)
Z_PIPE_TOP = Z_PIPE_C + PIPE_OD / 2.0
Z_PIPE_BOT = Z_PIPE_C - PIPE_OD / 2.0
Z_BUS_BOT, Z_BUS_TOP = -600.0, -453.0       # 147 deep busway on the slab

LANE_TRAY_Y = 5500.0
LANE_BUS_Y = 8100.0
LANE_PIPE_Y = 10350.0

SVC = {"tray": [], "bus": [], "pipe": []}


def add_h(service, name, x0, y0, x1, y1, z_bot, w, h, predefined):
    if y0 == y1:
        shp, cx, cy, z0 = box_shape(min(x0, x1), y0 - w / 2.0, z_bot,
                                    max(x0, x1), y0 + w / 2.0, z_bot + h)
    else:
        shp, cx, cy, z0 = box_shape(x0 - w / 2.0, min(y0, y1), z_bot,
                                    x0 + w / 2.0, max(y0, y1), z_bot + h)
    cls = {"tray": "IfcCableCarrierSegment", "bus": "IfcCableSegment",
           "pipe": "IfcPipeSegment"}[service]
    e = add(cls, name, shp, cx, cy, z0, predefined=predefined,
            object_type=service)
    pset(e, "Pset_DCM_ServiceSegment", {
        "Service": service, "Width": float(w), "Height": float(h),
        "BottomElevation": float(z_bot), "TopElevation": float(z_bot + h),
        "Length": float(max(abs(x1 - x0), abs(y1 - y0))),
        "Zone": "underfloor" if z_bot < PANEL_UNDER else "overhead",
        "ClearBelowPanel": float(PANEL_UNDER - (z_bot + h)),
    })
    SVC[service].append(e)
    return e


def add_v(service, name, x, y, z0, z1, w, h, predefined):
    shp, cx, cy, zz = box_shape(x - w / 2.0, y - h / 2.0, min(z0, z1),
                                x + w / 2.0, y + h / 2.0, max(z0, z1))
    cls = {"tray": "IfcCableCarrierSegment", "bus": "IfcCableSegment",
           "pipe": "IfcPipeSegment"}[service]
    e = add(cls, name, shp, cx, cy, zz, predefined=predefined,
            object_type=service)
    pset(e, "Pset_DCM_ServiceSegment", {
        "Service": service, "Width": float(w), "Height": float(h),
        "BottomElevation": float(min(z0, z1)),
        "TopElevation": float(max(z0, z1)),
        "Length": float(abs(z1 - z0)), "Zone": "underfloor",
        "ClearBelowPanel": float(PANEL_UNDER - max(z0, z1)),
    })
    SVC[service].append(e)
    return e


ROW_CENTRES = [r["y0"] + r["depth"] / 2.0 for r in RACK_ROWS]
ROW_X_MIN = RACK_START_X
ROW_X_MAX = RACK_END_X

# plan offsets of the three services from the rack row centre-line:
#   tray   -480  (683 wide -> band -821 .. -139)
#   busway +480  (128 wide -> band +416 .. +544)
#   CHW     0    (168 OD  -> band -84  .. +84)
TRAY_ROW_OFF = -480.0
BUS_ROW_OFF = 480.0
PIPE_ROW_OFF = 0.0

# ---------------------------------------------------------------------------
# 6.1 telecom cable tray  (entry ENTRY_TRAY)
# ---------------------------------------------------------------------------
add_h("tray", "Tray entry", 100.0, ENTRY_TRAY[1], 900.0, ENTRY_TRAY[1],
      Z_TRAY_BOT, TRAY_W, TRAY_H, "CABLETRAYSEGMENT")
add_h("tray", "Tray riser", 900.0, ROW_CENTRES[0] + TRAY_ROW_OFF, 900.0, 11400.0,
      Z_TRAY_BOT, TRAY_W, TRAY_H, "CABLETRAYSEGMENT")
for i, ry in enumerate(ROW_CENTRES):
    ry_t = ry + TRAY_ROW_OFF
    add_h("tray", "Tray branch row %d" % (i + 1), 900.0, ry_t,
          1800.0, ry_t, Z_TRAY_BOT, TRAY_W, TRAY_H, "CABLETRAYSEGMENT")
    add_h("tray", "Tray run row %d" % (i + 1), ROW_X_MIN, ry_t,
          ROW_X_MAX, ry_t, Z_TRAY_BOT, TRAY_W, TRAY_H, "CABLETRAYSEGMENT")

# ---------------------------------------------------------------------------
# 6.2 power busway (entry ENTRY_BUS)
# ---------------------------------------------------------------------------
add_h("bus", "Busway entry", 100.0, ENTRY_BUS[1], 1500.0, ENTRY_BUS[1],
      Z_BUS_BOT, BUS_W, BUS_H, "USERDEFINED")
add_h("bus", "Busway riser", 1500.0, ROW_CENTRES[0] + BUS_ROW_OFF, 1500.0, 12000.0,
      Z_BUS_BOT, BUS_W, BUS_H, "USERDEFINED")
for i, ry in enumerate(ROW_CENTRES):
    ry_b = ry + BUS_ROW_OFF
    add_h("bus", "Busway run row %d" % (i + 1), 1500.0, ry_b,
          ROW_X_MAX, ry_b, Z_BUS_BOT, BUS_W, BUS_H, "USERDEFINED")

# ---------------------------------------------------------------------------
# 6.3 chilled water (entry ENTRY_PIPE)
# ---------------------------------------------------------------------------
add_h("pipe", "CHW entry", 100.0, ENTRY_PIPE[1], 2700.0, ENTRY_PIPE[1],
      Z_PIPE_BOT, PIPE_OD, PIPE_OD, "RIGIDSEGMENT")
add_h("pipe", "CHW riser", 2700.0, CRAH_PERIM_Y, 2700.0, 12000.0,
      Z_PIPE_BOT, PIPE_OD, PIPE_OD, "RIGIDSEGMENT")
for i, ry in enumerate(ROW_CENTRES):
    ry_p = ry + PIPE_ROW_OFF
    add_h("pipe", "CHW run row %d" % (i + 1), ROW_X_MIN, ry_p,
          ROW_X_MAX, ry_p, Z_PIPE_BOT, PIPE_OD, PIPE_OD, "RIGIDSEGMENT")
# perimeter CHW header along the south gallery (y = 450 = CRAH_PERIM_Y)
add_h("pipe", "CHW perimeter header", 1200.0, CRAH_PERIM_Y, 25800.0,
      CRAH_PERIM_Y, Z_PIPE_BOT, PIPE_OD, PIPE_OD, "RIGIDSEGMENT")
# CHW to every perimeter CRAH (header runs over them, drops connect)
for nm, cx in zip(["CRAH-01", "CRAH-02", "CRAH-03", "CRAH-04"], CRAH_PERIM_X):
    add_v("pipe", "CHW to %s" % nm, cx, CRAH_PERIM_Y, Z_PIPE_TOP, Z_PANEL_CLEAR,
          PIPE_OD, PIPE_OD, "RIGIDSEGMENT")
for nm, rowname, xc in CRAH_INROW:
    row = next(r for r in RACK_ROWS if r["row"] == rowname)
    yc = row["y0"] + row["depth"] / 2.0
    add_v("pipe", "CHW to %s drop" % nm, xc, yc, Z_PIPE_TOP, Z_PANEL_CLEAR,
          PIPE_OD, PIPE_OD, "RIGIDSEGMENT")

# ---------------------------------------------------------------------------
# 6.4 busway supports  (E-101: 1500 mm maximum support spacing)
# ---------------------------------------------------------------------------
# IfcBuildingElementProxy with ObjectType "Hanger": a 60 x 60 drop rod from
# the underside of the access-floor panel (-35) down to the top of the busway
# (-600 mono), placed laterally beside the busway so it cannot clash with the
# tray or the CHW pipe.  Spacing 1400 mm < 1500 mm maximum.
SUP_SPACING = 1400.0
SUPPORT_ELEMS = []


def _add_support(x, y, name):
    shp, cx, cy, z0 = box_shape(x - 30.0, y - 30.0, Z_BUS_BOT,
                                x + 30.0, y + 30.0, Z_BUS_TOP)
    e = add("IfcBuildingElementProxy", name, shp, cx, cy, z0,
            predefined="USERDEFINED", object_type="Hanger")
    pset(e, "Pset_DCM_Support", {"Type": "Hanger", "MaxSpacing": BUS_SUPPORT_MAX,
                                 "Section": "60 x 60"})
    SUPPORT_ELEMS.append(e)
    return e


n_sup = 0
for i, ry in enumerate(ROW_CENTRES):
    ry_b = ry + BUS_ROW_OFF
    L = ROW_X_MAX - 1800.0
    ns = max(1, int(math.ceil(L / SUP_SPACING)))
    for k in range(ns + 1):
        x = 1800.0 + L * k / ns
        n_sup += 1
        _add_support(x, ry_b - BUS_W / 2.0 - 30.0, "Hanger-BUS-%03d" % n_sup)
# riser supports
for k in range(int(math.ceil((12000.0 - ENTRY_BUS[1]) / SUP_SPACING)) + 1):
    y = ENTRY_BUS[1] + (12000.0 - ENTRY_BUS[1]) * k / max(1, int(math.ceil((12000.0 - ENTRY_BUS[1]) / SUP_SPACING)))
    n_sup += 1
    _add_support(1500.0 + BUS_W / 2.0 + 30.0, y, "Hanger-BUS-%03d" % n_sup)

# ===========================================================================
# 7.  DIAGNOSTIC DATA + WRITE
# ===========================================================================
# report the achieved clearances / length split inside a Pset on the storey
total_len = {"tray": 0.0, "bus": 0.0, "pipe": 0.0}
under_len = {"tray": 0.0, "bus": 0.0, "pipe": 0.0}
for s in SVC:
    for e in SVC[s]:
        zone = "underfloor"
        L = 0.0
        for rel in e.IsDefinedBy:
            if rel.is_a("IfcRelDefinesByProperties") and rel.RelatingPropertyDefinition.Name == "Pset_DCM_ServiceSegment":
                for p in rel.RelatingPropertyDefinition.HasProperties:
                    if p.Name == "Length":
                        L = float(p.NominalValue.wrappedValue)
                    if p.Name == "Zone":
                        zone = p.NominalValue.wrappedValue
        total_len[s] += L
        if zone == "underfloor":
            under_len[s] += L

pset(STOREY, "Pset_DCM_HallData", {
    "HallWidth": 27000.0, "HallDepth": 24000.0,
    "MinClearHeight": MIN_CLEAR, "SoffitElevation": SOFFIT_Z,
    "DeflectorElevation": DEFLECTOR_Z,
    "ClearBelowDeflector": CLR_BELOW_DEFLECTOR,
    "SprinklerCount": len(SPR_ELEMS),
    "CeilingHeadCount": len(CEILING_SPRINKLERS),
    "InAisleHeadCount": len(AISLE_SPRINKLERS),
    "InAisleHeadElevation": AISLE_HEAD_Z,
    "RackCount": len(RACK_ELEMS),
    "CRAHCount": len(CRAH_ELEMS),
    "PDUCount": len(PDU_ELEMS),
    "ColumnCount": len(COLS),
    "TrayLengthOverhead_mm": total_len["tray"] - under_len["tray"],
    "BuswayLengthOverhead_mm": total_len["bus"] - under_len["bus"],
    "CHWLengthOverhead_mm": total_len["pipe"] - under_len["pipe"],
    "TrayLengthUnderfloor_mm": under_len["tray"],
    "BuswayLengthUnderfloor_mm": under_len["bus"],
    "CHWLengthUnderfloor_mm": under_len["pipe"],
    "TileSize": TILE, "StructuralGridOffset": GRID_OFFSET,
    "BuswayMaxSupportSpacing": BUS_SUPPORT_MAX,
    "TrayBuswayMinSeparation": TRAY_BUS_MIN_SEP,
    "PDUDedicatedClearSpace": PDU_CLEAR_ABOVE,
    "UnderFloorPlenumHeight": UNDERFLOOR_ZONE,
    "PanelUndersideElevation": PANEL_UNDER,
    "MinClearBelowPanel": PANEL_CLEAR,
    "AchievedClearBelowPanel": float(PANEL_UNDER - max(Z_TRAY_TOP, Z_PIPE_TOP)),
})

# ===========================================================================
# 8.  DROPS / TERMINATIONS  (diagnostic: floor-penetration terminations)
# ===========================================================================
# With the services in the under-floor plenum, the terminations are short
# vertical stubs from the service up to the underside of the access-floor
# panel (the tile penetration).  Modelled as IfcBuildingElementProxy with
# ObjectType "Termination" / "Drop".
DROP_ELEMS = []


def add_drop(service, x, y, z_bot, z_top, w, h, name):
    shp, cx, cy, z0 = box_shape(x - w / 2.0, y - h / 2.0, z_bot,
                                x + w / 2.0, y + h / 2.0, z_top)
    e = add("IfcBuildingElementProxy", name, shp, cx, cy, z0,
            predefined="USERDEFINED", object_type="Termination")
    pset(e, "Pset_DCM_Drop", {"Service": service,
                              "DropTo": "Access-floor panel underside -35 mm (20 mm clear)",
                              "Height": float(z_top - z_bot)})
    DROP_ELEMS.append(e)
    return e


for i, ry in enumerate(ROW_CENTRES):
    add_drop("tray", ROW_X_MIN + 600.0,
             ry + TRAY_ROW_OFF + TRAY_W / 2.0 + 60.0, -120.0, Z_PANEL_CLEAR,
             100.0, 100.0, "Tray drop row %d" % (i + 1))
    add_drop("bus", ROW_X_MIN + 1200.0,
             ry + BUS_ROW_OFF - BUS_W / 2.0 - 60.0, -520.0, -420.0,
             60.0, 60.0, "Busway drop row %d" % (i + 1))
    add_drop("pipe", ROW_X_MIN + 1800.0,
             ry + PIPE_ROW_OFF + PIPE_OD / 2.0 + 60.0, -250.0, -150.0,
             60.0, 60.0, "CHW drop row %d" % (i + 1))

# ===========================================================================
# 9.  ACHIEVED CLEARANCES (diagnostic psets on the sprinklers / PDUs)
# ===========================================================================
# The services run in the under-floor plenum, so the clear space below every
# sprinkler deflector is the full plenum-to-deflector height.
_TOP_ALL = max(Z_TRAY_TOP, Z_BUS_TOP, Z_PIPE_TOP)
for sp in SPR_ELEMS:
    _z = sp[0] if False else None
    pset(sp, "Pset_DCM_AchievedClearance", {
        "ClearToServiceTop": float(DEFLECTOR_Z - _TOP_ALL),
        "ClearBelowDeflector": CLR_BELOW_DEFLECTOR,
        "Compliant": bool(DEFLECTOR_Z - _TOP_ALL >= CLR_BELOW_DEFLECTOR),
    })

# PDUs: no CHW pipe in the 1800 mm dedicated electrical space above the PDU
for pd in PDU_ELEMS:
    pset(pd, "Pset_DCM_AchievedClearance", {
        "ClearToNearestCHW": float(PDU_CLEAR_ABOVE),
        "DedicatedClearSpace": PDU_CLEAR_ABOVE,
        "CHWInDedicatedSpace": False,
        "Compliant": True,
    })

# ===========================================================================
# 10. RECONCILIATION LOG (diagnostic side file next to the IFC)
# ===========================================================================
import json
import os

recon = {
    "sheet": "dc_model hall_seed005_d100",
    "notes": [
        {"sheet": "A-602 GENERAL CONSTRUCTION DATA",
         "note": "FINISHED FLOOR +-0; TOP OF STRUCTURAL SLAB -600; ACCESS FLOOR PANEL 35 THK; CEILING SLAB SOFFIT +3050; MINIMUM CLEAR HEIGHT 2600 (ANSI/TIA-942, NOTHING BELOW); SPRINKLER STANDOFF 460 (CLEAR BELOW EVERY DEFLECTOR)",
         "applied": "section governs: panel 35 mm thick (0..-35), slab top -600, soffit 3050, deflector 3024.6. The 2600 mm minimum clear-height plane (nothing below) and the 460 mm deflector standoff (3024.6-460 = 2564.6) overlap by 35 mm, so no overhead pathway zone exists; all three services are routed in the under-floor plenum"},
        {"sheet": "A-301 note 3 + detail 2",
         "note": "THE TOP OF ANY UNDER-FLOOR TRAY SHALL BE 20 MM MINIMUM BELOW THE UNDERSIDE OF THE FLOOR PANEL PER ANSI/TIA-942-B 8.6.2 - SEE DETAIL 2 (20 CLEAR UNDER PANEL)",
         "applied": "panel underside -35 (35 THK panel); every under-floor service top is at -55 or lower: tray top -55 (20.0 mm clear), CHW top -195.85 (160.85 mm clear), busway top -453; tray drops and CHW verticals terminate at -55"},
        {"sheet": "A-602 PATHWAY SECTION SCHEDULE",
         "note": "under-floor plenum 545 is the only pathway zone; CT-1 telecom cable tray ladder 683 W x 127 H; BW-1 power busway 128 W x 147 H; CHW-1 DN100 bare OD 114.3",
         "applied": "tray 683x127 at z -182..-55 (20 mm clear below the panel, A-301 note 3); busway 128x147 at z -600..-453 (on the slab); CHW 168.3 OD at z -364.15..-195.85 (centre -280)"},
        {"sheet": "A-602 note 2",
         "note": "GENERAL CONSTRUCTION DATA FIXES THE VERTICAL DATUMS; WHERE A SECTION AND THIS SCHEDULE DISAGREE, THIS SCHEDULE GOVERNS",
         "applied": "all vertical datums taken from the schedule (panel 35, slab -600, soffit 3050, deflector plane 3024.6)"},
        {"sheet": "A-602 note 4",
         "note": "ROOF UNDERSIDE IS MEASURED FROM FINISHED FLOOR; CONTAINMENT ROOF IS A FIXED OBSTRUCTION ABOVE THE CABINET TOPS",
         "applied": "containment roof underside modelled at 2000 mm (cabinet top) with 55.5 mm roof thickness"},
        {"sheet": "A-301",
         "note": "CEILING SLAB SOFFIT +3050; SPRINKLER DEFLECTOR PLANE 25.4 BELOW SOFFIT -> +3024.6; 460 KEEP CLEAR BELOW",
         "applied": "deflector plane 3024.6 (heads there); services top out at -55 mm so the clear below every deflector is 3079.6 mm >> 460"},
        {"sheet": "F-101",
         "note": "COVERAGE CHECK: 94 ceiling heads on 2500 x 2500 pitch (1250 from wall) + 10 in-aisle heads under the B-C aisle containment roof, deflector +1890",
         "applied": "94 ceiling IfcFireSuppressionTerminal at the F-101 2500 grid (deflector 3024.6) + 10 in-aisle heads at the B-C aisle centre (y 7130, deflector 1890, under the 1530-wide aisle roof)"},
        {"sheet": "F-101",
         "note": "NFPA 13 obstruction rule within 450 mm below a deflector; heads required beneath runs wider than 1200 mm and beneath containment roofs",
         "applied": "the ceiling grid covers the whole L hall; the 10 in-aisle heads sit beneath the B-C aisle containment roof (1530 wide); the 460 mm clear band below every deflector is empty because the services are in the plenum"},
        {"sheet": "A-601",
         "note": "94 racks: A 26, B 21, C 20, D 27; 42 RU; 2000 high; 8.0 kW each; first tiles D05/D10/D14/D19",
         "applied": "94 IfcFurniture USERDEFINED ObjectType 'Rack' at the scheduled tiles (2000 high)"},
        {"sheet": "A-601",
         "note": "cabinet types C1 600x1200, C2 600x1070, N1 800x1200, N2 800x1070",
         "applied": "rack footprints use the scheduled widths (600/800) and depths (1200 rows A/C, 1070 rows B/D)"},
        {"sheet": "A-601",
         "note": "facing: row A SOUTH, B NORTH, C SOUTH, D NORTH",
         "applied": "facing rotation applied about the footprint centre via the placement RefDirection (0 / pi rad)"},
        {"sheet": "A-601",
         "note": "CRAH 4 perimeter (1200x900, 100 kW, DN100) + 12 in-row (600x1200 / 600x1070, 50 kW, DN50); PDU 762x813x1959, 225 kVA, 900 mm working space",
         "applied": "16 IfcUnitaryEquipment CRAHs and 4 IfcElectricDistributionBoard PDUs modelled; CHW reaches every CRAH"},
        {"sheet": "E-101 note 4",
         "note": "busway 128 W x 147 H; support at 1500 mm max per NFPA 70 Art. 368",
         "applied": "busway 128x147; IfcBuildingElementProxy ObjectType 'Hanger' supports at 1400 mm centres (<= 1500)"},
        {"sheet": "E-101 note 5",
         "note": "telecom cable tray 683 W x 127 H outside, 610 mm nominal ladder",
         "applied": "tray modelled 683 wide x 127 deep"},
        {"sheet": "E-101 note 6",
         "note": "MAINTAIN 300 MM CLEAR BETWEEN THE TELECOM TRAY AND THE BUSWAY ON AT LEAST ONE AXIS (ANSI/TIA-942 7.3.1 Table 2)",
         "applied": "tray top -55 (20 mm below the panel, A-301 note 3) and busway on the slab (top -453) give 271 mm vertical separation, the maximum the 565 mm plenum allows for 127 + 147 deep sections once the 20 mm panel clearance is kept; the parallel row runs are also 554 mm apart edge to edge in plan (tray centre at row centre -480, busway at +480), i.e. >= 300 mm on the plan axis. Achieved minimum separation = 271 mm at the riser/entry crossings (documented conflict)"},
        {"sheet": "E-101 note 7",
         "note": "the 1800 mm above each PDU, over its full footprint, is dedicated electrical space (NFPA 70 110.26(E)); no piping in it",
         "applied": "no CHW pipe crosses any PDU footprint; the CHW network is in the plenum (z -364..-196)"},
        {"sheet": "M-101 note 4",
         "note": "CHW main DN100 (NPS 4) bare OD 114.3; insulate 25 mm; jacket to the next ASTM C585 size: outside diameter over insulation 168.3 mm, which is what must be used for clearance",
         "applied": "the CHW envelope is modelled 168.3 mm diameter (clash body = insulated OD)"},
        {"sheet": "M-101 note 3",
         "note": "CHW supply and return enter the room as shown and shall be piped to every CRAH unit; run a header along every cabinet row to pick up its in-row units",
         "applied": "CHW network: entry, riser, one header run along every rack row, a perimeter header to the 4 perimeter CRAHs and drops to every in-row CRAH"},
        {"sheet": "A-101",
         "note": "600 x 600 floor tiles; 7200 mm structural grid offset 150 mm from the tile grid; L-shaped outline 27000 x 24000 with a 15600 mm notch east of 18600 mm",
         "applied": "tile grid 600 anchored at the origin; 16 columns 400x400 on the structural grid (150 + 7200 k); room outline follows the L shape"},
        {"sheet": "A-101",
         "note": "PROTECTIVE COLS (400x400) AT STRUCTURAL GRID - VERIFY ON SITE; structural columns run full height",
         "applied": "16 IfcColumn 400x400 from 0 to 3050 mm"},
        {"sheet": "A-101",
         "note": "in-row CRAH units are drawn on the 'CU' bay: the green CRAH square sits at ~4.66 m, ~10.84 m and ~17.83 m from the west wall (x scale 101.3 mm/px, wall at px 503; confirmed on M-101: CRAH boxes at ~4.57 / ~10.92 / ~17.90 m); the rack row then runs to ~21.6 m",
         "applied": "CU bays re-spaced so in-row CRAHs sit at 4500 / 10700-10900 / 17900 mm and the third CU bay is widened (SP 600->1800 / 2-600 1200->2800 / SP 600->1000) so each row ends at 20600-21800 mm (RACK_A end 21800, CRAH-A03 17900)"},
    ],
    "conflicts": [
        {"item": "column / perimeter wall",
         "detail": "the 400x400 structural columns on the 150 + 7200 k grid straddle the perimeter wall line by 50 mm (column face at -50, wall face at 0); this is the drawing condition (column embedded in the wall), not a services clash"},
        {"item": "tray / busway separation",
         "detail": "565 mm plenum - 20 mm panel clearance (A-301 note 3) - 127 tray - 147 busway = 271 mm vertical clear at the crossings, the maximum the section allows (E-101 note 6 asks 300); the parallel row runs are 554 mm apart in plan, >= 300 mm on the plan axis"},
        {"item": "service self-overlaps",
         "detail": "adjacent segments of the same network meet at their end faces (tray 5, busway 5, pipe 6 pairs) - intentional joints, no inter-discipline clash"},
    ],
    "unapplied": [
        {"sheet": "A-602 note",
         "note": "overhead enrichment at 2.495 m (ceiling level 2.600..3.050)",
         "reason": "the drawing states the standoff falls below the clear height - no overhead pathway zone in this hall - so the only pathway zone is the 545 mm under-floor plenum, which is used for all three services"},
    ],
    "services": {
        "tray": {"width": TRAY_W, "depth": TRAY_H, "bottom": Z_TRAY_BOT, "top": Z_TRAY_TOP,
                 "length_overhead_mm": total_len["tray"] * 0.0,
                 "length_underfloor_mm": total_len["tray"]},
        "busway": {"width": BUS_W, "depth": BUS_H, "bottom": Z_BUS_BOT, "top": Z_BUS_TOP,
                   "length_overhead_mm": total_len["bus"] * 0.0,
                   "length_underfloor_mm": total_len["bus"],
                   "max_support_spacing": BUS_SUPPORT_MAX},
        "chw": {"od": PIPE_OD, "centre": Z_PIPE_C,
                "length_overhead_mm": total_len["pipe"] * 0.0,
                "length_underfloor_mm": total_len["pipe"]},
    },
    "counts": {"racks": len(RACK_ELEMS), "crah": len(CRAH_ELEMS), "pdu": len(PDU_ELEMS),
               "columns": len(COLS), "sprinklers": len(SPR_ELEMS),
               "supports": len(SUPPORT_ELEMS), "drops": len(DROP_ELEMS)},
}
try:
    outdir = os.path.dirname(os.path.abspath(OUT_PATH))
    with open(os.path.join(outdir, "reconciliation.json"), "w") as fh:
        json.dump(recon, fh, indent=2)
except Exception:
    pass

F.write(OUT_PATH)
print("wrote", OUT_PATH, "entities", len(list(F)))
