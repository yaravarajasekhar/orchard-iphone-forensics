# Indicator files for the spyware checks

Orchard's **Spyware checks** page compares a backup against published indicators of compromise
(domains, process names, file paths, e-mail addresses, app IDs, configuration-profile IDs and file
hashes). The indicators are STIX 2 files. Orchard reads them from two places:

1. **This folder** (`orchard/iocs/`): the snapshot listed in `sources.json`.
2. **The case folder** (`CASE/iocs/`): files the examiner imports on the Spyware checks page. Each
   import is copied into the case, hashed (SHA-256) and written to the audit log.

Orchard never downloads indicators by itself and never goes online during a check. Every check run
records, in the audit log, the SHA-256 of each indicator file it used and one SHA-256 over all of them.

## Getting the snapshot

The files are not stored in the source tree. Download them once, on a computer with internet access:

```powershell
python tools\fetch_iocs.py
```

The script downloads each file listed in `sources.json` and refuses any file whose SHA-256 differs
from the pinned value. To take newer versions on purpose, run `python tools\fetch_iocs.py --latest`.
It saves the files anyway and writes their new hashes to `iocs/sources.lock.json`. Those hashes
then appear in the audit log of every check.

## Sources and licences

| Folder | Source | Licence | Attribution |
|---|---|---|---|
| `mvt-indicators/` | [mvt-project/mvt-indicators](https://github.com/mvt-project/mvt-indicators) at commit `b22ddf05e1a31e7732b8895676987c5c3482ef65` (2026-08-27): Predator, RCS Lab, Quadream KingSpawn, Operation Triangulation, WyrmSpy/DragonEgg, EagleMsgSpy, Candiru, Cellebrite, DarkSword, Coruna, Morpheus, BTMOB, Spyrtacus, ResidentBat | MIT (copy saved as `mvt-indicators/LICENSE`) | MVT project and the research groups each file names |
| `amnesty/` | [AmnestyTech/investigations](https://github.com/AmnestyTech/investigations): NSO Group Pegasus (2021-07-18), Android campaign (2023-03-29), Wintego Helios (2024-05-02), NoviSpy Serbia (2024-12-16) | CC-BY ([licence](https://creativecommons.org/licenses/by/2.0/), as linked from the repository README) | Indicators by Amnesty International Security Lab |
| `stalkerware/` | [AssoEchap/stalkerware-indicators](https://github.com/AssoEchap/stalkerware-indicators) `generated/stalkerware.stix2` | CC BY 4.0 ([licence](https://creativecommons.org/licenses/by/4.0/)) | Stalkerware indicators by Echap |

Not included: Citizen Lab's
[malware-indicators](https://github.com/citizenlab/malware-indicators) are CC BY-NC-SA 4.0. Import them
per case if your use is non-commercial and you accept the share-alike terms.

## About the checks

The checks are Orchard's own code, written from the public descriptions of the methods. No MVT
code is used, because MVT's licence (MVT License 1.1, section 3.0) allows use only with the device
owner's informed consent. A match is a lead for an expert to examine, not proof of infection. Most
indicators expire as infrastructure changes, so no match does not mean the phone is clean.
