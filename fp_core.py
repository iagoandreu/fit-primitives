"""Fit Cylinder / Fit Plane with a paint brush - all the working code.

Re-imported on every command event and every dev job, so editing this file takes
effect on the next click. Only FitPrimitives.py needs a Stop/Run.

BECAUSE OF THAT RELOAD, NOTHING MAY LIVE IN A MODULE GLOBAL BETWEEN EVENTS.
    importlib.reload re-executes this file into the SAME module dict, so functions
    called by a stale handler still resolve to the new code - but any value assigned
    at module level is reset. Per-invocation state therefore lives in the _fp_state
    module (see state()), which is never reloaded. Dropdown choices are read back by
    item LABEL, never by a remembered index.

HOW PAINTING IS TESTED
    Every stroke goes through paint_at(viewport_point, modifiers) and nothing else.
    The mouse handlers are three-line wrappers around it, and the dev bridge calls
    the very same function. So the ray, the brush, the through/surface rule, the fit
    and the output can all be proved from outside Fusion, and the only thing left
    needing a human is whether Fusion delivers the mouse events at all.

UNITS
    Fusion internal is CENTIMETRES everywhere - Point3D, Vector3D, and the .value of
    a ValueCommandInput even when its unitType is 'mm'. The dialog talks millimetres.
    Conversion happens at the dialog edge only: CM = 10.0, MM = 0.1.
"""

import adsk.core
import adsk.fusion

import importlib
import json
import math
import os
import sys
import time
import traceback
import types

ADDIN_DIR = os.path.dirname(os.path.realpath(__file__))
if ADDIN_DIR not in sys.path:
    sys.path.insert(0, ADDIN_DIR)
import fp_fit
importlib.reload(fp_fit)                    # the math hot-reloads too

CM = 10.0                                   # cm -> mm
MM = 0.1                                    # mm -> cm

CMD_CYL = 'FitPrimitives_Cylinder'
CMD_PLANE = 'FitPrimitives_Plane'
CMD_NAMES = {CMD_CYL: 'Fit Cylinder', CMD_PLANE: 'Fit Plane'}
KIND = {CMD_CYL: 'cylinder', CMD_PLANE: 'plane'}

RES_DIR = os.path.join(ADDIN_DIR, 'resources', 'FitPrimitives')
SETTINGS_PATH = os.path.join(ADDIN_DIR, 'last_fit.json')
LOG_PATH = os.path.join(ADDIN_DIR, 'FitPrimitives.log')

SCOPE_ONE = 'The body I paint first'
SCOPE_ALL = 'All visible bodies'
SCOPES = [SCOPE_ONE, SCOPE_ALL]

OUT_CONSTRUCTION = 'Construction geometry'
OUT_BODY = 'A body'
OUT_BOTH = 'Both'
OUT_NONE = 'Nothing, just measure'
OUTPUTS = [OUT_CONSTRUCTION, OUT_BODY, OUT_BOTH, OUT_NONE]

METHOD_PAINT = 'Painted surface'
METHOD_VIEW = 'Current view'
METHOD_POINTS = 'Three points'
METHODS = [METHOD_PAINT, METHOD_VIEW, METHOD_POINTS]

# The coordinate system the triad moves the selected point in (three points method).
SPACE_PLANE = 'Plane'
SPACE_WORLD = 'World'
SPACE_VIEW = 'Screen'
SPACES = [SPACE_PLANE, SPACE_WORLD, SPACE_VIEW]
# Fusion's own icons for these, from the Coordinate Space row of Edit Form. Loaded
# from the running Fusion install, never copied into this repo (they are Autodesk's).
SPACE_ICONS = {SPACE_PLANE: 'SelectionSpace', SPACE_WORLD: 'WorldSpace',
               SPACE_VIEW: 'ViewSpace'}

ORIGIN_POINT = 'A point'
ORIGIN_OBJECT = 'Centre of mass of an object'
ORIGINS = [ORIGIN_POINT, ORIGIN_OBJECT]
# Two lists rather than one: with points and bodies on offer at once, a click on a
# mesh could mean either.
ORIGIN_FILTERS = {
    ORIGIN_POINT: ('Vertices', 'SketchPoints', 'ConstructionPoints', 'Faces',
                   'MeshBodies'),
    ORIGIN_OBJECT: ('SolidBodies', 'SurfaceBodies', 'MeshBodies', 'Occurrences'),
}

DEFAULTS = {
    'method': METHOD_PAINT,     # Fit Plane only
    'origin_kind': ORIGIN_POINT,
    'space': SPACE_PLANE,       # Fit Plane, three points
    'scope': SCOPE_ONE,
    'diameter': 5.0,            # mm, brush
    'through': False,
    'output': OUT_CONSTRUCTION,
    'keep_paint': False,
}

# What each command creates unless told otherwise, and it differs on purpose.
# A fitted cylinder is worth seeing - a translucent one sitting on the surface it was
# fitted to is how you tell at a glance whether the fit is any good. A fitted plane is
# not: the surface patch just buries the construction plane you actually wanted.
OUTPUT_DEFAULTS = {'cylinder': OUT_BOTH, 'plane': OUT_CONSTRUCTION}

BODY_OPACITY = 0.5

PANEL_GROUPS = [
    ['InspectPanel', 'SolidInspectPanel'],
    ['ParaMeshModifyPanel', 'ParaMeshExportPanel'],
    ['SolidCreatePanel', 'MakePanel'],
]

PAINT_COLOUR = (255, 138, 0)
ERASE_COLOUR = (120, 120, 120)
FIT_COLOUR = (60, 200, 120)
BRUSH_COLOUR = (255, 255, 255)

# Picked points look like Polygon Trim's nodes: screen-facing disc meshes of a fixed
# pixel size (a point image comes out blurred and octagonal on a 200 % display).
# Radii are logical pixels; Fusion brightens custom-graphics colours on screen.
NODE_BLUE = (0, 30, 132)
NODE_WHITE = (255, 255, 255)
NODE_PLAIN = ((5.5, NODE_BLUE), (3.5, NODE_WHITE))   # white disc, blue ring
NODE_HOT = ((7.5, NODE_WHITE), (6.0, NODE_BLUE))     # bigger, blue, white ring
DISC_N = 40
PICK_PX = 10.0                  # how close to a point a click has to land
CLICK_PX = 5.0                  # further than this between down and up is a drag
TRIANGLE_COLOUR = (255, 200, 0)


def log(msg):
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as fh:
            fh.write('%s\n' % msg)
    except Exception:
        pass


def short_error(tb):
    return tb.strip().splitlines()[-1]


# --------------------------------------------------------------------------- #
# state that must survive the hot reload
# --------------------------------------------------------------------------- #

def state():
    """The one place per-invocation state is allowed to live."""
    st = sys.modules.get('_fp_state')
    if st is None:
        st = types.ModuleType('_fp_state')
        st.session = None
        st.handlers = []
        st.mouse_seen = {}
        sys.modules['_fp_state'] = st
    return st


def new_session(app, kind):
    st = state()
    clear_graphics(app)
    st.session = {
        'kind': kind,
        'targets': {},          # key -> mesh dict
        'samples': {},          # key -> set of (triangle, bucket, i, j) marks
        'frames': {},           # key -> {triangle: cached 2D lattice frame}
        'locked': None,         # body key, once scope is "first body"
        'grids': {},            # (key, cell_exp) -> grid
        'method': METHOD_PAINT,
        'origin': None,         # what the view plane goes through
        'points': [],           # three points method: up to 3 (x, y, z), root cm
        'sel': None,            # index of the point the triad moves
        'hot': None,            # index of the point under the cursor
        'space': SPACE_PLANE,   # what the triad's axes follow
        'down': None,           # (x, y) of the left-button press, to tell a click
        'triad_moved': False,   # the triad changed since that press: not a click
        'fit': None,
        'fit_error': None,
        'ray_mode': None,       # 'perspective' or 'orthographic', decided by test
        'stroke': False,        # left button latched down: we are mid-drag
        'erasing': False,       # ctrl was held when the stroke started
        'dabs': 0,
        'last_dab': None,
    }
    st.mouse_seen = {'down': 0, 'drag': 0, 'move': 0, 'up': 0, 'key': 0}
    return st.session


def session():
    return state().session


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #

def load_settings(kind='cylinder'):
    s = dict(DEFAULTS)
    s['output'] = OUTPUT_DEFAULTS.get(kind, OUT_CONSTRUCTION)
    try:
        with open(SETTINGS_PATH, encoding='utf-8') as fh:
            saved = json.load(fh)
    except Exception:
        return s
    if not isinstance(saved, dict):
        return s
    for k, v in saved.items():
        if k not in DEFAULTS or k == 'output':
            continue            # 'output' is remembered per command, below
        if k == 'scope' and v not in SCOPES:
            continue            # a label from an older build; keep the default
        if ((k == 'method' and v not in METHODS)
                or (k == 'origin_kind' and v not in ORIGINS)
                or (k == 'space' and v not in SPACES)):
            continue
        s[k] = v
    chosen = saved.get('output_%s' % kind)
    if chosen in OUTPUTS:
        s['output'] = chosen
    return s


def save_settings(opts, kind='cylinder'):
    data = {}
    try:
        with open(SETTINGS_PATH, encoding='utf-8') as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data.update(opts)
    data.pop('output', None)
    data['output_%s' % kind] = opts.get('output', OUT_CONSTRUCTION)
    try:
        with open(SETTINGS_PATH, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, indent=2)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# gathering the surface to paint on
# --------------------------------------------------------------------------- #

def body_key(body):
    """Stable identity for a body, proxy included."""
    try:
        return body.entityToken
    except Exception:
        return '%s|%s' % (body.name, id(body))


def visible_bodies(app):
    """Every visible solid, surface and mesh body, as assembly-context proxies.

    Proxies matter: a body inside an occurrence reports its mesh in the component's
    own coordinates unless it is reached through the occurrence, and the ray is in
    assembly coordinates. Mixing the two silently paints the wrong place.
    """
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        return []
    out = []
    root = design.rootComponent

    def take(collection):
        for b in collection:
            try:
                if not b.isVisible:
                    continue
                # on the native body: a proxy does not show its attributes
                if (b.nativeObject or b).attributes.itemByName(ATTR_GROUP, 'generated'):
                    continue            # geometry this tool made: not a paint target
                out.append(b)
            except Exception:
                pass

    take(root.bRepBodies)
    take(root.meshBodies)
    for occ in root.allOccurrences:
        if not occ.isVisible:
            continue
        take(occ.bRepBodies)
        take(occ.meshBodies)
    return out


class _Tri(object):
    """Stand-in for a TriangleMesh: just what build_mesh and mesh_for read."""
    def __init__(self, coords, idx):
        self.nodeCoordinatesAsDouble = list(coords)
        self.nodeIndices = list(idx)
        self.triangleCount = len(self.nodeIndices) // 3


def _readable(tm):
    """Fusion can hand back a display mesh that fails its own validation
    (InternalValidationError: aSimpleMesh) on the first property read."""
    if tm is None:
        return None
    try:
        return tm if tm.triangleCount > 0 else None
    except Exception:
        return None


def _polygon_mesh_tris(body):
    """Triangles of a mesh body read from its PolygonMesh (body.mesh), not the
    display mesh: tris as they are, quads and n-gons fanned."""
    pm = body.mesh
    coords = pm.nodeCoordinatesAsDouble
    idx = list(pm.triangleNodeIndices or [])
    try:
        q = pm.quadNodeIndices or []
        for i in range(0, len(q) - 3, 4):
            a, b, c, d = q[i:i + 4]
            idx += [a, b, c, a, c, d]
    except Exception:
        pass
    try:
        poly, counts = pm.polygonNodeIndices or [], pm.polygonNodeCounts or []
        at = 0
        for n in counts:
            p = poly[at:at + n]
            at += n
            for j in range(1, n - 1):
                idx += [p[0], p[j], p[j + 1]]
    except Exception:
        pass
    return _Tri(coords, idx) if idx else None


def _calculated_tris(body):
    """A fresh tessellation of a BRep body (not the cached display mesh)."""
    calc = body.meshManager.createMeshCalculator()
    calc.setQuality(adsk.fusion.TriangleMeshQualityOptions.NormalQualityTriangleMesh)
    tm = calc.calculate()
    return _Tri(tm.nodeCoordinatesAsDouble, tm.nodeIndices)


def triangle_mesh(body):
    """The display mesh of any body, mesh or BRep. None if it has none.

    If the display mesh is unreadable, fall back to the body's own PolygonMesh
    (mesh bodies) or a freshly calculated tessellation (BRep bodies).
    """
    is_mesh = _is_mesh_body(body) or isinstance(body, adsk.fusion.MeshBody)
    tm = None
    try:
        if is_mesh:
            tm = _readable(body.displayMesh)
        else:
            meshes = body.meshManager.displayMeshes
            if meshes and meshes.count:
                tm = _readable(meshes.bestMesh)
    except Exception:
        tm = None
    if tm is not None:
        return tm
    try:
        tm = _readable(_polygon_mesh_tris(body) if is_mesh else _calculated_tris(body))
        if tm is not None:
            log('display mesh of %s unreadable; using %s (%d triangles)'
                % (body.name, 'its polygon mesh' if is_mesh else 'a calculated mesh',
                   tm.triangleCount))
        return tm
    except Exception:
        log('fallback mesh of %s failed:\n%s' % (getattr(body, 'name', '?'),
                                                  traceback.format_exc()))
        return None


def build_mesh(body):
    """Flatten a body into the arrays the brush works on. Centimetres throughout.

    Only what every dab needs is computed here - the triangle centroids - and it is
    done as whole-list comprehensions, because this runs over every triangle of the
    body: 680k on a segmented radius, where a per-triangle Python loop that also
    built normals and areas took 1.9 s. Normals come from tri_frame, per triangle,
    only for the triangles a brush actually reaches.
    """
    tm = triangle_mesh(body)
    if tm is None or tm.triangleCount == 0:
        return None
    coords = tm.nodeCoordinatesAsDouble
    idx = tm.nodeIndices
    xs, ys, zs = coords[0::3], coords[1::3], coords[2::3]
    ia, ib, ic = idx[0::3], idx[1::3], idx[2::3]
    return {'body': body, 'name': body.name, 'is_mesh': _is_mesh_body(body),
            'coords': coords, 'idx': idx, 'n_tri': len(idx) // 3,
            'cx': [(xs[a] + xs[b] + xs[c]) / 3.0 for a, b, c in zip(ia, ib, ic)],
            'cy': [(ys[a] + ys[b] + ys[c]) / 3.0 for a, b, c in zip(ia, ib, ic)],
            'cz': [(zs[a] + zs[b] + zs[c]) / 3.0 for a, b, c in zip(ia, ib, ic)],
            'grid': None, 'frames': {}}


def _is_mesh_body(body):
    try:
        return body.objectType == adsk.fusion.MeshBody.classType()
    except Exception:
        return False


MESH_CACHE_SIZE = 4


def _mesh_stamp(body, tm):
    """What has to match for a cached mesh to still describe this body."""
    try:
        bb = body.boundingBox
        box = tuple(round(v, 7) for v in (bb.minPoint.x, bb.minPoint.y, bb.minPoint.z,
                                          bb.maxPoint.x, bb.maxPoint.y, bb.maxPoint.z))
    except Exception:
        box = None
    return (tm.triangleCount, box)


def mesh_for(s, key):
    """The arrays (and grid) of one target, built the first time it is painted.

    Built lazily - only the body actually under the brush, never every visible body -
    and kept in the reload-proof state across command runs, keyed by document and
    body and checked against triangle count and bounding box. So the build is paid
    once per body per Fusion session, not on the first dab of every Fit Cylinder.
    """
    m = s['targets'][key]
    if 'idx' in m:
        return m
    if m.get('bad'):
        return None
    body = m['body']
    tm = triangle_mesh(body)
    try:
        n_tri = tm.triangleCount if tm is not None else 0
    except Exception:
        # Fusion can hand back a display mesh that fails its own validation
        # (InternalValidationError: aSimpleMesh). That body cannot be painted; skip
        # it from now on instead of aborting every dab of every stroke on it.
        log('mesh of %s is not readable; skipped' % m.get('name'))
        m['bad'] = True
        return None
    if n_tri == 0:
        return None
    st = state()
    cache = getattr(st, 'meshes', None)
    if cache is None:
        cache = st.meshes = {}
    ckey = (s.get('doc'), key)
    stamp = _mesh_stamp(body, tm)
    hit = cache.get(ckey)
    if hit is not None and hit[0] == stamp:
        built = hit[1]
        cache.pop(ckey)
        cache[ckey] = hit                   # most recently used goes last
    else:
        try:
            built = build_mesh(body)
        except Exception:
            log('mesh of %s could not be built; skipped' % m.get('name'))
            m['bad'] = True
            return None
        if built is None:
            return None
        cache.pop(ckey, None)
        cache[ckey] = (stamp, built)
        while len(cache) > MESH_CACHE_SIZE:
            cache.pop(next(iter(cache)))
    # share the heavy arrays, but keep THIS session's body proxy and name
    for k in ('coords', 'idx', 'n_tri', 'cx', 'cy', 'cz', 'frames'):
        m[k] = built[k]
    m['_built'] = built
    return m


def ensure_targets(app, s, only_body=None, max_age=0.0):
    """List the bodies we are allowed to paint on. No mesh is read here.

    The table is dropped when the active document changes. Without that, bodies from
    a document that is no longer open stay in the target table and the brush can
    paint onto geometry that is not on screen.

    max_age : skip the body walk if the last one is younger than this (seconds).
              The walk costs several API calls per body and per occurrence - in an
              assembly that is tens of ms, and the brush used to pay it on every
              mouse event. The document check above it still runs every time.
    """
    try:
        doc = app.activeDocument.name
    except Exception:
        doc = None
    if s.get('doc') != doc:
        s['doc'] = doc
        s['targets'] = {}
        s['grids'] = {}
        s['samples'] = {}
        s['frames'] = {}
        s['locked'] = None
        s['scan_t'] = None
    now = time.perf_counter()
    last = s.get('scan_t')
    if max_age > 0.0 and only_body is None and last is not None and now - last < max_age:
        return s['targets']
    if only_body is None:
        s['scan_t'] = now
    for b in visible_bodies(app):
        k = body_key(b)
        if only_body is not None and k != only_body:
            continue
        if k in s['targets']:
            continue
        try:
            s['targets'][k] = {'body': b, 'name': b.name, 'is_mesh': _is_mesh_body(b)}
        except Exception:
            pass
    return s['targets']


# --------------------------------------------------------------------------- #
# uniform grid, cell sized to the brush
# --------------------------------------------------------------------------- #

GRID_CELL_CM = 0.2              # 2 mm, fixed: one grid per body serves every brush

# The brush marks AREA, not triangles. Each triangle carries a lattice of sample
# points in its own plane, and a dab marks the lattice points the brush disc
# actually covers. Marking whole triangles instead is what a first version does and
# it is wrong in both directions: the display mesh of a plain BRep cylinder has side
# facets spanning the full height, so a 5 mm brush would mark 40 mm of surface and
# the fit would be built from geometry the user never painted.
SAMPLES_ACROSS_RADIUS = 4.0


def grid_for(s, key, radius_cm=None):
    """Triangles bucketed by the cell of their CENTROID, built once per body.

    A triangle whose every point lies within one cell of its centroid goes in the
    grid; a query then looks one cell further than the brush, and nothing it should
    find can be missed. Triangles too big for that - a single facet across a whole
    flat cut, the full-height side facets of a BRep cylinder - go in a separate list
    that every query checks. The size test is the conservative bound
    reach <= (2/3)(|AB| + |AC|) <= (4/3) max(|AB|, |AC|) from the centroid to any
    vertex, which needs two edges instead of three distances.

    The cell no longer follows the brush. It used to, which rebuilt a 680k-triangle
    grid (0.7 s) every time [ or ] crossed a power of two.
    """
    mesh = mesh_for(s, key)
    built = mesh['_built']
    if built.get('grid') is not None:
        return built['grid']
    cell = GRID_CELL_CM
    inv = 1.0 / cell
    coords, idx = mesh['coords'], mesh['idx']
    xs, ys, zs = coords[0::3], coords[1::3], coords[2::3]
    ia, ib, ic = idx[0::3], idx[1::3], idx[2::3]
    e2 = [max((xs[b] - xs[a]) ** 2 + (ys[b] - ys[a]) ** 2 + (zs[b] - zs[a]) ** 2,
              (xs[c] - xs[a]) ** 2 + (ys[c] - ys[a]) ** 2 + (zs[c] - zs[a]) ** 2)
          for a, b, c in zip(ia, ib, ic)]
    lim = cell * cell * (9.0 / 16.0)
    fl = math.floor
    keys = zip([fl(x * inv) for x in mesh['cx']], [fl(y * inv) for y in mesh['cy']],
               [fl(z * inv) for z in mesh['cz']])
    cells = {}
    big = []
    for t, (k, e) in enumerate(zip(keys, e2)):
        if e > lim:
            big.append(t)
            continue
        bucket = cells.get(k)
        if bucket is None:
            cells[k] = [t]
        else:
            bucket.append(t)
    grid = {'cells': cells, 'big': big, 'cell': cell}
    built['grid'] = grid
    return grid


