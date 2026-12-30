"""Km-päiväkirjan lisät 27.10.2026: matkavuorokausien tarkistus, päiväraha ilman autoajoa,
päivän ajojen kopiointi, lukitun vuoden jäädytys ja tositelistan kuukausisuodatin."""

import sqlite3
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient

from app import km, raportit, tietokanta, tositteet
from app.main import app
from tests.apu import myynti, osto

KOTI = "Koti, Espoo"
MAJOITUS = "Kalevankatu 8, Jyväskylä"


def _ajo(yhteys, pvm, lahto, kohde, lahto_aika="", paluu_aika="", km_="50", **muut):
    matka, virheet = km.lue_lomake(
        {"pvm": pvm.isoformat(), "lahto": lahto, "kohde": kohde, "km": km_,
         "tarkoitus": "Työkohde", "lahto_aika": lahto_aika, "paluu_aika": paluu_aika} | muut
    )  # fmt: skip
    assert not virheet, virheet
    return km.lisaa(yhteys, matka)


def _paiva(yhteys, pvm, vuosi=2026):
    return next(p for p in km.yhteenveto(yhteys, vuosi).paivat if p.pvm == pvm)


# --- Matkavuorokaudet ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tunnit", "minuutit", "odotus"),
    [
        (6, 0, (0, 0)),  # osapäiväraha vasta yli 6 h
        (6, 1, (0, 1)),
        (10, 0, (0, 1)),  # kokopäiväraha vasta yli 10 h
        (10, 1, (1, 0)),
        (24, 0, (1, 0)),
        (25, 59, (1, 0)),  # ylitys alle 2 h: ei lisää
        (26, 0, (1, 1)),  # ylitys vähintään 2 h: osapäiväraha
        (30, 0, (1, 1)),  # ylitys tasan 6 h: vielä osapäiväraha
        (30, 1, (2, 0)),  # ylitys yli 6 h: päiväraha
        (4 * 24 + 6, 30, (5, 0)),  # ma 8.00 – pe 14.30
    ],
)
def test_odotetut_paivarahat(tunnit, minuutit, odotus):
    assert km.odotetut_paivarahat(timedelta(hours=tunnit, minutes=minuutit)) == odotus


def test_muotoile_kesto():
    assert km.muotoile_kesto(timedelta(hours=9, minutes=30)) == "9\u00a0h 30\u00a0min"
    assert km.muotoile_kesto(timedelta(days=4, hours=6)) == "4\u00a0vrk 6\u00a0h"


def _jyvaskylan_matka(yhteys):
    """Ma 10.8. klo 8 Espoosta Jyväskylään, työpäivät siellä, pe 14.8. klo 14.30 kotiin.
    Lisäksi tavallisia päivämatkoja kotoa, jotta koti on vuoden yleisin lähtöpaikka."""
    for paiva in range(1, 7):
        _ajo(yhteys, date(2026, 7, paiva), KOTI, "Porvoo", "08:00", "09:00")
        _ajo(yhteys, date(2026, 7, paiva), "Porvoo", KOTI, "16:00", "17:00")
    _ajo(yhteys, date(2026, 8, 10), KOTI, MAJOITUS, "08:00", "11:30", "270")
    _ajo(yhteys, date(2026, 8, 10), MAJOITUS, "Työmaa", "12:00", "12:20")
    _ajo(yhteys, date(2026, 8, 10), "Työmaa", MAJOITUS, "19:50", "20:10")
    for paiva in (11, 12, 13):
        _ajo(yhteys, date(2026, 8, paiva), MAJOITUS, "Työmaa", "07:00", "07:20")
        _ajo(yhteys, date(2026, 8, paiva), "Työmaa", MAJOITUS, "17:00", "17:20")
    _ajo(yhteys, date(2026, 8, 14), MAJOITUS, KOTI.upper(), "07:50", "14:30", "270")


