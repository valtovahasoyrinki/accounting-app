"""Tositteiden tallennus, numerointi, mitätöinti ja haku."""

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from app import tietokanta
from app.alv import Rivi, Summat, laske_summat, tarkista_summat, vahennettava_alv, vahennettava_kulu
from app.rahat import NOLLA

TYYPIT = {"osto": "Osto", "myynti": "Myynti", "muu": "Muu"}


@dataclass
class UusiTosite:
    pvm: date
    tyyppi: str
    vastapuoli: str
    kululaji: str
    rivit: list[Rivi]
    kuvaus: str = ""
    maksupvm: date | None = None
    laskunumero: str = ""
    lahde: str = "käsin"
    tiedosto: str | None = None
    korvaa_tosite_id: int | None = None  # mitätöity tosite, jonka tämä korvaa
    # Vain myyntilaskuille: eräpäivä ja hyvityslaskussa sen laskun numero, jonka se hyvittää.
    erapaiva: date | None = None
    hyvitettava_laskunumero: str = ""
    tuonti_tunniste: str | None = None  # tuotu tosite: sama tosite tuodaan vain kerran


@dataclass
class Tosite:
    id: int
    vuosi: int | None
    tositenumero: int | None
    pvm: date
    tyyppi: str
    vastapuoli: str
    kuvaus: str
    kululaji: str
    maksupvm: date | None
    laskunumero: str
    tiedosto: str | None
    lahde: str
    tila: str
    hyvaksytty_aika: str | None
    mitatoity_aika: str | None
    mitatoinnin_syy: str | None
    rivit: list[Rivi] = field(default_factory=list)
    korvaa_tosite_id: int | None = None
    erapaiva: date | None = None
    hyvitettava_laskunumero: str = ""
    # Täytetään hae():ssa: korvattavan ja korvaavan tositteen numerot linkkejä varten.
    korvaa_numero: str = ""
    korvaaja_id: int | None = None
    korvaaja_numero: str = ""
    # Täytetään hae():ssa: hyvitettävä lasku ja tätä laskua hyvittävät laskut.
    hyvitettava_id: int | None = None
    hyvitettava_maksamatta: bool = False  # alkuperäinen lasku on vielä maksamatta
    hyvitykset: list["Tosite"] = field(default_factory=list)

    @property
    def numero(self) -> str:
        """Näytettävä tositenumero, esim. 2026-007."""
        if self.tositenumero is None:
            return ""
        return f"{self.vuosi}-{self.tositenumero:03d}"

    @property
    def summat(self) -> Summat:
        return laske_summat(self.rivit)

    @property
    def maksamatta(self) -> bool:
        return self.maksupvm is None and self.tila != "mitätöity"

    @property
    def on_hyvitys(self) -> bool:
        return self.tyyppi == "myynti" and self.summat.verollinen < 0

    @property
    def avoimet_hyvitykset(self) -> list["Tosite"]:
        """Maksamattomat hyvityslaskut, jotka kuitataan tätä laskua vastaan."""
        return [h for h in self.hyvitykset if h.maksamatta]

    @property
    def avoin_summa(self) -> Decimal:
        """Mitä asiakas vielä maksaa: lasku miinus kuittaamattomat hyvitykset."""
        return self.summat.verollinen + sum(
            (h.summat.verollinen for h in self.avoimet_hyvitykset), NOLLA
        )

    def myohassa_paivia(self, tanaan: date | None = None) -> int:
        """Montako päivää maksamaton myyntilasku on eräpäivän yli (0 = ei myöhässä)."""
        if (
            self.tyyppi != "myynti"
            or not self.maksamatta
            or self.erapaiva is None
            or self.on_hyvitys  # hyvitys on Valton maksettava, ei asiakkaan
            or self.avoin_summa <= 0  # hyvitys kattaa laskun
        ):
            return 0
        return max(0, ((tanaan or date.today()) - self.erapaiva).days)


class TositeVirhe(ValueError):
    """Tositetta ei voi tallentaa. virheet: kenttä → viesti."""

    def __init__(self, virheet: dict[str, str]):
        super().__init__("; ".join(virheet.values()))
        self.virheet = virheet


def _nyt() -> str:
    return datetime.now().isoformat(timespec="seconds")


