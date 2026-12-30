"""Varmuuskopio (vaihe 7)."""

import json
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient

from app import tietokanta, tositteet, varmuuskopio
from app.alv import Rivi
from app.asetukset import arkisto_polku, tietokanta_polku, varmuuskopio_polku, vienti_polku
from app.main import app
from scripts import varmuuskopio as komento


def _tosite(yhteys, summa="10.00"):
    return tositteet.tallenna_hyvaksyttyna(
        yhteys,
        tositteet.UusiTosite(
            pvm=date(2026, 3, 1),
            tyyppi="osto",
            vastapuoli="Kauppa",
            kululaji="Muut kulut",
            maksupvm=date(2026, 3, 1),
            rivit=[
                Rivi(
                    kuvaus="",
                    veroton=D(summa),
                    alv_prosentti=D("0"),
                    alv_euro=D("0"),
                    verollinen=D(summa),
                )
            ],
        ),
    )


@pytest.fixture
def aineisto(yhteys):
    _tosite(yhteys)
    (arkisto_polku() / "2026").mkdir(parents=True)
    (arkisto_polku() / "2026" / "2026-001_kuitti.jpg").write_bytes(b"kuva")
    (arkisto_polku() / "tuonti" / "2026-10-26").mkdir(parents=True)
    (arkisto_polku() / "tuonti" / "2026-10-26" / "Paivakirja_2026.csv").write_text("a;b")
    vienti_polku().mkdir(parents=True)
    (vienti_polku() / "2026_kirjanpito.xlsx").write_bytes(b"xlsx")
    return yhteys


def test_kopio_sisaltaa_kaiken_ja_tarkistuu(aineisto):
    kopio = varmuuskopio.ota()
    assert kopio.kansio.parent == varmuuskopio_polku()
    assert kopio.tositteita == 1
    assert (kopio.kansio / "Arkisto" / "2026" / "2026-001_kuitti.jpg").read_bytes() == b"kuva"
    assert (kopio.kansio / "Arkisto" / "tuonti" / "2026-10-26" / "Paivakirja_2026.csv").exists()
    assert (kopio.kansio / "vienti" / "2026_kirjanpito.xlsx").exists()
    kanta = sqlite3.connect(kopio.kansio / "kirjanpito.db")
    assert kanta.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 1
    kanta.close()
    assert varmuuskopio.tarkista(kopio.kansio) == []
    sisalto = json.loads((kopio.kansio / "sisalto.json").read_text())
    assert "kirjanpito.db" in sisalto["tiedostot"] and sisalto["tositteita"] == 1
    # Ei keskeneräisiä kansioita jäljellä.
    assert [p.name for p in varmuuskopio_polku().iterdir()] == [kopio.kansio.name]


def test_kopio_ilman_arkistoa_ja_vientia(yhteys):
    _tosite(yhteys)
    kopio = varmuuskopio.ota()
    assert not (kopio.kansio / "Arkisto").exists() and kopio.tositteita == 1


def test_kaksi_kopiota_samalla_sekunnilla_ei_ylikirjoita(aineisto, monkeypatch):
    kiintea = datetime(2026, 10, 26, 19, 30, 0)

    class Aika(datetime):
        @classmethod
        def now(cls, tz=None):
            return kiintea

    monkeypatch.setattr(varmuuskopio, "datetime", Aika)
    eka, toka = varmuuskopio.ota(), varmuuskopio.ota()
    assert eka.kansio != toka.kansio and toka.kansio.name.endswith("-2")
    assert len(varmuuskopio.listaa()) == 2


def test_lista_uusin_ensin_ja_ohittaa_rikkinaiset(aineisto):
    eka = varmuuskopio.ota()
    _tosite(aineisto, "20.00")
    toka = varmuuskopio.ota()
    (varmuuskopio_polku() / "roska").mkdir()
    (varmuuskopio_polku() / ".kesken-x").mkdir()
    rikki = varmuuskopio_polku() / "rikki"
    rikki.mkdir()
    (rikki / "sisalto.json").write_text("{ei jsonia")
    kopiot = varmuuskopio.listaa()
    assert [k.kansio for k in kopiot] == sorted([eka.kansio, toka.kansio], reverse=True)
    assert varmuuskopio.viimeisin().tositteita == 2