def test_monipaivainen_matka_lasketaan_matkavuorokausittain(yhteys):
    _jyvaskylan_matka(yhteys)
    for paiva in (10, 11, 12, 13):
        km.aseta_paivaraha(yhteys, date(2026, 8, paiva), "koko")
    km.aseta_paivaraha(yhteys, date(2026, 8, 14), "osa")
    viimeinen = _paiva(yhteys, date(2026, 8, 14))
    # Vähemmän kuin voisi: tieto, ei varoitusta (ei riskiä verotuksessa).
    assert not viimeinen.varoitus
    assert "4\u00a0vrk 6\u00a0h 30\u00a0min" in viimeinen.huomautus
    assert "enintään 5 päivärahaa. Merkitty 4 päivärahaa ja 1 osapäiväraha, eli vähemmän" in (
        viimeinen.huomautus
    )
    # Matkan muut päivät eivät ole päivämatkoja, joten niille ei lasketa omaa kestoa.
    assert _paiva(yhteys, date(2026, 8, 12)).kesto is None
    assert not _paiva(yhteys, date(2026, 8, 12)).huomautus
    assert km.yhteenveto(yhteys, 2026).paivarahavaroitukset == 0

    km.aseta_paivaraha(yhteys, date(2026, 8, 14), "koko")
    viimeinen = _paiva(yhteys, date(2026, 8, 14))
    assert not viimeinen.varoitus
    assert "merkinnät vastaavat sitä" in viimeinen.huomautus
    assert km.yhteenveto(yhteys, 2026).paivarahavaroitukset == 0


def test_monipaivainen_matka_ilman_paivarahaa_ei_varoita(yhteys):
    _jyvaskylan_matka(yhteys)
    viimeinen = _paiva(yhteys, date(2026, 8, 14))
    assert not viimeinen.varoitus and "Merkitty ei päivärahaa" in viimeinen.huomautus


def _kotipaiva(yhteys, pvm=date(2026, 7, 1)):
    _ajo(yhteys, pvm, KOTI, "Porvoo", "08:00", "09:00")
    _ajo(yhteys, pvm, "Porvoo", KOTI, "16:00", "17:00")


def test_yli_merkitty_monipaivainen_varoittaa(yhteys):
    """Ma 8.00 – ti 7.00 = 23 h: yksi päiväraha, mutta kahdelle päivälle merkitty."""
    _kotipaiva(yhteys)
    _ajo(yhteys, date(2026, 8, 10), KOTI, MAJOITUS, "08:00", "11:30")
    _ajo(yhteys, date(2026, 8, 11), MAJOITUS, KOTI, "04:00", "07:00")
    km.aseta_paivaraha(yhteys, date(2026, 8, 10), "koko")
    km.aseta_paivaraha(yhteys, date(2026, 8, 11), "koko")
    paiva = _paiva(yhteys, date(2026, 8, 11))
    assert paiva.varoitus
    assert "enintään 1 päiväraha, mutta merkitty 2 päivärahaa" in paiva.huomautus
    assert km.yhteenveto(yhteys, 2026).paivarahavaroitukset == 1
    assert raportit.veroilmoitus(yhteys, 2026).paivarahavaroitukset == 1


def test_kotiin_paattyva_paiva_ei_aloita_matkaa(yhteys):
    """2.3. vain työmaalta kotiin; seuraavat päivät ovat tavallisia päivämatkoja kotoa."""
    for paiva in (3, 4):
        _ajo(yhteys, date(2026, 3, paiva), KOTI, "Porvoo", "08:00", "09:00")
        _ajo(yhteys, date(2026, 3, paiva), "Porvoo", KOTI, "11:00", "12:00")
    _ajo(yhteys, date(2026, 3, 2), "Työmaa", KOTI, "15:00", "16:00")
    km.aseta_paivaraha(yhteys, date(2026, 3, 3), "koko")
    paiva = _paiva(yhteys, date(2026, 3, 3))
    assert paiva.kesto == timedelta(hours=4)
    assert paiva.varoitus and "edellyttää yli 10 tunnin" in paiva.huomautus
    assert not _paiva(yhteys, date(2026, 3, 2)).huomautus


