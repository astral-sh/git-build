#!/usr/bin/env python3.15
"""Checks the sources pinned in the Dockerfile that ship in the archives for known vulnerabilities.

Each source is checked against the advisories of its own maintainers where they publish them
in a usable form, see audit.toml. General vulnerability databases miss some of these advisories,
lag behind them, report vulnerabilities for parts that we do not build and fail at filtering
CVE spam.

The audit fails when the pinned release has an advisory that the newest upstream release
no longer has, that is, when updating fixes something. Advisories without a fixed release
and those listed under `ignore` in audit.toml are only reported.

The advisory feeds are:

* `github`: The security advisories on the GitHub repository (git, pcre2, nghttp2, rust).
* `curl`: The curl project's own list, which names each affected release.
* `mbedtls`: The advisories in the Mbed TLS documentation repository, which also cover the
  bundled TF-PSA-Crypto.
* `osv`: The Open Source Vulnerabilities database (OSV.dev), queried by release commit, for
  projects that only announce vulnerabilities in their release notes (expat, zlib).
* `nvd`: The National Vulnerability Database (NVD), queried by the product identifier it
  assigns (Common Platform Enumeration, CPE), for projects without any advisories of their
  own (libiconv).
"""

import argparse
import datetime
import json
import operator
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parent.parent
GITHUB_API = "https://api.github.com/repos"
MBEDTLS_ADVISORIES = f"{GITHUB_API}/Mbed-TLS/mbedtls-docs/contents/security-advisories"
VERSION = r"\d+(?:\.\d+)+"
COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}

# Advisory id to its summary and link.
type Findings = dict[str, tuple[str, str]]


@dataclass(frozen=True)
class Submodule:
    path: str
    repo: str
    tag: str


@dataclass(frozen=True)
class Source:
    name: str
    repo: str
    tag: str
    advisories: Callable[[Source, str, str], Findings]
    cpe: str | None = None
    submodule: Submodule | None = None


@dataclass(frozen=True)
class Config:
    build_only: list[str]
    sources: list[Source]
    ignore: dict[str, str]


def git(*args: str, timeout: int | None = None) -> str:
    return subprocess.check_output(["git", *args], text=True, timeout=timeout)


def fetch(url: str, query: dict | None = None) -> bytes:
    """Requests a URL, posting the query as JSON if there is one."""
    headers = {}
    # The token raises the GitHub API rate limit.
    if url.startswith(GITHUB_API) and (token := os.environ.get("GH_TOKEN")):
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(query).encode() if query else None
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request) as response:
        return response.read()


def fetch_json(url: str, query: dict | None = None):
    return json.loads(fetch(url, query))


def key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def releases(repo: str, tag_format: str) -> dict[str, str]:
    """Maps each released version to its commit."""
    pattern = (
        re.escape(tag_format)
        .replace(r"\{version\}", rf"({VERSION})")
        .replace(r"\{underscored\}", r"(\d+(?:_\d+)+)")
    )
    commits = {}
    for line in git("ls-remote", "--tags", repo, timeout=30).splitlines():
        commit, ref = line.split("\t")
        # Annotated tags list the tagged commit under the ^{} ref, after the tag itself.
        if match := re.fullmatch(rf"refs/tags/{pattern}(\^\{{\}})?", ref):
            commits[match[1].replace("_", ".")] = commit
    return commits


def format_tag(tag_format: str, version: str) -> str:
    return tag_format.format(version=version, underscored=version.replace(".", "_"))


def osv(source: Source, version: str, commit: str) -> Findings:
    """Vulnerabilities that OSV.dev lists for the release commit."""
    findings = {}
    query = {"commit": commit}
    while True:
        page = fetch_json("https://api.osv.dev/v1/query", query)
        for vulnerability in page.get("vulns", []):
            ids = [*vulnerability.get("aliases", []), vulnerability["id"]]
            # OSV lists some vulnerabilities again under another database's id.
            cve = next((id for id in ids if id.startswith("CVE-")), ids[-1])
            findings[cve] = (
                vulnerability.get("summary", ""),
                f"https://osv.dev/vulnerability/{vulnerability['id']}",
            )
        # OSV also paginates slow queries, possibly with an empty page.
        if "next_page_token" not in page:
            return findings
        query["page_token"] = page["next_page_token"]


def in_range(version: str, vulnerable: str, patched: str) -> bool:
    """Evaluates the free-form version ranges of a GitHub advisory."""
    current = key(version)
    fixed = sorted(key(found) for found in re.findall(VERSION, patched))
    if len(fixed) > 1:
        # Git patches several release branches at once.
        branch = [fix for fix in fixed if fix[:2] == current[:2]]
        return current < (branch[0] if branch else fixed[-1])
    bounds = re.findall(rf"(<=|>=|<|>)\s*v?({VERSION})", vulnerable)
    if bounds:
        return all(
            COMPARE[sign](current, key(bound))
            for sign, bound in bounds
            # The patched version is the more reliable upper bound.
            if not (fixed and sign.startswith("<"))
        ) and (not fixed or current < fixed[0])
    exact = re.findall(VERSION, vulnerable)
    if not exact:
        raise ValueError(f"Unknown version range: {vulnerable!r}, {patched!r}")
    return version in exact


