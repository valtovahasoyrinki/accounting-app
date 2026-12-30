"""Saapuneet- ja hyväksyntäsivut testiasiakkaalla. Claude API korvataan valekutsulla."""

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import saapuneet, tietokanta, tositteet
from app.asetukset import arkisto_polku, saapuneet_polku
from app.main import app
from tests.test_saapuneet import EHDOTUS, Valekutsu, kuva, vastaus

LOMAKE = {
    "tyyppi": "osto",
    "pvm": "2026-10-20",
    "maksupvm": "2026-10-20",
    "vastapuoli": "Bauhaus Espoo",
    "kululaji": "Aine- ja tarvikeostot",
    "kuvaus": "Ruuvit",
    "laskunumero": "",
    "loppusumma": "45,90",
    "korvaa": "",
    "tallenna_silti": "1",  # EHDOTUS sisältää epävarman kentän, joten hyväksyntä vaatii vahvistuksen
    "rivi_kuvaus": [""],
    "rivi_summa": ["45,90"],
    "rivi_alv": ["25.5"],
    "rivi_osuus": ["100"],
}


@pytest.fixture
def asiakas(testitietokanta, monkeypatch):
    # Ei oikeaa taustaluentaa: testit lukevat kuitit itse valekutsulla.
    monkeypatch.setattr(saapuneet, "kaynnista_taustaluenta", lambda: None)
    return TestClient(app)


def _luetut(*ehdotukset):
    for i, _ in enumerate(ehdotukset):
        kuva(f"kuitti{i}.jpg", (i, i, i))
    yhteys = tietokanta.yhdista()
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(*(vastaus(e) for e in ehdotukset)))
    idt = [s.id for s in saapuneet.synkronoi(yhteys).kesken]
    yhteys.close()
    return idt


def test_tyhja_saapuneet(asiakas):
    sivu = asiakas.get("/saapuneet").text
    assert "Ei uusia kuitteja" in sivu
    assert "Saapuneet" in asiakas.get("/").text


def test_lista_ja_maaramerkki(asiakas):
    _luetut(EHDOTUS, EHDOTUS | {"vastapuoli": "K-Rauta"})
    sivu = asiakas.get("/saapuneet").text
    assert "Bauhaus Espoo" in sivu and "K-Rauta" in sivu
    assert "Aloita hyväksyntä" in sivu
    assert 'class="maaramerkki"' in sivu
    assert "Odottaa hyväksyntää" in asiakas.get("/").text


def test_hyvaksyntanakyma_esitaytetty(asiakas):
    [s] = _luetut(EHDOTUS)
    sivu = asiakas.get(f"/saapuneet/{s}").text
    assert 'value="Bauhaus Espoo"' in sivu
    assert 'value="2026-10-20"' in sivu
    assert "45,90" in sivu and "9,33" in sivu
    assert "Tarkista kuvasta: Päivämäärä haalistunut" in sivu
    assert "kentta--epavarma" in sivu
    assert f"/saapuneet/{s}/kuva" in sivu


def test_hyvaksy_tallentaa_arkistoi_ja_siirtyy_seuraavaan(asiakas):
    a, b = _luetut(EHDOTUS, EHDOTUS | {"vastapuoli": "K-Rauta"})
    vastaus_ = asiakas.post(f"/saapuneet/{a}/hyvaksy", data=LOMAKE, follow_redirects=False)
    assert vastaus_.status_code == 303
    assert vastaus_.headers["location"].startswith(f"/saapuneet/{b}?hyvaksytty=")
    seuraava = asiakas.get(vastaus_.headers["location"]).text
    assert "Hyväksytty tositteeksi 2026-001." in seuraava
    [tosite] = tositteet.listaa(tietokanta.yhdista())
    assert tosite.lahde == "ai" and tosite.vastapuoli == "Bauhaus Espoo"
    assert (arkisto_polku() / tosite.tiedosto).exists()
    # Viimeisen jälkeen palataan listaan.
    data = LOMAKE | {"vastapuoli": "K-Rauta"}
    loppu = asiakas.post(f"/saapuneet/{b}/hyvaksy", data=data, follow_redirects=False)
    assert loppu.headers["location"].startswith("/saapuneet?hyvaksytty=")


def test_virheellinen_hyvaksynta_ei_tallennu(asiakas):
    [s] = _luetut(EHDOTUS)
    vastaus_ = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=LOMAKE | {"kululaji": ""})
    assert vastaus_.status_code == 422
    assert "Tositetta ei tallennettu" in vastaus_.text
    assert tositteet.listaa(tietokanta.yhdista()) == []
    assert (saapuneet_polku() / "kuitti0.jpg").exists()


def test_loppusumma_ristiriita_estaa(asiakas):
    [s] = _luetut(EHDOTUS)
    vastaus_ = asiakas.post(f"/saapuneet/{s}/hyvaksy", data=LOMAKE | {"loppusumma": "49,90"})
    assert vastaus_.status_code == 422
    assert "ei vastaa kuitin loppusummaa" in vastaus_.text


