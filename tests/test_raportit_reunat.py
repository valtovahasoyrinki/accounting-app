"""Vaihe 5: raporttien ja Excel-viennin reunatapaukset.

Kattaa kausien summautuvuuden satunnaisdatalla, vuodenvaihteen, karkausvuoden, useamman
ALV-kannan samassa kaudessa, hyvitykset, liiketoiminnan osuuden, muu-tyyppiset ja mitätöidyt
tositteet, lukitun vuoden, itse lisätyt ja puuttuvat kululajit, Excelin sisällön (numerosolut,
summat, kaavainjektio, erikoismerkit), ison datan nopeuden ja vuosiparametrien reunat.

Satunnaisdata on aina siemenellä (Random(siemen)), joten testit toistuvat samoin.
Testit käyttävät väliaikaista tietokantaa (conftest) eivätkä kutsu Claude API:a.
Kaikilla silmukoilla on kiinteä yläraja, ja autouse-vartija keskeyttää testin 90 sekunnin kohdalla.
"""

import io
import json
import random
import re
import signal
import sqlite3
import time
import zipfile
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import km, raportit, tietokanta, tositteet, vienti
from app.alv import laske_rivi, vahennettava_alv, vahennettava_kulu
from app.main import app
from app.rahat import NOLLA, muotoile, muotoile_prosentti, pyorista
from app.raportit import Kausi
from tests.apu import luonnos, myynti, osto

D = Decimal

MENOLAJIT = [k["nimi"] for k in tietokanta.OLETUSKULULAJIT if k["tyyppi"] == "meno"]
LAJIN_VAHENNYS = {k["nimi"]: k["alv_vahennys"] for k in tietokanta.OLETUSKULULAJIT}


# --- Apuvälineet -----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def aikaraja():
    """Ikuisen silmukan vartija: keskeyttää testin 90 sekunnin jälkeen (vain Unix)."""
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def keskeyta(*_):
        raise TimeoutError("Testi kesti yli 90 s: mahdollinen ikuinen silmukka.")

    vanha = signal.signal(signal.SIGALRM, keskeyta)
    signal.alarm(90)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, vanha)


@pytest.fixture(autouse=True)
def vienti_kansio(tmp_path, monkeypatch):
    """Excel-lataus tallentaa kopion vienti-kansioon: ohjataan väliaikaiseen kansioon, vaikka
    conftest unohtuisi, ettei testi koskaan kirjoita projektin oikeaan vienti/-kansioon."""
    kansio = tmp_path / "vienti-reunat"
    monkeypatch.setenv("KIRJANPITO_VIENTI", str(kansio))
    return kansio


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app)


def _lue(yhteys, vuosi=2026):
    return load_workbook(io.BytesIO(vienti.tee_excel(yhteys, vuosi)))


def _luku(arvo):
    """Excel-solun luku Decimalina sentteihin pyöristettynä (None säilyy Nonena)."""
    return None if arvo is None else pyorista(D(repr(arvo)))


def _rivit(kirja, nimi):
    return list(kirja[nimi].iter_rows(min_row=2, values_only=True))


def _kiinteapaiva(monkeypatch, tanaan: date) -> None:
    """Kiinnittää raportit.date.today():n (muu koodi, esim. tarkista(), ei muutu)."""

    class KiinteaPaiva(date):
        @classmethod
        def today(cls):
            return tanaan

    monkeypatch.setattr(raportit, "date", KiinteaPaiva)


def _aseta(yhteys, avain: str, vuosi: int, arvo) -> None:
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES (?, ?, ?)",
        (avain, vuosi, json.dumps(arvo, ensure_ascii=False)),
    )


def _lisaa_kululaji(yhteys, nimi: str, tyyppi: str, alv_vahennys: bool) -> None:
    lajit = tietokanta.kululajit(yhteys) + [
        {"nimi": nimi, "tyyppi": tyyppi, "alv_vahennys": alv_vahennys}
    ]
    _aseta(yhteys, "kululajit", 0, lajit)


def _poista_kululaji(yhteys, nimi: str) -> None:
    """Simuloi käsin muokattua tietokantaa: laji katoaa asetuksista, tosite säilyy."""
    _aseta(yhteys, "kululajit", 0, [k for k in tietokanta.kululajit(yhteys) if k["nimi"] != nimi])


def _osto_rivilla(summa: str, kanta: str, osuus: int = 100, **muut):
    return osto(rivit=[laske_rivi("Rivi", D(summa), D(kanta), osuus)], **muut)


# Satunnaisdata. Tallennetut tositteet seurataan muistissa, jotta odotetut luvut voidaan laskea
# erikseen raporttikoodista.


def _satunnaisdata(yhteys, siemen: int, lukumaara: int = 80) -> list[dict]:
    """Kirjaa satunnaisia hyväksyttyjä tositteita 2025-01-01 … 2026-09-26 (pvm), maksupäivä
    0–45 pv myöhemmin tai puuttuu. Kanta valitaan tositteen päivän vuoden asetuksista, joten
    mukana on sekä 14 % (2025) että 13,5 % (2026). Palauttaa muistiin kirjatut tositteet."""
    rng = random.Random(siemen)
    tallennetut = []
    viimeinen_maksu = date(2026, 10, 25)
    for _ in range(lukumaara):
        pvm = date(2025, 1, 1) + timedelta(days=rng.randint(0, 633))
        maksupvm = pvm + timedelta(days=rng.randint(0, 45))
        if maksupvm > viimeinen_maksu or rng.random() < 0.12:
            maksupvm = None
        kannat = tietokanta.alv_kannat(yhteys, pvm.year)
        tyyppi = rng.choice(["myynti", "osto", "osto"])
        etumerkki = -1 if (tyyppi == "myynti" and rng.random() < 0.1) else 1
        rivit = []
        for i in range(rng.randint(1, 4)):
            summa = D(rng.randint(1, 250_000)) / 100 * etumerkki
            osuus = rng.choice([100, 100, 100, 50, 0, 33, 1]) if tyyppi == "osto" else 100
            rivit.append(laske_rivi(f"Rivi {i}", summa, rng.choice(kannat), osuus))
        if tyyppi == "myynti":
            laji = rng.choice(["Myyntitulot", "Muut tulot"])
            tosite = myynti(pvm=pvm, maksupvm=maksupvm, rivit=rivit, kululaji=laji)
        else:
            laji = rng.choice(MENOLAJIT)
            tosite = osto(pvm=pvm, maksupvm=maksupvm, rivit=rivit, kululaji=laji)
        tosite.vastapuoli = f"Vastapuoli {rng.randint(1, 30)}"
        tosite_id = tositteet.tallenna_hyvaksyttyna(yhteys, tosite)
        tallennetut.append(
            {"id": tosite_id, "tyyppi": tyyppi, "laji": laji, "maksupvm": maksupvm, "rivit": rivit}
        )
    return tallennetut


def _arkipaiva(paiva: date) -> date:
    """Viikonloppuna oleva määräpäivä siirtyy maanantaille (arkipyhiä ei huomioida)."""
    while paiva.weekday() >= 5:
        paiva += timedelta(days=1)
    return paiva


def _odotettu_alv(tallennetut: list[dict], alku: date, loppu: date) -> dict:
    """ALV-luvut laskettuna uudelleen suoraan generoiduista riveistä."""
    vero, pohja, verollinen = {}, {}, {}
    nolla = vahennettava = ulkopuolella = NOLLA
    lukumaara = 0
    for t in tallennetut:
        if t["maksupvm"] is None or not alku <= t["maksupvm"] <= loppu:
            continue
        lukumaara += 1
        for r in t["rivit"]:
            if t["tyyppi"] == "myynti":
                if r.alv_prosentti == 0 and t["laji"] != "Myyntitulot":
                    ulkopuolella += r.veroton
                elif r.alv_prosentti == 0:
                    nolla += r.veroton
                else:
                    vero[r.alv_prosentti] = vero.get(r.alv_prosentti, NOLLA) + r.alv_euro
                    pohja[r.alv_prosentti] = pohja.get(r.alv_prosentti, NOLLA) + r.veroton
                    verollinen[r.alv_prosentti] = (
                        verollinen.get(r.alv_prosentti, NOLLA) + r.verollinen
                    )
            elif LAJIN_VAHENNYS[t["laji"]]:
                vahennettava += pyorista(r.alv_euro * r.liiketoiminta_osuus / D(100))
    return {
        "vero": vero,
        "pohja": pohja,
        "verollinen": verollinen,
        "nolla": nolla,
        "ulkopuolella": ulkopuolella,
        "vahennettava": vahennettava,
        "lukumaara": lukumaara,
    }


# --- Kausi: päivämäärälogiikka ---------------------------------------------------------------


