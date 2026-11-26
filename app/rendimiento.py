import csv
import io
from datetime import date, timedelta

from flask import Blueprint, Response, flash, render_template, request
from app.db import conectar
from app.auth import login_required

# Mismo prefijo que la ruta /performance que existía en main.py
bp = Blueprint('rendimiento', __name__, url_prefix='/performance')

# Concordancia médico–copiloto: PGC = (aceptadas + ½ modificadas) / decididas
# (la usan también el panel general y la ficha del médico)
CONTEOS = """
    COUNT(*) AS decididas,
    COUNT(*) FILTER (WHERE dm.tipo = 'aceptada') AS aceptadas,
    COUNT(*) FILTER (WHERE dm.tipo = 'modificada') AS modificadas,
    COUNT(*) FILTER (WHERE dm.tipo = 'rechazada') AS rechazadas,
    ROUND(100.0 * (COUNT(*) FILTER (WHERE dm.tipo = 'aceptada')
                   + 0.5 * COUNT(*) FILTER (WHERE dm.tipo = 'modificada')) / NULLIF(COUNT(*), 0), 1) AS pgc
"""

PERIODOS = {'month': 'Mes', 'week': 'Semana', 'day': 'Día'}
MESES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']
PRIORIDADES = ['baja', 'media', 'alta', 'critica']


def etiqueta_periodo(dia, periodo):
    if periodo == 'month':
        return f"{MESES[dia.month - 1]} {dia.year}"
    if periodo == 'week':
        return f"sem. {dia:%d/%m}"
    return f"{dia:%d/%m/%Y}"


def leer_fecha(nombre, defecto):
    texto = request.args.get(nombre, '').strip()
    if not texto:
        return defecto
    try:
        return date.fromisoformat(texto)
    except ValueError:
        flash(f"La fecha «{texto}» no es válida; se usó {defecto:%d/%m/%Y}.", "warning")
        return defecto


def leer_filtros(cur):
    """Filtros de la página (periodo de fechas, médico, regla y agrupación); los comparte la exportación a CSV."""
    cur.execute("SELECT min(fecha_recomendacion)::DATE AS primera FROM vw_concordancia")
    primera = cur.fetchone()['primera'] or date.today() - timedelta(days=365)
    desde = leer_fecha('desde', primera)
    hasta = leer_fecha('hasta', date.today())
    if desde > hasta:
        flash("La fecha inicial era posterior a la final; se intercambiaron.", "warning")
        desde, hasta = hasta, desde
    periodo = request.args.get('periodo') if request.args.get('periodo') in PERIODOS else 'month'
    return {'desde': desde, 'hasta': hasta, 'medico': request.args.get('medico', type=int),
            'regla': request.args.get('regla', type=int), 'periodo': periodo}


def obtener_indicadores(cur, f):
    # Todos los indicadores en una consulta (fn_indicadores_concordancia, GROUPING SETS)
    cur.execute("SELECT * FROM fn_indicadores_concordancia(%s, %s, %s, %s, %s)",
                (f['desde'], f['hasta'], f['medico'], f['regla'], f['periodo']))
    filas = {}
    for fila in cur.fetchall():
        filas.setdefault(fila['dimension'], []).append(fila)
    return filas


