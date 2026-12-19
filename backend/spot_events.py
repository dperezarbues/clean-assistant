"""Detectores de eventos para 'puntos aprendidos' (notes/27 s2, s3, s9). Funciones puras.

detect_dwell(samples) -> [(x, y, t0, t1), ...]  (formato de `evidence["dwell"]` de SpotStore.add_run)

Un 'dwell' es un episodio en que el robot se mueve < MIN_MOVE_M en DWELL_WINDOW_S segundos mientras
limpia (algo lo frena: cable, pata de silla, escape). Un episodio aislado puede ser un giro, una
pausa o el dock, asi que SOLO se informan los episodios que se repiten >= MIN_REPEATS veces dentro
de CLUSTER_R_M (mitigacion de falsos positivos de notes/27 s9). Se ignoran los primeros
IGNORE_AFTER_START_S segundos tras el inicio (o tras cada reanudacion).
"""
from __future__ import annotations
import math

DWELL_PARAMS = {
    "window_s": 6.0,              # ventana de inmovilidad
    "min_move_m": 0.12,           # desplazamiento maximo dentro de la ventana
    "ignore_after_start_s": 60.0,  # tras inicio/reanudacion
    "min_repeats": 3,             # episodios separados en el mismo sitio
    "cluster_r_m": 0.5,
    "max_gap_s": 10.0,            # hueco de datos que rompe una ventana
}


def _d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def detect_dwell(samples, resumes=(), params=None):
    """samples: [(t, x, y)] o [(t, x, y, cleaning)] ordenadas por t (segundos). Las muestras con
    cleaning falsy se descartan (parte el trazo). resumes: instantes de reanudacion extra.
    Devuelve los dwell que se repiten, ordenados por t0."""
    P = dict(DWELL_PARAMS, **(params or {}))
    pts = [s for s in samples if len(s) < 4 or s[3]]
    if not pts:
        return []
    starts = [samples[0][0]] + list(resumes)
    # un hueco largo (pausa, recarga) equivale a una reanudacion
    for a, b in zip(samples, samples[1:]):
        if b[0] - a[0] > P["max_gap_s"] or (len(b) >= 4 and b[3] and len(a) >= 4 and not a[3]):
            starts.append(b[0])

    def ignored(t):
        return any(0 <= t - s < P["ignore_after_start_s"] for s in starts)

    n = len(pts)
    eps = []                                   # [t0, t1, [(x,y)...]]
    for i in range(n):
        ti, xi, yi = pts[i][0], pts[i][1], pts[i][2]
        if ignored(ti):
            continue
        j = i
        still = True
        while j + 1 < n and pts[j][0] - ti < P["window_s"]:
            if pts[j + 1][0] - pts[j][0] > P["max_gap_s"]:
                still = False
                break
            j += 1
            if _d((xi, yi), pts[j][1:3]) >= P["min_move_m"]:
                still = False
                break
        if not still or pts[j][0] - ti < P["window_s"]:
            continue
        if eps and ti <= eps[-1][1]:           # ventana solapada: mismo episodio
            eps[-1][1] = pts[j][0]
            eps[-1][2].extend(p[1:3] for p in pts[i:j + 1])
        else:
            eps.append([ti, pts[j][0], [p[1:3] for p in pts[i:j + 1]]])
    cand = []
    for t0, t1, xy in eps:
        cand.append((sum(p[0] for p in xy) / len(xy), sum(p[1] for p in xy) / len(xy), t0, t1))
    # agrupar episodios cercanos (voraz) y quedarse con los grupos con repeticiones
    groups = []
    for e in cand:
        for g in groups:
            if _d((g["x"], g["y"]), e[:2]) <= P["cluster_r_m"]:
                g["m"].append(e)
                g["x"] = sum(m[0] for m in g["m"]) / len(g["m"])
                g["y"] = sum(m[1] for m in g["m"]) / len(g["m"])
                break
        else:
            groups.append({"x": e[0], "y": e[1], "m": [e]})
    out = [tuple(round(v, 4) if k < 2 else v for k, v in enumerate(m))
           for g in groups if len(g["m"]) >= P["min_repeats"] for m in g["m"]]
    return sorted(out, key=lambda e: e[2])
