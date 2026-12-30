"""Varmuuskopio (vaihe 7): tietokanta, Arkisto, vienti ja Saapuneet pilvikansioon päivämäärällä.

Valton päätökset 26.10.2026: kopio otetaan vain napista tai komennolla, kaikki kopiot
säilytetään (sovellus ei poista mitään), kohde on iCloud Drive, ja palautukselle on komento.

Kopio kirjoitetaan ensin kansioon ".kesken-…", tarkistetaan ja nimetään vasta sitten
lopulliseksi. Keskeneräinen tai epäonnistunut kopio ei siis näy valmiina kopiona.
"""

import hashlib
import json
import shutil
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.asetukset import (
    arkisto_polku,
    saapuneet_polku,
    tietokanta_polku,
    varmuuskopio_polku,
    vienti_polku,
)

SISALTO = "sisalto.json"
TIETOKANTA = "kirjanpito.db"
# Saapuneet (hyväksymättömät kuitit) on iCloudissa, joka on synkronointi eikä varmuuskopio
# (Valto 26.10.2026). Palautus ei koske Saapuneisiin: ne palautetaan tarvittaessa käsin.
KANSIOT = {"Arkisto": arkisto_polku, "vienti": vienti_polku, "Saapuneet": saapuneet_polku}
MUOTO = "%Y-%m-%d_%H%M%S"
MUISTUTUS_PAIVAA = 7  # etusivu muistuttaa, jos viimeisimmästä kopiosta on tätä kauemmin
LUKKO_SEKUNTIA = 30  # näin kauan odotetaan, jos tietokanta on lukittu (esim. kirjoitus kesken)


class VarmuuskopioVirhe(Exception):
    """Kopiota ei voitu ottaa, tarkistaa tai palauttaa. Viesti on Valtolle."""


@dataclass(frozen=True)
class Kopio:
    kansio: Path
    aika: datetime
    tiedostoja: int
    tositteita: int
    kansiot: tuple[tuple[str, int], ...] = ()  # (Arkisto, tiedostoja), (vienti, tiedostoja)
    koko: int = 0  # tavua

    @property
    def nimi(self) -> str:
        return self.kansio.name


def _kansiot(tiedostot: dict) -> tuple[tuple[str, int], ...]:
    """Kopioidut kansiot ja niiden tiedostomäärät sisältöluettelosta."""
    return tuple(
        (nimi, n)
        for nimi in KANSIOT
        if (n := sum(1 for p in tiedostot if isinstance(p, str) and p.startswith(f"{nimi}/")))
    )


def _tiiviste(polku: Path) -> str:
    h = hashlib.sha256()
    with polku.open("rb") as f:
        for pala in iter(lambda: f.read(1 << 20), b""):
            h.update(pala)
    return h.hexdigest()


def _tiedostot(juuri: Path) -> dict[str, dict]:
    """Kansion tiedostot suhteellisina polkuina: koko ja tiiviste. Kopion oma
    sisältöluettelo (juuressa) ei ole mukana; samanniminen tiedosto alikansiossa on."""
    return {
        p.relative_to(juuri).as_posix(): {"koko": p.stat().st_size, "sha256": _tiiviste(p)}
        for p in sorted(juuri.rglob("*"))
        if p.is_file() and p != juuri / SISALTO and not _jarjestelman(p)
    }


def _jarjestelman(polku: Path) -> bool:
    """Finderin ja iCloudin omat tiedostot eivät ole kirjanpitoaineistoa."""
    return polku.name == ".DS_Store" or polku.name.endswith(".icloud")


def _kopioi_tietokanta(kohde: Path) -> int:
    """SQLiten oma varmuuskopiointi: eheä kopio, vaikka sovellus olisi käynnissä."""
    lahde = tietokanta_polku()
    if not lahde.exists():
        raise VarmuuskopioVirhe(f"Tietokantaa ei löydy: {lahde}")
    takaraja = time.monotonic() + LUKKO_SEKUNTIA

    def edistyminen(_tila, _jaljella, _yhteensa):
        # Lukittu tietokanta: SQLite yrittäisi muuten uudelleen loputtomiin.
        if time.monotonic() > takaraja:
            raise VarmuuskopioVirhe(
                "Tietokanta on lukittu (jokin tallennus on kesken). Yritä hetken päästä uudelleen."
            )

    # timeout=0: lukittuna askel palaa heti, ja odotuksen pituuden ratkaisee takaraja.
    alkuperainen = sqlite3.connect(f"file:{lahde}?mode=ro", uri=True, timeout=0)
    kopio = sqlite3.connect(kohde)
    try:
        # Koko kanta yhdellä askeleella: osissa kopioitaessa jokainen toisen yhteyden
        # kirjoitus aloittaisi kopion alusta. Lukittuna askelta yritetään uudelleen.
        alkuperainen.backup(kopio, pages=-1, progress=edistyminen, sleep=0.05)
        if kopio.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise VarmuuskopioVirhe("Tietokannan kopio ei läpäissyt eheystarkistusta.")
        return kopio.execute("SELECT COUNT(*) FROM tositteet").fetchone()[0]
    except sqlite3.Error as e:
        raise VarmuuskopioVirhe(
            f"Tietokantaa ei voitu kopioida ({type(e).__name__}). Tietokanta voi olla vioittunut."
        ) from e
    finally:
        kopio.close()
        alkuperainen.close()