def test_matka_ei_jatku_tauon_yli(yhteys):
    """Avoin matka huhtikuussa ei nielaise myöhempiä päiviä."""
    for paiva in (1, 2, 3):
        _ajo(yhteys, date(2026, 6, paiva), KOTI, "Porvoo", "08:00", "09:00")
        _ajo(yhteys, date(2026, 6, paiva), "Porvoo", KOTI, "18:00", "19:00")
    _ajo(yhteys, date(2026, 4, 1), KOTI, MAJOITUS, "08:00", "11:00")
    _ajo(yhteys, date(2026, 6, 10), MAJOITUS, KOTI, "08:00", "11:00")
    km.aseta_paivaraha(yhteys, date(2026, 6, 2), "koko")
    paiva = _paiva(yhteys, date(2026, 6, 2))
    assert paiva.kesto == timedelta(hours=11) and not paiva.varoitus


def test_valipaivat_ilman_ajoja_paivarahalla(yhteys):
    """Ma autolla kohteeseen, ti ilman autoa (päiväraha + selite), ke kotiin."""
    _kotipaiva(yhteys)
    _ajo(yhteys, date(2026, 8, 10), KOTI, MAJOITUS, "08:00", "11:30")
    _ajo(yhteys, date(2026, 8, 12), MAJOITUS, KOTI, "12:00", "15:00")
    km.aseta_paivaraha(yhteys, date(2026, 8, 11), "koko", "Työmaalla, ei autoa")
    paiva = _paiva(yhteys, date(2026, 8, 12))
    assert "2\u00a0vrk 7\u00a0h" in paiva.huomautus and "enintään 3 päivärahaa" in paiva.huomautus


def test_ajattomat_ajot_kirjausjarjestyksessa(yhteys):
    pvm = date(2026, 6, 1)
    _ajo(yhteys, pvm, KOTI, "T1", "08:00", "09:00")
    _ajo(yhteys, pvm, "T1", "T2")
    _ajo(yhteys, pvm, "T2", KOTI, "15:00", "16:00")
    km.aseta_paivaraha(yhteys, pvm, "koko")
    paiva = _paiva(yhteys, pvm)
    assert [m.lahto for m in paiva.jarjestyksessa] == [KOTI, "T1", "T2"]
    assert paiva.kesto == timedelta(hours=8) and paiva.varoitus


def test_paluu_yon_yli_samalle_paivalle(yhteys):
    """Yksi meno-paluu klo 20.00–03.00 samalle päivälle: kesto 7 h, osapäiväraha käy."""
    pvm = date(2026, 6, 1)
    _ajo(yhteys, pvm, KOTI, "Lahti", "20:00", "03:00", meno_paluu="1")
    km.aseta_paivaraha(yhteys, pvm, "osa")
    paiva = _paiva(yhteys, pvm)
    assert paiva.kesto == timedelta(hours=7) and not paiva.varoitus


def test_kesaajan_vaihto(yhteys):
    """La 24.10. 8.00 – su 25.10. 9.00: kellot siirtyvät tunnin taaksepäin, kesto 26 h."""
    _kotipaiva(yhteys)
    _ajo(yhteys, date(2026, 10, 24), KOTI, MAJOITUS, "08:00", "11:00")
    _ajo(yhteys, date(2026, 10, 25), MAJOITUS, KOTI, "06:00", "09:00")
    paiva = _paiva(yhteys, date(2026, 10, 25))
    assert "1\u00a0vrk 2\u00a0h" in paiva.huomautus
    assert "enintään 1 päiväraha ja 1 osapäiväraha" in paiva.huomautus


def test_avoin_matka_varoittaa_vain_paivarahan_kanssa(yhteys):
    _kotipaiva(yhteys)
    _ajo(yhteys, date(2026, 8, 10), KOTI, MAJOITUS, "08:00", "11:30")
    assert not _paiva(yhteys, date(2026, 8, 10)).huomautus
    km.aseta_paivaraha(yhteys, date(2026, 8, 10), "koko")
    paiva = _paiva(yhteys, date(2026, 8, 10))
    assert paiva.varoitus and "paluuta lähtöpaikkaan ei löydy" in paiva.huomautus


