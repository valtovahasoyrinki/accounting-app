"""Saapuneet-käsittelyn reunatapaukset: tilasiirtymät, kilpatilanteet, katoavat tiedostot,
erikoismerkkiset tiedostonimet, arkistointi, kaatumisesta toipuminen ja asetuksista tulevat kannat.

Claude API korvataan aina Valekutsulla (ks. tests/apu_saapuneet.py)."""

import json
import os
import shutil
import threading
import time
import unicodedata
from datetime import date, timedelta
from decimal import Decimal

import pytest
from PIL import Image

from app import luenta, saapuneet, tietokanta, tositteet
from app.asetukset import arkisto_polku, saapuneet_polku
from app.tositteet import TositeVirhe
from tests.apu import osto
from tests.apu_saapuneet import (
    EHDOTUS,
    Valekutsu,
    kuva,
    luettu,
    pdf,
    rivi_tilaan,
    tosite,
    vastaus,
)

D = Decimal


def _kaikki_tiedostot(juuri):
    return sorted(str(p.relative_to(juuri)) for p in juuri.rglob("*") if p.is_file())


def _ajossa(*funktiot):
    """Ajaa funktiot rinnakkain omissa säikeissään ja palauttaa (tulos | poikkeus) -listan."""
    tulokset = [None] * len(funktiot)

    def suorita(i, f):
        try:
            tulokset[i] = f()
        except BaseException as virhe:  # noqa: BLE001
            tulokset[i] = virhe

    saikeet = [threading.Thread(target=suorita, args=(i, f)) for i, f in enumerate(funktiot)]
    for s in saikeet:
        s.start()
    for s in saikeet:
        s.join(timeout=30)
        assert not s.is_alive(), "säie jäi jumiin"
    return tulokset


# --- Tilasiirtymät -------------------------------------------------------------------------


def test_sallitut_tilasiirtymat_lapi_koko_elinkaaren(yhteys):
    kuva("a.jpg")
    kuva("b.jpg")
    saapuneet.synkronoi(yhteys)
    assert {s.tila for s in saapuneet.synkronoi(yhteys).kesken} == {"odottaa"}
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS), vastaus("x"), vastaus("y")))
    a, b = saapuneet.synkronoi(yhteys).kesken
    assert (a.tila, b.tila) == ("luettu", "epäonnistui")
    saapuneet.lue_uudelleen(yhteys, b.id)
    assert saapuneet.hae(yhteys, b.id).tila == "odottaa"
    assert saapuneet.hae(yhteys, b.id).virhe is None
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS)))
    assert saapuneet.hae(yhteys, b.id).tila == "luettu"
    saapuneet.hyvaksy(yhteys, a.id, tosite())
    saapuneet.hylkaa(yhteys, b.id)
    assert saapuneet.hae(yhteys, a.id).tila == "hyväksytty"
    assert saapuneet.hae(yhteys, b.id).tila == "hylätty"
    assert saapuneet.odottavia(yhteys) == 0


@pytest.mark.parametrize("loppu", ["hyväksytty", "hylätty"])
def test_lopputilat_ovat_lopullisia(yhteys, loppu):
    s, _ = luettu(yhteys)
    if loppu == "hyväksytty":
        saapuneet.hyvaksy(yhteys, s.id, tosite())
    else:
        saapuneet.hylkaa(yhteys, s.id)
    ennen = saapuneet.hae(yhteys, s.id)
    arkisto_ennen = _kaikki_tiedostot(arkisto_polku())
    with pytest.raises(TositeVirhe, match="jo käsitelty"):
        saapuneet.hyvaksy(yhteys, s.id, tosite())
    with pytest.raises(TositeVirhe, match="jo käsitelty"):
        saapuneet.hylkaa(yhteys, s.id)
    saapuneet.lue_uudelleen(yhteys, s.id)  # ei vaikutusta
    assert saapuneet.lue_odottavat(asiakas=Valekutsu()) == 0
    assert saapuneet.hae(yhteys, s.id) == ennen
    assert _kaikki_tiedostot(arkisto_polku()) == arkisto_ennen
    assert len(tositteet.listaa(yhteys)) == (1 if loppu == "hyväksytty" else 0)


def test_lue_uudelleen_ei_kosketa_odottavaa_eika_lopputiloja(yhteys):
    odottaa = rivi_tilaan(yhteys, "a.jpg", "odottaa")
    saapuneet.lue_uudelleen(yhteys, odottaa)
    assert saapuneet.hae(yhteys, odottaa).tila == "odottaa"
    saapuneet.lue_uudelleen(yhteys, 999)  # tuntematon id ei kaada


def test_odottavan_voi_kirjata_kasin_ja_lahde_on_kasin(yhteys):
    """Jos Claude ei ehtinyt lukea, tiedot ovat Valton: lähde ei saa olla 'ai'."""
    kuva()
    [s] = saapuneet.synkronoi(yhteys).kesken
    assert s.tila == "odottaa"
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    assert tositteet.hae(yhteys, tosite_id).lahde == "käsin"


def test_epaonnistuneen_luennan_kirjaus_on_kasin_ja_luetun_ai(yhteys):
    s, _ = luettu(yhteys, "a.jpg")
    kuva("b.jpg")
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus("x"), vastaus("y")))
    b = next(x for x in saapuneet.synkronoi(yhteys).kesken if x.tiedostonimi == "b.jpg")
    assert b.tila == "epäonnistui" and b.ehdotus is None
    a_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    b_id = saapuneet.hyvaksy(yhteys, b.id, tosite(vastapuoli="K-Rauta", pvm=date(2026, 10, 21)))
    assert tositteet.hae(yhteys, a_id).lahde == "ai"
    assert tositteet.hae(yhteys, b_id).lahde == "käsin"


