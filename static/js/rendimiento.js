/* Gráficas de rendimiento del copiloto (templates/rendimiento/inicio.html) con Highcharts.
   Datos: <script id="datos-rendimiento"> (app/rendimiento.py, de fn_indicadores_concordancia).
   Opciones y colores comunes: static/js/graficas.js. */
document.addEventListener("DOMContentLoaded", () => {
  "use strict";
  const fuente = document.getElementById("datos-rendimiento");
  if (!fuente || !document.getElementById("grafica-periodos")) return;
  const G = window.MedAssistGraficas;
  if (!G.disponible()) return;
  const datos = JSON.parse(fuente.textContent);

  G.apiladas("grafica-periodos", datos.periodos, false);
  G.apiladas("grafica-reglas", datos.reglas, true);
  // Cuántas alertas hay de cada prioridad
  G.simple("grafica-prioridades", datos.prioridades.map((p) => G.PRIORIDAD[p.etiqueta] || p.etiqueta),
           datos.prioridades.map((p) => p.recomendaciones), { nombre: "recomendaciones" });
});
