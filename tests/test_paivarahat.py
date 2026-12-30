"""Päivärahat km-päiväkirjassa: yksi merkintä päivää kohden, Valto päättää itse."""

import io
import sqlite3
from datetime import date, timedelta
from decimal import Decimal as D

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app import km, raportit, tietokanta, varmuuskopio, vienti
from app.main import app

SELITE = "Junalla Tampereelle asiakkaalle 7.00–18.30"


def _ajo(yhteys, pvm, kohde="Porvoo", km_="61,5", **muut):
    matka, virheet = km.lue_lomake(
        {"pvm": pvm.isoformat(), "lahto": "Espoo", "kohde": kohde, "km": km_,
         "tarkoitus": "Työkohde"} | muut
    )  # fmt: skip
    assert not virheet, virheet
    return km.lisaa(yhteys, matka)


def test_merkinta_vaihto_ja_poisto(yhteys):
    paiva = date(2026, 6, 1)
    km.aseta_paivaraha(yhteys, paiva, "osa", SELITE)
    assert km.paivarahat(yhteys, 2026) == {paiva: "osa"}
    km.aseta_paivaraha(yhteys, paiva, "koko")  # sama päivä: vaihtuu, ei tule toista
    assert km.paivarahat(yhteys, 2026) == {paiva: "koko"}
    km.aseta_paivaraha(yhteys, paiva, "")
    assert km.paivarahat(yhteys, 2026) == {}
    km.aseta_paivaraha(yhteys, paiva, "")  # poisto ilman merkintää ei kaadu


def test_tietokanta_estaa_kaksi_merkintaa_samalle_paivalle(yhteys):
    km.aseta_paivaraha(yhteys, date(2026, 6, 1), "koko", SELITE)
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute(
            "INSERT INTO paivarahat (pvm, laji, luotu_aika) VALUES ('2026-06-01', 'osa', 'x')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute(
            "INSERT INTO paivarahat (pvm, laji, luotu_aika) VALUES ('2026-06-02', 'puoli', 'x')"
        )


@pytest.mark.parametrize("laji", ["kokopaiva", "Koko", "1", "x"])
def test_tuntematon_laji_hylataan(yhteys, laji):
    with pytest.raises(km.KmVirhe):
        km.aseta_paivaraha(yhteys, date(2026, 6, 1), laji)
    assert km.paivarahat(yhteys, 2026) == {}


def test_tulevaisuus_ja_lukittu_vuosi_hylataan(yhteys):
    with pytest.raises(km.KmVirhe, match="tulevaisuudessa"):
        km.aseta_paivaraha(yhteys, date.today() + timedelta(days=1), "koko")
    km.aseta_paivaraha(yhteys, date(2025, 5, 5), "koko", SELITE)
    tietokanta.lukitse_vuosi(yhteys, 2025)
    for laji in ("osa", ""):
        with pytest.raises(km.KmVirhe, match="lukittu"):
            km.aseta_paivaraha(yhteys, date(2025, 5, 5), laji)
    assert km.paivarahat(yhteys, 2025) == {date(2025, 5, 5): "koko"}


def test_vuoden_summa_asetuksen_maarilla(yhteys):
    for paiva in (1, 2, 3):
        km.aseta_paivaraha(yhteys, date(2026, 6, paiva), "koko", SELITE)
    km.aseta_paivaraha(yhteys, date(2026, 6, 4), "osa", SELITE)
    km.aseta_paivaraha(yhteys, date(2025, 6, 4), "osa", SELITE)  # eri vuosi
    vuosi = km.yhteenveto(yhteys, 2026)
    assert (vuosi.kokopaivat, vuosi.osapaivat) == (3, 1)
    assert vuosi.paivaraha_hinnat == {"koko": D("54"), "osa": D("25")}
    assert vuosi.paivarahat_euroa == D("187.00")
    assert vuosi.paivaraha_hinnat_omalta_vuodelta
    # 2025: ei asetusta eikä aiempaa vuotta, joten summaa ei lasketa (ei arvata).
    edellinen = km.yhteenveto(yhteys, 2025)
    assert edellinen.osapaivat == 1 and edellinen.paivarahat_euroa is None


def test_rikkinainen_asetus_ei_kaada(yhteys):
    yhteys.execute(
        "UPDATE asetukset SET arvo = '{\"kokopaiva\": \"x\"}' WHERE avain = 'paivarahat'"
    )
    km.aseta_paivaraha(yhteys, date(2026, 6, 1), "koko", SELITE)
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.paivaraha_hinnat is None and vuosi.paivarahat_euroa is None


def test_paivat_ryhmittelevat_ajot_ja_paivarahat(yhteys):
    _ajo(yhteys, date(2026, 6, 1), km_="7,17")
    _ajo(yhteys, date(2026, 6, 1), kohde="Espoo", km_="15,3")
    _ajo(yhteys, date(2026, 6, 2))
    km.aseta_paivaraha(yhteys, date(2026, 6, 1), "koko", SELITE)
    km.aseta_paivaraha(yhteys, date(2026, 6, 5), "osa", SELITE)  # päivä ilman ajoja näkyy silti
    paivat = km.yhteenveto(yhteys, 2026).paivat
    assert [p.pvm.day for p in paivat] == [5, 2, 1]
    assert [len(p.matkat) for p in paivat] == [0, 1, 2]
    assert [p.paivaraha for p in paivat] == ["osa", "", "koko"]
    assert paivat[2].km == D("22.47")
    assert km.vuodet(yhteys) == {2026}


