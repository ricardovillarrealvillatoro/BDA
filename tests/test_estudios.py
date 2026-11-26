"""Multimodal: estudios de imagen y genómicos (PostgreSQL + MongoDB) y expediente unificado del paciente."""
from bson import ObjectId

RX, PANEL_FARMACO, GLUCOSA = 13, 16, 1  # prueba


def ordenar(nav, bd, id_encuentro, id_prueba):
    nav.post(f'/consultas/{id_encuentro}/orden', pruebas=[str(id_prueba)], prioridad='rutina')
    return bd.execute("""SELECT d.* FROM detalle_orden d JOIN orden_medica o USING (id_orden)
                         WHERE o.id_encuentro = %s AND d.id_prueba = %s ORDER BY d.id_detalle DESC LIMIT 1""",
                      (id_encuentro, id_prueba)).fetchone()


def test_expediente_unificado(nav):
    nav.login('helen.rostova')
    pagina = nav.get('/pacientes/1').get_data(as_text=True)
    for seccion in ['Antecedentes', 'Alergias', 'Medicación vigente', 'Signos vitales', 'Laboratorio', 'Diagnósticos',
                    'Estudios de imagen', 'Estudios genómicos', 'Órdenes pendientes', 'Recomendaciones del copiloto',
                    'Historial de consultas', 'Hemoglobina A1c']:
        assert seccion in pagina, seccion


def test_expediente_con_imagen_y_genomica_de_los_datos_de_prueba(navegador, bd):
    admin = navegador().login('admin')
    # Paciente 14: radiografía de tórax con metadatos en MongoDB
    pagina = admin.get('/pacientes/14').get_data(as_text=True)
    assert 'pacs://medassist/estudios/9' in pagina and 'Referencia verificada' in pagina and 'Study UID' in pagina
    # Paciente 18: farmacogenómica sintética (warfarina)
    pagina = admin.get('/pacientes/18').get_data(as_text=True)
    assert 'Farmacogenómica' in pagina and 'Datos sintéticos' in pagina and 'CYP2C9' in pagina and 'VKORC1' in pagina
    assert 'Warfarina:' in pagina and 'Referencia verificada' in pagina


def test_registrar_estudio_de_imagen(nav, bd, mdb):
    nav.login('helen.rostova')
    d = ordenar(nav, bd, 85, RX)
    r = nav.post(f"/estudios/imagen/{d['id_detalle']}", uri_pacs='pacs://medassist/estudios/rx-prueba-85',
                 equipo='Sala de rayos X 2', series='PA, Lateral', imagenes='2', conclusion='Sin consolidaciones.')
    assert any('Estudio registrado' in m for m in nav.flashes(r))

    est = bd.execute("SELECT * FROM estudio_imagen WHERE id_detalle = %s", (d['id_detalle'],)).fetchone()
    doc = mdb.metadatos_imagen.find_one({'_id': ObjectId(est['mongo_metadatos_id'])})
    assert doc['id_estudio'] == est['id_estudio'] and doc['uri_pacs'] == est['uri_pacs'] == 'pacs://medassist/estudios/rx-prueba-85'
    assert doc['modalidad'] == 'RX' and [s['descripcion'] for s in doc['series']] == ['PA', 'Lateral']
    assert doc['study_instance_uid'].startswith('2.25.')
    assert bd.execute("SELECT estado FROM detalle_orden WHERE id_detalle = %s", (d['id_detalle'],)).fetchone()['estado'] == 'reportada'
    assert bd.execute("SELECT estado FROM orden_medica WHERE id_orden = %s", (d['id_orden'],)).fetchone()['estado'] == 'completada'
    aud = bd.execute("""SELECT u.username FROM auditoria a JOIN usuario u USING (id_usuario)
                        WHERE a.tabla = 'ESTUDIO_IMAGEN' AND a.id_registro = %s""", (str(est['id_estudio']),)).fetchone()
    assert aud['username'] == 'helen.rostova'

    pagina = nav.get('/pacientes/1').get_data(as_text=True)
    assert 'rx-prueba-85' in pagina and 'Referencia verificada' in pagina

    r = nav.post(f"/estudios/imagen/{d['id_detalle']}", uri_pacs='pacs://otra/vez')   # no se registra dos veces
    assert any('ya tiene su referencia registrada' in m for m in nav.flashes(r))


