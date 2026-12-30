"""Saapuneet-kansion kuitit: tunnistus, luenta taustalla, hyväksyntä ja arkistointi.

Alkuperäistä tiedostoa ei koskaan muokata eikä poisteta (ehdoton sääntö 4): se siirretään
arkistoon hyväksynnän yhteydessä ja nimetään uudelleen, esim. 2026/2026-11-03_045_Bauhaus.jpg.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app import luenta, tietokanta, tositteet
from app.alv import Rivi, tarkista_summat
from app.asetukset import arkisto_polku, oma_yritys, saapuneet_polku
from app.rahat import SummaVirhe, lue_prosentti, muotoile
from app.tositteet import TositeVirhe, UusiTosite

KESKEN = ("odottaa", "luettu", "epäonnistui")
KESKEN_SQL = "('odottaa', 'luettu', 'epäonnistui')"
VALIAIKAINEN = ".kesken"  # arkistokopion pääte ennen kuin tosite on tallennettu
KESKEN_IKA_S = 300  # vanhempi .kesken-kopio on kaatuneen hyväksynnän jäänne

loki = logging.getLogger("kirjanpito.saapuneet")


@dataclass
class Saapunut:
    id: int
    tiedostonimi: str
    tila: str
    ehdotus: dict | None
    virhe: str | None
    malli: str | None
    tosite_id: int | None
    arkistopolku: str | None

    @property
    def polku(self) -> Path:
        return saapuneet_polku() / self.tiedostonimi

    @property
    def on_pdf(self) -> bool:
        return self.polku.suffix.lower() == ".pdf"

    @property
    def epavarmat(self) -> dict[str, str]:
        """Kenttä → syy. Sama kenttä voi esiintyä useasti; syyt yhdistetään."""
        tulos: dict[str, str] = {}
        for kohta in (self.ehdotus or {}).get("epavarmat_kentat", []):
            kentta, syy = kohta.get("kentta", ""), kohta.get("syy", "")
            tulos[kentta] = f"{tulos[kentta]} {syy}".strip() if kentta in tulos else syy
        return tulos

    @property
    def vastapuoli(self) -> str:
        return (self.ehdotus or {}).get("vastapuoli") or self.tiedostonimi

    @property
    def pvm(self) -> date | None:
        try:
            return date.fromisoformat((self.ehdotus or {}).get("pvm") or "")
        except ValueError:
            return None

    @property
    def on_myynti(self) -> bool:
        return (self.ehdotus or {}).get("tyyppi") == "myynti"

    @property
    def loppusumma(self) -> Decimal | None:
        try:
            return Decimal((self.ehdotus or {}).get("loppusumma") or "")
        except InvalidOperation:
            return None


@dataclass
class Synkronointi:
    kesken: list[Saapunut] = field(default_factory=list)
    # Tiedostot, joiden sisältö on jo kirjattu tai hylätty aiemmin: (tiedosto, aiempi käsittely)
    kaksoiskappaleet: list[tuple[Path, Saapunut]] = field(default_factory=list)
    virheet: list[str] = field(default_factory=list)


def _nyt() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _saapunut(rivi: sqlite3.Row) -> Saapunut:
    return Saapunut(
        id=rivi["id"],
        tiedostonimi=rivi["tiedostonimi"],
        tila=rivi["tila"],
        ehdotus=_ehdotus(rivi["ehdotus"]),
        virhe=rivi["virhe"],
        malli=rivi["malli"],
        tosite_id=rivi["tosite_id"],
        arkistopolku=rivi["arkistopolku"],
    )


def _ehdotus(teksti: str | None) -> dict | None:
    """Tallennettu ehdotus luetaan aina saman tarkistuksen läpi; rikkinäinen = ei ehdotusta."""
    if not teksti:
        return None
    try:
        return luenta.normalisoi(json.loads(teksti))
    except (json.JSONDecodeError, luenta.LuentaVirhe):
        return None


def hae(yhteys: sqlite3.Connection, saapunut_id: int) -> Saapunut | None:
    rivi = yhteys.execute("SELECT * FROM saapuneet WHERE id = ?", (saapunut_id,)).fetchone()
    return _saapunut(rivi) if rivi else None


def tarkiste(polku: Path) -> str:
    h = hashlib.sha256()
    with polku.open("rb") as tiedosto:
        for pala in iter(lambda: tiedosto.read(1 << 16), b""):
            h.update(pala)
    return h.hexdigest()


def tiedostot() -> list[Path]:
    """Saapuneet-kansion tuetut tiedostot vanhimmasta uusimpaan. Piilotiedostot ohitetaan."""
    kansio = saapuneet_polku()
    if not kansio.is_dir():
        return []
    loydetyt = [
        p
        for p in kansio.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in luenta.TUETUT
    ]
    return sorted(loydetyt, key=lambda p: (p.stat().st_mtime, p.name))


def synkronoi(yhteys: sqlite3.Connection) -> Synkronointi:
    """Lisää uudet tiedostot tauluun ja palauttaa käsittelemättömät kansiossa olevat kuitit."""
    korjaa_keskeneraiset(yhteys)
    tulos = Synkronointi()
    kansiossa: dict[int, str] = {}
    for polku in tiedostot():
        try:
            summa = tarkiste(polku)
        except OSError:
            tulos.virheet.append(
                f"Tiedostoa {polku.name} ei voitu lukea. Avaa iCloud Drive Finderissa, "
                "jotta tiedosto latautuu tälle koneelle."
            )
            continue
        # OR IGNORE: rinnakkainen synkronointi (sivu + HTMX-päivitys) ei kaadu samaan tarkisteeseen.
        yhteys.execute(
            """INSERT OR IGNORE INTO saapuneet (tiedostonimi, tarkiste, tila, luotu_aika)
               VALUES (?, ?, 'odottaa', ?)""",
            (polku.name, summa, _nyt()),
        )
        rivi = yhteys.execute("SELECT * FROM saapuneet WHERE tarkiste = ?", (summa,)).fetchone()
        if rivi["tila"] in KESKEN:
            if rivi["tiedostonimi"] != polku.name:
                yhteys.execute(
                    "UPDATE saapuneet SET tiedostonimi = ? WHERE id = ?", (polku.name, rivi["id"])
                )
            kansiossa[rivi["id"]] = polku.name
        else:
            tulos.kaksoiskappaleet.append((polku, _saapunut(rivi)))
    if kansiossa:
        paikat = ",".join("?" * len(kansiossa))
        rivit = yhteys.execute(
            f"SELECT * FROM saapuneet WHERE id IN ({paikat}) ORDER BY luotu_aika, id",
            list(kansiossa),
        ).fetchall()
        tulos.kesken = [_saapunut(r) for r in rivit]
    return tulos


def odottavia(yhteys: sqlite3.Connection) -> int:
    """Käsittelemättömät kuitit, joiden tiedosto on yhä kansiossa (sivupalkin määrämerkki).
    Ei laske tarkisteita, joten kevyt; poistettu tai muokattu tiedosto ei jää lukuun."""
    kansio = saapuneet_polku()
    # Joukko: kansiossa muokattu tiedosto saa uuden rivin samalla nimellä, mutta on yksi kuitti.
    return len(
        {
            r["tiedostonimi"]
            for r in yhteys.execute(
                f"SELECT tiedostonimi FROM saapuneet WHERE tila IN {KESKEN_SQL}"
            )
            if (kansio / r["tiedostonimi"]).is_file()
        }
    )


# --- Luenta ------------------------------------------------------------------------------

_taustaluenta = threading.Lock()


def _kannat(yhteys: sqlite3.Connection) -> list[str]:
    """Tämän ja edellisen vuoden ALV-kannat, jotta vuodenvaihteen kuititkin tunnistetaan."""
    vuosi = date.today().year
    kannat: set[Decimal] = set()
    for v in (vuosi - 1, vuosi):
        try:
            kannat |= set(tietokanta.alv_kannat(yhteys, v))
        except tietokanta.AsetusPuuttuu:
            continue
    return [format(k, "f") for k in sorted(kannat, reverse=True)]


def lue_odottavat(asiakas=None) -> int:
    """Lukee kaikki odottavat kuitit, joiden tiedosto on kansiossa. Palauttaa luettujen määrän.

    Ajetaan taustasäikeessä. Lukko varmistaa, että sama kuitti ei mene luentaan kahdesti.
    """
    if not _taustaluenta.acquire(blocking=False):
        return 0
    luettu = 0
    try:
        yhteys = tietokanta.yhdista()
        try:
            kululajit = tietokanta.kululajit(yhteys)
            kannat = _kannat(yhteys)
            while True:
                odottavat = [
                    s
                    for s in (
                        _saapunut(r)
                        for r in yhteys.execute(
                            "SELECT * FROM saapuneet WHERE tila = 'odottaa' ORDER BY id"
                        )
                    )
                    if s.polku.is_file()
                ]
                if not odottavat:
                    break
                for saapunut in odottavat:
                    _lue_yksi(yhteys, saapunut, kululajit, kannat, asiakas)
                    luettu += 1
        finally:
            yhteys.close()
    finally:
        _taustaluenta.release()
    return luettu


def _lue_yksi(yhteys, saapunut: Saapunut, kululajit, kannat, asiakas) -> None:
    try:
        tulos = luenta.lue(
            saapunut.polku, kululajit, kannat, asiakas=asiakas, oma_yritys=oma_yritys()
        )
    except Exception as virhe:  # yksi rikkinäinen kuitti ei saa pysäyttää muiden luentaa
        if isinstance(virhe, luenta.LuentaVirhe):
            viesti = str(virhe)
        else:
            loki.exception("odottamaton virhe luennassa")
            viesti = "Odottamaton virhe. Yritä lukea uudelleen tai kirjaa tiedot itse."
        yhteys.execute(
            """UPDATE saapuneet SET tila = 'epäonnistui', virhe = ?, luettu_aika = ?
               WHERE id = ? AND tila = 'odottaa'""",
            (viesti, _nyt(), saapunut.id),
        )
        return
    yhteys.execute(
        """UPDATE saapuneet SET tila = 'luettu', ehdotus = ?, virhe = NULL, malli = ?,
               syote_tokenit = ?, tuloste_tokenit = ?, luettu_aika = ?
           WHERE id = ? AND tila = 'odottaa'""",
        (
            json.dumps(tulos.ehdotus, ensure_ascii=False),
            tulos.malli,
            tulos.syote_tokenit,
            tulos.tuloste_tokenit,
            _nyt(),
            saapunut.id,
        ),
    )


def kaynnista_taustaluenta() -> None:
    """Käynnistää luennan taustalla, jos se ei jo ole käynnissä."""
    if _taustaluenta.locked():
        return
    threading.Thread(target=lue_odottavat, name="kuitin-luenta", daemon=True).start()


def luenta_kaynnissa() -> bool:
    return _taustaluenta.locked()


def lue_uudelleen(yhteys: sqlite3.Connection, saapunut_id: int) -> None:
    yhteys.execute(
        """UPDATE saapuneet SET tila = 'odottaa', virhe = NULL, ehdotus = NULL
           WHERE id = ? AND tila IN ('luettu', 'epäonnistui')""",
        (saapunut_id,),
    )


# --- Ehdotus lomakkeelle -----------------------------------------------------------------


def _pilkuksi(summa: str | None) -> str:
    return (summa or "").replace(".", ",")


def _kanta(teksti: str) -> str:
    try:
        return format(lue_prosentti(teksti), "f")
    except SummaVirhe:
        return teksti


def lomakearvot(saapunut: Saapunut) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Clauden ehdotus uuden tositteen lomakkeen arvoiksi. Valto tarkistaa ja muokkaa ne."""
    e = saapunut.ehdotus or {}
    pvm = e.get("pvm") or ""
    # Kortilla, käteisellä tai mobiilimaksulla maksettu kuitti on maksettu ostopäivänä.
    maksettu = e.get("maksutapa") in ("kortti", "käteinen", "mobiilimaksu")
    arvot = {
        "tyyppi": e.get("tyyppi") if e.get("tyyppi") in ("osto", "myynti") else "osto",
        "pvm": pvm,
        "maksupvm": pvm if maksettu else "",
        "vastapuoli": e.get("vastapuoli") or "",
        "kululaji": e.get("kululaji_ehdotus") or "",
        "kuvaus": e.get("kuvaus") or "",
        "laskunumero": e.get("laskunumero") or "",
        "erapaiva": e.get("erapaiva") or "",
        "hyvitettava": e.get("hyvitettava_laskunumero") or "",
        "loppusumma": _pilkuksi(e.get("loppusumma")),
        "korvaa": "",
    }
    if arvot["tyyppi"] == "myynti":
        # Maksuperuste: myyntilasku on tuloa vasta, kun asiakas maksaa.
        arvot["kululaji"] = "Myyntitulot"
        arvot["maksupvm"] = ""
    rivit = [
        {
            "kuvaus": "",
            "summa": _pilkuksi(r.get("verollinen")),
            "alv": _kanta(r.get("alv_prosentti", "")),
            "osuus": "100",
        }
        for r in e.get("rivit", [])
    ]
    return arvot, rivit


