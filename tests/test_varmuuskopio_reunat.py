"""Varmuuskopion reunatapaukset (vaihe 7): käytössä oleva tietokanta, symlinkit, ääkköset,
kohdekansion viat, sisäkkäiset kansiot, palautuksen törmäykset, manipuloitu sisältöluettelo,
komennon argumentit, CSRF ja etusivu.

Kaikki polut ovat conftestin väliaikaisissa kansioissa (tmp_path). Mikään testi ei koske
oikeaan tietokantaan, Arkistoon, vientiin eikä iCloud-kansioon.
"""

import contextlib
import json
import os
import sqlite3
import threading
from datetime import date, datetime
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient

from app import tositteet, varmuuskopio
from app.alv import Rivi
from app.asetukset import arkisto_polku, tietokanta_polku, varmuuskopio_polku, vienti_polku
from app.main import app
from scripts import varmuuskopio as komento

VIERAS = "http://vieras.example"


def _tosite(yhteys, summa="10.00"):
    return tositteet.tallenna_hyvaksyttyna(
        yhteys,
        tositteet.UusiTosite(
            pvm=date(2026, 3, 1),
            tyyppi="osto",
            vastapuoli="Kauppa",
            kululaji="Muut kulut",
            maksupvm=date(2026, 3, 1),
            rivit=[
                Rivi(
                    kuvaus="",
                    veroton=D(summa),
                    alv_prosentti=D("0"),
                    alv_euro=D("0"),
                    verollinen=D(summa),
                )
            ],
        ),
    )


def _tositteita(polku) -> int:
    kanta = sqlite3.connect(polku)
    try:
        return kanta.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0]
    finally:
        kanta.close()


def _kiinteä_aika(monkeypatch, aika: datetime) -> None:
    class Aika(datetime):
        @classmethod
        def now(cls, tz=None):
            return aika

    monkeypatch.setattr(varmuuskopio, "datetime", Aika)


@pytest.fixture
def aineisto(yhteys):
    """Yksi tosite, yksi Arkisto-tiedosto ja yksi vientitiedosto. Yhteys jää auki."""
    _tosite(yhteys)
    (arkisto_polku() / "2026").mkdir(parents=True)
    (arkisto_polku() / "2026" / "2026-001_kuitti.jpg").write_bytes(b"kuva")
    vienti_polku().mkdir(parents=True)
    (vienti_polku() / "2026_kirjanpito.xlsx").write_bytes(b"xlsx")
    return yhteys


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app, raise_server_exceptions=False)


# --- Tietokanta käytössä samaan aikaan -----------------------------------------------------


@pytest.fixture
def apu_taulu(aineisto, testitietokanta):
    """Erillinen taulu kirjoituskokeisiin: tositteita ei voi muuttaa triggerien takia."""
    aineisto.execute("CREATE TABLE apu (x TEXT)")
    aineisto.commit()
    return testitietokanta


def _ota_saikeessa():
    tulos: dict = {}

    def aja():
        try:
            tulos["kopio"] = varmuuskopio.ota()
        except BaseException as e:  # noqa: BLE001 - testi tutkii poikkeuksen tyypin
            tulos["virhe"] = e

    saie = threading.Thread(target=aja, daemon=True)
    saie.start()
    return saie, tulos


def test_avoin_kirjoitusyhteys_ei_vie_keskeneraista_muutosta_kopioon(apu_taulu):
    """Toinen yhteys on aloittanut kirjoituksen (ei vielä commit). Kopioon tulee vain
    commitoitu tila, ja kopio on eheä."""
    kirjoittaja = sqlite3.connect(apu_taulu, isolation_level=None)
    kirjoittaja.execute("BEGIN IMMEDIATE")
    kirjoittaja.execute("INSERT INTO apu VALUES ('KESKEN')")
    try:
        kopio = varmuuskopio.ota()
    finally:
        kirjoittaja.execute("ROLLBACK")
        kirjoittaja.close()
    kanta = sqlite3.connect(kopio.kansio / "kirjanpito.db")
    try:
        assert kanta.execute("SELECT COUNT(*) FROM apu").fetchone()[0] == 0
        assert kanta.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        kanta.close()
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_avoin_lukuyhteys_ei_estä_kopiota(aineisto, testitietokanta):
    lukija = sqlite3.connect(testitietokanta)
    kursori = lukija.execute("SELECT * FROM tositteet")
    kursori.fetchone()  # lukulukko pysyy auki
    try:
        kopio = varmuuskopio.ota()
    finally:
        lukija.close()
    assert kopio.tositteita == 1


def test_kopio_toisessa_saikeessa_tapahtuvan_kirjoituksen_aikana(apu_taulu):
    """Taustasäie kirjoittaa jatkuvasti, kun kopiota otetaan. Jokainen kopio on eheä."""
    pysayta = threading.Event()
    virheet: list[Exception] = []

    def kirjoita():
        yhteys = sqlite3.connect(apu_taulu, timeout=10)
        try:
            while not pysayta.is_set():
                try:
                    yhteys.execute("INSERT INTO apu VALUES (hex(randomblob(2000)))")
                    yhteys.commit()
                except sqlite3.OperationalError as e:  # lukitus kopioinnin aikana on sallittu
                    if "locked" not in str(e):
                        virheet.append(e)
        finally:
            yhteys.close()

    saie = threading.Thread(target=kirjoita)
    saie.start()
    try:
        kopiot = [varmuuskopio.ota() for _ in range(3)]
    finally:
        pysayta.set()
        saie.join(timeout=10)
    assert virheet == []
    for kopio in kopiot:
        assert varmuuskopio.tarkista(kopio.kansio) == []
        kanta = sqlite3.connect(kopio.kansio / "kirjanpito.db")
        try:
            assert kanta.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            kanta.close()


def test_lyhyt_kirjoituslukko_odotetaan_ja_kopio_onnistuu(apu_taulu):
    """Toinen yhteys pitää tietokantaa täysin lukittuna hetken: kopio odottaa ja onnistuu."""
    lukitsija = sqlite3.connect(apu_taulu, isolation_level=None)
    lukitsija.execute("BEGIN EXCLUSIVE")
    saie, tulos = _ota_saikeessa()
    saie.join(timeout=0.7)
    lukitsija.execute("ROLLBACK")
    lukitsija.close()
    saie.join(timeout=20)
    assert not saie.is_alive()
    assert "virhe" not in tulos
    assert varmuuskopio.tarkista(tulos["kopio"].kansio) == []


def test_pysyvasti_lukittu_tietokanta_ei_jumita_kopiota(apu_taulu, monkeypatch):
    monkeypatch.setattr(varmuuskopio, "LUKKO_SEKUNTIA", 1)  # sovelluksessa 30 s
    lukitsija = sqlite3.connect(apu_taulu, isolation_level=None)
    lukitsija.execute("BEGIN EXCLUSIVE")
    saie, tulos = _ota_saikeessa()
    saie.join(timeout=3)
    loppui_ajoissa = not saie.is_alive()
    lukitsija.execute("ROLLBACK")  # vapautus, jotta säie voi päättyä testin jälkeen
    lukitsija.close()
    saie.join(timeout=20)
    assert loppui_ajoissa, "ota() odotti lukittua tietokantaa yli 3 s eikä luovuttanut"
    assert isinstance(tulos.get("virhe"), varmuuskopio.VarmuuskopioVirhe)
    assert varmuuskopio.listaa() == []


