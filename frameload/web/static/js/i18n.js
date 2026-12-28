// The language of the page. The code says everything in English; a language is a list of its texts, static/i18n/<lang>.js,
// which the server puts before this file (server.in_language). A text that is not in the list stays English.
//
//   tr`${name} was moved.`  a text of the page: looked up as "{0} was moved."
//   countOf(n, "game")      "1 game" or "{0} games"
//   ts(message)             a text the server sent: whole, by its pattern, or sentence by sentence
//   tn(size)                numbers with their units ("1.5 GB"); dates and big numbers: toLocaleString(LOCALE)
//
// In a list {0} is what the code puts there, as it is: a name, a path. {0!} is a text of FrameLoad's own and is
// translated, too. docs/design/languages.md has the rules, tests/test_texts.py finds what is missing.
const LANG = document.documentElement.lang || "en";
const TEXTS = window.FRAMELOAD_TEXTS || {};
const PSEUDO = LANG === "zz";  // for tests: marks what went through here, so that everything else shows up
const LOCALE = PSEUDO ? "en" : (navigator.languages || []).find((l) => l.split("-")[0].toLowerCase() === LANG) || LANG;
const missed = (text) => window.missedTexts && LANG !== "en" && /\p{L}{2}/u.test(text) && window.missedTexts.add(text);  // tests, too

const COMMA = LANG !== "en" && !PSEUDO && (1.5).toLocaleString(LOCALE).includes(",");
const UNIT = "\\s?(?:[KMGT]i?B(?:/s)?|%|[xhs]|min|MP|Hz|°C|fps)(?!\\w|\\.\\d)";
const number = (text, after = "") => (COMMA && new RegExp(`^\\d+\\.\\d+${UNIT}`).test(text + after) && !/ .* /.test(text) ? text.replace(".", ",") : text);

function tn(text) {
  if (PSEUDO) return `⟦${text ?? ""}⟧`;
  return COMMA ? String(text ?? "").replace(new RegExp(`(\\d)\\.(\\d+)(?=${UNIT})`, "g"), "$1,$2") : String(text ?? "");
}

const fill = (text, values, own = ts) => text.replace(/\{(\d+)(!?)\}/g, (hole, n, isText, at) => {
  const value = String(values[n] ?? "");
  return isText ? own(value) : number(value, text.slice(at + hole.length));
});

function tr(parts, ...values) {
  const key = typeof parts === "string" ? parts : parts.reduce((all, part, n) => `${all}{${n - 1}}${part}`);
  if (PSEUDO) return `⟦${fill(key, values)}⟧`;
  if (!(key in TEXTS)) missed(key);
  return fill(TEXTS[key] ?? key, values);
}

const countOf = (n, thing) => (n === 1 ? tr(`1 ${thing}`) : tr(`{0} ${thing}s`, n));

// A list has a few hundred texts with something in between; those that begin alike are looked at together.
const patterns = new Map();
const begins = (text) => text.slice(0, 5);
for (const key of Object.keys(TEXTS)) {
  if (!/\{\d+\}/.test(key) || key.replace(/\{\d+\}|\P{L}/gu, "").length < 6) continue;  // "{0} of {1}" would fit anything
  const order = [];
  const source = (hole) => key.split(/(\{\d+\})/).map((part) => {
    if (!/^\{\d+\}$/.test(part)) return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    order.push(Number(part.slice(1, -1)));
    return hole;
  }).join("");
  const loose = new RegExp(`^${source("([\\s\\S]+?)")}$`);
  order.length = 0;
  const strict = new RegExp(`^${source("((?:(?![.!?]\\s+\\p{Lu})[\\s\\S])+?)")}$`, "u");  // nothing in between ends a sentence
  const group = key.search(/\{\d+\}/) >= 5 ? begins(key) : "";
  if (!patterns.has(group)) patterns.set(group, []);
  patterns.get(group).push({ key, order, loose, strict, fixed: key.replace(/\{\d+\}/g, "").length });
}
patterns.forEach((list) => list.sort((a, b) => b.fixed - a.fixed));  // the one that says most by itself first

// One text of the list, null when it is none: { said, missing, left }. missing: what stayed English in it. left: how many
// characters that are, and those of a name that holds a sentence of the list: it took in what comes after it.
function lookUp(text, how) {
  if (Object.hasOwn(TEXTS, text)) return { said: TEXTS[text], missing: [], left: 0 };
  let best = null;
  for (const group of [begins(text), ""]) {
    for (const pattern of patterns.get(group) || []) {
      const found = pattern[how].exec(text);
      if (!found || (best && best.found[1].length <= found[1].length)) continue;
      best = { pattern, found };
      if (group) break;
    }
    if (best) break;  // for the ones that begin with a name: the shortest name, the rest of the text belongs to what follows it
  }
  if (!best) return null;
  const values = [], missing = [], translation = TEXTS[best.pattern.key];
  let left = 0;
  best.pattern.order.forEach((n, i) => {
    values[n] = best.found[i + 1];
    if (/[.!?:]\s+\p{Lu}/u.test(values[n]) && !translation.includes(`{${n}!}`) && bySentence(values[n], "strict").said !== values[n]) left += values[n].length;
  });
  const said = fill(translation, values, (value) => {
    const inside = translated(value);
    missing.push(...inside.missing);
    left += inside.left;
    return inside.said;
  });
  return { said, missing, left };
}

