"""Reportes descargables: indicadores en CSV, informe de consulta y nota SOAP en PDF, gráficas exportables."""
import csv
import io
import re
import zlib

from app.notas import EJEMPLO


def texto_pdf(datos):
    """Texto de un PDF de fpdf2: descomprime cada stream y junta las cadenas de los operadores Tj."""
    assert datos.startswith(b'%PDF-')
    partes = []
    for stream in re.findall(rb'stream\r?\n(.*?)\r?\nendstream', datos, re.S):
        try:
            contenido = zlib.decompress(stream)
        except zlib.error:
            continue
        partes += re.findall(rb'\((.*?)(?<!\\)\)\s*Tj', contenido, re.S)
    return b' '.join(partes).decode('latin-1').replace('\\(', '(').replace('\\)', ')')


def leer_csv(r):
    assert r.status_code == 200 and r.mimetype == 'text/csv'
    assert r.headers['Content-Disposition'].startswith('attachment; filename="indicadores_concordancia_')
    filas = list(csv.reader(io.StringIO(r.get_data(as_text=True).lstrip('﻿'))))
    return filas[0], filas[1], filas[2:]


def test_indicadores_csv_con_filtros(navegador, bd):
    admin = navegador().login('admin')
    titulo, encabezado, filas = leer_csv(admin.get('/performance/exportar?medico=4&periodo=month'))
    assert 'médico: Helen Rostova' in titulo and encabezado[:3] == ['dimension', 'clave', 'etiqueta']
    total = next(f for f in filas if f[0] == 'Total')
    esperado = bd.execute("""SELECT * FROM fn_indicadores_concordancia(
                                 (SELECT min(fecha_recomendacion)::DATE FROM vw_concordancia), current_date, 4)
                             WHERE dimension = 'total'""").fetchone()
    assert total[3] == str(esperado['recomendaciones']) and total[-1] == str(esperado['concordancia'])
    assert {f[0] for f in filas} == {'Total', 'Médico', 'Regla', 'Periodo', 'Prioridad'}
    assert [f[2] for f in filas if f[0] == 'Médico'] == ['Helen Rostova']
    assert all(re.fullmatch(r'[a-z]{3} \d{4}', f[2]) for f in filas if f[0] == 'Periodo')

    id_regla = bd.execute("SELECT id_regla FROM regla_clinica WHERE codigo = 'RC-12'").fetchone()['id_regla']
    _, _, filas = leer_csv(admin.get(f'/performance/exportar?regla={id_regla}'))
    assert [f[2] for f in filas if f[0] == 'Regla'] == ['RC-12 · Control glucémico deficiente']
    # Solo quienes ven la página de rendimiento
    assert navegador().login('helen.rostova').get('/performance/exportar').status_code == 403
    pagina = admin.get('/performance/?medico=4').get_data(as_text=True)
    assert '/performance/exportar?medico=4' in pagina


def test_informe_de_consulta_en_pdf(nav, bd, consulta_nueva):
    nav.login('helen.rostova')
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    nav.registrar_signo(consulta_nueva, 'PAS', '150')
    nav.post(f'/notas/consulta/{consulta_nueva}/generar', transcripcion=EJEMPLO)
    r = nav.get(f'/report/consulta/{consulta_nueva}/pdf')
    assert r.status_code == 200 and r.mimetype == 'application/pdf'
    assert r.headers['Content-Disposition'] == f'attachment; filename="informe_consulta_{consulta_nueva}.pdf"'
    t = texto_pdf(r.data)
    assert f'Informe de consulta #{consulta_nueva}' in t and 'Nota clínica SOAP' in t
    assert 'Trazabilidad del copiloto' in t and 'RC-03 v1' in t and 'Saturación de oxígeno' in t
    assert 'borrador sin firmar' in t
    pagina = nav.get(f'/report/consulta/{consulta_nueva}').get_data(as_text=True)
    assert f'/report/consulta/{consulta_nueva}/pdf' in pagina


def test_nota_soap_en_pdf(nav, navegador, bd, consulta_nueva):
    nav.login('helen.rostova')
    assert nav.get(f'/notas/consulta/{consulta_nueva}/pdf').status_code == 404        # todavía no hay nota
    nav.post(f'/notas/consulta/{consulta_nueva}/generar', transcripcion=EJEMPLO)
    nav.post(f'/notas/consulta/{consulta_nueva}/guardar', subjetivo='Disnea de dos días.', objetivo='SpO2 86 %.',
             analisis='Probable neumonía.', plan='Oxígeno y radiografía de tórax.')
    r = nav.get(f'/notas/consulta/{consulta_nueva}/pdf')
    assert r.headers['Content-Disposition'] == f'attachment; filename="nota_soap_consulta_{consulta_nueva}_v2.pdf"'
    t = texto_pdf(r.data)
    assert 'Oxígeno y radiografía de tórax.' in t and 'Transcripción de la consulta' in t
    v1 = texto_pdf(nav.get(f'/notas/consulta/{consulta_nueva}/pdf?version=1').data)
    assert 'probable neumonía adquirida' in v1 and 'Versión 1' in v1
    assert navegador().login('jorge.salinas').get(f'/notas/consulta/{consulta_nueva}/pdf').status_code == 403
    assert navegador().login('auditor').get(f'/notas/consulta/{consulta_nueva}/pdf').status_code == 200


def test_graficas_con_menu_de_descarga(navegador):
    admin = navegador().login('admin')
    for url in ['/?vista=general', '/performance/', '/consultas/85', '/pacientes/1']:
        pagina = admin.get(url).get_data(as_text=True)
        for modulo in ['highcharts.js', 'modules/exporting.js', 'modules/offline-exporting.js', 'modules/export-data.js']:
            assert f'highcharts@12.6.2/{modulo}' in pagina, (url, modulo)
        assert 'js/graficas.js' in pagina
