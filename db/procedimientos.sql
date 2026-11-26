-- =====================================================================
-- MedAssist · Procedimientos almacenados (31, se invocan con CALL desde Flask)
-- Documentación completa (parámetros, tablas, reglas, excepciones, ejemplos y
-- resultados obtenidos): docs/procedimientos.md
-- =====================================================================

-- Alta de un paciente; rechaza fecha de nacimiento futura y CURP repetida (USING COLUMN para el formulario).
CREATE OR REPLACE PROCEDURE sp_registrar_paciente(
    IN p_curp CHAR(18),
    IN p_nombre VARCHAR(80),
    IN p_apellido_paterno VARCHAR(60),
    IN p_apellido_materno VARCHAR(60),
    IN p_fecha_nacimiento DATE,
    IN p_sexo CHAR(1),
    IN p_telefono VARCHAR(20),
    IN p_email VARCHAR(120),
    IN p_direccion VARCHAR(200),
    OUT p_id_paciente BIGINT
)
LANGUAGE plpgsql AS $$
BEGIN
    IF p_fecha_nacimiento > CURRENT_DATE THEN
        RAISE EXCEPTION 'La fecha de nacimiento no puede ser futura.'
            USING ERRCODE = 'check_violation', COLUMN = 'fecha_nacimiento';
    END IF;
    IF EXISTS (SELECT 1 FROM paciente WHERE curp = p_curp) THEN
        RAISE EXCEPTION 'Ya existe un paciente con la CURP %.', p_curp
            USING ERRCODE = 'unique_violation', COLUMN = 'curp';
    END IF;

    INSERT INTO paciente (curp, nombre, apellido_paterno, apellido_materno, fecha_nacimiento, sexo, telefono, email, direccion)
    VALUES (p_curp, p_nombre, p_apellido_paterno, p_apellido_materno, p_fecha_nacimiento, p_sexo, p_telefono, p_email, p_direccion)
    RETURNING id_paciente INTO p_id_paciente;
END;
$$;

-- Baja lógica de un paciente: se conserva la fila y su historial clínico.
CREATE OR REPLACE PROCEDURE sp_desactivar_paciente(
    IN p_id_paciente BIGINT
)
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE paciente
    SET activo = FALSE,
        fecha_baja = NOW()
    WHERE id_paciente = p_id_paciente AND activo = TRUE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'El paciente con ID % no existe o ya está desactivado.', p_id_paciente;
    END IF;
END;
$$;

-- Abre una consulta: paciente activo, médico activo y una sola consulta abierta por paciente.
CREATE OR REPLACE PROCEDURE sp_abrir_encuentro(
    IN p_id_paciente BIGINT,
    IN p_id_medico BIGINT,
    IN p_tipo VARCHAR(20),
    IN p_motivo TEXT,
    OUT p_id_encuentro BIGINT
)
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM paciente WHERE id_paciente = p_id_paciente AND activo) THEN
        RAISE EXCEPTION 'El paciente no existe o está dado de baja.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM usuario WHERE id_usuario = p_id_medico AND activo)
       OR NOT EXISTS (SELECT 1 FROM medico WHERE id_medico = p_id_medico) THEN
        RAISE EXCEPTION 'El médico no existe o su cuenta está desactivada.';
    END IF;
    IF EXISTS (SELECT 1 FROM encuentro WHERE id_paciente = p_id_paciente AND estado = 'abierto') THEN
        RAISE EXCEPTION 'El paciente ya tiene una consulta abierta en curso.';
    END IF;

    INSERT INTO encuentro (id_paciente, id_medico, tipo, estado, fecha_inicio, motivo)
    VALUES (p_id_paciente, p_id_medico, p_tipo, 'abierto', NOW(), p_motivo)
    RETURNING id_encuentro INTO p_id_encuentro;
END;
$$;

-- Cierra una consulta abierta; con p_notas NULL se conservan las notas que ya tenía.
CREATE OR REPLACE PROCEDURE sp_cerrar_encuentro(
    IN p_id_encuentro BIGINT,
    IN p_notas TEXT
)
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE encuentro
    SET estado = 'cerrado',
        fecha_fin = NOW(),
        notas = COALESCE(p_notas, notas)
    WHERE id_encuentro = p_id_encuentro AND estado = 'abierto';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'La consulta % no existe o ya fue cerrada/cancelada.', p_id_encuentro;
    END IF;
END;
$$;

-- Agrega un diagnóstico CIE-10; las restricciones de la tabla impiden un segundo principal o un código repetido.
CREATE OR REPLACE PROCEDURE sp_registrar_diagnostico(
    IN p_id_encuentro BIGINT,
    IN p_codigo_cie10 VARCHAR(10),
    IN p_tipo VARCHAR(12),
    IN p_estado VARCHAR(12)
)
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO diagnostico (id_encuentro, codigo_cie10, tipo, estado, fecha)
    VALUES (p_id_encuentro, p_codigo_cie10, p_tipo, p_estado, NOW());
END;
$$;

-- Receta interna con fecha de inicio de hoy; la tabla valida dosis, frecuencia y que no se repita el mismo día.
CREATE OR REPLACE PROCEDURE sp_prescribir_medicamento(
    IN p_id_encuentro BIGINT,
    IN p_id_medicamento BIGINT,
    IN p_id_medico BIGINT,
    IN p_dosis NUMERIC(10,3),
    IN p_id_unidad_dosis BIGINT,
    IN p_id_via BIGINT,
    IN p_frecuencia_horas SMALLINT,
    IN p_indicacion TEXT
)
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO prescripcion (id_encuentro, id_medicamento, id_medico, origen, dosis, id_unidad_dosis, id_via, frecuencia_horas, fecha_inicio, indicacion)
    VALUES (p_id_encuentro, p_id_medicamento, p_id_medico, 'interna', p_dosis, p_id_unidad_dosis, p_id_via, p_frecuencia_horas, CURRENT_DATE, p_indicacion);
END;
$$;

-- Crea una orden de laboratorio pendiente; Flask agrega sus pruebas (detalle_orden) en la misma transacción.
CREATE OR REPLACE PROCEDURE sp_generar_orden_medica(
    IN p_id_encuentro BIGINT,
    IN p_id_medico BIGINT,
    IN p_prioridad VARCHAR(8),
    OUT p_id_orden BIGINT
)
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO orden_medica (id_encuentro, id_medico, prioridad, estado)
    VALUES (p_id_encuentro, p_id_medico, p_prioridad, 'pendiente')
    RETURNING id_orden INTO p_id_orden;
END;
$$;

-- Guarda el resultado de una prueba de laboratorio: valida tipo de prueba, orden no cancelada, que no tenga ya
-- resultado, valor numérico no negativo y plausible; marca la prueba como reportada, actualiza la orden y
-- devuelve el estado del resultado (normal, fuera_rango, critico o sin_rango).
-- La firma cambió (devuelve el estado): se borra la versión anterior antes de crearla
DROP PROCEDURE IF EXISTS sp_registrar_resultado_laboratorio(BIGINT, NUMERIC, TEXT, BIGINT);
CREATE OR REPLACE PROCEDURE sp_registrar_resultado_laboratorio(
    IN p_id_detalle BIGINT,
    IN p_valor_numerico NUMERIC(12,4),
    IN p_valor_texto TEXT,
    IN p_id_validador BIGINT,
    OUT p_id_resultado BIGINT,
    OUT p_estado VARCHAR(12)
)
LANGUAGE plpgsql AS $$
DECLARE
    d        RECORD;
    v_limite NUMERIC;
