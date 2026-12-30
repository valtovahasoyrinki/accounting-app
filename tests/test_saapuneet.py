"""Saapuneet-kansio, luenta (ilman oikeaa API-kutsua) ja hyväksyntä arkistoon."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest
from PIL import Image

from app import luenta, saapuneet, tositteet
from app.alv import laske_rivi
from app.asetukset import arkisto_polku, saapuneet_polku
from app.tositteet import TositeVirhe, UusiTosite

D = Decimal

EHDOTUS = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "vastapuoli": "Bauhaus Espoo",
    "y_tunnus": None,
    "laskunumero": None,
    "kuvaus": "Ruuvit ja tulpat",
    "kululaji_ehdotus": "Aine- ja tarvikeostot",
    "rivit": [
        {"alv_prosentti": "25.5", "veroton": "36.57", "alv_euro": "9.33", "verollinen": "45.90"}
    ],
    "loppusumma": "45.90",
    "maksutapa": "kortti",
    "epavarmat_kentat": [{"kentta": "pvm", "syy": "Päivämäärä haalistunut"}],
}


class Valekutsu:
    """Korvaa anthropic-asiakkaan: palauttaa annetut vastaukset järjestyksessä."""

    def __init__(self, *vastaukset):
        self.vastaukset = list(vastaukset)
        self.pyynnot = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **pyynto):
        self.pyynnot.append(pyynto)
        vastaus = self.vastaukset.pop(0)
        if isinstance(vastaus, Exception):
            raise vastaus
        return vastaus


def vastaus(data, stop_reason="end_turn"):
    teksti = data if isinstance(data, str) else json.dumps(data)
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=teksti)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=1500, output_tokens=300),
    )


def kuva(nimi="kuitti.jpg", vari=(255, 255, 255), koko=(400, 600)) -> Path:
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True, exist_ok=True)
    polku = kansio / nimi
    Image.new("RGB", koko, vari).save(polku)
    return polku


# --- Luenta --------------------------------------------------------------------------------


def test_luenta_palauttaa_ehdotuksen_ja_pyynto_on_oikeanmuotoinen(yhteys):
    polku = kuva(koko=(3000, 4000))
    asiakas = Valekutsu(vastaus(EHDOTUS))
    tulos = luenta.lue(
        polku,
        [{"nimi": "Muut kulut", "tyyppi": "meno", "alv_vahennys": True}],
        ["25.5", "13.5"],
        asiakas=asiakas,
        malli="claude-sonnet-5-5",
    )
    assert tulos.ehdotus["vastapuoli"] == "Bauhaus Espoo"
    assert (tulos.syote_tokenit, tulos.tuloste_tokenit) == (1500, 300)
    pyynto = asiakas.pyynnot[0]
    assert pyynto["model"] == "claude-sonnet-5-5"
    assert "temperature" not in pyynto  # ei sallittu nykyisillä malleilla
    assert pyynto["output_config"]["format"]["type"] == "json_schema"
    assert pyynto["fallbacks"] == "default"
    lohko = pyynto["messages"][0]["content"][0]
    assert lohko["type"] == "image" and lohko["source"]["media_type"] == "image/jpeg"
    # Iso kuva pienennetään: pisin sivu enintään 1600 px.
    import base64
    import io

    with Image.open(io.BytesIO(base64.b64decode(lohko["source"]["data"]))) as pienennetty:
        assert max(pienennetty.size) == luenta.PISIN_SIVU


def test_luenta_pdf_lahetetaan_dokumenttina(tmp_path):
    pdf = tmp_path / "lasku.pdf"
    pdf.write_bytes(b"%PDF-1.4 testi")
    asiakas = Valekutsu(vastaus(EHDOTUS))
    luenta.lue(pdf, [], ["25.5"], asiakas=asiakas)
    lohko = asiakas.pyynnot[0]["messages"][0]["content"][0]
    assert lohko["type"] == "document"
    assert lohko["source"]["media_type"] == "application/pdf"


def test_haikulla_ei_varamallia(tmp_path):
    asiakas = Valekutsu(vastaus(EHDOTUS))
    luenta.lue(kuva(), [], ["25.5"], asiakas=asiakas, malli="claude-haiku-5-5")
    assert "fallbacks" not in asiakas.pyynnot[0]


def test_virheellinen_json_yritetaan_kerran_uudelleen():
    asiakas = Valekutsu(vastaus("ei jsonia"), vastaus(EHDOTUS))
    tulos = luenta.lue(kuva(), [], ["25.5"], asiakas=asiakas)
    assert tulos.ehdotus["loppusumma"] == "45.90"
    assert len(asiakas.pyynnot) == 2


def test_kaksi_epaonnistumista_on_luentavirhe():
    asiakas = Valekutsu(vastaus("rikki"), vastaus({}, stop_reason="refusal"))
    with pytest.raises(luenta.LuentaVirhe, match="kieltäytyi"):
        luenta.lue(kuva(), [], ["25.5"], asiakas=asiakas)


def test_vaara_api_avain_ei_yrita_uudelleen():
    pyynto = SimpleNamespace(method="POST", url="https://api.anthropic.com")
    virhe = anthropic.AuthenticationError(
        "väärä avain",
        response=SimpleNamespace(status_code=401, headers={}, request=pyynto),
        body=None,
    )
    asiakas = Valekutsu(virhe, vastaus(EHDOTUS))
    with pytest.raises(luenta.LuentaVirhe, match="API-avain"):
        luenta.lue(kuva(), [], ["25.5"], asiakas=asiakas)
    assert len(asiakas.pyynnot) == 1


def test_saldo_loppu_kerrotaan_selvasti():
    pyynto = SimpleNamespace(method="POST", url="https://api.anthropic.com")
    virhe = anthropic.BadRequestError(
        "Your credit balance is too low to access the Anthropic API.",
        response=SimpleNamespace(status_code=400, headers={}, request=pyynto),
        body=None,
    )
    asiakas = Valekutsu(virhe)
    with pytest.raises(luenta.LuentaVirhe, match="saldo on loppu"):
        luenta.lue(kuva(), [], ["25.5"], asiakas=asiakas)
    assert len(asiakas.pyynnot) == 1


def test_tukematon_tiedostomuoto(tmp_path):
    polku = tmp_path / "kuitti.txt"
    polku.write_text("x")
    with pytest.raises(luenta.LuentaVirhe, match="ei tueta"):
        luenta.lue(polku, [], ["25.5"], asiakas=Valekutsu())


def test_rikkinainen_kuva_on_luentavirhe():
    polku = saapuneet_polku() / "rikki.jpg"
    polku.parent.mkdir(parents=True, exist_ok=True)
    polku.write_bytes(b"ei kuva")
    with pytest.raises(luenta.LuentaVirhe, match="Kuvaa ei voitu avata"):
        luenta.lue(polku, [], ["25.5"], asiakas=Valekutsu())


def test_heic_kuva_luetaan(tmp_path):
    from pillow_heif import from_pillow

    polku = saapuneet_polku() / "IMG_0001.HEIC"
    polku.parent.mkdir(parents=True, exist_ok=True)
    from_pillow(Image.new("RGB", (200, 300), (200, 200, 200))).save(polku)
    asiakas = Valekutsu(vastaus(EHDOTUS))
    luenta.lue(polku, [], ["25.5"], asiakas=asiakas)
    assert asiakas.pyynnot[0]["messages"][0]["content"][0]["type"] == "image"


def test_skeema_vaatii_kaikki_kentat():
    s = luenta.skeema(["Muut kulut"])
    assert set(s["required"]) == set(s["properties"])
    assert s["additionalProperties"] is False


# --- Kansio ja synkronointi ---------------------------------------------------------------


def test_synkronointi_tunnistaa_uudet_ja_ohittaa_muut(yhteys):
    kuva("a.jpg", (255, 255, 255))
    kuva("b.png", (0, 0, 0))
    (saapuneet_polku() / ".DS_Store").write_bytes(b"x")
    (saapuneet_polku() / "muistio.txt").write_text("x")
    tulos = saapuneet.synkronoi(yhteys)
    assert sorted(s.tiedostonimi for s in tulos.kesken) == ["a.jpg", "b.png"]
    assert all(s.tila == "odottaa" for s in tulos.kesken)
    # Toinen synkronointi ei lisää uusia rivejä.
    saapuneet.synkronoi(yhteys)
    assert yhteys.execute("SELECT COUNT(*) FROM saapuneet").fetchone()[0] == 2


def test_uudelleennimetty_tiedosto_tunnistetaan_tarkisteesta(yhteys):
    polku = kuva("a.jpg")
    saapuneet.synkronoi(yhteys)
    polku.rename(polku.with_name("uusi.jpg"))
    tulos = saapuneet.synkronoi(yhteys)
    assert [s.tiedostonimi for s in tulos.kesken] == ["uusi.jpg"]


def test_kansio_puuttuu(yhteys):
    assert saapuneet.synkronoi(yhteys).kesken == []


def test_taustaluenta_tallentaa_ehdotuksen_ja_virheen(yhteys):
    kuva("hyva.jpg", (255, 255, 255))
    kuva("huono.jpg", (0, 0, 0))
    saapuneet.synkronoi(yhteys)
    asiakas = Valekutsu(vastaus(EHDOTUS), vastaus("x"), vastaus("y"))
    assert saapuneet.lue_odottavat(asiakas=asiakas) == 2
    hyva, huono = saapuneet.synkronoi(yhteys).kesken
    assert hyva.tila == "luettu" and hyva.ehdotus["vastapuoli"] == "Bauhaus Espoo"
    assert hyva.epavarmat == {"pvm": "Päivämäärä haalistunut"}
    assert huono.tila == "epäonnistui" and "ei saatu luettua" in huono.virhe
    assert saapuneet.odottavia(yhteys) == 2
    # Luettua ei lueta uudelleen.
    assert saapuneet.lue_odottavat(asiakas=Valekutsu()) == 0


def test_lue_uudelleen(yhteys):
    kuva()
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus("x"), vastaus("y")))
    s = saapuneet.synkronoi(yhteys).kesken[0]
    saapuneet.lue_uudelleen(yhteys, s.id)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS)))
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"


# --- Ehdotus lomakkeelle -----------------------------------------------------------------


def _saapunut(ehdotus):
    return saapuneet.Saapunut(1, "a.jpg", "luettu", ehdotus, None, "m", None, None)


def test_lomakearvot_korttikuitista():
    arvot, rivit = saapuneet.lomakearvot(_saapunut(EHDOTUS))
    assert arvot["pvm"] == arvot["maksupvm"] == "2026-10-20"  # kortilla maksettu
    assert arvot["kululaji"] == "Aine- ja tarvikeostot"
    assert arvot["loppusumma"] == "45,90"
    assert rivit == [{"kuvaus": "", "summa": "45,90", "alv": "25.5", "osuus": "100"}]


def test_lomakearvot_laskulla_maksupaiva_tyhja():
    arvot, _ = saapuneet.lomakearvot(_saapunut(EHDOTUS | {"maksutapa": "lasku"}))
    assert arvot["maksupvm"] == ""


def test_lomakearvot_tyhjasta_ehdotuksesta():
    arvot, rivit = saapuneet.lomakearvot(_saapunut(None))
    assert arvot["tyyppi"] == "osto" and rivit == []


def test_kuitin_tarkistukset():
    assert saapuneet.kuitin_tarkistukset(_saapunut(EHDOTUS)) == []
    vaara = EHDOTUS | {"loppusumma": "49.90"}
    assert any("loppusummaa" in v for v in saapuneet.kuitin_tarkistukset(_saapunut(vaara)))
    tyhja = EHDOTUS | {"rivit": [], "loppusumma": None}
    assert saapuneet.kuitin_tarkistukset(_saapunut(tyhja))
    rikki = EHDOTUS | {
        "rivit": [{"alv_prosentti": "x", "veroton": "1", "alv_euro": "1", "verollinen": "2"}]
    }
    assert "numeroina" in saapuneet.kuitin_tarkistukset(_saapunut(rikki))[0]


# --- Hyväksyntä ja arkisto ----------------------------------------------------------------


def _tosite(**muut):
    tiedot = dict(
        pvm=date(2026, 10, 20),
        tyyppi="osto",
        vastapuoli="Bauhaus Espoo",
        kululaji="Aine- ja tarvikeostot",
        maksupvm=date(2026, 10, 20),
        rivit=[laske_rivi("", D("45.90"), D("25.5"))],
    )
    tiedot.update(muut)
    return UusiTosite(**tiedot)


def _luettu(yhteys, nimi="kuitti.jpg"):
    alkuperainen = kuva(nimi).read_bytes()
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS)))
    return saapuneet.synkronoi(yhteys).kesken[-1], alkuperainen


def test_hyvaksynta_tallentaa_ja_arkistoi(yhteys):
    s, alkuperainen = _luettu(yhteys)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, _tosite())
    tosite = tositteet.hae(yhteys, tosite_id)
    assert tosite.numero == "2026-001" and tosite.lahde == "ai"
    assert tosite.tiedosto == "2026/2026-10-20_001_Bauhaus-Espoo.jpg"
    arkistossa = arkisto_polku() / tosite.tiedosto
    assert arkistossa.read_bytes() == alkuperainen  # alkuperäistä ei muokattu
    assert not s.polku.exists()
    kasitelty = saapuneet.hae(yhteys, s.id)
    assert (kasitelty.tila, kasitelty.tosite_id) == ("hyväksytty", tosite_id)
    assert saapuneet.synkronoi(yhteys).kesken == []


def test_virheellinen_tosite_ei_siirra_tiedostoa(yhteys):
    s, _ = _luettu(yhteys)
    with pytest.raises(TositeVirhe):
        saapuneet.hyvaksy(yhteys, s.id, _tosite(vastapuoli=""))
    assert s.polku.exists()
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"


def test_kaatuminen_siirron_jalkeen_palauttaa_tiedoston(yhteys, monkeypatch):
    s, _ = _luettu(yhteys)
    alkuperainen_hyvaksy = tositteet._hyvaksy

    def kaatuu(*args, **kwargs):
        alkuperainen_hyvaksy(*args, **kwargs)
        raise RuntimeError("levy täynnä")

    monkeypatch.setattr(tositteet, "_hyvaksy", kaatuu)
    with pytest.raises(RuntimeError):
        saapuneet.hyvaksy(yhteys, s.id, _tosite())
    assert s.polku.exists()
    assert not list((arkisto_polku()).rglob("*.jpg"))
    assert tositteet.listaa(yhteys) == []
    assert saapuneet.hae(yhteys, s.id).tila == "luettu"


def test_samaa_kuittia_ei_hyvaksyta_kahdesti(yhteys):
    s, _ = _luettu(yhteys)
    saapuneet.hyvaksy(yhteys, s.id, _tosite())
    with pytest.raises(TositeVirhe, match="jo käsitelty"):
        saapuneet.hyvaksy(yhteys, s.id, _tosite())


def test_sama_kuitti_uudestaan_on_kaksoiskappale(yhteys):
    s, alkuperainen = _luettu(yhteys)
    saapuneet.hyvaksy(yhteys, s.id, _tosite())
    (saapuneet_polku() / "kopio.jpg").write_bytes(alkuperainen)
    tulos = saapuneet.synkronoi(yhteys)
    assert tulos.kesken == []
    [(polku, aiempi)] = tulos.kaksoiskappaleet
    assert polku.name == "kopio.jpg" and aiempi.tila == "hyväksytty"
    saapuneet.siirra_kaksoiskappale(yhteys, "kopio.jpg")
    assert (arkisto_polku() / "Kaksoiskappaleet" / "kopio.jpg").exists()


@pytest.mark.parametrize("nimi", ["../testi.db", ".DS_Store", "ei-ole.jpg", "a/b.jpg"])
def test_kaksoiskappaleen_siirto_ei_poistu_kansiosta(yhteys, nimi):
    with pytest.raises(TositeVirhe):
        saapuneet.siirra_kaksoiskappale(yhteys, nimi)


def test_hylkays_siirtaa_hylattyihin(yhteys):
    s, _ = _luettu(yhteys)
    saapuneet.hylkaa(yhteys, s.id)
    assert (arkisto_polku() / "Hylätyt" / "kuitti.jpg").exists()
    assert saapuneet.hae(yhteys, s.id).tila == "hylätty"
    assert saapuneet.odottavia(yhteys) == 0


def test_arkistonimi_ei_ylikirjoita(yhteys):
    (arkisto_polku() / "2026").mkdir(parents=True)
    (arkisto_polku() / "2026" / "2026-10-20_001_Bauhaus-Espoo.jpg").write_bytes(b"vanha")
    s, _ = _luettu(yhteys)
    tosite_id = saapuneet.hyvaksy(yhteys, s.id, _tosite())
    assert tositteet.hae(yhteys, tosite_id).tiedosto.endswith("_Bauhaus-Espoo-2.jpg")


@pytest.mark.parametrize(
    ("nimi", "odotettu"),
    [
        ("Bauhaus Espoo", "Bauhaus-Espoo"),
        ("K-Rauta / Äänekoski", "K-Rauta-Äänekoski"),
        ("...", "tosite"),
        ("a" * 60, "a" * 40),
    ],
)
def test_nimeksi(nimi, odotettu):
    assert saapuneet._nimeksi(nimi) == odotettu


def test_seuraava_ja_edellinen(yhteys):
    kuva("a.jpg", (1, 1, 1))
    kuva("b.jpg", (2, 2, 2))
    a, b = (s.id for s in saapuneet.synkronoi(yhteys).kesken)
    assert saapuneet.seuraava(yhteys, a) == b
    assert saapuneet.seuraava(yhteys, b) is None
    assert saapuneet.seuraava(yhteys, b, -1) == a
    assert saapuneet.seuraava(yhteys, None) == a
