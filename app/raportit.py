"""Raportit: ALV-ilmoituksen ja elinkeinotoiminnan veroilmoituksen (lomake 5) luvut.

Kaikki luvut ovat maksuperusteisia: mukana ovat hyväksytyt myynti- ja ostotositteet, joiden
maksupäivä osuu kauteen. Maksamattomat tositteet eivät ole mukana, ja niistä varoitetaan.

ALV-ilmoituksen kenttien nimet perustuvat Verohallinnon ohjeisiin. Lomakkeen 5 kohtien nimet
ja kohdistukset perustuvat vero.fi:n ohjeeseen (Liikkeen- tai ammatinharjoittajan
veroilmoituksen ilmoittamisen ohje, luettu 26.10.2026), mutta OmaVeron lomakkeen tarkkoja
nimiä ei ole voitu varmistaa: ne pitää tarkistaa OmaVerosta ilmoitusta tehdessä.
"""

import calendar
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from app import km, tietokanta, tositteet
from app.alv import vahennettava_alv, vahennettava_kulu
from app.rahat import NOLLA, pyorista

# Lyhyet nimet kausivalintaan (suomalaiset lyhenteet).
KUUKAUDET_LYHYT = [
    "tammi",
    "helmi",
    "maalis",
    "huhti",
    "touko",
    "kesä",
    "heinä",
    "elo",
    "syys",
    "loka",
    "marras",
    "joulu",
]

KUUKAUDET = [
    "tammikuu",
    "helmikuu",
    "maaliskuu",
    "huhtikuu",
    "toukokuu",
    "kesäkuu",
    "heinäkuu",
    "elokuu",
    "syyskuu",
    "lokakuu",
    "marraskuu",
    "joulukuu",
]


# --- ALV-verokausi -------------------------------------------------------------------------


