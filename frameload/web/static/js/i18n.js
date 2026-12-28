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
const TEXTS = Object.assign(Object.create(null), window.FRAMELOAD_TEXTS);  // only what is in the list: no "constructor"
const PSEUDO = LANG === "zz";  // for tests: marks what went through here, so that everything else shows up
// undefined, the browser's own, for English: whoever has no list of texts gets that, and 2/5 is not February everywhere
const LOCALE = PSEUDO ? "en" : LANG === "en" ? undefined : (navigator.languages || []).find((l) => l.split("-")[0].toLowerCase() === LANG) || LANG;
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
  const around = key.split(/\{\d+\}/);  // what stands before, between and behind the holes
  if (around.length < 2 || around.join("").replace(/[\s\d]/g, "").length < 6) continue;  // "{0} of {1}" would fit anything, "{0} (copy)" not
  const group = around[0].length >= 5 ? begins(key) : "";
  if (!patterns.has(group)) patterns.set(group, []);
  patterns.get(group).push({ key, around, order: key.match(/\{\d+\}/g).map((hole) => Number(hole.slice(1, -1))), fixed: around.join("").length });
}
patterns.forEach((list) => list.sort((a, b) => b.fixed - a.fixed));  // the one that says most by itself first

// What is in the holes of a text that reads like this pattern, or null: as little as possible in the first one, then in
// the next. ends: places a hole must not go over. No regular expression: with a long name full of dots or of the words
// between the holes (a store's, a file's) one tries for minutes, and the page stands still.
function inHoles(around, text, ends) {
  const last = around.length - 1, behind = text.length - around[last].length, inVain = new Set();
  if (!text.startsWith(around[0]) || !text.endsWith(around[last])) return null;
  const from = (n, at) => {
    const end = ends.find((place) => place >= at) ?? text.length;
    if (n === last) return at < behind && behind <= end ? [text.slice(at, behind)] : null;
    const tried = at * around.length + n;
    if (inVain.has(tried)) return null;
    for (let to = text.indexOf(around[n], at + 1); to > at && to <= end && to < behind; to = text.indexOf(around[n], to + 1)) {
      const rest = from(n + 1, to + around[n].length);
      if (rest) return [text.slice(at, to), ...rest];
      if (!ends.length) break;  // a later place leaves the holes behind it only less
    }
    inVain.add(tried);
    return null;
  };
  return from(1, around[0].length);
}

// Reading a message costs lookups, and a nested or hostile one asks for more and more of them: then it stays as it is.
const TOGETHER = 12;  // sentences that can be one text of a list; the longest has 6 (tests/test_texts.py)
const MANY = 60;  // a text of more sentences is a log or somebody else's: it is not looked through one by one
const ENOUGH = 1500;  // lookups for one message
let lookups = 0;

// One text of the list, null when it is none: { said, missing, left }. missing: what stayed English in it. left: how many
// characters that are, and those of a name that holds a sentence of the list: it took in what comes after it.
// strict: nothing in between ends a sentence.
function lookUp(text, strict) {
  if (text in TEXTS) return { said: TEXTS[text], missing: [], left: 0 };
  if (++lookups > ENOUGH) return null;
  const ends = strict ? Array.from(text.matchAll(/[.!?](?=\s+\p{Lu})/gu), (end) => end.index) : [];
  let best = null, found = null;
  for (const group of [begins(text), ""]) {
    for (const pattern of patterns.get(group) || []) {
      const holes = inHoles(pattern.around, text, ends);
      if (!holes || (best && found[0].length <= holes[0].length)) continue;
      [best, found] = [pattern, holes];
      if (group) break;
    }
    if (best) break;  // for the ones that begin with a name: the shortest name, the rest of the text belongs to what follows it
  }
  if (!best) return null;
  const values = [], missing = [], translation = TEXTS[best.key];
  let left = 0;
  best.order.forEach((n, i) => {
    values[n] = found[i];
    if (/[.!?:]\s+\p{Lu}/u.test(found[i]) && !translation.includes(`{${n}!}`) && bySentence(found[i], true).said !== found[i]) left += found[i].length;
  });
  const said = fill(translation, values, (value) => {
    const inside = translated(value);
    missing.push(...inside.missing);
    left += inside.left;
    return inside.said;
  });
  return { said, missing, left };
}

function bySentence(text, strict) {
  const parts = [];  // a sentence, the space behind it, a sentence ...
  let at = 0;
  for (const end of text.matchAll(/[.!?:)](\s+)(?=[^\s\p{Ll}])/gu)) {
    parts.push(text.slice(at, end.index + 1), end[1]);
    at = end.index + end[0].length;
  }
  parts.push(text.slice(at));
  if (parts.length > 2 * MANY) return { said: text, missing: [text], left: text.length };
  const all = { said: "", missing: [], left: 0 };
  for (let from = 0, to; from < parts.length; from = to + 1) {
    const last = Math.min(parts.length, from + 2 * TOGETHER - 1);
    let found = null;
    for (to = last; ; to -= 2) {  // as many sentences as are one text of the list
      found = lookUp(parts.slice(from, to).join(""), true);
      if (found || to === from + 1) break;
    }
    for (let end = to; !strict && !found && end <= last; end += 2) {  // as few as are one
      found = lookUp(parts.slice(from, end).join(""), false);
      if (found) to = end;
    }
    if (!found) {
      const missing = /\p{L}/u.test(parts[from]) ? [parts[from]] : [];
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
    () => lookUp(text, true),
    () => bySentence(text, true),
    () => bySentence(text, false),
    () => {  // a sentence inside another one has lost its own full stop
      const found = /[.!?]$/.test(text) ? null : bySentence(`${text}.`, false);
      return found && { ...found, said: found.said.replace(/\.$/, "") };
    },
    () => lookUp(text, false),
  ]) {
    const found = attempt();
    if (found && (!best || found.left < best.left)) best = found;
    if (best && (!best.left || lookups > ENOUGH)) break;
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
    lookups = 0;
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
  inside.forEach((child) => { if (start.get(child)) child.textContent = ""; });
  element.textContent = "";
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
