# Kirjanpitosovellus – ohje Claude Codelle

## Mikä tämä on
Valton toiminimen (tmi) oma kirjanpitosovellus. Yhdenkertainen kirjanpito (tulot ja menot).

- Myyntilaskut tehdään ja lähetetään verkkolaskuna ilmaisessa palvelussa (Invoicer). Sovellus EI tee eikä lähetä laskuja, se vain kirjaa ne laskun PDF:stä.
- Kulut kirjataan kuittien kuvista. Claude (API) lukee kuitin, Valto hyväksyy.
- Toimii vain paikallisesti (localhost). Ei kirjautumista, ei palvelinta, ei julkista verkkoa.

## Teknologia
- Python 3.12+
- Käyttöliittymä: FastAPI + Jinja2-pohjat + HTMX + oma CSS (selaimessa, localhost). Ei Streamlitiä eikä valmiita UI-kirjastoja (Bootstrap, Tailwind-komponenttipaketit). Ulkoasu noudattaa DESIGN.md:tä.
- Tietokanta: SQLite, yksi tiedosto `data/kirjanpito.db`
- Excel-vienti: openpyxl
- Claude API: virallinen `anthropic`-kirjasto. Malli asetuksissa (oletus `claude-sonnet-5-5`, halvempi vaihtoehto `claude-haiku-5-5`).
- API-avain tiedostossa `.env` (`ANTHROPIC_API_KEY`). `.env` ja `data/` kuuluvat `.gitignore`en. Älä koskaan tulosta tai tallenna avainta muualle.

## Kansiorakenne
```
Kirjanpito/
  Saapuneet/        # tänne uudet kuitit ja lasku-PDF:t (synkronoitu puhelimesta)
  Arkisto/<vuosi>/  # hyväksytyt tositteet, nimetty: 2026-11-03_045_Bauhaus.jpg
  data/kirjanpito.db
  vienti/           # Excel- ja ALV-raportit
  app/              # koodi
  tests/
    kuitit/         # luentatestin kuitit ja oikeat vastaukset
  design/referenssit/  # ulkoasun referenssikuvat
  DESIGN.md         # ulkoasun säännöt
  .claude/          # agentit, skillit, asetukset, hookit
  .mcp.json         # Playwright (kuvakaappaukset)
```
Saapuneet-kansion polku on asetus, koska se on pilvikansiossa (iCloud Drive).

## Tietomalli (lähtökohta, saa tarkentaa Valton kanssa)
- `tositteet`: id, tositenumero (juokseva, ei koskaan uudelleenkäyttöä), pvm, tyyppi (myynti / osto / muu), vastapuoli, kuvaus, kululaji, maksupvm, laskunumero (myynneille), tiedosto (arkistopolku), lähde (ai / käsin / tuonti), tila (luonnos / hyväksytty / mitätöity), hyväksytty_aika, luotu_aika
  Lisäksi mitätöinnille: mitatoity_aika, mitatoinnin_syy. Myyntilaskuille: erapaiva ja hyvityslaskussa hyvitettava_laskunumero.
- `tosite_rivit`: tosite_id, kuvaus, veroton, alv_prosentti, alv_euro, verollinen, liiketoiminta_osuus (%, oletus 100). Yhdessä kuitissa voi olla useita ALV-kantoja → useita rivejä.
- Maksuperuste: tosite kohdistuu kirjanpitovuoteen ja ALV-laskelmaan **maksupäivän** mukaan. Tositteen saa tallentaa ilman maksupäivää ("maksamatta"), ja se tulee raportteihin vasta, kun maksupäivä on merkitty.
- `km_matkat`: pvm, lähtö, kohde, km, tarkoitus, ajoneuvo
- `asetukset`: ALV-kannat, kululajit, km-korvauksen euromäärä per vuosi, malli, kansiopolut

ALV-kannat, km-korvaus ja päivärahat ovat vuosikohtaisia asetuksia, ei kovakoodattuja arvoja. Vuoden 2026 arvot ovat skillissä `kirjanpito-saannot`.

## Testitila
- Tietokannan polku luetaan ympäristömuuttujasta `KIRJANPITO_DB` (oletus `data/kirjanpito.db`).
- `scripts/testidata.py` luo testitietokannan keksityillä tositteilla (eri ALV-kannat, myynnit, km-matkat, yksi mitätöity). Tee se vaiheessa 1.
- Agentit (`ui-arvioija`, `kayttotestaaja`) käyttävät aina testitietokantaa, eivät koskaan oikeaa dataa.

## Ehdottomat säännöt
1. AI:n lukemaa tietoa ei koskaan tallenneta hyväksytyksi ilman Valton hyväksyntää. Näytä aina kuva ja luvut rinnakkain, ja korostettuna ne kentät, joista AI on epävarma.
2. Tarkista summat: rivien summa = kuitin loppusumma, veroton + ALV = verollinen. Ristiriita näytetään varoituksena.
3. Hyväksyttyä tositetta ei poisteta. Virhe korjataan mitätöimällä ja tekemällä uusi tosite. Tositenumerot juoksevat aukottomasti.
4. Alkuperäistä kuvaa tai PDF:ää ei muokata. Se siirretään arkistoon ja nimetään uudelleen.
5. Aineisto säilytetään kuusi vuotta. Tietokanta ja Arkisto varmuuskopioidaan (vaihe 7).
6. Rahasummat käsitellään `Decimal`-tyyppinä, ei liukulukuina.

## Rakennusvaiheet
Tee yksi vaihe kerrallaan. Jokaisen vaiheen lopuksi: Valto testaa, sitten seuraava.