def test_meno_paluu_palaa_lahtopaikkaan(yhteys):
    pvm = date(2026, 6, 1)
    _ajo(yhteys, pvm, KOTI, "Porvoo", "08:00", "19:00", meno_paluu="1")
    km.aseta_paivaraha(yhteys, pvm, "koko")
    paiva = _paiva(yhteys, pvm)
    assert not paiva.varoitus and paiva.kesto == timedelta(hours=11)


def test_monipaivainen_ilman_kellonaikoja(yhteys):
    _kotipaiva(yhteys)
    _ajo(yhteys, date(2026, 8, 10), KOTI, MAJOITUS)
    _ajo(yhteys, date(2026, 8, 11), MAJOITUS, KOTI)
    km.aseta_paivaraha(yhteys, date(2026, 8, 10), "koko")
    paiva = _paiva(yhteys, date(2026, 8, 11))
    assert paiva.varoitus and "Kirjaa lähtö- ja paluuaika" in paiva.huomautus


@pytest.mark.parametrize(
    ("laji", "loppu", "varoitus"),
    [
        ("koko", "17:30", True),  # 9 h 30 min
        ("koko", "18:01", False),  # 10 h 1 min
        ("osa", "13:00", True),  # 5 h
        ("osa", "14:30", False),
        ("", "13:00", False),  # ei merkintää: ei varoitusta, Valto päättää
    ],
)
def test_paivamatkan_kesto_ja_varoitus(yhteys, laji, loppu, varoitus):
    pvm = date(2026, 6, 1)
    _ajo(yhteys, pvm, KOTI, "Porvoo", "08:00", "09:00")
    _ajo(yhteys, pvm, "Porvoo", KOTI, "16:00", loppu)
    km.aseta_paivaraha(yhteys, pvm, laji)
    paiva = _paiva(yhteys, pvm)
    assert (paiva.alku, paiva.loppu) == ("08:00", loppu)
    assert paiva.varoitus is varoitus
    if varoitus:
        assert "edellyttää yli" in paiva.huomautus


def test_paivamatka_ilman_kellonaikoja_ei_kestoa(yhteys):
    pvm = date(2026, 6, 1)
    _ajo(yhteys, pvm, KOTI, "Porvoo")
    _ajo(yhteys, pvm, "Porvoo", KOTI)
    km.aseta_paivaraha(yhteys, pvm, "koko")
    paiva = _paiva(yhteys, pvm)
    assert paiva.kesto is None and not paiva.varoitus


def test_km_sivu_nayttaa_keston_ja_huomautuksen(yhteys):
    _jyvaskylan_matka(yhteys)
    km.aseta_paivaraha(yhteys, date(2026, 8, 14), "osa")
    sivu = TestClient(app).get("/km?vuosi=2026").text
    assert 'class="kmpaiva__huomautus">' in sivu
    assert "Usean päivän matka ma 10.8. klo 08:00" in sivu
    assert "Malli" not in sivu


# --- Päiväraha ilman autoajoa ---------------------------------------------------------------


def test_paivaraha_ilman_ajoa_vaatii_selitteen(yhteys):
    pvm = date(2026, 6, 3)
    with pytest.raises(km.KmVirhe, match="selitteeseen"):
        km.aseta_paivaraha(yhteys, pvm, "koko")
    with pytest.raises(km.KmVirhe, match="selitteeseen"):
        km.aseta_paivaraha(yhteys, pvm, "koko", "   ")
    km.aseta_paivaraha(yhteys, pvm, "koko", "  Junalla   Tampereelle 7.00–19.00 ")
    assert km.paivarahaselitteet(yhteys, 2026) == {pvm: "Junalla Tampereelle 7.00–19.00"}
    # Päivän otsikon napit eivät lähetä selitettä: se säilyy.
    km.aseta_paivaraha(yhteys, pvm, "osa")
    assert _paiva(yhteys, pvm).selite == "Junalla Tampereelle 7.00–19.00"
    with pytest.raises(km.KmVirhe, match="liian pitkä"):
        km.aseta_paivaraha(yhteys, pvm, "osa", "x" * 301)
    km.aseta_paivaraha(yhteys, pvm, "")
    assert km.paivarahaselitteet(yhteys, 2026) == {}


