"""Daily issue formatting and explicit gh publishing; no import-time network."""

import argparse
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote

from .raw import utc_timestamp
from .schema import HISTORY_COLUMNS, HistoryRow, validate_date

# Stay below GitHub's 65,536-character issue/comment body limit with margin.
# UTF-8 bytes are a conservative bound because byte length is >= character count.
MAX_ISSUE_BYTES = 60_000
MAX_COMMENT_BYTES = 60_000
MAX_DIAGNOSTIC_CHARS = 1_000

MARKER_PREFIX = "<!-- job-watcher:daily:v1 date="


def marker(day):
    return MARKER_PREFIX + validate_date(day) + " -->"


def continuation_marker(day, number):
    validate_date(day)
    if type(number) is not int or number < 1:
        raise ValueError("continuation number must be a positive integer")
    return f"<!-- job-watcher:daily:v1 date={day} continuation={number} -->"


def _text(value):
    value = " ".join(value.split())
    return re.sub(r"([\\`*_{}\[\]()#+.!<>|])", r"\\\1", value)


def format_issue(rows, day):
    """Format the complete daily report; baseline first_run rows are not new."""
    validate_date(day)
    rows = sorted(rows, key=lambda row: row.posting_id)
    new = [r for r in rows if r.first_seen == day and not r.first_run]
    removed = [r for r in rows if r.removed_date == day and r.status == "removed"]
    header = [marker(day), "", f"Job Watcher daily changes for {day} (UTC).", "",
              f"New postings: {len(new)}; removed postings: {len(removed)}."]
    groups = (new, removed)
    rendered = []
    for group in groups:
        rendered.append([
            f"- [{_text(row.title)}](<{quote(row.url, safe=':/?&=%#@+;,~!$*()-._')}>) — "
            f"{_text(row.employer)} · `{_text(row.posting_id)}`"
            for row in group
        ])
    lines = list(header)
    for index, (title, none) in enumerate((
            ("NEW POSTINGS", "No new postings."),
            ("REMOVED POSTINGS", "No removed postings."))):
        lines.extend(["", f"## {title}", ""])
        lines.extend(rendered[index] if groups[index] else [none])
    return "\n".join(lines) + "\n"


def split_issue_report(body, day, *, issue_limit=MAX_ISSUE_BYTES,
                       comment_limit=MAX_COMMENT_BYTES):
    """Split a complete report into one issue body and numbered comment bodies."""
    if body.splitlines()[:1] != [marker(day)]:
        raise ValueError("daily report must begin with the project ownership marker")
    if issue_limit < 1 or comment_limit < 1:
        raise ValueError("body limits must be positive")
    lines = body.rstrip("\n").splitlines()
    section_indices = [i for i, line in enumerate(lines)
                       if line in ("## NEW POSTINGS", "## REMOVED POSTINGS")]
    if len(section_indices) != 2:
        raise ValueError("daily report must contain both posting sections")
    intro = lines[:section_indices[0]]
    while intro and not intro[-1]:
        intro.pop()
    sections = []
    for i, start in enumerate(section_indices):
        end = section_indices[i + 1] if i + 1 < len(section_indices) else len(lines)
        title = lines[start][3:]
        entries = [line for line in lines[start + 1:end] if line.strip()]
        sections.append((title, entries))

    # The pointer is accurate for both small reports (no comments) and reports
    # split across comments, while reserving its space before packing rows.
    issue_lines = intro + ["", "Full lists continue in numbered comments when needed."]
    chunks = []
    current = "issue"
    current_section = None

    def body_for(kind, content, number=None):
        if kind == "issue":
            return "\n".join(content).rstrip() + "\n"
        prefix = [continuation_marker(day, number), "",
                  f"Continued daily report for {day} (UTC).", ""]
        return "\n".join(prefix + content).rstrip() + "\n"

    def fits(kind, content, number=None):
        limit = issue_limit if kind == "issue" else comment_limit
        return len(body_for(kind, content, number).encode("utf-8")) <= limit

    if not fits("issue", issue_lines):
        raise ValueError("daily report header exceeds the Issue body limit")

    def start_comment(title, continued):
        nonlocal current
        number = len(chunks) + 1
        heading = f"## {title}{' (continued)' if continued else ''}"
        content = [heading, ""]
        if not fits("comment", content + [""], number):
            raise ValueError("daily report section heading exceeds the comment limit")
        chunks.append(content)
        current = "comment"
        return number

    for title, entries in sections:
        section_lines = ["", f"## {title}", ""]
        if current == "issue" and fits("issue", issue_lines + section_lines):
            issue_lines.extend(section_lines)
        else:
            start_comment(title, current_section == title)
        current_section = title
        for entry in entries:
            if current == "issue":
                candidate = issue_lines + [entry]
                if fits("issue", candidate):
                    issue_lines.append(entry)
                    continue
                start_comment(title, True)
            number = len(chunks)
            candidate = chunks[-1] + [entry]
            if fits("comment", candidate, number):
                chunks[-1].append(entry)
                continue
            start_comment(title, True)
            number = len(chunks)
            if not fits("comment", chunks[-1] + [entry], number):
                raise ValueError("a posting row exceeds the GitHub comment body budget")
            chunks[-1].append(entry)

    issue_body = body_for("issue", issue_lines)
    comment_bodies = [body_for("comment", chunk, i + 1)
                      for i, chunk in enumerate(chunks)]
    if len(issue_body.encode("utf-8")) > issue_limit:
        raise ValueError("daily report exceeds Issue body limit")
    if any(len(part.encode("utf-8")) > comment_limit for part in comment_bodies):
        raise ValueError("daily report exceeds comment body limit")
    return issue_body, comment_bodies


