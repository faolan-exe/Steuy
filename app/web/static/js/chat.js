// Chat-Hilfe: Symbol unten rechts auf jeder Seite. Der Verlauf bleibt nur in diesem Tab
// (sessionStorage) und wird nicht in steuy gespeichert.
(function () {
  "use strict";

  const LAGER = "steuy-chat";

  function lade() {
    try { const v = JSON.parse(sessionStorage.getItem(LAGER) || "[]"); return Array.isArray(v) ? v : []; }
    catch (e) { return []; }
  }
  function sichere(v) {
    try { sessionStorage.setItem(LAGER, JSON.stringify(v.slice(-24))); } catch (e) { /* voll oder gesperrt */ }
  }

  // Kleines Markdown: Absätze, Listen, Fett, Code, Links. Alles über Textknoten, nie als HTML.
  function inline(ziel, text) {
    const muster = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)/g;
    let ende = 0;
    let t;
    while ((t = muster.exec(text))) {
      ziel.append(text.slice(ende, t.index));
      ende = t.index + t[0].length;
      if (t[1]) { const b = document.createElement("strong"); b.textContent = t[1]; ziel.append(b); }
      else if (t[2]) { const c = document.createElement("code"); c.textContent = t[2]; ziel.append(c); }
      else ziel.append(link(t[4], t[3]));
    }
    ziel.append(text.slice(ende));
  }
  function link(adresse, text) {
    const eigen = /^\/(?![/\\])/.test(adresse);
    if (!eigen && !/^https:\/\//.test(adresse)) return document.createTextNode(text);
    const a = document.createElement("a");
    a.href = adresse;
    a.textContent = text;
    if (!eigen) { a.target = "_blank"; a.rel = "noopener noreferrer"; }
    return a;
  }
  function zeichne(ziel, text) {
    ziel.textContent = "";
    let liste = null;
    text.split(/\n/).forEach(function (zeile) {
      const punkt = /^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$/.exec(zeile);
      if (punkt) {
        const art = punkt[1] ? "OL" : "UL";
        if (!liste || liste.nodeName !== art) { liste = document.createElement(art); ziel.append(liste); }
        const li = document.createElement("li");
        inline(li, punkt[2]);
        liste.append(li);
        return;
      }
      if (!zeile.trim()) { liste = null; return; }
      liste = null;
      const kopf = /^#{1,6}\s+(.*)$/.exec(zeile);
      const p = document.createElement("p");
      if (kopf) { const b = document.createElement("strong"); b.textContent = kopf[1].replace(/\*\*/g, ""); p.append(b); }
      else inline(p, zeile);
      ziel.append(p);
    });
  }

  function richteEin(wurzel) {
    const knopf = wurzel.querySelector(".chat-knopf");
    const fenster = wurzel.querySelector(".chat-fenster");
    const verlaufFeld = wurzel.querySelector(".chat-verlauf");
    const formular = wurzel.querySelector("form");
    let verlauf = lade();
    let laufend = null;

    function nachUnten() { if (verlaufFeld) verlaufFeld.scrollTop = verlaufFeld.scrollHeight; }
    function blase(rolle, text, quellen) {
      const d = document.createElement("div");
      d.className = "chat-blase " + rolle;
      if (rolle === "antwort") zeichne(d, text); else d.textContent = text;
      if (quellen && quellen.length) d.append(quellenliste(quellen));
      verlaufFeld.append(d);
      return d;
    }
    function quellenliste(quellen) {
      const q = document.createElement("p");
      q.className = "chat-quellen";
      q.append("Quellen: ");
      quellen.forEach(function (x, i) { if (i) q.append(" · "); q.append(link(x.adresse, x.titel)); });
      return q;
    }
    function alles() {
      verlaufFeld.querySelectorAll(".chat-blase").forEach(function (b) { b.remove(); });
      verlauf.forEach(function (n) { blase(n.rolle, n.text, n.quellen); });
      wurzel.classList.toggle("leer", !verlauf.length);
      nachUnten();
    }

    function oeffne(auf) {
      fenster.hidden = !auf;
      knopf.setAttribute("aria-expanded", auf ? "true" : "false");
      try { sessionStorage.setItem(LAGER + "-offen", auf ? "1" : ""); } catch (e) { /* egal */ }
      if (!auf) { knopf.focus(); return; }
      if (formular) { alles(); formular.elements.frage.focus(); }
      else { const a = fenster.querySelector("a, button"); if (a) a.focus(); }
    }
    knopf.addEventListener("click", function () { oeffne(fenster.hidden); });
    wurzel.querySelector(".chat-zu").addEventListener("click", function () { oeffne(false); });
    wurzel.addEventListener("keydown", function (e) { if (e.key === "Escape" && !fenster.hidden) oeffne(false); });
    if (!formular) return;

    async function frage(text) {
      if (laufend) return;
      verlauf.push({ rolle: "frage", text: text });
      wurzel.classList.remove("leer");
      blase("frage", text);
      const ziel = blase("antwort", "");
      const warte = document.createElement("p");
      warte.className = "chat-warte";
      warte.textContent = "denkt nach …";
      ziel.append(warte);
      nachUnten();
      formular.classList.add("laeuft");
      laufend = new AbortController();
      let antwort = "";
      let quellen = [];
      let fehler = "";
      function nimm(teil) {
        if (teil.sucht && !antwort) warte.textContent = "sieht auf amtlichen Seiten nach …";
        if (teil.text) { antwort += teil.text; zeichne(ziel, antwort); }
        if (teil.quellen) quellen = teil.quellen;
        if (teil.fehler) fehler = teil.fehler;
        // Nur mitscrollen, wenn man nicht gerade weiter oben liest
        if (verlaufFeld.scrollHeight - verlaufFeld.scrollTop - verlaufFeld.clientHeight < 90) nachUnten();
      }
      try {
        const r = await fetch(formular.action, {
          method: "POST",
          credentials: "same-origin",
          signal: laufend.signal,
          headers: { "Content-Type": "application/json", "X-CSRFToken": formular.elements.csrf_token.value },
          body: JSON.stringify({ seite: location.pathname, verlauf: verlauf.map(function (n) { return { rolle: n.rolle, text: n.text }; }) }),
        });
        if (!r.ok || !r.body) {
          let d = {};
          try { d = await r.json(); } catch (e) { /* keine JSON-Antwort */ }
          fehler = d.fehler || "Das hat nicht geklappt. Bitte die Seite neu laden.";
        } else {
          const leser = r.body.getReader();
          const wandler = new TextDecoder();
          let rest = "";
          for (;;) {
            const s = await leser.read();
            rest += wandler.decode(s.value || new Uint8Array(), { stream: !s.done });
            const zeilen = rest.split("\n");
            rest = zeilen.pop();
            zeilen.forEach(function (z) { if (z.trim()) nimm(JSON.parse(z)); });
            if (s.done) break;
          }
        }
      } catch (e) {
        if (e.name !== "AbortError") fehler = "Die Verbindung ist abgebrochen. Bitte noch einmal fragen.";
      }
      laufend = null;
      formular.classList.remove("laeuft");
      if (antwort) {
        zeichne(ziel, antwort);
        if (quellen.length) ziel.append(quellenliste(quellen));
        verlauf.push({ rolle: "antwort", text: antwort, quellen: quellen });
      } else {
        // Ohne Antwort die Frage wieder ins Feld, damit nichts verloren geht
        ziel.remove();
        verlauf.pop();
        verlaufFeld.querySelector(".chat-blase.frage:last-of-type")?.remove();
        if (!formular.elements.frage.value) formular.elements.frage.value = text;
      }
      if (fehler) {
        const f = document.createElement("p");
        f.className = "chat-blase fehler";
        f.setAttribute("role", "alert");
        f.textContent = fehler;
        verlaufFeld.append(f);
      }
      sichere(verlauf);
      nachUnten();
    }

    formular.addEventListener("submit", function (e) {
      e.preventDefault();
      if (laufend) { laufend.abort(); return; }
      const feld = formular.elements.frage;
      const text = feld.value.trim();
      if (!text) return;
      feld.value = "";
      frage(text);
    });
    formular.elements.frage.addEventListener("keydown", function (e) {
      // Enter schickt ab, Umschalt+Enter macht eine neue Zeile
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!laufend) formular.requestSubmit(); }
    });
    wurzel.querySelectorAll("[data-beispiel]").forEach(function (b) {
      b.addEventListener("click", function () { frage(b.textContent.trim()); });
    });
    wurzel.querySelector(".chat-neu").addEventListener("click", function () {
      if (laufend) laufend.abort();
      verlauf = [];
      sichere(verlauf);
      verlaufFeld.querySelectorAll(".chat-blase").forEach(function (b) { b.remove(); });
      wurzel.classList.add("leer");
      formular.elements.frage.focus();
    });
    let offen = "";
    try { offen = sessionStorage.getItem(LAGER + "-offen"); } catch (e) { /* egal */ }
    if (offen) { fenster.hidden = false; knopf.setAttribute("aria-expanded", "true"); alles(); }
  }

  document.addEventListener("DOMContentLoaded", function () {
    const w = document.getElementById("chat-hilfe");
    if (w) richteEin(w);
  });
})();
