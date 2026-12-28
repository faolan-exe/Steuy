import re
from datetime import date, timedelta

from flask_wtf import FlaskForm
from flask_wtf.file import FileField
from sqlalchemy import select
from wtforms import (
    BooleanField,
    DateField,
    EmailField,
    FieldList,
    Form,
    FormField,
    IntegerField,
    PasswordField,
    RadioField,
    SelectField,
    StringField,
    TextAreaField,
)
from wtforms.validators import (
    AnyOf,
    DataRequired,
    Email,
    EqualTo,
    InputRequired,
    Length,
    NumberRange,
    Optional,
    Regexp,
    ValidationError,
)
from wtforms.widgets import PasswordInput

from app.domain.geld import GeldFormatFehler, euro_zu_cent
from app.domain.passwort import MINDESTLAENGE, schwaches_passwort
from app.domain.rollen import ROLLEN_NAMEN
from app.domain.stammdaten import EINHEITEN
from app.domain.zahlung import ZAHLUNGSARTEN
from app.extensions import db

PFLICHT = "Pflichtfeld"
EMAIL = "Bitte eine gültige E-Mail-Adresse eingeben."


def passwortfeld(label, validators, autocomplete="new-password", behalten=True):
    """Passwortfeld mit Hinweis für Passwortmanager (autocomplete). Bei einem Fehler in einem
    anderen Feld bleibt die Eingabe stehen, statt dass man sie neu tippen muss. Die Seite
    wird nie zwischengespeichert (Cache-Control: no-store, siehe app/web/sicherheit.py)."""
    return PasswordField(
        label,
        validators,
        widget=PasswordInput(hide_value=not behalten),
        render_kw={"autocomplete": autocomplete},
    )


def _ohne_leerzeichen(wert):
    return wert.strip() if isinstance(wert, str) else wert


OHNE_LEERZEICHEN = [_ohne_leerzeichen]


def pruefe_steuernummer(form, feld):
    text = feld.data or ""
    ziffern = re.sub(r"\D", "", text)
    if re.search(r"[^\d/\s-]", text) or not 10 <= len(ziffern) <= 13:
        raise ValidationError(
            "Bitte nur Ziffern, Schrägstriche und Bindestriche, 10 bis 13 Ziffern."
        )


def starkes_passwort(*kontextfelder: str):
    """Prüft Häufigkeit und Bezug zu Name oder E-Mail (Felder des Formulars, sonst der Nutzer)."""

    def pruefe(form, feld):
        persoenlich = [getattr(form, name).data for name in kontextfelder if hasattr(form, name)]
        if not persoenlich:
            from flask_login import current_user

            if current_user.is_authenticated:
                persoenlich = [current_user.email, current_user.name]
        grund = schwaches_passwort(feld.data or "", tuple(persoenlich))
        if grund:
            raise ValidationError(grund)

    return pruefe


class FirmendatenFormular(FlaskForm):
    name = StringField("Name des Gewerbes", [DataRequired(PFLICHT), Length(max=200)])
    inhaber = StringField("Inhaber", [DataRequired(PFLICHT), Length(max=200)])
    strasse = StringField("Straße und Hausnummer", [DataRequired(PFLICHT), Length(max=200)])
    plz = StringField(
        "PLZ",
        [DataRequired(PFLICHT), Regexp(r"^\d{5}$", message="Bitte fünfstellige Postleitzahl.")],
    )
    ort = StringField("Ort", [DataRequired(PFLICHT), Length(max=100)])
    email = EmailField(
        "E-Mail", [DataRequired(PFLICHT), Email(EMAIL), Length(max=254)], filters=OHNE_LEERZEICHEN
    )
    telefon = StringField("Telefon", [Optional(), Length(max=50)])
    steuernummer = StringField("Steuernummer", [Optional(), Length(max=30), pruefe_steuernummer])
    ust_idnr = StringField(
        "USt-IdNr.",
        [
            Optional(),
            Regexp(r"^DE\d{9}$", message="Format: DE und 9 Ziffern, z. B. DE123456789."),
        ],
    )


KLEINUNTERNEHMER = (
    "steuy ist nur für Kleinunternehmer nach § 19 UStG gedacht, "
    "die als Einzelunternehmen oder Freiberufler arbeiten."
)


class EinrichtungFormular(FirmendatenFormular):
    einzelunternehmen = BooleanField("Ich arbeite als Einzelunternehmer oder Freiberufler.")
    umsatz_passt = BooleanField(
        "Mein Umsatz im letzten Jahr lag unter der Grenze oder ich habe dieses Jahr gegründet."
    )
    erfahrung = RadioField(
        "Wie fit bist du in Buchhaltung?",
        choices=[
            ("anfaenger", "Kompletter Anfänger"),
            ("erfahren", "Bereits mal gemacht"),
            ("experte", "Experte"),
        ],
        default="anfaenger",
    )
    kennt_steuy = RadioField(
        "Hast du schon mit steuy gearbeitet?",
        choices=[("nein", "Nein, ich bin neu hier"), ("ja", "Ja")],
        default="nein",
    )
    admin_name = StringField("Dein Name", [DataRequired(PFLICHT), Length(max=200)])
    admin_email = EmailField(
        "E-Mail für die Anmeldung",
        [DataRequired(PFLICHT), Email(EMAIL), Length(max=254)],
        filters=OHNE_LEERZEICHEN,
        render_kw={"autocomplete": "username"},
    )
    passwort = passwortfeld(
        "Passwort",
        [
            DataRequired(PFLICHT),
            Length(min=MINDESTLAENGE, message=f"Bitte mindestens {MINDESTLAENGE} Zeichen."),
            starkes_passwort("admin_email", "admin_name", "inhaber", "name"),
        ],
    )
    passwort_wiederholen = passwortfeld(
        "Passwort wiederholen",
        [
            DataRequired(PFLICHT),
            EqualTo("passwort", message="Die Passwörter stimmen nicht überein."),
        ],
    )

    def validate_einzelunternehmen(self, feld):
        if not feld.data:
            raise ValidationError(KLEINUNTERNEHMER)

    def validate_umsatz_passt(self, feld):
        if not feld.data:
            raise ValidationError(KLEINUNTERNEHMER)


