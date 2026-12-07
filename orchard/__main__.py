"""Command line entry point.

  python -m orchard                 start the app (opens your browser)
  python -m orchard doctor          check this computer and any connected iPhone
  python -m orchard selftest        known-answer test on synthetic backups
  python -m orchard open BACKUP ... parse a backup without the UI
"""
from __future__ import annotations

import argparse
import time
import sys
import tempfile
from pathlib import Path

from . import __version__


def cmd_serve(a):
    from .server import serve
    serve(host="127.0.0.1", port=a.port, cases_root=a.cases, demo=a.demo, open_browser=not a.no_browser,
          case=a.case)


def cmd_doctor(a):
    from .backup.crypto import HAVE_CRYPTO
    from .device import real
    ok = True
    print(f"Orchard {__version__} on Python {sys.version.split()[0]} ({sys.platform})")
    if sys.version_info < (3, 9):
        print("  ✗ Python 3.9 or newer is required")
        ok = False
    print(f"  {'✓' if HAVE_CRYPTO else '✗'} cryptography (needed for encrypted backups)")
    lib = real.library_status()
    print(f"  {'✓' if lib['ok'] else '✗'} pymobiledevice3 {lib.get('version', '')}".rstrip())
    if not lib["ok"]:
        print("    " + lib["fix"])
        ok = False
    else:
        try:
            devs = real.list_devices()
            print(f"  ✓ USB device service reachable — {len(devs)} iPhone(s) connected")
            import time
            for d in devs:
                dev = real.RealDevice(d["udid"])
                print(f"    • {d['udid']} ({d['connection']})")
                try:
                    t = time.time()
                    print("        connecting and reading details…", end=" ", flush=True)
                    i = dev.info()
                    print(f"{time.time() - t:.1f}s")
                    print(f"        {i.get('device_name')}  {i.get('product_type')}  iOS {i.get('ios_version')}  "
                          f"backup encryption {'ON' if i.get('will_encrypt') else 'off'}")
                    if i.get("will_encrypt"):
                        from .diagnose import leftover_passwords
                        lo = leftover_passwords(a.cases, d["udid"])
                        if lo:
                            print(f"        ! encryption is on because of Orchard (temporary password from case "
                                  f"{lo[0]['case']}). Orchard removes it before the next backup, or now with:")
                            print("          python -m orchard unset-password")
                    print("        unlocked?", end=" ", flush=True)
                    try:
                        dev.ensure_unlocked(wait=0.1)
                        print("yes")
                    except Exception:
                        print("NO — the iPhone is locked. Unlock it; every extraction needs it unlocked.")
                        print("        Tip: Settings › Display & Brightness › Auto-Lock › Never during acquisition.")
                        ok = False
                        continue
                    t = time.time()
                    print("        listing apps…", end=" ", flush=True)
                    apps = dev.apps()
                    print(f"{len(apps)} apps, {time.time() - t:.1f}s")
                    t = time.time()
                    print("        testing services…", end=" ", flush=True)
                    pr = dev.probe()
                    print(f"{time.time() - t:.1f}s")
                    for k, v in pr.items():
                        print(f"          {'✓' if v else '✗'} {k}")
                except Exception as e:
                    print(f"\n        ✗ {type(e).__name__}: {e}")
                    from .diagnose import explain
                    if explain(str(e) + type(e).__name__):
                        print("        → " + explain(str(e) + type(e).__name__))
                    ok = False
        except Exception as e:
            print(f"  ✗ USB device service: {e}")
            print("    On Windows install iTunes or Apple Devices; on Linux install usbmuxd.")
            ok = False
    return 0 if ok else 1


