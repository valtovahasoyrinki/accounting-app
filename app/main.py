"""Kirjanpitosovelluksen verkkosivut (FastAPI + Jinja2 + HTMX).

Käynnistys: .venv/bin/uvicorn app.main:app --reload
"""

import io
import logging
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUploadFile

from app import kaavio, km, raportit, saapuneet, tietokanta, tositteet, varmuuskopio, vienti
from app.alv import Rivi, laske_rivi, laske_summat, vahennettava_alv, vahennettava_kulu
from app.asetukset import arkisto_polku, saapuneet_polku, varmuuskopio_polku
from app.rahat import NOLLA, SummaVirhe, lue_prosentti, lue_summa, muotoile, muotoile_prosentti
from app.tositteet import TYYPIT, TositeVirhe, UusiTosite

KANSIO = Path(__file__).resolve().parent

loki = logging.getLogger("kirjanpito")

app = FastAPI(title="Kirjanpito", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=KANSIO / "static"), name="static")


@app.middleware("http")
async def vain_oma_selain(request: Request, kutsu_seuraava):
    """Estää muita verkkosivuja lähettämästä lomakkeita tälle sovellukselle (CSRF).

    Selain lisää POST-pyyntöön Origin-otsakkeen. Vain sovelluksen oma osoite kelpaa.
    """
    if request.method == "POST":
        lahde = request.headers.get("origin") or request.headers.get("referer")
        if lahde:
            isanta = urlsplit(lahde).netloc
            if isanta != request.headers.get("host", ""):
                return PlainTextResponse("Pyyntö toiselta sivustolta estettiin.", status_code=403)
    return await kutsu_seuraava(request)


pohjat = Jinja2Templates(directory=KANSIO / "templates")


def _pvm(arvo: date | None) -> str:
    return arvo.strftime("%-d.%-m.%Y") if arvo else ""


def _lyhyt_pvm(arvo: date) -> str:
    return arvo.strftime("%-d.%-m.")


pohjat.env.filters["euro"] = muotoile
pohjat.env.filters["euro_etumerkki"] = lambda s: muotoile(s, etumerkki=True)
pohjat.env.filters["pvm"] = _pvm
pohjat.env.filters["lyhyt_pvm"] = _lyhyt_pvm
pohjat.env.filters["listapvm"] = lambda d: _lyhyt_pvm(d) if d.year == date.today().year else _pvm(d)
pohjat.env.filters["prosentti"] = muotoile_prosentti
pohjat.env.filters["km"] = km.muotoile_km
pohjat.env.filters["kesto"] = km.muotoile_kesto
pohjat.env.filters["viikonpaiva"] = lambda d: ["ma", "ti", "ke", "to", "pe", "la", "su"][
    d.weekday()
]
pohjat.env.filters["aikaleima"] = lambda s: _pvm(date.fromisoformat(s[:10])) if s else ""
pohjat.env.globals["TYYPIT"] = TYYPIT


def _staattinen(nimi: str) -> str:
    """Tiedoston osoite versiolla (muokkausaika): selain hakee uuden CSS:n ja JS:n heti, kun
    tiedosto muuttuu, eikä käytä välimuistissa olevaa vanhaa versiota."""
    versio = (KANSIO / "static" / nimi).stat().st_mtime_ns
    return f"/static/{nimi}?v={versio}"


pohjat.env.globals["staattinen"] = _staattinen
pohjat.env.globals["KUUKAUDET_PITKA"] = kaavio.KUUKAUDET_PITKA
pohjat.env.globals["PAIVARAHALAJIT"] = km.PAIVARAHALAJIT


def _saapuneita() -> int:
    """Sivupalkin määrämerkki: hyväksymättömät kuitit."""
    yhteys = tietokanta.yhdista()
    try:
        return saapuneet.odottavia(yhteys)
    finally:
        yhteys.close()


pohjat.env.globals["saapuneita"] = _saapuneita


def hae_yhteys() -> Iterator[sqlite3.Connection]:
    yhteys = tietokanta.yhdista()
    try:
        yield yhteys
    finally:
        yhteys.close()


Yhteys = Annotated[sqlite3.Connection, Depends(hae_yhteys)]


def _sivu(request: Request, nimi: str, status_code: int = 200, **sisalto) -> HTMLResponse:
    return pohjat.TemplateResponse(request, nimi, sisalto, status_code=status_code)


def _on_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


# --- Etusivu ja lista ---------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def etusivu(
    request: Request,
    yhteys: Yhteys,
    vuosi: str = "",
    ilmoitus: str = "",
    lasku: str = "",
    kopio: str = "",
    kk: str = "",
):
    kuluva = date.today().year
    varmuuskopiovirhe = (
        "Varmuuskopiota ei voitu ottaa. Tarkista, että iCloud Drive on käytössä ja levyllä "
        "on tilaa, ja yritä uudelleen."
        if kopio == "virhe"
        else ""
    )
    if kopio and kopio != "virhe" and not ilmoitus:
        ilmoitus = "varmuuskopio"
    valittu = int(vuosi) if vuosi.isascii() and vuosi.isdigit() else kuluva
    # Edellinen vuosi näkyy aina, jotta sen luvut ja lukitus löytyvät.
    vuodet = tositteet.vuodet(yhteys) | {kuluva, kuluva - 1, valittu}
    yhteenveto = tositteet.yhteenveto(yhteys, valittu)
    return _sivu(
        request,
        "etusivu.html",
        aktiivinen="etusivu",
        yhteenveto=yhteenveto,
        kaavio=kaavio.kuukausikaavio(
            valittu, yhteenveto.tulot_kk, yhteenveto.menot_kk, date.today()
        ),
        kuukausi=_kuukausi(yhteys, valittu, kk),
        viimeisimmat=tositteet.listaa(yhteys, vuosi=valittu)[:8],
        vuodet=sorted(vuodet, reverse=True),
        valittu=valittu,
        kuluva=kuluva,
        lukittu=valittu in tietokanta.lukitut_vuodet(yhteys),
        maksamattomat=tositteet.maksamattomat_vuodelta(yhteys, valittu),
        avoimet=tositteet.avoimet_myyntilaskut(yhteys),
        seuraava_alv=_seuraava_alv(yhteys),
        muuttuneet_alv=raportit.muuttuneet_kaudet(yhteys),
        vioittuneet_alv=raportit.vioittuneet_vuodet(yhteys),
        tanaan=date.today(),
        ilmoitus=_etusivun_ilmoitus(yhteys, ilmoitus, valittu, lasku),
        virhe=VIRHEET.get(ilmoitus, "") or varmuuskopiovirhe,
        varmuuskopio=_varmuuskopion_tila(yhteys),
        palautus=_tuore_palautus(yhteys),
    )


VIRHEET = {"vahvista": "Vuotta ei lukittu. Rastita vahvistus ennen lukitsemista."}


def _kuukausi(
    yhteys: sqlite3.Connection, vuosi: int, kk: str
) -> tositteet.KuukaudenTositteet | None:
    """Kaaviosta valittu kuukausi (?kk=3), tai None, jos valintaa ei ole tai se on virheellinen."""
    if not (kk.isascii() and kk.isdigit() and 1 <= int(kk) <= 12):
        return None
    return tositteet.kuukauden_tositteet(yhteys, vuosi, int(kk))


@app.get("/kuukausi", response_class=HTMLResponse)
def kuukausi(request: Request, yhteys: Yhteys, vuosi: str = "", kk: str = ""):
    """Etusivun kaavion kuukauden tositteet (HTMX lataa ne kaavion alle)."""
    valittu = int(vuosi) if vuosi.isascii() and vuosi.isdigit() else None
    tiedot = _kuukausi(yhteys, valittu, kk) if valittu else None
    if tiedot is None:
        return HTMLResponse("Kuukautta ei löydy.", status_code=404)
    return _sivu(request, "_kuukauden_tositteet.html", kuukausi=tiedot)


