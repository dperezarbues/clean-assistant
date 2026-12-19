"""Puntos aprendidos (learned spots, notes/27): sitios de un mapa donde el robot se topa repetidamente
con un cable / queda atascado. Solo APRENDE y MUESTRA; no crea zonas (opcional, fuera de este modulo).

Persistencia: spots.json plano en DATA_DIR, {"v": 1, "next_id", "spots": [...], "runs": [...]},
escritura atomica (tmp + os.replace), version comprobada al cargar (otra version -> se ignora y se
copia a <path>.v<N>.bak), carga tolerante. Tope 200 puntos por mapa, 50 registros de limpieza.

API (SpotStore(path)):
  add_run(mapid, run_id, evidence, now=None) -> [spot ids tocados]   (idempotente por run_id)
      evidence = {"trail":    [(t, x, y), ...]            recorrido del robot (m, mundo)
                  "objects":  [{"type", "x", "y", ...}]   objetos IA fusionados (map['objects'])
                  "dwell":    [(x, y, t0, t1), ...]       spot_events.detect_dwell
                  "faults":   [(x, y, code, t), ...]      fallos terminales 510/514 con la pose
                  "dilemmas": [(x, y, theta, kind, dur_ms, t), ...]}   (log parser, C1c)
      Todas las claves son opcionales.
  spots_for_map(mapid, include_retired=False) -> [spot]    (mas puntuacion primero)
  get(id) -> spot | None
  dismiss(id, days=30)        days=None -> para siempre
  approve(id, zone_id=None)   solo estado (+ zone_id); crear la zona NO es cosa de este modulo
  retire(id)
  remove_map(mapid) -> n eliminados
  export_data() / import_data(d)   para exportar/importar configuracion
spot = {id, mapid, x, y, wsum, kinds{wire,object,escape,stuck,dwell}, score, runs_hit[],
        runs_passed_clean[], clean_streak, clean_since_approval, first_run, last_run, last_seen,
        updated, status, dismissed_until, zone_id, note}
status: candidate | proposed | approved | dismissed | retired
"""
from __future__ import annotations
import json
import math
import os
import tempfile
import threading
import time

SCHEMA_VERSION = 1

PARAMS = {
    "cluster_r_m": 0.3,           # radio de fusion voraz (centro = media ponderada)
    "w_wire": 1.0,                # objeto IA tipo cable (1003)
    "w_object": 0.3,              # otro objeto IA (se muestra, no se propone solo)
    "w_escape": 1.5,              # dilema / escape
    "w_stuck": 2.0,               # fallo terminal 510/514
    "w_dwell": 0.5,
    "w_dwell_corroborated": 0.5,  # extra si otro evento de la misma limpieza esta a < corroborate_r_m
    "corroborate_r_m": 0.5,
    "run_cap": 2.5,               # maximo de puntuacion que suma una limpieza a un punto
    "clean_pass_r_m": 0.4,        # la traza paso a < esto sin evento -> pasada limpia
    "clean_pass_factor": 0.6,
    "half_life_days": 14.0,
    "retire_below": 0.4,
    "retire_clean_passes": 3,     # pasadas limpias consecutivas
    "propose_score": 1.8,
    "propose_runs": 2,
    "dismiss_days": 30,
    "max_spots_per_map": 200,
    "max_runs": 50,
    "wire_type": 1003,
}

KINDS = ("wire", "object", "escape", "stuck", "dwell")
STATUSES = ("candidate", "proposed", "approved", "dismissed", "retired")
_DAY = 86400.0


def _d(ax, ay, bx, by):
    return math.hypot(ax - bx, ay - by)


