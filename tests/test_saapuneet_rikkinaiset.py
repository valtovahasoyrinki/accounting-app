"""Rikkinäinen tai puutteellinen ehdotus-JSON ei saa kaataa hyväksyntäsivua eikä listaa."""

import json

import pytest
from fastapi.testclient import TestClient

from app import saapuneet, tietokanta, tositteet
from app.main import app
from tests.apu_saapuneet import EHDOTUS, LOMAKE, Valekutsu, kuva, vastaus

RIVI = EHDOTUS["rivit"][0]

# (nimi, ehdotuksen JSON-teksti sellaisena kuin se on tietokannassa)
RIKKINAISET = {
    "tyhja_objekti": {},
    "null": None,
    "lista": [1],
    "merkkijono": "teksti",
    "luku": 42,
    "rivit_null": EHDOTUS | {"rivit": None},
    "rivit_merkkijono": EHDOTUS | {"rivit": "abc"},
    "rivit_objekti": EHDOTUS | {"rivit": {"a": 1}},
    "rivi_ei_objekti": EHDOTUS | {"rivit": ["x"]},
    "rivi_tyhja": EHDOTUS | {"rivit": [{}]},
    "rivi_luvut": EHDOTUS
    | {"rivit": [{"alv_prosentti": 25.5, "veroton": 36.57, "alv_euro": 9.33, "verollinen": 45.9}]},
    "rivi_null_summat": EHDOTUS
    | {"rivit": [{"alv_prosentti": "25.5", "veroton": None, "alv_euro": None, "verollinen": None}]},
    "rivi_null_kanta": EHDOTUS | {"rivit": [RIVI | {"alv_prosentti": None}]},
    "rivi_lista_arvo": EHDOTUS | {"rivit": [RIVI | {"verollinen": ["45.90"]}]},
    "summa_nan": EHDOTUS | {"rivit": [RIVI | {"verollinen": "NaN"}]},
    "summa_ääretön": EHDOTUS | {"rivit": [RIVI | {"verollinen": "Infinity"}]},
    "summa_valtava": EHDOTUS | {"rivit": [RIVI | {"verollinen": "1e999"}]},
    "summa_teksti": EHDOTUS | {"rivit": [RIVI | {"verollinen": "abc"}]},
    "kanta_nan": EHDOTUS | {"rivit": [RIVI | {"alv_prosentti": "NaN"}]},
    "kanta_negatiivinen": EHDOTUS | {"rivit": [RIVI | {"alv_prosentti": "-5"}]},
    "kanta_yli_100": EHDOTUS | {"rivit": [RIVI | {"alv_prosentti": "255"}]},
    "loppusumma_luku": EHDOTUS | {"loppusumma": 45.9},
    "loppusumma_lista": EHDOTUS | {"loppusumma": [1]},
    "loppusumma_teksti": EHDOTUS | {"loppusumma": "noin 46"},
    "loppusumma_nan": EHDOTUS | {"loppusumma": "NaN"},
    "loppusumma_ääretön": EHDOTUS | {"loppusumma": "-Infinity"},
    "loppusumma_valtava": EHDOTUS | {"loppusumma": "1e30"},
    "pvm_luku": EHDOTUS | {"pvm": 20261020},
    "pvm_mahdoton": EHDOTUS | {"pvm": "2026-13-45"},
    "pvm_teksti": EHDOTUS | {"pvm": "eilen"},
    "pvm_vuosi_1": EHDOTUS | {"pvm": "0001-01-01"},
    "pvm_vuosi_9999": EHDOTUS | {"pvm": "9999-12-31"},
    "vastapuoli_luku": EHDOTUS | {"vastapuoli": 5},
    "vastapuoli_lista": EHDOTUS | {"vastapuoli": ["a"]},
    "kuvaus_null": EHDOTUS | {"kuvaus": None},
    "kuvaus_luku": EHDOTUS | {"kuvaus": 7},
    "tyyppi_outo": EHDOTUS | {"tyyppi": "lahjoitus"},
    "tyyppi_lista": EHDOTUS | {"tyyppi": ["osto"]},
    "maksutapa_lista": EHDOTUS | {"maksutapa": ["kortti"]},
    "kululaji_tuntematon": EHDOTUS | {"kululaji_ehdotus": "Keksitty laji"},
    "kululaji_lista": EHDOTUS | {"kululaji_ehdotus": ["Muut kulut"]},
    "epavarmat_null": EHDOTUS | {"epavarmat_kentat": None},
    "epavarmat_merkkijono": EHDOTUS | {"epavarmat_kentat": "pvm"},
    "epavarmat_ei_objekti": EHDOTUS | {"epavarmat_kentat": ["pvm"]},
    "epavarmat_ilman_syyta": EHDOTUS | {"epavarmat_kentat": [{"kentta": "pvm"}]},
    "epavarmat_ilman_kenttaa": EHDOTUS | {"epavarmat_kentat": [{"syy": "x"}]},
    "epavarmat_tuntematon_kentta": EHDOTUS | {"epavarmat_kentat": [{"kentta": "foo", "syy": "x"}]},
    "epavarmat_kentta_lista": EHDOTUS | {"epavarmat_kentat": [{"kentta": ["a"], "syy": "x"}]},
    "epavarmat_luvut": EHDOTUS | {"epavarmat_kentat": [{"kentta": 5, "syy": 6}, {"kentta": 5}]},
    "epavarmat_null_syy": EHDOTUS
    | {"epavarmat_kentat": [{"kentta": "pvm", "syy": None}, {"kentta": "pvm", "syy": "b"}]},
    "vastapuoli_valtava": EHDOTUS | {"vastapuoli": "Ä" * 200_000},
    "nul_merkki": EHDOTUS | {"vastapuoli": "a\u0000b", "kuvaus": "\u0000"},
}


