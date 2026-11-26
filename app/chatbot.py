"""
Asistente conversacional por reglas (chatbot "tonto"): sigue el flujo guardado en PostgreSQL.

* chatbot_nodo / chatbot_opcion (db/08_chatbot.sql) definen los mensajes y a dónde lleva cada opción.
* El texto libre se interpreta en la base con fn_chatbot_siguiente (palabras clave sin acentos); un
  número elige la opción con ese número; lo que no se reconoce recibe «No entendí» y las mismas opciones.
* Algunos nodos tienen una acción: una consulta de solo lectura que se hace aquí, limitada a los pacientes
  del usuario (app/acceso.py) y registrada en la bitácora de accesos. El asistente no registra datos
  clínicos, no diagnostica y no decide: solo muestra datos y enlaces.
* Cada mensaje queda en chatbot_mensaje (usuario, nodo, entrada y si se reconoció).

Las opciones que se muestran se guardan en la sesión: el navegador solo manda el número de la opción, así
que no puede pedir datos de otro paciente cambiando un id.
"""
from datetime import date

from flask import Blueprint, current_app, jsonify, request, session, url_for
from pymongo.errors import PyMongoError

from app.acceso import puede_ver_paciente
from app.auth import login_required
from app.db import conectar
from app.mongo import mongo, oid

bp = Blueprint('asistente', __name__, url_prefix='/asistente')

PRIORIDAD = {'baja': 'baja', 'media': 'media', 'alta': 'alta', 'critica': 'crítica'}
ESTADO = {'normal': 'normal', 'fuera_rango': 'fuera de rango', 'critico': 'CRÍTICO', 'sin_rango': 'sin rango'}


def texto(t, enlace=None, url=None):
    m = {'texto': t}
    if enlace and url:
        m['enlace'] = {'texto': enlace, 'url': url}
    return m


# ---------------------------------------------------------------------------------------------
# Acciones: cada una recibe el cursor y el estado de la conversación y devuelve
# (mensajes, opciones dinámicas). Las opciones dinámicas llevan a otro nodo con un parámetro.
# ---------------------------------------------------------------------------------------------
def _mis_consultas(cur, estado):
    cur.execute("""SELECT id_encuentro, paciente, tipo, fecha_inicio, recomendaciones_pendientes
                   FROM vw_pacientes_consultas_pendientes WHERE id_medico = %s
                   ORDER BY fecha_inicio DESC LIMIT 10""", (session['id_usuario'],))
    filas = cur.fetchall()
    if not filas:
        return [texto('No tiene consultas abiertas.')], []
    opciones = [{'texto': f"{f['paciente']} · consulta #{f['id_encuentro']}"
                          + (f" · {f['recomendaciones_pendientes']} pendiente(s)" if f['recomendaciones_pendientes'] else ''),
                 'ir': 'paciente', 'param': f['id_encuentro']} for f in filas]
    return [], opciones


def _encuentro(cur, estado):
    """Consulta del contexto, si el usuario puede ver a su paciente (el acceso queda en la bitácora)."""
    if not estado.get('encuentro'):
        return None
    cur.execute("""SELECT e.*, p.nombre || ' ' || p.apellido_paterno AS paciente, p.sexo,
                          EXTRACT(YEAR FROM age(p.fecha_nacimiento))::INT AS edad
                   FROM encuentro e JOIN paciente p ON e.id_paciente = p.id_paciente WHERE e.id_encuentro = %s""",
                (estado['encuentro'],))
    enc = cur.fetchone()
    if not enc or not puede_ver_paciente(enc['id_paciente'], 'consulta', enc['id_encuentro']):
        return None
    return enc


SIN_PACIENTE = [texto('Primero elija un paciente de sus consultas abiertas.')]


def _paciente(cur, estado):
    enc = _encuentro(cur, estado)
    if not enc:
        return SIN_PACIENTE, []
    return [texto(f"{enc['paciente']}, {enc['edad']} años · consulta #{enc['id_encuentro']} ({enc['tipo']}, {enc['estado']}).\n"
                  f"Motivo: {enc['motivo']}", 'Abrir la consulta',
                  url_for('consultas.detalle', id_encuentro=enc['id_encuentro']))], []


