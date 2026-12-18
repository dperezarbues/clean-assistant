"""Última foto de obstáculo de la IA como entidad `image` de Home Assistant (opcional, OFF por defecto).

Vive aparte de mqtt_bridge.py: solo usa su `_disc` / `_pub`. Se activa con la preferencia
`ai_objects_mqtt` (POST /api/prefs/ai_objects_mqtt); apagada no publica nada ni añade carga.
"""
from __future__ import annotations
import json
import os


def topics(mqtt):
    base = f"conga/{mqtt.node}/ai_last_object"
    return base, base + "/attr"


def discovery(mqtt, lang_name="Last obstacle"):
    img, attr = topics(mqtt)
    uid = mqtt.uid
    mqtt._disc("image", f"{uid}_ai_last_object", {
        "name": f"Conga {lang_name}", "unique_id": f"{uid}_ai_last_object",
        "image_topic": img, "content_type": "image/jpeg",
        "json_attributes_topic": attr, "icon": "mdi:cctv"})


def remove(mqtt):
    mqtt._pub(f"{mqtt.disc}/image/{mqtt.uid}_ai_last_object/config", "")
    for t in topics(mqtt):
        mqtt._pub(t, "")


def publish(mqtt, store, rec):
    """Publica la foto de `rec` (un registro de AiObjectStore con photo=True)."""
    if not rec.get("photo"):
        return False
    try:
        with open(store.photo_path(rec["id"]), "rb") as f:
            jpg = f.read()
    except OSError:
        return False
    discovery(mqtt)
    img, attr = topics(mqtt)
    mqtt._pub(img, jpg)
    mqtt._pub(attr, json.dumps({k: rec.get(k) for k in
                                ("id", "class", "type", "room", "x", "y", "score", "ts")}))
    return True
