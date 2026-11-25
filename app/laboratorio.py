import psycopg
from flask import Blueprint, abort, render_template, request, redirect, url_for, flash, session
from app.db import conectar, mensaje_error
from app import motor
from app.auth import login_required
from app.acceso import filtro_pacientes, verificar_paciente

# Mismo prefijo que la ruta /lab que existía en main.py
bp = Blueprint('laboratorio', __name__, url_prefix='/lab')

ESTADO_RESULTADO = {'normal': 'Normal', 'fuera_rango': 'Fuera de rango', 'critico': 'Crítico', 'sin_rango': 'Sin rango'}

@bp.route('/')
@login_required
def inicio():
    q = request.args.get('q', '').strip()
    estado = request.args.get('estado', '')
    pagina = request.args.get("pagina", 1, type=int)
    tam = 15
    offset = (pagina - 1) * tam

    # Resultados interpretados con la vista vw_resultados_laboratorio (db/views.sql)
    # Un médico ve solo los resultados y pendientes de sus pacientes (app/acceso.py)
    filtro, params = filtro_pacientes('vw_resultados_laboratorio.id_paciente')
    sql = "SELECT * FROM vw_resultados_laboratorio WHERE id_resultado IS NOT NULL" + filtro
    if q:
        sql += " AND (paciente ILIKE %s OR prueba ILIKE %s)"
        params.extend([f"%{q}%", f"%{q}%"])
    if estado:
        sql += " AND estado_resultado = %s"
        params.append(estado)

    with conectar() as conn:
        with conn.cursor() as cur:
            filtro_pend, params_pend = filtro_pacientes('vw_resultados_laboratorio.id_paciente')
            cur.execute(
                "SELECT * FROM vw_resultados_laboratorio"
                " WHERE estado_detalle IN ('pendiente', 'tomada') AND estado_encuentro = 'abierto'"
                " AND tipo_prueba = 'laboratorio'" + filtro_pend +
                " ORDER BY prioridad = 'urgente' DESC, fecha_orden", params_pend
            )
            pendientes = cur.fetchall()

            cur.execute(f"SELECT COUNT(*) FROM ({sql}) AS c_tbl", params)
            total = cur.fetchone()['count']

            sql += " ORDER BY fecha_resultado DESC LIMIT %s OFFSET %s"
            params.extend([tam, offset])
            cur.execute(sql, params)
            resultados = cur.fetchall()

    return render_template('laboratorio/inicio.html', pendientes=pendientes, resultados=resultados,
                           q=q, estado=estado, estados=ESTADO_RESULTADO, total=total, pagina=pagina, tam=tam)

@bp.route('/<int:id_detalle>/capturar', methods=['POST'])
@login_required
def capturar(id_detalle):
    texto_numero = request.form.get('valor_numerico', '').strip().replace(',', '.')
    valor_texto = request.form.get('valor_texto', '').strip() or None
    if not texto_numero:
        flash("Capture el valor numérico del resultado.", "error")
        return redirect(url_for('laboratorio.inicio'))
    try:
        valor_numerico = float(texto_numero)
        if valor_numerico != valor_numerico or valor_numerico in (float('inf'), float('-inf')):
            raise ValueError
    except ValueError:
        flash(f"«{texto_numero}» no es un número válido.", "error")
        return redirect(url_for('laboratorio.inicio'))
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id_paciente, id_encuentro FROM vw_resultados_laboratorio WHERE id_detalle = %s", (id_detalle,))
            origen = cur.fetchone()
    if not origen:
        abort(404)
    verificar_paciente(origen['id_paciente'], 'laboratorio', origen['id_encuentro'])
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                # El procedimiento valida (tipo, orden, duplicado, plausibilidad) y devuelve el estado del resultado
                cur.execute("CALL sp_registrar_resultado_laboratorio(%s, %s::numeric, %s, %s, NULL, NULL)",
                            (id_detalle, valor_numerico, valor_texto, session['id_usuario']))
                cur.execute("SELECT * FROM vw_resultados_laboratorio WHERE id_detalle = %s", (id_detalle,))
                res = cur.fetchone()
        estado_txt = ESTADO_RESULTADO.get(res['estado_resultado'], res['estado_resultado'])
        flash(f"Resultado registrado: {res['prueba']} {float(res['valor_numerico']):g} {res['unidad'] or ''} "
              f"({estado_txt.lower()}).", 'success' if res['estado_resultado'] == 'normal' else 'warning')
    except psycopg.Error as e:
        flash(f"Error al registrar el resultado: {mensaje_error(e)}", "error")
        return redirect(url_for('laboratorio.inicio'))

    # Con el resultado ya guardado, el copiloto evalúa las reglas activas de la consulta
    valor = f"{float(res['valor_numerico']):g} {res['unidad'] or ''}".strip() if res['valor_numerico'] is not None else res['valor_texto']
    estado = ESTADO_RESULTADO.get(res['estado_resultado'], res['estado_resultado']).lower()
    destino = motor.evaluar_tras_captura(res['id_encuentro'], {
        'tipo': 'laboratorio', 'id_resultado': res['id_resultado'], 'id_usuario': session['id_usuario'],
        'fecha': res['fecha_resultado'], 'estado': res['estado_resultado'],
        'descripcion': f"{res['prueba']} {valor} ({estado}) capturado el {res['fecha_resultado']:%d/%m/%Y %H:%M}"})
    return redirect(destino or url_for('laboratorio.inicio'))
