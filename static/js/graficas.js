/* Opciones comunes de las gráficas Highcharts de MedAssist (tablero ejecutivo, rendimiento y signos vitales).
   Menú de descarga (módulos exporting, offline-exporting y export-data): PNG, JPEG, PDF, SVG, CSV y Excel,
   generados en el navegador, sin enviar los datos a ningún servidor de exportación.
   Colores de decisión validados para daltonismo (ΔE ≥ 15) y contraste ≥ 3:1; los mismos que las barras CSS.
   Las series simples usan un solo color (violeta), que no repite ningún color de decisión.
   Cada gráfica tiene su tabla con los valores en la misma página. */
window.MedAssistGraficas = (() => {
  "use strict";

  const css = getComputedStyle(document.documentElement);
  const color = (nombre, defecto) => css.getPropertyValue(nombre).trim() || defecto;
  const DECISION = [
    { clave: "aceptadas", nombre: "Aceptadas", color: color("--decision-aceptada", "#0d9488") },
    { clave: "modificadas", nombre: "Modificadas", color: color("--decision-modificada", "#2a78d6") },
    { clave: "rechazadas", nombre: "Rechazadas", color: color("--decision-rechazada", "#e34948") },
  ];
  const SERIE = "#6250d6";
  const TINTA = { primaria: "#0f172a", secundaria: "#475569", rejilla: "#e2e8f0", superficie: "#ffffff" };
  const PRIORIDAD = { baja: "Baja", media: "Media", alta: "Alta", critica: "Crítica" };

  // Idioma y menú de descarga para todas las gráficas de la página (incluidas las de signos vitales)
  if (window.Highcharts) {
    Highcharts.setOptions({
      lang: {
        decimalPoint: ".", thousandsSep: ",",
        contextButtonTitle: "Descargar o imprimir la gráfica",
        downloadPNG: "Descargar imagen PNG", downloadJPEG: "Descargar imagen JPEG", downloadPDF: "Descargar PDF",
        downloadSVG: "Descargar imagen SVG", downloadCSV: "Descargar datos (CSV)", downloadXLS: "Descargar datos (Excel)",
        printChart: "Imprimir gráfica", viewFullscreen: "Ver en pantalla completa", exitFullscreen: "Salir de pantalla completa",
        viewData: "Ver tabla de datos", hideData: "Ocultar tabla de datos", exportInProgress: "Exportando…",
      },
      exporting: {
        fallbackToExportServer: false,
        filename: "medassist-grafica",
        sourceWidth: 900,
        chartOptions: { chart: { backgroundColor: TINTA.superficie } },
        buttons: { contextButton: { menuItems: ["downloadPNG", "downloadJPEG", "downloadPDF", "downloadSVG", "separator",
                                                "downloadCSV", "downloadXLS", "separator", "printChart"] } },
      },
    });
  }

  // Marcas delgadas, rejilla discreta, 2px de superficie entre segmentos, extremos de 4px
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

  // Barras apiladas aceptadas / modificadas / rechazadas; el tooltip agrega pendientes y concordancia
  const apiladas = (contenedor, filas, horizontal) =>
    Highcharts.chart(contenedor, Highcharts.merge(base(horizontal ? "bar" : "column"), {
      exporting: { filename: `medassist-${contenedor}` },
      xAxis: { categories: filas.map((f) => f.etiqueta) },
      plotOptions: { series: { stacking: "normal" } },
      tooltip: {
        formatter() {
          const fila = filas[this.points[0].point.index];
          const lineas = this.points.map((p) =>
            `<span style="color:${p.color}">●</span> ${p.series.name}: <b>${p.y}</b>`);
          const conc = fila.concordancia === null || fila.concordancia === undefined ? "—" : `${fila.concordancia} %`;
          return `<b>${fila.etiqueta}</b><br>${lineas.join("<br>")}` +
                 `<br>Pendientes: ${fila.pendientes}<br>Concordancia: <b>${conc}</b>`;
        },
      },
      series: DECISION.map((d) => ({ name: d.nombre, color: d.color, data: filas.map((f) => f[d.clave]) })),
    }));

  // Una sola serie: un color, sin leyenda (el título de la tarjeta la nombra), etiqueta de valor en cada barra
  const simple = (contenedor, categorias, valores, { tipo = "column", nombre, sufijo = "", max } = {}) =>
    Highcharts.chart(contenedor, Highcharts.merge(base(tipo), {
      xAxis: { categories: categorias },
      chart: { marginRight: tipo === "bar" ? 48 : undefined },
      yAxis: { max, allowDecimals: !!sufijo, labels: { format: `{value}${sufijo}` } },
      legend: { enabled: false },
      tooltip: { shared: false, pointFormat: `<b>{point.y}${sufijo}</b> ${nombre}` },
      // crop/overflow: la etiqueta de una barra que llega al máximo queda afuera, no encima del color
      plotOptions: { series: { dataLabels: { enabled: true, format: `{point.y}${sufijo}`, crop: false, overflow: "allow",
                                             style: { color: TINTA.primaria, textOutline: "none", fontWeight: "500" } } } },
      series: [{ name: nombre, color: SERIE, data: valores }],
    }));

  // Si Highcharts no cargó (sin internet), las tablas siguen mostrando los valores
  const disponible = () => {
    if (window.Highcharts) return true;
    document.querySelectorAll(".grafica").forEach((g) => {
      g.innerHTML = '<p class="small muted">No se pudo cargar Highcharts; los valores están en las tablas.</p>';
    });
    return false;
  };

  return { DECISION, PRIORIDAD, TINTA, SERIE, base, apiladas, simple, disponible };
})();
