/* Asistente por reglas (templates/asistente/_widget.html). Manda al servidor el número de la opción elegida
   o el texto escrito; el servidor decide el siguiente paso con el flujo guardado en PostgreSQL.
   Todo el texto se pinta con textContent: nada de lo que llega se interpreta como HTML. */
(() => {
  "use strict";
  const raiz = document.getElementById("asistente");
  if (!raiz) return;
  const boton = raiz.querySelector(".asistente-boton");
  const panel = raiz.querySelector(".asistente-panel");
  const lista = raiz.querySelector(".asistente-mensajes");
  const opciones = raiz.querySelector(".asistente-opciones");
  const form = raiz.querySelector(".asistente-entrada");
  let iniciado = false;

  const agregar = (quien, m) => {
    const burbuja = document.createElement("div");
    burbuja.className = `asistente-msg de-${quien}`;  // de-bot / de-usuario (.bot ya existe en style.css)
    const p = document.createElement("p");
    p.textContent = m.texto;
    burbuja.appendChild(p);
    if (m.enlace) {
      const a = document.createElement("a");
      a.className = "link small";
      a.href = m.enlace.url;
      a.textContent = `${m.enlace.texto} →`;
      burbuja.appendChild(a);
    }
    lista.appendChild(burbuja);
    lista.scrollTop = lista.scrollHeight;
  };

  const pintarOpciones = (textos) => {
    opciones.replaceChildren();
    textos.forEach((t, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "asistente-opcion";
      b.textContent = `${i + 1}. ${t}`;
      b.addEventListener("click", () => {
        agregar("usuario", { texto: t });
        enviar({ opcion: String(i) });
      });
      opciones.appendChild(b);
    });
  };

  const enviar = async (datos) => {
    const cuerpo = new FormData();
    cuerpo.append("csrf_token", raiz.dataset.csrf);
    Object.entries(datos).forEach(([k, v]) => cuerpo.append(k, v));
    opciones.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      const r = await fetch(raiz.dataset.url, { method: "POST", body: cuerpo, credentials: "same-origin" });
      if (!r.ok) throw new Error(r.status);
      const j = await r.json();
      j.mensajes.forEach((m) => agregar("bot", m));
      pintarOpciones(j.opciones);
    } catch (e) {
      agregar("bot", { texto: "No se pudo contactar al asistente. Recargue la página e intente de nuevo." });
      opciones.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    }
  };

  const abrir = (abierto) => {
    panel.hidden = !abierto;
    boton.setAttribute("aria-expanded", String(abierto));
    if (abierto && !iniciado) {
      iniciado = true;
      enviar({ reiniciar: "1" });
    }
    if (abierto) form.texto.focus();
  };

  boton.addEventListener("click", () => abrir(panel.hidden));
  raiz.querySelector("[data-cerrar-asistente]").addEventListener("click", () => abrir(false));
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const texto = form.texto.value.trim();
    if (!texto) return;
    agregar("usuario", { texto });
    form.texto.value = "";
    enviar({ texto });
  });
})();
