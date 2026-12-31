"""Luces de habitación mientras el robot limpia (notes/78 del repo conga-firmware-re, interfaz I3).

CA solo PUBLICA datos para Home Assistant; las decisiones de encender/apagar son de HA.
  conga/<node>/light            JSON {streaming, age_s, gain_now, gain_min_30s, gain_min_120s}
  conga/<node>/camera_dark      ON | OFF | unknown (histéresis: OFF < 600, ON >= 750, entre medias se mantiene)
  conga/<node>/room_now_id      id de la habitación actual ('' si ninguna), junto a room_now (nombre)
  conga/<node>/next_room        nombre de la PRÓXIMA habitación ('' si ninguna)
  conga/<node>/next_room_id     id de la próxima habitación ('' si ninguna)

  conga/<node>/sidecar_connected  ON | OFF (hay un cliente del robot conectado al websocket)

La cámara/planificador del robot EMPUJAN sus datos a CA (ya no hay sondeo HTTP). CA ofrece un
websocket plano (sin TLS) en 0.0.0.0:SIDECAR_PORT (def. 9091), ruta /sidecar:
  - Cabecera de la subida HTTP: `Authorization: Bearer <CAMSTREAM_TOKEN>`; si falta o no coincide
    -> HTTP 401 y cierre. Sin CAMSTREAM_TOKEN el servidor no arranca. El token nunca se registra.
  - Primer mensaje: {"t":"hello","sn":"<serie del robot>","v":1}. Si CA ya conoce el SN de la
    identidad del robot y no coincide -> cierre (1008). Si aún no lo conoce, acepta y avisa una vez.
  - {"t":"light","ts":ms,"seq":N,"exp":int,"gain":int,"gain_min_30s":int|null,"gain_min_120s":int|null,
     "gain_max_30s":int|null,"age_s":float}  cada 5 s -> light + camera_dark (misma histéresis).
  - {"t":"target","ts":ms,"seq":N,"wall":epoch_s,"g":[x,y],"s":[x,y]}  al cambiar el destino (y al
    reconectar) -> next_room (un destino en otra habitación debe verse con DOS `wall` distintos).
  - "t" desconocida o JSON inválido: se ignora. Trama > 4 KiB: cierre (1009). Las tramas del cliente
    van enmascaradas (RFC 6455); CA responde a ping con pong.
  - Cada mensaje aceptado se sella con el contexto de CA (estado, habitación actual) y la hora de
    recepción de CA. Sin mensaje `light` en > 15 s: streaming False / camera_dark unknown.
  - Solo se actúa con el robot activo (limpiando, volviendo o en pausa).
report_data del robot no trae id de tarea ni marca de tiempo: el sello es hora de recepción + estado
+ cleaning_roomId.

Entrada del destino del planificador (el transporte que la alimenta NO es de este módulo):
    mqtt.lights.on_planner_target(x, y, ts=None, frame="pose")
`frame` como RobEyeRobot.locate(): 'pose' (x1,y1 crudos de get/rob_pose; por defecto), 'area' (y ya
invertida, marco de las áreas del mapa) o 'm' (metros del mapa de CA). Es thread-safe.
"""
from __future__ import annotations
import json
import base64
import hashlib
import hmac
import socket
import struct
import threading
import time

from backend.i18n import t
from conga_core import ws

