from __future__ import annotations

import ast
import io
import json
import re
import sys
import tokenize
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

SLASH_LANGUAGES = {
    ".swift": "swift",
    ".metal": "c",
    ".h": "c",
    ".m": "c",
    ".mm": "c",
    ".c": "c",
    ".cc": "c",
    ".cpp": "c",
    ".hpp": "c",
    ".ts": "js",
    ".tsx": "js",
    ".js": "js",
    ".jsx": "js",
    ".mjs": "js",
    ".cjs": "js",
    ".mts": "js",
    ".cts": "js",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".java": "kotlin",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".dart": "c",
    ".scss": "scss",
    ".less": "scss",
}
OTHER_LANGUAGES = {
    ".css": "css",
    ".py": "python",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
}
NESTING_BLOCKS = {"swift", "kotlin", "rust"}
JS_REGEX_KEYWORDS = {"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do",
                     "else", "yield", "await"}
JS_DIVISION_ENDINGS = set(")]") | set("0123456789")

KEEP = re.compile(
    r"https?://|\bFB\d{7,9}\b|rdar://|swiftlint:|swift-format-ignore|swift-tools-version|sourcery:|periphery:"
    r"|[Cc]opyright|SPDX-License-Identifier|\bLicen[cs]ed\b"
    r"|^///\s*<(reference|amd-module)\b|\bgo:\w+|[#@]__PURE__|webpack\w+:|@vite-ignore|@ts-check|@jsx\w*"
    r"|@(vitest|jest)-environment|\bpragma:|\bshellcheck\s+(source|shell|external-sources)="
)
SUPPRESSION = re.compile(
    r"swiftlint:disable|swift-format-ignore|eslint-disable|biome-ignore|@ts-ignore"
    r"|@ts-expect-error|@ts-nocheck|\bnoqa\b|type:\s*ignore|pyright:\s*ignore"
    r"|shellcheck\s+disable|prettier-ignore|istanbul\s+ignore|c8\s+ignore|ruff:\s*noqa"
    r"|\bNOLINT|\bnolint\b|\blint:ignore\b"
)
ATTRIBUTE_SUPPRESSION = {
    "rust": re.compile(r"#!?\[\s*(?:allow|expect)\s*\("),
    "kotlin": re.compile(r"@(?:file:)?Suppress(?:Warnings)?\b"),
    "csharp": re.compile(r"#pragma\s+warning\s+disable\b|\[\s*(?:assembly:\s*)?SuppressMessage\b"),
    "c": re.compile(r"#pragma\s+(?:clang|GCC)\s+diagnostic\s+ignored\b"),
}
PYTHON_PRAGMA = re.compile(r"^#\s*(-\*-.*coding|coding[:=]|fmt:\s*(on|off|skip))")
SCRIPT_METADATA = re.compile(r"^# /// [a-zA-Z0-9-]+\n(?:#(?: .*)?\n)+?# ///$", re.MULTILINE)

TYPE_SUFFIX = re.compile(r"(Manager|Helpers?|Utils?|Utility|Utilities|Processor|Wrapper|Impl|Misc|Stuff|Thing)$")
HYPE = re.compile(
    r"^(Enhanced|Advanced|Improved|Better|Modern|New|My|Smart)[A-Z0-9_]"
    r"|^(enhanced|advanced|improved|better|modern|smart)([A-Z0-9]|_[a-z])"
)
TYPE_VERSION = re.compile(r"[a-z]V\d+$")
VAGUE = re.compile(
    r"^(tmp|temp|obj|foo|baz|stuff|thing|things|doStuff|doWork|doIt|handleData|processData"
    r"|performAction|myVar|do_stuff|do_work|handle_data|process_data|perform_action|my_var)$"
    r"|^(data|result|item|value|info|obj|temp|tmp|str|arr|list|dict)_?\d+$"
)
GRAB_BAG = re.compile(r"^(utils?|helpers?|misc|common|stuff|constants|globals|extensions|.*(Utils?|Helpers?))$", re.I)

