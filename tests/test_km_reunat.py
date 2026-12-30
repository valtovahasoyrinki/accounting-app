"""Vaihe 4 (kilometripäiväkirja): reunatapaukset.

Kaikki testit käyttävät väliaikaista tietokantaa (conftest) eivätkä kutsu Claude API:a.
Testit, jotka paljastavat virheen, on merkitty xfail(strict=False) ja syy kerrottu.
Mikään testi ei sisällä rajatonta silmukkaa.
"""

import json
import re
import sqlite3
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from app import km, tietokanta, tositteet
from app.km import KmVirhe, Matka, Vuosi
from app.main import app
from tests.apu import osto
from tests.skeema_v2 import SKEEMA_V2

D = Decimal
KULUVA = date.today().year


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


@pytest.fixture
def asiakas(testitietokanta):
    # Palvelinvirhe näkyy 500-vastauksena eikä kaada testiä poikkeuksella.
    return TestClient(app, raise_server_exceptions=False)


def aseta_hinta(yhteys, vuosi, arvo) -> None:
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES ('km_korvaus', ?, ?)",
        (vuosi, json.dumps(arvo)),
    )


# =============================================================================================
# Migraatio
# =============================================================================================

UUDET_SARAKKEET = ("meno_paluu", "lahto_aika", "paluu_aika", "mittari_alku", "mittari_loppu")

VANHAT_AJOT = [
    ("2025-12-31", "Espoo", "Tampere", "182", "Asiakas", "Oma auto", "2025-12-31T18:00:00"),
    ("2026-01-02", "Espoo", "Turku", "164.5", "Toimittaja", "", "2026-01-02T18:00:00"),
    ("2026-02-17", "Kauniainen", "Lahti", "1204.5", "Messut", "Vanha auto", "x"),
]


def _taulun_sarakkeet(y, taulu="km_matkat"):
    return [
        (r["name"], r["type"], r["notnull"], r["dflt_value"])
        for r in y.execute(f"PRAGMA table_info({taulu})")
    ]


def _tee_v5(polku, rivit=VANHAT_AJOT):
    """Nykyinen skeema ilman v6-sarakkeita, version 5 mukaisesti, ja vanhat ajot."""
    y = tietokanta.yhdista(polku)
    for sarake in UUDET_SARAKKEET:
        y.execute(f"ALTER TABLE km_matkat DROP COLUMN {sarake}")
    for rivi in rivit:
        y.execute(
            """INSERT INTO km_matkat (pvm, lahto, kohde, km, tarkoitus, ajoneuvo, luotu_aika)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            rivi,
        )
    y.execute("DELETE FROM asetukset WHERE avain = 'km_korvaus' AND vuosi = 2025")
    y.execute("PRAGMA user_version = 5")
    y.close()


def _vanhat_rivit(y):
    return [
        tuple(r)
        for r in y.execute(
            "SELECT pvm, lahto, kohde, km, tarkoitus, ajoneuvo, luotu_aika FROM km_matkat ORDER BY id"
        )
    ]


def test_v5_lahtotila_on_aidosti_vanha(testitietokanta):
    _tee_v5(testitietokanta)
    raaka = sqlite3.connect(testitietokanta)
    assert raaka.execute("PRAGMA user_version").fetchone()[0] == 5
    nimet = {r[1] for r in raaka.execute("PRAGMA table_info(km_matkat)")}
    assert not nimet & set(UUDET_SARAKKEET)
    raaka.close()


def test_v5_v6_sailyttaa_kaikki_vanhat_arvot_ja_asettaa_oletukset(testitietokanta):
    _tee_v5(testitietokanta)
    y = tietokanta.yhdista(testitietokanta)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert _vanhat_rivit(y) == [tuple(r) for r in VANHAT_AJOT]
    for r in y.execute("SELECT * FROM km_matkat"):
        assert r["meno_paluu"] == 0
        assert r["lahto_aika"] is None and r["paluu_aika"] is None
        assert r["mittari_alku"] is None and r["mittari_loppu"] is None
    assert y.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    y.close()


def test_v5_v6_migratoitu_taulu_vastaa_tuoretta(testitietokanta, tmp_path):
    _tee_v5(testitietokanta)
    migratoitu = tietokanta.yhdista(testitietokanta)
    tuore = tietokanta.yhdista(tmp_path / "tuore.db")
    assert _taulun_sarakkeet(migratoitu) == _taulun_sarakkeet(tuore)
    migratoitu.close()
    tuore.close()


def test_v5_v6_yhteenveto_ei_muutu(testitietokanta):
    _tee_v5(testitietokanta)
    y = tietokanta.yhdista(testitietokanta)
    assert km.yhteenveto(y, 2025).km == D("182.0")
    v2026 = km.yhteenveto(y, 2026)
    assert v2026.km == D("1369.0")
    assert v2026.korvaus == D("752.95")  # 1369 × 0,55 = 752,95
    y.close()


def test_v5_v6_migraatio_on_idempotentti(testitietokanta):
    _tee_v5(testitietokanta)
    for _ in range(3):
        y = tietokanta.yhdista(testitietokanta)
        assert len(km.listaa(y, 2026)) == 2
        assert [r[1] for r in y.execute("PRAGMA table_info(km_matkat)")].count("meno_paluu") == 1
        y.close()


def test_v5_v6_osittain_ajettu_migraatio_toipuu(testitietokanta):
    """Kaksi sarakkeista ehdittiin lisätä, versio jäi 5: seuraava avaus ei kaadu."""
    _tee_v5(testitietokanta)
    raaka = sqlite3.connect(testitietokanta, isolation_level=None)
    raaka.execute("ALTER TABLE km_matkat ADD COLUMN meno_paluu INTEGER NOT NULL DEFAULT 0")
    raaka.execute("ALTER TABLE km_matkat ADD COLUMN lahto_aika TEXT")
    raaka.close()
    y = tietokanta.yhdista(testitietokanta)
    assert {r[1] for r in y.execute("PRAGMA table_info(km_matkat)")} >= set(UUDET_SARAKKEET)
    assert len(km.listaa(y, 2026)) == 2
    y.close()


def test_v5_v6_lisaa_vuoden_2025_hinnan_mutta_ei_ylikirjoita_omaa(testitietokanta):
    _tee_v5(testitietokanta)
    raaka = sqlite3.connect(testitietokanta, isolation_level=None)
    raaka.execute(
        "UPDATE asetukset SET arvo = '\"0.60\"' WHERE avain = 'km_korvaus' AND vuosi = 2026"
    )
    raaka.close()
    y = tietokanta.yhdista(testitietokanta)
    assert tietokanta.hae_asetus(y, "km_korvaus", 2025) == "0.59"
    assert tietokanta.hae_asetus(y, "km_korvaus", 2026) == "0.60"
    y.close()


def test_v5_v6_uusi_ajo_kaikilla_kentilla_ja_vanhat_viereen(testitietokanta):
    _tee_v5(testitietokanta)
    y = tietokanta.yhdista(testitietokanta)
    uusi = km.lisaa(
        y,
        matka(
            pvm=date(2026, 4, 1),
            km=D("364.0"),
            meno_paluu=True,
            lahto_aika="08:00",
            paluu_aika="17:30",
            mittari_alku=48000,
            mittari_loppu=48364,
        ),
    )
    haettu = km.hae(y, uusi)
    assert haettu.meno_paluu and haettu.lahto_aika == "08:00" and haettu.mittari_loppu == 48364
    assert len(km.listaa(y, 2026)) == 3
    y.close()


def test_sovellus_toimii_v5_tietokannalla_migraation_jalkeen(testitietokanta, asiakas):
    _tee_v5(testitietokanta)
    sivu = asiakas.get("/km?vuosi=2026")
    assert sivu.status_code == 200
    assert "Lahti" in sivu.text and "Turku" in sivu.text
    assert asiakas.get("/").status_code == 200
    muokkaus = asiakas.get("/km/2")
    assert muokkaus.status_code == 200 and 'name="km" value="164,5"' in muokkaus.text


def _tee_v2(polku):
    raaka = sqlite3.connect(polku, isolation_level=None)
    raaka.executescript(SKEEMA_V2)
    for rivi in VANHAT_AJOT:
        raaka.execute(
            """INSERT INTO km_matkat (pvm, lahto, kohde, km, tarkoitus, ajoneuvo, luotu_aika)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            rivi,
        )
    raaka.execute("PRAGMA user_version = 2")
    raaka.close()


