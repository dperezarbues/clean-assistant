# -*- coding: utf-8 -*-
# backend/sequencer.py con reloj y robot falsos.
import os, sys, time
from datetime import datetime
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import commands as cmd
from conga_core.state import RobotState
from backend import sequencer as Q

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

class Clock:
    def __init__(self, t=None): self.t = t or time.mktime((2026, 12, 21, 10, 30, 0, 0, 0, -1))   # lunes
    def __call__(self): return self.t

class Drv:
    def __init__(self, clock):
        self.clock = clock; self.st = RobotState(); self.st.online = True; self.st.state = "docked"; self.st.battery = 90
        self.sent = []; self.zones = []; self.events = []; self.restricted = 0; self.missing = []; self.launches = []
        self.zone_res = None
    def state(self): return self.st
    def send(self, c): self.sent.append((self.clock.t, c))
    def start_zones(self, ids, twice): self.zones.append((ids, twice)); return self.zone_res
    def resend_restricted(self): self.restricted += 1
    def notify(self, e): self.events.append(e)
    def zones_missing(self, ids): return [i for i in ids if i in self.missing]
    def on_launch(self, label, step): self.launches.append(label)
    def ev(self): return [e["event"] for e in self.events]

def mk(store=None):
    c = Clock(); d = Drv(c); return c, d, Q.Sequencer(d, store or Q.MemStore(), c)

def run_for(c, sq, secs, dt=1.0):
    n = int(secs / dt)
    for _ in range(n):
        c.t += dt; sq.tick()

def to_phase(c, sq, ph, limit=200):
    for _ in range(limit):
        if sq.run["phase"] == ph: return True
        c.t += 0.5; sq.tick()
    return False

import itertools
_n = itertools.count()
R = lambda ids, **kw: {"id": "s%d" % next(_n), "label": "R", "target": {"type": "rooms", "rooms": ids}, "settings": {"mode": "vacuum", "fan": "Turbo"}, **kw}
Zs = lambda ids, **kw: {"id": "z%d" % next(_n), "label": "Z", "target": {"type": "zones", "zones": ids}, **kw}
def go_cleaning(c, d, sq, wm=1):
    d.st.state, d.st.work_mode = "cleaning", wm; run_for(c, sq, 2)
def go_docked(c, d, sq, wm=0):
    d.st.state, d.st.work_mode = "docked", wm

# ---- feliz: rooms luego rooms, ajustes antes de lanzar con 0,3 s ----
c, d, sq = mk()
r = sq.start([R([1, 2]), R([3], label="R2")], "Doble")
check(r["ok"] and sq.snapshot()["status"] == "running" and sq.snapshot()["idx"] == 0)
check(to_phase(c, sq, "WAIT_START"), "llega a WAIT_START")
ctrl = [x[1] for x in d.sent]
check(ctrl[0] == cmd.fan("Turbo") and ctrl[1] == cmd.water("Off") and ctrl[2] == cmd.mop("Off"), ctrl)
check(ctrl[-1] == cmd.clean_rooms([1, 2], False), ctrl)
ts = [x[0] for x in d.sent]
check(all(b - a >= 0.3 for a, b in zip(ts, ts[1:3])), ts)
check(d.restricted == 1 and d.launches == ["Doble · paso 1/2"], d.launches)
go_cleaning(c, d, sq); check(sq.run["phase"] == "RUNNING")
run_for(c, sq, 120)
go_docked(c, d, sq)
run_for(c, sq, 2); check(sq.run["phase"] == "SETTLE", sq.run["phase"])
run_for(c, sq, 30); check(sq.snapshot()["idx"] == 0, "aún en gap")
run_for(c, sq, 20); check(sq.snapshot()["idx"] == 1, sq.snapshot())
check(to_phase(c, sq, "WAIT_START") and d.sent[-1][1] == cmd.clean_rooms([3], False))
go_cleaning(c, d, sq); run_for(c, sq, 90); go_docked(c, d, sq); run_for(c, sq, 60)
check(sq.snapshot()["status"] == "done" and "done" in d.ev(), d.ev())
check(d.ev().count("step_done") == 2 and d.ev()[0] == "started")

# ---- rooms luego zonas ----
c, d, sq = mk()
sq.start([R([1]), Zs([5, 6], settings={"twice": True})], "RZ")
to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 90); go_docked(c, d, sq); run_for(c, sq, 60)
to_phase(c, sq, "WAIT_START"); check(d.zones == [([5, 6], True)], d.zones)
check(d.restricted == 2)

