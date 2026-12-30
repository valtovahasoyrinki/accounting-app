"""Kilometripäiväkirja: liikeajot omalla autolla, päivärahat ja vuoden kilometrit ja korvaus.

Ajot eivät ole tositteita eivätkä mene kirjanpitoon (Valton päätös 26.10.2026). Vuoden
kilometrit ja euromäärä näytetään erikseen, ja vaihe 5 vie ne veroilmoituksen lukuihin.
Euroa per km on vuosikohtainen asetus (km_korvaus), koska toiminimen vähennyksen määrä on
vielä tarkistettava.

vero.fi:n mukaan ajopäiväkirjaan merkitään päivä ja kellonajat, lähtö, kohde ja reitti,
pituus, tarkoitus, mittarilukemat ja auton koko vuoden kilometrit. Täällä päivä, lähtö,
kohde, pituus ja tarkoitus ovat pakollisia ja muut valinnaisia (Valton päätös). Auton koko
vuoden ajot selviävät vuoden alun ja lopun mittarilukemista, ja niistä lasketaan
liikeajojen osuus.
"""

import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import cached_property
from zoneinfo import ZoneInfo

from app import tietokanta
from app.rahat import NOLLA, VALI, pyorista

KYMMENYS = Decimal("0.1")
SADASOSA = Decimal("0.01")  # karttapalvelut antavat matkan usein kahdella desimaalilla
SUURIN_AJO = Decimal("3000")  # km yhdellä ajolla; isompi on lähes varmasti kirjoitusvirhe
SUURIN_MITTARI = 10_000_000
ENSIMMAINEN_VUOSI = 2000  # sama raja kuin vuosinäkymässä
KELLONAIKA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
SUURIN_SELITE = 300
# Verohallinnon päätös verovapaista matkakustannusten korvauksista 2026 (6 § ja 12 §, tarkistettu
# vero.fi:stä 27.10.2026): kotimaan osapäiväraha yli 6 h ja kokopäiväraha yli 10 h matkalta.
# Yli vuorokauden matkalla päiväraha lasketaan 24 tunnin matkavuorokausittain, ja viimeisen
# täyden matkavuorokauden ylittävältä osalta saa osapäivärahan, jos ylitys on vähintään 2 h,
# ja kokopäivärahan, jos se on yli 6 h.
OSAPAIVA_YLI = timedelta(hours=6)
KOKOPAIVA_YLI = timedelta(hours=10)
VUOROKAUSI = timedelta(hours=24)
VAJAA_OSA_VAHINTAAN = timedelta(hours=2)
VAJAA_KOKO_YLI = timedelta(hours=6)
HELSINKI = ZoneInfo("Europe/Helsinki")  # kesto todellisina tunteina myös kesäajan vaihtuessa


class KmVirhe(ValueError):
    """Ajoa ei voi tallentaa. virheet: kenttä → viesti."""

    def __init__(self, virheet: dict[str, str]):
        super().__init__("; ".join(virheet.values()))
        self.virheet = virheet


@dataclass
class Matka:
    pvm: date
    lahto: str
    kohde: str
    km: Decimal  # koko matka; meno-paluussa molemmat suunnat
    tarkoitus: str
    ajoneuvo: str = ""
    meno_paluu: bool = False
    lahto_aika: str = ""
    paluu_aika: str = ""
    mittari_alku: int | None = None
    mittari_loppu: int | None = None
    id: int | None = None

    @property
    def reitti(self) -> str:
        if self.meno_paluu:
            return f"{self.lahto} – {self.kohde} – {self.lahto}"
        return f"{self.lahto} – {self.kohde}"

    @property
    def km_yhteen_suuntaan(self) -> Decimal:
        return _tarkkuus(self.km / 2) if self.meno_paluu else self.km


PAIVARAHALAJIT = {"koko": "Päiväraha", "osa": "Osapäiväraha"}


@dataclass
class Paiva:
    """Km-päiväkirjan päivä: sen ajot ja päivärahamerkintä ('koko', 'osa' tai '').

    alku, loppu ja kesto: päivän ensimmäisen ajon lähtö- ja viimeisen paluuaika, jos matka alkoi
    ja päättyi samana päivänä samaan paikkaan. huomautus kertoo, jos päivärahamerkintä ylittää
    sen, mitä ajoista näkyy (varoitus), tai jos päivä kuuluu usean päivän matkaan."""

    pvm: date
    matkat: list[Matka]
    paivaraha: str = ""
    selite: str = ""
    alku: str = ""
    loppu: str = ""
    kesto: timedelta | None = None
    huomautus: str = ""
    varoitus: bool = False

    @property
    def km(self) -> Decimal:
        return _tarkkuus(sum((m.km for m in self.matkat), NOLLA))

    @property
    def jarjestyksessa(self) -> list[Matka]:
        """Päivän ajot ajojärjestyksessä: lähtöajan mukaan, jos kaikilla ajoilla on lähtöaika,
        muuten kirjausjärjestyksessä."""
        if all(m.lahto_aika for m in self.matkat):
            return sorted(self.matkat, key=lambda m: (m.lahto_aika, m.id or 0))
        return sorted(self.matkat, key=lambda m: m.id or 0)


