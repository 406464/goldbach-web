"""统一结构化日志、Request ID 透传与客户端/IP 脱敏辅助（logging_util.py）。

【设计意图】
把分散在 `ops/runtime.py`、`deploy/server.py` 与业务模块中的访问日志、错误日志和关键业务状态跃迁统一到
同一套标准库小时级 JSONL 滚动通道（`$STATE_DIRECTORY/logs/access.jsonl` 与 `events.jsonl`），
通过 `contextvars` 贯通 `request_id`，让任意一条 5xx/409 请求都能与底层业务异常精准关联，且保持零外部依赖。

【核心实现】
- 请求上下文：`new_request_id()`、`set_request_id()`、`current_request_id()`。
- 脱敏分类：`classify_client(user_agent)`（归一化为 browser/cli/ci/ops_agent/bot/other）、`hash_client_ip(ip_key, ip)`。
- 滚动日志工厂与事件上报：`resolve_log_dir()`、`get_jsonl_logger()`、`emit_event()`。
"""

from contextvars import ContextVar
import datetime
import hmac
import json
import logging
from logging.handlers import TimedRotatingFileHandler
import os
from pathlib import Path
from threading import Lock
import uuid

_REQUEST_ID = ContextVar("goldbach_request_id", default="")
_LOGGER_LOCK = Lock()
_LOGGER_CACHE = {}


def new_request_id():
    return uuid.uuid4().hex[:12]


def set_request_id(request_id):
    return _REQUEST_ID.set(request_id or "")


def reset_request_id(token):
    _REQUEST_ID.reset(token)


def current_request_id():
    return _REQUEST_ID.get()


def classify_client(user_agent):
    ua = (user_agent or "").strip().lower()
    if not ua:
        return "other"
    if "goldbach-ops" in ua:
        return "ops_agent"
    if "goldbach-cli" in ua or "python-urllib" in ua or "python-requests" in ua or "curl/" in ua:
        return "cli"
    if "jenkins" in ua or "github-actions" in ua or "goldbach-ci" in ua:
        return "ci"
    if any(token in ua for token in ("bot", "spider", "crawler", "headless", "slurp", "lighthouse")):
        return "bot"
    if any(token in ua for token in ("mozilla/", "safari/", "chrome/", "firefox/", "edg/")):
        return "browser"
    return "other"


def hash_client_ip(ip_key, ip_obj):
    if not ip_key or ip_obj is None:
        return None
    mapped = getattr(ip_obj, "ipv4_mapped", None) or ip_obj
    packed = getattr(mapped, "packed", None)
    if not packed:
        return None
    return hmac.digest(ip_key, packed, "sha256").hex()[:12]


def resolve_log_dir():
    log_dir_env = os.getenv("LOG_DIR")
    if log_dir_env:
        return Path(log_dir_env)
    state_dir = os.getenv("STATE_DIRECTORY")
    if state_dir:
        return Path(state_dir) / "logs"
    return None


def get_jsonl_logger(name, filename, log_dir=None):
    target_dir = Path(log_dir) if log_dir is not None else resolve_log_dir()
    if target_dir is None:
        return None
    cache_key = (name, str(target_dir / filename))
    with _LOGGER_LOCK:
        cached = _LOGGER_CACHE.get(cache_key)
        if cached is not None:
            return cached
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            logger_name = f"goldbach.{name}.{abs(hash(str(target_dir))) % 1000000}"
            logger = logging.getLogger(logger_name)
            logger.setLevel(logging.INFO)
            logger.propagate = False
            if not logger.handlers:
                rotator = TimedRotatingFileHandler(
                    str(target_dir / filename),
                    when="H",
                    interval=1,
                    backupCount=int(os.getenv("LOG_BACKUP_HOURS", "168")),
                    utc=True,
                    encoding="utf-8",
                )
                rotator.setFormatter(logging.Formatter("%(message)s"))
                logger.addHandler(rotator)
            _LOGGER_CACHE[cache_key] = logger
            return logger
        except OSError:
            return None


def emit_event(event, *, level="INFO", desk=None, log_dir=None, **fields):
    """Emit one high-signal structured business or error event to events.jsonl."""
    logger = get_jsonl_logger("events", "events.jsonl", log_dir=log_dir)
    if logger is None:
        return False
    record = {
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "level": str(level).upper(),
        "request_id": current_request_id(),
        "event": event,
    }
    if desk is not None:
        record["desk"] = desk
    for key, value in fields.items():
        if value is not None:
            record[key] = value
    try:
        logger.info(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        return True
    except Exception:
        return False