ROLES = ("type", "function", "value")
DECLARATIONS = {
    "swift": (
        r"\b(?:class|struct|enum|actor|protocol|typealias)\s+([A-Za-z_]\w*)",
        r"\bfunc\s+([A-Za-z_]\w*)",
        r"\b(?:let|var)\s+([A-Za-z_]\w*)",
    ),
    "js": (
        r"\b(?:class|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
        r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)",
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)",
    ),
    "kotlin": (
        r"\b(?:class|interface|object|enum|record)\s+([A-Za-z_]\w*)",
        r"\bfun\s+(?:<[^>]*>\s*)?([A-Za-z_]\w*)",
        r"\b(?:val|var)\s+([A-Za-z_]\w*)",
    ),
    "csharp": (
        r"\b(?:class|interface|struct|enum|record)\s+([A-Za-z_]\w*)",
        r"\b(?:void|Task|bool|int|string)\s+([A-Za-z_]\w*)\s*\(",
        r"\bvar\s+([A-Za-z_]\w*)",
    ),
    "go": (
        r"\btype\s+([A-Za-z_]\w*)",
        r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)",
        r"\b(?:var|const)\s+([A-Za-z_]\w*)",
    ),
    "rust": (
        r"\b(?:struct|enum|trait|type)\s+([A-Za-z_]\w*)",
        r"\bfn\s+([A-Za-z_]\w*)",
        r"\blet\s+(?:mut\s+)?([A-Za-z_]\w*)",
    ),
    "c": (r"(?:\b(?:struct|enum|class|union)|@(?:interface|protocol))\s+([A-Za-z_]\w*)", None, None),
    "python": (
        r"^[ \t]*class\s+([A-Za-z_]\w*)",
        r"^[ \t]*(?:async\s+)?def\s+([A-Za-z_]\w*)",
        r"^[ \t]*([A-Za-z_]\w*)\s*(?::[^=\n]+)?=(?!=)",
    ),
    "shell": (
        None,
        r"^[ \t]*(?:function\s+)?([A-Za-z_]\w*)\s*\(\)",
        r"^[ \t]*(?:local\s+|export\s+|readonly\s+)?([A-Za-z_]\w*)=",
    ),
}

FIX_COMMENT = (
    "delete it and let the code say it: a name, a type, an assertion or a test. "
    "A comment that justifies a workaround marks a wrong fix, so fix the cause"
)
FIX_DOC = "move the fact into the code (a unit in the name or type, a rule in a test), then delete it"
FIX_SUPPRESSION = "fix the code instead; if the rule is wrong here, say why in your report"
FIX_TYPE = (
    "name it for what it is in the domain (the project's Words list); "
    "split a grab-bag by responsibility"
)
FIX_HYPE = "drop the hype or time word; say what makes it different, or replace the old one"
FIX_VAGUE = "name the value for its role in the domain"
FIX_FILE = "name the file after its one main type or concept; move each piece next to what uses it"


@dataclass
class Comment:
    line: int
    column: int
    end_line: int
    start: int
    end: int
    text: str
    doc: bool
    sole: bool = False


@dataclass
class Finding:
    line: int
    kind: str
    text: str
    fix: str


Span = tuple[int, int]


def language(path: str | Path) -> str | None:
    suffix = Path(path).suffix.lower()
    return SLASH_LANGUAGES.get(suffix) or OTHER_LANGUAGES.get(suffix)


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(text):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _position(starts: list[int], offset: int) -> tuple[int, int]:
    low, high = 0, len(starts) - 1
    while low < high:
        middle = (low + high + 1) // 2
        if starts[middle] <= offset:
            low = middle
        else:
            high = middle - 1
    return low + 1, offset - starts[low] + 1


def _make_comment(starts: list[int], start: int, end: int, text: str, doc: bool) -> Comment:
    line, column = _position(starts, start)
    end_line, _ = _position(starts, max(start, end - 1))
    return Comment(line, column, end_line, start, end, text[start:end], doc)


