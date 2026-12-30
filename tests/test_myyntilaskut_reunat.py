"""Vaihe 3 (myyntilaskut): reunatapaukset.

Kattaa migraation v4 → v5 olemassa olevalla datalla, hyvityslaskun vaikutuksen
maksuperusteiseen yhteenvetoon, laskunumeron yksilöllisyyden, avoimet myyntilaskut,
lisaa_tiedosto-funktion reunat sekä lomakkeen eräpäivä- ja tyyppikäsittelyn.

Vain väliaikaisia tietokantoja ja kansioita (conftest). Oikeaa Claude API:a ei kutsuta.
"""

import errno
import os
import re
import sqlite3
import threading
import unicodedata
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from app import saapuneet, tietokanta, tositteet
from app.asetukset import saapuneet_polku
from app.main import _lue_lomake, app
from app.tositteet import TositeVirhe
from tests.apu import luonnos, myynti, osto
from tests.apu_saapuneet import Valekutsu, vastaus
from tests.skeema_v2 import SKEEMA_V2

D = Decimal


# =========================================================================================
# Migraatio v4 → v5
# =========================================================================================


def _v4_skeema() -> str:
    """Skeema sellaisena kuin se oli ennen vaihetta 3 (commit 27a77de): nykyinen skeema ilman
    erapaiva- ja hyvitettava_laskunumero-sarakkeita ja ilman niitä liipaisimessa."""
    sql = tietokanta.SKEEMA
    sql = sql.replace("    erapaiva TEXT,\n    hyvitettava_laskunumero TEXT,\n", "")
    sql = sql.replace(
        "laskunumero, erapaiva,\n    hyvitettava_laskunumero, tiedosto", "laskunumero, tiedosto"
    )
    assert "erapaiva" not in sql and "hyvitettava" not in sql
    return sql


def _rivi_sql(y, tosite_id, veroton, alv_pros, alv_euro, verollinen, osuus=100):
    y.execute(
        """INSERT INTO tosite_rivit (tosite_id, kuvaus, veroton, alv_prosentti, alv_euro,
               verollinen, liiketoiminta_osuus) VALUES (?, '', ?, ?, ?, ?, ?)""",
        (tosite_id, veroton, alv_pros, alv_euro, verollinen, osuus),
    )


def _tosite_sql(
    y,
    *,
    pvm,
    tyyppi,
    vastapuoli,
    kululaji,
    rivi,
    maksupvm=None,
    laskunumero=None,
    tila="hyväksytty",
    numero=None,
):
    """Lisää tositteen suoraan v4-kantaan: luonnoksena, rivit, sitten haluttuun tilaan."""
    kursori = y.execute(
        """INSERT INTO tositteet (pvm, tyyppi, vastapuoli, kululaji, maksupvm, laskunumero,
               lahde, tila, luotu_aika) VALUES (?, ?, ?, ?, ?, ?, 'käsin', 'luonnos', '2026-03-01T10:00:00')""",
        (pvm, tyyppi, vastapuoli, kululaji, maksupvm, laskunumero),
    )
    tosite_id = kursori.lastrowid
    _rivi_sql(y, tosite_id, *rivi)
    if tila != "luonnos":
        y.execute(
            """UPDATE tositteet SET tila = 'hyväksytty', vuosi = ?, tositenumero = ?,
                   hyvaksytty_aika = '2026-03-01T10:05:00' WHERE id = ?""",
            (int(pvm[:4]), numero, tosite_id),
        )
    if tila == "mitätöity":
        y.execute(
            """UPDATE tositteet SET tila = 'mitätöity', mitatoity_aika = '2026-03-02T09:00:00',
                   mitatoinnin_syy = 'Väärä asiakas' WHERE id = ?""",
            (tosite_id,),
        )
    return tosite_id


def _tee_v4(polku) -> dict[str, int]:
    """Aito v4-tietokanta: vanha skeema, sovelluksen vanhan version tallentamaa dataa."""
    y = sqlite3.connect(polku, isolation_level=None)
    y.execute("PRAGMA foreign_keys = ON")
    y.executescript(_v4_skeema())
    ids = {
        "osto": _tosite_sql(
            y,
            pvm="2026-03-10",
            tyyppi="osto",
            vastapuoli="Bauhaus",
            kululaji="Aine- ja tarvikeostot",
            maksupvm="2026-03-10",
            rivi=("36.57", "25.5", "9.33", "45.90"),
            numero=1,
        ),
        "myynti_maksettu": _tosite_sql(
            y,
            pvm="2026-03-01",
            tyyppi="myynti",
            vastapuoli="Malli Energia",
            kululaji="Myyntitulot",
            maksupvm="2026-03-15",
            laskunumero="900",
            rivi=("1000.00", "25.5", "255.00", "1255.00"),
            numero=2,
        ),
        "myynti_avoin": _tosite_sql(
            y,
            pvm="2026-03-02",
            tyyppi="myynti",
            vastapuoli="Asiakas Oy",
            kululaji="Myyntitulot",
            laskunumero="901",
            rivi=("200.00", "25.5", "51.00", "251.00"),
            numero=3,
        ),
        "myynti_mitatoity": _tosite_sql(
            y,
            pvm="2026-03-03",
            tyyppi="myynti",
            vastapuoli="Väärä Oy",
            kululaji="Myyntitulot",
            laskunumero="902",
            tila="mitätöity",
            rivi=("50.00", "25.5", "12.75", "62.75"),
            numero=4,
        ),
        "luonnos": _tosite_sql(
            y,
            pvm="2026-03-04",
            tyyppi="osto",
            vastapuoli="Luonnos Oy",
            kululaji="Muut kulut",
            tila="luonnos",
            rivi=("10.00", "0", "0.00", "10.00"),
        ),
    }
    # Käyttäjän oma asetus, jota migraatio ei saa ylikirjoittaa.
    y.execute(
        "INSERT INTO asetukset (avain, vuosi, arvo) VALUES ('alv_kannat', 2026, ?)",
        ('["25.5", "13.5", "10", "0", "7"]',),
    )
    y.execute("PRAGMA user_version = 4")
    y.close()
    return ids


@pytest.fixture
def v4(testitietokanta):
    return testitietokanta, _tee_v4(testitietokanta)


def _sarakkeet(y, taulu="tositteet") -> dict[str, tuple]:
    return {
        r["name"]: (r["type"], r["notnull"], r["dflt_value"], r["pk"])
        for r in y.execute(f"PRAGMA table_info({taulu})")
    }


def _liipaisimet(y) -> dict[str, str]:
    """Liipaisimen nimi → SQL ilman ylimääräisiä välilyöntejä."""
    return {
        r["name"]: re.sub(r"\s+", " ", r["sql"])
        for r in y.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
    }


def test_v4_lahtotila_on_aidosti_vanha(v4):
    polku, _ = v4
    y = sqlite3.connect(polku)
    y.row_factory = sqlite3.Row
    assert y.execute("PRAGMA user_version").fetchone()[0] == 4
    assert "erapaiva" not in _sarakkeet(y)
    assert "hyvitettava_laskunumero" not in _sarakkeet(y)
    assert "erapaiva" not in _liipaisimet(y)["tosite_lukittu"]
    y.close()


def test_migraatio_lisaa_sarakkeet_ja_nostaa_version(v4):
    y = tietokanta.yhdista(v4[0])
    sarakkeet = _sarakkeet(y)
    assert sarakkeet["erapaiva"][0] == "TEXT" and sarakkeet["erapaiva"][1] == 0
    assert sarakkeet["hyvitettava_laskunumero"][0] == "TEXT"
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    y.close()


def test_migraatio_sailyttaa_tositteet_numerot_ja_tilat(v4):
    polku, ids = v4
    y = tietokanta.yhdista(polku)
    kaikki = {t.id: t for t in tositteet.listaa(y)}
    assert {i: t.numero for i, t in kaikki.items()} == {
        ids["osto"]: "2026-001",
        ids["myynti_maksettu"]: "2026-002",
        ids["myynti_avoin"]: "2026-003",
        ids["myynti_mitatoity"]: "2026-004",
        ids["luonnos"]: "",
    }
    assert kaikki[ids["myynti_mitatoity"]].tila == "mitätöity"
    assert kaikki[ids["myynti_mitatoity"]].mitatoinnin_syy == "Väärä asiakas"
    assert kaikki[ids["luonnos"]].tila == "luonnos"
    # Vanhat tositteet eivät saa keksittyä eräpäivää eivätkä hyvitysviittausta.
    for t in kaikki.values():
        assert t.erapaiva is None
        assert t.hyvitettava_laskunumero == ""
    assert y.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert y.execute("PRAGMA foreign_key_check").fetchall() == []
    y.close()


def test_migraatio_sailyttaa_rivit_ja_summat(v4):
    polku, ids = v4
    y = tietokanta.yhdista(polku)
    myynti_ = tositteet.hae(y, ids["myynti_maksettu"])
    assert (myynti_.summat.veroton, myynti_.summat.alv, myynti_.summat.verollinen) == (
        D("1000.00"),
        D("255.00"),
        D("1255.00"),
    )
    assert tositteet.hae(y, ids["osto"]).summat.verollinen == D("45.90")
    y.close()


def test_migraatio_sailyttaa_yhteenvedon_sentilleen(v4):
    polku, _ = v4
    y = tietokanta.yhdista(polku)
    yv = tositteet.yhteenveto(y, 2026)
    # Maksettu myynti 900: tulo 1000,00, ALV 255,00. Osto: kulu 36,57, vähennettävä ALV 9,33.
    # Avoin 901 ja mitätöity 902 eivät ole mukana (maksuperuste).
    assert (yv.tulot, yv.myynnin_alv) == (D("1000.00"), D("255.00"))
    assert (yv.menot, yv.vahennettava_alv) == (D("36.57"), D("9.33"))
    assert yv.alv_maksettava == D("245.67")
    assert yv.maksamatta == 1
    y.close()


