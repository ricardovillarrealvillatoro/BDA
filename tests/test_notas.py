"""Transcripción y nota SOAP: clasificación por palabras clave, borrador con datos de la consulta, versiones y firma."""
import psycopg
import pytest

from app.notas import EJEMPLO


def clasificar(bd, texto):
    return bd.execute("SELECT * FROM fn_soap_clasificar(%s)", (texto,)).fetchall()


def notas(bd, id_encuentro):
    return bd.execute("SELECT * FROM nota_soap WHERE id_encuentro = %s ORDER BY version", (id_encuentro,)).fetchall()


def generar(nav, id_encuentro, texto=EJEMPLO):
    return nav.post(f'/notas/consulta/{id_encuentro}/generar', transcripcion=texto)


def guardar(nav, id_encuentro, **secciones):
    return nav.post(f'/notas/consulta/{id_encuentro}/guardar', **secciones)


@pytest.fixture
def medico(nav):
    return nav.login('helen.rostova')


def test_clasificador_por_palabras_clave(bd):
    filas = clasificar(bd, "Médico: ¿Desde cuándo tiene dolor?\n"
                           "Paciente: Me duele el pecho desde hace tres días.\n"
                           "Médico: A la exploración TA 150/90 mmHg. Impresión diagnóstica: probable angina.\n"
                           "Médico: Se indica ácido acetilsalicílico y control en 24 horas.\n"
                           "Paciente: Está bien.\n"
                           "Médico: Muy bien.")
    por_frase = {f['frase']: f for f in filas}
    assert por_frase['¿Desde cuándo tiene dolor?']['seccion'] is None                      # pregunta: se omite
    assert por_frase['Me duele el pecho desde hace tres días.']['seccion'] == 'S'
    assert por_frase['Me duele el pecho desde hace tres días.']['hablante'] == 'paciente'
    assert por_frase['A la exploración TA 150/90 mmHg.']['seccion'] == 'O'
    assert por_frase['Impresión diagnóstica: probable angina.']['seccion'] == 'A'
    assert por_frase['Se indica ácido acetilsalicílico y control en 24 horas.']['seccion'] == 'P'
    assert por_frase['Está bien.']['seccion'] == 'S'                                       # lo dice el paciente
    assert por_frase['Muy bien.']['seccion'] is None and 'se omite' in por_frase['Muy bien.']['motivo']
    assert 'se indica' in por_frase['Se indica ácido acetilsalicílico y control en 24 horas.']['coincidencias']


def test_palabras_clave_configurables(bd):
    frase = "Paciente: Tengo hormigueo en las manos."
    assert clasificar(bd, frase)[0]['puntaje'] == 0
    bd.execute("INSERT INTO soap_palabra_clave (seccion, patron, peso) VALUES ('S', 'hormigue*', 2)")
    [f] = clasificar(bd, frase)
    assert f['seccion'] == 'S' and f['coincidencias'] == ['hormigue*'] and f['puntaje'] == 3   # 2 + 1 del paciente


def test_borrador_con_transcripcion_y_datos_de_la_consulta(medico, bd, consulta_nueva):
    medico.registrar_signo(consulta_nueva, 'SPO2', '86')
    r = generar(medico, consulta_nueva)
    assert any('Borrador generado (versión 1)' in m for m in medico.flashes(r))
    [n] = notas(bd, consulta_nueva)
    assert n['origen'] == 'generada' and n['estado'] == 'borrador' and n['transcripcion'] == EJEMPLO
    assert n['subjetivo'].startswith('Motivo de consulta: Consulta de la prueba automatizada')
    assert 'Me falta el aire desde hace dos días' in n['subjetivo'] and 'Alergias:' in n['subjetivo']
    assert 'se auscultan estertores' in n['objetivo'] and 'Saturación de oxígeno: 86 % (CRÍTICO)' in n['objetivo']
    assert 'probable neumonía' in n['analisis']
    assert 'Se indica oxígeno suplementario' in n['plan']
    assert '¿Ha tenido fiebre?' not in ' '.join([n['subjetivo'], n['objetivo'], n['analisis'], n['plan']])
    aud = bd.execute("""SELECT u.username, a.ip FROM auditoria a JOIN usuario u USING (id_usuario)
                        WHERE a.tabla = 'NOTA_SOAP' AND a.id_registro = %s AND a.accion = 'INSERT'""",
                     (str(n['id_nota']),)).fetchone()
    assert aud['username'] == 'helen.rostova' and str(aud['ip']) == '10.0.0.7'
    pagina = medico.get(f'/notas/consulta/{consulta_nueva}').get_data(as_text=True)
    assert 'Cómo se clasificó cada frase' in pagina and 'pregunta: no es un hallazgo' in pagina