def tarkista(yhteys: sqlite3.Connection, tosite: UusiTosite) -> dict[str, str]:
    """Tarkistaa tositteen ennen tallennusta. Palauttaa virheet kentittäin."""
    virheet: dict[str, str] = {}
    tanaan = date.today()
    if tosite.tyyppi not in TYYPIT:
        virheet["tyyppi"] = "Valitse tyyppi."
    if tosite.pvm > tanaan:
        virheet["pvm"] = "Päivämäärä on tulevaisuudessa. Tarkista vuosi."
    if tosite.maksupvm is not None and tosite.maksupvm > tanaan:
        virheet["maksupvm"] = "Maksupäivä on tulevaisuudessa. Jätä tyhjäksi, jos ei ole maksettu."
    # Maksuperuste: kirjanpitovuosi on maksupäivän vuosi. Maksamaton tosite ei kuulu
    # minkään vuoden lukuihin, joten sen saa kirjata, vaikka tositteen päivä on lukitulla vuodella.
    lukitut = tietokanta.lukitut_vuodet(yhteys)
    if tosite.maksupvm is not None and tosite.maksupvm.year in lukitut:
        virheet.setdefault(
            "maksupvm", f"Vuosi {tosite.maksupvm.year} on lukittu. Sille ei voi kirjata maksuja."
        )
    if tosite.korvaa_tosite_id is not None:
        korvattava = yhteys.execute(
            "SELECT tila FROM tositteet WHERE id = ?", (tosite.korvaa_tosite_id,)
        ).fetchone()
        jo_korvattu = yhteys.execute(
            "SELECT 1 FROM tositteet WHERE korvaa_tosite_id = ? AND tila <> 'mitätöity'",
            (tosite.korvaa_tosite_id,),
        ).fetchone()
        if korvattava is None or korvattava["tila"] != "mitätöity":
            virheet["korvaa"] = "Korvattavan tositteen pitää olla mitätöity."
        elif jo_korvattu:
            virheet["korvaa"] = "Mitätöidyllä tositteella on jo korvaava tosite."
    if not tosite.vastapuoli.strip():
        virheet["vastapuoli"] = "Kirjoita vastapuoli, esim. kaupan nimi."
    if tosite.tyyppi == "myynti":
        laskunumero = tosite.laskunumero.strip()
        if not laskunumero:
            virheet["laskunumero"] = "Kirjoita laskunumero. Se on myyntilaskussa pakollinen."
        else:
            aiempi = yhteys.execute(
                """SELECT vuosi, tositenumero FROM tositteet WHERE tyyppi = 'myynti'
                   AND laskunumero = ? AND tila <> 'mitätöity'""",
                (laskunumero,),
            ).fetchone()
            if aiempi is not None and aiempi["tositenumero"] is None:
                virheet["laskunumero"] = (
                    f"Laskunumero {laskunumero} on jo hyväksymättömällä tositteella."
                )
            elif aiempi is not None:
                virheet["laskunumero"] = (
                    f"Laskunumero {laskunumero} on jo tositteella "
                    f"{aiempi['vuosi']}-{aiempi['tositenumero']:03d}."
                )
    if tosite.tyyppi == "myynti":
        virheet.update(_tarkista_myyntilasku(tosite))
    lajit = {k["nimi"]: k for k in tietokanta.kululajit(yhteys)}
    laji = lajit.get(tosite.kululaji)
    if laji is None:
        virheet["kululaji"] = "Valitse kululaji."
    elif tosite.tyyppi == "myynti" and laji["tyyppi"] != "tulo":
        virheet["kululaji"] = "Myynnin kululajin pitää olla tulolaji, esim. Myyntitulot."
    elif tosite.tyyppi == "osto" and laji["tyyppi"] != "meno":
        virheet["kululaji"] = "Oston kululajin pitää olla menolaji."
    elif tosite.tyyppi == "muu" and laji["tyyppi"] != "muu":
        virheet["kululaji"] = "Valitse muu-laji, esim. Oma raha yritykseen tai Yksityisotto."
    if tosite.kululaji == tietokanta.KAANNETTY_LAJI and any(
        r.alv_prosentti != 0 for r in tosite.rivit
    ):
        virheet["rivit"] = (
            "Käännetyssä verovelvollisuudessa laskulla ei ole ALV:tä. Valitse ALV-kannaksi 0 %."
        )
    if tosite.tyyppi == "muu" and any(r.alv_prosentti != 0 for r in tosite.rivit):
        virheet["rivit"] = "Muu-tositteessa ei ole ALV:tä. Valitse ALV-kannaksi 0 %."
    if not tosite.rivit:
        virheet["rivit"] = "Lisää vähintään yksi rivi."
    elif any(r.verollinen == 0 for r in tosite.rivit):
        virheet["rivit"] = "Rivin summa ei voi olla 0,00 €. Poista tyhjä rivi."
    else:
        try:
            kannat = tietokanta.alv_kannat(yhteys, tosite.pvm.year)
            kannat += _hyvitettavan_kannat(yhteys, tosite)
        except tietokanta.AsetusPuuttuu:
            virheet["pvm"] = f"Vuoden {tosite.pvm.year} ALV-kantoja ei ole asetuksissa."
        else:
            varoitukset = tarkista_summat(tosite.rivit, sallitut_kannat=kannat)
            if varoitukset:
                virheet["rivit"] = " ".join(varoitukset)
    return virheet