def test_ajopaivalle_selite_on_vapaaehtoinen(yhteys):
    pvm = date(2026, 6, 1)
    _ajo(yhteys, pvm, KOTI, "Porvoo")
    km.aseta_paivaraha(yhteys, pvm, "koko")
    assert km.paivarahat(yhteys, 2026) == {pvm: "koko"}


def test_ajon_poiston_jalkeen_selitteeton_paivaraha_huomautetaan(yhteys):
    pvm = date(2026, 6, 1)
    ajo = _ajo(yhteys, pvm, KOTI, "Porvoo")
    km.aseta_paivaraha(yhteys, pvm, "koko")
    km.poista(yhteys, ajo)
    paiva = _paiva(yhteys, pvm)
    assert paiva.varoitus and "ei ole ajoja eikä selitettä" in paiva.huomautus


def test_paivaraha_ilman_ajoa_reitti(yhteys):
    asiakas = TestClient(app)
    vastaus = asiakas.post(
        "/km/paivaraha",
        data={"pvm": "2026-06-03", "laji": "osa", "selite": "", "selite_mukana": "1"},
    )
    assert vastaus.status_code == 422
    assert "Kirjoita selitteeseen" in vastaus.text
    assert 'id="paivaraha-ilman-ajoa" open' in vastaus.text  # lomake jää auki arvoineen
    vastaus = asiakas.post(
        "/km/paivaraha",
        data={"pvm": "2026-06-03", "laji": "osa", "selite": "Lento Ouluun", "selite_mukana": "1"},
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    sivu = asiakas.get("/km?vuosi=2026").text
    assert "Lento Ouluun" in sivu and 'id="paiva-2026-06-03"' in sivu


# --- Päivän ajojen kopiointi -----------------------------------------------------------------


def test_kopioi_paiva(yhteys):
    lahde, kohde = date(2026, 6, 1), date(2026, 6, 2)
    _ajo(yhteys, lahde, KOTI, "Porvoo", "07:00", "08:00", "61,5", ajoneuvo="Oma auto")
    _ajo(yhteys, lahde, "Porvoo", KOTI, "16:00", "17:00", mittari_alku="1000", mittari_loppu="1050")
    km.aseta_paivaraha(yhteys, lahde, "osa")
    assert km.kopioi_paiva(yhteys, lahde, kohde) == 2
    kopiot = sorted((m for m in km.listaa(yhteys, 2026) if m.pvm == kohde), key=lambda m: m.id)
    alkuperaiset = sorted(
        (m for m in km.listaa(yhteys, 2026) if m.pvm == lahde), key=lambda m: m.id
    )
    assert [(m.lahto, m.kohde, m.km, m.tarkoitus, m.ajoneuvo, m.lahto_aika) for m in kopiot] == [
        (m.lahto, m.kohde, m.km, m.tarkoitus, m.ajoneuvo, m.lahto_aika) for m in alkuperaiset
    ]
    assert kopiot[0].km == D("61.5")
    assert all(m.mittari_alku is None and m.mittari_loppu is None for m in kopiot)
    assert km.paivarahat(yhteys, 2026) == {lahde: "osa"}  # päiväraha ei kopioidu


def test_kopioi_paiva_kieltaytyy(yhteys):
    lahde = date(2026, 6, 1)
    _ajo(yhteys, lahde, KOTI, "Porvoo")
    _ajo(yhteys, date(2026, 6, 2), KOTI, "Lahti")
    for kohde, viesti in (
        (lahde, "eri päivä"),
        (date(2026, 6, 2), "on jo ajoja"),
        (date.today() + timedelta(days=1), "tulevaisuudessa"),
    ):
        with pytest.raises(km.KmVirhe, match=viesti):
            km.kopioi_paiva(yhteys, lahde, kohde)
    with pytest.raises(km.KmVirhe, match="ei ole ajoja"):
        km.kopioi_paiva(yhteys, date(2026, 6, 5), date(2026, 6, 6))
    assert len(km.listaa(yhteys, 2026)) == 2  # mitään ei kopioitunut


def test_kopioi_reitti(yhteys):
    _ajo(yhteys, date(2026, 6, 1), KOTI, "Porvoo")
    asiakas = TestClient(app)
    assert 'action="/km/kopioi"' in asiakas.get("/km?vuosi=2026").text
    vastaus = asiakas.post(
        "/km/kopioi", data={"lahde": "2026-06-01", "pvm": "2026-06-04"}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert vastaus.headers["location"].endswith("ilmoitus=kopioitu#paiva-2026-06-04")
    assert len(km.listaa(yhteys, 2026)) == 2
    vastaus = asiakas.post("/km/kopioi", data={"lahde": "2026-06-01", "pvm": "2026-06-04"})
    assert vastaus.status_code == 422 and "on jo ajoja" in vastaus.text
    assert asiakas.post("/km/kopioi", data={"lahde": "x", "pvm": ""}).status_code == 422


# --- Lukitun vuoden jäädytys --------------------------------------------------------------


def test_lukittu_vuosi_jaatyy_tietokannassa(yhteys):
    _ajo(yhteys, date(2025, 6, 1), KOTI, "Porvoo")
    km.aseta_paivaraha(yhteys, date(2025, 6, 1), "koko")
    korvaus = km.yhteenveto(yhteys, 2025).korvaus
    tietokanta.lukitse_vuosi(yhteys, 2025)
    kielletyt = [
        "INSERT INTO km_matkat (pvm, lahto, kohde, km, tarkoitus, luotu_aika) "
        "VALUES ('2025-06-02', 'a', 'b', '10', 'c', 'x')",
        "UPDATE km_matkat SET km = '999'",
        "DELETE FROM km_matkat",
        "UPDATE paivarahat SET laji = 'osa'",
        "DELETE FROM paivarahat",
        "INSERT INTO paivarahat (pvm, laji, luotu_aika) VALUES ('2025-06-03', 'koko', 'x')",
        "UPDATE asetukset SET arvo = '\"0.99\"' WHERE avain = 'km_korvaus' AND vuosi = 2025",
        "DELETE FROM asetukset WHERE avain = 'km_korvaus' AND vuosi = 2025",
        # Aiemman vuoden arvo voisi periytyä lukitulle vuodelle, joten sekin jäätyy.
        "INSERT INTO asetukset (avain, vuosi, arvo) VALUES ('paivarahat', 2024, "
        '\'{"kokopaiva": "50", "osapaiva": "20"}\')',
        "INSERT INTO asetukset (avain, vuosi, arvo) VALUES ('paivarahat', 2025, "
        '\'{"kokopaiva": "50", "osapaiva": "20"}\')',
    ]
    for lause in kielletyt:
        with pytest.raises(sqlite3.IntegrityError, match="(?i)lukit"):
            yhteys.execute(lause)
    assert km.yhteenveto(yhteys, 2025).korvaus == korvaus
    # Lukitsematon vuosi toimii kuten ennen.
    yhteys.execute(
        "UPDATE asetukset SET arvo = '\"0.56\"' WHERE avain = 'km_korvaus' AND vuosi = 2026"
    )
    _ajo(yhteys, date(2026, 6, 1), KOTI, "Porvoo")
    km.tallenna_mittarilukemat(yhteys, 2026, 1000, 2000)
    # Avaus ei kaadu, vaikka oletusasetuksia ei voi lisätä lukitulle vuodelle.
    yhteys.execute("PRAGMA user_version = 8")
    tietokanta.alusta(yhteys)


def test_vanha_tietokanta_saa_selitteen_ja_liipaisimet(tmp_path):
    polku = tmp_path / "v8.db"
    y = tietokanta.yhdista(polku)
    y.execute("DROP TABLE paivarahat")
    y.execute(
        "CREATE TABLE paivarahat (pvm TEXT PRIMARY KEY, laji TEXT NOT NULL "
        "CHECK (laji IN ('koko', 'osa')), luotu_aika TEXT NOT NULL)"
    )
    y.execute("INSERT INTO paivarahat VALUES ('2025-05-05', 'koko', 'x')")
    y.execute("DROP TRIGGER km_lukittu_lisays")
    y.execute("PRAGMA user_version = 8")
    y.close()
    y = tietokanta.yhdista(polku)
    assert y.execute("PRAGMA user_version").fetchone()[0] == 9
    assert km.paivarahat(y, 2025) == {date(2025, 5, 5): "koko"}
    tietokanta.lukitse_vuosi(y, 2025)
    with pytest.raises(sqlite3.IntegrityError):
        y.execute(
            "INSERT INTO km_matkat (pvm, lahto, kohde, km, tarkoitus, luotu_aika) "
            "VALUES ('2025-06-02', 'a', 'b', '10', 'c', 'x')"
        )


# --- Tositelista: kuukausisuodatin ja maksupäivä ----------------------------------------------


def test_tositelista_maksukuukausi(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti("1255.00", pvm=date(2026, 5, 28), maksupvm=date(2026, 6, 5))
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 6, 10), vastapuoli="Kesäkauppa"))
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 7, 1), vastapuoli="Heinäkauppa"))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti("10.00", maksupvm=None, vastapuoli="Avoin"))
    assert tositteet.maksukuukaudet(yhteys) == ["2026-07", "2026-06"]
    kesakuu = tositteet.listaa(yhteys, maksukuukausi="2026-06")
    assert sorted(t.vastapuoli for t in kesakuu) == ["Kesäkauppa", "Malli Energia"]
    asiakas = TestClient(app)
    sivu = asiakas.get("/tositteet?kk=2026-06").text
    assert "Kesäkauppa" in sivu and "Heinäkauppa" not in sivu and "Avoin" not in sivu
    assert '<option value="2026-06" selected>Maksettu kesäkuu 2026</option>' in sivu
    assert "maksettu kesäkuussa 2026" in sivu
    assert "<span>Maksettu</span>" in sivu
    # Maksupäivä näkyy omassa sarakkeessaan, maksamattomalla viiva.
    kaikki = asiakas.get("/tositteet").text
    assert "Maksettu </span>5.6." in kaikki
    for huono in ("2026-13", "x", "2026-6"):
        assert "Heinäkauppa" in asiakas.get(f"/tositteet?kk={huono}").text  # ei suodatusta
    tyhja = asiakas.get("/tositteet?kk=2026-01").text
    assert "Tammikuussa 2026 ei ole maksettuja tositteita" in tyhja
    osa = asiakas.get("/tositteet?kk=2026-07", headers={"HX-Request": "true"}).text
    assert "Heinäkauppa" in osa and "<h1" not in osa


