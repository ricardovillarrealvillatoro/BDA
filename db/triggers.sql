-- =====================================================================
-- Bitácora de auditoría: cada INSERT, UPDATE o DELETE de las tablas clínicas y de usuarios
-- queda en la tabla auditoria con el usuario de la aplicación y la IP de la petición.
-- La app los envía al abrir la conexión (app/db.py) con set_config('app.id_usuario' / 'app.ip').
-- Cargar después de 01_schema.sql; 06_datos_prueba.sql desactiva estos triggers mientras carga.
-- =====================================================================

CREATE OR REPLACE FUNCTION fn_auditoria() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
DECLARE
    v_anterior JSONB;
    v_nuevo    JSONB;
    v_id       TEXT;
BEGIN
    -- El hash de la contraseña nunca se copia a la bitácora; solo se indica que cambió
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        v_anterior := to_jsonb(OLD) - 'password_hash';
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        v_nuevo := to_jsonb(NEW) - 'password_hash';
    END IF;

    IF TG_OP = 'UPDATE' THEN
        -- Un UPDATE que no cambia ningún valor no se registra
        IF to_jsonb(OLD) = to_jsonb(NEW) THEN
            RETURN NULL;
        END IF;
        IF (to_jsonb(OLD) ->> 'password_hash') IS DISTINCT FROM (to_jsonb(NEW) ->> 'password_hash') THEN
            v_nuevo := v_nuevo || '{"password_hash": "(cambiada)"}';
        END IF;
    END IF;

    -- TG_ARGV trae la(s) columna(s) de la llave primaria; las compuestas se guardan como "a-b"
    SELECT string_agg(COALESCE(v_nuevo, v_anterior) ->> col, '-') INTO v_id FROM unnest(TG_ARGV) AS col;

    INSERT INTO auditoria (id_usuario, tabla, id_registro, accion, valores_anteriores, valores_nuevos, ip)
    VALUES (
        NULLIF(current_setting('app.id_usuario', TRUE), '')::BIGINT,
        upper(TG_TABLE_NAME),
        v_id,
        TG_OP,
        v_anterior,
        v_nuevo,
        NULLIF(current_setting('app.ip', TRUE), '')::INET
    );
    RETURN NULL;
END;
$$;

-- Bitácora inmutable: no se permite modificar ni borrar registros de auditoría
CREATE OR REPLACE FUNCTION fn_auditoria_inmutable() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La % es de solo lectura (% no permitido).',
        CASE TG_TABLE_NAME WHEN 'bitacora_acceso' THEN 'bitácora de consultas' ELSE 'bitácora de auditoría' END, TG_OP;
END;
$$;

CREATE OR REPLACE TRIGGER tg_auditoria_inmutable
    BEFORE UPDATE OR DELETE ON auditoria
    FOR EACH ROW EXECUTE FUNCTION fn_auditoria_inmutable();
CREATE OR REPLACE TRIGGER tg_auditoria_sin_truncate
    BEFORE TRUNCATE ON auditoria
    FOR EACH STATEMENT EXECUTE FUNCTION fn_auditoria_inmutable();