def test_luonnos_ei_synny_luennasta_eika_vaikuta_summiin(yhteys):
    """Ehto 1: luettu ehdotus ei ole kirjanpitoa ennen hyväksyntää."""
    s, _ = luettu(yhteys)
    assert s.tila == "luettu"
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    assert yhteys.execute("SELECT COUNT(*) FROM tosite_rivit").fetchone()[0] == 0
    yv = tositteet.yhteenveto(yhteys, 2026)
    assert (yv.menot, yv.vahennettava_alv, yv.tulot) == (D("0"), D("0"), D("0"))
    saapuneet.hylkaa(yhteys, s.id)
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0


# --- Kilpatilanteet ------------------------------------------------------------------------


def test_luenta_valmistuu_hyvaksynnan_jalkeen_ei_ylikirjoita_tilaa(yhteys):
    """Taustaluenta on API-kutsussa, kun Valto hyväksyy kuitin käsin. Myöhästynyt tulos hylätään."""
    kuva()
    [s] = saapuneet.synkronoi(yhteys).kesken

    def hyvaksy_kesken_kutsun(pyynto):
        toinen = tietokanta.yhdista()
        try:
            saapuneet.hyvaksy(toinen, s.id, tosite())
        finally:
            toinen.close()
        return vastaus(EHDOTUS | {"vastapuoli": "Myöhästynyt"})

    saapuneet.lue_odottavat(asiakas=Valekutsu(hyvaksy_kesken_kutsun))
    rivi = saapuneet.hae(yhteys, s.id)
    assert rivi.tila == "hyväksytty" and rivi.ehdotus is None
    assert len(tositteet.listaa(yhteys)) == 1


def test_luenta_valmistuu_hylkayksen_jalkeen_ei_ylikirjoita_tilaa(yhteys):
    kuva()
    [s] = saapuneet.synkronoi(yhteys).kesken

    def hylkaa_kesken_kutsun(pyynto):
        toinen = tietokanta.yhdista()
        try:
            saapuneet.hylkaa(toinen, s.id)
        finally:
            toinen.close()
        return vastaus(EHDOTUS)

    saapuneet.lue_odottavat(asiakas=Valekutsu(hylkaa_kesken_kutsun))
    assert saapuneet.hae(yhteys, s.id).tila == "hylätty"


def test_kaksi_hyvaksyntaa_samaan_aikaan_tekee_yhden_tositteen(yhteys, monkeypatch):
    """Tuplaklikkaus: molemmat ohittavat tilatarkistuksen, mutta vain toinen saa tallentaa."""
    s, alkuperainen = luettu(yhteys)
    portti = threading.Barrier(2, timeout=10)
    alkuperainen_hae = saapuneet.hae

    def hae_ja_odota(yhteys_, saapunut_id):
        tulos = alkuperainen_hae(yhteys_, saapunut_id)
        portti.wait()  # molemmat näkevät tilan "luettu"
        return tulos

    monkeypatch.setattr(saapuneet, "hae", hae_ja_odota)

    def yrita():
        y = tietokanta.yhdista()
        try:
            return saapuneet.hyvaksy(y, s.id, tosite())
        finally:
            y.close()

    tulokset = _ajossa(yrita, yrita)
    onnistuneet = [t for t in tulokset if isinstance(t, int)]
    virheet = [t for t in tulokset if not isinstance(t, int)]
    assert len(onnistuneet) == 1, tulokset
    assert len(virheet) == 1 and isinstance(virheet[0], TositeVirhe), tulokset
    monkeypatch.setattr(saapuneet, "hae", alkuperainen_hae)
    assert [t.numero for t in tositteet.listaa(yhteys)] == ["2026-001"]
    rivi = saapuneet.hae(yhteys, s.id)
    assert (rivi.tila, rivi.tosite_id) == ("hyväksytty", onnistuneet[0])
    # Arkistossa tasan yksi tiedosto, ei väliaikaisia, ja sisältö on alkuperäinen.
    [tiedosto] = [p for p in arkisto_polku().rglob("*") if p.is_file()]
    assert tiedosto.read_bytes() == alkuperainen and not tiedosto.name.startswith(".")
    assert list(saapuneet_polku().iterdir()) == []


def test_hyvaksynta_ja_hylkays_samaan_aikaan_jättää_yhden_lopputilan(yhteys, monkeypatch):
    s, _ = luettu(yhteys)
    portti = threading.Barrier(2, timeout=10)
    alkuperainen_hae = saapuneet.hae

    def hae_ja_odota(yhteys_, saapunut_id):
        tulos = alkuperainen_hae(yhteys_, saapunut_id)
        portti.wait()
        return tulos

    monkeypatch.setattr(saapuneet, "hae", hae_ja_odota)

    def hyvaksy():
        y = tietokanta.yhdista()
        try:
            return saapuneet.hyvaksy(y, s.id, tosite())
        finally:
            y.close()

    def hylkaa():
        y = tietokanta.yhdista()
        try:
            return saapuneet.hylkaa(y, s.id)
        finally:
            y.close()

    tulokset = _ajossa(hyvaksy, hylkaa)
    assert sum(isinstance(t, BaseException) for t in tulokset) <= 1, tulokset
    for t in tulokset:
        assert not isinstance(t, BaseException) or isinstance(t, TositeVirhe), tulokset
    monkeypatch.setattr(saapuneet, "hae", alkuperainen_hae)
    rivi = saapuneet.hae(yhteys, s.id)
    tositteita = len(tositteet.listaa(yhteys))
    if rivi.tila == "hyväksytty":
        assert tositteita == 1 and rivi.tosite_id
    else:
        assert rivi.tila == "hylätty" and tositteita == 0
    # Tiedosto on tasan yhdessä paikassa.
    assert list(saapuneet_polku().iterdir()) == []
    assert len(_kaikki_tiedostot(arkisto_polku())) == 1