def test_migraatio_ei_ylikirjoita_kayttajan_asetuksia(v4):
    y = tietokanta.yhdista(v4[0])
    assert tietokanta.hae_asetus(y, "alv_kannat", 2026) == ["25.5", "13.5", "10", "0", "7"]
    y.close()


def test_migraation_jalkeen_liipaisin_estaa_erapaivan_muutoksen_vanhoilla_tositteilla(v4):
    polku, ids = v4
    y = tietokanta.yhdista(polku)
    # Vanha maksettu, vanha maksamaton ja vanha mitätöity: yksikään ei saa muuttua.
    for avain in ("myynti_maksettu", "myynti_avoin", "myynti_mitatoity", "osto"):
        with pytest.raises(sqlite3.IntegrityError, match="ei voi muuttaa"):
            y.execute("UPDATE tositteet SET erapaiva = '2026-12-31' WHERE id = ?", (ids[avain],))
        with pytest.raises(sqlite3.IntegrityError, match="ei voi muuttaa"):
            y.execute(
                "UPDATE tositteet SET hyvitettava_laskunumero = '1' WHERE id = ?", (ids[avain],)
            )
        # Vanhat suojaukset toimivat edelleen.
        with pytest.raises(sqlite3.IntegrityError):
            y.execute("UPDATE tositteet SET laskunumero = '1' WHERE id = ?", (ids[avain],))
    with pytest.raises(sqlite3.IntegrityError):
        y.execute("DELETE FROM tositteet WHERE id = ?", (ids["myynti_avoin"],))
    # Luonnoksen kenttiä saa muuttaa.
    y.execute("UPDATE tositteet SET erapaiva = '2026-12-31' WHERE id = ?", (ids["luonnos"],))
    y.close()


def test_pelkka_alter_ei_riittaisi_liipaisin_pitaa_luoda_uudelleen(v4):
    """Testin herkkyys: jos migraatio vain lisäisi sarakkeet, vanha liipaisin päästäisi
    erapaivan muutoksen läpi. Tämä todistaa, että edellinen testi todella mittaa liipaisinta."""
    polku, ids = v4
    raaka = sqlite3.connect(polku, isolation_level=None)
    raaka.execute("ALTER TABLE tositteet ADD COLUMN erapaiva TEXT")
    raaka.execute(
        "UPDATE tositteet SET erapaiva = '2026-12-31' WHERE id = ?", (ids["myynti_avoin"],)
    )
    raaka.close()


def test_migratoidun_liipaisimet_vastaavat_tuoretta(v4, tmp_path):
    migratoitu = tietokanta.yhdista(v4[0])
    tuore = tietokanta.yhdista(tmp_path / "tuore.db")
    assert _liipaisimet(migratoitu) == _liipaisimet(tuore)
    # Sarakkeiden järjestys eroaa (ALTER lisää loppuun), mutta tyypit ja rajoitteet eivät.
    assert _sarakkeet(migratoitu) == _sarakkeet(tuore)
    indeksit = "SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY name"
    assert [r[0] for r in migratoitu.execute(indeksit)] == [r[0] for r in tuore.execute(indeksit)]
    migratoitu.close()
    tuore.close()


def test_migraatio_on_idempotentti(v4):
    polku, ids = v4
    y = tietokanta.yhdista(polku)
    ensin = (_liipaisimet(y), _sarakkeet(y), tositteet.yhteenveto(y, 2026))
    y.close()
    y = tietokanta.yhdista(polku)
    assert (_liipaisimet(y), _sarakkeet(y), tositteet.yhteenveto(y, 2026)) == ensin
    assert y.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == len(ids)
    y.close()


def test_keskeytynyt_migraatio_toipuu(v4):
    """Kaatuminen kesken: erapaiva ehdittiin lisätä ja liipaisin pudottaa, versio jäi 4:ään."""
    polku, ids = v4
    raaka = sqlite3.connect(polku, isolation_level=None)
    raaka.execute("ALTER TABLE tositteet ADD COLUMN erapaiva TEXT")
    raaka.execute("DROP TRIGGER tosite_lukittu")
    raaka.close()
    y = tietokanta.yhdista(polku)
    assert "hyvitettava_laskunumero" in _sarakkeet(y)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    with pytest.raises(sqlite3.IntegrityError):
        y.execute(
            "UPDATE tositteet SET erapaiva = '2026-12-31' WHERE id = ?", (ids["myynti_avoin"],)
        )
    y.close()


def test_v2_siirtyy_suoraan_versioon_5_ja_liipaisin_kattaa_uudet_sarakkeet(testitietokanta):
    raaka = sqlite3.connect(testitietokanta, isolation_level=None)
    raaka.executescript(SKEEMA_V2)
    raaka.execute("PRAGMA user_version = 2")
    raaka.close()
    y = tietokanta.yhdista(testitietokanta)
    assert {"korvaa_tosite_id", "erapaiva", "hyvitettava_laskunumero"} <= set(_sarakkeet(y))
    tosite_id = tositteet.tallenna_hyvaksyttyna(y, myynti(maksupvm=None))
    with pytest.raises(sqlite3.IntegrityError):
        y.execute("UPDATE tositteet SET erapaiva = '2027-01-01' WHERE id = ?", (tosite_id,))
    y.close()


def test_migratoidulle_kannalle_voi_kirjata_myyntilaskun_ja_hyvityksen_vanhaan_laskuun(v4):
    polku, ids = v4
    y = tietokanta.yhdista(polku)
    uusi = tositteet.tallenna_hyvaksyttyna(
        y, myynti(maksupvm=None, laskunumero="903", erapaiva=date(2026, 4, 1))
    )
    assert tositteet.hae(y, uusi).numero == "2026-005"  # numerointi jatkuu vanhasta sarjasta
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        y, myynti(summa="-1255.00", laskunumero="904", hyvitettava_laskunumero="900", maksupvm=None)
    )
    assert tositteet.hae(y, hyvitys).hyvitettava_id == ids["myynti_maksettu"]
    vanha = tositteet.hae(y, ids["myynti_maksettu"])
    assert [h.id for h in vanha.hyvitykset] == [hyvitys]
    # Eräpäivällinen ensin; eräpäivättömät (vanha 901 ja hyvitys 904) päivän mukaan.
    avoimet = [t.laskunumero for t in tositteet.avoimet_myyntilaskut(y)]
    assert avoimet == ["903", "904", "901"]
    y.close()


def test_vanha_avoin_lasku_voidaan_merkita_maksetuksi_migraation_jalkeen(v4):
    polku, ids = v4
    y = tietokanta.yhdista(polku)
    vanha = tositteet.hae(y, ids["myynti_avoin"])
    assert vanha.myohassa_paivia(date(2030, 1, 1)) == 0  # ei eräpäivää → ei myöhässä
    tositteet.merkitse_maksetuksi(y, ids["myynti_avoin"], date(2026, 4, 1))
    assert tositteet.yhteenveto(y, 2026).tulot == D("1200.00")
    assert tositteet.yhteenveto(y, 2026).maksamatta == 0
    y.close()


def test_sovellus_avaa_migratoidun_kannan_sivut(v4):
    polku, ids = v4
    asiakas = TestClient(app)
    assert asiakas.get("/").status_code == 200
    assert "Lasku 901" in asiakas.get("/").text
    for avain in ("osto", "myynti_maksettu", "myynti_avoin", "myynti_mitatoity"):
        assert asiakas.get(f"/tositteet/{ids[avain]}").status_code == 200
    assert asiakas.get("/tositteet").status_code == 200
    assert (
        tietokanta.yhdista(polku).execute("PRAGMA user_version").fetchone()[0]
        == tietokanta.SKEEMAN_VERSIO
    )


# =========================================================================================
# Hyvityslasku ja maksuperusteinen yhteenveto
# =========================================================================================


def _yv(yhteys, vuosi):
    y = tositteet.yhteenveto(yhteys, vuosi)
    return y.tulot, y.myynnin_alv


def test_hyvitys_toisena_vuonna_vahentaa_vasta_maksuvuoden_lukuja(yhteys):
    """Alkuperäinen maksettu 2025, hyvitys maksettu 2026: 2025 ei muutu, 2026 on negatiivinen."""
    alkuperainen = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(pvm=date(2025, 12, 1), maksupvm=date(2025, 12, 20), laskunumero="2000"),
    )
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="-1255.00",
            pvm=date(2026, 1, 5),
            maksupvm=date(2026, 1, 10),
            laskunumero="2001",
            hyvitettava_laskunumero="2000",
        ),
    )
    assert _yv(yhteys, 2025) == (D("1000.00"), D("255.00"))
    assert _yv(yhteys, 2026) == (D("-1000.00"), D("-255.00"))
    assert _alv_maksettava(yhteys, 2026) == D("-255.00")
    # Vuosisarjat ovat erillisiä: hyvitys saa oman vuotensa numeron.
    assert tositteet.hae(yhteys, alkuperainen).numero == "2025-001"
    assert tositteet.hae(yhteys, hyvitys).numero == "2026-001"
    assert tositteet.hae(yhteys, hyvitys).hyvitettava_id == alkuperainen


def _alv_maksettava(yhteys, vuosi):
    return tositteet.yhteenveto(yhteys, vuosi).alv_maksettava


