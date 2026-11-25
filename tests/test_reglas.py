"""Editor de reglas: crear, armar grupos y condiciones, validar, activar, versionar, desactivar y probar."""
import re

import pytest

from tests.test_motor import nuevas, tope

SPO2, PAS, DX, ANT = 8, 9, 10, 11           # variable_clinica
LT, GT, EXISTE, ENTRE = 1, 3, 9, 6          # operador


def regla(bd, codigo):
    return bd.execute("SELECT * FROM regla_clinica WHERE codigo = %s", (codigo,)).fetchone()


def versiones(bd, id_regla):
    return bd.execute("SELECT * FROM version_regla WHERE id_regla = %s ORDER BY numero_version", (id_regla,)).fetchall()


def raiz(bd, id_version):
    return bd.execute("SELECT id_grupo FROM grupo_condicion WHERE id_version_regla = %s AND id_grupo_padre IS NULL",
                      (id_version,)).fetchone()['id_grupo']


def condicion(nav, id_grupo, variable, operador, valor='', codigo='', ventana=''):
    return nav.post(f'/reglas/grupo/{id_grupo}/condicion', id_variable=variable, id_operador=operador,
                    valor_numerico=valor, valor_codigo=codigo, ventana_horas=ventana)


@pytest.fixture
def regla_nueva(navegador, bd):
    """El administrador crea RC-90: SpO2 < 92 en las últimas 2 h Y (antecedente E11 O diagnóstico J45)."""
    admin = navegador().login('admin')
    r = admin.post('/reglas/nueva', codigo='rc-90', nombre='Hipoxemia en paciente diabético o asmático',
                   descripcion='Regla creada en las pruebas', id_version_protocolo=5, tipo_accion='revision',
                   prioridad_base='media', plantilla_texto='SpO2 baja en paciente con diabetes o asma: revalorar.')
    assert any('Regla creada' in m for m in admin.flashes(r))
    rc = regla(bd, 'RC-90')
    [v1] = versiones(bd, rc['id_regla'])
    assert v1['estado'] == 'borrador' and v1['numero_version'] == 1
    g = raiz(bd, v1['id_version_regla'])
    condicion(admin, g, SPO2, LT, '92', ventana='2')
    admin.post(f'/reglas/grupo/{g}/subgrupo', operador_logico='OR')
    sub = bd.execute("SELECT max(id_grupo) AS id FROM grupo_condicion WHERE id_grupo_padre = %s", (g,)).fetchone()['id']
    condicion(admin, sub, ANT, EXISTE, codigo='e11')
    condicion(admin, sub, DX, EXISTE, codigo='J45')
    return {'admin': admin, 'id_regla': rc['id_regla'], 'v1': v1['id_version_regla'], 'raiz': g, 'sub': sub}


def test_crear_regla_y_armar_condiciones(regla_nueva, bd):
    admin = regla_nueva['admin']
    pagina = admin.get(f"/reglas/{regla_nueva['id_regla']}").get_data(as_text=True)
    for texto in ['Versión 1', 'Borrador', 'Saturación de oxígeno &lt; 92 en las últimas 2 h',
                  'Antecedente CIE-10 activo existe E11', 'Al menos una (OR)', 'Sin problemas: la versión se puede activar']:
        assert texto in pagina, texto
    filas = bd.execute("""SELECT g.operador_logico, c.valor_codigo FROM condicion_regla c JOIN grupo_condicion g USING (id_grupo)
                          WHERE g.id_version_regla = %s ORDER BY c.id_condicion""", (regla_nueva['v1'],)).fetchall()
    assert [(f['operador_logico'], f['valor_codigo']) for f in filas] == [('AND', None), ('OR', 'E11'), ('OR', 'J45')]


@pytest.mark.parametrize('variable, operador, valor, codigo, mensaje', [
    (DX, LT, '5', 'M54', 'no se compara con «menor que»'),
    (SPO2, LT, '', '', 'Falta el valor'),
    (DX, EXISTE, '', 'ZZ9', 'no coincide con ningún diagnóstico'),
    (SPO2, ENTRE, '95', '', 'mínimo y uno máximo'),
    (SPO2, LT, 'abc', '', 'deben ser números'),
])
def test_condiciones_invalidas_se_rechazan(regla_nueva, bd, variable, operador, valor, codigo, mensaje):
    antes = bd.execute("SELECT count(*) AS n FROM condicion_regla").fetchone()['n']
    r = condicion(regla_nueva['admin'], regla_nueva['raiz'], variable, operador, valor, codigo)
    assert any(mensaje in m for m in regla_nueva['admin'].flashes(r))
    assert bd.execute("SELECT count(*) AS n FROM condicion_regla").fetchone()['n'] == antes


def test_no_se_activa_una_version_con_problemas(regla_nueva, bd):
    admin = regla_nueva['admin']
    admin.post(f"/reglas/grupo/{regla_nueva['sub']}/subgrupo", operador_logico='AL_MENOS', min_cumplidas='2')
    r = admin.post(f"/reglas/version/{regla_nueva['v1']}/activar")
    assert any('No se puede activar la versión 1' in m and 'no tiene condiciones' in m for m in admin.flashes(r))
    assert versiones(bd, regla_nueva['id_regla'])[0]['estado'] == 'borrador'