def muotoile_kesto(kesto: timedelta) -> str:
    """timedelta(hours=9, minutes=30) → '9 h 30 min', 4 vrk 6 h 30 min yli vuorokauden."""
    minuutit = int(kesto.total_seconds()) // 60
    vrk, minuutit = divmod(minuutit, 24 * 60)
    tunnit, minuutit = divmod(minuutit, 60)
    osat = [f"{vrk}{VALI}vrk"] if vrk else []
    osat.append(f"{tunnit}{VALI}h")
    if minuutit:
        osat.append(f"{minuutit}{VALI}min")
    return " ".join(osat)


def odotetut_paivarahat(kesto: timedelta) -> tuple[int, int]:
    """Matkan kestosta (koko, osa): montako päivärahaa ja osapäivärahaa matkavuorokausien
    mukaan voi enintään merkitä, jos muut ehdot (etäisyys yli 15 km) täyttyvät."""
    vuorokaudet, ylitys = divmod(kesto, VUOROKAUSI)
    if vuorokaudet == 0:
        return (1, 0) if kesto > KOKOPAIVA_YLI else (0, 1) if kesto > OSAPAIVA_YLI else (0, 0)
    if ylitys > VAJAA_KOKO_YLI:
        return vuorokaudet + 1, 0
    return vuorokaudet, 1 if ylitys >= VAJAA_OSA_VAHINTAAN else 0


def _paivarahat_tekstina(koko: int, osa: int) -> str:
    osat = []
    if koko:
        osat.append(f"{koko} {'päiväraha' if koko == 1 else 'päivärahaa'}")
    if osa:
        osat.append(f"{osa} {'osapäiväraha' if osa == 1 else 'osapäivärahaa'}")
    return " ja ".join(osat) or "ei päivärahaa"


def _paikka(teksti: str) -> str:
    return " ".join(teksti.lower().split())


def _paattyy(matka: Matka) -> str:
    """Paikka, johon ajo päättyy: meno-paluu palaa lähtöpaikkaan."""
    return _paikka(matka.lahto if matka.meno_paluu else matka.kohde)


def _lyhyt_pvm(pvm: date) -> str:
    return f"{['ma', 'ti', 'ke', 'to', 'pe', 'la', 'su'][pvm.weekday()]} {pvm.day}.{pvm.month}."


def _hetki(pvm: date, kello: str) -> datetime:
    return datetime.combine(pvm, datetime.strptime(kello, "%H:%M").time(), tzinfo=HELSINKI)


def _kesto(alku: datetime, loppu: datetime) -> timedelta:
    """Todellinen kesto: Helsingin ajasta UTC:hen, jotta kesäajan vaihto ei vääristä tunteja."""
    return loppu.astimezone(UTC) - alku.astimezone(UTC)


def _jatkuu(edellinen: date, seuraava: date, kaikki: dict[date, Paiva]) -> bool:
    """Seuraava ajopäivä jatkaa matkaa vain heti seuraavana päivänä tai, jos välissä on
    päiviä, ne ovat päivärahapäiviä ilman ajoja (esim. matkakohteessa ilman autoa)."""
    valissa = [edellinen + timedelta(days=n) for n in range(1, (seuraava - edellinen).days)]
    return all(paiva in kaikki and kaikki[paiva].paivaraha for paiva in valissa)


def _tarkista_paivat(paivat: list[Paiva]) -> None:
    """Täydentää päiville keston ja päivärahahuomautukset (paivat vanhimmasta uusimpaan).

    Koti on vuoden yleisin päivän ensimmäisen ajon lähtöpaikka. Päivä, joka päättyy samaan
    paikkaan, josta se alkoi, on päivämatka. Jos päivä päättyy muualle kuin lähtöpaikkaan tai
    kotiin, alkaa usean päivän matka: se jatkuu seuraavina päivinä, jotka alkavat edellisen
    päätepaikasta, ja päättyy, kun ajo palaa lähtöpaikkaan tai kotiin. Kotiin muualta päättyvä
    päivä, jonka alkua ei löydy (esim. edellisenä päivänä ei ajoja), jätetään tulkitsematta.
    Sovellus ei päätä päivärahoista: se vain kertoo, jos merkinnät eivät näytä sopivan ajoihin."""
    ajopaivat = [p for p in paivat if p.matkat]
    if not ajopaivat:
        return
    kaikki = {p.pvm: p for p in paivat}
    koti = Counter(_paikka(p.jarjestyksessa[0].lahto) for p in ajopaivat).most_common(1)[0][0]
    i = 0
    while i < len(ajopaivat):
        ensimmainen = ajopaivat[i]
        ajot = ensimmainen.jarjestyksessa
        lahtopaikka = _paikka(ajot[0].lahto)
        paatepaikka = _paattyy(ajot[-1])
        i += 1
        if paatepaikka == lahtopaikka:
            _paivamatka(ensimmainen, ajot)
            continue
        if paatepaikka == koti:
            continue
        paluupaikat = {lahtopaikka, koti}
        jakso = [ensimmainen]
        palasi = False
        while i < len(ajopaivat):
            seuraava = ajopaivat[i]
            if not _jatkuu(jakso[-1].pvm, seuraava.pvm, kaikki):
                break
            if _paikka(seuraava.jarjestyksessa[0].lahto) != _paattyy(jakso[-1].jarjestyksessa[-1]):
                break
            jakso.append(seuraava)
            i += 1
            if _paattyy(seuraava.jarjestyksessa[-1]) in paluupaikat:
                palasi = True
                break
        paivat_jaksolla = [
            kaikki[ensimmainen.pvm + timedelta(days=n)]
            for n in range((jakso[-1].pvm - ensimmainen.pvm).days + 1)
            if ensimmainen.pvm + timedelta(days=n) in kaikki
        ]
        _monipaivainen(jakso, paivat_jaksolla, palasi)


