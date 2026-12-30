"""Maksuperusteinen yhteenveto: vuosirajat, hyvitykset, tilat, summien täsmäys tietokantaan."""

from datetime import date
from decimal import Decimal

import pytest

from app import tositteet
from app.alv import laske_rivi
from tests.apu import luonnos, myynti, osto

D = Decimal


def _kirjaa(yhteys, *tositteet_):
    return [tositteet.tallenna_hyvaksyttyna(yhteys, t) for t in tositteet_]


def test_tyhja_tietokanta(yhteys):
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.tulot, yv.menot, yv.myynnin_alv, yv.vahennettava_alv) == (D(0), D(0), D(0), D(0))
    assert yv.alv_maksettava == D(0)
    assert yv.maksamatta == 0


# --- Vuosirajat -------------------------------------------------------------------------


def test_maksupaiva_ratkaisee_vuoden_ei_tositepaiva(yhteys):
    _kirjaa(
        yhteys,
        myynti("251.00", pvm=date(2025, 12, 20), maksupvm=date(2026, 1, 5)),
        myynti("502.00", pvm=date(2026, 1, 3), maksupvm=date(2025, 12, 30)),
    )
    v26, v25 = tositteet.yhteenveto(yhteys, 2026), tositteet.yhteenveto(yhteys, 2025)
    assert (v26.tulot, v26.myynnin_alv) == (D("200.00"), D("51.00"))
    assert (v25.tulot, v25.myynnin_alv) == (D("400.00"), D("102.00"))


@pytest.mark.parametrize(
    ("maksupvm", "vuosi", "mukana"),
    [
        (date(2025, 12, 31), 2025, True),
        (date(2025, 12, 31), 2026, False),
        (date(2026, 1, 1), 2026, True),
        (date(2026, 1, 1), 2025, False),
    ],
)
def test_vuodenvaihteen_raja_on_tarkka(yhteys, maksupvm, vuosi, mukana):
    _kirjaa(yhteys, myynti("125.50", pvm=date(2025, 12, 1), maksupvm=maksupvm))
    assert (tositteet.yhteenveto(yhteys, vuosi).tulot == D("100.00")) is mukana


def test_vuoden_ala_ja_ylaraja_kuuluvat_samaan_vuoteen(yhteys):
    _kirjaa(
        yhteys,
        myynti("125.50", pvm=date(2026, 1, 1), maksupvm=date(2026, 1, 1)),
        myynti("125.50", pvm=date(2026, 5, 1), maksupvm=date(2026, 5, 1)),
    )
    assert tositteet.yhteenveto(yhteys, 2026).tulot == D("200.00")


# --- Tilat ja tyypit --------------------------------------------------------------------


def test_luonnos_ei_vaikuta_yhteenvetoon(yhteys):
    luonnos(yhteys, myynti("1255.00"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.tulot, yv.menot, yv.myynnin_alv, yv.maksamatta) == (D(0), D(0), D(0), 0)


def test_mitatoity_ei_vaikuta_yhteenvetoon_eika_maksamattomiin(yhteys):
    a, b = _kirjaa(yhteys, myynti("1255.00"), myynti("251.00", maksupvm=None))
    tositteet.mitatoi(yhteys, a, "Virhe")
    tositteet.mitatoi(yhteys, b, "Virhe")
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.tulot, yv.myynnin_alv, yv.maksamatta) == (D(0), D(0), 0)


def test_mitatointi_poistaa_vaikutuksen_jalkikateen(yhteys):
    a, b = _kirjaa(yhteys, myynti("1255.00"), myynti("251.00"))
    assert tositteet.yhteenveto(yhteys, 2026).tulot == D("1200.00")
    tositteet.mitatoi(yhteys, a, "Virhe")
    assert tositteet.yhteenveto(yhteys, 2026).tulot == D("200.00")
    assert tositteet.hae(yhteys, a).summat.verollinen == D("1255.00")  # tiedot säilyvät


def test_muu_tyyppi_ei_vaikuta_yhteenvetoon(yhteys):
    _kirjaa(yhteys, osto(tyyppi="muu", kululaji="Oma raha yritykseen", kanta="0", summa="100.00"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.menot, yv.vahennettava_alv, yv.tulot) == (D(0), D(0), D(0))


def test_maksamattomat_lasketaan_vain_hyvaksytyista_osto_ja_myynnista(yhteys):
    _kirjaa(
        yhteys,
        osto(maksupvm=None),
        myynti(maksupvm=None),
        osto(tyyppi="muu", kululaji="Oma raha yritykseen", kanta="0", maksupvm=None),
        osto(),  # maksettu
    )
    luonnos(yhteys, osto(maksupvm=None, lahde="ai"))
    assert tositteet.yhteenveto(yhteys, 2026).maksamatta == 2


def test_maksamaton_ei_kuulu_tuloihin_ennen_maksua(yhteys):
    a = _kirjaa(yhteys, myynti("1255.00", maksupvm=None))[0]
    assert tositteet.yhteenveto(yhteys, 2026).tulot == D(0)
    tositteet.merkitse_maksetuksi(yhteys, a, date(2026, 5, 5))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.tulot, yv.myynnin_alv, yv.maksamatta) == (D("1000.00"), D("255.00"), 0)


