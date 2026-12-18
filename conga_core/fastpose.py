"""Pose rápida del 7090 (G3b, notes/27 sección 7): frames binarios `syn_no_cache` de 94 bytes
(cabecera de 73 + 21 bytes `<IIBfff` = map_id, pose_id, update, x, y, phi) a ~1.3 Hz, frente a
la pose de 10 s que viaja dentro del frame zlib del mapa.

Marco de referencia: la pose rápida es en metros RELATIVOS al dock/inicio (primer frame ~(-0.19,
-0.005)); la pose lenta (campo 8 del protobuf, `map.robot_world`) está en metros de MUNDO
(celda = (m - min)/res - bbox). La relación exacta no se puede deducir del código, así que se
AUTOCALIBRA: offset = pose_lenta - pose_rápida (traslación; el ángulo, diferencia envuelta).
Se mide con el primer frame zlib tras el primer frame rápido (provisional, hay desfase de
entrega) y se refina con la primera muestra "robot quieto"; los residuos posteriores se
registran para validar en vivo que no hay giro ni espejo (solo se corrige traslación y ángulo).
"""
from __future__ import annotations
import math
import struct
from collections import deque

POSE_LEN = 21
MARKER = b"syn_no_cache"
MAX_ABS_M = 100.0          # |x|, |y| máximos creíbles (m)
MAX_ABS_PHI = 7.0          # rad (2*pi + margen)
MAX_PACKET = 200           # un frame de pose mide 94; los de mapa (zlib) miles
BUFFER_MAX = 300           # poses retenidas hasta tener calibración
STALE_S = 15.0             # sin frames rápidos durante tanto -> deja de estar activa
STILL_M = 0.05             # "quieto": últimas poses dentro de 5 cm
RESIDUAL_RECAL_M = 0.15    # residuo (con robot quieto) que dispara recalibrar
ACTIVE_STATES = ("cleaning", "mapping", "paused", "returning")


def decode_fast_pose(payload: bytes) -> dict | None:
    """Pose del frame de posición, o None si no lo es / no pasa las comprobaciones."""
    if len(payload) < POSE_LEN or len(payload) > MAX_PACKET or MARKER not in payload:
        return None
    if payload.lstrip()[:1] == b"{":
        return None                                  # JSON con el nombre del servicio
    try:
        mid, pid, upd, x, y, phi = struct.unpack("<IIBfff", payload[-POSE_LEN:])
    except struct.error:
        return None
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(phi)):
        return None
    if abs(x) >= MAX_ABS_M or abs(y) >= MAX_ABS_M or abs(phi) > MAX_ABS_PHI or upd > 1:
        return None
    return {"map_id": mid, "pose_id": pid, "update": upd, "x": x, "y": y, "phi": phi}


def wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


class FastPose:
    """Estado de la pose rápida: calibración, últimas poses y estadísticas."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.off = None            # (dx, dy, dphi) rápida -> mundo; None = sin calibrar
        self.quality = None        # "provisional" | "still"
        self.buf = deque(maxlen=BUFFER_MAX)     # poses crudas antes de calibrar
        self.hist = deque(maxlen=4)              # últimas poses crudas (para "quieto")
        self.last = None           # última pose cruda
        self.last_t = None
        self.last_id = None
        self.count = 0
        self.residual = None       # |pose lenta - (rápida + offset)| última, m
        self.residual_max = 0.0
        self.recals = 0

    def active(self, now: float) -> bool:
        return self.last_t is not None and now - self.last_t < STALE_S

    def push(self, d: dict, now: float) -> bool:
        """Registra una pose cruda. False si el pose_id retrocede (run nuevo): reinicia antes."""
        if self.last_id is not None and d["pose_id"] < self.last_id:
            self.reset()
        self.last_id = d["pose_id"]
        self.last, self.last_t = d, now
        self.hist.append(d)
        self.count += 1
        if self.off is None:
            self.buf.append(d)
        return True

    def still(self) -> bool:
        h = list(self.hist)
        if len(h) < 3:
            return False
        a = h[-1]
        return all(math.hypot(p["x"] - a["x"], p["y"] - a["y"]) < STILL_M for p in h[-3:])

    def to_world(self, d: dict) -> tuple:
        dx, dy, dp = self.off
        return d["x"] + dx, d["y"] + dy, wrap(d["phi"] + dp)

    def calibrate(self, wx: float, wy: float, wang, now: float):
        """Con una pose lenta (mundo) recién llegada. Devuelve None, o (dx, dy) del cambio de
        offset si se (re)calibró (para mover la traza ya acumulada) / (0, 0) la primera vez."""
        if not self.active(now):
            return None
        f = self.last
        cand = (wx - f["x"], wy - f["y"], wrap(wang - f["phi"]) if wang is not None else 0.0)
        if self.off is None:
            self.off, self.quality = cand, "provisional"
            return (0.0, 0.0)
        px, py, _ = self.to_world(f)
        self.residual = math.hypot(wx - px, wy - py)
        self.residual_max = max(self.residual_max, self.residual)
        if self.still() and (self.quality == "provisional" or self.residual > RESIDUAL_RECAL_M):
            ddx, ddy = cand[0] - self.off[0], cand[1] - self.off[1]
            self.off, self.quality = cand, "still"
            self.recals += 1
            return (ddx, ddy)
        return None

    def info(self) -> dict:
        return {"frames": self.count, "calibrated": self.off is not None, "quality": self.quality,
                "offset": None if self.off is None else [round(v, 3) for v in self.off],
                "residual_m": None if self.residual is None else round(self.residual, 3),
                "residual_max_m": round(self.residual_max, 3), "recals": self.recals}