@pytest.mark.parametrize("vuosi", [2023, 2024, 2025, 2026, 2027, 2028, 2100])
def test_kausi_kaikki_kuukaudet_laskettuna_erikseen(vuosi):
    """Alku, loppu ja määräpäivä jokaiselle kuukaudelle toisella tavalla laskettuna."""
    for kk in range(1, 13):
        kausi = Kausi(vuosi, kk)
        seuraava = date(vuosi + kk // 12, kk % 12 + 1, 1)
        assert kausi.alku == date(vuosi, kk, 1)
        assert kausi.loppu == seuraava - timedelta(days=1)
        kuukausi_indeksi = vuosi * 12 + (kk - 1) + 2  # kauden jälkeinen toinen kuukausi
        nimellinen = date(kuukausi_indeksi // 12, kuukausi_indeksi % 12 + 1, 12)
        assert kausi.erapaiva == _arkipaiva(nimellinen)
        assert 0 <= (kausi.erapaiva - nimellinen).days <= 2
        assert kausi.erapaiva > kausi.loppu
        assert kausi.nimi.endswith(str(vuosi))
    koko = Kausi(vuosi)
    assert (koko.alku, koko.loppu) == (date(vuosi, 1, 1), date(vuosi, 12, 31))
    helmikuun_loppu = date(vuosi + 1, 3, 1) - timedelta(days=1)
    assert koko.erapaiva == _arkipaiva(helmikuun_loppu)
    assert koko.erapaiva.weekday() < 5


def test_karkausvuosi_helmikuu_ja_vuoden_maaraapaiva():
    assert Kausi(2024, 2).loppu == date(2024, 2, 29)
    assert Kausi(2025, 2).loppu == date(2025, 2, 28)
    assert Kausi(2100, 2).loppu == date(2100, 2, 28)  # 2100 ei ole karkausvuosi
    assert Kausi(2023).erapaiva == date(2024, 2, 29)  # torstai
    assert Kausi(2024).erapaiva == date(2025, 2, 28)  # perjantai
    assert Kausi(2025).erapaiva == date(2026, 3, 2)  # 28.2.2026 on lauantai
    assert Kausi(2099).erapaiva == date(2100, 3, 1)  # 28.2.2100 on sunnuntai (ei karkausvuosi)


def test_karkauspaivan_maksu_osuu_helmikuuhun_ja_maalis_1_maaliskuuhun(yhteys):
    # Vuoden 2024 kantoja ei ole oletusasetuksissa; lisätään (tarkistaa, että kannat tulevat
    # asetuksista, ei koodista: 24 % ei ole minkään oletusvuoden kanta).
    _aseta(yhteys, "alv_kannat", 2024, ["24", "14", "10", "0"])
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="124.00",
            kanta="24",
            pvm=date(2024, 2, 29),
            maksupvm=date(2024, 2, 29),
            laskunumero="K1",
        ),
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa="248.00",
            kanta="24",
            pvm=date(2024, 2, 29),
            maksupvm=date(2024, 3, 1),
            laskunumero="K2",
        ),
    )
    helmi = raportit.alv_raportti(yhteys, Kausi(2024, 2))
    maalis = raportit.alv_raportti(yhteys, Kausi(2024, 3))
    assert helmi.myynnin_vero == {D("24"): D("24.00")}
    assert maalis.myynnin_vero == {D("24"): D("48.00")}
    assert raportit.alv_raportti(yhteys, Kausi(2024)).myynnin_vero == {D("24"): D("72.00")}
    # Vuoden 2024 km-korvausta ei ole asetuksissa: vienti ja raportti eivät saa kaatua.
    assert raportit.veroilmoitus(yhteys, 2024).lisavahennys_enintaan is None
    assert "Veroilmoitus" in _lue(yhteys, 2024).sheetnames


@pytest.mark.parametrize(
    ("maksupvm", "kausi", "mukana"),
    [
        (date(2025, 12, 31), Kausi(2025, 12), True),
        (date(2025, 12, 31), Kausi(2026, 1), False),
        (date(2026, 1, 1), Kausi(2025, 12), False),
        (date(2026, 1, 1), Kausi(2026, 1), True),
        (date(2026, 1, 31), Kausi(2026, 1), True),
        (date(2026, 2, 1), Kausi(2026, 1), False),
        (date(2026, 2, 1), Kausi(2026, 2), True),
        (date(2025, 12, 31), Kausi(2025), True),
        (date(2026, 1, 1), Kausi(2025), False),
    ],
)
def test_kauden_rajapaivat_ovat_mukana_molemmista_paista(yhteys, maksupvm, kausi, mukana):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(pvm=date(2025, 12, 20), maksupvm=maksupvm, summa="125.50", kanta="25.5")
    )
    raportti = raportit.alv_raportti(yhteys, kausi)
    assert (raportti.tositteita == 1) is mukana
    assert (raportti.myynnin_vero_yhteensa == D("25.50")) is mukana


def test_paattynyt_ja_oletuskausi_kiinteana_paivana(yhteys, monkeypatch):
    _kiinteapaiva(monkeypatch, date(2026, 10, 26))
    assert Kausi(2026, 9).paattynyt and not Kausi(2026, 10).paattynyt
    assert raportit.oletuskausi(yhteys, 2026) == Kausi(2026, 9)  # kuukausi-ilmoittaja
    assert raportit.oletuskausi(yhteys, 2027) == Kausi(2027)  # vuosi-ilmoittaja
    assert raportit.oletuskausi(yhteys, 2028) == Kausi(2028)  # perii 2027:n asetuksen
    _aseta(yhteys, "alv_verokausi", 2025, "kuukausi")
    assert raportit.oletuskausi(yhteys, 2025) == Kausi(2025, 12)  # mennyt vuosi: joulukuu


def test_oletuskausi_vuodenvaihteessa(yhteys, monkeypatch):
    _aseta(yhteys, "alv_verokausi", 2025, "kuukausi")
    _kiinteapaiva(monkeypatch, date(2027, 1, 15))
    assert raportit.oletuskausi(yhteys, 2026) == Kausi(2026, 12)
    assert raportit.oletuskausi(yhteys, 2027) == Kausi(2027)  # 2027 on vuosi-ilmoittaja
    _kiinteapaiva(monkeypatch, date(2025, 6, 1))
    assert raportit.oletuskausi(yhteys, 2026) == Kausi(2026, 1)  # tuleva vuosi: tammikuu


def test_oletuskausi_tammikuussa_on_kuluva_tammikuu(yhteys, monkeypatch):
    """Dokumentoi nykyisen toiminnan: tammikuussa kuukausi-ilmoittajan oletus on kuluva (kesken
    oleva) tammikuu, ei edellisen vuoden joulukuu. Sivulla vuosi määrää valinnan, joten
    joulukuun löytää vuosivalinnasta."""
    _kiinteapaiva(monkeypatch, date(2026, 1, 10))
    assert raportit.oletuskausi(yhteys, 2026) == Kausi(2026, 1)


def test_kausi_paattyy_vasta_viimeisen_paivan_jalkeen(monkeypatch):
    _kiinteapaiva(monkeypatch, date(2026, 9, 30))
    assert not Kausi(2026, 9).paattynyt
    _kiinteapaiva(monkeypatch, date(2026, 10, 1))
    assert Kausi(2026, 9).paattynyt


@pytest.mark.parametrize(
    ("kausi", "odotettu"),
    [
        (Kausi(2026, 2), date(2026, 4, 13)),  # 12.4.2026 on sunnuntai
        (Kausi(2026, 3), date(2026, 5, 12)),  # tiistai, ei siirtoa
        (Kausi(2026, 7), date(2026, 9, 14)),  # 12.9.2026 on lauantai
        (Kausi(2026, 12), date(2027, 2, 12)),  # perjantai
        (Kausi(2025), date(2026, 3, 2)),  # 28.2.2026 on lauantai
    ],
)
def test_maaraapaiva_siirtyy_seuraavaan_arkipaivaan(kausi, odotettu):
    assert kausi.erapaiva == odotettu


@pytest.mark.parametrize("kk", range(1, 13))
def test_maaraapaiva_ei_ole_viikonloppuna(kk):
    assert Kausi(2026, kk).erapaiva.weekday() < 5


@pytest.mark.parametrize("arvo", ["kuukausi", "vuosi"])
def test_verokausi_hyvaksyy_vain_tunnetut_arvot(yhteys, arvo):
    _aseta(yhteys, "alv_verokausi", 2040, arvo)
    assert raportit.verokausi(yhteys, 2040) == arvo


@pytest.mark.parametrize("arvo", ["neljännes", "", None, 5, ["kuukausi"], {"a": 1}, "KUUKAUSI"])
def test_verokausi_rikkinainen_asetus_on_vuosi(yhteys, arvo):
    _aseta(yhteys, "alv_verokausi", 2040, arvo)
    assert raportit.verokausi(yhteys, 2040) == "vuosi"
    assert raportit.oletuskausi(yhteys, 2040) == Kausi(2040)


# --- Summautuvuus satunnaisella datalla ------------------------------------------------------


@pytest.mark.parametrize("siemen", [1, 2, 3])
@pytest.mark.parametrize("vuosi", [2025, 2026])
def test_vuosi_on_kuukausien_summa_ja_tasmaa_odotettuun(yhteys, siemen, vuosi):
    tallennetut = _satunnaisdata(yhteys, siemen)
    kuukaudet = [raportit.alv_raportti(yhteys, Kausi(vuosi, kk)) for kk in range(1, 13)]
    koko = raportit.alv_raportti(yhteys, Kausi(vuosi))

    kannat = {k for r in kuukaudet for k in r.myynnin_vero} | set(koko.myynnin_vero)
    for kanta in kannat:
        assert koko.myynnin_vero.get(kanta, 0) == sum(
            (r.myynnin_vero.get(kanta, NOLLA) for r in kuukaudet), NOLLA
        )
        assert koko.myynnin_veroton.get(kanta, 0) == sum(
            (r.myynnin_veroton.get(kanta, NOLLA) for r in kuukaudet), NOLLA
        )
    assert koko.vahennettava_vero == sum((r.vahennettava_vero for r in kuukaudet), NOLLA)
    assert koko.nollaverokannan_liikevaihto == sum(
        (r.nollaverokannan_liikevaihto for r in kuukaudet), NOLLA
    )
    assert koko.alvin_ulkopuolella == sum((r.alvin_ulkopuolella for r in kuukaudet), NOLLA)
    assert koko.maksettava == sum((r.maksettava for r in kuukaudet), NOLLA)
    assert koko.tositteita == sum(r.tositteita for r in kuukaudet)

    odotus = _odotettu_alv(tallennetut, date(vuosi, 1, 1), date(vuosi, 12, 31))
    assert koko.myynnin_vero == odotus["vero"]
    assert koko.myynnin_veroton == odotus["pohja"]
    assert koko.nollaverokannan_liikevaihto == odotus["nolla"]
    assert koko.alvin_ulkopuolella == odotus["ulkopuolella"]
    assert koko.vahennettava_vero == odotus["vahennettava"]
    assert koko.tositteita == odotus["lukumaara"]
    # Pyöristysinvariantti: pohja + vero = verollinen jokaisessa kannassa (ei sentin heittoa).
    for kanta, verollinen in odotus["verollinen"].items():
        assert koko.myynnin_veroton[kanta] + koko.myynnin_vero[kanta] == verollinen


