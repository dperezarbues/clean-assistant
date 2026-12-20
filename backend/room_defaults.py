"""Ajustes recordados por habitación (succión, agua, mopa, doble pasada) por mapa.

Se guardan en room_defaults.json {mapid: {room_id: {fan, water, mop, twice}}}. Se actualizan al
guardar un horario y al lanzar una limpieza de habitaciones; el editor de horarios los usa para
rellenar una habitación al marcarla.
"""
from __future__ import annotations
import json
import os

from conga_core import commands as cmd


def clean(s: dict | None) -> dict | None:
    """Ajustes válidos {fan, water, mop, twice} (None si no hay nada utilizable)."""
    s = s or {}
    out = {}
    for key, table in (("fan", cmd.FAN), ("water", cmd.WATER), ("mop", cmd.MOP)):
        if s.get(key) in table:
            out[key] = s[key]
    if "twice" in s:
        out["twice"] = bool(s["twice"])
    return out or None


class RoomDefaults:
    def __init__(self, path: str = "room_defaults.json"):
        self.path = path
        self.data: dict = {}
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                self.data = d
        except Exception:
            self.data = {}

    def _save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def get(self, mapid) -> dict:
        return {int(k): dict(v) for k, v in (self.data.get(str(mapid)) or {}).items()}

    def set(self, mapid, room, settings) -> bool:
        s = clean(settings)
        if s is None or room is None:
            return False
        m = self.data.setdefault(str(mapid), {})
        cur = m.get(str(int(room)), {})
        new = {**cur, **s}
        if new == cur:
            return False
        m[str(int(room))] = new
        return True

    def update(self, mapid, items: dict) -> int:
        """items {room_id: settings}. Devuelve cuántas habitaciones cambiaron (y persiste)."""
        n = 0
        for room, st in (items or {}).items():
            try:
                if self.set(mapid, int(room), st):
                    n += 1
            except (TypeError, ValueError):
                pass
        if n:
            self._save()
        return n
