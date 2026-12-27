// Auswahlfelder: suchen, tippen, scrollen. Ersetzt die Liste des Browsers bei jedem
// <select class="feld"> durch ein Feld mit Vorschlägen (drei sichtbar, der Rest per Scrollen).
//
// Das <select> bleibt im Formular und ist weiter die Quelle für alles: Es wird abgeschickt, löst
// „change“ aus und lässt sich von anderen Skripten umstellen. Ohne JavaScript erscheint es selbst.
// Angaben je Option: data-zeile2 (zweite Zeile), data-suche (weitere Suchwörter), data-symbol.
(function () {
  "use strict";

  const SICHTBAR = 3;
  const SUCHEN_AB = 6; // kürzere Listen brauchen kein Suchfeld
  let zaehler = 0;
  let offen = null;

  const ZEICHEN = { "ä": "a", "ö": "o", "ü": "u", "é": "e", "è": "e", "ê": "e", "á": "a", "à": "a", "â": "a", "ß": "ss" };
  // Wie die Suche auf dem Server (app/services/suchnorm.py): Umlaute und Schreibweisen egal
  function norm(text) {
    return (text || "").toLowerCase().replace(/[äöüéèêáàâß]/g, function (z) { return ZEICHEN[z]; })
      .replace(/ae/g, "a").replace(/oe/g, "o").replace(/ue/g, "u");
  }

  function element(name, klasse, text) {
    const e = document.createElement(name);
    if (klasse) e.className = klasse;
    if (text) e.textContent = text;
    return e;
  }

  // Fundstelle hervorheben. Nur mit Textknoten, nie mit HTML aus den Daten.
  function mitTreffer(ziel, text, wort) {
    const i = wort ? text.toLowerCase().indexOf(wort.toLowerCase()) : -1;
    if (i < 0) { ziel.textContent = text; return; }
    ziel.append(text.slice(0, i));
    ziel.append(element("mark", "", text.slice(i, i + wort.length)));
    ziel.append(text.slice(i + wort.length));
  }

  const SYMBOLE = {
    person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zm-8 8a8 8 0 0 1 16 0z",
    artikel: "M4 8l8-4 8 4v8l-8 4-8-4zm0 0l8 4 8-4M12 12v8",
  };
  function symbol(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "wahl-symbol wahl-symbol-" + name);
    const pfad = document.createElementNS(ns, "path");
    pfad.setAttribute("d", SYMBOLE[name]);
    svg.appendChild(pfad);
    return svg;
  }

  // Die Vorschlagsliste unter einem Eingabefeld.
  // quelle(text) liefert Einträge { titel, zeile2, symbol, gruppe, gewaehlt, wert }
  function Liste(eingabe, quelle, waehle) {
    const id = "wahl-" + ++zaehler;
    const kasten = element("div", "wahlliste");
    kasten.hidden = true;
    const ul = element("ul");
    ul.id = id;
    ul.setAttribute("role", "listbox");
    const fuss = element("div", "wahlliste-fuss");
    kasten.append(ul, fuss);
    // Ans Ende der Seite, damit kein Kasten mit „overflow“ die Liste abschneidet
    (eingabe.closest("dialog") || document.body).appendChild(kasten);

    let eintraege = [];
    let aktiv = -1;

    eingabe.setAttribute("role", "combobox");
    eingabe.setAttribute("aria-autocomplete", "list");
    eingabe.setAttribute("aria-controls", id);
    eingabe.setAttribute("aria-expanded", "false");
    eingabe.setAttribute("autocomplete", "off");

    function platziere() {
      const r = eingabe.getBoundingClientRect();
      const breite = Math.max(r.width, Math.min(280, window.innerWidth - 16));
      kasten.style.width = breite + "px";
      kasten.style.left = Math.max(8, Math.min(r.left, window.innerWidth - breite - 8)) + "px";
      const unten = window.innerHeight - r.bottom;
      const nachOben = unten < kasten.offsetHeight + 12 && r.top > unten;
      kasten.style.top = (nachOben ? r.top - kasten.offsetHeight - 4 : r.bottom + 4) + "px";
    }

    function hoehe() {
      // Genau drei Einträge sichtbar, egal wie hoch sie sind. Überschriften zählen nicht mit.
      const li = ul.querySelectorAll("[role=option]");
      if (li.length <= SICHTBAR) { ul.style.maxHeight = ""; return; }
      const letzte = li[SICHTBAR - 1];
      ul.style.maxHeight = letzte.offsetTop + letzte.offsetHeight - ul.offsetTop + "px";
    }

    function markiere(i, rollen) {
      const li = ul.querySelectorAll("[role=option]");
      if (aktiv >= 0 && li[aktiv]) li[aktiv].classList.remove("aktiv");
      aktiv = i;
      if (i < 0 || !li[i]) { eingabe.removeAttribute("aria-activedescendant"); return; }
      li[i].classList.add("aktiv");
      eingabe.setAttribute("aria-activedescendant", li[i].id);
      if (rollen) {
        const oben = li[i].offsetTop - ul.offsetTop;
        if (oben < ul.scrollTop) ul.scrollTop = oben;
        else if (oben + li[i].offsetHeight > ul.scrollTop + ul.clientHeight) {
          ul.scrollTop = oben + li[i].offsetHeight - ul.clientHeight;
        }
      }
    }

    function zeige(text) {
      if (offen && offen !== api) offen.schliesse();
      eintraege = quelle(text);
      ul.textContent = "";
      let gruppe = "";
      eintraege.forEach(function (e, i) {
        if (e.gruppe && e.gruppe !== gruppe) {
          gruppe = e.gruppe;
          const kopf = element("li", "wahl-gruppe", gruppe);
          kopf.setAttribute("role", "presentation");
          ul.appendChild(kopf);
        }
        const li = element("li");
        li.id = id + "-" + i;
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", e.gewaehlt ? "true" : "false");
        if (e.symbol && SYMBOLE[e.symbol]) li.appendChild(symbol(e.symbol));
        const texte = element("span", "wahl-texte");
        const titel = element("strong");
        mitTreffer(titel, e.titel, text);
        texte.appendChild(titel);
        if (e.zeile2) {
          const zweite = element("small");
          mitTreffer(zweite, e.zeile2, text);
          texte.appendChild(zweite);
        }
        li.appendChild(texte);
        // mousedown statt click: sonst verliert das Feld vorher den Fokus und die Liste schließt
        li.addEventListener("mousedown", function (ev) { ev.preventDefault(); });
        li.addEventListener("click", function () { nimm(i); });
        li.addEventListener("mousemove", function () { if (aktiv !== i) markiere(i, false); });
        ul.appendChild(li);
      });
      const mehr = eintraege.length - SICHTBAR;
      fuss.textContent = !eintraege.length ? "Nichts gefunden" : mehr > 0 ? mehr + " weitere: scrollen" + (eingabe.readOnly ? "" : " oder tippen") : "";
      fuss.hidden = !fuss.textContent;
      kasten.hidden = false;
      eingabe.setAttribute("aria-expanded", "true");
      offen = api;
      ul.scrollTop = 0;
      hoehe();
      platziere();
      const vorher = eintraege.findIndex(function (e) { return e.gewaehlt; });
      // Im freien Textfeld (Artikel) ist nichts vorgewählt: Enter soll dort nichts ersetzen
      markiere(vorher >= 0 ? vorher : text && eintraege.length && !eingabe.dataset.frei ? 0 : -1, true);
    }

    function schliesse() {
      if (kasten.hidden) return;
      kasten.hidden = true;
      eingabe.setAttribute("aria-expanded", "false");
      eingabe.removeAttribute("aria-activedescendant");
      aktiv = -1;
      if (offen === api) offen = null;
    }

    function nimm(i) {
      const e = eintraege[i];
      schliesse();
      if (e) waehle(e);
    }

    function taste(ev, text) {
      const auf = !kasten.hidden;
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        if (!auf) { zeige(text); return; }
        const n = eintraege.length;
        if (n) markiere((aktiv + (ev.key === "ArrowDown" ? 1 : -1) + n + (aktiv < 0 && ev.key === "ArrowUp" ? 1 : 0)) % n, true);
      } else if (ev.key === "Enter" && auf) {
        // Enter wählt nur aus und schickt nicht nebenbei das Formular ab
        ev.preventDefault();
        if (aktiv >= 0) nimm(aktiv); else schliesse();
      } else if (ev.key === "Escape" && auf) {
        ev.preventDefault();
        ev.stopPropagation();
        schliesse();
      } else if (ev.key === "Tab") {
        schliesse();
      }
    }

    const api = { zeige: zeige, schliesse: schliesse, taste: taste, platziere: platziere, kasten: kasten, eingabe: eingabe, istOffen: function () { return !kasten.hidden; } };
    return api;
  }

  function findet(e, text) {
    const heuhaufen = norm(e.titel + " " + (e.zeile2 || "") + " " + (e.suche || ""));
    return norm(text).split(/\s+/).every(function (w) { return heuhaufen.indexOf(w) >= 0; });
  }

  // Treffer im Namen vor Treffern in Anschrift oder Beschreibung, sonst bleibt die Reihenfolge
  function sortiert(eintraege, text) {
    const wort = norm(text);
    const rang = function (e) {
      const t = norm(e.titel);
      return t.indexOf(wort) === 0 ? 0 : t.split(/[^a-z0-9]+/).some(function (w) { return w.indexOf(wort) === 0; }) ? 1 : t.indexOf(wort) > 0 ? 2 : 3;
    };
    return eintraege.map(function (e, i) { return [rang(e), i, e]; })
      .sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; }).map(function (x) { return x[2]; });
  }

  // ---------- <select> ----------

  function verschoenere(auswahl) {
    if (auswahl.multiple || auswahl.size > 1 || auswahl.dataset.wahl) return;
    auswahl.dataset.wahl = "ja";

    const huelle = element("div", "wahlfeld");
    const eingabe = element("input", "feld");
    eingabe.type = "text";
    eingabe.id = (auswahl.id || "wahl" + ++zaehler) + "-eingabe";
    eingabe.placeholder = " ";
    eingabe.spellcheck = false;
    const leeren = element("button", "wahl-leeren", "×");
    leeren.type = "button";
    leeren.tabIndex = -1;
    leeren.setAttribute("aria-label", "Auswahl entfernen");
    const pfeil = element("span", "wahl-pfeil");
    pfeil.setAttribute("aria-hidden", "true");

    // Das Label steht hinter dem Feld (CSS färbt es beim Fokus), deshalb die Hülle davor
    auswahl.parentNode.insertBefore(huelle, auswahl);
    huelle.append(eingabe, leeren, pfeil, auswahl);
    auswahl.classList.add("wahl-quelle");
    auswahl.tabIndex = -1;
    auswahl.setAttribute("aria-hidden", "true");
    if (auswahl.id) {
      document.querySelectorAll('label[for="' + CSS.escape(auswahl.id) + '"]').forEach(function (l) { l.htmlFor = eingabe.id; });
    }
    ["aria-label", "aria-describedby"].forEach(function (a) {
      if (auswahl.hasAttribute(a)) eingabe.setAttribute(a, auswahl.getAttribute(a));
    });

    function optionen() {
      return Array.from(auswahl.options).filter(function (o) { return !o.hidden && !o.disabled; });
    }
    function leere() { return optionen().find(function (o) { return !o.value; }); }

    function abgleichen() {
      const o = auswahl.options[auswahl.selectedIndex];
      const leer = !o || !o.value;
      const l = leere();
      eingabe.readOnly = optionen().length < SUCHEN_AB;
      eingabe.disabled = auswahl.disabled;
      eingabe.value = leer && l ? "" : o ? o.dataset.titel || o.text : "";
      eingabe.placeholder = l ? l.text.replace(/^–\s*|\s*–$/g, "") : " ";
      leeren.hidden = leer || !l || auswahl.disabled;
      huelle.classList.toggle("mit-leeren", !leeren.hidden);
    }

    function setze(wert, option) {
      if (option) option.selected = true; else auswahl.value = wert;
      abgleichen();
      auswahl.dispatchEvent(new Event("input", { bubbles: true }));
      auswahl.dispatchEvent(new Event("change", { bubbles: true }));
    }

    const liste = Liste(eingabe, function (text) {
      const alle = optionen().filter(function (o) { return o.value || !leere(); }).map(function (o) {
        const gruppe = o.parentNode.nodeName === "OPTGROUP" ? o.parentNode.label : "";
        return {
          titel: o.dataset.titel || o.text, zeile2: o.dataset.zeile2, suche: o.dataset.suche || o.text,
          symbol: o.dataset.symbol, gruppe: text ? "" : gruppe, gewaehlt: o.selected && !!o.value, option: o,
        };
      });
      if (!text) return alle;
      const gesehen = new Set(); // „Zuletzt verwendet“ wiederholt Einträge aus „Alle“
      return sortiert(alle.filter(function (e) {
        if (gesehen.has(e.option.value) || !findet(e, text)) return false;
        gesehen.add(e.option.value);
        return true;
      }), text);
    }, function (e) { setze(e.option.value, e.option); eingabe.focus(); });

    let getippt = false;
    function oeffne() { if (!eingabe.disabled) { getippt = false; liste.zeige(""); if (!eingabe.readOnly) eingabe.select(); } }
    eingabe.addEventListener("click", function () { if (!liste.istOffen()) oeffne(); });
    eingabe.addEventListener("input", function (ev) {
      ev.stopPropagation(); // für andere Skripte zählt nur das <select>
      getippt = true;
      liste.zeige(eingabe.value.trim());
    });
    eingabe.addEventListener("change", function (ev) {
      ev.stopPropagation();
      // Text passt genau zu einem Eintrag (getippt, eingefügt oder von einem Browser-Assistenten
      // gesetzt): übernehmen, auch ohne Klick in die Liste
      const text = norm(eingabe.value.trim());
      const treffer = !text ? [] : optionen().filter(function (o) {
        return o.value && (norm(o.dataset.titel || o.text) === text || norm(o.text) === text);
      });
      if (treffer.length && new Set(treffer.map(function (o) { return o.value; })).size === 1) {
        getippt = false;
        liste.schliesse();
        if (treffer[0].value !== auswahl.value) setze(treffer[0].value, treffer[0]);
        else abgleichen();
      }
    });
    eingabe.addEventListener("keydown", function (ev) {
      if (eingabe.readOnly && !liste.istOffen() && (ev.key === " " || ev.key === "Enter")) { ev.preventDefault(); oeffne(); return; }
      liste.taste(ev, getippt ? eingabe.value.trim() : "");
    });
    eingabe.addEventListener("blur", function () {
      liste.schliesse();
      // Feld leer getippt heißt: Auswahl entfernen. Sonst gilt weiter, was gewählt war.
      if (getippt && !eingabe.value.trim() && leere() && auswahl.value) setze("", leere());
      getippt = false;
      abgleichen();
    });
    pfeil.addEventListener("mousedown", function (ev) {
      ev.preventDefault();
      if (liste.istOffen()) { liste.schliesse(); return; }
      eingabe.focus();
      oeffne();
    });
    leeren.addEventListener("click", function () { setze("", leere()); eingabe.focus(); });

    // Andere Skripte ändern Auswahl und Optionen (z. B. Kategorien je Einnahme oder Ausgabe)
    auswahl.addEventListener("change", abgleichen);
    auswahl.addEventListener("abgleichen", abgleichen);
    new MutationObserver(abgleichen).observe(auswahl, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "disabled"] });
    if (auswahl.form) auswahl.form.addEventListener("reset", function () { setTimeout(abgleichen); });
    abgleichen();
  }

  // ---------- Textfeld mit Vorschlägen (Artikel in den Positionen) ----------

  function vorschlaege(eingabe) {
    const daten = document.getElementById(eingabe.getAttribute("list"));
    if (!daten || eingabe.dataset.wahl) return;
    eingabe.dataset.wahl = eingabe.dataset.frei = "ja";
    eingabe.removeAttribute("list"); // sonst zeigt der Browser zusätzlich seine eigene Liste
    const liste = Liste(eingabe, function (text) {
      const alle = Array.from(daten.options).map(function (o) {
        return { titel: o.value, zeile2: o.dataset.zeile2 || o.text, suche: o.dataset.beschreibung, symbol: "artikel", option: o };
      });
      return text ? sortiert(alle.filter(function (e) { return findet(e, text); }), text) : alle;
    }, function (e) {
      eingabe.value = e.titel;
      eingabe.dispatchEvent(new CustomEvent("artikel-gewaehlt", { bubbles: true, detail: { id: e.option.dataset.id } }));
      eingabe.focus();
    });
    function auf() { const t = eingabe.value.trim(); liste.zeige(t); if (t && !liste.kasten.querySelector("[role=option]")) liste.schliesse(); }
    eingabe.addEventListener("click", function () { if (!liste.istOffen()) auf(); });
    eingabe.addEventListener("input", auf);
    eingabe.addEventListener("keydown", function (ev) { liste.taste(ev, eingabe.value.trim()); });
    eingabe.addEventListener("blur", liste.schliesse);
  }

  function richteEin(wurzel) {
    if (!wurzel.querySelectorAll) return;
    wurzel.querySelectorAll("select.feld").forEach(verschoenere);
  }

  document.addEventListener("focusin", function (e) {
    if (e.target.matches && e.target.matches("input[list]")) vorschlaege(e.target);
  });
  document.addEventListener("mousedown", function (e) {
    if (offen && !offen.kasten.contains(e.target) && e.target !== offen.eingabe) offen.schliesse();
  });
  window.addEventListener("scroll", function (e) {
    if (offen && !offen.kasten.contains(e.target)) offen.platziere();
  }, { passive: true, capture: true });
  window.addEventListener("resize", function () { if (offen) offen.platziere(); });
  document.addEventListener("DOMContentLoaded", function () { richteEin(document); });
  document.addEventListener("htmx:load", function (e) { richteEin(e.target); });
  // Zurück im Browser: Er stellt das <select> selbst wieder her, die Anzeige folgt
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("select.wahl-quelle").forEach(function (s) { s.dispatchEvent(new CustomEvent("abgleichen")); });
  });
})();
