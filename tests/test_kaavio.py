"""Etusivun kuukausikaavio: kuukausisummat ja kaavion geometria."""

import re
from datetime import date
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient

from app import kaavio, tositteet
from app.main import app
from app.rahat import VALI
from tests.apu import myynti, osto

NOLLAT = [D(0)] * 12


def test_kuukausisummat_maksupaivan_mukaan_ja_summautuvat_vuoteen(yhteys):
    # Lasku päivätty helmikuussa, maksettu maaliskuussa: tulo maaliskuulle.
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti("1255.00", pvm=date(2026, 2, 20), maksupvm=date(2026, 3, 5))
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 3, 10), summa="125.50"))
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 7, 1), summa="-25.10"))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti("500.00", maksupvm=None))  # maksamatta
    tositteet.tallenna_hyvaksyttyna(  # eri vuosi
        yhteys, myynti("100.00", pvm=date(2025, 12, 1), maksupvm=date(2025, 12, 31))
    )
    vuosi = tositteet.yhteenveto(yhteys, 2026)
    assert vuosi.tulot_kk[2] == D("1000.00")
    assert vuosi.tulot_kk[1] == 0
    assert vuosi.menot_kk[2] == D("100.00")
    assert vuosi.menot_kk[6] == D("-20.00")  # hyvitys pienentää menoja
    assert sum(vuosi.tulot_kk) == vuosi.tulot
    assert sum(vuosi.menot_kk) == vuosi.menot
    assert tositteet.yhteenveto(yhteys, 2025).tulot_kk[11] == D("79.68")


def test_tyhja_vuosi():
    k = kaavio.kuukausikaavio(2019, NOLLAT, NOLLAT, date(2026, 10, 27))
    assert k.tyhja
    assert [v.teksti for v in k.viivat][0] == "0"
    assert not any(kk.tuleva for kk in k.kuukaudet)


def test_tulevat_kuukaudet_ilman_tulospistetta():
    tulot = [D(1000)] * 12
    k = kaavio.kuukausikaavio(2026, tulot, NOLLAT, date(2026, 10, 27))
    assert [kk.tuleva for kk in k.kuukaudet].count(True) == 2
    assert k.kuukaudet[9].kuluva
    assert "(kesken)" in k.kuukaudet[9].kuvaus
    # Käyrä kulkee kymmenen alkaneen kuukauden kautta: alku + 9 kaarta.
    assert k.tulos_polku.count("C") == 9
    assert "ei vielä alkanut" in k.kuukaudet[10].kuvaus


def _y_arvot(polku: str) -> list[float]:
    """Pylväspolun y-koordinaatit: parien jälkimmäiset ja V-käskyjen arvot."""
    parit = [float(b) for _, b in re.findall(r"(-?[\d.]+),(-?[\d.]+)", polku)]
    return parit + [float(v) for v in re.findall(r"V(-?[\d.]+)", polku)]


def test_tulot_ylos_menot_alas_samassa_pylvaassa():
    tulot = [D("4987.30"), D(1000), *[D(0)] * 10]
    menot = [D(1500), D("-200"), *[D(0)] * 10]
    k = kaavio.kuukausikaavio(2025, tulot, menot, date(2026, 10, 27))
    tekstit = [v.teksti for v in k.viivat]
    assert tekstit[0] == f"−2{VALI}000"
    assert tekstit[-1] == f"6{VALI}000"
    nolla = k.nolla_y
    tammi, helmi = k.kuukaudet[0:2]
    tulot_pala, menot_pala = tammi.palat
    assert tulot_pala.luokka == "tulot" and menot_pala.luokka == "menot"
    assert max(_y_arvot(tulot_pala.polku)) == pytest.approx(nolla)  # ylöspäin nollasta
    assert min(_y_arvot(menot_pala.polku)) == pytest.approx(nolla)  # alaspäin nollasta
    # Tulospiste on pylvään keskellä ja tuloksen korkeudella.
    assert tammi.keskikohta == pytest.approx(
        float(tulot_pala.polku[1:].split(",")[0]) + kaavio.PYLVAS / 2
    )
    assert nolla > tammi.tulos_y > min(_y_arvot(tulot_pala.polku))
    # Ostohyvitys (negatiivinen meno) pinotaan tulojen päälle, ja vain uloin pala pyöristetään.
    alempi, ylempi = helmi.palat
    assert min(_y_arvot(alempi.polku)) == pytest.approx(max(_y_arvot(ylempi.polku)))
    assert alempi.polku.count("Q") == 2 and "Q" in ylempi.polku
    assert helmi.tulos_y == pytest.approx(min(_y_arvot(ylempi.polku)))
    # Kaikki pylväät mahtuvat piirtoalueelle.
    for kk in k.kuukaudet:
        for pala in kk.palat:
            ylin, alin = min(_y_arvot(pala.polku)), max(_y_arvot(pala.polku))
            assert k.viivat[-1].y <= ylin and alin <= k.viivat[0].y


