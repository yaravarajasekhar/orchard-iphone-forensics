"""What Orchard knows about apps and iOS artifacts.

`backup` is what to *expect* before acquisition:
  included  — the app's main data normally appears in iTunes-style backups
  excluded  — the app keeps its data out of backups by design
  unknown   — no reliable public information; Orchard measures it after backup

Measured results after a backup always win over these expectations.
Sources for the excluded/included entries are listed in the README.
"""

APPS = {
    "net.whatsapp.WhatsApp": dict(name="WhatsApp", category="Messaging", backup="included",
                                  note="Most WhatsApp files are included in local backups, but not all."),
    "net.whatsapp.WhatsAppSMB": dict(name="WhatsApp Business", category="Messaging", backup="included",
                                     note="Same storage layout as WhatsApp."),
    "ph.telegra.Telegraph": dict(name="Telegram", category="Messaging", backup="excluded",
                                 note="Telegram keeps its messages out of iTunes and iCloud backups.",
                                 alt="Telegram Desktop on a seized computer, a full file system extraction, or a provider request."),
    "org.whispersystems.signal": dict(name="Signal", category="Messaging", backup="excluded",
                                      note="Signal does not put message history in device backups.",
                                      alt="Signal Desktop on a linked computer, or a full file system extraction."),
    "com.burbn.instagram": dict(name="Instagram", category="Social", backup="unknown"),
    "com.facebook.Messenger": dict(name="Messenger", category="Messaging", backup="unknown"),
    "com.facebook.Facebook": dict(name="Facebook", category="Social", backup="unknown"),
    "com.toyopagroup.picaboo": dict(name="Snapchat", category="Social", backup="unknown"),
    "ch.threema.iapp": dict(name="Threema", category="Messaging", backup="unknown"),
    "com.viber": dict(name="Viber", category="Messaging", backup="unknown"),
    "jp.naver.line": dict(name="LINE", category="Messaging", backup="unknown"),
    "com.skype.skype": dict(name="Skype", category="Messaging", backup="unknown"),
    "com.microsoft.skype.teams": dict(name="Microsoft Teams", category="Work", backup="unknown"),
    "com.microsoft.Office.Outlook": dict(name="Outlook", category="Email", backup="unknown"),
    "com.google.Gmail": dict(name="Gmail", category="Email", backup="unknown"),
    "com.google.chrome.ios": dict(name="Chrome", category="Browser", backup="unknown"),
    "com.brave.ios.browser": dict(name="Brave", category="Browser", backup="unknown"),
    "org.mozilla.ios.Firefox": dict(name="Firefox", category="Browser", backup="unknown"),
    "com.phonepe.PhonePeApp": dict(name="PhonePe", category="Payments", backup="unknown"),
    "net.one97.paytm": dict(name="Paytm", category="Payments", backup="unknown"),
    "com.truesoftware.TrueCallerOther": dict(name="Truecaller", category="Calls", backup="unknown"),
    "com.hammerandchisel.discord": dict(name="Discord", category="Messaging", backup="unknown"),
    "us.zoom.videomeetings": dict(name="Zoom", category="Work", backup="unknown"),
    "com.atebits.Tweetie2": dict(name="X (Twitter)", category="Social", backup="unknown"),
    "com.linkedin.LinkedIn": dict(name="LinkedIn", category="Social", backup="unknown"),
    "com.loki-project.loki-messenger": dict(name="Session", category="Messaging", backup="unknown"),
    "ch.protonmail.protonmail": dict(name="Proton Mail", category="Email", backup="unknown"),
}

# Files that are app plumbing rather than user data
NON_USER_PREFIXES = (
    "Library/Preferences/",
    "Library/Caches/",
    "Library/SplashBoard/",
    "Library/Saved Application State/",
    "Library/Cookies/",
    "Library/WebKit/",
    "tmp/",
    "SystemData/",
)

# System artifacts and what is needed to get them
SYSTEM_ARTIFACTS = [
    dict(id="messages", label="iMessage, SMS and RCS", domain="HomeDomain", path="Library/SMS/sms.db", needs=None),
    dict(id="contacts", label="Contacts", domain="HomeDomain", path="Library/AddressBook/AddressBook.sqlitedb", needs=None),
    dict(id="calls", label="Call history (incl. FaceTime and app calls)", domain="HomeDomain",
         path="Library/CallHistoryDB/CallHistory.storedata", needs="encrypted"),
    dict(id="safari", label="Safari history", domain="HomeDomain", path="Library/Safari/History.db", needs="encrypted"),
    dict(id="health", label="Health data", domain="HealthDomain", path="Health/healthdb_secure.sqlite", needs="encrypted"),
    dict(id="keychain", label="Saved passwords (keychain)", domain="KeychainDomain", path="keychain-backup.plist", needs="encrypted"),
    dict(id="photos", label="Camera roll", domain="CameraRollDomain", path=None, needs=None),
    dict(id="notes", label="Notes", domain="AppDomainGroup-group.com.apple.notes", path="NoteStore.sqlite", needs=None),
    dict(id="voicemail", label="Voicemail", domain="HomeDomain", path="Library/Voicemail/voicemail.db", needs=None),
    # parsed since 0.6 (see parsers/): paths as in iLEAPP's modules; the coverage check needs the exact path
    dict(id="photos_db", label="Photos library database", domain="CameraRollDomain", path="Media/PhotoData/Photos.sqlite", needs=None),
    dict(id="calendar", label="Calendar", domain="HomeDomain", path="Library/Calendar/Calendar.sqlitedb", needs=None),
    dict(id="accounts", label="Accounts", domain="HomeDomain", path="Library/Accounts/Accounts3.sqlite", needs=None),
    dict(id="wifi", label="Known Wi-Fi networks (iOS 14 and later)", domain="SystemPreferencesDomain",
         path="com.apple.wifi.known-networks.plist", needs="encrypted"),
    dict(id="interactions", label="People interactions (CoreDuet)", domain="HomeDomain",
         path="Library/CoreDuet/People/interactionC.db", needs=None),
    dict(id="tcc", label="App permissions (TCC)", domain="HomeDomain", path="Library/TCC/TCC.db", needs=None),
    dict(id="data_usage", label="Network data use by app", domain="WirelessDomain", path="Library/Databases/DataUsage.sqlite", needs=None),
    dict(id="app_state", label="App state (FrontBoard)", domain="HomeDomain", path="Library/FrontBoard/applicationState.db", needs=None),
]


def app_info(bundle_id: str) -> dict:
    d = dict(APPS.get(bundle_id, {}))
    d.setdefault("name", _guess_name(bundle_id))
    d.setdefault("category", "Other")
    d.setdefault("backup", "unknown")
    d.setdefault("note", "")
    d.setdefault("alt", "")
    return d


def _guess_name(bundle_id: str) -> str:
    last = bundle_id.split(".")[-1]
    return last[:1].upper() + last[1:] if last else bundle_id
