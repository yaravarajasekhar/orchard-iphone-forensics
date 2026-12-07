# Contributing to Orchard

Thanks for helping. Orchard is used on real cases, so a few rules are firm.

## Ground rules

1. **Evidence is read-only.** Nothing may write inside `CASE/acquisition/`. The self-test checks this.
2. **Everything is logged.** Every output, device action and network request goes in the case's audit log;
   every export records its SHA-256.
3. **Never guess.** Check that a column exists before reading it; show codes whose meaning is not published
   as stored. Cite the source (iLEAPP module, paper, vendor document) of every field you decode.
4. **No new dependencies.** Standard library plus `cryptography` (and `pymobiledevice3` for devices).
   Python 3.9 compatible.
5. **Plain words in the UI.** Examiners, not programmers, read it.
6. **Synthetic data only** in tests, screenshots and issues. Never commit case data or passwords.

## Getting started

```bash
git clone https://github.com/yaravarajasekhar/orchard-iphone-forensics
cd orchard-iphone-forensics
pip install cryptography pillow
python -m unittest discover -s tests     # unit tests
python -m orchard selftest               # known-answer test
python -m orchard --demo                 # app with a simulated iPhone
```

GUI checks (need Playwright and Chromium): `tools/app_gui_audit.py` and `tools/wa_gui_audit.py`.
Speed: `tools/make_big_case.py` builds a 300,000-message case and `tools/bench_all.py` times every page.

## Pull requests

- One change per pull request, with a test that fails without it.
- Run the unit tests and the self-test before you push.
- For a new parser, add its tables to `orchard/synthetic_device.py` so tests can exercise it.
