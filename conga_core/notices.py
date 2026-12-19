"""Canal de avisos robot -> CA (Track C, paso 1). Solo lado CA, OFF por defecto.

RobotApp reenvía los eventos de everest por el WebSocket como `push_ai_thing`
(`sweeper-transmit/transmit/to_bind`, content.data.controller == "push_ai_thing"), pero los descarta
con `notify_id -1` mientras su tabla de avisos esté vacía. La tabla se llena al contestar el sondeo
`sweeper-app-user/robot/get_notice_config` con `result` = ARRAY de
{noticeId, noticeType, noticeName "<a>_<num>", open, createTime} (CManagerWebsocket.c wsRecvData,
~l.511-575 [verificado en el decompilado]). Con pref `robot_notices` activa respondemos con una
entrada (num 1590); el formato exacto de la respuesta completa es [inferido] hasta la prueba en vivo.
"""
import time
from collections import deque

NOTICE_SERVICE = "sweeper-app-user/robot/get_notice_config"
NOTICE_NUM = 1590          # clase AI sin uso (las reales son < 1013)
NOTICE_ID = 9001
RING_MAX = 200


def build_notice_config_reply(trace="", num=NOTICE_NUM, notice_id=NOTICE_ID, service=NOTICE_SERVICE) -> dict:
    """Respuesta con la tabla de una entrada. noticeType = 1 = primer número de noticeName
    (el robot compara ambos; si coinciden solo elige setters especiales, num desconocido no hace nada)."""
    return {"code": 0, "traceId": str(trace), "service": service,
            "result": [{"noticeId": int(notice_id), "noticeType": 1,
                        "noticeName": f"1_{int(num)}", "open": 1, "createTime": 0}]}


def parse_push_ai_thing(msg, now=None) -> dict | None:
    """Mensaje del robot (dict o str JSON) -> {obj_id,type,room_name,received_at}, o None si no es un
    push_ai_thing. Tolerante a basura: campos ausentes/erróneos quedan en None / ""."""
    try:
        if isinstance(msg, (str, bytes)):
            import json
            msg = json.loads(msg)
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, str):
            import json
            content = json.loads(content)
        data = (content or {}).get("data") if isinstance(content, dict) else None
        if not isinstance(data, dict) or data.get("controller") != "push_ai_thing":
            return None
        def _int(v):
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        room = data.get("room_name")
        return {"obj_id": _int(data.get("obj_id")), "type": _int(data.get("type")),
                "room_name": room if isinstance(room, str) else ("" if room is None else str(room)),
                "received_at": time.time() if now is None else now}
    except Exception:
        return None


class NoticeRing:
    def __init__(self, maxlen=RING_MAX):
        self._d = deque(maxlen=maxlen)
        self.enabled = False   # pref robot_notices (o CA_ROBOT_NOTICES=1)

    def add(self, n: dict):
        self._d.append(n)

    def __len__(self):
        return len(self._d)

    def __iter__(self):
        return iter(list(self._d))

    def last(self, n=50) -> list:
        return list(self._d)[-n:]
