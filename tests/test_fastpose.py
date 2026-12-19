# -*- coding: utf-8 -*-
# Pose rápida del 7090 (G3b, notes/27 sección 7): decodificación, calibración, traza, 1 Hz, pref, API.
import asyncio, json, math, os, struct, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.pop("CA_FRAME_CAPTURE", None)
from conga_core import fastpose as FP
from conga_core import framecap as F
from conga_core import robot as R
from conga_core import map as cmap

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

HDR = (b"sweeper-map/robot/syn_no_cache?targets=1" + b"\x00" * 40)[:73]
def pf(pid=1, x=1.0, y=2.0, phi=0.5, upd=1, mid=0, le=True):
    return HDR + struct.pack(("<" if le else ">") + "IIBfff", mid, pid, upd, x, y, phi)

# ---- 1. decodificación y rechazos ----
d = FP.decode_fast_pose(pf(pid=7, x=-0.19, y=-0.005, phi=0.22))
check(d["pose_id"] == 7 and abs(d["x"] + 0.19) < 1e-6 and d["update"] == 1, d)
check(len(pf()) == 94)
check(FP.decode_fast_pose(HDR[:20] + b"\x00" * 3) is None, "muy corto")
check(FP.decode_fast_pose(pf()[73:]) is None, "21 B sin marcador")
check(FP.decode_fast_pose(pf(x=float("nan"))) is None and FP.decode_fast_pose(pf(y=float("inf"))) is None)
check(FP.decode_fast_pose(pf(x=250.0)) is None and FP.decode_fast_pose(pf(y=-100.0)) is None, "fuera de rango")
check(FP.decode_fast_pose(pf(phi=9.0)) is None and FP.decode_fast_pose(pf(phi=-7.5)) is None)
check(FP.decode_fast_pose(pf(upd=5)) is None, "update raro")
check(FP.decode_fast_pose(pf(le=False, x=1.5)) is None or abs(FP.decode_fast_pose(pf(le=False, x=1.5))["x"] - 1.5) > 1e-3, "BE no se lee como LE")
check(FP.decode_fast_pose(b'{"service":"sweeper-map/robot/syn_no_cache"}' + b" " * 20) is None, "JSON")
check(FP.decode_fast_pose(HDR + b"\x78\x9c" + b"z" * 5000) is None, "mapa zlib (largo)")
check(FP.decode_fast_pose(b"\x00" * 94) is None, "sin marcador")
# un frame de pose que por azar contiene 78 9c sigue siendo pose (es corto)
check(FP.decode_fast_pose(HDR + struct.pack("<IIBfff", 0, 3, 1, 1.0, 1.0, 0.0))["pose_id"] == 3)

# ---- 2. integración ----
class Cfg:
    configured = True
OFFX, OFFY = 10.0, 20.0                     # relación "verdadera" mundo = rápida + offset (inventada)
def make_map(wx, wy, ang=0.0):
    return {"name": "x", "bbox": [100, 200, 300, 300], "rooms": [], "cells_b64": "A",
            "robot": {"x": 1.0, "y": 1.0, "angle": ang}, "robot_world": {"x": wx, "y": wy},
            "world": {"min_x": -20.0, "min_y": -20.0, "res": 0.05}}
cur = {"m": None}
cmap.decode_map = lambda payload: cur["m"]
ZLIB = HDR + b"\x78\x9c" + b"z" * 5000

def mk(state="cleaning", hz=1.0):
    clk = [0.0]
    logs, notes = [], []
    r = R.RealRobot(Cfg(), logger=logs.append)
    r.command = lambda *a, **k: None
    r.state.state = state
    r._clock = lambda: clk[0]
    r.on_pose = lambda: notes.append(clk[0])
    r.fast_pose_hz = hz
    return r, clk, logs, notes

def zlib_at(r, wx, wy, ang=0.0):
    cur["m"] = make_map(wx, wy, ang)
    r._handle_msg(None, ZLIB)

