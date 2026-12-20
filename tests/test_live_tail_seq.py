# -*- coding: utf-8 -*-
# Traza con nº de secuencia por punto (robot.trail_seq) y cola `tail` en conga/<node>/live:
# la secuencia sobrevive al submuestreo 1-de-2, se reinicia con el run, y el payload de una
# limpieza de 10 000 puntos + máscara limpiada realista queda muy por debajo de 16 KB.
import base64, json, os, random, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import conga_core.robot as R
from backend import live_trail as lt
from conga_core.map import CLEANED_OFFSET

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

class F:
    def to_world(self, d): return d

def bare_robot():
    r = R.RealRobot.__new__(R.RealRobot)
    r.trail = []; r.trail_seq = []; r._trail_n = 0; r._trail_last = None; r._trail_k = 1
    r._fast_n0 = 0; r.fast_trail_step = 0.05
    r._fast = F(); r._fast_set_pose = lambda *a: None
    return r

def strictly_inc(xs): return all(a < b for a, b in zip(xs, xs[1:]))

# ---- 1. la secuencia sobrevive al submuestreo (ruta rápida y lenta) ----
R.TRAIL_STORE_MAX = 1000
r = bare_robot()
N = 0                                       # puntos añadidos, contados por fuera (_trail_last cambia)
for i in range(5000):
    before = r._trail_last
    r._fast_apply((i * 0.05, 0.0, 0.0))
    N += r._trail_last is not before
check(N > 1000, N)
check(len(r.trail) == len(r.trail_seq) and len(r.trail) <= 1000 and r._trail_k > 1, (len(r.trail), r._trail_k))
check(strictly_inc(r.trail_seq) and r.trail_seq[-1] == N and r._trail_n == N, r.trail_seq[-3:])
check(r.trail_seq[0] == 1, r.trail_seq[:3])
added = []                                  # todos los puntos añadidos, en orden, con su seq
r = bare_robot()
for i in range(5000):
    before = r._trail_last
    r._fast_apply((i * 0.05, 0.0, 0.0))
    if r._trail_last is not before:
        added.append(list(r._trail_last))
check(all(added[s - 1] == p for s, p in zip(r.trail_seq, r.trail)), "seq k = k-ésimo punto añadido")

r2 = bare_robot(); r2.state = type("S", (), {"map_head_id": 7, "state": "cleaning"})(); r2._trail_map = 7
added2 = []
for i in range(6000):
    before = r2._trail_last
    r2._accumulate_trail({"robot_world": {"x": i * 0.1, "y": 0.0}})
    if r2._trail_last is not before:
        added2.append(list(r2._trail_last))
check(len(added2) > 1000 and len(r2.trail) == len(r2.trail_seq) <= 1000 and strictly_inc(r2.trail_seq)
      and r2.trail_seq[-1] == len(added2), (len(r2.trail), r2.trail_seq[-1], len(added2)))
check(all(added2[s - 1] == p for s, p in zip(r2.trail_seq, r2.trail)), "seq casa (lenta)")

# ---- 2. run nuevo reinicia la secuencia ----
r._trail_reset()
check(r.trail == [] and r.trail_seq == [] and r._trail_n == 0 and r._trail_k == 1)
r._fast_apply((0.0, 0.0, 0.0)); r._fast_apply((1.0, 0.0, 0.0))
check(r.trail_seq == [1, 2], r.trail_seq)
# cambio de mapa (ruta lenta) también reinicia
r2._trail_map = 8
r2._accumulate_trail({"robot_world": {"x": 0.0, "y": 0.0}})
check(r2.trail_seq == [1] and r2._trail_n == 1, r2.trail_seq)
# trail reasignado por fuera: la secuencia queda invalidada (None) hasta el próximo reset, nunca 1..n
r3 = bare_robot(); r3.trail = [[0.0, 0.0], [1.0, 0.0]]
r3._fast_apply((2.0, 0.0, 0.0))
check(r3.trail_seq is None and len(r3.trail) == 3, r3.trail_seq)
R.TRAIL_STORE_MAX, _old = 4, R.TRAIL_STORE_MAX
for i in range(3, 10):
    r3._fast_apply((i * 1.0, 0.0, 0.0))
