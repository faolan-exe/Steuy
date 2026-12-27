"""Nachgebaute Schnittstelle von Anthropic für die Tests. Das echte SDK spricht mit ihr, damit
auch Aufbau der Anfrage, Fehler und Streaming geprüft sind. Es geht nichts ins Internet."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCHLUESSEL = "sk-ant-api03-nur-fuer-tests-0123456789"

BELEG = {
    "art": "ausgabe",
    "partner": "Muster Baumarkt GmbH",
    "belegnummer": "2026-555",
    "belegdatum": "2026-10-14",
    "betrag": "23.80",
    "waehrung": "EUR",
    "kategorie": "Waren und Material",
    "beschreibung": "Schrauben und Dübel",
    "bezahlt": True,
    "bezahlt_am": "2026-10-14",
    "zahlungsart": "karte",
    "anschaffung": False,
    "hinweis": None,
    "unsicher": [],
}


class KiServer:
    """`antworten`: je Anfrage ein dict (Beleg), Text (Chat) oder (HTTP-Status, Fehlerart)."""

    def __init__(self):
        self.anfragen: list[dict] = []
        self.kopfzeilen: list[dict] = []
        self.antworten: list = []
        self.stop_reason = "end_turn"
        self.chattext = "Testantwort"
        self.pause = 0.0  # Sekunden zwischen den Stücken, zum Ansehen
        self.quellen: list[tuple[str, str]] = []
        aussen = self

        class Behandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status: int, daten: dict):
                roh = json.dumps(daten).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(roh)))
                self.end_headers()
                self.wfile.write(roh)

            def _fehler(self, status: int, art: str):
                fehler = {"type": art, "message": "nachgebaut"}
                self._json(status, {"type": "error", "error": fehler})

            def do_GET(self):
                aussen.kopfzeilen.append(dict(self.headers))
                antwort = aussen.antworten.pop(0) if aussen.antworten else None
                if isinstance(antwort, tuple):
                    return self._fehler(*antwort)
                name = self.path.split("?")[0].rsplit("/", 1)[-1]
                self._json(
                    200,
                    {
                        "type": "model",
                        "id": name,
                        "display_name": "Testmodell",
                        "created_at": "2026-12-01T00:00:00Z",
                    },
                )

            def do_POST(self):
                laenge = int(self.headers["content-length"])
                anfrage = json.loads(self.rfile.read(laenge))
                aussen.anfragen.append(anfrage)
                aussen.kopfzeilen.append(dict(self.headers))
                standard = aussen.chattext if anfrage.get("stream") else BELEG
                antwort = aussen.antworten.pop(0) if aussen.antworten else standard
                if isinstance(antwort, tuple):
                    return self._fehler(*antwort)
                text = antwort if isinstance(antwort, str) else json.dumps(antwort)
                nachricht = {
                    "id": "msg_test",
                    "type": "message",
                    "role": "assistant",
                    "model": anfrage["model"],
                    "content": [{"type": "text", "text": text}],
                    "stop_reason": aussen.stop_reason,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 20},
                }
                if not anfrage.get("stream"):
                    return self._json(200, nachricht)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for ereignis in aussen._ereignisse(nachricht, text):
                    zeilen = f"event: {ereignis['type']}\ndata: {json.dumps(ereignis)}\n\n"
                    self.wfile.write(zeilen.encode())
                    self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Behandler)
        self.adresse = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _ereignisse(self, nachricht: dict, text: str):
        yield {
            "type": "message_start",
            "message": {**nachricht, "content": [], "stop_reason": None},
        }
        block = {"type": "text", "text": ""}
        yield {"type": "content_block_start", "index": 0, "content_block": block}
        for i in range(0, len(text), 12):
            delta = {"type": "text_delta", "text": text[i : i + 12]}
            time.sleep(self.pause)
            yield {"type": "content_block_delta", "index": 0, "delta": delta}
        for adresse, titel in self.quellen:
            zitat = {
                "type": "web_search_result_location",
                "url": adresse,
                "title": titel,
                "encrypted_index": "x",
                "cited_text": "Auszug",
            }
            delta = {"type": "citations_delta", "citation": zitat}
            yield {"type": "content_block_delta", "index": 0, "delta": delta}
        yield {"type": "content_block_stop", "index": 0}
        delta = {"stop_reason": self.stop_reason, "stop_sequence": None}
        yield {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 20}}
        yield {"type": "message_stop"}

    def beende(self):
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    # Zum Ansehen im Browser: steuy mit ANTHROPIC_BASE_URL=http://127.0.0.1:<Port> starten
    import sys

    s = KiServer()
    s.pause = 0.04
    s.chattext = (
        "Eine finalisierte Rechnung kannst du nicht löschen, nur **stornieren**:\n\n"
        "1. Öffne die Rechnung unter [Rechnungen](/rechnungen).\n"
        "2. Klicke auf **Stornieren** und gib einen Grund an.\n"
        "3. steuy erstellt eine Rechnungskorrektur mit eigener Nummer.\n\n"
        "Die alte Rechnung bleibt sichtbar. Das verlangt die GoBD."
    )
    s.quellen = [("https://www.gesetze-im-internet.de/ustg_1980/__14.html", "§ 14 UStG")]
    port = int(sys.argv[1])
    ThreadingHTTPServer(("127.0.0.1", port), s.server.RequestHandlerClass).serve_forever()
