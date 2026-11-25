"""
Explicación de cada recomendación del copiloto (colección explicaciones de MongoDB).

La explicación se arma con lo que ya está en PostgreSQL: la versión de la regla, su árbol de grupos
(AND / OR / AL_MENOS) y condiciones, y las filas de evidencia de la recomendación (valor observado,
si la condición se cumplió y de qué registro salió el dato). El documento guarda además el texto del
razonamiento paso a paso, para que la explicación se conserve aunque la regla cambie de versión.
"""
from datetime import datetime
from decimal import Decimal

from bson import ObjectId
from pymongo.errors import PyMongoError

from app.mongo import mongo, oid

AVISO = ("Recomendación simulada con fines académicos, generada por reglas configurables. "
         "No es un diagnóstico: la decisión clínica final corresponde siempre al médico tratante.")

# Fuentes de variable_clinica.fuente como se leen en pantalla
FUENTES = {'laboratorio': 'laboratorio', 'signo_vital': 'signo vital', 'diagnostico': 'diagnóstico',
           'antecedente': 'antecedente', 'medicamento': 'medicamento', 'alergia': 'alergia',
           'variante': 'variante genómica', 'imagen': 'imagen'}

OPERADORES = {'lt': '<', 'le': '≤', 'gt': '>', 'ge': '≥', 'eq': '=', 'entre': 'entre',
              'fuera_rango': 'fuera del rango de referencia', 'critico': 'en rango crítico',
              'existe': 'existe', 'no_existe': 'no existe'}

# Columna de evidencia -> tabla de origen del dato
ORIGENES = [('id_resultado', 'resultado'), ('id_diagnostico', 'diagnostico'), ('id_antecedente', 'antecedente'),
            ('id_alergia', 'alergia'), ('id_prescripcion', 'prescripcion'), ('id_estudio_imagen', 'estudio_imagen'),
            ('id_estudio_genomico', 'estudio_genomico'), ('id_serie', 'serie_signos_ref')]


# Códigos UCUM -> texto (mismo criterio que app/signos.py:UNIDAD_TEXTO)
UNIDADES = {'mm[Hg]': 'mmHg', 'Cel': '°C', 'kg/m2': 'kg/m²'}


def _u(codigo):
    return UNIDADES.get(codigo, codigo) or ''


def _texto_umbral(c):
    if c['simbolo'] == 'entre':
        return f"{float(c['valor_numerico']):g} y {float(c['valor_numerico_2']):g} {_u(c['unidad_umbral'])}".strip()
    if c['valor_numerico'] is not None:
        return f"{float(c['valor_numerico']):g} {_u(c['unidad_umbral'])}".strip()
    return c['valor_codigo'] or ''


