"""Fotos de obstáculos de la IA: decodificación del frame binario tipo 5, reensamblado, almacén y
pedido automático. FRAMES SINTÉTICOS según el formato descompilado de la app (no hay captura
real todavía; ver conga-firmware-re/notes/30-ai-obstacle-photos.md)."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp()
os.environ["DATA_DIR"] = tmp
from conga_core import aiobjects as ai
from conga_core import robot as R

JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 300 + b"\xff\xd9"

# cabecera
fr = ai.parse_frame(ai.build_frame("sweeper-ai", 5, 0, 7, 123, JPG))
assert fr and fr["data_type"] == 5 and fr["pack_id"] == 7 and fr["device_id"] == 123 and fr["payload"] == JPG
assert ai.parse_frame(b"{}") is None and ai.parse_frame(b"\x01\x00") is None
assert ai.parse_frame(ai.build_frame("t", 5, 0, 1, 1, JPG)[:-5]) is None      # truncado

# reensamblado en 3 partes (1, 2, 0) y de una sola
asm = ai.PhotoAssembler()
parts = [JPG[:100], JPG[100:200], JPG[200:]]
mk = lambda no, d, pid=9: ai.parse_frame(ai.build_frame("x", 5, no, pid, 1, d))
assert asm.add(mk(1, parts[0])) is None and asm.add(mk(2, parts[1])) is None
assert asm.add(mk(0, parts[2])) == (9, JPG)
assert asm.add(mk(0, JPG, 4)) == (4, JPG)
assert asm.add(mk(0, b"no jpeg", 5)) is None

# lista tolerante
objs = ai.parse_object_list({"control": "get_mark_ai_thing", "things": [
    {"id": 3, "type": 1003, "x": 1.5, "y": -2, "score": 0.91, "room_name": "Salon"}, {"nada": 1}]})
assert objs[0]["id"] == 3 and objs[0]["x"] == 1.5 and objs[0]["room"] == "Salon" and len(objs) == 1
assert ai.parse_object_list({"controller": "push_ai_thing", "obj_id": 5, "type": 1002})[0]["id"] == 5

# robot: aviso -> pide foto -> frame tipo 5 -> guardada
class Cfg:
    configured = True
rob = R.RealRobot(Cfg(), logger=lambda *a: None)
sent = []
rob.command = lambda c: sent.append(c) or {"result": 0}
changes = []
rob.ai.on_change = changes.append
rob._parse_ack({"controller": "push_ai_thing", "obj_id": 12, "type": 1003, "room_name": "Salon"})
assert sent == [{"control": "get_ai_object_img", "userid": 0, "id": 12}], sent
rob._parse_ack({"controller": "push_ai_thing", "obj_id": 12, "type": 1003})   # repetido: 2.º intento
rob._parse_ack({"controller": "push_ai_thing", "obj_id": 12, "type": 1003})   # tope de 2
assert len(sent) == 2, sent
rob._handle_msg(None, ai.build_frame("sweeper-ai", 5, 0, 12, 1, JPG))
r = rob.ai.get(12)
assert r["photo"] and r["class"] == "wire" and open(rob.ai.photo_path(12), "rb").read() == JPG
assert 12 not in rob.ai.pending_ids and changes[-1]["photo"]
# persistencia
assert ai.AiObjectStore(tmp).get(12)["photo"]
# un frame de mapa (tipo 1) NO es una foto
rob._handle_msg(None, ai.build_frame("sweeper-map", 1, 0, 1, 1, b"\x78\x9cx"))
assert len(rob.ai.list()) == 1
print("OK ai_objects")

# API (solo si hay fastapi): robot simulado = no soportado; robot real = lista + foto JPEG
try:
    from fastapi.testclient import TestClient
    from backend import app as A
except ImportError:
    print("(sin fastapi: API omitida)")
else:
    c = TestClient(A.app)
    assert c.get("/api/ai-objects").json()["supported"] is False
    A.robot = rob
    d = c.get("/api/ai-objects").json()
    assert d["supported"] and d["objects"][0]["id"] == 12 and d["mqtt"] is False
    p = c.get("/api/ai-objects/12.jpg")
    assert p.status_code == 200 and p.headers["content-type"] == "image/jpeg" and p.content == JPG
    assert c.get("/api/ai-objects/99.jpg").status_code == 404
    print("OK api")
