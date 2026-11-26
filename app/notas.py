"""
Transcripción de la consulta y nota clínica SOAP (db/09_notas_soap.sql).

Sin inteligencia artificial. El médico escribe o pega la transcripción de la conversación; PostgreSQL la divide en
frases y asigna cada una a S, O, A o P por palabras clave (fn_soap_clasificar). Esta capa completa cada sección
con los datos que ya están registrados en la consulta:

  S  motivo de consulta, frases subjetivas, antecedentes y alergias del paciente
  O  frases objetivas, último valor de cada signo vital (MongoDB), resultados e imagen de la consulta
  A  frases de análisis, diagnósticos CIE-10 y recomendaciones del copiloto con la decisión del médico
  P  frases de plan, prescripciones, estudios pendientes y acciones decididas sobre las recomendaciones

y la guarda como versión nueva (sp_guardar_nota_soap). El médico puede corregirla (otra versión) y firmarla
(sp_firmar_nota_soap); la firmada es definitiva.
"""
import psycopg
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from app.acceso import verificar_encuentro
from app.auth import login_required, tiene_rol
from app.consultas import (obtener_diagnosticos, obtener_encuentro, obtener_ordenes, obtener_prescripciones,
                           obtener_recomendaciones, puede_modificar)
from app.db import conectar, mensaje_error
from app.estudios import obtener_imagen
from app.signos import obtener_signos

bp = Blueprint('notas', __name__, url_prefix='/notas')

SECCIONES = [('subjetivo', 'S', 'Subjetivo'), ('objetivo', 'O', 'Objetivo'),
             ('analisis', 'A', 'Análisis'), ('plan', 'P', 'Plan')]
DECISION_TEXTO = {'aceptada': 'aceptada', 'modificada': 'modificada', 'rechazada': 'rechazada'}

# Transcripción ficticia para la demostración (botón «Usar ejemplo» de la pantalla)
EJEMPLO = """Médico: Buenos días, ¿qué la trae por aquí?
Paciente: Me falta el aire desde hace dos días y tengo tos con flema.
Paciente: Se me olvidó tomar la losartán toda la semana.
Médico: ¿Ha tenido fiebre?
Paciente: Sí, en la noche, y me siento muy cansada.
Médico: A la exploración se auscultan estertores en la base derecha, mucosas secas.
Médico: Impresión diagnóstica: probable neumonía adquirida en la comunidad e hipertensión descompensada.
Médico: Se indica oxígeno suplementario y se solicita radiografía de tórax.
Médico: Vamos a continuar la losartán y control en 48 horas; acudir a urgencias si hay signos de alarma."""


def num(v):
    return f"{float(v):,.2f}".rstrip('0').rstrip('.') if v is not None else '—'


def obtener_notas(cur, id_encuentro):
    cur.execute("""
        SELECT n.*, u.nombre || ' ' || u.apellido_paterno AS autor
        FROM nota_soap n JOIN usuario u USING (id_usuario)
        WHERE n.id_encuentro = %s ORDER BY n.version DESC
    """, (id_encuentro,))
    return cur.fetchall()


def clasificar(cur, transcripcion):
    if not (transcripcion or '').strip():
        return []
    cur.execute("SELECT * FROM fn_soap_clasificar(%s)", (transcripcion,))
    return cur.fetchall()


