# -*- coding: utf-8 -*-
# SpotStore (puntuacion, caida, descarte, persistencia) + detect_dwell (replay de la fixture real).
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
from backend.spots import SpotStore, PARAMS
from backend.spot_events import detect_dwell

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

D = 86400.0
T0 = 1_800_000_000.0
tmp = tempfile.mkdtemp()
def newstore(name="spots.json", **kw):
    return SpotStore(os.path.join(tmp, name), **kw)

def passing(x, y):                       # traza que pasa por el punto
    return [(0, x - 1, y), (1, x - 0.2, y), (2, x, y), (3, x + 1, y)]
FAR = [(0, 20, 20), (1, 21, 20)]
def wire(x, y): return {"type": 1003, "x": x, "y": y}

# ---- cable movido: sube, se propone, y se desvanece tras pasadas limpias ----
s = newstore()
check(s.add_run(1, "r1", {"objects": [wire(4.44, 5.14)], "trail": FAR}, now=T0) != [])
sp = s.spots_for_map(1)[0]
check(sp["status"] == "candidate" and abs(sp["score"] - 1.0) < 1e-6)
s.add_run(1, "r2", {"objects": [wire(4.5, 5.1)], "trail": FAR}, now=T0 + D)
sp = s.spots_for_map(1)[0]
check(len(s.spots_for_map(1)) == 1, "los dos cables se fusionan (<0.3 m)")
check(sp["status"] == "proposed" and 1.9 <= sp["score"] < 2.0, sp)   # 0.5^(1/14)+1 ~ 1.95 >= 1.8: ya se propone
s.add_run(1, "r3", {"objects": [wire(4.46, 5.12)]}, now=T0 + 2 * D)
sp = s.spots_for_map(1)[0]
check(sp["status"] == "proposed" and sp["score"] >= 2.0 and sp["x"] == sp["x"])
# el cable se mueve: tres pasadas limpias por el sitio
for i in range(3):
    s.add_run(1, f"c{i}", {"trail": passing(4.46, 5.12)}, now=T0 + (3 + i) * D)
check(s.spots_for_map(1) == [], "retirado tras 3 pasadas limpias")
check(s.spots_for_map(1, include_retired=True)[0]["status"] == "retired")
# el cable nuevo, en otro sitio, crea un punto nuevo (el retirado no se reactiva)
s.add_run(1, "n1", {"objects": [wire(4.46, 5.12)]}, now=T0 + 7 * D)
check(len(s.spots_for_map(1)) == 1 and s.spots_for_map(1)[0]["status"] == "candidate")

# ---- silla: un golpe en cada limpieza, la traza pasa y hay evento -> nunca se desvanece ----
s = newstore("chair.json")
for i in range(12):
    s.add_run(1, f"k{i}", {"dilemmas": [(2.0, 2.0, 0.0, "SOFA", 3000, 0)], "trail": passing(2.0, 2.0)},
              now=T0 + i * D)
sp = s.spots_for_map(1)[0]
check(sp["status"] == "proposed" and sp["clean_streak"] == 0 and sp["score"] > 2.0, sp)

# ---- pesos, tope por limpieza y un evento por tipo y punto ----
s = newstore("w.json")
s.add_run(1, "a", {"objects": [wire(1, 1), wire(1.05, 1.0)], "dwell": [(1, 1, 0, 8)],
                   "faults": [(1, 1, 510, 0)], "dilemmas": [(1, 1, 0, "SCARP", 1, 0)]}, now=T0)
