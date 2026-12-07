# Changelog

## 0.7.0

### Added
- Export page: HTML report (printable to PDF), CSV, XLSX, JSON, KML, ICS, VCF, and an evidence ZIP with a SHA-256 manifest.
- WhatsApp chat export as HTML, TXT (WhatsApp format), CSV and JSON.
- WhatsApp media retrieval from message bubbles, gallery and viewer; bulk retrieval with progress.
- WhatsApp person, system event and bookmark views; in-chat filters; report sections for reactions, forwards and former members.

### Changed
- Response compression, caching and keyset pagination; large tables render incrementally.
- The simulated device is hidden unless `--demo` is given.

### Fixed
- Layout, keyboard access, labelling and contrast issues across all pages.

## 0.6.0

### Added
- WhatsApp: quoted replies, reactions, forwards, calls, polls, view-once; in-chat search; links, locations and documents views.
- Parsers: Safari, Notes, Photos, Calendar, Reminders, Voicemail, Voice Memos, Wi-Fi, accounts, apps, permissions,
  data usage, Bluetooth, SIM, Maps, Health.
- Keyword lists, cross-app person view, location map, tags, Recently Deleted iMessages.
- SQLite deleted-record recovery, backup comparison, keychain summary, sysdiagnose parsing, IOC matching.

## 0.5.0 and earlier

Acquisition with service probing and coverage reporting, encrypted backups, incremental updates, and the WhatsApp workspace.