1. **Runko** ✅: projektirakenne, tietokanta, FastAPI-sivu, jossa voi kirjata tositteen käsin ja nähdä listan.
2. **Kuitin luenta** ✅: Saapuneet-kansion tiedostot listana → Claude lukee → hyväksyntänäkymä (kuva + muokattavat kentät) → hyväksy → arkistoon.
3. **Myyntilaskut** ✅: Invoicerin lasku-PDF:n luenta samalla periaatteella (tyyppi myynti, laskunumero talteen).
4. **Kilometripäiväkirja** ✅: lomake ja lista, vuoden summa.
5. **Raportit** ✅: Excel-vienti (kaikki tositteet, rivit, km-matkat), ALV-yhteenveto vuodelta (myynnin ALV, ostojen ALV, maksettava) OmaVeron vuosi-ilmoitusta varten, tulot ja menot kululajeittain veroilmoitusta varten.
6. **Tuonti aiemmasta palvelusta** ✅: vanhat tositteet CSV-viennistä, summat täsmäytetty aiempiin ALV-raportteihin. Kertakäyttöinen, poistettu tuonnin jälkeen.
7. **Varmuuskopio** ✅: yksi nappi tai komento, joka kopioi tietokannan ja arkiston pilvikansioon päivämäärällä.

Testit (pytest) ainakin ALV-laskennalle, summien tarkistukselle ja tositenumeroinnille.

## Suunnittelupäätökset
- **Maksuperuste**: kirjanpito ja ALV maksupäivän mukaan.
- Tositenumerot juoksevat vuosittain (2026-001, 2026-002 …). Numero annetaan hyväksyttäessä.
- ALV pyöristetään **rivikohtaisesti** sentteihin. Monirivisessä kuitissa summa voi poiketa kuitin omasta erittelystä sentin tai kaksi.
- Oma toiminimi ja Y-tunnus ovat .env-tiedostossa, ja niiden perusteella luenta erottaa omat myyntilaskut ostolaskuista.
- Hyvityslasku kirjataan myynniksi miinusmerkkisenä ja liitetään alkuperäiseen laskuun.
- Km-hinta, päivärahat, ALV-kannat ja ALV-kausi ovat vuosikohtaisia asetuksia.
- Lukitun vuoden tiedot on suojattu tietokannan liipaisimilla.
- ALV-kausi merkitään ilmoitetuksi OmaVero-ilmoituksen jälkeen. Luvut ja oikaisuhistoria tallennetaan, ja jälkikäteiset muutokset varoitetaan.
- Varmuuskopio otetaan napista tai komennolla. Palautus siirtää nykyiset tiedot ensin talteen.

## Työtapa jokaisessa vaiheessa
1. **Suunnittele**: kirjoita lyhyt suunnitelma (mitä tiedostoja, mitä näkymiä) ja näytä se Valtolle ennen koodausta.
2. **Toteuta** pienin askelin. Testit ja ruff ajetaan automaattisesti jokaisen muokkauksen jälkeen (hook). Korjaa virheet heti.
3. **Tarkasta**:
   - `kirjanpito-tarkastaja` jokaisen vaiheen lopuksi (säännöt, Decimal, numerointi).
   - `ui-arvioija` aina kun käyttöliittymä muuttui (kuvakaappaus Playwrightilla, vertailu DESIGN.md:hen ja `design/referenssit/`-kuviin).
   - `testaaja` kun laskentaa, tietokantaa tai tuontia muutettiin.
   - `kayttotestaaja` vaiheen lopuksi: käyttää sovellusta kuten Valto ja raportoi kitkakohdat.
   Korjaa tarkastajien löydökset ennen kuin vaihe on valmis.
4. **Commit**: pieni git-commit jokaisesta toimivasta askeleesta, selkeä suomenkielinen viesti.
5. **Valto testaa**: anna käynnistyskomento ja lista, mitä kokeilla.

## Skillit
- `vaihe`: jokaisen rakennusvaiheen työnkulku (suunnitelma → toteutus → tarkastukset → luovutus). Valto käynnistää sen esim. "/vaihe 1".
- `kirjanpito-saannot`: ALV-kannat, vähennysrajoitukset, km-korvaus ja päivärahat, tositteen vaatimukset, ilmoitusten rakenne. Lue aina ennen kirjanpitologiikan tai raporttien koodaamista.
- `kuitin-luenta`: Claude API -kutsun ohje ja tulosteen rakenne kuitin ja laskun lukemiseen. Kaikki luentaan liittyvä promptityö tehdään tämän skillin pohjalta, ja muutokset testataan `tests/kuitit/`-aineistolla.
- `vuodenvaihde`: tilikauden päättäminen, ALV-vuosi-ilmoituksen ja veroilmoituksen luvut, arkistointi, uuden vuoden asetukset.
- `frontend-design` (Anthropicin skill): käytä kaikessa UI-työssä yhdessä DESIGN.md:n kanssa. DESIGN.md voittaa ristiriidassa.

## Luennan tarkkuus
`tests/kuitit/` sisältää keksittyjä demokuitteja ja niiden oikeat luvut. Aja luentatesti aina kun promptia, mallia tai jäsennystä muutetaan, ja raportoi osumatarkkuus (kuinka monta kuittia meni täysin oikein). Tarkkuus ei saa heiketä.
- Lähtötaso 25.10.2026: 16/16 täysin oikein (claude-sonnet-5-5, keksityt demokuitit ja Invoicer-tyyliset demolaskut `tests/kuitit/demo-*`, luotu skriptillä `scripts/demokuitit.py`). Oikeat kuitit eivät kuulu gitiin.
