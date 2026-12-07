"""Export centre (orchard/export.py, export_api.py) and the WhatsApp chat export (wa_export.py).
Run: python -m unittest tests.test_export -v"""
import csv
import hashlib
import io
import json
import re
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from orchard import export, synthetic, wa
from orchard.backup.reader import Backup
from orchard.case import SCHEMA, Case, ingest

ALL = ["html", "wa_chats", "csv", "json", "xlsx", "kml", "ics", "vcf"]
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
WIN_BAD = re.compile(r'[<>:"\\|?*\x00-\x1f]')
WIN_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM\d|LPT\d)(\..*)?$", re.I)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class TestExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.case = Case.create(Path(cls.td.name) / "cases", {"case_number": "EX/7", "exhibit": "A1", "examiner": "t"})
        root = synthetic.make_backup(cls.case.folder / "acquisition" / "backup", encrypted=True, password="pw", udid="EXP")
        meta = cls.case.load_meta()
        meta["evidence"] = {"type": "acquisition", "backup_root": str(root), "encrypted": True}
        cls.case.save_meta(meta)
        x = cls.case.connect(); x.executescript(SCHEMA); x.close()
        cls.backup = Backup(root, cls.case.working)
        cls.backup.unlock("pw")
        ingest(cls.case, cls.backup)
        cls.case.hash_evidence(cls.case.folder / "acquisition")
        cls.acq = cls._snapshot(cls.case.folder / "acquisition")
        cls.store = wa.Store(cls.case)
        cls.res = export.run(cls.case, cls.backup, cls.store, {"scope_mode": "whole", "formats": ALL})
        cls.dir = cls.case.folder / "exports" / cls.res["folder"]

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    @staticmethod
    def _snapshot(root):
        return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*")}

    def files(self, d=None):
        d = d or self.dir
        return sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file())

    # ---------------------------------------------------------------- folder, manifest, audit
    def test_folder_manifest_and_audit(self):
        self.assertEqual(self.dir.parent, self.case.folder / "exports")
        self.assertRegex(self.dir.name, r"^\d{8}-\d{6}_")
        rows = list(csv.DictReader(io.StringIO((self.dir / "manifest.csv").read_text(encoding="utf-8-sig"))))
        listed = {r["path"]: r for r in rows}
        self.assertEqual(set(listed) | {"manifest.csv"}, set(self.files()))
        for path, r in listed.items():
            self.assertEqual(sha(self.dir / path), r["sha256"], path)
            self.assertEqual((self.dir / path).stat().st_size, int(r["size_bytes"]))
            self.assertTrue(r["source"] and r["exported_utc"].endswith("Z"), path)
        e = [x for x in self.case.audit.entries() if x["action"] == "export.created"][0]["details"]
        audited = dict(e["files_sha256"])
        self.assertEqual(set(audited), set(self.files()))
        for path, digest in audited.items():
            self.assertEqual(sha(self.dir / path), digest, path)
        self.assertEqual(e["manifest_sha256"], sha(self.dir / "manifest.csv"))
        self.assertTrue(self.case.audit.verify()["ok"])
        v = export.verify_export(self.case, self.dir.name)
        self.assertTrue(v["ok"], v)

    def test_nothing_written_in_acquisition(self):
        self.assertEqual(self._snapshot(self.case.folder / "acquisition"), self.acq)
        with self.assertRaises(PermissionError):
            export.guard(self.case, self.case.folder / "acquisition" / "x")
        with self.assertRaises(PermissionError):
            export.guard(self.case, self.case.folder / "working" / "x")

    def test_never_overwrites(self):
        a = export.new_folder(self.case, "same")
        b = export.new_folder(self.case, "same")
        self.assertNotEqual(a, b)
        s = export.DirSink(a)
        s.write("x.txt", b"one")
        s.write("X.TXT", b"two")                      # same name on Windows: gets its own name
        self.assertEqual(sorted(p.name for p in a.iterdir()), ["X_2.TXT", "x.txt"])
        (a / "y.txt").write_bytes(b"keep")
        s2 = export.DirSink(a)
        with self.assertRaises(FileExistsError):
            s2.write("y.txt", b"new")
        self.assertEqual((a / "y.txt").read_bytes(), b"keep")
        n1 = export.save_flat(self.case, "list.csv", b"1")
        n2 = export.save_flat(self.case, "list.csv", b"2")
        self.assertNotEqual(n1, n2)
        self.assertEqual((self.case.folder / "exports" / n1).read_bytes(), b"1")

    def test_windows_safe_names(self):
        for bad in ("CON", "aux.txt", "a:b?c*d", "trail. ", "lpt1.csv", "x" * 300, "tab\tname"):
            n = export.safe_name(bad)
            self.assertFalse(WIN_BAD.search(n), n)
            self.assertFalse(WIN_RESERVED.match(n), n)
            self.assertFalse(n.endswith((" ", ".")), n)
            self.assertLessEqual(len(n), 60)
        for rel in self.files():
            self.assertLessEqual(len(rel), 140, rel)
            for part in rel.split("/"):
                self.assertFalse(WIN_BAD.search(part), rel)
                self.assertFalse(WIN_RESERVED.match(part), rel)
                self.assertFalse(part.endswith((" ", ".")), rel)
                self.assertLessEqual(len(part), 72, rel)
        self.assertLessEqual(len(self.dir.name), 64)

    # ---------------------------------------------------------------- formats
    def test_csv(self):
        raw = (self.dir / "data" / "calls.csv").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))      # BOM for Excel
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertIn("Time (UTC)", rows[0])
        self.assertIn("Time (IST)", rows[0])
        self.assertIn("Answered (as stored)", rows[0])
        i, j = rows[0].index("Time (UTC)"), rows[0].index("Time (IST)")
        u = time.strptime(rows[1][i], "%Y-%m-%d %H:%M:%S")
        l = time.strptime(rows[1][j], "%Y-%m-%d %H:%M:%S")
        self.assertEqual(time.mktime(l) - time.mktime(u), 330 * 60)
        self.assertEqual(len(rows) - 1, self.res["records"]["Calls"])

    def test_json(self):
        d = json.loads((self.dir / "data" / "export.json").read_text(encoding="utf-8"))
        self.assertEqual(d["schema"], "orchard.export")
        self.assertEqual(d["schema_version"], export.SCHEMA_VERSION)
        self.assertEqual(d["time_zone"]["offset_minutes"], 330)
        msgs = d["sections"]["messages"]
        self.assertEqual(msgs["count"], len(msgs["rows"]))
        r = msgs["rows"][0]
        self.assertTrue(r["time_utc"].endswith("Z") and r["time_local"].endswith("+05:30"))
        self.assertIn("source_table", r)

    def test_xlsx_structure(self):
        z = zipfile.ZipFile(self.dir / "data" / "export.xlsx")
        self.assertIsNone(z.testzip())
        names = set(z.namelist())
        for need in ("[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/styles.xml",
                     "docProps/core.xml", "xl/worksheets/sheet1.xml"):
            self.assertIn(need, names)
        for n in names:                                       # every part is well-formed XML
            ET.fromstring(z.read(n))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        sheets = [s.get("name") for s in wb.iter(NS + "sheet")]
        self.assertEqual(len(sheets), len(set(s.lower() for s in sheets)))
        self.assertTrue(all(len(s) <= 31 and not re.search(r"[\[\]:*?/\\]", s) for s in sheets))
        self.assertEqual(sheets[0], "Case")
        rels = z.read("xl/_rels/workbook.xml.rels").decode()
        ct = z.read("[Content_Types].xml").decode()
        for i in range(1, len(sheets) + 1):
            self.assertIn(f"worksheets/sheet{i}.xml", rels)
            self.assertIn(f"/xl/worksheets/sheet{i}.xml", ct)
        k = sheets.index("Calls") + 1
        ws = ET.fromstring(z.read(f"xl/worksheets/sheet{k}.xml"))
        pane = ws.find(f"{NS}sheetViews/{NS}sheetView/{NS}pane")
        self.assertEqual((pane.get("state"), pane.get("ySplit")), ("frozen", "1"))
        self.assertIsNotNone(ws.find(NS + "autoFilter"))
        self.assertTrue(ws.findall(f"{NS}cols/{NS}col"))
        head = ws.find(f"{NS}sheetData/{NS}row")
        self.assertTrue(all(c.get("s") == "1" for c in head))      # bold header style
        st = ET.fromstring(z.read("xl/styles.xml"))
        self.assertIsNotNone(st.find(f"{NS}fonts/{NS}font/{NS}b"))
        dates = [c for c in ws.iter(NS + "c") if c.get("s") == "2"]
        self.assertTrue(dates)
        v = float(dates[0].find(NS + "v").text)                    # a real Excel date serial
        self.assertTrue(45000 < v < 50000)

    def test_xlsx_escapes_and_limits(self):
        buf = io.BytesIO()
        rows = [{"a": "ctrl\x01char _x0041_ & <tag>", "b": 12345678901234567890, "t": 0.0}]
        export.xlsx_write(buf, [("Bad:/name?" * 5, [("a", "A", "text"), ("b", "B", "raw"), ("t", "T", "time")], rows)], 0)
        z = zipfile.ZipFile(buf)
        x = z.read("xl/worksheets/sheet1.xml").decode()
        ET.fromstring(x)
        self.assertIn("_x0001_", x)
        self.assertIn("_x005F_x0041_", x)
        self.assertIn("12345678901234567890</t>", x)              # long IDs stay text, never rounded
        name = ET.fromstring(z.read("xl/workbook.xml")).find(f"{NS}sheets/{NS}sheet").get("name")
        self.assertLessEqual(len(name), 31)

    def test_kml_ics_vcf(self):
        k = ET.fromstring((self.dir / "locations.kml").read_bytes())
        marks = k.findall(".//{http://www.opengis.net/kml/2.2}Placemark")
        self.assertEqual(len(marks), self.res["records"]["Locations"])
        ics = (self.dir / "calendar.ics").read_bytes()
        self.assertTrue(ics.startswith(b"BEGIN:VCALENDAR\r\n") and ics.endswith(b"END:VCALENDAR\r\n"))
        self.assertTrue(all(len(l) <= 75 for l in ics.split(b"\r\n")))
        self.assertEqual(ics.count(b"BEGIN:VEVENT"), self.res["records"]["Calendar events"])
        self.assertEqual(ics.count(b"BEGIN:VTODO"), self.res["records"]["Reminders"])
        self.assertIn(b"DTSTART;VALUE=DATE:", ics)                 # all-day event
        vcf = (self.dir / "contacts.vcf").read_bytes()
        self.assertEqual(vcf.count(b"BEGIN:VCARD"), self.res["records"]["Contacts"])
        self.assertIn(b"TEL;TYPE=MOBILE:+919845022331", vcf)

    def test_html_report_is_offline_and_printable(self):
        page = (self.dir / "report" / "index.html").read_text(encoding="utf-8")
        for need in ("Contents", "Acquisition and integrity", "verified now", "chain verified", "EX/7", "Exhibit A1",
                     "iPhone 14 Pro", "counter(page)", "counter(pages)", "@page", "assets/report.css", "Calls (5)"):
            self.assertIn(need, page)
        self.assertIn("thead{display:table-header-group}", (self.dir / "report" / "assets" / "report.css").read_text())
        self.assertTrue(list((self.dir / "report" / "assets" / "thumbs").glob("*")))
        self.assertNotIn("not checked", page)
        for p in self.dir.rglob("*.html"):
            self._offline(p.read_text(encoding="utf-8"), p)
        self._offline((self.dir / "report" / "assets" / "report.css").read_text(), "css")

    def _offline(self, text, where):
        self.assertNotRegex(text, r"(?i)<script", where)
        self.assertNotRegex(text, r"(?i)(src|href|poster|action)\s*=\s*[\"']?\s*(https?:|//|ftp:)", where)
        self.assertNotRegex(text, r"(?i)url\(\s*[\"']?\s*(https?:|//)", where)
        self.assertNotRegex(text, r"(?i)@import", where)
        self.assertNotRegex(text, r"(?i)<(link|iframe|object|embed)[^>]+(https?:|//)", where)

    def test_whatsapp_chats(self):
        wdir = self.dir / "whatsapp"
        self.assertTrue((wdir / "index.html").exists())
        chats = [d for d in wdir.iterdir() if d.is_dir()]
        self.assertEqual(len(chats), self.res["whatsapp_chats"])
        for d in chats:
            for f in ("chat.html", "chat.txt", "chat.csv", "chat.json"):
                self.assertTrue((d / f).exists(), d / f)
        team = next(d for d in chats if "Procurement" in d.name)
        page = (team / "chat.html").read_text(encoding="utf-8")
        for cls in ('class="row in', 'class="row out', 'class="q"', 'class="rx"', 'class="sys', 'class="day"'):
            self.assertIn(cls, page)
        self.assertIn(" UTC", page)
        self.assertIn("IST", page)
        sanjay = next(d for d in chats if "Sanjay" in d.name)
        page = (sanjay / "chat.html").read_text(encoding="utf-8")
        self.assertIn("This message was deleted", (next(d for d in chats if "Vendor" in d.name) / "chat.html").read_text(encoding="utf-8"))
        imgs = re.findall(r'<img loading="lazy" src="(media/[^"]+)"', page)
        self.assertTrue(imgs)
        for rel in imgs:
            self.assertTrue((sanjay / rel).exists(), rel)              # media inline, relative, opens on click
        self.assertIn('target="_blank"', page)
        txt = (sanjay / "chat.txt").read_text(encoding="utf-8")
        lines = [l for l in txt.split("\r\n") if l.startswith("[")]
        self.assertTrue(lines)
        for l in lines:
            self.assertRegex(l, r"^\[\d{2}/\d{2}/\d{4}, \d{2}:\d{2}:\d{2}\] [^:]+: ")
        self.assertIn("<attached: media/", txt)
        self.assertIn("image omitted", txt)                           # thumbnail-only picture
        d = json.loads((sanjay / "chat.json").read_text(encoding="utf-8"))
        self.assertEqual(d["schema"], "orchard.whatsapp.chat")
        self.assertTrue(all(m["time_local"].endswith("+05:30") for m in d["messages"] if m["time_local"]))
        rows = list(csv.reader(io.StringIO((sanjay / "chat.csv").read_text(encoding="utf-8-sig"))))
        self.assertEqual(rows[0][10], "ZWAMESSAGE.Z_PK")
        self.assertEqual(len(rows) - 1, len(d["messages"]))

    def test_unknown_codes_exported_raw(self):
        d = json.loads((self.dir / "data" / "export.json").read_text(encoding="utf-8"))
        notes = d["sections"]["note"]
        labels = {c["label"] for c in notes["columns"]}
        self.assertIn("ZISPASSWORDPROTECTED (as stored)", labels)
        self.assertTrue(any(r.get("stored_row") for r in notes["rows"]))
        wa_msgs = json.loads(next((self.dir / "whatsapp").glob("*Procurement*/chat.json")).read_text(encoding="utf-8"))
        poll = next(m for m in wa_msgs["messages"] if m["kind"] == "poll")
        self.assertEqual(poll["type_code"], 46)

    # ---------------------------------------------------------------- package, limits, cancel
    def test_evidence_package(self):
        r = export.run(self.case, self.backup, self.store, {"scopes": ["calls", "contacts"], "formats": ["csv", "vcf", "package"],
                                                             "name": "pkg"})
        d = self.case.folder / "exports" / r["folder"]
        zp = d / r["package"]["file"]
        self.assertEqual(sorted(p.name for p in d.iterdir()), sorted([zp.name, zp.name + ".sha256"]))
        self.assertEqual(sha(zp), r["package"]["sha256"])
        self.assertIn(r["package"]["sha256"], (d / (zp.name + ".sha256")).read_text())
        sealed = [e for e in self.case.audit.entries() if e["action"] == "export.package_sealed"][-1]["details"]
        self.assertEqual(sealed["sha256"], sha(zp))
        self.assertEqual(sealed["sha256_file_sha256"], sha(d / (zp.name + ".sha256")))
        z = zipfile.ZipFile(zp)
        top = z.namelist()[0].split("/")[0]
        names = {n.split("/", 1)[1] for n in z.namelist()}
        for need in ("manifest.csv", "README.txt", "audit/audit_log.jsonl", "audit/audit_excerpt.csv", "data/calls.csv",
                     "contacts.vcf"):
            self.assertIn(need, names)
        man = list(csv.DictReader(io.StringIO(z.read(f"{top}/manifest.csv").decode("utf-8-sig"))))
        for row in man:
            self.assertEqual(hashlib.sha256(z.read(f"{top}/{row['path']}")).hexdigest(), row["sha256"])
        self.assertTrue(export.verify_export(self.case, r["folder"])["ok"])
        # a changed package is reported
        tampered = self.case.folder / "exports" / (r["folder"] + "-copy")
        shutil.copytree(d, tampered)
        with open(tampered / zp.name, "ab") as f:
            f.write(b"x")
        self.assertFalse(export.verify_export(self.case, tampered.name)["ok"])
        shutil.rmtree(tampered)

    def test_limits(self):
        con = self.case.connect()
        mid, ts = con.execute("SELECT id, ts FROM messages WHERE app='iMessage' ORDER BY ts LIMIT 1 OFFSET 3").fetchone()
        con.execute("INSERT INTO bookmarks (kind, ref, note, created) VALUES ('message', ?, 'see', '2026-01-01')", (mid,))
        con.commit(); con.close()
        try:
            r = export.run(self.case, self.backup, self.store, {"scopes": ["messages", "contacts"], "formats": ["json"],
                                                                 "tagged_only": True})
            d = json.loads((self.case.folder / "exports" / r["folder"] / "data" / "export.json").read_text(encoding="utf-8"))
            self.assertEqual([x["id"] for x in d["sections"]["messages"]["rows"]], [mid])
            self.assertEqual(d["sections"]["messages"]["rows"][0]["examiner_note"], "see")
            self.assertEqual(d["sections"]["contacts"]["count"], 0)
            day = time.strftime("%Y-%m-%d", time.gmtime(ts + 330 * 60))
            r = export.run(self.case, self.backup, self.store, {"scopes": ["messages", "whatsapp"], "formats": ["json", "wa_chats"],
                                                                 "since_date": day, "until_date": day})
            d = json.loads((self.case.folder / "exports" / r["folder"] / "data" / "export.json").read_text(encoding="utf-8"))
            lo = export.parse_day(day, 330)
            for sec in ("messages", "whatsapp_messages"):
                for x in d["sections"][sec]["rows"]:
                    self.assertTrue(lo <= x["time_unix"] < lo + 86400)
        finally:
            con = self.case.connect(); con.execute("DELETE FROM bookmarks"); con.commit(); con.close()
        with self.assertRaises(ValueError):
            export.run(self.case, None, None, {"scopes": [], "formats": ["csv"]})
        with self.assertRaises(ValueError):
            export.run(self.case, None, None, {"scopes": ["calls"], "formats": ["package"]})
        with self.assertRaises(ValueError):
            export.run(self.case, None, None, {"scopes": ["calls"], "formats": ["csv"], "since_date": "2026-02-02",
                                                "until_date": "2026-01-01"})

    def test_cancel_leaves_nothing(self):
        before = set((self.case.folder / "exports").iterdir())
        ev = threading.Event(); ev.set()
        with self.assertRaises(export.Cancelled):
            export.run(self.case, self.backup, self.store, {"scope_mode": "whole", "formats": ALL + ["package"]}, cancel=ev)
        self.assertEqual(set((self.case.folder / "exports").iterdir()), before)

    def test_wa_zip_export_new_layout(self):
        from orchard import wa_export
        r = wa_export.export_chats(self.store, self.backup, None, True, {"version": "t"}, processes=0)
        p = Path(r["path"])
        self.assertEqual(p.parent.parent, self.case.folder / "exports")
        self.assertEqual(r["name"], f"{p.parent.name}/{p.name}")
        z = zipfile.ZipFile(p)
        n = z.namelist()
        self.assertTrue(any(x.endswith("/chat.txt") for x in n) and any(x.endswith("/chat.json") for x in n))
        r2 = wa_export.export_chats(self.store, self.backup, None, False, {"version": "t"}, processes=0)
        self.assertNotEqual(r["path"], r2["path"])
        self.assertTrue(p.exists())

    def test_wa_report_extra_sections(self):
        from orchard import wa_report
        g = next(x for x in self.store.groups() if x["subject"] == "Procurement Team")
        _, page = wa_report.group(self.store, g["id"])
        for h in ("Former members", "Reactions", "Forwarded messages"):
            self.assertIn(f"<h2>{h}</h2>", page)
        self.assertIn("By emoji: \U0001F44D 1", page)
        self.assertIn("Who reacted is not recorded", page)          # never claims who reacted
        v = next(x for x in self.store.groups() if x["subject"] == "Vendor Leads")
        _, page = wa_report.group(self.store, v["id"], ["forwards"])
        self.assertIn('<td class="n">5</td>', page)                  # field 17 shown as stored
        self.assertNotIn("<h2>Members</h2>", page)

    # ---------------------------------------------------------------- HTTP
    def test_api(self):
        from http.server import ThreadingHTTPServer
        from orchard.server import State, make_handler
        (self.case.folder / ".backup_password").write_text("pw")
        state = State(Path(self.td.name) / "cases", demo=True)
        state.set_case(Case(self.case.folder))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def call(path, body=None, raw=False):
            req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                         headers={"X-Orchard": "1", "Content-Type": "application/json"},
                                         method="GET" if body is None else "POST")
            with urllib.request.urlopen(req) as r:
                data = r.read()
                return (data, r.headers) if raw else json.loads(data)
        try:
            o = call("/api/case/export/options")
            self.assertEqual(o["tz"], 330)
            self.assertTrue(o["whatsapp"])
            self.assertEqual({s["id"] for s in o["scopes"]}, {k for k, _ in export.SCOPES})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                call("/api/case/export", {"scopes": ["calls"], "formats": []})
            self.assertEqual(cm.exception.code, 400)
            jid = call("/api/case/export", {"scopes": ["calls", "photos"], "formats": ["html", "csv"]})["job"]
            for _ in range(400):
                j = call(f"/api/jobs/{jid}")
                if j["status"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(j["status"], "done", j.get("error"))
            folder = j["result"]["folder"]
            body, hd = call(f"/api/export/f/{urllib.request.quote(folder)}/report/index.html", raw=True)
            self.assertIn("default-src 'none'", hd["Content-Security-Policy"])
            self.assertIn(b"Calls (5)", body)
            body, hd = call(f"/api/export/f/{urllib.request.quote(folder)}/data/calls.csv?download=1", raw=True)
            self.assertTrue(hd["Content-Disposition"].startswith("attachment"))
            self.assertEqual(hashlib.sha256(body).hexdigest(), sha(self.case.folder / "exports" / folder / "data" / "calls.csv"))
            items = call("/api/case/exports")["items"]
            mine = next(x for x in items if x["name"] == folder)
            self.assertEqual(mine["report"], "report/index.html")
            self.assertEqual(mine["manifest_sha256"], sha(self.case.folder / "exports" / folder / "manifest.csv"))
            self.assertTrue(call("/api/case/exports/verify", {"name": folder})["ok"])
            with self.assertRaises(urllib.error.HTTPError) as cm:
                call("/api/export/f/..%2F..%2Fcase.json")
            self.assertEqual(cm.exception.code, 404)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