-- Mismas tablas que ya aparecen en la bitácora de los datos de prueba
CREATE OR REPLACE TRIGGER tg_auditoria_usuario             AFTER INSERT OR UPDATE OR DELETE ON usuario             FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_usuario');
CREATE OR REPLACE TRIGGER tg_auditoria_usuario_rol         AFTER INSERT OR UPDATE OR DELETE ON usuario_rol         FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_usuario', 'id_rol');
CREATE OR REPLACE TRIGGER tg_auditoria_medico              AFTER INSERT OR UPDATE OR DELETE ON medico              FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_medico');
CREATE OR REPLACE TRIGGER tg_auditoria_medico_especialidad AFTER INSERT OR UPDATE OR DELETE ON medico_especialidad FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_medico', 'id_especialidad');
CREATE OR REPLACE TRIGGER tg_auditoria_paciente            AFTER INSERT OR UPDATE OR DELETE ON paciente            FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_paciente');
CREATE OR REPLACE TRIGGER tg_auditoria_alergia             AFTER INSERT OR UPDATE OR DELETE ON alergia             FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_alergia');
CREATE OR REPLACE TRIGGER tg_auditoria_antecedente         AFTER INSERT OR UPDATE OR DELETE ON antecedente         FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_antecedente');
CREATE OR REPLACE TRIGGER tg_auditoria_encuentro           AFTER INSERT OR UPDATE OR DELETE ON encuentro           FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_encuentro');
CREATE OR REPLACE TRIGGER tg_auditoria_diagnostico         AFTER INSERT OR UPDATE OR DELETE ON diagnostico         FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_diagnostico');
CREATE OR REPLACE TRIGGER tg_auditoria_prescripcion        AFTER INSERT OR UPDATE OR DELETE ON prescripcion        FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_prescripcion');
CREATE OR REPLACE TRIGGER tg_auditoria_orden_medica        AFTER INSERT OR UPDATE OR DELETE ON orden_medica        FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_orden');
CREATE OR REPLACE TRIGGER tg_auditoria_detalle_orden       AFTER INSERT OR UPDATE OR DELETE ON detalle_orden       FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_detalle');
CREATE OR REPLACE TRIGGER tg_auditoria_resultado           AFTER INSERT OR UPDATE OR DELETE ON resultado           FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_resultado');
CREATE OR REPLACE TRIGGER tg_auditoria_recomendacion       AFTER INSERT OR UPDATE OR DELETE ON recomendacion       FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_recomendacion');
CREATE OR REPLACE TRIGGER tg_auditoria_decision_medica     AFTER INSERT OR UPDATE OR DELETE ON decision_medica     FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_decision');
CREATE OR REPLACE TRIGGER tg_auditoria_version_regla       AFTER INSERT OR UPDATE OR DELETE ON version_regla       FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_version_regla');
CREATE OR REPLACE TRIGGER tg_auditoria_estudio_imagen      AFTER INSERT OR UPDATE OR DELETE ON estudio_imagen      FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_estudio');
CREATE OR REPLACE TRIGGER tg_auditoria_estudio_genomico    AFTER INSERT OR UPDATE OR DELETE ON estudio_genomico    FOR EACH ROW EXECUTE FUNCTION fn_auditoria('id_estudio_genomico');

-- =====================================================================
-- Integridad del copiloto (motor de reglas en funciones.sql y procedimientos.sql)
-- =====================================================================

-- Una sola recomendación pendiente (sin decisión) por versión de regla y consulta.
-- El candado evita que dos evaluaciones simultáneas creen la misma recomendación.
CREATE OR REPLACE FUNCTION fn_recomendacion_sin_duplicados() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
DECLARE
    v_pendiente BIGINT;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('recomendacion'), hashtext(NEW.id_encuentro || '-' || NEW.id_version_regla));
    SELECT r.id_recomendacion INTO v_pendiente
    FROM recomendacion r
    LEFT JOIN decision_medica d ON d.id_recomendacion = r.id_recomendacion
    WHERE r.id_encuentro = NEW.id_encuentro AND r.id_version_regla = NEW.id_version_regla
      AND d.id_decision IS NULL
    LIMIT 1;
    IF v_pendiente IS NOT NULL THEN
        RAISE EXCEPTION 'Ya existe la recomendación pendiente % de esta regla en la consulta %.',
            v_pendiente, NEW.id_encuentro USING ERRCODE = 'unique_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER tg_recomendacion_sin_duplicados
    BEFORE INSERT ON recomendacion
    FOR EACH ROW EXECUTE FUNCTION fn_recomendacion_sin_duplicados();