def kuitin_tarkistukset(saapunut: Saapunut) -> list[str]:
    """Varoitukset kuitin omista luvuista: täsmääkö sen ALV-erittely ja loppusumma."""
    e = saapunut.ehdotus or {}
    rivit = []
    for r in e.get("rivit", []):
        try:
            rivit.append(
                Rivi(
                    kuvaus="",
                    verollinen=Decimal(r["verollinen"]),
                    alv_prosentti=Decimal(r["alv_prosentti"]),
                    alv_euro=Decimal(r["alv_euro"]),
                    veroton=Decimal(r["veroton"]),
                )
            )
        except (InvalidOperation, KeyError, TypeError):
            return ["Kuitin ALV-erittelyä ei saatu luettua numeroina. Tarkista rivit."]
        if not all(
            x.is_finite()
            for x in (
                rivit[-1].verollinen,
                rivit[-1].alv_euro,
                rivit[-1].veroton,
                rivit[-1].alv_prosentti,
            )
        ):
            return ["Kuitin ALV-erittelyä ei saatu luettua numeroina. Tarkista rivit."]
    try:
        loppusumma = Decimal(e["loppusumma"]) if e.get("loppusumma") else None
    except (InvalidOperation, TypeError):
        loppusumma = None
    if loppusumma is not None and not loppusumma.is_finite():
        loppusumma = None
    varoitukset = [v.replace("Rivi", "Kuitin rivi") for v in tarkista_summat(rivit, loppusumma)]
    if not rivit:
        varoitukset.append("Kuitista ei löytynyt summia. Kirjoita rivit itse.")
    return varoitukset


