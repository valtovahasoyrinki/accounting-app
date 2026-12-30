"""SQLite-tietokanta: taulut, suojaukset ja oletusasetukset.

Rahasummat tallennetaan tekstinä ("45.90") ja luetaan Decimal-tyyppinä, jotta
pyöristysvirheitä ei synny. Hyväksyttyä tositetta suojaavat tietokannan triggerit:
sitä ei voi poistaa eikä muuttaa, vain mitätöidä.
"""

import contextlib
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from app.asetukset import tietokanta_polku

SKEEMAN_VERSIO = 9

SKEEMA = """
CREATE TABLE IF NOT EXISTS tositteet (
    id INTEGER PRIMARY KEY,
    vuosi INTEGER,
    tositenumero INTEGER,
    pvm TEXT NOT NULL,
    tyyppi TEXT NOT NULL CHECK (tyyppi IN ('myynti', 'osto', 'muu')),
    vastapuoli TEXT NOT NULL,
    kuvaus TEXT NOT NULL DEFAULT '',
    kululaji TEXT NOT NULL,
    maksupvm TEXT,
    laskunumero TEXT,
    erapaiva TEXT,
    hyvitettava_laskunumero TEXT,
    tiedosto TEXT,
    lahde TEXT NOT NULL CHECK (lahde IN ('ai', 'käsin', 'tuonti')),
    tila TEXT NOT NULL CHECK (tila IN ('luonnos', 'hyväksytty', 'mitätöity')),
    hyvaksytty_aika TEXT,
    mitatoity_aika TEXT,
    mitatoinnin_syy TEXT,
    korvaa_tosite_id INTEGER REFERENCES tositteet (id),
    luotu_aika TEXT NOT NULL,
    -- Versio 7: aiemmasta palvelusta tuodun tositteen tunniste. Sama tosite tuodaan vain kerran.
    tuonti_tunniste TEXT,
    UNIQUE (vuosi, tositenumero),
    CHECK (tila = 'luonnos' OR (vuosi IS NOT NULL AND tositenumero IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS tosite_rivit (
    id INTEGER PRIMARY KEY,
    tosite_id INTEGER NOT NULL REFERENCES tositteet (id),
    kuvaus TEXT NOT NULL DEFAULT '',
    veroton TEXT NOT NULL,
    alv_prosentti TEXT NOT NULL,
    alv_euro TEXT NOT NULL,
    verollinen TEXT NOT NULL,
    liiketoiminta_osuus INTEGER NOT NULL DEFAULT 100
        CHECK (liiketoiminta_osuus BETWEEN 0 AND 100)
);

CREATE TABLE IF NOT EXISTS km_matkat (
    id INTEGER PRIMARY KEY,
    pvm TEXT NOT NULL,
    lahto TEXT NOT NULL,
    kohde TEXT NOT NULL,
    km TEXT NOT NULL,
    tarkoitus TEXT NOT NULL,
    ajoneuvo TEXT NOT NULL DEFAULT '',
    luotu_aika TEXT NOT NULL,
    -- Versio 6: vero.fi:n ajopäiväkirjan valinnaiset tiedot. km on aina koko matka.
    meno_paluu INTEGER NOT NULL DEFAULT 0,
    lahto_aika TEXT,
    paluu_aika TEXT,
    mittari_alku INTEGER,
    mittari_loppu INTEGER
);

-- Versio 8: päivärahat. Enintään yksi merkintä päivää kohden: kokopäiväraha tai
-- osapäiväraha. Valto päättää itse, täyttyvätkö ehdot; euromäärä tulee vuoden asetuksesta.
CREATE TABLE IF NOT EXISTS paivarahat (
    pvm TEXT PRIMARY KEY,
    laji TEXT NOT NULL CHECK (laji IN ('koko', 'osa')),
    luotu_aika TEXT NOT NULL,
    -- Versio 9: matkan kuvaus päivälle, jolla ei ole autoajoja (esim. junamatka).
    selite TEXT NOT NULL DEFAULT ''
);

-- vuosi = 0: asetus, joka ei riipu vuodesta. arvo on JSONia.
CREATE TABLE IF NOT EXISTS asetukset (
    avain TEXT NOT NULL,
    vuosi INTEGER NOT NULL DEFAULT 0,
    arvo TEXT NOT NULL,
    PRIMARY KEY (avain, vuosi)
);

CREATE INDEX IF NOT EXISTS tosite_rivit_tosite ON tosite_rivit (tosite_id);
CREATE UNIQUE INDEX IF NOT EXISTS tositteet_tuonti_tunniste ON tositteet (tuonti_tunniste)
    WHERE tuonti_tunniste IS NOT NULL;

-- Saapuneet-kansion tiedostot ja Clauden luenta. Ehdotus ei ole kirjanpitoa: tosite syntyy
-- vasta, kun Valto hyväksyy sen (ehdoton sääntö 1). Tiedosto tunnistetaan tarkisteesta
-- (sha256), joten sama kuitti ei tule käsittelyyn kahdesti.
CREATE TABLE IF NOT EXISTS saapuneet (
    id INTEGER PRIMARY KEY,
    tiedostonimi TEXT NOT NULL,
    tarkiste TEXT NOT NULL UNIQUE,
    tila TEXT NOT NULL
        CHECK (tila IN ('odottaa', 'luettu', 'epäonnistui', 'hyväksytty', 'hylätty')),
    ehdotus TEXT,
    virhe TEXT,
    malli TEXT,
    syote_tokenit INTEGER,
    tuloste_tokenit INTEGER,
    tosite_id INTEGER REFERENCES tositteet (id),
    arkistopolku TEXT,
    luotu_aika TEXT NOT NULL,
    luettu_aika TEXT,
    kasitelty_aika TEXT
);

-- Hyväksyttyä tai mitätöityä tositetta ei poisteta (ehdoton sääntö 3).
CREATE TRIGGER IF NOT EXISTS tosite_ei_poistoa
BEFORE DELETE ON tositteet WHEN OLD.tila <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksyttyä tositetta ei voi poistaa. Mitätöi se.');
END;

-- Kerran annettu tositenumero ei muutu eikä vapaudu uudelleenkäyttöön.
CREATE TRIGGER IF NOT EXISTS tositenumero_pysyva
BEFORE UPDATE OF vuosi, tositenumero ON tositteet
WHEN OLD.tositenumero IS NOT NULL
    AND (NEW.tositenumero IS NOT OLD.tositenumero OR NEW.vuosi IS NOT OLD.vuosi)
BEGIN
    SELECT RAISE(ABORT, 'Tositenumeroa ei voi muuttaa.');
END;

-- Hyväksytyn tositteen sisältö on lukittu. Virhe korjataan mitätöimällä.
CREATE TRIGGER IF NOT EXISTS tosite_lukittu
BEFORE UPDATE OF pvm, tyyppi, vastapuoli, kuvaus, kululaji, laskunumero, erapaiva,
    hyvitettava_laskunumero, tiedosto, lahde, tuonti_tunniste
ON tositteet WHEN OLD.tila <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksyttyä tositetta ei voi muuttaa. Mitätöi se ja tee uusi.');
END;

-- Maksupäivän saa merkitä hyväksyttyyn tositteeseen kerran (maksamaton → maksettu).
CREATE TRIGGER IF NOT EXISTS maksupvm_kerran
BEFORE UPDATE OF maksupvm ON tositteet
WHEN OLD.tila <> 'luonnos' AND OLD.maksupvm IS NOT NULL
    AND NEW.maksupvm IS NOT OLD.maksupvm
BEGIN
    SELECT RAISE(ABORT, 'Maksupäivä on jo merkitty. Mitätöi tosite ja tee uusi.');
END;

-- Tila etenee vain eteenpäin: luonnos → hyväksytty → mitätöity.
CREATE TRIGGER IF NOT EXISTS tila_eteenpain
BEFORE UPDATE OF tila ON tositteet
WHEN (OLD.tila = 'mitätöity' AND NEW.tila <> 'mitätöity')
    OR (OLD.tila = 'hyväksytty' AND NEW.tila = 'luonnos')
BEGIN
    SELECT RAISE(ABORT, 'Tositteen tilaa ei voi palauttaa.');
END;

CREATE TRIGGER IF NOT EXISTS rivit_lukittu_lisays
BEFORE INSERT ON tosite_rivit
WHEN (SELECT tila FROM tositteet WHERE id = NEW.tosite_id) <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksytyn tositteen rivejä ei voi muuttaa.');
END;

CREATE TRIGGER IF NOT EXISTS rivit_lukittu_muutos
BEFORE UPDATE ON tosite_rivit
WHEN (SELECT tila FROM tositteet WHERE id = OLD.tosite_id) <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksytyn tositteen rivejä ei voi muuttaa.');
END;

-- Riviä ei voi siirtää toiseen tositteeseen (esim. luonnokselta hyväksytylle).
CREATE TRIGGER IF NOT EXISTS rivit_ei_siirtoa
BEFORE UPDATE OF tosite_id ON tosite_rivit
WHEN NEW.tosite_id IS NOT OLD.tosite_id
BEGIN
    SELECT RAISE(ABORT, 'Riviä ei voi siirtää toiseen tositteeseen.');
END;

-- Jäljitettävyys: luonti- ja hyväksymisaika eivät muutu hyväksynnän jälkeen.
CREATE TRIGGER IF NOT EXISTS aikaleimat_lukittu
BEFORE UPDATE OF luotu_aika, hyvaksytty_aika ON tositteet
WHEN OLD.tila <> 'luonnos'
    AND (NEW.luotu_aika IS NOT OLD.luotu_aika OR NEW.hyvaksytty_aika IS NOT OLD.hyvaksytty_aika)
BEGIN
    SELECT RAISE(ABORT, 'Tositteen aikaleimoja ei voi muuttaa.');
END;

-- Mitätöinnin aika ja syy kirjataan kerran.
CREATE TRIGGER IF NOT EXISTS mitatointi_lukittu
BEFORE UPDATE OF mitatoity_aika, mitatoinnin_syy ON tositteet
WHEN OLD.tila = 'mitätöity'
    AND (NEW.mitatoity_aika IS NOT OLD.mitatoity_aika
         OR NEW.mitatoinnin_syy IS NOT OLD.mitatoinnin_syy)
BEGIN
    SELECT RAISE(ABORT, 'Mitätöinnin tietoja ei voi muuttaa.');
END;

-- Tieto siitä, minkä mitätöidyn tositteen tämä korvaa, on osa hyväksyttyä tositetta.
CREATE TRIGGER IF NOT EXISTS korvaavuus_lukittu
BEFORE UPDATE OF korvaa_tosite_id ON tositteet
WHEN OLD.tila <> 'luonnos' AND NEW.korvaa_tosite_id IS NOT OLD.korvaa_tosite_id
BEGIN
    SELECT RAISE(ABORT, 'Hyväksyttyä tositetta ei voi muuttaa. Mitätöi se ja tee uusi.');
END;

CREATE TRIGGER IF NOT EXISTS rivit_lukittu_poisto
BEFORE DELETE ON tosite_rivit
WHEN (SELECT tila FROM tositteet WHERE id = OLD.tosite_id) <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksytyn tositteen rivejä ei voi muuttaa.');
END;
"""

