"""CLI 禁重定向 HTTP 客户端、GitHub 设备认证与本地租约持久化。

【设计意图】
把所有网络请求、防重定向安全策略、贡献者 90 天通行证缓存与本地租约记录集中管理，使业务流程模块（认领/提交/找回）不必关心底层 HTTP 细节与鉴权刷新。

【核心实现】
- `NoRedirect` 与 `DeskRefusal`：禁止静默跨站重定向并结构化传递研究台拒绝原因。
- `desk()`、`load_public_json()`、`manifest_digest()`：研究台 RPC 调用与公开目录哈希计算。
- `authorize_contributor_device()`、`ensure_contributor_pass()`、`load/save_cached_contributor_pass()`、`record/forget_user_lease()`、`release_quietly()`。
"""

import base64
import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import (
    LEASE_TOKEN,
    SITE,
    _RETRYABLE_STATUS,
    save,
    user_auth_store_path,
    user_lease_store_path,
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DeskRefusal(SystemExit):
    def __init__(self, action, status, reason, *, hint="", details=None):
        self.status = status
        self.reason = reason
        self.details = details or {}
        suffix = f" ({hint})" if hint else ""
        super().__init__(f"Desk {action} failed ({status}): {reason}{suffix}")


def staging_auth_header():
    raw = os.environ.get("GOLDBACH_STAGING_AUTH", "").strip()
    if not raw:
        return None
    if raw.startswith("Basic "):
        return raw
    return "Basic " + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def desk(action, data, token=None, *, problem="goldbach", auth_pass=None):
    prefix = "" if problem == "goldbach" else "/problems/" + problem
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    staging_auth = staging_auth_header()
    if staging_auth:
        headers["X-Goldbach-Staging-Auth"] = staging_auth
    if token:
        headers["Authorization"] = "Bearer " + token
    if auth_pass:
        headers["X-Goldbach-Auth"] = auth_pass
    if action in {"claim", "recover", "submit"} and os.environ.get("GOLDBACH_FLEET_FILE"):
        headers["X-Goldbach-Fleet"] = Path(os.environ["GOLDBACH_FLEET_FILE"]).read_text(encoding="ascii").strip()
    payload = json.dumps(data).encode()
    if action == "claim" and isinstance(data.get("token"), str):
        attempts = 2
    elif action in {"recover", "auth-device-start"}:
        attempts = 3
    else:
        attempts = 1
    for attempt in range(attempts):
        request = urllib.request.Request(
            f"{SITE}{prefix}/api/desk/{action}", data=payload, headers=headers
        )
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            if attempt + 1 < attempts and error.code in {502, 503, 504}:
                time.sleep(1)
                continue
            try:
                body = json.loads(error.read(4096))
                message = body.get("error", "request refused") if isinstance(body, dict) else "request refused"
            except (ValueError, AttributeError):
                body = {}
                message = "request refused"
            if token:
                message = str(message).replace(token, "[hidden]")
            if isinstance(data.get("token"), str):
                message = str(message).replace(data["token"], "[hidden]")
            hint = ""
            if message == "already_reporting":
                hint = f"reporting {body.get('gap')} on {body.get('desk')}; use report GAP --replace {body.get('lease_id')} to switch"
            if isinstance(body, dict) and isinstance(body.get("reasons"), dict) and body["reasons"]:
                items = [(str(k), str(v)) for k, v in body["reasons"].items()]
                hint = "; ".join(f"{k}: {v}" for k, v in items[:5])
                if len(items) > 5:
                    hint += f"; +{len(items) - 5} more"
            raise DeskRefusal(action, error.code, message, hint=hint, details=body if isinstance(body, dict) else {}) from None
        except (urllib.error.URLError, TimeoutError) as error:
            if attempt + 1 < attempts:
                time.sleep(1)
                continue
            reason = getattr(error, "reason", error)
            raise SystemExit(f"Could not reach the Goldbach desk: {reason}") from None


def load_public_json(opener, url):
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip"}
    staging_auth = staging_auth_header()
    if staging_auth and isinstance(url, str) and url.startswith(SITE + "/"):
        headers["X-Goldbach-Staging-Auth"] = staging_auth
    request = urllib.request.Request(url, headers=headers)
    with opener.open(request, timeout=30) as response:
        content = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            content = gzip.decompress(content)
    return json.loads(content)


def manifest_digest(manifest):
    return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()


def load_cached_contributor_pass(handle):
    if not handle:
        return None
    try:
        store = user_auth_store_path()
        if not store.is_file():
            return None
        entries = json.loads(store.read_text(encoding="utf-8"))
        if not isinstance(entries, dict):
            return None
        item = entries.get(handle.lower())
        if (isinstance(item, dict)
                and isinstance(item.get("contributor_pass"), str)
                and isinstance(item.get("expires_at"), int)
                and item["expires_at"] > int(time.time()) + 3600):
            return item["contributor_pass"]
    except (OSError, ValueError):
        return None
    return None


def save_cached_contributor_pass(handle, contributor_pass, github_uid, expires_at):
    store = user_auth_store_path()
    store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        entries = json.loads(store.read_text(encoding="utf-8")) if store.is_file() else {}
        if not isinstance(entries, dict):
            entries = {}
    except (OSError, ValueError):
        entries = {}
    entries[handle.lower()] = {
        "contributor_pass": contributor_pass,
        "github_uid": github_uid,
        "expires_at": expires_at,
        "updated_at": int(time.time()),
    }
    save(store, entries)
    try:
        os.chmod(store, 0o600)
    except OSError:
        pass


def authorize_contributor_device(problem, handle):
    device_url = "https://github.com/login/device"
    grant = desk("auth-device-start", {"handle": handle}, problem=problem)
    code, ticket = grant.get("user_code"), grant.get("ticket")
    expires = grant.get("expires_at")
    if (grant.get("state") != "authorization_pending" or grant.get("verification_uri") != device_url
            or not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", code)
            or not isinstance(ticket, str) or not LEASE_TOKEN.fullmatch(ticket)
            or type(expires) is not int or not 0 < expires - int(time.time()) <= 1800):
        raise SystemExit("The Goldbach desk returned an invalid GitHub authorization request.")
    print(f"Open {device_url}, enter {code}, and approve Goldbach as @{handle}.", file=sys.stderr, flush=True)
    transient_errors = 0
    delay = grant.get("retry_after")
    while True:
        if type(delay) is not int or not 1 <= delay <= 1800:
            raise SystemExit("The Goldbach desk returned an invalid authorization interval.")
        if time.time() + delay >= expires:
            raise SystemExit("GitHub authorization expired. Run `python tools/goldbach.py auth` to retry.")
        time.sleep(delay)
        try:
            grant = desk("auth-device-poll", {"ticket": ticket}, problem=problem)
        except DeskRefusal as refusal:
            if refusal.status in _RETRYABLE_STATUS and transient_errors < 6:
                transient_errors += 1
                print(
                    f"Note: {refusal}; retrying authorization poll in {delay}s ({transient_errors}/6).",
                    file=sys.stderr, flush=True,
                )
                continue
            raise
        except SystemExit as failure:
            if transient_errors < 6:
                transient_errors += 1
                print(
                    f"Note: {failure}; retrying authorization poll in {delay}s ({transient_errors}/6).",
                    file=sys.stderr, flush=True,
                )
                continue
            raise
        transient_errors = 0
        if grant.get("state") == "authorization_pending":
            delay = grant.get("retry_after")
            continue
        authorized_handle = grant.get("handle")
        if (not isinstance(authorized_handle, str) or authorized_handle.casefold() != handle.casefold()
                or not isinstance(grant.get("contributor_pass"), str)
                or not grant["contributor_pass"] or type(grant.get("github_uid")) is not int
                or grant["github_uid"] <= 0 or type(grant.get("expires_at")) is not int
                or grant["expires_at"] <= int(time.time())):
            raise SystemExit("GitHub authorization did not match the current GitHub CLI account.")
        return grant


def ensure_contributor_pass(problem, handle, *, gist=None, challenge_token=None, expires_at=None):
    cached = load_cached_contributor_pass(handle)
    if cached and gist is None:
        return cached
    if gist is not None:
        if not challenge_token or expires_at is None or expires_at < 1:
            raise SystemExit("Provide --challenge <TOKEN> and --expires <UNIX_TIMESTAMP> alongside --gist.")
        verified = desk("auth-verify", {
            "handle": handle,
            "gist": gist,
            "challenge": challenge_token,
            "expires_at": expires_at,
        }, problem=problem)
    else:
        verified = authorize_contributor_device(problem, handle)
    save_cached_contributor_pass(
        handle, verified["contributor_pass"], verified["github_uid"], verified["expires_at"]
    )
    return verified["contributor_pass"]


def record_user_lease(token, *, handle, problem, gap=None, kind="prove"):
    if not isinstance(token, str) or not LEASE_TOKEN.fullmatch(token):
        return
    try:
        store = user_lease_store_path()
        store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        entries = json.loads(store.read_text(encoding="utf-8")) if store.is_file() else []
        if not isinstance(entries, list):
            entries = []
        entries = [item for item in entries if isinstance(item, dict) and item.get("token") != token]
        entries.append({
            "token": token,
            "handle": handle.lower(),
            "problem": problem,
            "gap": gap,
            "kind": kind,
            "updated_at": int(time.time()),
        })
        save(store, entries[-256:])
    except (OSError, ValueError):
        pass


def forget_user_lease(token):
    try:
        store = user_lease_store_path()
        if not store.is_file():
            return
        entries = json.loads(store.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            return
        filtered = [item for item in entries if isinstance(item, dict) and item.get("token") != token]
        if len(filtered) != len(entries):
            save(store, filtered)
    except (OSError, ValueError):
        pass


def release_quietly(token, *, problem="goldbach", reason="abandoned"):
    try:
        desk("release", {"reason": reason}, token, problem=problem)
        forget_user_lease(token)
        return True
    except DeskRefusal as refusal:
        if refusal.reason in {"invalid_lease", "lease_released", "lease_expired", "lease_completed"}:
            forget_user_lease(token)
            return False
        raise
