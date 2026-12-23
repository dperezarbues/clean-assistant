"""Almacen de detecciones de la IA del robot por limpieza (nota 68, paso 1). Siempre activo, solo lectura:
no pide nada al robot.

Fuentes:
  - map15: campo 15 del mapa (ObjectDataInfo: clase, x, y en metros, lista fusionada; los ids reinician
    cada limpieza y no hay hora, la pone CA al verlo por primera vez).
  - push: evento push_ai_thing (solo con la pref robot_notices; sin x/y).
Duplicados: misma clase a menos de 0.3 m dentro de una limpieza se fusionan (count++). Los push se
fusionan por (limpieza, clase, obj_id). Persistente en DATA_DIR (JSON atomico).
"""
from __future__ import annotations

import json
import math
import os
import threading
import time

from .aiobjects import class_name

MERGE_M = 0.3
MAX_RECORDS = 2000


class DetectionStore:
    def __init__(self, path=None, run_fn=None, max_records=MAX_RECORDS):
        self.path = path
        self.run_fn = run_fn            # () -> id de la limpieza en curso (o None)
        self.max_records = max_records
        self._lock = threading.Lock()
        self._recs: list = []
        self._seq = 0
        self._last_run = None
        self._load()

    # --- persistencia ---
    def _load(self):
        if not self.path or not os.path.isfile(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            recs = [r for r in d.get("detections", []) if isinstance(r, dict) and "run" in r and "class" in r]
            self._recs = recs[-self.max_records:]
            self._seq = max([int(r.get("id", 0)) for r in self._recs] + [int(d.get("seq", 0))])
            self._last_run = d.get("last_run")
        except Exception:
            self._recs = []

    def _save(self):
        if not self.path:
            return
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"v": 1, "seq": self._seq, "last_run": self._last_run, "detections": self._recs}, f)
            os.replace(tmp, self.path)
        except Exception:
            pass

    # --- ingesta ---
    def _run(self):
        r = None
        try:
            r = self.run_fn() if self.run_fn else None
        except Exception:
            r = None
        if r is not None:
            self._last_run = str(r)
        return self._last_run or "norun"

    def _new(self, run, cls, x, y, now, source, obj_id):
        self._seq += 1
        rec = {"id": self._seq, "run": run, "class": cls, "name": class_name(cls), "x": x, "y": y,
               "first_seen": now, "last_seen": now, "count": 1, "source": source, "obj_id": obj_id}
        self._recs.append(rec)
        if len(self._recs) > self.max_records:
            del self._recs[:len(self._recs) - self.max_records]
        return rec

    def ingest_map_objects(self, objects, now=None) -> int:
        """Objetos del campo 15 de un frame de mapa. Devuelve cuantas detecciones nuevas/actualizadas."""
        now = time.time() if now is None else now
        changed = 0
        with self._lock:
            run = self._run()
            for o in objects or []:
                try:
                    cls, x, y = int(o["type"]), float(o["x"]), float(o["y"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not (math.isfinite(x) and math.isfinite(y)):
                    continue
                hit = None
                for r in reversed(self._recs):
                    if r["run"] == run and r["class"] == cls and r["x"] is not None \
                            and math.hypot(r["x"] - x, r["y"] - y) <= MERGE_M:
                        hit = r
                        break
                if hit is None:
                    self._new(run, cls, round(x, 3), round(y, 3), now, "map15", o.get("id"))
                    changed += 1
                else:
                    # mismo objeto ya visto (la lista fusionada se repite cada ~10 s): solo se refresca
                    # last_seen si pasa de un frame a otro con un id distinto no aporta nada; count solo
                    # sube cuando es otro objeto fusionado (otro id) dentro del radio.
                    if o.get("id") is not None and hit.get("obj_id") is not None and o.get("id") != hit.get("obj_id"):
                        hit["count"] += 1
                        hit["obj_id"] = o.get("id")
                        changed += 1
                    hit["last_seen"] = now
            if changed:
                self._save()
        return changed

    def add_push(self, n: dict, now=None):
        """push_ai_thing ya parseado (notices.parse_push_ai_thing): sin x/y."""
        now = (n.get("received_at") if isinstance(n, dict) else None) or (time.time() if now is None else now)
        try:
            cls = int(n.get("type"))
        except (TypeError, ValueError, AttributeError):
            return None
        with self._lock:
            run = self._run()
            for r in reversed(self._recs):
                if r["run"] == run and r["source"] == "push" and r["class"] == cls \
                        and r.get("obj_id") == n.get("obj_id"):
                    r["last_seen"] = now
                    r["count"] += 1
                    self._save()
                    return dict(r)
            rec = self._new(run, cls, None, None, now, "push", n.get("obj_id"))
            rec["room"] = n.get("room_name") or ""
            self._save()
            return dict(rec)

    # --- consulta ---
    def runs(self) -> list:
        with self._lock:
            seen = {}
            for r in self._recs:
                seen[r["run"]] = seen.get(r["run"], 0) + 1
            return [{"run": k, "count": v} for k, v in seen.items()][::-1]

    def list(self, run=None, limit=500) -> list:
        with self._lock:
            out = [dict(r) for r in self._recs if run in (None, "") or r["run"] == run]
        return out[-max(0, int(limit)):][::-1]