# Tunnetut viat (raportoitu pääagentille): ehdotuksen muotoa ei validoida missään, joten yksi
# rikkinäinen rivi kaataa hyväksyntäsivun ja osa niistä koko Saapuneet-listan. Merkkijonomuotoiset
# NaN, Infinity ja 1e999 ovat skeeman mukaan kelvollisia merkkijonoja, joten ne ovat realistisia.
KAATAA_SIVUN = {
    "lista", "merkkijono", "luku", "rivit_null", "rivit_merkkijono", "rivit_objekti",
    "rivi_ei_objekti", "rivi_luvut", "rivi_null_kanta", "rivi_lista_arvo", "summa_valtava",
    "loppusumma_luku", "loppusumma_lista", "loppusumma_valtava", "maksutapa_lista",
    "epavarmat_null", "epavarmat_merkkijono", "epavarmat_ei_objekti", "epavarmat_kentta_lista",
}  # fmt: skip
KAATAA_LISTAN = {
    "lista", "merkkijono", "luku", "loppusumma_lista", "loppusumma_nan", "loppusumma_ääretön",
    "loppusumma_valtava", "pvm_luku", "epavarmat_null", "epavarmat_kentta_lista",
}  # fmt: skip


def _parametrit(kaatajat: set[str]):
    return [pytest.param(nimi, id=nimi) for nimi in RIKKINAISET]


@pytest.fixture
def asiakas(testitietokanta, monkeypatch):
    monkeypatch.setattr(saapuneet, "kaynnista_taustaluenta", lambda: None)
    # Palvelinvirhe näkyy tilakoodina eikä kaada testiä, jotta kaikki tapaukset raportoituvat.
    return TestClient(app, raise_server_exceptions=False)


def _luettu_rikkinaisella(ehdotus, nimi="kuitti.jpg") -> int:
    kuva(nimi)
    yhteys = tietokanta.yhdista()
    try:
        s = next(s for s in saapuneet.synkronoi(yhteys).kesken if s.tiedostonimi == nimi)
        yhteys.execute(
            "UPDATE saapuneet SET tila = 'luettu', ehdotus = ? WHERE id = ?",
            (json.dumps(ehdotus, ensure_ascii=False), s.id),
        )
        return s.id
    finally:
        yhteys.close()


@pytest.mark.parametrize("nimi", _parametrit(KAATAA_SIVUN))
def test_rikkinainen_ehdotus_ei_kaada_hyvaksyntasivua(asiakas, nimi):
    saapunut_id = _luettu_rikkinaisella(RIKKINAISET[nimi])
    vastaus_ = asiakas.get(f"/saapuneet/{saapunut_id}")
    assert vastaus_.status_code == 200
    # Lomake on aina käytettävissä, vaikka ehdotus olisi tyhjä.
    assert f"/saapuneet/{saapunut_id}/hyvaksy" in vastaus_.text


