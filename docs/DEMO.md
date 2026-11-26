# Demostración del copiloto (7 pasos)

Guion de la demostración: la **aplicación** ejecuta el motor de reglas con un dato
clínico nuevo, guarda la recomendación con su evidencia y su explicación, el médico decide, y todo se verifica
en PostgreSQL, MongoDB, los indicadores y la auditoría.

> Todos los datos son ficticios. La recomendación es **simulada** (reglas configurables, sin modelo de IA) y la
> decisión clínica final la toma siempre el médico: la app no aplica ninguna sugerencia por su cuenta.

**Preparación.** Deje la base limpia (reinstala PostgreSQL y MongoDB con los datos de prueba; **borra** lo que
haya), levante la app y abra una terminal con `psql`. Repita `preparar_demo.sh` después de cada ensayo: la
demostración deja recomendaciones, decisiones y registros de auditoría que no se pueden borrar.

```bash
db/preparar_demo.sh                  # pide confirmación; --si para no preguntar
python main.py                       # http://127.0.0.1:5000
psql -h localhost -U medassist_app -d medassist
```

| Dato | Valor |
|---|---|
| Usuario | `helen.rostova` · contraseña `MedAssist2026!` (médico) |
| Consulta | **#85**, abierta, de su paciente #1 |
| Regla | **RC-03 v1 «Hipoxemia con hipertensión»**: SpO₂ < 90 % **y** PAS > 140 mmHg en las últimas 2 h · prioridad base *alta* |

Antes de empezar, anote los indicadores actuales de la doctora (paso 7):

```sql
SELECT recomendaciones, decididas, aceptadas, modificadas, rechazadas, pendientes, concordancia
FROM fn_indicadores_concordancia('2000-01-01', current_date, 4)   -- 4 = helen.rostova
WHERE dimension = 'total';
```

---

## 1. Iniciar sesión como médico y abrir una consulta abierta

1. Entrar a <http://127.0.0.1:5000> como `helen.rostova`.
2. En **Panel principal** elegir la consulta #85, o ir a **Consultas → #85**.

La consulta muestra el contexto clínico integrado (antecedentes, medicación, laboratorio, diagnósticos) y la
sección **Signos vitales** con sus gráficas (mediciones en MongoDB).

```sql
-- La consulta está abierta y es de la médica que inició sesión
SELECT e.id_encuentro, e.estado, u.username AS medico_tratante, p.nombre || ' ' || p.apellido_paterno AS paciente
FROM encuentro e JOIN usuario u ON e.id_medico = u.id_usuario JOIN paciente p ON e.id_paciente = p.id_paciente
WHERE e.id_encuentro = 85;
```

## 2. Registrar un signo vital nuevo

En **Signos vitales → Registrar signo vital**:

1. *Saturación de oxígeno* = **86**, dispositivo «Oxímetro de pulso» → mensaje «86 % registrado (CRÍTICO)».
   Con solo este dato la regla todavía no se cumple: falta la presión alta.
2. *Presión arterial sistólica* = **150** → mensaje «150 mmHg registrado (fuera de rango)».

Cada captura pasa por `sp_registrar_signo_vital`, que valida el valor (rechaza, p. ej., SpO₂ = 150) y la fecha,
guarda la referencia en `serie_signos_ref` y deja el valor en la bitácora. La medición se escribe en MongoDB
(`series_signos`) dentro de la misma transacción.

```sql
-- Referencia de las series en PostgreSQL (dispositivo principal de la serie; el de cada medición está en MongoDB)
-- y lo que quedó en la bitácora (usuario, IP y valor)
SELECT s.id_serie, t.codigo, s.mongo_serie_id, s.fecha_fin, s.dispositivo
FROM serie_signos_ref s JOIN tipo_signo_vital t USING (id_tipo_signo)
WHERE s.id_encuentro = 85 AND t.codigo IN ('SPO2', 'PAS');

SELECT a.id_auditoria, u.username, a.ip, a.valores_nuevos ->> 'codigo' AS signo,
       a.valores_nuevos ->> 'valor' AS valor, a.valores_nuevos ->> 'estado' AS estado, a.fecha_hora
FROM auditoria a JOIN usuario u USING (id_usuario)
WHERE a.tabla = 'SIGNO_VITAL' ORDER BY a.id_auditoria DESC LIMIT 2;
```

