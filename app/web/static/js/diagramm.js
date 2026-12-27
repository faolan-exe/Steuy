// Übersicht im Dashboard: Beim Überfahren (oder Antippen, oder mit den Pfeiltasten) zeigt eine
// Karte die Werte des Monats. Ohne JavaScript bleiben die Kurven und die Tabelle für Vorleser.
(function () {
  "use strict";

  function richteEin(kasten) {
    const svg = kasten.querySelector("svg");
    const karte = kasten.querySelector(".diagramm-karte");
    const zeiger = svg.querySelector(".diagramm-zeiger");
    const monate = Array.from(svg.querySelectorAll("[data-monat]"));
    if (!karte || !monate.length) return;
    let aktiv = -1;

    function zeige(i) {
      const m = monate[i];
      if (!m) return;
      aktiv = i;
      monate.forEach(function (g, n) { g.classList.toggle("aktiv", n === i); });
      zeiger.setAttribute("transform", "translate(" + m.dataset.x + " 0)");
      zeiger.classList.add("sichtbar");
      karte.querySelector("[data-feld=monat]").textContent = m.dataset.monat;
      ["einnahmen", "ausgaben", "differenz"].forEach(function (f) {
        karte.querySelector("[data-feld=" + f + "]").textContent = m.dataset[f];
      });
      karte.hidden = false;
      const r = svg.getBoundingClientRect();
      const x = Number(m.dataset.x) / svg.viewBox.baseVal.width * r.width;
      const b = karte.offsetWidth;
      // Rechts vom Zeiger, am rechten Rand links davon
      karte.style.left = Math.max(0, x + b + 16 > r.width ? x - b - 14 : x + 14) + "px";
    }
    function verstecke() {
      aktiv = -1;
      karte.hidden = true;
      zeiger.classList.remove("sichtbar");
      monate.forEach(function (g) { g.classList.remove("aktiv"); });
    }
    function naechster(e) {
      const r = svg.getBoundingClientRect();
      const x = (e.clientX - r.left) / r.width * svg.viewBox.baseVal.width;
      let best = 0;
      monate.forEach(function (m, i) {
        if (Math.abs(m.dataset.x - x) < Math.abs(monate[best].dataset.x - x)) best = i;
      });
      return best;
    }

    svg.addEventListener("pointermove", function (e) { const i = naechster(e); if (i !== aktiv) zeige(i); });
    svg.addEventListener("pointerdown", function (e) { zeige(naechster(e)); });
    kasten.addEventListener("pointerleave", verstecke);
    kasten.addEventListener("blur", verstecke);
    kasten.addEventListener("keydown", function (e) {
      if (e.key === "Escape") verstecke();
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const n = monate.length;
      const vor = e.key === "ArrowRight";
      zeige(aktiv < 0 ? (vor ? 0 : n - 1) : (aktiv + (vor ? 1 : -1) + n) % n);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-diagramm]").forEach(richteEin);
  });
})();