def test_hyvitys_vuodenvaihteen_yli_maksuvuosi_ratkaisee_eika_laskun_paiva(yhteys):
    """Lasku 2025, asiakas maksaa 2026 (hyvitys 2026): lasku kuuluu 2026 lukuihin, ei 2025."""
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(pvm=date(2025, 12, 28), maksupvm=date(2026, 1, 8), laskunumero="2002")
    )
    assert _yv(yhteys, 2025) == (0, 0)
    assert _yv(yhteys, 2026) == (D("1000.00"), D("255.00"))
    assert tositteet.yhteenveto(yhteys, 2025).maksamatta == 0


def test_hyvitys_samana_vuonna_nollaa_netto_sentilleen(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(summa="33.33", laskunumero="2010"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="-33.33", laskunumero="2011", hyvitettava_laskunumero="2010")
    )
    assert _yv(yhteys, 2026) == (D("0.00"), D("0.00"))


def test_osittainen_hyvitys_usealla_kannalla(yhteys):
    """Kaksirivinen lasku (25,5 % ja 10 %), hyvitys vain 10 %:n riville."""
    from app.alv import laske_rivi

    alkuperainen = myynti(laskunumero="2020")
    alkuperainen.rivit = [
        laske_rivi("Työ", D("1255.00"), D("25.5")),
        laske_rivi("Matkat", D("110.00"), D("10")),
    ]
    tositteet.tallenna_hyvaksyttyna(yhteys, alkuperainen)
    hyvitys = myynti(laskunumero="2021", hyvitettava_laskunumero="2020")
    hyvitys.rivit = [laske_rivi("Matkat", D("-110.00"), D("10"))]
    tositteet.tallenna_hyvaksyttyna(yhteys, hyvitys)
    assert _yv(yhteys, 2026) == (D("1000.00"), D("255.00"))


def test_maksamaton_hyvitys_ei_vaikuta_mihinkaan_vuoteen_mutta_nakyy_avoimissa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2030"))
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="-1255.00",
            maksupvm=None,
            laskunumero="2031",
            hyvitettava_laskunumero="2030",
            erapaiva=date(2026, 3, 10),
        ),
    )
    assert _yv(yhteys, 2026) == (D("1000.00"), D("255.00"))
    assert _yv(yhteys, 2027) == (0, 0)
    assert tositteet.yhteenveto(yhteys, 2026).maksamatta == 1
    avoin = tositteet.avoimet_myyntilaskut(yhteys)
    assert [t.id for t in avoin] == [hyvitys]
    assert avoin[0].on_hyvitys
    assert avoin[0].myohassa_paivia(date(2030, 1, 1)) == 0  # hyvitys ei ole myöhässä oleva saatava


def test_kaksi_hyvitysta_samalle_laskulle_listautuvat_paivan_mukaan(yhteys):
    alkuperainen = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2040"))
    toinen = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="-100.00",
            pvm=date(2026, 4, 2),
            maksupvm=date(2026, 4, 2),
            laskunumero="2042",
            hyvitettava_laskunumero="2040",
        ),
    )
    ensimmainen = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="-50.00",
            pvm=date(2026, 4, 1),
            maksupvm=date(2026, 4, 1),
            laskunumero="2041",
            hyvitettava_laskunumero="2040",
        ),
    )
    assert [h.id for h in tositteet.hae(yhteys, alkuperainen).hyvitykset] == [ensimmainen, toinen]
    # -50,00 ja -100,00 (25,5 %): veroton -39,84 ja -79,68, ALV -10,16 ja -20,32.
    assert _yv(yhteys, 2026) == (
        D("1000.00") - D("39.84") - D("79.68"),
        D("255.00") - D("10.16") - D("20.32"),
    )


def test_mitatoity_hyvitys_ei_nay_hyvityksina_eika_yhteenvedossa(yhteys):
    alkuperainen = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2050"))
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="-1255.00", laskunumero="2051", hyvitettava_laskunumero="2050")
    )
    tositteet.mitatoi(yhteys, hyvitys, "Hyvitys tehtiin väärälle asiakkaalle")
    assert tositteet.hae(yhteys, alkuperainen).hyvitykset == []
    assert _yv(yhteys, 2026) == (D("1000.00"), D("255.00"))


def test_hyvitys_mitatoityyn_alkuperaiseen_varoittaa(yhteys):
    alkuperainen = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2060"))
    tositteet.mitatoi(yhteys, alkuperainen, "Virhe")
    viestit = tositteet.huomautukset(
        myynti(summa="-10.00", laskunumero="2061", hyvitettava_laskunumero="2060"), yhteys
    )
    assert any("2060" in v and "ei löydy" in v for v in viestit)


def test_hyvitys_ohjautuu_korvaavaan_laskuun_kun_alkuperainen_on_mitatoity_ja_korvattu(yhteys):
    vanha = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2070", maksupvm=None))
    tositteet.mitatoi(yhteys, vanha, "Väärä eräpäivä")
    uusi = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            laskunumero="2070", maksupvm=None, erapaiva=date(2026, 4, 1), korvaa_tosite_id=vanha
        ),
    )
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-10.00", laskunumero="2071", hyvitettava_laskunumero="2070"),
    )
    assert tositteet.hae(yhteys, hyvitys).hyvitettava_id == uusi
    assert [h.id for h in tositteet.hae(yhteys, uusi).hyvitykset] == [hyvitys]


def test_mitatoity_lasku_ei_listaa_hyvitysta_jos_korvaaja_on_olemassa(yhteys):
    vanha = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2072", maksupvm=None))
    tositteet.mitatoi(yhteys, vanha, "Väärä eräpäivä")
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(laskunumero="2072", maksupvm=None, korvaa_tosite_id=vanha)
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="-10.00", laskunumero="2073", hyvitettava_laskunumero="2072")
    )
    assert tositteet.hae(yhteys, vanha).hyvitykset == []


def test_hyvitys_voi_kayttaa_alkuperaisen_laskun_vuoden_kantaa(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(pvm=date(2025, 12, 10), maksupvm=date(2025, 12, 20), kanta="14", laskunumero="2080"),
    )
    hyvitys = myynti(
        summa="-114.00",
        kanta="14",
        pvm=date(2026, 1, 15),
        maksupvm=None,
        laskunumero="2081",
        hyvitettava_laskunumero="2080",
    )
    assert tositteet.tarkista(yhteys, hyvitys) == {}


def _lasku_ja_hyvitys(yhteys, hyvitys_summa="-1255.00", lasku_summa="1255.00"):
    lasku = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa=lasku_summa, maksupvm=None, laskunumero="2090")
    )
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa=hyvitys_summa, maksupvm=None, laskunumero="2091", hyvitettava_laskunumero="2090"
        ),
    )
    return lasku, hyvitys


def test_kokonaan_hyvitetty_maksamaton_lasku_kuittaantuu_ilman_negatiivista_tuloa(yhteys):
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys)
    # Avoimissa vain lasku, nettosumma 0; hyvitystä ei näytetä erikseen.
    avoimet = tositteet.avoimet_myyntilaskut(yhteys)
    assert [t.id for t in avoimet] == [lasku]
    assert avoimet[0].avoin_summa == D("0.00")
    # Hyvitystä ei voi merkitä erikseen maksetuksi: se tekisi negatiivisen tulon.
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.merkitse_maksetuksi(yhteys, hyvitys, date(2026, 4, 1))
    assert "2090" in virhe.value.virheet["maksupvm"]
    assert tositteet.hae(yhteys, hyvitys).maksupvm is None
    # Laskun kuittaus merkitsee hyvityksen samalle päivälle.
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 4, 1))
    assert tositteet.hae(yhteys, hyvitys).maksupvm == date(2026, 4, 1)
    assert _yv(yhteys, 2026) == (D("0.00"), D("0.00"))
    assert tositteet.yhteenveto(yhteys, 2026).maksamatta == 0
    assert tositteet.avoimet_myyntilaskut(yhteys) == []


def test_osittain_hyvitetty_lasku_maksetaan_nettosummasta(yhteys):
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys, hyvitys_summa="-251.00")
    avoin = tositteet.avoimet_myyntilaskut(yhteys)[0]
    assert avoin.avoin_summa == D("1004.00")
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 4, 1))
    assert _yv(yhteys, 2026) == (D("800.00"), D("204.00"))  # 1000 - 200, 255 - 51
    assert tositteet.hae(yhteys, hyvitys).maksupvm == date(2026, 4, 1)


def test_useampi_hyvitys_kuitataan_yhdella_maksulla_mitatoity_ohitetaan(yhteys):
    lasku, ensimmainen = _lasku_ja_hyvitys(yhteys, hyvitys_summa="-251.00")
    toinen = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-251.00", maksupvm=None, laskunumero="2092", hyvitettava_laskunumero="2090"),
    )
    mitatoity = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-251.00", maksupvm=None, laskunumero="2093", hyvitettava_laskunumero="2090"),
    )
    tositteet.mitatoi(yhteys, mitatoity, "Kirjattu kahdesti")
    assert tositteet.avoimet_myyntilaskut(yhteys)[0].avoin_summa == D("753.00")
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 4, 1))
    assert tositteet.hae(yhteys, ensimmainen).maksupvm == date(2026, 4, 1)
    assert tositteet.hae(yhteys, toinen).maksupvm == date(2026, 4, 1)
    assert tositteet.hae(yhteys, mitatoity).maksupvm is None
    assert _yv(yhteys, 2026) == (D("600.00"), D("153.00"))


