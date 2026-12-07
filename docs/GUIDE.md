# Orchard user guide

- [Troubleshooting acquisition](#troubleshooting-acquisition)
- [Forensic notes](#forensic-notes)
- [Validation](#validation)
- [Sources](#sources)

## Troubleshooting acquisition

### If an acquisition comes back empty

A locked iPhone refuses every extraction service, so the most common cause is Auto-Lock. Before you start,
set **Settings › Display & Brightness › Auto-Lock › Never**, keep the phone on charge, and record that change in
your case notes. If the phone locks anyway, Orchard pauses, shows **Unlock the iPhone**, and waits up to 3
minutes before it gives up on that step. Run `python -m orchard why` for a summary of every failed step and
what to do about it.

### Temporary backup password

To include call history, Health, Safari and the keychain, Orchard turns on backup encryption with a
temporary password, records it in the audit log, and removes it when the backup ends. If a run is cut off
before it can remove it, the iPhone keeps that password. The next time you read the phone, Orchard
recognises its own password from the earlier case, removes it before the backup, and records that in both
cases. You can also remove it straight away with `python -m orchard unset-password`.

### Wrong backup password

If indexing fails because the password is wrong, the backup is still safely in the case. Open the case and
use **Find the password and index**, or run `python -m orchard reindex`. Orchard tries the password you type,
then every password it has used in earlier cases (temporary passwords are in their audit logs), against the
backup's keybag. A wrong guess costs a few seconds and changes nothing.

### WhatsApp chats

Orchard opens every database WhatsApp left in the backup and tests each one for chat tables, so a renamed or
moved chat database is still found. To check a case without re-indexing:

```
python -m orchard whatsapp CASE_FOLDER --password BACKUP_PASSWORD
```

It ends with a plain RESULT line, after an inventory of every WhatsApp file by kind. If it says the chat
database is not in the backup, no tool can read WhatsApp messages from that backup: WhatsApp's media is there,
its messages are not. This has been reported when WhatsApp's own end-to-end encrypted chat backup is turned on
(WhatsApp › Settings › Chats › Chat backup). Check that setting on the device; turning it off and acquiring the
backup again should include the chats. Record the change in the case notes.

A computer can't ask an iPhone for one app's data: WhatsApp's chats reach a computer only inside a device
backup, and the iPhone sends the whole backup. So there is no faster "WhatsApp only" acquisition.

During an acquisition Orchard says when WhatsApp is installed, and reports WhatsApp's chat, contacts and
call-log databases the moment the iPhone sends them, so you know before the backup ends. If WhatsApp is
installed and its chat database never arrives, the acquisition says so at once (and checks every WhatsApp
database again when indexing).

### Updating a case's backup (incremental)

Something missing from a backup that a settings change on the phone would include (WhatsApp's chats
once its end-to-end encrypted chat backup is off, for example)? **Update the backup** (on the WhatsApp page
or the Overview notice, or `python -m orchard update-backup CASE_FOLDER`) asks the iPhone only for what
changed since the case's backup. The iPhone decides whether to honour that. In practice it can send
everything again (for example after backup encryption has just been switched on), and then an update takes
as long as a new acquisition. If time matters, a new acquisition into a new case is the dependable route.
The command line prints a status line every 20 seconds, including while the iPhone compares files and
reports nothing.

How it stays forensically sound:

- The iPhone sends only changes when the folder it backs up into holds the previous backup in full (it
  checks, and makes a full backup otherwise). Orchard builds that folder from **hard links** to the
  original files: no copy, no extra space. On a drive that can't hard-link, it copies instead.
- A hard link is the same file under a second name, and pymobiledevice3 rewrites received files in
  place. Orchard removes the link just before every write (`device/linkguard.py`), so new data always
  lands in a new file. A test with Windows rename semantics shows the original would otherwise be damaged.
- Afterwards Orchard checks every original file's size and timestamp, re-hashes every file the iPhone
  replaced in the original backup against the first acquisition's hashes, and stops with
  `ORIGINAL_CHANGED` in the audit log if anything differs.
- The updated backup is a complete, standalone backup in `acquisition/backup_update_<time>/`. It's hashed
  (unchanged files share the original's hashes because they are the same file on disk), and the case is
  re-indexed from it. Both backups are listed in the case record.
- If backup encryption was off, Orchard turns it on with the previous backup's password, so the iPhone
  can compare, and turns it off again afterwards. Both device changes are logged.

If the iPhone decides to send everything anyway, the update still finishes correctly; it just takes as
long as a full backup.

### Disk space

Before it starts, Orchard compares the free space on the case drive with what the selection may need
(the backup can be as large as the data on the phone; the Media folder is about the size of the photo
library). Choosing both stores photos twice, because an iTunes backup already contains the Camera Roll.
Pick a drive in **Save the case in** on the acquisition screen. If space is tight Orchard runs the backup
first, and every step stops before the drive is full: it always keeps 3 GB free so the case database,
hash lists and audit log stay intact. Files copied before a stop are kept, hashed and listed.


## Forensic notes

- **Read-only evidence.** Backup files are opened `rb`, or as SQLite with `immutable=1`. Decrypted copies, the index and reports live in the case folder. The self-test checks that the evidence folder's files, sizes and timestamps are unchanged after parsing.
- **Device changes.**
  - The phone must be unlocked and trust this computer. On iOS 11+, trusting needs the passcode. That pairing is itself a change; record it in your notes.
  - The temporary backup password is written to the audit log, so it can be removed by hand if the phone disconnects mid-way.
  - The case keeps the backup password in `.backup_password` so it can reopen the case. Protect the case folder accordingly.
- **Unknown backup password.** If the phone already encrypts backups and nobody knows the password:
  - It can be cleared on the phone with *Settings › General › Transfer or Reset › Reset › Reset All Settings*. This keeps user data but changes device settings, so document it.
  - With Stolen Device Protection on, this may need Face ID and a one-hour delay.
- **Times.** Stored as UTC. The UI can show UTC or this computer's local time; reports show UTC with IST (or the time zone you choose when exporting) beside it.
- **Local only.** The server binds to `127.0.0.1`. API calls need a custom header and same-origin, so other web pages cannot drive it. Media requests from other sites are refused.

## Validation

`python -m orchard selftest` builds an unencrypted and an encrypted synthetic backup in the real iOS 10+ format, parses both, and checks known answers:

```
Encrypted synthetic backup
  ✓ messages: 50
  ✓ conversations: 9
  ✓ contacts: 6
  ✓ calls: 5
  ✓ messages only in the WAL: 2
  ✓ text recovered from attributedBody: 17
  ✓ WhatsApp deleted-message markers: 2
  ✓ attachments resolved to backup files: 6
  ✓ Telegram flagged as excluded: 1
  ✓ Signal flagged as excluded: 1
  ✓ notes with decoded text (1 locked note left closed): 4
  ✓ photos listed (2 files in the backup): 5/2
  ✓ Safari visits (encrypted backups only): 9
  ✓ audit chain intact: 1
  ✓ wrong password rejected
  ✓ evidence folder unchanged (68 files, same sizes and times)
PASS
```

The unit tests (`python -m unittest discover -s tests`, 160+ tests) also cover:

- that plain and encrypted backups give identical results
- tamper detection in the audit chain
- FTS query sanitising
- the API's cross-origin guards
- WhatsApp decoding (quotes, reactions, forwards, message kinds, links, documents, server-media retrieval and its MAC check)
- every export format (structure, hashes in the audit log, no writes into the evidence, no overwriting, Windows-safe names)
- compression, caching and paging

## Sources

- Zena Forensics, [Exploring data extraction from iOS devices](https://blog.digital-forensics.it/2025/09/exploring-data-extraction-from-ios.html): Signal includes no files in an iTunes backup; encrypted backups add call log, Health and Safari history.
- iMazing, [iOS forensics and e-discovery guide](https://imazing.com/guides/use-imazing-for-ios-forensics-and-e-discovery): Telegram and Signal exclude their data from iOS backups.
- Andrea Fortuna, [Telegram evidence beyond the cloud](https://andreafortuna.org/2026/05/25/telegram-forensics/): Telegram data is not in iTunes or iCloud backups.
- iLEAPP by Alexis Brignoni and contributors (`scripts/artifacts/`): tables, columns and time formats for Safari, Notes, Photos, Calendar, Reminders, Voicemail, Voice Memos, Wi-Fi, accounts, app state, TCC, DataUsage, Bluetooth, SIM, Recents, text replacements, interactionC, MapsSync and Health. Each Orchard parser names the module it follows.
- MVT (Mobile Verification Toolkit), `global_preferences.py`: the `LDMGlobalEnabled` key for Lockdown Mode.
- Apple, [About encrypted backups](https://support.apple.com/en-gb/108353): encrypted backups include saved passwords, Wi-Fi settings, website history, Health and call history.
- Elcomsoft, [Advanced logical extraction](https://blog.elcomsoft.com/2022/11/advanced-logical-extraction-with-ios-forensic-toolkit-8-cheat-sheet): what advanced logical covers, and the pairing requirement.
