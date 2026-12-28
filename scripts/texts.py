#!/usr/bin/env python3
"""The texts of the dashboard and their translations (docs/design/languages.md).

    texts.py de                    what static/i18n/de.js lacks, and what it has that nobody says any more
    texts.py de --todo FILE...     the missing texts of these files as JSON, ready to be filled in
    texts.py de --add FILE.json    puts filled-in texts into the list

The code speaks English. A text is found in three places: tr`...` in a script, whatever stands in a page's file, and what
the server's Python says to the player. The last cannot be told for sure from a path, a command or a line for the log:
texts_by_hand.txt names those that look like it and never reach the page (-), and those that do and do not look like it (+)."""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from html.parser import HTMLParser
from typing import Any, Dict, Iterator, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "frameload", "web")
LISTS = os.path.join(WEB, "static", "i18n")
BY_HAND = os.path.join(ROOT, "scripts", "texts_by_hand.txt")
START, END = "window.FRAMELOAD_TEXTS = ", ";\n"
HOLE = re.compile(r"\{(\d+)!?\}")


# --------------------------------------------------------------------------- scripts: tr`...` and tr("...")
def _template(code: str, at: int) -> Tuple[str, int]:
    """The key of the template literal whose text begins at `at`, and where it ends."""
    text, holes = "", 0
    while code[at] != "`":
        if code[at] == "\\":
            escaped = code[at + 1]
            if escaped == "u":
                text, at = text + chr(int(code[at + 2:at + 6], 16)), at + 6
                continue
            text, at = text + {"n": "\n", "t": "\t", "\n": ""}.get(escaped, escaped), at + 2
        elif code.startswith("${", at):
            text, holes, at = f"{text}{{{holes}}}", holes + 1, _expression(code, at + 2)
        else:
            text, at = text + code[at], at + 1
    return text, at + 1


def _expression(code: str, at: int, ends: str = "}") -> int:
    """Where the ${...}, or the argument, ends that begins at `at`."""
    depth = 0
    while True:
        c = code[at]
        if c in ends and not depth:
            return at + 1
        depth += (c in "{([") - (c in "})]")
        if c == "`":
            at = _template(code, at + 1)[1]
        elif c in "\"'":
            at = re.compile(r"(?:\\.|[^\\%s])*%s" % (c, c), re.S).match(code, at + 1).end()  # type: ignore[union-attr]
        else:
            at += 1


def script_texts(code: str) -> List[str]:
    found = []
    for match in re.finditer(r"(?<![\w$.])tr(?:`|\((?=[\"']))", code):
        line = code[code.rfind("\n", 0, match.start()) + 1:match.start()].lstrip()
        if line.startswith(("//", "*")) or " // " in line:
            continue
        if match[0].endswith("`"):
            found.append(_template(code, match.end())[0])
        else:
            literal = re.compile(r"\"(?:\\.|[^\\\"])*\"|'(?:\\.|[^\\'])*'").match(code, match.end())
            found.append(ast.literal_eval(literal[0]))  # type: ignore[index]
    for match in re.finditer(r"(?<![\w$.])countOf\(", code):
        thing = re.compile(r"\s*\"([^\"]+)\"\)").match(code, _expression(code, match.end(), ","))
        if thing:
            found += [f"1 {thing[1]}", f"{{0}} {thing[1]}s"]
    return found


def style_texts(code: str) -> List[str]:
    return re.findall(r"var\(--say-[\w-]+, \"([^\"]+)\"\)", code)


# --------------------------------------------------------------------------- pages: the same reading as i18n.js translatePage()
VOID = {"input", "br", "img", "meta", "link", "hr", "source", "wbr"}
SPOKEN = ("title", "aria-label", "placeholder", "alt", "data-label")


def _has_words(text: str) -> bool:
    return re.search(r"[^\W\d_]{2}", text) is not None


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.top: Dict[str, Any] = {"tag": "", "attrs": {}, "inside": []}
        self.open = [self.top]

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        node = {"tag": tag, "attrs": {k: v or "" for k, v in attrs}, "inside": []}
        self.open[-1]["inside"].append(node)
        if tag not in VOID:
            self.open.append(node)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.open[-1]["inside"].append({"tag": tag, "attrs": {k: v or "" for k, v in attrs}, "inside": []})

    def handle_endtag(self, tag: str) -> None:
        while len(self.open) > 1 and self.open.pop()["tag"] != tag:
            pass

    def handle_data(self, data: str) -> None:
        self.open[-1]["inside"].append(data)


