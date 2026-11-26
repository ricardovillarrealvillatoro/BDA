/* Tablero ejecutivo (templates/panel/general.html) con Highcharts.
   Datos: <script id="datos-tablero"> (app/panel.py: vw_tablero_mensual, fn_indicadores_concordancia y
   vw_alertas_activas). Opciones y colores comunes: static/js/graficas.js. */
document.addEventListener("DOMContentLoaded", () => {
  "use strict";
  const fuente = document.getElementById("datos-tablero");
  if (!fuente) return;
  const G = window.MedAssistGraficas;
  if (!G.disponible()) return;
  const datos = JSON.parse(fuente.textContent);
  const meses = datos.meses.map((m) => m.etiqueta);

  G.simple("grafica-consultas", meses, datos.meses.map((m) => m.consultas), { nombre: "consultas atendidas" });
  G.apiladas("grafica-decisiones", datos.meses, false);
  if (datos.medicos.length) {
    G.simple("grafica-medicos", datos.medicos.map((m) => m.etiqueta), datos.medicos.map((m) => m.concordancia),
             { tipo: "bar", nombre: "de concordancia", sufijo: " %", max: 100 });
  }
  G.simple("grafica-alertas", datos.alertas.map((a) => G.PRIORIDAD[a.prioridad]), datos.alertas.map((a) => a.n),
           { nombre: "alertas activas" });
});
