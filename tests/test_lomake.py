"""Lomakkeen jäsennys (main._lue_lomake): rivit, osuus %, loppusumma, päivämäärät."""

from decimal import Decimal

import pytest
from starlette.datastructures import FormData

from app.main import _lue_lomake

D = Decimal

PERUS = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "maksupvm": "2026-10-20",
    "vastapuoli": "Bauhaus",
    "kululaji": "Aine- ja tarvikeostot",
    "kuvaus": "",
    "laskunumero": "",
    "loppusumma": "",
}


def lomake(rivit=(("Ruuvit", "45,90", "25.5", "100"),), **kentat):
    """Rakentaa lomakedatan: rivit ovat (kuvaus, summa, alv, osuus)."""
    osat = list((PERUS | kentat).items())
    for kuvaus, summa, alv, osuus in rivit:
        osat += [
            ("rivi_kuvaus", kuvaus),
            ("rivi_summa", summa),
            ("rivi_alv", alv),
            ("rivi_osuus", osuus),
        ]
    return FormData(osat)


# --- Rivit ------------------------------------------------------------------------------


def test_yksi_ok_rivi(yhteys):
    tulos = _lue_lomake(lomake(), yhteys)
    assert tulos.virheet == {}
    assert tulos.tosite is not None
    rivi = tulos.tosite.rivit[0]
    assert (rivi.verollinen, rivi.alv_euro, rivi.veroton) == (D("45.90"), D("9.33"), D("36.57"))
    assert rivi.liiketoiminta_osuus == 100


def test_pelkat_tyhjat_rivit_antavat_yhden_nayttorivin_ja_rivivirheen(yhteys):
    tyhja = ("", "", "25.5", "100")
    tulos = _lue_lomake(lomake(rivit=[tyhja, tyhja, tyhja]), yhteys)
    assert len(tulos.rivit) == 1
    assert tulos.lasketut == []
    assert set(tulos.virheet) == {"rivit"}


def test_ei_yhtaan_rivikenttaa(yhteys):
    tulos = _lue_lomake(lomake(rivit=[]), yhteys)
    assert len(tulos.rivit) == 1
    assert "rivit" in tulos.virheet


def test_valilyonnilla_taytetty_rivi_on_tyhja(yhteys):
    rivit = [("  ", "  ", "25.5", "100"), ("Ruuvit", "45,90", "25.5", "100")]
    tulos = _lue_lomake(lomake(rivit=rivit), yhteys)
    assert tulos.virheet == {}
    assert len(tulos.tosite.rivit) == 1


def test_tyhjat_rivit_valissa_ja_lopussa_ohitetaan(yhteys):
    tyhja = ("", "", "25.5", "100")
    rivit = [("A", "10,00", "25.5", "100"), tyhja, ("B", "5,00", "13.5", "100"), tyhja]
    tulos = _lue_lomake(lomake(rivit=rivit), yhteys)
    assert tulos.virheet == {}
    assert [r.kuvaus for r in tulos.tosite.rivit] == ["A", "B"]
    assert len(tulos.rivit) == 2


def test_tyhja_ensimmainen_rivi_ei_kuulu_tositteeseen(yhteys):
    rivit = [("", "", "25.5", "100"), ("Ruuvit", "45,90", "25.5", "100")]
    tulos = _lue_lomake(lomake(rivit=rivit), yhteys)
    assert len(tulos.tosite.rivit) == 1
    assert tulos.virheet == {}


def test_kuvaus_ilman_summaa_on_virhe(yhteys):
    tulos = _lue_lomake(lomake(rivit=[("Ruuvit", "", "25.5", "100")]), yhteys)
    assert tulos.rivit[0].virhe == "Summa puuttuu."
    assert tulos.virheet["rivit"] == "Korjaa merkityt rivit."
    assert tulos.lasketut == []


def test_summa_ilman_kuvausta_kelpaa(yhteys):
    tulos = _lue_lomake(lomake(rivit=[("", "45,90", "25.5", "100")]), yhteys)
    assert tulos.virheet == {}


def test_virheellinen_rivi_ei_estä_muiden_laskentaa(yhteys):
    rivit = [("A", "10,00", "25.5", "100"), ("B", "abc", "25.5", "100")]
    tulos = _lue_lomake(lomake(rivit=rivit), yhteys)
    assert [r.virhe != "" for r in tulos.rivit] == [False, True]
    assert len(tulos.lasketut) == 1
    assert "rivit" in tulos.virheet