@pytest.mark.parametrize("siemen", [4, 5])
@pytest.mark.parametrize("vuosi", [2025, 2026])
def test_alv_ja_veroilmoitus_ja_yhteenveto_tasmaavat(yhteys, siemen, vuosi):
    tallennetut = _satunnaisdata(yhteys, siemen)
    alv = raportit.alv_raportti(yhteys, Kausi(vuosi))
    vero = raportit.veroilmoitus(yhteys, vuosi)
    yhteenveto = tositteet.yhteenveto(yhteys, vuosi)

    # Etusivun yhteenveto ja raportit laskevat samat luvut kahdella koodipolulla.
    assert yhteenveto.tulot == vero.tuotot_yhteensa
    assert yhteenveto.menot == vero.kulut_yhteensa
    assert yhteenveto.myynnin_alv == alv.myynnin_vero_yhteensa
    assert yhteenveto.vahennettava_alv == alv.vahennettava_vero
    assert yhteenveto.alv_maksettava == alv.maksettava
    # Tuotot = ALV-raportin verottomat pohjat + 0-kannan liikevaihto + ALV-ilmoituksen
    # ulkopuolelle jätetyt 0 %:n rivit (ei saa hävitä veroilmoituksen tuotoista).
    assert vero.tuotot_yhteensa == (
        sum(alv.myynnin_veroton.values(), NOLLA)
        + alv.nollaverokannan_liikevaihto
        + alv.alvin_ulkopuolella
    )
    assert vero.tulos == vero.tuotot_yhteensa - vero.kulut_yhteensa
    assert sum(vero.kululajeittain.values(), NOLLA) == vero.tuotot_yhteensa + vero.kulut_yhteensa
    assert vero.tuntemattomat_lajit == []
    # Kauden kuukaudet yhteen: maksamattomia ei lasketa kahteen kertaan eikä unohdeta.
    maksamattomia = sum(
        1
        for t in tallennetut
        if t["maksupvm"] is None and tositteet.hae(yhteys, t["id"]).pvm.year == vuosi
    )
    assert vero.maksamattomia == alv.maksamattomia == maksamattomia


@pytest.mark.parametrize("siemen", [6, 7])
def test_tositteen_summat_tasmaavat_raportin_alvin_kanssa(yhteys, siemen):
    """Tosite.summat (rivien summa) ja raportti käyttävät samoja rivikohtaisia pyöristyksiä:
    myyntitositteiden ALV ja veroton summa täsmäävät raporttiin sentilleen."""
    tallennetut = _satunnaisdata(yhteys, siemen)
    alv_summa = veroton_summa = NOLLA
    for t in tallennetut:
        tosite = tositteet.hae(yhteys, t["id"])
        assert tosite.summat.veroton + tosite.summat.alv == tosite.summat.verollinen
        if t["tyyppi"] == "myynti" and tosite.maksupvm and tosite.maksupvm.year == 2025:
            alv_summa += tosite.summat.alv
            veroton_summa += tosite.summat.veroton
    raportti = raportit.alv_raportti(yhteys, Kausi(2025))
    assert raportti.myynnin_vero_yhteensa == alv_summa  # 0 %:n rivien ALV on 0,00
    assert veroton_summa == (
        sum(raportti.myynnin_veroton.values(), NOLLA)
        + raportti.nollaverokannan_liikevaihto
        + raportti.alvin_ulkopuolella
    )


# --- Vuodenvaihde, useampi kanta -------------------------------------------------------------


def test_14_ja_13_5_samassa_kaudessa_ja_sivulla(yhteys, asiakas):
    """Joulukuun 2025 lasku (14 %) maksetaan tammikuussa 2026, jolloin 13,5 % myynti on samassa
    kaudessa. Molemmat kannat näkyvät erikseen, vuoden 2025 luvuissa ei ole kumpaakaan."""
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            pvm=date(2025, 12, 20),
            maksupvm=date(2026, 1, 5),
            rivit=[laske_rivi("Lehti", D("114.00"), D("14"))],
        ),
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            pvm=date(2026, 1, 2),
            maksupvm=date(2026, 1, 8),
            rivit=[laske_rivi("Lehti", D("113.50"), D("13.5"))],
        ),
    )
    tammi = raportit.alv_raportti(yhteys, Kausi(2026, 1))
    assert tammi.myynnin_vero == {D("14"): D("14.00"), D("13.5"): D("13.50")}
    assert list(tammi.myynnin_vero) == [D("14"), D("13.5")]  # suurin kanta ensin
    assert tammi.myynnin_veroton == {D("14"): D("100.00"), D("13.5"): D("100.00")}
    assert raportit.alv_raportti(yhteys, Kausi(2025)).tositteita == 0
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=1").text
    assert f"Vero kotimaan myynneistä {muotoile_prosentti(D('14'))}" in sivu
    assert f"Vero kotimaan myynneistä {muotoile_prosentti(D('13.5'))}" in sivu
    otsikot = [s.value for s in _lue(yhteys)["ALV"][1] if s.value]
    kantaotsikot = [o for o in otsikot if o.startswith("Vero kotimaan")]
    assert [o.rsplit(" ", 2)[-2:] for o in kantaotsikot] == [["14", "%"], ["13,5", "%"]]


def test_ennakkomaksu_vuodenvaihteen_yli_kirjanpitovuosi_on_maksuvuosi(yhteys):
    """Maksu 31.12.2025, tosite päivätty 2.1.2026 (ennakko): kuuluu vuoden 2025 lukuihin, mutta
    tositenumero tulee vuoden 2026 sarjasta ja kanta (13,5 %) tositteen päivän vuodelta."""
    id_ = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(pvm=date(2026, 1, 2), maksupvm=date(2025, 12, 31), summa="113.50", kanta="13.5"),
    )
    assert tositteet.hae(yhteys, id_).numero == "2026-001"
    joulu = raportit.alv_raportti(yhteys, Kausi(2025, 12))
    assert joulu.myynnin_vero == {D("13.5"): D("13.50")}
    assert raportit.alv_raportti(yhteys, Kausi(2026, 1)).tositteita == 0
    assert raportit.veroilmoitus(yhteys, 2025).tuotot["Liikevaihto"] == D("100.00")
    assert raportit.veroilmoitus(yhteys, 2026).tuotot["Liikevaihto"] == 0
    rivit25 = _rivit(_lue(yhteys, 2025), "Tositteet")
    rivit26 = _rivit(_lue(yhteys, 2026), "Tositteet")
    assert [r[0] for r in rivit25] == [r[0] for r in rivit26] == ["2026-001"]
    assert rivit25[0][3] == "kyllä" and rivit26[0][3] == "ei"


def test_vuoden_2025_tosite_maksettu_2026_veroilmoitus_ja_alv(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(
            pvm=date(2025, 12, 28),
            maksupvm=date(2026, 1, 3),
            rivit=[laske_rivi("Ruuvit", D("114.00"), D("14"))],
        ),
    )
    assert raportit.alv_raportti(yhteys, Kausi(2025)).vahennettava_vero == 0
    assert raportit.alv_raportti(yhteys, Kausi(2026, 1)).vahennettava_vero == D("14.00")
    assert raportit.veroilmoitus(yhteys, 2025).kulut["Ostot"] == 0
    assert raportit.veroilmoitus(yhteys, 2026).kulut["Ostot"] == D("100.00")


# --- Hyvitykset ja kuittaus ------------------------------------------------------------------


def _lasku_ja_hyvitys(yhteys, hyvitys_summa="-255.00", hyvitys_pvm=date(2026, 3, 10)):
    lasku = tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="1255.00", pvm=date(2026, 3, 1), maksupvm=None, laskunumero="H1")
    )
    hyvitys = tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            summa=hyvitys_summa,
            pvm=hyvitys_pvm,
            maksupvm=None,
            laskunumero="H2",
            hyvitettava_laskunumero="H1",
        ),
    )
    return lasku, hyvitys


def test_hyvitys_kuitataan_laskun_maksupaivalle_ja_netottuu(yhteys):
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys)
    # Ennen maksua kumpikaan ei ole luvuissa; molemmat ovat maksamattomia.
    ennen = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert ennen.tositteita == 0 and ennen.maksamattomia == 2
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 3, 20))
    assert tositteet.hae(yhteys, hyvitys).maksupvm == date(2026, 3, 20)
    maalis = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    # Lasku: vero 255,00 / pohja 1000,00. Hyvitys −255,00: vero −51,81 / pohja −203,19.
    assert maalis.myynnin_vero == {D("25.5"): D("203.19")}
    assert maalis.myynnin_veroton == {D("25.5"): D("796.81")}
    assert maalis.tositteita == 2 and maalis.maksamattomia == 0
    assert raportit.veroilmoitus(yhteys, 2026).tuotot["Liikevaihto"] == D("796.81")


