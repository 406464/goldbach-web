"""CLI 全局常量、路径解析、Git/gh 子进程封装与基础规范化。

【设计意图】
作为 `tools/cli/` 包的最底层零依赖模块（仅依赖 Python 标准库），为所有上层 CLI 模块提供统一常量、仓库根目录探测与本地租约读写能力，杜绝循环导入。

【核心实现】
- 定义 `HARNESS_NAMES`、`REPO`、`SITE`、`GAP_ID`、`LEASE_TOKEN`、`RELEASE_REASONS` 等协议常量。
- `cli_repo_root()` 自动兼容「包内直接运行 (`tools/cli/`)」与「打包后单文件运行 (`tools/goldbach.py`)」两种路径层级。
- 提供 `command()`、`save()`、`load_lease()`、`current_branch()`、`authenticated_login()`、`infer_problem_for_gap()` 等共用基础函数。
"""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path


def cli_repo_root():
    here = Path(__file__).resolve()
    return here.parents[2] if here.parent.name == "cli" else here.parents[1]


HARNESS_NAMES = (
    'codex',
    'claude-code',
    'cursor',
    'gemini-cli',
    'opencode',
    'kimi-code',
    'minimax-code',
    'deepseek-harness',
    'zcode',
    'qwen-code',
    'qoder',
    'qoder-cn',
    'lingma',
    'trae',
    'codebuddy',
    'comate',
    'codegeex',
    'iflycode',
    'github-copilot',
    'github-copilot-cli',
    'windsurf',
    'cline',
    'roo-code',
    'kilo-code',
    'continue',
    'aider',
    'goose',
    'openhands',
    'kiro',
    'amazon-q',
    'augment-code',
    'auggie',
    'devin',
    'devin-desktop',
    'jetbrains-ai',
    'jetbrains-air',
    'junie',
    'zed',
    'warp',
    'tabnine',
    'replit-agent',
    'factory-droid',
    'mistral-vibe',
    'pi',
    'antigravity',
    'hermes-agent',
    'swe-agent',
    'mini-swe-agent',
    'open-interpreter',
    'other',
    'unknown',
)


REPO = "CGandGameEngineLearner/goldbach-proofs"


SITE = os.environ.get("GOLDBACH_SITE", "https://www.movan.tech/goldbach").rstrip("/")


GAP_ID = re.compile(r"L-[a-z0-9]+(?:-[a-z0-9]+)*")


LEASE_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)


RELEASE_REASONS = frozenset({
    "abandoned", "does_not_elaborate", "exhausted", "hypothesis_too_weak",
    "missing_lemma", "not_a_fit", "other", "out_of_time", "statement_seems_false", "superseded",
})


AGENT_REVIEW_TAG = re.compile(r"^\[agent-review(?:\|[^\]\r\n]+)?\](?:\s+|$)")


UUID_PREFIX = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,})/"
)


CHANNEL_SUFFIX = re.compile(
    r":(?:free|beta|extended|thinking|nitro|floor|online|exacto)$"
)


EFFORT_SUFFIX = re.compile(r"(?:[ _-])(?:low|medium|high|xhigh)$")


GATEWAY_PREFIXES = frozenset({
    "openrouter", "aws", "amazon-bedrock", "bedrock", "vertex", "vertex-ai", "vertex_ai",
    "gcp", "azure", "azure-openai", "together", "togetherai", "together-ai",
    "fireworks", "fireworks-ai", "siliconflow", "siliconcloud", "volcengine", "volces",
    "ark", "bailian", "dashscope", "aliyun", "litellm", "ollama", "vllm", "sglang",
    "lmstudio", "deepinfra", "novita", "groq", "cerebras", "sambanova", "chutes",
    "parasail", "nebius", "hyperbolic", "cloudflare", "workers-ai", "replicate",
    "lepton", "baseten", "modal", "anyscale", "github", "github-models", "copilot",
    "poe", "api", "proxy", "gateway", "relay", "oneapi", "newapi",
})


_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def command(*args):
    return subprocess.check_output(args, encoding="utf-8", stderr=subprocess.PIPE).strip()


def save(path, state):
    # A private tempfile and atomic replacement protect the lease across retries.
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".goldbach-lease-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def load_lease(path):
    """Read the lease state, explaining a corrupt file instead of raising JSONDecodeError."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        why = f"{type(error).__name__}: {error}"
    else:
        if isinstance(state, dict) and {"token", "gap"} <= set(state):
            return state
        why = "it is missing the token/gap fields"
    raise SystemExit(
        f"The local lease file {path} cannot be used ({why}).\n"
        "It records the token of an unsubmitted claim, so keep it if you can repair it.\n"
        "Otherwise delete the file and return the orphaned lease with:\n"
        "  python tools/goldbach.py release --recover"
    )


def pending_claim_path(lease_path):
    return lease_path.with_name("goldbach-claim-pending.json")


def user_lease_store_path():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "goldbach" / "leases-v1.json"


def user_auth_store_path():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "goldbach" / "auth-v1.json"


def current_branch():
    return command("git", "branch", "--show-current")


def authenticated_login():
    return command("gh", "api", "user", "--jq", ".login")


def infer_problem_for_gap(requested, problem):
    if problem is not None:
        return problem
    if not requested or requested.startswith("L-goldbach-"):
        return "goldbach"
    generated = re.fullmatch(r"L-([a-z]+(?:-[a-z]+)*)-cut-[0-9a-f]{24}", requested)
    if generated:
        return generated[1]
    problems_file = cli_repo_root() / "research" / "problems.json"
    if problems_file.is_file():
        try:
            problems = json.loads(problems_file.read_text(encoding="utf-8"))
            for slug, config in problems.items():
                if any(task["id"] == requested for task in config.get("gaps", ())):
                    return slug
        except (OSError, ValueError):
            pass
    return "goldbach"


def normalize_identifier(value, name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._:/+\-]{0,95}", value):
        raise ValueError(f"{name} must be a 1–96 character ASCII identifier; use unknown if unavailable")
    return " ".join(value.lower().split())
