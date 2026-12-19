"""Pasos de una secuencia/horario -> controles del robot (módulo puro, sin E/S).

Un paso = {id, label, target, settings, on_fail, gap_s, [batt_min]}:
  target   {"type": "rooms", "rooms": [ids]} | {"type": "zones", "zones": [ids]} | {"type": "all"}
  settings {"mode": vacuum|both|mop, "fan", "water", "mop", "twice"}
Los ajustes son POR PASO (v1): el robot recibe set_preference fan(1)/water(2)/mop(15) y luego la
orden de limpieza. "mode" es solo un atajo sobre esos tres números (notas/32, sección 2.3).
"""
from __future__ import annotations
import re

from conga_core import commands as cmd

MODES = ("vacuum", "both", "mop")
# Preajustes (rellenan lo que el paso no indique). "mop" (solo fregar) es INFERIDO: fan Eco + agua;
# falta comprobar en vivo (L6) que el robot acepta fan 0 / que no hace falta select_mode("Fregado").
PRESETS = {
    "vacuum": {"fan": "Normal", "water": "Off",   "mop": "Off"},
    "both":   {"fan": "Normal", "water": "Medio", "mop": "Estándar"},
    "mop":    {"fan": "Eco",    "water": "Medio", "mop": "Estándar"},
}
DEFAULT_GAP_S = 45
DEFAULT_BATT_MIN = 40
MAX_STEPS = 10
MAX_ZONES = 10          # set_area descarta en silencio más de 10 zonas
MIN_ZONE_POINTS = 3
MAX_GAP_S = 3600
ON_FAIL = ("abort", "skip")
TARGETS = ("rooms", "zones", "all")
_ALL_DAYS = ("lun", "mar", "mie", "jue", "vie", "sab", "dom")
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# faultCode que impiden un paso concreto (no son "error": state.fault solo trae avisos 5xx/21xx)
WATER_FAULTS = (521, 522, 525, 529, 566)
DUST_FAULTS = (503, 527, 2000, 2114)


def resolve_settings(settings: dict | None) -> dict:
    """Ajustes completos {mode, fan, water, mop, twice} a partir de los parciales del paso."""
    s = dict(settings or {})
    mode = s.get("mode")
    if mode not in MODES:   # sin modo: se deduce de agua/mopa
        mode = "vacuum" if s.get("water", "Off") == "Off" and s.get("mop", "Off") == "Off" else "both"
    base = PRESETS[mode]
    fan = s.get("fan") if s.get("fan") in cmd.FAN else base["fan"]
    if mode == "vacuum":
        water, mop = "Off", "Off"
    else:
        water = s.get("water") if s.get("water") in cmd.WATER and s.get("water") != "Off" else base["water"]
        mop = s.get("mop") if s.get("mop") in cmd.MOP and s.get("mop") != "Off" else base["mop"]
    return {"mode": mode, "fan": fan, "water": water, "mop": mop, "twice": bool(s.get("twice"))}


def normalize_step(step: dict, n: int = 1) -> dict:
    """Paso con todos los valores por defecto (no modifica el original)."""
    t = dict(step.get("target") or {"type": "all"})
    ttype = t.get("type", "all")
    out = {"id": step.get("id") or f"s{n}",
           "label": step.get("label") or f"Paso {n}",
           "target": {"type": ttype},
           "settings": resolve_settings(step.get("settings")),
           "on_fail": step.get("on_fail") or "abort",
           "gap_s": DEFAULT_GAP_S if step.get("gap_s") is None else step["gap_s"],
           "batt_min": DEFAULT_BATT_MIN if step.get("batt_min") is None else step["batt_min"]}
    if ttype == "rooms":
        out["target"]["rooms"] = [int(x) for x in t.get("rooms") or []]
    elif ttype == "zones":
        out["target"]["zones"] = [int(x) for x in t.get("zones") or []]
    return out


def steps_of(plan: dict) -> list[dict]:
    """Pasos normalizados de un plan. Sin `steps`: un paso implícito con las habitaciones
    (ajustes de la primera, como run_controls) o, sin habitaciones, limpieza global."""
    raw = plan.get("steps")
    if not raw:
        rooms = [r for r in (plan.get("rooms") or []) if r.get("room") is not None]
        if rooms:
            f = rooms[0]
            raw = [{"id": "s1", "label": plan.get("name") or "Paso 1",
                    "target": {"type": "rooms", "rooms": [r["room"] for r in rooms]},
                    "settings": {"fan": f.get("fan"), "water": f.get("water"), "mop": f.get("mop"),
                                 "twice": any(r.get("twice") for r in rooms)}}]
        else:
            raw = [{"id": "s1", "label": plan.get("name") or "Paso 1", "target": {"type": "all"}}]
    return [normalize_step(s, i + 1) for i, s in enumerate(raw)]


def exec_for(plan: dict) -> str:
    """"ca" si algún paso lleva zonas o hay más de un paso; si no, "robot" (nativo)."""
    steps = plan.get("steps") or []
    if len(steps) > 1:
        return "ca"
    return "ca" if any((s.get("target") or {}).get("type") == "zones" for s in steps) else "robot"