def _paciente_resumen(cur, estado):
    enc = _encuentro(cur, estado)
    if not enc:
        return SIN_PACIENTE, []
    cur.execute("""SELECT COALESCE(c.descripcion, a.descripcion) AS d FROM antecedente a
                   LEFT JOIN catalogo_cie10 c ON a.codigo_cie10 = c.codigo_cie10
                   WHERE a.id_paciente = %s AND a.estado = 'activo'""", (enc['id_paciente'],))
    antecedentes = [r['d'] for r in cur.fetchall()]
    cur.execute("""SELECT COALESCE(pa.nombre, a.sustancia_otra) || ' (' || a.severidad || ')' AS d FROM alergia a
                   LEFT JOIN principio_activo pa ON a.id_principio_activo = pa.id_principio_activo
                   WHERE a.id_paciente = %s""", (enc['id_paciente'],))
    alergias = [r['d'] for r in cur.fetchall()]
    cur.execute("""SELECT DISTINCT m.nombre_comercial AS d FROM prescripcion pr
                   JOIN encuentro e ON pr.id_encuentro = e.id_encuentro JOIN medicamento m ON pr.id_medicamento = m.id_medicamento
                   WHERE e.id_paciente = %s AND (pr.fecha_fin IS NULL OR pr.fecha_fin >= CURRENT_DATE)""", (enc['id_paciente'],))
    medicacion = [r['d'] for r in cur.fetchall()]
    cur.execute("""SELECT d.codigo_cie10 || ' ' || c.descripcion || ' (' || d.estado || ')' AS d FROM diagnostico d
                   JOIN catalogo_cie10 c ON d.codigo_cie10 = c.codigo_cie10 WHERE d.id_encuentro = %s""",
                (enc['id_encuentro'],))
    diagnosticos = [r['d'] for r in cur.fetchall()]
    lista = lambda xs: ', '.join(xs) if xs else 'ninguno'
    return [texto(f"Antecedentes activos: {lista(antecedentes)}.\nAlergias: {lista(alergias)}.\n"
                  f"Medicación vigente: {lista(medicacion)}.\nDiagnósticos de esta consulta: {lista(diagnosticos)}.",
                  'Ver el expediente completo', url_for('pacientes.detalle', id_paciente=enc['id_paciente']))], []


def _paciente_signos(cur, estado):
    from app.signos import obtener_signos
    enc = _encuentro(cur, estado)
    if not enc:
        return SIN_PACIENTE, []
    signos = obtener_signos(cur, id_encuentro=enc['id_encuentro'])
    if signos['error']:
        return [texto(signos['error'])], []
    if not signos['tipos']:
        return [texto('Esta consulta no tiene signos vitales registrados.')], []
    lineas = [f"{t['nombre']}: {t['ultimo']['valor']:g} {t['unidad_txt']} ({ESTADO[t['ultimo']['estado']]}) · "
              f"{t['ultimo']['fecha']:%d/%m %H:%M}" for t in signos['tipos']]
    return [texto('\n'.join(lineas), 'Ver gráficas', url_for('consultas.detalle', id_encuentro=enc['id_encuentro']) + '#signos')], []


def _paciente_laboratorio(cur, estado):
    enc = _encuentro(cur, estado)
    if not enc:
        return SIN_PACIENTE, []
    cur.execute("""SELECT prueba, valor_numerico, valor_texto, unidad, estado_resultado, fecha_resultado
                   FROM vw_resultados_laboratorio
                   WHERE id_paciente = %s AND id_resultado IS NOT NULL AND tipo_prueba = 'laboratorio'
                   ORDER BY fecha_resultado DESC LIMIT 6""", (enc['id_paciente'],))
    filas = cur.fetchall()
    if not filas:
        return [texto('El paciente no tiene resultados de laboratorio.')], []
    lineas = [f"{r['prueba']}: {float(r['valor_numerico']):g} {r['unidad'] or ''} ({ESTADO.get(r['estado_resultado'], '—')})"
              f" · {r['fecha_resultado']:%d/%m/%Y}" if r['valor_numerico'] is not None else f"{r['prueba']}: {r['valor_texto']}"
              for r in filas]
    return [texto('\n'.join(lineas))], []


def _paciente_estudios(cur, estado):
    from app.motor import genomica_de_paciente, hallazgos_de_paciente
    enc = _encuentro(cur, estado)
    if not enc:
        return SIN_PACIENTE, []
    try:
        genomica = genomica_de_paciente(cur, enc['id_paciente'])
        hallazgos = hallazgos_de_paciente(cur, enc['id_paciente'])
    except PyMongoError as e:
        current_app.logger.error("MongoDB no disponible en el asistente: %s", e)
        return [texto('No se pudo leer MongoDB en este momento.')], []
    riesgo = [f"{m['gen']} {m['marcador']}" + (f" ({m['descripcion']})" if m.get('descripcion') else '')
              for m in genomica if m['relevancia'] == 'riesgo']
    lineas = [f"Genómica: {len(genomica)} marcador(es); de riesgo: {', '.join(riesgo) if riesgo else 'ninguno'}.",
              'Hallazgos de imagen: ' + (', '.join(f"{h['codigo']} {h['descripcion']}" for h in hallazgos)
                                         if hallazgos else 'ninguno codificado.')]
    return [texto('\n'.join(lineas), 'Ver en el expediente',
                  url_for('pacientes.detalle', id_paciente=enc['id_paciente']) + '#genomica')], []


