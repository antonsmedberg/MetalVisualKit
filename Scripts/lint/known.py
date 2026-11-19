#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import NamedTuple

BASELINE = Path(".lint-baseline.json")
LINE_FINDING = re.compile(
    r"^(?P<path>[^:\s][^:\n]*):(?:cell (?P<cell>\d+):)?(?P<line>\d+):(?:\d+:)? (?P<message>.+)$"
)
ACTION_FINDING = re.compile(
    r"^::(?:error|warning|notice) title=(?P<rule>[^,]*),file=(?P<path>[^,]+),line=(?P<line>\d+)[^:]*::(?P<message>.*)$"
)
ACTION_ESCAPES = (("%2C", ","), ("%3A", ":"), ("%0A", "\n"), ("%0D", "\r"), ("%25", "%"))
NUMBER = re.compile(r"\b\d+\b")
MODES = ("", "record", "shrink")
BATCH = 200
ALREADY_RECORDED = 65
USAGE = "usage: [LINT_BASELINE=record|shrink] known.py <label> [--files0 | --in <folder>] -- <command>...\n"

Identity = tuple[str, str, str]


class Finding(NamedTuple):
    identity: Identity
    shown: str


class Request(NamedTuple):
    label: str
    command: list[str]
    batches: list[list[str]]
    folder: str
    mode: str


class Outcome(NamedTuple):
    found: list[Finding]
    unplaced: list[str]
    failure: int
    unexplained: str


def source_line(path: str, line: int, sources: dict[str, list[str]]) -> str:
    if path not in sources:
        sources[path] = Path(path).read_text(encoding="utf-8", errors="replace").split("\n")
    lines = sources[path]
    return lines[line - 1].strip() if 0 < line <= len(lines) else ""


def placed(named: str, folder: str) -> str | None:
    for candidate in (Path(folder) / named, Path(named)):
        path = os.path.relpath(os.path.realpath(candidate), os.path.realpath(os.curdir))
        if Path(path).is_file():
            return path
    return None


def unescaped(text: str) -> str:
    for escape, character in ACTION_ESCAPES:
        text = text.replace(escape, character)
    return text


def finding_at(path: str, match: re.Match[str], sources: dict[str, list[str]]) -> Finding:
    parts = match.groupdict()
    line = int(parts["line"])
    message = f"{parts['rule']}: {parts['message']}" if "rule" in parts else parts["message"]
    spot = f"cell {parts['cell']}:{line}" if parts.get("cell") else str(line)
    anchor = spot if parts.get("cell") else source_line(path, line, sources)
    lasting = NUMBER.sub("#", message.split(" -> ")[0].replace(" [*]", ""))
    digest = hashlib.sha256(anchor.encode()).hexdigest()[:12]
    return Finding((path, digest, lasting), f"{path}:{spot}: {message}")


def findings_in(output: str, folder: str, sources: dict[str, list[str]]) -> tuple[list[Finding], list[str]]:
    found: list[Finding] = []
    unplaced: list[str] = []
    for shown in output.splitlines():
        action = ACTION_FINDING.match(shown)
        match = action or LINE_FINDING.match(shown)
        if not match:
            continue
        path = placed(unescaped(match["path"]) if action else match["path"], folder)
        if path is None:
            unplaced.append(shown)
        else:
            found.append(finding_at(path, match, sources))
    return found, unplaced


def run_batches(request: Request) -> Outcome | None:
    found: list[Finding] = []
    unplaced: list[str] = []
    sources: dict[str, list[str]] = {}
    failure, unexplained = 0, ""
    for batch in request.batches:
        try:
            done = subprocess.run(
                [*request.command, *batch],
                cwd=request.folder,
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
            )
        except FileNotFoundError:
            return None
        output = done.stdout + done.stderr
        placed_here, unplaced_here = findings_in(output, request.folder, sources)
        if done.returncode != 0 and not placed_here and not unplaced_here:
            failure, unexplained = done.returncode, unexplained + output
        found += placed_here
        unplaced += unplaced_here
    return Outcome(found, unplaced, failure, unexplained)


def recorded_findings() -> dict[str, list[list[str]]]:
    return json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}


def known_for(request: Request, found: list[Finding]) -> Counter[Identity] | None:
    recorded = recorded_findings()
    if request.mode == "record" and request.label in recorded:
        return None
    known = Counter((path, digest, message) for path, digest, message in recorded.get(request.label, []))
    if request.mode:
        current = Counter(finding.identity for finding in found)
        known = current if request.mode == "record" else current & known
        recorded[request.label] = sorted(list(identity) for identity in known.elements())
        text = json.dumps(dict(sorted(recorded.items())), indent=1, ensure_ascii=False)
        BASELINE.write_text(text + "\n", encoding="utf-8")
    return known


def report(request: Request, found: list[Finding]) -> int:
    unmatched = known_for(request, found)
    if unmatched is None:
        sys.stderr.write(
            f"{request.label}: findings are already recorded in {BASELINE}; it only shrinks "
            "(LINT_BASELINE=shrink), so fix a new finding instead of recording it\n"
        )
        return ALREADY_RECORDED
    fresh = []
    for finding in found:
        if unmatched[finding.identity] > 0:
            unmatched[finding.identity] -= 1
        else:
            fresh.append(finding)
    gone = sum(unmatched.values())
    sys.stdout.write("".join(f"{finding.shown}\n" for finding in fresh))
    if fresh:
        known = len(found) - len(fresh)
        sys.stdout.write(f"{request.label}: {len(fresh)} new finding(s); {known} known ones are in {BASELINE}\n")
    if gone:
        sys.stderr.write(
            f"{request.label}: {gone} known finding(s) are gone; "
            f"LINT_BASELINE=shrink scripts/lint.sh drops them from {BASELINE}\n"
        )
    return 1 if fresh else 0


def request_from(arguments: list[str]) -> Request | None:
    mode = os.environ.get("LINT_BASELINE", "")
    if "--" not in arguments[1:] or arguments[0].startswith("-") or mode not in MODES:
        return None
    split = arguments.index("--")
    options, command = arguments[1:split], arguments[split + 1 :]
    folder = options[1] if len(options) == 2 and options[0] == "--in" else "."
    plain = options in ([], ["--files0"])
    if not command or plain == (folder != ".") or not Path(folder).is_dir():
        return None
    batches: list[list[str]] = [[]]
    if options == ["--files0"]:
        names = sys.stdin.buffer.read().decode("utf-8", errors="replace").split("\0")
        files = [name for name in names if Path(name).is_file()]
        batches = [files[index : index + BATCH] for index in range(0, len(files), BATCH)]
    return Request(arguments[0], command, batches, folder, mode)


def main(arguments: list[str]) -> int:
    request = request_from(arguments)
    if request is None:
        sys.stderr.write(USAGE)
        return 64
    tool = request.command[0]
    outcome = run_batches(request)
    if outcome is None:
        sys.stderr.write(f"{request.label}: {tool} is not installed here, so this check was skipped\n")
        return 0
    if outcome.failure or outcome.unplaced:
        sys.stdout.write(outcome.unexplained + "".join(f"{shown}\n" for shown in outcome.unplaced))
        reason = "failed without a finding" if outcome.failure else "named a file this repo does not have"
        sys.stderr.write(f"{request.label}: {tool} {reason}\n")
        return outcome.failure or 1
    return report(request, outcome.found)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