class SpotStore:
    def __init__(self, path: str = "spots.json", params: dict | None = None):
        self.path = path
        self.P = dict(PARAMS, **(params or {}))
        self.spots: list[dict] = []
        self.runs: list[dict] = []
        self.next_id = 1
        self._lock = threading.RLock()
        self._load()

    # ---------- persistencia ----------
    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            return
        if not isinstance(d, dict) or d.get("v") != SCHEMA_VERSION:
            try:                                   # no pisar datos de otra version sin copia
                bak = f"{self.path}.v{d.get('v') if isinstance(d, dict) else 'x'}.bak"
                if not os.path.exists(bak):
                    os.replace(self.path, bak)
            except Exception:
                pass
            return
        sp = d.get("spots")
        rn = d.get("runs")
        self.spots = [s for s in sp if isinstance(s, dict) and "id" in s] if isinstance(sp, list) else []
        self.runs = [r for r in rn if isinstance(r, dict)] if isinstance(rn, list) else []
        try:
            self.next_id = max([int(d.get("next_id", 1))] + [int(s["id"]) + 1 for s in self.spots])
        except Exception:
            self.next_id = 1

    def _save(self):
        d = {"v": SCHEMA_VERSION, "next_id": self.next_id, "spots": self.spots, "runs": self.runs}
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".spots-", suffix=".tmp",
                                       dir=os.path.dirname(os.path.abspath(self.path)))
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except Exception:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except Exception:
                    pass

    # ---------- consultas ----------
    def get(self, sid):
        with self._lock:
            return next((s for s in self.spots if s["id"] == int(sid)), None)

    def spots_for_map(self, mapid, include_retired: bool = False):
        with self._lock:
            self._expire_dismissals(time.time())
            out = [s for s in self.spots if s.get("mapid") == mapid
                   and (include_retired or s["status"] != "retired")]
        return sorted(out, key=lambda s: -s["score"])

    # ---------- acciones del usuario ----------
    def dismiss(self, sid, days=30):
        with self._lock:
            s = self.get(sid)
            if not s:
                return None
            s["status"] = "dismissed"
            s["dismissed_until"] = None if days is None else time.time() + float(days) * _DAY
            self._save()
            return s

    def approve(self, sid, zone_id=None):
        with self._lock:
            s = self.get(sid)
            if not s:
                return None
            s["status"] = "approved"
            s["zone_id"] = zone_id
            s["dismissed_until"] = None
            s["clean_since_approval"] = 0
            self._save()
            return s

    def retire(self, sid):
        with self._lock:
            s = self.get(sid)
            if not s:
                return None
            s["status"] = "retired"
            self._save()
            return s

    def remove_map(self, mapid) -> int:
        with self._lock:
            n = len(self.spots)
            self.spots = [s for s in self.spots if s.get("mapid") != mapid]
            self.runs = [r for r in self.runs if r.get("mapid") != mapid]
            self._save()
            return n - len(self.spots)

    def export_data(self):
        with self._lock:
            return json.loads(json.dumps({"v": SCHEMA_VERSION, "next_id": self.next_id,
                                          "spots": self.spots, "runs": self.runs}))

    def import_data(self, d) -> bool:
        if not isinstance(d, dict) or d.get("v") != SCHEMA_VERSION:
            return False
        with self._lock:
            self.spots = [s for s in d.get("spots", []) if isinstance(s, dict) and "id" in s]
            self.runs = [r for r in d.get("runs", []) if isinstance(r, dict)]
            self.next_id = max([int(d.get("next_id", 1))] + [int(s["id"]) + 1 for s in self.spots])
            self._save()
        return True

    # ---------- aprendizaje ----------
    def _expire_dismissals(self, now):
        for s in self.spots:
            du = s.get("dismissed_until")
            if s["status"] == "dismissed" and du is not None and now >= du:
                s["status"] = "candidate"
                s["dismissed_until"] = None
                self._reeval(s)

    def _reeval(self, s):
        """candidate <-> proposed segun puntuacion y limpiezas distintas (aprobados/descartados no)."""
        if s["status"] in ("candidate", "proposed"):
            ok = (s["score"] >= self.P["propose_score"]
                  and len(set(s["runs_hit"])) >= self.P["propose_runs"])
            s["status"] = "proposed" if ok else "candidate"

    def _events(self, ev):
        P = self.P
        out = []                                     # (x, y, kind, weight)
        for o in ev.get("objects") or []:
            try:
                x, y = float(o["x"]), float(o["y"])
            except (KeyError, TypeError, ValueError):
                continue
            wire = o.get("type") == P["wire_type"]
            out.append((x, y, "wire" if wire else "object", P["w_wire"] if wire else P["w_object"]))
        for e in ev.get("dilemmas") or []:
            out.append((float(e[0]), float(e[1]), "escape", P["w_escape"]))
        for e in ev.get("faults") or []:
            out.append((float(e[0]), float(e[1]), "stuck", P["w_stuck"]))
        others = list(out)
        for e in ev.get("dwell") or []:
            x, y = float(e[0]), float(e[1])
            w = P["w_dwell"]
            if any(_d(x, y, o[0], o[1]) <= P["corroborate_r_m"] for o in others):
                w += P["w_dwell_corroborated"]
            out.append((x, y, "dwell", w))
        return out

    def add_run(self, mapid, run_id, evidence, now=None):
        P = self.P
        now = time.time() if now is None else float(now)
        evidence = evidence or {}
        with self._lock:
            if any(r.get("run_id") == run_id and r.get("mapid") == mapid for r in self.runs):
                return []                            # ya procesada
            mine = [s for s in self.spots if s.get("mapid") == mapid]
            # 1. caducidad temporal (vida media) de todo lo no aprobado
            for s in mine:
                dt = max(0.0, now - s.get("updated", now)) / _DAY
                if s["status"] != "approved" and dt > 0:
                    s["score"] *= 0.5 ** (dt / P["half_life_days"])
                s["updated"] = now
            # 2. asignar eventos a puntos (voraz, centro = media ponderada)
            hits = {}                                # id -> {kind: weight}
            for x, y, kind, w in self._events(evidence):
                best, bd = None, P["cluster_r_m"]
                for s in mine:
                    if s["status"] == "retired":
                        continue
                    dd = _d(x, y, s["x"], s["y"])
                    if dd <= bd:
                        best, bd = s, dd
                if best is None:
                    best = {"id": self.next_id, "mapid": mapid, "x": x, "y": y, "wsum": 0.0,
                            "kinds": {k: 0 for k in KINDS}, "score": 0.0, "runs_hit": [],
                            "runs_passed_clean": [], "clean_streak": 0, "clean_since_approval": 0,
                            "first_run": run_id, "last_run": run_id, "last_seen": now,
                            "updated": now, "status": "candidate", "dismissed_until": None,
                            "zone_id": None, "note": None}
                    self.next_id += 1
                    self.spots.append(best)
                    mine.append(best)
                tw = best["wsum"] + w
                best["x"] = (best["x"] * best["wsum"] + x * w) / tw if best["wsum"] else x
                best["y"] = (best["y"] * best["wsum"] + y * w) / tw if best["wsum"] else y
                best["wsum"] = tw
                h = hits.setdefault(best["id"], {})
                h[kind] = max(h.get(kind, 0.0), w)   # un evento por tipo y punto en la limpieza
            # 3. puntos con evento: sumar (tope por limpieza)
            for s in mine:
                h = hits.get(s["id"])
                if not h:
                    continue
                s["score"] += min(P["run_cap"], sum(h.values()))
                for k in h:
                    s["kinds"][k] = s["kinds"].get(k, 0) + 1
                s["runs_hit"].append(run_id)
                s["last_run"], s["last_seen"], s["clean_streak"] = run_id, now, 0
                if s["status"] == "approved":
                    s["clean_since_approval"] = 0
            # 4. evidencia negativa: la traza paso cerca y no hubo evento
            trail = [(float(p[1]), float(p[2])) for p in evidence.get("trail") or []]
            if trail:
                for s in mine:
                    if s["id"] in hits or s["status"] == "retired":
                        continue
                    if any(_d(px, py, s["x"], s["y"]) <= P["clean_pass_r_m"] for px, py in trail):
                        s["score"] *= P["clean_pass_factor"]
                        s["clean_streak"] += 1
                        s["runs_passed_clean"].append(run_id)
                        if s["status"] == "approved":
                            s["clean_since_approval"] = s.get("clean_since_approval", 0) + 1
            # 5. estado: retirar / proponer (los aprobados nunca se retiran solos)
            for s in mine:
                if s["status"] in ("approved", "retired"):
                    continue
                if s["status"] != "dismissed" and s["id"] not in hits and (
                        s["score"] < P["retire_below"] or s["clean_streak"] >= P["retire_clean_passes"]):
                    s["status"] = "retired"
                    continue
                self._reeval(s)
            self._expire_dismissals(now)
            for s in mine:
                s["score"] = round(s["score"], 4)
                s["runs_hit"] = s["runs_hit"][-50:]
                s["runs_passed_clean"] = s["runs_passed_clean"][-50:]
            # 6. topes
            self._cap(mapid)
            self.runs.append({"run_id": run_id, "mapid": mapid, "t": now})
            self.runs = self.runs[-P["max_runs"]:]
            self._save()
            return sorted(hits)

    def _cap(self, mapid):
        mine = [s for s in self.spots if s.get("mapid") == mapid]
        extra = len(mine) - self.P["max_spots_per_map"]
        if extra > 0:
            # primero retirados, luego menor puntuacion; los aprobados al final
            order = sorted(mine, key=lambda s: (s["status"] == "approved", s["status"] != "retired",
                                                s["score"]))
            drop = {s["id"] for s in order[:extra]}
            self.spots = [s for s in self.spots if s["id"] not in drop]
