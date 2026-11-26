"""Seguridad: SECRET_KEY y cookies según el entorno, autorización por paciente y bitácora de consultas."""
import psycopg
import pytest
from flask import Flask

from app import seguridad

CLAVE_BUENA = 'b3f1c9e07a5d4c2f8e6a1b0d9c7f5e3a2b4d6f8091a3c5e7'


def accesos(bd, **filtro):
    condiciones = ' AND '.join(f"{k} = %s" for k in filtro)
    return bd.execute(f"SELECT * FROM bitacora_acceso WHERE {condiciones} ORDER BY id_acceso DESC",
                      tuple(filtro.values())).fetchall()


# ---------------------------------------------------------------------------------------------
# Configuración por entorno
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize('clave, motivo', [
    ('', 'falta la variable de entorno SECRET_KEY'),
    ('dev-cambiar-esta-clave', 'clave conocida'),
    ('corta-1234', 'al menos 32 caracteres'),
    ('a' * 40, 'demasiado repetitiva'),
])
def test_produccion_exige_secret_key_segura(clave, motivo):
    with pytest.raises(seguridad.ConfiguracionInsegura, match=motivo):
        seguridad.configurar(Flask('prueba'), entorno='production', clave=clave)


def test_cookies_y_encabezados_en_produccion():
    app = seguridad.configurar(Flask('prueba'), entorno='production', clave=CLAVE_BUENA)
    assert app.config['SESSION_COOKIE_SECURE'] is True
    assert app.config['SESSION_COOKIE_HTTPONLY'] is True
    assert app.config['SESSION_COOKIE_SAMESITE'] == 'Strict'
    assert app.config['DEBUG'] is False

    @app.route('/')
    def raiz():
        from flask import session
        session['x'] = 1
        return 'ok'
    r = app.test_client().get('/', base_url='https://medassist.example')
    cookie = r.headers['Set-Cookie']
    assert 'Secure' in cookie and 'HttpOnly' in cookie and 'SameSite=Strict' in cookie
    assert r.headers['Strict-Transport-Security'].startswith('max-age=')


def test_desarrollo_permite_http(nav):
    app = seguridad.configurar(Flask('prueba'), entorno='development', clave='')
    assert app.config['SECRET_KEY'] == seguridad.CLAVE_DESARROLLO and app.config['SESSION_COOKIE_SECURE'] is False

    # La app real (FLASK_ENV sin definir = desarrollo)
    r = nav.c.post('/login', data={'username': 'helen.rostova', 'password': 'MedAssist2026!', 'csrf_token': nav.csrf()})
    cookie = r.headers['Set-Cookie']
    assert 'HttpOnly' in cookie and 'SameSite=Lax' in cookie and 'Secure' not in cookie
    assert r.headers['X-Content-Type-Options'] == 'nosniff' and r.headers['X-Frame-Options'] == 'DENY'


# ---------------------------------------------------------------------------------------------
# Autorización por paciente
# ---------------------------------------------------------------------------------------------
def test_medico_solo_abre_expedientes_de_sus_pacientes(nav, bd):
    tope = bd.execute("SELECT COALESCE(max(id_acceso), 0) AS n FROM bitacora_acceso").fetchone()['n']
    nav.login('helen.rostova')
    assert nav.get('/pacientes/1').status_code == 200       # su paciente
    assert nav.get('/pacientes/13').status_code == 403      # paciente de jorge.salinas
    assert nav.get('/pacientes/13/editar').status_code == 403
    assert nav.get('/pacientes/999999').status_code == 404

    denegados = [a for a in accesos(bd, id_paciente=13, id_usuario=4) if a['id_acceso'] > tope]
    assert [(a['recurso'], a['permitido']) for a in denegados] == [('edicion', False), ('expediente', False)]
    assert all(str(a['ip']) == '10.0.0.7' for a in denegados)
    permitido = accesos(bd, id_paciente=1, id_usuario=4)[0]
    assert permitido['permitido'] and permitido['recurso'] == 'expediente'


@pytest.mark.parametrize('url', ['/consultas/86', '/consultas/86/evaluacion?generadas=1', '/report/consulta/86',
                                 '/report/?paciente=13'])
