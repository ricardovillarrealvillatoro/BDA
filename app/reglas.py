"""
Editor de reglas clínicas del copiloto.

Toda la lógica vive en PostgreSQL (db/procedimientos.sql y db/funciones.sql): crear la regla o una versión
nueva, armar grupos y condiciones, validar (fn_validar_version_regla), activar y desactivar. Una versión
publicada es inmutable; se edita solo el borrador.

"Probar" arma un paciente y una consulta ficticios con los valores que escribe el usuario, ejecuta el motor
(sp_evaluar_reglas_encuentro) y muestra qué recomendaciones saldrían. Todo ocurre dentro de una transacción
con ROLLBACK forzado: no queda nada en PostgreSQL y no se escribe en MongoDB.
"""
import random
from datetime import date

import psycopg
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from psycopg.types.json import Jsonb

from app.auth import login_required
from app.db import conectar, mensaje_error
from app.explicaciones import OPERADORES, construir_explicacion

bp = Blueprint('reglas', __name__, url_prefix='/reglas')

ESTADO_VERSION = {'borrador': 'Borrador', 'activa': 'Activa', 'en_revision': 'En revisión', 'retirada': 'Retirada'}
TIPO_ACCION = {'alerta': 'Alerta', 'revision': 'Revisión', 'sugerir': 'Sugerir fármaco', 'evitar': 'Evitar fármaco'}
PRIORIDADES = ['baja', 'media', 'alta', 'critica']
OPERADOR_LOGICO = {'AND': 'Todas (AND)', 'OR': 'Al menos una (OR)', 'AL_MENOS': 'Al menos N (AL_MENOS)'}


# ---------------------------------------------------------------------------------------------
# Lecturas
# ---------------------------------------------------------------------------------------------
def catalogos(cur):
    cur.execute("""
        SELECT vc.id_variable, vc.codigo, vc.nombre, vc.fuente, vc.tipo_valor,
               COALESCE(up.codigo_ucum, us.codigo_ucum) AS unidad, COALESCE(up.magnitud, us.magnitud) AS magnitud
        FROM variable_clinica vc
        LEFT JOIN prueba p ON vc.id_prueba = p.id_prueba LEFT JOIN unidad up ON p.id_unidad = up.id_unidad
        LEFT JOIN tipo_signo_vital t ON vc.id_tipo_signo = t.id_tipo_signo LEFT JOIN unidad us ON t.id_unidad = us.id_unidad
        ORDER BY vc.fuente, vc.nombre
    """)
    variables = cur.fetchall()
    cur.execute("SELECT id_operador, simbolo, nombre, aridad FROM operador ORDER BY id_operador")
    operadores = cur.fetchall()
    cur.execute("SELECT id_unidad, codigo_ucum, magnitud FROM unidad ORDER BY magnitud, codigo_ucum")
    unidades = cur.fetchall()
    cur.execute("""
        SELECT vp.id_version_protocolo, p.codigo, p.nombre, vp.version
        FROM version_protocolo vp JOIN protocolo p ON vp.id_protocolo = p.id_protocolo
        WHERE vp.vigente_hasta IS NULL OR vp.vigente_hasta >= CURRENT_DATE
        ORDER BY p.codigo, vp.version
    """)
    protocolos = cur.fetchall()
    cur.execute("SELECT id_principio_activo, codigo_atc, nombre FROM principio_activo ORDER BY nombre")
    principios = cur.fetchall()
    return {'variables': variables, 'operadores': operadores, 'unidades': unidades,
            'protocolos': protocolos, 'principios': principios}