def construir_borrador(cur, enc, transcripcion):
    """Las cuatro secciones como texto: frases de la transcripción + datos registrados de la consulta."""
    id_encuentro, id_paciente = enc['id_encuentro'], enc['id_paciente']
    frases = clasificar(cur, transcripcion)
    de = {s: [f['frase'] for f in frases if f['seccion'] == s] for s in 'SOAP'}
    sec = {s: [] for s in 'SOAP'}

    # S ---------------------------------------------------------------
    sec['S'].append(f"Motivo de consulta: {enc['motivo']}")
    if de['S']:
        sec['S'].append("Refiere (transcripción):")
        sec['S'] += [f"- {t}" for t in de['S']]
    cur.execute("""
        SELECT COALESCE(c.descripcion, a.descripcion) AS texto, a.codigo_cie10, ta.nombre AS tipo, a.parentesco
        FROM antecedente a JOIN tipo_antecedente ta USING (id_tipo_antecedente)
        LEFT JOIN catalogo_cie10 c ON a.codigo_cie10 = c.codigo_cie10
        WHERE a.id_paciente = %s AND a.estado = 'activo' ORDER BY ta.nombre, texto
    """, (id_paciente,))
    antecedentes = cur.fetchall()
    if antecedentes:
        sec['S'].append("Antecedentes activos: " + "; ".join(
            f"{a['texto']}" + (f" ({a['codigo_cie10']})" if a['codigo_cie10'] else '')
            + (f", {a['parentesco']}" if a['parentesco'] else '') for a in antecedentes))
    cur.execute("""
        SELECT COALESCE(pa.nombre, al.sustancia_otra) AS sustancia, al.reaccion, al.severidad
        FROM alergia al LEFT JOIN principio_activo pa USING (id_principio_activo)
        WHERE al.id_paciente = %s ORDER BY al.severidad DESC
    """, (id_paciente,))
    alergias = cur.fetchall()
    sec['S'].append("Alergias: " + ("; ".join(
        f"{a['sustancia']} ({a['severidad']}{', ' + a['reaccion'] if a['reaccion'] else ''})" for a in alergias)
        if alergias else "niega alergias registradas"))

    # O ---------------------------------------------------------------
    sec['O'] += [f"- {t}" for t in de['O']]
    signos = obtener_signos(cur, id_encuentro=id_encuentro)
    if signos['tipos']:
        sec['O'].append("Signos vitales (última medición de la consulta):")
        for t in signos['tipos']:
            u = t['ultimo']
            estado = {'critico': ' (CRÍTICO)', 'fuera_rango': ' (fuera de rango)'}.get(u['estado'], '')
            sec['O'].append(f"- {t['nombre']}: {num(u['valor'])} {t['unidad_txt']}{estado}, {u['fecha']:%d/%m/%Y %H:%M}")
    elif signos['error']:
        sec['O'].append("Signos vitales: no disponibles (MongoDB no respondió).")
    ordenes = obtener_ordenes(cur, id_encuentro)
    resultados = [o for o in ordenes if o['id_resultado'] and o['tipo_prueba'] == 'laboratorio']
    if resultados:
        sec['O'].append("Resultados de laboratorio:")
        for o in resultados:
            valor = f"{num(o['valor_numerico'])} {o['unidad'] or ''}".strip() if o['valor_numerico'] is not None else (o['valor_texto'] or '')
            estado = {'critico': ' (CRÍTICO)', 'fuera_rango': ' (fuera de rango)'}.get(o['estado_resultado'], '')
            sec['O'].append(f"- {o['prueba']}: {valor}{estado}")
    for e in obtener_imagen(cur, id_encuentro=id_encuentro)['estudios']:
        hallazgos = ', '.join(f"{h['codigo']} {h['descripcion']}" for h in (e.get('metadatos') or {}).get('hallazgos', []))
        sec['O'].append(f"- {e['prueba']} ({e['fecha_estudio']:%d/%m/%Y}): {e['conclusion'] or 'sin conclusión'}"
                        + (f"; hallazgos: {hallazgos}" if hallazgos else ''))
    if not sec['O']:
        sec['O'].append("Sin mediciones ni estudios registrados en la consulta.")

    # A ---------------------------------------------------------------
    sec['A'] += [f"- {t}" for t in de['A']]
    for d in obtener_diagnosticos(cur, id_encuentro):
        sec['A'].append(f"- {d['codigo_cie10']} {d['descripcion']} ({d['tipo']}, {d['estado']})")
    recomendaciones = obtener_recomendaciones(cur, id_encuentro)
    if recomendaciones:
        sec['A'].append("Copiloto clínico (reglas):")
        for r in recomendaciones:
            decision = (f"{DECISION_TEXTO[r['decision']]} por {r['medico_decide']}: {r['justificacion']}"
                        if r['decision'] else "pendiente de decisión")
            sec['A'].append(f"- {r['regla']} v{r['numero_version']} ({r['prioridad_asignada']}): {r['texto_generado']} "
                            f"— {decision}")
    if not sec['A']:
        sec['A'].append("Sin diagnósticos registrados todavía.")

    # P ---------------------------------------------------------------
    sec['P'] += [f"- {t}" for t in de['P']]
    for x in obtener_prescripciones(cur, id_encuentro):
        sec['P'].append(f"- {x['nombre_comercial']} {x['dosis_txt']} {x['codigo_ucum']} {x['via'].lower()} "
                        f"cada {x['frecuencia_horas']} h" + (f" ({x['indicacion']})" if x.get('indicacion') else ''))
    pendientes = [o for o in ordenes if o['estado_detalle'] in ('pendiente', 'tomada') and not o['id_resultado']]
    if pendientes:
        sec['P'].append("Estudios solicitados pendientes: " + ", ".join(o['prueba'] for o in pendientes))
    for r in recomendaciones:
        if r['decision'] == 'modificada' and r['accion_final']:
            sec['P'].append(f"- {r['regla']}: {r['accion_final']}")
    if not sec['P']:
        sec['P'].append("Plan por definir.")

    return {campo: "\n".join(sec[letra]) for campo, letra, _ in SECCIONES}, frases


def puede_escribir(enc):
    return enc['estado'] != 'cancelado' and puede_modificar(enc)


def _guardar(cur, enc, transcripcion, secciones, origen):
    cur.execute("CALL sp_guardar_nota_soap(%s, %s, %s, %s, %s, %s, %s, %s, NULL, NULL)",
                (enc['id_encuentro'], session['id_usuario'], transcripcion, secciones['subjetivo'],
                 secciones['objetivo'], secciones['analisis'], secciones['plan'], origen))
    return cur.fetchone()