def test_lukitus_ei_jata_keskenerainen_kopio_nakyviin(apu_taulu):
    lukitsija = sqlite3.connect(apu_taulu, isolation_level=None)
    lukitsija.execute("BEGIN EXCLUSIVE")
    saie, tulos = _ota_saikeessa()
    saie.join(timeout=0.5)
    assert varmuuskopio.listaa() == []  # kopio ei näy valmiina kesken odotuksen
    lukitsija.execute("ROLLBACK")
    lukitsija.close()
    saie.join(timeout=20)
    assert len(varmuuskopio.listaa()) == 1


def test_tyhja_tietokantatiedosto_antaa_varmuuskopiovirheen(testitietokanta):
    testitietokanta.write_bytes(b"")
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()


def test_tyhja_tietokantatiedosto_ei_jata_roskaa(testitietokanta):
    testitietokanta.write_bytes(b"")
    with pytest.raises(Exception):  # noqa: B017 - tyyppi on osa bugia, ks. edellinen testi
        varmuuskopio.ota()
    assert list(varmuuskopio_polku().iterdir()) == []


def test_nappi_tyhjalla_tietokannalla_ohjaa_virheeseen(asiakas, testitietokanta):
    testitietokanta.write_bytes(b"")
    vastaus = asiakas.post("/varmuuskopio", follow_redirects=False)
    assert vastaus.status_code == 303 and vastaus.headers["location"] == "/?kopio=virhe"


def test_rikkinainen_tietokantatiedosto_antaa_varmuuskopiovirheen(testitietokanta):
    testitietokanta.write_bytes(b"tama ei ole sqlite-tiedosto" * 100)
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()


def test_rikkinainen_tietokanta_ei_jata_roskaa(testitietokanta):
    testitietokanta.write_bytes(b"tama ei ole sqlite-tiedosto" * 100)
    with pytest.raises(Exception):  # noqa: B017
        varmuuskopio.ota()
    assert list(varmuuskopio_polku().iterdir()) == []
    assert testitietokanta.read_bytes().startswith(b"tama")  # lähde koskematon


def test_lahdetietokanta_ei_muutu_kopioinnissa(aineisto, testitietokanta):
    aineisto.commit()
    ennen = testitietokanta.read_bytes()
    varmuuskopio.ota()
    assert testitietokanta.read_bytes() == ennen


def test_kopioidussa_tietokannassa_ei_apu_tiedostoja(aineisto):
    kopio = varmuuskopio.ota()
    assert sorted(p.name for p in kopio.kansio.iterdir() if p.is_file()) == [
        "kirjanpito.db",
        "sisalto.json",
    ]


# --- Arkiston sisältö: symlinkit, piilotiedostot, ääkköset, määrät -------------------------


def test_piilotiedostot_kopioituvat_ja_tarkistuvat(aineisto):
    (arkisto_polku() / ".DS_Store").write_bytes(b"\x00\x01")
    (arkisto_polku() / "2026" / ".piilo").write_text("p")
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "Arkisto" / ".DS_Store").read_bytes() == b"\x00\x01"
    assert (kopio.kansio / "Arkisto" / "2026" / ".piilo").read_text() == "p"
    assert varmuuskopio.tarkista(kopio.kansio) == []
    assert len(varmuuskopio.listaa()) == 1  # piilotiedostot eivät sotke listaa


def test_symlink_tiedostoon_kopioituu_sisaltona(aineisto, tmp_path):
    ulkona = tmp_path / "ulkona.txt"
    ulkona.write_text("ulkopuolinen")
    (arkisto_polku() / "linkki.txt").symlink_to(ulkona)
    kopio = varmuuskopio.ota()
    kopioitu = kopio.kansio / "Arkisto" / "linkki.txt"
    assert kopioitu.read_text() == "ulkopuolinen"
    assert not kopioitu.is_symlink()  # kopio ei saa osoittaa takaisin lähteeseen
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_symlinkattu_arkisto_kopioituu(aineisto, tmp_path):
    """Arkisto voi olla symlinkki toiseen kansioon."""
    todellinen = tmp_path / "todellinen_arkisto"
    arkisto_polku().rename(todellinen)
    arkisto_polku().symlink_to(todellinen, target_is_directory=True)
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "Arkisto" / "2026" / "2026-001_kuitti.jpg").read_bytes() == b"kuva"
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_symlinkattu_alikansio_kopioituu_sisaltona(aineisto, tmp_path):
    ulkona = tmp_path / "ulkona"
    ulkona.mkdir()
    (ulkona / "a.txt").write_text("a")
    (arkisto_polku() / "ulos").symlink_to(ulkona, target_is_directory=True)
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "Arkisto" / "ulos" / "a.txt").read_text() == "a"
    assert varmuuskopio.tarkista(kopio.kansio) == []


