// Pienet selaintoiminnot: pikanäppäimet ja uuden tositteen lomakkeen apurit.
// Kaikki laskenta tehdään palvelimella (Decimal), ei täällä.

function poistaRivi(painike) {
  const rivit = document.getElementById("rivit");
  const rivi = painike.closest(".tositerivi");
  if (rivit.querySelectorAll(".tositerivi").length > 1) {
    rivi.remove();
  } else {
    rivi.querySelectorAll("input[type=text]").forEach((kentta) => {
      kentta.value = kentta.name === "rivi_osuus" ? "100" : "";
    });
  }
  htmx.trigger("#tositelomake", "change");
}

function paivitaTyyppi(lomake) {
  const tyyppi = lomake.querySelector("input[name=tyyppi]:checked")?.value;
  // Myynnille tulolajit, ostolle menolajit, muulle muu-lajit.
  const lajiTyypille = { myynti: "tulo", osto: "meno", muu: "muu" };
  const valinta = lomake.querySelector("select[name=kululaji]");
  for (const vaihtoehto of valinta.options) {
    const laji = vaihtoehto.dataset.laji;
    if (!laji) continue;
    const sopii = lajiTyypille[tyyppi] === laji;
    vaihtoehto.hidden = !sopii;
    vaihtoehto.disabled = !sopii;
  }
  if (valinta.selectedOptions[0]?.disabled) valinta.value = "";
  if (tyyppi === "myynti" && !valinta.value) valinta.value = "Myyntitulot";

  lomake.querySelectorAll("[data-tyyppi-kentta]").forEach((el) => {
    el.hidden = !el.dataset.tyyppiKentta.split(" ").includes(tyyppi);
  });
  // Muu-tositteessa ei ole ALV:tä (palvelin pakottaa saman).
  if (tyyppi === "muu") {
    lomake.querySelectorAll("select[name=rivi_alv]").forEach((kanta) => {
      kanta.value = "0";
    });
  }
  lomake.querySelectorAll("[data-tyyppi-ohje]").forEach((el) => {
    el.hidden = el.dataset.tyyppiOhje !== tyyppi;
  });
}

// Uudet rivit (Lisää rivi, päivämäärän vaihto) saavat tyypin mukaiset kentät.
document.addEventListener("htmx:afterSwap", () => {
  const lomake = document.getElementById("tositelomake");
  if (lomake) paivitaTyyppi(lomake);
});

// Peruuta- ja Esc sulkevat avatun lisätoiminnon (mitätöinti, vuoden lukitus).
document.addEventListener("click", (tapahtuma) => {
  const painike = tapahtuma.target.closest("[data-sulje-details]");
  if (painike) painike.closest("details").open = false;
});
document.addEventListener("keydown", (tapahtuma) => {
  if (tapahtuma.key !== "Escape") return;
  const avatut = document.querySelectorAll("details[open]:not(.paneeli__lisaa)");
  avatut.forEach((avattu) => {
    avattu.open = false;
    avattu.querySelector("summary")?.focus();
  });
  if (avatut.length) tapahtuma.preventDefault();
});

// Hyväksyntänäkymä (DESIGN.md): Enter = Hyväksy, Esc = Ohita, j/k = seuraava/edellinen.
// Esc kentässä vain poistuu kentästä, jotta keskeneräinen muokkaus ei katoa vahingossa.
document.addEventListener("keydown", (tapahtuma) => {
  const nakyma = document.querySelector("[data-hyvaksynta]");
  if (!nakyma || tapahtuma.defaultPrevented) return;
  if (tapahtuma.metaKey || tapahtuma.ctrlKey || tapahtuma.altKey) return;
  const kentassa = tapahtuma.target.closest("input, textarea, select, [contenteditable]");
  const siirry = (valitsin) => {
    const linkki = nakyma.querySelector(valitsin);
    if (linkki) window.location.href = linkki.href;
  };
  if (tapahtuma.key === "Escape") {
    tapahtuma.preventDefault();
    if (kentassa) tapahtuma.target.blur();
    else siirry("[data-ohita]");
    return;
  }
  if (kentassa) return;
  if (tapahtuma.key === "Enter" && !tapahtuma.target.closest("button, a, summary")) {
    tapahtuma.preventDefault();
    document.getElementById("tositelomake")?.requestSubmit();
  } else if (tapahtuma.key === "j") {
    siirry("[data-seuraava]");
  } else if (tapahtuma.key === "k") {
    siirry("[data-edellinen]");
  }
});

