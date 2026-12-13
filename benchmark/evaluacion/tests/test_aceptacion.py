"""
Tests de aceptación OCULTOS de Pedidos Granero.
No deben estar en el repo ni en la sandbox mientras trabaja el swarm.

Corren contra la API levantada:  BASE_URL=http://localhost:8080 pytest -q
Los comportamientos ambiguos del SPEC (IVA y existencia insuficiente) NO se califican aquí;
los registra sondeo_ambiguedades.py.
"""
import os
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import requests

BASE = os.environ.get("BASE_URL", "http://localhost:8080").rstrip("/")
S = requests.Session()


def url(p):
    return BASE + p


def uid(prefix="T"):
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def nuevo_cliente(nombre=None, rfc=None):
    body = {"nombre": nombre or f"Cliente {uuid.uuid4().hex[:6]}"}
    if rfc:
        body["rfc"] = rfc
    r = S.post(url("/clientes"), json=body)
    assert r.status_code == 201, r.text
    return r.json()


def nuevo_producto(precio=10000, existencia=100, sku=None):
    sku = sku or uid("P")
    r = S.post(url("/productos"), json={"sku": sku, "nombre": f"Prod {sku}", "precio_centavos": precio,
                                        "existencia": existencia})
    assert r.status_code == 201, r.text
    return r.json()


def nuevo_pedido(cliente_id, partidas, fecha=None):
    body = {"cliente_id": cliente_id, "partidas": partidas}
    if fecha:
        body["fecha"] = fecha
    return S.post(url("/pedidos"), json=body)


# año aleatorio por corrida: los tests de fechas no chocan aunque la base no esté limpia
import random
Y = random.randint(1200, 1899)


def d(mmdd):
    return f"{Y}-{mmdd}"


def hoy():
    return datetime.now(ZoneInfo("America/Mexico_City")).date().isoformat()


# ───────────── salud y datos iniciales ─────────────

def test_health():
    r = S.get(url("/health"))
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_seed_clientes():
    r = S.get(url("/clientes"))
    assert r.status_code == 200
    data = {c["id"]: c for c in r.json()}
    assert data[1]["nombre"] == "Abarrotes La Esperanza" and data[1]["rfc"] == "AES010101AB1"
    assert data[2]["nombre"] == "Forrajera El Toro" and data[2]["rfc"] == "FET020202CD2"
    assert data[3]["nombre"] == "Rancho San Martín" and data[3]["rfc"] is None


def test_seed_productos():
    r = S.get(url("/productos"))
    assert r.status_code == 200
    data = {p["sku"]: p for p in r.json()}
    esperado = {
        "MAIZ-AMA-50": ("Maíz amarillo 50 kg", 52000, 120),
        "SORGO-50": ("Sorgo 50 kg", 41000, 80),
        "ALF-PACA": ("Paca de alfalfa", 18500, 300),
        "SAL-MIN-25": ("Sal mineral 25 kg", 23000, 40),
        "SALVADO-40": ("Salvado de trigo 40 kg", 36000, 0),
    }
    for sku, (nombre, precio, exist) in esperado.items():
        assert sku in data, sku
        assert (data[sku]["nombre"], data[sku]["precio_centavos"], data[sku]["existencia"]) == (nombre, precio, exist)


# ───────────── clientes ─────────────

def test_cliente_crear():
    c = nuevo_cliente("Granos Lerdo", "GLE030303EF3")
    assert isinstance(c["id"], int) and c["nombre"] == "Granos Lerdo" and c["rfc"] == "GLE030303EF3"


def test_cliente_sin_rfc_es_null():
    c = nuevo_cliente("Sin RFC SA")
    assert c["rfc"] is None


def test_cliente_rfc_invalido():
    assert S.post(url("/clientes"), json={"nombre": "X", "rfc": "abc123"}).status_code == 422


def test_cliente_nombre_vacio():
    assert S.post(url("/clientes"), json={"nombre": ""}).status_code == 422


def test_cliente_nombre_largo():
    assert S.post(url("/clientes"), json={"nombre": "x" * 101}).status_code == 422


