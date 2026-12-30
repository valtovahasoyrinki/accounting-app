"""Tietokannan suojaukset: triggerit, CHECK- ja UNIQUE-rajoitteet. Käyttävät suoraa SQL:ää,
koska suojauksen pitää pitää myös silloin, kun sovelluskoodi ohitetaan."""

import sqlite3
from datetime import date

import pytest

from app import tietokanta, tositteet
from tests.apu import luonnos, osto

SQL_VIRHE = sqlite3.IntegrityError


@pytest.fixture
def hyvaksytty(yhteys):
    return tositteet.tallenna_hyvaksyttyna(yhteys, osto())


@pytest.fixture
def mitatoity(yhteys, hyvaksytty):
    tositteet.mitatoi(yhteys, hyvaksytty, "Virhe")
    return hyvaksytty


# --- Poisto -----------------------------------------------------------------------------


def test_mitatoityä_ei_voi_poistaa(yhteys, mitatoity):
    with pytest.raises(SQL_VIRHE, match="ei voi poistaa"):
        yhteys.execute("DELETE FROM tositteet WHERE id = ?", (mitatoity,))
    assert tositteet.hae(yhteys, mitatoity) is not None


def test_mitatoidyn_rivejä_ei_voi_poistaa_eika_muuttaa(yhteys, mitatoity):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("DELETE FROM tosite_rivit WHERE tosite_id = ?", (mitatoity,))
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            "UPDATE tosite_rivit SET alv_euro = '0.00' WHERE tosite_id = ?", (mitatoity,)
        )


def test_poisto_epaonnistuu_vaikka_ehto_osuu_moneen(yhteys, hyvaksytty):
    luonnos(yhteys)
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("DELETE FROM tositteet")  # sisältää hyväksytyn
    assert len(tositteet.listaa(yhteys)) == 2


def test_luonnoksen_voi_poistaa(yhteys):
    id_ = luonnos(yhteys)
    yhteys.execute("DELETE FROM tosite_rivit WHERE tosite_id = ?", (id_,))
    yhteys.execute("DELETE FROM tositteet WHERE id = ?", (id_,))
    assert tositteet.hae(yhteys, id_) is None


def test_luonnos_jolla_on_rivit_ei_poistu_ilman_rivien_poistoa(yhteys):
    id_ = luonnos(yhteys)
    with pytest.raises(SQL_VIRHE):  # viiteavain
        yhteys.execute("DELETE FROM tositteet WHERE id = ?", (id_,))


# --- Muutos -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sarake",
    ["pvm", "tyyppi", "vastapuoli", "kuvaus", "kululaji", "laskunumero", "tiedosto", "lahde"],
)
def test_hyvaksytyn_sisaltokentat_lukittu(yhteys, hyvaksytty, sarake):
    arvo = {"pvm": "2025-01-01", "tyyppi": "muu", "lahde": "ai"}.get(sarake, "muutettu")
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(f"UPDATE tositteet SET {sarake} = ? WHERE id = ?", (arvo, hyvaksytty))


def test_mitatoidun_sisaltokentat_lukittu(yhteys, mitatoity):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("UPDATE tositteet SET vastapuoli = 'x' WHERE id = ?", (mitatoity,))


def test_rivin_lisays_hyvaksyttyyn_estetty(yhteys, hyvaksytty):
    with pytest.raises(SQL_VIRHE, match="rivejä"):
        yhteys.execute(
            """INSERT INTO tosite_rivit (tosite_id, veroton, alv_prosentti, alv_euro, verollinen)
               VALUES (?, '1.00', '0', '0.00', '1.00')""",
            (hyvaksytty,),
        )


def test_rivin_lisays_mitatoityyn_estetty(yhteys, mitatoity):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            """INSERT INTO tosite_rivit (tosite_id, veroton, alv_prosentti, alv_euro, verollinen)
               VALUES (?, '1.00', '0', '0.00', '1.00')""",
            (mitatoity,),
        )


def test_luonnoksen_rivejä_voi_muuttaa(yhteys):
    id_ = luonnos(yhteys)
    yhteys.execute("UPDATE tosite_rivit SET verollinen = '50.00' WHERE tosite_id = ?", (id_,))
    assert tositteet.hae(yhteys, id_).rivit[0].verollinen == 50
    yhteys.execute("UPDATE tositteet SET vastapuoli = 'Korjattu' WHERE id = ?", (id_,))


