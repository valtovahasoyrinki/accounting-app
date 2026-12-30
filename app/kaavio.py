"""Etusivun kuukausikaavio: tulot ja menot samassa pylväässä, tulos käyränä.

Tulot nousevat nollaviivasta ylös ja menot laskevat alas, joten kuukauden pylväs on yksi ja
tuloksen piste osuu sen keskelle. Geometria lasketaan tässä, jotta pohja vain piirtää valmiit
luvut SVG:ksi. Summat ovat samat kuin etusivun tunnusluvuissa (ilman ALV:tä, maksupäivän
mukaan), joten pylväät summautuvat isoihin lukuihin.
"""

import math
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from app.rahat import NOLLA, VALI, muotoile

KUUKAUDET = [
    "tammi", "helmi", "maalis", "huhti", "touko", "kesä",
    "heinä", "elo", "syys", "loka", "marras", "joulu",
]  # fmt: skip
KUUKAUDET_PITKA = [
    "Tammikuu", "Helmikuu", "Maaliskuu", "Huhtikuu", "Toukokuu", "Kesäkuu",
    "Heinäkuu", "Elokuu", "Syyskuu", "Lokakuu", "Marraskuu", "Joulukuu",
]  # fmt: skip

# SVG:n koordinaatisto (viewBox); selain skaalaa sen sisältöalueen levyiseksi.
LEVEYS = 720
KORKEUS = 240
VASEN = 52  # y-akselin luvuille (HTML:nä, jotta teksti pysyy 13 px:nä joka leveydellä)
OIKEA = 8
YLA = 14  # tilaa tulospisteelle ylimmän viivan yläpuolella
ALA = 8
PYLVAS = 24
PYORISTYS = 5


@dataclass
class Pala:
    """Pylvään osa: tulot tai menot. Ulkopää pyöristetään, nollaviivan puoli on suora."""

    luokka: str  # "tulot" | "menot"
    polku: str  # SVG path d


@dataclass
class Kuukausi:
    nro: int  # 1–12
    nimi: str
    pitka_nimi: str
    tulot: Decimal
    menot: Decimal
    keskikohta: float
    alue_x: float  # hover- ja fokusalueen vasen reuna
    palat: list[Pala]
    tulos_y: float
    huippu_y: float  # pylvään tai pisteen ylin kohta: vihje sijoitetaan tämän yläpuolelle
    tuleva: bool  # kuluvan vuoden kuukausi, joka ei ole vielä alkanut
    kuluva: bool

    @property
    def tulos(self) -> Decimal:
        return self.tulot - self.menot

    @property
    def tyhja(self) -> bool:
        return self.tulot == 0 and self.menot == 0

    @property
    def kuvaus(self) -> str:
        """Ruudunlukijalle: koko kuukauden luvut yhdellä rivillä."""
        if self.tuleva:
            return f"{self.pitka_nimi}: ei vielä alkanut"
        kesken = " (kesken)" if self.kuluva else ""
        return (
            f"{self.pitka_nimi}{kesken}: tulot {muotoile(self.tulot)}, "
            f"menot {muotoile(self.menot)}, tulos {muotoile(self.tulos)}"
        )


@dataclass
class Viiva:
    y: float
    teksti: str
    nolla: bool


@dataclass
class Kaavio:
    vuosi: int
    kuukaudet: list[Kuukausi]
    viivat: list[Viiva]
    tulos_polku: str  # SVG path d: pehmeä käyrä alkaneiden kuukausien tuloksista
    leveys: int = LEVEYS
    korkeus: int = KORKEUS
    vasen: int = VASEN
    oikea_reuna: int = LEVEYS - OIKEA
    # HTML-tekstien sijoitus prosentteina SVG:n koosta
    vasen_pros: float = round(VASEN / LEVEYS * 100, 3)
    oikea_pros: float = round(OIKEA / LEVEYS * 100, 3)
    alueen_leveys: float = field(default=round((LEVEYS - VASEN - OIKEA) / 12, 2))

    @property
    def tyhja(self) -> bool:
        return all(k.tyhja for k in self.kuukaudet)

    @property
    def nolla_y(self) -> float:
        return next(v.y for v in self.viivat if v.nolla)

    def korkeus_pros(self, y: float) -> float:
        return round(y / KORKEUS * 100, 3)


