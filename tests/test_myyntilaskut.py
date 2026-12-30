"""Vaihe 3: myyntilaskun eräpäivä, hyvityslasku ja avoimet myyntilaskut."""

import sqlite3
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import asetukset, luenta, saapuneet, tietokanta, tositteet
from app.asetukset import saapuneet_polku
from app.main import app
from app.rahat import muotoile
from app.tositteet import TositeVirhe
from tests.apu import myynti, osto
from tests.apu_saapuneet import Valekutsu, vastaus


def test_erapaiva_tallentuu_ja_luetaan(yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, erapaiva=date(2026, 3, 15))
    )
    assert tositteet.hae(yhteys, tosite_id).erapaiva == date(2026, 3, 15)


def test_erapaiva_ennen_laskun_paivaa_on_virhe(yhteys):
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(yhteys, myynti(erapaiva=date(2026, 2, 1)))
    assert "erapaiva" in virhe.value.virheet


def test_erapaiva_ei_tallennu_ostolle(yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(
        yhteys, osto(erapaiva=date(2026, 4, 1), hyvitettava_laskunumero="1")
    )
    tosite = tositteet.hae(yhteys, tosite_id)
    assert tosite.erapaiva is None
    assert tosite.hyvitettava_laskunumero == ""


def test_erapaiva_lukittu_hyvaksynnan_jalkeen(yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, erapaiva=date(2026, 3, 15))
    )
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("UPDATE tositteet SET erapaiva = '2026-12-31' WHERE id = ?", (tosite_id,))
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute(
            "UPDATE tositteet SET hyvitettava_laskunumero = '9' WHERE id = ?", (tosite_id,)
        )


def test_hyvityslasku_viittaa_alkuperaiseen(yhteys):
    alkuperainen = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="1010"))
    hyvitys = myynti(summa="-1255.00", laskunumero="1011", hyvitettava_laskunumero="1010")
    assert tositteet.huomautukset(hyvitys, yhteys) == []
    hyvitys_id = tositteet.tallenna_hyvaksyttyna(yhteys, hyvitys)
    tosite = tositteet.hae(yhteys, hyvitys_id)
    assert tosite.on_hyvitys
    assert tosite.hyvitettava_id == alkuperainen
    assert [h.id for h in tositteet.hae(yhteys, alkuperainen).hyvitykset] == [hyvitys_id]


def test_hyvitys_vahentaa_tuloja_ja_alvia(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="1020"))
    ennen = tositteet.yhteenveto(yhteys, 2026)
    assert (ennen.tulot, ennen.myynnin_alv) == (Decimal("1000.00"), Decimal("255.00"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="-1255.00", laskunumero="1021", hyvitettava_laskunumero="1020")
    )
    jalkeen = tositteet.yhteenveto(yhteys, 2026)
    assert (jalkeen.tulot, jalkeen.myynnin_alv) == (0, 0)


def test_miinusmerkkinen_myynti_ilman_viittausta_vaatii_vahvistuksen(yhteys):
    viestit = tositteet.huomautukset(myynti(summa="-100.00"), yhteys)
    assert any("hyvityslasku" in v for v in viestit)


def test_tuntematon_hyvitettava_lasku_vaatii_vahvistuksen(yhteys):
    viestit = tositteet.huomautukset(myynti(summa="-100.00", hyvitettava_laskunumero="777"), yhteys)
    assert any("777" in v for v in viestit)


def test_plusmerkkinen_lasku_ei_voi_olla_hyvitys(yhteys):
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(yhteys, myynti(hyvitettava_laskunumero="1000"))
    assert "hyvitettava" in virhe.value.virheet


def test_hyvitys_ei_voi_hyvittaa_itseaan(yhteys):
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(
            yhteys, myynti(summa="-10.00", laskunumero="5", hyvitettava_laskunumero="5")
        )
    assert "hyvitettava" in virhe.value.virheet