# --- Hyväksyntä ja arkistointi ------------------------------------------------------------


def _nimeksi(vastapuoli: str) -> str:
    """Vastapuoli tiedostonimeen: kirjaimet ja numerot, muut merkit viivoiksi."""
    vastapuoli = unicodedata.normalize("NFC", vastapuoli)
    nimi = re.sub(r"[^\w]+", "-", vastapuoli, flags=re.UNICODE).strip("-_")
    return nimi[:40].rstrip("-_") or "tosite"


def _vapaa_nimi(polku: Path) -> Path:
    """Ei koskaan ylikirjoiteta: lisätään -2, -3 … jos nimi on jo käytössä."""
    # lexists: myös rikkinäinen symlink varaa nimen (exists() palauttaisi False).
    if not os.path.lexists(polku):
        return polku
    n = 2
    while os.path.lexists(ehdokas := polku.with_stem(f"{polku.stem}-{n}")):
        n += 1
    return ehdokas


SUURIN_TIEDOSTO = 25 * 1024 * 1024  # tavua; isompi ei ole kuitti eikä lasku


def lisaa_tiedosto(nimi: str, data: bytes) -> Path:
    """Selaimesta lisätty kuitti tai lasku Saapuneet-kansioon. Olemassa olevaa ei ylikirjoiteta.

    Tiedosto kirjoitetaan ensin piilonimellä ja liitetään lopulliseen nimeen vasta valmiina,
    joten synkronointi ei koskaan näe puolikasta tiedostoa.
    """
    perusnimi = unicodedata.normalize("NFC", nimi.replace("\\", "/").rsplit("/", 1)[-1]).strip()
    paate = Path(perusnimi).suffix.lower()
    if paate not in luenta.TUETUT:
        raise TositeVirhe(
            {
                "tiedosto": f"Tiedostomuotoa {paate or '(ei päätettä)'} ei tueta. "
                "Lisää PDF tai kuva (JPG, PNG, HEIC)."
            }
        )
    if not data:
        raise TositeVirhe({"tiedosto": f"{perusnimi} on tyhjä."})
    if len(data) > SUURIN_TIEDOSTO:
        raise TositeVirhe({"tiedosto": f"{perusnimi} on liian iso (yli 25 Mt)."})
    if paate == ".pdf" and not data.startswith(b"%PDF"):
        raise TositeVirhe({"tiedosto": f"{perusnimi} ei ole PDF-tiedosto."})
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True, exist_ok=True)
    kahva, nimi_tmp = tempfile.mkstemp(dir=kansio, prefix=".lataus-", suffix=paate)
    valiaikainen = Path(nimi_tmp)
    try:
        with os.fdopen(kahva, "wb") as tiedosto:
            tiedosto.write(data)
        while True:
            kohde = _vapaa_nimi(kansio / f"{_nimeksi(Path(perusnimi).stem)}{paate}")
            try:
                os.link(valiaikainen, kohde)  # epäonnistuu, jos nimi ehdittiin ottaa
            except FileExistsError:
                continue
            return kohde
    except OSError as virhe:
        loki.warning("tiedoston lisäys epäonnistui: %s", type(virhe).__name__)
        raise TositeVirhe(
            {"tiedosto": f"{perusnimi} ei tallentunut Saapuneisiin. Onko levy täynnä?"}
        ) from virhe
    finally:
        valiaikainen.unlink(missing_ok=True)


