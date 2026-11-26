"""Asistente por reglas: sigue el flujo de PostgreSQL, reconoce solo palabras clave y no inventa ni escribe datos."""
import pytest

from tests.test_motor import nuevas, tope


def chat(nav, **datos):
    r = nav.c.post('/asistente/mensaje', data={'csrf_token': nav.csrf(), **datos})
    assert r.status_code == 200, r.status_code
    return r.get_json()


def textos(respuesta):
    return '\n'.join(m['texto'] for m in respuesta['mensajes'])


def elegir(nav, respuesta, contiene):
    i = next(i for i, t in enumerate(respuesta['opciones']) if contiene in t)
    return chat(nav, opcion=str(i))


@pytest.fixture
def medico(nav):
    nav.login('helen.rostova')
    return nav


def test_inicio_y_flujo_por_opciones(medico):
    r = chat(medico, reiniciar='1')
    assert 'asistente de MedAssist' in textos(r) and 'Mis consultas abiertas' in r['opciones']
    r = elegir(medico, r, 'Mis consultas abiertas')
    assert any('consulta #85' in o for o in r['opciones']) and 'Volver al inicio' in r['opciones']
    r = elegir(medico, r, 'consulta #85')
    assert 'consulta #85' in textos(r) and r['mensajes'][-1]['enlace']['url'].endswith('/consultas/85')
    r = elegir(medico, r, 'Resumen')
    assert 'Antecedentes activos' in textos(r) and 'Medicación vigente' in textos(r)
    r = elegir(medico, r, 'Ver otra cosa')
    r = elegir(medico, r, 'Laboratorio')
    assert 'Hemoglobina A1c' in textos(r) or 'Glucosa' in textos(r)


def test_texto_libre_por_palabras_clave_y_numeros(medico, bd):
    chat(medico, reiniciar='1')
    r = chat(medico, texto='¿QUÉ ERES?')                    # sin acentos ni mayúsculas
    assert 'no una inteligencia artificial' in textos(r) and r['entendido']
    r = chat(medico, texto='menú')
    r = chat(medico, texto='1')                              # el número elige la opción 1
    assert 'consultas abiertas' in textos(r)
    r = elegir(medico, r, 'consulta #85')
    r = chat(medico, texto='quiero ver la saturación')      # palabra clave de «Signos vitales»
    assert 'Saturación de oxígeno:' in textos(r)


def test_no_entiende_lo_que_no_esta_en_el_flujo(medico, bd):
    r0 = chat(medico, reiniciar='1')
    r = chat(medico, texto='diagnostícame una neumonía')
    assert not r['entendido'] and 'No entendí' in textos(r) and r['opciones'] == r0['opciones']
    fila = bd.execute("""SELECT * FROM chatbot_mensaje WHERE id_usuario = 4 ORDER BY id_mensaje DESC LIMIT 1""").fetchone()
    assert fila['entrada'] == 'diagnostícame una neumonía' and not fila['reconocido'] and fila['nodo_origen'] == 'inicio'
    assert not chat(medico, opcion='99')['entendido']       # una opción que no se mostró no hace nada


def test_explica_una_recomendacion_pendiente(medico, bd, consulta_nueva):
    inicio = tope(bd)
    medico.registrar_signo(consulta_nueva, 'SPO2', '86')
    medico.registrar_signo(consulta_nueva, 'PAS', '150')
    [rec] = nuevas(bd, inicio, 'RC-03')
    chat(medico, reiniciar='1')
    r = chat(medico, texto='pendientes')
    assert 'pendiente(s)' in textos(r)
    r = elegir(medico, r, f"#{rec['id_recomendacion']} RC-03")
    assert 'Regla RC-03 v1' in textos(r) and 'CRÍTICO' in textos(r)
    assert r['mensajes'][-1]['enlace']['url'].endswith(f"/consultas/recomendacion/{rec['id_recomendacion']}")


def test_concordancia_del_medico(medico):
    chat(medico, reiniciar='1')
    r = chat(medico, texto='mi concordancia')
    assert 'Concordancia:' in textos(r) and 'Aceptadas' in textos(r)


def test_no_muestra_pacientes_ajenos_ni_escribe_datos(medico, bd):
    conteo = """SELECT (SELECT count(*) FROM recomendacion) r, (SELECT count(*) FROM decision_medica) d,
                       (SELECT count(*) FROM resultado) l, (SELECT count(*) FROM diagnostico) x"""
    antes = bd.execute(conteo).fetchone()
    chat(medico, reiniciar='1')
    # Aunque alguien altere la sesión para apuntar a la consulta 86 (de otro médico), no recibe sus datos
    with medico.c.session_transaction() as s:
        s['chat'] = {'nodo': 'paciente', 'encuentro': 86,
                     'opciones': [{'texto': 'Resumen', 'ir': 'paciente_resumen'}]}
    r = chat(medico, opcion='0')
    assert 'Primero elija un paciente' in textos(r) and 'Antecedentes' not in textos(r)
    denegado = bd.execute("""SELECT * FROM bitacora_acceso WHERE id_usuario = 4 AND id_encuentro = 86
                             ORDER BY id_acceso DESC LIMIT 1""").fetchone()
    assert denegado and not denegado['permitido']
    for t in ['consultas', '1', 'resumen', 'signos', 'menu', 'pendientes', 'como registro', 'que eres']:
        chat(medico, texto=t)
    assert bd.execute(conteo).fetchone() == antes


def test_permisos_y_csrf(navegador):
    assert navegador().login('auditor').c.post('/asistente/mensaje', data={'reiniciar': '1'}).status_code in (400, 403)
    auditor = navegador().login('auditor')
    assert auditor.post('/asistente/mensaje', reiniciar='1').status_code == 403
    assert 'id="asistente"' not in auditor.get('/consultas/85').get_data(as_text=True)
    medico = navegador().login('helen.rostova')
    assert medico.c.post('/asistente/mensaje', data={'reiniciar': '1'}).status_code == 400   # sin token CSRF
    assert 'id="asistente"' in medico.get('/consultas/85').get_data(as_text=True)