def _paivamatka(paiva: Paiva, ajot: list[Matka]) -> None:
    """Samaan paikkaan päättynyt matka: kesto ensimmäisestä lähdöstä viimeiseen paluuseen.
    Jos paluuaika on ennen lähtöaikaa, paluu oli yön yli seuraavana päivänä. Varoitus, jos
    merkitty päiväraha vaatii pidemmän matkan kuin ajoista näkyy."""
    if not (ajot[0].lahto_aika and ajot[-1].paluu_aika):
        return
    paiva.alku, paiva.loppu = ajot[0].lahto_aika, ajot[-1].paluu_aika
    paluupaiva = paiva.pvm + timedelta(days=1 if paiva.loppu < paiva.alku else 0)
    kesto = _kesto(_hetki(paiva.pvm, paiva.alku), _hetki(paluupaiva, paiva.loppu))
    paiva.kesto = kesto
    raja = {"koko": KOKOPAIVA_YLI, "osa": OSAPAIVA_YLI}.get(paiva.paivaraha)
    if raja is not None and kesto <= raja:
        nimi = PAIVARAHALAJIT[paiva.paivaraha]
        paiva.huomautus = (
            f"Ajojen mukaan matka kesti {muotoile_kesto(kesto)} ({paiva.alku}–{paiva.loppu}). "
            f"{nimi} edellyttää yli {raja.seconds // 3600} tunnin matkaa."
        )
        paiva.varoitus = True


def _monipaivainen(jakso: list[Paiva], paivat_jaksolla: list[Paiva], palasi: bool) -> None:
    """Yön yli jatkuva matka: päivärahat lasketaan matkavuorokausittain, ei kalenteripäivittäin.
    Huomautus näytetään matkan viimeisellä päivällä (listassa ylimpänä). Varoitus vain, jos
    merkittyjä päivärahoja on enemmän kuin matkavuorokausien mukaan voi olla."""
    viimeinen = paivat_jaksolla[-1]
    koko = sum(1 for p in paivat_jaksolla if p.paivaraha == "koko")
    osa = sum(1 for p in paivat_jaksolla if p.paivaraha == "osa")
    alku = jakso[0].jarjestyksessa[0]
    loppu = jakso[-1].jarjestyksessa[-1]
    if not palasi:
        if koko or osa:
            viimeinen.huomautus = (
                f"Matka alkoi {_lyhyt_pvm(alku.pvm)} ({alku.lahto}), mutta paluuta lähtöpaikkaan "
                "ei löydy ajoista. Jos matka jatkui yön yli, päivärahat lasketaan "
                "matkavuorokausittain (24 h lähdöstä). Tarkista merkinnät."
            )
            viimeinen.varoitus = True
        return
    if not (alku.lahto_aika and loppu.paluu_aika):
        viimeinen.huomautus = (
            f"Usean päivän matka {_lyhyt_pvm(alku.pvm)}–{_lyhyt_pvm(loppu.pvm)}: päivärahat "
            "lasketaan matkavuorokausittain. Kirjaa lähtö- ja paluuaika, niin sovellus laskee ne."
        )
        viimeinen.varoitus = bool(koko or osa)
        return
    kesto = _kesto(_hetki(alku.pvm, alku.lahto_aika), _hetki(loppu.pvm, loppu.paluu_aika))
    enintaan_koko, enintaan_osa = odotetut_paivarahat(kesto)
    viimeinen.huomautus = (
        f"Usean päivän matka {_lyhyt_pvm(alku.pvm)} klo {alku.lahto_aika} – "
        f"{_lyhyt_pvm(loppu.pvm)} klo {loppu.paluu_aika} ({muotoile_kesto(kesto)}). "
        f"Matkavuorokausien mukaan enintään {_paivarahat_tekstina(enintaan_koko, enintaan_osa)}"
    )
    selitys = (
        " (viimeisen täyden matkavuorokauden ylitys: vähintään 2 h osapäiväraha, yli 6 h päiväraha)"
    )
    if (koko, osa) == (enintaan_koko, enintaan_osa):
        viimeinen.huomautus += ", ja merkinnät vastaavat sitä."
    elif koko > enintaan_koko or koko + osa > enintaan_koko + enintaan_osa:
        viimeinen.huomautus += (
            f", mutta merkitty {_paivarahat_tekstina(koko, osa)}. Tarkista merkinnät{selitys}."
        )
        viimeinen.varoitus = True
    else:
        # Vähemmän kuin voisi: ei riskiä verotuksessa, Valto päättää, hakeeko enemmän.
        viimeinen.huomautus += (
            f". Merkitty {_paivarahat_tekstina(koko, osa)}, eli vähemmän{selitys}."
        )


