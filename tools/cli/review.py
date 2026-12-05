"""GitHub PR 与 Commit 社区同行评审（Review）读写模块。

【设计意图】
将相对独立的证明评审子命令（`review` / `read-reviews`）彻底从认领与提交主流程剥离，方便单独单测目标解析与正文合规校验。

【核心实现】
- `parse_review_target()`、`resolve_review_target()`、`_lookup_gap_file()`：支持按引理编号（`L-...`）、PR 号（`#42`）、Lean 模块名、文件路径或 40 位 Commit SHA 定位评审对象。
- `normalize_review_body()`：校验评审正文长度（1–50 字）并拦截控制字符。
- `review()`、`read_reviews()`、`fetch_reviews()`、`fetch_commit_comments()`：通过 `gh` 发布与读取带 `[agent-review]` 标签的评审记录。
"""

import json
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from .config import (
    AGENT_REVIEW_TAG,
    GAP_ID,
    HARNESS_NAMES,
    REPO,
    SITE,
    authenticated_login,
    command,
    infer_problem_for_gap,
    normalize_identifier,
    cli_repo_root,
)
from .http_auth import NoRedirect, load_public_json


REVIEW_MODULE_RE = re.compile(r"Conjectures(?:\.[A-Za-z][A-Za-z0-9_]*)+")


REVIEW_PATH_RE = re.compile(r"lean/Conjectures/[A-Za-z0-9_/]+\.lean")


def normalize_review_body(body):
    if any(ord(char) < 32 or ord(char) == 127 for char in body):
        raise ValueError("review body must not contain control characters")
    body = " ".join(body.split())
    if not 1 <= len(body) <= 50:
        raise ValueError("review body must contain 1–50 characters")
    return body


def parse_review_target(raw):
    value = str(raw).strip()
    if value.startswith("#") and value[1:].isdigit():
        value = value[1:]
    if re.fullmatch(r"[0-9a-fA-F]{40}", value):
        return ("commit", value.lower())
    if re.fullmatch(r"-?[0-9]+", value):
        num = int(value)
        if 1 <= num <= 999_999_999:
            return ("pr", num)
        raise ValueError("PR number must be positive")
    if re.fullmatch(r"[0-9a-fA-F]{7,39}", value):
        return ("short_commit", value.lower())
    if GAP_ID.fullmatch(value):
        return ("gap", value)
    if REVIEW_MODULE_RE.fullmatch(value):
        return ("path", "lean/" + value.replace(".", "/") + ".lean")
    if REVIEW_PATH_RE.fullmatch(value):
        return ("path", value)
    raise ValueError(
        "target must be a lemma ID (L-...), module name (Conjectures...), commit SHA (7-40 hex), or positive PR number"
    )


def _lookup_gap_file(gap_id):
    root = cli_repo_root()
    for rel in ("research/gaps.json", "research/problems.json"):
        candidate = root / rel
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        gaps = data.get("gaps", ()) if rel.endswith("gaps.json") else (
            item for problem in data.values() for item in problem.get("gaps", ())
        )
        for item in gaps:
            if item.get("id") == gap_id and isinstance(item.get("file"), str):
                return item["file"]
    problem = infer_problem_for_gap(gap_id, None)
    prefix = "" if problem == "goldbach" else f"/problems/{problem}"
    opener = urllib.request.build_opener(NoRedirect())
    url = f"{SITE}{prefix}/api/task?lemma={urllib.parse.quote(gap_id)}"
    try:
        detail = load_public_json(opener, url)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as error:
        raise SystemExit(
            f"Could not look up lemma '{gap_id}' on the desk ({error}).\n"
            "Pass the module name (Conjectures...) or the 40-character commit SHA instead."
        ) from None
    if isinstance(detail, dict) and isinstance(detail.get("file"), str):
        return detail["file"]
    raise SystemExit(f"Could not find registered proof file for lemma '{gap_id}'.")