BEGIN
    -- Se bloquea el detalle: dos capturas simultáneas de la misma prueba no pueden pasar las dos
    SELECT dt.id_orden, dt.id_prueba, dt.estado AS estado_detalle, pr.tipo, pr.nombre,
           o.estado AS estado_orden, e.estado AS estado_encuentro
    INTO d
    FROM detalle_orden dt
    JOIN prueba pr ON dt.id_prueba = pr.id_prueba
    JOIN orden_medica o ON dt.id_orden = o.id_orden
    JOIN encuentro e ON o.id_encuentro = e.id_encuentro
    WHERE dt.id_detalle = p_id_detalle
    FOR UPDATE OF dt;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La prueba ordenada % no existe.', p_id_detalle;
    END IF;
    IF d.tipo <> 'laboratorio' THEN
        RAISE EXCEPTION '«%» no es una prueba de laboratorio; regístrela desde la consulta.', d.nombre;
    END IF;
    IF d.estado_detalle = 'cancelada' OR d.estado_orden = 'cancelada' OR d.estado_encuentro = 'cancelado' THEN
        RAISE EXCEPTION 'La prueba «%» fue cancelada: no se le captura resultado.', d.nombre;
    END IF;
    IF d.estado_detalle = 'reportada' OR EXISTS (SELECT 1 FROM resultado WHERE id_detalle = p_id_detalle) THEN
        RAISE EXCEPTION 'La prueba «%» ya tiene resultado; no se captura dos veces.', d.nombre
            USING ERRCODE = 'unique_violation';
    END IF;
    IF p_valor_numerico IS NULL THEN
        RAISE EXCEPTION 'Capture el valor numérico de «%» (el texto es solo un comentario).', d.nombre
            USING COLUMN = 'valor_numerico';
    END IF;
    IF p_valor_numerico < 0 THEN
        RAISE EXCEPTION 'El valor de «%» no puede ser negativo.', d.nombre USING COLUMN = 'valor_numerico';
    END IF;
    -- Más de 20 veces el límite superior del rango es un error de captura, no un resultado
    SELECT 20 * max(GREATEST(ref_max, COALESCE(critico_max, ref_max))) INTO v_limite
    FROM rango_referencia WHERE id_prueba = d.id_prueba;
    IF v_limite IS NOT NULL AND p_valor_numerico > v_limite THEN
        RAISE EXCEPTION 'El valor % de «%» no es plausible (más de 20 veces el límite superior del rango); revise la captura.',
            trim_scale(p_valor_numerico), d.nombre USING COLUMN = 'valor_numerico';
    END IF;

    INSERT INTO resultado (id_detalle, valor_numerico, valor_texto, id_validador, fecha_resultado)
    VALUES (p_id_detalle, p_valor_numerico, NULLIF(trim(p_valor_texto), ''), p_id_validador, NOW())
    RETURNING id_resultado INTO p_id_resultado;

    UPDATE detalle_orden SET estado = 'reportada' WHERE id_detalle = p_id_detalle;
    CALL sp_actualizar_estado_orden(d.id_orden);
    p_estado := fn_estado_resultado(p_id_resultado);
END;
$$;

-- Decisión del médico sobre una recomendación del copiloto: una sola por recomendación y solo del
-- médico tratante de la consulta abierta. La fila de la recomendación se bloquea para que dos envíos
-- simultáneos no registren dos decisiones (además de la restricción UNIQUE de decision_medica).
CREATE OR REPLACE PROCEDURE sp_registrar_decision_medica(
    IN p_id_recomendacion BIGINT,
    IN p_id_medico BIGINT,
    IN p_tipo VARCHAR(10),
    IN p_justificacion TEXT,
    IN p_accion_final TEXT DEFAULT NULL
)
LANGUAGE plpgsql AS $$
DECLARE
    v_enc      encuentro%ROWTYPE;
    v_decision RECORD;
BEGIN
    SELECT e.* INTO v_enc
    FROM recomendacion r JOIN encuentro e ON r.id_encuentro = e.id_encuentro
    WHERE r.id_recomendacion = p_id_recomendacion
    FOR UPDATE OF r;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La recomendación % no existe.', p_id_recomendacion;
    END IF;

    SELECT d.tipo, d.fecha_hora, u.nombre || ' ' || u.apellido_paterno AS medico INTO v_decision
    FROM decision_medica d JOIN usuario u ON d.id_medico = u.id_usuario
    WHERE d.id_recomendacion = p_id_recomendacion;
    IF FOUND THEN
        RAISE EXCEPTION 'La recomendación % ya fue respondida (%) por % el %; no se registró otra decisión.',
            p_id_recomendacion, v_decision.tipo, v_decision.medico, to_char(v_decision.fecha_hora, 'DD/MM/YYYY HH24:MI')
            USING ERRCODE = 'unique_violation';
    END IF;

    IF v_enc.estado <> 'abierto' THEN
        RAISE EXCEPTION 'La consulta % ya no está abierta; no se pueden registrar decisiones.', v_enc.id_encuentro;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM medico m JOIN usuario u ON m.id_medico = u.id_usuario
                   WHERE m.id_medico = p_id_medico AND u.activo) THEN
        RAISE EXCEPTION 'Solo un médico activo puede decidir sobre una recomendación.';
    END IF;
    IF p_id_medico <> v_enc.id_medico THEN
        RAISE EXCEPTION 'Solo el médico tratante de la consulta % puede decidir sobre sus recomendaciones.', v_enc.id_encuentro;
    END IF;
    IF p_tipo IS NULL OR p_tipo NOT IN ('aceptada', 'rechazada', 'modificada') THEN
        RAISE EXCEPTION 'Elija si acepta, modifica o rechaza la recomendación.' USING COLUMN = 'tipo';
    END IF;
    IF length(trim(COALESCE(p_justificacion, ''))) < 10 THEN
        RAISE EXCEPTION 'La justificación es obligatoria (mínimo 10 caracteres).' USING COLUMN = 'justificacion';
    END IF;
    IF p_tipo = 'modificada' AND NULLIF(trim(p_accion_final), '') IS NULL THEN
        RAISE EXCEPTION 'Describa la acción final que tomó en lugar de la sugerencia.' USING COLUMN = 'accion_final';
    END IF;

    INSERT INTO decision_medica (id_recomendacion, id_medico, tipo, justificacion, accion_final, fecha_hora)
    VALUES (p_id_recomendacion, p_id_medico, p_tipo, trim(p_justificacion), NULLIF(trim(p_accion_final), ''), NOW());
END;
$$;

-- Asigna una especialidad; si es principal, la anterior deja de serlo (solo una principal por médico).
CREATE OR REPLACE PROCEDURE sp_asignar_especialidad_medico(
    IN p_id_medico BIGINT,
    IN p_id_especialidad BIGINT,
    IN p_cedula_especialidad VARCHAR(20),
    IN p_es_principal BOOLEAN
)
LANGUAGE plpgsql AS $$
BEGIN
    IF p_es_principal THEN
        UPDATE medico_especialidad SET es_principal = FALSE WHERE id_medico = p_id_medico;
    END IF;

    INSERT INTO medico_especialidad (id_medico, id_especialidad, cedula_especialidad, es_principal)
    VALUES (p_id_medico, p_id_especialidad, p_cedula_especialidad, p_es_principal);
END;
$$;

-- Alta de un médico: cuenta de usuario, rol "medico", cédula y (opcional) especialidad principal.
-- Los errores de duplicado indican la columna (USING COLUMN) para mostrarlos junto al campo del formulario.
CREATE OR REPLACE PROCEDURE sp_registrar_medico(
    IN p_username VARCHAR(50),
    IN p_password_hash VARCHAR(255),
    IN p_nombre VARCHAR(80),
    IN p_apellido_paterno VARCHAR(60),
    IN p_apellido_materno VARCHAR(60),
    IN p_email VARCHAR(120),
    IN p_cedula_profesional VARCHAR(20),
    IN p_id_especialidad BIGINT,
    IN p_cedula_especialidad VARCHAR(20),
    OUT p_id_medico BIGINT
)
LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM usuario WHERE username = p_username) THEN
        RAISE EXCEPTION 'El usuario % ya existe.', p_username
            USING ERRCODE = 'unique_violation', COLUMN = 'username';
    END IF;
    IF EXISTS (SELECT 1 FROM usuario WHERE lower(email) = lower(p_email)) THEN
        RAISE EXCEPTION 'El correo % ya está registrado.', p_email
            USING ERRCODE = 'unique_violation', COLUMN = 'email';
    END IF;
    IF EXISTS (SELECT 1 FROM medico WHERE cedula_profesional = p_cedula_profesional) THEN
        RAISE EXCEPTION 'La cédula profesional % ya está registrada.', p_cedula_profesional
            USING ERRCODE = 'unique_violation', COLUMN = 'cedula_profesional';
    END IF;
    IF p_id_especialidad IS NOT NULL AND
       EXISTS (SELECT 1 FROM medico_especialidad WHERE cedula_especialidad = p_cedula_especialidad) THEN
        RAISE EXCEPTION 'La cédula de especialidad % ya está registrada.', p_cedula_especialidad
            USING ERRCODE = 'unique_violation', COLUMN = 'cedula_especialidad';
    END IF;

    INSERT INTO usuario (username, password_hash, nombre, apellido_paterno, apellido_materno, email)
    VALUES (p_username, p_password_hash, p_nombre, p_apellido_paterno, p_apellido_materno, p_email)
    RETURNING id_usuario INTO p_id_medico;

    INSERT INTO usuario_rol (id_usuario, id_rol)
    SELECT p_id_medico, id_rol FROM rol WHERE nombre = 'medico';

    INSERT INTO medico (id_medico, cedula_profesional)
    VALUES (p_id_medico, p_cedula_profesional);

    IF p_id_especialidad IS NOT NULL THEN
        CALL sp_asignar_especialidad_medico(p_id_medico, p_id_especialidad, p_cedula_especialidad, TRUE);
    END IF;