def test_kayra_ei_ylita_pisteita():
    """Pehmeä käyrä ei saa näyttää kuukausien välillä suurempaa tulosta kuin pisteissä."""
    pisteet = [(0.0, 100.0), (10.0, 20.0), (20.0, 20.0), (30.0, 90.0)]
    polku = kaavio._kayra(pisteet)
    ohjaus = [float(b) for _, b in re.findall(r"(-?[\d.]+),(-?[\d.]+)", polku)]
    assert min(ohjaus) >= 20.0 and max(ohjaus) <= 100.0
    assert kaavio._kayra([]) == ""
    assert kaavio._kayra([(5.0, 5.0)]) == "M5,5"


@pytest.mark.parametrize(
    ("vali", "askel"),
    [("3", "1"), ("40", "10"), ("12", "2.5"), ("2200", "500"), ("6000", "2000"), ("9", "2")],
)
def test_asteikon_askel(vali, askel):
    assert kaavio._askel(D(vali)) == D(askel)


def test_etusivulla_kaavio_ensimmaisena(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti("1255.00", maksupvm=date(2026, 3, 15)))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti("500.00", maksupvm=None))
    asiakas = TestClient(app)
    sivu = asiakas.get("/?vuosi=2026").text
    assert sivu.index("tunnusluvut") < sivu.index('class="kaavio"')
    assert sivu.index('class="kaavio"') < sivu.index("Avoimet myyntilaskut")
    e = f"{VALI}€"
    assert (
        f'aria-label="Maaliskuu: tulot 1{VALI}000,00{e}, menot 0,00{e}, tulos 1{VALI}000,00{e}.'
        in sivu
    )
    tyhja = asiakas.get("/?vuosi=2019").text
    assert "Vuodelta 2019 ei ole maksettuja tositteita." in tyhja
    assert "kaavio__selitteet" not in tyhja


def test_tyylit_ja_skriptit_versioidaan(testitietokanta):
    """Selain ei saa käyttää vanhaa CSS:ää välimuistista, kun tiedosto on muuttunut."""
    sivu = TestClient(app).get("/").text
    for nimi in ("tyyli.css", "sovellus.js", "htmx.min.js"):
        assert f'"/static/{nimi}?v=' in sivu
    assert TestClient(app).get("/static/tyyli.css?v=1").status_code == 200


def test_kuukauden_tositteet_summautuvat_kaavion_lukuihin(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti("1255.00", pvm=date(2026, 2, 20), maksupvm=date(2026, 3, 5))
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 3, 10), summa="125.50"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys, osto(pvm=date(2026, 3, 12), summa="50.00", kululaji="Edustuskulut")
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 3, 20), summa="-25.10"))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti("500.00", maksupvm=None))  # maksamatta
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 4, 1)))  # eri kuukausi
    mitatoitava = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 3, 25)))
    tositteet.mitatoi(yhteys, mitatoitava, "Kaksoiskirjaus")

    maalis = tositteet.kuukauden_tositteet(yhteys, 2026, 3)
    vuosi = tositteet.yhteenveto(yhteys, 2026)
    assert [t.vastapuoli for t, _ in maalis.tulot] == ["Malli Energia"]
    assert len(maalis.menot) == 3
    assert [t.maksupvm.day for t, _ in maalis.menot] == [10, 12, 20]  # maksupäivän mukaan
    assert maalis.tulot_yhteensa == vuosi.tulot_kk[2] == D("1000.00")
    assert maalis.menot_yhteensa == vuosi.menot_kk[2]
    assert dict((t.kululaji, s) for t, s in maalis.menot)["Edustuskulut"] == D("50.00")
    assert maalis.tulos == vuosi.tulot_kk[2] - vuosi.menot_kk[2]


def test_kuukausi_reitti_ja_etusivun_valinta(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti("1255.00", pvm=date(2026, 2, 20), maksupvm=date(2026, 3, 5))
    )
    asiakas = TestClient(app)
    osa = asiakas.get("/kuukausi?vuosi=2026&kk=3", headers={"HX-Request": "true"})
    assert osa.status_code == 200
    assert "Maaliskuu 2026" in osa.text and "Malli Energia" in osa.text
    assert "päivätty 20.2.2026" in osa.text
    assert "<html" not in osa.text
    for huono in ("kk=13", "kk=0", "kk=x", "vuosi=x&kk=3", "kk=3"):
        assert asiakas.get(f"/kuukausi?{huono}").status_code == 404
    sivu = asiakas.get("/?vuosi=2026&kk=3").text
    assert "Maaliskuu 2026" in sivu and "kaavio__kk--valittu" in sivu
    assert 'aria-expanded="true"' in sivu
    assert "kaavio__kk--valittu" not in asiakas.get("/?vuosi=2026&kk=99").text
    tyhja = asiakas.get("/kuukausi?vuosi=2026&kk=6").text
    assert "Kesäkuussa ei ole maksettuja tositteita." in tyhja
