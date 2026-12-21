"""repocheck: find the things that make a GitHub account look unfinished.

Point it at an account and it reports, per repository, what a visitor would
notice is missing: no description, no topics, no licence, no README, no CI, a
dead homepage link, an empty repository, a repository that has not been touched
in a year. JSON output so it can run in CI.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import urllib.error
import urllib.request

API_ROOT = "https://api.github.com"
USER_AGENT = "repocheck"
DEFAULT_STALE_DAYS = 365

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


class GitHubError(Exception):
    """The API could not answer: rate limit, auth, network or a server error."""


class GitHub:
    """Small read-only GitHub API client. No writes, no token required."""

    def __init__(self, token=None, root=API_ROOT, timeout=20):
        self.token = token or os.environ.get("GITHUB_TOKEN") or None
        self.root = root.rstrip("/")
        self.timeout = timeout
        self.calls = 0

    def get(self, path):
        url = self.root + path
        req = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        })
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body.strip() else None
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code in (403, 429):
                raise GitHubError(
                    "GitHub refused the request (HTTP %d). Unauthenticated calls are "
                    "limited to 60 an hour; set GITHUB_TOKEN to raise it." % exc.code
                ) from None
            raise GitHubError("GitHub returned HTTP %d for %s" % (exc.code, path)) from None
        except urllib.error.URLError as exc:
            raise GitHubError("could not reach GitHub: %s" % (exc.reason,)) from None

    def exists(self, path):
        return self.get(path) is not None

    def list_repos(self, owner, include_forks=False):
        repos = []
        for base in ("/users/%s/repos", "/orgs/%s/repos"):
            page = 1
            found = []
            while True:
                batch = self.get((base % owner) + "?per_page=100&page=%d&sort=pushed" % page)
                if batch is None:
                    break
                found.extend(batch)
                if len(batch) < 100:
                    break
                page += 1
            if found:
                repos = found
                break
        if not include_forks:
            repos = [r for r in repos if not r.get("fork")]
        return repos

    def http_status(self, url, timeout=10):
        """HEAD a URL outside the API. Returns the status code, or None on a network error."""
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except Exception:
            return None


def _plural(count, word):
    """'1 error', '2 errors'. A report that says '1 errors' looks careless."""
    if word.endswith("y"):
        return "%d %s" % (count, word[:-1] + "ies") if count != 1 else "%d %s" % (count, word)
    return "%d %s" % (count, word if count == 1 else word + "s")


def _finding(check, severity, message):
    return {"check": check, "severity": severity, "message": message}


def _days_since(stamp):
    if not stamp:
        return None
    try:
        when = _dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None
    return (_dt.datetime.now(_dt.timezone.utc) - when).days


def check_repo(repo, client=None, deep=False, stale_days=DEFAULT_STALE_DAYS, check_links=False, today=None):
    """Return the list of findings for one repository, as the API describes it."""
    findings = []
    name = repo.get("name", "?")
    owner = (repo.get("owner") or {}).get("login", "?")

    if repo.get("archived"):
        findings.append(_finding("archived", "info", "repository is archived; it still shows in the account"))

    if repo.get("size", 0) == 0:
        # GitHub's size field is in kilobytes and rounds down, so a repository with a
        # few small files reports 0 and is not empty. Confirm before saying it is.
        empty = True
        if client is not None:
            contents = client.get("/repos/%s/%s/contents/" % (owner, name))
            empty = not contents
        if empty:
            findings.append(_finding("empty", "error", "repository has no files"))

    description = (repo.get("description") or "").strip()
    if not description:
        findings.append(_finding("no-description", "error", "no description; a visitor cannot tell what it is for"))

    if not repo.get("topics"):
        findings.append(_finding("no-topics", "warning", "no topics; it will not turn up in GitHub search"))

    if not (repo.get("license") or {}).get("spdx_id"):
        findings.append(_finding("no-license", "warning", "no licence; nobody can legally reuse it"))

    homepage = (repo.get("homepage") or "").strip()
    if homepage and check_links and client is not None:
        status = client.http_status(homepage)
        if status is None or status >= 400:
            findings.append(_finding("dead-homepage", "error",
                                     "homepage %s does not answer (%s)" % (homepage, status or "no response")))

    days = _days_since(repo.get("pushed_at"))
    if days is not None and days > stale_days:
        findings.append(_finding("stale", "warning",
                                 "nothing pushed for %d days" % days))

    if deep and client is not None:
        branch = repo.get("default_branch") or "main"
        if not client.exists("/repos/%s/%s/contents/.github/workflows?ref=%s" % (owner, name, branch)):
            findings.append(_finding("no-ci", "error", "no CI workflow; nothing checks the code on a push"))
        if not client.exists("/repos/%s/%s/readme" % (owner, name)):
            findings.append(_finding("no-readme", "error", "no README; a visitor has no way in"))
        if client.get("/repos/%s/%s/releases/latest" % (owner, name)) is None:
            findings.append(_finding("no-release", "warning", "no release; nothing to download at a known version"))

    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), f["check"]))
    return findings


def audit(owner, client=None, include_forks=False, deep=False, stale_days=DEFAULT_STALE_DAYS,
          check_links=False):
    client = client or GitHub()
    repos = client.list_repos(owner, include_forks=include_forks)
    result = {
        "owner": owner,
        "generated_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "deep": bool(deep),
        "repos": [],
        "summary": {"repos": 0, "errors": 0, "warnings": 0, "info": 0, "clean": 0},
    }
    for repo in sorted(repos, key=lambda r: r.get("name", "")):
        try:
            findings = check_repo(repo, client=client, deep=deep, stale_days=stale_days,
                                  check_links=check_links)
        except GitHubError as exc:
            # A rate limit halfway through is a fact about the run, not a reason to
            # throw away the report. Record it against this repository and stop asking.
            findings = [_finding("api-limit", "warning", str(exc))]
            result["stopped_early"] = str(exc)
        result["repos"].append({
            "name": repo.get("name"),
            "url": repo.get("html_url"),
            "archived": bool(repo.get("archived")),
            "fork": bool(repo.get("fork")),
            "findings": findings,
        })
        result["summary"]["repos"] += 1
        if not findings:
            result["summary"]["clean"] += 1
        for f in findings:
            key = {"error": "errors", "warning": "warnings", "info": "info"}[f["severity"]]
            result["summary"][key] += 1
        if result.get("stopped_early"):
            break
    result["summary"]["api_calls"] = client.calls
    return result


def format_text(result, show_clean=False):
    lines = []
    for repo in result["repos"]:
        findings = repo["findings"]
        if not findings and not show_clean:
            continue
        head = repo["name"]
        if findings:
            worst = findings[0]["severity"]
            head += "  [%d]" % len(findings) if worst != "error" else "  [error]"
        lines.append(head)
        for f in findings:
            lines.append("    %-8s %-14s %s" % (f["severity"], f["check"], f["message"]))
        if not findings:
            lines.append("    clean")
    s = result["summary"]
    lines.append("")
    lines.append("%s: %s, %s, %s, %d clean" % (
        _plural(s["repos"], "repository"),
        _plural(s["errors"], "error"),
        _plural(s["warnings"], "warning"),
        _plural(s["info"], "note"),
        s["clean"],
    ))
    if result.get("deep"):
        lines.append("deep checks ran (%d API calls)" % s.get("api_calls", 0))
    if result.get("stopped_early"):
        lines.append("stopped early: %s" % result["stopped_early"])
        lines.append("the report above covers the repositories checked; set GITHUB_TOKEN and run again for the rest")
    return "\n".join(lines)


def build_parser():
    p = argparse.ArgumentParser(
        prog="repocheck",
        description="Audit a GitHub account's public repositories for what makes it look unfinished.",
    )
    p.add_argument("owner", help="GitHub user or organisation name")
    p.add_argument("--json", action="store_true", help="print JSON instead of a readable report")
    p.add_argument("--deep", action="store_true",
                   help="also check for a README, a CI workflow and a release (3 extra API calls per repository)")
    p.add_argument("--check-links", action="store_true", help="fetch each repository's homepage URL")
    p.add_argument("--include-forks", action="store_true", help="do not skip forks")
    p.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS,
                   help="warn when nothing was pushed for this many days (default %d)" % DEFAULT_STALE_DAYS)
    p.add_argument("--show-clean", action="store_true", help="list repositories with nothing to report")
    p.add_argument("--fail-on", choices=["error", "warning", "never"], default="error",
                   help="exit 1 when a finding at this level or worse is present (default: error)")
    p.add_argument("--version", action="version", version="repocheck 0.1.1")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = audit(args.owner, include_forks=args.include_forks, deep=args.deep,
                       stale_days=args.stale_days, check_links=args.check_links)
    except GitHubError as exc:
        sys.stderr.write("repocheck: %s\n" % exc)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_text(result, show_clean=args.show_clean))

    summary = result["summary"]
    if args.fail_on == "never":
        return 0
    if args.fail_on == "warning" and (summary["errors"] or summary["warnings"]):
        return 1
    if args.fail_on == "error" and summary["errors"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
