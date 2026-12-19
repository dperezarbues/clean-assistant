# -*- coding: utf-8 -*-
# 7090 (gen. nueva): pausar/reanudar con el tipo del modo en curso, workModes de pausa/vuelta/zonas,
# y limpieza por zonas con la secuencia de la app oficial (get_map mask 2 -> set_area -> set_mode 6/1).
import asyncio, json, os, sys, tempfile, threading
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import commands as cmd
from conga_core.robot import RealRobot
from conga_core.state import RobotState

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

# tabla workMode -> type (com.irobotix.common.robot.a.a)
check(cmd.mode_type_for(1) == 0 and cmd.mode_type_for(4) == 0, "global")
check(cmd.mode_type_for(30) == 6 and cmd.mode_type_for(31) == 6 and cmd.mode_type_for(35) == 6, "zonas")
check(cmd.mode_type_for(36) == 2 and cmd.mode_type_for(37) == 2, "fregado")
check(cmd.mode_type_for(None) == 2 and cmd.mode_type_for(999) == 2, "desconocido -> 2 (como antes)")
check(cmd.zone_mode(123) == {"control": "get_map", "mask": 2, "mapid": 123, "type": 0}, "zone_mode")
check(cmd.start_zones() == {"control": "set_mode", "mapid": 0, "type": 6, "value": 1}, "start_zones")

# RealRobot: pause/resume genéricos (tipo 2) -> tipo del modo en curso
class Cfg:
    project_type = "CECOTECCRL30V-7004"

sent = []
rb = RealRobot.__new__(RealRobot)
rb.cfg = Cfg(); rb.log = lambda *a: None
rb._lock = threading.Lock(); rb._wlock = threading.Lock()
rb._oneoff = None; rb._prefs = {}; rb.rooms_meta = lambda: {}
rb.state = RobotState(); rb.state.map_head_id = 99
import conga_core.robot as R
R.ws.send = lambda s, m: sent.append(json.loads(json.loads(m)["content"]))
rb._sock = object()
for wm, typ in ((1, 0), (4, 0), (30, 6), (31, 6), (36, 2), (None, 2)):
    rb.state.work_mode = wm
    rb.command(cmd.pause()); check(sent[-1]["type"] == typ and sent[-1]["value"] == 2, (wm, sent[-1]))
    rb.command(cmd.resume()); check(sent[-1]["type"] == typ and sent[-1]["value"] == 1, (wm, sent[-1]))
rb.state.work_mode = 1
rb.command(cmd.home()); check(sent[-1]["type"] == 3, "home sin tocar")
rb.command(cmd.select_mode("Fregado")); check(sent[-1]["type"] == 2 and sent[-1]["value"] == 4, "elegir modo sin tocar")

# estados
def st(wm, charge=0):
    s = RobotState(); s.update_from_report({"workMode": wm, "chargeStatus": charge}); return s.state
check(st(4) == "paused" and st(31) == "paused" and st(37) == "paused", "pausas")
check(st(30) == "cleaning" and st(1) == "cleaning" and st(10) == "cleaning", "limpiando (10: #9)")
check(st(32) == "returning" and st(5) == "returning" and st(47) == "returning", "volviendo")
check(st(35) == "idle" and st(0) == "idle", "reposo / zonas listas")
check(st(1, charge=1) == "docked", "en la base")

# limpieza por zonas desde CA (backend.app, robot simulado)
from backend import app as A
from backend.zones import ZoneStore

class FakeRobot:
    """Simula el 7090: entra en 35 con get_map mask 2; solo acepta set_area en 35; 6/1 -> 30."""
    def __init__(self, enter_zone_mode=True):
        self.state = RobotState(); self.state.map_head_id = 1752848496
        self.state.state = "docked"; self.state.work_mode = 0
        self.sent = []; self.areas = None; self.enter = enter_zone_mode
    def command(self, c):
        self.sent.append(c)
        if c.get("control") == "get_map" and c.get("mask") == 2 and self.enter:
            self.state.work_mode = 35
        elif c.get("control") == "set_area" and self.state.work_mode == 35 \
                and c["map_head_id"] == self.state.map_head_id:
            self.areas = c["virwallList"]
        elif c.get("control") == "set_mode" and c.get("type") == 6 and c.get("value") == 1 and self.areas:
            self.state.work_mode = 30
        return {"result": 0}

