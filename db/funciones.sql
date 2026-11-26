-- =====================================================================
-- MedAssist · Funciones (se usan dentro de SELECT) y motor de reglas del copiloto
-- Cargar después de views.sql y antes de procedimientos.sql (orden completo en README.md).
--
-- Motor de reglas:
--   sp_evaluar_reglas_encuentro (procedimientos.sql) recorre las versiones de regla activas y,
--   para cada una, evalúa su árbol de grupos con fn_evaluar_grupo, que a su vez evalúa cada
--   condición con fn_evaluar_condicion y deja el resultado en la tabla temporal tmp_evidencia.
--   Los signos vitales viven en MongoDB: Flask los manda como JSONB y el procedimiento los
--   copia a la tabla temporal tmp_signos antes de evaluar.
-- =====================================================================

-- Orden de las prioridades: baja < media < alta < critica
CREATE OR REPLACE FUNCTION fn_rank_prioridad(p_prioridad TEXT)
RETURNS INTEGER LANGUAGE sql IMMUTABLE AS $$
    SELECT array_position(ARRAY['baja', 'media', 'alta', 'critica'], p_prioridad)
$$;

-- Prioridad un nivel arriba (critica se queda en critica)
CREATE OR REPLACE FUNCTION fn_subir_prioridad(p_prioridad TEXT)
RETURNS TEXT LANGUAGE sql IMMUTABLE AS $$
    SELECT (ARRAY['baja', 'media', 'alta', 'critica'])[LEAST(fn_rank_prioridad(p_prioridad) + 1, 4)]
$$;

-- Valor expresado en la unidad base de su magnitud (p. ej. mmol/L y mg/dL de una misma prueba)
CREATE OR REPLACE FUNCTION fn_convertir_a_base(p_valor NUMERIC, p_id_unidad BIGINT)
RETURNS NUMERIC LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN p_id_unidad IS NULL OR p_valor IS NULL THEN p_valor
                ELSE p_valor * (SELECT factor_a_base FROM unidad WHERE id_unidad = p_id_unidad) END
$$;

-- Estado de un valor de laboratorio según el rango de referencia de la prueba, el sexo y la edad.
-- Mismo criterio que vw_resultados_laboratorio: normal | fuera_rango | critico | sin_rango
CREATE OR REPLACE FUNCTION fn_estado_valor(p_id_prueba BIGINT, p_valor NUMERIC, p_sexo CHAR, p_edad INTEGER)
RETURNS TEXT LANGUAGE plpgsql STABLE AS $$
DECLARE
    r rango_referencia%ROWTYPE;
BEGIN
    IF p_valor IS NULL THEN
        RETURN 'sin_rango';
    END IF;
    SELECT * INTO r
    FROM rango_referencia
    WHERE id_prueba = p_id_prueba AND sexo IN (p_sexo, 'X')
      AND p_edad >= edad_min_anios AND p_edad < edad_max_anios
    ORDER BY sexo = 'X'          -- el rango del sexo del paciente gana al general
    LIMIT 1;
    IF NOT FOUND THEN
        RETURN 'sin_rango';
    END IF;
    IF p_valor < r.critico_min OR p_valor > r.critico_max THEN
        RETURN 'critico';
    ELSIF p_valor < r.ref_min OR p_valor > r.ref_max THEN
        RETURN 'fuera_rango';
    END IF;
    RETURN 'normal';
END;
$$;

-- Estado de un resultado ya registrado
CREATE OR REPLACE FUNCTION fn_estado_resultado(p_id_resultado BIGINT)
RETURNS TEXT LANGUAGE sql STABLE AS $$
    SELECT fn_estado_valor(d.id_prueba, r.valor_numerico, p.sexo,
                           EXTRACT(YEAR FROM age(r.fecha_resultado, p.fecha_nacimiento))::INTEGER)
    FROM resultado r
    JOIN detalle_orden d ON r.id_detalle = d.id_detalle
    JOIN orden_medica o ON d.id_orden = o.id_orden
    JOIN encuentro e ON o.id_encuentro = e.id_encuentro
    JOIN paciente p ON e.id_paciente = p.id_paciente
    WHERE r.id_resultado = p_id_resultado