def _quoted_end(text: str, index: int, quote: str, multiline: bool, escapes: bool = True) -> int:
    position, length = index + 1, len(text)
    while position < length:
        char = text[position]
        if char == "\\" and escapes:
            position += 2
            continue
        if char == quote:
            return position + 1
        if char == "\n" and not multiline:
            return position
        position += 1
    return length


def _raw_end(text: str, quote_at: int, hashes: int) -> int:
    multiline = text.startswith('"""', quote_at)
    closer = ('"""' if multiline else '"') + "#" * hashes
    end = text.find(closer, quote_at + (3 if multiline else 1))
    return len(text) if end < 0 else end + len(closer)


def _swift_string_end(text: str, index: int) -> int | None:
    char = text[index]
    if char == "#":
        quote_at = index
        while quote_at < len(text) and text[quote_at] == "#":
            quote_at += 1
        return _raw_end(text, quote_at, quote_at - index) if text.startswith('"', quote_at) else None
    if text.startswith('"""', index):
        end = text.find('"""', index + 3)
        return len(text) if end < 0 else end + 3
    return _quoted_end(text, index, '"', multiline=False) if char == '"' else None


def _js_regex_allowed(text: str, index: int) -> bool:
    before = text[:index].rstrip()
    if not before:
        return True
    last = before[-1]
    if last.isalnum() or last in "_$":
        word = re.search(r"[A-Za-z_$][\w$]*$", before)
        return bool(word and word.group(0) in JS_REGEX_KEYWORDS)
    return last not in JS_DIVISION_ENDINGS


def _js_regex_end(text: str, index: int) -> int | None:
    position, in_class, length = index + 1, False, len(text)
    while position < length:
        char = text[position]
        if char == "\n":
            return None
        if char == "\\":
            position += 2
            continue
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            position += 1
            while position < length and text[position].isalpha():
                position += 1
            return position
        position += 1
    return None


def _rust_string_end(text: str, index: int) -> int | None:
    char = text[index]
    previous = text[index - 1] if index else ""
    raw_prefix = 2 if text.startswith("br", index) else 1 if char == "r" else 0
    if raw_prefix and not (previous.isalnum() or previous == "_"):
        quote_at = index + raw_prefix
        while quote_at < len(text) and text[quote_at] == "#":
            quote_at += 1
        if text.startswith('"', quote_at):
            return _raw_end(text, quote_at, quote_at - index - raw_prefix)
    return _quoted_end(text, index, '"', multiline=True) if char == '"' else None


def _plain_string_end(text: str, index: int) -> int | None:
    return _quoted_end(text, index, text[index], multiline=False) if text[index] in "\"'" else None


def _js_string_end(text: str, index: int) -> int | None:
    if text[index] == "`":
        return _quoted_end(text, index, "`", multiline=True)
    if text[index] == "/" and text[index + 1 : index + 2] not in "/*" and _js_regex_allowed(text, index):
        return _js_regex_end(text, index)
    return _plain_string_end(text, index)


def _go_string_end(text: str, index: int) -> int | None:
    if text[index] == "`":
        return _quoted_end(text, index, "`", multiline=True, escapes=False)
    return _plain_string_end(text, index)


def _kotlin_string_end(text: str, index: int) -> int | None:
    if not text.startswith('"""', index):
        return _plain_string_end(text, index)
    end = text.find('"""', index + 3)
    return len(text) if end < 0 else end + 3


def _csharp_string_end(text: str, index: int) -> int | None:
    if not text.startswith('@"', index):
        return _plain_string_end(text, index)
    position = index + 2
    while position < len(text):
        if text.startswith('""', position):
            position += 2
        elif text[position] == '"':
            return position + 1
        else:
            position += 1
    return len(text)


def _css_string_end(text: str, index: int) -> int | None:
    if not text.startswith("url(", index):
        return _plain_string_end(text, index)
    end = text.find(")", index)
    return len(text) if end < 0 else end + 1


STRING_ENDS = {
    "swift": _swift_string_end,
    "js": _js_string_end,
    "go": _go_string_end,
    "rust": _rust_string_end,
    "kotlin": _kotlin_string_end,
    "csharp": _csharp_string_end,
    "scss": _css_string_end,
    "css": _css_string_end,
}


