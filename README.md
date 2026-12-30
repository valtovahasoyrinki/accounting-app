# Accounting application

A bookkeeping app I built for my own sole proprietorship in Finland. I take a photo of a receipt, the Claude API reads the details, and I check and approve the entry before it is saved.

The user interface, code comments and project instructions are in Finnish.

![Approval view: receipt on the left, fields read by Claude on the right](docs/hyvaksynta.png)

*All data in the screenshots and in this repository is made up. The approval view is pre-filled from the expected values of a demo receipt.*

## What it does

- Reads receipts and invoices (JPG, HEIC, PDF) with the Claude API and marks the fields it is unsure about
- Checks that rows, VAT and total add up, and warns if they do not
- Never saves an AI reading as approved without a person approving it
- Numbers entries without gaps. An approved entry cannot be deleted, only voided
- Calculates VAT per period and groups income and expenses for the tax return
- Keeps a mileage log, exports to Excel, and makes and restores backups
- Runs only on my own computer

![Front page](docs/etusivu.png)

## How it was built

I am not a professional developer. I defined what the app should do, made the decisions and tested each phase. Claude Code wrote most of the code.

The project instructions are part of the repository, because they are a large part of the work:

- [`CLAUDE.md`](CLAUDE.md): rules that must never be broken, data model, build phases
- [`.claude/agents`](.claude/agents): four agents that write tests, check the code against the accounting rules, review the interface and try the app like a user
- [`.claude/skills`](.claude/skills): accounting rules, receipt reading and the workflow of a build phase
- [`DESIGN.md`](DESIGN.md): rules for the interface

## Receipt reading test

`tests/kuitit` has 16 made-up receipts and invoices with the correct answers: crooked and dark photos, a long receipt, several VAT rates, a card slip, a credit note. On 25 October 2026 all 16 were read fully correctly (claude-sonnet-5-5). They are easier than worn real-life receipts, so the result is a baseline and not a promise.

## Tech

Python, FastAPI, Jinja2, HTMX, SQLite, openpyxl, Claude API, pytest.

## Try it

Needs Python 3.12 or newer. An API key is needed only for reading receipts.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python scripts/testidata.py
KIRJANPITO_DB=data/testi.db .venv/bin/uvicorn app.main:app --port 8001
```

Open http://localhost:8001. Run the tests with `.venv/bin/pytest -m "not luenta"`.

To read receipts, copy `.env.esimerkki` to `.env` and add your own key.

## About this copy

This is a cleaned copy of a private repository, so the commit history is not included. The tax rules are from 2026 and written for my own use. They are not tax advice.
