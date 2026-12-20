"""Gestión de horarios (setOrder6090) de Clean Assistant.

Cada horario es un plan {id, name, enable, time:"HH:MM", days:[...],
rooms:[{room, fan, water, mop, twice}]}. Se persisten en schedules.json y se
sincronizan con el robot con setOrder6090 (por orderid estable) / deleteOrder6090.
"""
from __future__ import annotations
import datetime
import json
import os
import time

from conga_core import commands as cmd


def _slug(name: str) -> str:
    s = "".join(c if c.isalnum() else "_" for c in (name or "").lower()).strip("_")
    return s or f"plan_{int(time.time())}"


# escalas inversas (valor del robot -> nombre) para reconstruir un plan desde getOrder6090
_FAN_REV = {v: k for k, v in cmd.FAN.items()}
_WATER_REV = {v: k for k, v in cmd.WATER.items()}
_WATER_REV[0] = "Off"   # 3890: en sus horarios «sin agua» es 0 (#14, @erepiso y @nmantonio)
_MOP_REV = {v: k for k, v in cmd.MOP.items()}
_WD_REV = [("dom", 1), ("lun", 2), ("mar", 4), ("mie", 8), ("jue", 16), ("vie", 32), ("sab", 64)]


def app_order_name(mins: int) -> str:
    return f"App · {(mins // 60) % 24:02d}:{mins % 60:02d}"


