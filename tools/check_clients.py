#!/usr/bin/env python3
# -----------------------------------------------------------------------------
# ANNEX.cs — territory conquest quiz with an admin dashboard.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""Static checks for the two single-file clients, with no dependencies.

For each file this verifies:

- every element that opens is closed in the right order (void elements and
  self-closing spellings aside);
- every <style> block has balanced { } braces (strings and comments ignored);
- every inline <script> block parses under `node --check`; when Node is not
  installed that step is skipped with a note instead of failing.

Usage:
    python tools/check_clients.py                   # index.html and admin.html
    python tools/check_clients.py index.html        # only the files named

Exit status is 0 when every check passes and 1 otherwise.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TARGETS = ("index.html", "admin.html")
VOID_ELEMENTS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
STYLE_RE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
SCRIPT_RE = re.compile(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script\s*>",
                       re.IGNORECASE | re.DOTALL)


class TagBalance(HTMLParser):
    """Track open elements the way a browser nests them; report what never closes."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.problems = []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID_ELEMENTS:
            self.stack.append((tag, self.getpos()[0]))

    def handle_startendtag(self, tag, attrs):
        pass  # <tag /> is self-contained in both HTML and XHTML spellings

    def handle_endtag(self, tag):
        if tag in VOID_ELEMENTS:
            return  # </br> and friends are tolerated; they change nothing
        if not self.stack:
            self.problems.append(f"line {self.getpos()[0]}: </{tag}> closes nothing")
            return
        if self.stack[-1][0] == tag:
            self.stack.pop()
            return
        if tag not in [name for name, _ in self.stack]:
            self.problems.append(f"line {self.getpos()[0]}: </{tag}> closes nothing open")
            return
        while self.stack[-1][0] != tag:
            name, line = self.stack.pop()
            self.problems.append(
                f"line {self.getpos()[0]}: </{tag}> skips <{name}> opened at line {line}")
        self.stack.pop()

    def close(self):
        super().close()
        for name, line in reversed(self.stack):
            self.problems.append(f"line {line}: <{name}> is never closed")


def css_problems(css, first_line):
    """Report unbalanced braces; quoted strings and /* comments */ are skipped."""
    problems = []
    opens = []
    index = 0
    line = first_line
    in_comment = False
    quote = ""
    while index < len(css):
        char = css[index]
        if char == "\n":
            line += 1
        if in_comment:
            if css.startswith("*/", index):
                in_comment = False
                index += 2
                continue
        elif quote:
            if char == "\\":
                if index + 1 < len(css) and css[index + 1] == "\n":
                    line += 1
                index += 2
                continue
            if char == quote:
                quote = ""
        elif css.startswith("/*", index):
            in_comment = True
            index += 2
            continue
        elif char in "\"'":
            quote = char
        elif char == "{":
            opens.append(line)
        elif char == "}":
            if opens:
                opens.pop()
            else:
                problems.append(f"line {line}: }} without a matching {{")
        index += 1
    for line_no in opens:
        problems.append(f"line {line_no}: {{ is never closed")
    return problems


def node_problems(node, source, first_line, workdir):
    """Run `node --check` on one inline block and translate its diagnostics."""
    target = workdir / "inline_script.js"
    target.write_text(source, encoding="utf-8")
    result = subprocess.run([node, "--check", str(target)], capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    if result.returncode == 0:
        return []
    lines = [ln.strip() for ln in (result.stderr or result.stdout).splitlines() if ln.strip()]
    reported = f"line {first_line}"
    if lines:
        tail = lines[0].rsplit(":", 1)[-1].strip()
        if tail.isdigit():
            reported = f"line {first_line + int(tail) - 1}"
    message = next((ln for ln in lines if "Error:" in ln), "")
    if not message:
        message = " / ".join(lines[:2]) or "node --check failed"
    return [f"script at {reported}: {message}"]


def check_file(path, node):
    """Check one client file; print one OK line or its failures, return a count."""
    problems = []
    try:
        html = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"FAIL {path.name}: cannot read - {exc}")
        return 1

    parser = TagBalance()
    parser.feed(html)
    parser.close()
    problems += [f"HTML: {p}" for p in parser.problems]

    style_blocks = list(STYLE_RE.finditer(html))
    for match in style_blocks:
        first_line = html.count("\n", 0, match.start(1)) + 1
        problems += [f"CSS: {p}" for p in css_problems(match.group(1), first_line)]

    script_blocks = [m for m in SCRIPT_RE.finditer(html) if m.group(1).strip()]
    if script_blocks and node is None:
        print(f"NOTE {path.name}: node not found, script check skipped")
    else:
        with tempfile.TemporaryDirectory(prefix="annex-client-") as workdir:
            for match in script_blocks:
                first_line = html.count("\n", 0, match.start(1)) + 1
                problems += node_problems(node, match.group(1), first_line,
                                          Path(workdir))

    if problems:
        for problem in problems:
            print(f"FAIL {path.name}: {problem}")
        return len(problems)
    scripts = f", {len(script_blocks)} inline script(s)" if node else ""
    print(f"OK   {path.name}: tags balanced, {len(style_blocks)} style block(s){scripts}")
    return 0


def main(argv):
    if argv:
        targets = [Path(arg).resolve() if Path(arg).is_absolute() else ROOT / arg
                   for arg in argv]
    else:
        targets = [ROOT / name for name in DEFAULT_TARGETS]
    node = shutil.which("node")
    failures = 0
    for path in targets:
        if not path.is_file():
            print(f"FAIL {path}: file not found")
            failures += 1
            continue
        failures += check_file(path, node)
    if failures:
        print(f"\n{failures} problem(s) found")
        return 1
    print("\nAll checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