def test_myohemmin_paivattu_hyvitys_ei_kuittaudu_ja_antaa_palautuksen(yhteys, asiakas):
    lasku, hyvitys = _lasku_ja_hyvitys(yhteys, hyvitys_pvm=date(2026, 4, 5))
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 3, 20))
    assert tositteet.hae(yhteys, hyvitys).maksupvm is None  # ei voi sisältyä jo tehtyyn maksuun
    assert raportit.alv_raportti(yhteys, Kausi(2026, 3)).myynnin_vero == {D("25.5"): D("255.00")}
    assert raportit.alv_raportti(yhteys, Kausi(2026, 4)).maksamattomia == 1
    tositteet.merkitse_maksetuksi(yhteys, hyvitys, date(2026, 4, 6))
    huhti = raportit.alv_raportti(yhteys, Kausi(2026, 4))
    assert huhti.myynnin_vero == {D("25.5"): D("-51.81")}
    assert huhti.maksettava == D("-51.81")
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=4").text
    assert "Palautukseen oikeuttava vero" in sivu
    assert muotoile(D("51.81")) in sivu  # palautus näytetään positiivisena
    assert muotoile(D("-51.81")) in sivu  # myynnin vero kannassa negatiivisena


def test_taysi_hyvitys_nollaa_veron_ja_pohjan(yhteys, asiakas):
    lasku, _ = _lasku_ja_hyvitys(yhteys, hyvitys_summa="-1255.00")
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 3, 20))
    maalis = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert maalis.myynnin_vero == {D("25.5"): D("0.00")}
    assert maalis.myynnin_veroton == {D("25.5"): D("0.00")}
    assert maalis.maksettava == 0
    assert raportit.veroilmoitus(yhteys, 2026).tuotot_yhteensa == 0
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=3").text
    assert "Maksettava vero" in sivu and "Palautukseen" not in sivu


def test_vuoden_2025_lasku_hyvitetaan_2026_14_prosentilla(yhteys, asiakas):
    """Hyvitys oikaisee alkuperäistä myyntiä, joten sen kanta (14 %) on sallittu vuonna 2026.
    Samassa kuussa on 13,5 % myyntiä: kannat pysyvät erillään ja 14 % on negatiivinen."""
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            pvm=date(2025, 12, 10),
            maksupvm=date(2025, 12, 20),
            laskunumero="V25",
            rivit=[laske_rivi("Lehti", D("114.00"), D("14"))],
        ),
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            pvm=date(2026, 2, 3),
            maksupvm=date(2026, 2, 3),
            laskunumero="V26",
            hyvitettava_laskunumero="V25",
            rivit=[laske_rivi("Lehti", D("-57.00"), D("14"))],
        ),
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            pvm=date(2026, 2, 4),
            maksupvm=date(2026, 2, 4),
            rivit=[laske_rivi("Lehti", D("113.50"), D("13.5"))],
        ),
    )
    helmi = raportit.alv_raportti(yhteys, Kausi(2026, 2))
    assert helmi.myynnin_vero == {D("14"): D("-7.00"), D("13.5"): D("13.50")}
    assert helmi.myynnin_veroton == {D("14"): D("-50.00"), D("13.5"): D("100.00")}
    assert helmi.maksettava == D("6.50")
    assert asiakas.get("/raportit?vuosi=2026&kausi=2").status_code == 200
    assert vienti.tee_excel(yhteys, 2026)[:2] == b"PK"


def test_ostohyvitys_pienentaa_vahennettavaa_alvia_ja_kuluja(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, _osto_rivilla("125.50", "25.5"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys, _osto_rivilla("-25.10", "25.5", vastapuoli="Bauhaus hyvitys")
    )
    alv = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert alv.vahennettava_vero == D("20.40")  # 25,50 − 5,10
    assert alv.maksettava == D("-20.40")
    assert raportit.veroilmoitus(yhteys, 2026).kulut["Ostot"] == D("80.00")  # 100,00 − 20,00


# --- Liiketoiminnan osuus ---------------------------------------------------------------------


@pytest.mark.parametrize("osuus", [0, 1, 25, 33, 50, 99, 100])
def test_liiketoiminnan_osuus_alv_ja_kulu(yhteys, osuus):
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        _osto_rivilla("29.90", "25.5", osuus, kululaji="Puhelin ja ohjelmistot"),
    )
    alv_euro = pyorista(D("29.90") * D("25.5") / D("125.5"))  # 6,08
    odotettu_alv = pyorista(alv_euro * osuus / D(100))
    odotettu_kulu = pyorista(D("29.90") * osuus / D(100)) - odotettu_alv
    alv = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    vero = raportit.veroilmoitus(yhteys, 2026)
    assert alv.vahennettava_vero == odotettu_alv
    assert vero.kulut["Muut vähennyskelpoiset kulut"] == odotettu_kulu
    assert odotettu_kulu >= 0
    assert alv.tositteita == 1  # myös 0 %:n tosite on mukana lukumäärässä
    if osuus == 0:
        assert alv.vahennettava_vero == 0 and vero.kulut_yhteensa == 0
        assert vero.kululajeittain == {"Puhelin ja ohjelmistot": D("0.00")}


def test_osuus_nolla_henkilon_autokulut_ei_kasvata_autokuluja(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        _osto_rivilla("62.40", "25.5", 0, kululaji="Henkilöauton kulut"),
    )
    km.lisaa(yhteys, km.Matka(date(2026, 3, 1), "A", "B", D("100"), "Asiakas"))
    vero = raportit.veroilmoitus(yhteys, 2026)
    assert vero.autokulut == 0
    assert vero.lisavahennys_enintaan == D("55.00")


def test_autokulut_osuudella_ja_lisavahennys_ei_mene_negatiiviseksi(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, _osto_rivilla("100.00", "25.5", 50, kululaji="Henkilöauton kulut")
    )
    km.lisaa(yhteys, km.Matka(date(2026, 3, 1), "A", "B", D("10"), "Asiakas"))
    vero = raportit.veroilmoitus(yhteys, 2026)
    assert vero.autokulut == D("50.00")  # ALV:tä ei vähennetä, 50 % verollisesta
    assert vero.lisavahennys_enintaan == 0  # 10 km × 0,55 = 5,50 < 50,00
    km.lisaa(yhteys, km.Matka(date(2026, 3, 2), "A", "B", D("0.5"), "Asiakas"))
    assert raportit.veroilmoitus(yhteys, 2026).lisavahennys_enintaan == 0


# --- Muu-tyyppi, mitätöidyt, luonnokset -------------------------------------------------------


def test_muu_tyyppi_ei_vaikuta_raportteihin_mutta_nakyy_excelissa(yhteys):
    for laji, summa in (("Oma raha yritykseen", "500"), ("Yksityisotto", "-120")):
        tositteet.tallenna_hyvaksyttyna(
            yhteys,
            osto(
                tyyppi="muu",
                kululaji=laji,
                rivit=[laske_rivi("", D(summa), D("0"))],
                pvm=date(2026, 3, 10),
                maksupvm=date(2026, 3, 10),
            ),
        )
    tositteet.tallenna_hyvaksyttyna(  # maksamaton muu ei ole "maksamaton" ALV-varoituksessa
        yhteys,
        osto(
            tyyppi="muu",
            kululaji="Oma raha yritykseen",
            rivit=[laske_rivi("", D("50"), D("0"))],
            maksupvm=None,
        ),
    )
    alv = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    vero = raportit.veroilmoitus(yhteys, 2026)
    assert (alv.tositteita, alv.maksamattomia) == (0, 0)
    assert alv.maksettava == 0
    assert vero.tuotot_yhteensa == 0 and vero.kulut_yhteensa == 0 and vero.kululajeittain == {}
    assert vero.maksamattomia == 0
    kirja = _lue(yhteys)
    rivit = _rivit(kirja, "Tositteet")
    assert len(rivit) == 3 and {r[3] for r in rivit} == {"ei"}
    assert {r[4] for r in rivit} == {"Muu"}
    muu_rivit = _rivit(kirja, "Rivit")
    assert len(muu_rivit) == 3
    assert all(r[12] is None and r[13] is None for r in muu_rivit)  # ei vähennettävää ALV:tä
    assert {r[3] for r in muu_rivit} == {"ei"}
    assert _luku(muu_rivit[1][8]) == D("-120.00")


def test_mitatoity_ei_vaikuta_ja_korvaava_lasketaan_kerran(yhteys):
    ensimmainen = tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="M1"))
    ennen = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert ennen.myynnin_vero == {D("25.5"): D("255.00")}
    tositteet.mitatoi(yhteys, ensimmainen, "Väärä summa")
    assert raportit.alv_raportti(yhteys, Kausi(2026, 3)).tositteita == 0
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="627.50", laskunumero="M1", korvaa_tosite_id=ensimmainen),
    )
    jalkeen = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert jalkeen.myynnin_vero == {D("25.5"): D("127.50")} and jalkeen.tositteita == 1
    assert raportit.veroilmoitus(yhteys, 2026).tuotot["Liikevaihto"] == D("500.00")
    rivit = _rivit(_lue(yhteys), "Tositteet")
    assert [(r[5], r[3]) for r in rivit] == [("mitätöity", "ei"), ("hyväksytty", "kyllä")]
    assert rivit[0][17] == "Väärä summa"


def test_mitatoity_maksamaton_ei_ole_enaa_varoituksessa(yhteys):
    maksamaton = tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))
    assert raportit.alv_raportti(yhteys, Kausi(2026, 3)).maksamattomia == 1
    tositteet.mitatoi(yhteys, maksamaton, "Kahdesti")
    assert raportit.alv_raportti(yhteys, Kausi(2026, 3)).maksamattomia == 0
    assert raportit.veroilmoitus(yhteys, 2026).maksamattomia == 0