def _date_for(mins: int, wd: int, now=None) -> datetime.date:
    """Próxima fecha (dentro de 7 días) con ese día de la semana (bit) a esa hora; informativa."""
    now = now or datetime.datetime.now()
    for add in range(8):
        d = now.date() + datetime.timedelta(days=add)
        if cmd._weekday([cmd.day_key(d)]) & wd and \
                datetime.datetime.combine(d, datetime.time(mins // 60 % 24, mins % 60)) >= now:
            return d
    return now.date()


def derive_exec(plan: dict) -> str:
    """«ca» si el plan pide «hora exacta» (`on_time` true), si algún paso lleva zonas/todo o hay más
    de un paso (lo ejecuta CA); si no «robot» (nativo). Sin `on_time` (planes guardados antes) =
    comportamiento de siempre: el firmware nativo arranca ~5 min antes y reinicia a la hora."""
    if plan.get("on_time") is True:
        return "ca"
    steps = plan.get("steps") or []
    if len(steps) > 1:
        return "ca"
    if steps and (steps[0].get("target") or {}).get("type", "rooms") != "rooms":
        return "ca"
    return "robot"


def _room_settings(r: dict) -> dict:
    return {"fan": r.get("fan") or "Normal", "water": r.get("water") or "Medio",
            "mop": r.get("mop") or "Estándar", "twice": bool(r.get("twice"))}


def rooms_to_steps(plan: dict) -> list:
    """Pasos equivalentes a `rooms` [{room,fan,water,mop,twice}] para que los ejecute el
    secuenciador (los ajustes son POR PASO): habitaciones consecutivas con los mismos ajustes
    comparten paso; si difieren, un paso por habitación, conservando el orden y los ajustes."""
    steps = []
    last = None
    for r in plan.get("rooms") or []:
        if r.get("room") is None:
            continue
        st = _room_settings(r)
        if steps and st == last:
            steps[-1]["target"]["rooms"].append(r["room"])
            continue
        last = st
        mode = "vacuum" if st["water"] == "Off" and st["mop"] == "Off" else "both"
        steps.append({"id": f"s{len(steps) + 1}", "target": {"type": "rooms", "rooms": [r["room"]]},
                      "settings": {"mode": mode, **st}, "on_fail": "abort"})
    return steps


def apply_on_time(plan: dict) -> dict:
    """Plan `on_time` creado en el editor simple (solo `rooms`): genera los pasos para el secuenciador
    (marca `steps_from_rooms` para que el editor lo reabra en modo simple). No toca planes con pasos."""
    if plan.get("on_time") is True and not plan.get("steps") and plan.get("rooms"):
        steps = rooms_to_steps(plan)
        if steps:
            plan["steps"] = steps
            plan["steps_from_rooms"] = True
    elif not plan.get("on_time"):
        plan.pop("steps_from_rooms", None)
    return plan


def is_native(plan: dict) -> bool:
    """¿Se guarda en el robot (setOrder6090)? No si lo ejecuta CA, ni si no tiene hora (rutina manual)."""
    return derive_exec(plan) == "robot" and bool(plan.get("time"))


def normalize_once(plan: dict, now=None) -> dict:
    """Plan «una vez»: fija `date` (la próxima ocurrencia si falta) y `days` = [ese día]. Si ya hay
    un único día sin fecha, la fecha es la próxima vez que cae ese día."""
    if not plan.get("once"):
        return plan
    now = now or datetime.datetime.now()
    days = plan.get("days") or []
    if not plan.get("date"):
        if len(days) == 1 and cmd._weekday(days):
            plan["date"] = _date_for(cmd._daytime(plan["time"]), cmd._weekday(days), now).isoformat()
        else:
            plan["date"] = cmd.next_occurrence(plan.get("time", "0:00"), now).isoformat()
    try:
        plan["days"] = [cmd.day_key(datetime.date.fromisoformat(plan["date"]))]
    except ValueError:
        pass
    return plan


def validate(plan: dict, now=None) -> list[str]:
    """Errores de un plan (lista vacía = válido). Hoy: reglas de «una vez»."""
    errs = []
    if plan.get("once"):
        if not plan.get("time"):
            errs.append("una vez: falta la hora")
        days = plan.get("days") or []
        if len(days) > 1:
            errs.append("una vez: solo un día")
        if plan.get("date"):
            try:
                d = datetime.date.fromisoformat(plan["date"])
                today = (now or datetime.datetime.now()).date()
                if d < today or (d - today).days > 7:
                    errs.append("una vez: la fecha debe estar en los próximos 7 días")
                elif len(days) == 1 and cmd._weekday(days) != cmd._weekday([cmd.day_key(d)]):
                    errs.append("una vez: el día no coincide con la fecha")
            except ValueError:
                errs.append("una vez: fecha no válida")
    return errs


MISSED_GRACE_MIN = 15      # tras su hora un «una vez» sin ejecución registrada se da por perdido
EARLY_MIN = 6              # el robot arranca ~5 min antes de la hora (pre-arranque del firmware)
FINISHED = ("done", "missed")


def once_ts(plan: dict):
    """Epoch local de `date` + `time` de un plan «una vez» (None si falta alguno)."""
    try:
        d = datetime.date.fromisoformat(plan.get("date") or "")
        hh, mm = (plan.get("time") or "").split(":")
        return datetime.datetime(d.year, d.month, d.day, int(hh), int(mm)).timestamp()
    except (ValueError, TypeError):
        return None


def is_finished(plan: dict) -> bool:
    """«Una vez» ya consumido (hecho o perdido): se muestra en gris y no se vuelve a subir al robot."""
    return bool(plan.get("once")) and (plan.get("last_run") or {}).get("status") in FINISHED


def detect_once_done(plans: list, orders: list, now: float) -> list:
    """[(plan_id, "done")] para los «una vez» nativos activos cuya orden del robot (mismo orderid)
    ya está con enable 0 (el robot se desactiva solo al dispararla). Seguro con listas vacías o
    parciales: sin la orden en la lista no hace nada. No marca si la hora del plan aún no ha
    llegado (el usuario pudo reactivar/reprogramar y la lista del robot ir por detrás)."""
    by_id = {int(o.get("orderid") or 0): o for o in (orders or []) if o.get("orderid")}
    out = []
    for p in plans:
        if not p.get("once") or not p.get("enable", True) or p.get("last_run") or not is_native(p):
            continue
        o = by_id.get(int(cmd._order_id(p)))
        if o is None or int(o.get("enable", 1) or 0) != 0:
            continue
        due = once_ts(p)
        if due is None or now < due - EARLY_MIN * 60:
            continue
        out.append((p["id"], "done"))
    return out


def detect_once_missed(plans: list, now: float, busy_ids=()) -> list:
    """[(plan_id, "missed")]: «una vez» activos, sin ejecución registrada, cuya fecha+hora (más
    la gracia) ya pasó. No se reintentan (una limpieza que corre horas tarde rara vez se quiere)."""
    out = []
    for p in plans:
        if not p.get("once") or not p.get("enable", True) or p.get("last_run") or p.get("id") in busy_ids:
            continue
        due = once_ts(p)
        grace = max(MISSED_GRACE_MIN, int(p.get("late_grace_min") or 0))
        if due is not None and now > due + grace * 60:
            out.append((p["id"], "missed"))
    return out


def autoclean_ids(plans: list, days, now: float) -> list:
    """ids de «una vez» terminados hace más de `days` días (0/None = nunca)."""
    try:
        days = int(days or 0)
    except (TypeError, ValueError):
        return []
    if days <= 0:
        return []
    return [p["id"] for p in plans if is_finished(p)
            and now - float((p.get("last_run") or {}).get("ts") or now) > days * 86400]


def plan_from_order(order: dict, mapid) -> dict:
    """Convierte un horario del robot (getOrder6090) en un plan de Clean Assistant.
    El robot guarda la hora en UTC; se pasa a local para mostrarla/guardarla en CA."""
    mins, wd = cmd.robot_to_local(int(order.get("day_time", 0) or 0),
                                  int(order.get("weekday", 0) or 0))
    rooms = []
    for r in order.get("roomPer", []) or []:
        rooms.append({"room": r.get("room_id"),
                      "fan": _FAN_REV.get(r.get("windpower"), "Normal"),
                      "water": _WATER_REV.get(r.get("waterlevel"), "Medio"),
                      "mop": _MOP_REV.get(r.get("shake_shift"), "Estándar"),
                      "twice": bool(r.get("twiceclean"))})
    # los horarios de la app oficial pueden llegar sin nombre: «App · 13:17» se entiende mejor que el
    # número interno («Horario 1795954623», #30)
    # repeat 0 + UN solo día = «una vez» (el robot se desactiva solo al disparar). Con varios bits y
    # repeat 0 el robot lo trata como semanal, así que no es «una vez». Antes se perdía `repeat` y un
    # horario de la app de un solo uso se re-subía como semanal al editarlo/activarlo.
    once = int(order.get("repeat", 1) or 0) == 0 and wd != 0 and wd & (wd - 1) == 0
    extra = {}
    if once:
        extra = {"once": True,
                 "date": _date_for(mins, wd).isoformat()}
    return {**extra, "name": order.get("order_name") or app_order_name(mins),
            "time": f"{(mins // 60) % 24:02d}:{mins % 60:02d}",
            "days": [k for k, b in _WD_REV if wd & b], "rooms": rooms,
            "enable": bool(order.get("enable", 1)), "mapid": mapid,
            "orderid": order.get("orderid"),
            # zonas propias del horario (p. ej. una zona prohibida creada en la app oficial): se
            # conservan tal cual para no perderlas si el horario se vuelve a subir (#14)
            "arealist": order.get("arealist") or [], "virwallList": order.get("virwallList") or []}


# Categoría de habitación = dos últimos dígitos del roomTypeId. El robot usa varias
# familias (2001 y 2101 = dormitorio; 2006 y 2106 = salón), por eso miramos type % 100.
CAT_BEDROOM, CAT_BATHROOM, CAT_LIVING = 1, 3, 6   # 1=dorm, 3=baño, 4=pasillo, 5=cocina, 6=salón
_ALL_DAYS = ["lun", "mar", "mie", "jue", "vie", "sab", "dom"]

# Config observada en la app de Cecotec para cada plan por defecto. Clave = material
# del suelo (1 Suave, 2 Azulejos, 3 Madera, 4 Alfombra). Valor = (succión, agua, mopa).
# "Solo baños": succión Turbo; suelos mojables a tope, madera/alfombra solo aspiran.
_BANOS_BY_FLOOR = {2: ("Turbo", "Alto", "Potente"), 1: ("Turbo", "Alto", "Potente"),
                   3: ("Turbo", "Off", "Off"),      4: ("Turbo", "Off", "Off")}
# "Solo dormitorios": succión Eco; suave/madera flojo, azulejos medio, alfombra aspira.
_DORM_BY_FLOOR = {3: ("Eco", "Bajo", "Estándar"), 1: ("Eco", "Bajo", "Estándar"),
                  2: ("Eco", "Medio", "Fuerte"),  4: ("Eco", "Off", "Off")}
# "Limpieza profunda": succión por CATEGORÍA de habitación; agua/mopa por suelo.
_PROF_FAN_BY_CAT = {CAT_BEDROOM: "Eco", CAT_LIVING: "Normal"}   # resto (baño/cocina/pasillo) = Turbo
_PROF_WET_BY_FLOOR = {3: ("Bajo", "Estándar"), 1: ("Bajo", "Estándar"),
                      2: ("Alto", "Potente"),  4: ("Off", "Off")}


def _category(rtype) -> int:
    try:
        return int(rtype) % 100
    except (TypeError, ValueError):
        return -1


def _floor(material) -> int:
    return material if material in (1, 2, 3, 4) else 1   # sin definir -> Suave


def suggested_plans(rooms) -> list[dict]:
    """Planes sugeridos (inactivos) generados del mapa actual, replicando los que
    propone la app de Cecotec. La config de cada habitación depende del plan, de la
    categoría de la habitación y de su tipo de suelo (agua Off/mopa Off = solo aspira)."""
    real = [r for r in (rooms or []) if r.get("named", True) and r.get("id") is not None]
    if not real:
        return []

    def by_floor(table, r):
        f, w, m = table[_floor(r.get("material"))]
        return {"room": r["id"], "fan": f, "water": w, "mop": m, "twice": False}

    def profunda(r):
        fan = _PROF_FAN_BY_CAT.get(_category(r.get("type")), "Turbo")
        w, m = _PROF_WET_BY_FLOOR[_floor(r.get("material"))]
        return {"room": r["id"], "fan": fan, "water": w, "mop": m, "twice": False}

    beds = [r for r in real if _category(r.get("type")) == CAT_BEDROOM]
    baths = [r for r in real if _category(r.get("type")) == CAT_BATHROOM]
    out = []
    if beds:
        out.append({"id": "sug_dormitorios", "name": "Solo dormitorios",
                    "time": "09:00", "days": ["lun", "jue"],
                    "rooms": [by_floor(_DORM_BY_FLOOR, r) for r in beds]})
    if baths:
        out.append({"id": "sug_banos", "name": "Solo baños",
                    "time": "09:00", "days": list(_ALL_DAYS),
                    "rooms": [by_floor(_BANOS_BY_FLOOR, r) for r in baths]})
    if len(real) >= 2:
        out.append({"id": "sug_profunda", "name": "Limpieza profunda",
                    "time": "09:00", "days": list(_ALL_DAYS),
                    "rooms": [profunda(r) for r in real]})
    for p in out:
        p["enable"] = False
        p["suggested"] = True
    return out


class ScheduleStore:
    def __init__(self, path: str = "schedules.json"):
        self.path = path
        self.plans: list[dict] = []
        self.project_type = lambda: None   # modelo del robot (app.py lo enlaza a la config)
        self._load()

    def _load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.plans = json.load(f).get("plans", [])
            except Exception:
                self.plans = []

    def _save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"plans": self.plans}, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def upsert(self, plan: dict) -> dict:
        if not plan.get("id"):
            base = _slug(plan.get("name", ""))
            # id único por mapa: un mismo nombre en dos mapas no colisiona
            plan["id"] = f"{base}_{plan['mapid']}" if plan.get("mapid") else base
        plan.setdefault("enable", True)
        plan["exec"] = derive_exec(plan)   # calculado al guardar: el usuario nunca lo elige
        self.plans = [p for p in self.plans if p.get("id") != plan["id"]] + [plan]
        self._save()
        return plan

    def for_map(self, mapid):
        """Horarios del mapa dado. Los antiguos (sin mapid) se asignan al mapa activo
        la primera vez que se consultan (antes solo había un mapa)."""
        if mapid is None:
            return list(self.plans)
        migrated = False
        for p in self.plans:
            if p.get("mapid") is None:
                p["mapid"] = mapid
                migrated = True
        if migrated:
            self._save()
        return [p for p in self.plans if p.get("mapid") == mapid]

    def delete(self, pid: str) -> dict | None:
        p = next((x for x in self.plans if x.get("id") == pid), None)
        if p:
            self.plans = [x for x in self.plans if x.get("id") != pid]
            self._save()
        return p

    def remove_map(self, mapid) -> int:
        """Borra todos los horarios de un mapa (al borrar el mapa). Devuelve cuántos quitó."""
        n = len(self.plans)
        self.plans = [x for x in self.plans if x.get("mapid") != mapid]
        if len(self.plans) != n:
            self._save()
        return n - len(self.plans)

    def toggle(self, pid: str, enable: bool) -> dict | None:
        p = next((x for x in self.plans if x.get("id") == pid), None)
        if p:
            p["enable"] = bool(enable)
            self._save()
        return p

    def mark_run(self, pid: str, status: str, ts=None, step=None) -> dict | None:
        """Anota el resultado de la última ejecución (done|aborted|missed|failed). Un «una vez»
        queda consumido: se desactiva (el robot ya lo hizo por su lado si era nativo)."""
        p = next((x for x in self.plans if x.get("id") == pid), None)
        if p:
            p["last_run"] = {"ts": ts or time.time(), "status": status, "step": step}
            if p.get("once"):
                p["enable"] = False
            self._save()
        return p

    # --- comandos para el robot ---
    def is_native(self, plan: dict) -> bool:
        return is_native(plan)

    def is_finished(self, plan: dict) -> bool:
        return is_finished(plan)

    def order_command(self, plan: dict, map_head_id: int, rooms_meta=None):
        # el horario se guarda en SU mapa (mapid del plan), no en el activo
        mid = plan.get("mapid") or map_head_id
        if not plan.get("rooms") and plan.get("steps"):
            # plan nativo de un solo paso de habitaciones: los ajustes del paso van a cada habitación
            st = plan["steps"][0]
            sett = st.get("settings") or {}
            plan = {**plan, "rooms": [{"room": r, "fan": sett.get("fan", "Normal"),
                                       "water": sett.get("water", "Medio"),
                                       "mop": sett.get("mop", "Estándar"),
                                       "twice": bool(sett.get("twice"))}
                                      for r in (st.get("target") or {}).get("rooms", [])]}
        return cmd.build_order(plan, mid, rooms_meta, plan.get("enable", True),
                               project_type=self.project_type())

    def delete_command(self, plan: dict):
        return cmd.delete_order(cmd._order_id(plan))


def run_controls(plan: dict) -> list[dict]:
    """Comandos para ejecutar YA (bajo demanda) las habitaciones de un plan guardado, sin
    esperar a su hora. setRoomClean no admite ajustes por habitación en una sola orden, así
    que se aplica la potencia/agua/mopa de la PRIMERA habitación del plan a toda la limpieza;
    los ajustes por habitación solo se respetan cuando el horario salta a su hora (limitación
    del robot). Devuelve [] si el plan no tiene habitaciones."""
    rooms = [r for r in (plan.get("rooms") or []) if r.get("room") is not None]
    if not rooms:
        return []
    first = rooms[0]
    controls = []
    if first.get("fan") in cmd.FAN:     controls.append(cmd.fan(first["fan"]))
    if first.get("water") in cmd.WATER: controls.append(cmd.water(first["water"]))
    if first.get("mop") in cmd.MOP:     controls.append(cmd.mop(first["mop"]))
    controls.append(cmd.clean_rooms([r["room"] for r in rooms],
                                    any(r.get("twice") for r in rooms)))
    return controls
