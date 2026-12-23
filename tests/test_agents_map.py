"""AGENTS.md is what every coding agent reads first: its file map, its links and its numbers have to be right."""
from __future__ import annotations

import tests  # noqa: F401 - first: a throwaway home folder and no network
import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESIGN = "docs/design"


def read(name: str) -> str:
    with open(os.path.join(REPO, name), encoding="utf-8") as f:
        return f.read()


def file_map(text: str) -> list[str]:
    """The paths of the tree in section 3, a folder with a / at its end. Four characters are one step to the right."""
    tree = text.split("\nFrameLoad/\n", 1)[1].split("\n```", 1)[0]
    paths, folders = [], []
    for line in tree.splitlines():
        branch = re.match(r"((?:│   |    )*)[├└]── (\S+)", line)
        if not branch:
            raise AssertionError(f"Not a line of the file map: {line}")
        depth, name = len(branch.group(1)) // 4, branch.group(2)
        paths.append("".join(folders[:depth]) + name)
        folders[depth:] = [name]
    return paths


class TestAgentsMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read("AGENTS.md")
        cls.map = file_map(cls.text)

    def test_every_entry_is_there(self):
        self.assertEqual(sorted(self.map), sorted(set(self.map)), "listed twice")
        there = lambda path: (os.path.isdir if path.endswith("/") else os.path.isfile)(os.path.join(REPO, path))
        self.assertEqual([path for path in self.map if not there(path)], [], "in AGENTS.md, but not in the repository")

    def test_every_file_is_listed(self):
        """By itself, or by a folder that the map does not look into."""
        whole = tuple(path for path in self.map if path.endswith("/")
                      and not any(other.startswith(path) and other != path for other in self.map))
        missing = []
        for top in ("frameload", "scripts"):
            for folder, folders, names in os.walk(os.path.join(REPO, top)):
                folders[:] = [name for name in folders if name != "__pycache__"]
                for name in names:
                    path = os.path.relpath(os.path.join(folder, name), REPO).replace(os.sep, "/")
                    marks_a_package = name == "__init__.py" and path != "frameload/__init__.py"
                    if not (path in self.map or path.startswith(whole) or marks_a_package or name.endswith(".pyc")):
                        missing.append(path)
        self.assertEqual(missing, [], "add these to the file map in AGENTS.md")

    def test_every_linked_file_is_there(self):
        for page in ("AGENTS.md", *(f"{DESIGN}/{name}" for name in os.listdir(os.path.join(REPO, DESIGN)))):
            for target in re.findall(r"\]\((?!https?://|#)([^)#]+)[^)]*\)", read(page)):
                path = os.path.normpath(os.path.join(REPO, os.path.dirname(page), target))
                self.assertTrue(os.path.isfile(path), f"{page} links to {target}")

    def test_the_items_are_in_order_and_their_whole_text_is_where_they_say(self):
        """Comments in the code name items by their number, so none may change or go."""
        section = self.text.split("\n## 🧭 4a.", 1)[1].split("\n## ", 1)[0]
        items = re.findall(r"^(\d+)\. (.+)$", section, re.M)
        self.assertEqual([int(number) for number, _ in items], list(range(1, len(items) + 1)))
        self.assertGreaterEqual(len(items), 44)
        linked = {(number, target) for number, text in items for target in re.findall(rf"\(({DESIGN}/[^)]+)\)", text)}
        for section_number in ("4", "5"):
            part = re.split(rf"\n## \S+ {section_number}\. ", self.text)[1].split("\n## ", 1)[0]
            number = ""
            for line in part.splitlines():
                number = line.split(".", 1)[0] if re.match(r"\d+\. ", line) else number
                linked |= {(f"{section_number}.{number}", target) for target in re.findall(rf"\(({DESIGN}/[^)]+)\)", line)}
        written = {(number, f"{DESIGN}/{name}") for name in os.listdir(os.path.join(REPO, DESIGN))
                   for number in re.findall(r"^## ([\d.]+)\. ", read(f"{DESIGN}/{name}"), re.M)}
        self.assertEqual(linked, written)


if __name__ == "__main__":
    unittest.main()
