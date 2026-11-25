"""
Motor de reglas del copiloto, del lado de Flask.

La evaluación vive en PostgreSQL (db/funciones.sql y sp_evaluar_reglas_encuentro). Este módulo:
  1. lee de MongoDB las mediciones de signos vitales de la consulta y se las pasa al procedimiento;
  2. llama a sp_evaluar_reglas_encuentro, que inserta recomendacion y evidencia;
  3. guarda en MongoDB el documento de evidencia de cada signo vital usado (evidencia.mongo_doc_id)
     y la explicación de cada recomendación nueva o cuya prioridad subió.
Todo ocurre en la transacción del cursor que recibe: si MongoDB falla, PostgreSQL se revierte.
"""
from datetime import datetime, timedelta

import psycopg
from flask import current_app, flash, redirect, url_for
from psycopg.types.json import Jsonb
from pymongo.errors import PyMongoError

from app.db import conectar, mensaje_error
from app.explicaciones import guardar_explicacion
from app.mongo import mongo, oid


def signos_de_encuentro(cur, id_encuentro):
    """Mediciones de todas las series de la consulta, en el formato que espera p_signos."""
    cur.execute("SELECT id_serie, mongo_serie_id, id_tipo_signo FROM serie_signos_ref WHERE id_encuentro = %s",
                (id_encuentro,))
    refs = {oid(r['mongo_serie_id']): r for r in cur.fetchall()}
    if not refs:
        return []
    signos = []
    for doc in mongo().series_signos.find({'_id': {'$in': list(refs)}}, {'mediciones': 1}):
        ref = refs[doc['_id']]
        signos.extend({'id_serie': ref['id_serie'], 'mongo_serie_id': ref['mongo_serie_id'],
                       'id_tipo_signo': ref['id_tipo_signo'], 't': m['t'].isoformat(), 'v': m['v'],
                       'dispositivo': m.get('dispositivo')}
                      for m in doc.get('mediciones', []))
    return signos


def evaluar(cur, id_encuentro, id_version_regla=None, disparador=None):
    """Evalúa las reglas activas (o solo id_version_regla) sobre la consulta.
    disparador: qué dato o acción provocó la evaluación (se guarda en la explicación como la entrada).
    Devuelve {'generadas': [ids], 'actualizadas': [ids], 'signos': n mediciones evaluadas}."""
    signos = signos_de_encuentro(cur, id_encuentro)
    cur.execute("CALL sp_evaluar_reglas_encuentro(%s, %s, %s, NULL, NULL)",
                (id_encuentro, Jsonb(signos), id_version_regla))
    r = cur.fetchone()
    generadas, actualizadas = r['p_generadas'] or [], r['p_actualizadas'] or []

    if generadas:
        _guardar_evidencias(cur, generadas, signos)
    extra = {'disparador': dict(disparador or {'tipo': 'manual', 'descripcion': 'Evaluación sin dato asociado'},
                                evaluado_en=datetime.now().replace(microsecond=0), mediciones_signos=len(signos))}
    for id_rec in generadas:
        guardar_explicacion(cur, id_rec, 'motor', extra=extra)
    for id_rec in actualizadas:
        # La prioridad subió: se rehace la explicación en el mismo documento, conservando la anterior
        cur.execute("SELECT mongo_explicacion_id FROM recomendacion WHERE id_recomendacion = %s", (id_rec,))
        guardar_explicacion(cur, id_rec, 'motor', oid(cur.fetchone()['mongo_explicacion_id']), extra=extra)
    return {'generadas': generadas, 'actualizadas': actualizadas, 'signos': len(signos)}


