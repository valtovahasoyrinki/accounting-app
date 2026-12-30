"""Luo keksityt demokuitit luentatestiin (tests/kuitit/) oikeine arvoineen.

Käyttö:  .venv/bin/python scripts/demokuitit.py

Kaupat ja yritykset ovat keksittyjä. Kuitit kattavat kuitin-luenta-skillin tapaukset:
tavallinen kauppa, huoltoasema (kaksi kantaa), ravintola tippeineen, verkkokaupan PDF-lasku,
oma myyntilasku PDF:nä, vino ja huonosti valaistu kuva, pitkä kuitti, alennus, pelkkä
korttitosite ja iPhonen HEIC-kuva. Summat lasketaan Decimal-tyyppinä kannoittain kuten
oikeissa kuiteissa (ALV-erittely kannan yhteissummasta).
"""

import json
import random
import sys
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont
from pillow_heif import from_pillow

PROJEKTI = Path(__file__).resolve().parent.parent
KUITIT = PROJEKTI / "tests" / "kuitit"
D = Decimal
SENTTI = D("0.01")


def fontti(nimi: str, koko: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(f"/System/Library/Fonts/{nimi}", koko)


def e(summa: Decimal) -> str:
    """Suomalainen muoto ilman euromerkkiä: 1 234,50."""
    return f"{summa:,.2f}".replace(",", " ").replace(".", ",")


@dataclass
class Kuitti:
    nimi: str
    vastapuoli: str
    otsikko: list[str]
    pvm: str  # ISO
    pvm_kuitissa: str
    tuotteet: list[tuple[str, Decimal, str]]  # (nimi, verollinen, kanta)
    maksutapa: str = "kortti"
    kululaji: str = "Aine- ja tarvikeostot"
    kuvaus: str = ""
    tippi: Decimal | None = None
    tyyppi: str = "osto"
    laskunumero: str | None = None
    efekti: str = ""  # "" | "vino" | "hamara" | "heic"
    epavarmat: list[str] = field(default_factory=list)  # pakko merkitä epävarmaksi

    def ryhmat(self) -> dict[str, Decimal]:
        ryhmat: dict[str, Decimal] = {}
        for _, summa, kanta in self.tuotteet:
            ryhmat[kanta] = ryhmat.get(kanta, D(0)) + summa
        return ryhmat

    def erittely(self) -> list[dict[str, str]]:
        rivit = []
        for kanta, brutto in sorted(self.ryhmat().items(), key=lambda x: -D(x[0])):
            alv = (brutto * D(kanta) / (100 + D(kanta))).quantize(SENTTI, ROUND_HALF_UP)
            rivit.append(
                {
                    "alv_prosentti": kanta,
                    "veroton": f"{brutto - alv:.2f}",
                    "alv_euro": f"{alv:.2f}",
                    "verollinen": f"{brutto:.2f}",
                }
            )
        if self.tippi:
            rivit.append(
                {
                    "alv_prosentti": "0",
                    "veroton": f"{self.tippi:.2f}",
                    "alv_euro": "0.00",
                    "verollinen": f"{self.tippi:.2f}",
                }
            )
        return rivit

    def yhteensa(self) -> Decimal:
        return sum(self.ryhmat().values(), D(0)) + (self.tippi or D(0))

    def oikeat(self) -> dict:
        return {
            "tyyppi": self.tyyppi,
            "pvm": self.pvm,
            "vastapuoli": self.vastapuoli,
            "y_tunnus": None,
            "laskunumero": self.laskunumero,
            "kuvaus": self.kuvaus,
            "kululaji_ehdotus": self.kululaji,
            "rivit": self.erittely(),
            "loppusumma": f"{self.yhteensa():.2f}",
            "maksutapa": self.maksutapa,
            "epavarmat_kentat": [],
        }


def piirra_kuitti(k: Kuitti) -> Image.Image:
    """Lämpöpaperikuitti: tasalevyinen fontti, keskitetty otsikko, ALV-erittely alhaalla."""
    leveys = 640
    iso, normaali, pieni = fontti("Menlo.ttc", 30), fontti("Menlo.ttc", 25), fontti("Menlo.ttc", 21)
    rivit: list[tuple[str, str, ImageFont.FreeTypeFont, str]] = []  # (vasen, oikea, fontti, tapa)
    for i, teksti in enumerate(k.otsikko):
        rivit.append((teksti, "", iso if i == 0 else pieni, "keski"))
    rivit.append(("", "", pieni, ""))
    rivit.append((k.pvm_kuitissa, "Kassa 2", pieni, ""))
    rivit.append(("", "", pieni, ""))
    for nimi, summa, kanta in k.tuotteet:
        merkki = {"25.5": "A", "13.5": "B", "10": "C", "0": "D"}[kanta]
        rivit.append((nimi, f"{e(summa)} {merkki}", normaali, ""))
    rivit.append(("-" * 40, "", pieni, "viiva"))
    if k.tippi:
        rivit.append(("VÄLISUMMA", e(k.yhteensa() - k.tippi), normaali, ""))
        rivit.append(("TIPPI", e(k.tippi), normaali, ""))
    rivit.append(("YHTEENSÄ", f"{e(k.yhteensa())} EUR", iso, ""))
    rivit.append(("", "", pieni, ""))
    rivit.append(("ALV%    NETTO     VERO   BRUTTO", "", pieni, ""))
    for r in k.erittely():
        if r["alv_prosentti"] == "0" and k.tippi:
            continue
        merkki = {"25.5": "A", "13.5": "B", "10": "C", "0": "D"}[r["alv_prosentti"]]
        kanta = r["alv_prosentti"].replace(".", ",")
        rivit.append(
            (
                f"{merkki} {kanta:>4} {e(D(r['veroton'])):>8} {e(D(r['alv_euro'])):>7} "
                f"{e(D(r['verollinen'])):>8}",
                "",
                pieni,
                "",
            )
        )
    rivit.append(("", "", pieni, ""))
    maksu = {"kortti": "KORTTIMAKSU", "käteinen": "KÄTEINEN", "mobiilimaksu": "MOBILEPAY"}
    rivit.append((maksu[k.maksutapa], e(k.yhteensa()), normaali, ""))
    if k.maksutapa == "käteinen":
        annettu = (k.yhteensa() / 10).to_integral_value(rounding="ROUND_CEILING") * 10
        rivit.append(("ANNETTU", e(annettu), normaali, ""))
        rivit.append(("TAKAISIN", e(annettu - k.yhteensa()), normaali, ""))
    rivit.append(("", "", pieni, ""))
    rivit.append(("KIITOS KÄYNNISTÄ!", "", normaali, "keski"))

    korkeus = 60 + sum(int(f.size * 1.45) for _, _, f, _ in rivit)
    kuva = Image.new("RGB", (leveys, korkeus), (251, 250, 245))
    piirto = ImageDraw.Draw(kuva)
    y = 30
    for vasen, oikea, f, tapa in rivit:
        if tapa == "keski":
            piirto.text(
                ((leveys - piirto.textlength(vasen, font=f)) / 2, y),
                vasen,
                font=f,
                fill=(30, 30, 30),
            )
        else:
            piirto.text((36, y), vasen, font=f, fill=(30, 30, 30))
        if oikea:
            piirto.text(
                (leveys - 36 - piirto.textlength(oikea, font=f), y),
                oikea,
                font=f,
                fill=(30, 30, 30),
            )
        y += int(f.size * 1.45)
    return kuva


def valokuvaksi(kuva: Image.Image, efekti: str, satunnainen: random.Random) -> Image.Image:
    """Simuloi puhelimella otettua kuvaa: pöytä taustalla, vinous, sumeus, huono valo."""
    if not efekti or efekti == "heic":
        tausta = Image.new("RGB", (kuva.width + 160, kuva.height + 160), (88, 76, 64))
        tausta.paste(kuva, (80, 80))
        return tausta
    tausta = Image.new("RGB", (kuva.width + 400, kuva.height + 300), (70, 62, 55))
    kulma = 7 if efekti == "vino" else -3
    kierretty = kuva.rotate(
        kulma, expand=True, fillcolor=(70, 62, 55), resample=Image.Resampling.BICUBIC
    )
    tausta.paste(kierretty, (120, 90))
    tausta = tausta.filter(ImageFilter.GaussianBlur(1.2 if efekti == "vino" else 1.6))
    if efekti == "hamara":
        tausta = ImageEnhance.Brightness(tausta).enhance(0.62)
        tausta = ImageEnhance.Contrast(tausta).enhance(0.7)
        kohina = Image.effect_noise(tausta.size, 28).convert("RGB")
        tausta = Image.blend(tausta, kohina, 0.12)
    return tausta


def piirra_lasku(k: Kuitti, myyja: list[str], ostaja: list[str], erapaiva: str) -> Image.Image:
    """A4-lasku (150 dpi) PDF:ksi: myyjä, ostaja, rivit, ALV-erittely, maksutiedot."""
    leveys, korkeus = 1240, 1754
    kuva = Image.new("RGB", (leveys, korkeus), "white")
    p = ImageDraw.Draw(kuva)
    h, hb = fontti("Helvetica.ttc", 26), fontti("Helvetica.ttc", 44)
    musta = (20, 20, 20)
    p.text((100, 100), myyja[0], font=hb, fill=musta)
    for i, r in enumerate(myyja[1:]):
        p.text((100, 165 + i * 36), r, font=h, fill=musta)
    p.text((780, 100), "LASKU", font=hb, fill=musta)
    tiedot = [
        ("Laskun numero", k.laskunumero or ""),
        ("Päivämäärä", k.pvm_kuitissa),
        ("Eräpäivä", erapaiva),
        ("Viitenumero", "12345 67890"),
    ]
    for i, (a, b) in enumerate(tiedot):
        p.text((780, 175 + i * 36), a, font=h, fill=musta)
        p.text((1000, 175 + i * 36), b, font=h, fill=musta)
    p.text((100, 380), "Laskutetaan:", font=h, fill=musta)
    for i, r in enumerate(ostaja):
        p.text((100, 420 + i * 36), r, font=h, fill=musta)
    y = 620
    for otsikko, x in (("Tuote", 100), ("ALV %", 700), ("Yhteensä", 950)):
        p.text((x, y), otsikko, font=h, fill=musta)
    y += 44
    p.line((100, y, 1140, y), fill=musta, width=2)
    y += 20
    for nimi, summa, kanta in k.tuotteet:
        p.text((100, y), nimi, font=h, fill=musta)
        p.text((700, y), kanta.replace(".", ","), font=h, fill=musta)
        p.text((1140 - p.textlength(e(summa), font=h), y), e(summa), font=h, fill=musta)
        y += 40
    y += 30
    p.line((600, y, 1140, y), fill=musta, width=2)
    y += 20
    for r in k.erittely():
        rivi = (
            f"ALV {r['alv_prosentti'].replace('.', ',')} %  veroton {e(D(r['veroton']))}  "
            f"vero {e(D(r['alv_euro']))}"
        )
        p.text((1140 - p.textlength(rivi, font=h), y), rivi, font=h, fill=musta)
        y += 40
    loppu = f"Maksettava yhteensä {e(k.yhteensa())} EUR"
    p.text((1140 - p.textlength(loppu, font=hb), y + 20), loppu, font=hb, fill=musta)
    p.text((100, 1550), "IBAN FI00 1234 5600 0007 85 (esimerkkitili)", font=h, fill=musta)
    return kuva


OMA_YRITYS = ["Toiminimi Valto Testi", "Kotikatu 1, 02100 ESPOO", "Y-tunnus 9999999-5"]


@dataclass
class Myyntilasku:
    """Invoicer-tyylinen myyntilasku: rivihinnat verottomina, ALV lasketaan kannan summasta."""

    nimi: str
    asiakas: list[str]
    laskunumero: str
    pvm: str  # ISO
    erapaiva: str  # ISO
    rivit: list[tuple[str, Decimal, str, Decimal, str]]  # (kuvaus, määrä, yks., à-hinta, kanta)
    kuvaus: str
    hyvittaa: str | None = None
    lisateksti: list[str] = field(default_factory=list)

    def ryhmat(self) -> dict[str, Decimal]:
        ryhmat: dict[str, Decimal] = {}
        for _, maara, _, hinta, kanta in self.rivit:
            ryhmat[kanta] = ryhmat.get(kanta, D(0)) + maara * hinta
        return ryhmat

    def erittely(self) -> list[dict[str, str]]:
        tulos = []
        for kanta, veroton in sorted(self.ryhmat().items(), key=lambda x: -D(x[0])):
            alv = (veroton * D(kanta) / 100).quantize(SENTTI, ROUND_HALF_UP)
            tulos.append(
                {
                    "alv_prosentti": kanta,
                    "veroton": f"{veroton:.2f}",
                    "alv_euro": f"{alv:.2f}",
                    "verollinen": f"{veroton + alv:.2f}",
                }
            )
        return tulos

    def yhteensa(self) -> Decimal:
        return sum((D(r["verollinen"]) for r in self.erittely()), D(0))

    def oikeat(self) -> dict:
        return {
            "tyyppi": "myynti",
            "pvm": self.pvm,
            "vastapuoli": self.asiakas[0],
            "y_tunnus": None,
            "laskunumero": self.laskunumero,
            "erapaiva": self.erapaiva,
            "hyvitettava_laskunumero": self.hyvittaa,
            "kuvaus": self.kuvaus,
            "kululaji_ehdotus": None,
            "rivit": self.erittely(),
            "loppusumma": f"{self.yhteensa():.2f}",
            "maksutapa": "lasku",
            "epavarmat_kentat": [],
        }


def _fi_pvm(iso: str) -> str:
    v, k, p = iso.split("-")
    return f"{int(p)}.{int(k)}.{v}"


def piirra_invoicer(lasku: Myyntilasku) -> Image.Image:
    """A4 (150 dpi) kuten Invoicerin PDF: otsikkotiedot oikealla, rivitaulukko, alatunniste."""
    leveys, korkeus = 1240, 1754
    kuva = Image.new("RGB", (leveys, korkeus), "white")
    p = ImageDraw.Draw(kuva)
    h, hp = fontti("Helvetica.ttc", 24), fontti("Helvetica.ttc", 20)
    ho, hb = fontti("HelveticaNeue.ttc", 30), fontti("HelveticaNeue.ttc", 40)
    musta, harmaa = (25, 25, 25), (110, 110, 110)

    def oikealle(x: int, y: int, teksti: str, f=h, vari=musta) -> None:
        p.text((x - p.textlength(teksti, font=f), y), teksti, font=f, fill=vari)

    p.text((90, 90), OMA_YRITYS[0], font=ho, fill=musta)
    p.text((90, 135), OMA_YRITYS[1], font=hp, fill=harmaa)
    otsikko = "HYVITYSLASKU" if lasku.hyvittaa else "LASKU"
    p.text((700, 90), otsikko, font=hb, fill=musta)
    tiedot = [
        ("Päivämäärä", _fi_pvm(lasku.pvm)),
        ("Laskun numero", lasku.laskunumero),
        ("Viitenumero", f"{lasku.laskunumero}3"),
        ("Eräpäivä", _fi_pvm(lasku.erapaiva)),
        ("Maksuehto", "14 päivää netto"),
        ("Viivästyskorko", "11,5 %"),
    ]
    if lasku.hyvittaa:
        tiedot.insert(2, ("Hyvittää laskun", lasku.hyvittaa))
    for i, (a, b) in enumerate(tiedot):
        p.text((700, 160 + i * 34), a, font=hp, fill=harmaa)
        p.text((930, 160 + i * 34), b, font=h, fill=musta)
    p.text((90, 300), "Vastaanottaja", font=hp, fill=harmaa)
    for i, r in enumerate(lasku.asiakas):
        p.text((90, 335 + i * 34), r, font=h, fill=musta)

    y = 620
    sarakkeet = [
        ("Kuvaus", 90, "v"),
        ("Määrä", 640, "o"),
        ("à-hinta", 800, "o"),
        ("ALV %", 900, "o"),
        ("ALV €", 1020, "o"),
        ("Yhteensä", 1150, "o"),
    ]
    for teksti, x, tapa in sarakkeet:
        (
            p.text((x, y), teksti, font=hp, fill=harmaa)
            if tapa == "v"
            else oikealle(x, y, teksti, hp, harmaa)
        )
    y += 36
    p.line((90, y, 1150, y), fill=(200, 200, 200), width=2)
    y += 16
    for kuvaus, maara, yks, hinta, kanta in lasku.rivit:
        veroton = maara * hinta
        alv = (veroton * D(kanta) / 100).quantize(SENTTI, ROUND_HALF_UP)
        p.text((90, y), kuvaus, font=h, fill=musta)
        oikealle(640, y, f"{e(maara).replace(',00', '')} {yks}")
        oikealle(800, y, e(hinta))
        oikealle(900, y, kanta.replace(".", ","))
        oikealle(1020, y, e(alv))
        oikealle(1150, y, e(veroton))
        y += 40
    y += 24
    p.line((640, y, 1150, y), fill=(200, 200, 200), width=2)
    y += 20
    veroton_yht = sum(lasku.ryhmat().values(), D(0))
    alv_yht = sum((D(r["alv_euro"]) for r in lasku.erittely()), D(0))
    for a, b in (("Veroton yhteensä", e(veroton_yht)), ("ALV yhteensä", e(alv_yht))):
        p.text((640, y), a, font=h, fill=musta)
        oikealle(1150, y, b)
        y += 38
    p.text((640, y + 10), "Yhteensä EUR", font=ho, fill=musta)
    oikealle(1150, y + 10, e(lasku.yhteensa()), ho)
    y += 90
    for teksti in lasku.lisateksti:
        p.text((90, y), teksti, font=h, fill=musta)
        y += 36

    p.line((90, 1560, 1150, 1560), fill=(200, 200, 200), width=2)
    alatunniste = [
        (OMA_YRITYS[0], OMA_YRITYS[1], OMA_YRITYS[2]),
        ("Tilinumero", "FI00 1234 5600 0007 85", "BIC TESTFIHH"),
        ("Yhteystiedot", "valto@example.com", "ALV-rekisteröity"),
    ]
    for i, sarake in enumerate(alatunniste):
        for j, teksti in enumerate(sarake):
            p.text((90 + i * 370, 1580 + j * 30), teksti, font=hp, fill=harmaa if j == 0 else musta)
    return kuva


MYYNTILASKUT = [
    Myyntilasku(
        "demo-14-invoicer-lasku",
        ["Rakennus Testinen Oy", "Y-tunnus 9999999-6", "Työmaatie 12", "33200 TAMPERE"],
        "1008",
        "2026-10-22",
        "2026-11-05",
        [
            ("Myyntityö, lokakuu", D("20"), "h", D("45.00"), "25.5"),
            ("Matkakulut", D("1"), "kpl", D("30.00"), "25.5"),
        ],
        "Myyntityö ja matkakulut lokakuu",
    ),
    Myyntilasku(
        "demo-15-hyvityslasku",
        ["Rakennus Testinen Oy", "Y-tunnus 9999999-6", "Työmaatie 12", "33200 TAMPERE"],
        "1009",
        "2026-10-24",
        "2026-10-24",
        [("Hyvitys: matkakulut laskulta 1008", D("1"), "kpl", D("-30.00"), "25.5")],
        "Hyvitys matkakuluista",
        hyvittaa="1008",
    ),
    Myyntilasku(
        "demo-16-eu-myynti",
        ["Testkund AB", "VAT SE999999999901", "Provgatan 5", "111 22 STOCKHOLM, SVERIGE"],
        "1010",
        "2026-10-23",
        "2026-11-06",
        [("Konsultointi, myyntikoulutus", D("1"), "kpl", D("600.00"), "0")],
        "Myyntikoulutus",
        lisateksti=["ALV 0 %, käännetty verovelvollisuus (AVL 65 §). Reverse charge."],
    ),
]

KUITTIEN_LISTA = [
    Kuitti(
        "demo-01-rautakauppa",
        "Rautamaailma Testi",
        ["RAUTAMAAILMA TESTI", "Testitie 4, 00100 HELSINKI", "Y-tunnus 9999999-1"],
        "2026-09-12",
        "12.09.2026 10:14",
        [
            ("RUUVI 5X60 200KPL", D("14.90"), "25.5"),
            ("MAALARINTEIPPI", D("5.95"), "25.5"),
            ("PENSSELI 50MM", D("8.50"), "25.5"),
        ],
        kuvaus="Ruuvit, teippi ja pensseli",
    ),
    Kuitti(
        "demo-02-huoltoasema",
        "Huoltoasema Testiö",
        ["HUOLTOASEMA TESTIÖ", "Moottoritie 1, 01200 VANTAA", "Y-tunnus 9999999-2"],
        "2026-09-18",
        "18.09.2026 07:52",
        [
            ("95E10 35,21 L A 1,859", D("65.46"), "25.5"),
            ("KAHVI ISO", D("3.20"), "13.5"),
            ("SÄMPYLÄ KINKKU", D("4.90"), "13.5"),
        ],
        kululaji="Henkilöauton kulut",
        kuvaus="Polttoaine ja kahvi",
    ),
    Kuitti(
        "demo-03-ravintola",
        "Ravintola Testipöytä",
        ["RAVINTOLA TESTIPÖYTÄ", "Kauppakatu 8, 33100 TAMPERE", "Y-tunnus 9999999-3"],
        "2026-09-24",
        "24.09.2026 12:40",
        [
            ("LOUNAS PÄIVÄN KALA", D("14.50"), "13.5"),
            ("LOUNAS KASVIS", D("13.50"), "13.5"),
            ("OLUT 0,4", D("8.90"), "25.5"),
        ],
        tippi=D("4.00"),
        kululaji="Edustuskulut",
        kuvaus="Lounas asiakkaan kanssa",
    ),
    Kuitti(
        "demo-04-kahvila",
        "Kahvila Testikuppi",
        ["KAHVILA TESTIKUPPI", "Asemakatu 2, 40100 JYVÄSKYLÄ"],
        "2026-10-02",
        "02.10.26 15:03",
        [("CAFFE LATTE", D("4.60"), "13.5"), ("KORVAPUUSTI", D("3.90"), "13.5")],
        maksutapa="mobiilimaksu",
        kululaji="Muut kulut",
        kuvaus="Kahvi ja pulla",
    ),
    Kuitti(
        "demo-05-kirjakauppa",
        "Kirjakauppa Testisivu",
        ["KIRJAKAUPPA TESTISIVU", "Yliopistonkatu 5, 20100 TURKU"],
        "2026-10-06",
        "6.10.2026 17:21",
        [("MYYNNIN KÄSIKIRJA", D("34.90"), "13.5"), ("KAUPPALEHTI OPTIO", D("8.50"), "10")],
        maksutapa="käteinen",
        kululaji="Koulutus ja ammattikirjallisuus",
        kuvaus="Kirja ja aikakauslehti",
    ),
    Kuitti(
        "demo-06-vino",
        "Rautamaailma Testi",
        ["RAUTAMAAILMA TESTI", "Testitie 4, 00100 HELSINKI"],
        "2026-10-08",
        "08.10.2026 09:31",
        [("SILIKONI VALK", D("9.90"), "25.5"), ("PURSOTINPISTOOLI", D("12.50"), "25.5")],
        efekti="vino",
        kuvaus="Silikoni ja pursotin",
    ),
    Kuitti(
        "demo-07-hamara",
        "Huoltoasema Testiö",
        ["HUOLTOASEMA TESTIÖ", "Moottoritie 1, 01200 VANTAA"],
        "2026-10-11",
        "11.10.2026 18:05",
        [("DIESEL 41,02 L A 1,749", D("71.74"), "25.5"), ("PESUNESTE 4L", D("8.95"), "25.5")],
        efekti="hamara",
        kululaji="Henkilöauton kulut",
        kuvaus="Diesel ja pesuneste",
    ),
    Kuitti(
        "demo-08-pitka",
        "Ruokakauppa Testikori",
        ["RUOKAKAUPPA TESTIKORI", "Keskuskatu 10, 90100 OULU"],
        "2026-10-13",
        "13.10.2026 16:47",
        [
            ("MAITO 1L", D("1.29"), "13.5"),
            ("LEIPÄ RUIS", D("2.49"), "13.5"),
            ("JUUSTO 500G", D("6.95"), "13.5"),
            ("KAHVI 500G", D("6.49"), "13.5"),
            ("BANAANI", D("1.62"), "13.5"),
            ("OMENA", D("2.18"), "13.5"),
            ("KANAN FILEE", D("8.99"), "13.5"),
            ("RIISI 1KG", D("2.39"), "13.5"),
            ("KEKSI", D("1.99"), "13.5"),
            ("JOGURTTI", D("1.15"), "13.5"),
            ("TALOUSPAPERI 4RL", D("4.49"), "25.5"),
            ("ASTIANPESUAINE", D("3.29"), "25.5"),
            ("ROSKAPUSSI 30KPL", D("2.79"), "25.5"),
            ("PARISTO AA 4KPL", D("5.95"), "25.5"),
            ("KYNÄ 3KPL", D("2.50"), "25.5"),
            ("VIHKO A4", D("1.99"), "25.5"),
            ("TEIPPI", D("2.29"), "25.5"),
            ("KASSI", D("0.30"), "25.5"),
        ],
        kululaji="Muut kulut",
        kuvaus="Ruoka ja toimistotarvikkeet",
    ),
    Kuitti(
        "demo-09-alennus",
        "Rautamaailma Testi",
        ["RAUTAMAAILMA TESTI", "Testitie 4, 00100 HELSINKI"],
        "2026-10-15",
        "15.10.2026 11:02",
        [
            ("PORA-AKKU 18V", D("89.00"), "25.5"),
            ("ALENNUS -20%", D("-17.80"), "25.5"),
            ("TERÄSARJA", D("19.90"), "25.5"),
        ],
        kululaji="Työkalut ja pienhankinnat",
        kuvaus="Akku ja teräsarja",
    ),
    Kuitti(
        "demo-10-heic",
        "Kahvila Testikuppi",
        ["KAHVILA TESTIKUPPI", "Asemakatu 2, 40100 JYVÄSKYLÄ"],
        "2026-10-17",
        "17.10.2026 08:12",
        [("ESPRESSO", D("3.20"), "13.5"), ("CROISSANT", D("3.80"), "13.5")],
        efekti="heic",
        kululaji="Muut kulut",
        kuvaus="Aamukahvi",
    ),
]

KORTTITOSITE = {
    "nimi": "demo-11-korttitosite",
    "rivit": [
        "MAKSUPÄÄTE",
        "TESTIKAUPPA OY",
        "ESPOO",
        "",
        "19.10.2026  13:44",
        "VISA ************4321",
        "OSTO",
        "",
        "SUMMA EUR        24,90",
        "",
        "HYVÄKSYTTY",
        "ARKISTOINTITUNNUS 556677",
        "",
        "ASIAKKAAN KUITTI",
    ],
    "oikeat": {
        "tyyppi": "osto",
        "pvm": "2026-10-19",
        "vastapuoli": "Testikauppa",
        "loppusumma": "24.90",
        "maksutapa": "kortti",
        "pitaa_merkita_epavarmaksi": ["tosite"],
    },
}


def tallenna(nimi: str, kuva: Image.Image, oikeat: dict, muoto: str = "jpg") -> None:
    polku = KUITIT / f"{nimi}.{muoto}"
    if muoto == "heic":
        from_pillow(kuva).save(polku)
    elif muoto == "pdf":
        kuva.save(polku, "PDF", resolution=150)
    else:
        kuva.save(polku, quality=90)
    (KUITIT / f"{nimi}.json").write_text(
        json.dumps(oikeat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"  {polku.name}  {oikeat['loppusumma']} €")


def main() -> None:
    KUITIT.mkdir(parents=True, exist_ok=True)
    # Vaihe 3: Invoicer-tyyliset myyntilaskut. "--vain-laskut" ei koske aiempiin kuitteihin.
    for lasku in MYYNTILASKUT:
        tallenna(lasku.nimi, piirra_invoicer(lasku), lasku.oikeat(), "pdf")
    if "--vain-laskut" in sys.argv:
        return
    satunnainen = random.Random(2026)
    for k in KUITTIEN_LISTA:
        kuva = valokuvaksi(piirra_kuitti(k), k.efekti, satunnainen)
        tallenna(k.nimi, kuva, k.oikeat(), "heic" if k.efekti == "heic" else "jpg")

    # Verkkokaupan ostolasku PDF:nä (maksetaan laskulla myöhemmin).
    lasku = Kuitti(
        "demo-12-verkkokauppa-lasku",
        "Testitekniikka Oy",
        [],
        "2026-10-20",
        "20.10.2026",
        [
            ("Langaton hiiri", D("39.90"), "25.5"),
            ("USB-C-kaapeli 2 m", D("14.90"), "25.5"),
            ("Toimitusmaksu", D("6.90"), "25.5"),
        ],
        maksutapa="lasku",
        laskunumero=None,
        kuvaus="Hiiri ja kaapeli",
        kululaji="Puhelin ja ohjelmistot",
    )
    kuva = piirra_lasku(
        lasku,
        ["Testitekniikka Oy", "Verkkotie 3, 00500 HELSINKI", "Y-tunnus 9999999-4"],
        ["Valto Testi", "Kotikatu 1", "02100 ESPOO"],
        "03.11.2026",
    )
    oikeat = lasku.oikeat()
    tallenna(lasku.nimi, kuva, oikeat, "pdf")

    # Valton oma myyntilasku (vaihe 3): luennan pitää tunnistaa myynniksi.
    myynti = Kuitti(
        "demo-13-myyntilasku",
        "Asiakas Testi Oy",
        [],
        "2026-10-21",
        "21.10.2026",
        [("Myyntityö lokakuu 2026", D("1255.00"), "25.5")],
        maksutapa="lasku",
        tyyppi="myynti",
        laskunumero="1007",
        kuvaus="Myyntityö lokakuu",
        kululaji="Myyntitulot",
    )
    kuva = piirra_lasku(
        myynti,
        ["Toiminimi Valto Testi", "Kotikatu 1, 02100 ESPOO", "Y-tunnus 9999999-5"],
        ["Asiakas Testi Oy", "Asiakastie 9", "00200 HELSINKI"],
        "04.11.2026",
    )
    oikeat = myynti.oikeat() | {
        "erapaiva": "2026-11-04",
        "hyvitettava_laskunumero": None,
        "kululaji_ehdotus": None,
    }
    tallenna(myynti.nimi, kuva, oikeat, "pdf")

    # Pelkkä maksupäätteen korttitosite: ei tuotteita eikä ALV-erittelyä.
    f = fontti("Menlo.ttc", 24)
    kuva = Image.new("RGB", (480, 40 + 36 * len(KORTTITOSITE["rivit"])), (251, 250, 245))
    p = ImageDraw.Draw(kuva)
    for i, teksti in enumerate(KORTTITOSITE["rivit"]):
        p.text(
            ((480 - p.textlength(teksti, font=f)) / 2, 24 + i * 36),
            teksti,
            font=f,
            fill=(30, 30, 30),
        )
    tallenna(KORTTITOSITE["nimi"], valokuvaksi(kuva, "", satunnainen), KORTTITOSITE["oikeat"])
    print(f"Valmis: {len(KUITTIEN_LISTA) + len(MYYNTILASKUT) + 3} demokuittia kansiossa {KUITIT}")


if __name__ == "__main__":
    sys.exit(main())