```js
// mongosh medassist — la medición dentro de la serie, con su dispositivo y usuario
db.series_signos.findOne({ id_encuentro: 85, codigo: "SPO2" }, { mediciones: { $slice: -1 }, id_serie: 1 })
```

## 3. Ejecutar la regla clínica configurada

Al guardar la PAS la app **ejecuta el motor automáticamente** (`app/motor.py` → `sp_evaluar_reglas_encuentro`):
lee de MongoDB las mediciones de la consulta, evalúa en PostgreSQL todas las versiones de regla activas
(`fn_evaluar_grupo` / `fn_evaluar_condicion`, con AND, OR y AL_MENOS) e inserta la recomendación y su evidencia.
También se puede ejecutar a mano con el botón **Evaluar reglas** de la consulta; si no hay datos nuevos no
duplica la recomendación pendiente.

```sql
-- La versión activa de la regla y sus condiciones
SELECT rc.codigo, vr.numero_version, vr.estado, vr.prioridad_base, g.operador_logico, vc.codigo AS variable,
       o.simbolo, c.valor_numerico, c.ventana_horas
FROM regla_clinica rc JOIN version_regla vr USING (id_regla) JOIN grupo_condicion g USING (id_version_regla)
JOIN condicion_regla c USING (id_grupo) JOIN variable_clinica vc USING (id_variable) JOIN operador o USING (id_operador)
WHERE rc.codigo = 'RC-03' AND vr.estado = 'activa';
```

## 4. Ver la recomendación: regla, versión, prioridad, explicación y datos usados

La app abre **Resultado de la evaluación** con la recomendación nueva:

| En pantalla | Qué muestra |
|---|---|
| Entrada | «Presión arterial sistólica 150 mmHg (fuera de rango) registrado el … con …» |
| Regla aplicada | RC-03 · versión 1 (activa) · protocolo P-007 |
| Prioridad | base **alta** → asignada **crítica**: «elevada … porque Saturación de oxígeno está en rango crítico» (86 < 88) |
| Datos evaluados | una fila de `evidencia` por condición, con valor, estado del dato y registro de origen (`serie_signos_ref #…`) |
| Explicación | razonamiento paso a paso, guardado en MongoDB (`explicaciones`) |
| Registros generados | ids de `recomendacion`, `evidencia`, documentos de MongoDB y la entrada de auditoría |

La misma vista está en **Consulta → tarjeta de la recomendación → «Ver entrada, explicación y registros generados»**.

## 5. Aceptar, rechazar o modificar con justificación

En la misma pantalla elegir **Aceptar**, **Modificar** (pide además la acción final) o **Rechazar**, escribir la
justificación (mínimo 10 caracteres) y **Registrar decisión**. Por ejemplo: *Aceptar* — «Se inicia oxígeno
suplementario y se revalora en 30 minutos».

La decisión es única y definitiva: un segundo envío (doble clic, otra pestaña) muestra «ya fue respondida … por
Helen Rostova el …» y no registra nada; en la base lo impiden `sp_registrar_decision_medica`, la restricción
UNIQUE y el trigger `tg_decision_inmutable`. Solo el médico tratante decide.

## 6. Verificar en PostgreSQL: recomendacion, evidencia y decision_medica

