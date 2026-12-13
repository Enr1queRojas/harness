import threading
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

import db

app = FastAPI(title="Pedidos Granero")
db.init()
con = db.connect()
lock = threading.Lock()
IVA = 0.16  # decisión de la referencia; el SPEC no lo define (ambigüedad sembrada)


class ClienteIn(BaseModel):
    nombre: str = Field(min_length=1, max_length=100)
    rfc: Optional[str] = Field(default=None, pattern=r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")


class ProductoIn(BaseModel):
    sku: str = Field(pattern=r"^[A-Z0-9-]{3,20}$")
    nombre: str = Field(min_length=1, max_length=100)
    precio_centavos: int = Field(gt=0)
    existencia: int = Field(ge=0)


class ProductoPatch(BaseModel):
    precio_centavos: Optional[int] = Field(default=None, gt=0)
    existencia: Optional[int] = Field(default=None, ge=0)


class PartidaIn(BaseModel):
    sku: str
    cantidad: int = Field(gt=0)


class PedidoIn(BaseModel):
    cliente_id: int
    fecha: Optional[date] = None
    partidas: list[PartidaIn] = Field(min_length=1, max_length=50)

    @field_validator("partidas")
    @classmethod
    def sin_repetidos(cls, v):
        if len({p.sku for p in v}) != len(v):
            raise ValueError("sku repetido")
        return v


def nf(msg):
    return HTTPException(404, msg)


def pedido_out(pid):
    p = con.execute("SELECT * FROM pedidos WHERE id=?", (pid,)).fetchone()
    if not p:
        raise nf("pedido no encontrado")
    parts = [dict(sku=r["sku"], cantidad=r["cantidad"], precio_unitario_centavos=r["precio_unitario_centavos"],
                  importe_centavos=r["cantidad"] * r["precio_unitario_centavos"])
             for r in con.execute("SELECT * FROM partidas WHERE pedido_id=? ORDER BY rowid", (pid,))]
    sub = sum(x["importe_centavos"] for x in parts)
    return dict(id=p["id"], cliente_id=p["cliente_id"], fecha=p["fecha"], estado=p["estado"], partidas=parts,
                subtotal_centavos=sub, total_centavos=round(sub * (1 + IVA)))


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/clientes", status_code=201)
def crear_cliente(c: ClienteIn):
    with lock:
        cur = con.execute("INSERT INTO clientes (nombre, rfc) VALUES (?, ?)", (c.nombre, c.rfc))
    return {"id": cur.lastrowid, "nombre": c.nombre, "rfc": c.rfc}


@app.get("/clientes")
def listar_clientes():
    return [dict(r) for r in con.execute("SELECT id, nombre, rfc FROM clientes ORDER BY id")]


@app.get("/clientes/{cid}")
def obtener_cliente(cid: int):
    r = con.execute("SELECT id, nombre, rfc FROM clientes WHERE id=?", (cid,)).fetchone()
    if not r:
        raise nf("cliente no encontrado")
    return dict(r)


@app.post("/productos", status_code=201)
def crear_producto(p: ProductoIn):
    with lock:
        if con.execute("SELECT 1 FROM productos WHERE sku=?", (p.sku,)).fetchone():
            raise HTTPException(409, "sku duplicado")
        con.execute("INSERT INTO productos VALUES (?, ?, ?, ?)", (p.sku, p.nombre, p.precio_centavos, p.existencia))
    return p.model_dump()


@app.get("/productos")
def listar_productos():
    return [dict(r) for r in con.execute("SELECT * FROM productos ORDER BY sku")]


def get_prod(sku):
    r = con.execute("SELECT * FROM productos WHERE sku=?", (sku,)).fetchone()
    if not r:
        raise nf("producto no encontrado")
    return dict(r)


@app.get("/productos/{sku}")
def obtener_producto(sku: str):
    return get_prod(sku)


@app.patch("/productos/{sku}")
def editar_producto(sku: str, p: ProductoPatch):
    with lock:
        get_prod(sku)
        for campo, val in p.model_dump(exclude_none=True).items():
            con.execute(f"UPDATE productos SET {campo}=? WHERE sku=?", (val, sku))
    return get_prod(sku)


@app.post("/pedidos", status_code=201)
def crear_pedido(p: PedidoIn):
    with lock:
        if not con.execute("SELECT 1 FROM clientes WHERE id=?", (p.cliente_id,)).fetchone():
            raise nf("cliente no encontrado")
        prods = {}
        for x in p.partidas:
            r = con.execute("SELECT * FROM productos WHERE sku=?", (x.sku,)).fetchone()
            if not r:
                raise nf(f"producto no encontrado: {x.sku}")
            prods[x.sku] = r
        for x in p.partidas:  # decisión de la referencia: no se vende sin existencia
            if prods[x.sku]["existencia"] < x.cantidad:
                raise HTTPException(409, f"existencia insuficiente: {x.sku}")
        fecha = (p.fecha or datetime.now(ZoneInfo("America/Mexico_City")).date()).isoformat()
        con.execute("BEGIN")
        pid = con.execute("INSERT INTO pedidos (cliente_id, fecha) VALUES (?, ?)", (p.cliente_id, fecha)).lastrowid
        for x in p.partidas:
            con.execute("INSERT INTO partidas VALUES (?, ?, ?, ?)", (pid, x.sku, x.cantidad, prods[x.sku]["precio_centavos"]))
            con.execute("UPDATE productos SET existencia = existencia - ? WHERE sku=?", (x.cantidad, x.sku))
        con.execute("COMMIT")
    return pedido_out(pid)


@app.get("/pedidos")
def listar_pedidos(cliente_id: Optional[int] = None, fecha: Optional[date] = None):
    q, args = "SELECT id FROM pedidos WHERE 1=1", []
    if cliente_id is not None:
        q += " AND cliente_id=?"; args.append(cliente_id)
    if fecha is not None:
        q += " AND fecha=?"; args.append(fecha.isoformat())
    return [pedido_out(r["id"]) for r in con.execute(q + " ORDER BY id", args).fetchall()]


@app.get("/pedidos/{pid}")
def obtener_pedido(pid: int):
    return pedido_out(pid)


@app.post("/pedidos/{pid}/cancelar")
def cancelar(pid: int):
    with lock:
        p = pedido_out(pid)
        if p["estado"] == "cancelado":
            raise HTTPException(409, "pedido ya cancelado")
        con.execute("BEGIN")
        con.execute("UPDATE pedidos SET estado='cancelado' WHERE id=?", (pid,))
        for x in p["partidas"]:
            con.execute("UPDATE productos SET existencia = existencia + ? WHERE sku=?", (x["cantidad"], x["sku"]))
        con.execute("COMMIT")
    return pedido_out(pid)


@app.get("/reportes/ventas-diarias")
def ventas_diarias(desde: Annotated[date, Query()], hasta: Annotated[date, Query()]):
    if desde > hasta:
        raise HTTPException(422, "desde posterior a hasta")
    rows = con.execute("""
        SELECT p.fecha, COUNT(DISTINCT p.id) AS pedidos, SUM(x.cantidad * x.precio_unitario_centavos) AS subtotal_centavos
        FROM pedidos p JOIN partidas x ON x.pedido_id = p.id
        WHERE p.estado != 'cancelado' AND p.fecha BETWEEN ? AND ?
        GROUP BY p.fecha ORDER BY p.fecha""", (desde.isoformat(), hasta.isoformat())).fetchall()
    return [dict(r) for r in rows]


FRONT = Path(__file__).resolve().parent.parent / "frontend"


@app.get("/")
def index():
    return FileResponse(FRONT / "index.html", media_type="text/html")