@pytest.mark.parametrize("summa", ["45,999", "abc", "1e30", "NaN", "1,2,3"])
def test_virheellinen_summa_merkitaan_riville(yhteys, summa):
    tulos = _lue_lomake(lomake(rivit=[("x", summa, "25.5", "100")]), yhteys)
    assert tulos.rivit[0].virhe
    assert tulos.rivit[0].laskettu is None


@pytest.mark.parametrize("alv", ["", "abc", "-100", "-5", "100", "1e500"])
def test_virheellinen_alv_prosentti_merkitaan_riville(yhteys, alv):
    tulos = _lue_lomake(lomake(rivit=[("x", "10,00", alv, "100")]), yhteys)
    assert tulos.rivit[0].virhe
    assert tulos.virheet["rivit"] == "Korjaa merkityt rivit."


def test_alv_kanta_jota_ei_ole_asetuksissa_hylataan(yhteys):
    tulos = _lue_lomake(lomake(rivit=[("x", "10,00", "24", "100")]), yhteys)
    assert "rivit" in tulos.virheet
    assert "ei ole voimassa" in tulos.virheet["rivit"]


def test_useita_kantoja_ja_hyvitys(yhteys):
    rivit = [
        ("Polttoaine", "60,00", "25.5", "100"),
        ("Kahvi", "6,80", "13.5", "100"),
        ("Palautus", "−10,00", "25.5", "100"),
    ]
    tulos = _lue_lomake(lomake(rivit=rivit, loppusumma="56,80"), yhteys)
    assert tulos.virheet == {}
    assert [r.verollinen for r in tulos.lasketut] == [D("60.00"), D("6.80"), D("-10.00")]


def test_tuhaterotin_ja_euromerkki_rivisummassa(yhteys):
    tulos = _lue_lomake(lomake(rivit=[("Kone", "1 234,50 €", "25.5", "100")]), yhteys)
    assert tulos.lasketut[0].verollinen == D("1234.50")


# --- Liiketoiminnan osuus ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("osuus", "odotettu"),
    [("100", 100), ("0", 0), ("50", 50), (" 50 ", 50), ("50 %", 50), ("50%", 50), ("", 100)],
)
def test_osuus_kelvolliset(yhteys, osuus, odotettu):
    tulos = _lue_lomake(lomake(rivit=[("Puhelin", "25,10", "25.5", osuus)]), yhteys)
    assert tulos.virheet == {}
    assert tulos.tosite.rivit[0].liiketoiminta_osuus == odotettu


@pytest.mark.parametrize("osuus", ["abc", "101", "-1", "50,5", "50.5", "1e2", "999", "%"])
def test_osuus_virheelliset(yhteys, osuus):
    tulos = _lue_lomake(lomake(rivit=[("Puhelin", "25,10", "25.5", osuus)]), yhteys)
    assert tulos.rivit[0].virhe == "Liiketoiminnan osuus on 0–100."
    assert tulos.rivit[0].laskettu is None
    assert tulos.virheet["rivit"] == "Korjaa merkityt rivit."


def test_osuus_virhe_ei_estä_toisen_rivin_laskentaa(yhteys):
    rivit = [("A", "10,00", "25.5", "x"), ("B", "10,00", "25.5", "50")]
    tulos = _lue_lomake(lomake(rivit=rivit), yhteys)
    assert [r.laskettu is not None for r in tulos.rivit] == [False, True]


# --- Loppusumma -------------------------------------------------------------------------


def test_loppusumma_tasmaa(yhteys):
    assert _lue_lomake(lomake(loppusumma="45,90"), yhteys).virheet == {}
    assert _lue_lomake(lomake(loppusumma="45.90 €"), yhteys).virheet == {}


def test_loppusumma_tyhja_ohitetaan(yhteys):
    assert "loppusumma" not in _lue_lomake(lomake(loppusumma="  "), yhteys).virheet


@pytest.mark.parametrize(
    ("loppusumma", "ero"), [("45,91", "−0,01"), ("45,89", "0,01"), ("0", "45,90")]
)
def test_loppusumma_ero_nayteaan(yhteys, loppusumma, ero):
    tulos = _lue_lomake(lomake(loppusumma=loppusumma), yhteys)
    assert "ei vastaa kuitin loppusummaa" in tulos.virheet["loppusumma"]
    assert f"ero {ero}" in tulos.virheet["loppusumma"].replace(" ", " ")


def test_loppusumma_virheellinen_teksti(yhteys):
    tulos = _lue_lomake(lomake(loppusumma="abc"), yhteys)
    assert "ei ole summa" in tulos.virheet["loppusumma"]


def test_loppusumma_liian_monta_desimaalia(yhteys):
    tulos = _lue_lomake(lomake(loppusumma="45,901"), yhteys)
    assert "kaksi desimaalia" in tulos.virheet["loppusumma"]