# Versio 9: lukitun vuoden ajot, päivärahat ja luvut määräävät vuosiasetukset eivät muutu,
# vaikka tietokantaan kirjoitettaisiin suoraan. Lukitut vuodet ovat JSON-listana asetuksissa.
LUKITUT = (
    "(SELECT value FROM json_each("
    "(SELECT arvo FROM asetukset WHERE avain = 'lukitut_vuodet' AND vuosi = 0)))"
)
VIIMEINEN_LUKITTU = (
    "(SELECT COALESCE(MAX(value), 0) FROM json_each("
    "(SELECT arvo FROM asetukset WHERE avain = 'lukitut_vuodet' AND vuosi = 0)))"
)
# Vuosiasetus jäätyy, kun sen vuosi tai jokin myöhempi vuosi lukitaan: myöhempi vuosi voi periä
# arvonsa aiemmalta vuodelta. Auton mittarilukemat eivät periydy, joten ne jäätyvät vain
# lukitulle vuodelle itselleen.
PERIYTYVAT = "('alv_kannat', 'alv_verokausi', 'km_korvaus', 'paivarahat')"


def _jaatynyt(rivi: str) -> str:
    return (
        f"(({rivi}.avain IN {PERIYTYVAT} AND {rivi}.vuosi <= {VIIMEINEN_LUKITTU})"
        f" OR ({rivi}.avain = 'auton_mittarilukemat' AND {rivi}.vuosi IN {LUKITUT}))"
    )