@dataclass
class Vuosi:
    """Vuoden ajot, päivärahat ja korvaus. hinta on None, jos vuodelle ei ole asetusta."""

    vuosi: int
    matkat: list[Matka]
    km: Decimal
    hinta: Decimal | None
    hinta_omalta_vuodelta: bool  # False: hinta on peritty aiemmalta vuodelta
    mittari_alku: int | None = None
    mittari_loppu: int | None = None
    lukittu: bool = False
    paivarahat: dict[date, str] = field(default_factory=dict)  # pvm → 'koko' | 'osa'
    # Päivärahojen euromäärät vuoden asetuksesta (None: asetus puuttuu)
    paivaraha_hinnat: dict[str, Decimal] | None = None
    paivaraha_hinnat_omalta_vuodelta: bool = True
    selitteet: dict[date, str] = field(default_factory=dict)  # pvm → päivärahan selite

    @cached_property
    def paivat(self) -> list[Paiva]:
        """Päivät uusimmasta vanhimpaan: ajopäivät ja päivät, joilla on vain päiväraha."""
        ajot: dict[date, list[Matka]] = {}
        for matka in self.matkat:
            ajot.setdefault(matka.pvm, []).append(matka)
        kaikki = [
            Paiva(pvm, ajot.get(pvm, []), self.paivarahat.get(pvm, ""), self.selitteet.get(pvm, ""))
            for pvm in sorted(set(ajot) | set(self.paivarahat))
        ]
        _tarkista_paivat(kaikki)
        for paiva in kaikki:
            if paiva.paivaraha and not paiva.matkat and not paiva.selite:
                paiva.huomautus = (
                    "Päivällä ei ole ajoja eikä selitettä. Kirjaa matkan kohde, tarkoitus, "
                    "kulkuneuvo ja kellonajat, jotta päivärahan peruste näkyy."
                )
                paiva.varoitus = True
        return kaikki[::-1]

    @property
    def paivarahavaroitukset(self) -> int:
        """Päivät, joiden päivärahamerkintä kannattaa tarkistaa ennen veroilmoitusta."""
        return sum(1 for p in self.paivat if p.varoitus)

    @property
    def kokopaivat(self) -> int:
        return sum(1 for laji in self.paivarahat.values() if laji == "koko")

    @property
    def osapaivat(self) -> int:
        return sum(1 for laji in self.paivarahat.values() if laji == "osa")

    @property
    def paivarahat_euroa(self) -> Decimal | None:
        if self.paivaraha_hinnat is None:
            return None
        return pyorista(
            self.kokopaivat * self.paivaraha_hinnat["koko"]
            + self.osapaivat * self.paivaraha_hinnat["osa"]
        )

    @property
    def korvaus(self) -> Decimal | None:
        return pyorista(self.km * self.hinta) if self.hinta is not None else None

    @property
    def auton_km(self) -> int | None:
        """Auton kaikki ajot vuoden aikana mittarilukemista (liike- ja yksityisajot)."""
        if self.mittari_alku is None or self.mittari_loppu is None:
            return None
        return self.mittari_loppu - self.mittari_alku

    @property
    def liikeosuus(self) -> Decimal | None:
        """Liikeajojen osuus auton kaikista ajoista, prosenttia yhdellä desimaalilla."""
        if not self.auton_km or self.auton_km <= 0:
            return None
        return (self.km / self.auton_km * 100).quantize(KYMMENYS, rounding=ROUND_HALF_UP)

    @property
    def yli_puolet(self) -> bool:
        """Liikeajoja yli 50 % auton ajoista (verrataan pyöristämättä)."""
        return bool(self.auton_km and self.auton_km > 0 and self.km * 2 > self.auton_km)

    @property
    def mittarit_ristiriidassa(self) -> bool:
        """Liikeajoja on kirjattu enemmän kuin auto on mittarin mukaan ajanut."""
        return self.auton_km is not None and self.auton_km > 0 and self.km > self.auton_km


def _nyt() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _tarkkuus(km: Decimal) -> Decimal:
    """Kilometrit yhdellä desimaalilla (182.0, 182.5) tai, jos tarvitaan, kahdella (7.17)."""
    return km.quantize(KYMMENYS) if km == km.quantize(KYMMENYS) else km.quantize(SADASOSA)


def lue_km(teksti: str) -> Decimal:
    """'182', '182,5', '7,17' tai '182 km' → Decimal enintään kahdella desimaalilla."""
    puhdas = teksti.strip().lower().removesuffix("km").strip().replace(" ", "").replace(",", ".")
    try:
        arvo = Decimal(puhdas)
        if not arvo.is_finite() or abs(arvo) > SUURIN_AJO * 10:
            raise ValueError("Kirjoita kilometrit numerona, esim. 182.")
    except ArithmeticError as virhe:  # InvalidOperation ja Overflow (esim. 1e1000000)
        raise ValueError(
            f"”{teksti.strip()}” ei ole kilometrimäärä. Kirjoita esim. 182."
        ) from virhe
    if arvo != arvo.quantize(SADASOSA):
        raise ValueError("Kirjoita kilometrit enintään kahdella desimaalilla, esim. 182,5.")
    return _tarkkuus(arvo)


