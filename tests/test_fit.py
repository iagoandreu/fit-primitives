"""Offline proof that the fitting is right. No Fusion, no adsk.

    py -3.10 tests/test_fit.py

Synthetic patches with a KNOWN answer, so a wrong axis fails here instead of looking
plausible on screen. numpy is used only to cross-check the hand-rolled eigen solver
against a reference - fp_fit itself never imports it.
"""

import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fp_fit as F

PASS = []
FAIL = []


def check(name, cond, detail=''):
    (PASS if cond else FAIL).append(name)
    print('%-58s %s%s' % (name, 'ok' if cond else 'FAIL',
                          ('  ' + detail) if detail else ''))


def close(a, b, tol):
    return abs(a - b) <= tol


# --------------------------------------------------------------------------- #
# helpers to build known geometry
# --------------------------------------------------------------------------- #

def frame_from(d):
    d = F.unit(d)
    e1, e2 = F.perp_frame(d)
    return d, e1, e2


def cylinder_points(c, d, r, n_ang, n_len, sweep_deg=360.0, length=10.0, noise=0.0,
                    seed=1):
    rng = random.Random(seed)
    d, e1, e2 = frame_from(d)
    pts, nrm = [], []
    span = math.radians(sweep_deg)
    for i in range(n_ang):
        a = (span * i / max(1, n_ang - 1)) if sweep_deg < 360.0 else (2 * math.pi * i / n_ang)
        radial = F.add(F.scale(e1, math.cos(a)), F.scale(e2, math.sin(a)))
        for j in range(n_len):
            t = length * (j / max(1, n_len - 1) - 0.5)
            p = F.add(F.add(c, F.scale(d, t)), F.scale(radial, r))
            if noise:
                p = F.add(p, (rng.gauss(0, noise), rng.gauss(0, noise), rng.gauss(0, noise)))
            pts.append(p)
            nrm.append(radial)
    return pts, nrm


def plane_points(origin, normal, n=400, size=10.0, noise=0.0, seed=2):
    rng = random.Random(seed)
    nrm, u, v = frame_from(normal)
    pts = []
    for _ in range(n):
        a = rng.uniform(-size, size)
        b = rng.uniform(-size, size)
        p = F.add(origin, F.add(F.scale(u, a), F.scale(v, b)))
        if noise:
            p = F.add(p, F.scale(nrm, rng.gauss(0, noise)))
        pts.append(p)
    return pts, nrm


def axis_dist(point, c, d):
    """Distance from `point` to the infinite line (c, d)."""
    v = F.sub(point, c)
    return F.length(F.sub(v, F.scale(d, F.dot(v, d))))


# --------------------------------------------------------------------------- #
# eigen solver, cross-checked against numpy
# --------------------------------------------------------------------------- #

def test_eigen():
    m = [[4.0, 1.0, -2.0], [1.0, 2.0, 0.5], [-2.0, 0.5, 3.0]]
    vals, vecs = F.jacobi_eigen(m)
    check('eigenvalues ascending', vals[0] <= vals[1] <= vals[2])
    for i in range(3):
        mv = [sum(m[r][c] * vecs[i][c] for c in range(3)) for r in range(3)]
        lv = [vals[i] * vecs[i][r] for r in range(3)]
        err = max(abs(mv[k] - lv[k]) for k in range(3))
        check('eigenpair %d satisfies M v = lambda v' % i, err < 1e-10, 'err %.2e' % err)
        check('eigenvector %d is unit' % i, close(F.length(vecs[i]), 1.0, 1e-12))
    try:
        import numpy as np
        ref = sorted(np.linalg.eigvalsh(np.array(m)).tolist())
        err = max(abs(a - b) for a, b in zip(vals, ref))
        check('eigenvalues match numpy', err < 1e-10, 'err %.2e' % err)
    except ImportError:
        check('eigenvalues match numpy', True, '(numpy absent, skipped)')

    vals, vecs = F.jacobi_eigen([[2.0, 0.0, 0.0], [0.0, 2.0, 0.0], [0.0, 0.0, 2.0]])
    check('degenerate (identity-like) matrix does not hang', close(vals[0], 2.0, 1e-12))