def _recomendaciones(cur, filtro, params):
    cur.execute(f"""
        SELECT r.id_recomendacion, r.id_encuentro, r.prioridad_asignada, r.texto_generado, rc.codigo,
               p.nombre || ' ' || p.apellido_paterno AS paciente, dm.tipo AS decision
        FROM recomendacion r
        JOIN version_regla vr ON r.id_version_regla = vr.id_version_regla
        JOIN regla_clinica rc ON vr.id_regla = rc.id_regla
        JOIN encuentro e ON r.id_encuentro = e.id_encuentro
        JOIN paciente p ON e.id_paciente = p.id_paciente
        LEFT JOIN decision_medica dm ON r.id_recomendacion = dm.id_recomendacion
        WHERE {filtro}
        ORDER BY array_position(ARRAY['critica', 'alta', 'media', 'baja'], r.prioridad_asignada::TEXT), r.fecha_hora DESC
        LIMIT 10""", params)
    return cur.fetchall()


def _paciente_recomendaciones(cur, estado):
    enc = _encuentro(cur, estado)
    if not enc:
        return SIN_PACIENTE, []
    recs = _recomendaciones(cur, "r.id_encuentro = %s", (enc['id_encuentro'],))
    if not recs:
        return [texto('El copiloto no ha generado recomendaciones en esta consulta.')], []
    lineas = [f"#{r['id_recomendacion']} {r['codigo']} · prioridad {PRIORIDAD[r['prioridad_asignada']]} · "
              f"{r['decision'] or 'pendiente'}" for r in recs]
    opciones = [{'texto': f"Explicar #{r['id_recomendacion']} {r['codigo']}", 'ir': 'explicar', 'param': r['id_recomendacion']}
                for r in recs if not r['decision']]
    return [texto('\n'.join(lineas))], opciones


def _mis_pendientes(cur, estado):
    recs = _recomendaciones(cur, "e.id_medico = %s AND e.estado = 'abierto' AND dm.id_decision IS NULL",
                            (session['id_usuario'],))
    if not recs:
        return [texto('No tiene recomendaciones pendientes en sus consultas abiertas.')], []
    opciones = [{'texto': f"#{r['id_recomendacion']} {r['codigo']} · {r['paciente']} · {PRIORIDAD[r['prioridad_asignada']]}",
                 'ir': 'explicar', 'param': r['id_recomendacion']} for r in recs]
    return [texto(f"Tiene {len(recs)} pendiente(s), de mayor a menor prioridad. Elija una para ver su explicación:")], opciones


def _explicar(cur, estado):
    id_rec = estado.get('recomendacion')
    cur.execute("""SELECT r.*, e.id_paciente, rc.codigo, vr.numero_version FROM recomendacion r
                   JOIN encuentro e ON r.id_encuentro = e.id_encuentro
                   JOIN version_regla vr ON r.id_version_regla = vr.id_version_regla
                   JOIN regla_clinica rc ON vr.id_regla = rc.id_regla WHERE r.id_recomendacion = %s""", (id_rec,))
    rec = cur.fetchone()
    if not rec or not puede_ver_paciente(rec['id_paciente'], 'recomendacion', rec['id_encuentro']):
        return [texto('No hay una recomendación seleccionada.')], []
    mensajes = [texto(f"#{rec['id_recomendacion']} {rec['codigo']} v{rec['numero_version']} · prioridad "
                      f"{PRIORIDAD[rec['prioridad_asignada']]}\n{rec['texto_generado']}")]
    try:
        exp = mongo().explicaciones.find_one({'_id': oid(rec['mongo_explicacion_id'])}, {'razonamiento': 1}) \
            if rec['mongo_explicacion_id'] else None
    except PyMongoError:
        exp = None
    if exp:
        mensajes.append(texto('\n'.join(p.strip() for p in exp['razonamiento'])))
    mensajes.append(texto('Para aceptarla, modificarla o rechazarla ábrala; la decisión es suya.', 'Abrir la recomendación',
                          url_for('consultas.recomendacion', id_recomendacion=rec['id_recomendacion'])))
    return mensajes, []