def lue_mittari(teksti: str) -> int:
    puhdas = re.sub(r"\s", "", teksti.lower().removesuffix("km").strip())
    if not puhdas.isascii() or not puhdas.isdigit() or len(puhdas) > 8:
        raise ValueError("Kirjoita mittarilukema kokonaisina kilometreinä, esim. 48 210.")
    if int(puhdas) > SUURIN_MITTARI:
        raise ValueError("Kirjoita mittarilukema kokonaisina kilometreinä, esim. 48 210.")
    return int(puhdas)


def lue_lomake(arvot: dict[str, str]) -> tuple[Matka | None, dict[str, str]]:
    """Lomakkeen tekstit ajoksi. Kilometrit kirjoitetaan yhteen suuntaan; meno-paluussa ne
    tuplataan. Jos molemmat mittarilukemat on annettu, niiden erotus on koko matka."""
    virheet: dict[str, str] = {}
    try:
        pvm = date.fromisoformat(arvot.get("pvm", "").strip())
    except ValueError:
        pvm = None
        virheet["pvm"] = "Valitse päivämäärä."
    teksti = {k: arvot.get(k, "").strip() for k in ("lahto", "kohde", "tarkoitus", "ajoneuvo")}
    if not teksti["lahto"]:
        virheet["lahto"] = "Kirjoita, mistä lähdit."
    if not teksti["kohde"]:
        virheet["kohde"] = "Kirjoita, minne ajoit."
    if not teksti["tarkoitus"]:
        virheet["tarkoitus"] = "Kirjoita ajon tarkoitus, esim. Asiakastapaaminen."
    meno_paluu = arvot.get("meno_paluu", "").strip() == "1"
    ajat = {}
    for kentta in ("lahto_aika", "paluu_aika"):
        aika = arvot.get(kentta, "").strip()
        if aika and not KELLONAIKA.match(aika):
            virheet[kentta] = "Kirjoita kellonaika muodossa 08:30."
        ajat[kentta] = aika
    mittarit: dict[str, int | None] = {}
    for kentta in ("mittari_alku", "mittari_loppu"):
        mittarit[kentta] = None
        if arvot.get(kentta, "").strip():
            try:
                mittarit[kentta] = lue_mittari(arvot[kentta])
            except ValueError as virhe:
                virheet[kentta] = str(virhe)

    km = None
    km_teksti = arvot.get("km", "").strip()
    if km_teksti:
        try:
            km = lue_km(km_teksti) * (2 if meno_paluu else 1)
        except ValueError as virhe:
            virheet["km"] = str(virhe)
    alku, loppu = mittarit["mittari_alku"], mittarit["mittari_loppu"]
    if alku is not None and loppu is not None:
        if loppu <= alku:
            virheet["mittari_loppu"] = "Lopun mittarilukeman pitää olla suurempi kuin alun."
        else:
            erotus = Decimal(loppu - alku)
            if km is not None and abs(km - erotus) > 1:
                virheet["km"] = (
                    f"Mittarilukemien erotus on {erotus:.0f} km, mutta kilometreiksi on "
                    f"kirjoitettu {km.normalize():f} km. Tarkista, tai jätä kilometrit tyhjiksi."
                )
            km = erotus.quantize(KYMMENYS) if km is None else km
    elif (alku is None) != (loppu is None):
        puuttuva = "mittari_loppu" if loppu is None else "mittari_alku"
        virheet.setdefault(puuttuva, "Kirjoita molemmat mittarilukemat tai ei kumpaakaan.")
    if km is None and "km" not in virheet:
        virheet["km"] = "Kirjoita kilometrit."
    if virheet or pvm is None or km is None:
        return None, virheet
    return Matka(
        pvm=pvm,
        km=km,
        meno_paluu=meno_paluu,
        mittari_alku=alku,
        mittari_loppu=loppu,
        **teksti,
        **ajat,
    ), virheet


def tarkista(yhteys: sqlite3.Connection, matka: Matka) -> dict[str, str]:
    virheet: dict[str, str] = {}
    if matka.pvm > date.today():
        virheet["pvm"] = "Päivämäärä on tulevaisuudessa. Kirjaa ajo, kun se on ajettu."
    elif matka.pvm.year < ENSIMMAINEN_VUOSI:
        virheet["pvm"] = "Tarkista vuosi. Päivämäärä on liian kaukana menneisyydessä."
    if matka.pvm.year in tietokanta.lukitut_vuodet(yhteys):
        virheet["pvm"] = f"Vuosi {matka.pvm.year} on lukittu. Sille ei voi kirjata ajoja."
    if matka.km <= 0:
        virheet["km"] = "Kilometrien pitää olla yli nolla."
    elif matka.km > SUURIN_AJO:
        virheet["km"] = f"Yli {SUURIN_AJO:.0f} km yhdellä ajolla. Tarkista kilometrit."
    for kentta in ("lahto", "kohde", "tarkoitus", "ajoneuvo"):
        if len(getattr(matka, kentta)) > 200:
            virheet[kentta] = "Teksti on liian pitkä (enintään 200 merkkiä)."
    return virheet