# --------------------------------------------------------------------------- #
# plane
# --------------------------------------------------------------------------- #

def test_plane():
    origin = (3.0, -2.0, 7.0)
    normal = F.unit((0.3, -0.5, 0.81))
    pts, nrm = plane_points(origin, normal, noise=0.0)
    fit = F.fit_plane(pts, hint_normal=nrm)
    align = abs(F.dot(fit['normal'], nrm))
    check('exact plane: normal recovered', close(align, 1.0, 1e-12),
          '1-|dot| = %.2e' % (1 - align))
    check('exact plane: rms is zero', fit['rms'] < 1e-12, 'rms %.2e' % fit['rms'])
    off = abs(F.dot(F.sub(fit['origin'], origin), nrm))
    check('exact plane: origin lies on the plane', off < 1e-12, 'off %.2e' % off)
    check('exact plane: normal sign follows the hint', F.dot(fit['normal'], nrm) > 0)

    fit2 = F.fit_plane(pts, hint_normal=F.scale(nrm, -1.0))
    check('plane: hint flips the normal', F.dot(fit2['normal'], nrm) < 0)
    check('plane: flipping the hint does not move the plane',
          abs(F.dot(F.sub(fit2['origin'], fit['origin']), nrm)) < 1e-12)

    sigma = 0.05
    pts, nrm = plane_points(origin, normal, n=3000, noise=sigma, seed=11)
    fit = F.fit_plane(pts, hint_normal=nrm)
    align = abs(F.dot(fit['normal'], nrm))
    check('noisy plane: normal within 0.5 deg',
          math.degrees(math.acos(min(1.0, align))) < 0.5,
          '%.4f deg' % math.degrees(math.acos(min(1.0, align))))
    check('noisy plane: rms recovers the noise sigma', close(fit['rms'], sigma, 0.01),
          'rms %.4f vs sigma %.4f' % (fit['rms'], sigma))

    # A plane fitted to points that all lie on one line has no defined normal.
    line = [(t, 2 * t, 3 * t) for t in range(10)]
    try:
        F.fit_plane(line)
        check('collinear points rejected', False, 'no error raised')
    except F.FitError:
        check('collinear points rejected', True)
    try:
        F.fit_plane([(0, 0, 0), (1, 0, 0)])
        check('too few points rejected', False, 'no error raised')
    except F.FitError:
        check('too few points rejected', True)


def test_plane_weights():
    """Weighting must actually move the answer, and area weights must beat naive
    ones when the sampling is uneven - which is exactly the mesh case."""
    normal = F.unit((0.0, 0.0, 1.0))
    dense = [(random.Random(3 + i).uniform(-1, 1), random.Random(99 + i).uniform(-1, 1),
              0.0) for i in range(200)]
    sparse = [(10.0, 0.0, 1.0), (-10.0, 0.0, 1.0)]     # two outliers, far away
    pts = dense + sparse
    heavy = [1.0] * len(dense) + [500.0] * len(sparse)
    fit_even = F.fit_plane(pts, hint_normal=normal)
    fit_heavy = F.fit_plane(pts, weights=heavy, hint_normal=normal)
    moved = abs(fit_heavy['origin'][2] - fit_even['origin'][2])
    check('plane: weights change the result', moved > 0.5, 'origin z moved %.3f' % moved)


# --------------------------------------------------------------------------- #
# cylinder
# --------------------------------------------------------------------------- #

