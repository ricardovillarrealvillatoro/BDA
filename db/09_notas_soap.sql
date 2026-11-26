-- =====================================================================
-- MedAssist · Transcripción de la consulta y nota clínica SOAP
-- Se carga después de 08_chatbot.sql. Se puede volver a ejecutar sin perder notas.
--
-- Sin inteligencia artificial: la transcripción (texto de la conversación médico–paciente, escrito o pegado
-- por el médico) se divide en frases y cada frase se asigna a S, O, A o P comparándola con palabras clave
-- guardadas en soap_palabra_clave (fn_soap_clasificar). Flask completa cada sección con los datos que ya
-- están en la base (signos, laboratorio, diagnósticos, recomendaciones del copiloto, prescripciones) y la
-- guarda como versión nueva con sp_guardar_nota_soap. Cada versión queda tal cual (trigger
-- tg_nota_soap_inmutable); la nota firmada es definitiva y ya no admite versiones nuevas.
-- =====================================================================

-- Bitácora de consultas: la nota es un recurso más (para bases instaladas antes de este script)
ALTER TABLE bitacora_acceso DROP CONSTRAINT IF EXISTS bitacora_acceso_recurso_check;
ALTER TABLE bitacora_acceso ADD CONSTRAINT bitacora_acceso_recurso_check
    CHECK (recurso IN ('expediente','edicion','consulta','recomendacion','informe','laboratorio','nota'));

CREATE TABLE IF NOT EXISTS nota_soap (
  id_nota        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  id_encuentro   BIGINT      NOT NULL REFERENCES encuentro(id_encuentro),
  version        INT         NOT NULL CHECK (version >= 1),
  transcripcion  TEXT,
  subjetivo      TEXT        NOT NULL CHECK (length(trim(subjetivo)) >= 3),
  objetivo       TEXT        NOT NULL CHECK (length(trim(objetivo)) >= 3),
  analisis       TEXT        NOT NULL CHECK (length(trim(analisis)) >= 3),
  plan           TEXT        NOT NULL CHECK (length(trim(plan)) >= 3),
  origen         VARCHAR(10) NOT NULL CHECK (origen IN ('generada','editada')),
  estado         VARCHAR(10) NOT NULL DEFAULT 'borrador' CHECK (estado IN ('borrador','firmada')),
  id_usuario     BIGINT      NOT NULL REFERENCES usuario(id_usuario),
  fecha_hora     TIMESTAMP   NOT NULL DEFAULT LOCALTIMESTAMP,
  fecha_firma    TIMESTAMP,
  CONSTRAINT uq_nota_soap_version UNIQUE (id_encuentro, version),
  CONSTRAINT ck_nota_soap_firma CHECK ((estado = 'firmada') = (fecha_firma IS NOT NULL))
);
-- A lo más una nota firmada por consulta
CREATE UNIQUE INDEX IF NOT EXISTS ux_nota_soap_firmada ON nota_soap (id_encuentro) WHERE estado = 'firmada';

-- Palabras clave de cada sección. Sin acentos y en minúsculas; «*» al final acepta cualquier terminación
-- («recomend*» = recomendar, recomiendo no). Se pueden agregar filas sin tocar código.
CREATE TABLE IF NOT EXISTS soap_palabra_clave (
  id_palabra  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  seccion     CHAR(1)     NOT NULL CHECK (seccion IN ('S','O','A','P')),
  patron      VARCHAR(40) NOT NULL CHECK (patron ~ '^[a-z0-9 ]+\*?$'),
  peso        SMALLINT    NOT NULL DEFAULT 1 CHECK (peso BETWEEN 1 AND 5),
  CONSTRAINT uq_soap_palabra UNIQUE (seccion, patron)
);

-- Minúsculas, sin acentos ni signos, espacios simples
CREATE OR REPLACE FUNCTION fn_soap_normalizar(p_texto TEXT)
RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
    SELECT trim(regexp_replace(
        translate(lower(COALESCE(p_texto, '')), 'áéíóúüñ₂', 'aeiouun2'), '[^a-z0-9]+', ' ', 'g'))
$$;

