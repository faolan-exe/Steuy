// Vorschau neben den Listen: Ein Klick auf eine Zeile zeigt den Beleg rechts, ein Doppelklick
// (oder der Klick auf die schon gewählte Zeile) öffnet ihn. Ist für die Spalte kein Platz oder
// fehlt JavaScript, öffnet der Link wie gewohnt die Seite.
(function () {
  "use strict";

  let gewaehlt = null; // Adresse der gezeigten Vorschau
  let geaendert = false; // im Schnellformular steht etwas, das noch nicht gespeichert ist

  function spalte() {
    const s = document.getElementById("vorschau-spalte");
    return s && s.offsetParent !== null ? s : null;
  }

  function markiere() {
    document.querySelectorAll("tr[data-vorschau]").forEach(function (zeile) {
      zeile.classList.toggle("gewaehlt", zeile.dataset.vorschau === gewaehlt);
    });
  }

  // Angefangene Änderungen nicht still verwerfen: Der erste Klick warnt, der zweite wechselt
  function warne() {
    const formular = document.querySelector("#vorschau-spalte .schnellformular");
    if (!geaendert || !formular) return false;
    geaendert = false;
    const hinweis = document.createElement("div");
    hinweis.className = "meldung warnung";
    hinweis.setAttribute("role", "alert");
    hinweis.textContent = "Noch nicht gespeichert. Ein weiterer Klick auf die Zeile verwirft die Änderung.";
    formular.prepend(hinweis);
    hinweis.scrollIntoView({ block: "nearest" });
    return true;
  }

  function zeige(zeile) {
    geaendert = false;
    gewaehlt = zeile.dataset.vorschau;
    markiere();
    window.htmx.ajax("GET", gewaehlt, { target: "#vorschau-spalte", swap: "innerHTML" });
  }

  document.addEventListener("click", function (e) {
    const zeile = e.target.closest && e.target.closest("tr[data-vorschau]");
    if (!zeile || !window.htmx || !spalte()) return;
    // Neuer Tab, Tastatur (detail 0) und andere Links in der Zeile bleiben, wie sie sind
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const link = e.target.closest("a, button, input, label");
    if (link && (!link.classList.contains("zeilenlink") || e.detail === 0)) return;
    if (zeile.dataset.vorschau === gewaehlt) return;
    if (!link && String(window.getSelection())) return; // Text wird gerade markiert
    e.preventDefault();
    if (!warne()) zeige(zeile);
  });

  document.addEventListener("dblclick", function (e) {
    const zeile = e.target.closest && e.target.closest("tr[data-vorschau]");
    if (!zeile || !spalte() || e.target.closest("a, button, input, label")) return;
    const link = zeile.querySelector(".zeilenlink");
    if (link) window.location.href = link.href;
  });

  document.addEventListener("input", function (e) {
    if (e.target.closest && e.target.closest("#vorschau-spalte .schnellformular")) geaendert = true;
  });

  // Grunddaten gespeichert: Liste mit derselben Suche neu laden
  document.addEventListener("liste-neu", function () {
    geaendert = false;
    const suche = document.querySelector('.listenwerkzeuge input[type="search"]');
    if (suche) window.htmx.trigger(suche, "search");
  });

  // Nach Suchen und Sortieren ist die Tabelle neu, die gewählte Zeile bleibt markiert
  document.addEventListener("htmx:afterSwap", markiere);
})();
