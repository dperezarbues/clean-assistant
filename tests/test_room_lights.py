"""Luces de habitación (notes/78 I3): camera_dark con histéresis, sondeo solo activo, room_now_id,
next_room por destino del planificador (RobEyeRobot.locate + RoomLights.on_planner_target)."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend.mock import MockRobot
from backend.schedules import ScheduleStore
from backend.mqtt_bridge import MqttBridge
from backend.room_lights import RoomLights, dark_state
from conga_core.robeye.robot import RobEyeRobot


class FakeClient:
    def __init__(self): self.pubs = []
    def publish(self, topic, payload, retain=False): self.pubs.append((topic, payload, retain))
    def subscribe(self, sub): pass
    def last(self, topic):
        v = [p for t, p, _ in self.pubs if t == topic]
        return v[-1] if v else None


# --- 1. histéresis pura ---
assert dark_state("unknown", 960, True, 1) == "ON"
assert dark_state("ON", 599, True, 1) == "OFF"
assert dark_state("ON", 749, True, 1) == "ON"        # entre 600 y 750 mantiene
assert dark_state("ON", 819, True, 1) == "ON"        # dip real visto en una sala oscura
assert dark_state("OFF", 749, True, 1) == "OFF"
assert dark_state("OFF", 750, True, 1) == "ON"
assert dark_state("unknown", 700, True, 1) == "unknown"   # sin historia, entre medias
assert dark_state("ON", 960, False, 1) == "unknown"        # no streaming
assert dark_state("ON", 960, True, 15) == "unknown"        # muestra vieja
assert dark_state("ON", None, True, 1) == "unknown"

# --- 2. RobEyeRobot.locate: dos habitaciones + base; marco y (areas con y invertida) ---
rb = object.__new__(RobEyeRobot)
def sq(i, x0, x1):   # cuadrado en marco 'area' (y invertida): y de -1000 a 0
    return {"id": i, "area_type": "room", "area_state": "active",
            "points": [{"x": x0, "y": -1000}, {"x": x1, "y": -1000}, {"x": x1, "y": 0}, {"x": x0, "y": 0}]}
rb._areas = [sq(2, 0, 1000), sq(3, 1000, 2000)]
rb._to_ca = {2: 2, 3: 3}
rb._dock = {"x": 100, "y": -100, "heading": 0}
# pose cruda: y1 = +y (se invierte) -> (500, 500) cae en la sala 2; (1500, 500) en la 3
assert rb.locate(500, 500) == ("room", 2)
assert rb.locate(1500, 500) == ("room", 3)
assert rb.locate(100, 100) == ("dock", None)        # junto a la base (y invertida = -100)
assert rb.locate(5000, 5000) == (None, None)
assert rb.locate(1500, -500, "area") == ("room", 3)  # marco de áreas: y ya invertida
assert rb.locate(1.0, -1.0, "m") == ("room", 2)      # metros (y ya invertida)
try:
    rb.locate(0, 0, "x"); raise SystemExit("frame inválido debería fallar")
except ValueError:
    pass

# --- 2b. RealRobot.locate sobre la rejilla del mapa (backend 'new', el de producción) ---
from conga_core.robot import RealRobot
from conga_core import map as cmap
W_, H_ = cmap.GRID_W, cmap.GRID_H
g_ = bytearray(W_ * H_)
def block(v, x0, x1, y0, y1):
    for yy in range(y0, y1):
        for xx in range(x0, x1):
            g_[yy * W_ + xx] = v
block(17, 100, 140, 100, 140)     # Cocina
block(18, 140, 200, 100, 140)     # Salón, pegada a la cocina (sin pared)
block(18 + cmap.CLEANED_OFFSET, 180, 200, 100, 140)   # parte ya limpiada del salón
block(255, 139, 141, 100, 104)    # trozo de "puerta"/pared entre ambas
mp = cmap.build_map({"grid": bytes(g_), "rooms": [(17, "Cocina", 1, 1), (18, "Salón", 1, 1)],
                     "map_name": "t", "params": {"min_x": -20.0, "min_y": -20.0, "res": 0.05},
                     "pose": {"x": (110 + 0.0) * 0.05 - 20.0, "y": (110) * 0.05 - 20.0, "angle": 3.14},
                     "robot": None, "zones": []})
rr = object.__new__(RealRobot); rr.map = mp
def cellm(cx, cy): return (cx * 0.05 - 20.0, cy * 0.05 - 20.0)
assert rr.locate(*cellm(120, 120)) == ("dock", None)            # junto a la base (radio 0,8 m)
assert rr.locate(*cellm(120, 135)) == ("room", 17)              # a más de 0,8 m de la base
assert rr.locate(*cellm(170, 120)) == ("room", 18)
assert rr.locate(*cellm(190, 120)) == ("room", 18)              # celda ya limpiada = misma habitación
assert rr.locate(*cellm(140, 101))[0] == "room"                 # puerta/pared: la habitación más cercana
assert rr.locate(*cellm(500, 500)) == (None, None)              # fuera de todo
try:
    rr.locate(0, 0, "pose"); raise SystemExit("frame inválido debería fallar")
except ValueError:
    pass
assert rr.locate_near(*cellm(138, 120), exclude=17)[0] == 18   # pegada al salón: puerta a 0,1 m
assert rr.locate_near(*cellm(138, 120), exclude=17)[1] < 0.15
assert rr.locate_near(*cellm(110, 120), exclude=17) is None     # centro de la cocina: el salón queda a >1 m
assert rr.locate_near(*cellm(138, 120), exclude=18)[0] == 17    # y a la inversa
assert rr.locate_near(*cellm(500, 500), exclude=None) is None   # fuera de todo
rr2 = object.__new__(RealRobot); rr2.map = None
assert rr2.locate(0, 0) == (None, None)                         # sin mapa
rr.map["robot_world"] = {"x": cellm(170, 120)[0], "y": cellm(170, 120)[1]}
assert rr.locate_robot() == 18                                  # pose en el salón
rr.map["robot_world"] = {"x": cellm(120, 120)[0], "y": cellm(120, 120)[1]}
assert rr.locate_robot() is None                                # junto a la base: no es una habitación
rr.map["robot_world"] = None
assert rr.locate_robot() is None                                # sin pose
assert rr2.locate_robot() is None                               # sin mapa

# --- 3. bridge + lights con robot simulado, servidor websocket de extremo a extremo ---
import base64, socket, struct, time, hashlib
ENV = {"MQTT_HOST": "localhost", "CAMSTREAM_TOKEN": "SECRETTOKEN", "SIDECAR_PORT": "0"}
def env(k, d=None): return ENV.get(k, d)
rooms = {2: {"name": "Cocina"}, 3: {"name": "Salón"}}
robot = MockRobot()
robot.locate = rb.locate
tmp = os.path.join(tempfile.gettempdir(), "ca_sched_lights.json")
if os.path.exists(tmp): os.remove(tmp)
br = MqttBridge(robot, ScheduleStore(tmp), env, lambda: 1, lambda: rooms)
fake = FakeClient(); br.client = fake
logs = []; br.log = logs.append
N = br.node
L = br.lights
fake_now = [time.time()]
L._clock = lambda: fake_now[0]
L.start()
assert L.port, "el servidor debe estar escuchando"


def connect(token="SECRETTOKEN", path="/sidecar"):
    s = socket.create_connection(("127.0.0.1", L.port), timeout=3)
    key = base64.b64encode(os.urandom(16)).decode()
    h = f"GET {path} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
    if token is not None:
        h += f"Authorization: Bearer {token}\r\n"
    s.sendall((h + "\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = s.recv(1)
        if not c: break
        buf += c
    return s, buf.decode("latin-1")

def wsend(s, obj, op=1, raw=None):
    data = raw if raw is not None else json.dumps(obj).encode()
    mk = os.urandom(4)
    n = len(data)
    hd = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
    s.sendall(hd + mk + bytes(b ^ mk[i % 4] for i, b in enumerate(data)))

def closed(s, t=2.0):
    s.settimeout(t)
    try:
        while True:
            if not s.recv(256): return True
    except socket.timeout:
        return False
    except OSError:
        return True

def wait(cond, t=3.0):
    t0 = time.time()
    while time.time() - t0 < t:
        if cond(): return True
        time.sleep(0.02)
    return False

def hello(s, sn="X"): wsend(s, {"t": "hello", "sn": sn, "v": 1})
seqs = {"light": 0, "target": 0}
def light(s, gmin=958, age=1.2):
    seqs["light"] += 1
    wsend(s, {"t": "light", "ts": 1, "seq": seqs["light"], "exp": 10, "gain": 960, "gain_min_30s": gmin,
              "gain_min_120s": gmin, "gain_max_30s": 999, "age_s": age})
def target(s, wall, g):
    seqs["target"] += 1
    wsend(s, {"t": "target", "ts": 1, "seq": seqs["target"], "wall": wall, "g": g, "s": [0, 0]})
def dark(): return fake.last(f"conga/{N}/camera_dark")

# auth: sin token / token malo -> 401; ruta mala -> 400
for tok in (None, "malo"):
    s, resp = connect(token=tok)
    assert resp.startswith("HTTP/1.1 401"), resp
    assert closed(s); s.close()
s, resp = connect(path="/otra"); assert resp.startswith("HTTP/1.1 400"); s.close()
assert fake.last(f"conga/{N}/sidecar_connected") is None

# hello con SN distinto: se cierra (cuando CA conoce el SN)
class Cfg: sn = "SN-REAL"; configured = True
robot.cfg = Cfg()
s, resp = connect(); assert resp.startswith("HTTP/1.1 101")
hello(s, "SN-OTRO"); assert closed(s); s.close()
# mensaje sin hello previo: se cierra
s, resp = connect(); light(s); assert closed(s); s.close()
assert wait(lambda: fake.last(f"conga/{N}/sidecar_connected") == "OFF")

# robot en base: el light se ignora
robot.state.state = "docked"
s, resp = connect(); assert resp.startswith("HTTP/1.1 101")
hello(s, "SN-REAL")
assert wait(lambda: fake.last(f"conga/{N}/sidecar_connected") == "ON")
light(s); time.sleep(0.2)
assert json.loads(fake.last(f"conga/{N}/light") or '{"streaming": false}')["streaming"] is False
assert dark() in (None, "unknown")

# activo: light -> camera_dark con histéresis
robot.state.state = "cleaning"; robot.state.cleaning_room = 2
light(s, 958); assert wait(lambda: dark() == "ON")
assert json.loads(fake.last(f"conga/{N}/light"))["gain_min_30s"] == 958
assert json.loads(fake.last(f"conga/{N}/light"))["streaming"] is True
light(s, 700); time.sleep(0.15); assert dark() == "ON"                 # hold
light(s, 400); assert wait(lambda: dark() == "OFF")
light(s, 700); time.sleep(0.15); assert dark() == "OFF"                # hold
light(s, 960, age=30); assert wait(lambda: dark() == "unknown")        # muestra vieja
assert json.loads(fake.last(f"conga/{N}/light"))["streaming"] is False
# basura / tipo desconocido / JSON inválido: ignorados, la conexión sigue
wsend(s, None, raw=b"{no json"); wsend(s, {"t": "otra"}); wsend(s, [1, 2]); wsend(s, None, raw=b"\xff\xfe")
light(s, 400); assert wait(lambda: dark() == "OFF")
# ping -> pong
wsend(s, None, op=9, raw=b"hi"); s.settimeout(2)
assert s.recv(16) == b"\x8a\x02hi"
# caducidad: sin light > 15 s -> unknown
fake_now[0] += 16; L.refresh()
assert dark() == "unknown" and json.loads(fake.last(f"conga/{N}/light"))["streaming"] is False
light(s, 400); assert wait(lambda: dark() == "OFF")
# robot activo pero estado 'returning' con light fresco sigue; al volver a base -> unknown
robot.state.state = "docked"; L.refresh()
assert dark() == "unknown"
robot.state.state = "cleaning"

# trama enorme (> 4 KiB): cierre
wsend(s, None, raw=b"x" * 5000); assert closed(s); s.close()
assert wait(lambda: fake.last(f"conga/{N}/sidecar_connected") == "OFF")
assert not any("SECRETTOKEN" in l for l in logs), "el token no debe salir en el log"

# trama sin máscara: cierre
s, resp = connect(); hello(s, "SN-REAL")
s.sendall(b"\x81\x02{}"); assert closed(s); s.close()

# sin SN aprendido: acepta y avisa una sola vez
robot.cfg = None
for _ in range(2):
    s, resp = connect(); hello(s, "lo-que-sea"); light(s, 400)
    assert wait(lambda: dark() == "OFF"); s.close()
assert sum("aún no conoce el SN" in l for l in logs) == 1
robot.cfg = Cfg()

# room_now_id junto a room_now
robot.state.state = "cleaning"; robot.state.cleaning_room = 2
br.publish_state()
assert fake.last(f"conga/{N}/room_now_id") == "2"
robot.state.state = "docked"; br.publish_state()
assert fake.last(f"conga/{N}/room_now_id") == ""

# --- 4. next_room por destino ---
robot.state.state = "cleaning"; robot.state.cleaning_room = 2
assert L.on_planner_target(500, 500) is False              # misma habitación: sin cambio
assert fake.last(f"conga/{N}/next_room") is None
assert L.on_planner_target(1500, 500) == 3                 # otra habitación
assert fake.last(f"conga/{N}/next_room") == "Salón"
assert fake.last(f"conga/{N}/next_room_id") == "3"
assert L.on_planner_target(500, 500) is False              # misma que la actual: no cambia next
assert fake.last(f"conga/{N}/next_room_id") == "3"
assert L.on_planner_target(5000, 5000) is False            # fuera de habitaciones: sin cambio
# llega a la habitación: se limpia
robot.state.cleaning_room = 3; br.publish_state()
assert fake.last(f"conga/{N}/next_room_id") == ""
assert fake.last(f"conga/{N}/next_room") == ""
# base -> vacío
assert L.on_planner_target(500, 500) == 2
assert fake.last(f"conga/{N}/next_room_id") == "2"
robot.state.state = "returning"
assert L.on_planner_target(100, 100) is None
assert fake.last(f"conga/{N}/next_room_id") == ""
# fin de limpieza: se limpia
robot.state.state = "cleaning"; robot.state.cleaning_room = 3
assert L.on_planner_target(500, 500) == 2
robot.state.state = "docked"; br.publish_state()
assert fake.last(f"conga/{N}/next_room_id") == ""
# destino con robot inactivo o ts viejo: ignorado
assert L.on_planner_target(500, 500) is False
robot.state.state = "cleaning"
assert L.on_planner_target(500, 500, ts=1.0) is False

# --- 4b. destino por websocket: un avistamiento basta; el mismo wall reenviado se ignora ---
s, resp = connect(); hello(s, "SN-REAL")
robot.state.state = "cleaning"; robot.state.cleaning_room = 2
L._set_next(None); L._tgt_wall = None; L._tgt_cand = None
t0 = fake_now[0]
target(s, t0 - 5, [3.0, -1.0]); assert wait(lambda: fake.last(f"conga/{N}/next_room_id") == "3")
L._set_next(None)
target(s, t0 - 5, [3.0, -1.0]); time.sleep(0.2)                         # mismo wall (reenvío): ignorado
assert fake.last(f"conga/{N}/next_room_id") == ""
target(s, t0 - 3, [3.0, -1.0]); assert wait(lambda: fake.last(f"conga/{N}/next_room_id") == "3")
target(s, t0 - 2, [1.0, -1.0]); time.sleep(0.2)                         # habitación actual: sin cambio
assert fake.last(f"conga/{N}/next_room_id") == "3"
target(s, t0 - 1, [0.1, -0.1]); assert wait(lambda: fake.last(f"conga/{N}/next_room_id") == "")  # base
robot.state.state = "docked"                                           # inactivo: ignorado
target(s, t0, [3.0, -1.0]); time.sleep(0.2)
assert fake.last(f"conga/{N}/next_room_id") == ""
s.close()
L.stop()

# --- 4c. en tránsito (cleaning_room 0) los waypoints de la habitación que se acaba de dejar no cuentan ---
robot.state.state = "cleaning"; robot.state.cleaning_room = 2; br.publish_state()      # en la 2
robot.state.cleaning_room = 0; br.publish_state()                                      # sale: tránsito
L._set_next(None); L._tgt_wall = None; L._tgt_cand = None
tt = L._clock()
def tg(wall, g): return L.on_target({"g": g, "wall": wall})
assert tg(tt - 4, [1.0, -1.0]) is False                   # waypoint en la 2 (la que deja)
assert tg(tt - 3, [1.0, -1.0]) is False and fake.last(f"conga/{N}/next_room_id") in (None, "")
assert tg(tt - 2, [3.0, -1.0]) == 3 and fake.last(f"conga/{N}/next_room_id") == "3"   # destino en la 3
robot.state.state = "docked"; br.publish_state()          # fin: se olvida la última habitación
assert L._last_room is None

# --- 4d. habitaciones ya visitadas no son "la siguiente"; entrar en otra distinta limpia el anuncio ---
robot.state.state = "cleaning"; robot.state.cleaning_room = 0; br.publish_state()
robot.state.state = "docked"; br.publish_state()                     # reinicia visited
robot.state.state = "cleaning"; robot.state.cleaning_room = 3; br.publish_state()
robot.state.cleaning_room = 0; br.publish_state()
L._set_next(None); L._tgt_wall = None; L._tgt_cand = None
t4 = L._clock()
robot.state.cleaning_room = 2; br.publish_state()                    # visitó 3 y ahora 2
robot.state.cleaning_room = 0; br.publish_state()
assert L.on_target({"g": [1.0, -1.0], "wall": t4 - 5}) is False      # destino en la 2: la que acaba de dejar
assert L.on_target({"g": [1.0, -1.0], "wall": t4 - 4}) is False
assert fake.last(f"conga/{N}/next_room_id") in (None, "")
assert L.on_target({"g": [3.0, -1.0], "wall": t4 - 3}) == 3          # la 3 ya visitada pero de PASO: next_room = 3
assert fake.last(f"conga/{N}/next_room_id") == "3"
robot.state.cleaning_room = 2; br.publish_state()                    # entra en OTRA (la 2), no en la 3
assert fake.last(f"conga/{N}/next_room_id") == ""
robot.state.state = "docked"; br.publish_state()

# --- 4e. la puerta: el destino cae en el lado de la habitación actual; se mira 0,7 m más allá ---
robot.state.state = "cleaning"; robot.state.cleaning_room = 2; br.publish_state()
L._set_next(None); L._tgt_wall = None; L._tgt_cand = None; L._visited = {2}
t5 = L._clock()
def tg2(wall, g, s_): return L.on_target({"g": g, "wall": wall, "s": s_})
assert tg2(t5 - 6, [1.0, -1.0], [0.5, -1.0]) is False        # waypoint dentro de la 2: la sonda sigue en la 2
assert tg2(t5 - 5, [1.0, -1.0], [0.4, -1.0]) is False
assert fake.last(f"conga/{N}/next_room_id") in (None, "")
assert tg2(t5 - 4, [1.8, -1.0], [1.0, -1.0]) == 3             # puerta en la 2 mirando a la 3: next_room = 3
assert fake.last(f"conga/{N}/next_room_id") == "3"
assert L._door_probe([1.0, -1.0], None) == [1.0, -1.0]        # sin s: g
assert L._door_probe([1.0, -1.0], [1.0, -1.05]) == [1.0, -1.0]  # robot casi encima: g
# robot en la 2 limpia una zona pendiente junto a una puerta: next_room falso se retira con dos destinos dentro de la 2
robot.state.cleaning_room = 2; br.publish_state()
L._set_next(3); L._tgt_wall = None; L._tgt_cand = None
t6 = L._clock()
assert tg2(t6 - 4, [1.0, -1.0], [0.5, -1.0]) is False and fake.last(f"conga/{N}/next_room_id") == "3"   # 1º dentro: aún no
assert tg2(t6 - 3, [0.9, -1.0], [0.4, -1.0]) is None and fake.last(f"conga/{N}/next_room_id") == ""     # 2º dentro: se retira
robot.state.state = "docked"; br.publish_state()

# --- 4f. puerta por distancia (locate_near) y dos avistamientos en 30 s, no necesariamente seguidos ---
def _near(x, y, exclude=None, max_m=0.4):
    return (3, 0.3) if 1.4 < x < 1.6 and exclude != 3 else None   # pared-puerta de la 2 a la 3 en x = 1,5
robot.locate_near = _near
robot.state.state = "cleaning"; robot.state.cleaning_room = 2; br.publish_state()
L._set_next(None); L._tgt_wall = None; L._tgt_cand = None; L._sights = {}
t7 = L._clock()
assert tg(t7 - 20, [1.5, -1.0]) == 3                        # una puerta (<= 0,40 m de la 3): basta un avistamiento
assert fake.last(f"conga/{N}/next_room_id") == "3"
assert tg(t7 - 5, [0.5, -1.0]) is False and fake.last(f"conga/{N}/next_room_id") == "3"   # 1º dentro: aún no
assert tg(t7 - 4, [0.4, -1.0]) is None and fake.last(f"conga/{N}/next_room_id") == ""     # 2º dentro: se retira
del robot.locate_near
robot.state.state = "docked"; br.publish_state()

# --- 4g. limpieza de UNA habitación: el robot no informa cleaning_roomId; room_now_id sigue a room_now ---
import time as _t
robot.planned_rooms = (_t.time(), [2])
robot.state.state = "cleaning"; robot.state.cleaning_room = 0; br.publish_state()
assert L.current_room_id() == 2 and fake.last(f"conga/{N}/room_now_id") == "2"
robot.planned_rooms = (_t.time(), [2, 3])                           # varias: no se sabe cuál
br.publish_state()
assert L.current_room_id() is None and fake.last(f"conga/{N}/room_now_id") == ""
robot.planned_rooms = (_t.time(), [2])
robot.locate_robot = lambda: None                                   # sale de la base / en tránsito: NO está en la 2
br.publish_state(); assert L.current_room_id() is None and fake.last(f"conga/{N}/room_now_id") == ""
robot.locate_robot = lambda: 3                                      # su pose cae en la 3, no en la pedida
br.publish_state(); assert L.current_room_id() == 3 and fake.last(f"conga/{N}/room_now_id") == "3"
robot.locate_robot = lambda: 2
br.publish_state(); assert L.current_room_id() == 2
del robot.locate_robot
del robot.planned_rooms

# --- 4h. volviendo a la base: room_now_id sigue la pose (para apagar la sala que se deja y encender la que se cruza a oscuras) ---
robot.state.state = "returning"; robot.state.cleaning_room = 0
robot.locate_robot = lambda: 3
br.publish_state(); assert L.current_room_id() == 3 and fake.last(f"conga/{N}/room_now_id") == "3"
robot.locate_robot = lambda: None                                   # en la base / tránsito
br.publish_state(); assert L.current_room_id() is None and fake.last(f"conga/{N}/room_now_id") == ""
robot.state.cleaning_room = 2; br.publish_state(); assert L.current_room_id() == 2   # si el robot informa la habitación, esa
robot.state.cleaning_room = 0
del robot.locate_robot
robot.state.state = "docked"; br.publish_state()

# --- 5. descubrimiento + retirada ---
br.publish_discovery()
cfg = {t: json.loads(p) for t, p, _ in fake.pubs if t.endswith("/config") and p}
for obj in ("room_now_id", "next_room", "next_room_id", "light", "sidecar_connected"):
    assert any(t.endswith(f"_{obj}/config") for t in cfg), obj
cd = [c for t, c in cfg.items() if t.endswith("_camera_dark/config")][0]
assert cd["state_topic"] == f"conga/{N}/camera_dark" and cd["payload_on"] == "ON"
br._clear_discovery("conga_old")
cleared = {t for t, p, _ in fake.pubs if t.endswith("/config") and not p}
assert "homeassistant/binary_sensor/conga_old_camera_dark/config" in cleared
print("test_room_lights OK")
