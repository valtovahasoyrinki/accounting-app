---
name: vuodenvaihde
description: Tilikauden päättäminen ja uuden vuoden aloitus. Käytä kun Valto pyytää vuodenvaihteen töitä, ALV-vuosi-ilmoituksen lukuja tai veroilmoituksen lukuja, tai tammi–helmikuussa kun hän avaa sovelluksen.
---

# Vuodenvaihde

Tee vaiheet järjestyksessä ja näytä tulos Valtolle jokaisen jälkeen. Älä lähetä tai täytä mitään OmaVerossa: Valto tekee ilmoitukset itse.

## 1. Tarkista, että vuosi on täydellinen
- Saapuneet-kansiossa ei ole käsittelemättömiä tositteita vuodelta.
- Ei luonnos-tilaisia tositteita.
- Tositenumerot aukottomia (lista puuttuvista, jos on).
- Kilometripäiväkirja: jokaisella matkalla tarkoitus.
- Myyntilaskut: vertaa Invoicerin laskulistaan (Valto vie listan Invoicerista). Puuttuvat ja ylimääräiset näytetään.

## 2. ALV-vuosi-ilmoitus (määräaika helmikuun loppu)
- Aja ALV-yhteenveto (skill `kirjanpito-saannot`, kohta ALV-vuosi-ilmoitus).
- Vertaa: myynnin ALV vs. Invoicerin laskujen ALV-summa. Ero näytetään.
- Tulosta luvut samassa järjestyksessä kuin OmaVeron lomake, jotta Valto voi kopioida ne suoraan.

## 3. Veroilmoituksen luvut
- Tulot ja menot kululajeittain verottomina.
- Km-korvaukset ja päivärahat yhteensä (vuoden euromäärillä asetuksista).
- Avoimet kysymykset listana (vähennyskelpoisuus, YEL).

## 4. Arkistointi
- Excel-vienti koko vuodesta: `vienti/<vuosi>_kirjanpito.xlsx`.
- ALV- ja veroilmoitusraportit PDF:nä tai Excelinä samaan kansioon.
- Varmuuskopio (vaihe 7): tietokanta, Arkisto/<vuosi>, vienti/<vuosi>_*.
- Kerro Valtolle, mihin asti aineisto on säilytettävä (vuosi + 6).

## 5. Uusi vuosi
- Tarkista vero.fi:stä uuden vuoden ALV-kannat, km-korvaus ja päivärahat. Päivitä asetuksiin uuden vuoden rivit (vanhojen vuosien arvot jäävät).
- Päivitä skillin `kirjanpito-saannot` luvut ja tarkistuspäivä.
- Tositenumerointi: jatkuuko juoksevana vai alkaako alusta? Kysy Valtolta ensimmäisellä kerralla ja kirjaa päätös CLAUDE.md:hen.
- Luo `Arkisto/<uusi vuosi>/`.
