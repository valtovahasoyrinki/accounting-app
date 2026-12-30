"""Tositenumeroinnin aukottomuus, pysyvyys ja yksilöllisyys."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from app import tietokanta, tositteet
from app.tositteet import TositeVirhe
from tests.apu import luonnos, osto


def _numerot(yhteys, vuosi):
    return [
        r[0]
        for r in yhteys.execute(
            "SELECT tositenumero FROM tositteet WHERE vuosi = ? ORDER BY tositenumero", (vuosi,)
        )
    ]


def test_numerointi_on_aukoton_monen_tositteen_jalkeen(yhteys):
    for i in range(60):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 1, 1 + i % 28)))
    assert _numerot(yhteys, 2026) == list(range(1, 61))


def test_vuosisarjat_ovat_toisistaan_riippumattomia(yhteys):
    for pvm in (date(2026, 5, 1), date(2025, 5, 1), date(2026, 6, 1), date(2025, 6, 1)):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=pvm))
    assert _numerot(yhteys, 2026) == [1, 2]
    assert _numerot(yhteys, 2025) == [1, 2]


def test_vuodenvaihde_paivan_mukaan(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2025, 12, 31)))
    b = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 1, 1)))
    assert tositteet.hae(yhteys, a).numero == "2025-001"
    assert tositteet.hae(yhteys, b).numero == "2026-001"


def test_mitatoinnit_eivat_riko_aukottomuutta(yhteys):
    idt = [tositteet.tallenna_hyvaksyttyna(yhteys, osto()) for _ in range(5)]
    for i in (idt[0], idt[2], idt[4]):  # ensimmäinen, keskimmäinen ja viimeinen
        tositteet.mitatoi(yhteys, i, "Virhe")
    uusi = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, uusi).numero == "2026-006"
    assert _numerot(yhteys, 2026) == [1, 2, 3, 4, 5, 6]
    assert [tositteet.hae(yhteys, i).tila for i in idt] == [
        "mitätöity",
        "hyväksytty",
        "mitätöity",
        "hyväksytty",
        "mitätöity",
    ]


def test_kaikkien_mitatointi_ei_nollaa_laskuria(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    tositteet.mitatoi(yhteys, a, "Virhe")
    b = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    tositteet.mitatoi(yhteys, b, "Virhe")
    c = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, c).numero == "2026-003"


def test_epaonnistunut_tallennus_ei_kuluta_numeroa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    for huono in (
        osto(vastapuoli=""),
        osto(kanta="14"),
        osto(rivit=[]),
        osto(kululaji="Tuntematon"),
    ):
        with pytest.raises(TositeVirhe):
            tositteet.tallenna_hyvaksyttyna(yhteys, huono)
    b = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, b).numero == "2026-002"


def test_virhe_kesken_transaktion_perutaan_kokonaan(yhteys, monkeypatch):
    """Jos hyväksyntä kaatuu rivien lisäyksen jälkeen, ei jää luonnosta eikä rivejä, ja
    seuraava tosite saa numeron 1."""

    def kaatuu(yhteys_, tosite_id, arkistoi=None):
        raise RuntimeError("levy täynnä")

    monkeypatch.setattr(tositteet, "_hyvaksy", kaatuu)
    with pytest.raises(RuntimeError):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    monkeypatch.undo()

    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    assert yhteys.execute("SELECT COUNT(*) FROM tosite_rivit").fetchone()[0] == 0
    assert not yhteys.in_transaction
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, a).numero == "2026-001"


def test_numerointi_jatkuu_tietokannan_uudelleenavauksen_jalkeen(testitietokanta):
    y1 = tietokanta.yhdista(testitietokanta)
    tositteet.tallenna_hyvaksyttyna(y1, osto())
    tositteet.tallenna_hyvaksyttyna(y1, osto())
    y1.close()
    y2 = tietokanta.yhdista(testitietokanta)
    c = tositteet.tallenna_hyvaksyttyna(y2, osto())
    assert tositteet.hae(y2, c).numero == "2026-003"
    y2.close()


def test_luonnokset_eivat_kuluta_numeroita(yhteys):
    luonnos(yhteys)
    luonnos(yhteys)
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, a).numero == "2026-001"


def test_numero_ei_ole_riippuvainen_id_sta(yhteys):
    """Luonnosten id:t eivät saa vaikuttaa tositenumeroon."""
    luonnos(yhteys)
    luonnos(yhteys)
    luonnos(yhteys)
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, a).id == 4
    assert tositteet.hae(yhteys, a).tositenumero == 1


def test_samanaikaiset_tallennukset_eivat_tuota_duplikaatteja(yhteys, testitietokanta):
    """8 säiettä, jokaisella oma yhteys, 6 tositetta kukin: numerot 1..48 ilman aukkoja."""
    portti = threading.Barrier(8)

    def tyo(_):
        y = tietokanta.yhdista(testitietokanta)
        try:
            portti.wait()
            for _ in range(6):
                tositteet.tallenna_hyvaksyttyna(y, osto())
        finally:
            y.close()

    with ThreadPoolExecutor(max_workers=8) as pooli:
        for tulos in pooli.map(tyo, range(8)):
            assert tulos is None
    assert _numerot(yhteys, 2026) == list(range(1, 49))


def test_numeroa_ei_voi_antaa_kahdesti_suoralla_sql_lla(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        yhteys.execute(
            """INSERT INTO tositteet (vuosi, tositenumero, pvm, tyyppi, vastapuoli, kululaji,
                   lahde, tila, luotu_aika)
               VALUES (2026, 1, '2026-01-01', 'osto', 'x', 'y', 'käsin', 'hyväksytty', 'nyt')"""
        )


def test_hyvaksytty_tosite_ilman_numeroa_ei_ole_mahdollinen(yhteys):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        yhteys.execute(
            """INSERT INTO tositteet (pvm, tyyppi, vastapuoli, kululaji, lahde, tila, luotu_aika)
               VALUES ('2026-01-01', 'osto', 'x', 'y', 'käsin', 'hyväksytty', 'nyt')"""
        )


@pytest.mark.parametrize(
    ("numero", "odotettu"), [(1, "2026-001"), (42, "2026-042"), (1000, "2026-1000")]
)
def test_numeron_muotoilu(yhteys, numero, odotettu):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    t = tositteet.hae(yhteys, a)
    t.tositenumero = numero
    assert t.numero == odotettu


def test_luonnoksen_numero_on_tyhja(yhteys):
    assert tositteet.hae(yhteys, luonnos(yhteys)).numero == ""
