# repocheck

A GitHub account is judged in about ten seconds. What a visitor sees in that time is a list of
repository names with, or without, a description, a licence, topics, a README and a release. Missing
pieces read as unfinished work even when the code behind them is good, and nobody tells you which
repositories are missing them.

`repocheck` reads a public account through the GitHub API and reports, repository by repository, what
is missing. It is one command, it prints JSON when asked, and it exits non-zero so a CI job can hold
the line.

## Install

```
pipx install git+https://github.com/bugshunter666/repocheck
```

## Use

```
repocheck bugshunter666
```

```
auditlab-preflight  [error]
    error    empty          repository has no files
selcheck  [1]
    warning  no-topics      no topics; it will not turn up in GitHub search

43 repositories: 2 errors, 35 warnings, 1 note, 9 clean
```

That output is a real run on 21 December 2026, trimmed to two repositories.

Common forms:

```
repocheck someone --json                  # machine-readable, for a script
repocheck someone --deep                  # also check README, CI and releases
repocheck someone --check-links           # fetch each homepage URL
repocheck someone --fail-on warning       # fail CI on warnings too
repocheck someone --stale-days 180        # your own idea of stale
repocheck someone --include-forks         # forks are skipped by default
```

Exit codes: `0` nothing at the `--fail-on` level, `1` something at that level, `2` the API could not
be read.

## What it checks

Cheap checks come from the repository listing itself, one API call for the whole account.

| Check | Severity | What it means |
| --- | --- | --- |
| `empty` | error | the repository has no files (confirmed against the contents API, because GitHub reports small repositories as 0 KB) |
| `no-description` | error | nothing tells a visitor what it is for |
| `dead-homepage` | error | the homepage URL does not answer (only with `--check-links`) |
| `no-topics` | warning | it will not surface in GitHub search |
| `no-license` | warning | nobody can legally reuse it |
| `stale` | warning | nothing pushed for `--stale-days` (default 365) |
| `archived` | note | archived, but still on the account |

With `--deep`, three more calls per repository:

| Check | Severity | What it means |
| --- | --- | --- |
| `no-ci` | error | no workflow under `.github/workflows` |
| `no-readme` | error | no README on the default branch |
| `no-release` | warning | no release to download at a known version |

## JSON

```json
{
  "owner": "someone",
  "generated_at": "2026-12-21T09:20:00Z",
  "deep": false,
  "repos": [
    {"name": "example", "url": "https://github.com/someone/example",
     "archived": false, "fork": false,
     "findings": [{"check": "no-topics", "severity": "warning",
                   "message": "no topics; it will not turn up in GitHub search"}]}
  ],
  "summary": {"repos": 1, "errors": 0, "warnings": 1, "info": 0, "clean": 0, "api_calls": 1}
}
```

If a rate limit stops a deep run partway, the report still prints, the repository that hit the limit
carries an `api-limit` finding, and a `stopped_early` key says why.

## In CI

```yaml
name: account hygiene
on:
  schedule:
    - cron: "0 6 * * 1"
  workflow_dispatch:
jobs:
  repocheck:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pipx install git+https://github.com/bugshunter666/repocheck
      - run: repocheck your-account --deep --fail-on error
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

## Limits, stated plainly

- **Rate limits.** GitHub allows 60 unauthenticated requests an hour. The cheap checks cost one
  request for the whole account. `--deep` costs three more per repository, so a 40-repository account
  needs a token: set `GITHUB_TOKEN` and the limit becomes 5,000 an hour. Without one, a deep run on an
  account that size stops at the limit and says so.
- **Public repositories only.** It reads what any visitor can see. Private work is not counted, so a
  low number is not evidence that someone does nothing.
- **Presence, not quality.** A description can be bad and still pass. The tool checks that the pieces
  exist, not that the README is any good, that the tests pass, or that the code is safe.
- **`dead-homepage` can be wrong.** Many sites answer a `HEAD` request with 403 or 405 while serving
  the page perfectly to a browser. Treat that finding as a question to check by hand, not a verdict.
- **`size` is not evidence.** GitHub reports repository size in whole kilobytes, so a repository with a few small files reports 0. The `empty` check confirms against the contents API before saying anything; if that call cannot be made, the run stops there and the repository carries an `api-limit` finding instead of a guess.
- **Topics come from the repository listing.** A repository whose topics were set but never appeared
  in the listing will be reported. That is rare, and a false `no-topics` is cheap to check.
- **`stale` is a preference, not a fact.** A finished, stable tool can sit untouched for two years and
  still be fine. Set `--stale-days` to match your own idea.
- **Forks are skipped** unless `--include-forks`, because a fork's description is usually the
  upstream's.
- **Archived repositories** are reported as a note, not an error. Deciding whether they should stay on
  the account is a judgement the tool does not make.

## Tests

```
python -m unittest discover -s tests -v
```

26 tests, no network: the GitHub client is replaced with a stub that answers from explicit data.

## Licence

MIT.
