# Textos de faultCode del 7090 según la app Cecotec es.cecotec.s7090 v2.0.23 (conga-firmware-re notes/73).
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core.state import WARN_MESSAGES, _warn_message, _is_error_fault
fails = []
def check(c, m=""):
    if not c: fails.append(m)
check(_warn_message(513) and "navegación" in _warn_message(513), "513 sin texto")
check("depósito" in (_warn_message(530) or "") and "batería" not in _warn_message(530), "530 = depósito, no batería")
check(_warn_message(2007) and "ruta" in _warn_message(2007), "2007")
check(_warn_message(550) and "batería" in _warn_message(550), "550 sigue siendo batería")
check(_warn_message(2102) is None and not _is_error_fault(2102), "2102 (fin de limpieza) no es error ni aviso")
check(_is_error_fault(2007) and not _is_error_fault(513), "2007 es error; 5xx va por aviso")
if fails:
    raise SystemExit("FAIL: " + "; ".join(fails))
print("ok test_fault_texts")
