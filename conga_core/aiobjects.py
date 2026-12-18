"""Fotos de obstáculos detectados por la IA del robot (Conga 7090 y similares).

El robot no sube la foto a ninguna nube: la devuelve por el MISMO canal local (9090) que ya
atiende CA, como un frame WebSocket BINARIO de tipo 5 (PACK_DATA_BITMAP), en respuesta a
`get_ai_object_img` (ver conga-firmware-re/notes/30-ai-obstacle-photos.md).

ESTADO DE VERIFICACIÓN (honesto): el formato del frame sale de descompilar la app oficial
(`MessageParser.f`, es.cecotec.s7090 v2.0.23). NO hay una captura real todavía. Todo lo marcado
`[SUPUESTO]` está sin verificar con el robot; las pruebas usan frames sintéticos construidos
según ese formato. Qué hay que comprobar con una captura real está en la nota 27 §5.

Formato del frame (little-endian):
    int8   marker == 1
    int16  tagLen ; char[tagLen] tag
    int8   dataType   0 LOCATION, 1 MAP, 2 PLAN_EDIT, 3 PLAN_ALL, 5 PACK_DATA_BITMAP
    int8   packNo     0 = único/último, 1 = primero de varios, >1 = continuación
    int16  packId     agrupa las partes de una imagen            [SUPUESTO: packId == id del objeto]
    int32  deviceId
    int32  payloadLen (= bytes restantes)
    byte[] payload    JPEG (reensamblado por packId)
"""
from __future__ import annotations

import json
import os
import struct
import threading
import time

MARKER = 1
DT_BITMAP = 5            # PACK_DATA_BITMAP: foto de un obstáculo
DT_MAP = 1
MAX_PHOTO = 4 * 1024 * 1024   # tope por foto: un JPEG de recorte pesa decenas de KB
MAX_KEEP = 200                # fotos guardadas en disco (las más antiguas se borran)

# Clases de objeto de la IA (everest `changeAIObjectToString`, notas 05/19). Los avisos
# `push_ai_thing` usan los mismos números.
CLASS_NAMES = {
    1001: "socks", 1002: "shoe", 1003: "wire", 1004: "chair_base", 1005: "blanket", 1006: "dog",
    1007: "cat", 1008: "animal_food", 1009: "potato_chips", 1010: "seed_shell",
    1011: "droppings", 1012: "slipper", 1013: "foot", 1014: "people", 1015: "people_laid",
    1016: "dirt",
}

# [SUPUESTO] nombre del campo con el id del objeto en `get_ai_object_img` (la clase `f3.d` de la
# app tiene un campo int ofuscado). Se puede cambiar por entorno sin tocar el código.
IMG_ID_KEY = os.environ.get("AI_OBJECT_ID_KEY", "id")


def class_name(t) -> str:
    try:
        return CLASS_NAMES.get(int(t), f"class_{int(t)}")
    except (TypeError, ValueError):
        return "unknown"


def parse_frame(payload: bytes) -> dict | None:
    """Cabecera del frame binario del robot, o None si no tiene ese formato."""
    try:
        if len(payload) < 1 + 2 + 1 + 1 + 2 + 4 + 4 or payload[0] != MARKER:
            return None
        (tag_len,) = struct.unpack_from("<H", payload, 1)
        p = 3 + tag_len
        if p + 12 > len(payload):
            return None
        tag = payload[3:p].decode("utf-8", "replace")
        data_type, pack_no, pack_id, device_id, plen = struct.unpack_from("<BBHiI", payload, p)
        p += 12      # BBHiI = 1+1+2+4+4 bytes
        body = payload[p:]
        if plen > len(body):
            return None
        return {"tag": tag, "data_type": data_type, "pack_no": pack_no, "pack_id": pack_id,
                "device_id": device_id, "payload": bytes(body[:plen])}
    except Exception:
        return None


def build_frame(tag: str, data_type: int, pack_no: int, pack_id: int, device_id: int,
                payload: bytes) -> bytes:
    """Inverso de parse_frame (para pruebas y para documentar el formato)."""
    t = tag.encode("utf-8")
    return (struct.pack("<BH", MARKER, len(t)) + t
            + struct.pack("<BBHiI", data_type, pack_no, pack_id, device_id, len(payload)) + payload)


def extract_jpeg(blob: bytes) -> bytes | None:
    """Recorta un JPEG (SOI ff d8 ff ... EOI ff d9) dentro de `blob`; None si no hay."""
    a = blob.find(b"\xff\xd8\xff")
    if a < 0:
        return None
    b = blob.rfind(b"\xff\xd9")
    if b < a:
        return None
    return bytes(blob[a:b + 2])


class PhotoAssembler:
    """Reensambla las partes (packNo/packId) de una foto. [SUPUESTO] secuencia 1, 2.., 0(último);
    una foto en un solo frame llega con packNo 0."""

    def __init__(self):
        self._parts = {}      # pack_id -> bytearray

    def add(self, fr: dict):
        """Devuelve (pack_id, jpeg) cuando la foto está completa; None si faltan partes."""
        pid, no, data = fr["pack_id"], fr["pack_no"], fr["payload"]
        if no == 1:
            self._parts[pid] = bytearray(data)
            return None
        if no > 1:
            buf = self._parts.get(pid)
            if buf is None:                    # continuación sin inicio: se descarta
                return None
            buf += data
            if len(buf) > MAX_PHOTO:
                self._parts.pop(pid, None)
            return None
        buf = self._parts.pop(pid, None)       # no == 0: único o último
        blob = bytes(buf + data) if buf is not None else bytes(data)
        jpg = extract_jpeg(blob)
        return (pid, jpg) if jpg else None


