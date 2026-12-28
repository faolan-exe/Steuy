// Gruppenaktionen: Zeilen ankreuzen, unten erscheint die Leiste (app.css). Ohne JavaScript geht
// das auch, hier kommen Zähler, „alle auswählen“, Bereiche mit Umschalttaste und passende Knöpfe dazu.
(function () {
  "use strict";
  let zuletzt = null;

  function kaesten() { return Array.from(document.querySelectorAll(".auswahlkasten")); }

  function aktualisiere() {
    const alle = kaesten();
    const gewaehlt = alle.filter(function (k) { return k.checked; });
    alle.forEach(function (k) {
      const zeile = k.closest("tr, li");
      if (zeile) zeile.classList.toggle("angekreuzt", k.checked);
    });
    const kopf = document.querySelector("[data-alle-auswaehlen]");
    if (kopf) {
      kopf.checked = alle.length > 0 && gewaehlt.length === alle.length;
      kopf.indeterminate = gewaehlt.length > 0 && gewaehlt.length < alle.length;
      kopf.disabled = !alle.length;
    }
    const leiste = document.querySelector(".gruppenleiste");
    if (!leiste) return;
    leiste.querySelector("[data-anzahl]").textContent = gewaehlt.length + " ausgewählt";
    // Nur zeigen, was bei mindestens einer gewählten Zeile geht, mit der Zahl der passenden
    leiste.querySelectorAll("[data-aktion]").forEach(function (teil) {
      const passend = gewaehlt.filter(function (k) {
        return k.dataset.kann.split(" ").indexOf(teil.dataset.aktion) >= 0;
      }).length;
      teil.hidden = !passend;
      const zahl = teil.querySelector("[data-passend]");
      if (zahl) zahl.textContent = passend < gewaehlt.length ? " (" + passend + ")" : "";
    });
  }

  document.addEventListener("click", function (e) {
    const ziel = e.target;
    if (ziel.matches && ziel.matches("[data-auswahl-aufheben]")) {
      kaesten().forEach(function (k) { k.checked = false; });
      aktualisiere();
      return;
    }
    if (!ziel.classList || !ziel.classList.contains("auswahlkasten")) return;
    const alle = kaesten();
    const a = alle.indexOf(zuletzt), b = alle.indexOf(ziel);
    if (e.shiftKey && a >= 0) {
      alle.slice(Math.min(a, b), Math.max(a, b) + 1).forEach(function (k) { k.checked = ziel.checked; });
    }
    zuletzt = ziel;
    aktualisiere();
  });

  document.addEventListener("change", function (e) {
    if (!e.target.matches || !e.target.matches("[data-alle-auswaehlen]")) return;
    kaesten().forEach(function (k) { k.checked = e.target.checked; });
    aktualisiere();
  });

  // Danach wieder in derselben Ansicht landen, auch wenn seit dem Laden gesucht oder sortiert wurde
  document.addEventListener("submit", function (e) {
    const feld = e.target.querySelector && e.target.querySelector("[data-hierher]");
    if (feld) feld.value = window.location.pathname + window.location.search;
  }, true);

  document.addEventListener("htmx:afterSwap", aktualisiere);
  document.addEventListener("DOMContentLoaded", aktualisiere);
  window.addEventListener("pageshow", aktualisiere);
})();
