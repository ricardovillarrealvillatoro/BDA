-- =====================================================================
-- MedAssist · Asistente conversacional por reglas (chatbot "tonto")
-- Se carga después de 07_multimodal.sql. Se puede volver a ejecutar: actualiza el flujo sin duplicarlo.
--
-- No es inteligencia artificial: es un árbol de decisión. Cada nodo tiene un mensaje y opciones que llevan
-- a otro nodo; el texto libre solo se compara con palabras clave (fn_chatbot_siguiente). Algunos nodos
-- piden a Flask una consulta de datos (columna accion, app/chatbot.py), siempre de solo lectura y
-- limitada a los pacientes del usuario. El asistente no diagnostica ni registra datos clínicos.
-- =====================================================================

CREATE TABLE IF NOT EXISTS chatbot_nodo (
  clave    VARCHAR(30) PRIMARY KEY,
  mensaje  TEXT        NOT NULL,
  accion   VARCHAR(30)                -- consulta que Flask ejecuta al llegar al nodo (NULL: solo el mensaje)
);

CREATE TABLE IF NOT EXISTS chatbot_opcion (
  id_opcion      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  clave_nodo     VARCHAR(30)  NOT NULL REFERENCES chatbot_nodo(clave) ON DELETE CASCADE,
  orden          SMALLINT     NOT NULL,
  texto          VARCHAR(80)  NOT NULL,
  palabras_clave TEXT,                 -- separadas por coma; se comparan sin acentos ni mayúsculas
  destino        VARCHAR(30)  NOT NULL REFERENCES chatbot_nodo(clave),
  CONSTRAINT uq_chatbot_opcion UNIQUE (clave_nodo, orden)
);