def test_consultas_e_informes_de_otros_pacientes(nav, url):
    nav.login('helen.rostova')
    assert nav.get(url).status_code == 403


def test_listas_filtradas(nav, bd, navegador):
    otro = bd.execute("SELECT nombre || ' ' || apellido_paterno AS nombre, curp FROM paciente WHERE id_paciente = 13").fetchone()
    nav.login('helen.rostova')
    assert '/pacientes/13"' not in nav.get(f"/pacientes/?q={otro['curp']}").get_data(as_text=True)
    assert 'paciente=13"' not in nav.get(f"/report/?q={otro['curp']}").get_data(as_text=True)
    assert 'consultas/86' not in nav.get('/consultas/?mias=0').get_data(as_text=True)
    # El tablero general (pacientes de todos) no se abre para un médico sin acceso total
    assert 'Espacio de trabajo clínico' in nav.get('/?vista=general').get_data(as_text=True)

    admin = navegador().login('admin')
    assert '/pacientes/13"' in admin.get(f"/pacientes/?q={otro['curp']}").get_data(as_text=True)
    assert navegador().login('auditor').get('/pacientes/13').status_code == 403  # el auditor no ve pacientes (rol)
    assert navegador().login('auditor').get('/consultas/86').status_code == 200


def test_laboratorio_de_otros_pacientes(nav, bd):
    nav.login('helen.rostova')
    d = bd.execute("""INSERT INTO orden_medica (id_encuentro, id_medico, prioridad) VALUES (86, 6, 'rutina') RETURNING id_orden""").fetchone()
    det = bd.execute("""INSERT INTO detalle_orden (id_orden, id_prueba) VALUES (%s, 7) RETURNING id_detalle""",
                     (d['id_orden'],)).fetchone()
    assert nav.post(f"/lab/{det['id_detalle']}/capturar", valor_numerico='6.1').status_code == 403
    assert f"/lab/{det['id_detalle']}/capturar" not in nav.get('/lab/').get_data(as_text=True)


def test_paciente_nuevo_pasa_a_ser_del_medico_al_abrir_su_consulta(nav, bd):
    nav.login('helen.rostova')
    r = nav.c.post('/pacientes/nuevo', data={
        'csrf_token': nav.csrf(), 'curp': 'PEPJ900101HNLRRN09', 'nombre': 'Juan', 'apellido_paterno': 'Pérez',
        'fecha_nacimiento': '1990-01-01', 'sexo': 'M'})
    id_paciente = bd.execute("SELECT id_paciente FROM paciente WHERE curp = 'PEPJ900101HNLRRN09'").fetchone()['id_paciente']
    assert r.status_code == 302 and f'/consultas/nueva?paciente={id_paciente}' in r.headers['Location']
    assert nav.get(f'/pacientes/{id_paciente}').status_code == 403   # aún no lo atiende

    nav.post('/consultas/nueva', id_paciente=str(id_paciente), tipo='consulta', motivo='Primera consulta de control')
    assert nav.get(f'/pacientes/{id_paciente}').status_code == 200


# ---------------------------------------------------------------------------------------------
# Bitácora de consultas
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize('sentencia', ["UPDATE bitacora_acceso SET permitido = TRUE",
                                       "DELETE FROM bitacora_acceso", "TRUNCATE bitacora_acceso"])
def test_bitacora_inmutable(nav, bd, sentencia):
    nav.login('helen.rostova')
    nav.get('/pacientes/13')
    with pytest.raises(psycopg.Error, match='solo lectura'):
        with bd.transaction():
            bd.execute(sentencia)


def test_auditoria_muestra_los_accesos(nav, navegador):
    nav.login('helen.rostova')
    nav.get('/pacientes/13')
    pagina = navegador().login('auditor').get('/audit/accesos?resultado=denegado&usuario=helen').get_data(as_text=True)
    assert 'helen.rostova' in pagina and 'Denegado' in pagina and '10.0.0.7' in pagina
    assert navegador().login('helen.rostova').get('/audit/accesos').status_code == 403