def _pt_tri_dist2(px, py, pz, ax, ay, az, bx, by, bz, cx, cy, cz):
    """Squared distance from a point to a TRIANGLE, not to its centroid.

    Ericson's closest-point-on-triangle, inlined as scalars because this runs once
    per candidate triangle per dab.
    """
    abx, aby, abz = bx - ax, by - ay, bz - az
    acx, acy, acz = cx - ax, cy - ay, cz - az
    apx, apy, apz = px - ax, py - ay, pz - az
    d1 = abx * apx + aby * apy + abz * apz
    d2 = acx * apx + acy * apy + acz * apz
    if d1 <= 0.0 and d2 <= 0.0:
        return apx * apx + apy * apy + apz * apz
    bpx, bpy, bpz = px - bx, py - by, pz - bz
    d3 = abx * bpx + aby * bpy + abz * bpz
    d4 = acx * bpx + acy * bpy + acz * bpz
    if d3 >= 0.0 and d4 <= d3:
        return bpx * bpx + bpy * bpy + bpz * bpz
    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        v = d1 / (d1 - d3) if (d1 - d3) else 0.0
        qx, qy, qz = apx - v * abx, apy - v * aby, apz - v * abz
        return qx * qx + qy * qy + qz * qz
    cpx, cpy, cpz = px - cx, py - cy, pz - cz
    d5 = abx * cpx + aby * cpy + abz * cpz
    d6 = acx * cpx + acy * cpy + acz * cpz
    if d6 >= 0.0 and d5 <= d6:
        return cpx * cpx + cpy * cpy + cpz * cpz
    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        w = d2 / (d2 - d6) if (d2 - d6) else 0.0
        qx, qy, qz = apx - w * acx, apy - w * acy, apz - w * acz
        return qx * qx + qy * qy + qz * qz
    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        den = (d4 - d3) + (d5 - d6)
        w = (d4 - d3) / den if den else 0.0
        qx, qy, qz = bpx - w * (cx - bx), bpy - w * (cy - by), bpz - w * (cz - bz)
        return qx * qx + qy * qy + qz * qz
    den = va + vb + vc
    if den <= 0.0:
        return apx * apx + apy * apy + apz * apz
    inv = 1.0 / den
    v, w = vb * inv, vc * inv
    qx = apx - v * abx - w * acx
    qy = apy - v * aby - w * acy
    qz = apz - v * abz - w * acz
    return qx * qx + qy * qy + qz * qz


def _node(coords, idx, t, corner):
    n = idx[3 * t + corner] * 3
    return coords[n], coords[n + 1], coords[n + 2]


def triangles_near(s, key, point, radius_cm):
    """Triangles the brush sphere actually touches, by true point-triangle distance.

    Testing the centroid instead is much cheaper and quietly wrong whenever a
    triangle is bigger than the brush: the brush lands in the middle of a facet and
    selects nothing. The centroid test is kept as an early accept, and - because a
    gridded triangle lies within one cell of its centroid - as an exact early reject.
    """
    grid = grid_for(s, key)
    mesh = s['targets'][key]
    cells, cell = grid['cells'], grid['cell']
    cxs, cys, czs = mesh['cx'], mesh['cy'], mesh['cz']
    coords, idx = mesh['coords'], mesh['idx']
    inv = 1.0 / cell
    px, py, pz = point
    r2 = radius_cm * radius_cm
    reach = radius_cm + cell
    reach2 = reach * reach
    i0, i1 = int(math.floor((px - reach) * inv)), int(math.floor((px + reach) * inv))
    j0, j1 = int(math.floor((py - reach) * inv)), int(math.floor((py + reach) * inv))
    k0, k1 = int(math.floor((pz - reach) * inv)), int(math.floor((pz + reach) * inv))

    found = []

    def exact(t):
        a = idx[3 * t] * 3
        b = idx[3 * t + 1] * 3
        c = idx[3 * t + 2] * 3
        return _pt_tri_dist2(px, py, pz,
                             coords[a], coords[a + 1], coords[a + 2],
                             coords[b], coords[b + 1], coords[b + 2],
                             coords[c], coords[c + 1], coords[c + 2]) <= r2

    for i in range(i0, i1 + 1):
        for j in range(j0, j1 + 1):
            for k in range(k0, k1 + 1):
                bucket = cells.get((i, j, k))
                if not bucket:
                    continue
                for t in bucket:
                    dx = cxs[t] - px
                    dy = cys[t] - py
                    dz = czs[t] - pz
                    d2 = dx * dx + dy * dy + dz * dz
                    if d2 <= r2:
                        found.append(t)
                    elif d2 <= reach2 and exact(t):
                        found.append(t)
    for t in grid['big']:
        dx = cxs[t] - px
        dy = cys[t] - py
        dz = czs[t] - pz
        if dx * dx + dy * dy + dz * dz <= r2 or exact(t):
            found.append(t)
    return found


# --------------------------------------------------------------------------- #
# the sample lattice - how a brush marks area rather than triangles
# --------------------------------------------------------------------------- #

def tri_frame(s, key, t):
    """Cached 2D frame of one triangle: its lattice origin, in-plane axes, and its
    three corners expressed in that frame.

    THE ORIGIN IS THE CENTROID, not a vertex. That guarantees lattice point (0, 0)
    always lies inside the triangle, so a triangle covered by the brush can never
    fall between lattice points and get nothing. Anchored at a vertex, a facet
    narrower than the pitch is skipped entirely - measured: a 60 mm brush on a
    cylinder whose facets are 1.6 mm wide marked zero samples.
    """
    mesh = s['targets'][key]
    frames = mesh['frames']
    if t in frames:
        return frames[t]
    coords, idx = mesh['coords'], mesh['idx']
    a = idx[3 * t] * 3
    b = idx[3 * t + 1] * 3
    c = idx[3 * t + 2] * 3
    ax, ay, az = coords[a], coords[a + 1], coords[a + 2]
    bx, by, bz = coords[b], coords[b + 1], coords[b + 2]
    cx, cy, cz = coords[c], coords[c + 1], coords[c + 2]
    ex, ey, ez = bx - ax, by - ay, bz - az
    ln = math.sqrt(ex * ex + ey * ey + ez * ez)
    fx, fy, fz = cx - ax, cy - ay, cz - az
    nx, ny, nz = ey * fz - ez * fy, ez * fx - ex * fz, ex * fy - ey * fx
    nl = math.sqrt(nx * nx + ny * ny + nz * nz)
    if nl > 1e-300:
        nx, ny, nz = nx / nl, ny / nl, nz / nl
    else:
        nx = ny = nz = 0.0
    if ln < 1e-12 or (nx == 0.0 and ny == 0.0 and nz == 0.0):
        frames[t] = None            # degenerate sliver: nothing to sample
        return None
    e1 = (ex / ln, ey / ln, ez / ln)
    e2 = (ny * e1[2] - nz * e1[1], nz * e1[0] - nx * e1[2], nx * e1[1] - ny * e1[0])
    ox, oy, oz = (ax + bx + cx) / 3.0, (ay + by + cy) / 3.0, (az + bz + cz) / 3.0

    def uv(px, py, pz):
        wx, wy, wz = px - ox, py - oy, pz - oz
        return (wx * e1[0] + wy * e1[1] + wz * e1[2],
                wx * e2[0] + wy * e2[1] + wz * e2[2])

    corners = (uv(ax, ay, az), uv(bx, by, bz), uv(cx, cy, cz))
    longest = max(ln,
                  math.dist((bx, by, bz), (cx, cy, cz)),
                  math.dist((cx, cy, cz), (ax, ay, az)))
    fr = ((ox, oy, oz), e1, e2, (nx, ny, nz), corners, longest)
    frames[t] = fr
    return fr


def step_bucket(radius_cm, longest_cm):
    """Lattice pitch as a power of two.

    Bounded from above by a quarter of the brush radius, so a dab never examines more
    than about pi*16 lattice points per triangle however large the triangle is, and
    from above again by half the triangle so even a huge brush still resolves small
    facets. Bucketing to powers of two keeps the lattice stable while the brush is
    nudged about; a brush of a very different size lands in another bucket and gets
    its own lattice rather than trying to reconcile with the old one.
    """
    step = min(radius_cm / SAMPLES_ACROSS_RADIUS, max(longest_cm, 1e-9) * 0.5)
    return int(round(math.log(max(step, 1e-9), 2.0)))


def _inside(u, v, corners):
    (ua, va), (ub, vb), (uc, vc) = corners
    d1 = (u - ua) * (vb - va) - (v - va) * (ub - ua)
    d2 = (u - ub) * (vc - vb) - (v - vb) * (uc - ub)
    d3 = (u - uc) * (va - vc) - (v - vc) * (ua - uc)
    neg = (d1 < 0.0) or (d2 < 0.0) or (d3 < 0.0)
    pos = (d1 > 0.0) or (d2 > 0.0) or (d3 > 0.0)
    return not (neg and pos)


def _body_box(mesh):
    """Axis-aligned box of a target's vertices, cached with the shared arrays."""
    built = mesh['_built']
    box = built.get('box')
    if box is None:
        c = mesh['coords']
        xs, ys, zs = c[0::3], c[1::3], c[2::3]
        box = built['box'] = ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
    return box


def triangles_along(s, key, point, axis, radius_cm):
    """Triangles the brush TUBE touches: every triangle within radius of the view ray.

    This is what paint-through means. The surface brush is a sphere on the first hit,
    which on any part thicker than the brush never reaches the far wall - it only
    wraps a little further round the near side. Through, the brush is the screen
    disc pushed along the ray, so the opposite wall of a cylinder gets exactly the
    patch you see the ring over.

    The line is clipped to the body's box, and only grid cells whose centre lies
    within r + cell + half a cell diagonal of the line are opened: a gridded triangle
    lies within one cell of its centroid, so nothing touching the tube is missed.
    """
    grid = grid_for(s, key)
    mesh = s['targets'][key]
    cells, cell = grid['cells'], grid['cell']
    cxs, cys, czs = mesh['cx'], mesh['cy'], mesh['cz']
    coords, idx = mesh['coords'], mesh['idx']
    px, py, pz = point
    dx, dy, dz = axis
    r = radius_cm
    lo, hi = _body_box(mesh)
    # clip the line to the box grown by r (slab method)
    t0, t1 = -1e30, 1e30
    for p, d, a, b in ((px, dx, lo[0], hi[0]), (py, dy, lo[1], hi[1]), (pz, dz, lo[2], hi[2])):
        a -= r
        b += r
        if abs(d) < 1e-15:
            if p < a or p > b:
                return []
            continue
        ta, tb = (a - p) / d, (b - p) / d
        if ta > tb:
            ta, tb = tb, ta
        t0, t1 = max(t0, ta), min(t1, tb)
    if t0 > t1:
        return []
    pad = r + 2.0 * cell
    ax_, bx_ = px + dx * t0, px + dx * t1
    ay_, by_ = py + dy * t0, py + dy * t1
    az_, bz_ = pz + dz * t0, pz + dz * t1
    inv = 1.0 / cell
    i0, i1 = int(math.floor((min(ax_, bx_) - pad) * inv)), int(math.floor((max(ax_, bx_) + pad) * inv))
    j0, j1 = int(math.floor((min(ay_, by_) - pad) * inv)), int(math.floor((max(ay_, by_) + pad) * inv))
    k0, k1 = int(math.floor((min(az_, bz_) - pad) * inv)), int(math.floor((max(az_, bz_) + pad) * inv))
    cell_reach = r + cell * 1.8661
    cell_reach2 = cell_reach * cell_reach
    r2 = r * r
    tri_reach2 = (r + cell) * (r + cell)

    def line_d2(x, y, z):
        wx, wy, wz = x - px, y - py, z - pz
        w = wx * dx + wy * dy + wz * dz
        return wx * wx + wy * wy + wz * wz - w * w

    def reaches(t, d2):
        # the triangle's own reach from its centroid, not the cell bound: on a dense
        # scan that cuts the candidates ~3x, and each one costs a lattice walk
        cx, cy, cz = cxs[t], cys[t], czs[t]
        far = 0.0
        for v in idx[3 * t:3 * t + 3]:
            v *= 3
            ex, ey, ez = coords[v] - cx, coords[v + 1] - cy, coords[v + 2] - cz
            far = max(far, ex * ex + ey * ey + ez * ez)
        lim = r + math.sqrt(far)
        return d2 <= lim * lim

    found = []
    for i in range(i0, i1 + 1):
        x = (i + 0.5) * cell
        for j in range(j0, j1 + 1):
            y = (j + 0.5) * cell
            for k in range(k0, k1 + 1):
                bucket = cells.get((i, j, k))
                if not bucket:
                    continue
                if line_d2(x, y, (k + 0.5) * cell) > cell_reach2:
                    continue
                for t in bucket:
                    d2 = line_d2(cxs[t], cys[t], czs[t])
                    if d2 <= r2 or (d2 <= tri_reach2 and reaches(t, d2)):
                        found.append(t)
    for t in grid['big']:
        if reaches(t, line_d2(cxs[t], cys[t], czs[t])):
            found.append(t)
    return found


def sample_triangle(s, key, t, point, radius_cm, marks, erase, touched=None, axis=None):
    """Mark (or unmark) the lattice points of triangle `t` that the brush covers.

    The brush is a sphere; its intersection with the triangle's plane is a disc of
    radius sqrt(r^2 - d^2), and only lattice points inside BOTH that disc and the
    triangle are marked. That is what makes this paint a region of surface rather
    than a list of triangles.

    With `axis` (a unit view direction) the brush is instead the tube of radius r
    along the line through `point`: its trace on the triangle's plane is an ellipse,
    and a lattice point is marked when its distance to that line is <= r.
    """
    fr = tri_frame(s, key, t)
    if fr is None:
        return 0
    (ox, oy, oz), e1, e2, n, corners, longest = fr
    wx, wy, wz = point[0] - ox, point[1] - oy, point[2] - oz
    d = wx * n[0] + wy * n[1] + wz * n[2]
    u0 = wx * e1[0] + wy * e1[1] + wz * e1[2]
    v0 = wx * e2[0] + wy * e2[1] + wz * e2[2]
    if axis is not None:
        return _sample_tube(t, corners, longest, u0, v0, d, n, e1, e2, axis,
                            radius_cm, marks, erase, touched)
    if abs(d) >= radius_cm:
        return 0
    rho = math.sqrt(radius_cm * radius_cm - d * d)

    bucket = step_bucket(radius_cm, longest)
    step = 2.0 ** bucket
    # The disc is clipped to the triangle's own bounding box before the walk. On a
    # dense scan the brush disc is ~50 pitches across while each triangle is ~2, so
    # walking the disc tested ~2500 lattice points per triangle to keep one or two -
    # 150-400 ms a dab on a 680k-triangle radius. One pitch of padding each side
    # keeps the result identical: _inside still decides every point.
    (ua, va), (ub, vb), (uc, vc) = corners
    i0 = max(int(math.floor((u0 - rho) / step)), int(math.floor(min(ua, ub, uc) / step)) - 1)
    i1 = min(int(math.ceil((u0 + rho) / step)), int(math.ceil(max(ua, ub, uc) / step)) + 1)
    j0 = max(int(math.floor((v0 - rho) / step)), int(math.floor(min(va, vb, vc) / step)) - 1)
    j1 = min(int(math.ceil((v0 + rho) / step)), int(math.ceil(max(va, vb, vc) / step)) + 1)
    rho2 = rho * rho
    changed = 0
    for i in range(i0, i1 + 1):
        u = i * step
        du = u - u0
        if du * du > rho2:
            continue
        for j in range(j0, j1 + 1):
            v = j * step
            dv = v - v0
            if du * du + dv * dv > rho2:
                continue
            if not _inside(u, v, corners):
                continue
            mark = (t, bucket, i, j)
            if erase:
                if mark in marks:
                    marks.discard(mark)
                    changed += 1
                    if touched is not None:
                        touched.append(mark)
            elif mark not in marks:
                marks.add(mark)
                changed += 1
                if touched is not None:
                    touched.append(mark)
    return changed


def _sample_tube(t, corners, longest, u0, v0, h, n, e1, e2, axis, radius_cm, marks,
                 erase, touched):
    """sample_triangle for the through brush. Same lattice, same mark keys, so a
    through stroke and a surface stroke paint and erase each other's samples.

    In the triangle frame the brush point is (u0, v0, h). For a lattice point at
    (u, v, 0), w = (u-u0) e1 + (v-v0) e2 - h n and its squared distance to the line
    is |w|^2 - (w.axis)^2. The walk is clipped to the bounding box of the ellipse
    (semi-axes r/|cos| and r) and to the triangle's own box.
    """
    a = axis[0] * e1[0] + axis[1] * e1[1] + axis[2] * e1[2]
    b = axis[0] * e2[0] + axis[1] * e2[1] + axis[2] * e2[2]
    c = axis[0] * n[0] + axis[1] * n[1] + axis[2] * n[2]
    r = radius_cm
    r2 = r * r
    s2 = a * a + b * b
    if s2 < 1e-24:                            # looking straight down the normal
        uc, vc, hu, hv = u0, v0, r, r
    else:
        cc = max(abs(c), 1e-9)
        uc = u0 - h * a / cc * (1.0 if c >= 0.0 else -1.0)
        vc = v0 - h * b / cc * (1.0 if c >= 0.0 else -1.0)
        big = r / cc                           # semi-axis along the projected axis
        hu = math.sqrt((big * a) ** 2 + (r * b) ** 2) / math.sqrt(s2)
        hv = math.sqrt((big * b) ** 2 + (r * a) ** 2) / math.sqrt(s2)
    bucket = step_bucket(radius_cm, longest)
    step = 2.0 ** bucket
    (ua, va), (ub, vb), (uc_, vc_) = corners
    i0 = max(int(math.floor((uc - hu) / step)), int(math.floor(min(ua, ub, uc_) / step)) - 1)
    i1 = min(int(math.ceil((uc + hu) / step)), int(math.ceil(max(ua, ub, uc_) / step)) + 1)
    j0 = max(int(math.floor((vc - hv) / step)), int(math.floor(min(va, vb, vc_) / step)) - 1)
    j1 = min(int(math.ceil((vc + hv) / step)), int(math.ceil(max(va, vb, vc_) / step)) + 1)
    hc = h * c
    h2 = h * h
    changed = 0
    for i in range(i0, i1 + 1):
        u = i * step
        du = u - u0
        for j in range(j0, j1 + 1):
            v = j * step
            dv = v - v0
            wd = du * a + dv * b - hc
            if du * du + dv * dv + h2 - wd * wd > r2:
                continue
            if not _inside(u, v, corners):
                continue
            mark = (t, bucket, i, j)
            if erase:
                if mark in marks:
                    marks.discard(mark)
                    changed += 1
                    if touched is not None:
                        touched.append(mark)
            elif mark not in marks:
                marks.add(mark)
                changed += 1
                if touched is not None:
                    touched.append(mark)
    return changed


def sample_position(s, key, mark):
    """Rebuild a marked sample's position, normal and area from its lattice index."""
    t, bucket, i, j = mark
    fr = tri_frame(s, key, t)
    if fr is None:
        return None
    (ox, oy, oz), e1, e2, n, _corners, _longest = fr
    step = 2.0 ** bucket
    u = i * step
    v = j * step
    return ((ox + e1[0] * u + e2[0] * v,
             oy + e1[1] * u + e2[1] * v,
             oz + e1[2] * u + e2[2] * v), n, step * step, e1, e2, step)


# --------------------------------------------------------------------------- #
# turning a cursor position into a point on the model
# --------------------------------------------------------------------------- #