def test_avoimet_myyntilaskut_erapaivan_mukaan(yhteys):
    myohempi = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, erapaiva=date(2026, 4, 1))
    )
    aiempi = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, erapaiva=date(2026, 3, 20))
    )
    ilman = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())  # maksettu
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))  # osto ei kuulu
    mitatoity = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None))
    tositteet.mitatoi(yhteys, mitatoity, "Väärä asiakas")
    avoimet = [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)]
    assert avoimet == [aiempi, myohempi, ilman]


def test_myohassa_paivia(yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, erapaiva=date(2026, 3, 15))
    )
    tosite = tositteet.hae(yhteys, tosite_id)
    assert tosite.myohassa_paivia(date(2026, 3, 15)) == 0
    assert tosite.myohassa_paivia(date(2026, 3, 20)) == 5
    tositteet.merkitse_maksetuksi(yhteys, tosite_id, date(2026, 3, 21))
    assert tositteet.hae(yhteys, tosite_id).myohassa_paivia(date(2026, 4, 1)) == 0


# --- Sivut -------------------------------------------------------------------------------

MYYNTILASKU = {
    "tyyppi": "myynti",
    "pvm": "2026-10-01",
    "vastapuoli": "Asiakas Oy",
    "y_tunnus": "1234567-8",
    "laskunumero": "1050",
    "erapaiva": "2026-10-15",
    "hyvitettava_laskunumero": None,
    "kuvaus": "Myyntityö syyskuu",
    "kululaji_ehdotus": None,
    "rivit": [
        {
            "alv_prosentti": "25.5",
            "veroton": "1000.00",
            "alv_euro": "255.00",
            "verollinen": "1255.00",
        }
    ],
    "loppusumma": "1255.00",
    "maksutapa": "lasku",
    "epavarmat_kentat": [],
}


@pytest.fixture
def asiakas(testitietokanta, monkeypatch):
    monkeypatch.setattr(saapuneet, "kaynnista_taustaluenta", lambda: None)
    return TestClient(app)


def _luettu_lasku(ehdotus=MYYNTILASKU) -> int:
    saapuneet.lisaa_tiedosto("lasku.pdf", b"%PDF-1.4 testi")
    yhteys = tietokanta.yhdista()
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(ehdotus)))
    saapunut_id = saapuneet.synkronoi(yhteys).kesken[0].id
    yhteys.close()
    return saapunut_id


def test_myyntilasku_hyvaksyntanakymassa(asiakas):
    sivu = asiakas.get(f"/saapuneet/{_luettu_lasku()}").text
    assert 'name="erapaiva" value="2026-10-15"' in sivu
    assert 'name="laskunumero" value="1050"' in sivu
    assert 'name="maksupvm" value=""' in sivu  # maksuperuste: ei vielä tuloa
    assert "Asiakas" in sivu and "asiakas ei ole vielä maksanut" in sivu


def test_saapuneissa_myyntilasku_plusmerkkisena(asiakas):
    _luettu_lasku()
    sivu = asiakas.get("/saapuneet").text
    assert "Myyntilasku" in sivu
    assert muotoile(Decimal("1255.00"), etumerkki=True) in sivu