def ota() -> Kopio:
    """Ottaa varmuuskopion ja tarkistaa sen. Palauttaa valmiin kopion tiedot."""
    juuri = varmuuskopio_polku()
    aika = datetime.now().replace(microsecond=0)
    for nimi, polku in KANSIOT.items():
        lahde = polku()
        if juuri.resolve().is_relative_to(lahde.resolve()):
            raise VarmuuskopioVirhe(f"Varmuuskopiokansio ei voi olla kansion {nimi} sisällä.")
        if lahde.exists() and not lahde.is_dir():
            raise VarmuuskopioVirhe(f"{nimi} ({lahde}) ei ole kansio. Tarkista asetukset.")
    try:
        juuri.mkdir(parents=True, exist_ok=True)
        kesken = juuri / f".kesken-{aika.strftime(MUOTO)}"
        try:
            kesken.mkdir()
        except FileExistsError:
            raise VarmuuskopioVirhe(
                "Toinen varmuuskopio on juuri käynnissä. Yritä hetken päästä."
            ) from None
        try:
            tositteita = _kopioi_tietokanta(kesken / TIETOKANTA)
            lahteet = {}
            for nimi, polku in KANSIOT.items():
                lahde = polku()
                if lahde.is_dir():
                    lahteet[nimi] = _tiedostot(lahde)
                    shutil.copytree(lahde, kesken / nimi)
            tiedostot = _tiedostot(kesken)
            # Tarkistus: jokainen alkuperäinen tiedosto on kopiossa samana.
            for nimi, sisalto in lahteet.items():
                for polku, tieto in sisalto.items():
                    if tiedostot.get(f"{nimi}/{polku}") != tieto:
                        raise VarmuuskopioVirhe(f"Tiedosto {nimi}/{polku} ei kopioitunut oikein.")
            (kesken / SISALTO).write_text(
                json.dumps(
                    {
                        "aika": aika.isoformat(),
                        "tositteita": tositteita,
                        "tiedostot": tiedostot,
                    },
                    ensure_ascii=False,
                    indent=1,
                ),
                encoding="utf-8",
            )
            valmis = _vapaa_nimi(juuri, aika.strftime(MUOTO))
            kesken.rename(valmis)
        except BaseException:
            shutil.rmtree(kesken, ignore_errors=True)  # oma keskeneräinen kopio, ei Valton dataa
            raise
    except shutil.Error as e:
        vika = e.args[0][0] if e.args and e.args[0] and isinstance(e.args[0], list) else e
        raise VarmuuskopioVirhe(
            f"Kaikkia tiedostoja ei voitu kopioida, joten kopiota ei tallennettu: {vika}"
        ) from e
    except OSError as e:
        raise VarmuuskopioVirhe(
            f"Varmuuskopiota ei voitu tallentaa kansioon {juuri} ({type(e).__name__}). "
            "Tarkista, että iCloud Drive on käytössä ja levyllä on tilaa."
        ) from e
    return Kopio(valmis, aika, len(tiedostot), tositteita, _kansiot(tiedostot), _koko(tiedostot))


def _koko(tiedostot: dict) -> int:
    return sum(t.get("koko", 0) for t in tiedostot.values() if isinstance(t, dict))


def _vapaa_nimi(juuri: Path, nimi: str, paate: str = "") -> Path:
    """Nimi, jota ei vielä ole: tarvittaessa -2, -3, … Mitään ei ylikirjoiteta."""
    kohde, n = juuri / f"{nimi}{paate}", 1
    while kohde.exists() or kohde.is_symlink():
        n += 1
        kohde = juuri / f"{nimi}-{n}{paate}"
    return kohde