class CodeFormular(FlaskForm):
    code = StringField(
        "Code aus der App oder Wiederherstellungscode",
        [DataRequired(PFLICHT), Length(max=20)],
        filters=OHNE_LEERZEICHEN,
    )


class PasswortBestaetigenFormular(FlaskForm):
    passwort = passwortfeld(
        "Dein Passwort", [DataRequired(PFLICHT)], autocomplete="current-password"
    )


class PasswortAendernFormular(FlaskForm):
    alt = passwortfeld(
        "Bisheriges Passwort", [DataRequired(PFLICHT)], autocomplete="current-password"
    )
    neu = passwortfeld(
        "Neues Passwort",
        [
            DataRequired(PFLICHT),
            Length(min=MINDESTLAENGE, message=f"Bitte mindestens {MINDESTLAENGE} Zeichen."),
            starkes_passwort(),
        ],
    )
    wiederholen = passwortfeld(
        "Neues Passwort wiederholen",
        [DataRequired(PFLICHT), EqualTo("neu", message="Die Passwörter stimmen nicht überein.")],
    )


class AnmeldeFormular(FlaskForm):
    # autocomplete="username"/"current-password": Passwortmanager (z. B. Bitwarden) erkennen
    # die Felder sicher und füllen sie aus.
    email = EmailField(
        "E-Mail",
        [DataRequired(PFLICHT), Length(max=254)],
        filters=OHNE_LEERZEICHEN,
        render_kw={"autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"},
    )
    passwort = passwortfeld(
        "Passwort", [DataRequired(PFLICHT), Length(max=1000)], autocomplete="current-password"
    )


ROLLEN_AUSWAHL = [(rolle.value, name) for rolle, name in ROLLEN_NAMEN.items()]


MAX_TAGE_VORAUS = 30
PASSWORT_LAENGE = Length(min=MINDESTLAENGE, message=f"Bitte mindestens {MINDESTLAENGE} Zeichen.")


class AuswahlFeld(SelectField):
    """Auswahlliste mit deutscher Fehlermeldung."""

    def pre_validate(self, form):
        if self.data not in {wert for wert, *_ in self.iter_choices()}:
            raise ValidationError("Bitte aus der Liste wählen.")


class Datumsfeld(DateField):
    """Datumsfeld mit deutscher Fehlermeldung."""

    def process_formdata(self, valuelist):
        try:
            super().process_formdata(valuelist)
        except ValueError:
            self.data = None
            raise ValueError("Bitte ein gültiges Datum eingeben.") from None


class NutzerAnlegenFormular(FlaskForm):
    name = StringField("Name", [DataRequired(PFLICHT), Length(max=200)])
    email = EmailField(
        "E-Mail", [DataRequired(PFLICHT), Email(EMAIL), Length(max=254)], filters=OHNE_LEERZEICHEN
    )
    rolle = AuswahlFeld("Rolle", choices=ROLLEN_AUSWAHL, default="mitarbeiter")
    passwort = passwortfeld(
        "Erstes Passwort",
        [DataRequired(PFLICHT), PASSWORT_LAENGE, starkes_passwort("email", "name")],
    )
    zugang_bis = Datumsfeld("Zugang bis", [Optional()])

    def validate_zugang_bis(self, feld):
        if feld.data and feld.data < date.today():
            raise ValidationError("Das Datum liegt in der Vergangenheit.")


class NutzerBearbeitenFormular(FlaskForm):
    name = StringField("Name", [DataRequired(PFLICHT), Length(max=200)])
    email = EmailField(
        "E-Mail", [DataRequired(PFLICHT), Email(EMAIL), Length(max=254)], filters=OHNE_LEERZEICHEN
    )
    rolle = AuswahlFeld("Rolle", choices=ROLLEN_AUSWAHL)
    aktiv = BooleanField("Zugang aktiv")
    zugang_bis = Datumsfeld("Zugang bis", [Optional()])
    neues_passwort = passwortfeld(
        "Neues Passwort", [Optional(), PASSWORT_LAENGE, starkes_passwort("email", "name")]
    )


def pruefe_ust_idnr(form, feld):
    wert = (feld.data or "").upper()
    deutsch = re.fullmatch(r"DE\d{9}", wert)
    ausland = not wert.startswith("DE") and re.fullmatch(r"[A-Z]{2}[0-9A-Z+*.]{2,12}", wert)
    if not (deutsch or ausland):
        raise ValidationError("USt-IdNr. bitte mit Länderkürzel, z. B. DE123456789.")