def _mi_concordancia(cur, estado):
    cur.execute("""SELECT * FROM fn_indicadores_concordancia('2000-01-01', %s, %s) WHERE dimension = 'total'""",
                (date.today(), session['id_usuario']))
    t = cur.fetchone()
    if not t or not t['recomendaciones']:
        return [texto('Todavía no hay recomendaciones en sus consultas.')], []
    conc = f"{t['concordancia']} %" if t['concordancia'] is not None else '—'
    return [texto(f"Recomendaciones: {t['recomendaciones']} ({t['decididas']} decididas, {t['pendientes']} pendientes).\n"
                  f"Aceptadas {t['aceptadas']} · modificadas {t['modificadas']} · rechazadas {t['rechazadas']}.\n"
                  f"Concordancia: {conc} (aceptadas + ½ modificadas, sobre las decididas).")], []


ACCIONES = {'mis_consultas': _mis_consultas, 'paciente': _paciente, 'paciente_resumen': _paciente_resumen,
            'paciente_signos': _paciente_signos, 'paciente_laboratorio': _paciente_laboratorio,
            'paciente_estudios': _paciente_estudios, 'paciente_recomendaciones': _paciente_recomendaciones,
            'mis_pendientes': _mis_pendientes, 'explicar': _explicar, 'mi_concordancia': _mi_concordancia}


# ---------------------------------------------------------------------------------------------
# Conversación
# ---------------------------------------------------------------------------------------------
def mostrar_nodo(cur, clave, estado):
    """Mensajes y opciones del nodo: su texto, lo que devuelva su acción y sus opciones fijas."""
    cur.execute("SELECT * FROM chatbot_nodo WHERE clave = %s", (clave,))
    nodo = cur.fetchone()
    cur.execute("SELECT texto, destino FROM chatbot_opcion WHERE clave_nodo = %s ORDER BY orden", (clave,))
    fijas = [{'texto': o['texto'], 'ir': o['destino']} for o in cur.fetchall()]
    mensajes, dinamicas = [texto(nodo['mensaje'])], []
    if nodo['accion'] in ACCIONES:
        extra, dinamicas = ACCIONES[nodo['accion']](cur, estado)
        mensajes += extra
    return mensajes, dinamicas + fijas


@bp.route('/mensaje', methods=['POST'])
@login_required
def mensaje():
    estado = dict(session.get('chat') or {'nodo': 'inicio', 'opciones': []})
    origen = estado['nodo']
    entrada, destino, param = None, None, None

    if request.form.get('reiniciar'):
        estado, entrada, destino = {'nodo': 'inicio', 'opciones': []}, '(abrir asistente)', 'inicio'
    elif request.form.get('opcion', '').isdigit():
        i = int(request.form['opcion'])
        if 0 <= i < len(estado['opciones']):
            elegida = estado['opciones'][i]
            entrada, destino, param = elegida['texto'], elegida['ir'], elegida.get('param')
    else:
        entrada = request.form.get('texto', '').strip()[:300]
        if entrada.isdigit() and 1 <= int(entrada) <= len(estado['opciones']):
            elegida = estado['opciones'][int(entrada) - 1]
            destino, param = elegida['ir'], elegida.get('param')

    with conectar() as conn:
        with conn.cursor() as cur:
            if destino is None and entrada:
                cur.execute("SELECT fn_chatbot_siguiente(%s, %s) AS d", (estado['nodo'], entrada))
                destino = cur.fetchone()['d']
            if destino is None:
                # No reconocido: se queda en el mismo nodo y vuelve a ofrecer sus opciones
                mensajes = [texto(f"No entendí «{entrada}». Elija una opción o escriba una palabra clave "
                                  "(escriba «menú» para volver al inicio)." if entrada else "Escriba algo o elija una opción.")]
                opciones = estado['opciones']
            else:
                if destino == 'paciente' and param:
                    estado['encuentro'] = param
                if destino == 'explicar' and param:
                    estado['recomendacion'] = param
                estado['nodo'] = destino
                mensajes, opciones = mostrar_nodo(cur, destino, estado)
            cur.execute("""INSERT INTO chatbot_mensaje (id_usuario, nodo_origen, entrada, nodo_destino, reconocido)
                           VALUES (%s, %s, %s, %s, %s)""",
                        (session['id_usuario'], origen, entrada or '(vacío)', destino,
                         destino is not None))

    estado['opciones'] = opciones
    session['chat'] = estado
    return jsonify({'mensajes': mensajes, 'opciones': [o['texto'] for o in opciones],
                    'entendido': destino is not None})
