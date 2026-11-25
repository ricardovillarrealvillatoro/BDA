"""
Conexión a MongoDB y esquema de sus colecciones.

PostgreSQL guarda los datos transaccionales y, en columnas mongo_*_id, la referencia (ObjectId en hexadecimal)
al documento de MongoDB que guarda la parte flexible o voluminosa:

  colección            referencia en PostgreSQL                 contenido
  -------------------  ---------------------------------------  ----------------------------------------------
  series_signos        serie_signos_ref.mongo_serie_id          mediciones con fecha y hora de un signo vital
  metadatos_imagen     estudio_imagen.mongo_metadatos_id        metadatos tipo DICOM del estudio de imagen
  variantes_genomicas  estudio_genomico.mongo_variantes_id      variantes / diplotipos (estructura flexible)
  explicaciones        recomendacion.mongo_explicacion_id       razonamiento completo del copiloto
  evidencias           evidencia.mongo_doc_id                   datos crudos usados por una condición

Variables de entorno: MONGO_URI (por defecto mongodb://localhost:27017) y MONGO_DB (por defecto medassist).
"""
import os

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ASCENDING, DESCENDING, MongoClient

_cliente = None


def cliente():
    # MongoClient ya maneja su propio pool de conexiones y es seguro entre hilos: se crea una sola vez
    global _cliente
    if _cliente is None:
        _cliente = MongoClient(
            os.environ.get("MONGO_URI", "mongodb://localhost:27017"),
            serverSelectionTimeoutMS=int(os.environ.get("MONGO_TIMEOUT_MS", "2000")),
            appname="medassist",
        )
    return _cliente


def mongo():
    return cliente()[os.environ.get("MONGO_DB", "medassist")]


def oid(valor):
    # Convierte el CHAR(24) guardado en PostgreSQL a ObjectId; None si viene vacío o mal formado
    try:
        return ObjectId(valor.strip()) if valor else None
    except (InvalidId, TypeError, AttributeError):
        return None


# ---------------------------------------------------------------------------------------------
# Esquema: validación $jsonSchema e índices de cada colección
# ---------------------------------------------------------------------------------------------
ENTERO = {"bsonType": ["int", "long"]}
NUMERO = {"bsonType": ["int", "long", "double", "decimal"]}
TEXTO = {"bsonType": "string"}
FECHA = {"bsonType": "date"}

ESQUEMAS = {
    "series_signos": {
        "bsonType": "object",
        "required": ["id_serie", "id_encuentro", "id_paciente", "id_tipo_signo", "codigo", "unidad",
                     "fecha_inicio", "mediciones"],
        "properties": {
            "id_serie": ENTERO, "id_encuentro": ENTERO, "id_paciente": ENTERO, "id_tipo_signo": ENTERO,
            "codigo": TEXTO, "nombre": TEXTO, "unidad": TEXTO, "dispositivo": {"bsonType": ["string", "null"]},
            "fecha_inicio": FECHA, "fecha_fin": FECHA,
            "mediciones": {
                "bsonType": "array",
                "items": {
                    "bsonType": "object",
                    "required": ["t", "v"],
                    "properties": {"t": FECHA, "v": NUMERO, "origen": TEXTO, "id_usuario": ENTERO,
                                   "dispositivo": {"bsonType": ["string", "null"]}},
                },
            },
        },
    },
    "metadatos_imagen": {
        "bsonType": "object",
        "required": ["id_estudio", "id_paciente", "modalidad", "uri_pacs", "study_instance_uid", "series"],
        "properties": {
            "id_estudio": ENTERO, "id_paciente": ENTERO, "id_encuentro": ENTERO,
            "modalidad": {"enum": ["RX", "TC", "RM", "US"]}, "uri_pacs": TEXTO, "study_instance_uid": TEXTO,
            "series": {"bsonType": "array", "minItems": 1},
        },
    },
    "variantes_genomicas": {
        # Solo se fija lo común: cada tipo de estudio guarda su propio contenido (variantes, diplotipos, ...)
        "bsonType": "object",
        "required": ["id_estudio_genomico", "id_paciente", "tipo_estudio", "referencia_genoma"],
        "properties": {
            "id_estudio_genomico": ENTERO, "id_paciente": ENTERO,
            "tipo_estudio": {"enum": ["panel", "exoma", "genoma", "farmacogenomica"]},
            "referencia_genoma": TEXTO,
        },
    },
    "explicaciones": {
        "bsonType": "object",
        "required": ["id_recomendacion", "id_encuentro", "origen", "regla", "prioridad", "texto", "logica",
                     "razonamiento", "aviso", "generado_en"],
        "properties": {
            "id_recomendacion": ENTERO, "id_encuentro": ENTERO, "id_paciente": ENTERO,
            "origen": {"enum": ["motor", "datos_prueba"]},
            "regla": {"bsonType": "object", "required": ["codigo", "id_version_regla", "numero_version"]},
            "prioridad": {"bsonType": "object", "required": ["base", "asignada"]},
            "texto": TEXTO, "logica": {"bsonType": "array"},
            "razonamiento": {"bsonType": "array", "items": TEXTO}, "aviso": TEXTO, "generado_en": FECHA,
        },
    },
    "evidencias": {
        "bsonType": "object",
        "required": ["id_recomendacion", "id_condicion", "fuente", "datos", "generado_en"],
        "properties": {
            "id_recomendacion": ENTERO, "id_condicion": ENTERO, "id_evidencia": ENTERO,
            "fuente": TEXTO, "datos": {"bsonType": "array"}, "generado_en": FECHA,
        },
    },
}

