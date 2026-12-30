from decimal import Decimal

import pytest

from app.rahat import (
    VALI,
    SummaVirhe,
    lue_prosentti,
    lue_summa,
    muotoile,
    muotoile_prosentti,
    pyorista,
)


@pytest.mark.parametrize(
    ("teksti", "odotettu"),
    [
        ("45,90", "45.90"),
        ("45,9", "45.90"),
        ("45.90", "45.90"),
        ("1 234,50", "1234.50"),
        ("1 234,50 €", "1234.50"),
        ("−5,00", "-5.00"),
        ("-5", "-5.00"),
        ("0", "0.00"),
    ],
)
def test_lue_summa(teksti, odotettu):
    tulos = lue_summa(teksti)
    assert isinstance(tulos, Decimal)
    assert tulos == Decimal(odotettu)


@pytest.mark.parametrize("teksti", ["", "  ", "abc", "1,234,5", "45,999", "NaN", "Infinity"])
def test_lue_summa_virheet(teksti):
    with pytest.raises(SummaVirhe):
        lue_summa(teksti)


def test_muotoile():
    assert muotoile(Decimal("1234.5")) == "1 234,50 €"
    assert muotoile(Decimal("-45.9")) == "−45,90 €"
    assert muotoile(Decimal("2480"), etumerkki=True) == "+2 480,00 €"
    assert muotoile(Decimal("0"), etumerkki=True) == "0,00 €"


def test_prosentit():
    assert lue_prosentti("25,5") == Decimal("25.5")
    assert lue_prosentti("13.50 %") == Decimal("13.5")
    assert lue_prosentti("10") == Decimal("10")
    assert muotoile_prosentti(Decimal("25.5")) == "25,5 %"
    assert muotoile_prosentti(Decimal("0")) == "0 %"
    with pytest.raises(SummaVirhe):
        lue_prosentti("x")


# --- Reunatapaukset ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("teksti", "odotettu"),
    [
        ("1 234,50", "1234.50"),  # sitova välilyönti
        ("1 234,50", "1234.50"),  # kapea sitova välilyönti
        ("1 000 000,01", "1000000.01"),
        ("  12,3 € ", "12.30"),
        ("+5,00", "5.00"),
        ("−0,01", "-0.01"),  # Unicode-miinus
        ("0,00", "0.00"),
        (".5", "0.50"),
        ("45,900", "45.90"),  # ylimääräinen nolla sallitaan
    ],
)
def test_lue_summa_muodot(teksti, odotettu):
    assert lue_summa(teksti) == Decimal(odotettu)


@pytest.mark.parametrize(
    "teksti", ["1.234,50", "1,234.50", "--5", "5-", "€", "1,2,3", "0,005", "1e"]
)
def test_lue_summa_hylkaa(teksti):
    with pytest.raises(SummaVirhe):
        lue_summa(teksti)


def test_lue_summa_miinus_nolla_ei_nayta_miinusta():
    assert muotoile(lue_summa("-0")) == f"0,00{VALI}€"


@pytest.mark.parametrize("teksti", ["1e30", "1e999999", "99999999999999999999999999999"])
def test_lue_summa_liian_suuri_on_summavirhe(teksti):
    with pytest.raises(SummaVirhe):
        lue_summa(teksti)


@pytest.mark.parametrize(
    ("summa", "odotettu"),
    [
        ("0", "0,00"),
        ("0.005", "0,01"),
        ("-0.005", "−0,01"),
        ("-0.004", "0,00"),  # ei "−0,00"
        ("1234567.89", "1 234 567,89"),
        ("999.995", "1 000,00"),
        ("-1000", "−1 000,00"),
    ],
)
def test_muotoile_reunat(summa, odotettu):
    odotettu = odotettu.replace(" ", VALI) + f"{VALI}€"
    assert muotoile(Decimal(summa)) == odotettu


def test_muotoile_etumerkki_negatiivinen():
    assert muotoile(Decimal("-3"), etumerkki=True) == f"−3,00{VALI}€"


def test_pyorista_palauttaa_aina_kaksi_desimaalia():
    assert str(pyorista(Decimal("5"))) == "5.00"
    assert str(pyorista(Decimal("5.1"))) == "5.10"


@pytest.mark.parametrize(
    ("teksti", "odotettu", "merkkijono"),
    [
        ("25.0", "25", "25"),
        ("25,50", "25.5", "25.5"),
        (" 10 % ", "10", "10"),
        ("0,0", "0", "0"),
        ("13,5%", "13.5", "13.5"),
    ],
)
def test_lue_prosentti_muodot(teksti, odotettu, merkkijono):
    tulos = lue_prosentti(teksti)
    assert tulos == Decimal(odotettu)
    assert str(tulos) == merkkijono  # tallennettava merkkijono ei saa olla '2.5E+1'


@pytest.mark.parametrize("teksti", ["", "  ", "%", "abc", "NaN", "Infinity"])
def test_lue_prosentti_hylkaa(teksti):
    with pytest.raises(SummaVirhe):
        lue_prosentti(teksti)


@pytest.mark.parametrize("teksti", ["-100", "1e500", "-5"])
def test_lue_prosentti_hylkaa_mahdottomat(teksti):
    with pytest.raises(SummaVirhe):
        lue_prosentti(teksti)
