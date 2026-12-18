"""Captura pasiva de frames de syn_no_cache (opción A de notes/27-pose-rate.md).

Solo OBSERVA: no responde, no pide nada al robot, no toca mapa/pose/estado. Apagada por defecto
(pref `frame_capture` o variable CA_FRAME_CAPTURE=1). Cuenta los frames con zlib (mapa completo)
y los binarios sin zlib (candidatos a pose 0x1166, 21 bytes: u32 map_id, u32 pose_id, u8 update,
f32 x, f32 y, f32 phi) para comparar sus cadencias.
"""
from __future__ import annotations
import math
import struct
import time
from collections import deque

POSE_LEN = 21
RING_MAX = 500
INTERVALS_N = 50
LOG_RATE_PER_S = 20.0
LOG_MAX_LINES = 2000


def _fmt(v: float):
    """Redondea; NaN/inf -> None (JSON no los admite: la lectura big-endian de bytes al azar los da)."""
    return round(v, 4) if math.isfinite(v) else None


def decode_pose(buf: bytes, endian: str) -> dict | None:
    """Decodifica los 21 bytes con '<' (little) o '>' (big)."""
    if len(buf) != POSE_LEN:
        return None
    mid, pid, upd, x, y, phi = struct.unpack(endian + "IIBfff", buf)
    return {"map_id": mid, "pose_id": pid, "update": upd,
            "x": _fmt(x), "y": _fmt(y), "phi": _fmt(phi)}


def _plausible(d: dict) -> bool:
    """Heurística solo informativa (se registran siempre las dos lecturas)."""
    fl = (d["x"], d["y"], d["phi"])
    if any(v is None for v in fl):
        return False
    return (d["update"] in (0, 1) and d["map_id"] < 1 << 28 and d["pose_id"] < 1 << 28
            and all(math.isfinite(v) and (v == 0 or abs(v) > 1e-9) for v in fl)
            and abs(d["x"]) < 1000 and abs(d["y"]) < 1000 and abs(d["phi"]) < 20)


class FrameCapture:
    def __init__(self, enabled: bool = False, log=print, clock=time.monotonic, wall=time.time):
        self.enabled = bool(enabled)
        self.log = log
        self._clock, self._wall = clock, wall
        self.reset()

    def reset(self):
        self.ring = deque(maxlen=RING_MAX)
        self.count = {"zlib": 0, "binary": 0}
        self._times = {"zlib": deque(maxlen=INTERVALS_N + 1), "binary": deque(maxlen=INTERVALS_N + 1)}
        self._tokens, self._tok_t = LOG_RATE_PER_S, self._clock()
        self._log_lines = 0
        self.log_suppressed = 0

    @staticmethod
    def classify(payload: bytes) -> str | None:
        """'zlib' (mapa), 'binary' (candidato pose) o None (JSON u otra cosa)."""
        has = b"syn_no_cache" in payload
        if b"\x78\x9c" in payload and (has or b"sweeper-map" in payload):
            return "zlib"
        if has or (b"sweeper-map" in payload and payload.lstrip()[:1] != b"{"):
            return "binary"
        return None

    def observe(self, payload: bytes):
        if not self.enabled:
            return
        kind = self.classify(payload)
        if kind is None:
            return
        now, wall = self._clock(), self._wall()
        self.count[kind] += 1
        self._times[kind].append(now)
        ent = {"n": self.count[kind], "kind": kind, "mono": round(now, 3), "wall": round(wall, 3),
               "len": len(payload), "head": payload[:32].hex()}
        if kind == "binary":
            tail = payload[-POSE_LEN:]
            le, be = decode_pose(tail, "<"), decode_pose(tail, ">")
            if le:
                ent["exact21"] = len(payload) == POSE_LEN
                ent["le"], ent["be"] = le, be
                ent["plausible"] = ("le" if _plausible(le) else "") + ("be" if _plausible(be) else "") or "none"
        self.ring.append(ent)
        self._log(kind, ent)

    def stats(self, kind: str) -> dict:
        t = list(self._times[kind])
        gaps = [b - a for a, b in zip(t, t[1:])]
        out = {"count": self.count[kind], "intervals": len(gaps)}
        if gaps:
            out.update(mean_s=round(sum(gaps) / len(gaps), 3), min_s=round(min(gaps), 3),
                       max_s=round(max(gaps), 3))
        return out

    def summary(self) -> dict:
        return {"enabled": self.enabled, "zlib": self.stats("zlib"), "binary": self.stats("binary"),
                "ring_size": len(self.ring), "ring_max": RING_MAX,
                "log_lines": self._log_lines, "log_suppressed": self.log_suppressed}

    def snapshot(self, last: int = 50) -> dict:
        return {**self.summary(), "frames": list(self.ring)[-last:]}

    def _log(self, kind: str, ent: dict):
        now = self._clock()
        self._tokens = min(LOG_RATE_PER_S, self._tokens + (now - self._tok_t) * LOG_RATE_PER_S)
        self._tok_t = now
        if self._tokens < 1.0 or self._log_lines >= LOG_MAX_LINES:
            self.log_suppressed += 1
            return
        self._tokens -= 1.0
        self._log_lines += 1
        st = self.stats(kind)
        iv = (f" dt mean/min/max={st['mean_s']}/{st['min_s']}/{st['max_s']}s"
              if "mean_s" in st else "")
        extra = f" le={ent['le']} be={ent['be']} ok={ent['plausible']}" if "le" in ent else ""
        self.log(f"  [framecap] {kind} #{ent['n']} len={ent['len']} head={ent['head']}{iv}{extra}")
        if self._log_lines == LOG_MAX_LINES:
            self.log("  [framecap] tope de líneas de log alcanzado; sigue el anillo en /api/debug/frames")