def test_rivia_ei_voi_siirtaa_hyvaksyttyyn_tositteeseen(yhteys, hyvaksytty):
    kopio = luonnos(yhteys)
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            "UPDATE tosite_rivit SET tosite_id = ? WHERE tosite_id = ?", (hyvaksytty, kopio)
        )


def test_hyvaksytyn_rivia_ei_voi_siirtaa_pois(yhteys, hyvaksytty):
    toinen = luonnos(yhteys)
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            "UPDATE tosite_rivit SET tosite_id = ? WHERE tosite_id = ?", (toinen, hyvaksytty)
        )


@pytest.mark.parametrize("sarake", ["hyvaksytty_aika", "luotu_aika"])
def test_hyvaksymisen_aikaleimaa_ei_voi_muuttaa(yhteys, hyvaksytty, sarake):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            f"UPDATE tositteet SET {sarake} = '2020-01-01T00:00:00' WHERE id = ?", (hyvaksytty,)
        )


def test_mitatoinnin_syyta_ei_voi_ylikirjoittaa(yhteys, mitatoity):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            "UPDATE tositteet SET mitatoinnin_syy = 'Ei mitään' WHERE id = ?", (mitatoity,)
        )


# --- Numero -----------------------------------------------------------------------------


def test_numeroa_ei_voi_muuttaa_eika_nollata(yhteys, hyvaksytty):
    for lause in (
        "UPDATE tositteet SET tositenumero = NULL WHERE id = ?",
        "UPDATE tositteet SET vuosi = 2025 WHERE id = ?",
        "UPDATE tositteet SET tositenumero = tositenumero + 1 WHERE id = ?",
    ):
        with pytest.raises(SQL_VIRHE):
            yhteys.execute(lause, (hyvaksytty,))
    assert tositteet.hae(yhteys, hyvaksytty).numero == "2026-001"


def test_numeron_voi_asettaa_samaksi_arvoksi_ilman_virhetta(yhteys, hyvaksytty):
    yhteys.execute(
        "UPDATE tositteet SET tositenumero = 1, vuosi = 2026 WHERE id = ?", (hyvaksytty,)
    )


def test_mitatoidun_numeroa_ei_voi_muuttaa(yhteys, mitatoity):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("UPDATE tositteet SET tositenumero = 77 WHERE id = ?", (mitatoity,))


def test_sama_numero_samana_vuonna_estetty(yhteys, hyvaksytty):
    toinen = luonnos(yhteys)
    with pytest.raises(SQL_VIRHE, match="UNIQUE"):
        yhteys.execute(
            "UPDATE tositteet SET vuosi = 2026, tositenumero = 1 WHERE id = ?", (toinen,)
        )


def test_sama_numero_eri_vuosina_sallittu(yhteys, hyvaksytty):
    toinen = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2025, 1, 2)))
    assert tositteet.hae(yhteys, toinen).numero == "2025-001"


def test_luonnoksilla_ei_ole_numeroa_ja_niita_voi_olla_monta(yhteys):
    a, b = luonnos(yhteys), luonnos(yhteys)
    for id_ in (a, b):
        t = tositteet.hae(yhteys, id_)
        assert (t.tila, t.tositenumero, t.vuosi, t.numero) == ("luonnos", None, None, "")


def test_luonnosta_ei_voi_hyvaksya_ilman_numeroa(yhteys):
    id_ = luonnos(yhteys)
    with pytest.raises(SQL_VIRHE, match="CHECK"):
        yhteys.execute("UPDATE tositteet SET tila = 'hyväksytty' WHERE id = ?", (id_,))
    assert tositteet.hae(yhteys, id_).tila == "luonnos"


# --- Tila -------------------------------------------------------------------------------


def test_tila_ei_palaa_taaksepain(yhteys, hyvaksytty):
    with pytest.raises(SQL_VIRHE, match="tilaa"):
        yhteys.execute("UPDATE tositteet SET tila = 'luonnos' WHERE id = ?", (hyvaksytty,))
    tositteet.mitatoi(yhteys, hyvaksytty, "Virhe")
    for tila in ("luonnos", "hyväksytty"):
        with pytest.raises(SQL_VIRHE):
            yhteys.execute("UPDATE tositteet SET tila = ? WHERE id = ?", (tila, hyvaksytty))


