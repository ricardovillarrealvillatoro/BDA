/* Gráficas de rendimiento del copiloto (templates/rendimiento/inicio.html) con Highcharts.
   Datos: <script id="datos-rendimiento"> (app/rendimiento.py, de fn_indicadores_concordancia).
   Colores de decisión validados para daltonismo (ΔE ≥ 15) y contraste ≥ 3:1; los mismos que las barras CSS.
   Cada gráfica tiene su tabla con los valores en la misma página. */
(() => {
  "use strict";

  const css = getComputedStyle(document.documentElement);
  const color = (nombre, defecto) => css.getPropertyValue(nombre).trim() || defecto;
  const DECISION = [
    { clave: "aceptadas", nombre: "Aceptadas", color: color("--decision-aceptada", "#0d9488") },
    { clave: "modificadas", nombre: "Modificadas", color: color("--decision-modificada", "#2a78d6") },
    { clave: "rechazadas", nombre: "Rechazadas", color: color("--decision-rechazada", "#e34948") },
  ];
  const TINTA = { primaria: "#0f172a", secundaria: "#475569", rejilla: "#e2e8f0", superficie: "#ffffff" };
  const PRIORIDAD = { baja: "Baja", media: "Media", alta: "Alta", critica: "Crítica" };

  // Opciones comunes: marcas delgadas, rejilla discreta, 2px de superficie entre segmentos, extremos de 4px
  const base = (tipo) => ({
    chart: { type: tipo, style: { fontFamily: "Geist, sans-serif" }, spacing: [8, 8, 8, 8] },
    title: { text: null },
    credits: { enabled: false },
    accessibility: { enabled: false },
    xAxis: { lineColor: TINTA.rejilla, tickColor: TINTA.rejilla, labels: { style: { color: TINTA.secundaria, fontSize: "11px" } } },
    // reversedStacks: false -> el orden de los segmentos es el de la leyenda y el de las barras de las tablas
    yAxis: { title: { text: null }, allowDecimals: false, gridLineColor: TINTA.rejilla, reversedStacks: false,
             labels: { style: { color: TINTA.secundaria, fontSize: "11px" } } },
    legend: { align: "left", verticalAlign: "top", itemStyle: { color: TINTA.primaria, fontWeight: "500", fontSize: "12px" },
              symbolRadius: 3 },
    tooltip: { shared: true, backgroundColor: "#ffffff", borderColor: TINTA.rejilla, style: { color: TINTA.primaria } },
    plotOptions: {
      series: { animation: false, borderColor: TINTA.superficie, borderWidth: 2,
                borderRadius: { radius: 4, where: "end", scope: "stack" }, maxPointWidth: 48 },
    },
  });

  const apiladas = (contenedor, filas, horizontal) => {
    Highcharts.chart(contenedor, Highcharts.merge(base(horizontal ? "bar" : "column"), {
      xAxis: { categories: filas.map((f) => f.etiqueta) },
      plotOptions: { series: { stacking: "normal" } },
      tooltip: {
        formatter() {
          const fila = filas[this.points[0].point.index];
          const lineas = this.points.map((p) =>
            `<span style="color:${p.color}">●</span> ${p.series.name}: <b>${p.y}</b>`);
          const conc = fila.concordancia === null ? "—" : `${fila.concordancia} %`;
          return `<b>${fila.etiqueta}</b><br>${lineas.join("<br>")}` +
                 `<br>Pendientes: ${fila.pendientes}<br>Concordancia: <b>${conc}</b>`;
        },
      },
      series: DECISION.map((d) => ({ name: d.nombre, color: d.color, data: filas.map((f) => f[d.clave]) })),
    }));
  };

  document.addEventListener("DOMContentLoaded", () => {
    const fuente = document.getElementById("datos-rendimiento");
    if (!fuente || !document.getElementById("grafica-periodos")) return;
    if (!window.Highcharts) {
      document.querySelectorAll(".grafica").forEach((g) => {
        g.innerHTML = '<p class="small muted">No se pudo cargar Highcharts; los valores están en las tablas.</p>';
      });
      return;
    }
    Highcharts.setOptions({ lang: { decimalPoint: ".", thousandsSep: "," } });
    const datos = JSON.parse(fuente.textContent);

    apiladas("grafica-periodos", datos.periodos, false);
    apiladas("grafica-reglas", datos.reglas, true);

    // Una sola serie (cuántas alertas hay de cada prioridad): un solo color y sin leyenda
    Highcharts.chart("grafica-prioridades", Highcharts.merge(base("column"), {
      xAxis: { categories: datos.prioridades.map((p) => PRIORIDAD[p.etiqueta] || p.etiqueta) },
      legend: { enabled: false },
      tooltip: { shared: false, pointFormat: "<b>{point.y}</b> recomendaciones" },
      plotOptions: { series: { dataLabels: { enabled: true, style: { color: TINTA.primaria, textOutline: "none", fontWeight: "500" } } } },
      // Violeta: no repite ningún color de decisión de esta misma página
      series: [{ name: "Recomendaciones", color: "#6250d6", data: datos.prioridades.map((p) => p.recomendaciones) }],
    }));
  });
})();
