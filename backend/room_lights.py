"""Luces de habitación mientras el robot limpia (notes/78 del repo conga-firmware-re, interfaz I3).

CA solo PUBLICA datos para Home Assistant; las decisiones de encender/apagar son de HA.
  conga/<node>/light            JSON {streaming, age_s, gain_now, gain_min_30s, gain_min_120s}
  conga/<node>/camera_dark      ON | OFF | unknown (histéresis: OFF < 900, ON >= 950, entre medias se mantiene)
  conga/<node>/room_now_id      id de la habitación actual ('' si ninguna), junto a room_now (nombre)
  conga/<node>/next_room        nombre de la PRÓXIMA habitación ('' si ninguna)
  conga/<node>/next_room_id     id de la próxima habitación ('' si ninguna)

El sondeo de camstream (GET {CAMSTREAM_URL}/light, cada 5 s) solo ocurre con el robot limpiando,
volviendo o en pausa. CAMSTREAM_URL (def. http://192.168.100.114:8090) y CAMSTREAM_TOKEN (Bearer;
nunca se registra en el log). Sin CAMSTREAM_TOKEN no se sondea y todo queda en unknown.

Entrada del destino del planificador (el transporte que la alimenta NO es de este módulo):
    mqtt.lights.on_planner_target(x, y, ts=None, frame="pose")
`frame` como RobEyeRobot.locate(): 'pose' (x1,y1 crudos de get/rob_pose; por defecto), 'area' (y ya
invertida, marco de las áreas del mapa) o 'm' (metros del mapa de CA). Es thread-safe.
"""
from __future__ import annotations
import json
import threading
import time
import urllib.request

from backend.i18n import t

ACTIVE_STATES = ("cleaning", "mapping", "returning", "paused")
DARK_MIN_GAIN = 950        # >= esto: oscuro (ON)
LIT_MAX_GAIN = 900         # <  esto: iluminado (OFF)
FRESH_S = 15.0             # edad máxima de la muestra para fiarse
POLL_S = 5.0
TARGET_MAX_AGE_S = 120.0   # un destino más viejo que esto se ignora
DEFAULT_URL = "http://192.168.100.114:8090"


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
    def __init__(self, mqtt, env, fetch=None, clock=time.time, fetch_target=None):
        self.m = mqtt
        self.url = (env("CAMSTREAM_URL", DEFAULT_URL) or DEFAULT_URL).rstrip("/")
        self._token = env("CAMSTREAM_TOKEN", "") or ""
        self._fetch = fetch or self._http_get
        self._fetch_target = fetch_target or self._http_get_target
        self._tgt_wall = None        # wall del último destino ya visto
        self._tgt_cand = None        # (id de habitación, wall) pendiente de confirmar
        self._clock = clock
        self._lock = threading.RLock()
        self._dark = "unknown"
        self._light_sig = None
        self._next = None            # id de CA de la próxima habitación
        self._stop = threading.Event()
        self._thread = None
        self._err_logged = False

    # ---------------- ciclo de vida ----------------
    def start(self):
        if self._thread or not self._token:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="room-lights")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.wait(POLL_S):
            try:
                self.poll_once()
            except Exception as e:                  # nunca romper el hilo; sin URL/token en el log
                self._log_once(f"[luces] error: {type(e).__name__}")

    def _log_once(self, msg):
        if not self._err_logged:
            self._err_logged = True
            self.m.log(msg)

    # ---------------- camstream ----------------
    def _http_get(self):
        req = urllib.request.Request(self.url + "/light",
                                     headers={"Authorization": f"Bearer {self._token}"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))

    def _http_get_target(self):
        req = urllib.request.Request(self.url + "/target",
                                     headers={"Authorization": f"Bearer {self._token}"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))

    def active(self) -> bool:
        return getattr(self.m.robot.state, "state", None) in ACTIVE_STATES

    def poll_once(self):
        """Un ciclo: sondea solo si el robot está activo; publica light + camera_dark."""
        if not self.active():
            self._publish_light(None)
            return
        try:
            data = self._fetch()
            self._err_logged = False
        except Exception as e:
            self._log_once(f"[luces] camstream no responde ({type(e).__name__})")
            data = None
        self._publish_light(data)
        self.poll_target()

    def poll_target(self):
        """Destino del planificador (camstream GET /target, metros) -> on_planner_target.
        Un destino nuevo (wall distinto) que cae en otra habitación debe verse DOS veces seguidas
        (dos llamadas de ruta) en la misma habitación antes de fijar next_room; la base vacía al instante."""
        try:
            d = self._fetch_target()
        except Exception as e:
            self._log_once(f"[luces] /target no responde ({type(e).__name__})")
            return False
        g, wall = (d or {}).get("g"), (d or {}).get("wall")
        if not g or wall is None or wall == self._tgt_wall:
            return False
        self._tgt_wall = wall
        locate = getattr(self.m.robot, "locate", None)
        if locate is None:
            return False
        kind, rid = locate(g[0], g[1], "m")
        if kind == "dock":
            self._tgt_cand = None
            return self.on_planner_target(g[0], g[1], ts=wall, frame="m")
        if kind != "room":
            self._tgt_cand = None
            return False
        if self._tgt_cand == rid:
            return self.on_planner_target(g[0], g[1], ts=wall, frame="m")
        self._tgt_cand = rid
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
        s = self.m.robot.state
        if s.state not in ("cleaning", "mapping", "paused"):
            return None
        return getattr(s, "cleaning_room", None) or None

    def on_state(self):
        """Llamar desde publish_state: room_now_id + limpieza de next_room."""
        cur = self.current_room_id()
        self.m._pub(f"conga/{self.m.node}/room_now_id", "" if cur is None else str(cur))
        with self._lock:
            if self._next is not None and (cur == self._next or not self.active()):
                self._set_next(None)

    def _room_name(self, rid):
        info = (self.m._rooms() or {}).get(rid) or (self.m._rooms() or {}).get(str(rid))
        return (info or {}).get("name") or f"{t(self.m._lang(), 'Habitación')} {rid}"

    def _set_next(self, rid):
        self._next = rid
        node = self.m.node
        self.m._pub(f"conga/{node}/next_room", "" if rid is None else self._room_name(rid))
        self.m._pub(f"conga/{node}/next_room_id", "" if rid is None else str(rid))

    def on_planner_target(self, x, y, ts=None, frame="pose"):
        """Destino del planificador -> next_room. Reglas (I3): otra habitación -> next_room;
        la actual -> sin cambio; la base -> vacío; fuera de toda habitación -> sin cambio.
        Devuelve el id fijado, None si se vació, o False si no hubo cambio."""
        if not self.active():
            return False
        if ts is not None and self._clock() - float(ts) > TARGET_MAX_AGE_S:
            return False
        locate = getattr(self.m.robot, "locate", None)
        if locate is None:
            return False
        kind, rid = locate(x, y, frame)
        with self._lock:
            if kind == "dock":
                if self._next is not None:
                    self._set_next(None)
                return None
            if kind != "room" or rid == self.current_room_id():
                return False
            if rid != self._next:
                self._set_next(rid)
            return rid

    # ---------------- descubrimiento ----------------
    def discovery(self):
        m, uid, node, lang = self.m, self.m.uid, self.m.node, self.m._lang()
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

    @staticmethod
    def discovery_objects(uid):
        return [("sensor", f"{uid}_room_now_id"), ("sensor", f"{uid}_next_room"),
                ("sensor", f"{uid}_next_room_id"), ("binary_sensor", f"{uid}_camera_dark"),
                ("sensor", f"{uid}_light")]
