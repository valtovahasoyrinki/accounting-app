"""Hyväksyntä: luonnos ei ole hyväksytty, hyväksyttyä ei poisteta eikä muuteta."""

import sqlite3
from datetime import date
from decimal import Decimal

import pytest

from app import tositteet
from app.tositteet import TositeVirhe
from tests.apu import luonnos, osto


def test_ai_luonnos_on_luonnos_ilman_numeroa(yhteys):
    id_ = luonnos(yhteys, osto(lahde="ai", tiedosto="Saapuneet/bauhaus.jpg"))
    t = tositteet.hae(yhteys, id_)
    assert (t.tila, t.lahde, t.tositenumero, t.vuosi, t.hyvaksytty_aika) == (
        "luonnos",
        "ai",
        None,
        None,
        None,
    )
    assert t.rivit  # rivit säilyvät luonnoksessa


def test_luonnosta_ei_voi_mitatoida_eika_merkita_maksetuksi(yhteys):
    id_ = luonnos(yhteys, osto(maksupvm=None, lahde="ai"))
    with pytest.raises(TositeVirhe):
        tositteet.mitatoi(yhteys, id_, "Syy")
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, id_, date(2026, 5, 1))
    assert tositteet.hae(yhteys, id_).tila == "luonnos"


def test_luonnos_ei_nay_maksamattomissa(yhteys):
    luonnos(yhteys, osto(maksupvm=None, lahde="ai"))
    assert tositteet.listaa(yhteys, vain_maksamattomat=True) == []


def test_hyvaksymisessa_tulee_numero_ja_aikaleima(yhteys):
    id_ = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    t = tositteet.hae(yhteys, id_)
    assert t.tila == "hyväksytty"
    assert t.numero == "2026-001"
    assert t.hyvaksytty_aika
    assert t.mitatoity_aika is None and t.mitatoinnin_syy is None


def test_mitatointi_tallentaa_ajan_ja_syyn_mutta_sailyttaa_tiedot(yhteys):
    id_ = tositteet.tallenna_hyvaksyttyna(yhteys, osto(summa="45.90"))
    tositteet.mitatoi(yhteys, id_, "  Kirjattu kahdesti  ")
    t = tositteet.hae(yhteys, id_)
    assert t.tila == "mitätöity"
    assert t.mitatoinnin_syy == "Kirjattu kahdesti"
    assert t.mitatoity_aika
    assert t.summat.verollinen == Decimal("45.90")
    assert t.numero == "2026-001"


def test_mitatoitya_ei_voi_merkita_maksetuksi(yhteys):
    id_ = tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))
    tositteet.mitatoi(yhteys, id_, "Virhe")
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, id_, date(2026, 5, 1))
    assert tositteet.hae(yhteys, id_).maksupvm is None


def test_olematonta_tositetta_ei_voi_mitatoida_eika_maksaa(yhteys):
    with pytest.raises(TositeVirhe):
        tositteet.mitatoi(yhteys, 999, "Syy")
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, 999, date(2026, 5, 1))


def test_hyvaksyttya_ei_voi_poistaa_mitenkaan(yhteys):
    id_ = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    for lause in (
        "DELETE FROM tositteet WHERE id = ?",
        "DELETE FROM tosite_rivit WHERE tosite_id = ?",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            yhteys.execute(lause, (id_,))
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("DELETE FROM tositteet")
    assert tositteet.hae(yhteys, id_).rivit


def test_sovelluskoodissa_ei_ole_poistoa():
    """Tositteiden poistoon ei saa olla polkua sovelluskoodista (ehdoton sääntö 3)."""
    from pathlib import Path

    for tiedosto in Path("app").glob("*.py"):
        teksti = tiedosto.read_text().lower()
        assert "delete from tositteet" not in teksti, tiedosto
        assert "delete from tosite_rivit" not in teksti, tiedosto


def test_hylatty_tallennus_ei_jata_luonnosta(yhteys):
    with pytest.raises(TositeVirhe):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(vastapuoli=""))
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