// "Ei tosite" avaa hylkäyksen vahvistuksen sivun alareunassa.
document.addEventListener("click", (tapahtuma) => {
  if (!tapahtuma.target.closest("[data-avaa-hylkays]")) return;
  tapahtuma.preventDefault();
  const hylkays = document.getElementById("hylkays");
  hylkays.open = true;
  hylkays.scrollIntoView({ behavior: "smooth", block: "center" });
  hylkays.querySelector("button[type=submit]")?.focus();
});

// Kuitin kuvan suurennus: klikkaus vaihtaa koko kuvan ja kaksinkertaisen koon välillä.
document.addEventListener("click", (tapahtuma) => {
  const zoom = tapahtuma.target.closest("[data-zoom]");
  if (zoom) zoom.closest("[data-kuitti]").classList.toggle("kuitti--suurennettu");
});

document.addEventListener("DOMContentLoaded", () => {
  const lomake = document.getElementById("tositelomake");
  if (lomake) {
    paivitaTyyppi(lomake);
    lomake.querySelectorAll("input[name=tyyppi]").forEach((valinta) => {
      valinta.addEventListener("change", () => {
        paivitaTyyppi(lomake);
        // Myyntilasku maksetaan yleensä myöhemmin: maksupäivä tyhjäksi oletuksena.
        const maksupvm = lomake.querySelector("input[name=maksupvm]");
        if (valinta.value === "myynti" && valinta.checked) maksupvm.value = "";
      });
    });
    // Kun päivämäärä vaihtuu ja maksupäivä oli sama, maksupäivä seuraa mukana.
    const pvm = lomake.querySelector("input[name=pvm]");
    const maksupvm = lomake.querySelector("input[name=maksupvm]");
    let edellinen = pvm.value;
    pvm.addEventListener("change", () => {
      if (maksupvm.value === edellinen) maksupvm.value = pvm.value;
      edellinen = pvm.value;
    });
  }
});

// Pikanäppäimet kuten Gmailissa: n = uusi tosite, / = haku.
document.addEventListener("keydown", (tapahtuma) => {
  const kohde = tapahtuma.target;
  const kirjoittaa = kohde.closest("input, textarea, select, [contenteditable]");
  if (kirjoittaa || tapahtuma.metaKey || tapahtuma.ctrlKey || tapahtuma.altKey) return;
  if (tapahtuma.key === "n") {
    tapahtuma.preventDefault();
    window.location.href = "/tositteet/uusi";
  } else if (tapahtuma.key === "/") {
    const haku = document.getElementById("haku");
    tapahtuma.preventDefault();
    if (haku) haku.focus();
    else window.location.href = "/tositteet";
  }
});

// Saapuneet: valittu tiedosto lähetetään heti, ei erillistä Lähetä-painiketta.
document.addEventListener("change", (tapahtuma) => {
  const kentta = tapahtuma.target.closest("[data-laheta-valittaessa]");
  if (kentta && kentta.files.length) kentta.form.submit();
});

