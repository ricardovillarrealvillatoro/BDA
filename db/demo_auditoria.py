"""
MedAssist · Demostración de la auditoría (datos ficticios).

Tres usuarios, cada uno desde su IP, hacen cambios como los hace la aplicación (la app manda el usuario y
la IP a PostgreSQL con set_config('app.id_usuario' / 'app.ip'), y los triggers de db/triggers.sql los
copian a la tabla auditoria):

  1. admin          10.20.0.11  INSERT  alta de un paciente y de una alergia
  2. helen.rostova  10.20.0.12  UPDATE  corrige el teléfono y el correo del paciente
  3. clara.mercer   10.20.0.13  DELETE  borra la alergia capturada por error
  4. admin          10.20.0.11  UPDATE  baja lógica del paciente (sp_desactivar_paciente)

Después muestra los registros de auditoría (usuario, IP, acción y campos que cambiaron), registra un acceso al
expediente en la bitácora de consultas y comprueba que ambas bitácoras son inmutables: UPDATE, DELETE y
TRUNCATE fallan.

Desde la raíz del proyecto:
    python -m db.demo_auditoria            # todo en una transacción que se revierte al final (repetible)
    python -m db.demo_auditoria --guardar  # confirma: los registros quedan y se ven en Auditoría
"""
import argparse
import random
import sys

import psycopg

from app.db import conectar

USUARIOS = {'admin': '10.20.0.11', 'helen.rostova': '10.20.0.12', 'clara.mercer': '10.20.0.13'}


def como(cur, usuario):
    """Lo mismo que hace app/db.py:conectar() al abrir la conexión de una petición."""
    cur.execute("SELECT id_usuario FROM usuario WHERE username = %s", (usuario,))
    id_usuario = cur.fetchone()['id_usuario']
    cur.execute("SELECT set_config('app.id_usuario', %s, true), set_config('app.ip', %s, true)",
                (str(id_usuario), USUARIOS[usuario]))
    return id_usuario