$$;

-- Estado de un signo vital según tipo_signo_vital (mismo criterio que sp_registrar_signo_vital)
CREATE OR REPLACE FUNCTION fn_estado_signo(p_id_tipo_signo BIGINT, p_valor NUMERIC)
RETURNS TEXT LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN p_valor IS NULL THEN 'sin_rango'
        WHEN p_valor < t.critico_min OR p_valor > t.critico_max THEN 'critico'
        WHEN p_valor < t.ref_min OR p_valor > t.ref_max THEN 'fuera_rango'
        ELSE 'normal' END
    FROM tipo_signo_vital t WHERE t.id_tipo_signo = p_id_tipo_signo
$$;

-- Identificador con formato de ObjectId de MongoDB (24 caracteres hexadecimales: 4 bytes de fecha
-- y 8 aleatorios). Lo usa el motor para la evidencia que se guarda también en MongoDB.
CREATE OR REPLACE FUNCTION fn_nuevo_object_id()
RETURNS CHAR(24) LANGUAGE sql VOLATILE AS $$
    SELECT lpad(to_hex(floor(EXTRACT(EPOCH FROM clock_timestamp()))::BIGINT), 8, '0')
           || substr(replace(gen_random_uuid()::TEXT, '-', ''), 1, 16)
$$;

-- ---------------------------------------------------------------------
-- Evalúa una condición atómica sobre el contexto clínico del paciente de la consulta.
-- Devuelve si se cumple, el dato usado (valor, unidad, fecha y registro de origen) y si es crítico.
-- Sin dato, la condición no se cumple (salvo el operador no_existe).
-- Fuentes que viven en MongoDB (las carga sp_evaluar_reglas_encuentro en tablas temporales):
--   signo_vital -> tmp_signos, variante -> tmp_variantes, imagen -> tmp_hallazgos.
-- ---------------------------------------------------------------------
-- Las columnas que devuelve cambiaron (estudios de imagen y genómicos): se borra la versión anterior
DROP FUNCTION IF EXISTS fn_evaluar_condicion(BIGINT, BIGINT);
CREATE OR REPLACE FUNCTION fn_evaluar_condicion(p_id_encuentro BIGINT, p_id_condicion BIGINT)
RETURNS TABLE (cumplida BOOLEAN, valor_observado TEXT, id_unidad BIGINT, fecha_dato TIMESTAMP, critico BOOLEAN,
               id_resultado BIGINT, id_diagnostico BIGINT, id_antecedente BIGINT, id_alergia BIGINT,
               id_prescripcion BIGINT, id_serie BIGINT, id_estudio_genomico BIGINT, id_estudio_imagen BIGINT)
LANGUAGE plpgsql VOLATILE AS $$
#variable_conflict use_column
DECLARE
    c        condicion_regla%ROWTYPE;
    v        variable_clinica%ROWTYPE;
    v_op     TEXT;
    e        encuentro%ROWTYPE;
    pac      paciente%ROWTYPE;
    v_ref    TIMESTAMP;
    v_desde  TIMESTAMP;
    v_unidad BIGINT;
    v_estado TEXT;
    v_valor  NUMERIC;
    v_umb1   NUMERIC;
    v_umb2   NUMERIC;
    reg      RECORD;
