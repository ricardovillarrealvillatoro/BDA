"""Motor multimodal: reglas que combinan genómica e imagen (MongoDB) con datos de PostgreSQL."""
import pytest
from bson import ObjectId
from psycopg.types.json import Jsonb

from app.estudios import marcadores, relevancia_marcador
from tests.test_motor import evidencia, nuevas, tope

HEMOGLOBINA, RX = 9, 13  # prueba


def capturar_hemoglobina(nav, bd, id_encuentro, valor):
    o = bd.execute("""INSERT INTO orden_medica (id_encuentro, id_medico, prioridad)
                      SELECT id_encuentro, id_medico, 'urgente' FROM encuentro WHERE id_encuentro = %s RETURNING id_orden""",
                   (id_encuentro,)).fetchone()['id_orden']
    d = bd.execute("INSERT INTO detalle_orden (id_orden, id_prueba) VALUES (%s, %s) RETURNING id_detalle",
                   (o, HEMOGLOBINA)).fetchone()['id_detalle']
    return nav.post(f'/lab/{d}/capturar', valor_numerico=valor)


@pytest.fixture
def consulta_paciente_21(bd):
    """Consulta abierta nueva de admin para el paciente 21 (warfarina + CYP2C9 *2/*3, VKORC1 G/A).
    Se cierra la 92 dentro de la transacción de la prueba, así no importa lo que un ensayo haya dejado en ella."""
    bd.execute("UPDATE encuentro SET estado = 'cerrado', fecha_fin = now() WHERE id_encuentro = 92")
    return bd.execute("""INSERT INTO encuentro (id_paciente, id_medico, tipo, motivo, fecha_inicio)
                         VALUES (21, 1, 'consulta', 'Control de anticoagulación (prueba)', LOCALTIMESTAMP - INTERVAL '1 hour')
                         RETURNING id_encuentro""").fetchone()['id_encuentro']


def version_activa(bd, codigo):
    return bd.execute("""SELECT vr.id_version_regla FROM version_regla vr JOIN regla_clinica rc USING (id_regla)
                         WHERE rc.codigo = %s AND vr.estado = 'activa'""", (codigo,)).fetchone()['id_version_regla']


# ---------------------------------------------------------------------------------------------
# Genómica: RC-31 = warfarina (PostgreSQL) + variante de riesgo CYP2C9/VKORC1 (MongoDB) + hemoglobina < 12
# Consulta 92: paciente 21 con warfarina y farmacogenómica CYP2C9 *2/*3, VKORC1 G/A (sensibilidad alta)
# ---------------------------------------------------------------------------------------------
def test_una_recomendacion_con_medicamento_genomica_y_laboratorio(nav, bd, mdb, consulta_paciente_21):
    nav.login('admin')                       # médico tratante
    inicio = tope(bd)
    r = capturar_hemoglobina(nav, bd, consulta_paciente_21, '10.5')
    [rec] = nuevas(bd, inicio, 'RC-31')
    assert rec['id_encuentro'] == consulta_paciente_21 and rec['prioridad_asignada'] == 'alta'
    assert 'Resultado de la evaluación' in r.get_data(as_text=True)

    ev = {(e['variable'], e['valor_observado'][:6] if e['valor_observado'] else None): e
          for e in evidencia(bd, rec['id_recomendacion'])}
    fuentes = {e['variable'] for e in ev.values() if e['cumplida']}
    assert fuentes == {'MED_ATC', 'VAR_RIESGO', 'HEMOGLOBINA'}        # tres fuentes en una sola recomendación
    gen = next(e for e in ev.values() if e['variable'] == 'VAR_RIESGO' and e['valor_observado'].startswith('CYP2C9'))
    assert gen['cumplida'] and gen['id_estudio_genomico'] and gen['mongo_doc_id']
    assert '*2/*3' in gen['valor_observado'] and 'Metabolizador lento' in gen['valor_observado']
    lab = next(e for e in ev.values() if e['variable'] == 'HEMOGLOBINA')
    assert lab['id_resultado'] and lab['valor_observado'] == '10.5'

    doc = mdb.evidencias.find_one({'_id': ObjectId(gen['mongo_doc_id'])})
    assert doc['fuente'] == 'variante' and doc['id_estudio_genomico'] == gen['id_estudio_genomico']
    assert [(m['gen'], m['marcador'], m['relevancia']) for m in doc['datos']] == [('CYP2C9', '*2/*3', 'riesgo')]
    estudio = bd.execute("SELECT mongo_variantes_id FROM estudio_genomico WHERE id_estudio_genomico = %s",
                         (gen['id_estudio_genomico'],)).fetchone()
    assert doc['mongo_variantes_id'] == estudio['mongo_variantes_id']

    exp = mdb.explicaciones.find_one({'_id': ObjectId(rec['mongo_explicacion_id'])})
    assert any('variante genómica' in p for p in exp['razonamiento'])
    assert exp['disparador']['marcadores_genomicos'] >= 3
    pagina = nav.get(f"/consultas/recomendacion/{rec['id_recomendacion']}").get_data(as_text=True)
    assert 'estudio_genomico #' in pagina and 'CYP2C9 *2/*3 (riesgo)' in pagina