END;
$$;

-- Cambia los datos de un médico; correo y cédula no pueden ser de otro usuario.
CREATE OR REPLACE PROCEDURE sp_actualizar_medico(
    IN p_id_medico BIGINT,
    IN p_nombre VARCHAR(80),
    IN p_apellido_paterno VARCHAR(60),
    IN p_apellido_materno VARCHAR(60),
    IN p_email VARCHAR(120),
    IN p_cedula_profesional VARCHAR(20)
)
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM medico WHERE id_medico = p_id_medico) THEN
        RAISE EXCEPTION 'El médico con ID % no existe.', p_id_medico;
    END IF;
    IF EXISTS (SELECT 1 FROM usuario WHERE lower(email) = lower(p_email) AND id_usuario <> p_id_medico) THEN
        RAISE EXCEPTION 'El correo % ya está registrado.', p_email
            USING ERRCODE = 'unique_violation', COLUMN = 'email';
    END IF;
    IF EXISTS (SELECT 1 FROM medico WHERE cedula_profesional = p_cedula_profesional AND id_medico <> p_id_medico) THEN
        RAISE EXCEPTION 'La cédula profesional % ya está registrada.', p_cedula_profesional
            USING ERRCODE = 'unique_violation', COLUMN = 'cedula_profesional';
    END IF;

    UPDATE usuario
    SET nombre = p_nombre,
        apellido_paterno = p_apellido_paterno,
        apellido_materno = p_apellido_materno,
        email = p_email
    WHERE id_usuario = p_id_medico;

    UPDATE medico SET cedula_profesional = p_cedula_profesional WHERE id_medico = p_id_medico;
END;
$$;

-- Baja lógica (o reactivación) de la cuenta de un médico; su historial clínico se conserva
CREATE OR REPLACE PROCEDURE sp_cambiar_estado_medico(
    IN p_id_medico BIGINT,
    IN p_activo BOOLEAN
)
LANGUAGE plpgsql AS $$
DECLARE
    v_abiertas INTEGER;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM medico WHERE id_medico = p_id_medico) THEN
        RAISE EXCEPTION 'El médico con ID % no existe.', p_id_medico;
    END IF;

    IF NOT p_activo THEN
        SELECT COUNT(*) INTO v_abiertas FROM encuentro WHERE id_medico = p_id_medico AND estado = 'abierto';
        IF v_abiertas > 0 THEN
            RAISE EXCEPTION 'El médico tiene % consulta(s) abierta(s). Ciérrelas o cancélelas antes de desactivar la cuenta.', v_abiertas;
        END IF;
    END IF;

    UPDATE usuario SET activo = p_activo WHERE id_usuario = p_id_medico AND activo <> p_activo;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'La cuenta del médico ya está %.', CASE WHEN p_activo THEN 'activa' ELSE 'desactivada' END;
    END IF;
END;
$$;

-- Corrige tipo, motivo o notas de una consulta que sigue abierta.
CREATE OR REPLACE PROCEDURE sp_actualizar_encuentro(
    IN p_id_encuentro BIGINT,
    IN p_tipo VARCHAR(20),
    IN p_motivo TEXT,
    IN p_notas TEXT
)
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE encuentro
    SET tipo = p_tipo,
        motivo = p_motivo,
        notas = p_notas
    WHERE id_encuentro = p_id_encuentro AND estado = 'abierto';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'La consulta % no existe o ya fue cerrada/cancelada.', p_id_encuentro;
    END IF;
END;
$$;

-- Cancelación de una consulta abierta por error: solo si todavía no tiene información clínica
-- (resultados, diagnósticos confirmados o decisiones sobre recomendaciones). Sus órdenes pendientes se cancelan.
CREATE OR REPLACE PROCEDURE sp_cancelar_encuentro(
    IN p_id_encuentro BIGINT,
    IN p_motivo TEXT
)
LANGUAGE plpgsql AS $$
BEGIN
    IF length(trim(coalesce(p_motivo, ''))) < 10 THEN
        RAISE EXCEPTION 'Explique el motivo de la cancelación (mínimo 10 caracteres).';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM encuentro WHERE id_encuentro = p_id_encuentro AND estado = 'abierto') THEN
        RAISE EXCEPTION 'La consulta % no existe o ya fue cerrada/cancelada.', p_id_encuentro;
    END IF;
    IF EXISTS (SELECT 1 FROM resultado r
               JOIN detalle_orden d ON r.id_detalle = d.id_detalle
               JOIN orden_medica o ON d.id_orden = o.id_orden
               WHERE o.id_encuentro = p_id_encuentro) THEN
        RAISE EXCEPTION 'No se puede cancelar: la consulta ya tiene resultados de laboratorio.';
    END IF;
    IF EXISTS (SELECT 1 FROM diagnostico WHERE id_encuentro = p_id_encuentro AND estado = 'confirmado') THEN
        RAISE EXCEPTION 'No se puede cancelar: la consulta ya tiene diagnósticos confirmados.';
    END IF;
    IF EXISTS (SELECT 1 FROM decision_medica dm
               JOIN recomendacion r ON dm.id_recomendacion = r.id_recomendacion
               WHERE r.id_encuentro = p_id_encuentro) THEN
        RAISE EXCEPTION 'No se puede cancelar: ya hay decisiones médicas sobre sus recomendaciones.';
    END IF;
    IF EXISTS (SELECT 1 FROM serie_signos_ref WHERE id_encuentro = p_id_encuentro) THEN
        RAISE EXCEPTION 'No se puede cancelar: la consulta ya tiene signos vitales registrados.';
    END IF;

    UPDATE detalle_orden SET estado = 'cancelada'
    WHERE estado IN ('pendiente', 'tomada')
      AND id_orden IN (SELECT id_orden FROM orden_medica WHERE id_encuentro = p_id_encuentro);

    UPDATE orden_medica SET estado = 'cancelada'
    WHERE id_encuentro = p_id_encuentro AND estado IN ('pendiente', 'en_proceso');

    UPDATE encuentro
    SET estado = 'cancelado',
        fecha_fin = NOW(),
        notas = concat_ws(E'\n', notas, 'Cancelada: ' || trim(p_motivo))
    WHERE id_encuentro = p_id_encuentro;
END;
$$;

-- Registra una medición de signo vital. PostgreSQL valida y guarda la referencia de la serie
-- (serie_signos_ref); la medición misma la escribe Flask en MongoDB (colección series_signos)
-- antes de confirmar la transacción, así que si MongoDB falla tampoco queda nada en PostgreSQL.
-- Una serie por consulta y tipo de signo: si ya existe se reutiliza su ObjectId; si no, se usa p_mongo_serie_nueva.
-- serie_signos_ref.dispositivo es el dispositivo principal de la serie (el primero registrado); el de cada
-- medición se guarda en MongoDB junto al valor y en la bitácora.
-- Deja en la bitácora el valor capturado (serie_signos_ref no guarda valores, solo la referencia).
CREATE OR REPLACE PROCEDURE sp_registrar_signo_vital(
    IN p_id_encuentro BIGINT,
    IN p_id_tipo_signo BIGINT,
    IN p_valor NUMERIC(8,2),
    IN p_fecha TIMESTAMP,
    IN p_dispositivo VARCHAR(80),
    IN p_mongo_serie_nueva CHAR(24),
    OUT p_id_serie BIGINT,
    OUT p_mongo_serie_id CHAR(24),
    OUT p_estado_valor VARCHAR(12)
)
LANGUAGE plpgsql AS $$
DECLARE
    v_encuentro encuentro%ROWTYPE;
    v_tipo      tipo_signo_vital%ROWTYPE;
    v_unidad    VARCHAR(20);
    v_unidad_tx VARCHAR(20);
    v_min       NUMERIC;
    v_max       NUMERIC;