def construir_explicacion(cur, id_recomendacion, origen):
    """Documento de explicación de una recomendación ya guardada en PostgreSQL (sin _id)."""
    cur.execute("""
        SELECT r.id_recomendacion, r.id_encuentro, e.id_paciente, r.prioridad_asignada, r.texto_generado, r.fecha_hora,
               vr.id_version_regla, vr.numero_version, vr.estado AS estado_version, vr.tipo_accion, vr.prioridad_base,
               rc.id_regla, rc.codigo, rc.nombre, pt.codigo AS protocolo, vp.version AS version_protocolo,
               pa.nombre AS farmaco_objetivo
        FROM recomendacion r
        JOIN encuentro e ON r.id_encuentro = e.id_encuentro
        JOIN version_regla vr ON r.id_version_regla = vr.id_version_regla
        JOIN regla_clinica rc ON vr.id_regla = rc.id_regla
        JOIN version_protocolo vp ON vr.id_version_protocolo = vp.id_version_protocolo
        JOIN protocolo pt ON vp.id_protocolo = pt.id_protocolo
        LEFT JOIN principio_activo pa ON vr.id_pa_objetivo = pa.id_principio_activo
        WHERE r.id_recomendacion = %s
    """, (id_recomendacion,))
    rec = cur.fetchone()
    if rec is None:
        raise ValueError(f"La recomendación {id_recomendacion} no existe.")

    cur.execute("""
        SELECT id_grupo, id_grupo_padre, operador_logico, min_cumplidas, orden
        FROM grupo_condicion WHERE id_version_regla = %s ORDER BY orden, id_grupo
    """, (rec['id_version_regla'],))
    grupos = cur.fetchall()

    cur.execute("""
        SELECT cr.id_condicion, cr.id_grupo, cr.orden, vc.codigo AS variable, vc.nombre AS variable_nombre, vc.fuente,
               op.simbolo, cr.valor_numerico, cr.valor_numerico_2, cr.valor_codigo, cr.ventana_horas,
               uu.codigo_ucum AS unidad_umbral
        FROM condicion_regla cr
        JOIN grupo_condicion g ON cr.id_grupo = g.id_grupo
        JOIN variable_clinica vc ON cr.id_variable = vc.id_variable
        JOIN operador op ON cr.id_operador = op.id_operador
        LEFT JOIN unidad uu ON cr.id_unidad = uu.id_unidad
        WHERE g.id_version_regla = %s ORDER BY cr.id_grupo, cr.orden
    """, (rec['id_version_regla'],))
    condiciones = cur.fetchall()

    # Estado del dato usado (normal, fuera de rango, crítico) con las mismas funciones que usa el motor
    cur.execute("""
        SELECT ev.*, u.codigo_ucum AS unidad,
               CASE WHEN ev.id_resultado IS NOT NULL THEN fn_estado_resultado(ev.id_resultado)
                    WHEN ev.id_serie IS NOT NULL THEN fn_estado_signo(s.id_tipo_signo, ev.valor_observado::NUMERIC)
               END AS estado_dato
        FROM evidencia ev
        LEFT JOIN unidad u ON ev.id_unidad = u.id_unidad
        LEFT JOIN serie_signos_ref s ON ev.id_serie = s.id_serie
        WHERE ev.id_recomendacion = %s
    """, (id_recomendacion,))
    evidencia = {ev['id_condicion']: ev for ev in cur.fetchall()}

    # Condiciones con su evidencia
    por_grupo = {}
    for c in condiciones:
        ev = evidencia.get(c['id_condicion'])
        origen_dato = None
        if ev:
            for col, tabla in ORIGENES:
                if ev[col] is not None:
                    origen_dato = {'tabla': tabla, 'id': ev[col]}
                    break
        por_grupo.setdefault(c['id_grupo'], []).append({
            'id_condicion': c['id_condicion'], 'variable': c['variable'], 'variable_nombre': c['variable_nombre'],
            'fuente': c['fuente'], 'operador': c['simbolo'], 'umbral': _texto_umbral(c),
            'ventana_horas': c['ventana_horas'],
            'valor_observado': ev['valor_observado'] if ev else None, 'unidad': ev['unidad'] if ev else None,
            'fecha_dato': ev['fecha_dato'] if ev else None, 'cumplida': bool(ev and ev['cumplida']),
            'estado_dato': ev['estado_dato'] if ev else None,
            'id_evidencia': ev['id_evidencia'] if ev else None, 'origen_dato': origen_dato,
            'mongo_doc_id': ev['mongo_doc_id'] if ev else None,
        })

    # Evaluación del árbol de grupos con los resultados guardados en evidencia
    hijos = {}
    for g in grupos:
        hijos.setdefault(g['id_grupo_padre'], []).append(g)

    def evaluar(g):
        conds = por_grupo.get(g['id_grupo'], [])
        subgrupos = [evaluar(h) for h in hijos.get(g['id_grupo'], [])]
        valores = [c['cumplida'] for c in conds] + [s['cumplido'] for s in subgrupos]
        cumplidos = sum(valores)
        if g['operador_logico'] == 'AND':
            ok = bool(valores) and all(valores)
        elif g['operador_logico'] == 'OR':
            ok = any(valores)
        else:
            ok = cumplidos >= (g['min_cumplidas'] or 1)
        return {'id_grupo': g['id_grupo'], 'operador': g['operador_logico'], 'min_cumplidas': g['min_cumplidas'],
                'cumplido': ok, 'cumplidos': cumplidos, 'total': len(valores),
                'condiciones': conds, 'subgrupos': subgrupos}

    logica = [evaluar(g) for g in hijos.get(None, [])]

    # Razonamiento en texto, paso a paso
    pasos = [f"Regla {rec['codigo']} v{rec['numero_version']} «{rec['nombre']}» (protocolo {rec['protocolo']} "
             f"versión {rec['version_protocolo']}); acción: {rec['tipo_accion']}"
             + (f" sobre {rec['farmaco_objetivo']}" if rec['farmaco_objetivo'] else '') + "."]

    def describir(nodo, nivel):
        for c in nodo['condiciones']:
            marca = '✓' if c['cumplida'] else ('✗' if c['valor_observado'] is not None else '—')
            dato = (f"valor observado {c['valor_observado']} {_u(c['unidad'])}".strip()
                    if c['valor_observado'] is not None else 'sin dato disponible')
            regla = f"{c['variable_nombre']} {OPERADORES.get(c['operador'], c['operador'])} {c['umbral']}".strip()
            ventana = f", últimas {c['ventana_horas']} h" if c['ventana_horas'] else ''
            fecha = f", {c['fecha_dato']:%d/%m/%Y %H:%M}" if c['fecha_dato'] else ''
            critico = ' — valor CRÍTICO' if c['estado_dato'] == 'critico' else ''
            pasos.append(f"{'  ' * nivel}{marca} {regla}: {dato}{critico} ({FUENTES.get(c['fuente'], c['fuente'])}{fecha}{ventana}).")
        for s in nodo['subgrupos']:
            describir(s, nivel + 1)
        requisito = {'AND': 'todas', 'OR': 'al menos una'}.get(nodo['operador'], f"al menos {nodo['min_cumplidas']}")
        pasos.append(f"{'  ' * nivel}Grupo {nodo['operador']}: se cumplen {nodo['cumplidos']} de {nodo['total']} "
                     f"(se requiere {requisito}) → {'se cumple' if nodo['cumplido'] else 'no se cumple'}.")

    for nodo in logica:
        describir(nodo, 0)

    # Motivo de la prioridad: el motor sube un nivel si algún dato que cumplió está en rango crítico
    criticos = [c['variable_nombre'] for conds in por_grupo.values() for c in conds
                if c['cumplida'] and c['estado_dato'] == 'critico']
    if rec['prioridad_asignada'] == rec['prioridad_base']:
        motivo = 'prioridad base de la regla'
    elif criticos:
        motivo = (f"elevada desde la prioridad base «{rec['prioridad_base']}» porque "
                  f"{', '.join(criticos)} está en rango crítico")
    else:
        motivo = f"ajustada desde la prioridad base «{rec['prioridad_base']}»"
    pasos.append(f"Prioridad asignada: {rec['prioridad_asignada']} ({motivo}).")
    pasos.append("La sugerencia queda pendiente de la decisión del médico tratante.")

    return {
        'id_recomendacion': rec['id_recomendacion'], 'id_encuentro': rec['id_encuentro'],
        'id_paciente': rec['id_paciente'], 'origen': origen,
        'regla': {'id_regla': rec['id_regla'], 'codigo': rec['codigo'], 'nombre': rec['nombre'],
                  'id_version_regla': rec['id_version_regla'], 'numero_version': rec['numero_version'],
                  'estado_version': rec['estado_version'], 'tipo_accion': rec['tipo_accion'],
                  'farmaco_objetivo': rec['farmaco_objetivo'],
                  'protocolo': {'codigo': rec['protocolo'], 'version': rec['version_protocolo']}},
        'prioridad': {'base': rec['prioridad_base'], 'asignada': rec['prioridad_asignada'], 'motivo': motivo},
        'texto': rec['texto_generado'], 'logica': _bson(logica), 'razonamiento': pasos, 'aviso': AVISO,
        'generado_en': rec['fecha_hora'],
    }