def _tarkiste_rivilta(yhteys: sqlite3.Connection, saapunut_id: int) -> str:
    return yhteys.execute("SELECT tarkiste FROM saapuneet WHERE id = ?", (saapunut_id,)).fetchone()[
        "tarkiste"
    ]


def hyvaksy(yhteys: sqlite3.Connection, saapunut_id: int, tosite: UusiTosite) -> int:
    """Tallentaa tositteen ja arkistoi kuitin niin, ettei kaatuminen missään vaiheessa
    kadota tiedostoa tai jätä numeroa ilman tositetta:

    1. Transaktion sisällä kuitista tehdään arkistoon kopio väliaikaisella nimellä ja kopion
       tarkiste verrataan alkuperäiseen.
    2. COMMIT: tosite, numero ja arkistopolku tallentuvat.
    3. Kopio nimetään lopulliseksi ja alkuperäinen poistetaan Saapuneista.
    Jos kaatuminen osuu vaiheiden 2 ja 3 väliin, korjaa_keskeneraiset viimeistelee sen.
    """
    saapunut = hae(yhteys, saapunut_id)
    if saapunut is None or saapunut.tila not in KESKEN:
        raise TositeVirhe({"tosite": "Kuitti on jo käsitelty."})
    lahde = saapunut.polku
    if not lahde.is_file():
        raise TositeVirhe({"tosite": f"Tiedostoa {saapunut.tiedostonimi} ei enää löydy."})
    alkuperainen = _tarkiste_rivilta(yhteys, saapunut_id)
    arkisto = arkisto_polku()
    kopio: dict[str, Path] = {}

    def arkistoi(vuosi: int, numero: int) -> str:
        nimi = f"{tosite.pvm.isoformat()}_{numero:03d}_{_nimeksi(tosite.vastapuoli)}"
        kohde = _vapaa_nimi(arkisto / str(vuosi) / f"{nimi}{lahde.suffix.lower()}")
        valiaikainen = kohde.with_name(f".{kohde.name}{VALIAIKAINEN}")
        kohde.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(lahde, valiaikainen)
        except OSError as virhe:
            raise TositeVirhe({"tosite": f"Tiedostoa {lahde.name} ei voitu kopioida."}) from virhe
        kopio["kohde"], kopio["valiaikainen"] = kohde, valiaikainen
        if tarkiste(valiaikainen) != alkuperainen:
            raise TositeVirhe({"tosite": "Kuitti muuttui kesken hyväksynnän. Avaa se uudelleen."})
        return kohde.relative_to(arkisto).as_posix()

    def jalkeen(tosite_id: int) -> None:
        kursori = yhteys.execute(
            f"""UPDATE saapuneet SET tila = 'hyväksytty', tosite_id = ?, arkistopolku = ?,
                   kasitelty_aika = ? WHERE id = ? AND tila IN {KESKEN_SQL}""",
            (tosite_id, kopio["kohde"].relative_to(arkisto).as_posix(), _nyt(), saapunut_id),
        )
        if kursori.rowcount != 1:
            raise TositeVirhe({"tosite": "Kuitti on jo käsitelty."})

    # Lähde "ai" vain, jos Clauden ehdotus oli pohjana; muuten Valto kirjasi tiedot itse.
    tosite.lahde = "ai" if saapunut.ehdotus else "käsin"
    try:
        tosite_id = tositteet.tallenna_hyvaksyttyna(yhteys, tosite, arkistoi, jalkeen)
    except BaseException:
        if "valiaikainen" in kopio:
            kopio["valiaikainen"].unlink(missing_ok=True)  # oma kopio; alkuperäinen ennallaan
        raise
    _viimeistele(kopio["valiaikainen"], kopio["kohde"], lahde)
    return tosite_id


