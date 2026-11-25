"""
Configuración de seguridad según el entorno (variable FLASK_ENV).

* production: SECRET_KEY obligatoria y no trivial (si falta o es débil la app NO arranca); cookie de sesión
  Secure (solo HTTPS), HttpOnly y SameSite=Strict; HSTS; sin modo debug.
* development (por defecto): clave de desarrollo si no hay SECRET_KEY; cookie HttpOnly y SameSite=Lax sin
  Secure, para poder entrar por http://127.0.0.1.

Detrás de nginx (GCP), PROXY_FIX=1 hace que Flask tome la IP real del cliente y el esquema https de los
encabezados X-Forwarded-*, para que la auditoría registre la IP correcta.
"""
import os
from datetime import timedelta

from werkzeug.middleware.proxy_fix import ProxyFix

CLAVE_DESARROLLO = 'dev-cambiar-esta-clave'
CLAVES_TRIVIALES = {CLAVE_DESARROLLO, 'secret', 'changeme', 'cambie-esta-clave', 'medassist', 'password', 'clave'}
LONGITUD_MINIMA = 32


class ConfiguracionInsegura(RuntimeError):
    pass


def problema_clave(clave):
    """Por qué la clave no sirve para producción, o None si es aceptable."""
    if not clave:
        return "falta la variable de entorno SECRET_KEY"
    if clave.lower() in CLAVES_TRIVIALES:
        return "SECRET_KEY es una clave conocida o de ejemplo"
    if len(clave) < LONGITUD_MINIMA:
        return f"SECRET_KEY debe tener al menos {LONGITUD_MINIMA} caracteres"
    if len(set(clave)) < 12:
        return "SECRET_KEY es demasiado repetitiva"
    return None


def configurar(app, entorno=None, clave=None):
    entorno = (entorno or os.environ.get('FLASK_ENV') or 'development').strip().lower()
    clave = clave if clave is not None else os.environ.get('SECRET_KEY', '')
    produccion = entorno == 'production'

    if produccion:
        motivo = problema_clave(clave)
        if motivo:
            raise ConfiguracionInsegura(
                f"No se inicia MedAssist en producción: {motivo}. Genere una con "
                "python -c \"import secrets; print(secrets.token_hex(32))\" y expórtela como SECRET_KEY.")
    else:
        clave = clave or CLAVE_DESARROLLO

    app.config.update(
        ENTORNO=entorno,
        SECRET_KEY=clave,
        SESSION_COOKIE_NAME='medassist_sesion',
        SESSION_COOKIE_HTTPONLY=True,                         # el JavaScript de la página no lee la cookie
        SESSION_COOKIE_SECURE=produccion,                     # en producción solo viaja por HTTPS
        SESSION_COOKIE_SAMESITE='Strict' if produccion else 'Lax',
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        PREFERRED_URL_SCHEME='https' if produccion else 'http',
        DEBUG=False if produccion else app.config.get('DEBUG', False),
    )

    if os.environ.get('PROXY_FIX') == '1':
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    @app.after_request
    def encabezados_seguridad(respuesta):
        respuesta.headers.setdefault('X-Content-Type-Options', 'nosniff')
        respuesta.headers.setdefault('X-Frame-Options', 'DENY')
        respuesta.headers.setdefault('Referrer-Policy', 'same-origin')
        if produccion:
            respuesta.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        return respuesta

    return app
