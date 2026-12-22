"""Lista de obstáculos de la IA al volver a la base (pref ai_autolist_on_dock, OFF por defecto).

El robot no manda la lista de obstáculos por su cuenta si los avisos están apagados, y hasta ahora
solo POST /api/ai-objects/refresh enviaba get_mark_ai_thing. Con esta opción, cuando una limpieza
termina y el robot lleva SETTLE_S segundos en la base (docked/charging), CA lo pide UNA vez; las
fotos que falten llegan luego por el pedido automático de siempre (RealRobot.ai_autofetch).

Reglas: se arma solo al ver "cleaning"; "paused"/"returning"/"idle" mantienen el armado pero no
disparan; dispara como mucho una vez por limpieza y nunca mientras limpia. Solo para RealRobot
(el único driver con request_ai_photo / get_mark_ai_thing).
"""

ARM_STATES = ("cleaning",)
DOCK_STATES = ("docked", "charging")
SETTLE_S = 10.0      # el robot debe llevar este tiempo en la base (rebotes al acoplar, recargas)


class AutoListTrigger:
    def __init__(self, settle_s: float = SETTLE_S):
        self.settle_s = settle_s
        self.armed = False
        self._dock_since = None

    def update(self, state, now: float) -> bool:
        """Devuelve True justo una vez cuando toca pedir la lista."""
        if state in ARM_STATES:
            self.armed = True
            self._dock_since = None
            return False
        if not self.armed:
            return False
        if state not in DOCK_STATES:
            self._dock_since = None          # volviendo/pausado/idle: esperar a la base
            return False
        if self._dock_since is None:
            self._dock_since = now
        if now - self._dock_since < self.settle_s:
            return False
        self.armed = False
        self._dock_since = None
        return True


def supported(robot) -> bool:
    return hasattr(robot, "request_ai_photo") and getattr(robot, "ai", None) is not None