def page_texts(html: str) -> List[str]:
    page, found = _Page(), []
    page.feed(html)

    def attributes(node: Dict[str, Any]) -> None:
        found.extend(re.sub(r"\s+", " ", node["attrs"][name]).strip() for name in SPOKEN if _has_words(node["attrs"].get(name, "")))

    def sentence(node: Dict[str, Any], inside: List[Dict[str, Any]]) -> str:
        text = ""
        for child in node["inside"]:
            if isinstance(child, str):
                text += child
                continue
            n = len(inside)
            inside.append(child)
            part = "" if child["tag"] == "svg" else sentence(child, inside)
            text += f"<{n}>{part}</{n}>" if part.strip() else f"<{n}/>"
        return text

    def walk(node: Dict[str, Any]) -> None:
        if node["tag"] in ("script", "style", "svg", "textarea") or node["attrs"].get("translate") == "no":
            return
        attributes(node)
        if any(isinstance(child, str) and _has_words(child) for child in node["inside"]):
            inside: List[Dict[str, Any]] = []
            found.append(re.sub(r"\s+", " ", sentence(node, inside)).strip())
            for child in inside:
                attributes(child)
            return
        for child in node["inside"]:
            if not isinstance(child, str):
                walk(child)

    walk(page.top)
    return found