BEGIN
    SELECT * INTO v_encuentro FROM encuentro WHERE id_encuentro = p_id_encuentro FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La consulta % no existe.', p_id_encuentro;
    END IF;
    IF v_encuentro.estado <> 'abierto' THEN
        RAISE EXCEPTION 'La consulta % no está abierta; no se pueden registrar signos vitales.', p_id_encuentro;
    END IF;

    SELECT * INTO v_tipo FROM tipo_signo_vital WHERE id_tipo_signo = p_id_tipo_signo;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'El tipo de signo vital % no existe.', p_id_tipo_signo USING COLUMN = 'id_tipo_signo';
    END IF;
    SELECT codigo_ucum INTO v_unidad FROM unidad WHERE id_unidad = v_tipo.id_unidad;
    v_unidad_tx := CASE v_unidad WHEN 'Cel' THEN '°C' WHEN 'mm[Hg]' THEN 'mmHg' WHEN 'kg/m2' THEN 'kg/m²' ELSE v_unidad END;

    IF p_valor IS NULL THEN
        RAISE EXCEPTION 'Capture el valor del signo vital.' USING COLUMN = 'valor';
    END IF;
    -- Límites fisiológicamente posibles (no son rangos de referencia): fuera de ellos es un error de captura
    SELECT l.minimo, l.maximo INTO v_min, v_max
    FROM (VALUES ('SPO2', 40, 100), ('FC', 20, 300), ('FR', 4, 80), ('PAS', 40, 300), ('PAD', 20, 200),
                 ('TEMP', 30, 45), ('PESO', 0.5, 400), ('TALLA', 30, 250), ('IMC', 8, 90), ('GLUCAP', 10, 1000))
         AS l(codigo, minimo, maximo)
    WHERE l.codigo = v_tipo.codigo;
    IF v_min IS NOT NULL AND (p_valor < v_min OR p_valor > v_max) THEN
        RAISE EXCEPTION '% = % % no es un valor posible (se aceptan de % a % %).',
            v_tipo.nombre, p_valor, v_unidad_tx, v_min, v_max, v_unidad_tx
            USING ERRCODE = 'check_violation', COLUMN = 'valor';
    END IF;

    p_fecha := COALESCE(p_fecha, date_trunc('second', LOCALTIMESTAMP));
    IF p_fecha < v_encuentro.fecha_inicio THEN
        RAISE EXCEPTION 'La medición (%) no puede ser anterior al inicio de la consulta (%).',
            to_char(p_fecha, 'DD/MM/YYYY HH24:MI'), to_char(v_encuentro.fecha_inicio, 'DD/MM/YYYY HH24:MI')
            USING COLUMN = 'fecha';
    END IF;
    IF p_fecha > LOCALTIMESTAMP + INTERVAL '5 minutes' THEN
        RAISE EXCEPTION 'La medición no puede tener fecha futura.' USING COLUMN = 'fecha';
    END IF;

    -- Serie existente de la consulta para este signo (bloqueada para que dos capturas no creen dos series)
    SELECT id_serie, mongo_serie_id INTO p_id_serie, p_mongo_serie_id
    FROM serie_signos_ref
    WHERE id_encuentro = p_id_encuentro AND id_tipo_signo = p_id_tipo_signo
    ORDER BY fecha_inicio DESC LIMIT 1
    FOR UPDATE;

    IF p_id_serie IS NULL THEN
        IF p_mongo_serie_nueva IS NULL OR p_mongo_serie_nueva !~ '^[0-9a-f]{24}$' THEN
            RAISE EXCEPTION 'Falta el ObjectId de MongoDB para la nueva serie.';
        END IF;
        INSERT INTO serie_signos_ref (id_encuentro, id_tipo_signo, mongo_serie_id, fecha_inicio, fecha_fin, dispositivo)
        VALUES (p_id_encuentro, p_id_tipo_signo, p_mongo_serie_nueva, p_fecha, p_fecha, NULLIF(trim(p_dispositivo), ''))
        RETURNING id_serie, mongo_serie_id INTO p_id_serie, p_mongo_serie_id;
    ELSE
        UPDATE serie_signos_ref
        SET fecha_inicio = LEAST(fecha_inicio, p_fecha),
            fecha_fin = GREATEST(COALESCE(fecha_fin, fecha_inicio), p_fecha),
            dispositivo = COALESCE(dispositivo, NULLIF(trim(p_dispositivo), ''))
        WHERE id_serie = p_id_serie;
    END IF;

    p_estado_valor := CASE
        WHEN p_valor < v_tipo.critico_min OR p_valor > v_tipo.critico_max THEN 'critico'
        WHEN p_valor < v_tipo.ref_min OR p_valor > v_tipo.ref_max THEN 'fuera_rango'
        ELSE 'normal' END;

    INSERT INTO auditoria (id_usuario, tabla, id_registro, accion, valores_anteriores, valores_nuevos, ip)
    VALUES (
        NULLIF(current_setting('app.id_usuario', TRUE), '')::BIGINT,
        'SIGNO_VITAL',
        p_id_serie::TEXT,
        'INSERT',
        NULL,
        jsonb_build_object('id_serie', p_id_serie, 'mongo_serie_id', p_mongo_serie_id, 'id_encuentro', p_id_encuentro,
                           'codigo', v_tipo.codigo, 'valor', p_valor, 'unidad', v_unidad, 'fecha', p_fecha,
                           'estado', p_estado_valor, 'dispositivo', NULLIF(trim(p_dispositivo), '')),
        NULLIF(current_setting('app.ip', TRUE), '')::INET
    );
END;
$$;

-- Motor de reglas del copiloto: evalúa las versiones de regla activas y vigentes sobre una consulta
-- abierta (o solo p_id_version_regla, aunque esté en borrador, para probarla) y guarda cada
-- recomendación con la evidencia de TODAS sus condiciones (cumplidas o no).
--   * Prioridad: la base de la versión; sube un nivel si algún dato que cumplió es crítico.
--   * Pendiente de la misma versión en la consulta: no se duplica; solo puede subir su prioridad.
--   * Ya decidida: solo se genera otra si hay datos posteriores a la última decisión.
-- Datos de MongoDB que Flask lee y manda como JSONB (solo se aceptan los que pertenecen a esta consulta o
-- a su paciente y coinciden con el ObjectId registrado en PostgreSQL):
--   p_signos:   mediciones de signos vitales de la consulta
--     [{"id_serie": 1, "mongo_serie_id": "...", "id_tipo_signo": 1, "t": "2026-10-17T14:05:00", "v": 96}, ...]
--   p_genomica: marcadores de los estudios genómicos del paciente, ya normalizados
--     [{"id_estudio_genomico": 4, "mongo_variantes_id": "...", "gen": "CYP2C9", "marcador": "*2/*3",
--       "genotipo": "*2/*3", "relevancia": "riesgo", "descripcion": "Metabolizador lento", "fecha": "..."}, ...]
--   p_imagen:   hallazgos codificados (CIE-10) de los estudios de imagen del paciente
--     [{"id_estudio": 13, "mongo_metadatos_id": "...", "codigo": "R91", "descripcion": "...", "fecha": "..."}, ...]
-- Devuelve los ids de las recomendaciones generadas y de las pendientes cuya prioridad subió.
-- La evidencia que viene de MongoDB lleva mongo_doc_id: Flask crea ese documento en la colección evidencias.
-- La firma cambió (genómica e imagen): se borra la versión anterior antes de crearla
DROP PROCEDURE IF EXISTS sp_evaluar_reglas_encuentro(BIGINT, JSONB, BIGINT, BIGINT[], BIGINT[]);
CREATE OR REPLACE PROCEDURE sp_evaluar_reglas_encuentro(
    IN p_id_encuentro BIGINT,
    IN p_signos JSONB DEFAULT '[]',
    IN p_genomica JSONB DEFAULT '[]',
    IN p_imagen JSONB DEFAULT '[]',
    IN p_id_version_regla BIGINT DEFAULT NULL,
    INOUT p_generadas BIGINT[] DEFAULT NULL,
    INOUT p_actualizadas BIGINT[] DEFAULT NULL
)
LANGUAGE plpgsql AS $$
DECLARE
    v_estado  VARCHAR(10);
    vr        RECORD;
    v_raiz    BIGINT;
    v_prio    VARCHAR(8);
    v_pend    RECORD;
    v_ult_dec TIMESTAMP;
    v_id_rec  BIGINT;
