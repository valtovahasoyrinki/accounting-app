"""Excel-vienti: vuoden tositteet, rivit, km-ajot, päivärahat, ALV ja veroilmoituksen luvut.

Rahasummat viedään Decimal-arvoina numerosoluiksi (ei tekstinä), jotta Excel osaa laskea
niillä. Päivämäärät viedään päivämääräsoluina.
"""

import io
import sqlite3
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from app import km, raportit, tietokanta, tositteet
from app.alv import vahennettava_alv, vahennettava_kulu
from app.asetukset import vienti_polku
from app.tositteet import TYYPIT

RAHA = "#,##0.00"
KM = "#,##0.0#"  # kilometrit yhdellä tai kahdella desimaalilla
PVM = "d.m.yyyy"
LIHAVA = Font(bold=True)


def _turvallinen(arvo):
    """Tekstistä pois merkit, joita Excel-tiedostossa ei saa olla (ohjausmerkit)."""
    return ILLEGAL_CHARACTERS_RE.sub("", arvo) if isinstance(arvo, str) else arvo


def _lisaa(taulukko, arvot: list) -> None:
    """Lisää rivin niin, että teksti pysyy tekstinä. Kuitista luettu "=HYPERLINK(...)" tai
    muu =-alkuinen teksti olisi muuten Excelissä kaava (kaavainjektio). Vienti ei kirjoita
    yhtään kaavaa, joten jokainen kaava on käyttäjän tekstiä."""
    taulukko.append([_turvallinen(a) for a in arvot])
    for solu in taulukko[taulukko.max_row]:
        if solu.data_type == "f":
            solu.data_type = "s"


def _otsikot(taulukko, otsikot: list[str]) -> None:
    """Lihavoitu otsikkorivi, joka pysyy näkyvissä. Sarakkeet vähintään otsikon levyisiksi."""
    _lisaa(taulukko, otsikot)
    for solu in taulukko[1]:
        solu.font = LIHAVA
        leveys = min(max(len(str(solu.value or "")) + 2, 10), 40)
        taulukko.column_dimensions[solu.column_letter].width = leveys
    taulukko.freeze_panes = "A2"


def _suodatin(taulukko) -> None:
    """Excelin automaattinen suodatin otsikkoriville (tietoalue ilman alaosan yhteenvetoja)."""
    taulukko.auto_filter.ref = taulukko.dimensions


def _muotoile(taulukko, raha: list[int], pvm: list[int], leveydet: dict[int, int]) -> None:
    """Sarakkeiden muodot (1-pohjaiset sarakenumerot) ja leveydet."""
    for rivi in taulukko.iter_rows(min_row=2):
        for solu in rivi:
            if solu.column in raha:
                solu.number_format = RAHA
            elif solu.column in pvm:
                solu.number_format = PVM
    for sarake, leveys in leveydet.items():
        kirjain = get_column_letter(sarake)
        nykyinen = taulukko.column_dimensions[kirjain].width or 0
        taulukko.column_dimensions[kirjain].width = max(leveys, nykyinen)


def _vuoden_tositteet(yhteys: sqlite3.Connection, vuosi: int) -> list[tositteet.Tosite]:
    """Tositteet, joiden päivämäärä tai maksupäivä on vuodella (myös mitätöidyt)."""
    idt = yhteys.execute(
        """SELECT id FROM tositteet WHERE tila <> 'luonnos'
           AND (substr(pvm, 1, 4) = ? OR substr(maksupvm, 1, 4) = ?)
           ORDER BY vuosi, tositenumero""",
        (str(vuosi), str(vuosi)),
    ).fetchall()
    return [tositteet.hae(yhteys, r["id"]) for r in idt]


def _tositteet(kirja: Workbook, lista: list[tositteet.Tosite], vuosi: int) -> None:
    t = kirja.active
    t.title = "Tositteet"
    _otsikot(
        t,
        [
            "Tosite",
            "Päivämäärä",
            "Maksupäivä",
            f"Mukana {vuosi} luvuissa",
            "Tyyppi",
            "Tila",
            "Vastapuoli",
            "Kuvaus",
            "Kululaji",
            "Laskunumero",
            "Eräpäivä",
            "Hyvittää laskun",
            "Veroton",
            "ALV",
            "Verollinen",
            "Lähde",
            "Liite",
            "Mitätöinnin syy",
            "Hyväksytty",
            "Mitätöity",
            "Korvaa tositteen",
        ],
    )
    for tosite in lista:
        summat = tosite.summat
        mukana = _mukana(tosite, vuosi)
        _lisaa(
            t,
            [
                tosite.numero,
                tosite.pvm,
                tosite.maksupvm,
                "kyllä" if mukana else "ei",
                TYYPIT[tosite.tyyppi],
                tosite.tila,
                tosite.vastapuoli,
                tosite.kuvaus,
                tosite.kululaji,
                tosite.laskunumero or None,
                tosite.erapaiva,
                tosite.hyvitettava_laskunumero or None,
                summat.veroton,
                summat.alv,
                summat.verollinen,
                tosite.lahde,
                tosite.tiedosto,
                tosite.mitatoinnin_syy,
                tosite.hyvaksytty_aika,
                tosite.mitatoity_aika,
                tosite.korvaa_numero or None,
            ],
        )
    _muotoile(
        t,
        raha=[13, 14, 15],
        pvm=[2, 3, 11],
        leveydet={1: 10, 2: 12, 3: 12, 4: 12, 7: 28, 8: 32, 9: 26, 17: 40, 18: 28},
    )
    _suodatin(t)