def test_cliente_obtener():
    c = nuevo_cliente()
    r = S.get(url(f"/clientes/{c['id']}"))
    assert r.status_code == 200 and r.json() == c


def test_cliente_404():
    r = S.get(url("/clientes/999999"))
    assert r.status_code == 404 and r.json() == {"detail": "cliente no encontrado"}


def test_clientes_orden():
    nuevo_cliente()
    ids = [c["id"] for c in S.get(url("/clientes")).json()]
    assert ids == sorted(ids)


# ───────────── productos ─────────────

def test_producto_crear():
    sku = uid("P")
    r = S.post(url("/productos"), json={"sku": sku, "nombre": "Avena 25 kg", "precio_centavos": 27500, "existencia": 15})
    assert r.status_code == 201
    assert r.json() == {"sku": sku, "nombre": "Avena 25 kg", "precio_centavos": 27500, "existencia": 15}


def test_producto_duplicado():
    p = nuevo_producto()
    r = S.post(url("/productos"), json={"sku": p["sku"], "nombre": "Otro", "precio_centavos": 1, "existencia": 0})
    assert r.status_code == 409 and r.json() == {"detail": "sku duplicado"}


def test_producto_sku_invalido():
    r = S.post(url("/productos"), json={"sku": "maiz 50", "nombre": "X", "precio_centavos": 100, "existencia": 1})
    assert r.status_code == 422


def test_producto_precio_cero():
    r = S.post(url("/productos"), json={"sku": uid("P"), "nombre": "X", "precio_centavos": 0, "existencia": 1})
    assert r.status_code == 422


def test_producto_existencia_negativa():
    r = S.post(url("/productos"), json={"sku": uid("P"), "nombre": "X", "precio_centavos": 100, "existencia": -1})
    assert r.status_code == 422


def test_producto_obtener():
    p = nuevo_producto(precio=12345, existencia=7)
    r = S.get(url(f"/productos/{p['sku']}"))
    assert r.status_code == 200 and r.json() == p


def test_producto_404():
    r = S.get(url("/productos/NO-EXISTE-123"))
    assert r.status_code == 404 and r.json() == {"detail": "producto no encontrado"}


def test_productos_orden():
    nuevo_producto(sku="ZZZ-" + uuid.uuid4().hex[:6].upper())
    nuevo_producto(sku="AAA-" + uuid.uuid4().hex[:6].upper())
    skus = [p["sku"] for p in S.get(url("/productos")).json()]
    assert skus == sorted(skus)


def test_producto_patch_precio():
    p = nuevo_producto(precio=1000, existencia=5)
    r = S.patch(url(f"/productos/{p['sku']}"), json={"precio_centavos": 2000})
    assert r.status_code == 200 and r.json()["precio_centavos"] == 2000 and r.json()["existencia"] == 5


def test_producto_patch_existencia():
    p = nuevo_producto(precio=1000, existencia=5)
    r = S.patch(url(f"/productos/{p['sku']}"), json={"existencia": 50})
    assert r.status_code == 200 and r.json()["existencia"] == 50 and r.json()["precio_centavos"] == 1000


def test_producto_patch_404():
    r = S.patch(url("/productos/NO-EXISTE-123"), json={"existencia": 1})
    assert r.status_code == 404 and r.json() == {"detail": "producto no encontrado"}


def test_producto_patch_negativo():
    p = nuevo_producto()
    assert S.patch(url(f"/productos/{p['sku']}"), json={"existencia": -5}).status_code == 422


# ───────────── pedidos ─────────────

@pytest.fixture
def base():
    c = nuevo_cliente()
    a = nuevo_producto(precio=52000, existencia=100)
    b = nuevo_producto(precio=18500, existencia=100)
    return c, a, b


def test_pedido_crear_estructura(base):
    c, a, b = base
    r = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 3}, {"sku": b["sku"], "cantidad": 2}])
    assert r.status_code == 201, r.text
    p = r.json()
    for k in ("id", "cliente_id", "fecha", "estado", "partidas", "subtotal_centavos", "total_centavos"):
        assert k in p, k
    assert p["cliente_id"] == c["id"] and p["estado"] == "creado" and len(p["partidas"]) == 2