def test_loppusumma_hyvitykselle_negatiivinen(yhteys):
    rivit = [("Palautus", "-45,90", "25.5", "100")]
    assert _lue_lomake(lomake(rivit=rivit, loppusumma="-45,90"), yhteys).virheet == {}
    assert "loppusumma" in _lue_lomake(lomake(rivit=rivit, loppusumma="45,90"), yhteys).virheet


def test_loppusumma_usealla_rivilla(yhteys):
    rivit = [("A", "60,00", "25.5", "100"), ("B", "6,80", "13.5", "100")]
    assert _lue_lomake(lomake(rivit=rivit, loppusumma="66,80"), yhteys).virheet == {}
    assert "loppusumma" in _lue_lomake(lomake(rivit=rivit, loppusumma="66,81"), yhteys).virheet


def test_loppusumma_ei_laske_virheellista_rivia_mukaan(yhteys):
    rivit = [("A", "10,00", "25.5", "100"), ("B", "abc", "25.5", "100")]
    tulos = _lue_lomake(lomake(rivit=rivit, loppusumma="10,00"), yhteys)
    assert "loppusumma" not in tulos.virheet  # rivi B:n virhe raportoidaan riviin
    assert "rivit" in tulos.virheet


# --- Päivämäärät ja muut kentät ---------------------------------------------------------


@pytest.mark.parametrize("pvm", ["", "abc", "2026-13-01", "2026-02-30", "20.10.2026"])
def test_virheellinen_paivamaara(yhteys, pvm):
    tulos = _lue_lomake(lomake(pvm=pvm), yhteys)
    assert tulos.virheet["pvm"] == "Valitse päivämäärä."
    assert tulos.tosite is None


def test_karkauspaiva(yhteys):
    assert _lue_lomake(lomake(pvm="2028-02-29", maksupvm=""), yhteys).tosite is not None
    assert _lue_lomake(lomake(pvm="2026-02-29"), yhteys).tosite is None


def test_virheellinen_maksupaiva(yhteys):
    tulos = _lue_lomake(lomake(maksupvm="eilen"), yhteys)
    assert tulos.virheet["maksupvm"] == "Tarkista maksupäivä."


def test_tyhja_maksupaiva_on_maksamaton(yhteys):
    tulos = _lue_lomake(lomake(maksupvm=""), yhteys)
    assert tulos.virheet == {}
    assert tulos.tosite.maksupvm is None


def test_pvm_vuosi_maaraa_sallitut_kannat(yhteys):
    # 14 % oli voimassa 2025, ei enää 2026. 13,5 % päinvastoin.
    rivi14 = [("Ruoka", "11,40", "14", "100")]
    assert _lue_lomake(lomake(rivit=rivi14, pvm="2025-12-31"), yhteys).virheet == {}
    assert "rivit" in _lue_lomake(lomake(rivit=rivi14, pvm="2026-01-01"), yhteys).virheet
    rivi135 = [("Ruoka", "11,35", "13.5", "100")]
    assert "rivit" in _lue_lomake(lomake(rivit=rivi135, pvm="2025-12-31"), yhteys).virheet


def test_laskunumero_vain_myynnille(yhteys):
    osto_ = _lue_lomake(lomake(laskunumero="1234"), yhteys)
    assert osto_.tosite.laskunumero == ""
    myynti_ = _lue_lomake(
        lomake(tyyppi="myynti", kululaji="Myyntitulot", laskunumero="1234"), yhteys
    )
    assert myynti_.tosite.laskunumero == "1234"


def test_kentat_trimmataan(yhteys):
    tulos = _lue_lomake(lomake(vastapuoli="  Bauhaus  "), yhteys)
    assert tulos.tosite.vastapuoli == "Bauhaus"


def test_puuttuvat_pakolliset_kentat_antavat_virheet_kentittain(yhteys):
    tulos = _lue_lomake(lomake(vastapuoli="", kululaji="", tyyppi=""), yhteys)
    assert {"vastapuoli", "kululaji", "tyyppi"} <= set(tulos.virheet)


def test_tyyppi_ja_kululaji_eivat_sovi_yhteen(yhteys):
    tulos = _lue_lomake(lomake(tyyppi="myynti"), yhteys)  # kululaji on menolaji
    assert "kululaji" in tulos.virheet


def test_vuosi_ilman_asetuksia_antaa_virheen_eika_kaadu(yhteys):
    tulos = _lue_lomake(lomake(pvm="2019-05-01", maksupvm=""), yhteys)
    assert "ALV-kantoja ei ole asetuksissa" in tulos.virheet["pvm"]
