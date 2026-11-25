"""Laboratorio: casos extremos de la captura de resultados y de la integridad de las órdenes."""
import psycopg
import pytest

POTASIO, CREATININA, HEMOGLOBINA, GLUCOSA, RX = 7, 6, 9, 1, 13  # prueba


def orden(bd, id_encuentro, *pruebas):
    """Orden con sus pruebas (detalles) en la consulta; devuelve (id_orden, [id_detalle, ...])."""
    o = bd.execute("""INSERT INTO orden_medica (id_encuentro, id_medico, prioridad)
                      SELECT id_encuentro, id_medico, 'rutina' FROM encuentro WHERE id_encuentro = %s RETURNING id_orden""",
                   (id_encuentro,)).fetchone()['id_orden']
    detalles = [bd.execute("INSERT INTO detalle_orden (id_orden, id_prueba) VALUES (%s, %s) RETURNING id_detalle",
                           (o, p)).fetchone()['id_detalle'] for p in pruebas]
    return o, detalles


def capturar(nav, id_detalle, valor, texto=''):
    r = nav.post(f'/lab/{id_detalle}/capturar', valor_numerico=valor, valor_texto=texto)
    return nav.flashes(r)


def resultados(bd, id_detalle):
    return bd.execute("SELECT * FROM resultado WHERE id_detalle = %s", (id_detalle,)).fetchall()


@pytest.fixture
def lab(nav):
    nav.login('helen.rostova')
    return nav


@pytest.mark.parametrize('valor, mensaje', [
    ('', 'Capture el valor numérico'),
    ('abc', '«abc» no es un número válido'),
    ('nan', 'no es un número válido'),
    ('-1.5', 'no puede ser negativo'),
    ('520', 'no es plausible'),          # potasio: 520 en lugar de 5.20
])
def test_valores_invalidos(lab, bd, valor, mensaje):
    _, [d] = orden(bd, 88, POTASIO)
    assert any(mensaje in m for m in capturar(lab, d, valor)), mensaje
    assert resultados(bd, d) == []
    assert bd.execute("SELECT estado FROM detalle_orden WHERE id_detalle = %s", (d,)).fetchone()['estado'] == 'pendiente'


def test_coma_decimal_y_comentario(lab, bd):
    _, [d] = orden(bd, 88, POTASIO)
    capturar(lab, d, '4,2', 'Muestra sin hemólisis')
    [r] = resultados(bd, d)
    assert float(r['valor_numerico']) == 4.2 and r['valor_texto'] == 'Muestra sin hemólisis'


def test_resultado_duplicado(lab, bd):
    _, [d] = orden(bd, 88, POTASIO)
    capturar(lab, d, '4.2')
    assert any('ya tiene resultado' in m for m in capturar(lab, d, '4.3'))
    assert len(resultados(bd, d)) == 1
    # También directo en la base, aunque se salte la pantalla
    with pytest.raises(psycopg.errors.UniqueViolation, match='ya tiene resultado'):
        with bd.transaction():
            bd.execute("CALL sp_registrar_resultado_laboratorio(%s, 4.4, NULL, 4, NULL, NULL)", (d,))


def test_orden_o_prueba_cancelada(lab, bd):
    o, [d1, d2] = orden(bd, 88, POTASIO, CREATININA)
    bd.execute("UPDATE detalle_orden SET estado = 'cancelada' WHERE id_detalle = %s", (d1,))
    assert any('fue cancelada' in m for m in capturar(lab, d1, '4.2'))
    bd.execute("UPDATE orden_medica SET estado = 'cancelada' WHERE id_orden = %s", (o,))
    assert any('fue cancelada' in m for m in capturar(lab, d2, '1.0'))
    assert resultados(bd, d1) == resultados(bd, d2) == []


def test_consulta_cancelada_cancela_sus_pruebas(lab, bd):
    # Consulta nueva sin información clínica: se puede cancelar y sus pruebas pendientes quedan canceladas
    paciente = bd.execute("""SELECT id_paciente FROM encuentro WHERE id_medico = 4 GROUP BY id_paciente
                             HAVING bool_and(estado <> 'abierto') ORDER BY id_paciente LIMIT 1""").fetchone()['id_paciente']
    e = bd.execute("""INSERT INTO encuentro (id_paciente, id_medico, tipo, motivo) VALUES (%s, 4, 'consulta', 'Prueba de cancelación')
                      RETURNING id_encuentro""", (paciente,)).fetchone()['id_encuentro']
    _, [d] = orden(bd, e, POTASIO)
    bd.execute("CALL sp_cancelar_encuentro(%s, 'Abierta por error en la prueba')", (e,))
    assert any('fue cancelada' in m for m in capturar(lab, d, '4.2'))


def test_solo_pruebas_de_laboratorio(lab, bd):
    _, [d] = orden(bd, 85, RX)
    assert any('no es una prueba de laboratorio' in m for m in capturar(lab, d, '1'))
    assert f'/lab/{d}/capturar' not in lab.get('/lab/').get_data(as_text=True)  # no aparece en pendientes


@pytest.mark.parametrize('prueba, valor, estado, mensaje', [
    (POTASIO, '4.2', 'normal', '(normal)'),
    (POTASIO, '5.8', 'fuera_rango', '(fuera de rango)'),
    (POTASIO, '7.2', 'critico', '(crítico)'),
    (POTASIO, '2.1', 'critico', '(crítico)'),     # crítico por abajo
    (GLUCOSA, '100', 'normal', '(normal)'),       # en el límite del rango: normal
    (GLUCOSA, '100.1', 'fuera_rango', '(fuera de rango)'),
])
def test_fuera_de_rango_y_critico(lab, bd, prueba, valor, estado, mensaje):
    _, [d] = orden(bd, 88, prueba)
    assert any(mensaje in m for m in capturar(lab, d, valor))
    [r] = resultados(bd, d)
    assert bd.execute("SELECT fn_estado_resultado(%s) AS e", (r['id_resultado'],)).fetchone()['e'] == estado
    assert bd.execute("SELECT estado_resultado FROM vw_resultados_laboratorio WHERE id_detalle = %s",
                      (d,)).fetchone()['estado_resultado'] == estado


def test_rango_de_referencia_segun_sexo(lab, bd):
    # Hemoglobina 13 g/dL: normal en mujer (12–15.5), fuera de rango en hombre (13.5–17.5)
    sexos = bd.execute("""SELECT e.id_encuentro, p.sexo FROM encuentro e JOIN paciente p USING (id_paciente)
                          WHERE e.id_encuentro IN (85, 88)""").fetchall()
    esperado = {'F': 'normal', 'M': 'fuera_rango'}
    for fila in sexos:
        _, [d] = orden(bd, fila['id_encuentro'], HEMOGLOBINA)
        capturar(lab, d, '13')
        assert bd.execute("SELECT estado_resultado FROM vw_resultados_laboratorio WHERE id_detalle = %s",
                          (d,)).fetchone()['estado_resultado'] == esperado[fila['sexo']]


def test_la_orden_se_completa_al_reportar_todas_sus_pruebas(lab, bd):
    o, [d1, d2] = orden(bd, 88, POTASIO, CREATININA)
    capturar(lab, d1, '4.2')
    assert bd.execute("SELECT estado FROM orden_medica WHERE id_orden = %s", (o,)).fetchone()['estado'] == 'en_proceso'
    capturar(lab, d2, '0.9')
    assert bd.execute("SELECT estado FROM orden_medica WHERE id_orden = %s", (o,)).fetchone()['estado'] == 'completada'
