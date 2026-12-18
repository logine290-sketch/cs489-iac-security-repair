"""Small HCL helpers: locate, replace and relate top-level Terraform blocks.

Only block boundaries are parsed here (strings, templates, comments and heredocs
are skipped correctly). Full syntax checking is done with python-hcl2 in verify.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


class HclError(ValueError):
    """Raised when text cannot be split into top-level blocks."""


@dataclass(frozen=True)
class Block:
    kind: str
    labels: tuple[str, ...]
    start: int
    end: int
    text: str
    start_line: int
    end_line: int

    @property
    def address(self) -> str:
        if self.kind == "resource" and len(self.labels) == 2:
            return ".".join(self.labels)
        return ".".join((self.kind, *self.labels))


_HEADER = re.compile(r'([A-Za-z_][\w-]*)((?:[ \t]+(?:"[^"\n]*"|[A-Za-z_][\w-]*))*)[ \t]*\{')
_LABEL = re.compile(r'"[^"\n]*"|[A-Za-z_][\w-]*')
_HEREDOC = re.compile(r"<<-?([A-Za-z_][\w-]*)[ \t]*\r?\n")
_REFERENCE = re.compile(
    r"\b(data\.[a-z0-9_]+\.[A-Za-z_][\w-]*"
    r"|(?:var|local|module)\.[A-Za-z_][\w-]*"
    r"|(?:aws|random|tls|null)_[a-z0-9_]+\.[A-Za-z_][\w-]*)"
)


def _skip_string(s: str, i: int) -> int:
    n = len(s)
    i += 1
    while i < n:
        if s[i] == "\\":
            i += 2
        elif s.startswith(("$${", "%%{"), i):
            i += 3
        elif s.startswith(("${", "%{"), i):
            i = _skip_braces(s, i + 1)
        elif s[i] == '"':
            return i + 1
        elif s[i] == "\n":
            raise HclError("line break inside a quoted string")
        else:
            i += 1
    raise HclError("unterminated string")


def _skip_comment(s: str, i: int) -> int | None:
    if s[i] == "#" or s.startswith("//", i):
        j = s.find("\n", i)
        return len(s) if j < 0 else j
    if s.startswith("/*", i):
        j = s.find("*/", i + 2)
        if j < 0:
            raise HclError("unterminated comment")
        return j + 2
    return None


def _skip_heredoc(s: str, i: int) -> int | None:
    m = _HEREDOC.match(s, i)
    if not m:
        return None
    close = re.compile(r"^[ \t]*" + re.escape(m.group(1)) + r"[ \t]*\r?$", re.M)
    end = close.search(s, m.end())
    if not end:
        raise HclError(f"heredoc {m.group(1)} is not closed")
    return end.end()


def _skip_braces(s: str, i: int) -> int:
    """Return the index just after the brace that closes s[i] == '{'."""
    depth, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            i = _skip_string(s, i)
            continue
        if c in "#/":
            j = _skip_comment(s, i)
            if j is not None:
                i = j
                continue
        if c == "<":
            j = _skip_heredoc(s, i)
            if j is not None:
                i = j
                continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise HclError("unbalanced braces")


def blocks(text: str) -> list[Block]:
    """Split Terraform source into its top-level blocks."""
    out: list[Block] = []
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        j = _skip_comment(text, i)
        if j is not None:
            i = j
            continue
        m = _HEADER.match(text, i)
        if not m:
            line = text.count("\n", 0, i) + 1
            raise HclError(f"line {line}: expected a Terraform block")
        end = _skip_braces(text, m.end() - 1)
        labels = tuple(p.strip('"') for p in _LABEL.findall(m.group(2)))
        out.append(Block(m.group(1), labels, i, end, text[i:end],
                         text.count("\n", 0, i) + 1, text.count("\n", 0, end) + 1))
        i = end
    return out


def normalise_address(address: str) -> str:
    """'module.x.aws_s3_bucket.b[0]' -> 'aws_s3_bucket.b' (keeps a data. prefix)."""
    address = re.sub(r"\[[^\]]*\]", "", address or "")
    parts = address.split(".")
    while len(parts) > 2 and parts[0] == "module":
        parts = parts[2:]
    return ".".join(parts[:3] if parts and parts[0] == "data" else parts[:2])


def find_block(text: str, address: str) -> Block | None:
    wanted = normalise_address(address)
    return next((b for b in blocks(text) if b.address == wanted), None)


def address_at_line(text: str, line: int) -> str | None:
    return next((b.address for b in blocks(text) if b.start_line <= line <= b.end_line), None)


def replace_block(text: str, address: str, new_code: str) -> str:
    block = find_block(text, address)
    if block is None:
        raise HclError(f"block {address} not found")
    return text[:block.start] + new_code.strip() + text[block.end:]


def references(code: str) -> list[str]:
    """Addresses mentioned inside a block, in order of appearance."""
    return list(dict.fromkeys(_REFERENCE.findall(code)))


def related_blocks(directory: Path, address: str, code: str, limit: int = 8) -> list[tuple[str, Block]]:
    """Blocks in the same module that this block uses, then blocks that use it."""
    wanted = set(references(code))
    address = normalise_address(address)
    uses, used_by = [], []
    for path in sorted(directory.glob("*.tf")):
        try:
            found = blocks(path.read_text(encoding="utf-8"))
        except HclError:
            continue
        for b in found:
            name = {"variable": "var." + ".".join(b.labels)}.get(b.kind, b.address)
            if b.address == address:
                continue
            if name in wanted:
                uses.append((path.name, b))
            elif address in references(b.text):
                used_by.append((path.name, b))
    return (uses + used_by)[:limit]
