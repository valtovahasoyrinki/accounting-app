# Luentatestin kuitit

Tähän 10–15 oikeaa kuittia tai laskua, joilla mitataan, kuinka hyvin kuitin luenta osuu oikeaan.

## Mitä kuitteja
Valitse vaihtelua:
- tavallinen kauppa (S-market, K-Rauta, Bauhaus)
- huoltoasema (polttoaine + kauppatavara, mahdollisesti eri ALV-kannat)
- ravintola tai kahvila
- verkkokaupan PDF-lasku
- Invoicerin myyntilasku-PDF
- rypistynyt, vino tai huonosti valaistu kuva
- pitkä kuitti, jossa paljon rivejä
- pelkkä korttitosite (luennan pitää merkitä se epävarmaksi)

## Tiedostot
Jokaiselle kuitille kaksi tiedostoa samalla nimellä:
- `bauhaus-1.jpg` (tai .pdf)
- `bauhaus-1.json`: oikeat arvot. Rakenne on kuvattu skillissä `kuitin-luenta`. Claude Code voi tehdä JSONin luonnoksen, mutta Valto tarkistaa luvut kuitista ennen tallentamista.

Kansio on gitin ulkopuolella (.gitignore), koska kuitit ovat oikeaa dataa.

## Demokuitit
`demo-*`-tiedostot ovat keksittyjä kuitteja, jotka luodaan komennolla
`.venv/bin/python scripts/demokuitit.py`. Ne ovat gitissä, oikeat kuitit eivät.
Luentatesti: `.venv/bin/pytest -m luenta -s` (maksaa, noin 2 senttiä per kuitti).