def obtener_version(cur, id_version_regla):
    """Encabezado de la versión, su árbol de grupos y condiciones y los problemas de validación."""
    cur.execute("""
        SELECT vr.*, rc.codigo, rc.nombre, rc.descripcion, pt.codigo AS protocolo, vp.version AS version_protocolo,
               pa.nombre AS farmaco_objetivo, u.nombre || ' ' || u.apellido_paterno AS autor,
               (SELECT count(*) FROM recomendacion r WHERE r.id_version_regla = vr.id_version_regla) AS recomendaciones
        FROM version_regla vr
        JOIN regla_clinica rc ON vr.id_regla = rc.id_regla
        JOIN version_protocolo vp ON vr.id_version_protocolo = vp.id_version_protocolo
        JOIN protocolo pt ON vp.id_protocolo = pt.id_protocolo
        LEFT JOIN principio_activo pa ON vr.id_pa_objetivo = pa.id_principio_activo
        JOIN usuario u ON vr.id_autor = u.id_usuario
        WHERE vr.id_version_regla = %s
    """, (id_version_regla,))
    version = cur.fetchone()
    if not version:
        abort(404)
    cur.execute("SELECT * FROM grupo_condicion WHERE id_version_regla = %s ORDER BY orden, id_grupo",
                (id_version_regla,))
    grupos = cur.fetchall()
    cur.execute("""
        SELECT c.*, vc.codigo AS variable, vc.nombre AS variable_nombre, vc.fuente, op.simbolo AS operador,
               u.codigo_ucum AS unidad
        FROM condicion_regla c
        JOIN grupo_condicion g ON c.id_grupo = g.id_grupo
        JOIN variable_clinica vc ON c.id_variable = vc.id_variable
        JOIN operador op ON c.id_operador = op.id_operador
        LEFT JOIN unidad u ON c.id_unidad = u.id_unidad
        WHERE g.id_version_regla = %s ORDER BY c.orden
    """, (id_version_regla,))
    condiciones = cur.fetchall()
    for g in grupos:
        g['condiciones'] = [c for c in condiciones if c['id_grupo'] == g['id_grupo']]
        g['subgrupos'] = [h for h in grupos if h['id_grupo_padre'] == g['id_grupo']]
    version['raices'] = [g for g in grupos if g['id_grupo_padre'] is None]
    version['grupos'] = grupos
    version['condiciones'] = condiciones
    cur.execute("SELECT problema FROM fn_validar_version_regla(%s)", (id_version_regla,))
    version['problemas'] = [r['problema'] for r in cur.fetchall()]
    return version


def texto_condicion(c):
    umbral = ''
    if c['valor_numerico'] is not None:
        umbral = f"{float(c['valor_numerico']):g}"
        if c['valor_numerico_2'] is not None:
            umbral += f" y {float(c['valor_numerico_2']):g}"
    elif c['valor_codigo']:
        umbral = c['valor_codigo']
    ventana = f" en las últimas {c['ventana_horas']} h" if c['ventana_horas'] else ''
    return f"{c['variable_nombre']} {OPERADORES.get(c['operador'], c['operador'])} {umbral}".strip() + ventana