def test_myyntilaskun_hyvaksynta_ja_maksu_etusivulta(asiakas, yhteys):
    saapunut_id = _luettu_lasku()
    lomake = {
        "tyyppi": "myynti",
        "pvm": "2026-10-01",
        "maksupvm": "",
        "vastapuoli": "Asiakas Oy",
        "kululaji": "Myyntitulot",
        "kuvaus": "Myyntityö syyskuu",
        "laskunumero": "1050",
        "erapaiva": "2026-10-15",
        "hyvitettava": "",
        "loppusumma": "1255,00",
        "korvaa": "",
        "rivi_kuvaus": [""],
        "rivi_summa": ["1255,00"],
        "rivi_alv": ["25.5"],
        "rivi_osuus": ["100"],
    }
    vastaus = asiakas.post(f"/saapuneet/{saapunut_id}/hyvaksy", data=lomake, follow_redirects=False)
    assert vastaus.status_code == 303, vastaus.text
    avoimet = tositteet.avoimet_myyntilaskut(yhteys)
    assert [t.laskunumero for t in avoimet] == ["1050"]
    assert avoimet[0].erapaiva == date(2026, 10, 15)
    assert avoimet[0].lahde == "ai"

    etusivu = asiakas.get("/").text
    assert "Avoimet myyntilaskut" in etusivu and "Lasku 1050" in etusivu
    assert tositteet.yhteenveto(yhteys, 2026).tulot == 0

    vastaus = asiakas.post(
        f"/tositteet/{avoimet[0].id}/maksettu",
        data={"maksupvm": "2026-10-20", "paluu": "etusivu"},
        follow_redirects=False,
    )
    assert vastaus.headers["location"] == f"/?ilmoitus=maksettu&lasku={avoimet[0].id}"
    etusivu = asiakas.get(vastaus.headers["location"]).text
    assert "Lasku 1050 merkitty maksetuksi" in etusivu
    assert "Avoimet myyntilaskut" not in etusivu
    assert tositteet.yhteenveto(yhteys, 2026).tulot == Decimal("1000.00")


def test_myohassa_oleva_lasku_korostetaan(asiakas, yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, pvm=date(2026, 1, 2), erapaiva=date(2026, 1, 16))
    )
    assert "Myöhässä" in asiakas.get("/").text


def test_lisaa_tiedosto_napilla(asiakas):
    vastaus = asiakas.post(
        "/saapuneet/lisaa",
        files=[("tiedostot", ("Lasku 1050.pdf", b"%PDF-1.4 x", "application/pdf"))],
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    assert (saapuneet_polku() / "Lasku-1050.pdf").read_bytes() == b"%PDF-1.4 x"
    assert "Lisätty 1 tiedosto" in asiakas.get(vastaus.headers["location"]).text


def test_lisaa_ei_ylikirjoita(asiakas):
    for sisalto in (b"%PDF-1", b"%PDF-2"):
        asiakas.post(
            "/saapuneet/lisaa", files=[("tiedostot", ("a.pdf", sisalto, "application/pdf"))]
        )
    assert (saapuneet_polku() / "a.pdf").read_bytes() == b"%PDF-1"
    assert (saapuneet_polku() / "a-2.pdf").read_bytes() == b"%PDF-2"
    assert not [p for p in saapuneet_polku().iterdir() if p.name.startswith(".")]


@pytest.mark.parametrize(
    ("nimi", "sisalto", "viesti"),
    [
        ("lasku.docx", b"x", "ei tueta"),
        ("lasku.pdf", b"", "tyhjä"),
        ("lasku.pdf", b"<html>", "ei ole PDF"),
        ("../../etc/passwd.pdf", b"%PDF", None),
    ],
)
def test_lisaa_tarkistukset(asiakas, nimi, sisalto, viesti):
    vastaus = asiakas.post(
        "/saapuneet/lisaa", files=[("tiedostot", (nimi, sisalto, "application/octet-stream"))]
    )
    if viesti is None:  # polku riisutaan: tiedosto päätyy Saapuneisiin omalla nimellään
        assert (saapuneet_polku() / "passwd.pdf").is_file()
        return
    assert vastaus.status_code == 422
    assert viesti in vastaus.text
    assert not saapuneet_polku().exists() or not list(saapuneet_polku().iterdir())


def test_luenta_kertoo_oman_yrityksen(monkeypatch, tmp_path):
    monkeypatch.setenv("KIRJANPITO_YRITYS", "Toiminimi Testi")
    monkeypatch.setenv("KIRJANPITO_Y_TUNNUS", "9999999-5")
    (tmp_path / "l.pdf").write_bytes(b"%PDF-1.4")
    y = tietokanta.yhdista(tmp_path / "o.db")
    kutsu = Valekutsu(vastaus(MYYNTILASKU))
    tulos = luenta.lue(
        tmp_path / "l.pdf",
        tietokanta.kululajit(y),
        ["25.5"],
        asiakas=kutsu,
        oma_yritys=asetukset.oma_yritys(),
    )
    assert "Toiminimi Testi, Y-tunnus 9999999-5" in kutsu.pyynnot[0]["system"]
    assert tulos.ehdotus["erapaiva"] == "2026-10-15"


def test_virheellinen_erapaiva_merkitaan_epavarmaksi():
    tulos = luenta.normalisoi(MYYNTILASKU | {"erapaiva": "15.10.2026"})
    assert tulos["erapaiva"] is None
    assert {"kentta": "erapaiva", "syy": "Eräpäivää ei saatu luettua."} in tulos["epavarmat_kentat"]


# --- Hyvityksen kuittaus (kirjanpito-tarkastajan löydös) --------------------------------


def test_osittainen_hyvitys_kuitataan_laskun_maksussa(yhteys):
    lasku = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, laskunumero="2001"))
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-255.00", maksupvm=None, laskunumero="2002", hyvitettava_laskunumero="2001"),
    )
    avoimet = tositteet.avoimet_myyntilaskut(yhteys)
    assert [t.id for t in avoimet] == [lasku]  # hyvitys näkyy laskun rivillä
    assert avoimet[0].avoin_summa == Decimal("1000.00")
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, hyvitys, date(2026, 3, 20))
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 3, 20))
    assert tositteet.hae(yhteys, hyvitys).maksupvm == date(2026, 3, 20)
    yhteenveto = tositteet.yhteenveto(yhteys, 2026)
    assert yhteenveto.tulot == Decimal("1000.00") - Decimal("203.19")
    assert tositteet.avoimet_myyntilaskut(yhteys) == []