tmp = tempfile.mkdtemp()
A.zones = ZoneStore(os.path.join(tmp, "zones.json"))
A.zones.zones = [
    {"id": 1, "kind": "clean", "name": "Sofá", "points": [(0, 0), (1, 0), (1, 1), (0, 1)], "mapid": 1752848496},
    {"id": 2, "kind": "clean2", "name": "Mesa", "points": [(2, 2), (3, 2), (3, 3), (2, 3)], "mapid": 1752848496},
    {"id": 3, "kind": "nogo", "name": "Cables", "points": [(4, 4), (5, 4), (5, 5), (4, 5)], "mapid": 1752848496},
    {"id": 4, "kind": "clean", "name": "Otro mapa", "points": [(0, 0), (1, 0), (1, 1)], "mapid": 1},
]
A.ZONE_MODE_TIMEOUT_S = A.ZONE_START_TIMEOUT_S = 1

A.robot = fr = FakeRobot()
res = asyncio.run(A._clean_zones([1]))
check(res == {"ok": True, "zones": [1]}, res)
check([c["control"] for c in fr.sent] == ["get_map", "set_area", "set_mode"], fr.sent)
check(fr.sent[0]["mask"] == 2 and fr.sent[0]["mapid"] == 1752848496, fr.sent[0])
check(fr.sent[1]["area_type"] == 3 and [z["ID"] for z in fr.areas] == [1], fr.sent[1])
check(fr.sent[2]["type"] == 6 and fr.sent[2]["value"] == 1, fr.sent[2])

A.robot = fr = FakeRobot()
res = asyncio.run(A._clean_zones(None))      # todas las de limpieza del mapa activo (no prohibidas ni de otro mapa)
check(res["ok"] and sorted(res["zones"]) == [1, 2], res)
check([z["Type"] for z in fr.areas] == [cmd.AREA_ONE, cmd.AREA_TWICE], fr.areas)

A.robot = fr = FakeRobot(enter_zone_mode=False)   # no entra en 35 -> no manda set_area ni arranca
res = asyncio.run(A._clean_zones([1]))
check(not res["ok"] and "modo zonas" in res["error"], res)
check([c["control"] for c in fr.sent] == ["get_map"], fr.sent)

A.robot = fr = FakeRobot(); fr.state.state = "cleaning"       # limpiando: no interrumpir
res = asyncio.run(A._clean_zones([1]))
check(not res["ok"] and not fr.sent, res)

A.robot = fr = FakeRobot()
res = asyncio.run(A._clean_zones([3]))       # una prohibida no es de limpieza
check(not res["ok"] and not fr.sent, res)

# _resend_zones_and_prefs: no reenvía set_area de limpieza fuera de LEGACY (el 7090 lo rechaza fuera de 35)
# pero sí set_virwall (prohibidas); en LEGACY sigue reenviando ambos
A._ui_prefs["resend_before_clean"] = True
for legacy, want in ((False, ["set_virwall"]), (True, ["set_virwall", "set_area"])):
    A.LEGACY = legacy
    A.robot = fr = FakeRobot()
    A._resend_zones_and_prefs()
    got = [c["control"] for c in fr.sent if c["control"] in ("set_virwall", "set_area")]
    check(got == want, (legacy, got))
A.LEGACY = False

# ZoneStore.cleaning_zones(twice=...) y missing_cleaning_ids (horarios/secuencias)
_zp = os.path.join(tempfile.mkdtemp(), "z.json")
_zs = ZoneStore(_zp)
_a = _zs.add("clean", [(0, 0), (1, 0), (1, 1)], "A", mapid=7)
_b = _zs.add("clean2", [(0, 0), (1, 0), (1, 1)], "B", mapid=7)
_n = _zs.add("nogo", [(0, 0), (1, 0), (1, 1)], "N", mapid=7)
_o = _zs.add("clean", [(0, 0), (1, 0), (1, 1)], "O", mapid=8)
ids = [_a["id"], _b["id"]]
check([z["type"] for z in _zs.cleaning_zones(7, ids)] == [cmd.AREA_ONE, cmd.AREA_TWICE], "tipo por kind")
check([z["type"] for z in _zs.cleaning_zones(7, ids, twice=True)] == [cmd.AREA_TWICE] * 2, "forzar 2 pasadas")
check([z["type"] for z in _zs.cleaning_zones(7, ids, twice=False)] == [cmd.AREA_ONE] * 2, "forzar 1 pasada")
check(_zs.missing_cleaning_ids(7, ids + [_n["id"], _o["id"], 12345]) == [_n["id"], _o["id"], 12345], "inexistentes/otro mapa/prohibida")
check(_zs.missing_cleaning_ids(7, ids) == [], "todas existen")

print("OK", ok)