def test_mitatointi_kauden_jalkeen_poistaa_tositteen_luvuista(yhteys):
    tosite = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    ennen = raportit.alv_raportti(yhteys, Kausi(2026, 3)).vahennettava_vero
    assert ennen == D("9.33")
    tositteet.mitatoi(yhteys, tosite, "Virhe")
    assert raportit.alv_raportti(yhteys, Kausi(2026, 3)).vahennettava_vero == 0
    assert raportit.alv_raportti(yhteys, Kausi(2026)).vahennettava_vero == 0


def test_luonnos_ei_ole_raporteissa_eika_excelissa(yhteys):
    luonnos(yhteys, osto(lahde="ai"))
    assert raportit.alv_raportti(yhteys, Kausi(2026, 3)).tositteita == 0
    assert raportit.alv_raportti(yhteys, Kausi(2026, 3)).maksamattomia == 0
    assert raportit.veroilmoitus(yhteys, 2026).kulut_yhteensa == 0
    assert _rivit(_lue(yhteys), "Tositteet") == []
    assert _rivit(_lue(yhteys), "Rivit") == []


# --- Lukittu vuosi ----------------------------------------------------------------------------


def test_lukitus_ei_muuta_lukuja_ja_sivu_toimii(yhteys, asiakas):
    _satunnaisdata(yhteys, 11, 40)
    ennen_alv = raportit.alv_raportti(yhteys, Kausi(2025))
    ennen_vero = raportit.veroilmoitus(yhteys, 2025)
    ennen_excel = _rivit(_lue(yhteys, 2025), "ALV")
    tietokanta.lukitse_vuosi(yhteys, 2025)
    assert raportit.alv_raportti(yhteys, Kausi(2025)) == ennen_alv
    assert raportit.veroilmoitus(yhteys, 2025) == ennen_vero
    assert _rivit(_lue(yhteys, 2025), "ALV") == ennen_excel
    assert asiakas.get("/raportit?vuosi=2025").status_code == 200
    assert asiakas.get("/raportit/2025/excel").status_code == 200


def test_lukitulla_vuodella_pvm_mutta_maksu_uutena_vuonna_kuuluu_uuteen_vuoteen(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    lasku = tositteet.tallenna_hyvaksyttyna(  # maksamaton saa olla lukitun vuoden päivällä
        yhteys, myynti(pvm=date(2025, 12, 20), maksupvm=None, laskunumero="L1")
    )
    assert raportit.veroilmoitus(yhteys, 2025).maksamattomia == 1
    tositteet.merkitse_maksetuksi(yhteys, lasku, date(2026, 1, 10))
    assert raportit.veroilmoitus(yhteys, 2025).maksamattomia == 0
    assert raportit.veroilmoitus(yhteys, 2025).tuotot["Liikevaihto"] == 0
    assert raportit.veroilmoitus(yhteys, 2026).tuotot["Liikevaihto"] == D("1000.00")


# --- Kululajit ---------------------------------------------------------------------------------


def test_itse_lisatyt_lajit_menevat_oikeisiin_kohtiin_ja_varoitetaan_kerran(yhteys):
    _lisaa_kululaji(yhteys, "Lehtitilaukset", "meno", True)
    _lisaa_kululaji(yhteys, "Apuraha", "tulo", False)
    _lisaa_kululaji(yhteys, "Sakot", "meno", False)
    _lisaa_kululaji(yhteys, "Lahjoitus", "muu", False)
    for _ in range(2):  # kaksi samaa lajia: varoitus kerran
        tositteet.tallenna_hyvaksyttyna(
            yhteys,
            _osto_rivilla("11.00", "10", kululaji="Lehtitilaukset", vastapuoli=f"L{_}"),
        )
    tositteet.tallenna_hyvaksyttyna(yhteys, _osto_rivilla("20.00", "0", kululaji="Sakot"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="300.00", kanta="0", kululaji="Apuraha", laskunumero="A1")
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(
            tyyppi="muu",
            kululaji="Lahjoitus",
            rivit=[laske_rivi("", D("5"), D("0"))],
            pvm=date(2026, 3, 11),
        ),
    )
    vero = raportit.veroilmoitus(yhteys, 2026)
    assert vero.tuntemattomat_lajit == ["Apuraha", "Lehtitilaukset", "Sakot"]
    assert vero.tuotot == {"Liikevaihto": D("0.00"), "Muut tuotot": D("300.00")}
    assert vero.kulut["Muut vähennyskelpoiset kulut"] == D("40.00")  # 2 × 10,00 + 20,00
    assert vero.kululajeittain["Lehtitilaukset"] == D("20.00")
    alv = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert alv.vahennettava_vero == D("2.00")  # vain Lehtitilaukset; Sakot ilman ALV-vähennystä
    # Apuraha ei ole Myyntitulot, joten sen 0 %:n rivi ei mene 0-kannan liikevaihtoon vaan
    # "ALV:n ulkopuolella"-varoitukseen.
    assert alv.nollaverokannan_liikevaihto == 0
    assert alv.alvin_ulkopuolella == D("300.00")


def test_kululajin_nimi_html_pakenee_sivulla(yhteys, asiakas):
    nimi = "<script>alert(1)</script>"
    _lisaa_kululaji(yhteys, nimi, "meno", True)
    tositteet.tallenna_hyvaksyttyna(yhteys, _osto_rivilla("12.40", "25.5", kululaji=nimi))
    sivu = asiakas.get("/raportit?vuosi=2026").text
    assert nimi not in sivu
    assert "&lt;script&gt;" in sivu


def _poistunut_kululaji(yhteys):
    """Tosite, jonka kululaji on poistunut asetuksista (käsin muokattu tietokanta)."""
    _lisaa_kululaji(yhteys, "Poistuva laji", "meno", True)
    tositteet.tallenna_hyvaksyttyna(
        yhteys, _osto_rivilla("12.40", "25.5", kululaji="Poistuva laji")
    )
    _poista_kululaji(yhteys, "Poistuva laji")


def test_puuttuva_kululaji_ei_kaada_raportteja_vaan_varoittaa(yhteys, asiakas):
    _poistunut_kululaji(yhteys)
    alv = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    vero = raportit.veroilmoitus(yhteys, 2026)
    assert alv.tositteita == 1 and alv.vahennettava_vero == 0  # ei vähennystä ilman tietoa
    assert vero.tuntemattomat_lajit == ["Poistuva laji"]
    assert vero.kulut["Muut vähennyskelpoiset kulut"] == D("12.40")  # kulu verollisena
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=3")
    assert sivu.status_code == 200 and "Poistuva laji" in sivu.text


def test_puuttuva_kululaji_ei_kaada_excelia(yhteys, asiakas):
    _poistunut_kululaji(yhteys)
    vastaus = asiakas.get("/raportit/2026/excel")
    assert vastaus.status_code == 200
    rivit = _rivit(load_workbook(io.BytesIO(vastaus.content)), "Rivit")
    assert rivit[0][5] == "Poistuva laji" and _luku(rivit[0][12]) == 0


def test_puuttuva_kululaji_ei_kaada_etusivun_yhteenvetoa(yhteys):
    _poistunut_kululaji(yhteys)
    yhteenveto = tositteet.yhteenveto(yhteys, 2026)
    assert yhteenveto.menot == raportit.veroilmoitus(yhteys, 2026).kulut_yhteensa


# --- Excel: rakenne, numerot ja summat --------------------------------------------------------


def test_excelin_rahasolut_ovat_numeroita_kaikissa_valilehdissa(yhteys):
    _satunnaisdata(yhteys, 21, 40)
    kirja = _lue(yhteys, 2026)
    rahasarakkeet = {
        "Tositteet": [13, 14, 15],
        "Rivit": [9, 10, 11, 13, 14],
    }
    for lehti, sarakkeet in rahasarakkeet.items():
        for rivi in kirja[lehti].iter_rows(min_row=2):
            for sarake in sarakkeet:
                solu = rivi[sarake - 1]
                if solu.value is not None:
                    assert solu.data_type == "n", (lehti, solu.coordinate, solu.value)
                    assert isinstance(solu.value, (int, float))
                    assert solu.number_format == vienti.RAHA
    alv = kirja["ALV"]
    for rivi in alv.iter_rows(min_row=2, max_row=14, min_col=3):
        for solu in rivi:
            assert solu.data_type == "n" and isinstance(solu.value, (int, float)), solu.coordinate
    for rivi in kirja["Veroilmoitus"].iter_rows(min_row=2, min_col=2, max_col=2):
        assert all(s.data_type in ("n", "s") for s in rivi)
        assert not any(isinstance(s.value, str) for s in rivi)  # luvut eivät ole tekstiä


def test_excelin_paivamaarat_ovat_paivamaaria(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 3, 10), maksupvm=None))
    rivi = list(_lue(yhteys)["Tositteet"].iter_rows(min_row=2))[0]
    assert rivi[1].value.date() == date(2026, 3, 10) and rivi[1].number_format == vienti.PVM
    assert rivi[2].value is None  # maksamaton: tyhjä solu, ei tekstiä
    assert rivi[3].value == "ei"


def test_excelin_suuret_summat_sailyvat_sentilleen(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(summa="999999999.99", kanta="25.5", laskunumero="ISO1")
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(summa="-0.01", kanta="25.5", laskunumero="ISO2"))
    rivi = _rivit(_lue(yhteys), "Tositteet")
    assert _luku(rivi[0][14]) == D("999999999.99")
    assert _luku(rivi[1][14]) == D("-0.01")
    assert _luku(rivi[1][12]) == D("-0.01") and _luku(rivi[1][13]) == D("0.00")


