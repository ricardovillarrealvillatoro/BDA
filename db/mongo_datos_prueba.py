"""
MedAssist · Datos de prueba (sintéticos) de MongoDB y sus referencias en PostgreSQL.

Se ejecuta DESPUÉS de cargar todos los scripts SQL (ver README.md), desde la raíz del proyecto:

    python -m db.mongo_datos_prueba             # agrega lo que falte; se puede repetir sin duplicar
    python -m db.mongo_datos_prueba --reiniciar # borra antes las colecciones (solo tras recargar PostgreSQL)

Qué hace:
  1. Crea las colecciones con su validación $jsonSchema e índices (app/mongo.py).
  2. series_signos      + serie_signos_ref    : signos vitales de cada consulta no cancelada, coherentes con
                                                 los antecedentes del paciente (HTA, FA, asma, diabetes, ...).
  3. metadatos_imagen   + estudio_imagen      : metadatos tipo DICOM de los 12 estudios de imagen.
  4. variantes_genomicas + estudio_genomico   : farmacogenómica (pacientes con warfarina) y panel de
                                                 hipercolesterolemia familiar (pacientes con LDL más alto).
  5. explicaciones      + recomendacion       : explicación de las recomendaciones de los datos de prueba,
                                                 armada con su regla y su evidencia (origen = 'datos_prueba').
  6. Verifica que cada referencia de PostgreSQL tenga su documento y al revés.

Todos los datos son ficticios. Los ObjectId se derivan de una llave natural (p. ej. "serie:12:SPO2"),
así que volver a ejecutar el script produce los mismos identificadores. Igual que 06_datos_prueba.sql,
la carga no pasa por la bitácora de auditoría (los triggers se desactivan dentro de la transacción).
"""
import argparse
import calendar
import hashlib
import random
import struct
import sys
import uuid
from datetime import datetime, timedelta

from bson import ObjectId

from app.db import conectar
from app.explicaciones import guardar_explicacion
from app.mongo import mongo, preparar_colecciones, verificar_referencias, ESQUEMAS

AHORA = datetime.now().replace(microsecond=0)
LABORATORIO = 'GenómicaSim · laboratorio ficticio'
TABLAS_SIN_AUDITORIA = ['serie_signos_ref', 'estudio_imagen', 'estudio_genomico', 'recomendacion']


def oid_determinista(clave, fecha):
    # 4 bytes de fecha (como un ObjectId normal) + 8 bytes del hash de la llave natural
    segundos = calendar.timegm(fecha.timetuple()) if isinstance(fecha, datetime) else \
        calendar.timegm(datetime.combine(fecha, datetime.min.time()).timetuple())
    return ObjectId(struct.pack('>I', segundos) + hashlib.sha1(clave.encode()).digest()[:8])


# ---------------------------------------------------------------------------------------------
# 2. Signos vitales
# ---------------------------------------------------------------------------------------------
def momentos(enc):
    """Horas de medición según el tipo de consulta."""
    inicio = enc['fecha_inicio']
    fin = enc['fecha_fin'] or min(AHORA, inicio + timedelta(hours=48 if enc['tipo'] == 'hospitalizacion' else 1))
    if enc['tipo'] == 'consulta':
        pasos = [inicio + timedelta(minutes=5)]
        if fin - inicio >= timedelta(minutes=60):
            pasos.append(fin - timedelta(minutes=10))
    elif enc['tipo'] == 'urgencia':
        pasos = [inicio + timedelta(minutes=5 + 30 * i) for i in range(8)]
    else:
        pasos = [inicio + timedelta(minutes=10) + timedelta(hours=4 * i) for i in range(13)]
    return [t for t in pasos if t <= fin] or [inicio + timedelta(minutes=1)]