ACTIVE_STATES = ("cleaning", "mapping", "returning", "paused")
DARK_MIN_GAIN = 750        # >= esto: oscuro (ON). 2026-12-27: sala oscura real 787-960, claras <= 476
LIT_MAX_GAIN = 600         # <  esto: iluminado (OFF)
FRESH_S = 15.0             # edad máxima de la muestra para fiarse
MAX_FRAME = 4096          # tramas del robot mayores se rechazan
HANDSHAKE_S = 5.0
IDLE_S = 30.0              # sin ninguna trama (ni ping) en este tiempo -> se cierra
DEFAULT_PORT = 9091
WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
DOOR_PROBE_M = 0.7         # el destino del planificador es la PUERTA de la siguiente: se mira 0,7 m más allá
DOOR_NEAR_M = 0.40          # una puerta: la habitación de al lado tiene celdas a <= 0,40 m del destino (reales 0,25-0,35; no-puerta >= 0,45)
SIGHTINGS_NEEDED = 1        # avistamientos de una puerta (<= DOOR_NEAR_M) para anunciar; el límite de distancia ya filtra los que no lo son
SIGHTING_WINDOW_S = 30.0    # ventana de avistamientos
TARGET_MAX_AGE_S = 120.0   # un destino más viejo que esto se ignora


def dark_state(prev, gain_min, streaming, age_s):
    """Histéresis de camera_dark. Devuelve 'ON' | 'OFF' | 'unknown'."""
    if not streaming or age_s is None or age_s >= FRESH_S or gain_min is None:
        return "unknown"
    if gain_min < LIT_MAX_GAIN:
        return "OFF"
    if gain_min >= DARK_MIN_GAIN:
        return "ON"
    return prev if prev in ("ON", "OFF") else "unknown"