def test_kaksi_eri_kuittia_samaan_aikaan_saavat_perakkaiset_numerot(yhteys):
    a, _ = luettu(yhteys, "a.jpg")
    b, _ = luettu(yhteys, "b.jpg")
    portti = threading.Barrier(2, timeout=10)

    def kirjaa(saapunut, vastapuoli):
        def f():
            y = tietokanta.yhdista()
            try:
                portti.wait()
                return saapuneet.hyvaksy(y, saapunut.id, tosite(vastapuoli=vastapuoli))
            finally:
                y.close()

        return f

    tulokset = _ajossa(kirjaa(a, "Bauhaus"), kirjaa(b, "K-Rauta"))
    assert all(isinstance(t, int) for t in tulokset), tulokset
    assert sorted(t.numero for t in tositteet.listaa(yhteys)) == ["2026-001", "2026-002"]
    nimet = _kaikki_tiedostot(arkisto_polku())
    assert len(nimet) == 2 and len(set(nimet)) == 2
    assert not any("kesken" in n for n in nimet)


def test_rinnakkaiset_taustaluennat_eivat_lue_samaa_kahdesti(yhteys):
    kuva()
    saapuneet.synkronoi(yhteys)
    sisakkainen = []

    def sisalla(pyynto):
        # Toinen luenta samaan aikaan: lukko estää, eikä se kutsu API:a.
        sisakkainen.append(saapuneet.lue_odottavat(asiakas=Valekutsu()))
        sisakkainen.append(saapuneet.luenta_kaynnissa())
        return vastaus(EHDOTUS)

    assert saapuneet.lue_odottavat(asiakas=Valekutsu(sisalla)) == 1
    assert sisakkainen == [0, True]
    assert not saapuneet.luenta_kaynnissa()  # lukko vapautui


def test_kaynnista_taustaluenta_ei_kaynnista_toista_kun_lukko_on_varattu(monkeypatch):
    kaynnit = []
    monkeypatch.setattr(saapuneet, "lue_odottavat", lambda *a, **k: kaynnit.append(1))
    assert saapuneet._taustaluenta.acquire(blocking=False)
    try:
        saapuneet.kaynnista_taustaluenta()
    finally:
        saapuneet._taustaluenta.release()
    assert kaynnit == []


def test_odottamaton_virhe_ei_pysayta_muiden_luentaa_eika_jata_lukkoa(yhteys, monkeypatch):
    kuva("a.jpg")
    kuva("b.jpg")
    saapuneet.synkronoi(yhteys)
    asiakas = Valekutsu(RuntimeError("yllätys"), vastaus(EHDOTUS))
    assert saapuneet.lue_odottavat(asiakas=asiakas) == 2
    a, b = saapuneet.synkronoi(yhteys).kesken
    assert (a.tila, b.tila) == ("epäonnistui", "luettu")
    assert a.virhe and "yllätys" not in a.virhe  # sisäistä virhettä ei näytetä käyttäjälle
    assert not saapuneet.luenta_kaynnissa()


