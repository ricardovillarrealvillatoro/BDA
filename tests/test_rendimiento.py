"""Indicadores de aceptación, modificación y rechazo por médico, periodo y regla (de PostgreSQL, con filtros)."""
import json
import re
from datetime import date

from tests.test_motor import nuevas, tope


def indicadores(bd, desde='2000-01-01', hasta=None, medico=None, regla=None, periodo='month'):
    filas = bd.execute("SELECT * FROM fn_indicadores_concordancia(%s, %s, %s, %s, %s)",
                       (desde, hasta or date.today(), medico, regla, periodo)).fetchall()
    return {(f['dimension'], f['clave']): f for f in filas}


def test_los_indicadores_salen_de_los_registros(bd):
    ind = indicadores(bd)
    total = ind[('total', 'total')]
    directo = bd.execute("""
        SELECT count(*) AS rec, count(d.id_decision) AS dec,
               count(*) FILTER (WHERE d.tipo = 'aceptada') AS a, count(*) FILTER (WHERE d.tipo = 'modificada') AS m,
               count(*) FILTER (WHERE d.tipo = 'rechazada') AS r
        FROM recomendacion r LEFT JOIN decision_medica d USING (id_recomendacion)""").fetchone()
    assert (total['recomendaciones'], total['decididas'], total['aceptadas'], total['modificadas'], total['rechazadas']) == \
           (directo['rec'], directo['dec'], directo['a'], directo['m'], directo['r'])
    # Cada corte suma el total
    for dimension in ('medico', 'regla', 'periodo', 'prioridad'):
        assert sum(f['recomendaciones'] for (d, _), f in ind.items() if d == dimension) == total['recomendaciones']
    esperado = round(100 * (directo['a'] + 0.5 * directo['m']) / directo['dec'], 1)
    assert float(total['concordancia']) == esperado


def test_filtros_por_medico_regla_y_fechas(bd):
    ind = indicadores(bd, medico=4)
    assert [k for k in ind if k[0] == 'medico'] == [('medico', '4')]
    n = bd.execute("""SELECT count(*) AS n FROM recomendacion r JOIN encuentro e USING (id_encuentro)
                      LEFT JOIN decision_medica d USING (id_recomendacion)
                      WHERE COALESCE(d.id_medico, e.id_medico) = 4""").fetchone()['n']
    assert ind[('total', 'total')]['recomendaciones'] == n

    rc41 = bd.execute("SELECT id_regla FROM regla_clinica WHERE codigo = 'RC-41'").fetchone()['id_regla']
    ind = indicadores(bd, regla=rc41)
    assert [k for k in ind if k[0] == 'regla'] == [('regla', str(rc41))]

    ind = indicadores(bd, desde='2026-05-01', hasta='2026-05-31', periodo='week')
    semanas = [k[1] for k in ind if k[0] == 'periodo']
    assert semanas and all('2026-04-27' <= s <= '2026-05-31' for s in semanas)
    vacio = indicadores(bd, desde='2020-01-01', hasta='2020-12-31')
    assert list(vacio) == [('total', 'total')] and vacio[('total', 'total')]['recomendaciones'] == 0


def test_la_concordancia_cambia_al_decidir(nav, bd, consulta_nueva):
    antes = indicadores(bd, medico=4)[('total', 'total')]
    nav.login('helen.rostova')
    inicio = tope(bd)
    nav.registrar_signo(consulta_nueva, 'SPO2', '86')
    nav.registrar_signo(consulta_nueva, 'PAS', '150')
    [rec] = nuevas(bd, inicio, 'RC-03')
    n = len(nuevas(bd, inicio))  # con los datos del paciente pueden dispararse también otras reglas
    pendiente = indicadores(bd, medico=4)[('total', 'total')]
    assert pendiente['recomendaciones'] == antes['recomendaciones'] + n
    assert pendiente['pendientes'] == antes['pendientes'] + n

    nav.post(f"/consultas/recomendacion/{rec['id_recomendacion']}/decidir", tipo='rechazada',
             justificacion='Lectura falsa por mala perfusión distal.')
    despues = indicadores(bd, medico=4)[('total', 'total')]
    assert despues['rechazadas'] == antes['rechazadas'] + 1 and despues['decididas'] == antes['decididas'] + 1
    assert despues['concordancia'] < antes['concordancia']


def test_pantalla_con_filtros_y_graficas(navegador):
    admin = navegador().login('admin')
    pagina = admin.get('/performance/?desde=2026-05-01&hasta=2026-07-31&periodo=month&medico=&regla=').get_data(as_text=True)
    datos = json.loads(re.search(r'<script type="application/json" id="datos-rendimiento">(.*?)</script>', pagina, re.S).group(1))
    assert [p['etiqueta'] for p in datos['periodos']] == ['may 2026', 'jun 2026', 'jul 2026']
    assert {'aceptadas', 'modificadas', 'rechazadas', 'concordancia'} <= set(datos['reglas'][0])
    for texto in ['grafica-periodos', 'grafica-prioridades', 'grafica-reglas', 'Recomendación contra decisión, por regla',
                  'highcharts@12.6.2', 'Por médico']:
        assert texto in pagina, texto

    vacio = admin.get('/performance/?desde=2020-01-01&hasta=2020-02-01').get_data(as_text=True)
    assert 'No hay recomendaciones con estos filtros' in vacio
    r = admin.get('/performance/?desde=ayer')
    assert 'no es válida' in r.get_data(as_text=True)


def test_permisos(navegador):
    assert navegador().login('auditor').get('/performance/').status_code == 200
    assert navegador().login('helen.rostova').get('/performance/').status_code == 403
