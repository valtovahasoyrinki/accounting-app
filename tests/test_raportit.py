"""Vaihe 5: ALV-ilmoituksen ja veroilmoituksen luvut maksuperusteella."""

from datetime import date
from decimal import Decimal

import pytest

from app import km, raportit, tietokanta, tositteet
from app.alv import laske_rivi
from app.raportit import Kausi
from tests.apu import myynti, osto

D = Decimal


@pytest.mark.parametrize(
    ("kausi", "alku", "loppu", "erapaiva", "nimi"),
    [
        (Kausi(2026, 1), date(2026, 1, 1), date(2026, 1, 31), date(2026, 3, 12), "tammikuu 2026"),
        (Kausi(2026, 2), date(2026, 2, 1), date(2026, 2, 28), date(2026, 4, 13), "helmikuu 2026"),
        (
            Kausi(2026, 11),
            date(2026, 11, 1),
            date(2026, 11, 30),
            date(2027, 1, 12),
            "marraskuu 2026",
        ),
        (
            Kausi(2026, 12),
            date(2026, 12, 1),
            date(2026, 12, 31),
            date(2027, 2, 12),
            "joulukuu 2026",
        ),
        (Kausi(2027), date(2027, 1, 1), date(2027, 12, 31), date(2028, 2, 29), "vuosi 2027"),
        (Kausi(2028, 2), date(2028, 2, 1), date(2028, 2, 29), date(2028, 4, 12), "helmikuu 2028"),
    ],
)
def test_kausi(kausi, alku, loppu, erapaiva, nimi):
    assert (kausi.alku, kausi.loppu, kausi.erapaiva, kausi.nimi) == (alku, loppu, erapaiva, nimi)


def test_verokausi_asetuksista(yhteys):
    assert raportit.verokausi(yhteys, 2026) == "kuukausi"
    assert raportit.verokausi(yhteys, 2027) == "vuosi"
    assert raportit.verokausi(yhteys, 2030) == "vuosi"
    assert raportit.verokausi(yhteys, 2020) == "vuosi"  # ei asetusta: vuosi
    assert raportit.oletuskausi(yhteys, 2027) == Kausi(2027)
    assert raportit.oletuskausi(yhteys, 2026).kuukausi is not None


def test_alv_kuukausi_maksupaivan_mukaan(yhteys):
    # Myynti 3/2026, maksettu 4/2026 → huhtikuun ALV:hen.
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(pvm=date(2026, 3, 30), maksupvm=date(2026, 4, 2))
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, 4, 5)))  # 45,90, ALV 9,33
    maaliskuu = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    huhtikuu = raportit.alv_raportti(yhteys, Kausi(2026, 4))
    assert maaliskuu.myynnin_vero_yhteensa == 0
    assert huhtikuu.myynnin_vero == {D("25.5"): D("255.00")}
    assert huhtikuu.myynnin_veroton == {D("25.5"): D("1000.00")}
    assert huhtikuu.vahennettava_vero == D("9.33")
    assert huhtikuu.maksettava == D("245.67")
    assert huhtikuu.tositteita == 2


def test_alv_vuosi_on_kuukausien_summa(yhteys):
    for kk in (1, 5, 9):
        tositteet.tallenna_hyvaksyttyna(yhteys, myynti(pvm=date(2026, kk, 1), maksupvm=None))
        tosite_id = tositteet.listaa(yhteys)[0].id
        tositteet.merkitse_maksetuksi(yhteys, tosite_id, date(2026, kk, 10))
        tositteet.tallenna_hyvaksyttyna(yhteys, osto(pvm=date(2026, kk, 3), summa="12.40"))
    vuosi = raportit.alv_raportti(yhteys, Kausi(2026))
    kuukaudet = [raportit.alv_raportti(yhteys, Kausi(2026, kk)) for kk in range(1, 13)]
    assert vuosi.maksettava == sum((k.maksettava for k in kuukaudet), D(0))
    assert vuosi.vahennettava_vero == sum((k.vahennettava_vero for k in kuukaudet), D(0))