def test_liian_iso_kuva_on_epaonnistunut_luenta_ei_jumi(yhteys, monkeypatch):
    """Pillow nostaa DecompressionBombErrorin (ei OSError) liian suurille kuville."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    kuva("iso.jpg", koko=(100, 100))
    saapuneet.synkronoi(yhteys)
    assert saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS))) == 1
    [s] = saapuneet.synkronoi(yhteys).kesken
    assert s.tila == "epäonnistui" and s.virhe


# --- Tiedosto katoaa kesken ----------------------------------------------------------------


def test_tiedosto_poistettu_ennen_hyvaksyntaa(yhteys):
    s, _ = luettu(yhteys)
    s.polku.unlink()
    with pytest.raises(TositeVirhe, match="ei enää löydy"):
        saapuneet.hyvaksy(yhteys, s.id, tosite())
    assert tositteet.listaa(yhteys) == []
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"
    assert saapuneet.synkronoi(yhteys).kesken == []


def test_kopiointi_epaonnistuu_ei_tositetta_ei_roskaa_eika_kuluta_numeroa(yhteys, monkeypatch):
    s, alkuperainen = luettu(yhteys)
    oikea = shutil.copy2

    def rikki(*args, **kwargs):
        raise OSError("levy täynnä")

    monkeypatch.setattr(shutil, "copy2", rikki)
    with pytest.raises(TositeVirhe):
        saapuneet.hyvaksy(yhteys, s.id, tosite())
    monkeypatch.setattr(shutil, "copy2", oikea)
    assert tositteet.listaa(yhteys) == []
    assert s.polku.read_bytes() == alkuperainen
    assert _kaikki_tiedostot(arkisto_polku()) == []
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"
    # Numeroa ei kulunut: seuraava onnistunut kirjaus on 001.
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    assert tositteet.hae(yhteys, tosite_id).numero == "2026-001"


def test_kuitti_muuttui_kesken_hyvaksynnan(yhteys):
    """Sama nimi, eri sisältö (esim. iCloud-konflikti): ei arkistoida eri tiedostoa tositteelle."""
    s, _ = luettu(yhteys)
    s.polku.write_bytes(b"aivan eri sisalto")
    with pytest.raises(TositeVirhe, match="muuttui"):
        saapuneet.hyvaksy(yhteys, s.id, tosite())
    assert tositteet.listaa(yhteys) == []
    assert s.polku.read_bytes() == b"aivan eri sisalto"  # alkuperäistä ei kosketa
    assert _kaikki_tiedostot(arkisto_polku()) == []


def test_tiedosto_poistetaan_commitin_ja_viimeistelyn_valissa(yhteys, monkeypatch):
    """Valto poistaa kuitin Saapuneista täsmälleen sillä hetkellä, kun arkistointi viimeistellään."""
    s, alkuperainen = luettu(yhteys)
    oikea = saapuneet._viimeistele

    def poista_ensin(valiaikainen, kohde, lahde):
        lahde.unlink()
        oikea(valiaikainen, kohde, lahde)

    monkeypatch.setattr(saapuneet, "_viimeistele", poista_ensin)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    kohde = arkisto_polku() / tositteet.hae(yhteys, tosite_id).tiedosto
    assert kohde.read_bytes() == alkuperainen


def test_hylkays_kun_tiedosto_jo_poissa(yhteys):
    s, _ = luettu(yhteys)
    s.polku.unlink()
    saapuneet.hylkaa(yhteys, s.id)
    rivi = saapuneet.hae(yhteys, s.id)
    assert rivi.tila == "hylätty" and rivi.arkistopolku is None


def test_hylkays_kaatuu_siirrossa_rivi_ja_tiedosto_pysyvat_ennallaan(yhteys, monkeypatch):
    s, alkuperainen = luettu(yhteys)

    def rikki(*args, **kwargs):
        raise OSError("ei oikeuksia")

    oikea = shutil.move
    monkeypatch.setattr(shutil, "move", rikki)
    with pytest.raises(OSError):
        saapuneet.hylkaa(yhteys, s.id)
    monkeypatch.setattr(shutil, "move", oikea)
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"
    assert s.polku.read_bytes() == alkuperainen
    assert not yhteys.in_transaction


@pytest.mark.parametrize("nimi", ["lasku.pdf", "kuitti.jpg"])
def test_tiedosto_katoaa_ennen_luentaa(yhteys, nimi):
    """PDF ja kuva: puuttuva tiedosto on 'epäonnistui', ei poikkeus, joka kaataa taustasäikeen."""
    polku = pdf(nimi) if nimi.endswith("pdf") else kuva(nimi)
    [s] = saapuneet.synkronoi(yhteys).kesken
    polku.unlink()
    with pytest.raises(luenta.LuentaVirhe):
        luenta.lue(polku, [], ["25.5"], asiakas=Valekutsu())
    # Taustaluenta ohittaa rivin, jonka tiedostoa ei ole, eikä kutsu API:a.
    asiakas = Valekutsu()
    assert saapuneet.lue_odottavat(asiakas=asiakas) == 0
    assert asiakas.pyynnot == []
    assert saapuneet.hae(yhteys, s.id).tila == "odottaa"


def test_tiedosto_palaa_samalla_nimella_ja_luetaan(yhteys):
    polku = kuva()
    [s] = saapuneet.synkronoi(yhteys).kesken
    tavut = polku.read_bytes()
    polku.unlink()
    assert saapuneet.lue_odottavat(asiakas=Valekutsu()) == 0
    polku.write_bytes(tavut)
    assert saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS))) == 1
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"


def test_sivupalkin_maara_vastaa_listaa_kun_tiedosto_poistetaan(yhteys):
    polku = kuva()
    saapuneet.synkronoi(yhteys)
    assert saapuneet.odottavia(yhteys) == 1
    polku.unlink()
    assert len(saapuneet.synkronoi(yhteys).kesken) == 0
    assert saapuneet.odottavia(yhteys) == 0


def test_muokattu_tiedosto_ei_jata_orpoa_rivia(yhteys):
    polku = kuva()
    saapuneet.synkronoi(yhteys)
    Image.new("RGB", (10, 10), (1, 2, 3)).save(polku)  # sama nimi, uusi sisältö
    saapuneet.synkronoi(yhteys)
    assert saapuneet.odottavia(yhteys) == 1


def test_rinnakkainen_synkronointi_ei_tuhoa_kesken_olevan_hyvaksynnan_kopiota(yhteys, monkeypatch):
    s, alkuperainen = luettu(yhteys)
    toinen = tietokanta.yhdista()
    oikea = saapuneet.tarkiste
    kerran = []

    def tarkiste_ja_toinen_sivu(polku):
        tulos = oikea(polku)
        if polku.name.endswith(saapuneet.VALIAIKAINEN) and not kerran:
            kerran.append(1)
            saapuneet.korjaa_keskeneraiset(toinen)  # esim. HTMX-päivitys samaan aikaan
        return tulos

    monkeypatch.setattr(saapuneet, "tarkiste", tarkiste_ja_toinen_sivu)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    toinen.close()
    liite = arkisto_polku() / tositteet.hae(yhteys, tosite_id).tiedosto
    assert liite.is_file() and liite.read_bytes() == alkuperainen


# --- Kaatumisesta toipuminen ---------------------------------------------------------------


def test_kaatuminen_commitin_jalkeen_viimeistellaan_seuraavassa_synkronoinnissa(
    yhteys, monkeypatch
):
    s, alkuperainen = luettu(yhteys)
    oikea = saapuneet._viimeistele
    monkeypatch.setattr(saapuneet, "_viimeistele", lambda *args: None)  # prosessi kuolee tähän
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    monkeypatch.setattr(saapuneet, "_viimeistele", oikea)
    kohde = arkisto_polku() / tositteet.hae(yhteys, tosite_id).tiedosto
    assert not kohde.exists() and s.polku.exists()
    assert [p.name for p in kohde.parent.iterdir()] == [f".{kohde.name}.kesken"]
    tulos = saapuneet.synkronoi(yhteys)
    assert kohde.read_bytes() == alkuperainen
    assert not s.polku.exists()
    assert list(kohde.parent.iterdir()) == [kohde]
    assert tulos.kesken == [] and tulos.kaksoiskappaleet == []


def test_kaatuminen_ennen_committia_poistaa_vain_oman_kopion(yhteys):
    s, alkuperainen = luettu(yhteys)
    (arkisto_polku() / "2026").mkdir(parents=True)
    jaanne = arkisto_polku() / "2026" / ".2026-10-20_001_Bauhaus-Espoo.jpg.kesken"
    jaanne.write_bytes(alkuperainen)
    vanha = time.time() - saapuneet.KESKEN_IKA_S - 1  # kaatumisesta on kulunut aikaa
    os.utime(jaanne, (vanha, vanha))
    saapuneet.synkronoi(yhteys)
    assert not jaanne.exists()
    assert s.polku.read_bytes() == alkuperainen  # alkuperäinen ei koskaan häviä
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"


def test_korjaus_ei_kosketa_muita_piilotiedostoja_arkistossa(yhteys):
    (arkisto_polku() / "2026").mkdir(parents=True)
    muu = arkisto_polku() / "2026" / ".DS_Store"
    muu.write_bytes(b"x")
    saapuneet.synkronoi(yhteys)
    assert muu.exists()


def test_epaonnistunut_tallennus_poistaa_vain_oman_valiaikaisen_kopion(yhteys):
    s, _ = luettu(yhteys)
    with pytest.raises(TositeVirhe):
        saapuneet.hyvaksy(yhteys, s.id, tosite(vastapuoli=""))
    assert _kaikki_tiedostot(arkisto_polku()) == []
    assert s.polku.exists()


# --- Numerointi ----------------------------------------------------------------------------


def test_numerointi_aukoton_hylkayksen_epaonnistumisen_ja_mitatoinnin_yli(yhteys, monkeypatch):
    a, _ = luettu(yhteys, "a.jpg")
    b, _ = luettu(yhteys, "b.jpg")
    c, _ = luettu(yhteys, "c.jpg")
    d, _ = luettu(yhteys, "d.jpg")
    id1 = saapuneet.hyvaksy(yhteys, a.id, tosite())
    saapuneet.hylkaa(yhteys, b.id)  # hylkäys ei kuluta numeroa
    with pytest.raises(TositeVirhe):  # validointivirhe ei kuluta numeroa
        saapuneet.hyvaksy(yhteys, c.id, tosite(vastapuoli=""))
    tositteet.mitatoi(yhteys, id1, "Väärä summa")  # mitätöity pitää numeronsa
    id2 = saapuneet.hyvaksy(yhteys, c.id, tosite(vastapuoli="K-Rauta"))
    id3 = saapuneet.hyvaksy(yhteys, d.id, tosite(vastapuoli="Tokmanni"))
    numerot = [tositteet.hae(yhteys, i).numero for i in (id1, id2, id3)]
    assert numerot == ["2026-001", "2026-002", "2026-003"]
    nimet = sorted(p.name for p in (arkisto_polku() / "2026").iterdir())
    assert nimet == [
        "2026-10-20_001_Bauhaus-Espoo.jpg",
        "2026-10-20_002_K-Rauta.jpg",
        "2026-10-20_003_Tokmanni.jpg",
    ]


def test_mitatointi_ei_poista_arkistoitua_kuittia(yhteys):
    s, alkuperainen = luettu(yhteys)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    tositteet.mitatoi(yhteys, tosite_id, "Kirjattu väärälle vuodelle")
    t = tositteet.hae(yhteys, tosite_id)
    assert t.tila == "mitätöity" and t.tiedosto
    assert (arkisto_polku() / t.tiedosto).read_bytes() == alkuperainen
    rivi = saapuneet.hae(yhteys, s.id)
    assert (rivi.tila, rivi.tosite_id, rivi.arkistopolku) == ("hyväksytty", tosite_id, t.tiedosto)


def test_hyvaksytyn_saapuneen_tositetta_ei_voi_poistaa(yhteys):
    s, _ = luettu(yhteys)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        yhteys.execute("DELETE FROM tositteet WHERE id = ?", (tosite_id,))


# --- Tiedostonimet -------------------------------------------------------------------------

NIMET = [
    "Kuitti äö Å 12.jpg",
    "K-Market (Äänekoski) #3 100% & co.JPG",
    "tosite+plus=yhtä.png",
    "a'b\"c.jpg",
    "väli  kaksi   .jpeg",
    "emoji😀.jpg",
    unicodedata.normalize("NFD", "Käyttö Ääni.jpg"),
    "pitkä" + "ä" * 100 + ".jpg",
    "-alkaa-viivalla.jpg",
    "kuitti..kaksi.pistettä.jpg",
    "IMG_0001.HEIC",
]


def _tee_nimi(nimi):
    if nimi.lower().endswith(".heic"):
        from pillow_heif import from_pillow

        kansio = saapuneet_polku()
        kansio.mkdir(parents=True, exist_ok=True)
        from_pillow(Image.new("RGB", (30, 40), (7, 7, 7))).save(kansio / nimi)
    else:
        kuva(nimi)


@pytest.mark.parametrize("nimi", NIMET)
def test_erikoismerkkinen_tiedostonimi_kulkee_luennasta_arkistoon(yhteys, nimi):
    _tee_nimi(nimi)
    alkuperainen = (saapuneet_polku() / nimi).read_bytes()
    [s] = saapuneet.synkronoi(yhteys).kesken
    assert s.tiedostonimi == nimi
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS)))
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    t = tositteet.hae(yhteys, tosite_id)
    paate = "." + nimi.rsplit(".", 1)[1].lower()
    assert t.tiedosto == f"2026/2026-10-20_001_Bauhaus-Espoo{paate}"
    assert (arkisto_polku() / t.tiedosto).read_bytes() == alkuperainen
    assert list(saapuneet_polku().iterdir()) == []


@pytest.mark.parametrize("nimi", NIMET)
def test_erikoismerkkinen_tiedostonimi_sailyy_hylatyissa(yhteys, nimi):
    _tee_nimi(nimi)
    [s] = saapuneet.synkronoi(yhteys).kesken
    saapuneet.hylkaa(yhteys, s.id)
    assert (arkisto_polku() / "Hylätyt" / nimi).is_file()
    assert saapuneet.hae(yhteys, s.id).arkistopolku == f"Hylätyt/{nimi}"


@pytest.mark.parametrize(
    "vastapuoli",
    ["../../../evil", "/etc/passwd", "a\\b..\\c", "a\x00b", "C:\\Windows", "Ö/Ä & Co: <test>"],
)
def test_vastapuolen_nimi_ei_vie_tiedostoa_arkiston_ulkopuolelle(yhteys, vastapuoli):
    s, _ = luettu(yhteys)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite(vastapuoli=vastapuoli))
    kohde = (arkisto_polku() / tositteet.hae(yhteys, tosite_id).tiedosto).resolve()
    assert kohde.is_file()
    assert kohde.parent == (arkisto_polku() / "2026").resolve()
    assert "/" not in kohde.name and "\\" not in kohde.name and "\x00" not in kohde.name
    assert _kaikki_tiedostot(arkisto_polku().parent / "Arkisto") == [
        str(kohde.relative_to(arkisto_polku().resolve()))
    ]


def test_nimeksi_hajotettu_unicode_sama_kuin_yhdistetty():
    assert saapuneet._nimeksi(unicodedata.normalize("NFD", "Äänekoski")) == "Äänekoski"


# --- Arkistonimet eivät ylikirjoita ---------------------------------------------------------


def test_arkistonimen_toistuva_tormays_antaa_2_3_4(yhteys):
    (arkisto_polku() / "2026").mkdir(parents=True)
    vanhat = {}
    for paate in ("", "-2", "-3"):
        p = arkisto_polku() / "2026" / f"2026-10-20_001_Bauhaus-Espoo{paate}.jpg"
        p.write_bytes(b"vanha" + paate.encode())
        vanhat[p] = p.read_bytes()
    s, alkuperainen = luettu(yhteys)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    t = tositteet.hae(yhteys, tosite_id)
    assert t.tiedosto.endswith("_Bauhaus-Espoo-4.jpg")
    assert (arkisto_polku() / t.tiedosto).read_bytes() == alkuperainen
    assert all(p.read_bytes() == sisalto for p, sisalto in vanhat.items())


def test_sama_tiedostonimi_hylataan_kahdesti_ei_ylikirjoita(yhteys):
    kuva("IMG_0001.jpg")
    [a] = saapuneet.synkronoi(yhteys).kesken
    eka = a.polku.read_bytes()
    saapuneet.hylkaa(yhteys, a.id)
    kuva("IMG_0001.jpg")  # puhelin aloittaa numeroinnin alusta: sama nimi, uusi kuva
    [b] = saapuneet.synkronoi(yhteys).kesken
    toka = b.polku.read_bytes()
    saapuneet.hylkaa(yhteys, b.id)
    assert eka != toka
    assert (arkisto_polku() / "Hylätyt" / "IMG_0001.jpg").read_bytes() == eka
    assert (arkisto_polku() / "Hylätyt" / "IMG_0001-2.jpg").read_bytes() == toka


def test_kaksoiskappaleet_samalla_nimella_eivat_ylikirjoita(yhteys):
    s, alkuperainen = luettu(yhteys, "IMG_1.jpg")
    saapuneet.hyvaksy(yhteys, s.id, tosite())
    for _ in range(2):
        (saapuneet_polku() / "IMG_1.jpg").write_bytes(alkuperainen)
        saapuneet.synkronoi(yhteys)
        saapuneet.siirra_kaksoiskappale(yhteys, "IMG_1.jpg")
    kansio = arkisto_polku() / "Kaksoiskappaleet"
    assert sorted(p.name for p in kansio.iterdir()) == ["IMG_1-2.jpg", "IMG_1.jpg"]


# --- Kaksoiskappaleet ----------------------------------------------------------------------


def test_kaksi_samaa_tiedostoa_kansiossa_on_yksi_kuitti(yhteys):
    a = kuva("a.jpg")
    (saapuneet_polku() / "b.jpg").write_bytes(a.read_bytes())
    tulos = saapuneet.synkronoi(yhteys)
    assert len(tulos.kesken) == 1
    assert yhteys.execute("SELECT COUNT(*) FROM saapuneet").fetchone()[0] == 1
    saapuneet.hyvaksy(yhteys, tulos.kesken[0].id, tosite())
    # Toinen jää kansioon ja tunnistetaan jo käsitellyksi.
    jalkeen = saapuneet.synkronoi(yhteys)
    assert jalkeen.kesken == [] and len(jalkeen.kaksoiskappaleet) == 1


def test_sama_tiedosto_toistuvilla_synkronoinneilla_ei_lisaa_rivia(yhteys):
    kuva()
    for _ in range(5):
        saapuneet.synkronoi(yhteys)
    assert yhteys.execute("SELECT COUNT(*) FROM saapuneet").fetchone()[0] == 1


def test_hylatty_kuitti_palaa_kansioon_tunnistetaan_kaksoiskappaleeksi(yhteys):
    polku = kuva()
    [s] = saapuneet.synkronoi(yhteys).kesken
    tavut = polku.read_bytes()
    saapuneet.hylkaa(yhteys, s.id)
    (saapuneet_polku() / "uudelleen.jpg").write_bytes(tavut)
    tulos = saapuneet.synkronoi(yhteys)
    [(polku_, aiempi)] = tulos.kaksoiskappaleet
    assert tulos.kesken == [] and aiempi.tila == "hylätty" and polku_.name == "uudelleen.jpg"


def test_kaksoiskappaleeksi_ei_siirreta_kasittelematonta_kuittia(yhteys):
    s, alkuperainen = luettu(yhteys)
    with pytest.raises(TositeVirhe, match="ei ole kaksoiskappale"):
        saapuneet.siirra_kaksoiskappale(yhteys, s.tiedostonimi)
    assert s.polku.read_bytes() == alkuperainen
    assert not (arkisto_polku() / "Kaksoiskappaleet").exists()
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"


@pytest.mark.parametrize(
    "nimi",
    ["../x.jpg", "..", ".", "", "a/b.jpg", "/etc/passwd", ".piilo.jpg", "ei-ole.jpg", "a\x00.jpg"],
)
def test_kaksoiskappaleen_siirto_hylkaa_vaaran_nimen(yhteys, nimi):
    kuva("oikea.jpg")
    ulkopuolinen = saapuneet_polku().parent / "x.jpg"
    ulkopuolinen.write_bytes(b"ulkopuolinen")
    with pytest.raises(TositeVirhe):
        saapuneet.siirra_kaksoiskappale(yhteys, nimi)
    assert ulkopuolinen.read_bytes() == b"ulkopuolinen"
    assert (saapuneet_polku() / "oikea.jpg").exists()


def test_kansio_nimella_jpg_ei_ole_kuitti(yhteys):
    (saapuneet_polku() / "kansio.jpg").mkdir(parents=True)
    with pytest.raises(TositeVirhe):
        saapuneet.siirra_kaksoiskappale(yhteys, "kansio.jpg")
    assert saapuneet.synkronoi(yhteys).kesken == []


# --- Mitä kansiosta otetaan mukaan ----------------------------------------------------------


def test_synkronointi_ohittaa_piilotiedostot_alikansiot_ja_keskeneraiset_ladattavat(
    yhteys, tmp_path
):
    kuva("hyva.jpg")
    kansio = saapuneet_polku()
    kuva(".piilotettu.jpg")
    (kansio / ".hyva.jpg.icloud").write_bytes(b"paikkamerkki")
    (kansio / "lataus.jpg.crdownload").write_bytes(b"x")
    (kansio / "ilman_paatetta").write_bytes(b"x")
    (kansio / "kansio.jpg").mkdir()
    (kansio / "ala").mkdir()
    kuva("ala/sisalla.jpg") if False else Image.new("RGB", (5, 5)).save(
        kansio / "ala" / "sisalla.jpg"
    )
    assert [s.tiedostonimi for s in saapuneet.synkronoi(yhteys).kesken] == ["hyva.jpg"]


def test_symbolinen_linkki_arkistoidaan_oikeana_tiedostona(yhteys, tmp_path):
    ulkona = tmp_path / "ulkona.jpg"
    Image.new("RGB", (12, 12), (3, 3, 3)).save(ulkona)
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True)
    (kansio / "linkki.jpg").symlink_to(ulkona)
    [s] = saapuneet.synkronoi(yhteys).kesken
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, tosite())
    kohde = arkisto_polku() / tositteet.hae(yhteys, tosite_id).tiedosto
    assert kohde.is_file() and not kohde.is_symlink()
    assert kohde.read_bytes() == ulkona.read_bytes()
    assert ulkona.exists()  # linkin kohdetta ei poisteta


def test_rikkinainen_symbolinen_linkki_ohitetaan(yhteys, tmp_path):
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True)
    (kansio / "rikki.jpg").symlink_to(tmp_path / "ei-ole.jpg")
    assert saapuneet.synkronoi(yhteys).kesken == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root lukee tiedoston oikeuksista riippumatta")
def test_lukukelvoton_tiedosto_raportoidaan_eika_kaada_synkronointia(yhteys):
    ok = kuva("ok.jpg")
    huono = kuva("lukukelvoton.jpg")
    huono.chmod(0)
    try:
        tulos = saapuneet.synkronoi(yhteys)
    finally:
        huono.chmod(0o644)
    assert [s.tiedostonimi for s in tulos.kesken] == ["ok.jpg"]
    assert len(tulos.virheet) == 1 and "lukukelvoton.jpg" in tulos.virheet[0]
    assert ok.exists()


def test_tyhja_tiedosto_on_epaonnistunut_luenta(yhteys):
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True)
    (kansio / "tyhja.jpg").write_bytes(b"")
    saapuneet.synkronoi(yhteys)
    asiakas = Valekutsu()
    assert saapuneet.lue_odottavat(asiakas=asiakas) == 1
    [s] = saapuneet.synkronoi(yhteys).kesken
    assert s.tila == "epäonnistui" and "avata" in s.virhe
    assert asiakas.pyynnot == []  # tyhjää kuvaa ei lähetetä API:lle


# --- Epävarmojen kenttien yhdistäminen ------------------------------------------------------


def _saapunut(ehdotus):
    return saapuneet.Saapunut(1, "a.jpg", "luettu", ehdotus, None, "m", None, None)


def test_epavarmat_yhdistaa_saman_kentan_syyt_jarjestyksessa():
    e = EHDOTUS | {
        "epavarmat_kentat": [
            {"kentta": "pvm", "syy": "Haalistunut."},
            {"kentta": "alv", "syy": "Erittelyä ei ole."},
            {"kentta": "pvm", "syy": "Vuosi epäselvä."},
            {"kentta": "pvm", "syy": "Kolmas."},
        ]
    }
    assert _saapunut(e).epavarmat == {
        "pvm": "Haalistunut. Vuosi epäselvä. Kolmas.",
        "alv": "Erittelyä ei ole.",
    }


@pytest.mark.parametrize("ehdotus", [None, {}, EHDOTUS | {"epavarmat_kentat": []}])
def test_epavarmat_tyhja(ehdotus):
    assert _saapunut(ehdotus).epavarmat == {}


def test_epavarma_ilman_syyta_ei_jata_vaarannettua_valilyontia():
    e = EHDOTUS | {
        "epavarmat_kentat": [{"kentta": "pvm", "syy": ""}, {"kentta": "pvm", "syy": "b"}]
    }
    assert _saapunut(e).epavarmat == {"pvm": "b"}


# --- Lomakkeen esitäyttö ja kuitin omat summat -----------------------------------------------

KAKSI_KANTAA = EHDOTUS | {
    "rivit": [
        {"alv_prosentti": "25.5", "veroton": "36.57", "alv_euro": "9.33", "verollinen": "45.90"},
        {"alv_prosentti": "13.5", "veroton": "7.98", "alv_euro": "1.08", "verollinen": "9.06"},
    ],
    "loppusumma": "54.96",
}


def test_kaksi_alv_kantaa_taytyy_lomakkeelle_ja_tarkistuu(monkeypatch):
    s = _saapunut(KAKSI_KANTAA)
    arvot, rivit = saapuneet.lomakearvot(s)
    assert [r["summa"] for r in rivit] == ["45,90", "9,06"]
    assert [r["alv"] for r in rivit] == ["25.5", "13.5"]
    assert arvot["loppusumma"] == "54,96"
    assert saapuneet.kuitin_tarkistukset(s) == []


@pytest.mark.parametrize(
    ("muutos", "odotettu"),
    [
        ({"loppusumma": "54.97"}, "ei vastaa loppusummaa"),
        ({"loppusumma": "54.95"}, "ero"),
        (
            {"rivit": [KAKSI_KANTAA["rivit"][0] | {"veroton": "36.58"}, KAKSI_KANTAA["rivit"][1]]},
            "Kuitin rivi 1",
        ),
        (
            {"rivit": [KAKSI_KANTAA["rivit"][0], KAKSI_KANTAA["rivit"][1] | {"alv_euro": "1.50"}]},
            "Kuitin rivi 2",
        ),
    ],
)
def test_kuitin_omat_summat_sentin_heitto_varoittaa(muutos, odotettu):
    varoitukset = saapuneet.kuitin_tarkistukset(_saapunut(KAKSI_KANTAA | muutos))
    assert any(odotettu in v for v in varoitukset), varoitukset


@pytest.mark.parametrize(
    ("kanta", "odotettu"),
    [
        ("25,5", "25.5"),
        ("25.5 %", "25.5"),
        ("14", "14"),
        ("14,0", "14"),
        ("0", "0"),
        ("tuntematon", "tuntematon"),
    ],
)
def test_alv_kanta_normalisoidaan_lomakkeelle(kanta, odotettu):
    e = EHDOTUS | {"rivit": [EHDOTUS["rivit"][0] | {"alv_prosentti": kanta}]}
    _, rivit = saapuneet.lomakearvot(_saapunut(e))
    assert rivit[0]["alv"] == odotettu


@pytest.mark.parametrize(
    ("maksutapa", "pvm", "maksupvm"),
    [
        ("kortti", "2026-10-20", "2026-10-20"),
        ("käteinen", "2026-10-20", "2026-10-20"),
        ("mobiilimaksu", "2026-10-20", "2026-10-20"),
        ("lasku", "2026-10-20", ""),
        (None, "2026-10-20", ""),
        ("jotain-outoa", "2026-10-20", ""),
        ("kortti", None, ""),
    ],
)
def test_maksupaiva_ehdotetaan_vain_heti_maksetuille(maksutapa, pvm, maksupvm):
    arvot, _ = saapuneet.lomakearvot(_saapunut(EHDOTUS | {"maksutapa": maksutapa, "pvm": pvm}))
    assert arvot["maksupvm"] == maksupvm


def test_myyntilasku_ehdotetaan_myyntituloiksi_ja_laskunumero_sailyy():
    e = EHDOTUS | {"tyyppi": "myynti", "laskunumero": "1042", "kululaji_ehdotus": None}
    arvot, _ = saapuneet.lomakearvot(_saapunut(e))
    assert (arvot["tyyppi"], arvot["kululaji"], arvot["laskunumero"]) == (
        "myynti",
        "Myyntitulot",
        "1042",
    )


# --- Asetuksista tulevat kannat ja kululajit luennan kehotteessa -----------------------------


def _luenta_asetuksilla(yhteys, kannat_edellinen, kannat_nyt, lisaa_laji=None):
    vuosi = date.today().year
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES ('alv_kannat', ?, ?)",
        (vuosi - 1, json.dumps(kannat_edellinen)),
    )
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES ('alv_kannat', ?, ?)",
        (vuosi, json.dumps(kannat_nyt)),
    )
    if lisaa_laji:
        lajit = tietokanta.kululajit(yhteys) + [lisaa_laji]
        yhteys.execute(
            "UPDATE asetukset SET arvo = ? WHERE avain = 'kululajit' AND vuosi = 0",
            (json.dumps(lajit, ensure_ascii=False),),
        )
    kuva()
    saapuneet.synkronoi(yhteys)
    asiakas = Valekutsu(vastaus(EHDOTUS))
    saapuneet.lue_odottavat(asiakas=asiakas)
    return asiakas.pyynnot[0]


def test_luennan_alv_kannat_tulevat_asetuksista_eivat_kovakoodatuista(yhteys):
    pyynto = _luenta_asetuksilla(yhteys, ["22", "11", "0"], ["24", "12", "0"])
    ohje = pyynto["system"]
    assert "24 %" in ohje and "12 %" in ohje and "22 %" in ohje and "11 %" in ohje
    assert "25.5 %" not in ohje and "13.5 %" not in ohje


def test_luennan_kululajit_tulevat_asetuksista(yhteys):
    pyynto = _luenta_asetuksilla(
        yhteys,
        ["25.5"],
        ["25.5"],
        lisaa_laji={"nimi": "Oma testilaji", "tyyppi": "meno", "alv_vahennys": False},
    )
    assert "- Oma testilaji (ALV ei vähennettävissä)" in pyynto["system"]
    sallitut = pyynto["output_config"]["format"]["schema"]["properties"]["kululaji_ehdotus"]
    laji_enum = sallitut["anyOf"][0]["enum"]
    assert "Oma testilaji" in laji_enum
    assert "Myyntitulot" not in laji_enum  # tulolajia ei ehdoteta kululle
    assert "Oma raha yritykseen" not in laji_enum


def test_luenta_toimii_vaikka_alv_kantoja_ei_ole_asetuksissa(yhteys):
    yhteys.execute("DELETE FROM asetukset WHERE avain = 'alv_kannat'")
    kuva()
    saapuneet.synkronoi(yhteys)
    assert saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS))) == 1
    [s] = saapuneet.synkronoi(yhteys).kesken
    assert s.tila == "luettu"


# --- Ikärajahuomautus ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("paivia", "huomautus"), [(0, False), (365, False), (366, True), (800, True)]
)
def test_yli_vuoden_vanha_tosite_vaatii_vahvistuksen(paivia, huomautus):
    pvm = date.today() - timedelta(days=paivia)
    viestit = tositteet.huomautukset(osto(pvm=pvm, maksupvm=pvm))
    assert any("yli vuoden" in v for v in viestit) == huomautus