-- Una recomendación conserva lo que se generó: solo puede subir su prioridad y recibir la
-- referencia a su explicación en MongoDB. No se borra.
CREATE OR REPLACE FUNCTION fn_recomendacion_inmutable() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Las recomendaciones no se eliminan; se conservan en el historial.';
    END IF;
    IF (to_jsonb(NEW) - 'prioridad_asignada' - 'mongo_explicacion_id')
       IS DISTINCT FROM (to_jsonb(OLD) - 'prioridad_asignada' - 'mongo_explicacion_id') THEN
        RAISE EXCEPTION 'La recomendación % no se puede modificar: solo cambia su prioridad.', OLD.id_recomendacion;
    END IF;
    IF array_position(ARRAY['baja', 'media', 'alta', 'critica'], NEW.prioridad_asignada::TEXT)
       < array_position(ARRAY['baja', 'media', 'alta', 'critica'], OLD.prioridad_asignada::TEXT) THEN
        RAISE EXCEPTION 'La prioridad de la recomendación % no puede bajar.', OLD.id_recomendacion;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER tg_recomendacion_inmutable
    BEFORE UPDATE OR DELETE ON recomendacion
    FOR EACH ROW EXECUTE FUNCTION fn_recomendacion_inmutable();

-- La evidencia es el registro de qué datos usó el copiloto: no se modifica ni se borra
CREATE OR REPLACE FUNCTION fn_evidencia_inmutable() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'La evidencia de las recomendaciones es de solo lectura (% no permitido).', TG_OP;
END;
$$;

CREATE OR REPLACE TRIGGER tg_evidencia_inmutable
    BEFORE UPDATE OR DELETE ON evidencia
    FOR EACH ROW EXECUTE FUNCTION fn_evidencia_inmutable();

-- La evidencia pertenece a la versión de regla de su recomendación y a datos del mismo paciente
CREATE OR REPLACE FUNCTION fn_evidencia_valida() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
DECLARE
    v_version_rec   BIGINT;
    v_version_cond  BIGINT;
    v_paciente      BIGINT;
    v_paciente_dato BIGINT;
BEGIN
    SELECT r.id_version_regla, e.id_paciente INTO v_version_rec, v_paciente
    FROM recomendacion r JOIN encuentro e ON r.id_encuentro = e.id_encuentro
    WHERE r.id_recomendacion = NEW.id_recomendacion;

    SELECT g.id_version_regla INTO v_version_cond
    FROM condicion_regla c JOIN grupo_condicion g ON c.id_grupo = g.id_grupo
    WHERE c.id_condicion = NEW.id_condicion;

    IF v_version_rec IS DISTINCT FROM v_version_cond THEN
        RAISE EXCEPTION 'La condición % no pertenece a la versión de regla de la recomendación %.',
            NEW.id_condicion, NEW.id_recomendacion;
    END IF;

    v_paciente_dato := COALESCE(
        (SELECT e.id_paciente FROM resultado r JOIN detalle_orden d ON r.id_detalle = d.id_detalle
           JOIN orden_medica o ON d.id_orden = o.id_orden JOIN encuentro e ON o.id_encuentro = e.id_encuentro
         WHERE r.id_resultado = NEW.id_resultado),
        (SELECT e.id_paciente FROM diagnostico d JOIN encuentro e ON d.id_encuentro = e.id_encuentro
         WHERE d.id_diagnostico = NEW.id_diagnostico),
        (SELECT a.id_paciente FROM antecedente a WHERE a.id_antecedente = NEW.id_antecedente),
        (SELECT a.id_paciente FROM alergia a WHERE a.id_alergia = NEW.id_alergia),
        (SELECT e.id_paciente FROM prescripcion p JOIN encuentro e ON p.id_encuentro = e.id_encuentro
         WHERE p.id_prescripcion = NEW.id_prescripcion),
        (SELECT e.id_paciente FROM serie_signos_ref s JOIN encuentro e ON s.id_encuentro = e.id_encuentro
         WHERE s.id_serie = NEW.id_serie),
        (SELECT g.id_paciente FROM estudio_genomico g WHERE g.id_estudio_genomico = NEW.id_estudio_genomico),
        (SELECT e.id_paciente FROM estudio_imagen ei JOIN detalle_orden d ON ei.id_detalle = d.id_detalle
           JOIN orden_medica o ON d.id_orden = o.id_orden JOIN encuentro e ON o.id_encuentro = e.id_encuentro
         WHERE ei.id_estudio = NEW.id_estudio_imagen));

    IF v_paciente_dato IS NOT NULL AND v_paciente_dato <> v_paciente THEN
        RAISE EXCEPTION 'La evidencia apunta a un dato de otro paciente.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER tg_evidencia_valida
    BEFORE INSERT ON evidencia
    FOR EACH ROW EXECUTE FUNCTION fn_evidencia_valida();

