"""exec derivado (robot|ca) e is_native: los planes de CA no se suben al robot."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend import schedules as S

rooms = [{"room": 17, "fan": "Turbo", "water": "Off", "mop": "Off"}]
sat = {"id": "cocina_sabado", "name": "Cocina sabado 9:00", "time": "09:00", "days": ["sab"],
       "rooms": rooms, "mapid": 7, "orderid": 1712345678}
step_r = {"id": "s1", "target": {"type": "rooms", "rooms": [17]},
          "settings": {"fan": "Eco", "water": "Medio", "mop": "Estándar", "twice": True}}
step_z = {"id": "s2", "target": {"type": "zones", "zones": ["z1"]}}
step_a = {"id": "s3", "target": {"type": "all"}}

assert S.derive_exec(sat) == "robot" and S.is_native(sat)
assert S.derive_exec({**sat, "steps": [step_r]}) == "robot"
assert S.derive_exec({**sat, "steps": [step_r, step_r]}) == "ca"
assert S.derive_exec({**sat, "steps": [step_z]}) == "ca"
assert S.derive_exec({**sat, "steps": [step_a]}) == "ca"
assert not S.is_native({**sat, "steps": [step_r, step_z]})
assert not S.is_native({k: v for k, v in sat.items() if k != "time"})      # rutina manual
assert S.is_native({**sat, "once": True, "days": ["sab"]})

st = S.ScheduleStore(os.path.join(tempfile.mkdtemp(), "s.json"))
p = st.upsert(dict(sat))
assert p["exec"] == "robot" and st.is_native(p)
# el sábado conserva su orden exacta (repeat 1, sab 64, 540, mismo orderid)
o = st.order_command(p, 7)["order"]
assert (o["repeat"], o["weekday"], o["day_time"], o["orderid"]) == (1, 64, 540, 1712345678), o
# pasar nativo -> CA: exec cambia y el borrado del robot se obtiene con delete_command
q = st.upsert({**sat, "steps": [step_r, step_z]})
assert q["exec"] == "ca" and not st.is_native(q)
assert st.delete_command(q) == {"control": "deleteOrder6090", "orderid": 1712345678}
# plan nativo de un solo paso (sin `rooms`): se sube con los ajustes del paso
one = {"id": "uno", "name": "Uno", "time": "08:00", "days": ["lun"], "mapid": 7, "steps": [step_r]}
o = st.order_command(st.upsert(one), 7)["order"]
assert o["roomPer"][0]["room_id"] == 17 and o["roomPer"][0]["twiceclean"] == 1 and o["repeat"] == 1, o
# pasos/once/exec sobreviven a guardar y recargar (export/import)
st2 = S.ScheduleStore(st.path)
got = {x["id"]: x for x in st2.plans}
assert got[q["id"]]["steps"] == [step_r, step_z] and got[q["id"]]["exec"] == "ca"
print("OK horarios exec")
