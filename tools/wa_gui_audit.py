"""GUI audit of the WhatsApp workspace: layout measurements, console/network errors and scripted interaction checks.

    python tools/wa_gui_audit.py OUT_DIR [--port 8833] [--cases DIR] [--case CASE_FOLDER]
                                 [--viewports 1920x1080,1440x900,...] [--only layout|interact]

Without --case it drives the demo iPhone through a full acquisition first (like tools/screens.py) and prints the
case folder so the next run can reuse it with --case. Set TMPDIR to a roomy folder first (the demo acquisition
needs space).

What it checks automatically, on every WhatsApp page at every viewport:
  * console errors/warnings, uncaught page errors, failed requests and HTTP 4xx/5xx responses
  * horizontal page scroll; elements whose content is clipped (scrollWidth > clientWidth with overflow hidden)
  * interactive elements that are off-screen to the right, overlap each other, or are smaller than 24x24 px
  * the literal words undefined / null / NaN / [object Object] / Invalid Date in visible text
  * low text contrast (WCAG ratio < 3 for visible text)
  * empty panels: big boxes (> 40% of the viewport) with almost no content
Then a list of scripted interaction checks (functional bugs found in the 2026-12 audit) that each say PASS/FAIL.
Results: OUT_DIR/report.json and OUT_DIR/report.txt, screenshots OUT_DIR/*.png.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]

PAGES = [
    ("chats", "/wa"),
    ("chats-list", "/wa/chats"),
    ("chat-sanjay", None),            # filled in at run time (first chat with media)
    ("media", "/wa/media"),
    ("contacts", "/wa/contacts"),
    ("groups", "/wa/groups"),
    ("deleted", "/wa/deleted"),
    ("starred", "/wa/starred"),
    ("calendar", "/wa/calendar"),
    ("calls", "/wa/calls"),
    ("files", "/wa/files"),
    ("files-unref", "/wa/files?unref=1"),
    ("recover", "/wa/recover"),
    ("search", "/wa/search?q=payment"),
    ("search-filter", "/wa/search?direction=out"),
    ("search-hash", "/wa/search?q=" + "0" * 64),
    ("visual", "/wa/visual"),
    ("compare", None),                # filled in at run time
    # WAInsight parity pages (agent wa-parity)
    ("person", None),                 # filled in at run time
    ("events", "/wa/events"),
    ("tagged", "/wa/tagged"),
    ("overview", "/wa/overview"),
    ("links", "/wa/links"),
    ("documents", "/wa/documents"),
    ("locations", "/wa/locations"),
]

LAYOUT_JS = r"""
() => {
  const W = innerWidth, H = innerHeight, out = {hscroll: null, clipped: [], offscreen: [], tiny: [], overlap: [], words: [], contrast: [], empty: []};
  const desc = el => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    if (el.className && typeof el.className === 'string') s += '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.');
    const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 50);
    return t ? `${s} "${t}"` : s;
  };
  const visible = el => { const r = el.getBoundingClientRect(); if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el); return cs.visibility !== 'hidden' && cs.display !== 'none' && Number(cs.opacity) > 0.05; };
  // the part of an element that is not cut off by a scrolling/clipping ancestor (null when none of it shows)
  const shown = el => { let r = el.getBoundingClientRect(), L = r.left, T = r.top, R = r.right, B = r.bottom;
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const c = getComputedStyle(p); if (c.overflowX === 'visible' && c.overflowY === 'visible') continue;
      const q = p.getBoundingClientRect(); L = Math.max(L, q.left); T = Math.max(T, q.top); R = Math.min(R, q.right); B = Math.min(B, q.bottom); }
    return R - L > 1 && B - T > 1 ? {left: L, top: T, right: R, bottom: B} : null; };
  const se = document.scrollingElement;
  if (se.scrollWidth > se.clientWidth + 1) out.hscroll = `document ${se.scrollWidth} > ${se.clientWidth}`;
  const view = document.querySelector('#view');
  if (view && view.scrollWidth > view.clientWidth + 1) out.hscroll = (out.hscroll ? out.hscroll + '; ' : '') + `#view ${view.scrollWidth} > ${view.clientWidth}`;
  const all = [...document.querySelectorAll('#app *, #overlay *')];
  for (const el of all) {
    if (!visible(el)) continue;
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    // clipped text: overflow hidden / ellipsis with more content than room
    // (an ellipsis that carries the full text as a tooltip is deliberate)
    if (el.scrollWidth > el.clientWidth + 2 && el.clientWidth > 0 && ['hidden', 'clip'].includes(cs.overflowX) && el.children.length < 4 && (el.innerText || '').trim()
        && !(cs.textOverflow === 'ellipsis' && el.title))
      out.clipped.push(`${desc(el)} ${el.scrollWidth}>${el.clientWidth}`);
    // an element that scrolls sideways (not a deliberate table wrapper)
    if (el.scrollWidth > el.clientWidth + 2 && ['auto', 'scroll'].includes(cs.overflowX) && !el.matches('.tablewrap, .wa-cal-years, .wa-cal-y, pre, .raw, .hex'))
      out.clipped.push(`HSCROLL ${desc(el)} ${el.scrollWidth}>${el.clientWidth}`);
    const inter = el.matches('a[href], button, input, select, textarea, summary, [role=button], [tabindex="0"]');
    if (inter) {
      // inside a sideways scroller the element is reached by scrolling (the scroller itself is reported as HSCROLL)
      if (r.right > W + 1 && cs.position !== 'fixed' && shown(el)) out.offscreen.push(`${desc(el)} right=${Math.round(r.right)} > ${W}`);
      if ((r.width < 24 || r.height < 24) && !el.matches('input[type=checkbox], input[type=radio], .wa-cal-d, a.wa-tryserver') && !(el.tagName === 'A' && cs.display === 'inline'))
        out.tiny.push(`${desc(el)} ${Math.round(r.width)}x${Math.round(r.height)}`);
    }
    // stray placeholder words in leaf text
    if (el.childNodes.length) for (const n of el.childNodes) if (n.nodeType === 3 && /\b(undefined|NaN|null)\b|\[object Object\]|Invalid Date/.test(n.textContent))
      out.words.push(`${desc(el)}: ${n.textContent.trim().slice(0, 80)}`);
    // contrast for elements that own text
    if ([...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) {
      const fg = cs.color;
      const p = s => { const m = (s.match(/[\d.]+/g) || []).map(Number); return m; };
      // composite every background layer from the element up to the body (semi-transparent tints included)
      const layers = []; let bgEl = el;
      while (bgEl) { const b = p(getComputedStyle(bgEl).backgroundColor); if (b.length >= 3 && (b.length < 4 || b[3] > 0)) { layers.push(b); if (b.length < 4 || b[3] >= 1) break; } bgEl = bgEl.parentElement; }
      let B = p(getComputedStyle(document.body).backgroundColor).slice(0, 3);
      for (const L of layers.reverse()) { const al = L.length > 3 ? L[3] : 1; B = [0, 1, 2].map(i => L[i] * al + B[i] * (1 - al)); }
      const lum = ([r, g, b]) => { const f = c => { c /= 255; return c <= .03928 ? c / 12.92 : Math.pow((c + .055) / 1.055, 2.4); }; return .2126 * f(r) + .7152 * f(g) + .0722 * f(b); };
      const F = p(fg);
      if (F.length >= 3 && B.length >= 3) {
        const a = F.length > 3 ? F[3] : 1; const mix = [0, 1, 2].map(i => F[i] * a + B[i] * (1 - a));
        const L1 = lum(mix), L2 = lum(B), ratio = (Math.max(L1, L2) + .05) / (Math.min(L1, L2) + .05);
        if (ratio < 3) out.contrast.push(`${desc(el)} ratio ${ratio.toFixed(2)}`);
      }
    }
  }
  // overlapping interactive elements (excluding nested ones)
  // (only the parts not scrolled out of sight; a tile's own overlay controls sit on the tile on purpose)
  const ints = all.filter(el => el.matches('a[href], button, input, select, summary') && visible(el) && shown(el)).slice(0, 600);
  const rects = ints.map(shown);
  for (let i = 0; i < ints.length; i++) for (let j = i + 1; j < ints.length; j++) {
    const a = rects[i], b = rects[j];
    if (ints[i].contains(ints[j]) || ints[j].contains(ints[i])) continue;
    const tw = ints[i].closest('.wa-tile-w'); if (tw && tw === ints[j].closest('.wa-tile-w')) continue;
    const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left), oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (ox > 3 && oy > 3) out.overlap.push(`${desc(ints[i])} <> ${desc(ints[j])} (${Math.round(ox)}x${Math.round(oy)})`);
  }
  // wasted space: large panels that hold almost nothing
  for (const el of document.querySelectorAll('.wa-info, .fpreview, .wa-thread, .wa-cal-side, .flist, .wa-list, .page')) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width * r.height < 0.25 * W * H) continue;
    const kids = [...el.querySelectorAll('*')].filter(visible);
    let area = 0; for (const k of kids) { if (k.children.length) continue; const q = k.getBoundingClientRect(); area += q.width * q.height; }
    if (area / (r.width * Math.min(r.height, H)) < 0.06) out.empty.push(`${desc(el)} ${Math.round(r.width)}x${Math.round(r.height)} content ${(100 * area / (r.width * Math.min(r.height, H))).toFixed(1)}%`);
  }
  for (const k of Object.keys(out)) if (Array.isArray(out[k])) out[k] = [...new Set(out[k])].slice(0, 40);
  return out;
}
"""


def log(*a):
    print(*a, flush=True)


class Audit:
    def __init__(self, out: Path, base: str):
        self.out, self.base = out, base
        self.console, self.net = [], []
        self.findings = {"layout": {}, "checks": []}

    def hook(self, pg):
        pg.on("console", lambda m: self.console.append(f"[{pg.url.split('#')[-1]}] console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
        pg.on("pageerror", lambda e: self.console.append(f"[{pg.url.split('#')[-1]}] pageerror: {e}"))
        pg.on("requestfailed", lambda r: self.net.append(f"FAILED {r.method} {r.url} {r.failure}") if "/api/" in r.url or r.url.startswith(self.base) else None)
        pg.on("response", lambda r: self.net.append(f"HTTP {r.status} {r.request.method} {r.url}") if r.status >= 400 else None)

    def settle(self, pg, extra=0.4):
        try:
            pg.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        pg.wait_for_function("() => !document.querySelector('#view .spinner')", timeout=30000) if False else None
        time.sleep(extra)

    def check(self, name, ok, detail="", shot=None):
        self.findings["checks"].append({"check": name, "ok": bool(ok), "detail": detail, "shot": str(shot) if shot else None})
        log(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))


def acquire_demo(pg, base):
    pg.goto(base + "/")
    pg.wait_for_selector(".dev")
    pg.click(".dev")
    pg.wait_for_selector(".checklist .check", timeout=60000)
    pg.fill("input[placeholder='e.g. ETH-2026-041']", "AUDIT-1")
    pg.fill("input[placeholder='e.g. A1']", "A1")
    pg.fill("input[placeholder='Your name']", "GUI audit")
    pg.click("text=Start acquisition")
    pg.wait_for_selector("text=Open the case", timeout=300000)
    pg.click("text=Open the case")
    pg.wait_for_selector(".stats")


def run_layout(A: Audit, pg, viewports, pages, schemes):
    for vw, vh in viewports:
        pg.set_viewport_size({"width": vw, "height": vh})
        for scheme in schemes:
            pg.emulate_media(color_scheme=scheme)
            for name, route in pages:
                if not route:
                    continue
                pg.goto(A.base + "/#" + route)
                A.settle(pg, 0.8)
                key = f"{vw}x{vh}-{scheme}-{name}"
                shot = A.out / f"L-{key}.png"
                pg.screenshot(path=shot)
                res = pg.evaluate(LAYOUT_JS)
                res["shot"] = str(shot)
                A.findings["layout"][key] = res
                n = sum(len(v) for v in res.values() if isinstance(v, list)) + (1 if res["hscroll"] else 0)
                log(f"layout {key}: {n} issues")


def run_interactions(A: Audit, pg):
    """Scripted checks. Each one reproduces a bug found by the audit (PASS once fixed)."""
    B = A.base
    S = lambda n: A.out / f"I-{n}.png"  # noqa: E731
    pg.set_viewport_size({"width": 1440, "height": 900})
    pg.emulate_media(color_scheme="dark")


    def _c1():  # chat list: search must respect the Unread/Groups chip
        pg.goto(B + "/#/wa"); pg.wait_for_selector(".wa-row[data-id]"); A.settle(pg)
        pg.locator(".wa-list .chip", has_text="Groups").click(); time.sleep(0.2)
        groups_only = pg.evaluate("() => WA.chats.filter(c => c.kind === 'group').length")  # search also finds archived groups, as WhatsApp does
        pg.fill(".wa-list-head input", "a"); time.sleep(0.3)
        names = pg.evaluate("() => [...document.querySelectorAll('.wa-rows .wa-row[data-id]')].map(r => (WA.chats.find(c => c.id === Number(r.dataset.id)) || {}).kind === 'group')")
        A.check("chat list search keeps the Groups chip filter", all(names) and len(names) <= groups_only,
                f"Groups chip pressed, typed 'a': {len(names)} rows shown, {names.count(False)} are not groups", pg.screenshot(path=S("chatlist-filter")) and S("chatlist-filter"))
        pg.fill(".wa-list-head input", "")
        pg.locator(".wa-list .chip", has_text="All").click()


    def _c2():  # chat list keeps its scroll position when a chat is opened
        pg.set_viewport_size({"width": 1440, "height": 520})   # short window so even the demo's 5 chats scroll
        pg.goto(B + "/#/wa/chats"); pg.wait_for_selector(".wa-row[data-id]"); A.settle(pg)
        pg.evaluate("() => { const r = document.querySelector('.wa-rows'); r.scrollTop = r.scrollHeight; }")
        before = pg.evaluate("() => document.querySelector('.wa-rows').scrollTop")
        pg.locator(".wa-rows .wa-row[data-id]").last.click(); A.settle(pg)
        after = pg.evaluate("() => document.querySelector('.wa-rows').scrollTop")
        pg.screenshot(path=S("chatlist-scroll"))
        pg.set_viewport_size({"width": 1440, "height": 900})
        A.check("chat list keeps scroll position after opening a chat", before == 0 or abs(after - before) < 40, f"scrollTop {before} -> {after}", S("chatlist-scroll"))


    def _c3():  # Info button state follows the panel
        pg.goto(B + "/#/wa"); pg.wait_for_selector(".wa-b"); A.settle(pg)
        info = pg.locator(".wa-head-actions button", has_text="Info")
        info.click(); time.sleep(0.2)
        pg.locator(".wa-b").last.click(); pg.wait_for_selector(".wa-rowdump"); time.sleep(0.3)
        on = pg.evaluate("() => [...document.querySelectorAll('.wa-head-actions button')].find(b => /Info/.test(b.textContent)).classList.contains('on')")
        visible = pg.locator(".wa-info").is_visible()
        A.check("Info button shows 'on' when selecting a message reopens the panel", (not visible) or on, f"panel visible={visible}, button on={on}", S("info-toggle"))
        pg.screenshot(path=S("info-toggle"))


    def _c4():  # media: chip counts inside one chat must count that chat only
        cid = pg.evaluate("() => WA.chat")
        pg.goto(B + f"/#/wa/media?chat={cid}"); A.settle(pg, 0.8)
        data = pg.evaluate("() => ({lede: document.querySelector('.lede').textContent, chips: [...document.querySelectorAll('.wa-filters .chips')[0].querySelectorAll('.chip')].map(c => c.textContent)})")
        tot = int("".join(ch for ch in data["lede"].split(" items")[0] if ch.isdigit()) or 0)
        chip_sum = sum(int("".join(ch for ch in c if ch.isdigit()) or 0) for c in data["chips"][1:])
        A.check("media chip counts match the chat being shown", chip_sum == tot, f"'{data['lede'][:40]}…' but chips {data['chips']} add up to {chip_sum}", S("media-chat-counts"))
        pg.screenshot(path=S("media-chat-counts"))


    def _c5():  # media: rapid chip clicks must not duplicate tiles
        pg.goto(B + "/#/wa/media"); A.settle(pg, 0.8)
        pg.evaluate("() => { const c = [...document.querySelectorAll('.wa-filters .chips')[0].querySelectorAll('.chip')]; c[1] && c[1].click(); c[0].click(); }")
        A.settle(pg, 1.0)
        n_tiles = pg.locator(".wa-grid .wa-tile").count()
        lede = pg.evaluate("() => document.querySelector('.lede').textContent")
        tot = int("".join(ch for ch in lede.split(" items")[0] if ch.isdigit()) or 0)
        A.check("media grid has no duplicate tiles after quick filter changes", n_tiles <= min(tot, 120), f"{n_tiles} tiles for {tot} items", S("media-race"))
        pg.screenshot(path=S("media-race"))
        pg.evaluate("() => { WA.mediaFilter = {kind: '', state: ''}; }")


    def _c6():  # media filter is remembered when opening another chat's media (stale state)
        pg.goto(B + "/#/wa/media"); A.settle(pg, 0.6)
        chips = pg.locator(".wa-filters .chips").first.locator(".chip")
        if chips.count() > 2:
            chips.nth(2).click(); A.settle(pg, 0.6)
            pg.goto(B + "/#/wa"); pg.wait_for_selector(".wa-b"); A.settle(pg)
            pg.locator(".wa-head-actions a", has_text="Media").click(); A.settle(pg, 0.6)
            pressed = pg.evaluate("() => [...document.querySelectorAll('.wa-filters .chip[aria-pressed=true]')].map(c => c.textContent)")
            A.check("chat 'Media' button opens unfiltered media", all(p.startswith("All") or p.startswith("Any") for p in pressed), f"pressed chips: {pressed}", S("media-stale"))
            pg.screenshot(path=S("media-stale"))
            pg.evaluate("() => { WA.mediaFilter.kind = ''; WA.mediaFilter.state = ''; }")


    def _c7():  # files: the name filter survives choosing a kind on the left
        pg.goto(B + "/#/wa/files"); A.settle(pg, 0.6)
        pg.fill(".wa-files .dlist input", "sqlite"); time.sleep(0.6)
        pg.locator(".wa-files .dlist button.dom").nth(1).click(); A.settle(pg, 0.6)
        val = pg.input_value(".wa-files .dlist input")
        A.check("files: filter text survives choosing a kind", val == "sqlite", f"filter after click: '{val}'", S("files-filter"))
        pg.screenshot(path=S("files-filter"))


    def _c8():  # files: filter counts in the nav update with the filter
        pg.goto(B + "/#/wa/files"); A.settle(pg, 0.6)
        before = pg.locator(".wa-files .dlist .dc").first.text_content()
        pg.fill(".wa-files .dlist input", "zzzzzz-no-such-file"); time.sleep(0.8)
        after = pg.locator(".wa-files .dlist .dc").first.text_content()
        crumbs = pg.locator(".wa-files .crumbs").text_content()
        A.check("files: kind counts follow the name filter", before != after or " 0 file" in crumbs and after == "0", f"nav count {before} -> {after}; list says '{crumbs[:60]}'", S("files-counts"))
        pg.screenshot(path=S("files-counts"))


    def _c9():  # calls: the source chips look like buttons but do nothing
        pg.goto(B + "/#/wa/calls"); A.settle(pg, 0.6)
        ch = pg.locator(".wa-page .chips .chip")
        if ch.count():
            n0 = pg.locator(".wa-page tbody tr").count()
            ch.first.click(); time.sleep(0.4)
            n1 = pg.locator(".wa-page tbody tr").count()
            pressed = ch.first.get_attribute("aria-pressed")
            A.check("calls: source chips filter the table (or are not chips)", n1 != n0 or pressed == "true", f"rows {n0} -> {n1}, aria-pressed={pressed}", S("calls-chips"))
            pg.screenshot(path=S("calls-chips"))


    def _c10():  # search: very long query does not overflow the page
        long_q = "x" * 300
        pg.goto(B + "/#/wa/search?q=" + long_q); A.settle(pg, 1.2)
        ov = pg.evaluate("() => { const v = document.querySelector('.wa-body') || document.querySelector('#view'); const h = document.querySelector('.wa-page h2'); return [Math.max(v.scrollWidth, h ? h.getBoundingClientRect().right : 0), v.getBoundingClientRect().right]; }")
        A.check("search: a 300-character word does not make the page scroll sideways", ov[0] <= ov[1] + 1, f"#view scrollWidth {ov[0]} > {ov[1]}", S("search-long"))
        pg.screenshot(path=S("search-long"))


    def _c11():  # search: special characters and unicode do not error
        for q in ["%", "_", "'", '"', "<b>x</b>", "हिंदी", "😀", "a AND", "(", "*", "NEAR(", "-"]:
            A.net.clear() if False else None
            n0 = len(A.net)
            c0 = len(A.console)
            pg.goto(B + "/#/wa/search?q=" + q.replace("%", "%25")); A.settle(pg, 0.8)
            bad = [x for x in A.net[n0:] if " 5" in x[:9] or "HTTP 4" in x]
            err = pg.locator("#view .err").count()
            wrong = pg.evaluate("() => /Something went wrong/.test(document.querySelector('#view').innerText)")
            A.check(f"search for {q!r} works", not bad and not err and not wrong, "; ".join(bad + A.console[c0:])[:200] or ("error shown" if err or wrong else ""))


    def _c12():  # search plain: the result count says when it is capped
        pg.goto(B + "/#/wa/search?q=e"); A.settle(pg, 1.5)
        t = pg.locator(".wa-page p.muted").first.text_content()
        A.check("search: count reports when results are capped at 300", not t.startswith("300 ") or "+" in t, t)


    def _c13():  # filter bar: Apply with nothing chosen gives feedback
        pg.goto(B + "/#/wa/search?direction=out"); A.settle(pg, 0.8)
        form_ok = pg.locator("form.wa-filters").count() == 1
        A.check("filter page shows the filter bar", form_ok)
        pg.screenshot(path=S("filter-bar"))
        # since > until
        pg.goto(B + "/#/wa/search?direction=out"); A.settle(pg, 0.6)
        pg.fill("form.wa-filters input[aria-label='From date']", "2030-01-01")
        pg.fill("form.wa-filters input[aria-label='To date']", "2020-01-01")
        pg.click("form.wa-filters button[type=submit]"); A.settle(pg, 0.8)
        txt = pg.locator("#view").inner_text()
        A.check("filter: From after To is flagged", "after" in txt.lower() and "date" in txt.lower() or "swap" in txt.lower(), "silently shows 0 messages" if "0 messages" in txt else txt[:120], S("filter-dates"))
        pg.screenshot(path=S("filter-dates"))


    def _c14():  # bad route parameters show a usable page, not a bare error
        for r in ["/wa/chat/abc", "/wa/chat/999999", "/wa/calendar?chat=abc", "/wa/media?chat=abc", "/wa/compare", "/wa/compare?j=nobody", "/wa/search?since=abc&q=x", "/wa/visual?f=nope", "/wa/files?f=nope"]:
            n0 = len(A.net)
            pg.goto(B + "/#" + r); A.settle(pg, 0.8)
            bad = [x for x in A.net[n0:] if x.startswith("HTTP 5") or x.startswith("FAILED")]
            frame = pg.locator(".wa-tabs").count() > 0
            raw = pg.evaluate("() => /invalid literal|could not convert|isoformat|Traceback/.test(document.querySelector('#view').innerText)")
            n = "route-" + r.replace("/", "_").replace("?", "_")
            pg.screenshot(path=S(n))
            A.check(f"route {r} keeps the WhatsApp frame and a plain message", not bad and frame and not raw,
                    ("; ".join(bad)[:120] + (" frame lost (bare 'Something went wrong')" if not frame else "") + (" Python error text shown" if raw else "")).strip(), S(n))

    def _c14b():  # a chat id that does not exist must not stick in WA.chat
        pg.goto(B + "/#/wa/chat/999999"); A.settle(pg, 0.6)
        pg.goto(B + "/#/wa/media"); A.settle(pg, 0.4)
        pg.locator(".wa-tab", has_text="Chats").click(); A.settle(pg, 0.8)
        ok = pg.locator(".wa-head").count() > 0
        pg.screenshot(path=S("stale-chat"))
        A.check("Chats tab recovers after visiting a chat that does not exist", ok, "Chats tab keeps showing 'Chat not found.'", S("stale-chat"))
        pg.evaluate("() => { WA.chat = null; }")


    def _c15():  # export dialog: Escape closes, days field validated
        pg.goto(B + "/#/wa/chat/1"); pg.wait_for_selector(".wa-head"); A.settle(pg)
        pg.locator(".wa-bar button", has_text="Export chats").click(); pg.wait_for_selector(".wx-row")
        pg.select_option(".wx-foot select", "around")
        pg.fill(".wx-foot input[type=number]", "-5")
        valid = pg.evaluate("() => document.querySelector('.wx-foot input[type=number]').checkValidity()")
        A.check("export: negative 'days around' is rejected visibly", pg.locator(".wx-foot .err").count() > 0 or pg.locator(".wx-foot .btn.primary").is_disabled(), "accepts -5 silently (sent as -5, server clamps to 0)", S("export-days"))
        pg.screenshot(path=S("export-days"))
        pg.keyboard.press("Escape"); time.sleep(0.2)
        A.check("export: Escape closes the dialog", pg.locator("#overlay").is_hidden())


    def _c16():  # report dialog: no sections selected
        pg.goto(B + "/#/wa/contacts"); A.settle(pg, 0.6)
        pg.locator("tbody button", has_text="Report").first.click(); pg.wait_for_selector(".wa-rep-sec")
        for cb in pg.locator(".wa-rep-sec input").all():
            cb.uncheck()
        disabled = pg.locator(".wx-foot .btn.primary").is_disabled()
        A.check("report: Build is disabled when no section is chosen", disabled, "button stays enabled with 0 sections", S("report-none"))
        pg.screenshot(path=S("report-none"))
        focus_in = pg.evaluate("() => !!document.activeElement.closest('#overlay')")
        A.check("report dialog moves focus into the dialog", focus_in, "focus stays on the page behind")
        pg.keyboard.press("Escape"); time.sleep(0.2)
        A.check("report: Escape closes the dialog", pg.locator("#overlay").is_hidden())


    def _c17():  # contacts: 'Include this phone's owner' does something
        pg.goto(B + "/#/wa/contacts"); A.settle(pg, 0.6)
        owner = pg.evaluate("() => WA.sum.owner")
        A.check("contacts: owner checkbox is usable", bool(owner), f"WA.sum.owner={owner!r}: checkbox has no effect when the owner JID is unknown")


    def _c18():  # forensic info: rapid selection shows the last clicked message
        pg.goto(B + "/#/wa/chat/1"); pg.wait_for_selector(".wa-b"); A.settle(pg)
        pks = pg.evaluate("() => [...document.querySelectorAll('.wa-msg[data-pk]')].slice(-6).map(e => Number(e.dataset.pk))")
        pg.route("**/api/case/wa/message/" + str(pks[0]), lambda route: (time.sleep(0.8), route.continue_()))
        pg.evaluate(f"() => {{ waSelect({pks[0]}); setTimeout(() => waSelect({pks[-1]}), 50); }}")
        time.sleep(2.0)
        shown = pg.evaluate("() => (document.querySelector('.wa-info h3') || {}).textContent")
        pg.unroute("**/api/case/wa/message/" + str(pks[0]))
        A.check("forensic info shows the last selected message (no race)", shown == f"Message #{pks[-1]}", f"selected #{pks[-1]} last, panel shows '{shown}'", S("info-race"))
        pg.screenshot(path=S("info-race"))


    def _c19():  # forensic info: error state
        pg.route("**/api/case/wa/message/**", lambda route: route.fulfill(status=500, body='{"error":"boom"}', content_type="application/json"))
        pg.locator(".wa-b").first.click(); time.sleep(1.0)
        spin = pg.locator(".wa-info .spinner").count()
        err = pg.locator(".wa-info .err").count()
        pg.unroute("**/api/case/wa/message/**")
        A.check("forensic info shows an error when the row cannot be read", err > 0 and not spin, f"spinner left: {spin}, error shown: {err}", S("info-error"))
        pg.screenshot(path=S("info-error"))


    def _c20():  # browser Back from a chat opened from search returns to search
        pg.goto(B + "/#/wa/search?q=payment"); A.settle(pg, 1.0)
        if pg.locator(".wa-hit").count():
            pg.locator(".wa-hit").first.click(); pg.wait_for_selector(".wa-b"); A.settle(pg)
            pg.go_back(); A.settle(pg, 0.8)
            A.check("browser Back returns to the search", "/wa/search" in pg.url and pg.locator(".wa-hit").count() > 0, pg.url)
            pg.go_forward(); A.settle(pg, 0.8)
            A.check("browser Forward returns to the chat", pg.locator(".wa-b").count() > 0, pg.url)


    def _c21():  # Escape in a chat
        pg.goto(B + "/#/wa/search?q=payment"); A.settle(pg, 1.0)
        if pg.locator(".wa-hit").count():
            pg.locator(".wa-hit").first.click(); pg.wait_for_selector(".wa-b"); A.settle(pg)
            pg.locator(".wa-b").first.click(); time.sleep(0.4)
            pg.keyboard.press("Escape"); A.settle(pg, 0.6)
            A.check("Esc after selecting a bubble goes back (as the Back tooltip says)", "/wa/search" in pg.url, pg.url)


    def _c22():  # calendar: choosing a day then switching chat keeps a sensible side panel
        pg.goto(B + "/#/wa/calendar"); A.settle(pg, 0.8)
        cells = pg.locator(".wa-cal-d:not([disabled]):not(.pad)")
        if cells.count():
            cells.first.click(); A.settle(pg, 0.6)
            A.check("calendar: day panel lists chats", pg.locator(".wa-cal-side .wa-hit").count() > 0)
            pg.screenshot(path=S("calendar-day"))


    def _c23():  # starred page exists and starred tab count consistent
        pg.goto(B + "/#/wa/starred"); A.settle(pg, 0.6)
        n_items = pg.locator(".wa-tbl tbody tr:not(:has(td.empty))").count() or pg.locator(".wa-mlist .wa-hit").count()
        tab_n = pg.evaluate("() => { const t = [...document.querySelectorAll('.wa-tab')].find(a => /Starred/.test(a.textContent)); const n = t && t.querySelector('.n'); return n ? Number(n.textContent.replace(/\\D/g, '')) : 0; }")
        A.check("starred: tab count equals the list length", tab_n == n_items, f"tab {tab_n}, list {n_items}")
        pg.goto(B + "/#/wa/deleted"); A.settle(pg, 0.6)
        n_items = pg.locator(".wa-tbl tbody tr:not(:has(td.empty))").count() or pg.locator(".wa-mlist .wa-hit").count()
        tab_n = pg.evaluate("() => { const t = [...document.querySelectorAll('.wa-tab')].find(a => /Deleted/.test(a.textContent)); const n = t && t.querySelector('.n'); return n ? Number(n.textContent.replace(/\\D/g, '')) : 0; }")
        A.check("deleted: tab count equals the list length", tab_n == n_items, f"tab {tab_n}, list {n_items}")


    def _c24():  # top search box keeps its text on non-search tabs
        pg.goto(B + "/#/wa/media"); A.settle(pg, 0.5)
        pg.fill(".wa-search", "hello"); pg.keyboard.press("Escape"); time.sleep(0.2)
        A.check("top search: Esc clears", pg.input_value(".wa-search") == "")


    def _c25():  # changing the clock (UTC / local) keeps the selected message and scroll position
        pg.set_viewport_size({"width": 1440, "height": 900})
        pg.goto(B + "/#/wa/chat/1"); pg.wait_for_selector(".wa-b"); A.settle(pg)
        pg.locator(".wa-b").nth(2).click(); time.sleep(0.8)
        sel = pg.evaluate("() => WA.sel")
        pg.evaluate("() => { WA.scroll.scrollTop = 0; }"); time.sleep(0.2)
        pg.click("#clock-toggle"); A.settle(pg, 0.8)
        sel2, top = pg.evaluate("() => [WA.sel, WA.scroll.scrollTop]")
        pg.screenshot(path=S("utc-toggle"))
        pg.click("#clock-toggle"); A.settle(pg, 0.5)
        A.check("clock toggle keeps the selected message and scroll position", sel2 == sel and top < 50, f"selected #{sel} -> {sel2}, scrollTop 0 -> {top}", S("utc-toggle"))

    def _c26():  # the Info button works below 1100 px
        pg.set_viewport_size({"width": 1024, "height": 768})
        pg.goto(B + "/#/wa/chat/1"); pg.wait_for_selector(".wa-b"); A.settle(pg)
        v0 = pg.locator(".wa-info").is_visible()
        pg.locator(".wa-head-actions button", has_text="Info").click(); time.sleep(0.3)
        v1 = pg.locator(".wa-info").is_visible()
        pg.screenshot(path=S("info-1024"))
        A.check("Info button shows/hides the panel at 1024 px", v0 != v1, f"panel visible before {v0}, after click {v1}", S("info-1024"))
        pg.locator(".wa-b").nth(1).click(); time.sleep(0.8)
        pg.keyboard.press("Escape"); time.sleep(0.3)
        v2 = pg.locator(".wa-info").is_visible()
        pg.screenshot(path=S("info-1024-esc"))
        A.check("Esc closes the forensic info overlay at 1024 px", not v2, "overlay stays open over the conversation", S("info-1024-esc"))
        pg.set_viewport_size({"width": 1440, "height": 900})

    def _c27():  # report: unticking every section must not build a full report; names must not collide
        jid = pg.evaluate("() => WA.chats.find(c => c.kind !== 'group' && c.jid).jid")
        r = pg.evaluate("""async (jid) => { let a, t = '';
            try { a = await api.post('/api/case/wa/report', {jid, sections: []}); t = await (await fetch(a.url)).text(); }
            catch (e) { a = { name: 'refused' }; }
            const b = await api.post('/api/case/wa/report', {jid, sections: ['calls']});
            return [a.name, b.name, (t.match(/<h2/g) || []).length]; }""", jid)
        A.check("report with no sections ticked is refused (not built with every section)", r[2] <= 1, f"sections: [] built a report with {r[2]} sections")
        A.check("two reports built in the same second get different file names", r[0] != r[1], f"both saved as {r[0]} (the first is overwritten)")

    def _c28():  # deep search: one character says why nothing was searched
        pg.goto(B + "/#/wa/search?q=a"); A.settle(pg, 1.2)
        t = pg.locator("#view").inner_text()
        pg.screenshot(path=S("search-1char"))
        A.check("one-letter search explains the 2-character minimum", "Searched 0 files" not in t, "says 'No matches. Searched 0 files…' although nothing was searched", S("search-1char"))

    def _c29():  # export: Cancel export / Done path and media checkbox wording present
        pg.goto(B + "/#/wa/chat/1"); pg.wait_for_selector(".wa-head"); A.settle(pg)
        pg.evaluate("delete window.showSaveFilePicker")
        pg.locator(".wa-head-actions button", has_text="Export").click(); pg.wait_for_selector(".wx-row")
        pre = pg.evaluate("() => [...document.querySelectorAll('.wx-list input:checked')].length")
        A.check("export from a chat preselects that chat", pre == 1, f"{pre} chats ticked")
        pg.keyboard.press("Escape")


    for fn in (_c1, _c2, _c3, _c4, _c5, _c6, _c7, _c8, _c9, _c10, _c11, _c12, _c13, _c14, _c14b, _c15, _c16, _c17, _c18, _c19, _c20, _c21, _c22, _c23, _c24, _c25, _c26, _c27, _c28, _c29):
        try:
            fn()
        except Exception as e:  # one broken step must not stop the audit
            A.check(f"{fn.__name__} ran without a script error", False, f"{type(e).__name__}: {str(e).splitlines()[0][:160]}")
            try:
                pg.unroute_all() if hasattr(pg, 'unroute_all') else None
                pg.keyboard.press('Escape')
            except Exception:
                pass


    # ---------------------------------------------------------------- WAInsight parity (agent wa-parity)
    def chat_with_media():
        return pg.evaluate("() => (WA.chats.find(c => /Sanjay/.test(c.name)) || WA.chats[0]).id")

    def open_chat():
        pg.goto(B + "/#/wa/chats"); pg.wait_for_selector(".wa-row[data-id]")
        cid = chat_with_media()
        pg.goto(B + f"/#/wa/chat/{cid}"); pg.wait_for_selector(".wa-b"); A.settle(pg)
        return cid

    def menu_labels():
        return pg.evaluate("() => [...document.querySelectorAll('.wa-menu .wa-menu-i')].map(b => b.firstChild.textContent)")

    def _p1():  # chat: stats strip, clickable name, date pill
        open_chat()
        pg.wait_for_selector(".wa-strip span", timeout=10000)
        t = pg.locator(".wa-strip").inner_text()
        A.check("chat stats strip shows Top / You / Media / Active", all(w in t for w in ("Top:", "You:", "Media:", "Active:")), t[:120], S("p-strip"))
        srv = pg.locator(".wa-strip .wa-srv-btn").count()
        A.check("chat strip offers the media still on WhatsApp's server", srv == 1, f"{srv} buttons")
        pg.locator(".wa-scroll").evaluate("s => { s.scrollTop = 0; s.dispatchEvent(new Event('scroll')); }")
        time.sleep(0.2)
        pill = pg.locator(".wa-pill").inner_text()
        A.check("floating date pill shows date and n / N", "/" in pill and "·" in pill, pill)
        pg.locator(".wa-head .wa-name-btn").click(); A.settle(pg)
        A.check("clicking the chat name opens the person page", "/wa/person" in pg.url and pg.locator("text=Groups in common").count() > 0, pg.url, S("p-person"))

    def _p2():  # chat: filtered timeline, full context and back
        open_chat()
        n0 = pg.locator(".wa-msg").count()
        pg.locator(".wa-head-actions button", has_text="Filter").click()
        pg.wait_for_selector(".wa-tl")
        pg.select_option(".wa-tl select[aria-label='Kind of message']", "media"); A.settle(pg)
        n1 = pg.locator(".wa-msg").count()
        st = pg.locator(".wa-tl-st").inner_text()
        A.check("chat filter narrows the timeline and says how many match", 0 < n1 < n0 and "match" in st, f"{n0} -> {n1}; '{st}'", S("p-filter"))
        pg.locator(".wa-b").first.click(button="right")
        labels = menu_labels()
        A.check("filtered chat offers View in full context", "View in full context" in labels, str(labels))
        pg.locator(".wa-menu-i", has_text="View in full context").click(); A.settle(pg)
        back = pg.locator(".wa-tl button", has_text="Back to filtered view")
        A.check("full context shows the whole chat with a Back to filtered view button", back.is_visible() and pg.locator(".wa-msg").count() == n0, f"{pg.locator('.wa-msg').count()} messages")
        back.click(); A.settle(pg)
        A.check("Back to filtered view restores the filter", pg.locator(".wa-msg").count() == n1)
        pg.locator(".wa-tl button", has_text="Clear all").click(); A.settle(pg)
        A.check("Clear all brings every message back", pg.locator(".wa-msg").count() == n0)
        pg.select_option(".wa-tl select[aria-label='Media file']", "server"); A.settle(pg)
        A.check("'Media on WhatsApp's server' filter shows only the missing media", pg.locator(".wa-b").count() >= 1 and pg.locator(".wa-dl").count() == pg.locator(".wa-b").count(), f"{pg.locator('.wa-b').count()} bubbles, {pg.locator('.wa-dl').count()} download buttons", S("p-filter-server"))
        pg.locator(".wa-tl button", has_text="Clear all").click(); A.settle(pg)

    def _p3():  # chat: keys and context menu
        pg.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=B)
        open_chat()
        f0 = pg.evaluate("() => parseFloat(getComputedStyle(WA.scroll).fontSize)")
        pg.locator(".wa-scroll").focus(); pg.keyboard.press("Control+Equal"); time.sleep(0.1)
        f1 = pg.evaluate("() => parseFloat(getComputedStyle(WA.scroll).fontSize)")
        pg.keyboard.press("Control+Minus"); time.sleep(0.1)
        f2 = pg.evaluate("() => parseFloat(getComputedStyle(WA.scroll).fontSize)")
        A.check("Ctrl+Plus / Ctrl+Minus change the chat's text size", f1 > f0 and f2 == f0, f"{f0} -> {f1} -> {f2}")
        b = pg.locator(".wa-b", has=pg.locator(".wa-text")).last
        b.click(); A.settle(pg, 0.3)
        pg.locator(".wa-scroll").focus(); pg.keyboard.press("Control+c"); time.sleep(0.3)
        clip = pg.evaluate("() => navigator.clipboard.readText()")
        want = pg.evaluate("() => (WA.items.find(x => x.pk === WA.sel) || {}).text || ''")
        A.check("Ctrl+C copies the selected message", clip == want and want, f"{clip[:40]!r} vs {want[:40]!r}")
        b.click(button="right")
        labels = menu_labels()
        want_l = ["Copy message info", "Copy every stored value", "Forensic info"]
        A.check("message menu has WAInsight's items", all(w in labels for w in want_l) and any("page" in l for l in labels), str(labels))
        pg.keyboard.press("Escape")
        A.check("Esc closes the message menu first", pg.locator(".wa-menu").count() == 0 and "/wa/chat/" in pg.url, pg.url)

    def _p4():  # side panel: Media and Server tabs
        open_chat()
        pg.locator(".wa-head-actions .wa-info-btn").click() if not pg.locator(".wa-ptabs").is_visible() else None
        pg.locator(".wa-ptab", has_text="Media").click(); A.settle(pg)
        A.check("side panel Media tab shows the chat's media", pg.locator(".wa-ptile").count() > 0, f"{pg.locator('.wa-ptile').count()} tiles", S("p-panel-media"))
        pg.locator(".wa-ptile").first.click(); A.settle(pg, 0.3)
        A.check("clicking a media tile in the panel selects that message", pg.evaluate("() => WA.sel") is not None)
        pg.locator(".wa-ptab", has_text="Server").click(); A.settle(pg)
        t = pg.locator(".wa-info").inner_text()
        A.check("side panel Server tab shows the six file states", all(w in t for w in ("In the backup", "On WhatsApp’s server", "Link expired", "No key on the phone")), t[:120], S("p-panel-server"))
        pg.keyboard.press("Escape"); A.settle(pg, 0.2)
        A.check("Esc on a side tab returns to Forensic info before leaving the chat", "/wa/chat/" in pg.url and pg.locator(".wa-ptab[aria-pressed=true]").inner_text() == "Forensic info", pg.url)

    def _p5():  # Media from WhatsApp's server page
        pg.goto(B + "/#/wa/recover"); pg.wait_for_selector(".wa-rec-legend"); A.settle(pg)
        t = pg.locator(".wa-rec-legend").inner_text()
        A.check("server page legend counts every state", all(w in t for w in ("In the backup", "On WhatsApp’s server", "Link expired", "No link on the phone")), t[:140], S("p-recover"))
        rows = pg.locator(".wa-tbl").first.locator("tbody tr.clickable")
        A.check("server page lists chats with bars", rows.count() > 0 and pg.locator(".wa-rec-bar").count() == rows.count(), f"{rows.count()} rows, {pg.locator('.wa-rec-bar').count()} bars")
        rows.first.click(); A.settle(pg)
        A.check("choosing a chat shows its per-type detail", pg.locator("text=Download all for this chat").count() + pg.locator("section.panel h3").count() > 0, "", S("p-recover-detail"))
        chips = pg.locator(".chips .chip").count()
        A.check("server page has type chips", chips >= 2, f"{chips} chips")

    def _p6():  # per-item download from the bubble: authority asked once, bubble updates in place
        pg.evaluate("() => { WA.auth = null; }")
        open_chat()
        dl = pg.locator(".wa-b .wa-dl")
        n = dl.count()
        if not n:
            A.check("a bubble offers Download from WhatsApp", False, "no .wa-dl in the chat (already retrieved? delete recovered/ in the case first)")
            return
        dl.first.scroll_into_view_if_needed(); dl.first.click()
        pg.wait_for_selector("#overlay [role=dialog]")
        dlg = pg.locator("#overlay").inner_text()
        A.check("download asks for the legal authority first", "legal authority" in dlg and pg.locator("#overlay .btn.primary").is_disabled(), dlg[:80], S("p-auth"))
        pg.locator("#overlay input[type=checkbox]").check(); pg.fill("#overlay input.input", "AUDIT order 1")
        pg.locator("#overlay .btn.primary").click()
        pg.wait_for_function("() => !document.querySelector('.wa-b .wa-dl') || document.querySelector('.toast')", timeout=30000); A.settle(pg, 1.0)
        A.check("the bubble shows the retrieved file in place", pg.locator(".wa-b .wa-dl").count() == n - 1 and pg.locator(".wa-flag.green").count() >= 1, f"{pg.locator('.wa-b .wa-dl').count()} buttons left", S("p-retrieved"))
        aud = pg.evaluate("() => api.get('/api/case/audit').then(r => (r.items || r.entries || r).filter(e => /server_retrieval$/.test(e.action)).length)")
        A.check("the retrieval is in the audit log", aud >= 1, f"{aud} entries")

    def _p7():  # media gallery: filters, table view, keys, selection
        pg.goto(B + "/#/wa/media"); pg.wait_for_selector(".wa-tile"); A.settle(pg)
        n0 = pg.locator(".wa-tile").count()
        opts = pg.locator("select[aria-label='Sender'] option").count()
        A.check("gallery has a sender filter", opts >= 2, f"{opts} options")
        pg.locator(".wa-tile").first.focus(); pg.keyboard.press(" "); A.settle(pg, 0.3)
        A.check("Space on a tile opens the viewer", pg.locator(".wa-lb").count() == 1, "", S("p-space"))
        pg.keyboard.press("f"); pg.keyboard.press("Escape"); A.settle(pg, 0.2)
        A.check("Esc closes the viewer and stays in the gallery", pg.locator(".wa-lb").count() == 0 and "/wa/media" in pg.url, pg.url)
        pg.locator("body").click(position={"x": 5, "y": 5}); pg.keyboard.press("Control+a"); A.settle(pg, 0.2)
        sel = pg.locator(".wa-selbar").inner_text() if pg.locator(".wa-selbar").is_visible() else ""
        A.check("Ctrl+A selects every loaded item and offers Copy paths", f"{n0} selected" in sel and "Copy paths" in sel, sel[:80], S("p-select"))
        pg.locator(".wa-selbar button", has_text="Clear").click()
        pg.locator(".wa-seg", has_text="Table").click(); A.settle(pg)
        A.check("gallery table view lists the same items", pg.locator(".wa-mtable tbody tr").count() == n0, f"{pg.locator('.wa-mtable tbody tr').count()} rows", S("p-mtable"))
        pg.locator(".wa-seg", has_text="Grid").click(); A.settle(pg)
        pg.fill("input[aria-label='Smallest size in KB']", "999999"); pg.locator("input[aria-label='Smallest size in KB']").press("Tab"); A.settle(pg)
        A.check("size filter narrows the gallery", pg.locator(".wa-tile").count() == 0 and pg.locator("text=No media matches").count() == 1)
        pg.locator("button", has_text="Clear all").click(); A.settle(pg)

    def _p8():  # global WhatsApp keys
        pg.goto(B + "/#/wa/contacts"); pg.wait_for_selector(".wa-tbl"); A.settle(pg)
        pg.locator("body").click(position={"x": 5, "y": 5})
        pg.keyboard.press("Control+f")
        foc = pg.evaluate("() => document.activeElement && document.activeElement.getAttribute('aria-label')")
        A.check("Ctrl+F on a WhatsApp page focuses its search box", foc in ("Search contacts",), str(foc))
        pg.locator("body").click(position={"x": 5, "y": 5})
        pg.keyboard.press("Control+d"); A.settle(pg)
        A.check("Ctrl+D opens the WhatsApp overview", "/wa/overview" in pg.url, pg.url)
        pg.locator("body").click(position={"x": 5, "y": 5})
        pg.keyboard.press("Escape"); A.settle(pg)
        A.check("Esc on a WhatsApp page returns to the chats", "/wa/chats" in pg.url, pg.url)

    def _p9():  # chat list: counts on chips, table view, dates
        pg.goto(B + "/#/wa/chats"); pg.wait_for_selector(".wa-row[data-id]"); A.settle(pg)
        chips = pg.locator(".wa-list-head .chips .chip").all_inner_texts()
        A.check("chat list chips show counts", all(any(ch.isdigit() for ch in c) for c in chips), str(chips))
        pg.locator(".wa-list-head button[aria-label='Table view']").click(); A.settle(pg)
        A.check("chat list table view", pg.locator(".wa-ctable tbody tr").count() == pg.locator(".wa-row[data-id]").count(), f"{pg.locator('.wa-ctable tbody tr').count()} rows", S("p-ctable"))
        pg.locator(".wa-ctable tbody tr").first.click(); A.settle(pg)
        A.check("a table row opens the chat", pg.locator(".wa-b").count() > 0)
        pg.locator(".wa-list-head button[aria-label='Filter by dates']").click()
        pg.fill(".wa-ldates input[aria-label^='Chats with messages from']", "2099-01-01"); pg.locator(".wa-ldates input").first.dispatch_event("change"); A.settle(pg)
        A.check("chat list date filter: no chat active in 2099", pg.locator(".wa-row[data-id]").count() == 0)
        pg.locator(".wa-ldates button").click(); A.settle(pg)

    def _p10():  # pages: events, bookmarked, person, groups, links, documents, calls, visual
        pg.goto(B + "/#/wa/events"); pg.wait_for_selector(".wa-tbl"); A.settle(pg)
        A.check("System events page lists events", pg.locator(".wa-tbl tbody tr.clickable").count() > 0, "", S("p-events"))
        pg.locator(".wa-tbl tbody tr.clickable").first.click(button="right")
        A.check("event rows have a menu", "Go to the message" in menu_labels()); pg.keyboard.press("Escape")
        pg.goto(B + "/#/wa/tagged"); pg.wait_for_selector(".page-head"); A.settle(pg)
        A.check("Bookmarked page opens", pg.locator(".wa-tbl").count() == 1, "", S("p-tagged"))
        pg.goto(B + "/#/wa/groups"); pg.wait_for_selector(".wa-group"); A.settle(pg)
        A.check("groups show this phone's role and media per member", pg.locator(".wa-role").count() > 0 and pg.locator("th", has_text="Media").count() > 0, "", S("p-groups"))
        pg.goto(B + "/#/wa/links"); pg.wait_for_selector(".wa-tbl"); A.settle(pg)
        pg.locator(".wa-tbl tbody tr.clickable").first.click(button="right")
        A.check("link rows have WAInsight's menu", "Copy the domain" in menu_labels()); pg.keyboard.press("Escape")
        pg.goto(B + "/#/wa/docs"); pg.wait_for_selector(".wa-tbl"); A.settle(pg)
        pg.locator(".wa-tbl tbody tr.clickable").first.click(button="right")
        A.check("document rows have a menu", "Copy the file name" in menu_labels()); pg.keyboard.press("Escape")
        pg.goto(B + "/#/wa/contacts"); pg.wait_for_selector(".wa-tbl"); A.settle(pg)
        pg.locator(".wa-tbl tbody tr").first.click(button="right")
        A.check("contact rows have a menu", "Copy JID" in menu_labels()); pg.keyboard.press("Escape")
        pg.goto(B + "/#/wa/calls"); pg.wait_for_selector(".wa-toolbar"); A.settle(pg)
        A.check("calls have a date range", pg.locator(".wa-toolbar input[type=date]").count() == 2)
        pg.locator(".page-head button", has_text="Export HTML").click()
        pg.wait_for_function("() => /Saved in the case folder|not valid|Choose|failed|Stopped/.test((document.querySelector('#overlay .wx-note') || {}).textContent || '')", timeout=120000)
        note = pg.locator("#overlay .wx-note").inner_text()
        A.check("calls Export HTML runs through the Export centre", "Saved in the case folder" in note and pg.locator("#overlay a", has_text="Open the report").count() == 1, note[:120], S("p-export-calls"))
        pg.keyboard.press("Escape")
        pg.goto(B + "/#/wa/groups"); pg.wait_for_selector(".wa-group"); A.settle(pg)
        pg.locator(".wa-group button", has_text="Report").first.click(); pg.wait_for_selector(".wa-rep-sec")
        secs = pg.locator(".wa-rep-sec").inner_text()
        A.check("group report offers Reactions, Forwarded messages and Former members", all(w in secs for w in ("Reactions", "Forwarded messages", "Former members")), secs.replace("\n", " ")[:160])
        pg.keyboard.press("Escape")
        A.check("groups have an Export button", pg.locator(".wa-group button", has_text="Export").count() > 0)
        pg.goto(B + "/#/wa/visual"); A.settle(pg)
        A.check("visual search accepts a pasted picture", pg.locator("text=paste one (Ctrl+V)").count() == 1 or pg.locator("text=Pillow").count() > 0)

    for fn in (_p1, _p2, _p3, _p4, _p5, _p7, _p8, _p9, _p10, _p6):
        try:
            fn()
        except Exception as e:  # one broken step must not stop the audit
            A.check(f"{fn.__name__} ran without a script error", False, f"{type(e).__name__}: {str(e).splitlines()[0][:160]}")
            try:
                pg.keyboard.press('Escape')
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--port", type=int, default=8833)
    ap.add_argument("--cases")
    ap.add_argument("--case")
    ap.add_argument("--viewports", default="1920x1080,1440x900,1280x720,1024x768,800x900")
    ap.add_argument("--schemes", default="dark,light")
    ap.add_argument("--only", choices=["layout", "interact"])
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    cases = a.cases or tempfile.mkdtemp(prefix="orchard-audit-")
    cmd = [sys.executable, "-m", "orchard", "--cases", cases, "--no-browser", "--demo", "--port", str(a.port)]
    if a.case:
        cmd += ["--case", a.case]
    srv = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{a.port}"
    A = Audit(out, base)
    try:
        import socket
        for _ in range(120):  # wait for the server (opening a case can take a few seconds)
            try:
                socket.create_connection(("127.0.0.1", a.port), 0.5).close()
                break
            except OSError:
                if srv.poll() is not None:
                    sys.exit(f"server exited with {srv.returncode}; is port {a.port} free?")
                time.sleep(0.5)
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=shutil.which("chromium") or shutil.which("google-chrome"), args=["--no-sandbox"])
            ctx = b.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1, accept_downloads=True)
            pg = ctx.new_page()
            A.hook(pg)
            if not a.case:
                acquire_demo(pg, base)
                log("case folder:", next((str(d) for d in Path(cases).iterdir() if d.is_dir()), cases))
            pg.goto(base + "/#/wa"); pg.wait_for_selector(".wa-row[data-id]", timeout=60000)
            # fill run-time routes
            chat = pg.evaluate("() => (WA.chats.find(c => /Sanjay/.test(c.name)) || WA.chats[0]).id")
            jids = pg.evaluate("() => WA.chats.filter(c => c.kind !== 'group' && c.jid).slice(0, 2).map(c => c.jid)")
            pages = [(n, r if r else (f"/wa/chat/{chat}" if n == "chat-sanjay" else "/wa/person?j=" + jids[0] if n == "person" else "/wa/compare?j=" + ",".join(jids))) for n, r in PAGES]
            vps = [tuple(int(x) for x in v.split("x")) for v in a.viewports.split(",") if v]
            if a.only != "interact":
                run_layout(A, pg, vps, pages, a.schemes.split(","))
            if a.only != "layout":
                run_interactions(A, pg)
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
    lines += [("PASS " if c["ok"] else "FAIL ") + c["check"] + (" — " + c["detail"] if c["detail"] else "") for c in A.findings["checks"]]
    lines.append("== layout")
    for k, v in A.findings["layout"].items():
        for cat in ("hscroll", "offscreen", "overlap", "clipped", "words", "tiny", "contrast", "empty"):
            val = v.get(cat)
            if val:
                lines.append(f"{k} {cat}: " + (val if isinstance(val, str) else " | ".join(val[:12])))
    (out / "report.txt").write_text("\n".join(lines))
    fails = [c for c in A.findings["checks"] if not c["ok"]]
    log(f"\n{len(fails)} failed checks, {len(A.findings['console'])} console messages, {len(A.findings['network'])} network errors")
    log(f"report: {out / 'report.txt'}")
    log("cases:", cases)


if __name__ == "__main__":
    main()