def test_sin_hemoglobina_baja_no_se_dispara(nav, bd, consulta_paciente_21):
    # La regla usa la última hemoglobina del paciente en 72 h: si es normal no se dispara, aunque antes
    # hubiera una baja (por ejemplo, la que deja un ensayo de la demostración)
    nav.login('admin')
    inicio = tope(bd)
    capturar_hemoglobina(nav, bd, consulta_paciente_21, '13.8')
    nav.post(f'/consultas/{consulta_paciente_21}/evaluar')
    assert nuevas(bd, inicio, 'RC-31') == []


def test_la_base_solo_acepta_marcadores_del_paciente(bd):
    # Un marcador "de riesgo" de otro paciente (18) no cuenta en la consulta 92 aunque Flask lo mande
    g = bd.execute("SELECT id_estudio_genomico, mongo_variantes_id FROM estudio_genomico WHERE id_paciente = 18").fetchone()
    falso = [{'id_estudio_genomico': g['id_estudio_genomico'], 'mongo_variantes_id': g['mongo_variantes_id'],
              'gen': 'CYP2C9', 'marcador': '*3/*3', 'relevancia': 'riesgo'}]
    with bd.cursor() as cur:
        cur.execute("CALL sp_evaluar_reglas_encuentro(92, '[]', %s, '[]', %s, NULL, NULL)",  # 92 sigue abierta aquí
                    (Jsonb(falso), version_activa(bd, 'RC-31')))
        cur.execute("SELECT count(*) AS n FROM tmp_variantes")
        assert cur.fetchone()['n'] == 0


@pytest.mark.parametrize('m, esperado', [
    ({'diplotipo': '*1/*1'}, 'normal'), ({'diplotipo': '*2/*3'}, 'riesgo'),
    ({'clasificacion_acmg': 'Patogénica'}, 'riesgo'), ({'clasificacion_acmg': 'Significado incierto'}, 'incierta'),
    ({'clasificacion_acmg': 'Probablemente benigna'}, 'normal'),
    ({'fenotipo': 'Sensibilidad habitual a warfarina'}, 'normal'), ({'fenotipo': 'Sensibilidad alta a warfarina'}, 'riesgo'),
    ({'genotipo': 'C/C'}, 'incierta'), ({'relevancia': 'normal', 'clasificacion_acmg': 'Patogénica'}, 'normal'),
])
def test_relevancia_de_los_marcadores(m, esperado):
    assert relevancia_marcador(m) == esperado


def test_marcadores_normalizados_de_un_documento(mdb, bd):
    g = bd.execute("SELECT mongo_variantes_id FROM estudio_genomico WHERE id_paciente = 21").fetchone()
    doc = mdb.variantes_genomicas.find_one({'_id': ObjectId(g['mongo_variantes_id'])})
    assert [(m['gen'], m['relevancia']) for m in marcadores(doc)] == [('CYP2C9', 'riesgo'), ('VKORC1', 'riesgo'),
                                                                     ('CYP4F2', 'incierta')]


# ---------------------------------------------------------------------------------------------
# Imagen: RC-81 = hallazgo pulmonar R91 en un estudio (MongoDB) + SpO2 < 92 (MongoDB)
# ---------------------------------------------------------------------------------------------
def registrar_rx(nav, bd, id_encuentro, hallazgos):
    nav.post(f'/consultas/{id_encuentro}/orden', pruebas=[str(RX)], prioridad='urgente')
    d = bd.execute("""SELECT d.id_detalle FROM detalle_orden d JOIN orden_medica o USING (id_orden)
                      WHERE o.id_encuentro = %s AND d.id_prueba = %s ORDER BY d.id_detalle DESC LIMIT 1""",
                   (id_encuentro, RX)).fetchone()['id_detalle']
    return nav.post(f'/estudios/imagen/{d}', uri_pacs=f'pacs://medassist/estudios/rx-{d}', series='PA',
                    imagenes='1', conclusion='Opacidad basal derecha.', hallazgos=hallazgos)


