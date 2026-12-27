"""Der Webserver vor steuy (scripts/webserver-einrichten.sh), geprüft mit einem echten nginx.

Ohne installiertes nginx werden die Tests übersprungen. In der CI ist es installiert.
"""

import http.client
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

WURZEL = Path(__file__).parent.parent
SKRIPT = WURZEL / "scripts" / "webserver-einrichten.sh"
NGINX = next(
    (
        p
        for p in (shutil.which("nginx"), "/usr/sbin/nginx", "/opt/homebrew/opt/nginx/bin/nginx")
        if p and Path(p).exists()
    ),
    None,
)
braucht_nginx = pytest.mark.skipif(NGINX is None, reason="nginx ist nicht installiert")

ALT = """# steuy: nginx leitet an die App im Container weiter (nur lokal auf Port 8000).
server {{
    listen {port} default_server;
    server_name _;

    # Belege hochladen: steuy erlaubt bis zu 100 MB pro Anfrage
    client_max_body_size 100m;

    location / {{
        proxy_pass http://127.0.0.1:{app};
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }}
}}
"""
MIT_CERTBOT = """geo $steuy_netz_intern {{
    default 0;
    10.0.0.0/8 1;
}}
map "$steuy_netz_intern:$http_x_forwarded_proto" $steuy_schema {{
    default $scheme;
    "1:https" https;
}}

server {{
    server_name buchhaltung.example.de;
    client_max_body_size 100m;

    location / {{
        proxy_pass http://127.0.0.1:{app};
        proxy_set_header X-Forwarded-Proto $steuy_schema;
    }}

    listen {port}; # managed by Certbot
}}
server {{
    if ($host = buchhaltung.example.de) {{
        return 301 https://$host$request_uri;
    }} # managed by Certbot

    listen {port2};
    server_name buchhaltung.example.de;
    return 404; # managed by Certbot
}}
"""


def freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Umgebung:
    def __init__(self, ordner: Path):
        self.ordner = ordner
        self.port, self.app = freier_port(), freier_port()
        for name in ("conf.d", "snippets", "sites-available", "sites-enabled", "logs", "tmp"):
            (ordner / name).mkdir()
        (ordner / "sites-enabled" / "steuy").symlink_to(ordner / "sites-available" / "steuy")
        tmp = ordner / "tmp"
        (ordner / "nginx.conf").write_text(
            f"worker_processes 1; pid {ordner}/nginx.pid; error_log {ordner}/logs/error.log;\n"
            "events {}\n"
            # Ohne eigenes Protokoll schriebe ein server-Block ohne Einbindung nach /var/log
            f"http {{ access_log off; client_body_temp_path {tmp}; proxy_temp_path {tmp}; "
            f"fastcgi_temp_path {tmp}; uwsgi_temp_path {tmp}; scgi_temp_path {tmp};\n"
            f"  include {ordner}/conf.d/*.conf; include {ordner}/sites-enabled/*; }}\n"
        )
        self.nginx = ordner / "nginx-test"
        self.nginx.write_text(f'#!/bin/sh\nexec {NGINX} -c {ordner}/nginx.conf -p {ordner} "$@"\n')
        self.nginx.chmod(0o755)

    @property
    def seite(self) -> Path:
        return self.ordner / "sites-available" / "steuy"

    def einrichten(self, skript: Path = SKRIPT) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["sh", str(skript)],
            env={
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "NGINX_ORDNER": str(self.ordner),
                "NGINX_BIN": str(self.nginx),
                "NGINX_NEU_LADEN": "0",
                "NGINX_PROTOKOLL": str(self.ordner / "logs" / "access.log"),
                "STEUY_APP": f"127.0.0.1:{self.app}",
                "STEUY_PORT": str(self.port),
                "ZIEL": str(self.ordner / "ziel"),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )


@pytest.fixture
def umgebung(tmp_path):
    return Umgebung(tmp_path)


class Echo(BaseHTTPRequestHandler):
    """Antwortet mit dem, was nginx an die App weitergibt."""

    def _antwort(self):
        laenge = int(self.headers.get("Content-Length") or 0)
        if laenge:
            self.rfile.read(laenge)
        text = "|".join(
            self.headers.get(k) or "-" for k in ("X-Forwarded-For", "X-Forwarded-Proto")
        ).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    do_GET = do_POST = _antwort

    def log_message(self, *args):
        pass