def _varmuuskopion_tila(yhteys: sqlite3.Connection) -> dict:
    """Etusivun varmuuskopio-osio: viimeisin kopio, sen jälkeen kirjatut tositteet ja
    muistutus, jos kopiosta on kauan."""
    try:
        kopiot = varmuuskopio.listaa()
    except OSError:
        kopiot = []
    kopio = kopiot[0] if kopiot else None
    # Kopion jälkeen tulleet tositteet: tositteita ei poisteta, joten määrien erotus riittää.
    nyt = yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0]
    uusia = max(0, nyt - kopio.tositteita) if kopio else 0
    paivia = (date.today() - kopio.aika.date()).days if kopio else None
    return {
        "kopio": kopio,
        "paivia": paivia,
        "muistuta": kopio is None or paivia >= varmuuskopio.MUISTUTUS_PAIVAA,
        "kansio": varmuuskopio_polku(),
        "kansio_nimi": _lyhyt_polku(varmuuskopio_polku()),
        "maara": len(kopiot),
        "koko_mt": sum(k.koko for k in kopiot) / 1_000_000,
        "uusia": uusia,
    }


def _lyhyt_polku(polku: Path) -> str:
    """iCloud-polku Finderin näyttämässä muodossa: iCloud Drive/Kirjanpito/Varmuuskopiot."""
    osat = polku.parts
    if "com~apple~CloudDocs" in osat:
        return "/".join(("iCloud Drive",) + osat[osat.index("com~apple~CloudDocs") + 1 :])
    return str(polku)


def _tuore_palautus(yhteys: sqlite3.Connection) -> dict | None:
    """Kirjanpito palautettiin kopiosta viimeisen viikon aikana: etusivu kertoo siitä."""
    tieto = varmuuskopio.viimeisin_palautus(yhteys)
    if tieto and (date.today() - tieto["aika"].date()).days <= 7:
        return tieto
    return None


@app.post("/varmuuskopio")
def ota_varmuuskopio():
    try:
        kopio = varmuuskopio.ota()
    except varmuuskopio.VarmuuskopioVirhe as e:
        loki.warning("Varmuuskopio epäonnistui: %s", type(e.__cause__ or e).__name__)
        return RedirectResponse("/?kopio=virhe", status_code=303)
    return RedirectResponse(f"/?kopio={kopio.kansio.name}", status_code=303)


def _seuraava_alv(yhteys: sqlite3.Connection) -> dict | None:
    """Etusivun muistutus: päättynyt ALV-kausi, jonka ilmoitus on vielä antamatta."""
    kausi = raportit.seuraava_ilmoitus(yhteys)
    if kausi is None:
        return None
    return {"kausi": kausi, "maksettava": raportit.alv_raportti(yhteys, kausi).maksettava}


def _etusivun_ilmoitus(yhteys: sqlite3.Connection, ilmoitus: str, vuosi: int, lasku: str) -> str:
    if ilmoitus == "lukittu" and vuosi in tietokanta.lukitut_vuodet(yhteys):
        return "Vuosi lukittu."
    if ilmoitus == "varmuuskopio":
        return "Varmuuskopioitu ja tarkistettu."
    tosite = tositteet.hae(yhteys, _id(lasku)) if ilmoitus == "maksettu" and _id(lasku) else None
    if tosite is None or tosite.maksupvm is None:
        return ""
    paiva, vuosi = _pvm(tosite.maksupvm), tosite.maksupvm.year
    if tosite.on_hyvitys:
        return (
            f"Hyvityslasku {tosite.laskunumero} merkitty palautetuksi {paiva}. "
            f"Se pienentää vuoden {vuosi} tuloja."
        )
    kuitatut = [h.laskunumero for h in tosite.hyvitykset if h.maksupvm == tosite.maksupvm]
    if kuitatut:
        return (
            f"Lasku {tosite.laskunumero} ja hyvitys {', '.join(kuitatut)} kirjattu {paiva}. "
            f"Vuoden {vuosi} tuloihin tuli niiden erotus."
        )
    return (
        f"Lasku {tosite.laskunumero} merkitty maksetuksi {paiva}. "
        f"Se näkyy nyt vuoden {vuosi} tuloissa."
    )


@app.post("/vuodet/{vuosi}/lukitse")
def lukitse_vuosi(yhteys: Yhteys, vuosi: int, vahvistus: Annotated[str, Form()] = ""):
    """Lukitsee päättyneen tilikauden ALV-ilmoituksen jälkeen. Lukitusta ei voi purkaa täältä."""
    if not 2000 <= vuosi < date.today().year:
        raise HTTPException(400, "Vain päättyneen vuoden voi lukita.")
    if not vahvistus:
        return RedirectResponse(f"/?vuosi={vuosi}&ilmoitus=vahvista", status_code=303)
    tietokanta.lukitse_vuosi(yhteys, vuosi)
    return RedirectResponse(f"/?vuosi={vuosi}&ilmoitus=lukittu", status_code=303)


@app.get("/tositteet", response_class=HTMLResponse)
def tositelista(
    request: Request,
    yhteys: Yhteys,
    haku: str = "",
    vuosi: str = "",
    nayta: str = "",
    kk: str = "",
):
    vuosiluku = int(vuosi) if vuosi.isascii() and vuosi.isdigit() else None
    # kk = maksukuukausi muodossa 2026-09; tuntematon arvo jätetään huomiotta.
    kuukaudet = tositteet.maksukuukaudet(yhteys)
    kk = kk if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", kk) else ""
    lista = tositteet.listaa(
        yhteys,
        haku,
        vuosiluku,
        vain_maksamattomat=(nayta == "maksamatta"),
        maksukuukausi=kk or None,
    )
    sisalto = {
        "tositteet": lista,
        "haku": haku,
        "nayta": nayta,
        "kk": kk,
        # Valittu kuukausi pysyy valikossa, vaikka sillä ei olisi maksuja.
        "kuukaudet": sorted(set(kuukaudet) | ({kk} if kk else set()), reverse=True),
    }
    if _on_htmx(request):
        return _sivu(request, "_tositelista.html", **sisalto)
    return _sivu(request, "tositteet.html", aktiivinen="tositteet", **sisalto)


# --- Uusi tosite --------------------------------------------------------------------------


@dataclass
class Rivisyote:
    """Lomakkeen rivi sellaisena kuin Valto sen kirjoitti, sekä laskettu tulos."""

    kuvaus: str = ""
    summa: str = ""
    alv: str = ""  # tyhjä = vuoden ensimmäinen (yleinen) kanta
    osuus: str = "100"
    laskettu: Rivi | None = None
    virhe: str = ""


@dataclass
class Lomake:
    arvot: dict[str, str]
    rivit: list[Rivisyote]
    virheet: dict[str, str] = field(default_factory=dict)
    tosite: UusiTosite | None = None
    # Ostolle: mitä kirjanpitoon menee kuluksi ja ALV-vähennykseksi (liiketoiminnan osuus, edustus)
    kirjattava_kulu: Decimal | None = None
    kirjattava_alv: Decimal | None = None
    kaksoiskappaleet: list = field(default_factory=list)
    huomautukset: list[str] = field(default_factory=list)  # vaativat "Tallenna silti"

    @property
    def lasketut(self) -> list[Rivi]:
        return [r.laskettu for r in self.rivit if r.laskettu is not None]

    @property
    def vuosi(self) -> int:
        pvm = _lue_pvm(self.arvot.get("pvm", ""))
        return pvm.year if pvm else date.today().year


def _lue_pvm(teksti: str) -> date | None:
    try:
        return date.fromisoformat(teksti.strip())
    except ValueError:
        return None


