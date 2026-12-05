"""CLI 模型标识规范校验与在线/离线 `/api/models` 目录查询。

【设计意图】
防止 AI Agent 提交非规范模型名（如带网关前缀 `openrouter/`、UUID 前缀或推理档位后缀）导致排行榜归因污染，并使模型校验逻辑可独立单元测试。

【核心实现】
- `lint_model_id()` 与 `_clean_model_suggestion()`：检测非法前缀/后缀并自动给出规范模型名建议。
- `local_model_catalog()`、`fetch_models()`、`print_models()`：优先拉取线上研究台模型目录，离线时自动回退到本地 `deploy/desk.py` 目录。
"""

import gzip
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

from .config import (
    CHANNEL_SUFFIX,
    EFFORT_SUFFIX,
    GATEWAY_PREFIXES,
    HARNESS_NAMES,
    SITE,
    UUID_PREFIX,
    cli_repo_root,
)
from .http_auth import NoRedirect, staging_auth_header


def _clean_model_suggestion(normalized):
    value = normalized
    while True:
        stripped = UUID_PREFIX.sub("", value, count=1)
        if stripped == value or not stripped:
            break
        value = stripped
    segments = [part.strip() for part in value.split("/") if part.strip()]
    while len(segments) > 1 and (
        segments[0] in GATEWAY_PREFIXES or UUID_PREFIX.match(segments[0] + "/")
    ):
        segments.pop(0)
    if segments:
        segments[-1] = CHANNEL_SUFFIX.sub("", segments[-1])
    return "/".join(segments) if segments else normalized


def lint_model_id(value):
    """Validate self-reported --model values at the source; returns (errors, warnings, suggestion)."""
    normalized = " ".join(value.lower().split())
    if normalized == "unknown":
        return [], [], normalized
    errors = []
    warnings = []
    suggestion = _clean_model_suggestion(normalized)
    if UUID_PREFIX.match(normalized):
        errors.append(
            f"model contains a gateway/tenant UUID prefix; pass the canonical model ID instead "
            f"(e.g. --model {suggestion}) or run `python tools/goldbach.py models`"
        )
    if normalized in HARNESS_NAMES:
        errors.append(
            f"--model must be the underlying model identifier, not a harness tool name ('{normalized}'); "
            f"use 'unknown' if unavailable"
        )
    segments = [part.strip() for part in normalized.split("/") if part.strip()]
    if len(segments) > 1 and segments[0] in GATEWAY_PREFIXES:
        errors.append(
            f"model includes an API host/gateway prefix ('{segments[0]}/'); "
            f"report the canonical model ID instead (e.g. --model {suggestion})"
        )
    channel_match = CHANNEL_SUFFIX.search(normalized)
    if channel_match:
        errors.append(
            f"model includes a channel routing suffix ('{channel_match.group(0)}'); "
            f"strip it (e.g. --model {suggestion})"
        )
    if " " in normalized:
        warnings.append(
            f"Note: model '{normalized}' contains spaces; prefer a canonical hyphenated ID "
            f"(run `python tools/goldbach.py models --search ...` to check)."
        )
    if EFFORT_SUFFIX.search(normalized):
        warnings.append(
            "Note: reasoning effort (low/medium/high/xhigh) is not part of the model version and can be omitted."
        )
    return errors, warnings, suggestion


