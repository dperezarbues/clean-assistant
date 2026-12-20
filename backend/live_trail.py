"""Recorrido en vivo + zona limpiada de la limpieza actual, para MQTT (conga/<node>/live).

Funciones puras (sin MQTT): el puente (mqtt_bridge.MqttBridge.publish_live) las llama. Todo en
CELDAS del mapa recortado (mismo sistema que `pose.x/y`), así que una tarjeta solo tiene que
aplicar su propia transformación celda -> plano. Formato: ver MqttBridge.publish_live.
"""
from __future__ import annotations

import base64
import json

from conga_core.map import CLEANED_OFFSET

LIVE_CAP_BYTES = 16 * 1024      # tope duro del payload (límite cómodo de atributos de HA)
TRAIL_MAX = 300                 # puntos de recorrido en el payload retenido
TAIL_N = 60                     # últimos puntos sin submuestrear ([seq, x, y]); nunca se aclaran
DS_LADDER = (1, 2, 4, 8)        # factores de submuestreo de `cleaned` (primero se sube esto)


def _grid(m):
    """(bytes de la rejilla recortada, ancho, alto, x0, y0) o None."""
    try:
        x0, y0, w, h = m["bbox"]
        g = base64.b64decode(m["cells_b64"])
    except Exception:
        return None
    if not w or not h or len(g) < w * h:
        return None
    return g, w, h, x0, y0


def cleaned_cells(m) -> set:
    """Celdas limpiadas en el mapa `m` (build_map) como conjunto de coordenadas ABSOLUTAS
    (x + x0, y + y0), para que sigan siendo comparables si la caja recortada cambia entre
    frames. Limpiada = valor de rejilla id_habitación + CLEANED_OFFSET (marcado del firmware)."""
    if not m:
        return set()
    gr = _grid(m)
    if not gr:
        return set()
    g, w, h, x0, y0 = gr
    vals = {r["id"] + CLEANED_OFFSET for r in (m.get("rooms") or [])
            if r.get("named", True) and isinstance(r.get("id"), int)}
    if not vals:
        return set()
    out = set()
    for y in range(h):
        row = g[y * w:(y + 1) * w]
        if not any(v in vals for v in set(row)):
            continue
        for x, v in enumerate(row):
            if v in vals:
                out.add((x + x0, y + y0))
    return out