# sin calibrar: se retiene, no hay traza ni push
r, clk, logs, notes = mk()
r._handle_msg(None, pf(pid=1, x=0.0, y=0.0)); clk[0] += 1
r._handle_msg(None, pf(pid=2, x=0.3, y=0.0))
check(r.trail == [] and r.pose is None and not notes and len(r._fast.buf) == 2)
zlib_at(r, OFFX + 0.3, OFFY + 0.0)          # calibra con la última rápida
check(r._fast.off is not None and abs(r._fast.off[0] - OFFX) < 1e-6 and abs(r._fast.off[1] - OFFY) < 1e-6, r._fast.off)
check(r.trail == [[10.0, 20.0], [10.3, 20.0]], r.trail)
check(any("calibrada" in l for l in logs))
# pose en celdas con el mapa: (10 - -20)/0.05 - 100 = 500 ; (20+20)/0.05 - 200 = 600
check(abs(r.pose["x"] - 500.0 - 6.0) < 0.2 and abs(r.pose["y"] - 600.0) < 0.2, r.pose)   # x=10.3
check(r.map["robot"] is r.pose)
# la pose lenta ya no añade puntos ni pisa la pose
n = len(r.trail); pose0 = dict(r.pose)
clk[0] += 2; zlib_at(r, OFFX + 5.0, OFFY + 5.0)     # lenta dice otra cosa: robot en movimiento -> solo residuo
check(len(r.trail) == n and r.pose == pose0, "la lenta no toca traza/pose con rápidas activas")
check(r._fast.residual and r._fast.residual > 4, r._fast.residual)

# ---- recalibrado con el robot quieto ----
r, clk, logs, notes = mk()
r._handle_msg(None, pf(pid=1, x=0.0, y=0.0)); clk[0] += 1
r._handle_msg(None, pf(pid=2, x=1.0, y=0.0)); clk[0] += 1
zlib_at(r, OFFX + 0.0, OFFY + 0.0)          # provisional con desfase de entrega (el robot ya iba en x=1)
check(r._fast.quality == "provisional" and abs(r._fast.off[0] - (OFFX - 1.0)) < 1e-6)
for i in range(3, 7):                       # se queda quieto
    clk[0] += 1; r._handle_msg(None, pf(pid=i, x=2.0, y=0.0))
before = list(r.trail)
clk[0] += 1; zlib_at(r, OFFX + 2.0, OFFY + 0.0)
check(r._fast.quality == "still" and abs(r._fast.off[0] - OFFX) < 1e-6 and r._fast.recals == 1, r._fast.info())
check(all(abs(a[0] - (b[0] + 1.0)) < 0.011 for a, b in zip(r.trail, before)), "la traza se desplaza con el offset")
check(abs(r.trail[-1][0] - (OFFX + 2.0)) < 0.011)
check(any("recalibrada" in l for l in logs))
# con el offset bueno, el residuo de otra lenta cuando está quieto es ~0 y no recalibra más
clk[0] += 1; zlib_at(r, OFFX + 2.0, OFFY + 0.01); check(r._fast.recals == 1 and r._fast.residual < 0.05)

# ---- 3. repetición de los 60 frames reales ----
fx = json.load(open(os.path.join(ROOT, "tests", "fixtures", "fastpose_entrada_60.json")))["frames"]
check(len(fx) == 60 and all(f["len"] == 94 for f in fx))
r, clk, logs, notes = mk()
feed = 0; calibrated_at = None
for f in fx:
    clk[0] = float(f["t"])
    r._handle_msg(None, pf(pid=f["pose_id"], x=f["x"], y=f["y"], phi=f["phi"], upd=f["update"], mid=f["map_id"]))
    if calibrated_at is None and f["t"] >= 10:       # primer mapa zlib a los 10 s, sin retraso
        zlib_at(r, f["x"] + OFFX, f["y"] + OFFY); calibrated_at = f["t"]