BEGIN
    SELECT * INTO c FROM condicion_regla cr WHERE cr.id_condicion = p_id_condicion;
    SELECT * INTO v FROM variable_clinica vc WHERE vc.id_variable = c.id_variable;
    SELECT simbolo INTO v_op FROM operador WHERE id_operador = c.id_operador;
    SELECT * INTO e FROM encuentro en WHERE en.id_encuentro = p_id_encuentro;
    SELECT * INTO pac FROM paciente pa WHERE pa.id_paciente = e.id_paciente;

    -- Momento de referencia: ahora si la consulta sigue abierta; su cierre si ya terminó.
    -- ventana_horas limita qué tan antiguo puede ser el dato.
    v_ref := CASE WHEN e.estado = 'abierto' THEN LOCALTIMESTAMP ELSE e.fecha_fin END;
    v_desde := CASE WHEN c.ventana_horas IS NULL THEN '-infinity'::TIMESTAMP
                    ELSE v_ref - make_interval(hours => c.ventana_horas) END;
    cumplida := FALSE;
    critico := FALSE;

    IF v.fuente IN ('laboratorio', 'signo_vital') THEN
        IF v.fuente = 'laboratorio' THEN
            -- Último resultado de la prueba del paciente (en cualquiera de sus consultas) dentro de la ventana
            SELECT r.id_resultado AS id, r.valor_numerico AS num, r.valor_texto AS txt, r.fecha_resultado AS f
            INTO reg
            FROM resultado r
            JOIN detalle_orden d ON r.id_detalle = d.id_detalle
            JOIN orden_medica o ON d.id_orden = o.id_orden
            JOIN encuentro en ON o.id_encuentro = en.id_encuentro
            WHERE en.id_paciente = e.id_paciente AND d.id_prueba = v.id_prueba
              AND r.fecha_resultado BETWEEN v_desde AND v_ref
            ORDER BY r.fecha_resultado DESC LIMIT 1;
            SELECT pr.id_unidad INTO v_unidad FROM prueba pr WHERE pr.id_prueba = v.id_prueba;
            IF reg.id IS NOT NULL THEN
                id_resultado := reg.id;
                v_estado := fn_estado_valor(v.id_prueba, reg.num, pac.sexo,
                                            EXTRACT(YEAR FROM age(reg.f, pac.fecha_nacimiento))::INTEGER);
            END IF;
        ELSE
            -- Última medición del signo en esta consulta (tmp_signos, cargada desde MongoDB)
            SELECT s.id_serie AS id, s.v AS num, NULL::TEXT AS txt, s.t AS f
            INTO reg
            FROM tmp_signos s
            WHERE s.id_tipo_signo = v.id_tipo_signo
              AND s.t BETWEEN v_desde AND v_ref + INTERVAL '5 minutes'
            ORDER BY s.t DESC LIMIT 1;
            SELECT t.id_unidad INTO v_unidad FROM tipo_signo_vital t WHERE t.id_tipo_signo = v.id_tipo_signo;
            IF reg.id IS NOT NULL THEN
                id_serie := reg.id;
                v_estado := fn_estado_signo(v.id_tipo_signo, reg.num);
            END IF;
        END IF;

        IF reg.id IS NULL THEN
            cumplida := (v_op = 'no_existe');
            RETURN NEXT;
            RETURN;
        END IF;

        fecha_dato := reg.f;
        id_unidad := v_unidad;
        valor_observado := COALESCE(trim_scale(reg.num)::TEXT, reg.txt);
        critico := (v_estado = 'critico');
        -- Valor y umbrales en la unidad base, por si la condición usa otra unidad que el dato
        v_valor := fn_convertir_a_base(reg.num, v_unidad);
        v_umb1 := fn_convertir_a_base(c.valor_numerico, COALESCE(c.id_unidad, v_unidad));
        v_umb2 := fn_convertir_a_base(c.valor_numerico_2, COALESCE(c.id_unidad, v_unidad));
        cumplida := COALESCE(CASE v_op
            WHEN 'lt' THEN v_valor < v_umb1
            WHEN 'le' THEN v_valor <= v_umb1
            WHEN 'gt' THEN v_valor > v_umb1
            WHEN 'ge' THEN v_valor >= v_umb1
            WHEN 'eq' THEN v_valor = v_umb1
            WHEN 'entre' THEN v_valor BETWEEN v_umb1 AND v_umb2
            WHEN 'fuera_rango' THEN v_estado IN ('fuera_rango', 'critico')
            WHEN 'critico' THEN v_estado = 'critico'
            WHEN 'existe' THEN TRUE
            WHEN 'no_existe' THEN FALSE
        END, FALSE);
        RETURN NEXT;
        RETURN;

    ELSIF v.fuente = 'diagnostico' THEN
        -- Diagnóstico no descartado de esta consulta o de una anterior (prefijo CIE-10)
        SELECT d.id_diagnostico AS id, d.codigo_cie10 || ' ' || cc.descripcion AS txt, d.fecha AS f
        INTO reg
        FROM diagnostico d
        JOIN encuentro en ON d.id_encuentro = en.id_encuentro
        JOIN catalogo_cie10 cc ON d.codigo_cie10 = cc.codigo_cie10
        WHERE en.id_paciente = e.id_paciente AND en.fecha_inicio <= e.fecha_inicio
          AND d.estado <> 'descartado' AND d.codigo_cie10 LIKE c.valor_codigo || '%'
        ORDER BY d.fecha DESC LIMIT 1;
        id_diagnostico := reg.id;

    ELSIF v.fuente = 'antecedente' THEN
        SELECT a.id_antecedente AS id, a.codigo_cie10 || ' ' || COALESCE(cc.descripcion, a.descripcion) AS txt,
               a.fecha_inicio::TIMESTAMP AS f
        INTO reg
        FROM antecedente a
        LEFT JOIN catalogo_cie10 cc ON a.codigo_cie10 = cc.codigo_cie10
        WHERE a.id_paciente = e.id_paciente AND a.estado = 'activo' AND a.codigo_cie10 LIKE c.valor_codigo || '%'
        ORDER BY a.fecha_inicio DESC NULLS LAST LIMIT 1;
        id_antecedente := reg.id;

    ELSIF v.fuente = 'medicamento' THEN
        -- Prescripción vigente con un principio activo del grupo ATC indicado
        SELECT pr.id_prescripcion AS id,
               m.nombre_comercial || ' ' || trim_scale(pr.dosis)::TEXT || ' ' || u.codigo_ucum
                   || ' c/' || pr.frecuencia_horas || ' h' AS txt,
               pr.fecha_inicio::TIMESTAMP AS f
        INTO reg
        FROM prescripcion pr
        JOIN encuentro en ON pr.id_encuentro = en.id_encuentro
        JOIN medicamento m ON pr.id_medicamento = m.id_medicamento
        JOIN unidad u ON pr.id_unidad_dosis = u.id_unidad
        WHERE en.id_paciente = e.id_paciente
          AND pr.fecha_inicio <= v_ref::DATE AND (pr.fecha_fin IS NULL OR pr.fecha_fin >= v_ref::DATE)
          AND EXISTS (SELECT 1 FROM medicamento_componente mc
                      JOIN principio_activo pa ON mc.id_principio_activo = pa.id_principio_activo
                      WHERE mc.id_medicamento = pr.id_medicamento AND pa.codigo_atc LIKE c.valor_codigo || '%')
        ORDER BY pr.fecha_inicio DESC LIMIT 1;
        id_prescripcion := reg.id;

    ELSIF v.fuente = 'alergia' THEN
        SELECT al.id_alergia AS id, COALESCE(pa.nombre, al.sustancia_otra) AS txt, al.fecha_registro::TIMESTAMP AS f
        INTO reg
        FROM alergia al
        LEFT JOIN principio_activo pa ON al.id_principio_activo = pa.id_principio_activo
        WHERE al.id_paciente = e.id_paciente
          AND (pa.codigo_atc LIKE c.valor_codigo || '%' OR al.sustancia_otra ILIKE c.valor_codigo)
        LIMIT 1;
        id_alergia := reg.id;

    ELSIF v.fuente = 'variante' THEN
        -- Marcador genómico de riesgo del paciente (tmp_variantes, desde MongoDB). El código es el gen
        -- («CYP2C9») o el gen y un detalle de la variante o el genotipo («VKORC1:A», «CYP2C9:*3»).
        SELECT t.id_estudio_genomico AS id,
               t.gen || ' ' || t.marcador || COALESCE(' ' || NULLIF(t.genotipo, t.marcador), '')
                   || COALESCE(' · ' || t.descripcion, '') AS txt,
               t.fecha AS f
        INTO reg
        FROM tmp_variantes t
        WHERE t.relevancia = 'riesgo'
          AND t.gen = upper(split_part(c.valor_codigo, ':', 1))
          AND (position(':' IN c.valor_codigo) = 0
               OR (t.marcador || ' ' || COALESCE(t.genotipo, '')) ILIKE '%' || split_part(c.valor_codigo, ':', 2) || '%')
          AND t.fecha BETWEEN v_desde AND v_ref
        ORDER BY t.fecha DESC LIMIT 1;
        id_estudio_genomico := reg.id;

    ELSIF v.fuente = 'imagen' THEN
        -- Hallazgo codificado (CIE-10, prefijo) en un estudio de imagen del paciente (tmp_hallazgos, desde MongoDB)
        SELECT t.id_estudio AS id, t.codigo || ' ' || COALESCE(t.descripcion, '') || COALESCE(' (' || t.prueba || ')', '') AS txt,
               t.fecha AS f
        INTO reg
        FROM tmp_hallazgos t
        WHERE t.codigo LIKE c.valor_codigo || '%' AND t.fecha BETWEEN v_desde AND v_ref + INTERVAL '5 minutes'
        ORDER BY t.fecha DESC LIMIT 1;
        id_estudio_imagen := reg.id;

    ELSE
        cumplida := (v_op = 'no_existe');
        RETURN NEXT;
        RETURN;
    END IF;

    -- Fuentes de código (diagnóstico, antecedente, medicamento, alergia, variante, imagen): existe / no existe
    IF reg.id IS NOT NULL THEN
        valor_observado := left(reg.txt, 100);
        fecha_dato := reg.f;
    END IF;
    cumplida := CASE WHEN v_op = 'no_existe' THEN reg.id IS NULL ELSE reg.id IS NOT NULL END;
    RETURN NEXT;