def test_kuittaus_lukitulle_vuodelle_ei_muuta_mitaan(yhteys):
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys)
    tietokanta.lukitse_vuosi(yhteys, 2026)
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 4, 1))
    assert tositteet.hae(yhteys, lasku).maksupvm is None
    assert tositteet.hae(yhteys, hyvitys).maksupvm is None


def test_kuittaus_ei_koske_jo_maksettua_laskua_eika_toista_kertaa(yhteys):
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys)
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 4, 1))
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 4, 2))
    assert tositteet.hae(yhteys, hyvitys).maksupvm == date(2026, 4, 1)


def test_hyvityksen_jalkeen_lisatty_hyvitys_maksetulle_laskulle_jaa_avoimeksi(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="2094"))  # maksettu 15.3.
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-100.00", maksupvm=None, laskunumero="2095", hyvitettava_laskunumero="2094"),
    )
    assert [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)] == [hyvitys]
    tositteet.merkitse_maksetuksi(yhteys, hyvitys, date(2026, 4, 1))  # raha palautettu asiakkaalle
    assert _yv(yhteys, 2026)[0] == D("1000.00") - D("79.68")


def test_taysin_hyvitetty_lasku_ei_ole_myohassa_mutta_osittain_hyvitetty_on(yhteys):
    _lasku_ja_hyvitys(yhteys)  # lasku 2090, jolla ei ole eräpäivää
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(maksupvm=None, laskunumero="2096", erapaiva=date(2026, 3, 10)),
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-100.00", maksupvm=None, laskunumero="2097", hyvitettava_laskunumero="2096"),
    )
    tositteet.tallenna_hyvaksyttyna(  # kokonaan hyvitetylle laskulle eräpäivä
        yhteys, myynti(maksupvm=None, laskunumero="2098", erapaiva=date(2026, 3, 10))
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-1255.00", maksupvm=None, laskunumero="2099", hyvitettava_laskunumero="2098"),
    )
    tanaan = date(2026, 4, 1)
    nahdyt = {
        t.laskunumero: t.myohassa_paivia(tanaan) for t in tositteet.avoimet_myyntilaskut(yhteys)
    }
    assert nahdyt["2096"] == 22
    assert nahdyt["2098"] == 0
    assert nahdyt["2090"] == 0


def test_hyvitys_joka_ylittaa_laskun_kuittaa_ja_jattaa_negatiivisen_tulon(yhteys):
    """Käyttäjä on vahvistanut varoituksen: nettona asiakkaalle palautetaan ylimääräinen osa."""
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys, lasku_summa="100.00", hyvitys_summa="-200.00")
    assert tositteet.avoimet_myyntilaskut(yhteys)[0].avoin_summa == D("-100.00")
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 4, 1))
    assert _yv(yhteys, 2026)[0] == D("79.68") - D("159.36")


def test_laskun_maksu_ei_kuittaa_hyvitysta_joka_on_paivatty_maksun_jalkeen(yhteys):
    lasku = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, laskunumero="2120"))
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="-100.00",
            pvm=date(2026, 3, 20),
            maksupvm=None,
            laskunumero="2121",
            hyvitettava_laskunumero="2120",
        ),
    )
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 3, 10))
    assert tositteet.hae(yhteys, hyvitys).maksupvm is None


def test_etusivu_kuittaus_nakyy_yhtena_rivina_nettosummalla(asiakas, yhteys):
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys, hyvitys_summa="-251.00")
    sivu = asiakas.get("/").text
    assert sivu.count("Lasku 2090") == 1
    assert "Hyvityslasku 2091 ·" not in sivu  # hyvitys näkyy laskun rivillä, ei omana rivinään
    assert "hyvitetty" in sivu and "Asiakas maksaa" in sivu
    vastaus_ = asiakas.post(
        f"/tositteet/{hyvitys}/maksettu",
        data={"maksupvm": "2026-04-01", "paluu": "etusivu"},
        follow_redirects=False,
    )
    assert vastaus_.status_code == 422
    assert "kuitataan" in vastaus_.text
    vastaus_ = asiakas.post(
        f"/tositteet/{lasku}/maksettu",
        data={"maksupvm": "2026-04-01", "paluu": "etusivu"},
        follow_redirects=False,
    )
    assert vastaus_.status_code == 303
    assert tositteet.hae(yhteys, hyvitys).maksupvm == date(2026, 4, 1)
    assert "Avoimet myyntilaskut" not in asiakas.get("/").text


def test_etusivu_taysin_hyvitetylle_laskulle_tarjotaan_kuittausta(asiakas, yhteys):
    _lasku_ja_hyvitys(yhteys)
    sivu = asiakas.get("/").text
    assert "Kuittaa hyvityksellä" in sivu
    assert "Myöhässä" not in sivu


def test_hyvitys_yli_alkuperaisen_summan_varoittaa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(summa="100.00", laskunumero="2100"))
    liikaa = myynti(summa="-100.01", laskunumero="2101", hyvitettava_laskunumero="2100")
    assert any("suuremmat" in v for v in tositteet.huomautukset(liikaa, yhteys))
    tasan = myynti(summa="-100.00", laskunumero="2101", hyvitettava_laskunumero="2100")
    assert tositteet.huomautukset(tasan, yhteys) == []


def test_hyvitysten_summa_lasketaan_yhteen_ja_mitatoidyt_ohitetaan(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(summa="100.00", laskunumero="2110"))
    ensimmainen = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="-60.00", laskunumero="2111", hyvitettava_laskunumero="2110")
    )
    toinen = myynti(summa="-40.01", laskunumero="2112", hyvitettava_laskunumero="2110")
    assert any("suuremmat" in v for v in tositteet.huomautukset(toinen, yhteys))
    tositteet.mitatoi(yhteys, ensimmainen, "Väärä summa")
    assert tositteet.huomautukset(toinen, yhteys) == []


# =========================================================================================
# Laskunumeron yksilöllisyys
# =========================================================================================


def test_hyvityslaskulla_ei_voi_olla_alkuperaisen_numeroa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="3000"))
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(
            yhteys, myynti(summa="-1255.00", laskunumero="3000", hyvitettava_laskunumero="3000")
        )
    assert "laskunumero" in virhe.value.virheet
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 1


def test_hyvityslaskulla_ei_voi_olla_toisen_hyvityksen_numeroa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="3010"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="-10.00", laskunumero="3011", hyvitettava_laskunumero="3010")
    )
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(
            yhteys, myynti(summa="-20.00", laskunumero="3011", hyvitettava_laskunumero="3010")
        )
    assert "laskunumero" in virhe.value.virheet


@pytest.mark.parametrize("toinen", ["3020 ", " 3020", "\t3020\n"])
def test_laskunumeron_valilyonnit_eivat_ohita_yksilollisyytta(yhteys, toinen):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="3020"))
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero=toinen))
    assert "laskunumero" in virhe.value.virheet


def test_laskunumero_on_yksilollinen_yli_vuosirajan(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(pvm=date(2025, 12, 10), maksupvm=date(2025, 12, 20), laskunumero="3030")
    )
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(yhteys, myynti(pvm=date(2026, 1, 10), laskunumero="3030"))
    assert (
        "3030" in virhe.value.virheet["laskunumero"]
        and "2025-001" in virhe.value.virheet["laskunumero"]
    )


def test_mitatoidyn_laskun_numeron_saa_kayttaa_uudelleen_mutta_vain_kerran(yhteys):
    vanha = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="3040"))
    tositteet.mitatoi(yhteys, vanha, "Väärä summa")
    uusi = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(laskunumero="3040", korvaa_tosite_id=vanha)
    )
    assert tositteet.hae(yhteys, uusi).numero == "2026-002"  # vanha numero ei vapaudu
    with pytest.raises(TositeVirhe):
        tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="3040"))


def test_ostolaskun_numero_ei_varaa_myyntilaskun_numeroa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(laskunumero="3050"))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="3050"))  # ei virhettä


def test_myyntilaskun_numero_ei_voi_olla_tyhja_valilyonneilla(yhteys):
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="   "))
    assert "laskunumero" in virhe.value.virheet


def test_luonnoksen_laskunumero_ei_kaada_tarkistusta(yhteys):
    luonnos(yhteys, myynti(laskunumero="3060", lahde="ai"))
    virheet = tositteet.tarkista(yhteys, myynti(laskunumero="3060"))
    assert "laskunumero" in virheet


# =========================================================================================
# Avoimet myyntilaskut
# =========================================================================================


def test_maksettu_lasku_poistuu_avoimista(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, erapaiva=date(2026, 3, 15)))
    b = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, erapaiva=date(2026, 3, 20)))
    assert [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)] == [a, b]
    tositteet.merkitse_maksetuksi(yhteys, a, date(2026, 3, 16))
    assert [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)] == [b]


def test_mitatoity_lasku_poistuu_avoimista_ja_korvaaja_tulee_tilalle(yhteys):
    vanha = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, laskunumero="4000"))
    tositteet.mitatoi(yhteys, vanha, "Väärä eräpäivä")
    assert tositteet.avoimet_myyntilaskut(yhteys) == []
    uusi = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, laskunumero="4000", korvaa_tosite_id=vanha)
    )
    assert [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)] == [uusi]


def test_maksettuna_mitatoity_lasku_ei_ole_avoin(yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    tositteet.mitatoi(yhteys, tosite_id, "Virhe")
    assert tositteet.avoimet_myyntilaskut(yhteys) == []


def test_luonnos_ja_muut_tyypit_eivat_ole_avoimia_myyntilaskuja(yhteys):
    luonnos(yhteys, myynti(maksupvm=None, lahde="ai"))
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None, erapaiva=date(2026, 3, 20)))
    assert tositteet.avoimet_myyntilaskut(yhteys) == []