tr = r.trail
check(len(tr) > 30, len(tr))
check(math.dist(tr[0], (OFFX - 0.19, OFFY - 0.005)) < 0.05, ("inicio en el dock", tr[0]))
steps = [math.dist(a, b) for a, b in zip(tr, tr[1:])]
check(max(steps) < 1.0 and min(steps) >= 0.04, (max(steps), min(steps)))      # sin saltos, sin puntos casi iguales
length = sum(steps)
check(4.0 < length < 7.0, length)                                              # el camino real mide ~5.7 m
check(math.dist(tr[-1], (OFFX + 1.7152, OFFY + 3.4169)) < 0.05, tr[-1])
check(len(notes) <= 52 and all(b - a >= 1.0 - 1e-9 for a, b in zip(notes, notes[1:])), "1 Hz")

# ---- 4. limitación a 1 Hz y ráfagas ----
r, clk, logs, notes = mk()
r._handle_msg(None, pf(pid=1, x=0.0, y=0.0)); zlib_at(r, OFFX, OFFY); notes.clear(); r._fast_pub_t = 0.0
clk[0] = 100.0
for i in range(2, 16):                      # 14 frames en el mismo segundo
    r._handle_msg(None, pf(pid=i, x=0.1 * i, y=0.0))
check(len(notes) == 1, notes)
check(len(r.trail) >= 14, len(r.trail))     # la traza sí acumula todos (distancia >= 5 cm)
clk[0] += 1.0; r._handle_msg(None, pf(pid=16, x=2.0, y=0.0)); check(len(notes) == 2)
r.fast_pose_hz = 0.5; clk[0] += 1.0; r._handle_msg(None, pf(pid=17, x=2.1, y=0.0)); check(len(notes) == 2, "hz=0.5")
clk[0] += 2.0; r._handle_msg(None, pf(pid=18, x=2.2, y=0.0)); check(len(notes) == 3)

# ---- 5. compacidad de la traza ----
r, clk, logs, notes = mk()
r._handle_msg(None, pf(pid=1, x=0.0, y=0.0)); zlib_at(r, OFFX, OFFY)
for i in range(2, 40):                      # moverse 1 cm por frame: se descartan (< 5 cm)
    clk[0] += 0.1; r._handle_msg(None, pf(pid=i, x=0.01 * (i - 1), y=0.0))
