/* Gráficas de signos vitales con Highcharts (templates/signos/_panel.html).
   Cada contenedor [data-signos] trae una lista de signos con su rango de referencia, sus límites críticos
   y sus puntos [fecha_ms, valor, id_encuentro, dispositivo]; se dibuja una gráfica de línea por signo. */
(() => {
  "use strict";

  const COLOR = { linea: "#0d9488", normal: "#0d9488", fuera_rango: "#d97706", critico: "#ef4444",
                  banda: "rgba(13, 148, 136, 0.08)", texto: "#475569", rejilla: "#e2e8f0" };

  const estado = (s, v) => {
    const [cmin, cmax] = s.critico;
    if ((cmin !== null && v < cmin) || (cmax !== null && v > cmax)) return "critico";
    if (v < s.ref[0] || v > s.ref[1]) return "fuera_rango";
    return "normal";
  };
  const ETIQUETA = { normal: "Normal", fuera_rango: "Fuera de rango", critico: "Crítico" };
  // El dispositivo lo escribe el usuario y el tooltip es HTML: se escapa antes de mostrarlo
  const escapar = (texto) => String(texto).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  const dibujar = (contenedor) => {
    const signos = JSON.parse(contenedor.dataset.signos);
    const historial = contenedor.dataset.historial === "si";

    signos.forEach((s) => {
      const caja = document.createElement("div");
      caja.className = "grafica-signo";
      contenedor.appendChild(caja);

      const valores = s.puntos.map((p) => p[1]);
      const lineasCriticas = s.critico
        .filter((v) => v !== null)
        .map((v) => ({ value: v, color: COLOR.critico, dashStyle: "ShortDash", width: 1, zIndex: 3,
                       label: { text: `Crítico ${v}`, align: "right", x: -4, style: { color: COLOR.critico, fontSize: "10px" } } }));

      Highcharts.chart(caja, {
        exporting: { filename: "medassist-signos-" + s.nombre.normalize("NFD").replace(/[^A-Za-z0-9]+/g, "-").toLowerCase() },
        chart: { type: "line", height: 200, spacing: [10, 6, 8, 4], style: { fontFamily: "Geist, sans-serif" } },
        title: { text: s.nombre, align: "left", style: { fontSize: "13px", fontWeight: "600", color: "#0f172a" } },
        subtitle: { text: `${s.unidad} · ${s.puntos.length} ${s.puntos.length === 1 ? "medición" : "mediciones"}`, align: "left",
                    style: { fontSize: "11px", color: COLOR.texto } },
        credits: { enabled: false },
        legend: { enabled: false },
        accessibility: { enabled: false },
        xAxis: { type: "datetime", lineColor: COLOR.rejilla, tickColor: COLOR.rejilla,
                 labels: { style: { color: COLOR.texto, fontSize: "10px" } },
                 // Sin segundos ni milisegundos aunque la serie tenga un solo punto
                 dateTimeLabelFormats: { millisecond: "%H:%M", second: "%H:%M", minute: "%H:%M", hour: "%H:%M",
                                         day: "%e %b", week: "%e %b", month: "%b %Y", year: "%Y" } },
        yAxis: {
          title: { text: null },
          gridLineColor: COLOR.rejilla,
          labels: { style: { color: COLOR.texto, fontSize: "10px" } },
          // Que siempre se vean la banda normal y los valores medidos
          softMin: Math.min(s.ref[0], ...valores),
          softMax: Math.max(s.ref[1], ...valores),
          plotBands: [{ from: s.ref[0], to: s.ref[1], color: COLOR.banda }],
          plotLines: lineasCriticas,
        },
        tooltip: {
          useHTML: true,
          formatter() {
            const p = this.point || this;  // Highcharts 12 pasa el punto como this
            const e = estado(s, p.y);
            const fecha = Highcharts.dateFormat("%d/%m/%Y %H:%M", p.x);
            const consulta = historial ? `<br>Consulta #${p.enc}` : "";
            const dispositivo = p.disp ? `<br><span style="color:${COLOR.texto}">${escapar(p.disp)}</span>` : "";
            return `<b>${p.y} ${s.unidad}</b> · <span style="color:${COLOR[e]}">${ETIQUETA[e]}</span><br>${fecha}${consulta}${dispositivo}`;
          },
        },
        plotOptions: { series: { animation: false, lineWidth: 2, marker: { enabled: true, radius: 3.5, symbol: "circle" } } },
        series: [{
          name: s.nombre,
          color: COLOR.linea,
          data: s.puntos.map(([x, y, enc, disp]) => ({ x, y, enc, disp, marker: { fillColor: COLOR[estado(s, y)] } })),
        }],
      });
    });
  };

  document.addEventListener("DOMContentLoaded", () => {
    const contenedores = document.querySelectorAll("[data-signos]");
    if (!contenedores.length) return;
    if (!window.Highcharts) {
      contenedores.forEach((c) => {
        c.innerHTML = '<p class="small muted">No se pudo cargar Highcharts; los últimos valores se muestran arriba.</p>';
      });
      return;
    }
    Highcharts.setOptions({
      lang: {
        months: ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"],
        shortMonths: ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"],
        weekdays: ["domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado"],
        decimalPoint: ".", thousandsSep: ",",
      },
    });
    contenedores.forEach(dibujar);
  });
})();