def test_avoimien_jarjestys_samalla_erapaivalla_on_paivan_ja_id_n_mukainen(yhteys):
    erapaiva = date(2026, 4, 30)
    myohemmin_kirjattu = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, pvm=date(2026, 3, 5), erapaiva=erapaiva)
    )
    aiempi_pvm = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, pvm=date(2026, 3, 1), erapaiva=erapaiva)
    )
    samana_paivana = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, pvm=date(2026, 3, 5), erapaiva=erapaiva)
    )
    ilman_a = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, pvm=date(2026, 3, 9)))
    ilman_b = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None, pvm=date(2026, 3, 2)))
    assert [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)] == [
        aiempi_pvm,
        myohemmin_kirjattu,
        samana_paivana,
        ilman_b,
        ilman_a,
    ]


def test_lukitun_vuoden_maksamaton_lasku_on_avoin_ja_maksettavissa_myohempana_vuonna(yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(pvm=date(2025, 12, 15), maksupvm=None, laskunumero="4010")
    )
    tietokanta.lukitse_vuosi(yhteys, 2025)
    assert [t.id for t in tositteet.avoimet_myyntilaskut(yhteys)] == [tosite_id]
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, tosite_id, date(2025, 12, 31))
    tositteet.merkitse_maksetuksi(yhteys, tosite_id, date(2026, 1, 9))
    assert tositteet.avoimet_myyntilaskut(yhteys) == []
    assert _yv(yhteys, 2026) == (D("1000.00"), D("255.00"))
    assert _yv(yhteys, 2025) == (0, 0)


def test_myohassa_paivia_rajat(yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, erapaiva=date(2026, 3, 15))
    )
    t = tositteet.hae(yhteys, tosite_id)
    assert t.myohassa_paivia(date(2026, 3, 14)) == 0
    assert t.myohassa_paivia(date(2026, 3, 15)) == 0
    assert t.myohassa_paivia(date(2026, 3, 16)) == 1
    assert t.myohassa_paivia(date(2027, 3, 15)) == 365
    tositteet.mitatoi(yhteys, tosite_id, "Virhe")
    assert tositteet.hae(yhteys, tosite_id).myohassa_paivia(date(2030, 1, 1)) == 0


def test_erapaiva_rajat(yhteys):
    # Sama päivä kelpaa, edellinen päivä ei.
    assert "erapaiva" not in tositteet.tarkista(yhteys, myynti(erapaiva=date(2026, 3, 1)))
    assert "erapaiva" in tositteet.tarkista(yhteys, myynti(erapaiva=date(2026, 2, 28)))
    # Kaukana tulevaisuudessa kelpaa (maksuehto voi olla pitkä).
    assert "erapaiva" not in tositteet.tarkista(yhteys, myynti(erapaiva=date(9999, 12, 31)))


def test_korvaava_lasku_voi_vaihtaa_erapaivan(yhteys):
    vanha = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(maksupvm=None, laskunumero="4020", erapaiva=date(2026, 3, 15))
    )
    tositteet.mitatoi(yhteys, vanha, "Eräpäivä väärin")
    uusi = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            maksupvm=None, laskunumero="4020", erapaiva=date(2026, 4, 15), korvaa_tosite_id=vanha
        ),
    )
    assert tositteet.hae(yhteys, vanha).erapaiva == date(2026, 3, 15)  # mitätöity säilyttää omansa
    assert tositteet.hae(yhteys, uusi).erapaiva == date(2026, 4, 15)


# --- Etusivu ja maksettu-reitti -----------------------------------------------------------


@pytest.fixture
def asiakas(testitietokanta, monkeypatch):
    monkeypatch.setattr(saapuneet, "kaynnista_taustaluenta", lambda: None)
    return TestClient(app)


def test_etusivu_nayttaa_hyvityksen_ilman_myohassa_merkkia(asiakas, yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="-100.00",
            maksupvm=None,
            pvm=date(2026, 1, 2),
            erapaiva=date(2026, 1, 5),
            laskunumero="5000",
            hyvitettava_laskunumero="999",
        ),
    )
    sivu = asiakas.get("/").text
    assert "Hyvityslasku 5000" in sivu and "hyvittää laskun 999" in sivu
    assert "Myöhässä" not in sivu
    assert "Hyvitys palautettu" in sivu


def test_etusivu_ei_nayta_avoimia_kun_kaikki_maksettu(asiakas, yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    assert "Avoimet myyntilaskut" not in asiakas.get("/").text


@pytest.mark.parametrize(
    "paluu", ["https://evil.example/", "//evil.example", "", "ETUSIVU", "etusivu "]
)
def test_maksettu_paluu_ei_ohjaa_ulkopuolelle(asiakas, yhteys, paluu):
    tosite_id = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None))
    vastaus = asiakas.post(
        f"/tositteet/{tosite_id}/maksettu",
        data={"maksupvm": "2026-03-20", "paluu": paluu},
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    assert vastaus.headers["location"].startswith(("/tositteet/", "/?"))


@pytest.mark.parametrize("lasku", ["", "abc", "999999", "-1", "1; DROP TABLE tositteet", "9" * 40])
def test_etusivun_lasku_parametri_ei_kaada(asiakas, yhteys, lasku):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None))
    vastaus = asiakas.get("/", params={"ilmoitus": "maksettu", "lasku": lasku})
    assert vastaus.status_code == 200
    assert "merkitty maksetuksi" not in vastaus.text


def test_maksettu_reitti_virhetilanteet_eivat_ohjaa_etusivulle(asiakas, yhteys):
    maksettu = tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    mitatoity = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None))
    tositteet.mitatoi(yhteys, mitatoity, "Virhe")
    for tosite_id in (maksettu, mitatoity):
        vastaus = asiakas.post(
            f"/tositteet/{tosite_id}/maksettu",
            data={"maksupvm": "2026-03-20", "paluu": "etusivu"},
            follow_redirects=False,
        )
        assert vastaus.status_code == 422
    avoin = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None))
    for huono in ("2999-01-01", "ei-pvm", ""):
        vastaus = asiakas.post(
            f"/tositteet/{avoin}/maksettu",
            data={"maksupvm": huono, "paluu": "etusivu"},
            follow_redirects=False,
        )
        assert vastaus.status_code == 422
    assert tositteet.hae(yhteys, avoin).maksupvm is None


# =========================================================================================
# lisaa_tiedosto
# =========================================================================================


def _sisalto(i: int) -> bytes:
    return b"%PDF-1.4 sisalto-" + str(i).zfill(3).encode()


def _saapuneet_tiedostot() -> list[str]:
    kansio = saapuneet_polku()
    return sorted(p.name for p in kansio.iterdir()) if kansio.exists() else []


@pytest.mark.parametrize(
    "nimi",
    [
        "../../ulos.pdf",
        "..\\..\\ulos.pdf",
        "/etc/ulos.pdf",
        "C:\\Windows\\ulos.pdf",
        "a/b/../../ulos.pdf",
        "....//....//ulos.pdf",
        "%2e%2e/ulos.pdf",
        "~/ulos.pdf",
        "kansio/",  # ei tiedostonimeä
    ],
)
def test_polkuhyokkays_paatyy_saapuneet_kansioon_tai_hylataan(tmp_path, nimi):
    try:
        polku = saapuneet.lisaa_tiedosto(nimi, b"%PDF-1.4 x")
    except TositeVirhe:
        polku = None
    if polku is not None:
        assert polku.parent == saapuneet_polku()
        assert polku.name.endswith(".pdf") and not polku.name.startswith(".")
    # Mitään ei saa syntyä Saapuneet-kansion ulkopuolelle.
    ulkona = [
        p
        for p in tmp_path.rglob("*")
        if p.is_file() and saapuneet_polku() not in p.parents and p.name != "testi.db"
    ]
    assert ulkona == []


def test_polkuhyokkays_oikean_hakemiston_ulkopuolelle_ei_kirjoita(tmp_path):
    kohde = tmp_path / "ulos.pdf"
    saapuneet.lisaa_tiedosto(f"../{kohde.name}", b"%PDF-1.4 x")
    assert not kohde.exists()
    assert (saapuneet_polku() / "ulos.pdf").is_file()


def test_polkuhyokkays_symbolinen_linkki_saapuneissa_ei_ylikirjoita_kohdetta(tmp_path):
    saapuneet_polku().mkdir(parents=True)
    salainen = tmp_path / "salainen.pdf"
    salainen.write_bytes(b"%PDF-ALKUPERAINEN")
    (saapuneet_polku() / "lasku.pdf").symlink_to(salainen)
    saapuneet.lisaa_tiedosto("lasku.pdf", b"%PDF-UUSI")
    assert salainen.read_bytes() == b"%PDF-ALKUPERAINEN"
    assert (saapuneet_polku() / "lasku-2.pdf").read_bytes() == b"%PDF-UUSI"


def test_rikkinainen_symlink_samalla_nimella_ei_jumita_eika_ylikirjoita_kohdetta(
    tmp_path, monkeypatch
):
    saapuneet_polku().mkdir(parents=True)
    kohde = tmp_path / "ei-ole-viela.pdf"
    (saapuneet_polku() / "lasku.pdf").symlink_to(kohde)
    oikea_link = os.link
    kutsut = []

    def vartioitu(lahde, maali, *args, **kwargs):
        kutsut.append(maali)
        if len(kutsut) > 100:
            raise RuntimeError("ääretön silmukka: sama nimi yritetään uudelleen")
        return oikea_link(lahde, maali, *args, **kwargs)

    monkeypatch.setattr(os, "link", vartioitu)
    saapuneet.lisaa_tiedosto("lasku.pdf", b"%PDF-UUSI")
    assert not kohde.exists()