check(len(r.trail) <= 9, len(r.trail))
# tope (TRAIL_STORE_MAX, aquí 1000 para ir rápido): submuestrea y conserva el último
import conga_core.robot as _R
_R.TRAIL_STORE_MAX = 1000
r, clk, logs, notes = mk()
r._handle_msg(None, pf(pid=1, x=0.0, y=0.0)); zlib_at(r, OFFX, OFFY)
for i in range(2, 1500):
    clk[0] += 0.01; r._handle_msg(None, pf(pid=i, x=0.06 * (i - 1) % 90, y=0.06 * ((i - 1) // 1500)))
check(len(r.trail) <= 1000 and r.trail[-1] == list(r._trail_last), len(r.trail))
_R.TRAIL_STORE_MAX = 10000

# ---- 6. payload `live` con ~10x puntos ----
from backend import live_trail as lt
m = make_map(0, 0); m["bbox"] = [100, 200, 300, 300]
big = [[10.0 + 0.001 * (i % 2000), 20.0 + 0.0003 * i] for i in range(3000)]
big += [[10.0 + 0.05 * i, 20.0 + 0.7 * math.sin(i / 7.0)] for i in range(1000)]
pl = lt.build_payload(run=1, state="cleaning", t=0, map_id=1, m=m, trail_m=big, base=set())
js = json.loads(pl)
check(len(js["trail"]) <= lt.TRAIL_MAX and len(pl.encode()) <= lt.LIVE_CAP_BYTES, (len(js["trail"]), len(pl)))
check(js["trail"][0] == lt.trail_to_cells(big[:1], m)[0] and js["trail"][-1] == lt.trail_to_cells(big[-1:], m)[0], "extremos")
check(js["trail_n"] == len(big))

# ---- 7. sin frames rápidos: ruta lenta sin cambios ----
r, clk, logs, notes = mk()
cur["m"] = make_map(OFFX + 1, OFFY + 1); r._handle_msg(None, ZLIB)
check(r.pose is cur["m"]["robot"] and r.trail == [[11.0, 21.0]], (r.pose, r.trail))
clk[0] += 10; cur["m"] = make_map(OFFX + 2, OFFY + 1); r._handle_msg(None, ZLIB)
check(r.trail == [[11.0, 21.0], [12.0, 21.0]] and r.pose is cur["m"]["robot"] and len(notes) == 1, (r.trail, notes))
check(not r._fast.active(clk[0]) and r._fast.info()["calibrated"] is False)
# rápidos obsoletos (> STALE_S) vuelven a la ruta lenta
r, clk, logs, notes = mk()
r._handle_msg(None, pf(pid=1)); zlib_at(r, OFFX + 1, OFFY + 2); check(r._fast.off is not None)
clk[0] += FP.STALE_S + 1; cur["m"] = make_map(30.0, 31.0); r._handle_msg(None, ZLIB)
check(r.trail[-1] == [30.0, 31.0] and r.pose is cur["m"]["robot"], r.trail)

# ---- 8. pref apagada / estados inactivos ----
r, clk, logs, notes = mk(); r.fast_pose = False
for i in range(1, 5): r._handle_msg(None, pf(pid=i, x=i * 0.2))
cur["m"] = make_map(5.0, 5.0); r._handle_msg(None, ZLIB)
check(r._fast.count == 0 and r.trail == [[5.0, 5.0]], r.trail)
r, clk, logs, notes = mk(state="docked")
r._handle_msg(None, pf(pid=1)); check(r._fast.count == 0 and r.pose is None and r._fast.last is None)
# el frame de pose no se confunde con JSON ni genera logs de error
check(not any("[!]" in l for l in logs))
# framecap sigue viendo los frames aunque se consuman
r, clk, logs, notes = mk(); r.framecap.enabled = True
r._handle_msg(None, pf(pid=1)); r._handle_msg(None, pf(pid=2))
check(r.framecap.count["binary"] == 2 and r._fast.count == 2, (r.framecap.count, r._fast.count))
# nuevo run (pose_id retrocede): se recalibra
r, clk, logs, notes = mk()
r._handle_msg(None, pf(pid=50, x=0.0)); zlib_at(r, OFFX, OFFY); check(r._fast.off is not None)
clk[0] += 1; r._handle_msg(None, pf(pid=1, x=0.0)); check(r._fast.off is None and r._fast.count == 1)

# ---- 9. API: pref + sanear el debug ----
from backend import app as A
saved = []; A._save_prefs = lambda: saved.append(1)
check(A._ui_prefs["fast_pose"] is True)
A.robot = r
out = asyncio.run(A.set_fast_pose({"value": False}))
check(out == {"ok": True, "fast_pose": False} and r.fast_pose is False and A._ui_prefs["fast_pose"] is False and saved and r._fast.off is None)
check(asyncio.run(A.set_fast_pose({"value": True}))["fast_pose"] is True and r.fast_pose is True)
class NoFast: pass
A.robot = NoFast(); check(asyncio.run(A.set_fast_pose({"value": True}))["ok"] is False)
# /api/debug/frames con bytes al azar: la lectura big-endian da NaN/inf y no debe romper el JSON
r2, *_ = mk(); r2.framecap.enabled = True
A.robot = r2
bad = HDR + struct.pack(">IIBfff", 0, 1, 0, 1.0, 2.0, 3.0)            # BE sano ...
nan_be = HDR + bytes([0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0xff, 0x7f, 0, 0, 0x80, 0x7f, 0, 0, 0x80, 0xff])   # ... y LE con NaN
for b in (bad, nan_be, HDR + b"\xff" * 21, HDR + b"\x7f\xc0\x00\x00" * 5 + b"\x00"):
    r2.framecap.observe(b)
g = asyncio.run(A.debug_frames())
js = json.dumps(g, allow_nan=False)                                    # lanzaría ValueError con NaN/inf
check("fast_pose" in g and g["fast_pose"]["enabled"] is True and g["binary"]["count"] == 4)
check(any(f.get("be", {}).get("x") is None for f in g["frames"]) or any(f.get("le", {}).get("x") is None for f in g["frames"]), "NaN -> null")
check(F._fmt(float("nan")) is None and F._fmt(float("-inf")) is None and F._fmt(1.23456) == 1.2346)
print("OK", ok)