END;
$$;

-- ---------------------------------------------------------------------
-- Evalúa un grupo de condiciones (recursivo para los subgrupos) y deja cada condición
-- evaluada en tmp_evidencia. AND: todas; OR: al menos una; AL_MENOS: min_cumplidas.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_evaluar_grupo(p_id_encuentro BIGINT, p_id_grupo BIGINT)
RETURNS BOOLEAN LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    g       grupo_condicion%ROWTYPE;
    cond    RECORD;
    hijo    RECORD;
    ev      RECORD;
    v_total INTEGER := 0;
    v_ok    INTEGER := 0;
BEGIN
    SELECT * INTO g FROM grupo_condicion WHERE id_grupo = p_id_grupo;

    FOR cond IN SELECT id_condicion FROM condicion_regla WHERE id_grupo = p_id_grupo ORDER BY orden LOOP
        SELECT * INTO ev FROM fn_evaluar_condicion(p_id_encuentro, cond.id_condicion);
        INSERT INTO tmp_evidencia (id_condicion, cumplida, valor_observado, id_unidad, fecha_dato, critico,
                                   id_resultado, id_diagnostico, id_antecedente, id_alergia, id_prescripcion, id_serie,
                                   id_estudio_genomico, id_estudio_imagen)
        VALUES (cond.id_condicion, ev.cumplida, ev.valor_observado, ev.id_unidad, ev.fecha_dato, ev.critico,
                ev.id_resultado, ev.id_diagnostico, ev.id_antecedente, ev.id_alergia, ev.id_prescripcion, ev.id_serie,
                ev.id_estudio_genomico, ev.id_estudio_imagen);
        v_total := v_total + 1;
        IF ev.cumplida THEN
            v_ok := v_ok + 1;
        END IF;
    END LOOP;

    FOR hijo IN SELECT id_grupo FROM grupo_condicion WHERE id_grupo_padre = p_id_grupo ORDER BY orden LOOP
        v_total := v_total + 1;
        IF fn_evaluar_grupo(p_id_encuentro, hijo.id_grupo) THEN
            v_ok := v_ok + 1;
        END IF;
    END LOOP;

    IF v_total = 0 THEN
        RETURN FALSE;
    END IF;
    RETURN CASE g.operador_logico
        WHEN 'AND' THEN v_ok = v_total
        WHEN 'OR' THEN v_ok >= 1
        WHEN 'AL_MENOS' THEN v_ok >= g.min_cumplidas
    END;