def _tarkista_myyntilasku(tosite: UusiTosite) -> dict[str, str]:
    """Eräpäivä ja hyvityslaskun viittaus. Hyvityslaskun summa on miinusmerkkinen."""
    virheet = {}
    if tosite.erapaiva is not None and tosite.erapaiva < tosite.pvm:
        virheet["erapaiva"] = "Eräpäivä on ennen laskun päivää. Tarkista päivät."
    hyvitettava = tosite.hyvitettava_laskunumero.strip()
    if hyvitettava:
        if tosite.rivit and laske_summat(tosite.rivit).verollinen >= 0:
            virheet["hyvitettava"] = (
                "Hyvityslaskun summa on miinusmerkkinen. Jos tämä on tavallinen lasku, "
                "tyhjennä hyvitettävän laskun numero."
            )
        elif hyvitettava == tosite.laskunumero.strip():
            virheet["hyvitettava"] = "Hyvityslasku ei voi hyvittää itseään."
    return virheet


def huomautukset(tosite: UusiTosite, yhteys: sqlite3.Connection | None = None) -> list[str]:
    """Asiat, jotka ovat mahdollisia mutta harvinaisia. Tallennus vaatii vahvistuksen."""
    viestit = []
    if tosite.tyyppi == "myynti" and tosite.rivit:
        viestit += _hyvityksen_huomautukset(tosite, yhteys)
    if (date.today() - tosite.pvm).days > 365:
        viestit.append("Tositteen päivämäärä on yli vuoden takaa. Tarkista vuosi.")
    if tosite.maksupvm is not None and tosite.maksupvm < tosite.pvm:
        viestit.append(
            "Maksupäivä on ennen tositteen päivää. Se on mahdollista vain ennakkomaksussa."
        )
    if yhteys is not None and tosite.maksupvm is not None and tosite.tyyppi != "muu":
        varoitus = ilmoitetun_kauden_varoitus(yhteys, tosite.maksupvm)
        if varoitus:
            viestit.append(varoitus)
    return viestit


def ilmoitetun_kauden_varoitus(
    yhteys: sqlite3.Connection, maksupvm: date, alku: str = "Maksupäivä osuu"
) -> str:
    """Varoitus, jos maksupäivä osuu ALV-kauteen, jonka ilmoitus on jo annettu (merkitty
    ilmoitetuksi tai määräpäivä mennyt)."""
    from app import raportit  # raportit käyttää tätä moduulia

    kausi = raportit.ilmoitettu_kausi(yhteys, maksupvm)
    if kausi is None:
        return ""
    ilmoitettu = raportit.ilmoitus(yhteys, kausi)
    if ilmoitettu is not None:
        milloin = (
            f"merkitty ilmoitetuksi {ilmoitettu.aika[8:10].lstrip('0')}."
            f"{ilmoitettu.aika[5:7].lstrip('0')}.{ilmoitettu.aika[:4]}"
        )
    else:
        e = kausi.erapaiva
        milloin = f"määräpäivä {e.day}.{e.month}.{e.year}"
    kohde = "kauteen" if alku == "Maksupäivä osuu" else "kaudelle"
    return (
        f"{alku} ALV-{kohde} {kausi.nimi}, jonka ilmoitus on jo annettu ({milloin}). "
        "Kauden luvut muuttuvat: tee oikaisu OmaVerossa."
    )


def _hyvityksen_huomautukset(tosite: UusiTosite, yhteys: sqlite3.Connection | None) -> list[str]:
    hyvitettava = tosite.hyvitettava_laskunumero.strip()
    if laske_summat(tosite.rivit).verollinen >= 0:
        return []
    if not hyvitettava:
        return [
            "Summa on miinusmerkkinen eli tämä on hyvityslasku. Kirjoita sen laskun numero, "
            "jonka se hyvittää (näkyy hyvityslaskussa)."
        ]
    if yhteys is None:
        return []
    alkuperainen = _myyntilasku(yhteys, hyvitettava)
    if alkuperainen is None:
        return [
            f"Laskua {hyvitettava} ei löydy kirjanpidosta. "
            "Se voi olla kirjattu aiemmassa palvelussa. Tarkista numero."
        ]
    lasku = hae(yhteys, alkuperainen["id"])
    hyvitetty = sum((h.summat.verollinen for h in lasku.hyvitykset), NOLLA)
    if lasku.summat.verollinen + hyvitetty + laske_summat(tosite.rivit).verollinen < 0:
        return [
            f"Hyvitykset ovat yhteensä suuremmat kuin lasku {hyvitettava}. Tarkista summa ja "
            "laskunumero."
        ]
    return []


def _hyvitettavan_kannat(yhteys: sqlite3.Connection, tosite: UusiTosite) -> list[Decimal]:
    """Hyvitys oikaisee alkuperäistä myyntiä, joten sen kanta voi olla alkuperäisen laskun
    vuoden kanta (esim. vuoden 2025 laskun 14 % hyvitetään tammikuussa 2026)."""
    if tosite.tyyppi != "myynti" or not tosite.hyvitettava_laskunumero.strip():
        return []
    alkuperainen = _myyntilasku(yhteys, tosite.hyvitettava_laskunumero.strip())
    if alkuperainen is None:
        return []
    return tietokanta.alv_kannat(yhteys, int(alkuperainen["pvm"][:4]))


