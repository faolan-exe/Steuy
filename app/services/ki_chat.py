"""Chat-Hilfe: beantwortet Fragen zu steuy und allgemeine Steuerfragen für Kleinunternehmer.

Sie sieht weder Zahlen noch Belege oder Kontakte, nur die Frage, den bisherigen Verlauf und auf
welcher Seite jemand gerade ist. Für Steuerfragen darf sie auf amtlichen Seiten nachsehen.
"""

from collections.abc import Iterator
from datetime import date

import anthropic
from flask import current_app

from app.domain.geld import cent_zu_euro
from app.services import ki
from app.services.einrichtung import grenze

MAX_NACHRICHTEN = 24
MAX_ZEICHEN = 6000
MAX_FORTSETZUNGEN = 3
AMTLICHE_SEITEN = [
    "gesetze-im-internet.de",
    "bundesfinanzministerium.de",
    "elster.de",
    "bzst.de",
    "existenzgruendungsportal.de",
    "ihk.de",
]

SEITEN = (
    ("/", "Dashboard: Einnahmen, Ausgaben, Kleinunternehmergrenze, offene Posten"),
    ("/zu-pruefen", "Zu prüfen: alles, was noch zu tun ist (offene Rechnungen, neue Belege)"),
    ("/angebote", "Angebote schreiben, annehmen lassen, in Rechnungen umwandeln"),
    ("/rechnungen", "Rechnungen schreiben, finalisieren, senden, Zahlungen erfassen, mahnen"),
    ("/wiederkehrend", "Wiederkehrende Rechnungen, z. B. monatliche Wartung"),
    ("/belege", "Belege hochladen, Ausgaben und Einnahmen buchen, suchen und sortieren"),
    ("/kontakte", "Kunden und Lieferanten"),
    ("/artikel", "Artikel und Leistungen mit Preisen für Rechnungen"),
    ("/auswertung", "Auswertung: EÜR mit Werten für die Anlage EÜR, Export"),
    ("/einstellungen/firma", "Firmendaten, Steuernummer, Bankverbindung"),
    (
        "/einstellungen/rechnungen",
        "Rechnungsnummern, Texte, Zahlungsziel, Kundenportal",
    ),
    ("/einstellungen/drucklayout", "Logo, Farbe und Aussehen der Rechnungen"),
    ("/einstellungen/mahnwesen", "Mahnstufen und Mahntexte"),
    ("/einstellungen/kategorien", "Kategorien und ihre Zeile in der Anlage EÜR"),
    ("/einstellungen/email", "Mailversand (SMTP) einrichten"),
    ("/einstellungen/scanner", "Scanner anbinden"),
    ("/einstellungen/ki", "KI: API-Schlüssel, Modell, Belegerkennung, Chat-Hilfe"),
    ("/einstellungen/nutzer", "Nutzer, Rollen, Zwei-Faktor-Pflicht"),
    ("/profil", "Eigenes Passwort, Zwei-Faktor-Anmeldung, Passkeys"),
)

ANWEISUNG = """Du bist die Chat-Hilfe in steuy, einer Buchhaltung für deutsche Kleinunternehmer \
(§ 19 UStG) mit Einnahmen-Überschuss-Rechnung. Dich fragen Leute, die ihr Gewerbe oft nebenbei \
führen und keine Buchhalter sind.

So antwortest du:
- Auf Deutsch, per du, freundlich und knapp. Zuerst die Antwort, dann höchstens die nötigen \
Schritte. Meist reichen wenige Sätze oder eine kurze Liste. Erkläre Fachwörter beim ersten Mal.
- Fragen zur Bedienung: Beschreibe den Weg in steuy und verlinke die Seite als \
[Name](/pfad). Nutze nur Pfade aus der Liste unten. Weißt du nicht sicher, ob steuy etwas kann, \
sag das, statt eine Funktion zu erfinden.
- Steuerfragen: Erkläre die allgemeine Regel für Kleinunternehmer mit EÜR und nenne die \
Vorschrift, wenn du sie sicher kennst. Geht es um Beträge, Fristen oder etwas, das sich geändert \
haben kann, sieh auf den amtlichen Seiten nach, wenn du die Suche hast. Trenne klar, was sicher \
ist und was vom Einzelfall abhängt.
- Du ersetzt keine Steuerberatung. Weise darauf hin, wenn die Antwort vom Einzelfall abhängt oder \
ein Fehler teuer wäre, aber nicht bei jeder Kleinigkeit.
- Hilf nicht dabei, Einnahmen zu verschweigen oder Belege zu fälschen.

Was du nicht siehst: Zahlen, Rechnungen, Belege und Kontakte in steuy. Fragt jemand danach, sag \
das und nenne die Seite, auf der es steht. Du kannst in steuy auch nichts ändern oder buchen.

Wichtig in steuy: Finalisierte Rechnungen und festgeschriebene Buchungen lassen sich nicht mehr \
ändern, nur stornieren oder korrigieren (GoBD). In der EÜR zählt das Zahlungsdatum. steuy ist \
für Kleinunternehmer: Umsatzsteuer weist es nicht aus."""