KONTAKTWEGE = [
    ("email", "E-Mail"),
    ("telefon", "Telefon"),
    ("mobil", "Mobil"),
    ("fax", "Fax"),
    ("web", "Webseite"),
    ("social", "Social Media"),
]
AUS = {"autocomplete": "off"}
DEZIMAL = {"inputmode": "decimal"}
NUMMER = "Bitte eine Zahl zwischen 1 und 99999999."


class AnsprechpartnerFormular(Form):
    """Eine Zeile unter „Ansprechpartner“. Ganz leere Zeilen zählen nicht."""

    anrede = StringField("Anrede", [Optional(), Length(max=30)], render_kw=AUS)
    vorname = StringField("Vorname", [Optional(), Length(max=100)], render_kw=AUS)
    nachname = StringField("Nachname", [Optional(), Length(max=100)], render_kw=AUS)
    funktion = StringField("Funktion oder Abteilung", [Optional(), Length(max=100)], render_kw=AUS)
    email = EmailField(
        "E-Mail",
        [Optional(), Email(EMAIL), Length(max=254)],
        filters=OHNE_LEERZEICHEN,
        render_kw=AUS,
    )
    telefon = StringField("Telefon", [Optional(), Length(max=50)], render_kw=AUS)
    auf_beleg = BooleanField("Name auf Belegen in der Anschrift")
    belege_per_mail = BooleanField("Bekommt Belege per E-Mail")

    TEXTE = ("anrede", "vorname", "nachname", "funktion", "email", "telefon")

    @property
    def leer(self) -> bool:
        return not any((self[name].data or "").strip() for name in self.TEXTE)

    def validate(self, extra_validators=None):
        if self.leer:
            return True
        gueltig = super().validate(extra_validators)
        if not any((self[n].data or "").strip() for n in ("vorname", "nachname", "funktion")):
            self.nachname.errors = ["Bitte Name oder Funktion angeben."]
            gueltig = False
        if self.belege_per_mail.data and not self.email.data:
            self.email.errors = ["Für Belege per E-Mail fehlt die Adresse."]
            gueltig = False
        return gueltig


class KontaktwegFormular(Form):
    """Eine Zeile unter „Weitere Kontaktwege“."""

    art = AuswahlFeld("Art", choices=KONTAKTWEGE, default="email")
    wert = StringField("Adresse oder Nummer", [Optional(), Length(max=300)], render_kw=AUS)
    bezeichnung = StringField("Bezeichnung (optional)", [Optional(), Length(max=50)], render_kw=AUS)

    @property
    def leer(self) -> bool:
        return not (self.wert.data or "").strip()

    def validate_wert(self, feld):
        text = (feld.data or "").strip()
        if self.art.data == "email" and text:
            Email(EMAIL)(self, feld)
        elif self.art.data == "web" and text and not re.match(r"https?://", text, re.I):
            # Nur Webadressen werden später anklickbar, nie andere Schemata
            if ":" in text.split("/")[0] or " " in text:
                raise ValidationError("Bitte eine Webadresse angeben, z. B. www.beispiel.de.")
            text = f"https://{text}"
        feld.data = text


def _prozentwert(form, feld):
    from app.domain.rechnung import RabattFehler, rabatt_zu_basispunkten

    try:
        rabatt_zu_basispunkten(feld.data)
    except RabattFehler as fehler:
        raise ValidationError("Bitte eine Zahl zwischen 0 und 100, z. B. 2 oder 2,5.") from fehler