@pytest.fixture
def laufend(umgebung):
    """Frisch eingerichteter nginx vor einer Echo-App."""
    assert umgebung.einrichten().returncode == 0
    app = ThreadingHTTPServer(("127.0.0.1", umgebung.app), Echo)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    subprocess.run([str(umgebung.nginx)], check=True, timeout=10)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", umgebung.port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield umgebung
    subprocess.run([str(umgebung.nginx), "-s", "stop"], check=False, timeout=10)
    app.shutdown()


def frage(umgebung, pfad="/", methode="GET", kopf=None, inhalt=None) -> tuple[int, str]:
    verbindung = http.client.HTTPConnection("127.0.0.1", umgebung.port, timeout=10)
    try:
        verbindung.request(methode, pfad, body=inhalt, headers=kopf or {})
        antwort = verbindung.getresponse()
        return antwort.status, antwort.read().decode()
    except (BrokenPipeError, ConnectionResetError):
        return 413, ""  # nginx hat die zu große Anfrage abgebrochen
    finally:
        verbindung.close()


# ---------- Einrichten und Umstellen ----------


def test_skript_ist_ausfuehrbar_und_syntaktisch_in_ordnung():
    import os

    assert os.access(SKRIPT, os.X_OK)
    subprocess.run(["sh", "-n", str(SKRIPT)], check=True)


@braucht_nginx
def test_neue_einrichtung(umgebung):
    lauf = umgebung.einrichten()
    assert lauf.returncode == 0, lauf.stderr
    seite = umgebung.seite.read_text()
    assert "include snippets/steuy-app.conf;" in seite and "server_name _;" in seite
    # Zweiter Lauf ändert die eigene Seite nicht (dort stehen später server_name und Zertifikat)
    assert umgebung.einrichten().returncode == 0
    assert umgebung.seite.read_text() == seite


@braucht_nginx
def test_alte_einrichtung_wird_umgestellt(umgebung):
    umgebung.seite.write_text(ALT.format(port=umgebung.port, app=umgebung.app))
    lauf = umgebung.einrichten()
    assert lauf.returncode == 0, lauf.stderr
    seite = umgebung.seite.read_text()
    assert "include snippets/steuy-app.conf;" in seite
    assert "proxy_pass" not in seite and "client_max_body_size" not in seite
    assert f"listen {umgebung.port} default_server;" in seite


@braucht_nginx
def test_einrichtung_mit_certbot_behaelt_name_und_zertifikat(umgebung):
    umgebung.seite.write_text(
        MIT_CERTBOT.format(port=umgebung.port, port2=freier_port(), app=umgebung.app)
    )
    lauf = umgebung.einrichten()
    assert lauf.returncode == 0, lauf.stderr
    seite = umgebung.seite.read_text()
    assert seite.count("include snippets/steuy-app.conf;") == 1
    assert seite.count("server_name buchhaltung.example.de;") == 2
    assert seite.count("managed by Certbot") == 3
    assert "geo $steuy_netz_intern" not in seite and "proxy_pass" not in seite


@braucht_nginx
def test_eigene_einrichtung_bleibt_unberuehrt(umgebung):
    eigen = f"server {{ listen {umgebung.port}; location / {{ proxy_pass http://10.0.0.5:9; }} }}\n"
    umgebung.seite.write_text(eigen)
    lauf = umgebung.einrichten()
    assert lauf.returncode == 3 and "eigene Einrichtung" in lauf.stderr
    assert umgebung.seite.read_text() == eigen
    assert list((umgebung.ordner / "conf.d").iterdir()) == []


@braucht_nginx
def test_fehlerhafte_einstellung_wird_zurueckgenommen(umgebung):
    kaputt = ALT.format(port=umgebung.port, app=umgebung.app).replace(
        "server_name _;", "server_name _;\n    gibt_es_nicht an;"
    )
    umgebung.seite.write_text(kaputt)
    lauf = umgebung.einrichten()
    assert lauf.returncode == 1 and "alte Stand ist wiederhergestellt" in lauf.stderr
    assert umgebung.seite.read_text() == kaputt
    assert list((umgebung.ordner / "conf.d").iterdir()) == []