-- Divide la transcripción en frases y asigna cada una a S, O, A o P.
--   * Una línea puede empezar con quién habla («Paciente:», «Médico:», «Dra.:», «Familiar:» …).
--   * Las preguntas (terminan en «?») no son hallazgos: se omiten (seccion NULL).
--   * Puntaje de una sección = suma de los pesos de sus palabras clave presentes en la frase; lo que dice el
--     paciente o un familiar suma 1 a S. Gana el puntaje mayor; en empate, P > A > O > S.
--   * Una frase sin palabras clave se asume subjetiva si la dice el paciente y se omite si no.
CREATE OR REPLACE FUNCTION fn_soap_clasificar(p_texto TEXT)
RETURNS TABLE (orden INT, hablante TEXT, frase TEXT, seccion CHAR(1), puntaje INT, coincidencias TEXT[], motivo TEXT)
LANGUAGE sql STABLE AS $$
    WITH lineas AS (
        SELECT n, linea,
               lower(substring(linea FROM '(?i)^\s*(paciente|familiar|madre|padre|m[eé]dic[oa]|doctor[a]?|dra?\.?|enfermer[oa])\s*:')) AS quien
        FROM regexp_split_to_table(COALESCE(p_texto, ''), '\r?\n') WITH ORDINALITY AS l(linea, n)
    ),
    frases AS (
        SELECT row_number() OVER (ORDER BY l.n, f.m)::INT AS orden,
               CASE WHEN l.quien IS NULL THEN NULL
                    WHEN l.quien IN ('paciente','familiar','madre','padre') THEN 'paciente'
                    WHEN l.quien LIKE 'enfermer%' THEN 'enfermería'
                    ELSE 'médico' END AS hablante,
               btrim(f.frase) AS frase
        FROM lineas l,
             regexp_split_to_table(
                 CASE WHEN l.quien IS NULL THEN l.linea
                      ELSE regexp_replace(l.linea, '(?i)^\s*[^:]+:\s*', '') END,
                 '(?<=[.!?])\s+') WITH ORDINALITY AS f(frase, m)
        WHERE btrim(f.frase) !~ '^[[:punct:][:space:]]*$'
    ),
    puntos AS (
        SELECT fr.orden, k.seccion, sum(k.peso)::INT AS puntaje, array_agg(k.patron ORDER BY k.patron) AS coincidencias
        FROM frases fr
        JOIN soap_palabra_clave k
          ON ' ' || fn_soap_normalizar(fr.frase) || ' ' ~ ('\m' || replace(k.patron, '*', '[a-z0-9]*') || '\M')
        WHERE fr.frase !~ '\?\s*$'
        GROUP BY fr.orden, k.seccion
    ),
    ganadora AS (
        SELECT DISTINCT ON (fr.orden) fr.orden, p.seccion,
               p.puntaje + CASE WHEN p.seccion = 'S' AND fr.hablante = 'paciente' THEN 1 ELSE 0 END AS puntaje,
               p.coincidencias
        FROM frases fr JOIN puntos p USING (orden)
        ORDER BY fr.orden,
                 p.puntaje + CASE WHEN p.seccion = 'S' AND fr.hablante = 'paciente' THEN 1 ELSE 0 END DESC,
                 array_position(ARRAY['P','A','O','S'], p.seccion::TEXT)
    )
    SELECT fr.orden, fr.hablante, fr.frase,
           CASE WHEN fr.frase ~ '\?\s*$' THEN NULL
                WHEN g.seccion IS NOT NULL THEN g.seccion
                WHEN fr.hablante = 'paciente' THEN 'S'
           END::CHAR(1),
           COALESCE(g.puntaje, 0),
           COALESCE(g.coincidencias, '{}'),
           CASE WHEN fr.frase ~ '\?\s*$' THEN 'pregunta: no es un hallazgo'
                WHEN g.seccion IS NOT NULL THEN 'palabras clave: ' || array_to_string(g.coincidencias, ', ')
                WHEN fr.hablante = 'paciente' THEN 'sin palabras clave; lo dice el paciente'
                ELSE 'sin palabras clave: se omite'
           END
    FROM frases fr LEFT JOIN ganadora g USING (orden)
    ORDER BY fr.orden
$$;

-- Guarda una versión nueva de la nota (generada desde la transcripción o editada por el médico).
-- Solo el médico tratante o un administrador clínico; la consulta no debe estar cancelada ni tener ya una
-- nota firmada. La versión se numera con la consulta bloqueada (dos envíos a la vez no repiten el número).
CREATE OR REPLACE PROCEDURE sp_guardar_nota_soap(
    IN  p_id_encuentro  BIGINT,
    IN  p_id_usuario    BIGINT,
    IN  p_transcripcion TEXT,
    IN  p_subjetivo     TEXT,
    IN  p_objetivo      TEXT,
    IN  p_analisis      TEXT,
    IN  p_plan          TEXT,
    IN  p_origen        VARCHAR(10),
    OUT p_id_nota       BIGINT,
    OUT p_version       INT
)
LANGUAGE plpgsql AS $$
DECLARE
    v_enc     encuentro%ROWTYPE;
    v_firmada nota_soap%ROWTYPE;
    v_seccion RECORD;
