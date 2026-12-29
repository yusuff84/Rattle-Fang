"""Check inline repository links and plain ATX headings used in Fang documentation."""

import posixpath
import re
import string
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit


LINK_END = re.compile(r'''[ \t]+(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\((?:\\.|[^()\\\n])*\))?[ \t]*\)''')
ESCAPE = re.compile(r"\\([" + re.escape(string.punctuation) + r"])")
BACKTICKS = re.compile(r"`+")
ANGLE_TARGET = re.compile(r"<((?:\\.|[^<>\\\n])*)>")
HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+(.*?))?[ \t]*")
THEMATIC_BREAK = re.compile(r" {0,3}([*_-])(?:[ \t]*\1){2,}[ \t]*")
SETEXT_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*")


def link_target(line, start):
    while start < len(line) and line[start] in " \t":
        start += 1
    if line.startswith("<", start):
        target = ANGLE_TARGET.match(line, start)
        if target:
            if line.startswith(")", target.end()):
                return target[1], target.end() + 1
            end = LINK_END.match(line, target.end())
            if end:
                return target[1], end.end()
        return None
    depth = 1
    index = start
    while index < len(line):
        char = line[index]
        if ESCAPE.match(line, index):
            index += 2
            continue
        if char.isspace():
            end = LINK_END.match(line, index)
            if depth == 1 and end:
                return line[start:index], end.end()
            break
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return line[start:index], index + 1
        index += 1
    return None


def destinations(paragraph):
    line = "\n".join(paragraph)
    depth = 0
    index = 0
    offset = 0
    while index < len(line):
        char = line[index]
        index += 1
        if char == "\n":
            offset += 1
            depth = 0
        elif char == "\\" and index < len(line) and line[index] in string.punctuation:
            index += 1
        elif char == "`":
            opener = BACKTICKS.match(line, index - 1)
            index = opener.end()
            for closer in BACKTICKS.finditer(line, index):
                if closer[0] == opener[0]:
                    breaks = line.count("\n", index, closer.start())
                    if breaks:
                        offset += breaks
                        depth = 0
                    index = closer.end()
                    break
        elif char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
            if line.startswith("(", index):
                target = link_target(line, index + 1)
                if target:
                    destination, index = target
                    yield offset, ESCAPE.sub(r"\1", destination)


def paragraphs(lines):
    fence = ""
    list_indent = 0
    previous_depth = 0
    paragraph = []
    for number, line in enumerate(lines, 1):
        if fence:
            container = re.match(rf"(?: {{0,3}}>[ \t]?){{{fence_depth}}}", line)
            if container:
                body = line[container.end():]
                if not body.strip() or body.startswith(" " * fence_indent):
                    if re.fullmatch(
                        rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", body[fence_indent:]
                    ):
                        fence = ""
                    continue
            fence = ""
        prefix = re.match(r"(?: {0,3}>[ \t]?)*", line)[0]
        depth = prefix.count(">")
        body = line[len(prefix):]
        previous_indent = list_indent
        if depth != previous_depth:
            list_indent = 0
        previous_depth = depth
        if body.strip() and not body.startswith(" " * list_indent):
            list_indent = 0
        if THEMATIC_BREAK.fullmatch(body[list_indent:]):
            if paragraph:
                yield first, paragraph
                paragraph = []
            continue
        item = re.match(r" {0,3}(?:[-+*]|\d{1,9}[.)]) {1,4}(?=\S)", body)
        if item:
            list_indent = item.end()
        content = body[list_indent:]
        marker = re.fullmatch(r" {0,3}(`{3,}|~{3,})(.*)", content)
        heading = HEADING.fullmatch(content)
        if paragraph and (
            not content.strip() or marker or item or heading
            or depth != paragraph_depth or previous_indent != list_indent
        ):
            yield first, paragraph
            paragraph = []
        elif paragraph and SETEXT_UNDERLINE.fullmatch(content):
            yield first, paragraph
            paragraph = []
            continue
        if marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            fence_depth, fence_indent = depth, list_indent
        elif heading:
            yield number, [content]
        elif content.strip():
            if not paragraph:
                first, paragraph_depth = number, depth
            paragraph.append(content)
    if paragraph:
        yield first, paragraph


def main():
    tracked = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    files = set(tracked) - {""}
    headings = {}
    links = []
    errors = []
    for name in sorted(files):
        if not name.endswith(".md"):
            continue
        anchors = headings[name] = set()
        path = Path(name)
        if path.is_symlink():
            errors.append(f"{name}: Markdown must be a regular file")
            continue
        text = path.read_text(encoding="utf-8")
        if not text.endswith("\n"):
            errors.append(f"{name}: missing final newline")
        lines = text.splitlines()
        for number, line in enumerate(lines, 1):
            if line.rstrip() != line:
                errors.append(f"{name}:{number}: trailing whitespace")
        for first, paragraph in paragraphs(lines):
            heading = HEADING.fullmatch(paragraph[0])
            title = re.sub(r"(?:^|[ \t]+)#+$", "", heading[1] or "") if heading else ""
            if title:
                slug = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
                anchor = slug
                suffix = 0
                while anchor in anchors:
                    suffix += 1
                    anchor = f"{slug}-{suffix}"
                anchors.add(anchor)
            for offset, destination in destinations(paragraph):
                url = urlsplit(destination)
                if not url.scheme and not url.netloc:
                    links.append((name, first + offset, url))

    for name, number, url in links:
        target = name
        if url.path:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(url.path)))
        if target not in files:
            errors.append(f"{name}:{number}: no tracked file {target}")
        elif url.fragment and unquote(url.fragment) not in headings.get(target, set()):
            errors.append(f"{name}:{number}: missing heading {target}#{url.fragment}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {len(headings)} Markdown files and {len(links)} repository links; no errors.")


if __name__ == "__main__":
    main()
