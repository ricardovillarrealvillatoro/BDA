"""Evaluación automática al capturar datos clínicos y pantallas que muestran lo que generó el motor."""
from bson import ObjectId

from tests.test_motor import evidencia, nuevas, orden_con_resultados, tope


def test_signo_vital_dispara_el_motor_y_muestra_el_resultado(nav, bd, mdb, consulta_nueva):
    nav.login('helen.rostova')
    inicio = tope(bd)
    r = nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    assert nuevas(bd, inicio, 'RC-03') == []  # falta la presión alta: la regla no se cumple

    r = nav.registrar_signo(consulta_nueva, 'PAS', '150')
    [rec] = nuevas(bd, inicio, 'RC-03')
    assert any(f"#{rec['id_recomendacion']}" in m for m in nav.flashes(r))

    # La respuesta es la pantalla de resultados de la evaluación
    pagina = r.get_data(as_text=True)
    assert 'Resultado de la evaluación' in pagina
    for texto in ['Presión arterial sistólica 150 mmHg (fuera de rango) registrado',   # entrada
                  'RC-03', 'Versión 1', 'Hipoxemia con hipertensión',                    # regla y versión
                  'Prioridad crítica', 'está en rango crítico',                          # prioridad y motivo
                  f"recomendacion #{rec['id_recomendacion']}",                           # registros generados
                  f"explicaciones/{rec['mongo_explicacion_id']}", 'Sugerencia simulada']:
        assert texto in pagina, texto
    for e in evidencia(bd, rec['id_recomendacion']):
        assert f"#{e['id_evidencia']}" in pagina and f"evidencias/{e['mongo_doc_id']}" in pagina

    exp = mdb.explicaciones.find_one({'_id': ObjectId(rec['mongo_explicacion_id'])})
    assert exp['disparador']['tipo'] == 'signo_vital' and exp['disparador']['valor'] == 150
    assert exp['disparador']['id_serie'] == evidencia(bd, rec['id_recomendacion'])[1]['id_serie']


def test_resultado_de_laboratorio_dispara_el_motor(nav, bd, mdb):
    nav.login('helen.rostova')
    inicio = tope(bd)
    orden_con_resultados(nav, bd, 88, {'2823-3': '6.2', '2160-0': '2.6'})
    [rec] = nuevas(bd, inicio, 'RC-07')
    exp = mdb.explicaciones.find_one({'_id': ObjectId(rec['mongo_explicacion_id'])})
    assert exp['disparador']['tipo'] == 'laboratorio'
    assert exp['disparador']['descripcion'].startswith('Creatinina sérica 2.6 mg/dL')
    ultimo = bd.execute("SELECT max(id_resultado) AS id FROM resultado").fetchone()['id']
    assert exp['disparador']['id_resultado'] == ultimo


def test_si_la_evaluacion_falla_el_dato_capturado_se_conserva(nav, bd, apagar_mongo):
    nav.login('helen.rostova')
    inicio = tope(bd)
    antes = bd.execute("SELECT count(*) AS n FROM resultado").fetchone()['n']
    apagar_mongo()  # el laboratorio no usa MongoDB, pero el motor sí (signos vitales y explicación)
    d = bd.execute("""INSERT INTO orden_medica (id_encuentro, id_medico, prioridad) VALUES (88, 4, 'rutina')
                      RETURNING id_orden""").fetchone()
    det = bd.execute("""INSERT INTO detalle_orden (id_orden, id_prueba)
                        SELECT %s, id_prueba FROM prueba WHERE codigo_loinc = '2823-3' RETURNING id_detalle""",
                     (d['id_orden'],)).fetchone()
    r = nav.post(f"/lab/{det['id_detalle']}/capturar", valor_numerico='6.4')
    mensajes = nav.flashes(r)
    assert any('Resultado registrado' in m for m in mensajes)
    assert any('El dato se guardó, pero no se pudieron evaluar las reglas' in m for m in mensajes)
    assert bd.execute("SELECT count(*) AS n FROM resultado").fetchone()['n'] == antes + 1
    assert nuevas(bd, inicio) == []


def test_detalle_de_una_recomendacion_de_los_datos_de_prueba(nav, bd, navegador):
    nav.login('admin')
    rec = bd.execute("SELECT * FROM recomendacion WHERE id_recomendacion = 5").fetchone()
    pagina = nav.get('/consultas/recomendacion/5').get_data(as_text=True)
    assert 'Recomendación #5' in pagina and 'Recomendación de los datos de prueba' in pagina
    assert 'Revisión inmediata por alteraciones múltiples' in pagina and 'AL_MENOS' in pagina
    assert f"explicaciones/{rec['mongo_explicacion_id']}" in pagina
    for e in evidencia(bd, 5):
        assert f"#{e['id_evidencia']}" in pagina

    auditor = navegador().login('auditor')
    assert auditor.get('/consultas/recomendacion/5').status_code == 200
    assert nav.get('/consultas/recomendacion/999999').status_code == 404
    # La consulta 6 no es de un paciente de helen.rostova: no puede ver la recomendación
    assert navegador().login('helen.rostova').get('/consultas/recomendacion/5').status_code == 403


def test_la_pantalla_de_evaluacion_solo_muestra_recomendaciones_de_su_consulta(nav):
    nav.login('helen.rostova')
    pagina = nav.get('/consultas/85/evaluacion?generadas=5,abc').get_data(as_text=True)  # la 5 es de la consulta 6
    assert 'Recomendación #5' not in pagina and 'No hay recomendaciones que mostrar' in pagina


def test_decidir_desde_el_detalle_regresa_al_detalle(nav, bd, consulta_nueva):
    nav.login('helen.rostova')
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'PAS', '150')
    [rec] = nuevas(bd, inicio, 'RC-03')
    r = nav.post(f"/consultas/recomendacion/{rec['id_recomendacion']}/decidir", tipo='rechazada', volver='recomendacion',
                 justificacion='La saturación se recuperó al reposicionar el sensor.')
    pagina = r.get_data(as_text=True)
    assert f"Recomendación #{rec['id_recomendacion']}" in pagina and 'Rechazada' in pagina
    assert 'decision_medica #' in pagina and 'DECISION_MEDICA' in pagina