@pytest.mark.parametrize(
    ("nimi", "odotettu"),
    [
        (".hidden.pdf", "hidden.pdf"),
        ("..pdf", None),
        (".pdf", None),
        ("...", None),
        (".DS_Store.pdf", "DS_Store.pdf"),
        (".lataus-1.pdf", "lataus-1.pdf"),
        ("-lasku.pdf", "lasku.pdf"),
        ("_lasku_.pdf", "lasku.pdf"),
    ],
)
def test_piste_alkuiset_nimet_eivat_jaa_piilotiedostoksi(yhteys, nimi, odotettu):
    """Piilotiedosto ei näkyisi Saapuneissa (synkronoi ohittaa ".": kuitti katoaisi hiljaa)."""
    try:
        polku = saapuneet.lisaa_tiedosto(nimi, b"%PDF-1.4 x")
    except TositeVirhe:
        assert odotettu is None
        assert _saapuneet_tiedostot() == []
        return
    assert not polku.name.startswith(".")
    if odotettu is not None:
        assert polku.name == odotettu
    assert [s.tiedostonimi for s in saapuneet.synkronoi(yhteys).kesken] == [polku.name]


def test_pelkka_valimerkkinimi_saa_oletusnimen_ja_nakyy_saapuneissa(yhteys):
    polku = saapuneet.lisaa_tiedosto("!!!.pdf", b"%PDF-1.4 x")
    assert polku.name == "tosite.pdf"
    assert [s.tiedostonimi for s in saapuneet.synkronoi(yhteys).kesken] == ["tosite.pdf"]


def test_unicode_nimet_nfc_ja_nfd_ovat_sama_nimi(yhteys):
    nfc = unicodedata.normalize("NFC", "Käsittelymaksu äö.pdf")
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd
    ensimmainen = saapuneet.lisaa_tiedosto(nfd, b"%PDF-1.4 yksi")
    toinen = saapuneet.lisaa_tiedosto(nfc, b"%PDF-1.4 kaksi")
    assert (
        ensimmainen.name
        == unicodedata.normalize("NFC", ensimmainen.name)
        == "Käsittelymaksu-äö.pdf"
    )
    assert toinen.name == "Käsittelymaksu-äö-2.pdf"
    assert ensimmainen.read_bytes() == b"%PDF-1.4 yksi"
    assert toinen.read_bytes() == b"%PDF-1.4 kaksi"
    assert len(saapuneet.synkronoi(yhteys).kesken) == 2


@pytest.mark.parametrize(
    ("nimi", "odotettu"),
    [
        ("領収書.pdf", "領収書.pdf"),
        ("📄.pdf", "tosite.pdf"),
        ("Åke Öberg & Co.pdf", "Åke-Öberg-Co.pdf"),
        ("lasku\x00.pdf", "lasku.pdf"),
        ("lasku\n2.pdf", "lasku-2.pdf"),
    ],
)
def test_epatavalliset_merkit_nimessa(yhteys, nimi, odotettu):
    polku = saapuneet.lisaa_tiedosto(nimi, b"%PDF-1.4 x")
    assert polku.name == odotettu
    assert [s.tiedostonimi for s in saapuneet.synkronoi(yhteys).kesken] == [odotettu]


def test_hyvin_pitka_nimi_lyhenee_ja_toimii():
    polku = saapuneet.lisaa_tiedosto("a" * 300 + ".pdf", b"%PDF-1.4 x")
    assert len(polku.name) <= 255
    assert polku.is_file()


def test_sama_nimi_peräkkäin_numeroi_eika_ylikirjoita():
    polut = [
        saapuneet.lisaa_tiedosto("lasku.pdf", b"%PDF-1.4 " + str(i).encode()) for i in range(5)
    ]
    assert [p.name for p in polut] == [
        "lasku.pdf",
        "lasku-2.pdf",
        "lasku-3.pdf",
        "lasku-4.pdf",
        "lasku-5.pdf",
    ]
    assert [p.read_bytes() for p in polut] == [b"%PDF-1.4 " + str(i).encode() for i in range(5)]


def test_sama_nimi_samanaikaisesti_ei_hukkaa_yhtaan_tiedostoa():
    n = 24
    portti = threading.Barrier(n)
    tulokset: list = [None] * n

    def lisaa(i: int) -> None:
        portti.wait()
        try:
            tulokset[i] = saapuneet.lisaa_tiedosto("lasku.pdf", _sisalto(i))
        except BaseException as virhe:  # noqa: BLE001 - kerätään kaikki
            tulokset[i] = virhe

    saikeet = [threading.Thread(target=lisaa, args=(i,)) for i in range(n)]
    for s in saikeet:
        s.start()
    for s in saikeet:
        s.join()
    assert all(not isinstance(t, BaseException) for t in tulokset), tulokset
    assert len({t.name for t in tulokset}) == n  # jokaisella oma nimi
    sisallot = sorted(t.read_bytes() for t in tulokset)
    assert sisallot == sorted(_sisalto(i) for i in range(n))  # ei sekoittunutta sisältöä
    assert len(_saapuneet_tiedostot()) == n  # ei jäänyt .lataus-väliaikaistiedostoja


def test_sama_nimi_samanaikaisesti_saman_aikaleiman_kanssa(monkeypatch):
    """Pahin tapaus: kaikki säikeet saavat saman time_ns()-arvon (karkea kellon tarkkuus)."""
    monkeypatch.setattr(saapuneet.time, "time_ns", lambda: 1234567890)
    n = 12
    portti = threading.Barrier(n)
    tulokset: list = [None] * n

    def lisaa(i: int) -> None:
        portti.wait()
        try:
            tulokset[i] = saapuneet.lisaa_tiedosto("lasku.pdf", _sisalto(i))
        except BaseException as virhe:  # noqa: BLE001
            tulokset[i] = virhe

    saikeet = [threading.Thread(target=lisaa, args=(i,)) for i in range(n)]
    for s in saikeet:
        s.start()
    for s in saikeet:
        s.join()
    assert all(not isinstance(t, BaseException) for t in tulokset), tulokset
    sisallot = sorted(t.read_bytes() for t in tulokset)
    assert sisallot == sorted(_sisalto(i) for i in range(n))


def test_valiaikaistiedosto_siivotaan_kun_linkitys_epaonnistuu(monkeypatch):
    def rikki(*args, **kwargs):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", rikki)
    with pytest.raises(TositeVirhe, match="ei tallentunut"):
        saapuneet.lisaa_tiedosto("lasku.pdf", b"%PDF-1.4 x")
    assert _saapuneet_tiedostot() == []