def ray_from_view(vp, pt2d, s=None):
    """Ray through a viewport point, as (origin, direction) in model cm.

    viewToModelSpace gives a point ON the ray at an unspecified depth, but not the
    direction, and the direction differs between a perspective and an orthographic
    camera. Rather than trusting cameraType - "perspective with ortho faces" behaves
    as either one depending on the current view - both candidates are built and the
    one that reprojects back onto the cursor is kept. That test is two projections
    and removes the whole question.
    """
    p = vp.viewToModelSpace(pt2d)
    cam = vp.camera
    eye = cam.eye
    view_dir = adsk.core.Vector3D.create(cam.target.x - eye.x, cam.target.y - eye.y,
                                         cam.target.z - eye.z)
    view_dir.normalize()
    to_p = adsk.core.Vector3D.create(p.x - eye.x, p.y - eye.y, p.z - eye.z)

    # THE ORTHOGRAPHIC ORIGIN MUST BE PULLED BACK TO THE EYE PLANE.
    # viewToModelSpace returns a point on the ray at an arbitrary depth, and in
    # practice that depth is the target - i.e. somewhere in the middle of the model.
    # A ray starting there misses everything between it and the camera, which is
    # exactly the half of a part you are looking at. Measured: painting the near side
    # of a cylinder scored 0 hits, and the far side scored fine.
    fwd = (view_dir.x, view_dir.y, view_dir.z)
    focal = max(eye.distanceTo(cam.target), 1.0)

    # THE ORTHOGRAPHIC ORIGIN MUST BE PULLED BACK IN FRONT OF THE EYE.
    # viewToModelSpace returns a point on the ray at an arbitrary depth. A ray
    # starting there misses everything between it and the camera - exactly the half
    # of the part you are looking at. Solving for origin_along = -focal relative to
    # the eye puts the start one focal length in front of the camera wherever the
    # unprojected point happened to land, behind the eye included.
    along = fp_fit.dot((p.x - eye.x, p.y - eye.y, p.z - eye.z), fwd)
    back = along + focal
    ortho_origin = adsk.core.Point3D.create(p.x - view_dir.x * back,
                                            p.y - view_dir.y * back,
                                            p.z - view_dir.z * back)

    candidates = []
    if to_p.length > 1e-9:
        # ... and the perspective direction must be forced to point INTO the screen.
        # When viewToModelSpace lands behind the eye, eye->p points backwards, and
        # the reprojection test below cannot catch it: under an orthographic
        # projection a point behind the camera lands on the very same pixel. Measured
        # as dir = (0, -0.99, 0.13) on a camera looking down +Y - every ray missed.
        if fp_fit.dot((to_p.x, to_p.y, to_p.z), fwd) < 0.0:
            to_p = adsk.core.Vector3D.create(-to_p.x, -to_p.y, -to_p.z)
        to_p.normalize()
        candidates.append(('perspective', eye, to_p))
    candidates.append(('orthographic', ortho_origin, view_dir))

    # Deliberately NOT cached. The test is two projections, and the answer changes
    # the moment the view switches between an ortho face and a perspective view -
    # a cached mode would then aim the brush somewhere else entirely. Measured: the
    # losing candidate is ~600 px out at the edge of the viewport.
    scale = max(1.0, eye.distanceTo(cam.target)) * 0.1
    best, best_err = None, None
    for mode, origin, d in candidates:
        probe = adsk.core.Point3D.create(origin.x + d.x * scale, origin.y + d.y * scale,
                                         origin.z + d.z * scale)
        back = vp.modelToViewSpace(probe)
        if back is None:
            continue
        err = math.hypot(back.x - pt2d.x, back.y - pt2d.y)
        if best_err is None or err < best_err:
            best, best_err = (mode, origin, d), err
    if best is None:
        return eye, view_dir
    if s is not None:
        s['ray_mode'] = best[0]          # reporting only; never read back
    return best[1], best[2]


def hit_model(app, s, origin, direction, allowed=None):
    """Nearest point where the ray meets a paintable body. (point, key) or None.

    Fusion does the intersection natively - calculateCollisionsWithRay for a mesh
    body, findBRepUsingRay for the solids - which is both faster and more faithful
    to what is on screen than re-deriving it from the display mesh in Python.
    """
    best = None
    design = adsk.fusion.Design.cast(app.activeProduct)
    root = design.rootComponent

    for key, mesh in s['targets'].items():
        if allowed is not None and key != allowed:
            continue
        if not mesh['is_mesh']:
            continue
        try:
            pts = mesh['body'].calculateCollisionsWithRay(origin, direction)
        except Exception:
            continue
        for p in pts:
            d = origin.distanceTo(p)
            if best is None or d < best[0]:
                best = (d, (p.x, p.y, p.z), key)
            break

    try:
        hits = adsk.core.ObjectCollection.create()
        ents = root.findBRepUsingRay(origin, direction,
                                     adsk.fusion.BRepEntityTypes.BRepFaceEntityType,
                                     -1, True, hits)
    except Exception:
        ents = None
    if ents:
        for i in range(ents.count):
            face = ents.item(i)
            try:
                key = body_key(face.body)
            except Exception:
                continue
            if key not in s['targets']:
                continue
            if allowed is not None and key != allowed:
                continue
            p = hits.item(i)
            d = origin.distanceTo(p)
            if best is None or d < best[0]:
                best = (d, (p.x, p.y, p.z), key)
    if best is None:
        return None
    return best[1], best[2]


# --------------------------------------------------------------------------- #
# the brush
# --------------------------------------------------------------------------- #

def paint_at(app, s, pt2d, through, erase, diameter_mm, scope, viewport=None):
    """One dab. THE only path by which anything gets painted.

    through : False keeps the dab on the surface facing you - a triangle is taken
              only if its normal opposes the ray. True paints everything within the
              brush radius of the ray line - the screen disc pushed through the
              part - so the far wall gets the patch the ring is over, whatever the
              thickness. (It used to be the same sphere with the facing test off,
              which never reached the far wall of anything thicker than the brush.)
    """
    vp = viewport or app.activeViewport
    ensure_targets(app, s, max_age=1.0)
    if not s['targets']:
        return {'painted': 0, 'reason': 'nothing visible to paint on',
                'added': {}, 'erased': False}

    origin, direction = ray_from_view(vp, pt2d, s)
    allowed = s['locked'] if scope == SCOPE_ONE else None
    hit = hit_model(app, s, origin, direction, allowed)
    if hit is None:
        return {'painted': 0, 'reason': 'the brush is not over the model',
                'added': {}, 'erased': False}
    point, key = hit

    if scope == SCOPE_ONE and s['locked'] is None:
        s['locked'] = key
    keys = [s['locked']] if (scope == SCOPE_ONE and s['locked']) else list(s['targets'])

    radius = diameter_mm * MM * 0.5
    dir_t = (direction.x, direction.y, direction.z)
    dl = math.sqrt(dir_t[0] ** 2 + dir_t[1] ** 2 + dir_t[2] ** 2) or 1.0
    axis = (dir_t[0] / dl, dir_t[1] / dl, dir_t[2] / dl) if through else None
    changed = 0
    added = {}
    erased = False
    for k in keys:
        if k not in s['targets']:
            continue
        # With "All visible bodies", only bodies the brush can reach: building the
        # mesh of every visible body on the first dab is seconds on an assembly.
        if k != key and not _may_reach(s['targets'][k], point, axis, radius):
            continue
        if mesh_for(s, k) is None:
            continue
        if through:
            got = triangles_along(s, k, point, axis, radius)
        else:
            got = triangles_near(s, k, point, radius)
        if not got:
            continue
        marks = s['samples'].setdefault(k, set())
        # what THIS dab added, so the overlay can append a few quads instead of
        # rebuilding the whole patch every dab
        fresh = []
        for t in got:
            if not through:
                # facing test: the far wall of a closed body has its normal pointing
                # away from the camera, so this is what keeps a dab on the near side
                fr = tri_frame(s, k, t)
                if fr is None:
                    continue
                n = fr[3]
                if n[0] * dir_t[0] + n[1] * dir_t[1] + n[2] * dir_t[2] >= 0.0:
                    continue
            changed += sample_triangle(s, k, t, point, radius, marks, erase, fresh, axis)
        if fresh:
            if erase:
                erased = True
            else:
                added[k] = fresh
    s['dabs'] += 1
    s['last_dab'] = point
    return {'painted': changed, 'total': painted_count(s), 'point': point,
            'body': s['targets'][key]['name'], 'ray_mode': s['ray_mode'],
            'added': added, 'erased': erased}


def _may_reach(m, point, axis, radius):
    """False only when the brush certainly misses this body. Conservative: the body
    is taken as the sphere around its bounding box, and the brush as a sphere of
    `radius` at `point` (or, with `axis`, the infinite tube along it)."""
    sph = m.get('sphere')
    if sph is None:
        try:
            bb = m['body'].boundingBox
            lo, hi = bb.minPoint, bb.maxPoint
            c = ((lo.x + hi.x) * 0.5, (lo.y + hi.y) * 0.5, (lo.z + hi.z) * 0.5)
            r = 0.5 * math.sqrt((hi.x - lo.x) ** 2 + (hi.y - lo.y) ** 2 + (hi.z - lo.z) ** 2)
            sph = m['sphere'] = (c, r)
        except Exception:
            return True
    c, r = sph
    d = (c[0] - point[0], c[1] - point[1], c[2] - point[2])
    if axis is not None:
        a = d[0] * axis[0] + d[1] * axis[1] + d[2] * axis[2]
        d = (d[0] - a * axis[0], d[1] - a * axis[1], d[2] - a * axis[2])
    return d[0] * d[0] + d[1] * d[1] + d[2] * d[2] <= (r + radius) ** 2


def painted_count(s):
    return sum(len(v) for v in s['samples'].values())


def painted_area_mm2(s):
    """Roughly how much surface is marked. Approximate on purpose: each triangle
    carries its own lattice anchored on its own centroid, so along a shared edge the
    two lattices do not interlock and the cells there overlap a little."""
    total = 0.0
    for marks in s['samples'].values():
        for (_t, b, _i, _j) in marks:
            step = 2.0 ** b
            total += step * step
    return total * CM * CM


def clear_paint(s):
    s['samples'] = {}
    s['locked'] = None
    s['fit'] = None
    s['fit_error'] = None


# --------------------------------------------------------------------------- #
# painted triangles -> the numbers the fit wants
# --------------------------------------------------------------------------- #

def painted_geometry(s):
    """The marked samples as points, normals and area weights.

    One point per marked lattice cell, carrying its parent triangle's normal and the
    cell's area. Every point lies inside the region the brush actually covered, which
    is the whole reason the lattice exists - fitting a triangle's corners instead
    would drag in surface the brush never touched.

    On a mesh body the samples are exactly on the surface, because the triangles ARE
    the surface. On a BRep body they lie on the display tessellation, so a point in
    the middle of a coarse facet sits inside the true face by the usual chord amount;
    the reported deviation shows it rather than hiding it.
    """
    verts, weights, normals = [], [], []
    for key, marks in s['samples'].items():
        if not marks:
            continue
        for mark in marks:
            got = sample_position(s, key, mark)
            if got is None:
                continue
            pos, n, area, _e1, _e2, _step = got
            verts.append(pos)
            normals.append(n)
            weights.append(area)
    return verts, weights, normals


def run_fit(s):
    """Fit the painted patch. Stores the result on the session; never raises."""
    s['fit'] = None
    s['fit_error'] = None
    verts, weights, normals = painted_geometry(s)
    if len(verts) < 3:
        s['fit_error'] = 'paint some surface first'
        return None
    try:
        if s['kind'] == 'cylinder':
            s['fit'] = fp_fit.fit_cylinder(verts, normals=normals, weights=weights)
        else:
            mean_n = [0.0, 0.0, 0.0]
            for n, w in zip(normals, weights):
                mean_n[0] += n[0] * w
                mean_n[1] += n[1] * w
                mean_n[2] += n[2] * w
            s['fit'] = fp_fit.fit_plane(verts, weights=weights, hint_normal=tuple(mean_n))
    except fp_fit.FitError as exc:
        s['fit_error'] = str(exc)
    except Exception:
        s['fit_error'] = short_error(traceback.format_exc())
    return s['fit']


# --------------------------------------------------------------------------- #
# a plane parallel to the screen
# --------------------------------------------------------------------------- #

VIEW_POINT_CM = 2.0             # half side of the preview when a bare point is picked


def view_mode(s):
    return s is not None and s.get('method') == METHOD_VIEW


def _centroid_of_body(body):
    """(point, volume, mass, area) of one body, in assembly coordinates. A mesh has
    no mass of its own (None); an open mesh or a surface has volume 0."""
    if _is_mesh_body(body):
        try:
            closed = bool(body.isClosed)
        except Exception:
            closed = False
        tm = triangle_mesh(body)
        if tm is None:
            raise fp_fit.FitError('%s has no readable mesh' % body.name)
        c, size = fp_fit.mesh_centroid(tm.nodeCoordinatesAsDouble, tm.nodeIndices, closed)
        return c, (size if closed else 0.0), None, (0.0 if closed else size)
    if not body.isSolid:
        tm = triangle_mesh(body)
        if tm is None:
            raise fp_fit.FitError('%s has no readable mesh' % body.name)
        c, size = fp_fit.mesh_centroid(tm.nodeCoordinatesAsDouble, tm.nodeIndices, False)
        return c, 0.0, None, size
    # From the native body, moved by hand: that leaves no doubt about which
    # coordinate system the answer is in when the body sits in a moved component.
    ctx = body.assemblyContext
    native = body.nativeObject if ctx else body
    pp = native.getPhysicalProperties(
        adsk.fusion.CalculationAccuracy.HighCalculationAccuracy)
    p = pp.centerOfMass.copy()
    if ctx:
        p.transformBy(ctx.transform2)
    return (p.x, p.y, p.z), pp.volume, pp.mass, 0.0


def _occurrence_bodies(occ):
    out = []
    for coll in (occ.bRepBodies, occ.meshBodies):
        out.extend(b for b in coll if b.isVisible)
    for child in occ.childOccurrences:
        if child.isVisible:
            out.extend(_occurrence_bodies(child))
    return out


def object_centre(ent):
    """Centre of mass of a body or component: (point, how it was worked out).

    Several bodies are weighted by mass when all of them have one, by volume when
    there are meshes among them, by area when nothing encloses a volume.
    """
    occ = adsk.fusion.Occurrence.cast(ent)
    bodies = _occurrence_bodies(occ) if occ else [ent]
    if not bodies:
        raise fp_fit.FitError('%s has no visible bodies' % ent.name)
    got = [_centroid_of_body(b) for b in bodies]
    if all(g[2] for g in got):
        weights, how = [g[2] for g in got], 'centre of mass'
    elif any(g[1] > 0.0 for g in got):
        weights, how = [g[1] for g in got], 'centre of volume'
        if any(g[1] <= 0.0 for g in got):
            how += ', open bodies ignored'
    else:
        weights, how = [g[3] for g in got], 'centre of the surface: it is not closed'
    total = sum(weights)
    return tuple(sum(w * g[0][i] for w, g in zip(weights, got)) / total
                 for i in range(3)), how


def resolve_origin(sel, origin_kind):
    """What was picked -> {'point', 'name', 'how', 'half'} in assembly cm."""
    ent = sel.entity
    half = VIEW_POINT_CM

    def half_of(e):
        bb = e.boundingBox
        return max(bb.minPoint.distanceTo(bb.maxPoint) * 0.5, 0.05)

    if origin_kind == ORIGIN_OBJECT:
        point, how = object_centre(ent)
        return {'point': point, 'name': ent.name, 'how': how, 'half': half_of(ent)}

    if adsk.fusion.BRepVertex.cast(ent):
        p, name, how = ent.geometry, ent.body.name, 'vertex'
        half = half_of(ent.body)
    elif adsk.fusion.SketchPoint.cast(ent):
        p, name, how = ent.worldGeometry, ent.parentSketch.name, 'sketch point'
    elif adsk.fusion.ConstructionPoint.cast(ent):
        p, name, how = ent.geometry, ent.name, 'construction point'
    else:                               # a face or a mesh: the very spot clicked
        face = adsk.fusion.BRepFace.cast(ent)
        body = face.body if face else ent
        p, name, how = sel.point, body.name, 'point on the surface'
        half = half_of(body)
        bb, tol = body.boundingBox, half * 0.01 + 0.01
        if p is None or any(getattr(p, a) < getattr(bb.minPoint, a) - tol
                            or getattr(p, a) > getattr(bb.maxPoint, a) + tol
                            for a in 'xyz'):
            raise fp_fit.FitError('click the point on the model, not in the browser')
    return {'point': (p.x, p.y, p.z), 'name': name, 'how': how, 'half': half}


def view_plane(camera, origin):
    """The plane through `origin` parallel to the screen, shaped like a fit so that
    everything downstream treats it as one. The normal points at the viewer, u to
    the right of the screen, v up."""
    e, t, up = camera.eye, camera.target, camera.upVector
    n = fp_fit.unit((e.x - t.x, e.y - t.y, e.z - t.z))
    u = fp_fit.unit(fp_fit.cross((up.x, up.y, up.z), n))
    v = fp_fit.cross(n, u)
    h = origin['half']
    return {'kind': 'plane', 'view': True, 'origin': origin['point'], 'normal': n,
            'u': u, 'v': v, 'u_min': -h, 'u_max': h, 'v_min': -h, 'v_max': h,
            'rms': 0.0, 'max_dev': 0.0, 'points': 1}


def update_view_fit(app, s, camera=None):
    s['fit'] = None
    if s.get('origin'):
        s['fit'] = view_plane(camera or app.activeViewport.camera, s['origin'])
    return s['fit']


def _view_report(s):
    head = ('<b>Plane parallel to the screen</b><br/>It is created with the view you '
            'have when you press Create: you can keep orbiting after picking.')
    if s.get('fit_error'):
        return head + '<br/><br/><b>No origin:</b> %s' % _esc(s['fit_error'])
    o = s.get('origin')
    if not o:
        return head + '<br/><br/><b>Pick the origin.</b>'
    return head + '<br/><br/>Origin  %s (%s)<br/>%.3f, %.3f, %.3f mm' % (
        (_esc(o['name']), _esc(o['how'])) + tuple(c * CM for c in o['point']))


def _set_origin_filters(sel, origin_kind):
    sel.clearSelectionFilter()
    for f in ORIGIN_FILTERS[origin_kind]:
        sel.addSelectionFilter(f)


def _apply_method(inputs, s):
    """Show the inputs of the chosen method only, and give the pick its focus."""
    view = view_mode(s)
    pts = points_mode(s)
    for cid in ('scope', 'diameter', 'through', 'clear', 'keep_paint'):
        ci = inputs.itemById(cid)
        if ci:
            ci.isVisible = not (view or pts)
    for cid in ('space', 'clear_points'):
        ci = inputs.itemById(cid)
        if ci:
            ci.isVisible = pts
    place_triad(inputs, s)              # hides it outside this method
    for cid in ('origin_kind', 'origin'):
        ci = inputs.itemById(cid)
        if ci:
            ci.isVisible = view
            ci.isEnabled = view
    sel = inputs.itemById('origin')
    if sel:
        try:
            if not view and sel.selectionCount:
                sel.clearSelection()
            sel.hasFocus = view
        except Exception:
            pass


def _read_origin(app, inputs, s):
    s['origin'] = None
    s['fit_error'] = None
    sel = inputs.itemById('origin')
    if sel and sel.selectionCount:
        try:
            s['origin'] = resolve_origin(
                sel.selection(0),
                _dropdown(inputs, 'origin_kind', ORIGINS, DEFAULTS['origin_kind']))
        except fp_fit.FitError as exc:
            s['fit_error'] = str(exc)
        except Exception:
            log(traceback.format_exc())
            s['fit_error'] = short_error(traceback.format_exc())
    update_view_fit(app, s)


def _on_view_input(app, inputs, s, changed_id):
    """Input changes that belong to the plane-from-the-view method. True if handled."""
    if changed_id == 'method':
        s['method'] = _dropdown(inputs, 'method', METHODS, DEFAULTS['method'])
        s['stroke'] = False
        _apply_method(inputs, s)
        s['origin'] = None
        s['fit_error'] = None
        if view_mode(s):
            s['fit'] = None
        elif points_mode(s):
            update_points_fit(s)        # the points survive a trip to another method
            place_triad(inputs, s)
        elif painted_count(s):
            run_fit(s)
        else:
            s['fit'] = None
    elif changed_id == 'origin_kind' and view_mode(s):
        sel = inputs.itemById('origin')
        sel.clearSelection()
        _set_origin_filters(
            sel, _dropdown(inputs, 'origin_kind', ORIGINS, DEFAULTS['origin_kind']))
        sel.hasFocus = True
        _read_origin(app, inputs, s)
    elif changed_id == 'origin' and view_mode(s):
        _read_origin(app, inputs, s)
    else:
        return False
    _refresh_info(inputs, s)
    return True


class _CameraChanged(adsk.core.CameraEventHandler):
    def notify(self, args):
        on_camera(args)


def on_camera(args):
    """Keep the preview parallel to the screen while the user orbits."""
    try:
        s = session()
        if points_mode(s):
            _points_camera(s, args.viewport)
            return
        if not view_mode(s) or not s.get('origin'):
            return
        app = adsk.core.Application.get()
        vp = args.viewport
        update_view_fit(app, s, vp.camera if vp else None)
        _place_view_ring(app, s)
    except Exception:
        log(traceback.format_exc())


SCREEN_TRIAD_S = 0.05           # re-aim a screen-space triad at most every 50 ms


def _points_camera(s, vp):
    """In screen space the triad's axes follow the camera while orbiting."""
    if s.get('space') != SPACE_VIEW or s.get('sel') is None or s.get('down'):
        return
    now = time.perf_counter()
    if now - s.get('last_triad', 0.0) < SCREEN_TRIAD_S:
        return
    s['last_triad'] = now
    cmd = getattr(state(), 'command', None)
    if cmd is None:
        return
    place_triad(cmd.commandInputs, s, vp.camera if vp else None)
    # if that write wiped the graphics this rebuilds them; otherwise nothing moves
    update_points_graphics(adsk.core.Application.get(), s)


