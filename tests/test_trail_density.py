# -*- coding: utf-8 -*-
# Traza: al submuestrear (> TRAIL_STORE_MAX) la densidad sigue pareja de principio a fin,
# y la web recibe <= UI_TRAIL_MAX puntos submuestreados de forma uniforme.
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import conga_core.robot as R
from backend.live_trail import thin

R.TRAIL_STORE_MAX = 1000                     # más pequeño para que la prueba sea rápida
r = R.RealRobot.__new__(R.RealRobot)
r.trail = []; r._trail_last = None; r._trail_k = 1; r._fast_n0 = 0; r.fast_trail_step = 0.05
class F:
    def to_world(self, d): return d
r._fast = F(); r._fast_set_pose = lambda *a: None
for i in range(5000):                        # 250 m en línea recta, un punto cada 5 cm
    r._fast_apply((i * 0.05, 0.0, 0.0))
xs = [p[0] for p in r.trail]
gaps = [b - a for a, b in zip(xs, xs[1:])]
q = len(gaps) // 4
first, last = sum(gaps[:q]) / q, sum(gaps[-q:]) / q
assert len(r.trail) <= 1000 and r._trail_k > 1, (len(r.trail), r._trail_k)
assert 0.67 < first / last < 1.5, (first, last)     # antes: ~8x más espaciado al principio
assert r.trail[-1][0] == xs[-1]
ui = thin(r.trail, 300)
assert len(ui) == 300 and ui[0] == r.trail[0] and ui[-1] == r.trail[-1]
print("OK 4")