def _string_end(text: str, index: int, lang: str) -> int | None:
    return STRING_ENDS.get(lang, _plain_string_end)(text, index)


def _block_end(text: str, index: int, lang: str) -> int:
    depth, position, length = 1, index + 2, len(text)
    while position < length:
        if lang in NESTING_BLOCKS and text.startswith("/*", position):
            depth += 1
            position += 2
            continue
        if text.startswith("*/", position):
            depth -= 1
            position += 2
            if depth == 0:
                return position
            continue
        position += 1
    return length


def _is_doc(body: str, lang: str) -> bool:
    if lang == "css":
        return False
    if body.startswith("///") and not body.startswith("////"):
        return True
    if lang == "rust" and body.startswith("//!"):
        return True
    return body.startswith("/**") and not body.startswith("/**/")


def _scan_slash(text: str, lang: str) -> tuple[list[Comment], list[Span]]:
    starts = _line_starts(text)
    comments: list[Comment] = []
    strings: list[Span] = []
    line_comments = lang != "css"
    index, length = 0, len(text)
    while index < length:
        char = text[index]
        if char == "/" and index + 1 < length and text[index + 1] in "/*":
            if text[index + 1] == "*":
                end = _block_end(text, index, lang)
            elif line_comments:
                end = text.find("\n", index)
                end = length if end < 0 else end
            else:
                index += 1
                continue
            comments.append(_make_comment(starts, index, end, text, _is_doc(text[index:end], lang)))
            index = end
            continue
        string_end = _string_end(text, index, lang)
        if string_end is not None and string_end > index:
            strings.append((index, string_end))
            index = string_end
            continue
        index += 1
    return comments, strings


def _scan_shell(text: str) -> tuple[list[Comment], list[Span]]:
    starts = _line_starts(text)
    comments: list[Comment] = []
    strings: list[Span] = []
    pending_heredocs: list[tuple[str, bool]] = []
    index, length = 0, len(text)
    while index < length:
        char = text[index]
        if char == "\n" and pending_heredocs:
            terminator, dashed = pending_heredocs.pop(0)
            body_start = index + 1
            index = _heredoc_end(text, body_start, terminator, dashed)
            strings.append((body_start, index))
            continue
        if char == "\\":
            index += 2
            continue
        if char in "\"'" or (char == "$" and text.startswith("$'", index)):
            quote_start = index + (1 if char == "$" else 0)
            quote = text[quote_start]
            end = _quoted_end(text, quote_start, quote, multiline=True, escapes=quote == '"' or char == "$")
            strings.append((index, end))
            index = end
            continue
        if text.startswith("<<", index) and not text.startswith("<<<", index):
            marker = re.match(r"<<(-?)\s*(['\"]?)([A-Za-z_]\w*)\2", text[index:])
            if marker:
                pending_heredocs.append((marker.group(3), bool(marker.group(1))))
                index += marker.end()
                continue
        if char == "#":
            previous = text[index - 1] if index else "\n"
            if previous in " \t\n;|&(":
                end = text.find("\n", index)
                end = length if end < 0 else end
                comments.append(_make_comment(starts, index, end, text, False))
                index = end
                continue
        index += 1
    return comments, strings


def _heredoc_end(text: str, index: int, terminator: str, dashed: bool) -> int:
    position = index
    while position < len(text):
        end = text.find("\n", position)
        end = len(text) if end < 0 else end
        line = text[position:end]
        if (line.strip() if dashed else line.rstrip("\r")) == terminator:
            return end
        position = end + 1
    return len(text)


def _scan_python(text: str) -> tuple[list[Comment], list[Span]] | None:
    starts = _line_starts(text)
    metadata = [match.span() for match in SCRIPT_METADATA.finditer(text)]
    comments: list[Comment] = []
    strings: list[Span] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type not in (tokenize.COMMENT, tokenize.STRING):
                continue
            start = starts[token.start[0] - 1] + token.start[1]
            end = starts[token.end[0] - 1] + token.end[1]
            if any(first <= start < last for first, last in metadata):
                continue
            if token.type == tokenize.COMMENT:
                comments.append(_make_comment(starts, start, end, text, False))
            else:
                strings.append((start, end))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    comments.extend(_python_docstrings(text, starts))
    return sorted(comments, key=lambda comment: comment.start), strings