def test_alv_kannat_erikseen_ja_nollakanta(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(
            rivit=[
                laske_rivi("Työ", D("1255.00"), D("25.5")),
                laske_rivi("Kirja", D("113.50"), D("13.5")),
                laske_rivi("Lehti", D("110.00"), D("10")),
                laske_rivi("Nollaverokannan myynti", D("300.00"), D("0")),
            ]
        ),
    )
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert list(raportti.myynnin_vero) == [D("25.5"), D("13.5"), D("10")]
    assert raportti.myynnin_vero[D("13.5")] == D("13.50")
    assert raportti.nollaverokannan_liikevaihto == D("300.00")


def test_alv_ei_sisalla_maksamattomia_mitatoityja_eika_muita(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(maksupvm=None))
    mitatoity = tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    tositteet.mitatoi(yhteys, mitatoity, "Virhe")
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(
            tyyppi="muu",
            kululaji="Oma raha yritykseen",
            rivit=[laske_rivi("", D("500"), D("0"))],
            pvm=date(2026, 3, 10),
        ),
    )
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert raportti.myynnin_vero_yhteensa == 0 and raportti.vahennettava_vero == 0
    assert raportti.maksamattomia == 1


def test_alv_vahennys_rajoitukset(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, osto(kululaji="Edustuskulut", rivit=[laske_rivi("", D("86.40"), D("13.5"))])
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(kululaji="Puhelin ja ohjelmistot", rivit=[laske_rivi("", D("29.90"), D("25.5"), 50)]),
    )
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    # Edustus: ei vähennystä. Puhelin 50 %: 6,08 × 50 % = 3,04.
    assert raportti.vahennettava_vero == D("3.04")


def test_hyvityslasku_pienentaa_myynnin_veroa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(laskunumero="3001"))
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(summa="-255.00", laskunumero="3002", hyvitettava_laskunumero="3001"),
    )
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert raportti.myynnin_vero == {D("25.5"): D("203.19")}


def test_veroilmoitus_kohdat(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())  # veroton 1000
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(kululaji="Muut tulot", rivit=[laske_rivi("", D("50"), D("0"))])
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())  # Aine- ja tarvikeostot 36,57
    tositteet.tallenna_hyvaksyttyna(
        yhteys, osto(kululaji="Vuokrat", rivit=[laske_rivi("", D("125.50"), D("25.5"))])
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys, osto(kululaji="Edustuskulut", rivit=[laske_rivi("", D("86.40"), D("13.5"))])
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(kululaji="Puhelin ja ohjelmistot", rivit=[laske_rivi("", D("29.90"), D("25.5"), 50)]),
    )
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    assert ilmoitus.tuotot == {"Liikevaihto": D("1000.00"), "Muut tuotot": D("50.00")}
    assert ilmoitus.kulut["Ostot"] == D("36.57")
    assert ilmoitus.kulut["Vuokrakulut"] == D("100.00")
    assert ilmoitus.kulut["Edustuskulut"] == D("86.40")  # kokonaismäärä ALV:n kanssa
    assert ilmoitus.kulut["Muut vähennyskelpoiset kulut"] == D("11.91")  # 14,95 − 3,04
    assert ilmoitus.tulos == ilmoitus.tuotot_yhteensa - ilmoitus.kulut_yhteensa


def test_veroilmoitus_maksuperusteella(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys, myynti(pvm=date(2025, 12, 20), maksupvm=date(2026, 1, 5))
    )
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti(pvm=date(2026, 10, 20), maksupvm=None))
    assert raportit.veroilmoitus(yhteys, 2025).tuotot["Liikevaihto"] == 0
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    assert ilmoitus.tuotot["Liikevaihto"] == D("1000.00")
    assert ilmoitus.maksamattomia == 1


