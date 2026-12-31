"""RealRobot — servidor local que suplanta la nube de Cecotec para el Conga 8090.

Termina el TLS 1.2, hace el handshake WebSocket, responde login/heart-beat, recibe
report_data (→ estado) y envía comandos. Misma interfaz que MockRobot
(`.state`, `command(control)`, `tick()`), así el backend no distingue uno de otro.

Portado del puente MQTT probado (conga_mqtt_bridge.py), encapsulado en una clase.
"""
from __future__ import annotations
import base64
import hashlib
import json
import os
import socket
import ssl
import subprocess
import threading
import time

from . import ws
from . import commands as cmd
from . import map as cmap
from . import aiobjects as ai
from .config import WS_MAGIC, RobotConfig
from .state import RobotState, WARN_MESSAGES
from .framecap import FrameCapture
from . import notices as nt
from . import detections as det
from . import fastpose as fp


def _now_ms() -> str:
    return str(int(time.time() * 1000))


TRAIL_STORE_MAX = 10000          # puntos guardados de la traza (~500 m a 5 cm); al pasarse, 1 de cada 2


class RealRobot:
    def __init__(self, cfg: RobotConfig, logger=print):
        self.cfg = cfg
        self.state = RobotState()
        self.map = None                # último mapa decodificado (dict del frontend)
        self.map_empty = False         # el robot no tiene mapa (se han borrado todos)
        self.reconnected = False       # acaba de (re)conectar -> re-enviar zonas al cargar mapa
        self.pose = None               # última pose del robot {x, y, angle} (celda recortada)
        self.trail = []                # traza del recorrido de la limpieza actual: [x,y] en METROS
        self._trail_last = None        # último punto de la traza (para el umbral de movimiento)
        self._trail_k = 1              # multiplicador del paso mínimo: se dobla al submuestrear la traza,
                                       # para que los puntos nuevos tengan la misma densidad que los viejos
        self._trail_map = None         # map_head_id de la traza (reinicia al cambiar de mapa)
        self.trail_seq = []            # nº de secuencia de cada punto de `trail` (paralela, misma longitud):
                                       # contador de puntos añadidos en el run, sobrevive al submuestreo
        self._trail_n = 0              # puntos añadidos en el run (último seq)
        self._last_fault_log = 0        # último faultCode ya registrado en el log (para no repetir)
        self._save_notice_ts = 0.0     # último noticeSaveMap: el robot pide guardar un mapa nuevo (#17)
        self.orders = []               # horarios REALES guardados en el robot (getOrder6090)
        self.planned_rooms = (0.0, [])   # (hora, ids) de la última limpieza por habitación pedida
        self.rooms_meta = lambda: {}   # {room_id: {name,type,material}} (app.py lo enlaza al mapa)
        self._oneoff = None            # horario inmediato pendiente de borrar {orderid, ts, started}
        self._prefs = {}               # últimos set_preference enviados {ctrltype: valor}
        self.on_update = None          # callback opcional (estado -> push)
        self.on_map = None             # callback opcional (mapa -> push)
        self.on_pose = None            # callback opcional (solo pose -> push ligero)
        self.on_orders = None          # callback opcional (horarios del robot -> push)
        self.captured = {}             # identidad capturada de la nube (auto-provisión)
        self.on_provision = None       # callback cuando se captura la identidad completa
        # si ya hay identidad, NO auto-provisionar (evita que el modo cloud manual vuelva
        # a local): la auto-provisión es solo para el primer arranque sin configurar.
        self._provisioned = cfg.configured
        self.log = logger
        self.framecap = FrameCapture(os.environ.get("CA_FRAME_CAPTURE", "").strip().lower()
                                     in ("1", "true", "yes", "on"), log=logger)
        self.notices = nt.NoticeRing()  # avisos robot->CA (Track C); pref robot_notices, OFF por defecto
        self.detections = det.DetectionStore()   # detecciones de la IA por limpieza (nota 68); app.py le da ruta + run_fn
        self.notices.enabled = os.environ.get("CA_ROBOT_NOTICES", "").strip().lower() in ("1", "true", "yes", "on")
        # pose rápida (G3b): frames binarios syn_no_cache a ~1.3 Hz; se activa sola si llegan
        self.fast_pose = True          # pref `fast_pose`; sin frames rápidos nada cambia
        self.fast_pose_hz = 1.0        # máx. de pushes de pose por segundo (MQTT/UI)
        self.fast_trail_step = 0.05    # m mínimos entre puntos de la traza rápida
        self._fast = fp.FastPose()
        self._clock = time.monotonic
        self._fast_pub_t = 0.0         # último push de pose rápida
        self._fast_n0 = 0              # índice de trail donde empiezan los puntos rápidos
        self.link = getattr(cfg, "link_mode", "local")   # "local" | "cloud" (pasarela a la nube)
        self._sock = None
        self._cloud = None
        self._lock = threading.Lock()
        self._wlock = threading.Lock()   # serializa escrituras al socket del robot
        self._diag = {"quiet": 0, "info": 0}
        self._last_cells = None        # rejilla del último mapa emitido (para detectar cambios)
        self._last_zones = None        # firma de las zonas del último mapa (paredes virtuales)
        self._got_map = False          # ya llegó un mapa real del robot en esta sesión
        self.ai = ai.AiObjectStore()   # obstáculos de la IA + fotos (get_ai_object_img, frame tipo 5)
        self._ai_asm = ai.PhotoAssembler()
        self.ai_autofetch = True       # tras un aviso de obstáculo, pide su foto (máx. 2 intentos)

    # ---------------- interfaz común (como MockRobot) ----------------
    def start(self):
        self._ensure_certs()
        threading.Thread(target=self._serve, daemon=True).start()

    def command(self, control: dict) -> dict:
        """Envía un objeto `control` al robot (envuelto en to_bind)."""
        self._note_planned(control)
        if (control.get("control") == "setRoomClean" and control.get("ctrlValue") == 1
                and self.cfg.project_type in cmd.ROOMS_AS_ORDER and self.state.map_head_id):
            # el horario inmediato va sin agua, pero el 3890 parece comprobar su nivel de agua
            # GENERAL al arrancar (estado con waterlevel 12) y pide la mopa (522, #14): se pone a Off
            if self._prefs.get(2) != cmd.WATER["Off"]:
                self.command(cmd.water("Off"))
                self.log("  [robot] agua general a Off antes de limpiar habitaciones (sin mopa)")
            control = cmd.immediate_order(control.get("roomsID") or [], self.state.map_head_id,
                                          self.rooms_meta(), self.cfg.project_type)
            self._oneoff = {"orderid": control["order"]["orderid"], "ts": time.time(), "started": False}
            self._remember_oneoff(control["order"]["orderid"], True)
            self.log("  [robot] este modelo limpia habitaciones con un horario inmediato (como su app)")
        elif (control.get("control") == "setRoomClean" and control.get("ctrlValue") == 1
                and self.cfg.project_type in cmd.ROOMS_AS_PLAN and self.state.map_head_id):
            p = self._prefs
            control = cmd.run_plan(control.get("roomsID") or [], self.state.map_head_id,
                                   self.rooms_meta(), bool(control.get("clean_type")),
                                   p.get(1, 2), p.get(2, 10), p.get(15, 0), self.cfg.project_type)
            self.log("  [robot] este modelo limpia habitaciones ejecutando un plan (como su app)")
        elif control.get("control") == "set_preference":
            self._prefs[control.get("ctrltype")] = control.get("value")
        elif (control.get("control") == "set_mode" and control.get("type") == 2
                and control.get("value") in (1, 2) and self.state.work_mode in cmd.MODE_TYPE):
            # pausar/reanudar (cmd.pause/resume, tipo 2 genérico) -> el tipo del modo en curso, como la
            # app oficial; con el 2 fijo, reanudar una global o por zonas arrancaba un fregado
            control = dict(control, type=cmd.mode_type_for(self.state.work_mode))
        with self._lock:
            sock = self._sock
        if not sock:
            return {"ok": False, "error": "robot no conectado"}
        msg = {"tag": "sweeper-transmit/to_bind", "content": json.dumps(control)}
        try:
            with self._wlock:
                ws.send(sock, json.dumps(msg))
            self.log(f"  --> robot: {control.get('control')}")
            return {"result": 0}
        except Exception as e:
            self.log(f"  [!] error enviando al robot: {e}")
            return {"ok": False, "error": str(e)}

    # el robot repite noticeSaveMap cada ~5 s mientras tiene un mapa nuevo sin guardar (#17)
    SAVE_NOTICE_TIMEOUT_S = 30

    def tick(self) -> RobotState:
        # el estado real llega por report_data; aquí solo caduca el aviso de mapa pendiente
        if self.state.pending_map and time.time() - self._save_notice_ts > self.SAVE_NOTICE_TIMEOUT_S:
            self.state.pending_map = False
            self._notify()
        self._cleanup_oneoff()
        return self.state

    ONEOFF_START_TIMEOUT_S = 300

    def _note_planned(self, control: dict):
        """Apunta qué habitaciones se han pedido limpiar (desde CA, HA o la app oficial). Algunos
        modelos (3890 Ultra, #30) no informan cleaning_roomId: sin esto la actividad guardaba la
        limpieza como «toda la casa» y el sensor de habitación actual no cambiaba."""
        c = control.get("control")
        ids = []
        if c == "setRoomClean" and control.get("ctrlValue") == 1:
            ids = control.get("roomsID") or []
        elif c == "setRoomCleanPlan":
            ids = [r.get("room_id") for r in ((control.get("order") or {}).get("roomPer") or [])]
        ids = [int(i) for i in ids if i is not None]
        if ids:
            self.planned_rooms = (time.time(), ids)

    # horarios inmediatos que ha creado CA (ROOMS_AS_ORDER), apuntados en disco: si CA se reinicia
    # antes de retirarlos, se quedaban en el robot y podían repetirse cada semana (#30). Solo se
    # borran los apuntados aquí, nunca un horario del usuario.
    ONEOFF_FILE = "oneoff_orders.json"

    def _oneoff_path(self):
        return os.path.join(os.environ.get("DATA_DIR", "."), self.ONEOFF_FILE)

    def _remember_oneoff(self, orderid, add: bool):
        try:
            try:
                with open(self._oneoff_path(), encoding="utf-8") as f:
                    ids = set(json.load(f))
            except (OSError, ValueError):
                ids = set()
            (ids.add if add else ids.discard)(int(orderid))
            with open(self._oneoff_path(), "w", encoding="utf-8") as f:
                json.dump(sorted(ids), f)
        except Exception as e:
            self.log(f"  [robot] no se pudo apuntar el horario inmediato: {e}")

    def _purge_stale_oneoffs(self):
        try:
            with open(self._oneoff_path(), encoding="utf-8") as f:
                ids = set(json.load(f))
        except (OSError, ValueError):
            return
        current = (self._oneoff or {}).get("orderid")
        for o in self.orders:
            oid = o.get("orderid")
            if oid in ids and oid != current and not o.get("repeat"):
                self.log(f"  [robot] retiro un horario inmediato que quedó de antes ({oid})")
                self.command(cmd.delete_order(oid))
                self._remember_oneoff(oid, False)

    def _cleanup_oneoff(self):
        """Borra el horario inmediato cuando la limpieza termina (o si no arrancó en 5 min), para
        que no se quede en la lista ni se repita."""
        o = self._oneoff
        if not o:
            return
        st = self.state.state
        if st in ("cleaning", "paused", "returning"):
            o["started"] = True
            return
        if o["started"] or time.time() - o["ts"] > self.ONEOFF_START_TIMEOUT_S:
            if not o["started"]:
                self.log("  [robot] la limpieza por habitaciones no arrancó en 5 min; se retira el horario")
            self._oneoff = None
            self.command(cmd.delete_order(o["orderid"]))
            self._remember_oneoff(o["orderid"], False)

    # ---------------- servidor ----------------
    def _ensure_certs(self):
        cp, kp = self.cfg.cert_path, self.cfg.key_path
        if os.path.exists(cp) and os.path.exists(kp) and self._cert_has_san(cp):
            return
        self.log(f"[cert] generando certificados autofirmados (con SAN) en {cp}/{kp}...")
        # El robot VALIDA el hostname del certificado al conectar por TLS a CADA servicio:
        # control (tcp-cecotec), OTA (cecotec-ota/eu-ota) e historial (web-eu/web-cecotec).
        # Con un cert de solo CN=tcp-cecotec, el robot ACEPTA el control pero RECHAZA el OTA
        # (hostname distinto) y se queda en bucle sin poder arrancar. El SAN con comodines
        # cubre todos los subdominios de Cecotec, así el mismo cert vale para todo.
        san = ("subjectAltName=DNS:tcp-cecotec.3irobotix.net,DNS:web-eu.3irobotix.net,"
               "DNS:cecotec-ota.3irobotix.net,DNS:eu-ota.3irobotix.net,"
               "DNS:web-cecotec.3irobotix.net,DNS:*.3irobotix.net,DNS:*.3irobotics.net")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                        "-keyout", kp, "-out", cp, "-days", "3650", "-nodes",
                        "-subj", "/CN=tcp-cecotec.3irobotix.net", "-addext", san],
                       check=True, capture_output=True)

    def _cert_has_san(self, cp):
        """True si el cert ya trae el SAN de Cecotec. Sirve para no regenerar en cada
        arranque, pero SÍ actualizar un cert antiguo que solo tenía CN=tcp-cecotec (sin SAN),
        que hacía que el robot no completara el OTA."""
        try:
            r = subprocess.run(["openssl", "x509", "-in", cp, "-noout", "-ext",
                                "subjectAltName"], capture_output=True, text=True)
            return "3irobotix" in (r.stdout or "")
        except Exception:
            return True    # si no puedo comprobarlo, no regenero (no rompo un cert válido)

    def _serve(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=self.cfg.cert_path, keyfile=self.cfg.key_path)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            ctx.set_ciphers("ALL:@SECLEVEL=0")
        except Exception:
            pass
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", self.cfg.listen_port))
        s.listen(5)
        self.log(f"[robot] servidor escuchando en 0.0.0.0:{self.cfg.listen_port}")
        while True:
            raw, addr = s.accept()
            self.log(f"[robot] conexión desde {addr[0]}")
            try:
                tls = ctx.wrap_socket(raw, server_side=True)
            except Exception as e:
                self.log(f"  [robot] TLS error: {e}")
                raw.close()
                continue
            threading.Thread(target=self._handle_conn, args=(tls,), daemon=True).start()

    def _handle_conn(self, tls):
        try:
            if not self._handshake(tls):
                tls.close()
                return
            self.log("  [robot] conectado")
            self._diag = {"quiet": 0, "info": 0}
            self._got_map = False
            self._last_zones = None
            self.reconnected = True   # tras (re)conectar, CA re-envía las zonas (se pierden al reiniciar)
            if self.link == "cloud":
                cloud = None
                try:
                    cloud = self._connect_cloud()
                except Exception as e:
                    self.log(f"  [cloud] nube no accesible ({e}); sigo en LOCAL esta sesión")
                if cloud:
                    self._relay_cloud(tls, cloud)   # bloquea hasta cerrar; la app oficial funciona
                    return
                if not self.cfg.configured:
                    # sin identidad real NO se puede hacer de nube: el login iría con el DID de
                    # ejemplo y el robot lo guarda pisando el suyo (#14). Se corta y reintentará.
                    self.log("  [cloud] sin nube y sin identidad del robot: corto la conexión "
                             "(no se responde con una identidad de ejemplo)")
                    try:
                        tls.close()
                    except Exception:
                        pass
                    return
                # si la nube falla, cae al impersonador local (abajo)
            with self._lock:
                self._sock = tls
            while True:
                opcode, payload = ws.read_frame(tls)
                if opcode is None or opcode == 0x8:
                    self.log("  [robot] desconectado")
                    break
                if opcode == 0x9:                       # ping -> pong
                    ws.send(tls, payload or b"", opcode=0xA)
                    continue
                if payload:
                    self._handle_msg(tls, payload)
        except Exception as e:
            self.log(f"  [robot] error: {e}")
        finally:
            with self._lock:
                if self._sock is tls:
                    self._sock = None
            self.state.online = False
            self._notify()
            try:
                tls.close()
            except Exception:
                pass

    # ---------------- modo cloud (pasarela robot <-> nube real) ----------------
    _NOISE = ("heart-beat", "report_data", "info_report", "get_notice_config",
              "get_pets", "stuff/config", "status")

    def _connect_cloud(self):
        raw = socket.create_connection((self.cfg.cloud_ip, self.cfg.cloud_port), timeout=8)
        raw.settimeout(None)
        cctx = ssl.create_default_context()
        cctx.check_hostname = False
        cctx.verify_mode = ssl.CERT_NONE
        try:
            cctx.set_ciphers("ALL:@SECLEVEL=0")
        except Exception:
            pass
        tls = cctx.wrap_socket(raw, server_hostname=self.cfg.cloud_host)
        key = base64.b64encode(os.urandom(16)).decode()
        tls.sendall((f"GET / HTTP/1.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                     f"Host: {self.cfg.cloud_host}:{self.cfg.cloud_port}\r\n\r\n").encode())
        ws.recv_http_headers(tls)
        self.log(f"  [cloud] conectado a la nube real {self.cfg.cloud_ip}")
        return tls

    def _relay_cloud(self, robot_tls, cloud):
        self.log("  [cloud] pasarela robot<->nube ACTIVA (la app oficial funciona)")
        with self._lock:
            self._sock = robot_tls
            self._cloud = cloud
        self.state.online = True
        self._notify()

        def cloud_to_robot():
            try:
                while True:
                    op, pl = ws.read_frame(cloud)
                    if op is None or op == 0x8:
                        break
                    with self._wlock:
                        ws.send(robot_tls, pl or b"", opcode=(0xA if op == 0x9 else (op or 0x1)))
                    if pl and op != 0x9:
                        self._observe("nube->robot", pl)
            except Exception:
                pass
            finally:
                for s in (robot_tls, cloud):
                    try: s.close()
                    except Exception: pass

        threading.Thread(target=cloud_to_robot, daemon=True).start()
        try:
            while True:
                op, pl = ws.read_frame(robot_tls)
                if op is None or op == 0x8:
                    break
                ws.send(cloud, pl or b"", opcode=(0xA if op == 0x9 else (op or 0x1)), mask=True)
                if pl and op != 0x9:
                    self._observe("robot->nube", pl)
        except Exception as e:
            self.log(f"  [cloud] fin de pasarela: {e}")
        finally:
            with self._lock:
                if self._sock is robot_tls:
                    self._sock = None
                self._cloud = None
            self.state.online = False
            self._notify()
            for s in (robot_tls, cloud):
                try: s.close()
                except Exception: pass

    def _set_no_map(self):
        """El robot ha devuelto un mapa vacío: no tiene mapa (se han borrado todos).
        Limpia la vista para no seguir mostrando el mapa anterior."""
        if self.map is None and self.map_empty:
            return
        self.map = None
        self.pose = None
        self._trail_reset()
        self.map_empty = True
        self._got_map = True
        self._last_cells = None
        self._last_zones = None
        self.log("  [robot] sin mapa (se han borrado todos)")
        self._notify_map()

    def _ingest_detections(self, m):
        """Objetos IA fusionados del campo 15 -> almacen de detecciones (solo lectura, sin peticiones)."""
        try:
            if m and m.get("objects"):
                self.detections.ingest_map_objects(m["objects"])
        except Exception:
            pass

    def _observe(self, direction, payload):
        """En modo cloud: alimenta estado/mapa desde el tráfico y registra los
        comandos de la app (para depurar funciones aún no integradas)."""
        if b"\x78\x9c" in payload and (b"syn_no_cache" in payload or b"sweeper-map" in payload):
            try:
                m = cmap.decode_map(payload)
                self.map = m
                self._ingest_detections(m)
                self.map_empty = False
                self.pose = m.get("robot")
                self._accumulate_trail(m)
                zsig = json.dumps(m.get("stored_zones", []), sort_keys=True)
                if m.get("cells_b64") != self._last_cells or zsig != self._last_zones:
                    self._last_cells = m["cells_b64"]
                    self._last_zones = zsig
                    self._notify_map()
                elif self.pose:
                    self._notify_pose()
            except ValueError as e:
                if "vac" in str(e).lower():         # robot sin mapa: limpia la vista
                    self._set_no_map()
            except Exception:
                pass
            return
        try:
            msg = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        service = str(msg.get("service") or msg.get("tag") or "")
        if not self._provisioned and service.endswith("auth/login"):
            self._capture_login(msg.get("result") or {})   # identidad del robot (nube->robot)
        content = msg.get("content")
        try:
            parsed = json.loads(content) if content else {}
        except Exception:
            parsed = {}
        if not isinstance(parsed, dict):
            return
        if service.endswith("device/report_data"):
            d = parsed.get("data", {})
            if isinstance(d, dict):
                try:
                    self.state.update_from_report(d)
                    self._notify()
                except Exception:
                    pass
            return
        # acuse del robot ({data:{control,...}}) o comando de la app ({control,...})
        d = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
        ctrl = d.get("control") if isinstance(d, dict) else None
        if direction == "nube->robot" and isinstance(d, dict):
            self._note_planned(d)                     # limpieza por habitación lanzada desde la app
        if not self._provisioned and isinstance(d, dict):
            self._capture({"did": d.get("did"), "userid": d.get("userid")})
        # las consultas (get*) solo valen como RESPUESTA del robot: la petición de la nube (p. ej.
        # getOrder6090 sin "orders") se tomaba como respuesta vacía y los horarios parpadeaban 0/1 (#14)
        is_query = str(ctrl).startswith("get")
        if (direction == "robot->nube" or not is_query) and ctrl in (
                "get_quiet", "get_consumables", "get_upgrade_config",
                "get_voice", "getOrder6090", "get_preference", "set_preference"):
            try:
                self._parse_ack(d)   # no molestar/consumibles/voz/horarios/frecuencia autovaciado
            except Exception:
                pass
        if ctrl and ctrl not in self._NOISE:
            # completo (hasta 4000 caracteres): las capturas de la app oficial sirven para dar
            # soporte a modelos nuevos y a 220 se cortaban justo los horarios/habitaciones (#14)
            extras = {k: v for k, v in d.items() if k != "control"}
            self.log(f"  [cloud][{direction}] {ctrl} "
                     f"{json.dumps(extras, ensure_ascii=False)[:4000]}")

    def _capture_login(self, result):
        """Extrae la identidad del robot de la respuesta de login de la nube."""
        if not isinstance(result, dict):
            return
        data = result.get("data") or {}
        upd = {"did": result.get("id"),
               "sn": data.get("SN") or data.get("USERNAME"),
               "mac": data.get("MAC"),
               "factory_id": data.get("FACTORY_ID"),
               "project_type": data.get("PROJECT_TYPE")}
        bl = data.get("BIND_LIST")
        if bl:
            try:
                upd["userid"] = json.loads(bl)[0]
            except Exception:
                pass
        self._capture(upd)

    def _capture(self, upd):
        """Acumula campos de identidad; cuando están los esenciales, provisiona."""
        changed = False
        for k, v in (upd or {}).items():
            if v in (None, "", 0, "0"):
                continue
            if not self.captured.get(k):
                self.captured[k] = v
                changed = True
        if changed:
            self.log(f"  [provision] identidad capturada: {self.captured}")
        if (not self._provisioned and self.captured.get("did")
                and self.captured.get("userid") and self.on_provision):
            self._provisioned = True
            try:
                self.on_provision()
            except Exception:
                pass

    def set_link(self, mode):
        """Cambia el modo de enlace ('local'/'cloud'); reinicia la conexión del robot."""
        mode = "cloud" if str(mode).lower() == "cloud" else "local"
        if mode == self.link:
            return
        self.link = mode
        self.log(f"  [link] modo -> {mode}; reconectando el robot...")
        with self._lock:
            s, c = self._sock, self._cloud
        for x in (s, c):
            try:
                if x:
                    x.close()   # fuerza al robot a reconectar en el nuevo modo
            except Exception:
                pass

    def reconnect(self):
        """Cierra la conexión actual para forzar al robot a reconectar y volver a hacer
        login. Se usa tras restaurar la identidad importada, para que el nuevo login use
        ya la identidad actualizada (self.cfg)."""
        with self._lock:
            s, c = self._sock, self._cloud
        for x in (s, c):
            try:
                if x:
                    x.close()
            except Exception:
                pass

    def _handshake(self, tls) -> bool:
        req = ws.recv_http_headers(tls)
        key = None
        for l in req.split(b"\r\n"):
            if l.lower().startswith(b"sec-websocket-key:"):
                key = l.split(b":", 1)[1].strip().decode()
        if not key:
            return False
        accept = base64.b64encode(
            hashlib.sha1((key + WS_MAGIC).encode()).digest()).decode()
        tls.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     "Connection: Upgrade\r\n"
                     f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        return True

    def _notify(self):
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

    def _notify_map(self):
        if self.on_map:
            try:
                self.on_map()
            except Exception:
                pass

    def _notify_pose(self):
        if self.on_pose:
            try:
                self.on_pose()
            except Exception:
                pass

    # ---- pose rápida (G3b) ----
    def _fast_usable(self) -> bool:
        return (self.fast_pose and self._fast.active(self._clock())
                and self.state.state in fp.ACTIVE_STATES)

    def _on_fast_pose(self, d):
        """Un frame de posición rápida. Con la pref apagada o sin limpiar se ignora (el frame ya
        no sigue al camino de zlib/JSON)."""
        if not self.fast_pose or self.state.state not in fp.ACTIVE_STATES:
            return
        now = self._clock()
        before = self._fast.last_id
        self._fast.push(d, now)
        if self._fast.last_id is not None and before is not None and d["pose_id"] < before:
            self._fast_n0 = len(self.trail)
            self.log("  [fastpose] pose_id retrocede: nueva calibración")
        if self._fast.off is None:
            return                                   # sin calibrar: se retiene hasta el siguiente zlib
        self._fast_apply(d)
        self._fast_push(now)

    def _fast_apply(self, d):
        x, y, a = self._fast.to_world(d)
        pt = [round(x, 2), round(y, 2)]
        last = self._trail_last
        if last is None or abs(pt[0] - last[0]) + abs(pt[1] - last[1]) >= self.fast_trail_step * self._trail_k:
            self._trail_add(pt)
            if len(self.trail) > TRAIL_STORE_MAX:
                self._trail_thin()
                self._fast_n0 //= 2
        self._fast_set_pose(x, y, a)

    DOCK_RADIUS_M = 0.8        # el objetivo "volver a base" del planificador queda a ~0.7 m del cargador
    LOCATE_NEAR_CELLS = 6      # puerta/pared: se busca la habitación más cercana hasta ~0.3 m

    def locate(self, x, y, frame="m"):
        """Clasifica un punto del mundo en metros (el marco del planificador y de robot_world):
        ('dock', None) | ('room', id) | (None, None). Usa la rejilla del último mapa: valor = id de
        habitación, id + 50 = ya limpiada. Misma interfaz que RobEyeRobot.locate (solo frame 'm')."""
        if frame != "m":
            raise ValueError(f"frame desconocido: {frame}")
        m = self.map
        if not m or not m.get("cells_b64") or not m.get("bbox") or not m.get("world"):
            return (None, None)
        w, bb = m["world"], m["bbox"]
        res = w.get("res") or 0.05
        cx = (float(x) - w.get("min_x", -20.0)) / res - bb[0]
        cy = (float(y) - w.get("min_y", -20.0)) / res - bb[1]
        ch = m.get("charger")
        if ch and ch.get("x") is not None:
            if (cx - ch["x"]) ** 2 + (cy - ch["y"]) ** 2 <= (self.DOCK_RADIUS_M / res) ** 2:
                return ("dock", None)
        grid = self._locate_grid(m)
        W, H = bb[2], bb[3]
        names = {r["id"] for r in m.get("rooms", []) if r.get("named", True)}
        ix, iy = int(round(cx)), int(round(cy))
        def room_at(i, j):
            if not (0 <= i < W and 0 <= j < H):
                return None
            v = grid[j * W + i]
            if v in names:
                return v
            if v - cmap.CLEANED_OFFSET in names:
                return v - cmap.CLEANED_OFFSET
            return None
        r = room_at(ix, iy)
        if r is not None:
            return ("room", r)
        for d in range(1, self.LOCATE_NEAR_CELLS + 1):      # anillo cada vez mayor: la más cercana
            best = None
            for j in range(iy - d, iy + d + 1):
                for i in range(ix - d, ix + d + 1):
                    if max(abs(i - ix), abs(j - iy)) != d:
                        continue
                    r = room_at(i, j)
                    if r is not None:
                        dd = (i - cx) ** 2 + (j - cy) ** 2
                        if best is None or dd < best[0]:
                            best = (dd, r)
            if best:
                return ("room", best[1])
        return (None, None)

    def locate_robot(self):
        """Id de la habitación en la que está el robot AHORA según su última pose (robot_world, metros), o None
        (base, tránsito, sin pose)."""
        m = self.map
        rw = (m or {}).get("robot_world")
        if not rw or rw.get("x") is None or rw.get("y") is None:
            return None
        kind, rid = self.locate(rw["x"], rw["y"], "m")
        return rid if kind == "room" else None

    def locate_near(self, x, y, exclude=None, max_m=0.4):
        """Habitación más cercana (distinta de `exclude`) con alguna celda a <= max_m del punto, en metros
        del mundo: (id, distancia_m) o None. Una puerta separa dos habitaciones por 0,25-0,35 m."""
        m = self.map
        if not m or not m.get("cells_b64") or not m.get("bbox") or not m.get("world"):
            return None
        w, bb = m["world"], m["bbox"]
        res = w.get("res") or 0.05
        cx = (float(x) - w.get("min_x", -20.0)) / res - bb[0]
        cy = (float(y) - w.get("min_y", -20.0)) / res - bb[1]
        grid = self._locate_grid(m)
        W, H = bb[2], bb[3]
        names = {r["id"] for r in m.get("rooms", []) if r.get("named", True)}
        reach = int(max_m / res) + 1
        ix, iy = int(round(cx)), int(round(cy))
        best = None
        for j in range(iy - reach, iy + reach + 1):
            for i in range(ix - reach, ix + reach + 1):
                if not (0 <= i < W and 0 <= j < H):
                    continue
                v = grid[j * W + i]
                rid = v if v in names else (v - cmap.CLEANED_OFFSET if v - cmap.CLEANED_OFFSET in names else None)
                if rid is None or rid == exclude:
                    continue
                d = ((i - cx) ** 2 + (j - cy) ** 2) ** 0.5 * res
                if d <= max_m and (best is None or d < best[1]):
                    best = (rid, d)
        return best

    def _locate_grid(self, m):
        key = m.get("cells_b64")
        if getattr(self, "_loc_key", None) is not key:
            self._loc_grid = base64.b64decode(key)
            self._loc_key = key
        return self._loc_grid

    def _fast_set_pose(self, x, y, a):
        m = self.map
        if not m or not m.get("bbox") or not m.get("world"):
            return
        w, bb = m["world"], m["bbox"]
        res = w.get("res") or 0.05
        p = {"x": round((x - w.get("min_x", -20.0)) / res - bb[0], 1),
             "y": round((y - w.get("min_y", -20.0)) / res - bb[1], 1), "angle": a}
        self.pose = p
        m["robot"] = p

    def _fast_push(self, now):
        if now - self._fast_pub_t >= 1.0 / max(self.fast_pose_hz, 0.01):
            self._fast_pub_t = now
            self._notify_pose()

    def _fast_on_map(self, m) -> bool:
        """En un frame zlib: calibra con su pose lenta y dice si la pose rápida manda (entonces la
        lenta ni toca pose ni traza)."""
        if not self._fast_usable():
            return False
        rw = m.get("robot_world")
        if not rw or rw.get("x") is None:
            return False
        ang = (m.get("robot") or {}).get("angle")
        was = self._fast.off is not None
        res = self._fast.calibrate(rw["x"], rw["y"], ang, self._clock())
        if res is None:
            return was
        if not was:
            o = self._fast.off
            self.log(f"  [fastpose] calibrada (provisional): offset=({o[0]:.2f}, {o[1]:.2f}) m, "
                     f"dphi={o[2]:.2f} rad; {len(self._fast.buf)} poses retenidas")
            self._fast_n0 = len(self.trail)
            for d in list(self._fast.buf):
                self._fast_apply(d)
            self._fast.buf.clear()
        else:
            ddx, ddy = res
            for i in range(self._fast_n0, len(self.trail)):
                self.trail[i] = [round(self.trail[i][0] + ddx, 2), round(self.trail[i][1] + ddy, 2)]
            if self._trail_last is not None:
                self._trail_last = list(self.trail[-1]) if self.trail else None
            o = self._fast.off
            self.log(f"  [fastpose] recalibrada (quieto): offset=({o[0]:.2f}, {o[1]:.2f}) m, "
                     f"dphi={o[2]:.2f} rad, residuo {self._fast.residual:.2f} m")
            self._fast_apply(self._fast.last)
        return True

    def _trail_reset(self):
        """Traza vacía para un run nuevo (o mapa nuevo / sin mapa): puntos, umbral y secuencia."""
        self.trail = []
        self.trail_seq = []
        self._trail_n = 0
        self._trail_last = None
        self._trail_k = 1

    def _trail_add(self, pt):
        """Añade un punto con su nº de secuencia (contador de puntos añadidos en el run). Si
        `trail_seq` no cuadra con `trail` (alguien reasignó `trail` por fuera), la secuencia deja de
        ser fiable: `trail_seq = None` hasta el próximo _trail_reset (nunca se inventan seqs; el
        payload live omite entonces seq/tail/trail_seq). `trail_seq` se escribe antes que `trail`
        para que un lector que copie `trail` y luego `trail_seq` nunca vea menos seqs que puntos."""
        seq = getattr(self, "trail_seq", None)
        if seq is not None and len(seq) != len(self.trail):
            self.trail_seq = seq = None
        if seq is not None:
            self._trail_n = getattr(self, "_trail_n", 0) + 1
            seq.append(self._trail_n)
        self.trail.append(pt)
        self._trail_last = pt

    def _trail_thin(self):
        """Submuestreo 1 de cada 2 de traza y secuencia a la vez, conservando siempre el último."""
        idx = list(range(0, len(self.trail), 2))
        if idx[-1] != len(self.trail) - 1:
            idx.append(len(self.trail) - 1)
        seq = getattr(self, "trail_seq", None)
        self.trail_seq = [seq[i] for i in idx] if seq is not None and len(seq) == len(self.trail) else None
        self.trail = [self.trail[i] for i in idx]
        self._trail_k *= 2

    def _accumulate_trail(self, m, add=True):
        """Añade la posición del robot (en metros) a la traza del recorrido, solo mientras limpia
        o mapea. Reinicia al cambiar de mapa. Umbral de ~8 cm para no acumular en parado, y tope de
        1000 puntos (submuestrea) para acotar memoria/tráfico."""
        mh = self.state.map_head_id
        if mh != self._trail_map:
            self._trail_map = mh
            self._trail_reset()
            self._fast_n0 = 0
        rw = (m or {}).get("robot_world")
        if not add or not rw or rw.get("x") is None or self.state.state not in ("cleaning", "mapping"):
            return
        pt = [round(rw["x"], 2), round(rw["y"], 2)]
        last = self._trail_last
        if last is not None and abs(pt[0] - last[0]) + abs(pt[1] - last[1]) < 0.08 * self._trail_k:
            return
        self._trail_add(pt)
        if len(self.trail) > TRAIL_STORE_MAX:
            self._trail_thin()                  # submuestrea: 1 de cada 2 (conserva el último)

    def _notify_orders(self):
        if self.on_orders:
            try:
                self.on_orders()
            except Exception:
                pass

    def query_orders(self):
        """Pide al robot la lista REAL de horarios guardados (getOrder6090)."""
        self.command(cmd.query("getOrder6090", self.cfg.userid))

    def _query_startup(self):
        """Pide no molestar / consumibles / OTA / voz (con reintentos)."""
        uid = self.cfg.userid
        # ajusta el reloj del robot una vez por conexión: pone su reloj en hora LOCAL (UTC+offset)
        # para que los horarios (day_time en local) disparen a su hora. Requiere que el contenedor
        # conozca la zona horaria (tzdata + TZ del host); sin ello el offset sería 0 (reloj en UTC)
        # y los horarios saldrían a destiempo.
        if not self._diag.get("time"):
            self._diag["time"] = 1
            self.command(cmd.set_time())
        if self.state.quiet is None and self._diag["quiet"] < 6:
            self._diag["quiet"] += 1
            self.command(cmd.query("get_quiet", uid))
        if self._diag["info"] < 4 and (self.state.auto_upgrade is None
                                       or self.state.collect_freq is None):
            self._diag["info"] += 1
            self.command(cmd.query("get_upgrade_config", uid))
            self.command(cmd.query("get_voice", uid))
            self.command(cmd.get_pref(16))          # frecuencia de autovaciado
        # consumibles: en algunas unidades solo aparecen tras varias peticiones (o tras abrir la
        # app de Cecotec). Se reintenta de forma persistente y espaciada (cada ~20 s, hasta ~30
        # veces) hasta que el robot los envíe, para que salgan sin abrir la app (issue #1, @teosoft0).
        if self.state.consumables is None and self._diag.get("cons", 0) < 30 \
                and (time.time() - self._diag.get("cons_ts", 0)) > 20:
            self._diag["cons"] = self._diag.get("cons", 0) + 1
            self._diag["cons_ts"] = time.time()
            self.command(cmd.query("get_consumables", uid))
        # el robot solo responde a getOrder6090 en reposo -> consultarlo al estar en base
        if (not self.orders and self._diag.get("orders", 0) < 4
                and self.state.state in ("docked", "idle")):
            self._diag["orders"] = self._diag.get("orders", 0) + 1
            self.command(cmd.query("getOrder6090", uid))
        # pedir el mapa guardado al arrancar (la app hace lock_device + get_map + getMapAll)
        # para no depender de que el robot lo empuje al limpiar. map_head_id llega en report_data.
        # lock_device = "tomar el control": sin él el robot no envía el mapa estando en base.
        # Se pide aunque map_head_id sea 0/None: si el robot NO tiene mapa (borrados todos),
        # map_head_id es 0 y aun así hay que pedirlo para recibir el "mapa vacío" y saberlo.
        if not self._got_map and self._diag.get("map", 0) < 8:
            self._diag["map"] = self._diag.get("map", 0) + 1
            self.command(cmd.lock_device(uid))
            self.command(cmd.get_map())
            if self.state.map_head_id:
                self.command(cmd.get_map_all(self.state.map_head_id))

    def _handle_msg(self, tls, payload: bytes):
        if payload.strip() == b"libuwsc":
            ws.send(tls, b"libuwsc")
            return
        if self.framecap.enabled:                   # captura pasiva (opción A, notes/27); solo observa
            try:
                self.framecap.observe(payload)
            except Exception:
                pass
        # Frame de posición rápida (G3b): syn_no_cache sin zlib, 21 B finales `<IIBfff`.
        d = fp.decode_fast_pose(payload) if b"syn_no_cache" in payload else None
        if d is not None:
            self._on_fast_pose(d)
            return
        # Frame binario de tipo 5 (foto de un obstáculo de la IA) en respuesta a get_ai_object_img
        if payload[:1] == b"\x01":
            fr = ai.parse_frame(payload)
            if fr and fr["data_type"] == ai.DT_BITMAP:
                self._on_photo_frame(fr)
                return
        # Frame de mapa (binario, no JSON): syn_no_cache con zlib comprimido.
        if b"\x78\x9c" in payload and (b"syn_no_cache" in payload
                                       or b"sweeper-map" in payload):
            try:
                m = cmap.decode_map(payload)
                self.map = m
                self._ingest_detections(m)
                self.map_empty = False
                self._got_map = True
                self._accumulate_trail(m, add=False)     # solo el reinicio por cambio de mapa
                fast = self._fast_on_map(m)
                if not fast:
                    self.pose = m.get("robot")
                    self._accumulate_trail(m)
                elif self.fast_pose and self._fast.off is not None:
                    self._fast_set_pose(*self._fast.to_world(self._fast.last))   # bbox nuevo
                cells = m.get("cells_b64")
                zsig = json.dumps(m.get("stored_zones", []), sort_keys=True)
                if cells != self._last_cells or zsig != self._last_zones:
                    # cambió la rejilla o las zonas guardadas: mapa completo
                    self._last_cells = cells
                    self._last_zones = zsig
                    # al limpiar, la rejilla cambia en cada mapa (celdas ya limpiadas) y el firmware
                    # crea segmentos temporales sin nombre: solo se registra si cambia el mapa en sí
                    # (nombre, tamaño o habitaciones con nombre). Antes llenaba el registro (#30)
                    named = sum(1 for r in m["rooms"] if r.get("named", True))
                    msig = (m["name"], m["bbox"][2], m["bbox"][3], named)
                    if msig != getattr(self, "_last_map_log", None):
                        self._last_map_log = msig
                        self.log(f"  [robot] mapa: {m['name']} {m['bbox'][2]}x{m['bbox'][3]} "
                                 f"({named} hab.)")
                    self._notify_map()
                elif self.pose:
                    # misma rejilla y zonas, solo se movió el robot: push ligero de pose
                    self._notify_pose()
            except ValueError as e:
                if "vac" in str(e).lower():         # robot sin mapa (borrados todos): limpia
                    self._set_no_map()
                else:
                    self.log(f"  [!] mapa no decodificado: {e}")
            except Exception as e:
                self.log(f"  [!] mapa no decodificado: {e}")
            return
        try:
            msg = json.loads(payload.decode("utf-8"))
        except Exception:
            # [SUPUESTO] un JPEG suelto sin cabecera reconocible: se guarda si hay una foto pedida
            if self.ai.pending_ids and ai.extract_jpeg(payload):
                self._store_photo(self.ai.pending_ids[0], ai.extract_jpeg(payload))
            return
        service = msg.get("service", "")
        trace = str(msg.get("traceId", ""))
        c = self.cfg

        if service.endswith("auth/login"):
            if not c.configured:
                # nunca responder con la identidad de ejemplo (DID 123456): el robot la guarda en su
                # configuración y pierde la suya (#14, firmware S3.3.10 del 3890)
                self.log("  [robot] LOGIN sin identidad real del robot: no se responde (se espera a "
                         "aprenderla o a que la configures)")
                return
            self.log("  [robot] LOGIN")
            resp = {"code": 0, "traceId": trace,
                    "service": "sweeper-robot-center/auth/login",
                    "result": {"data": {
                        "AUTH": c.jwt, "FACTORY_ID": c.factory_id,
                        "USERNAME": c.sn, "CONNECTION_TYPE": "sweeper",
                        "PROJECT_TYPE": c.project_type, "ROBOT_TYPE": "sweeper",
                        "SN": c.sn, "MAC": c.mac,
                        "BIND_LIST": f"[\"{c.userid}\"]"},
                        "clientType": "ROBOT", "id": str(c.did), "resetCode": 0}}
            ws.send(tls, json.dumps(resp))
            self.state.online = True
            # arranca las consultas (mapa, estado, consumibles, horarios…) YA tras el login: algunos
            # modelos (p. ej. 4690) NO envían report_data solos al conectar, así que sin esto no
            # habría estado/mapa/consumibles hasta forzar un cambio de mapa (issue #1, @teosoft0).
            self._query_startup()
            self._notify()
            return

        if service == "heart-beat":
            ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                                     "service": "heart-beat", "result": _now_ms()}))
            return

        if service.endswith("device/report_data"):
            try:
                data = json.loads(msg.get("content", "{}")).get("data", {})
                self._apply_report(data)
            except Exception:
                pass
            ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                    "service": "sweeper-robot-center/device/report_data",
                    "result": True}))
            return

        if service.endswith("transmit/to_bind"):
            try:
                data = json.loads(msg.get("content", "{}")).get("data", {})
                if data.get("control") == "status":   # el 6090 manda aquí su estado cada ~5 s, no por report_data
                    self._apply_report(data)
                elif self.notices.enabled and data.get("controller") == "push_ai_thing":
                    n = nt.parse_push_ai_thing(msg)
                    if n:
                        self.notices.add(n)
                        self.detections.add_push(n)
                else:
                    self._parse_ack(data)
            except Exception:
                pass
            ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                    "service": "sweeper-transmit/transmit/to_bind", "result": True}))
            return

        if service.split("?")[0].endswith("robot/get_notice_config"):
            # siempre un ARRAY: con la pref apagada, las mismas entradas con open=0 (el robot conserva su ultima
            # tabla si recibe otra cosa, asi que el rollback tiene que cerrarlas explicitamente; nota 67)
            ws.send(tls, json.dumps(nt.build_notice_config_reply(trace, service=service.split("?")[0],
                                                                 enabled=self.notices.enabled)))
            return

        # cualquier otro servicio: acuse genérico
        ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                "service": service.split("?")[0], "result": True}))

    def _apply_report(self, data: dict):
        """Estado del robot: report_data, o to_bind con control=status (6090)."""
        prev = self.state.state
        self.state.update_from_report(data)
        if self.state.state != prev:
            wm = data.get("workMode")
            self.log(f"  [robot] estado -> {self.state.state} "
                     f"(workMode={wm} charge={data.get('chargeStatus')} "
                     f"bat {self.state.battery})")
            # traza: al iniciar una limpieza nueva (desde base/inactivo) empieza de cero;
            # reanudar (pausa->limpiando) o volver (a base->limpiando) conserva el recorrido.
            if self.state.state in ("cleaning", "mapping") and prev in ("docked", "idle"):
                self._trail_reset()
                self._fast.reset()
                self._fast_n0 = 0
            # workMode activo no reconocido (sale 'inactivo'): candidato a mapeando/etc.
            if self.state.state == "idle" and wm not in (0, 1, None):
                self.log(f"  [robot] AVISO: workMode={wm} no reconocido -> 'inactivo'. "
                         f"Si estás mapeando o limpiando, apúntalo para mapearlo.")
        # faultCode nuevo: se registra en el log para ir construyendo el diccionario de
        # errores. 0 = sin fallo; 21xx = avisos de estación normales al cargar (se omiten).
        try:
            code = int(data.get("faultCode") or 0)
        except (TypeError, ValueError):
            code = 0
        if code != self._last_fault_log:
            self._last_fault_log = code
            if code and not (2100 <= code <= 2199):
                known = WARN_MESSAGES.get(code)
                if known:
                    self.log(f"  [robot] faultCode={code} ({known})")
                else:
                    self.log(f"  [robot] AVISO: faultCode={code} SIN traducir. Si sabes qué "
                             f"error muestra la app de Cecotec, repórtalo para el diccionario.")
        self._query_startup()
        self._notify()

    # ---------------- obstáculos de la IA (fotos) ----------------
    def _store_photo(self, oid, jpeg):
        rec = self.ai.add_photo(oid, jpeg)
        if rec:
            self.log(f"  [ai] foto del obstáculo {oid} ({len(jpeg)} B, {rec.get('class', '?')})")
        else:
            self.log(f"  [ai] foto del obstáculo {oid} descartada (no es un JPEG válido)")

    def _on_photo_frame(self, fr: dict):
        done = self._ai_asm.add(fr)
        if not done:
            return
        pid, jpeg = done
        # [SUPUESTO] packId == id del objeto; si no coincide con ninguno conocido y solo hay una
        # foto pedida, se atribuye a esa
        if pid not in self.ai.pending_ids and self.ai.get(pid) is None and len(self.ai.pending_ids) == 1:
            pid = self.ai.pending_ids[0]
        self._store_photo(pid, jpeg)

    def request_ai_photo(self, oid: int) -> dict:
        """Pide la foto de un obstáculo (get_ai_object_img). Llega como frame binario tipo 5."""
        if oid not in self.ai.pending_ids:
            self.ai.pending_ids.append(oid)
            del self.ai.pending_ids[:-8]
        return self.command(cmd.get_ai_object_img(oid))

    def _ai_objects_seen(self, objs: list):
        for o in objs:
            self.ai.upsert(o["id"], type=o["type"], room=o["room"], x=o["x"], y=o["y"],
                           score=o["score"], map_id=self.state.map_head_id or None)
        if self.ai_autofetch:
            for oid in self.ai.need_photo():
                self.request_ai_photo(oid)

    def _parse_ack(self, data: dict):
        """Respuestas de get_* que traen datos de estado."""
        ctrl = data.get("control") or data.get("controller")
        changed = False
        if ctrl in ("push_ai_thing", "get_mark_ai_thing"):
            objs = ai.parse_object_list(data)
            self.log(f"  [ai] {ctrl}: {len(objs)} obstáculo(s)")
            self._ai_objects_seen(objs)
            return
        if ctrl == "get_quiet":
            q = (data.get("quiet_list") or [{}])[0]
            if q:
                self.state.quiet = {"is_open": q.get("is_open", 0),
                                    "begin_time": q.get("begin_time", 1320),
                                    "end_time": q.get("end_time", 420)}
                changed = True
        elif ctrl == "get_consumables":
            self.state.consumables = {k: data.get(k) for k in
                                      ("main_brush", "side_brush", "filter", "dishcloth")}
            changed = True
        elif ctrl == "get_upgrade_config":
            reported = 1 if data.get("auto_upgrade") else 0
            # el robot tiende a REACTIVAR las actualizaciones automáticas al reconectar; si difieren
            # de la preferencia (ota_enforce, la fija app.py; por defecto OFF), se reaplican.
            enforce = getattr(self, "ota_enforce", None)
            if enforce is not None and reported != enforce:
                self.command(cmd.set_upgrade(bool(enforce)))
                self.state.auto_upgrade = enforce
                self.log(f"  [robot] OTA reaplicado a {'ON' if enforce else 'OFF'} "
                         f"(el robot lo había puesto en {'ON' if reported else 'OFF'})")
            else:
                self.state.auto_upgrade = reported
            changed = True
        elif ctrl == "getOrder6090":
            self.orders = data.get("orders", []) or []
            self.log(f"  [robot] horarios guardados en el robot: {len(self.orders)}")
            self._purge_stale_oneoffs()
            self._notify_orders()
        elif ctrl == "get_voice":
            self.state.voice = {"voiceMode": data.get("voiceMode", 1),
                                "volume": data.get("volume", 10)}
            changed = True
        elif ctrl == "noticeSaveMap":
            # mapa nuevo TEMPORAL sin guardar (p. ej. tras perderse en una limpieza corta). Mientras
            # no se responde, el robot trabaja sobre él y los nombres de habitación se desordenan.
            # Lo decide el usuario (Guardar = mapa aparte, NO sustituye al actual; Descartar). #17
            self._save_notice_ts = time.time()
            if not self.state.pending_map:
                self.state.pending_map = True
                self.log(f"  [mapa] el robot tiene un mapa nuevo sin guardar (noticeSaveMap "
                         f"{data.get('mapType')}) -> Guardar o Descartar en el mapa")
                changed = True
        elif ctrl in ("get_preference", "set_preference") and data.get("ctrltype") == 16:
            self.state.collect_freq = data.get("value")   # frecuencia de autovaciado
            changed = True
        if changed:
            self._notify()
