"""Secuenciador de limpiezas de varios pasos (notas/32, sección 3.2).

Máquina de estados persistida y dirigida por `tick()` (desde el bucle de 2 s de app.py), sin
`await`: así reanuda tras reiniciar CA y se prueba con reloj y robot falsos. Módulo puro: todo
lo externo entra por el `driver` inyectado:

  driver.state()                       -> objeto tipo RobotState (online, state, work_mode, battery,
                                          fault, warning...)
  driver.send(control)                 -> envía un control al robot
  driver.start_zones(ids, twice)       -> lanza la limpieza por zonas (app._clean_zones, coroutine
                                          programada); puede devolver {"ok": False, "error": ...}
  driver.resend_restricted()           -> reenvía nogo/nomop antes de cada paso
  driver.notify(event: dict)           -> evento de notificación (sensor HA / ntfy)
  driver.zones_missing(ids) (opcional) -> ids de zona que ya no existen en el mapa activo
  driver.on_launch(label, step) (opc.) -> p. ej. marcar la limpieza como "manual" en el historial

Fases por paso: PREFLIGHT -> APPLY -> LAUNCH -> WAIT_START -> RUNNING -> WAIT_END -> SETTLE.
NUNCA avanza solo porque el robot diga `docked` (puede estar recargando a mitad de paso, wm 33):
exige haber visto `cleaning` >= MIN_ACTIVE_S, wm != 33 y gap_s sin volver a limpiar.
"""
from __future__ import annotations
import json
import os
import time
from datetime import datetime

from conga_core import commands as cmd
from . import steps as S

PREFLIGHT, APPLY, LAUNCH = "PREFLIGHT", "APPLY", "LAUNCH"
WAIT_START, RUNNING, WAIT_END, SETTLE, END = "WAIT_START", "RUNNING", "WAIT_END", "SETTLE", "END"

# tiempos (s)
PREF_SPACING_S = 0.3        # entre set_preference
APPLY_SETTLE_S = 0.5        # tras la última preferencia, antes de lanzar
HOLD_MAX_S = 600            # robot ocupado / sin conexión antes de empezar el paso
BATT_HOLD_MAX_S = 3 * 3600  # esperando a que cargue hasta el mínimo
START_TIMEOUT_S = {"zones": 45, "rooms": 60, "all": 60}   # zonas: _clean_zones tarda ~25 s en llegar a wm 30
MAX_RELAUNCH = 2
MIN_ACTIVE_S = 60           # limpiando menos que esto y en la base = interrumpido, no terminado
HOLD_PAUSE_MAX_S = 4 * 3600
RECHARGE_MAX_S = 3 * 3600
OFFLINE_MAX_S = 600
IDLE_TOL_S = 20             # parado fuera de la base (ni limpia ni vuelve) = interrumpido
RUN_MAX_AGE_S = 8 * 3600
RECHARGE_WM = 33            # recargar y continuar
MISSED_LOOKBACK_S = 3600    # tras la gracia, aún se avisa de "perdida" durante una hora
DEFAULT_GRACE_MIN = 10
_ACTIVE_STATES = ("cleaning", "paused", "returning")
_DAYS = ("lun", "mar", "mie", "jue", "vie", "sab", "dom")      # datetime.weekday(): lunes = 0


class MemStore:
    def __init__(self, blob=None):
        self.blob = blob

    def load(self):
        return json.loads(json.dumps(self.blob)) if self.blob else None

    def save(self, blob):
        self.blob = json.loads(json.dumps(blob))


