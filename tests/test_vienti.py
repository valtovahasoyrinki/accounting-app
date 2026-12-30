"""Vaihe 5: Excel-vienti."""

import io
from datetime import date
from decimal import Decimal

from openpyxl import load_workbook

from app import km, tositteet, vienti
from app.alv import laske_rivi
from tests.apu import myynti, osto

D = Decimal


def _kirja(yhteys, vuosi=2026):
    return load_workbook(io.BytesIO(vienti.tee_excel(yhteys, vuosi)))


def test_tyhja_vuosi_onnistuu(yhteys):
    kirja = _kirja(yhteys)
    assert kirja.sheetnames == [
        "Tositteet",
        "Rivit",
        "Km-ajot",
        "Päivärahat",
        "ALV",
        "Veroilmoitus",
    ]


def test_tositteet_ja_rivit(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="4001"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(
            kululaji="Puhelin ja ohjelmistot",
            rivit=[laske_rivi("Liittymä", D("29.90"), D("25.5"), 50)],
        ),
    )
    maksamaton = tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))
    mitatoity = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    tositteet.mitatoi(yhteys, mitatoity, "Kahdesti")
    kirja = _kirja(yhteys)
    rivit = list(kirja["Tositteet"].iter_rows(min_row=2, values_only=True))
    assert len(rivit) == 4
    eka = rivit[0]
    assert eka[0] == "2026-001" and eka[1].date() == date(2026, 3, 1)
    assert eka[3] == "kyllä" and eka[9] == "4001"
    assert Decimal(str(eka[12])) == D("1000.00")  # veroton numerona
    numerot = {r[0]: r for r in rivit}
    assert numerot[tositteet.hae(yhteys, maksamaton).numero][3] == "ei"
    assert numerot[tositteet.hae(yhteys, mitatoity).numero][17] == "Kahdesti"
    puhelin = list(kirja["Rivit"].iter_rows(min_row=2, values_only=True))[1]
    assert puhelin[1] == "hyväksytty" and puhelin[3] == "kyllä"
    assert puhelin[11] == 50
    assert Decimal(str(puhelin[12])) == D("3.04")
    assert Decimal(str(puhelin[13])) == D("11.91")


def test_rahasolut_ovat_numeroita(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    solu = _kirja(yhteys)["Tositteet"]["O2"]
    assert isinstance(solu.value, (int, float)) and solu.number_format == vienti.RAHA


def test_edellisen_vuoden_tosite_maksettu_tana_vuonna(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(pvm=date(2025, 12, 20), maksupvm=date(2026, 1, 5))
    )
    rivit26 = list(_kirja(yhteys, 2026)["Tositteet"].iter_rows(min_row=2, values_only=True))
    rivit25 = list(_kirja(yhteys, 2025)["Tositteet"].iter_rows(min_row=2, values_only=True))
    assert rivit26[0][3] == "kyllä" and rivit25[0][3] == "ei"


def test_km_ja_alv_ja_veroilmoitus(yhteys):
    km.lisaa(yhteys, km.Matka(date(2026, 3, 1), "Espoo", "Tampere", D("364"), "Asiakas"))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    kirja = _kirja(yhteys)
    ajot = list(kirja["Km-ajot"].iter_rows(min_row=2, values_only=True))
    assert ajot[0][1] == "Espoo" and Decimal(str(ajot[0][4])) == D("364")
    alv = list(kirja["ALV"].iter_rows(values_only=True))
    assert alv[0][2] == "Vero kotimaan myynneistä 25,5 %"
    assert alv[1][1].date() == date(2026, 3, 12)  # 2026 kuukausittain: määräpäivä kuukausille
    assert alv[13][1] == "erittely"
    maaliskuu = alv[3]
    assert maaliskuu[0] == "maaliskuu 2026" and Decimal(str(maaliskuu[2])) == D("255")
    vuosi = alv[13]
    assert vuosi[0] == "vuosi 2026" and Decimal(str(vuosi[5])) == D("255")
    assert alv[0][3] == "Veroton myynti 25,5 %" and Decimal(str(maaliskuu[3])) == D("1000")
    vero = {r[0]: r[1] for r in kirja["Veroilmoitus"].iter_rows(values_only=True) if r[0]}
    assert Decimal(str(vero["Liikevaihto"])) == D("1000")
    assert Decimal(str(vero["Elinkeinotoiminnan ajojen kilometrit"])) == D("364")


def test_kopio_vienti_kansioon(yhteys):
    from app.asetukset import vienti_polku

    sisalto = vienti.tee_excel(yhteys, 2026)
    polku = vienti.tallenna_kopio(sisalto, 2026)
    assert polku == vienti_polku() / "2026_kirjanpito.xlsx"
    assert polku.read_bytes() == sisalto
    vienti.tallenna_kopio(b"PK uusi", 2026)
    assert polku.read_bytes() == b"PK uusi"
    assert [p.name for p in vienti_polku().iterdir()] == ["2026_kirjanpito.xlsx"]