def _lue_lomake(lomake: FormData, yhteys: sqlite3.Connection) -> Lomake:
    kentat = [
        "tyyppi",
        "pvm",
        "maksupvm",
        "vastapuoli",
        "kululaji",
        "kuvaus",
        "laskunumero",
        "erapaiva",
        "hyvitettava",
        "korvaa",
    ]
    arvot = {k: str(lomake.get(k, "")).strip() for k in kentat}
    arvot["loppusumma"] = str(lomake.get("loppusumma", "")).strip()
    virheet: dict[str, str] = {}

    pvm = _lue_pvm(arvot["pvm"])
    if pvm is None:
        virheet["pvm"] = "Valitse päivämäärä."
    maksupvm = _lue_pvm(arvot["maksupvm"]) if arvot["maksupvm"] else None
    if arvot["maksupvm"] and maksupvm is None:
        virheet["maksupvm"] = "Tarkista maksupäivä."
    myynti = arvot["tyyppi"] == "myynti"
    erapaiva = _lue_pvm(arvot["erapaiva"]) if myynti and arvot["erapaiva"] else None
    if myynti and arvot["erapaiva"] and erapaiva is None:
        virheet["erapaiva"] = "Tarkista eräpäivä."

    rivit: list[Rivisyote] = []
    for kuvaus, summa, alv, osuus in zip(
        lomake.getlist("rivi_kuvaus"),
        lomake.getlist("rivi_summa"),
        lomake.getlist("rivi_alv"),
        lomake.getlist("rivi_osuus"),
        strict=False,
    ):
        syote = Rivisyote(str(kuvaus), str(summa), str(alv), str(osuus) or "100")
        if arvot["tyyppi"] != "osto":
            syote.osuus = "100"  # liiketoiminnan osuus koskee vain ostoja
        if arvot["tyyppi"] == "muu":
            syote.alv = "0"  # oma raha ja yksityisotot ovat ALV:n ulkopuolella
        if not syote.summa.strip() and not syote.kuvaus.strip():
            if not rivit:
                rivit.append(syote)  # tyhjä ensimmäinen rivi näytetään edelleen
            continue
        try:
            osuus_luku = int(syote.osuus.strip().rstrip("%").strip())
            if not 0 <= osuus_luku <= 100:
                raise ValueError
        except ValueError:
            syote.virhe = "Liiketoiminnan osuus on 0–100."
        else:
            try:
                syote.laskettu = laske_rivi(
                    syote.kuvaus.strip(),
                    lue_summa(syote.summa),
                    lue_prosentti(syote.alv),
                    osuus_luku,
                )
            except SummaVirhe as virhe:
                syote.virhe = str(virhe)
        rivit.append(syote)
    if not rivit:
        rivit.append(Rivisyote())

    tulos = Lomake(arvot=arvot, rivit=rivit, virheet=virheet)
    if any(r.virhe for r in rivit):
        virheet["rivit"] = "Korjaa merkityt rivit."
    elif not tulos.lasketut:
        virheet["rivit"] = "Kirjoita ainakin yhdelle riville summa."
        rivit[0].virhe = "Summa puuttuu."
    if arvot["loppusumma"]:
        try:
            loppusumma = lue_summa(arvot["loppusumma"])
        except SummaVirhe as virhe:
            virheet["loppusumma"] = str(virhe)
        else:
            yhteensa = laske_summat(tulos.lasketut).verollinen
            if yhteensa != loppusumma:
                virheet["loppusumma"] = (
                    f"Rivien summa {muotoile(yhteensa)} ei vastaa kuitin loppusummaa "
                    f"{muotoile(loppusumma)} (ero {muotoile(yhteensa - loppusumma)}). "
                    "Tarkista rivien summat tai lisää puuttuva rivi."
                )
    # Tarkistetaan kaikki kentät kerralla, vaikka päivämäärä puuttuisi.
    tarkistettava = UusiTosite(
        pvm=pvm or date.today(),
        tyyppi=arvot["tyyppi"],
        vastapuoli=arvot["vastapuoli"],
        kululaji=arvot["kululaji"],
        rivit=tulos.lasketut,
        kuvaus=arvot["kuvaus"],
        maksupvm=maksupvm,
        laskunumero=arvot["laskunumero"] if myynti else "",
        erapaiva=erapaiva,
        hyvitettava_laskunumero=arvot["hyvitettava"] if myynti else "",
        korvaa_tosite_id=_id(arvot["korvaa"]),
    )
    for kentta, viesti in tositteet.tarkista(yhteys, tarkistettava).items():
        virheet.setdefault(kentta, viesti)
    if pvm is not None:
        tulos.tosite = tarkistettava
    _laske_kirjattava(yhteys, tulos)
    return tulos


def _laske_kirjattava(yhteys: sqlite3.Connection, lomake: Lomake) -> None:
    """Ostolle näytetään, paljonko kirjataan kuluksi ja ALV-vähennykseksi."""
    if lomake.arvot.get("tyyppi") != "osto" or not lomake.lasketut:
        return
    try:
        laji = tietokanta.kululaji(yhteys, lomake.arvot.get("kululaji", ""))
    except tietokanta.AsetusPuuttuu:
        return
    lomake.kirjattava_kulu = sum(
        (vahennettava_kulu(r, laji["alv_vahennys"]) for r in lomake.lasketut), NOLLA
    )
    lomake.kirjattava_alv = sum(
        (vahennettava_alv(r, laji["alv_vahennys"]) for r in lomake.lasketut), NOLLA
    )


def _kannat(yhteys: sqlite3.Connection, vuosi: int) -> dict:
    """Tositteen vuoden ALV-kannat valikkoon ja huomautus, jos vuoden kantoja ei ole tarkistettu."""
    try:
        kannat = tietokanta.alv_kannat(yhteys, vuosi)
    except tietokanta.AsetusPuuttuu:
        return {
            "alv_kannat": [],
            "kannat_huomautus": f"Vuoden {vuosi} ALV-kantoja ei ole asetuksissa. "
            "Tarkista päivämäärä.",
        }
    huomautus = ""
    if not tietokanta.onko_vuoden_oma(yhteys, "alv_kannat", vuosi):
        huomautus = (
            f"Vuoden {vuosi} ALV-kantoja ei ole vielä tarkistettu. "
            "Valikossa ovat edellisen vuoden kannat."
        )
    return {"alv_kannat": kannat, "kannat_huomautus": huomautus}


def _lomakesivu(
    request: Request, yhteys: sqlite3.Connection, lomake: Lomake, status_code: int = 200
) -> HTMLResponse:
    _laske_kirjattava(yhteys, lomake)
    korvattava = None
    if _id(lomake.arvot.get("korvaa", "")) is not None:
        korvattava = tositteet.hae(yhteys, _id(lomake.arvot["korvaa"]))
    return _sivu(
        request,
        "uusi.html",
        status_code=status_code,
        aktiivinen="uusi",
        lomake=lomake,
        kululajit=tietokanta.kululajit(yhteys),
        summat=laske_summat(lomake.lasketut),
        korvattava=korvattava,
        **_kannat(yhteys, lomake.vuosi),
    )


def _lomake_pohjasta(tosite: tositteet.Tosite) -> Lomake:
    """Esitäyttää lomakkeen olemassa olevasta tositteesta (korvaava tai toistuva kulu)."""
    return Lomake(
        arvot={
            "tyyppi": tosite.tyyppi,
            "pvm": tosite.pvm.isoformat(),
            "maksupvm": tosite.maksupvm.isoformat() if tosite.maksupvm else "",
            "vastapuoli": tosite.vastapuoli,
            "kululaji": tosite.kululaji,
            # Mitätöinnin syy ("Kirjattu kahdesti") ei kuulu korvaavan tositteen kuvaukseen.
            "kuvaus": "" if tosite.kuvaus == tosite.mitatoinnin_syy else tosite.kuvaus,
            "laskunumero": tosite.laskunumero,
            "erapaiva": tosite.erapaiva.isoformat() if tosite.erapaiva else "",
            "hyvitettava": tosite.hyvitettava_laskunumero,
            "loppusumma": "",
            # Mitätöidyn tilalle kirjattava tosite saa linkin alkuperäiseen.
            "korvaa": str(tosite.id)
            if tosite.tila == "mitätöity" and tosite.korvaaja_id is None
            else "",
        },
        rivit=[
            Rivisyote(
                kuvaus=r.kuvaus,
                summa=format(r.verollinen, "f").replace(".", ","),
                alv=str(r.alv_prosentti),
                osuus=str(r.liiketoiminta_osuus),
                laskettu=r,
            )
            for r in tosite.rivit
        ]
        or [Rivisyote()],
    )