def _askel(vali: Decimal) -> Decimal:
    """Pyöreä asteikon väli niin, että viivoja tulee 4–6: 1, 2, 2,5 tai 5 × 10^n."""
    raaka = vali / 5
    potenssi = Decimal(10) ** (len(str(int(raaka))) - 1) if raaka >= 1 else Decimal(1)
    for kerroin in (1, 2, Decimal("2.5"), 5, 10):
        if potenssi * kerroin >= raaka:
            return potenssi * kerroin
    return potenssi * 10  # pragma: no cover


def _akselin_luku(arvo: Decimal) -> str:
    """6000 → '6 000', −1000 → '−1 000'. Asteikolla ei senttejä eikä euromerkkiä."""
    teksti = format(abs(int(arvo)), ",").replace(",", VALI)
    return f"−{teksti}" if arvo < 0 else teksti


def _n(luku: float) -> str:
    """SVG-koordinaatti lyhyesti: 12.0 → '12', 12.345 → '12.35'."""
    return f"{luku:.2f}".rstrip("0").rstrip(".")


def _pala(x: float, alku_y: float, loppu_y: float, uloin: bool = True) -> str:
    """Pylvään osa alku_y:stä (nollan puoli, suora) loppu_y:hyn. Uloin pala pyöristetään,
    pinon alempi pala jää suoraksi, jotta päälle pinottu osa istuu siihen saumatta."""
    korkeus = abs(loppu_y - alku_y)
    r = min(PYORISTYS, korkeus, PYLVAS / 2) if uloin else 0
    s = -1 if loppu_y < alku_y else 1  # ylöspäin SVG:ssä = pienempi y
    oikea = x + PYLVAS
    return (
        f"M{_n(x)},{_n(alku_y)}V{_n(loppu_y - s * r)}"
        f"Q{_n(x)},{_n(loppu_y)} {_n(x + r)},{_n(loppu_y)}"
        f"H{_n(oikea - r)}"
        f"Q{_n(oikea)},{_n(loppu_y)} {_n(oikea)},{_n(loppu_y - s * r)}"
        f"V{_n(alku_y)}Z"
    )


def _kayra(pisteet: list[tuple[float, float]]) -> str:
    """Pehmeä käyrä pisteiden kautta (monotoninen kuutiollinen, Fritsch–Carlson): kulkee
    jokaisen pisteen kautta eikä ylitä niiden välillä suurempaa tai pienempää arvoa."""
    if not pisteet:
        return ""
    if len(pisteet) == 1:
        x, y = pisteet[0]
        return f"M{_n(x)},{_n(y)}"
    xs, ys = zip(*pisteet, strict=True)
    n = len(pisteet)
    dx = [xs[i + 1] - xs[i] for i in range(n - 1)]
    kulma = [(ys[i + 1] - ys[i]) / dx[i] for i in range(n - 1)]
    # Tangentit: keskiarvo viereisistä kulmakertoimista, huipussa ja pohjassa vaakasuora.
    t = [kulma[0]]
    for i in range(1, n - 1):
        t.append(0.0 if kulma[i - 1] * kulma[i] <= 0 else (kulma[i - 1] + kulma[i]) / 2)
    t.append(kulma[-1])
    for i in range(n - 1):
        if kulma[i] == 0:
            t[i] = t[i + 1] = 0.0
            continue
        a, b = t[i] / kulma[i], t[i + 1] / kulma[i]
        if a * a + b * b > 9:
            tau = 3 / math.sqrt(a * a + b * b)
            t[i], t[i + 1] = tau * a * kulma[i], tau * b * kulma[i]
    polku = [f"M{_n(xs[0])},{_n(ys[0])}"]
    for i in range(n - 1):
        h = dx[i] / 3
        polku.append(
            f"C{_n(xs[i] + h)},{_n(ys[i] + t[i] * h)} "
            f"{_n(xs[i + 1] - h)},{_n(ys[i + 1] - t[i + 1] * h)} "
            f"{_n(xs[i + 1])},{_n(ys[i + 1])}"
        )
    return "".join(polku)


