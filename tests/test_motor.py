"""Motor de reglas: genera recomendaciones nuevas desde la app a partir de datos clínicos nuevos."""
from datetime import datetime, timedelta

import psycopg
import pytest
from bson import ObjectId

from app import motor


def tope(bd):
    return bd.execute("SELECT COALESCE(max(id_recomendacion), 0) AS n FROM recomendacion").fetchone()['n']


def nuevas(bd, desde, codigo=None):
    return bd.execute("""
        SELECT r.*, rc.codigo, vr.numero_version, vr.prioridad_base
        FROM recomendacion r JOIN version_regla vr USING (id_version_regla) JOIN regla_clinica rc USING (id_regla)
        WHERE r.id_recomendacion > %s AND (%s::TEXT IS NULL OR rc.codigo = %s)
        ORDER BY r.id_recomendacion""", (desde, codigo, codigo)).fetchall()


def evidencia(bd, id_recomendacion):
    return bd.execute("""
        SELECT ev.*, vc.codigo AS variable FROM evidencia ev
        JOIN condicion_regla cr USING (id_condicion) JOIN variable_clinica vc USING (id_variable)
        WHERE ev.id_recomendacion = %s ORDER BY ev.id_evidencia""", (id_recomendacion,)).fetchall()


def orden_con_resultados(nav, bd, id_encuentro, resultados):
    """Crea una orden con las pruebas indicadas y captura sus resultados desde la pantalla de laboratorio."""
    id_orden = bd.execute("""
        INSERT INTO orden_medica (id_encuentro, id_medico, prioridad)
        SELECT id_encuentro, id_medico, 'urgente' FROM encuentro WHERE id_encuentro = %s RETURNING id_orden""",
                          (id_encuentro,)).fetchone()['id_orden']
    for loinc, valor in resultados.items():
        d = bd.execute("""
            INSERT INTO detalle_orden (id_orden, id_prueba)
            SELECT %s, id_prueba FROM prueba WHERE codigo_loinc = %s RETURNING id_detalle""", (id_orden, loinc)).fetchone()
        r = nav.post(f"/lab/{d['id_detalle']}/capturar", valor_numerico=valor)
        assert any('Resultado registrado' in m for m in nav.flashes(r)), nav.flashes(r)


def test_signos_vitales_generan_recomendacion_con_evidencia_y_explicacion(nav, bd, mdb, consulta_nueva):
    nav.login('helen.rostova')
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    r = nav.registrar_signo(consulta_nueva, 'PAS', '150')  # la captura evalúa las reglas automáticamente
    assert any('recomendación(es) nueva(s)' in m for m in nav.flashes(r))

    [rec] = nuevas(bd, inicio, 'RC-03')
    assert rec['id_encuentro'] == consulta_nueva and rec['numero_version'] == 1
    assert rec['prioridad_base'] == 'alta' and rec['prioridad_asignada'] == 'critica'  # SpO2 86 < crítico 88

    ev = evidencia(bd, rec['id_recomendacion'])
    assert [(e['variable'], e['valor_observado'], e['cumplida']) for e in ev] == [('SPO2', '86', True), ('PAS', '150', True)]
    for e in ev:
        assert e['id_serie'] and e['mongo_doc_id']
        doc = mdb.evidencias.find_one({'_id': ObjectId(e['mongo_doc_id'])})
        assert doc['id_evidencia'] == e['id_evidencia'] and doc['id_serie'] == e['id_serie']
        assert doc['valor_usado']['v'] == float(e['valor_observado'])
        assert doc['ventana']['horas'] == 2 and doc['datos'][-1]['v'] == float(e['valor_observado'])

    exp = mdb.explicaciones.find_one({'_id': ObjectId(rec['mongo_explicacion_id'])})
    assert exp['origen'] == 'motor' and exp['id_recomendacion'] == rec['id_recomendacion']
    assert 'Saturación de oxígeno' in exp['prioridad']['motivo'] and 'crítico' in exp['prioridad']['motivo']
    assert any('CRÍTICO' in paso for paso in exp['razonamiento'])

    aud = bd.execute("""SELECT a.*, u.username FROM auditoria a JOIN usuario u USING (id_usuario)
                        WHERE tabla = 'RECOMENDACION' AND id_registro = %s AND accion = 'INSERT'""",
                     (str(rec['id_recomendacion']),)).fetchone()
    assert aud['username'] == 'helen.rostova'

    cuerpo = nav.get(f'/consultas/{consulta_nueva}').get_data(as_text=True)
    assert f"explicaciones/{rec['mongo_explicacion_id']}" in cuerpo