def test_validaciones_de_imagen(nav, bd):
    nav.login('helen.rostova')
    d = ordenar(nav, bd, 85, RX)
    r = nav.post(f"/estudios/imagen/{d['id_detalle']}", uri_pacs='C:\\imagenes\\rx.dcm')
    assert any('URI del PACS' in m for m in nav.flashes(r))
    r = nav.post(f"/estudios/imagen/{d['id_detalle']}", uri_pacs='pacs://x/1', fecha='2026-01-01T10:00')
    assert any('entre el inicio de la consulta y ahora' in m for m in nav.flashes(r))
    lab = ordenar(nav, bd, 85, GLUCOSA)
    r = nav.post(f"/estudios/imagen/{lab['id_detalle']}", uri_pacs='pacs://x/2')
    assert any('no es un estudio de imagen' in m for m in nav.flashes(r))
    assert bd.execute("SELECT count(*) AS n FROM estudio_imagen WHERE id_detalle IN (%s, %s)",
                      (d['id_detalle'], lab['id_detalle'])).fetchone()['n'] == 0


def test_imagen_con_mongo_caido_no_deja_nada(nav, bd, apagar_mongo):
    nav.login('helen.rostova')
    d = ordenar(nav, bd, 85, RX)
    apagar_mongo()
    r = nav.post(f"/estudios/imagen/{d['id_detalle']}", uri_pacs='pacs://medassist/estudios/caido')
    assert any('MongoDB no está disponible' in m for m in nav.flashes(r))
    assert bd.execute("SELECT count(*) AS n FROM estudio_imagen WHERE id_detalle = %s", (d['id_detalle'],)).fetchone()['n'] == 0
    assert bd.execute("SELECT estado FROM detalle_orden WHERE id_detalle = %s", (d['id_detalle'],)).fetchone()['estado'] == 'pendiente'


def test_registrar_estudio_genomico(nav, bd, mdb):
    nav.login('helen.rostova')
    d = ordenar(nav, bd, 85, PANEL_FARMACO)
    r = nav.post(f"/estudios/genomica/{d['id_detalle']}", variantes='cyp2c9 | rs1057910 | A/C')
    r = nav.post(f"/estudios/genomica/{d['id_detalle']}", tipo_estudio='farmacogenomica', laboratorio='GenLab ficticio',
                 metodo='Genotipado dirigido', variantes='mal formado\n',)
    assert any('Revise las variantes' in m for m in nav.flashes(r))

    r = nav.post(f"/estudios/genomica/{d['id_detalle']}", tipo_estudio='farmacogenomica', laboratorio='GenLab ficticio',
                 variantes='cyp2c9 | rs1057910 | A/C | Metabolizador intermedio\n\nVKORC1 | c.-1639G>A | G/A\n'
                           'LDLR | c.1775G>A | heterocigota | Hallazgo familiar | normal')
    assert any('3 variante(s)' in m for m in nav.flashes(r))
    est = bd.execute("SELECT * FROM estudio_genomico WHERE id_detalle = %s", (d['id_detalle'],)).fetchone()
    assert est['id_paciente'] == 1 and est['tipo_estudio'] == 'farmacogenomica'
    doc = mdb.variantes_genomicas.find_one({'_id': ObjectId(est['mongo_variantes_id'])})
    assert doc['id_estudio_genomico'] == est['id_estudio_genomico'] and doc['sintetico']
    # La relevancia se deduce de la interpretación o se toma de la quinta columna
    assert doc['variantes'] == [
        {'gen': 'CYP2C9', 'genotipo': 'A/C', 'rsid': 'rs1057910', 'interpretacion': 'Metabolizador intermedio',
         'relevancia': 'riesgo'},
        {'gen': 'VKORC1', 'genotipo': 'G/A', 'hgvs_c': 'c.-1639G>A', 'relevancia': 'incierta'},
        {'gen': 'LDLR', 'genotipo': 'heterocigota', 'hgvs_c': 'c.1775G>A', 'interpretacion': 'Hallazgo familiar',
         'relevancia': 'normal'}]
    r = nav.post(f"/estudios/genomica/{d['id_detalle']}", tipo_estudio='panel', laboratorio='X',
                 variantes='APOB | c.1A>G | G/A | x | dudosa')
    assert any('ya fue registrado' in m or 'riesgo, normal o incierta' in m for m in nav.flashes(r))
    assert 'VKORC1' in nav.get('/pacientes/1').get_data(as_text=True)


def test_otro_medico_no_registra_estudios(nav, bd, navegador):
    nav.login('helen.rostova')
    d = ordenar(nav, bd, 85, RX)
    otro = navegador().login('jorge.salinas')
    assert otro.post(f"/estudios/imagen/{d['id_detalle']}", uri_pacs='pacs://x/3').status_code == 403
