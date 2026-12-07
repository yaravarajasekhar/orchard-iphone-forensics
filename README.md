<div align="center">

# Orchard

### iPhone forensic acquisition and analysis

![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-555)
![Runs locally](https://img.shields.io/badge/runs-locally-2ea44f)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**Acquisition · WhatsApp and iMessage · 20+ iOS artifacts · deleted-record recovery · reports and exports**

[Features](#features) · [Installation](#installation) · [Usage](#usage) · [Screenshots](#screenshots) · [Guide](docs/GUIDE.md)

</div>

<br>

![WhatsApp chat with record details](docs/screenshots/20-whatsapp.png)

Orchard acquires an iPhone over USB, or opens an existing iTunes/Finder backup, parses messages and app
data, and lets you review, search and report on it in the browser. It runs entirely on the examiner's
computer. Acquired files are hashed and every action is recorded in a hash-chained audit log.

## Features

**Acquisition**
- Logical and advanced-logical acquisition via [pymobiledevice3](https://github.com/doronz88/pymobiledevice3):
  backup, media, crash logs, sysdiagnose
- Encrypted backups, including a temporary backup password that is set, logged and removed
- Incremental updates of an existing backup
- Per-app coverage: what each installed app actually left in the backup
- MD5 and SHA-256 of every acquired file

**Analysis**
- WhatsApp (`ChatStorage.sqlite`): chats as they appear in the app, replies, reactions, forwards, deleted
  messages, calls, polls, media, groups, contacts, links, locations and documents; retrieval of media
  that is no longer on the device from WhatsApp's servers, using the key stored on the device
- iMessage, SMS and RCS: `attributedBody` text, edits and unsends, WAL-only and Recently Deleted messages
- Calls, contacts, Safari, Notes, Photos, Calendar, Reminders, Voicemail, Voice Memos, Maps, Health,
  Wi-Fi, accounts, apps, permissions, data usage, Bluetooth and SIM history
- Global search, timeline, keyword lists, people across apps, offline location map, bookmarks and tags
- Deleted-record recovery from SQLite WAL, free pages and freelists; comparison of two backups
- File browser with SQLite, plist and hex viewers

**Reporting**
- HTML report that prints to PDF, with case details, hashes and the audit log
- CSV, XLSX, JSON, KML, ICS and VCF exports; WhatsApp chats as HTML, TXT, CSV and JSON
- Evidence package (ZIP) with a SHA-256 manifest

Every record links back to its source file, table and row.

## Installation

Python 3.9 or later.

```bash
git clone https://github.com/yaravarajasekhar/orchard-iphone-forensics
cd orchard-iphone-forensics
pip install cryptography pymobiledevice3
```

To acquire from an iPhone, the computer also needs Apple's USB service:

- **Windows:** install *Apple Devices* (or iTunes) from the Microsoft Store.
- **macOS:** nothing extra; it is built in.
- **Linux:** install `usbmuxd` (for example `sudo apt install usbmuxd`).

Opening an existing backup needs only `cryptography`; `pymobiledevice3` and the USB service are for acquisition.

## Usage

```bash
python -m orchard
```

This starts a local server on `127.0.0.1` and opens it in the browser. On Windows, `run_orchard.bat` does the same.
Cases are stored in `./OrchardCases` unless `--cases` is given.

To acquire, unlock the iPhone, connect it, accept **Trust**, and set Auto-Lock to *Never* for the duration.
To examine a backup you already have, choose **Open an existing backup**.

Command line:

| Command | Purpose |
|---|---|
| `python -m orchard doctor` | Check this computer and any connected iPhone |
| `python -m orchard open BACKUP --password PW --case-number N --examiner NAME` | Create a case from a backup without the UI |
| `python -m orchard reindex CASE` | Re-parse the backup in a case |
| `python -m orchard update-backup CASE` | Incremental backup into an existing case |
| `python -m orchard whatsapp CASE --password PW` | Report whether WhatsApp's chat database is in the backup |
| `python -m orchard files CASE TERM` | List backup files matching a term |
| `python -m orchard why` | Explain failures in the latest case |
| `python -m orchard unset-password` | Remove a temporary backup password left on the device |
| `python -m orchard selftest` | Known-answer test on synthetic backups |

`--demo` adds a simulated iPhone for training.

Keyboard: `Ctrl K` search, `Ctrl F` find in chat, `Ctrl Home` / `Ctrl End` first / last message, `Alt ←` back, `Esc` close.

## Forensic soundness

- Evidence is opened read-only; decrypted working copies, indexes and exports live in the case folder.
- The audit log is hash-chained: editing or removing a line breaks verification.
- Exports are written to new folders, never overwritten, and their SHA-256 values are logged.
- Codes whose meaning is not published are shown as stored, not interpreted.
- The only network access is the optional WhatsApp media retrieval, which requires confirmation and is logged per request.

See [docs/GUIDE.md](docs/GUIDE.md) for troubleshooting, device changes made during acquisition, validation and sources.

## Screenshots

### WhatsApp

<table>
<tr>
<td width="50%" align="center"><img src="docs/screenshots/34-whatsapp-overview.png" alt="Overview"><br><sub>Overview</sub></td>
<td width="50%" align="center"><img src="docs/screenshots/21-whatsapp-forensic-info.png" alt="Record details"><br><sub>Record details</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="docs/screenshots/33b-whatsapp-find.png" alt="Find in chat"><br><sub>Find in chat</sub></td>
<td width="50%" align="center"><img src="docs/screenshots/82-whatsapp-gallery.png" alt="Media gallery"><br><sub>Media gallery</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="docs/screenshots/81-whatsapp-server-media.png" alt="Media retrieval from WhatsApp's server"><br><sub>Media retrieval from WhatsApp's server</sub></td>
<td width="50%" align="center"><img src="docs/screenshots/38-whatsapp-calls.png" alt="Calls"><br><sub>Calls</sub></td>
</tr>
</table>

### Case

<table>
<tr>
<td width="50%" align="center"><img src="docs/screenshots/02-checklist.png" alt="Acquisition options"><br><sub>Acquisition options</sub></td>
<td width="50%" align="center"><img src="docs/screenshots/06-chat.png" alt="iMessage with its source record"><br><sub>iMessage with its source record</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="docs/screenshots/63-persons.png" alt="People across apps"><br><sub>People across apps</sub></td>
<td width="50%" align="center"><img src="docs/screenshots/65-locations.png" alt="Location map"><br><sub>Location map</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="docs/screenshots/61-keywords.png" alt="Keyword lists"><br><sub>Keyword lists</sub></td>
<td width="50%" align="center"><img src="docs/screenshots/73-recovered.png" alt="Recovered deleted records"><br><sub>Recovered deleted records</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="docs/screenshots/13-report.png" alt="Report"><br><sub>Report</sub></td>
<td width="50%" align="center"><img src="docs/screenshots/80-export.png" alt="Export"><br><sub>Export</sub></td>
</tr>
</table>

Screenshots show the built-in synthetic device.

## Limitations

- Logical acquisition only: no passcode bypass, no full file system extraction.
- Pre-iOS 10 backups (`Manifest.mbdb`) are not supported.
- Telegram and Signal exclude their data from iPhone backups.
- WhatsApp edit history and poll options are not decoded; no public documentation of the iOS format exists.
- Parsers are tested against synthetic data. Validate against a reference device before relying on results.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). Report security issues as described in [SECURITY.md](SECURITY.md).

## Acknowledgements

Schema knowledge comes from [iLEAPP](https://github.com/abrignoni/iLEAPP),
[WhatsApp-Chat-Exporter](https://github.com/KnugiHK/WhatsApp-Chat-Exporter) and
[whapa](https://github.com/B16f00t/whapa). Device access uses
[pymobiledevice3](https://github.com/doronz88/pymobiledevice3).

## License

[MIT](LICENSE)