def test_no_duplica_una_recomendacion_pendiente(nav, bd, consulta_nueva):
    nav.login('helen.rostova')
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    nav.registrar_signo(consulta_nueva, 'PAS', '150')
    nav.registrar_signo(consulta_nueva, 'PAS', '155')       # otra captura: vuelve a evaluar
    r = nav.post(f'/consultas/{consulta_nueva}/evaluar')       # y la evaluación manual tampoco duplica
    assert any('no hay recomendaciones nuevas' in m for m in nav.flashes(r))
    assert len(nuevas(bd, inicio, 'RC-03')) == 1


def test_tras_la_decision_solo_se_repite_con_datos_nuevos(nav, bd, consulta_nueva):
    nav.login('helen.rostova')
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    nav.registrar_signo(consulta_nueva, 'PAS', '150')
    [rec] = nuevas(bd, inicio, 'RC-03')
    nav.post(f"/consultas/recomendacion/{rec['id_recomendacion']}/decidir", tipo='aceptada',
             justificacion='Se coloca oxígeno suplementario y se revalora.')

    nav.post(f'/consultas/{consulta_nueva}/evaluar')
    assert len(nuevas(bd, inicio, 'RC-03')) == 1  # mismos datos: no se repite

    # Una medición posterior a la decisión vuelve a disparar la regla
    despues = (datetime.now() + timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M')
    nav.registrar_signo(consulta_nueva, 'SPO2', '85', despues)
    assert len(nuevas(bd, inicio, 'RC-03')) == 2


def test_evaluacion_manual_con_un_diagnostico_nuevo(nav, bd):
    # Consulta 92: paciente con warfarina y RC-30 ya aceptada. Un diagnóstico de dolor articular
    # posterior a esa decisión hace que la regla vuelva a generar la recomendación.
    nav.login('admin')
    inicio = tope(bd)
    nav.post('/consultas/92/diagnostico', codigo_cie10='M25.5', tipo='secundario', estado='presuntivo')
    assert nuevas(bd, inicio) == []  # agregar un diagnóstico no evalúa por sí solo

    r = nav.post('/consultas/92/evaluar')
    [rec] = nuevas(bd, inicio, 'RC-30')
    assert 'Resultado de la evaluación' in r.get_data(as_text=True)
    ev = {e['variable'] + (e['valor_observado'] or '')[:5]: e for e in evidencia(bd, rec['id_recomendacion'])}
    assert ev['MED_ATCWarfa']['cumplida'] and ev['MED_ATCWarfa']['id_prescripcion']
    assert ev['DX_CIE10M25.5']['cumplida'] and ev['DX_CIE10M25.5']['id_diagnostico']


def test_regla_al_menos_con_laboratorio(nav, bd):
    nav.login('helen.rostova')
    pendiente = bd.execute("""SELECT 1 FROM recomendacion r JOIN version_regla vr USING (id_version_regla)
                              LEFT JOIN decision_medica d USING (id_recomendacion)
                              WHERE r.id_encuentro = 88 AND vr.id_regla = (SELECT id_regla FROM regla_clinica WHERE codigo = 'RC-07')
                                AND d.id_decision IS NULL""").fetchone()
    assert pendiente is None
    inicio = tope(bd)
    orden_con_resultados(nav, bd, 88, {'2823-3': '6.2', '2160-0': '2.6'})  # potasio y creatinina altos
    nav.post('/consultas/88/evaluar')

    [rec] = nuevas(bd, inicio, 'RC-07')
    ev = {e['variable']: e for e in evidencia(bd, rec['id_recomendacion'])}
    assert set(ev) == {'GLUCOSA', 'POTASIO', 'CREATININA', 'LACTATO'}  # todas las condiciones, cumplidas o no
    assert ev['POTASIO']['cumplida'] and ev['POTASIO']['valor_observado'] == '6.2' and ev['POTASIO']['id_resultado']
    assert ev['CREATININA']['cumplida'] and sum(e['cumplida'] for e in ev.values()) >= 2
    assert rec['prioridad_asignada'] == 'critica'


def test_version_que_no_esta_activa_solo_se_evalua_a_peticion(nav, bd):
    nav.login('helen.rostova')
    inicio = tope(bd)
    orden_con_resultados(nav, bd, 88, {'718-7': '8.4'})  # hemoglobina baja: RC-50 está en revisión
    nav.post('/consultas/88/evaluar')
    assert nuevas(bd, inicio, 'RC-50') == []

    with bd.cursor() as cur:
        version = cur.execute("SELECT id_version_regla FROM version_regla vr JOIN regla_clinica rc USING (id_regla) "
                              "WHERE rc.codigo = 'RC-50'").fetchone()['id_version_regla']
        resultado = motor.evaluar(cur, 88, id_version_regla=version)
    [rec] = nuevas(bd, inicio, 'RC-50')
    assert resultado['generadas'] == [rec['id_recomendacion']]


def test_solo_consultas_abiertas_y_del_medico_tratante(nav):
    nav.login('helen.rostova')
    assert any('ya no está abierta' in m for m in nav.flashes(nav.post('/consultas/1/evaluar')))
    assert nav.post('/consultas/86/evaluar').status_code == 403


def test_auditor_no_puede_evaluar(navegador):
    auditor = navegador().login('auditor')
    assert auditor.post('/consultas/85/evaluar').status_code == 403
    assert 'Evaluar reglas' not in auditor.get('/consultas/85').get_data(as_text=True)


def test_mongo_caido_revierte_la_evaluacion(nav, bd, apagar_mongo, consulta_nueva):
    nav.login('helen.rostova')
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    nav.registrar_signo(consulta_nueva, 'PAS', '150')
    inicio = tope(bd)
    apagar_mongo()
    r = nav.post(f'/consultas/{consulta_nueva}/evaluar')
    assert any('MongoDB no está disponible' in m for m in nav.flashes(r))
    assert nuevas(bd, inicio) == []


@pytest.mark.parametrize('sentencia, mensaje', [
    ("INSERT INTO recomendacion (id_encuentro, id_version_regla, prioridad_asignada, texto_generado) "
     "SELECT id_encuentro, id_version_regla, 'alta', 'otra' FROM recomendacion r "
     "WHERE NOT EXISTS (SELECT 1 FROM decision_medica d WHERE d.id_recomendacion = r.id_recomendacion) LIMIT 1",
     'Ya existe la recomendación pendiente'),
    ("UPDATE evidencia SET cumplida = NOT cumplida WHERE id_evidencia = 1", 'solo lectura'),
    ("DELETE FROM evidencia WHERE id_evidencia = 1", 'solo lectura'),
    ("UPDATE recomendacion SET texto_generado = 'otro' WHERE id_recomendacion = 1", 'solo cambia su prioridad'),
    ("UPDATE recomendacion SET prioridad_asignada = 'baja' WHERE id_recomendacion = 5", 'no puede bajar'),
    ("DELETE FROM recomendacion WHERE id_recomendacion = 1", 'no se eliminan'),
    ("INSERT INTO evidencia (id_recomendacion, id_condicion, cumplida) VALUES (1, 15, TRUE)", 'no pertenece a la versión'),
    ("CALL sp_evaluar_reglas_encuentro(1, '[]', NULL, NULL, NULL)", 'consultas abiertas'),
])
def test_integridad_en_la_base(bd, sentencia, mensaje):
    with pytest.raises(psycopg.Error, match=mensaje):
        with bd.transaction():
            bd.execute(sentencia)