-- Conversaciones: qué escribió o eligió cada usuario, a qué nodo llevó y si el asistente lo reconoció
CREATE TABLE IF NOT EXISTS chatbot_mensaje (
  id_mensaje   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  id_usuario   BIGINT      NOT NULL REFERENCES usuario(id_usuario),
  nodo_origen  VARCHAR(30),
  entrada      VARCHAR(300) NOT NULL,
  nodo_destino VARCHAR(30),
  reconocido   BOOLEAN     NOT NULL,
  fecha_hora   TIMESTAMP   NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_chatbot_mensaje_usuario ON chatbot_mensaje (id_usuario, fecha_hora DESC);

-- Texto en minúsculas, sin acentos ni signos, con espacios simples: así «¿Qué ERES?» y «que eres» coinciden
CREATE OR REPLACE FUNCTION fn_chatbot_normalizar(p_texto TEXT)
RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
    SELECT trim(regexp_replace(
        translate(lower(COALESCE(p_texto, '')), 'áéíóúüñ¿?¡!.,;:', 'aeiouun        '), '\s+', ' ', 'g'))
$$;

-- Siguiente nodo para un texto libre escrito en el nodo actual, o NULL si no se reconoce.
-- Primero las opciones del nodo actual (texto completo, luego palabras clave); si nada coincide, las del
-- menú de inicio, para que «pendientes» o «menú» funcionen desde cualquier punto de la conversación.
CREATE OR REPLACE FUNCTION fn_chatbot_siguiente(p_nodo VARCHAR, p_texto TEXT)
RETURNS VARCHAR LANGUAGE sql STABLE AS $$
    WITH entrada AS (SELECT fn_chatbot_normalizar(p_texto) AS t),
    candidatas AS (
        SELECT o.destino, o.orden,
               CASE WHEN o.clave_nodo = p_nodo THEN 0 ELSE 1 END AS lugar,
               CASE WHEN fn_chatbot_normalizar(o.texto) = e.t THEN 0 ELSE 1 END AS exacta
        FROM chatbot_opcion o CROSS JOIN entrada e
        WHERE o.clave_nodo IN (p_nodo, 'inicio') AND e.t <> ''
          AND (fn_chatbot_normalizar(o.texto) = e.t
               OR EXISTS (SELECT 1 FROM unnest(string_to_array(o.palabras_clave, ',')) AS k
                          WHERE fn_chatbot_normalizar(k) <> ''
                            AND (' ' || e.t || ' ') LIKE '% ' || fn_chatbot_normalizar(k) || ' %'))
    )
    SELECT destino FROM candidatas ORDER BY lugar, exacta, orden LIMIT 1
$$;

-- ---------------------------------------------------------------------
-- El flujo
-- ---------------------------------------------------------------------
INSERT INTO chatbot_nodo (clave, mensaje, accion) VALUES
  ('inicio', E'Hola, soy el asistente de MedAssist.\nSigo un flujo fijo: elija una opción o escriba una palabra clave (por ejemplo «pendientes» o «concordancia»).', NULL),
  ('mis_consultas', 'Estas son sus consultas abiertas. Elija un paciente:', 'mis_consultas'),
  ('paciente', '¿Qué quiere ver de este paciente?', 'paciente'),
  ('paciente_resumen', 'Resumen del paciente:', 'paciente_resumen'),
  ('paciente_signos', 'Últimos signos vitales de la consulta (MongoDB):', 'paciente_signos'),
  ('paciente_laboratorio', 'Últimos resultados de laboratorio del paciente:', 'paciente_laboratorio'),
  ('paciente_estudios', 'Genómica e imagen del paciente (MongoDB):', 'paciente_estudios'),
  ('paciente_recomendaciones', 'Recomendaciones del copiloto en esta consulta:', 'paciente_recomendaciones'),
  ('mis_pendientes', 'Recomendaciones pendientes de decisión en sus consultas abiertas:', 'mis_pendientes'),
  ('explicar', 'Así llegó el copiloto a esta recomendación (simulada; la decisión es suya):', 'explicar'),
  ('mi_concordancia', 'Su concordancia con el copiloto (calculada en PostgreSQL):', 'mi_concordancia'),
  ('ayuda', '¿Qué quiere hacer?', NULL),
  ('ayuda_signo', E'Para registrar un signo vital:\n1. Abra la consulta (Consultas → la consulta abierta).\n2. En «Signos vitales» elija el signo, escriba el valor y, si quiere, la hora y el dispositivo.\n3. Pulse «Registrar signo vital». El copiloto evalúa las reglas solo y, si alguna se cumple, le muestra la recomendación.', NULL),
  ('ayuda_resultado', E'Para capturar un resultado de laboratorio:\n1. En la consulta, cree una orden con la prueba (Órdenes → Nueva orden).\n2. En «Laboratorio», capture el valor en la prueba pendiente.\n3. El copiloto evalúa las reglas al guardar el resultado.', NULL),
  ('ayuda_decision', E'Para decidir sobre una recomendación:\n1. Ábrala desde la consulta o desde «Recomendaciones pendientes».\n2. Elija Aceptar, Modificar (escriba la acción final) o Rechazar.\n3. Escriba la justificación (mínimo 10 caracteres) y registre la decisión. Es única y definitiva.', NULL),
  ('ayuda_regla', E'Para crear o probar una regla (administrador clínico):\n1. Reglas clínicas → Nueva regla, o «Nueva versión» de una existente.\n2. Arme las condiciones (AND, OR, AL_MENOS) y revise la validación.\n3. «Probar con un escenario simulado» no guarda nada; «Activar» hace que el motor la use.', NULL),
  ('que_eres', E'Soy un asistente basado en reglas, no una inteligencia artificial.\nSigo un flujo fijo guardado en la base de datos (tablas chatbot_nodo y chatbot_opcion) y reconozco solo palabras clave.\nNo doy diagnósticos ni tomo decisiones: consulto datos de sus pacientes y le indico dónde hacer cada cosa. La decisión clínica siempre es del médico.', NULL)
ON CONFLICT (clave) DO UPDATE SET mensaje = EXCLUDED.mensaje, accion = EXCLUDED.accion;

INSERT INTO chatbot_opcion (clave_nodo, orden, texto, palabras_clave, destino) VALUES
  ('inicio', 1, 'Mis consultas abiertas', 'consultas,consulta,pacientes,paciente,abiertas', 'mis_consultas'),
  ('inicio', 2, 'Recomendaciones pendientes', 'pendientes,pendiente,recomendaciones,alertas,copiloto', 'mis_pendientes'),
  ('inicio', 3, 'Mi concordancia', 'concordancia,indicadores,rendimiento,estadisticas', 'mi_concordancia'),
  ('inicio', 4, '¿Cómo registro algo?', 'como,registrar,registro,capturar,ayuda', 'ayuda'),
  ('inicio', 5, '¿Qué eres?', 'que eres,quien eres,ia,inteligencia,bot,asistente', 'que_eres'),
  ('inicio', 6, 'Menú principal', 'inicio,menu,volver,salir,regresar,hola,buenas', 'inicio'),

  ('mis_consultas', 1, 'Volver al inicio', 'inicio,menu,volver', 'inicio'),

  ('paciente', 1, 'Resumen', 'resumen,datos,antecedentes,alergias,medicacion', 'paciente_resumen'),
  ('paciente', 2, 'Signos vitales', 'signos,signo,vitales,saturacion,presion', 'paciente_signos'),
  ('paciente', 3, 'Laboratorio', 'laboratorio,resultados,lab,analisis', 'paciente_laboratorio'),
  ('paciente', 4, 'Genómica e imagen', 'genomica,variantes,imagen,estudios,radiografia', 'paciente_estudios'),
  ('paciente', 5, 'Recomendaciones', 'recomendaciones,recomendacion,copiloto,alertas', 'paciente_recomendaciones'),
  ('paciente', 6, 'Otro paciente', 'otro,cambiar', 'mis_consultas'),
  ('paciente', 7, 'Volver al inicio', 'inicio,menu,volver', 'inicio')
ON CONFLICT (clave_nodo, orden) DO UPDATE
  SET texto = EXCLUDED.texto, palabras_clave = EXCLUDED.palabras_clave, destino = EXCLUDED.destino;

-- Después de ver un dato del paciente: volver a sus opciones o al inicio
INSERT INTO chatbot_opcion (clave_nodo, orden, texto, palabras_clave, destino)
SELECT n.clave, x.orden, x.texto, x.palabras, x.destino
FROM (VALUES ('paciente_resumen'), ('paciente_signos'), ('paciente_laboratorio'), ('paciente_estudios'),
             ('paciente_recomendaciones')) AS n(clave)
CROSS JOIN (VALUES (1, 'Ver otra cosa de este paciente', 'otra,mas,paciente', 'paciente'),
                   (2, 'Volver al inicio', 'inicio,menu,volver', 'inicio')) AS x(orden, texto, palabras, destino)
ON CONFLICT (clave_nodo, orden) DO UPDATE
  SET texto = EXCLUDED.texto, palabras_clave = EXCLUDED.palabras_clave, destino = EXCLUDED.destino;

INSERT INTO chatbot_opcion (clave_nodo, orden, texto, palabras_clave, destino) VALUES
  ('mis_pendientes', 1, 'Volver al inicio', 'inicio,menu,volver', 'inicio'),
  ('explicar', 1, 'Otras pendientes', 'otras,pendientes', 'mis_pendientes'),
  ('explicar', 2, 'Volver al inicio', 'inicio,menu,volver', 'inicio'),
  ('mi_concordancia', 1, 'Volver al inicio', 'inicio,menu,volver', 'inicio'),
  ('ayuda', 1, 'Registrar un signo vital', 'signo,signos,vital,vitales', 'ayuda_signo'),
  ('ayuda', 2, 'Capturar un resultado de laboratorio', 'resultado,laboratorio,lab', 'ayuda_resultado'),
  ('ayuda', 3, 'Decidir sobre una recomendación', 'decidir,decido,decision,aceptar,rechazar,modificar', 'ayuda_decision'),
  ('ayuda', 4, 'Crear o probar una regla', 'regla,reglas,crear,probar', 'ayuda_regla'),
  ('ayuda', 5, 'Volver al inicio', 'inicio,menu,volver', 'inicio'),
  ('que_eres', 1, 'Volver al inicio', 'inicio,menu,volver', 'inicio')
ON CONFLICT (clave_nodo, orden) DO UPDATE
  SET texto = EXCLUDED.texto, palabras_clave = EXCLUDED.palabras_clave, destino = EXCLUDED.destino;

INSERT INTO chatbot_opcion (clave_nodo, orden, texto, palabras_clave, destino)
SELECT n.clave, x.orden, x.texto, x.palabras, x.destino
FROM (VALUES ('ayuda_signo'), ('ayuda_resultado'), ('ayuda_decision'), ('ayuda_regla')) AS n(clave)
CROSS JOIN (VALUES (1, 'Otra pregunta', 'otra,pregunta,ayuda', 'ayuda'),
                   (2, 'Volver al inicio', 'inicio,menu,volver', 'inicio')) AS x(orden, texto, palabras, destino)
ON CONFLICT (clave_nodo, orden) DO UPDATE
  SET texto = EXCLUDED.texto, palabras_clave = EXCLUDED.palabras_clave, destino = EXCLUDED.destino;