class RoomLights:
    def __init__(self, mqtt, env, clock=time.time):
        self.m = mqtt
        self._token = env("CAMSTREAM_TOKEN", "") or ""
        try:
            self._port = int(env("SIDECAR_PORT", str(DEFAULT_PORT)))
        except (TypeError, ValueError):
            self._port = DEFAULT_PORT
        self.port = None             # puerto real una vez escuchando
        self._tgt_wall = None        # wall del último destino ya visto
        self._tgt_cand = None        # (id de habitación, wall) pendiente de confirmar
        self._sights = {}            # id de habitación -> walls de destinos recientes que apuntan a ella
        self._last_room = None       # última habitación en la que estuvo: sus waypoints no son 'la siguiente'
        self._visited = set()        # habitaciones en las que ha entrado (informativo): una ya visitada SÍ puede ser 'la siguiente' si es de paso
        self._clock = clock
        self._lock = threading.RLock()
        self._dark = "unknown"
        self._light_sig = None
        self._next = None            # id de CA de la próxima habitación
        self._stop = threading.Event()
        self._thread = None
        self._srv = None
        self._conn = None            # socket del cliente actual
        self._connected = None       # último valor publicado de sidecar_connected
        self._last_light_rx = None   # hora de recepción del último light aceptado
        self._last_light = None      # (datos, sello)
        self._last_target = None     # (datos, sello)
        self._sn_warned = False
        self._err_logged = False

    # ---------------- ciclo de vida ----------------
    def start(self):
        if self._thread or not self._token:
            return
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", self._port))
            s.listen(2)
        except OSError as e:
            self.m.log(f"[luces] no puedo abrir el websocket del sidecar ({type(e).__name__})")
            return
        self._srv = s
        self.port = s.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True, name="room-lights")
        self._thread.start()
        threading.Thread(target=self._watchdog, daemon=True, name="room-lights-wd").start()
        self.m.log(f"[luces] sidecar websocket en 0.0.0.0:{self.port}/sidecar")

    def stop(self):
        self._stop.set()
        for sk in (self._srv, self._conn):
            try:
                if sk:
                    sk.close()
            except Exception:
                pass

    def _log_once(self, msg):
        if not self._err_logged:
            self._err_logged = True
            self.m.log(msg)

    def _watchdog(self):
        """Caducidad: sin light fresco -> streaming False / unknown aunque el robot calle."""
        while not self._stop.wait(2.0):
            try:
                self.refresh()
            except Exception as e:
                self._log_once(f"[luces] error: {type(e).__name__}")

    def refresh(self):
        """Republica light/camera_dark con la frescura actual (idempotente)."""
        if not self.active() or self._last_light is None:
            self._publish_light(None)
            return
        data, _ctx = self._last_light
        if self._clock() - self._last_light_rx > FRESH_S:
            data = None
        self._publish_light(data)

    # ---------------- servidor websocket ----------------
    def _serve(self):
        while not self._stop.is_set():
            try:
                raw, _addr = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(raw,), daemon=True).start()

    def _handshake(self, sock):
        """Subida HTTP -> websocket. True si autenticada; si no, responde y devuelve False."""
        sock.settimeout(HANDSHAKE_S)
        head = ws.recv_http_headers(sock)
        if len(head) > 8192 or b"\r\n\r\n" not in head:
            return False
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        hdr = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdr[k.strip().lower()] = v.strip()
        if len(parts) < 2 or parts[0] != "GET" or parts[1].split("?")[0] != "/sidecar" \
                or "websocket" not in hdr.get("upgrade", "").lower() or not hdr.get("sec-websocket-key"):
            sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            return False
        want = "Bearer " + self._token
        if not hmac.compare_digest(hdr.get("authorization", "").encode(), want.encode()):
            sock.sendall(b"HTTP/1.1 401 Unauthorized\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            return False
        acc = base64.b64encode(hashlib.sha1(hdr["sec-websocket-key"].encode() + WS_GUID).digest())
        sock.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")
        return True

    def _read_frame(self, sock):
        """(opcode, payload) | (None, None) al cerrar; lanza ValueError con un código WS si es inválida."""
        h = ws.recv_exact(sock, 2)
        if not h or len(h) < 2:
            return None, None
        op, masked, ln = h[0] & 0x0f, bool(h[1] & 0x80), h[1] & 0x7f
        if not (h[0] & 0x80) or op == 0:
            raise ValueError(1003)           # sin fragmentación
        if not masked:
            raise ValueError(1002)
        if ln == 126:
            e = ws.recv_exact(sock, 2)
            ln = struct.unpack(">H", e)[0] if e and len(e) == 2 else MAX_FRAME + 1
        elif ln == 127:
            ln = MAX_FRAME + 1
        if ln > MAX_FRAME:
            raise ValueError(1009)
        mk = ws.recv_exact(sock, 4)
        pl = ws.recv_exact(sock, ln) if ln else b""
        if mk is None or (ln and (pl is None or len(pl) < ln)):
            return None, None
        return op, bytes(b ^ mk[i % 4] for i, b in enumerate(pl or b""))

    def _close(self, sock, code):
        try:
            ws.send(sock, struct.pack(">H", code), opcode=0x8)
        except Exception:
            pass

    def _handle(self, sock):
        try:
            if not self._handshake(sock):
                sock.close()
                return
        except Exception:
            sock.close()
            return
        sock.settimeout(IDLE_S)
        with self._lock:
            old, self._conn = self._conn, sock
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        self._set_connected(True)
        hello = False
        seq_l = seq_t = -1
        try:
            while not self._stop.is_set():
                try:
                    op, pl = self._read_frame(sock)
                except ValueError as e:
                    self._close(sock, int(str(e)))
                    break
                if op is None or op == 0x8:
                    break
                if op == 0x9:
                    ws.send(sock, pl, opcode=0xA)
                    continue
                if op != 0x1:
                    continue
                try:
                    msg = json.loads(pl.decode("utf-8"))
                except Exception:
                    continue                          # basura: ignorada
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("t")
                if not hello:
                    if kind != "hello" or not self._sn_ok(msg.get("sn")):
                        self._close(sock, 1008)
                        break
                    hello = True
                    continue
                seq = msg.get("seq")
                if kind == "light":
                    if isinstance(seq, int):
                        if seq <= seq_l:
                            continue
                        seq_l = seq
                    self.on_light(msg)
                elif kind == "target":
                    if isinstance(seq, int):
                        if seq <= seq_t:
                            continue
                        seq_t = seq
                    self.on_target(msg)
        except Exception:
            pass
        finally:
            with self._lock:
                mine = self._conn is sock
                if mine:
                    self._conn = None
            try:
                sock.close()
            except Exception:
                pass
            if mine:
                self._set_connected(False)
                self.refresh()

    def _sn_ok(self, sn):
        cfg = getattr(self.m.robot, "cfg", None)
        known = getattr(cfg, "sn", None) if getattr(cfg, "configured", False) else None
        if not known:
            if not self._sn_warned:
                self._sn_warned = True
                self.m.log("[luces] sidecar: CA aún no conoce el SN del robot; acepto el hello sin comprobarlo")
            return True
        return isinstance(sn, str) and hmac.compare_digest(sn.encode(), str(known).encode())

    def _set_connected(self, on):
        v = "ON" if on else "OFF"
        if v != self._connected:
            self._connected = v
            self.m._pub(f"conga/{self.m.node}/sidecar_connected", v)

    # ---------------- mensajes aceptados ----------------
    def active(self) -> bool:
        return getattr(self.m.robot.state, "state", None) in ACTIVE_STATES

    def _stamp(self):
        s = self.m.robot.state
        return {"rx": self._clock(), "state": getattr(s, "state", None),
                "room": getattr(s, "cleaning_room", None) or None, "task": None}

    def on_light(self, msg):
        ctx = self._stamp()
        if not self.active():
            self._publish_light(None)
            return False
        age = msg.get("age_s")
        if not isinstance(age, (int, float)) or isinstance(age, bool):
            return False
        data = {"age_s": age, "gain_now": msg.get("gain"),
                "gain_min_30s": msg.get("gain_min_30s"), "gain_min_120s": msg.get("gain_min_120s")}
        with self._lock:
            self._last_light, self._last_light_rx = (data, ctx), ctx["rx"]
        self._publish_light(data)
        return True

    def on_target(self, msg):
        ctx = self._stamp()
        if not self.active():
            return False
        g, wall = msg.get("g"), msg.get("wall")
        if (not isinstance(g, list) or len(g) != 2 or wall is None
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in g)
                or not isinstance(wall, (int, float))):
            return False
        sp = msg.get("s")
        if not (isinstance(sp, list) and len(sp) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in sp)):
            sp = None
        self._last_target = ({"g": g, "wall": wall}, ctx)
        return self._apply_target(g, wall, sp)

    @staticmethod
    def _door_probe(g, s):
        """Punto DOOR_PROBE_M más allá del destino g siguiendo el rumbo robot (s) -> g. El destino del
        planificador es la puerta de la habitación siguiente y cae en el lado de la actual (2026-12-27:
        6 de 6 saltos reales acertados a 0,8 m). Sin s utilizable se devuelve g."""
        if not s:
            return g
        dx, dy = g[0] - s[0], g[1] - s[1]
        n = (dx * dx + dy * dy) ** 0.5
        if n < 0.15:
            return g
        return [g[0] + dx / n * DOOR_PROBE_M, g[1] + dy / n * DOOR_PROBE_M]

    def _apply_target(self, g, wall, s=None):
        """Destino del planificador (metros) -> on_planner_target.
        Un destino nuevo (wall distinto) que cae en otra habitación debe verse DOS veces seguidas
        (dos llamadas de ruta) en la misma habitación antes de fijar next_room; la base vacía al instante."""
        if wall == self._tgt_wall:
            return False
        self._tgt_wall = wall
        locate = getattr(self.m.robot, "locate", None)
        if locate is None:
            self._log_once("[luces] este backend no tiene locate(): next_room desactivado")
            return False
        kind, rid = locate(g[0], g[1], "m")
        if kind == "dock":
            self._tgt_cand = None
            self._sights = {}
            return self.on_planner_target(g[0], g[1], ts=wall, frame="m")
        own = rid if kind == "room" else None
        cur = self.current_room_id()
        # La puerta: el destino cae pegado a la habitación de al lado (el robot la cruza). Sin locate_near
        # (otro backend) se usa la sonda por el rumbo.
        cand, door = own, None
        near = getattr(self.m.robot, "locate_near", None)
        if near is not None:
            hit = near(g[0], g[1], own, DOOR_NEAR_M)
            door = hit[0] if hit else None
        else:
            pr = self._door_probe(g, s)
            if pr is not g:
                pk, prid = locate(pr[0], pr[1], "m")
                door = prid if pk == "room" and prid != own else None
        if door is not None:
            cand = door
        if cand is None:
            self._tgt_cand = None
            return False
        if cand == cur and own == cur:
            # Trabajo dentro de la habitación actual (zonas sin limpiar): no es un cambio de habitación. Si había una
            # anunciada y el robot sigue dos destinos seguidos dentro de la actual, era falsa.
            if self._next is not None:
                if self._tgt_cand == ("cur", cur):
                    self._tgt_cand = None
                    with self._lock:
                        self._set_next(None)
                    return None
                self._tgt_cand = ("cur", cur)
            else:
                self._tgt_cand = None
            return False
        self._tgt_cand = None
        if cand == cur or cand == self._last_room:       # la actual o la que acaba de dejar: waypoint, no la siguiente
            return False
        ws = [w2 for w2 in self._sights.get(cand, []) if wall - w2 <= SIGHTING_WINDOW_S] + [wall]
        self._sights[cand] = ws
        if len(ws) >= SIGHTINGS_NEEDED:
            return self.on_planner_target(g[0], g[1], ts=wall, frame="m", room_id=cand)
        return False

    def _publish_light(self, data):
        with self._lock:
            if data is None:
                payload = {"streaming": False, "age_s": None, "gain_now": None,
                           "gain_min_30s": None, "gain_min_120s": None}
                gmin = None
            else:
                age = data.get("age_s")
                fresh = isinstance(age, (int, float)) and age < FRESH_S
                payload = {"streaming": bool(fresh), "age_s": age,
                           "gain_now": data.get("gain_now"),
                           "gain_min_30s": data.get("gain_min_30s"),
                           "gain_min_120s": data.get("gain_min_120s")}
                gmin = data.get("gain_min_30s")
            self._dark = dark_state(self._dark, gmin, payload["streaming"], payload["age_s"])
            sig = (json.dumps(payload, sort_keys=True), self._dark)
            if sig == self._light_sig:
                return
            self._light_sig = sig
            node = self.m.node
            self.m._pub(f"conga/{node}/light", json.dumps(payload))
            self.m._pub(f"conga/{node}/camera_dark", self._dark)

    # ---------------- habitación actual / próxima ----------------
    def current_room_id(self):
        f = getattr(self.m, "_current_room_id", None)
        if f is not None:                                # misma regla que room_now (limpieza de una sola habitación)
            return f() or None
        s = self.m.robot.state
        if s.state not in ("cleaning", "mapping", "paused", "returning"):
            return None
        return getattr(s, "cleaning_room", None) or None

    def on_state(self):
        """Llamar desde publish_state: room_now_id + limpieza de next_room."""
        cur = self.current_room_id()
        self.m._pub(f"conga/{self.m.node}/room_now_id", "" if cur is None else str(cur))
        with self._lock:
            if cur is not None:
                self._last_room = cur
                self._visited.add(cur)
            elif not self.active():
                self._last_room = None
                self._visited = set()
                self._sights = {}
            # entra en la anunciada, en OTRA distinta (la predicción falló) o termina la limpieza
            if self._next is not None and ((cur is not None and cur != 0) or not self.active()):
                self._set_next(None)

    def _room_name(self, rid):
        info = (self.m._rooms() or {}).get(rid) or (self.m._rooms() or {}).get(str(rid))
        return (info or {}).get("name") or f"{t(self.m._lang(), 'Habitación')} {rid}"

    def _set_next(self, rid):
        self._next = rid
        node = self.m.node
        self.m._pub(f"conga/{node}/next_room", "" if rid is None else self._room_name(rid))
        self.m._pub(f"conga/{node}/next_room_id", "" if rid is None else str(rid))

    def on_planner_target(self, x, y, ts=None, frame="pose", room_id=None):
        """Destino del planificador -> next_room. Reglas (I3): otra habitación -> next_room;
        la actual -> sin cambio; la base -> vacío; fuera de toda habitación -> sin cambio.
        Devuelve el id fijado, None si se vació, o False si no hubo cambio."""
        if not self.active():
            return False
        if ts is not None and self._clock() - float(ts) > TARGET_MAX_AGE_S:
            return False
        locate = getattr(self.m.robot, "locate", None)
        if locate is None:
            self._log_once("[luces] este backend no tiene locate(): next_room desactivado")
            return False
        kind, rid = locate(x, y, frame)
        if room_id is not None and kind != "dock":
            kind, rid = "room", room_id                  # la habitación de la puerta (puede no ser la del punto)
        with self._lock:
            if kind == "dock":
                if self._next is not None:
                    self._set_next(None)
                return None
            if kind != "room" or rid == self.current_room_id() or rid == self._last_room:
                return False
            if rid != self._next:
                self._set_next(rid)
            return rid

    # ---------------- descubrimiento ----------------
    def discovery(self):
        m, uid, node, lang = self.m, self.m.uid, self.m.node, self.m._lang()
        m._pub(f"conga/{node}/sidecar_connected", self._connected or "OFF")
        m._disc("sensor", f"{uid}_room_now_id", {
            "name": f"Conga {t(lang, 'Habitación actual (id)')}", "unique_id": f"{uid}_room_now_id",
            "state_topic": f"conga/{node}/room_now_id", "icon": "mdi:identifier"})
        m._disc("sensor", f"{uid}_next_room", {
            "name": f"Conga {t(lang, 'Próxima habitación')}", "unique_id": f"{uid}_next_room",
            "state_topic": f"conga/{node}/next_room", "icon": "mdi:home-import-outline"})
        m._disc("sensor", f"{uid}_next_room_id", {
            "name": f"Conga {t(lang, 'Próxima habitación (id)')}", "unique_id": f"{uid}_next_room_id",
            "state_topic": f"conga/{node}/next_room_id", "icon": "mdi:identifier"})
        m._disc("binary_sensor", f"{uid}_camera_dark", {
            "name": f"Conga {t(lang, 'Cámara a oscuras')}", "unique_id": f"{uid}_camera_dark",
            "state_topic": f"conga/{node}/camera_dark",
            "value_template": "{{ value if value in ['ON','OFF'] else 'None' }}",
            "payload_on": "ON", "payload_off": "OFF", "icon": "mdi:brightness-6"})
        m._disc("sensor", f"{uid}_light", {
            "name": f"Conga {t(lang, 'Luz de la cámara')}", "unique_id": f"{uid}_light",
            "state_topic": f"conga/{node}/light",
            "value_template": "{{ value_json.gain_min_30s if value_json.gain_min_30s is not none else 'unknown' }}",
            "json_attributes_topic": f"conga/{node}/light", "icon": "mdi:white-balance-sunny"})

        m._disc("binary_sensor", f"{uid}_sidecar_connected", {
            "name": f"Conga {t(lang, 'Sidecar del robot conectado')}", "unique_id": f"{uid}_sidecar_connected",
            "state_topic": f"conga/{node}/sidecar_connected", "payload_on": "ON", "payload_off": "OFF",
            "device_class": "connectivity", "entity_category": "diagnostic", "icon": "mdi:lan-connect"})

    @staticmethod
    def discovery_objects(uid):
        return [("sensor", f"{uid}_room_now_id"), ("sensor", f"{uid}_next_room"),
                ("sensor", f"{uid}_next_room_id"), ("binary_sensor", f"{uid}_camera_dark"),
                ("sensor", f"{uid}_light"), ("binary_sensor", f"{uid}_sidecar_connected")]
