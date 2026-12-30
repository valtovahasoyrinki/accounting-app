# DESIGN.md – kirjanpitosovelluksen ulkoasu

Kaikki UI-työ noudattaa tätä tiedostoa. Jos jokin ei ole tässä määritelty, kysy Valtolta äläkä keksi omaa tyyliä.

## Referenssit
Valto pitää näiden sovellusten tuntumasta: **OP Mobiili, Instagram, MobilePay, Gmail**. Kuvakaappaukset kansiossa `design/referenssit/`. Katso ne ennen jokaista UI-muutosta.

Mitä niistä otetaan (periaatteet, ei brändiä):
- **OP Mobiili**: rahasummat ovat näkymän tärkein asia. Iso, selkeä numero, pieni selite. Tapahtumat listana, ei kortteina.
- **MobilePay**: yksi selvä päätoiminto per näkymä. Iso, varma pääpainike. Summa näkyy isona syöttövaiheessa.
- **Gmail**: tiivis, nopeasti silmäiltävä lista. Lukemattomat (tässä: hyväksymättömät) erottuvat lihavoinnilla, ei väreillä. Pikanäppäimet.
- **Instagram**: sisältö edellä, käyttöliittymä taustalla. Valkoinen pinta, ohuet erottimet, ei koristeita. Kuva saa olla iso.

Mitä EI oteta: OP:n oranssia, MobilePayn sinistä, logoja, kuvakkeita tai mitään, mikä tekisi sovelluksesta jonkun toisen näköisen.

### Konkreettiset havainnot kuvista (`design/referenssit/*.jpg`)
- **op-mobiili.jpg**: valkoinen pinta, osiot erotettu ohuilla viivoilla ja vaaleanharmaalla välillä. Rivi = nimi vasemmalla, summa oikealla, nuoli (›) klikattavissa riveissä. "Tulot / Menot" vierekkäin isoina lukuina selitteen alla. Korostusväri vain kuvakkeissa ja aktiivisessa välilehdessä, ei taustoina. Negatiiviset summat neutraalilla värillä miinusmerkillä.
- **mobilepay.jpg**: summa isona keskellä ennen vahvistusta. Yksi leveä, pyöreäpäinen päätoimintopainike näkymän alaosassa. Tapahtumalistassa saapuvat summat pienessä vihreässä merkissä "+25 €".
- **gmail.jpg**: pyöristetty hakukenttä listan yläpuolella. Listarivi: lähettäjä lihavoituna, esikatselu harmaalla, aika oikealla. Pienet määrämerkit ("12 new") rivin oikeassa reunassa. Pikatoiminto (Compose) kelluvana painikkeena.
- **instagram.jpg**: käyttöliittymä vetäytyy, sisältö (kuva) vie tilan. Navigaatio pelkillä ohuilla kuvakkeilla. Tästä otetaan vain hyväksyntänäkymän kuvan käsittely: iso, reunasta reunaan, ei kehyksiä.

## Värit
| Token | Arvo | Käyttö |
|---|---|---|
| `--tausta` | `#EEF1F8` | sivun tausta ja sivupalkki (ulkoasu A, 27.10.2026) |
| `--pinta` | `#FFFFFF` | sisältökortti, kentät |
| `--pinta-2` | `#F4F5F6` | hyväksyntänäkymän kuva-alue, rivin hover |
| `--viiva` | `#E3E5E8` | erottimet, kenttien reunat |
| `--teksti` | `#1C1E21` | leipäteksti, summat |
| `--teksti-2` | `#5E6369` | selitteet, päivämäärät |
| `--korostus` | `#0F5E6E` | päätoiminto (Hyväksy), aktiivinen navigaatio, linkit |
| `--varoitus` | `#9A5B00` | AI epävarma, summat eivät täsmää, vahvistusta vaativa huomautus (WCAG AA 5,4:1) |
| `--virhe` | `#C2382A` | virheet, mitätöity |
| `--ok` | `#1F7A4D` | hyväksytty-tila (vain pieni merkki, ei taustoja) |
| `--sininen` | `#22336B` | VALTO.fi-sanamerkki, sivupalkin tekstit ja aktiivinen valikko |
| `--sininen-vaalea` | `#E6E9F2` | sivupalkin aktiivisen kohdan ja vuosivalinnan tausta |