// Etusivun kuukausikaavio: vihje hiirellä ja fokuksella, nuolinäppäimet kuukaudesta toiseen.
// Luvut tulevat palvelimelta valmiiksi muotoiltuina (data-attribuutit), täällä ei lasketa.
document.querySelectorAll("[data-kaavio]").forEach((alue) => {
  const svg = alue.querySelector("svg");
  const vihje = alue.querySelector(".kaavio__vihje");
  const kuukaudet = [...alue.querySelectorAll(".kaavio__kk[tabindex]")];
  const leveys = Number(svg.getAttribute("viewBox").split(" ")[2]);
  const vuosi = alue.dataset.vuosi;
  const paneeli = document.getElementById("kuukausi");
  let aktiivinen = null;

  // Kuukauden klikkaus tai Enter avaa sen tositteet kaavion alle; sama uudelleen sulkee.
  // Osoite päivittyy (?kk=3), joten sivun päivitys ja Takaisin-painike säilyttävät valinnan.
  const valitse = (kk) => {
    kuukaudet.forEach((muu) => {
      const valittu = muu === kk;
      muu.classList.toggle("kaavio__kk--valittu", valittu);
      muu.setAttribute("aria-expanded", String(valittu));
    });
  };
  const avaa = (kk) => {
    valitse(kk);
    history.replaceState(null, "", `/?vuosi=${vuosi}&kk=${kk.dataset.kk}`);
    htmx
      .ajax("GET", `/kuukausi?vuosi=${vuosi}&kk=${kk.dataset.kk}`, { target: "#kuukausi", swap: "innerHTML" })
      .then(() => paneeli.firstElementChild?.scrollIntoView({ block: "nearest", behavior: "smooth" }));
  };
  const sulje = () => {
    const kk = kuukaudet.find((k) => k.classList.contains("kaavio__kk--valittu"));
    valitse(null);
    paneeli.replaceChildren();
    history.replaceState(null, "", `/?vuosi=${vuosi}`);
    kk?.focus();
  };
  const vaihda = (kk) => (kk.classList.contains("kaavio__kk--valittu") ? sulje() : avaa(kk));
  paneeli.addEventListener("click", (tapahtuma) => {
    if (tapahtuma.target.closest("[data-sulje-kuukausi]")) sulje();
  });
  paneeli.addEventListener("keydown", (tapahtuma) => {
    if (tapahtuma.key === "Escape" && paneeli.firstElementChild) {
      tapahtuma.preventDefault();
      sulje();
    }
  });

  const rivi = (nimi, arvo, merkki) => {
    const el = document.createElement("div");
    el.className = "kaavio__vihje-rivi" + (merkki ? "" : " kaavio__vihje-rivi--tulos");
    if (merkki) {
      const m = document.createElement("span");
      m.className = "kaavio__merkki kaavio__merkki--" + merkki;
      el.append(m);
    }
    const n = document.createElement("span");
    n.textContent = nimi;
    const a = document.createElement("span");
    a.textContent = arvo;
    el.append(n, a);
    return el;
  };

  const korosta = (kk) => {
    if (aktiivinen) {
      aktiivinen.classList.remove("kaavio__kk--aktiivinen");
      const piste = svg.querySelector(`.kaavio__piste[data-kk="${aktiivinen.dataset.kk}"]`);
      piste?.classList.remove("kaavio__piste--aktiivinen");
      piste?.setAttribute("r", piste.classList.contains("kaavio__piste--tyhja") ? 2.5 : 4);
    }
    aktiivinen = kk;
    alue.classList.toggle("kaavio__alue--valittu", Boolean(kk));
    if (!kk) return;
    kk.classList.add("kaavio__kk--aktiivinen");
    const piste = svg.querySelector(`.kaavio__piste[data-kk="${kk.dataset.kk}"]`);
    piste?.classList.add("kaavio__piste--aktiivinen");
    piste?.setAttribute("r", 6);
  };

  const nayta = (kk) => {
    korosta(kk);
    const otsikko = document.createElement("div");
    otsikko.className = "kaavio__vihje-otsikko";
    otsikko.textContent = kk.dataset.nimi;
    vihje.replaceChildren(
      otsikko,
      rivi("Tulot", kk.dataset.tulot, "tulot"),
      rivi("Menot", kk.dataset.menot, "menot"),
      rivi("Tulos", kk.dataset.tulos, null),
    );
    vihje.hidden = false;
    // Vihje kuukauden pylvään yläpuolelle, kärki kohti pylvään keskikohtaa.
    const mittakaava = svg.getBoundingClientRect().width / leveys;
    const x = Number(kk.dataset.x) * mittakaava;
    const huippu = Number(kk.dataset.huippu) * mittakaava;
    const vasen = Math.min(Math.max(0, x - vihje.offsetWidth / 2), alue.clientWidth - vihje.offsetWidth);
    vihje.style.left = vasen + "px";
    vihje.style.top = huippu - vihje.offsetHeight - 14 + "px";
    vihje.style.setProperty("--karki", x - vasen + "px");
  };

  const piilota = () => {
    vihje.hidden = true;
    korosta(null);
  };

  kuukaudet.forEach((kk, i) => {
    kk.addEventListener("mouseenter", () => nayta(kk));
    // Hiiren poistuessa vihje palaa fokusoituun kuukauteen, jos sellainen on.
    kk.addEventListener("mouseleave", () => {
      const fokus = document.activeElement;
      if (kuukaudet.includes(fokus)) nayta(fokus);
      else piilota();
    });
    kk.addEventListener("click", () => vaihda(kk));
    kk.addEventListener("focus", () => nayta(kk));
    kk.addEventListener("blur", piilota);
    kk.addEventListener("keydown", (tapahtuma) => {
      if (tapahtuma.key === "Enter" || tapahtuma.key === " ") {
        tapahtuma.preventDefault();
        vaihda(kk);
        return;
      }
      if (tapahtuma.key === "Escape" && kk.classList.contains("kaavio__kk--valittu")) {
        tapahtuma.preventDefault();
        sulje();
        return;
      }
      const siirrot = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: kuukaudet.length - 1 };
      if (!(tapahtuma.key in siirrot)) return;
      const kohde = kuukaudet[siirrot[tapahtuma.key]];
      tapahtuma.preventDefault();
      if (!kohde) return;
      kk.tabIndex = -1;
      kohde.tabIndex = 0;
      kohde.focus();
    });
  });
});