sp = s.spots_for_map(1)[0]
check(abs(sp["score"] - 2.5) < 1e-6, sp["score"])                 # 1+1.5+2+1 -> tope 2.5
check(sp["kinds"]["wire"] == 1 and sp["kinds"]["stuck"] == 1)
s.add_run(1, "b", {"objects": [{"type": 1002, "x": 9, "y": 9}]}, now=T0)
o = [x for x in s.spots_for_map(1) if x["x"] > 5][0]
check(abs(o["score"] - 0.3) < 1e-6 and o["status"] == "candidate")
s.add_run(1, "c", {"dwell": [(7, 7, 0, 8)]}, now=T0)
dw = [x for x in s.spots_for_map(1) if abs(x["x"] - 7) < 0.1][0]
check(abs(dw["score"] - 0.5) < 1e-6)                              # dwell solo
s.add_run(1, "d", {"dwell": [(7.1, 7, 0, 8)], "objects": [wire(7.1, 7.0)]}, now=T0)
check(abs(dw["score"] - 2.0) < 1e-6 or abs(dw["score"] - 0.5 - 1.0 - 1.0) < 1e-6, dw["score"])  # 0.5+1.0 wire+1.0 dwell corroborado
# una sola limpieza nunca propone (>=2 limpiezas distintas)
s.add_run(1, "e", {"faults": [(3, 3, 510, 0)], "dilemmas": [(3, 3, 0, "x", 1, 0)]}, now=T0)
big = [x for x in s.spots_for_map(1) if abs(x["x"] - 3) < 0.1][0]
check(big["score"] >= 2.0 and big["status"] == "candidate")
check(s.add_run(1, "e", {"faults": [(3, 3, 510, 0)]}, now=T0) == [], "run_id repetido ignorado")

# ---- caida temporal: vida media 14 d ----
s = newstore("half.json")
s.add_run(1, "a", {"faults": [(1, 1, 510, 0)]}, now=T0)
s.add_run(1, "b", {"objects": [wire(8, 8)]}, now=T0 + 14 * D)
a = [x for x in s.spots_for_map(1) if x["x"] < 2][0]
check(abs(a["score"] - 1.0) < 1e-3, a["score"])
s.add_run(1, "c", {"objects": [wire(8, 8)]}, now=T0 + 14 * D + 60 * D)
check(a["status"] == "retired" or a["score"] < 0.1)               # se retira < 0.4

# ---- descarte, aprobacion, aprobados no se retiran, remove_map ----
s = newstore("dis.json")
for i in range(2):
    s.add_run(1, f"r{i}", {"faults": [(1, 1, 510, 0)]}, now=T0 + i)
sp = s.spots_for_map(1)[0]
check(sp["status"] == "proposed")
s.dismiss(sp["id"], days=30)
check(s.get(sp["id"])["status"] == "dismissed")
s.add_run(1, "r2", {"faults": [(1, 1, 510, 0)]}, now=T0 + 10)
check(s.get(sp["id"])["status"] == "dismissed", "no se vuelve a proponer")
s.dismiss(sp["id"], days=None)
check(s.get(sp["id"])["dismissed_until"] is None)
s.dismiss(sp["id"], days=1e-7)
import time as _t; _t.sleep(0.05)
check(s.spots_for_map(1)[0]["status"] in ("proposed", "candidate"), "el descarte caduca")
s.approve(sp["id"], zone_id=77)
for i in range(6):
    s.add_run(1, f"p{i}", {"trail": passing(1, 1)}, now=T0 + 20 + i)
a = s.get(sp["id"])
check(a["status"] == "approved" and a["zone_id"] == 77 and a["clean_since_approval"] == 6)
s.add_run(2, "m2", {"faults": [(5, 5, 510, 0)]}, now=T0)
check(s.remove_map(1) >= 1 and s.spots_for_map(1) == [] and len(s.spots_for_map(2)) == 1)

# ---- persistencia: v, recarga, version distinta ignorada, escritura atomica ----
path = os.path.join(tmp, "persist.json")
s = SpotStore(path)
s.add_run(1, "a", {"faults": [(1, 1, 510, 0)]}, now=T0)
raw = json.load(open(path))
check(raw["v"] == 1 and len(raw["spots"]) == 1)
check(len(SpotStore(path).spots_for_map(1)) == 1)
check([f for f in os.listdir(tmp) if f.endswith(".tmp")] == [], "sin temporales")
bad = os.path.join(tmp, "v9.json")
json.dump({"v": 9, "spots": [{"id": 1, "mapid": 1, "x": 0, "y": 0, "score": 9, "status": "approved"}]},
          open(bad, "w"))