# ---------------------------------------------------------------------------------------------
# Páginas
# ---------------------------------------------------------------------------------------------
@bp.route('/')
@login_required
def lista():
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT rc.id_regla, rc.codigo, rc.nombre,
                       va.numero_version AS version_activa, va.prioridad_base, va.tipo_accion,
                       (SELECT numero_version FROM version_regla b WHERE b.id_regla = rc.id_regla AND b.estado = 'borrador') AS borrador,
                       (SELECT count(*) FROM version_regla x WHERE x.id_regla = rc.id_regla) AS versiones,
                       count(r.id_recomendacion) AS recomendaciones,
                       count(d.id_decision) FILTER (WHERE d.tipo = 'aceptada') AS aceptadas,
                       count(d.id_decision) AS decididas
                FROM regla_clinica rc
                LEFT JOIN version_regla va ON va.id_regla = rc.id_regla AND va.estado = 'activa'
                LEFT JOIN version_regla vr ON vr.id_regla = rc.id_regla
                LEFT JOIN recomendacion r ON r.id_version_regla = vr.id_version_regla
                LEFT JOIN decision_medica d ON d.id_recomendacion = r.id_recomendacion
                GROUP BY rc.id_regla, va.numero_version, va.prioridad_base, va.tipo_accion
                ORDER BY rc.codigo
            """)
            reglas = cur.fetchall()
    return render_template('reglas/lista.html', reglas=reglas, TIPO_ACCION=TIPO_ACCION)


@bp.route('/<int:id_regla>')
@login_required
def detalle(id_regla):
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT vr.id_version_regla, vr.numero_version, vr.estado, vr.vigente_desde, vr.vigente_hasta,
                       vr.prioridad_base, vr.fecha_creacion, u.nombre || ' ' || u.apellido_paterno AS autor,
                       (SELECT count(*) FROM recomendacion r WHERE r.id_version_regla = vr.id_version_regla) AS recomendaciones
                FROM version_regla vr JOIN usuario u ON vr.id_autor = u.id_usuario
                WHERE vr.id_regla = %s ORDER BY vr.numero_version DESC
            """, (id_regla,))
            versiones = cur.fetchall()
            if not versiones:
                abort(404)
            # Versión a mostrar: la pedida, si no el borrador, si no la activa, si no la más reciente
            pedida = request.args.get('version', type=int)
            elegida = (next((v for v in versiones if v['id_version_regla'] == pedida), None)
                       or next((v for v in versiones if v['estado'] == 'borrador'), None)
                       or next((v for v in versiones if v['estado'] == 'activa'), None)
                       or versiones[0])
            version = obtener_version(cur, elegida['id_version_regla'])
            cat = catalogos(cur)
    return render_template('reglas/detalle.html', versiones=versiones, v=version, cat=cat,
                           ESTADO_VERSION=ESTADO_VERSION, TIPO_ACCION=TIPO_ACCION, PRIORIDADES=PRIORIDADES,
                           OPERADOR_LOGICO=OPERADOR_LOGICO, texto_condicion=texto_condicion,
                           hay_borrador=any(x['estado'] == 'borrador' for x in versiones))


@bp.route('/nueva', methods=['GET', 'POST'])
@login_required
def nueva():
    f = request.form
    if request.method == 'POST':
        try:
            with conectar() as conn:
                with conn.cursor() as cur:
                    cur.execute("CALL sp_crear_regla(%s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, NULL)", (
                        f.get('codigo', '').strip(), f.get('nombre', '').strip(), f.get('descripcion'),
                        f.get('id_version_protocolo', type=int), f.get('tipo_accion'),
                        f.get('id_pa_objetivo', type=int), f.get('prioridad_base'), f.get('plantilla_texto', ''),
                        session['id_usuario']))
                    r = cur.fetchone()
            flash("Regla creada con su versión 1 en borrador. Agregue sus condiciones y actívela.", "success")
            return redirect(url_for('reglas.detalle', id_regla=r['p_id_regla']))
        except psycopg.Error as e:
            flash(f"No se creó la regla: {mensaje_error(e)}", "error")
    with conectar() as conn:
        with conn.cursor() as cur:
            cat = catalogos(cur)
    return render_template('reglas/form.html', f=f, cat=cat, TIPO_ACCION=TIPO_ACCION, PRIORIDADES=PRIORIDADES)


def _ejecutar(sql, params, exito, id_regla, id_version=None):
    """CALL de un procedimiento del editor; mensaje de éxito o el error de PostgreSQL; vuelve al detalle."""
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
        if exito:
            flash(exito, "success")
    except psycopg.Error as e:
        flash(mensaje_error(e), "error")
    return redirect(url_for('reglas.detalle', id_regla=id_regla, version=id_version) + '#version')


