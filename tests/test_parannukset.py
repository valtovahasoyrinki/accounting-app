"""Viimeisimmän päivityksen testit: vuoden lukitus, korvaava tosite, huomautukset, kululajien
täydennys, etusivun vuosivalinta, osuus %:n pakotus, listan päivämäärät ja migraatio v2 → v3.

Testit käyttävät vain menneitä päiviä. Lukittava vuosi on 2025 (päättynyt)."""

import re
import sqlite3
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from app import tietokanta, tositteet
from app.main import _lue_lomake, app, pohjat
from tests.apu import luonnos, myynti, osto
from tests.skeema_v2 import SKEEMA_V2

D = Decimal
SQL_VIRHE = sqlite3.IntegrityError

OSTO = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "maksupvm": "2026-10-20",
    "vastapuoli": "Bauhaus",
    "kululaji": "Aine- ja tarvikeostot",
    "kuvaus": "",
    "laskunumero": "",
    "loppusumma": "",
    "rivi_kuvaus": ["Ruuvit"],
    "rivi_summa": ["45,90"],
    "rivi_alv": ["25.5"],
    "rivi_osuus": ["100"],
}


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app)


def _lomake(**kentat):
    """Lomakedata _lue_lomake-funktiolle (yksi rivi, kentät ylikirjoitettavissa)."""
    data = OSTO | kentat
    osat = []
    for avain, arvo in data.items():
        if isinstance(arvo, list):
            osat += [(avain, a) for a in arvo]
        else:
            osat.append((avain, arvo))
    return FormData(osat)


def _kirjaa(yhteys, tosite) -> int:
    return tositteet.tallenna_hyvaksyttyna(yhteys, tosite)


def _mitatoi(yhteys, tosite_id, syy="Virhe") -> None:
    tositteet.mitatoi(yhteys, tosite_id, syy)


def _numero(yhteys, tosite_id) -> str:
    return tositteet.hae(yhteys, tosite_id).numero


# =========================================================================================
# Vuoden lukitus: tietokanta ja tositteet-moduuli
# =========================================================================================


def test_lukittuja_vuosia_ei_oletuksena(yhteys):
    assert tietokanta.lukitut_vuodet(yhteys) == set()


def test_lukitse_vuosi_on_idempotentti_ja_sailyy_uudelleenavauksessa(yhteys, testitietokanta):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    tietokanta.lukitse_vuosi(yhteys, 2025)
    tietokanta.lukitse_vuosi(yhteys, 2024)
    assert tietokanta.lukitut_vuodet(yhteys) == {2024, 2025}
    y2 = tietokanta.yhdista(testitietokanta)
    assert tietokanta.lukitut_vuodet(y2) == {2024, 2025}
    y2.close()


def test_lukitus_sailyy_oletusasetusten_lisayksessa(yhteys, testitietokanta):
    """alusta() lisää puuttuvat oletukset INSERT OR IGNORE:lla: lukitus ei saa nollautua."""
    tietokanta.lukitse_vuosi(yhteys, 2025)
    yhteys.execute("PRAGMA user_version = 0")
    y2 = tietokanta.yhdista(testitietokanta)
    assert tietokanta.lukitut_vuodet(y2) == {2025}
    y2.close()


def test_maksamaton_tosite_kirjataan_vaikka_tositepaiva_on_lukitulla_vuodella(yhteys):
    """Maksuperuste: maksamaton tosite ei kuulu minkään vuoden lukuihin."""
    tietokanta.lukitse_vuosi(yhteys, 2025)
    assert tositteet.tarkista(yhteys, osto(pvm=date(2025, 6, 1), maksupvm=None)) == {}