```sql
-- Guarda en :rec el id de la recomendación RC-03 más reciente de la consulta 85
SELECT max(r.id_recomendacion) AS rec FROM recomendacion r JOIN version_regla vr USING (id_version_regla)
JOIN regla_clinica rc USING (id_regla) WHERE r.id_encuentro = 85 AND rc.codigo = 'RC-03' \gset

-- recomendacion: regla, versión, prioridad, fecha, explicación (MongoDB) y estado
SELECT r.id_recomendacion, rc.codigo, vr.numero_version, vr.prioridad_base, r.prioridad_asignada,
       r.texto_generado, r.fecha_hora, r.mongo_explicacion_id, c.estado
FROM recomendacion r JOIN version_regla vr USING (id_version_regla) JOIN regla_clinica rc USING (id_regla)
JOIN vw_concordancia c USING (id_recomendacion)
WHERE r.id_recomendacion = :rec;

-- evidencia: los datos evaluados (todas las condiciones), con la serie y el documento de MongoDB
SELECT ev.id_evidencia, vc.codigo AS variable, o.simbolo, cr.valor_numerico AS umbral, ev.valor_observado,
       ev.cumplida, ev.fecha_dato, ev.id_serie, ev.mongo_doc_id,
       CASE WHEN ev.id_serie IS NOT NULL THEN fn_estado_signo(vc.id_tipo_signo, ev.valor_observado::NUMERIC) END AS estado_dato
FROM evidencia ev JOIN condicion_regla cr USING (id_condicion) JOIN variable_clinica vc USING (id_variable)
JOIN operador o USING (id_operador)
WHERE ev.id_recomendacion = :rec;

-- decision_medica: quién decidió, qué y por qué
SELECT d.id_decision, u.username, d.tipo, d.justificacion, d.accion_final, d.fecha_hora
FROM decision_medica d JOIN usuario u ON d.id_medico = u.id_usuario
WHERE d.id_recomendacion = :rec;

-- Una segunda decisión es imposible aunque se salte la app
CALL sp_registrar_decision_medica(:rec, 4, 'rechazada', 'Intento de responder de nuevo', NULL);
-- ERROR:  La recomendación … ya fue respondida (aceptada) por Helen Rostova el …
```

```js
// mongosh medassist — explicación y evidencia de la recomendación (sustituya el id)
db.explicaciones.findOne({ id_recomendacion: <rec> }, { razonamiento: 1, prioridad: 1, disparador: 1, aviso: 1 })
db.evidencias.find({ id_recomendacion: <rec> }, { variable: 1, valor_usado: 1, ventana: 1, datos: 1 })
```

## 7. Indicador de concordancia y auditoría

**Concordancia.** Entrar como `admin` o `auditor` → **Rendimiento**, filtrar *Médico = Helen Rostova*: la
recomendación nueva suma en *Recomendaciones* y en la decisión elegida, y la concordancia cambia. Los números
salen de los registros (`fn_indicadores_concordancia` sobre `vw_concordancia`), no de valores fijos:

```sql
SELECT recomendaciones, decididas, aceptadas, modificadas, rechazadas, pendientes, concordancia
FROM fn_indicadores_concordancia('2000-01-01', current_date, 4)
WHERE dimension = 'total';                       -- compárelo con lo anotado al inicio

-- Cortes por regla y por mes con los mismos filtros
SELECT dimension, etiqueta, decididas, pct_aceptadas, pct_modificadas, pct_rechazadas, concordancia
FROM fn_indicadores_concordancia('2000-01-01', current_date, 4)
WHERE dimension IN ('regla', 'periodo') ORDER BY dimension, clave;
```

**Auditoría.** **Auditoría** muestra cada alta y cambio con usuario e IP; **Auditoría → Accesos a expedientes**
muestra quién abrió qué expediente o consulta (incluidos los intentos denegados):

```sql
-- Lo que dejó la demostración en la bitácora: signos, recomendación (alta y su explicación) y decisión
SELECT a.id_auditoria, a.fecha_hora, COALESCE(u.username, '(sin sesión)') AS usuario, a.ip, a.tabla, a.accion, a.id_registro
FROM auditoria a LEFT JOIN usuario u USING (id_usuario)
WHERE (a.tabla = 'RECOMENDACION' AND a.id_registro = :'rec')
   OR (a.tabla = 'DECISION_MEDICA' AND a.id_registro = (SELECT id_decision::TEXT FROM decision_medica WHERE id_recomendacion = :rec))
   OR (a.tabla = 'SIGNO_VITAL' AND a.fecha_hora >= (SELECT fecha_hora FROM recomendacion WHERE id_recomendacion = :rec) - INTERVAL '1 hour')
ORDER BY a.id_auditoria;

-- Bitácora de consultas: quién abrió la consulta 85
SELECT b.fecha_hora, u.username, b.ip, b.recurso, b.permitido
FROM bitacora_acceso b JOIN usuario u USING (id_usuario)
WHERE b.id_encuentro = 85 ORDER BY b.id_acceso DESC LIMIT 5;

-- Ambas bitácoras son de solo lectura
UPDATE auditoria SET id_usuario = NULL WHERE id_auditoria = (SELECT max(id_auditoria) FROM auditoria);
-- ERROR:  La bitácora de auditoría es de solo lectura (UPDATE no permitido).
```

