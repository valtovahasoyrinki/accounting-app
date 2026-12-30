"""Vaihe 4: kilometripäiväkirja."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app import km, tietokanta
from app.km import KmVirhe, Matka

D = Decimal


def matka(**muut) -> Matka:
    tiedot = {
        "pvm": date(2026, 3, 10),
        "lahto": "Espoo",
        "kohde": "Tampere",
        "km": D("182.0"),
        "tarkoitus": "Asiakastapaaminen",
        "ajoneuvo": "Oma auto",
    }
    tiedot.update(muut)
    return Matka(**tiedot)


def lomake(**muut) -> dict[str, str]:
    arvot = {
        "pvm": "2026-03-10",
        "lahto": "Espoo",
        "kohde": "Tampere",
        "km": "182",
        "tarkoitus": "Asiakastapaaminen",
        "ajoneuvo": "Oma auto",
    }
    arvot.update(muut)
    return arvot


@pytest.mark.parametrize(
    ("teksti", "odotettu"),
    [("182", "182.0"), ("182,5", "182.5"), ("182 km", "182.0"), (" 1 204 ", "1204.0")],
)
def test_lue_km(teksti, odotettu):
    assert km.lue_km(teksti) == D(odotettu)


@pytest.mark.parametrize("teksti", ["", "abc", "NaN", "inf", "1,2,3"])
def test_lue_km_virheet(teksti):
    with pytest.raises(ValueError):
        km.lue_km(teksti)


def test_meno_paluu_tuplaa_kilometrit():
    tulos, virheet = km.lue_lomake(lomake(meno_paluu="1"))
    assert virheet == {}
    assert tulos.km == D("364.0")
    assert tulos.km_yhteen_suuntaan == D("182.0")
    assert tulos.reitti == "Espoo – Tampere – Espoo"


def test_mittarilukemista_lasketaan_kilometrit():
    tulos, virheet = km.lue_lomake(lomake(km="", mittari_alku="48 000", mittari_loppu="48182"))
    assert virheet == {}
    assert tulos.km == D("182.0")
    assert (tulos.mittari_alku, tulos.mittari_loppu) == (48000, 48182)


def test_mittarilukemat_ja_km_ristiriidassa():
    _, virheet = km.lue_lomake(lomake(km="100", mittari_alku="48000", mittari_loppu="48182"))
    assert "182 km" in virheet["km"]


def test_meno_paluu_mittarilukemilla():
    tulos, virheet = km.lue_lomake(
        lomake(km="182", meno_paluu="1", mittari_alku="48000", mittari_loppu="48364")
    )
    assert virheet == {} and tulos.km == D("364.0")


@pytest.mark.parametrize(
    ("muutos", "kentta"),
    [
        ({"pvm": ""}, "pvm"),
        ({"lahto": " "}, "lahto"),
        ({"kohde": ""}, "kohde"),
        ({"tarkoitus": ""}, "tarkoitus"),
        ({"km": ""}, "km"),
        ({"km": "x"}, "km"),
        ({"lahto_aika": "8.30"}, "lahto_aika"),
        ({"paluu_aika": "25:00"}, "paluu_aika"),
        ({"mittari_alku": "48000"}, "mittari_loppu"),
        ({"mittari_alku": "-5", "mittari_loppu": "10"}, "mittari_alku"),
        ({"mittari_alku": "500", "mittari_loppu": "400"}, "mittari_loppu"),
    ],
)
def test_lomakkeen_virheet(muutos, kentta):
    tulos, virheet = km.lue_lomake(lomake(**muutos))
    assert tulos is None
    assert kentta in virheet


def test_lisaa_hae_ja_listaa(yhteys):
    eka = km.lisaa(yhteys, matka(lahto_aika="08:00", paluu_aika="17:30"))
    toka = km.lisaa(yhteys, matka(pvm=date(2026, 5, 8), kohde="Turku", km=D("164")))
    km.lisaa(yhteys, matka(pvm=date(2025, 12, 1)))
    assert [m.id for m in km.listaa(yhteys, 2026)] == [toka, eka]
    haettu = km.hae(yhteys, eka)
    assert haettu.km == D("182.0") and haettu.lahto_aika == "08:00"
    assert km.vuodet(yhteys) == {2025, 2026}


def test_tulevaisuuden_ajo_hylataan(yhteys):
    with pytest.raises(KmVirhe) as virhe:
        km.lisaa(yhteys, matka(pvm=date.today() + timedelta(days=1)))
    assert "pvm" in virhe.value.virheet


@pytest.mark.parametrize("arvo", ["0", "-5", "3001"])
def test_kilometrien_rajat(yhteys, arvo):
    with pytest.raises(KmVirhe) as virhe:
        km.lisaa(yhteys, matka(km=D(arvo)))
    assert "km" in virhe.value.virheet


def test_vuoden_yhteenveto_ja_korvaus(yhteys):
    km.lisaa(yhteys, matka(km=D("182.0")))
    km.lisaa(yhteys, matka(km=D("164.5")))
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.km == D("346.5")
    assert vuosi.hinta == D("0.55") and vuosi.hinta_omalta_vuodelta
    assert vuosi.korvaus == D("190.58")  # 346,5 × 0,55 = 190,575 → 190,58


def test_vuoden_2025_hinta(yhteys):
    km.lisaa(yhteys, matka(pvm=date(2025, 6, 1), km=D("100")))
    assert km.yhteenveto(yhteys, 2025).korvaus == D("59.00")


def test_hinta_perityy_aiemmalta_vuodelta_ja_merkitaan(yhteys):
    vuosi = km.yhteenveto(yhteys, 2027)
    assert vuosi.hinta == D("0.55")
    assert not vuosi.hinta_omalta_vuodelta


def test_ei_hintaa_ennen_ensimmaista_vuotta(yhteys):
    vuosi = km.yhteenveto(yhteys, 2020)
    assert vuosi.hinta is None and vuosi.korvaus is None


def test_liikeajojen_osuus(yhteys):
    km.lisaa(yhteys, matka(km=D("3000")))
    km.lisaa(yhteys, matka(km=D("1500")))
    km.tallenna_mittarilukemat(yhteys, 2026, 40000, 52000)
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.auton_km == 12000
    assert vuosi.liikeosuus == D("37.5")


def test_mittarilukemat_eivat_periydy(yhteys):
    km.tallenna_mittarilukemat(yhteys, 2025, 30000, 40000)
    assert km.mittarilukemat(yhteys, 2026) == {"alku": None, "loppu": None}


def test_mittarilukemat_vaarin_pain(yhteys):
    with pytest.raises(KmVirhe):
        km.tallenna_mittarilukemat(yhteys, 2026, 50000, 40000)


def test_muuta_ja_poista(yhteys):
    matka_id = km.lisaa(yhteys, matka())
    km.muuta(yhteys, matka_id, matka(kohde="Lahti", km=D("100")))
    assert km.hae(yhteys, matka_id).kohde == "Lahti"
    km.poista(yhteys, matka_id)
    assert km.hae(yhteys, matka_id) is None


def test_lukittu_vuosi_estaa_lisayksen_muutoksen_ja_poiston(yhteys):
    matka_id = km.lisaa(yhteys, matka(pvm=date(2025, 3, 1)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    for toiminto in (
        lambda: km.lisaa(yhteys, matka(pvm=date(2025, 4, 1))),
        lambda: km.muuta(yhteys, matka_id, matka(pvm=date(2025, 4, 1))),
        lambda: km.muuta(yhteys, matka_id, matka(pvm=date(2026, 4, 1))),
        lambda: km.poista(yhteys, matka_id),
        lambda: km.tallenna_mittarilukemat(yhteys, 2025, 1, 2),
    ):
        with pytest.raises(KmVirhe):
            toiminto()
    assert km.hae(yhteys, matka_id) is not None


def test_ajoa_ei_voi_siirtaa_lukitulle_vuodelle(yhteys):
    matka_id = km.lisaa(yhteys, matka(pvm=date(2026, 3, 1)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    with pytest.raises(KmVirhe):
        km.muuta(yhteys, matka_id, matka(pvm=date(2025, 3, 1)))


def test_ajoneuvot_viimeksi_kaytetty_ensin(yhteys):
    km.lisaa(yhteys, matka(ajoneuvo="Vanha auto", pvm=date(2026, 1, 1)))
    km.lisaa(yhteys, matka(ajoneuvo="Oma auto", pvm=date(2026, 3, 1)))
    assert km.ajoneuvot(yhteys) == ["Oma auto", "Vanha auto"]


def test_migraatio_v5_v6_sailyttaa_ajot(tmp_path):
    import sqlite3

    polku = tmp_path / "v5.db"
    y = tietokanta.yhdista(polku)
    for sarake in ("meno_paluu", "lahto_aika", "paluu_aika", "mittari_alku", "mittari_loppu"):
        y.execute(f"ALTER TABLE km_matkat DROP COLUMN {sarake}")
    y.execute(
        """INSERT INTO km_matkat (pvm, lahto, kohde, km, tarkoitus, ajoneuvo, luotu_aika)
           VALUES ('2026-02-17', 'Espoo', 'Tampere', '182', 'Asiakas', 'Oma auto', 'x')"""
    )
    y.execute("PRAGMA user_version = 5")
    y.close()
    y = tietokanta.yhdista(polku)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    (matka_,) = km.listaa(y, 2026)
    assert matka_.km == D("182") and not matka_.meno_paluu and matka_.mittari_alku is None
    assert isinstance(y, sqlite3.Connection)


# --- Sivut -------------------------------------------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.rahat import muotoile_prosentti  # noqa: E402


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app)


def test_km_sivu_tyhja(asiakas):
    sivu = asiakas.get("/km").text
    assert "Km-päiväkirja" in sivu and "Uusi ajo" in sivu
    assert 'href="/km" aria-current="page"' in sivu


def test_ajon_lisays_ja_yhteenveto(asiakas):
    vastaus = asiakas.post("/km", data=lomake(meno_paluu="1"), follow_redirects=False)
    assert vastaus.status_code == 303
    assert vastaus.headers["location"] == "/km?vuosi=2026&ilmoitus=lisatty"
    sivu = asiakas.get(vastaus.headers["location"]).text
    assert "Ajo tallennettu." in sivu
    assert "Espoo – Tampere – Espoo" in sivu
    assert km.muotoile_km(D("364")) in sivu
    assert "200,20" in sivu  # 364 × 0,55


def test_virheellinen_ajo_nayttaa_virheet(asiakas):
    vastaus = asiakas.post("/km", data=lomake(km="", kohde=""))
    assert vastaus.status_code == 422
    assert "Kirjoita kilometrit." in vastaus.text and "Kirjoita, minne ajoit." in vastaus.text
    assert 'value="Espoo"' in vastaus.text  # syötetyt arvot säilyvät


def test_uuden_ajon_oletukset_edellisesta(asiakas, yhteys):
    km.lisaa(yhteys, matka(lahto="Kotikatu 1, Espoo", ajoneuvo="Oma auto"))
    sivu = asiakas.get("/km").text
    assert 'name="lahto" value="Kotikatu 1, Espoo"' in sivu
    assert 'name="ajoneuvo" value="Oma auto"' in sivu


def test_muokkaus_nayttaa_km_yhteen_suuntaan(asiakas, yhteys):
    matka_id = km.lisaa(yhteys, matka(km=D("364"), meno_paluu=True))
    sivu = asiakas.get(f"/km/{matka_id}").text
    assert 'name="km" value="182"' in sivu and "Muokkaa ajoa" in sivu
    vastaus = asiakas.post(
        f"/km/{matka_id}", data=lomake(km="100", meno_paluu="1"), follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert km.hae(yhteys, matka_id).km == D("200.0")


def test_poisto(asiakas, yhteys):
    matka_id = km.lisaa(yhteys, matka())
    vastaus = asiakas.post(f"/km/{matka_id}/poista", follow_redirects=False)
    assert vastaus.status_code == 303
    assert km.hae(yhteys, matka_id) is None
    assert asiakas.get(f"/km/{matka_id}").status_code == 404


def test_lukitun_vuoden_ajoa_ei_poisteta(asiakas, yhteys):
    matka_id = km.lisaa(yhteys, matka(pvm=date(2025, 3, 1)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    assert asiakas.post(f"/km/{matka_id}/poista").status_code == 409
    assert "on lukittu" in asiakas.get("/km?vuosi=2025").text


def test_mittarilukemat_sivulta(asiakas, yhteys):
    km.lisaa(yhteys, matka(km=D("3000")))
    km.lisaa(yhteys, matka(km=D("3000")))
    vastaus = asiakas.post(
        "/km/mittarit/2026", data={"alku": "40 000", "loppu": "50000"}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    sivu = asiakas.get("/km?vuosi=2026").text
    assert muotoile_prosentti(D("60.0")) in sivu and "yli puolet" in sivu


def test_mittarilukemat_virhe(asiakas):
    vastaus = asiakas.post("/km/mittarit/2026", data={"alku": "50000", "loppu": "4000"})
    assert vastaus.status_code == 422
    assert "suurempi kuin alun" in vastaus.text


@pytest.mark.parametrize("vuosi", ["abc", "1999", "99999"])
def test_virheellinen_vuosi_nayttaa_kuluvan(asiakas, vuosi):
    assert asiakas.get(f"/km?vuosi={vuosi}").status_code == 200


# --- Kirjanpitotarkastuksen löydökset ------------------------------------------------------


@pytest.mark.parametrize("teksti", ["1e30", "99999999", "182,255"])
def test_lue_km_hylkaa_valtavat_ja_tarkat(teksti):
    with pytest.raises(ValueError):
        km.lue_km(teksti)


def test_valtava_km_ei_kaada_sivua(asiakas):
    vastaus = asiakas.post("/km", data=lomake(km="1e30"))
    assert vastaus.status_code == 422


def test_lukitun_vuoden_ajo_nakyy_vain_luettavana(asiakas, yhteys):
    matka_id = km.lisaa(yhteys, matka(pvm=date(2025, 3, 1)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    sivu = asiakas.get(f"/km/{matka_id}").text
    assert "on lukittu" in sivu
    assert "Tallenna muutokset" not in sivu and "Poista ajo" not in sivu


def test_lisays_lukitulle_vuodelle_sailyttaa_lomakkeen(asiakas, yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    vastaus = asiakas.post("/km", data=lomake(pvm="2025-03-01", kohde="Oulu"))
    assert vastaus.status_code == 422
    assert "Vuosi 2025 on lukittu" in vastaus.text
    assert 'name="kohde" value="Oulu"' in vastaus.text


def test_yli_puolet_verrataan_pyoristamatta(yhteys):
    km.lisaa(yhteys, matka(km=D("500.4")))
    km.tallenna_mittarilukemat(yhteys, 2026, 1000, 2000)
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.liikeosuus == D("50.0")
    assert vuosi.yli_puolet and not vuosi.mittarit_ristiriidassa


def test_liikeajoja_enemman_kuin_auton_ajoja(asiakas, yhteys):
    km.lisaa(yhteys, matka(km=D("500")))
    km.tallenna_mittarilukemat(yhteys, 2026, 1000, 1100)
    assert km.yhteenveto(yhteys, 2026).mittarit_ristiriidassa
    assert "enemmän kuin auto on mittarilukemien mukaan" in asiakas.get("/km").text


# --- Käyttötestin löydökset ----------------------------------------------------------------


def test_tuplakirjaus_vaatii_vahvistuksen(asiakas, yhteys):
    km.lisaa(yhteys, matka())
    vastaus = asiakas.post("/km", data=lomake())
    assert vastaus.status_code == 422 and "Tallenna silti" in vastaus.text
    assert len(km.listaa(yhteys, 2026)) == 1
    vastaus = asiakas.post("/km", data=lomake(tallenna_silti="1"), follow_redirects=False)
    assert vastaus.status_code == 303
    assert len(km.listaa(yhteys, 2026)) == 2


def test_paallekkaiset_mittarilukemat(yhteys):
    km.lisaa(yhteys, matka(kohde="Vantaa", mittari_alku=48500, mittari_loppu=48546, km=D("46")))
    uusi = matka(
        pvm=date(2026, 3, 11), kohde="Lahti", mittari_alku=48540, mittari_loppu=48600, km=D("60")
    )
    assert len(km.kaksoiskappaleet(yhteys, uusi)) == 1
    perakkain = matka(
        pvm=date(2026, 3, 11), kohde="Lahti", mittari_alku=48546, mittari_loppu=48600, km=D("54")
    )
    assert km.kaksoiskappaleet(yhteys, perakkain) == []


def test_muokkaus_ei_varoita_itsestaan(asiakas, yhteys):
    matka_id = km.lisaa(yhteys, matka())
    vastaus = asiakas.post(f"/km/{matka_id}", data=lomake(tarkoitus="Uusi"), follow_redirects=False)
    assert vastaus.status_code == 303


def test_alkulukema_edellisen_vuoden_lopusta(asiakas, yhteys):
    km.tallenna_mittarilukemat(yhteys, 2025, 30000, 41250)
    sivu = asiakas.get("/km?vuosi=2026").text
    assert 'name="alku" value="41 250"' in sivu