# --- Hyvitykset, osuudet, kannat --------------------------------------------------------


def test_myyntihyvitys_vahentaa_tuloja_ja_myynnin_alvia(yhteys):
    _kirjaa(
        yhteys,
        myynti("1255.00"),
        myynti("-251.00", pvm=date(2026, 3, 10), maksupvm=date(2026, 3, 11)),
    )
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.tulot == D("800.00")
    assert yv.myynnin_alv == D("204.00")


def test_ostohyvitys_vahentaa_menoja_ja_vahennettavaa_alvia(yhteys):
    _kirjaa(yhteys, osto(summa="45.90"), osto(summa="-45.90"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.menot, yv.vahennettava_alv) == (D(0), D(0))


def test_osittainen_ostohyvitys(yhteys):
    _kirjaa(yhteys, osto(summa="100.00"), osto(summa="-25.10"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.vahennettava_alv == D("20.32") - D("5.10")
    assert yv.menot == (D("100.00") - D("20.32")) + (D("-25.10") + D("5.10"))


def test_liiketoiminnan_osuus_yhteenvedossa(yhteys):
    # Puhelin 25,10 €, ALV 5,10 €, 50 % liiketoimintaa: vähennys 2,55 €, kulu 10,00 €.
    _kirjaa(
        yhteys,
        osto(
            kululaji="Puhelin ja ohjelmistot",
            rivit=[laske_rivi("Puhelin", D("25.10"), D("25.5"), liiketoiminta_osuus=50)],
        ),
    )
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.vahennettava_alv == D("2.55")
    assert yv.menot == D("10.00")


def test_edustuksen_alv_ei_vahennetty_vaan_kulu(yhteys):
    _kirjaa(
        yhteys,
        osto(kululaji="Edustuskulut", rivit=[laske_rivi("Lounas", D("113.50"), D("13.5"))]),
    )
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.vahennettava_alv == D(0)
    assert yv.menot == D("113.50")


def test_useampi_kanta_ja_useampi_rivi_yhdessa_tositteessa(yhteys):
    _kirjaa(
        yhteys,
        osto(
            rivit=[
                laske_rivi("Polttoaine", D("60.00"), D("25.5")),
                laske_rivi("Kahvi", D("6.80"), D("13.5")),
                laske_rivi("Lehti", D("4.40"), D("10")),
            ]
        ),
    )
    yv = tositteet.yhteenveto(yhteys, 2026)
    alv = D("12.19") + D("0.81") + D("0.40")
    assert yv.vahennettava_alv == alv
    assert yv.menot == D("71.20") - alv


def test_alv_maksettava_voi_olla_negatiivinen(yhteys):
    _kirjaa(yhteys, myynti("125.50"), osto(summa="1255.00"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.alv_maksettava == D("25.50") - D("255.00")
    assert yv.alv_maksettava < 0


# --- Täsmäys tietokantaan ---------------------------------------------------------------


def test_yhteenveto_tasmaa_tietokannan_riveihin(yhteys):
    """Riippumaton laskenta suoraan SQL:llä: myynnin tulot ja ALV = maksettujen myyntirivien
    summat, ostojen vähennettävä ALV = maksettujen ostorivien ALV (täysi vähennys)."""
    _kirjaa(
        yhteys,
        myynti("1255.00", maksupvm=date(2026, 2, 1)),
        myynti("37.65", maksupvm=date(2026, 8, 1)),
        myynti("19.99", maksupvm=None),
        osto(summa="45.90"),
        osto(summa="12.34", kanta="13.5"),
        osto(summa="0.99", kanta="0"),
        osto(summa="-5.00"),
    )
    yv = tositteet.yhteenveto(yhteys, 2026)

    def summa(tyyppi, sarake):
        rivit = yhteys.execute(
            f"""SELECT r.{sarake} FROM tosite_rivit r JOIN tositteet t ON t.id = r.tosite_id
                WHERE t.tila = 'hyväksytty' AND t.tyyppi = ? AND t.maksupvm LIKE '2026-%'""",
            (tyyppi,),
        )
        return sum((D(r[0]) for r in rivit), D(0))

    assert yv.tulot == summa("myynti", "veroton")
    assert yv.myynnin_alv == summa("myynti", "alv_euro")
    assert yv.vahennettava_alv == summa("osto", "alv_euro")
    assert yv.menot == summa("osto", "veroton")
    assert yv.maksamatta == 1


def test_yhteenveto_ei_kasittele_summia_floattina(yhteys):
    for _ in range(40):
        _kirjaa(yhteys, myynti("0.10"))
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert yv.tulot + yv.myynnin_alv == D("4.00")
    assert all(isinstance(x, Decimal) for x in (yv.tulot, yv.menot, yv.myynnin_alv))
