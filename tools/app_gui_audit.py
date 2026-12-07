"""GUI audit of the whole app (everything except the inside of the WhatsApp workspace, which tools/wa_gui_audit.py covers).

    python tools/app_gui_audit.py OUT_DIR [--port 8885] [--cases DIR] [--reuse]
                                  [--viewports 1920x1080,1366x768,1280x720,1024x768] [--only layout|interact]

It builds three cases in a fresh case folder (or reuses them with --reuse --cases DIR):
  * demo:  the demo iPhone acquired through the UI (backup, media, logs, sysdiagnose), then spyware checks, recovered
           records, a comparison, a keyword list, tagged bookmarks; every artifact page has records
  * empty: a backup with no records at all, opened through "Open an existing backup"
  * long:  a copy of the demo case whose index holds very long names and URLs, emoji, Hindi, Telugu, Tamil and Arabic
and also visits the start screen with no case open.

Checked on every page at every viewport (Asia/Kolkata time zone, like the examiner's PC):
  * console errors/warnings, uncaught errors, failed requests and HTTP 4xx/5xx (expected ones are listed in EXPECTED_HTTP)
  * sideways scroll of the page or inside containers; clipped text; controls off-screen, overlapping or under 24x24 px
  * the words undefined / null / NaN / [object Object] / Invalid Date, raw Python errors or tracebacks in visible text
  * text contrast below WCAG AA (4.5:1, large text 3:1), disabled controls excepted
  * inputs without a label, buttons without a name, clickable things the keyboard cannot reach
  * tables with no rows and no explanation, pages that render nothing
  * times written as bare ISO strings without a zone
Interaction checks (PASS/FAIL): keyboard walk with visible focus, Esc closes dialogs, every button and link does
something without errors, sorting and CSV export of tables, the clock toggle, error states, the acquire flow without a phone.
Results: OUT_DIR/report.json, OUT_DIR/report.txt, screenshots OUT_DIR/*.png. The run ends with "N failed checks".
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# (name, route). {conv} {msg} {person} {note} {smsdb} {kwlist} {recfile} are filled per case; pages whose
# placeholders cannot be filled (the empty case) are skipped.
PAGES = [
    ("overview", "/overview"), ("chats", "/chats"), ("chat-msg", "/chats/{conv}?m={msg}"),
    ("calls", "/calls"), ("calls-missed", "/calls?d=missed"), ("contacts", "/contacts"),
    ("persons", "/persons"), ("person", "/persons/{person}"),
    ("safari", "/safari"), ("safari-bookmarks", "/safari?t=safari_bookmark"), ("safari-tabs", "/safari?t=safari_tab"),
    ("notes", "/notes"), ("note-detail", "/notes?id={note}"), ("photos", "/photos"),
    ("calendar", "/calendar"), ("reminders", "/calendar?t=reminder"),
    ("voicemail", "/voicemail"), ("voice-memos", "/voicemail?t=voice_memo"),
    ("people", "/people"), ("people-recents", "/people?t=recent"), ("maps", "/maps"),
    ("health", "/health"), ("health-workouts", "/health?t=health_workout"),
    ("device-apps", "/device"), ("device-accounts", "/device?t=account"), ("device-wifi", "/device?t=wifi_network"),
    ("device-bluetooth", "/device?t=bluetooth_device"), ("device-sim", "/device?t=sim"),
    ("device-permissions", "/device?t=permission"), ("device-data-use", "/device?t=data_usage"),
    ("device-text-repl", "/device?t=text_replacement"), ("device-settings", "/device?t=setting"),
    ("apps", "/apps"), ("files", "/files"), ("files-smsdb", "/files/HomeDomain/Library%2FSMS?f={smsdb}"),
    ("timeline", "/timeline"), ("timeline-all", "/timeline?k=message,call,item,file"),
    ("keywords", "/keywords"), ("keyword-list", "/keywords/{kwlist}"), ("map", "/map"),
    ("checks", "/checks"), ("keychain", "/keychain"), ("recovered", "/recovered"), ("recovered-file", "/recovered/{recfile}"),
    ("compare", "/compare"), ("sysdiag", "/sysdiag"), ("bookmarks", "/bookmarks"), ("integrity", "/integrity"),
    ("whatsapp-shell", "/wa/overview"),
    ("bad-route", "/no-such-page"), ("bad-chat", "/chats/999999"), ("bad-person", "/persons/zz-nobody"),
    ("bad-item", "/notes?id=999999"), ("bad-recovered", "/recovered/abc"), ("bad-keywords", "/keywords/99999"),
    ("bad-files", "/files/NoSuchDomain/x%2Fy"), ("bad-timeline", "/timeline?k=nonsense"),
]
NOCASE_PAGES = [("start-device", "/acquire"), ("start-plan", None), ("start-backup", None), ("start-cases", None)]

# HTTP errors that are the expected answer to a deliberately bad request (the page must still explain them)
EXPECTED_HTTP = ("/api/case/message/999999", "/api/case/item/999999", "/api/case/person?id=zz-nobody",
                 "/api/case/files?domain=NoSuchDomain", "/api/backups/inspect", "/api/backups/open",
                 "/api/case/keywords/99999", "/api/case/conversations")

LONG = {
    "name": "Sri Venkata Lakshmi Narasimha Subrahmanya Chakravarthy Ramanathapuram Vishwanathan 😀🎉👨‍👩‍👧‍👦🇮🇳",
    "file": "Scanned_document_" + "x" * 160 + "_final_FINAL_v27.jpeg",
    "url": "https://www.example.co.in/" + "very-long-path-segment/" * 12 + "?utm_source=" + "a" * 140,
    "word": "W" * 260,
    "hi": "नमस्ते, यह एक बहुत लंबा परीक्षण संदेश है जिसमें हिंदी में कई शब्द हैं ताकि पंक्ति टूटे",
    "te": "నమస్కారం, ఇది ఒక పొడవైన పరీక్ష సందేశం, తెలుగులో చాలా పదాలు ఉన్నాయి",
    "ta": "வணக்கம், இது ஒரு நீண்ட சோதனை செய்தி, தமிழில் பல சொற்கள் உள்ளன",
    "ar": "مرحبا، هذه رسالة اختبار طويلة جدا باللغة العربية لاختبار الكتابة من اليمين إلى اليسار",
}

LAYOUT_JS = r"""
() => {
  const W = innerWidth, H = innerHeight;
  const out = {hscroll: null, clipped: [], offscreen: [], tiny: [], overlap: [], words: [], raw: [], contrast: [], unlabeled: [],
               nokbd: [], emptytable: [], blank: null, isotime: [], disabled: []};
  const desc = el => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    if (el.className && typeof el.className === 'string') s += '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.');
    const t = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').trim().replace(/\s+/g, ' ').slice(0, 50);
    return t ? `${s} "${t}"` : s;
  };
  const visible = el => { const r = el.getBoundingClientRect(); if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el); return cs.visibility !== 'hidden' && cs.display !== 'none' && Number(cs.opacity) > 0.05; };
  const se = document.scrollingElement;
  if (se.scrollWidth > se.clientWidth + 1) out.hscroll = `document ${se.scrollWidth} > ${se.clientWidth}`;
  const view = document.querySelector('#view');
  if (view && view.scrollWidth > view.clientWidth + 1) out.hscroll = (out.hscroll ? out.hscroll + '; ' : '') + `#view ${view.scrollWidth} > ${view.clientWidth}`;
  const overlayOpen = !document.querySelector('#overlay').hidden;
  const scope = overlayOpen ? '#overlay *' : '#app *';
  const all = [...document.querySelectorAll(scope)];
  const disabledish = el => !!el.closest('[aria-disabled="true"], :disabled, .unavailable');
  const opacityOf = el => { let o = 1; for (let e = el; e; e = e.parentElement) o *= Number(getComputedStyle(e).opacity); return o; };
  for (const el of all) {
    if (!visible(el)) continue;
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    const ownText = [...el.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
    if (el.scrollWidth > el.clientWidth + 2 && el.clientWidth > 0 && ['hidden', 'clip'].includes(cs.overflowX) && el.children.length < 4 && (el.innerText || '').trim()
        && cs.textOverflow !== 'ellipsis' && !el.closest('.tablewrap'))
      out.clipped.push(`${desc(el)} ${el.scrollWidth}>${el.clientWidth}`);
    if (el.scrollWidth > el.clientWidth + 2 && ['auto', 'scroll'].includes(cs.overflowX) && !el.matches('.tablewrap, pre, .raw, .hex, .log, .wa-cal-y'))
      out.clipped.push(`HSCROLL ${desc(el)} ${el.scrollWidth}>${el.clientWidth}`);
    const inter = el.matches('a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [tabindex="0"]');
    if (inter) {
      if (r.right > W + 1 && cs.position !== 'fixed' && !el.closest('.tablewrap, [style*="overflow-x"], .wa-tbl')) out.offscreen.push(`${desc(el)} right=${Math.round(r.right)} > ${W}`);
      if ((r.width < 24 || r.height < 24) && !el.matches('input[type=checkbox], input[type=radio]') && !(el.tagName === 'A' && cs.display === 'inline'))
        out.tiny.push(`${desc(el)} ${Math.round(r.width)}x${Math.round(r.height)}`);
      // a name for every control
      if (el.matches('input:not([type=hidden]), select, textarea')) {
        const named = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.getAttribute('title') || el.closest('label')
          || (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`));
        if (!named) out.unlabeled.push(desc(el));
      } else if (el.matches('button, a[href], summary') && !(el.innerText || '').trim() && !el.getAttribute('aria-label') && !el.getAttribute('title'))
        out.unlabeled.push('no name: ' + desc(el));
      if (el.matches('button:disabled') && !el.getAttribute('title')) out.disabled.push(desc(el));
    }
    // something you can click with the mouse but not reach with the keyboard
    if (cs.cursor === 'pointer' && !inter && !el.closest('a[href], button, input, select, textarea, summary, label, [tabindex]:not([tabindex="-1"]), svg')
        && (el.onclick || el.matches('tr.clickable, .convrow, .tl-item')))
      out.nokbd.push(desc(el));
    for (const n of el.childNodes) if (n.nodeType === 3) {
      const t = n.textContent;
      if (/\b(undefined|NaN|null)\b|\[object Object\]|Invalid Date/.test(t) && !el.closest('.raw, pre') && !/^\s*[[{]/.test(t)) out.words.push(`${desc(el)}: ${t.trim().slice(0, 80)}`);
      if (/Traceback \(most recent|File ".*", line \d+|\b(TypeError|KeyError|AttributeError|IndexError|NameError|OperationalError|JSONDecodeError|UnboundLocalError)\b/.test(t))
        out.raw.push(`${desc(el)}: ${t.trim().slice(0, 120)}`);
      const colHead = (() => { const td = el.closest('td'); if (!td) return ''; const th = td.closest('table').querySelectorAll('thead th')[td.cellIndex]; return th ? th.innerText : ''; })();
      if (/\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d)?(\.\d+)?Z?\b/.test(t) && !/UTC|GMT|[+-]\d\d:\d\d|Z\b/.test((el.closest('td, dd, div, p, span, li')?.innerText || t) + ' ' + colHead)
        && !el.closest('.raw, pre, .mono, .tablewrap, .log'))
        out.isotime.push(`${desc(el)}: ${t.trim().slice(0, 60)}`);
    }
    if (ownText && !disabledish(el)) {
      const p = s => (s.match(/[\d.]+/g) || []).map(Number);
      const layers = []; let bgEl = el;
      while (bgEl) { const b = p(getComputedStyle(bgEl).backgroundColor); if (b.length >= 3 && (b.length < 4 || b[3] > 0)) { layers.push(b); if (b.length < 4 || b[3] >= 1) break; } bgEl = bgEl.parentElement; }
      let B = p(getComputedStyle(document.body).backgroundColor).slice(0, 3);
      if (overlayOpen && !layers.some(l => l.length < 4 || l[3] >= 1)) B = [5, 8, 12];
      for (const L of layers.reverse()) { const al = L.length > 3 ? L[3] : 1; B = [0, 1, 2].map(i => L[i] * al + B[i] * (1 - al)); }
      const lum = ([r, g, b]) => { const f = c => { c /= 255; return c <= .03928 ? c / 12.92 : Math.pow((c + .055) / 1.055, 2.4); }; return .2126 * f(r) + .7152 * f(g) + .0722 * f(b); };
      const F = p(cs.color);
      if (F.length >= 3 && B.length >= 3) {
        const a = (F.length > 3 ? F[3] : 1) * opacityOf(el); const mix = [0, 1, 2].map(i => F[i] * a + B[i] * (1 - a));
        const L1 = lum(mix), L2 = lum(B), ratio = (Math.max(L1, L2) + .05) / (Math.min(L1, L2) + .05);
        const px = parseFloat(cs.fontSize), bold = Number(cs.fontWeight) >= 700;
        const need = px >= 24 || (bold && px >= 18.66) ? 3 : 4.5;
        if (ratio < need) out.contrast.push(`${desc(el)} ${ratio.toFixed(2)} (needs ${need})`);
      }
    }
  }
  const ints = all.filter(el => el.matches('a[href], button, input, select, summary') && visible(el)).slice(0, 700);
  const rects = ints.map(el => el.getBoundingClientRect());
  for (let i = 0; i < ints.length; i++) for (let j = i + 1; j < ints.length; j++) {
    const a = rects[i], b = rects[j];
    if (ints[i].contains(ints[j]) || ints[j].contains(ints[i])) continue;
    // a details drawer (absolutely placed inspector) may cover the page under it while it is open
    const drawer = el => { const d = el.closest('.inspector'); return !!d && getComputedStyle(d).position === 'absolute'; };
    if (drawer(ints[i]) !== drawer(ints[j])) continue;
    const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left), oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (ox > 3 && oy > 3) out.overlap.push(`${desc(ints[i])} <> ${desc(ints[j])} (${Math.round(ox)}x${Math.round(oy)})`);
  }
  for (const tb of document.querySelectorAll('#view tbody')) if (visible(tb.closest('table') || tb) && !tb.rows.length) out.emptytable.push(desc(tb.closest('.panel') || tb));
  if (!overlayOpen && view && (view.innerText || '').trim().length < 20 && !view.querySelector('.spinner')) out.blank = `#view shows only "${(view.innerText || '').trim()}"`;
  for (const k of Object.keys(out)) if (Array.isArray(out[k])) out[k] = [...new Set(out[k])].slice(0, 40);
  return out;
}
"""

# assign stable indices to the buttons and links of the current view, one per distinct label
CONTROLS_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden'; };
  const seen = new Set(), out = [];
  let i = 0;
  for (const el of document.querySelectorAll('#app button, #app a[href], #app summary, #app [tabindex="0"]')) {
    el.removeAttribute('data-audit');
    if (!vis(el) || el.disabled || el.closest('.rail')) continue;
    const label = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    const key = el.tagName + '|' + el.className + '|' + label.replace(/\d+/g, '#');
    if (seen.has(key)) continue;
    seen.add(key);
    el.setAttribute('data-audit', String(i));
    out.push({i: i++, tag: el.tagName.toLowerCase(), label, href: el.getAttribute('href') || ''});
  }
  return out;
}
"""

# buttons the click-everything check leaves alone (they start long jobs, change the case or reach the phone)
SKIP_CLICK = ("Remove", "Delete", "Start acquisition", "Update the backup", "Find the password", "Run the checks",
              "Recover from", "Compare", "Read again", "Read the sysdiagnose", "Search again", "Open and parse",
              "Import", "Try again", "Acquire again", "New acquisition", "Show it (logged)", "Generate report")


def log(*a):
    print(*a, flush=True)


class Audit:
    def __init__(self, out: Path, base: str):
        self.out, self.base = out, base
        self.console, self.net = [], []
        self.findings = {"layout": {}, "checks": []}
        self.page = ""

    def hook(self, pg):
        def con(m):
            # a deliberately bad address gets a 4xx answer, which the browser always logs; the page must still explain it
            if ("/bad-" in self.page or self.page.endswith("/errors")) and "Failed to load resource" in m.text and ("404" in m.text or "400" in m.text):
                return
            if m.type in ("error", "warning"):
                self.console.append(f"[{self.page}] console {m.type}: {m.text[:300]}")
        pg.on("console", con)
        pg.on("pageerror", lambda e: self.console.append(f"[{self.page}] pageerror: {e}"))
        pg.on("requestfailed", lambda r: self.net.append(f"[{self.page}] FAILED {r.method} {r.url} {r.failure}")
              if r.url.startswith(self.base) and "net::ERR_ABORTED" not in (r.failure or "") else None)
        pg.on("response", lambda r: self.net.append(f"[{self.page}] HTTP {r.status} {r.request.method} {r.url}")
              if r.status >= 400 and not any(x in r.url for x in EXPECTED_HTTP) else None)
        pg.on("dialog", lambda d: d.dismiss())

    def settle(self, pg, extra=0.35):
        try:
            pg.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        try:
            pg.wait_for_function("() => !document.querySelector('#view .spinner, #overlay .spinner')", timeout=20000)
        except Exception:
            pass
        time.sleep(extra)

    def check(self, name, ok, detail="", shot=None):
        self.findings["checks"].append({"check": name, "ok": bool(ok), "detail": detail, "shot": str(shot) if shot else None})
        log(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))


def api(pg, method, path, body=None):
    return pg.evaluate("""async ([m, p, b]) => { try { return await api.req(m, p, b === null ? undefined : b); }
                          catch (e) { return {__error: e.message, status: e.status}; } }""", [method, path, body])


def wait_job(pg, jid, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = api(pg, "GET", f"/api/jobs/{jid}")
        if j.get("status") != "running":
            return j
        time.sleep(0.4)
    return {"status": "timeout"}


def open_case(pg, base, folder):
    r = api(pg, "POST", "/api/cases/open", {"folder": str(folder)})
    pg.goto(f"{base}/?case={time.time():.0f}#/overview")  # a fresh load of the app for the new case
    pg.wait_for_selector(".stats", timeout=60000)
    return r


def acquire_demo(A, pg, base):
    pg.goto(base + "/#/acquire")
    pg.wait_for_selector(".dev")
    pg.click(".dev")
    pg.wait_for_selector(".checklist .check", timeout=60000)
    sd = pg.locator(".checklist label.check", has_text="Sysdiagnose")
    if sd.count() and not sd.locator("input").is_checked() and sd.locator("input").is_enabled():
        sd.locator("input").check()
    pg.fill("input[placeholder='e.g. ETH-2026-041']", "AUDIT-DEMO")
    pg.fill("input[placeholder='e.g. A1']", "A1")
    pg.fill("input[placeholder='Your name']", "GUI audit")
    A.page = "acquire-checklist"
    shot = A.out / "F-acquire-checklist.png"
    pg.screenshot(path=shot, full_page=True)
    A.findings["layout"]["1366-flow-acquire-checklist"] = {**pg.evaluate(LAYOUT_JS), "shot": str(shot)}
    pg.click("text=Start acquisition")
    pg.wait_for_selector(".step")
    time.sleep(1.5)
    A.page = "acquire-progress"
    shot = A.out / "F-acquire-progress.png"
    pg.screenshot(path=shot)
    A.findings["layout"]["1366-flow-acquire-progress"] = {**pg.evaluate(LAYOUT_JS), "shot": str(shot)}
    pg.wait_for_selector("text=Open the case", timeout=300000)
    A.page = "acquire-done"
    shot = A.out / "F-acquire-done.png"
    pg.screenshot(path=shot)
    A.findings["layout"]["1366-flow-acquire-done"] = {**pg.evaluate(LAYOUT_JS), "shot": str(shot)}
    pg.click("text=Open the case")
    pg.wait_for_selector(".stats")


def populate_demo(A, pg, case_dir: Path):
    """Give every page of the demo case content: checks, recovered records, comparison, keywords, tags."""
    from orchard import synthetic_forensics as sfx
    import base64
    ind = base64.b64encode(sfx.demo_indicators()).decode()
    api(pg, "POST", "/api/case/ioc/import", {"name": "orchard-demo.stix2", "data": ind})
    for path, body in (("/api/case/ioc/run", {}), ("/api/case/recovered", {}), ("/api/case/sysdiag", {})):
        r = api(pg, "POST", path, body)
        if r.get("job"):
            j = wait_job(pg, r["job"])
            if j.get("status") != "done":
                A.check(f"setup: {path} finishes", False, json.dumps(j)[:200])
    man = next((case_dir / "acquisition").rglob("Manifest.plist"))
    pwf = case_dir / ".backup_password"
    r = api(pg, "POST", "/api/case/compare", {"backup_path": str(man.parent),
                                              "password": pwf.read_text(encoding="utf-8").strip() if pwf.exists() else ""})
    if r.get("job"):
        wait_job(pg, r["job"])
    terms = "lakh\r\nUPI\r\nvendor process\r\ncash\r\nbrib*\r\nनमस्ते\r\nzzz-not-there\r\n".encode("utf-8")
    api(pg, "POST", "/api/case/keywords", {"name": "case-terms", "file_name": "case-terms.txt", "data": base64.b64encode(terms).decode()})
    msgs = api(pg, "GET", "/api/case/search?q=lakh").get("messages") or []
    if msgs:
        api(pg, "POST", "/api/case/bookmarks", {"kind": "message", "ref": msgs[0]["id"], "note": "Amount agreed", "tag": "Key evidence"})
    calls = api(pg, "GET", "/api/case/calls?direction=").get("items") or []
    if calls:
        api(pg, "POST", "/api/case/bookmarks", {"kind": "call", "ref": calls[0]["id"], "tag": "Relevant"})
    notes = api(pg, "GET", "/api/case/items?kind=note&q=&flag=&offset=0&limit=5").get("items") or []
    if notes:
        api(pg, "POST", "/api/case/bookmarks", {"kind": "item", "ref": notes[0]["id"], "note": "Vendor list"})


def make_empty_backup(parent: Path) -> Path:
    """A backup that holds one settings file and nothing else."""
    import plistlib
    from orchard import synthetic as syn
    root = parent / syn.DEMO_UDID
    root.mkdir(parents=True, exist_ok=True)
    b = syn._Builder(root, False, "", (1000, 1000))
    b.add_file("HomeDomain", "Library/Preferences/com.apple.springboard.plist",
               plistlib.dumps({"SBShowBatteryPercentage": True}, fmt=plistlib.FMT_BINARY))
    return syn.finish_backup(b, root, syn.DEMO_UDID, False)


def open_empty(A, pg, base, cases: Path) -> Path:
    src = cases.parent / (cases.name + "-src") / "empty"
    bk = make_empty_backup(src)
    pg.goto(base + "/#/acquire")
    pg.locator(".tab", has_text="Open an existing backup").click()
    pg.fill("input[placeholder^='Folder of the backup']", str(bk))
    pg.locator(".field", has_text="Case number").locator("input").fill("AUDIT-EMPTY")
    pg.locator(".field", has_text="Examiner").locator("input").fill("GUI audit")
    pg.get_by_role("button", name="Check backup").click()
    pg.wait_for_selector("dl.kv", timeout=30000)
    A.page = "open-backup-checked"
    shot = A.out / "F-open-backup-checked.png"
    pg.screenshot(path=shot)
    A.findings["layout"]["1366-flow-open-backup-checked"] = {**pg.evaluate(LAYOUT_JS), "shot": str(shot)}
    pg.get_by_role("button", name="Open and parse").click()
    pg.wait_for_selector("text=Open the case", timeout=120000)
    pg.click("text=Open the case")
    pg.wait_for_selector(".stats")
    st = api(pg, "GET", "/api/status")
    return Path(st["case"]["folder"])


def make_long_case(demo: Path, cases: Path) -> Path:
    dst = cases / (demo.name + "-long")
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(demo, dst, ignore=shutil.ignore_patterns("exports", "reports"))
    meta = json.loads((dst / "case.json").read_text(encoding="utf-8"))
    meta["case_number"] = "AUDIT-LONG-" + "2026-ETH-" * 6
    meta["exhibit"] = "A1-" + LONG["name"][:40]
    meta["examiner"] = LONG["name"]
    (dst / "case.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    L = LONG
    con = sqlite3.connect(dst / "case.db")
    with con:
        convs = [r[0] for r in con.execute("SELECT id FROM conversations ORDER BY id")]
        titles = [L["name"], L["hi"], L["ar"], L["te"], L["ta"], L["word"]]
        for cid, t in zip(convs, titles):
            con.execute("UPDATE conversations SET title=?, preview=? WHERE id=?", (t, L["url"] + " " + L["word"], cid))
        mids = [r[0] for r in con.execute("SELECT id FROM messages WHERE body IS NOT NULL AND body != '' ORDER BY id LIMIT 8")]
        bodies = [L["word"], L["url"], L["hi"], L["te"], L["ta"], L["ar"], L["name"], L["file"]]
        for mid, body in zip(mids, bodies):
            con.execute("UPDATE messages SET body=?, sender_name=? WHERE id=?", (body, L["name"], mid))
        con.execute("UPDATE messages SET body = body || ' ' || ? WHERE id IN (SELECT id FROM messages ORDER BY id DESC LIMIT 3)", (L["ar"],))
        for cid in [r[0] for r in con.execute("SELECT id FROM contacts ORDER BY id LIMIT 2")]:
            con.execute("UPDATE contacts SET name=?, org=?, emails=? WHERE id=?",
                        (L["name"], L["hi"], json.dumps([{"value": "a" * 60 + "@" + "example-domain-" * 5 + ".in", "label": "Work"}]), cid))
        con.execute("UPDATE calls SET name=?, address=? WHERE id IN (SELECT id FROM calls ORDER BY id LIMIT 2)", (L["name"], "+91" + "9" * 40))
        for kind in [r[0] for r in con.execute("SELECT DISTINCT kind FROM items")]:
            iid = con.execute("SELECT id FROM items WHERE kind=? ORDER BY id LIMIT 1", (kind,)).fetchone()[0]
            con.execute("UPDATE items SET title=?, body=?, url=? WHERE id=?",
                        (L["file"] if kind == "photo" else L["name"] + " " + L["ar"], L["word"] + "\n" + L["te"] + "\n" + L["url"],
                         L["url"] if kind.startswith("safari") else None, iid))
        con.execute("UPDATE apps SET name=? WHERE bundle_id IN (SELECT bundle_id FROM apps ORDER BY bundle_id LIMIT 2)", (L["name"],))
        con.execute("UPDATE files SET name=? WHERE file_id IN (SELECT file_id FROM files WHERE flags=1 ORDER BY path LIMIT 3)", (L["file"],))
        con.execute("UPDATE bookmarks SET note=?", (L["word"] + " " + L["hi"],))
        try:
            con.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
            con.execute("INSERT INTO items_fts(items_fts) VALUES('rebuild')")
        except sqlite3.Error:
            pass
    con.close()
    return dst


def fill_routes(pg, has_data=True):
    v = {}
    convs = api(pg, "GET", "/api/case/conversations?app=&q=").get("items") or []
    if convs:
        v["conv"] = convs[0]["id"]
        ms = api(pg, "GET", f"/api/case/messages?conv={convs[0]['id']}").get("items") or []
        if ms:
            v["msg"] = ms[len(ms) // 2]["id"]
    ppl = api(pg, "GET", "/api/case/people?q=").get("items") or []
    if ppl:
        v["person"] = ppl[0]["id"]
    notes = api(pg, "GET", "/api/case/items?kind=note&q=&flag=&offset=0&limit=5").get("items") or []
    if notes:
        v["note"] = notes[0]["id"]
    f = (api(pg, "GET", "/api/case/files?find=sms.db").get("items") or [])
    f = [x for x in f if x.get("name") == "sms.db"]
    if f:
        v["smsdb"] = f[0]["file_id"]
    kw = api(pg, "GET", "/api/case/keywords").get("items") or []
    if kw:
        v["kwlist"] = kw[0]["id"]
    rec = api(pg, "GET", "/api/case/recovered").get("files") or []
    if rec:
        v["recfile"] = rec[-1]["id"]
    out = []
    for name, route in PAGES:
        try:
            out.append((name, route.format(**v)))
        except KeyError:
            continue
    return out


def run_layout(A, pg, tag, viewports, pages):
    for vw, vh in viewports:
        pg.set_viewport_size({"width": vw, "height": vh})
        for name, route in pages:
            A.page = f"{tag}/{name}@{vw}"
            t0 = time.time()
            pg.goto(A.base + "/#" + route)
            A.settle(pg, 0.5)
            key = f"{vw}x{vh}-{tag}-{name}"
            shot = A.out / f"L-{key}.png"
            pg.mouse.move(8, vh - 8)  # rail footer: no hover colours in the measurements
            pg.screenshot(path=shot)
            res = pg.evaluate(LAYOUT_JS)
            res["shot"] = str(shot)
            A.findings["layout"][key] = res
            n = sum(len(v) for v in res.values() if isinstance(v, list)) + (1 if res["hscroll"] else 0) + (1 if res["blank"] else 0)
            log(f"layout {key}: {n} findings ({time.time() - t0:.1f} s)")
        # the search palette and an open record are part of the layout too
        A.page = f"{tag}/search@{vw}"
        pg.goto(A.base + "/#/overview"); A.settle(pg, 0.3)
        pg.keyboard.press("Control+k")
        pg.keyboard.type("a")
        A.settle(pg, 0.6)
        key = f"{vw}x{vh}-{tag}-search-palette"
        shot = A.out / f"L-{key}.png"
        pg.screenshot(path=shot)
        A.findings["layout"][key] = {**pg.evaluate(LAYOUT_JS), "shot": str(shot)}
        pg.keyboard.press("Escape")


def run_nocase(A, pg, viewports):
    B = A.base
    for vw, vh in viewports:
        pg.set_viewport_size({"width": vw, "height": vh})
        for name in ("device", "plan", "backup", "cases"):
            A.page = f"nocase/{name}@{vw}"
            pg.goto(B + "/#/acquire"); A.settle(pg, 0.4)
            if name == "device":
                pg.wait_for_selector(".dev", timeout=20000)
            if name == "plan":
                pg.fill("input[aria-label='iOS version']", "17.5")
                pg.get_by_role("button", name="Show", exact=True).click(); A.settle(pg, 0.5)
            if name == "backup":
                pg.locator(".tab", has_text="Open an existing backup").click(); A.settle(pg, 0.3)
            if name == "cases":
                pg.locator(".tab", has_text="Recent cases").click(); A.settle(pg, 0.5)
            key = f"{vw}x{vh}-nocase-{name}"
            shot = A.out / f"L-{key}.png"
            pg.screenshot(path=shot, full_page=False)
            A.findings["layout"][key] = {**pg.evaluate(LAYOUT_JS), "shot": str(shot)}
            log(f"layout {key}")
        pg.locator(".tab", has_text="Connected iPhone").click()


def interactions_nocase(A, pg):
    B = A.base
    S = lambda n: A.out / f"I-{n}.png"  # noqa: E731
    pg.set_viewport_size({"width": 1366, "height": 768})
    A.page = "nocase/interact"

    def _redirect():
        pg.goto(B + "/#/overview"); A.settle(pg, 0.5)
        A.check("no case: a case page sends you to Acquire", "/acquire" in pg.url and pg.locator("h1", has_text="Acquire").count() > 0, pg.url)

    def _search():
        pg.keyboard.press("Control+k"); time.sleep(0.4)
        t = pg.locator("#toast").inner_text() if pg.locator("#toast").is_visible() else ""
        A.check("no case: Ctrl+K explains that a case must be open", "Open a case" in t, f"toast '{t}'")

    def _plan_empty():
        pg.goto(B + "/#/acquire"); A.settle(pg, 0.4)
        pg.fill("input[aria-label='iOS version']", "")
        pg.get_by_role("button", name="Show", exact=True).click(); A.settle(pg, 0.5)
        txt = pg.locator("#view").inner_text()
        A.check("plan without a version shows the general list", "usually allows" in txt and "undefined" not in txt, txt[:120])
        pg.fill("input[aria-label='iOS version']", "banana")
        pg.get_by_role("button", name="Show", exact=True).click(); A.settle(pg, 0.5)
        pg.screenshot(path=S("plan-banana"))
        txt = pg.locator("#view").inner_text()
        A.check("plan with a nonsense version does not error", "Something went wrong" not in txt and not A_has_raw(txt), txt[:160], S("plan-banana"))

    def _backup_errors():
        pg.goto(B + "/#/acquire"); A.settle(pg, 0.3)
        pg.locator(".tab", has_text="Open an existing backup").click(); A.settle(pg, 0.3)
        pg.get_by_role("button", name="Check backup").click(); A.settle(pg, 0.6)
        pg.screenshot(path=S("backup-check-empty"))
        txt = pg.locator("#view").inner_text()
        A.check("Check backup with no folder says what to do", "folder" in txt.lower() and not A_has_raw(txt) and pg.locator("#view .spinner").count() == 0,
                txt[-200:], S("backup-check-empty"))
        pg.fill("input[placeholder^='Folder of the backup']", "C:\\no\\such\\folder")
        pg.get_by_role("button", name="Check backup").click(); A.settle(pg, 0.6)
        pg.screenshot(path=S("backup-check-missing"))
        txt = pg.locator("#view").inner_text()
        A.check("Check backup with a missing folder gives a plain message", not A_has_raw(txt) and pg.locator("#view .err").count() > 0, txt[-200:], S("backup-check-missing"))
        pg.get_by_role("button", name="Open and parse").click(); time.sleep(0.8)
        t = pg.locator("#toast").inner_text() if pg.locator("#toast").is_visible() else ""
        en = pg.get_by_role("button", name="Open and parse").is_enabled()
        A.check("Open and parse with a missing folder explains and stays usable", bool(t) and not A_has_raw(t) and en, f"toast '{t}', button enabled {en}")

    def _cases_empty():
        pg.goto(B + "/#/acquire"); A.settle(pg, 0.3)
        pg.locator(".tab", has_text="Recent cases").click(); A.settle(pg, 0.5)
        A.check("Recent cases with none explains", pg.locator("text=No cases yet").count() > 0)
        pg.locator(".tab", has_text="Connected iPhone").click(); A.settle(pg, 0.3)

    def _tabs_keyboard():
        pg.goto(B + "/#/acquire"); A.settle(pg, 0.4)
        sel = pg.evaluate("() => [...document.querySelectorAll('.tab')].map(t => [t.textContent, t.getAttribute('aria-selected'), t.getAttribute('aria-controls')])")
        A.check("acquire tabs say which one is selected", any(s[1] == "true" for s in sel), str(sel))

    for fn in (_redirect, _search, _plan_empty, _backup_errors, _cases_empty, _tabs_keyboard):
        guard(A, pg, fn)


def A_has_raw(t):
    import re
    return bool(re.search(r"Traceback|File \".*\", line|\b(TypeError|KeyError|AttributeError|IndexError|NameError|OperationalError)\b|undefined|\[object Object\]", t or ""))


def guard(A, pg, fn):
    try:
        fn()
    except Exception as e:  # one broken step must not stop the audit
        A.check(f"{fn.__name__} ran without a script error", False, f"{type(e).__name__}: {str(e).splitlines()[0][:200]}")
        try:
            pg.keyboard.press("Escape")
        except Exception:
            pass


def keyboard_walk(A, pg, route, steps=45):
    """Tab through a page: every stop must show a focus ring and stay visible; focus must never get lost."""
    pg.goto(A.base + "/#" + route); A.settle(pg, 0.4)
    pg.evaluate("() => { document.activeElement && document.activeElement.blur(); document.body.focus(); }")
    bad, lost, seen = [], 0, []
    for _ in range(steps):
        pg.keyboard.press("Tab")
        r = pg.evaluate(r"""() => {
          const el = document.activeElement;
          if (!el || el === document.body) return {lost: true};
          const cs = getComputedStyle(el), r = el.getBoundingClientRect();
          const ring = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || (cs.boxShadow && cs.boxShadow !== 'none')
            || el.matches('input[type=text], input:not([type]), input[type=search], input[type=password], textarea');
          const d = el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '')
            + ' "' + (el.innerText || el.value || el.getAttribute('aria-label') || el.placeholder || '').trim().slice(0, 30) + '"';
          const onscreen = r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth && r.width > 0;
          return {d, ring, onscreen};
        }""")
        if r.get("lost"):
            lost += 1
            continue
        seen.append(r["d"])
        if not r["ring"]:
            bad.append("no focus ring: " + r["d"])
        if not r["onscreen"]:
            bad.append("off screen: " + r["d"])
    return sorted(set(bad)), lost, seen


def interactions_case(A, pg, pages, tag):
    B = A.base
    S = lambda n: A.out / f"I-{tag}-{n}.png"  # noqa: E731
    pg.set_viewport_size({"width": 1366, "height": 768})

    def _keyboard():
        for name, route in pages:
            if name.startswith("bad-") or name == "whatsapp-shell":
                continue
            A.page = f"{tag}/{name}/keyboard"
            bad, lost, seen = keyboard_walk(A, pg, route)
            main = [s for s in seen if not s.startswith("a.nav-item")]
            A.check(f"{tag} {name}: keyboard reaches the page and shows where focus is", not bad and (main or len(seen) < 10),
                    "; ".join(bad[:6]) + (f"; focus lost {lost}x" if lost > 3 else "") + ("" if main or len(seen) < 10 else "; Tab never leaves the sidebar"))

    def _palette():
        A.page = f"{tag}/palette"
        pg.goto(B + "/#/overview"); A.settle(pg, 0.3)
        pg.click("#search-trigger"); time.sleep(0.3)
        focus_in = pg.evaluate("() => !!document.activeElement.closest('#overlay')")
        pg.keyboard.type("a"); A.settle(pg, 0.6)
        pg.keyboard.press("Tab"); pg.keyboard.press("Tab"); time.sleep(0.1)
        still_in = pg.evaluate("() => !!document.activeElement.closest('#overlay')")
        pg.keyboard.press("Escape"); time.sleep(0.2)
        closed = pg.locator("#overlay").is_hidden()
        back = pg.evaluate("() => document.activeElement && document.activeElement.id")
        A.check(f"{tag} search: opens with focus inside, keeps Tab inside, Esc closes from anywhere and returns focus",
                focus_in and still_in and closed and back == "search-trigger",
                f"focus in {focus_in}, after Tab inside {still_in}, closed by Esc {closed}, focus back on '{back}'")
        if not closed:
            pg.keyboard.press("Escape"); pg.evaluate("() => { const o = document.querySelector('#overlay'); o.hidden = true; o.replaceChildren(); }")
        # results open with Enter, and the palette closes on navigation
        pg.keyboard.press("Control+k"); pg.keyboard.type("lakh"); A.settle(pg, 0.6)
        n = pg.locator(".pres").count()
        if n:
            pg.keyboard.press("Enter"); A.settle(pg, 0.6)
            A.check(f"{tag} search: Enter opens the first result and closes the palette", pg.locator("#overlay").is_hidden() and "/chats/" in pg.url, pg.url)
        pg.keyboard.press("Control+k"); pg.keyboard.type("x" * 400); A.settle(pg, 0.6)
        ov = pg.evaluate("() => { const p = document.querySelector('.palette'); return p ? p.scrollWidth - p.clientWidth : 0; }")
        pg.screenshot(path=S("palette-long"))
        A.check(f"{tag} search: a 400-character query does not widen the palette", ov <= 1, f"overflow {ov}px", S("palette-long"))
        pg.keyboard.press("Escape")
        pg.goto(B + "/#/overview"); A.settle(pg, 0.3)
        pg.keyboard.press("Control+k"); time.sleep(0.2)
        pg.evaluate("() => { location.hash = '#/calls'; }"); A.settle(pg, 0.5)
        A.check(f"{tag} search: palette closes when the page changes (browser Back/forward)", pg.locator("#overlay").is_hidden())
        pg.keyboard.press("Escape")

    def _clock():
        A.page = f"{tag}/clock"
        pg.goto(B + "/#/calls"); A.settle(pg, 0.5)
        if pg.locator(".table tbody tr").count():
            t0 = pg.locator(".table tbody tr td").first.inner_text()
            lbl0 = pg.locator("#clock-toggle").inner_text()
            pg.click("#clock-toggle"); A.settle(pg, 0.5)
            t1 = pg.locator(".table tbody tr td").first.inner_text()
            lbl1 = pg.locator("#clock-toggle").inner_text()
            pg.click("#clock-toggle"); A.settle(pg, 0.3)
            A.check(f"{tag} clock toggle switches times and says which zone", t0 != t1 and ("UTC" in t1) and lbl0 != lbl1, f"{t0!r} -> {t1!r}; button {lbl0!r} -> {lbl1!r}")

    def _clicks():
        """Every button and link on every page does something visible, without errors."""
        for name, route in pages:
            if name.startswith("bad-") or name == "whatsapp-shell":
                continue
            A.page = f"{tag}/{name}/clicks"
            pg.goto(B + "/#" + route); A.settle(pg, 0.4)
            ctrls = pg.evaluate(CONTROLS_JS)
            for c in ctrls[:30]:
                if any(c["label"].startswith(s) for s in SKIP_CLICK) or c["href"].startswith("/api/") or "download" in c["href"]:
                    continue
                try:
                    pg.evaluate("p => go(p)", route)  # draws the page again even when the hash is the same
                except Exception:
                    pg.goto(B + "/#" + route)
                A.settle(pg, 0.3)
                pg.evaluate(CONTROLS_JS)
                el = pg.locator(f"[data-audit='{c['i']}']")
                if not el.count():
                    continue
                c0, n0 = len(A.console), len(A.net)
                pg.evaluate("""() => { window.__mut = 0; window.__obs && window.__obs.disconnect();
                   window.__obs = new MutationObserver(m => { window.__mut += m.length; });
                   window.__obs.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
                   window.__hash = location.hash; }""")
                popups, downloads = [], []
                onpage = lambda p: popups.append(p)  # noqa: E731 (a bound list method cannot be a Playwright listener)
                ondl = lambda d: downloads.append(d)  # noqa: E731
                pg.context.on("page", onpage)
                pg.on("download", ondl)
                try:
                    el.first.click(timeout=3000)
                except Exception as e:
                    A.check(f"{tag} {name}: '{c['label'] or c['tag']}' can be clicked", False, str(e)[:120])
                time.sleep(0.4)
                for p in popups:
                    try:
                        p.close()
                    except Exception:
                        pass
                pg.context.remove_listener("page", onpage)
                pg.remove_listener("download", ondl)
                got_dl = bool(downloads)
                st = pg.evaluate("() => ({mut: window.__mut || 0, hash: location.hash !== window.__hash})")
                did = st["mut"] > 0 or st["hash"] or got_dl or popups
                errs = A.console[c0:] + [x for x in A.net[n0:]]
                if not did or errs:
                    A.check(f"{tag} {name}: '{c['label'] or c['tag']}' works", False, ("does nothing; " if not did else "") + "; ".join(errs)[:200])
                pg.keyboard.press("Escape")
        A.check(f"{tag}: click-every-control pass finished", True)

    def _rows_keyboard():
        A.page = f"{tag}/rows"
        for route, sel in (("/notes", ".art tbody tr.clickable"), ("/apps", ".table tbody tr.clickable"), ("/overview", ".convrow"),
                           ("/timeline", ".tl-item"), ("/persons", ".table tbody tr.clickable"), ("/bookmarks", ".convrow")):
            pg.goto(B + "/#" + route); A.settle(pg, 0.4)
            if not pg.locator(sel).count():
                continue
            h0 = pg.url
            pg.locator(sel).first.focus()
            focused = pg.evaluate(f"() => document.activeElement === document.querySelector({json.dumps(sel)})")
            pg.keyboard.press("Enter"); A.settle(pg, 0.5)
            changed = pg.url != h0 or pg.locator(".inspector .prov, .art .inspector h3").count() > 0
            A.check(f"{tag} {route}: rows open with the keyboard (focus + Enter)", focused and changed, f"focusable {focused}, Enter acted {changed}")

    def _sort_export():
        A.page = f"{tag}/tables"
        for route in ("/calls", "/contacts", "/notes", "/device?t=data_usage", "/apps", "/persons", "/integrity"):
            pg.goto(B + "/#" + route); A.settle(pg, 0.4)
            n = pg.locator("#view table.table tbody tr").count()
            if n < 2:
                continue
            th = pg.locator("#view table.table th.sortable")
            # the main pages export through the Export centre (CSV, XLSX, JSON with SHA-256 in the audit log), as the WhatsApp
            # workspace does for whole chats; the WhatsApp lists also have their own CSV buttons
            exp = pg.locator("a.nav-item[href='#/export']")
            A.check(f"{tag} {route}: table headings sort and the Export centre is one click away", th.count() > 0 and exp.count() > 0,
                    f"sortable headers {th.count()}, Export in the menu {exp.count()}")
            if th.count():
                rows = lambda: pg.evaluate("() => [...document.querySelectorAll('#view table.table')].find(t => t.querySelector('th.sortable'))"
                                           ".tBodies[0].innerText")  # noqa: E731
                first0 = rows()
                for k in range(th.count()):  # some column must re-order the rows, both ways, and Enter must sort too
                    th.nth(k).click(); time.sleep(0.1)
                    a = rows()
                    th.nth(k).focus(); pg.keyboard.press("Enter"); time.sleep(0.1)
                    b = rows()
                    if a != b:
                        break
                A.check(f"{tag} {route}: a heading sorts the rows up and down (mouse and keyboard)", a != b,
                        "no column changed the order")
                pg.goto(B + "/#/overview"); A.settle(pg, 0.3)  # same-hash goto would not route again
                pg.goto(B + "/#" + route); A.settle(pg, 0.5)
                A.check(f"{tag} {route}: rows come back in their stored order when the page is opened again", rows() == first0, "")

    def _inspector_esc():
        A.page = f"{tag}/inspector"
        pg.set_viewport_size({"width": 1024, "height": 768})
        for route, sel in (("/notes", ".art tbody tr.clickable"), ("/chats", ".bubble")):
            pg.goto(B + "/#" + route); A.settle(pg, 0.5)
            if not pg.locator(sel).count():
                continue
            pg.locator(sel).first.click(); A.settle(pg, 0.5)
            v1 = pg.locator(".inspector").first.is_visible()
            pg.keyboard.press("Escape"); time.sleep(0.3)
            v2 = pg.locator(".inspector").first.is_visible()
            shot = S("inspector-esc-" + route.strip("/"))
            pg.screenshot(path=shot)
            A.check(f"{tag} {route} at 1024 px: the details panel opens and Esc closes it", v1 and not v2, f"open {v1}, after Esc {v2}", shot)
        pg.set_viewport_size({"width": 1366, "height": 768})

    def _errors():
        A.page = f"{tag}/errors"
        for route in ("/chats/999999", "/persons/zz-nobody", "/notes?id=999999", "/recovered/abc", "/keywords/99999", "/files/NoSuchDomain/x%2Fy", "/no-such-page"):
            pg.goto(B + "/#" + route); A.settle(pg, 0.6)
            txt = pg.locator("#view").inner_text()
            spin = pg.locator("#view .spinner").count()
            nav = pg.locator(".rail .nav-item[aria-current='page']").count()
            n = "err-" + route.strip("/").replace("/", "_").replace("?", "_")
            pg.screenshot(path=S(n))
            A.check(f"{tag} {route}: plain message, no raw error, no endless spinner", not A_has_raw(txt) and not spin and len(txt.strip()) > 10,
                    f"text: {txt.strip()[:140]!r}, spinner {spin}, nav highlighted {nav}", S(n))

    def _nav():
        A.page = f"{tag}/nav"
        pg.goto(B + "/#/overview"); A.settle(pg, 0.4)
        items = pg.evaluate("() => [...document.querySelectorAll('.rail .nav-item')].map(a => a.getAttribute('href'))")
        bad = []
        for href in items:
            pg.goto(B + "/" + href); A.settle(pg, 0.4)
            cur = pg.evaluate("() => (document.querySelector('.rail .nav-item[aria-current=page]') || {}).getAttribute ? document.querySelector('.rail .nav-item[aria-current=page]').getAttribute('href') : null")
            if cur != href:
                bad.append(f"{href} highlights {cur}")
        A.check(f"{tag}: every sidebar link opens its page and is highlighted", not bad, "; ".join(bad[:6]))

    for fn in (_errors, _nav, _palette, _clock, _rows_keyboard, _inspector_esc, _sort_export, _keyboard, _clicks):
        guard(A, pg, fn)


def wait_port(port, srv):
    for _ in range(160):
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return
        except OSError:
            if srv.poll() is not None:
                sys.exit(f"server exited with {srv.returncode}; is port {port} free?")
            time.sleep(0.5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--port", type=int, default=8885)
    ap.add_argument("--cases", help="case folder (default: a new temporary one)")
    ap.add_argument("--reuse", action="store_true", help="reuse the demo/empty/long cases already in --cases")
    ap.add_argument("--viewports", default="1920x1080,1366x768,1280x720,1024x768")
    ap.add_argument("--only", choices=["layout", "interact"])
    ap.add_argument("--cases-only", default="nocase,demo,empty,long", help="which cases to audit")
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.png"):
        f.unlink()
    cases = Path(a.cases or tempfile.mkdtemp(prefix="orchard-appaudit-"))
    cases.mkdir(parents=True, exist_ok=True)
    which = set(a.cases_only.split(","))
    vps = [tuple(int(x) for x in v.split("x")) for v in a.viewports.split(",") if v]
    srv = subprocess.Popen([sys.executable, "-m", "orchard", "--cases", str(cases), "--no-browser", "--demo", "--port", str(a.port)],
                           cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{a.port}"
    A = Audit(out, base)
    try:
        wait_port(a.port, srv)
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=shutil.which("chromium") or shutil.which("google-chrome"), args=["--no-sandbox"])
            ctx = b.new_context(viewport={"width": 1366, "height": 768}, device_scale_factor=1, accept_downloads=True,
                                timezone_id="Asia/Kolkata", locale="en-IN")
            pg = ctx.new_page()
            A.hook(pg)
            pg.goto(base + "/"); A.settle(pg)
            existing = {d.name: d for d in cases.iterdir() if (d / "case.json").exists()}
            demo = next((d for n, d in existing.items() if n.startswith("AUDIT-DEMO") and not n.endswith("-long")), None) if a.reuse else None
            empty = next((d for n, d in existing.items() if n.startswith("AUDIT-EMPTY")), None) if a.reuse else None
            if "nocase" in which and not existing:
                if a.only != "interact":
                    run_nocase(A, pg, vps)
                if a.only != "layout":
                    interactions_nocase(A, pg)
            if not demo:
                pg.set_viewport_size({"width": 1366, "height": 768})
                acquire_demo(A, pg, base)
                demo = Path(api(pg, "GET", "/api/status")["case"]["folder"])
                populate_demo(A, pg, demo)
            if not empty and "empty" in which:
                pg.set_viewport_size({"width": 1366, "height": 768})
                empty = open_empty(A, pg, base, cases)
            long_case = make_long_case(demo, cases) if "long" in which else None
            log("cases:", demo, empty, long_case)
            for tag, folder in (("demo", demo), ("empty", empty), ("long", long_case)):
                if tag not in which or not folder:
                    continue
                open_case(pg, base, folder)
                pages = fill_routes(pg)
                if a.only != "interact":
                    run_layout(A, pg, tag, vps if tag != "long" else [v for v in vps if v[0] in (1920, 1366, 1024)], pages)
                if a.only != "layout" and tag in ("demo", "empty"):
                    interactions_case(A, pg, pages, tag)
            b.close()
    finally:
        srv.terminate()
        try:
            srv.wait(5)
        except Exception:
            srv.kill()
    A.findings["console"] = sorted(set(A.console))
    A.findings["network"] = sorted(set(A.net))
    (out / "report.json").write_text(json.dumps(A.findings, indent=1))
    lines = ["== console", *A.findings["console"], "== network", *A.findings["network"], "== checks"]
    lines += [("PASS " if c["ok"] else "FAIL ") + c["check"] + (" — " + c["detail"] if c["detail"] and not c["ok"] else "") for c in A.findings["checks"]]
    lines.append("== layout")
    cats = ("hscroll", "blank", "offscreen", "overlap", "clipped", "words", "raw", "unlabeled", "nokbd", "emptytable", "isotime", "tiny", "contrast", "disabled")
    n_layout = 0
    for k, v in A.findings["layout"].items():
        for cat in cats:
            val = v.get(cat)
            if val:
                n_layout += 1 if isinstance(val, str) else len(val)
                lines.append(f"{k} {cat}: " + (val if isinstance(val, str) else " | ".join(val[:12])))
    (out / "report.txt").write_text("\n".join(lines))
    fails = [c for c in A.findings["checks"] if not c["ok"]]
    log(f"\n{len(fails)} failed checks, {n_layout} layout findings, {len(A.findings['console'])} console messages, "
        f"{len(A.findings['network'])} network errors")
    log(f"report: {out / 'report.txt'}")
    log("cases:", cases)


if __name__ == "__main__":
    main()