BEGIN
    SELECT * INTO v_enc FROM encuentro WHERE id_encuentro = p_id_encuentro FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La consulta % no existe.', p_id_encuentro;
    END IF;
    IF v_enc.estado = 'cancelado' THEN
        RAISE EXCEPTION 'La consulta % está cancelada; no lleva nota clínica.', p_id_encuentro;
    END IF;
    IF v_enc.id_medico <> p_id_usuario AND NOT EXISTS (
           SELECT 1 FROM usuario_rol ur JOIN rol r USING (id_rol)
           WHERE ur.id_usuario = p_id_usuario AND r.nombre = 'admin_clinico') THEN
        RAISE EXCEPTION 'Solo el médico tratante o un administrador clínico escriben la nota de la consulta %.', p_id_encuentro
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO v_firmada FROM nota_soap WHERE id_encuentro = p_id_encuentro AND estado = 'firmada';
    IF FOUND THEN
        RAISE EXCEPTION 'La nota de la consulta % ya fue firmada (versión %, %); no admite cambios.',
            p_id_encuentro, v_firmada.version, to_char(v_firmada.fecha_firma, 'DD/MM/YYYY HH24:MI')
            USING ERRCODE = 'unique_violation';
    END IF;
    IF p_origen NOT IN ('generada','editada') THEN
        RAISE EXCEPTION 'Origen de la nota no válido: %.', p_origen;
    END IF;
    FOR v_seccion IN SELECT * FROM (VALUES ('Subjetivo', p_subjetivo), ('Objetivo', p_objetivo),
                                           ('Análisis', p_analisis), ('Plan', p_plan)) AS s(nombre, texto) LOOP
        IF length(trim(COALESCE(v_seccion.texto, ''))) < 3 THEN
            RAISE EXCEPTION 'La sección % de la nota está vacía.', v_seccion.nombre;
        END IF;
    END LOOP;

    SELECT COALESCE(max(version), 0) + 1 INTO p_version FROM nota_soap WHERE id_encuentro = p_id_encuentro;
    INSERT INTO nota_soap (id_encuentro, version, transcripcion, subjetivo, objetivo, analisis, plan, origen, id_usuario)
    VALUES (p_id_encuentro, p_version, NULLIF(trim(p_transcripcion), ''), trim(p_subjetivo), trim(p_objetivo),
            trim(p_analisis), trim(p_plan), p_origen, p_id_usuario)
    RETURNING id_nota INTO p_id_nota;
END;
$$;

-- Firma la última versión. Solo el médico tratante; después la nota ya no cambia.
CREATE OR REPLACE PROCEDURE sp_firmar_nota_soap(IN p_id_nota BIGINT, IN p_id_usuario BIGINT)
LANGUAGE plpgsql AS $$
DECLARE
    v_nota nota_soap%ROWTYPE;
    v_enc  encuentro%ROWTYPE;
BEGIN
    SELECT * INTO v_nota FROM nota_soap WHERE id_nota = p_id_nota;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La nota % no existe.', p_id_nota;
    END IF;
    SELECT * INTO v_enc FROM encuentro WHERE id_encuentro = v_nota.id_encuentro FOR UPDATE;
    IF v_enc.id_medico <> p_id_usuario THEN
        RAISE EXCEPTION 'Solo el médico tratante firma la nota de la consulta %.', v_enc.id_encuentro
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF v_nota.estado = 'firmada' OR EXISTS (SELECT 1 FROM nota_soap WHERE id_encuentro = v_enc.id_encuentro AND estado = 'firmada') THEN
        RAISE EXCEPTION 'La nota de la consulta % ya está firmada.', v_enc.id_encuentro USING ERRCODE = 'unique_violation';
    END IF;
    IF v_nota.version <> (SELECT max(version) FROM nota_soap WHERE id_encuentro = v_enc.id_encuentro) THEN
        RAISE EXCEPTION 'Solo se firma la última versión de la nota; la versión % ya fue reemplazada.', v_nota.version;
    END IF;
    UPDATE nota_soap SET estado = 'firmada', fecha_firma = LOCALTIMESTAMP WHERE id_nota = p_id_nota;
END;
$$;