def _uloin(palat: list[tuple], j: int) -> bool:
    """Onko pala j puolensa (ylös/alas) uloin, eli ei toista palaa sen päällä."""
    _, alku, loppu = palat[j]
    ylos = loppu > alku
    return not any((b > a) == ylos and a == loppu for _, a, b in palat[j + 1 :])


def kuukausikaavio(
    vuosi: int, tulot_kk: list[Decimal], menot_kk: list[Decimal], tanaan: date
) -> Kaavio:
    # Arvot pylväässä: tulot ylöspäin, menot alaspäin. Hyvitys (negatiivinen summa) kääntää
    # suunnan, ja silloin se pinotaan saman puolen toisen palan jatkoksi.
    pinot = []
    for tulot, menot in zip(tulot_kk, menot_kk, strict=True):
        yla_kerros = ala_kerros = NOLLA
        palat = []
        for luokka, arvo in (("tulot", tulot), ("menot", -menot)):
            if arvo == 0:
                continue
            alku = yla_kerros if arvo > 0 else ala_kerros
            palat.append((luokka, alku, alku + arvo))
            if arvo > 0:
                yla_kerros += arvo
            else:
                ala_kerros += arvo
        pinot.append((palat, yla_kerros, ala_kerros))

    tulokset = [t - m for t, m in zip(tulot_kk, menot_kk, strict=True)]
    suurin = max([NOLLA, *tulokset, *(p[1] for p in pinot)])
    pienin = min([NOLLA, *tulokset, *(p[2] for p in pinot)])
    if suurin == pienin:  # ei yhtään tositetta: tyhjä asteikko 0–1 000
        suurin = Decimal(1000)
    askel = _askel(suurin - pienin)
    # Asteikon päät askeleen monikertoihin (Decimalin // katkaisee nollaa kohti, siksi näin).
    yla = (suurin / askel).to_integral_value(ROUND_CEILING) * askel
    ala = (pienin / askel).to_integral_value(ROUND_FLOOR) * askel
    piirtoala = KORKEUS - YLA - ALA

    def y(arvo: Decimal) -> float:
        return round(YLA + float((yla - arvo) / (yla - ala)) * piirtoala, 2)

    viivat = []
    arvo = ala
    while arvo <= yla:
        viivat.append(Viiva(y(arvo), _akselin_luku(arvo), arvo == 0))
        arvo += askel

    leveys = (LEVEYS - VASEN - OIKEA) / 12
    kuukaudet = []
    pisteet = []
    for i, (palat, _, _) in enumerate(pinot):
        keskikohta = round(VASEN + leveys * (i + 0.5), 2)
        tuleva = vuosi > tanaan.year or (vuosi == tanaan.year and i + 1 > tanaan.month)
        x = keskikohta - PYLVAS / 2
        tulos_y = y(tulokset[i])
        kk = Kuukausi(
            nro=i + 1,
            nimi=KUUKAUDET[i],
            pitka_nimi=KUUKAUDET_PITKA[i],
            tulot=tulot_kk[i],
            menot=menot_kk[i],
            keskikohta=keskikohta,
            alue_x=round(VASEN + leveys * i, 2),
            palat=[
                Pala(luokka, _pala(x, y(alku), y(loppu), uloin=_uloin(palat, j)))
                for j, (luokka, alku, loppu) in enumerate(palat)
            ],
            tulos_y=tulos_y,
            huippu_y=min([tulos_y, y(NOLLA), *(y(loppu) for _, _, loppu in palat)]),
            tuleva=tuleva,
            kuluva=vuosi == tanaan.year and i + 1 == tanaan.month,
        )
        kuukaudet.append(kk)
        if not tuleva:
            pisteet.append((keskikohta, tulos_y))
    return Kaavio(vuosi, kuukaudet, viivat, _kayra(pisteet))