def _python_docstrings(text: str, starts: list[int]) -> list[Comment]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    found: list[Comment] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        first = body[0] if body else None
        if not (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)):
            continue
        if not isinstance(first.value.value, str):
            continue
        last_line = getattr(first, "end_lineno", None) or first.lineno
        start = starts[first.lineno - 1] + first.col_offset
        end = starts[last_line - 1] + (getattr(first, "end_col_offset", None) or 0)
        comment = _make_comment(starts, start, end, text, True)
        comment.sole = len(body) == 1 and not isinstance(node, ast.Module)
        found.append(comment)
    return found


def _scan_hash_fallback(text: str) -> tuple[list[Comment], list[Span]]:
    starts = _line_starts(text)
    comments: list[Comment] = []
    for number, line in enumerate(text.split("\n"), start=1):
        quote: str | None = None
        for column, char in enumerate(line):
            if quote:
                quote = None if char == quote else quote
            elif char in "\"'":
                quote = char
            elif char == "#":
                start = starts[number - 1] + column
                comments.append(_make_comment(starts, start, start + len(line) - column, text, False))
                break
    return comments, []


def scan_text(text: str, lang: str) -> tuple[list[Comment], list[Span]]:
    if lang == "python":
        return _scan_python(text) or _scan_hash_fallback(text)
    if lang == "shell":
        return _scan_shell(text)
    return _scan_slash(text, lang)


def comments(text: str, lang: str) -> list[Comment]:
    return scan_text(text, lang)[0]


def classify(comment: Comment, lang: str) -> str:
    body = comment.text
    if comment.line == 1 and body.startswith("#!"):
        return "keep"
    if lang == "python" and PYTHON_PRAGMA.match(body):
        return "keep"
    if SUPPRESSION.search(body):
        return "suppression"
    if KEEP.search(body):
        return "keep"
    return "doc" if comment.doc else "comment"


def masked(text: str, lang: str) -> str:
    found, strings = scan_text(text, lang)
    characters = list(text)
    for start, end in [(comment.start, comment.end) for comment in found] + strings:
        for position in range(start, min(end, len(characters))):
            if characters[position] != "\n":
                characters[position] = " "
    return "".join(characters)


def _name_findings(name: str, line: int, role: str) -> Iterable[Finding]:
    if role == "type" and TYPE_SUFFIX.search(name):
        yield Finding(line, "name", name, FIX_TYPE)
    elif HYPE.search(name) or (role == "type" and TYPE_VERSION.search(name)):
        yield Finding(line, "name", name, FIX_HYPE)
    elif role != "type" and VAGUE.search(name):
        yield Finding(line, "name", name, FIX_VAGUE)


def names(text: str, lang: str) -> list[Finding]:
    patterns = DECLARATIONS.get(lang)
    if not patterns:
        return []
    code = masked(text, lang)
    starts = _line_starts(code)
    found: list[Finding] = []
    for index, pattern in enumerate(patterns):
        if pattern is None:
            continue
        role = ROLES[index]
        for match in re.finditer(pattern, code, re.M):
            line, _ = _position(starts, match.start(1))
            found.extend(_name_findings(match.group(1), line, role))
    return sorted(found, key=lambda finding: finding.line)


def attribute_suppressions(text: str, lang: str) -> list[Finding]:
    pattern = ATTRIBUTE_SUPPRESSION.get(lang)
    if pattern is None:
        return []
    code = masked(text, lang)
    starts = _line_starts(code)
    lines = text.split("\n")
    found: list[Finding] = []
    for match in pattern.finditer(code):
        line, _ = _position(starts, match.start())
        found.append(Finding(line, "suppression", _first_line(lines[line - 1]), FIX_SUPPRESSION))
    return found