class FileStore:
    """sequence_run.json, escritura atómica."""
    def __init__(self, path="sequence_run.json"):
        self.path = path

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def save(self, blob):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(blob, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception:
            pass


class Sequencer:
    def __init__(self, driver, store=None, now=time.time):
        self.d = driver
        self.store = store or MemStore()
        self.now = now
        blob = self.store.load() or {}
        self.run: dict | None = blob.get("run")
        self.last_fired: dict = blob.get("last_fired") or {}

    # ---------- estado / persistencia ----------
    @property
    def active(self) -> bool:
        return bool(self.run and self.run.get("status") == "running")

    def snapshot(self) -> dict:
        r = self.run
        if not r:
            return {"status": "idle", "plan_id": None, "name": "", "idx": 0, "steps_total": 0,
                    "step_label": "", "phase": "", "started_ts": None, "error": None, "origin": None}
        n = len(r["steps"])
        i = min(r["idx"], n - 1) if n else 0
        return {"status": r["status"], "plan_id": r.get("plan_id"), "name": r.get("name", ""),
                "idx": r["idx"], "steps_total": n,
                "step_label": r["steps"][i]["label"] if n else "", "phase": r["phase"],
                "started_ts": r.get("started_ts"), "error": r.get("error"), "origin": r.get("origin")}

    def _save(self):
        self.store.save({"run": self.run, "last_fired": self.last_fired})

    def _emit(self, event, message="", **extra):
        ev = {"event": event, "message": message, **self.snapshot(), **extra}
        if self.run:
            ev["once"] = bool(self.run.get("once"))
        try:
            self.d.notify(ev)
        except Exception:
            pass

    # ---------- arranque ----------
    def start(self, steps, name="", origin="manual", plan_id=None, once=False) -> dict:
        if self.active:
            return {"ok": False, "error": "ya hay una secuencia en curso"}
        errs = S.validate_steps(list(steps or []))
        if errs:
            return {"ok": False, "error": "; ".join(errs)}
        norm = [S.normalize_step(s, i + 1) for i, s in enumerate(steps)]
        now = self.now()
        self.run = {"run_id": f"{int(now)}-{plan_id or 'manual'}", "plan_id": plan_id, "name": name or "Secuencia",
                    "origin": origin, "once": bool(once), "steps": norm, "idx": 0, "phase": PREFLIGHT,
                    "phase_ts": now, "started_ts": now, "status": "running", "error": None}
        self._reset_step()
        self._save()
        self._emit("started", f"{self.run['name']}: {len(norm)} paso(s)")
        return {"ok": True, "run_id": self.run["run_id"]}

    def start_plan(self, plan: dict, origin="schedule") -> dict:
        return self.start(S.steps_of(plan), plan.get("name", ""), origin, plan.get("id"), bool(plan.get("once")))

    def _reset_step(self):
        r = self.run
        r.update(attempts=0, saw_active=False, active_ts=None, apply_i=0, apply_ts=None, hold_since=None,
                 hold_reason=None, offline_since=None, pause_since=None, idle_since=None, skipping=False)

    # ---------- reanudar tras reiniciar ----------
    def resume(self):
        """Tras cargar sequence_run.json: reconcilia por fase, nunca relanza a ciegas."""
        r = self.run
        if not self.active:
            return
        now = self.now()
        if now - r["started_ts"] > RUN_MAX_AGE_S:
            return self._finish("failed", "secuencia caducada tras reiniciar (más de 8 h)")
        ph = r["phase"]
        if ph in (PREFLIGHT, APPLY):
            r["phase"], r["phase_ts"], r["apply_i"] = PREFLIGHT, now, 0
        elif ph == LAUNCH:
            r["phase"] = WAIT_START
        r["offline_since"] = None
        self._save()
        self._emit("resumed", f"reanudada en {r['phase']}")

    # ---------- eventos humanos ----------
    def user_event(self, kind: str):
        """stop/home/cancel desde CA, HA, app del fabricante o botón: aborta el resto."""
        if self.active and kind in ("stop", "home", "cancel"):
            self._finish("aborted", f"detenida por el usuario ({kind})")

    def skip(self) -> dict:
        """Termina el paso actual (home) y sigue con el siguiente en vez de abortar."""
        if not self.active:
            return {"ok": False, "error": "no hay secuencia en curso"}
        r = self.run
        r["skipped"] = r.get("skipped", 0) + 1
        if r["phase"] in (PREFLIGHT, APPLY, LAUNCH):
            self._emit("step_skipped", r["steps"][r["idx"]]["label"])
            self._advance()
            return {"ok": True}
        try:
            self.d.send(cmd.home())     # directo al robot: no pasa por user_event
        except Exception as e:
            return {"ok": False, "error": str(e)}
        r["skipping"] = True
        r["phase"], r["phase_ts"], r["saw_active"] = WAIT_END, self.now(), True
        self._save()
        return {"ok": True}

    # ---------- horarios ----------
    def check_schedules(self, plans) -> list[str]:
        """Dispara los planes CA vencidos (ventana [hora, hora+late_grace_min]); persiste el sello
        del minuto para no duplicar tras reiniciar; avisa de los perdidos. Devuelve ids lanzados."""
        started = []
        now = self.now()
        now_dt = datetime.fromtimestamp(now)
        for plan in plans or []:
            pid = plan.get("id")
            if not pid or plan.get("enable") is False:
                continue
            slot = self._slot(plan, now_dt)
            if slot is None:
                continue
            stamp = slot.strftime("%Y-%m-%d %H:%M")
            if self.last_fired.get(pid) == stamp:
                continue
            elapsed = now - slot.timestamp()
            grace = float(plan.get("late_grace_min", DEFAULT_GRACE_MIN)) * 60
            if elapsed < 0:
                continue
            if elapsed <= grace:
                st = self.d.state()
                if self.active or not getattr(st, "online", True):
                    continue                      # reintenta mientras dure la gracia
                self.last_fired[pid] = stamp
                res = self.start_plan(plan, "schedule")
                if res.get("ok"):
                    started.append(pid)
                else:
                    self._save()
            elif elapsed <= grace + MISSED_LOOKBACK_S:
                self.last_fired[pid] = stamp
                self._missed(plan)
        return started

    def _slot(self, plan, now_dt):
        t = plan.get("time")
        try:
            hh, mm = (int(x) for x in str(t).split(":"))
        except Exception:
            return None
        if plan.get("once"):
            try:
                day = datetime.strptime(plan["date"], "%Y-%m-%d").date()
            except Exception:
                days = plan.get("days") or []
                if _DAYS[now_dt.weekday()] not in days:
                    return None
                day = now_dt.date()
        else:
            if _DAYS[now_dt.weekday()] not in (plan.get("days") or []):
                return None
            day = now_dt.date()
        return datetime(day.year, day.month, day.day, hh, mm)

    def _missed(self, plan):
        msg = f"{plan.get('name', plan['id'])}: no se ejecutó a su hora (robot sin conexión u ocupado)"
        if not self.active:
            self.run = {"run_id": f"{int(self.now())}-{plan['id']}", "plan_id": plan["id"],
                        "name": plan.get("name", ""), "origin": "schedule", "once": bool(plan.get("once")),
                        "steps": S.steps_of(plan), "idx": 0, "phase": END, "phase_ts": self.now(),
                        "started_ts": self.now(), "status": "missed", "error": msg}
        self._save()
        self._emit("missed", msg, plan_id=plan["id"], name=plan.get("name", ""),
                   once=bool(plan.get("once")))

    # ---------- terminación ----------
    def _finish(self, status, error=None, **extra):
        r = self.run
        r["status"], r["phase"], r["error"] = status, END, error
        self._save()
        self._emit(status, error or "", **extra)

    def _advance(self):
        r = self.run
        r["idx"] += 1
        if r["idx"] >= len(r["steps"]):
            r["idx"] = len(r["steps"]) - 1
            return self._finish("partial" if r.get("skipped") else "done")
        r["phase"], r["phase_ts"] = PREFLIGHT, self.now()
        self._reset_step()
        self._save()

    def _step_fail(self, reason, fatal=False, st=None):
        r = self.run
        step = r["steps"][r["idx"]]
        extra = {}
        if st is not None:
            extra = {"fault": getattr(st, "fault", None), "warning": getattr(st, "warning", None)}
        if fatal or step["on_fail"] == "abort":
            return self._finish("failed", f"{step['label']}: {reason}", **extra)
        r["skipped"] = r.get("skipped", 0) + 1
        self._emit("step_failed", f"{step['label']}: {reason} (omitido)", **extra)
        self._advance()

    def _hold(self, reason, maxs, st):
        r, now = self.run, self.now()
        if r.get("hold_since") is None or r.get("hold_reason") != reason:
            r["hold_since"], r["hold_reason"] = now, reason
            self._save()
            self._emit("hold", reason)
        elif now - r["hold_since"] > maxs:
            r["hold_since"] = None
            self._step_fail(f"{reason} (tiempo agotado)", st=st)

    # ---------- tick ----------
    def tick(self):
        r = self.run
        if not self.active:
            return
        now = self.now()
        st = self.d.state()
        if now - r["started_ts"] > RUN_MAX_AGE_S:
            return self._finish("failed", "secuencia caducada (más de 8 h)")
        online = bool(getattr(st, "online", True))
        if r["phase"] in (WAIT_START, RUNNING, WAIT_END, SETTLE):
            if not online:
                if r.get("offline_since") is None:
                    r["offline_since"] = now
                    self._save()
                elif now - r["offline_since"] > OFFLINE_MAX_S:
                    self._finish("failed", "robot sin conexión demasiado tiempo")
                return
            if r.get("offline_since") is not None:     # vuelve: el tiempo sin conexión no cuenta
                d = now - r["offline_since"]
                for k in ("phase_ts", "pause_since", "idle_since", "active_ts"):
                    if r.get(k) is not None:
                        r[k] += d
                r["offline_since"] = None
                self._save()
        getattr(self, "_t_" + r["phase"].lower())(r, st, now, online)

    def _step(self):
        return self.run["steps"][self.run["idx"]]

    def _t_preflight(self, r, st, now, online):
        step = self._step()
        if not online:
            return self._hold("robot sin conexión", HOLD_MAX_S, st)
        if getattr(st, "state", None) == "error":
            return self._step_fail(f"error del robot {getattr(st, 'fault', '')} {getattr(st, 'warning', '') or ''}".strip(),
                                   fatal=True, st=st)
        tgt = step["target"]
        if tgt["type"] == "zones" and hasattr(self.d, "zones_missing"):
            miss = self.d.zones_missing(tgt["zones"])
            if miss:
                return self._step_fail(f"zona(s) eliminada(s): {miss}")
        why = S.blocking_fault(step, getattr(st, "fault", None))
        if why:
            return self._step_fail(why, st=st)
        if getattr(st, "state", None) not in ("docked", "idle"):
            return self._hold(f"robot ocupado ({getattr(st, 'state', None)})", HOLD_MAX_S, st)
        bat = getattr(st, "battery", None)
        if bat is not None and bat < step["batt_min"]:
            return self._hold(f"batería {bat} % < {step['batt_min']} %", BATT_HOLD_MAX_S, st)
        r["hold_since"] = r["hold_reason"] = None
        r["phase"], r["phase_ts"], r["apply_i"], r["apply_ts"] = APPLY, now, 0, now
        self._save()
        self.d.resend_restricted()

    def _t_apply(self, r, st, now, online):
        step = self._step()
        if not online or getattr(st, "state", None) not in ("docked", "idle"):
            r["phase"], r["phase_ts"] = PREFLIGHT, now      # algo cambió: repetir comprobaciones
            self._save()
            return
        prefs, launch = S.split_controls(S.controls_for(step))
        while r["apply_i"] < len(prefs) and now >= r["apply_ts"]:
            self.d.send(prefs[r["apply_i"]])
            r["apply_i"] += 1
            r["apply_ts"] = now + (PREF_SPACING_S if r["apply_i"] < len(prefs) else APPLY_SETTLE_S)
            self._save()
            if r["apply_i"] < len(prefs):
                break                                   # el siguiente, en otro tick (>= 0,3 s)
        if r["apply_i"] >= len(prefs) and now >= r["apply_ts"]:
            self._launch(r, step, launch, now)

    def _launch(self, r, step, launch, now):
        r["phase"], r["phase_ts"] = LAUNCH, now
        self._save()                                    # LAUNCH interrumpido = WAIT_START al reanudar
        r["attempts"] += 1
        hook = getattr(self.d, "on_launch", None)
        try:
            if hook:
                hook(f"{r['name']} · paso {r['idx'] + 1}/{len(r['steps'])}", step)
            res = None
            if isinstance(launch, tuple):
                res = self.d.start_zones(launch[1], launch[2])
            else:
                self.d.send(launch)
            if isinstance(res, dict) and res.get("ok") is False:
                return self._step_fail(f"no arrancó: {res.get('error')}")
        except Exception as e:
            return self._step_fail(f"no se pudo lanzar: {e}")
        r["phase"], r["phase_ts"] = WAIT_START, now
        self._save()
        if r["attempts"] == 1:
            self._emit("step_started", step["label"])

    def _t_wait_start(self, r, st, now, online):
        step = self._step()
        s = getattr(st, "state", None)
        if s == "error":
            return self._step_fail(f"error del robot {getattr(st, 'fault', '')}", fatal=True, st=st)
        if s == "cleaning":
            r["phase"], r["phase_ts"], r["saw_active"], r["active_ts"] = RUNNING, now, True, now
            self._save()
            return
        if now - r["phase_ts"] > START_TIMEOUT_S.get(step["target"]["type"], 60):
            if r["attempts"] > MAX_RELAUNCH:
                return self._step_fail("el robot no arrancó (¿horas de silencio, depósito o ocupado?)", st=st)
            _, launch = S.split_controls(S.controls_for(step))
            self._launch(r, step, launch, now)

    def _t_running(self, r, st, now, online):
        s = getattr(st, "state", None)
        if s == "error":
            return self._step_fail(f"error del robot {getattr(st, 'fault', '')} {getattr(st, 'warning', '') or ''}".strip(),
                                   fatal=True, st=st)
        if s == "cleaning":
            r["pause_since"] = r["idle_since"] = None
            if r.get("active_ts") is None:
                r["active_ts"] = now
        elif s == "paused":
            if r.get("pause_since") is None:
                r["pause_since"] = now
            elif now - r["pause_since"] > HOLD_PAUSE_MAX_S:
                return self._step_fail("en pausa demasiado tiempo", fatal=True, st=st)
        elif s == "docked":
            r["phase"], r["phase_ts"], r["idle_since"] = WAIT_END, now, None
            self._save()
        elif s != "returning":
            self._idle(r, now)

    def _idle(self, r, now):
        if r.get("idle_since") is None:
            r["idle_since"] = now
        elif now - r["idle_since"] > IDLE_TOL_S:
            self._finish("aborted", "interrumpida: el robot se detuvo fuera de la base")

    def _t_wait_end(self, r, st, now, online):
        s = getattr(st, "state", None)
        if s == "error":
            return self._step_fail(f"error del robot {getattr(st, 'fault', '')}", fatal=True, st=st)
        if s in _ACTIVE_STATES:
            r["phase"], r["phase_ts"], r["idle_since"] = RUNNING, now, None
            self._save()
        elif s == "docked":
            if getattr(st, "work_mode", None) == RECHARGE_WM:        # recarga a mitad de paso
                if now - r["phase_ts"] > RECHARGE_MAX_S:
                    self._step_fail("recarga demasiado larga", fatal=True, st=st)
                return
            if not r.get("skipping") and now - (r.get("active_ts") or now) < MIN_ACTIVE_S:
                return self._finish("aborted", "interrumpida: en la base tras menos de 1 min limpiando")
            r["phase"], r["phase_ts"] = SETTLE, now
            self._save()
        else:
            self._idle(r, now)

    def _t_settle(self, r, st, now, online):
        s = getattr(st, "state", None)
        if s == "error":
            return self._step_fail(f"error del robot {getattr(st, 'fault', '')}", fatal=True, st=st)
        if s in _ACTIVE_STATES or (s == "docked" and getattr(st, "work_mode", None) == RECHARGE_WM):
            r["phase"], r["phase_ts"] = (RUNNING if s in _ACTIVE_STATES else WAIT_END), now
            self._save()
        elif s == "docked":
            if now - r["phase_ts"] >= self._step()["gap_s"]:
                self._emit("step_done", self._step()["label"])
                self._advance()
        else:
            r["phase"], r["phase_ts"] = WAIT_END, now
            self._save()