@dataclass(frozen=True)
class Kausi:
    """ALV-verokausi: kuukausi (kuukausi=1–12) tai kalenterivuosi (kuukausi=None)."""

    vuosi: int
    kuukausi: int | None = None

    @property
    def alku(self) -> date:
        return date(self.vuosi, self.kuukausi or 1, 1)

    @property
    def loppu(self) -> date:
        kk = self.kuukausi or 12
        return date(self.vuosi, kk, calendar.monthrange(self.vuosi, kk)[1])

    @property
    def nimi(self) -> str:
        if self.kuukausi is None:
            return f"vuosi {self.vuosi}"
        return f"{KUUKAUDET[self.kuukausi - 1]} {self.vuosi}"

    @property
    def erapaiva(self) -> date:
        """Ilmoituksen ja maksun määräpäivä. Kuukausi: toisen kuukauden 12. päivä kauden
        jälkeen. Vuosi: seuraavan vuoden helmikuun viimeinen päivä. Viikonloppuna oleva päivä
        siirtyy maanantaille (arkipyhiä ei huomioida: käyttöliittymä mainitsee ne)."""
        if self.kuukausi is None:
            paiva = date(self.vuosi + 1, 2, calendar.monthrange(self.vuosi + 1, 2)[1])
        else:
            kk = self.kuukausi + 2
            paiva = date(self.vuosi + (kk - 1) // 12, (kk - 1) % 12 + 1, 12)
        while paiva.weekday() >= 5:
            paiva += timedelta(days=1)
        return paiva

    @property
    def paattynyt(self) -> bool:
        return self.loppu < date.today()


def verokausi(yhteys: sqlite3.Connection, vuosi: int) -> str:
    """Vuoden ALV-verokauden pituus asetuksista: "kuukausi" tai "vuosi"."""
    try:
        arvo = tietokanta.hae_asetus(yhteys, "alv_verokausi", vuosi)
    except tietokanta.AsetusPuuttuu:
        return "vuosi"
    return arvo if arvo in ("kuukausi", "vuosi") else "vuosi"


def verokausi_asetettu(yhteys: sqlite3.Connection, vuosi: int) -> bool:
    """Onko vuoden verokausi asetuksissa (myös aiemmalta vuodelta peritty kelpaa)."""
    try:
        tietokanta.hae_asetus(yhteys, "alv_verokausi", vuosi)
    except tietokanta.AsetusPuuttuu:
        return False
    return True


def kausi_paivalle(yhteys: sqlite3.Connection, paiva: date) -> Kausi:
    """ALV-kausi, johon maksupäivä kuuluu."""
    if verokausi(yhteys, paiva.year) == "kuukausi":
        return Kausi(paiva.year, paiva.month)
    return Kausi(paiva.year)


def ilmoitettu_kausi(yhteys: sqlite3.Connection, paiva: date) -> Kausi | None:
    """Kausi, johon maksupäivä osuu, jos sen ALV-ilmoitus on jo annettu: kausi on merkitty
    ilmoitetuksi tai sen määräpäivä on mennyt. Maksun merkintä sille muuttaa ilmoitettuja
    lukuja."""
    kausi = kausi_paivalle(yhteys, paiva)
    if kausi.erapaiva < date.today() or ilmoitus(yhteys, kausi) is not None:
        return kausi
    return None


def seuraava_ilmoitus(yhteys: sqlite3.Connection, tanaan: date | None = None) -> Kausi | None:
    """Päättynyt kausi, jonka ilmoitus on vielä antamatta (määräpäivä ei ole mennyt)."""
    tanaan = tanaan or date.today()
    ehdokkaat = []
    for vuosi in (tanaan.year - 1, tanaan.year):
        if verokausi(yhteys, vuosi) == "kuukausi":
            ehdokkaat += [Kausi(vuosi, kk) for kk in range(1, 13)]
        else:
            ehdokkaat.append(Kausi(vuosi))
    avoimet = [
        k for k in ehdokkaat if k.loppu < tanaan <= k.erapaiva and ilmoitus(yhteys, k) is None
    ]
    return min(avoimet, key=lambda k: k.erapaiva) if avoimet else None


def oletuskausi(yhteys: sqlite3.Connection, vuosi: int) -> Kausi:
    """Kuukausi-ilmoittajalle viimeisin päättynyt kuukausi (tai vuoden ensimmäinen), muuten
    koko vuosi."""
    if verokausi(yhteys, vuosi) == "vuosi":
        return Kausi(vuosi)
    tanaan = date.today()
    if vuosi < tanaan.year:
        # Päättynyt vuosi: viimeisin kuukausi, jolla on maksuja.
        viimeisin = yhteys.execute(
            """SELECT MAX(maksupvm) FROM tositteet WHERE tila = 'hyväksytty'
               AND tyyppi IN ('myynti', 'osto') AND maksupvm BETWEEN ? AND ?""",
            (f"{vuosi}-01-01", f"{vuosi}-12-31"),
        ).fetchone()[0]
        return Kausi(vuosi, int(viimeisin[5:7]) if viimeisin else 12)
    if vuosi > tanaan.year:
        return Kausi(vuosi, 1)
    return Kausi(vuosi, max(1, tanaan.month - 1))


def _maksetut(yhteys: sqlite3.Connection, alku: date, loppu: date) -> list[tositteet.Tosite]:
    """Hyväksytyt myynnit ja ostot, joiden maksupäivä on välillä (maksuperuste)."""
    idt = yhteys.execute(
        """SELECT id FROM tositteet WHERE tila = 'hyväksytty' AND tyyppi IN ('myynti', 'osto')
           AND maksupvm BETWEEN ? AND ? ORDER BY maksupvm, id""",
        (alku.isoformat(), loppu.isoformat()),
    ).fetchall()
    return [tositteet.hae(yhteys, r["id"]) for r in idt]


def _maksamattomat(yhteys: sqlite3.Connection, alku: date, loppu: date) -> int:
    """Kauden päivämäärällä olevat maksamattomat tositteet (eivät vielä mukana luvuissa)."""
    return yhteys.execute(
        """SELECT COUNT(*) FROM tositteet WHERE tila = 'hyväksytty' AND maksupvm IS NULL
           AND tyyppi IN ('myynti', 'osto') AND pvm BETWEEN ? AND ?""",
        (alku.isoformat(), loppu.isoformat()),
    ).fetchone()[0]


@dataclass
class AlvRaportti:
    kausi: Kausi
    myynnin_vero: dict[Decimal, Decimal]  # kanta → vero (vain kannat > 0)
    myynnin_veroton: dict[Decimal, Decimal]  # kanta → veroton myynti (pohja)
    nollaverokannan_liikevaihto: Decimal
    vahennettava_vero: Decimal
    tositteita: int
    maksamattomia: int
    # Muiden kuin myyntitulojen 0 %:n rivit (esim. korko, vakuutuskorvaus): eivät kuulu
    # 0-verokannan liikevaihtoon, joten niitä ei lasketa mukaan, vaan niistä varoitetaan.
    alvin_ulkopuolella: Decimal = NOLLA
    tositteet: list = field(default_factory=list)  # kauden maksetut tositteet (täsmäytys)
    # Rakentamispalvelun myynnit, joissa ostaja maksaa ALV:n (käännetty verovelvollisuus).
    kaannetty_myynti: Decimal = NOLLA

    @property
    def myynnin_vero_yhteensa(self) -> Decimal:
        return sum(self.myynnin_vero.values(), NOLLA)

    @property
    def maksettava(self) -> Decimal:
        """Positiivinen = maksettava, negatiivinen = palautettava."""
        return self.myynnin_vero_yhteensa - self.vahennettava_vero


LIIKEVAIHTOLAJI = "Myyntitulot"
KAANNETTY_LAJI = tietokanta.KAANNETTY_LAJI


def _laji(yhteys: sqlite3.Connection, nimi: str) -> dict:
    """Kululaji asetuksista. Tuntematon laji (esim. tuonnista) käsitellään menona ilman
    ALV-vähennystä eikä kaada raporttia; siitä varoitetaan veroilmoituksessa."""
    try:
        return tietokanta.kululaji(yhteys, nimi)
    except tietokanta.AsetusPuuttuu:
        return {"nimi": nimi, "tyyppi": "", "alv_vahennys": False}


def alv_raportti(yhteys: sqlite3.Connection, kausi: Kausi) -> AlvRaportti:
    """Kauden ALV-luvut."""
    vero: dict[Decimal, Decimal] = {}
    veroton: dict[Decimal, Decimal] = {}
    nolla = vahennettava = ulkopuolella = kaannetty = NOLLA
    maksetut = _maksetut(yhteys, kausi.alku, kausi.loppu)
    for tosite in maksetut:
        alv_vahennys = _laji(yhteys, tosite.kululaji)["alv_vahennys"]
        for rivi in tosite.rivit:
            if tosite.tyyppi == "myynti":
                if tosite.kululaji == KAANNETTY_LAJI:
                    # Tarkistus sallii lajille vain 0 %:n rivit.
                    kaannetty += rivi.veroton
                elif rivi.alv_prosentti == 0 and tosite.kululaji != LIIKEVAIHTOLAJI:
                    ulkopuolella += rivi.veroton
                elif rivi.alv_prosentti == 0:
                    nolla += rivi.veroton
                else:
                    kanta = rivi.alv_prosentti
                    vero[kanta] = vero.get(kanta, NOLLA) + rivi.alv_euro
                    veroton[kanta] = veroton.get(kanta, NOLLA) + rivi.veroton
            else:
                vahennettava += vahennettava_alv(rivi, alv_vahennys)
    jarjestys = sorted(vero, reverse=True)
    return AlvRaportti(
        kausi=kausi,
        myynnin_vero={k: vero[k] for k in jarjestys},
        myynnin_veroton={k: veroton[k] for k in jarjestys},
        nollaverokannan_liikevaihto=nolla,
        vahennettava_vero=vahennettava,
        tositteita=len(maksetut),
        tositteet=maksetut,
        maksamattomia=_maksamattomat(yhteys, kausi.alku, kausi.loppu),
        alvin_ulkopuolella=ulkopuolella,
        kaannetty_myynti=kaannetty,
    )


# --- Elinkeinotoiminnan veroilmoitus (lomake 5) ------------------------------------------

# Kohdat OmaVeron nimillä. Järjestys = järjestys raportissa.
TUOTOT = ["Liikevaihto", "Muut tuotot"]
KULUT = [
    "Ostot",
    "Palkka- ja henkilöstökulut",
    "Vuokrakulut",
    "Edustuskulut",
    "Muut vähennyskelpoiset kulut",
]

# Kululaji → veroilmoituksen kohta. Tuntematon (itse lisätty) menolaji menee kohtaan
# "Muut vähennyskelpoiset kulut" ja tulolaji kohtaan "Muut tuotot"; niistä varoitetaan.
KOHDAT = {
    "Myyntitulot": "Liikevaihto",
    "Rakentamispalvelun myynti (käännetty ALV)": "Liikevaihto",
    "Muut tulot": "Muut tuotot",
    "Aine- ja tarvikeostot": "Ostot",
    "Ostopalvelut ja alihankinta": "Ostot",
    "Vuokrat": "Vuokrakulut",
    "Edustuskulut": "Edustuskulut",
    "Työkalut ja pienhankinnat": "Muut vähennyskelpoiset kulut",
    "Työvaatteet ja suojavarusteet": "Muut vähennyskelpoiset kulut",
    "Puhelin ja ohjelmistot": "Muut vähennyskelpoiset kulut",
    "Matkakulut": "Muut vähennyskelpoiset kulut",
    "Henkilöauton kulut": "Muut vähennyskelpoiset kulut",
    "Markkinointi ja mainonta": "Muut vähennyskelpoiset kulut",
    "Koulutus ja ammattikirjallisuus": "Muut vähennyskelpoiset kulut",
    "Kirjanpito ja hallinto": "Muut vähennyskelpoiset kulut",
    "Pankki- ja vakuutusmaksut": "Muut vähennyskelpoiset kulut",
    # vero.fi: kirjanpidossa kuluksi kirjatut YEL-maksut kohtaan Palkka- tai henkilöstökulut.
    "YEL-maksut": "Palkka- ja henkilöstökulut",
    "Lyhytikäinen kalusto": "Muut vähennyskelpoiset kulut",
    "Muut kulut": "Muut vähennyskelpoiset kulut",
}
AUTOKULUT = "Henkilöauton kulut"  # kirjanpidossa vähennetyt autokulut pienentävät lisävähennystä


@dataclass
class Veroilmoitus:
    vuosi: int
    tuotot: dict[str, Decimal]
    kulut: dict[str, Decimal]
    tulolajeittain: dict[str, Decimal]  # erittely: tulolaji → summa
    menolajeittain: dict[str, Decimal]  # erittely: kululaji → summa
    autokulut: Decimal  # kirjanpidossa vähennetyt autokulut (sisältyvät kuluihin)
    auton_km: int | None  # kaikki verovuoden kilometrit mittarilukemista
    liikeajojen_km: Decimal
    km_hinta: Decimal | None
    km_hinta_omalta_vuodelta: bool
    maksamattomia: int
    tuntemattomat_lajit: list[str] = field(default_factory=list)
    # Päivärahat km-päiväkirjasta: eivät ole tositteita eivätkä sisälly kuluihin.
    kokopaivarahat: int = 0
    osapaivarahat: int = 0
    paivaraha_hinnat: dict[str, Decimal] | None = None
    paivaraha_hinnat_omalta_vuodelta: bool = True
    paivarahat_euroa: Decimal | None = None
    paivarahavaroitukset: int = 0  # km-päiväkirjan päivät, joiden merkintä kannattaa tarkistaa

    @property
    def kululajeittain(self) -> dict[str, Decimal]:
        """Erittely: ensin tulolajit, sitten kululajit."""
        return self.tulolajeittain | self.menolajeittain

    @property
    def tuotot_yhteensa(self) -> Decimal:
        return sum(self.tuotot.values(), NOLLA)

    @property
    def kulut_yhteensa(self) -> Decimal:
        return sum(self.kulut.values(), NOLLA)

    @property
    def tulos(self) -> Decimal:
        """Kirjanpidon tulos ennen veroilmoituksen lisävähennyksiä ja edustuskulujen
        puolitusta (OmaVero laskee ne)."""
        return self.tuotot_yhteensa - self.kulut_yhteensa

    @property
    def lisavahennys_enintaan(self) -> Decimal | None:
        """Auton lisävähennyksen yläraja: km × verovapaa km-korvaus − kirjanpidon autokulut.
        Arvio; OmaVero laskee lopullisen määrän."""
        if self.km_hinta is None:
            return None
        return max(NOLLA, pyorista(self.liikeajojen_km * self.km_hinta) - self.autokulut)


def veroilmoitus(yhteys: sqlite3.Connection, vuosi: int) -> Veroilmoitus:
    """Vuoden veroilmoituksen luvut."""
    tuotot = {k: NOLLA for k in TUOTOT}
    kulut = {k: NOLLA for k in KULUT}
    tulolajit: dict[str, Decimal] = {}
    menolajit: dict[str, Decimal] = {}
    autokulut = NOLLA
    tuntemattomat: set[str] = set()
    for tosite in _maksetut(yhteys, date(vuosi, 1, 1), date(vuosi, 12, 31)):
        laji = _laji(yhteys, tosite.kululaji)
        kohta = KOHDAT.get(tosite.kululaji)
        oletus = "Muut tuotot" if tosite.tyyppi == "myynti" else "Muut vähennyskelpoiset kulut"
        # Tuntematon laji tai laji, jonka kohta on väärää puolta (tuotto vs. kulu).
        if kohta not in (tuotot if tosite.tyyppi == "myynti" else kulut):
            tuntemattomat.add(tosite.kululaji)
            kohta = oletus
        for rivi in tosite.rivit:
            if tosite.tyyppi == "myynti":
                summa = rivi.veroton
                tuotot[kohta] += summa
            else:
                summa = vahennettava_kulu(rivi, laji["alv_vahennys"])
                kulut[kohta] += summa
                if tosite.kululaji == AUTOKULUT:
                    autokulut += summa
            lajeittain = tulolajit if tosite.tyyppi == "myynti" else menolajit
            lajeittain[tosite.kululaji] = lajeittain.get(tosite.kululaji, NOLLA) + summa
    ajot = km.yhteenveto(yhteys, vuosi)
    return Veroilmoitus(
        vuosi=vuosi,
        tuotot=tuotot,
        kulut=kulut,
        tulolajeittain=dict(sorted(tulolajit.items())),
        menolajeittain=dict(sorted(menolajit.items())),
        autokulut=autokulut,
        auton_km=ajot.auton_km,
        liikeajojen_km=ajot.km,
        km_hinta=ajot.hinta,
        km_hinta_omalta_vuodelta=ajot.hinta_omalta_vuodelta,
        maksamattomia=_maksamattomat(yhteys, date(vuosi, 1, 1), date(vuosi, 12, 31)),
        tuntemattomat_lajit=sorted(tuntemattomat),
        kokopaivarahat=ajot.kokopaivat,
        osapaivarahat=ajot.osapaivat,
        paivaraha_hinnat=ajot.paivaraha_hinnat,
        paivaraha_hinnat_omalta_vuodelta=ajot.paivaraha_hinnat_omalta_vuodelta,
        paivarahat_euroa=ajot.paivarahat_euroa,
        paivarahavaroitukset=ajot.paivarahavaroitukset,
    )


# --- Ilmoitetut ALV-kaudet ----------------------------------------------------------------
# Kun Valto on antanut kauden ilmoituksen OmaVerossa, hän merkitsee kauden ilmoitetuksi.
# Silloin kauden luvut tallennetaan, ja jos ne myöhemmin muuttuvat (myöhästynyt maksumerkintä,
# mitätöinti), raportti ja etusivu varoittavat: OmaVerossa pitää tehdä oikaisu.
# Tallennus asetukset-tauluun: avain alv_ilmoitetut, vuosi = kauden vuosi, arvo JSON
# {"3": [merkintä, oikaisu, ...], "vuosi": [...]}. Merkinnät säilyvät: viimeisin on voimassa,
# aiemmat ovat historiaa (alun perin ilmoitettu ja oikaisut). Ei uutta taulua.

ILMOITUSASETUS = "alv_ilmoitetut"
KAANNETTY_KOHTA = "Rakentamispalvelun ja metalliromun myynnit (käännetty verovelvollisuus)"

VIRHEET = {
    "kausi": "Tämän vuoden ALV:tä ei ilmoiteta tällä kaudella.",
    "kesken": "Kausi on vielä kesken. Merkitse se ilmoitetuksi, kun kausi on päättynyt.",
    "muuttui": "Kauden luvut muuttuivat sivun avaamisen jälkeen. Tarkista luvut ja merkitse "
    "uudelleen.",
    "vahvista": "Rastita, että olet tehnyt oikaisun OmaVerossa.",
    "rikki": "Tallennetut ALV-ilmoitustiedot ovat vioittuneet, joten uutta merkintää ei tehty. "
    "Ota tietokannasta varmuuskopio ja pyydä apua.",
}


class IlmoitusVirhe(ValueError):
    """Kautta ei voi merkitä ilmoitetuksi. koodi on VIRHEET-sanakirjan avain."""

    def __init__(self, koodi: str):
        super().__init__(VIRHEET[koodi])
        self.koodi = koodi


def _kausiavain(kausi: Kausi) -> str:
    return str(kausi.kuukausi) if kausi.kuukausi is not None else "vuosi"


def _ilmoitetut(yhteys: sqlite3.Connection, vuosi: int) -> dict | None:
    """Vuoden tallennetut merkinnät. None = tallennus on vioittunut (ei sama kuin tyhjä)."""
    rivi = yhteys.execute(
        "SELECT arvo FROM asetukset WHERE avain = ? AND vuosi = ?", (ILMOITUSASETUS, vuosi)
    ).fetchone()
    if rivi is None:
        return {}
    try:
        arvo = json.loads(rivi["arvo"])
    except json.JSONDecodeError:
        return None
    return arvo if isinstance(arvo, dict) else None


@dataclass(frozen=True)
class Ilmoitus:
    """Kauden luvut sellaisina kuin ne ilmoitettiin OmaVeroon (viimeisin merkintä)."""

    aika: str
    myynnin_vero: dict[Decimal, Decimal]
    vahennettava_vero: Decimal
    nollaverokannan_liikevaihto: Decimal
    ensimmainen_aika: str = ""  # alkuperäisen ilmoituksen merkintä, jos kausi on oikaistu
    oikaisuja: int = 0
    kaannetty_myynti: Decimal = NOLLA  # puuttuu ennen 26.10.2026 tehdyistä merkinnöistä
    lahde: str = ""  # "tuonti": ilmoitus annettiin aiemmassa palvelussa

    @property
    def maksettava(self) -> Decimal:
        return sum(self.myynnin_vero.values(), NOLLA) - self.vahennettava_vero


def _merkinnat(tieto) -> list[dict]:
    """Kauden merkinnät listana. Vanha muoto (yksi merkintä sanakirjana) kelpaa myös."""
    if isinstance(tieto, dict):
        return [tieto]
    return tieto if isinstance(tieto, list) else []


def _jasenna(tieto: dict, ensimmainen: str, oikaisuja: int) -> Ilmoitus:
    return Ilmoitus(
        aika=str(tieto["aika"]),
        myynnin_vero={Decimal(k): Decimal(v) for k, v in tieto["myynnin_vero"].items()},
        vahennettava_vero=Decimal(tieto["vahennettava_vero"]),
        nollaverokannan_liikevaihto=Decimal(tieto["nollaverokannan_liikevaihto"]),
        kaannetty_myynti=Decimal(tieto.get("kaannetty_myynti", "0")),
        lahde=str(tieto.get("lahde", "")),
        ensimmainen_aika=ensimmainen,
        oikaisuja=oikaisuja,
    )


def ilmoitus(yhteys: sqlite3.Connection, kausi: Kausi) -> Ilmoitus | None:
    """Kauden voimassa oleva ilmoitettu merkintä. None = ei merkitty (tai tieto on rikki:
    ks. vioittuneet_vuodet)."""
    tiedot = _ilmoitetut(yhteys, kausi.vuosi) or {}
    merkinnat = _merkinnat(tiedot.get(_kausiavain(kausi)))
    if not merkinnat:
        return None
    try:
        return _jasenna(merkinnat[-1], str(merkinnat[0].get("aika", "")), len(merkinnat) - 1)
    except (KeyError, TypeError, AttributeError, ArithmeticError):
        return None


def vioittuneet_vuodet(yhteys: sqlite3.Connection) -> list[int]:
    """Vuodet, joiden ilmoitustiedot eivät jäsenny (koko vuosi tai jokin kausi)."""
    vuodet = [
        r["vuosi"]
        for r in yhteys.execute("SELECT vuosi FROM asetukset WHERE avain = ?", (ILMOITUSASETUS,))
    ]
    rikki = []
    for vuosi in vuodet:
        tiedot = _ilmoitetut(yhteys, vuosi)
        if tiedot is None:
            rikki.append(vuosi)
            continue
        for tieto in tiedot.values():
            merkinnat = _merkinnat(tieto)
            try:
                if not merkinnat:
                    raise TypeError
                for m in merkinnat:
                    _jasenna(m, "", 0)
            except (KeyError, TypeError, AttributeError, ArithmeticError):
                rikki.append(vuosi)
                break
    return sorted(rikki)


def tarkiste(raportti: AlvRaportti) -> str:
    """Kauden ilmoitettavat luvut yhtenä merkkijonona. Lomake lähettää sen mukana, jotta
    tallennetaan juuri ne luvut, jotka Valto näki sivulla."""
    kannat = ";".join(
        f"{format(k, 'f')}={format(v, 'f')}" for k, v in raportti.myynnin_vero.items()
    )
    return (
        f"{kannat}|{format(raportti.vahennettava_vero, 'f')}"
        f"|{format(raportti.nollaverokannan_liikevaihto, 'f')}"
        f"|{format(raportti.kaannetty_myynti, 'f')}"
    )


def merkitse_ilmoitetuksi(
    yhteys: sqlite3.Connection,
    kausi: Kausi,
    nahty_tarkiste: str | None = None,
    oikaisu_vahvistettu: bool = False,
    lahde: str = "",
) -> Ilmoitus:
    """Tallentaa kauden luvut ilmoitetuiksi. Jos kausi on jo merkitty, uusi merkintä on
    oikaisu: se vaatii vahvistuksen, ja aiemmat merkinnät säilyvät historiana."""
    ilmoitettava = "kuukausi" if kausi.kuukausi is not None else "vuosi"
    if verokausi(yhteys, kausi.vuosi) != ilmoitettava:
        raise IlmoitusVirhe("kausi")
    if not kausi.paattynyt:
        raise IlmoitusVirhe("kesken")
    yhteys.execute("BEGIN IMMEDIATE")
    try:
        tiedot = _ilmoitetut(yhteys, kausi.vuosi)
        if tiedot is None:
            raise IlmoitusVirhe("rikki")
        raportti = alv_raportti(yhteys, kausi)
        if nahty_tarkiste is not None and nahty_tarkiste != tarkiste(raportti):
            raise IlmoitusVirhe("muuttui")
        merkinnat = _merkinnat(tiedot.get(_kausiavain(kausi)))
        if merkinnat and not oikaisu_vahvistettu:
            raise IlmoitusVirhe("vahvista")
        merkinnat.append(
            {
                "aika": datetime.now().isoformat(timespec="seconds"),
                "myynnin_vero": {
                    format(k, "f"): format(v, "f") for k, v in raportti.myynnin_vero.items()
                },
                "vahennettava_vero": format(raportti.vahennettava_vero, "f"),
                "nollaverokannan_liikevaihto": format(raportti.nollaverokannan_liikevaihto, "f"),
                "kaannetty_myynti": format(raportti.kaannetty_myynti, "f"),
            }
            | ({"lahde": lahde} if lahde else {})
        )
        tiedot[_kausiavain(kausi)] = merkinnat
        yhteys.execute(
            "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES (?, ?, ?)",
            (ILMOITUSASETUS, kausi.vuosi, json.dumps(tiedot)),
        )
        yhteys.execute("COMMIT")
    except BaseException:
        yhteys.execute("ROLLBACK")
        raise
    return ilmoitus(yhteys, kausi)


def poikkeamat(raportti: AlvRaportti, ilmoitettu: Ilmoitus) -> list[tuple[str, Decimal, Decimal]]:
    """Kohdat, joissa kauden nykyiset luvut eroavat ilmoitetuista: (kohta, nyt, ilmoitettu)."""
    erot = []
    for kanta in sorted(set(raportti.myynnin_vero) | set(ilmoitettu.myynnin_vero), reverse=True):
        nyt = raportti.myynnin_vero.get(kanta, NOLLA)
        ennen = ilmoitettu.myynnin_vero.get(kanta, NOLLA)
        if nyt != ennen:
            erot.append(
                (f"Vero kotimaan myynneistä {format(kanta, 'f').replace('.', ',')} %", nyt, ennen)
            )
    for nimi, nyt, ennen in (
        ("Verokauden vähennettävä vero", raportti.vahennettava_vero, ilmoitettu.vahennettava_vero),
        (
            "0-verokannan alainen liikevaihto",
            raportti.nollaverokannan_liikevaihto,
            ilmoitettu.nollaverokannan_liikevaihto,
        ),
        (
            KAANNETTY_KOHTA,
            raportti.kaannetty_myynti,
            ilmoitettu.kaannetty_myynti,
        ),
    ):
        if nyt != ennen:
            erot.append((nimi, nyt, ennen))
    return erot


def muuttuneet_kaudet(yhteys: sqlite3.Connection) -> list[Kausi]:
    """Ilmoitetuiksi merkityt kaudet, joiden luvut ovat muuttuneet. Lukitut vuodet ohitetaan,
    koska niiden luvut eivät voi muuttua."""
    lukitut = tietokanta.lukitut_vuodet(yhteys)
    vuodet = [
        r["vuosi"]
        for r in yhteys.execute("SELECT vuosi FROM asetukset WHERE avain = ?", (ILMOITUSASETUS,))
        if r["vuosi"] not in lukitut
    ]
    muuttuneet = []
    for vuosi in vuodet:
        for avain in _ilmoitetut(yhteys, vuosi) or {}:
            if avain == "vuosi":
                kausi = Kausi(vuosi)
            elif avain.isdigit() and 1 <= int(avain) <= 12:
                kausi = Kausi(vuosi, int(avain))
            else:
                continue
            ilmoitettu = ilmoitus(yhteys, kausi)
            if ilmoitettu and poikkeamat(alv_raportti(yhteys, kausi), ilmoitettu):
                muuttuneet.append(kausi)
    return sorted(muuttuneet, key=lambda k: (k.vuosi, k.kuukausi or 13))