def test_editar_crea_version_y_sin_cambios_no(medico, bd, consulta_nueva):
    generar(medico, consulta_nueva)
    [v1] = notas(bd, consulta_nueva)
    datos = {c: v1[c] for c in ('subjetivo', 'objetivo', 'analisis', 'plan')}
    r = guardar(medico, consulta_nueva, **datos)
    assert any('no cambió' in m for m in medico.flashes(r)) and len(notas(bd, consulta_nueva)) == 1
    r = guardar(medico, consulta_nueva, **{**datos, 'plan': 'Oxígeno por puntas nasales; control en 24 horas.'})
    assert any('versión 2' in m for m in medico.flashes(r))
    v1, v2 = notas(bd, consulta_nueva)
    assert v2['origen'] == 'editada' and v2['plan'].startswith('Oxígeno') and v2['transcripcion'] == v1['transcripcion']
    assert v1['plan'] != v2['plan']                                   # la versión anterior queda como estaba
    r = guardar(medico, consulta_nueva, **{**datos, 'analisis': ' '})
    assert any('Complete las secciones: Análisis' in m for m in medico.flashes(r))


def test_firma_definitiva(medico, bd, consulta_nueva):
    generar(medico, consulta_nueva)
    guardar(medico, consulta_nueva, subjetivo='Disnea de dos días.', objetivo='SpO2 86 %.',
            analisis='Probable neumonía.', plan='Oxígeno y radiografía.')
    v1, v2 = notas(bd, consulta_nueva)
    r = medico.post(f"/notas/{v1['id_nota']}/firmar")
    assert any('Solo se firma la última versión' in m for m in medico.flashes(r))
    r = medico.post(f"/notas/{v2['id_nota']}/firmar")
    assert any('Nota firmada (versión 2)' in m for m in medico.flashes(r))
    assert notas(bd, consulta_nueva)[1]['estado'] == 'firmada'
    r = generar(medico, consulta_nueva)
    assert any('ya fue firmada' in m for m in medico.flashes(r)) and len(notas(bd, consulta_nueva)) == 2
    pagina = medico.get(f'/notas/consulta/{consulta_nueva}').get_data(as_text=True)
    assert 'Es definitiva' in pagina and 'Generar borrador SOAP' not in pagina


@pytest.mark.parametrize('sql, mensaje', [
    ("UPDATE nota_soap SET plan = 'Otro plan distinto' WHERE id_nota = %s", 'no se modifica'),
    ("UPDATE nota_soap SET estado = 'borrador', fecha_firma = NULL WHERE id_nota = %s", 'no se modifica'),
    ("DELETE FROM nota_soap WHERE id_nota = %s", 'no se borran'),
])
def test_la_base_protege_las_versiones(medico, bd, consulta_nueva, sql, mensaje):
    generar(medico, consulta_nueva)
    [n] = notas(bd, consulta_nueva)
    bd.execute("CALL sp_firmar_nota_soap(%s, 4)", (n['id_nota'],))
    with bd.transaction(force_rollback=True):
        with pytest.raises(psycopg.errors.RaiseException, match=mensaje):
            bd.execute(sql, (n['id_nota'],))
    with bd.transaction(force_rollback=True):
        with pytest.raises(psycopg.errors.RaiseException, match='ya fue firmada'):
            bd.execute("""INSERT INTO nota_soap (id_encuentro, version, subjetivo, objetivo, analisis, plan, origen, id_usuario)
                          VALUES (%s, 9, 'sss', 'ooo', 'aaa', 'ppp', 'editada', 4)""", (consulta_nueva,))


def test_permisos(medico, navegador, bd, consulta_nueva):
    generar(medico, consulta_nueva)
    [n] = notas(bd, consulta_nueva)
    # El auditor la consulta pero no la escribe
    auditor = navegador().login('auditor')
    assert auditor.get(f'/notas/consulta/{consulta_nueva}').status_code == 200
    assert auditor.post(f'/notas/consulta/{consulta_nueva}/generar', transcripcion=EJEMPLO).status_code == 403
    # Otro médico no ve la consulta de un paciente que no atiende
    assert navegador().login('jorge.salinas').get(f'/notas/consulta/{consulta_nueva}').status_code == 403
    # El administrador clínico escribe versiones pero no firma por el médico tratante
    admin = navegador().login('admin')
    guardar(admin, consulta_nueva, subjetivo='Corregido por admin.', objetivo='ooo', analisis='aaa', plan='ppp')
    assert notas(bd, consulta_nueva)[-1]['version'] == 2
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match='Solo el médico tratante firma'):
        with bd.transaction():
            bd.execute("CALL sp_firmar_nota_soap(%s, 1)", (notas(bd, consulta_nueva)[-1]['id_nota'],))


def test_informe_incluye_la_nota(medico, bd, consulta_nueva):
    generar(medico, consulta_nueva)
    pagina = medico.get(f'/report/consulta/{consulta_nueva}').get_data(as_text=True)
    assert 'Nota clínica SOAP' in pagina and 'borrador sin firmar' in pagina and 'probable neumonía' in pagina