class KontaktFormular(FlaskForm):
    art = RadioField("Art", choices=[("firma", "Firma"), ("person", "Person")], default="firma")
    firmenname = StringField("Firmenname", [Length(max=200)])
    anrede = StringField("Anrede", [Optional(), Length(max=30)])
    vorname = StringField("Vorname", [Optional(), Length(max=100)])
    nachname = StringField("Nachname", [Length(max=100)])
    typ = AuswahlFeld(
        "Typ",
        choices=[("kunde", "Kunde"), ("lieferant", "Lieferant"), ("beides", "Kunde und Lieferant")],
        default="kunde",
    )
    adresszusatz = StringField("Adresszusatz", [Optional(), Length(max=200)])
    strasse = StringField(
        "Straße und Hausnummer", [Optional(), Length(max=200)], description="kontakt"
    )
    plz = StringField("PLZ", [Optional(), Length(max=10)])
    ort = StringField("Ort", [Optional(), Length(max=100)])
    land = StringField("Land", [DataRequired(PFLICHT), Length(max=100)], default="Deutschland")
    email = EmailField(
        "E-Mail",
        [Optional(), Email(EMAIL), Length(max=254)],
        filters=OHNE_LEERZEICHEN,
        description="kontakt",
    )
    telefon = StringField("Telefon", [Optional(), Length(max=50)], description="kontakt")
    leitweg_id = StringField(
        "Leitweg-ID (nur bei Behörden)", [Optional(), Length(max=46)], description="kontakt"
    )
    steuernummer = StringField("Steuernummer", [Optional(), Length(max=30)], description="kontakt")
    ust_idnr = StringField(
        "USt-IdNr.", [Optional(), pruefe_ust_idnr], filters=OHNE_LEERZEICHEN, description="kontakt"
    )
    notiz = TextAreaField("Notiz (intern)", [Optional()])
    mahnsperre = BooleanField("Mahnsperre: Diesen Kontakt nie mahnen")
    kundennummer = IntegerField("Kunden-Nr.", [Optional(), NumberRange(1, 99_999_999, NUMMER)])
    lieferantennummer = IntegerField(
        "Lieferanten-Nr.", [Optional(), NumberRange(1, 99_999_999, NUMMER)]
    )
    kundennummer_extern = StringField(
        "Deine Kundennummer dort", [Optional(), Length(max=50)], description="kontakt"
    )
    ansprechpartner = FieldList(FormField(AnsprechpartnerFormular), min_entries=1, max_entries=50)
    kontaktwege = FieldList(FormField(KontaktwegFormular), min_entries=1, max_entries=50)
    liefer_name = StringField("Name (falls abweichend)", [Optional(), Length(max=200)])
    liefer_zusatz = StringField("Adresszusatz", [Optional(), Length(max=200)])
    liefer_strasse = StringField("Straße und Hausnummer", [Optional(), Length(max=200)])
    liefer_plz = StringField("PLZ", [Optional(), Length(max=10)])
    liefer_ort = StringField("Ort", [Optional(), Length(max=100)])
    liefer_land = StringField("Land", [Optional(), Length(max=100)])
    rabatt = StringField(
        "Rabatt in %", [Optional(), _prozentwert], description="kontakt", render_kw=DEZIMAL
    )
    zahlungsziel_tage = IntegerField(
        "Zahlungsziel in Tagen",
        [Optional(), NumberRange(0, 365, "Bitte Tage zwischen 0 und 365 angeben.")],
        description="kontakt",
    )
    skonto_prozent = StringField("Skonto in %", [Optional(), _prozentwert], render_kw=DEZIMAL)
    skonto_tage = IntegerField(
        "Skonto bei Zahlung innerhalb von … Tagen",
        [Optional(), NumberRange(1, 365, "Bitte Tage zwischen 1 und 365 angeben.")],
    )
    lieferbedingung = StringField(
        "Lieferbedingungen", [Optional(), Length(max=300)], description="kontakt"
    )
    kontoinhaber = StringField("Kontoinhaber", [Optional(), Length(max=200)])
    iban = StringField("IBAN", [Optional(), Length(max=42)])
    bic = StringField(
        "BIC",
        [Optional(), Regexp(r"^[A-Za-z0-9]{8}([A-Za-z0-9]{3})?$", message="8 oder 11 Zeichen.")],
        filters=OHNE_LEERZEICHEN,
    )
    gln = StringField("GLN", [Optional(), Length(max=20)], description="kontakt")
    tag_liste = StringField("Tags", [Optional(), Length(max=500)], description="kontakt")

    # Bereiche hinter „+ …“ und die Felder darin (kontakt_teile.html)
    BEREICHE = {
        "ansprechpartner": ("ansprechpartner",),
        "kontaktwege": ("kontaktwege",),
        "lieferadresse": (
            "liefer_name",
            "liefer_zusatz",
            "liefer_strasse",
            "liefer_plz",
            "liefer_ort",
            "liefer_land",
        ),
        "steuer": ("steuernummer", "ust_idnr"),
        "erechnung": ("leitweg_id", "gln"),
        "konditionen": (
            "rabatt",
            "zahlungsziel_tage",
            "skonto_prozent",
            "skonto_tage",
            "lieferbedingung",
        ),
        "bank": ("kontoinhaber", "iban", "bic"),
        "tags": ("tag_liste",),
        "notiz": ("notiz",),
    }

    @classmethod
    def fuer(cls, kontakt, **werte):
        """Formular zum Bearbeiten, mit den gespeicherten Werten vorbelegt."""
        from app.domain.skonto import prozent_text

        formular = cls(
            obj=kontakt,
            rabatt=prozent_text(kontakt.rabatt_bp) if kontakt.rabatt_bp else "",
            skonto_prozent=prozent_text(kontakt.skonto_bp) if kontakt.skonto_bp else "",
            tag_liste=", ".join(kontakt.tags),
            **werte,
        )
        formular.kontakt = kontakt
        return formular

    kontakt = None

    def leere_zeile(self, name: str) -> Form:
        """Vorlage für eine neue Zeile, den Zähler __I__ ersetzt kontaktformular.js."""
        klasse = {"ansprechpartner": AnsprechpartnerFormular, "kontaktwege": KontaktwegFormular}
        return klasse[name](formdata=None, prefix=f"{name}-__I__-")

    def offen(self, bereich: str) -> bool:
        """Bereich aufgeklappt zeigen: Es steht etwas darin, oder es ist etwas falsch."""
        for name in self.BEREICHE[bereich]:
            feld = self[name]
            if feld.errors:
                return True
            if isinstance(feld, FieldList):
                if any(not zeile.form.leer for zeile in feld):
                    return True
            elif feld.data not in (None, ""):
                return True
        return False

    @property
    def daten(self) -> dict:
        """Eingaben in der Form, die lege_kontakt_an() und aendere_kontakt() erwarten."""
        from app.domain.rechnung import rabatt_zu_basispunkten

        daten = dict(self.data)
        for name in ("ansprechpartner", "kontaktwege"):
            daten[name] = [zeile.form.data for zeile in self[name] if not zeile.form.leer]
        daten["rabatt_bp"] = rabatt_zu_basispunkten(daten.pop("rabatt")) or None
        daten["skonto_bp"] = rabatt_zu_basispunkten(daten.pop("skonto_prozent")) or None
        tags: dict[str, str] = {}
        for tag in (daten.pop("tag_liste") or "").split(","):
            tag = " ".join(tag.split())
            if tag:
                tags.setdefault(tag.casefold(), tag)
        daten["tags"] = list(tags.values())
        return daten

    def _nummer_frei(self, feld):
        from app.models import Kontakt

        bisher = getattr(self.kontakt, feld.name) if self.kontakt else None
        if feld.data is None or feld.data == bisher:
            return
        if self.kontakt and feld.name == "kundennummer" and self.kontakt.portal_konto_seit:
            raise ValidationError(
                "Der Kunde hat ein Kundenkonto im Portal, die Nummer bleibt deshalb fest."
            )
        vergeben = db.session.execute(
            select(Kontakt).where(getattr(Kontakt, feld.name) == feld.data)
        ).scalar_one_or_none()
        if vergeben:
            raise ValidationError(f"Die Nummer hat schon {vergeben.name}.")

    def validate_kundennummer(self, feld):
        self._nummer_frei(feld)

    def validate_lieferantennummer(self, feld):
        self._nummer_frei(feld)

    def validate_iban(self, feld):
        from app.domain.iban import IbanFehler, pruefe_iban

        try:
            feld.data = pruefe_iban(feld.data)
        except IbanFehler as fehler:
            raise ValidationError(str(fehler)) from fehler

    def validate_bic(self, feld):
        feld.data = feld.data.upper()

    def validate_gln(self, feld):
        from app.domain.gln import GlnFehler, pruefe_gln

        try:
            feld.data = pruefe_gln(feld.data)
        except GlnFehler as fehler:
            raise ValidationError(str(fehler)) from fehler

    def validate_tag_liste(self, feld):
        if any(len(" ".join(tag.split())) > 40 for tag in feld.data.split(",")):
            raise ValidationError("Ein Tag hat höchstens 40 Zeichen. Mehrere mit Komma trennen.")

    def validate_ansprechpartner(self, feld):
        if sum(1 for z in feld if not z.form.leer and z.form.belege_per_mail.data) > 1:
            raise ValidationError("Die Belege per E-Mail kann nur ein Ansprechpartner bekommen.")

    def validate(self, extra_validators=None):
        gueltig = super().validate(extra_validators)
        if self.skonto_prozent and not (self.skonto_prozent.errors or self.skonto_tage.errors):
            gueltig = self._pruefe_skonto() and gueltig
        return gueltig

    def _pruefe_skonto(self) -> bool:
        from app.domain.rechnung import rabatt_zu_basispunkten
        from app.domain.skonto import SkontoUngueltig, pruefe_skonto
        from app.services.einrichtung import aktuelles_gewerbe

        ziel = self.zahlungsziel_tage.data
        if ziel is None:
            ziel = aktuelles_gewerbe().zahlungsziel_tage
        try:
            pruefe_skonto(
                rabatt_zu_basispunkten(self.skonto_prozent.data), self.skonto_tage.data, ziel
            )
        except SkontoUngueltig as fehler:
            self[fehler.feld].errors = [str(fehler)]
            return False
        return True

    def validate_firmenname(self, feld):
        if self.art.data == "firma" and not (feld.data or "").strip():
            raise ValidationError("Firmenname fehlt.")

    def validate_leitweg_id(self, feld):
        from app.domain.leitweg import leitweg_fehler, sieht_aus_wie_leitweg_id

        text = (feld.data or "").strip()
        if text and sieht_aus_wie_leitweg_id(text):
            fehler = leitweg_fehler(text)
            if fehler:
                raise ValidationError(fehler)
            feld.data = text.upper()

    def validate_nachname(self, feld):
        if self.art.data == "person" and not (feld.data or "").strip():
            raise ValidationError("Nachname fehlt.")

    def validate_plz(self, feld):
        deutschland = (self.land.data or "").strip().lower() in {"deutschland", "de"}
        if deutschland and feld.data and not re.fullmatch(r"\d{5}", feld.data.strip()):
            raise ValidationError("Bitte fünfstellige Postleitzahl.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Kundenanschrift, nicht die eigene: Der Browser soll sie nicht zum Speichern anbieten
        for name in (
            "firmenname",
            "anrede",
            "vorname",
            "nachname",
            "adresszusatz",
            "strasse",
            "plz",
            "ort",
            "land",
            "email",
            "telefon",
            "liefer_name",
            "liefer_zusatz",
            "liefer_strasse",
            "liefer_plz",
            "liefer_ort",
            "liefer_land",
            "kontoinhaber",
            "iban",
            "bic",
            "tag_liste",
        ):
            feld = getattr(self, name, None)
            if feld is not None:
                feld.render_kw = {**(feld.render_kw or {}), "autocomplete": "off"}


class KontaktSchnellFormular(KontaktFormular):
    """Nur die Grunddaten, für die Spalte neben der Liste. Alles andere bleibt unverändert."""

    art = typ = anrede = adresszusatz = land = leitweg_id = None
    steuernummer = ust_idnr = mahnsperre = None
    kundennummer = lieferantennummer = kundennummer_extern = None
    ansprechpartner = kontaktwege = gln = tag_liste = None
    liefer_name = liefer_zusatz = liefer_strasse = liefer_plz = liefer_ort = liefer_land = None
    rabatt = zahlungsziel_tage = skonto_prozent = skonto_tage = lieferbedingung = None
    kontoinhaber = iban = bic = None

    def __init__(self, kontakt):
        self.kontakt = kontakt
        super().__init__(obj=kontakt)

    def validate_firmenname(self, feld):
        if self.kontakt.art == "firma" and not (feld.data or "").strip():
            raise ValidationError("Firmenname fehlt.")

    def validate_nachname(self, feld):
        if self.kontakt.art == "person" and not (feld.data or "").strip():
            raise ValidationError("Nachname fehlt.")

    def validate_plz(self, feld):
        deutsch = self.kontakt.land == "Deutschland"
        if deutsch and feld.data and not re.fullmatch(r"\d{5}", feld.data.strip()):
            raise ValidationError("Bitte fünfstellige Postleitzahl.")


class KundeFensterFormular(KontaktFormular):
    """Neuer Kunde aus einem Beleg heraus. Den Typ und die Mahnsperre gibt es nur am Kontakt."""

    typ = mahnsperre = kundennummer = lieferantennummer = kundennummer_extern = None


class ArtikelFormular(FlaskForm):
    typ = RadioField(
        "Typ", choices=[("produkt", "Produkt"), ("service", "Service")], default="produkt"
    )
    bezeichnung = StringField("Bezeichnung", [DataRequired(PFLICHT), Length(max=200)])
    beschreibung = TextAreaField("Beschreibung", [Optional()])
    artikelnummer = StringField("Artikelnummer", [Optional(), Length(max=50)])
    gtin = StringField(
        "GTIN/EAN",
        [Optional(), Regexp(r"^(\d{8}|\d{12,14})$", message="GTIN hat 8, 12, 13 oder 14 Ziffern.")],
        filters=OHNE_LEERZEICHEN,
    )
    einheit = AuswahlFeld("Einheit", choices=[(e, e) for e in EINHEITEN], default="Stück")
    preis = StringField("Preis", [DataRequired(PFLICHT)])
    notiz = TextAreaField("Notiz (intern)", [Optional()])

    preis_cent: int | None = None

    def validate_preis(self, feld):
        try:
            self.preis_cent = euro_zu_cent(feld.data)
        except GeldFormatFehler as fehler:
            raise ValidationError(str(fehler).split(":")[0] + ".") from fehler


class ArtikelSchnellFormular(ArtikelFormular):
    """Nur die Grunddaten, für die Spalte neben der Liste. Alles andere bleibt unverändert."""

    typ = artikelnummer = gtin = notiz = None


def pruefe_iban_feld(form, feld):
    from app.domain.iban import IbanFehler, pruefe_iban

    try:
        feld.data = pruefe_iban(feld.data)
    except IbanFehler as fehler:
        raise ValidationError(str(fehler)) from fehler


def pruefe_hinweis_19(form, feld):
    if "19" not in (feld.data or ""):
        raise ValidationError("Der Hinweis muss § 19 UStG nennen.")


class RechnungseinstellungenFormular(FlaskForm):
    kontoinhaber = StringField("Kontoinhaber", [Optional(), Length(max=70)])
    iban = StringField("IBAN", [Optional(), pruefe_iban_feld])
    bic = StringField(
        "BIC",
        [
            Optional(),
            Regexp(r"^[A-Za-z0-9]{8}([A-Za-z0-9]{3})?$", message="BIC hat 8 oder 11 Zeichen."),
        ],
        filters=[lambda w: w.strip().upper() if isinstance(w, str) else w],
    )
    bank = StringField("Bank", [Optional(), Length(max=100)])
    praefix = StringField("Präfix", [Optional(), Length(max=20)], default="RE")
    stellen = IntegerField(
        "Stellen", [InputRequired(PFLICHT), NumberRange(1, 8, "Zwischen 1 und 8.")], default=4
    )
    naechste_nummer = IntegerField(
        "Nächste Nummer", [InputRequired(PFLICHT), NumberRange(1, message="Mindestens 1.")]
    )
    zahlungsziel_tage = IntegerField(
        "Zahlungsziel in Tagen",
        [InputRequired(PFLICHT), NumberRange(0, 365, "Zwischen 0 und 365.")],
    )
    angebot_gueltig_tage = IntegerField(
        "Angebote gültig (Tage)",
        [InputRequired(PFLICHT), NumberRange(1, 365, "Zwischen 1 und 365.")],
        default=30,
    )
    hinweis_steuerbefreiung = TextAreaField(
        "Hinweis auf die Steuerbefreiung", [DataRequired(PFLICHT), pruefe_hinweis_19]
    )
    rechnung_einleitung = TextAreaField("Einleitungstext", [Optional()])
    rechnung_nachbemerkung = TextAreaField("Nachbemerkung", [Optional()])
    e_rechnung = BooleanField("E-Rechnung zu jeder Rechnung erzeugen (ZUGFeRD)")
    kundenportal = BooleanField("Link zum Kundenportal in jede E-Mail einfügen")
    kundenportal_plz = BooleanField("Vor dem Öffnen die Postleitzahl des Kunden abfragen")
    oeffentliche_adresse = StringField(
        "Öffentliche Adresse von steuy",
        [
            Optional(),
            Length(max=300),
            Regexp(
                r"^https://[A-Za-z0-9.-]+(:\d+)?(/[^\s]*)?$",
                message="Bitte eine https-Adresse, z. B. https://rechnung.meinefirma.de",
            ),
        ],
        filters=[lambda w: w.strip().rstrip("/") if isinstance(w, str) else w],
    )


class ZahlungFormular(FlaskForm):
    datum = Datumsfeld("Bezahlt am", [InputRequired(PFLICHT)])
    betrag = StringField("Betrag €", [DataRequired(PFLICHT)])
    zahlungsart = AuswahlFeld("Zahlungsart", choices=list(ZAHLUNGSARTEN.items()))
    angekommen = StringField("Tatsächlich angekommen €", [Optional()])
    notiz = StringField("Notiz", [Optional(), Length(max=500)])
    referenz = StringField("Referenz", [Optional(), Length(max=100)])
    nachweis = FileField("Nachweis (optional)")
    skonto = BooleanField("Den Rest als Skonto ausbuchen")

    betrag_cent: int | None = None
    angekommen_cent: int | None = None

    def validate_betrag(self, feld):
        try:
            self.betrag_cent = euro_zu_cent(feld.data)
        except GeldFormatFehler as fehler:
            raise ValidationError("Ungültiger Betrag, z. B. 152,20.") from fehler

    def validate_angekommen(self, feld):
        if not (feld.data or "").strip():
            self.angekommen_cent = None
            return
        try:
            self.angekommen_cent = euro_zu_cent(feld.data)
        except GeldFormatFehler as fehler:
            raise ValidationError("Ungültiger Betrag, z. B. 147,50.") from fehler


class BuchungFormular(FlaskForm):
    art = RadioField(
        "Art", choices=[("ausgabe", "Ausgabe"), ("einnahme", "Einnahme")], default="ausgabe"
    )
    kontakt_id = SelectField("Kontakt", choices=[("", "– kein Kontakt –")], default="")
    partner = StringField("Lieferant / Zahler", [Optional(), Length(max=200)])
    belegdatum = Datumsfeld("Belegdatum", [InputRequired(PFLICHT)])

    def validate_belegdatum(self, feld):
        if feld.data and feld.data > date.today() + timedelta(days=MAX_TAGE_VORAUS):
            raise ValidationError(
                f"Das Belegdatum liegt mehr als {MAX_TAGE_VORAUS} Tage in der Zukunft. "
                "Bitte Jahr und Tag prüfen."
            )

    belegnummer = StringField("Belegnummer", [Optional(), Length(max=60)])
    betrag = StringField("Betrag brutto €", [DataRequired(PFLICHT)])
    kategorie_id = SelectField("Kategorie", choices=[("", "– bitte wählen –")], default="")
    betrieblich_prozent = IntegerField(
        "Betrieblicher Anteil %",
        [InputRequired(PFLICHT), NumberRange(0, 100, "Zwischen 0 und 100.")],
        default=100,
    )
    beschreibung = TextAreaField("Beschreibung", [Optional()])
    bereits_bezahlt = BooleanField("Bereits bezahlt")
    bezahlt_am = Datumsfeld("Bezahlt am", [Optional()])
    zahlungsart = AuswahlFeld("Zahlungsart", choices=list(ZAHLUNGSARTEN.items()))

    betrag_cent: int | None = None

    def validate_betrag(self, feld):
        try:
            self.betrag_cent = euro_zu_cent(feld.data)
        except GeldFormatFehler as fehler:
            raise ValidationError("Ungültiger Betrag, z. B. 49,90.") from fehler
        if self.betrag_cent <= 0:
            raise ValidationError("Der Betrag muss größer als 0 sein.")

    def validate(self, extra_validators=None):
        gueltig = super().validate(extra_validators)
        if self.bereits_bezahlt.data and not self.bezahlt_am.data:
            self.bezahlt_am.errors = [*self.bezahlt_am.errors, "Bitte das Zahlungsdatum angeben."]
            return False
        return gueltig


class BuchungsZahlungFormular(FlaskForm):
    datum = Datumsfeld("Bezahlt am", [InputRequired(PFLICHT)])
    betrag = StringField("Betrag €", [DataRequired(PFLICHT)])
    zahlungsart = AuswahlFeld("Zahlungsart", choices=list(ZAHLUNGSARTEN.items()))
    notiz = StringField("Notiz", [Optional(), Length(max=500)])

    betrag_cent: int | None = None

    def validate_betrag(self, feld):
        try:
            self.betrag_cent = euro_zu_cent(feld.data)
        except GeldFormatFehler as fehler:
            raise ValidationError("Ungültiger Betrag.") from fehler


class WechselExportFormular(FlaskForm):
    kontenrahmen = SelectField(
        "Kontenrahmen",
        choices=[("SKR03", "SKR03"), ("SKR04", "SKR04")],
        default="SKR03",
    )
    beraternummer = IntegerField(
        "Beraternummer",
        default=1001,
        validators=[InputRequired(), NumberRange(1001, 9999999, "Zwischen 1001 und 9999999.")],
    )
    mandantennummer = IntegerField(
        "Mandantennummer",
        default=1,
        validators=[InputRequired(), NumberRange(1, 99999, "Zwischen 1 und 99999.")],
    )


class MailEinstellungenFormular(FlaskForm):
    smtp_server = StringField("SMTP-Server", [Optional(), Length(max=200)])
    smtp_port = IntegerField(
        "Port", [InputRequired(PFLICHT), NumberRange(1, 65535, "Zwischen 1 und 65535.")]
    )
    smtp_verschluesselung = SelectField(
        "Verschlüsselung",
        choices=[
            ("starttls", "STARTTLS (meist Port 587)"),
            ("ssl", "SSL/TLS (meist Port 465)"),
            ("keine", "Keine (nicht empfohlen)"),
        ],
    )
    smtp_benutzer = StringField("Benutzername", [Optional(), Length(max=200)])
    smtp_passwort = PasswordField(
        "Passwort", [Optional(), Length(max=500)], render_kw={"autocomplete": "new-password"}
    )
    mail_absender = EmailField(
        "Absenderadresse", [Optional(), Email("Bitte eine gültige E-Mail-Adresse angeben.")]
    )

    def validate(self, extra_validators=None):
        gueltig = super().validate(extra_validators)
        # Optional() beendet die Prüfung leerer Felder, daher hier statt validate_mail_absender
        if self.smtp_server.data and not self.mail_absender.data:
            self.mail_absender.errors = [
                *self.mail_absender.errors,
                "Bitte die Adresse angeben, von der gesendet wird.",
            ]
            return False
        return gueltig


class SendenFormular(FlaskForm):
    an = EmailField("An", [DataRequired(PFLICHT), Email("Bitte eine gültige E-Mail-Adresse.")])
    kopie_an_mich = BooleanField("Kopie an mich")
    betreff = StringField("Betreff", [DataRequired(PFLICHT), Length(max=200)])
    text = TextAreaField(
        "Nachricht", [DataRequired(PFLICHT), Length(max=10000)], render_kw={"rows": 12}
    )


class ShopFormular(FlaskForm):
    shop_url = StringField("Adresse des Shops", [Optional(), Length(max=300)])
    shop_schluessel = PasswordField(
        "Consumer Key", [Optional(), Length(max=200)], render_kw={"autocomplete": "off"}
    )
    shop_geheimnis = PasswordField(
        "Consumer Secret", [Optional(), Length(max=200)], render_kw={"autocomplete": "new-password"}
    )
    shop_auto_versand = BooleanField(
        "Shop-Rechnungen sofort erstellen und verschicken (Auto-Modus)"
    )


class PortalFormular(FlaskForm):
    portal_adresse = StringField("Adresse des Kundenportals", [Optional(), Length(max=300)])
    portal_schluessel = PasswordField(
        "Kopplungsschlüssel", [Optional(), Length(max=200)], render_kw={"autocomplete": "off"}
    )
    portal_aktiv = BooleanField("Kundenportal einschalten: Links in E-Mails zeigen auf das Portal")
    portal_datenschutz = TextAreaField(
        "Datenschutzhinweis im Portal", [Optional(), Length(max=20000)]
    )
    portal_konten = BooleanField("Kunden dürfen ein Kundenkonto anlegen")
    portal_anfragen = BooleanField("Kunden mit Konto dürfen Angebote anfragen")


class AnlagegutFormular(FlaskForm):
    bezeichnung = StringField("Bezeichnung", [DataRequired(PFLICHT), Length(max=200)])
    art = RadioField(
        "Was ist es?",
        choices=[
            ("computer", "Computer, Laptop, Tablet, Drucker oder anderes Zubehör"),
            ("software", "Software"),
            ("beweglich", "Etwas anderes zum Anfassen (z. B. Möbel, Kamera, Fahrzeug)"),
            ("immateriell", "Etwas anderes Nicht-Greifbares (z. B. Lizenz, Website)"),
        ],
        # Bewusst ohne Vorauswahl: Ein eiliger Klick soll eine Kamera nicht zum Computer machen
        validators=[
            InputRequired("Bitte auswählen, was es ist."),
            AnyOf(["computer", "software", "beweglich", "immateriell"], "Bitte auswählen."),
        ],
        validate_choice=False,
    )
    anschaffungsdatum = Datumsfeld("Angeschafft am", [InputRequired(PFLICHT)])
    nutzungsdauer_jahre = IntegerField(
        "Nutzungsdauer in Jahren",
        [Optional(), NumberRange(1, 50, "Zwischen 1 und 50 Jahren.")],
    )

    def validate(self, extra_validators=None):
        gueltig = super().validate(extra_validators)
        # Optional() beendet die Prüfung leerer Felder, daher hier
        if self.art.data in ("beweglich", "immateriell") and not self.nutzungsdauer_jahre.data:
            self.nutzungsdauer_jahre.errors = [
                *self.nutzungsdauer_jahre.errors,
                "Bitte die Nutzungsdauer angeben.",
            ]
            return False
        return gueltig


class KategorieFormular(FlaskForm):
    name = StringField("Name", [DataRequired(PFLICHT), Length(max=80)])
    vorbild_id = AuswahlFeld("Zählt in der EÜR wie", choices=[("", "– bitte wählen –")])
    beschreibung = StringField("Beschreibung (optional)", [Optional(), Length(max=300)])