BEGIN
    p_generadas := '{}';
    p_actualizadas := '{}';
    SELECT estado INTO v_estado FROM encuentro WHERE id_encuentro = p_id_encuentro;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La consulta % no existe.', p_id_encuentro;
    ELSIF v_estado <> 'abierto' THEN
        RAISE EXCEPTION 'Solo se evalúan reglas en consultas abiertas (la consulta % está %).', p_id_encuentro,
            CASE v_estado WHEN 'cerrado' THEN 'cerrada' WHEN 'cancelado' THEN 'cancelada' ELSE v_estado END;
    END IF;

    -- Tablas de trabajo de esta transacción (se borran solas al terminarla)
    IF to_regclass('pg_temp.tmp_signos') IS NULL THEN
        CREATE TEMP TABLE tmp_signos (
            id_serie BIGINT, mongo_serie_id CHAR(24), id_tipo_signo BIGINT, t TIMESTAMP, v NUMERIC
        ) ON COMMIT DROP;
    END IF;
    IF to_regclass('pg_temp.tmp_variantes') IS NULL THEN
        CREATE TEMP TABLE tmp_variantes (
            id_estudio_genomico BIGINT, mongo_variantes_id CHAR(24), gen TEXT, marcador TEXT, genotipo TEXT,
            relevancia TEXT, descripcion TEXT, fecha TIMESTAMP
        ) ON COMMIT DROP;
    END IF;
    IF to_regclass('pg_temp.tmp_hallazgos') IS NULL THEN
        CREATE TEMP TABLE tmp_hallazgos (
            id_estudio BIGINT, mongo_metadatos_id CHAR(24), codigo TEXT, descripcion TEXT, prueba TEXT, fecha TIMESTAMP
        ) ON COMMIT DROP;
    END IF;
    IF to_regclass('pg_temp.tmp_evidencia') IS NULL THEN
        CREATE TEMP TABLE tmp_evidencia (
            id_condicion BIGINT, cumplida BOOLEAN, valor_observado TEXT, id_unidad BIGINT, fecha_dato TIMESTAMP,
            critico BOOLEAN, id_resultado BIGINT, id_diagnostico BIGINT, id_antecedente BIGINT, id_alergia BIGINT,
            id_prescripcion BIGINT, id_serie BIGINT, id_estudio_genomico BIGINT, id_estudio_imagen BIGINT
        ) ON COMMIT DROP;
    END IF;
    TRUNCATE tmp_signos;
    TRUNCATE tmp_variantes;
    TRUNCATE tmp_hallazgos;

    -- Solo se aceptan mediciones de series que pertenecen a esta consulta y con su mismo ObjectId
    INSERT INTO tmp_signos (id_serie, mongo_serie_id, id_tipo_signo, t, v)
    SELECT s.id_serie, s.mongo_serie_id, s.id_tipo_signo, (m ->> 't')::TIMESTAMP, (m ->> 'v')::NUMERIC
    FROM jsonb_array_elements(COALESCE(p_signos, '[]')) m
    JOIN serie_signos_ref s ON s.id_serie = (m ->> 'id_serie')::BIGINT
                           AND s.mongo_serie_id = m ->> 'mongo_serie_id'
                           AND s.id_encuentro = p_id_encuentro;

    -- Marcadores genómicos: estudios del paciente de la consulta, con el mismo ObjectId que PostgreSQL
    INSERT INTO tmp_variantes (id_estudio_genomico, mongo_variantes_id, gen, marcador, genotipo, relevancia, descripcion, fecha)
    SELECT g.id_estudio_genomico, g.mongo_variantes_id, upper(m ->> 'gen'), m ->> 'marcador', m ->> 'genotipo',
           m ->> 'relevancia', m ->> 'descripcion', g.fecha_estudio::TIMESTAMP
    FROM jsonb_array_elements(COALESCE(p_genomica, '[]')) m
    JOIN estudio_genomico g ON g.id_estudio_genomico = (m ->> 'id_estudio_genomico')::BIGINT
                           AND g.mongo_variantes_id = m ->> 'mongo_variantes_id'
    JOIN encuentro e ON e.id_paciente = g.id_paciente AND e.id_encuentro = p_id_encuentro;

    -- Hallazgos de imagen: estudios del paciente de la consulta, con el mismo ObjectId que PostgreSQL
    INSERT INTO tmp_hallazgos (id_estudio, mongo_metadatos_id, codigo, descripcion, prueba, fecha)
    SELECT ei.id_estudio, ei.mongo_metadatos_id, upper(m ->> 'codigo'), m ->> 'descripcion', pr.nombre, ei.fecha_estudio
    FROM jsonb_array_elements(COALESCE(p_imagen, '[]')) m
    JOIN estudio_imagen ei ON ei.id_estudio = (m ->> 'id_estudio')::BIGINT
                          AND ei.mongo_metadatos_id = m ->> 'mongo_metadatos_id'
    JOIN detalle_orden d ON ei.id_detalle = d.id_detalle
    JOIN prueba pr ON d.id_prueba = pr.id_prueba
    JOIN orden_medica o ON d.id_orden = o.id_orden
    JOIN encuentro eo ON o.id_encuentro = eo.id_encuentro
    JOIN encuentro e ON e.id_paciente = eo.id_paciente AND e.id_encuentro = p_id_encuentro;

    FOR vr IN
        SELECT v.id_version_regla, v.prioridad_base, v.plantilla_texto
        FROM version_regla v
        WHERE (p_id_version_regla IS NULL AND v.estado = 'activa'
               AND v.vigente_desde <= CURRENT_DATE AND (v.vigente_hasta IS NULL OR v.vigente_hasta >= CURRENT_DATE))
           OR v.id_version_regla = p_id_version_regla
        ORDER BY v.id_version_regla
    LOOP
        TRUNCATE tmp_evidencia;
        SELECT id_grupo INTO v_raiz FROM grupo_condicion
        WHERE id_version_regla = vr.id_version_regla AND id_grupo_padre IS NULL
        ORDER BY orden LIMIT 1;
        CONTINUE WHEN v_raiz IS NULL;
        CONTINUE WHEN NOT fn_evaluar_grupo(p_id_encuentro, v_raiz);

        v_prio := vr.prioridad_base;
        IF EXISTS (SELECT 1 FROM tmp_evidencia WHERE critico AND cumplida) THEN
            v_prio := fn_subir_prioridad(v_prio);
        END IF;

        -- ¿Ya hay una pendiente de esta versión en la consulta?
        SELECT r.id_recomendacion, r.prioridad_asignada INTO v_pend
        FROM recomendacion r
        LEFT JOIN decision_medica d ON d.id_recomendacion = r.id_recomendacion
        WHERE r.id_encuentro = p_id_encuentro AND r.id_version_regla = vr.id_version_regla
          AND d.id_decision IS NULL
        LIMIT 1;
        IF v_pend.id_recomendacion IS NOT NULL THEN
            IF fn_rank_prioridad(v_prio) > fn_rank_prioridad(v_pend.prioridad_asignada) THEN
                UPDATE recomendacion SET prioridad_asignada = v_prio WHERE id_recomendacion = v_pend.id_recomendacion;
                p_actualizadas := p_actualizadas || v_pend.id_recomendacion;
            END IF;
            CONTINUE;
        END IF;

        -- Ya decidida: se repite solo si algún dato que cumplió es posterior a la última decisión
        SELECT max(d.fecha_hora) INTO v_ult_dec
        FROM recomendacion r JOIN decision_medica d ON d.id_recomendacion = r.id_recomendacion
        WHERE r.id_encuentro = p_id_encuentro AND r.id_version_regla = vr.id_version_regla;
        IF v_ult_dec IS NOT NULL
           AND NOT EXISTS (SELECT 1 FROM tmp_evidencia WHERE cumplida AND fecha_dato > v_ult_dec) THEN
            CONTINUE;
        END IF;

        INSERT INTO recomendacion (id_encuentro, id_version_regla, prioridad_asignada, texto_generado)
        VALUES (p_id_encuentro, vr.id_version_regla, v_prio, vr.plantilla_texto)
        RETURNING id_recomendacion INTO v_id_rec;

        INSERT INTO evidencia (id_recomendacion, id_condicion, cumplida, valor_observado, id_unidad, fecha_dato,
                               id_resultado, id_diagnostico, id_antecedente, id_alergia, id_prescripcion, id_serie,
                               id_estudio_genomico, id_estudio_imagen, mongo_doc_id)
        SELECT v_id_rec, id_condicion, cumplida, left(valor_observado, 100), id_unidad, fecha_dato,
               id_resultado, id_diagnostico, id_antecedente, id_alergia, id_prescripcion, id_serie,
               id_estudio_genomico, id_estudio_imagen,
               CASE WHEN num_nonnulls(id_serie, id_estudio_genomico, id_estudio_imagen) > 0 THEN fn_nuevo_object_id() END
        FROM tmp_evidencia;

        p_generadas := p_generadas || v_id_rec;
    END LOOP;
END;
$$;