# --------------------------------------------------------------------------- what the server says
def _said(node: ast.AST) -> Optional[str]:
    """The key of a string or f-string, None for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.replace("{", "{{") if HOLE.search(node.value) else node.value
    if isinstance(node, ast.JoinedStr):
        text, holes = "", 0
        for part in node.values:
            if isinstance(part, ast.Constant):
                text += str(part.value)
            else:
                text, holes = f"{text}{{{holes}}}", holes + 1
        return text
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _said(node.left), _said(node.right)
        if left is not None and right is not None:
            shift = len(HOLE.findall(left))
            return left + HOLE.sub(lambda m: f"{{{int(m[1]) + shift}}}", right)
    return None


SILENT_CALLS = {"print", "compile", "sub", "match", "search", "fullmatch", "findall", "finditer", "split", "startswith", "endswith",
                "replace", "strptime", "strftime", "run", "Popen", "write", "log", "debug", "encode", "add_argument", "add_parser",
                "ArgumentParser", "Thread", "getattr", "add_header", "send_header"}


# A value under one of these names is for the player, also when it is a single word.
LABELS = {"label", "title", "text", "note", "headline", "advice", "warning", "error", "message", "status_detail", "device_name"}


def server_texts(code: str) -> List[str]:
    """Strings that read like a sentence or a label for the player."""
    found: List[str] = []

    def label(name: Any, value: ast.AST) -> None:
        for node in (value.body, value.orelse) if isinstance(value, ast.IfExp) else (value,):
            text = _said(node)
            if name in LABELS and text and re.fullmatch(r"[A-Z][^\W\d_]+", text):
                found.append(text)

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in SILENT_CALLS:
                return
            for word in node.keywords:
                label(word.arg, word.value)
        if isinstance(node, ast.Dict):
            for name, value in zip(node.keys, node.values):
                label(getattr(name, "value", None), value)
        if isinstance(node, ast.Assert):
            return
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body[1:] if ast.get_docstring(node, clean=False) is not None else node.body
            for child in body:
                visit(child)
            return
        text = _said(node)
        if text is not None:
            plain = HOLE.sub(" ", text)
            if "\n" not in text and re.match(r"\W*[A-Z{]", text) and len(re.findall(r"[^\W\d_]{2,}", plain)) >= 2 and " " in text.strip() \
                    and not re.search(r"</|=\"|\$\(|^\w+://|%[sd]", text):
                found.append(text)
            elif not isinstance(node, ast.Constant):
                for child in ast.iter_child_nodes(node):
                    visit(child)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(code))
    return found


def launcher_texts(code: str) -> List[str]:
    """What a launch script gives to fail(), with one $variable at most: What Happened and the Launch Log show it (.launch_error)."""
    return [re.sub(r"\$\w+", "{0}", text) for text in re.findall(r"\bfail \"((?:[^\"$]|\$\w)+)\"", code)]


# What no page shows: the terminal, and readers and writers of other programs' formats.
NOT_FOR_THE_PAGE = ("cli.py", "system/privacy.py", "system/steamvr_settings.py", "installer/axml.py", "installer/apk_patcher.py")


def sources() -> Iterator[Tuple[str, List[str]]]:
    """(file, its texts) for everything a player can read on the page."""
    def read(path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()
    for name in ("index.html", "live.html", "pair.html"):
        html = read(os.path.join(WEB, "templates", name))
        yield f"web/templates/{name}", page_texts(html) + script_texts(html)
    for folder, _, names in sorted(os.walk(os.path.join(WEB, "static", "js"))):
        for name in sorted(names):
            path = os.path.join(folder, name)
            yield os.path.relpath(path, os.path.join(ROOT, "frameload")).replace(os.sep, "/"), script_texts(read(path)) if name != "i18n.js" else []
    for name in sorted(os.listdir(os.path.join(WEB, "static", "css", "skins"))):
        yield f"web/static/css/skins/{name}", style_texts(read(os.path.join(WEB, "static", "css", "skins", name)))
    silent, also = not_shown(), also_shown()
    for folder, folders, names in sorted(os.walk(os.path.join(ROOT, "frameload"))):
        folders[:] = [f for f in folders if f not in ("web", "__pycache__")]
        for name in sorted(names):
            path = os.path.relpath(os.path.join(folder, name), os.path.join(ROOT, "frameload")).replace(os.sep, "/")
            if name.endswith(".py") and path not in NOT_FOR_THE_PAGE:
                code = read(os.path.join(folder, name))
                yield path, [text for text in server_texts(code) if text not in silent] + launcher_texts(code) + [text for text in also if json.dumps(text, ensure_ascii=False) in code]


def _by_hand(sign: str) -> List[str]:
    with open(BY_HAND, encoding="utf-8") as f:
        return [json.loads(line[2:]) for line in f if line.startswith(sign + ' "')]


def not_shown() -> List[str]:
    return _by_hand("-")


def also_shown() -> List[str]:
    return _by_hand("+")


# --------------------------------------------------------------------------- the lists
def read_list(lang: str) -> Dict[str, str]:
    path = os.path.join(LISTS, f"{lang}.js")
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return json.loads(text[text.index(START) + len(START):text.rindex(END)])


def as_file(lang: str, texts: Dict[str, str]) -> str:
    lines = [f"{json.dumps(k, ensure_ascii=False)}: {json.dumps(texts[k], ensure_ascii=False)}" for k in sorted(texts, key=lambda k: (k.lower(), k))]
    return (f"// The dashboard in another language: {lang}. Written by scripts/texts.py; see docs/design/languages.md.\n{START}{{\n"
            + ",\n".join(lines) + "\n}" + END)


def write_list(lang: str, texts: Dict[str, str]) -> None:
    with open(os.path.join(LISTS, f"{lang}.js"), "w", encoding="utf-8") as f:
        f.write(as_file(lang, texts))


def faults(texts: Dict[str, str]) -> List[str]:
    """Translations that cannot be right: another set of holes or tags than the text has."""
    marks = re.compile(r"</?\d+/?>")
    return [key for key, text in texts.items() if not text.strip()
            or sorted(set(HOLE.findall(key))) != sorted(set(HOLE.findall(text))) or sorted(marks.findall(key)) != sorted(marks.findall(text))]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("lang")
    parser.add_argument("--todo", nargs="+", metavar="FILE")
    parser.add_argument("--add", nargs="+", metavar="FILE.json")
    args = parser.parse_args()
    texts = read_list(args.lang)
    if args.add:
        for path in args.add:
            with open(path, encoding="utf-8") as f:
                new = json.load(f)
            for key, text in new.items():
                if texts.get(key, text) != text:
                    print(f"now different: {key!r}\n   was {texts[key]!r}\n   is  {text!r}")
            texts.update({key: text for key, text in new.items() if text})
        write_list(args.lang, texts)
        return 0
    if args.todo:
        wanted = {text: "" for path, found in sources() if path in args.todo for text in found if text not in texts}
        print(json.dumps(wanted, ensure_ascii=False, indent=1))
        return 0
    said = set()
    missing = 0
    for path, found in sources():
        said.update(found)
        lacks = [text for text in dict.fromkeys(found) if text not in texts]
        missing += len(lacks)
        print(f"{path}: {len(set(found))} texts, {len(lacks)} missing")
    print("\n".join([f"not said any more: {key}" for key in texts if key not in said] + [f"cannot be right: {key}" for key in faults(texts)]))
    print(f"{missing} missing")
    return 1 if missing or faults(texts) else 0


if __name__ == "__main__":
    sys.exit(main())
