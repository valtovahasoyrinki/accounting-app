import sqlite3
from datetime import date
from decimal import Decimal

import pytest

from app import tositteet
from app.alv import laske_rivi
from app.tositteet import TositeVirhe
from tests.apu import osto

D = Decimal


def test_numerointi_juoksee_vuosittain(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 1, 5)))
    b = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 1, 6)))
    c = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2025, 1, 2)))
    d = tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 10, 20)))
    numerot = [tositteet.hae(yhteys, i).numero for i in (a, b, c, d)]
    assert numerot == ["2026-001", "2026-002", "2025-001", "2026-003"]


def test_mitatointi_ei_vapauta_numeroa(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    tositteet.mitatoi(yhteys, a, "Kirjattu kahdesti")
    b = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, a).tila == "mitätöity"
    assert tositteet.hae(yhteys, a).numero == "2026-001"
    assert tositteet.hae(yhteys, b).numero == "2026-002"


def test_mitatointi_vaatii_syyn(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    with pytest.raises(TositeVirhe):
        tositteet.mitatoi(yhteys, a, "  ")


def test_mitatoityä_ei_voi_mitatoida_uudelleen(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    tositteet.mitatoi(yhteys, a, "Virhe")
    with pytest.raises(TositeVirhe):
        tositteet.mitatoi(yhteys, a, "Uudestaan")


def test_hyvaksyttya_ei_voi_poistaa(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    with pytest.raises(sqlite3.IntegrityError, match="ei voi poistaa"):
        yhteys.execute("DELETE FROM tositteet WHERE id = ?", (a,))
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("DELETE FROM tosite_rivit WHERE tosite_id = ?", (a,))


def test_hyvaksytty_on_lukittu(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("UPDATE tositteet SET vastapuoli = 'Muu' WHERE id = ?", (a,))
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("UPDATE tositteet SET tositenumero = 99 WHERE id = ?", (a,))
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("UPDATE tosite_rivit SET verollinen = '1.00' WHERE tosite_id = ?", (a,))
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("UPDATE tositteet SET tila = 'luonnos' WHERE id = ?", (a,))


def test_mitatoityä_ei_voi_palauttaa(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    tositteet.mitatoi(yhteys, a, "Virhe")
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("UPDATE tositteet SET tila = 'hyväksytty' WHERE id = ?", (a,))


def test_summat_tallentuvat_decimalina(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto(summa="45.90"))
    rivi = tositteet.hae(yhteys, a).rivit[0]
    assert rivi.verollinen == D("45.90")
    assert rivi.alv_euro == D("9.33")
    assert rivi.veroton == D("36.57")
    assert isinstance(rivi.veroton, Decimal)


def test_virheellinen_tosite_ei_tallennu_eika_vie_numeroa(yhteys):
    with pytest.raises(TositeVirhe) as virhe:
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(vastapuoli="", rivit=[]))
    assert set(virhe.value.virheet) == {"vastapuoli", "rivit"}
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, a).numero == "2026-001"
    assert len(tositteet.listaa(yhteys)) == 1


def test_vanha_alv_kanta_hylataan(yhteys):
    with pytest.raises(TositeVirhe):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(kanta="14"))


def test_myynnin_kululajin_pitaa_olla_tulo(yhteys):
    with pytest.raises(TositeVirhe):
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(tyyppi="myynti"))


def test_maksupaiva_merkitaan_kerran(yhteys):
    a = tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))
    assert tositteet.hae(yhteys, a).maksamatta
    tositteet.merkitse_maksetuksi(yhteys, a, date(2026, 4, 1))
    assert tositteet.hae(yhteys, a).maksupvm == date(2026, 4, 1)
    with pytest.raises(TositeVirhe):
        tositteet.merkitse_maksetuksi(yhteys, a, date(2026, 4, 2))
    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("UPDATE tositteet SET maksupvm = '2026-05-01' WHERE id = ?", (a,))


def _myynti(summa, pvm, maksupvm, laskunumero):
    return osto(
        laskunumero=laskunumero,
        pvm=pvm,
        maksupvm=maksupvm,
        tyyppi="myynti",
        vastapuoli="Malli Energia",
        kululaji="Myyntitulot",
        rivit=[laske_rivi("Provisio", D(summa), D("25.5"))],
    )


def test_yhteenveto_maksuperusteella(yhteys):
    # Maksettu myynti, maksamaton myynti ja joulukuun 2025 lasku, joka maksettiin tammikuussa 2026
    # (maksuperusteella 2026:n tuloa, ei 2025:n).
    tositteet.tallenna_hyvaksyttyna(
        yhteys, _myynti("1255.00", date(2026, 3, 1), date(2026, 3, 15), "1")
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, _myynti("502.00", date(2026, 10, 1), None, "2"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys, _myynti("251.00", date(2025, 12, 20), date(2026, 1, 5), "3")
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(summa="45.90"))
    edustus = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(
            kululaji="Edustuskulut",
            rivit=[laske_rivi("Lounas", D("56.75"), D("13.5"))],
        ),
    )
    mitatoity = tositteet.tallenna_hyvaksyttyna(yhteys, osto(summa="999.00"))
    tositteet.mitatoi(yhteys, mitatoity, "Testi")

    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.tulot == D("1200.00")
    assert yv.myynnin_alv == D("306.00")
    assert yv.menot == D("36.57") + D("56.75")
    assert yv.vahennettava_alv == D("9.33")
    assert yv.alv_maksettava == D("296.67")
    assert yv.maksamatta == 1
    assert tositteet.hae(yhteys, edustus).summat.verollinen == D("56.75")

    assert tositteet.yhteenveto(yhteys, 2025).tulot == D("0.00")


def test_haku(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(vastapuoli="Bauhaus", summa="45.90"))
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(vastapuoli="K-Rauta", summa="12.00"))
    assert [t.vastapuoli for t in tositteet.listaa(yhteys, "bauh")] == ["Bauhaus"]
    assert [t.vastapuoli for t in tositteet.listaa(yhteys, "45,90")] == ["Bauhaus"]
    assert [t.vastapuoli for t in tositteet.listaa(yhteys, "2026-002")] == ["K-Rauta"]
    assert len(tositteet.listaa(yhteys, "")) == 2
    assert tositteet.listaa(yhteys, vuosi=2025) == []
