# -*- coding: utf-8 -*-
# backend/steps.py: paso -> controles, presets, validación.
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import commands as cmd
from backend import steps as S

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

# presets
v = S.resolve_settings({"mode": "vacuum", "fan": "Turbo", "water": "Alto", "mop": "Potente"})
check(v == {"mode": "vacuum", "fan": "Turbo", "water": "Off", "mop": "Off", "twice": False}, v)
b = S.resolve_settings({"mode": "both"})
check((b["water"], b["mop"], b["fan"]) == ("Medio", "Estándar", "Normal"), b)
m = S.resolve_settings({"mode": "mop"})
check(m["fan"] == "Eco" and m["water"] == "Medio", m)
check(S.resolve_settings({"fan": "Eco"})["mode"] == "vacuum", "sin modo, sin agua -> vacuum")
check(S.resolve_settings({"water": "Bajo"})["mode"] == "both", "con agua -> both")

# controles
rooms_step = {"target": {"type": "rooms", "rooms": [17, 3]}, "settings": {"mode": "vacuum", "fan": "Turbo", "twice": True}}
c = S.controls_for(rooms_step)
check(c[0] == cmd.fan("Turbo") and c[1] == cmd.water("Off") and c[2] == cmd.mop("Off"), c)
check(c[-1] == cmd.clean_rooms([17, 3], True) and cmd.twice(True) in c, c)
prefs, launch = S.split_controls(c)
check(launch == cmd.clean_rooms([17, 3], True) and len(prefs) == 4, prefs)
# prefs_hint omite lo que no cambia
c2 = S.controls_for(rooms_step, {"fan": "Turbo", "water": "Off", "mop": "Off"})
check(not any(x.get("ctrltype") in (1, 2, 15) for x in c2[:-1]), c2)
zs = S.controls_for({"target": {"type": "zones", "zones": [5, 6]}, "settings": {}})
check(zs[-1] == ("zones", [5, 6], None), zs)
zs = S.controls_for({"target": {"type": "zones", "zones": [5]}, "settings": {"twice": True}})
check(zs[-1] == ("zones", [5], True), zs)
check(S.controls_for({"target": {"type": "all"}})[-1] == cmd.start(), "all")

# steps_of / exec_for
plan = {"name": "Cocina", "rooms": [{"room": 17, "fan": "Turbo", "water": "Off", "mop": "Off"}, {"room": 3, "twice": True}]}
st = S.steps_of(plan)
check(len(st) == 1 and st[0]["target"]["rooms"] == [17, 3] and st[0]["settings"]["fan"] == "Turbo" and st[0]["settings"]["twice"], st)
check(S.steps_of({"name": "x"})[0]["target"]["type"] == "all", "sin rooms -> all")
check(S.exec_for(plan) == "robot", "legacy nativo")
check(S.exec_for({"steps": [{"target": {"type": "rooms", "rooms": [1]}}]}) == "robot", "1 paso rooms")
check(S.exec_for({"steps": [{"target": {"type": "rooms", "rooms": [1]}}] * 2}) == "ca", "2 pasos")
check(S.exec_for({"steps": [{"target": {"type": "zones", "zones": [1]}}]}) == "ca", "zonas")
n = S.normalize_step({}, 2)
check(n["id"] == "s2" and n["gap_s"] == 45 and n["batt_min"] == 40 and n["on_fail"] == "abort", n)

# validación
Z = lambda i, kind="clean", pts=4: {"id": i, "kind": kind, "points": [[0, 0]] * pts}
rooms = [{"id": 17}, {"id": 3}]
zones = [Z(5), Z(6, "clean2"), Z(7, "nogo"), Z(8, pts=2)]
good = {"time": "10:30", "days": ["lun"], "steps": [
    {"target": {"type": "rooms", "rooms": [17]}, "settings": {"mode": "vacuum"}},
    {"target": {"type": "zones", "zones": [5, 6]}}]}
check(S.validate_plan(good, rooms, zones) == [], S.validate_plan(good, rooms, zones))
def errs(p): return " | ".join(S.validate_plan(p, rooms, zones))
def one(step, **kw): return {"steps": [step], **kw}
check("habitación inexistente" in errs(one({"target": {"type": "rooms", "rooms": [99]}})), "room")
check("sin habitaciones" in errs(one({"target": {"type": "rooms", "rooms": []}})), "empty")
check("inexistente" in errs(one({"target": {"type": "zones", "zones": [99]}})), "zone")
check("no es de limpieza" in errs(one({"target": {"type": "zones", "zones": [7]}})), "nogo zone")
check("menos de 3" in errs(one({"target": {"type": "zones", "zones": [8]}})), "points")
zz = [Z(100 + i) for i in range(11)]
check("demasiadas zonas" in " ".join(S.validate_plan(one({"target": {"type": "zones", "zones": [z["id"] for z in zz]}}), rooms, zz)), "10 zones")
check("destino inválido" in errs(one({"target": {"type": "foo"}})), "target")
check("gap_s" in errs(one({"target": {"type": "all"}, "gap_s": -1})), "gap")
check("gap_s" in errs(one({"target": {"type": "all"}, "gap_s": 99999})), "gap2")
check("on_fail" in errs(one({"target": {"type": "all"}, "on_fail": "x"})), "on_fail")
check("modo inválido" in errs(one({"target": {"type": "all"}, "settings": {"mode": "x"}})), "mode")
check("fan inválido" in errs(one({"target": {"type": "all"}, "settings": {"fan": "x"}})), "fan")
check("no hay pasos" in " ".join(S.validate_steps([])), "empty steps")
check("hora inválida" in errs({"time": "25:00"}), "time")
check("necesita hora" in errs({"once": True}), "once time")
check("fecha inválida" in errs({"once": True, "time": "10:00", "date": "x"}), "date")
check("repetido" in errs({"steps": [{"id": "a", "target": {"type": "all"}}] * 2}), "dup id")
check(S.validate_plan({"rooms": [{"room": 1}]}, rooms, zones) == [], "legacy ok")

# avisos que bloquean
wet = {"settings": {"mode": "both"}}; dry = {"settings": {"mode": "vacuum"}}
check(S.blocking_fault(wet, 522) and not S.blocking_fault(dry, 522), "agua solo si moja")
check(S.blocking_fault(dry, 527) and not S.blocking_fault(dry, None) and not S.blocking_fault(dry, 0), "polvo")
print("OK", ok)