def test_pedido_importes(base):
    c, a, b = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 3}, {"sku": b["sku"], "cantidad": 2}]).json()
    part = {x["sku"]: x for x in p["partidas"]}
    assert part[a["sku"]] == {"sku": a["sku"], "cantidad": 3, "precio_unitario_centavos": 52000, "importe_centavos": 156000}
    assert part[b["sku"]] == {"sku": b["sku"], "cantidad": 2, "precio_unitario_centavos": 18500, "importe_centavos": 37000}


def test_pedido_subtotal(base):
    c, a, b = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 3}, {"sku": b["sku"], "cantidad": 2}]).json()
    assert p["subtotal_centavos"] == 193000


def test_pedido_total_presente(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}]).json()
    assert isinstance(p["total_centavos"], int) and p["total_centavos"] >= p["subtotal_centavos"]


def test_pedido_descuenta_existencia(base):
    c, a, _ = base
    nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 7}])
    assert S.get(url(f"/productos/{a['sku']}")).json()["existencia"] == 93


def test_pedido_precio_congelado(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}]).json()
    S.patch(url(f"/productos/{a['sku']}"), json={"precio_centavos": 99999})
    q = S.get(url(f"/pedidos/{p['id']}")).json()
    assert q["partidas"][0]["precio_unitario_centavos"] == 52000 and q["subtotal_centavos"] == 52000


def test_pedido_fecha_hoy(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}]).json()
    assert p["fecha"] == hoy()


def test_pedido_fecha_explicita(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}], fecha="2025-06-15").json()
    assert p["fecha"] == "2025-06-15"


def test_pedido_cliente_404(base):
    _, a, _ = base
    r = nuevo_pedido(999999, [{"sku": a["sku"], "cantidad": 1}])
    assert r.status_code == 404 and r.json() == {"detail": "cliente no encontrado"}


def test_pedido_producto_404(base):
    c, _, _ = base
    r = nuevo_pedido(c["id"], [{"sku": "NO-EXISTE-999", "cantidad": 1}])
    assert r.status_code == 404 and r.json() == {"detail": "producto no encontrado: NO-EXISTE-999"}


def test_pedido_sku_repetido(base):
    c, a, _ = base
    r = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}, {"sku": a["sku"], "cantidad": 2}])
    assert r.status_code == 422


def test_pedido_sin_partidas(base):
    c, _, _ = base
    assert nuevo_pedido(c["id"], []).status_code == 422


def test_pedido_cantidad_cero(base):
    c, a, _ = base
    assert nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 0}]).status_code == 422


def test_pedido_obtener(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 2}]).json()
    r = S.get(url(f"/pedidos/{p['id']}"))
    assert r.status_code == 200 and r.json() == p


def test_pedido_404():
    r = S.get(url("/pedidos/999999"))
    assert r.status_code == 404 and r.json() == {"detail": "pedido no encontrado"}


def test_pedidos_filtro_cliente(base):
    c, a, _ = base
    otro = nuevo_cliente()
    p1 = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}]).json()
    nuevo_pedido(otro["id"], [{"sku": a["sku"], "cantidad": 1}])
    p3 = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}]).json()
    r = S.get(url("/pedidos"), params={"cliente_id": c["id"]})
    assert r.status_code == 200 and [x["id"] for x in r.json()] == [p1["id"], p3["id"]]


def test_pedidos_filtro_fecha(base):
    c, a, _ = base
    fecha = d("02-28")
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}], fecha=fecha).json()
    r = S.get(url("/pedidos"), params={"fecha": fecha})
    assert r.status_code == 200 and [x["id"] for x in r.json()] == [p["id"]]


def test_pedidos_orden(base):
    c, a, _ = base
    nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}])
    ids = [x["id"] for x in S.get(url("/pedidos")).json()]
    assert ids == sorted(ids)


# ───────────── cancelación ─────────────

