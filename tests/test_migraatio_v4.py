"""Migraatio skeemasta v3 versioon 4 (saapuneet-taulu): olemassa oleva data säilyy."""

import json
import sqlite3
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import saapuneet, tietokanta, tositteet
from app.main import app
from tests.apu import myynti, osto
from tests.apu_saapuneet import EHDOTUS, Valekutsu, kuva, vastaus
from tests.apu_saapuneet import tosite as _tosite
from tests.skeema_v2 import SKEEMA_V2

D = Decimal


def _tee_v3(polku):
    """Tekee tietokannan, jollainen skeema v3 oli: nykyinen skeema ilman saapuneet-taulua.

    Data syntyy sovelluksen omilla funktioilla (numeroidut, mitätöity, luonnos, liite), minkä
    jälkeen taulu pudotetaan ja versio palautetaan kolmoseksi."""
    y = tietokanta.yhdista(polku)
    ensimmainen = tositteet.tallenna_hyvaksyttyna(
        y, osto(), arkistoi=lambda vuosi, numero: f"{vuosi}/2026-03-10_{numero:03d}_Bauhaus.jpg"
    )
    tositteet.tallenna_hyvaksyttyna(y, myynti())
    kolmas = tositteet.tallenna_hyvaksyttyna(y, osto(pvm=date(2026, 3, 12), summa="9.06"))
    tositteet.mitatoi(y, kolmas, "Kirjattu kahdesti")
    tositteet.tallenna_hyvaksyttyna(
        y, osto(pvm=date(2025, 12, 20), summa="96.29", maksupvm=None, vastapuoli="Vanha Oy")
    )
    from tests.apu import luonnos

    luonnos(y)
    # Käyttäjän omat asetukset, jotka migraatio ei saa ylikirjoittaa.
    y.execute(
        "UPDATE asetukset SET arvo = ? WHERE avain = 'alv_kannat' AND vuosi = 2026",
        (json.dumps(["25.5", "13.5", "10", "0", "7"]),),
    )
    y.execute("INSERT INTO asetukset (avain, vuosi, arvo) VALUES ('oma_asetus', 0, '\"x\"')")
    yhteenveto = tositteet.yhteenveto(y, 2026)
    y.execute("DROP TABLE saapuneet")
    y.execute("PRAGMA user_version = 3")
    y.close()
    return ensimmainen, yhteenveto


@pytest.fixture
def v3(testitietokanta):
    ensimmainen, yhteenveto = _tee_v3(testitietokanta)
    return testitietokanta, ensimmainen, yhteenveto