def _arvot(matka: Matka) -> tuple:
    return (
        matka.pvm.isoformat(),
        matka.lahto.strip(),
        matka.kohde.strip(),
        format(matka.km, "f"),
        matka.tarkoitus.strip(),
        matka.ajoneuvo.strip(),
        int(matka.meno_paluu),
        matka.lahto_aika or None,
        matka.paluu_aika or None,
        matka.mittari_alku,
        matka.mittari_loppu,
    )


def kaksoiskappaleet(
    yhteys: sqlite3.Connection, matka: Matka, ohita_id: int | None = None
) -> list[Matka]:
    """Samana päivänä samaan kohteeseen kirjatut ajot ja ajot, joiden mittarilukemat menevät
    päällekkäin. Tallennus vaatii vahvistuksen."""
    loydetyt = []
    for toinen in listaa(yhteys, matka.pvm.year):
        if toinen.id == ohita_id:
            continue
        sama = toinen.pvm == matka.pvm and toinen.kohde.lower() == matka.kohde.strip().lower()
        paallekkain = (
            None not in (matka.mittari_alku, matka.mittari_loppu)
            and None not in (toinen.mittari_alku, toinen.mittari_loppu)
            and matka.mittari_alku < toinen.mittari_loppu
            and toinen.mittari_alku < matka.mittari_loppu
        )
        if sama or paallekkain:
            loydetyt.append(toinen)
    return loydetyt