def perfil(codigos):
    """Valores basales según antecedentes y diagnósticos (prefijos CIE-10)."""
    tiene = lambda *pref: any(c.startswith(pref) for c in codigos)
    return {
        'SPO2': 94.5 if tiene('J45', 'J44') else (96 if tiene('J06', 'J18') else 97.5),
        'FC': 96 if tiene('I48') else (92 if tiene('A09', 'D50', 'J06') else 74),
        'FR': 19 if tiene('J45', 'J44', 'J06') else 16,
        'PAS': 146 if tiene('I10') else 118,
        'PAD': 91 if tiene('I10') else 75,
        'TEMP': 37.9 if tiene('J06', 'N39', 'A09') else 36.6,
        'GLUCAP': 175 if tiene('E11') else (115 if tiene('R73') else 92),
        'IMC': 33.5 if tiene('E66') else 25.5,
        'diabetes': tiene('E11', 'R73'),
        'fa': tiene('I48'),
    }


def generar_valores(enc, base, antropometria, rng):
    """{codigo: [(t, v), ...]} para una consulta. En urgencias los valores parten alterados y mejoran."""
    tiempos = momentos(enc)
    urgencia = enc['tipo'] == 'urgencia'
    series = {c: [] for c in ['SPO2', 'FC', 'FR', 'PAS', 'PAD', 'TEMP']}
    for i, t in enumerate(tiempos):
        mejora = max(0.0, 1 - i / 4) if urgencia else 0.0  # 1 al llegar, 0 a las ~2 h
        fc_ruido = 12 if base['fa'] else 4
        series['SPO2'].append((t, round(min(100, base['SPO2'] - 3 * mejora + rng.gauss(0, 0.8)))))
        series['FC'].append((t, round(base['FC'] + 18 * mejora + rng.gauss(0, fc_ruido))))
        series['FR'].append((t, round(base['FR'] + 4 * mejora + rng.gauss(0, 1))))
        pas = round(base['PAS'] + 12 * mejora + rng.gauss(0, 6))
        series['PAS'].append((t, pas))
        series['PAD'].append((t, min(pas - 25, round(base['PAD'] + 6 * mejora + rng.gauss(0, 4)))))
        temp_base = base['TEMP'] - (0.25 * i if base['TEMP'] > 37.5 else 0)  # la fiebre cede con el tratamiento
        series['TEMP'].append((t, round(max(36.0, temp_base) + rng.gauss(0, 0.15), 1)))
        if base['diabetes'] and (i == 0 or (enc['tipo'] == 'hospitalizacion' and i % 2 == 0)):
            series.setdefault('GLUCAP', []).append((t, round(base['GLUCAP'] + rng.gauss(0, 25))))
    if enc['tipo'] == 'consulta':
        t = tiempos[0]
        talla, imc = antropometria
        peso = round(imc * (talla / 100) ** 2 + rng.gauss(0, 0.6), 1)
        series['TALLA'] = [(t, talla)]
        series['PESO'] = [(t, peso)]
        series['IMC'] = [(t, round(peso / (talla / 100) ** 2, 1))]
    return series


DISPOSITIVO = {'consulta': 'Monitor de signos vitales de consultorio', 'urgencia': 'Monitor multiparámetro de urgencias',
               'hospitalizacion': 'Monitor de cabecera'}