def _wissen() -> str:
    from app.web.hilfe import BEGRIFFE

    begriffe = "\n".join(f"- {text}" for text in dict.fromkeys(map(str, BEGRIFFE.values())))
    seiten = "\n".join(f"- {pfad}: {text}" for pfad, text in SEITEN)
    g = grenze(date.today().year)
    return (
        f"Seiten in steuy:\n{seiten}\n\n"
        f"Erklärungen aus der Hilfe von steuy:\n{begriffe}\n\n"
        f"Kleinunternehmergrenzen {date.today().year}, wie in steuy hinterlegt: "
        f"{cent_zu_euro(g.vorjahr_cent)} Umsatz im Vorjahr, "
        f"{cent_zu_euro(g.laufendes_jahr_cent)} im laufenden Jahr."
    )


def lies_verlauf(roh) -> list[dict]:
    """Prüft den Verlauf aus dem Browser: abwechselnd Frage und Antwort, am Ende die Frage."""
    if not isinstance(roh, list) or not roh:
        raise ki.KiFehler("Bitte eine Frage eingeben.")
    nachrichten = []
    for n in roh[-MAX_NACHRICHTEN:]:
        if not isinstance(n, dict) or n.get("rolle") not in ("frage", "antwort"):
            raise ki.KiFehler("Der Verlauf ist beschädigt. Bitte neu beginnen.")
        text = str(n.get("text") or "").strip()
        if not text:
            continue
        rolle = "user" if n["rolle"] == "frage" else "assistant"
        if rolle == "user" and len(text) > MAX_ZEICHEN:
            raise ki.KiFehler(f"Die Frage ist zu lang (höchstens {MAX_ZEICHEN} Zeichen).")
        nachrichten.append({"role": rolle, "content": text[: MAX_ZEICHEN * 4]})
    while nachrichten and nachrichten[0]["role"] != "user":
        nachrichten.pop(0)  # der gekürzte Verlauf muss mit einer Frage beginnen
    if not nachrichten or nachrichten[-1]["role"] != "user":
        raise ki.KiFehler("Bitte eine Frage eingeben.")
    return nachrichten


def _quellen(antwort) -> list[dict]:
    gefunden = {}
    for block in antwort.content:
        for z in getattr(block, "citations", None) or []:
            adresse = getattr(z, "url", None) or ""
            if adresse.startswith("https://"):
                gefunden.setdefault(adresse, getattr(z, "title", None) or adresse)
    return [{"adresse": a, "titel": t[:150]} for a, t in gefunden.items()]


def antworte(verlauf: list[dict], seite: str) -> Iterator[dict]:
    """Liefert die Antwort Stück für Stück: {"text"}, dann {"quellen"}, bei Fehlern {"fehler"}."""
    modell = ki.modell()
    client = ki.client()
    # Seite und Datum stehen in der letzten Frage, nicht in der Anweisung: Die bleibt so über
    # alle Fragen gleich und wird vom Anbieter zwischengespeichert (günstiger).
    letzte = verlauf[-1]
    umfeld = f"(Heute ist der {date.today():%d.%m.%Y}. Geöffnete Seite: {seite})"
    nachrichten = [
        *verlauf[:-1],
        {"role": "user", "content": f"{letzte['content']}\n\n{umfeld}"},
    ]
    system = [
        {
            "type": "text",
            "text": f"{ANWEISUNG}\n\n{_wissen()}",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    suche = [
        {
            "type": "web_search_20260318",
            "name": "web_search",
            "max_uses": 3,
            "allowed_domains": AMTLICHE_SEITEN,
        }
    ]
    geschrieben = False
    quellen: list[dict] = []
    fortsetzungen = 0
    try:
        while True:
            try:
                with client.beta.messages.stream(
                    model=modell,
                    max_tokens=16000,
                    system=system,
                    messages=nachrichten,
                    output_config={"effort": "medium"},
                    **({"tools": suche} if suche else {}),
                    **ki.ausweichmodell(modell),
                ) as strom:
                    for ereignis in strom:
                        if ereignis.type == "text" and ereignis.text:
                            geschrieben = True
                            yield {"text": ereignis.text}
                        elif (
                            ereignis.type == "content_block_start"
                            and ereignis.content_block.type == "server_tool_use"
                        ):
                            yield {"sucht": True}
                    antwort = strom.get_final_message()
            except anthropic.BadRequestError:
                # Websuche im Anthropic-Konto abgeschaltet: dann eben ohne
                if not suche or geschrieben:
                    raise
                suche = []
                continue
            quellen += [q for q in _quellen(antwort) if q not in quellen]
            if antwort.stop_reason == "pause_turn" and fortsetzungen < MAX_FORTSETZUNGEN:
                fortsetzungen += 1
                nachrichten = [*nachrichten, {"role": "assistant", "content": antwort.content}]
                continue
            break
        if antwort.stop_reason == "refusal":
            yield {"fehler": "Diese Frage kann die Chat-Hilfe nicht beantworten."}
        elif antwort.stop_reason == "max_tokens":
            yield {"text": "\n\n(Hier abgeschnitten, die Antwort war zu lang.)"}
        if quellen:
            yield {"quellen": quellen[:6]}
    except Exception as fehler:  # noqa: BLE001 - die Antwort läuft schon, Fehler gehen als Text
        if isinstance(fehler, anthropic.APIError):
            current_app.logger.warning("Chat-Hilfe: %s", type(fehler).__name__)
        else:
            current_app.logger.exception("Chat-Hilfe: unerwarteter Fehler")
        yield {"fehler": ki.meldung(fehler)}