@pytest.mark.parametrize("siemen", [31, 32])
def test_excel_tasmaa_tietokantaan_ja_raporteihin(yhteys, siemen):
    tallennetut = _satunnaisdata(yhteys, siemen)
    vuosi = 2026
    kirja = _lue(yhteys, vuosi)
    tosite_rivit = _rivit(kirja, "Tositteet")

    # 1. Tositteet-välilehti vs. tietokanta (SQL, ei sovelluskoodia).
    tietokanta_summat = yhteys.execute(
        """SELECT COUNT(DISTINCT t.id) AS lkm, r.v AS v FROM tositteet t JOIN
           (SELECT tosite_id, SUM(CAST(verollinen AS REAL)) AS v FROM tosite_rivit
            GROUP BY tosite_id) r ON r.tosite_id = t.id
           WHERE t.tila <> 'luonnos' AND (substr(t.pvm, 1, 4) = '2026'
             OR substr(t.maksupvm, 1, 4) = '2026')"""
    ).fetchone()
    assert len(tosite_rivit) == tietokanta_summat["lkm"]
    sql_rivit = yhteys.execute(
        """SELECT r.verollinen, r.veroton, r.alv_euro FROM tosite_rivit r JOIN tositteet t
           ON t.id = r.tosite_id WHERE t.tila <> 'luonnos'
           AND (substr(t.pvm, 1, 4) = '2026' OR substr(t.maksupvm, 1, 4) = '2026')"""
    ).fetchall()
    assert sum((_luku(r[14]) for r in tosite_rivit), NOLLA) == sum(
        (D(r["verollinen"]) for r in sql_rivit), NOLLA
    )
    assert sum((_luku(r[12]) for r in tosite_rivit), NOLLA) == sum(
        (D(r["veroton"]) for r in sql_rivit), NOLLA
    )
    assert sum((_luku(r[13]) for r in tosite_rivit), NOLLA) == sum(
        (D(r["alv_euro"]) for r in sql_rivit), NOLLA
    )
    for r in tosite_rivit:  # jokaisella tositteella veroton + ALV = verollinen
        assert _luku(r[12]) + _luku(r[13]) == _luku(r[14])

    # 2. Rivit-välilehti: rivisummat = tositteen summat, ja "mukana"-merkintä on sama kuin
    #    Tositteet-välilehdellä.
    rivit_lehti = _rivit(kirja, "Rivit")
    summa_numerolla: dict[str, Decimal] = {}
    for r in rivit_lehti:
        summa_numerolla[r[0]] = summa_numerolla.get(r[0], NOLLA) + _luku(r[10])
        assert _luku(r[8]) + _luku(r[9]) == _luku(r[10])
    for r in tosite_rivit:
        assert summa_numerolla[r[0]] == _luku(r[14])
    mukana_tositteilla = {r[0]: r[3] for r in tosite_rivit}
    assert all(mukana_tositteilla[r[0]] == r[3] for r in rivit_lehti)

    # 3. "Mukana vuoden luvuissa" -tositteet täsmäävät ALV- ja veroilmoitus-lukuihin.
    mukana = {r[0] for r in tosite_rivit if r[3] == "kyllä"}
    alv = raportit.alv_raportti(yhteys, Kausi(vuosi))
    vero = raportit.veroilmoitus(yhteys, vuosi)
    assert len(mukana) == alv.tositteita
    mukana_rivit = [r for r in rivit_lehti if r[3] == "kyllä"]
    assert sum((_luku(r[12]) for r in mukana_rivit if r[12] is not None), NOLLA) == (
        alv.vahennettava_vero
    )
    assert sum((_luku(r[13]) for r in mukana_rivit if r[13] is not None), NOLLA) == (
        vero.kulut_yhteensa
    )
    assert sum((_luku(r[8]) for r in mukana_rivit if r[4] == "Myynti"), NOLLA) == (
        vero.tuotot_yhteensa
    )
    odotus = _odotettu_alv(tallennetut, date(vuosi, 1, 1), date(vuosi, 12, 31))
    assert alv.vahennettava_vero == odotus["vahennettava"]


def _alv_kannat_otsikoista(taulukko) -> list[Decimal]:
    otsikko = [s.value for s in taulukko[1]]
    return [D(t.split(" ")[3].replace(",", ".")) for t in otsikko if t and "Vero kotimaan" in t]


@pytest.mark.parametrize("siemen", [41, 42])
def test_excelin_alv_valilehti_tasmaa_raporttiin_ja_vuosirivi_summaan(yhteys, siemen):
    _satunnaisdata(yhteys, siemen)
    taulukko = _lue(yhteys, 2026)["ALV"]
    kannat = _alv_kannat_otsikoista(taulukko)
    assert kannat == sorted(kannat, reverse=True) and len(kannat) >= 1
    rivit = list(taulukko.iter_rows(min_row=2, max_row=14, values_only=True))
    assert [r[0] for r in rivit[:2]] == ["tammikuu 2026", "helmikuu 2026"]
    assert rivit[-1][0] == "vuosi 2026"
    for kausi_rivi, kk in zip(rivit, [*range(1, 13), None], strict=True):
        raportti = raportit.alv_raportti(yhteys, Kausi(2026, kk))
        if kk is None:  # kuukausi-ilmoittajalla koko vuosi on vain erittely
            assert kausi_rivi[1] == "erittely"
        else:
            assert kausi_rivi[1].date() == raportti.kausi.erapaiva
        n = len(kannat)
        for i, kanta in enumerate(kannat):
            assert _luku(kausi_rivi[2 + i]) == raportti.myynnin_vero.get(kanta, NOLLA)
            assert _luku(kausi_rivi[2 + n + i]) == raportti.myynnin_veroton.get(kanta, NOLLA)
        assert _luku(kausi_rivi[2 + 2 * n]) == raportti.vahennettava_vero
        assert _luku(kausi_rivi[3 + 2 * n]) == raportti.maksettava
        assert _luku(kausi_rivi[4 + 2 * n]) == raportti.nollaverokannan_liikevaihto
    for sarake in range(2, 5 + 2 * len(kannat)):
        assert _luku(rivit[-1][sarake]) == sum((_luku(r[sarake]) for r in rivit[:-1]), NOLLA)


def test_excelin_alv_valilehti_vuosi_ilmoittajalla(yhteys):
    """Vuoden 2027 ALV ilmoitetaan vuosittain: määräpäivä vain vuosirivillä."""
    rivit = list(_lue(yhteys, 2027)["ALV"].iter_rows(min_row=2, max_row=14, values_only=True))
    assert [r[1] for r in rivit[:12]] == ["erittely"] * 12
    assert rivit[12][0] == "vuosi 2027" and rivit[12][1].date() == date(2028, 2, 29)


def test_excelin_alv_valilehti_ilman_myyntia_ja_kanta_vain_yhtena_kuukautena(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())  # vain osto: ei kantasarakkeita
    taulukko = _lue(yhteys)["ALV"]
    assert [s.value for s in taulukko[1]][2:] == [
        "Vähennettävä vero",
        "Maksettava (+) / palautettava (−)",
        "0-verokannan alainen liikevaihto",
        "Rakentamispalvelun ja metalliromun myynnit (käännetty verovelvollisuus)",
    ]
    maalis = [s.value for s in taulukko[4]]
    assert _luku(maalis[2]) == D("9.33") and _luku(maalis[3]) == D("-9.33")
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(pvm=date(2026, 5, 1), maksupvm=date(2026, 5, 2)))
    taulukko = _lue(yhteys)["ALV"]
    assert taulukko["C1"].value.startswith("Vero kotimaan myynneistä 25,5")
    maalis = [s.value for s in taulukko[4]]
    assert maalis[2] == 0 and taulukko["C4"].data_type == "n"  # kanta puuttuu kuukaudelta: 0
    assert _luku(taulukko["C6"].value) == D("255.00")  # vero 25,5 %:n kannasta
    otsikot = [s.value for s in taulukko[1]]
    assert otsikot[3].startswith("Veroton myynti 25,5")
    assert _luku(taulukko["D6"].value) == D("1000.00")  # kannan veroton pohja
    assert taulukko["D6"].data_type == "n" and taulukko["D4"].value == 0


def test_excelin_veroilmoitus_valilehti_tasmaa_raporttiin(yhteys):
    _satunnaisdata(yhteys, 51)
    km.lisaa(yhteys, km.Matka(date(2026, 2, 3), "A", "B", D("123.4"), "Asiakas"))
    km.tallenna_mittarilukemat(yhteys, 2026, 1000, 3000)
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    rivit = [r for r in _rivit(_lue(yhteys), "Veroilmoitus")]
    arvot = {}
    for nimi, summa in rivit:
        arvot.setdefault(nimi, summa)
    for kohta, summa in {**ilmoitus.tuotot, **ilmoitus.kulut}.items():
        assert _luku(arvot[kohta]) == summa
    assert _luku(arvot["Tulos (ennen lisävähennyksiä ja edustuskulujen puolitusta)"]) == (
        ilmoitus.tulos
    )
    assert arvot["Kaikki verovuoden kilometrit"] == ilmoitus.auton_km == 2000
    assert _luku(arvot["Elinkeinotoiminnan ajojen kilometrit"]) == D("123.4") + 0
    assert _luku(arvot["Kirjanpidossa vähennetyt autokulut"]) == ilmoitus.autokulut
    assert _luku(arvot["Lisävähennys enintään (arvio, OmaVero laskee)"]) == (
        ilmoitus.lisavahennys_enintaan
    )
    nimet = [r[0] for r in rivit]
    tulo_alku = nimet.index("Erittely: tulolajit")
    kulu_alku = nimet.index("Erittely: kululajit")
    tulot = {n: _luku(s) for n, s in rivit[tulo_alku + 1 : kulu_alku]}
    menot = {n: _luku(s) for n, s in rivit[kulu_alku + 1 :]}
    assert tulot == ilmoitus.tulolajeittain and menot == ilmoitus.menolajeittain
    assert arvot["Maksamattomia tositteita vuoden 2026 päivämäärällä (ei luvuissa)"] == (
        ilmoitus.maksamattomia
    )