def test_ajon_poisto_ei_poista_paivarahaa(yhteys):
    ajo = _ajo(yhteys, date(2026, 6, 1))
    km.aseta_paivaraha(yhteys, date(2026, 6, 1), "koko", SELITE)
    km.poista(yhteys, ajo)
    assert km.paivarahat(yhteys, 2026) == {date(2026, 6, 1): "koko"}


def test_sivu_ja_reitti(yhteys):
    _ajo(yhteys, date(2026, 6, 1))
    asiakas = TestClient(app)
    sivu = asiakas.get("/km?vuosi=2026").text
    assert 'id="paiva-2026-06-01"' in sivu and 'aria-pressed="true"' not in sivu
    vastaus = asiakas.post(
        "/km/paivaraha", data={"pvm": "2026-06-01", "laji": "koko"}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert vastaus.headers["location"].endswith("#paiva-2026-06-01")
    sivu = asiakas.get("/km?vuosi=2026&ilmoitus=paivaraha").text
    assert "Päiväraha tallennettu." in sivu
    assert sivu.count('aria-pressed="true"') == 1
    assert '<button type="submit" name="laji" value=""' in sivu  # painettu poistaa
    assert km.paivarahat(yhteys, 2026) == {date(2026, 6, 1): "koko"}
    for data in ({"pvm": "x", "laji": "koko"}, {"pvm": "2026-06-01", "laji": "puoli"}):
        assert asiakas.post("/km/paivaraha", data=data).status_code == 422
    assert km.paivarahat(yhteys, 2026) == {date(2026, 6, 1): "koko"}


def test_raportti_ja_vienti(yhteys):
    _ajo(yhteys, date(2026, 6, 1))
    km.aseta_paivaraha(yhteys, date(2026, 6, 1), "koko", SELITE)
    km.aseta_paivaraha(yhteys, date(2026, 6, 2), "osa", SELITE)
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    assert (ilmoitus.kokopaivarahat, ilmoitus.osapaivarahat) == (1, 1)
    assert ilmoitus.paivarahat_euroa == D("79.00")
    assert ilmoitus.kulut_yhteensa == 0  # ei tositteita: päivärahat eivät ole kuluissa
    kirja = openpyxl.load_workbook(io.BytesIO(vienti.tee_excel(yhteys, 2026)))
    rivit = list(kirja["Päivärahat"].iter_rows(min_row=2, values_only=True))
    assert rivit[0][0].date() == date(2026, 6, 1) and rivit[0][1:3] == ("Päiväraha", 54)
    assert rivit[1][0].date() == date(2026, 6, 2) and rivit[1][1:3] == ("Osapäiväraha", 25)
    assert ("Yhteensä", None, 79, None, None, None) in rivit
    sivu = TestClient(app).get("/raportit?vuosi=2026").text
    assert "Päivärahat yhteensä" in sivu


def test_vanha_tietokanta_saa_paivarahataulun(tmp_path):
    polku = tmp_path / "v7.db"
    y = tietokanta.yhdista(polku)
    y.execute("DROP TABLE paivarahat")
    y.execute("PRAGMA user_version = 7")
    y.close()
    y = tietokanta.yhdista(polku)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO == 9
    km.aseta_paivaraha(y, date(2026, 6, 1), "osa", SELITE)
    assert km.paivarahat(y, 2026) == {date(2026, 6, 1): "osa"}


def test_palautus_varoittaa_kopion_jalkeisista_ajoista_ja_paivarahoista(yhteys):
    kopio = varmuuskopio.ota()
    assert varmuuskopio.erot(kopio.kansio) == []
    _ajo(yhteys, date(2026, 6, 1))
    km.aseta_paivaraha(yhteys, date(2026, 6, 1), "koko", SELITE)
    erot = varmuuskopio.erot(kopio.kansio)
    assert any("1 ajoa" in e for e in erot)
    assert any("1 päivärahamerkintää" in e for e in erot)


def test_palautus_huomaa_muutetun_tarkoituksen(yhteys):
    ajo = _ajo(yhteys, date(2026, 6, 1))
    kopio = varmuuskopio.ota()
    matka = km.hae(yhteys, ajo)
    matka.tarkoitus = "Toinen tarkoitus"
    km.muuta(yhteys, ajo, matka)
    assert any("1 ajoa" in e for e in varmuuskopio.erot(kopio.kansio))


def test_raportti_varoittaa_matkakulutositteista(yhteys):
    from app import tositteet
    from tests.apu import osto

    km.aseta_paivaraha(yhteys, date(2026, 6, 1), "koko", SELITE)
    sivu = TestClient(app).get("/raportit?vuosi=2026").text
    assert "vähennetä kahdesti" not in sivu
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(kululaji="Matkakulut"))
    assert "vähennetä kahdesti" in TestClient(app).get("/raportit?vuosi=2026").text


def test_rikkinainen_json_asetus_ei_kaada(yhteys):
    yhteys.execute("UPDATE asetukset SET arvo = '{rikki' WHERE avain = 'paivarahat'")
    assert km.yhteenveto(yhteys, 2026).paivarahat_euroa is None
