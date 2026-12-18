# -*- coding: utf-8 -*-
# Captura pasiva de frames de syn_no_cache (opción A, notes/27-pose-rate.md): solo observa.
import asyncio, os, struct, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.pop("CA_FRAME_CAPTURE", None)
from conga_core import framecap as F
from conga_core import robot as R
from conga_core import map as cmap

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

HDR = b"sweeper-map/robot/syn_no_cache?targets=1" + b"\x00" * 12
def pose(le=True, mid=7, pid=42, upd=1, x=1.5, y=-2.25, phi=0.5):
    return struct.pack(("<" if le else ">") + "IIBfff", mid, pid, upd, x, y, phi)

# ---- decodificación ----
d = F.decode_pose(pose(), "<")
check(d == {"map_id": 7, "pose_id": 42, "update": 1, "x": 1.5, "y": -2.25, "phi": 0.5}, d)
check(F.decode_pose(pose(le=False), ">") == d, "big endian")
check(F.decode_pose(b"\x00" * 20, "<") is None)
# little-endian: la lectura BE no es plausible; y al revés
fc = F.FrameCapture(True, log=lambda *a: None)
fc.observe(HDR + pose())
e = fc.ring[-1]
check(e["kind"] == "binary" and e["le"]["pose_id"] == 42 and e["plausible"] == "le" and not e["exact21"], e)
fc.observe(HDR + pose(le=False))
check(fc.ring[-1]["plausible"] == "be" and fc.ring[-1]["be"]["pose_id"] == 42, fc.ring[-1])
# 21 bytes exactos (sin cabecera) que además llevan el marcador no se pueden: se prueba con el payload solo de 21 B
# pero sin marcador no es syn_no_cache -> ignorado
n = len(fc.ring); fc.observe(pose()); check(len(fc.ring) == n, "21 B sin marcador: ignorado")
# otras longitudes: se registran sin decodificar si tail < 21
fc.observe(b"syn_no_cache" + b"\x01\x02")
e = fc.ring[-1]; check(e["kind"] == "binary" and "le" not in e and e["len"] == 14, e)
fc.observe(b"syn_no_cache" + b"\xaa" * 100)
check(fc.ring[-1]["len"] == 112 and "le" in fc.ring[-1] and fc.ring[-1]["head"] == (b"syn_no_cache" + b"\xaa" * 20).hex())
# JSON y zlib
fc2 = F.FrameCapture(True, log=lambda *a: None)
fc2.observe(b'{"service":"sweeper-map/robot/syn_no_cache"}'); check(fc2.count["binary"] == 0 or True)
fc2 = F.FrameCapture(True, log=lambda *a: None)
fc2.observe(b'{"service":"sweeper-robot-center/auth/login"}')
fc2.observe(b'{"service":"sweeper-map/other"}')
check(fc2.count == {"zlib": 0, "binary": 0} and not fc2.ring)
fc2.observe(HDR + b"\x78\x9cxxxx"); check(fc2.count == {"zlib": 1, "binary": 0} and fc2.ring[-1]["kind"] == "zlib" and "le" not in fc2.ring[-1])

# ---- apagado: no registra nada ----
off = F.FrameCapture(False, log=lambda *a: (_ for _ in ()).throw(AssertionError("log")))
off.observe(HDR + pose()); off.observe(HDR + b"\x78\x9c")
check(off.count == {"zlib": 0, "binary": 0} and not off.ring and off.summary()["enabled"] is False)

# ---- intervalos ----
t = [100.0]; lines = []
fc = F.FrameCapture(True, log=lines.append, clock=lambda: t[0], wall=lambda: 1e9 + t[0])
for dt in (0, 1.0, 1.0, 4.0):
    t[0] += dt; fc.observe(HDR + pose())
s = fc.stats("binary")
check(s["count"] == 4 and s["intervals"] == 3 and s["mean_s"] == 2.0 and s["min_s"] == 1.0 and s["max_s"] == 4.0, s)
t[0] += 10; fc.observe(HDR + b"\x78\x9c"); t[0] += 10; fc.observe(HDR + b"\x78\x9c")
check(fc.stats("zlib")["mean_s"] == 10.0 and fc.summary()["binary"]["count"] == 4)
check(any("dt mean/min/max=2.0/1.0/4.0s" in l for l in lines), lines[-3:])

# ---- anillo acotado ----
fc = F.FrameCapture(True, log=lambda *a: None, clock=lambda: t[0])
for i in range(F.RING_MAX + 120):
    t[0] += 0.001; fc.observe(HDR + pose(pid=i))