def test_v2_v6_sailyttaa_ajot_ja_lisaa_kaikki_sarakkeet(testitietokanta):
    _tee_v2(testitietokanta)
    y = tietokanta.yhdista(testitietokanta)
    assert y.execute("PRAGMA user_version").fetchone()[0] == tietokanta.SKEEMAN_VERSIO
    assert _vanhat_rivit(y) == [tuple(r) for r in VANHAT_AJOT]
    assert {r[1] for r in y.execute("PRAGMA table_info(km_matkat)")} >= set(UUDET_SARAKKEET)
    assert "korvaa_tosite_id" in {r["name"] for r in y.execute("PRAGMA table_info(tositteet)")}
    assert tietokanta.hae_asetus(y, "km_korvaus", 2025) == "0.59"
    assert y.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    y.close()


def test_v2_v6_migratoitu_km_taulu_vastaa_tuoretta(testitietokanta, tmp_path):
    _tee_v2(testitietokanta)
    migratoitu = tietokanta.yhdista(testitietokanta)
    tuore = tietokanta.yhdista(tmp_path / "tuore.db")
    assert _taulun_sarakkeet(migratoitu) == _taulun_sarakkeet(tuore)
    migratoitu.close()
    tuore.close()


def test_v2_v6_sovellus_toimii(testitietokanta, asiakas):
    _tee_v2(testitietokanta)
    assert asiakas.get("/km?vuosi=2025").status_code == 200
    vastaus = asiakas.post(
        "/km", data=lomake(pvm="2026-05-05", km="10", meno_paluu="1"), follow_redirects=False
    )
    assert vastaus.status_code == 303
    y = tietokanta.yhdista(testitietokanta)
    assert km.yhteenveto(y, 2026).km == D("1369.0") + D("20.0")
    y.close()


# =============================================================================================
# Pyöristys ja Decimal
# =============================================================================================


@pytest.mark.parametrize(
    ("kilometrit", "hinta", "odotettu"),
    [
        ("0.1", "0.55", "0.06"),  # 0,055
        ("0.3", "0.55", "0.17"),  # 0,165
        ("0.5", "0.59", "0.30"),  # 0,295
        ("0.7", "0.55", "0.39"),  # 0,385
        ("0.9", "0.55", "0.50"),  # 0,495
        ("1.5", "0.55", "0.83"),  # 0,825
        ("10.1", "0.55", "5.56"),  # 5,555
        ("182.5", "0.59", "107.68"),  # 107,675
        ("1204.5", "0.55", "662.48"),  # 662,475
        ("182.0", "0.55", "100.10"),  # tasan
        ("0.1", "0.59", "0.06"),  # 0,059
    ],
)
def test_korvaus_puolikkaat_sentit_pyoristetaan_ylospain(yhteys, kilometrit, hinta, odotettu):
    aseta_hinta(yhteys, 2026, hinta)
    km.lisaa(yhteys, matka(km=D(kilometrit)))
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.korvaus == D(odotettu)
    assert vuosi.korvaus == (D(kilometrit) * D(hinta)).quantize(D("0.01"), rounding=ROUND_HALF_UP)
    assert vuosi.korvaus.as_tuple().exponent == -2


def test_korvaus_pyoristetaan_vuoden_summasta_ei_ajoittain(yhteys):
    """Kaksi 0,1 km:n ajoa: 0,2 × 0,55 = 0,11 (ei 0,06 + 0,06 = 0,12)."""
    km.lisaa(yhteys, matka(km=D("0.1")))
    km.lisaa(yhteys, matka(km=D("0.1")))
    assert km.yhteenveto(yhteys, 2026).korvaus == D("0.11")


def test_tuhat_pienta_ajoa_summautuu_tasan(yhteys):
    for _ in range(1000):
        km.lisaa(yhteys, matka(km=D("0.1")))
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.km == D("100.0")
    assert vuosi.korvaus == D("55.00")


def test_tyhja_vuosi_nollat(yhteys):
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.km == D("0.0") and vuosi.korvaus == D("0.00")
    assert vuosi.matkat == [] and vuosi.liikeosuus is None and vuosi.auton_km is None


def test_hinta_nolla_antaa_nolla_korvauksen(yhteys):
    aseta_hinta(yhteys, 2026, "0")
    km.lisaa(yhteys, matka())
    assert km.yhteenveto(yhteys, 2026).korvaus == D("0.00")


def test_korvaus_on_decimal_eika_float(yhteys):
    km.lisaa(yhteys, matka(km=D("333.3")))
    vuosi = km.yhteenveto(yhteys, 2026)
    assert isinstance(vuosi.km, D) and isinstance(vuosi.hinta, D) and isinstance(vuosi.korvaus, D)
    assert vuosi.korvaus == D("183.32")  # 183,315


def test_hinta_json_lukuna_ei_tuo_binaarivirhetta(yhteys):
    aseta_hinta(yhteys, 2026, 0.59)  # luku, ei merkkijono
    km.lisaa(yhteys, matka(km=D("0.5")))
    assert km.yhteenveto(yhteys, 2026).korvaus == D("0.30")


def test_virheellinen_hinta_asetus_ei_kaada_sivua(yhteys, asiakas):
    aseta_hinta(yhteys, 2026, "abc")
    assert asiakas.get("/km?vuosi=2026").status_code == 200


@pytest.mark.parametrize(
    ("teksti", "odotettu"),
    [
        ("182,5", "182.5"),
        ("182.5", "182.5"),
        ("182,50", "182.5"),  # loppunolla ei ole toinen desimaali
        ("0,1", "0.1"),
        ("1 204,5 km", "1204.5"),
        ("182 KM", "182.0"),
        ("  182  ", "182.0"),
        ("0", "0.0"),
        ("1e2", "100.0"),
        ("30000", "30000.0"),
    ],
)
def test_lue_km_hyvaksytyt(teksti, odotettu):
    assert km.lue_km(teksti) == D(odotettu)


@pytest.mark.parametrize("teksti", ["182,555", "182.545", "182,451", "0,005", "0,001", "1e-3"])
def test_lue_km_yli_kaksi_desimaalia_hylataan_eika_pyoristeta_hiljaa(teksti):
    with pytest.raises(ValueError, match="desimaalilla"):
        km.lue_km(teksti)


@pytest.mark.parametrize(
    ("teksti", "odotettu"),
    [
        ("7,17", "7.17"),
        ("182.54", "182.54"),
        ("0,06", "0.06"),
        ("182,50", "182.5"),
        ("7,10", "7.1"),
    ],
)
def test_lue_km_kaksi_desimaalia_tallentuu_tarkasti(teksti, odotettu):
    """Karttapalvelun matka (esim. 7,17 km) tallentuu sellaisenaan, ei pyöristettynä."""
    arvo = km.lue_km(teksti)
    assert arvo == D(odotettu) and format(arvo, "f") == odotettu


@pytest.mark.parametrize("teksti", ["30001", "-30001", "1e400", "9" * 30, "1E+30", "1e999999"])
def test_lue_km_ylisuuri_arvo_on_valueerror(teksti):
    with pytest.raises(ValueError):
        km.lue_km(teksti)


@pytest.mark.parametrize("teksti", ["1e1000000", "-1e1000000", "9e999999999"])
def test_lue_km_ylivuoto_on_valueerror(asiakas, teksti):
    with pytest.raises(ValueError):
        km.lue_km(teksti)
    assert asiakas.post("/km", data=lomake(km=teksti)).status_code == 422


@pytest.mark.parametrize("teksti", ["", "km", "abc", "NaN", "sNaN", "inf", "-Infinity", "1,2,3"])
def test_lue_km_roskasyote_on_valueerror(teksti):
    with pytest.raises(ValueError):
        km.lue_km(teksti)


def test_lue_km_negatiivinen_ja_nolla_hylataan_tallennuksessa(yhteys):
    for teksti in ("-0", "0", "-5"):
        tulos, virheet = km.lue_lomake(lomake(km=teksti))
        assert virheet == {}  # lukeminen onnistuu ...
        with pytest.raises(KmVirhe) as virhe:  # ... mutta tallennus ei
            km.lisaa(yhteys, tulos)
        assert "km" in virhe.value.virheet
    assert km.listaa(yhteys, 2026) == []


@pytest.mark.parametrize("teksti", ["1e400", "9" * 30, "0,004", "182,555", "x"])
def test_virheellinen_km_lomakkeella_antaa_422_eika_500(yhteys, asiakas, teksti):
    vastaus = asiakas.post("/km", data=lomake(km=teksti))
    assert vastaus.status_code == 422 and "Ajoa ei tallennettu" in vastaus.text
    assert km.listaa(yhteys, 2026) == []


# =============================================================================================
# Meno-paluu ja muokkaus
# =============================================================================================


def test_meno_paluu_parittomalla_desimaalilla():
    tulos, virheet = km.lue_lomake(lomake(km="91,3", meno_paluu="1"))
    assert virheet == {}
    assert tulos.km == D("182.6") and tulos.km_yhteen_suuntaan == D("91.3")


