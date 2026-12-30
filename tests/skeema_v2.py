"""Tietokannan skeema versiossa 2 (ennen korvaa_tosite_id-saraketta), migraatiotestejä varten.

Kopioitu commitista ad73de3. Älä päivitä: tarkoitus on pitää vanha skeema muuttumattomana.
"""

SKEEMA_V2 = """
CREATE TABLE IF NOT EXISTS tositteet (
    id INTEGER PRIMARY KEY,
    vuosi INTEGER,
    tositenumero INTEGER,
    pvm TEXT NOT NULL,
    tyyppi TEXT NOT NULL CHECK (tyyppi IN ('myynti', 'osto', 'muu')),
    vastapuoli TEXT NOT NULL,
    kuvaus TEXT NOT NULL DEFAULT '',
    kululaji TEXT NOT NULL,
    maksupvm TEXT,
    laskunumero TEXT,
    tiedosto TEXT,
    lahde TEXT NOT NULL CHECK (lahde IN ('ai', 'käsin', 'tuonti')),
    tila TEXT NOT NULL CHECK (tila IN ('luonnos', 'hyväksytty', 'mitätöity')),
    hyvaksytty_aika TEXT,
    mitatoity_aika TEXT,
    mitatoinnin_syy TEXT,
    luotu_aika TEXT NOT NULL,
    UNIQUE (vuosi, tositenumero),
    CHECK (tila = 'luonnos' OR (vuosi IS NOT NULL AND tositenumero IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS tosite_rivit (
    id INTEGER PRIMARY KEY,
    tosite_id INTEGER NOT NULL REFERENCES tositteet (id),
    kuvaus TEXT NOT NULL DEFAULT '',
    veroton TEXT NOT NULL,
    alv_prosentti TEXT NOT NULL,
    alv_euro TEXT NOT NULL,
    verollinen TEXT NOT NULL,
    liiketoiminta_osuus INTEGER NOT NULL DEFAULT 100
        CHECK (liiketoiminta_osuus BETWEEN 0 AND 100)
);

CREATE TABLE IF NOT EXISTS km_matkat (
    id INTEGER PRIMARY KEY,
    pvm TEXT NOT NULL,
    lahto TEXT NOT NULL,
    kohde TEXT NOT NULL,
    km TEXT NOT NULL,
    tarkoitus TEXT NOT NULL,
    ajoneuvo TEXT NOT NULL DEFAULT '',
    luotu_aika TEXT NOT NULL
);

-- vuosi = 0: asetus, joka ei riipu vuodesta. arvo on JSONia.
CREATE TABLE IF NOT EXISTS asetukset (
    avain TEXT NOT NULL,
    vuosi INTEGER NOT NULL DEFAULT 0,
    arvo TEXT NOT NULL,
    PRIMARY KEY (avain, vuosi)
);

CREATE INDEX IF NOT EXISTS tosite_rivit_tosite ON tosite_rivit (tosite_id);

-- Hyväksyttyä tai mitätöityä tositetta ei poisteta (ehdoton sääntö 3).
CREATE TRIGGER IF NOT EXISTS tosite_ei_poistoa
BEFORE DELETE ON tositteet WHEN OLD.tila <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksyttyä tositetta ei voi poistaa. Mitätöi se.');
END;

-- Kerran annettu tositenumero ei muutu eikä vapaudu uudelleenkäyttöön.
CREATE TRIGGER IF NOT EXISTS tositenumero_pysyva
BEFORE UPDATE OF vuosi, tositenumero ON tositteet
WHEN OLD.tositenumero IS NOT NULL
    AND (NEW.tositenumero IS NOT OLD.tositenumero OR NEW.vuosi IS NOT OLD.vuosi)
BEGIN
    SELECT RAISE(ABORT, 'Tositenumeroa ei voi muuttaa.');
END;

-- Hyväksytyn tositteen sisältö on lukittu. Virhe korjataan mitätöimällä.
CREATE TRIGGER IF NOT EXISTS tosite_lukittu
BEFORE UPDATE OF pvm, tyyppi, vastapuoli, kuvaus, kululaji, laskunumero, tiedosto, lahde
ON tositteet WHEN OLD.tila <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksyttyä tositetta ei voi muuttaa. Mitätöi se ja tee uusi.');
END;

-- Maksupäivän saa merkitä hyväksyttyyn tositteeseen kerran (maksamaton → maksettu).
CREATE TRIGGER IF NOT EXISTS maksupvm_kerran
BEFORE UPDATE OF maksupvm ON tositteet
WHEN OLD.tila <> 'luonnos' AND OLD.maksupvm IS NOT NULL
    AND NEW.maksupvm IS NOT OLD.maksupvm
BEGIN
    SELECT RAISE(ABORT, 'Maksupäivä on jo merkitty. Mitätöi tosite ja tee uusi.');
END;

-- Tila etenee vain eteenpäin: luonnos → hyväksytty → mitätöity.
CREATE TRIGGER IF NOT EXISTS tila_eteenpain
BEFORE UPDATE OF tila ON tositteet
WHEN (OLD.tila = 'mitätöity' AND NEW.tila <> 'mitätöity')
    OR (OLD.tila = 'hyväksytty' AND NEW.tila = 'luonnos')
BEGIN
    SELECT RAISE(ABORT, 'Tositteen tilaa ei voi palauttaa.');
END;

CREATE TRIGGER IF NOT EXISTS rivit_lukittu_lisays
BEFORE INSERT ON tosite_rivit
WHEN (SELECT tila FROM tositteet WHERE id = NEW.tosite_id) <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksytyn tositteen rivejä ei voi muuttaa.');
END;

CREATE TRIGGER IF NOT EXISTS rivit_lukittu_muutos
BEFORE UPDATE ON tosite_rivit
WHEN (SELECT tila FROM tositteet WHERE id = OLD.tosite_id) <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksytyn tositteen rivejä ei voi muuttaa.');
END;

-- Riviä ei voi siirtää toiseen tositteeseen (esim. luonnokselta hyväksytylle).
CREATE TRIGGER IF NOT EXISTS rivit_ei_siirtoa
BEFORE UPDATE OF tosite_id ON tosite_rivit
WHEN NEW.tosite_id IS NOT OLD.tosite_id
BEGIN
    SELECT RAISE(ABORT, 'Riviä ei voi siirtää toiseen tositteeseen.');
END;

-- Jäljitettävyys: luonti- ja hyväksymisaika eivät muutu hyväksynnän jälkeen.
CREATE TRIGGER IF NOT EXISTS aikaleimat_lukittu
BEFORE UPDATE OF luotu_aika, hyvaksytty_aika ON tositteet
WHEN OLD.tila <> 'luonnos'
    AND (NEW.luotu_aika IS NOT OLD.luotu_aika OR NEW.hyvaksytty_aika IS NOT OLD.hyvaksytty_aika)
BEGIN
    SELECT RAISE(ABORT, 'Tositteen aikaleimoja ei voi muuttaa.');
END;

-- Mitätöinnin aika ja syy kirjataan kerran.
CREATE TRIGGER IF NOT EXISTS mitatointi_lukittu
BEFORE UPDATE OF mitatoity_aika, mitatoinnin_syy ON tositteet
WHEN OLD.tila = 'mitätöity'
    AND (NEW.mitatoity_aika IS NOT OLD.mitatoity_aika
         OR NEW.mitatoinnin_syy IS NOT OLD.mitatoinnin_syy)
BEGIN
    SELECT RAISE(ABORT, 'Mitätöinnin tietoja ei voi muuttaa.');
END;

CREATE TRIGGER IF NOT EXISTS rivit_lukittu_poisto
BEFORE DELETE ON tosite_rivit
WHEN (SELECT tila FROM tositteet WHERE id = OLD.tosite_id) <> 'luonnos'
BEGIN
    SELECT RAISE(ABORT, 'Hyväksytyn tositteen rivejä ei voi muuttaa.');
END;
"""