def test_kokonaan_hyvitetty_lasku_ei_ole_myohassa(yhteys):
    lasku = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, laskunumero="2011", erapaiva=date(2026, 3, 10))
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-1255.00", maksupvm=None, laskunumero="2012", hyvitettava_laskunumero="2011"),
    )
    tosite = tositteet.hae(yhteys, lasku)
    assert tosite.avoin_summa == 0
    assert tosite.myohassa_paivia(date(2026, 6, 1)) == 0
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 3, 15))
    yhteenveto = tositteet.yhteenveto(yhteys, 2026)
    assert (yhteenveto.tulot, yhteenveto.myynnin_alv) == (0, 0)


def test_hyvitys_maksettuun_laskuun_palautetaan_erikseen(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2021"))
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-100.00", maksupvm=None, laskunumero="2022", hyvitettava_laskunumero="2021"),
    )
    assert [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)] == [hyvitys]
    tositteet.merkitse_maksetuksi(yhteys, hyvitys, date(2026, 4, 1))
    assert tositteet.hae(yhteys, hyvitys).maksupvm == date(2026, 4, 1)


def test_hyvitykset_yli_laskun_vaativat_vahvistuksen(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2031"))
    viestit = tositteet.huomautukset(
        myynti(summa="-5000.00", laskunumero="2032", hyvitettava_laskunumero="2031"), yhteys
    )
    assert any("suuremmat kuin lasku" in v for v in viestit)


def test_kuittaus_etusivulta(asiakas, yhteys):
    lasku = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, laskunumero="2041"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-1255.00", maksupvm=None, laskunumero="2042", hyvitettava_laskunumero="2041"),
    )
    sivu = asiakas.get("/").text
    assert "Kuittaa hyvityksellä" in sivu and "hyvitetty" in sivu
    vastaus = asiakas.post(
        f"/tositteet/{lasku}/maksettu", data={"maksupvm": "2026-03-20", "paluu": "etusivu"}
    )
    assert "Lasku 2041 ja hyvitys 2042 kirjattu" in vastaus.text