def controls_for(step: dict, prefs_hint: dict | None = None) -> list:
    """[set_preference..., lanzamiento]. El lanzamiento es un control (rooms/all) o la tupla
    ("zones", ids, twice) — twice True fuerza 2 pasadas, None deja el `kind` de cada zona.
    `prefs_hint` {fan,water,mop} = lo último enviado: se omite lo que no cambia."""
    st = resolve_settings(step.get("settings"))
    hint = prefs_hint or {}
    out = []
    for key, mk in (("fan", cmd.fan), ("water", cmd.water), ("mop", cmd.mop)):
        if hint.get(key) != st[key]:
            out.append(mk(st[key]))
    t = step.get("target") or {"type": "all"}
    ttype = t.get("type", "all")
    if ttype == "zones":
        out.append(("zones", [int(z) for z in t.get("zones") or []], True if st["twice"] else None))
    elif ttype == "rooms":
        out.append(cmd.twice(st["twice"]))
        out.append(cmd.clean_rooms(t.get("rooms") or [], st["twice"]))
    else:
        out.append(cmd.twice(st["twice"]))
        out.append(cmd.start())
    return out


def split_controls(controls: list):
    """(preferencias, lanzamiento) de lo que devuelve controls_for."""
    return controls[:-1], controls[-1]


def _ids(items) -> set:
    out = set()
    for r in items or []:
        out.add(int(r["id"]) if isinstance(r, dict) else int(r))
    return out


def validate_plan(plan: dict, rooms=None, zones=None) -> list[str]:
    """Errores de validación (lista vacía = válido). `rooms`: ids o dicts con "id" del mapa;
    `zones`: zonas (dicts de ZoneStore) del mapa activo; solo las de limpieza valen como destino."""
    errs: list[str] = []
    t = plan.get("time")
    if t not in (None, "") and not _HHMM.match(str(t)):
        errs.append(f"hora inválida: {t}")
    if plan.get("once"):
        if t in (None, ""):
            errs.append("un horario de una vez necesita hora")
        if plan.get("date") and not _DATE.match(str(plan["date"])):
            errs.append(f"fecha inválida: {plan['date']}")
    for d in plan.get("days") or []:
        if d not in _ALL_DAYS:
            errs.append(f"día inválido: {d}")
    raw = plan.get("steps")
    if raw is None or raw == []:
        return errs   # plan nativo clásico: su validación es la de siempre
    errs += validate_steps(raw, rooms, zones)
    return errs


def validate_steps(raw: list, rooms=None, zones=None) -> list[str]:
    errs: list[str] = []
    if not isinstance(raw, list) or not raw:
        return ["no hay pasos"]
    if len(raw) > MAX_STEPS:
        errs.append(f"demasiados pasos (máx. {MAX_STEPS})")
    room_ids = _ids(rooms)
    check_zones = zones is not None      # sin catálogo de zonas (p. ej. al arrancar) no se comprueba existencia
    cz = {int(z["id"]): z for z in zones or [] if str(z.get("kind", "")).startswith("clean")}
    seen = set()
    for i, s in enumerate(raw, 1):
        p = f"paso {i}: "
        if not isinstance(s, dict):
            errs.append(p + "formato inválido")
            continue
        sid = s.get("id") or f"s{i}"
        if sid in seen:
            errs.append(p + f"id repetido ({sid})")
        seen.add(sid)
        t = s.get("target") or {}
        ttype = t.get("type")
        if ttype not in TARGETS:
            errs.append(p + f"destino inválido ({ttype})")
        elif ttype == "rooms":
            ids = t.get("rooms") or []
            if not ids:
                errs.append(p + "sin habitaciones")
            for r in ids:
                if room_ids and int(r) not in room_ids:
                    errs.append(p + f"habitación inexistente ({r})")
        elif ttype == "zones":
            ids = t.get("zones") or []
            if not ids:
                errs.append(p + "sin zonas")
            if len(ids) > MAX_ZONES:
                errs.append(p + f"demasiadas zonas (máx. {MAX_ZONES})")
            for zid in ids:
                z = cz.get(int(zid))
                if not check_zones:
                    continue
                if z is None:
                    errs.append(p + f"zona inexistente o no es de limpieza ({zid})")
                elif len(z.get("points") or []) < MIN_ZONE_POINTS:
                    errs.append(p + f"zona con menos de {MIN_ZONE_POINTS} puntos ({zid})")
        st = s.get("settings") or {}
        if st.get("mode") not in (None, *MODES):
            errs.append(p + f"modo inválido ({st['mode']})")
        for key, table in (("fan", cmd.FAN), ("water", cmd.WATER), ("mop", cmd.MOP)):
            if st.get(key) is not None and st[key] not in table:
                errs.append(p + f"{key} inválido ({st[key]})")
        if s.get("on_fail") not in (None, *ON_FAIL):
            errs.append(p + f"on_fail inválido ({s['on_fail']})")
        g = s.get("gap_s")
        if g is not None and not (isinstance(g, (int, float)) and not isinstance(g, bool) and 0 <= g <= MAX_GAP_S):
            errs.append(p + f"gap_s inválido ({g})")
        b = s.get("batt_min")
        if b is not None and not (isinstance(b, (int, float)) and not isinstance(b, bool) and 0 <= b <= 100):
            errs.append(p + f"batt_min inválido ({b})")
    return errs


def blocking_fault(step: dict, fault) -> str | None:
    """Motivo si el faultCode actual impide ESTE paso (agua solo si el paso usa agua)."""
    try:
        f = int(fault)
    except (TypeError, ValueError):
        return None
    wet = resolve_settings(step.get("settings"))["water"] != "Off"
    if f in DUST_FAULTS or (wet and f in WATER_FAULTS):
        return f"aviso del robot {f}"
    return None
