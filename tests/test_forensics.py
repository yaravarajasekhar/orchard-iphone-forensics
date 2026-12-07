"""Tests for the spyware checks, keychain, record recovery, backup comparison, sysdiagnose and Indian-script search.
Run with the rest: python -m unittest tests/test_core.py (test_core imports this module)."""
import base64
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from orchard import carve, compare, indic, ioc, keychain, queries, synthetic, sysdiag
from orchard import synthetic_forensics as sf
from orchard.backup.reader import Backup
from orchard.case import SCHEMA, Case, ingest


def _case(encrypted, td=None):
    td = Path(td or tempfile.mkdtemp())
    root = synthetic.make_backup(td / "ev", encrypted=encrypted)
    case = Case.create(td / "cases", {"case_number": "F-1", "examiner": "tester"})
    b = Backup(root, case.working)
    b.unlock(synthetic.DEMO_PASSWORD if encrypted else None)
    ingest(case, b)
    return td, root, case, b


class IndicatorTests(unittest.TestCase):
    def test_stix_parsing_and_matching(self):
        ind = ioc.Indicators()
        stats = ind.add_bundle(sf.demo_indicators(), "demo.stix2", "imported")
        self.assertEqual(stats["indicators"], 6)
        self.assertTrue(ind.match_domain("cdn.orchard-test-ioc.example"))      # sub-domains match
        self.assertFalse(ind.match_domain("orchard-test-ioc.example.in"))      # but not look-alikes
        self.assertEqual(ind.match("process", "orchardtestd")[0]["name"], "Orchard test spyware (synthetic)")
        self.assertTrue(ind.match("email", "Orchard.Test.IOC@example.com"))     # e-mail is case-insensitive
        self.assertTrue(ind.match_path("/private/var/db/com.apple.xpc.orchardtest/orchardtestd"))
        self.assertTrue(ind.match("profile_id", sf.TEST_PROFILE.lower()))
        what, metas = ind.match_url("https://x.orchard-test-ioc.example/a?b=1")
        self.assertEqual(what, "x.orchard-test-ioc.example")
        self.assertIn("orchard-test-ioc.example", ioc.urls_in("see orchard-test-ioc.example now"))

    def test_bundled_sources_are_pinned(self):
        files = ioc.bundled_files()
        self.assertGreaterEqual(len(files), 19)
        self.assertTrue(all(len(f["pinned_sha256"]) == 64 and f["licence"] for f in files))

    def test_datausage_tampering_and_process(self):
        td = Path(tempfile.mkdtemp())
        p = td / "DataUsage.sqlite"
        con = sqlite3.connect(p)
        sf._datausage(con, 1)
        con.commit()
        con.close()

        class FakeBackup:
            def find(self, d, rel):
                return type("BF", (), {"domain": d, "relative_path": rel})() if rel.endswith("DataUsage.sqlite") else None

            def extract_sqlite(self, bf):
                return p
        ind = ioc.Indicators()
        ind.add_bundle(sf.demo_indicators(), "demo.stix2", "imported")
        r = ioc._Run(None, None, FakeBackup(), ind)
        ioc._check_datausage(r)
        sev = sorted((f["severity"], f["title"][:30]) for f in r.findings)
        self.assertIn("critical", [s for s, _ in sev])                       # orchardtestd
        self.assertTrue(any(f["severity"] == "high" and "missing from ZPROCESS" in f["title"] for f in r.findings))
        self.assertTrue(any(f["severity"] == "medium" and "missing from the sequence" in f["title"] for f in r.findings))


class CaseChecksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td, cls.root, cls.case, cls.b = _case(True)
        ioc.import_file(cls.case, "demo.stix2", sf.demo_indicators())
        sf.make_sysdiagnose_tgz(cls.case.folder / "acquisition" / "sysdiagnose" / "sysdiagnose_test.tar.gz")

    def test_checks_find_the_planted_traces(self):
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*") if p.is_file()}
        res = ioc.run(self.case, self.b)
        con = self.case.connect()
        fs = ioc.findings(con)
        got = {(f["check_id"], f["severity"]) for f in fs}
        self.assertIn(("idstatus", "critical"), got)
        self.assertIn(("locationd", "critical"), got)
        self.assertIn(("shutdown", "critical"), got)
        self.assertIn(("shutdown", "medium"), got)        # six delay notices before one shutdown
        self.assertIn(("profiles", "info"), got)
        self.assertIn(("lockdown", "info"), got)
        self.assertNotIn("error", {c["status"] for c in res["checks"]}, res["checks"])
        entry = [e for e in self.case.audit.entries() if e["action"] == "ioc.checked"][-1]
        self.assertEqual(entry["details"]["indicator_files_sha256"], res["snapshot_sha256"])
        self.assertTrue(any(e["action"] == "ioc.imported" for e in self.case.audit.entries()))
        after = {p: p.stat().st_mtime_ns for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)  # evidence untouched

    def test_import_rejects_non_stix(self):
        with self.assertRaises(ValueError):
            ioc.import_file(self.case, "x.json", b'{"type": "bundle", "objects": []}')
        with self.assertRaises(ValueError):
            ioc.import_file(self.case, "x.json", b"not json")

    def test_keychain_summary_and_reveal(self):
        s = keychain.summary(self.b)
        self.assertEqual(s["status"], "ok")
        self.assertEqual(sorted(w["account"] for w in s["wifi"]), ["JioFiber-Home", "Mehta-Office-5G"])
        self.assertEqual(s["web"][0]["server"], "eproc.example.gov.in")
        self.assertEqual(len(s["not_recoverable"]), 1)
        self.assertEqual(s["not_recoverable"][0]["cls"], 10)
        self.assertNotIn("tender@2026", json.dumps(s))   # no secret in the summary
        ref = [w for w in s["wifi"] if w["account"] == "Mehta-Office-5G"][0]["ref"]
        self.assertEqual(keychain.reveal(self.b, ref)["secret_text"], "tender@2026")

    def test_gcm_matches_a_standard_implementation(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key, nonce, pt = os.urandom(32), os.urandom(12), os.urandom(100)
        ct, tag = keychain._gcm(key, pt, True, j0=nonce + b"\x00\x00\x00\x01")
        self.assertEqual(ct + tag, AESGCM(key).encrypt(nonce, pt, None))

    def test_sysdiagnose(self):
        res = sysdiag.build(self.case)
        self.assertEqual(res["reboots"], 2)
        con = self.case.connect()
        ov = sysdiag.overview(con)
        apps = {a["bundle"]: a for a in ov["apps"]}
        self.assertEqual(apps["org.telegram.messenger.lite"]["last_kind"], "uninstall")
        self.assertEqual(apps["com.phonepe.PhonePeApp"]["installs"], 2)
        self.assertEqual(ov["reboots"][1]["delays"], 6)
        self.assertEqual(dict(ov["summary"]["powerlog"][0]["tables"])["PLBatteryAgent_EventBackward_Battery"], 24)

    def test_recover_on_case_sms(self):
        res = carve.run(self.case, self.b, carve.default_files(self.b))
        sms = [f for f in res["files"] if f["path"] == "Library/SMS/sms.db"][0]
        con = self.case.connect()
        fid = con.execute("SELECT id FROM recovered_files WHERE path='Library/SMS/sms.db'").fetchone()[0]
        rows = carve.records(con, fid, "message")["rows"]
        self.assertGreaterEqual(sms["records"], 1)
        self.assertTrue(any("Wiping this thread" in json.dumps(r["vals"]) for r in rows))
        self.assertTrue(any(e["action"] == "sqlite.recovered" for e in self.case.audit.entries()))


class CarveTests(unittest.TestCase):
    def test_free_space_freelist_and_wal(self):
        fx = sf.carve_fixture(Path(tempfile.mkdtemp()) / "m.db")
        res = carve.recover(fx["db"], fx["wal"])
        deleted, older = set(), set()
        texts = set()
        for r in res["records"]:
            texts.add(r["vals"][1])
            if r["status"] == "deleted":
                deleted.add(r["rowid"])
            elif r["status"] == "older version":
                older.add(r["rowid"])
        self.assertIn(20, deleted)        # deleted in the WAL only
        self.assertEqual(older, {30})     # changed in the WAL
        # SQLite defragments pages while deleting many rows, so not every one survives; what is found must be real
        self.assertTrue(deleted <= fx["deleted"], deleted - fx["deleted"])
        self.assertTrue(any(r["source"].startswith("Freelist page") for r in res["records"]))
        for r in res["records"]:
            if r["rowid"] and r["status"] == "deleted":
                self.assertEqual(r["vals"][1], f"message {r['rowid']}: tender amount Rs {r['rowid'] * 1000}")
        self.assertIn("message 5: tender amount Rs 5000", texts)      # free block, row number lost
        self.assertIn("message 150: tender amount Rs 150000", texts)
        live = sqlite3.connect(fx["db"]).execute("SELECT COUNT(*) FROM message").fetchone()[0]
        self.assertEqual(live, 300 - 54)  # the fixture itself was not changed (53 deleted + row 20 in the WAL)


class CompareTests(unittest.TestCase):
    def test_rows_deleted_between_backups(self):
        td, root, case, b = _case(False)
        other = td / "ev2" / root.name
        shutil.copytree(root, other)
        # the other copy: one WhatsApp message deleted, as if removed between two seizures
        fid = Backup.file_id_for(synthetic.WA_CHAT_DB.split("/")[0], synthetic.WA_CHAT_DB.split("/", 1)[1])
        blob = other / fid[:2] / fid
        con = sqlite3.connect(blob)
        gone = con.execute("SELECT Z_PK FROM ZWAMESSAGE WHERE ZTEXT IS NOT NULL ORDER BY Z_PK LIMIT 1").fetchone()[0]
        con.execute("DELETE FROM ZWAMESSAGE WHERE Z_PK=?", (gone,))
        con.commit()
        con.close()
        res = compare.compare(case, b, other, None, "test copy")
        wa = [d for d in res["databases"] if d["id"] == "whatsapp"][0]
        sms = [d for d in res["databases"] if d["id"] == "sms"][0]
        # both copies carry the same backup date, so this case counts as the newer one and the edited copy as
        # the older: the row shows as new in this case
        self.assertEqual((wa["missing"], wa["added"]), (0, 1))
        self.assertEqual(sms["missing"] + sms["added"] + sms["changed"], 0)
        self.assertTrue((case.folder / "compare" / res["file"]).exists())
        self.assertEqual(compare.latest(case)["sha256"], res["sha256"])
        self.assertTrue(any(e["action"] == "backups.compared" for e in case.audit.entries()))


class IndicSearchTests(unittest.TestCase):
    def _con(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.executescript(SCHEMA.replace("PRAGMA journal_mode=WAL;", ""))
        con.execute("INSERT INTO conversations (id, app, key, title) VALUES (1, 'WhatsApp', 'k', 'Sanjay')")
        for i, body in enumerate(["पैसे भेज दिए हैं", "मैं तुम्हारे पास आ रहा हूँ", "డబ్బులు పంపించాను", "பணம் அனுப்பினேன்",
                                  "paise bhej diye hain"], 1):
            con.execute("INSERT INTO messages (id, conv_id, app, ts, body, kind) VALUES (?,1,'WhatsApp',?,?, 'text')", (i, i, body))
        con.execute("INSERT INTO meta VALUES ('ingested_at', 'x')")
        con.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        return con

    def test_word_index_splits_indian_words(self):
        # the problem: unicode61 indexes पैसे as fragments, so the old query found "पास" as well
        con = self._con()
        old = queries.fts_query("पैसे")
        hits = con.execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?", (old,)).fetchall()
        self.assertEqual(len(hits), 2)

    def test_fallback_finds_only_the_word(self):
        con = self._con()
        self.assertTrue(indic.needs_fallback("पैसे"))
        self.assertFalse(indic.needs_fallback("paise bhej"))
        for q, want in (("पैसे", 1), ("पास", 2), ("పంపించాను", 3), ("அனுப்பினேன்", 4), ("bhej", 5), ("हैं", 1)):
            got = [m["id"] for m in queries.search(con, q)["messages"]]
            self.assertEqual(got, [want], q)

    def test_like_fallback_without_trigram(self):
        con = self._con()
        saved = indic._TRIGRAM
        indic._TRIGRAM = False
        try:
            got = [m["id"] for m in queries.search(con, "पैसे")["messages"]]
        finally:
            indic._TRIGRAM = saved
        self.assertEqual(got, [1])


class ForensicsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        from orchard.server import State, make_handler
        td, root, case, b = _case(True)
        (case.folder / ".backup_password").write_text(synthetic.DEMO_PASSWORD, encoding="utf-8")
        meta = case.load_meta()
        meta["evidence"] = {"backup_root": str(root)}
        case.save_meta(meta)
        cls.case = case
        cls.state = State(td / "cases", demo=True)
        cls.state.set_case(Case(case.folder))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method, headers={"X-Orchard": "1", "Content-Type": "application/json"},
                                     data=None if body is None else json.dumps(body).encode())
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def wait(self, job):
        import time
        for _ in range(600):
            j = self.call("GET", f"/api/jobs/{job}")
            if j["status"] != "running":
                return j
            time.sleep(0.1)
        self.fail("job did not finish")

    def test_import_run_and_reveal(self):
        r = self.call("POST", "/api/case/ioc/import", {"name": "demo.stix2", "data": base64.b64encode(sf.demo_indicators()).decode()})
        self.assertEqual(r["indicators"], 6)
        j = self.wait(self.call("POST", "/api/case/ioc/run")["job"])
        self.assertEqual(j["status"], "done", j.get("error"))
        res = self.call("GET", "/api/case/ioc")
        self.assertTrue(any(f["severity"] == "critical" for f in res["findings"]))
        kc = self.call("GET", "/api/case/keychain?first=1")
        ref = kc["wifi"][0]["ref"]
        x = self.call("POST", "/api/case/keychain/reveal", {"ref": ref})
        self.assertTrue(x["secret_text"])
        acts = [e["action"] for e in self.case.audit.entries()]
        self.assertIn("keychain.summarised", acts)
        self.assertIn("keychain.revealed", acts)
        self.assertNotIn(x["secret_text"], (self.case.folder / "audit.log").read_text(encoding="utf-8"))

    def test_recovered_and_compare_routes(self):
        j = self.wait(self.call("POST", "/api/case/recovered", {})["job"])
        self.assertEqual(j["status"], "done", j.get("error"))
        r = self.call("GET", "/api/case/recovered")
        self.assertTrue(r["files"])
        self.assertIn("cases", self.call("GET", "/api/case/compare"))
        self.assertIn("events", self.call("GET", "/api/case/sysdiag"))
