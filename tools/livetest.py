"""Acceptance test against a LIVE Fusion, through the dev bridge.

    py -3.10 tools/livetest.py

Builds a scratch document whose geometry has a known answer, aims the camera, paints
strokes through the real unproject -> ray -> hit -> brush path, and checks the fitted
numbers against the truth. tests/test_fit.py proves the maths; this proves the parts
that only exist inside Fusion - display-mesh extraction, assembly coordinates, the
ray, and the outputs.

Needs the add-in running with devbridge.on.
"""

import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fp import send, alive                                    # noqa: E402

PASS, FAIL = [], []

# What make_test builds, in millimetres.
CYL1 = {'r': 12.34, 'base': (0.0, 0.0, 0.0), 'axis': (0.0, 0.0, 1.0), 'len': 40.0}
CYL2 = {'r': 7.70, 'base': (-80.0, 30.0, 0.0), 'axis': (0.0, 0.0, 1.0), 'len': 30.0}
BOX_TOP_Z = 20.0
BOX_CENTRE = (60.0, 0.0)


def check(name, cond, detail=''):
    (PASS if cond else FAIL).append(name)
    print('  %-52s %s%s' % (name, 'ok' if cond else 'FAIL',
                            ('   ' + detail) if detail else ''))


def call(cmd, payload=None, quiet=False):
    res = send(cmd, payload)
    if not res.get('ok'):
        print('  !! %s failed: %s' % (cmd, str(res.get('error'))[:400]))
        return None
    r = res.get('result') or {}
    if isinstance(r, dict) and r.get('error') and not quiet:
        print('  !! %s reported: %s' % (cmd, r['error']))
    return r


def side_points(spec, phi_from, phi_to, n_phi, z_from, z_to, n_z):
    """Points on the curved wall of a cylinder, in mm."""
    out = []
    for i in range(n_phi):
        phi = math.radians(phi_from + (phi_to - phi_from) * i / max(1, n_phi - 1))
        for j in range(n_z):
            z = z_from + (z_to - z_from) * j / max(1, n_z - 1)
            out.append([spec['base'][0] + spec['r'] * math.cos(phi),
                        spec['base'][1] + spec['r'] * math.sin(phi),
                        spec['base'][2] + z])
    return out


def angle_between(a, b):
    d = abs(sum(x * y for x, y in zip(a, b)))
    return math.degrees(math.acos(max(-1.0, min(1.0, d))))


def axis_offset(point, base, axis):
    v = [p - b for p, b in zip(point, base)]
    t = sum(x * y for x, y in zip(v, axis))
    perp = [x - t * y for x, y in zip(v, axis)]
    return math.sqrt(sum(x * x for x in perp))


def test_cylinder(spec, label, cam_eye, cam_target, phi_range, diameter=4.0):
    print('\n--- %s (true radius %.2f mm) ---' % (label, spec['r']))
    call('camera', {'eye': cam_eye, 'target': cam_target, 'up': [0, 0, 1]})
    call('clear')
    pts = side_points(spec, phi_range[0], phi_range[1], 14,
                      spec['len'] * 0.15, spec['len'] * 0.85, 6)
    r = call('paint_world', {'points': pts, 'diameter': diameter})
    if not r:
        check('%s: painted' % label, False, 'no response')
        return
    check('%s: something got painted' % label, r['painted'] > 0,
          '%d samples, %d misses' % (r['painted'], r['misses']))
    fit = r.get('fit')
    if not fit:
        check('%s: a cylinder was fitted' % label, False, str(r.get('error')))
        return
    check('%s: a cylinder was fitted' % label, True)
    err_mm = abs(fit['radius_mm'] - spec['r'])
    check('%s: radius within 0.05 mm' % label, err_mm < 0.05,
          'got %.4f mm, true %.2f, off by %.4f' % (fit['radius_mm'], spec['r'], err_mm))
    ang = angle_between(fit['axis'], spec['axis'])
    check('%s: axis within 0.5 deg' % label, ang < 0.5, '%.4f deg' % ang)
    off = axis_offset([v * 10.0 for v in fit['axis_point']], spec['base'], spec['axis'])
    check('%s: axis passes through the true axis' % label, off < 0.05,
          '%.4f mm away' % off)
    check('%s: rms deviation is small' % label, fit['rms_mm'] < 0.1,
          'rms %.4f mm, worst %.4f mm' % (fit['rms_mm'], fit['max_dev_mm']))
    return fit


