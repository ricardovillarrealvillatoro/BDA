"""
Motor de reglas del copiloto, del lado de Flask.

La evaluación vive en PostgreSQL (db/funciones.sql y sp_evaluar_reglas_encuentro). Este módulo:
  1. lee de MongoDB lo que PostgreSQL no tiene: las mediciones de signos vitales de la consulta, los
     marcadores de los estudios genómicos del paciente y los hallazgos codificados de sus estudios de
     imagen, y se los pasa al procedimiento como JSONB;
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


def genomica_de_paciente(cur, id_paciente):
    """Marcadores normalizados de todos los estudios genómicos del paciente (formato de p_genomica)."""
    from app.estudios import marcadores
    cur.execute("SELECT id_estudio_genomico, mongo_variantes_id FROM estudio_genomico WHERE id_paciente = %s",
                (id_paciente,))
    refs = {oid(r['mongo_variantes_id']): r for r in cur.fetchall()}
    if not refs:
        return []
    salida = []
    for doc in mongo().variantes_genomicas.find({'_id': {'$in': list(refs)}}):
        ref = refs[doc['_id']]
        salida.extend(dict(m, id_estudio_genomico=ref['id_estudio_genomico'],
                           mongo_variantes_id=ref['mongo_variantes_id']) for m in marcadores(doc))
    return salida


def hallazgos_de_paciente(cur, id_paciente):
    """Hallazgos codificados de todos los estudios de imagen del paciente (formato de p_imagen)."""
    cur.execute("""
        SELECT ei.id_estudio, ei.mongo_metadatos_id FROM estudio_imagen ei
        JOIN detalle_orden d ON ei.id_detalle = d.id_detalle JOIN orden_medica o ON d.id_orden = o.id_orden
        JOIN encuentro e ON o.id_encuentro = e.id_encuentro
        WHERE e.id_paciente = %s AND ei.mongo_metadatos_id IS NOT NULL
    """, (id_paciente,))
    refs = {oid(r['mongo_metadatos_id']): r for r in cur.fetchall()}
    if not refs:
        return []
    salida = []
    for doc in mongo().metadatos_imagen.find({'_id': {'$in': list(refs)}, 'hallazgos.0': {'$exists': True}},
                                             {'hallazgos': 1}):
        ref = refs[doc['_id']]
        salida.extend({'id_estudio': ref['id_estudio'], 'mongo_metadatos_id': ref['mongo_metadatos_id'],
                       'codigo': h['codigo'], 'descripcion': h.get('descripcion')} for h in doc['hallazgos'])
    return salida


def evaluar(cur, id_encuentro, id_version_regla=None, disparador=None):
    """Evalúa las reglas activas (o solo id_version_regla) sobre la consulta.
    disparador: qué dato o acción provocó la evaluación (se guarda en la explicación como la entrada).
    Devuelve {'generadas': [ids], 'actualizadas': [ids], 'signos': n mediciones evaluadas, ...}."""
    cur.execute("SELECT id_paciente FROM encuentro WHERE id_encuentro = %s", (id_encuentro,))
    id_paciente = cur.fetchone()['id_paciente']
    signos = signos_de_encuentro(cur, id_encuentro)
    genomica = genomica_de_paciente(cur, id_paciente)
    imagen = hallazgos_de_paciente(cur, id_paciente)
    cur.execute("CALL sp_evaluar_reglas_encuentro(%s, %s, %s, %s, %s, NULL, NULL)",
                (id_encuentro, Jsonb(signos), Jsonb(genomica), Jsonb(imagen), id_version_regla))
    r = cur.fetchone()
    generadas, actualizadas = r['p_generadas'] or [], r['p_actualizadas'] or []

    if generadas:
        _guardar_evidencias(cur, generadas, signos, genomica, imagen)
    extra = {'disparador': dict(disparador or {'tipo': 'manual', 'descripcion': 'Evaluación sin dato asociado'},
                                evaluado_en=datetime.now().replace(microsecond=0), mediciones_signos=len(signos),
                                marcadores_genomicos=len(genomica), hallazgos_imagen=len(imagen))}
    for id_rec in generadas:
        guardar_explicacion(cur, id_rec, 'motor', extra=extra)
    for id_rec in actualizadas:
        # La prioridad subió: se rehace la explicación en el mismo documento, conservando la anterior
        cur.execute("SELECT mongo_explicacion_id FROM recomendacion WHERE id_recomendacion = %s", (id_rec,))
        guardar_explicacion(cur, id_rec, 'motor', oid(cur.fetchone()['mongo_explicacion_id']), extra=extra)
    return {'generadas': generadas, 'actualizadas': actualizadas, 'signos': len(signos),
            'marcadores': len(genomica), 'hallazgos': len(imagen)}


def _guardar_evidencias(cur, generadas, signos, genomica=(), imagen=()):
    """Documento de MongoDB (colección evidencias) para cada evidencia que viene de MongoDB:
    signo vital (la serie y las mediciones dentro de la ventana), variante (los marcadores del estudio que
    coinciden con la condición) o imagen (los hallazgos del estudio), además del valor que usó la regla."""
    cur.execute("""
        SELECT ev.id_evidencia, ev.id_recomendacion, ev.id_condicion, ev.id_serie, ev.id_estudio_genomico,
               ev.id_estudio_imagen, ev.mongo_doc_id, ev.valor_observado, ev.fecha_dato, ev.cumplida,
               cr.ventana_horas, cr.valor_codigo, vc.codigo AS variable, vc.fuente, s.mongo_serie_id,
               g.mongo_variantes_id, ei.mongo_metadatos_id, ei.uri_pacs, LOCALTIMESTAMP AS evaluado_en
        FROM evidencia ev
        JOIN condicion_regla cr ON ev.id_condicion = cr.id_condicion
        JOIN variable_clinica vc ON cr.id_variable = vc.id_variable
        LEFT JOIN serie_signos_ref s ON ev.id_serie = s.id_serie
        LEFT JOIN estudio_genomico g ON ev.id_estudio_genomico = g.id_estudio_genomico
        LEFT JOIN estudio_imagen ei ON ev.id_estudio_imagen = ei.id_estudio
        WHERE ev.id_recomendacion = ANY(%s) AND ev.mongo_doc_id IS NOT NULL
    """, (generadas,))
    docs = []
    for ev in cur.fetchall():
        hasta = ev['evaluado_en']  # mismo LOCALTIMESTAMP que usó el procedimiento (misma transacción)
        desde = hasta - timedelta(hours=ev['ventana_horas']) if ev['ventana_horas'] else None
        doc = {'_id': oid(ev['mongo_doc_id']), 'id_evidencia': ev['id_evidencia'],
               'id_recomendacion': ev['id_recomendacion'], 'id_condicion': ev['id_condicion'],
               'fuente': ev['fuente'], 'variable': ev['variable'],
               'ventana': {'horas': ev['ventana_horas'], 'desde': desde, 'hasta': hasta}, 'generado_en': hasta}
        if ev['id_serie']:
            datos = [{'t': datetime.fromisoformat(m['t']), 'v': m['v'], 'dispositivo': m['dispositivo']}
                     for m in signos if m['id_serie'] == ev['id_serie']]
            doc.update(id_serie=ev['id_serie'], mongo_serie_id=ev['mongo_serie_id'],
                       valor_usado={'t': ev['fecha_dato'], 'v': float(ev['valor_observado']), 'cumplida': ev['cumplida']},
                       datos=sorted((m for m in datos if desde is None or m['t'] >= desde), key=lambda m: m['t']))
        elif ev['id_estudio_genomico']:
            gen = (ev['valor_codigo'] or '').split(':')[0].upper()
            doc.update(id_estudio_genomico=ev['id_estudio_genomico'], mongo_variantes_id=ev['mongo_variantes_id'],
                       valor_usado={'t': ev['fecha_dato'], 'v': ev['valor_observado'], 'cumplida': ev['cumplida']},
                       datos=[m for m in genomica if m['id_estudio_genomico'] == ev['id_estudio_genomico']
                              and m['gen'] == gen])
        else:
            doc.update(id_estudio_imagen=ev['id_estudio_imagen'], mongo_metadatos_id=ev['mongo_metadatos_id'],
                       uri_pacs=ev['uri_pacs'],
                       valor_usado={'t': ev['fecha_dato'], 'v': ev['valor_observado'], 'cumplida': ev['cumplida']},
                       datos=[h for h in imagen if h['id_estudio'] == ev['id_estudio_imagen']])
        docs.append(doc)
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