INDICES = {
    "series_signos": [([("id_serie", ASCENDING)], {"unique": True}),
                      ([("id_encuentro", ASCENDING), ("codigo", ASCENDING)], {}),
                      ([("id_paciente", ASCENDING), ("codigo", ASCENDING), ("fecha_inicio", DESCENDING)], {})],
    "metadatos_imagen": [([("id_estudio", ASCENDING)], {"unique": True}),
                         ([("id_paciente", ASCENDING)], {})],
    "variantes_genomicas": [([("id_estudio_genomico", ASCENDING)], {"unique": True}),
                            ([("id_paciente", ASCENDING)], {}),
                            ([("variantes.gen", ASCENDING)], {})],
    "explicaciones": [([("id_recomendacion", ASCENDING)], {"unique": True}),
                      ([("id_encuentro", ASCENDING)], {})],
    "evidencias": [([("id_recomendacion", ASCENDING)], {})],
}


def preparar_colecciones(db=None):
    # Crea las colecciones con su validación o la actualiza si ya existen; también crea los índices.
    db = db if db is not None else mongo()
    existentes = set(db.list_collection_names())
    for nombre, esquema in ESQUEMAS.items():
        validador = {"$jsonSchema": esquema}
        if nombre in existentes:
            db.command("collMod", nombre, validator=validador, validationLevel="strict")
        else:
            db.create_collection(nombre, validator=validador, validationLevel="strict")
        for claves, opciones in INDICES.get(nombre, []):
            db[nombre].create_index(claves, **opciones)


# ---------------------------------------------------------------------------------------------
# Integridad de las referencias PostgreSQL <-> MongoDB
# ---------------------------------------------------------------------------------------------
# (colección, tabla, llave primaria en PostgreSQL, columna con el ObjectId, campo del documento con la llave)
REFERENCIAS = [
    ("series_signos", "serie_signos_ref", "id_serie", "mongo_serie_id", "id_serie"),
    ("metadatos_imagen", "estudio_imagen", "id_estudio", "mongo_metadatos_id", "id_estudio"),
    ("variantes_genomicas", "estudio_genomico", "id_estudio_genomico", "mongo_variantes_id", "id_estudio_genomico"),
    ("explicaciones", "recomendacion", "id_recomendacion", "mongo_explicacion_id", "id_recomendacion"),
    ("evidencias", "evidencia", "id_evidencia", "mongo_doc_id", "id_evidencia"),
]


def verificar_referencias(cur, db=None):
    """Compara cada columna mongo_*_id con su colección. Devuelve una fila por colección con:
    referencias en PostgreSQL, documentos en MongoDB, referencias rotas (el documento no existe o
    apunta a otro registro) y documentos huérfanos (nadie en PostgreSQL los referencia)."""
    db = db if db is not None else mongo()
    informe = []
    for coleccion, tabla, pk, columna, campo in REFERENCIAS:
        cur.execute(f"SELECT {pk} AS pk, {columna} AS ref FROM {tabla} WHERE {columna} IS NOT NULL")
        refs = {oid(r["ref"]): r["pk"] for r in cur.fetchall()}
        docs = {d["_id"]: d.get(campo) for d in db[coleccion].find({}, {campo: 1})}

        rotas = []
        for _id, pk_valor in refs.items():
            if _id not in docs:
                rotas.append(f"{tabla}.{pk}={pk_valor}: no existe el documento {_id}")
            elif campo == "id_evidencia" and docs[_id] is None:
                pass  # el motor crea el documento de evidencia antes de conocer id_evidencia
            elif docs[_id] != pk_valor:
                rotas.append(f"{tabla}.{pk}={pk_valor}: el documento {_id} es de {campo}={docs[_id]}")
        huerfanos = [str(_id) for _id in docs if _id not in refs]

        informe.append({"coleccion": coleccion, "tabla": f"{tabla}.{columna}", "referencias": len(refs),
                        "documentos": len(docs), "rotas": rotas, "huerfanos": huerfanos})
    return informe