def _version_de(cur, tabla, id_):
    """(id_regla, id_version_regla) del objeto, para regresar a su página."""
    consultas = {
        'version': "SELECT id_regla, id_version_regla FROM version_regla WHERE id_version_regla = %s",
        'grupo': """SELECT v.id_regla, v.id_version_regla FROM grupo_condicion g
                    JOIN version_regla v ON g.id_version_regla = v.id_version_regla WHERE g.id_grupo = %s""",
        'condicion': """SELECT v.id_regla, v.id_version_regla FROM condicion_regla c
                        JOIN grupo_condicion g ON c.id_grupo = g.id_grupo
                        JOIN version_regla v ON g.id_version_regla = v.id_version_regla WHERE c.id_condicion = %s""",
    }
    cur.execute(consultas[tabla], (id_,))
    fila = cur.fetchone()
    if not fila:
        abort(404)
    return fila['id_regla'], fila['id_version_regla']


def _ubicar(tabla, id_):
    with conectar() as conn:
        with conn.cursor() as cur:
            return _version_de(cur, tabla, id_)


@bp.route('/<int:id_regla>/version', methods=['POST'])
@login_required
def nueva_version(id_regla):
    try:
        with conectar() as conn:
            with conn.cursor() as cur:
                cur.execute("CALL sp_nueva_version_regla(%s, %s, NULL)", (id_regla, session['id_usuario']))
                id_version = cur.fetchone()['p_id_version_regla']
        flash("Versión nueva en borrador, copiada de la última versión. Edítela y actívela.", "success")
        return redirect(url_for('reglas.detalle', id_regla=id_regla, version=id_version) + '#version')
    except psycopg.Error as e:
        flash(mensaje_error(e), "error")
        return redirect(url_for('reglas.detalle', id_regla=id_regla))


@bp.route('/version/<int:id_version>/editar', methods=['POST'])
@login_required
def editar_version(id_version):
    id_regla, _ = _ubicar('version', id_version)
    f = request.form
    return _ejecutar("CALL sp_actualizar_version_regla(%s, %s, %s, %s, %s, %s, %s, %s)", (
        id_version, f.get('id_version_protocolo', type=int), f.get('tipo_accion'), f.get('id_pa_objetivo', type=int),
        f.get('prioridad_base'), f.get('plantilla_texto', ''), f.get('vigente_desde') or date.today(),
        f.get('vigente_hasta') or None), "Encabezado de la versión actualizado.", id_regla, id_version)


@bp.route('/grupo/<int:id_grupo>/subgrupo', methods=['POST'])
@login_required
def agregar_grupo(id_grupo):
    id_regla, id_version = _ubicar('grupo', id_grupo)
    return _ejecutar("CALL sp_agregar_grupo(%s, %s, %s, NULL)",
                     (id_grupo, request.form.get('operador_logico'), request.form.get('min_cumplidas', type=int)),
                     "Subgrupo agregado.", id_regla, id_version)


@bp.route('/grupo/<int:id_grupo>/editar', methods=['POST'])
@login_required
def editar_grupo(id_grupo):
    id_regla, id_version = _ubicar('grupo', id_grupo)
    return _ejecutar("CALL sp_actualizar_grupo(%s, %s, %s)",
                     (id_grupo, request.form.get('operador_logico'), request.form.get('min_cumplidas', type=int)),
                     "Grupo actualizado.", id_regla, id_version)


@bp.route('/grupo/<int:id_grupo>/eliminar', methods=['POST'])
@login_required
def eliminar_grupo(id_grupo):
    id_regla, id_version = _ubicar('grupo', id_grupo)
    return _ejecutar("CALL sp_eliminar_grupo(%s)", (id_grupo,), "Subgrupo eliminado.", id_regla, id_version)