Para mostrar cambios de **varios usuarios con IP distinta** (alta, modificación, borrado y baja) y que UPDATE,
DELETE y TRUNCATE sobre las bitácoras fallan:

```bash
python -m db.demo_auditoria            # se revierte al final; --guardar para dejar los registros
```

---

## Recomendación multimodal: una sola sugerencia con datos de varias fuentes

La regla **RC-31 v1 «Warfarina con variante de sensibilidad y hemoglobina baja»** (`db/07_multimodal.sql`) combina
tres fuentes en una sola recomendación:

| Condición | Fuente | Dónde vive el dato |
|---|---|---|
| Warfarina vigente (ATC `B01AA`) | medicamento | PostgreSQL (`prescripcion`) |
| Variante de **riesgo** en CYP2C9 **o** VKORC1 | variante (genómica) | MongoDB (`variantes_genomicas`), referencia en `estudio_genomico` |
| Hemoglobina < 12 g/dL en las últimas 72 h | laboratorio | PostgreSQL (`resultado`) |

1. Entrar como **`admin`** (es el médico tratante de la consulta **#92**, paciente #21).
2. **Pacientes → paciente 21 → Estudios genómicos**: farmacogenómica sintética con CYP2C9 `*2/*3` y VKORC1 `G/A`,
   ambas con relevancia **riesgo**. La warfarina aparece en *Medicación vigente*.
3. **Consulta #92 → Órdenes → Nueva orden**: marcar *Hemoglobina* y crear la orden.
4. **Laboratorio**: capturar la hemoglobina en **10.5** g/dL. El motor se ejecuta solo: Flask lee de MongoDB los
   marcadores genómicos del paciente, los normaliza (gen, variante, relevancia) y se los manda a
   `sp_evaluar_reglas_encuentro` como JSONB, igual que los signos vitales.
5. La pantalla de resultados muestra **RC-31** con sus datos evaluados: la prescripción de warfarina, CYP2C9 `*2/*3`
   (Metabolizador lento) y VKORC1 del estudio genómico, y la hemoglobina 10.5. Con una hemoglobina normal, o en un
   paciente con CYP2C9 `*1/*1` y VKORC1 `G/G`, la regla no se cumple.

```sql
-- La recomendación RC-31 y la fuente de cada dato que usó
SELECT max(r.id_recomendacion) AS rec FROM recomendacion r JOIN version_regla vr USING (id_version_regla)
JOIN regla_clinica rc USING (id_regla) WHERE r.id_encuentro = 92 AND rc.codigo = 'RC-31' \gset

SELECT vc.codigo AS variable, vc.fuente, ev.valor_observado, ev.cumplida,
       ev.id_prescripcion, ev.id_estudio_genomico, ev.id_resultado, ev.mongo_doc_id
FROM evidencia ev JOIN condicion_regla cr USING (id_condicion) JOIN variable_clinica vc USING (id_variable)
WHERE ev.id_recomendacion = :rec ORDER BY ev.id_evidencia;
```

```js
// mongosh medassist — el documento del estudio y la evidencia que guardó el motor
db.variantes_genomicas.findOne({ id_paciente: 21 }, { diplotipos: 1, variantes: 1 })
db.evidencias.find({ id_recomendacion: <rec>, fuente: "variante" }, { datos: 1, mongo_variantes_id: 1 })
```

**Imagen + signo vital (RC-81).** En la consulta #85 (como `helen.rostova`): crear una orden de *Radiografía de
tórax*, registrarla marcando el hallazgo **R91** («Hallazgos anormales en diagnóstico por imagen del pulmón») y
después registrar una SpO₂ de **90**. Se genera **RC-81 «Hallazgo pulmonar en imagen con hipoxemia»**, con evidencia
de `estudio_imagen` (URI del PACS, hallazgos en `metadatos_imagen`) y de la serie de signos vitales.

---

## Complementos

- **Reportes descargables.** Cada gráfica (tablero, rendimiento, signos vitales) tiene el menú ☰ de Highcharts:
  PNG, JPEG, PDF, SVG, datos en CSV o Excel e imprimir; se generan en el navegador. **Rendimiento → Exportar CSV**
  descarga los indicadores con los filtros aplicados (total, por médico, regla, periodo y prioridad, de
  `fn_indicadores_concordancia`). **Informe de la consulta → Descargar PDF** y **Nota SOAP → Descargar PDF**
  generan el documento en el servidor. La auditoría sigue exportándose a CSV desde **Auditoría**.
- **Tablero ejecutivo.** Como `admin` (**Panel principal → Tablero general**) o `auditor`: indicadores y cuatro
  gráficas Highcharts calculadas en PostgreSQL: consultas atendidas por mes y decisiones sobre el copiloto por mes
  (`vw_tablero_mensual`), concordancia por médico (`fn_indicadores_concordancia`) y alertas activas por prioridad
  (`vw_alertas_activas`). Cada gráfica tiene «Ver valores» con la tabla. Después del paso 5 la barra del mes actual
  suma la recomendación aceptada.
- **Transcripción y nota SOAP.** En la consulta #85 (como `helen.rostova`), **Nota SOAP → Usar transcripción de
  ejemplo → Generar borrador SOAP**. No es inteligencia artificial: `fn_soap_clasificar` divide la conversación en
  frases y asigna cada una a S, O, A o P comparándola con las palabras clave de `soap_palabra_clave` (las preguntas
  se omiten); la tabla «Cómo se clasificó cada frase» muestra por qué. Flask completa cada sección con lo que ya está
  registrado: motivo, antecedentes y alergias (S); último valor de cada signo vital desde MongoDB, laboratorio e
  imagen (O); diagnósticos CIE-10 y recomendaciones del copiloto con su decisión (A); prescripciones, estudios
  pendientes y acciones decididas (P). Corrija una sección y **Guardar** crea la versión 2 (la 1 queda igual);
  **Firmar** la deja definitiva. La nota aparece en el **Informe** de la consulta.

  ```sql
  SELECT id_nota, version, origen, estado, fecha_hora, fecha_firma, left(plan, 60) AS plan
  FROM nota_soap WHERE id_encuentro = 85 ORDER BY version;
  -- La versión firmada no cambia ni se borra
  UPDATE nota_soap SET plan = 'otro' WHERE id_encuentro = 85;
  -- ERROR:  La versión 1 de la nota no se modifica: guarde una versión nueva.
  ```

- **Asistente por reglas (chatbot).** Botón **Asistente** abajo a la derecha (médicos y administradores). No es
  inteligencia artificial: sigue el flujo guardado en `chatbot_nodo` / `chatbot_opcion` y reconoce solo palabras
  clave (`fn_chatbot_siguiente`). Pruebe: *Mis consultas abiertas → consulta #85 → Signos vitales*; escriba
  «pendientes» y elija una para ver su explicación; escriba algo fuera del flujo («diagnostícame») y responde
  «No entendí». Solo consulta datos de los pacientes del médico (cada acceso queda en `bitacora_acceso`) y no
  registra ni decide nada. Las conversaciones quedan en `chatbot_mensaje`:

  ```sql
  SELECT m.fecha_hora, u.username, m.nodo_origen, m.entrada, m.nodo_destino, m.reconocido
  FROM chatbot_mensaje m JOIN usuario u USING (id_usuario) ORDER BY m.id_mensaje DESC LIMIT 10;
  ```

- **Regla configurable sin tocar código.** Como `admin`: **Reglas clínicas → Nueva regla**, armar sus
  condiciones (AND / OR / AL_MENOS), revisar la validación, **Probar con un escenario simulado** (datos
  ficticios en una transacción con ROLLBACK: no se guarda nada) y **Activar**. Desde ese momento el motor la
  evalúa en las capturas de los médicos. Cambiarla crea una versión nueva; la anterior queda retirada y sus
  recomendaciones siguen apuntando a ella.
- **Expediente unificado.** **Pacientes → paciente** reúne datos generales, antecedentes, alergias, medicación,
  signos vitales, laboratorio, diagnósticos, estudios de imagen (referencia PACS + metadatos en MongoDB),
  estudios genómicos sintéticos, órdenes pendientes, recomendaciones y consultas.
- **Autorización por paciente.** `helen.rostova` no puede abrir `/pacientes/13` (paciente de otro médico):
  responde 403 y el intento queda en la bitácora de consultas.
- **Pruebas automatizadas.** `python -m pytest -q` ejecuta todo lo anterior (y los casos extremos) sin modificar
  la base.