def cargar_signos(cur, db):
    cur.execute("""
        SELECT t.id_tipo_signo, t.codigo, t.nombre, u.codigo_ucum AS unidad
        FROM tipo_signo_vital t JOIN unidad u ON t.id_unidad = u.id_unidad
    """)
    tipos = {t['codigo']: t for t in cur.fetchall()}
    cur.execute("""
        SELECT e.id_encuentro, e.id_paciente, e.tipo, e.fecha_inicio, e.fecha_fin, p.sexo,
               ARRAY(SELECT a.codigo_cie10 FROM antecedente a
                     WHERE a.id_paciente = e.id_paciente AND a.estado = 'activo' AND a.codigo_cie10 IS NOT NULL
                     UNION
                     SELECT d.codigo_cie10 FROM diagnostico d
                     WHERE d.id_encuentro = e.id_encuentro AND d.estado <> 'descartado') AS codigos
        FROM encuentro e JOIN paciente p ON e.id_paciente = p.id_paciente
        WHERE e.estado <> 'cancelado'
        ORDER BY e.id_encuentro
    """)
    encuentros = cur.fetchall()
    cur.execute("SELECT DISTINCT id_encuentro, id_tipo_signo FROM serie_signos_ref")
    existentes = {(r['id_encuentro'], r['id_tipo_signo']) for r in cur.fetchall()}

    nuevas = mediciones = 0
    for enc in encuentros:
        rng = random.Random(f"signos:{enc['id_encuentro']}")
        rng_paciente = random.Random(f"paciente:{enc['id_paciente']}")  # talla e IMC estables por paciente
        talla = round(rng_paciente.gauss(171 if enc['sexo'] == 'M' else 158, 6))
        base = perfil(enc['codigos'] or [])
        imc = base['IMC'] + rng_paciente.gauss(0, 1.5)
        for codigo, puntos in generar_valores(enc, base, (talla, imc), rng).items():
            tipo = tipos[codigo]
            if (enc['id_encuentro'], tipo['id_tipo_signo']) in existentes:
                continue  # ya hay una serie (de una carga anterior o capturada en la app): no se toca
            _id = oid_determinista(f"serie:{enc['id_encuentro']}:{codigo}", puntos[0][0])
            dispositivo = DISPOSITIVO[enc['tipo']]
            cur.execute("""
                INSERT INTO serie_signos_ref (id_encuentro, id_tipo_signo, mongo_serie_id, fecha_inicio, fecha_fin, dispositivo)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING id_serie
            """, (enc['id_encuentro'], tipo['id_tipo_signo'], str(_id), puntos[0][0], puntos[-1][0], dispositivo))
            id_serie = cur.fetchone()['id_serie']
            db.series_signos.replace_one({'_id': _id}, {
                '_id': _id, 'id_serie': id_serie, 'id_encuentro': enc['id_encuentro'],
                'id_paciente': enc['id_paciente'], 'id_tipo_signo': tipo['id_tipo_signo'],
                'codigo': codigo, 'nombre': tipo['nombre'], 'unidad': tipo['unidad'], 'dispositivo': dispositivo,
                'fecha_inicio': puntos[0][0], 'fecha_fin': puntos[-1][0],
                'mediciones': [{'t': t, 'v': v, 'dispositivo': dispositivo, 'origen': 'datos_prueba'} for t, v in puntos],
                'sintetico': True,
            }, upsert=True)
            nuevas += 1
            mediciones += len(puntos)
    return f"{nuevas} series nuevas con {mediciones} mediciones ({len(encuentros)} consultas no canceladas)"


# ---------------------------------------------------------------------------------------------
# 3. Metadatos de imagen
# ---------------------------------------------------------------------------------------------
SERIES_IMAGEN = {
    'RX': ('Tórax', [('PA', 1, {'kvp': 120, 'mas': 3.2, 'distancia_cm': 180}),
                     ('Lateral', 1, {'kvp': 125, 'mas': 6.0, 'distancia_cm': 180})]),
    'US': ('Abdomen', [('Hígado y vía biliar', 14, {'transductor': 'convexo', 'frecuencia_mhz': 3.5}),
                       ('Riñones', 8, {'transductor': 'convexo', 'frecuencia_mhz': 3.5}),
                       ('Bazo y páncreas', 6, {'transductor': 'convexo', 'frecuencia_mhz': 3.5})]),
    'TC': ('Cráneo', [('Axial sin contraste', 36, {'kvp': 120, 'grosor_mm': 5.0}),
                      ('Reconstrucción ósea', 36, {'kvp': 120, 'grosor_mm': 1.25})]),
    'RM': ('Cráneo', [('T1 axial', 24, {'tesla': 1.5}), ('T2 axial', 24, {'tesla': 1.5}),
                      ('FLAIR', 24, {'tesla': 1.5})]),
}
EQUIPO = {'RX': 'Sala de rayos X digital 1', 'US': 'Ultrasonido general 2', 'TC': 'Tomógrafo 64 cortes', 'RM': 'Resonador 1.5 T'}


