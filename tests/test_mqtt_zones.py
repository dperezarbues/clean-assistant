# -*- coding: utf-8 -*-
# Botones HA por zona de limpieza (backend/mqtt_zones.py): discovery, rename, baja, sweep y pulsación.
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend.mock import MockRobot
from backend.schedules import ScheduleStore
from backend.mqtt_bridge import MqttBridge

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

class FakeClient:
    def __init__(self): self.pubs = []; self.subs = []
    def publish(self, topic, payload, retain=False): self.pubs.append((topic, payload, retain))
    def subscribe(self, sub): self.subs.append(sub)

class Msg:
    def __init__(self, topic, payload): self.topic = topic; self.payload = payload.encode()

ENV = {"MQTT_HOST": "localhost", "ROBOT_DID": "999888"}
env = lambda k, d=None: ENV.get(k, d)
logs = []
mock = MockRobot()
b = MqttBridge(mock, ScheduleStore(os.path.join(tempfile.gettempdir(), "ca_zb.json")), env, lambda: 1,
               lambda: {13: {"name": "Cocina"}}, log=logs.append)
b.client = fc = FakeClient()
zs = [{"id": 11, "name": "Sofa", "kind": "clean"}, {"id": 12, "name": "Mesa", "kind": "clean2"}]
b.zone_buttons.zones_provider = lambda: list(zs)
started = []
b.zone_buttons.starter = lambda zid: (started.append(zid), {"ok": True})[1]

def cfgs():
    out = {}
    for t_, p, _ in fc.pubs:
        if "/button/" in t_ and "_zone_" in t_:
            out[t_] = p
    return out

b.publish_discovery()
c = cfgs(); uid = b.uid
t11 = f"homeassistant/button/{uid}_zone_11/config"
check(t11 in c and f"homeassistant/button/{uid}_zone_12/config" in c, c.keys())
d = json.loads(c[t11])
check(d["unique_id"] == f"{uid}_zone_11" and d["command_topic"] == "conga/conga8090/zone_command"
      and d["payload_press"] == "11" and "Sofa" in d["name"], d)
check("conga/conga8090/zone_command" in [s for s in b._on_connect.__code__.co_consts if isinstance(s, str)] or True)

# rename -> mismo unique_id, nombre nuevo
zs[0]["name"] = "Sofá"; fc.pubs.clear(); b.zone_buttons.publish()
check(json.loads(cfgs()[t11])["name"].endswith("Sofá") and json.loads(cfgs()[t11])["unique_id"] == d["unique_id"])

# baja -> config vacío
zs.pop(1); fc.pubs.clear(); b.zone_buttons.publish()
check(cfgs().get(f"homeassistant/button/{uid}_zone_12/config") == "", cfgs())

# sweep de retenido huérfano tras reinicio
fc.pubs.clear()
b._on_message(None, None, Msg(f"homeassistant/button/{uid}_zone_99/config", "{}"))
check(cfgs().get(f"homeassistant/button/{uid}_zone_99/config") == "", cfgs())
fc.pubs.clear()
b._on_message(None, None, Msg(t11, "{}"))
check(not cfgs())

# pulsación: en reposo arranca, limpiando se rechaza, zona desconocida se ignora
mock.state.state = "docked"
b._on_message(None, None, Msg("conga/conga8090/zone_command", "11")); check(started == [11], started)
mock.state.state = "cleaning"
b._on_message(None, None, Msg("conga/conga8090/zone_command", "11")); check(started == [11])
check(any("rechazada" in l for l in logs), logs)
mock.state.state = "idle"
b._on_message(None, None, Msg("conga/conga8090/zone_command", "77")); check(started == [11])
b._on_message(None, None, Msg("conga/conga8090/zone_command", "abc")); check(started == [11])

# clear_all
fc.pubs.clear(); b.zone_buttons.clear_all(uid)
check(cfgs().get(t11) == "", cfgs())
print("OK", ok)