def _viimeistele(valiaikainen: Path, kohde: Path, lahde: Path | None) -> None:
    """Väliaikainen kopio lopulliseksi ja alkuperäinen pois Saapuneista (siirron loppuosa)."""
    try:
        valiaikainen.rename(kohde)
        if lahde is not None and lahde.is_file() and tarkiste(lahde) == tarkiste(kohde):
            lahde.unlink()
    except OSError:
        loki.exception("arkistoinnin viimeistely jäi kesken; korjataan seuraavalla avauksella")


def korjaa_keskeneraiset(yhteys: sqlite3.Connection) -> None:
    """Viimeistelee kaatumisen takia kesken jääneet arkistoinnit.

    Väliaikainen kopio, jonka lopullinen nimi on tositteella: nimetään lopulliseksi.
    Väliaikainen kopio ilman tositetta: tallennus ei toteutunut, joten kopio poistetaan
    (alkuperäinen on yhä Saapuneissa).
    """
    arkisto = arkisto_polku()
    if not arkisto.is_dir():
        return
    for valiaikainen in arkisto.glob(f"*/.*{VALIAIKAINEN}"):
        kohde = valiaikainen.with_name(valiaikainen.name[1 : -len(VALIAIKAINEN)])
        polku = kohde.relative_to(arkisto).as_posix()
        tallennettu = yhteys.execute(
            "SELECT 1 FROM tositteet WHERE tiedosto = ?", (polku,)
        ).fetchone()
        if tallennettu and not kohde.exists():
            rivi = yhteys.execute(
                "SELECT tiedostonimi FROM saapuneet WHERE arkistopolku = ?", (polku,)
            ).fetchone()
            lahde = saapuneet_polku() / rivi["tiedostonimi"] if rivi else None
            _viimeistele(valiaikainen, kohde, lahde)
        elif not tallennettu and _vanha(valiaikainen):
            # Tuore kopio voi kuulua juuri käynnissä olevaan hyväksyntään: ei kosketa.
            valiaikainen.unlink(missing_ok=True)