def main():
    if not alive():
        print('The dev bridge is not answering. Is the add-in running with '
              'devbridge.on next to it?')
        return 2

    print('=== setting up ===')
    print('  %s' % json.dumps(call('make_test') or {}))
    call('open', {'kind': 'cylinder'})

    test_cylinder(CYL1, 'plain cylinder', [0, -300, 60], [0, 0, 20], (200, 340))

    # The one in a moved component: the display mesh must come back in ASSEMBLY
    # coordinates, or the fit lands 80 mm away from the truth.
    fit2 = test_cylinder(CYL2, 'cylinder in a moved component',
                         [-80, -270, 45], [-80, 30, 15], (200, 340), diameter=3.0)
    if fit2:
        cx, cy = fit2['axis_point'][0] * 10.0, fit2['axis_point'][1] * 10.0
        check('moved component: axis is at the assembly position, not the origin',
              abs(cx - CYL2['base'][0]) < 0.1 and abs(cy - CYL2['base'][1]) < 0.1,
              'axis at (%.2f, %.2f), expected (%.1f, %.1f)'
              % (cx, cy, CYL2['base'][0], CYL2['base'][1]))

    print('\n--- through vs surface ---')
    # The brush has to be wide enough to REACH the far wall, or through mode is
    # correctly identical to surface mode and the test proves nothing. This cylinder
    # is 24.7 mm across, so the brush must be wider than 49 mm to reach the far wall.
    call('camera', {'eye': [0, -300, 60], 'target': [0, 0, 20], 'up': [0, 0, 1]})
    call('clear')
    one = call('paint_world', {'points': [[0.0, -CYL1['r'], 20.0]], 'diameter': 60.0,
                               'through': False})
    surface_n = one['painted'] if one else 0
    call('clear')
    two = call('paint_world', {'points': [[0.0, -CYL1['r'], 20.0]], 'diameter': 60.0,
                               'through': True})
    through_n = two['painted'] if two else 0
    check('through paints strictly more than surface', through_n > surface_n,
          'surface %d, through %d samples' % (surface_n, through_n))
    check('surface mode is not empty', surface_n > 0, '%d samples' % surface_n)

    print('\n--- the brush marks a REGION, not whole triangles ---')
    # The cylinder's side facets span its whole 40 mm height. Marking whole triangles
    # means one small dab drags in 40 mm of surface the brush never touched; marking
    # the region means the marks stay inside the brush.
    for diameter in (4.0, 10.0):
        call('clear')
        centre = [0.0, -CYL1['r'], 20.0]
        call('paint_world', {'points': [centre], 'diameter': diameter})
        st = call('samples', {'from_mm': centre}) or {}
        r_brush = diameter / 2.0
        got = st.get('furthest_from_point_mm')
        check('%.0f mm brush: every mark is inside the brush' % diameter,
              got is not None and got <= r_brush + 0.35,
              'furthest mark %.3f mm, brush radius %.1f' % (got or -1, r_brush))
        span = st.get('bbox_mm')
        if span:
            height = span[1][2] - span[0][2]
            check('%.0f mm brush: marks do not span the whole 40 mm facet' % diameter,
                  height <= diameter + 0.7,
                  'marked height %.2f mm (facet is 40 mm tall)' % height)
        area = st.get('area_mm2') or 0.0
        ideal = math.pi * r_brush * r_brush
        check('%.0f mm brush: marked area is about the brush footprint' % diameter,
              0.45 * ideal <= area <= 1.8 * ideal,
              'marked %.1f mm2, brush disc is %.1f mm2' % (area, ideal))

    print('\n--- erase ---')
    call('clear')
    a = call('paint_world', {'points': side_points(CYL1, 240, 300, 6, 10, 30, 4),
                             'diameter': 5.0})
    before = a['painted'] if a else 0
    b = call('paint_world', {'points': [[0.0, -CYL1['r'], 20.0]], 'diameter': 6.0,
                             'erase': True}, )
    after = b['painted'] if b else 0
    check('ctrl-erase removes painted triangles', after < before,
          '%d -> %d' % (before, after))

    print('\n--- outputs in a PARAMETRIC design ---')
    call('clear')
    call('paint_world', {'points': side_points(CYL1, 200, 340, 14, 6, 34, 6),
                         'diameter': 4.0})
    before = {b['name'] for b in (call('inventory') or {}).get('bodies', [])}
    made = call('outputs', {'output': 'Both'})
    if made:
        text = ', '.join(made.get('made', []))
        check('cylinder output: a body was created', 'body' in text, text)
        check('cylinder output: a construction axis was created',
              'construction axis' in text, text)
        inv = call('inventory') or {}
        new = [b for b in inv.get('bodies', []) if b['name'] not in before]
        want = 'Fit_Cylinder_Cyl r12.34mm'
        check('cylinder output: named Fit_Cylinder_<body>',
              any(b['name'] == want for b in new),
              'got %s, wanted %s' % ([b['name'] for b in new], want))
        check('cylinder output: the axis carries the same name',
              want in inv.get('axes', []), str(inv.get('axes')))
        check('cylinder output: the body is glass',
              any(b.get('appearance') == 'Fit Primitives Glass' for b in new),
              str([(b['name'], b.get('appearance')) for b in new]))

    print('\n--- the cylinder diameter can be overridden ---')
    call('clear')
    call('paint_world', {'points': side_points(CYL1, 200, 340, 14, 6, 34, 6),
                         'diameter': 4.0})
    shown = (call('read') or {}).get('diameter_out')
    check('the field is filled with the FITTED diameter after a stroke',
          shown is not None and abs(shown * 10.0 - 2 * CYL1['r']) < 0.1,
          'shows %.4f mm, fitted is about %.3f' % ((shown or 0) * 10.0, 2 * CYL1['r']))
    nominal = 18.0
    call('set', {'values': {'diameter_out': nominal / 10.0}})
    call('outputs', {'output': 'A body'})
    made = [b for b in (call('inventory') or {}).get('bodies', [])
            if b['name'].startswith('Fit_Cylinder')]
    size = made[-1].get('size_mm') if made else None
    check('the created cylinder is built at the chosen diameter',
          size is not None and abs(size[0] - nominal) < 0.01,
          'body measures %s mm across, asked for %.1f' % (size, nominal))
    info = (call('read') or {}).get('info', '')
    check('the report states the deviation against the chosen size',
          'against that size' in info,
          info[-160:].replace('<br/>', ' '))

    print('\n--- construction geometry leaves NO body behind ---')
    call('clear')
    call('paint_world', {'points': side_points(CYL1, 200, 340, 14, 6, 34, 6),
                         'diameter': 4.0})
    before = {b['name'] for b in (call('inventory') or {}).get('bodies', [])}
    made = call('outputs', {'output': 'Construction geometry'})
    inv = call('inventory') or {}
    added_bodies = [b['name'] for b in inv.get('bodies', []) if b['name'] not in before]
    check('asking for construction geometry adds no body at all',
          not added_bodies, 'it added %s' % added_bodies)
    text = ', '.join((made or {}).get('made', []))
    check('...but the construction axis is there', 'construction axis' in text, text)
    # The glass cylinder made a moment ago encloses the body it was fitted to. If it
    # were still a paint target this stroke would land on it and the name would come
    # back as Fit_Cylinder_Fit_Cylinder_...
    check('a generated body is not itself paintable',
          'Fit_Cylinder_Fit_' not in text, text)

    print('\n--- plane on the box top ---')
    call('open', {'kind': 'plane'})
    call('camera', {'eye': [60, -60, 300], 'target': [60, 0, 10], 'up': [0, 1, 0]})
    call('clear')
    pts = []
    for i in range(6):
        for j in range(6):
            pts.append([BOX_CENTRE[0] - 15 + 6 * i, BOX_CENTRE[1] - 15 + 6 * j,
                        BOX_TOP_Z])
    r = call('paint_world', {'points': pts, 'diameter': 5.0})
    if r and r.get('fit'):
        fit = r['fit']
        ang = angle_between(fit['normal'], (0.0, 0.0, 1.0))
        check('plane: normal is the box top within 0.1 deg', ang < 0.1, '%.5f deg' % ang)
        z = fit['origin'][2] * 10.0
        check('plane: sits on the true top face', abs(z - BOX_TOP_Z) < 0.02,
              'z = %.4f mm, expected %.1f' % (z, BOX_TOP_Z))
        check('plane: rms is essentially zero', fit['rms_mm'] < 0.005,
              'rms %.6f mm' % fit['rms_mm'])
        before = {b['name'] for b in (call('inventory') or {}).get('bodies', [])}
        made = call('outputs', {'output': 'Construction geometry'})
        if made:
            text = ', '.join(made.get('made', []))
            check('plane output: a construction plane was created',
                  'construction plane' in text, text)
            inv = call('inventory') or {}
            added_bodies = [b['name'] for b in inv.get('bodies', [])
                            if b['name'] not in before]
            check('plane output: NO surface body is created alongside it',
                  not added_bodies, 'it added %s' % added_bodies)
            want = 'Fit_Plane_Box 40x40x20mm'
            check('plane output: named Fit_Plane_<body>', want in inv.get('planes', []),
                  str(inv.get('planes')))
    else:
        check('plane: a plane was fitted', False, str(r.get('error') if r else 'none'))

    print('\n--- mouse events ---')
    m = call('mouse_log') or {}
    print('  events seen this session: %s' % m.get('events'))

    print('\n%d passed, %d failed' % (len(PASS), len(FAIL)))
    for n in FAIL:
        print('  FAILED: %s' % n)
    return 1 if FAIL else 0


if __name__ == '__main__':
    raise SystemExit(main())