def _place_view_ring(app, s):
    """The preview square. Built once and moved by its matrix, like the brush ring:
    this runs on every camera event."""
    f = s.get('fit')
    if not f:
        return
    st = state()
    o, u, v, n, h = f['origin'], f['u'], f['v'], f['normal'], f['u_max']
    m = adsk.core.Matrix3D.create()
    m.setWithArray([u[0] * h, v[0] * h, n[0] * h, o[0],
                    u[1] * h, v[1] * h, n[1] * h, o[1],
                    u[2] * h, v[2] * h, n[2] * h, o[2],
                    0.0, 0.0, 0.0, 1.0])
    ring = getattr(st, 'g_view', None)
    try:
        if ring:
            ring.transform = m
            return
    except Exception:
        pass                            # wiped by a dialog write: build it again
    st.g_view = None
    cg = graphics_root(app)
    if cg is None:
        return
    # a square, and a cross marking the origin
    c = 0.12
    cgc = adsk.fusion.CustomGraphicsCoordinates.create(
        [-1.0, -1.0, 0.0, 1.0, -1.0, 0.0, 1.0, 1.0, 0.0, -1.0, 1.0, 0.0,
         -c, 0.0, 0.0, c, 0.0, 0.0, 0.0, -c, 0.0, 0.0, c, 0.0])
    ring = _solid(cg.add().addLines(cgc, [0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 6, 7], False),
                  FIT_COLOUR, 3)
    ring.weight = 2.0
    ring.transform = m
    st.g_view = ring


def _detach_camera(app):
    """cameraChanged belongs to the APPLICATION, not to the command: unless it is
    removed by hand it outlives the dialog."""
    st = state()
    h = getattr(st, 'camera_handler', None)
    if h is not None:
        try:
            app.cameraChanged.remove(h)
        except Exception:
            pass
    st.camera_handler = None


def _attach_camera(app):
    _detach_camera(app)
    h = _CameraChanged()
    app.cameraChanged.add(h)
    state().camera_handler = h


# --------------------------------------------------------------------------- #
# a plane through three points the user moves around
# --------------------------------------------------------------------------- #
# Click on the model to drop a point (three in all), click a point to select it,
# drag Fusion's own triad to move it. The triad's axes follow the plane, the world
# or the screen. Nothing is created until Create: until then it is all graphics.

def points_mode(s):
    return s is not None and s.get('method') == METHOD_POINTS


def update_points_fit(s):
    s['fit'] = None
    s['fit_error'] = None
    if len(s['points']) == 3:
        try:
            s['fit'] = fp_fit.plane_from_points(*s['points'])
        except fp_fit.FitError as exc:
            s['fit_error'] = str(exc)
    return s['fit']


def _fusion_icon_dir(name):
    """The folder of one of Fusion's Coordinate Space icons in the running install,
    or '' if this build keeps them somewhere else. Found by walking up from the adsk
    package: the layout differs between the Mac bundle and the Windows install."""
    rel = os.path.join('Fusion', 'Fusion', 'UI', 'FusionUI', 'Resources', 'TSpline',
                       'TSplineEdit', 'CoordinateSpace', name)
    # adsk.core, not adsk: adsk is a namespace package (no __init__), __file__ None
    try:
        d = os.path.dirname(os.path.abspath(adsk.core.__file__))
    except Exception:
        return ''
    for _ in range(8):
        for mid in (os.path.join('Libraries', 'Applications'), 'Applications', ''):
            p = os.path.join(d, mid, rel)
            if os.path.isfile(os.path.join(p, '16x16.png')):
                return p
        d = os.path.dirname(d)
    return ''


def _add_space_input(inputs, chosen):
    """A row of three icon buttons, like Edit Form's Coordinate Space. If Fusion's
    icons cannot be found, a plain dropdown with the same id and labels."""
    dirs = {k: _fusion_icon_dir(v) for k, v in SPACE_ICONS.items()}
    if all(dirs.values()):
        row = inputs.addButtonRowCommandInput('space', 'Move in', False)
        for label in SPACES:
            row.listItems.add(label, label == chosen, dirs[label])
    else:
        log('coordinate space icons not found; using a dropdown')
        row = inputs.addDropDownCommandInput(
            'space', 'Move in', adsk.core.DropDownStyles.TextListDropDownStyle)
        for label in SPACES:
            row.listItems.add(label, label == chosen)
    row.tooltip = 'The axes the arrows move the selected point along.'
    row.tooltipDescription = (
        '<b>Plane</b>: the plane through the three points - in plane, or along '
        'its normal to tilt it.<br/><b>World</b>: the X, Y, Z of the design.<br/>'
        '<b>Screen</b>: right, up and towards you, as you look at it now.')
    return row


def _add_triad(inputs):
    triad = inputs.addTriadCommandInput('triad', adsk.core.Matrix3D.create())
    triad.hideAll()
    for attr in ('isXTranslationVisible', 'isYTranslationVisible',
                 'isZTranslationVisible', 'isXYPlaneTranslationVisible',
                 'isXZPlaneTranslationVisible', 'isYZPlaneTranslationVisible',
                 'isOriginTranslationVisible'):
        try:
            setattr(triad, attr, True)
        except Exception:
            log('triad: no %s' % attr)
    triad.isVisible = False
    return triad


def _space_axes(s, camera=None):
    """(x, y, z) unit axes for the triad in the chosen coordinate system."""
    space = s.get('space')
    if space == SPACE_VIEW:
        cam = camera or adsk.core.Application.get().activeViewport.camera
        e, t, up = cam.eye, cam.target, cam.upVector
        z = fp_fit.unit((e.x - t.x, e.y - t.y, e.z - t.z))
        x = fp_fit.unit(fp_fit.cross((up.x, up.y, up.z), z))
        return x, fp_fit.cross(z, x), z
    f = s.get('fit')
    if space == SPACE_PLANE and f:
        return f['u'], f['v'], f['normal']
    # World - and Plane while there is no plane yet
    return (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def place_triad(inputs, s, camera=None):
    """Put the triad on the selected point, axes per the chosen space. Writing it
    wipes the custom graphics, like any input write: redraw after calling this."""
    triad = inputs.itemById('triad')
    if triad is None:
        return
    sel = s.get('sel')
    if not points_mode(s) or sel is None or sel >= len(s['points']):
        triad.isVisible = False
        return
    x, y, z = _space_axes(s, camera)
    m = adsk.core.Matrix3D.create()
    m.setWithCoordinateSystem(adsk.core.Point3D.create(*s['points'][sel]),
                              adsk.core.Vector3D.create(*x),
                              adsk.core.Vector3D.create(*y),
                              adsk.core.Vector3D.create(*z))
    triad.transform = m
    triad.isVisible = True
    triad.isEnabled = True


def _on_triad(s, inputs):
    """The user dragged the triad (or typed in its fields): move the point."""
    s['triad_moved'] = True
    sel = s.get('sel')
    triad = inputs.itemById('triad')
    if triad is None or sel is None or sel >= len(s['points']):
        return
    try:
        if not triad.isValidExpressions:
            return
    except Exception:
        pass
    o = triad.transform.getAsCoordinateSystem()[0]
    s['points'][sel] = (o.x, o.y, o.z)
    update_points_fit(s)


def screen_of(vp, p):
    q = vp.modelToViewSpace(adsk.core.Point3D.create(*p))
    return (q.x, q.y) if q is not None else None


def pick_point(s, vp, pt2d):
    """Index of the point under the cursor, or None."""
    best = None
    for i, p in enumerate(s['points']):
        q = screen_of(vp, p)
        if q is None:
            continue
        d = math.hypot(q[0] - pt2d.x, q[1] - pt2d.y)
        if d <= PICK_PX and (best is None or d < best[0]):
            best = (d, i)
    return best[1] if best else None


def first_hit(app, origin, direction):
    """Nearest point where the ray meets any visible body, or None."""
    design = adsk.fusion.Design.cast(app.activeProduct)
    best = None
    try:
        hits = adsk.core.ObjectCollection.create()
        ents = design.rootComponent.findBRepUsingRay(
            origin, direction, adsk.fusion.BRepEntityTypes.BRepFaceEntityType,
            -1, True, hits)
        for i in range(ents.count if ents else 0):
            p = hits.item(i)
            d = origin.distanceTo(p)
            if best is None or d < best[0]:
                best = (d, (p.x, p.y, p.z))
    except Exception:
        pass
    for b in visible_bodies(app):
        if not _is_mesh_body(b):
            continue
        try:
            for p in b.calculateCollisionsWithRay(origin, direction):
                d = origin.distanceTo(p)
                if best is None or d < best[0]:
                    best = (d, (p.x, p.y, p.z))
                break
        except Exception:
            pass
    return best[1] if best else None


def point_at_click(app, s, vp, pt2d):
    """Where a click drops a point: on the model under the cursor; off the model, on
    a plane facing the screen through the points so far (or the view target)."""
    origin, d = ray_from_view(vp, pt2d, s)
    hit = first_hit(app, origin, d)
    if hit:
        return hit
    cam = vp.camera
    n = (cam.eye.x - cam.target.x, cam.eye.y - cam.target.y, cam.eye.z - cam.target.z)
    if s['points']:
        k = 1.0 / len(s['points'])
        through = tuple(sum(p[i] for p in s['points']) * k for i in range(3))
    else:
        through = (cam.target.x, cam.target.y, cam.target.z)
    o, dd = (origin.x, origin.y, origin.z), (d.x, d.y, d.z)
    den = fp_fit.dot(dd, n)
    if abs(den) < 1e-12:
        return through
    t = fp_fit.dot(fp_fit.sub(through, o), n) / den
    return fp_fit.add(o, fp_fit.scale(dd, t))


def points_mouse(app, s, inputs, args, phase):
    """Click = place a point (while fewer than 3) or select one. A press that
    becomes a drag - an orbit, or the triad - is not a click."""
    vp, pt = args.viewport, args.viewportPosition
    if phase == 'down':
        left = bool(args.button & adsk.core.MouseButtons.LeftMouseButton)
        s['down'] = (pt.x, pt.y) if left else None
        s['triad_moved'] = False
        return
    if phase == 'up':
        down, s['down'] = s.get('down'), None
        if s.get('triad_moved'):
            s['triad_moved'] = False
            if s.get('space') == SPACE_PLANE:
                place_triad(inputs, s)      # the plane tilted: re-aim the axes
            _flush_points_info(app, s, inputs, force=True)
            return
        if down is None or math.hypot(pt.x - down[0], pt.y - down[1]) > CLICK_PX:
            return
        i = pick_point(s, vp, pt)
        if i is None:
            if len(s['points']) >= 3:
                return
            s['points'].append(point_at_click(app, s, vp, pt))
            i = len(s['points']) - 1
            update_points_fit(s)
        s['sel'] = i
        s['hot'] = i
        place_triad(inputs, s)
        _refresh_info(inputs, s)
        redraw(app, s)
        return
    if phase == 'move' and s.get('down') is None:
        if s.get('info_stale'):
            # a move with no button down: the triad drag is over (also covers a
            # drag whose mouseUp never reached us)
            if s.get('space') == SPACE_PLANE:
                place_triad(inputs, s)
            _flush_points_info(app, s, inputs)
            return
        hot = pick_point(s, vp, pt)
        if hot != s.get('hot'):
            s['hot'] = hot
            update_points_graphics(app, s)


def _flush_points_info(app, s, inputs, force=False):
    """Bring the report up to date after a triad drag, once, then redraw (the write
    wiped the graphics)."""
    if not (s.get('info_stale') or force):
        return
    s['info_stale'] = False
    _refresh_info(inputs, s)
    redraw(app, s)


def delete_selected(app, s, inputs):
    sel = s.get('sel')
    if sel is None or sel >= len(s['points']):
        return
    del s['points'][sel]
    s['sel'] = (len(s['points']) - 1) if s['points'] else None
    s['hot'] = None
    update_points_fit(s)
    place_triad(inputs, s)
    _refresh_info(inputs, s)
    redraw(app, s)


def _on_points_input(app, inputs, s, changed_id):
    """Input changes that belong to the three points method. True if handled."""
    if not points_mode(s):
        return False
    if changed_id == 'space':
        s['space'] = _dropdown(inputs, 'space', SPACES, DEFAULTS['space'])
        place_triad(inputs, s)
    elif changed_id == 'clear_points':
        btn = inputs.itemById('clear_points')
        if not (btn and btn.value):
            return True
        btn.value = False
        s['points'], s['sel'], s['hot'] = [], None, None
        update_points_fit(s)
        place_triad(inputs, s)
    else:
        return False
    _refresh_info(inputs, s)
    return True


def _points_report(s):
    head = ('<b>Plane through three points</b><br/>Click on the model to drop a '
            'point. Click a point to select it and drag the arrows to move it. '
            'Delete removes the selected point.')
    pts = s['points']
    lines = [head, '']
    if len(pts) < 3:
        lines.append('<b>%d of 3 points placed.</b>' % len(pts))
    for i, p in enumerate(pts):
        row = 'P%d  %.3f, %.3f, %.3f mm' % ((i + 1,) + tuple(c * CM for c in p))
        lines.append('<b>%s</b>  (selected)' % row if i == s.get('sel') else row)
    if s.get('fit_error'):
        lines.append('<br/><b>No plane:</b> %s' % _esc(s['fit_error']))
    elif s.get('fit'):
        f = s['fit']
        lines.append('<br/><b>Normal  %.5f, %.5f, %.5f</b>' % f['normal'])
        lines.append('Through  %.3f, %.3f, %.3f mm'
                     % tuple(v * CM for v in f['origin']))
    return '<br/>'.join(lines)


def _disc(g, centre, r_px, rgb, priority):
    """A filled disc of r_px logical pixels at a model point, facing the screen."""
    c = [0.0, 0.0, 0.0]
    idx = []
    for k in range(DISC_N):
        a = 2.0 * math.pi * k / DISC_N
        c += [r_px * math.cos(a), r_px * math.sin(a), 0.0]
        idx += [0, 1 + k, 1 + (k + 1) % DISC_N]
    m = g.addMesh(adsk.fusion.CustomGraphicsCoordinates.create(c), idx, [], [])
    _solid(m, rgb, priority)
    tr = adsk.core.Matrix3D.create()
    tr.translation = adsk.core.Vector3D.create(centre[0], centre[1], centre[2])
    m.transform = tr
    m.billBoarding = adsk.fusion.CustomGraphicsBillBoard.create(None)
    m.viewScale = adsk.fusion.CustomGraphicsViewScale.create(
        1.0, adsk.core.Point3D.create(0.0, 0.0, 0.0))
    return m


PLANE_FILL_COLOUR = (68, 150, 71)
PLANE_FILL_OPACITY = 0.35


def _plane_corners(f):
    """The preview patch's corners, 5 % past the fit's extents, as flat xyz."""
    o, u, v = f['origin'], f['u'], f['v']
    pu = (f['u_max'] - f['u_min']) * 0.05
    pv = (f['v_max'] - f['v_min']) * 0.05
    flat = []
    for a, b in ((f['u_min'] - pu, f['v_min'] - pv), (f['u_max'] + pu, f['v_min'] - pv),
                 (f['u_max'] + pu, f['v_max'] + pv), (f['u_min'] - pu, f['v_max'] + pv)):
        flat.extend(fp_fit.add(o, fp_fit.add(fp_fit.scale(u, a), fp_fit.scale(v, b))))
    return flat


def _outline_coords(f):
    """Corners + the normal's two ends: the outline entity's vertices."""
    n_len = max(f['u_max'] - f['u_min'], f['v_max'] - f['v_min']) * 0.25
    o = f['origin']
    return _plane_corners(f) + list(o) + list(fp_fit.add(o, fp_fit.scale(f['normal'],
                                                                           n_len)))


def _cgc(flat):
    return adsk.fusion.CustomGraphicsCoordinates.create(flat)


def _at(p):
    m = adsk.core.Matrix3D.create()
    m.translation = adsk.core.Vector3D.create(p[0], p[1], p[2])
    return m


def _build_points(group, s):
    """Create the three points method's graphics and return the handles that
    update_points_graphics moves in place. Topology (how many points, whether there
    is a plane, which point is big) is recorded: if it changes, this runs again."""
    pts, f = s['points'], s.get('fit')
    ents = {'group': group, 'n': len(pts), 'fit': bool(f),
            'big': (s.get('sel'), s.get('hot')), 'fill': None, 'outline': None, 'tri': None, 'discs': []}
    if f:
        fill = group.addMesh(_cgc(_plane_corners(f)),
                             [0, 1, 2, 0, 2, 3, 0, 2, 1, 0, 3, 2], [], [])  # both faces
        _solid(fill, PLANE_FILL_COLOUR, 1)
        try:
            fill.setOpacity(PLANE_FILL_OPACITY, True)
        except Exception:
            log('plane fill opacity: %s' % traceback.format_exc())
        ents['fill'] = fill
        ol = group.addLines(_cgc(_outline_coords(f)), [0, 1, 1, 2, 2, 3, 3, 0, 4, 5],
                            False)
        _solid(ol, FIT_COLOUR, 2)
        ol.weight = 2.0
        ents['outline'] = ol
    if len(pts) >= 2:
        idx = [0, 1] if len(pts) == 2 else [0, 1, 1, 2, 2, 0]
        tri = group.addLines(_cgc([c for p in pts for c in p]), idx, False)
        _solid(tri, TRIANGLE_COLOUR, 2)
        tri.weight = 1.5
        ents['tri'] = tri
    big = {s.get('sel'), s.get('hot')}
    for i, p in enumerate(pts):
        style, pri = (NODE_HOT, 5) if i in big else (NODE_PLAIN, 3)
        ents['discs'].append([_disc(group, p, r, rgb, pri + j)
                              for j, (r, rgb) in enumerate(style)])
    return ents


def update_points_graphics(app, s):
    """Move the existing graphics to the current points, without rebuilding them.
    Rebuilding on every triad step is what flickered. Falls back to a rebuild when
    the topology changed or Fusion wiped the group (an input write does that)."""
    st = state()
    ents = getattr(st, 'pts_ents', None)
    pts, f = s['points'], s.get('fit')
    ok = (ents is not None and ents['n'] == len(pts) and ents['fit'] == bool(f)
          and ents['big'] == (s.get('sel'), s.get('hot')))
    if ok:
        try:
            ok = bool(ents['group'].isValid) and all(
                e.isValid for e in [ents['fill'], ents['outline'], ents['tri']]
                + [d for ds in ents['discs'] for d in ds] if e is not None)
        except Exception:
            ok = False
    if ok:
        try:
            if f:
                ents['fill'].coordinates = _cgc(_plane_corners(f))
                ents['outline'].coordinates = _cgc(_outline_coords(f))
            if ents['tri'] is not None:
                ents['tri'].coordinates = _cgc([c for p in pts for c in p])
            for p, discs in zip(pts, ents['discs']):
                for d in discs:
                    d.transform = _at(p)
            _touch_view(app)
            return
        except Exception:
            pass                        # wiped: build again below
    st.pts_rebuilds = getattr(st, 'pts_rebuilds', 0) + 1
    if st.pts_rebuilds in (1, 10, 100, 1000):
        log('points graphics rebuilt %d times this session' % st.pts_rebuilds)
    draw_overlay(app, s)


# --------------------------------------------------------------------------- #
# what the dialog says
# --------------------------------------------------------------------------- #

def report(s):
    if view_mode(s):
        return _view_report(s)
    if points_mode(s):
        return _points_report(s)
    n = painted_count(s)
    if not n:
        return ('<b>Nothing painted yet.</b><br/>Drag the left mouse button across '
                'the surface. Hold <b>Shift</b> to flip the through setting for as '
                'long as it is held, <b>Ctrl</b> to erase.')
    lines = ['<b>%d samples painted</b>  (about %.1f mm2 of surface)'
             % (n, painted_area_mm2(s))]
    if s['locked'] and s['locked'] in s['targets']:
        lines.append('on %s' % _esc(s['targets'][s['locked']]['name']))
    if s['fit_error']:
        lines.append('<br/><b>No fit:</b> %s' % _esc(s['fit_error']))
        return '<br/>'.join(lines)
    f = s['fit']
    if not f:
        return '<br/>'.join(lines)
    lines.append('')
    if f['kind'] == 'cylinder':
        lines.append('<b>Diameter %.4f mm</b>  (radius %.4f)'
                     % (f['radius'] * 2 * CM, f['radius'] * CM))
        lines.append('Axis  %.5f, %.5f, %.5f' % f['axis'])
        lines.append('Through  %.3f, %.3f, %.3f mm'
                     % tuple(v * CM for v in f['axis_point']))
        lines.append('Painted length %.3f mm, sweep %.0f deg'
                     % (f['length'] * CM, f['sweep_deg']))
        chosen = s.get('diameter_out') or 0.0
        if chosen > 0.0 and abs(chosen - f['radius'] * 2.0) > 1e-7:
            try:
                verts, weights, _n = painted_geometry(s)
                rms, worst = fp_fit.cylinder_residuals(
                    verts, weights, f['axis_point'], f['axis'], chosen * 0.5)
                lines.append('<b>Creating at %.4f mm</b> - against that size the '
                             'painted surface is rms %.4f, worst %.4f mm'
                             % (chosen * CM, rms * CM, worst * CM))
            except Exception:
                log('chosen-size residuals failed: %s' % traceback.format_exc())
                lines.append('<b>Creating at %.4f mm</b>' % (chosen * CM))
        why = implausible(f)
        if why:
            lines.append('<b>Not drawing this fit: %s.</b> Paint further round the '
                         'curve before trusting the number.' % why)
        elif f['sweep_deg'] < 45.0:
            lines.append('<b>Only %.0f deg of the circumference is painted</b> - the '
                         'radius is weakly constrained. Paint further round.'
                         % f['sweep_deg'])
    else:
        lines.append('<b>Normal  %.5f, %.5f, %.5f</b>' % f['normal'])
        lines.append('Through  %.3f, %.3f, %.3f mm'
                     % tuple(v * CM for v in f['origin']))
        lines.append('Patch %.2f x %.2f mm'
                     % ((f['u_max'] - f['u_min']) * CM, (f['v_max'] - f['v_min']) * CM))
    lines.append('Deviation  rms %.4f mm, worst %.4f mm'
                 % (f['rms'] * CM, f['max_dev'] * CM))
    return '<br/>'.join(lines)


def _esc(t):
    return (str(t).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))