def _vanha(polku: Path) -> bool:
    try:
        return time.time() - polku.stat().st_mtime >= KESKEN_IKA_S
    except FileNotFoundError:
        return False


def hylkaa(yhteys: sqlite3.Connection, saapunut_id: int) -> None:
    """Tiedosto ei ole tosite: siirretään arkiston Hylätyt-kansioon (ei poisteta)."""
    saapunut = hae(yhteys, saapunut_id)
    if saapunut is None or saapunut.tila not in KESKEN:
        raise TositeVirhe({"tosite": "Kuitti on jo käsitelty."})
    yhteys.execute("BEGIN IMMEDIATE")
    try:
        kohde = None
        if saapunut.polku.is_file():
            kohde = _vapaa_nimi(arkisto_polku() / "Hylätyt" / saapunut.tiedostonimi)
        kursori = yhteys.execute(
            f"""UPDATE saapuneet SET tila = 'hylätty', arkistopolku = ?, kasitelty_aika = ?
               WHERE id = ? AND tila IN {KESKEN_SQL}""",
            (kohde.relative_to(arkisto_polku()).as_posix() if kohde else None, _nyt(), saapunut_id),
        )
        if kursori.rowcount != 1:
            raise TositeVirhe({"tosite": "Kuitti on jo käsitelty."})
        if kohde is not None:
            kohde.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(saapunut.polku, kohde)
        yhteys.execute("COMMIT")
    except BaseException:
        yhteys.execute("ROLLBACK")
        raise