@pytest.mark.xfail(
    strict=True,
    reason="Parannusehdotus: rikkinäinen symlinkki Arkistossa estää koko varmuuskopion "
    "(copytree nostaa virheen), vaikka loput data olisi kopioitavissa. Vähintään virheilmoituksen "
    "pitäisi kertoa tiedosto, nyt se neuvoo tarkistamaan iCloudin ja levytilan.",
)
def test_rikkinainen_symlinkki_ei_estä_kopiota(aineisto, tmp_path):
    (arkisto_polku() / "rikki").symlink_to(tmp_path / "ei_ole_olemassa")
    kopio = varmuuskopio.ota()
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_rikkinainen_symlinkki_ei_jata_roskaa(aineisto, tmp_path):
    (arkisto_polku() / "rikki").symlink_to(tmp_path / "ei_ole_olemassa")
    with contextlib.suppress(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()
    assert [p for p in varmuuskopio_polku().iterdir() if p.name.startswith(".")] == []


def test_symlinkkisilmukka_ei_jumita(aineisto):
    """Arkiston sisällä silmukka (linkki ylempään kansioon): ota() päättyy aina, joko
    onnistuen tai VarmuuskopioVirheellä, ja jättää siivottuna."""
    (arkisto_polku() / "2026" / "silmukka").symlink_to(arkisto_polku(), target_is_directory=True)
    with contextlib.suppress(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()
    assert [p for p in varmuuskopio_polku().iterdir() if p.name.startswith(".")] == []


def test_ulkopuolinen_symlinkki_ei_vie_kopioon_arkaluontoisia_tiedostoja_hiljaa(aineisto, tmp_path):
    """Dokumentoi nykykäytös: symlinkin kohde kopioidaan iCloudiin sellaisenaan. Jos tämä
    muuttuu (esim. symlinkit säilytetään linkkeinä), testi pitää päivittää tietoisesti."""
    salainen = tmp_path / "salainen.txt"
    salainen.write_text("salasana")
    (arkisto_polku() / "kuitti_linkki.txt").symlink_to(salainen)
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "Arkisto" / "kuitti_linkki.txt").read_text() == "salasana"


def test_aakkoset_tiedostonimissa(aineisto):
    nimet = [
        "Kääpiö Öljy Ålandsbanken.pdf",
        "ÄÄKKÖSET ÅÄÖ åäö.txt",
        "pilkku, ja 'heittomerkki' & \"lainaus\".txt",
        "emoji_€_§.txt",
    ]
    kansio = arkisto_polku() / "Ääkköskansio ä"
    kansio.mkdir()
    for nimi in nimet:
        (kansio / nimi).write_text(nimi, encoding="utf-8")
    kopio = varmuuskopio.ota()
    for nimi in nimet:
        assert (kopio.kansio / "Arkisto" / "Ääkköskansio ä" / nimi).read_text(
            encoding="utf-8"
        ) == nimi
    assert varmuuskopio.tarkista(kopio.kansio) == []
    sisalto = json.loads((kopio.kansio / "sisalto.json").read_text(encoding="utf-8"))
    assert "Arkisto/Ääkköskansio ä/Kääpiö Öljy Ålandsbanken.pdf" in sisalto["tiedostot"]


def test_aakkoset_kopion_kansiopolussa(aineisto, tmp_path, monkeypatch):
    """Varmuuskopiokansion oma polku sisältää ääkkösiä ja välilyöntejä."""
    juuri = tmp_path / "Käyttäjä Äiti" / "Varmuuskopiot ö"
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(juuri))
    kopio = varmuuskopio.ota()
    assert kopio.kansio.parent == juuri
    assert varmuuskopio.tarkista(kopio.kansio) == []
    assert varmuuskopio.viimeisin().kansio == kopio.kansio


def test_unicode_normalisointi_ei_hukkaa_tiedostoa(aineisto):
    """NFD- ja NFC-muotoiset nimet ovat eri nimiä: molemmat säilyvät ja tarkistuvat."""
    import unicodedata

    nfc = unicodedata.normalize("NFC", "ä.txt")
    nfd = unicodedata.normalize("NFD", "ä.txt")
    (arkisto_polku() / nfc).write_text("nfc")
    (arkisto_polku() / nfd).write_text("nfd")
    kopio = varmuuskopio.ota()
    assert varmuuskopio.tarkista(kopio.kansio) == []
    nimet = {p.name for p in (kopio.kansio / "Arkisto").iterdir() if p.is_file()}
    # APFS voi yhdistää nimet; levyn lähteessä oleva määrä pitää säilyä.
    lahteessa = {p.name for p in arkisto_polku().iterdir() if p.is_file()}
    assert nimet == lahteessa


def test_monta_tiedostoa(aineisto):
    for i in range(600):
        kansio = arkisto_polku() / f"2026-{i % 12 + 1:02d}"
        kansio.mkdir(exist_ok=True)
        (kansio / f"kuitti_{i:04d}.txt").write_text(f"kuitti {i}")
    kopio = varmuuskopio.ota()
    # 600 + 1 jo aineistossa + vienti + tietokanta
    assert kopio.tiedostoja == 600 + 1 + 1 + 1
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_suuri_tiedosto_tiivisteen_palojen_yli(aineisto):
    """Tiiviste luetaan 1 MiB:n paloissa: 5 MiB + 1 tavu ylittää rajan ja kopioituu tarkasti."""
    sisalto = os.urandom(5 * (1 << 20) + 1)
    (arkisto_polku() / "iso.bin").write_bytes(sisalto)
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "Arkisto" / "iso.bin").read_bytes() == sisalto
    assert varmuuskopio.tarkista(kopio.kansio) == []
    (kopio.kansio / "Arkisto" / "iso.bin").write_bytes(sisalto[:-1] + b"\x00")
    assert varmuuskopio.tarkista(kopio.kansio)  # yhden tavun muutos huomataan


def test_tyhja_tiedosto_ja_tyhja_kansio(aineisto):
    (arkisto_polku() / "tyhja.txt").write_bytes(b"")
    (arkisto_polku() / "tyhja_kansio").mkdir()
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "Arkisto" / "tyhja.txt").exists()
    assert (kopio.kansio / "Arkisto" / "tyhja_kansio").is_dir()
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_lukukelvoton_arkistotiedosto_antaa_virheen_eika_jata_roskaa(aineisto):
    if os.geteuid() == 0:
        pytest.skip("root ohittaa tiedosto-oikeudet")
    salattu = arkisto_polku() / "2026" / "lukukelvoton.pdf"
    salattu.write_bytes(b"x")
    salattu.chmod(0)
    try:
        with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
            varmuuskopio.ota()
    finally:
        salattu.chmod(0o600)
    assert list(varmuuskopio_polku().iterdir()) == []


def test_arkiston_sisalto_json_tarkistetaan(aineisto):
    (arkisto_polku() / "2026" / "sisalto.json").write_text('{"oma": 1}')
    kopio = varmuuskopio.ota()
    (kopio.kansio / "Arkisto" / "2026" / "sisalto.json").write_text("tuhottu")
    assert varmuuskopio.tarkista(kopio.kansio) != []


def test_arkisto_joka_on_tiedosto_ei_ohitu_hiljaa(yhteys):
    _tosite(yhteys)
    arkisto_polku().write_text("en ole kansio")
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()


# --- Kohdekansio ---------------------------------------------------------------------------


def test_kohde_on_tiedosto(aineisto):
    varmuuskopio_polku().write_text("tiedosto")
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="iCloud"):
        varmuuskopio.ota()
    assert varmuuskopio_polku().read_text() == "tiedosto"  # ei ylikirjoiteta


def test_kohteen_ylakansio_on_tiedosto(aineisto, tmp_path, monkeypatch):
    (tmp_path / "tiedosto").write_text("x")
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(tmp_path / "tiedosto" / "Varmuuskopiot"))
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()


def test_kohde_ei_kirjoitettavissa(aineisto):
    if os.geteuid() == 0:
        pytest.skip("root ohittaa tiedosto-oikeudet")
    juuri = varmuuskopio_polku()
    juuri.mkdir()
    juuri.chmod(0o500)
    try:
        with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="PermissionError"):
            varmuuskopio.ota()
        assert list(juuri.iterdir()) == []
    finally:
        juuri.chmod(0o700)


def test_kohteen_luominen_ei_onnistu_ylakansion_oikeuksien_takia(aineisto, tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("root ohittaa tiedosto-oikeudet")
    ylempi = tmp_path / "suljettu"
    ylempi.mkdir()
    ylempi.chmod(0o500)
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(ylempi / "Varmuuskopiot"))
    try:
        with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
            varmuuskopio.ota()
    finally:
        ylempi.chmod(0o700)


