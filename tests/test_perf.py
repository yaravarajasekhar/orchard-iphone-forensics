"""Functional tests of the speed work: compression, static caching, the answer cache, paging, query copies.
These check behaviour, not timings (tools/bench_all.py and tools/make_big_case.py measure speed)."""
import gzip
import hashlib
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from orchard import queries, synthetic
from orchard.backup.reader import Backup
from orchard.case import WA_QUERY_INDEXES, AuditLog, Case, ingest, query_copy


def _build():
    td = Path(tempfile.mkdtemp())
    root = synthetic.make_backup(td / "ev", encrypted=False)
    case = Case.create(td / "cases", {"case_number": "P-1", "examiner": "tester"})
    b = Backup(root, case.working)
    b.unlock(None)
    ingest(case, b)
    meta = case.load_meta()
    meta["evidence"] = {"backup_root": str(root)}
    case.save_meta(meta)
    return td, case


class ServerPerfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        from orchard.server import State, make_handler
        cls.td, cls.case = _build()
        cls.state = State(cls.td / "cases", demo=False)
        cls.state.set_case(Case(cls.case.folder))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.state))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def req(self, path, headers=None, method="GET", body=None):
        h = {"X-Orchard": "1", "Content-Type": "application/json"}
        h.update(headers or {})
        r = urllib.request.Request(self.base + path, headers=h, method=method,
                                   data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_json_is_gzipped_only_when_accepted(self):
        st, hd, plain = self.req("/api/case/wa/chats")
        self.assertEqual(st, 200)
        self.assertNotIn("Content-Encoding", hd)
        st, hd, packed = self.req("/api/case/wa/chats", {"Accept-Encoding": "gzip, deflate"})
        self.assertEqual(st, 200)
        self.assertEqual(hd.get("Content-Encoding"), "gzip")
        self.assertEqual(json.loads(gzip.decompress(packed)), json.loads(plain))
        self.assertEqual(int(hd["Content-Length"]), len(packed))

    def test_static_files_have_etag_and_answer_304(self):
        st, hd, body = self.req("/app.js", {"Accept-Encoding": "gzip"})
        self.assertEqual(st, 200)
        etag = hd.get("ETag")
        self.assertTrue(etag)
        self.assertEqual(hd.get("Cache-Control"), "no-cache")
        self.assertEqual(gzip.decompress(body), (Path(__file__).parent.parent / "orchard/web/app.js").read_bytes())
        st, hd, body = self.req("/app.js", {"If-None-Match": etag})
        self.assertEqual(st, 304)
        self.assertEqual(body, b"")
        st, _, _ = self.req("/app.js", {"If-None-Match": '"something-else"'})
        self.assertEqual(st, 200)

    def test_api_answers_are_never_stored_by_the_browser(self):
        _, hd, _ = self.req("/api/case/bookmarks")
        self.assertEqual(hd.get("Cache-Control"), "no-store")

    def test_cached_answer_is_forgotten_after_a_change(self):
        _, _, before = self.req("/api/case/bookmarks")
        self.assertEqual(json.loads(before)["items"], [])
        con = self.case.connect()
        mid = con.execute("SELECT id FROM messages ORDER BY id LIMIT 1").fetchone()[0]
        con.close()
        _, _, again = self.req("/api/case/bookmarks")  # answered from memory
        self.assertEqual(again, before)
        st, _, _ = self.req("/api/case/bookmarks", method="POST", body={"kind": "message", "ref": mid})
        self.assertEqual(st, 200)
        _, _, after = self.req("/api/case/bookmarks")
        self.assertEqual([b["ref"] for b in json.loads(after)["items"]], [mid])
        st, _, _ = self.req(f"/api/case/bookmarks/message/{mid}", method="DELETE")
        self.assertEqual(st, 200)
        _, _, gone = self.req("/api/case/bookmarks")
        self.assertEqual(json.loads(gone)["items"], [])

    def test_routes_that_write_the_audit_log_are_not_cached(self):
        from orchard.server import CACHEABLE
        for path in ("/api/case/file/" + "a" * 40, "/api/case/wa/deepsearch", "/api/case/hashsearch",
                     "/api/case/wa/propagation/1", "/api/case/wa/compare", "/api/case/wa/table/chats",
                     "/api/case/audit", "/api/case", "/api/status", "/api/jobs/abc"):
            self.assertIsNone(CACHEABLE.fullmatch(path), path)


class PagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td, cls.case = _build()

    def test_message_pages_walk_the_whole_conversation(self):
        con = self.case.connect()
        conv = con.execute("SELECT id FROM conversations ORDER BY msg_count DESC LIMIT 1").fetchone()[0]
        want = [r[0] for r in con.execute("SELECT id FROM messages WHERE conv_id=? ORDER BY COALESCE(ts, 0), id", (conv,))]
        got, page = [], queries.messages(con, conv, limit=2)
        got += [m["id"] for m in page["items"]]
        while page["has_after"]:
            last = page["items"][-1]
            page = queries.messages(con, conv, after=(last["ts"], last["id"]), limit=2)
            got += [m["id"] for m in page["items"]]
        self.assertEqual(got, want)
        back, page = [], queries.messages(con, conv, before=(9e12, 10 ** 12), limit=3)
        back = [m["id"] for m in page["items"]] + back
        while page["has_before"]:
            first = page["items"][0]
            page = queries.messages(con, conv, before=(first["ts"], first["id"]), limit=3)
            back = [m["id"] for m in page["items"]] + back
        self.assertEqual(back, want)
        mid = want[len(want) // 2]
        around = [m["id"] for m in queries.messages(con, conv, around=mid, limit=4)["items"]]
        i = want.index(mid)
        self.assertEqual(around, want[i - 2:i + 3])
        con.close()

    def test_timeline_pages_match_one_long_page(self):
        con = self.case.connect()
        kinds = ["message", "call", "item", "file"]
        full = queries.timeline(con, kinds=kinds, limit=100000)
        self.assertTrue(full)
        self.assertEqual([r["ts"] for r in full], sorted(r["ts"] for r in full))
        paged = []
        for off in range(0, len(full), 7):
            paged += queries.timeline(con, kinds=kinds, limit=7, offset=off)
        self.assertEqual([r["ts"] for r in paged], [r["ts"] for r in full])
        self.assertEqual(sorted((r["kind"], r["ref"]) for r in paged), sorted((r["kind"], r["ref"]) for r in full))
        for only in (["call"], ["file"], ["item", "call"]):  # every source keeps the same column names
            rows = queries.timeline(con, kinds=only, limit=5)
            self.assertTrue(all(set(r) == {"kind", "ref", "ts", "app", "action", "who", "detail", "conv_id"} for r in rows))
        mid = full[len(full) // 2]["ts"]
        rng = queries.timeline(con, start=mid, end=mid + 86400 * 3, kinds=kinds, limit=100000)
        self.assertEqual(rng, [r for r in full if mid <= r["ts"] <= mid + 86400 * 3])
        con.close()

    def test_folder_listing_counts_files_below_each_folder(self):
        con = self.case.connect()
        dom = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"
        for parent in ("", "Message", "Message/Media"):
            res = queries.list_dir(con, dom, parent)
            for f in res["items"]:
                if f["flags"] == 2:
                    n = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE domain=? AND flags=1 "
                                    "AND substr(path, 1, ?) = ?", (dom, len(f["path"]) + 1, f["path"] + "/")).fetchone()
                    self.assertEqual((f["child_files"], f["child_bytes"]), (n[0], n[1]), f["path"])
        con.close()


class QueryCopyTests(unittest.TestCase):
    def test_query_copy_has_the_same_rows_and_leaves_the_working_copy_alone(self):
        from orchard import wa
        td, case = _build()
        st = wa.Store(case)
        digest = hashlib.sha256(st.path.read_bytes()).hexdigest()
        self.assertEqual(digest, st.src["working_sha256"])
        qc = query_copy(case, st.path, WA_QUERY_INDEXES, build=False)
        self.assertIsNotNone(qc, "ingest makes the query copy")
        self.assertNotIn(case.folder / "acquisition", qc.parents)
        import sqlite3
        a, b = sqlite3.connect(st.path), sqlite3.connect(qc)
        for t in ("ZWAMESSAGE", "ZWACHATSESSION", "ZWAMEDIAITEM"):
            q = f"SELECT * FROM {t} ORDER BY Z_PK"
            self.assertEqual(a.execute(q).fetchall(), b.execute(q).fetchall(), t)
        idx = {r[0] for r in b.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("orchard_zwamessage_zchatsession_zmessagedate_z_pk", idx)
        a.close(); b.close()
        con = st.db()
        self.assertEqual(Path(con.execute("PRAGMA database_list").fetchone()[2]).resolve(), qc.resolve())
        con.close()
        self.assertEqual(hashlib.sha256(st.path.read_bytes()).hexdigest(), digest)
        self.assertIn("index.query_copy_built", [e["action"] for e in case.audit.entries()])
        # a changed working copy (re-index) makes the copy stale: it is not used until rebuilt
        import os
        os.utime(st.path, ns=(st.path.stat().st_atime_ns, st.path.stat().st_mtime_ns + 10 ** 9))
        self.assertIsNone(query_copy(case, st.path, WA_QUERY_INDEXES, build=False))

    def test_chat_pages_walk_every_message(self):
        from orchard import wa
        td, case = _build()
        st = wa.Store(case)
        for c in st.chats():
            want = [m["pk"] for m in st.all_messages(c["id"])]
            page = st.messages(c["id"], after="-1e12:0", limit=2)
            got = [m["pk"] for m in page["items"]]
            while page["more_after"]:
                page = st.messages(c["id"], after=page["after"], limit=2)
                got += [m["pk"] for m in page["items"]]
            self.assertEqual(got, want, c["name"])


class AuditTailTests(unittest.TestCase):
    def test_chain_stays_valid_when_another_writer_appends(self):
        p = Path(tempfile.mkdtemp()) / "audit.log"
        a, b = AuditLog(p), AuditLog(p)
        a.append("one")
        b.append("two")  # a's remembered tail is now out of date
        a.append("three")
        self.assertEqual(a.verify(), {"ok": True, "entries": 3, "head": a.entries()[-1]["hash"]})
        lines = p.read_text().splitlines()
        e = json.loads(lines[1]); e["details"]["x"] = 1; lines[1] = json.dumps(e)
        p.write_text("\n".join(lines) + "\n")
        self.assertFalse(a.verify()["ok"])


if __name__ == "__main__":
    unittest.main()
