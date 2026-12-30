"""Kuitin luenta Claude API:lla (skill kuitin-luenta).

Luenta palauttaa aina vain ehdotuksen. Mikään luettu arvo ei ole kirjanpitoa ennen kuin
Valto hyväksyy sen hyväksyntänäkymässä. Lokiin kirjataan vain kesto ja tokenimäärät,
ei kuvaa eikä sen sisältöä.
"""

import base64
import io
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import anthropic
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from app.asetukset import OmaYritys
from app.rahat import SUURIN_SUMMA

register_heif_opener()  # iPhonen HEIC-kuvat Pillowiin

loki = logging.getLogger("kirjanpito.luenta")

OLETUSMALLI = "claude-sonnet-5-5"
KUVAT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}
TUETUT = KUVAT | {".pdf"}
PISIN_SIVU = 1600  # px; isommat kuvat pienennetään ennen lähetystä
MAX_TOKENIT = 8000
YRITYKSET = 2  # skill: yksi uusintayritys, sitten "luenta epäonnistui"

# Kentät, joihin hyväksyntänäkymä voi merkitä epävarmuuden.
KENTAT = [
    "tyyppi",
    "pvm",
    "maksutapa",
    "vastapuoli",
    "laskunumero",
    "erapaiva",
    "hyvitettava",
    "kuvaus",
    "kululaji",
    "rivit",
    "alv",
    "loppusumma",
    "tosite",
]


def _nullable(skeema: dict) -> dict:
    return {"anyOf": [skeema, {"type": "null"}]}


def skeema(kululajit: list[str]) -> dict:
    """Vastauksen JSON-skeema. Summat merkkijonoina, joista sovellus tekee Decimal-arvot."""
    teksti = {"type": "string"}
    return {
        "type": "object",
        "properties": {
            "tyyppi": {"type": "string", "enum": ["osto", "myynti"]},
            "pvm": _nullable({"type": "string", "format": "date"}),
            "vastapuoli": _nullable(teksti),
            "y_tunnus": _nullable(teksti),
            "laskunumero": _nullable(teksti),
            "erapaiva": _nullable({"type": "string", "format": "date"}),
            "hyvitettava_laskunumero": _nullable(teksti),
            "kuvaus": teksti,
            "kululaji_ehdotus": _nullable({"type": "string", "enum": kululajit}),
            "rivit": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "alv_prosentti": teksti,
                        "veroton": teksti,
                        "alv_euro": teksti,
                        "verollinen": teksti,
                    },
                    "required": ["alv_prosentti", "veroton", "alv_euro", "verollinen"],
                    "additionalProperties": False,
                },
            },
            "loppusumma": _nullable(teksti),
            "maksutapa": _nullable(
                {"type": "string", "enum": ["kortti", "käteinen", "lasku", "mobiilimaksu"]}
            ),
            "epavarmat_kentat": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kentta": {"type": "string", "enum": KENTAT},
                        "syy": teksti,
                    },
                    "required": ["kentta", "syy"],
                    "additionalProperties": False,
                },
            },
        },
        "required": [
            "tyyppi",
            "pvm",
            "vastapuoli",
            "y_tunnus",
            "laskunumero",
            "erapaiva",
            "hyvitettava_laskunumero",
            "kuvaus",
            "kululaji_ehdotus",
            "rivit",
            "loppusumma",
            "maksutapa",
            "epavarmat_kentat",
        ],
        "additionalProperties": False,
    }


def _oma_yritys_ohje(oma: OmaYritys | None) -> str:
    if oma is None:
        return (
            "Yrittäjän oman yrityksen nimeä ja Y-tunnusta ei ole kerrottu. Jos lasku näyttää "
            "yrittäjän itse lähettämältä myyntilaskulta, palauta tyyppi myynti ja merkitse "
            '"tyyppi" epävarmaksi.'
        )
    tunnus = f", Y-tunnus {oma.y_tunnus}" if oma.y_tunnus else ""
    return (
        f"Yrittäjän oma yritys on {oma.nimi or '(nimi puuttuu)'}{tunnus}. Jos tämä yritys on "
        "laskun lähettäjä (myyjä, laskuttaja), kyse on yrittäjän omasta myyntilaskusta: tyyppi "
        "myynti. Jos se on laskun vastaanottaja (ostaja), kyse on ostolaskusta: tyyppi osto."
    )


