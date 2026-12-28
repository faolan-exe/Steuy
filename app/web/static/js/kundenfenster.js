// „Kunde anlegen“ direkt im Beleg: Das Fenster rechts übernimmt, was in der Anschrift schon steht.
// Nach dem Speichern ist der neue Kunde im Beleg ausgewählt, der Rest des Entwurfs bleibt stehen.
(function () {
  "use strict";

  function fenster() { return document.getElementById("kundenfenster"); }

  function schliesse() {
    const f = fenster();
    if (!f) return;
    if (f.open) f.close();
    f.textContent = "";
  }

  // Wie von Hand gewählt: „change“ trägt die Anschrift ein (positionen.js)
  function waehle(option) {
    const auswahl = document.getElementById("kontakt_id");
    if (!auswahl || !option) return;
    option.selected = true;
    schliesse();
    auswahl.dispatchEvent(new Event("change", { bubbles: true }));
    const feld = document.getElementById("kontakt_id-eingabe") || auswahl;
    feld.focus();
  }

  document.addEventListener("htmx:afterSwap", function (e) {
    const f = fenster();
    if (!f || !e.detail || e.detail.target !== f || !f.firstElementChild) return;
    const neu = f.querySelector("#neuer-kunde option");
    if (neu) {
      const auswahl = document.getElementById("kontakt_id");
      const gruppen = auswahl.querySelectorAll("optgroup");
      (gruppen[gruppen.length - 1] || auswahl).appendChild(neu);
      waehle(neu);
      return;
    }
    if (!f.open) f.showModal();
    const erstes = f.querySelector(".hat-fehler .feld") ||
      Array.from(f.querySelectorAll('input[name="firmenname"], input[name="nachname"]')).find(function (x) { return x.offsetParent; });
    if (erstes) erstes.focus();
  });

  document.addEventListener("click", function (e) {
    if (!e.target.closest || !e.target.closest("#kundenfenster")) return;
    if (e.target.closest("[data-fenster-zu]")) { schliesse(); return; }
    const nehmen = e.target.closest("[data-kunde-nehmen]");
    if (!nehmen) return;
    const auswahl = document.getElementById("kontakt_id");
    waehle(Array.from(auswahl.options).find(function (o) { return o.value === nehmen.dataset.kundeNehmen; }));
  });
})();
