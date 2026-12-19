"""Gestión de zonas de Clean Assistant.

Clean Assistant es la fuente de la verdad de sus zonas: las guarda (zones.json) y,
en cada cambio, reenvía al robot la lista COMPLETA del grupo afectado (así funcionan
set_virwall y set_area: reemplazo de lista completa).

Tipos:
  nogo    -> zona prohibida   (set_virwall, Type 200)
  nomop   -> zona sin fregona (set_virwall, Type 301)
  clean   -> zona de limpieza (set_area,    Type 200, 1 pasada)
  clean2  -> zona de limpieza (set_area,    Type 201, doble pasada)
"""
from __future__ import annotations
import json
import os
import time

from conga_core import commands as cmd

# kind -> (grupo, Type del comando)
KINDS = {
    "nogo":   ("restricted", cmd.VIRWALL_NOGO),
    "nomop":  ("restricted", cmd.VIRWALL_NOMOP),
    "clean":  ("cleaning",   cmd.AREA_ONE),
    "clean2": ("cleaning",   cmd.AREA_TWICE),
}
KIND_LABEL = {"nogo": "Prohibida", "nomop": "Sin fregona",
              "clean": "Limpieza", "clean2": "Limpieza x2"}


class ZoneStore:
    def __init__(self, path: str = "zones.json"):
        self.path = path
        self.zones: list[dict] = []
        self._load()

    def _load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.zones = json.load(f).get("zones", [])
            except Exception:
                self.zones = []

    def _save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"zones": self.zones}, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def add(self, kind: str, points, name: str = "", mapid=None) -> dict:
        if kind not in KINDS:
            raise ValueError(f"tipo de zona desconocido: {kind}")
        zid = int(time.time() * 1000) % 2_000_000_000
        used = {int(x["id"]) for x in self.zones}
        while zid in used:   # dos altas en el mismo milisegundo no pueden compartir id
            zid += 1
        z = {"id": zid,
             "kind": kind,
             "name": name or KIND_LABEL[kind],
             "mapid": mapid,
             "points": [[round(float(x), 4), round(float(y), 4)] for x, y in points]}
        self.zones.append(z)
        self._save()
        return z

    def for_map(self, mapid):
        """Zonas del mapa dado. Las antiguas (sin mapid) se asignan al mapa activo la
        primera vez que se consultan (antes las zonas no distinguían mapa)."""
        if mapid is None:
            return list(self.zones)
        migrated = False
        for z in self.zones:
            if z.get("mapid") is None:
                z["mapid"] = mapid
                migrated = True
        if migrated:
            self._save()
        return [z for z in self.zones if z.get("mapid") == mapid]

    def rename(self, zid: int, name: str) -> dict | None:
        z = next((x for x in self.zones if x["id"] == int(zid)), None)
        if z and name.strip():
            z["name"] = name.strip()
            self._save()
        return z

    def update_points(self, zid: int, points) -> dict | None:
        z = next((x for x in self.zones if x["id"] == int(zid)), None)
        if z and points:
            z["points"] = [[round(float(x), 4), round(float(y), 4)] for x, y in points]
            self._save()
        return z

    def delete(self, zid: int) -> bool:
        n = len(self.zones)
        self.zones = [z for z in self.zones if z["id"] != int(zid)]
        if len(self.zones) != n:
            self._save()
            return True
        return False

    def remove_map(self, mapid) -> int:
        """Borra todas las zonas de un mapa (al borrar el mapa). Devuelve cuántas quitó."""
        n = len(self.zones)
        self.zones = [z for z in self.zones if z.get("mapid") != mapid]
        if len(self.zones) != n:
            self._save()
        return n - len(self.zones)

    def group_of(self, kind: str) -> str:
        return KINDS[kind][0]

    def cleaning_zones(self, map_head_id: int, ids=None, twice=None) -> list:
        """Zonas de limpieza del mapa activo (o solo las de `ids`), en el formato de cmd.set_area.
        `twice` sobrescribe el tipo: True = doble pasada (Type 201), False = una (Type 200),
        None = el que dicta el `kind` de cada zona (paso de una secuencia/horario)."""
        want = {int(i) for i in ids} if ids else None
        out = []
        for z in self.zones:
            if not (KINDS[z["kind"]][0] == "cleaning" and z.get("mapid") in (map_head_id, None)
                    and (want is None or int(z["id"]) in want)):
                continue
            typ = KINDS[z["kind"]][1] if twice is None else (cmd.AREA_TWICE if twice else cmd.AREA_ONE)
            out.append({"points": z["points"], "type": typ, "name": z["name"], "id": z["id"]})
        return out

    def missing_cleaning_ids(self, map_head_id: int, ids) -> list:
        """Ids de `ids` que NO son zonas de limpieza existentes del mapa activo (borradas, de otro
        mapa o de tipo prohibida/sin fregona). Lo usan los horarios/secuencias antes de lanzar."""
        have = {int(z["id"]) for z in self.cleaning_zones(map_head_id)}
        return [int(i) for i in (ids or []) if int(i) not in have]

    def build_command(self, group: str, map_head_id: int):
        """Comando (set_virwall o set_area) con las zonas del grupo DEL MAPA ACTIVO
        (más las heredadas sin mapid, que pertenecen al único mapa de antes)."""
        zs = [{"points": z["points"], "type": KINDS[z["kind"]][1],
               "name": z["name"], "id": z["id"]}
              for z in self.zones
              if KINDS[z["kind"]][0] == group and z.get("mapid") in (map_head_id, None)]
        if group == "restricted":
            return cmd.set_virwall(zs, map_head_id)
        return cmd.set_area(zs, map_head_id)
