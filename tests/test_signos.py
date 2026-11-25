"""Signos vitales: captura (PostgreSQL + MongoDB), validaciones, permisos y lectura para las gráficas."""
import html
import json
import re

from bson import ObjectId


def serie(bd, id_encuentro, codigo):
    return bd.execute("""
        SELECT s.* FROM serie_signos_ref s JOIN tipo_signo_vital t USING (id_tipo_signo)
        WHERE s.id_encuentro = %s AND t.codigo = %s""", (id_encuentro, codigo)).fetchone()


def datos_grafica(respuesta):
    m = re.search(r'data-signos="([^"]+)"', respuesta.get_data(as_text=True))
    return json.loads(html.unescape(m.group(1))) if m else []


def test_captura_en_serie_existente(nav, bd, mdb):
    nav.login('helen.rostova')
    s = serie(bd, 85, 'SPO2')
    antes = len(mdb.series_signos.find_one({'_id': ObjectId(s['mongo_serie_id'])})['mediciones'])

    r = nav.registrar_signo(85, 'SPO2', '86')
    assert any('86 % registrado (CRÍTICO)' in f for f in nav.flashes(r))

    doc = mdb.series_signos.find_one({'_id': ObjectId(s['mongo_serie_id'])})
    assert len(doc['mediciones']) == antes + 1
    ultima = doc['mediciones'][-1]
    assert ultima['v'] == 86 and ultima['dispositivo'] == 'Oxímetro de pulso' and ultima['id_usuario']
    assert serie(bd, 85, 'SPO2')['id_serie'] == s['id_serie']  # no crea otra serie

    aud = bd.execute("SELECT * FROM auditoria WHERE tabla = 'SIGNO_VITAL' ORDER BY id_auditoria DESC LIMIT 1").fetchone()
    assert aud['valores_nuevos']['valor'] == 86 and aud['valores_nuevos']['estado'] == 'critico'
    assert str(aud['ip']) == '10.0.0.7' and aud['id_usuario'] is not None


def test_captura_crea_serie_y_conserva_dispositivo_por_medicion(nav, bd, mdb):
    nav.login('helen.rostova')
    bd.execute("""DELETE FROM serie_signos_ref WHERE id_encuentro = 85
                  AND id_tipo_signo = (SELECT id_tipo_signo FROM tipo_signo_vital WHERE codigo = 'FR')""")
    nav.registrar_signo(85, 'FR', '24', '2026-10-17T14:30')
    nav.registrar_signo(85, 'FR', '22', '2026-10-17T14:40', dispositivo='Monitor <b>X</b>')

    s = serie(bd, 85, 'FR')
    doc = mdb.series_signos.find_one({'_id': ObjectId(s['mongo_serie_id'])})
    assert doc['id_serie'] == s['id_serie'] and str(s['fecha_inicio']) == '2026-10-17 14:30:00'
    assert s['dispositivo'] == doc['dispositivo'] == 'Oxímetro de pulso'  # el primero registrado
    assert [m['dispositivo'] for m in doc['mediciones']] == ['Oxímetro de pulso', 'Monitor <b>X</b>']

    r = nav.get('/consultas/85')
    fr = next(d for d in datos_grafica(r) if d['codigo'] == 'FR')
    assert [p[3] for p in fr['puntos']] == ['Oxímetro de pulso', 'Monitor <b>X</b>']
    assert '<b>X</b>' not in r.get_data(as_text=True)  # llega escapado


def test_validaciones_del_procedimiento(nav):
    nav.login('helen.rostova')
    casos = [('SPO2', '150', '', 'no es un valor posible'),
             ('TEMP', '20', '', '20 °C no es un valor posible'),
             ('FC', '80', '2026-10-01T10:00', 'anterior al inicio'),
             ('FC', '80', '2030-01-01T10:00', 'fecha futura'),
             ('FC', 'abc', '', 'valor numérico')]
    for codigo, valor, fecha, esperado in casos:
        mensajes = nav.flashes(nav.registrar_signo(85, codigo, valor, fecha))
        assert any(esperado in m for m in mensajes), (codigo, valor, mensajes)


def test_permisos_y_consulta_cerrada(nav, navegador):
    nav.login('helen.rostova')
    assert nav.registrar_signo(86, 'FC', '80').status_code == 403  # consulta de otro médico
    assert any('ya no está abierta' in m for m in nav.flashes(nav.registrar_signo(1, 'FC', '80')))

    auditor = navegador().login('auditor')
    cuerpo = auditor.get('/consultas/85').get_data(as_text=True)
    assert 'data-signos=' in cuerpo and 'Registrar signo vital' not in cuerpo
    assert auditor.registrar_signo(85, 'FC', '80').status_code == 403


def test_mongo_caido_no_deja_nada_en_postgres(nav, bd, apagar_mongo):
    nav.login('helen.rostova')
    bd.execute("""DELETE FROM serie_signos_ref WHERE id_encuentro = 85
                  AND id_tipo_signo = (SELECT id_tipo_signo FROM tipo_signo_vital WHERE codigo = 'PAS')""")
    antes = bd.execute("SELECT count(*) AS n FROM auditoria WHERE tabla = 'SIGNO_VITAL'").fetchone()['n']
    apagar_mongo()
    assert any('MongoDB no está disponible' in m for m in nav.flashes(nav.registrar_signo(85, 'PAS', '150')))
    assert serie(bd, 85, 'PAS') is None
    assert bd.execute("SELECT count(*) AS n FROM auditoria WHERE tabla = 'SIGNO_VITAL'").fetchone()['n'] == antes
    r = nav.get('/consultas/85')
    assert r.status_code == 200 and 'No se pudo leer MongoDB' in r.get_data(as_text=True)


def test_expediente_y_panel(nav):
    nav.login('helen.rostova')
    r = nav.get('/pacientes/1')
    consultas = {p[2] for s in datos_grafica(r) for p in s['puntos']}
    assert r.status_code == 200 and len(consultas) > 1
    assert 'Ver gráficas y registrar signos vitales' in nav.get('/?encuentro=85').get_data(as_text=True)