def test_maksettu_tosite_jonka_maksupaiva_on_lukitussa_vuodessa_estetaan(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    virheet = tositteet.tarkista(yhteys, osto(pvm=date(2025, 6, 1), maksupvm=date(2025, 6, 1)))
    assert "lukittu" in virheet["maksupvm"]
    assert "pvm" not in virheet


def test_tarkista_estaa_lukitun_vuoden_maksupaivan(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    tosite = osto(pvm=date(2026, 1, 10), maksupvm=date(2025, 12, 30))
    virheet = tositteet.tarkista(yhteys, tosite)
    assert "lukittu" in virheet["maksupvm"]
    assert "pvm" not in virheet


def test_lukitus_ei_koske_muita_vuosia(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    assert tositteet.tarkista(yhteys, osto(pvm=date(2026, 3, 10))) == {}
    # Tositepäivä 2025 mutta maksettu 2026: kuuluu avoimeen vuoteen.
    assert tositteet.tarkista(yhteys, osto(pvm=date(2025, 12, 20), maksupvm=date(2026, 1, 3))) == {}
    assert "maksupvm" in tositteet.tarkista(yhteys, osto(pvm=date(2025, 3, 10)))


def test_lukittuun_vuoteen_ei_kirjaudu_eika_numero_kulu(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    with pytest.raises(tositteet.TositeVirhe):
        _kirjaa(yhteys, osto(pvm=date(2025, 6, 1)))
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    assert _numero(yhteys, _kirjaa(yhteys, osto(pvm=date(2026, 6, 1)))) == "2026-001"


def test_lukittua_tositetta_ei_voi_mitatoida(yhteys):
    id_ = _kirjaa(yhteys, osto(pvm=date(2025, 6, 1)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    with pytest.raises(tositteet.TositeVirhe, match="lukittu"):
        _mitatoi(yhteys, id_)
    assert tositteet.hae(yhteys, id_).tila == "hyväksytty"


def test_tositetta_jonka_maksupaiva_on_lukitussa_vuodessa_ei_voi_mitatoida(yhteys):
    id_ = _kirjaa(yhteys, osto(pvm=date(2026, 1, 10), maksupvm=date(2025, 12, 30)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    with pytest.raises(tositteet.TositeVirhe, match="lukittu"):
        _mitatoi(yhteys, id_)
    assert tositteet.hae(yhteys, id_).tila == "hyväksytty"


def test_avoimen_vuoden_tositteen_voi_mitatoida_vaikka_toinen_vuosi_on_lukittu(yhteys):
    id_ = _kirjaa(yhteys, osto(pvm=date(2026, 3, 10)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    _mitatoi(yhteys, id_)
    assert tositteet.hae(yhteys, id_).tila == "mitätöity"


def test_maksua_ei_voi_merkita_lukittuun_vuoteen(yhteys):
    id_ = _kirjaa(yhteys, osto(pvm=date(2026, 1, 10), maksupvm=None))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    with pytest.raises(tositteet.TositeVirhe) as virhe:
        tositteet.merkitse_maksetuksi(yhteys, id_, date(2025, 12, 31))
    assert "lukittu" in virhe.value.virheet["maksupvm"]
    assert tositteet.hae(yhteys, id_).maksupvm is None


def test_lukitun_tositepaivan_maksamaton_tosite_voidaan_maksaa_avoimeen_vuoteen(yhteys):
    """Joulukuun lasku, joka maksetaan tammikuussa, kuuluu maksuperusteessa uuteen vuoteen."""
    id_ = _kirjaa(yhteys, myynti("251.00", pvm=date(2025, 12, 20), maksupvm=None))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    tositteet.merkitse_maksetuksi(yhteys, id_, date(2026, 1, 10))
    assert tositteet.hae(yhteys, id_).maksupvm == date(2026, 1, 10)
    assert tositteet.yhteenveto(yhteys, 2025).tulot == D("0.00")
    assert tositteet.yhteenveto(yhteys, 2026).tulot == D("200.00")


def test_lukitun_tositepaivan_maksamaton_tosite_voidaan_kirjata_ja_mitatoida(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    id_ = _kirjaa(yhteys, osto(pvm=date(2025, 12, 20), maksupvm=None))
    assert _numero(yhteys, id_) == "2025-001"
    _mitatoi(yhteys, id_)
    assert tositteet.hae(yhteys, id_).tila == "mitätöity"


def test_on_lukittu(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    maksettu = _kirjaa(yhteys, osto(pvm=date(2026, 1, 5), maksupvm=date(2026, 1, 5)))
    maksamaton = _kirjaa(yhteys, osto(pvm=date(2026, 1, 6), maksupvm=None))
    h = lambda i: tositteet.hae(yhteys, i)  # noqa: E731
    assert tositteet.on_lukittu(yhteys, h(maksettu)) is False
    assert tositteet.on_lukittu(yhteys, h(maksamaton)) is False
    tietokanta.lukitse_vuosi(yhteys, 2026)
    assert tositteet.on_lukittu(yhteys, h(maksettu)) is True
    assert tositteet.on_lukittu(yhteys, h(maksamaton)) is False


def test_maksamattomat_vuodelta_laskee_vain_hyvaksytyt_maksamattomat_myynnit_ja_ostot(yhteys):
    _kirjaa(yhteys, osto(pvm=date(2025, 12, 20), maksupvm=None))
    _kirjaa(yhteys, myynti(pvm=date(2025, 11, 1), maksupvm=None))
    _kirjaa(yhteys, osto(pvm=date(2025, 11, 2)))  # maksettu
    _kirjaa(yhteys, osto(pvm=date(2026, 1, 3), maksupvm=None))  # toinen vuosi
    _kirjaa(
        yhteys,
        osto(
            pvm=date(2025, 11, 3), maksupvm=None, tyyppi="muu", kululaji="Yksityisotto", kanta="0"
        ),
    )
    mitatoitu = _kirjaa(yhteys, osto(pvm=date(2025, 11, 4), maksupvm=None))
    _mitatoi(yhteys, mitatoitu)
    assert tositteet.maksamattomat_vuodelta(yhteys, 2025) == 2
    assert tositteet.maksamattomat_vuodelta(yhteys, 2026) == 1
    assert tositteet.maksamattomat_vuodelta(yhteys, 2019) == 0


def test_hyvaksy_tarkistaa_lukituksen_transaktion_sisalla(yhteys):
    """Kuitin luenta ja muut polut ohittavat tarkista():n, mutta _hyvaksy ei saa antaa numeroa."""
    id_ = luonnos(yhteys, osto(pvm=date(2025, 6, 1), maksupvm=date(2025, 6, 1), lahde="ai"))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    yhteys.execute("BEGIN IMMEDIATE")
    with pytest.raises(tositteet.TositeVirhe, match="lukittu"):
        tositteet._hyvaksy(yhteys, id_)
    yhteys.execute("ROLLBACK")
    t = tositteet.hae(yhteys, id_)
    assert (t.tila, t.tositenumero) == ("luonnos", None)


def test_tallennus_kumoutuu_kokonaan_jos_hyvaksynta_epaonnistuu(yhteys, monkeypatch):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    monkeypatch.setattr(tositteet, "tarkista", lambda *_: {})  # simuloi kilpailutilannetta
    with pytest.raises(tositteet.TositeVirhe, match="lukittu"):
        _kirjaa(yhteys, osto(pvm=date(2025, 6, 1), maksupvm=date(2025, 6, 1)))
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    assert yhteys.execute("SELECT COUNT(*) FROM tosite_rivit").fetchone()[0] == 0
    assert _numero(yhteys, _kirjaa(yhteys, osto(pvm=date(2026, 6, 1)))) == "2026-001"


def test_lukitus_ei_muuta_yhteenvetoa_eika_hakua(yhteys):
    _kirjaa(yhteys, myynti("251.00", pvm=date(2025, 5, 1), maksupvm=date(2025, 5, 2)))
    ennen = tositteet.yhteenveto(yhteys, 2025)
    tietokanta.lukitse_vuosi(yhteys, 2025)
    assert tositteet.yhteenveto(yhteys, 2025) == ennen
    assert len(tositteet.listaa(yhteys, vuosi=2025)) == 1


def test_lukitun_vuoden_maksetun_tositteen_voi_korvata_vain_avoimen_vuoden_maksulla(yhteys):
    vanha = _kirjaa(yhteys, osto(pvm=date(2025, 5, 1)))
    _mitatoi(yhteys, vanha)  # mitätöity ennen lukitusta
    tietokanta.lukitse_vuosi(yhteys, 2025)
    samalle = osto(pvm=date(2025, 5, 1), korvaa_tosite_id=vanha)  # maksettu 2025
    assert "lukittu" in tositteet.tarkista(yhteys, samalle)["maksupvm"]
    uusi = _kirjaa(yhteys, osto(pvm=date(2026, 5, 1), korvaa_tosite_id=vanha))
    assert tositteet.hae(yhteys, uusi).korvaa_numero == "2025-001"


# =========================================================================================
# Vuoden lukitus: reitti ja käyttöliittymä
# =========================================================================================


def _lukitut(testitietokanta) -> set[int]:
    y = tietokanta.yhdista(testitietokanta)
    try:
        return tietokanta.lukitut_vuodet(y)
    finally:
        y.close()


def test_lukitus_vaatii_vahvistuksen(asiakas, testitietokanta):
    vastaus = asiakas.post("/vuodet/2025/lukitse", follow_redirects=False)
    assert vastaus.status_code == 303
    assert vastaus.headers["location"] == "/?vuosi=2025&ilmoitus=vahvista"
    assert _lukitut(testitietokanta) == set()
    tyhja = asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": ""}, follow_redirects=False)
    assert tyhja.headers["location"].endswith("ilmoitus=vahvista")
    assert _lukitut(testitietokanta) == set()


def test_vahvistamatta_jaanyt_lukitus_nayttaa_virheen_etusivulla(asiakas):
    sivu = asiakas.get("/?vuosi=2025&ilmoitus=vahvista").text
    assert "Vuotta ei lukittu" in sivu
    assert "Rastita vahvistus" in sivu


def test_lukitus_vahvistuksella_onnistuu(asiakas, testitietokanta):
    vastaus = asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"}, follow_redirects=False)
    assert vastaus.status_code == 303
    assert vastaus.headers["location"] == "/?vuosi=2025&ilmoitus=lukittu"
    assert _lukitut(testitietokanta) == {2025}
    sivu = asiakas.get(vastaus.headers["location"]).text
    assert "Vuosi lukittu." in sivu
    assert "Vuosi 2025 on lukittu" in sivu
    assert "/vuodet/2025/lukitse" not in sivu  # lomaketta ei enää näytetä
    # Toinen lukitus ei riko mitään.
    assert (
        asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"}, follow_redirects=False)
    ).status_code == 303
    assert _lukitut(testitietokanta) == {2025}


@pytest.mark.parametrize("vuosi", [date.today().year, date.today().year + 1, 9999])
def test_kuluvaa_ja_tulevaa_vuotta_ei_voi_lukita(asiakas, testitietokanta, vuosi):
    vastaus = asiakas.post(f"/vuodet/{vuosi}/lukitse", data={"vahvistus": "1"})
    assert vastaus.status_code == 400
    assert _lukitut(testitietokanta) == set()


def test_kuluvan_vuoden_etusivulla_ei_lukituslomaketta(asiakas):
    sivu = asiakas.get(f"/?vuosi={date.today().year}").text
    assert "/lukitse" not in sivu
    assert "on lukittu" not in sivu


def test_paattyneella_vuodella_on_lukituslomake_vahvistusruudulla(asiakas):
    sivu = asiakas.get("/?vuosi=2025").text
    assert 'action="/vuodet/2025/lukitse"' in sivu
    assert 'name="vahvistus"' in sivu
    assert "required" in sivu


@pytest.mark.parametrize("vuosi", [0, -5])
def test_mieletonta_vuotta_ei_voi_lukita(asiakas, testitietokanta, vuosi):
    vastaus = asiakas.post(f"/vuodet/{vuosi}/lukitse", data={"vahvistus": "1"})
    assert vastaus.status_code >= 400
    assert _lukitut(testitietokanta) == set()


def test_lomakkeella_ei_voi_kirjata_lukittuun_vuoteen(asiakas, testitietokanta):
    asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"})
    data = OSTO | {"pvm": "2025-06-01", "maksupvm": "2025-06-01", "tallenna_silti": "1"}
    vastaus = asiakas.post("/tositteet/uusi", data=data)
    assert vastaus.status_code == 422
    assert "Vuosi 2025 on lukittu" in vastaus.text
    y = tietokanta.yhdista(testitietokanta)
    assert y.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    y.close()


def test_mitatointireitti_hylkaa_lukitun_vuoden_tositteen(asiakas, testitietokanta):
    data = OSTO | {"pvm": "2025-06-01", "maksupvm": "2025-06-01", "tallenna_silti": "1"}
    assert asiakas.post("/tositteet/uusi", data=data).status_code == 200  # seurattu uudelleenohjaus
    asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"})
    vastaus = asiakas.post("/tositteet/1/mitatoi", data={"syy": "Virhe"})
    assert vastaus.status_code == 422
    assert "vuosi 2025 on lukittu" in vastaus.text
    assert "Hyväksytty" in asiakas.get("/tositteet/1").text


def test_maksureitti_hylkaa_lukitun_vuoden_maksupaivan(asiakas):
    data = OSTO | {"pvm": "2025-12-20", "maksupvm": "", "tallenna_silti": "1"}
    assert asiakas.post("/tositteet/uusi", data=data).status_code == 200
    asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"})
    vastaus = asiakas.post("/tositteet/1/maksettu", data={"maksupvm": "2025-12-31"})
    assert vastaus.status_code == 422
    assert "lukittu" in vastaus.text
    assert "Maksamatta" in asiakas.get("/tositteet/1").text
    ok = asiakas.post(
        "/tositteet/1/maksettu", data={"maksupvm": "2026-01-10"}, follow_redirects=False
    )
    assert ok.status_code == 303


def test_maksamattoman_tositteen_toiminnot_pysyvat_lukituksen_jalkeen(asiakas):
    data = OSTO | {"pvm": "2025-12-20", "maksupvm": "", "tallenna_silti": "1"}
    assert asiakas.post("/tositteet/uusi", data=data).status_code == 200
    asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"})
    sivu = asiakas.get("/tositteet/1").text
    assert "maksuvuosi on lukittu" not in sivu
    assert "/tositteet/1/mitatoi" in sivu and "/tositteet/1/maksettu" in sivu


def test_maksetun_tositteen_sivulla_ei_toimintoja_kun_maksuvuosi_on_lukittu(asiakas):
    data = OSTO | {"pvm": "2025-12-20", "maksupvm": "2025-12-21", "tallenna_silti": "1"}
    assert asiakas.post("/tositteet/uusi", data=data).status_code == 200
    avoin = asiakas.get("/tositteet/1").text
    assert "/tositteet/1/mitatoi" in avoin
    asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"})
    lukittu = asiakas.get("/tositteet/1").text
    assert "Tositteen maksuvuosi on lukittu" in lukittu
    assert "/tositteet/1/mitatoi" not in lukittu
    assert "Kopioi uudeksi tositteeksi" not in lukittu


def test_lukitusosio_varoittaa_maksamattomista(asiakas):
    data = OSTO | {"pvm": "2025-12-20", "maksupvm": "", "tallenna_silti": "1"}
    asiakas.post("/tositteet/uusi", data=data)
    sivu = asiakas.get("/?vuosi=2025").text
    assert "1" in sivu.split("summavaroitus")[1].split("</p>")[0]
    assert "maksamatonta tositetta" in sivu
    assert "maksamatonta" not in asiakas.get("/?vuosi=2026").text


def test_lukitun_mitatoidun_tositteen_sivulla_ei_korvaa_linkkia(asiakas):
    data = OSTO | {"pvm": "2025-12-20", "maksupvm": "2025-12-20", "tallenna_silti": "1"}
    asiakas.post("/tositteet/uusi", data=data)
    asiakas.post("/tositteet/1/mitatoi", data={"syy": "Virhe"})
    assert "Kirjaa korvaava tosite" in asiakas.get("/tositteet/1").text
    asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"})
    assert "Kirjaa korvaava tosite" not in asiakas.get("/tositteet/1").text


# =========================================================================================
# Korvaava tosite: tarkistus, tallennus ja skeema
# =========================================================================================


def test_korvattavan_pitaa_olla_mitatoity(yhteys):
    hyvaksytty = _kirjaa(yhteys, osto())
    virheet = tositteet.tarkista(yhteys, osto(korvaa_tosite_id=hyvaksytty))
    assert virheet["korvaa"] == "Korvattavan tositteen pitää olla mitätöity."


def test_korvattavaa_ei_loydy(yhteys):
    virheet = tositteet.tarkista(yhteys, osto(korvaa_tosite_id=999))
    assert "korvaa" in virheet


def test_luonnosta_ei_voi_korvata(yhteys):
    id_ = luonnos(yhteys)
    assert "korvaa" in tositteet.tarkista(yhteys, osto(korvaa_tosite_id=id_))


def test_mitatoidyn_voi_korvata_ja_linkit_nakyvat_molempiin_suuntiin(yhteys):
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    uusi = _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))
    a, b = tositteet.hae(yhteys, vanha), tositteet.hae(yhteys, uusi)
    assert a.numero == "2026-001" and a.tila == "mitätöity"
    assert (a.korvaaja_id, a.korvaaja_numero) == (uusi, "2026-002")
    assert (b.korvaa_tosite_id, b.korvaa_numero) == (vanha, "2026-001")
    assert b.korvaaja_id is None and a.korvaa_tosite_id is None
    assert a.korvaa_numero == "" and b.korvaaja_numero == ""


def test_korvaava_saa_uuden_numeron_ja_vanha_pitaa_omansa(yhteys):
    ensimmainen = _kirjaa(yhteys, osto())
    toinen = _kirjaa(yhteys, osto(vastapuoli="K-Rauta"))
    _mitatoi(yhteys, ensimmainen)
    korvaava = _kirjaa(yhteys, osto(korvaa_tosite_id=ensimmainen))
    assert [_numero(yhteys, i) for i in (ensimmainen, toinen, korvaava)] == [
        "2026-001",
        "2026-002",
        "2026-003",
    ]


def test_mitatoidylla_voi_olla_vain_yksi_voimassa_oleva_korvaaja(yhteys):
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))
    virheet = tositteet.tarkista(yhteys, osto(korvaa_tosite_id=vanha))
    assert virheet["korvaa"] == "Mitätöidyllä tositteella on jo korvaava tosite."
    with pytest.raises(tositteet.TositeVirhe):
        _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))


def test_mitatoidyn_korvaajan_jalkeen_voi_kirjata_uuden_korvaajan(yhteys):
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    eka = _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))
    _mitatoi(yhteys, eka)
    assert tositteet.hae(yhteys, vanha).korvaaja_id is None
    toka = _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))
    assert tositteet.hae(yhteys, vanha).korvaaja_id == toka
    # Mitätöity korvaaja säilyttää linkkinsä historiaan.
    assert tositteet.hae(yhteys, eka).korvaa_tosite_id == vanha


def test_korvaus_ketju_toimii(yhteys):
    a = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, a)
    b = _kirjaa(yhteys, osto(korvaa_tosite_id=a))
    _mitatoi(yhteys, b)
    c = _kirjaa(yhteys, osto(korvaa_tosite_id=b))
    assert tositteet.hae(yhteys, b).korvaa_numero == "2026-001"
    assert tositteet.hae(yhteys, c).korvaa_numero == "2026-002"
    assert tositteet.hae(yhteys, b).korvaaja_id == c


def test_hylatty_korvaava_ei_jata_jalkea(yhteys):
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    with pytest.raises(tositteet.TositeVirhe):
        _kirjaa(yhteys, osto(korvaa_tosite_id=vanha, vastapuoli=" "))
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 1
    assert _numero(yhteys, _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))) == "2026-002"