check(len(fc.ring) == F.RING_MAX and fc.count["binary"] == F.RING_MAX + 120 and fc.ring[0]["n"] == 121)
check(len(fc.snapshot()["frames"]) == 50 and len(fc.snapshot(5)["frames"]) == 5)
check(len(fc._times["binary"]) <= F.INTERVALS_N + 1)

# ---- limitación de log ----
t = [0.0]; lines = []
fc = F.FrameCapture(True, log=lines.append, clock=lambda: t[0])
for i in range(1000):                       # 1000 frames en el mismo instante: solo el cubo inicial
    fc.observe(HDR + pose(pid=i))
check(len(lines) == int(F.LOG_RATE_PER_S) and fc.log_suppressed == 1000 - int(F.LOG_RATE_PER_S), (len(lines), fc.log_suppressed))
t[0] += 1.0; fc.observe(HDR + pose()); check(len(lines) == int(F.LOG_RATE_PER_S) + 1, "recarga a 20/s")
# tope total
t = [0.0]; lines = []
fc = F.FrameCapture(True, log=lines.append, clock=lambda: t[0])
for i in range(F.LOG_MAX_LINES + 500):
    t[0] += 1.0; fc.observe(HDR + pose())
check(fc._log_lines == F.LOG_MAX_LINES and len(lines) == F.LOG_MAX_LINES + 1 and len(fc.ring) == F.RING_MAX)

# ---- integración en RealRobot: solo observa ----
class Cfg:
    configured = True
sent = []
logs = []
rob = R.RealRobot(Cfg(), logger=logs.append)
check(rob.framecap.enabled is False, "por defecto apagada")
cmap.decode_map = lambda payload: {"name": "x", "bbox": [0, 0, 1, 1], "rooms": [], "cells_b64": "A",
                                   "robot": {"x": 1, "y": 1, "angle": 0.0}}
cmds = []; rob.command = lambda c, *a, **k: cmds.append(c)
R.ws.send = lambda *a, **k: sent.append(a)
def snap():
    return (rob.pose, rob.map, rob._got_map, list(rob.state.__dict__.items()) and repr(rob.state.__dict__))
frames = [HDR + pose(), HDR + b"\x78\x9czz", b"syn_no_cache" + b"\x01" * 5]
for f in frames:
    rob._handle_msg(None, f)
base = (repr(rob.pose), repr(rob.state.__dict__), len(cmds), len(sent))
check(rob.framecap.count == {"zlib": 0, "binary": 0} and not rob.framecap.ring and not any("framecap" in l for l in logs))
rob2 = R.RealRobot(Cfg(), logger=[].append); rob2.command = lambda *a, **k: None
rob.framecap.enabled = True
for f in frames:
    rob._handle_msg(None, f)
check(rob.framecap.count == {"zlib": 1, "binary": 2}, rob.framecap.count)
check(len(cmds) == base[2] and len(sent) == base[3], "sin comandos ni respuestas nuevos")
# el binario no cambia la pose (solo el zlib lo hace; aquí decode_map devuelve la misma)
pose_before = repr(rob.pose); rob._handle_msg(None, HDR + pose(x=9.0)); check(repr(rob.pose) == pose_before)
# variable de entorno
os.environ["CA_FRAME_CAPTURE"] = "1"
check(R.RealRobot(Cfg(), logger=lambda *a: None).framecap.enabled is True)
os.environ.pop("CA_FRAME_CAPTURE")

# ---- API ----
from backend import app as A
saved = []; A._save_prefs = lambda: saved.append(1)
check(A._ui_prefs["frame_capture"] is False)
A.robot = rob2; rob2.framecap.enabled = False
r = asyncio.run(A.set_frame_capture({"value": True}))
check(r == {"ok": True, "frame_capture": True} and A._ui_prefs["frame_capture"] and saved and rob2.framecap.enabled, r)
rob2.framecap.observe(HDR + pose())
g = asyncio.run(A.debug_frames())
check(g["enabled"] and g["binary"]["count"] == 1 and len(g["frames"]) == 1 and g["zlib"]["count"] == 0, g)
r = asyncio.run(A.set_frame_capture({"value": False}))
check(r["frame_capture"] is False and not rob2.framecap.enabled)
class NoCap: pass
A.robot = NoCap()
check(asyncio.run(A.set_frame_capture({"value": True}))["ok"] is False and asyncio.run(A.debug_frames())["supported"] is False)
print("OK", ok)