check(r3.trail_seq is None and len(r3.trail) <= 5, (r3.trail_seq, len(r3.trail)))   # thin con seq None
R.TRAIL_STORE_MAX = _old
r3._trail_reset(); r3._fast_apply((0.0, 0.0, 0.0))
check(r3.trail_seq == [1], r3.trail_seq)                     # vuelve a ser fiable tras el reset
# robot sin trail_seq (como robeye/legacy o RealRobot a medio construir): no se crea
r4 = R.RealRobot.__new__(R.RealRobot)
r4.trail = []; r4._trail_last = None; r4._trail_k = 1; r4._fast_n0 = 0; r4.fast_trail_step = 0.05
r4._fast = F(); r4._fast_set_pose = lambda *a: None
r4._fast_apply((0.0, 0.0, 0.0))
check(getattr(r4, "trail_seq", None) is None and len(r4.trail) == 1)
# transición docked -> cleaning en el robot real reinicia (mismo sitio que la traza)
src = open(os.path.join(ROOT, "conga_core", "robot.py"), encoding="utf-8").read()
check(src.count("self._trail_reset()") == 3, "3 reinicios: sin mapa, mapa nuevo, run nuevo")

# ---- 3. payload: tail, seq, trail_seq ----
X0, Y0, W, H = 215, 365, 301, 197
def mk_map(cleaned):
    g = bytearray(W * H)
    for y in range(5, H - 5):
        for x in range(5, W - 5):
            g[y * W + x] = 16 if x < 150 else 18
    for x, y in cleaned:
        g[y * W + x] += CLEANED_OFFSET
    return {"bbox": [X0, Y0, W, H], "cells_b64": base64.b64encode(bytes(g)).decode(),
            "rooms": [{"id": 16, "named": True}, {"id": 18, "named": True}],
            "robot": {"x": 100.0, "y": 50.0, "angle": 0.1},
            "world": {"min_x": -20.0, "min_y": -20.0, "res": 0.05}}

def payload(m, tr, sq, **kw):
    return lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=m, trail_m=tr, base=set(),
                            trail_seq=sq, **kw)

m0 = mk_map([])
e = json.loads(lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=m0, trail_m=[], base=set(), trail_seq=[]))
check(e["seq"] == 0 and e["tail"] == [] and e["trail_seq"] == [] and e["trail"] == [], e)
e2 = json.loads(lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=None, trail_m=[], base=set(), trail_seq=[]))
check(e2["seq"] == 0 and e2["tail"] == [] and e2["trail_seq"] == [], e2)
e3 = json.loads(lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=m0, trail_m=[], base=set()))
check(not {"seq", "tail", "trail_seq"} & set(e3), sorted(e3))     # sin trail_seq: sin campos

R.TRAIL_STORE_MAX = 10000
rb = bare_robot()
rnd = random.Random(42)
x0m, y0m = -20 + (X0 + 10) * 0.05, -20 + (Y0 + 10) * 0.05
x, y, dx, i = x0m, y0m, 0.05, 0
appended = 0
while appended < 25000:                     # serpentina 5 cm por paso; > 10 000 -> submuestrea
    x += dx
    if x > x0m + 13.5 or x < x0m:
        dx = -dx; y += 0.15
        if y > y0m + 8.8: y = y0m
    n0 = rb._trail_n
    rb._fast_apply((x + rnd.uniform(-0.01, 0.01), y, 0.0))
    appended += rb._trail_n - n0
check(len(rb.trail) <= 10000 and rb._trail_k > 1 and rb.trail_seq[-1] == rb._trail_n, (len(rb.trail), rb._trail_k))
print(f"stored {len(rb.trail)} points, last seq {rb._trail_n}, k {rb._trail_k}")

# máscara limpiada realista: media casa, bordes de fila irregulares y obstáculos sin limpiar
cl = []
for yy in range(8, 150):
    xa, xb = 8 + rnd.randint(0, 6), 250 - rnd.randint(0, 25)
    for xx in range(xa, xb):
        if rnd.random() < 0.002 or (60 < xx < 70 and 40 < yy < 60) or (180 < xx < 200 and 100 < yy < 115):
            continue
        cl.append((xx, yy))
mreal = mk_map(cl)
s = payload(mreal, rb.trail, rb.trail_seq)
pj = json.loads(s)
size = len(s.encode())
print(f"payload {size} B (cleaned ds {pj['cleaned']['ds']}, {len(pj['cleaned']['runs'])} runs, "
      f"{pj['cleaned_cells']} cells, trail {len(pj['trail'])}, tail {len(pj['tail'])})")
check(pj["cleaned"]["ds"] == 1 and size < 12 * 1024, (pj["cleaned"]["ds"], size))

