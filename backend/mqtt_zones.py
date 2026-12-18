"""Botones de Home Assistant para las zonas de limpieza (kinds `clean` / `clean2`).

Un `button` MQTT por zona de limpieza del mapa activo: pulsarlo lanza esa zona con la
secuencia normal de CA (get_map mask 2 -> set_area -> set_mode 6/1, ver app._clean_zones).
Código aparte de mqtt_bridge.py a propósito: el puente solo llama a cuatro ganchos.

  unique_id / object_id : <uid>_zone_<zone.id>       (estable: el id de la zona no cambia al renombrar)
  nombre                : "Limpiar zona <nombre>"     (se actualiza al renombrar)
  command_topic         : conga/<node>/zone_command   (payload = id de la zona)
"""
from __future__ import annotations

from backend.i18n import t


class ZoneButtons:
    def __init__(self, bridge):
        self.b = bridge
        self.zones_provider = None   # callable -> [{"id", "name", "kind"}] (zonas de limpieza del mapa activo)
        self.starter = None          # callable(zone_id) -> dict {"ok": bool, "error"?: str}; bloquea hasta acabar
        self._published: set[str] = set()

    @property
    def topic(self) -> str:
        return f"conga/{self.b.node}/zone_command"

    def _obj(self, uid, zid) -> str:
        return f"{uid}_zone_{zid}"

    def _zones(self):
        try:
            return list(self.zones_provider() or []) if self.zones_provider else []
        except Exception as e:
            self.b.log(f"  [MQTT] error leyendo zonas: {e}")
            return []

    def publish(self):
        """Anuncia un botón por zona y retira los de zonas que ya no existen."""
        b = self.b
        if not b.client:
            return
        uid, lang = b._current_uid(), b._lang()
        cur = set()
        for z in self._zones():
            obj = self._obj(uid, z["id"])
            cur.add(obj)
            b._disc("button", obj, {
                "name": f"{t(lang, 'Limpiar zona')} {z.get('name') or z['id']}",
                "unique_id": obj, "command_topic": self.topic,
                "payload_press": str(z["id"]), "icon": "mdi:vector-square"})
        for obj in self._published - cur:
            b._pub(f"{b.disc}/button/{obj}/config", "")
        self._published = cur

    def clear_all(self, uid: str):
        """Retira todos los botones de zona de `uid` (descubrimiento antiguo / rename)."""
        b = self.b
        for z in self._zones():
            b._pub(f"{b.disc}/button/{self._obj(uid, z['id'])}/config", "")
        for obj in self._published:
            if obj.startswith(f"{uid}_zone_"):
                b._pub(f"{b.disc}/button/{obj}/config", "")

    def sweep(self, topic: str) -> bool:
        """Config retenida `homeassistant/button/<uid>_zone_<id>/config`: la retira si la zona ya no
        existe. Devuelve True si el topic es de un botón de zona (aunque se conserve)."""
        parts = topic.split("/")
        prefix = f"{self.b.uid}_zone_"
        if len(parts) != 4 or not parts[2].startswith(prefix):
            return False
        if parts[2][len(prefix):] not in {str(z["id"]) for z in self._zones()}:
            self.b._pub(topic, "")
            self.b.log(f"[MQTT] retirada zona obsoleta de HA ({parts[2]})")
        return True

    def handle(self, payload: str):
        """Pulsación del botón. No hace nada si el robot no está en reposo/base."""
        b = self.b
        try:
            zid = int(payload)
        except ValueError:
            b.log(f"[MQTT] zona: id no válido '{payload}'")
            return
        if zid not in {int(z["id"]) for z in self._zones()}:
            b.log(f"[MQTT] zona {zid}: no es una zona de limpieza del mapa activo, ignorada")
            return
        st = getattr(b.robot.state, "state", None)
        if st not in ("idle", "docked"):
            b.log(f"[MQTT] zona {zid}: rechazada, el robot no está en reposo/base (estado={st})")
            return
        if not self.starter:
            b.log(f"[MQTT] zona {zid}: sin arrancador configurado")
            return
        res = self.starter(zid) or {}
        if res.get("ok"):
            b.log(f"[MQTT] limpiar zona {zid}")
        else:
            b.log(f"[MQTT] zona {zid}: no arrancó ({res.get('error')})")
