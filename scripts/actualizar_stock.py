#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Actualiza el Excel de stock a partir de una operación de retiro / devolución.

Entrada: variable de entorno DATOS con el JSON que envía la aplicación web.
Salida:  listado_materiales_ENERSA.xlsx modificado.

Columnas de la hoja "Historial":
    A Fecha | B Usuario | C Operacion | D Material | E Cantidad | F Uso
    G Legajo | H Dispositivo | I Huella | J Especificacion

Columnas de la hoja "Dispositivos" (se crea automáticamente):
    A ID | B Huella | C Detalle | D Ultimo usuario | E Ultimo legajo | F Ultima vez | G Operaciones

Las columnas nuevas (G, H, I, J) se agregan al final para no romper
compatibilidad con registros ni lecturas anteriores.

Hoja "Empleados" (PIN autogestionado por el empleado):
    A Legajo | B Apellido y nombre | C PIN (formato "SAL$HASH_SHA256") | D Activo
    E PIN actualizado | F Notas

Ingreso de mercadería (accion/operacion = "ingreso", SOLO administradores):
    Suma cantidades a los materiales existentes y da de alta los materiales
    nuevos al final de la hoja "Materiales". Deja constancia en "Historial"
    con la Operacion "INGRESO" y el remito/proveedor en la columna "Uso".

Acciones de PIN (llegan con "accion" en el payload):
    pin_establecer  → el propio empleado define su PIN en el primer ingreso
    pin_resetear    → solo lo pueden pedir los administradores de ADMIN_PINES,
                      y VERA (10246) nunca puede restablecer el PIN de MAIER ni MATEO

Hoja "Pines" (auditoría de altas y restablecimientos):
    A Fecha | B Accion | C Legajo | D Empleado | E Admin | F Dispositivo | G Huella | H Hash (8)

IDENTIFICACIÓN DEL MATERIAL — nombre + especificación
    En la planilla hay nombres repetidos que son piezas DISTINTAS:
        "Bocallave hexagonal larga" → 24mm, 22mm, 19mm, 17mm, 13mm, 9/16", 1/2"
        "Llave combinada"           → 13mm, 14mm, 17mm, 19mm, 24mm, 22mm
    Antes se buscaba sólo por nombre y se tomaba la PRIMERA fila. Ahora el
    movimiento trae la especificación y se usa para desambiguar.
