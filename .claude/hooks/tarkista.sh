#!/usr/bin/env bash
# Ajetaan jokaisen Edit/Write-muokkauksen jälkeen.
# Python-tiedoston muutoksen jälkeen: ruff + nopeat testit (ei maksullisia luentatestejä).
# Epäonnistuminen palautetaan Claudelle (exit 2), jotta virhe korjataan heti.

syote="$(cat)"
tiedosto="$(printf '%s' "$syote" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("tool_input",{}).get("file_path",""))' 2>/dev/null)"

case "$tiedosto" in
  *.py) ;;
  *) exit 0 ;;
esac

cd "$CLAUDE_PROJECT_DIR" || exit 0
virheet=""

# Työkalut ensisijaisesti projektin virtuaaliympäristöstä, muuten PATH:ista.
if [ -x .venv/bin/ruff ]; then ruff_komento=".venv/bin/ruff"
elif command -v ruff >/dev/null 2>&1; then ruff_komento="ruff"
else ruff_komento=""; fi

if [ -x .venv/bin/pytest ]; then pytest_komento=".venv/bin/pytest"
elif command -v pytest >/dev/null 2>&1; then pytest_komento="pytest"
else pytest_komento=""; fi

if [ -z "$ruff_komento" ] || [ -z "$pytest_komento" ]; then
  echo "Varoitus: ruff tai pytest puuttuu. Aja: .venv/bin/pip install -r requirements-dev.txt" >&2
fi

if [ -n "$ruff_komento" ]; then
  if ! tulos="$($ruff_komento check "$tiedosto" 2>&1)"; then
    virheet+=$'ruff löysi ongelmia:\n'"$tulos"$'\n'
  fi
fi

if [ -d tests ] && [ -n "$pytest_komento" ]; then
  tulos="$($pytest_komento -q -x -m "not luenta" 2>&1)"
  koodi=$?
  # 5 = testejä ei löytynyt, se ei ole virhe alkuvaiheessa
  if [ $koodi -ne 0 ] && [ $koodi -ne 5 ]; then
    virheet+=$'Testit epäonnistuivat:\n'"$(printf '%s' "$tulos" | tail -n 40)"$'\n'
  fi
fi

if [ -n "$virheet" ]; then
  printf '%s' "$virheet" >&2
  exit 2
fi
exit 0
