import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import repocheck


def repo(**kw):
    base = {
        "name": "example",
        "html_url": "https://github.com/someone/example",
        "description": "does one thing",
        "topics": ["cli"],
        "license": {"spdx_id": "MIT"},
        "archived": False,
        "fork": False,
        "size": 42,
        "homepage": "",
        "default_branch": "main",
        "pushed_at": repocheck._dt.datetime.now(repocheck._dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "owner": {"login": "someone"},
    }
    base.update(kw)
    return base


class FakeClient:
    """Stands in for GitHub: no network, explicit answers."""

    def __init__(self, repos=None, existing=(), statuses=None):
        self.repos = repos if repos is not None else [repo()]
        self.existing = set(existing)
        self.statuses = statuses or {}
        self.calls = 0

    def list_repos(self, owner, include_forks=False):
        self.calls += 1
        return [r for r in self.repos if include_forks or not r.get("fork")]

    def exists(self, path):
        self.calls += 1
        return path in self.existing

    def get(self, path):
        self.calls += 1
        return {"tag_name": "v1.0.0"} if path in self.existing else None

    def http_status(self, url, timeout=10):
        return self.statuses.get(url)


def checks(findings):
    return [f["check"] for f in findings]


class CheckTests(unittest.TestCase):
    def test_clean_repo_has_no_findings(self):
        self.assertEqual(repocheck.check_repo(repo()), [])

    def test_empty_repository_is_an_error(self):
        client = FakeClient()
        client.get = lambda path: None
        found = repocheck.check_repo(repo(size=0), client=client)
        self.assertIn("empty", checks(found))
        self.assertEqual(found[0]["severity"], "error")

    def test_size_zero_with_files_is_not_empty(self):
        # GitHub reports size in whole kilobytes, so a populated repository with a few
        # small files reports 0. auditlab-preflight was called empty for exactly this.
        client = FakeClient()
        client.get = lambda path: [{"name": "README.md"}, {"name": "install.sh"}]
        found = repocheck.check_repo(repo(size=0), client=client)
        self.assertNotIn("empty", checks(found))

    def test_empty_repository_is_confirmed_against_contents(self):
        client = FakeClient()
        client.get = lambda path: []
        found = repocheck.check_repo(repo(size=0), client=client)
        self.assertIn("empty", checks(found))

    def test_missing_description_is_an_error(self):
        found = repocheck.check_repo(repo(description=""))
        self.assertIn("no-description", checks(found))

    def test_whitespace_description_counts_as_missing(self):
        found = repocheck.check_repo(repo(description="   "))
        self.assertIn("no-description", checks(found))

    def test_missing_topics_is_a_warning(self):
        found = repocheck.check_repo(repo(topics=[]))
        entry = [f for f in found if f["check"] == "no-topics"][0]
        self.assertEqual(entry["severity"], "warning")

    def test_missing_licence_is_a_warning(self):
        found = repocheck.check_repo(repo(license=None))
        self.assertIn("no-license", checks(found))

    def test_archived_repository_is_noted(self):
        found = repocheck.check_repo(repo(archived=True))
        entry = [f for f in found if f["check"] == "archived"][0]
        self.assertEqual(entry["severity"], "info")

    def test_old_push_is_stale(self):
        found = repocheck.check_repo(repo(pushed_at="2020-01-01T00:00:00Z"))
        self.assertIn("stale", checks(found))

    def test_stale_threshold_is_configurable(self):
        recent = repocheck._dt.datetime.now(repocheck._dt.timezone.utc) - repocheck._dt.timedelta(days=10)
        stamp = recent.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertNotIn("stale", checks(repocheck.check_repo(repo(pushed_at=stamp), stale_days=365)))
        self.assertIn("stale", checks(repocheck.check_repo(repo(pushed_at=stamp), stale_days=5)))

    def test_homepage_is_only_fetched_when_asked(self):
        client = FakeClient(statuses={"https://example.com": 404})
        found = repocheck.check_repo(repo(homepage="https://example.com"), client=client)
        self.assertNotIn("dead-homepage", checks(found))
        found = repocheck.check_repo(repo(homepage="https://example.com"), client=client, check_links=True)
        self.assertIn("dead-homepage", checks(found))

    def test_live_homepage_is_not_reported(self):
        client = FakeClient(statuses={"https://example.com": 200})
        found = repocheck.check_repo(repo(homepage="https://example.com"), client=client, check_links=True)
        self.assertNotIn("dead-homepage", checks(found))

    def test_deep_checks_find_missing_readme_ci_and_release(self):
        client = FakeClient(existing=())
        found = repocheck.check_repo(repo(), client=client, deep=True)
        self.assertIn("no-ci", checks(found))
        self.assertIn("no-readme", checks(found))
        self.assertIn("no-release", checks(found))

    def test_deep_checks_pass_when_all_present(self):
        client = FakeClient(existing={
            "/repos/someone/example/contents/.github/workflows?ref=main",
            "/repos/someone/example/readme",
            "/repos/someone/example/releases/latest",
        })
        self.assertEqual(repocheck.check_repo(repo(), client=client, deep=True), [])

    def test_findings_are_ordered_worst_first(self):
        found = repocheck.check_repo(repo(description="", topics=[], license=None))
        severities = [f["severity"] for f in found]
        self.assertEqual(severities, sorted(severities, key=lambda s: repocheck.SEVERITY_ORDER[s]))


class AuditTests(unittest.TestCase):
    def test_summary_counts_each_severity(self):
        client = FakeClient(repos=[
            repo(name="clean"),
            repo(name="nondesc", description=""),
            repo(name="topics", topics=[]),
            repo(name="archived", archived=True),
        ])
        result = repocheck.audit("someone", client=client)
        self.assertEqual(result["summary"]["repos"], 4)
        self.assertEqual(result["summary"]["clean"], 1)
        self.assertEqual(result["summary"]["errors"], 1)
        self.assertEqual(result["summary"]["warnings"], 1)
        self.assertEqual(result["summary"]["info"], 1)

    def test_forks_are_skipped_unless_asked(self):
        client = FakeClient(repos=[repo(name="own"), repo(name="theirs", fork=True)])
        self.assertEqual([r["name"] for r in repocheck.audit("someone", client=client)["repos"]], ["own"])
        both = repocheck.audit("someone", client=client, include_forks=True)["repos"]
        self.assertEqual([r["name"] for r in both], ["own", "theirs"])


    def test_a_rate_limit_mid_run_still_produces_a_report(self):
        class Limited(FakeClient):
            def exists(self, path):
                raise repocheck.GitHubError("rate limited")
        result = repocheck.audit("someone", client=Limited(repos=[repo(name="a"), repo(name="b")]), deep=True)
        self.assertIn("stopped_early", result)
        self.assertIn("api-limit", [f["check"] for f in result["repos"][0]["findings"]])
        self.assertIn("stopped early", repocheck.format_text(result))

    def test_json_output_is_serialisable_and_has_the_documented_keys(self):
        result = repocheck.audit("someone", client=FakeClient())
        text = json.dumps(result)
        again = json.loads(text)
        self.assertEqual(set(again), {"owner", "generated_at", "deep", "repos", "summary"})
        self.assertEqual(set(again["repos"][0]), {"name", "url", "archived", "fork", "findings"})
        self.assertEqual(set(again["repos"][0]["findings"][0]) if again["repos"][0]["findings"] else set(),
                         {"check", "severity", "message"} if again["repos"][0]["findings"] else set())


class CliTests(unittest.TestCase):
    def run_main(self, argv, result=None):
        fake = result or {"owner": "someone", "generated_at": "now", "deep": False,
                          "repos": [], "summary": {"repos": 0, "errors": 0, "warnings": 0, "info": 0, "clean": 0}}
        with mock.patch.object(repocheck, "audit", return_value=fake):
            return repocheck.main(argv)

    def test_exit_zero_when_clean(self):
        self.assertEqual(self.run_main(["someone"]), 0)

    def test_exit_one_when_an_error_is_present(self):
        result = {"owner": "x", "generated_at": "now", "deep": False, "repos": [],
                  "summary": {"repos": 1, "errors": 1, "warnings": 0, "info": 0, "clean": 0}}
        self.assertEqual(self.run_main(["x"], result=result), 1)

    def test_fail_on_never_always_exits_zero(self):
        result = {"owner": "x", "generated_at": "now", "deep": False, "repos": [],
                  "summary": {"repos": 1, "errors": 3, "warnings": 0, "info": 0, "clean": 0}}
        self.assertEqual(self.run_main(["x", "--fail-on", "never"], result=result), 0)

    def test_fail_on_warning_catches_warnings(self):
        result = {"owner": "x", "generated_at": "now", "deep": False, "repos": [],
                  "summary": {"repos": 1, "errors": 0, "warnings": 2, "info": 0, "clean": 0}}
        self.assertEqual(self.run_main(["x", "--fail-on", "warning"], result=result), 1)

    def test_api_failure_exits_two(self):
        with mock.patch.object(repocheck, "audit", side_effect=repocheck.GitHubError("rate limited")):
            self.assertEqual(repocheck.main(["someone"]), 2)

    def test_text_report_ends_with_a_count_line(self):
        result = {"owner": "x", "generated_at": "now", "deep": False,
                  "repos": [{"name": "a", "url": "u", "archived": False, "fork": False,
                             "findings": [{"check": "no-description", "severity": "error", "message": "no description"}]}],
                  "summary": {"repos": 1, "errors": 1, "warnings": 0, "info": 0, "clean": 0}}
        text = repocheck.format_text(result)
        self.assertIn("no-description", text)
        self.assertIn("1 repository: 1 error", text)


if __name__ == "__main__":
    unittest.main()