END;
$$;

-- =====================================================================
-- Editor de reglas: validación de condiciones y de versiones completas
-- =====================================================================

-- Problemas de una condición (lista vacía si es válida). La usan sp_agregar_condicion, para avisar
-- en cuanto se captura, y fn_validar_version_regla, antes de activar una versión.
CREATE OR REPLACE FUNCTION fn_problemas_condicion(p_id_variable BIGINT, p_id_operador BIGINT, p_valor NUMERIC,
                                                  p_valor_2 NUMERIC, p_codigo TEXT, p_id_unidad BIGINT)
RETURNS TEXT[] LANGUAGE plpgsql STABLE AS $$
DECLARE
    v         variable_clinica%ROWTYPE;
    v_op      operador%ROWTYPE;
    v_mag_var TEXT;
    v_mag_c   TEXT;
    p         TEXT[] := '{}';
BEGIN
    SELECT * INTO v FROM variable_clinica WHERE id_variable = p_id_variable;
    IF NOT FOUND THEN
        RETURN ARRAY['La variable clínica no existe.'];
    END IF;
    SELECT * INTO v_op FROM operador WHERE id_operador = p_id_operador;
    IF NOT FOUND THEN
        RETURN ARRAY['El operador no existe.'];
    END IF;

    IF v_op.simbolo IN ('lt', 'le', 'gt', 'ge', 'eq', 'entre') THEN
        IF v.tipo_valor <> 'numerico' THEN
            p := p || format('«%s» es de tipo %s: no se compara con «%s»; use existe o no existe.', v.nombre,
                             CASE v.tipo_valor WHEN 'codigo' THEN 'código' ELSE v.tipo_valor END, v_op.nombre);
        ELSIF p_valor IS NULL THEN
            p := p || format('Falta el valor con el que se compara «%s».', v.nombre);
        ELSIF v_op.simbolo = 'entre' AND (p_valor_2 IS NULL OR p_valor_2 <= p_valor) THEN
            p := p || format('«entre» necesita un valor mínimo y uno máximo mayor que el mínimo (%s).', v.nombre);
        END IF;
    END IF;
    IF v_op.simbolo IN ('fuera_rango', 'critico') AND v.fuente NOT IN ('laboratorio', 'signo_vital') THEN
        p := p || format('«%s» solo aplica a laboratorio o signos vitales, no a «%s».', v_op.nombre, v.nombre);
    END IF;
    IF v.tipo_valor = 'codigo' AND NULLIF(trim(p_codigo), '') IS NULL THEN
        p := p || format('Falta el código (CIE-10 o ATC) que se busca en «%s».', v.nombre);
    END IF;
    -- El código debe coincidir con algo del catálogo, o la condición nunca podría cumplirse
    IF v.tipo_valor = 'codigo' AND NULLIF(trim(p_codigo), '') IS NOT NULL THEN
        IF v.fuente IN ('diagnostico', 'antecedente')
           AND NOT EXISTS (SELECT 1 FROM catalogo_cie10 WHERE codigo_cie10 LIKE trim(p_codigo) || '%') THEN
            p := p || format('El código CIE-10 «%s» no coincide con ningún diagnóstico del catálogo.', p_codigo);
        ELSIF v.fuente = 'imagen'
           AND NOT EXISTS (SELECT 1 FROM catalogo_cie10 WHERE codigo_cie10 LIKE trim(p_codigo) || '%') THEN
            p := p || format('El código de hallazgo «%s» no coincide con ningún código CIE-10 del catálogo.', p_codigo);
        ELSIF v.fuente = 'variante' AND upper(trim(p_codigo)) !~ '^[A-Z0-9-]+(:.+)?$' THEN
            p := p || format('El código «%s» debe ser un gen (CYP2C9) o gen:detalle (VKORC1:A).', p_codigo);
        ELSIF v.fuente IN ('medicamento', 'alergia')
           AND NOT EXISTS (SELECT 1 FROM principio_activo WHERE codigo_atc LIKE trim(p_codigo) || '%') THEN
            p := p || format('El código ATC «%s» no coincide con ningún principio activo del catálogo.', p_codigo);
        END IF;
    END IF;
    -- La unidad de la condición debe medir lo mismo que el dato (se convierte con factor_a_base)
    IF p_id_unidad IS NOT NULL THEN
        SELECT u.magnitud INTO v_mag_var FROM unidad u
        WHERE u.id_unidad = COALESCE((SELECT id_unidad FROM prueba WHERE id_prueba = v.id_prueba),
                                     (SELECT id_unidad FROM tipo_signo_vital WHERE id_tipo_signo = v.id_tipo_signo));
        SELECT magnitud INTO v_mag_c FROM unidad WHERE id_unidad = p_id_unidad;
        IF v_mag_var IS NULL OR v_mag_c IS DISTINCT FROM v_mag_var THEN
            p := p || format('La unidad elegida (%s) no corresponde a «%s».', COALESCE(v_mag_c, '?'), v.nombre);
        END IF;
    END IF;
    RETURN p;