def cargar_imagen(cur, db):
    cur.execute("""
        SELECT ei.id_estudio, ei.id_detalle, ei.uri_pacs, ei.conclusion, ei.fecha_estudio,
               p.nombre AS prueba, p.codigo_loinc, p.modalidad, e.id_paciente, e.id_encuentro
        FROM estudio_imagen ei
        JOIN detalle_orden d ON ei.id_detalle = d.id_detalle
        JOIN prueba p ON d.id_prueba = p.id_prueba
        JOIN orden_medica o ON d.id_orden = o.id_orden
        JOIN encuentro e ON o.id_encuentro = e.id_encuentro
        WHERE ei.mongo_metadatos_id IS NULL
        ORDER BY ei.id_estudio
    """)
    estudios = cur.fetchall()
    for est in estudios:
        _id = oid_determinista(f"imagen:{est['id_estudio']}", est['fecha_estudio'])
        region, series = SERIES_IMAGEN[est['modalidad']]
        uid = '2.25.' + str(uuid.uuid5(uuid.NAMESPACE_URL, est['uri_pacs']).int)  # UID DICOM derivado de un UUID
        db.metadatos_imagen.replace_one({'_id': _id}, {
            '_id': _id, 'id_estudio': est['id_estudio'], 'id_paciente': est['id_paciente'],
            'id_encuentro': est['id_encuentro'], 'id_detalle': est['id_detalle'],
            'modalidad': est['modalidad'], 'prueba': est['prueba'], 'codigo_loinc': est['codigo_loinc'],
            'region': region, 'uri_pacs': est['uri_pacs'], 'study_instance_uid': uid,
            'fecha_estudio': est['fecha_estudio'],
            'equipo': {'nombre': EQUIPO[est['modalidad']], 'institucion': 'MedAssist (datos ficticios)'},
            'series': [{'numero': i + 1, 'descripcion': desc, 'imagenes': n,
                        'series_instance_uid': f"{uid}.{i + 1}", 'parametros': params}
                       for i, (desc, n, params) in enumerate(series)],
            'total_imagenes': sum(n for _, n, _ in series),
            'conclusion': est['conclusion'], 'sintetico': True,
        }, upsert=True)
        cur.execute("UPDATE estudio_imagen SET mongo_metadatos_id = %s WHERE id_estudio = %s",
                    (str(_id), est['id_estudio']))
    return f"{len(estudios)} estudios con metadatos nuevos"


# ---------------------------------------------------------------------------------------------
# 4. Variantes genómicas (estructura flexible: cada tipo de estudio guarda contenido distinto)
# ---------------------------------------------------------------------------------------------
FARMACOGENOMICA = [
    # (diplotipo CYP2C9, fenotipo, genotipo VKORC1 -1639G>A, sensibilidad, recomendación)
    ('*1/*1', 'Metabolizador normal', 'G/G', 'Sensibilidad habitual',
     'Dosis inicial habitual de warfarina ajustada por INR.'),
    ('*1/*2', 'Metabolizador intermedio', 'G/A', 'Sensibilidad intermedia',
     'Considerar dosis inicial menor de warfarina y vigilancia estrecha del INR.'),
    ('*1/*3', 'Metabolizador intermedio', 'A/A', 'Sensibilidad alta',
     'Dosis inicial reducida de warfarina; usar algoritmo farmacogenético de dosificación.'),
    ('*2/*3', 'Metabolizador lento', 'G/A', 'Sensibilidad alta',
     'Dosis inicial muy reducida de warfarina o considerar un anticoagulante alternativo.'),
]
PANEL_HF = [
    {'gen': 'LDLR', 'transcrito': 'NM_000527.5', 'hgvs_c': 'c.1775G>A', 'hgvs_p': 'p.Gly592Glu',
     'cigosidad': 'heterocigota', 'clasificacion_acmg': 'Patogénica', 'frecuencia_alelica': 0.49},
    {'gen': 'APOB', 'transcrito': 'NM_000384.3', 'hgvs_c': 'c.10580G>A', 'hgvs_p': 'p.Arg3527Gln',
     'cigosidad': 'heterocigota', 'clasificacion_acmg': 'Significado incierto', 'frecuencia_alelica': 0.51},
]