def test_regla_creada_en_el_editor_genera_recomendaciones(regla_nueva, nav, bd):
    admin = regla_nueva['admin']
    r = admin.post(f"/reglas/version/{regla_nueva['v1']}/activar")
    assert any('Versión activada' in m for m in admin.flashes(r))

    # Paciente de la consulta 85: diabético (antecedente E11). Una SpO2 de 91 dispara la regla nueva.
    nav.login('helen.rostova')
    inicio = tope(bd)
    nav.registrar_signo(85, 'SPO2', '91')
    [rec] = nuevas(bd, inicio, 'RC-90')
    assert rec['id_version_regla'] == regla_nueva['v1'] and rec['prioridad_asignada'] == 'media'

    # Desactivada, el motor ya no la evalúa
    admin.post(f"/reglas/version/{regla_nueva['v1']}/desactivar")
    assert versiones(bd, regla_nueva['id_regla'])[0]['estado'] == 'retirada'
    nav.post(f"/consultas/recomendacion/{rec['id_recomendacion']}/decidir", tipo='aceptada',
             justificacion='Revaloración hecha, todo en orden.')
    nav.registrar_signo(85, 'SPO2', '90')
    assert len(nuevas(bd, inicio, 'RC-90')) == 1


def test_version_publicada_no_se_edita_y_se_versiona(regla_nueva, bd):
    admin = regla_nueva['admin']
    admin.post(f"/reglas/version/{regla_nueva['v1']}/activar")
    r = condicion(admin, regla_nueva['raiz'], PAS, GT, '150')
    assert any('ya fue publicada' in m for m in admin.flashes(r))

    r = admin.post(f"/reglas/{regla_nueva['id_regla']}/version")
    assert any('Versión nueva en borrador' in m for m in admin.flashes(r))
    v1, v2 = versiones(bd, regla_nueva['id_regla'])
    assert v2['estado'] == 'borrador' and v2['numero_version'] == 2
    copiadas = bd.execute("""SELECT count(*) AS n FROM condicion_regla c JOIN grupo_condicion g USING (id_grupo)
                             WHERE g.id_version_regla = %s""", (v2['id_version_regla'],)).fetchone()['n']
    assert copiadas == 3

    r = admin.post(f"/reglas/{regla_nueva['id_regla']}/version")     # no un segundo borrador
    assert any('ya tiene la versión 2 en borrador' in m for m in admin.flashes(r))

    condicion(admin, raiz(bd, v2['id_version_regla']), PAS, GT, '150', ventana='2')
    admin.post(f"/reglas/version/{v2['id_version_regla']}/activar")
    v1, v2 = versiones(bd, regla_nueva['id_regla'])
    assert (v1['estado'], v2['estado']) == ('retirada', 'activa')


def test_probar_un_escenario_no_guarda_nada(navegador, bd, mdb):
    medico = navegador().login('helen.rostova')
    rc03 = bd.execute("SELECT id_version_regla FROM version_regla WHERE id_regla = (SELECT id_regla FROM regla_clinica "
                      "WHERE codigo = 'RC-03') AND estado = 'activa'").fetchone()['id_version_regla']
    conteo = """SELECT (SELECT count(*) FROM paciente) p, (SELECT count(*) FROM encuentro) e,
                       (SELECT count(*) FROM recomendacion) r, (SELECT count(*) FROM evidencia) ev,
                       (SELECT count(*) FROM auditoria) a, (SELECT count(*) FROM serie_signos_ref) s"""
    antes = bd.execute(conteo).fetchone()
    mongo_antes = {c: mdb[c].count_documents({}) for c in mdb.list_collection_names()}

    r = medico.post(f'/reglas/version/{rc03}/probar', sexo='M', edad='70', **{f'var_{SPO2}': '85', f'var_{PAS}': '150'},
                    incluir_activas='1')
    pagina = r.get_data(as_text=True)
    assert 'La regla se cumple' in pagina and 'Crítico' in pagina
    assert 'Saturación de oxígeno: 85' in pagina and 'elevada desde la prioridad base' in pagina

    r = medico.post(f'/reglas/version/{rc03}/probar', sexo='M', edad='70', **{f'var_{SPO2}': '97', f'var_{PAS}': '150'})
    assert 'La regla no se cumple' in r.get_data(as_text=True)

    assert bd.execute(conteo).fetchone() == antes
    assert {c: mdb[c].count_documents({}) for c in mdb.list_collection_names()} == mongo_antes


def test_probar_un_borrador_con_codigos(regla_nueva):
    admin = regla_nueva['admin']
    clave = re.search(r'name="cod_(\d+:E11)"', admin.get(f"/reglas/version/{regla_nueva['v1']}/probar")
                      .get_data(as_text=True)).group(1)
    r = admin.post(f"/reglas/version/{regla_nueva['v1']}/probar", sexo='F', edad='60',
                   **{f'var_{SPO2}': '90', f'cod_{clave}': '1'})
    pagina = r.get_data(as_text=True)
    assert 'La regla se cumple' in pagina and 'RC-90 v1' in pagina and 'E11' in pagina


def test_permisos(navegador):
    medico = navegador().login('helen.rostova')
    assert medico.get('/reglas/').status_code == 200
    assert 'Nueva regla' not in medico.get('/reglas/').get_data(as_text=True)
    assert medico.get('/reglas/nueva').status_code == 403
    assert medico.post('/reglas/version/9/desactivar').status_code == 403

    auditor = navegador().login('auditor')
    assert auditor.get('/reglas/1').status_code == 200
    assert auditor.get('/reglas/version/9/probar').status_code == 403