def test_meno_paluu_ei_pyorista_kolmea_desimaalia_hiljaa():
    tulos, virheet = km.lue_lomake(lomake(km="182,555", meno_paluu="1"))
    assert tulos is None and "km" in virheet


def test_meno_paluu_kahdella_desimaalilla_on_tarkka():
    tulos, virheet = km.lue_lomake(lomake(km="7,17", meno_paluu="1"))
    assert virheet == {}
    assert tulos.km == D("14.34") and tulos.km_yhteen_suuntaan == D("7.17")


@pytest.mark.parametrize("suunta", ["0.2", "0.4", "0.6", "182.6", "999.8", "1500.0"])
def test_km_yhteen_suuntaan_on_tarkka_kun_km_tuplattu(suunta):
    tulos, virheet = km.lue_lomake(lomake(km=suunta, meno_paluu="1"))
    assert virheet == {}
    assert tulos.km_yhteen_suuntaan == D(suunta)
    assert tulos.km == D(suunta) * 2


@pytest.mark.parametrize(
    "suunta", ["0,1", "0,5", "1", "91,3", "182,5", "999,9", "1500", "0,3", "333,3"]
)
def test_muokkaus_tallennus_uudelleen_ei_muuta_kilometreja(yhteys, asiakas, suunta):
    asiakas.post("/km", data=lomake(km=suunta, meno_paluu="1"))
    (ajo,) = km.listaa(yhteys, 2026)
    alkuperainen = ajo.km
    for _ in range(3):
        sivu = asiakas.get(f"/km/{ajo.id}").text
        assert f'name="km" value="{suunta}"' in sivu
        vastaus = asiakas.post(
            f"/km/{ajo.id}", data=lomake(km=suunta, meno_paluu="1"), follow_redirects=False
        )
        assert vastaus.status_code == 303
        assert km.hae(yhteys, ajo.id).km == alkuperainen
    assert alkuperainen == D(suunta.replace(",", ".")) * 2


def test_muokkaus_lomakkeen_arvoilla_ei_muuta_tallennettua(yhteys, asiakas):
    """Täydellä lomakkeella (ajat ja mittarit) luotu ajo säilyy muuttumattomana, kun lomake
    lähetetään takaisin sellaisenaan."""
    asiakas.post(
        "/km",
        data=lomake(
            km="",
            meno_paluu="1",
            lahto_aika="08:00",
            paluu_aika="17:30",
            mittari_alku="48 000",
            mittari_loppu="48 365",
        ),
    )
    (ajo,) = km.listaa(yhteys, 2026)
    assert ajo.km == D("365.0") and ajo.meno_paluu  # mittarien erotus on koko matka
    assert ajo.km_yhteen_suuntaan == D("182.5")
    sivu = asiakas.get(f"/km/{ajo.id}").text
    assert 'name="km" value="182,5"' in sivu
    for arvo in ("08:00", "17:30"):
        assert f'value="{arvo}"' in sivu
    assert re.search(r'name="mittari_alku" value="48\s000"', sivu)
    assert re.search(r'name="mittari_loppu" value="48\s365"', sivu)
    asiakas.post(
        f"/km/{ajo.id}",
        data=lomake(
            km="182,5",
            meno_paluu="1",
            lahto_aika="08:00",
            paluu_aika="17:30",
            mittari_alku=re.search(r'name="mittari_alku" value="([^"]*)"', sivu).group(1),
            mittari_loppu=re.search(r'name="mittari_loppu" value="([^"]*)"', sivu).group(1),
        ),
    )
    assert km.hae(yhteys, ajo.id) == ajo


def test_mittarierotus_pariton_meno_paluu_ei_vaella(yhteys, asiakas):
    asiakas.post(
        "/km", data=lomake(km="", meno_paluu="1", mittari_alku="1000", mittari_loppu="1001")
    )
    (ajo,) = km.listaa(yhteys, 2026)
    assert ajo.km == D("1.0") and ajo.km_yhteen_suuntaan == D("0.5")
    asiakas.post(
        f"/km/{ajo.id}",
        data=lomake(km="0,5", meno_paluu="1", mittari_alku="1000", mittari_loppu="1001"),
    )
    assert km.hae(yhteys, ajo.id).km == D("1.0")


def test_meno_paluun_poisto_muokkauksessa_ottaa_kirjoitetun_km_koko_matkaksi(yhteys, asiakas):
    asiakas.post("/km", data=lomake(km="100", meno_paluu="1"))
    (ajo,) = km.listaa(yhteys, 2026)
    assert ajo.km == D("200.0")
    asiakas.post(f"/km/{ajo.id}", data=lomake(km="100"))
    muutettu = km.hae(yhteys, ajo.id)
    assert not muutettu.meno_paluu and muutettu.km == D("100.0")


def test_muokkaus_tyhjentaa_valinnaiset_kentat(yhteys):
    ajo_id = km.lisaa(
        yhteys,
        matka(lahto_aika="08:00", paluu_aika="17:00", mittari_alku=100, mittari_loppu=282),
    )
    km.muuta(yhteys, ajo_id, matka())
    ajo = km.hae(yhteys, ajo_id)
    assert (ajo.lahto_aika, ajo.paluu_aika) == ("", "")
    assert (ajo.mittari_alku, ajo.mittari_loppu) == (None, None)
    rivi = yhteys.execute("SELECT lahto_aika, mittari_alku FROM km_matkat").fetchone()
    assert tuple(rivi) == (None, None)  # tallennetaan NULL, ei tyhjää merkkijonoa


def test_meno_paluun_3000_km_raja(asiakas):
    huono = asiakas.post("/km", data=lomake(km="1500,1", meno_paluu="1"))
    assert huono.status_code == 422 and "Yli 3000 km" in huono.text


def test_meno_paluun_3000_km_raja_tallentuu(yhteys, asiakas):
    vastaus = asiakas.post("/km", data=lomake(km="1500", meno_paluu="1"), follow_redirects=False)
    assert vastaus.status_code == 303
    assert km.listaa(yhteys, 2026)[0].km == D("3000.0")


@pytest.mark.parametrize(
    ("km_teksti", "ok"),
    [("182", True), ("183", True), ("181", True), ("183,1", False), ("180,9", False)],
)
def test_mittarierotuksen_toleranssi_on_tasan_yksi_km(km_teksti, ok):
    tulos, virheet = km.lue_lomake(
        lomake(km=km_teksti, mittari_alku="48000", mittari_loppu="48182")
    )
    assert ("km" not in virheet) is ok
    assert (tulos is not None) is ok


def test_mittarierotus_meno_paluulla_vertaa_tuplattuun():
    tulos, virheet = km.lue_lomake(
        lomake(km="91,5", meno_paluu="1", mittari_alku="1000", mittari_loppu="1182")
    )
    assert virheet == {} and tulos.km == D("183.0")  # kirjoitettu arvo säilyy toleranssin sisällä


def test_mittarierotus_yli_ajorajan_hylataan_tallennuksessa(yhteys):
    tulos, virheet = km.lue_lomake(lomake(km="", mittari_alku="0", mittari_loppu="5000"))
    assert virheet == {} and tulos.km == D("5000.0")
    with pytest.raises(KmVirhe) as virhe:
        km.lisaa(yhteys, tulos)
    assert "Yli 3000" in virhe.value.virheet["km"]


@pytest.mark.parametrize(
    ("muutos", "kentta"),
    [
        ({"mittari_alku": "100"}, "mittari_loppu"),
        ({"mittari_loppu": "100"}, "mittari_alku"),
        ({"mittari_alku": "100", "mittari_loppu": "100"}, "mittari_loppu"),
        ({"mittari_alku": "100", "mittari_loppu": "abc"}, "mittari_loppu"),
        ({"mittari_alku": "10000001", "mittari_loppu": "10000002"}, "mittari_alku"),
    ],
)
def test_mittarilukemat_lomakkeella_virheet(muutos, kentta):
    tulos, virheet = km.lue_lomake(lomake(**muutos))
    assert tulos is None and kentta in virheet


# =============================================================================================
# Mittarilukemat
# =============================================================================================


@pytest.mark.parametrize(
    ("teksti", "odotettu"),
    [
        ("48210", 48210),
        ("48 210", 48210),
        ("48\xa0210", 48210),  # muotoile_km käyttää NBSP:tä tuhaterottimena
        (" 48210 ", 48210),
        ("0", 0),
        ("000048", 48),
        ("10 000 000", 10_000_000),
        ("9 999 999", 9_999_999),
    ],
)
def test_lue_mittari_hyvaksytyt(teksti, odotettu):
    assert km.lue_mittari(teksti) == odotettu