@pytest.mark.parametrize("nimi", _parametrit(KAATAA_LISTAN))
def test_rikkinainen_ehdotus_ei_kaada_listaa(asiakas, nimi):
    _luettu_rikkinaisella(RIKKINAISET[nimi])
    assert asiakas.get("/saapuneet").status_code == 200
    assert asiakas.get("/").status_code == 200  # sivupalkin määrä


@pytest.mark.parametrize("nimi", ["lista", "loppusumma_nan", "epavarmat_null", "summa_nan"])
def test_rikkinaisesta_ehdotuksesta_paasee_eroon_hylkaamalla(asiakas, nimi):
    """Vaikka sivu ei aukeaisi, kuitin voi hylätä ja lukea uudelleen (ei jumiin)."""
    saapunut_id = _luettu_rikkinaisella(RIKKINAISET[nimi])
    assert asiakas.post(f"/saapuneet/{saapunut_id}/lue-uudelleen", follow_redirects=False)
    vastaus_ = asiakas.post(f"/saapuneet/{saapunut_id}/hylkaa", follow_redirects=False)
    assert vastaus_.status_code == 303
    yhteys = tietokanta.yhdista()
    assert saapuneet.hae(yhteys, saapunut_id).tila == "hylätty"
    yhteys.close()


@pytest.mark.parametrize("nimi", ["lista", "loppusumma_nan", "epavarmat_null", "rivit_null"])
def test_rikkinaisen_ehdotuksen_kuitin_voi_kirjata_lomakkeella(asiakas, nimi):
    """Ehdotus on vain ehdotus: Valto voi täyttää lomakkeen itse ja hyväksyä."""
    saapunut_id = _luettu_rikkinaisella(RIKKINAISET[nimi])
    vastaus_ = asiakas.post(
        f"/saapuneet/{saapunut_id}/hyvaksy", data=LOMAKE, follow_redirects=False
    )
    assert vastaus_.status_code == 303
    yhteys = tietokanta.yhdista()
    [tosite] = tositteet.listaa(yhteys)
    # Lähde on "ai", jos ehdotuksesta jäi jotain käyttökelpoista; muuten tiedot ovat käsin.
    assert tosite.lahde in ("ai", "käsin") and tosite.tiedosto
    yhteys.close()


def test_rikkinainen_rivi_ei_esta_muita_kuitteja(asiakas):
    """Yksi huono ehdotus ei saa estää toisen kuitin hyväksyntäsivua."""
    huono = _luettu_rikkinaisella(RIKKINAISET["rivit_null"], "a.jpg")
    kuva("b.jpg", (9, 9, 9))
    yhteys = tietokanta.yhdista()
    hyva = next(s for s in saapuneet.synkronoi(yhteys).kesken if s.tiedostonimi == "b.jpg")
    yhteys.close()
    assert asiakas.get(f"/saapuneet/{hyva.id}").status_code == 200
    assert huono != hyva.id


def test_luenta_ei_tallenna_muuta_kuin_objektia(testitietokanta):
    """Vastaus, joka ei ole JSON-objekti, on epäonnistunut luenta eikä "luettu" ehdotus."""
    kuva()
    yhteys = tietokanta.yhdista()
    saapuneet.synkronoi(yhteys)
    saapuneet.lue_odottavat(asiakas=Valekutsu(vastaus("[1, 2]"), vastaus("[1, 2]")))
    [s] = saapuneet.synkronoi(yhteys).kesken
    yhteys.close()
    assert s.tila == "epäonnistui", f"tallennettiin ehdotukseksi: {s.ehdotus!r}"


def test_paivamaara_kaukaa_ei_kaada_hyvaksyntaa(asiakas):
    """Vuosi 0001 ei saa kaataa lomakkeen vuosiasetusten hakua."""
    saapunut_id = _luettu_rikkinaisella(EHDOTUS | {"pvm": "0001-01-01"})
    assert asiakas.get(f"/saapuneet/{saapunut_id}").status_code == 200