def _guardar_evidencias(cur, generadas, signos):
    """Documento de MongoDB (colección evidencias) para cada evidencia de signo vital: la serie y
    las mediciones dentro de la ventana de la condición, además del valor que usó la regla."""
    cur.execute("""
        SELECT ev.id_evidencia, ev.id_recomendacion, ev.id_condicion, ev.id_serie, ev.mongo_doc_id,
               ev.valor_observado, ev.fecha_dato, ev.cumplida, cr.ventana_horas, vc.codigo AS variable,
               vc.fuente, s.mongo_serie_id, LOCALTIMESTAMP AS evaluado_en
        FROM evidencia ev
        JOIN condicion_regla cr ON ev.id_condicion = cr.id_condicion
        JOIN variable_clinica vc ON cr.id_variable = vc.id_variable
        LEFT JOIN serie_signos_ref s ON ev.id_serie = s.id_serie
        WHERE ev.id_recomendacion = ANY(%s) AND ev.mongo_doc_id IS NOT NULL
    """, (generadas,))
    docs = []
    for ev in cur.fetchall():
        hasta = ev['evaluado_en']  # mismo LOCALTIMESTAMP que usó el procedimiento (misma transacción)
        desde = hasta - timedelta(hours=ev['ventana_horas']) if ev['ventana_horas'] else None
        datos = [{'t': datetime.fromisoformat(m['t']), 'v': m['v'], 'dispositivo': m['dispositivo']}
                 for m in signos if m['id_serie'] == ev['id_serie']]
        datos = sorted((m for m in datos if desde is None or m['t'] >= desde), key=lambda m: m['t'])
        docs.append({
            '_id': oid(ev['mongo_doc_id']), 'id_evidencia': ev['id_evidencia'],
            'id_recomendacion': ev['id_recomendacion'], 'id_condicion': ev['id_condicion'],
            'fuente': ev['fuente'], 'variable': ev['variable'],
            'id_serie': ev['id_serie'], 'mongo_serie_id': ev['mongo_serie_id'],
            'ventana': {'horas': ev['ventana_horas'], 'desde': desde, 'hasta': hasta},
            'valor_usado': {'t': ev['fecha_dato'], 'v': float(ev['valor_observado']), 'cumplida': ev['cumplida']},
            'datos': datos, 'generado_en': hasta,
        })
    if docs:
        mongo().evidencias.insert_many(docs)


def resumen(resultado):
    """Texto para el mensaje flash."""
    g, a = resultado['generadas'], resultado['actualizadas']
    partes = []
    if g:
        partes.append(f"{len(g)} recomendación(es) nueva(s): " + ', '.join(f"#{i}" for i in g))
    if a:
        partes.append(f"prioridad elevada en {', '.join(f'#{i}' for i in a)}")
    if not partes:
        return "El copiloto evaluó las reglas activas: no hay recomendaciones nuevas."
    return "El copiloto generó " + '; '.join(partes) + ". Son sugerencias simuladas: la decisión es del médico."


def evaluar_tras_captura(id_encuentro, disparador):
    """Evaluación automática después de guardar un dato clínico (resultado o signo vital).
    Corre en su propia transacción: si falla, el dato capturado ya quedó guardado y solo se avisa.
    Devuelve la redirección a la pantalla de resultados si hubo recomendaciones nuevas o actualizadas."""
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT estado FROM encuentro WHERE id_encuentro = %s", (id_encuentro,))
                if cur.fetchone()['estado'] != 'abierto':
                    return None
                resultado = evaluar(cur, id_encuentro, disparador=disparador)
    except psycopg.Error as e:
        flash(f"El dato se guardó, pero no se pudieron evaluar las reglas: {mensaje_error(e)}", "warning")
        return None
    except PyMongoError as e:
        current_app.logger.error("MongoDB no disponible al evaluar reglas: %s", e)
        flash("El dato se guardó, pero no se pudieron evaluar las reglas: MongoDB no está disponible.", "warning")
        return None
    flash(resumen(resultado), 'warning' if resultado['generadas'] else 'success')
    return url_evaluacion(id_encuentro, resultado)


def url_evaluacion(id_encuentro, resultado):
    if not (resultado['generadas'] or resultado['actualizadas']):
        return None
    return url_for('consultas.evaluacion', id_encuentro=id_encuentro,
                   generadas=','.join(map(str, resultado['generadas'])),
                   actualizadas=','.join(map(str, resultado['actualizadas'])))
