"""Luo testitietokannan keksityillä tositteilla. Ei koske oikeaan dataan.

Käyttö:
    .venv/bin/python scripts/testidata.py
    KIRJANPITO_DB=data/testi.db .venv/bin/uvicorn app.main:app --port 8001

Oletuspolku on data/testi.db. Tiedosto luodaan aina alusta.
"""

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

PROJEKTI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJEKTI))

from app import km, tietokanta, tositteet  # noqa: E402
from app.alv import laske_rivi  # noqa: E402
from app.tositteet import UusiTosite  # noqa: E402

OIKEA_KANTA = (PROJEKTI / "data" / "kirjanpito.db").resolve()

D = Decimal


def osto(pvm, vastapuoli, kululaji, rivit, kuvaus="", maksettu=True):
    return UusiTosite(
        pvm=pvm,
        tyyppi="osto",
        vastapuoli=vastapuoli,
        kululaji=kululaji,
        kuvaus=kuvaus,
        maksupvm=pvm if maksettu else None,
        rivit=[laske_rivi(k, D(s), D(a), o) for k, s, a, o in rivit],
    )


def myynti(pvm, laskunumero, summa, maksupvm, erapaiva=None, hyvitettava="", vastapuoli=None):
    return UusiTosite(
        pvm=pvm,
        tyyppi="myynti",
        vastapuoli=vastapuoli or "Malli Energia Oy",
        kululaji="Myyntitulot",
        kuvaus="Hyvitys provisioista" if hyvitettava else "Myyntiprovisiot",
        laskunumero=laskunumero,
        maksupvm=maksupvm,
        erapaiva=erapaiva,
        hyvitettava_laskunumero=hyvitettava,
        rivit=[laske_rivi("Provisiot", D(summa), D("25.5"))],
    )


TOSITTEET = [
    myynti(date(2026, 1, 31), "1001", "1882.50", date(2026, 2, 14)),
    osto(
        date(2026, 2, 3),
        "Bauhaus",
        "Aine- ja tarvikeostot",
        [("Ruuvit ja tulpat", "45.90", "25.5", 100)],
        "Terassin korjaus",
    ),
    osto(
        date(2026, 2, 17),
        "Neste Espoo",
        "Matkakulut",
        [("Polttoaine", "62.40", "25.5", 100), ("Kahvi ja sämpylä", "6.80", "13.5", 100)],
    ),
    myynti(date(2026, 2, 28), "1002", "2480.00", date(2026, 3, 14)),
    osto(
        date(2026, 3, 4),
        "Elisa",
        "Puhelin ja ohjelmistot",
        [("Puhelinliittymä 3/2026", "29.90", "25.5", 50)],
        "Liittymä, puolet yksityiskäyttöä",
    ),
    osto(
        date(2026, 3, 12),
        "Ravintola Savoy",
        "Edustuskulut",
        [("Lounas asiakkaan kanssa", "86.40", "13.5", 100)],
    ),
    osto(
        date(2026, 3, 20),
        "Suomalainen Kirjakauppa",
        "Muut kulut",
        [("Myyntityön kirja", "32.90", "13.5", 100), ("Kauppalehti", "19.90", "10", 100)],
    ),
    myynti(date(2026, 3, 31), "1003", "1255.00", date(2026, 4, 14)),
    osto(
        date(2026, 4, 2),
        "K-Rauta",
        "Aine- ja tarvikeostot",
        [("Maali", "64.90", "25.5", 100)],
        "Kirjattu kahdesti",
    ),
    osto(date(2026, 4, 2), "K-Rauta", "Aine- ja tarvikeostot", [("Maali", "64.90", "25.5", 100)]),
    osto(
        date(2026, 9, 15),
        "Adobe",
        "Puhelin ja ohjelmistot",
        [("Acrobat 9/2026", "23.99", "25.5", 100)],
    ),
    myynti(date(2026, 9, 30), "1004", "3012.00", None, erapaiva=date(2026, 10, 14)),
    osto(
        date(2026, 10, 6),
        "Verkkokauppa.com",
        "Aine- ja tarvikeostot",
        [("Hiiri", "39.90", "25.5", 100)],
        maksettu=False,
    ),
    # Vaihe 3: avoimet myyntilaskut (yksi myöhässä yllä, yksi tuleva) ja hyvityslasku.
    myynti(
        date(2026, 10, 20),
        "1005",
        "1167.15",
        None,
        erapaiva=date(2026, 11, 3),
        vastapuoli="Rakennus Testinen Oy",
    ),
    myynti(
        date(2026, 10, 22), "1006", "-251.00", None, erapaiva=date(2026, 10, 22), hyvitettava="1004"
    ),
]

# Ajot tallennetaan sovelluksen omalla funktiolla (km.lisaa), joten tarkistukset pätevät.
KM_MATKAT = [
    km.Matka(
        date(2026, 2, 17),
        "Espoo",
        "Tampere",
        D("364"),
        "Asiakastapaaminen",
        "Oma auto",
        meno_paluu=True,
        lahto_aika="07:30",
        paluu_aika="16:45",
    ),
    km.Matka(
        date(2026, 5, 8),
        "Espoo",
        "Turku",
        D("164"),
        "Myyntitapahtuma",
        "Oma auto",
        mittari_alku=48210,
        mittari_loppu=48374,
    ),
    km.Matka(
        date(2026, 10, 14),
        "Espoo",
        "Vantaa, Tikkurila",
        D("46"),
        "Asiakaskäynti",
        "Oma auto",
        meno_paluu=True,
    ),
    km.Matka(date(2025, 11, 20), "Espoo", "Lahti", D("212"), "Messut", "Oma auto", meno_paluu=True),
]


def luo(polku: Path) -> None:
    if polku.resolve() == OIKEA_KANTA:
        raise SystemExit("Testidataa ei luoda oikeaan tietokantaan (data/kirjanpito.db).")
    if polku.exists():
        polku.unlink()
    yhteys = tietokanta.yhdista(polku)
    idt = [tositteet.tallenna_hyvaksyttyna(yhteys, t) for t in TOSITTEET]
    tositteet.mitatoi(yhteys, idt[8], "Kirjattu kahdesti", silti=True)
    for matka in KM_MATKAT:
        km.lisaa(yhteys, matka)
    km.tallenna_mittarilukemat(yhteys, 2026, 41250, None)
    yhteys.close()
    print(f"Testitietokanta luotu: {polku} ({len(idt)} tositetta, {len(KM_MATKAT)} km-matkaa)")


if __name__ == "__main__":
    luo(Path(sys.argv[1]) if len(sys.argv) > 1 else PROJEKTI / "data" / "testi.db")