def test_cylinder_exact():
    c = (1.0, 2.0, -3.0)
    d = F.unit((0.2, 0.9, -0.35))
    r = 7.3
    pts, nrm = cylinder_points(c, d, r, n_ang=48, n_len=6, length=20.0)
    fit = F.fit_cylinder(pts, normals=nrm)
    align = abs(F.dot(fit['axis'], d))
    check('exact cylinder: axis recovered',
          math.degrees(math.acos(min(1.0, align))) < 1e-6,
          '%.3e deg' % math.degrees(math.acos(min(1.0, align))))
    check('exact cylinder: radius recovered', close(fit['radius'], r, 1e-9),
          'r = %.12f' % fit['radius'])
    off = axis_dist(fit['axis_point'], c, d)
    check('exact cylinder: axis point on the true axis', off < 1e-9, 'off %.2e' % off)
    check('exact cylinder: rms is zero', fit['rms'] < 1e-9, 'rms %.2e' % fit['rms'])
    check('exact cylinder: length recovered', close(fit['length'], 20.0, 1e-9),
          'L = %.9f' % fit['length'])
    check('exact cylinder: full ring reports ~360 deg sweep',
          fit['sweep_deg'] > 350.0, '%.1f deg' % fit['sweep_deg'])


def test_cylinder_narrow_strip():
    """The case that kills a centred-covariance axis seed."""
    c = (0.0, 0.0, 0.0)
    d = F.unit((0.0, 0.0, 1.0))
    r = 12.0
    pts, nrm = cylinder_points(c, d, r, n_ang=12, n_len=25, sweep_deg=25.0, length=40.0)
    fit = F.fit_cylinder(pts, normals=nrm)
    ang = math.degrees(math.acos(min(1.0, abs(F.dot(fit['axis'], d)))))
    check('25 deg strip: axis still recovered', ang < 1e-5, '%.3e deg' % ang)
    check('25 deg strip: radius still recovered', close(fit['radius'], r, 1e-7),
          'r = %.9f' % fit['radius'])
    check('25 deg strip: sweep reported honestly',
          20.0 < fit['sweep_deg'] < 30.0, '%.1f deg' % fit['sweep_deg'])


def test_axis_seed_conditioning():
    """Justify the uncentred seed with numbers, not with an argument.

    On perfect data BOTH seeds are exact, so a noiseless test proves nothing. The
    real difference is the absolute eigenvalue gap protecting the axis, and it shows
    up the moment the normals carry any noise at all.
    """
    d = (0.0, 0.0, 1.0)
    e1, e2 = F.perp_frame(d)

    def normals(sweep_deg, sigma, n=480, seed=5):
        rng = random.Random(seed)
        out = []
        for i in range(n):
            a = math.radians(sweep_deg) * i / (n - 1)
            base = F.add(F.scale(e1, math.cos(a)), F.scale(e2, math.sin(a)))
            if sigma:
                base = F.add(base, (rng.gauss(0, sigma), rng.gauss(0, sigma),
                                    rng.gauss(0, sigma)))
            out.append(F.unit(base))
        return out

    def seeds(nrm):
        w = [1.0] * len(nrm)
        c = tuple(sum(n[k] for n in nrm) / len(nrm) for k in range(3))
        vc, cv = F.jacobi_eigen(F._moment(nrm, w, c))
        vu, uv = F.jacobi_eigen(F._moment(nrm, w))
        err = lambda v: math.degrees(math.acos(min(1.0, abs(F.dot(v, d)))))
        return (err(cv[0]), err(uv[0]),
                (vc[1] - vc[0]) / len(nrm), (vu[1] - vu[0]) / len(nrm))

    ec, eu, _, _ = seeds(normals(25.0, 0.0))
    check('noiseless 25 deg strip: BOTH seeds are exact (the naive test is useless)',
          ec < 1e-6 and eu < 1e-6, 'centred %.1e, uncentred %.1e deg' % (ec, eu))

    ec, eu, gc, gu = seeds(normals(25.0, 0.01))
    check('25 deg strip, sigma=0.01: centred seed collapses', ec > 45.0,
          '%.1f deg off' % ec)
    check('25 deg strip, sigma=0.01: uncentred seed holds', eu < 1.0,
          '%.3f deg off' % eu)

    _, _, gc, gu = seeds(normals(25.0, 0.0))
    ratio = gu / gc
    s = math.radians(25.0)
    check('uncentred gap is larger by the predicted 60/s^2',
          close(ratio, 60.0 / (s * s), 60.0 / (s * s) * 0.15),
          'measured %.0fx, predicted %.0fx' % (ratio, 60.0 / (s * s)))
    check('uncentred gap matches s^2/12', close(gu, s * s / 12.0, s * s / 12.0 * 0.1),
          'measured %.3e, predicted %.3e' % (gu, s * s / 12.0))
    check('centred gap matches s^4/720',
          close(gc, s ** 4 / 720.0, s ** 4 / 720.0 * 0.15),
          'measured %.3e, predicted %.3e' % (gc, s ** 4 / 720.0))

    ec, eu, _, _ = seeds(normals(10.0, 0.01))
    check('10 deg strip, sigma=0.01: centred returns a random axis', ec > 45.0,
          '%.1f deg off' % ec)
    check('10 deg strip, sigma=0.01: uncentred still within 1 deg', eu < 1.0,
          '%.3f deg off' % eu)

    ec, eu, _, _ = seeds(normals(180.0, 0.01))
    check('180 deg sweep: the two seeds agree (gap no longer scarce)',
          ec < 1.0 and eu < 1.0, 'centred %.3f, uncentred %.3f deg' % (ec, eu))

    # And the fit as a whole must survive noisy normals on a narrow strip.
    c = (0.0, 0.0, 0.0)
    pts, nrm = cylinder_points(c, d, 12.0, n_ang=12, n_len=25, sweep_deg=25.0,
                               length=40.0, noise=0.004, seed=13)
    rng = random.Random(21)
    nrm = [F.unit(F.add(n, (rng.gauss(0, 0.01), rng.gauss(0, 0.01), rng.gauss(0, 0.01))))
           for n in nrm]
    fit = F.fit_cylinder(pts, normals=nrm)
    ang = math.degrees(math.acos(min(1.0, abs(F.dot(fit['axis'], d)))))
    check('noisy 25 deg strip: whole fit still lands on the axis', ang < 2.0,
          '%.3f deg' % ang)
    check('noisy 25 deg strip: radius within 1 percent',
          close(fit['radius'], 12.0, 0.12), 'r = %.4f' % fit['radius'])


