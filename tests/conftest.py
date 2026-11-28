"""
Arnés de pruebas: usa la base local ya instalada (scripts SQL + db/mongo_datos_prueba.py) sin dejar rastro.

* PostgreSQL: cada prueba corre en UNA transacción que se revierte al final. Todas las conexiones que abre
  la app (app.db.conectar) se sustituyen por esa misma conexión; cada "with conectar()" de la app es un
  savepoint, así que un error se revierte igual que en producción y no rompe la prueba.
  Ni siquiera la bitácora de auditoría (inmutable) conserva lo que hacen las pruebas.
* MongoDB: cada prueba trabaja sobre una copia de la base (MONGO_DB=medassist_prueba) que se borra al final.

Ejecutar desde la raíz del proyecto:  python -m pytest -q
Variables: las mismas DB_* y MONGO_URI de la app (README.md).
"""
import html
import os
import re

os.environ['MONGO_DB'] = os.environ.get('MONGO_DB_ORIGEN', 'medassist') + '_prueba'  # antes de importar la app

import psycopg
import pytest
from psycopg.rows import dict_row
from pymongo import MongoClient

import main
from app import mongo as app_mongo

USUARIOS_CLAVE = 'MedAssist2026!'
BASE_MONGO = os.environ.get('MONGO_DB_ORIGEN', 'medassist')   # base de la que se copian las colecciones
BASE_MONGO_PRUEBA = BASE_MONGO + '_prueba'


_ORIGEN_MONGO = {}   # documentos de la base de origen, leídos una sola vez por sesión de pruebas


@pytest.fixture
def mdb():
    """Copia de las colecciones de MongoDB para la prueba.
    Se copia con find/insert_many (no con $out entre bases) para que funcione también en MongoDB Atlas M0."""
    cliente = MongoClient(os.environ.get('MONGO_URI', 'mongodb://localhost:27017'))
    if not _ORIGEN_MONGO:
        origen = cliente[BASE_MONGO]
        for nombre in origen.list_collection_names():
            _ORIGEN_MONGO[nombre] = list(origen[nombre].find())
    cliente.drop_database(BASE_MONGO_PRUEBA)
    app_mongo.preparar_colecciones(cliente[BASE_MONGO_PRUEBA])
    for nombre, documentos in _ORIGEN_MONGO.items():
        if documentos:
            cliente[BASE_MONGO_PRUEBA][nombre].insert_many(documentos, ordered=False)
    app_mongo._cliente = None
    yield cliente[BASE_MONGO_PRUEBA]
    app_mongo._cliente = None
    cliente.drop_database(BASE_MONGO_PRUEBA)
    cliente.close()


class _ConexionCompartida:
    """Lo que devuelve conectar() durante las pruebas: un savepoint sobre la conexión de la prueba."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        from flask import has_request_context, session
        if has_request_context() and 'id_usuario' in session:
            self.conn.execute("SELECT set_config('app.id_usuario', %s, false), set_config('app.ip', %s, false)",
                              (str(session['id_usuario']), '10.0.0.7'))
        self.tx = self.conn.transaction()
        self.tx.__enter__()
        return self.conn

    def __exit__(self, *exc):
        return self.tx.__exit__(*exc)


@pytest.fixture
def bd(mdb, monkeypatch):
    """Conexión a PostgreSQL de la prueba; todo se revierte al terminar."""
    conn = psycopg.connect(host=os.environ.get('DB_HOST', 'localhost'), port=os.environ.get('DB_PORT', '5432'),
                           user=os.environ.get('DB_USER', 'medassist_app'),
                           dbname=os.environ.get('DB_NAME', 'medassist'),
                           password=os.environ.get('DB_PASSWORD'), row_factory=dict_row)
    conn.execute("SELECT 1")  # abre la transacción externa
    import sys
    for nombre, modulo in list(sys.modules.items()):
        if (nombre == 'main' or nombre.startswith('app.')) and hasattr(modulo, 'conectar'):
            monkeypatch.setattr(modulo, 'conectar', lambda: _ConexionCompartida(conn))
    yield conn
    conn.rollback()
    conn.close()


@pytest.fixture
def app(bd):
    main.app.config.update(TESTING=False)  # que los errores HTTP pasen por los manejadores de la app
    return main.app


class Navegador:
    """Cliente de prueba con sesión, token CSRF y lectura de mensajes flash."""

    def __init__(self, app, bd):
        self.c = app.test_client()
        self.bd = bd

    def login(self, usuario):
        self.c.get('/login')
        r = self.c.post('/login', data={'username': usuario, 'password': USUARIOS_CLAVE, 'csrf_token': self.csrf()})
        assert r.status_code == 302, f"no se pudo iniciar sesión como {usuario}"
        return self

    def csrf(self):
        with self.c.session_transaction() as s:
            if 'csrf_token' not in s:
                s['csrf_token'] = 'token-de-prueba'
            return s['csrf_token']

    def get(self, url):
        return self.c.get(url)

    def post(self, url, **datos):
        return self.c.post(url, data={'csrf_token': self.csrf(), **datos}, follow_redirects=True)

    @staticmethod
    def flashes(respuesta):
        texto = respuesta.get_data(as_text=True)
        return [html.unescape(re.sub(r'<[^>]+>|\s+|×', ' ', m)).strip()
                for m in re.findall(r'<div class="flash [a-z]+">(.*?)</div>', texto, re.S)]

    def registrar_signo(self, id_encuentro, codigo, valor, fecha='', dispositivo='Oxímetro de pulso'):
        tipo = self.bd.execute("SELECT id_tipo_signo FROM tipo_signo_vital WHERE codigo = %s", (codigo,)).fetchone()
        return self.post(f'/signos/consulta/{id_encuentro}/registrar', id_tipo_signo=tipo['id_tipo_signo'],
                         valor=valor, fecha=fecha, dispositivo=dispositivo)


@pytest.fixture
def nav(app, bd):
    return Navegador(app, bd)


@pytest.fixture
def apagar_mongo(mdb, monkeypatch):
    """Función que deja MongoDB inaccesible (puerto cerrado) desde ese momento hasta el fin de la prueba."""
    def apagar():
        monkeypatch.setattr(app_mongo, '_cliente', MongoClient('mongodb://localhost:1', serverSelectionTimeoutMS=300))
    return apagar


@pytest.fixture
def navegador(app, bd):
    """Fábrica de navegadores, para probar con varios usuarios en la misma prueba."""
    return lambda: Navegador(app, bd)


@pytest.fixture
def consulta_nueva(bd):
    """Consulta abierta nueva de helen.rostova (id 4) con uno de sus pacientes que no tiene otra abierta.
    Así las pruebas no dependen de lo que ya tenga la consulta 85 en la base local (series, recomendaciones)."""
    paciente = bd.execute("""SELECT id_paciente FROM encuentro WHERE id_medico = 4 GROUP BY id_paciente
                             HAVING bool_and(estado <> 'abierto') ORDER BY id_paciente LIMIT 1""").fetchone()['id_paciente']
    return bd.execute("""INSERT INTO encuentro (id_paciente, id_medico, tipo, motivo, fecha_inicio)
                         VALUES (%s, 4, 'consulta', 'Consulta de la prueba automatizada', LOCALTIMESTAMP - INTERVAL '1 hour')
                         RETURNING id_encuentro""", (paciente,)).fetchone()['id_encuentro']
