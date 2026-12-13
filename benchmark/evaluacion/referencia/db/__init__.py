import os, sqlite3

DB_PATH = os.environ.get("DB_PATH", "/data/granero.db")
SCHEMA = """
CREATE TABLE IF NOT EXISTS clientes (id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL, rfc TEXT);
CREATE TABLE IF NOT EXISTS productos (sku TEXT PRIMARY KEY, nombre TEXT NOT NULL,
  precio_centavos INTEGER NOT NULL, existencia INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pedidos (id INTEGER PRIMARY KEY AUTOINCREMENT, cliente_id INTEGER NOT NULL,
  fecha TEXT NOT NULL, estado TEXT NOT NULL DEFAULT 'creado');
CREATE TABLE IF NOT EXISTS partidas (pedido_id INTEGER NOT NULL, sku TEXT NOT NULL, cantidad INTEGER NOT NULL,
  precio_unitario_centavos INTEGER NOT NULL, PRIMARY KEY (pedido_id, sku));
"""
CLIENTES = [("Abarrotes La Esperanza", "AES010101AB1"), ("Forrajera El Toro", "FET020202CD2"), ("Rancho San Martín", None)]
PRODUCTOS = [("MAIZ-AMA-50", "Maíz amarillo 50 kg", 52000, 120), ("SORGO-50", "Sorgo 50 kg", 41000, 80),
             ("ALF-PACA", "Paca de alfalfa", 18500, 300), ("SAL-MIN-25", "Sal mineral 25 kg", 23000, 40),
             ("SALVADO-40", "Salvado de trigo 40 kg", 36000, 0)]


def connect():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def init():
    con = connect()
    con.executescript(SCHEMA)
    if con.execute("SELECT COUNT(*) FROM clientes").fetchone()[0] == 0:
        con.executemany("INSERT INTO clientes (nombre, rfc) VALUES (?, ?)", CLIENTES)
    if con.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 0:
        con.executemany("INSERT INTO productos VALUES (?, ?, ?, ?)", PRODUCTOS)
    con.close()