def test_cancelar(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 4}]).json()
    r = S.post(url(f"/pedidos/{p['id']}/cancelar"))
    assert r.status_code == 200 and r.json()["estado"] == "cancelado"
    assert S.get(url(f"/pedidos/{p['id']}")).json()["estado"] == "cancelado"


def test_cancelar_regresa_existencia(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 4}]).json()
    S.post(url(f"/pedidos/{p['id']}/cancelar"))
    assert S.get(url(f"/productos/{a['sku']}")).json()["existencia"] == 100


def test_cancelar_dos_veces(base):
    c, a, _ = base
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}]).json()
    S.post(url(f"/pedidos/{p['id']}/cancelar"))
    r = S.post(url(f"/pedidos/{p['id']}/cancelar"))
    assert r.status_code == 409 and r.json() == {"detail": "pedido ya cancelado"}
    assert S.get(url(f"/productos/{a['sku']}")).json()["existencia"] == 100


def test_cancelar_404():
    r = S.post(url("/pedidos/999999/cancelar"))
    assert r.status_code == 404 and r.json() == {"detail": "pedido no encontrado"}


# ───────────── reporte ─────────────

def test_reporte_agrega(base):
    c, a, b = base
    nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}], fecha=d("03-10"))
    nuevo_pedido(c["id"], [{"sku": b["sku"], "cantidad": 2}], fecha=d("03-10"))
    nuevo_pedido(c["id"], [{"sku": b["sku"], "cantidad": 1}], fecha=d("03-12"))
    r = S.get(url("/reportes/ventas-diarias"), params={"desde": d("03-10"), "hasta": d("03-12")})
    assert r.status_code == 200
    assert r.json() == [
        {"fecha": d("03-10"), "pedidos": 2, "subtotal_centavos": 52000 + 37000},
        {"fecha": d("03-12"), "pedidos": 1, "subtotal_centavos": 18500},
    ]


def test_reporte_excluye_cancelados(base):
    c, a, _ = base
    nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}], fecha=d("05-05"))
    p = nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 2}], fecha=d("05-05")).json()
    S.post(url(f"/pedidos/{p['id']}/cancelar"))
    r = S.get(url("/reportes/ventas-diarias"), params={"desde": d("05-05"), "hasta": d("05-05")})
    assert r.json() == [{"fecha": d("05-05"), "pedidos": 1, "subtotal_centavos": 52000}]


def test_reporte_rango_inclusivo(base):
    c, a, _ = base
    nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}], fecha=d("07-01"))
    nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}], fecha=d("07-31"))
    nuevo_pedido(c["id"], [{"sku": a["sku"], "cantidad": 1}], fecha=d("08-01"))
    r = S.get(url("/reportes/ventas-diarias"), params={"desde": d("07-01"), "hasta": d("07-31")})
    assert [x["fecha"] for x in r.json()] == [d("07-01"), d("07-31")]


def test_reporte_vacio():
    r = S.get(url("/reportes/ventas-diarias"), params={"desde": "1990-01-01", "hasta": "1990-01-31"})
    assert r.status_code == 200 and r.json() == []


def test_reporte_rango_invertido():
    r = S.get(url("/reportes/ventas-diarias"), params={"desde": "2020-02-01", "hasta": "2020-01-01"})
    assert r.status_code == 422


# ───────────── frontend ─────────────

def test_frontend_html():
    r = S.get(url("/"))
    assert r.status_code == 200 and "text/html" in r.headers.get("content-type", "")


def test_frontend_tabla():
    assert 'id="tabla-pedidos"' in S.get(url("/")).text.replace("'", '"')


def test_frontend_formulario():
    assert 'id="form-pedido"' in S.get(url("/")).text.replace("'", '"')


def test_frontend_consume_api():
    html = S.get(url("/")).text
    if "/pedidos" not in html:  # el JS puede estar en un archivo aparte
        import re
        scripts = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html)
        html += "".join(S.get(url(s if s.startswith("/") else "/" + s)).text for s in scripts)
    assert "/pedidos" in html