def owned_day(issue):
    """Only exact titled, marked project issues; never PRs or unrelated issues."""
    if "pull_request" in issue:
        return None
    title = issue.get("title")
    try:
        validate_date(title)
    except (ValueError, TypeError):
        return None
    body = issue.get("body") or ""
    if not isinstance(body, str) or body.splitlines()[:1] != [marker(title)]:
        return None
    return title


def select_previous(issues, day):
    eligible = [(owned_day(issue), issue) for issue in issues]
    eligible = [(date, issue) for date, issue in eligible if date and date < day]
    return max(eligible, key=lambda pair: (pair[0], pair[1]["number"]))[1] if eligible else None


def publish_daily(client, day, body):
    """Upsert today's owned issue, then close only the previous run's issue.

    Workflow concurrency serializes callers. If a previous close fails, a rerun
    updates the same current issue and retries the close without duplicating it.
    """
    issue_body, continuation_bodies = split_issue_report(body, day)
    issues = client.list_issues()
    today = [issue for issue in issues if owned_day(issue) == day]
    if len(today) > 1:
        raise ValueError("multiple owned issues for this date; reconcile before publishing")
    if today:
        number = today[0]["number"]
        client.update_issue(number, issue_body)  # Also reopens a closed current issue.
    else:
        number = client.create_issue(day, issue_body)
    # Synchronize only comments bearing this day's ownership marker. A retry
    # updates existing parts, while stale parts are removed only after all new
    # parts are written successfully.
    client.sync_continuations(number, day, continuation_bodies)
    previous = select_previous(issues, day)
    if previous and previous.get("state") == "open":
        client.close_issue(previous["number"])
    return number