class AiObjectStore:
    """Obstáculos de la IA: metadatos en `ai_objects.json` y fotos en `ai/<id>.jpg` (DATA_DIR)."""

    def __init__(self, data_dir: str | None = None):
        self.dir = data_dir if data_dir is not None else os.environ.get("DATA_DIR", ".")
        self.img_dir = os.path.join(self.dir, "ai")
        self.meta_path = os.path.join(self.dir, "ai_objects.json")
        self._lock = threading.Lock()
        self._objs = {}          # id -> registro
        self._tries = {}         # id -> intentos de pedir la foto (en memoria)
        self.pending_ids = []    # ids pedidos aún sin foto (para atribuir una foto sin packId)
        self.on_change = None    # callback(registro) al añadir foto o metadatos nuevos
        self._load()

    def _load(self):
        try:
            with open(self.meta_path, encoding="utf-8") as f:
                self._objs = {int(k): v for k, v in json.load(f).items()}
        except Exception:
            self._objs = {}

    def _save(self):
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = self.meta_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({str(k): v for k, v in self._objs.items()}, f)
            os.replace(tmp, self.meta_path)
        except Exception:
            pass

    def photo_path(self, oid) -> str:
        return os.path.join(self.img_dir, f"{int(oid)}.jpg")

    def upsert(self, oid, **meta) -> dict:
        """Crea/actualiza un objeto. Campos: type, room, x, y, score, ts, map_id (None se ignora)."""
        oid = int(oid)
        with self._lock:
            r = self._objs.get(oid) or {"id": oid, "ts": time.time(), "photo": False}
            for k, v in meta.items():
                if v is not None:
                    r[k] = v
            if "type" in r:
                r["class"] = class_name(r["type"])
            self._objs[oid] = r
            self._trim()
            self._save()
            rec = dict(r)
        if self.on_change:
            self.on_change(rec)
        return rec

    def add_photo(self, oid, jpeg: bytes) -> dict | None:
        if not jpeg or len(jpeg) > MAX_PHOTO or extract_jpeg(jpeg) is None:
            return None
        oid = int(oid)
        try:
            os.makedirs(self.img_dir, exist_ok=True)
            with open(self.photo_path(oid), "wb") as f:
                f.write(jpeg)
        except OSError:
            return None
        if oid in self.pending_ids:
            self.pending_ids.remove(oid)
        return self.upsert(oid, photo=True, photo_ts=time.time(), photo_bytes=len(jpeg))

    def _trim(self):
        # dentro del lock. Conserva los MAX_KEEP más recientes (y borra sus fotos)
        if len(self._objs) <= MAX_KEEP:
            return
        for oid in sorted(self._objs, key=lambda i: self._objs[i].get("ts", 0))[:len(self._objs) - MAX_KEEP]:
            self._objs.pop(oid, None)
            self._tries.pop(oid, None)
            try:
                os.remove(self.photo_path(oid))
            except OSError:
                pass

    def get(self, oid) -> dict | None:
        with self._lock:
            r = self._objs.get(int(oid))
            return dict(r) if r else None

    def list(self) -> list:
        with self._lock:
            return sorted((dict(r) for r in self._objs.values()),
                          key=lambda r: r.get("ts", 0), reverse=True)

    def need_photo(self, max_tries: int = 2) -> list:
        """Ids sin foto a los que aún se puede pedir; cuenta el intento."""
        with self._lock:
            out = [i for i, r in self._objs.items()
                   if not r.get("photo") and self._tries.get(i, 0) < max_tries]
            for i in out:
                self._tries[i] = self._tries.get(i, 0) + 1
            return out


def _num(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v
    return None


def parse_object_list(data: dict) -> list:
    """[SUPUESTO] Respuesta de `get_mark_ai_thing` / `push_ai_thing`: la forma exacta no está
    verificada. Se acepta tolerante: una lista de dicts bajo cualquier clave (o el propio dict
    si trae `obj_id`), con id en obj_id/id/objectId/object_id, clase en type, posición x/y
    (o pose/point/position {x,y}), `score`/`confidence`, `room_name`/`room`.
    Devuelve [{id, type, room, x, y, score, ts}]."""
    items = []
    if _num(data, "obj_id", "objectId", "object_id") is not None:
        items = [data]
    else:
        for v in data.values():
            if isinstance(v, list) and v and all(isinstance(e, dict) for e in v):
                items = v
                break
    out = []
    for e in items:
        oid = _num(e, "obj_id", "id", "objectId", "object_id")
        if oid is None:
            continue
        pos = next((e[k] for k in ("pose", "point", "position", "pos") if isinstance(e.get(k), dict)), e)
        score = _num(e, "score", "confidence", "prob")
        out.append({"id": int(oid), "type": _num(e, "type", "class", "obj_type"),
                    "room": e.get("room_name") or e.get("room"),
                    "x": _num(pos, "x", "point_x"), "y": _num(pos, "y", "point_y"),
                    "score": score, "ts": _num(e, "time", "ts", "timestamp")})
    return out