def siirra_kaksoiskappale(yhteys: sqlite3.Connection, tiedostonimi: str) -> None:
    """Jo kirjatun tai hylätyn kuitin uusi kopio siirretään arkiston Kaksoiskappaleet-kansioon.
    Siirretään vain, jos tiedoston sisältö todella on jo käsitelty."""
    if Path(tiedostonimi).name != tiedostonimi or tiedostonimi.startswith("."):
        raise TositeVirhe({"tosite": "Virheellinen tiedostonimi."})
    lahde = saapuneet_polku() / tiedostonimi
    if not lahde.is_file():
        raise TositeVirhe({"tosite": "Tiedostoa ei löydy."})
    kasitelty = yhteys.execute(
        "SELECT 1 FROM saapuneet WHERE tarkiste = ? AND tila IN ('hyväksytty', 'hylätty')",
        (tarkiste(lahde),),
    ).fetchone()
    if not kasitelty:
        raise TositeVirhe({"tosite": "Tiedosto ei ole kaksoiskappale. Käsittele se normaalisti."})
    kohde = _vapaa_nimi(arkisto_polku() / "Kaksoiskappaleet" / tiedostonimi)
    kohde.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(lahde, kohde)


def seuraava(
    yhteys: sqlite3.Connection,
    nykyinen_id: int | None,
    suunta: int = 1,
    kesken: list[int] | None = None,
) -> int | None:
    """Seuraava (tai edellinen) käsittelemätön kuitti, jonka tiedosto on kansiossa."""
    if kesken is None:
        kesken = [s.id for s in synkronoi(yhteys).kesken]
    if not kesken:
        return None
    if nykyinen_id not in kesken:
        return kesken[0]
    i = kesken.index(nykyinen_id) + suunta
    return kesken[i] if 0 <= i < len(kesken) else None


def summa_tekstina(summa: Decimal | None) -> str:
    return muotoile(summa) if summa is not None else ""