def cmd_selftest(a):
    from .backup.reader import Backup
    from .case import Case, ingest
    from . import synthetic
    expected = {"messages": 50, "conversations": 9, "contacts": 6}
    failures = 0
    for enc in (False, True):
        with tempfile.TemporaryDirectory() as td:
            root = synthetic.make_backup(Path(td) / "ev", encrypted=enc)
            before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
            case = Case.create(Path(td) / "cases", {"case_number": "SELFTEST", "examiner": "selftest"})
            b = Backup(root, case.working)
            b.unlock(synthetic.DEMO_PASSWORD if enc else None)
            counts = ingest(case, b)
            con = case.connect()
            checks = [
                ("messages", counts["messages"], expected["messages"]),
                ("conversations", counts["conversations"], expected["conversations"]),
                ("contacts", counts["contacts"], expected["contacts"]),
                ("calls", counts["calls"], 5 if enc else 0),
                ("messages only in the WAL", con.execute("SELECT COUNT(*) FROM messages WHERE flags LIKE '%wal%'").fetchone()[0], 2),
                ("text recovered from attributedBody", con.execute(
                    "SELECT COUNT(*) FROM messages WHERE app IN ('iMessage','SMS') AND body IS NOT NULL").fetchone()[0], 17),
                ("WhatsApp deleted-message markers", con.execute(
                    "SELECT COUNT(*) FROM messages WHERE flags LIKE '%deleted%'").fetchone()[0], 2),
                ("attachments resolved to backup files", con.execute(
                    "SELECT COUNT(*) FROM messages WHERE attachments LIKE '%\"in_backup\": true%'").fetchone()[0], 6),
                ("Telegram flagged as excluded", con.execute(
                    "SELECT COUNT(*) FROM apps WHERE bundle_id='ph.telegra.Telegraph' AND verdict='excluded'").fetchone()[0], 1),
                ("Signal flagged as excluded", con.execute(
                    "SELECT COUNT(*) FROM apps WHERE bundle_id='org.whispersystems.signal' AND verdict='excluded'").fetchone()[0], 1),
                ("notes with decoded text (1 locked note left closed)", con.execute(
                    "SELECT COUNT(*) FROM items WHERE kind='note' AND body IS NOT NULL").fetchone()[0], 4),
                ("photos listed (2 files in the backup)", con.execute(
                    "SELECT COUNT(*) || '/' || COUNT(file_id) FROM items WHERE kind='photo'").fetchone()[0], "5/2"),
                ("Safari visits (encrypted backups only)", con.execute(
                    "SELECT COUNT(*) FROM items WHERE kind='safari_history'").fetchone()[0], 9 if enc else 0),
                ("audit chain intact", int(case.audit.verify()["ok"]), 1),
            ]
            con.close()
            print(f"{'Encrypted' if enc else 'Unencrypted'} synthetic backup")
            for name, got, want in checks:
                good = got == want
                failures += not good
                print(f"  {'✓' if good else '✗'} {name}: {got}" + ("" if good else f" (expected {want})"))
            # wrong password must be rejected
            if enc:
                from .backup.crypto import WrongPassword
                try:
                    Backup(root, Path(td) / "w2").unlock("not-the-password")
                    print("  ✗ wrong password was accepted")
                    failures += 1
                except WrongPassword:
                    print("  ✓ wrong password rejected")
            # evidence must be untouched
            after = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
            untouched = after == before
            print(f"  {'✓' if untouched else '✗'} evidence folder unchanged ({len(after)} files, same sizes and times)")
            failures += not untouched
    print("PASS" if not failures else f"FAIL ({failures})")
    return 1 if failures else 0


def cmd_why(a):
    from .diagnose import latest_case, report
    folder = a.folder or latest_case(a.cases)
    if not folder:
        print(f"No case found under {Path(a.cases).resolve()}. Pass the case folder: python -m orchard why <folder>")
        return 1
    print(report(folder))
    return 0


def cmd_unset_password(a):
    """Remove a temporary backup password an earlier Orchard run could not remove."""
    from .case import Case
    from .device import real
    from .diagnose import leftover_passwords, mark_removed
    devs = real.list_devices()
    if not devs:
        print("No iPhone found. Connect it with a cable, unlock it, then run this again.")
        return 1
    udid = devs[0]["udid"]
    d = real.RealDevice(udid)
    info = d.info()
    print(f"iPhone: {info.get('device_name')}  iOS {info.get('ios_version')}  ({udid})")
    if not info.get("will_encrypt"):
        print("Backup encryption is already off on this iPhone. Nothing to remove.")
        return 0
    if a.folder:
        lo = [x for x in leftover_passwords(Path(a.folder).parent) if Path(x["folder"]) == Path(a.folder)]
    else:
        lo = leftover_passwords(a.cases, udid, extra=a.search)
    if not lo:
        print("Backup encryption is on, but no Orchard case found here set a password on this iPhone that is still")
        print("in place. If earlier cases are on another drive, add --search C:\\ --search F:\\ .")
        print("It was turned on by someone else; Orchard needs that password to make an encrypted backup.")
        return 1
    print(f"Trying {len(lo)} temporary password(s) Orchard set earlier (newest first). "
          "Unlock the iPhone; it may ask for its passcode.")
    used = d.remove_leftover_password([x["password"] for x in lo], log=lambda m, l="info": print(" ", m))
    if used:
        src = next(x for x in lo if x["password"] == used)
        mark_removed(lo, used, by="orchard unset-password")
        print(f"Done. Backup encryption is off again (the password was set in case {src['case']}; "
              f"its audit log now records the removal).")
        return 0
    print("None of Orchard's earlier temporary passwords worked. Encryption may have been set by someone else.")
    return 1


