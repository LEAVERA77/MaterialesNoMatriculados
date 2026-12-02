#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ENERSA · Materiales - Borrar movimientos del Historial

Borrar una fila del Historial NO alcanza: el stock de la hoja "Materiales"
quedó modificado. Este script hace las dos cosas a la vez:

    RETIRO      -> devuelve la cantidad al stock  (+)
    DEVOLUCION  -> descuenta la cantidad          (-)
    INGRESO     -> descuenta la cantidad          (-)

Uso:
    python scripts/borrar_movimiento.py --listar
    python scripts/borrar_movimiento.py --listar --legajo 10246
    python scripts/borrar_movimiento.py --filas 96 97
    python scripts/borrar_movimiento.py --filas 96 97 --aplicar

Sin --aplicar solo muestra que haría (modo seguro).
"""

import argparse
import os
import sys

from openpyxl import load_workbook

ARCHIVO = "listado_materiales_ENERSA.xlsx"

# Columnas del Historial (base 1)
COL_FECHA, COL_USUARIO, COL_OPERACION, COL_MATERIAL = 1, 2, 3, 4
COL_CANTIDAD, COL_USO, COL_LEGAJO = 5, 6, 7

EFECTO = {"RETIRO": +1, "DEVOLUCION": -1, "INGRESO": -1}


def clave(texto):
    return str(texto or "").strip().lower()


def indice_stock(ws):
    """{nombre_normalizado: fila} de la hoja Materiales."""
    mapa = {}
    for r in range(2, ws.max_row + 1):
        n = ws.cell(r, 1).value
        if n:
            mapa[clave(n)] = r
    return mapa


def leer_historial(ws):
    filas = []
    for r in range(2, ws.max_row + 1):
        if not ws.cell(r, COL_FECHA).value:
            continue
        filas.append({
            "fila": r,
            "fecha": ws.cell(r, COL_FECHA).value,
            "usuario": ws.cell(r, COL_USUARIO).value,
            "operacion": str(ws.cell(r, COL_OPERACION).value or "").strip().upper(),
            "material": ws.cell(r, COL_MATERIAL).value,
            "cantidad": ws.cell(r, COL_CANTIDAD).value,
            "legajo": str(ws.cell(r, COL_LEGAJO).value or "").strip(),
        })
    return filas


def main():
    ap = argparse.ArgumentParser(description="Borra movimientos del Historial revirtiendo el stock.")
    ap.add_argument("--archivo", default=ARCHIVO)
    ap.add_argument("--listar", action="store_true", help="Muestra el Historial con el numero de fila")
    ap.add_argument("--filas", nargs="*", type=int, help="Filas del Historial a borrar")
    ap.add_argument("--legajo", help="Filtro para --listar")
    ap.add_argument("--aplicar", action="store_true", help="Escribe el archivo (sin esto es simulacion)")
    args = ap.parse_args()

    if not os.path.exists(args.archivo):
        sys.exit(f"No se encontro {args.archivo}")

    wb = load_workbook(args.archivo)
    if "Historial" not in wb.sheetnames:
        sys.exit("El archivo no tiene hoja 'Historial'")
    hist = wb["Historial"]
    mat = wb["Materiales"] if "Materiales" in wb.sheetnames else wb.worksheets[0]

    movimientos = leer_historial(hist)

    if args.listar:
        filtrados = [m for m in movimientos
                     if not args.legajo or m["legajo"] == str(args.legajo).strip()]
        print(f"{'FILA':>5}  {'FECHA':<22} {'LEGAJO':<7} {'OPERACION':<11} {'CANT':>6}  MATERIAL")
        print("-" * 96)
        for m in filtrados:
            print(f"{m['fila']:>5}  {str(m['fecha'])[:22]:<22} {m['legajo']:<7} "
                  f"{m['operacion']:<11} {str(m['cantidad']):>6}  {str(m['material'])[:44]}")

    if not args.filas:
        if not args.listar:
            ap.print_help()
        return

    stock = indice_stock(mat)
    por_fila = {m["fila"]: m for m in movimientos}

    plan = []
    for f in args.filas:
        m = por_fila.get(f)
        if not m:
            print(f"  fila {f}: no existe o esta vacia -> se omite")
            continue
        signo = EFECTO.get(m["operacion"])
        if signo is None:
            print(f"  fila {f}: operacion '{m['operacion']}' desconocida -> se omite")
            continue
        fila_mat = stock.get(clave(m["material"]))
        if fila_mat is None:
            print(f"  fila {f}: material '{m['material']}' no esta en la hoja Materiales -> se omite")
            continue
        actual = mat.cell(fila_mat, 4).value or 0
        nuevo = float(actual) + signo * float(m["cantidad"] or 0)
        if nuevo < 0:
            print(f"  fila {f}: el stock quedaria negativo ({actual} -> {nuevo}) -> se omite")
            continue
        plan.append({"mov": m, "fila_mat": fila_mat, "antes": actual, "despues": nuevo})

    if not plan:
        print("\nNada para borrar.")
        return

    print("\nPLAN:")
    for p in plan:
        m = p["mov"]
        print(f"  Historial fila {m['fila']}  {m['operacion']}  {m['material']}")
        print(f"     stock: {p['antes']} -> {p['despues']}")

    if not args.aplicar:
        print("\n(modo simulacion: agrega --aplicar para escribir el archivo)")
        return

    for p in plan:
        mat.cell(p["fila_mat"], 4).value = p["despues"]

    # Borrar de abajo hacia arriba para no correr los indices
    for f in sorted((p["mov"]["fila"] for p in plan), reverse=True):
        hist.delete_rows(f, 1)

    wb.save(args.archivo)
    print(f"\nListo: {len(plan)} movimiento(s) borrado(s) y stock revertido.")


if __name__ == "__main__":
    main()