SKEEMA += f"""
CREATE TRIGGER IF NOT EXISTS km_lukittu_lisays
BEFORE INSERT ON km_matkat
WHEN CAST(substr(NEW.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
BEGIN
    SELECT RAISE(ABORT, 'Vuosi on lukittu.');
END;

CREATE TRIGGER IF NOT EXISTS km_lukittu_muutos
BEFORE UPDATE ON km_matkat
WHEN CAST(substr(OLD.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
    OR CAST(substr(NEW.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
BEGIN
    SELECT RAISE(ABORT, 'Vuosi on lukittu.');
END;

CREATE TRIGGER IF NOT EXISTS km_lukittu_poisto
BEFORE DELETE ON km_matkat
WHEN CAST(substr(OLD.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
BEGIN
    SELECT RAISE(ABORT, 'Vuosi on lukittu.');
END;

CREATE TRIGGER IF NOT EXISTS paivaraha_lukittu_lisays
BEFORE INSERT ON paivarahat
WHEN CAST(substr(NEW.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
BEGIN
    SELECT RAISE(ABORT, 'Vuosi on lukittu.');
END;

CREATE TRIGGER IF NOT EXISTS paivaraha_lukittu_muutos
BEFORE UPDATE ON paivarahat
WHEN CAST(substr(OLD.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
    OR CAST(substr(NEW.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
BEGIN
    SELECT RAISE(ABORT, 'Vuosi on lukittu.');
END;

CREATE TRIGGER IF NOT EXISTS paivaraha_lukittu_poisto
BEFORE DELETE ON paivarahat
WHEN CAST(substr(OLD.pvm, 1, 4) AS INTEGER) IN {LUKITUT}
BEGIN
    SELECT RAISE(ABORT, 'Vuosi on lukittu.');
END;

CREATE TRIGGER IF NOT EXISTS asetus_lukittu_lisays
BEFORE INSERT ON asetukset
WHEN {_jaatynyt("NEW")}
BEGIN
    SELECT RAISE(ABORT, 'Lukitun vuoden asetusta ei voi muuttaa.');
END;

CREATE TRIGGER IF NOT EXISTS asetus_lukittu_muutos
BEFORE UPDATE ON asetukset
WHEN {_jaatynyt("OLD")} OR {_jaatynyt("NEW")}
BEGIN
    SELECT RAISE(ABORT, 'Lukitun vuoden asetusta ei voi muuttaa.');
END;

CREATE TRIGGER IF NOT EXISTS asetus_lukittu_poisto
BEFORE DELETE ON asetukset
WHEN {_jaatynyt("OLD")}
BEGIN
    SELECT RAISE(ABORT, 'Lukitun vuoden asetusta ei voi muuttaa.');
END;
"""