def cmd_reindex(a):
    """Parse and index the backup already in a case (after a wrong password), trying every password Orchard knows."""
    from .acquire import reindex
    from .case import Case
    from .diagnose import latest_case
    from .jobs import Job
    folder = a.folder or latest_case(a.cases)
    if not folder:
        print("No case found. Pass the case folder: python -m orchard reindex <folder>")
        return 1
    case = Case(folder)
    print(f"Case: {case.folder}")
    job = Job("reindex", "Parse and index")
    shown = [0]

    def echo():
        for line in job.log[shown[0]:]:
            print(" ", line["msg"])
        shown[0] = len(job.log)
    orig = job.add_log
    job.add_log = lambda m, level="info": (orig(m, level), echo())
    try:
        r = reindex(job, case, a.cases, a.password, examiner=case.load_meta().get("examiner") or "examiner",
                    search=a.search)
    except Exception as e:
        print(f"Failed: {e}")
        return 1
    c = r["counts"]
    print(f"Done ({r['password_source']}): {c.get('messages', 0):,} messages in {c.get('conversations', 0):,} chats, "
          f"{c.get('calls', 0):,} calls, {c.get('contacts', 0):,} contacts. Start Orchard and open the case.")
    return 0


def cmd_whatsapp(a):
    """Open the backup in a case and test every WhatsApp database in it for chats. Read-only, no re-index."""
    from .acquire import find_backup_root
    from .backup.reader import Backup
    from .case import Case
    from .diagnose import latest_case
    from .parsers import whatsapp
    from .passwords import candidates, find_password
    from .util import human_size
    folder = a.folder or latest_case(a.cases)
    if not folder:
        print('No case found. Pass the case folder: python -m orchard whatsapp "<case folder>" --password ...')
        return 1
    case = Case(folder)
    root = find_backup_root(case)
    if not root:
        print("This case has no backup in it.")
        return 1
    b = Backup(root, case.working)
    if b.encrypted:
        pw, src = find_password(b, candidates(a.cases, case.folder, typed=a.password))
        if pw is None:
            print("The backup is encrypted and the password did not open it. Add --password <backup password>.")
            return 1
    apps = b.installed_apps()
    print(f"Case:   {case.folder}")
    for bid, label in (("net.whatsapp.WhatsApp", "WhatsApp"), ("net.whatsapp.WhatsAppSMB", "WhatsApp Business")):
        if bid in apps:
            print(f"{label} installed, version {apps[bid].get('version') or '?'}")
    print("Checking every WhatsApp database in the backup…\n")
    rows = whatsapp.scan(b)
    if not rows:
        print("  No WhatsApp databases at all in this backup.")
    for r in sorted(rows, key=lambda r: -(r["size"] or 0)):
        what = (f"CHATS: {r['messages']:,} messages in {r['sessions'] or 0:,} chats" if r["messages"] is not None
                else ("unreadable: " + r["error"] if r["error"] else f"no chat tables ({r['tables']} tables)"))
        print(f"  {human_size(r['size'] or 0):>10}  {r['name']}")
        print(f"              {what}")
    from . import wa_files
    from .wa import Store
    try:
        st = Store(case)
        inv = wa_files.inventory(case, st if st.available else None, limit=0)
    except Exception:
        inv = None
    if inv and inv["total"]:
        print(f"\nWhatsApp files in the backup: {inv['total']:,} ({human_size(inv['bytes'])})")
        for c in inv["cats"]:
            print(f"  {c['files']:>8,}  {c['label']:<26} {human_size(c['bytes']):>10}")
        if inv["unreferenced"]:
            print(f"  {inv['unreferenced']:>8,}  chat media files that no message points to (deleted messages or chats?)")
        try:
            for x in wa_files.account(case, b)[:6]:
                print(f"  account  {x['value']}  ({x['key']} in {x['path'].rsplit('/', 1)[-1]})")
        except Exception:
            pass
    con = case.connect()
    try:
        n = con.execute("SELECT COUNT(*) FROM messages WHERE app LIKE 'WhatsApp%'").fetchone()[0]
    except Exception:
        n = 0
    finally:
        con.close()
    chats = [r for r in rows if r["messages"]]
    print()
    if chats:
        best = max(chats, key=lambda r: r["messages"])
        if n >= best["messages"] * 0.9:
            print(f"RESULT: WhatsApp chats are in the backup and already in this case ({n:,} messages). "
                  "Open the WhatsApp page in Orchard.")
        else:
            print(f"RESULT: WhatsApp chats ARE in the backup ({best['messages']:,} messages in {best['name']}) but the "
                  f"case has {n:,}. Run:  python -m orchard reindex \"{case.folder}\" --password <password>")
    else:
        print("RESULT: WhatsApp's chat database is NOT in this backup. WhatsApp's media and other files are, but "
              "no file in the backup holds its messages, so no tool can read them from this backup.")
        print("Most likely cause: WhatsApp's own end-to-end encrypted chat backup is turned on, which keeps the chat "
              "database out of iPhone backups. Turn it off on the iPhone (WhatsApp > Settings > Chats > Chat backup), "
              "open WhatsApp once, then make a new acquisition. Orchard reports the chat database the moment the "
              "iPhone sends it.")
        print("It asks the iPhone only for what changed since this backup, so it is much faster than a new acquisition.")
    return 0