@pytest.mark.xfail(
    reason="LÖYDÖS (Parannusehdotus): lisaa_tiedosto käyttää os.link-kutsua ilman varapolkua. "
    "Tiedostojärjestelmässä, joka ei tue kovia linkkejä (exFAT, SMB-jako, jotkin pilvikansiot), "
    "jokainen lisäys päättyy virheeseen 'Onko levy täynnä?', vaikka levy ei ole täynnä. "
    "saapuneet.py:447-455. Korjaus: kun os.link antaa muun kuin FileExistsError-virheen, "
    "käytä varapolkuna os.rename tai O_EXCL-avattua kohdetiedostoa.",
    strict=False,
    raises=TositeVirhe,
)
def test_lisays_toimii_vaikka_kovat_linkit_eivat_ole_tuettuja(monkeypatch):
    def ei_tueta(*args, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", ei_tueta)
    polku = saapuneet.lisaa_tiedosto("lasku.pdf", b"%PDF-1.4 x")
    assert polku.read_bytes() == b"%PDF-1.4 x"


@pytest.mark.parametrize(
    ("nimi", "data"),
    [
        ("IMG_0001.HEIC", b"\x00\x00\x00\x18ftypheic"),
        ("Kuva.JPG", b"\xff\xd8\xff\xe0"),
        ("Kuva.Jpeg", b"\xff\xd8\xff\xe0"),
        ("scan.PNG", b"\x89PNG\r\n\x1a\n"),
        ("IMG.HEIF", b"\x00\x00\x00\x18ftypheif"),
        ("Lasku.PDF", b"%PDF-1.7"),
        ("Lasku.Pdf", b"%PDF-1.7"),
    ],
)
def test_isot_kirjaimet_paatteessa_hyvaksytaan_ja_paate_normalisoidaan(yhteys, nimi, data):
    polku = saapuneet.lisaa_tiedosto(nimi, data)
    assert polku.suffix == polku.suffix.lower()
    assert polku.read_bytes() == data
    assert [s.tiedostonimi for s in saapuneet.synkronoi(yhteys).kesken] == [polku.name]


def test_heic_isoilla_kirjaimilla_menee_luentaan_kuvana():
    """Selaimesta lisätty .HEIC on oikea HEIC-kuva: luenta lukee sen kuvana."""
    from PIL import Image
    from pillow_heif import from_pillow

    from app import luenta
    from tests.apu_saapuneet import EHDOTUS

    kansio = saapuneet_polku().parent / "heic"
    kansio.mkdir(parents=True)
    heic = kansio / "IMG_0001.HEIC"
    from_pillow(Image.new("RGB", (200, 300), (180, 180, 180))).save(heic)
    polku = saapuneet.lisaa_tiedosto("IMG_0001.HEIC", heic.read_bytes())
    asiakas = Valekutsu(vastaus(EHDOTUS))
    luenta.lue(polku, [], ["25.5"], asiakas=asiakas)
    assert asiakas.pyynnot[0]["messages"][0]["content"][0]["type"] == "image"


@pytest.mark.parametrize(
    "nimi",
    ["lasku.PDF.exe", "lasku.pdf.html", "lasku", "lasku.", "lasku.pdf.", ".HEIC", "lasku.heic.txt"],
)
def test_vaarat_paatteet_hylataan(nimi):
    with pytest.raises(TositeVirhe) as virhe:
        saapuneet.lisaa_tiedosto(nimi, b"%PDF-1.4 x")
    assert "tiedosto" in virhe.value.virheet
    assert _saapuneet_tiedostot() == []


def test_pdf_paate_isoilla_kirjaimilla_vaatii_silti_pdf_sisallon():
    with pytest.raises(TositeVirhe, match="ei ole PDF"):
        saapuneet.lisaa_tiedosto("LASKU.PDF", b"<html>huijaus</html>")
    assert _saapuneet_tiedostot() == []


def test_tiedostokoon_raja_tasan_ja_yli(monkeypatch):
    monkeypatch.setattr(saapuneet, "SUURIN_TIEDOSTO", 1000)
    sisalto = b"%PDF-" + b"x" * 995
    assert len(sisalto) == 1000
    assert saapuneet.lisaa_tiedosto("tasan.pdf", sisalto).stat().st_size == 1000
    with pytest.raises(TositeVirhe, match="liian iso"):
        saapuneet.lisaa_tiedosto("yli.pdf", sisalto + b"x")
    assert _saapuneet_tiedostot() == ["tasan.pdf"]  # ylisuuresta ei jää edes väliaikaistiedostoa


def test_tiedostokoon_oikea_raja_25_mt():
    raja = saapuneet.SUURIN_TIEDOSTO
    assert raja == 25 * 1024 * 1024
    with pytest.raises(TositeVirhe, match="25 Mt"):
        saapuneet.lisaa_tiedosto("iso.pdf", b"%PDF-" + b"0" * (raja - 4))
    assert _saapuneet_tiedostot() == []
    polku = saapuneet.lisaa_tiedosto("sopiva.pdf", b"%PDF-" + b"0" * (raja - 5))
    assert polku.stat().st_size == raja


def test_lisaa_reitti_iso_tiedosto_hylataan_mutta_muut_tallentuvat(asiakas, monkeypatch):
    monkeypatch.setattr(saapuneet, "SUURIN_TIEDOSTO", 1000)
    vastaus_ = asiakas.post(
        "/saapuneet/lisaa",
        files=[
            ("tiedostot", ("hyva.pdf", b"%PDF-1.4 ok", "application/pdf")),
            ("tiedostot", ("iso.pdf", b"%PDF-" + b"x" * 5000, "application/pdf")),
            ("tiedostot", ("huono.docx", b"x", "application/octet-stream")),
        ],
        follow_redirects=False,
    )
    assert vastaus_.status_code == 422
    assert "iso.pdf on liian iso" in vastaus_.text
    assert "ei tueta" in vastaus_.text
    assert _saapuneet_tiedostot() == ["hyva.pdf"]


def test_lisaa_reitti_ilman_tiedostoa_ei_tallenna_mitaan(asiakas):
    for files in ([("tiedostot", ("", b"", "application/octet-stream"))], None):
        vastaus_ = asiakas.post("/saapuneet/lisaa", files=files, data={} if files is None else None)
        assert vastaus_.status_code == 422
    assert _saapuneet_tiedostot() == []


def test_lisaa_reitti_ilman_tiedostoa_nayttaa_selkean_virheen(asiakas):
    vastaus_ = asiakas.post(
        "/saapuneet/lisaa", files=[("tiedostot", ("", b"", "application/octet-stream"))]
    )
    assert "Valitse lisättävä tiedosto" in vastaus_.text


def test_lisaa_reitti_polkuhyokkays_ja_unicode(asiakas, yhteys):
    nfd = unicodedata.normalize("NFD", "Käsi.pdf")
    vastaus_ = asiakas.post(
        "/saapuneet/lisaa",
        files=[
            ("tiedostot", ("../../ulos.pdf", b"%PDF-1.4 a", "application/pdf")),
            ("tiedostot", (nfd, b"%PDF-1.4 b", "application/pdf")),
        ],
        follow_redirects=False,
    )
    assert vastaus_.status_code == 303
    assert _saapuneet_tiedostot() == ["Käsi.pdf", "ulos.pdf"]
    assert len(saapuneet.synkronoi(yhteys).kesken) == 2


# =========================================================================================
# Lomake: eräpäivä, hyvitettävä lasku ja tyypin vaihto
# =========================================================================================

MYYNTI_LOMAKE = {
    "tyyppi": "myynti",
    "pvm": "2026-03-01",
    "maksupvm": "",
    "vastapuoli": "Asiakas Oy",
    "kululaji": "Myyntitulot",
    "kuvaus": "",
    "laskunumero": "7000",
    "erapaiva": "2026-03-15",
    "hyvitettava": "",
    "loppusumma": "",
    "korvaa": "",
}


def _lomake(rivit=(("Työ", "1255,00", "25.5", "100"),), **kentat) -> FormData:
    osat = list((MYYNTI_LOMAKE | kentat).items())
    for kuvaus, summa, alv, osuus in rivit:
        osat += [
            ("rivi_kuvaus", kuvaus),
            ("rivi_summa", summa),
            ("rivi_alv", alv),
            ("rivi_osuus", osuus),
        ]
    return FormData(osat)


def test_lomake_kelvollinen_myynti_erapaivalla(yhteys):
    tulos = _lue_lomake(_lomake(), yhteys)
    assert tulos.virheet == {}
    assert tulos.tosite.erapaiva == date(2026, 3, 15)
    assert tulos.tosite.laskunumero == "7000"


@pytest.mark.parametrize(
    "erapaiva",
    [
        "15.3.2026",
        "2026-02-30",
        "2026-13-01",
        "huomenna",
        "0000-00-00",
        "2026-3-15x",
        "2026/03/15",
        "15 maaliskuuta",
        "1e3",
        "NaN",
        "\u0661\u0662\u0663",
        "<script>alert(1)</script>",
        "2026-03-15; DROP TABLE tositteet",
        "２０２６－０３－１５",
    ],
)
def test_lomake_virheellinen_erapaiva_on_kenttavirhe_eika_kaada(yhteys, erapaiva):
    tulos = _lue_lomake(_lomake(erapaiva=erapaiva), yhteys)
    assert tulos.virheet.get("erapaiva") == "Tarkista eräpäivä."
    assert tulos.tosite is not None  # muut kentät tarkistettiin silti
    assert tulos.tosite.erapaiva is None


def test_lomake_valilyonnit_erapaivan_ymparilla_siivotaan(yhteys):
    tulos = _lue_lomake(_lomake(erapaiva="  2026-03-15  "), yhteys)
    assert tulos.virheet == {}
    assert tulos.tosite.erapaiva == date(2026, 3, 15)


def test_lomake_pelkat_valilyonnit_erapaivana_on_tyhja(yhteys):
    tulos = _lue_lomake(_lomake(erapaiva="   "), yhteys)
    assert tulos.virheet == {}
    assert tulos.tosite.erapaiva is None


def test_lomake_erapaiva_ennen_laskun_paivaa(yhteys):
    tulos = _lue_lomake(_lomake(erapaiva="2026-02-28"), yhteys)
    assert "ennen laskun päivää" in tulos.virheet["erapaiva"]


def test_lomake_erapaivan_virhe_ja_toinen_kenttavirhe_nakyvat_yhdessa(yhteys):
    tulos = _lue_lomake(_lomake(erapaiva="huomenna", laskunumero="", vastapuoli=""), yhteys)
    assert set(tulos.virheet) >= {"erapaiva", "laskunumero", "vastapuoli"}


def test_lomake_virheellinen_pvm_ja_erapaiva_eivat_kaada(yhteys):
    tulos = _lue_lomake(_lomake(pvm="ei-pvm", erapaiva="2026-03-15"), yhteys)
    assert "pvm" in tulos.virheet
    assert tulos.tosite is None


def test_lomake_tyyppi_myynnista_ostoksi_pudottaa_myyntikentat(yhteys):
    tulos = _lue_lomake(
        _lomake(
            tyyppi="osto",
            kululaji="Aine- ja tarvikeostot",
            hyvitettava="1000",
            maksupvm="2026-03-01",
        ),
        yhteys,
    )
    assert tulos.virheet == {}
    assert tulos.tosite.erapaiva is None
    assert tulos.tosite.hyvitettava_laskunumero == ""
    assert tulos.tosite.laskunumero == ""


def test_lomake_ostolla_virheellinen_tai_aiempi_erapaiva_ei_ole_virhe(yhteys):
    """Piilotettu myyntikenttä voi jäädä lomakkeeseen tyyppiä vaihdettaessa: ei saa estää."""
    for erapaiva in ("huomenna", "2020-01-01"):
        tulos = _lue_lomake(
            _lomake(
                tyyppi="osto",
                kululaji="Aine- ja tarvikeostot",
                maksupvm="2026-03-01",
                erapaiva=erapaiva,
            ),
            yhteys,
        )
        assert tulos.virheet == {}, erapaiva
        assert tulos.tosite.erapaiva is None


def test_lomake_muulle_tyypille_myyntikentat_pudotetaan(yhteys):
    tulos = _lue_lomake(
        _lomake(
            tyyppi="muu",
            kululaji="Yksityisotto",
            maksupvm="2026-03-01",
            erapaiva="2026-03-20",
            hyvitettava="5",
        ),
        yhteys,
    )
    assert tulos.virheet == {}
    assert tulos.tosite.erapaiva is None and tulos.tosite.hyvitettava_laskunumero == ""


def test_lomake_myyntilaskun_kululaji_ostolla_on_virhe_tyypin_vaihdon_jalkeen(yhteys):
    tulos = _lue_lomake(
        _lomake(tyyppi="osto", maksupvm="2026-03-01"), yhteys
    )  # kululaji Myyntitulot
    assert "kululaji" in tulos.virheet


def test_lomake_hyvitettava_plusmerkkiselle_summalle_on_virhe(yhteys):
    tulos = _lue_lomake(_lomake(hyvitettava="6999"), yhteys)
    assert "hyvitettava" in tulos.virheet


def test_lomake_hyvitettava_miinusmerkkiselle_summalle_kelpaa(yhteys):
    tulos = _lue_lomake(
        _lomake(
            rivit=[("Hyvitys", "-1255,00", "25.5", "100")],
            hyvitettava="6999",
            loppusumma="-1255,00",
        ),
        yhteys,
    )
    assert tulos.virheet == {}
    assert tulos.tosite.hyvitettava_laskunumero == "6999"


# --- Lomake HTTP:n yli --------------------------------------------------------------------

POST_LOMAKE = {
    "tyyppi": "myynti",
    "pvm": "2026-03-01",
    "maksupvm": "",
    "vastapuoli": "Asiakas Oy",
    "kululaji": "Myyntitulot",
    "kuvaus": "",
    "laskunumero": "7100",
    "erapaiva": "2026-03-15",
    "hyvitettava": "",
    "loppusumma": "1255,00",
    "korvaa": "",
    "rivi_kuvaus": [""],
    "rivi_summa": ["1255,00"],
    "rivi_alv": ["25.5"],
    "rivi_osuus": ["100"],
}


def test_post_virheellinen_erapaiva_ei_tallenna_mitaan(asiakas, yhteys):
    vastaus_ = asiakas.post("/tositteet/uusi", data=POST_LOMAKE | {"erapaiva": "huomenna"})
    assert vastaus_.status_code == 422
    assert "Tarkista eräpäivä" in vastaus_.text
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0


def test_post_lomakkeen_arvot_escapataan_sivulla(asiakas):
    html = '"><script>alert(1)</script>'
    vastaus_ = asiakas.post(
        "/tositteet/uusi",
        data=POST_LOMAKE | {"erapaiva": html, "hyvitettava": html, "laskunumero": html},
    )
    assert vastaus_.status_code == 422
    assert "<script>alert(1)</script>" not in vastaus_.text


def test_post_myynti_tallentuu_erapaivalla_ja_avoimeksi(asiakas, yhteys):
    vastaus_ = asiakas.post("/tositteet/uusi", data=POST_LOMAKE, follow_redirects=False)
    assert vastaus_.status_code == 303
    avoimet = tositteet.avoimet_myyntilaskut(yhteys)
    assert [(t.laskunumero, t.erapaiva) for t in avoimet] == [("7100", date(2026, 3, 15))]
    assert "Eräpäivä" in asiakas.get(vastaus_.headers["location"]).text


def test_post_tyyppi_vaihtuu_myynnista_ostoksi_erapaiva_ei_tallennu(asiakas, yhteys):
    vastaus_ = asiakas.post(
        "/tositteet/uusi",
        data=POST_LOMAKE
        | {
            "tyyppi": "osto",
            "kululaji": "Aine- ja tarvikeostot",
            "maksupvm": "2026-03-01",
            "hyvitettava": "123",
        },
        follow_redirects=False,
    )
    assert vastaus_.status_code == 303, vastaus_.text
    rivi = yhteys.execute("SELECT * FROM tositteet").fetchone()
    assert rivi["tyyppi"] == "osto"
    assert rivi["erapaiva"] is None
    assert rivi["hyvitettava_laskunumero"] is None
    assert rivi["laskunumero"] is None
    assert tositteet.avoimet_myyntilaskut(yhteys) == []


def test_post_hyvitys_tuntemattomaan_laskuun_vaatii_vahvistuksen(asiakas, yhteys):
    data = POST_LOMAKE | {
        "rivi_summa": ["-100,00"],
        "loppusumma": "-100,00",
        "hyvitettava": "777",
        "erapaiva": "",
    }
    ensin = asiakas.post("/tositteet/uusi", data=data)
    assert ensin.status_code == 422
    assert "777" in ensin.text and "ei löydy kirjanpidosta" in ensin.text
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    sitten = asiakas.post(
        "/tositteet/uusi", data=data | {"tallenna_silti": "1"}, follow_redirects=False
    )
    assert sitten.status_code == 303
    tallennettu = tositteet.avoimet_myyntilaskut(yhteys)[0]
    assert tallennettu.hyvitettava_laskunumero == "777" and tallennettu.hyvitettava_id is None


def test_post_sama_laskunumero_kahdesti_toinen_hylataan(asiakas, yhteys):
    assert (
        asiakas.post("/tositteet/uusi", data=POST_LOMAKE, follow_redirects=False).status_code == 303
    )
    toinen = asiakas.post(
        "/tositteet/uusi", data=POST_LOMAKE | {"pvm": "2026-03-02", "tallenna_silti": "1"}
    )
    assert toinen.status_code == 422
    assert "7100" in toinen.text
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 1


def _luettu_myyntilasku(ehdotus_muutos=None) -> int:
    ehdotus = {
        "tyyppi": "myynti",
        "pvm": "2026-03-01",
        "vastapuoli": "Asiakas Oy",
        "y_tunnus": None,
        "laskunumero": "7200",
        "erapaiva": "2026-03-15",
        "hyvitettava_laskunumero": None,
        "kuvaus": "Työ",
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
    } | (ehdotus_muutos or {})
    saapuneet.lisaa_tiedosto("lasku.pdf", b"%PDF-1.4 testi")
    y = tietokanta.yhdista()
    saapuneet.synkronoi(y)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(ehdotus)))
    saapunut_id = saapuneet.synkronoi(y).kesken[0].id
    y.close()
    return saapunut_id