def ohje(kululajit: list[dict], alv_kannat: list[str], oma: OmaYritys | None = None) -> str:
    """Järjestelmäkehote. Pysyy samana kuitista toiseen (välimuisti)."""
    lajit = "\n".join(
        f"- {k['nimi']}" + ("" if k["alv_vahennys"] else " (ALV ei vähennettävissä)")
        for k in kululajit
        if k["tyyppi"] == "meno"
    )
    kannat = ", ".join(f"{k} %" for k in alv_kannat)
    return f"""Luet suomalaisen toiminimiyrittäjän kuitteja, ostolaskuja ja omia myyntilaskuja
kirjanpitoa varten.
Palautat ehdotuksen, jonka yrittäjä tarkistaa. Jos et ole varma jostain, kerro se
epavarmat_kentat-listassa lyhyellä suomenkielisellä syyllä. Älä arvaa hiljaa.

Säännöt:
- ALV-erittely on yleensä kuitin alaosassa taulukkona: kanta, veroton (netto), vero,
  verollinen (brutto). Käytä sitä, älä laske itse, jos erittely näkyy.
- Palauta rivit-listaan yksi rivi per ALV-kanta, ei per tuote.
- Jos erittelyä ei ole, laske verollisesta summasta ja merkitse "alv" epävarmaksi.
- Summat merkkijonoina pisteellä ja kahdella desimaalilla: "1234.50". Kuitissa desimaali-
  erotin on pilkku ja tuhaterotin välilyönti tai piste: 1 234,50 = "1234.50".
- ALV-prosentti merkkijonona ilman %-merkkiä: "25.5", "13.5", "10", "0".
- Voimassa olevat kannat: {kannat}. Jos kuitissa on muu kanta (esim. vuoden 2025 14 %),
  palauta se silti ja merkitse "alv" epävarmaksi.
- Päivämäärä kuitissa muodossa 3.11.2026, 03.11.26 tai 2026-11-03. Palauta ISO-muodossa.
- "Yhteensä", "Summa" tai "Maksettava" on loppusumma. Älä sekoita "Käteinen annettu"
  tai "Takaisin" -riveihin.
- Huoltoasemakuitissa polttoaine ja kauppatavarat voivat olla eri kannoissa.
- Ravintolakuitissa tippi voi olla erillinen rivi ilman ALV:tä (kanta 0).
- Pelkkä maksupäätteen korttikuitti ilman tuotteita ja ALV-erittelyä ei kelpaa tositteeksi:
  merkitse "tosite" epävarmaksi syyllä "Pelkkä korttikuitti, ALV-erittely puuttuu".
- Jos kuva ei ole kuitti tai lasku, merkitse "tosite" epävarmaksi ja kerro syy.
- vastapuoli: kaupan tai yrityksen nimi lyhyesti, esim. "Bauhaus Espoo".
- kuvaus: lyhyt, mitä ostettiin, esim. "Maalarinteippi ja telat".
- tyyppi: "osto", ellei kyse ole yrittäjän itse lähettämästä myyntilaskusta.
  {_oma_yritys_ohje(oma)}
- laskunumero, erapaiva ja hyvitettava_laskunumero vain myyntilaskuille, muuten null.

Myyntilasku (tyyppi myynti):
- vastapuoli: asiakas eli laskun vastaanottaja, ei yrittäjän oma yritys.
- y_tunnus: asiakkaan Y-tunnus, jos se näkyy.
- pvm: laskun päivämäärä. erapaiva: eräpäivä ISO-muodossa. Jos laskussa on vain maksuehto
  (esim. "14 pv netto"), laske eräpäivä laskun päivästä ja merkitse "erapaiva" epävarmaksi.
- laskunumero: laskun numero sellaisenaan (ei viitenumeroa).
- kuvaus: lyhyesti, mitä laskutettiin, esim. "Myyntityö lokakuu".
- rivit: ALV-erittely kannoittain kuten kuiteissa. Jos myynti on ALV 0 % (esim. käännetty
  verovelvollisuus tai EU-myynti), käytä kantaa "0".
- maksutapa: "lasku". kululaji_ehdotus: null.
- Hyvityslasku (otsikko esim. "Hyvityslasku" tai "Hyvitys"): kaikki summat ja rivit
  miinusmerkkisinä, esim. "-1255.00". hyvitettava_laskunumero: sen alkuperäisen laskun
  numero, johon hyvitys viittaa. Jos viittausta ei näy, palauta null ja merkitse
  "hyvitettava" epävarmaksi. Tavallisessa laskussa hyvitettava_laskunumero on null.
- maksutapa: kortti, käteinen, mobiilimaksu (esim. MobilePay) tai lasku (maksetaan myöhemmin).
  Jos maksutapa ei näy kuitissa, palauta null ja merkitse "maksutapa" epävarmaksi.
- kululaji_ehdotus (ostoille) valitaan näistä:
{lajit}"""


class LuentaVirhe(Exception):
    """Luenta epäonnistui. Viesti on suomeksi ja näytetään Valtolle."""


