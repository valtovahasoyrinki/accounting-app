---
name: kuitin-luenta
description: Ohje kuittien ja myyntilaskujen lukemiseen Claude API:lla. Käytä aina kun kirjoitat tai muutat luentapromptia, API-kutsua, luennan tulosteen jäsennystä tai luentatestejä.
---

# Kuitin ja laskun luenta

## Periaate
Claude lukee tositteen ja palauttaa **ehdotuksen**. Mikään luettu arvo ei ole totta ennen kuin Valto hyväksyy sen. Luenta saa olla epävarma, kunhan se kertoo epävarmuudesta.

## API-kutsu
- `anthropic`-kirjasto, malli asetuksista.
- Kuva base64-kuvana, PDF document-lohkona. Isot kuvat pienennetään pidemmältä sivulta noin 1600 px:iin ennen lähetystä (tarkkuus säilyy, hinta laskee).
- Rakenteinen tuloste: käytä tool use -kutsua tai JSON-skeemaa, jotta vastaus on aina jäsennettävissä. Älä jäsennä vapaata tekstiä.
- Ei `temperature`-parametria: API hylkää sen 21.10.2026 alkaen kaikilla malleilla. Tasaisuus tulee rakenteisesta tulosteesta (`output_config.format`, JSON-skeema). Toteutus: `app/luenta.py`.
- Virhetilanteet (verkko, rajat, virheellinen JSON): yksi uusintayritys, sitten tosite jää tilaan "luenta epäonnistui" ja Valto voi kirjata sen käsin.
- Lokita kutsun kesto ja token-määrä, ei kuvaa eikä sisältöä.

## Tulosteen rakenne
```json
{
  "tyyppi": "osto | myynti",
  "pvm": "2026-11-03",
  "vastapuoli": "Bauhaus Espoo",
  "y_tunnus": "1234567-8 tai null",
  "laskunumero": "vain myyntilaskuille, muuten null",
  "erapaiva": "2026-11-17 (vain myyntilaskuille, muuten null)",
  "hyvitettava_laskunumero": "hyvityslaskussa alkuperäisen laskun numero, muuten null",
  "kuvaus": "lyhyt, esim. 'Maalarinteippi ja telat'",
  "kululaji_ehdotus": "jokin asetusten kululajeista",
  "rivit": [
    {"alv_prosentti": "25.5", "veroton": "36.57", "alv_euro": "9.33", "verollinen": "45.90"}
  ],
  "loppusumma": "45.90",
  "maksutapa": "kortti | käteinen | lasku | null",
  "epavarmat_kentat": [
    {"kentta": "pvm", "syy": "Päivämäärä osittain haalistunut"}
  ]
}
```
- Summat merkkijonoina, joista sovellus tekee `Decimal`-arvot. Ei liukulukuja.
- `rivit` = yksi rivi per ALV-kanta, ei per tuote.

## Suomalaisten kuittien erityispiirteet (kerro nämä promptissa)
- ALV-erittely on yleensä kuitin alaosassa taulukkona: kanta, veroton (netto), vero, verollinen (brutto). Käytä sitä, älä laske itse, jos erittely on näkyvissä.
- Jos erittelyä ei ole, laske verollisesta ja merkitse ALV-kentät epävarmoiksi.
- Desimaalierotin on pilkku, tuhaterotin välilyönti tai piste: `1 234,50` = 1234.50.
- Päivämäärä muodossa `3.11.2026`, `03.11.26` tai `2026-11-03`. Palauta aina ISO-muodossa.
- "Yhteensä", "Summa", "Maksettava" = loppusumma. Älä sekoita "Käteinen annettu" tai "Takaisin" -riveihin.
- Huoltoasemakuitissa polttoaine ja kauppatavarat voivat olla eri kannoissa.
- Ravintolakuitissa tippi voi olla erillinen rivi ilman ALV:tä.
- Korttitosite (pelkkä maksupäätteen kuitti ilman tuotteita) ei ole kelvollinen tosite: merkitse epävarmaksi syyllä "Pelkkä korttikuitti, ALV-erittely puuttuu".
- ALV-kannat haetaan asetuksista. Jos kuitissa on kanta, jota asetuksissa ei ole, palauta se silti ja merkitse epävarmaksi.

## Tarkistukset sovelluksessa luennan jälkeen
- Rivien verollisten summa = loppusumma (heitto enintään 0,01 € per rivi).
- Jokaisella rivillä veroton + alv_euro = verollinen.
- Päivämäärä ei ole tulevaisuudessa eikä yli vuoden vanha ilman varoitusta.
- Ristiriidat näytetään hyväksyntänäkymässä varoituksena (DESIGN.md).

## Luentatesti
- Aineisto: `tests/kuitit/<nimi>.jpg|pdf` ja `tests/kuitit/<nimi>.json` (oikeat arvot samassa rakenteessa).
- Testi ajaa luennan jokaiselle kuitille ja vertaa kentittäin: pvm, loppusumma, rivit, vastapuoli (sisältää-vertailu).
- Raportoi: täysin oikein N/M, kentittäiset virheet.
- Kun muutat promptia, aja testi ennen ja jälkeen. Muutosta ei oteta käyttöön, jos tarkkuus heikkenee.

## Myyntilaskut (Invoicer)
- Oma toiminimi ja Y-tunnus kerrotaan promptissa (`.env`: `KIRJANPITO_YRITYS`, `KIRJANPITO_Y_TUNNUS`). Jos oma yritys on laskuttaja → myynti, jos vastaanottaja → osto.
- Myyntilaskussa vastapuoli = asiakas, maksutapa = lasku, maksupäivä jää tyhjäksi (maksuperuste: tuloa vasta, kun asiakas maksaa).
- Hyvityslaskussa summat miinusmerkkisinä ja hyvitettava_laskunumero alkuperäisestä laskusta.
- ALV 0 % (käännetty verovelvollisuus, EU-myynti) palautetaan kantana "0".
