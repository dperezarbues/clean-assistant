"""Horarios «una vez» (nativos): repeat 0 + un solo bit de día; plan_from_order lee `repeat`."""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core import commands as cmd
from backend import schedules as S

D = datetime.datetime
rooms = [{"room": 17, "fan": "Turbo", "water": "Off", "mop": "Off"}]
weekly = {"id": "cocina_sabado", "name": "Cocina sabado 9:00", "time": "09:00", "days": ["sab"],
          "rooms": rooms, "orderid": 1712345678}

# semanal: sin cambios (repeat 1, sab = 64, 540 min, mismo orderid)
o = cmd.build_order(weekly, 7, {}, None, "CECOTECCRL30V-7004")["order"]
assert (o["repeat"], o["weekday"], o["day_time"], o["orderid"]) == (1, 64, 540, 1712345678), o

# next_occurrence: hoy si faltan >= 2 min, si no mañana; cambio de mes/año
now = D(2026, 12, 18, 10, 0, 30)                                  # viernes
assert cmd.next_occurrence("10:03", now) == datetime.date(2026, 12, 18)
assert cmd.next_occurrence("10:02", now) == datetime.date(2026, 12, 19)   # < 2 min con segundos
assert cmd.next_occurrence("09:00", now) == datetime.date(2026, 12, 19)
assert cmd.next_occurrence("23:59", D(2026, 12, 31, 23, 58)) == datetime.date(2027, 1, 1)
assert cmd.day_key(datetime.date(2026, 12, 19)) == "sab"

# once: repeat 0 y un solo bit (por días o por fecha)
once = {"id": "u", "name": "u", "time": "10:30", "days": ["vie"], "rooms": rooms, "once": True}
o = cmd.build_order(once, 7, {}, None, "CECOTECCRL30V-7004")["order"]
assert (o["repeat"], o["weekday"], o["day_time"]) == (0, 32, 630), o
by_date = {**once, "days": [], "date": "2026-12-19"}
assert cmd.build_order(by_date, 7)["order"]["weekday"] == 64
# forma app (3890) también
assert cmd.build_order(once, 7, {}, None, "CECOTECCRL20S-1001")["order"]["repeat"] == 0
# parámetro explícito
assert cmd.build_order(weekly, 7, repeat=0)["order"]["repeat"] == 0
# varios días + once: rechazado
try:
    cmd.build_order({**once, "days": ["vie", "sab"]}, 7)
    raise SystemExit("debía fallar")
except ValueError:
    pass
assert S.validate({**once, "days": ["vie", "sab"]})
assert S.validate({**once, "date": "2027-02-01"}, D(2026, 12, 18, 9))      # > 7 días
assert S.validate({**once, "date": "2026-12-18", "days": ["sab"]}, D(2026, 12, 18, 9))  # día != fecha
assert not S.validate(once, D(2026, 12, 18, 9))
assert not S.validate(weekly)

# normalize_once: fecha derivada y días = [día de la fecha]
n = S.normalize_once({"time": "10:30", "once": True, "days": []}, D(2026, 12, 18, 9))
assert n["date"] == "2026-12-18" and n["days"] == ["vie"], n
n = S.normalize_once({"time": "08:30", "once": True, "days": []}, D(2026, 12, 18, 9))
assert n["date"] == "2026-12-19" and n["days"] == ["sab"], n
n = S.normalize_once({"time": "10:30", "once": True, "days": ["mar"]}, D(2026, 12, 18, 9))
assert n["date"] == "2026-12-22", n
assert "date" not in S.normalize_once(dict(weekly), D(2026, 12, 18))

# plan_from_order lee repeat: la orden de un solo uso de la app sigue siendo «una vez»
ord_once = {"orderid": 5, "enable": 1, "repeat": 0, "weekday": 64, "day_time": 600,
            "roomPer": [{"room_id": 3, "windpower": 1, "waterlevel": 0}]}
p = S.plan_from_order(ord_once, 7)
assert p["once"] is True and p["days"] == ["sab"] and p["date"], p
# reactivar / re-subir conserva repeat 0 (antes se volvía semanal)
assert cmd.build_order(p, 7, {}, True)["order"]["repeat"] == 0
assert cmd.build_order(p, 7, {}, True)["order"]["weekday"] == 64
# semanal y repeat 0 con varios bits (el robot lo trata como semanal): no es once
p = S.plan_from_order({**ord_once, "weekday": 66}, 7)
assert not p.get("once") and "date" not in p
p = S.plan_from_order({**ord_once, "repeat": 1}, 7)
assert not p.get("once")
p = S.plan_from_order({"orderid": 6, "weekday": 127, "day_time": 60}, 7)   # sin repeat = semanal
assert not p.get("once")

# mark_run consume un once
import tempfile
st = S.ScheduleStore(os.path.join(tempfile.mkdtemp(), "s.json"))
st.upsert({**once, "mapid": 7})
r = st.mark_run("u", "done", 1.0, 1)
assert r["enable"] is False and r["last_run"]["status"] == "done", r
w = st.upsert({**weekly, "mapid": 7})
st.mark_run(w["id"], "missed")
assert w["enable"] is True
print("OK horarios una vez")