def test_excelin_km_valilehti_summaa_vuoden_ajot(yhteys):
    for pvm, matka in (
        (date(2026, 1, 1), "100.5"),
        (date(2026, 10, 25), "20.2"),
        (date(2025, 12, 31), "999"),  # edellinen vuosi: ei mukaan
    ):
        km.lisaa(yhteys, km.Matka(pvm, "A", "B", D(matka), "Asiakas"))
    km.tallenna_mittarilukemat(yhteys, 2026, 100, 400)
    rivit = list(_lue(yhteys)["Km-ajot"].iter_rows(min_row=2, values_only=True))
    ajot = [r for r in rivit if isinstance(r[0], date) or hasattr(r[0], "date")]
    assert [r[0].date() for r in ajot] == [date(2026, 1, 1), date(2026, 10, 25)]
    yhteensa = {r[0]: r[4] for r in rivit if isinstance(r[0], str)}
    assert D(repr(yhteensa["Liikeajot yhteensä"])) == sum((D(repr(r[4])) for r in ajot), D(0))
    assert yhteensa["Auton kaikki ajot"] == 300


# --- Excel: erikoismerkit ja kaavainjektio ----------------------------------------------------

KAAVAT = [
    # Sovellus kutsuu strip():iä, joten alun tyhjämerkit katoavat ja kaava jää paljaaksi.
    "  =1+1",
    "\t=1+1",
    '=HYPERLINK("http://esimerkki.invalid","Klikkaa")',
    "=1+1",
    "=cmd|' /C calc'!A0",
    "=SUM(A1:A9)",
]
TURVALLISET_ALUT = ["+1+1", "-2+3", "@SUM(1,1)", "'=1+1"]
KENTAT = ["vastapuoli", "kuvaus", "rivin_kuvaus", "laskunumero"]


def _tosite_kentalla(kentta: str, arvo: str):
    tosite = myynti(laskunumero="INJ1")
    if kentta == "vastapuoli":
        tosite.vastapuoli = arvo
    elif kentta == "kuvaus":
        tosite.kuvaus = arvo
    elif kentta == "rivin_kuvaus":
        tosite.rivit = [laske_rivi(arvo, D("125.50"), D("25.5"))]
    elif kentta == "laskunumero":
        tosite.laskunumero = arvo
    return tosite


def _kaavasolut(kirja) -> list[str]:
    return [
        f"{lehti.title}!{solu.coordinate}={solu.value!r}"
        for lehti in kirja.worksheets
        for rivi in lehti.iter_rows()
        for solu in rivi
        if solu.data_type == "f"
    ]


@pytest.mark.parametrize("kentta", KENTAT)
@pytest.mark.parametrize("arvo", KAAVAT)
def test_yhtasuuruusmerkilla_alkava_teksti_ei_ole_kaava(yhteys, kentta, arvo):
    tositteet.tallenna_hyvaksyttyna(yhteys, _tosite_kentalla(kentta, arvo))
    assert _kaavasolut(_lue(yhteys)) == []


def test_mitatoinnin_syy_yhtasuuruusmerkilla_ei_ole_kaava(yhteys):
    id_ = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    tositteet.mitatoi(yhteys, id_, '=HYPERLINK("http://esimerkki.invalid","x")')
    assert _kaavasolut(_lue(yhteys)) == []


@pytest.mark.parametrize("kentta", KENTAT)
@pytest.mark.parametrize("arvo", TURVALLISET_ALUT)
def test_muilla_merkeilla_alkava_teksti_pysyy_tekstina(yhteys, kentta, arvo):
    """+, -, @ ja heittomerkki ennen '=' eivät ole kaavoja xlsx-tiedostossa, kun solu on
    merkkijono. Varmistaa, ettei vienti muuta niitä kaavoiksi tai luvuiksi."""
    tositteet.tallenna_hyvaksyttyna(yhteys, _tosite_kentalla(kentta, arvo))
    assert _kaavasolut(_lue(yhteys)) == []
    kirja = _lue(yhteys)
    lehti = "Rivit" if kentta == "rivin_kuvaus" else "Tositteet"
    tekstit = [s.value for r in kirja[lehti].iter_rows(min_row=2) for s in r]
    assert arvo in [t for t in tekstit if isinstance(t, str)]


def test_kaava_ei_ole_xml_ssa_kun_arvo_ei_ala_yhtasuuruusmerkilla(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(vastapuoli="Kauppa =1+1 Oy", kuvaus="a=b"))
    with zipfile.ZipFile(io.BytesIO(vienti.tee_excel(yhteys, 2026))) as zip_:
        for nimi in zip_.namelist():
            if nimi.startswith("xl/worksheets/"):
                assert b"<f>" not in zip_.read(nimi), nimi


def test_erikoismerkit_ja_unicode_sailyvat(yhteys):
    arvot = {
        "vastapuoli": "Ärrä & Öljy <b>\"Oy\"</b> 'x' 🛢️ 日本",
        "kuvaus": "rivi 1\nrivi 2\ttabulaattori",
        "laskunumero": "A/B-1;2",
    }
    tosite = myynti()
    tosite.vastapuoli = arvot["vastapuoli"]
    tosite.kuvaus = arvot["kuvaus"]
    tosite.laskunumero = arvot["laskunumero"]
    tositteet.tallenna_hyvaksyttyna(yhteys, tosite)
    rivi = _rivit(_lue(yhteys), "Tositteet")[0]
    assert rivi[6] == arvot["vastapuoli"]
    assert rivi[7] == arvot["kuvaus"]
    assert rivi[9] == arvot["laskunumero"]


@pytest.mark.parametrize("merkki", ["\x0b", "\x1b", "\x08", "\x00"])
def test_ohjausmerkki_vastapuolessa_ei_kaada_vientia(yhteys, merkki):
    tosite = osto()
    tosite.vastapuoli = f"Kauppa{merkki}Oy"
    tositteet.tallenna_hyvaksyttyna(yhteys, tosite)
    assert _lue(yhteys)["Tositteet"].max_row == 2


def test_ohjausmerkki_vastapuolessa_excel_lataus_ei_anna_500(yhteys, testitietokanta):
    tosite = osto()
    tosite.vastapuoli = "Kauppa\x0bOy"
    tositteet.tallenna_hyvaksyttyna(yhteys, tosite)
    vastaus = TestClient(app, raise_server_exceptions=False).get("/raportit/2026/excel")
    assert vastaus.status_code == 200


def test_pitka_teksti_ei_kaada_vientia(yhteys):
    tosite = osto()
    tosite.kuvaus = "x" * 5_000
    tositteet.tallenna_hyvaksyttyna(yhteys, tosite)
    assert len(_rivit(_lue(yhteys), "Tositteet")[0][7]) == 5_000


# --- Sivu vs. tietokanta ----------------------------------------------------------------------


def _osiot(sivu: str) -> tuple[str, str]:
    alv, _, vero = sivu.partition('aria-labelledby="vero-otsikko"')
    return alv, vero


@pytest.mark.parametrize("kausi", [*range(1, 11), "vuosi"])
def test_sivun_luvut_tasmaavat_raporttiin_joka_kaudella(yhteys, asiakas, kausi):
    _satunnaisdata(yhteys, 61)
    sivu = asiakas.get(f"/raportit?vuosi=2026&kausi={kausi}").text
    alv_osio, vero_osio = _osiot(sivu)
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, None if kausi == "vuosi" else int(kausi)))
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    alv_vahennetty = (
        "ALV yhteensä 2026" if kausi == "vuosi" else f"ALV-ilmoitus: {raportti.kausi.nimi}"
    )
    assert alv_vahennetty in alv_osio
    # Tunnusluvut yläreunassa
    maksettava = muotoile(abs(raportti.maksettava))
    assert f'<p class="tunnusluku__arvo">{maksettava}</p>' in alv_osio
    assert f'<p class="tunnusluku__arvo">{muotoile(ilmoitus.tulos)}</p>' in alv_osio
    assert ("Palautettava ALV" in alv_osio) is (raportti.maksettava < 0)

    if raportti.tositteita == 0:
        assert "Ei maksettuja tositteita kaudella" in alv_osio
    else:
        tyhja = "<td></td>" if raportti.myynnin_vero else ""
        for kanta, vero in raportti.myynnin_vero.items():
            assert (
                f"<td>Vero kotimaan myynneistä {muotoile_prosentti(kanta)}</td>"
                f'<td class="raportti__pohja">{muotoile(raportti.myynnin_veroton[kanta])}</td>'
                f"<td>{muotoile(vero)}</td>"
            ) in alv_osio
        assert (
            f"<td>Verokauden vähennettävä vero</td>{tyhja}"
            f"<td>{muotoile(raportti.vahennettava_vero)}</td>"
        ) in alv_osio
        assert (
            f"<td>0-verokannan alainen liikevaihto</td>{tyhja}"
            f"<td>{muotoile(raportti.nollaverokannan_liikevaihto)}</td>"
        ) in alv_osio
        assert f'<td class="raportti__tulos">{maksettava}</td>' in alv_osio
        assert ("Palautukseen oikeuttava vero" in alv_osio) is (raportti.maksettava < 0)
    assert ("0 %:n rivejä" in alv_osio) is (raportti.alvin_ulkopuolella != 0)

    vero_ilman_selitteita = re.sub(r"<span.*?</span>", "", vero_osio)
    for kohta, summa in {**ilmoitus.tuotot, **ilmoitus.kulut}.items():
        assert f"<tr><td>{kohta}</td><td>{muotoile(summa)}</td></tr>" in vero_ilman_selitteita
    assert f'<td class="raportti__tulos">{muotoile(ilmoitus.tulos)}</td>' in vero_osio