def test_hyvaksynta_tyyppi_vaihdetaan_myynnista_ostoksi_eraapaiva_pudotetaan(asiakas, yhteys):
    saapunut_id = _luettu_myyntilasku()
    lomake = POST_LOMAKE | {
        "tyyppi": "osto",
        "kululaji": "Aine- ja tarvikeostot",
        "maksupvm": "2026-03-01",
        "laskunumero": "7200",
        "tallenna_silti": "1",
    }
    vastaus_ = asiakas.post(
        f"/saapuneet/{saapunut_id}/hyvaksy", data=lomake, follow_redirects=False
    )
    assert vastaus_.status_code == 303, vastaus_.text
    rivi = yhteys.execute("SELECT * FROM tositteet").fetchone()
    assert (rivi["tyyppi"], rivi["erapaiva"], rivi["hyvitettava_laskunumero"]) == (
        "osto",
        None,
        None,
    )
    assert rivi["lahde"] == "ai"


def test_hyvaksynta_osto_ehdotuksella_on_erapaiva_lomakkeessa_mutta_ei_tallennu(asiakas, yhteys):
    """AI lukee ostolaskun eräpäivän: se näytetään, mutta ostolle sitä ei tallenneta."""
    saapunut_id = _luettu_myyntilasku({"tyyppi": "osto", "laskunumero": None})
    sivu = asiakas.get(f"/saapuneet/{saapunut_id}").text
    assert "2026-03-15" in sivu
    lomake = POST_LOMAKE | {
        "tyyppi": "osto",
        "kululaji": "Aine- ja tarvikeostot",
        "maksupvm": "2026-03-01",
        "laskunumero": "",
        "tallenna_silti": "1",
    }
    assert (
        asiakas.post(
            f"/saapuneet/{saapunut_id}/hyvaksy", data=lomake, follow_redirects=False
        ).status_code
        == 303
    )
    assert yhteys.execute("SELECT erapaiva FROM tositteet").fetchone()["erapaiva"] is None


def test_hyvaksynta_virheellinen_erapaiva_pitaa_kuitin_kesken(asiakas, yhteys):
    saapunut_id = _luettu_myyntilasku()
    vastaus_ = asiakas.post(
        f"/saapuneet/{saapunut_id}/hyvaksy",
        data=POST_LOMAKE | {"erapaiva": "15.3.2026", "laskunumero": "7200"},
    )
    assert vastaus_.status_code == 422
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    assert (
        asiakas.get(f"/saapuneet/{saapunut_id}").status_code == 200
    )  # kuitti on yhä käsiteltävissä
    assert (saapuneet_polku() / "lasku.pdf").is_file()


# --- Luenta: eräpäivä -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "erapaiva", ["15.10.2026", "2026-02-30", "", "huomenna", 20261015, 1.5, [], {}]
)
def test_luenta_normalisoi_virheellisen_erapaivan_ilman_kaatumista(erapaiva):
    from app import luenta
    from tests.test_myyntilaskut import MYYNTILASKU

    tulos = luenta.normalisoi(MYYNTILASKU | {"erapaiva": erapaiva})
    assert tulos["erapaiva"] is None


def test_luenta_normalisoi_sailyttaa_kelvollisen_erapaivan():
    from app import luenta
    from tests.test_myyntilaskut import MYYNTILASKU

    assert luenta.normalisoi(MYYNTILASKU | {"erapaiva": "2026-10-15"})["erapaiva"] == "2026-10-15"