"""

import json
import os
import re
import sys
import unicodedata
from copy import copy
from datetime import datetime

from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ARCHIVO = "listado_materiales_ENERSA.xlsx"

ENCABEZADO_HISTORIAL = [
    "Fecha", "Usuario", "Operacion", "Material", "Cantidad", "Uso",
    "Legajo", "Dispositivo", "Huella", "Especificacion",
]
# Columna (1 = A) donde va la especificación dentro del Historial.
COL_HIST_ESPEC = 10
ENCABEZADO_EMPLEADOS = [
    "LEGAJO", "APELLIDO Y NOMBRE", "PIN", "ACTIVO", "PIN ACTUALIZADO", "NOTAS",
]
ENCABEZADO_PINES = [
    "Fecha", "Accion", "Legajo", "Empleado", "Administrador",
    "Dispositivo", "Huella", "Hash (primeros 8)",
]
# Permisos para restablecer el PIN de otro empleado.
#   "todos"  → puede restablecer cualquier PIN, incluidos otros administradores.
#   "excepto"→ puede restablecer, salvo los legajos listados en "protegidos".
# VERA (10246) no puede tocar el PIN de MAIER (12684) ni de MATEO (16088):
# solo MAIER y MATEO pueden restablecer todos los PINs.
ADMIN_PINES = {
    "12684": {"nombre": "MAIER, FERNANDO", "alcance": "todos", "protegidos": ()},
    "16088": {"nombre": "MATEO, LUCAS JUAN MARCOS", "alcance": "todos", "protegidos": ()},
    "10246": {"nombre": "VERA, LEANDRO FEDERICO", "alcance": "excepto", "protegidos": ("12684", "16088")},
}
ADMIN_LEGAJOS = tuple(ADMIN_PINES.keys())


def puede_resetear(admin, legajo):
    """Misma regla que aplica la web, pero acá no se puede saltear."""
    info = ADMIN_PINES.get(admin)
    if not info:
        return False
    if info["alcance"] == "todos":
        return True
    return legajo not in info["protegidos"]


ENCABEZADO_DISPOSITIVOS = [
    "ID Dispositivo", "Huella", "Detalle", "Ultimo usuario", "Ultimo legajo",
    "Ultima operacion", "Operaciones",
]


def log(msg):
    print(msg, flush=True)


def fatal(msg):
    log("ERROR FATAL: " + msg)
    sys.exit(1)


def valor(datos, clave, default=""):
    """Lectura tolerante: los payloads viejos no traen legajo ni dispositivo."""
    v = datos.get(clave, default)
    return default if v is None else v


# GitHub limita el client_payload del repository_dispatch a 10 propiedades,
# por eso los datos del equipo pueden venir planos (dispositivo_id) o anidados
# en un objeto "dispositivo" ({id, huella, resumen, ua, zona, timestamp}).
CAMPOS_DISPOSITIVO = {
    "id": ("dispositivo_id", "id"),
    "huella": ("dispositivo_huella", "huella"),
    "resumen": ("dispositivo_resumen", "resumen"),
    "ua": ("dispositivo_ua", "ua"),
    "zona": ("zona_horaria", "zona"),
    "timestamp": ("timestamp_cliente", "timestamp"),
}


def dato_dispositivo(datos, campo, default=""):
    plano, anidado = CAMPOS_DISPOSITIVO[campo]
    v = datos.get(plano)
    if v not in (None, ""):
        return v
    disp = datos.get("dispositivo")
    if isinstance(disp, dict):
        v = disp.get(anidado)
        if v not in (None, ""):
            return v
    return default


def cargar_datos():
    raw = os.environ.get("DATOS", "").strip()
    if not raw:
        fatal("No se recibieron datos (variable DATOS vacía).")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        fatal(f"JSON inválido: {e}")


def validar_legajo(wb, datos):
    """Si existe la hoja 'Empleados', el legajo debe existir y estar activo.
    De esta forma la validación no depende solo del navegador."""
    if "Empleados" not in wb.sheetnames:
        log("Aviso: no existe la hoja 'Empleados'; no se valida el legajo en el servidor.")
        return

    legajo = str(valor(datos, "legajo", "")).strip()
    if not legajo:
        # Operación registrada antes de la migración: se acepta, queda sin legajo.
        log("Aviso: la operación no informa legajo (cliente antiguo). Se registra igual.")
        return

    ws = wb["Empleados"]
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row and row[0] is not None and str(row[0]).strip() == legajo:
            activo = str(row[3]).strip().upper() if len(row) > 3 and row[3] is not None else "SI"
            if activo in ("NO", "FALSE", "0", "INACTIVO"):
                fatal(f"El legajo {legajo} está inactivo en la hoja Empleados.")
            return
    fatal(f"El legajo {legajo} no existe en la hoja Empleados.")


# ==========================================================
# IDENTIFICACIÓN DEL MATERIAL: NOMBRE + ESPECIFICACIÓN
# ----------------------------------------------------------
# En la planilla hay nombres repetidos que son piezas DISTINTAS:
#   "Bocallave hexagonal larga"  → 24mm, 22mm, 19mm, 17mm, 13mm, 9/16", 1/2"
#   "Llave combinada"            → 13mm, 14mm, 17mm, 19mm, 24mm, 22mm
# Antes se buscaba sólo por nombre y se tomaba la PRIMERA fila: retirar la de
# 24mm descontaba la de 13mm (y pedir 2 unidades se rechazaba porque la de
# 13mm tenía 1). Ahora la especificación viaja con el movimiento y se usa para
# desambiguar.
# ==========================================================

def _norm(texto):
    """Clave tolerante: sin acentos, sin mayúsculas, sin espacios de más."""
    s = unicodedata.normalize("NFKD", str(texto or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def filas_del_material(ws, nombre, especificacion=""):
    """Filas de la hoja Materiales que corresponden al material pedido.

    - Si viene especificación: coincidencia por nombre + especificación.
    - Si NO viene: coincidencia por nombre; si hay más de una fila con ese
      nombre se devuelven todas para que el que llama detecte la ambigüedad.
    """
    nombre_n = _norm(nombre)
    espec_n = _norm(especificacion)
    por_nombre = []
    for row in ws.iter_rows(min_row=3):
        nombre_excel = _norm(row[0].value)
        if nombre_excel != nombre_n:
            continue
        por_nombre.append(row)
        if espec_n and _norm(row[1].value) == espec_n:
            return [row], False
    if espec_n:
        # Se pidió una medida concreta y no existe con ese nombre.
        return [], True
    return por_nombre, False


def resolver_material(ws, item, contexto=""):
    """Devuelve la fila exacta del Excel para un ítem del movimiento.

    Corta con error claro si:
      - el material no existe,
      - el nombre está repetido y el ítem no trae especificación,
      - la especificación no coincide con ninguna fila.
    """
    nombre = str(item.get("material", "")).strip()
    espec = str(item.get("especificacion", "") or "").strip()
    filas, espec_no_encontrada = filas_del_material(ws, nombre, espec)

    if espec_no_encontrada:
        medidas = [str(r[1].value or "").strip() for r in
                   filas_del_material(ws, nombre, "")[0] if r]
        fatal(f"{contexto}El material \"{nombre}\" no tiene la medida \"{espec}\" en la planilla. "
              f"Medidas disponibles: {', '.join(m for m in medidas if m) or '(sin especificación)'}.")

    if not filas:
        fatal(f"{contexto}Material no encontrado en el Excel: {nombre}")

    if len(filas) > 1:
        medidas = [str(r[1].value or "(sin medida)").strip() for r in filas]
        fatal(f"{contexto}El material \"{nombre}\" tiene {len(filas)} medidas distintas en la planilla "
              f"({', '.join(medidas)}). El movimiento no informó la especificación, "
              f"así que no se puede saber cuál descontar. No se modificó nada.")

    return filas[0]


def validar_stock(ws, datos):
    """Verifica el stock ANTES de escribir. Cada ítem se resuelve por
    nombre + especificación, y dos líneas del mismo material se suman."""
    if datos.get("operacion") != "retiro":
        return

    solicitado = {}   # fila del Excel -> cantidad total pedida
    etiquetas = {}    # fila -> texto para el mensaje de error
    for item in datos.get("items", []):
        row = resolver_material(ws, item)
        fila = row[0].row
        cantidad = float(item.get("cantidad", 0))
        solicitado[fila] = solicitado.get(fila, 0.0) + cantidad
        nombre = str(row[0].value or "").strip()
        espec = str(row[1].value or "").strip()
        etiquetas[fila] = f"{nombre} {espec}".strip()

    for fila, cantidad in solicitado.items():
        valor_actual = ws.cell(row=fila, column=4).value
        actual = float(valor_actual) if valor_actual not in (None, "") else 0.0
        if cantidad > actual:
            fatal(
                f"Stock insuficiente para {etiquetas[fila]}: "
                f"solicitado {cantidad:g}, disponible {actual:g}"
            )


def aplicar_movimientos(ws, datos):
    operacion = datos.get("operacion")
    for item in datos.get("items", []):
        cantidad = float(item.get("cantidad", 0))
        row = resolver_material(ws, item, contexto="Movimiento cancelado. ")
        actual = float(row[3].value) if row[3].value not in (None, "") else 0.0
        row[3].value = actual - cantidad if operacion == "retiro" else actual + cantidad
        nombre = str(row[0].value or "").strip()
        espec = str(row[1].value or "").strip()
        etiqueta = f"{nombre} ({espec})" if espec else nombre
        log(f"  {operacion}: {etiqueta} x {cantidad:g} → {row[3].value:g} (antes {actual:g})")


# ==========================================================
# INGRESO DE MERCADERÍA (solo administradores)
# ==========================================================
# La operación "ingreso" es la única que puede AGREGAR materiales nuevos a la
# planilla y la única que suma cantidades. Por eso exige un administrador de
# ADMIN_PINES, igual que la gestión de legajos.
MAX_LINEAS_INGRESO = 50
MAX_NOMBRE_INGRESO = 120
MAX_CANTIDAD_INGRESO = 1_000_000


def es_ingreso(datos):
    return (str(datos.get("accion", "")).strip().lower() == "ingreso" or
            str(datos.get("operacion", "")).strip().lower() == "ingreso")


def validar_admin_ingreso(datos):
    """Solo un legajo de ADMIN_PINES puede cargar mercadería.

    Se exige que el legajo que opera (el de la sesión) sea administrador. Si
    además llega admin_legajo, tiene que coincidir: así nadie puede enviar un
    legajo común declarando el de otro para saltear el control.
    """
    actor = str(datos.get("legajo") or "").strip()
    admin = str(datos.get("admin_legajo") or "").strip()
    if admin and actor and admin != actor:
        fatal("Payload inconsistente: el legajo que opera no coincide con el "
              "administrador informado. No se registró nada.")
    quien = actor or admin
    if quien not in ADMIN_LEGAJOS:
        fatal("Solo un administrador autorizado puede registrar ingresos de mercadería "
              f"(legajo informado: {quien or 'ninguno'}).")
    return quien


def normalizar_material(nombre):
    """Clave de comparación tolerante: sin mayúsculas, acentos ni espacios de más.
    Evita que "Alambre  de Fardo" cree un material duplicado."""
    s = unicodedata.normalize("NFKD", str(nombre or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def validar_items_ingreso(datos):
    """Normaliza y valida las líneas ANTES de tocar el Excel: si algo está mal,
    no se escribe nada (todo o nada)."""
    items = datos.get("items") or []
    if not items:
        fatal("El ingreso no tiene materiales.")
    if len(items) > MAX_LINEAS_INGRESO:
        fatal(f"El ingreso tiene {len(items)} líneas y el máximo es {MAX_LINEAS_INGRESO}.")

    limpios = []
    for n, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            fatal(f"Línea {n}: formato inválido.")
        nombre = " ".join(str(item.get("material", "")).split())
        if len(nombre) < 2:
            fatal(f"Línea {n}: falta la descripción del material.")
        if len(nombre) > MAX_NOMBRE_INGRESO:
            fatal(f"Línea {n}: la descripción supera los {MAX_NOMBRE_INGRESO} caracteres.")
        try:
            cantidad = float(str(item.get("cantidad", "")).replace(",", "."))
        except (TypeError, ValueError):
            fatal(f"Línea {n}: la cantidad no es un número válido.")
        if cantidad <= 0:
            fatal(f"Línea {n}: la cantidad debe ser mayor que cero.")
        if cantidad > MAX_CANTIDAD_INGRESO:
            fatal(f"Línea {n}: la cantidad supera el máximo permitido ({MAX_CANTIDAD_INGRESO}).")

        limpios.append({
            "material": nombre,
            "especificacion": " ".join(str(item.get("especificacion", "") or "").split()),
            "unidad": str(item.get("unidad", "") or "").strip() or "u.",
            "cantidad": cantidad,
        })
    return limpios


def hoja_materiales(wb):
    return wb["Materiales"] if "Materiales" in wb.sheetnames else wb.worksheets[0]


def indice_materiales(ws):
    """{clave normalizada: fila} para ubicar cada material una sola vez."""
    indice = {}
    for fila in range(3, ws.max_row + 1):
        valor_a = ws.cell(row=fila, column=1).value
        clave = normalizar_material(valor_a)
        if clave and clave not in indice:
            indice[clave] = fila
    return indice


def copiar_formato_fila(ws, fila_origen, fila_destino):
    """La fila nueva hereda el formato de la última fila cargada (bordes,
    alineación, tipo de letra y formato de número)."""
    for columna in range(1, 5):
        origen = ws.cell(row=fila_origen, column=columna)
        destino = ws.cell(row=fila_destino, column=columna)
        if origen.has_style:
            destino._style = copy(origen._style)


def indice_materiales_con_espec(ws):
    """{clave} -> fila, usando nombre + especificación cuando hay nombres
    repetidos. Las filas sin nombre repetido se indexan igual que antes, para
    no cambiar el comportamiento histórico."""
    por_nombre = {}
    for fila in range(3, ws.max_row + 1):
        clave = normalizar_material(ws.cell(row=fila, column=1).value)
        if not clave:
            continue
        por_nombre.setdefault(clave, []).append(fila)

    indice = {}
    for clave, filas in por_nombre.items():
        if len(filas) == 1:
            indice[clave] = filas[0]
        else:
            for f in filas:
                espec = normalizar_material(ws.cell(row=f, column=2).value)
                indice[clave + "|" + espec] = f
    return indice


def aplicar_ingresos(wb, items):
    ws = hoja_materiales(wb)
    indice = indice_materiales_con_espec(ws)
    ultima_fila_datos = ws.max_row

    sumados = 0
    nuevos = 0
    for item in items:
        clave = normalizar_material(item["material"])
        clave_esp = clave + "|" + normalizar_material(item.get("especificacion", ""))
        destino = indice.get(clave_esp) or indice.get(clave)
        if destino:
            celda = ws.cell(row=destino, column=4)
            anterior = float(celda.value) if celda.value not in (None, "") else 0.0
            celda.value = anterior + item["cantidad"]
            sumados += 1
            log(f"  ingreso: {item['material']} +{item['cantidad']:g} → {celda.value:g} "
                f"(antes {anterior:g})")
            continue

        # Material nuevo: se agrega al final de la planilla.
        fila = ws.max_row + 1
        ws.cell(row=fila, column=1, value=item["material"])
        ws.cell(row=fila, column=2, value=item["especificacion"] or None)
        ws.cell(row=fila, column=3, value=item["unidad"])
        ws.cell(row=fila, column=4, value=item["cantidad"])
        copiar_formato_fila(ws, ultima_fila_datos, fila)
        if clave not in indice:
            indice[clave] = fila
        ultima_fila_datos = fila
        nuevos += 1
        log(f"  ingreso: NUEVO {item['material']} · {item['unidad']} · {item['cantidad']:g}")

    return {"nuevos": nuevos, "sumados": sumados, "total": len(items)}


def obtener_historial(wb):
    if "Historial" in wb.sheetnames:
        ws = wb["Historial"]
    else:
        ws = wb.create_sheet("Historial")
        ws.append(ENCABEZADO_HISTORIAL)
        return ws

    # Completar/crear encabezados nuevos sin borrar los datos existentes
    fila1 = [c.value for c in ws[1]] if ws.max_row >= 1 else []
    if not any(fila1):
        for i, titulo in enumerate(ENCABEZADO_HISTORIAL, start=1):
            ws.cell(row=1, column=i, value=titulo)
    else:
        for i, titulo in enumerate(ENCABEZADO_HISTORIAL, start=1):
            actual = ws.cell(row=1, column=i).value
            if actual in (None, ""):
                ws.cell(row=1, column=i, value=titulo)
    return ws


def registrar_historial(wb, datos):
    ws = obtener_historial(wb)
    fecha = valor(datos, "fecha", datetime.now().strftime("%Y-%m-%d %H:%M"))
    usuario = valor(datos, "usuario", "")
    operacion = str(valor(datos, "operacion", "")).upper()
    uso = valor(datos, "uso", "")
    legajo = str(valor(datos, "legajo", "")).strip()
    dispositivo = dato_dispositivo(datos, "id", "")
    huella = dato_dispositivo(datos, "huella", "")

    for item in datos.get("items", []):
        fila = [
            fecha, usuario, operacion, item.get("material", ""),
            item.get("cantidad", 0), uso, legajo, dispositivo, huella,
        ]
        # Columna 10: la medida. Sin esto no se puede auditar qué pieza se movió
        # cuando el nombre está repetido (7 bocallaves, 6 llaves combinadas...).
        espec = str(item.get("especificacion", "") or "").strip()
        while len(fila) < COL_HIST_ESPEC - 1:
            fila.append("")
        fila.append(espec)
        ws.append(fila)


def registrar_dispositivo(wb, datos):
    """Mantiene una planilla de equipos vistos, para auditar la trazabilidad."""
    dispositivo = str(dato_dispositivo(datos, "id", "")).strip()
    if not dispositivo:
        return

    if "Dispositivos" in wb.sheetnames:
        ws = wb["Dispositivos"]
    else:
        ws = wb.create_sheet("Dispositivos")
        ws.append(ENCABEZADO_DISPOSITIVOS)
        for i in range(1, len(ENCABEZADO_DISPOSITIVOS) + 1):
            ws.column_dimensions[get_column_letter(i)].width = 22
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1E3A8A")

    fila = None
    for r in ws.iter_rows(min_row=2):
        if r[0].value and str(r[0].value).strip() == dispositivo:
            fila = r
            break

    huella = dato_dispositivo(datos, "huella", "")
    detalle = dato_dispositivo(datos, "resumen", "") or dato_dispositivo(datos, "ua", "")
    usuario = valor(datos, "usuario", "")
    legajo = str(valor(datos, "legajo", "")).strip()
    operacion = str(valor(datos, "operacion", "")).upper()
    fecha = dato_dispositivo(datos, "timestamp", "") or valor(datos, "fecha", "")

    if fila is None:
        ws.append([dispositivo, huella, detalle, usuario, legajo, f"{fecha} · {operacion}", 1])
    else:
        r = fila[0].row
        operaciones = ws.cell(row=r, column=7).value or 0
        try:
            operaciones = int(operaciones) + 1
        except (TypeError, ValueError):
            operaciones = 1
        ws.cell(row=r, column=1, value=dispositivo)
        if huella:
            ws.cell(row=r, column=2, value=huella)
        if detalle:
            ws.cell(row=r, column=3, value=detalle)
        ws.cell(row=r, column=4, value=usuario)
        ws.cell(row=r, column=5, value=legajo)
        ws.cell(row=r, column=6, value=f"{fecha} · {operacion}")
        ws.cell(row=r, column=7, value=operaciones)


def es_accion_pin(datos):
    return str(datos.get("accion", "")).strip().lower() in ("pin_establecer", "pin_resetear")


def hoja_empleados(wb):
    if "Empleados" not in wb.sheetnames:
        fatal("No existe la hoja 'Empleados' en el Excel.")
    ws = wb["Empleados"]
    for i, titulo in enumerate(ENCABEZADO_EMPLEADOS, start=1):
        if ws.cell(row=1, column=i).value in (None, ""):
            ws.cell(row=1, column=i, value=titulo)
    for c in ws[1]:
        if c.value:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1E3A8A")
    return ws


def fila_empleado(ws, legajo):
    for row in ws.iter_rows(min_row=2, values_only=False):
        if row and row[0].value is not None and str(row[0].value).strip() == legajo:
            return row
    return None


def hoja_pines(wb):
    if "Pines" in wb.sheetnames:
        return wb["Pines"]
    ws = wb.create_sheet("Pines")
    ws.append(ENCABEZADO_PINES)
    for i in range(1, len(ENCABEZADO_PINES) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 20
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1E3A8A")
    return ws


def auditar_pin(wb, datos, legajo, nombre, accion, hash_pin):
    ws = hoja_pines(wb)
    ws.append([
        valor(datos, "fecha", datetime.now().strftime("%Y-%m-%d %H:%M")),
        accion,
        legajo,
        nombre,
        str(valor(datos, "admin_legajo", "")).strip() or "—",
        str(dato_dispositivo(datos, "id", "")).strip() or "—",
        str(dato_dispositivo(datos, "huella", "")).strip() or "—",
        (hash_pin or "")[:8],
    ])


def establecer_pin(wb, datos):
    """El empleado define su PIN: se guarda SAL$HASH (nunca el PIN en claro)."""
    legajo = str(valor(datos, "legajo", "")).strip()
    sal = str(valor(datos, "sal", "")).strip()
    hash_pin = str(valor(datos, "pin_hash", "")).strip().lower()

    if not legajo:
        fatal("El alta de PIN no informa legajo.")
    if not re.fullmatch(r"[0-9a-f]{8,32}", sal):
        fatal(f"Sal inválida para el legajo {legajo}.")
    if not re.fullmatch(r"[0-9a-f]{64}", hash_pin):
        fatal(f"Hash de PIN inválido para el legajo {legajo}.")

    ws = hoja_empleados(wb)
    fila = fila_empleado(ws, legajo)
    if fila is None:
        fatal(f"El legajo {legajo} no existe en la hoja Empleados.")

    activo = str(fila[3].value or "SI").strip().upper()
    if activo in ("NO", "FALSE", "0", "INACTIVO"):
        fatal(f"El legajo {legajo} está inactivo.")

    fila[2].value = f"{sal}${hash_pin}"          # C: PIN (sal + hash)
    fila[4].value = valor(datos, "fecha", datetime.now().strftime("%Y-%m-%d %H:%M"))
    nombre = str(fila[1].value or "").strip()

    auditar_pin(wb, datos, legajo, nombre, "pin_establecer", hash_pin)
    log(f"  PIN establecido para {legajo} · {nombre}")


def resetear_pin(wb, datos):
    """Solo un administrador puede dejar el PIN vacío para que el empleado cree otro."""
    admin = str(valor(datos, "admin_legajo", "")).strip()
    legajo = str(valor(datos, "legajo", "")).strip()

    if admin not in ADMIN_PINES:
        fatal(f"El legajo {admin or '(vacío)'} no está autorizado para restablecer PIN.")
    if not legajo:
        fatal("El restablecimiento de PIN no informa el legajo del empleado.")
    if not puede_resetear(admin, legajo):
        fatal(
            f"El administrador {admin} ({ADMIN_PINES[admin]['nombre']}) NO puede restablecer "
            f"el PIN del legajo {legajo}: solo 12684 (MAIER) y 16088 (MATEO) pueden hacerlo."
        )
    if legajo == admin:
        log("  Aviso: el administrador restablece su propio PIN.")

    ws = hoja_empleados(wb)
    fila = fila_empleado(ws, legajo)
    if fila is None:
        fatal(f"El legajo {legajo} no existe en la hoja Empleados.")

    fila[2].value = ""                            # C: sin PIN → deberá crear uno nuevo
    fila[4].value = f"{valor(datos, 'fecha', datetime.now().strftime('%Y-%m-%d %H:%M'))} · reset por {admin}"
    nombre = str(fila[1].value or "").strip()

    auditar_pin(wb, datos, legajo, nombre, "pin_resetear", "")
    log(f"  PIN restablecido por {admin} para {legajo} · {nombre}")


def main():
    datos = cargar_datos()
    log("--- DATOS RECIBIDOS ---")
    log(json.dumps(datos, indent=2, ensure_ascii=False))
    log("-----------------------")

    if not os.path.exists(ARCHIVO):
        fatal(f"No se encontró {ARCHIVO}")

    # --- Acciones de PIN (no tocan el stock) ---
    if es_accion_pin(datos):
        wb = load_workbook(ARCHIVO)
        accion = str(datos.get("accion", "")).strip().lower()
        if accion == "pin_establecer":
            establecer_pin(wb, datos)
        else:
            resetear_pin(wb, datos)
        wb.save(ARCHIVO)
        log("Archivo Excel guardado exitosamente (acción de PIN).")
        return

    # --- Ingreso de mercadería (solo administradores; suma o da de alta) ---
    if es_ingreso(datos):
        wb = load_workbook(ARCHIVO)
        validar_legajo(wb, datos)
        validar_admin_ingreso(datos)
        items = validar_items_ingreso(datos)
        datos["items"] = items
        resumen = aplicar_ingresos(wb, items)
        registrar_historial(wb, datos)
        registrar_dispositivo(wb, datos)
        wb.save(ARCHIVO)
        log(f"Ingreso aplicado: {resumen['sumados']} material(es) sumado(s), "
            f"{resumen['nuevos']} material(es) nuevo(s), {resumen['total']} línea(s).")
        log("Archivo Excel guardado exitosamente (ingreso de mercadería).")
        return

    if str(datos.get("operacion", "")).lower() not in ("retiro", "devolucion"):
        fatal("Operación inválida (se esperaba 'retiro', 'devolucion' o 'ingreso').")
    if not datos.get("items"):
        fatal("La operación no tiene materiales.")

    wb = load_workbook(ARCHIVO)
    ws = wb["Materiales"] if "Materiales" in wb.sheetnames else wb.worksheets[0]

    validar_legajo(wb, datos)
    validar_stock(ws, datos)
    aplicar_movimientos(ws, datos)
    registrar_historial(wb, datos)
    registrar_dispositivo(wb, datos)

    wb.save(ARCHIVO)
    log("Archivo Excel guardado exitosamente.")


if __name__ == "__main__":
    main()