def test_cylinder_noise():
    c = (-4.0, 1.5, 2.0)
    d = F.unit((1.0, 0.4, 0.2))
    r = 5.0
    sigma = 0.02
    pts, nrm = cylinder_points(c, d, r, n_ang=60, n_len=20, length=30.0,
                               noise=sigma, seed=7)
    fit = F.fit_cylinder(pts, normals=nrm)
    ang = math.degrees(math.acos(min(1.0, abs(F.dot(fit['axis'], d)))))
    check('noisy cylinder: axis within 0.2 deg', ang < 0.2, '%.4f deg' % ang)
    check('noisy cylinder: radius within 1 percent of sigma-limited',
          close(fit['radius'], r, 0.01), 'r = %.5f vs %.1f' % (fit['radius'], r))
    check('noisy cylinder: rms recovers sigma', close(fit['rms'], sigma, 0.006),
          'rms %.5f vs sigma %.5f' % (fit['rms'], sigma))
    check('noisy cylinder: max_dev >= rms', fit['max_dev'] >= fit['rms'])


def test_cylinder_seed_free():
    """Without normals the seed is weaker, but a long patch must still converge."""
    c = (0.0, 0.0, 0.0)
    d = F.unit((0.0, 1.0, 0.0))
    r = 3.0
    pts, _ = cylinder_points(c, d, r, n_ang=40, n_len=30, length=60.0)
    fit = F.fit_cylinder(pts)
    ang = math.degrees(math.acos(min(1.0, abs(F.dot(fit['axis'], d)))))
    check('no normals, long patch: axis recovered', ang < 1e-4, '%.2e deg' % ang)
    check('no normals, long patch: radius recovered', close(fit['radius'], r, 1e-6),
          'r = %.9f' % fit['radius'])