@pytest.mark.parametrize(
    "teksti",
    ["", " ", "10000001", "-1", "+5", "48,5", "48.5", "1e3", "0x10", "٤٨", "²", "abc", "4 8,2"],
)
def test_lue_mittari_hylatyt(teksti):
    with pytest.raises(ValueError):
        km.lue_mittari(teksti)


def test_lue_mittari_hurja_pituus_on_valueerror():
    with pytest.raises(ValueError):
        km.lue_mittari("9" * 5000)


@pytest.mark.parametrize("teksti", ["48 210 km", "48 210"])
def test_lue_mittari_hyvaksyy_sivulta_kopioidun(teksti):
    assert km.lue_mittari(teksti) == 48210


def test_mittarilukemat_isoilla_luvuilla(yhteys):
    km.tallenna_mittarilukemat(yhteys, 2026, 0, 9_999_999)
    assert km.mittarilukemat(yhteys, 2026) == {"alku": 0, "loppu": 9_999_999}
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.auton_km == 9_999_999
    assert km.muotoile_km(vuosi.auton_km) == "9\xa0999\xa0999\xa0km"


def test_mittarilukema_nolla_alussa_on_kelvollinen(yhteys, asiakas):
    vastaus = asiakas.post(
        "/km/mittarit/2026", data={"alku": "0", "loppu": "12 000"}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert km.mittarilukemat(yhteys, 2026) == {"alku": 0, "loppu": 12000}
    km.lisaa(yhteys, matka(km=D("1200")))
    sivu = asiakas.get("/km?vuosi=2026")
    assert sivu.status_code == 200
    assert km.yhteenveto(yhteys, 2026).liikeosuus == D("10.0")


def test_mittarilukemat_vain_toinen_ja_tyhjennys(yhteys, asiakas):
    asiakas.post("/km/mittarit/2026", data={"alku": "40000", "loppu": ""})
    assert km.mittarilukemat(yhteys, 2026) == {"alku": 40000, "loppu": None}
    assert km.yhteenveto(yhteys, 2026).auton_km is None
    assert asiakas.get("/km?vuosi=2026").status_code == 200
    asiakas.post("/km/mittarit/2026", data={"alku": "", "loppu": ""})
    assert km.mittarilukemat(yhteys, 2026) == {"alku": None, "loppu": None}
    asiakas.post("/km/mittarit/2026", data={"alku": "10", "loppu": "20"})
    asiakas.post("/km/mittarit/2026", data={"alku": "30", "loppu": "90"})  # korvaa, ei lisää
    assert km.mittarilukemat(yhteys, 2026) == {"alku": 30, "loppu": 90}
    rivit = yhteys.execute(
        "SELECT COUNT(*) FROM asetukset WHERE avain = ? AND vuosi = 2026", (km.MITTARIASETUS,)
    ).fetchone()[0]
    assert rivit == 1


@pytest.mark.parametrize(
    "data",
    [
        {"alku": "40000", "loppu": "40000"},
        {"alku": "50000", "loppu": "40000"},
        {"alku": "abc", "loppu": "5"},
        {"alku": "10000001", "loppu": ""},
        {"alku": "9" * 5000, "loppu": ""},
    ],
)
def test_mittarilukemien_virheet_sivulla_422(yhteys, asiakas, data):
    assert asiakas.post("/km/mittarit/2026", data=data).status_code == 422
    assert km.mittarilukemat(yhteys, 2026) == {"alku": None, "loppu": None}


@pytest.mark.parametrize("vuosi", ["1999", "2101", "0", "-1", "99999"])
def test_mittarit_vuosi_rajojen_ulkopuolella_404(asiakas, vuosi):
    assert (
        asiakas.post(f"/km/mittarit/{vuosi}", data={"alku": "1", "loppu": "2"}).status_code == 404
    )


def test_mittarit_vuosi_ei_numero_422(asiakas):
    assert asiakas.post("/km/mittarit/abc", data={"alku": "1"}).status_code == 422


@pytest.mark.parametrize("vuosi", [2000, 2100])
def test_mittarit_vuosirajat_sallittuja(yhteys, asiakas, vuosi):
    vastaus = asiakas.post(
        f"/km/mittarit/{vuosi}", data={"alku": "1", "loppu": "2"}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert km.mittarilukemat(yhteys, vuosi) == {"alku": 1, "loppu": 2}


def test_mittarilukemat_eivat_periydy_edelliselta_eivatka_seuraavalta(yhteys):
    km.tallenna_mittarilukemat(yhteys, 2026, 100, 200)
    assert km.mittarilukemat(yhteys, 2025) == {"alku": None, "loppu": None}
    assert km.mittarilukemat(yhteys, 2027) == {"alku": None, "loppu": None}


# --- liikeosuus ------------------------------------------------------------------------------


def _vuosi(**muut) -> Vuosi:
    tiedot = {
        "vuosi": 2026,
        "matkat": [],
        "km": D("100.0"),
        "hinta": D("0.55"),
        "hinta_omalta_vuodelta": True,
    }
    tiedot.update(muut)
    return Vuosi(**tiedot)


def test_liikeosuus_kun_auton_km_nolla_on_none():
    vuosi = _vuosi(mittari_alku=5000, mittari_loppu=5000)
    assert vuosi.auton_km == 0 and vuosi.liikeosuus is None


@pytest.mark.parametrize(("alku", "loppu"), [(5000, 4000), (1, -5)])
def test_liikeosuus_kun_auton_km_negatiivinen_on_none(alku, loppu):
    vuosi = _vuosi(mittari_alku=alku, mittari_loppu=loppu)
    assert vuosi.auton_km < 0 and vuosi.liikeosuus is None


@pytest.mark.parametrize(("alku", "loppu"), [(None, None), (100, None), (None, 100)])
def test_liikeosuus_kun_lukemia_puuttuu_on_none(alku, loppu):
    vuosi = _vuosi(mittari_alku=alku, mittari_loppu=loppu)
    assert vuosi.auton_km is None and vuosi.liikeosuus is None


def test_liikeosuus_rikkinaisella_asetuksella_sivu_ei_kaadu(yhteys, asiakas):
    """Mittarilukemat kirjoitettu suoraan tietokantaan väärin päin: sivun pitää silti avautua."""
    km.lisaa(yhteys, matka(km=D("100")))
    yhteys.execute(
        "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES (?, 2026, ?)",
        (km.MITTARIASETUS, json.dumps({"alku": 5000, "loppu": 4000})),
    )
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.liikeosuus is None
    sivu = asiakas.get("/km?vuosi=2026")
    assert sivu.status_code == 200 and "Liikeajoja on yli puolet" not in sivu.text


@pytest.mark.parametrize(
    ("kilometrit", "auton", "odotettu"),
    [("1", 3, "33.3"), ("2", 3, "66.7"), ("12000", 12000, "100.0"), ("1500", 12000, "12.5")],
)
def test_liikeosuus_yhdella_desimaalilla(kilometrit, auton, odotettu):
    vuosi = _vuosi(km=D(kilometrit), mittari_alku=0, mittari_loppu=auton)
    assert vuosi.liikeosuus == D(odotettu)


def test_liikeosuus_yli_sata_prosenttia_nakyy_sellaisenaan(yhteys, asiakas):
    """Ajoja enemmän kuin mittarit sallivat: ei virhettä, osuus on yli 100 (ristiriita jää
    käyttäjän huomattavaksi)."""
    km.lisaa(yhteys, matka(km=D("500")))
    km.tallenna_mittarilukemat(yhteys, 2026, 0, 400)
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.liikeosuus == D("125.0")
    assert asiakas.get("/km?vuosi=2026").status_code == 200


def test_liikeosuus_puolikas_pyoristyy_ylospain():
    vuosi = _vuosi(km=D("0.1"), mittari_alku=0, mittari_loppu=8)
    assert vuosi.liikeosuus == D("1.3")


# =============================================================================================
# Lukittu vuosi, kaikki polut myös HTTP:n yli
# =============================================================================================


@pytest.fixture
def lukittu(yhteys):
    """Ajo vuonna 2025, ajo vuonna 2026 ja vuosi 2025 lukittu. Palauttaa (id2025, id2026)."""
    vanha = km.lisaa(yhteys, matka(pvm=date(2025, 3, 1)))
    uusi = km.lisaa(yhteys, matka(pvm=date(2026, 3, 1), kohde="Turku"))
    km.tallenna_mittarilukemat(yhteys, 2025, 100, 5000)
    tietokanta.lukitse_vuosi(yhteys, 2025)
    return vanha, uusi


def test_http_lukittuun_vuoteen_ei_voi_lisata(yhteys, asiakas, lukittu):
    ennen = km.listaa(yhteys, 2025)
    vastaus = asiakas.post("/km", data=lomake(pvm="2025-06-01"))
    assert vastaus.status_code == 422 and "on lukittu" in vastaus.text
    assert km.listaa(yhteys, 2025) == ennen


def test_http_lukitun_vuoden_ajoa_ei_voi_muuttaa(yhteys, asiakas, lukittu):
    vanha, _ = lukittu
    ennen = km.hae(yhteys, vanha)
    vastaus = asiakas.post(f"/km/{vanha}", data=lomake(pvm="2025-03-01", kohde="Lahti", km="5"))
    assert vastaus.status_code == 422 and "on lukittu" in vastaus.text
    assert km.hae(yhteys, vanha) == ennen


def test_http_lukitun_vuoden_ajoa_ei_voi_siirtaa_pois(yhteys, asiakas, lukittu):
    vanha, _ = lukittu
    ennen = km.hae(yhteys, vanha)
    vastaus = asiakas.post(f"/km/{vanha}", data=lomake(pvm="2026-03-01"))
    assert vastaus.status_code == 422
    assert km.hae(yhteys, vanha) == ennen


def test_http_ajoa_ei_voi_siirtaa_lukittuun_vuoteen(yhteys, asiakas, lukittu):
    _, uusi = lukittu
    ennen = km.hae(yhteys, uusi)
    vastaus = asiakas.post(f"/km/{uusi}", data=lomake(pvm="2025-03-01", kohde="Turku"))
    assert vastaus.status_code == 422 and "on lukittu" in vastaus.text
    assert km.hae(yhteys, uusi) == ennen


def test_http_lukitun_vuoden_ajoa_ei_voi_poistaa(yhteys, asiakas, lukittu):
    vanha, _ = lukittu
    vastaus = asiakas.post(f"/km/{vanha}/poista")
    assert vastaus.status_code == 409 and "on lukittu" in vastaus.text
    assert km.hae(yhteys, vanha) is not None


def test_http_lukitun_vuoden_mittarit_eivat_muutu(yhteys, asiakas, lukittu):
    vastaus = asiakas.post("/km/mittarit/2025", data={"alku": "1", "loppu": "2"})
    assert vastaus.status_code == 422 and "on lukittu" in vastaus.text
    assert km.mittarilukemat(yhteys, 2025) == {"alku": 100, "loppu": 5000}
    tyhjennys = asiakas.post("/km/mittarit/2025", data={"alku": "", "loppu": ""})
    assert tyhjennys.status_code == 422
    assert km.mittarilukemat(yhteys, 2025) == {"alku": 100, "loppu": 5000}


def test_http_lukittua_vuotta_voi_katsoa(yhteys, asiakas, lukittu):
    vanha, _ = lukittu
    sivu = asiakas.get("/km?vuosi=2025")
    assert sivu.status_code == 200 and "Tampere" in sivu.text
    assert km.yhteenveto(yhteys, 2025).lukittu
    assert asiakas.get(f"/km/{vanha}").status_code == 200


def test_http_lukitsemattomat_vuodet_toimivat_edelleen(yhteys, asiakas, lukittu):
    _, uusi = lukittu
    assert (
        asiakas.post("/km", data=lomake(pvm="2026-06-01"), follow_redirects=False).status_code
        == 303
    )
    assert (
        asiakas.post(
            f"/km/{uusi}", data=lomake(pvm="2026-03-02"), follow_redirects=False
        ).status_code
        == 303
    )
    assert (
        asiakas.post(
            "/km/mittarit/2026", data={"alku": "1", "loppu": "2"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert asiakas.post(f"/km/{uusi}/poista", follow_redirects=False).status_code == 303


def test_lukitus_vuodenvaihteessa_tarkalleen_vuoden_rajalla(yhteys):
    tietokanta.lukitse_vuosi(yhteys, 2025)
    with pytest.raises(KmVirhe):
        km.lisaa(yhteys, matka(pvm=date(2025, 12, 31)))
    with pytest.raises(KmVirhe):
        km.lisaa(yhteys, matka(pvm=date(2025, 1, 1)))
    km.lisaa(yhteys, matka(pvm=date(2026, 1, 1)))
    assert len(km.listaa(yhteys, 2026)) == 1


def test_useampi_lukittu_vuosi(yhteys):
    a = km.lisaa(yhteys, matka(pvm=date(2024, 5, 5)))
    km.lisaa(yhteys, matka(pvm=date(2025, 5, 5)))
    tietokanta.lukitse_vuosi(yhteys, 2024)
    tietokanta.lukitse_vuosi(yhteys, 2025)
    with pytest.raises(KmVirhe):
        km.poista(yhteys, a)
    assert km.yhteenveto(yhteys, 2024).lukittu and km.yhteenveto(yhteys, 2025).lukittu
    assert not km.yhteenveto(yhteys, 2026).lukittu


def test_lukittu_vuosi_ei_estä_lukemista_ja_yhteenvetoa(yhteys, lukittu):
    vuosi = km.yhteenveto(yhteys, 2025)
    assert vuosi.km == D("182.0") and vuosi.korvaus == D("107.38")  # 182 × 0,59


@pytest.mark.parametrize("toiminto", ["muuta", "poista"])
def test_olematon_ajo_on_kmvirhe(yhteys, toiminto):
    with pytest.raises(KmVirhe) as virhe:
        if toiminto == "muuta":
            km.muuta(yhteys, 999, matka())
        else:
            km.poista(yhteys, 999)
    assert "matka" in virhe.value.virheet


def test_lukitun_vuoden_ajo_ei_vaikuta_tositteiden_lukitukseen(yhteys):
    """Lukitus on vuosikohtainen asetus: ajon lukitus ei saa luoda tai poistaa muuta dataa."""
    km.lisaa(yhteys, matka(pvm=date(2025, 3, 1)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    assert tietokanta.lukitut_vuodet(yhteys) == {2025}
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0


# =============================================================================================
# Ajon siirto vuodelta toiselle
# =============================================================================================


def test_ajon_siirto_vuodelta_toiselle(yhteys):
    ajo = km.lisaa(yhteys, matka(pvm=date(2025, 12, 31), km=D("100")))
    km.lisaa(yhteys, matka(pvm=date(2026, 1, 1), km=D("50")))
    assert km.yhteenveto(yhteys, 2025).km == D("100.0")
    km.muuta(yhteys, ajo, matka(pvm=date(2026, 1, 1), km=D("100")))
    assert km.yhteenveto(yhteys, 2025).km == D("0.0") and km.listaa(yhteys, 2025) == []
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.km == D("150.0") and len(vuosi.matkat) == 2
    assert km.vuodet(yhteys) == {2026}  # 2025 katoaa, kun siellä ei ole enää ajoja


def test_siirto_taaksepain_ja_mittarit_jaavat_vuodelleen(yhteys):
    km.tallenna_mittarilukemat(yhteys, 2026, 100, 900)
    ajo = km.lisaa(yhteys, matka(pvm=date(2026, 1, 3)))
    km.muuta(yhteys, ajo, matka(pvm=date(2025, 12, 30)))
    assert km.mittarilukemat(yhteys, 2026) == {"alku": 100, "loppu": 900}
    assert km.mittarilukemat(yhteys, 2025) == {"alku": None, "loppu": None}
    assert km.yhteenveto(yhteys, 2025).km == D("182.0")
    assert km.yhteenveto(yhteys, 2026).km == D("0.0")


def test_http_siirto_ohjaa_uuden_vuoden_nakymaan(yhteys, asiakas):
    ajo = km.lisaa(yhteys, matka(pvm=date(2025, 12, 31)))
    vastaus = asiakas.post(f"/km/{ajo}", data=lomake(pvm="2026-01-01"), follow_redirects=False)
    assert vastaus.status_code == 303
    assert vastaus.headers["location"] == "/km?vuosi=2026&ilmoitus=muutettu"
    assert "Tampere" in asiakas.get(vastaus.headers["location"]).text
    assert km.hae(yhteys, ajo).pvm == date(2026, 1, 1)


def test_siirto_tulevaisuuteen_hylataan(yhteys, asiakas):
    ajo = km.lisaa(yhteys, matka())
    huomenna = (date.today() + timedelta(days=1)).isoformat()
    ennen = km.hae(yhteys, ajo)
    assert asiakas.post(f"/km/{ajo}", data=lomake(pvm=huomenna)).status_code == 422
    assert km.hae(yhteys, ajo) == ennen


def test_siirto_pitaa_ajon_id_ja_luontiajan(yhteys):
    ajo = km.lisaa(yhteys, matka(pvm=date(2025, 5, 5)))
    luotu = yhteys.execute("SELECT luotu_aika FROM km_matkat WHERE id = ?", (ajo,)).fetchone()[0]
    km.muuta(yhteys, ajo, matka(pvm=date(2026, 5, 5)))
    rivi = yhteys.execute("SELECT id, luotu_aika FROM km_matkat").fetchall()
    assert [tuple(r) for r in rivi] == [(ajo, luotu)]


def test_listaus_jarjestys_samana_paivana_uusin_id_ensin(yhteys):
    a = km.lisaa(yhteys, matka(kohde="A"))
    b = km.lisaa(yhteys, matka(kohde="B"))
    c = km.lisaa(yhteys, matka(pvm=date(2026, 3, 11), kohde="C"))
    assert [m.id for m in km.listaa(yhteys, 2026)] == [c, b, a]


# =============================================================================================
# Vuosiparametri ja ajon tunniste
# =============================================================================================


@pytest.mark.parametrize(
    "vuosi",
    [
        "",
        "abc",
        "1999",
        "2101",
        "-2026",
        "2026.0",
        " 2026",
        "２０２６",
        "٢٠٢٦",
        "0",
        "2026%00",
        "99999",
    ],
)
def test_virheellinen_vuosiparametri_nayttaa_kuluvan_vuoden(asiakas, vuosi):
    vastaus = asiakas.get("/km", params={"vuosi": vuosi})
    assert vastaus.status_code == 200
    assert f'<a href="/km?vuosi={KULUVA}" aria-current="page">' in vastaus.text


@pytest.mark.parametrize("vuosi", ["2000", "2100", "02026", "2026"])
def test_kelvollinen_vuosiparametri_rajat(asiakas, vuosi):
    vastaus = asiakas.get("/km", params={"vuosi": vuosi})
    assert vastaus.status_code == 200
    assert f'<a href="/km?vuosi={int(vuosi)}" aria-current="page">' in vastaus.text


def test_hurja_vuosiparametri_ei_kaada_sivua(asiakas):
    assert asiakas.get("/km", params={"vuosi": "9" * 5000}).status_code == 200


def test_vuosivalinta_sisaltaa_kuluvan_edellisen_ja_valitun_vuoden(asiakas):
    sivu = asiakas.get("/km?vuosi=2010").text
    for v in (KULUVA, KULUVA - 1, 2010):
        assert f'href="/km?vuosi={v}"' in sivu


@pytest.mark.parametrize("tunniste", ["0", "-1", "999999", str(2**63), str(2**63 - 1), str(2**70)])
def test_olematon_ajon_tunniste_404(asiakas, tunniste):
    assert asiakas.get(f"/km/{tunniste}").status_code == 404
    assert asiakas.post(f"/km/{tunniste}", data=lomake()).status_code == 404
    assert asiakas.post(f"/km/{tunniste}/poista").status_code == 404


def test_ajon_tunniste_ei_numero_422(asiakas):
    for polku in ("/km/abc", "/km/1.5", "/km/mittarit"):
        assert asiakas.get(polku).status_code == 422
    assert asiakas.post("/km/abc/poista").status_code == 422


def test_poisto_kahdesti_ja_get_poistoon(yhteys, asiakas):
    ajo = km.lisaa(yhteys, matka())
    assert asiakas.get(f"/km/{ajo}/poista").status_code == 405
    assert km.hae(yhteys, ajo) is not None
    assert asiakas.post(f"/km/{ajo}/poista", follow_redirects=False).status_code == 303
    assert asiakas.post(f"/km/{ajo}/poista").status_code == 404


@pytest.mark.parametrize("pvm", ["0026-03-10", "1999-12-31", "0001-01-01"])
def test_liian_aikainen_paivamaara_hylataan(yhteys, asiakas, pvm):
    vastaus = asiakas.post("/km", data=lomake(pvm=pvm), follow_redirects=False)
    assert vastaus.status_code == 422
    assert km.vuodet(yhteys) == set()


def test_vuoden_2000_ja_2100_rajat_tallentuvat_ja_nakyvat(yhteys, asiakas):
    km.lisaa(yhteys, matka(pvm=date(2000, 1, 1), kohde="Alaraja"))
    assert "Alaraja" in asiakas.get("/km?vuosi=2000").text
    huomenna = date.today() + timedelta(days=1)
    with pytest.raises(KmVirhe):
        km.lisaa(yhteys, matka(pvm=huomenna))


# =============================================================================================
# XSS ja erikoismerkit
# =============================================================================================

HYOKKAYKSET = [
    ("<script>alert(1)</script>", "<script>alert(1)"),
    ('"><img src=x onerror=alert(1)>', "<img src=x"),
    ("' onfocus='alert(1)' x='", "' onfocus='alert(1)'"),
    ("</textarea><svg onload=alert(1)>", "<svg onload"),
    ("</datalist><b>lihava</b>", "<b>lihava</b>"),
]


@pytest.mark.parametrize(("hyokkays", "vaarallinen"), HYOKKAYKSET)
@pytest.mark.parametrize("kentta", ["lahto", "kohde", "tarkoitus", "ajoneuvo"])
def test_lomakkeen_tekstit_escapataan_kaikissa_nakymissa(
    yhteys, asiakas, kentta, hyokkays, vaarallinen
):
    vastaus = asiakas.post("/km", data=lomake(**{kentta: hyokkays}), follow_redirects=False)
    assert vastaus.status_code == 303
    (ajo,) = km.listaa(yhteys, 2026)
    assert (
        getattr(ajo, kentta) == hyokkays
    )  # tallennetaan sellaisenaan, escapataan vasta ulostulossa
    for polku in ("/km?vuosi=2026", f"/km/{ajo.id}", "/km?vuosi=2026&ilmoitus=lisatty"):
        sivu = asiakas.get(polku).text
        assert vaarallinen not in sivu, polku
        assert str(escape(hyokkays)) in sivu, polku


@pytest.mark.parametrize(("hyokkays", "vaarallinen"), HYOKKAYKSET)
def test_virhesivu_escapaa_takaisin_naytetyt_arvot(asiakas, hyokkays, vaarallinen):
    vastaus = asiakas.post(
        "/km", data=lomake(lahto=hyokkays, kohde=hyokkays, tarkoitus=hyokkays, km="x")
    )
    assert vastaus.status_code == 422
    assert vaarallinen not in vastaus.text and str(escape(hyokkays)) in vastaus.text


def test_muokkauksen_virhesivu_escapaa(yhteys, asiakas):
    ajo = km.lisaa(yhteys, matka())
    hyokkays = "<script>alert(1)</script>"
    vastaus = asiakas.post(f"/km/{ajo}", data=lomake(kohde=hyokkays, km=""))
    assert vastaus.status_code == 422
    assert "<script>alert(1)" not in vastaus.text and str(escape(hyokkays)) in vastaus.text


def test_kyselyparametrit_eivat_heijastu_sivulle(asiakas):
    sivu = asiakas.get(
        "/km", params={"vuosi": "<script>x</script>", "ilmoitus": "<script>y</script>"}
    )
    assert sivu.status_code == 200
    assert "<script>x" not in sivu.text and "<script>y" not in sivu.text
    assert "&lt;script&gt;" not in sivu.text  # ei myöskään escapattuna: arvoa ei näytetä lainkaan


def test_malliupotus_ei_suoriteta(yhteys, asiakas):
    asiakas.post("/km", data=lomake(tarkoitus="{{ 7*7 }} {% if 1 %}X{% endif %}"))
    sivu = asiakas.get("/km?vuosi=2026").text
    assert "{{ 7*7 }}" in sivu


def test_erikoismerkit_sailyvat_tallennuksessa(yhteys, asiakas):
    teksti = "Hämeenlinna – Ålesund & \"Öljy\" 'x' ✓ 日本"
    assert asiakas.post("/km", data=lomake(kohde=teksti), follow_redirects=False).status_code == 303
    assert km.listaa(yhteys, 2026)[0].kohde == teksti
    assert str(escape(teksti)) in asiakas.get("/km?vuosi=2026").text


def test_nul_merkki_tekstissa_ei_kaada(yhteys, asiakas):
    vastaus = asiakas.post("/km", data=lomake(kohde="Tampere\x00Oulu"), follow_redirects=False)
    assert vastaus.status_code in (303, 422)


# =============================================================================================
# Km-hinta puuttuu
# =============================================================================================


def test_hinta_puuttuu_vuodelta_ilman_aiempaa_asetusta(yhteys, asiakas):
    km.lisaa(yhteys, matka(pvm=date(2024, 6, 1), km=D("100")))
    vuosi = km.yhteenveto(yhteys, 2024)
    assert vuosi.km == D("100.0")
    assert vuosi.hinta is None and vuosi.korvaus is None and not vuosi.hinta_omalta_vuodelta
    sivu = asiakas.get("/km?vuosi=2024")
    assert sivu.status_code == 200
    assert "Vuodelle ei ole km-hintaa" in sivu.text


def test_hinta_puuttuu_kokonaan_asetuksista(yhteys):
    yhteys.execute("DELETE FROM asetukset WHERE avain = 'km_korvaus'")
    km.lisaa(yhteys, matka())
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.hinta is None and vuosi.korvaus is None
    assert vuosi.km == D("182.0")


def test_liikeosuus_toimii_vaikka_hintaa_ei_ole(yhteys):
    km.lisaa(yhteys, matka(pvm=date(2024, 6, 1), km=D("100")))
    km.tallenna_mittarilukemat(yhteys, 2024, 0, 400)
    vuosi = km.yhteenveto(yhteys, 2024)
    assert vuosi.korvaus is None and vuosi.liikeosuus == D("25.0")


def test_peritty_hinta_merkitaan_eika_ylikirjoita_omaa(yhteys, asiakas):
    assert km.yhteenveto(yhteys, 2025).hinta_omalta_vuodelta
    perittyna = km.yhteenveto(yhteys, 2030)
    assert perittyna.hinta == D("0.55") and not perittyna.hinta_omalta_vuodelta
    assert "hinta puuttuu, käytetty edellistä" in asiakas.get("/km?vuosi=2030").text
    assert "hinta puuttuu, käytetty edellistä" not in asiakas.get("/km?vuosi=2026").text
    # Myöhemmän vuoden hintaa ei käytetä aiemmalle vuodelle.
    assert km.yhteenveto(yhteys, 2024).hinta is None


def test_vuoden_oma_hinta_voittaa_perityn(yhteys):
    aseta_hinta(yhteys, 2027, "0.60")
    assert km.yhteenveto(yhteys, 2027).hinta == D("0.60")
    assert km.yhteenveto(yhteys, 2026).hinta == D("0.55")
    assert km.yhteenveto(yhteys, 2028).hinta == D("0.60")


# =============================================================================================
# Ajot eivät ole tositteita
# =============================================================================================


def test_ajot_eivat_vaikuta_tositteiden_yhteenvetoon_tai_numerointiin(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    ennen = tositteet.yhteenveto(yhteys, 2026)
    tositteet_ennen = yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0]
    for _ in range(5):
        km.lisaa(yhteys, matka(km=D("500")))
    km.tallenna_mittarilukemat(yhteys, 2026, 0, 10_000)
    assert tositteet.yhteenveto(yhteys, 2026) == ennen
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == tositteet_ennen
    seuraava = tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    assert tositteet.hae(yhteys, seuraava).numero == "2026-002"


def test_http_ajon_lisays_ei_luo_tositetta(yhteys, asiakas):
    asiakas.post("/km", data=lomake())
    assert yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0] == 0
    assert len(km.listaa(yhteys, 2026)) == 1


# =============================================================================================
# Syötteen kentät ja rajat
# =============================================================================================


@pytest.mark.parametrize(("pituus", "ok"), [(200, True), (201, False)])
@pytest.mark.parametrize("kentta", ["lahto", "kohde", "tarkoitus", "ajoneuvo"])
def test_tekstikentan_pituusraja(yhteys, kentta, pituus, ok):
    ajo = matka(**{kentta: "ä" * pituus})
    if ok:
        km.lisaa(yhteys, ajo)
    else:
        with pytest.raises(KmVirhe) as virhe:
            km.lisaa(yhteys, ajo)
        assert kentta in virhe.value.virheet


@pytest.mark.parametrize(
    ("kilometrit", "ok"), [("0.1", True), ("3000", True), ("3000.1", False), ("0", False)]
)
def test_kilometrien_rajat_tarkasti(yhteys, kilometrit, ok):
    if ok:
        km.lisaa(yhteys, matka(km=D(kilometrit)))
    else:
        with pytest.raises(KmVirhe):
            km.lisaa(yhteys, matka(km=D(kilometrit)))


def test_tanaan_sallitaan_huomenna_ei(yhteys, asiakas):
    km.lisaa(yhteys, matka(pvm=date.today()))
    huomenna = (date.today() + timedelta(days=1)).isoformat()
    assert asiakas.post("/km", data=lomake(pvm=huomenna)).status_code == 422


@pytest.mark.parametrize(
    ("aika", "ok"),
    [
        ("00:00", True),
        ("23:59", True),
        ("08:30", True),
        ("24:00", False),
        ("8:30", False),
        ("08:60", False),
        ("08.30", False),
        ("0830", False),
        ("08:30:00", False),
        ("ab:cd", False),
    ],
)
def test_kellonajan_muoto(aika, ok):
    tulos, virheet = km.lue_lomake(lomake(lahto_aika=aika))
    assert ("lahto_aika" not in virheet) is ok


@pytest.mark.parametrize("arvo", ["0", "false"])
def test_meno_paluu_nolla_ei_ole_totta(arvo):
    tulos, _ = km.lue_lomake(lomake(meno_paluu=arvo))
    assert not tulos.meno_paluu and tulos.km == D("182.0")


def test_tyhja_lomake_postilla_antaa_422_eika_500(asiakas):
    vastaus = asiakas.post("/km", data={})
    assert vastaus.status_code == 422
    for viesti in ("Valitse päivämäärä.", "Kirjoita, mistä lähdit.", "Kirjoita kilometrit."):
        assert viesti in vastaus.text


def test_valilyonnit_trimmataan_ja_tyhja_valilyonneilla_hylataan(yhteys):
    tulos, virheet = km.lue_lomake(lomake(lahto="  Espoo  ", kohde="   "))
    assert tulos is None and "kohde" in virheet and "lahto" not in virheet
    tulos, _ = km.lue_lomake(lomake(lahto="  Espoo  "))
    assert tulos.lahto == "Espoo"


def test_ajoneuvot_ehdotukset_eivat_sisalla_tyhjia_eivatka_duplikaatteja(yhteys):
    km.lisaa(yhteys, matka(ajoneuvo=""))
    km.lisaa(yhteys, matka(ajoneuvo="Oma auto"))
    km.lisaa(yhteys, matka(ajoneuvo="Oma auto"))
    km.lisaa(yhteys, matka(ajoneuvo="Toinen"))
    assert sorted(km.ajoneuvot(yhteys)) == ["Oma auto", "Toinen"]


@pytest.mark.parametrize(
    ("maara", "odotettu"),
    [
        (D("0"), "0\xa0km"),
        (D("182.0"), "182\xa0km"),
        (D("1204.5"), "1\xa0204,5\xa0km"),
        (D("1000000.0"), "1\xa0000\xa0000\xa0km"),
        (5, "5\xa0km"),
        (D("0.1"), "0,1\xa0km"),
    ],
)
def test_muotoile_km(maara, odotettu):
    assert km.muotoile_km(maara) == odotettu


# =============================================================================================
# Tuplakirjauksen varoitus, ehdotettu alkulukema, yli puolet / ristiriita
# =============================================================================================


def test_tuplavaroitus_samana_paivana_samaan_kohteeseen_isoilla_kirjaimilla_ei_eroa(
    yhteys, asiakas
):
    km.lisaa(yhteys, matka(kohde="Tampere"))
    for kohde in ("tampere", "TAMPERE", "  Tampere  "):
        vastaus = asiakas.post("/km", data=lomake(kohde=kohde), follow_redirects=False)
        assert vastaus.status_code == 422 and "Tallenna silti" in vastaus.text
    assert len(km.listaa(yhteys, 2026)) == 1


@pytest.mark.parametrize(
    "muutos", [{"pvm": "2026-03-11"}, {"kohde": "Turku"}, {"pvm": "2025-03-10"}]
)
def test_ei_tuplavaroitusta_kun_paiva_tai_kohde_eroaa(yhteys, asiakas, muutos):
    km.lisaa(yhteys, matka())
    vastaus = asiakas.post("/km", data=lomake(**muutos), follow_redirects=False)
    assert vastaus.status_code == 303
    assert len(km.listaa(yhteys, int(lomake(**muutos)["pvm"][:4]))) >= 1


def test_tuplavaroitus_ei_tallenna_mitaan_ja_silti_tallentaa_tasan_yhden(yhteys, asiakas):
    km.lisaa(yhteys, matka())
    asiakas.post("/km", data=lomake())
    assert len(km.listaa(yhteys, 2026)) == 1
    asiakas.post("/km", data=lomake(tallenna_silti="1"), follow_redirects=False)
    assert len(km.listaa(yhteys, 2026)) == 2
    # Silti-tallennus ei ole pysyvä lupa: seuraava lähetys ilman valintaa varoittaa taas.
    assert asiakas.post("/km", data=lomake()).status_code == 422
    assert len(km.listaa(yhteys, 2026)) == 2


def test_tuplavaroitus_ei_ohita_muita_virheita(yhteys, asiakas):
    km.lisaa(yhteys, matka())
    vastaus = asiakas.post("/km", data=lomake(km="x", tallenna_silti="1"))
    assert vastaus.status_code == 422 and "Ajoa ei tallennettu" in vastaus.text
    assert len(km.listaa(yhteys, 2026)) == 1


def test_tallenna_silti_ei_ohita_lukittua_vuotta(yhteys, asiakas):
    km.lisaa(yhteys, matka(pvm=date(2025, 3, 10)))
    tietokanta.lukitse_vuosi(yhteys, 2025)
    vastaus = asiakas.post("/km", data=lomake(pvm="2025-03-10", tallenna_silti="1"))
    assert vastaus.status_code == 422 and "on lukittu" in vastaus.text
    assert len(km.listaa(yhteys, 2025)) == 1


def test_muokkaus_toisen_ajon_paivalle_ja_kohteelle_varoittaa(yhteys, asiakas):
    km.lisaa(yhteys, matka(kohde="Tampere"))
    toinen = km.lisaa(yhteys, matka(pvm=date(2026, 3, 11), kohde="Tampere"))
    vastaus = asiakas.post(f"/km/{toinen}", data=lomake(pvm="2026-03-10"))
    assert vastaus.status_code == 422 and "Tallenna silti" in vastaus.text
    assert km.hae(yhteys, toinen).pvm == date(2026, 3, 11)
    silti = asiakas.post(
        f"/km/{toinen}", data=lomake(pvm="2026-03-10", tallenna_silti="1"), follow_redirects=False
    )
    assert silti.status_code == 303 and km.hae(yhteys, toinen).pvm == date(2026, 3, 10)


def test_muokkaus_ei_varoita_omasta_rivistaan_vaikka_mikaan_ei_muutu(yhteys, asiakas):
    ajo = km.lisaa(yhteys, matka())
    vastaus = asiakas.post(f"/km/{ajo}", data=lomake(), follow_redirects=False)
    assert vastaus.status_code == 303


def test_tuplavaroituksessa_nakyva_edellinen_ajo_escapataan(yhteys, asiakas):
    hyokkays = "<script>alert(1)</script>"
    km.lisaa(yhteys, matka(kohde=hyokkays))
    vastaus = asiakas.post("/km", data=lomake(kohde=hyokkays))
    assert vastaus.status_code == 422 and "Tallenna silti" in vastaus.text
    assert "<script>alert(1)" not in vastaus.text and str(escape(hyokkays)) in vastaus.text


def test_kaksoiskappaleet_vain_saman_vuoden_ajoista_ja_ilman_mittareita_ei_paallekkaisyytta(
    yhteys,
):
    km.lisaa(yhteys, matka(pvm=date(2025, 12, 31), kohde="Tampere"))
    uusi = matka(pvm=date(2026, 1, 1), kohde="Tampere")
    assert km.kaksoiskappaleet(yhteys, uusi) == []
    km.lisaa(
        yhteys, matka(pvm=date(2026, 1, 1), kohde="Turku", mittari_alku=100, mittari_loppu=200)
    )
    # Mittarilukemat vain toisella: ei päällekkäisyyttä.
    assert km.kaksoiskappaleet(yhteys, matka(pvm=date(2026, 1, 2), kohde="Lahti")) == []


@pytest.mark.parametrize(
    ("alku", "loppu", "paallekkain"),
    [
        (50, 100, False),  # päättyy täsmälleen toisen alkuun
        (200, 250, False),  # alkaa täsmälleen toisen lopusta
        (50, 101, True),
        (199, 250, True),
        (120, 180, True),  # sisäkkäin
        (50, 250, True),  # ympäröi
        (100, 200, True),  # sama väli
    ],
)
def test_mittarivalien_paallekkaisyys_rajoilla(yhteys, alku, loppu, paallekkain):
    km.lisaa(yhteys, matka(kohde="A", mittari_alku=100, mittari_loppu=200))
    uusi = matka(pvm=date(2026, 3, 11), kohde="B", mittari_alku=alku, mittari_loppu=loppu)
    assert bool(km.kaksoiskappaleet(yhteys, uusi)) is paallekkain


def test_ehdotettu_alkulukema_nakyy_mutta_ei_tallennu_itsestaan(yhteys, asiakas):
    km.tallenna_mittarilukemat(yhteys, 2025, 30000, 41250)
    sivu = asiakas.get("/km?vuosi=2026").text
    assert re.search(r'name="alku" value="41\s250"', sivu)
    assert km.mittarilukemat(yhteys, 2026) == {"alku": None, "loppu": None}
    assert km.ehdotettu_alkulukema(yhteys, 2026) == 41250
    assert km.ehdotettu_alkulukema(yhteys, 2025) is None


def test_oma_alkulukema_voittaa_ehdotuksen_myos_kun_se_on_nolla(yhteys, asiakas):
    km.tallenna_mittarilukemat(yhteys, 2025, 30000, 41250)
    km.tallenna_mittarilukemat(yhteys, 2026, 0, 500)
    sivu = asiakas.get("/km?vuosi=2026").text
    assert 'name="alku" value="0"' in sivu and "41" not in re.search(
        r'name="alku" value="([^"]*)"', sivu
    ).group(1)


def test_ehdotettu_alkulukema_ei_ketjuta_usean_vuoden_yli(yhteys, asiakas):
    km.tallenna_mittarilukemat(yhteys, 2024, 1000, 2000)  # 2025 puuttuu
    assert km.ehdotettu_alkulukema(yhteys, 2026) is None
    assert re.search(r'name="alku" value=""', asiakas.get("/km?vuosi=2026").text)


def test_nayttomuotoiset_mittarilukemat_menevat_takaisin_tallennukseen(yhteys, asiakas):
    km.tallenna_mittarilukemat(yhteys, 2026, 9_999_999, 10_000_000)
    sivu = asiakas.get("/km?vuosi=2026").text
    alku = re.search(r'name="alku" value="([^"]*)"', sivu).group(1)
    loppu = re.search(r'name="loppu" value="([^"]*)"', sivu).group(1)
    assert km.lue_mittari(alku) == 9_999_999 and km.lue_mittari(loppu) == 10_000_000
    vastaus = asiakas.post(
        "/km/mittarit/2026", data={"alku": alku, "loppu": loppu}, follow_redirects=False
    )
    assert vastaus.status_code == 303
    assert km.mittarilukemat(yhteys, 2026) == {"alku": 9_999_999, "loppu": 10_000_000}


@pytest.mark.parametrize(
    ("kilometrit", "auton", "yli_puolet", "ristiriidassa"),
    [
        ("500", 1000, False, False),  # tasan 50 %
        ("500.1", 1000, True, False),
        ("1000", 1000, True, False),  # 100 %
        ("1000.1", 1000, True, True),
        ("1", 0, False, False),  # auton_km nolla
        ("1", -5, False, False),  # negatiivinen
    ],
)
def test_yli_puolet_ja_mittarit_ristiriidassa_rajat(kilometrit, auton, yli_puolet, ristiriidassa):
    vuosi = _vuosi(km=D(kilometrit), mittari_alku=100, mittari_loppu=100 + auton)
    assert vuosi.yli_puolet is yli_puolet
    assert vuosi.mittarit_ristiriidassa is ristiriidassa


def test_yli_puolet_ja_ristiriita_false_kun_mittareita_ei_ole():
    vuosi = _vuosi(km=D("1000"))
    assert vuosi.yli_puolet is False and vuosi.mittarit_ristiriidassa is False


def test_yli_puolet_vertaa_pyoristamatta_vaikka_prosentti_nayttaa_viisikymmenta(yhteys, asiakas):
    km.lisaa(yhteys, matka(km=D("500.1")))
    km.tallenna_mittarilukemat(yhteys, 2026, 0, 1000)
    vuosi = km.yhteenveto(yhteys, 2026)
    assert vuosi.liikeosuus == D("50.0") and vuosi.yli_puolet
    assert "Liikeajoja on yli puolet auton ajoista" in asiakas.get("/km?vuosi=2026").text


def test_sivulla_ristiriita_korvaa_yli_puolet_varoituksen(yhteys, asiakas):
    km.lisaa(yhteys, matka(km=D("500")))
    km.tallenna_mittarilukemat(yhteys, 2026, 0, 400)
    sivu = asiakas.get("/km?vuosi=2026").text
    assert "enemmän kuin auto on mittarilukemien mukaan" in sivu
    assert "Liikeajoja on yli puolet auton ajoista" not in sivu