def test_hallazgo_de_imagen_mas_signo_vital(nav, bd, mdb, consulta_nueva):
    nav.login('helen.rostova')
    r = registrar_rx(nav, bd, consulta_nueva, ['R91'])
    assert any('hallazgos: R91' in m for m in nav.flashes(r))
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'SPO2', '90')
    [rec] = nuevas(bd, inicio, 'RC-81')

    ev = {e['variable']: e for e in evidencia(bd, rec['id_recomendacion'])}
    img, spo2 = ev['IMG_HALLAZGO'], ev['SPO2']
    assert img['cumplida'] and img['id_estudio_imagen'] and img['valor_observado'].startswith('R91')
    assert spo2['cumplida'] and spo2['id_serie']
    doc = mdb.evidencias.find_one({'_id': ObjectId(img['mongo_doc_id'])})
    assert doc['fuente'] == 'imagen' and [h['codigo'] for h in doc['datos']] == ['R91']
    assert doc['uri_pacs'].startswith('pacs://medassist/estudios/rx-')

    pagina = nav.get(f'/pacientes/{bd.execute("SELECT id_paciente FROM encuentro WHERE id_encuentro = %s", (consulta_nueva,)).fetchone()["id_paciente"]}')
    assert 'R91' in pagina.get_data(as_text=True)


def test_estudio_sin_hallazgos_no_dispara(nav, bd, consulta_nueva):
    nav.login('helen.rostova')
    registrar_rx(nav, bd, consulta_nueva, [])
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'SPO2', '90')
    assert nuevas(bd, inicio, 'RC-81') == []


def test_hallazgo_que_no_esta_en_el_catalogo(nav, bd, consulta_nueva):
    nav.login('helen.rostova')
    r = registrar_rx(nav, bd, consulta_nueva, ['R99.9'])
    assert any('no están en el catálogo' in m for m in nav.flashes(r))
    assert bd.execute("""SELECT count(*) AS n FROM estudio_imagen ei JOIN detalle_orden d USING (id_detalle)
                         JOIN orden_medica o USING (id_orden) WHERE o.id_encuentro = %s""",
                      (consulta_nueva,)).fetchone()['n'] == 0


# ---------------------------------------------------------------------------------------------
# Editor de reglas: validación y prueba con escenarios que incluyen genómica e imagen
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize('variable, codigo, mensaje', [
    ('IMG_HALLAZGO', 'R99', 'no coincide con ningún código CIE-10'),
    ('VAR_RIESGO', 'cyp 2c9!', 'debe ser un gen'),
])
def test_validacion_de_condiciones_multimodales(bd, variable, codigo, mensaje):
    problemas = bd.execute("""SELECT fn_problemas_condicion(v.id_variable, o.id_operador, NULL, NULL, %s, NULL) AS p
                              FROM variable_clinica v, operador o WHERE v.codigo = %s AND o.simbolo = 'existe'""",
                           (codigo, variable)).fetchone()['p']
    assert any(mensaje in p for p in problemas)


def test_probar_regla_multimodal_con_escenario_simulado(navegador, bd, mdb):
    medico = navegador().login('helen.rostova')
    v = version_activa(bd, 'RC-31')
    pagina = medico.get(f'/reglas/version/{v}/probar').get_data(as_text=True)
    cods = [s.split('"')[0] for s in pagina.split('name="cod_')[1:]]   # claves «id_variable:código» del formulario
    var_hb = bd.execute("SELECT id_variable FROM variable_clinica WHERE codigo = 'HEMOGLOBINA'").fetchone()['id_variable']
    antes = bd.execute("SELECT (SELECT count(*) FROM estudio_genomico) g, (SELECT count(*) FROM recomendacion) r").fetchone()
    mongo_antes = mdb.variantes_genomicas.count_documents({})

    datos = {f'cod_{c}': '1' for c in cods if 'B01AA' in c or 'CYP2C9' in c}
    r = medico.post(f'/reglas/version/{v}/probar', sexo='M', edad='60', **{f'var_{var_hb}': '10'}, **datos)
    resultado = r.get_data(as_text=True)
    assert 'La regla se cumple' in resultado and 'variante de riesgo en CYP2C9' in resultado

    r = medico.post(f'/reglas/version/{v}/probar', sexo='M', edad='60', **{f'var_{var_hb}': '10'},
                    **{k: v for k, v in datos.items() if 'CYP2C9' not in k})
    assert 'La regla no se cumple' in r.get_data(as_text=True)      # sin la variante no se cumple
    assert bd.execute("SELECT (SELECT count(*) FROM estudio_genomico) g, (SELECT count(*) FROM recomendacion) r").fetchone() == antes
    assert mdb.variantes_genomicas.count_documents({}) == mongo_antes