# --- Iso data ---------------------------------------------------------------------------------


def test_tuhat_tositetta_raportit_ja_excel_nopeasti_ja_oikein(yhteys, asiakas):
    rng = random.Random(1000)
    alkuperaiset: list[tuple[str, date | None, Decimal]] = []
    for i in range(1000):
        pvm = date(2026, 1, 1) + timedelta(days=rng.randint(0, 280))
        summa = D(rng.randint(100, 100_000)) / 100
        maksettu = pvm if rng.random() < 0.9 else None
        if i % 3 == 0:
            tosite = myynti(summa=str(summa), pvm=pvm, maksupvm=maksettu, laskunumero=f"N{i}")
            tyyppi = "myynti"
        else:
            tosite = osto(summa=str(summa), pvm=pvm, maksupvm=maksettu, vastapuoli=f"K{i}")
            tyyppi = "osto"
        tositteet.tallenna_hyvaksyttyna(yhteys, tosite)
        alkuperaiset.append((tyyppi, maksettu, summa))

    alku = time.perf_counter()
    alv = raportit.alv_raportti(yhteys, Kausi(2026))
    vero = raportit.veroilmoitus(yhteys, 2026)
    raporttiaika = time.perf_counter() - alku
    alku = time.perf_counter()
    sisalto = vienti.tee_excel(yhteys, 2026)
    excelaika = time.perf_counter() - alku
    alku = time.perf_counter()
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=vuosi")
    sivuaika = time.perf_counter() - alku
    alku = time.perf_counter()
    lataus = asiakas.get("/raportit/2026/excel")
    latausaika = time.perf_counter() - alku

    assert raporttiaika < 5 and excelaika < 15 and sivuaika < 10 and latausaika < 15, (
        raporttiaika,
        excelaika,
        sivuaika,
        latausaika,
    )
    assert sivu.status_code == 200 and lataus.status_code == 200
    kirja = load_workbook(io.BytesIO(sisalto))
    assert kirja["Tositteet"].max_row == 1001
    maksetut = [(t, s) for t, m, s in alkuperaiset if m is not None]
    assert alv.tositteita == len(maksetut)
    assert vero.tuotot_yhteensa == sum((s for t, s in maksetut if t == "myynti"), NOLLA) - sum(
        (laske_rivi("", s, D("25.5")).alv_euro for t, s in maksetut if t == "myynti"),
        NOLLA,
    )
    assert alv.myynnin_vero_yhteensa == sum(
        (laske_rivi("", s, D("25.5")).alv_euro for t, s in maksetut if t == "myynti"), NOLLA
    )
    # Excelin tositelista on yhtä pitkä kuin tietokanta ja numeroinnissa ei ole aukkoja.
    numerot = [int(r[0].split("-")[1]) for r in _rivit(kirja, "Tositteet")]
    assert numerot == list(range(1, 1001))


# --- Vuosiparametrit --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("parametri", "odotettu"),
    [
        ("2000", 2000),
        ("2100", 2100),
        ("2026", 2026),
        ("1999", 2026),
        ("2101", 2026),
        ("0000", 2026),
        ("abc", 2026),
        ("", 2026),
        ("2026.0", 2026),
        ("-2026", 2026),
        ("+2026", 2026),
        ("%202026", 2026),
        ("20260", 2026),
        ("202", 2026),
        ("２０２７", 2026),  # täysleveät numerot
        ("٢٠٢٧", 2026),  # arabialais-intialaiset numerot
        ("2026'; DROP TABLE tositteet;--", 2026),
        ("9" * 3000, 2026),
    ],
)
def test_raporttisivun_vuosiparametri(yhteys, asiakas, parametri, odotettu):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    vastaus = asiakas.get("/raportit", params={"vuosi": parametri})
    assert vastaus.status_code == 200
    assert f"Elinkeinotoiminnan veroilmoitus {odotettu}" in vastaus.text
    assert len(tositteet.listaa(yhteys)) == 1  # taulut ehjät


@pytest.mark.parametrize("kausi", ["", "0", "13", "03", " 3", "3 ", "vuosi ", "VUOSI", "-1", "３"])
def test_raporttisivun_kausiparametri_reunat(yhteys, asiakas, kausi):
    vastaus = asiakas.get("/raportit", params={"vuosi": "2026", "kausi": kausi})
    assert vastaus.status_code == 200
    assert "ALV-ilmoitus: " in vastaus.text


def test_raporttisivu_ilman_dataa_kaikilla_vuosilla_ja_kausilla(yhteys, asiakas):
    for vuosi in (2000, 2024, 2025, 2026, 2027, 2028, 2100):
        for kausi in ["", "vuosi", *map(str, range(1, 13))]:
            vastaus = asiakas.get("/raportit", params={"vuosi": str(vuosi), "kausi": kausi})
            assert vastaus.status_code == 200, (vuosi, kausi)


@pytest.mark.parametrize(
    ("polku", "tila"),
    [
        ("/raportit/2000/excel", 200),
        ("/raportit/2100/excel", 200),
        ("/raportit/1999/excel", 404),
        ("/raportit/2101/excel", 404),
        ("/raportit/0/excel", 404),
        ("/raportit/-1/excel", 404),
        ("/raportit/0002026/excel", 200),
        ("/raportit/abc/excel", 422),
        ("/raportit/2026.5/excel", 422),
        ("/raportit/99999999999999999999/excel", 404),
    ],
)
def test_excel_reitin_vuosiparametri(yhteys, asiakas, polku, tila):
    assert asiakas.get(polku).status_code == tila


def test_excel_reitti_taysleveilla_numeroilla_ei_anna_500(asiakas):
    assert asiakas.get("/raportit/２０２６/excel").status_code < 500


def test_excelin_tiedostonimi_ja_otsikkotiedot(yhteys, asiakas):
    vastaus = asiakas.get("/raportit/2026/excel")
    nimi = vastaus.headers["content-disposition"]
    assert nimi == f'attachment; filename="{vienti.tiedostonimi(2026)}"'
    assert load_workbook(io.BytesIO(vastaus.content)).properties.title == "Kirjanpito 2026"


# --- Muutosten turvallisuus ---------------------------------------------------------------------


def test_raportit_ja_vienti_eivat_muuta_tietokantaa(yhteys):
    _satunnaisdata(yhteys, 71, 30)

    def tilanne():
        return [
            tuple(r)
            for taulu in ("tositteet", "tosite_rivit", "asetukset", "km_matkat")
            for r in yhteys.execute(f"SELECT * FROM {taulu} ORDER BY 1, 2").fetchall()
        ]

    ennen = tilanne()
    for vuosi in (2025, 2026):
        raportit.veroilmoitus(yhteys, vuosi)
        raportit.alv_raportti(yhteys, Kausi(vuosi))
        vienti.tee_excel(yhteys, vuosi)
    assert tilanne() == ennen
    assert isinstance(yhteys, sqlite3.Connection) and not yhteys.in_transaction


def test_vahennettava_alv_ja_kulu_yhteensa_ovat_verollisen_osuus(yhteys):
    """Rivikohtainen invarianssi: vähennettävä ALV + kulu = liiketoiminnan osuus verollisesta."""
    rng = random.Random(8)
    for _ in range(300):
        summa = D(rng.randint(1, 500_000)) / 100
        rivi = laske_rivi(
            "", summa, rng.choice([D("25.5"), D("13.5"), D("10"), D("0")]), rng.randint(0, 100)
        )
        for vahennys in (True, False):
            osa = pyorista(rivi.verollinen * rivi.liiketoiminta_osuus / D(100))
            assert vahennettava_alv(rivi, vahennys) + vahennettava_kulu(rivi, vahennys) == osa
            assert vahennettava_kulu(rivi, vahennys) >= 0


# --- Excel-latauksen kopio vienti-kansioon -----------------------------------------------------


def test_excel_lataus_tallentaa_saman_sisallon_kopiona_ja_ylikirjoittaa(
    yhteys, asiakas, vienti_kansio
):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    eka = asiakas.get("/raportit/2026/excel")
    kopio = vienti_kansio / "2026_kirjanpito.xlsx"
    assert kopio.read_bytes() == eka.content
    assert [p.name for p in vienti_kansio.iterdir()] == ["2026_kirjanpito.xlsx"]  # ei .kesken
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    toka = asiakas.get("/raportit/2026/excel")
    assert kopio.read_bytes() == toka.content != eka.content
    assert [p.name for p in vienti_kansio.iterdir()] == ["2026_kirjanpito.xlsx"]
    asiakas.get("/raportit/2025/excel")
    assert sorted(p.name for p in vienti_kansio.iterdir()) == [
        "2025_kirjanpito.xlsx",
        "2026_kirjanpito.xlsx",
    ]


def test_kopion_tallennusvirhe_ei_esta_latausta(yhteys, tmp_path, monkeypatch):
    tiedosto = tmp_path / "ei-kansio"
    tiedosto.write_text("tämä on tiedosto, ei kansio")
    monkeypatch.setenv("KIRJANPITO_VIENTI", str(tiedosto / "vienti"))
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    vastaus = TestClient(app, raise_server_exceptions=False).get("/raportit/2026/excel")
    assert vastaus.status_code == 200