END;
$$;

-- Problemas de una versión de regla completa; si no devuelve filas, la versión se puede activar.
CREATE OR REPLACE FUNCTION fn_validar_version_regla(p_id_version_regla BIGINT)
RETURNS TABLE (problema TEXT) LANGUAGE sql STABLE AS $$
    -- Un solo grupo raíz
    SELECT format('La versión debe tener exactamente un grupo raíz (tiene %s).', count(*))
    FROM grupo_condicion WHERE id_version_regla = p_id_version_regla AND id_grupo_padre IS NULL
    HAVING count(*) <> 1
    UNION ALL
    -- Grupos sin contenido y AL_MENOS imposibles de cumplir
    SELECT CASE WHEN n = 0 THEN format('El grupo %s (%s) no tiene condiciones ni subgrupos.', id_grupo, operador_logico)
                ELSE format('El grupo %s pide al menos %s, pero solo tiene %s elemento(s).', id_grupo, min_cumplidas, n) END
    FROM (SELECT g.id_grupo, g.operador_logico, g.min_cumplidas,
                 (SELECT count(*) FROM condicion_regla c WHERE c.id_grupo = g.id_grupo)
                 + (SELECT count(*) FROM grupo_condicion h WHERE h.id_grupo_padre = g.id_grupo) AS n
          FROM grupo_condicion g WHERE g.id_version_regla = p_id_version_regla) x
    WHERE n = 0 OR (operador_logico = 'AL_MENOS' AND min_cumplidas > n)
    UNION ALL
    -- Cada condición
    SELECT format('Condición %s: %s', c.id_condicion, unnest(fn_problemas_condicion(
               c.id_variable, c.id_operador, c.valor_numerico, c.valor_numerico_2, c.valor_codigo, c.id_unidad)))
    FROM condicion_regla c JOIN grupo_condicion g ON c.id_grupo = g.id_grupo
    WHERE g.id_version_regla = p_id_version_regla
    UNION ALL
    -- Encabezado
    SELECT 'El texto de la recomendación está vacío.'
    FROM version_regla WHERE id_version_regla = p_id_version_regla AND length(trim(plantilla_texto)) = 0
