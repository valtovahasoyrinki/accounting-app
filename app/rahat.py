"""Rahasummien luku ja muotoilu. Kaikki summat ovat Decimal-tyyppiä, ei koskaan float."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

SENTTI = Decimal("0.01")
NOLLA = Decimal("0.00")

# Suurin hyväksytty summa. Isompi on lähes varmasti kirjoitusvirhe.
SUURIN_SUMMA = Decimal("1000000000")

# Tuhaterotin ja euromerkin väli: sitova välilyönti, jotta summa ei katkea rivin vaihtuessa.
VALI = " "


class SummaVirhe(ValueError):
    """Syötetty teksti ei ole kelvollinen rahasumma."""


def pyorista(summa: Decimal) -> Decimal:
    """Pyöristää sentteihin. Puolikas sentti pyöristetään ylöspäin (kuten kassoilla)."""
    return summa.quantize(SENTTI, rounding=ROUND_HALF_UP)


def lue_summa(teksti: str) -> Decimal:
    """Lukee käyttäjän kirjoittaman summan: '1 234,50', '45,9 €', '12.30' tai '−5,00'."""
    puhdas = (
        teksti.strip()
        .replace("€", "")
        .replace(" ", "")
        .replace(" ", "")
        .replace(" ", "")
        .replace("−", "-")
        .replace(",", ".")
    )
    if not puhdas:
        raise SummaVirhe("Summa puuttuu.")
    try:
        arvo = Decimal(puhdas)
    except InvalidOperation as virhe:
        raise SummaVirhe(f"”{teksti.strip()}” ei ole summa. Kirjoita esim. 45,90.") from virhe
    if not arvo.is_finite():
        raise SummaVirhe(f"”{teksti.strip()}” ei ole summa. Kirjoita esim. 45,90.")
    if abs(arvo) >= SUURIN_SUMMA:
        raise SummaVirhe("Summa on liian suuri. Tarkista summa.")
    if arvo != pyorista(arvo):
        raise SummaVirhe("Summassa voi olla enintään kaksi desimaalia.")
    return pyorista(arvo) + NOLLA  # + 0 muuttaa '-0.00':n muotoon '0.00'


def lue_prosentti(teksti: str) -> Decimal:
    """Lukee ALV-prosentin: '25,5' tai '25.5' → Decimal('25.5')."""
    puhdas = teksti.strip().replace("%", "").replace(" ", "").replace(",", ".")
    try:
        arvo = Decimal(puhdas)
    except InvalidOperation as virhe:
        raise SummaVirhe(f"”{teksti.strip()}” ei ole prosentti.") from virhe
    if not arvo.is_finite() or not 0 <= arvo < 100:
        raise SummaVirhe(f"”{teksti.strip()}” ei ole kelvollinen ALV-prosentti.")
    return arvo.normalize() if arvo != arvo.to_integral() else arvo.quantize(Decimal(1))


def muotoile(summa: Decimal, etumerkki: bool = False) -> str:
    """Decimal('1234.5') → '1 234,50 €'. Etumerkillä: '+1 234,50 €' tai '−45,90 €'."""
    summa = pyorista(summa)
    teksti = format(abs(summa), ",.2f").replace(",", VALI).replace(".", ",")
    if summa < 0:
        merkki = "−"
    elif etumerkki and summa > 0:
        merkki = "+"
    else:
        merkki = ""
    return f"{merkki}{teksti}{VALI}€"


def muotoile_prosentti(prosentti: Decimal) -> str:
    """Decimal('25.5') → '25,5 %', Decimal('0') → '0 %'."""
    return f"{format(prosentti, 'f').replace('.', ',')}{VALI}%"
