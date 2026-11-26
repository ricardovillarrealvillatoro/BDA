-- =====================================================================
-- MedAssist · Reglas multimodales (genómica e imagen en el motor del copiloto)
-- Se carga al final, después de triggers.sql. Se puede volver a ejecutar: no duplica nada.
--
--   * Catálogo: códigos CIE-10 de hallazgos anormales en diagnóstico por imagen (R90-R93), con los que
--     se codifican los hallazgos de cada estudio (metadatos_imagen.hallazgos en MongoDB).
--   * Variables clínicas de las fuentes que viven en MongoDB:
--       VAR_RIESGO   (variante) variante genómica de riesgo en un gen: «CYP2C9» o «VKORC1:A»
--       IMG_HALLAZGO (imagen)   hallazgo codificado en un estudio de imagen: prefijo CIE-10, «R91»
--   * Reglas de ejemplo que combinan fuentes en una sola recomendación:
--       RC-31  warfarina vigente (medicamento) + variante de riesgo en CYP2C9 o VKORC1 (genómica, MongoDB)
--              + hemoglobina < 12 g/dL en 72 h (laboratorio)
--       RC-81  hallazgo pulmonar en imagen (R91, MongoDB) + SpO2 < 92 % en 2 h (signo vital, MongoDB)
--     Se crean como borrador y se activan con sp_activar_version_regla, que las valida.
-- =====================================================================

INSERT INTO catalogo_cie10 (codigo_cie10, descripcion, capitulo) VALUES
    ('R90.8', 'Otros hallazgos anormales en diagnóstico por imagen del sistema nervioso central', 'XVIII'),
    ('R91', 'Hallazgos anormales en diagnóstico por imagen del pulmón', 'XVIII'),
    ('R93.1', 'Hallazgos anormales en diagnóstico por imagen del corazón y de la circulación coronaria', 'XVIII'),
    ('R93.2', 'Hallazgos anormales en diagnóstico por imagen del hígado y de las vías biliares', 'XVIII'),
    ('R93.4', 'Hallazgos anormales en diagnóstico por imagen de los órganos urinarios', 'XVIII'),
    ('R93.5', 'Hallazgos anormales en diagnóstico por imagen de otras regiones abdominales', 'XVIII')
ON CONFLICT (codigo_cie10) DO NOTHING;

INSERT INTO variable_clinica (codigo, nombre, fuente, tipo_valor)
SELECT x.codigo, x.nombre, x.fuente, 'codigo'
FROM (VALUES ('VAR_RIESGO', 'Variante genómica de riesgo en el gen', 'variante'),
             ('IMG_HALLAZGO', 'Hallazgo en estudio de imagen (CIE-10)', 'imagen')) AS x(codigo, nombre, fuente)
WHERE NOT EXISTS (SELECT 1 FROM variable_clinica v WHERE v.codigo = x.codigo);

DO $$
DECLARE
    v_autor   BIGINT := (SELECT id_usuario FROM usuario WHERE username = 'admin');
    v_regla   BIGINT;
    v_version BIGINT;
    v_raiz    BIGINT;
    v_grupo   BIGINT;
    v_cond    BIGINT;
    op_lt     BIGINT := (SELECT id_operador FROM operador WHERE simbolo = 'lt');
    op_existe BIGINT := (SELECT id_operador FROM operador WHERE simbolo = 'existe');
    var_med   BIGINT := (SELECT id_variable FROM variable_clinica WHERE codigo = 'MED_ATC');
    var_gen   BIGINT := (SELECT id_variable FROM variable_clinica WHERE codigo = 'VAR_RIESGO');
    var_hb    BIGINT := (SELECT id_variable FROM variable_clinica WHERE codigo = 'HEMOGLOBINA');
    var_img   BIGINT := (SELECT id_variable FROM variable_clinica WHERE codigo = 'IMG_HALLAZGO');
    var_spo2  BIGINT := (SELECT id_variable FROM variable_clinica WHERE codigo = 'SPO2');
    -- CALL no admite subconsultas como argumento: los protocolos se leen antes
    v_p030    BIGINT := (SELECT vp.id_version_protocolo FROM version_protocolo vp JOIN protocolo p USING (id_protocolo)
                         WHERE p.codigo = 'P-030' ORDER BY vp.vigente_desde DESC LIMIT 1);
    v_p007    BIGINT := (SELECT vp.id_version_protocolo FROM version_protocolo vp JOIN protocolo p USING (id_protocolo)
                         WHERE p.codigo = 'P-007' ORDER BY vp.vigente_desde DESC LIMIT 1);
BEGIN
    -- RC-31: anticoagulado con variante de sensibilidad a warfarina y hemoglobina baja
    IF NOT EXISTS (SELECT 1 FROM regla_clinica WHERE codigo = 'RC-31') THEN
        CALL sp_crear_regla('RC-31', 'Warfarina con variante de sensibilidad y hemoglobina baja',
             'Combina medicación (PostgreSQL), farmacogenómica (MongoDB) y laboratorio en una sola recomendación.',
             v_p030,
             'revision', NULL, 'alta',
             'Paciente con warfarina, variante de sensibilidad en CYP2C9/VKORC1 y hemoglobina baja: descartar sangrado, '
             || 'revisar INR y valorar ajustar la dosis guiada por el genotipo.',
             v_autor, v_regla, v_version);
        SELECT id_grupo INTO v_raiz FROM grupo_condicion WHERE id_version_regla = v_version AND id_grupo_padre IS NULL;
        CALL sp_agregar_condicion(v_raiz, var_med, op_existe, NULL, NULL, 'B01AA', NULL, NULL, v_cond);
        CALL sp_agregar_grupo(v_raiz, 'OR', NULL, v_grupo);
        CALL sp_agregar_condicion(v_grupo, var_gen, op_existe, NULL, NULL, 'CYP2C9', NULL, NULL, v_cond);
        CALL sp_agregar_condicion(v_grupo, var_gen, op_existe, NULL, NULL, 'VKORC1', NULL, NULL, v_cond);
        CALL sp_agregar_condicion(v_raiz, var_hb, op_lt, 12, NULL, NULL, NULL, 72, v_cond);
        CALL sp_activar_version_regla(v_version);
    END IF;

    -- RC-81: hallazgo pulmonar en imagen con hipoxemia
    IF NOT EXISTS (SELECT 1 FROM regla_clinica WHERE codigo = 'RC-81') THEN
        CALL sp_crear_regla('RC-81', 'Hallazgo pulmonar en imagen con hipoxemia',
             'Combina un hallazgo codificado del estudio de imagen y un signo vital (ambos en MongoDB).',
             v_p007,
             'alerta', NULL, 'alta',
             'Hallazgo pulmonar en el estudio de imagen con saturación baja: valorar neumonía o derrame y oxigenoterapia.',
             v_autor, v_regla, v_version);
        SELECT id_grupo INTO v_raiz FROM grupo_condicion WHERE id_version_regla = v_version AND id_grupo_padre IS NULL;
        CALL sp_agregar_condicion(v_raiz, var_img, op_existe, NULL, NULL, 'R91', NULL, 72, v_cond);
        CALL sp_agregar_condicion(v_raiz, var_spo2, op_lt, 92, NULL, NULL, NULL, 2, v_cond);
        CALL sp_activar_version_regla(v_version);
    END IF;
END $$;
