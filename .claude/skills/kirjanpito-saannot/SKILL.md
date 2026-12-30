---
name: kirjanpito-saannot
description: Suomalaisen toiminimen yhdenkertaisen kirjanpidon ja ALV:n säännöt tätä sovellusta varten. Käytä aina kun teet tietomallia, kululajeja, ALV-laskentaa, raportteja, kilometripäiväkirjaa tai mitä tahansa, missä pitää tietää mitä laki tai verottaja vaatii.
---

# Kirjanpidon ja ALV:n säännöt

Tarkistettu 23.10.2026. Kun vuosi vaihtuu, tarkista luvut vero.fi:stä ja päivitä ne asetuksiin, älä koodiin.

## Kirjanpitotapa
- Yhdenkertainen kirjanpito: tulot ja menot, ei debet/kredit-kirjauksia. Sallittu ammatinharjoittajalle.
- Jokainen kirjaus perustuu tositteeseen. Tositteet numeroidaan juoksevasti ja säilytetään kuusi vuotta tilikauden päättymisestä.
- Tilikausi = kalenterivuosi.

## Kelvollinen tosite (tarkista luennan jälkeen)
- Päivämäärä, myyjän nimi, mitä on ostettu, summa, ALV-erittely kannoittain.
- Myyntilaskussa lisäksi: laskunumero, Y-tunnukset, ostajan nimi, eräpäivä, viitenumero.
- Pelkkä korttimaksun kuitti ilman tuote- ja ALV-tietoja ei riitä ALV-vähennykseen. Merkitse varoitus.

## ALV-kannat 1.1.2026 alkaen
| Kanta | Mihin |
|---|---|
| 25,5 % | yleinen: työkalut, maalit, rakennustarvikkeet, puhelin, ohjelmistot, polttoaine, vaatteet |
| 13,5 % | elintarvikkeet, ravintola- ja ateriapalvelut, kirjat, henkilökuljetus, majoitus, liikuntapalvelut |
| 10 % | sanoma- ja aikakauslehdet |
| 0 % | mm. EU-yritysmyynti, vienti |

Käännetty verovelvollisuus: rakentamispalvelun myynti rakennusalan yritykselle (AVL 8 c §). Lasku ilman ALV:tä, ja myynti ilmoitetaan ALV-ilmoituksen kohdassa "Rakentamispalvelun ja metalliromun myynnit (käännetty verovelvollisuus)". Sovelluksessa tulolaji "Rakentamispalvelun myynti (käännetty ALV)". Laskussa pitää olla maininta käännetystä verovelvollisuudesta ja ostajan Y-tunnus.

Vuonna 2025 alennettu kanta oli 14 %.

## ALV-vähennys: rajoitukset (kysy Valtolta epäselvissä)
- **Edustus** (asiakkaiden kestitys, lahjat): ALV ei vähennettävissä. Kirjataan omaksi kululajikseen.
- **Henkilöauto**: hankinnan ja käytön ALV pääsääntöisesti ei vähennettävissä, ellei auto ole lähes yksinomaan liiketoiminnassa.
- **Yksityiskäyttö**: puhelin, tietokone ym. joita käytetään myös yksityisesti → vähennys vain liiketoiminnan osuudesta. Sovellukseen kenttä "liiketoiminnan osuus %".
- **Omat ruokailut** arkityöpäivinä: eivät ole liiketoiminnan kuluja.

## Kilometrikorvaus ja päivärahat 2026
- Verovapaa kilometrikorvaus omalla autolla: **0,55 €/km**.
- Kotimaan kokopäiväraha **54 €**, osapäiväraha **25 €**.
- Toiminimiyrittäjä vähentää ne tulojen hankkimismenona, kun matka on liiketoiminnan matka ja siitä on kilometripäiväkirja (päivä, lähtö, kohde, km, tarkoitus).
- Matka kotoa vakituiseen työpaikkaan ei ole työmatka tässä mielessä.
- Km-päiväkirjaan kirjataan vain toiminimen omia liikeajoja.
- Päivärahan ehdot (Verohallinnon päätös 2026, tarkistettu 27.10.2026): kohde yli 15 km kotoa ja varsinaiselta työpaikalta, osapäiväraha yli 6 h, kokopäiväraha yli 10 h. Matkavuorokausi = enintään 24 h lähdöstä (6 §). Yli vuorokauden matkalla viimeisen täyden matkavuorokauden ylitys: vähintään 2 h → osapäiväraha, yli 6 h → kokopäiväraha (12 §). Ilmainen ateria puolittaa päivärahan (kokopäivärahassa kaksi ateriaa, osapäivärahassa yksi).

## ALV-vuosi-ilmoitus (OmaVero, määräaika helmikuun loppu)
Sovelluksen ALV-yhteenveto näyttää vuodelta:
- Myynnin vero kannoittain (25,5 / 13,5 / 10).
- Ostojen vähennettävä vero (vain vähennyskelpoiset).
- Maksettava (tai palautettava) vero = myynnin vero − vähennettävä vero.
- Veroton myynti kannoittain (pohja).
Näytä erät samassa järjestyksessä ja samoilla nimillä kuin OmaVeron lomakkeella. Tarkista lomakkeen kentät OmaVerosta ennen toteutusta, älä keksi niitä.

## Tuloveroilmoitus (elinkeinotoiminnan veroilmoitus)
Raportti, joka ryhmittelee tulot ja menot kululajeittain verottomina (ALV-rekisteröity yrittäjä kirjaa tulot ja menot ilman ALV:tä). Kululajit vastaavat veroilmoituksen rivejä niin pitkälle kuin mahdollista, esim.:
- Myyntitulot
- Aine-, tarvike- ja tavaraostot
- Vuokrat
- Matkakulut (km-korvaukset, päivärahat)
- Edustuskulut (50 % vähennyskelpoinen tuloverotuksessa)
- Muut vähennyskelpoiset kulut
- YEL-maksut: yrityksen kulu, lomakkeella 5 kohta Palkka- ja henkilöstökulut. Ei vähennetä toista kertaa henkilökohtaisessa verotuksessa.
Tarkista lomakkeen rivit vero.fi:stä ennen raportin toteutusta.

## Lähteet
- vero.fi: Arvonlisäveroprosentit
- Verohallinnon päätös verovapaista matkakustannusten korvauksista 2026