def test_kuukausipaneelista_linkki_tositelistaan(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 6, 10)))
    osa = TestClient(app).get("/kuukausi?vuosi=2026&kk=6", headers={"HX-Request": "true"}).text
    assert 'href="/tositteet?kk=2026-06"' in osa


def test_mittarilukemat_jaatyvat_vain_lukitulle_vuodelle(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    km.tallenna_mittarilukemat(yhteys, 2024, 1000, 2000)  # ei periydy: aiempi vuosi sallittu
    km.tallenna_mittarilukemat(yhteys, 2026, 2000, 3000)
    with pytest.raises(km.KmVirhe, match="lukittu"):
        km.tallenna_mittarilukemat(yhteys, 2025, 1500, 2500)
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute(
            "INSERT INTO asetukset (avain, vuosi, arvo) VALUES ('auton_mittarilukemat', 2025, '{}')"
        )


def test_palautus_huomaa_muutetun_selitteen(yhteys):
    from app import varmuuskopio

    km.aseta_paivaraha(yhteys, date(2026, 6, 3), "koko", "Junalla Tampereelle")
    kopio = varmuuskopio.ota()
    assert varmuuskopio.erot(kopio.kansio) == []
    km.aseta_paivaraha(yhteys, date(2026, 6, 3), "koko", "Junalla Turkuun")
    assert any("1 päivärahamerkintää" in e for e in varmuuskopio.erot(kopio.kansio))