function bySentence(text, how) {
  const parts = text.replace(/\0/g, " ").replace(/([.!?:)])(\s+)(?=[^\s\p{Ll}])/gu, "$1\0$2\0").split("\0");
  const all = { said: "", missing: [], left: 0 };  // parts: a sentence, the space behind it, a sentence ...
  for (let from = 0, to; from < parts.length; from = to + 1) {
    let found = null;
    for (to = parts.length; ; to -= 2) {  // as many sentences as are one text of the list
      found = lookUp(parts.slice(from, to).join(""), "strict");
      if (found || to === from + 1) break;
    }
    for (let end = to; how === "loose" && !found && end <= parts.length; end += 2) {  // as few as are one
      found = lookUp(parts.slice(from, end).join(""), "loose");
      if (found) to = end;
    }
    if (!found) {
      const missing = /\p{L}{2}/u.test(parts[from]) ? [parts[from]] : [];
      found = { said: parts[from], missing, left: missing.join("").length };
    }
    all.said += found.said + (parts[to] ?? "");
    all.missing.push(...found.missing);
    all.left += found.left;
  }
  return all;
}

// Whole, sentence by sentence, or with full stops in what the code put in ("Dr. Example", other sentences in brackets):
// the first of these that leaves the least in English.
function translated(text) {
  let best = null;
  for (const attempt of [
    () => lookUp(text, "strict"),
    () => bySentence(text, "strict"),
    () => bySentence(text, "loose"),
    () => {  // a sentence inside another one has lost its own full stop
      const found = /[.!?]$/.test(text) ? null : bySentence(`${text}.`, "loose");
      return found && { ...found, said: found.said.replace(/\.$/, "") };
    },
    () => lookUp(text, "loose"),
  ]) {
    const found = attempt();
    if (found && (!best || found.left < best.left)) best = found;
    if (best && !best.left) break;
  }
  return best;
}

const known = new Map();
function ts(message) {
  const text = String(message ?? "");
  if (PSEUDO) return text && `⟦${text}⟧`;
  if (LANG === "en" || !text) return text;
  if (!known.has(text)) {
    if (known.size > 500) known.clear();
    const { said, missing } = translated(text);
    missing.forEach(missed);
    known.set(text, said);
  }
  return known.get(text);
}

// "Open <0>System</0> now": the text of an element whose children are part of the sentence. scripts/texts.py reads the
// page's file the same way.
function sentenceOf(element) {
  const inside = [];
  const read = (node) => Array.from(node.childNodes).map((child) => {
    if (child.nodeType === Node.TEXT_NODE) return child.data;
    if (child.nodeType !== Node.ELEMENT_NODE) return "";
    const n = inside.push(child) - 1;
    const text = child.localName === "svg" ? "" : read(child);
    return text.trim() ? `<${n}>${text}</${n}>` : `<${n}/>`;
  }).join("");
  const text = read(element).replace(/\s+/g, " ").trim();
  return { text, inside };
}

function writeSentence(element, text, inside) {
  const pieces = text.split(/(<\d+\/>|<\/?\d+>)/), open = [element];
  const start = new Map(inside.map((child) => [child, child.localName === "svg" || !child.textContent.trim() ? null : child]));
  inside.forEach((child) => { if (start.get(child)) child.replaceChildren(); });
  element.replaceChildren();
  for (const piece of pieces) {
    const tag = /^<(\/?)(\d+)(\/?)>$/.exec(piece);
    if (!tag) open[open.length - 1].append(piece);
    else if (tag[1]) open.pop();
    else {
      open[open.length - 1].append(inside[tag[2]]);
      if (!tag[3]) open.push(inside[tag[2]]);
    }
  }
}

// What the looks' stylesheets write themselves: content: var(--say-stop, "Stop").
const SAID_BY_CSS = { stop: "Stop", update: "Update ", library: "Library", browse: "Browse", "no-lepton": "Lepton missing" };

const SPOKEN = ["title", "aria-label", "placeholder", "alt", "data-label"];
const hasWords = (text) => /\p{L}{2}/u.test(text);

// The texts that stand in the page's own file. Call it before anything else writes into the page.
function translatePage(root = document) {
  if (LANG !== "en") {
    const walk = (element) => {
      if (/^(script|style|svg|textarea)$/.test(element.localName) || element.translate === false) return;
      for (const name of SPOKEN) if (hasWords(element.getAttribute(name) || "")) element.setAttribute(name, tr(element.getAttribute(name).replace(/\s+/g, " ").trim()));
      const own = Array.from(element.childNodes).some((node) => node.nodeType === Node.TEXT_NODE && hasWords(node.data));
      const children = Array.from(element.children);
      if (own) {
        const { text, inside } = sentenceOf(element);
        const words = TEXTS[text];
        if (!words) missed(text);
        if (PSEUDO) element.prepend("⟦"), element.append("⟧");
        else if (words) writeSentence(element, words, inside);
        inside.forEach((child) => SPOKEN.forEach((name) => {
          if (hasWords(child.getAttribute(name) || "")) child.setAttribute(name, tr(child.getAttribute(name).replace(/\s+/g, " ").trim()));
        }));
        return;
      }
      children.forEach(walk);
    };
    walk(root.documentElement);
  }
  for (const [name, text] of Object.entries(SAID_BY_CSS)) document.documentElement.style.setProperty(`--say-${name}`, JSON.stringify(tr(text)));
  document.documentElement.removeAttribute("data-translating");
}