check(SpotStore(bad).spots == [] and os.path.exists(bad + ".v9.bak"))
open(os.path.join(tmp, "junk.json"), "w").write("{no es json")
check(SpotStore(os.path.join(tmp, "junk.json")).spots == [])
# fallo a mitad de escritura no corrompe el fichero previo
import backend.spots as bs
real = bs.json.dump
def boom(*a, **k): raise OSError("disco lleno")
bs.json.dump = boom
try:
    s.add_run(1, "zz", {"faults": [(1, 1, 510, 0)]}, now=T0 + 5)
finally:
    bs.json.dump = real
check(json.load(open(path))["v"] == 1 and [f for f in os.listdir(tmp) if f.endswith(".tmp")] == [])

# ---- topes ----
s = newstore("cap.json", params={"max_spots_per_map": 5, "max_runs": 3})
for i in range(10):
    s.add_run(1, f"r{i}", {"faults": [(i * 2.0, 0, 510, 0)]}, now=T0 + i)
check(len(s.spots) <= 5 and len(s.runs) == 3)

# ---- detect_dwell ----
fx = json.load(open(os.path.join(ROOT, "tests", "fixtures", "fastpose_entrada_60.json")))["frames"]
tr = [(f["t"], f["x"], f["y"]) for f in fx]
check(detect_dwell(tr) == [] and detect_dwell(tr, params={"ignore_after_start_s": 0}) == [],
      "trayecto normal: sin dwell")

def escapes_trace(n=5, start=100.0):
    """Salon 2486: poses (3.649,6.698),(3.709,6.715),(3.723,6.720); n escapes en ~40 s."""
    pts = [(t, 1.0 + t * 0.01, 1.0) for t in range(0, 100)]            # camina 100 s
    t = start
    spots = [(3.649, 6.698), (3.709, 6.715), (3.723, 6.720)]
    for k in range(n):
        x, y = spots[k % 3]
        for i in range(8):                                             # ~8 s quieto
            pts.append((t, x + 0.01 * (i % 2), y)); t += 1.0
        pts.append((t, x + 0.25, y + 0.1)); t += 0.5                   # sacudida
    pts.append((t, 5.0, 5.0))
    return pts
tr = escapes_trace()
d = detect_dwell(tr)
check(len(d) == 5, d)
check(all(abs(x - 3.69) < 0.1 and abs(y - 6.71) < 0.05 for x, y, *_ in d))
check(len(detect_dwell(escapes_trace(2))) == 0, "2 repeticiones no bastan")
check(detect_dwell([(t, x, y) for t, x, y in escapes_trace()[:100] + [(100 + i, 3.7, 6.7) for i in range(12)]]) == [])
# ignora los primeros 60 s tras el inicio: mismos escapes pero al principio
early = [(t - 100 + 5, x, y) for t, x, y in tr[100:]]
check(detect_dwell(early) == [])
check(len(detect_dwell(early, params={"ignore_after_start_s": 0})) == 5)
# cleaning=False corta
nc = [(t, x, y, False) for t, x, y in tr]
check(detect_dwell(nc) == [])
# enlazado con el almacen: 3+ dwell en dos limpiezas proponen un punto
s = newstore("link.json")
s.add_run(1, "A", {"dwell": [(x, y, t0, t1) for x, y, t0, t1 in d]}, now=T0)
s.add_run(1, "B", {"dwell": [(x, y, t0, t1) for x, y, t0, t1 in d], "faults": [(3.7, 6.7, 510, 0)]},
          now=T0 + D)
check(s.spots_for_map(1)[0]["status"] == "proposed", s.spots_for_map(1))

print(f"test_spots OK ({ok} checks)")