def github(source: Source, version: str, commit: str) -> Findings:
    """Security advisories that the maintainers published on the GitHub repository."""
    repo = source.repo.removeprefix("https://github.com/")
    url = f"{GITHUB_API}/{repo}/security-advisories?state=published&per_page=100"
    advisories = fetch_json(url)
    # We only read one page, which holds at most a hundred advisories.
    if len(advisories) >= 100:
        raise ValueError(f"Too many advisories for a single page: {url}")
    return {
        advisory["cve_id"] or advisory["ghsa_id"]: (
            advisory["summary"],
            advisory["html_url"],
        )
        for advisory in advisories
        if any(
            in_range(
                version,
                vulnerability["vulnerable_version_range"] or "",
                vulnerability["patched_versions"] or "",
            )
            for vulnerability in advisory["vulnerabilities"]
        )
    }


def curl(source: Source, version: str, commit: str) -> Findings:
    """Advisories from the curl project, which list each affected release."""
    return {
        advisory["aliases"][0]: (
            advisory["summary"],
            advisory["database_specific"]["www"],
        )
        for advisory in fetch_json("https://curl.se/docs/vuln.json")
        # We build libcurl without the command line tool.
        if advisory["database_specific"]["affects"] != "tool"
        and any(version in affected["versions"] for affected in advisory["affected"])
    }


def nvd(source: Source, version: str, commit: str) -> Findings:
    """CVEs that the NVD matches to the release, for sources without their own advisories."""
    cpe = f"cpe:2.3:a:{source.cpe}:{version}:*:*:*:*:*:*:*"
    url = f"https://services.nvd.nist.gov/rest/json/cves/2.0?cpeName={cpe}&isVulnerable"
    try:
        page = fetch_json(url)
    except urllib.error.URLError as error:
        # The NVD API is often unavailable, which should not fail the daily run.
        print(f"::warning::NVD lookup for {cpe} failed: {error}")
        return {}
    return {
        item["cve"]["id"]: (
            item["cve"]["descriptions"][0]["value"],
            f"https://nvd.nist.gov/vuln/detail/{item['cve']['id']}",
        )
        for item in page["vulnerabilities"]
    }


def submodule_commit(repo: str, tag: str, path: str) -> str:
    with tempfile.TemporaryDirectory() as checkout:
        git("clone", "--depth=1", "--no-checkout", f"--branch={tag}", repo, checkout)
        return git("-C", checkout, "rev-parse", f"HEAD:{path}").strip()


def mbedtls_ranges(text: str) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    """Parses one product's part of the prose "Affects" field into version ranges."""
    ranges = []
    version = rf"({VERSION}(?:\.x)?)(?:-beta)?"

    def low(found: str) -> tuple[int, ...]:
        return key(found.replace(".x", ".0"))

    def high(found: str) -> tuple[int, ...]:
        return key(found.replace(".x", ".999"))

    def add_range(match: re.Match) -> str:
        ranges.append((low(match[1]), high(match[2])))
        return " "

    connector = r",?\s+(?:through|to|up to and including|up to)\s+"
    rest = re.sub(r"(?:from\s+)?" + version + connector + version, add_range, text)
    versions = re.findall(version, rest)
    if versions and re.search(r"up to|through|earlier|prior", rest, re.IGNORECASE):
        ranges.append(((0,), max(high(found) for found in versions)))
    elif versions and re.search(r"since|above|from|later", rest, re.IGNORECASE):
        ranges.append((min(low(found) for found in versions), (999,)))
    elif versions:
        ranges += [(low(found), high(found)) for found in versions]
    elif not ranges:
        # All versions, which mbedtls() bounds by the advisory date.
        ranges.append(((0,), (999,)))
    return ranges


def mbedtls_date(text: str) -> str:
    """Parses dates such as 2025-06-30, 16 November 2026 and 7th of July, 2026."""
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        plain = re.sub(r"(?<=\d)(st|nd|rd|th)|of |,", "", text)
        return datetime.datetime.strptime(plain, "%d %B %Y").date().isoformat()


def mbedtls_affects(text: str, products: dict[str, tuple[int, ...]]) -> bool:
    """Checks the prose "Affects" field against the version of each product."""
    affected = False
    known = "|".join([*products, "Mbed Crypto", "PolarSSL"])
    # The field lists products separated by semicolons, commas or list items.
    text = re.sub(r"<[^>]+>", "; ", text)
    separator = r";|,\s*(?=all |Mbed|TF-PSA)|\band\b(?= all)"
    for part in re.split(separator, text, flags=re.IGNORECASE):
        if part.strip() and not re.search(known, part):
            raise ValueError(f"Unknown product: {part!r}")
        for product, current in products.items():
            # A part can name both products.
            for ranges in re.findall(rf"{product}(?:(?!Mbed TLS|TF-PSA).)*", part):
                affected |= any(
                    low <= current <= high for low, high in mbedtls_ranges(ranges)
                )
    return affected