@app.get("/tositteet/uusi", response_class=HTMLResponse)
def uusi_tosite(request: Request, yhteys: Yhteys, pohja: int | None = None):
    if pohja is not None:
        lahde = _hae_tai_404(yhteys, pohja)
        lomake = _lomake_pohjasta(lahde)
        return _lomakesivu(request, yhteys, lomake)
    tanaan = date.today().isoformat()
    lomake = Lomake(
        arvot={
            "tyyppi": "osto",
            "pvm": tanaan,
            "maksupvm": tanaan,
            "vastapuoli": "",
            "kululaji": "",
            "kuvaus": "",
            "laskunumero": "",
            "erapaiva": "",
            "hyvitettava": "",
            "loppusumma": "",
            "korvaa": "",
        },
        rivit=[Rivisyote()],
    )
    return _lomakesivu(request, yhteys, lomake)


@app.get("/tositteet/uusi/rivi", response_class=HTMLResponse)
def uusi_rivi(request: Request, yhteys: Yhteys, pvm: str = ""):
    paiva = _lue_pvm(pvm) or date.today()
    return _sivu(request, "_rivi.html", rivi=Rivisyote(), **_kannat(yhteys, paiva.year))


@app.post("/tositteet/uusi/rivit", response_class=HTMLResponse)
async def rivit_uudelleen(request: Request, yhteys: Yhteys):
    """Piirtää rivit uudelleen, kun päivämäärä vaihtuu: ALV-kannat ovat vuosikohtaisia."""
    lomake = _lue_lomake(await request.form(), yhteys)
    return _sivu(request, "_rivit.html", lomake=lomake, **_kannat(yhteys, lomake.vuosi))


@app.post("/tositteet/uusi/laske", response_class=HTMLResponse)
async def laske(request: Request, yhteys: Yhteys):
    lomake = _lue_lomake(await request.form(), yhteys)
    return _sivu(
        request,
        "_summat.html",
        lomake=lomake,
        summat=laske_summat(lomake.lasketut),
        # Hyväksyntänäkymässä päivitetään myös Hyväksy-palkin summa (hx-swap-oob).
        palkki="/saapuneet/" in request.headers.get("HX-Current-URL", ""),
    )


@app.post("/tositteet/uusi", response_class=HTMLResponse)
async def tallenna(request: Request, yhteys: Yhteys):
    lomakedata = await request.form()
    lomake = _lue_lomake(lomakedata, yhteys)
    if lomake.virheet or lomake.tosite is None:
        return _lomakesivu(request, yhteys, lomake, status_code=422)
    if not lomakedata.get("tallenna_silti"):
        lomake.kaksoiskappaleet = tositteet.kaksoiskappaleet(yhteys, lomake.tosite)
        lomake.huomautukset = tositteet.huomautukset(lomake.tosite, yhteys)
        if lomake.kaksoiskappaleet or lomake.huomautukset:
            return _lomakesivu(request, yhteys, lomake, status_code=422)
    try:
        tosite_id = tositteet.tallenna_hyvaksyttyna(yhteys, lomake.tosite)
    except TositeVirhe as virhe:
        lomake.virheet.update(virhe.virheet)
        return _lomakesivu(request, yhteys, lomake, status_code=422)
    return RedirectResponse(f"/tositteet/{tosite_id}?tallennettu=1", status_code=303)


# --- Yksittäinen tosite -------------------------------------------------------------------


SUURIN_ID = 2**63 - 1  # SQLiten kokonaisluvun yläraja


def _id(teksti: str) -> int | None:
    """Lomakkeen tunniste numeroksi. Tyhjä, virheellinen tai liian suuri → None."""
    return int(teksti) if teksti.isdecimal() and int(teksti) <= SUURIN_ID else None


def _hae_tai_404(yhteys: sqlite3.Connection, tosite_id: int) -> tositteet.Tosite:
    if not 1 <= tosite_id <= SUURIN_ID:
        raise HTTPException(404, "Tositetta ei löydy.")
    tosite = tositteet.hae(yhteys, tosite_id)
    if tosite is None:
        raise HTTPException(404, "Tositetta ei löydy.")
    return tosite


def _tositesivu(
    request: Request,
    yhteys: sqlite3.Connection,
    tosite_id: int,
    ilmoitus: str = "",
    virheet: dict[str, str] | None = None,
    status_code: int = 200,
    maksupvm: str = "",
) -> HTMLResponse:
    tosite = _hae_tai_404(yhteys, tosite_id)
    kirjattava = Lomake(arvot={"tyyppi": tosite.tyyppi, "kululaji": tosite.kululaji}, rivit=[])
    kirjattava.rivit = [Rivisyote(laskettu=r) for r in tosite.rivit]
    _laske_kirjattava(yhteys, kirjattava)
    return _sivu(
        request,
        "tosite.html",
        status_code=status_code,
        aktiivinen="tositteet",
        tosite=tosite,
        kirjattava=kirjattava,
        ilmoitus=ilmoitus,
        virheet=virheet or {},
        tanaan=maksupvm or date.today().isoformat(),
        lukittu=tositteet.on_lukittu(yhteys, tosite),
    )


ILMOITUKSET = {"mitatoity": "Mitätöity.", "maksettu": "Merkitty maksetuksi."}


@app.get("/tositteet/{tosite_id}", response_class=HTMLResponse)
def nayta_tosite(
    request: Request, yhteys: Yhteys, tosite_id: int, tallennettu: str = "", ilmoitus: str = ""
):
    tosite = _hae_tai_404(yhteys, tosite_id)
    teksti = ILMOITUKSET.get(ilmoitus, "")
    if tallennettu:
        teksti = f"Tallennettu tositteeksi {tosite.numero}."
    return _tositesivu(request, yhteys, tosite_id, ilmoitus=teksti)


@app.post("/tositteet/{tosite_id}/mitatoi", response_class=HTMLResponse)
def mitatoi(
    request: Request,
    yhteys: Yhteys,
    tosite_id: int,
    syy: Annotated[str, Form()] = "",
    mitatoi_silti: Annotated[str, Form()] = "",
):
    _hae_tai_404(yhteys, tosite_id)
    try:
        tositteet.mitatoi(yhteys, tosite_id, syy, silti=mitatoi_silti == "1")
    except TositeVirhe as virhe:
        return _tositesivu(request, yhteys, tosite_id, virheet=virhe.virheet, status_code=422)
    return RedirectResponse(f"/tositteet/{tosite_id}?ilmoitus=mitatoity", status_code=303)


@app.post("/tositteet/{tosite_id}/maksettu", response_class=HTMLResponse)
def maksettu(
    request: Request,
    yhteys: Yhteys,
    tosite_id: int,
    maksupvm: Annotated[str, Form()] = "",
    merkitse_silti: Annotated[str, Form()] = "",
    paluu: Annotated[str, Form()] = "",
):
    tosite = _hae_tai_404(yhteys, tosite_id)
    paiva = _lue_pvm(maksupvm)
    if paiva is None:
        virheet = {"maksupvm": "Valitse maksupäivä."}
        return _tositesivu(request, yhteys, tosite_id, virheet=virheet, status_code=422)
    ilmoitettu = (
        tositteet.ilmoitetun_kauden_varoitus(yhteys, paiva) if tosite.tyyppi != "muu" else ""
    )
    if (paiva < tosite.pvm or ilmoitettu) and not merkitse_silti:
        viestit = [ilmoitettu] if ilmoitettu else []
        if paiva < tosite.pvm:
            viestit.append(
                "Maksupäivä on ennen tositteen päivää. Tarkista päivä, tai valitse "
                "”Merkitse maksetuksi silti”, jos kyse on ennakkomaksusta."
            )
        virheet = {"maksupvm": " ".join(viestit), "maksupvm_silti": "1"}
        return _tositesivu(
            request, yhteys, tosite_id, virheet=virheet, status_code=422, maksupvm=maksupvm
        )
    try:
        tositteet.merkitse_maksetuksi(yhteys, tosite_id, paiva)
    except TositeVirhe as virhe:
        return _tositesivu(request, yhteys, tosite_id, virheet=virhe.virheet, status_code=422)
    if paluu == "etusivu":
        return RedirectResponse(f"/?ilmoitus=maksettu&lasku={tosite_id}", status_code=303)
    return RedirectResponse(f"/tositteet/{tosite_id}?ilmoitus=maksettu", status_code=303)


