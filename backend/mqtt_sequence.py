"""Secuencias de limpieza (horarios CA con varios pasos / zonas) en Home Assistant.

Mismo patrón que mqtt_zones.py: el puente (mqtt_bridge.py) solo llama a unos pocos ganchos.

  sensor        <uid>_sequence          estado idle|running|done|failed|aborted|missed + atributos
                                        (topic conga/<node>/sequence/state, retenido, JSON de atributos
                                        en conga/<node>/sequence/attrs)
  binary_sensor <uid>_sequence_attention  ON si la última secuencia acabó failed/missed (hasta la siguiente)
  button        <uid>_sequence_cancel   cancela la secuencia en curso
  button        <uid>_sequence_skip     termina el paso actual (home) y sigue con el siguiente
  command_topic conga/<node>/sequence_command   (payload `cancel` | `skip`)

El cambio de estado del sensor es el disparador de la automatización de avisos
(blueprints/automation/clean_assistant/notify_sequence.yaml): CA no tiene canal push propio.

Contrato con el secuenciador (solo este dict, lo entrega app.py vía `update(snapshot)`):
  {status, plan_id, name, idx, steps_total, step_label, phase, started_ts, error, origin}
  status: running | done | partial | failed | aborted | missed | idle (o None = nunca hubo)
  idx: 0-based o 1-based indiferente: se publica tal cual `idx` como "step" si el secuenciador lo da
  ya listo para mostrar; ver STEP_BASE.
"""
from __future__ import annotations

import json
import time

from backend.i18n import t

STATES = ("idle", "running", "done", "failed", "aborted", "missed")
ATTENTION = ("failed", "missed")
STEP_BASE = 1   # `idx` del snapshot es 0-based (como la lista de pasos) -> "paso 2/3" en HA


def _state_of(snap) -> str:
    st = (snap or {}).get("status")
    if (snap or {}).get("idle") or not st:
        return "idle"
    if st == "partial":          # algún paso saltado: para HA sigue siendo «terminada»
        return "done"
    return st if st in STATES else "idle"