def mbedtls(source: Source, version: str, commit: str) -> Findings:
    """Advisories from the Mbed TLS documentation, for it and the bundled TF-PSA-Crypto."""
    repo = source.repo.removeprefix("https://github.com/")
    tag = format_tag(source.tag, version)
    release = fetch_json(f"{GITHUB_API}/{repo}/releases/tags/{tag}")
    published = release["published_at"][:10]
    submodule = source.submodule
    if not submodule:
        raise ValueError("The mbedtls advisories need the TF-PSA-Crypto submodule")
    crypto_commit = submodule_commit(source.repo, tag, submodule.path)
    crypto_releases = releases(submodule.repo, submodule.tag)
    crypto = [found for found, at in crypto_releases.items() if at == crypto_commit]
    if not crypto:
        raise ValueError(f"No TF-PSA-Crypto release at {crypto_commit}")
    products = {"Mbed TLS": key(version), "TF-PSA-Crypto": key(crypto[0])}

    findings = {}
    for file in fetch_json(MBEDTLS_ADVISORIES):
        # Skip the advisories from before the release by their file name.
        month = re.match(r"mbedtls-security-advisory-(\d{4}-\d{2})", file["name"])
        if not month or month[1] < published[:7]:
            continue
        # Each advisory starts with a table of **Field** | value rows.
        fields = dict(
            re.findall(
                r"^\*\*([\w ]+)\*\*\s*\|\s*(.*?)\s*$",
                fetch(file["download_url"]).decode(),
                re.MULTILINE,
            )
        )
        # Advisories are published with the releases that fix them. This bounds
        # advisories for "all versions", which name no fixed release.
        if mbedtls_date(fields["Date"]) <= published:
            continue
        if mbedtls_affects(fields["Affects"], products):
            id = fields["CVE"] if fields["CVE"].startswith("CVE-") else file["name"]
            findings[id] = (fields["Title"], file["html_url"])
    return findings


def load_config() -> Config:
    config = tomllib.loads(ROOT.joinpath("audit.toml").read_text())
    feeds = {"osv": osv, "github": github, "curl": curl, "nvd": nvd, "mbedtls": mbedtls}
    sources = []
    for source in config["sources"]:
        if source["advisories"] not in feeds:
            raise ValueError(f"Unknown advisories for {source['name']}")
        source["advisories"] = feeds[source["advisories"]]
        if "submodule" in source:
            source["submodule"] = Submodule(**source["submodule"])
        sources.append(Source(**source))
    return Config(config["build-only"], sources, config["ignore"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check-dockerfile",
        action="store_true",
        help="only check that audit.toml covers every Dockerfile pin, without network access",
    )
    args = parser.parse_args()

    config = load_config()
    versions = {
        name.lower(): version
        for name, version in re.findall(
            r"^ARG (\w+)_VERSION=(\S+)$",
            ROOT.joinpath("Dockerfile").read_text(),
            re.MULTILINE,
        )
    }
    # A new pin must be either audited or declared as build-only.
    if unknown := versions.keys() ^ {
        *config.build_only,
        *(source.name for source in config.sources),
    }:
        sys.exit(f"Dockerfile and audit.toml disagree on: {sorted(unknown)}")
    if args.check_dockerfile:
        return

    audit_sources(config, versions)


def audit_sources(config: Config, versions: dict[str, str]) -> None:
    rows = []
    failed = False
    for source in config.sources:
        name = source.name
        version = versions[name]
        for delay in (0, 2, 4):
            if delay:
                print(f"Retrying {name} tag lookup in {delay}s", flush=True)
                time.sleep(delay)
            try:
                commits = releases(source.repo, source.tag)
                break
            except subprocess.SubprocessError as error:
                print(f"Tag lookup failed for {source.repo}: {error}")
        else:
            print(f"::error::Audit incomplete: could not list tags for {name}")
            rows.append(
                f"| {name} {version} | | Tag lookup failed | Audit incomplete |"
            )
            failed = True
            continue
        if version not in commits:
            sys.exit(f"{source.repo} has no release {version}")
        latest = max(commits, key=key)
        feed = source.advisories
        findings = feed(source, version, commits[version])
        # Only fail when the newest release fixes the finding.
        remaining = {}
        if findings and latest != version:
            remaining = feed(source, latest, commits[latest])
        print(f"{name} {version} (latest {latest}): {len(findings)} advisories")
        for id, (summary, url) in sorted(findings.items()):
            if id in config.ignore:
                status = f"ignored: {config.ignore[id]}"
            elif latest == version or id in remaining:
                status = "no fixed release"
            else:
                status = f"update to {latest}"
                failed = True
            print(f"  {id}: {status}: {summary} ({url})")
            # Keep the summary in its table cell.
            summary = summary.replace("|", "\\|")
            rows.append(f"| {name} {version} | [{id}]({url}) | {summary} | {status} |")

    if rows and (summary_file := os.environ.get("GITHUB_STEP_SUMMARY")):
        header = "| Source | Advisory | Summary | Status |\n| --- | --- | --- | --- |\n"
        Path(summary_file).write_text(header + "\n".join(rows) + "\n")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