# --- Saapuneet ja hyväksyntä (vaihe 2) -----------------------------------------------------

KENTTIEN_NIMET = {
    "pvm": "päivämäärä",
    "maksutapa": "maksutapa",
    "vastapuoli": "vastapuoli",
    "kululaji": "kululaji",
    "kuvaus": "kuvaus",
    "laskunumero": "laskunumero",
    "erapaiva": "eräpäivä",
    "hyvitettava": "hyvitettävä lasku",
    "tyyppi": "tyyppi",
    "rivit": "summat",
    "alv": "ALV",
    "loppusumma": "loppusumma",
    "tosite": "tosite",
}
pohjat.env.globals["KENTTIEN_NIMET"] = KENTTIEN_NIMET

MAKSUTAVAT = {
    "kortti": "Claude: maksettu kortilla, joten maksupäivä on ostopäivä.",
    "käteinen": "Claude: maksettu käteisellä, joten maksupäivä on ostopäivä.",
    "mobiilimaksu": "Claude: maksettu mobiilimaksulla, joten maksupäivä on ostopäivä.",
    "lasku": "Claude: maksetaan laskulla myöhemmin, joten maksupäivä on tyhjä.",
}


def _epavarmat(saapunut: saapuneet.Saapunut) -> dict[str, str]:
    """Kenttäkohtaiset tarkistusohjeet. Epäonnistuneessa luennassa kaikki on käsin kirjattua."""
    if saapunut.tila == "epäonnistui" or not saapunut.ehdotus:
        return {
            "pvm": "Kirjoita päivämäärä kuitista.",
            "alv": "Valitse ALV-kanta kuitin erittelyn mukaan. Ilman erittelyä ALV:tä ei voi "
            "vähentää: valitse 0 % tai ”Ei tosite”.",
        }
    return {k: f"Tarkista kuvasta: {syy}" for k, syy in saapunut.epavarmat.items()}


def _tarkistettavat(saapunut: saapuneet.Saapunut) -> list[str]:
    """Hyväksyntä vaatii ”Hyväksy silti”, jos Claude oli epävarma tai luenta epäonnistui."""
    if saapunut.tila == "epäonnistui" or not saapunut.ehdotus:
        return [
            "Tiedot on kirjattu käsin kuvasta. Varmista, että kuitissa näkyvät päivä, myyjä, "
            "summa ja ALV-erittely. Muuten se ei kelpaa tositteeksi."
        ]
    viestit = []
    if saapunut.epavarmat:
        nimet = ", ".join(KENTTIEN_NIMET.get(k, k) for k in saapunut.epavarmat)
        viestit.append(f"Claude ei ollut varma kohdista: {nimet}. Tarkista ne kuvasta.")
    if saapuneet.kuitin_tarkistukset(saapunut):
        viestit.append("Kuitin omat luvut eivät täsmää. Tarkista erittely kuvasta.")
    return viestit


def _hae_saapunut(yhteys: sqlite3.Connection, saapunut_id: int) -> saapuneet.Saapunut:
    saapunut = saapuneet.hae(yhteys, saapunut_id) if 1 <= saapunut_id <= SUURIN_ID else None
    if saapunut is None:
        raise HTTPException(404, "Kuittia ei löydy.")
    return saapunut


def _lomake_saapuneesta(yhteys: sqlite3.Connection, saapunut: saapuneet.Saapunut) -> Lomake:
    """Clauden ehdotus lomakkeeksi samalla jäsennyksellä kuin käsin kirjattu tosite."""
    arvot, rivit = saapuneet.lomakearvot(saapunut)
    pareja = list(arvot.items())
    for rivi in rivit or [{"kuvaus": "", "summa": "", "alv": "", "osuus": "100"}]:
        pareja += [
            ("rivi_kuvaus", rivi["kuvaus"]),
            ("rivi_summa", rivi["summa"]),
            ("rivi_alv", rivi["alv"]),
            ("rivi_osuus", rivi["osuus"]),
        ]
    lomake = _lue_lomake(FormData(pareja), yhteys)
    lomake.virheet = {}  # ehdotuksen puutteet näytetään varoituksina, ei virheinä
    for syote in lomake.rivit:
        syote.virhe = ""
    return lomake


def _hyvaksyntasivu(
    request: Request,
    yhteys: sqlite3.Connection,
    saapunut: saapuneet.Saapunut,
    lomake: Lomake,
    status_code: int = 200,
    ilmoitus: str = "",
) -> HTMLResponse:
    _laske_kirjattava(yhteys, lomake)
    kesken = [s.id for s in saapuneet.synkronoi(yhteys).kesken]
    sijainti = kesken.index(saapunut.id) + 1 if saapunut.id in kesken else None
    maksutapa = (saapunut.ehdotus or {}).get("maksutapa")
    return _sivu(
        request,
        "hyvaksynta.html",
        status_code=status_code,
        aktiivinen="saapuneet",
        saapunut=saapunut,
        lomake=lomake,
        kululajit=tietokanta.kululajit(yhteys),
        summat=laske_summat(lomake.lasketut),
        epavarmat=_epavarmat(saapunut),
        maksutapa_ohje=MAKSUTAVAT.get(maksutapa, ""),
        kuitin_varoitukset=saapuneet.kuitin_tarkistukset(saapunut) if saapunut.ehdotus else [],
        sijainti=sijainti,
        yhteensa=len(kesken),
        edellinen=saapuneet.seuraava(yhteys, saapunut.id, -1, kesken) if sijainti else None,
        seuraava=saapuneet.seuraava(yhteys, saapunut.id, 1, kesken) if sijainti else None,
        ilmoitus=ilmoitus,
        **_kannat(yhteys, lomake.vuosi),
    )


@app.get("/saapuneet", response_class=HTMLResponse)
def saapuneet_lista(request: Request, yhteys: Yhteys, hyvaksytty: str = "", lisatty: str = ""):
    return _saapuneet_sivu(request, yhteys, hyvaksytty, lisatty)