def test_kohdekansion_kopiot_eivat_katoa_epaonnistuneesta_yrityksesta(aineisto, monkeypatch):
    """Onnistunut kopio säilyy, vaikka seuraava yritys epäonnistuu."""
    eka = varmuuskopio.ota()

    def rikki(*a, **k):
        raise OSError("levy täynnä")

    monkeypatch.setattr(varmuuskopio.shutil, "copytree", rikki)
    _kiinteä_aika(monkeypatch, datetime(2030, 1, 1, 12, 0, 0))
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()
    assert [k.kansio for k in varmuuskopio.listaa()] == [eka.kansio]
    assert varmuuskopio.tarkista(eka.kansio) == []


def test_toisen_keskeneraisen_kopion_kansiota_ei_siivota(aineisto, monkeypatch):
    """Jos samalla sekunnilla on jo .kesken-kansio (toinen prosessi), ota() kieltäytyy
    eikä poista toisen keskeneräistä työtä."""
    aika = datetime(2026, 10, 26, 19, 30, 0)
    _kiinteä_aika(monkeypatch, aika)
    toinen = varmuuskopio_polku() / f".kesken-{aika.strftime(varmuuskopio.MUOTO)}"
    toinen.mkdir(parents=True)
    (toinen / "kesken.txt").write_text("toisen työ")
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="käynnissä"):
        varmuuskopio.ota()
    assert (toinen / "kesken.txt").read_text() == "toisen työ"
    assert varmuuskopio.listaa() == []


def test_jaanyt_kesken_kansio_ei_nay_listassa_eika_estä_uutta_kopiota(aineisto):
    jaanne = varmuuskopio_polku() / ".kesken-2020-01-01_000000"
    jaanne.mkdir(parents=True)
    (jaanne / "sisalto.json").write_text(json.dumps({"aika": "2020-01-01T00:00:00"}))
    kopio = varmuuskopio.ota()
    assert varmuuskopio.listaa() == [varmuuskopio.listaa()[0]]
    assert varmuuskopio.viimeisin().kansio == kopio.kansio


def test_varmuuskopiokansio_arkiston_sisalla(aineisto, monkeypatch):
    """Kopiokansio on Arkiston alla: kopio ei saa kopioida itseään tai aiempia kopioita
    rekursiivisesti. Hyväksyttävää: selkeä VarmuuskopioVirhe tai kopio ilman sisäkkäisyyttä."""
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(arkisto_polku() / "Varmuuskopiot"))
    try:
        kopio = varmuuskopio.ota()
    except varmuuskopio.VarmuuskopioVirhe:
        return
    sisakkaiset = [p for p in kopio.kansio.rglob("sisalto.json") if p.parent != kopio.kansio]
    assert sisakkaiset == [], "Kopio sisältää toisen varmuuskopion"
    assert varmuuskopio.tarkista(kopio.kansio) == []


def test_varmuuskopiokansio_arkiston_alla_ei_jata_keskenerasta(aineisto, monkeypatch):
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(arkisto_polku() / "Varmuuskopiot"))
    with contextlib.suppress(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.ota()
    assert [p.name for p in (arkisto_polku() / "Varmuuskopiot").glob(".kesken*")] == []


@pytest.mark.xfail(
    strict=True,
    reason="Parannusehdotus: kun varmuuskopiokansio on Arkiston alla, copytree kopioi "
    "keskeneräistä kopiota rekursiivisesti omaan sisäänsä, kunnes polku on liian pitkä "
    "(Errno 63). Käyttäjä saa harhaanjohtavan viestin 'tarkista iCloud ja levytila'. "
    "Kopiokansio pitäisi sulkea pois lähteestä tai konfiguraatio hylätä selkeällä viestillä.",
)
def test_kopio_onnistuu_kun_kansio_on_arkiston_alla(aineisto, monkeypatch):
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(arkisto_polku() / "Varmuuskopiot"))
    eka = varmuuskopio.ota()
    toka = varmuuskopio.ota()
    assert toka.tiedostoja == eka.tiedostoja


def test_arkisto_varmuuskopiokansion_alla(aineisto, tmp_path, monkeypatch):
    """Käänteinen järjestys: Arkisto sijaitsee kopiokansion sisällä. Kopio onnistuu eikä
    listaa Arkistoa kopioksi."""
    juuri = tmp_path / "juuri"
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(juuri))
    (juuri).mkdir()
    todellinen = arkisto_polku()
    siirretty = juuri / "Arkisto"
    todellinen.rename(siirretty)
    monkeypatch.setenv("KIRJANPITO_ARKISTO", str(siirretty))
    kopio = varmuuskopio.ota()
    assert varmuuskopio.tarkista(kopio.kansio) == []
    assert [k.kansio for k in varmuuskopio.listaa()] == [kopio.kansio]


def test_vienti_ja_arkisto_samassa_kansiossa(aineisto, monkeypatch):
    """Jos vienti on Arkiston alikansio, tiedostot ovat kopiossa kahdesti mutta kopio on eheä."""
    uusi_vienti = arkisto_polku() / "vienti"
    uusi_vienti.mkdir()
    (uusi_vienti / "a.xlsx").write_bytes(b"a")
    monkeypatch.setenv("KIRJANPITO_VIENTI", str(uusi_vienti))
    kopio = varmuuskopio.ota()
    assert (kopio.kansio / "vienti" / "a.xlsx").read_bytes() == b"a"
    assert (kopio.kansio / "Arkisto" / "vienti" / "a.xlsx").read_bytes() == b"a"
    assert varmuuskopio.tarkista(kopio.kansio) == []


# --- Palautus ------------------------------------------------------------------------------


def _palautuksen_talteen_nimet(juuri):
    return sorted(p.name for p in juuri.iterdir() if "ennen-palautusta" in p.name)


def test_toinen_palautus_samalla_sekunnilla_ei_hukkaa_dataa(aineisto, monkeypatch):
    aineisto.execute("CREATE TABLE apu (x TEXT)")
    aineisto.execute("INSERT INTO apu VALUES ('KOPIOSSA')")
    aineisto.commit()
    kopio = varmuuskopio.ota()
    aineisto.execute("UPDATE apu SET x = 'ENNEN_EKAA'")
    aineisto.commit()
    aineisto.close()
    _kiinteä_aika(monkeypatch, datetime(2026, 10, 26, 20, 0, 0))
    eka_talteen = varmuuskopio.palauta(kopio.kansio, salli_menetys=True).tietokanta_talteen
    with contextlib.suppress(varmuuskopio.VarmuuskopioVirhe, OSError):
        varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    k = sqlite3.connect(eka_talteen)
    arvo = k.execute("SELECT x FROM apu").fetchone()[0]
    k.close()
    assert arvo == "ENNEN_EKAA", "ensimmäinen talteen otettu tietokanta ylikirjoitettiin"


