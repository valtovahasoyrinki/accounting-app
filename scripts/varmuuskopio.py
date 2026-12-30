"""Varmuuskopio komentoriviltä.

Käyttö (projektin juuressa):
    .venv/bin/python scripts/varmuuskopio.py              # ota kopio
    .venv/bin/python scripts/varmuuskopio.py lista        # näytä kopiot
    .venv/bin/python scripts/varmuuskopio.py tarkista NIMI
    .venv/bin/python scripts/varmuuskopio.py palauta NIMI # sammuta sovellus ensin
    .venv/bin/python scripts/varmuuskopio.py palauta NIMI --salli-menetys
        (vain jos nykyinen kirjanpito on rikki ja siinä on kopion jälkeisiä tietoja)

Kopiot ovat kansiossa iCloud Drive/Kirjanpito/Varmuuskopiot (asetus KIRJANPITO_VARMUUSKOPIO).
"""

import socket
import sys
from pathlib import Path

PROJEKTI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJEKTI))

from app import varmuuskopio  # noqa: E402
from app.asetukset import varmuuskopio_polku  # noqa: E402


def _kansio(nimi: str) -> Path:
    kansio = varmuuskopio_polku() / nimi
    if "/" in nimi or nimi.startswith(".") or not kansio.is_dir():
        raise SystemExit(f"Kopiota '{nimi}' ei löydy. Katso nimet: scripts/varmuuskopio.py lista")
    return kansio


def _sovellus_kaynnissa(portti: int = 8000) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", portti), timeout=0.5):
            return True
    except OSError:
        return False


def main(argv: list[str]) -> int:
    salli = "--salli-menetys" in argv
    argv = [a for a in argv if a != "--salli-menetys"]
    komento = argv[0] if argv else "ota"
    try:
        if komento == "ota":
            kopio = varmuuskopio.ota()
            print(f"Varmuuskopio otettu ja tarkistettu: {kopio.kansio}")
            print(f"{kopio.tositteita} tositetta, {kopio.tiedostoja} tiedostoa.")
        elif komento == "lista":
            kopiot = varmuuskopio.listaa()
            if not kopiot:
                print(f"Ei kopioita kansiossa {varmuuskopio_polku()}")
            for k in kopiot:
                print(
                    f"{k.nimi}  ({k.aika.strftime('%-d.%-m.%Y klo %H.%M')}, "
                    f"{k.tositteita} tositetta, {k.tiedostoja} tiedostoa)"
                )
        elif komento == "tarkista" and len(argv) == 2:
            viat = varmuuskopio.tarkista(_kansio(argv[1]))
            print("Kopio on kunnossa." if not viat else "\n".join(viat))
            return 1 if viat else 0
        elif komento == "palauta" and len(argv) == 2:
            kansio = _kansio(argv[1])
            if _sovellus_kaynnissa():
                print(
                    "Sovellus on käynnissä (portti 8000). Sammuta se ensin: Ctrl+C terminaalissa."
                )
                return 1
            menetykset = varmuuskopio.erot(kansio)
            if menetykset:
                print("Nykyisessä kirjanpidossa on tietoja, joita kopiossa ei ole:")
                for rivi in menetykset:
                    print(f"  - {rivi}")
                if not salli:
                    print("Palautusta ei tehty. Jos nykyinen kirjanpito on rikki, aja komento")
                    print(
                        "uudelleen lisäyksellä --salli-menetys. "
                        "Nykyinen siirretään silloin talteen."
                    )
                    return 1
            print(f"Palautetaan {kansio.name}.")
            print("Kopion jälkeen kirjatut tositteet eivät ole palautetussa kirjanpidossa.")
            try:
                vastaus = input("Kirjoita isoilla kirjaimilla PALAUTA jatkaaksesi: ")
            except EOFError:
                vastaus = ""
            if vastaus.strip() != "PALAUTA":
                print("Peruttu. Mitään ei muutettu.")
                return 1
            tulos = varmuuskopio.palauta(kansio, salli_menetys=salli)
            print("Palautettu. Aiempi tilanne on tallessa:")
            if tulos.tietokanta_talteen:
                print(f"  tietokanta: {tulos.tietokanta_talteen}")
            if tulos.arkisto_talteen:
                print(f"  Arkisto: {tulos.arkisto_talteen}")
        else:
            print(__doc__)
            return 2
    except varmuuskopio.VarmuuskopioVirhe as e:
        print(f"Virhe: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