def grab_bag(path: str | Path) -> bool:
    return bool(GRAB_BAG.match(Path(path).stem))


def _first_line(text: str) -> str:
    first = text.strip().split("\n", 1)[0].strip()
    return first if len(first) <= 120 else first[:117] + "..."


def findings(text: str, lang: str, docs_allowed: bool = False) -> list[Finding]:
    found: list[Finding] = []
    for comment in comments(text, lang):
        kind = classify(comment, lang)
        if kind == "comment":
            found.append(Finding(comment.line, "comment", _first_line(comment.text), FIX_COMMENT))
        elif kind == "doc" and not docs_allowed:
            found.append(Finding(comment.line, "doc", _first_line(comment.text), FIX_DOC))
        elif kind == "suppression":
            found.append(Finding(comment.line, "suppression", _first_line(comment.text), FIX_SUPPRESSION))
    found.extend(attribute_suppressions(text, lang))
    found.extend(names(text, lang))
    return sorted(found, key=lambda finding: (finding.line, finding.kind))


def _key(finding: Finding) -> tuple[str, str]:
    return finding.kind, re.sub(r"\s+", " ", finding.text.strip())


def added(old: str, new: str, lang: str, docs_allowed: bool = False) -> list[Finding]:
    before = Counter(_key(finding) for finding in findings(old, lang, docs_allowed))
    result: list[Finding] = []
    for finding in findings(new, lang, docs_allowed):
        key = _key(finding)
        if before[key] > 0:
            before[key] -= 1
            continue
        result.append(finding)
    return result


def removable_comments(text: str, lang: str, docs_allowed: bool = False) -> list[Comment]:
    keep_docs = docs_allowed or (lang == "python" and "__doc__" in text)
    doomed = []
    for comment in comments(text, lang):
        kind = classify(comment, lang)
        if kind == "comment" or (kind == "doc" and not keep_docs and not comment.sole):
            doomed.append(comment)
    return doomed


def remove_spans(text: str, spans: list[Span]) -> str:
    pieces, cursor = [], 0
    for start, end in sorted(spans):
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end < 0 else line_end
        before = text[line_start:start]
        if not before.strip() and not text[end:line_end].strip():
            removal_start, removal_end = line_start, min(line_end + 1, len(text))
        else:
            removal_start, removal_end = start - (len(before) - len(before.rstrip())), end
        if removal_start < cursor:
            continue
        pieces.append(text[cursor:removal_start])
        cursor = removal_end
    pieces.append(text[cursor:])
    return _tidy_blank_lines("".join(pieces))


def strip(text: str, lang: str, docs_allowed: bool = False, positions: set[int] | None = None) -> tuple[str, int]:
    doomed = [comment for comment in removable_comments(text, lang, docs_allowed)
              if positions is None or comment.line in positions]
    if not doomed:
        return text, 0
    return remove_spans(text, [(comment.start, comment.end) for comment in doomed]), len(doomed)


def _tidy_blank_lines(text: str) -> str:
    text = re.sub(r"\A(?:[ \t]*\n)+", "", text)
    return re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", text)


def confirmed_python_spans(text: str, docs_allowed: bool = False) -> list[Span] | None:
    if _scan_python(text) is None:
        return None
    return [(comment.start, comment.end) for comment in removable_comments(text, "python", docs_allowed)]


def main(arguments: list[str]) -> int:
    docs_allowed = "--docs-allowed" in arguments
    as_json = "--json" in arguments
    paths = [argument for argument in arguments if not argument.startswith("--")]
    if "--python-spans" in arguments:
        spans = {path: confirmed_python_spans(Path(path).read_text(encoding="utf-8"), docs_allowed) for path in paths}
        print(json.dumps(spans))
        return 0
    report: list[dict[str, object]] = []
    for path in paths:
        lang = language(path)
        if lang is None:
            continue
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        for finding in findings(text, lang, docs_allowed):
            report.append({"path": path, **asdict(finding)})
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        for item in report:
            print(f"{item['path']}:{item['line']}: {item['kind']}: {item['text']} -> {item['fix']}")
    return 1 if report else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
