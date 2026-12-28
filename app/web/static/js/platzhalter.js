// Vorlagen für wiederkehrende Rechnungen: Zeitraum, Monat, Quartal und Jahr per Klick einfügen und
// zeigen, was auf der nächsten Rechnung steht. Gerechnet wird wie in app/domain/wiederkehrend.py,
// maßgeblich ist der Server.
(function () {
  "use strict";
  const form = document.getElementById("editor");
  if (!form || !form.dataset.termin) return;
  const ABSTAND = { monatlich: 1, quartalsweise: 3, halbjaehrlich: 6, jaehrlich: 12 };
  const MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"];
  const MUSTER = /\{(monat|jahr|quartal|zeitraum|von|bis)\}/g;
  let zuletzt = null; // Textfeld, in dem der Cursor zuletzt stand

  function deutsch(d) {
    return String(d.getUTCDate()).padStart(2, "0") + "." + String(d.getUTCMonth() + 1).padStart(2, "0") + "." + d.getUTCFullYear();
  }

  function werte() {
    const termin = document.getElementById("naechste_am").value;
    const abstand = ABSTAND[document.getElementById("intervall").value];
    const von = new Date(termin + "T00:00:00Z");
    if (!termin || isNaN(von) || !abstand) return null;
    // Der Ankertag (z. B. 31.) bleibt, bis jemand einen anderen Termin einträgt
    const anker = termin === form.dataset.termin ? Number(form.dataset.anker) : von.getUTCDate();
    const jahr = von.getUTCFullYear(), monat = von.getUTCMonth() + abstand;
    const letzter = new Date(Date.UTC(jahr, monat + 1, 0)).getUTCDate();
    const bis = new Date(Date.UTC(jahr, monat, Math.min(anker, letzter) - 1));
    return {
      monat: MONATE[von.getUTCMonth()] + " " + jahr,
      jahr: String(jahr),
      quartal: "Q" + (Math.floor(von.getUTCMonth() / 3) + 1) + " " + jahr,
      zeitraum: deutsch(von) + " bis " + deutsch(bis),
      von: deutsch(von),
      bis: deutsch(bis),
    };
  }

  function bereich(leiste) { return leiste.closest("[data-position], [data-platzhalterbereich]"); }

  function textfelder(b) {
    return Array.from(b.querySelectorAll("textarea, input")).filter(function (f) {
      return /(bezeichnung|beschreibung|einleitung|nachbemerkung)$/.test(f.name);
    });
  }

  function aktualisiere() {
    const w = werte();
    form.querySelectorAll("[data-platzhalterleiste]").forEach(function (leiste) {
      leiste.hidden = false;
      leiste.querySelectorAll("[data-platzhalter]").forEach(function (knopf) {
        knopf.querySelector("[data-wert]").textContent = w ? w[knopf.dataset.platzhalter] : "";
      });
      const zeilen = [];
      textfelder(bereich(leiste)).forEach(function (f) {
        f.value.split("\n").forEach(function (z) {
          if (z.search(MUSTER) >= 0) zeilen.push(z.trim());
        });
      });
      const ergebnis = leiste.querySelector("[data-ergebnis]");
      ergebnis.hidden = !w || !zeilen.length;
      ergebnis.textContent = w && zeilen.length
        ? "Auf der nächsten Rechnung: " + zeilen.join(" / ").replace(MUSTER, function (_, name) { return w[name]; })
        : "";
    });
  }

  form.addEventListener("focusin", function (e) {
    if (e.target.matches("textarea, input")) zuletzt = e.target;
  });

  form.addEventListener("click", function (e) {
    const knopf = e.target.closest("[data-platzhalter]");
    if (!knopf) return;
    const felder = textfelder(bereich(knopf));
    const feld = felder.indexOf(zuletzt) >= 0 ? zuletzt : felder[felder.length - 1];
    const text = "{" + knopf.dataset.platzhalter + "}";
    const an = feld === zuletzt ? feld.selectionStart : feld.value.length;
    const ende = feld === zuletzt ? feld.selectionEnd : an;
    const luecke = an > 0 && !/[\s(]/.test(feld.value[an - 1]) ? " " : "";
    feld.focus();
    feld.setRangeText(luecke + text, an, ende, "end");
    feld.dispatchEvent(new Event("input", { bubbles: true }));
  });

  form.addEventListener("input", aktualisiere);
  form.addEventListener("change", aktualisiere);
  form.addEventListener("positionen-geaendert", aktualisiere);
  document.addEventListener("artikel-gewaehlt", function () { setTimeout(aktualisiere); });
  aktualisiere();
})();
