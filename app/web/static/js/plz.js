// Postleitzahl eingeben, der Ort erscheint. Gibt es mehrere Orte zur selben Postleitzahl, stehen
// sie zum Anklicken unter dem Feld. Von Hand eingetragene Orte werden nie überschrieben.
(function () {
  "use strict";
  const FELDER = [
    { plz: "plz", ort: "ort", land: "land" },
    { plz: "liefer_plz", ort: "liefer_ort", land: "liefer_land" },
    { plz: "empfaenger_plz", ort: "empfaenger_ort", land: "empfaenger_land" },
  ];
  const automatisch = new WeakMap(); // Ort-Feld → zuletzt von hier eingetragener Wert
  let laufend = 0;

  function setze(ort, wert) {
    ort.value = wert;
    automatisch.set(ort, wert);
    ort.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function vorschlaege(ort, orte) {
    const gruppe = ort.closest(".feldgruppe") || ort.parentElement;
    const alt = gruppe.querySelector(".ortswahl");
    if (alt) alt.remove();
    const andere = orte.filter(function (o) { return o !== ort.value.trim(); });
    if (!andere.length || (ort.value.trim() && orte.length === 1)) return;
    const kasten = document.createElement("div");
    kasten.className = "ortswahl";
    kasten.setAttribute("role", "group");
    kasten.setAttribute("aria-label", "Orte zu dieser Postleitzahl");
    const text = document.createElement("span");
    text.textContent = ort.value.trim() ? "Oder:" : "Bitte wählen:";
    kasten.appendChild(text);
    andere.forEach(function (name) {
      const knopf = document.createElement("button");
      knopf.type = "button";
      knopf.textContent = name;
      knopf.addEventListener("click", function () {
        setze(ort, name);
        kasten.remove();
      });
      kasten.appendChild(knopf);
    });
    gruppe.appendChild(kasten);
  }

  function suche(satz) {
    const plz = document.getElementById(satz.plz);
    const ort = document.getElementById(satz.ort);
    const land = document.getElementById(satz.land);
    if (!plz || !ort) return;
    const wert = plz.value.trim();
    const nummer = ++laufend;
    if (!/^\d{4,5}$/.test(wert)) { vorschlaege(ort, []); return; }
    const adresse = "/orte?plz=" + encodeURIComponent(wert) + "&land=" + encodeURIComponent(land ? land.value : "");
    fetch(adresse, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (antwort) {
        if (!antwort || nummer !== laufend) return; // inzwischen weitergetippt
        const frei = !ort.value.trim() || automatisch.get(ort) === ort.value;
        if (!frei) return;
        if (antwort.ort) setze(ort, antwort.ort);
        else if (ort.value && antwort.orte.length) setze(ort, "");
        vorschlaege(ort, antwort.orte);
      })
      .catch(function () { /* ohne Verbindung tippt man den Ort selbst */ });
  }

  document.addEventListener("input", function (e) {
    const satz = FELDER.find(function (s) { return s.plz === e.target.id; });
    if (satz && e.target.closest("form")) suche(satz);
  });
  document.addEventListener("change", function (e) {
    const satz = FELDER.find(function (s) { return s.land === e.target.id; });
    if (satz) suche(satz);
  });
})();
