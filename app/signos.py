"""
Signos vitales: captura desde la consulta y lectura de las series para las gráficas.

PostgreSQL (serie_signos_ref) sabe qué series existen, de qué consulta y tipo de signo son y en qué periodo;
MongoDB (series_signos) guarda las mediciones. sp_registrar_signo_vital valida la captura y la transacción
de PostgreSQL solo se confirma después de escribir la medición en MongoDB.
"""
import calendar
from datetime import datetime

import psycopg
from bson import ObjectId
from flask import Blueprint, current_app, flash, redirect, request, session, url_for
from pymongo.errors import PyMongoError

from app import motor
from app.auth import login_required
from app.db import conectar, mensaje_error
from app.mongo import mongo, oid

bp = Blueprint('signos', __name__, url_prefix='/signos')

# Orden en que se muestran (los que no aparecen van al final)
ORDEN = ['SPO2', 'FC', 'FR', 'PAS', 'PAD', 'TEMP', 'GLUCAP', 'PESO', 'TALLA', 'IMC']
# Códigos UCUM del catálogo de unidades -> texto para la pantalla
UNIDAD_TEXTO = {'mm[Hg]': 'mmHg', 'Cel': '°C', '/min': '/min', 'kg/m2': 'kg/m²', '%': '%'}


def tipos_signo(cur):
    cur.execute("""
        SELECT t.id_tipo_signo, t.codigo, t.nombre, u.codigo_ucum AS unidad,
               t.ref_min, t.ref_max, t.critico_min, t.critico_max
        FROM tipo_signo_vital t JOIN unidad u ON t.id_unidad = u.id_unidad
    """)
    tipos = cur.fetchall()
    for t in tipos:
        t['unidad_txt'] = UNIDAD_TEXTO.get(t['unidad'], t['unidad'])
    return sorted(tipos, key=lambda t: ORDEN.index(t['codigo']) if t['codigo'] in ORDEN else 99)


def estado_valor(t, v):
    # Mismo criterio que sp_registrar_signo_vital
    if (t['critico_min'] is not None and v < t['critico_min']) or (t['critico_max'] is not None and v > t['critico_max']):
        return 'critico'
    if v < t['ref_min'] or v > t['ref_max']:
        return 'fuera_rango'
    return 'normal'


def obtener_signos(cur, id_encuentro=None, id_paciente=None):
    """Series de una consulta o de todo el historial de un paciente, agrupadas por tipo de signo.

    Devuelve {'tipos': [...], 'faltantes': n, 'error': None|texto}. Cada tipo trae sus rangos,
    los puntos [(fecha, valor, id_encuentro)] ordenados y la última medición con su estado.
    Si MongoDB no responde, la página sigue funcionando y 'error' explica qué pasó."""
    filtro, valor = ("s.id_encuentro = %s", id_encuentro) if id_encuentro else ("e.id_paciente = %s", id_paciente)
    cur.execute(f"""
        SELECT s.id_serie, s.mongo_serie_id, s.id_encuentro, s.id_tipo_signo, s.dispositivo
        FROM serie_signos_ref s JOIN encuentro e ON s.id_encuentro = e.id_encuentro
        WHERE {filtro}
    """, (valor,))
    refs = cur.fetchall()
    tipos = {t['id_tipo_signo']: dict(t, puntos=[], ultimo=None) for t in tipos_signo(cur)}
    resultado = {'tipos': [], 'faltantes': 0, 'error': None, 'series': len(refs)}
    if not refs:
        return resultado

    ids = {oid(r['mongo_serie_id']): r for r in refs}
    try:
        docs = {d['_id']: d for d in mongo().series_signos.find({'_id': {'$in': list(ids)}},
                                                               {'mediciones.t': 1, 'mediciones.v': 1,
                                                                'mediciones.dispositivo': 1, 'dispositivo': 1})}
    except PyMongoError as e:
        current_app.logger.error("MongoDB no disponible al leer signos vitales: %s", e)
        resultado['error'] = 'No se pudo leer MongoDB; los signos vitales no están disponibles en este momento.'
        return resultado

    for _id, ref in ids.items():
        doc = docs.get(_id)
        if doc is None:
            resultado['faltantes'] += 1  # referencia en PostgreSQL sin documento en MongoDB
            continue
        t = tipos[ref['id_tipo_signo']]
        # Mediciones anteriores a este campo: se usa el dispositivo de la serie
        t['puntos'].extend((m['t'], m['v'], ref['id_encuentro'], m.get('dispositivo') or doc.get('dispositivo'))
                           for m in doc.get('mediciones', []))

    for t in tipos.values():
        if not t['puntos']:
            continue
        t['puntos'].sort(key=lambda p: p[0])
        fecha, v = t['puntos'][-1][:2]
        t['ultimo'] = {'fecha': fecha, 'valor': v, 'estado': estado_valor(t, v)}
        resultado['tipos'].append(t)
    return resultado


