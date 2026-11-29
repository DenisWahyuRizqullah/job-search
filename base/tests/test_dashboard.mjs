import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DASHBOARD_PATH = path.resolve(__dirname, "..", "dashboard.html");
const html = fs.readFileSync(DASHBOARD_PATH, "utf8");

const embeddedMatch = html.match(/<script id="embedded-jobs" type="application\/json">([\s\S]*?)<\/script>/);
assert.ok(embeddedMatch, 'Expected <script id="embedded-jobs"> in dashboard.html');

const allScripts = [...html.matchAll(/<script(?:\s+[^>]*)?>([\s\S]*?)<\/script>/g)];
assert.ok(allScripts.length >= 2, "Expected embedded JSON and main inline script");
const mainScript = allScripts[allScripts.length - 1][1];
new vm.Script(mainScript, { filename: "dashboard.inline.js" });

function createDomEnvironment(embeddedJsonText, opts = {}) {
  const VOID_TAGS = new Set(["meta", "link", "input", "br", "hr", "img"]);
  const decodeEntities = (s) => s.replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"');
  const camelToKebab = (p) => p.replace(/[A-Z]/g, (m) => "-" + m.toLowerCase());

  function parseSimpleSelector(part) {
    const tokens = [];
    const re = /(#[^.#\[\s]+)|(\.[^.#\[\s]+)|(\[[^\]]+\])|([a-zA-Z0-9_-]+)/g;
    let m;
    while ((m = re.exec(part))) {
      if (m[1]) tokens.push({ type: "id", value: m[1].slice(1) });
      else if (m[2]) tokens.push({ type: "class", value: m[2].slice(1) });
      else if (m[3]) {
        const inner = m[3].slice(1, -1);
        const eqIdx = inner.indexOf("=");
        if (eqIdx === -1) tokens.push({ type: "attr", name: inner.trim(), value: null });
        else {
          let val = inner.slice(eqIdx + 1).trim();
          if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) val = val.slice(1, -1);
          tokens.push({ type: "attr", name: inner.slice(0, eqIdx).trim(), value: val });
        }
      } else if (m[4]) tokens.push({ type: "tag", value: m[4].toLowerCase() });
    }
    return tokens;
  }

  function matchesSimple(el, part) {
    const tokens = parseSimpleSelector(part);
    if (!tokens.length) return false;
    for (const tok of tokens) {
      if (tok.type === "tag" && el.tagName !== tok.value) return false;
      if (tok.type === "id" && el.id !== tok.value) return false;
      if (tok.type === "class" && !el.classList.contains(tok.value)) return false;
      if (tok.type === "attr") {
        if (!el._attrs.has(tok.name)) return false;
        if (tok.value !== null && el._attrs.get(tok.name) !== tok.value) return false;
      }
    }
    return true;
  }

  function matchesSelector(el, selector) {
    const parts = selector.trim().split(/\s+/);
    if (!matchesSimple(el, parts[parts.length - 1])) return false;
    let curr = el.parentNode;
    for (let i = parts.length - 2; i >= 0; i--) {
      while (curr && curr.nodeType === 1 && !matchesSimple(curr, parts[i])) curr = curr.parentNode;
      if (!curr || curr.nodeType !== 1) return false;
      curr = curr.parentNode;
    }
    return true;
  }

  function parseAttrs(attrStr) {
    const attrs = new Map();
    const re = /([a-zA-Z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
    let m;
    while ((m = re.exec(attrStr))) {
      attrs.set(m[1].toLowerCase(), decodeEntities(m[2] ?? m[3] ?? m[4] ?? ""));
    }
    return attrs;
  }

  function parseHtmlInto(parent, markup) {
    parent.children = [];
    const stack = [parent];
    let pos = 0;
    while (pos < markup.length) {
      const lt = markup.indexOf("<", pos);
      if (lt === -1) {
        const txt = decodeEntities(markup.slice(pos));
        if (txt) stack[stack.length - 1]._text += txt;
        break;
      }
      if (lt > pos) {
        const txt = decodeEntities(markup.slice(pos, lt));
        if (txt) stack[stack.length - 1]._text += txt;
      }
      if (markup.startsWith("<!--", lt)) {
        const endC = markup.indexOf("-->", lt + 4);
        pos = endC === -1 ? markup.length : endC + 3;
        continue;
      }
      let quote = null, gt = -1;
      for (let i = lt + 1; i < markup.length; i++) {
        const ch = markup[i];
        if (quote) { if (ch === quote) quote = null; }
        else if (ch === '"' || ch === "'") quote = ch;
        else if (ch === ">") { gt = i; break; }
      }
      if (gt === -1) break;
      const rawTag = markup.slice(lt + 1, gt).trim();
      pos = gt + 1;
      if (!rawTag || rawTag.startsWith("!")) continue;
      if (rawTag.startsWith("/")) {
        const closeName = rawTag.slice(1).trim().toLowerCase();
        while (stack.length > 1) { if (stack.pop().tagName === closeName) break; }
        continue;
      }
      const selfClosing = rawTag.endsWith("/");
      const cleanTag = selfClosing ? rawTag.slice(0, -1).trim() : rawTag;
      const spaceIdx = cleanTag.search(/\s/);
      const tagName = (spaceIdx === -1 ? cleanTag : cleanTag.slice(0, spaceIdx)).toLowerCase();
      const attrStr = spaceIdx === -1 ? "" : cleanTag.slice(spaceIdx + 1);
      const el = new FakeElement(tagName, parseAttrs(attrStr));
      stack[stack.length - 1].appendChild(el);
      if (tagName === "script" || tagName === "style") {
        const closeTag = `</${tagName}>`;
        const closePos = markup.toLowerCase().indexOf(closeTag, pos);
        if (closePos !== -1) { el._text = markup.slice(pos, closePos); pos = closePos + closeTag.length; }
        continue;
      }
      if (!selfClosing && !VOID_TAGS.has(tagName)) stack.push(el);
    }
  }

  let activeElement = null;
  let copiedTexts = [];

  class FakeElement {
    constructor(tagName, attrs = new Map()) {
      this.nodeType = 1;
      this.tagName = tagName;
      this._attrs = attrs;
      this.children = [];
      this.parentNode = null;
      this._text = "";
      this._listeners = new Map();
      this.scrollTop = 0;
      this.style = {};
      this._value = attrs.get("value");
      this.disabled = attrs.has("disabled");
      this.files = [];

      const self = this;
      this.classList = {
        _set() { return new Set((self._attrs.get("class") || "").split(/\s+/).filter(Boolean)); },
        _save(set) { self._attrs.set("class", [...set].join(" ")); },
        add(...cls) { const s = this._set(); cls.forEach((c) => s.add(c)); this._save(s); },
        remove(...cls) { const s = this._set(); cls.forEach((c) => s.delete(c)); this._save(s); },
        toggle(c, force) { const s = this._set(); const n = force !== undefined ? Boolean(force) : !s.has(c); if (n) s.add(c); else s.delete(c); this._save(s); return n; },
        contains(c) { return this._set().has(c); },
      };
      this.dataset = new Proxy({}, {
        get(_, prop) { return typeof prop === "string" ? self._attrs.get("data-" + camelToKebab(prop)) : undefined; },
        set(_, prop, val) { if (typeof prop === "string") self._attrs.set("data-" + camelToKebab(prop), String(val)); return true; },
      });
    }
    get id() { return this._attrs.get("id") || ""; }
    set id(v) { this._attrs.set("id", String(v)); }
    get className() { return this._attrs.get("class") || ""; }
    set className(v) { this._attrs.set("class", String(v)); }
    get value() {
      if (this._value !== undefined) return this._value;
      if (this.tagName === "select") {
        const opts = this.querySelectorAll("option");
        const sel = opts.find((o) => o._attrs.has("selected")) || opts[0];
        return sel ? sel.value : "";
      }
      return "";
    }
    set value(v) { this._value = String(v ?? ""); }
    getAttribute(n) { const k = n.toLowerCase(); return this._attrs.has(k) ? this._attrs.get(k) : null; }
    setAttribute(n, v) { this._attrs.set(n.toLowerCase(), String(v)); }
    removeAttribute(n) { this._attrs.delete(n.toLowerCase()); }
    get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
    set textContent(v) { this.children = []; this._text = String(v ?? ""); }
    get innerHTML() { return this.children.map((c) => c._outerHTML()).join(""); }
    set innerHTML(m) { this._text = ""; parseHtmlInto(this, String(m ?? "")); }
    _outerHTML() {
      const attrs = [...this._attrs.entries()].map(([k, v]) => ` ${k}="${String(v).replace(/"/g, "&quot;")}"`).join("");
      return VOID_TAGS.has(this.tagName) ? `<${this.tagName}${attrs} />` : `<${this.tagName}${attrs}>${this._text}${this.innerHTML}</${this.tagName}>`;
    }
    appendChild(ch) { ch.parentNode = this; this.children.push(ch); return ch; }
    removeChild(ch) { const i = this.children.indexOf(ch); if (i !== -1) { this.children.splice(i, 1); ch.parentNode = null; } return ch; }
    isConnected() { let c = this; while (c) { if (c === document.body) return true; c = c.parentNode; } return false; }
    querySelectorAll(sel) {
      const sels = sel.split(",").map((s) => s.trim()).filter(Boolean);
      const out = [];
      const walk = (n) => { for (const ch of n.children) { if (sels.some((s) => matchesSelector(ch, s))) out.push(ch); walk(ch); } };
      walk(this);
      return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    closest(sel) { let c = this; while (c && c.nodeType === 1) { if (matchesSelector(c, sel)) return c; c = c.parentNode; } return null; }
    addEventListener(t, fn) { if (!this._listeners.has(t)) this._listeners.set(t, []); this._listeners.get(t).push(fn); }
    dispatchEvent(ev) {
      if (!ev.target) ev.target = this;
      if (!ev.preventDefault) ev.preventDefault = () => {};
      if (!ev.stopPropagation) { ev._stopped = false; ev.stopPropagation = () => { ev._stopped = true; }; }
      let c = this;
      while (c) {
        for (const fn of c._listeners?.get(ev.type) || []) fn.call(c, ev);
        if (ev._stopped) break;
        c = c.parentNode;
      }
      return true;
    }
    click() { this.dispatchEvent({ type: "click" }); }
    focus() { activeElement = this; }
    select() {}
    scrollIntoView() {}
  }

  const bodyHtmlMatch = html.match(/<body>([\s\S]*)<script id="embedded-jobs"/);
  assert.ok(bodyHtmlMatch, "Expected <body> content");
  const bodyEl = new FakeElement("body");
  parseHtmlInto(bodyEl, bodyHtmlMatch[1]);
  const embeddedEl = new FakeElement("script", new Map([["id", "embedded-jobs"], ["type", "application/json"]]));
  embeddedEl.textContent = embeddedJsonText;
  bodyEl.appendChild(embeddedEl);

  const storeMem = new Map();
  const document = {
    body: bodyEl,
    get activeElement() { return activeElement; },
    getElementById: (id) => bodyEl.querySelector(`#${id}`),
    querySelector: (sel) => bodyEl.querySelector(sel),
    querySelectorAll: (sel) => bodyEl.querySelectorAll(sel),
    createElement: (tag) => new FakeElement(tag.toLowerCase()),
    execCommand: () => true,
  };
  const windowObj = { innerWidth: 1280, addEventListener() {} };

  vm.runInNewContext(mainScript, {
    document,
    window: windowObj,
    location: { protocol: opts.protocol || "file:" },
    navigator: { clipboard: { writeText: async (t) => { copiedTexts.push(t); } } },
    localStorage: {
      getItem: (k) => (storeMem.has(k) ? storeMem.get(k) : null),
      setItem: (k, v) => storeMem.set(k, String(v)),
      removeItem: (k) => storeMem.delete(k),
    },
    fetch: opts.fetchFn,
    setTimeout, clearTimeout, setInterval, clearInterval,
    console, Array, Set, Map, RegExp, JSON, Math, Object, String, Number, Boolean, Error, Promise,
  });

  return { document, copiedTexts };
}

// 1. Empty base template renders clean onboarding state & Copy /scan button
const emptyEnv = createDomEnvironment(embeddedMatch[1]);
assert.ok(emptyEnv.document.getElementById("a1-detail").textContent.includes("/job-search:scan"), "Empty state must mention /job-search:scan");
assert.equal(emptyEnv.document.getElementById("sync-mode-badge").textContent, "○ Local Only");
emptyEnv.document.getElementById("btn-scan-now").click();
await new Promise((r) => setTimeout(r, 15));
assert.equal(emptyEnv.copiedTexts[0], "/job-search:scan", "Clicking Scan without connector copies /job-search:scan");

// 2. Multi-domain jobs (non-tech + tech) test dynamic Location/Category filters, A1 scroll preservation, 1C drawer, Prepared badge, & server mode
const multiDomainJobs = Array.from({ length: 25 }, (_, i) => ({
  id: `web:job-${i + 1}`,
  source: i % 2 === 0 ? "Company Careers" : "Greenhouse",
  title: i === 0 ? "Financial Analyst" : i === 20 ? "Marketing Operations Specialist" : `Operations Associate ${i + 1}`,
  company: `Company ${i + 1}`,
  location: i === 0 ? "Austin, TX" : i === 20 ? "London, UK" : "Remote",
  work_mode: i === 0 ? "Hybrid" : "Remote",
  job_type: "Full-time",
  posted_date: "2026-11-24",
  deadline: "2026-12-24",
  salary: i === 0 ? "$75,000" : "Not specified",
  experience: "0-2 years",
  skills: i === 0 ? ["Financial Modeling", "Excel"] : ["HubSpot", "Analytics"],
  summary: "Role summary",
  responsibilities: ["Own reporting"],
  requirements: ["Bachelor's degree"],
  category: i === 0 ? "Finance & Accounting" : "Marketing & Ops",
  url: `https://jobs.example/${i + 1}`,
  match: { score: 95 - i, confidence: "High", priority: "1 - Strong Match (High Priority)", reasons: ["Strong background match"] },
  is_new: true,
  status: "active",
}));
multiDomainJobs.push({
  id: "web:archived-1",
  source: "Lever",
  title: "Archived Brand Designer",
  company: "Studio North",
  location: "Berlin, DE",
  work_mode: "Hybrid",
  job_type: "Full-time",
  posted_date: "2026-10-01",
  deadline: "2026-11-01",
  salary: "EUR 55,000",
  experience: "1-3 years",
  skills: ["Figma", "Brand Systems"],
  summary: "Archived saved role",
  responsibilities: [],
  requirements: [],
  category: "Design",
  url: "https://jobs.example/archived-1",
  match: { score: 88, confidence: "High", priority: "1 - Strong Match (High Priority)", reasons: ["Portfolio match"] },
  is_new: false,
  status: "archived",
});

const apiCalls = [];
const mockFetch = async (url, init = {}) => {
  apiCalls.push({ url, method: init.method || "GET", body: init.body ? JSON.parse(init.body) : null });
  if (url === "/api/state") {
    return {
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        server_mode: true,
        has_connector: true,
        jobs_store: { meta: { candidate: "Alex", active_jobs: 25, new_jobs: 25, total_jobs: 26 }, jobs: multiDomainJobs },
        tracker: {
          schema_version: 1,
          entries: {
            "web:archived-1": { status: "saved", prepared_dir: "applications/2026-11-24-studio-north-brand-designer" },
          },
        },
        scan: { running: false, last_error: "" },
      }),
    };
  }
  if (url === "/api/tracker") return { ok: true, status: 200, json: async () => ({ ok: true, tracker: { entries: {} } }) };
  if (url === "/api/scan") return { ok: true, status: 202, json: async () => ({ ok: true, scan: { running: true } }) };
  return { ok: true, status: 200, json: async () => ({ ok: true, scan: { running: false, last_error: "" } }) };
};

const env = createDomEnvironment("{}", { protocol: "http:", fetchFn: mockFetch });
await new Promise((r) => setTimeout(r, 30));

// Server mode + dynamic filters check
assert.equal(env.document.getElementById("sync-mode-badge").textContent, "● Disk Sync");
assert.equal(env.document.getElementById("btn-scan-now").textContent, "↻ Scan Now");
const locOptions = env.document.getElementById("f-location").querySelectorAll("option").map((o) => o.textContent);
assert.ok(locOptions.includes("Austin, TX") && locOptions.includes("London, UK"), "Location filter must populate dynamically from jobs");

// A1 scroll preservation on card #21 click
const listEl = env.document.getElementById("a1-list");
listEl.scrollTop = 950;
const cards = listEl.querySelectorAll("[data-select-job]");
assert.equal(cards.length, 25, "Active tab shows 25 active jobs and hides archived");
cards[20].click();
assert.ok(env.document.getElementById("a1-list") === listEl, "A1 list node preserved on selection");
assert.equal(listEl.scrollTop, 950, "A1 scrollTop preserved on card click");

// Triage inside A1 detail preserves scroll & posts to /api/tracker
const detailEl = env.document.getElementById("a1-detail");
detailEl.scrollTop = 240;
detailEl.querySelector('[data-act="applied"]').click();
await new Promise((r) => setTimeout(r, 20));
assert.equal(listEl.scrollTop, 950, "A1 list scrollTop preserved on detail triage");
assert.equal(detailEl.scrollTop, 240, "A1 detail scrollTop preserved on detail triage");
assert.ok(apiCalls.some((c) => c.url === "/api/tracker" && c.body.job_id === "web:job-21" && c.body.status === "applied"));

// Saved tab shows archived + Prepared badge
env.document.querySelector('[data-status-filter="saved"]').click();
const savedCards = env.document.querySelectorAll("[data-select-job]");
assert.equal(savedCards.length, 1);
assert.ok(savedCards[0].innerHTML.includes("Archived") && savedCards[0].innerHTML.includes("Prepared"));

// 1C view round-trip + connector scan click
env.document.querySelector('.view-switch [data-view="1c"]').click();
assert.equal(env.document.querySelectorAll("tr.job-tr").length, 1);
env.document.getElementById("btn-scan-now").click();
await new Promise((r) => setTimeout(r, 20));
assert.ok(apiCalls.some((c) => c.url === "/api/scan" && c.method === "POST"));

console.log("BASE_DASHBOARD_TESTS_PASSED");
process.exit(0);