def test_epaonnistunut_kopio_ei_jaa_valmiiksi(aineisto, monkeypatch):
    def rikki(*args, **kwargs):
        raise OSError("levy täynnä")

    monkeypatch.setattr(varmuuskopio.shutil, "copytree", rikki)
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="iCloud"):
        varmuuskopio.ota()
    assert varmuuskopio.listaa() == []
    assert list(varmuuskopio_polku().iterdir()) == []


def test_puuttuva_tietokanta(monkeypatch, tmp_path):
    monkeypatch.setenv("KIRJANPITO_DB", str(tmp_path / "eiole.db"))
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="Tietokantaa ei löydy"):
        varmuuskopio.ota()


def test_tarkistus_huomaa_muutoksen(aineisto):
    kopio = varmuuskopio.ota()
    (kopio.kansio / "Arkisto" / "2026" / "2026-001_kuitti.jpg").write_bytes(b"muutettu")
    (kopio.kansio / "ylimaarainen.txt").write_text("x")
    viat = varmuuskopio.tarkista(kopio.kansio)
    assert any("2026-001_kuitti.jpg" in v for v in viat) and any("ylimaarainen" in v for v in viat)


def test_palautus_siirtaa_nykyisen_talteen(aineisto):
    kopio = varmuuskopio.ota()
    # Kopion jälkeen tietokantaan tulee uusi tosite ja arkistoon uusi tiedosto.
    _tosite(aineisto, "30.00")
    aineisto.close()
    (arkisto_polku() / "uusi.jpg").write_bytes(b"uusi")
    tulos = varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    talteen = tulos.tietokanta_talteen
    assert talteen.exists() and "ennen-palautusta" in talteen.name
    assert (tulos.arkisto_talteen / "uusi.jpg").exists()
    palautettu = sqlite3.connect(tietokanta_polku())
    assert palautettu.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 1
    palautettu.close()
    assert not (arkisto_polku() / "uusi.jpg").exists()
    vanhat = [
        p for p in arkisto_polku().parent.iterdir() if "ennen-palautusta" in p.name and p.is_dir()
    ]
    assert len(vanhat) == 1 and (vanhat[0] / "uusi.jpg").exists()


def test_vioittunutta_kopiota_ei_palauteta(aineisto):
    kopio = varmuuskopio.ota()
    (kopio.kansio / "kirjanpito.db").write_bytes(b"rikki")
    alkuperainen = tietokanta_polku().read_bytes()
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="vioittunut"):
        varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert tietokanta_polku().read_bytes() == alkuperainen


# --- Etusivu ja komento --------------------------------------------------------------------


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app)


def test_etusivu_muistuttaa_ilman_kopiota_ja_nappi_ottaa_kopion(asiakas, aineisto):
    sivu = asiakas.get("/").text
    assert "Kirjanpidosta ei ole vielä varmuuskopiota" in sivu
    vastaus = asiakas.post("/varmuuskopio", follow_redirects=False)
    assert vastaus.status_code == 303 and vastaus.headers["location"].startswith("/?kopio=")
    sivu = asiakas.get(vastaus.headers["location"]).text
    assert "Varmuuskopioitu ja tarkistettu" in sivu
    assert "ei ole vielä varmuuskopiota" not in sivu and "Viimeisin" in sivu


def test_etusivu_muistuttaa_vanhasta_kopiosta(asiakas, aineisto, monkeypatch):
    vanha = datetime.now() - timedelta(days=8)

    class Aika(datetime):
        @classmethod
        def now(cls, tz=None):
            return vanha

    monkeypatch.setattr(varmuuskopio, "datetime", Aika)
    varmuuskopio.ota()
    monkeypatch.setattr(varmuuskopio, "datetime", datetime)
    assert "Viimeisin varmuuskopio on 8 päivän takaa" in asiakas.get("/").text