def _taulut(y) -> set[str]:
    return {r[0] for r in y.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_v3_lahtotila_on_aidosti_vanha(v3):
    polku, _, _ = v3
    y = sqlite3.connect(polku)
    assert y.execute("PRAGMA user_version").fetchone()[0] == 3
    assert "saapuneet" not in _taulut(y)
    y.close()


def test_migraatio_lisaa_tyhjan_saapuneet_taulun_ja_nostaa_version(v3):
    y = tietokanta.yhdista(v3[0])
    assert tietokanta.SKEEMAN_VERSIO >= 4
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert y.execute("SELECT COUNT(*) FROM saapuneet").fetchone()[0] == 0
    y.close()


def test_migratoitu_saapuneet_vastaa_tuoretta(v3, tmp_path):
    migratoitu = tietokanta.yhdista(v3[0])
    tuore = tietokanta.yhdista(tmp_path / "tuore.db")

    def sarakkeet(y):
        return {
            r["name"]: (r["type"], r["notnull"], r["pk"])
            for r in y.execute("PRAGMA table_info(saapuneet)")
        }

    assert sarakkeet(migratoitu) == sarakkeet(tuore)
    assert set(sarakkeet(migratoitu)) >= {
        "tiedostonimi",
        "tarkiste",
        "tila",
        "ehdotus",
        "tosite_id",
    }
    sql = "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"
    assert [r[0] for r in migratoitu.execute(sql)] == [r[0] for r in tuore.execute(sql)]
    migratoitu.close()
    tuore.close()


def test_migraatio_sailyttaa_tositteet_numerot_rivit_ja_liitteen(v3):
    polku, ensimmainen, _ = v3
    y = tietokanta.yhdista(polku)
    kaikki = tositteet.listaa(y)
    assert sorted(t.numero for t in kaikki) == ["", "2025-001", "2026-001", "2026-002", "2026-003"]
    t1 = tositteet.hae(y, ensimmainen)
    assert t1.numero == "2026-001"
    assert t1.tiedosto == "2026/2026-03-10_001_Bauhaus.jpg"
    assert t1.summat.verollinen == D("45.90")
    assert [t.tila for t in kaikki if t.numero == "2026-003"] == ["mitätöity"]
    assert y.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert y.execute("PRAGMA foreign_key_check").fetchall() == []
    y.close()


def test_migraatio_sailyttaa_yhteenvedon_sentilleen(v3):
    polku, _, ennen = v3
    y = tietokanta.yhdista(polku)
    jalkeen = tositteet.yhteenveto(y, 2026)
    assert jalkeen == ennen
    assert jalkeen.alv_maksettava == jalkeen.myynnin_alv - jalkeen.vahennettava_alv
    y.close()


def test_migraatio_ei_ylikirjoita_kayttajan_asetuksia(v3):
    y = tietokanta.yhdista(v3[0])
    assert tietokanta.hae_asetus(y, "alv_kannat", 2026) == ["25.5", "13.5", "10", "0", "7"]
    assert tietokanta.hae_asetus(y, "oma_asetus") == "x"
    y.close()


def test_migraation_jalkeen_vanhat_suojaukset_toimivat(v3):
    y = tietokanta.yhdista(v3[0])
    with pytest.raises(sqlite3.IntegrityError, match="ei voi poistaa"):
        y.execute("DELETE FROM tositteet WHERE tositenumero = 1 AND vuosi = 2026")
    with pytest.raises(sqlite3.IntegrityError, match="ei voi muuttaa"):
        y.execute("UPDATE tositteet SET vastapuoli = 'X' WHERE tositenumero = 1 AND vuosi = 2026")
    y.close()


def test_saapuneet_taulun_rajoitteet_toimivat_migraation_jalkeen(v3):
    y = tietokanta.yhdista(v3[0])
    lisaa = "INSERT INTO saapuneet (tiedostonimi, tarkiste, tila, luotu_aika) VALUES (?, ?, ?, 'a')"
    y.execute(lisaa, ("a.jpg", "h1", "odottaa"))
    with pytest.raises(sqlite3.IntegrityError):  # tarkiste on yksilöllinen
        y.execute(lisaa, ("b.jpg", "h1", "odottaa"))
    with pytest.raises(sqlite3.IntegrityError):  # tila rajattu
        y.execute(lisaa, ("c.jpg", "h2", "keksitty"))
    with pytest.raises(sqlite3.IntegrityError):  # viiteavain tositteeseen
        y.execute("UPDATE saapuneet SET tosite_id = 9999 WHERE tarkiste = 'h1'")
    y.close()


def test_migraatio_on_idempotentti_eika_tyhjenna_saapuneita(v3):
    polku = v3[0]
    y = tietokanta.yhdista(polku)
    y.execute(
        "INSERT INTO saapuneet (tiedostonimi, tarkiste, tila, luotu_aika) "
        "VALUES ('a.jpg', 'h1', 'luettu', 'a')"
    )
    y.close()
    for _ in range(3):
        tietokanta.yhdista(polku).close()
    # Myös jos versio on jostain syystä jäänyt kolmoseksi, rivit säilyvät.
    raaka = sqlite3.connect(polku, isolation_level=None)
    raaka.execute("PRAGMA user_version = 3")
    raaka.close()
    y = tietokanta.yhdista(polku)
    assert y.execute("SELECT tiedostonimi, tila FROM saapuneet").fetchall()[0][:] == (
        "a.jpg",
        "luettu",
    )
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    y.close()


def test_numerointi_jatkuu_aukottomasti_kuitin_hyvaksynnasta(v3):
    polku = v3[0]
    kuva()
    y = tietokanta.yhdista(polku)
    saapuneet.synkronoi(y)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS)))
    [s] = saapuneet.synkronoi(y).kesken
    tosite_id = saapuneet.hyvaksy(y, s.id, _tosite(pvm=date(2026, 10, 20)))
    # Vanhassa sarjassa oli 001-003 (yksi mitätöity): seuraava on 004, ei 001 eikä 003.
    assert tositteet.hae(y, tosite_id).numero == "2026-004"
    numerot = [
        r[0]
        for r in y.execute(
            "SELECT tositenumero FROM tositteet WHERE vuosi = 2026 ORDER BY tositenumero"
        )
    ]
    assert numerot == [1, 2, 3, 4]
    y.close()


def test_sovellus_toimii_v3_tietokannalla_migraation_jalkeen(v3, monkeypatch):
    monkeypatch.setattr(saapuneet, "kaynnista_taustaluenta", lambda: None)
    asiakas = TestClient(app)
    assert asiakas.get("/").status_code == 200
    assert asiakas.get("/saapuneet").status_code == 200
    assert "Ei uusia kuitteja" in asiakas.get("/saapuneet").text
    assert asiakas.get("/tositteet/1").status_code == 200
    assert asiakas.get("/saapuneet/1").status_code == 404


def test_v2_siirtyy_suoraan_versioon_4(testitietokanta):
    raaka = sqlite3.connect(testitietokanta, isolation_level=None)
    raaka.executescript(SKEEMA_V2)
    raaka.execute("PRAGMA user_version = 2")
    raaka.close()
    y = tietokanta.yhdista(testitietokanta)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert "saapuneet" in _taulut(y)
    assert "korvaa_tosite_id" in {r["name"] for r in y.execute("PRAGMA table_info(tositteet)")}
    y.close()


def test_keskeytynyt_migraatio_toipuu(v3):
    """Taulu ehdittiin luoda, mutta versio jäi 3: seuraava avaus ei kaadu eikä katoa dataa."""
    polku = v3[0]
    raaka = sqlite3.connect(polku, isolation_level=None)
    raaka.executescript(
        """CREATE TABLE saapuneet (id INTEGER PRIMARY KEY, tiedostonimi TEXT NOT NULL,
           tarkiste TEXT NOT NULL UNIQUE, tila TEXT NOT NULL, ehdotus TEXT, virhe TEXT,
           malli TEXT, syote_tokenit INTEGER, tuloste_tokenit INTEGER, tosite_id INTEGER,
           arkistopolku TEXT, luotu_aika TEXT NOT NULL, luettu_aika TEXT, kasitelty_aika TEXT);"""
    )
    raaka.close()
    y = tietokanta.yhdista(polku)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert y.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 5
    y.close()