-- Cada versión queda como se guardó: el único cambio permitido es firmarla (borrador -> firmada).
-- Después de la firma no se agregan versiones. No se borran notas.
CREATE OR REPLACE FUNCTION fn_nota_soap_inmutable() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Las notas clínicas no se borran (nota %, versión %).', OLD.id_nota, OLD.version;
    ELSIF TG_OP = 'INSERT' THEN
        IF EXISTS (SELECT 1 FROM nota_soap WHERE id_encuentro = NEW.id_encuentro AND estado = 'firmada') THEN
            RAISE EXCEPTION 'La nota de la consulta % ya fue firmada; no admite versiones nuevas.', NEW.id_encuentro;
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.estado = 'borrador' AND NEW.estado = 'firmada' AND NEW.fecha_firma IS NOT NULL
       AND (to_jsonb(NEW) - 'estado' - 'fecha_firma') = (to_jsonb(OLD) - 'estado' - 'fecha_firma') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'La versión % de la nota no se modifica: guarde una versión nueva.', OLD.version;
END;
$$;
CREATE OR REPLACE TRIGGER tg_nota_soap_inmutable
    BEFORE INSERT OR UPDATE OR DELETE ON nota_soap
    FOR EACH ROW EXECUTE FUNCTION fn_nota_soap_inmutable();
CREATE OR REPLACE TRIGGER tg_auditoria_nota_soap
    AFTER INSERT OR UPDATE OR DELETE ON nota_soap
    FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_nota');

-- Palabras clave iniciales
INSERT INTO soap_palabra_clave (seccion, patron, peso) VALUES
  -- S: lo que el paciente cuenta
  ('S','refiere',2), ('S','dolor',1), ('S','duele',2), ('S','me siento',2), ('S','siento',1), ('S','siente',1),
  ('S','desde hace',2), ('S','molestia*',1), ('S','nausea*',1), ('S','mareo*',1), ('S','cansancio',1),
  ('S','fatiga',1), ('S','tos',1), ('S','fiebre',1), ('S','vomito*',1), ('S','diarrea',1), ('S','insomnio',1),
  ('S','ardor',1), ('S','comezon',1), ('S','falta de aire',2), ('S','no puedo',1), ('S','dificultad para',1),
  ('S','empezo',1), ('S','comenzo',1), ('S','preocupa*',1), ('S','sintoma*',1), ('S','alergic*',1),
  ('S','tomo',1), ('S','olvido',1),
  -- O: lo que se mide u observa
  ('O','presion',2), ('O','tension arterial',2), ('O','ta',2), ('O','fc',2), ('O','fr',2),
  ('O','frecuencia cardiaca',2), ('O','frecuencia respiratoria',2), ('O','temperatura',2), ('O','saturacion',2),
  ('O','spo2',2), ('O','peso',1), ('O','talla',1), ('O','imc',2), ('O','exploracion',2), ('O','se observa',2),
  ('O','se ausculta',2), ('O','ausculta*',2), ('O','palpa*',1), ('O','abdomen',1), ('O','mmhg',2), ('O','lpm',2),
  ('O','rpm',2), ('O','kg',1), ('O','glucosa',1), ('O','hemoglobina',1), ('O','laboratorio*',1),
  ('O','resultado*',1), ('O','radiografia',1), ('O','estertores',2), ('O','edema',1), ('O','mucosas',1),
  ('O','consciente',1), ('O','orientad*',1), ('O','a la exploracion',1),
  -- A: lo que el médico concluye
  ('A','diagnostico',2), ('A','impresion diagnostica',3), ('A','probable',2), ('A','sospecha',2),
  ('A','compatible con',2), ('A','se descarta',2), ('A','descartar',1), ('A','cuadro de',1),
  ('A','descompensad*',2), ('A','controlad*',1), ('A','riesgo',1), ('A','se concluye',2), ('A','considero',2),
  ('A','parece',1), ('A','valoracion',1),
  -- P: lo que se va a hacer
  ('P','plan',2), ('P','se indica',3), ('P','indico',2), ('P','se receta',3), ('P','receta',1), ('P','tomar',1),
  ('P','cada',1), ('P','iniciar',2), ('P','se inicia',3), ('P','suspender',2), ('P','continuar',2),
  ('P','control en',2), ('P','cita',2), ('P','regresar',2), ('P','acudir',2), ('P','solicitar',2),
  ('P','se solicita',3), ('P','se pide',2), ('P','interconsulta',2), ('P','referir',2), ('P','dieta',1),
  ('P','ejercicio',1), ('P','reposo',1), ('P','vigilar',1), ('P','signos de alarma',2), ('P','recomend*',1),
  ('P','vamos a',2), ('P','le voy a',2)
ON CONFLICT (seccion, patron) DO UPDATE SET peso = EXCLUDED.peso;