@bp.route('/grupo/<int:id_grupo>/condicion', methods=['POST'])
@login_required
def agregar_condicion(id_grupo):
    id_regla, id_version = _ubicar('grupo', id_grupo)
    f = request.form

    def numero(nombre):
        valor = f.get(nombre, '').strip().replace(',', '.')
        try:
            return float(valor) if valor else None
        except ValueError:
            return 'invalido'
    valor, valor_2 = numero('valor_numerico'), numero('valor_numerico_2')
    if 'invalido' in (valor, valor_2):
        flash("Los valores de comparación deben ser números.", "error")
        return redirect(url_for('reglas.detalle', id_regla=id_regla, version=id_version) + '#version')
    return _ejecutar("CALL sp_agregar_condicion(%s, %s, %s, %s::numeric, %s::numeric, %s, %s, %s, NULL)", (
        id_grupo, f.get('id_variable', type=int), f.get('id_operador', type=int), valor, valor_2,
        f.get('valor_codigo'), f.get('id_unidad', type=int), f.get('ventana_horas', type=int)),
        "Condición agregada.", id_regla, id_version)


@bp.route('/condicion/<int:id_condicion>/eliminar', methods=['POST'])
@login_required
def eliminar_condicion(id_condicion):
    id_regla, id_version = _ubicar('condicion', id_condicion)
    return _ejecutar("CALL sp_eliminar_condicion(%s)", (id_condicion,), "Condición eliminada.", id_regla, id_version)


@bp.route('/version/<int:id_version>/activar', methods=['POST'])
@login_required
def activar(id_version):
    id_regla, _ = _ubicar('version', id_version)
    return _ejecutar("CALL sp_activar_version_regla(%s)", (id_version,),
                     "Versión activada: el motor ya la evalúa; la versión activa anterior quedó retirada.",
                     id_regla, id_version)


@bp.route('/version/<int:id_version>/desactivar', methods=['POST'])
@login_required
def desactivar(id_version):
    id_regla, _ = _ubicar('version', id_version)
    return _ejecutar("CALL sp_desactivar_version_regla(%s)", (id_version,),
                     "Versión desactivada: el motor ya no la evalúa.", id_regla, id_version)


# ---------------------------------------------------------------------------------------------
# Prueba con un escenario simulado
# ---------------------------------------------------------------------------------------------
def entradas_escenario(version):
    """Campos del escenario: un valor por variable numérica y un "presente" por cada variable y código."""
    numericas, codigos = {}, {}
    for c in version['condiciones']:
        if c['fuente'] in ('laboratorio', 'signo_vital'):
            numericas.setdefault(c['id_variable'], {'id_variable': c['id_variable'], 'nombre': c['variable_nombre'],
                                                    'fuente': c['fuente'], 'condiciones': []})
            numericas[c['id_variable']]['condiciones'].append(texto_condicion(c))
        elif c['valor_codigo']:
            clave = f"{c['id_variable']}:{c['valor_codigo']}"
            codigos.setdefault(clave, {'clave': clave, 'id_variable': c['id_variable'], 'codigo': c['valor_codigo'],
                                       'nombre': c['variable_nombre'], 'fuente': c['fuente']})
    return list(numericas.values()), list(codigos.values())


