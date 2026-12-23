# -*- coding: utf-8 -*-
# Detecciones de la IA por limpieza (conga_core/detections.py, nota 68 paso 1).
import os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core.detections import DetectionStore
from conga_core import map as cmap

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

d = tempfile.mkdtemp()
path = os.path.join(d, "detections.json")
run = [1000]
st = DetectionStore(path, run_fn=lambda: run[0])
o = lambda i, t, x, y: {"id": i, "type": t, "x": x, "y": y, "name": f"obj_{i}"}

check(st.ingest_map_objects([o(1, 1003, 4.44, 5.14), o(2, 1001, 1.0, 1.0)], now=10.0) == 2)
L = st.list()
check(len(L) == 2 and {r["name"] for r in L} == {"wire", "socks"} and all(r["source"] == "map15" for r in L))
check(all(r["first_seen"] == 10.0 and r["run"] == "1000" for r in L))
# mismo frame otra vez: ni nuevo ni cambia first_seen
check(st.ingest_map_objects([o(1, 1003, 4.44, 5.14)], now=20.0) == 0)
w = [r for r in st.list() if r["class"] == 1003][0]
check(w["first_seen"] == 10.0 and w["last_seen"] == 20.0 and w["count"] == 1)
# misma clase a 0.2 m con otro id: se fusiona; a 0.5 m: nuevo; otra clase a 0.1 m: nuevo
st.ingest_map_objects([o(9, 1003, 4.44, 5.34)], now=30.0)
check(len([r for r in st.list() if r["class"] == 1003]) == 1 and [r for r in st.list() if r["class"] == 1003][0]["count"] == 2)
st.ingest_map_objects([o(3, 1003, 4.44, 6.0)], now=31.0)
check(len([r for r in st.list() if r["class"] == 1003]) == 2)
st.ingest_map_objects([o(4, 1002, 1.05, 1.0)], now=32.0)
check(len(st.list()) == 4, len(st.list()))
# basura ignorada
check(st.ingest_map_objects([{"id": 1}, {"type": 1001, "x": None, "y": 1}, {"type": "z", "x": 1, "y": 1},
                             {"type": 1001, "x": float("nan"), "y": 1}, {}], now=40.0) == 0)
# otra limpieza: no se fusiona con la anterior
run[0] = 2000
check(st.ingest_map_objects([o(1, 1003, 4.44, 5.14)], now=50.0) == 1)
check([r["run"] for r in st.runs()] == ["2000", "1000"], st.runs())
check(len(st.list(run="1000")) == 4 and len(st.list(run="2000")) == 1)
# fuera de limpieza (run_fn None) mantiene la ultima
run[0] = None
st.ingest_map_objects([o(7, 1004, 0.0, 0.0)], now=60.0)
check(st.list(run="2000")[0]["class"] == 1004, "sin sesion -> ultima limpieza")
# push
pr = st.add_push({"obj_id": 5, "type": 1001, "room_name": "Salon", "received_at": 70.0})
check(pr["source"] == "push" and pr["x"] is None and pr["y"] is None and pr["first_seen"] == 70.0 and pr["room"] == "Salon")
st.add_push({"obj_id": 5, "type": 1001, "room_name": "Salon", "received_at": 71.0})
check(len([r for r in st.list() if r["source"] == "push"]) == 1 and st.list()[0]["count"] == 2)
check(st.add_push({"obj_id": 1, "type": None}) is None)
# persistencia
st2 = DetectionStore(path, run_fn=lambda: None)
check(len(st2.list()) == len(st.list()) and st2.runs() == st.runs())
st2.ingest_map_objects([o(8, 1005, 9.0, 9.0)], now=80.0)
check(st2.list()[0]["id"] > max(r["id"] for r in st.list()), "ids siguen")
open(path, "w").write("{corrupto")
check(DetectionStore(path).list() == [])
# tope
small = DetectionStore(None, max_records=5)
for i in range(20): small.ingest_map_objects([o(i, 1001, float(i) * 2, 0.0)], now=float(i))
check(len(small.list()) == 5)

# decodificacion del campo 15 (map.py) -> almacen
import struct
def varint(n):
    b = b""
    while True:
        c = n & 0x7f; n >>= 7
        b += bytes([c | (0x80 if n else 0)])
        if not n: return b
chunk = (varint(1 << 3) + varint(7) + varint(2 << 3) + varint(1003) + varint((3 << 3) | 2) + varint(5) + b"obj_7"
         + varint((5 << 3) | 5) + struct.pack("<f", 4.44) + varint((6 << 3) | 5) + struct.pack("<f", 5.14))
obj = cmap._parse_object(chunk)
check(obj["type"] == 1003 and abs(obj["x"] - 4.44) < 1e-3 and abs(obj["y"] - 5.14) < 1e-3, obj)
s3 = DetectionStore(None)
check(s3.ingest_map_objects([obj], now=1.0) == 1 and s3.list()[0]["name"] == "wire")
# API
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
from fastapi.testclient import TestClient
from backend import app as A
c = TestClient(A.app)
class FakeRobot: pass
fr = FakeRobot(); fr.detections = st
A.robot = fr
j = c.get("/api/detections").json()
check(j["supported"] and len(j["detections"]) == len(st.list()) and j["runs"] == st.runs())
j = c.get("/api/detections?run=1000").json()
check(j["run"] == "1000" and len(j["detections"]) == 4 and all(r["run"] == "1000" for r in j["detections"]))
A.robot = FakeRobot()
check(c.get("/api/detections").json()["supported"] is False)
print(f"test_detections: {ok} OK")
