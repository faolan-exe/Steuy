// Beleg wird gerade mit KI gelesen: nachfragen, bis das Ergebnis da ist. Hat inzwischen niemand
// etwas ins Formular getippt, lädt die Seite neu. Sonst bietet sie das Übernehmen nur an.
(function () {
  "use strict";
  document.addEventListener("DOMContentLoaded", function () {
    const kasten = document.querySelector("[data-ki-stand]");
    if (!kasten) return;
    const text = kasten.querySelector("[data-ki-text]");
    const knopf = kasten.querySelector("[data-ki-neu-laden]");
    let getippt = false;
    let versuche = 0;
    document.addEventListener("input", function (e) {
      if (e.target.closest(".buchungsformular") && e.isTrusted) getippt = true;
    });
    knopf.addEventListener("click", function () { location.replace(location.pathname); });

    function frage() {
      fetch(kasten.dataset.kiStand, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
        .then(function (stand) {
          if (stand.status === "wartet" || stand.status === "laeuft") { weiter(); return; }
          if (!getippt) { location.replace(location.pathname); return; }
          kasten.classList.remove("ki-laeuft");
          text.textContent = stand.status === "fertig" ? "Die KI ist fertig. Beim Übernehmen gehen deine Eingaben unten verloren." : stand.fehler || "Die KI konnte den Beleg nicht lesen.";
          knopf.hidden = stand.status !== "fertig";
        })
        .catch(weiter);
    }
    function weiter() {
      versuche += 1;
      if (versuche > 90) {
        kasten.classList.remove("ki-laeuft");
        text.textContent = "Das dauert ungewöhnlich lange. Du kannst den Beleg selbst ausfüllen oder später neu laden.";
        return;
      }
      setTimeout(frage, versuche < 15 ? 1500 : 4000);
    }
    weiter();
  });
})();