def datos_grafica(signos):
    # Estructura serializable para static/js/signos.js. Las fechas son hora local sin zona (igual que en
    # PostgreSQL): se mandan como si fueran UTC y Highcharts, que trabaja en UTC, muestra la misma hora.
    return [{
        'codigo': t['codigo'], 'nombre': t['nombre'], 'unidad': t['unidad_txt'],
        'ref': [float(t['ref_min']), float(t['ref_max'])],
        'critico': [float(t['critico_min']) if t['critico_min'] is not None else None,
                    float(t['critico_max']) if t['critico_max'] is not None else None],
        'puntos': [[calendar.timegm(f.timetuple()) * 1000, v, enc, disp] for f, v, enc, disp in t['puntos']],
    } for t in signos['tipos']]


@bp.route('/consulta/<int:id_encuentro>/registrar', methods=['POST'])
@login_required
def registrar(id_encuentro):
    from app.consultas import validar_modificable  # aquí para evitar la importación circular con consultas.py
    volver = redirect(url_for('consultas.detalle', id_encuentro=id_encuentro) + '#signos')
    id_tipo = request.form.get('id_tipo_signo', type=int)
    valor_txt = request.form.get('valor', '').strip().replace(',', '.')
    fecha_txt = request.form.get('fecha', '').strip()
    dispositivo = request.form.get('dispositivo', '').strip()[:80] or None

    try:
        valor = float(valor_txt)
    except ValueError:
        flash("Capture un valor numérico.", "error")
        return volver
    try:
        fecha = datetime.fromisoformat(fecha_txt).replace(second=0, microsecond=0) if fecha_txt else None
    except ValueError:
        flash("La fecha y hora no son válidas.", "error")
        return volver
    if not id_tipo:
        flash("Seleccione el signo vital.", "error")
        return volver

    nueva = ObjectId()
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                if not validar_modificable(cur, id_encuentro):
                    return volver
                cur.execute("CALL sp_registrar_signo_vital(%s, %s, %s::numeric, %s::timestamp, %s, %s, NULL, NULL, NULL)",
                            (id_encuentro, id_tipo, valor, fecha, dispositivo, str(nueva)))
                r = cur.fetchone()
                cur.execute("""
                    SELECT s.fecha_fin, s.dispositivo, e.id_paciente, t.codigo, t.nombre, u.codigo_ucum
                    FROM serie_signos_ref s
                    JOIN encuentro e ON s.id_encuentro = e.id_encuentro
                    JOIN tipo_signo_vital t ON s.id_tipo_signo = t.id_tipo_signo
                    JOIN unidad u ON t.id_unidad = u.id_unidad
                    WHERE s.id_serie = %s
                """, (r['p_id_serie'],))
                info = cur.fetchone()
                if fecha is None:  # la misma hora que usó el procedimiento (misma transacción)
                    fecha = cur.execute("SELECT date_trunc('second', LOCALTIMESTAMP) AS f").fetchone()['f']

                # Dentro de la transacción: si MongoDB falla, la excepción revierte también PostgreSQL
                mongo().series_signos.update_one(
                    {'_id': oid(r['p_mongo_serie_id'])},
                    {'$setOnInsert': {'id_serie': r['p_id_serie'], 'id_encuentro': id_encuentro,
                                      'id_paciente': info['id_paciente'], 'id_tipo_signo': id_tipo,
                                      'codigo': info['codigo'], 'nombre': info['nombre'], 'unidad': info['codigo_ucum']},
                     # Dispositivo principal de la serie: el mismo que quedó en serie_signos_ref
                     '$set': {'dispositivo': info['dispositivo']},
                     # Cada medición guarda el dispositivo con el que se tomó
                     '$push': {'mediciones': {'$each': [{'t': fecha, 'v': valor, 'dispositivo': dispositivo,
                                                         'origen': 'captura', 'id_usuario': session['id_usuario'],
                                                         'registrado_en': datetime.now()}],
                                              '$sort': {'t': 1}}},
                     '$min': {'fecha_inicio': fecha},
                     '$max': {'fecha_fin': fecha}},
                    upsert=True,
                )
        estado = {'normal': 'normal', 'fuera_rango': 'fuera de rango', 'critico': 'CRÍTICO'}[r['p_estado_valor']]
        unidad = UNIDAD_TEXTO.get(info['codigo_ucum'], info['codigo_ucum'])
        flash(f"{info['nombre']}: {valor:g} {unidad} registrado ({estado}).",
              'warning' if r['p_estado_valor'] != 'normal' else 'success')
    except psycopg.Error as e:
        flash(f"No se registró el signo vital: {mensaje_error(e)}", "error")
        return volver
    except PyMongoError as e:
        current_app.logger.error("MongoDB no disponible al registrar signo vital: %s", e)
        flash("No se registró el signo vital: MongoDB no está disponible.", "error")
        return volver

    # Con el dato ya guardado, el copiloto evalúa las reglas activas de la consulta
    destino = motor.evaluar_tras_captura(id_encuentro, {
        'tipo': 'signo_vital', 'id_serie': r['p_id_serie'], 'mongo_serie_id': r['p_mongo_serie_id'],
        'id_usuario': session['id_usuario'], 'valor': valor, 'fecha': fecha, 'estado': r['p_estado_valor'],
        'descripcion': f"{info['nombre']} {valor:g} {unidad} ({estado}) registrado el {fecha:%d/%m/%Y %H:%M}"
                       + (f" con {dispositivo}" if dispositivo else '')})
    return redirect(destino) if destino else volver
