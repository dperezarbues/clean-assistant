"""Canal de avisos robot -> CA (Track C, paso 1). Solo lado CA, OFF por defecto.

RobotApp reenvía los eventos de everest por el WebSocket como `push_ai_thing`
(`sweeper-transmit/transmit/to_bind`, content.data.controller == "push_ai_thing"), pero los descarta
con `notify_id -1` mientras su tabla de avisos esté vacía. La tabla se llena al contestar el sondeo
`sweeper-app-user/robot/get_notice_config` con `result` = ARRAY de
{noticeId, noticeType, noticeName "<a>_<num>", open, createTime} (CManagerWebsocket.c wsRecvData,
~l.511-575 [verificado en el decompilado]). Con pref `robot_notices` activa respondemos con una
entrada por clase 1001..1020 + 1590 (nota 67: con solo la 1590 el robot descartaba todo con notify_id -1).
"""
import time
from collections import deque

NOTICE_SERVICE = "sweeper-app-user/robot/get_notice_config"
NOTICE_NUM = 1590          # clase AI sin uso (las reales son < 1013)
NOTICE_ID = 9001
RING_MAX = 200


AI_CLASS_NUMS = tuple(range(1001, 1021))     # clases de IA 1001..1020 (las reales llegan a ~1016)
NOTICE_ID_BASE = 9000                        # noticeId = 9000 + num (unico por entrada; 1590 -> 9001 se mantiene aparte)


def notice_nums() -> list:
    """Numeros de clase de la tabla: 1001..1020 + 1590 (aviso 'tap' sintetico). 21 entradas << 50 huecos."""
    return list(AI_CLASS_NUMS) + [NOTICE_NUM]


def build_notice_config_reply(trace="", num=None, notice_id=None, service=NOTICE_SERVICE, enabled=True) -> dict:
    """Respuesta de get_notice_config: UNA entrada por clase de IA (1001..1020) + la 1590, cada una con
    noticeName "1_<num>" (el robot guarda N=<num> y busca por num en handleGetNotifyId; con tabla de una
    sola entrada todas las clases reales daban notify_id -1, nota 67). noticeType 1 = primer numero de
    noticeName. open=1 con enabled, open=0 al desactivar (el robot conserva su ultima tabla si no llega
    un array, asi que el rollback tambien es un array, con las mismas entradas cerradas).
    `num`/`notice_id` (compat): fuerzan una tabla de una sola entrada."""
    if num is not None:
        entries = [(int(num), int(notice_id) if notice_id is not None else NOTICE_ID)]
    else:
        entries = [(n, NOTICE_ID if n == NOTICE_NUM else NOTICE_ID_BASE + n) for n in notice_nums()]
    op = 1 if enabled else 0
    return {"code": 0, "traceId": str(trace), "service": service,
            "result": [{"noticeId": nid, "noticeType": 1, "noticeName": f"1_{n}", "open": op, "createTime": 0}
                       for n, nid in entries]}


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