def demostrar(conn, imprimir=print):
    """Ejecuta la demostración en la conexión recibida (sin confirmar) y devuelve lo que encontró."""
    resultado = {'intentos': []}
    with conn.cursor() as cur:
        imprimir("1. admin (10.20.0.11) registra un paciente ficticio y una alergia")
        como(cur, 'admin')
        curp = f"DEMO{random.randint(0, 999999):06d}HNLDMA{random.randint(0, 9)}{random.randint(0, 9)}"
        cur.execute("CALL sp_registrar_paciente(%s, 'Paciente', 'Demostración', 'Auditoría', '1980-05-17', 'M', "
                    "'8100000000', NULL, NULL, NULL)", (curp,))
        id_paciente = cur.fetchone()['p_id_paciente']
        cur.execute("""INSERT INTO alergia (id_paciente, sustancia_otra, reaccion, severidad)
                       VALUES (%s, 'Látex', 'Urticaria', 'leve') RETURNING id_alergia""", (id_paciente,))
        id_alergia = cur.fetchone()['id_alergia']
        imprimir(f"   paciente #{id_paciente} (CURP {curp}) y alergia #{id_alergia}")

        imprimir("2. helen.rostova (10.20.0.12) corrige teléfono y correo")
        como(cur, 'helen.rostova')
        cur.execute("UPDATE paciente SET telefono = '8111111111', email = 'paciente.demo@correo.example' "
                    "WHERE id_paciente = %s", (id_paciente,))

        imprimir("3. clara.mercer (10.20.0.13) borra la alergia capturada por error")
        como(cur, 'clara.mercer')
        cur.execute("DELETE FROM alergia WHERE id_alergia = %s", (id_alergia,))

        imprimir("4. admin (10.20.0.11) da de baja al paciente (baja lógica)")
        como(cur, 'admin')
        cur.execute("CALL sp_desactivar_paciente(%s)", (id_paciente,))

        cur.execute("""
            SELECT a.id_auditoria, u.username, a.ip, a.tabla, a.accion, a.id_registro, a.fecha_hora,
                   a.valores_anteriores, a.valores_nuevos
            FROM auditoria a JOIN usuario u ON a.id_usuario = u.id_usuario
            WHERE (a.tabla = 'PACIENTE' AND a.id_registro = %s) OR (a.tabla = 'ALERGIA' AND a.id_registro = %s)
            ORDER BY a.id_auditoria
        """, (str(id_paciente), str(id_alergia)))
        registros = cur.fetchall()
        imprimir(f"\nRegistros en auditoria ({len(registros)}):")
        imprimir(f"  {'#':>6}  {'usuario':14} {'ip':12} {'tabla':9} {'acción':7} cambios")
        for a in registros:
            antes, despues = a['valores_anteriores'] or {}, a['valores_nuevos'] or {}
            if a['accion'] == 'UPDATE':
                cambios = ', '.join(f"{k}: {antes.get(k)!r} → {v!r}" for k, v in despues.items() if antes.get(k) != v)
            elif a['accion'] == 'DELETE':
                cambios = f"fila borrada: {antes.get('sustancia_otra') or antes}"
            else:
                cambios = f"fila nueva ({len([v for v in despues.values() if v is not None])} campos)"
            imprimir(f"  {a['id_auditoria']:>6}  {a['username']:14} {str(a['ip']):12} {a['tabla']:9} {a['accion']:7} {cambios}")

        # Bitácora de consultas: helen.rostova abre el expediente (como lo registra app/acceso.py)
        como(cur, 'helen.rostova')
        cur.execute("CALL sp_registrar_acceso(%s, NULL, 'expediente', NULL)", (id_paciente,))
        cur.execute("SELECT * FROM bitacora_acceso ORDER BY id_acceso DESC LIMIT 1")
        acceso = cur.fetchone()
        imprimir(f"\nBitácora de consultas: acceso #{acceso['id_acceso']} de helen.rostova desde {acceso['ip']} al "
                 f"expediente #{id_paciente} ({'permitido' if acceso['permitido'] else 'denegado: no es su paciente'})")

        imprimir("\nInmutabilidad: cada intento debe fallar")
        ultimo = registros[-1]['id_auditoria']
        for sentencia in [f"UPDATE auditoria SET id_usuario = NULL WHERE id_auditoria = {ultimo}",
                          f"DELETE FROM auditoria WHERE id_auditoria = {ultimo}",
                          "TRUNCATE auditoria",
                          f"UPDATE bitacora_acceso SET permitido = TRUE WHERE id_acceso = {acceso['id_acceso']}",
                          f"DELETE FROM bitacora_acceso WHERE id_acceso = {acceso['id_acceso']}"]:
            try:
                with conn.transaction():          # savepoint: el error no aborta la demostración
                    cur.execute(sentencia)
                resultado['intentos'].append((sentencia, None))
                imprimir(f"  ¡SE PERMITIÓ!  {sentencia}")
            except psycopg.Error as e:
                mensaje = e.diag.message_primary
                resultado['intentos'].append((sentencia, mensaje))
                imprimir(f"  rechazado      {sentencia}\n                 → {mensaje}")

    resultado.update(id_paciente=id_paciente, id_alergia=id_alergia, curp=curp, registros=registros, acceso=acceso)
    return resultado


def main():
    parser = argparse.ArgumentParser(description="Demostración de la auditoría de MedAssist")
    parser.add_argument('--guardar', action='store_true', help="confirma la transacción (los registros quedan)")
    args = parser.parse_args()
    with conectar() as conn:
        resultado = demostrar(conn)
        if args.guardar:
            conn.commit()
            print(f"\nGuardado: busque en Auditoría la tabla PACIENTE, registro {resultado['id_paciente']}.")
        else:
            conn.rollback()
            print("\nTransacción revertida (use --guardar para conservar los registros).")
    permitidos = [s for s, error in resultado['intentos'] if error is None]
    return 1 if permitidos else 0


if __name__ == '__main__':
    sys.exit(main())