# --------------------------------------------------------------------------- #
# custom graphics
# --------------------------------------------------------------------------- #

def graphics_root(app):
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        return None
    return design.rootComponent.customGraphicsGroups


def clear_graphics(app):
    try:
        cg = graphics_root(app)
        if cg:
            while cg.count:
                cg.item(0).deleteMe()
    except Exception:
        pass


def _kill(group):
    try:
        if group:
            group.deleteMe()
    except Exception:
        pass                    # already gone: Fusion wipes groups on an input write


def _touch_view(app):
    try:
        app.activeViewport.refresh()
    except Exception:
        pass


def draw_overlay(app, s):
    """Rebuild the painted patch and the fitted primitive, leaving the cursor alone.

    Kept in its own group so that moving the mouse - which happens at screen refresh
    rate - only has to rebuild a 64-segment ring, not several thousand quads.
    """
    cg = graphics_root(app)
    if cg is None:
        return
    st = state()
    st.pending = {}
    t0 = time.perf_counter()
    # BUILD THE NEW GROUP BEFORE KILLING THE OLD ONE. Delete-then-add leaves frames
    # with nothing drawn, which flickers when this runs on every triad step.
    old = getattr(st, 'g_overlay', None)
    st.g_overlay = None
    g = cg.add()
    st.pts_ents = None
    if points_mode(s):
        try:
            st.pts_ents = _build_points(g, s)
        except Exception:
            st.pts_ents = None
            log('points: %s' % traceback.format_exc())
    elif view_mode(s):
        _place_view_ring(app, s)
    else:
        _draw_painted(g, s)
        if s.get('fit'):
            _draw_fit(g, s['fit'], s['kind'])
    st.g_overlay = g
    _kill(old)
    st.last_draw = {'entities': g.count, 'groups': cg.count,
                    'painted': painted_count(s),
                    'ms': round((time.perf_counter() - t0) * 1000.0, 1)}
    _touch_view(app)


def draw_added(app, s, added, force=False):
    """Append just this dab's quads to the overlay instead of rebuilding it.

    A stroke is hundreds of dabs; rebuilding the whole patch on each one makes the
    cost of a dab grow with everything painted so far, which is what made dragging
    crawl. Appending keeps a dab proportional to what the dab itself marked. The
    entities are consolidated back into one mesh when the stroke ends.
    """
    st = state()
    pending = getattr(st, 'pending', None)
    if pending is None:
        pending = st.pending = {}
    for key, marks in (added or {}).items():
        pending.setdefault(key, []).extend(marks)
    if not pending:
        return
    # Batched on a timer, because each addMesh costs about 5 ms whatever it contains -
    # so one call per dab is what made a drag lag, not the amount of geometry. A
    # flush every 40 ms keeps the paint visibly live while cutting the calls by an
    # order of magnitude. flush=True forces it, for the end of a stroke.
    now = time.perf_counter()
    last = getattr(st, 'last_flush', 0.0)
    if not force and (now - last) < 0.04:
        return
    g = getattr(st, 'g_overlay', None)
    try:
        _ = g.count if g else None
    except Exception:
        g = None                                   # stale handle: it was wiped
    if g is None:
        st.pending = {}
        draw_overlay(app, s)
        return
    t0 = time.perf_counter()
    n = 0
    try:
        for key, marks in pending.items():
            n += _draw_marks(g, s, key, marks)
    except Exception:
        # g.count can still answer after Fusion has wiped the group, and addMesh then
        # raises "deleted Object" - rebuild from scratch instead of losing the dab
        st.pending = {}
        st.g_overlay = None
        draw_overlay(app, s)
        return
    st.pending = {}
    st.last_flush = now
    st.last_draw = {'entities': g.count, 'appended': n,
                    'painted': painted_count(s),
                    'ms': round((time.perf_counter() - t0) * 1000.0, 1)}
    _touch_view(app)