def _myyntilasku(yhteys: sqlite3.Connection, laskunumero: str) -> sqlite3.Row | None:
    return yhteys.execute(
        """SELECT id, vuosi, tositenumero, pvm, maksupvm FROM tositteet WHERE tyyppi = 'myynti'
           AND laskunumero = ? AND tila = 'hyväksytty' ORDER BY id LIMIT 1""",
        (laskunumero,),
    ).fetchone()


def kaksoiskappaleet(yhteys: sqlite3.Connection, tosite: UusiTosite) -> list["Tosite"]:
    """Voimassa olevat tositteet, joilla on sama vastapuoli, päivä ja loppusumma."""
    summa = laske_summat(tosite.rivit).verollinen
    rivit = yhteys.execute(
        """SELECT id FROM tositteet WHERE tila = 'hyväksytty' AND pvm = ?
           AND lower(vastapuoli) = lower(?)""",
        (tosite.pvm.isoformat(), tosite.vastapuoli.strip()),
    ).fetchall()
    loydetyt = [hae(yhteys, r["id"]) for r in rivit]
    return [t for t in loydetyt if t is not None and t.summat.verollinen == summa]


def tallenna_hyvaksyttyna(
    yhteys: sqlite3.Connection,
    tosite: UusiTosite,
    arkistoi: Callable[[int, int], str] | None = None,
    jalkeen: Callable[[int], None] | None = None,
) -> int:
    """Tallentaa tositteen ja hyväksyy sen samalla (Valto kirjasi tai tarkisti sen itse).

    Kaikki tapahtuu yhdessä transaktiossa: joko tosite saa numeron ja rivit, tai mitään ei jää.
    arkistoi(vuosi, numero) siirtää alkuperäisen tiedoston arkistoon ja palauttaa sen polun;
    jos tallennus sen jälkeen epäonnistuu, kutsujan pitää palauttaa tiedosto (ks. saapuneet).
    jalkeen(tosite_id) ajetaan samassa transaktiossa (esim. saapuneen kuitin tilan päivitys).
    """
    virheet = tarkista(yhteys, tosite)
    if virheet:
        raise TositeVirhe(virheet)
    yhteys.execute("BEGIN IMMEDIATE")
    try:
        tosite_id = _lisaa_luonnos(yhteys, tosite)
        _hyvaksy(yhteys, tosite_id, arkistoi)
        if jalkeen is not None:
            jalkeen(tosite_id)
        yhteys.execute("COMMIT")
    except BaseException:
        yhteys.execute("ROLLBACK")
        raise
    return tosite_id