def _mukana(tosite: tositteet.Tosite, vuosi: int) -> bool:
    """Kuuluuko tosite vuoden lukuihin maksuperusteella."""
    return (
        tosite.tila == "hyväksytty"
        and tosite.tyyppi in ("myynti", "osto")
        and tosite.maksupvm is not None
        and tosite.maksupvm.year == vuosi
    )


def _rivit(
    kirja: Workbook, yhteys: sqlite3.Connection, lista: list[tositteet.Tosite], vuosi: int
) -> None:
    t = kirja.create_sheet("Rivit")
    _otsikot(
        t,
        [
            "Tosite",
            "Tila",
            "Maksupäivä",
            f"Mukana {vuosi} luvuissa",
            "Tyyppi",
            "Kululaji",
            "Selite",
            "ALV-kanta %",
            "Veroton",
            "ALV",
            "Verollinen",
            "Liiketoiminnan osuus %",
            "Vähennettävä ALV",
            "Kulu verotuksessa",
        ],
    )
    for tosite in lista:
        try:
            alv_vahennys = tietokanta.kululaji(yhteys, tosite.kululaji)["alv_vahennys"]
        except tietokanta.AsetusPuuttuu:
            alv_vahennys = False
        for rivi in tosite.rivit:
            osto = tosite.tyyppi == "osto"
            _lisaa(
                t,
                [
                    tosite.numero,
                    tosite.tila,
                    tosite.maksupvm,
                    "kyllä" if _mukana(tosite, vuosi) else "ei",
                    TYYPIT[tosite.tyyppi],
                    tosite.kululaji,
                    rivi.kuvaus,
                    rivi.alv_prosentti,
                    rivi.veroton,
                    rivi.alv_euro,
                    rivi.verollinen,
                    rivi.liiketoiminta_osuus,
                    vahennettava_alv(rivi, alv_vahennys) if osto else None,
                    vahennettava_kulu(rivi, alv_vahennys) if osto else None,
                ],
            )
    _muotoile(t, raha=[9, 10, 11, 13, 14], pvm=[3], leveydet={1: 10, 3: 12, 6: 26, 7: 30})
    _suodatin(t)


def _km(kirja: Workbook, yhteys: sqlite3.Connection, vuosi: int) -> None:
    t = kirja.create_sheet("Km-ajot")
    _otsikot(
        t,
        [
            "Päivämäärä",
            "Lähtö",
            "Kohde",
            "Meno-paluu",
            "Km",
            "Tarkoitus",
            "Ajoneuvo",
            "Lähtöaika",
            "Paluuaika",
            "Mittari alussa",
            "Mittari lopussa",
        ],
    )
    ajot = km.yhteenveto(yhteys, vuosi)
    for matka in reversed(ajot.matkat):  # vanhin ensin
        _lisaa(
            t,
            [
                matka.pvm,
                matka.lahto,
                matka.kohde,
                "kyllä" if matka.meno_paluu else "ei",
                matka.km,
                matka.tarkoitus,
                matka.ajoneuvo,
                matka.lahto_aika or None,
                matka.paluu_aika or None,
                matka.mittari_alku,
                matka.mittari_loppu,
            ],
        )
    _suodatin(t)
    _lisaa(t, [])
    _lisaa(t, ["Liikeajot yhteensä", None, None, None, ajot.km])
    _lisaa(t, ["Auton mittarilukema vuoden alussa", None, None, None, ajot.mittari_alku])
    _lisaa(t, ["Auton mittarilukema vuoden lopussa", None, None, None, ajot.mittari_loppu])
    _lisaa(t, ["Auton kaikki ajot", None, None, None, ajot.auton_km])
    for rivi in t.iter_rows(min_row=2):
        rivi[4].number_format = KM
    _muotoile(t, raha=[], pvm=[1], leveydet={1: 12, 2: 20, 3: 26, 6: 34, 7: 14})


