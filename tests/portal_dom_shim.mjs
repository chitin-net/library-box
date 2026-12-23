/* Shared offline DOM shim for the portal's rendering tests.
 *
 * No jsdom, no node_modules — the box has neither. Loads the real script out
 * of public/index.html so tests exercise shipped code, and records every
 * innerHTML write so a test can prove answer text never goes through it.
 */
import { readFileSync } from "node:fs";
import { createContext, runInContext } from "node:vm";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

// --- minimal DOM ----------------------------------------------------------
const INNER_HTML_WRITES = [];

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.attrs = {};
    this._text = null;
    this.className = "";
    this.style = {};
    this.options = [];
    this.classList = {
      _o: this,
      add(c) { this._o.className = (this._o.className + " " + c).trim(); },
      toggle() {},
      contains(c) { return this._o.className.split(/\s+/).includes(c); },
    };
  }
  appendChild(c) { this.children.push(c); return c; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  // Faithful to the real DOM: setting textContent replaces children with one
  // text node, and reading it concatenates whatever is there now.
  set textContent(v) { this.children = [new TextNode(v)]; }
  get textContent() { return this.children.map(c => c.textContent).join(""); }
  set innerHTML(v) { INNER_HTML_WRITES.push(String(v)); this._text = String(v); }
  get innerHTML() { return ""; }
}

class TextNode {
  constructor(t) { this.tagName = "#text"; this._text = String(t); this.children = []; this.attrs = {}; }
  get textContent() { return this._text; }
}

const document = {
  createElement: (t) => new El(t),
  createTextNode: (t) => new TextNode(t),
  getElementById: () => new El("div"),
};

const sandbox = {
  document,
  window: { addEventListener() {} },
  // Mutable so a test can pretend to be an iOS/Android captive mini-browser.
  navigator: { userAgent: "Mozilla/5.0 (Macintosh) TestRunner/1.0" },
  location: { hash: "", host: "10.10.0.1", origin: "http://10.10.0.1" },
  localStorage: {
    _d: {},
    getItem(k) { return this._d[k] ?? null; },
    setItem(k, v) { this._d[k] = String(v); },
    removeItem(k) { delete this._d[k]; },
  },
  console,
  alert() {}, confirm() { return false; },
  fetch: () => Promise.reject(new Error("offline in tests")),
  setTimeout, clearTimeout, setInterval, clearInterval,
};
sandbox.window.document = document;
sandbox.window.navigator = sandbox.navigator;
sandbox.window.location = sandbox.location;
sandbox.window.localStorage = sandbox.localStorage;
sandbox.globalThis = sandbox;
createContext(sandbox);

const html = readFileSync(join(ROOT, "public", "index.html"), "utf8");
const OPEN = "<" + "script>", CLOSE = "</" + "script>";
const script = html.slice(html.indexOf(OPEN) + OPEN.length, html.lastIndexOf(CLOSE));
runInContext(script, sandbox);
const LB = sandbox.window.LB_RENDER;

// --- helpers --------------------------------------------------------------
function walk(node, out = []) {
  out.push(node);
  (node.children || []).forEach(c => walk(c, out));
  return out;
}
const classesOf = (n) => String(n.className || "").split(/\s+/).filter(Boolean);
const byClass = (root, cls) => walk(root).filter(n => classesOf(n).includes(cls));
const allText = (n) => n.textContent;

export { LB, walk, classesOf, byClass, allText, INNER_HTML_WRITES, El, TextNode, sandbox };