# ---- no avanza por 'docked' a secas ni en recarga-reanudar (wm 33) ----
c, d, sq = mk()
sq.start([R([1]), R([2])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 100)
go_docked(c, d, sq, wm=33); d.st.battery = 20
run_for(c, sq, 600)
check(sq.snapshot()["idx"] == 0 and sq.run["phase"] == "WAIT_END", sq.run["phase"])
go_cleaning(c, d, sq, wm=10); run_for(c, sq, 100); check(sq.run["phase"] == "RUNNING")
go_docked(c, d, sq); run_for(c, sq, 60); check(sq.snapshot()["idx"] == 1)
# recarga: reanuda dentro del gap -> vuelve a RUNNING
c, d, sq = mk()
sq.start([R([1]), R([2])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 100)
go_docked(c, d, sq); run_for(c, sq, 10); check(sq.run["phase"] == "SETTLE")
go_cleaning(c, d, sq); check(sq.run["phase"] == "RUNNING" and sq.snapshot()["idx"] == 0)

# ---- WAIT_START: timeout + 2 relanzamientos + fallo ----
c, d, sq = mk()
sq.start([R([1])]); to_phase(c, sq, "WAIT_START")
run_for(c, sq, 400)
launches = [x for x in d.sent if x[1] == cmd.clean_rooms([1], False)]
check(len(launches) == 3 and sq.snapshot()["status"] == "failed", (len(launches), sq.snapshot()))
check("failed" in d.ev())
# on_fail skip -> sigue con el siguiente y acaba 'partial'
c, d, sq = mk()
sq.start([R([1], on_fail="skip"), R([2])]); to_phase(c, sq, "WAIT_START"); run_for(c, sq, 185)
check(sq.snapshot()["idx"] == 1 and sq.snapshot()["status"] == "running" and "step_failed" in d.ev(), sq.snapshot())
to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 90); go_docked(c, d, sq); run_for(c, sq, 60)
check(sq.snapshot()["status"] == "partial", sq.snapshot())
# zonas: start_zones devuelve error -> fallo del paso
c, d, sq = mk(); d.zone_res = {"ok": False, "error": "no entró en modo zonas"}
sq.start([Zs([5])]); run_for(c, sq, 10)
check(sq.snapshot()["status"] == "failed" and "modo zonas" in sq.snapshot()["error"], sq.snapshot())
# zona eliminada
c, d, sq = mk(); d.missing = [5]
sq.start([Zs([5])]); run_for(c, sq, 3)
check(sq.snapshot()["status"] == "failed" and "eliminada" in sq.snapshot()["error"])

# ---- pausa 10 min y reanuda ----
c, d, sq = mk()
sq.start([R([1])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 100)
d.st.state, d.st.work_mode = "paused", 4; run_for(c, sq, 600)
check(sq.snapshot()["status"] == "running" and sq.run["phase"] == "RUNNING")
go_cleaning(c, d, sq); run_for(c, sq, 60); go_docked(c, d, sq); run_for(c, sq, 60)
check(sq.snapshot()["status"] == "done")

# ---- paro humano ----
for kind in ("stop", "home", "cancel"):
    c, d, sq = mk(); sq.start([R([1]), R([2])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq)
    sq.user_event(kind); check(sq.snapshot()["status"] == "aborted" and "aborted" in d.ev(), kind)
    n = len(d.sent); run_for(c, sq, 100); check(len(d.sent) == n, "no sigue tras abortar")
sq.user_event("pause"); check(sq.snapshot()["status"] == "aborted")
# interrupción: en la base casi sin limpiar -> abortada
c, d, sq = mk(); sq.start([R([1]), R([2])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 10)
go_docked(c, d, sq); run_for(c, sq, 5); check(sq.snapshot()["status"] == "aborted", sq.snapshot())
# parado fuera de la base
c, d, sq = mk(); sq.start([R([1])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 100)
d.st.state, d.st.work_mode = "idle", 0; run_for(c, sq, 40); check(sq.snapshot()["status"] == "aborted")

# ---- ocupado al empezar: HOLD y luego fallo ----
c, d, sq = mk(); d.st.state = "cleaning"
sq.start([R([1])]); run_for(c, sq, 30); check(sq.run["phase"] == "PREFLIGHT" and "hold" in d.ev() and not d.sent)
d.st.state = "docked"; run_for(c, sq, 5); check(sq.run["phase"] in ("APPLY", "WAIT_START"))
c, d, sq = mk(); d.st.state = "cleaning"; sq.start([R([1])]); run_for(c, sq, 700)
check(sq.snapshot()["status"] == "failed" and "ocupado" in sq.snapshot()["error"], sq.snapshot())

# ---- puerta de batería ----
c, d, sq = mk(); d.st.battery = 30
sq.start([R([1])]); run_for(c, sq, 60); check(not d.sent and sq.run["phase"] == "PREFLIGHT")
d.st.battery = 45; run_for(c, sq, 10); check(d.sent)
c, d, sq = mk(); d.st.battery = 30
sq.start([R([1], batt_min=20)]); run_for(c, sq, 10); check(d.sent, "batt_min por paso")

# ---- avisos: agua solo si el paso moja ----
c, d, sq = mk(); d.st.fault = 522
sq.start([{"target": {"type": "rooms", "rooms": [1]}, "settings": {"mode": "both"}}]); run_for(c, sq, 3)
check(sq.snapshot()["status"] == "failed" and not d.sent)
c, d, sq = mk(); d.st.fault = 522; sq.start([R([1])]); run_for(c, sq, 5); check(d.sent, "vacuum ignora aviso de agua")

# ---- error durante el paso: fatal aunque on_fail=skip ----
c, d, sq = mk(); sq.start([R([1], on_fail="skip"), R([2])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 30)
d.st.state, d.st.fault = "error", 510; run_for(c, sq, 3)
check(sq.snapshot()["status"] == "failed" and any(e.get("fault") == 510 for e in d.events))

# ---- sin conexión ----
c, d, sq = mk(); sq.start([R([1])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 100)
d.st.online = False; run_for(c, sq, 300); check(sq.snapshot()["status"] == "running")
d.st.online = True; run_for(c, sq, 5); check(sq.run["offline_since"] is None)
d.st.online = False; run_for(c, sq, 700); check(sq.snapshot()["status"] == "failed")

# ---- reinicio en cada fase ----
for phase in ("PREFLIGHT", "APPLY", "LAUNCH", "WAIT_START", "RUNNING", "WAIT_END", "SETTLE"):
    store = Q.MemStore(); c, d, sq = mk(store)
    sq.start([R([1]), R([2])])
    if phase in ("PREFLIGHT",):
        pass
    elif phase in ("APPLY", "LAUNCH", "WAIT_START"):
        to_phase(c, sq, "APPLY" if phase == "APPLY" else "WAIT_START")
    else:
        to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 100)
        if phase in ("WAIT_END", "SETTLE"):
            go_docked(c, d, sq); run_for(c, sq, 2)
        if phase == "SETTLE": run_for(c, sq, 2)
    sq.run["phase"] = phase if phase != "APPLY" else "APPLY"       # forzar la fase persistida
    sq._save()
    d2 = Drv(c); d2.st.state = d.st.state; d2.st.work_mode = d.st.work_mode
    sq2 = Q.Sequencer(d2, store, c); check(sq2.active, phase); sq2.resume()
    check(sq2.run["phase"] == {"APPLY": "PREFLIGHT", "LAUNCH": "WAIT_START"}.get(phase, phase) and "resumed" in d2.ev(), (phase, sq2.run["phase"]))
    # nunca relanza el paso 1 si el robot ya limpia
    if phase in ("RUNNING", "WAIT_END", "SETTLE"):
        before = len(d2.sent); run_for(c, sq2, 1)
        check(not any(x[1] == cmd.clean_rooms([1], False) for x in d2.sent), phase)
# reinicio con el robot limpiando en WAIT_START -> RUNNING sin relanzar
store = Q.MemStore(); c, d, sq = mk(store); sq.start([R([1])]); to_phase(c, sq, "WAIT_START")
d2 = Drv(c); d2.st.state, d2.st.work_mode = "cleaning", 1
sq2 = Q.Sequencer(d2, store, c); sq2.resume(); run_for(c, sq2, 3)
check(sq2.run["phase"] == "RUNNING" and not d2.sent)
# reinicio en WAIT_START con robot en la base y fase vieja -> relanza (attempts+1)
store = Q.MemStore(); c, d, sq = mk(store); sq.start([R([1])]); to_phase(c, sq, "WAIT_START"); c.t += 500
sq2 = Q.Sequencer(Drv(c), store, c); sq2.resume(); sq2.d.st.state = "docked"; run_for(c, sq2, 2)
check(sq2.run["attempts"] == 2 and any(x[1] == cmd.clean_rooms([1], False) for x in sq2.d.sent))
# caducada
store = Q.MemStore(); c, d, sq = mk(store); sq.start([R([1])]); c.t += 9 * 3600
sq2 = Q.Sequencer(Drv(c), store, c); sq2.resume(); check(sq2.snapshot()["status"] == "failed")
# FileStore ida y vuelta
import tempfile
fs = Q.FileStore(os.path.join(tempfile.mkdtemp(), "seq.json"))
c, d, sq = mk(fs); sq.start([R([1])]); check(Q.Sequencer(d, fs, c).snapshot()["name"] == "Secuencia")

# ---- horarios: ventana, sello, gracia, perdida, once ----
def plan(**kw):
    p = {"id": "p1", "name": "Plan", "enable": True, "time": "10:30", "days": ["lun"],
         "steps": [R([1]), R([2])]}
    p.update(kw); return p
c, d, sq = mk(); P = plan()
check(sq.check_schedules([P]) == ["p1"] and sq.active)
check(sq.run["origin"] == "schedule" and sq.run["plan_id"] == "p1")
# mismo minuto tras reinicio: no duplica
sq2 = Q.Sequencer(d, sq.store, c); sq2.run["status"] = "done"; check(sq2.check_schedules([P]) == [], "sello persistido")
# deshabilitado / otro día / aún no
c, d, sq = mk(); check(sq.check_schedules([plan(enable=False), plan(days=["mar"], id="p2"), plan(time="11:00", id="p3")]) == [])
# robot sin conexión: reintenta dentro de la gracia y arranca tarde
c, d, sq = mk(); d.st.online = False
c.t += 120; check(sq.check_schedules([P]) == [])
d.st.online = True; c.t += 240; check(sq.check_schedules([P]) == ["p1"], "arranque tarde")
# pasada la gracia -> perdida (aviso, sin arrancar), una sola vez
c, d, sq = mk(); d.st.online = False; c.t += 11 * 60
check(sq.check_schedules([P]) == [] and d.ev() == ["missed"] and sq.snapshot()["status"] == "missed", d.ev())
sq.check_schedules([P]); check(d.ev() == ["missed"], "una vez")
# ocupado por otra secuencia: no arranca, aviso perdida si agota gracia
c, d, sq = mk(); sq.start([R([1])]); c.t += 11 * 60
sq.check_schedules([P]); check("missed" in d.ev() and sq.active)
# hace mucho: se ignora
c, d, sq = mk(); c.t += 3 * 3600; check(sq.check_schedules([P]) == [] and not d.events)
# once con fecha: consumida tras lanzar
c, d, sq = mk(); O = plan(id="o1", once=True, date="2026-12-21", days=[])
check(sq.check_schedules([O]) == ["o1"] and sq.run["once"])
sq.user_event("stop"); check(sq.check_schedules([O]) == [], "once consumido")
check(any(e["event"] == "aborted" and e["once"] for e in d.events))
O2 = plan(id="o1", once=True, date="2026-12-22", days=[]); c.t += 86400
check(sq.check_schedules([O2]) == ["o1"], "re-armado con otra fecha")
# snapshot: claves del contrato
check(set(sq.snapshot()) == {"status", "plan_id", "name", "idx", "steps_total", "step_label", "phase",
                             "started_ts", "error", "origin"})
check(Q.Sequencer(d, Q.MemStore(), c).snapshot()["status"] == "idle")

# ---- skip ----
c, d, sq = mk(); sq.start([R([1]), R([2])]); to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 10)
check(sq.skip()["ok"] and d.sent[-1][1] == cmd.home() and sq.active)
go_docked(c, d, sq); run_for(c, sq, 60); check(sq.snapshot()["idx"] == 1, sq.snapshot())
to_phase(c, sq, "WAIT_START"); go_cleaning(c, d, sq); run_for(c, sq, 90); go_docked(c, d, sq); run_for(c, sq, 60)
check(sq.snapshot()["status"] == "partial")
# start inválido / doble
c, d, sq = mk(); check(not sq.start([])["ok"]); sq.start([R([1])]); check(not sq.start([R([2])])["ok"])
print("OK", ok)