-- =====================================================================
-- Editor de reglas. Solo una versión en borrador se edita; una versión publicada (activa, en revisión o
-- retirada) es inmutable (triggers) y para cambiarla se crea una versión nueva a partir de ella.
-- =====================================================================

-- Regla nueva con su versión 1 en borrador y un grupo raíz AND vacío
CREATE OR REPLACE PROCEDURE sp_crear_regla(
    IN p_codigo VARCHAR(10),
    IN p_nombre VARCHAR(150),
    IN p_descripcion TEXT,
    IN p_id_version_protocolo BIGINT,
    IN p_tipo_accion VARCHAR(10),
    IN p_id_pa_objetivo BIGINT,
    IN p_prioridad_base VARCHAR(8),
    IN p_plantilla_texto TEXT,
    IN p_id_autor BIGINT,
    OUT p_id_regla BIGINT,
    OUT p_id_version_regla BIGINT
)
LANGUAGE plpgsql AS $$
BEGIN
    IF NULLIF(trim(p_codigo), '') IS NULL OR NULLIF(trim(p_nombre), '') IS NULL THEN
        RAISE EXCEPTION 'El código y el nombre de la regla son obligatorios.';
    END IF;
    IF EXISTS (SELECT 1 FROM regla_clinica WHERE upper(codigo) = upper(trim(p_codigo))) THEN
        RAISE EXCEPTION 'Ya existe una regla con el código %.', upper(trim(p_codigo))
            USING ERRCODE = 'unique_violation', COLUMN = 'codigo';
    END IF;
    IF EXISTS (SELECT 1 FROM regla_clinica WHERE lower(nombre) = lower(trim(p_nombre))) THEN
        RAISE EXCEPTION 'Ya existe una regla llamada «%».', trim(p_nombre)
            USING ERRCODE = 'unique_violation', COLUMN = 'nombre';
    END IF;
    IF NULLIF(trim(p_plantilla_texto), '') IS NULL THEN
        RAISE EXCEPTION 'Escriba el texto de la recomendación.' USING COLUMN = 'plantilla_texto';
    END IF;
    IF p_tipo_accion IN ('sugerir', 'evitar') AND p_id_pa_objetivo IS NULL THEN
        RAISE EXCEPTION 'Para «%» indique el principio activo.', p_tipo_accion USING COLUMN = 'id_pa_objetivo';
    END IF;

    INSERT INTO regla_clinica (codigo, nombre, descripcion)
    VALUES (upper(trim(p_codigo)), trim(p_nombre), NULLIF(trim(p_descripcion), ''))
    RETURNING id_regla INTO p_id_regla;

    INSERT INTO version_regla (id_regla, numero_version, id_version_protocolo, tipo_accion, id_pa_objetivo,
                               prioridad_base, plantilla_texto, vigente_desde, estado, id_autor)
    VALUES (p_id_regla, 1, p_id_version_protocolo, p_tipo_accion,
            CASE WHEN p_tipo_accion IN ('sugerir', 'evitar') THEN p_id_pa_objetivo END,
            p_prioridad_base, trim(p_plantilla_texto), CURRENT_DATE, 'borrador', p_id_autor)
    RETURNING id_version_regla INTO p_id_version_regla;

    INSERT INTO grupo_condicion (id_version_regla, id_grupo_padre, operador_logico, orden)
    VALUES (p_id_version_regla, NULL, 'AND', 1);
END;
$$;

-- Versión nueva (borrador) de una regla, copiando encabezado, grupos y condiciones de su última versión
CREATE OR REPLACE PROCEDURE sp_nueva_version_regla(
    IN p_id_regla BIGINT,
    IN p_id_autor BIGINT,
    OUT p_id_version_regla BIGINT
)
LANGUAGE plpgsql AS $$
DECLARE
    v_base     version_regla%ROWTYPE;
    v_borrador SMALLINT;
    g          RECORD;
    v_nuevo    BIGINT;
BEGIN
    PERFORM 1 FROM regla_clinica WHERE id_regla = p_id_regla FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La regla % no existe.', p_id_regla;
    END IF;
    SELECT numero_version INTO v_borrador FROM version_regla WHERE id_regla = p_id_regla AND estado = 'borrador';
    IF FOUND THEN
        RAISE EXCEPTION 'La regla ya tiene la versión % en borrador: edítela en lugar de crear otra.', v_borrador;
    END IF;
    SELECT * INTO v_base FROM version_regla WHERE id_regla = p_id_regla ORDER BY numero_version DESC LIMIT 1;

    INSERT INTO version_regla (id_regla, numero_version, id_version_protocolo, tipo_accion, id_pa_objetivo,
                               prioridad_base, plantilla_texto, vigente_desde, estado, id_autor)
    VALUES (p_id_regla, v_base.numero_version + 1, v_base.id_version_protocolo, v_base.tipo_accion,
            v_base.id_pa_objetivo, v_base.prioridad_base, v_base.plantilla_texto, CURRENT_DATE, 'borrador', p_id_autor)
    RETURNING id_version_regla INTO p_id_version_regla;

    -- Grupos de padres a hijos, guardando la correspondencia de ids para enlazar subgrupos y condiciones
    CREATE TEMP TABLE IF NOT EXISTS tmp_mapa_grupo (viejo BIGINT PRIMARY KEY, nuevo BIGINT) ON COMMIT DROP;
    TRUNCATE tmp_mapa_grupo;
    FOR g IN
        WITH RECURSIVE arbol AS (
            SELECT gc.*, 0 AS nivel FROM grupo_condicion gc
            WHERE gc.id_version_regla = v_base.id_version_regla AND gc.id_grupo_padre IS NULL
            UNION ALL
            SELECT h.*, a.nivel + 1 FROM grupo_condicion h JOIN arbol a ON h.id_grupo_padre = a.id_grupo
        )
        SELECT * FROM arbol ORDER BY nivel, orden
    LOOP
        INSERT INTO grupo_condicion (id_version_regla, id_grupo_padre, operador_logico, min_cumplidas, orden)
        VALUES (p_id_version_regla, (SELECT nuevo FROM tmp_mapa_grupo WHERE viejo = g.id_grupo_padre),
                g.operador_logico, g.min_cumplidas, g.orden)
        RETURNING id_grupo INTO v_nuevo;
        INSERT INTO tmp_mapa_grupo VALUES (g.id_grupo, v_nuevo);
    END LOOP;

    INSERT INTO condicion_regla (id_grupo, orden, id_variable, id_operador, valor_numerico, valor_numerico_2,
                                 valor_codigo, id_unidad, ventana_horas)
    SELECT m.nuevo, c.orden, c.id_variable, c.id_operador, c.valor_numerico, c.valor_numerico_2,
           c.valor_codigo, c.id_unidad, c.ventana_horas
    FROM condicion_regla c JOIN tmp_mapa_grupo m ON c.id_grupo = m.viejo;
END;
$$;

-- Cambia el encabezado de una versión en borrador
CREATE OR REPLACE PROCEDURE sp_actualizar_version_regla(
    IN p_id_version_regla BIGINT,
    IN p_id_version_protocolo BIGINT,
    IN p_tipo_accion VARCHAR(10),
    IN p_id_pa_objetivo BIGINT,
    IN p_prioridad_base VARCHAR(8),
    IN p_plantilla_texto TEXT,
    IN p_vigente_desde DATE,
    IN p_vigente_hasta DATE
)
LANGUAGE plpgsql AS $$
BEGIN
    IF NULLIF(trim(p_plantilla_texto), '') IS NULL THEN
        RAISE EXCEPTION 'Escriba el texto de la recomendación.' USING COLUMN = 'plantilla_texto';
    END IF;
    IF p_tipo_accion IN ('sugerir', 'evitar') AND p_id_pa_objetivo IS NULL THEN
        RAISE EXCEPTION 'Para «%» indique el principio activo.', p_tipo_accion USING COLUMN = 'id_pa_objetivo';
    END IF;
    IF p_vigente_hasta IS NOT NULL AND p_vigente_hasta < p_vigente_desde THEN
        RAISE EXCEPTION 'El fin de vigencia es anterior al inicio.' USING COLUMN = 'vigente_hasta';
    END IF;
    UPDATE version_regla
    SET id_version_protocolo = p_id_version_protocolo, tipo_accion = p_tipo_accion,
        id_pa_objetivo = CASE WHEN p_tipo_accion IN ('sugerir', 'evitar') THEN p_id_pa_objetivo END,
        prioridad_base = p_prioridad_base, plantilla_texto = trim(p_plantilla_texto),
        vigente_desde = p_vigente_desde, vigente_hasta = p_vigente_hasta
    WHERE id_version_regla = p_id_version_regla;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La versión de regla % no existe.', p_id_version_regla;
    END IF;
