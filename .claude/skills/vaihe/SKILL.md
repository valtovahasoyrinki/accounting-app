---
name: vaihe
description: Vie yhden CLAUDE.md:n rakennusvaiheen läpi alusta loppuun samalla työtavalla joka kerta. Käytä kun Valto sanoo "/vaihe 2", "aloitetaan vaihe 3", "seuraava vaihe" tai vastaavaa.
---

# Rakennusvaiheen työnkulku

Argumentti: vaiheen numero (CLAUDE.md, "Rakennusvaiheet"). Ilman numeroa: ensimmäinen keskeneräinen vaihe.

## 1. Lähtötilanne
- `git status` ja `git log --oneline -5`. Jos on commitoimattomia muutoksia, kysy Valtolta ennen jatkamista.
- Aja testit (`pytest -q -m "not luenta"`). Jos ne eivät mene läpi, korjaa ensin tai kysy.

## 2. Suunnitelma (näytä Valtolle ja odota hyväksyntä)
Enintään 10 riviä:
- Mitä Valto voi tämän vaiheen jälkeen tehdä (käyttäjän näkökulmasta).
- Mitkä näkymät, tiedostot ja tietokantamuutokset.
- Mitkä skillit ovat käytössä (kirjanpito-saannot, kuitin-luenta, frontend-design + DESIGN.md).
- Avoimet kysymykset, joihin tarvitaan Valton vastaus. Älä oleta.

## 3. Toteutus
- Pienin askelin. Commit jokaisesta toimivasta askeleesta.
- Käyttöliittymä: DESIGN.md ja `design/referenssit/` ennen ensimmäistä riviä HTML:ää tai CSS:ää.
- Uusi kirjasto, tietomallin muutos tai tiedostojen poisto → kysy ensin.

## 4. Tarkastukset (käynnistä tarvittavat agentit rinnakkain)
- `testaaja`: aina.
- `kirjanpito-tarkastaja`: aina.
- `ui-arvioija`: jos käyttöliittymä muuttui.
- `kayttotestaaja`: vaiheen lopuksi, kun kokonaisuus toimii.
Korjaa kaikki "Kriittiset" ja "Korjattava"-löydökset. Parannusehdotukset listaa Valtolle, älä toteuta kysymättä.

## 5. Luovutus Valtolle
- Käynnistyskomento valmiina kopioitavaksi.
- 3–6 kohdan lista: mitä kokeilla ja mitä pitäisi tapahtua.
- Mitä jäi kesken tai mitä Valton pitää päättää.

## 6. Lopetus
- Kun Valto on testannut ja hyväksynyt: merkitse vaihe valmiiksi CLAUDE.md:hen (`✅` vaiheen perään).