def _saapuneet_sivu(
    request: Request,
    yhteys: sqlite3.Connection,
    hyvaksytty: str = "",
    lisatty: str = "",
    virheet: list[str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    tilanne = saapuneet.synkronoi(yhteys)
    if any(s.tila == "odottaa" for s in tilanne.kesken):
        saapuneet.kaynnista_taustaluenta()
    sisalto = {
        "tilanne": tilanne,
        "luetaan": any(s.tila == "odottaa" for s in tilanne.kesken),
        "kansio": saapuneet_polku(),
    }
    if _on_htmx(request):
        return _sivu(request, "_saapuneet_lista.html", **sisalto)
    ilmoitus = ""
    tosite = tositteet.hae(yhteys, _id(hyvaksytty)) if _id(hyvaksytty) else None
    if tosite is not None:
        ilmoitus = f"Hyväksytty tositteeksi {tosite.numero}."
    if lisatty.isascii() and lisatty.isdigit() and int(lisatty) > 0:
        maara = int(lisatty)
        yksi = maara == 1
        ilmoitus = (
            f"Lisätty {maara} {'tiedosto' if yksi else 'tiedostoa'}. "
            f"Claude lukee {'sen' if yksi else 'ne'} nyt."
        )
    return _sivu(
        request,
        "saapuneet.html",
        status_code=status_code,
        aktiivinen="saapuneet",
        ilmoitus=ilmoitus,
        lisays_virheet=virheet or [],
        **sisalto,
    )


@app.post("/saapuneet/lisaa", response_class=HTMLResponse)
async def lisaa_saapuneisiin(request: Request, yhteys: Yhteys):
    """Kuitti tai Invoicerin lasku-PDF selaimesta Saapuneet-kansioon."""
    lisatty, virheet = 0, []
    # Lomake luetaan itse: tyhjä valinta tulee tekstinä, ja siitä näytetään selkeä virhe.
    for tiedosto in (await request.form()).getlist("tiedostot"):
        if not isinstance(tiedosto, StarletteUploadFile) or not tiedosto.filename:
            continue
        data = await tiedosto.read(saapuneet.SUURIN_TIEDOSTO + 1)
        try:
            saapuneet.lisaa_tiedosto(tiedosto.filename, data)
        except TositeVirhe as virhe:
            virheet.append(virhe.virheet["tiedosto"])
        else:
            lisatty += 1
    if virheet or not lisatty:
        return _saapuneet_sivu(
            request,
            yhteys,
            lisatty=str(lisatty),
            virheet=virheet or ["Valitse lisättävä tiedosto."],
            status_code=422,
        )
    return RedirectResponse(f"/saapuneet?lisatty={lisatty}", status_code=303)


@app.post("/saapuneet/kaksoiskappale")
def siirra_kaksoiskappale(yhteys: Yhteys, tiedostonimi: Annotated[str, Form()] = ""):
    try:
        saapuneet.siirra_kaksoiskappale(yhteys, tiedostonimi)
    except TositeVirhe as virhe:
        raise HTTPException(400, virhe.virheet["tosite"]) from virhe
    return RedirectResponse("/saapuneet", status_code=303)


@app.get("/saapuneet/{saapunut_id}", response_class=HTMLResponse)
def hyvaksynta(request: Request, yhteys: Yhteys, saapunut_id: int, hyvaksytty: str = ""):
    saapunut = _hae_saapunut(yhteys, saapunut_id)
    if saapunut.tila not in saapuneet.KESKEN:
        if saapunut.tosite_id:
            return RedirectResponse(f"/tositteet/{saapunut.tosite_id}", status_code=303)
        return RedirectResponse("/saapuneet", status_code=303)
    if saapunut.tila == "odottaa":
        saapuneet.kaynnista_taustaluenta()
    ilmoitus = ""
    tosite = tositteet.hae(yhteys, _id(hyvaksytty)) if _id(hyvaksytty) else None
    if tosite is not None:
        ilmoitus = f"Hyväksytty tositteeksi {tosite.numero}."
    lomake = _lomake_saapuneesta(yhteys, saapunut)
    return _hyvaksyntasivu(request, yhteys, saapunut, lomake, ilmoitus=ilmoitus)


def _seuraavaan(yhteys: sqlite3.Connection, seuraava_id: int | None, tosite_id: int | None = None):
    """Käsittelyn jälkeen seuraavaan kuittiin; listan lopussa ensimmäiseen ohitettuun."""
    jatko = f"?hyvaksytty={tosite_id}" if tosite_id else ""
    if seuraava_id is None:
        seuraava_id = saapuneet.seuraava(yhteys, None)
    if seuraava_id is None:
        return RedirectResponse(f"/saapuneet{jatko}", status_code=303)
    return RedirectResponse(f"/saapuneet/{seuraava_id}{jatko}", status_code=303)


@app.post("/saapuneet/{saapunut_id}/hyvaksy", response_class=HTMLResponse)
async def hyvaksy(request: Request, yhteys: Yhteys, saapunut_id: int):
    saapunut = _hae_saapunut(yhteys, saapunut_id)
    lomakedata = await request.form()
    lomake = _lue_lomake(lomakedata, yhteys)
    if lomake.virheet or lomake.tosite is None:
        return _hyvaksyntasivu(request, yhteys, saapunut, lomake, status_code=422)
    if not lomakedata.get("tallenna_silti"):
        lomake.kaksoiskappaleet = tositteet.kaksoiskappaleet(yhteys, lomake.tosite)
        lomake.huomautukset = _tarkistettavat(saapunut) + tositteet.huomautukset(
            lomake.tosite, yhteys
        )
        if lomake.kaksoiskappaleet or lomake.huomautukset:
            return _hyvaksyntasivu(request, yhteys, saapunut, lomake, status_code=422)
    seuraava_id = saapuneet.seuraava(yhteys, saapunut_id)
    try:
        tosite_id = saapuneet.hyvaksy(yhteys, saapunut_id, lomake.tosite)
    except TositeVirhe as virhe:
        lomake.virheet.update(virhe.virheet)
        return _hyvaksyntasivu(request, yhteys, saapunut, lomake, status_code=422)
    return _seuraavaan(yhteys, seuraava_id, tosite_id)


@app.post("/saapuneet/{saapunut_id}/hylkaa")
def hylkaa(yhteys: Yhteys, saapunut_id: int):
    _hae_saapunut(yhteys, saapunut_id)
    seuraava_id = saapuneet.seuraava(yhteys, saapunut_id)
    try:
        saapuneet.hylkaa(yhteys, saapunut_id)
    except TositeVirhe as virhe:
        raise HTTPException(409, virhe.virheet["tosite"]) from virhe
    return _seuraavaan(yhteys, seuraava_id)


@app.post("/saapuneet/{saapunut_id}/lue-uudelleen")
def lue_uudelleen(yhteys: Yhteys, saapunut_id: int):
    _hae_saapunut(yhteys, saapunut_id)
    saapuneet.lue_uudelleen(yhteys, saapunut_id)
    saapuneet.kaynnista_taustaluenta()
    return RedirectResponse(f"/saapuneet/{saapunut_id}", status_code=303)


def _tiedostovastaus(polku: Path) -> Response:
    """Kuva selaimelle. HEIC muunnetaan JPEG-kuvaksi, koska kaikki selaimet eivät näytä sitä.
    Alkuperäistä tiedostoa ei muuteta."""
    if not polku.is_file():
        raise HTTPException(404, "Tiedostoa ei löydy.")
    if polku.suffix.lower() in (".heic", ".heif"):
        from PIL import Image, ImageOps

        try:
            with Image.open(polku) as kuva:
                puskuri = io.BytesIO()
                ImageOps.exif_transpose(kuva).convert("RGB").save(puskuri, "JPEG", quality=90)
        except OSError as virhe:  # myös rikkinäinen tai iCloudista lataamaton HEIC
            raise HTTPException(415, "Kuvaa ei voitu näyttää.") from virhe
        return Response(puskuri.getvalue(), media_type="image/jpeg")
    return FileResponse(polku, headers={"Cache-Control": "no-store"})


@app.get("/saapuneet/{saapunut_id}/kuva")
def saapuneen_kuva(yhteys: Yhteys, saapunut_id: int):
    saapunut = _hae_saapunut(yhteys, saapunut_id)
    if saapunut.tila in saapuneet.KESKEN:
        return _tiedostovastaus(_kansion_sisalla(saapuneet_polku(), saapunut.tiedostonimi))
    if saapunut.arkistopolku:
        return _tiedostovastaus(_kansion_sisalla(arkisto_polku(), saapunut.arkistopolku))
    raise HTTPException(404, "Tiedostoa ei löydy.")


def _kansion_sisalla(kansio: Path, suhteellinen: str) -> Path:
    """Tietokannan polku ei saa johtaa kansion ulkopuolelle."""
    juuri = kansio.resolve()
    polku = (juuri / suhteellinen).resolve()
    if juuri not in polku.parents:
        raise HTTPException(404, "Tiedostoa ei löydy.")
    return polku


@app.get("/tositteet/{tosite_id}/tiedosto")
def tositteen_tiedosto(yhteys: Yhteys, tosite_id: int):
    tosite = _hae_tai_404(yhteys, tosite_id)
    if not tosite.tiedosto:
        raise HTTPException(404, "Tositteella ei ole liitettä.")
    juuri = arkisto_polku().resolve()
    polku = (juuri / tosite.tiedosto).resolve()
    if juuri not in polku.parents:
        raise HTTPException(404, "Tiedostoa ei löydy.")
    return _tiedostovastaus(polku)


# --- Kilometripäiväkirja (vaihe 4) -----------------------------------------------------------

KM_KENTAT = (
    "pvm",
    "lahto",
    "kohde",
    "km",
    "tarkoitus",
    "ajoneuvo",
    "meno_paluu",
    "lahto_aika",
    "paluu_aika",
    "mittari_alku",
    "mittari_loppu",
    "tallenna_silti",
)
KM_ILMOITUKSET = {
    "lisatty": "Ajo tallennettu.",
    "muutettu": "Muutokset tallennettu.",
    "poistettu": "Ajo poistettu.",
    "mittarit": "Mittarilukemat tallennettu.",
    "paivaraha": "Päiväraha tallennettu.",
    "kopioitu": "Ajot kopioitu. Tarkista kellonajat ja tarkoitus, mittarilukemia ei kopioitu.",
}


def _km_arvot(matka: km.Matka) -> dict[str, str]:
    """Tallennettu ajo lomakkeen arvoiksi (kilometrit yhteen suuntaan)."""
    return {
        "pvm": matka.pvm.isoformat(),
        "lahto": matka.lahto,
        "kohde": matka.kohde,
        "km": format(matka.km_yhteen_suuntaan.normalize(), "f").replace(".", ","),
        "tarkoitus": matka.tarkoitus,
        "ajoneuvo": matka.ajoneuvo,
        "meno_paluu": "1" if matka.meno_paluu else "",
        "lahto_aika": matka.lahto_aika,
        "paluu_aika": matka.paluu_aika,
        "mittari_alku": ""
        if matka.mittari_alku is None
        else f"{matka.mittari_alku:,}".replace(",", " "),
        "mittari_loppu": ""
        if matka.mittari_loppu is None
        else f"{matka.mittari_loppu:,}".replace(",", " "),
    }


def _km_sivu(
    request: Request,
    yhteys: sqlite3.Connection,
    vuosi: int,
    arvot: dict[str, str] | None = None,
    virheet: dict[str, str] | None = None,
    muokattava: km.Matka | None = None,
    ilmoitus: str = "",
    status_code: int = 200,
    tuplat: list[km.Matka] | None = None,
    paivaraha_arvot: dict[str, str] | None = None,
) -> HTMLResponse:
    kuluva = date.today().year
    if arvot is None:
        # Uuden ajon oletukset: tämä päivä (menneen vuoden näkymässä vuoden viimeinen päivä)
        # ja edellisen ajon lähtö ja ajoneuvo.
        edellinen = yhteys.execute(
            "SELECT lahto, ajoneuvo FROM km_matkat ORDER BY pvm DESC, id DESC LIMIT 1"
        ).fetchone()
        arvot = {k: "" for k in KM_KENTAT} | {
            "pvm": (date.today() if vuosi >= kuluva else date(vuosi, 12, 31)).isoformat(),
            "lahto": edellinen["lahto"] if edellinen else "",
            "ajoneuvo": edellinen["ajoneuvo"] if edellinen else "",
        }
    vuodet = km.vuodet(yhteys) | {kuluva, kuluva - 1, vuosi}
    # Kursori ensimmäiseen virheelliseen kenttään, muuten ensimmäiseen tyhjään.
    virheet = virheet or {}
    fokus = next((k for k in KM_KENTAT if k in virheet), None)
    if fokus is None and muokattava is None:
        fokus = "kohde" if arvot.get("lahto") else "lahto"
    lukemat = km.mittarilukemat(yhteys, vuosi)
    if lukemat["alku"] is None:
        lukemat["alku"] = km.ehdotettu_alkulukema(yhteys, vuosi)
    return _sivu(
        request,
        "km.html",
        status_code=status_code,
        aktiivinen="km",
        vuosi=km.yhteenveto(yhteys, vuosi),
        vuodet=sorted(vuodet, reverse=True),
        arvot=arvot,
        virheet=virheet,
        fokus=fokus,
        tuplat=tuplat or [],
        muokattava=muokattava,
        ajoneuvot=km.ajoneuvot(yhteys),
        mittarit={k: "" if v is None else f"{v:,}".replace(",", " ") for k, v in lukemat.items()},
        tanaan=date.today().isoformat(),
        ilmoitus=ilmoitus,
        paivaraha_arvot=paivaraha_arvot
        or {"pvm": arvot.get("pvm", ""), "laji": "koko", "selite": ""},
        avaa_paivarahalomake=paivaraha_arvot is not None,
    )


def _km_vuosi(teksti: str) -> int:
    return (
        int(teksti)
        if teksti.isascii()
        and teksti.isdigit()
        and len(teksti) == 4
        and 2000 <= int(teksti) <= 2100
        else date.today().year
    )


@app.get("/km", response_class=HTMLResponse)
def km_paivakirja(request: Request, yhteys: Yhteys, vuosi: str = "", ilmoitus: str = ""):
    return _km_sivu(request, yhteys, _km_vuosi(vuosi), ilmoitus=KM_ILMOITUKSET.get(ilmoitus, ""))


async def _km_lomake(request: Request) -> dict[str, str]:
    lomake = await request.form()
    return {k: str(lomake.get(k, "")).strip() for k in KM_KENTAT}


@app.post("/km", response_class=HTMLResponse)
async def lisaa_ajo(request: Request, yhteys: Yhteys):
    arvot = await _km_lomake(request)
    matka, virheet = km.lue_lomake(arvot)
    vuosi = matka.pvm.year if matka else date.today().year
    tuplat = []
    if matka is not None and not virheet:
        tuplat = [] if arvot["tallenna_silti"] == "1" else km.kaksoiskappaleet(yhteys, matka)
    if matka is not None and not tuplat:
        try:
            km.lisaa(yhteys, matka)
        except km.KmVirhe as virhe:
            virheet = virhe.virheet
        else:
            return RedirectResponse(f"/km?vuosi={vuosi}&ilmoitus=lisatty", status_code=303)
    return _km_sivu(
        request, yhteys, vuosi, arvot=arvot, virheet=virheet, tuplat=tuplat, status_code=422
    )


# Ennen /km/{matka_id}-reittejä, jotta polkua ei tulkita ajon numeroksi.
@app.post("/km/paivaraha", response_class=HTMLResponse)
def tallenna_paivaraha(
    request: Request,
    yhteys: Yhteys,
    pvm: Annotated[str, Form()] = "",
    laji: Annotated[str, Form()] = "",
    selite: Annotated[str, Form()] = "",
    selite_mukana: Annotated[str, Form()] = "",
):
    """Päivän päiväraha km-päiväkirjan päivältä: 'koko', 'osa' tai '' (poistaa merkinnän).
    Päivän otsikon napit eivät lähetä selitettä (se pysyy ennallaan); ”Päiväraha ilman
    autoajoa” -lomake lähettää sen (selite_mukana=1)."""
    try:
        paiva = date.fromisoformat(pvm.strip())
    except ValueError:
        return _km_sivu(
            request,
            yhteys,
            date.today().year,
            virheet={"paivaraha": "Päivämäärä puuttuu tai on virheellinen."},
            status_code=422,
        )
    try:
        km.aseta_paivaraha(yhteys, paiva, laji.strip(), selite if selite_mukana else None)
    except km.KmVirhe as virhe:
        return _km_sivu(
            request,
            yhteys,
            paiva.year,
            virheet=virhe.virheet,
            status_code=422,
            paivaraha_arvot={"pvm": pvm, "laji": laji, "selite": selite} if selite_mukana else None,
        )
    return RedirectResponse(
        f"/km?vuosi={paiva.year}&ilmoitus=paivaraha#paiva-{paiva.isoformat()}", status_code=303
    )


@app.post("/km/kopioi", response_class=HTMLResponse)
def kopioi_ajot(
    request: Request,
    yhteys: Yhteys,
    lahde: Annotated[str, Form()] = "",
    pvm: Annotated[str, Form()] = "",
):
    """Kopioi päivän ajot toiselle päivälle (sama työmaa useana päivänä)."""
    try:
        lahdepaiva = date.fromisoformat(lahde.strip())
        kohdepaiva = date.fromisoformat(pvm.strip())
    except ValueError:
        return _km_sivu(
            request,
            yhteys,
            date.today().year,
            virheet={"kopioi": "Valitse päivä, jolle ajot kopioidaan."},
            status_code=422,
        )
    try:
        km.kopioi_paiva(yhteys, lahdepaiva, kohdepaiva)
    except km.KmVirhe as virhe:
        return _km_sivu(request, yhteys, lahdepaiva.year, virheet=virhe.virheet, status_code=422)
    return RedirectResponse(
        f"/km?vuosi={kohdepaiva.year}&ilmoitus=kopioitu#paiva-{kohdepaiva.isoformat()}",
        status_code=303,
    )


def _hae_ajo(yhteys: sqlite3.Connection, matka_id: int) -> km.Matka:
    matka = km.hae(yhteys, matka_id) if 1 <= matka_id <= SUURIN_ID else None
    if matka is None:
        raise HTTPException(404, "Ajoa ei löydy.")
    return matka


@app.get("/km/{matka_id}", response_class=HTMLResponse)
def muokkaa_ajoa(request: Request, yhteys: Yhteys, matka_id: int):
    matka = _hae_ajo(yhteys, matka_id)
    return _km_sivu(request, yhteys, matka.pvm.year, arvot=_km_arvot(matka), muokattava=matka)


@app.post("/km/{matka_id}", response_class=HTMLResponse)
async def tallenna_ajo(request: Request, yhteys: Yhteys, matka_id: int):
    vanha = _hae_ajo(yhteys, matka_id)
    arvot = await _km_lomake(request)
    matka, virheet = km.lue_lomake(arvot)
    tuplat = []
    if matka is not None and arvot["tallenna_silti"] != "1":
        tuplat = km.kaksoiskappaleet(yhteys, matka, ohita_id=matka_id)
    if matka is not None and not tuplat:
        try:
            km.muuta(yhteys, matka_id, matka)
        except km.KmVirhe as virhe:
            virheet = virhe.virheet
        else:
            return RedirectResponse(
                f"/km?vuosi={matka.pvm.year}&ilmoitus=muutettu", status_code=303
            )
    return _km_sivu(
        request,
        yhteys,
        vanha.pvm.year,
        arvot=arvot,
        virheet=virheet,
        muokattava=vanha,
        tuplat=tuplat,
        status_code=422,
    )


@app.post("/km/{matka_id}/poista", response_class=HTMLResponse)
def poista_ajo(request: Request, yhteys: Yhteys, matka_id: int):
    matka = _hae_ajo(yhteys, matka_id)
    try:
        km.poista(yhteys, matka_id)
    except km.KmVirhe as virhe:
        return _km_sivu(
            request,
            yhteys,
            matka.pvm.year,
            arvot=_km_arvot(matka),
            virheet=virhe.virheet,
            muokattava=matka,
            status_code=409,
        )
    return RedirectResponse(f"/km?vuosi={matka.pvm.year}&ilmoitus=poistettu", status_code=303)


@app.post("/km/mittarit/{vuosi}", response_class=HTMLResponse)
def tallenna_mittarit(
    request: Request,
    yhteys: Yhteys,
    vuosi: int,
    alku: Annotated[str, Form()] = "",
    loppu: Annotated[str, Form()] = "",
):
    if not 2000 <= vuosi <= 2100:
        raise HTTPException(404, "Vuotta ei löydy.")
    try:
        lukemat = [km.lue_mittari(t) if t.strip() else None for t in (alku, loppu)]
        km.tallenna_mittarilukemat(yhteys, vuosi, *lukemat)
    except ValueError as virhe:
        viesti = virhe.virheet["mittari"] if isinstance(virhe, km.KmVirhe) else str(virhe)
        return _km_sivu(request, yhteys, vuosi, virheet={"mittari": viesti}, status_code=422)
    return RedirectResponse(f"/km?vuosi={vuosi}&ilmoitus=mittarit", status_code=303)


# --- Raportit (vaihe 5) ------------------------------------------------------------------

pohjat.env.globals["KUUKAUDET_LYHYT"] = raportit.KUUKAUDET_LYHYT


@app.get("/raportit", response_class=HTMLResponse)
def raporttisivu(
    request: Request,
    yhteys: Yhteys,
    vuosi: str = "",
    kausi: str = "",
    ilmoitus: str = "",
    virhe: str = "",
):
    valittu = _km_vuosi(vuosi)
    kuukausittain = raportit.verokausi(yhteys, valittu) == "kuukausi"
    if kausi == "vuosi":
        alv_kausi = raportit.Kausi(valittu)
    elif kuukausittain and kausi in {str(kk) for kk in range(1, 13)}:
        alv_kausi = raportit.Kausi(valittu, int(kausi))
    else:
        alv_kausi = raportit.oletuskausi(yhteys, valittu)
    kuluva = date.today().year
    vuodet = tositteet.vuodet(yhteys) | km.vuodet(yhteys) | {kuluva, kuluva - 1, valittu}
    alv = raportit.alv_raportti(yhteys, alv_kausi)
    ilmoitettu = raportit.ilmoitus(yhteys, alv_kausi)
    return _sivu(
        request,
        "raportit.html",
        ilmoitettava=(alv_kausi.kuukausi is not None) == kuukausittain,
        ilmoitettu=ilmoitettu,
        poikkeamat=raportit.poikkeamat(alv, ilmoitettu) if ilmoitettu else [],
        ilmoitus=RAPORTTI_ILMOITUKSET.get(ilmoitus, ""),
        virhe=raportit.VIRHEET.get(virhe, ""),
        tarkiste=raportit.tarkiste(alv),
        vioittuneet=raportit.vioittuneet_vuodet(yhteys),
        aktiivinen="raportit",
        vuosi=valittu,
        vuodet=sorted(vuodet, reverse=True),
        kuluva=kuluva,
        kuukausittain=kuukausittain,
        alv=alv,
        verokausi_asetettu=raportit.verokausi_asetettu(yhteys, valittu),
        vero=raportit.veroilmoitus(yhteys, valittu),
    )


RAPORTTI_ILMOITUKSET = {"ilmoitettu": "Kausi merkitty ilmoitetuksi. Sen luvut on tallennettu."}


@app.post("/raportit/alv/ilmoitettu")
def merkitse_alv_ilmoitetuksi(
    yhteys: Yhteys,
    vuosi: Annotated[str, Form()] = "",
    kausi: Annotated[str, Form()] = "",
    tarkiste: Annotated[str, Form()] = "",
    oikaisu_tehty: Annotated[str, Form()] = "",
):
    valittu = _km_vuosi(vuosi)
    if kausi == "vuosi":
        alv_kausi = raportit.Kausi(valittu)
    elif kausi in {str(kk) for kk in range(1, 13)}:
        alv_kausi = raportit.Kausi(valittu, int(kausi))
    else:
        raise HTTPException(400, "Valitse kausi.")
    paluu = f"/raportit?vuosi={valittu}&kausi={kausi}"
    try:
        raportit.merkitse_ilmoitetuksi(
            yhteys, alv_kausi, nahty_tarkiste=tarkiste, oikaisu_vahvistettu=oikaisu_tehty == "1"
        )
    except raportit.IlmoitusVirhe as virhe:
        return RedirectResponse(f"{paluu}&virhe={virhe.koodi}", status_code=303)
    return RedirectResponse(f"{paluu}&ilmoitus=ilmoitettu", status_code=303)


@app.get("/raportit/{vuosi}/excel")
def excel_vienti(yhteys: Yhteys, vuosi: int):
    if not 2000 <= vuosi <= 2100:
        raise HTTPException(404, "Vuotta ei löydy.")
    sisalto = vienti.tee_excel(yhteys, vuosi)
    try:  # kopio vienti/<vuosi>_kirjanpito.xlsx (vuodenvaihde); ei estä latausta
        vienti.tallenna_kopio(sisalto, vuosi)
    except OSError as virhe:
        loki.warning("Excel-kopion tallennus epäonnistui: %s", type(virhe).__name__)
    return Response(
        sisalto,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{vienti.tiedostonimi(vuosi)}"'},
    )