def cleaned_runs(cells: set, x0: int, y0: int, ds: int):
    """Celdas absolutas -> (runs [[y, x0, len], ...] relativos al bbox y divididos por ds, w, h)
    sin ajustar; w/h los pone el llamador. Un bloque ds x ds cuenta si alguna celda lo está."""
    blocks = {((x - x0) // ds, (y - y0) // ds) for x, y in cells}
    rows = {}
    for bx, by in blocks:
        rows.setdefault(by, []).append(bx)
    runs = []
    for by in sorted(rows):
        xs = sorted(rows[by])
        s = p = xs[0]
        for x in xs[1:]:
            if x == p + 1:
                p = x
                continue
            runs.append([by, s, p - s + 1])
            s = p = x
        runs.append([by, s, p - s + 1])
    return runs


def trail_to_cells(trail, m) -> list:
    """Traza en METROS (robot.trail) -> celdas del mapa recortado, 1 decimal. Misma fórmula que
    conga_core.map.build_map usa para pose/robot: celda = (metros - min)/res - bbox_origen."""
    wd = (m or {}).get("world") or {}
    bb = (m or {}).get("bbox")
    if not bb:
        return []
    mnx, mny, res = wd.get("min_x", -20.0), wd.get("min_y", -20.0), wd.get("res") or 0.05
    return [[round((x - mnx) / res - bb[0], 1), round((y - mny) / res - bb[1], 1)]
            for x, y in trail]


def thin(pts: list, n: int) -> list:
    """Submuestreo uniforme a <= n puntos conservando el primero y el último."""
    if len(pts) <= n:
        return pts
    if n < 2:
        return pts[-1:]
    step = (len(pts) - 1) / (n - 1)
    out = [pts[round(i * step)] for i in range(n)]
    out[-1] = pts[-1]
    return out


def thin_idx(n_pts: int, n: int) -> list:
    """Índices de `thin` (mismo criterio), para submuestrear listas paralelas a la vez."""
    return thin(list(range(n_pts)), n)


def seqs_for(trail_m, trail_seq):
    """Secuencias paralelas a `trail_m`, o None si no son fiables: sin `trail_seq` (robeye/legacy
    o secuencia invalidada), más cortas que la traza, o no estrictamente crecientes. Una de más al
    final (append concurrente) se recorta. Nunca se inventan."""
    if trail_seq is None:
        return None
    n = len(trail_m or [])
    sq = list(trail_seq)
    if len(sq) < n:
        return None
    sq = sq[:n]
    if any(a >= b for a, b in zip(sq, sq[1:])) or (sq and sq[0] < 1):
        return None
    return sq


def _dump(p) -> str:
    return json.dumps(p, separators=(",", ":"))


def build_payload(*, run, state, t, map_id, m, trail_m, base: set, cap=LIVE_CAP_BYTES,
                  trail_seq=None) -> str:
    """Payload JSON (str) de conga/<node>/live. `m` = robot.map (o None), `trail_m` = robot.trail
    en metros, `base` = celdas ya limpiadas al empezar el run (se restan). Si pasa de `cap`
    bytes: primero sube ds de `cleaned` (1,2,4,8), luego aclara el recorrido (`trail`/`trail_seq`;
    `tail` nunca). `trail_seq` = robot.trail_seq (nº de secuencia por punto, sobrevive al
    submuestreo del robot). Si no hay `trail_seq` o no es fiable, el payload NO lleva los tres
    campos de secuencia (el Panel usa el comportamiento antiguo en ese frame). Campos:
      seq       último nº de secuencia (0 = sin puntos)
      tail      últimos TAIL_N puntos sin submuestrear: [[seq, x, y], ...] (celdas, 1 decimal)
      trail_seq secuencias paralelas a `trail` (misma longitud), para ordenar/rellenar huecos"""
    p = {"v": 1, "run": run, "state": state, "t": t, "map": map_id, "frame": "cells",
         "bbox": None, "robot": None, "trail": [], "trail_n": 0,
         "cleaned": {"ds": 1, "w": 0, "h": 0, "runs": []}, "cleaned_cells": 0}
    sq = seqs_for(trail_m, trail_seq)
    if sq is not None:
        p.update({"seq": 0, "tail": [], "trail_seq": []})
    if not m or not m.get("bbox"):
        return _dump(p)
    bb = m["bbox"]
    p["bbox"] = list(bb)
    r = m.get("robot")
    if r and r.get("x") is not None:
        p["robot"] = [round(r["x"], 1), round(r["y"], 1),
                      None if r.get("angle") is None else round(r["angle"], 2)]
    full = trail_to_cells(trail_m or [], m)
    p["trail_n"] = len(full)
    if sq is not None:
        p["seq"] = sq[-1] if sq else 0
        p["tail"] = [[s_, x, y] for s_, (x, y) in zip(sq[-TAIL_N:], full[-TAIL_N:])]

    def _set_trail(n):
        idx = thin_idx(len(full), n)
        p["trail"] = [full[i] for i in idx]
        if sq is not None:
            p["trail_seq"] = [sq[i] for i in idx]

    _set_trail(TRAIL_MAX)
    trail = p["trail"]
    cells = cleaned_cells(m) - base
    p["cleaned_cells"] = len(cells)
    for ds in DS_LADDER:
        p["cleaned"] = {"ds": ds, "w": -(-bb[2] // ds), "h": -(-bb[3] // ds),
                        "runs": cleaned_runs(cells, bb[0], bb[1], ds)}
        s = _dump(p)
        if len(s.encode()) <= cap:
            return s
    n = len(trail)
    while len(s.encode()) > cap and n > 2:      # ds ya al máximo: aclara el recorrido
        n = max(2, n // 2)
        _set_trail(n)
        s = _dump(p)
    return s