$$;

-- =====================================================================
-- Indicadores de concordancia entre el copiloto y el médico, calculados de los registros
-- (vw_concordancia). Una sola consulta con GROUPING SETS devuelve el total y los cortes por médico,
-- regla, periodo (día, semana o mes de la recomendación) y prioridad, con los filtros aplicados.
-- concordancia = (aceptadas + ½ modificadas) / decididas, en porcentaje.
-- =====================================================================
CREATE OR REPLACE FUNCTION fn_indicadores_concordancia(
    p_desde DATE, p_hasta DATE, p_id_medico BIGINT DEFAULT NULL, p_id_regla BIGINT DEFAULT NULL,
    p_periodo TEXT DEFAULT 'month')
RETURNS TABLE (dimension TEXT, clave TEXT, etiqueta TEXT, recomendaciones BIGINT, decididas BIGINT,
               aceptadas BIGINT, modificadas BIGINT, rechazadas BIGINT, pendientes BIGINT,
               pct_aceptadas NUMERIC, pct_modificadas NUMERIC, pct_rechazadas NUMERIC, concordancia NUMERIC)
LANGUAGE sql STABLE AS $$
    WITH base AS (
        SELECT c.*, date_trunc(CASE WHEN p_periodo IN ('day', 'week', 'month') THEN p_periodo ELSE 'month' END,
                               c.fecha_recomendacion)::DATE AS periodo
        FROM vw_concordancia c
        WHERE c.fecha_recomendacion >= p_desde AND c.fecha_recomendacion < p_hasta + 1
          AND (p_id_medico IS NULL OR c.id_medico = p_id_medico)
          AND (p_id_regla IS NULL OR c.id_regla = p_id_regla)
    )
    SELECT CASE WHEN GROUPING(id_medico) = 0 THEN 'medico'
                WHEN GROUPING(id_regla) = 0 THEN 'regla'
                WHEN GROUPING(periodo) = 0 THEN 'periodo'
                WHEN GROUPING(prioridad_asignada) = 0 THEN 'prioridad'
                ELSE 'total' END,
           COALESCE(id_medico::TEXT, id_regla::TEXT, periodo::TEXT, prioridad_asignada::TEXT, 'total'),
           COALESCE(medico, regla || ' · ' || regla_nombre, periodo::TEXT, prioridad_asignada::TEXT, 'Total'),
           count(*),
           count(decision),
           count(*) FILTER (WHERE decision = 'aceptada'),
           count(*) FILTER (WHERE decision = 'modificada'),
           count(*) FILTER (WHERE decision = 'rechazada'),
           count(*) FILTER (WHERE decision IS NULL),
           round(100.0 * count(*) FILTER (WHERE decision = 'aceptada') / NULLIF(count(decision), 0), 1),
           round(100.0 * count(*) FILTER (WHERE decision = 'modificada') / NULLIF(count(decision), 0), 1),
           round(100.0 * count(*) FILTER (WHERE decision = 'rechazada') / NULLIF(count(decision), 0), 1),
           round(100.0 * (count(*) FILTER (WHERE decision = 'aceptada')
                          + 0.5 * count(*) FILTER (WHERE decision = 'modificada')) / NULLIF(count(decision), 0), 1)
    FROM base
    GROUP BY GROUPING SETS ((id_medico, medico), (id_regla, regla, regla_nombre), (periodo), (prioridad_asignada), ())
$$;

-- =====================================================================
-- Autorización por paciente: el administrador clínico y el auditor ven todos los expedientes;
-- un médico, solo los de los pacientes a los que atiende o atendió como médico tratante.
-- =====================================================================
CREATE OR REPLACE FUNCTION fn_puede_ver_paciente(p_id_usuario BIGINT, p_id_paciente BIGINT)
RETURNS BOOLEAN LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM usuario_rol ur JOIN rol r ON ur.id_rol = r.id_rol
                   JOIN usuario u ON ur.id_usuario = u.id_usuario
                   WHERE ur.id_usuario = p_id_usuario AND u.activo AND r.nombre IN ('admin_clinico', 'auditor'))
        OR EXISTS (SELECT 1 FROM encuentro e JOIN usuario u ON e.id_medico = u.id_usuario
                   WHERE e.id_paciente = p_id_paciente AND e.id_medico = p_id_usuario AND u.activo)
$$;