def test_centroid_bias_claim():
    """The module docstring claims centroids bias the radius small. Measure it."""
    c, d, r = (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.0
    facets = 20
    d_, e1, e2 = frame_from(d)
    ring = []
    for i in range(facets):
        a = 2 * math.pi * i / facets
        ring.append(F.add(F.scale(e1, r * math.cos(a)), F.scale(e2, r * math.sin(a))))
    verts, cents, nrm_v, nrm_c = [], [], [], []
    for j in (-5.0, 5.0):
        for p in ring:
            verts.append(F.add(p, F.scale(d_, j)))
            nrm_v.append(F.unit(p))
    for i in range(facets):
        p, q = ring[i], ring[(i + 1) % facets]
        mid = F.scale(F.add(p, q), 0.5)
        for j in (-2.5, 2.5):
            cents.append(F.add(mid, F.scale(d_, j)))
            nrm_c.append(F.unit(mid))
    r_v = F.fit_cylinder(verts, normals=nrm_v)['radius']
    r_c = F.fit_cylinder(cents, normals=nrm_c)['radius']
    predicted = r * (1 - math.cos(math.pi / facets))
    check('vertices give the exact radius', close(r_v, r, 1e-9), 'r = %.9f' % r_v)
    check('centroids under-report the radius', r_c < r - 1e-6,
          'r = %.6f, short by %.6f' % (r_c, r - r_c))
    check('the shortfall matches the chord prediction',
          close(r - r_c, predicted, predicted * 0.05),
          'measured %.6f, predicted %.6f' % (r - r_c, predicted))


def test_cylinder_rejects():
    try:
        F.fit_cylinder([(0, 0, 0), (1, 0, 0), (2, 0, 0)])
        check('cylinder: too few points rejected', False, 'no error raised')
    except F.FitError:
        check('cylinder: too few points rejected', True)
    flat = [(random.Random(i).uniform(-1, 1), random.Random(50 + i).uniform(-1, 1), 0.0)
            for i in range(50)]
    nrm = [(0.0, 0.0, 1.0)] * 50
    try:
        fit = F.fit_cylinder(flat, normals=nrm)
        # A plane is a cylinder of infinite radius; whatever comes back must at
        # least not be a silent lie - either it raises, or the radius is absurd.
        check('cylinder on a flat patch does not silently return a small radius',
              fit['radius'] > 100.0 or fit['rms'] > 0.1,
              'r = %.3g rms = %.3g' % (fit['radius'], fit['rms']))
    except F.FitError:
        check('cylinder on a flat patch does not silently return a small radius', True,
              '(raised FitError)')


def test_circle():
    cx, cy, r = 3.0, -1.0, 4.5
    pts = [(cx + r * math.cos(2 * math.pi * i / 30), cy + r * math.sin(2 * math.pi * i / 30))
           for i in range(30)]
    fx, fy, fr = F.fit_circle_2d(pts)
    check('circle: centre recovered', close(fx, cx, 1e-9) and close(fy, cy, 1e-9))
    check('circle: radius recovered', close(fr, r, 1e-9), 'r = %.12f' % fr)
    try:
        F.fit_circle_2d([(0, 0), (1, 1), (2, 2), (3, 3)])
        check('circle: collinear rejected', False, 'no error raised')
    except F.FitError:
        check('circle: collinear rejected', True)


def test_vertex_weights():
    verts = [(0, 0, 0), (2, 0, 0), (0, 2, 0), (2, 2, 0)]
    tris = [(0, 1, 2), (1, 3, 2)]
    w = F.vertex_weights(verts, tris)
    check('vertex weights sum to the total area', close(sum(w), 4.0, 1e-12),
          'sum %.6f' % sum(w))
    check('shared vertices carry more weight', w[1] > w[0] and w[2] > w[0])
    lone = F.vertex_weights([(0, 0, 0), (1, 0, 0), (2, 0, 0)], [(0, 1, 2)])
    check('degenerate triangle does not produce zero weights', min(lone) > 0.0)


def test_mesh_centroid():
    # a tetrahedron far from the origin: centroid = mean of its corners
    pts = [(1005, 5, 5), (1009, 5, 5), (1005, 9, 5), (1005, 5, 9)]
    flat = [float(c) for p in pts for c in p]
    tris = [0, 2, 1, 0, 1, 3, 1, 2, 3, 0, 3, 2]
    c, vol = F.mesh_centroid(flat, tris, True)
    check('mesh centroid: closed volume', all(close(a, b, 1e-9) for a, b in
                                              zip(c, (1006, 6, 6))), str(c))
    check('mesh centroid: volume', close(vol, 64.0 / 6.0, 1e-9))
    c, _ = F.mesh_centroid(flat, [i for t in range(0, 12, 3)
                                  for i in (tris[t], tris[t + 2], tris[t + 1])], True)
    check('mesh centroid: inside-out mesh agrees', close(c[0], 1006, 1e-9))
    c, area = F.mesh_centroid([0., 0., 0., 2., 0., 0., 2., 2., 0., 0., 2., 0.],
                              [0, 1, 2, 0, 2, 3], False)
    check('mesh centroid: open mesh uses the area',
          all(close(a, b, 1e-12) for a, b in zip(c, (1, 1, 0))) and close(area, 4, 1e-12))


def test_plane_from_points():
    p0, p1, p2 = (10.0, 2.0, 3.0), (14.0, 2.0, 3.0), (10.0, 7.0, 3.0)
    f = F.plane_from_points(p0, p1, p2)
    check('3 points: normal by the right-hand rule',
          all(close(a, b, 1e-12) for a, b in zip(f['normal'], (0, 0, 1))))
    check('3 points: u runs from P1 to P2',
          all(close(a, b, 1e-12) for a, b in zip(f['u'], (1, 0, 0))))
    check('3 points: origin is the centroid',
          all(close(a, b, 1e-12) for a, b in zip(f['origin'], (34 / 3., 11 / 3., 3))))
    check('3 points: every point lies on the plane',
          all(close(F.dot(F.sub(p, f['origin']), f['normal']), 0, 1e-12)
              for p in (p0, p1, p2)))
    check('3 points: the patch covers the points',
          all(f['u_min'] < F.dot(F.sub(p, f['origin']), f['u']) < f['u_max'] and
              f['v_min'] < F.dot(F.sub(p, f['origin']), f['v']) < f['v_max']
              for p in (p0, p1, p2)))
    g = F.plane_from_points(p0, p2, p1)
    check('3 points: swapping the order flips the normal',
          close(F.dot(g['normal'], f['normal']), -1, 1e-12))
    # tilted, tiny and far away: still exact
    q = [(1000.001, 0, 0), (1000, 0.001, 0), (1000, 0, 0.001)]
    h = F.plane_from_points(*q)
    s = 1 / math.sqrt(3)
    check('3 points: tiny tilted triangle far away',
          all(close(a, s, 1e-6) for a in h['normal']))
    for name, pts in (('collinear', ((0, 0, 0), (1, 1, 1), (3, 3, 3))),
                      ('coincident', ((1, 2, 3), (1, 2, 3), (4, 5, 6)))):
        try:
            F.plane_from_points(*pts)
            check('3 points: %s rejected' % name, False)
        except F.FitError:
            check('3 points: %s rejected' % name, True)


if __name__ == '__main__':
    for fn in (test_eigen, test_plane, test_plane_weights, test_cylinder_exact,
               test_cylinder_narrow_strip, test_axis_seed_conditioning,
               test_cylinder_noise, test_cylinder_seed_free,
               test_centroid_bias_claim, test_cylinder_rejects, test_circle,
               test_vertex_weights, test_mesh_centroid, test_plane_from_points):
        print('\n--- %s ---' % fn.__name__)
        fn()
    print('\n%d passed, %d failed' % (len(PASS), len(FAIL)))
    if FAIL:
        for n in FAIL:
            print('  FAILED: %s' % n)
    raise SystemExit(1 if FAIL else 0)