def _tarkista_tietokanta(polku: Path) -> None:
    if not polku.is_file():
        raise VarmuuskopioVirhe("Kopiossa ei ole tietokantaa, sitä ei palautettu.")
    try:
        yhteys = sqlite3.connect(f"file:{polku}?mode=ro", uri=True)
        try:
            tulos = yhteys.execute("PRAGMA integrity_check").fetchone()[0]
            yhteys.execute("SELECT COUNT(*) FROM tositteet").fetchone()
        finally:
            yhteys.close()
    except sqlite3.Error as e:
        raise VarmuuskopioVirhe(
            f"Kopion tietokanta on vioittunut ({type(e).__name__}), sitä ei palautettu."
        ) from e
    if tulos != "ok":
        raise VarmuuskopioVirhe(
            "Kopion tietokanta ei läpäise eheystarkistusta, sitä ei palautettu."
        )


def listaa() -> list[Kopio]:
    """Valmiit kopiot uusin ensin. Keskeneräiset ja rikkinäiset ohitetaan."""
    juuri = varmuuskopio_polku()
    if not juuri.is_dir():
        return []
    kopiot = []
    for kansio in juuri.iterdir():
        if kansio.name.startswith(".") or not (kansio / SISALTO).is_file():
            continue
        try:
            tieto = json.loads((kansio / SISALTO).read_text(encoding="utf-8"))
            aika = datetime.fromisoformat(tieto["aika"])
            if aika.tzinfo is not None:  # käsin muokattu: paikalliseksi ajaksi
                aika = aika.astimezone().replace(tzinfo=None)
            kopiot.append(
                Kopio(
                    kansio,
                    aika,
                    len(tieto["tiedostot"]),
                    int(tieto["tositteita"]),
                    _kansiot(tieto["tiedostot"]),
                    _koko(tieto["tiedostot"]),
                )
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return sorted(kopiot, key=lambda k: (k.aika, k.kansio.name), reverse=True)


def viimeisin() -> Kopio | None:
    kopiot = listaa()
    return kopiot[0] if kopiot else None


def tarkista(kansio: Path) -> list[str]:
    """Vertaa kopion tiedostoja sen sisältöluetteloon. Palauttaa löydetyt viat."""
    try:
        tieto = json.loads((kansio / SISALTO).read_text(encoding="utf-8"))
        odotetut = tieto["tiedostot"]
        if not isinstance(odotetut, dict):
            raise TypeError("tiedostot ei ole luettelo")
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [f"Sisältöluetteloa ei voi lukea ({type(e).__name__})."]
    nyt = _tiedostot(kansio)
    viat = [f"Puuttuu tai muuttunut: {p}" for p, t in odotetut.items() if nyt.get(p) != t]
    viat += [f"Ylimääräinen tiedosto: {p}" for p in nyt if p not in odotetut]
    return viat


@dataclass(frozen=True)
class Palautus:
    tietokanta_talteen: Path | None
    arkisto_talteen: Path | None


def erot(kansio: Path) -> list[str]:
    """Mitä nykyisessä kirjanpidossa on, mitä kopiossa ei ole: palautus hävittäisi ne
    käytöstä, ja tositenumerot voisivat tulla uudelleen käyttöön (ehdoton sääntö)."""
    kanta = tietokanta_polku()
    if not kanta.exists():
        return []
    try:
        nyt, kopio = _yhteenveto(kanta), _yhteenveto(kansio / TIETOKANTA)
    except sqlite3.Error:
        return []  # nykyinen kanta on rikki: palautus on juuri sitä varten
    viat = []
    for vuosi, numero in sorted(nyt["numerot"].items()):
        vanha = kopio["numerot"].get(vuosi, 0)
        if numero > vanha:
            viat.append(
                f"Vuoden {vuosi} tositteet {vuosi}-{vanha + 1:03d}–{vuosi}-{numero:03d} "
                "puuttuvat kopiosta."
            )
    if nyt["mitatoityja"] > kopio["mitatoityja"]:
        viat.append(
            f"Kopion jälkeen on mitätöity {nyt['mitatoityja'] - kopio['mitatoityja']} tositetta."
        )
    if nyt["maksettuja"] > kopio["maksettuja"]:
        viat.append(
            "Kopion jälkeen on merkitty maksetuksi "
            f"{nyt['maksettuja'] - kopio['maksettuja']} tositetta."
        )
    uudet_ajot = len(nyt["ajot"] - kopio["ajot"])
    if uudet_ajot:
        viat.append(
            f"Km-päiväkirjassa on {uudet_ajot} ajoa, joita kopiossa ei ole "
            "tai jotka ovat muuttuneet."
        )
    uudet_paivarahat = len(nyt["paivarahat"] - kopio["paivarahat"])
    if uudet_paivarahat:
        viat.append(
            f"Km-päiväkirjassa on {uudet_paivarahat} päivärahamerkintää, joita kopiossa ei ole "
            "tai jotka ovat muuttuneet."
        )
    for avain, nimi in (
        ("lukitut_vuodet", "Lukitukset"),
        ("alv_ilmoitetut", "ALV-ilmoitusmerkinnät"),
    ):
        if nyt["asetukset"].get(avain, set()) - kopio["asetukset"].get(avain, set()):
            viat.append(f"{nimi} ovat muuttuneet kopion jälkeen.")
    return viat


def _rivit(yhteys: sqlite3.Connection, kysely: str) -> set[tuple]:
    """Taulun rivit vertailua varten. Vanhassa kopiossa taulua ei ehkä ole (päivärahat v8)."""
    try:
        return set(yhteys.execute(kysely).fetchall())
    except sqlite3.OperationalError:
        return set()


def _yhteenveto(polku: Path) -> dict:
    yhteys = sqlite3.connect(f"file:{polku}?mode=ro", uri=True)
    try:
        numerot = dict(
            yhteys.execute(
                "SELECT vuosi, MAX(tositenumero) FROM tositteet WHERE vuosi IS NOT NULL "
                "GROUP BY vuosi"
            ).fetchall()
        )
        mitatoityja = yhteys.execute(
            "SELECT COUNT(*) FROM tositteet WHERE tila = 'mitätöity'"
        ).fetchone()[0]
        maksettuja = yhteys.execute(
            "SELECT COUNT(*) FROM tositteet WHERE maksupvm IS NOT NULL"
        ).fetchone()[0]
        asetukset: dict[str, set] = {}
        for avain, vuosi, arvo in yhteys.execute(
            "SELECT avain, vuosi, arvo FROM asetukset "
            "WHERE avain IN ('lukitut_vuodet', 'alv_ilmoitetut')"
        ):
            asetukset.setdefault(avain, set()).add((vuosi, arvo))
        # Selite tuli skeemaan v9; vanhemmassa kopiossa se on tyhjä.
        sarakkeet = {r[1] for r in yhteys.execute("PRAGMA table_info(paivarahat)")}
        selite = "selite" if "selite" in sarakkeet else "''"
        return {
            "numerot": numerot,
            "mitatoityja": mitatoityja,
            "maksettuja": maksettuja,
            "asetukset": asetukset,
            # Kaikki tallennetut kentät: muokattu tarkoitus tai kellonaika on myös muutos.
            "ajot": _rivit(
                yhteys,
                "SELECT id, pvm, lahto, kohde, km, tarkoitus, ajoneuvo, meno_paluu, lahto_aika, "
                "paluu_aika, mittari_alku, mittari_loppu FROM km_matkat",
            ),
            "paivarahat": _rivit(yhteys, f"SELECT pvm, laji, {selite} FROM paivarahat"),
        }
    finally:
        yhteys.close()


def palauta(kansio: Path, salli_menetys: bool = False) -> Palautus:
    """Palauttaa kopion. Nykyinen tietokanta ja Arkisto siirretään talteen (nimeen
    "-ennen-palautusta-<aika>"), mitään ei poisteta. Sovellus pitää sammuttaa ensin.

    Jos nykyisessä kirjanpidossa on tositteita, mitätöintejä, maksuja, lukituksia,
    ALV-merkintöjä, km-ajoja tai päivärahoja, joita kopiossa ei ole, palautus vaatii
    salli_menetys=True (erot()).
    Palautettava kopioidaan ensin väliaikaisiin nimiin ja tarkistetaan; vasta sitten
    nykyiset siirretään talteen ja väliaikaiset nimetään oikeiksi."""
    viat = tarkista(kansio)
    if viat:
        raise VarmuuskopioVirhe("Kopio on vioittunut, sitä ei palautettu: " + "; ".join(viat[:5]))
    _tarkista_tietokanta(kansio / TIETOKANTA)
    menetykset = erot(kansio)
    if menetykset and not salli_menetys:
        raise VarmuuskopioVirhe(
            "Nykyisessä kirjanpidossa on tietoja, joita kopiossa ei ole: "
            + " ".join(menetykset)
            + " Palauta vain, jos nykyinen kirjanpito on rikki."
        )
    kanta = tietokanta_polku()
    for liite in ("-journal", "-wal", "-shm"):
        if kanta.with_name(kanta.name + liite).exists():
            raise VarmuuskopioVirhe(
                f"Tietokannan vieressä on {kanta.name}{liite}: sovellus on käynnissä tai "
                "kaatui kesken tallennuksen. Sammuta sovellus ja käynnistä se kerran ennen "
                "palautusta."
            )
    leima = datetime.now().strftime(MUOTO)
    arkisto = arkisto_polku()
    uusi_kanta = _vapaa_nimi(kanta.parent, f".{kanta.name}.palautus-{leima}")
    uusi_arkisto = None
    try:
        shutil.copy2(kansio / TIETOKANTA, uusi_kanta)
        _tarkista_tietokanta(uusi_kanta)
        if (kansio / "Arkisto").is_dir():
            uusi_arkisto = _vapaa_nimi(arkisto.parent, f".{arkisto.name}.palautus-{leima}")
            shutil.copytree(kansio / "Arkisto", uusi_arkisto)
            if _tiedostot(uusi_arkisto) != _tiedostot(kansio / "Arkisto"):
                raise VarmuuskopioVirhe("Arkiston kopiointi epäonnistui, mitään ei palautettu.")
    except (OSError, VarmuuskopioVirhe) as e:
        # Omat väliaikaiset kopiot pois; nykyiseen kirjanpitoon ei ole koskettu.
        uusi_kanta.unlink(missing_ok=True)
        if uusi_arkisto is not None:
            shutil.rmtree(uusi_arkisto, ignore_errors=True)
        if isinstance(e, VarmuuskopioVirhe):
            raise
        raise VarmuuskopioVirhe(
            f"Palautus epäonnistui ({type(e).__name__}), nykyiseen kirjanpitoon ei koskettu."
        ) from e
    try:
        talteen = None
        if kanta.exists():
            talteen = _vapaa_nimi(
                kanta.parent, f"{kanta.stem}-ennen-palautusta-{leima}", kanta.suffix
            )
            kanta.rename(talteen)
        uusi_kanta.rename(kanta)
        arkisto_talteen = None
        if uusi_arkisto is not None:
            if arkisto.exists():
                arkisto_talteen = _vapaa_nimi(
                    arkisto.parent, f"{arkisto.name}-ennen-palautusta-{leima}"
                )
                arkisto.rename(arkisto_talteen)
            uusi_arkisto.rename(arkisto)
    except OSError as e:
        raise VarmuuskopioVirhe(
            f"Palautus keskeytyi ({type(e).__name__}). Tarkista kansiot {kanta.parent} ja "
            f"{arkisto.parent}: talteen siirretyt ja väliaikaiset tiedostot ovat tallessa."
        ) from e
    tulos = Palautus(talteen, arkisto_talteen)
    _kirjaa_palautus(kanta, kansio, tulos)
    return tulos


PALAUTUSASETUS = "viimeisin_palautus"


def _kirjaa_palautus(kanta: Path, kansio: Path, tulos: Palautus) -> None:
    """Merkintä palautettuun tietokantaan: etusivu kertoo palautuksesta ja talteen
    siirretyistä tiedostoista."""
    tieto = {
        "aika": datetime.now().replace(microsecond=0).isoformat(),
        "kopio": kansio.name,
        "tietokanta_talteen": str(tulos.tietokanta_talteen or ""),
        "arkisto_talteen": str(tulos.arkisto_talteen or ""),
    }
    yhteys = sqlite3.connect(kanta)
    try:
        yhteys.execute(
            "INSERT OR REPLACE INTO asetukset (avain, vuosi, arvo) VALUES (?, 0, ?)",
            (PALAUTUSASETUS, json.dumps(tieto, ensure_ascii=False)),
        )
        yhteys.commit()
    finally:
        yhteys.close()


def viimeisin_palautus(yhteys: sqlite3.Connection) -> dict | None:
    rivi = yhteys.execute(
        "SELECT arvo FROM asetukset WHERE avain = ? AND vuosi = 0", (PALAUTUSASETUS,)
    ).fetchone()
    if rivi is None:
        return None
    try:
        tieto = json.loads(rivi[0])
        tieto["aika"] = datetime.fromisoformat(tieto["aika"])
        return tieto
    except (ValueError, KeyError, TypeError):
        return None