Toimintojen korostusväri on yksi (`--korostus`, päätoiminto ja linkit). Tummansininen `--sininen` on sovelluksen tunnusväri: vain sanamerkki ja sivupalkki (Valton päätös 23.10.2026). Poikkeus: etusivun kuukausikaaviossa tulot ovat tummansinisiä (`--kaavio-tulot` = `--sininen`) ja menot punaisia (`--kaavio-menot` = `--virhe`), tulos ohut tumma viiva (Valton päätös 27.10.2026). Tilat näytetään tekstillä ja pienellä merkillä, ei värillisillä laatikoilla. "Maksamatta" on harmaa (`--teksti-2`, paino 600), ei varoitusväri. Tumma tila: ei nyt.

## Typografia
- Fontti: järjestelmäfontti (`system-ui, -apple-system, "Segoe UI", sans-serif`). Macissa SF Pro, sama tuntuma kuin pankkisovelluksissa.
- Kaikki numerot: `font-variant-numeric: tabular-nums;` ja tasaus oikealle. Euromerkki summan perään välilyönnillä: `1 234,50 €` (suomalainen muotoilu, välilyönti tuhaterottimena, pilkku desimaalina).
- Asteikko: 13 / 15 / 17 / 22 / 34 px. Leipäteksti 15 px. Iso summa 34 px, painolla 600.
- Painot: 400 ja 600. Ei kursiivia korostuksena.

## Välistys ja muodot
- 4 px -asteikko: 4, 8, 12, 16, 24, 32, 48.
- Pyöristys: kentät ja toissijaiset painikkeet 8 px, kuvat 4 px. Päätoimintopainike (yksi per näkymä) on pyöreäpäinen kuten MobilePayssa. Hakukenttä pyöreäpäinen kuten Gmailissa. Listat ja taulukot eivät ole kortteja.
- Summien merkintä: tulot `+2 480,00 €` pienessä `--ok`-sävyisessä merkissä (MobilePay), menot neutraalilla tekstillä `−45,90 €` (OP).
- Klikattavat rivit päättyvät ohueen nuoleen (›) kuten OP:ssa.
- Varjo vain avautuvissa elementeissä (dialogi, valikko) sekä hentona sisältökortissa ja aktiivisessa valikkokohdassa. Ei varjoja listoissa.

