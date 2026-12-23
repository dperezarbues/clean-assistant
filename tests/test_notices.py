# -*- coding: utf-8 -*-
# Avisos robot->CA (conga_core/notices.py): respuesta get_notice_config y parseo de push_ai_thing.
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.pop("CA_ROBOT_NOTICES", None)
from conga_core import notices as N
from conga_core import robot as R

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
def fx(n): return open(os.path.join(FIX, n), encoding="utf-8").read()

# ---- respuesta ----
r = N.build_notice_config_reply("T1")
check(r["service"] == N.NOTICE_SERVICE and r["code"] == 0 and r["traceId"] == "T1")
ents = r["result"]
check(isinstance(ents, list) and len(ents) == 21 and len(ents) < 50, len(ents))
nums = [int(e["noticeName"].split("_")[1]) for e in ents]
check(nums == list(range(1001, 1021)) + [1590], nums)
check(all(e["noticeType"] == 1 and e["open"] == 1 and e["noticeName"].startswith("1_") for e in ents))
check(all(isinstance(e[k], int) for e in ents for k in ("noticeId", "noticeType", "open", "createTime")))
check(len({e["noticeId"] for e in ents}) == len(ents), "noticeId unicos")
off = N.build_notice_config_reply("T2", enabled=False)["result"]
check([e["noticeName"] for e in off] == [e["noticeName"] for e in ents] and all(e["open"] == 0 for e in off)
      and [e["noticeId"] for e in off] == [e["noticeId"] for e in ents], "rollback: mismas entradas con open=0")
one = N.build_notice_config_reply("T3", num=1590, notice_id=9001)["result"]
check(len(one) == 1 and one[0]["noticeName"] == "1_1590" and one[0]["noticeId"] == 9001)

# ---- parseo ----
msg = json.loads(fx("notices_push_ai_thing.json"))
n = N.parse_push_ai_thing(msg, now=5.0)
check(n == {"obj_id": 7, "type": 1590, "room_name": "dilemma at (1.2,3.4)", "received_at": 5.0}, n)
check(N.parse_push_ai_thing(json.dumps(msg), now=1.0)["obj_id"] == 7)
for bad in (None, 5, "x", {}, {"content": 3}, {"content": "{no"}, {"content": json.dumps({"data": 1})},
            {"content": json.dumps({"data": {"controller": "status"}})}):
    check(N.parse_push_ai_thing(bad) is None, bad)
g = N.parse_push_ai_thing({"content": json.dumps({"data": {"controller": "push_ai_thing", "obj_id": "zz", "type": None,
                                                           "room_name": None}})})
check(g["obj_id"] is None and g["type"] is None and g["room_name"] == "", g)

# ---- anillo ----
ring = N.NoticeRing()
for i in range(250): ring.add({"i": i})
check(len(ring) == 200 and list(ring)[0]["i"] == 50 and ring.last(3)[-1]["i"] == 249)

# ---- robot ----
class Cfg:
    configured = True; cloud_ip = ""; cloud_port = 0; did = 1; sn = "s"; mac = "m"; userid = "u"
    jwt = "j"; factory_id = "f"; project_type = "p"
    def __getattr__(self, k): return ""
sent = []
R.ws.send = lambda tls, s: sent.append(json.loads(s))
req = json.dumps({"service": "sweeper-app-user/robot/get_notice_config", "traceId": "42"}).encode()
push = json.dumps(msg).encode()

rob = R.RealRobot(Cfg(), logger=lambda *a: None)
check(rob.notices.enabled is False)
rob._handle_msg(None, req)
check(isinstance(sent[-1]["result"], list) and len(sent[-1]["result"]) == 21 and all(e["open"] == 0 for e in sent[-1]["result"]), "OFF: tabla cerrada (rollback)")
rob._handle_msg(None, push)
check(len(rob.notices) == 0 and sent[-1]["result"] is True, "OFF: ignora")

rob.notices.enabled = True
rob._handle_msg(None, req)
check(sent[-1]["result"][0]["noticeName"] == "1_1001" and sent[-1]["traceId"] == "42"
      and all(e["open"] == 1 for e in sent[-1]["result"]), sent[-1])
rob._handle_msg(None, push)
check(len(rob.notices) == 1 and rob.notices.last(1)[0]["type"] == 1590)
check(len(rob.detections.list()) == 1 and rob.detections.list()[0]["source"] == "push", "push -> detecciones")
check(sent[-1] == {"code": 0, "traceId": sent[-1]["traceId"], "service": "sweeper-transmit/transmit/to_bind", "result": True})
rob._handle_msg(None, b'{"service":"sweeper-transmit/transmit/to_bind","content":"{{garbage"}')
check(len(rob.notices) == 1)

os.environ["CA_ROBOT_NOTICES"] = "1"
check(R.RealRobot(Cfg(), logger=lambda *a: None).notices.enabled is True)
print(f"test_notices: {ok} OK")