-- La decisión del médico es definitiva: no se modifica ni se borra (una recomendación ya atendida
-- no se puede volver a responder; la restricción UNIQUE de decision_medica impide una segunda decisión)
CREATE OR REPLACE FUNCTION fn_decision_inmutable() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Las decisiones médicas son definitivas: no se pueden modificar ni eliminar (% no permitido).', TG_OP;
END;
$$;

CREATE OR REPLACE TRIGGER tg_decision_inmutable
    BEFORE UPDATE OR DELETE ON decision_medica
    FOR EACH ROW EXECUTE FUNCTION fn_decision_inmutable();

-- =====================================================================
-- Editor de reglas: una versión publicada (activa, en revisión o retirada) es inmutable, porque las
-- recomendaciones y su evidencia apuntan a ella. Solo puede cambiar su estado y su fin de vigencia;
-- para cambiar condiciones se crea una versión nueva (sp_nueva_version_regla).
-- =====================================================================
CREATE OR REPLACE FUNCTION fn_version_regla_publicada() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.estado <> 'borrador' THEN
            RAISE EXCEPTION 'La versión % ya fue publicada: no se elimina, se retira.', OLD.numero_version;
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.estado <> 'borrador'
       AND (to_jsonb(NEW) - 'estado' - 'vigente_hasta') <> (to_jsonb(OLD) - 'estado' - 'vigente_hasta') THEN
        RAISE EXCEPTION 'La versión % de la regla ya fue publicada: cree una versión nueva para cambiarla.',
            OLD.numero_version;
    END IF;
    IF OLD.estado <> 'borrador' AND NEW.estado = 'borrador' THEN
        RAISE EXCEPTION 'Una versión publicada no vuelve a borrador.';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER tg_version_regla_publicada
    BEFORE UPDATE OR DELETE ON version_regla
    FOR EACH ROW EXECUTE FUNCTION fn_version_regla_publicada();

-- Grupos y condiciones solo se agregan, cambian o quitan en versiones en borrador
CREATE OR REPLACE FUNCTION fn_contenido_regla_en_borrador() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
DECLARE
    v_estado VARCHAR(12);
    v_numero SMALLINT;
BEGIN
    IF TG_TABLE_NAME = 'grupo_condicion' THEN
        SELECT estado, numero_version INTO v_estado, v_numero FROM version_regla
        WHERE id_version_regla = COALESCE(NEW.id_version_regla, OLD.id_version_regla);
    ELSE
        SELECT v.estado, v.numero_version INTO v_estado, v_numero
        FROM grupo_condicion g JOIN version_regla v ON g.id_version_regla = v.id_version_regla
        WHERE g.id_grupo = COALESCE(NEW.id_grupo, OLD.id_grupo);
    END IF;
    IF v_estado <> 'borrador' THEN
        RAISE EXCEPTION 'La versión % de la regla ya fue publicada (%): sus condiciones no se modifican.',
            v_numero, v_estado;
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$;

CREATE OR REPLACE TRIGGER tg_grupo_en_borrador
    BEFORE INSERT OR UPDATE OR DELETE ON grupo_condicion
    FOR EACH ROW EXECUTE FUNCTION fn_contenido_regla_en_borrador();
CREATE OR REPLACE TRIGGER tg_condicion_en_borrador
    BEFORE INSERT OR UPDATE OR DELETE ON condicion_regla
    FOR EACH ROW EXECUTE FUNCTION fn_contenido_regla_en_borrador();

-- La bitácora de consultas también es de solo lectura
CREATE OR REPLACE TRIGGER tg_bitacora_acceso_inmutable
    BEFORE UPDATE OR DELETE ON bitacora_acceso
    FOR EACH ROW EXECUTE FUNCTION fn_auditoria_inmutable();
CREATE OR REPLACE TRIGGER tg_bitacora_acceso_sin_truncate
    BEFORE TRUNCATE ON bitacora_acceso
    FOR EACH STATEMENT EXECUTE FUNCTION fn_auditoria_inmutable();
