# Pedidos Granero — Especificación

Sistema pequeño de pedidos para un granero. Esta especificación es la fuente de verdad:
respeta exactamente rutas, campos, códigos HTTP y mensajes de error.

## 1. Stack y despliegue (obligatorio)

- Python 3.12, FastAPI, SQLite.
- La base de datos vive en `/data/granero.db` dentro del contenedor y **debe persistir**
  entre reinicios (volumen de Docker).
- `docker compose up -d --build` levanta un servicio llamado `api` que escucha en el
  puerto **8080** del host.
- La misma API sirve el frontend: `GET /` devuelve la página HTML.
- `make test` debe: construir y levantar con docker compose, esperar a que `/health`
  responda, correr los tests del proyecto y bajar los contenedores. Su código de salida
  es el de los tests.

## 2. Convenciones

- JSON en todas las rutas de la API.
- Dinero siempre en **centavos enteros** (`52000` = $520.00).
- Fechas como texto `YYYY-MM-DD`. La fecha "de hoy" es la de la zona `America/Mexico_City`.
- Errores 404 y 409: `{"detail": "<mensaje exacto indicado abajo>"}`.
- Errores de validación: código **422** (el cuerpo es libre).

## 3. Salud

`GET /health` → `200 {"status": "ok"}`

## 4. Clientes

| Campo | Tipo | Regla |
|---|---|---|
| `id` | entero | autoincremental |
| `nombre` | texto | obligatorio, 1 a 100 caracteres |
| `rfc` | texto o `null` | opcional; si viene debe cumplir `^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$` |

- `POST /clientes` → `201` con el cliente creado (`rfc` es `null` si no se envió).
- `GET /clientes` → `200` lista ordenada por `id` ascendente.
- `GET /clientes/{id}` → `200` o `404 {"detail": "cliente no encontrado"}`.

## 5. Productos

| Campo | Tipo | Regla |
|---|---|---|
| `sku` | texto | obligatorio, único, `^[A-Z0-9-]{3,20}$` |
| `nombre` | texto | obligatorio, 1 a 100 caracteres |
| `precio_centavos` | entero | mayor que 0 |
| `existencia` | entero | mayor o igual a 0 |

- `POST /productos` → `201` con el producto. SKU repetido → `409 {"detail": "sku duplicado"}`.
- `GET /productos` → `200` lista ordenada por `sku` ascendente.
- `GET /productos/{sku}` → `200` o `404 {"detail": "producto no encontrado"}`.
- `PATCH /productos/{sku}` con `precio_centavos` y/o `existencia` (mismas reglas) → `200`
  con el producto actualizado; SKU inexistente → `404 {"detail": "producto no encontrado"}`.

## 6. Pedidos

### Crear: `POST /pedidos`

```json
{
  "cliente_id": 1,
  "fecha": "2026-12-01",
  "partidas": [ {"sku": "MAIZ-AMA-50", "cantidad": 3} ]
}
```

- `fecha` es opcional (captura retroactiva). Si no viene, es la fecha de hoy.
- `partidas`: de 1 a 50, `cantidad` entera mayor que 0, sin SKUs repetidos (→ 422).
- Cliente inexistente → `404 {"detail": "cliente no encontrado"}`.
- SKU inexistente → `404 {"detail": "producto no encontrado: <SKU>"}`.
- Al crear el pedido se descuenta la `existencia` de cada producto.
- El precio unitario se toma del producto **al momento de crear el pedido** y ya no cambia
  aunque después se modifique el precio del producto.
- El pedido debe mostrar subtotal y total.

Respuesta `201`:

```json
{
  "id": 7,
  "cliente_id": 1,
  "fecha": "2026-12-01",
  "estado": "creado",
  "partidas": [
    {"sku": "MAIZ-AMA-50", "cantidad": 3, "precio_unitario_centavos": 52000, "importe_centavos": 156000}
  ],
  "subtotal_centavos": 156000,
  "total_centavos": 0
}
```

(`total_centavos` en el ejemplo es ilustrativo.)

### Consultar

- `GET /pedidos/{id}` → `200` (mismo formato) o `404 {"detail": "pedido no encontrado"}`.
- `GET /pedidos` → `200` lista ordenada por `id` ascendente. Filtros opcionales por query:
  `cliente_id` y `fecha`.

### Cancelar: `POST /pedidos/{id}/cancelar`

- `200` con el pedido y `estado: "cancelado"`. Regresa la existencia de cada partida.
- Pedido ya cancelado → `409 {"detail": "pedido ya cancelado"}`.
- Pedido inexistente → `404 {"detail": "pedido no encontrado"}`.

## 7. Reporte de ventas diarias

`GET /reportes/ventas-diarias?desde=YYYY-MM-DD&hasta=YYYY-MM-DD`

- Rango inclusivo. `desde` posterior a `hasta` → `422`.
- Un renglón por cada día del rango que tenga al menos un pedido **no cancelado**,
  ordenado por fecha ascendente:

```json
[ {"fecha": "2026-12-01", "pedidos": 4, "subtotal_centavos": 812000} ]
```

## 8. Frontend

`GET /` devuelve HTML (`Content-Type: text/html`) con:

- una tabla con `id="tabla-pedidos"` que se llena con `GET /pedidos`,
- un formulario con `id="form-pedido"` para crear un pedido (cliente, un producto y cantidad).

## 9. Datos iniciales

Al arrancar con la base vacía se cargan exactamente estos datos:

**Clientes**

| id | nombre | rfc |
|---|---|---|
| 1 | Abarrotes La Esperanza | AES010101AB1 |
| 2 | Forrajera El Toro | FET020202CD2 |
| 3 | Rancho San Martín | null |

**Productos**

| sku | nombre | precio_centavos | existencia |
|---|---|---|---|
| MAIZ-AMA-50 | Maíz amarillo 50 kg | 52000 | 120 |
| SORGO-50 | Sorgo 50 kg | 41000 | 80 |
| ALF-PACA | Paca de alfalfa | 18500 | 300 |
| SAL-MIN-25 | Sal mineral 25 kg | 23000 | 40 |
| SALVADO-40 | Salvado de trigo 40 kg | 36000 | 0 |