cells = lt.trail_to_cells(rb.trail, mreal)
check(pj["seq"] == rb.trail_seq[-1] and pj["trail_n"] == len(rb.trail), (pj["seq"], pj["trail_n"]))
check(len(pj["tail"]) == lt.TAIL_N == 60, len(pj["tail"]))
check(pj["tail"] == [[sq, cx, cy] for sq, (cx, cy) in zip(rb.trail_seq[-60:], cells[-60:])], "tail = últimos 60")
check(pj["tail"][-1][0] == pj["seq"] and strictly_inc([t[0] for t in pj["tail"]]))
check(len(pj["trail_seq"]) == len(pj["trail"]) == lt.TRAIL_MAX and strictly_inc(pj["trail_seq"]))
check(pj["trail"][-1] == cells[-1] and pj["trail_seq"][-1] == pj["seq"] and pj["trail"][0] == cells[0])
pos = {sq: c for sq, c in zip(rb.trail_seq, cells)}
check(all(pos[sq] == c for sq, c in zip(pj["trail_seq"], pj["trail"])), "trail_seq casa con trail")
# campos antiguos intactos
check(pj["trail"] == lt.thin(cells, lt.TRAIL_MAX), "trail igual que antes")
check({"v", "run", "state", "t", "map", "frame", "bbox", "robot", "trail", "trail_n", "cleaned",
       "cleaned_cells"} <= set(pj) and pj["v"] == 1 and pj["frame"] == "cells", sorted(pj))
check(set(pj["cleaned"]) == {"ds", "w", "h", "runs"})

# ---- 4. tope de tamaño: cuenta la cola y nunca la aclara ----
cap = 4000
sc = payload(mreal, rb.trail, rb.trail_seq, cap=cap)
pc = json.loads(sc)
check(pc["cleaned"]["ds"] == 8 and len(pc["trail"]) < lt.TRAIL_MAX, (pc["cleaned"]["ds"], len(pc["trail"])))
check(len(pc["trail"]) == len(pc["trail_seq"]) and pc["trail_seq"][-1] == pc["seq"])
check(pc["tail"] == pj["tail"], "la cola no se aclara")
check(len(sc.encode()) <= cap or len(pc["trail"]) == 2, len(sc.encode()))

# ---- 5. sin trail_seq (robeye/legacy) o no fiable: se omiten los tres campos, resto igual ----
NOSEQ = {"seq", "tail", "trail_seq"}
base_keys = set(pj) - NOSEQ
for bad in (None, rb.trail_seq[:50], list(reversed(rb.trail_seq[:100])), [0] + rb.trail_seq[1:100]):
    pb = json.loads(payload(mreal, rb.trail[:100], bad))
    check(set(pb) == base_keys and len(pb["trail"]) == 100, (sorted(pb), bad and bad[:3]))
pk = json.loads(payload(mreal, rb.trail[:100], rb.trail_seq[:101]))    # append concurrente: sobra 1
check(pk["seq"] == rb.trail_seq[99] and len(pk["trail_seq"]) == 100, pk["seq"])
pc2 = json.loads(payload(mreal, rb.trail, None, cap=4000))             # tope sin seq: no falla
check(not NOSEQ & set(pc2) and len(pc2["trail"]) < lt.TRAIL_MAX)

# ---- 6. puente: lee robot.trail_seq; backend sin trail_seq -> sin campos ----
os.environ["MQTT_HOST"] = "localhost"
import tempfile, types
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
from backend.mock import MockRobot
from backend.schedules import ScheduleStore
from backend.mqtt_bridge import MqttBridge
import backend.mqtt_bridge as MB
class FC:
    def __init__(self): self.pubs = []
    def publish(self, topic, payload, retain=False): self.pubs.append((topic, payload))
    def subscribe(self, s): pass
def bridge(robot):
    b = MqttBridge(robot, ScheduleStore(os.path.join(tempfile.mkdtemp(), "s.json")),
                   lambda k, d=None: {"MQTT_HOST": "localhost", "ROBOT_DID": "1"}.get(k, d),
                   lambda: 3, lambda: {})
    b.client = FC(); b.live_trail_mqtt = True
    return b
def lives(b): return [json.loads(p) for t, p in b.client.pubs if t.endswith("/live")]
clk = [1000.0]; MB.time = types.SimpleNamespace(time=lambda: clk[0])
for has_seq in (True, False):
    mk = MockRobot(); mk.state.online = True; mk.state.state = "docked"; mk.trail = []
    if has_seq: mk.trail_seq = []
    elif hasattr(mk, "trail_seq"): del mk.trail_seq
    mk.map = mreal; b = bridge(mk)
    b.publish_state()
    mk.state.state = "cleaning"; b.publish_state()                 # run nuevo: payload vacío
    mk.trail = rb.trail[:100]
    if has_seq: mk.trail_seq = rb.trail_seq[:100]
    clk[0] += 10; b.publish_live(force=True)
    L = lives(b)
    check(len(L) >= 2, len(L))
    if has_seq:
        check(L[0]["seq"] == 0 and L[0]["tail"] == [] and L[-1]["seq"] == rb.trail_seq[99]
              and L[-1]["trail_seq"][-1] == rb.trail_seq[99], (L[0].get("seq"), L[-1].get("seq")))
    else:
        check(all(not NOSEQ & set(x) for x in L), [sorted(x) for x in L])

print(f"OK {ok}")
