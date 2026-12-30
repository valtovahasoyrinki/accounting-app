"""Saapuneet-reitit: kilpatilanteet, polkujen karkaaminen, PDF/HEIC, vahvistusportit ja
epätavalliset pyynnöt. Claude API korvataan Valekutsulla, taustaluenta on kytketty pois."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import saapuneet, tietokanta, tositteet
from app.asetukset import arkisto_polku, saapuneet_polku
from app.main import app
from tests.apu_saapuneet import EHDOTUS, LOMAKE, Valekutsu, kuva, luettu, pdf, vastaus


@pytest.fixture
def asiakas(testitietokanta, monkeypatch):
    monkeypatch.setattr(saapuneet, "kaynnista_taustaluenta", lambda: None)
    # Palvelinvirhe näkyy tilakoodina 500, jotta virhetapaukset eivät kaada koko testiä.
    return TestClient(app, raise_server_exceptions=False)


def _luettu_id(nimi="kuitti.jpg", ehdotus=None) -> int:
    y = tietokanta.yhdista()
    try:
        s, _ = luettu(y, nimi, ehdotus)
        return s.id
    finally:
        y.close()


def _tila(saapunut_id: int):
    y = tietokanta.yhdista()
    try:
        return saapuneet.hae(y, saapunut_id)
    finally:
        y.close()


def _tositteita() -> int:
    y = tietokanta.yhdista()
    try:
        return len(tositteet.listaa(y))
    finally:
        y.close()


def _lomake(**muut):
    return dict(LOMAKE) | muut


# --- Tuplalähetys ja kilpatilanteet ---------------------------------------------------------


def test_tuplalahetys_tekee_yhden_tositteen(asiakas):
    s = _luettu_id()
    eka = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake(), follow_redirects=False)
    assert eka.status_code == 303
    # Selaimen toinen lähetys: ilman ja kanssa vahvistuksen. Kumpikaan ei saa tallentaa uutta.
    for data in (_lomake(), _lomake() | {"tallenna_silti": ""}):
        toka = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=data, follow_redirects=False)
        assert toka.status_code == 422, toka.text[:300]
    assert _tositteita() == 1
    assert _tila(s).tila == "hyväksytty"


def test_hyvaksynta_kun_tiedosto_poistettu_nayttaa_virheen(asiakas):
    s = _luettu_id()
    (saapuneet_polku() / "kuitti.jpg").unlink()
    vastaus_ = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake())
    assert vastaus_.status_code == 422
    assert _tositteita() == 0 and _tila(s).tila == "luettu"


@pytest.mark.parametrize("tilanne", ["tiedosto_poissa", "tiedosto_muuttui", "jo_kasitelty"])
def test_hyvaksynnan_estanyt_syy_nakyy_kayttajalle(asiakas, tilanne):
    s = _luettu_id()
    polku = saapuneet_polku() / "kuitti.jpg"
    if tilanne == "tiedosto_poissa":
        polku.unlink()
        odotettu = "ei enää löydy"
    elif tilanne == "tiedosto_muuttui":
        polku.write_bytes(b"eri sisalto")
        odotettu = "muuttui"
    else:
        asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake())
        odotettu = "jo käsitelty"
    vastaus_ = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake())
    assert vastaus_.status_code == 422
    assert odotettu in vastaus_.text


def test_hyvaksyntasivu_aukeaa_vaikka_tiedosto_puuttuu(asiakas):
    s = _luettu_id()
    (saapuneet_polku() / "kuitti.jpg").unlink()
    assert asiakas.get(f"/saapuneet/{s}").status_code == 200
    assert asiakas.get(f"/saapuneet/{s}/kuva").status_code == 404


def test_hylkaa_kahdesti_ja_hyvaksytylle_on_409_eika_muuta_mitaan(asiakas):
    a, b = _luettu_id("a.jpg"), _luettu_id("b.jpg")
    assert asiakas.post(f"/saapuneet/{a}/hylkaa", follow_redirects=False).status_code == 303
    assert asiakas.post(f"/saapuneet/{a}/hylkaa", follow_redirects=False).status_code == 409
    asiakas.post(f"/saapuneet/{b}/hyvaksy", data=_lomake())
    assert asiakas.post(f"/saapuneet/{b}/hylkaa", follow_redirects=False).status_code == 409
    assert (_tila(a).tila, _tila(b).tila) == ("hylätty", "hyväksytty")
    assert _tositteita() == 1


def test_lue_uudelleen_ei_muuta_kasiteltya(asiakas):
    s = _luettu_id()
    asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake())
    vastaus_ = asiakas.post(f"/saapuneet/{s}/lue-uudelleen", follow_redirects=False)
    assert vastaus_.status_code == 303
    assert _tila(s).tila == "hyväksytty"


def test_kasitellyn_sivu_ohjaa_eika_nayta_lomaketta(asiakas):
    a, b = _luettu_id("a.jpg"), _luettu_id("b.jpg")
    asiakas.post(f"/saapuneet/{a}/hyvaksy", data=_lomake())
    asiakas.post(f"/saapuneet/{b}/hylkaa")
    hyvaksytty = asiakas.get(f"/saapuneet/{a}", follow_redirects=False)
    assert hyvaksytty.status_code == 303 and hyvaksytty.headers["location"] == "/tositteet/1"
    hylatty = asiakas.get(f"/saapuneet/{b}", follow_redirects=False)
    assert hylatty.status_code == 303 and hylatty.headers["location"] == "/saapuneet"


def test_kasitellyn_kuva_nakyy_arkistosta_ja_hylatyn_hylatyista(asiakas):
    a, b = _luettu_id("a.jpg"), _luettu_id("b.jpg")
    asiakas.post(f"/saapuneet/{a}/hyvaksy", data=_lomake())
    asiakas.post(f"/saapuneet/{b}/hylkaa")
    for i in (a, b):
        vastaus_ = asiakas.get(f"/saapuneet/{i}/kuva")
        assert vastaus_.status_code == 200 and vastaus_.content[:2] == b"\xff\xd8"


def test_hylatty_ilman_tiedostoa_kuva_on_404(asiakas):
    s = _luettu_id()
    (saapuneet_polku() / "kuitti.jpg").unlink()
    assert asiakas.post(f"/saapuneet/{s}/hylkaa", follow_redirects=False).status_code == 303
    assert asiakas.get(f"/saapuneet/{s}/kuva").status_code == 404


# --- Epätavalliset pyynnöt ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("osoite", "sallitut"),
    [
        ("/saapuneet/abc", {422}),
        ("/saapuneet/1.5", {422}),
        ("/saapuneet/-1", {404}),
        ("/saapuneet/0", {404}),
        ("/saapuneet/9223372036854775807", {404}),
        ("/saapuneet/9223372036854775808", {404}),
        ("/saapuneet/" + "9" * 40, {404}),
        ("/saapuneet/abc/kuva", {422}),
        ("/saapuneet/-5/kuva", {404}),
        ("/saapuneet/" + "9" * 40 + "/kuva", {404}),
    ],
)
def test_virheelliset_tunnisteet_get(asiakas, osoite, sallitut):
    assert asiakas.get(osoite).status_code in sallitut


@pytest.mark.parametrize("polku", ["hyvaksy", "hylkaa", "lue-uudelleen"])
@pytest.mark.parametrize("tunniste", ["abc", "-1", "0", "9" * 40, "9223372036854775808"])
def test_virheelliset_tunnisteet_post(asiakas, polku, tunniste):
    vastaus_ = asiakas.post(f"/saapuneet/{tunniste}/{polku}", data=_lomake())
    assert vastaus_.status_code in (404, 422)


def test_vaara_metodi(asiakas):
    s = _luettu_id()
    assert asiakas.get(f"/saapuneet/{s}/hyvaksy").status_code == 405
    assert asiakas.get(f"/saapuneet/{s}/hylkaa").status_code == 405
    assert asiakas.post(f"/saapuneet/{s}/kuva").status_code == 405
    assert _tila(s).tila == "luettu"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"pvm": ""},
        {"pvm": "2026-02-30"},
        {"pvm": "2026-10-20", "rivi_summa": [], "rivi_alv": [], "rivi_osuus": []},
        {"rivi_summa": ["1", "2", "3"], "rivi_alv": ["25.5"], "rivi_osuus": ["100"]},
        {"rivi_summa": ["abc"]},
        {"rivi_summa": ["NaN"]},
        {"rivi_summa": ["1e999"]},
        {"rivi_alv": ["NaN"]},
        {"rivi_alv": ["Infinity"]},
        {"rivi_osuus": ["NaN"]},
        {"rivi_osuus": ["150"]},
        {"loppusumma": "NaN"},
        {"loppusumma": "-Infinity"},
        {"vastapuoli": "x" * 100_000},
        {"vastapuoli": "a\x00b"},
        {"kuvaus": "\x00" * 10},
        {"korvaa": "abc"},
        {"korvaa": "9" * 40},
        {"tyyppi": "lahjoitus"},
        {"tyyppi": "muu", "kululaji": "Omaa rahaa"},
        {"kululaji": "Keksitty laji"},
        {"kululaji": "Myyntitulot"},
    ],
)
def test_rikkinainen_lomake_ei_kaada_hyvaksyntaa(asiakas, data):
    s = _luettu_id()
    vastaus_ = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake(**data), follow_redirects=False)
    assert vastaus_.status_code in (303, 422), vastaus_.status_code
    if vastaus_.status_code == 422:
        assert _tositteita() == 0 and _tila(s).tila == "luettu"
        assert (saapuneet_polku() / "kuitti.jpg").exists()


def test_tyhja_lomake_ei_tallenna(asiakas):
    s = _luettu_id()
    assert asiakas.post(f"/saapuneet/{s}/hyvaksy", data={}).status_code == 422
    assert _tositteita() == 0


@pytest.mark.parametrize("arvo", ["abc", "-1", "9" * 30, "1e3", "٣", "²", " ", "../x"])
def test_hyvaksytty_parametri_ei_kaada_listaa(asiakas, arvo):
    _luettu_id()
    assert asiakas.get("/saapuneet", params={"hyvaksytty": arvo}).status_code == 200
    s = _luettu_id("b.jpg")
    assert asiakas.get(f"/saapuneet/{s}", params={"hyvaksytty": arvo}).status_code == 200


def test_htmx_paivitys_palauttaa_osan_ja_pollaa_vain_kun_luetaan(asiakas):
    kuva()
    osa = asiakas.get("/saapuneet", headers={"HX-Request": "true"})
    assert osa.status_code == 200 and "<html" not in osa.text
    assert 'hx-trigger="every 2s"' in osa.text  # odottaa vielä luentaa
    _luettu_id("b.jpg")
    y = tietokanta.yhdista()
    y.execute("UPDATE saapuneet SET tila = 'luettu'")
    y.close()
    osa = asiakas.get("/saapuneet", headers={"HX-Request": "true"})
    assert 'hx-trigger="every 2s"' not in osa.text


# --- Pyyntö toiselta sivustolta (CSRF) ------------------------------------------------------


@pytest.mark.parametrize("polku", ["hyvaksy", "hylkaa", "lue-uudelleen"])
def test_toisen_sivuston_lahetys_estetaan(asiakas, polku):
    s = _luettu_id()
    vastaus_ = asiakas.post(
        f"/saapuneet/{s}/{polku}", data=_lomake(), headers={"Origin": "https://paha.example"}
    )
    assert vastaus_.status_code == 403
    assert _tila(s).tila == "luettu" and _tositteita() == 0
    assert (saapuneet_polku() / "kuitti.jpg").exists()


def test_toisen_sivuston_kaksoiskappaleen_siirto_estetaan(asiakas):
    s = _luettu_id()
    asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake())
    (saapuneet_polku() / "kopio.jpg").write_bytes(
        next((arkisto_polku() / "2026").iterdir()).read_bytes()
    )
    vastaus_ = asiakas.post(
        "/saapuneet/kaksoiskappale",
        data={"tiedostonimi": "kopio.jpg"},
        headers={"Origin": "https://paha.example"},
    )
    assert vastaus_.status_code == 403
    assert (saapuneet_polku() / "kopio.jpg").exists()


# --- Polkujen karkaaminen -------------------------------------------------------------------


def _muuta_riviä(saapunut_id, **kentat):
    y = tietokanta.yhdista()
    for sarake, arvo in kentat.items():
        y.execute(f"UPDATE saapuneet SET {sarake} = ? WHERE id = ?", (arvo, saapunut_id))
    y.close()


@pytest.mark.parametrize("nimi", ["../ulkopuolinen.jpg", "ULKOPUOLINEN_ABS"])
def test_kuva_ei_palvele_saapuneet_kansion_ulkopuolista_tiedostoa(asiakas, tmp_path, nimi):
    s = _luettu_id()
    salainen = tmp_path / "ulkopuolinen.jpg"
    salainen.write_bytes(b"\xff\xd8salainen")
    if nimi == "ULKOPUOLINEN_ABS":
        nimi = str(salainen)
    _muuta_riviä(s, tiedostonimi=nimi)
    vastaus_ = asiakas.get(f"/saapuneet/{s}/kuva")
    assert b"salainen" not in vastaus_.content


@pytest.mark.parametrize("arkistopolku", ["../ulkopuolinen.jpg", "ULKOPUOLINEN_ABS"])
def test_kasitellyn_kuva_ei_palvele_arkiston_ulkopuolista_tiedostoa(
    asiakas, tmp_path, arkistopolku
):
    s = _luettu_id()
    asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake())
    salainen = tmp_path / "ulkopuolinen.jpg"
    salainen.write_bytes(b"\xff\xd8salainen")
    if arkistopolku == "ULKOPUOLINEN_ABS":
        arkistopolku = str(salainen)
    _muuta_riviä(s, arkistopolku=arkistopolku)
    assert b"salainen" not in asiakas.get(f"/saapuneet/{s}/kuva").content


@pytest.mark.parametrize(
    "tiedosto",
    [
        "../ulkopuolinen.jpg",
        "../../ulkopuolinen.jpg",
        "2026/../../ulkopuolinen.jpg",
        "ABS",
        ".",
        "..",
        "2026",
        "2026/",
        "Arkisto-vanha/x.jpg",
        "LINKKI",
    ],
)
def test_tositteen_liite_ei_karkaa_arkistosta(asiakas, tmp_path, tiedosto):
    salainen = tmp_path / "ulkopuolinen.jpg"
    salainen.write_bytes(b"salainen")
    (arkisto_polku() / "2026").mkdir(parents=True)
    (arkisto_polku().parent / "Arkisto-vanha").mkdir(exist_ok=True)
    (arkisto_polku().parent / "Arkisto-vanha" / "x.jpg").write_bytes(b"salainen")
    (arkisto_polku() / "2026" / "linkki.jpg").symlink_to(salainen)
    if tiedosto == "ABS":
        tiedosto = str(salainen)
    if tiedosto == "LINKKI":
        tiedosto = "2026/linkki.jpg"
    y = tietokanta.yhdista()
    from tests.apu import osto

    tosite_id = tositteet.tallenna_hyvaksyttyna(y, osto(), arkistoi=lambda v, n: tiedosto)
    y.close()
    vastaus_ = asiakas.get(f"/tositteet/{tosite_id}/tiedosto")
    assert vastaus_.status_code == 404
    assert b"salainen" not in vastaus_.content


def test_tositteen_liite_palvelee_normaalin_polun(asiakas):
    s = _luettu_id()
    asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake())
    vastaus_ = asiakas.get("/tositteet/1/tiedosto")
    assert vastaus_.status_code == 200 and vastaus_.content[:2] == b"\xff\xd8"


@pytest.mark.parametrize(
    "nimi",
    ["../x.jpg", "..", ".", "", "a/b.jpg", "/etc/passwd", ".piilo.jpg", "ei-ole.jpg", "a\x00.jpg",
     "%2e%2e%2fx.jpg", "..%2fx.jpg"],
)  # fmt: skip
def test_kaksoiskappaleen_siirto_reitti_hylkaa_vaaran_nimen(asiakas, nimi):
    kuva("oikea.jpg")
    ulkopuolinen = saapuneet_polku().parent / "x.jpg"
    ulkopuolinen.write_bytes(b"ulkopuolinen")
    vastaus_ = asiakas.post("/saapuneet/kaksoiskappale", data={"tiedostonimi": nimi})
    assert vastaus_.status_code == 400
    assert ulkopuolinen.read_bytes() == b"ulkopuolinen"
    assert (saapuneet_polku() / "oikea.jpg").exists()


def test_kaksoiskappaleen_siirto_reitti_ei_siirra_kasittelematonta(asiakas):
    s = _luettu_id()
    vastaus_ = asiakas.post("/saapuneet/kaksoiskappale", data={"tiedostonimi": "kuitti.jpg"})
    assert vastaus_.status_code == 400
    assert (saapuneet_polku() / "kuitti.jpg").exists()
    assert _tila(s).tila == "luettu"


def test_kaksoiskappaleen_siirto_ilman_kenttaa(asiakas):
    assert asiakas.post("/saapuneet/kaksoiskappale", data={}).status_code == 400


@pytest.mark.parametrize(
    "osoite",
    [
        "/static/../app/main.py",
        "/static/%2e%2e/main.py",
        "/static/..%2fmain.py",
        "/static/%2e%2e%2f%2e%2e%2fdata%2ftesti.db",
        "/static//etc/passwd",
        "/saapuneet/%2e%2e/%2e%2e/etc/passwd",
        "/saapuneet/1/../../../etc/passwd",
        "/tositteet/1/tiedosto/../../../../etc/passwd",
    ],
)
def test_url_polku_ei_paase_projektin_tiedostoihin(asiakas, osoite):
    vastaus_ = asiakas.get(osoite)
    assert vastaus_.status_code in (404, 422, 400, 405)
    assert b"FastAPI" not in vastaus_.content and b"root:" not in vastaus_.content


def test_lomakkeen_ylimaaraiset_kentat_eivat_vaikuta_liitteeseen(asiakas, tmp_path):
    """Liitepolku tulee vain arkistoinnista, ei lomakkeelta."""
    s = _luettu_id()
    data = _lomake() | {
        "tiedosto": "../../etc/passwd",
        "tiedostonimi": "../x.jpg",
        "arkistopolku": "/etc/passwd",
        "lahde": "tuonti",
        "tila": "luonnos",
        "tosite_id": "99",
        "id": "99",
    }
    assert asiakas.post(f"/saapuneet/{s}/hyvaksy", data=data).status_code == 200
    y = tietokanta.yhdista()
    [t] = tositteet.listaa(y)
    t = tositteet.hae(y, t.id)
    y.close()
    assert t.tiedosto == "2026/2026-10-20_001_Bauhaus-Espoo.jpg"
    assert t.tila == "hyväksytty" and t.lahde == "ai" and t.id == 1


def test_vastapuoli_polkuna_pysyy_arkistovuodessa(asiakas):
    s = _luettu_id()
    asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake(vastapuoli="../../../evil/../x"))
    tiedostot = [p for p in arkisto_polku().parent.rglob("*.jpg") if "Arkisto" in p.parts[-3:]]
    assert [p.parent for p in tiedostot] == [arkisto_polku() / "2026"]
    assert not (arkisto_polku().parent.parent / "evil").exists()


# --- HTML-ulostulo --------------------------------------------------------------------------


def test_html_ei_paase_lapi_hyvaksyntasivulla_eika_listassa(asiakas):
    nimi = "a&b'c.jpg"
    ehdotus = EHDOTUS | {
        "vastapuoli": '"><script>alert(1)</script>',
        "kuvaus": "<img src=x onerror=alert(2)>",
        "epavarmat_kentat": [{"kentta": "pvm", "syy": "<b>lihavoitu</b>"}],
    }
    s = _luettu_id(nimi, ehdotus)
    for osoite in (f"/saapuneet/{s}", "/saapuneet"):
        sivu = asiakas.get(osoite).text
        assert "<script>alert(1)" not in sivu
        assert "<img src=x" not in sivu
        assert "<b>lihavoitu</b>" not in sivu


# --- PDF ja HEIC ----------------------------------------------------------------------------


@pytest.mark.parametrize("nimi", ["lasku.pdf", "LASKU.PDF", "Ostolasku äö (1).Pdf"])
def test_pdf_kulkee_luennasta_arkistoon_ja_liitteeksi(asiakas, nimi):
    polku = pdf(nimi)
    tavut = polku.read_bytes()
    y = tietokanta.yhdista()
    saapuneet.synkronoi(y)
    api = Valekutsu(vastaus(EHDOTUS))
    saapuneet.lue_odottavat(asiakas=api)
    [s] = saapuneet.synkronoi(y).kesken
    y.close()
    lohko = api.pyynnot[0]["messages"][0]["content"][0]
    assert lohko["type"] == "document" and lohko["source"]["media_type"] == "application/pdf"
    sivu = asiakas.get(f"/saapuneet/{s.id}")
    assert "<iframe" in sivu.text and f"/saapuneet/{s.id}/kuva" in sivu.text
    kuva_ = asiakas.get(f"/saapuneet/{s.id}/kuva")
    assert kuva_.headers["content-type"].startswith("application/pdf") and kuva_.content == tavut
    assert asiakas.post(f"/saapuneet/{s.id}/hyvaksy", data=_lomake()).status_code == 200
    liite = asiakas.get("/tositteet/1/tiedosto")
    assert liite.headers["content-type"].startswith("application/pdf") and liite.content == tavut
    assert asiakas.get(f"/saapuneet/{s.id}/kuva").content == tavut  # arkistosta
    t = tositteet.hae(tietokanta.yhdista(), 1)
    assert t.tiedosto == "2026/2026-10-20_001_Bauhaus-Espoo.pdf"
    assert list(saapuneet_polku().iterdir()) == []


def test_pdf_ei_nayta_kuvaa_img_elementissa(asiakas):
    pdf()
    y = tietokanta.yhdista()
    [s] = saapuneet.synkronoi(y).kesken
    y.close()
    assert '<img src="/saapuneet/' not in asiakas.get(f"/saapuneet/{s.id}").text


def test_heic_arkistoidaan_alkuperaisena_ja_naytetaan_jpegina(asiakas):
    from pillow_heif import from_pillow

    kansio = saapuneet_polku()
    kansio.mkdir(parents=True)
    from_pillow(Image.new("RGB", (60, 90), (12, 34, 56))).save(kansio / "IMG_0042.HEIC")
    alkuperainen = (kansio / "IMG_0042.HEIC").read_bytes()
    y = tietokanta.yhdista()
    saapuneet.synkronoi(y)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus(EHDOTUS)))
    [s] = saapuneet.synkronoi(y).kesken
    y.close()
    ennen = asiakas.get(f"/saapuneet/{s.id}/kuva")
    assert ennen.headers["content-type"] == "image/jpeg" and ennen.content[:2] == b"\xff\xd8"
    asiakas.post(f"/saapuneet/{s.id}/hyvaksy", data=_lomake())
    t = tositteet.hae(tietokanta.yhdista(), 1)
    assert t.tiedosto == "2026/2026-10-20_001_Bauhaus-Espoo.heic"
    assert (arkisto_polku() / t.tiedosto).read_bytes() == alkuperainen  # ei muunnettu
    liite = asiakas.get("/tositteet/1/tiedosto")
    assert liite.headers["content-type"] == "image/jpeg" and liite.content[:2] == b"\xff\xd8"


def test_rikkinainen_heic_ei_anna_500(asiakas):
    kansio = saapuneet_polku()
    kansio.mkdir(parents=True)
    (kansio / "IMG_0001.HEIC").write_bytes(b"ei ole heic")
    y = tietokanta.yhdista()
    [s] = saapuneet.synkronoi(y).kesken
    y.close()
    assert asiakas.get(f"/saapuneet/{s.id}/kuva").status_code < 500


# --- Epävarmat kentät ja vahvistusportit ------------------------------------------------------


def test_lista_laskee_epavarmat_kentat_ja_sivu_nayttaa_yhdistetyt_syyt(asiakas):
    ehdotus = EHDOTUS | {
        "epavarmat_kentat": [
            {"kentta": "pvm", "syy": "Haalistunut."},
            {"kentta": "pvm", "syy": "Vuosi epäselvä."},
            {"kentta": "vastapuoli", "syy": "Nimi katkennut."},
        ]
    }
    s = _luettu_id(ehdotus=ehdotus)
    import re

    merkki = re.search(r'merkki--varoitus"[^>]*>(.*?)</span>', asiakas.get("/saapuneet").text)
    # Kaksi kenttää, ei kolmea syytä: pvm mainitaan kerran.
    assert merkki and merkki.group(1) == "Tarkista: päivämäärä, vastapuoli"
    sivu = asiakas.get(f"/saapuneet/{s}").text
    assert "Haalistunut. Vuosi epäselvä." in sivu and "Nimi katkennut." in sivu
    assert sivu.count("kentta--epavarma") >= 2


def test_epavarma_ehdotus_vaatii_vahvistuksen(asiakas):
    s = _luettu_id()
    data = _lomake()
    del data["tallenna_silti"]
    eka = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=data)
    assert eka.status_code == 422 and "ei ollut varma" in eka.text
    assert _tositteita() == 0 and (saapuneet_polku() / "kuitti.jpg").exists()
    toka = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=_lomake(), follow_redirects=False)
    assert toka.status_code == 303 and _tositteita() == 1


def test_varma_ehdotus_ei_vaadi_vahvistusta(asiakas):
    ehdotus = EHDOTUS | {"epavarmat_kentat": []}
    s = _luettu_id(ehdotus=ehdotus)
    data = _lomake()
    del data["tallenna_silti"]
    assert (
        asiakas.post(f"/saapuneet/{s}/hyvaksy", data=data, follow_redirects=False).status_code
        == 303
    )


def test_epaonnistunut_luenta_vaatii_vahvistuksen_ja_kirjautuu_kasin(asiakas):
    kuva()
    y = tietokanta.yhdista()
    saapuneet.synkronoi(y)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus("x"), vastaus("y")))
    [s] = saapuneet.synkronoi(y).kesken
    y.close()
    assert s.tila == "epäonnistui"
    data = _lomake()
    del data["tallenna_silti"]
    eka = asiakas.post(f"/saapuneet/{s.id}/hyvaksy", data=data)
    assert eka.status_code == 422 and "kirjattu käsin" in eka.text
    toka = asiakas.post(f"/saapuneet/{s.id}/hyvaksy", data=_lomake(), follow_redirects=False)
    assert toka.status_code == 303
    t = tositteet.hae(tietokanta.yhdista(), 1)
    assert t.lahde == "käsin"


@pytest.mark.parametrize(
    ("paivia", "portti"), [(30, False), (365, False), (366, True), (500, True)]
)
def test_yli_vuoden_vanha_kuitti_vaatii_vahvistuksen(asiakas, paivia, portti):
    ehdotus = EHDOTUS | {"epavarmat_kentat": []}
    s = _luettu_id(ehdotus=ehdotus)
    pvm = (date.today() - timedelta(days=paivia)).isoformat()
    data = _lomake(pvm=pvm, maksupvm=pvm)
    del data["tallenna_silti"]
    vastaus_ = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=data, follow_redirects=False)
    if portti:
        assert vastaus_.status_code == 422 and "yli vuoden" in vastaus_.text
        silti = asiakas.post(
            f"/saapuneet/{s}/hyvaksy", data=_lomake(pvm=pvm, maksupvm=pvm), follow_redirects=False
        )
        assert silti.status_code == 303
    else:
        assert vastaus_.status_code == 303


def test_kaksi_alv_kantaa_hyvaksytaan_ja_summat_tasmaavat(asiakas):
    ehdotus = EHDOTUS | {
        "rivit": [
            {
                "alv_prosentti": "25.5",
                "veroton": "36.57",
                "alv_euro": "9.33",
                "verollinen": "45.90",
            },
            {"alv_prosentti": "13.5", "veroton": "7.98", "alv_euro": "1.08", "verollinen": "9.06"},
        ],
        "loppusumma": "54.96",
        "epavarmat_kentat": [],
    }
    s = _luettu_id(ehdotus=ehdotus)
    sivu = asiakas.get(f"/saapuneet/{s}").text
    assert "45,90" in sivu and "9,06" in sivu
    data = _lomake(loppusumma="54,96") | {
        "rivi_kuvaus": ["", ""],
        "rivi_summa": ["45,90", "9,06"],
        "rivi_alv": ["25.5", "13.5"],
        "rivi_osuus": ["100", "100"],
    }
    del data["tallenna_silti"]
    assert (
        asiakas.post(f"/saapuneet/{s}/hyvaksy", data=data, follow_redirects=False).status_code
        == 303
    )
    y = tietokanta.yhdista()
    t = tositteet.hae(y, 1)
    y.close()
    assert str(t.summat.verollinen) == "54.96" and str(t.summat.alv) == "10.41"
    assert sorted(str(r.alv_prosentti) for r in t.rivit) == ["13.5", "25.5"]