def simular(cur, version, form):
    """Crea el escenario ficticio, evalúa la versión (y opcionalmente las reglas activas) y devuelve qué
    saldría. El llamador debe estar dentro de una transacción con ROLLBACK forzado."""
    numericas, codigos = entradas_escenario(version)
    sexo = form.get('sexo') if form.get('sexo') in ('F', 'M') else 'F'
    edad = max(0, min(form.get('edad', 50, type=int), 110))
    nacimiento = date(date.today().year - edad, 1, 15)

    curp = f"SIMU{nacimiento:%y%m%d}{'M' if sexo == 'F' else 'H'}SIMUL{random.choice('ABCDEFGHJK')}{random.randint(0, 9)}"
    cur.execute("""INSERT INTO paciente (curp, nombre, apellido_paterno, fecha_nacimiento, sexo)
                   VALUES (%s, 'Paciente', 'Simulado', %s, %s) RETURNING id_paciente""", (curp, nacimiento, sexo))
    id_paciente = cur.fetchone()['id_paciente']
    cur.execute("""SELECT m.id_medico FROM medico m JOIN usuario u ON m.id_medico = u.id_usuario
                   WHERE u.activo ORDER BY m.id_medico = %s DESC, m.id_medico LIMIT 1""", (session['id_usuario'],))
    id_medico = cur.fetchone()['id_medico']
    cur.execute("""INSERT INTO encuentro (id_paciente, id_medico, tipo, fecha_inicio, motivo)
                   VALUES (%s, %s, 'consulta', LOCALTIMESTAMP - INTERVAL '1 hour', 'Escenario simulado del editor de reglas')
                   RETURNING id_encuentro""", (id_paciente, id_medico))
    id_encuentro = cur.fetchone()['id_encuentro']

    datos, signos, avisos, id_orden = [], [], [], None
    # Lo que en la app viene de MongoDB se arma aquí directamente como JSONB (no se escribe en MongoDB)
    mongo_simulado = {'genomica': [], 'imagen': []}
    for n in numericas:
        texto = form.get(f"var_{n['id_variable']}", '').strip().replace(',', '.')
        if not texto:
            continue
        try:
            valor = float(texto)
        except ValueError:
            avisos.append(f"{n['nombre']}: «{texto}» no es un número; se omitió.")
            continue
        cur.execute("SELECT * FROM variable_clinica WHERE id_variable = %s", (n['id_variable'],))
        var = cur.fetchone()
        if var['fuente'] == 'laboratorio':
            if id_orden is None:
                cur.execute("""INSERT INTO orden_medica (id_encuentro, id_medico, prioridad) VALUES (%s, %s, 'rutina')
                               RETURNING id_orden""", (id_encuentro, id_medico))
                id_orden = cur.fetchone()['id_orden']
            cur.execute("INSERT INTO detalle_orden (id_orden, id_prueba, estado) VALUES (%s, %s, 'reportada') RETURNING id_detalle",
                        (id_orden, var['id_prueba']))
            cur.execute("""INSERT INTO resultado (id_detalle, valor_numerico, fecha_resultado)
                           VALUES (%s, %s, LOCALTIMESTAMP - INTERVAL '10 minutes')""",
                        (cur.fetchone()['id_detalle'], valor))
        else:
            cur.execute("""INSERT INTO serie_signos_ref (id_encuentro, id_tipo_signo, mongo_serie_id, fecha_inicio, fecha_fin)
                           VALUES (%s, %s, fn_nuevo_object_id(), LOCALTIMESTAMP - INTERVAL '10 minutes',
                                   LOCALTIMESTAMP - INTERVAL '10 minutes')
                           RETURNING id_serie, mongo_serie_id, fecha_inicio""", (id_encuentro, var['id_tipo_signo']))
            s = cur.fetchone()
            signos.append({'id_serie': s['id_serie'], 'mongo_serie_id': s['mongo_serie_id'],
                           'id_tipo_signo': var['id_tipo_signo'], 't': s['fecha_inicio'].isoformat(), 'v': valor})
        datos.append(f"{n['nombre']}: {valor:g}")

    for c in codigos:
        if not form.get(f"cod_{c['clave']}"):
            continue
        creado = _crear_dato_codigo(cur, c, id_paciente, id_encuentro, id_medico, mongo_simulado)
        if creado:
            datos.append(f"{c['nombre']}: {creado}")
        else:
            avisos.append(f"{c['nombre']} {c['codigo']}: no hay un registro del catálogo con ese código; se omitió.")

    # 1) La versión probada, aunque esté en borrador; tmp_evidencia queda con su evaluación aunque no se cumpla
    entradas = (id_encuentro, Jsonb(signos), Jsonb(mongo_simulado['genomica']), Jsonb(mongo_simulado['imagen']))
    cur.execute("CALL sp_evaluar_reglas_encuentro(%s, %s, %s, %s, %s, NULL, NULL)",
                entradas + (version['id_version_regla'],))
    generadas = list(cur.fetchone()['p_generadas'])
    cur.execute("""
        SELECT t.*, u.codigo_ucum AS unidad FROM tmp_evidencia t LEFT JOIN unidad u ON t.id_unidad = u.id_unidad
    """)
    evaluacion = {e['id_condicion']: e for e in cur.fetchall()}
    condiciones = [dict(c, texto=texto_condicion(c), resultado=evaluacion.get(c['id_condicion']))
                   for c in version['condiciones']]

    # 2) Opcional: el resto de las reglas activas, para ver qué más diría el copiloto con estos datos
    if form.get('incluir_activas'):
        cur.execute("CALL sp_evaluar_reglas_encuentro(%s, %s, %s, %s, NULL, NULL, NULL)", entradas)
        generadas += [i for i in cur.fetchone()['p_generadas'] if i not in generadas]

    recomendaciones = []
    for id_rec in generadas:
        exp = construir_explicacion(cur, id_rec, 'simulacion')
        recomendaciones.append({'regla': exp['regla'], 'prioridad': exp['prioridad'], 'texto': exp['texto'],
                                'razonamiento': exp['razonamiento'],
                                'es_la_probada': exp['regla']['id_version_regla'] == version['id_version_regla']})
    return {'datos': datos, 'avisos': avisos, 'condiciones': condiciones, 'recomendaciones': recomendaciones,
            'sexo': sexo, 'edad': edad,
            'se_cumple': any(r['es_la_probada'] for r in recomendaciones)}