@bp.route('/consulta/<int:id_encuentro>')
@login_required
def nota(id_encuentro):
    verificar_encuentro(id_encuentro, 'nota')
    with conectar() as conn:
        with conn.cursor() as cur:
            enc = obtener_encuentro(cur, id_encuentro)
            notas = obtener_notas(cur, id_encuentro)
            elegida = request.args.get('version', type=int)
            actual = next((n for n in notas if n['version'] == elegida), notas[0] if notas else None)
            frases = clasificar(cur, actual['transcripcion']) if actual else []
    firmada = next((n for n in notas if n['estado'] == 'firmada'), None)
    # Se firma la última versión, solo el médico tratante
    puede_firmar = (bool(notas) and not firmada and actual is notas[0] and enc['estado'] != 'cancelado'
                    and tiene_rol('medico') and enc['id_medico'] == session['id_usuario'])
    return render_template('notas/nota.html', enc=enc, notas=notas, actual=actual, firmada=firmada, frases=frases,
                           SECCIONES=SECCIONES, EJEMPLO=EJEMPLO, editable=puede_escribir(enc) and not firmada,
                           puede_firmar=puede_firmar)


@bp.route('/consulta/<int:id_encuentro>/generar', methods=['POST'])
@login_required
def generar(id_encuentro):
    verificar_encuentro(id_encuentro, 'edicion')
    transcripcion = request.form.get('transcripcion', '').strip()
    if len(transcripcion) < 10:
        flash("Escriba o pegue la transcripción de la consulta (mínimo 10 caracteres).", "error")
        return redirect(url_for('notas.nota', id_encuentro=id_encuentro))
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                enc = obtener_encuentro(cur, id_encuentro)
                if not puede_escribir(enc):
                    abort(403)
                secciones, frases = construir_borrador(cur, enc, transcripcion)
                fila = _guardar(cur, enc, transcripcion, secciones, 'generada')
        usadas = sum(1 for f in frases if f['seccion'])
        flash(f"Borrador generado (versión {fila['p_version']}): {usadas} de {len(frases)} frases de la transcripción "
              "clasificadas y completado con los datos de la consulta. Revíselo antes de firmar.", "success")
    except psycopg.Error as e:
        flash(f"No se generó la nota: {mensaje_error(e)}", "error")
    return redirect(url_for('notas.nota', id_encuentro=id_encuentro))


@bp.route('/consulta/<int:id_encuentro>/guardar', methods=['POST'])
@login_required
def guardar(id_encuentro):
    verificar_encuentro(id_encuentro, 'edicion')
    secciones = {campo: request.form.get(campo, '').strip() for campo, _, _ in SECCIONES}
    vacias = [nombre for campo, _, nombre in SECCIONES if len(secciones[campo]) < 3]
    if vacias:
        flash(f"Complete las secciones: {', '.join(vacias)}.", "error")
        return redirect(url_for('notas.nota', id_encuentro=id_encuentro))
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                enc = obtener_encuentro(cur, id_encuentro)
                if not puede_escribir(enc):
                    abort(403)
                notas = obtener_notas(cur, id_encuentro)
                anterior = notas[0] if notas else None
                if anterior and all(anterior[c] == secciones[c] for c, _, _ in SECCIONES):
                    flash("La nota no cambió; no se guardó otra versión.", "warning")
                    return redirect(url_for('notas.nota', id_encuentro=id_encuentro))
                fila = _guardar(cur, enc, anterior['transcripcion'] if anterior else None, secciones, 'editada')
        flash(f"Nota guardada como versión {fila['p_version']}.", "success")
    except psycopg.Error as e:
        flash(f"No se guardó la nota: {mensaje_error(e)}", "error")
    return redirect(url_for('notas.nota', id_encuentro=id_encuentro))


@bp.route('/<int:id_nota>/firmar', methods=['POST'])
@login_required
def firmar(id_nota):
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id_encuentro, version FROM nota_soap WHERE id_nota = %s", (id_nota,))
            fila = cur.fetchone()
    if not fila:
        abort(404)
    verificar_encuentro(fila['id_encuentro'], 'edicion')
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                cur.execute("CALL sp_firmar_nota_soap(%s, %s)", (id_nota, session['id_usuario']))
        flash(f"Nota firmada (versión {fila['version']}). Ya no admite cambios.", "success")
    except psycopg.errors.InsufficientPrivilege as e:
        flash(mensaje_error(e), "error")
    except psycopg.Error as e:
        flash(f"No se firmó la nota: {mensaje_error(e)}", "error")
    return redirect(url_for('notas.nota', id_encuentro=fila['id_encuentro']))


@bp.route('/consulta/<int:id_encuentro>/pdf')
@login_required
def pdf(id_encuentro):
    from app import pdf as documentos
    verificar_encuentro(id_encuentro, 'nota')
    with conectar() as conn:
        with conn.cursor() as cur:
            enc = obtener_encuentro(cur, id_encuentro)
            notas = obtener_notas(cur, id_encuentro)
    version = request.args.get('version', type=int)
    nota = next((n for n in notas if n['version'] == version), None) if version else \
        next((n for n in notas if n['estado'] == 'firmada'), notas[0] if notas else None)
    if not nota:
        abort(404)
    return documentos.respuesta(documentos.nota_soap(enc, nota),
                                f"nota_soap_consulta_{id_encuentro}_v{nota['version']}.pdf")