END;
$$;

-- Subgrupo dentro de un grupo de una versión en borrador
CREATE OR REPLACE PROCEDURE sp_agregar_grupo(
    IN p_id_grupo_padre BIGINT,
    IN p_operador_logico VARCHAR(8),
    IN p_min_cumplidas SMALLINT,
    OUT p_id_grupo BIGINT
)
LANGUAGE plpgsql AS $$
DECLARE
    v_version BIGINT;
BEGIN
    SELECT id_version_regla INTO v_version FROM grupo_condicion WHERE id_grupo = p_id_grupo_padre;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'El grupo % no existe.', p_id_grupo_padre;
    END IF;
    IF p_operador_logico NOT IN ('AND', 'OR', 'AL_MENOS') THEN
        RAISE EXCEPTION 'Operador lógico no válido: %.', p_operador_logico;
    END IF;
    IF p_operador_logico = 'AL_MENOS' AND COALESCE(p_min_cumplidas, 0) < 1 THEN
        RAISE EXCEPTION 'Indique cuántos elementos deben cumplirse (al menos 1).' USING COLUMN = 'min_cumplidas';
    END IF;
    INSERT INTO grupo_condicion (id_version_regla, id_grupo_padre, operador_logico, min_cumplidas, orden)
    VALUES (v_version, p_id_grupo_padre, p_operador_logico,
            CASE WHEN p_operador_logico = 'AL_MENOS' THEN p_min_cumplidas END,
            (SELECT COALESCE(max(orden), 0) + 1 FROM grupo_condicion WHERE id_grupo_padre = p_id_grupo_padre))
    RETURNING id_grupo INTO p_id_grupo;
END;
$$;

-- Cambia el operador lógico de un grupo de una versión en borrador
CREATE OR REPLACE PROCEDURE sp_actualizar_grupo(
    IN p_id_grupo BIGINT,
    IN p_operador_logico VARCHAR(8),
    IN p_min_cumplidas SMALLINT
)
LANGUAGE plpgsql AS $$
BEGIN
    IF p_operador_logico NOT IN ('AND', 'OR', 'AL_MENOS') THEN
        RAISE EXCEPTION 'Operador lógico no válido: %.', p_operador_logico;
    END IF;
    IF p_operador_logico = 'AL_MENOS' AND COALESCE(p_min_cumplidas, 0) < 1 THEN
        RAISE EXCEPTION 'Indique cuántos elementos deben cumplirse (al menos 1).' USING COLUMN = 'min_cumplidas';
    END IF;
    UPDATE grupo_condicion
    SET operador_logico = p_operador_logico,
        min_cumplidas = CASE WHEN p_operador_logico = 'AL_MENOS' THEN p_min_cumplidas END
    WHERE id_grupo = p_id_grupo;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'El grupo % no existe.', p_id_grupo;
    END IF;
END;
$$;

-- Condición nueva en un grupo de una versión en borrador; se rechaza si tiene problemas
CREATE OR REPLACE PROCEDURE sp_agregar_condicion(
    IN p_id_grupo BIGINT,
    IN p_id_variable BIGINT,
    IN p_id_operador BIGINT,
    IN p_valor_numerico NUMERIC,
    IN p_valor_numerico_2 NUMERIC,
    IN p_valor_codigo VARCHAR(30),
    IN p_id_unidad BIGINT,
    IN p_ventana_horas INTEGER,
    OUT p_id_condicion BIGINT
)
LANGUAGE plpgsql AS $$
DECLARE
    v_problemas TEXT[];
BEGIN
    IF NOT EXISTS (SELECT 1 FROM grupo_condicion WHERE id_grupo = p_id_grupo) THEN
        RAISE EXCEPTION 'El grupo % no existe.', p_id_grupo;
    END IF;
    IF p_ventana_horas IS NOT NULL AND p_ventana_horas <= 0 THEN
        RAISE EXCEPTION 'La ventana debe ser de al menos 1 hora.' USING COLUMN = 'ventana_horas';
    END IF;
    v_problemas := fn_problemas_condicion(p_id_variable, p_id_operador, p_valor_numerico, p_valor_numerico_2,
                                          upper(NULLIF(trim(p_valor_codigo), '')), p_id_unidad);
    IF cardinality(v_problemas) > 0 THEN
        RAISE EXCEPTION '%', array_to_string(v_problemas, ' ');
    END IF;
    INSERT INTO condicion_regla (id_grupo, orden, id_variable, id_operador, valor_numerico, valor_numerico_2,
                                 valor_codigo, id_unidad, ventana_horas)
    VALUES (p_id_grupo, (SELECT COALESCE(max(orden), 0) + 1 FROM condicion_regla WHERE id_grupo = p_id_grupo),
            p_id_variable, p_id_operador, p_valor_numerico, p_valor_numerico_2,
            upper(NULLIF(trim(p_valor_codigo), '')), p_id_unidad, p_ventana_horas)
    RETURNING id_condicion INTO p_id_condicion;
END;
$$;

-- Quita una condición, o un subgrupo vacío, de una versión en borrador
CREATE OR REPLACE PROCEDURE sp_eliminar_condicion(IN p_id_condicion BIGINT)
LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM condicion_regla WHERE id_condicion = p_id_condicion;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La condición % no existe.', p_id_condicion;
    END IF;
END;
$$;

CREATE OR REPLACE PROCEDURE sp_eliminar_grupo(IN p_id_grupo BIGINT)
LANGUAGE plpgsql AS $$
DECLARE
    g grupo_condicion%ROWTYPE;
BEGIN
    SELECT * INTO g FROM grupo_condicion WHERE id_grupo = p_id_grupo;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'El grupo % no existe.', p_id_grupo;
    END IF;
    IF g.id_grupo_padre IS NULL THEN
        RAISE EXCEPTION 'El grupo raíz no se elimina.';
    END IF;
    IF EXISTS (SELECT 1 FROM condicion_regla WHERE id_grupo = p_id_grupo)
       OR EXISTS (SELECT 1 FROM grupo_condicion WHERE id_grupo_padre = p_id_grupo) THEN
        RAISE EXCEPTION 'Quite primero las condiciones y subgrupos del grupo %.', p_id_grupo;
    END IF;
    DELETE FROM grupo_condicion WHERE id_grupo = p_id_grupo;
END;
$$;

-- Activa una versión que pasa la validación; la versión activa anterior de la regla queda retirada
CREATE OR REPLACE PROCEDURE sp_activar_version_regla(IN p_id_version_regla BIGINT)
LANGUAGE plpgsql AS $$
DECLARE
    v         version_regla%ROWTYPE;
    v_errores TEXT;
BEGIN
    SELECT * INTO v FROM version_regla WHERE id_version_regla = p_id_version_regla FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La versión de regla % no existe.', p_id_version_regla;
    END IF;
    IF v.estado = 'activa' THEN
        RAISE EXCEPTION 'La versión % ya está activa.', v.numero_version;
    END IF;
    SELECT string_agg(problema, ' ') INTO v_errores FROM fn_validar_version_regla(p_id_version_regla);
    IF v_errores IS NOT NULL THEN
        RAISE EXCEPTION 'No se puede activar la versión %: %', v.numero_version, v_errores;
    END IF;

    UPDATE version_regla SET estado = 'retirada', vigente_hasta = GREATEST(CURRENT_DATE, vigente_desde)
    WHERE id_regla = v.id_regla AND estado = 'activa';
    UPDATE version_regla SET estado = 'activa', vigente_hasta = NULL WHERE id_version_regla = p_id_version_regla;
END;
$$;

-- Desactiva una versión activa: deja de evaluarse, pero se conserva con sus recomendaciones
CREATE OR REPLACE PROCEDURE sp_desactivar_version_regla(IN p_id_version_regla BIGINT)
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE version_regla SET estado = 'retirada', vigente_hasta = GREATEST(CURRENT_DATE, vigente_desde)
    WHERE id_version_regla = p_id_version_regla AND estado = 'activa';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La versión de regla % no existe o no está activa.', p_id_version_regla;
    END IF;
END;
$$;

-- =====================================================================
-- Estudios de imagen y genómicos. PostgreSQL guarda la referencia verificable (URI del PACS, orden,
-- paciente y el ObjectId del documento); MongoDB guarda los metadatos o las variantes, que escribe
-- Flask en la misma transacción.
-- =====================================================================

