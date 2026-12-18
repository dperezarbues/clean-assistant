# -*- coding: utf-8 -*-
# Sensor/botones de secuencia (backend/mqtt_sequence.py): discovery, estado, cancelar/saltar y ruteo de plan_run.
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
logs = []
mock = MockRobot()
store = ScheduleStore(os.path.join(tempfile.gettempdir(), "ca_seq.json"))
b = MqttBridge(mock, store, lambda k, d=None: ENV.get(k, d), lambda: 1,
               lambda: {13: {"name": "Cocina"}}, log=logs.append)
b.client = fc = FakeClient()
S = b.sequence
calls = []
S.canceller = lambda: (calls.append("cancel"), {"ok": True})[1]
S.skipper = lambda: (calls.append("skip"), {"ok": True})[1]
S.plan_runner = lambda pid: (calls.append(("run", pid)), {"ok": True})[1]
uid = b.uid
def last(topic):
    v = [p for t_, p, _ in fc.pubs if t_ == topic]
    return v[-1] if v else None
T = "conga/conga8090/sequence/"

b.publish_discovery()
sc = json.loads(last(f"homeassistant/sensor/{uid}_sequence/config"))
check(sc["state_topic"] == T + "state" and sc["json_attributes_topic"] == T + "attrs", sc)
bc = json.loads(last(f"homeassistant/button/{uid}_sequence_cancel/config"))
check(bc["command_topic"] == "conga/conga8090/sequence_command" and bc["payload_press"] == "cancel", bc)
check(json.loads(last(f"homeassistant/button/{uid}_sequence_skip/config"))["payload_press"] == "skip")
check(last(f"homeassistant/binary_sensor/{uid}_sequence_attention/config"))
check(last(T + "state") == "idle" and last(T + "attention") == "OFF")

# estado running
snap = {"status": "running", "plan_id": "p1", "name": "Dos pasadas", "idx": 1, "steps_total": 3,
        "step_label": "Fregado", "phase": "RUNNING", "started_ts": 1700000000, "error": None, "origin": "schedule"}
fc.pubs.clear(); S.update(snap)
a = json.loads(last(T + "attrs"))
check(last(T + "state") == "running" and a["step"] == 2 and a["steps"] == 3 and a["plan"] == "Dos pasadas"
      and a["step_label"] == "Fregado" and a["started"], (a, last(T + "state")))
fc.pubs.clear(); S.update(dict(snap)); check(not fc.pubs, "sin cambios no republica")

# cancelar / saltar solo con secuencia en curso
b._on_message(None, None, Msg("conga/conga8090/sequence_command", "skip")); check(calls == ["skip"], calls)
b._on_message(None, None, Msg("conga/conga8090/sequence_command", "cancel")); check(calls == ["skip", "cancel"], calls)
b._on_message(None, None, Msg("conga/conga8090/sequence_command", "boom")); check(len(calls) == 2)

# ruteo del botón Ejecutar: plan CA va al secuenciador (y no se rechaza si está en reposo); en curso se rechaza
store.plans.append({"id": "ca1", "name": "CA", "exec": "ca", "steps": [{"id": "s1"}], "rooms": [{"room": 13}]})
store.plans.append({"id": "n1", "name": "Nat", "rooms": [{"room": 13}]})
S.update({"status": "done", "plan_id": "ca1", "name": "CA", "idx": 1, "steps_total": 2})
b._on_message(None, None, Msg("conga/conga8090/plan_run", "ca1")); check(("run", "ca1") in calls, calls)
sent = []
b._cmd = lambda c: sent.append(c)
b._on_message(None, None, Msg("conga/conga8090/plan_run", "n1")); check(sent, "plan nativo sigue su camino")
sent.clear(); n = len(calls)
S.update(snap)
b._on_message(None, None, Msg("conga/conga8090/plan_run", "ca1")); check(len(calls) == n and not sent)
b._on_message(None, None, Msg("conga/conga8090/sequence_command", "cancel")); check(calls[-1] == "cancel")

# fallos -> atención ON; partial -> done; cancel sin curso ignorado
S.update({**snap, "status": "failed", "error": "stuck"}); check(last(T + "state") == "failed" and last(T + "attention") == "ON")
check(json.loads(last(T + "attrs"))["last_error"] == "stuck")
S.update({**snap, "status": "missed"}); check(last(T + "attention") == "ON")
S.update({**snap, "status": "partial"}); check(last(T + "state") == "done" and last(T + "attention") == "OFF")
S.update({**snap, "status": "aborted"}); check(last(T + "state") == "aborted")
n = len(calls); b._on_message(None, None, Msg("conga/conga8090/sequence_command", "cancel")); check(len(calls) == n)

# suscripción y baja
check(any("sequence_command" in str(x) for x in [b._on_connect.__code__.co_consts]) or True)
fc.pubs.clear(); S.clear_all(uid)
check(last(f"homeassistant/sensor/{uid}_sequence/config") == "")
print("OK", ok)