class GhIssues:
    """Use the workflow's GH_TOKEN/GITHUB_TOKEN; no PAT or tokens in raw files."""

    def __init__(self, repo):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("repo must be owner/repository")
        self.endpoint = f"repos/{repo}/issues"

    def _call(self, command, *, payload=None):
        def diagnostic(stderr):
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            text = stderr or "no stderr supplied"
            # Remove payload fields even if gh echoes JSON or decoded values.
            values = [value for value in (payload or {}).values() if isinstance(value, str) and value]
            values += [value for key, value in os.environ.items()
                       if value and re.search(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|API_KEY", key, re.I)]
            for value in sorted(set(values), key=len, reverse=True):
                for variant in (json.dumps(value)[1:-1],
                                json.dumps(value, ensure_ascii=False)[1:-1], value):
                    text = text.replace(variant, "[REDACTED]")
            text = re.sub(r"(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)",
                          "[REDACTED]", text)
            text = re.sub(r"(?i)(authorization\s*[:=]\s*)(?:bearer|token|basic)?\s*\S+",
                          r"\1[REDACTED]", text)
            text = re.sub(r"(?i)((?:access_token|token|password|secret|api_key)\s*[=:]\s*)[^\s&]+",
                          r"\1[REDACTED]", text)
            text = re.sub(r"(https?://)[^/\s@]+@", r"\1[REDACTED]@", text)
            text = " ".join(text.split())
            if len(text) > MAX_DIAGNOSTIC_CHARS:
                text = text[:MAX_DIAGNOSTIC_CHARS - 14] + "...[truncated]"
            return text

        try:
            result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=120)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"GitHub CLI request failed (exit code {exc.returncode}): "
                               f"{diagnostic(exc.stderr)}") from None
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"GitHub CLI request timed out after {exc.timeout}s: "
                               f"{diagnostic(exc.stderr)}") from None
        except OSError as exc:
            # Do not stringify exceptions: filenames/commands can contain secrets.
            raise RuntimeError(f"GitHub CLI could not start (OSError errno={exc.errno})") from None
        return json.loads(result.stdout) if result.stdout.strip() else None

    def _write(self, method, endpoint, payload):
        # Structured JSON input preserves newlines literally; no shell expansion.
        with tempfile.TemporaryDirectory(prefix="job-watcher-issue-") as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return self._call(["gh", "api", "--method", method, endpoint, "--input", str(path)], payload=payload)

    def list_issues(self):
        pages = self._call(["gh", "api", "--paginate", "--slurp",
                            self.endpoint + "?state=all&per_page=100"])
        return [issue for page in pages for issue in page]

    def create_issue(self, title, body):
        return self._write("POST", self.endpoint, {"title": title, "body": body})["number"]

    def update_issue(self, number, body):
        self._write("PATCH", f"{self.endpoint}/{int(number)}", {"body": body, "state": "open"})

    def list_issue_comments(self, number):
        pages = self._call(["gh", "api", "--paginate", "--slurp",
                            f"{self.endpoint}/{int(number)}/comments?per_page=100"])
        return [comment for page in pages for comment in page]

    def create_issue_comment(self, number, body):
        return self._write("POST", f"{self.endpoint}/{int(number)}/comments",
                           {"body": body})["id"]

    def update_issue_comment(self, comment_id, body):
        self._write("PATCH", f"{self.endpoint}/comments/{int(comment_id)}", {"body": body})

    def delete_issue_comment(self, comment_id):
        self._call(["gh", "api", "--method", "DELETE",
                    f"{self.endpoint}/comments/{int(comment_id)}"])

    def sync_continuations(self, number, day, bodies):
        """Idempotently upsert this report's comments and remove stale owned parts."""
        comments = self.list_issue_comments(number)
        prefix = re.escape(MARKER_PREFIX + validate_date(day))
        managed = {}
        for comment in comments:
            comment_body = comment.get("body") or ""
            first_line = comment_body.splitlines()[0] if comment_body.splitlines() else ""
            match = re.fullmatch(prefix + r" continuation=([1-9][0-9]*) -->", first_line)
            if match:
                managed.setdefault(int(match.group(1)), []).append(comment)

        stale_ids = []
        for index, body in enumerate(bodies, start=1):
            existing = sorted(managed.pop(index, []), key=lambda item: int(item["id"]))
            if existing:
                self.update_issue_comment(existing[0]["id"], body)
                stale_ids.extend(item["id"] for item in existing[1:])
            else:
                self.create_issue_comment(number, body)
        stale_ids.extend(item["id"] for group in managed.values() for item in group)
        for comment_id in stale_ids:
            self.delete_issue_comment(comment_id)

    def close_issue(self, number):
        self._write("PATCH", f"{self.endpoint}/{int(number)}", {"state": "closed"})


def load_issue_content(data_dir):
    """Read latest derived outputs for publishing, never for history rebuilding."""
    data_dir = Path(data_dir)
    status = json.loads((data_dir / "status.json").read_text(encoding="utf-8"))
    instant = datetime.fromisoformat(status["run_time"].replace("Z", "+00:00"))
    day = utc_timestamp(instant)[:10]
    rows = []
    with (data_dir / "history.csv").open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != list(HISTORY_COLUMNS):
            raise ValueError("unexpected history.csv columns")
        for record in reader:
            for name in ("in_role", "first_run"):
                if record[name] not in ("true", "false"):
                    raise ValueError("unexpected history boolean")
                record[name] = record[name] == "true"
            rows.append(HistoryRow(**record))
    return day, format_issue(rows, day)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Publish the latest pipeline run's dated GitHub Issue")
    parser.add_argument("--repo", help="owner/repository; required when publishing")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--preview", action="store_true", help="print prepared issue content without contacting GitHub")
    args = parser.parse_args(argv)
    if not args.preview and not args.repo:
        parser.error("--repo is required unless --preview is used")
    day, body = load_issue_content(args.data_dir)
    if args.preview:
        print(f"Title: {day}\n\n{body}", end="")
        return 0
    number = publish_daily(GhIssues(args.repo), day, body)
    print(f"Daily issue {day}: #{number} updated; previous project run closed if open")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