-- Completa la orden cuando ya no le quedan pruebas por reportar
CREATE OR REPLACE PROCEDURE sp_actualizar_estado_orden(IN p_id_orden BIGINT)
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE orden_medica o
    SET estado = CASE WHEN NOT EXISTS (SELECT 1 FROM detalle_orden x WHERE x.id_orden = o.id_orden
                                       AND x.estado IN ('pendiente', 'tomada'))
                      THEN 'completada' ELSE 'en_proceso' END
    WHERE o.id_orden = p_id_orden AND o.estado <> 'cancelada';
END;
$$;

-- Referencia de un estudio de imagen ordenado en una consulta abierta
CREATE OR REPLACE PROCEDURE sp_registrar_estudio_imagen(
    IN p_id_detalle BIGINT,
    IN p_uri_pacs VARCHAR(300),
    IN p_conclusion TEXT,
    IN p_fecha_estudio TIMESTAMP,
    IN p_mongo_metadatos_id CHAR(24),
    OUT p_id_estudio BIGINT
)
LANGUAGE plpgsql AS $$
DECLARE
    d RECORD;
BEGIN
    SELECT dt.id_orden, dt.estado, pr.tipo, pr.nombre, e.estado AS estado_enc, e.fecha_inicio
    INTO d
    FROM detalle_orden dt
    JOIN prueba pr ON dt.id_prueba = pr.id_prueba
    JOIN orden_medica o ON dt.id_orden = o.id_orden
    JOIN encuentro e ON o.id_encuentro = e.id_encuentro
    WHERE dt.id_detalle = p_id_detalle
    FOR UPDATE OF dt;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La prueba ordenada % no existe.', p_id_detalle;
    END IF;
    IF d.tipo <> 'imagen' THEN
        RAISE EXCEPTION '«%» no es un estudio de imagen.', d.nombre;
    END IF;
    IF d.estado = 'cancelada' THEN
        RAISE EXCEPTION 'El estudio «%» fue cancelado.', d.nombre;
    END IF;
    IF d.estado = 'reportada' OR EXISTS (SELECT 1 FROM estudio_imagen WHERE id_detalle = p_id_detalle) THEN
        RAISE EXCEPTION 'El estudio «%» ya tiene su referencia registrada.', d.nombre USING ERRCODE = 'unique_violation';
    END IF;
    IF d.estado_enc <> 'abierto' THEN
        RAISE EXCEPTION 'La consulta ya no está abierta.';
    END IF;
    IF p_uri_pacs IS NULL OR p_uri_pacs !~ '^(pacs|dicom|https?)://[^[:space:]]+$' THEN
        RAISE EXCEPTION 'La referencia debe ser una URI del PACS (pacs://, dicom:// o https://).' USING COLUMN = 'uri_pacs';
    END IF;
    p_fecha_estudio := COALESCE(p_fecha_estudio, date_trunc('second', LOCALTIMESTAMP));
    IF p_fecha_estudio < d.fecha_inicio OR p_fecha_estudio > LOCALTIMESTAMP + INTERVAL '5 minutes' THEN
        RAISE EXCEPTION 'La fecha del estudio debe estar entre el inicio de la consulta y ahora.' USING COLUMN = 'fecha_estudio';
    END IF;
    IF p_mongo_metadatos_id IS NULL OR p_mongo_metadatos_id !~ '^[0-9a-f]{24}$' THEN
        RAISE EXCEPTION 'Falta el ObjectId de los metadatos en MongoDB.';
    END IF;

    INSERT INTO estudio_imagen (id_detalle, uri_pacs, conclusion, mongo_metadatos_id, fecha_estudio)
    VALUES (p_id_detalle, trim(p_uri_pacs), NULLIF(trim(p_conclusion), ''), p_mongo_metadatos_id, p_fecha_estudio)
    RETURNING id_estudio INTO p_id_estudio;
    UPDATE detalle_orden SET estado = 'reportada' WHERE id_detalle = p_id_detalle;
    CALL sp_actualizar_estado_orden(d.id_orden);
END;
$$;

-- Estudio genómico (sintético) ordenado en una consulta abierta; las variantes van a MongoDB
CREATE OR REPLACE PROCEDURE sp_registrar_estudio_genomico(
    IN p_id_detalle BIGINT,
    IN p_laboratorio VARCHAR(100),
    IN p_tipo_estudio VARCHAR(16),
    IN p_fecha_estudio DATE,
    IN p_mongo_variantes_id CHAR(24),
    OUT p_id_estudio_genomico BIGINT
)
LANGUAGE plpgsql AS $$
DECLARE
    d RECORD;
BEGIN
    SELECT dt.id_orden, dt.estado, pr.tipo, pr.nombre, e.estado AS estado_enc, e.id_paciente
    INTO d
    FROM detalle_orden dt
    JOIN prueba pr ON dt.id_prueba = pr.id_prueba
    JOIN orden_medica o ON dt.id_orden = o.id_orden
    JOIN encuentro e ON o.id_encuentro = e.id_encuentro
    WHERE dt.id_detalle = p_id_detalle
    FOR UPDATE OF dt;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'La prueba ordenada % no existe.', p_id_detalle;
    END IF;
    IF d.tipo <> 'genomica' THEN
        RAISE EXCEPTION '«%» no es un estudio genómico.', d.nombre;
    END IF;
    IF d.estado = 'cancelada' THEN
        RAISE EXCEPTION 'El estudio «%» fue cancelado.', d.nombre;
    END IF;
    IF d.estado = 'reportada' OR EXISTS (SELECT 1 FROM estudio_genomico WHERE id_detalle = p_id_detalle) THEN
        RAISE EXCEPTION 'El estudio «%» ya fue registrado.', d.nombre USING ERRCODE = 'unique_violation';
    END IF;
    IF d.estado_enc <> 'abierto' THEN
        RAISE EXCEPTION 'La consulta ya no está abierta.';
    END IF;
    IF NULLIF(trim(p_laboratorio), '') IS NULL THEN
        RAISE EXCEPTION 'Indique el laboratorio que procesó el estudio.' USING COLUMN = 'laboratorio';
    END IF;
    IF p_tipo_estudio NOT IN ('panel', 'exoma', 'genoma', 'farmacogenomica') THEN
        RAISE EXCEPTION 'Tipo de estudio genómico no válido: %.', p_tipo_estudio USING COLUMN = 'tipo_estudio';
    END IF;
    IF p_fecha_estudio IS NULL OR p_fecha_estudio > CURRENT_DATE THEN
        RAISE EXCEPTION 'La fecha del estudio no puede ser futura.' USING COLUMN = 'fecha_estudio';
    END IF;
    IF p_mongo_variantes_id IS NULL OR p_mongo_variantes_id !~ '^[0-9a-f]{24}$' THEN
        RAISE EXCEPTION 'Falta el ObjectId de las variantes en MongoDB.';
    END IF;

    INSERT INTO estudio_genomico (id_paciente, id_detalle, laboratorio, tipo_estudio, fecha_estudio, mongo_variantes_id)
    VALUES (d.id_paciente, p_id_detalle, trim(p_laboratorio), p_tipo_estudio, p_fecha_estudio, p_mongo_variantes_id)
    RETURNING id_estudio_genomico INTO p_id_estudio_genomico;
    UPDATE detalle_orden SET estado = 'reportada' WHERE id_detalle = p_id_detalle;
    CALL sp_actualizar_estado_orden(d.id_orden);
END;
$$;

-- Decide si el usuario de la sesión (app.id_usuario) puede ver el expediente del paciente y deja el
-- intento en bitacora_acceso, permitido o no, con la IP de la petición (app.ip).
CREATE OR REPLACE PROCEDURE sp_registrar_acceso(
    IN p_id_paciente BIGINT,
    IN p_id_encuentro BIGINT,
    IN p_recurso VARCHAR(20),
    OUT p_permitido BOOLEAN
)
LANGUAGE plpgsql AS $$
DECLARE
    v_usuario BIGINT := NULLIF(current_setting('app.id_usuario', TRUE), '')::BIGINT;
BEGIN
    IF v_usuario IS NULL THEN
        RAISE EXCEPTION 'No hay usuario en la sesión de la base de datos.';
    END IF;
    p_permitido := fn_puede_ver_paciente(v_usuario, p_id_paciente);
    INSERT INTO bitacora_acceso (id_usuario, id_paciente, id_encuentro, recurso, permitido, ip)
    VALUES (v_usuario, p_id_paciente, p_id_encuentro, p_recurso, p_permitido,
            NULLIF(current_setting('app.ip', TRUE), '')::INET);
END;
$$;