def _bson(valor):
    # Decimal no es un tipo BSON nativo: los números de PostgreSQL se guardan como double
    if isinstance(valor, dict):
        return {k: _bson(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_bson(v) for v in valor]
    if isinstance(valor, Decimal):
        return float(valor)
    return valor


def guardar_explicacion(cur, id_recomendacion, origen='motor', _id=None, extra=None):
    """Escribe la explicación en MongoDB y su ObjectId en recomendacion.mongo_explicacion_id.
    Se llama dentro de la transacción de PostgreSQL: si MongoDB falla, la excepción la revierte."""
    doc = construir_explicacion(cur, id_recomendacion, origen)
    doc.update(extra or {})
    doc['_id'] = _id or ObjectId()
    doc['guardado_en'] = datetime.now()
    # Si se rehace (p. ej. subió la prioridad), la versión anterior se conserva en 'historial'
    anterior = mongo().explicaciones.find_one({'_id': doc['_id']}) if _id else None
    if anterior:
        doc['origen'] = anterior['origen']
        doc['historial'] = anterior.get('historial', []) + [{
            'guardado_en': anterior.get('guardado_en'), 'prioridad': anterior['prioridad'],
            'razonamiento': anterior['razonamiento'], 'disparador': anterior.get('disparador')}]
    mongo().explicaciones.replace_one({'_id': doc['_id']}, doc, upsert=True)
    cur.execute("UPDATE recomendacion SET mongo_explicacion_id = %s WHERE id_recomendacion = %s",
                (str(doc['_id']), id_recomendacion))
    return doc['_id']


def explicaciones_de(recomendaciones):
    """{id_recomendacion: documento} de las recomendaciones que tienen explicación. Vacío si MongoDB no responde."""
    ids = [oid(r.get('mongo_explicacion_id')) for r in recomendaciones if r.get('mongo_explicacion_id')]
    if not ids:
        return {}
    try:
        return {d['id_recomendacion']: d for d in mongo().explicaciones.find(
            {'_id': {'$in': ids}}, {'razonamiento': 1, 'aviso': 1, 'origen': 1, 'id_recomendacion': 1})}
    except PyMongoError:
        return {}