## Rakenne
- Yläpalkki (104 px, ulkoasu A, Valton päätös 27.10.2026): tummansininen liukuväri (#17234F → `--sininen` → #34509F) ja päällä kuvio pienistä, eri suuntiin kääntyneistä V-kirjaimista (`app/static/v-kuvio.svg`, valkoinen 11 % peittävyydellä). Keskellä sanamerkki **VALTO.fi** valkoisena, 34 px, pehmeä varjo. Tyyli kuten tuonti.fi:n logossa: raskas (800) kursiivi, "VALTO" isoilla ja ".fi" pienillä kirjaimilla. Tämä on ainoa paikka, jossa kursiivi ja paino 800 ovat sallittuja. Ei tuonti.fi:n logoa, väriä #394D97 eikä muuta brändiä.
- Sisältö on valkoisella kortilla (pyöristys 18 px, hento varjo) vaalealla `--tausta`-pohjalla. Sivupalkki on läpinäkyvä; aktiivinen valikkokohta on valkoinen. Etusivun tunnusluvut tummansinisellä. Hyväksyntänäkymä on poikkeus: kuva ja paneeli koko leveydeltä ilman korttia.
- Sivupalkin tekstit, "Uusi tosite" ja aktiivinen valikkokohta tummansinisellä.
```
+----------+-------------------------------------------+
| Kirjanpito| Etusivu                                  |
|          |                                           |
| Etusivu  |  Odottaa hyväksyntää                      |
| Saapuneet|  3 tositetta                              |
| Tositteet|                                           |
| Km-päivä-|  Tositteet tänä vuonna        Viimeisimmät |
|  kirja   |  ------------------------------------------|
| Raportit |  03.11.  Bauhaus      Työkalut    45,90 € |
|          |  01.11.  Malli (myynti)          2 480,00 € |
+----------+-------------------------------------------+
```
- Vasen sivupalkki kuten Gmailissa, sisältö vasemmalle tasattuna. Saapuneet-kohdassa määrämerkki hyväksymättömistä.
- Etusivun yläosa kuten OP:n "Omat raha-asiat": Tulot, Menot ja ALV maksettava vierekkäin isoina lukuina, selite yläpuolella pienellä.
- Heti tunnuslukujen alla kuukausikaavio: yksi pylväs per kuukausi, tulot nollaviivasta ylös ja menot alas, ulkopää pyöristetty. Tulos pehmeänä käyränä, piste pylvään keskellä. Kuukauden luvut vihjeenä hiirellä ja fokuksella (nuolinäppäimet), taulukkona avattavassa osiossa.
- Listat: rivi = päivä, vastapuoli (lihavoitu jos hyväksymätön), kululaji harmaalla, summa oikealla. Rivin korkeus 44 px.
- Tositelistan yläpuolella pyöreäpäinen hakukenttä (vastapuoli, kuvaus, summa).

## Hyväksyntänäkymä (sovelluksen tärkein näkymä)
Tähän käytetään design-panostus, muu pysyy hillittynä.
```
+---------------------------+------------------------+
|                           | Bauhaus                |
|     kuitin kuva           | 03.11.2026             |
|     (zoomattava)          |                        |
|                           | Työkalut          v    |
|                           |                        |
|                           | 25,5 %    36,57  9,33  |
|                           | ---------------------- |
|                           | Yhteensä     45,90 €   |
|                           |                        |
|                           | [  Hyväksy  ]  Ohita   |
+---------------------------+------------------------+
```
- Kuva vasemmalla isona, kentät oikealla.
- AI:n epävarmat kentät: `--varoitus`-värinen vasen reunaviiva ja lyhyt selite ("Tarkista päivämäärä"). Ei ponnahdusikkunoita.
- Summa-ristiriita näkyy suoraan summarivin alla.
- Pikanäppäimet: Enter = Hyväksy, Esc = Ohita, j/k = seuraava/edellinen (kuten Gmail).
- Hyväksynnän jälkeen seuraava tosite aukeaa heti.

## Kirjoitettu teksti
- Suomeksi, lyhyesti, aktiivimuodossa. Painike kertoo tarkalleen mitä tapahtuu: "Hyväksy", "Mitätöi", "Vie Exceliin".
- Sama sana koko polun ajan: painike "Hyväksy" → ilmoitus "Hyväksytty".
- Tyhjä tila ohjaa toimintaan: "Ei uusia kuitteja. Kuvaa kuitti puhelimella Saapuneet-kansioon."
- Virheviesti kertoo mitä tapahtui ja mitä tehdä. Ei anteeksipyyntöjä.

## Kielletyt (geneerisen AI-ulkoasun tunnusmerkit)
- Liukuvärit, lasiefektit, violetti-sininen paletti, kermanvalkoinen tausta terrakotan kanssa.
- Kaikki sisältö samanlaisiin pyöristettyihin kortteihin varjoineen.
- Isot KAPITEELI-otsikot sisällön yläpuolella, emojit otsikoissa, "→" painikkeiden perässä.
- Numeroidut merkit (01 / 02 / 03), ellei sisältö ole oikeasti järjestys.
- Sisääntuloanimaatiot osioille. Liike vain käyttäjän toiminnon seurauksena (esim. hyväksytty rivi liukuu pois).
- Valmiit UI-kirjastot (Bootstrap, Tailwind-komponentit, Material).

## Laatutaso
- Näppäimistöllä käytettävä, näkyvä fokus.
- Kontrasti WCAG AA.
- Toimii 1280 px leveydellä ja kapeampana (1024 px).
- Jokaisen UI-muutoksen jälkeen kuvakaappaus Playwrightilla ja vertailu tähän tiedostoon (ui-arvioija-agentti).