def test_korvaus_ei_vaikuta_summiin_vanha_pois_uusi_mukaan(yhteys):
    vanha = _kirjaa(yhteys, osto(summa="100.00"))
    _mitatoi(yhteys, vanha)
    _kirjaa(yhteys, osto(summa="80.00", korvaa_tosite_id=vanha))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.menot + yv.vahennettava_alv == D("80.00")


def test_korvaa_sarakkeen_arvoa_ei_voi_muuttaa_hyvaksytylle(yhteys):
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    muu = _kirjaa(yhteys, osto(vastapuoli="K-Rauta"))
    uusi = _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))
    with pytest.raises(SQL_VIRHE, match="ei voi muuttaa"):
        yhteys.execute("UPDATE tositteet SET korvaa_tosite_id = ? WHERE id = ?", (muu, uusi))
    with pytest.raises(SQL_VIRHE, match="ei voi muuttaa"):
        yhteys.execute("UPDATE tositteet SET korvaa_tosite_id = NULL WHERE id = ?", (uusi,))
    with pytest.raises(SQL_VIRHE, match="ei voi muuttaa"):
        yhteys.execute("UPDATE tositteet SET korvaa_tosite_id = ? WHERE id = ?", (vanha, muu))
    assert tositteet.hae(yhteys, uusi).korvaa_tosite_id == vanha


def test_korvaa_sarakkeen_voi_asettaa_samaksi_arvoksi(yhteys):
    """Trigger laukeaa vain arvon muuttuessa: saman arvon päivitys ei ole virhe."""
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    uusi = _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))
    yhteys.execute("UPDATE tositteet SET korvaa_tosite_id = ? WHERE id = ?", (vanha, uusi))


def test_luonnokselle_korvaa_voidaan_asettaa(yhteys):
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    id_ = luonnos(yhteys)
    yhteys.execute("UPDATE tositteet SET korvaa_tosite_id = ? WHERE id = ?", (vanha, id_))
    assert tositteet.hae(yhteys, id_).korvaa_tosite_id == vanha


def test_korvaa_vaatii_olemassa_olevan_tositteen_viiteavaimella(yhteys):
    with pytest.raises(SQL_VIRHE, match="FOREIGN"):
        yhteys.execute(
            """INSERT INTO tositteet (pvm, tyyppi, vastapuoli, kululaji, lahde, tila, luotu_aika,
                   korvaa_tosite_id)
               VALUES ('2026-01-01', 'osto', 'X', 'Muut kulut', 'käsin', 'luonnos', 'nyt', 999)"""
        )


def test_korvattua_ei_voi_poistaa(yhteys):
    vanha = _kirjaa(yhteys, osto())
    _mitatoi(yhteys, vanha)
    _kirjaa(yhteys, osto(korvaa_tosite_id=vanha))
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("DELETE FROM tositteet WHERE id = ?", (vanha,))


# --- Korvaava tosite: lomake ja sivut ------------------------------------------------------


def _korvaa_kentta(sivu: str) -> str | None:
    """Piilokentän arvo; None, jos arvo on tyhjä (ei korvausta)."""
    osuma = re.search(r'<input type="hidden" name="korvaa" value="([^"]*)"', sivu)
    return (osuma.group(1) or None) if osuma else None


@pytest.fixture
def mitatoity_sivuilla(asiakas):
    """Tosite 1 kirjattu ja mitätöity web-reittien kautta."""
    assert asiakas.post("/tositteet/uusi", data=OSTO).status_code == 200
    assert asiakas.post("/tositteet/1/mitatoi", data={"syy": "Väärä summa"}).status_code == 200
    return 1


def test_pohja_mitatoidusta_esitaytttaa_ja_asettaa_korvaa(asiakas, mitatoity_sivuilla):
    sivu = asiakas.get("/tositteet/uusi?pohja=1").text
    assert _korvaa_kentta(sivu) == "1"
    assert "Korvaa mitätöidyn tositteen" in sivu
    assert 'href="/tositteet/1"' in sivu and "2026-001" in sivu
    assert 'value="Bauhaus"' in sivu
    assert 'value="45,90"' in sivu
    assert 'value="2026-10-20"' in sivu


def test_pohja_hyvaksytysta_on_kopio_ilman_korvaa_kenttaa(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO)
    sivu = asiakas.get("/tositteet/uusi?pohja=1").text
    assert _korvaa_kentta(sivu) is None
    assert "Korvaa mitätöidyn tositteen" not in sivu
    assert 'value="Bauhaus"' in sivu


def test_pohja_mitatoidusta_jolla_on_jo_korvaaja_ei_aseta_korvaa(asiakas, mitatoity_sivuilla):
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": "1"}, follow_redirects=False)
    assert vastaus.status_code == 303
    assert _korvaa_kentta(asiakas.get("/tositteet/uusi?pohja=1").text) is None


def test_pohja_mitatoidusta_korvaajasta_jonka_korvaaja_on_mitatoity_sallii_uuden_korvauksen(
    asiakas, mitatoity_sivuilla
):
    asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": "1"})
    asiakas.post("/tositteet/2/mitatoi", data={"syy": "Taas väärin"})
    assert _korvaa_kentta(asiakas.get("/tositteet/uusi?pohja=1").text) == "1"
    assert _korvaa_kentta(asiakas.get("/tositteet/uusi?pohja=2").text) == "2"


def test_pohja_olematon_on_404(asiakas):
    assert asiakas.get("/tositteet/uusi?pohja=999").status_code == 404


def test_pohja_kopioi_osuuden_ja_usean_rivin_kannat(asiakas):
    data = OSTO | {
        "rivi_kuvaus": ["A", "B"],
        "rivi_summa": ["10,00", "5,00"],
        "rivi_alv": ["25.5", "13.5"],
        "rivi_osuus": ["50", "100"],
    }
    asiakas.post("/tositteet/uusi", data=data)
    sivu = asiakas.get("/tositteet/uusi?pohja=1").text
    assert 'value="10,00"' in sivu and 'value="5,00"' in sivu
    assert 'value="50"' in sivu


def test_korvaava_tallentuu_linkilla_ja_sivut_linkittavat(asiakas, mitatoity_sivuilla):
    vastaus = asiakas.post(
        "/tositteet/uusi",
        data=OSTO | {"korvaa": "1", "rivi_summa": ["50,00"]},
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    uusi = asiakas.get(vastaus.headers["location"]).text
    assert "Korvaa mitätöidyn tositteen" in uusi
    assert 'href="/tositteet/1"' in uusi and "2026-001" in uusi
    vanha = asiakas.get("/tositteet/1").text
    assert "Korvattu tositteella" in vanha
    assert 'href="/tositteet/2"' in vanha and "2026-002" in vanha
    assert "Kirjaa korvaava tosite" not in vanha  # korvaaja on jo olemassa


def test_mitatoidulla_ilman_korvaajaa_on_korvaa_painike(asiakas, mitatoity_sivuilla):
    sivu = asiakas.get("/tositteet/1").text
    assert 'href="/tositteet/uusi?pohja=1"' in sivu
    assert "Kirjaa korvaava tosite" in sivu


def test_korvaava_identtisilla_tiedoilla_ei_laukaise_kaksoiskappale_varoitusta(
    asiakas, mitatoity_sivuilla
):
    """Mitätöity alkuperäinen ei ole kaksoiskappale: korvaava voi olla täsmälleen sama."""
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": "1"}, follow_redirects=False)
    assert vastaus.status_code == 303


def test_korvaa_hyvaksyttya_tositetta_hylataan_lomakkeella(asiakas, testitietokanta):
    asiakas.post("/tositteet/uusi", data=OSTO)
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": "1", "tallenna_silti": "1"})
    assert vastaus.status_code == 422
    assert "Korvattavan tositteen pitää olla mitätöity" in vastaus.text
    assert _korvaa_kentta(vastaus.text) == "1"  # piilokenttä säilyy virhesivulla


def test_kaksoislahetys_korvaavasta_toinen_hylataan(asiakas, mitatoity_sivuilla):
    data = OSTO | {"korvaa": "1"}
    assert asiakas.post("/tositteet/uusi", data=data, follow_redirects=False).status_code == 303
    toinen = asiakas.post("/tositteet/uusi", data=data | {"tallenna_silti": "1"})
    assert toinen.status_code == 422
    assert "jo korvaava tosite" in toinen.text


def test_korvaa_olematon_id_hylataan(asiakas):
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": "999"})
    assert vastaus.status_code == 422
    assert "Korvattavan tositteen pitää olla mitätöity" in vastaus.text


@pytest.mark.parametrize("arvo", ["abc", "-1", "1.5", "", " ", "1; DROP TABLE tositteet"])
def test_korvaa_ei_numero_ohitetaan_eika_kaada(asiakas, testitietokanta, arvo):
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": arvo}, follow_redirects=False)
    assert vastaus.status_code == 303
    y = tietokanta.yhdista(testitietokanta)
    assert y.execute("SELECT korvaa_tosite_id FROM tositteet").fetchone()[0] is None
    y.close()


def test_korvaa_valtava_luku_ei_kaada_sovellusta(testitietokanta):
    asiakas = TestClient(app, raise_server_exceptions=False)
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": "9" * 30})
    assert vastaus.status_code < 500


def test_pohja_valtava_id_ei_kaada_sovellusta(testitietokanta):
    asiakas = TestClient(app, raise_server_exceptions=False)
    assert asiakas.get(f"/tositteet/uusi?pohja={'9' * 30}").status_code < 500


def test_virhesivu_sailyttaa_korvaa_kentan_kun_muu_virhe(asiakas, mitatoity_sivuilla):
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO | {"korvaa": "1", "vastapuoli": ""})
    assert vastaus.status_code == 422
    assert _korvaa_kentta(vastaus.text) == "1"


