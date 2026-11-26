"""
Estudios de imagen y genómicos: registro desde la consulta y lectura para el expediente.

PostgreSQL guarda la referencia verificable (estudio_imagen.uri_pacs, estudio_genomico con su orden y
paciente) y el ObjectId del documento; MongoDB guarda los metadatos tipo DICOM (metadatos_imagen) o las
variantes (variantes_genomicas), cuya estructura cambia según el tipo de estudio. Los procedimientos
validan y Flask escribe en MongoDB antes de confirmar la transacción de PostgreSQL.
"""
import uuid
from datetime import date, datetime

import psycopg
from bson import ObjectId
from flask import Blueprint, current_app, flash, redirect, request, session, url_for
from pymongo.errors import PyMongoError

from app.auth import login_required
from app.db import conectar, mensaje_error
from app.mongo import mongo, oid

bp = Blueprint('estudios', __name__, url_prefix='/estudios')

REGION = {'Radiografía de tórax': 'Tórax', 'Tomografía de cráneo': 'Cráneo', 'Ultrasonido abdominal': 'Abdomen'}
TIPO_GENOMICO = {'farmacogenomica': 'Farmacogenómica', 'panel': 'Panel de genes', 'exoma': 'Exoma', 'genoma': 'Genoma'}
LABORATORIO_FICTICIO = 'GenómicaSim · laboratorio ficticio'
RELEVANCIAS = ('riesgo', 'normal', 'incierta')


# ---------------------------------------------------------------------------------------------
# Genómica para el motor de reglas: cada documento (con estructura distinta según el tipo de estudio)
# se reduce a una lista de marcadores {gen, marcador, genotipo, descripcion, relevancia}
# ---------------------------------------------------------------------------------------------
def relevancia_marcador(m):
    """'riesgo', 'normal' o 'incierta'. Usa el campo explícito si existe; si no, la clasificación ACMG,
    el diplotipo (*1/*1 es el de función normal) o el fenotipo reportado."""
    if m.get('relevancia') in RELEVANCIAS:
        return m['relevancia']
    acmg = (m.get('clasificacion_acmg') or '').lower()
    if acmg:
        if 'patogénica' in acmg and 'no patogénica' not in acmg:
            return 'riesgo'
        return 'normal' if 'benigna' in acmg else 'incierta'
    if m.get('diplotipo'):
        return 'normal' if m['diplotipo'].replace(' ', '') == '*1/*1' else 'riesgo'
    texto = ' '.join(str(m.get(k) or '') for k in ('fenotipo', 'interpretacion')).lower()
    if any(p in texto for p in ('habitual', 'normal', 'sin efecto')):
        return 'normal'
    if any(p in texto for p in ('intermedi', 'lento', 'pobre', 'alta', 'reducid', 'riesgo', 'patog', 'sensibilidad')):
        return 'riesgo'
    return 'incierta'


def marcadores(doc):
    """Marcadores normalizados de un documento de variantes_genomicas."""
    salida = []
    for d in doc.get('diplotipos') or []:
        salida.append({'gen': d.get('gen', '').upper(), 'marcador': d.get('diplotipo', ''), 'genotipo': d.get('diplotipo'),
                       'descripcion': d.get('fenotipo'), 'relevancia': relevancia_marcador(d)})
    for v in doc.get('variantes') or []:
        marcador = ' '.join(x for x in (v.get('hgvs_c'), v.get('hgvs_p'), v.get('rsid')) if x) or 'variante'
        salida.append({'gen': (v.get('gen') or '').upper(), 'marcador': marcador,
                       'genotipo': v.get('genotipo') or v.get('cigosidad'),
                       'descripcion': v.get('clasificacion_acmg') or v.get('fenotipo') or v.get('interpretacion'),
                       'relevancia': relevancia_marcador(v)})
    return salida