def test_etusivu_virhe(asiakas, aineisto, monkeypatch):
    def rikki():
        raise varmuuskopio.VarmuuskopioVirhe("ei onnistu")

    monkeypatch.setattr(varmuuskopio, "ota", rikki)
    vastaus = asiakas.post("/varmuuskopio", follow_redirects=False)
    assert vastaus.headers["location"] == "/?kopio=virhe"
    assert "Varmuuskopiota ei voitu ottaa" in asiakas.get("/?kopio=virhe").text


def test_komento(aineisto, capsys, monkeypatch):
    assert komento.main([]) == 0
    nimi = varmuuskopio.viimeisin().kansio.name
    assert komento.main(["lista"]) == 0 and nimi in capsys.readouterr().out
    assert komento.main(["tarkista", nimi]) == 0
    with pytest.raises(SystemExit):
        komento.main(["palauta", "../data", "--salli-menetys"])
    monkeypatch.setattr("builtins.input", lambda _: "ei")
    assert komento.main(["palauta", nimi, "--salli-menetys"]) == 1
    assert "Peruttu" in capsys.readouterr().out


def test_palautuksesta_kerrotaan_etusivulla(asiakas, aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    sivu = asiakas.get("/").text
    assert f"kopiosta <code>{kopio.nimi}</code>" in sivu and "ennen-palautusta" in sivu


def test_etusivu_kertoo_kopion_jalkeen_kirjatut(asiakas, aineisto):
    varmuuskopio.ota()
    _tosite(aineisto, "30.00")
    sivu = asiakas.get("/").text
    assert "Kopion jälkeen on kirjattu 1 tosite" in sivu
    assert "Arkisto (2 tiedostoa), vienti (1 tiedosto)" in sivu
    assert f"palauta {varmuuskopio.viimeisin().nimi}</code>" in sivu


def test_palautus_ei_havita_uudempia_ilman_lupaa(aineisto, capsys):
    kopio = varmuuskopio.ota()
    _tosite(aineisto, "30.00")
    tietokanta.lukitse_vuosi(aineisto, 2025)
    alkuperainen = tietokanta_polku().read_bytes()
    viat = varmuuskopio.erot(kopio.kansio)
    assert any("2026-002" in v for v in viat) and any("Lukitukset" in v for v in viat)
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="kopiossa ei ole"):
        varmuuskopio.palauta(kopio.kansio)
    assert komento.main(["palauta", kopio.nimi]) == 1
    assert "Palautusta ei tehty" in capsys.readouterr().out
    assert tietokanta_polku().read_bytes() == alkuperainen


def test_palautus_kieltaytyy_kun_sovellus_kaynnissa(aineisto, monkeypatch, capsys):
    kopio = varmuuskopio.ota()
    monkeypatch.setattr(komento, "_sovellus_kaynnissa", lambda *args: True)
    assert komento.main(["palauta", kopio.nimi]) == 1
    assert "Sovellus on käynnissä" in capsys.readouterr().out


def test_ds_store_ei_esta_palautusta(aineisto):
    kopio = varmuuskopio.ota()
    (kopio.kansio / ".DS_Store").write_bytes(b"finder")
    (kopio.kansio / "Arkisto" / ".DS_Store").write_bytes(b"finder")
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_saapuneet_mukana_kopiossa_mutta_palautus_ei_koske(aineisto):
    from app.asetukset import saapuneet_polku

    saapuneet_polku().mkdir(parents=True)
    (saapuneet_polku() / "kuitti.heic").write_bytes(b"kuitti")
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "Saapuneet" / "kuitti.heic").read_bytes() == b"kuitti"
    assert ("Saapuneet", 1) in kopio.kansiot
    (saapuneet_polku() / "uusi.heic").write_bytes(b"uusi")
    aineisto.close()
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert (saapuneet_polku() / "uusi.heic").exists()