def test_lue_lomake_valittaa_korvaa_arvon_tarkistukseen(yhteys):
    id_ = _kirjaa(yhteys, osto())
    tulos = _lue_lomake(_lomake(korvaa=str(id_)), yhteys)
    assert tulos.tosite.korvaa_tosite_id == id_
    assert "korvaa" in tulos.virheet
    ilman = _lue_lomake(_lomake(), yhteys)
    assert ilman.tosite.korvaa_tosite_id is None
    assert "korvaa" not in ilman.virheet


def test_numerointi_pysyy_aukottomana_korvausten_jalkeen(asiakas, testitietokanta):
    for _ in range(3):
        asiakas.post("/tositteet/uusi", data=OSTO | {"tallenna_silti": "1"})
    asiakas.post("/tositteet/2/mitatoi", data={"syy": "Virhe"})
    silti = OSTO | {"tallenna_silti": "1"}
    asiakas.post("/tositteet/uusi", data=silti | {"korvaa": "2"})
    asiakas.post("/tositteet/uusi", data=silti | {"korvaa": "2"})  # hylätään: jo korvattu
    asiakas.post("/tositteet/uusi", data=silti)
    y = tietokanta.yhdista(testitietokanta)
    numerot = sorted(r["tositenumero"] for r in y.execute("SELECT tositenumero FROM tositteet"))
    y.close()
    assert numerot == [1, 2, 3, 4, 5]


# =========================================================================================
# Huomautukset: maksupäivä ennen tositepäivää
# =========================================================================================


def test_huomautus_maksupaiva_ennen_tositepaivaa():
    viestit = tositteet.huomautukset(osto(pvm=date(2026, 3, 10), maksupvm=date(2026, 3, 9)))
    assert len(viestit) == 1 and "ennen tositteen päivää" in viestit[0]


@pytest.mark.parametrize("maksupvm", [None, date(2026, 3, 10), date(2026, 3, 11)])
def test_ei_huomautusta_kun_maksupaiva_on_sama_tai_myohempi_tai_puuttuu(maksupvm):
    assert tositteet.huomautukset(osto(pvm=date(2026, 3, 10), maksupvm=maksupvm)) == []


def test_huomautus_vuodenvaihteessa():
    viestit = tositteet.huomautukset(osto(pvm=date(2026, 1, 2), maksupvm=date(2025, 12, 31)))
    assert len(viestit) == 1


def test_huomautus_ei_ole_tarkistusvirhe(yhteys):
    tosite = osto(pvm=date(2026, 3, 10), maksupvm=date(2026, 3, 1))
    assert tositteet.tarkista(yhteys, tosite) == {}
    assert _numero(yhteys, _kirjaa(yhteys, tosite)) == "2026-001"  # moduuli ei pakota vahvistusta


ENNAKKO = OSTO | {"pvm": "2026-10-20", "maksupvm": "2026-10-10"}


def test_lomake_vaatii_tallenna_silti_ennakkomaksulle(asiakas, testitietokanta):
    vastaus = asiakas.post("/tositteet/uusi", data=ENNAKKO)
    assert vastaus.status_code == 422
    assert "Maksupäivä on ennen tositteen päivää" in vastaus.text
    assert 'name="tallenna_silti" value="1"' in vastaus.text
    assert 'type="checkbox" name="tallenna_silti"' not in vastaus.text
    y = tietokanta.yhdista(testitietokanta)
    assert y.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    y.close()