def _crear_dato_codigo(cur, c, id_paciente, id_encuentro, id_medico, mongo_simulado):
    """Registro ficticio que cumple «existe» para la variable y el código. Devuelve su descripción o None.
    Para genómica e imagen crea la referencia en PostgreSQL y agrega a mongo_simulado lo que sería el documento."""
    codigo = c['codigo'] + '%'
    if c['fuente'] == 'variante':
        gen, _, detalle = c['codigo'].partition(':')
        cur.execute("""INSERT INTO estudio_genomico (id_paciente, laboratorio, tipo_estudio, fecha_estudio, mongo_variantes_id)
                       VALUES (%s, 'Escenario simulado', 'panel', CURRENT_DATE, fn_nuevo_object_id())
                       RETURNING id_estudio_genomico, mongo_variantes_id""", (id_paciente,))
        g = cur.fetchone()
        marcador = detalle or 'variante simulada'
        mongo_simulado['genomica'].append({'id_estudio_genomico': g['id_estudio_genomico'],
                                           'mongo_variantes_id': g['mongo_variantes_id'], 'gen': gen.upper(),
                                           'marcador': marcador, 'genotipo': detalle or None,
                                           'descripcion': 'Escenario simulado', 'relevancia': 'riesgo'})
        return f"variante de riesgo en {gen.upper()}" + (f" ({detalle})" if detalle else '')
    if c['fuente'] == 'imagen':
        cur.execute("SELECT codigo_cie10, descripcion FROM catalogo_cie10 WHERE codigo_cie10 LIKE %s ORDER BY 1 LIMIT 1",
                    (codigo,))
        cie = cur.fetchone()
        if not cie:
            return None
        cur.execute("""INSERT INTO orden_medica (id_encuentro, id_medico, prioridad) VALUES (%s, %s, 'rutina')
                       RETURNING id_orden""", (id_encuentro, id_medico))
        id_orden = cur.fetchone()['id_orden']
        cur.execute("""INSERT INTO detalle_orden (id_orden, id_prueba, estado)
                       SELECT %s, id_prueba, 'reportada' FROM prueba WHERE tipo = 'imagen' ORDER BY id_prueba LIMIT 1
                       RETURNING id_detalle""", (id_orden,))
        cur.execute("""INSERT INTO estudio_imagen (id_detalle, uri_pacs, conclusion, mongo_metadatos_id, fecha_estudio)
                       VALUES (%s, 'pacs://simulacion/estudio', 'Escenario simulado', fn_nuevo_object_id(),
                               LOCALTIMESTAMP - INTERVAL '30 minutes')
                       RETURNING id_estudio, mongo_metadatos_id""", (cur.fetchone()['id_detalle'],))
        ei = cur.fetchone()
        mongo_simulado['imagen'].append({'id_estudio': ei['id_estudio'], 'mongo_metadatos_id': ei['mongo_metadatos_id'],
                                         'codigo': cie['codigo_cie10'], 'descripcion': cie['descripcion']})
        return f"hallazgo {cie['codigo_cie10']} {cie['descripcion']}"
    if c['fuente'] in ('diagnostico', 'antecedente'):
        cur.execute("SELECT codigo_cie10, descripcion FROM catalogo_cie10 WHERE codigo_cie10 LIKE %s ORDER BY 1 LIMIT 1",
                    (codigo,))
        cie = cur.fetchone()
        if not cie:
            return None
        if c['fuente'] == 'diagnostico':
            cur.execute("""INSERT INTO diagnostico (id_encuentro, codigo_cie10, tipo, estado)
                           VALUES (%s, %s, 'secundario', 'confirmado') ON CONFLICT DO NOTHING""",
                        (id_encuentro, cie['codigo_cie10']))
        else:
            cur.execute("""INSERT INTO antecedente (id_paciente, id_tipo_antecedente, codigo_cie10, estado)
                           VALUES (%s, 1, %s, 'activo')""", (id_paciente, cie['codigo_cie10']))
        return f"{cie['codigo_cie10']} {cie['descripcion']}"
    if c['fuente'] == 'medicamento':
        cur.execute("""SELECT m.id_medicamento, m.nombre_comercial, mc.id_unidad FROM medicamento m
                       JOIN medicamento_componente mc ON m.id_medicamento = mc.id_medicamento
                       JOIN principio_activo pa ON mc.id_principio_activo = pa.id_principio_activo
                       WHERE pa.codigo_atc LIKE %s ORDER BY m.id_medicamento LIMIT 1""", (codigo,))
        med = cur.fetchone()
        if not med:
            return None
        cur.execute("""INSERT INTO prescripcion (id_encuentro, id_medicamento, id_medico, origen, dosis, id_unidad_dosis,
                                                 id_via, frecuencia_horas, fecha_inicio)
                       VALUES (%s, %s, %s, 'interna', 1, %s, 1, 24, CURRENT_DATE) ON CONFLICT DO NOTHING""",
                    (id_encuentro, med['id_medicamento'], id_medico, med['id_unidad']))
        return f"{med['nombre_comercial']} vigente"
    if c['fuente'] == 'alergia':
        cur.execute("SELECT id_principio_activo, nombre FROM principio_activo WHERE codigo_atc LIKE %s ORDER BY 1 LIMIT 1",
                    (codigo,))
        pa = cur.fetchone()
        if not pa:
            return None
        cur.execute("""INSERT INTO alergia (id_paciente, id_principio_activo, severidad)
                       VALUES (%s, %s, 'moderada')""", (id_paciente, pa['id_principio_activo']))
        return f"alergia a {pa['nombre']}"
    return None


@bp.route('/version/<int:id_version>/probar', methods=['GET', 'POST'])
@login_required
def probar(id_version):
    resultado = None
    with conectar() as conn:
        with conn.cursor() as cur:
            version = obtener_version(cur, id_version)
        if request.method == 'POST':
            try:
                # Escenario ficticio: se crea, se evalúa y se descarta (ROLLBACK), sin tocar MongoDB
                with conn.transaction(force_rollback=True):
                    with conn.cursor() as cur:
                        resultado = simular(cur, version, request.form)
            except psycopg.Error as e:
                flash(f"No se pudo probar la regla: {mensaje_error(e)}", "error")
    numericas, codigos = entradas_escenario(version)
    return render_template('reglas/probar.html', v=version, numericas=numericas, codigos=codigos,
                           resultado=resultado, f=request.form, ESTADO_VERSION=ESTADO_VERSION,
                           texto_condicion=texto_condicion)
