"""Vaihe 5: ALV-kauden merkintä ilmoitetuksi ja varoitus, jos luvut muuttuvat jälkikäteen."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import raportit, tositteet
from app.main import app
from app.raportit import Kausi
from tests.apu import myynti, osto

D = Decimal


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app)


def test_merkinta_tallentaa_luvut(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    ilmoitettu = raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3))
    assert ilmoitettu.myynnin_vero == {D("25.5"): D("255.00")}
    assert ilmoitettu.vahennettava_vero == D("9.33")
    assert ilmoitettu.maksettava == D("245.67")
    assert raportit.ilmoitus(yhteys, Kausi(2026, 3)) == ilmoitettu
    assert raportit.ilmoitus(yhteys, Kausi(2026, 4)) is None


def test_ei_poikkeamia_heti_merkinnan_jalkeen(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3))
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert raportit.poikkeamat(raportti, raportit.ilmoitus(yhteys, Kausi(2026, 3))) == []
    assert raportit.muuttuneet_kaudet(yhteys) == []


def test_myohempi_maksu_ja_mitatointi_nakyvat_poikkeamina(yhteys):
    myyntitosite = tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    ostotosite = tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))
    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3))
    tositteet.merkitse_maksetuksi(yhteys, ostotosite, date(2026, 3, 20))
    tositteet.mitatoi(yhteys, myyntitosite, "Väärä asiakas")
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    erot = raportit.poikkeamat(raportti, raportit.ilmoitus(yhteys, Kausi(2026, 3)))
    assert ("Vero kotimaan myynneistä 25,5 %", D("0"), D("255.00")) in erot
    assert ("Verokauden vähennettävä vero", D("9.33"), D("0")) in erot
    assert raportit.muuttuneet_kaudet(yhteys) == [Kausi(2026, 3)]


def test_oikaisun_jalkeen_uusi_merkinta_korvaa(yhteys):
    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    assert raportit.muuttuneet_kaudet(yhteys) == [Kausi(2026, 3)]
    with pytest.raises(raportit.IlmoitusVirhe) as virhe:
        raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3))
    assert virhe.value.koodi == "vahvista"
    oikaistu = raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3), oikaisu_vahvistettu=True)
    assert raportit.muuttuneet_kaudet(yhteys) == []
    assert oikaistu.oikaisuja == 1 and oikaistu.ensimmainen_aika
    assert oikaistu.myynnin_vero == {D("25.5"): D("255.00")}


def test_kesken_olevaa_tai_vaaraa_kautta_ei_voi_merkita(yhteys):
    with pytest.raises(raportit.IlmoitusVirhe):
        raportit.merkitse_ilmoitetuksi(yhteys, Kausi(date.today().year, date.today().month))
    with pytest.raises(raportit.IlmoitusVirhe):  # 2026 ilmoitetaan kuukausittain
        raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026))
    with pytest.raises(raportit.IlmoitusVirhe):  # 2024 on vuosi-ilmoittaja (oletus)
        raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2024, 3))
    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2024))
    with pytest.raises(raportit.IlmoitusVirhe):  # 2025 ilmoitettiin kuukausittain
        raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2025))


def test_ilmoitettu_kausi_ohitetaan_seuraavana_ilmoituksena(yhteys):
    assert raportit.seuraava_ilmoitus(yhteys, date(2026, 11, 3)) == Kausi(2026, 9)
    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 9))
    assert raportit.seuraava_ilmoitus(yhteys, date(2026, 11, 3)) == Kausi(2026, 10)


@pytest.mark.alv_kausi
def test_maksu_ilmoitetulle_kaudelle_vaatii_vahvistuksen_ennen_maaraapaivaa(yhteys):
    # Syyskuun määräpäivä 12.11.2026 ei ole mennyt, mutta kausi on merkitty ilmoitetuksi.
    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 9))
    viestit = tositteet.huomautukset(osto(pvm=date(2026, 9, 1), maksupvm=date(2026, 9, 30)), yhteys)
    assert any("syyskuu 2026" in v for v in viestit)


def test_rikkinainen_tallennus_ei_kaada(yhteys):
    yhteys.execute(
        "INSERT INTO asetukset (avain, vuosi, arvo) VALUES ('alv_ilmoitetut', 2026, ?)",
        ('{"3": {"aika": "x", "myynnin_vero": "rikki"}, "13": {}, "x": 1}',),
    )
    assert raportit.ilmoitus(yhteys, Kausi(2026, 3)) is None
    assert raportit.muuttuneet_kaudet(yhteys) == []
    assert raportit.vioittuneet_vuodet(yhteys) == [2026]


def test_sivulta_merkinta_ja_varoitus(asiakas, yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=3").text
    assert "Merkitse ilmoitetuksi" in sivu
    tarkiste = raportit.tarkiste(raportit.alv_raportti(yhteys, Kausi(2026, 3)))
    assert f'name="tarkiste" value="{tarkiste}"' in sivu
    vastaus = asiakas.post(
        "/raportit/alv/ilmoitettu",
        data={"vuosi": "2026", "kausi": "3", "tarkiste": tarkiste},
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    sivu = asiakas.get(vastaus.headers["location"]).text
    assert "Kausi merkitty ilmoitetuksi" in sivu and "Ilmoitettu" in sivu
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=3").text
    assert "Luvut ovat muuttuneet ilmoituksen jälkeen" in sivu
    assert "Merkitse oikaisu ilmoitetuksi" in sivu
    assert "ALV-kauden maaliskuu 2026 luvut ovat muuttuneet" in asiakas.get("/").text


def test_sivulta_virheellinen_merkinta(asiakas):
    vastaus = asiakas.post(
        "/raportit/alv/ilmoitettu", data={"vuosi": "2026", "kausi": "vuosi"}, follow_redirects=False
    )
    assert "virhe=" in vastaus.headers["location"]
    assert "ei ilmoiteta" in asiakas.get(vastaus.headers["location"]).text
    assert (
        asiakas.post("/raportit/alv/ilmoitettu", data={"vuosi": "2026", "kausi": "13"}).status_code
        == 400
    )


def test_vioittunut_tallennus_ei_pyyhi_muita_merkintoja(yhteys):
    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3))
    yhteys.execute("UPDATE asetukset SET arvo = substr(arvo, 1, 20) WHERE avain = 'alv_ilmoitetut'")
    rikki = yhteys.execute("SELECT arvo FROM asetukset WHERE avain = 'alv_ilmoitetut'").fetchone()[
        0
    ]
    with pytest.raises(raportit.IlmoitusVirhe) as virhe:
        raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 4))
    assert virhe.value.koodi == "rikki"
    assert (
        yhteys.execute("SELECT arvo FROM asetukset WHERE avain = 'alv_ilmoitetut'").fetchone()[0]
        == rikki
    )
    assert raportit.vioittuneet_vuodet(yhteys) == [2026]


def test_merkinta_hylataan_jos_luvut_muuttuivat_sivun_avaamisen_jalkeen(yhteys):
    naytetty = raportit.tarkiste(raportit.alv_raportti(yhteys, Kausi(2026, 3)))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    with pytest.raises(raportit.IlmoitusVirhe) as virhe:
        raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2026, 3), nahty_tarkiste=naytetty)
    assert virhe.value.koodi == "muuttui"
    assert raportit.ilmoitus(yhteys, Kausi(2026, 3)) is None


def test_vanha_tallennusmuoto_luetaan(yhteys):
    yhteys.execute(
        "INSERT INTO asetukset (avain, vuosi, arvo) VALUES ('alv_ilmoitetut', 2026, ?)",
        (
            '{"3": {"aika": "2026-05-01T10:00:00", "myynnin_vero": {"25.5": "10.00"}, '
            '"vahennettava_vero": "1.00", "nollaverokannan_liikevaihto": "0.00"}}',
        ),
    )
    ilmoitettu = raportit.ilmoitus(yhteys, Kausi(2026, 3))
    assert ilmoitettu.maksettava == D("9.00") and ilmoitettu.oikaisuja == 0


def test_lukittu_vuosi_ei_nay_muuttuneena(yhteys):
    from app import tietokanta

    raportit.merkitse_ilmoitetuksi(yhteys, Kausi(2025, 3))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    yhteys.execute(
        "UPDATE asetukset SET arvo = replace(arvo, '\"0\"', '\"5\"') WHERE avain = 'alv_ilmoitetut'"
    )
    assert raportit.muuttuneet_kaudet(yhteys) == []


@pytest.mark.alv_kausi
def test_mitatointi_ilmoitetulla_kaudella_vaatii_vahvistuksen(asiakas, yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    vastaus = asiakas.post(f"/tositteet/{tosite_id}/mitatoi", data={"syy": "Kahdesti"})
    assert vastaus.status_code == 422
    assert "jonka ilmoitus on jo annettu" in vastaus.text and "Mitätöi silti" in vastaus.text
    assert 'value="Kahdesti"' in vastaus.text
    assert tositteet.hae(yhteys, tosite_id).tila == "hyväksytty"
    vastaus = asiakas.post(
        f"/tositteet/{tosite_id}/mitatoi",
        data={"syy": "Kahdesti", "mitatoi_silti": "1"},
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    assert tositteet.hae(yhteys, tosite_id).tila == "mitätöity"


def test_virhekoodi_osoitteessa_ei_nayta_vapaata_tekstia(asiakas):
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=3&virhe=Huijausviesti").text
    assert "Huijausviesti" not in sivu