@dataclass
class Luentatulos:
    ehdotus: dict
    malli: str
    syote_tokenit: int
    tuloste_tokenit: int
    kesto_s: float


def _sisaltolohko(polku: Path) -> dict:
    """Kuva base64-muodossa (pienennettynä) tai PDF document-lohkona."""
    paate = polku.suffix.lower()
    if paate not in TUETUT:
        raise LuentaVirhe(f"Tiedostomuotoa {paate or '(ei päätettä)'} ei tueta.")
    if paate == ".pdf":
        try:
            data = base64.standard_b64encode(polku.read_bytes()).decode("ascii")
        except OSError as virhe:
            raise LuentaVirhe("PDF:ää ei voitu avata. Onko tiedosto ladattu iCloudista?") from virhe
        return {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
        }
    try:
        with Image.open(polku) as kuva:
            kuva = ImageOps.exif_transpose(kuva).convert("RGB")
            kuva.thumbnail((PISIN_SIVU, PISIN_SIVU))
            puskuri = io.BytesIO()
            kuva.save(puskuri, format="JPEG", quality=88)
    except OSError as virhe:
        raise LuentaVirhe("Kuvaa ei voitu avata. Onko tiedosto ladattu iCloudista?") from virhe
    data = base64.standard_b64encode(puskuri.getvalue()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def _pyynto(malli: str, ohjeteksti: str, lohko: dict, kululajit: list[str]) -> dict:
    pyynto = {
        "model": malli,
        "max_tokens": MAX_TOKENIT,
        "system": ohjeteksti,
        "output_config": {
            "effort": "medium",
            "format": {"type": "json_schema", "schema": skeema(kululajit)},
        },
        "messages": [
            {
                "role": "user",
                "content": [lohko, {"type": "text", "text": "Lue tämä tosite."}],
            }
        ],
    }
    # Turvaluokittelijan hylkäys ajetaan automaattisesti toisella mallilla (ei Haikulla).
    if not malli.startswith("claude-haiku"):
        pyynto["betas"] = ["server-side-fallback-2026-07-01"]
        pyynto["fallbacks"] = "default"
    return pyynto


def _vastaus_jsoniksi(vastaus) -> dict:
    if vastaus.stop_reason == "refusal":
        raise LuentaVirhe("Claude kieltäytyi lukemasta tositetta.")
    if vastaus.stop_reason == "max_tokens":
        raise LuentaVirhe("Vastaus katkesi kesken.")
    teksti = next((b.text for b in vastaus.content if b.type == "text"), None)
    if teksti is None:
        raise LuentaVirhe("Clauden vastaus oli tyhjä.")
    try:
        return normalisoi(json.loads(teksti))
    except json.JSONDecodeError as virhe:
        raise LuentaVirhe("Clauden vastausta ei saatu luettua.") from virhe


MAKSUTAVAT = ("kortti", "käteinen", "lasku", "mobiilimaksu")
RIVIN_KENTAT = ("alv_prosentti", "veroton", "alv_euro", "verollinen")


def _summa(arvo) -> str | None:
    """Merkkijono, joka on järkevä Decimal-summa (äärellinen, ei valtava), muuten None."""
    if not isinstance(arvo, str):
        return None
    try:
        luku = Decimal(arvo.strip())
    except InvalidOperation:
        return None
    if not luku.is_finite() or abs(luku) >= SUURIN_SUMMA:
        return None
    return arvo.strip()


def _teksti(arvo) -> str | None:
    return arvo.strip() if isinstance(arvo, str) and arvo.strip() else None


def normalisoi(data) -> dict:
    """Tarkistaa ehdotuksen muodon ja korjaa sen turvalliseksi.

    Skeema rajaa vastauksen jo API:ssa, mutta tämä suojaa myös vanhoja tai rikkinäisiä rivejä.
    Kelvoton arvo poistetaan ja kenttä merkitään epävarmaksi: Valto täyttää sen itse.
    """
    if not isinstance(data, dict):
        raise LuentaVirhe("Clauden vastausta ei saatu luettua.")
    epavarmat = (
        [
            {"kentta": k["kentta"], "syy": k["syy"]}
            for k in data.get("epavarmat_kentat") or []
            if isinstance(k, dict)
            and isinstance(k.get("kentta"), str)
            and isinstance(k.get("syy"), str)
        ]
        if isinstance(data.get("epavarmat_kentat"), list)
        else []
    )

    def epavarma(kentta: str, syy: str) -> None:
        epavarmat.append({"kentta": kentta, "syy": syy})

    pvm = _teksti(data.get("pvm"))
    if pvm is not None:
        try:
            date.fromisoformat(pvm)
        except ValueError:
            epavarma("pvm", "Päivämäärää ei saatu luettua.")
            pvm = None
    erapaiva = _teksti(data.get("erapaiva"))
    if erapaiva is not None:
        try:
            date.fromisoformat(erapaiva)
        except ValueError:
            epavarma("erapaiva", "Eräpäivää ei saatu luettua.")
            erapaiva = None
    rivit = []
    for rivi in data.get("rivit") if isinstance(data.get("rivit"), list) else []:
        arvot = {k: _summa(rivi.get(k)) for k in RIVIN_KENTAT} if isinstance(rivi, dict) else {}
        if arvot and all(v is not None for v in arvot.values()):
            rivit.append(arvot)
        else:
            epavarma("rivit", "Osa riveistä ei ollut luettavissa.")
    loppusumma = _summa(data.get("loppusumma"))
    if data.get("loppusumma") is not None and loppusumma is None:
        epavarma("loppusumma", "Loppusummaa ei saatu luettua.")
    maksutapa = data.get("maksutapa") if data.get("maksutapa") in MAKSUTAVAT else None
    return {
        "tyyppi": "myynti" if data.get("tyyppi") == "myynti" else "osto",
        "pvm": pvm,
        "vastapuoli": _teksti(data.get("vastapuoli")),
        "y_tunnus": _teksti(data.get("y_tunnus")),
        "laskunumero": _teksti(data.get("laskunumero")),
        "erapaiva": erapaiva,
        "hyvitettava_laskunumero": _teksti(data.get("hyvitettava_laskunumero")),
        "kuvaus": _teksti(data.get("kuvaus")) or "",
        "kululaji_ehdotus": _teksti(data.get("kululaji_ehdotus")),
        "rivit": rivit,
        "loppusumma": loppusumma,
        "maksutapa": maksutapa,
        "epavarmat_kentat": epavarmat,
    }


def lue(
    polku: Path,
    kululajit: list[dict],
    alv_kannat: list[str],
    asiakas: anthropic.Anthropic | None = None,
    malli: str | None = None,
    oma_yritys: OmaYritys | None = None,
) -> Luentatulos:
    """Lukee tositteen ja palauttaa ehdotuksen. Nostaa LuentaVirheen, jos luenta ei onnistu."""
    malli = malli or os.environ.get("KIRJANPITO_MALLI") or OLETUSMALLI
    lohko = _sisaltolohko(polku)
    menolajit = [k["nimi"] for k in kululajit if k["tyyppi"] == "meno"]
    pyynto = _pyynto(malli, ohje(kululajit, alv_kannat, oma_yritys), lohko, menolajit)
    asiakas = asiakas or anthropic.Anthropic()

    viimeisin: Exception | None = None
    for yritys in range(1, YRITYKSET + 1):
        alku = time.monotonic()
        try:
            vastaus = asiakas.beta.messages.create(**pyynto)
            ehdotus = _vastaus_jsoniksi(vastaus)
        except anthropic.AuthenticationError as virhe:
            raise LuentaVirhe(
                "API-avain ei kelpaa. Tarkista ANTHROPIC_API_KEY .env-tiedostosta."
            ) from virhe
        except anthropic.BadRequestError as virhe:
            if "credit balance" in str(virhe.message):
                raise LuentaVirhe(
                    "Claude-tilin saldo on loppu. Lisää saldoa osoitteessa console.anthropic.com "
                    "(kohta Plans & Billing). Kuitit luetaan, kun avaat Saapuneet uudelleen."
                ) from virhe
            raise LuentaVirhe(f"API hylkäsi pyynnön: {virhe.message}") from virhe
        except (anthropic.APIStatusError, anthropic.APIConnectionError, LuentaVirhe) as virhe:
            viimeisin = virhe
            loki.warning(
                "luenta epäonnistui (yritys %s/%s): %s", yritys, YRITYKSET, type(virhe).__name__
            )
            continue
        kesto = time.monotonic() - alku
        kaytto = vastaus.usage
        loki.info(
            "luenta %.1f s, malli %s, tokenit sisään %s / ulos %s",
            kesto,
            malli,
            kaytto.input_tokens,
            kaytto.output_tokens,
        )
        return Luentatulos(ehdotus, malli, kaytto.input_tokens, kaytto.output_tokens, kesto)
    if isinstance(viimeisin, LuentaVirhe):
        raise viimeisin
    if isinstance(viimeisin, anthropic.APIConnectionError):
        raise LuentaVirhe("Ei yhteyttä Clauden palveluun. Tarkista verkko.") from viimeisin
    raise LuentaVirhe("Clauden palvelu ei vastannut. Yritä myöhemmin uudelleen.") from viimeisin