def _paivarahat(kirja: Workbook, yhteys: sqlite3.Connection, vuosi: int) -> None:
    t = kirja.create_sheet("Päivärahat")
    _otsikot(t, ["Päivämäärä", "Päiväraha", "Euroa", "Ajot", "Km", "Selite"])
    ajot = km.yhteenveto(yhteys, vuosi)
    hinnat = ajot.paivaraha_hinnat
    for paiva in reversed(ajot.paivat):  # vanhin ensin
        if not paiva.paivaraha:
            continue
        _lisaa(
            t,
            [
                paiva.pvm,
                km.PAIVARAHALAJIT[paiva.paivaraha],
                hinnat[paiva.paivaraha] if hinnat else None,
                len(paiva.matkat),
                paiva.km,
                paiva.selite,
            ],
        )
    _suodatin(t)
    _lisaa(t, [])
    _lisaa(t, ["Päivärahat", ajot.kokopaivat])
    _lisaa(t, ["Osapäivärahat", ajot.osapaivat])
    _lisaa(t, ["Yhteensä", None, ajot.paivarahat_euroa])
    if hinnat is None:
        _lisaa(t, [f"Vuodelle {vuosi} ei ole päivärahojen euromääriä asetuksissa."])
    elif not ajot.paivaraha_hinnat_omalta_vuodelta:
        _lisaa(t, [f"Vuoden {vuosi} euromääriä ei ole asetuksissa: käytetty edellisen vuoden."])
    for rivi in t.iter_rows(min_row=2):
        rivi[4].number_format = KM
    _muotoile(t, raha=[3], pvm=[1], leveydet={1: 14, 2: 16, 3: 12, 6: 48})


def _alv(kirja: Workbook, yhteys: sqlite3.Connection, vuosi: int) -> None:
    t = kirja.create_sheet("ALV")
    kaudet = [raportit.Kausi(vuosi, kk) for kk in range(1, 13)] + [raportit.Kausi(vuosi)]
    raportti_lista = [raportit.alv_raportti(yhteys, k) for k in kaudet]
    kannat = sorted({k for r in raportti_lista for k in r.myynnin_vero}, reverse=True)
    kanta_teksti = [format(k, "f").replace(".", ",") for k in kannat]
    _otsikot(
        t,
        ["Kausi", "Määräpäivä"]
        + [f"Vero kotimaan myynneistä {k} %" for k in kanta_teksti]
        + [f"Veroton myynti {k} %" for k in kanta_teksti]
        + [
            "Vähennettävä vero",
            "Maksettava (+) / palautettava (−)",
            "0-verokannan alainen liikevaihto",
            "Rakentamispalvelun ja metalliromun myynnit (käännetty verovelvollisuus)",
        ],
    )
    ilmoituskausi = raportit.verokausi(yhteys, vuosi)
    for raportti in raportti_lista:
        # Määräpäivä vain kausille, joista oikeasti annetaan ilmoitus.
        kuukausi = raportti.kausi.kuukausi is not None
        ilmoitetaan = kuukausi == (ilmoituskausi == "kuukausi")
        _lisaa(
            t,
            [raportti.kausi.nimi, raportti.kausi.erapaiva if ilmoitetaan else "erittely"]
            + [raportti.myynnin_vero.get(k, 0) for k in kannat]
            + [raportti.myynnin_veroton.get(k, 0) for k in kannat]
            + [
                raportti.vahennettava_vero,
                raportti.maksettava,
                raportti.nollaverokannan_liikevaihto,
                raportti.kaannetty_myynti,
            ],
        )
    t[t.max_row][0].font = LIHAVA
    _muotoile(
        t,
        raha=list(range(3, 3 + 2 * len(kannat) + 3)),
        pvm=[2],
        leveydet={1: 18, 2: 12},
    )
    _lisaa(t, [])
    _lisaa(
        t,
        [
            f"Verokausi {vuosi}: {ilmoituskausi}. Maksuperuste: luvut maksupäivän mukaan. "
            "Määräpäivä siirtyy seuraavaan arkipäivään, jos se on viikonloppu tai pyhä. "
            "Tarkista kenttien nimet OmaVerosta."
        ],
    )


