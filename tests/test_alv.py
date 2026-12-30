from dataclasses import replace
from decimal import Decimal

import pytest

from app.alv import (
    laske_alv,
    laske_rivi,
    laske_summat,
    tarkista_summat,
    vahennettava_alv,
    vahennettava_kulu,
)

D = Decimal
KANNAT_2026 = [D("25.5"), D("13.5"), D("10"), D("0")]


@pytest.mark.parametrize(
    ("verollinen", "kanta", "alv"),
    [
        ("45.90", "25.5", "9.33"),  # DESIGN.md:n esimerkki: 36,57 + 9,33
        ("100.00", "25.5", "20.32"),
        ("125.50", "25.5", "25.50"),
        ("113.50", "13.5", "13.50"),
        ("12.40", "13.5", "1.47"),
        ("11.00", "10", "1.00"),
        ("50.00", "0", "0.00"),
        ("0.01", "25.5", "0.00"),
        ("-45.90", "25.5", "-9.33"),  # hyvitys
    ],
)
def test_laske_alv(verollinen, kanta, alv):
    assert laske_alv(D(verollinen), D(kanta)) == D(alv)


def test_rivi_veroton_plus_alv_on_verollinen():
    rivi = laske_rivi("Ruuvit", D("45.90"), D("25.5"))
    assert rivi.veroton == D("36.57")
    assert rivi.alv_euro == D("9.33")
    assert rivi.veroton + rivi.alv_euro == rivi.verollinen
    assert all(isinstance(x, Decimal) for x in (rivi.veroton, rivi.alv_euro, rivi.verollinen))


def test_useita_kantoja_summat():
    rivit = [
        laske_rivi("Polttoaine", D("60.00"), D("25.5")),
        laske_rivi("Kahvi ja sämpylä", D("6.80"), D("13.5")),
    ]
    summat = laske_summat(rivit)
    assert summat.verollinen == D("66.80")
    assert summat.alv == D("12.19") + D("0.81")
    assert summat.veroton + summat.alv == summat.verollinen


def test_tarkistus_ok():
    rivit = [laske_rivi("a", D("45.90"), D("25.5")), laske_rivi("b", D("6.80"), D("13.5"))]
    assert tarkista_summat(rivit, loppusumma=D("52.70"), sallitut_kannat=KANNAT_2026) == []


def test_tarkistus_loppusumma_ei_tasmaa():
    rivit = [laske_rivi("a", D("45.90"), D("25.5"))]
    varoitukset = tarkista_summat(rivit, loppusumma=D("49.90"))
    assert len(varoitukset) == 1
    assert "ero" in varoitukset[0]


def test_tarkistus_veroton_plus_alv_ristiriita():
    rivi = replace(laske_rivi("a", D("45.90"), D("25.5")), veroton=D("36.00"))
    assert any("veroton" in v for v in tarkista_summat([rivi]))


def test_tarkistus_alv_ei_vastaa_kantaa():
    # Esim. AI luki ALV:n väärin: 25,5 % kanta mutta ALV-summa 13,5 %:n mukainen.
    rivi = replace(laske_rivi("a", D("45.90"), D("25.5")), alv_euro=D("5.46"), veroton=D("40.44"))
    varoitukset = tarkista_summat([rivi])
    assert any("ei vastaa kantaa" in v for v in varoitukset)


def test_tarkistus_sentin_pyoristysero_sallitaan():
    rivi = replace(laske_rivi("a", D("45.90"), D("25.5")), alv_euro=D("9.32"), veroton=D("36.58"))
    assert tarkista_summat([rivi]) == []


def test_tarkistus_vanha_14_prosentin_kanta():
    rivi = laske_rivi("Ruoka", D("11.40"), D("14"))
    varoitukset = tarkista_summat([rivi], sallitut_kannat=KANNAT_2026)
    assert any("ei ole voimassa" in v for v in varoitukset)


def test_vahennettava_alv_ja_kulu_taysi():
    rivi = laske_rivi("Ruuvit", D("45.90"), D("25.5"))
    assert vahennettava_alv(rivi, alv_vahennys=True) == D("9.33")
    assert vahennettava_kulu(rivi, alv_vahennys=True) == D("36.57")


def test_edustus_alv_ei_vahennettava_vaan_osa_kulua():
    rivi = laske_rivi("Lounas asiakkaan kanssa", D("56.75"), D("13.5"))
    assert vahennettava_alv(rivi, alv_vahennys=False) == D("0.00")
    assert vahennettava_kulu(rivi, alv_vahennys=False) == D("56.75")


def test_liiketoiminnan_osuus():
    rivi = laske_rivi("Puhelinliittymä", D("25.10"), D("25.5"), liiketoiminta_osuus=50)
    assert rivi.alv_euro == D("5.10")
    assert vahennettava_alv(rivi, alv_vahennys=True) == D("2.55")
    assert vahennettava_kulu(rivi, alv_vahennys=True) == D("10.00")


def test_osuus_nolla():
    rivi = laske_rivi("Yksityinen", D("10.00"), D("25.5"), liiketoiminta_osuus=0)
    assert vahennettava_alv(rivi, alv_vahennys=True) == D("0.00")
    assert vahennettava_kulu(rivi, alv_vahennys=True) == D("0.00")