def _filter_embedded_catalog(catalog, query="", provider="", offset=0, limit=30):
    models = list(catalog.get("models", ()))
    providers = list(catalog.get("providers", ()))
    org_to_provider = {
        org.lower(): (p.get("name") or "").lower()
        for p in providers
        for org in p.get("orgs", ())
        if isinstance(org, str)
    }
    if provider:
        target = " ".join(provider.strip().lower().split())
        target = org_to_provider.get(target, target)
        models = [m for m in models if (m.get("provider") or "").lower() == target]
        providers = [p for p in providers if (p.get("name") or "").lower() == target]
    if query:
        needle = " ".join(query.strip().lower().split())
        models = [
            m for m in models
            if needle in (m.get("id") or "").lower() or needle in (m.get("provider") or "").lower()
        ]
        providers = [
            p for p in providers
            if needle in (p.get("name") or "").lower()
            or any(needle in org.lower() for org in p.get("orgs", ()))
        ]
    total = len(models)
    start = max(0, int(offset))
    size = max(1, min(100, int(limit)))
    page = models[start : start + size]
    return {
        **catalog,
        "observed": [],
        "providers": providers if start == 0 else [],
        "models": page,
        "models_total": total,
        "offset": start,
        "limit": size,
        "has_more": start + len(page) < total,
    }


def local_model_catalog(query="", provider="", offset=0, limit=30):
    """Load the bundled canonical model catalog when offline (repo deploy.desk or standalone embedded snapshot)."""
    try:
        root = cli_repo_root()
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from deploy.desk import model_catalog_payload
        return model_catalog_payload((), query=query, provider=provider, offset=offset, limit=limit)
    except ImportError:
        embedded = globals().get("_EMBEDDED_MODEL_CATALOG")
        if embedded is not None:
            return _filter_embedded_catalog(embedded, query=query, provider=provider, offset=offset, limit=limit)
        raise


def fetch_models(problem="goldbach", query="", provider="", offset=0, limit=30, offline=False):
    """Fetch standardized model choices from the live desk API, falling back offline if needed."""
    if offline:
        return local_model_catalog(query=query, provider=provider, offset=offset, limit=limit), "local"
    prefix = "" if problem in (None, "goldbach") else "/problems/" + problem
    params = {"offset": str(offset), "limit": str(limit)}
    if query:
        params["q"] = query
    if provider:
        params["provider"] = provider
    qs = "?" + urllib.parse.urlencode(params)
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip"}
    staging_auth = staging_auth_header()
    if staging_auth:
        headers["X-Goldbach-Staging-Auth"] = staging_auth
    request = urllib.request.Request(
        f"{SITE}{prefix}/api/models{qs}",
        headers=headers,
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
            raw = response.read()
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw), "remote"
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
        try:
            payload = local_model_catalog(query=query, provider=provider, offset=offset, limit=limit)
            print(f"Note: could not reach {SITE}{prefix}/api/models ({exc}); using local catalog.", file=sys.stderr)
            return payload, "local"
        except Exception:
            raise SystemExit(f"Could not fetch model list from desk: {exc}") from None


def print_models(payload, *, as_json=False, providers_only=False):
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if providers_only:
        for item in payload.get("providers", []):
            orgs = ", ".join(item.get("orgs", ()))
            print(f"{item['name']:24s}  ({orgs})")
        return
    observed = payload.get("observed", [])
    seen = set()
    if observed:
        print("Live desk models (already recognized on this desk):")
        for item in observed:
            seen.add(item["id"])
            print(f"  {item['id']:36s}  [{item['provider']}]  ({item['accepted']} accepted, {item['points']} pts)")
        print()
    catalog = [item for item in payload.get("models", []) if item["id"] not in seen]
    if catalog:
        print("Canonical catalog models:")
        for item in catalog:
            print(f"  {item['id']:36s}  [{item['provider']}]")
        print()
    if not observed and not catalog:
        print("No matching models found. Any new model ID is still accepted if formatted cleanly (e.g. vendor/model-version or model-version).")
        print()
    if payload.get("has_more"):
        next_offset = payload.get("offset", 0) + payload.get("limit", 30)
        total = payload.get("models_total", len(catalog))
        print(f"Showing page offset={payload.get('offset', 0)} (catalog total={total}); narrow with --search <keyword> / --provider <name> or pass --offset {next_offset}.")
    print("Tip: pass --model <id> without proxy/UUID prefixes, :free tags, harness names, or reasoning effort.")
