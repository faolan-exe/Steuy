"""Weiterleitungen aus Anfragen führen nie auf fremde Server."""

import pytest

from app.web.ziel import ist_sicherer_pfad, sicherer_pfad
from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORT


@pytest.mark.parametrize(
    "ziel",
    ["/", "/rechnungen", "/rechnungen/12?ansicht=offen#zahlungen", "/belege/neu?art=ausgabe&x=%20"],
)
def test_pfade_der_app_sind_erlaubt(ziel):
    assert ist_sicherer_pfad(ziel)


@pytest.mark.parametrize(
    "ziel",
    [
        None,
        "",
        "rechnungen",
        "https://boese.example",
        "//boese.example",
        "/\\boese.example",
        "/\t/boese.example/x",
        "/\n/boese.example",
        "/\r/boese.example",
        "/ /boese.example",
        "/\x00/boese.example",
        "/\u00a0/boese.example",
        "/\u2028/boese.example",
        "javascript:alert(1)",
        "/" + "a" * 3000,
    ],
)
def test_fremde_und_getarnte_ziele_sind_verboten(ziel):
    assert not ist_sicherer_pfad(ziel)
    assert sicherer_pfad(ziel, "/start") == "/start"


@pytest.mark.parametrize("ziel", ["/%09/boese.example/x", "/%0a/boese.example", "//boese.example"])
def test_anmeldung_leitet_nicht_auf_fremde_seite(app, admin, ziel):
    """Tab und Zeilenumbruch entfernt der Browser: Aus „/<Tab>/x“ würde „//x“."""
    client = app.test_client()
    antwort = client.post(
        f"/anmelden?next={ziel}", data={"email": ADMIN_EMAIL, "passwort": ADMIN_PASSWORT}
    )
    assert antwort.status_code == 302
    assert "boese.example" not in antwort.headers["Location"]
    assert antwort.headers["Location"] in ("/", "http://localhost/")


def test_anmeldung_leitet_auf_gewuenschte_seite(app, admin):
    client = app.test_client()
    antwort = client.post(
        "/anmelden?next=/rechnungen", data={"email": ADMIN_EMAIL, "passwort": ADMIN_PASSWORT}
    )
    assert antwort.headers["Location"].endswith("/rechnungen")