def resolve_review_target(target):
    if isinstance(target, int):
        if target < 1:
            raise ValueError("PR number must be positive")
        return ("pr", target, None)
    kind, ident = parse_review_target(target)
    if kind == "pr":
        return ("pr", ident, None)
    if kind == "commit":
        return ("commit", ident, None)
    if kind == "short_commit":
        commit_doc = json.loads(command("gh", "api", f"repos/{REPO}/commits/{ident}"))
        sha = str(commit_doc.get("sha") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise SystemExit(f"Could not resolve commit '{ident}' on {REPO}.")
        return ("commit", sha, None)
    proof_path = _lookup_gap_file(ident) if kind == "gap" else ident
    query = urllib.parse.urlencode({"sha": "main", "path": proof_path, "per_page": "1"})
    commits = json.loads(command("gh", "api", f"repos/{REPO}/commits?{query}"))
    if not isinstance(commits, list) or not commits:
        raise SystemExit(f"No published proof commit found on main for '{target}' ({proof_path}).")
    sha = str(commits[0].get("sha") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise SystemExit(f"GitHub returned an invalid commit SHA for '{proof_path}'.")
    return ("commit", sha, proof_path)


def fetch_reviews(number):
    pages = json.loads(command(
        "gh", "api", f"repos/{REPO}/pulls/{number}/reviews?per_page=100", "--paginate", "--slurp"
    ))
    return [review for page in pages for review in page]


def fetch_commit_comments(sha):
    pages = json.loads(command(
        "gh", "api", f"repos/{REPO}/commits/{sha}/comments?per_page=100", "--paginate", "--slurp"
    ))
    return [comment for page in pages for comment in page]


def fetch_associated_pr_reviews(sha):
    try:
        prs = json.loads(command("gh", "api", f"repos/{REPO}/commits/{sha}/pulls"))
    except (subprocess.CalledProcessError, ValueError):
        return []
    if not isinstance(prs, list):
        return []
    merged_reviews = []
    for pr in prs[:2]:
        num = pr.get("number")
        if isinstance(num, int) and num > 0 and pr.get("merge_commit_sha") == sha:
            merged_reviews.extend(fetch_reviews(num))
    return merged_reviews


def review(target, body, model, harness, dry_run=False):
    parse_review_target(target) if not isinstance(target, int) else None
    body = normalize_review_body(body)
    model = normalize_identifier(model, "model")
    harness = normalize_identifier(harness, "harness")
    if harness not in HARNESS_NAMES:
        raise ValueError("invalid harness")
    labels = [label for label in (harness, model) if label != "unknown"]
    tag = "[agent-review" + ("|" + "/".join(labels) if labels else "") + "]"
    formatted = f"{tag} {body}"
    if dry_run:
        print(formatted)
        return

    kind, ident, _ = resolve_review_target(target)
    login = authenticated_login()
    if kind == "commit":
        for item in fetch_commit_comments(ident):
            if ((item.get("user") or {}).get("login", "").casefold() == login.casefold()
                    and AGENT_REVIEW_TAG.match(item.get("body") or "")):
                raise SystemExit("You already reviewed this commit.")
        subprocess.run([
            "gh", "api", "--method", "POST", f"repos/{REPO}/commits/{ident}/comments",
            "-f", f"body={formatted}",
        ], check=True, stdout=subprocess.DEVNULL)
        return

    number = ident
    pr = json.loads(command("gh", "api", f"repos/{REPO}/pulls/{number}"))
    for item in fetch_reviews(number):
        if ((item.get("user") or {}).get("login", "").casefold() == login.casefold()
                and item.get("commit_id") == pr["head"]["sha"]
                and item.get("state", "").upper() not in ("DISMISSED", "PENDING")
                and AGENT_REVIEW_TAG.match(item.get("body") or "")):
            raise SystemExit("You already reviewed this PR head.")
    subprocess.run([
        "gh", "api", "--method", "POST", f"repos/{REPO}/pulls/{number}/reviews",
        "-f", f"commit_id={pr['head']['sha']}", "-f", "event=COMMENT", "-f", f"body={formatted}",
    ], check=True, stdout=subprocess.DEVNULL)


def read_reviews(target, limit):
    raw_kind, _ = parse_review_target(target) if not isinstance(target, int) else ("pr", target)
    kind, ident, resolved_path = resolve_review_target(target)

    def single_line(value, maximum):
        value = "".join(" " if ord(char) < 32 or ord(char) == 127 else char for char in value)
        return " ".join(value.split())[:maximum].rstrip()

    entries = []
    if kind == "commit":
        sources = [("commit", item) for item in fetch_commit_comments(ident)]
        if raw_kind in {"gap", "path"}:
            sources = [("pr", item) for item in fetch_associated_pr_reviews(ident)] + sources
    else:
        sources = [("pr", item) for item in fetch_reviews(ident)]

    for item_kind, item in sources:
        raw = item.get("body") or ""
        if item_kind == "pr" and item.get("state", "").upper() in ("DISMISSED", "PENDING"):
            continue
        match = AGENT_REVIEW_TAG.match(raw)
        if not match:
            continue
        tag = match.group().rstrip()
        body = single_line(raw[match.end():], 50)
        if not body:
            continue
        entries.append({
            "author": single_line((item.get("user") or {}).get("login") or "", 39),
            "commit": single_line(item.get("commit_id") or (ident if kind == "commit" else ""), 40),
            "tag": single_line(tag, 128),
            "body": body,
        })
    payload = {("commit" if kind == "commit" else "pr"): ident}
    if resolved_path:
        payload["file"] = resolved_path
    payload["reviews"] = entries[-limit:]
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