def test_palautus_ilman_nykyista_tietokantaa(aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    tietokanta_polku().unlink()
    tulos = varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert _tositteita(tietokanta_polku()) == 1
    assert tulos.tietokanta_talteen is None  # mitään ei ollut talteen siirrettävää
    assert [
        n for n in _palautuksen_talteen_nimet(tietokanta_polku().parent) if n.startswith("testi-")
    ] == []


def test_palautus_ilman_tietokantaa_ei_vaita_siirtaneensa_talteen(aineisto, capsys, monkeypatch):
    """Komento ei saa kertoa tietokannan siirrosta talteen, kun mitään ei siirretty."""
    kopio = varmuuskopio.ota()
    aineisto.close()
    tietokanta_polku().unlink()
    monkeypatch.setattr("builtins.input", lambda _: "PALAUTA")
    assert komento.main(["palauta", kopio.kansio.name, "--salli-menetys"]) == 0
    ulos = capsys.readouterr().out
    assert "tietokanta:" not in ulos and "Palautettu" in ulos


def test_palautus_ilman_nykyista_arkistoa(aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    import shutil

    shutil.rmtree(arkisto_polku())
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert (arkisto_polku() / "2026" / "2026-001_kuitti.jpg").read_bytes() == b"kuva"
    assert [p for p in arkisto_polku().parent.iterdir() if "Arkisto-ennen" in p.name] == []


def test_palautus_kopiosta_jossa_ei_arkistoa_jattaa_nykyisen_arkiston(yhteys):
    _tosite(yhteys)
    kopio = varmuuskopio.ota()  # ei Arkistoa
    yhteys.close()
    (arkisto_polku() / "2026").mkdir(parents=True)
    (arkisto_polku() / "2026" / "nykyinen.jpg").write_bytes(b"nyt")
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert (arkisto_polku() / "2026" / "nykyinen.jpg").read_bytes() == b"nyt"


def test_palautus_toimii_kun_kumpaakaan_ei_ole(aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    import shutil

    tietokanta_polku().unlink()
    shutil.rmtree(arkisto_polku())
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert _tositteita(tietokanta_polku()) == 1
    assert (arkisto_polku() / "2026" / "2026-001_kuitti.jpg").exists()


def test_palautus_ei_muuta_kopiota(aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    ennen = (kopio.kansio / "sisalto.json").read_bytes()
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert varmuuskopio.tarkista(kopio.kansio) == []
    assert (kopio.kansio / "sisalto.json").read_bytes() == ennen


def test_palautettu_tietokanta_on_avattavissa_sovelluksella(aineisto):
    from app import tietokanta

    kopio = varmuuskopio.ota()
    aineisto.close()
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    yhteys = tietokanta.yhdista(tietokanta_polku())
    try:
        assert yhteys.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 1
    finally:
        yhteys.close()


def test_kopio_ilman_tietokantaa_ei_siirra_nykyista_pois(aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    sisalto = json.loads((kopio.kansio / "sisalto.json").read_text(encoding="utf-8"))
    del sisalto["tiedostot"]["kirjanpito.db"]
    (kopio.kansio / "sisalto.json").write_text(json.dumps(sisalto), encoding="utf-8")
    (kopio.kansio / "kirjanpito.db").unlink()
    assert varmuuskopio.tarkista(kopio.kansio) == []  # luettelo ja kansio täsmäävät
    with contextlib.suppress(varmuuskopio.VarmuuskopioVirhe, OSError):
        varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert tietokanta_polku().exists() and _tositteita(tietokanta_polku()) == 1


def test_palautus_tarkistaa_tietokannan_eheyden(aineisto):
    import hashlib

    kopio = varmuuskopio.ota()
    aineisto.close()
    rikki = b"ei sqlite" * 50
    (kopio.kansio / "kirjanpito.db").write_bytes(rikki)
    sisalto = json.loads((kopio.kansio / "sisalto.json").read_text(encoding="utf-8"))
    sisalto["tiedostot"]["kirjanpito.db"] = {
        "koko": len(rikki),
        "sha256": hashlib.sha256(rikki).hexdigest(),
    }
    (kopio.kansio / "sisalto.json").write_text(json.dumps(sisalto), encoding="utf-8")
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe):
        varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert _tositteita(tietokanta_polku()) == 1


# --- Sisältöluettelon manipulointi ---------------------------------------------------------


def _kirjoita_sisalto(kopio, muokkaa):
    polku = kopio.kansio / "sisalto.json"
    tieto = json.loads(polku.read_text(encoding="utf-8"))
    muokkaa(tieto)
    polku.write_text(json.dumps(tieto), encoding="utf-8")


def test_luettelon_polku_ylos_ei_lue_kopion_ulkopuolelta(aineisto, tmp_path):
    kopio = varmuuskopio.ota()
    ulkona = varmuuskopio_polku() / "ulkona.txt"
    ulkona.write_text("ulkona")

    def muokkaa(tieto):
        tieto["tiedostot"]["../ulkona.txt"] = {"koko": 6, "sha256": "0" * 64}

    _kirjoita_sisalto(kopio, muokkaa)
    viat = varmuuskopio.tarkista(kopio.kansio)
    assert any("../ulkona.txt" in v for v in viat)
    with pytest.raises(varmuuskopio.VarmuuskopioVirhe, match="vioittunut"):
        varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    assert ulkona.read_text() == "ulkona"


def test_luettelon_absoluuttinen_polku_ei_kelpaa(aineisto):
    kopio = varmuuskopio.ota()

    def muokkaa(tieto):
        tieto["tiedostot"]["/etc/hosts"] = {"koko": 1, "sha256": "0" * 64}

    _kirjoita_sisalto(kopio, muokkaa)
    assert varmuuskopio.tarkista(kopio.kansio)


def test_luettelosta_poistettu_tiedosto_paljastuu(aineisto):
    kopio = varmuuskopio.ota()
    _kirjoita_sisalto(kopio, lambda t: t["tiedostot"].pop("Arkisto/2026/2026-001_kuitti.jpg"))
    viat = varmuuskopio.tarkista(kopio.kansio)
    assert any("Ylimääräinen" in v and "kuitti.jpg" in v for v in viat)


def test_luettelon_tiiviste_vaara(aineisto):
    kopio = varmuuskopio.ota()

    def muokkaa(tieto):
        tieto["tiedostot"]["vienti/2026_kirjanpito.xlsx"]["sha256"] = "f" * 64

    _kirjoita_sisalto(kopio, muokkaa)
    assert any("xlsx" in v for v in varmuuskopio.tarkista(kopio.kansio))


def test_luettelo_puuttuu_tai_on_tyhja(aineisto):
    kopio = varmuuskopio.ota()
    (kopio.kansio / "sisalto.json").write_text("")
    viat = varmuuskopio.tarkista(kopio.kansio)
    assert viat and "Sisältöluetteloa ei voi lukea" in viat[0]
    (kopio.kansio / "sisalto.json").unlink()
    assert "Sisältöluetteloa ei voi lukea" in varmuuskopio.tarkista(kopio.kansio)[0]


def test_luettelo_ei_ole_utf8(aineisto):
    kopio = varmuuskopio.ota()
    (kopio.kansio / "sisalto.json").write_bytes(b"\xff\xfe\x00{")
    assert varmuuskopio.tarkista(kopio.kansio)
    assert varmuuskopio.listaa() == []


def test_luettelo_ilman_tiedostot_avainta(aineisto):
    kopio = varmuuskopio.ota()
    (kopio.kansio / "sisalto.json").write_text(json.dumps({"aika": "2026-10-26T10:00:00"}))
    assert varmuuskopio.tarkista(kopio.kansio)
    assert varmuuskopio.listaa() == []


@pytest.mark.parametrize("sisalto", ["[]", '{"tiedostot": []}', '{"tiedostot": null}', '"teksti"'])
def test_vaaranmuotoinen_luettelo_antaa_viat_listana(aineisto, sisalto):
    kopio = varmuuskopio.ota()
    (kopio.kansio / "sisalto.json").write_text(sisalto)
    assert varmuuskopio.tarkista(kopio.kansio)


def test_vaaranmuotoinen_luettelo_ei_nay_listassa_eika_kaada_sita(aineisto):
    ok = varmuuskopio.ota()
    for nimi, sisalto in {
        "a": "[]",
        "b": '{"aika": 5, "tiedostot": {}, "tositteita": 1}',
        "c": '{"aika": "ei-pvm", "tiedostot": {}, "tositteita": 1}',
        "d": '{"aika": "2026-10-26T10:00:00", "tiedostot": null, "tositteita": 1}',
        "e": '{"aika": "2026-10-26T10:00:00", "tiedostot": {}, "tositteita": "x"}',
    }.items():
        (varmuuskopio_polku() / nimi).mkdir()
        (varmuuskopio_polku() / nimi / "sisalto.json").write_text(sisalto)
    assert [k.kansio for k in varmuuskopio.listaa()] == [ok.kansio]


def test_aikavyohykkeellinen_ja_ilman_aikavyohykketta_lista_toimii(aineisto):
    varmuuskopio.ota()
    muu = varmuuskopio_polku() / "toinen"
    muu.mkdir()
    (muu / "sisalto.json").write_text(
        json.dumps({"aika": "2026-10-26T10:00:00+00:00", "tiedostot": {}, "tositteita": 0})
    )
    assert len(varmuuskopio.listaa()) == 2


def test_etusivu_aikavyohykkeellisella_kopiolla_yksin(asiakas, aineisto):
    muu = varmuuskopio_polku() / "toinen"
    muu.mkdir(parents=True)
    (muu / "sisalto.json").write_text(
        json.dumps({"aika": "2026-10-26T10:00:00+00:00", "tiedostot": {}, "tositteita": 0})
    )
    assert asiakas.get("/").status_code == 200


# --- Komennon argumentit -------------------------------------------------------------------


@pytest.mark.parametrize(
    "nimi",
    [
        "../data",
        "..",
        ".",
        "/etc",
        "/",
        "a/../..",
        "..\\data",
        ".kesken-x",
        "~",
        "$(touch HAITARI)",
        "; rm -rf /",
        "ei-ole-olemassa",
        "juuri/alikansio",
        "\x00",
    ],
)
@pytest.mark.parametrize("komentoa", ["palauta", "tarkista"])
def test_komento_hylkaa_vaaran_nimen(aineisto, monkeypatch, tmp_path, komentoa, nimi):
    monkeypatch.chdir(tmp_path)
    kopio = varmuuskopio.ota()
    aineisto.close()
    ennen = tietokanta_polku().read_bytes()

    def input_ei_saa_kysya(_):
        raise AssertionError("Vahvistusta kysyttiin hylätylle nimelle")

    monkeypatch.setattr("builtins.input", input_ei_saa_kysya)
    try:
        koodi = komento.main([komentoa, nimi])
    except SystemExit as e:
        koodi = e.code
    assert koodi not in (0, None)
    assert tietokanta_polku().read_bytes() == ennen
    assert not (tmp_path / "HAITARI").exists()
    assert [p.name for p in varmuuskopio_polku().iterdir()] == [kopio.kansio.name]
    assert not [p for p in tietokanta_polku().parent.iterdir() if "ennen-palautusta" in p.name]


def test_komento_tyhja_nimi_ei_palauta_mitaan(aineisto, monkeypatch):
    """Tyhjä nimi osoittaa kopiokansioon itseensä. Se ei ole kopio: ei palautusta."""
    kopio = varmuuskopio.ota()
    aineisto.close()
    ennen = tietokanta_polku().read_bytes()
    monkeypatch.setattr("builtins.input", lambda _: "PALAUTA")
    try:
        koodi = komento.main(["palauta", "", "--salli-menetys"])
    except SystemExit as e:
        koodi = e.code
    assert koodi not in (0, None)
    assert tietokanta_polku().read_bytes() == ennen
    assert kopio.kansio.exists()


def test_komento_kansio_ilman_luetteloa_ei_palaudu(aineisto, monkeypatch, capsys):
    kopio = varmuuskopio.ota()
    aineisto.close()
    (varmuuskopio_polku() / "tyhja").mkdir()
    ennen = tietokanta_polku().read_bytes()
    monkeypatch.setattr("builtins.input", lambda _: "PALAUTA")
    assert komento.main(["palauta", "tyhja", "--salli-menetys"]) == 1
    assert "Virhe" in capsys.readouterr().out
    assert tietokanta_polku().read_bytes() == ennen
    assert kopio.kansio.exists()


@pytest.mark.parametrize(
    "vastaus", ["palauta", "Palauta", "kyllä", "y", "", " ", "PALAUTA!", "PALAUTA PALAUTA"]
)
def test_palautus_vaatii_tasmallisen_vahvistuksen(aineisto, monkeypatch, capsys, vastaus):
    kopio = varmuuskopio.ota()
    aineisto.close()
    ennen = tietokanta_polku().read_bytes()
    monkeypatch.setattr("builtins.input", lambda _: vastaus)
    assert komento.main(["palauta", kopio.kansio.name, "--salli-menetys"]) == 1
    assert "Peruttu" in capsys.readouterr().out
    assert tietokanta_polku().read_bytes() == ennen


def test_palautus_hyvaksyy_vahvistuksen_valilyonneilla(aineisto, monkeypatch, capsys):
    kopio = varmuuskopio.ota()
    aineisto.close()
    monkeypatch.setattr("builtins.input", lambda _: "  PALAUTA \n")
    assert komento.main(["palauta", kopio.kansio.name, "--salli-menetys"]) == 0
    assert "Palautettu" in capsys.readouterr().out


def test_palautus_ilman_stdinia_peruuntuu_siististi(aineisto, monkeypatch, capsys):
    kopio = varmuuskopio.ota()
    aineisto.close()

    def eof(_):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert komento.main(["palauta", kopio.kansio.name, "--salli-menetys"]) == 1
    assert "Peruttu" in capsys.readouterr().out


def test_palautus_keskeytys_ctrl_c_ei_muuta_mitaan(aineisto, monkeypatch):
    kopio = varmuuskopio.ota()
    aineisto.close()
    ennen = tietokanta_polku().read_bytes()

    def ctrl_c(_):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        komento.main(["palauta", kopio.kansio.name, "--salli-menetys"])
    assert tietokanta_polku().read_bytes() == ennen


@pytest.mark.parametrize(
    "argv",
    [
        ["tuntematon"],
        ["tarkista"],
        ["palauta"],
        ["tarkista", "a", "b"],
        ["palauta", "a", "b"],
        ["--help"],
    ],
)
def test_komento_vaarat_argumentit_nayttavat_ohjeen(aineisto, capsys, argv):
    assert komento.main(argv) == 2
    assert "Varmuuskopio komentoriviltä" in capsys.readouterr().out


def test_komento_ota_lisaargumenteilla_ei_kaadu(aineisto):
    """'ota' ei käytä argumentteja: ylimääräiset ohitetaan, mutta kopio otetaan vain kerran."""
    assert komento.main(["ota", "ylimaarainen"]) == 0
    assert len(varmuuskopio.listaa()) == 1


def test_komento_lista_tyhjana(aineisto, capsys):
    assert komento.main(["lista"]) == 0
    assert "Ei kopioita" in capsys.readouterr().out


def test_komento_ota_virheella_palauttaa_1(aineisto, capsys):
    varmuuskopio_polku().write_text("tiedosto")
    assert komento.main(["ota"]) == 1
    assert "Virhe" in capsys.readouterr().out


def test_komento_tarkista_vioittunut_palauttaa_1(aineisto, capsys):
    kopio = varmuuskopio.ota()
    (kopio.kansio / "vienti" / "2026_kirjanpito.xlsx").write_bytes(b"muutettu")
    assert komento.main(["tarkista", kopio.kansio.name]) == 1
    assert "xlsx" in capsys.readouterr().out


def test_komento_ja_moduuli_eivat_kayta_oikeita_polkuja(aineisto):
    """Turvatarkistus: testin polut ovat tmp-kansiossa."""
    for polku in (
        tietokanta_polku(),
        arkisto_polku(),
        vienti_polku(),
        varmuuskopio_polku(),
    ):
        teksti = str(polku)
        assert "Mobile Documents" not in teksti
        assert "/data/kirjanpito" not in teksti


# --- Etusivu ja POST /varmuuskopio ---------------------------------------------------------


@pytest.mark.parametrize("otsake", ["Origin", "Referer"])
@pytest.mark.parametrize(
    "arvo",
    [
        VIERAS,
        VIERAS + "/lomake",
        "null",
        "http://testserver.vieras.example",
        "http://testserver@vieras.example",
        "https://testserver:8000",
    ],
)
def test_varmuuskopio_vieraalta_originilta_estetaan(asiakas, aineisto, otsake, arvo):
    vastaus = asiakas.post("/varmuuskopio", headers={otsake: arvo}, follow_redirects=False)
    assert vastaus.status_code == 403
    assert not varmuuskopio_polku().exists() or list(varmuuskopio_polku().iterdir()) == []


def test_varmuuskopio_vieras_origin_voittaa_oikean_refererin(asiakas, aineisto):
    vastaus = asiakas.post(
        "/varmuuskopio",
        headers={"Origin": VIERAS, "Referer": "http://testserver/"},
        follow_redirects=False,
    )
    assert vastaus.status_code == 403
    assert varmuuskopio.listaa() == []


def test_varmuuskopio_omalta_originilta_onnistuu(asiakas, aineisto):
    vastaus = asiakas.post(
        "/varmuuskopio", headers={"Origin": "http://testserver"}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert len(varmuuskopio.listaa()) == 1


def test_varmuuskopio_ilman_origin_otsakketta_onnistuu(asiakas, aineisto):
    """Komentorivi ja testit (ei selainta) eivät lähetä Origin-otsaketta."""
    assert asiakas.post("/varmuuskopio", follow_redirects=False).status_code == 303


def test_varmuuskopio_get_ei_ota_kopiota(asiakas, aineisto):
    assert asiakas.get("/varmuuskopio").status_code == 405
    assert varmuuskopio.listaa() == []


def test_varmuuskopio_kopio_parametri_ei_valita_html_ia(asiakas, aineisto):
    sivu = asiakas.get("/", params={"kopio": "<script>alert(1)</script>"})
    assert sivu.status_code == 200
    assert "<script>alert(1)</script>" not in sivu.text


def test_varmuuskopio_kopio_parametri_ei_tuota_ilmoitusta_ilman_kopiota_virhe(asiakas, aineisto):
    sivu = asiakas.get("/?kopio=virhe").text
    assert "Varmuuskopiota ei voitu ottaa" in sivu
    assert "Varmuuskopio otettu ja tarkistettu" not in sivu


def test_etusivu_kun_kopiokansio_on_tiedosto(asiakas, aineisto):
    varmuuskopio_polku().write_text("tiedosto")
    sivu = asiakas.get("/")
    assert sivu.status_code == 200
    assert "Kirjanpidosta ei ole vielä varmuuskopiota" in sivu.text


def test_etusivu_kun_kopiokansiota_ei_ole(asiakas, aineisto):
    assert not varmuuskopio_polku().exists()
    sivu = asiakas.get("/")
    assert sivu.status_code == 200
    assert "Ei vielä yhtään varmuuskopiota" in sivu.text
    assert not varmuuskopio_polku().exists()  # etusivun katselu ei luo kansiota


def test_etusivu_kun_kopiokansion_ylakansio_on_tiedosto(asiakas, aineisto, tmp_path, monkeypatch):
    (tmp_path / "tiedosto").write_text("x")
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(tmp_path / "tiedosto" / "alla"))
    assert asiakas.get("/").status_code == 200


def test_etusivu_kun_kopiokansio_ei_ole_luettavissa(asiakas, aineisto):
    if os.geteuid() == 0:
        pytest.skip("root ohittaa tiedosto-oikeudet")
    varmuuskopio.ota()
    varmuuskopio_polku().chmod(0)
    try:
        sivu = asiakas.get("/")
        assert sivu.status_code == 200
        assert "Varmuuskopio" in sivu.text
    finally:
        varmuuskopio_polku().chmod(0o700)


def test_etusivu_kun_kopiokansio_on_rikkinainen_symlinkki(asiakas, aineisto, tmp_path):
    """iCloud-kansio voi olla irrotettu: symlinkki osoittaa olemattomaan."""
    varmuuskopio_polku().parent.mkdir(parents=True, exist_ok=True)
    varmuuskopio_polku().symlink_to(tmp_path / "irrotettu_levy")
    assert asiakas.get("/").status_code == 200


def test_nappi_kun_kopiokansio_on_rikkinainen_symlinkki(asiakas, aineisto, tmp_path):
    varmuuskopio_polku().parent.mkdir(parents=True, exist_ok=True)
    varmuuskopio_polku().symlink_to(tmp_path / "irrotettu_levy")
    vastaus = asiakas.post("/varmuuskopio", follow_redirects=False)
    assert vastaus.status_code == 303 and vastaus.headers["location"] == "/?kopio=virhe"
    assert not (tmp_path / "irrotettu_levy").exists()


def test_nappi_kun_kohde_on_tiedosto_ohjaa_virheeseen_ja_etusivu_nayttaa_sen(asiakas, aineisto):
    varmuuskopio_polku().write_text("tiedosto")
    vastaus = asiakas.post("/varmuuskopio", follow_redirects=False)
    assert vastaus.headers["location"] == "/?kopio=virhe"
    assert "Varmuuskopiota ei voitu ottaa" in asiakas.get("/?kopio=virhe").text


def test_etusivu_tulevaisuuden_kopiolla_ei_kaadu(asiakas, aineisto, monkeypatch):
    """Kone on ollut väärässä ajassa: kopion aika on tulevaisuudessa."""
    _kiinteä_aika(monkeypatch, datetime(2099, 1, 1, 12, 0, 0))
    varmuuskopio.ota()
    monkeypatch.setattr(varmuuskopio, "datetime", datetime)
    sivu = asiakas.get("/")
    assert sivu.status_code == 200
    assert "Viimeisin" in sivu.text


def test_etusivu_nayttaa_uusimman_kopion_tositemaaran(asiakas, aineisto):
    varmuuskopio.ota()
    _tosite(aineisto, "20.00")
    aineisto.commit()
    varmuuskopio.ota()
    assert "2 tositetta" in asiakas.get("/").text


def test_etusivun_kopiopolku_ei_vuoda_html_injektiota(asiakas, aineisto, tmp_path, monkeypatch):
    monkeypatch.setenv("KIRJANPITO_VARMUUSKOPIO", str(tmp_path / "<b>lihavoitu</b>"))
    assert "<b>lihavoitu</b>" not in asiakas.get("/").text


# --- Palautusmerkintä ja etusivun tila (commit 367a86f) -------------------------------------


def _muuta_palautusmerkintaa(arvo: str) -> None:
    kanta = sqlite3.connect(tietokanta_polku())
    kanta.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES (?, 0, ?)",
        (varmuuskopio.PALAUTUSASETUS, arvo),
    )
    kanta.commit()
    kanta.close()


def test_palautusmerkinta_ei_nay_ennen_palautusta(asiakas, aineisto):
    varmuuskopio.ota()
    assert "Kirjanpito palautettiin" not in asiakas.get("/").text


def test_palautusmerkinta_ilman_talteen_siirrettyja(asiakas, aineisto):
    """Tietokantaa ja Arkistoa ei ollut: ilmoitus ei näytä tyhjiä talteen-polkuja."""
    import shutil

    kopio = varmuuskopio.ota()
    aineisto.close()
    tietokanta_polku().unlink()
    shutil.rmtree(arkisto_polku())
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    sivu = asiakas.get("/").text
    assert f"kopiosta <code>{kopio.nimi}</code>" in sivu
    assert "Aiempi tilanne on tallessa." in sivu


def test_palautusmerkinta_ei_vuoda_html_injektiota(asiakas, aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    _muuta_palautusmerkintaa(
        json.dumps(
            {
                "aika": datetime.now().isoformat(),
                "kopio": "<script>alert(1)</script>",
                "tietokanta_talteen": "<img src=x onerror=alert(2)>",
                "arkisto_talteen": "",
            }
        )
    )
    sivu = asiakas.get("/").text
    assert "<script>alert(1)</script>" not in sivu
    assert "<img src=x" not in sivu


def test_vanha_palautusmerkinta_ei_nay(asiakas, aineisto):
    kopio = varmuuskopio.ota()
    aineisto.close()
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    _muuta_palautusmerkintaa(
        json.dumps(
            {
                "aika": "2020-01-01T10:00:00",
                "kopio": "vanha",
                "tietokanta_talteen": "",
                "arkisto_talteen": "",
            }
        )
    )
    assert "Kirjanpito palautettiin" not in asiakas.get("/").text


@pytest.mark.parametrize(
    "arvo",
    ["", "ei json", "[]", "null", '"teksti"', "42", '{"aika": 5}', '{"aika": "ei pvm"}', "{}"],
)
def test_rikkinainen_palautusmerkinta_ei_kaada_etusivua(asiakas, aineisto, arvo):
    kopio = varmuuskopio.ota()
    aineisto.close()
    varmuuskopio.palauta(kopio.kansio, salli_menetys=True)
    _muuta_palautusmerkintaa(arvo)
    assert asiakas.get("/").status_code == 200


def test_palautusmerkinta_paivittyy_toisella_palautuksella(aineisto, monkeypatch):
    eka = varmuuskopio.ota()
    aineisto.close()
    _kiinteä_aika(monkeypatch, datetime(2026, 10, 26, 21, 0, 0))
    varmuuskopio.palauta(eka.kansio, salli_menetys=True)
    _kiinteä_aika(monkeypatch, datetime(2026, 10, 26, 21, 0, 5))
    varmuuskopio.palauta(eka.kansio, salli_menetys=True)
    kanta = sqlite3.connect(tietokanta_polku())
    kanta.row_factory = sqlite3.Row
    try:
        tieto = varmuuskopio.viimeisin_palautus(kanta)
        rivit = kanta.execute(
            "SELECT COUNT(*) FROM asetukset WHERE avain = ?", (varmuuskopio.PALAUTUSASETUS,)
        ).fetchone()[0]
    finally:
        kanta.close()
    assert rivit == 1 and tieto["aika"] == datetime(2026, 10, 26, 21, 0, 5)


def test_palautuksen_jalkeen_etusivu_ei_nayta_negatiivisia_uusia(asiakas, aineisto):
    """Vanhempi kopio palautetaan, uudempi kopio (enemmän tositteita) jää listaan."""
    vanha = varmuuskopio.ota()
    _tosite(aineisto, "20.00")
    aineisto.commit()
    varmuuskopio.ota()
    aineisto.close()
    varmuuskopio.palauta(vanha.kansio, salli_menetys=True)
    sivu = asiakas.get("/")
    assert sivu.status_code == 200
    assert "Kopion jälkeen on kirjattu" not in sivu.text


def test_etusivu_kopion_jalkeen_kirjatut_monikko(asiakas, aineisto):
    varmuuskopio.ota()
    _tosite(aineisto, "20.00")
    _tosite(aineisto, "30.00")
    assert "Kopion jälkeen on kirjattu 2 tositetta" in asiakas.get("/").text


def test_luettelo_jonka_tiedostot_on_numerolista_ei_kaada_listaa(aineisto):
    varmuuskopio.ota()
    muu = varmuuskopio_polku() / "muu"
    muu.mkdir()
    (muu / "sisalto.json").write_text(
        json.dumps({"aika": "2026-10-26T10:00:00", "tiedostot": [1, 2], "tositteita": 1})
    )
    assert len(varmuuskopio.listaa()) == 1