# ---------- Verhalten ----------


@braucht_nginx
def test_echte_adresse_hinter_proxy_und_keine_faelschung(laufend):
    # Ein Proxy im eigenen Netz (hier 127.0.0.1) meldet den Besucher und HTTPS
    kopf = {"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}
    assert frage(laufend, kopf=kopf) == (200, "198.51.100.7|https")
    # Der Besucher schickt selbst eine Liste mit, der Proxy hängt die echte Adresse an
    kopf = {"X-Forwarded-For": "10.0.0.1, 203.0.113.9, 198.51.100.7"}
    assert frage(laufend, kopf=kopf) == (200, "198.51.100.7|http")
    # Ohne Proxy gilt der Absender
    assert frage(laufend) == (200, "127.0.0.1|http")


@braucht_nginx
def test_angaben_von_ausserhalb_gelten_nicht(umgebung):
    """Kommt die Anfrage nicht aus dem eigenen Netz, zählen X-Forwarded-For und -Proto nicht.
    Nachgestellt, indem 127.0.0.0/8 hier nicht als eigenes Netz gilt."""
    skript = SKRIPT.read_text()
    assert "set_real_ip_from 127.0.0.0/8;" in skript and "    127.0.0.0/8 1;" in skript
    ohne = umgebung.ordner / "skript-ohne-loopback.sh"
    ohne.write_text(
        skript.replace("set_real_ip_from 127.0.0.0/8;\n", "").replace("    127.0.0.0/8 1;\n", "")
    )
    assert umgebung.einrichten(ohne).returncode == 0
    app = ThreadingHTTPServer(("127.0.0.1", umgebung.app), Echo)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    subprocess.run([str(umgebung.nginx)], check=True, timeout=10)
    try:
        time.sleep(0.5)
        kopf = {"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}
        assert frage(umgebung, kopf=kopf) == (200, "127.0.0.1|http")
    finally:
        subprocess.run([str(umgebung.nginx), "-s", "stop"], check=False, timeout=10)
        app.shutdown()


@braucht_nginx
def test_anmeldeversuche_werden_gebremst_je_adresse(laufend):
    codes = [frage(laufend, "/anmelden", "POST", inhalt="a=b")[0] for _ in range(20)]
    assert codes[:10] == [200] * 10 and 429 in codes
    # Seitenaufrufe zählen nicht mit, andere Adressen sind nicht betroffen
    assert frage(laufend, "/anmelden")[0] == 200
    kopf = {"X-Forwarded-For": "198.51.100.8"}
    assert frage(laufend, "/anmelden", "POST", kopf=kopf, inhalt="a=b")[0] == 200
    # Auch die Postleitzahl eines Kundenlinks lässt sich nicht schnell durchprobieren
    kopf = {"X-Forwarded-For": "198.51.100.9"}
    codes = [frage(laufend, "/k/abc", "POST", kopf=kopf, inhalt="plz=1")[0] for _ in range(20)]
    assert 429 in codes


@braucht_nginx
@pytest.mark.parametrize(
    ("pfad", "erwartet"),
    [
        ("/anmelden", 413),
        ("/k/abc/entscheiden", 413),
        ("/rechnungen/12", 413),
        ("/belege/hochladen", 200),
        ("/import/archiv", 200),
        ("/rechnungen/12/zahlungen", 200),
        ("/einstellungen/drucklayout/logo", 200),
    ],
)
def test_grosse_anfragen_nur_auf_upload_seiten(laufend, pfad, erwartet):
    kopf = {"X-Forwarded-For": "198.51.100.20"}
    assert frage(laufend, pfad, "POST", kopf=kopf, inhalt=b"x" * 3_000_000)[0] == erwartet


@braucht_nginx
def test_schluessel_des_kundenlinks_steht_nicht_im_protokoll(laufend):
    frage(laufend, "/k/GeheimerSchluessel42/pdf?herunterladen=1")
    frage(laufend, "/k/GeheimerSchluessel42")
    frage(laufend, "/rechnungen/7")
    time.sleep(0.3)
    protokoll = (laufend.ordner / "logs" / "access.log").read_text()
    assert "GeheimerSchluessel42" not in protokoll
    assert "/k/***/pdf?herunterladen=1" in protokoll and "/rechnungen/7" in protokoll


ZWEI_BLOECKE = """server {{
    listen {port};
    server_name buchhaltung.example.de;
    client_max_body_size 100m;
    location / {{
        proxy_pass http://127.0.0.1:{app};
    }}
}}
server {{
    listen {port2};
    server_name buchhaltung.example.de;
    client_max_body_size 100m;
    location / {{
        proxy_pass http://127.0.0.1:{app};
    }}
}}
"""


@braucht_nginx
def test_zwei_weiterleitende_bloecke_bleiben_unberuehrt(umgebung):
    """Nur einen von zwei Blöcken umzustellen ließe den anderen ohne Schutz und ohne die
    Upload-Größen. Dann lieber nichts ändern und es sagen."""
    eigen = ZWEI_BLOECKE.format(port=umgebung.port, port2=freier_port(), app=umgebung.app)
    umgebung.seite.write_text(eigen)
    lauf = umgebung.einrichten()
    assert lauf.returncode == 3 and "eigene Einrichtung" in lauf.stderr
    assert umgebung.seite.read_text() == eigen
    assert list((umgebung.ordner / "conf.d").iterdir()) == []


@braucht_nginx
def test_fehlschlag_bei_ersteinrichtung_laesst_keine_toten_verknuepfungen(umgebung):
    """Scheitert die erste Einrichtung, ist danach alles wie vorher, auch die Standardseite."""
    (umgebung.ordner / "sites-enabled" / "steuy").unlink()
    standard = umgebung.ordner / "sites-available" / "default"
    standard.write_text(f"server {{ listen {umgebung.port}; return 204; }}\n")
    (umgebung.ordner / "sites-enabled" / "default").symlink_to(standard)
    # Eine fremde Datei macht die Prüfung zum Fehlschlag
    (umgebung.ordner / "conf.d" / "kaputt.conf").write_text("gibt_es_nicht an;\n")
    lauf = umgebung.einrichten()
    assert lauf.returncode == 1
    assert not (umgebung.ordner / "sites-enabled" / "steuy").is_symlink()
    assert (umgebung.ordner / "sites-enabled" / "default").is_symlink()
    assert not umgebung.seite.exists()


@braucht_nginx
def test_vorhandene_einstellung_fuer_den_ganzen_webserver_stoert_nicht(umgebung):
    """Ein Admin hat server_tokens oder real_ip_header schon selbst gesetzt."""
    (umgebung.ordner / "conf.d" / "eigenes.conf").write_text(
        "server_tokens off;\nreal_ip_header X-Real-IP;\nset_real_ip_from 203.0.113.0/24;\n"
    )
    lauf = umgebung.einrichten()
    assert lauf.returncode == 0, lauf.stderr


@braucht_nginx
def test_protokoll_laesst_sich_abschalten_und_bleibt_aus(umgebung):
    import os

    skript = umgebung.ordner / "aus.sh"
    skript.write_text(f'NGINX_PROTOKOLL=off exec sh "{SKRIPT}"\n')
    umgebung_aus = dict(os.environ)
    assert umgebung.einrichten().returncode == 0
    orte = umgebung.ordner / "snippets" / "steuy-app.conf"
    assert "access_log off;" not in orte.read_text()
    orte.write_text(
        orte.read_text().replace(
            next(z for z in orte.read_text().splitlines() if z.startswith("access_log")),
            "access_log off;",
        )
    )
    assert umgebung.einrichten().returncode == 0  # ein späteres Update lässt es aus
    assert "access_log off;" in orte.read_text()
    assert umgebung_aus is not None


@braucht_nginx
def test_ipv6_zaehlt_als_netz_bei_der_bremse(umgebung):
    assert umgebung.einrichten().returncode == 0
    allgemein = (umgebung.ordner / "conf.d" / "steuy.conf").read_text()
    assert "(?<steuy_netz>(?:[0-9a-f]{1,4}:){4})" in allgemein
    assert "limit_req_zone $steuy_absender_post" in allgemein
