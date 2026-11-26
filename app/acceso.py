"""
Autorización por paciente y bitácora de consultas.

Los roles (app/auth.py:PERMISOS) dicen qué páginas puede abrir cada usuario; aquí se decide además QUÉ
pacientes: el administrador clínico y el auditor ven todos; un médico, solo los pacientes que atiende o
atendió como médico tratante (fn_puede_ver_paciente en db/funciones.sql). Modificar una consulta exige
además ser su médico tratante (app/consultas.py:validar_modificable).

Cada apertura de un expediente, consulta, recomendación o informe pasa por sp_registrar_acceso, que
decide y deja el intento en bitacora_acceso (permitido o no) con el usuario y la IP. La verificación usa
su propia transacción, así el intento denegado queda registrado aunque la página responda 403.
"""
from flask import abort, session

from app.auth import tiene_rol
from app.db import conectar


def acceso_total():
    return tiene_rol('admin_clinico', 'auditor')


def filtro_pacientes(columna):
    """Fragmento SQL (y sus parámetros) que limita una lista a los pacientes del médico de la sesión."""
    if acceso_total():
        return '', []
    return (f" AND EXISTS (SELECT 1 FROM encuentro acc WHERE acc.id_paciente = {columna} AND acc.id_medico = %s)",
            [session['id_usuario']])


def puede_ver_paciente(id_paciente, recurso, id_encuentro=None):
    """True/False (None si el paciente no existe). El intento queda en la bitácora en ambos casos."""
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM paciente WHERE id_paciente = %s", (id_paciente,))
            if not cur.fetchone():
                return None
            cur.execute("CALL sp_registrar_acceso(%s, %s, %s, NULL)", (id_paciente, id_encuentro, recurso))
            return cur.fetchone()['p_permitido']


def verificar_paciente(id_paciente, recurso, id_encuentro=None):
    """404 si el paciente no existe, 403 si el usuario no puede verlo. El intento queda en la bitácora."""
    permitido = puede_ver_paciente(id_paciente, recurso, id_encuentro)
    if permitido is None:
        abort(404)
    if not permitido:
        abort(403)


def verificar_encuentro(id_encuentro, recurso='consulta'):
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id_paciente FROM encuentro WHERE id_encuentro = %s", (id_encuentro,))
            fila = cur.fetchone()
    if not fila:
        abort(404)
    verificar_paciente(fila['id_paciente'], recurso, id_encuentro)


def verificar_recomendacion(id_recomendacion):
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT e.id_paciente, e.id_encuentro FROM recomendacion r
                           JOIN encuentro e ON r.id_encuentro = e.id_encuentro WHERE r.id_recomendacion = %s""",
                        (id_recomendacion,))
            fila = cur.fetchone()
    if not fila:
        abort(404)
    verificar_paciente(fila['id_paciente'], 'recomendacion', fila['id_encuentro'])