class SequenceEntities:
    def __init__(self, bridge):
        self.b = bridge
        self.canceller = None      # callable() -> dict {"ok": bool, "error"?: str}
        self.skipper = None        # callable() -> dict
        self.plan_runner = None    # callable(plan_id) -> dict {"ok": bool, "error"?: str}; lo pone app.py
        self._last = None          # último snapshot (para republicar tras reconexión / discovery)
        self._sig = None

    # ---------- topics ----------
    @property
    def t_state(self) -> str:
        return f"conga/{self.b.node}/sequence/state"

    @property
    def t_attrs(self) -> str:
        return f"conga/{self.b.node}/sequence/attrs"

    @property
    def t_attn(self) -> str:
        return f"conga/{self.b.node}/sequence/attention"

    @property
    def topic(self) -> str:
        return f"conga/{self.b.node}/sequence_command"

    # ---------- discovery ----------
    def publish(self):
        b = self.b
        if not b.client:
            return
        uid, lang = b._current_uid(), b._lang()
        b._disc("sensor", f"{uid}_sequence", {
            "name": t(lang, "Secuencia"), "unique_id": f"{uid}_sequence",
            "state_topic": self.t_state, "json_attributes_topic": self.t_attrs,
            "device_class": "enum", "options": list(STATES), "icon": "mdi:playlist-play"})
        b._disc("binary_sensor", f"{uid}_sequence_attention", {
            "name": t(lang, "Secuencia necesita atención"), "unique_id": f"{uid}_sequence_attention",
            "state_topic": self.t_attn, "payload_on": "ON", "payload_off": "OFF",
            "device_class": "problem", "icon": "mdi:playlist-remove"})
        for key, label, icon in (("cancel", "Cancelar secuencia", "mdi:playlist-remove"),
                                 ("skip", "Saltar paso", "mdi:skip-next")):
            obj = f"{uid}_sequence_{key}"
            b._disc("button", obj, {
                "name": t(lang, label), "unique_id": obj, "command_topic": self.topic,
                "payload_press": key, "icon": icon})
        self._publish_state(force=True)

    def clear_all(self, uid: str):
        b = self.b
        for comp, obj in (("sensor", f"{uid}_sequence"), ("binary_sensor", f"{uid}_sequence_attention"),
                          ("button", f"{uid}_sequence_cancel"), ("button", f"{uid}_sequence_skip")):
            b._pub(f"{b.disc}/{comp}/{obj}/config", "")

    # ---------- estado ----------
    def update(self, snapshot):
        """Lo llama app.py en cada transición del secuenciador (snapshot = dict del contrato)."""
        self._last = dict(snapshot) if snapshot else None
        self._publish_state()

    def attrs(self, snap=None) -> dict:
        s = self._last if snap is None else snap
        s = s or {}
        idx = s.get("idx")
        started = s.get("started_ts")
        return {
            "plan": s.get("name") or s.get("plan_id"),
            "plan_id": s.get("plan_id"),
            "step": (idx + STEP_BASE) if isinstance(idx, int) else None,
            "steps": s.get("steps_total"),
            "step_label": s.get("step_label"),
            "phase": s.get("phase"),
            "started": (time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started))
                        if isinstance(started, (int, float)) and started else None),
            "last_error": s.get("error") or None,
            "origin": s.get("origin"),
        }

    def _publish_state(self, force=False):
        b = self.b
        if not b.client:
            return
        state = _state_of(self._last)
        attrs = self.attrs()
        sig = (state, json.dumps(attrs, sort_keys=True))
        if sig == self._sig and not force:
            return
        self._sig = sig
        # atributos primero: así una automatización que dispare con el estado ya los lee frescos
        b._pub(self.t_attrs, json.dumps(attrs))
        b._pub(self.t_state, state)
        b._pub(self.t_attn, "ON" if state in ATTENTION else "OFF")

    # ---------- comandos ----------
    def handle(self, payload: str):
        """Pulsación de cancelar / saltar."""
        b = self.b
        fn = {"cancel": self.canceller, "skip": self.skipper}.get(payload)
        if payload not in ("cancel", "skip"):
            b.log(f"[MQTT] secuencia: comando no válido '{payload}'")
            return
        if _state_of(self._last) != "running":
            b.log(f"[MQTT] secuencia {payload}: no hay secuencia en curso, ignorado")
            return
        if not fn:
            b.log(f"[MQTT] secuencia {payload}: sin manejador configurado")
            return
        res = fn() or {}
        b.log(f"[MQTT] secuencia {payload}: " + ("ok" if res.get("ok") else f"no se pudo ({res.get('error')})"))

    @staticmethod
    def is_sequence_plan(plan) -> bool:
        """Planes que ejecuta CA (exec=ca o varios pasos): su botón «Ejecutar» va al secuenciador."""
        if not plan:
            return False
        return plan.get("exec") == "ca" or len(plan.get("steps") or []) > 1

    def run_plan(self, plan) -> bool:
        """Gancho de `plan_run`: devuelve True si lo ha gestionado (plan CA / multi-paso)."""
        if not self.is_sequence_plan(plan):
            return False
        b = self.b
        if not self.plan_runner:
            b.log(f"[MQTT] plan '{plan.get('id')}': sin arrancador de secuencias configurado")
            return True
        if _state_of(self._last) == "running":
            b.log(f"[MQTT] plan '{plan.get('id')}': rechazado, ya hay una secuencia en curso")
            return True
        res = self.plan_runner(plan.get("id")) or {}
        b.log(f"[MQTT] ejecutar secuencia '{plan.get('name', plan.get('id'))}': "
              + ("ok" if res.get("ok") else f"no arrancó ({res.get('error')})"))
        return True