# Kululajit ryhmitellään veroilmoituksen riveille raportissa (vaihe 5).
# alv_vahennys = saako ostojen ALV:n vähentää.
# Tositteeseen tallentuu kululajin nimi, joten olemassa olevaa kululajia ei saa nimetä uudelleen
# eikä poistaa, eikä sen alv_vahennys-lippua saa muuttaa. Uusia lajeja saa lisätä.
# tyyppi: tulo (myynti), meno (osto) tai muu (ei tulo eikä meno, esim. oma raha yritykseen).
# Henkilöauton ALV ei ole vähennettävissä, ellei auto ole lähes yksinomaan liiketoiminnassa.
KAANNETTY_LAJI = "Rakentamispalvelun myynti (käännetty ALV)"
OLETUSKULULAJIT = [
    {"nimi": "Myyntitulot", "tyyppi": "tulo", "alv_vahennys": False},
    {"nimi": "Muut tulot", "tyyppi": "tulo", "alv_vahennys": False},
    # Rakentamispalvelun myynti rakennusalan yritykselle: ostaja maksaa ALV:n (AVL 8 c §).
    # Lasku on ALV 0 %, ja myynti ilmoitetaan ALV-ilmoituksen omassa kohdassa.
    {"nimi": KAANNETTY_LAJI, "tyyppi": "tulo", "alv_vahennys": False},
    {"nimi": "Aine- ja tarvikeostot", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Ostopalvelut ja alihankinta", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Työkalut ja pienhankinnat", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Työvaatteet ja suojavarusteet", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Puhelin ja ohjelmistot", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Vuokrat", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Matkakulut", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Henkilöauton kulut", "tyyppi": "meno", "alv_vahennys": False},
    {"nimi": "Markkinointi ja mainonta", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Koulutus ja ammattikirjallisuus", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Kirjanpito ja hallinto", "tyyppi": "meno", "alv_vahennys": True},
    # ALV:ttomia palveluita.
    {"nimi": "Pankki- ja vakuutusmaksut", "tyyppi": "meno", "alv_vahennys": False},
    {"nimi": "YEL-maksut", "tyyppi": "meno", "alv_vahennys": False},
    # Kone tai kalusto, jonka käyttöaika on enintään 3 vuotta (esim. tietokone): vähennetään
    # kokonaan hankintavuonna (EVL 33 §).
    {"nimi": "Lyhytikäinen kalusto", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Edustuskulut", "tyyppi": "meno", "alv_vahennys": False},
    {"nimi": "Muut kulut", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Oma raha yritykseen", "tyyppi": "muu", "alv_vahennys": False},
    {"nimi": "Yksityisotto", "tyyppi": "muu", "alv_vahennys": False},
]

# Arvot: skill kirjanpito-saannot (tarkistettu 23.10.2026). Vuoden 2025 kannat tarvitaan
# kuiteille, jotka on päivätty 2025 mutta maksettu 2026 (ALV-kanta määräytyy toimitushetkestä).
OLETUSASETUKSET: list[tuple[str, int, object]] = [
    ("kululajit", 0, OLETUSKULULAJIT),
    ("alv_kannat", 2025, ["25.5", "14", "10", "0"]),
    ("alv_kannat", 2026, ["25.5", "13.5", "10", "0"]),
    # ALV-verokausi on vuosikohtainen: kuukausi tai vuosi.
    ("alv_verokausi", 2025, "kuukausi"),
    ("alv_verokausi", 2026, "kuukausi"),
    ("alv_verokausi", 2027, "vuosi"),
    # Palkansaajan verovapaa kilometrikorvaus = yksityisauton lisävähennyksen yläraja €/km
    # (vero.fi, ammatinharjoittajan veroilmoituksen ohje, tarkistettu 26.10.2026).
    ("km_korvaus", 2025, "0.59"),
    ("km_korvaus", 2026, "0.55"),
    ("lukitut_vuodet", 0, []),
    ("paivarahat", 2026, {"kokopaiva": "54", "osapaiva": "25"}),
]


def yhdista(polku: Path | None = None) -> sqlite3.Connection:
    """Avaa tietokannan ja luo taulut tarvittaessa."""
    polku = polku or tietokanta_polku()
    polku.parent.mkdir(parents=True, exist_ok=True)
    # Jokainen pyyntö saa oman yhteyden, mutta FastAPI voi avata ja käyttää sitä eri säikeissä.
    yhteys = sqlite3.connect(polku, isolation_level=None, check_same_thread=False)
    yhteys.row_factory = sqlite3.Row
    yhteys.execute("PRAGMA foreign_keys = ON")
    alusta(yhteys)
    return yhteys


def alusta(yhteys: sqlite3.Connection) -> None:
    versio = yhteys.execute("PRAGMA user_version").fetchone()[0]
    if versio < SKEEMAN_VERSIO:
        uudet_sarakkeet = [
            ("tositteet", "korvaa_tosite_id", "INTEGER REFERENCES tositteet (id)"),  # v2 → 3
            ("tositteet", "erapaiva", "TEXT"),  # v4 → 5: myyntilaskut
            ("tositteet", "hyvitettava_laskunumero", "TEXT"),
            ("km_matkat", "meno_paluu", "INTEGER NOT NULL DEFAULT 0"),  # v5 → 6: ajopäiväkirja
            ("km_matkat", "lahto_aika", "TEXT"),
            ("km_matkat", "paluu_aika", "TEXT"),
            ("km_matkat", "mittari_alku", "INTEGER"),
            ("km_matkat", "mittari_loppu", "INTEGER"),
            ("tositteet", "tuonti_tunniste", "TEXT"),  # v6 → 7: tuonti
            ("paivarahat", "selite", "TEXT NOT NULL DEFAULT ''"),  # v8 → 9
        ]
        for taulu, nimi, maarittely in uudet_sarakkeet:
            sarakkeet = {r["name"] for r in yhteys.execute(f"PRAGMA table_info({taulu})")}
            if sarakkeet and nimi not in sarakkeet:
                yhteys.execute(f"ALTER TABLE {taulu} ADD COLUMN {nimi} {maarittely}")
        # Lukitusliipaisimet luodaan uudelleen, jotta ne kattavat uudet sarakkeet ja ehdot.
        for liipaisin in (
            "tosite_lukittu",
            "asetus_lukittu_lisays",
            "asetus_lukittu_muutos",
            "asetus_lukittu_poisto",
        ):
            yhteys.execute(f"DROP TRIGGER IF EXISTS {liipaisin}")
        yhteys.executescript(SKEEMA)
    # Uudet oletuskululajit lisätään joka avauksella (olemassa olevia ei muuteta).
    _taydenna_kululajit(yhteys)
    # Puuttuvat oletusasetukset lisätään aina; olemassa olevia arvoja ei muuteta.
    # Lukitulle vuodelle ei lisätä mitään (liipaisin estää), eikä se kaada avausta.
    for avain, vuosi, arvo in OLETUSASETUKSET:
        with contextlib.suppress(sqlite3.IntegrityError):
            yhteys.execute(
                """INSERT INTO asetukset (avain, vuosi, arvo) SELECT ?, ?, ?
                   WHERE NOT EXISTS (SELECT 1 FROM asetukset WHERE avain = ? AND vuosi = ?)""",
                (avain, vuosi, json.dumps(arvo, ensure_ascii=False), avain, vuosi),
            )
    yhteys.execute(f"PRAGMA user_version = {SKEEMAN_VERSIO}")


class AsetusPuuttuu(KeyError):
    """Asetusta ei ole tälle eikä millekään aiemmalle vuodelle."""


def _asetusrivi(yhteys: sqlite3.Connection, avain: str, vuosi: int) -> sqlite3.Row | None:
    return yhteys.execute(
        "SELECT vuosi, arvo FROM asetukset WHERE avain = ? AND vuosi <= ? "
        "ORDER BY vuosi DESC LIMIT 1",
        (avain, vuosi),
    ).fetchone()


def _taydenna_kululajit(yhteys: sqlite3.Connection) -> None:
    """Lisää puuttuvat oletuskululajit. Olemassa olevia ei muuteta eikä poisteta."""
    rivi = yhteys.execute(
        "SELECT arvo FROM asetukset WHERE avain = 'kululajit' AND vuosi = 0"
    ).fetchone()
    if rivi is None:
        return
    nykyiset = {k["nimi"]: k for k in json.loads(rivi["arvo"])}
    oletusnimet = {k["nimi"] for k in OLETUSKULULAJIT}
    uudet = [nykyiset.get(k["nimi"], k) for k in OLETUSKULULAJIT]
    uudet += [k for nimi, k in nykyiset.items() if nimi not in oletusnimet]
    if len(uudet) == len(nykyiset):
        return  # kaikki oletuslajit ovat jo mukana
    yhteys.execute(
        "UPDATE asetukset SET arvo = ? WHERE avain = 'kululajit' AND vuosi = 0",
        (json.dumps(uudet, ensure_ascii=False),),
    )


def lukitut_vuodet(yhteys: sqlite3.Connection) -> set[int]:
    return set(hae_asetus(yhteys, "lukitut_vuodet"))


def lukitse_vuosi(yhteys: sqlite3.Connection, vuosi: int) -> None:
    """Lukitsee tilikauden: sille ei voi enää kirjata, maksaa eikä mitätöidä tositteita.
    Samalla vuoden ajot, päivärahat ja vuosiasetukset jäätyvät (liipaisimet, skeema v9), joten
    lukitun vuoden km-korvaus ja päivärahat eivät muutu, vaikka asetuksia muutettaisiin."""
    vuodet = sorted(lukitut_vuodet(yhteys) | {vuosi})
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES ('lukitut_vuodet', 0, ?)",
        (json.dumps(vuodet),),
    )


def hae_asetus(yhteys: sqlite3.Connection, avain: str, vuosi: int = 0) -> object:
    """Vuosikohtainen asetus. Jos vuodelle ei ole omaa arvoa, käytetään lähintä aiempaa vuotta.
    Myöhemmän vuoden arvoja ei koskaan käytetä aiemmalle vuodelle."""
    rivi = _asetusrivi(yhteys, avain, vuosi)
    if rivi is None:
        raise AsetusPuuttuu(f"Asetus {avain} puuttuu vuodelta {vuosi}.")
    return json.loads(rivi["arvo"])


def onko_vuoden_oma(yhteys: sqlite3.Connection, avain: str, vuosi: int) -> bool:
    """True, jos vuodella on oma tarkistettu arvo (ei peritty edelliseltä vuodelta)."""
    rivi = _asetusrivi(yhteys, avain, vuosi)
    return rivi is not None and rivi["vuosi"] == vuosi


def alv_kannat(yhteys: sqlite3.Connection, vuosi: int) -> list[Decimal]:
    return [Decimal(k) for k in hae_asetus(yhteys, "alv_kannat", vuosi)]


def kululajit(yhteys: sqlite3.Connection) -> list[dict]:
    return hae_asetus(yhteys, "kululajit")


def kululaji(yhteys: sqlite3.Connection, nimi: str) -> dict:
    """Kululaji nimellä. Tuntematon nimi on virhe, ei hiljainen oletus."""
    for laji in kululajit(yhteys):
        if laji["nimi"] == nimi:
            return laji
    raise AsetusPuuttuu(f"Kululajia {nimi} ei löydy asetuksista.")
