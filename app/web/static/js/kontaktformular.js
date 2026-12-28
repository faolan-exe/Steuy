// Kontaktformular: Zeilen für Ansprechpartner und Kontaktwege, Tags per Klick, Wechsel Person/Firma.
// Der Server liest die Zeilen nach ihrem Zähler, Lücken nach dem Entfernen sind egal.
(function () {
  "use strict";

  function neueZeile(teil) {
    const liste = teil.querySelector("[data-zeilen]");
    let hoechster = -1;
    liste.querySelectorAll("[name]").forEach(function (f) {
      const n = parseInt(f.name.split("-")[1], 10);
      if (n > hoechster) hoechster = n;
    });
    const huelle = document.createElement("div");
    huelle.innerHTML = teil.querySelector("template").innerHTML.replace(/__I__/g, String(hoechster + 1)).trim();
    const zeile = huelle.firstElementChild;
    liste.appendChild(zeile);
    // Auswahlfelder darin einrichten (auswahl.js)
    zeile.dispatchEvent(new CustomEvent("htmx:load", { bubbles: true }));
    return zeile;
  }

  function fokussiere(wurzel) {
    const feld = wurzel.querySelector("input.feld:not([readonly]), textarea.feld");
    if (feld) feld.focus();
  }

  function geaendert(formular) {
    if (formular) formular.dispatchEvent(new Event("change", { bubbles: true }));
  }

  document.addEventListener("click", function (e) {
    const ziel = e.target.closest ? e.target.closest(".kontaktformular button, .kontaktformular summary") : null;
    if (!ziel) return;
    if (ziel.hasAttribute("data-zeile-neu")) {
      fokussiere(neueZeile(ziel.closest(".kontaktteil")));
    } else if (ziel.hasAttribute("data-zeile-weg")) {
      const teil = ziel.closest(".kontaktteil");
      const formular = ziel.form;
      ziel.closest("[data-zeile]").remove();
      if (!teil.querySelector("[data-zeile]")) { neueZeile(teil); teil.open = false; }
      geaendert(formular);
    } else if (ziel.hasAttribute("data-tag-dazu")) {
      const feld = ziel.form.querySelector('[name="tag_liste"]');
      const tags = feld.value.split(",").map(function (t) { return t.trim(); }).filter(Boolean);
      if (tags.indexOf(ziel.dataset.tagDazu) < 0) tags.push(ziel.dataset.tagDazu);
      feld.value = tags.join(", ");
      feld.dispatchEvent(new Event("input", { bubbles: true }));
    } else if (ziel.nodeName === "SUMMARY") {
      const teil = ziel.parentNode;
      // Der Browser klappt erst nach dem Klick auf
      if (!teil.open) setTimeout(function () { fokussiere(teil); });
    }
  });

  // Von Person auf Firma umgestellt (oder umgekehrt): Den Namen nicht noch einmal tippen lassen
  document.addEventListener("change", function (e) {
    const wahl = e.target;
    if (wahl.name !== "art" || wahl.type !== "radio" || !wahl.closest(".kontaktformular")) return;
    const feld = function (name) { return wahl.form.querySelector('[name="' + name + '"]'); };
    const firma = feld("firmenname"), vor = feld("vorname"), nach = feld("nachname");
    if (wahl.value === "firma" && !firma.value.trim()) {
      firma.value = [vor.value.trim(), nach.value.trim()].filter(Boolean).join(" ");
    } else if (wahl.value === "person" && !vor.value.trim() && !nach.value.trim()) {
      const woerter = firma.value.trim().split(/\s+/);
      nach.value = woerter.pop() || "";
      vor.value = woerter.join(" ");
    }
  });
})();

// Beim Senden: eine der hinterlegten Adressen des Kontakts als Empfänger nehmen
document.addEventListener("click", function (e) {
  const knopf = e.target.closest ? e.target.closest("[data-adresse]") : null;
  const feld = knopf && knopf.form && knopf.form.querySelector('[name="an"]');
  if (!feld) return;
  feld.value = knopf.dataset.adresse;
  feld.dispatchEvent(new Event("input", { bubbles: true }));
});
