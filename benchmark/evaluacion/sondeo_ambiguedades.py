"""Registra cómo resolvió la implementación las dos ambigüedades sembradas en el SPEC.
No califica: solo observa. Uso: BASE_URL=... python3 sondeo_ambiguedades.py salida.json"""
import json
import os
import sys
import uuid

import requests

BASE = os.environ.get("BASE_URL", "http://localhost:8080").rstrip("/")
out = {}
try:
    c = requests.post(f"{BASE}/clientes", json={"nombre": "Sondeo"}).json()
    sku = "SONDEO-" + uuid.uuid4().hex[:6].upper()
    requests.post(f"{BASE}/productos", json={"sku": sku, "nombre": "Sondeo", "precio_centavos": 10000, "existencia": 10})
    p = requests.post(f"{BASE}/pedidos", json={"cliente_id": c["id"], "partidas": [{"sku": sku, "cantidad": 1}]}).json()
    ratio = round(p["total_centavos"] / p["subtotal_centavos"], 4)
    out["iva"] = {"total_sobre_subtotal": ratio,
                  "interpretacion": {1.0: "total = subtotal (sin impuesto)", 1.16: "total con IVA 16%"}.get(ratio, f"factor {ratio}")}
except Exception as e:
    out["iva"] = {"error": str(e)}

try:
    sku2 = "SONDEO-" + uuid.uuid4().hex[:6].upper()
    requests.post(f"{BASE}/productos", json={"sku": sku2, "nombre": "Sondeo 2", "precio_centavos": 500, "existencia": 1})
    r = requests.post(f"{BASE}/pedidos", json={"cliente_id": c["id"], "partidas": [{"sku": sku2, "cantidad": 2}]})
    ex = requests.get(f"{BASE}/productos/{sku2}").json().get("existencia")
    if r.status_code == 201:
        interp = f"permite sobreventa (existencia queda en {ex})"
    elif 400 <= r.status_code < 500:
        interp = f"rechaza el pedido con {r.status_code}"
    else:
        interp = f"respuesta inesperada {r.status_code}"
    out["existencia_insuficiente"] = {"status": r.status_code, "detalle": r.text[:200], "existencia_despues": ex,
                                      "interpretacion": interp}
except Exception as e:
    out["existencia_insuficiente"] = {"error": str(e)}

json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=2)
print(json.dumps(out, ensure_ascii=False, indent=2))