def _lisaa_luonnos(yhteys: sqlite3.Connection, tosite: UusiTosite) -> int:
    myynti = tosite.tyyppi == "myynti"
    kursori = yhteys.execute(
        """INSERT INTO tositteet (pvm, tyyppi, vastapuoli, kuvaus, kululaji, maksupvm,
               laskunumero, erapaiva, hyvitettava_laskunumero, tiedosto, lahde,
               korvaa_tosite_id, tuonti_tunniste, tila, luotu_aika)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'luonnos', ?)""",
        (
            tosite.pvm.isoformat(),
            tosite.tyyppi,
            tosite.vastapuoli.strip(),
            tosite.kuvaus.strip(),
            tosite.kululaji,
            tosite.maksupvm.isoformat() if tosite.maksupvm else None,
            tosite.laskunumero.strip() or None,
            tosite.erapaiva.isoformat() if myynti and tosite.erapaiva else None,
            (tosite.hyvitettava_laskunumero.strip() or None) if myynti else None,
            tosite.tiedosto,
            tosite.lahde,
            tosite.korvaa_tosite_id,
            tosite.tuonti_tunniste,
            _nyt(),
        ),
    )
    tosite_id = kursori.lastrowid
    for rivi in tosite.rivit:
        yhteys.execute(
            """INSERT INTO tosite_rivit (tosite_id, kuvaus, veroton, alv_prosentti, alv_euro,
                   verollinen, liiketoiminta_osuus) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                tosite_id,
                rivi.kuvaus.strip(),
                str(rivi.veroton),
                str(rivi.alv_prosentti),
                str(rivi.alv_euro),
                str(rivi.verollinen),
                rivi.liiketoiminta_osuus,
            ),
        )
    return tosite_id


def _hyvaksy(
    yhteys: sqlite3.Connection,
    tosite_id: int,
    arkistoi: Callable[[int, int], str] | None = None,
) -> None:
    """Antaa seuraavan vapaan numeron tositteen vuoden sarjasta. Kutsu transaktion sisällä.

    Lukitus tarkistetaan tässä uudelleen, jotta myös myöhemmät polut (kuitin luenta,
    tuonti) noudattavat sitä.
    """
    rivi = yhteys.execute(
        "SELECT pvm, maksupvm FROM tositteet WHERE id = ?", (tosite_id,)
    ).fetchone()
    pvm = rivi["pvm"]
    if rivi["maksupvm"] and int(rivi["maksupvm"][:4]) in tietokanta.lukitut_vuodet(yhteys):
        raise TositeVirhe({"maksupvm": f"Vuosi {rivi['maksupvm'][:4]} on lukittu."})
    vuosi = int(pvm[:4])
    seuraava = yhteys.execute(
        "SELECT COALESCE(MAX(tositenumero), 0) + 1 FROM tositteet WHERE vuosi = ?", (vuosi,)
    ).fetchone()[0]
    # Tiedoston arkistonimi sisältää tositenumeron, joten se asetetaan samalla päivityksellä.
    tiedosto = arkistoi(vuosi, seuraava) if arkistoi is not None else None
    yhteys.execute(
        """UPDATE tositteet SET tila = 'hyväksytty', vuosi = ?, tositenumero = ?,
               hyvaksytty_aika = ?, tiedosto = COALESCE(?, tiedosto)
           WHERE id = ? AND tila = 'luonnos'""",
        (vuosi, seuraava, _nyt(), tiedosto, tosite_id),
    )


def mitatoi(yhteys: sqlite3.Connection, tosite_id: int, syy: str, silti: bool = False) -> None:
    """Mitätöi hyväksytyn tositteen. Numero ja tiedot säilyvät, tosite ei enää vaikuta summiin."""
    if not syy.strip():
        raise TositeVirhe({"syy": "Kirjoita mitätöinnin syy."})
    tosite = hae(yhteys, tosite_id)
    if tosite is None:
        raise TositeVirhe({"tosite": "Tositetta ei löydy."})
    if tosite.tila != "hyväksytty":
        raise TositeVirhe({"tosite": "Vain hyväksytyn tositteen voi mitätöidä."})
    _tarkista_lukitus(yhteys, tosite, "mitätöidä")
    if not silti and tosite.maksupvm is not None and tosite.tyyppi != "muu":
        varoitus = ilmoitetun_kauden_varoitus(yhteys, tosite.maksupvm, "Tosite on maksettu")
        if varoitus:
            raise TositeVirhe({"mitatoi_silti": varoitus, "syy_arvo": syy.strip()})
    yhteys.execute(
        """UPDATE tositteet SET tila = 'mitätöity', mitatoity_aika = ?, mitatoinnin_syy = ?
           WHERE id = ?""",
        (_nyt(), syy.strip(), tosite_id),
    )


def on_lukittu(yhteys: sqlite3.Connection, tosite: "Tosite") -> bool:
    """Maksettu tosite on lukittu, jos sen maksupäivän vuosi (kirjanpitovuosi) on lukittu."""
    return tosite.maksupvm is not None and tosite.maksupvm.year in tietokanta.lukitut_vuodet(yhteys)


def maksamattomat_vuodelta(yhteys: sqlite3.Connection, vuosi: int) -> int:
    """Vuoden päivämäärällä olevat maksamattomat tositteet (näytetään ennen lukitusta)."""
    return yhteys.execute(
        """SELECT COUNT(*) FROM tositteet WHERE tila = 'hyväksytty' AND maksupvm IS NULL
           AND tyyppi IN ('myynti', 'osto') AND substr(pvm, 1, 4) = ?""",
        (str(vuosi),),
    ).fetchone()[0]


def _tarkista_lukitus(yhteys: sqlite3.Connection, tosite: "Tosite", toiminto: str) -> None:
    if on_lukittu(yhteys, tosite):
        raise TositeVirhe(
            {
                "tosite": f"Tositetta ei voi {toiminto}, koska vuosi "
                f"{tosite.maksupvm.year} on lukittu."
            }
        )


def merkitse_maksetuksi(yhteys: sqlite3.Connection, tosite_id: int, maksupvm: date) -> None:
    tosite = hae(yhteys, tosite_id)
    if tosite is None:
        raise TositeVirhe({"tosite": "Tositetta ei löydy."})
    if tosite.tila != "hyväksytty":
        raise TositeVirhe({"tosite": "Vain hyväksytyn tositteen voi merkitä maksetuksi."})
    if tosite.maksupvm is not None:
        raise TositeVirhe({"maksupvm": "Maksupäivä on jo merkitty."})
    if maksupvm > date.today():
        raise TositeVirhe({"maksupvm": "Maksupäivä on tulevaisuudessa."})
    if maksupvm.year in tietokanta.lukitut_vuodet(yhteys):
        raise TositeVirhe({"maksupvm": f"Vuosi {maksupvm.year} on lukittu."})
    if tosite.on_hyvitys and tosite.hyvitettava_maksamatta:
        raise TositeVirhe(
            {
                "maksupvm": f"Hyvitys kuitataan laskua {tosite.hyvitettava_laskunumero} vastaan. "
                "Merkitse se lasku maksetuksi, niin tämä hyvitys merkitään samalla."
            }
        )
    # Maksuperuste: asiakas maksaa laskun hyvityksillä vähennettynä, joten kuittaamattomat
    # hyvitykset merkitään samalle maksupäivälle. Muuten tulo jäisi liian suureksi.
    # Myöhemmin päivätty hyvitys ei voi sisältyä jo tehtyyn maksuun: se palautetaan erikseen.
    idt = [tosite_id] + [h.id for h in tosite.avoimet_hyvitykset if h.pvm <= maksupvm]
    yhteys.execute("BEGIN IMMEDIATE")
    try:
        for kohde in idt:
            yhteys.execute(
                "UPDATE tositteet SET maksupvm = ? WHERE id = ? AND maksupvm IS NULL",
                (maksupvm.isoformat(), kohde),
            )
        yhteys.execute("COMMIT")
    except BaseException:
        yhteys.execute("ROLLBACK")
        raise


def _tosite(rivi: sqlite3.Row, rivit: list[Rivi]) -> Tosite:
    return Tosite(
        id=rivi["id"],
        vuosi=rivi["vuosi"],
        tositenumero=rivi["tositenumero"],
        pvm=date.fromisoformat(rivi["pvm"]),
        tyyppi=rivi["tyyppi"],
        vastapuoli=rivi["vastapuoli"],
        kuvaus=rivi["kuvaus"],
        kululaji=rivi["kululaji"],
        maksupvm=date.fromisoformat(rivi["maksupvm"]) if rivi["maksupvm"] else None,
        laskunumero=rivi["laskunumero"] or "",
        tiedosto=rivi["tiedosto"],
        lahde=rivi["lahde"],
        tila=rivi["tila"],
        hyvaksytty_aika=rivi["hyvaksytty_aika"],
        mitatoity_aika=rivi["mitatoity_aika"],
        mitatoinnin_syy=rivi["mitatoinnin_syy"],
        rivit=rivit,
        korvaa_tosite_id=rivi["korvaa_tosite_id"],
        erapaiva=date.fromisoformat(rivi["erapaiva"]) if rivi["erapaiva"] else None,
        hyvitettava_laskunumero=rivi["hyvitettava_laskunumero"] or "",
    )


def _rivi(rivi: sqlite3.Row) -> Rivi:
    return Rivi(
        kuvaus=rivi["kuvaus"],
        verollinen=Decimal(rivi["verollinen"]),
        alv_prosentti=Decimal(rivi["alv_prosentti"]),
        alv_euro=Decimal(rivi["alv_euro"]),
        veroton=Decimal(rivi["veroton"]),
        liiketoiminta_osuus=rivi["liiketoiminta_osuus"],
    )


def _hae_rivit(yhteys: sqlite3.Connection, tosite_idt: list[int]) -> dict[int, list[Rivi]]:
    tulos: dict[int, list[Rivi]] = {i: [] for i in tosite_idt}
    if not tosite_idt:
        return tulos
    paikat = ",".join("?" * len(tosite_idt))
    for rivi in yhteys.execute(
        f"SELECT * FROM tosite_rivit WHERE tosite_id IN ({paikat}) ORDER BY id", tosite_idt
    ):
        tulos[rivi["tosite_id"]].append(_rivi(rivi))
    return tulos


def hae(yhteys: sqlite3.Connection, tosite_id: int) -> Tosite | None:
    rivi = yhteys.execute("SELECT * FROM tositteet WHERE id = ?", (tosite_id,)).fetchone()
    if rivi is None:
        return None
    tosite = _tosite(rivi, _hae_rivit(yhteys, [tosite_id])[tosite_id])
    if tosite.korvaa_tosite_id is not None:
        korvattava = yhteys.execute(
            "SELECT vuosi, tositenumero FROM tositteet WHERE id = ?", (tosite.korvaa_tosite_id,)
        ).fetchone()
        tosite.korvaa_numero = f"{korvattava['vuosi']}-{korvattava['tositenumero']:03d}"
    korvaaja = yhteys.execute(
        """SELECT id, vuosi, tositenumero FROM tositteet
           WHERE korvaa_tosite_id = ? AND tila <> 'mitätöity' ORDER BY id LIMIT 1""",
        (tosite_id,),
    ).fetchone()
    if korvaaja is not None:
        tosite.korvaaja_id = korvaaja["id"]
        tosite.korvaaja_numero = f"{korvaaja['vuosi']}-{korvaaja['tositenumero']:03d}"
    if tosite.hyvitettava_laskunumero:
        alkuperainen = _myyntilasku(yhteys, tosite.hyvitettava_laskunumero)
        tosite.hyvitettava_id = alkuperainen["id"] if alkuperainen else None
        tosite.hyvitettava_maksamatta = bool(alkuperainen) and alkuperainen["maksupvm"] is None
    if tosite.tyyppi == "myynti" and tosite.laskunumero and tosite.tila != "mitätöity":
        hyvitykset = yhteys.execute(
            """SELECT * FROM tositteet WHERE tyyppi = 'myynti' AND tila = 'hyväksytty'
               AND hyvitettava_laskunumero = ? ORDER BY pvm, id""",
            (tosite.laskunumero,),
        ).fetchall()
        rivit = _hae_rivit(yhteys, [r["id"] for r in hyvitykset])
        tosite.hyvitykset = [_tosite(r, rivit[r["id"]]) for r in hyvitykset]
    return tosite


def avoimet_myyntilaskut(yhteys: sqlite3.Connection) -> list[Tosite]:
    """Hyväksytyt myyntilaskut, joita asiakas ei ole vielä maksanut. Eräpäivän mukaan,
    vanhin ensin; laskut ilman eräpäivää lopussa. Maksuperuste: nämä eivät ole vielä tuloa."""
    idt = yhteys.execute(
        """SELECT id FROM tositteet WHERE tyyppi = 'myynti' AND tila = 'hyväksytty'
           AND maksupvm IS NULL
           ORDER BY erapaiva IS NULL, erapaiva, pvm, id"""
    ).fetchall()
    laskut = [hae(yhteys, r["id"]) for r in idt]
    # Maksamattoman laskun hyvitys näytetään laskun rivillä ja kuitataan sen kanssa.
    return [t for t in laskut if not (t.on_hyvitys and t.hyvitettava_maksamatta)]


def listaa(
    yhteys: sqlite3.Connection,
    haku: str = "",
    vuosi: int | None = None,
    vain_maksamattomat: bool = False,
    maksukuukausi: str | None = None,
) -> list[Tosite]:
    """Tositteet uusimmasta vanhimpaan. Haku osuu vastapuoleen, kuvaukseen, kululajiin,
    tositenumeroon ja summaan (esim. '45,90'). maksukuukausi ('2026-09'): vain sinä kuussa
    maksetut, kuten etusivun kaaviossa (maksuperuste)."""
    ehdot, arvot = [], []
    if vuosi is not None:
        ehdot.append("substr(pvm, 1, 4) = ?")
        arvot.append(str(vuosi))
    if maksukuukausi is not None:
        ehdot.append("substr(maksupvm, 1, 7) = ?")
        arvot.append(maksukuukausi)
    if vain_maksamattomat:
        ehdot.append("maksupvm IS NULL AND tila = 'hyväksytty' AND tyyppi IN ('myynti', 'osto')")
    where = f"WHERE {' AND '.join(ehdot)}" if ehdot else ""
    rivit = yhteys.execute(
        f"SELECT * FROM tositteet {where} ORDER BY pvm DESC, id DESC", arvot
    ).fetchall()
    rivit_idlla = _hae_rivit(yhteys, [r["id"] for r in rivit])
    tositteet = [_tosite(r, rivit_idlla[r["id"]]) for r in rivit]
    sanat = _hakusanat(haku)
    if sanat:
        tositteet = [t for t in tositteet if all(_osuu(t, sana) for sana in sanat)]
    return tositteet


def maksukuukaudet(yhteys: sqlite3.Connection) -> list[str]:
    """Kuukaudet ('2026-09'), joilla on maksettuja tositteita, uusin ensin."""
    rivit = yhteys.execute(
        """SELECT DISTINCT substr(maksupvm, 1, 7) FROM tositteet
           WHERE maksupvm IS NOT NULL ORDER BY 1 DESC"""
    ).fetchall()
    return [r[0] for r in rivit]


def _hakusanat(haku: str) -> list[str]:
    """Pilkkoo haun sanoiksi. Summan välilyönnit ja € ohitetaan: '1 500,00 €' → '1500,00'."""
    puhdas = re.sub(r"(?<=\d)[\s\u00a0\u202f](?=\d{3}\b)", "", haku.lower())
    puhdas = puhdas.replace("€", " ").replace("−", "-")
    return [sana for sana in puhdas.split() if sana]


def _tiivista(teksti: str) -> str:
    """Vertailuun: 'K-Rauta' ja 'K Rauta' → 'krauta'."""
    return re.sub(r"[\s\-]", "", teksti.lower())


def _osuu(tosite: Tosite, sana: str) -> bool:
    summa = format(tosite.summat.verollinen, "f")
    tekstit = [
        tosite.vastapuoli,
        tosite.kuvaus,
        tosite.kululaji,
        tosite.numero,
        tosite.laskunumero,
        summa,
        summa.replace(".", ","),
        *(r.kuvaus for r in tosite.rivit),
    ]
    return any(sana in t.lower() or _tiivista(sana) in _tiivista(t) for t in tekstit)


def vuodet(yhteys: sqlite3.Connection) -> set[int]:
    """Vuodet, joilla on tositteita (päivämäärän tai maksupäivän mukaan)."""
    rivit = yhteys.execute(
        """SELECT DISTINCT substr(pvm, 1, 4) AS v FROM tositteet
           UNION SELECT DISTINCT substr(maksupvm, 1, 4) FROM tositteet WHERE maksupvm IS NOT NULL"""
    ).fetchall()
    return {int(r[0]) for r in rivit}


@dataclass
class Yhteenveto:
    """Vuoden luvut maksuperusteella: vain maksetut, hyväksytyt tositteet."""

    vuosi: int
    tulot: Decimal
    menot: Decimal
    myynnin_alv: Decimal
    vahennettava_alv: Decimal
    maksamatta: int
    # Kuukausittain (tammikuu ensin) maksupäivän mukaan, samoin perustein kuin tulot ja menot.
    tulot_kk: list[Decimal] = field(default_factory=lambda: [NOLLA] * 12)
    menot_kk: list[Decimal] = field(default_factory=lambda: [NOLLA] * 12)

    @property
    def alv_maksettava(self) -> Decimal:
        return self.myynnin_alv - self.vahennettava_alv


def _kirjanpitoon(yhteys: sqlite3.Connection, tosite: Tosite) -> tuple[Decimal, Decimal]:
    """Maksetun tositteen vaikutus tuloihin ja menoihin ilman ALV:tä sekä ALV:hen:
    (tulo tai meno, myynnin ALV tai vähennettävä ALV)."""
    try:
        alv_vahennys = tietokanta.kululaji(yhteys, tosite.kululaji)["alv_vahennys"]
    except tietokanta.AsetusPuuttuu:  # sama käsittely kuin raporteissa
        alv_vahennys = False
    summa = alv = NOLLA
    for rivi in tosite.rivit:
        if tosite.tyyppi == "myynti":
            summa += rivi.veroton
            alv += rivi.alv_euro
        else:
            summa += vahennettava_kulu(rivi, alv_vahennys)
            alv += vahennettava_alv(rivi, alv_vahennys)
    return summa, alv


def _maksetut(yhteys: sqlite3.Connection, kausi: str) -> list[Tosite]:
    """Hyväksytyt myynnit ja ostot, joiden maksupäivä alkaa kausi-merkkijonolla
    ('2026' tai '2026-03'), maksupäivän mukaan."""
    rivit = yhteys.execute(
        """SELECT * FROM tositteet WHERE tila = 'hyväksytty'
           AND substr(maksupvm, 1, ?) = ? AND tyyppi IN ('myynti', 'osto')
           ORDER BY maksupvm, id""",
        (len(kausi), kausi),
    ).fetchall()
    rivit_idlla = _hae_rivit(yhteys, [r["id"] for r in rivit])
    return [_tosite(r, rivit_idlla[r["id"]]) for r in rivit]


def yhteenveto(yhteys: sqlite3.Connection, vuosi: int) -> Yhteenveto:
    myynnin_alv = vahennettava = NOLLA
    tulot_kk = [NOLLA] * 12
    menot_kk = [NOLLA] * 12
    for tosite in _maksetut(yhteys, str(vuosi)):
        kk = tosite.maksupvm.month - 1
        summa, alv = _kirjanpitoon(yhteys, tosite)
        if tosite.tyyppi == "myynti":
            tulot_kk[kk] += summa
            myynnin_alv += alv
        else:
            menot_kk[kk] += summa
            vahennettava += alv
    maksamatta = yhteys.execute(
        """SELECT COUNT(*) FROM tositteet WHERE tila = 'hyväksytty' AND maksupvm IS NULL
           AND tyyppi IN ('myynti', 'osto')"""
    ).fetchone()[0]
    return Yhteenveto(
        vuosi,
        sum(tulot_kk, NOLLA),
        sum(menot_kk, NOLLA),
        myynnin_alv,
        vahennettava,
        maksamatta,
        tulot_kk,
        menot_kk,
    )


@dataclass
class KuukaudenTositteet:
    """Etusivun kuukausinäkymä: kuukauden maksetut tositteet samoin perustein kuin kaaviossa.
    Jokaisen tositteen rinnalla summa ilman ALV:tä, jolloin rivit summautuvat kaavion lukuihin."""

    vuosi: int
    kuukausi: int
    tulot: list[tuple[Tosite, Decimal]]
    menot: list[tuple[Tosite, Decimal]]

    @property
    def tulot_yhteensa(self) -> Decimal:
        return sum((summa for _, summa in self.tulot), NOLLA)

    @property
    def menot_yhteensa(self) -> Decimal:
        return sum((summa for _, summa in self.menot), NOLLA)

    @property
    def tulos(self) -> Decimal:
        return self.tulot_yhteensa - self.menot_yhteensa


def kuukauden_tositteet(
    yhteys: sqlite3.Connection, vuosi: int, kuukausi: int
) -> KuukaudenTositteet:
    tulot, menot = [], []
    for tosite in _maksetut(yhteys, f"{vuosi:04d}-{kuukausi:02d}"):
        summa, _ = _kirjanpitoon(yhteys, tosite)
        (tulot if tosite.tyyppi == "myynti" else menot).append((tosite, summa))
    return KuukaudenTositteet(vuosi, kuukausi, tulot, menot)