def test_kaksoiskappale_vaatii_vahvistuksen(asiakas):
    varma = EHDOTUS | {"epavarmat_kentat": []}  # ainoa vahvistusperuste on kaksoiskappale
    a, b = _luetut(varma, varma)
    ilman_vahvistusta = {k: v for k, v in LOMAKE.items() if k != "tallenna_silti"}
    assert asiakas.post(f"/saapuneet/{a}/hyvaksy", data=ilman_vahvistusta).status_code == 200
    toinen = asiakas.post(f"/saapuneet/{b}/hyvaksy", data=ilman_vahvistusta)
    assert toinen.status_code == 422 and "Hyväksy silti" in toinen.text
    silti = asiakas.post(f"/saapuneet/{b}/hyvaksy", data=LOMAKE, follow_redirects=False)
    assert silti.status_code == 303


def test_hylkays(asiakas):
    [s] = _luetut(EHDOTUS)
    vastaus_ = asiakas.post(f"/saapuneet/{s}/hylkaa", follow_redirects=False)
    assert vastaus_.headers["location"] == "/saapuneet"
    assert (arkisto_polku() / "Hylätyt" / "kuitti0.jpg").exists()
    assert asiakas.get(f"/saapuneet/{s}", follow_redirects=False).status_code == 303


def test_epaonnistunut_luenta_nayttaa_virheen_ja_tyhjan_lomakkeen(asiakas):
    kuva()
    yhteys = tietokanta.yhdista()
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus("x"), vastaus("y")))
    [s] = saapuneet.synkronoi(yhteys).kesken
    sivu = asiakas.get(f"/saapuneet/{s.id}").text
    assert "Luenta epäonnistui" in sivu and "Lue uudelleen" in sivu
    assert (
        asiakas.post(f"/saapuneet/{s.id}/lue-uudelleen", follow_redirects=False).status_code == 303
    )
    assert saapuneet.hae(yhteys, s.id).tila == "odottaa"


def test_odottava_nayttaa_lukuilmoituksen(asiakas):
    kuva()
    yhteys = tietokanta.yhdista()
    [s] = saapuneet.synkronoi(yhteys).kesken
    assert "Claude lukee kuittia" in asiakas.get(f"/saapuneet/{s.id}").text
    assert "Luetaan…" in asiakas.get("/saapuneet").text


def test_kuva_ja_heic_muunnos(asiakas):
    from pillow_heif import from_pillow

    [s] = _luetut(EHDOTUS)
    vastaus_ = asiakas.get(f"/saapuneet/{s}/kuva")
    assert vastaus_.status_code == 200 and vastaus_.content[:2] == b"\xff\xd8"
    heic = saapuneet_polku() / "IMG_1.HEIC"
    from_pillow(Image.new("RGB", (50, 80), (9, 9, 9))).save(heic)
    yhteys = tietokanta.yhdista()
    uusi = [x for x in saapuneet.synkronoi(yhteys).kesken if x.tiedostonimi == "IMG_1.HEIC"][0]
    kuva_ = asiakas.get(f"/saapuneet/{uusi.id}/kuva")
    assert kuva_.headers["content-type"] == "image/jpeg"


def test_tositteen_liite(asiakas):
    [s] = _luetut(EHDOTUS)
    asiakas.post(f"/saapuneet/{s}/hyvaksy", data=LOMAKE)
    sivu = asiakas.get("/tositteet/1").text
    assert "Avaa alkuperäinen kuitti" in sivu
    assert asiakas.get("/tositteet/1/tiedosto").status_code == 200


def test_liitteen_polku_ei_karkaa_arkistosta(asiakas):
    yhteys = tietokanta.yhdista()
    from tests.apu import osto

    tosite_id = tositteet.tallenna_hyvaksyttyna(
        yhteys, osto(), arkistoi=lambda vuosi, numero: "../testi.db"
    )
    assert asiakas.get(f"/tositteet/{tosite_id}/tiedosto").status_code == 404


def test_kaksoiskappaleen_siirto_reitti(asiakas):
    [s] = _luetut(EHDOTUS)
    alkuperainen = (saapuneet_polku() / "kuitti0.jpg").read_bytes()
    asiakas.post(f"/saapuneet/{s}/hyvaksy", data=LOMAKE)
    (saapuneet_polku() / "kopio.jpg").write_bytes(alkuperainen)
    sivu = asiakas.get("/saapuneet").text
    assert "Jo käsitellyt" in sivu and "kopio.jpg" in sivu
    vastaus_ = asiakas.post("/saapuneet/kaksoiskappale", data={"tiedostonimi": "kopio.jpg"})
    assert vastaus_.status_code == 200
    assert (
        asiakas.post("/saapuneet/kaksoiskappale", data={"tiedostonimi": "../x"}).status_code == 400
    )


@pytest.mark.parametrize("osoite", ["/saapuneet/999", "/saapuneet/999/kuva", "/saapuneet/0"])
def test_puuttuva(asiakas, osoite):
    assert asiakas.get(osoite).status_code == 404