def lisaa(yhteys: sqlite3.Connection, matka: Matka) -> int:
    virheet = tarkista(yhteys, matka)
    if virheet:
        raise KmVirhe(virheet)
    kursori = yhteys.execute(
        """INSERT INTO km_matkat (pvm, lahto, kohde, km, tarkoitus, ajoneuvo, meno_paluu,
               lahto_aika, paluu_aika, mittari_alku, mittari_loppu, luotu_aika)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (*_arvot(matka), _nyt()),
    )
    return kursori.lastrowid


def _lukittu(yhteys: sqlite3.Connection, matka: Matka, toiminto: str) -> None:
    if matka.pvm.year in tietokanta.lukitut_vuodet(yhteys):
        raise KmVirhe({"pvm": f"Vuosi {matka.pvm.year} on lukittu, joten ajoa ei voi {toiminto}."})


def muuta(yhteys: sqlite3.Connection, matka_id: int, matka: Matka) -> None:
    vanha = hae(yhteys, matka_id)
    if vanha is None:
        raise KmVirhe({"matka": "Ajoa ei löydy."})
    _lukittu(yhteys, vanha, "muuttaa")
    virheet = tarkista(yhteys, matka)
    if virheet:
        raise KmVirhe(virheet)
    yhteys.execute(
        """UPDATE km_matkat SET pvm = ?, lahto = ?, kohde = ?, km = ?, tarkoitus = ?,
               ajoneuvo = ?, meno_paluu = ?, lahto_aika = ?, paluu_aika = ?,
               mittari_alku = ?, mittari_loppu = ?
           WHERE id = ?""",
        (*_arvot(matka), matka_id),
    )


def poista(yhteys: sqlite3.Connection, matka_id: int) -> None:
    """Ajo ei ole tosite, joten virheellisen ajon saa poistaa, kunhan vuosi ei ole lukittu."""
    matka = hae(yhteys, matka_id)
    if matka is None:
        raise KmVirhe({"matka": "Ajoa ei löydy."})
    _lukittu(yhteys, matka, "poistaa")
    yhteys.execute("DELETE FROM km_matkat WHERE id = ?", (matka_id,))


def _matka(rivi: sqlite3.Row) -> Matka:
    return Matka(
        id=rivi["id"],
        pvm=date.fromisoformat(rivi["pvm"]),
        lahto=rivi["lahto"],
        kohde=rivi["kohde"],
        km=Decimal(rivi["km"]),
        tarkoitus=rivi["tarkoitus"],
        ajoneuvo=rivi["ajoneuvo"],
        meno_paluu=bool(rivi["meno_paluu"]),
        lahto_aika=rivi["lahto_aika"] or "",
        paluu_aika=rivi["paluu_aika"] or "",
        mittari_alku=rivi["mittari_alku"],
        mittari_loppu=rivi["mittari_loppu"],
    )


def hae(yhteys: sqlite3.Connection, matka_id: int) -> Matka | None:
    rivi = yhteys.execute("SELECT * FROM km_matkat WHERE id = ?", (matka_id,)).fetchone()
    return _matka(rivi) if rivi else None


def listaa(yhteys: sqlite3.Connection, vuosi: int) -> list[Matka]:
    """Vuoden ajot uusimmasta vanhimpaan."""
    rivit = yhteys.execute(
        "SELECT * FROM km_matkat WHERE substr(pvm, 1, 4) = ? ORDER BY pvm DESC, id DESC",
        (str(vuosi),),
    ).fetchall()
    return [_matka(r) for r in rivit]


def vuodet(yhteys: sqlite3.Connection) -> set[int]:
    rivit = yhteys.execute(
        "SELECT substr(pvm, 1, 4) FROM km_matkat UNION SELECT substr(pvm, 1, 4) FROM paivarahat"
    ).fetchall()
    return {int(r[0]) for r in rivit}


def ajoneuvot(yhteys: sqlite3.Connection) -> list[str]:
    """Aiemmin käytetyt ajoneuvot, viimeksi käytetty ensin (lomakkeen ehdotukset)."""
    rivit = yhteys.execute(
        """SELECT ajoneuvo FROM km_matkat WHERE ajoneuvo <> ''
           GROUP BY ajoneuvo ORDER BY MAX(pvm) DESC, MAX(id) DESC"""
    ).fetchall()
    return [r[0] for r in rivit]


MITTARIASETUS = "auton_mittarilukemat"


def ehdotettu_alkulukema(yhteys: sqlite3.Connection, vuosi: int) -> int | None:
    """Edellisen vuoden lopun lukema on tämän vuoden alun lukema."""
    return mittarilukemat(yhteys, vuosi - 1)["loppu"]


def mittarilukemat(yhteys: sqlite3.Connection, vuosi: int) -> dict[str, int | None]:
    """Vuoden alun ja lopun mittarilukemat. Ei peritä muilta vuosilta."""
    rivi = yhteys.execute(
        "SELECT arvo FROM asetukset WHERE avain = ? AND vuosi = ?", (MITTARIASETUS, vuosi)
    ).fetchone()
    arvo = json.loads(rivi["arvo"]) if rivi else {}
    return {"alku": arvo.get("alku"), "loppu": arvo.get("loppu")}


def tallenna_mittarilukemat(
    yhteys: sqlite3.Connection, vuosi: int, alku: int | None, loppu: int | None
) -> None:
    if vuosi in tietokanta.lukitut_vuodet(yhteys):
        raise KmVirhe({"mittari": f"Vuosi {vuosi} on lukittu."})
    if alku is not None and loppu is not None and loppu <= alku:
        raise KmVirhe({"mittari": "Vuoden lopun lukeman pitää olla suurempi kuin alun."})
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES (?, ?, ?)",
        (MITTARIASETUS, vuosi, json.dumps({"alku": alku, "loppu": loppu})),
    )


def paivarahat(yhteys: sqlite3.Connection, vuosi: int) -> dict[date, str]:
    rivit = yhteys.execute(
        "SELECT pvm, laji FROM paivarahat WHERE substr(pvm, 1, 4) = ? ORDER BY pvm",
        (str(vuosi),),
    ).fetchall()
    return {date.fromisoformat(r["pvm"]): r["laji"] for r in rivit}


def aseta_paivaraha(
    yhteys: sqlite3.Connection, pvm: date, laji: str, selite: str | None = None
) -> None:
    """Päivän päiväraha: 'koko', 'osa' tai '' (ei päivärahaa). Valto päättää itse, täyttyvätkö
    ehdot. Päivällä on enintään yksi merkintä, joten sama päivä ei voi tulla kahdesti.

    selite: matkan kuvaus (None = ennallaan). Päivälle, jolla ei ole autoajoja, selite on
    pakollinen, koska muuten päivärahan perustetta ei näe mistään."""
    if selite is not None:
        selite = " ".join(selite.split())
        if len(selite) > SUURIN_SELITE:
            raise KmVirhe(
                {"paivaraha": f"Selite on liian pitkä (enintään {SUURIN_SELITE} merkkiä)."}
            )
    if laji not in ("", *PAIVARAHALAJIT):
        raise KmVirhe({"paivaraha": "Valitse päiväraha, osapäiväraha tai ei päivärahaa."})
    if pvm > date.today():
        raise KmVirhe({"paivaraha": "Päivä on tulevaisuudessa. Kirjaa päiväraha matkan jälkeen."})
    if pvm.year < ENSIMMAINEN_VUOSI:
        raise KmVirhe({"paivaraha": "Tarkista vuosi. Päivämäärä on liian kaukana menneisyydessä."})
    if pvm.year in tietokanta.lukitut_vuodet(yhteys):
        raise KmVirhe({"paivaraha": f"Vuosi {pvm.year} on lukittu. Päivärahoja ei voi muuttaa."})
    if laji:
        if selite is None:
            vanha = yhteys.execute(
                "SELECT selite FROM paivarahat WHERE pvm = ?", (pvm.isoformat(),)
            ).fetchone()
            selite = vanha["selite"] if vanha else ""
        ajoja = yhteys.execute(
            "SELECT COUNT(*) FROM km_matkat WHERE pvm = ?", (pvm.isoformat(),)
        ).fetchone()[0]
        if not ajoja and not selite:
            raise KmVirhe(
                {
                    "paivaraha": "Päivällä ei ole ajoja. Kirjoita selitteeseen matkan kohde, "
                    "tarkoitus, kulkuneuvo ja kellonajat."
                }
            )
        yhteys.execute(
            """INSERT INTO paivarahat (pvm, laji, luotu_aika, selite) VALUES (?, ?, ?, ?)
               ON CONFLICT (pvm) DO UPDATE SET laji = excluded.laji, selite = excluded.selite""",
            (pvm.isoformat(), laji, _nyt(), selite),
        )
    else:
        yhteys.execute("DELETE FROM paivarahat WHERE pvm = ?", (pvm.isoformat(),))


def paivarahaselitteet(yhteys: sqlite3.Connection, vuosi: int) -> dict[date, str]:
    rivit = yhteys.execute(
        "SELECT pvm, selite FROM paivarahat WHERE substr(pvm, 1, 4) = ? AND selite <> ''",
        (str(vuosi),),
    ).fetchall()
    return {date.fromisoformat(r["pvm"]): r["selite"] for r in rivit}


def kopioi_paiva(yhteys: sqlite3.Connection, lahde: date, kohde: date) -> int:
    """Kopioi päivän ajot toiselle päivälle (esim. sama työmaa monta päivää peräkkäin).
    Mittarilukemia ei kopioida, koska ne ovat joka ajolla eri. Päivärahaa ei kopioida: Valto
    päättää sen päiväkohtaisesti. Kaikki tai ei mitään. Palauttaa kopioitujen ajojen määrän."""
    if kohde == lahde:
        raise KmVirhe({"kopioi": "Valitse eri päivä kuin se, jolta kopioit."})
    # Tarkistukset transaktion sisällä, jotta tuplaklikkaus ei kopioi ajoja kahdesti.
    yhteys.execute("BEGIN IMMEDIATE")
    try:
        matkat = [m for m in listaa(yhteys, lahde.year) if m.pvm == lahde]
        if not matkat:
            raise KmVirhe({"kopioi": "Päivällä ei ole ajoja, joita kopioida."})
        if any(m.pvm == kohde for m in listaa(yhteys, kohde.year)):
            raise KmVirhe(
                {
                    "kopioi": f"Päivällä {kohde.day}.{kohde.month}.{kohde.year} on jo ajoja. "
                    "Kopioi vain päivälle, jolla ei ole ajoja, tai lisää ajot yksitellen."
                }
            )
        for matka in sorted(matkat, key=lambda m: m.id or 0):
            kopio = replace(matka, id=None, pvm=kohde, mittari_alku=None, mittari_loppu=None)
            virheet = tarkista(yhteys, kopio)
            if virheet:
                raise KmVirhe({"kopioi": next(iter(virheet.values()))})
            lisaa(yhteys, kopio)
    except BaseException:
        yhteys.execute("ROLLBACK")
        raise
    yhteys.execute("COMMIT")
    return len(matkat)


def _paivaraha_hinnat(yhteys: sqlite3.Connection, vuosi: int) -> tuple[dict | None, bool]:
    """Vuoden päivärahat euroina asetuksesta ({'koko': 54, 'osa': 25}) ja onko arvo vuoden
    oma. Puuttuva tai rikkinäinen asetus: (None, False)."""
    try:
        arvo = tietokanta.hae_asetus(yhteys, "paivarahat", vuosi)
        hinnat = {"koko": Decimal(str(arvo["kokopaiva"])), "osa": Decimal(str(arvo["osapaiva"]))}
        if any(not h.is_finite() or h < 0 for h in hinnat.values()):
            raise InvalidOperation
    except (tietokanta.AsetusPuuttuu, InvalidOperation, KeyError, TypeError, ValueError):
        return None, False
    return hinnat, tietokanta.onko_vuoden_oma(yhteys, "paivarahat", vuosi)


def yhteenveto(yhteys: sqlite3.Connection, vuosi: int) -> Vuosi:
    matkat = listaa(yhteys, vuosi)
    try:
        hinta = Decimal(str(tietokanta.hae_asetus(yhteys, "km_korvaus", vuosi)))
        if not hinta.is_finite() or hinta < 0:
            raise InvalidOperation
        oma = tietokanta.onko_vuoden_oma(yhteys, "km_korvaus", vuosi)
    except (tietokanta.AsetusPuuttuu, InvalidOperation):  # puuttuva tai rikkinäinen asetus
        hinta, oma = None, False
    lukemat = mittarilukemat(yhteys, vuosi)
    paivaraha_hinnat, paivaraha_oma = _paivaraha_hinnat(yhteys, vuosi)
    return Vuosi(
        vuosi=vuosi,
        matkat=matkat,
        km=_tarkkuus(sum((m.km for m in matkat), NOLLA)),
        hinta=hinta,
        hinta_omalta_vuodelta=oma,
        mittari_alku=lukemat["alku"],
        mittari_loppu=lukemat["loppu"],
        lukittu=vuosi in tietokanta.lukitut_vuodet(yhteys),
        paivarahat=paivarahat(yhteys, vuosi),
        paivaraha_hinnat=paivaraha_hinnat,
        paivaraha_hinnat_omalta_vuodelta=paivaraha_oma,
        selitteet=paivarahaselitteet(yhteys, vuosi),
    )


def muotoile_km(maara: Decimal | int) -> str:
    """Decimal('1204.5') → '1 204,5 km', Decimal('182.0') → '182 km', '7.17' → '7,17 km'."""
    maara = Decimal(maara)
    if maara == maara.to_integral():
        desimaalit = 0
    else:
        desimaalit = 1 if maara == maara.quantize(KYMMENYS) else 2
    teksti = format(maara, f",.{desimaalit}f").replace(",", VALI).replace(".", ",")
    return f"{teksti}{VALI}km"