@bp.route('/')
@login_required
def inicio():
    with conectar() as conn:
        with conn.cursor() as cur:
            f = leer_filtros(cur)
            periodo = f['periodo']
            filas = obtener_indicadores(cur, f)

            cur.execute("""SELECT DISTINCT id_medico, medico FROM vw_concordancia ORDER BY medico""")
            medicos = cur.fetchall()
            cur.execute("SELECT id_regla, codigo, nombre FROM regla_clinica ORDER BY codigo")
            reglas = cur.fetchall()

            cur.execute("SELECT * FROM vw_consultas_por_especialidad ORDER BY total_atenciones DESC")
            especialidades = cur.fetchall()
            cur.execute("SELECT * FROM vw_indicadores_atencion ORDER BY total_encuentros DESC")
            indicadores = cur.fetchall()

    vacio = {'recomendaciones': 0, 'decididas': 0, 'aceptadas': 0, 'modificadas': 0, 'rechazadas': 0,
             'pendientes': 0, 'pct_aceptadas': None, 'pct_modificadas': None, 'pct_rechazadas': None,
             'concordancia': None}
    total = (filas.get('total') or [vacio])[0]
    por_periodo = sorted(filas.get('periodo', []), key=lambda f: f['clave'])
    for f in por_periodo:
        f['etiqueta'] = etiqueta_periodo(date.fromisoformat(f['clave']), periodo)
    por_regla = sorted(filas.get('regla', []), key=lambda f: f['etiqueta'])
    por_medico = sorted(filas.get('medico', []), key=lambda f: (-(f['decididas'] or 0), f['etiqueta']))
    por_prioridad = sorted(filas.get('prioridad', []), key=lambda f: PRIORIDADES.index(f['clave']))

    def serie(lista):
        return [{'etiqueta': f['etiqueta'], 'aceptadas': f['aceptadas'], 'modificadas': f['modificadas'],
                 'rechazadas': f['rechazadas'], 'pendientes': f['pendientes'], 'recomendaciones': f['recomendaciones'],
                 'concordancia': float(f['concordancia']) if f['concordancia'] is not None else None} for f in lista]
    grafica = {'periodos': serie(por_periodo), 'reglas': serie(por_regla),
               'prioridades': [{'etiqueta': f['clave'], 'recomendaciones': f['recomendaciones']} for f in por_prioridad]}

    return render_template('rendimiento/inicio.html', total=total, por_periodo=por_periodo, por_regla=por_regla,
                           por_medico=por_medico, por_prioridad=por_prioridad, grafica=grafica,
                           medicos=medicos, reglas=reglas, especialidades=especialidades, indicadores=indicadores,
                           f=f,
                           PERIODOS=PERIODOS)


ORDEN_DIMENSION = {'total': 0, 'medico': 1, 'regla': 2, 'periodo': 3, 'prioridad': 4}
NOMBRE_DIMENSION = {'total': 'Total', 'medico': 'Médico', 'regla': 'Regla', 'periodo': 'Periodo', 'prioridad': 'Prioridad'}


@bp.route('/exportar')
@login_required
def exportar():
    """Los mismos indicadores de la página, con los filtros aplicados, en CSV (se abre en Excel)."""
    with conectar() as conn:
        with conn.cursor() as cur:
            f = leer_filtros(cur)
            filas = [fila for lista in obtener_indicadores(cur, f).values() for fila in lista]
            nombres = {}
            if f['medico']:
                cur.execute("SELECT nombre || ' ' || apellido_paterno AS n FROM usuario WHERE id_usuario = %s", (f['medico'],))
                nombres['medico'] = (cur.fetchone() or {}).get('n')
            if f['regla']:
                cur.execute("SELECT codigo FROM regla_clinica WHERE id_regla = %s", (f['regla'],))
                nombres['regla'] = (cur.fetchone() or {}).get('codigo')
    filas.sort(key=lambda r: (ORDEN_DIMENSION.get(r['dimension'], 9), str(r['clave'])))

    salida = io.StringIO()
    salida.write('\ufeff')   # BOM: Excel abre bien los acentos
    w = csv.writer(salida)
    w.writerow(['# MedAssist · indicadores de concordancia', f"desde {f['desde']:%d/%m/%Y}", f"hasta {f['hasta']:%d/%m/%Y}",
                f"médico: {nombres.get('medico') or 'todos'}", f"regla: {nombres.get('regla') or 'todas'}",
                f"agrupado por: {PERIODOS[f['periodo']].lower()}"])
    w.writerow(['dimension', 'clave', 'etiqueta', 'recomendaciones', 'decididas', 'aceptadas', 'modificadas', 'rechazadas',
                'pendientes', 'pct_aceptadas', 'pct_modificadas', 'pct_rechazadas', 'concordancia'])
    for r in filas:
        etiqueta = (etiqueta_periodo(date.fromisoformat(r['clave']), f['periodo']) if r['dimension'] == 'periodo'
                    else r['etiqueta'])
        w.writerow([NOMBRE_DIMENSION.get(r['dimension'], r['dimension']), r['clave'] or '', etiqueta or 'Total',
                    r['recomendaciones'], r['decididas'], r['aceptadas'], r['modificadas'], r['rechazadas'],
                    r['pendientes'], r['pct_aceptadas'] if r['pct_aceptadas'] is not None else '',
                    r['pct_modificadas'] if r['pct_modificadas'] is not None else '',
                    r['pct_rechazadas'] if r['pct_rechazadas'] is not None else '',
                    r['concordancia'] if r['concordancia'] is not None else ''])
    nombre = f"indicadores_concordancia_{f['desde']:%Y%m%d}_{f['hasta']:%Y%m%d}.csv"
    return Response(salida.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{nombre}"'})
