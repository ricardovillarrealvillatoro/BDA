"""Decisión médica: aceptar, modificar o rechazar con justificación; una sola vez y solo el médico tratante."""
import psycopg
import pytest

from tests.test_motor import nuevas, tope


@pytest.fixture
def recomendacion(nav, bd, consulta_nueva):
    """Recomendación RC-03 recién generada en una consulta nueva de helen.rostova, pendiente de decisión."""
    nav.login('helen.rostova')
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    nav.registrar_signo(consulta_nueva, 'PAS', '150')
    [rec] = nuevas(bd, inicio, 'RC-03')
    return rec['id_recomendacion']


def decidir(nav, id_rec, **datos):
    return nav.post(f'/consultas/recomendacion/{id_rec}/decidir', **datos)


def decisiones(bd, id_rec):
    return bd.execute("SELECT * FROM decision_medica WHERE id_recomendacion = %s", (id_rec,)).fetchall()


def test_aceptar_con_justificacion(nav, bd, recomendacion):
    r = decidir(nav, recomendacion, tipo='aceptada', justificacion='  Se inicia oxígeno y se revalora en 30 min.  ')
    assert any('Decisión registrada: recomendación aceptada' in m for m in nav.flashes(r))
    [d] = decisiones(bd, recomendacion)
    assert d['tipo'] == 'aceptada' and d['justificacion'] == 'Se inicia oxígeno y se revalora en 30 min.'
    aud = bd.execute("""SELECT a.ip, u.username FROM auditoria a JOIN usuario u USING (id_usuario)
                        WHERE a.tabla = 'DECISION_MEDICA' AND a.id_registro = %s AND a.accion = 'INSERT'""",
                     (str(d['id_decision']),)).fetchone()
    assert aud['username'] == 'helen.rostova' and str(aud['ip']) == '10.0.0.7'

    # Ya atendida: la tarjeta muestra la decisión y ya no ofrece el formulario
    pagina = nav.get(f'/consultas/recomendacion/{recomendacion}').get_data(as_text=True)
    assert 'Aceptada' in pagina and 'Registrar decisión' not in pagina


def test_modificar_exige_la_accion_final(nav, bd, recomendacion):
    r = decidir(nav, recomendacion, tipo='modificada', justificacion='La PAS se explica por dolor agudo.')
    assert any('Describa la acción final' in m for m in nav.flashes(r)) and decisiones(bd, recomendacion) == []
    decidir(nav, recomendacion, tipo='modificada', justificacion='La PAS se explica por dolor agudo.',
            accion_final='Oxígeno por puntas nasales y analgesia; sin antihipertensivo por ahora.')
    [d] = decisiones(bd, recomendacion)
    assert d['tipo'] == 'modificada' and d['accion_final'].startswith('Oxígeno por puntas')


@pytest.mark.parametrize('datos, mensaje', [
    ({'justificacion': 'Justificación suficiente.'}, 'Elija si acepta, modifica o rechaza'),
    ({'tipo': 'ignorada', 'justificacion': 'Justificación suficiente.'}, 'Elija si acepta, modifica o rechaza'),
    ({'tipo': 'rechazada', 'justificacion': 'corta'}, 'mínimo 10 caracteres'),
    ({'tipo': 'rechazada', 'justificacion': '          '}, 'mínimo 10 caracteres'),
])
def test_validaciones_en_flask(nav, bd, recomendacion, datos, mensaje):
    r = decidir(nav, recomendacion, **datos)
    assert any(mensaje in m for m in nav.flashes(r))
    assert decisiones(bd, recomendacion) == []


def test_no_se_puede_responder_dos_veces(nav, bd, recomendacion):
    decidir(nav, recomendacion, tipo='rechazada', justificacion='El sensor estaba mal colocado.')
    r = decidir(nav, recomendacion, tipo='aceptada', justificacion='Segundo intento por doble clic.')
    assert any('ya fue respondida (rechazada) por Helen Rostova' in m for m in nav.flashes(r))
    [d] = decisiones(bd, recomendacion)
    assert d['tipo'] == 'rechazada'


def test_la_base_rechaza_una_segunda_decision(bd, recomendacion):
    llamada = "CALL sp_registrar_decision_medica(%s, 4, 'aceptada', 'Justificación suficiente.', NULL)"
    bd.execute(llamada, (recomendacion,))
    with pytest.raises(psycopg.errors.UniqueViolation, match='ya fue respondida'):
        with bd.transaction():
            bd.execute(llamada, (recomendacion,))
    # Aun saltándose el procedimiento, la restricción UNIQUE lo impide
    with pytest.raises(psycopg.errors.UniqueViolation):
        with bd.transaction():
            bd.execute("""INSERT INTO decision_medica (id_recomendacion, id_medico, tipo, justificacion)
                          VALUES (%s, 4, 'rechazada', 'Insert directo a la tabla.')""", (recomendacion,))


@pytest.mark.parametrize('sentencia', ["UPDATE decision_medica SET tipo = 'rechazada' WHERE id_decision = 1",
                                       "DELETE FROM decision_medica WHERE id_decision = 1"])
def test_la_decision_es_definitiva(bd, sentencia):
    with pytest.raises(psycopg.Error, match='son definitivas'):
        with bd.transaction():
            bd.execute(sentencia)


@pytest.mark.parametrize('medico, tipo, justificacion, accion, mensaje', [
    (6, 'aceptada', 'Justificación suficiente.', None, 'Solo el médico tratante'),
    (2, 'aceptada', 'Justificación suficiente.', None, 'Solo un médico activo'),   # 2 = auditor, no es médico
    (24, 'aceptada', 'Justificación suficiente.', None, 'Solo un médico activo'),  # médico dado de baja
    (4, 'aceptada', 'corta', None, 'mínimo 10 caracteres'),
    (4, 'modificada', 'Justificación suficiente.', '  ', 'acción final'),
    (4, 'otra', 'Justificación suficiente.', None, 'Elija si acepta'),
])
def test_validaciones_en_el_procedimiento(bd, recomendacion, medico, tipo, justificacion, accion, mensaje):
    with pytest.raises(psycopg.Error, match=mensaje):
        with bd.transaction():
            bd.execute("CALL sp_registrar_decision_medica(%s, %s, %s, %s, %s)",
                       (recomendacion, medico, tipo, justificacion, accion))


def test_consulta_cerrada(bd, recomendacion):
    bd.execute("""UPDATE encuentro SET estado = 'cerrado', fecha_fin = now()
                  WHERE id_encuentro = (SELECT id_encuentro FROM recomendacion WHERE id_recomendacion = %s)""",
               (recomendacion,))
    with pytest.raises(psycopg.Error, match='ya no está abierta'):
        with bd.transaction():
            bd.execute("CALL sp_registrar_decision_medica(%s, 4, 'aceptada', 'Justificación suficiente.', NULL)",
                       (recomendacion,))


def test_otro_medico_no_puede_decidir(recomendacion, navegador, bd):
    otro = navegador().login('jorge.salinas')
    r = decidir(otro, recomendacion, tipo='aceptada', justificacion='No soy el médico tratante.')
    assert r.status_code == 403 and decisiones(bd, recomendacion) == []
