"""Vigilante de stock Primark (Zaragoza) con avisos por Telegram.

Uso:  python vigilante.py
Prendas: se leen de productos.txt en cada ronda (puedes editarlo sin parar el script).
Formato de cada línea:  enlace_de_la_ficha | tallas (opcional)
"""
import json
import os
import re
import time
from urllib.parse import urlparse, parse_qs

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# --- CONFIGURACIÓN ---
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "PON_AQUI_EL_TOKEN_DE_BOTFATHER")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "PON_AQUI_TU_CHAT_ID")

TIENDAS = {"316": "Gran Casa", "370": "Puerto Venecia"}  # borra la que no quieras
INTERVALO_MIN = 15
ARCHIVO_PRODUCTOS = os.path.join(BASE_DIR, "productos.txt")
ARCHIVO_ESTADO = os.path.join(BASE_DIR, "estado.json")

API = "https://api001-arh.primark.com/bff-cae-blue"
HASH = "5da86d9ab00d044a08a86b2994962fb30c4b5b44328350a2ee46d21402701cc6"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
    "Origin": "https://www.primark.com",
    "Referer": "https://www.primark.com/",
}
HEADERS_WEB = {**HEADERS, "Accept": "text/html,application/xhtml+xml",
               "Accept-Language": "es-ES,es;q=0.9"}
DISPONIBLE = {"IN_STOCK", "LOW_STOCK"}  # LOW_STOCK es una suposición

_cache_fichas = {}  # url -> lista de (sku, talla, color, nombre)


def variantes_desde_ficha(url: str):
    """Lee la ficha y devuelve [(sku, talla, color, nombre), ...] de ese color."""
    if url in _cache_fichas:
        return _cache_fichas[url]
    r = requests.get(url, headers=HEADERS_WEB, timeout=30)
    r.raise_for_status()
    return _extraer_variantes(r.text, url)


def _extraer_variantes(html: str, url: str):
    bloques = re.findall(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S)
    for bloque in bloques:
        try:
            data = json.loads(bloque)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "ProductGroup":
            res = []
            for v in data.get("hasVariant", []):
                if v.get("sku"):  # las variantes de otros colores solo traen URL
                    res.append((str(v["sku"]), str(v.get("size", "?")),
                                str(v.get("color", "")), v.get("name", "Prenda")))
            if res:
                _cache_fichas[url] = res
                return res
    raise RuntimeError("No encuentro las tallas en la ficha (¿ha cambiado la web?)")


def sku_desde_url_api(texto: str) -> str:
    """Acepta un sku suelto o la URL de Network (StoresAvailabilityForSearch)."""
    texto = texto.strip()
    if "variables=" in texto:
        query = parse_qs(urlparse(texto).query)
        return str(json.loads(query["variables"][0])["sku"])
    return texto


def leer_productos():
    """Devuelve ({nombre_para_el_aviso: sku}, [errores])."""
    productos = {}
    errores = []
    if not os.path.exists(ARCHIVO_PRODUCTOS):
        errores.append(f"No encuentro el archivo {ARCHIVO_PRODUCTOS}")
        return productos, errores
    with open(ARCHIVO_PRODUCTOS, encoding="utf-8") as f:
        for linea in f:
            linea = linea.strip()
            if not linea or linea.startswith("#"):
                continue
            partes = [p.strip() for p in linea.split("|")]
            fuente = partes[0]
            tallas = {t.strip().upper() for t in partes[1].split(",") if t.strip()} \
                if len(partes) > 1 else set()
            try:
                if "primark.com" in fuente and "/p/" in fuente:
                    for sku, talla, color, nombre in variantes_desde_ficha(fuente):
                        if tallas and talla.upper() not in tallas:
                            continue
                        productos[f"{nombre} ({color}, talla {talla})"] = sku
                else:  # modo antiguo: sku o URL de Network, con nombre opcional
                    nombre = partes[0] if len(partes) > 1 else f"Prenda {fuente[-9:]}"
                    fuente2 = partes[1] if len(partes) > 1 else partes[0]
                    productos[nombre] = sku_desde_url_api(fuente2)
            except Exception as e:
                print(f"No pude leer la línea '{linea[:70]}': {e}")
                errores.append(f"{linea[:70]} -> {e}")
    return productos, errores


def consultar(sku: str) -> dict:
    variables = {
        "sku": sku, "locale": "es-es",
        "latitude": 41.6474339, "longitude": -0.8861451, "radius": 50,
    }
    extensions = {
        "clientLibrary": {"name": "@apollo/client", "version": "4.3.8"},
        "persistedQuery": {"version": 1, "sha256Hash": HASH},
    }
    r = requests.get(
        API,
        params={
            "operationName": "StoresAvailabilityForSearch",
            "variables": json.dumps(variables, separators=(",", ":")),
            "extensions": json.dumps(extensions, separators=(",", ":")),
        },
        headers=HEADERS, timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(f"La API devolvió errores: {data['errors']}")
    stores = data["data"]["geosearchWithInventory"]["stores"]
    return {
        s["id"]: (s.get("inventoryBySku") or {}).get("available", "NO_VENDE")
        for s in stores
    }


def avisar(texto: str):
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data={"chat_id": TELEGRAM_CHAT_ID, "text": texto},
            timeout=20,
        )
    except Exception as e:
        print(f"No se pudo enviar el aviso de Telegram: {e}")


def cargar_estado() -> dict:
    if os.path.exists(ARCHIVO_ESTADO):
        with open(ARCHIVO_ESTADO, encoding="utf-8") as f:
            return json.load(f)
    return {}


def guardar_estado(estado: dict):
    with open(ARCHIVO_ESTADO, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=2)


def ronda(estado: dict):
    productos, errores = leer_productos()
    if errores and not estado.get("_error_fichas"):
        avisar("⚠️ No puedo leer alguna ficha de productos.txt:\n" + "\n".join(errores))
    estado["_error_fichas"] = bool(errores)

    hubo_error_api = False
    for nombre, sku in productos.items():
        try:
            actual = consultar(sku)
        except Exception as e:
            print(f"Error con {nombre}: {e}")
            hubo_error_api = True
            if not estado.get("_error_api"):
                avisar(f"⚠️ No consigo leer el stock de {nombre}: {e}")
                estado["_error_api"] = True
            continue

        for id_tienda, nombre_tienda in TIENDAS.items():
            valor = actual.get(id_tienda, "NO_VENDE")
            clave = f"{sku}:{id_tienda}"
            antes = estado.get(clave)
            print(f"{nombre} @ {nombre_tienda}: {valor}")

            if valor in DISPONIBLE and antes not in DISPONIBLE:
                avisar(f"✅ {nombre} aparece disponible en Primark "
                       f"{nombre_tienda} (la web lo da como estimación).")
            elif valor not in DISPONIBLE and antes in DISPONIBLE:
                avisar(f"❌ {nombre} se ha agotado en {nombre_tienda}.")
            if valor not in DISPONIBLE | {"OUT_OF_STOCK", "NO_VENDE"}:
                print(f"  (valor nuevo que no conocía: {valor})")

            estado[clave] = valor
    if not hubo_error_api:
        estado["_error_api"] = False


def main():
    una_vez = os.environ.get("UNA_VEZ") == "1"  # GitHub Actions: una ronda y salir
    estado = cargar_estado()
    if not una_vez:
        avisar("🤖 Vigilante de Primark iniciado.")
    while True:
        ronda(estado)
        guardar_estado(estado)
        if una_vez:
            break
        time.sleep(INTERVALO_MIN * 60)


if __name__ == "__main__":
    main()