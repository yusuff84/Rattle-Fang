"""Exercise the documentation checker in a temporary Git repository."""

import subprocess
import sys
import tempfile
from pathlib import Path


checker = Path(__file__).with_name("check-docs.py").resolve()
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "Guide.md").write_text(
        "````md\n```\n# Example only\n[Ignore](missing.md)\n````\n"
        "~~~\n[Ignore](another-missing.md)\n~~~\n"
        "> ```md\n> [Ignore](quote-missing.md)\n> ```\n\n"
        "10. Example:\n\n    ~~~\n    [Ignore](list-missing.md)\n    ~~~\n\n"
        "## Getting started ##\n",
        encoding="utf-8",
    )
    (root / "Guide(v2).md").write_text("# Reference\n", encoding="utf-8")
    (root / "Guide notes.md").write_text("# Notes\n", encoding="utf-8")
    page = root / "README.md"
    page.touch()
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    for link, diagnostic in [
        ("[Guide](Guide.md#getting-started)", None),
        ("[Guide](guide.md#getting-started)", "no tracked file guide.md"),
        ("[Guide](Guide.md#Getting-Started)", "missing heading Guide.md#Getting-Started"),
        ("[Guide](Guide.md#example-only)", "missing heading Guide.md#example-only"),
        ("[Guide](Guide(v2).md#reference)", None),
        ("[Guide](Guide(v2).md#absent)", "missing heading Guide(v2).md#absent"),
        ('[Guide](Guide(v2).md#reference "Guide")', None),
        ('[Guide](Missing(v2).md "Guide")', "no tracked file Missing(v2).md"),
        ('[Guide]( Missing(v2).md "Guide")', "no tracked file Missing(v2).md"),
        ("[Guide](after-fence.md)", "no tracked file after-fence.md"),
        ("[See [draft]](missing.md)", "no tracked file missing.md"),
        ('[Guide](Guide.md "See [draft](missing.md)")', None),
        (r"[See \] draft](missing.md)", "no tracked file missing.md"),
        (r"\[draft](missing.md)", None),
        ('[Guide](Guide.md "See [draft](ignore.md)") [Next](missing.md)', "no tracked file missing.md"),
        ("`[Missing](missing.md)`", None),
        ("``literal ` [Missing](missing.md)`` [Next](missing.md)", "no tracked file missing.md"),
        ("[Guide `]`](Guide.md)", None),
        ("[Guide `]`](missing.md)", "no tracked file missing.md"),
        ("`unclosed [Guide](missing.md)", "no tracked file missing.md"),
        (r"[Guide](Guide\(v2\).md)", None),
        (r"[Guide](Guide\(v2\).md#absent)", "missing heading Guide(v2).md#absent"),
        (r"[Guide](missing\).md)", "no tracked file missing).md"),
        (r"[Guide](Guide.md#getting\-started)", None),
        ("[Guide](<Guide.md>)", None),
        ("[Guide](<Guide notes.md>)", None),
        ('[Guide](<Missing guide.md> "Guide")', "no tracked file Missing guide.md"),
        (r"[Guide](<Missing \> guide.md>)", "no tracked file Missing > guide.md"),
        ("Example ``open\n[Ignore](inner.md) `\nclose`` [Next](after.md)", "no tracked file after.md"),
        ("Example `open\n\n[Next](after.md) literal `", "no tracked file after.md"),
        ("Unmatched `\n***\n[Next](after-break.md) `", "no tracked file after-break.md"),
        ("Heading `\n====\n[Next](after-heading.md) `", "no tracked file after-heading.md"),
        ("Unmatched `\n##\n[Next](after-empty.md) `", "no tracked file after-empty.md"),
        ("##\n##\n[Next](#-1)", "missing heading README.md#-1"),
        ("Heading `\n-\n[Next](after-heading.md) `", "no tracked file after-heading.md"),
        ("Heading `\n--\n[Next](after-heading.md) `", "no tracked file after-heading.md"),
        ("Unmatched `\n---\n[Next](after-break.md) `", "no tracked file after-break.md"),
        ("Unmatched `\n___\n[Next](after-break.md) `", "no tracked file after-break.md"),
        ("Unmatched `\n  * * * *\n[Next](after-break.md) `", "no tracked file after-break.md"),
        ("Example `open\n__\n[Ignore](inner.md) close`", None),
        ("```\n_ _ _\n[Ignore](inside.md)\n```\n[Next](after.md)", "no tracked file after.md"),
    ]:
        page.write_text(
            "- ```md\n  > [Ignore](inside-fence.md)\n  ```\n\n"
            f"{link}\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [sys.executable, "-I", checker], cwd=root, text=True, capture_output=True
        )
        last_line = 4 + len(link.splitlines())
        if diagnostic is None:
            result.check_returncode()
        elif result.returncode != 1 or result.stderr.strip() != f"README.md:{last_line}: {diagnostic}":
            raise SystemExit(f"Unexpected result for {link}: {result}")
        print(f"PASS {link!r}: {diagnostic or 'valid'}")
