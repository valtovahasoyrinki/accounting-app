"""ALV-laskennan reunatapaukset: pyöristys, hyvitykset, tarkistusten rajat, kantojen asetukset."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from app import tietokanta, tositteet
from app.alv import (
    Rivi,
    laske_alv,
    laske_rivi,
    laske_summat,
    tarkista_summat,
    vahennettava_alv,
    vahennettava_kulu,
)
from app.rahat import NOLLA, pyorista
from app.tositteet import TositeVirhe
from tests.apu import osto

D = Decimal
KANNAT = [D("25.5"), D("13.5"), D("10"), D("0")]


# --- Pyöristys --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("syote", "odotettu"),
    [
        ("0.005", "0.01"),
        ("0.015", "0.02"),
        ("0.025", "0.03"),  # pankkiirin pyöristys antaisi 0.02
        ("2.675", "2.68"),  # float-ansa: 2.675 on floatina 2.67499...
        ("0.004", "0.00"),
        ("-0.005", "-0.01"),
        ("-0.015", "-0.02"),
        ("-0.004", "0.00"),
    ],
)
def test_pyorista_puolikas_ylos(syote, odotettu):
    assert pyorista(D(syote)) == D(odotettu)


@pytest.mark.parametrize(
    ("verollinen", "alv"), [("0.01", "0.01"), ("0.03", "0.02"), ("0.05", "0.03")]
)
def test_laske_alv_puolikas_sentti_pyoristyy_ylos(verollinen, alv):
    # Kanta 100 % → ALV on tasan puolet, joten tulos on aina tasan puolen sentin kohdalla.
    assert laske_alv(D(verollinen), D("100")) == D(alv)
    assert laske_alv(D("-" + verollinen), D("100")) == -D(alv)


def test_laske_alv_hyvitys_on_tarkka_peilikuva():
    for sentit in range(1, 3000):
        v = D(sentit) / 100
        for kanta in KANNAT:
            assert laske_alv(-v, kanta) == -laske_alv(v, kanta)


def test_laske_alv_invariantit_kaikilla_kannoilla():
    """Jokaiselle summalle 0,01-200,00 €: veroton + ALV = verollinen, ALV 0..verollinen ja
    ALV on enintään puoli senttiä tarkasta arvosta."""
    puoli_senttia = D("0.005")
    for sentit in range(1, 20001):
        v = D(sentit) / 100
        for kanta in KANNAT:
            rivi = laske_rivi("x", v, kanta)
            assert rivi.veroton + rivi.alv_euro == rivi.verollinen
            assert NOLLA <= rivi.alv_euro <= v
            tarkka = v * kanta / (100 + kanta)
            assert abs(rivi.alv_euro - tarkka) <= puoli_senttia


def test_nollakanta_ei_sisalla_alvia():
    rivi = laske_rivi("Kirja", D("33.33"), D("0"))
    assert rivi.alv_euro == D("0.00")
    assert rivi.veroton == D("33.33")


def test_nollasumma():
    rivi = laske_rivi("Alennus", D("0.00"), D("25.5"))
    assert (rivi.veroton, rivi.alv_euro, rivi.verollinen) == (NOLLA, NOLLA, NOLLA)


def test_veroton_verolliseksi_ja_takaisin():
    """Verottomasta hinnasta laskettu verollinen hinta antaa kuitilla takaisin saman verottoman
    (enintään sentin pyöristyserolla), kaikilla kannoilla."""
    for sentit in range(1, 5000, 7):
        veroton = D(sentit) / 100
        for kanta in KANNAT:
            verollinen = pyorista(veroton * (100 + kanta) / 100)
            rivi = laske_rivi("x", verollinen, kanta)
            assert abs(rivi.veroton - veroton) <= D("0.01")


def test_rivi_pyoristaa_verollisen_senttiin():
    rivi = laske_rivi("x", D("45.904"), D("25.5"))
    assert rivi.verollinen == D("45.90")
    assert rivi.veroton + rivi.alv_euro == rivi.verollinen


# --- Useita kantoja, hyvitykset ---------------------------------------------------------


def test_kolme_kantaa_yhdessa_kuitissa():
    rivit = [
        laske_rivi("Polttoaine", D("60.00"), D("25.5")),
        laske_rivi("Ruoka", D("6.80"), D("13.5")),
        laske_rivi("Lehti", D("4.40"), D("10")),
        laske_rivi("Pantti", D("0.20"), D("0")),
    ]
    s = laske_summat(rivit)
    assert s.verollinen == D("71.40")
    assert s.alv == sum((r.alv_euro for r in rivit), NOLLA)
    assert s.veroton + s.alv == s.verollinen
    assert tarkista_summat(rivit, loppusumma=D("71.40"), sallitut_kannat=KANNAT) == []


def test_hyvitysrivi_vahentaa_summaa():
    rivit = [
        laske_rivi("Tuote", D("50.00"), D("25.5")),
        laske_rivi("Palautus", D("-10.00"), D("25.5")),
    ]
    s = laske_summat(rivit)
    assert s.verollinen == D("40.00")
    assert s.alv == D("10.16") + D("-2.03")
    assert s.veroton + s.alv == s.verollinen
    assert tarkista_summat(rivit, loppusumma=D("40.00")) == []


def test_pelkka_hyvityskuitti_negatiivinen_loppusumma():
    rivit = [laske_rivi("Palautus", D("-45.90"), D("25.5"))]
    assert rivit[0].veroton == D("-36.57")
    assert rivit[0].alv_euro == D("-9.33")
    assert tarkista_summat(rivit, loppusumma=D("-45.90"), sallitut_kannat=KANNAT) == []
    assert tarkista_summat(rivit, loppusumma=D("45.90")) != []  # etumerkki väärin


def test_tyhja_rivilista():
    assert laske_summat([]).verollinen == NOLLA
    assert tarkista_summat([], loppusumma=D("0.00")) == []
    assert len(tarkista_summat([], loppusumma=D("1.00"))) == 1


def test_alv_pyoristetaan_rivikohtaisesti():
    # Valton päätös 23.10.2026: ALV pyöristetään riveittäin, ei kannoittain.
    # 5 × 1,00 € (25,5 %) → 5 × 0,20 € = 1,00 €, vaikka 5,00 €:n ALV kannoittain olisi 1,02 €.
    rivit = [laske_rivi("Tikku", D("1.00"), D("25.5")) for _ in range(5)]
    assert laske_summat(rivit).alv == D("1.00")
    assert laske_alv(D("5.00"), D("25.5")) == D("1.02")


# --- Tarkistusten rajat -----------------------------------------------------------------


def test_tarkistus_alv_ero_tasan_sentti_sallitaan_kaksi_ei():
    pohja = laske_rivi("a", D("45.90"), D("25.5"))  # ALV 9,33
    sentti = replace(pohja, alv_euro=D("9.34"), veroton=D("36.56"))
    kaksi = replace(pohja, alv_euro=D("9.35"), veroton=D("36.55"))
    assert tarkista_summat([sentti]) == []
    assert any("ei vastaa kantaa" in v for v in tarkista_summat([kaksi]))


def test_tarkistus_nollakannan_rivilla_on_alvia():
    rivi = replace(laske_rivi("a", D("10.00"), D("0")), alv_euro=D("2.00"), veroton=D("8.00"))
    assert any("ei vastaa kantaa" in v for v in tarkista_summat([rivi]))


def test_tarkistus_sallitut_kannat_tyhja_lista_hylkaa_kaiken():
    assert tarkista_summat([laske_rivi("a", D("1.00"), D("0"))], sallitut_kannat=[]) != []


def test_tarkistus_ilman_kantalistaa_ei_tarkista_kantaa():
    assert tarkista_summat([laske_rivi("a", D("11.40"), D("14"))]) == []


@pytest.mark.parametrize("osuus", [-1, 101, 1000])
def test_tarkistus_osuus_rajojen_ulkopuolella(osuus):
    rivi = laske_rivi("a", D("10.00"), D("25.5"), liiketoiminta_osuus=osuus)
    assert any("0–100" in v for v in tarkista_summat([rivi]))


@pytest.mark.parametrize("osuus", [0, 1, 50, 100])
def test_tarkistus_osuus_rajoilla_ok(osuus):
    rivi = laske_rivi("a", D("10.00"), D("25.5"), liiketoiminta_osuus=osuus)
    assert tarkista_summat([rivi]) == []


def test_tarkistus_loppusumma_sentin_heitto_havaitaan():
    rivit = [laske_rivi("a", D("45.90"), D("25.5"))]
    varoitukset = tarkista_summat(rivit, loppusumma=D("45.91"))
    assert len(varoitukset) == 1
    assert "0,01" in varoitukset[0]


def test_tarkistus_nimeaa_virheellisen_rivin_numeron():
    ok = laske_rivi("a", D("10.00"), D("25.5"))
    huono = replace(laske_rivi("b", D("10.00"), D("25.5")), veroton=D("1.00"))
    varoitukset = tarkista_summat([ok, huono])
    assert varoitukset and all(v.startswith("Rivi 2") for v in varoitukset)


# --- Vähennettävä ALV ja kulu -----------------------------------------------------------


def test_vahennettava_alv_osuus_pyoristyy_puoli_ylos():
    rivi = Rivi("x", D("1.00"), D("25.5"), D("0.05"), D("0.95"), liiketoiminta_osuus=50)
    assert vahennettava_alv(rivi, True) == D("0.03")  # 0,025 → 0,03


def test_vahennettava_hyvitys_on_negatiivinen_ja_symmetrinen():
    plus = laske_rivi("a", D("25.10"), D("25.5"), liiketoiminta_osuus=33)
    miinus = laske_rivi("a", D("-25.10"), D("25.5"), liiketoiminta_osuus=33)
    assert vahennettava_alv(miinus, True) == -vahennettava_alv(plus, True)
    assert vahennettava_kulu(miinus, True) == -vahennettava_kulu(plus, True)


@pytest.mark.parametrize("osuus", [0, 1, 33, 50, 67, 99, 100])
@pytest.mark.parametrize("vahennys", [True, False])
def test_kulu_ja_vahennettava_alv_eivat_ylita_verollista(osuus, vahennys):
    for verollinen in ("0.01", "9.99", "25.10", "56.75", "1234.56"):
        rivi = laske_rivi("x", D(verollinen), D("25.5"), liiketoiminta_osuus=osuus)
        kulu = vahennettava_kulu(rivi, vahennys)
        alv = vahennettava_alv(rivi, vahennys)
        assert 0 <= alv <= rivi.alv_euro
        assert 0 <= kulu <= rivi.verollinen
        if not vahennys:
            assert alv == NOLLA


def test_edustus_osuus_50_kulu_on_puolet_verollisesta():
    rivi = laske_rivi("Lounas", D("56.75"), D("13.5"), liiketoiminta_osuus=50)
    assert vahennettava_alv(rivi, False) == NOLLA
    assert vahennettava_kulu(rivi, False) == D("28.38")  # 28,375 → 28,38


# --- ALV-kannat tulevat asetuksista -----------------------------------------------------


def _aseta_kannat(yhteys, vuosi, kannat):
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES ('alv_kannat', ?, ?)",
        (vuosi, json.dumps(kannat)),
    )


def test_kannat_luetaan_asetuksista_vuoden_mukaan(yhteys):
    _aseta_kannat(yhteys, 2027, ["26", "14", "10", "0"])
    assert tietokanta.alv_kannat(yhteys, 2026) == KANNAT
    assert tietokanta.alv_kannat(yhteys, 2027) == [D("26"), D("14"), D("10"), D("0")]
    assert tietokanta.alv_kannat(yhteys, 2030) == [D("26"), D("14"), D("10"), D("0")]  # viimeisin


def test_tosite_tarkistetaan_tositteen_vuoden_kannoilla(yhteys):
    # Asetuksissa 2026 on uusi kanta 26 %, 2025 pysyy ennallaan (25,5 %).
    _aseta_kannat(yhteys, 2026, ["26", "10", "0"])
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2025, 12, 31), kanta="25.5"))
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 1, 2), kanta="26"))
    with pytest.raises(TositeVirhe):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 1, 2), kanta="25.5"))
    with pytest.raises(TositeVirhe):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2025, 12, 31), kanta="26"))


def test_kanta_voidaan_poistaa_asetuksista(yhteys):
    _aseta_kannat(yhteys, 2026, ["25.5", "0"])
    with pytest.raises(TositeVirhe):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(kanta="13.5"))


def test_puuttuva_asetus_nostaa_virheen(yhteys):
    with pytest.raises(KeyError):
        tietokanta.hae_asetus(yhteys, "ei_ole_olemassa", 2026)
