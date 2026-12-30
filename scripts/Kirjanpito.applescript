-- VALTO.fi-käynnistin: käynnistää sovelluksen Terminal-ikkunaan ja avaa sen selaimeen.
-- Kun Terminal-ikkunan sulkee, sovellus sammuu (ei mitään pyörimään taustalle).
-- Jos sovellus on jo käynnissä, avaa vain selaimen.
--
-- Ohjelmaksi (Dockiin ja Spotlightiin):
--   osacompile -o ~/Applications/VALTO.fi.app scripts/Kirjanpito.applescript
-- Kuvake: scripts/kuvake.swift (ohje tiedoston alussa).

set projekti to "/Users/KAYTTAJA/Kirjanpito"
set osoite to "http://localhost:8000"

on kaynnissa()
	try
		do shell script "/usr/sbin/lsof -nP -i :8000 -sTCP:LISTEN -t"
		return true
	on error
		return false
	end try
end kaynnissa

if not kaynnissa() then
	tell application "Terminal"
		do script "cd " & quoted form of projekti & " && .venv/bin/uvicorn app.main:app --port 8000"
	end tell
	-- Odotetaan, että sovellus vastaa (enintään 15 s).
	repeat 30 times
		try
			do shell script "/usr/bin/curl -s -o /dev/null --max-time 1 " & osoite
			exit repeat
		end try
		delay 0.5
	end repeat
end if

open location osoite