def hallazgos_catalogo(cur):
    """Códigos CIE-10 de hallazgos anormales en diagnóstico por imagen (db/07_multimodal.sql)."""
    cur.execute("SELECT codigo_cie10, descripcion FROM catalogo_cie10 WHERE codigo_cie10 ~ '^R9[0-4]' ORDER BY 1")
    return cur.fetchall()


# ---------------------------------------------------------------------------------------------
# Lectura (expediente y consulta)
# ---------------------------------------------------------------------------------------------
def _documentos(coleccion, ids):
    """{ObjectId: documento} de MongoDB, o None si MongoDB no responde."""
    ids = [i for i in ids if i]
    if not ids:
        return {}
    try:
        return {d['_id']: d for d in mongo()[coleccion].find({'_id': {'$in': ids}})}
    except PyMongoError as e:
        current_app.logger.error("MongoDB no disponible al leer %s: %s", coleccion, e)
        return None


def obtener_imagen(cur, id_paciente=None, id_encuentro=None):
    filtro, valor = ("o.id_encuentro = %s", id_encuentro) if id_encuentro else ("e.id_paciente = %s", id_paciente)
    cur.execute(f"""
        SELECT ei.*, pr.nombre AS prueba, pr.modalidad, o.id_encuentro, d.id_orden
        FROM estudio_imagen ei
        JOIN detalle_orden d ON ei.id_detalle = d.id_detalle
        JOIN prueba pr ON d.id_prueba = pr.id_prueba
        JOIN orden_medica o ON d.id_orden = o.id_orden
        JOIN encuentro e ON o.id_encuentro = e.id_encuentro
        WHERE {filtro} ORDER BY ei.fecha_estudio DESC
    """, (valor,))
    estudios = cur.fetchall()
    docs = _documentos('metadatos_imagen', [oid(e['mongo_metadatos_id']) for e in estudios])
    for e in estudios:
        e['metadatos'] = docs.get(oid(e['mongo_metadatos_id'])) if docs is not None else None
        # Referencia verificable: el documento existe, es de este estudio y apunta al mismo PACS
        e['verificado'] = bool(e['metadatos'] and e['metadatos'].get('id_estudio') == e['id_estudio']
                               and e['metadatos'].get('uri_pacs') == e['uri_pacs'])
    return {'estudios': estudios, 'error': docs is None}


def obtener_genomica(cur, id_paciente):
    cur.execute("""
        SELECT g.*, o.id_encuentro FROM estudio_genomico g
        LEFT JOIN detalle_orden d ON g.id_detalle = d.id_detalle
        LEFT JOIN orden_medica o ON d.id_orden = o.id_orden
        WHERE g.id_paciente = %s ORDER BY g.fecha_estudio DESC
    """, (id_paciente,))
    estudios = cur.fetchall()
    docs = _documentos('variantes_genomicas', [oid(e['mongo_variantes_id']) for e in estudios])
    for e in estudios:
        e['documento'] = docs.get(oid(e['mongo_variantes_id'])) if docs is not None else None
        e['marcadores'] = marcadores(e['documento']) if e['documento'] else []
        e['verificado'] = bool(e['documento'] and e['documento'].get('id_estudio_genomico') == e['id_estudio_genomico'])
    return {'estudios': estudios, 'error': docs is None}


# ---------------------------------------------------------------------------------------------
# Registro
# ---------------------------------------------------------------------------------------------
def _consulta_del_detalle(cur, id_detalle):
    cur.execute("""
        SELECT o.id_encuentro, e.id_paciente, pr.nombre AS prueba, pr.modalidad, pr.codigo_loinc
        FROM detalle_orden d JOIN orden_medica o ON d.id_orden = o.id_orden
        JOIN encuentro e ON o.id_encuentro = e.id_encuentro JOIN prueba pr ON d.id_prueba = pr.id_prueba
        WHERE d.id_detalle = %s
    """, (id_detalle,))
    return cur.fetchone()


