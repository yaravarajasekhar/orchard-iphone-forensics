"""Core tests: reader, crypto, parsers, audit chain, API guards. Run: python -m unittest -v"""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from orchard import synthetic
from orchard.backup.crypto import WrongPassword
from orchard.backup.reader import Backup, PasswordRequired
from orchard.case import AuditLog, Case, ingest
from orchard.parsers.common import decode_attributed_body, norm_identifier
from orchard.queries import fts_query
from tests.test_forensics import *  # noqa: F401,F403  spyware checks, keychain, recovery, compare, sysdiagnose, Indic search


def build(encrypted):
    td = Path(tempfile.mkdtemp())
    root = synthetic.make_backup(td / "ev", encrypted=encrypted)
    case = Case.create(td / "cases", {"case_number": "T-1", "examiner": "tester"})
    b = Backup(root, case.working)
    b.unlock(synthetic.DEMO_PASSWORD if encrypted else None)
    counts = ingest(case, b)
    return td, root, case, b, counts


class ReaderTests(unittest.TestCase):
    def test_plain_and_encrypted_give_same_messages(self):
        _, _, c1, _, n1 = build(False)
        _, _, c2, _, n2 = build(True)
        self.assertEqual(n1["messages"], n2["messages"])
        q = "SELECT app, body FROM messages ORDER BY app, ts, id"
        self.assertEqual([tuple(r) for r in c1.connect().execute(q)], [tuple(r) for r in c2.connect().execute(q)])

    def test_encrypted_requires_correct_password(self):
        td = Path(tempfile.mkdtemp())
        root = synthetic.make_backup(td / "ev", encrypted=True)
        b = Backup(root, td / "w")
        with self.assertRaises(PasswordRequired):
            b.unlock(None)
        with self.assertRaises(WrongPassword):
            b.unlock("wrong")

    def test_evidence_untouched(self):
        td = Path(tempfile.mkdtemp())
        root = synthetic.make_backup(td / "ev", encrypted=True)
        before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
        case = Case.create(td / "cases", {"case_number": "T", "examiner": "t"})
        b = Backup(root, case.working)
        b.unlock(synthetic.DEMO_PASSWORD)
        ingest(case, b)
        after = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


class ParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td, cls.root, cls.case, cls.b, cls.counts = build(True)
        cls.con = cls.case.connect()

    def test_counts(self):
        self.assertEqual(self.counts, {"files": 64, "conversations": 9, "messages": 50, "calls": 5, "contacts": 6})

    def test_wal_rows_flagged(self):
        rows = self.con.execute("SELECT body FROM messages WHERE flags LIKE '%wal%' ORDER BY ts").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertIn("vendor process", rows[0][0])

    def test_contact_names_resolve_across_apps(self):
        names = {r[0] for r in self.con.execute("SELECT DISTINCT sender_name FROM messages WHERE direction='in'")}
        self.assertIn("Sanjay Mehta", names)   # WhatsApp JID -> contact
        self.assertIn("Priya Sharma", names)   # iMessage number -> contact
        call = self.con.execute("SELECT name FROM calls WHERE app='WhatsApp'").fetchone()[0]
        self.assertEqual(call, "Sanjay Mehta")

    def test_provenance_recorded(self):
        r = self.con.execute("SELECT src_table, src_rowid, source_id FROM messages WHERE body LIKE '%41 lakh%'").fetchone()
        self.assertEqual(r[0], "ZWAMESSAGE")
        src = self.con.execute("SELECT domain, path, working_sha256 FROM sources WHERE id=?", (r[2],)).fetchone()
        self.assertEqual(src[1], "ChatStorage.sqlite")
        self.assertEqual(len(src[2]), 64)

    def test_coverage(self):
        v = dict(self.con.execute("SELECT bundle_id, verdict FROM apps"))
        self.assertEqual(v["ph.telegra.Telegraph"], "excluded")
        self.assertEqual(v["org.whispersystems.signal"], "excluded")
        self.assertEqual(v["net.whatsapp.WhatsApp"], "present")
        self.assertEqual(v["com.burbn.instagram"], "settings_only")