def test_auto_ja_lisavahennys(yhteys):
    km.lisaa(yhteys, km.Matka(date(2026, 3, 1), "Espoo", "Tampere", D("364"), "Asiakas"))
    km.tallenna_mittarilukemat(yhteys, 2026, 40000, 52000)
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        osto(
            kululaji="Henkilöauton kulut", rivit=[laske_rivi("Polttoaine", D("62.40"), D("25.5"))]
        ),
    )
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    assert ilmoitus.auton_km == 12000 and ilmoitus.liikeajojen_km == D("364.0")
    assert ilmoitus.autokulut == D("62.40")  # ALV ei vähennettävissä, kulu verollisena
    assert ilmoitus.lisavahennys_enintaan == D("137.80")  # 364 × 0,55 − 62,40


def test_itse_lisatty_kululaji_varoitetaan(yhteys):
    lajit = tietokanta.kululajit(yhteys) + [
        {"nimi": "Lehtitilaukset", "tyyppi": "meno", "alv_vahennys": True}
    ]
    import json

    yhteys.execute(
        "UPDATE asetukset SET arvo = ? WHERE avain = 'kululajit' AND vuosi = 0",
        (json.dumps(lajit, ensure_ascii=False),),
    )
    tositteet.tallenna_hyvaksyttyna(
        yhteys, osto(kululaji="Lehtitilaukset", rivit=[laske_rivi("", D("11.00"), D("10"))])
    )
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    assert ilmoitus.tuntemattomat_lajit == ["Lehtitilaukset"]
    assert ilmoitus.kulut["Muut vähennyskelpoiset kulut"] == D("10.00")


def test_kaikilla_oletuslajeilla_on_kohta():
    lajit = [k["nimi"] for k in tietokanta.OLETUSKULULAJIT if k["tyyppi"] != "muu"]
    assert sorted(lajit) == sorted(raportit.KOHDAT)


# --- Sivut -------------------------------------------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture
def asiakas(testitietokanta):
    return TestClient(app)