def cmd_update_backup(a):
    """Bring a case's backup up to date with an incremental backup (only what changed is sent)."""
    from .acquire import update_backup
    from .case import Case
    from .device import real
    from .diagnose import latest_case
    from .jobs import Job
    folder = a.folder or latest_case(a.cases)
    if not folder:
        print('No case found. Pass the case folder: python -m orchard update-backup "<case folder>"')
        return 1
    case = Case(folder)
    want = ((case.load_meta().get("evidence") or {}).get("device") or {}).get("udid")
    devs = real.list_devices()
    match = [d for d in devs if not want or d["udid"].upper() == want.upper()]
    if not match:
        print(f"Connect the iPhone this case came from{' (' + want + ')' if want else ''}, unlock it, and run this again.")
        return 1
    dev = real.RealDevice(match[0]["udid"])
    job = Job("update", "Update the backup")
    shown = {"log": 0, "steps": {}}

    def echo():
        for line in job.log[shown["log"]:]:
            print("  " + line["msg"])
        shown["log"] = len(job.log)
        for st in job.steps:
            key = (st["status"], st.get("summary"))
            if shown["steps"].get(st["id"]) != key and st["status"] in ("running", "done", "error"):
                shown["steps"][st["id"]] = key
                mark = {"running": "…", "done": "✓", "error": "✗"}[st["status"]]
                print(f"{mark} {st['label']}" + (f": {st['summary']}" if st.get("summary") else "")
                      + (f"\n    {st['error']}" if st.get("error") else ""))
    orig_log, orig_step = job.add_log, job.step
    job.add_log = lambda m, level="info": (orig_log(m, level), echo())
    job.step = lambda sid, **kw: (orig_step(sid, **kw), echo() if "status" in kw else None)
    print(f"Case: {case.folder}\nKeep the iPhone unlocked and connected. A status line appears every 20 seconds.")
    import threading
    t0 = time.time()
    stop = threading.Event()

    def heartbeat():  # something visible even while the iPhone works silently
        while not stop.wait(20):
            run = next((st for st in job.steps if st["status"] == "running"), None)
            if not run:
                continue
            el = int(time.time() - t0)
            p = run.get("progress")
            bits = [f"{el // 60}m{el % 60:02d}s", run["label"]]
            if p:
                bits.append(f"{p * 100:.0f}%")
            if run.get("received"):
                bits.append(f"{run['received']:,} files received")
            elif run["id"] == "backup" and not p:
                bits.append("the iPhone is comparing files (no progress is reported in this phase)")
            print("    · " + " · ".join(bits), flush=True)
    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        r = update_backup(job, dev, case, a.cases, a.password, case.load_meta().get("examiner") or "examiner")
    except KeyboardInterrupt:
        print("Stopped by you. The original backup was not touched; run the same command to try again.")
        return 1
    except Exception as e:
        print(f"Stopped: {e}")
        return 1
    finally:
        stop.set()
    print(f"Done in {r['seconds']:.0f}s. The iPhone sent {r['received']:,} files. {r['whatsapp_note']}")
    print(f'Open it: python -m orchard --case "{case.folder}"')
    return 0