@bp.route('/imagen/<int:id_detalle>', methods=['POST'])
@login_required
def registrar_imagen(id_detalle):
    from app.consultas import validar_modificable
    f = request.form
    try:
        fecha = datetime.fromisoformat(f['fecha']) if f.get('fecha') else None
    except ValueError:
        fecha = 'invalida'
    with conectar() as conn:
        with conn.cursor() as cur:
            info = _consulta_del_detalle(cur, id_detalle)
    if not info:
        flash("La prueba ordenada no existe.", "error")
        return redirect(url_for('consultas.lista'))
    volver = redirect(url_for('consultas.detalle', id_encuentro=info['id_encuentro']) + '#ordenes')
    if fecha == 'invalida':
        flash("La fecha del estudio no es válida.", "error")
        return volver

    series = [s.strip() for s in f.get('series', '').split(',') if s.strip()] or ['Serie 1']
    codigos = [c.strip().upper() for c in f.getlist('hallazgos') if c.strip()]
    imagenes = max(1, min(f.get('imagenes', 1, type=int) or 1, 5000))
    _id = ObjectId()
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                if not validar_modificable(cur, info['id_encuentro']):
                    return volver
                cur.execute("CALL sp_registrar_estudio_imagen(%s, %s, %s, %s, %s, NULL)",
                            (id_detalle, f.get('uri_pacs', '').strip(), f.get('conclusion'), fecha, str(_id)))
                id_estudio = cur.fetchone()['p_id_estudio']
                cur.execute("SELECT fecha_estudio, uri_pacs FROM estudio_imagen WHERE id_estudio = %s", (id_estudio,))
                est = cur.fetchone()
                # Hallazgos codificados con el catálogo CIE-10 (los usa el motor: fuente 'imagen')
                hallazgos = []
                if codigos:
                    cur.execute("SELECT codigo_cie10, descripcion FROM catalogo_cie10 WHERE codigo_cie10 = ANY(%s)",
                                (codigos,))
                    hallazgos = [{'codigo': h['codigo_cie10'], 'descripcion': h['descripcion']} for h in cur.fetchall()]
                    if len(hallazgos) != len(set(codigos)):
                        raise psycopg.DataError("Hay códigos de hallazgo que no están en el catálogo CIE-10.")
                uid = f"2.25.{uuid.uuid4().int}"  # Study Instance UID con el formato DICOM 2.25.<UUID>
                por_serie = max(1, imagenes // len(series))
                mongo().metadatos_imagen.insert_one({
                    '_id': _id, 'id_estudio': id_estudio, 'id_paciente': info['id_paciente'],
                    'id_encuentro': info['id_encuentro'], 'id_detalle': id_detalle,
                    'modalidad': info['modalidad'], 'prueba': info['prueba'], 'codigo_loinc': info['codigo_loinc'],
                    'region': REGION.get(info['prueba'], info['prueba']), 'uri_pacs': est['uri_pacs'],
                    'study_instance_uid': uid, 'fecha_estudio': est['fecha_estudio'],
                    'equipo': {'nombre': f.get('equipo', '').strip() or 'Sin especificar'},
                    'series': [{'numero': i + 1, 'descripcion': s, 'imagenes': por_serie,
                                'series_instance_uid': f"{uid}.{i + 1}"} for i, s in enumerate(series)],
                    'total_imagenes': por_serie * len(series), 'conclusion': f.get('conclusion', '').strip() or None,
                    'hallazgos': hallazgos,
                    'registrado_por': session['id_usuario'], 'registrado_en': datetime.now(),
                })
        flash(f"Estudio registrado: {info['prueba']} (referencia {est['uri_pacs']})"
              + (f", hallazgos: {', '.join(h['codigo'] for h in hallazgos)}." if hallazgos else "."), "success")
    except psycopg.Error as e:
        flash(f"No se registró el estudio: {mensaje_error(e)}", "error")
    except PyMongoError as e:
        current_app.logger.error("MongoDB no disponible al registrar estudio de imagen: %s", e)
        flash("No se registró el estudio: MongoDB no está disponible.", "error")
    return volver


def leer_variantes(texto):
    """Una variante por renglón: GEN | variante (HGVS o rsID) | genotipo o cigosidad | interpretación | relevancia.
    La relevancia (riesgo, normal o incierta) es opcional; si falta se deduce de la interpretación."""
    variantes, errores = [], []
    for n, linea in enumerate(texto.splitlines(), 1):
        if not linea.strip():
            continue
        partes = [p.strip() for p in linea.split('|')]
        if len(partes) < 3 or not partes[0] or not partes[1] or not partes[2]:
            errores.append(f"renglón {n}: use «GEN | variante | genotipo | interpretación»")
            continue
        v = {'gen': partes[0].upper(), 'genotipo': partes[2]}
        v['rsid' if partes[1].lower().startswith('rs') else 'hgvs_c'] = partes[1]
        if len(partes) > 3 and partes[3]:
            v['interpretacion'] = partes[3]
        if len(partes) > 4 and partes[4]:
            if partes[4].lower() not in RELEVANCIAS:
                errores.append(f"renglón {n}: la relevancia debe ser riesgo, normal o incierta")
                continue
            v['relevancia'] = partes[4].lower()
        v['relevancia'] = relevancia_marcador(v)
        variantes.append(v)
    return variantes, errores


@bp.route('/genomica/<int:id_detalle>', methods=['POST'])
@login_required
def registrar_genomica(id_detalle):
    from app.consultas import validar_modificable
    f = request.form
    with conectar() as conn:
        with conn.cursor() as cur:
            info = _consulta_del_detalle(cur, id_detalle)
    if not info:
        flash("La prueba ordenada no existe.", "error")
        return redirect(url_for('consultas.lista'))
    volver = redirect(url_for('consultas.detalle', id_encuentro=info['id_encuentro']) + '#ordenes')

    variantes, errores = leer_variantes(f.get('variantes', ''))
    if errores or not variantes:
        flash("Revise las variantes: " + ('; '.join(errores) if errores else 'capture al menos una.'), "error")
        return volver
    try:
        fecha = date.fromisoformat(f['fecha']) if f.get('fecha') else date.today()
    except ValueError:
        flash("La fecha del estudio no es válida.", "error")
        return volver

    _id = ObjectId()
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                if not validar_modificable(cur, info['id_encuentro']):
                    return volver
                tipo = f.get('tipo_estudio')
                cur.execute("CALL sp_registrar_estudio_genomico(%s, %s, %s, %s, %s, NULL)",
                            (id_detalle, f.get('laboratorio', ''), tipo, fecha, str(_id)))
                id_estudio = cur.fetchone()['p_id_estudio_genomico']
                mongo().variantes_genomicas.insert_one({
                    '_id': _id, 'id_estudio_genomico': id_estudio, 'id_paciente': info['id_paciente'],
                    'id_encuentro': info['id_encuentro'], 'id_detalle': id_detalle, 'tipo_estudio': tipo,
                    'referencia_genoma': 'GRCh38', 'laboratorio': f.get('laboratorio', '').strip(),
                    'fecha_estudio': datetime.combine(fecha, datetime.min.time()),
                    'metodo': f.get('metodo', '').strip() or None, 'variantes': variantes,
                    'interpretacion': f.get('interpretacion', '').strip() or None, 'sintetico': True,
                    'registrado_por': session['id_usuario'], 'registrado_en': datetime.now(),
                })
        flash(f"Estudio genómico registrado con {len(variantes)} variante(s) (datos sintéticos).", "success")
    except psycopg.Error as e:
        flash(f"No se registró el estudio genómico: {mensaje_error(e)}", "error")
    except PyMongoError as e:
        current_app.logger.error("MongoDB no disponible al registrar estudio genómico: %s", e)
        flash("No se registró el estudio genómico: MongoDB no está disponible.", "error")
    return volver