def _veroilmoitus(kirja: Workbook, yhteys: sqlite3.Connection, vuosi: int) -> None:
    t = kirja.create_sheet("Veroilmoitus")
    ilmoitus = raportit.veroilmoitus(yhteys, vuosi)
    _otsikot(t, ["Elinkeinotoiminnan veroilmoitus (5), ilman ALV:tä", "Euroa"])
    _lisaa(t, ["Tuotot"])
    for kohta, summa in ilmoitus.tuotot.items():
        _lisaa(t, [kohta, summa])
    _lisaa(t, ["Kulut"])
    for kohta, summa in ilmoitus.kulut.items():
        _lisaa(t, [kohta, summa])
    _lisaa(t, ["Tulos (ennen lisävähennyksiä ja edustuskulujen puolitusta)", ilmoitus.tulos])
    _lisaa(t, [])
    _lisaa(t, ["Auto (yksityistalouden auto, lisävähennys)"])
    _lisaa(t, ["Kaikki verovuoden kilometrit", ilmoitus.auton_km])
    _lisaa(t, ["Elinkeinotoiminnan ajojen kilometrit", ilmoitus.liikeajojen_km])
    _lisaa(t, ["Kirjanpidossa vähennetyt autokulut", ilmoitus.autokulut])
    _lisaa(t, ["Lisävähennys enintään (arvio, OmaVero laskee)", ilmoitus.lisavahennys_enintaan])
    _lisaa(t, [])
    _lisaa(t, ["Päivärahat (km-päiväkirjasta, eivät sisälly kuluihin)"])
    _lisaa(t, ["Päivärahat (kpl)", ilmoitus.kokopaivarahat])
    _lisaa(t, ["Osapäivärahat (kpl)", ilmoitus.osapaivarahat])
    _lisaa(t, ["Päivärahat yhteensä", ilmoitus.paivarahat_euroa])
    _lisaa(t, [])
    _lisaa(
        t,
        [
            f"Maksamattomia tositteita vuoden {vuosi} päivämäärällä (ei luvuissa)",
            ilmoitus.maksamattomia,
        ],
    )
    _lisaa(t, ["Edustuskulut koko summana: tuloverotuksessa vähennyskelpoista on 50 %."])
    _lisaa(t, [])
    _lisaa(t, ["Erittely: tulolajit"])
    for laji, summa in ilmoitus.tulolajeittain.items():
        _lisaa(t, [laji, summa])
    _lisaa(t, ["Erittely: kululajit"])
    for laji, summa in ilmoitus.menolajeittain.items():
        _lisaa(t, [laji, summa])
    for rivi in t.iter_rows(min_row=2):
        otsikko = rivi[0].value in ("Tuotot", "Kulut")
        if (
            otsikko
            or str(rivi[0].value or "").startswith("Erittely:")
            or (
                isinstance(rivi[0].value, str)
                and rivi[0].value.startswith(("Auto (", "Päivärahat (km"))
            )
        ):
            rivi[0].font = LIHAVA
        if isinstance(rivi[0].value, str) and "kilometrit" in rivi[0].value:
            rivi[1].number_format = KM
        elif isinstance(rivi[0].value, str) and rivi[0].value.endswith("(kpl)"):
            rivi[1].number_format = "0"
        else:
            rivi[1].number_format = RAHA
    t.column_dimensions["A"].width = 58
    t.column_dimensions["B"].width = 16


def tee_excel(yhteys: sqlite3.Connection, vuosi: int) -> bytes:
    """Koko vuoden kirjanpito yhtenä Excel-tiedostona."""
    kirja = Workbook()
    lista = _vuoden_tositteet(yhteys, vuosi)
    _tositteet(kirja, lista, vuosi)
    _rivit(kirja, yhteys, lista, vuosi)
    _km(kirja, yhteys, vuosi)
    _paivarahat(kirja, yhteys, vuosi)
    _alv(kirja, yhteys, vuosi)
    _veroilmoitus(kirja, yhteys, vuosi)
    kirja.properties.title = f"Kirjanpito {vuosi}"
    puskuri = io.BytesIO()
    kirja.save(puskuri)
    return puskuri.getvalue()


def tiedostonimi(vuosi: int) -> str:
    return f"kirjanpito-{vuosi}_ladattu-{date.today().isoformat()}.xlsx"


def tallenna_kopio(sisalto: bytes, vuosi: int) -> Path:
    """Kopio projektin vienti-kansioon (vuodenvaihde-skilli, varmuuskopio vaiheessa 7).
    Sama vuosi ylikirjoitetaan: tiedosto on aina vuoden uusin vienti."""
    kansio = vienti_polku()
    kansio.mkdir(parents=True, exist_ok=True)
    polku = kansio / f"{vuosi}_kirjanpito.xlsx"
    valiaikainen = polku.with_suffix(".kesken")
    valiaikainen.write_bytes(sisalto)
    valiaikainen.replace(polku)
    return polku