def test_lomake_tallentuu_tallenna_silti_kanssa_ja_numero_ei_kulunut_hylatyista(asiakas):
    assert asiakas.post("/tositteet/uusi", data=ENNAKKO).status_code == 422
    vastaus = asiakas.post(
        "/tositteet/uusi", data=ENNAKKO | {"tallenna_silti": "1"}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert "2026-001" in asiakas.get(vastaus.headers["location"]).text


def test_samalle_paivalle_maksu_ei_vaadi_vahvistusta(asiakas):
    data = OSTO | {"maksupvm": OSTO["pvm"]}
    assert asiakas.post("/tositteet/uusi", data=data, follow_redirects=False).status_code == 303


def test_tallenna_silti_ei_ohita_oikeita_virheita(asiakas):
    vastaus = asiakas.post(
        "/tositteet/uusi", data=ENNAKKO | {"vastapuoli": "", "tallenna_silti": "1"}
    )
    assert vastaus.status_code == 422
    assert "vastapuoli" in vastaus.text.lower() or "Kirjoita vastapuoli" in vastaus.text


def test_kaksoiskappale_ja_ennakko_samalla_kertaa_vaatii_yhden_vahvistuksen(asiakas):
    asiakas.post("/tositteet/uusi", data=ENNAKKO | {"tallenna_silti": "1"})
    toinen = asiakas.post("/tositteet/uusi", data=ENNAKKO)
    assert toinen.status_code == 422
    assert "kaksoiskappale" in toinen.text
    assert "ennen tositteen päivää" in toinen.text
    vahvistettu = asiakas.post(
        "/tositteet/uusi", data=ENNAKKO | {"tallenna_silti": "1"}, follow_redirects=False
    )
    assert vahvistettu.status_code == 303


def test_ennakkomaksu_kuuluu_maksupaivan_vuoteen(yhteys):
    _kirjaa(yhteys, osto(summa="100.00", pvm=date(2026, 1, 5), maksupvm=date(2025, 12, 20)))
    assert tositteet.yhteenveto(yhteys, 2025).menot + tositteet.yhteenveto(
        yhteys, 2025
    ).vahennettava_alv == D("100.00")
    assert tositteet.yhteenveto(yhteys, 2026).menot == D("0.00")


@pytest.fixture
def maksamaton_sivuilla(asiakas):
    data = OSTO | {"pvm": "2026-10-20", "maksupvm": ""}
    assert asiakas.post("/tositteet/uusi", data=data).status_code == 200
    return 1


def test_maksu_ennen_tositepaivaa_vaatii_merkitse_silti(asiakas, maksamaton_sivuilla):
    vastaus = asiakas.post("/tositteet/1/maksettu", data={"maksupvm": "2026-10-19"})
    assert vastaus.status_code == 422
    assert "Maksupäivä on ennen tositteen päivää" in vastaus.text
    assert 'name="merkitse_silti" value="1"' in vastaus.text
    assert 'type="checkbox" name="merkitse_silti"' not in vastaus.text
    assert 'value="2026-10-19"' in vastaus.text  # annettu päivä säilyy kentässä
    assert "Maksamatta" in asiakas.get("/tositteet/1").text


def test_maksu_merkitse_silti_kanssa_onnistuu(asiakas, maksamaton_sivuilla):
    vastaus = asiakas.post(
        "/tositteet/1/maksettu",
        data={"maksupvm": "2026-10-19", "merkitse_silti": "1"},
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    assert "19.10.2026" in asiakas.get("/tositteet/1").text


@pytest.mark.parametrize("paiva", ["2026-10-20", "2026-10-21"])
def test_maksu_samana_tai_myohempana_paivana_ei_vaadi_vahvistusta(
    asiakas, maksamaton_sivuilla, paiva
):
    vastaus = asiakas.post(
        "/tositteet/1/maksettu", data={"maksupvm": paiva}, follow_redirects=False
    )
    assert vastaus.status_code == 303


def test_merkitse_silti_ei_ohita_tulevaa_paivaa(asiakas, maksamaton_sivuilla):
    vastaus = asiakas.post(
        "/tositteet/1/maksettu", data={"maksupvm": "2099-01-01", "merkitse_silti": "1"}
    )
    assert vastaus.status_code == 422
    assert "tulevaisuudessa" in vastaus.text


@pytest.mark.parametrize("arvo", ["", "ei-pvm", "2026-13-40"])
def test_maksu_virheellinen_paiva(asiakas, maksamaton_sivuilla, arvo):
    vastaus = asiakas.post("/tositteet/1/maksettu", data={"maksupvm": arvo})
    assert vastaus.status_code == 422
    assert "Valitse maksupäivä" in vastaus.text


def test_merkitse_silti_ei_ohita_lukitusta(asiakas, maksamaton_sivuilla):
    asiakas.post("/vuodet/2025/lukitse", data={"vahvistus": "1"})
    vastaus = asiakas.post(
        "/tositteet/1/maksettu", data={"maksupvm": "2025-12-31", "merkitse_silti": "1"}
    )
    assert vastaus.status_code == 422
    assert "lukittu" in vastaus.text


# =========================================================================================
# Kululajit: oletukset, täydennys, tyyppi 'muu'
# =========================================================================================


def _lajit(yhteys) -> list[dict]:
    return tietokanta.kululajit(yhteys)


def test_oletuskululajit_ovat_eheet():
    nimet = [k["nimi"] for k in tietokanta.OLETUSKULULAJIT]
    assert len(nimet) == len(set(nimet))
    assert {k["tyyppi"] for k in tietokanta.OLETUSKULULAJIT} == {"tulo", "meno", "muu"}
    for laji in tietokanta.OLETUSKULULAJIT:
        assert set(laji) == {"nimi", "tyyppi", "alv_vahennys"}
        assert isinstance(laji["alv_vahennys"], bool)
        assert laji["nimi"].strip() == laji["nimi"] and laji["nimi"]


def test_muu_tyypin_lajit_eivat_vahenna_alv_ta():
    muut = [k for k in tietokanta.OLETUSKULULAJIT if k["tyyppi"] == "muu"]
    assert {k["nimi"] for k in muut} >= {"Oma raha yritykseen", "Yksityisotto"}
    assert not any(k["alv_vahennys"] for k in muut)
    tulot = [k for k in tietokanta.OLETUSKULULAJIT if k["tyyppi"] == "tulo"]
    assert not any(k["alv_vahennys"] for k in tulot)


def test_henkiloauto_ja_edustus_eivat_vahenna_alv_ta():
    lajit = {k["nimi"]: k for k in tietokanta.OLETUSKULULAJIT}
    assert lajit["Henkilöauton kulut"]["alv_vahennys"] is False
    assert lajit["Edustuskulut"]["alv_vahennys"] is False


def test_pankki_ja_vakuutusmaksut_eivat_vahenna_alv_ta():
    lajit = {k["nimi"]: k for k in tietokanta.OLETUSKULULAJIT}
    assert lajit["Pankki- ja vakuutusmaksut"]["tyyppi"] == "meno"
    assert lajit["Pankki- ja vakuutusmaksut"]["alv_vahennys"] is False


def test_pankkimaksu_kirjataan_kuluksi_ilman_alv_vahennysta(yhteys):
    _kirjaa(yhteys, osto(summa="100.00", kanta="0", kululaji="Pankki- ja vakuutusmaksut"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.menot, yv.vahennettava_alv) == (D("100.00"), D("0.00"))


def test_pankkimaksu_vaikka_alv_kanta_olisi_kirjattu_ei_vahenna(yhteys):
    """Jos riville on silti merkitty ALV, vähennystä ei tehdä, vaan koko summa on kulua."""
    _kirjaa(yhteys, osto(summa="125.50", kanta="25.5", kululaji="Pankki- ja vakuutusmaksut"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.menot, yv.vahennettava_alv) == (D("125.50"), D("0.00"))


def test_vanhan_v2_listan_kaikki_nimet_ovat_edelleen_oletuksissa():
    """Jos nimi poistuisi oletuksista, vanhat tositteet viittaisivat tuntemattomaan lajiin."""
    vanhat = {"Myyntitulot", "Aine- ja tarvikeostot", "Puhelin ja ohjelmistot", "Vuokrat",
              "Matkakulut", "Edustuskulut", "Muut kulut"}  # fmt: skip
    assert vanhat <= {k["nimi"] for k in tietokanta.OLETUSKULULAJIT}


def test_tuore_tietokanta_saa_kaikki_oletuskululajit(yhteys):
    assert _lajit(yhteys) == tietokanta.OLETUSKULULAJIT


def _avaa_uudelleen_vanhana(yhteys, polku):
    """Simuloi päivitystä: skeemaversio laskee, jolloin täydennys ajetaan seuraavassa avauksessa."""
    yhteys.execute("PRAGMA user_version = 2")
    y2 = tietokanta.yhdista(polku)
    return y2


def _kirjoita_lajit(yhteys, lajit) -> None:
    import json

    yhteys.execute(
        "UPDATE asetukset SET arvo = ? WHERE avain = 'kululajit' AND vuosi = 0",
        (json.dumps(lajit, ensure_ascii=False),),
    )


def test_taydennys_lisaa_puuttuvat_lajit(yhteys, testitietokanta):
    _kirjoita_lajit(yhteys, tietokanta.OLETUSKULULAJIT[:3])
    y2 = _avaa_uudelleen_vanhana(yhteys, testitietokanta)
    assert [k["nimi"] for k in _lajit(y2)] == [k["nimi"] for k in tietokanta.OLETUSKULULAJIT]
    y2.close()


def test_taydennys_sailyttaa_olemassa_olevan_lajin_arvot(yhteys, testitietokanta):
    muokattu = [dict(k) for k in tietokanta.OLETUSKULULAJIT]
    muokattu[0]["alv_vahennys"] = True  # Myyntitulot, oletuksessa False
    _kirjoita_lajit(yhteys, muokattu)
    y2 = _avaa_uudelleen_vanhana(yhteys, testitietokanta)
    assert tietokanta.kululaji(y2, "Myyntitulot")["alv_vahennys"] is True
    y2.close()


def test_taydennys_sailyttaa_omat_lajit_ja_laittaa_ne_loppuun(yhteys, testitietokanta):
    oma = {"nimi": "Oma laji", "tyyppi": "meno", "alv_vahennys": True}
    _kirjoita_lajit(yhteys, [oma, *tietokanta.OLETUSKULULAJIT[2:4]])
    y2 = _avaa_uudelleen_vanhana(yhteys, testitietokanta)
    nimet = [k["nimi"] for k in _lajit(y2)]
    assert nimet[-1] == "Oma laji"
    assert len(nimet) == len(tietokanta.OLETUSKULULAJIT) + 1
    assert len(nimet) == len(set(nimet))
    y2.close()


def test_taydennys_on_idempotentti(yhteys, testitietokanta):
    _kirjoita_lajit(yhteys, tietokanta.OLETUSKULULAJIT[:2])
    y2 = _avaa_uudelleen_vanhana(yhteys, testitietokanta)
    ensimmainen = _lajit(y2)
    y3 = _avaa_uudelleen_vanhana(y2, testitietokanta)
    assert _lajit(y3) == ensimmainen
    y2.close()
    y3.close()


def test_taydennys_ajetaan_joka_avauksella(yhteys, testitietokanta):
    """Uudet oletuslajit päätyvät olemassa olevaan kantaan ilman skeemaversion nostoa."""
    _kirjoita_lajit(yhteys, tietokanta.OLETUSKULULAJIT[:2])
    y2 = tietokanta.yhdista(testitietokanta)
    assert len(_lajit(y2)) == len(tietokanta.OLETUSKULULAJIT)
    y2.close()


# --- Tyyppi 'muu' --------------------------------------------------------------------------


def test_muu_tyyppi_vaatii_muu_lajin(yhteys):
    for laji in ("Muut kulut", "Myyntitulot", "Tuntematon"):
        virheet = tositteet.tarkista(yhteys, osto(tyyppi="muu", kululaji=laji, kanta="0"))
        assert "kululaji" in virheet, laji
    for laji in ("Oma raha yritykseen", "Yksityisotto"):
        assert tositteet.tarkista(yhteys, osto(tyyppi="muu", kululaji=laji, kanta="0")) == {}


def test_muu_tositteen_rivien_alv_pitaa_olla_0(yhteys):
    for kanta in ("25.5", "10"):
        virheet = tositteet.tarkista(
            yhteys, osto(tyyppi="muu", kululaji="Yksityisotto", kanta=kanta)
        )
        assert "ALV" in virheet["rivit"], kanta
    ok = osto(tyyppi="muu", kululaji="Yksityisotto", kanta="0")
    assert tositteet.tarkista(yhteys, ok) == {}


def test_muu_tositteen_alv_virhe_ei_peita_tyhjien_rivien_virhetta(yhteys):
    virheet = tositteet.tarkista(yhteys, osto(tyyppi="muu", kululaji="Yksityisotto", rivit=[]))
    assert virheet["rivit"] == "Lisää vähintään yksi rivi."


def test_muu_tositteen_lomake_pakottaa_alv_0(yhteys):
    tulos = _lue_lomake(
        _lomake(
            tyyppi="muu",
            kululaji="Oma raha yritykseen",
            rivi_alv=["25.5"],
            rivi_summa=["1 000,00"],
        ),
        yhteys,
    )
    assert tulos.virheet == {}
    rivi = tulos.tosite.rivit[0]
    assert (rivi.alv_prosentti, rivi.alv_euro, rivi.veroton) == (D(0), D("0.00"), D("1000.00"))


@pytest.mark.parametrize("alv", ["", "abc", "25,5", "-3"])
def test_muu_tositteen_lomake_ohittaa_alv_kentan_arvon(yhteys, alv):
    tulos = _lue_lomake(_lomake(tyyppi="muu", kululaji="Yksityisotto", rivi_alv=[alv]), yhteys)
    assert tulos.virheet == {}
    assert tulos.tosite.rivit[0].alv_prosentti == D(0)


def test_ostolla_alv_kenttaa_ei_ohiteta(yhteys):
    tulos = _lue_lomake(_lomake(rivi_alv=["abc"]), yhteys)
    assert "rivit" in tulos.virheet


def test_muu_tosite_tallentuu_lomakkeella_alv_0_vaikka_selain_lahettaa_25_5(
    asiakas, testitietokanta
):
    data = OSTO | {
        "tyyppi": "muu",
        "kululaji": "Oma raha yritykseen",
        "vastapuoli": "Valto",
        "rivi_alv": ["25.5"],
        "rivi_summa": ["500,00"],
    }
    assert asiakas.post("/tositteet/uusi", data=data, follow_redirects=False).status_code == 303
    y = tietokanta.yhdista(testitietokanta)
    rivi = y.execute("SELECT alv_prosentti, alv_euro, veroton FROM tosite_rivit").fetchone()
    yv = tositteet.yhteenveto(y, 2026)
    y.close()
    assert (rivi[0], rivi[1], rivi[2]) == ("0", "0.00", "500.00")
    assert (yv.myynnin_alv, yv.vahennettava_alv, yv.alv_maksettava) == (D(0), D(0), D(0))


def test_osto_ja_myynti_eivat_hyvaksy_muu_lajia(yhteys):
    assert "kululaji" in tositteet.tarkista(yhteys, osto(kululaji="Yksityisotto"))
    assert "kululaji" in tositteet.tarkista(yhteys, myynti(kululaji="Oma raha yritykseen"))


def test_osto_ei_hyvaksy_tulolajia_eika_myynti_menolajia(yhteys):
    assert "kululaji" in tositteet.tarkista(yhteys, osto(kululaji="Myyntitulot"))
    assert "kululaji" in tositteet.tarkista(yhteys, myynti(kululaji="Muut kulut"))


def test_muu_tosite_ei_vaikuta_alv_yhteenvetoon_mutta_saa_numeron(yhteys):
    id_ = _kirjaa(
        yhteys,
        osto(
            summa="1000.00",
            kanta="0",
            tyyppi="muu",
            kululaji="Oma raha yritykseen",
            vastapuoli="Valto",
        ),
    )
    assert _numero(yhteys, id_) == "2026-001"
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.tulot, yv.menot, yv.myynnin_alv, yv.vahennettava_alv) == (D(0), D(0), D(0), D(0))
    assert yv.maksamatta == 0


def test_muu_tosite_ilman_maksupaivaa_ei_ole_maksamatta_yhteenvedossa(yhteys):
    _kirjaa(
        yhteys,
        osto(tyyppi="muu", kululaji="Yksityisotto", maksupvm=None, vastapuoli="Valto", kanta="0"),
    )
    assert tositteet.yhteenveto(yhteys, 2026).maksamatta == 0
    assert tositteet.listaa(yhteys, vain_maksamattomat=True) == []


def test_muu_tyyppi_lomakkeella(asiakas):
    data = OSTO | {"tyyppi": "muu", "kululaji": "Oma raha yritykseen", "vastapuoli": "Valto"}
    assert asiakas.post("/tositteet/uusi", data=data, follow_redirects=False).status_code == 303
    vaara = OSTO | {"tyyppi": "muu", "kululaji": "Muut kulut", "vastapuoli": "Valto"}
    vastaus = asiakas.post("/tositteet/uusi", data=vaara)
    assert vastaus.status_code == 422
    assert "muu-laji" in vastaus.text


def test_lomakkeen_kululajivalikko_sisaltaa_uudet_lajit(asiakas):
    sivu = asiakas.get("/tositteet/uusi").text
    for nimi in ("Oma raha yritykseen", "Yksityisotto", "Henkilöauton kulut", "Edustuskulut"):
        assert nimi in sivu


# =========================================================================================
# Osuus % pakotetaan 100:ksi muille kuin ostoille
# =========================================================================================


@pytest.mark.parametrize(
    ("tyyppi", "kululaji"),
    [
        ("myynti", "Myyntitulot"),
        ("muu", "Oma raha yritykseen"),
        ("", "Myyntitulot"),
    ],
)
@pytest.mark.parametrize("osuus", ["0", "50", "abc", "999", ""])
def test_osuus_pakotetaan_100_muille_kuin_ostoille(yhteys, tyyppi, kululaji, osuus):
    tulos = _lue_lomake(
        _lomake(tyyppi=tyyppi, kululaji=kululaji, laskunumero="L-1", rivi_osuus=[osuus]), yhteys
    )
    assert tulos.rivit[0].osuus == "100"
    assert tulos.rivit[0].virhe == ""
    assert tulos.lasketut[0].liiketoiminta_osuus == 100


def test_ostolla_osuus_sailyy(yhteys):
    tulos = _lue_lomake(_lomake(rivi_osuus=["50"]), yhteys)
    assert tulos.lasketut[0].liiketoiminta_osuus == 50
    assert tulos.virheet == {}


@pytest.mark.parametrize("osuus", ["50 %", "50%", " 50 "])
def test_ostolla_osuus_hyvaksyy_prosenttimerkin(yhteys, osuus):
    tulos = _lue_lomake(_lomake(rivi_osuus=[osuus]), yhteys)
    assert tulos.lasketut[0].liiketoiminta_osuus == 50


@pytest.mark.parametrize("osuus", ["abc", "101", "-1", "5.5"])
def test_ostolla_virheellinen_osuus_on_rivivirhe(yhteys, osuus):
    tulos = _lue_lomake(_lomake(rivi_osuus=[osuus]), yhteys)
    assert tulos.rivit[0].virhe == "Liiketoiminnan osuus on 0–100."
    assert "rivit" in tulos.virheet


def test_osuus_rajat_0_ja_100_ostolla(yhteys):
    for osuus, odotettu in (("0", 0), ("100", 100)):
        tulos = _lue_lomake(_lomake(rivi_osuus=[osuus]), yhteys)
        assert tulos.lasketut[0].liiketoiminta_osuus == odotettu


def test_myynti_lomakkeella_tallentuu_osuudella_100(asiakas, testitietokanta):
    data = OSTO | {
        "tyyppi": "myynti",
        "kululaji": "Myyntitulot",
        "laskunumero": "1001",
        "vastapuoli": "Malli Energia",
        "rivi_osuus": ["50"],
        "rivi_summa": ["251,00"],
    }
    assert asiakas.post("/tositteet/uusi", data=data, follow_redirects=False).status_code == 303
    y = tietokanta.yhdista(testitietokanta)
    assert y.execute("SELECT liiketoiminta_osuus FROM tosite_rivit").fetchone()[0] == 100
    yv = tositteet.yhteenveto(y, 2026)
    y.close()
    assert (yv.tulot, yv.myynnin_alv) == (D("200.00"), D("51.00"))


def test_tyypin_vaihto_ostosta_myyntiin_nollaa_osuuden(yhteys):
    """Käyttäjä on ehtinyt kirjoittaa osuuden 50 ostolle ja vaihtaa tyypin: osuus ei jää voimaan."""
    osto_tulos = _lue_lomake(_lomake(rivi_osuus=["50"]), yhteys)
    myynti_tulos = _lue_lomake(
        _lomake(tyyppi="myynti", kululaji="Myyntitulot", laskunumero="L-9", rivi_osuus=["50"]),
        yhteys,
    )
    assert osto_tulos.lasketut[0].liiketoiminta_osuus == 50
    assert myynti_tulos.lasketut[0].liiketoiminta_osuus == 100
    assert myynti_tulos.kirjattava_kulu is None and myynti_tulos.kirjattava_alv is None


# =========================================================================================
# Etusivun vuosivalinta ja tositteet.vuodet()
# =========================================================================================


def _nav_vuodet(sivu: str) -> list[int]:
    nav = sivu.split('class="vuosivalinta"')[1].split("</nav>")[0]
    return [int(v) for v in re.findall(r'href="/\?vuosi=(\d+)"', nav)]


def _valittu_vuosi(sivu: str) -> int:
    nav = sivu.split('class="vuosivalinta"')[1].split("</nav>")[0]
    return int(re.search(r'href="/\?vuosi=(\d+)" aria-current="page"', nav).group(1))


def test_vuodet_tyhja_tietokanta(yhteys):
    assert tositteet.vuodet(yhteys) == set()


def test_vuodet_sisaltaa_tosite_ja_maksupaivan_vuodet(yhteys):
    _kirjaa(yhteys, osto(pvm=date(2025, 12, 20), maksupvm=date(2026, 1, 5)))
    _kirjaa(yhteys, osto(pvm=date(2026, 2, 1)))
    assert tositteet.vuodet(yhteys) == {2025, 2026}


def test_vuodet_sisaltaa_mitatoidun_tositteen_vuoden(yhteys):
    # 2025 on veroasetuksissa, joten tosite voidaan kirjata; vuosi pysyy listalla mitätöinnin jälkeen.
    id_ = _kirjaa(yhteys, osto(pvm=date(2025, 5, 5)))
    _mitatoi(yhteys, id_)
    assert tositteet.vuodet(yhteys) == {2025}


def test_vuodet_ei_sisalla_null_maksupvm_vuotta(yhteys):
    _kirjaa(yhteys, osto(maksupvm=None))
    assert tositteet.vuodet(yhteys) == {2026}


def _kirjaa_kaksi_vuotta(yhteys):
    _kirjaa(yhteys, myynti("251.00", pvm=date(2025, 5, 1), maksupvm=date(2025, 5, 2)))
    _kirjaa(yhteys, myynti("502.00", pvm=date(2026, 5, 1), maksupvm=date(2026, 5, 2)))


def test_etusivu_oletuksena_kuluva_vuosi(asiakas, yhteys):
    _kirjaa_kaksi_vuotta(yhteys)
    sivu = asiakas.get("/").text
    assert _valittu_vuosi(sivu) == date.today().year
    assert "Tulot 2026" in sivu


def test_etusivu_vuosi_vaihtaa_luvut_ja_vastaa_tietokantaa(asiakas, yhteys):
    _kirjaa_kaksi_vuotta(yhteys)
    sivu25 = asiakas.get("/?vuosi=2025").text
    yv = tositteet.yhteenveto(yhteys, 2025)
    assert yv.tulot == D("200.00") and yv.myynnin_alv == D("51.00")
    assert "Tulot 2025" in sivu25 and "Menot 2025" in sivu25 and "ALV maksettava 2025" in sivu25
    assert "200,00" in sivu25 and "400,00" not in sivu25
    assert _valittu_vuosi(sivu25) == 2025
    sivu26 = asiakas.get("/?vuosi=2026").text
    assert (
        "400,00" in sivu26 and "200,00" not in sivu26.split("tunnusluvut")[1].split("</section>")[0]
    )


def test_etusivu_vuosivalinta_listaa_tositevuodet_ja_kuluvan_laskevassa_jarjestyksessa(
    asiakas, yhteys
):
    _kirjaa(yhteys, osto(pvm=date(2025, 5, 5)))
    assert _nav_vuodet(asiakas.get("/").text) == [2026, 2025]


def test_etusivu_valittu_vuosi_ilman_tositteita_nakyy_valinnassa(asiakas):
    sivu = asiakas.get("/?vuosi=2019").text
    assert _nav_vuodet(sivu) == [2026, 2025, 2019]
    assert _valittu_vuosi(sivu) == 2019
    assert "Tulot 2019" in sivu and "0,00" in sivu


@pytest.mark.parametrize("arvo", ["abc", "", "-1", "1.5", "٢٠٢٥", " 2025", "2025 ", "²"])
def test_etusivu_virheellinen_vuosi_putoaa_kuluvaan_vuoteen(asiakas, arvo):
    vastaus = asiakas.get("/", params={"vuosi": arvo})
    assert vastaus.status_code == 200
    assert _valittu_vuosi(vastaus.text) == date.today().year


@pytest.mark.parametrize("arvo", ["0", "99999999999999999999"])
def test_etusivu_ylisuuri_tai_nolla_vuosi_ei_kaada(asiakas, arvo):
    assert asiakas.get("/", params={"vuosi": arvo}).status_code == 200


def test_etusivun_viimeisimmat_suodatetaan_valitulle_vuodelle(asiakas, yhteys):
    _kirjaa(yhteys, osto(pvm=date(2026, 5, 5), vastapuoli="Uusi Oy"))
    _kirjaa(yhteys, osto(pvm=date(2025, 5, 5), vastapuoli="Vanha Oy"))
    sivu25, sivu26 = asiakas.get("/?vuosi=2025").text, asiakas.get("/?vuosi=2026").text
    assert "Vanha Oy" in sivu25 and "Uusi Oy" not in sivu25
    assert "Uusi Oy" in sivu26 and "Vanha Oy" not in sivu26
    assert "Uusi Oy" in asiakas.get("/").text


def test_etusivun_viimeisimmat_tyhja_vuodelle_ilman_tositteita(asiakas, yhteys):
    _kirjaa(yhteys, osto(pvm=date(2026, 5, 5), vastapuoli="Uusi Oy"))
    sivu = asiakas.get("/?vuosi=2019").text
    assert "Uusi Oy" not in sivu
    assert "Ei vielä tositteita" in sivu


def test_etusivun_viimeisimmat_enintaan_8(asiakas, yhteys):
    for paiva in range(1, 11):
        _kirjaa(yhteys, osto(pvm=date(2026, 5, paiva), vastapuoli=f"Kauppa{paiva:02d}"))
    sivu = asiakas.get("/").text
    assert sivu.count("listarivi__vastapuoli") == 8
    assert "Kauppa10" in sivu and "Kauppa03" in sivu and "Kauppa02" not in sivu


def test_vuosivalinnassa_nakyy_aina_edellinen_vuosi(asiakas):
    kuluva = date.today().year
    assert _nav_vuodet(asiakas.get("/").text) == [kuluva, kuluva - 1]


def test_etusivun_lukitusosio_vain_paattyneelle_avoimelle_vuodelle(asiakas, yhteys):
    kuluva = date.today().year
    assert "/lukitse" in asiakas.get("/?vuosi=2025").text
    assert "/lukitse" not in asiakas.get(f"/?vuosi={kuluva}").text
    assert "/lukitse" not in asiakas.get(f"/?vuosi={kuluva + 1}").text
    tietokanta.lukitse_vuosi(yhteys, 2025)
    sivu = asiakas.get("/?vuosi=2025").text
    assert "/lukitse" not in sivu and "Vuosi 2025 on lukittu" in sivu


def test_etusivun_huomautus_maksamattomista_kertoo_kaikki_vuodet(asiakas, yhteys):
    _kirjaa(yhteys, osto(pvm=date(2025, 5, 5), maksupvm=None))
    sivu = asiakas.get("/?vuosi=2026").text
    assert "1 maksamatta (kaikki vuodet)" in sivu


def test_lukittu_ilmoitus_ei_nay_jos_vuosi_ei_ole_lukittu(asiakas):
    assert "Vuosi lukittu." not in asiakas.get("/?vuosi=2025&ilmoitus=lukittu").text


# =========================================================================================
# Listan päivämäärä: vuosi näkyy, jos ei kuluva vuosi
# =========================================================================================


def test_listapvm_suodatin():
    suodatin = pohjat.env.filters["listapvm"]
    kuluva = date.today().year
    assert suodatin(date(kuluva, 3, 5)) == "5.3."
    assert suodatin(date(kuluva - 1, 3, 5)) == "5.3." + str(kuluva - 1)
    assert suodatin(date(kuluva - 1, 12, 31)) == "31.12." + str(kuluva - 1)
    assert suodatin(date(kuluva, 1, 1)) == "1.1."
    assert suodatin(date(kuluva - 5, 11, 20)) == "20.11." + str(kuluva - 5)


def test_listassa_ja_etusivulla_vanhan_vuoden_tosite_nayttaa_vuoden(asiakas, yhteys):
    _kirjaa(yhteys, osto(pvm=date(2025, 3, 5), maksupvm=date(2025, 3, 5), vastapuoli="Vanha Oy"))
    _kirjaa(yhteys, osto(pvm=date(2026, 3, 6), maksupvm=date(2026, 3, 6), vastapuoli="Uusi Oy"))
    haku = r'class="listarivi__pvm">([^<]*)<'
    assert re.findall(haku, asiakas.get("/tositteet").text) == ["6.3.", "5.3.2025"]
    assert re.findall(haku, asiakas.get("/").text) == ["6.3."]
    assert re.findall(haku, asiakas.get("/?vuosi=2025").text) == ["5.3.2025"]


def test_htmx_lista_nayttaa_myos_vuoden(asiakas, yhteys):
    _kirjaa(yhteys, osto(pvm=date(2025, 3, 5), maksupvm=date(2025, 3, 5)))
    sivu = asiakas.get("/tositteet", headers={"HX-Request": "true"}).text
    assert "5.3.2025" in sivu


# =========================================================================================
# Migraatio v2 → v3
# =========================================================================================

V2_KULULAJIT = [
    {"nimi": "Myyntitulot", "tyyppi": "tulo", "alv_vahennys": False},
    {"nimi": "Aine- ja tarvikeostot", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Puhelin ja ohjelmistot", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Vuokrat", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Matkakulut", "tyyppi": "meno", "alv_vahennys": True},
    {"nimi": "Edustuskulut", "tyyppi": "meno", "alv_vahennys": False},
    {"nimi": "Muut kulut", "tyyppi": "meno", "alv_vahennys": True},
]
OMA_LAJI = {"nimi": "Oma laji", "tyyppi": "meno", "alv_vahennys": True}


def _tee_v2(polku, kululajit=None, kannat_2026='["25.5", "13.5", "10", "0"]'):
    """Luo tietokannan, jollaisen skeemaversio 2 loi: ei korvaa_tosite_id-saraketta eikä
    korvaavuus-triggeriä, 7 kululajia, ei lukitut_vuodet-asetusta. Sisältää dataa."""
    import json

    y = sqlite3.connect(polku, isolation_level=None)
    y.executescript(SKEEMA_V2)
    asetukset = [
        ("kululajit", 0, json.dumps(kululajit or V2_KULULAJIT, ensure_ascii=False)),
        ("alv_kannat", 2025, '["25.5", "14", "10", "0"]'),
        ("alv_kannat", 2026, kannat_2026),
        ("km_korvaus", 2026, '"0.55"'),
        ("paivarahat", 2026, '{"kokopaiva": "54", "osapaiva": "25"}'),
    ]
    y.executemany("INSERT INTO asetukset (avain, vuosi, arvo) VALUES (?, ?, ?)", asetukset)
    # Triggerit estävät rivien lisäyksen hyväksytylle: lisätään ensin luonnoksina ja hyväksytään.
    sarakkeet = (
        "id, pvm, tyyppi, vastapuoli, kululaji, maksupvm, laskunumero, lahde, luotu_aika, tila"
    )
    tositteet_ = [
        (1, "2026-03-10", "osto", "Bauhaus", "Aine- ja tarvikeostot", "2026-03-10", None, "käsin"),
        (2, "2026-03-01", "myynti", "Malli Energia", "Myyntitulot", "2026-03-15", "1001", "käsin"),
        (3, "2026-03-12", "osto", "Kahvila", "Muut kulut", "2026-03-12", None, "käsin"),
        (4, "2026-03-14", "osto", "Luonnos Oy", "Muut kulut", None, None, "ai"),
        (5, "2025-12-20", "osto", "Vanha Oy", "Oma laji", None, None, "käsin"),
    ]
    y.executemany(
        f"INSERT INTO tositteet ({sarakkeet}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'aika', 'luonnos')",
        tositteet_,
    )
    rivit = [
        (1, "Ruuvit", "36.57", "25.5", "9.33", "45.90", 100),
        (2, "Provisio", "1000.00", "25.5", "255.00", "1255.00", 100),
        (3, "Kahvi", "8.00", "13.5", "1.06", "9.06", 100),
        (4, "Luonnosrivi", "10.00", "25.5", "2.04", "12.04", 100),
        (5, "Vanha rivi", "80.00", "25.5", "16.29", "96.29", 50),
    ]
    y.executemany(
        """INSERT INTO tosite_rivit (tosite_id, kuvaus, veroton, alv_prosentti, alv_euro,
               verollinen, liiketoiminta_osuus) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        rivit,
    )
    for id_, vuosi, numero in ((1, 2026, 1), (2, 2026, 2), (3, 2026, 3), (5, 2025, 1)):
        y.execute(
            """UPDATE tositteet SET tila = 'hyväksytty', vuosi = ?, tositenumero = ?,
                   hyvaksytty_aika = '2026-03-10T10:00:00' WHERE id = ?""",
            (vuosi, numero, id_),
        )
    y.execute(
        """UPDATE tositteet SET tila = 'mitätöity', mitatoity_aika = '2026-03-13T09:00:00',
               mitatoinnin_syy = 'Kirjattu kahdesti' WHERE id = 3"""
    )
    y.execute("PRAGMA user_version = 2")
    y.close()


def _trigger_nimet(yhteys) -> set[str]:
    return {r[0] for r in yhteys.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}


def _skeeman_triggerit() -> set[str]:
    return set(re.findall(r"CREATE TRIGGER IF NOT EXISTS (\w+)", tietokanta.SKEEMA))


@pytest.fixture
def v2(testitietokanta):
    _tee_v2(testitietokanta, [*V2_KULULAJIT, OMA_LAJI])
    return testitietokanta


def test_v2_tietokannassa_ei_ole_uutta_saraketta_eika_triggeria(v2):
    """Lähtötilan varmistus: testin v2-tietokanta on aidosti vanha."""
    y = sqlite3.connect(v2)
    sarakkeet = {r[1] for r in y.execute("PRAGMA table_info(tositteet)")}
    assert "korvaa_tosite_id" not in sarakkeet
    assert y.execute("PRAGMA user_version").fetchone()[0] == 2
    assert "korvaavuus_lukittu" not in _trigger_nimet(y)
    y.close()


def test_migraatio_nostaa_version_ja_lisaa_sarakkeen(v2):
    y = tietokanta.yhdista(v2)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    sarakkeet = {r["name"]: r for r in y.execute("PRAGMA table_info(tositteet)")}
    assert "korvaa_tosite_id" in sarakkeet
    assert sarakkeet["korvaa_tosite_id"]["type"] == "INTEGER"
    assert sarakkeet["korvaa_tosite_id"]["notnull"] == 0
    y.close()


def test_migratoitu_skeema_vastaa_tuoretta(v2, tmp_path):
    migratoitu = tietokanta.yhdista(v2)
    tuore = tietokanta.yhdista(tmp_path / "tuore.db")
    for taulu in ("tositteet", "tosite_rivit", "asetukset", "km_matkat"):
        a = {
            r["name"]: (r["type"], r["notnull"], r["pk"])
            for r in migratoitu.execute(f"PRAGMA table_info({taulu})")
        }
        b = {
            r["name"]: (r["type"], r["notnull"], r["pk"])
            for r in tuore.execute(f"PRAGMA table_info({taulu})")
        }
        assert a == b, taulu
    assert _trigger_nimet(migratoitu) == _trigger_nimet(tuore) == _skeeman_triggerit()
    assert "korvaavuus_lukittu" in _trigger_nimet(migratoitu)
    migratoitu.close()
    tuore.close()


def test_migraatio_sailyttaa_tositteet_rivit_ja_numerot(v2):
    y = tietokanta.yhdista(v2)
    kaikki = {t.id: t for t in tositteet.listaa(y)}
    assert set(kaikki) == {1, 2, 3, 4, 5}
    assert [kaikki[i].numero for i in (1, 2, 3, 4, 5)] == [
        "2026-001",
        "2026-002",
        "2026-003",
        "",
        "2025-001",
    ]
    assert [kaikki[i].tila for i in (1, 2, 3, 4, 5)] == [
        "hyväksytty",
        "hyväksytty",
        "mitätöity",
        "luonnos",
        "hyväksytty",
    ]
    assert kaikki[3].mitatoinnin_syy == "Kirjattu kahdesti"
    assert kaikki[2].laskunumero == "1001"
    assert kaikki[1].summat.verollinen == D("45.90")
    assert kaikki[1].summat.alv == D("9.33")
    assert kaikki[5].rivit[0].liiketoiminta_osuus == 50
    assert y.execute("SELECT COUNT(*) FROM tosite_rivit").fetchone()[0] == 5
    y.close()


def test_migraatio_jattaa_korvaa_linkit_tyhjiksi(v2):
    y = tietokanta.yhdista(v2)
    assert (
        y.execute("SELECT COUNT(*) FROM tositteet WHERE korvaa_tosite_id IS NOT NULL").fetchone()[0]
        == 0
    )
    for t in tositteet.listaa(y):
        assert t.korvaa_tosite_id is None
        full = tositteet.hae(y, t.id)
        assert full.korvaaja_id is None and full.korvaa_numero == ""
    y.close()


def test_migraatio_sailyttaa_yhteenvedon(v2):
    y = tietokanta.yhdista(v2)
    yv = tositteet.yhteenveto(y, 2026)
    assert yv.tulot == D("1000.00") and yv.myynnin_alv == D("255.00")
    assert yv.menot == D("36.57") and yv.vahennettava_alv == D("9.33")
    assert yv.alv_maksettava == D("245.67")
    assert yv.maksamatta == 1  # 2025-001 on maksamatta
    y.close()


def test_migraatio_sailyttaa_kayttajan_asetukset_ja_lisaa_puuttuvat(testitietokanta):
    _tee_v2(testitietokanta, kannat_2026='["24", "0"]')  # Valton muokkaama, ei oletus
    y = tietokanta.yhdista(testitietokanta)
    assert [str(k) for k in tietokanta.alv_kannat(y, 2026)] == ["24", "0"]  # ei ylikirjoitettu
    assert [str(k) for k in tietokanta.alv_kannat(y, 2025)] == ["25.5", "14", "10", "0"]
    assert tietokanta.hae_asetus(y, "km_korvaus", 2026) == "0.55"
    assert tietokanta.lukitut_vuodet(y) == set()  # uusi oletusasetus
    y.close()


def test_migraatio_taydentaa_kululajit_ja_sailyttaa_vanhat_sellaisinaan(v2):
    y = tietokanta.yhdista(v2)
    lajit = {k["nimi"]: k for k in tietokanta.kululajit(y)}
    assert set(lajit) == {k["nimi"] for k in tietokanta.OLETUSKULULAJIT} | {"Oma laji"}
    for vanha in [*V2_KULULAJIT, OMA_LAJI]:
        assert lajit[vanha["nimi"]] == vanha
    assert lajit["Yksityisotto"]["tyyppi"] == "muu"
    y.close()


def test_migraatio_ei_muuta_vanhojen_lajien_alv_lippua(testitietokanta):
    """Käyttäjän (tai vanhan oletuksen) lippu voittaa uuden oletuksen."""
    muokattu = [dict(k) for k in V2_KULULAJIT]
    muokattu[5]["alv_vahennys"] = True  # Edustuskulut
    _tee_v2(testitietokanta, muokattu)
    y = tietokanta.yhdista(testitietokanta)
    assert tietokanta.kululaji(y, "Edustuskulut")["alv_vahennys"] is True
    y.close()


def test_vanhat_tositteet_toimivat_omalla_kululajillaan_migraation_jalkeen(v2):
    y = tietokanta.yhdista(v2)
    for t in tositteet.listaa(y):
        assert tietokanta.kululaji(y, t.kululaji)["nimi"] == t.kululaji
    # Vanhan tositteen kululaji läpäisee uuden tarkistuksen: uusi samanlainen tosite käy.
    assert tositteet.tarkista(y, osto(kululaji="Oma laji", pvm=date(2026, 4, 1))) == {}
    y.close()


def test_migraation_jalkeen_numerointi_jatkuu_aukottomasti(v2):
    y = tietokanta.yhdista(v2)
    uusi26 = _kirjaa(y, osto(pvm=date(2026, 4, 1)))
    uusi25 = _kirjaa(y, osto(pvm=date(2025, 12, 28), maksupvm=None))
    assert _numero(y, uusi26) == "2026-004"  # 2026-003 oli mitätöity, numero ei vapaudu
    assert _numero(y, uusi25) == "2025-002"
    y.close()


def test_migraation_jalkeen_vanha_mitatoity_voidaan_korvata(v2):
    y = tietokanta.yhdista(v2)
    uusi = _kirjaa(y, osto(pvm=date(2026, 4, 1), vastapuoli="Kahvila", korvaa_tosite_id=3))
    assert tositteet.hae(y, uusi).korvaa_numero == "2026-003"
    assert tositteet.hae(y, 3).korvaaja_id == uusi
    y.close()


def test_migraation_jalkeen_vanhan_hyvaksytyn_linkkia_ei_voi_asettaa(v2):
    y = tietokanta.yhdista(v2)
    with pytest.raises(SQL_VIRHE, match="ei voi muuttaa"):
        y.execute("UPDATE tositteet SET korvaa_tosite_id = 3 WHERE id = 1")
    y.close()


def test_migraation_jalkeen_vanhat_suojaukset_toimivat(v2):
    y = tietokanta.yhdista(v2)
    with pytest.raises(SQL_VIRHE):
        y.execute("DELETE FROM tositteet WHERE id = 1")
    with pytest.raises(SQL_VIRHE):
        y.execute("UPDATE tositteet SET vastapuoli = 'Muu' WHERE id = 1")
    with pytest.raises(SQL_VIRHE):
        y.execute("UPDATE tositteet SET tositenumero = 99 WHERE id = 1")
    with pytest.raises(SQL_VIRHE):
        y.execute("UPDATE tosite_rivit SET verollinen = '1.00' WHERE tosite_id = 1")
    with pytest.raises(SQL_VIRHE):  # UNIQUE (vuosi, tositenumero) pitää
        y.execute(
            """INSERT INTO tositteet (vuosi, tositenumero, pvm, tyyppi, vastapuoli, kululaji,
                   lahde, tila, luotu_aika)
               VALUES (2026, 1, '2026-01-01', 'osto', 'X', 'Muut kulut', 'käsin', 'hyväksytty', 'n')"""
        )
    y.close()


def test_migraatio_jattaa_tietokannan_eheaksi(v2):
    y = tietokanta.yhdista(v2)
    assert y.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert y.execute("PRAGMA foreign_key_check").fetchall() == []
    y.close()


def test_migraatio_on_idempotentti_toisella_avauksella(v2):
    y1 = tietokanta.yhdista(v2)
    lajit = tietokanta.kululajit(y1)
    maara = y1.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0]
    y1.close()
    y2 = tietokanta.yhdista(v2)
    y3 = tietokanta.yhdista(v2)
    assert tietokanta.kululajit(y3) == lajit
    assert y3.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == maara
    assert y3.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert (
        len(
            [
                r
                for r in y3.execute("PRAGMA table_info(tositteet)")
                if r["name"] == "korvaa_tosite_id"
            ]
        )
        == 1
    )
    y2.close()
    y3.close()


def test_keskenerainen_migraatio_toipuu_uudelleenavauksessa(v2):
    """Sarake on ehditty lisätä, mutta versio on vielä 2 (esim. keskeytynyt käynnistys)."""
    y = sqlite3.connect(v2, isolation_level=None)
    y.execute("ALTER TABLE tositteet ADD COLUMN korvaa_tosite_id INTEGER REFERENCES tositteet (id)")
    y.close()
    t = tietokanta.yhdista(v2)
    assert t.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert "korvaavuus_lukittu" in _trigger_nimet(t)
    assert tositteet.hae(t, 1).numero == "2026-001"
    t.close()


def test_migraatio_tyhjalle_v2_tietokannalle(testitietokanta):
    y = sqlite3.connect(testitietokanta, isolation_level=None)
    y.executescript(SKEEMA_V2)
    y.execute("PRAGMA user_version = 2")
    y.close()
    t = tietokanta.yhdista(testitietokanta)
    assert t.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert len(tietokanta.kululajit(t)) == len(tietokanta.OLETUSKULULAJIT)
    assert _numero(t, _kirjaa(t, osto())) == "2026-001"
    t.close()


def test_sovellus_kayttaa_v2_tietokantaa_migraation_jalkeen(v2):
    asiakas = TestClient(app)
    assert asiakas.get("/").status_code == 200
    sivu = asiakas.get("/tositteet/3").text
    assert "Mitätöity" in sivu and "Kirjaa korvaava tosite" in sivu
    korvaava = asiakas.get("/tositteet/uusi?pohja=3").text
    assert _korvaa_kentta(korvaava) == "3"
    data = OSTO | {"vastapuoli": "Kahvila", "kululaji": "Muut kulut", "korvaa": "3"}
    vastaus = asiakas.post("/tositteet/uusi", data=data, follow_redirects=False)
    assert vastaus.status_code == 303
    assert "Korvaa mitätöidyn tositteen" in asiakas.get(vastaus.headers["location"]).text
    assert "Korvattu tositteella" in asiakas.get("/tositteet/3").text


def test_v2_tietokanta_jossa_lukitusta_ei_ole_ei_ole_lukossa(v2):
    y = tietokanta.yhdista(v2)
    assert tositteet.tarkista(y, osto(pvm=date(2025, 12, 28))) == {}
    tietokanta.lukitse_vuosi(y, 2025)
    assert "lukittu" in tositteet.tarkista(y, osto(pvm=date(2025, 12, 28)))["maksupvm"]
    y.close()


# =========================================================================================
# CSRF-suoja: POST toisesta isännästä estetään
# =========================================================================================

VIERAS = "http://vieras.example"


@pytest.mark.parametrize("otsake", ["Origin", "Referer"])
@pytest.mark.parametrize(
    "arvo",
    [
        VIERAS,
        VIERAS + "/lomake",
        "null",
        "http://testserver.vieras.example",
        "http://testserver@vieras.example",
    ],
)
def test_post_vieraalta_isannalta_estetaan(asiakas, testitietokanta, otsake, arvo):
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO, headers={otsake: arvo})
    assert vastaus.status_code == 403
    assert _tosite_maara(testitietokanta) == 0


def _tosite_maara(polku) -> int:
    y = tietokanta.yhdista(polku)
    try:
        return y.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0]
    finally:
        y.close()


def test_vieras_post_ei_lukitse_vuotta(asiakas, testitietokanta):
    vastaus = asiakas.post(
        "/vuodet/2025/lukitse", data={"vahvistus": "1"}, headers={"Origin": VIERAS}
    )
    assert vastaus.status_code == 403
    assert _lukitut(testitietokanta) == set()


def test_vieras_post_ei_mitatoi_eika_merkitse_maksetuksi(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO | {"maksupvm": ""})
    for osoite, data in (
        ("/tositteet/1/mitatoi", {"syy": "Virhe"}),
        ("/tositteet/1/maksettu", {"maksupvm": "2026-10-21"}),
    ):
        assert asiakas.post(osoite, data=data, headers={"Origin": VIERAS}).status_code == 403
    sivu = asiakas.get("/tositteet/1").text
    assert "Maksamatta" in sivu and "Hyväksytty" in sivu


def test_oma_origin_ja_referer_kelpaavat(asiakas):
    ok = asiakas.post("/tositteet/uusi", data=OSTO, headers={"Origin": "http://testserver"})
    assert ok.status_code == 200  # uudelleenohjaus seurattu
    toinen = asiakas.post(
        "/tositteet/uusi",
        data=OSTO | {"tallenna_silti": "1"},
        headers={"Referer": "http://testserver/tositteet/uusi"},
    )
    assert toinen.status_code == 200


def test_origin_voittaa_refererin(asiakas):
    """Origin on ensisijainen: vieras Origin ei pelastu oikealla Refererillä."""
    vastaus = asiakas.post(
        "/tositteet/uusi",
        data=OSTO,
        headers={"Origin": VIERAS, "Referer": "http://testserver/tositteet/uusi"},
    )
    assert vastaus.status_code == 403


def test_get_vieralta_isannalta_sallitaan(asiakas):
    assert asiakas.get("/", headers={"Origin": VIERAS}).status_code == 200


def test_oma_portti_on_osa_isantaa(testitietokanta):
    asiakas = TestClient(app, base_url="http://127.0.0.1:8000")
    oma = asiakas.post("/vuodet/2025/lukitse", headers={"Origin": "http://127.0.0.1:8000"})
    assert oma.status_code != 403
    toinen_portti = asiakas.post(
        "/vuodet/2025/lukitse", headers={"Origin": "http://127.0.0.1:9999"}
    )
    assert toinen_portti.status_code == 403


def test_estetty_post_ei_kuluta_tositenumeroa(asiakas):
    asiakas.post("/tositteet/uusi", data=OSTO, headers={"Origin": VIERAS})
    vastaus = asiakas.post("/tositteet/uusi", data=OSTO, follow_redirects=False)
    assert "Tallennettu tositteeksi 2026-001." in asiakas.get(vastaus.headers["location"]).text