def cargar_genomica(cur, db):
    cur.execute("""
        SELECT e.id_paciente, MIN(e.fecha_inicio)::date AS primera
        FROM prescripcion pr JOIN encuentro e ON pr.id_encuentro = e.id_encuentro
        JOIN medicamento m ON pr.id_medicamento = m.id_medicamento
        WHERE m.nombre_comercial ILIKE 'warfarina%'
        GROUP BY e.id_paciente ORDER BY e.id_paciente
    """)
    estudios = [(r['id_paciente'], 'farmacogenomica', r['primera'] - timedelta(days=21), FARMACOGENOMICA[i % 4])
                for i, r in enumerate(cur.fetchall())]
    cur.execute("""
        SELECT e.id_paciente, MAX(r.valor_numerico) AS ldl, MIN(e.fecha_inicio)::date AS primera
        FROM resultado r JOIN detalle_orden d ON r.id_detalle = d.id_detalle
        JOIN prueba p ON d.id_prueba = p.id_prueba AND p.codigo_loinc = '13457-7'
        JOIN orden_medica o ON d.id_orden = o.id_orden JOIN encuentro e ON o.id_encuentro = e.id_encuentro
        GROUP BY e.id_paciente ORDER BY ldl DESC, e.id_paciente LIMIT 2
    """)
    estudios += [(r['id_paciente'], 'panel', r['primera'] + timedelta(days=14), PANEL_HF[i])
                 for i, r in enumerate(cur.fetchall())]

    nuevos = 0
    for id_paciente, tipo, fecha, datos in estudios:
        cur.execute("SELECT 1 FROM estudio_genomico WHERE id_paciente = %s AND tipo_estudio = %s",
                    (id_paciente, tipo))
        if cur.fetchone():
            continue
        _id = oid_determinista(f"genomica:{id_paciente}:{tipo}", fecha)
        doc = {'_id': _id, 'id_paciente': id_paciente, 'tipo_estudio': tipo, 'referencia_genoma': 'GRCh38',
               'laboratorio': LABORATORIO, 'fecha_estudio': datetime.combine(fecha, datetime.min.time()),
               'sintetico': True}
        if tipo == 'farmacogenomica':
            diplotipo, fenotipo, vkorc1, sensibilidad, recomendacion = datos
            doc.update({
                'metodo': 'Genotipado dirigido de farmacogenes',
                'diplotipos': [{'gen': 'CYP2C9', 'diplotipo': diplotipo, 'fenotipo': fenotipo}],
                'variantes': [
                    {'gen': 'VKORC1', 'rsid': 'rs9923231', 'hgvs_c': 'c.-1639G>A', 'genotipo': vkorc1,
                     'fenotipo': sensibilidad + ' a warfarina'},
                    {'gen': 'CYP4F2', 'rsid': 'rs2108622', 'hgvs_c': 'c.1297G>A', 'genotipo': 'C/C'},
                ],
                'implicaciones': [{'farmaco': 'Warfarina', 'grupo_atc': 'B01AA03', 'recomendacion': recomendacion,
                                   'referencia': 'Guía CPIC de warfarina (uso educativo)'}],
            })
        else:
            doc.update({
                'metodo': 'Secuenciación de panel dirigido (NGS)',
                'panel': {'nombre': 'Hipercolesterolemia familiar', 'genes': ['LDLR', 'APOB', 'PCSK9', 'LDLRAP1']},
                'cobertura_media': 280,
                'variantes': [datos],
                'interpretacion': ('Variante compatible con hipercolesterolemia familiar heterocigota.'
                                   if datos['clasificacion_acmg'] == 'Patogénica'
                                   else 'Variante de significado incierto; no confirma ni descarta el diagnóstico.'),
            })
        cur.execute("""
            INSERT INTO estudio_genomico (id_paciente, laboratorio, tipo_estudio, fecha_estudio, mongo_variantes_id)
            VALUES (%s, %s, %s, %s, %s) RETURNING id_estudio_genomico
        """, (id_paciente, LABORATORIO, tipo, fecha, str(_id)))
        doc['id_estudio_genomico'] = cur.fetchone()['id_estudio_genomico']
        db.variantes_genomicas.replace_one({'_id': _id}, doc, upsert=True)
        nuevos += 1
    return f"{nuevos} estudios genómicos nuevos"