def test_raporttisivu_kuukausi(asiakas, yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=3").text
    assert "ALV-ilmoitus: maaliskuu 2026" in sivu
    assert "Vero kotimaan myynneistä" in sivu and "255,00" in sivu
    assert "Määräpäivä ti 12.5.2026" in sivu
    assert "koko vuosi" in sivu
    assert 'href="/raportit" aria-current="page"' in sivu


def test_raporttisivu_vuosi_ja_kausiparametri(asiakas):
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=vuosi").text
    assert "ALV yhteensä 2026" in sivu and "Määräpäivä" not in sivu
    # Vuosi-ilmoittajalla ei kuukausivalintaa, kuukausiparametri ohitetaan.
    sivu = asiakas.get("/raportit?vuosi=2027&kausi=3").text
    assert "ALV-ilmoitus: vuosi 2027" in sivu and "koko vuosi" not in sivu


@pytest.mark.parametrize("kausi", ["13", "0", "abc", "-1", "9" * 5000])
def test_virheellinen_kausi(asiakas, kausi):
    assert asiakas.get(f"/raportit?vuosi=2026&kausi={kausi}").status_code == 200


def test_palautettava_vero(asiakas, yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    sivu = asiakas.get("/raportit?vuosi=2026&kausi=3").text
    assert "Palautukseen oikeuttava vero" in sivu


def test_excel_lataus(asiakas, yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    vastaus = asiakas.get("/raportit/2026/excel")
    assert vastaus.status_code == 200
    assert vastaus.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml"
    )
    assert 'filename="kirjanpito-2026_ladattu-' in vastaus.headers["content-disposition"]
    assert vastaus.content[:2] == b"PK"  # xlsx on zip
    assert asiakas.get("/raportit/1999/excel").status_code == 404


def test_muiden_tulojen_nollarivit_eivat_ole_liikevaihtoa(yhteys):
    tositteet.tallenna_hyvaksyttyna(
        yhteys,
        myynti(kululaji="Muut tulot", rivit=[laske_rivi("Korko", D("12.00"), D("0"))]),
    )
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert raportti.nollaverokannan_liikevaihto == 0
    assert raportti.alvin_ulkopuolella == D("12.00")


def test_tuntematon_kululaji_ei_kaada(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, osto())
    # Esim. tuonnista tullut laji, jota ei ole asetuksissa (liipaisin ohitetaan testissä).
    yhteys.execute("DROP TRIGGER tosite_lukittu")
    yhteys.execute("UPDATE tositteet SET kululaji = 'Poistettu laji'")
    raportit.alv_raportti(yhteys, Kausi(2026, 3))
    ilmoitus = raportit.veroilmoitus(yhteys, 2026)
    assert ilmoitus.tuntemattomat_lajit == ["Poistettu laji"]
    assert ilmoitus.kulut["Muut vähennyskelpoiset kulut"] == D("45.90")  # ei ALV-vähennystä


# --- Jo ilmoitettu kausi ja seuraava ilmoitus (käyttötestin löydökset) ------------------


def test_maaraapaiva_siirtyy_viikonlopun_yli():
    assert Kausi(2026, 10).erapaiva == date(2026, 12, 14)  # 12.12. on lauantai
    assert Kausi(2026, 2).erapaiva == date(2026, 4, 13)  # 12.4. on sunnuntai


@pytest.mark.alv_kausi
def test_maksu_jo_ilmoitetulle_kaudelle_vaatii_vahvistuksen(asiakas, yhteys):
    tosite_id = tositteet.tallenna_hyvaksyttyna(yhteys, osto(maksupvm=None))
    vastaus = asiakas.post(f"/tositteet/{tosite_id}/maksettu", data={"maksupvm": "2026-03-20"})
    assert vastaus.status_code == 422
    assert "ilmoitus on jo annettu" in vastaus.text and "Merkitse maksetuksi silti" in vastaus.text
    assert tositteet.hae(yhteys, tosite_id).maksupvm is None
    vastaus = asiakas.post(
        f"/tositteet/{tosite_id}/maksettu",
        data={"maksupvm": "2026-03-20", "merkitse_silti": "1"},
        follow_redirects=False,
    )
    assert vastaus.status_code == 303
    assert tositteet.hae(yhteys, tosite_id).maksupvm == date(2026, 3, 20)


@pytest.mark.alv_kausi
def test_ilmoitettu_kausi_huomautuksena(yhteys):
    viestit = tositteet.huomautukset(osto(maksupvm=date(2026, 3, 10)), yhteys)
    assert any("maaliskuu 2026" in v for v in viestit)
    assert raportit.ilmoitettu_kausi(yhteys, date.today()) is None


def test_seuraava_ilmoitus(yhteys):
    # 2026 kuukausittain: 3.11. seuraava on syyskuu (12.11.), 20.11. lokakuu (14.12.).
    assert raportit.seuraava_ilmoitus(yhteys, date(2026, 11, 3)) == Kausi(2026, 9)
    assert raportit.seuraava_ilmoitus(yhteys, date(2026, 11, 20)) == Kausi(2026, 10)
    # Tammikuussa 2027: joulukuu 2026 (12.2.2027). Maaliskuussa 2028: vuosi 2027 eräpäivä 29.2.
    assert raportit.seuraava_ilmoitus(yhteys, date(2027, 1, 20)) == Kausi(2026, 12)
    assert raportit.seuraava_ilmoitus(yhteys, date(2028, 2, 1)) == Kausi(2027)


def test_kauden_tositteet_raportissa(yhteys):
    tositteet.tallenna_hyvaksyttyna(yhteys, myynti())
    raportti = raportit.alv_raportti(yhteys, Kausi(2026, 3))
    assert [t.laskunumero for t in raportti.tositteet] == [raportti.tositteet[0].laskunumero]