class HelperTests(unittest.TestCase):
    def test_attributed_body(self):
        for text in ("hi", "x" * 200, "नमस्ते — ₹500"):
            self.assertEqual(decode_attributed_body(synthetic.attributed_body(text)), text)

    def test_norm_identifier(self):
        self.assertEqual(norm_identifier("+91 98450 22331"), "9845022331")
        self.assertEqual(norm_identifier("919845022331@s.whatsapp.net"), "9845022331")
        self.assertEqual(norm_identifier("Priya@Example.in"), "priya@example.in")

    def test_fts_query_is_sanitised(self):
        self.assertEqual(fts_query('lakh" OR 1=1 -- NEAR('), '"lakh"* "OR"* "1"* "1"* "--"* "NEAR"*')

    def test_audit_chain_detects_tampering(self):
        p = Path(tempfile.mkdtemp()) / "audit.log"
        a = AuditLog(p)
        for i in range(5):
            a.append("step", {"i": i})
        self.assertTrue(a.verify()["ok"])
        lines = p.read_text().splitlines()
        e = json.loads(lines[2]); e["details"]["i"] = 99; lines[2] = json.dumps(e)
        p.write_text("\n".join(lines) + "\n")
        self.assertEqual(a.verify(), {"ok": False, "entries": 3, "broken_at": 3})


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        from orchard.server import State, make_handler
        td, root, case, b, counts = build(False)
        cls.state = State(td / "cases", demo=True)
        cls.state.set_case(Case(case.folder))
        meta = case.load_meta(); meta["evidence"] = {"backup_root": str(root)}; case.save_meta(meta)
        cls.state.set_case(Case(case.folder))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers={"X-Orchard": "1"} if headers is None else headers)
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()

    def test_requires_header(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/case", headers={})
        self.assertEqual(cm.exception.code, 403)

    def test_rejects_cross_origin(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/case", headers={"X-Orchard": "1", "Origin": "https://evil.example"})
        self.assertEqual(cm.exception.code, 403)

    def test_rejects_cross_site_media(self):
        fid = Backup.file_id_for("HomeDomain", "Library/SMS/sms.db")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get(f"/api/raw/{fid}", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(cm.exception.code, 403)

    def test_static_traversal_falls_back_to_index(self):
        st, body = self.get("/../../etc/passwd")
        self.assertIn(b"<title>Orchard</title>", body)

    def test_search_and_detail(self):
        st, body = self.get("/api/case/search?q=lakh")
        hits = json.loads(body)["messages"]
        self.assertEqual(len(hits), 1)
        st, body = self.get(f"/api/case/message/{hits[0]['id']}")
        self.assertEqual(json.loads(body)["src_table"], "ZWAMESSAGE")


class TestDiagnose(unittest.TestCase):
    def test_lock_errors_are_explained(self):
        from orchard.device.real import is_lock_error
        from orchard.diagnose import explain

        class PasswordRequiredError(Exception):
            pass
        e = PasswordRequiredError("The device is protected with a passcode. Unlock it and try again.")
        self.assertTrue(is_lock_error(e))
        self.assertFalse(is_lock_error(ValueError("bad plist")))
        self.assertIn("Auto-Lock", explain(f"{type(e).__name__}: {e}"))
        self.assertIn("Trust", explain("PairingDialogResponsePendingError"))
        self.assertEqual(explain("something unrelated"), "")

    def test_failed_acquisition_is_recorded_and_reported(self):
        from orchard.case import Case
        from orchard.diagnose import report
        with tempfile.TemporaryDirectory() as td:
            c = Case.create(td, {"case_number": "X", "examiner": "t"})
            m = c.load_meta()
            m["evidence"] = {"type": "acquisition", "device": {"ios_version": "27.0.1", "product_type": "iPhone14,4"},
                             "outcome": {"ok": False, "finished": "now", "warnings": [],
                                         "steps": {"backup": {"ok": False, "error": "PasswordRequiredError: locked"}}}}
            c.save_meta(m)
            c.audit.append("acquisition.backup.failed", {"error": "PasswordRequiredError: locked"})
            text = report(c.folder)
            self.assertIn("INCOMPLETE", text)
            self.assertIn("FAILED backup", text)
            self.assertIn("Auto-Lock", text)
            self.assertIn("27.0.1", text)


class TestLeftover(unittest.TestCase):
    def test_leftover_passwords(self):
        from orchard.case import Case
        from orchard.diagnose import leftover_passwords, mark_removed
        with tempfile.TemporaryDirectory() as td:
            def make(name, udid, pw, removed_msg=None):
                c = Case.create(td, {"case_number": name, "examiner": "t"})
                m = c.load_meta()
                m["evidence"] = {"device": {"udid": udid}}
                c.save_meta(m)
                c.audit.append("device.temporary_backup_password", {"password": pw})
                if removed_msg:
                    c.audit.append("device.state_change", {"message": removed_msg})
                return c
            make("A", "PHONE1", "pw-left")
            make("B", "PHONE1", "pw-cleaned", "Temporary backup password removed from the iPhone.")
            make("C", "PHONE2", "pw-other-phone")
            lo = leftover_passwords(td, "PHONE1")
            self.assertEqual([x["password"] for x in lo], ["pw-left"])
            mark_removed(lo, "pw-left", by="test")
            self.assertEqual(leftover_passwords(td, "PHONE1"), [])
            self.assertEqual([x["password"] for x in leftover_passwords(td, "PHONE2")], ["pw-other-phone"])


class TestReindex(unittest.TestCase):
    def test_reindex_finds_password(self):
        from orchard import synthetic
        from orchard.acquire import reindex
        from orchard.case import Case, SCHEMA
        from orchard.jobs import Job
        with tempfile.TemporaryDirectory() as td:
            old = Case.create(td, {"case_number": "OLD", "examiner": "t"})
            old.audit.append("device.temporary_backup_password", {"password": "orchard-abc123"})
            c = Case.create(td, {"case_number": "NEW", "examiner": "t"})
            con = c.connect(); con.executescript(SCHEMA); con.close()
            synthetic.make_backup(c.folder / "acquisition" / "backup", encrypted=True, password="orchard-abc123",
                                  udid="00008110-TEST")
            (c.folder / ".backup_password").write_text("12345")       # the wrong one typed during acquisition
            m = c.load_meta()
            m["evidence"] = {"outcome": {"ok": False, "steps": {"backup": {"ok": True},
                             "index": {"ok": False, "error": "WrongPassword: The backup password is incorrect."}}}}
            c.save_meta(m)
            r = reindex(Job("r", "t"), c, td, None, "t")
            self.assertIn("OLD", r["password_source"])
            self.assertGreater(r["counts"]["messages"], 0)
            self.assertTrue(c.load_meta()["evidence"]["outcome"]["ok"])
            self.assertEqual((c.folder / ".backup_password").read_text(), "orchard-abc123")
            with self.assertRaises(Exception):
                reindex(Job("r2", "t"), Case.create(td, {"case_number": "EMPTY", "examiner": "t"}), td, None, "t")


class TestCaseSearch(unittest.TestCase):
    def test_finds_cases_in_sibling_folders(self):
        from orchard.case import Case
        from orchard.diagnose import nearby_case_folders, scan_for_cases
        with tempfile.TemporaryDirectory() as td:
            deep = Path(td) / "drive" / "old_tool" / "orchard" / "OrchardCases"
            c = Case.create(deep, {"case_number": "OLD", "examiner": "t"})
            (c.folder / "acquisition" / "media").mkdir(parents=True)
            Case.create(c.folder / "acquisition" / "media", {"case_number": "NOT-SCANNED", "examiner": "t"})
            found = scan_for_cases(Path(td) / "drive")
            self.assertEqual([p.name for p in found], [c.folder.name])
            self.assertIn(c.folder.resolve(), [p.resolve() for p in nearby_case_folders(None, extra=[Path(td) / "drive"])])


class TestWhatsAppCoverage(unittest.TestCase):
    def test_whatsapp_missing_is_reported(self):
        import sqlite3
        from orchard import queries, synthetic
        from orchard.backup.reader import Backup
        from orchard.case import Case, SCHEMA, ingest
        with tempfile.TemporaryDirectory() as td:
            synthetic.make_backup(Path(td) / "bk", encrypted=False, udid="WA")
            bdir = next((Path(td) / "bk").iterdir())
            con = sqlite3.connect(bdir / "Manifest.db")
            con.execute("DELETE FROM Files WHERE relativePath LIKE 'ChatStorage.sqlite%'")
            con.commit(); con.close()
            c = Case.create(Path(td) / "cases", {"case_number": "X", "examiner": "t"})
            x = c.connect(); x.executescript(SCHEMA); x.close()
            b = Backup(bdir, c.working); b.unlock(None)
            ingest(c, b)
            x = c.connect()
            art = x.execute("SELECT status, records, note FROM artifacts WHERE id='whatsapp'").fetchone()
            app = [a for a in queries.apps(x) if a["bundle_id"] == "net.whatsapp.WhatsApp"][0]
            x.close()
            self.assertEqual(art[0], "missing")
            self.assertIn("not in this backup", art[2])
            self.assertEqual(app["parsed"], 0)          # no more "Parsed" badge when nothing was read

    def test_renamed_chat_db_is_found(self):
        import sqlite3
        from orchard import synthetic
        from orchard.backup.reader import Backup
        from orchard.case import Case, SCHEMA, ingest
        with tempfile.TemporaryDirectory() as td:
            synthetic.make_backup(Path(td) / "bk", encrypted=False, udid="WA")
            bdir = next((Path(td) / "bk").iterdir())
            con = sqlite3.connect(bdir / "Manifest.db")
            con.execute("UPDATE Files SET relativePath='X/Store.sqlite' WHERE relativePath='ChatStorage.sqlite'")
            con.commit(); con.close()
            c = Case.create(Path(td) / "cases", {"case_number": "X", "examiner": "t"})
            x = c.connect(); x.executescript(SCHEMA); x.close()
            b = Backup(bdir, c.working); b.unlock(None)
            ingest(c, b)
            x = c.connect()
            n = x.execute("SELECT COUNT(*) FROM messages WHERE app='WhatsApp'").fetchone()[0]
            x.close()
            self.assertGreater(n, 0)


class TestWhatsAppWorkspace(unittest.TestCase):
    """The read-only WhatsApp workspace over the synthetic iOS ChatStorage.sqlite."""

    @classmethod
    def setUpClass(cls):
        from orchard import synthetic
        from orchard.backup.reader import Backup
        from orchard.case import Case, SCHEMA, ingest
        cls.td = tempfile.TemporaryDirectory()
        root = synthetic.make_backup(Path(cls.td.name) / "bk", encrypted=True, password="pw", udid="WA")
        cls.case = Case.create(Path(cls.td.name) / "cases", {"case_number": "WA", "examiner": "t"})
        x = cls.case.connect(); x.executescript(SCHEMA); x.close()
        cls.backup = Backup(root, cls.case.working)
        cls.backup.unlock("pw")
        ingest(cls.case, cls.backup)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def store(self):
        from orchard import wa
        return wa.Store(self.case)

    def test_chat_list(self):
        chats = {c["jid"]: c for c in self.store().chats()}
        sanjay = chats["919900155442@s.whatsapp.net"]
        self.assertEqual(sanjay["name"], "Sanjay Mehta")              # address book wins over the WhatsApp label
        self.assertEqual(sanjay["name_source"], "address book")
        self.assertTrue(sanjay["avatar"])                             # profile picture found in the backup
        self.assertEqual(chats["919731044110@s.whatsapp.net"]["unread"], 2)
        self.assertTrue(chats["120363099887766554@g.us"]["archived"])
        self.assertEqual(chats["120363041122334455@g.us"]["members"], 3)

    def test_messages_and_paging(self):
        st = self.store()
        sid = [c for c in st.chats() if c["jid"].startswith("919900155442")][0]["id"]
        page = st.messages(sid, limit=5)
        self.assertEqual(len(page["items"]), 5)
        self.assertTrue(page["more_before"])
        older = st.messages(sid, before=page["before"], limit=5)
        self.assertLess(older["items"][-1]["pk"], page["items"][0]["pk"])
        allm = st.all_messages(sid)
        kinds = {m["kind"] for m in allm}
        self.assertTrue({"text", "document", "deleted", "contact", "link", "image", "sticker"} <= kinds)
        thumb = [m for m in allm if (m.get("media") or {}).get("state") == "thumb_only"]
        self.assertEqual(len(thumb), 1)                               # full image missing, thumbnail kept
        star = [m for m in allm if m["starred"]]
        self.assertEqual(len(star), 1)
        self.assertEqual([m["tick"] for m in allm if m["from_me"] and m["kind"] == "text"][:1], [3])
        self.assertTrue(all(m["msg_id"] for m in allm))                # every bubble maps to the case index

    def test_forensic_info_is_complete(self):
        st = self.store()
        img = [m for m in st.media()["items"] if m["kind"] == "image" and m["state"] == "in_backup"][0]
        raw = st.message_raw(img["msg"])
        tables = [t["table"] for t in raw["tables"]]
        self.assertEqual(tables[0], "ZWAMESSAGE")
        self.assertIn("ZWAMEDIAITEM", tables)
        cols = {f["column"] for f in raw["tables"][0]["fields"]}
        self.assertTrue({"Z_PK", "ZMESSAGEDATE", "ZSTANZAID", "ZFROMJID"} <= cols)   # every column, not a selection
        self.assertTrue(any(f["in_backup"] for f in raw["files"]))

    def test_reports(self):
        st = self.store()
        contacts = {c["jid"]: c for c in st.contacts()}
        self.assertTrue(contacts["919811100099@s.whatsapp.net"]["blocked"])
        self.assertIn("Vendor Leads", contacts["919900155442@s.whatsapp.net"]["groups"])
        groups = {g["subject"]: g for g in st.groups()}
        pt = groups["Procurement Team"]
        self.assertEqual(pt["creator"], "Anita Desai")
        self.assertEqual(pt["admins"], 2)
        self.assertEqual(len(st.listing("deleted")), 2)
        self.assertEqual(len(st.listing("starred")), 1)
        self.assertEqual(len(st.search("lakh")), 1)

    def test_forwarded_file_found_by_hash(self):
        st = self.store()
        imgs = [m for m in st.media()["items"] if m["kind"] == "image" and m["state"] == "in_backup"]
        res = st.propagation(imgs[0]["pk"], self.backup)
        self.assertEqual(len(res["matches"]), 1)
        self.assertEqual(res["matches"][0]["verdict"], "identical")

    def test_export_bundle(self):
        import zipfile
        st = self.store()
        sid = [c for c in st.chats() if c["jid"].startswith("919900155442")][0]["id"]
        z = st.export_chat(sid, self.backup, {"case_number": "WA"})
        names = zipfile.ZipFile(z).namelist()
        self.assertTrue(any(n.endswith("/index.html") for n in names))
        self.assertTrue(any(n.endswith("/manifest.csv") for n in names))
        self.assertTrue(any("/media/" in n for n in names))
        html_text = zipfile.ZipFile(z).read([n for n in names if n.endswith("index.html")][0]).decode()
        self.assertIn("This message was deleted", html_text)
        self.assertNotIn("<script", html_text.lower())              # offline, static, no code


class TestWhatsAppFiles(unittest.TestCase):
    """Every WhatsApp file: inventory, settings, calls, search inside all of them, messages without a chat."""

    @classmethod
    def setUpClass(cls):
        from orchard import synthetic
        from orchard.backup.reader import Backup
        from orchard.case import Case, SCHEMA, ingest
        cls.td = tempfile.TemporaryDirectory()
        root = synthetic.make_backup(Path(cls.td.name) / "bk", encrypted=True, password="pw", udid="WF")
        cls.case = Case.create(Path(cls.td.name) / "cases", {"case_number": "WF", "examiner": "t"})
        x = cls.case.connect(); x.executescript(SCHEMA); x.close()
        cls.backup = Backup(root, cls.case.working)
        cls.backup.unlock("pw")
        ingest(cls.case, cls.backup)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def store(self):
        from orchard import wa
        return wa.Store(self.case)

    def test_inventory(self):
        from orchard import wa_files
        inv = wa_files.inventory(self.case, self.store(), limit=1000)
        cats = {c["id"]: c["files"] for c in inv["cats"]}
        self.assertEqual(cats["chat_db"], 1)
        self.assertEqual(cats["calls_db"], 1)
        self.assertEqual(cats["contacts_db"], 1)
        self.assertEqual(cats["stickers"], 1)
        self.assertEqual(inv["total"], sum(cats.values()))
        chat = next(r for r in inv["items"] if r["cat"] == "chat_db")
        self.assertTrue(chat["parsed"])
        # exactly the planted photo: in the chat media folder, named by no message
        self.assertEqual(inv["unreferenced"], 1)
        un = wa_files.inventory(self.case, self.store(), unreferenced=True)["items"]
        self.assertEqual([r["path"].rsplit("/", 1)[-1] for r in un], ["7f3c1e9a-2b44-4c10-9d0e-5a1b2c3d4e5f.jpg"])
        self.assertEqual(wa_files.inventory(self.case, None, q="callhistory")["matched"], 1)
        # without the chat database the inventory still works, with no reference check
        self.assertIsNone(wa_files.inventory(self.case, None)["unreferenced"])

    def test_categorize(self):
        from orchard.wa_files import categorize
        self.assertEqual(categorize("ChatStorage.sqlite-wal"), "chat_db")
        self.assertEqual(categorize("Message/Media/1@s.whatsapp.net/a/b/x.opus"), "audio")
        self.assertEqual(categorize("Media/Profile/1@s.whatsapp.net-1700000000.thumb"), "profile")
        self.assertEqual(categorize("Library/Caches/x.jpg"), "caches")
        self.assertEqual(categorize("Axolotl.sqlite"), "databases")

    def test_account(self):
        from orchard import synthetic, wa_files
        vals = {(a["key"], a["value"]) for a in wa_files.account(self.case, self.backup)}
        self.assertIn(("OwnJabberID", synthetic.WA_ME), vals)

    def test_calls(self):
        from orchard import wa_files
        r = wa_files.calls(self.case, self.backup, self.store().namer())
        by = {}
        for x in r["items"]:
            by.setdefault(x["source"], []).append(x)
        self.assertEqual(len(by["WhatsApp call log"]), 3)
        self.assertEqual(len(by["iOS call history"]), 1)
        long = max(by["WhatsApp call log"], key=lambda x: x["duration"])
        self.assertEqual(long["name"], "Sanjay Mehta")
        self.assertEqual(long["duration"], 184.0)
        self.assertFalse(long["video"])
        self.assertEqual(long["outcome"], "code 1")      # raw, never guessed
        self.assertEqual(r["items"], sorted(r["items"], key=lambda x: x["ts"], reverse=True))

    def test_deep_search(self):
        from orchard import wa_files
        r = wa_files.deep_search(self.case, self.backup, "site office")   # only in ContactsV2.sqlite
        rows = [h for h in r["items"] if h["kind"] == "row"]
        self.assertTrue(rows and all(h["path"] == "ContactsV2.sqlite" for h in rows))
        self.assertEqual(rows[0]["table"], "ZWAADDRESSBOOKCONTACT")
        self.assertEqual(rows[0]["pk"], "Z_PK")
        self.assertIsInstance(rows[0]["row"], int)
        self.assertTrue(r["complete"])
        r = wa_files.deep_search(self.case, self.backup, "LastKnownPushName")
        self.assertTrue(any(h["kind"] == "setting" for h in r["items"]))
        r = wa_files.deep_search(self.case, self.backup, "100%_x")          # LIKE wildcards are literal
        self.assertEqual(r["items"], [])

    def test_sqlite_rows_focus(self):
        from orchard import queries
        bf = self.backup.find("AppDomainGroup-group.net.whatsapp.WhatsApp.shared", "ChatStorage.sqlite")
        r = queries.sqlite_rows(self.backup.extract_sqlite(bf), "ZWAMESSAGE", 0, 10, focus=25)
        self.assertEqual(r["offset"], 20)
        self.assertIn(25, [row[0] for row in r["rows"]])

    def test_messages_without_a_chat(self):
        import shutil, sqlite3
        from orchard import wa
        st = self.store()
        tmp = Path(self.td.name) / "orph" / "ChatStorage.sqlite"
        tmp.parent.mkdir()
        shutil.copyfile(st.path, tmp)
        con = sqlite3.connect(tmp)
        con.execute("INSERT INTO ZWAMESSAGE (Z_PK, Z_ENT, Z_OPT, ZISFROMME, ZMESSAGETYPE, ZMESSAGESTATUS, ZMESSAGEDATE, "
                    "ZFROMJID, ZTEXT, ZCHATSESSION) VALUES (9001, 9, 1, 0, 0, 0, 800000000, '919811100099@s.whatsapp.net', "
                    "'left behind', NULL)")
        con.commit(); con.close()
        st.path = tmp
        self.assertEqual(st.summary()["orphans"], 1)
        orphan = next(c for c in st.chats() if c["id"] == wa.ORPHAN)
        self.assertEqual(orphan["count"], 1)
        items = st.messages(wa.ORPHAN)["items"]
        self.assertEqual([m["text"] for m in items], ["left behind"])
        self.assertEqual(len(st.all_messages(wa.ORPHAN)), 1)
        self.assertNotIn(wa.ORPHAN, [c["id"] for c in self.store().chats()])  # the real case has none

    def test_acquisition_reports_whatsapp_live(self):
        from orchard.acquire import run_acquisition
        from orchard.device.demo import DemoDevice
        from orchard.jobs import Job
        case = Case.create(Path(self.td.name) / "acq", {"case_number": "L", "examiner": "t"})
        job = Job("a", "t")
        res = run_acquisition(job, DemoDevice(speed=0), case, ["backup"], {"password_mode": "temporary"})
        self.assertTrue(res["ok"], res["results"])
        logs = [l["msg"] for l in job.log]
        self.assertTrue(any("is on the iPhone" in m for m in logs))
        self.assertTrue(any("chat database received from the iPhone" in m for m in logs))
        step = next(s for s in job.steps if s["id"] == "backup")
        self.assertIn("WhatsApp chat database received", step["summary"])
        self.assertGreater(step["received"], 20)
        self.assertTrue(any(e["action"] == "acquisition.backup.files_received" for e in case.audit.entries()))


class TestExportAndHashes(unittest.TestCase):
    """Exporting several or all chats into one ZIP; the hash index and hash search."""

    @classmethod
    def setUpClass(cls):
        from orchard.case import SCHEMA
        cls.td = tempfile.TemporaryDirectory()
        root = synthetic.make_backup(Path(cls.td.name) / "bk", encrypted=True, password="pw", udid="EH")
        cls.case = Case.create(Path(cls.td.name) / "cases", {"case_number": "EH", "examiner": "t"})
        x = cls.case.connect(); x.executescript(SCHEMA); x.close()
        cls.backup = Backup(root, cls.case.working)
        cls.backup.unlock("pw")
        ingest(cls.case, cls.backup)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def store(self):
        from orchard import wa
        return wa.Store(self.case)

    def test_iter_plain_matches_extract(self):
        for bf in list(self.backup.iter_files())[:200]:
            if bf.is_file:
                self.assertEqual(b"".join(self.backup.iter_plain(bf, chunk=7)), Path(self.backup.extract(bf)).read_bytes())

    def _zip(self, res):
        import zipfile
        return zipfile.ZipFile(res["path"])

    def test_export_all_chats(self):
        import csv as _csv, hashlib, io
        from orchard import wa_export
        st = self.store()
        res = wa_export.export_chats(st, self.backup, None, True, {"case_number": "EH"}, processes=0)
        chats = st.chats()
        self.assertEqual(res["chats"], len(chats))
        self.assertEqual(res["messages"], sum(c["count"] for c in chats))
        z = self._zip(res)
        names = z.namelist()
        base = names[0].split("/")[0]
        self.assertIn(f"{base}/index.html", names)
        self.assertIn(f"{base}/all_messages.csv", names)
        self.assertEqual(sum(1 for n in names if n.endswith("/chat.csv")), len(chats))
        rows = list(_csv.reader(io.StringIO(z.read(f"{base}/all_messages.csv").decode())))
        self.assertEqual(len(rows) - 1, res["messages"])
        # every file in the ZIP is in the manifest with its true SHA-256
        man = {r[0]: r for r in _csv.reader(io.StringIO(z.read(f"{base}/manifest.csv").decode()))}
        for n in names:
            rel = n[len(base) + 1:]
            if rel and rel != "manifest.csv" and not n.endswith("/"):
                self.assertEqual(man[rel][2], hashlib.sha256(z.read(n)).hexdigest(), rel)
        self.assertGreater(res["media"], 0)
        media = [n for n in names if "/media/" in n]
        self.assertEqual(len(media), sum(1 for r in man if "/media/" in r))
        # the chat pages are offline and link back to the list
        page = z.read([n for n in names if n.endswith("/index.html") and "/chats/" in n][0]).decode()
        self.assertIn("../../index.html", page)
        self.assertNotIn("<script", page.lower())
        self.assertEqual(hashlib.sha256(Path(res["path"]).read_bytes()).hexdigest(), res["sha256"])

    def test_export_selected_and_processes_agree(self):
        from orchard import wa_export
        st = self.store()
        ids = [c["id"] for c in st.chats()][:3]
        a = wa_export.export_chats(st, self.backup, ids, False, {}, processes=0)
        b = wa_export.export_chats(st, self.backup, ids, False, {}, processes=2)
        za, zb = self._zip(a), self._zip(b)
        csv_a = sorted((n.split("/", 1)[1], za.read(n)) for n in za.namelist() if n.endswith(".csv") and "manifest" not in n)
        csv_b = sorted((n.split("/", 1)[1], zb.read(n)) for n in zb.namelist() if n.endswith(".csv") and "manifest" not in n)
        self.assertEqual(csv_a, csv_b)
        self.assertEqual(a["chats"], 3)
        self.assertFalse(any("/media/" in n for n in za.namelist()))   # media left out when asked

    def test_export_cancel_leaves_nothing(self):
        import threading
        from orchard import wa_export
        ev = threading.Event(); ev.set()
        before = set((self.case.folder / "exports").glob("*")) if (self.case.folder / "exports").exists() else set()
        with self.assertRaises(wa_export.Cancelled):
            wa_export.export_chats(self.store(), self.backup, None, True, {}, cancel=ev, processes=0)
        after = set((self.case.folder / "exports").glob("*"))
        self.assertEqual(before, after)

    def test_export_unknown_chat(self):
        from orchard import wa_export
        with self.assertRaises(KeyError):
            wa_export.export_chats(self.store(), self.backup, [987654], False, {})

    def test_hash_index_and_search(self):
        import hashlib, base64
        from orchard import hashindex
        root = str(self.backup.root)
        st0 = hashindex.status(self.case, root)
        r = hashindex.build(self.case, self.backup, "whatsapp", nworkers=3)
        self.assertEqual(r["errors"], 0)
        st1 = hashindex.status(self.case, root)
        self.assertTrue(st1["whatsapp"]["complete"])
        self.assertFalse(st1["all"]["complete"])
        self.assertEqual(hashindex.build(self.case, self.backup, "whatsapp")["hashed"], 0)   # resumes, nothing left
        store = self.store()
        img = next(m for m in store.media()["items"] if m.get("file_id"))
        data = b"".join(self.backup.iter_plain(self.backup.by_id(img["file_id"])))
        sha = hashlib.sha256(data).hexdigest()
        for q in (sha, sha.upper(), "sha256: " + sha, hashlib.md5(data).hexdigest(), hashlib.sha1(data).hexdigest(),
                  base64.b64encode(bytes.fromhex(sha)).decode()):
            res = hashindex.search(self.case, root, q, store)
            self.assertTrue(res["is_hash"], q)
            self.assertIn(img["file_id"], [f["file_id"] for f in res["files"]], q)
            self.assertTrue(all(f["sha256"] == sha for f in res["files"]), q)   # identical copies are all listed
            self.assertIn(img["msg"], [m["pk"] for m in res["messages"] if m["role"] == "file"], q)
        self.assertFalse(hashindex.search(self.case, root, "hello", store)["is_hash"])
        self.assertEqual(hashindex.search(self.case, root, "0" * 64, store)["files"], [])
        # a 32-byte value inside ZWAMEDIAITEM.ZMEDIAKEY is found and its field named
        rec = synthetic.wa_media_key_record(img["pk"])
        f2 = hashindex.media_key_fields(rec)[1]["hex"]
        res = hashindex.search(self.case, root, f2, store)
        self.assertEqual([m["role"] for m in res["messages"]], ["ZMEDIAKEY field 2"])
        # whole-backup scope
        hashindex.build(self.case, self.backup, "all")
        self.assertTrue(hashindex.status(self.case, root)["all"]["complete"])

    def test_media_key_in_forensic_info(self):
        store = self.store()
        img = next(m for m in store.media()["items"] if m.get("file_id"))
        raw = store.message_raw(img["msg"])
        self.assertEqual(raw["media_key"][0]["field"], 1)
        self.assertEqual(len(raw["media_key"][0]["hex"]), 64)

    def test_api_export_job_and_hash_routes(self):
        import json as _json, time
        from http.server import ThreadingHTTPServer
        from orchard.server import State, make_handler
        state = State(Path(self.td.name) / "cases", demo=True)
        meta = self.case.load_meta(); meta["evidence"] = {**(meta.get("evidence") or {}), "backup_root": str(self.backup.root)}
        self.case.save_meta(meta)
        (self.case.folder / "acquisition").mkdir(exist_ok=True)
        (self.case.folder / ".backup_password").write_text("pw")
        state.set_case(Case(self.case.folder))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def call(path, body=None):
                req = urllib.request.Request(base + path, data=None if body is None else _json.dumps(body).encode(),
                                             headers={"X-Orchard": "1", "Content-Type": "application/json"},
                                             method="GET" if body is None else "POST")
                with urllib.request.urlopen(req) as r:
                    return r.read()

            def wait(jid):
                for _ in range(400):
                    j = _json.loads(call(f"/api/jobs/{jid}"))
                    if j["status"] != "running":
                        return j
                    time.sleep(0.05)
                self.fail("job did not finish")
            if state.backup is None:
                self.skipTest("backup not unlocked by the server in this setup")
            j = wait(_json.loads(call("/api/case/wa/export", {"chats": "all", "media": True}))["job"])
            self.assertEqual(j["status"], "done", j.get("error"))
            data = call(j["result"]["url"])
            import hashlib
            self.assertEqual(hashlib.sha256(data).hexdigest(), j["result"]["sha256"])
            j = wait(_json.loads(call("/api/case/hashes", {"scope": "whatsapp"}))["job"])
            self.assertEqual(j["status"], "done", j.get("error"))
            st = _json.loads(call("/api/case/hashes"))
            self.assertTrue(st["status"]["whatsapp"]["complete"])
            res = _json.loads(call("/api/case/hashsearch?q=" + "a" * 64))
            self.assertTrue(res["is_hash"])
            with self.assertRaises(urllib.error.HTTPError) as cm:
                call("/api/case/wa/export", {"chats": []})
            self.assertEqual(cm.exception.code, 400)
            actions = [e["action"] for e in self.case.audit.entries()]
            self.assertIn("whatsapp.chats_exported", actions)
            self.assertIn("hash_index.built", actions)
        finally:
            httpd.shutdown()


class TestWhatsAppAnalysis(unittest.TestCase):
    """Server retrieval, calendar, filtered search, cross-contact analysis, reports, bookmark exports, visual search."""

    @classmethod
    def setUpClass(cls):
        from orchard.case import SCHEMA
        cls.td = tempfile.TemporaryDirectory()
        root = synthetic.make_backup(Path(cls.td.name) / "bk", encrypted=True, password="pw", udid="AN")
        cls.case = Case.create(Path(cls.td.name) / "cases", {"case_number": "AN", "examiner": "t"})
        x = cls.case.connect(); x.executescript(SCHEMA); x.close()
        cls.backup = Backup(root, cls.case.working)
        cls.backup.unlock("pw")
        ingest(cls.case, cls.backup)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def store(self):
        from orchard import wa
        return wa.Store(self.case)

    # ---------------------------------------------------------------- media from WhatsApp's server
    def test_hkdf_matches_rfc5869(self):
        from orchard.wa_recover import hkdf_sha256
        okm = hkdf_sha256(bytes([0x0b] * 22), bytes(range(0xf0, 0xfa)), 42, salt=bytes(range(0x0d)))
        self.assertEqual(okm.hex(), "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865")

    def test_decrypt_round_trip_and_rejects_wrong_key(self):
        from orchard import wa_recover
        key = bytes(range(32))
        for kind in ("image", "video", "audio", "document", "sticker"):
            blob = wa_recover.encrypt_for_test(b"evidence bytes" * 50, key, kind)
            plain, used = wa_recover.decrypt(blob, key, "image")   # wrong guess of type still works
            self.assertEqual(plain, b"evidence bytes" * 50)
            self.assertEqual(used, wa_recover.KIND_INFO[kind])
        with self.assertRaises(wa_recover.RecoverError):
            wa_recover.decrypt(blob, bytes(32), "image")
        tampered = bytearray(blob); tampered[5] ^= 1
        with self.assertRaises(wa_recover.RecoverError):
            wa_recover.decrypt(bytes(tampered), key, "document")

    def test_only_whatsapp_media_servers(self):
        from orchard.wa_recover import url_allowed
        self.assertTrue(url_allowed("https://mmg.whatsapp.net/v/t62/x.enc"))
        self.assertTrue(url_allowed("https://media-bom1-1.cdn.whatsapp.net/v/x.enc"))
        for bad in ("http://mmg.whatsapp.net/x.enc", "https://mmg.whatsapp.net.evil.com/x", "https://evil.com/whatsapp.net",
                    "file:///etc/passwd", "https://127.0.0.1/x"):
            self.assertFalse(url_allowed(bad), bad)

    def test_retrieval_with_a_stand_in_server(self):
        import urllib.error
        from orchard import wa_recover
        st = self.store()
        cands = wa_recover.candidates(st)
        self.assertTrue(cands)
        target = cands[0]["media_pk"]
        payload = b"\xff\xd8\xff\xe0 a photo that is no longer on the phone" * 20

        class Resp:
            status, headers = 200, {}
            def __init__(self, data): self.data = data
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return self.data

        def opener(req, timeout):
            pk = int(req.full_url.rsplit("/", 1)[-1].split(".")[0])
            if pk == target:
                return Resp(wa_recover.encrypt_for_test(payload, synthetic.wa_media_key(pk), "image"))
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        res = wa_recover.recover(st, None, "Order 7/2026", "t", opener=opener)
        self.assertEqual(res["recovered"], 1)
        got = (self.case.folder / "recovered" / "whatsapp" / res["items"][0]["file"]).read_bytes()
        self.assertEqual(got, payload)
        import hashlib
        self.assertEqual(res["items"][0]["sha256"], hashlib.sha256(payload).hexdigest())
        m = next(x for x in self.store().media()["items"] if x["pk"] == target)
        self.assertEqual(m["state"], "recovered")
        self.assertEqual(m["rec"]["url"], f"/api/raw/wa-recovered/{target}")
        self.assertNotIn(target, [c["media_pk"] for c in wa_recover.candidates(self.store()) if not c["recovered"]])
        acts = [e["action"] for e in self.case.audit.entries()]
        self.assertIn("whatsapp.server_retrieval_started", acts)
        self.assertIn("whatsapp.server_retrieval_finished", acts)
        self.assertTrue((self.case.folder / "recovered" / "whatsapp" / "log.csv").exists())
        # a server answering with someone else's file is rejected by the MAC check
        def liar(req, timeout):
            return Resp(wa_recover.encrypt_for_test(b"not it" * 9, bytes(32), "image"))
        res2 = wa_recover.recover(self.store(), [c["media_pk"] for c in cands[1:2]], "", "t", opener=liar)
        self.assertEqual(res2["recovered"], 0)

    # ---------------------------------------------------------------- calendar and filters
    def test_calendar_and_day(self):
        st = self.store()
        cal = st.calendar()
        total = sum(d["n"] for d in cal["days"])
        self.assertEqual(total, st.summary()["messages"])
        day = st.day(cal["days"][0]["d"])
        self.assertEqual(sum(x["n"] for x in day["items"]), cal["days"][0]["n"])
        self.assertTrue(all(x["first_pk"] for x in day["items"]))
        # a time zone moves messages across midnight but never loses any
        self.assertEqual(sum(d["n"] for d in st.calendar(tz_minutes=-600)["days"]), total)
        one = st.chats()[0]["id"]
        self.assertEqual(sum(d["n"] for d in st.calendar(one)["days"]), st.chats()[0]["count"])

    def test_filtered_search(self):
        st = self.store()
        owner = st.owner(st.db())
        sent = st.search_filtered(direction="out", limit=1000)["items"]
        self.assertTrue(sent and all(x["direction"] == "out" for x in sent))
        self.assertEqual(len(st.search_filtered(sender=owner, limit=1000)["items"]), len(sent))
        imgs = st.search_filtered(kind="image")["items"]
        self.assertTrue(imgs and all(x["kind"] == "image" for x in imgs))
        r = st.search_filtered("lakh", direction="in")
        self.assertEqual(r["items"], [])          # the only "lakh" message was sent, not received
        self.assertEqual(len(st.search_filtered("lakh", direction="out")["items"]), 1)
        allm = st.search_filtered(direction="in", limit=10000)["items"]
        mid = sorted(x["ts"] for x in allm)[len(allm) // 2]
        later = st.search_filtered(direction="in", since=mid, limit=10000)["items"]
        self.assertTrue(later and all(x["ts"] >= mid for x in later))
        chat = st.chats()[0]["id"]
        self.assertTrue(all(x["chat"] == chat for x in st.search_filtered(chat=chat)["items"]))

    # ---------------------------------------------------------------- compare and reports
    def test_compare_people(self):
        st = self.store()
        g = next(x for x in st.groups() if len([m for m in x["members"] if not m["me"]]) >= 2)
        others = [m["jid"] for m in g["members"] if not m["me"]][:2]
        r = st.compare(others)
        self.assertIn(g["id"], [x["chat"] for x in r["shared_groups"]])
        owner = st.owner(st.db())
        r2 = st.compare([owner, others[0]])
        self.assertIn(g["id"], [x["chat"] for x in r2["shared_groups"]])
        with self.assertRaises(ValueError):
            st.compare([owner])

    def test_reports(self):
        from orchard import wa_report
        st = self.store()
        name, page = wa_report.person(st, "919900155442@s.whatsapp.net", None, {"case_number": "AN"}, "t")
        self.assertIn("Sanjay", page)
        self.assertIn(st.src["working_sha256"], page)
        self.assertNotIn("<script", page.lower())
        name, page = wa_report.person(st, "919900155442@s.whatsapp.net", ["summary"], {}, "t")
        self.assertNotIn("Activity by month", page)
        g = st.groups()[0]
        name, page = wa_report.group(st, g["id"], None, {}, "t")
        self.assertIn("Members", page)
        with self.assertRaises(KeyError):
            wa_report.group(st, 987654, None, {}, "t")

    # ---------------------------------------------------------------- bookmarked exports
    def test_export_bookmarked_only(self):
        import csv as _csv, io, zipfile
        from orchard import wa_export
        st = self.store()
        chat = max(st.chats(), key=lambda c: c["count"])
        items = st.all_messages(chat["id"])
        pick = items[len(items) // 2]
        con = self.case.connect()
        con.execute("INSERT INTO bookmarks (kind, ref, note, created) VALUES ('message', ?, '', '2026-01-01')", (pick["msg_id"],))
        con.commit(); con.close()
        try:
            r = wa_export.export_chats(self.store(), self.backup, [chat["id"]], False, {}, only="bookmarked", processes=0)
            z = zipfile.ZipFile(r["path"])
            rows = list(_csv.reader(io.StringIO(z.read([n for n in z.namelist() if n.endswith("chat.csv")][0]).decode())))
            self.assertEqual([x[10] for x in rows[1:]], [str(pick["pk"])])
            r2 = wa_export.export_chats(self.store(), self.backup, [chat["id"]], False, {}, only="bookmarked", around_days=3650,
                                        processes=0)
            self.assertEqual(r2["messages"], chat["count"])
            other = next(c for c in st.chats() if c["id"] != chat["id"])
            with self.assertRaises(ValueError):
                wa_export.export_chats(self.store(), self.backup, [other["id"]], False, {}, only="bookmarked", processes=0)
        finally:
            con = self.case.connect(); con.execute("DELETE FROM bookmarks"); con.commit(); con.close()

    # ---------------------------------------------------------------- visual search
    def test_visual_search(self):
        from orchard import visual
        if not visual.available()["pillow"]:
            self.skipTest("Pillow not installed")
        from PIL import Image
        import io
        im = Image.new("RGB", (300, 200))
        for x in range(300):
            for y in range(0, 200, 4):
                im.putpixel((x, y), (x % 256, (y * 3) % 256, (x * y) % 256))
        a, b = io.BytesIO(), io.BytesIO()
        im.save(a, "PNG")
        im.resize((150, 100)).save(b, "JPEG", quality=60)
        da, db = visual.dhash_bytes(a.getvalue())[0], visual.dhash_bytes(b.getvalue())[0]
        self.assertLessEqual(visual.distance(da, db), 6)          # resized + recompressed: still near-identical
        res = visual.build(self.case, self.backup, "whatsapp", nworkers=2)
        self.assertGreater(res["hashed"], 0)
        st = visual.status(self.case, str(self.backup.root))
        self.assertTrue(st["whatsapp"]["complete"])
        img = next(m for m in self.store().media()["items"] if m.get("file_id") and m["kind"] == "image")
        r = visual.similar(self.case, self.backup, self.store(), file_id=img["file_id"])
        twins = [x for x in r["items"] if x["distance"] == 0]
        self.assertTrue(twins)                                   # the synthetic data has identical pictures
        data = b"".join(self.backup.iter_plain(self.backup.by_id(img["file_id"])))
        up = visual.similar(self.case, self.backup, self.store(), data=data)
        self.assertIn(img["file_id"], [x["file_id"] for x in up["items"] if x["distance"] == 0])


class TestBackupUpdate(unittest.TestCase):
    """Updating a case's backup incrementally without ever writing to the original."""

    def _two_states(self, td):
        from orchard import synthetic
        old = synthetic.make_backup(Path(td) / "old", encrypted=True, password="pw", udid="U", seed=5,
                                    exclude={synthetic.WA_CHAT_DB})
        return old

    def test_guard_keeps_original_intact(self):
        from orchard import synthetic
        from orchard.device import linkguard
        with tempfile.TemporaryDirectory() as td:
            old = self._two_states(td)
            new_parent = Path(td) / "new"
            seeded = linkguard.seed(old, new_parent / "U")
            self.assertGreater(seeded["linked"], 0)
            resolve = lambda root, p: Path(root) / p  # noqa: E731
            r = synthetic.simulate_incremental(new_parent / "U", True, "pw", "U", 5,
                                               filter_callback=linkguard.upload_guard(new_parent, resolve))
            self.assertLess(len(r["sent"]), r["total"])                     # only what changed was sent
            self.assertEqual(linkguard.verify_unchanged(old, seeded["snapshot"]), [])

    def test_without_guard_the_damage_is_caught(self):
        from orchard import synthetic
        from orchard.device import linkguard
        with tempfile.TemporaryDirectory() as td:
            old = self._two_states(td)
            new_parent = Path(td) / "new"
            seeded = linkguard.seed(old, new_parent / "U")
            synthetic.simulate_incremental(new_parent / "U", True, "pw", "U", 5, filter_callback=lambda bf: True)
            self.assertTrue(linkguard.verify_unchanged(old, seeded["snapshot"]))   # writes went through the links

    def test_reader_does_not_reuse_another_backups_files(self):
        from orchard import synthetic
        from orchard.backup.reader import Backup
        with tempfile.TemporaryDirectory() as td:
            old = self._two_states(td)
            new = synthetic.make_backup(Path(td) / "new", encrypted=True, password="pw", udid="U", seed=5)
            work = Path(td) / "work"
            a = Backup(old, work); a.unlock("pw")
            self.assertFalse([f for f in a.iter_files() if f.relative_path == "ChatStorage.sqlite"])
            b = Backup(new, work); b.unlock("pw")                            # same working folder, newer backup
            self.assertTrue([f for f in b.iter_files() if f.relative_path == "ChatStorage.sqlite"])

    def test_update_flow_with_demo_device(self):
        from orchard import acquire
        from orchard.case import Case
        from orchard.device import demo
        from orchard.jobs import Job
        with tempfile.TemporaryDirectory() as td:
            dev = demo.DemoDevice(demo.list_devices()[0]["udid"])
            dev._sleep = lambda s: None
            case = Case.create(td, {"case_number": "UPD", "examiner": "t"})
            acquire.run_acquisition(Job("a", "t"), dev, case, ["backup"], {"password_mode": "temporary", "cases_root": td})
            job = Job("u", "t")
            res = acquire.update_backup(job, dev, case, td, examiner="t")
            self.assertTrue(res["ok"])
            self.assertTrue(all(s["status"] == "done" for s in job.steps))
            acts = [e["action"] for e in case.audit.entries()]
            self.assertIn("acquisition.backup_update.original_verified", acts)
            self.assertTrue(case.audit.verify()["ok"])
            ev = case.load_meta()["evidence"]
            self.assertEqual(len(ev["backups"]), 2)
            self.assertIn("backup_update_", ev["backup_root"])


class TestSpace(unittest.TestCase):
    def test_space_plan(self):
        from orchard.acquire import space_plan
        GB = 1024 ** 3
        info = {"data_used": 60 * GB, "photo_usage": 30 * GB}
        roomy = space_plan(info, ["backup", "media"], 500 * GB)
        self.assertFalse(roomy["tight"])
        self.assertEqual(roomy["parts"]["media"], 30 * GB)
        tight = space_plan(info, ["backup", "media"], 70 * GB)   # backup fits, photos twice do not
        self.assertTrue(tight["tight"])
        unknown = space_plan({"data_used": 60 * GB}, ["backup", "media"], 100 * GB)
        self.assertEqual(unknown["unknown"], ["media"])
        self.assertTrue(unknown["tight"])                         # media could be as big as the phone's data

    def test_disk_full_message(self):
        from orchard.diagnose import explain
        from orchard.util import DiskFull
        e = DiskFull("/cases", -5, "The backup stopped")
        self.assertTrue(str(e).startswith("The backup stopped: the case drive is almost full (0 B"))
        self.assertEqual(e.errno, 28)
        self.assertIn("bigger drive", explain(str(e)))

    def test_space_endpoint_and_case_folder(self):
        from http.server import ThreadingHTTPServer
        from orchard.server import State, make_handler
        with tempfile.TemporaryDirectory() as td:
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(State(Path(td), True)))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"

            def post(path, body):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                             headers={"X-Orchard": "1", "Content-Type": "application/json"})
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read())
            try:
                r = post("/api/space", {"path": "", "selection": ["backup"], "data_used": 1024})
                self.assertIn("free", r)
                self.assertFalse(r["tight"])
                self.assertIn("error", post("/api/space", {"path": "relative/folder", "selection": []}))
            finally:
                httpd.shutdown()
                httpd.server_close()


class SpeedAndSafetyTests(unittest.TestCase):
    def test_windows_safe_names(self):
        from orchard.util import safe_component
        self.assertEqual(safe_component("a:b?c*.txt"), "a_b_c_.txt")
        self.assertEqual(safe_component("CON"), "_CON")
        self.assertEqual(safe_component("name. "), "name")

    def test_parallel_decode_matches_serial(self):
        from orchard.backup.reader import _decode_chunk, decode_all
        td = Path(tempfile.mkdtemp())
        root = synthetic.make_backup(td / "ev", encrypted=True)
        b = Backup(root, td / "w")
        b.unlock(synthetic.DEMO_PASSWORD)
        blobs = [bf._raw for bf in b.iter_files()] * 1200  # > 20,000 records -> process pool
        self.assertGreater(len(blobs), 20000)
        self.assertEqual(decode_all(blobs, workers=2), _decode_chunk(blobs))

    def test_hashes_from_copy_are_reused_only_when_size_matches(self):
        td = Path(tempfile.mkdtemp())
        ev = td / "acq"
        (ev / "m").mkdir(parents=True)
        (ev / "m" / "a.bin").write_bytes(b"abc")
        (ev / "m" / "b.bin").write_bytes(b"defg")
        case = Case.create(td / "cases", {"case_number": "H", "examiner": "t"})
        from orchard.acquire import _ensure_db
        _ensure_db(case)
        known = {"m/a.bin": (3, "x" * 32, "y" * 64), "m/b.bin": (999, "bad", "bad")}
        r = case.hash_evidence(ev, known=known)
        self.assertEqual(r["reused"], 1)
        rows = dict(case.connect().execute("SELECT path, sha256 FROM evidence_hashes").fetchall())
        self.assertEqual(rows["m/a.bin"], "y" * 64)
        import hashlib
        self.assertEqual(rows["m/b.bin"], hashlib.sha256(b"defg").hexdigest())

    def test_demo_acquisition_end_to_end(self):
        from orchard.acquire import run_acquisition
        from orchard.device.demo import DemoDevice
        from orchard.jobs import Job
        td = Path(tempfile.mkdtemp())
        case = Case.create(td, {"case_number": "D", "examiner": "t"})
        res = run_acquisition(Job("a", "t"), DemoDevice(speed=0), case,
                              ["backup", "device_profile", "media", "crash_logs", "shared_docs", "unified_logs"],
                              {"shared_apps": ["com.phonepe.PhonePeApp"]})
        self.assertTrue(res["ok"], res["results"])
        self.assertEqual(res["counts"]["messages"], 50)  # 43 + 2 iMessage Recently Deleted + 5 WhatsApp (call, poll, event, view once, link)
        self.assertTrue((case.folder / "acquisition" / "media_files.csv").exists())
        self.assertTrue(case.audit.verify()["ok"])


class TestOtherArtifacts(unittest.TestCase):
    """Safari, Notes, Photos, Calendar, Reminders, Voicemail, Wi-Fi, Accounts and the device records."""

    @classmethod
    def setUpClass(cls):
        cls.td, cls.root, cls.case, cls.b, cls.counts = build(True)
        cls.con = cls.case.connect()

    def arts(self, con=None):
        return {r[0]: (r[1], r[2]) for r in (con or self.con).execute("SELECT id, status, records FROM artifacts")}

    def items(self, kind, con=None):
        from orchard import queries
        return queries.items(con or self.con, kind, limit=1000)["items"]

    def test_every_artifact_parsed(self):
        a = self.arts()
        want = {"safari_history": 9, "safari_bookmarks": 4, "safari_tabs": 4, "notes": 5, "photos": 5, "calendar": 4,
                "reminders": 4, "voicemail": 2, "wifi": 3, "accounts": 3, "apps_installed": 7, "permissions": 7,
                "data_usage": 5, "bluetooth": 3, "sim": 3, "device_settings": 1, "text_replacements": 3,
                "interactions": 5, "recents": 2, "voice_memos": 2, "maps": 3, "health_steps": 5, "health_workouts": 1}
        self.assertEqual({k: a.get(k) for k in want}, {k: ("parsed", n) for k, n in want.items()})

    def test_unencrypted_backup_explains_what_is_missing(self):
        _, _, case, _, _ = build(False)
        a = self.arts(case.connect())
        for k in ("safari_history", "wifi", "health_steps", "health_workouts"):
            self.assertEqual(a[k][0], "needs_encrypted", k)
        self.assertEqual(a["safari_bookmarks"], ("parsed", 4))   # bookmarks are not encrypted-only

    def test_notes_text_locked_and_attachment(self):
        notes = {n["title"]: n for n in self.items("note")}
        self.assertIn("Sri Lakshmi Traders", notes["Vendor shortlist"]["body"])
        self.assertIn("pinned", notes["Vendor shortlist"]["flags"])
        locked = notes["Personal"]
        self.assertIsNone(locked["body"])
        self.assertIn("locked", locked["flags"])
        self.assertEqual(notes["Vendor shortlist"]["data"]["folder"], "Work")
        self.assertEqual(notes["Vendor shortlist"]["data"]["account"], "iCloud")
        att = notes["Vendor shortlist"]["data"]["attachments"]
        self.assertEqual(len(att), 1)
        self.assertEqual(att[0]["name"], "Bid sheet.png")
        self.assertEqual(len(att[0]["file_id"]), 40)
        self.assertIn("deleted", notes["Draft"]["flags"])

    def test_note_body_decoder(self):
        from orchard.parsers.notes import note_text
        for text in ("x", "नमस्ते — ₹500 " * 30, "line 1\nline 2"):
            self.assertEqual(note_text(synthetic.note_body(text)), text)
        self.assertIsNone(note_text(b"not gzip"))

    def test_photos_flags_location_and_files(self):
        ph = {p["title"]: p for p in self.items("photo")}
        self.assertIn("hidden", ph["IMG_0021.PNG"]["flags"])
        self.assertIn("trashed", ph["IMG_0034.MOV"]["flags"])
        self.assertIn("favorite", ph["IMG_0011.PNG"]["flags"])
        self.assertEqual(ph["IMG_0034.MOV"]["data"]["kind"], "Video")
        self.assertIsNone(ph["IMG_0040.HEIC"]["data"]["latitude"])            # -180 means no location
        self.assertAlmostEqual(ph["IMG_0011.PNG"]["data"]["latitude"], 12.9716)
        self.assertEqual(ph["IMG_0011.PNG"]["file_id"], Backup.file_id_for("CameraRollDomain", "Media/DCIM/100APPLE/IMG_0011.PNG"))
        self.assertIsNone(ph["IMG_0052.JPG"]["file_id"])
        self.assertTrue(ph["IMG_0052.JPG"]["data"]["original_filename"].startswith("WhatsApp Image"))

    def test_safari_redirect_and_times(self):
        from orchard.parsers.common import cocoa_or_unix
        hist = self.items("safari_history")
        http = next(h for h in hist if h["url"] == "http://vendorworks.example.in/")
        self.assertEqual(http["data"]["redirect_destination"], "https://vendorworks.example.in/")
        self.assertEqual(min(h["ts"] for h in hist), synthetic.T0 + 3 * 86400)
        self.assertEqual(cocoa_or_unix(100.0), 978307300.0)          # Mac absolute time
        self.assertEqual(cocoa_or_unix(1788598800), 1788598800.0)   # already Unix (iOS 26 Safari)
        tabs = self.items("safari_tab")
        self.assertEqual(sum("closed" in t["flags"] for t in tabs), 1)
        self.assertEqual(sum("icloud" in t["flags"] for t in tabs), 1)

    def test_voicemail_calendar_reminders(self):
        vm = {v["src_rowid"]: v for v in self.items("voicemail")}
        self.assertEqual(vm[1]["title"], "Sanjay Mehta")                     # resolved through Contacts
        self.assertIn("amount is done", vm[1]["body"])
        self.assertEqual(vm[1]["file_id"], Backup.file_id_for("HomeDomain", "Library/Voicemail/1.amr"))
        self.assertIn("trashed", vm[2]["flags"])
        ev = {e["title"]: e for e in self.items("calendar_event")}
        self.assertEqual(ev["Tender 2026/14 – bid review"]["data"]["invitees"], ["Priya Sharma <priya.sharma@example.in> [status 2]"])
        self.assertEqual(ev["Lunch – S.M."]["data"]["location"], "Meghana Foods")
        rem = {r["title"]: r for r in self.items("reminder")}
        self.assertIn("flagged", rem["Transfer to R. Menon"]["flags"])
        self.assertEqual(rem["Send shortlist to finance"]["data"]["list"], "Office")

    def test_device_records(self):
        apps = {a["body"]: a for a in self.items("app_installed")}
        self.assertEqual(apps["ph.telegra.Telegraph"]["ts"], synthetic.T0 + 214 * 3600)   # snapshot lastUsedDate
        self.assertIn("applicationState.db", apps["net.whatsapp.WhatsApp"]["data"]["listed_in"])
        usage = {u["body"]: u for u in self.items("data_usage")}
        self.assertGreater(usage["ph.telegra.Telegraph"]["data"]["wwan_in"], 0)        # Telegram used, though not backed up
        perm = [p for p in self.items("permission") if p["title"] == "Microphone" and p["body"] == "ph.telegra.Telegraph"]
        self.assertEqual(perm[0]["data"]["auth_value"], 2)                              # shown as stored
        lock = self.items("setting")[0]
        self.assertEqual(lock["data"]["value"], False)
        bt = {b["title"]: b for b in self.items("bluetooth_device")}
        self.assertEqual(bt["Innova Crysta"]["ts"], synthetic.T0 + 125.5 * 3600)       # LastSeenTime is Unix
        self.assertIsNone(bt["Mi Smart Band 8"]["ts"])                                  # LE times stay as stored
        inter = [i for i in self.items("interaction") if i["body"] == "ph.telegra.Telegraph"]
        self.assertEqual(len(inter), 2)
        self.assertEqual({w["title"] for w in self.items("health_workout")}, {"Walking"})

    def test_missing_columns_and_older_layouts_are_tolerated(self):
        import sqlite3
        from orchard.parsers import photos, reminders, safari

        class Sink:
            def __init__(self):
                self.items, self.arts = [], {}

            def source(self, *a):
                return 1

            def artifact(self, aid, label, status, n=0, note=""):
                self.arts[aid] = (status, n, note)

            def item(self, kind, ts, *a):
                self.items.append((kind, ts) + a)

        td = Path(tempfile.mkdtemp())
        dbs = {}

        def db(domain, rel, sql):
            p = td / rel.replace("/", "_")
            con = sqlite3.connect(p)
            con.executescript(sql)
            con.commit()
            con.close()
            dbs[(domain, rel)] = p

        db("CameraRollDomain", "Media/PhotoData/Photos.sqlite",   # iOS 13: ZGENERICASSET, few columns, no attributes table
           "CREATE TABLE ZGENERICASSET (Z_PK INTEGER PRIMARY KEY, ZDATECREATED TIMESTAMP, ZFILENAME VARCHAR, ZKIND INTEGER);"
           "INSERT INTO ZGENERICASSET VALUES (1, 800000000, 'IMG_1.JPG', 7);")
        db("HomeDomain", "Library/Reminders/Container_v1/Stores/Data-1.sqlite",
           "CREATE TABLE ZREMCDOBJECT (Z_PK INTEGER PRIMARY KEY, ZTITLE1 VARCHAR);")
        db("AppDomain-com.apple.mobilesafari", "Library/Safari/BrowserState.db",
           "CREATE TABLE tabs (id INTEGER PRIMARY KEY, title TEXT, url TEXT, last_viewed_time REAL, private_browsing INTEGER);"
           "INSERT INTO tabs VALUES (1, 'Private tab', 'https://example.in/', 800000000, 1);")

        class BF:
            def __init__(self, domain, rel):
                self.domain, self.relative_path, self.file_id = domain, rel, "0" * 40

        class FakeBackup:
            encrypted = True

            def find(self, domain, rel):
                return BF(domain, rel) if (domain, rel) in dbs else None

            def search(self, basename=None, name_substr=None, domain_substr=None):
                return [BF(d, r) for d, r in dbs if (not basename or r.rsplit("/", 1)[-1] == basename)
                        and (not name_substr or name_substr in r)]

            def extract_sqlite(self, bf):
                return dbs[(bf.domain, bf.relative_path)]

        sink = Sink()
        for mod in (photos, reminders, safari):
            mod.parse(FakeBackup(), sink)
        photo = [i for i in sink.items if i[0] == "photo"][0]
        self.assertEqual(photo[1], 800000000 + 978307200)
        self.assertEqual(photo[7]["kind"], "code 7")              # unknown ZKIND shown as stored
        self.assertEqual(sink.arts["reminders"][0], "unsupported")
        tab = [i for i in sink.items if i[0] == "safari_tab"][0]
        self.assertIn("private", tab[6])
        self.assertEqual(sink.arts["safari_history"][0], "missing")

    def test_api_search_timeline_bookmark_and_report(self):
        from http.server import ThreadingHTTPServer
        from orchard import report
        from orchard.server import State, make_handler
        state = State(self.td / "cases", demo=False)
        state.set_case(Case(self.case.folder))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def get(path):
            with urllib.request.urlopen(urllib.request.Request(base + path, headers={"X-Orchard": "1"})) as r:
                return json.loads(r.read())
        try:
            r = get("/api/case/items?kind=photo&flag=hidden")
            self.assertEqual([i["title"] for i in r["items"]], ["IMG_0021.PNG"])
            self.assertEqual(r["all"], 5)
            self.assertEqual(r["flags"]["located"], 3)
            r = get("/api/case/items?kind=note&q=Lakshmi")
            self.assertEqual([i["title"] for i in r["items"]], ["Vendor shortlist"])
            d = get(f"/api/case/item/{r['items'][0]['id']}")
            self.assertEqual(d["source"]["path"], "NoteStore.sqlite")
            self.assertEqual(d["src_table"], "ZICCLOUDSYNCINGOBJECT")
            self.assertEqual(len(d["source"]["working_sha256"]), 64)
            self.assertIn("Folder", [f["label"] for f in d["fields"]])
            s = get("/api/case/search?q=permanently")
            self.assertIn("safari_history", {i["kind"] for i in s["items"]})
            t = get("/api/case/timeline?kinds=item&limit=5000")["items"]
            self.assertTrue(t and all(x["kind"] == "item" for x in t))
            req = urllib.request.Request(base + "/api/case/bookmarks", method="POST", headers={"X-Orchard": "1"},
                                         data=json.dumps({"kind": "item", "ref": d["id"], "note": "shortlist"}).encode())
            urllib.request.urlopen(req).read()
            self.assertEqual(get("/api/case/bookmarks")["items"][-1]["item"]["title"], "Vendor shortlist")
            con = self.case.connect()
            html = report.build(self.case, con).read_text(encoding="utf-8")
            con.close()
            self.assertIn("Vendor shortlist", html)
            self.assertIn("table ZICCLOUDSYNCINGOBJECT", html)
        finally:
            httpd.shutdown()


import csv  # noqa: E402  (used by CaseReviewTests only)
import hashlib  # noqa: E402
import io  # noqa: E402
import urllib.parse  # noqa: E402

from orchard import report  # noqa: E402


class CaseReviewTests(unittest.TestCase):
    """Keyword lists, people across apps, locations, bookmark tags, IST in the report, iMessage Recently Deleted."""

    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        from orchard.server import State, make_handler
        cls.td, cls.root, cls.case, cls.b, cls.counts = build(True)
        meta = cls.case.load_meta(); meta["evidence"] = {"backup_root": str(cls.root)}; cls.case.save_meta(meta)
        cls.state = State(cls.td / "cases", demo=True)
        cls.state.set_case(Case(cls.case.folder))
        cls.state.backup = cls.b
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method, headers={"X-Orchard": "1"},
                                     data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def audit(self, action):
        return [e for e in self.case.audit.entries() if e["action"] == action]

    def test_phone_and_email_normalisation(self):
        from orchard.people import norm
        for v in ("+91 98450 22331", "09845022331", "9845022331", "919845022331", "919845022331@s.whatsapp.net",
                  "+91-98450-22331", "tel:+919845022331", "0091 9845022331"):
            self.assertEqual(norm(v), "+919845022331", v)
        self.assertEqual(norm("+1 (415) 555-0100"), "+14155550100")
        self.assertEqual(norm("mailto:Priya@Example.IN "), "priya@example.in")
        self.assertEqual(norm("VM-HDFCBK"), "vm-hdfcbk")
        self.assertEqual(norm("56767"), "56767")
        self.assertIsNone(norm("me"))

    def test_recently_deleted_imessages(self):
        con = self.case.connect()
        rows = con.execute("SELECT m.body, m.direction, m.extra, c.title FROM messages m JOIN conversations c "
                           "ON c.id = m.conv_id WHERE m.flags LIKE '%recoverable%' ORDER BY m.ts").fetchall()
        con.close()
        self.assertEqual([(r[0], r[1], r[3]) for r in rows],
                         [(synthetic.RECENTLY_DELETED[0][2], "in", "Priya Sharma"), ("Done. Deleting now", "out", "Priya Sharma")])
        extra = json.loads(rows[0][2])
        self.assertEqual(extra["deleted_ts"], synthetic.T0 + synthetic.RECENTLY_DELETED[0][3] * 60)
        self.assertEqual(extra["text_from"], "recoverable_message_part")

    def test_keyword_list_api(self):
        import base64
        raw = "﻿lakh\r\nUPI\r\nLAKH\r\n\r\nvendor process\r\nbrib*\r\n!!!\r\nCash handed\r\n".encode("utf-8")
        r = self.call("POST", "/api/case/keywords", {"name": "Test", "file_name": "terms.txt",
                                                    "data": base64.b64encode(raw).decode()})
        lid = r["list"]["id"]
        self.assertEqual(r["list"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(r["run"]["terms"], 6)  # duplicate LAKH and the blank line dropped
        imported = self.audit("keywords.imported")[-1]["details"]
        self.assertEqual((imported["sha256"], imported["terms"]), (hashlib.sha256(raw).hexdigest(), 6))
        terms = {t["term"]: t for t in self.call("GET", f"/api/case/keywords/{lid}")["terms"]}
        self.assertEqual(terms["lakh"]["hits"], 1)
        self.assertEqual(terms["UPI"]["hits"], 3)
        self.assertEqual(terms["Cash handed"]["hits"], 1)  # a phrase, found in a Recently Deleted iMessage
        self.assertIsNotNone(terms["!!!"]["error"])
        hits = self.call("GET", f"/api/case/keywords/term/{terms['lakh']['id']}")
        self.assertIn("\u0002lakh\u0003", hits["items"][0]["snippet"])
        x = self.call("POST", f"/api/case/keywords/{lid}/export")
        with urllib.request.urlopen(self.base + x["url"]) as resp:
            data = resp.read()
            self.assertTrue(resp.headers["Content-Type"].startswith("text/csv"))
        self.assertEqual(hashlib.sha256(data).hexdigest(), x["sha256"])
        self.assertEqual(self.audit("keywords.exported")[-1]["details"]["sha256"], x["sha256"])
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
        self.assertEqual(rows[0][:4], ["term", "message_id", "time_utc", "time_ist"])
        self.assertEqual(len(rows) - 1, sum(t["hits"] or 0 for t in terms.values()))
        self.assertTrue(rows[1][3].endswith(" IST"))
        con = self.case.connect()
        html = report.build(self.case, con).read_text(encoding="utf-8")
        con.close()
        self.assertIn("Keyword searches", html)
        self.assertIn(hashlib.sha256(raw).hexdigest(), html)
        bad = urllib.request.Request(self.base + "/api/case/keywords", method="POST", headers={"X-Orchard": "1"},
                                     data=json.dumps({"file_name": "e.txt", "data": base64.b64encode(b"\n \n").decode()}).encode())
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(bad)
        self.assertEqual(cm.exception.code, 400)

    def test_people_merge_across_apps(self):
        r = self.call("GET", "/api/case/people")
        sanjay = next(p for p in r["items"] if p["name"] == "Sanjay Mehta")
        self.assertEqual({i["key"] for i in sanjay["identifiers"]}, {"+919900155442", "sanjay@vendorworks.example"})
        self.assertGreater(sanjay["messages"]["WhatsApp"], 0)
        self.assertEqual(sanjay["calls"], {"Phone": 1, "WhatsApp": 1})
        priya = next(p for p in r["items"] if p["name"] == "Priya Sharma")
        self.assertEqual(priya["calls"], {"FaceTime": 1})  # called on her email address, matched by her contact card
        self.assertEqual(priya["messages"]["iMessage"], 11)
        mom = next(p for p in r["items"] if p["name"] == "Mom")
        self.assertEqual(set(mom["messages"]), {"iMessage", "WhatsApp"})
        d = self.call("GET", "/api/case/person?id=" + urllib.parse.quote(sanjay["id"]))
        self.assertEqual(d["whatsapp"][0]["jid"], "919900155442@s.whatsapp.net")
        self.assertEqual(len(d["call_list"]), 2)
        self.assertTrue(any(m["body"] and "lakh" in m["body"] for m in d["recent"]))

    def test_locations_and_exports(self):
        import xml.etree.ElementTree as ET
        r = self.call("GET", "/api/case/map")
        self.assertEqual(r["by_source"]["Photo or video"], 3)  # the two -180 placeholders are not locations
        self.assertEqual(r["by_source"]["Calendar event"], 1)
        self.assertEqual(r["by_source"]["WhatsApp location"], 1)
        k = self.call("POST", "/api/case/map/export", {"format": "kml"})
        with urllib.request.urlopen(self.base + k["url"]) as resp:
            kml = resp.read()
        marks = ET.fromstring(kml).findall(".//{http://www.opengis.net/kml/2.2}Placemark")
        self.assertEqual(len(marks), len(r["items"]))
        g = self.call("POST", "/api/case/map/export", {"format": "geojson"})
        with urllib.request.urlopen(self.base + g["url"]) as resp:
            gj = json.loads(resp.read())
        self.assertEqual(gj["features"][0]["geometry"]["coordinates"], [r["items"][0]["lon"], r["items"][0]["lat"]])
        self.assertEqual({e["details"]["format"] for e in self.audit("map.exported")}, {"kml", "geojson"})
        self.assertEqual(self.audit("map.exported")[-1]["details"]["sha256"], g["sha256"])

    def test_bookmark_tags_and_report_times(self):
        con = self.case.connect()
        ids = [r[0] for r in con.execute("SELECT id FROM messages ORDER BY ts LIMIT 3")]
        con.close()
        self.call("POST", "/api/case/bookmarks", {"kind": "message", "ref": ids[0], "note": "old client"})  # no tag
        self.call("POST", "/api/case/bookmarks", {"kind": "message", "ref": ids[1], "note": "n1", "tag": "Review"})
        self.call("POST", "/api/case/bookmarks", {"kind": "message", "ref": ids[2], "note": "n2", "tag": "Key evidence"})
        self.call("POST", "/api/case/bookmarks", {"kind": "message", "ref": ids[1], "tag": "Relevant"})  # keeps note
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.call("POST", "/api/case/bookmarks", {"kind": "message", "ref": ids[0], "tag": "Nonsense"})
        self.assertEqual(cm.exception.code, 400)
        items = {b["ref"]: b for b in self.call("GET", "/api/case/bookmarks")["items"]}
        self.assertEqual((items[ids[0]]["tag"], items[ids[0]]["note"]), (None, "old client"))
        self.assertEqual((items[ids[1]]["tag"], items[ids[1]]["note"]), ("Relevant", "n1"))
        self.assertEqual(self.audit("bookmark.updated")[-1]["details"]["tag"], "Relevant")
        con = self.case.connect()
        html = report.build(self.case, con).read_text(encoding="utf-8")
        con.close()
        self.assertLess(html.index("<h3>Key evidence (1)</h3>"), html.index("<h3>Relevant (1)</h3>"))
        self.assertLess(html.index("<h3>Relevant (1)</h3>"), html.index("<h3>Other bookmarks (1)</h3>"))
        # 2026-09-02 09:00 UTC is 14:30 IST
        self.assertIn("2026-09-02 09:00:00 UTC (2026-09-02 14:30:00 IST)", html)
        self.call("DELETE", f"/api/case/bookmarks/message/{ids[1]}")


class WhatsAppInsightTests(unittest.TestCase):
    """WAInsight-style analysis: quotes, reactions, forwards, new message codes, list pages and exports."""

    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        from orchard import synthetic
        from orchard.backup.reader import Backup
        from orchard.case import Case, SCHEMA, ingest
        from orchard.server import State, make_handler
        cls.td = tempfile.TemporaryDirectory()
        root = synthetic.make_backup(Path(cls.td.name) / "bk", encrypted=True, password="pw", udid="WI")
        cls.case = Case.create(Path(cls.td.name) / "cases", {"case_number": "WI", "examiner": "t"})
        x = cls.case.connect(); x.executescript(SCHEMA); x.close()
        b = Backup(root, cls.case.working); b.unlock("pw")
        ingest(cls.case, b)
        meta = cls.case.load_meta(); meta["evidence"] = {"backup_root": str(root)}; cls.case.save_meta(meta)
        (cls.case.folder / ".backup_password").write_text("pw")
        cls.state = State(Path(cls.td.name) / "cases", demo=True)
        cls.state.set_case(Case(cls.case.folder))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.td.cleanup()

    def store(self):
        from orchard import wa
        return wa.Store(self.case)

    def call(self, path, body=None):
        import urllib.request
        req = urllib.request.Request(self.base + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Orchard": "1", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def sanjay(self, st):
        return next(c for c in st.chats() if c["jid"] == "919900155442@s.whatsapp.net")

    def test_protobuf_decoders(self):
        from orchard import wa
        meta = wa.message_metadata(b"\x2a\x14" + b"3EB00000000000000004" + b"\x88\x01\x05")
        self.assertEqual(meta["quoted_id"], "3EB00000000000000004")
        self.assertEqual(meta["forward_score"], 5)
        from orchard.synthetic import _pb_len, _pb_varint
        entry = _pb_len(1, _pb_len(1, b"R1") + _pb_len(2, b"jid@lid") + _pb_len(3, "👍".encode()) + _pb_varint(4, 1000))
        rx = wa.reactions(_pb_len(7, entry))
        self.assertEqual(rx[0]["ts"], 1.0)                 # field 4 is milliseconds
        self.assertEqual([(r["shape"], r["emoji"], r["jid"]) for r in rx], [("7.1", "👍", "jid@lid")])
        self.assertEqual(wa.pb_decode(b"\xff\xff"), [])   # malformed input gives nothing, never an exception
        self.assertEqual(wa.reactions(b"garbage"), [])

    def test_quotes_reactions_forwards_in_thread(self):
        st = self.store()
        items = {m["pk"]: m for m in st.messages(self.sanjay(st)["id"])["items"]}
        reply = next(m for m in items.values() if m["text"] == "Understood sir. Will revise tonight")
        self.assertEqual(reply["quote"]["text"], "Others are at 41 lakh. Keep yours at 39.5 and you will get it")
        self.assertTrue(reply["quote"]["from_me"])
        quoted = items[reply["quote"]["pk"]]
        self.assertEqual(quoted["replies"], 1)
        self.assertEqual(quoted["reactions"][0]["emoji"], "👍")
        self.assertEqual(quoted["reactions"][0]["shape"], "7.1")
        photo = next(m for m in items.values() if (m.get("media") or {}).get("title") == "Payment done")
        self.assertEqual(photo["reactions"][0]["shape"], "7.2")
        self.assertIsNone(photo["reactions"][0]["jid"])    # shape 7.2 does not say who reacted
        leads = next(c for c in st.chats() if c["name"] == "Vendor Leads")
        self.assertIn(5, [m.get("forward_score") for m in st.messages(leads["id"])["items"]])
        r = st.replies(quoted["pk"])
        self.assertEqual([x["pk"] for x in r["replies"]], [reply["pk"]])
        raw = st.message_raw(reply["pk"])
        self.assertEqual(raw["quote"]["pk"], quoted["pk"])
        self.assertTrue(any(d["column"] == "ZMETADATA" for d in raw["decoded"]))

    def test_new_type_codes_are_labelled_not_guessed(self):
        from orchard import wa
        self.assertEqual(wa.TYPES[59], "call")
        self.assertEqual(wa.TYPES[46], "poll")
        self.assertEqual(wa.TYPES[10], "system")          # whapa: 10 is a system message, not a call
        self.assertIn(38, wa.VIEW_ONCE)

    def test_chat_stats_and_message_search(self):
        st = self.store()
        s = self.sanjay(st)
        self.assertEqual((s["n_docs"], s["n_deleted"], s["n_starred"], s["n_links"]), (1, 1, 1, 1))
        hits = st.chat_hits("revise")
        self.assertEqual(list(hits), [s["id"]])

    def test_insight_pages(self):
        from orchard import wa_insight as wi
        st = self.store()
        d = wi.dashboard(st, 330)
        self.assertEqual(d["cards"]["messages"], sum(c["count"] for c in st.chats()))
        self.assertEqual(sum(sum(r) for r in d["hours"]), d["cards"]["messages"])
        self.assertEqual(d["cards"]["replies"], 3)
        links = wi.links(st)
        self.assertEqual(sorted(x["domain"] for x in links["items"]), ["bit.ly", "drive.example.in"])
        self.assertEqual(links["risky"], 1)                 # the shortened link
        self.assertEqual(wi.dashboard(st)["cards"]["polls"], 1)
        self.assertEqual(wi.dashboard(st)["cards"]["view_once"], 1)
        self.assertEqual(wi.link_risk("https://bit.ly/x"), "link shortener (hides the real address)")
        self.assertIn("IP", wi.link_risk("http://10.0.0.1/a.apk"))
        locs = wi.locations(st)["items"]
        self.assertEqual((locs[0]["lat"], locs[0]["lon"]), (12.9352, 77.6245))
        self.assertIn("<coordinates>77.6245,12.9352,0</coordinates>", wi.kml(locs, "t"))
        docs = wi.documents(st)
        self.assertEqual([x["ext"] for x in docs["items"]], ["pdf"])
        f = wi.chat_find(st, self.sanjay(st)["id"], "SIR")
        self.assertEqual(len(f["items"]), 2)                # case-insensitive by default
        self.assertEqual(len(wi.chat_find(st, self.sanjay(st)["id"], "SIR", case_sensitive=True)["items"]), 0)
        self.assertEqual(len(wi.chat_find(st, self.sanjay(st)["id"], "", kind="deleted")["items"]), 1)
        self.assertEqual(sorted(x["code"] for x in wi.event_codes(st)["items"]), [1, 2])
        team = next(c for c in st.chats() if c["name"] == "Procurement Team")
        evs = [m for m in st.messages(team["id"])["items"] if m["kind"] == "event"]
        self.assertIn("Group subject changed to “Procurement Team 2026”", [m.get("event_text") for m in evs])
        ravi = next(c for c in st.chats() if c["name"] == "Ravi Kumar")
        self.assertIn("call", [m["kind"] for m in st.messages(ravi["id"])["items"]])

    def test_media_counts_follow_chat_filter(self):
        st = self.store()
        s = self.sanjay(st)
        r = st.media(chat=s["id"])
        self.assertEqual(sum(r["by_kind"].values()), r["total"])
        big = st.media(sort="large")["items"]
        self.assertEqual([m["size"] for m in big], sorted((m["size"] for m in big), key=lambda x: -(x or 0)))

    def test_table_export_is_saved_and_logged(self):
        status, body, headers = self.call("/api/case/wa/table/links")
        self.assertEqual(status, 200)
        self.assertIn("drive.example.in", body.decode("utf-8-sig"))
        name = headers["Content-Disposition"].split('filename="')[1].rstrip('"')
        self.assertEqual((self.case.folder / "exports" / name).read_bytes(), body)
        log = (self.case.folder / "audit.log").read_text()
        self.assertIn("whatsapp.table_exported", log)
        self.assertIn(hashlib.sha256(body).hexdigest(), log)
        status, body, _ = self.call("/api/case/wa/table/locations-kml")
        self.assertEqual(status, 200)
        self.assertIn(b"<kml", body)
        self.assertEqual(self.call("/api/case/wa/table/nope")[0], 404)

    def test_report_refuses_empty_sections_and_never_overwrites(self):
        jid = "919900155442@s.whatsapp.net"
        status, body, _ = self.call("/api/case/wa/report", {"jid": jid, "sections": []})
        self.assertEqual(status, 400)
        a = json.loads(self.call("/api/case/wa/report", {"jid": jid, "sections": ["summary"]})[1])
        b = json.loads(self.call("/api/case/wa/report", {"jid": jid, "sections": ["summary"]})[1])
        self.assertNotEqual(a["name"], b["name"])
        self.assertTrue((self.case.folder / "reports" / a["name"]).exists())

    def test_bad_numbers_in_the_address_give_a_plain_message(self):
        status, body, _ = self.call("/api/case/wa/calendar?chat=abc")
        self.assertEqual(status, 400)
        self.assertIn("not valid", json.loads(body)["error"])


class WhatsAppParityTests(unittest.TestCase):
    """WAInsight parity: link expiry, server-media breakdown, retry, simulated demo server, filtered timeline,
    gallery filters, message-ID client pattern, chat stats, person page, system events, bookmarked messages."""

    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        from orchard.case import SCHEMA
        from orchard.server import State, make_handler
        cls.td = tempfile.TemporaryDirectory()
        root = synthetic.make_backup(Path(cls.td.name) / "bk", encrypted=True, password="pw", udid="WP")
        cls.case = Case.create(Path(cls.td.name) / "cases", {"case_number": "WP", "examiner": "t"})
        x = cls.case.connect(); x.executescript(SCHEMA); x.close()
        b = Backup(root, cls.case.working); b.unlock("pw")
        ingest(cls.case, b)
        meta = cls.case.load_meta(); meta["evidence"] = {"backup_root": str(root)}; cls.case.save_meta(meta)
        (cls.case.folder / ".backup_password").write_text("pw")
        cls.state = State(Path(cls.td.name) / "cases", demo=True)
        cls.state.set_case(Case(cls.case.folder))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.td.cleanup()

    def store(self):
        from orchard import wa
        return wa.Store(self.case)

    def get(self, path):
        req = urllib.request.Request(self.base + path, headers={"X-Orchard": "1"})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def test_link_expiry_and_server_state(self):
        from orchard.wa_recover import server_state, url_expiry
        url = "https://mmg.whatsapp.net/v/t62.7118-24/x.enc?ccb=11-4&oh=01_A&oe=65F0A1B2&_nc_sid=5e03e0"
        self.assertEqual(url_expiry(url), 0x65F0A1B2)
        self.assertIsNone(url_expiry("https://mmg.whatsapp.net/x.enc"))
        self.assertIsNone(url_expiry("https://mmg.whatsapp.net/x.enc?oe=zz"))
        key = bytes(32)
        self.assertEqual(server_state(url, key, now=0x65F0A1B2 + 1), ("expired", 0x65F0A1B2))
        self.assertEqual(server_state(url, key, now=0x65F0A1B2 - 1)[0], "downloadable")
        self.assertEqual(server_state("https://mmg.whatsapp.net/x.enc", key)[0], "downloadable")  # no oe=: unknown, try it
        self.assertEqual(server_state(url, None)[0], "no_key")
        self.assertEqual(server_state(None, key)[0], "no_url")

    def test_key_field_match_is_reported_as_a_byte_match(self):
        import hashlib
        from orchard.wa_recover import _key_match
        plain = hashlib.sha256(b"x").hexdigest()
        rec = b"\x0a\x20" + bytes(32) + b"\x12\x20" + bytes.fromhex(plain)
        self.assertIn("field 2", _key_match(rec, plain, "00" * 32))
        self.assertIn("decrypted", _key_match(rec, plain, "00" * 32))
        self.assertIsNone(_key_match(rec, "11" * 32, "22" * 32))

    def test_overview_filters_and_media_info_state(self):
        from orchard import wa_recover
        st = self.store()
        o = wa_recover.overview(st)
        self.assertEqual(o["totals"]["total"], st.media()["total"])
        self.assertEqual(sum(sum(c["counts"].values()) for c in o["chats"]), o["totals"]["total"])
        self.assertGreaterEqual(o["totals"]["downloadable"], 1)
        target = wa_recover.candidates(st)[0]
        self.assertEqual(wa_recover.overview(st, chat=target["chat"])["detail"]["chat"], target["chat"])
        self.assertEqual(len(wa_recover.candidates(st, kind="document" if target["kind"] != "document" else "image")), 0)
        mine = "mine" if target["from_me"] else "others"
        self.assertTrue(wa_recover.candidates(st, mine=mine))
        self.assertFalse(wa_recover.candidates(st, mine="others" if mine == "mine" else "mine"))
        self.assertNotIn("_key", wa_recover.public(target))
        m = next(x for x in st.media()["items"] if x["pk"] == target["media_pk"])
        self.assertEqual(m["server"], "downloadable")
        self.assertEqual(st.media(state="downloadable")["total"], 1)
        # the browser never gets key material
        r = self.get("/api/case/wa/recover")
        self.assertTrue(r["items"] and all("_key" not in x and "_record" not in x for x in r["items"]))
        ov = self.get(f"/api/case/wa/recover?view=overview&chat={target['chat']}")
        self.assertEqual(ov["detail"]["chat"], target["chat"])

    def test_zz_failed_attempt_retry_and_simulated_demo_server(self):  # runs last: it retrieves the item
        import urllib.error as ue
        from orchard import wa_recover
        st = self.store()
        target = wa_recover.candidates(st)[0]["media_pk"]

        def gone(req, timeout):
            raise ue.HTTPError(req.full_url, 404, "Not Found", {}, None)
        res = wa_recover.recover(st, None, "ref", "t", opener=gone)
        self.assertEqual((res["recovered"], res["unavailable"]), (0, 1))
        self.assertEqual(wa_recover.attempts_index(self.case)[target]["result"], "not available on the server")
        self.assertEqual(wa_recover.overview(self.store())["failed"], 1)
        self.assertEqual(next(x for x in self.store().media()["items"] if x["pk"] == target)["last_try"]["status"], 404)
        # the demo case is simulated: no network; real MAC check and decryption still run
        meta = self.case.load_meta(); meta["evidence"]["demo"] = True; self.case.save_meta(meta)
        try:
            res = wa_recover.recover(self.store(), None, "ref", "t", failed_only=True)
        finally:
            meta["evidence"].pop("demo"); self.case.save_meta(meta)
        self.assertTrue(res["simulated"])
        self.assertEqual(res["recovered"], 1)
        got = (self.case.folder / "recovered" / "whatsapp" / res["items"][0]["file"]).read_bytes()
        self.assertTrue(got.startswith(b"\x89PNG"))
        tries = wa_recover.attempts_index(self.case)[target]
        self.assertEqual((tries["result"], tries["tries"]), ("recovered", 2))
        ents = [e for e in self.case.audit.entries() if e["action"] == "whatsapp.server_retrieval"]
        self.assertTrue(ents and ents[-1]["details"]["simulated"] is True and ents[-1]["details"]["sha256"])
        self.assertEqual(wa_recover.overview(self.store())["totals"]["recovered"], 1)
        head = (self.case.folder / "recovered" / "whatsapp" / "log.csv").read_text(encoding="utf-8").splitlines()[0]
        self.assertIn("link_expires_utc", head)

    def test_filtered_timeline_and_position(self):
        st = self.store()
        chat = max(st.chats(), key=lambda c: c["count"])
        full = st.messages(chat["id"], limit=200)
        self.assertEqual(full["total"], chat["count"])
        self.assertEqual(full["index"], 0)
        last = st.messages(chat["id"], limit=3)
        self.assertEqual(last["index"], chat["count"] - len(last["items"]))
        media = st.messages(chat["id"], limit=200, filt={"kind": "media"})
        self.assertTrue(media["items"] and all(x["kind"] in ("image", "video", "audio", "document", "sticker", "gif") for x in media["items"]))
        self.assertEqual(media["total"], len(media["items"]))
        owner = st.owner(st.db())
        mine = st.messages(chat["id"], limit=200, filt={"sender": owner})
        self.assertTrue(all(x["from_me"] for x in mine["items"]))
        t0 = full["items"][len(full["items"]) // 2]["ts"]
        later = st.messages(chat["id"], limit=200, filt={"since": t0})
        self.assertTrue(all(x["ts"] >= t0 for x in later["items"]))
        r = self.get(f"/api/case/wa/messages?chat={chat['id']}&kind=media")
        self.assertEqual(r["total"], media["total"])

    def test_gallery_filters(self):
        st = self.store()
        allm = st.media(limit=500)
        self.assertTrue(allm["senders"])
        s0 = allm["senders"][0]
        by = st.media(sender=s0["jid"], limit=500)
        self.assertEqual(by["total"], s0["n"])
        big = max(x["size"] or 0 for x in allm["items"])
        self.assertEqual(st.media(min_size=big, limit=500)["total"], sum(1 for x in allm["items"] if (x["size"] or 0) >= big))
        self.assertEqual(st.media(since=4e9)["total"], 0)

    def test_message_id_client_pattern(self):
        from orchard.wa import platform_of
        self.assertEqual(platform_of("3A" + "0" * 18)["label"], "iPhone")
        self.assertEqual(platform_of("3EB0" + "0" * 18)["label"], "Web / desktop")
        self.assertEqual(platform_of("AC" + "0" * 30)["confidence"], 0.97)
        self.assertIsNone(platform_of("XYZ"))
        self.assertIsNone(platform_of(None))

    def test_chat_stats_person_events_tagged_active(self):
        st = self.store()
        chat = max(st.chats(), key=lambda c: c["count"])
        r = self.get(f"/api/case/wa/x/chatstats?chat={chat['id']}")
        self.assertEqual(r["messages"], chat["count"])
        self.assertGreaterEqual(r["active_days"], 1)
        p = self.get("/api/case/wa/x/person?j=" + urllib.parse.quote(chat["jid"]))
        self.assertEqual(p["jid"], chat["jid"])
        self.assertTrue(p["direct"] and p["direct"]["chat"] == chat["id"])
        ev = self.get("/api/case/wa/x/events")
        self.assertEqual(ev["total"], sum(ev["facets"]["kinds"].values()))
        a = self.get("/api/case/wa/x/active?since=0")
        self.assertEqual(sum(a["chats"].values()), st.summary()["messages"])
        msg = st.messages(chat["id"], limit=1)["items"][0]
        req = urllib.request.Request(self.base + "/api/case/bookmarks", method="POST", data=json.dumps({"kind": "message", "ref": msg["msg_id"], "note": "n1"}).encode(),
                                     headers={"X-Orchard": "1", "Content-Type": "application/json"})
        urllib.request.urlopen(req).read()
        t = self.get("/api/case/wa/x/tagged")
        self.assertEqual([(x["pk"], x["note"]) for x in t["items"]], [(msg["pk"], "n1")])
        with self.assertRaises(urllib.error.HTTPError):
            self.get("/api/case/wa/x/nosuch")