# ---------------------------------------------------------------------------------------------
# 5. Explicaciones de las recomendaciones de los datos de prueba
# ---------------------------------------------------------------------------------------------
def cargar_explicaciones(cur, db):
    cur.execute("SELECT id_recomendacion, fecha_hora FROM recomendacion WHERE mongo_explicacion_id IS NULL ORDER BY 1")
    pendientes = cur.fetchall()
    for r in pendientes:
        guardar_explicacion(cur, r['id_recomendacion'], 'datos_prueba',
                            oid_determinista(f"explicacion:{r['id_recomendacion']}", r['fecha_hora']))
    return f"{len(pendientes)} explicaciones nuevas"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--reiniciar', action='store_true',
                        help='borra las colecciones de MongoDB antes de cargar (usar solo después de recargar PostgreSQL)')
    args = parser.parse_args()

    db = mongo()
    db.client.admin.command('ping')
    print(f"MongoDB: {db.client.address[0]}:{db.client.address[1]} · base {db.name}")
    if args.reiniciar:
        for nombre in ESQUEMAS:
            db.drop_collection(nombre)
        print("Colecciones borradas.")
    preparar_colecciones(db)
    print(f"Colecciones con validación e índices: {', '.join(ESQUEMAS)}")

    with conectar() as conn:
        with conn.cursor() as cur:
            for tabla in TABLAS_SIN_AUDITORIA:
                cur.execute(f"ALTER TABLE {tabla} DISABLE TRIGGER USER")
            for paso, funcion in [('Signos vitales', cargar_signos), ('Imagen', cargar_imagen),
                                  ('Genómica', cargar_genomica), ('Explicaciones', cargar_explicaciones)]:
                print(f"  {paso:15} {funcion(cur, db)}")
            for tabla in TABLAS_SIN_AUDITORIA:
                cur.execute(f"ALTER TABLE {tabla} ENABLE TRIGGER USER")

        with conn.cursor() as cur:
            return imprimir_verificacion(verificar_referencias(cur, db))


def imprimir_verificacion(informe):
    print("\nVerificación PostgreSQL <-> MongoDB")
    print(f"  {'colección':20} {'referencia en PostgreSQL':40} {'refs':>5} {'docs':>5} {'rotas':>6} {'huérf.':>6}")
    problemas = 0
    for f in informe:
        print(f"  {f['coleccion']:20} {f['tabla']:40} {f['referencias']:5} {f['documentos']:5} "
              f"{len(f['rotas']):6} {len(f['huerfanos']):6}")
        for detalle in f['rotas'][:5]:
            print(f"      rota: {detalle}")
        for _id in f['huerfanos'][:5]:
            print(f"      huérfano: {f['coleccion']} {_id}")
        problemas += len(f['rotas']) + len(f['huerfanos'])
    print("  Todo en orden." if not problemas else f"  {problemas} problema(s) de integridad.")
    return 1 if problemas else 0


if __name__ == '__main__':
    sys.exit(main())