def test_tuntematon_tila_ja_tyyppi_hylataan(yhteys, hyvaksytty):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("UPDATE tositteet SET tila = 'poistettu' WHERE id = ?", (hyvaksytty,))
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            """INSERT INTO tositteet (pvm, tyyppi, vastapuoli, kululaji, lahde, tila, luotu_aika)
               VALUES ('2026-01-01', 'lahjoitus', 'x', 'y', 'käsin', 'luonnos', 'nyt')"""
        )


def test_tuntematon_lahde_hylataan(yhteys):
    with pytest.raises(SQL_VIRHE):
        yhteys.execute(
            """INSERT INTO tositteet (pvm, tyyppi, vastapuoli, kululaji, lahde, tila, luotu_aika)
               VALUES ('2026-01-01', 'osto', 'x', 'y', 'arvaus', 'luonnos', 'nyt')"""
        )


# --- Maksupäivä -------------------------------------------------------------------------


def test_maksupvm_ei_muutu_maksetulla(yhteys, hyvaksytty):
    with pytest.raises(SQL_VIRHE, match="Maksupäivä"):
        yhteys.execute("UPDATE tositteet SET maksupvm = '2026-12-31' WHERE id = ?", (hyvaksytty,))
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("UPDATE tositteet SET maksupvm = NULL WHERE id = ?", (hyvaksytty,))


def test_maksupvm_asettuu_maksamattomaan_kerran(yhteys):
    id_ = tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))
    yhteys.execute("UPDATE tositteet SET maksupvm = '2026-04-01' WHERE id = ?", (id_,))
    with pytest.raises(SQL_VIRHE):
        yhteys.execute("UPDATE tositteet SET maksupvm = '2026-04-02' WHERE id = ?", (id_,))


# --- Rivit ja skeema --------------------------------------------------------------------


def test_osuus_rajoite_tietokannassa(yhteys):
    id_ = luonnos(yhteys)
    for osuus in (-1, 101):
        with pytest.raises(SQL_VIRHE):
            yhteys.execute(
                """INSERT INTO tosite_rivit (tosite_id, veroton, alv_prosentti, alv_euro,
                       verollinen, liiketoiminta_osuus) VALUES (?, '1.00', '0', '0.00', '1.00', ?)""",
                (id_, osuus),
            )


def test_rivi_vaatii_olemassa_olevan_tositteen(yhteys):
    with pytest.raises(SQL_VIRHE, match="FOREIGN"):
        yhteys.execute(
            """INSERT INTO tosite_rivit (tosite_id, veroton, alv_prosentti, alv_euro, verollinen)
               VALUES (999, '1.00', '0', '0.00', '1.00')"""
        )


def test_alustus_on_idempotentti_ja_sailyttaa_muokatut_asetukset(testitietokanta):
    y1 = tietokanta.yhdista(testitietokanta)
    y1.execute(
        "UPDATE asetukset SET arvo = '[\"24\", \"0\"]' WHERE avain = 'alv_kannat' AND vuosi = 2026"
    )
    y1.close()
    y2 = tietokanta.yhdista(testitietokanta)
    assert y2.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert [str(k) for k in tietokanta.alv_kannat(y2, 2026)] == ["24", "0"]
    assert (
        y2.execute(
            "SELECT COUNT(*) FROM asetukset WHERE avain = 'alv_kannat' AND vuosi = 2026"
        ).fetchone()[0]
        == 1
    )
    y2.close()


def test_triggerit_ovat_olemassa_uudelleenavatussa_tietokannassa(testitietokanta):
    y1 = tietokanta.yhdista(testitietokanta)
    id_ = tositteet.tallenna_hyvaksyttyna(y1, osto())
    y1.close()
    y2 = tietokanta.yhdista(testitietokanta)
    with pytest.raises(SQL_VIRHE):
        y2.execute("DELETE FROM tositteet WHERE id = ?", (id_,))
    y2.close()