def cmd_files(a):
    """List files inside a case's indexed backup matching a search term (domain or path)."""
    from .case import Case
    from .diagnose import latest_case
    from . import queries
    folder = a.folder or latest_case(a.cases)
    if not folder:
        print("No case found. Pass the case folder: python -m orchard files <folder> ChatStorage")
        return 1
    case = Case(folder)
    con = case.connect()
    try:
        rows = queries.find_files(con, a.term, limit=a.limit)
    finally:
        con.close()
    if not rows:
        print(f"No files matching '{a.term}' in {case.folder.name}. "
              "If you expected WhatsApp, its database may not be in this backup.")
        return 0
    print(f"{len(rows)} file(s) matching '{a.term}' (largest first):\n")
    for r in rows:
        from .util import human_size
        print(f"  {human_size(r.get('size') or 0):>10}  {r['domain']}")
        print(f"              {r['path']}")
    return 0


def cmd_open(a):
    from .backup.reader import Backup
    from .case import Case, ingest
    case = Case.create(a.cases, {"case_number": a.case_number, "examiner": a.examiner, "exhibit": a.exhibit})
    b = Backup(a.backup, case.working)
    b.unlock(a.password)
    counts = ingest(case, b, progress=lambda p, m: print(f"  {int(p * 100):3d}%  {m}"))
    meta = case.load_meta()
    meta["evidence"] = {"type": "existing_backup", "backup_root": str(b.root), "encrypted": b.encrypted,
                        "device": b.device_summary()}
    case.save_meta(meta)
    if a.password:
        from .acquire import _remember_password
        _remember_password(case, a.password)
    r = case.hash_evidence(b.root)
    print(f"Indexed {counts}. Evidence hash list SHA-256 {r['digest']}")
    print(f"Case folder: {case.folder}")
    print(f"Open it in the app with: python -m orchard --case \"{case.folder}\"")


def main(argv=None):
    p = argparse.ArgumentParser(prog="orchard", description="iPhone acquisition and examination workbench")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--cases", default="OrchardCases", help="folder where cases are stored")
    p.add_argument("--demo", action="store_true", help="list a simulated demo iPhone (for training and testing)")
    p.add_argument("--no-demo", action="store_true", help=argparse.SUPPRESS)  # old flag; the demo is now off unless --demo
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--case", help="open this case folder on start")
    p.add_argument("--version", action="version", version=f"Orchard {__version__}")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("doctor")
    sub.add_parser("selftest")
    w = sub.add_parser("why", help="explain what went wrong in the latest (or given) case")
    w.add_argument("folder", nargs="?")
    ri = sub.add_parser("reindex", help="index the backup already in a case, finding its password")
    ri.add_argument("folder", nargs="?")
    ri.add_argument("--password")
    ri.add_argument("--search", action="append", metavar="FOLDER",
                    help="also look for earlier Orchard cases under this folder or drive (repeatable)")
    u = sub.add_parser("unset-password", help="remove the temporary backup password left on the iPhone")
    u.add_argument("folder", nargs="?")
    u.add_argument("--search", action="append", metavar="FOLDER",
                   help="also look for earlier Orchard cases under this folder or drive (repeatable)")
    ub = sub.add_parser("update-backup", help="incremental backup into a case: only what changed is sent")
    ub.add_argument("folder", nargs="?")
    ub.add_argument("--password", help="the previous backup's password, if Orchard does not know it")
    wa = sub.add_parser("whatsapp", help="check every WhatsApp database in a case's backup for chats")
    wa.add_argument("folder", nargs="?")
    wa.add_argument("--password")
    fl = sub.add_parser("files", help="list files in a case's backup matching a search term")
    fl.add_argument("folder", nargs="?")
    fl.add_argument("term", help="text to match in the domain or path, e.g. ChatStorage or whatsapp")
    fl.add_argument("--limit", type=int, default=50)
    o = sub.add_parser("open")
    o.add_argument("backup")
    o.add_argument("--password")
    o.add_argument("--case-number", required=True)
    o.add_argument("--examiner", required=True)
    o.add_argument("--exhibit")
    a = p.parse_args(argv)
    if a.cmd == "doctor":
        return cmd_doctor(a)
    if a.cmd == "selftest":
        return cmd_selftest(a)
    if a.cmd == "reindex":
        return cmd_reindex(a)
    if a.cmd == "files":
        return cmd_files(a)
    if a.cmd == "whatsapp":
        return cmd_whatsapp(a)
    if a.cmd == "update-backup":
        return cmd_update_backup(a)
    if a.cmd == "unset-password":
        return cmd_unset_password(a)
    if a.cmd == "why":
        return cmd_why(a)
    if a.cmd == "open":
        return cmd_open(a)
    return cmd_serve(a)


if __name__ == "__main__":
    sys.exit(main() or 0)