def draw_cursor(app, s, brush):
    """Move the brush ring. It is built ONCE and repositioned by its transform.

    Rebuilding the ring each move measured 4.9 ms average and 14 ms at worst - on its
    own enough to make a drag stutter, because creating custom graphics is expensive
    while setting a matrix is not. So the ring is a unit circle in XY, created once,
    and every move just writes a 4x4 that scales it to the brush radius and lands it
    on the surface under the cursor.
    """
    cg = graphics_root(app)
    if cg is None:
        return
    st = state()
    if not brush:
        ring = getattr(st, 'g_cursor', None)
        try:
            if ring:
                ring.isVisible = False
        except Exception:
            st.g_cursor = None
        return
    centre, axis, radius = brush
    ring = getattr(st, 'g_cursor', None)
    try:
        _ = ring.isVisible if ring else None
    except Exception:
        ring = None                                   # wiped by a dialog write
    if ring is None:
        g = cg.add()
        coords = _circle_points((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0)
        cgc = adsk.fusion.CustomGraphicsCoordinates.create(coords)
        ring = _solid(g.addLines(cgc, _loop_indices(64), False), BRUSH_COLOUR, 3)
        try:
            ring.weight = 2.0
        except Exception:
            pass
        st.g_cursor = ring
    e1, e2 = fp_fit.perp_frame(axis)
    m = adsk.core.Matrix3D.create()
    m.setWithArray([e1[0] * radius, e2[0] * radius, axis[0], centre[0],
                    e1[1] * radius, e2[1] * radius, axis[1], centre[1],
                    e1[2] * radius, e2[2] * radius, axis[2], centre[2],
                    0.0, 0.0, 0.0, 1.0])
    try:
        ring.transform = m
        ring.isVisible = True
    except Exception:
        st.g_cursor = None
    # NO viewport.refresh() HERE. Measured at 3.5 ms against 0.16 ms for the matrix
    # write itself, so forcing a redraw every mouse event was most of the cost of
    # the cursor. Fusion repaints the viewport on its own while the mouse is moving
    # over it; the batched paint flush below refreshes at a bounded rate to guarantee
    # newly painted area appears even if the pointer stops.


def redraw(app, s, brush=None):
    """Everything from scratch. Used when the patch changed wholesale, or after a
    dialog write wiped the groups; a stroke uses draw_added / draw_cursor instead."""
    cg = graphics_root(app)
    if cg is None:
        return
    st = state()
    try:
        while cg.count:
            cg.item(0).deleteMe()
    except Exception:
        return
    st.g_overlay = None
    st.g_cursor = None
    st.g_view = None
    st.pts_ents = None
    draw_overlay(app, s)
    draw_cursor(app, s, brush)


def _solid(entity, rgb, priority=0):
    entity.color = adsk.fusion.CustomGraphicsSolidColorEffect.create(
        adsk.core.Color.create(rgb[0], rgb[1], rgb[2], 255))
    entity.depthPriority = priority
    return entity


def _draw_painted(group, s):
    """One little quad per marked sample, so what you see is the region you painted.

    Drawing the parent triangles instead would show a patch far larger than the brush
    on any coarse mesh - the overlay has to agree with what the fit is actually using.
    """
    for key, marks in s['samples'].items():
        if marks and key in s['targets']:
            _draw_marks(group, s, key, marks)


def _draw_marks(group, s, key, marks):
    """One mesh entity holding a quad per mark. Returns how many quads it drew."""
    coords_out, index_out = [], []
    base = 0
    for mark in marks:
        got = sample_position(s, key, mark)
        if got is None:
            continue
        (px, py, pz), n, _area, e1, e2, step = got
        # lift off the surface so it wins the depth test instead of z-fighting
        off = max(step * 0.02, 1e-4)
        px += n[0] * off
        py += n[1] * off
        pz += n[2] * off
        # a shade over half a pitch: neighbouring facets each carry their own
        # lattice, so exactly-tiling quads leave visible seams along every
        # shared edge. Overlap is cosmetic and does not touch the fit.
        h = step * 0.62
        ux, uy, uz = e1[0] * h, e1[1] * h, e1[2] * h
        vx, vy, vz = e2[0] * h, e2[1] * h, e2[2] * h
        coords_out.extend((px - ux - vx, py - uy - vy, pz - uz - vz,
                           px + ux - vx, py + uy - vy, pz + uz - vz,
                           px + ux + vx, py + uy + vy, pz + uz + vz,
                           px - ux + vx, py - uy + vy, pz - uz + vz))
        index_out.extend((base, base + 1, base + 2, base, base + 2, base + 3))
        base += 4
    if not index_out:
        return 0
    cgc = adsk.fusion.CustomGraphicsCoordinates.create(coords_out)
    _solid(group.addMesh(cgc, index_out, [], []), PAINT_COLOUR, 1)
    return base // 4


def _circle_points(centre, axis, radius, n=64):
    e1, e2 = fp_fit.perp_frame(axis)
    out = []
    for i in range(n):
        a = 2.0 * math.pi * i / n
        c, sn = math.cos(a) * radius, math.sin(a) * radius
        out.extend((centre[0] + e1[0] * c + e2[0] * sn,
                    centre[1] + e1[1] * c + e2[1] * sn,
                    centre[2] + e1[2] * c + e2[2] * sn))
    return out


def _loop_indices(n, base=0):
    idx = []
    for i in range(n):
        idx.extend((base + i, base + (i + 1) % n))
    return idx


def implausible(f):
    """Is this fit too weakly constrained to be worth drawing?

    A patch that is nearly flat still yields a cylinder - one with an enormous
    radius. Drawing it puts a metre-wide wireframe into a scene of centimetre parts,
    which blows up the view extents and makes the camera appear to lurch. The number
    still gets reported, with its sweep, so the user can see it is meaningless; it
    just does not get drawn.
    """
    if f['kind'] != 'cylinder':
        return None
    span = max(f['length'], 1e-9)
    if f['sweep_deg'] < 6.0:
        return 'only %.0f deg of arc is painted' % f['sweep_deg']
    if f['radius'] > 40.0 * span and f['sweep_deg'] < 30.0:
        return 'the patch is nearly flat, so the radius is unconstrained'
    return None


def _draw_fit(group, f, kind):
    if implausible(f):
        return
    coords, idx = [], []
    if kind == 'cylinder':
        pad = max(f['length'] * 0.05, f['radius'] * 0.1)
        for end in (fp_fit.add(f['start'], fp_fit.scale(f['axis'], -pad)),
                    fp_fit.add(f['end'], fp_fit.scale(f['axis'], pad))):
            base = len(coords) // 3
            coords.extend(_circle_points(end, f['axis'], f['radius']))
            idx.extend(_loop_indices(64, base))
        for i in range(0, 64, 8):          # a few rules so it reads as a cylinder
            idx.extend((i, 64 + i))
        a = fp_fit.add(f['start'], fp_fit.scale(f['axis'], -pad))
        b = fp_fit.add(f['end'], fp_fit.scale(f['axis'], pad))
        base = len(coords) // 3
        coords.extend((a[0], a[1], a[2], b[0], b[1], b[2]))
        idx.extend((base, base + 1))
    else:
        o, u, v = f['origin'], f['u'], f['v']
        pu = (f['u_max'] - f['u_min']) * 0.05
        pv = (f['v_max'] - f['v_min']) * 0.05
        corners = [(f['u_min'] - pu, f['v_min'] - pv), (f['u_max'] + pu, f['v_min'] - pv),
                   (f['u_max'] + pu, f['v_max'] + pv), (f['u_min'] - pu, f['v_max'] + pv)]
        for a, b in corners:
            p = fp_fit.add(o, fp_fit.add(fp_fit.scale(u, a), fp_fit.scale(v, b)))
            coords.extend(p)
        idx.extend(_loop_indices(4))
        n_len = max((f['u_max'] - f['u_min']), (f['v_max'] - f['v_min'])) * 0.25
        tip = fp_fit.add(o, fp_fit.scale(f['normal'], n_len))
        base = len(coords) // 3
        coords.extend((o[0], o[1], o[2], tip[0], tip[1], tip[2]))
        idx.extend((base, base + 1))
    if not idx:
        return
    cgc = adsk.fusion.CustomGraphicsCoordinates.create(coords)
    entity = group.addLines(cgc, idx, False)
    _solid(entity, FIT_COLOUR, 2)
    try:
        entity.weight = 2.0
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# outputs
# --------------------------------------------------------------------------- #

def is_parametric(design):
    return design.designType == adsk.fusion.DesignTypes.ParametricDesignType


ATTR_GROUP = 'FitPrimitives'
GLASS_SOURCE = 'Glass (Bronze)'
GLASS_NAME = 'Fit Primitives Glass'
GLASS_TINT = (0, 238, 250)
GLASS_ROUGHNESS = 1.0


def source_name(s):
    """Name of the body the patch was painted on - it goes into the output names."""
    key = s.get('locked')
    if key and key in s['targets']:
        return s['targets'][key]['name']
    best, most = None, -1
    for k, marks in s['samples'].items():
        if k in s['targets'] and len(marks) > most:
            best, most = s['targets'][k]['name'], len(marks)
    return best or 'Body'


def output_name(s):
    if view_mode(s):
        return 'View_Plane_%s' % s['origin']['name']
    return 'Fit_%s_%s' % ('Cylinder' if s['kind'] == 'cylinder' else 'Plane',
                          source_name(s))


def glass_appearance(app, design):
    """A copy of Glass (Bronze), tinted and roughened to match the reference.

    Copied into the design rather than used from the library, because library
    appearances are read-only - the tint and roughness have to be set on a local
    copy. Everything else in that appearance (transparent distance 30, IOR 1.52)
    already matches, so only those two are touched.
    """
    try:
        existing = design.appearances.itemByName(GLASS_NAME)
        if existing:
            return existing
    except Exception:
        pass
    src = None
    for i in range(app.materialLibraries.count):
        lib = app.materialLibraries.item(i)
        try:
            found = lib.appearances.itemByName(GLASS_SOURCE)
        except Exception:
            found = None
        if found:
            src = found
            break
    if src is None:
        return None
    ap = design.appearances.addByCopy(src, GLASS_NAME)
    if ap is None:
        return None
    props = ap.appearanceProperties
    # The appearance has two Color properties; the glass tint is the one belonging
    # to the transparency group, so find it by walking back from that group's marker
    # rather than by guessing an index.
    tint = None
    for i in range(props.count):
        if props.item(i).name == 'Transparent Distance':
            for j in range(i, -1, -1):
                if props.item(j).objectType.endswith('ColorProperty'):
                    tint = props.item(j)
                    break
            break
    try:
        if tint is not None:
            tint.value = adsk.core.Color.create(GLASS_TINT[0], GLASS_TINT[1],
                                                GLASS_TINT[2], 0)
    except Exception:
        log('could not set the glass tint\n%s' % traceback.format_exc())
    for i in range(props.count):
        pr = props.item(i)
        if pr.name == 'Roughness':
            try:
                pr.value = GLASS_ROUGHNESS
            except Exception:
                pass
            break
    return ap


def active_target(design):
    """(component to create in, its occurrence): the ACTIVE component, as Fusion's own
    commands do. The occurrence is None for the root."""
    occ = design.activeOccurrence
    return (occ.component, occ) if occ else (design.rootComponent, None)


def fit_in_component(f, occ):
    """The fit in the coordinates of the component of `occ`. Fits are worked out in
    assembly coordinates, but a component's bodies take its own."""
    if occ is None:
        return f
    m = occ.transform2
    m.invert()
    return transform_fit(f, m)


def _construction_input_fix(comp):
    """What to apply to component coordinates before setByPlane / setByLine.

    Those two do NOT take component coordinates while a component is active, and the
    rule is not simple: measured, one level down they take assembly coordinates, and
    two levels down the parent's transform gets applied twice. So it is measured
    rather than assumed: two probe planes show where the origin and the axes end up,
    and the inverse of that is the correction. Call it inside the base feature edit.
    """
    zero = adsk.core.Point3D.create(0, 0, 0)
    got = []
    for n in ((0, 0, 1), (1, 0, 0)):
        ip = comp.constructionPlanes.createInput()
        ip.setByPlane(adsk.core.Plane.create(zero, adsk.core.Vector3D.create(*n)))
        cp = comp.constructionPlanes.add(ip)
        g = cp.geometry
        got.append((g.origin, g.normal))
        cp.deleteMe()
    (o, z), (_o, x) = got
    z.normalize()
    x.normalize()
    m = adsk.core.Matrix3D.create()
    m.setWithCoordinateSystem(o, x, z.crossProduct(x), z)
    m.invert()
    return m


def transform_fit(f, m):
    f = dict(f)
    for k in ('origin', 'axis_point', 'start', 'end'):
        if k in f:
            p = adsk.core.Point3D.create(*f[k])
            p.transformBy(m)
            f[k] = (p.x, p.y, p.z)
    for k in ('normal', 'u', 'v', 'axis'):
        if k in f:
            d = adsk.core.Vector3D.create(*f[k])
            d.transformBy(m)            # a vector ignores the translation
            f[k] = (d.x, d.y, d.z)
    return f


def create_outputs(app, s, which):
    """Turn the fit into real geometry. Returns a list of human-readable lines.

    NO HELPER BODY. The API reference calls setByPlane and setByLine direct-modelling
    only, and they do fail in a parametric design - but they are accepted INSIDE a
    BaseFeature edit, which is a direct-modelling context. Measured. So construction
    geometry is created in there and nothing else is left behind: asking for a
    construction plane no longer drops a surface into the browser alongside it.

    The base feature itself has to stay. Deleting it takes the construction geometry
    with it - also measured - but an empty base feature in the timeline is not a body.
    """
    f = s['fit']
    if not f or which == OUT_NONE:
        return []
    design = adsk.fusion.Design.cast(app.activeProduct)
    comp, occ = active_target(design)
    f = fit_in_component(f, occ)
    made = []
    want_body = which in (OUT_BODY, OUT_BOTH)
    want_constr = which in (OUT_CONSTRUCTION, OUT_BOTH)
    name = output_name(s)
    # the diameter the user is looking at wins over the fitted one
    radius = f['radius'] if f['kind'] == 'cylinder' else None
    chosen = s.get('diameter_out') or 0.0
    if radius is not None and chosen > 0.0:
        radius = chosen * 0.5

    if want_body:
        body = _make_body(app, design, comp, f, s['kind'], name, radius)
        if body:
            made.append('body "%s"' % body.name)
    if want_constr:
        made.extend(_make_construction(app, design, comp, f, s['kind'], name, occ))
    if made and occ:
        made[-1] += ' in %s' % occ.name
    return made


def _make_body(app, design, root, f, kind, name, radius=None):
    tbm = adsk.fusion.TemporaryBRepManager.get()
    if kind == 'cylinder':
        if radius is None:
            radius = f['radius']
        pad = max(f['length'] * 0.02, radius * 0.02)
        p1 = adsk.core.Point3D.create(*fp_fit.add(f['start'], fp_fit.scale(f['axis'], -pad)))
        p2 = adsk.core.Point3D.create(*fp_fit.add(f['end'], fp_fit.scale(f['axis'], pad)))
        if p1.distanceTo(p2) < 1e-6:
            return None
        temp = tbm.createCylinderOrCone(p1, radius, p2, radius)
    else:
        o, u, v = f['origin'], f['u'], f['v']
        corners = [(f['u_min'], f['v_min']), (f['u_max'], f['v_min']),
                   (f['u_max'], f['v_max']), (f['u_min'], f['v_max'])]
        pts = [adsk.core.Point3D.create(
            *fp_fit.add(o, fp_fit.add(fp_fit.scale(u, a), fp_fit.scale(v, b))))
            for a, b in corners]
        lines = [adsk.core.Line3D.create(pts[i], pts[(i + 1) % 4]) for i in range(4)]
        wire, _ = tbm.createWireFromCurves(lines, False)
        temp = tbm.createFaceFromPlanarWires([wire])
    if temp is None:
        return None
    # Build the appearance BEFORE opening the edit, and apply it INSIDE - the body
    # reference goes stale once finishEdit returns, and assigning to the stale one
    # silently does nothing, exactly as renaming does.
    try:
        ap = glass_appearance(app, design)
    except Exception:
        ap = None
        log('could not build the glass appearance: %s' % traceback.format_exc())

    def dress(b):
        try:
            b.name = name
        except Exception:
            pass
        try:
            # Tag it as ours. A fitted cylinder encloses the body it was fitted to,
            # so without this the next stroke lands on the tool's own output and the
            # next fit is named Fit_Cylinder_Fit_Cylinder_... - observed.
            b.attributes.add(ATTR_GROUP, 'generated', '1')
        except Exception:
            pass
        if ap:
            try:
                b.appearance = ap
            except Exception:
                log('could not apply the glass appearance: %s'
                    % traceback.format_exc())
        try:
            # An explicit opacity override, not just the glass appearance: it is the
            # only way to be sure the fitted body reads as see-through in the normal
            # shaded viewport, whatever the appearance happens to render like.
            b.opacity = BODY_OPACITY
        except Exception:
            pass

    if is_parametric(design):
        base = root.features.baseFeatures.add()
        base.startEdit()
        try:
            body = root.bRepBodies.add(temp, base)
            dress(body)
        finally:
            base.finishEdit()
        for b in root.bRepBodies:       # re-fetch: the one above is now stale
            if b.name == name:
                body = b
                break
    else:
        body = root.bRepBodies.add(temp)
        dress(body)
    return body


def _make_construction(app, design, root, f, kind, name, occ=None):
    """Construction geometry only - no body, in either design type.

    In a parametric design setByPlane/setByLine are rejected at the top level but
    accepted inside a BaseFeature edit, so the work is wrapped in one. The base
    feature stays: deleting it deletes the construction geometry with it.
    """
    made = []
    parametric = is_parametric(design)
    base = None
    if parametric:
        base = root.features.baseFeatures.add()
        base.startEdit()
    try:
        if occ is not None:
            f = transform_fit(f, _construction_input_fix(root))
        if kind == 'cylinder':
            line = adsk.core.InfiniteLine3D.create(
                adsk.core.Point3D.create(*f['axis_point']),
                adsk.core.Vector3D.create(*f['axis']))
            ip = root.constructionAxes.createInput()
            if ip.setByLine(line):
                ax = root.constructionAxes.add(ip)
                if ax:
                    ax.name = name
                    made.append('construction axis "%s"' % ax.name)
        else:
            plane = adsk.core.Plane.create(adsk.core.Point3D.create(*f['origin']),
                                           adsk.core.Vector3D.create(*f['normal']))
            ip = root.constructionPlanes.createInput()
            if ip.setByPlane(plane):
                cp = root.constructionPlanes.add(ip)
                if cp:
                    cp.name = name
                    made.append('construction plane "%s"' % cp.name)
    finally:
        if base is not None:
            base.finishEdit()
    if not made:
        made.append('construction geometry could not be created here')
        if base is not None:
            try:
                base.deleteMe()          # nothing went in it
            except Exception:
                pass
    return made


def _first_face(body, surface_type):
    for face in body.faces:
        try:
            if face.geometry.objectType == surface_type:
                return face
        except Exception:
            continue
    return None


# --------------------------------------------------------------------------- #
# the command
# --------------------------------------------------------------------------- #

def read_opts(inputs):
    opts = {
        'scope': _dropdown(inputs, 'scope', SCOPES, DEFAULTS['scope']),
        'diameter': inputs.itemById('diameter').value * CM,
        'through': inputs.itemById('through').value,
        'output': _dropdown(inputs, 'output', OUTPUTS, DEFAULTS['output']),
        'keep_paint': inputs.itemById('keep_paint').value,
        'diameter_out': (inputs.itemById('diameter_out').value
                         if inputs.itemById('diameter_out') else 0.0),
    }
    if inputs.itemById('method'):       # Fit Plane only: Fit Cylinder must not save it
        opts['method'] = _dropdown(inputs, 'method', METHODS, DEFAULTS['method'])
        opts['origin_kind'] = _dropdown(inputs, 'origin_kind', ORIGINS,
                                        DEFAULTS['origin_kind'])
        opts['space'] = _dropdown(inputs, 'space', SPACES, DEFAULTS['space'])
    return opts


def _dropdown(inputs, cid, valid, fallback):
    """By LABEL, never by index - a reload must not shift the meaning of a choice."""
    dd = inputs.itemById(cid)
    if not dd:
        return fallback
    item = dd.selectedItem
    if item is None or item.name not in valid:
        return fallback
    return item.name


def on_created(app, cmd):
    kind = KIND.get(cmd.parentCommandDefinition.id, 'cylinder')
    s = new_session(app, kind)
    opts = load_settings(kind)
    inputs = cmd.commandInputs
    cmd.setDialogInitialSize(400, 460)
    cmd.isExecutedWhenPreEmpted = False
    cmd.okButtonText = 'Create'

    if kind == 'plane':
        s['method'] = opts['method']
        dd = inputs.addDropDownCommandInput(
            'method', 'Plane from', adsk.core.DropDownStyles.TextListDropDownStyle)
        for label in METHODS:
            dd.listItems.add(label, label == opts['method'])
        dd = inputs.addDropDownCommandInput(
            'origin_kind', 'Origin', adsk.core.DropDownStyles.TextListDropDownStyle)
        for label in ORIGINS:
            dd.listItems.add(label, label == opts['origin_kind'])
        sel = inputs.addSelectionInput(
            'origin', 'Pick', 'Pick what the plane has to pass through')
        # 0, not 1: a hidden input that demands a selection would keep Create greyed
        # out in the painting method. on_validate does the asking.
        sel.setSelectionLimits(0, 1)
        _set_origin_filters(sel, opts['origin_kind'])
        s['space'] = opts['space']
        _add_space_input(inputs, opts['space'])
        _add_triad(inputs)
        inputs.addBoolValueInput('clear_points', 'Clear the points', False, '', False)

    dd = inputs.addDropDownCommandInput('scope', 'Paint on',
                                        adsk.core.DropDownStyles.TextListDropDownStyle)
    for label in SCOPES:
        dd.listItems.add(label, label == opts['scope'])

    inputs.addValueInput('diameter', 'Brush diameter', 'mm',
                         adsk.core.ValueInput.createByReal(opts['diameter'] * MM))
    through = inputs.addBoolValueInput('through', 'Paint through the part', True,
                                       '', opts['through'])
    through.tooltip = ('Off, a dab only marks the surface facing you. On, it goes '
                       'straight through and marks the far wall too.\n\n'
                       'Holding Shift flips this for as long as you hold it.')

    inputs.addTextBoxCommandInput('info', '', report(s), 9, True)
    inputs.addBoolValueInput('clear', 'Clear painted area', False, '', False)

    if kind == 'cylinder':
        di = inputs.addValueInput('diameter_out', 'Cylinder diameter', 'mm',
                                  adsk.core.ValueInput.createByReal(0.0))
        di.isEnabled = False
        di.tooltip = ('The diameter the cylinder will be created at. '
                      'It is filled in with the fitted diameter each time you finish '
                      'a stroke. Type over it to build a nominal size instead - the '
                      'report then tells you how far the painted surface sits from '
                      'the size you chose, which is the number that matters when a '
                      'measured value is about to be rounded.')

    dd = inputs.addDropDownCommandInput('output', 'Create',
                                        adsk.core.DropDownStyles.TextListDropDownStyle)
    for label in OUTPUTS:
        dd.listItems.add(label, label == opts['output'])
    inputs.addBoolValueInput('keep_paint', 'Keep the painted area visible after OK',
                             True, '', opts['keep_paint'])

    _wire_mouse(app, cmd)
    if kind == 'plane':
        _apply_method(inputs, s)
        _attach_camera(app)
    redraw(app, s)


def _wire_mouse(app, cmd):
    """Attach the interaction handlers and keep them alive past this function.

    Every notify() is a one-liner on purpose: a handler instance created before a
    hot reload keeps its own compiled notify, but the module-level function it calls
    is looked up fresh, so the logic still updates.
    """
    st = state()
    _detach_camera(app)         # one left by a command this one is replacing
    st.handlers = []
    # The handlers need the live Command to read the dialog, and args gives them no
    # route to it, so it is parked here. Without this every mouse event is a no-op.
    st.command = cmd
    for handler, event in ((_MouseDown(), cmd.mouseDown),
                           (_MouseDrag(), cmd.mouseDrag),
                           (_MouseUp(), cmd.mouseUp),
                           (_MouseMove(), cmd.mouseMove),
                           (_KeyDown(), cmd.keyDown),
                           # Owned here, not by the shell, because only a handler
                           # that receives args.command can tell whether the command
                           # being destroyed is the one holding the session.
                           (_Destroy(), cmd.destroy)):
        event.add(handler)
        st.handlers.append(handler)
    if KIND.get(_cmd_id(cmd)) == 'plane':      # Fit Cylinder keeps no preview cycle
        h = _Preview()
        cmd.executePreview.add(h)
        st.handlers.append(h)


class _MouseDown(adsk.core.MouseEventHandler):
    def notify(self, args):
        on_mouse(args, 'down')


class _MouseDrag(adsk.core.MouseEventHandler):
    def notify(self, args):
        on_mouse(args, 'drag')


class _MouseUp(adsk.core.MouseEventHandler):
    def notify(self, args):
        on_mouse(args, 'up')


class _MouseMove(adsk.core.MouseEventHandler):
    def notify(self, args):
        on_mouse(args, 'move')


class _KeyDown(adsk.core.KeyboardEventHandler):
    def notify(self, args):
        on_key(args)


class _Destroy(adsk.core.CommandEventHandler):
    def notify(self, args):
        on_destroy(adsk.core.Application.get(), args.command)


class _Preview(adsk.core.CommandEventHandler):
    def notify(self, args):
        on_preview(args)


def _gfx_alive():
    """Are the three points graphics still there? For the trace only."""
    ents = getattr(state(), 'pts_ents', None)
    if not ents:
        return 'none'
    try:
        return 'valid' if ents['group'].isValid else 'invalid'
    except Exception:
        return 'error'


def trace(what):
    """Event trace for the three points method, while FP_TRACE is on in state."""
    st = state()
    if getattr(st, 'trace', False):
        log('%.3f %s gfx=%s groups=%s' % (time.perf_counter() % 1000, what, _gfx_alive(),
                                           _group_count()))


def _group_count():
    try:
        return graphics_root(adsk.core.Application.get()).count
    except Exception:
        return '?'


def on_preview(args):
    """THE THREE POINTS GRAPHICS ARE DRAWN HERE. Fusion runs a preview cycle after
    every input change - a triad step included - and throws away the custom graphics
    made since the last one. Drawn from inputChanged they were wiped right after,
    which was the flicker and the preview vanishing while standing still. Drawn
    here, they are what the cycle leaves on screen."""
    try:
        s = session()
        trace('preview')
        if s is None:
            return
        if not points_mode(s):
            redraw(adsk.core.Application.get(), s)   # whatever the cycle wiped
            args.isValidResult = False
            return
        state().pts_ents = None
        draw_overlay(adsk.core.Application.get(), s)
        args.isValidResult = False      # a preview only: Create still runs execute
    except Exception:
        log(traceback.format_exc())


def on_mouse(args, phase):
    """All five mouse events land here. Never allowed to raise into Fusion."""
    try:
        st = state()
        st.mouse_seen[phase] = st.mouse_seen.get(phase, 0) + 1
        s = st.session
        if s is None or view_mode(s):
            return                      # the click belongs to the selection input
        cmd = getattr(st, 'command', None)
        inputs = cmd.commandInputs if cmd else None
        if inputs is None:
            return
        app = adsk.core.Application.get()
        if points_mode(s):
            if args.viewportPosition is not None:
                points_mouse(app, s, inputs, args, phase)
            return
        opts = read_opts(inputs)
        mods = args.keyboardModifiers
        shift = bool(mods & adsk.core.KeyboardModifiers.ShiftKeyboardModifier)
        ctrl = bool(mods & adsk.core.KeyboardModifiers.CtrlKeyboardModifier)
        through = opts['through'] != shift          # Shift flips it while held
        pt = args.viewportPosition
        if pt is None:
            return

        # WHY THE STROKE IS TRACKED BY HAND RATHER THAN TRUSTING THE EVENTS.
        # mouseDrag does not reliably carry the button in args.button, so gating the
        # paint on it drops the whole drag and only the initial click paints. The
        # button state is latched on mouseDown instead, and a move with the button
        # down paints exactly like a drag - whichever of the two Fusion chooses to
        # send, the stroke works.
        if phase == 'down':
            if args.button & adsk.core.MouseButtons.LeftMouseButton:
                s['stroke'] = True
                s['erasing'] = ctrl
        elif phase == 'up':
            s['stroke'] = False

        painting = s.get('stroke') and phase in ('down', 'drag', 'move')
        if painting:
            added = paint_at(app, s, pt, through, s.get('erasing') or ctrl,
                             opts['diameter'], opts['scope'], args.viewport)
            # NO FIT AND NO DIALOG WRITE MID-STROKE. Fitting on every dab means a
            # Levenberg-Marquardt solve over the whole patch tens of times a second,
            # and writing to an input makes Fusion re-render the command AND wipes
            # every custom graphics group, forcing a full overlay rebuild. Both are
            # done once, when the stroke ends.
            if added.get('erased'):
                # Erasing has to redraw from scratch, and that costs as much as the
                # whole patch - so at most every 100 ms. The stroke end redraws anyway.
                now = time.perf_counter()
                if now - getattr(st, 'last_erase_draw', 0.0) >= 0.1:
                    draw_overlay(app, s)
                    st.last_erase_draw = time.perf_counter()
            else:
                draw_added(app, s, added.get('added'))
            # the dab already found where the ray meets the model: reuse it rather
            # than casting the same ray a second time for the ring
            draw_cursor(app, s, _brush_ring(args.viewport, pt, s, opts['diameter'],
                                            added.get('point')))
        elif phase == 'up':
            draw_added(app, s, None, force=True)   # flush the tail of the stroke
            run_fit(s)
            _refresh_info(inputs, s)        # wipes the graphics, so draw after it
            redraw(app, s)
        elif phase == 'move':
            draw_cursor(app, s, _brush_ring(args.viewport, pt, s, opts['diameter']))
    except Exception:
        log(traceback.format_exc())


def _brush_ring(vp, pt2d, s, diameter_mm, centre=None):
    """Where to draw the brush outline: on the model if the ray hits, otherwise
    floating at the view plane so the size is still visible. `centre`, when the
    caller already has the hit point, skips the ray cast."""
    try:
        app = adsk.core.Application.get()
        origin, direction = ray_from_view(vp, pt2d, s)
        radius = diameter_mm * MM * 0.5
        if centre is not None:
            return centre, (direction.x, direction.y, direction.z), radius
        hit = hit_model(app, s, origin, direction,
                        s['locked'] if s.get('locked') else None)
        if hit:
            centre = hit[0]
        else:
            p = vp.viewToModelSpace(pt2d)
            centre = (p.x, p.y, p.z)
        return centre, (direction.x, direction.y, direction.z), radius
    except Exception:
        return None


def on_key(args):
    try:
        st = state()
        st.mouse_seen['key'] = st.mouse_seen.get('key', 0) + 1
        cmd = getattr(st, 'command', None)
        if cmd is None:
            return
        inputs = cmd.commandInputs
        code = args.keyCode
        s = session()
        if points_mode(s):
            K = adsk.core.KeyCodes
            if code in [getattr(K, n) for n in ('DeleteKeyCode', 'BackspaceKeyCode')
                        if hasattr(K, n)]:
                delete_selected(adsk.core.Application.get(), s, inputs)
            return
        left = getattr(adsk.core.KeyCodes, 'BracketLeftKeyCode', None)
        right = getattr(adsk.core.KeyCodes, 'BracketRightKeyCode', None)
        step = None
        if left is not None and code == left:
            step = 1.0 / 1.3
        elif right is not None and code == right:
            step = 1.3
        if step is None:
            return
        vi = inputs.itemById('diameter')
        vi.value = max(0.01 * MM, vi.value * step)
    except Exception:
        log(traceback.format_exc())


def _refresh_info(inputs, s):
    """Put the fit back into the dialog: the report, and the editable diameter.

    The diameter field is refilled from the fit at the end of every stroke, so the
    normal order of work - paint, look, adjust, create - does what you expect, and
    painting more never leaves a stale number sitting in the box.
    """
    di = inputs.itemById('diameter_out')
    if di:
        f = s.get('fit')
        if f and f.get('kind') == 'cylinder':
            di.isEnabled = True
            s['diameter_out'] = f['radius'] * 2.0
            try:
                di.value = f['radius'] * 2.0        # internal cm, shown as mm
            except Exception:
                pass
        else:
            di.isEnabled = False
    box = inputs.itemById('info')
    if box:
        box.formattedText = report(s)


def on_input_changed(app, inputs, changed_id):
    """Any change here ends with a redraw, deliberately.

    Fusion discards every custom graphics group when a command input is written to,
    so touching the brush size or the scope dropdown blanks the painted overlay.
    Redrawing at the end of this handler - after whatever the change did - puts it
    back. The overlay must always be the last thing drawn.
    """
    s = session()
    if s is None:
        return
    trace('input %s' % changed_id)
    if changed_id == 'triad' and points_mode(s):
        # NO DIALOG WRITE AND NO FULL REDRAW PER TRIAD STEP: a write wipes every
        # graphics group, and wipe + rebuild is the flicker. The coordinates in the
        # report catch up when the drag ends (_flush_points_info).
        _on_triad(s, inputs)
        s['info_stale'] = True
        update_points_graphics(app, s)
        return
    if _on_points_input(app, inputs, s, changed_id):
        pass
    elif _on_view_input(app, inputs, s, changed_id):
        pass
    elif changed_id == 'clear':
        btn = inputs.itemById('clear')
        if btn and btn.value:
            btn.value = False
            clear_paint(s)
            _refresh_info(inputs, s)
    elif changed_id == 'scope':
        if _dropdown(inputs, 'scope', SCOPES, DEFAULTS['scope']) == SCOPE_ALL:
            s['locked'] = None
    elif changed_id == 'diameter_out':
        di = inputs.itemById('diameter_out')
        if di:
            s['diameter_out'] = di.value
            box = inputs.itemById('info')
            if box:
                box.formattedText = report(s)
    redraw(app, s)


def on_validate(inputs):
    s = session()
    if s is None:
        return False
    if view_mode(s) and not s.get('origin') and not s.get('fit_error'):
        # something selected before the command opened arrives without a change event
        _read_origin(adsk.core.Application.get(), inputs, s)
    return bool(s.get('fit'))


def on_execute(app, ui, inputs):
    s = session()
    opts = read_opts(inputs)
    save_settings(opts, s['kind'] if s else 'cylinder')
    if view_mode(s):
        update_view_fit(app, s)         # the view as it is NOW, not when picking
        opts['keep_paint'] = False      # nothing was painted
    if points_mode(s):
        update_points_fit(s)
        opts['keep_paint'] = False
    if s is None or not s.get('fit'):
        return
    s['keep_paint'] = opts['keep_paint']
    made = create_outputs(app, s, opts['output'])
    if not opts['keep_paint']:
        clear_graphics(app)
    # NO messageBox HERE. A modal dialog blocks Fusion's main thread outright - it
    # froze the whole application, heartbeat included, until someone clicked it. The
    # numbers were already on screen before OK and the new geometry is named in the
    # browser, so the summary goes to the TEXT COMMAND window instead.
    what = ('View plane' if view_mode(s) else
            'Plane through 3 points' if points_mode(s) else 'Fit %s' % s['kind'])
    summary = '%s: %s' % (what, ', '.join(made) if made else 'nothing created')
    log(summary)
    try:
        adsk.core.Application.log(summary)
    except Exception:
        pass


def _cmd_id(cmd):
    try:
        return cmd.parentCommandDefinition.id
    except Exception:
        return '?'


def _same_command(a, b):
    """Is this the same live Command? Identity first, because two Python wrappers
    for one native command are not guaranteed to be the same object; the id check
    is the fallback and is only wrong if the same command is reopened over itself."""
    if a is b:
        return True
    return _cmd_id(a) == _cmd_id(b)


def on_destroy(app, cmd=None):
    """Tear down - but ONLY if the command dying is the one that owns the session.

    Starting Fit Plane while Fit Cylinder is open fires created-then-destroyed in
    that order, so an unconditional teardown here deletes the session the new
    command just built and every later stroke silently does nothing.
    """
    if cmd is None:
        return          # the shell's context-free call; the core's own handler does it
    st = state()
    owner = getattr(st, 'command', None)
    if owner is not None and not _same_command(cmd, owner):
        log('destroy ignored: %s is not the session owner' % _cmd_id(cmd))
        return
    s = st.session
    keep = False
    try:
        keep = bool(s and s.get('keep_paint'))
    except Exception:
        pass
    if not keep:
        clear_graphics(app)
    _detach_camera(app)
    st.session = None
    st.handlers = []
    st.command = None


# --------------------------------------------------------------------------- #
# installation
# --------------------------------------------------------------------------- #

def _install_native(app, ui, created_handler_factory):
    placed = []
    for cmd_id, name in CMD_NAMES.items():
        old = ui.commandDefinitions.itemById(cmd_id)
        if old:
            old.deleteMe()
        tooltip = _TOOLTIPS[cmd_id]
        sub = os.path.join(RES_DIR, 'cylinder' if cmd_id == CMD_CYL else 'plane')
        folder = sub if os.path.isdir(sub) else RES_DIR
        cmd_def = ui.commandDefinitions.addButtonDefinition(cmd_id, name, tooltip, folder)
        cmd_def.commandCreated.add(created_handler_factory())
        placed.append('%s -> %s' % (name, _place(ui, cmd_def) or 'NO PANEL'))
    return '; '.join(placed)


_TOOLTIPS = {
    CMD_CYL: ('Fit a cylinder to a painted patch of surface.\n\n'
              'Drag the left mouse button to paint. Shift paints through the part, '
              'Ctrl erases. Reports the diameter, the axis and how far the surface '
              'actually deviates from the fitted cylinder.'),
    CMD_PLANE: ('Fit a plane to a painted patch of surface, create one parallel '
                'to the screen through a point or the centre of mass of an object, '
                'or through three points you move with the triad.\n\n'
                'Drag the left mouse button to paint. Shift paints through the part, '
                'Ctrl erases. Reports the normal and how far the surface actually '
                'deviates from the fitted plane.'),
}


def _place(ui, cmd_def):
    for group in PANEL_GROUPS:
        for panel_id in group:
            panel = ui.allToolbarPanels.itemById(panel_id)
            if panel:
                old = panel.controls.itemById(cmd_def.id)
                if old:
                    old.deleteMe()
                panel.controls.addCommand(cmd_def)
                return panel_id
    return None


def _uninstall_native(ui):
    for cmd_id in CMD_NAMES:
        for group in PANEL_GROUPS:
            for panel_id in group:
                panel = ui.allToolbarPanels.itemById(panel_id)
                c = panel.controls.itemById(cmd_id) if panel else None
                if c:
                    c.deleteMe()
        cd = ui.commandDefinitions.itemById(cmd_id)
        if cd:
            cd.deleteMe()


# --------------------------------------------------------------------------- #
# dev bridge - how this gets tested inside a live Fusion
# --------------------------------------------------------------------------- #

def dev_ping(app, job):
    design = adsk.fusion.Design.cast(app.activeProduct)
    return {'doc': app.activeDocument.name if app.activeDocument else None,
            'design': bool(design),
            'parametric': is_parametric(design) if design else None}


def dev_env(app, job):
    design = adsk.fusion.Design.cast(app.activeProduct)
    vp = app.activeViewport
    cam = vp.camera
    bodies = []
    for b in visible_bodies(app):
        tm = triangle_mesh(b)
        bodies.append({'name': b.name, 'mesh_body': _is_mesh_body(b),
                       'triangles': tm.triangleCount if tm else 0})
    return {
        'parametric': is_parametric(design) if design else None,
        'units': design.unitsManager.defaultLengthUnits if design else None,
        'camera_type': cam.cameraType,
        'viewport': [vp.width, vp.height],
        'eye': [cam.eye.x, cam.eye.y, cam.eye.z],
        'target': [cam.target.x, cam.target.y, cam.target.z],
        'bodies': bodies,
    }


def dev_ray(app, job):
    """Unproject a viewport point and report BOTH ray models, not just the winner.

    Reporting only the winner hides the case that matters: at the exact centre of the
    viewport the two candidates coincide, so a zero error there proves nothing. The
    corners are where a wrong choice shows up.
    """
    vp = app.activeViewport
    pt = adsk.core.Point2D.create(*job.get('at', [vp.width / 2.0, vp.height / 2.0]))
    s = session() or new_session(app, 'cylinder')
    ensure_targets(app, s)

    p = vp.viewToModelSpace(pt)
    cam = vp.camera
    eye = cam.eye
    view_dir = adsk.core.Vector3D.create(cam.target.x - eye.x, cam.target.y - eye.y,
                                         cam.target.z - eye.z)
    view_dir.normalize()
    to_p = adsk.core.Vector3D.create(p.x - eye.x, p.y - eye.y, p.z - eye.z)
    to_p.normalize()
    scale = max(1.0, eye.distanceTo(cam.target)) * 0.1
    errs = {}
    for mode, origin, d in (('perspective', eye, to_p), ('orthographic', p, view_dir)):
        probe = adsk.core.Point3D.create(origin.x + d.x * scale, origin.y + d.y * scale,
                                         origin.z + d.z * scale)
        back = vp.modelToViewSpace(probe)
        errs[mode] = math.hypot(back.x - pt.x, back.y - pt.y) if back else None

    fresh = dict(s)
    fresh['ray_mode'] = None
    origin, d = ray_from_view(vp, pt, fresh)
    hit = hit_model(app, s, origin, d)
    return {'at': [pt.x, pt.y], 'camera_type': cam.cameraType,
            'origin': [origin.x, origin.y, origin.z], 'dir': [d.x, d.y, d.z],
            'reprojection_error_px': errs, 'chosen': fresh.get('ray_mode'),
            'origin_is_eye': abs(origin.x - eye.x) < 1e-9 and abs(origin.y - eye.y) < 1e-9,
            'hit': None if hit is None else {'point_mm': [v * CM for v in hit[0]],
                                             'body': s['targets'][hit[1]]['name']}}


def dev_open(app, job):
    ui = app.userInterface
    cmd_id = CMD_PLANE if job.get('kind') == 'plane' else CMD_CYL
    cd = ui.commandDefinitions.itemById(cmd_id)
    if cd is None:
        return {'ok': False, 'error': 'command %s is not registered' % cmd_id}
    cd.execute()
    adsk.doEvents()
    return {'opened': cmd_id}


def dev_paint(app, job):
    """Paint at one or more viewport points, exactly as a drag would."""
    s = session()
    if s is None:
        return {'error': 'no command is open - run the open job first'}
    vp = app.activeViewport
    pts = job.get('points') or [[vp.width / 2.0, vp.height / 2.0]]
    through = bool(job.get('through', False))
    erase = bool(job.get('erase', False))
    diameter = float(job.get('diameter', 5.0))
    scope = job.get('scope', SCOPE_ONE)
    results = []
    for xy in pts:
        results.append(paint_at(app, s, adsk.core.Point2D.create(xy[0], xy[1]),
                                through, erase, diameter, scope, vp))
    run_fit(s)
    st = state()
    if getattr(st, 'command', None):
        _refresh_info(st.command.commandInputs, s)
    redraw(app, s)
    return {'dabs': results, 'painted': painted_count(s), 'fit': _fit_json(s),
            'error': s.get('fit_error')}


def dev_paint_world(app, job):
    """Paint at model-space points (mm) by projecting them to the viewport first.

    The point of going through the viewport rather than straight to the triangles is
    that this then exercises the real path - unproject, ray, hit, brush - so a
    repeatable scripted stroke tests the same code a drag does. Points facing away
    from the camera are reported as misses rather than silently skipped.
    """
    s = session()
    if s is None:
        return {'error': 'no command is open - run the open job first'}
    vp = app.activeViewport
    through = bool(job.get('through', False))
    erase = bool(job.get('erase', False))
    diameter = float(job.get('diameter', 5.0))
    scope = job.get('scope', SCOPE_ALL)
    misses = 0
    detail = []
    verbose = bool(job.get('verbose'))
    for xyz in job.get('points', []):
        p3 = adsk.core.Point3D.create(xyz[0] * MM, xyz[1] * MM, xyz[2] * MM)
        pt = vp.modelToViewSpace(p3)
        if pt is None:
            misses += 1
            if verbose:
                detail.append({'at': xyz, 'projected': None})
            continue
        r = paint_at(app, s, pt, through, erase, diameter, scope, vp)
        # a miss is the RAY missing the model - not a dab that changed nothing
        # because those triangles were already painted by an overlapping dab
        if r.get('reason'):
            misses += 1
        if verbose and len(detail) < 12:
            hp = r.get('point')
            detail.append({'at': xyz, 'projected': [pt.x, pt.y],
                           'painted': r.get('painted'), 'reason': r.get('reason'),
                           'hit_mm': [v * CM for v in hp] if hp else None,
                           'hit_body': r.get('body'),
                           'gap_mm': (math.dist([v * CM for v in hp], xyz)
                                      if hp else None)})
    run_fit(s)
    # REFRESH THE DIALOG FIRST, THEN DRAW.
    # Writing to a command input makes Fusion re-render the command, and that wipes
    # every custom graphics group in the document. Drawing afterwards is the whole
    # difference between an overlay you can see and an empty group. on_mouse already
    # does it in this order; these dev commands must match it or they test a
    # different code path from the one the mouse takes.
    st = state()
    if getattr(st, 'command', None):
        _refresh_info(st.command.commandInputs, s)
    redraw(app, s)
    out = {'painted': painted_count(s), 'misses': misses, 'fit': _fit_json(s),
           'error': s.get('fit_error')}
    if verbose:
        cam = vp.camera
        out['detail'] = detail
        out['camera_eye_mm'] = [cam.eye.x * CM, cam.eye.y * CM, cam.eye.z * CM]
        out['camera_target_mm'] = [cam.target.x * CM, cam.target.y * CM,
                                   cam.target.z * CM]
        out['targets'] = [m['name'] for m in s['targets'].values()]
    return out


def dev_pick_raw(app, job):
    """What the two native pickers return, UNFILTERED, for one model point.

    hit_model throws away any hit whose body is not in the target table, so when it
    reports nothing there is no way to tell a genuine miss from a hit that was
    discarded on a key mismatch. This shows the difference.
    """
    vp = app.activeViewport
    s = session() or new_session(app, 'cylinder')
    ensure_targets(app, s)
    xyz = job.get('at_mm')
    if xyz:
        pt = vp.modelToViewSpace(adsk.core.Point3D.create(*[v * MM for v in xyz]))
    else:
        pt = adsk.core.Point2D.create(vp.width / 2.0, vp.height / 2.0)
    origin, d = ray_from_view(vp, pt, None)
    design = adsk.fusion.Design.cast(app.activeProduct)
    root = design.rootComponent

    hits = adsk.core.ObjectCollection.create()
    ents = root.findBRepUsingRay(                 # positional only: the binding
        origin, d,                                # rejects keyword arguments
        adsk.fusion.BRepEntityTypes.BRepFaceEntityType, -1, True, hits)
    brep = []
    for i in range(ents.count if ents else 0):
        face = ents.item(i)
        b = face.body
        brep.append({
            'body_name': b.name,
            'key': body_key(b),
            'has_assembly_context': bool(getattr(b, 'assemblyContext', None)),
            'native_key': body_key(b.nativeObject) if getattr(b, 'nativeObject', None) else None,
            'key_is_a_target': body_key(b) in s['targets'],
            'hit_mm': [hits.item(i).x * CM, hits.item(i).y * CM, hits.item(i).z * CM],
        })
    meshes = []
    for key, m in s['targets'].items():
        if not m['is_mesh']:
            continue
        pts = m['body'].calculateCollisionsWithRay(origin, d)
        meshes.append({'body_name': m['name'], 'collisions': len(pts)})
    boxes = []
    for key, m in s['targets'].items():
        try:
            bb = m['body'].boundingBox
            boxes.append({'name': m['name'],
                          'min_mm': [bb.minPoint.x * CM, bb.minPoint.y * CM,
                                     bb.minPoint.z * CM],
                          'max_mm': [bb.maxPoint.x * CM, bb.maxPoint.y * CM,
                                     bb.maxPoint.z * CM],
                          'triangles': m.get('n_tri')})
        except Exception:
            boxes.append({'name': m['name'], 'min_mm': None})
    return {'viewport_pt': [pt.x, pt.y],
            'ray_origin_mm': [origin.x * CM, origin.y * CM, origin.z * CM],
            'ray_dir': [d.x, d.y, d.z],
            'boxes': boxes,
            'targets': [{'name': m['name'], 'key': k[:24],
                         'native_key': (body_key(m['body'].nativeObject)[:24]
                                        if getattr(m['body'], 'nativeObject', None) else None)}
                        for k, m in s['targets'].items()],
            'brep_hits': brep, 'mesh_hits': meshes,
            'hit_model': hit_model(app, s, origin, d) is not None}


def dev_capture(app, job):
    """Save the viewport to a PNG. The only way to check the overlay is really drawn."""
    vp = app.activeViewport
    path = job.get('path') or os.path.join(ADDIN_DIR, 'capture.png')
    adsk.doEvents()
    vp.refresh()
    ok = vp.saveAsImageFile(path, int(job.get('width', 1100)),
                            int(job.get('height', 800)))
    cg = graphics_root(app)
    groups = []
    for gi in range(cg.count if cg else 0):
        g = cg.item(gi)
        ents = []
        for ei in range(g.count):
            e = g.item(ei)
            ents.append({'type': e.objectType.split('::')[-1],
                         'visible': e.isVisible, 'depth': e.depthPriority})
        groups.append({'entities': ents, 'visible': g.isVisible})
    s = session()
    return {'saved': bool(ok), 'path': path,
            'last_draw': getattr(state(), 'last_draw', None),
            'graphics_groups': cg.count if cg else None, 'groups': groups,
            'painted': painted_count(s) if s else None,
            'has_fit': bool(s and s.get('fit'))}


def dev_gfx_test(app, job):
    """Minimal custom-graphics smoke test, step by step, to find where it dies."""
    out = {}
    cg = graphics_root(app)
    out['root'] = cg is not None
    while cg.count:
        cg.item(0).deleteMe()
    g = cg.add()
    out['group'] = g is not None
    out['group_count_after_add'] = cg.count

    coords = adsk.fusion.CustomGraphicsCoordinates.create(
        [0.0, 0.0, 0.0, 5.0, 0.0, 0.0, 5.0, 5.0, 0.0])
    out['coords'] = coords is not None
    try:
        lines = g.addLines(coords, [0, 1, 1, 2], False)
        out['addLines'] = lines is not None
    except Exception:
        out['addLines_error'] = short_error(traceback.format_exc())
    out['count_after_lines'] = g.count

    try:
        mesh = g.addMesh(coords, [0, 1, 2], [], [])
        out['addMesh'] = mesh is not None
        if mesh:
            mesh.color = adsk.fusion.CustomGraphicsSolidColorEffect.create(
                adsk.core.Color.create(255, 138, 0, 255))
            out['colour_set'] = True
            if job.get('depth'):
                mesh.depthPriority = int(job['depth'])
                out['depth_set'] = mesh.depthPriority
    except Exception:
        out['addMesh_error'] = short_error(traceback.format_exc())
    if job.get('refresh_info'):
        st = state()
        if getattr(st, 'command', None):
            _refresh_info(st.command.commandInputs, session())
            out['refreshed_info'] = True
    if job.get('big'):
        # same shape of payload redraw builds: many triangles, offset coordinates
        s = session()
        if s:
            _draw_painted(g, s)
            out['big_painted'] = painted_count(s)
    out['count_after_mesh'] = g.count
    out['root_groups'] = cg.count
    adsk.doEvents()
    app.activeViewport.refresh()
    return out


def dev_samples(app, job):
    """Where the marked samples actually are - the check that the brush marks the
    region under it and nothing else."""
    s = session()
    if s is None:
        return {'error': 'no command is open'}
    from_mm = job.get('from_mm')
    origin = tuple(v * MM for v in from_mm) if from_mm else None
    worst = 0.0
    n = 0
    lo = [1e30] * 3
    hi = [-1e30] * 3
    for key, marks in s['samples'].items():
        for mark in marks:
            got = sample_position(s, key, mark)
            if got is None:
                continue
            p = got[0]
            n += 1
            for k in range(3):
                lo[k] = min(lo[k], p[k])
                hi[k] = max(hi[k], p[k])
            if origin:
                worst = max(worst, math.dist(p, origin))
    return {'samples': n,
            'furthest_from_point_mm': worst * CM if origin else None,
            'bbox_mm': None if not n else [[v * CM for v in lo], [v * CM for v in hi]],
            'area_mm2': painted_area_mm2(s)}


def dev_stroke(app, job):
    """Simulate a real drag: dab, append graphics, no fit until the button lifts.

    Walks exactly the path on_mouse takes, so the timings here are the ones the user
    feels. Reports the worst dab as well as the mean, because a stroke that averages
    well but stalls every so often still feels broken.
    """
    s = session()
    if s is None:
        return {'error': 'no command is open'}
    vp = app.activeViewport
    diameter = float(job.get('diameter', 5.0))
    through = bool(job.get('through', False))
    scope = job.get('scope', SCOPE_ALL)
    times, cursor_times, draw_times, ring_times = [], [], [], []
    for xyz in job.get('points', []):
        p3 = adsk.core.Point3D.create(*[v * MM for v in xyz])
        pt = vp.modelToViewSpace(p3)
        if pt is None:
            continue
        t0 = time.perf_counter()
        added = paint_at(app, s, pt, through, False, diameter, scope, vp)
        ta = time.perf_counter()
        if not job.get('nodraw'):
            draw_added(app, s, added.get('added'))
        t1 = time.perf_counter()
        ring = _brush_ring(vp, pt, s, diameter)
        tb = time.perf_counter()
        if not job.get('nodraw'):
            draw_cursor(app, s, ring)
        t2 = time.perf_counter()
        times.append((ta - t0) * 1000.0)
        draw_times.append((t1 - ta) * 1000.0)
        ring_times.append((tb - t1) * 1000.0)
        cursor_times.append((t2 - tb) * 1000.0)
    t0 = time.perf_counter()
    draw_added(app, s, None, force=True)
    run_fit(s)
    st = state()
    if getattr(st, 'command', None):
        _refresh_info(st.command.commandInputs, s)
    redraw(app, s)
    end_ms = (time.perf_counter() - t0) * 1000.0

    def stats(v):
        return None if not v else {'mean': round(sum(v) / len(v), 2),
                                   'worst': round(max(v), 2)}
    return {'dabs': len(times), 'samples': painted_count(s),
            'paint_ms': stats(times), 'draw_paint_ms': stats(draw_times),
            'ray_ms': stats(ring_times), 'draw_cursor_ms': stats(cursor_times),
            'stroke_end_ms': round(end_ms, 1),
            'fit': None if not s.get('fit') else
                   {'radius_mm': s['fit'].get('radius', 0) * CM,
                    'rms_mm': s['fit']['rms'] * CM}}


def dev_probe_outputs(app, job):
    """Can a parametric design get a construction plane WITHOUT leaving a body?

    Two candidates, both previously assumed to fail and never actually tried:
      A. setByPlane inside a BaseFeature edit - a base feature is a direct-modelling
         context, so the direct-only restriction might not apply in there.
      B. build the helper body, derive the plane from its face, then delete the body
         and see whether the plane survives.
    """
    design = adsk.fusion.Design.cast(app.activeProduct)
    root = design.rootComponent
    out = {'parametric': is_parametric(design)}
    plane = adsk.core.Plane.create(adsk.core.Point3D.create(0.0, 0.0, 3.0),
                                   adsk.core.Vector3D.create(0.0, 0.3, 0.95))

    # A - inside a base feature edit
    try:
        base = root.features.baseFeatures.add()
        base.startEdit()
        try:
            ip = root.constructionPlanes.createInput()
            ok = ip.setByPlane(plane)
            out['A_setByPlane_accepted'] = bool(ok)
            cp = root.constructionPlanes.add(ip) if ok else None
            out['A_plane_created'] = cp is not None
        finally:
            base.finishEdit()
        cp = None
        if out.get('A_plane_created'):
            cp = root.constructionPlanes.item(root.constructionPlanes.count - 1)
            out['A_still_valid_after_edit'] = bool(cp and cp.isValid)
        # does it survive removing the (now empty) base feature it was made inside?
        try:
            base.deleteMe()
            out['A_base_deleted'] = True
        except Exception:
            out['A_base_deleted'] = False
        try:
            out['A_plane_survives_base_delete'] = bool(cp and cp.isValid)
        except Exception:
            out['A_plane_survives_base_delete'] = False
        # and the same question for a construction AXIS
        base2 = root.features.baseFeatures.add()
        base2.startEdit()
        try:
            line = adsk.core.InfiniteLine3D.create(
                adsk.core.Point3D.create(0.0, 0.0, 1.0),
                adsk.core.Vector3D.create(0.0, 0.6, 0.8))
            ai = root.constructionAxes.createInput()
            ok2 = ai.setByLine(line)
            out['A_setByLine_accepted'] = bool(ok2)
            ax = root.constructionAxes.add(ai) if ok2 else None
            out['A_axis_created'] = ax is not None
        finally:
            base2.finishEdit()
        try:
            base2.deleteMe()
            out['A_axis_survives_base_delete'] = bool(ax and ax.isValid)
        except Exception:
            out['A_axis_survives_base_delete'] = False
        try:
            if ax and ax.isValid:
                ax.deleteMe()
            if cp and cp.isValid:
                cp.deleteMe()
        except Exception:
            pass
    except Exception:
        out['A_error'] = short_error(traceback.format_exc())

    # B - derive from a helper body, then delete the body
    try:
        tbm = adsk.fusion.TemporaryBRepManager.get()
        pts = [adsk.core.Point3D.create(x, y, 3.0)
               for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        lines = [adsk.core.Line3D.create(pts[i], pts[(i + 1) % 4]) for i in range(4)]
        wire, _ = tbm.createWireFromCurves(lines, False)
        face_body = tbm.createFaceFromPlanarWires([wire])
        base = root.features.baseFeatures.add()
        base.startEdit()
        try:
            body = root.bRepBodies.add(face_body, base)
        finally:
            base.finishEdit()
        face = _first_face(body, adsk.core.Plane.classType())
        ip = root.constructionPlanes.createInput()
        ok = ip.setByOffset(face, adsk.core.ValueInput.createByReal(0.0))
        cp = root.constructionPlanes.add(ip) if ok else None
        out['B_plane_created'] = cp is not None
        if cp:
            try:
                base.deleteMe()               # take the helper body away
                out['B_body_deleted'] = True
            except Exception:
                out['B_body_deleted'] = False
            try:
                out['B_plane_survives'] = bool(cp.isValid)
                out['B_planes_left'] = root.constructionPlanes.count
            except Exception:
                out['B_plane_survives'] = False
            try:
                if cp.isValid:
                    cp.deleteMe()
            except Exception:
                pass
    except Exception:
        out['B_error'] = short_error(traceback.format_exc())
    return out


def dev_glass(app, job):
    """Build the glass appearance and report what came back."""
    design = adsk.fusion.Design.cast(app.activeProduct)
    ap = glass_appearance(app, design)
    out = {'created': ap is not None, 'name': ap.name if ap else None,
           'in_design': [design.appearances.item(i).name
                         for i in range(design.appearances.count)]}
    if ap:
        props = []
        for i in range(ap.appearanceProperties.count):
            pr = ap.appearanceProperties.item(i)
            v = None
            try:
                v = pr.value
                v = [v.red, v.green, v.blue, v.opacity]
            except Exception:
                pass
            props.append((pr.name, v))
        out['properties'] = props
    if job.get('apply_to'):
        root = design.rootComponent
        for b in root.bRepBodies:
            if b.name == job['apply_to']:
                try:
                    b.appearance = ap
                    out['applied'] = True
                    out['now'] = b.appearance.name if b.appearance else None
                except Exception:
                    out['apply_error'] = short_error(traceback.format_exc())
    return out


def dev_inventory(app, job):
    """What is actually in the document: bodies (with their appearance), construction
    geometry, and timeline features. The check that no stray surface is left behind."""
    design = adsk.fusion.Design.cast(app.activeProduct)
    root = design.rootComponent
    bodies = []
    for b in list(root.bRepBodies) + list(root.meshBodies):
        item = {'name': b.name, 'type': b.objectType.split('::')[-1]}
        try:
            item['solid'] = b.isSolid
        except Exception:
            pass
        try:
            item['appearance'] = b.appearance.name if b.appearance else None
        except Exception:
            item['appearance'] = '<none>'
        try:
            item['opacity'] = b.opacity
        except Exception:
            pass
        try:
            bb = b.boundingBox
            item['size_mm'] = [round((bb.maxPoint.x - bb.minPoint.x) * CM, 4),
                               round((bb.maxPoint.y - bb.minPoint.y) * CM, 4),
                               round((bb.maxPoint.z - bb.minPoint.z) * CM, 4)]
        except Exception:
            pass
        bodies.append(item)
    return {
        'bodies': bodies,
        'planes': [root.constructionPlanes.item(i).name
                   for i in range(root.constructionPlanes.count)],
        'axes': [root.constructionAxes.item(i).name
                 for i in range(root.constructionAxes.count)],
        'timeline': None if not design.timeline else
                    [design.timeline.item(i).name for i in range(design.timeline.count)],
    }


def dev_probe_appearance(app, job):
    """Find a glass appearance and dump the properties we need to set on it."""
    out = {'libraries': []}
    want = (job.get('match') or 'glass').lower()
    hits = []
    for i in range(app.materialLibraries.count):
        lib = app.materialLibraries.item(i)
        try:
            n = lib.appearances.count
        except Exception:
            continue
        out['libraries'].append({'name': lib.name, 'appearances': n})
        for j in range(n):
            ap = lib.appearances.item(j)
            if want in ap.name.lower():
                hits.append({'lib': lib.name, 'name': ap.name, 'id': ap.id})
    out['matches'] = hits[:40]
    out['match_count'] = len(hits)

    pick = job.get('pick')
    if pick:
        for i in range(app.materialLibraries.count):
            lib = app.materialLibraries.item(i)
            for j in range(lib.appearances.count):
                ap = lib.appearances.item(j)
                if ap.name == pick:
                    props = []
                    for k in range(ap.appearanceProperties.count):
                        pr = ap.appearanceProperties.item(k)
                        item = {'name': pr.name, 'id': pr.id,
                                'type': pr.objectType.split('::')[-1]}
                        try:
                            item['value'] = pr.value
                        except Exception:
                            pass
                        try:
                            c = pr.value
                            item['value'] = [c.red, c.green, c.blue, c.opacity]
                        except Exception:
                            pass
                        props.append(item)
                    out['picked'] = {'lib': lib.name, 'name': ap.name,
                                     'properties': props}
                    return out
    return out


def dev_camera(app, job):
    """Point the camera at a known direction so a scripted stroke is repeatable."""
    vp = app.activeViewport
    cam = vp.camera
    if job.get('eye'):
        cam.eye = adsk.core.Point3D.create(*[v * MM for v in job['eye']])
    if job.get('target'):
        cam.target = adsk.core.Point3D.create(*[v * MM for v in job['target']])
    if job.get('up'):
        cam.upVector = adsk.core.Vector3D.create(*job['up'])
    cam.isSmoothTransition = False
    vp.camera = cam
    if job.get('fit', False):
        vp.fit()
    adsk.doEvents()
    vp.refresh()
    cam = vp.camera
    return {'eye_mm': [cam.eye.x * CM, cam.eye.y * CM, cam.eye.z * CM],
            'target_mm': [cam.target.x * CM, cam.target.y * CM, cam.target.z * CM],
            'type': cam.cameraType, 'viewport': [vp.width, vp.height]}


def dev_paint_all(app, job):
    """Paint every triangle of a body outright - the fit-quality test that does not
    depend on where the camera happens to be."""
    s = session()
    if s is None:
        return {'error': 'no command is open'}
    ensure_targets(app, s)
    name = job.get('body')
    hits = 0
    for key, mesh in s['targets'].items():
        if name and mesh['name'] != name:
            continue
        if mesh_for(s, key) is None:
            continue
        # One sample at the centre of every triangle, on that triangle's own lattice,
        # so the whole body is marked without depending on the camera.
        marks = s['samples'].setdefault(key, set())
        for t in range(mesh['n_tri']):
            fr = tri_frame(s, key, t)
            if fr is None:
                continue
            _o, _e1, _e2, _n, _corners, longest = fr
            marks.add((t, step_bucket(longest, longest), 0, 0))   # (0,0) = centroid
            hits += 1
        s['locked'] = key
    run_fit(s)
    # REFRESH THE DIALOG FIRST, THEN DRAW.
    # Writing to a command input makes Fusion re-render the command, and that wipes
    # every custom graphics group in the document. Drawing afterwards is the whole
    # difference between an overlay you can see and an empty group. on_mouse already
    # does it in this order; these dev commands must match it or they test a
    # different code path from the one the mouse takes.
    st = state()
    if getattr(st, 'command', None):
        _refresh_info(st.command.commandInputs, s)
    redraw(app, s)
    return {'painted': hits, 'fit': _fit_json(s), 'error': s.get('fit_error')}


def _fit_json(s):
    f = s.get('fit')
    if not f:
        return None
    out = {}
    for k, v in f.items():
        if isinstance(v, tuple):
            out[k] = list(v)
        else:
            out[k] = v
    for k in ('radius', 'rms', 'max_dev', 'length'):
        if k in out:
            out[k + '_mm'] = out[k] * CM
    if 'radius' in out:
        out['diameter_mm'] = out['radius'] * 2 * CM
    return out


def dev_mouse_log(app, job):
    st = state()
    return {'events': dict(st.mouse_seen), 'session': st.session is not None}


def dev_read(app, job):
    st = state()
    cmd = getattr(st, 'command', None)
    if cmd is None:
        return {'error': 'no command open'}
    out = {}
    for i in range(cmd.commandInputs.count):
        ci = cmd.commandInputs.item(i)
        try:
            if hasattr(ci, 'selectedItem') and ci.selectedItem:
                out[ci.id] = ci.selectedItem.name
            elif hasattr(ci, 'formattedText'):
                out[ci.id] = ci.formattedText
            else:
                out[ci.id] = ci.value
        except Exception:
            out[ci.id] = '<unreadable>'
    return out


def dev_set(app, job):
    st = state()
    cmd = getattr(st, 'command', None)
    if cmd is None:
        return {'error': 'no command open'}
    inputs = cmd.commandInputs
    for cid, val in (job.get('values') or {}).items():
        ci = inputs.itemById(cid)
        if ci is None:
            continue
        if hasattr(ci, 'listItems') and isinstance(val, str):
            for i in range(ci.listItems.count):
                item = ci.listItems.item(i)
                item.isSelected = (item.name == val)
        else:
            ci.value = val
    return dev_read(app, job)


def dev_ok(app, job):
    st = state()
    cmd = getattr(st, 'command', None)
    if cmd is None:
        return {'error': 'no command open'}
    cmd.doExecute(False)
    adsk.doEvents()
    return {'executed': True}


def dev_points(app, job):
    """Three points method, with the dialog already open by hand:
    {"points": [[x, y, z] mm, ...], "sel": i, "space": "World", "delete": true}.
    Every key is optional; returns the points, the plane and the triad's position."""
    st = state()
    s, cmd = st.session, getattr(st, 'command', None)
    if s is None or cmd is None:
        return {'error': 'no command open'}
    if not points_mode(s):
        return {'error': 'Plane from is not "%s"' % METHOD_POINTS}
    inputs = cmd.commandInputs
    if 'points' in job:
        s['points'] = [tuple(c * MM for c in p) for p in job['points']][:3]
        s['sel'] = len(s['points']) - 1 if s['points'] else None
    if 'sel' in job:
        s['sel'] = job['sel']
    if 'space' in job and job['space'] in SPACES:
        s['space'] = job['space']
    if job.get('delete'):
        delete_selected(app, s, inputs)
    update_points_fit(s)
    place_triad(inputs, s)
    _refresh_info(inputs, s)
    redraw(app, s)
    out = {'points_mm': [[c * CM for c in p] for p in s['points']], 'sel': s['sel'],
           'space': s['space'], 'fit': _fit_json(s), 'error': s.get('fit_error')}
    triad = inputs.itemById('triad')
    if triad is not None:
        o, x, y, z = triad.transform.getAsCoordinateSystem()
        out['triad'] = {'visible': triad.isVisible, 'origin_mm': [o.x * CM, o.y * CM,
                        o.z * CM], 'x': [x.x, x.y, x.z], 'z': [z.x, z.y, z.z]}
    return out


def dev_clear(app, job):
    s = session()
    if s:
        clear_paint(s)
        redraw(app, s)
    return {'cleared': True}


def dev_make_test(app, job):
    """A scratch document with the awkward cases: a cylinder, a plane, a cylinder
    inside a moved component (assembly coordinates), and a mesh copy of one."""
    doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
    design = adsk.fusion.Design.cast(app.activeProduct)
    root = design.rootComponent
    tbm = adsk.fusion.TemporaryBRepManager.get()
    parametric = is_parametric(design)

    def place(temp, name):
        if parametric:
            base = root.features.baseFeatures.add()
            base.startEdit()
            try:
                b = root.bRepBodies.add(temp, base)
                b.name = name      # inside the edit; a rename after finishEdit is lost
            finally:
                base.finishEdit()
        else:
            b = root.bRepBodies.add(temp)
            b.name = name
        return b

    made = []
    cyl = tbm.createCylinderOrCone(adsk.core.Point3D.create(0, 0, 0), 1.234,
                                   adsk.core.Point3D.create(0, 0, 4.0), 1.234)
    made.append(place(cyl, 'Cyl r12.34mm').name)
    box = tbm.createBox(adsk.core.OrientedBoundingBox3D.create(
        adsk.core.Point3D.create(6.0, 0, 1.0), adsk.core.Vector3D.create(1, 0, 0),
        adsk.core.Vector3D.create(0, 1, 0), 4.0, 4.0, 2.0))
    made.append(place(box, 'Box 40x40x20mm').name)

    shift = adsk.core.Matrix3D.create()
    shift.translation = adsk.core.Vector3D.create(-8.0, 3.0, 0.0)
    occ = root.occurrences.addNewComponent(shift)   # transform AT CREATION: assigning
    sub = occ.component                             # occ.transform later needs a
                                                    # snapshot and quietly no-ops
    cyl2 = tbm.createCylinderOrCone(adsk.core.Point3D.create(0, 0, 0), 0.77,
                                    adsk.core.Point3D.create(0, 0, 3.0), 0.77)
    if parametric:
        base = sub.features.baseFeatures.add()
        base.startEdit()
        try:
            b = sub.bRepBodies.add(cyl2, base)
            b.name = 'Cyl r7.7mm in moved comp'
        finally:
            base.finishEdit()
    else:
        b = sub.bRepBodies.add(cyl2)
        b.name = 'Cyl r7.7mm in moved comp'
    made.append(b.name)
    try:
        design.snapshots.add()
    except Exception:
        pass

    app.activeViewport.fit()
    adsk.doEvents()
    return {'doc': doc.name, 'bodies': made, 'parametric': parametric}


def dev_outputs(app, job):
    s = session()
    if s is None or not s.get('fit'):
        return {'error': 'nothing fitted'}
    made = create_outputs(app, s, job.get('output', OUT_BOTH))
    return {'made': made}


def dev_profile(app, job):
    """Time every stage of painting on the OPEN document without touching it.

    Uses a private session (never stored in state(), so an open dialog is not
    disturbed) and draws into its own custom graphics group, deleted before return.
    """
    T = {}

    def tick(name, t0):
        T[name] = round((time.perf_counter() - t0) * 1000.0, 1)

    t0 = time.perf_counter()
    importlib.reload(sys.modules[__name__])
    tick('reload_core', t0)

    s = {'kind': 'cylinder', 'targets': {}, 'samples': {}, 'frames': {}, 'locked': None,
         'grids': {}, 'fit': None, 'fit_error': None, 'ray_mode': None, 'dabs': 0,
         'last_dab': None, 'doc': app.activeDocument.name}
    t0 = time.perf_counter()
    bodies = visible_bodies(app)
    tick('visible_bodies', t0)
    t0 = time.perf_counter()
    ensure_targets(app, s)
    tick('ensure_targets', t0)
    T['bodies'] = [b.name for b in bodies]

    vp = app.activeViewport
    diameter = float(job.get('diameter', 5.0))
    radius = diameter * MM * 0.5
    # find screen points that hit something
    hits = []
    ray_times = []
    W, H = vp.width, vp.height
    for gy in range(1, 12):
        for gx in range(1, 16):
            pt = adsk.core.Point2D.create(W * gx / 16.0, H * gy / 12.0)
            t0 = time.perf_counter()
            o, d = ray_from_view(vp, pt, s)
            h = hit_model(app, s, o, d)
            ray_times.append((time.perf_counter() - t0) * 1000.0)
            if h:
                hits.append((pt.x, pt.y, h[1]))
    T['ray+hit_ms'] = {'mean': round(sum(ray_times) / len(ray_times), 2),
                       'worst': round(max(ray_times), 2), 'n': len(ray_times)}
    if job.get('stroke_mm'):
        q = vp.modelToViewSpace(adsk.core.Point3D.create(*[v * MM for v in job['stroke_mm'][0]]))
        o, d = ray_from_view(vp, q, s)
        h = hit_model(app, s, o, d)
        if h:
            hits.insert(0, (q.x, q.y, h[1]))
    if not hits:
        return {'timings': T, 'error': 'nothing under the viewport grid'}
    want = job.get('body')
    pick = None
    for x, y, k in hits:
        if want is None or s['targets'][k]['name'] == want:
            pick = (x, y, k)
            break
    pick = pick or hits[len(hits) // 2]
    x0, y0, key = pick
    s['locked'] = key
    T['stroke_body'] = s['targets'][key]['name']

    T['mesh_cached_before'] = 'idx' in s['targets'][key] or (
        (s.get('doc'), key) in (getattr(state(), 'meshes', None) or {}))
    if job.get('cold'):
        (getattr(state(), 'meshes', None) or {}).pop((s.get('doc'), key), None)
        for k in [k for k in s['targets'][key] if k not in ('body', 'name', 'is_mesh')]:
            del s['targets'][key][k]
    t0 = time.perf_counter()
    mesh_for(s, key)
    tick('mesh_for', t0)
    T['tri'] = s['targets'][key]['n_tri']
    t0 = time.perf_counter()
    grid_for(s, key)
    tick('grid_build', t0)

    dab_times, n_added = [], 0
    stroke = job.get('stroke_mm')         # model points, projected like dev_stroke
    pts2d = []
    if stroke:
        for xyz in stroke:
            q = vp.modelToViewSpace(adsk.core.Point3D.create(*[v * MM for v in xyz]))
            if q is not None:
                pts2d.append(q)
    else:
        for i in range(int(job.get('dabs', 40))):
            pts2d.append(adsk.core.Point2D.create(x0 + (i - 20) * 2.0, y0 + (i - 20) * 0.5))
    for pt in pts2d:
        t0 = time.perf_counter()
        r = paint_at(app, s, pt, bool(job.get('through')), False, diameter, SCOPE_ONE, vp)
        dab_times.append((time.perf_counter() - t0) * 1000.0)
        n_added += sum(len(v) for v in r['added'].values())
    T['dab_ms'] = {'mean': round(sum(dab_times) / len(dab_times), 2),
                   'worst': round(max(dab_times), 2)}
    hit_t, near_t, ncand = [], [], []
    for pt in pts2d[:10]:
        o, d = ray_from_view(vp, pt, s)
        t0 = time.perf_counter()
        h = hit_model(app, s, o, d, key)
        hit_t.append((time.perf_counter() - t0) * 1000.0)
        if h:
            t0 = time.perf_counter()
            got = triangles_near(s, key, h[0], radius)
            near_t.append((time.perf_counter() - t0) * 1000.0)
            ncand.append(len(got))
    T['hit_model_ms'] = hit_t
    T['triangles_near_ms'] = near_t
    T['triangles_found'] = ncand
    try:
        T['radio_faces'] = s['targets'][key]['body'].faces.count
    except Exception:
        pass
    T['samples'] = painted_count(s)
    # samples whose normal faces away from the camera can only be on a far wall
    _o, vd = ray_from_view(vp, pts2d[0], s)
    back = 0
    for k, marks in s['samples'].items():
        for mk in marks:
            sp = sample_position(s, k, mk)
            if sp and sp[1][0] * vd.x + sp[1][1] * vd.y + sp[1][2] * vd.z > 0.0:
                back += 1
    T['samples_far_wall'] = back

    t0 = time.perf_counter()
    painted_geometry(s)
    tick('painted_geometry', t0)
    t0 = time.perf_counter()
    run_fit(s)
    tick('run_fit', t0)
    T['fit_error'] = s.get('fit_error')
    t0 = time.perf_counter()
    report(s)
    tick('report', t0)

    cg = graphics_root(app)
    g = cg.add()
    try:
        t0 = time.perf_counter()
        _draw_painted(g, s)
        tick('draw_full_overlay', t0)
        if s.get('fit'):
            t0 = time.perf_counter()
            _draw_fit(g, s['fit'], s['kind'])
            tick('draw_fit', t0)
        t0 = time.perf_counter()
        _touch_view(app)
        tick('viewport_refresh', t0)
    finally:
        t0 = time.perf_counter()
        g.deleteMe()
        tick('delete_group', t0)
    t0 = time.perf_counter()
    clear_paint(s)
    tick('clear_paint', t0)
    return {'timings': T}


DEV_COMMANDS = {
    'profile': dev_profile,
    'ping': dev_ping,
    'env': dev_env,
    'ray': dev_ray,
    'open': dev_open,
    'paint': dev_paint,
    'paint_all': dev_paint_all,
    'paint_world': dev_paint_world,
    'camera': dev_camera,
    'pick_raw': dev_pick_raw,
    'samples': dev_samples,
    'stroke': dev_stroke,
    'probe_outputs': dev_probe_outputs,
    'probe_appearance': dev_probe_appearance,
    'inventory': dev_inventory,
    'glass': dev_glass,
    'capture': dev_capture,
    'gfx_test': dev_gfx_test,
    'mouse_log': dev_mouse_log,
    'read': dev_read,
    'set': dev_set,
    'ok': dev_ok,
    'clear': dev_clear,
    'points': dev_points,
    'make_test': dev_make_test,
    'outputs': dev_outputs,
}

# --- PSI toolbar tab (psi_tab.py, shared by the suite) ----------------------------------- #

PSI_ENTRIES = [(CMD_CYL, 'fit'), (CMD_PLANE, 'fit')]


def install(*args):
    res = _install_native(*args)
    import psi_tab
    psi_tab.adopt(args[1], PSI_ENTRIES)
    return res


def uninstall(ui):
    import psi_tab
    for cid, _g in PSI_ENTRIES:
        psi_tab.unplace(ui, cid)
    _uninstall_native(ui)
