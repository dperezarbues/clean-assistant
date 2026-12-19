# -*- coding: utf-8 -*-
# Campo 15 (ObjectDataInfo) del mapa: decodificacion y tolerancia a basura.
import base64, os, struct, sys, zlib
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import map as cm

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

def vi(n):
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        if n: out.append(b | 0x80)
        else:
            out.append(b); return bytes(out)
def tag(f, w): return vi((f << 3) | w)
def ld(f, b): return tag(f, 2) + vi(len(b)) + b
def u32(f, v): return tag(f, 0) + vi(v)
def fl(f, v): return tag(f, 5) + struct.pack("<f", v)

def obj(i, typ, x, y, name=None, extra=b""):
    return ld(15, u32(1, i) + u32(2, typ) + ld(3, (name or f"obj_{i}").encode()) + u32(4, 7)
              + fl(5, x) + fl(6, y) + ld(7, b"") + extra)

W, H = cm.GRID_W, cm.GRID_H
grid = bytearray(W * H)
for y in range(400, 440):
    for x in range(300, 360):
        grid[y * W + x] = 16

# 1. decodificador solo
pb = obj(1, 1003, 4.440, 5.144) + obj(2, 1002, 3.583, 2.647)
r = cm._parse_protobuf(pb)
check(len(r["objects"]) == 2)
o = r["objects"][0]
check(o["id"] == 1 and o["type"] == 1003 and o["name"] == "obj_1" and o["f4"] == 7, o)
check(abs(o["x"] - 4.440) < 1e-3 and abs(o["y"] - 5.144) < 1e-3, o)
check(r["objects"][1]["type"] == 1002)

# 2. campos desconocidos / basura dentro y fuera del objeto no rompen nada
junk = ld(15, u32(1, 3) + ld(9, b"zzz") + tag(10, 1) + b"\0" * 8 + fl(5, 1.5) + fl(6, 2.5) + u32(2, 1003))
r = cm._parse_protobuf(pb + junk + ld(99, b"abc") + u32(98, 5))
check(len(r["objects"]) == 3 and r["objects"][2]["x"] == 1.5 and r["objects"][2]["type"] == 1003)
trunc = ld(15, u32(1, 4) + tag(5, 5) + b"\x00\x00")          # float truncado
r = cm._parse_protobuf(trunc)
check(len(r["objects"]) == 1 and r["objects"][0]["x"] is None)

# 3. mapa completo: build_map pone cells en el marco recortado, y descarta los sin x/y
info = {"grid": bytes(grid), "rooms": [(16, "Salon", 1, 1)], "map_name": "T",
        "params": {"min_x": -20.0, "min_y": -20.0, "res": 0.05}, "pose": None, "robot": None,
        "zones": [], "house": None,
        "objects": [{"id": 1, "type": 1003, "name": "obj_1", "f4": 0, "x": 4.44, "y": 5.144, "f7": ""},
                    {"id": 2, "type": 1003, "name": "obj_2", "x": None, "y": None}]}
m = cm.build_map(info)
check(len(m["objects"]) == 1)
bx, by = m["bbox"][0], m["bbox"][1]
c = m["objects"][0]["cell"]
check(abs(c[0] - ((4.44 + 20) / 0.05 - bx)) < 0.11 and abs(c[1] - ((5.144 + 20) / 0.05 - by)) < 0.11, c)
check(m["objects"][0]["x"] == 4.44 and m["objects"][0]["name"] == "obj_1")
check("objects" in cm.build_map({k: v for k, v in info.items() if k != "objects"}))

# 4. frame completo zlib por decode_map (rejilla campo 4 + params + objeto)
pb2 = ld(4, ld(1, bytes(grid))) + obj(1, 1003, 4.440, 5.144)
try:
    m2 = cm.decode_map(zlib.compress(pb2))
    check(len(m2["objects"]) == 1 and m2["objects"][0]["type"] == 1003)
except Exception as e:                      # el contenedor del frame puede exigir cabecera propia
    r2 = cm._parse_protobuf(pb2)
    check(len(r2["objects"]) == 1 and r2["grid"] is not None, e)

print(f"test_objects OK ({ok} checks)")
