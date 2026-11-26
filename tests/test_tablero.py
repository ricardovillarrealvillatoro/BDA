"""Tablero ejecutivo: gráficas Highcharts con datos calculados en PostgreSQL que cambian con los registros."""
import json
import re
from datetime import date

from tests.test_motor import nuevas, tope


def datos(nav):
    pagina = nav.get('/?vista=general').get_data(as_text=True)
    m = re.search(r'<script type="application/json" id="datos-tablero">(.*?)</script>', pagina, re.S)
    assert m and 'highcharts@12.6.2' in pagina and 'js/tablero.js' in pagina
    return json.loads(m.group(1))


def test_vista_mensual(bd):
    meses = bd.execute("SELECT * FROM vw_tablero_mensual").fetchall()
    assert 1 <= len(meses) <= 12
    assert meses[-1]['mes'] == date.today().replace(day=1)
    desde = meses[0]['mes']
    total = bd.execute("""SELECT count(*) AS n FROM encuentro WHERE estado <> 'cancelado'
                          AND fecha_inicio >= %s""", (desde,)).fetchone()['n']
    assert sum(m['consultas'] for m in meses) == total
    for m in meses:
        assert m['recomendaciones'] == m['aceptadas'] + m['modificadas'] + m['rechazadas'] + m['pendientes']


def test_tablero_con_datos_de_postgresql(navegador, bd):
    t = datos(navegador().login('admin'))
    assert [m['consultas'] for m in t['meses']] == [m['consultas'] for m in bd.execute("SELECT * FROM vw_tablero_mensual")]
    alertas = bd.execute("SELECT count(*) AS n FROM vw_alertas_activas").fetchone()['n']
    assert sum(a['n'] for a in t['alertas']) == alertas
    assert [a['prioridad'] for a in t['alertas']] == ['baja', 'media', 'alta', 'critica']
    helen = next(m for m in t['medicos'] if m['etiqueta'] == 'Helen Rostova')
    esperado = bd.execute("""SELECT concordancia FROM fn_indicadores_concordancia('2000-01-01', current_date, 4)
                             WHERE dimension = 'total'""").fetchone()['concordancia']
    assert helen['concordancia'] == float(esperado)
    concordancias = [m['concordancia'] for m in t['medicos']]
    assert concordancias == sorted(concordancias, reverse=True)
    # El auditor también ve el tablero (no tiene espacio clínico)
    assert datos(navegador().login('auditor'))['alertas'] == t['alertas']


def test_cambia_con_una_recomendacion_nueva(navegador, bd, consulta_nueva):
    admin = navegador().login('admin')
    antes = datos(admin)
    medico = navegador().login('helen.rostova')
    inicio = tope(bd)
    medico.registrar_signo(consulta_nueva, 'SPO2', '86')
    medico.registrar_signo(consulta_nueva, 'PAS', '150')
    [rec] = nuevas(bd, inicio, 'RC-03')
    generadas = nuevas(bd, inicio)                     # RC-03 y las demás reglas que se cumplan
    despues = datos(admin)
    assert despues['meses'][-1]['recomendaciones'] == antes['meses'][-1]['recomendaciones'] + len(generadas)
    assert despues['meses'][-1]['pendientes'] == antes['meses'][-1]['pendientes'] + len(generadas)
    criticas = lambda t: next(a['n'] for a in t['alertas'] if a['prioridad'] == 'critica')
    nuevas_criticas = sum(1 for g in generadas if g['prioridad_asignada'] == 'critica')
    assert criticas(despues) == criticas(antes) + nuevas_criticas

    medico.post(f"/consultas/recomendacion/{rec['id_recomendacion']}/decidir", tipo='aceptada',
                justificacion='Se inicia oxígeno suplementario.')
    final = datos(admin)
    assert final['meses'][-1]['aceptadas'] == antes['meses'][-1]['aceptadas'] + 1
    assert final['meses'][-1]['concordancia'] is not None and criticas(final) == criticas(despues) - 1


def test_medico_ve_su_espacio_clinico(nav):
    pagina = nav.login('helen.rostova').get('/').get_data(as_text=True)
    assert 'datos-tablero' not in pagina
