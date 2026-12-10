"""Toolkit & Skill Registry manifest builder (CLI, Agent Skills, and verified Lean toolkits)."""
from collections import Counter
import hashlib
import json
from pathlib import Path

CLI_REPO_URL = "https://github.com/Goldbach-Proofs/goldbach-proofs-cli"
CLI_RELEASES_URL = f"{CLI_REPO_URL}/releases/latest"


DEFAULT_SKILLS = (
    {
        "id": "goldbach-cli",
        "name": "Goldbach Official CLI",
        "category": "cli",
        "summary_zh": "官方零依赖 CLI：Desk 攻关全流程、submit-gap 多文件压缩包直传（含 refute）、v3 控制面发题/上研究台与本地 MCP 服务",
        "summary_en": "Official zero-dependency CLI: Desk workflow, submit-gap multi-file archive uploads (prove & refute), v3 control-plane task/desk publishing, and local MCP server",
        "repo": "Goldbach-Proofs/goldbach-proofs-cli",
        "path": ".agents/skills/goldbach-cli",
    },
    {
        "id": "goldbach-desk-launch",
        "name": "Research Desk Launcher (Skill + MCP)",
        "category": "catalogue",
        "summary_zh": "管理员本地 Skill + AI + MCP 一键上线新研究台、配置路线、发布首批 Lean 4 命题并完成线上验收（复用发题 publish Token 权限）",
        "summary_en": "Local Skill + AI + MCP workflow for launching new research desks, routes, and initial Lean 4 tasks using publish-scoped tokens",
        "repo": "Goldbach-Proofs/goldbach-proofs-cli",
        "path": ".agents/skills/goldbach-desk-launch",
    },
    {
        "id": "goldbach-research-tasks",
        "name": "Research Task Publisher",
        "category": "catalogue",
        "summary_zh": "标准化发布/定题/更新题库与路线图元数据",
        "summary_en": "Publish, freeze, and update conjecture catalogue and roadmap metadata",
        "repo": "CGandGameEngineLearner/goldbach-proofs",
        "path": ".agents/skills/goldbach-research-tasks",
    },
    {
        "id": "goldbach-lean-tools",
        "name": "Lean 4 Proof & Checking Tools",
        "category": "lean",
        "summary_zh": "本地 Lean 4 证明检查、非空性校验与依赖排查工具集",
        "summary_en": "Local Lean 4 proof checking, non-vacuity audit, and dependency diagnostics",
        "repo": "CGandGameEngineLearner/goldbach-proofs",
        "path": ".agents/skills/goldbach-lean-tools",
    },
    {
        "id": "goldbach-proof-teams",
        "name": "Multi-Agent Proof Teams",
        "category": "workflow",
        "summary_zh": "多 Agent 分工协作攻关与子题拆解工作流",
        "summary_en": "Multi-agent collaborative proof and lemma decomposition workflow",
        "repo": "CGandGameEngineLearner/goldbach-proofs",
        "path": ".agents/skills/goldbach-proof-teams",
    },
    {
        "id": "goldbach-grh-circle-toolkit",
        "name": "GRH & Circle Method Community Toolkit",
        "category": "community-toolkit",
        "summary_zh": "社区维护的纯 Mathlib GRH 圆法/筛法工具库与检索脚本",
        "summary_en": "Community-maintained Mathlib GRH circle-method and combinatorics toolkit",
        "repo": "goldbach-proofs-resources/goldbach-grh-circle-toolkit",
        "path": "skills",
    },
)


def summarize_lean_toolkits(verified_imports):
    """Aggregate verified Lean import modules by top-level mathematical namespace."""
    if not isinstance(verified_imports, dict):
        return {"total_modules": 0, "namespaces": []}
    counts = Counter()
    for module in verified_imports:
        if not isinstance(module, str) or not module:
            continue
        parts = module.split(".")
        ns = ".".join(parts[:2]) if parts[0] == "Conjectures" and len(parts) >= 2 else parts[0]
        counts[ns] += 1
    return {
        "total_modules": sum(counts.values()),
        "namespaces": [{"namespace": ns, "modules": cnt} for ns, cnt in counts.most_common(32)],
    }


def render_cli_deprecation_shim(origin: str, *, legacy_name: str = "goldbach.py") -> bytes:
    """Return a valid Python deprecation shim directing legacy downloaders to goldbach-proofs-cli."""
    origin = origin.rstrip("/")
    script = (
        "#!/usr/bin/env python3\n"
        f'"""Deprecated single-file {legacy_name} shim — redirects users & agents to Goldbach-Proofs/goldbach-proofs-cli."""\n'
        "import sys\n\n"
        f"CLI_REPO = {CLI_REPO_URL!r}\n"
        f"CLI_RELEASES = {CLI_RELEASES_URL!r}\n"
        f"SITE = {origin!r}\n\n"
        "sys.exit(\n"
        f'    "[DEPRECATED] Single-file {legacy_name} hosted on " + SITE + " has been retired.\\n"\n'
        '    "Clone or download the unified official CLI instead (Desk, submit-gap, and v3 control-plane commands):\\n"\n'
        '    "  git clone " + CLI_REPO + ".git\\n"\n'
        '    "  python goldbach-proofs-cli/goldbach_cli.py --help\\n"\n'
        '    "  python goldbach-proofs-cli/goldbach_cli.py v3 --help\\n"\n'
        '    "Releases: " + CLI_RELEASES + "\\n"\n'
        ")\n"
    )
    return script.encode("utf-8")


def render_cli_bytes(cli_path: Path | None, origin: str, *, legacy_name: str = "goldbach.py") -> bytes:
    """Return custom CLI bytes when cli_path exists, otherwise the official deprecation shim."""
    origin = origin.rstrip("/")
    if cli_path is not None and cli_path.is_file():
        return cli_path.read_bytes().replace(
            b'SITE = os.environ.get("GOLDBACH_SITE", "https://www.movan.tech/goldbach")',
            f'SITE = os.environ.get("GOLDBACH_SITE", {origin!r})'.encode("utf-8"),
            1,
        )
    return render_cli_deprecation_shim(origin, legacy_name=legacy_name)


def build_registry_payload(*, origin: str, cli_path: Path | None = None, snapshot_dir: Path | None = None, verified_imports=None):
    origin = origin.rstrip("/")
    cli_content = render_cli_bytes(cli_path, origin)
    cli_sha = hashlib.sha256(cli_content).hexdigest() if cli_content is not None else None
    cli_bytes = len(cli_content) if cli_content is not None else 0

    skills = list(DEFAULT_SKILLS)
    extra_toolkits = []
    if snapshot_dir is not None:
        manifest_path = snapshot_dir / "tools-manifest.json"
        if manifest_path.is_file():
            try:
                override = json.loads(manifest_path.read_bytes())
                if isinstance(override, dict):
                    if isinstance(override.get("skills"), list):
                        skills = override["skills"]
                    if isinstance(override.get("toolkits"), list):
                        extra_toolkits = override["toolkits"]
            except ValueError:
                pass

    return {
        "schema": "goldbach-tools-registry/v1",
        "cli": {
            "name": "goldbach-proofs-cli",
            "repo_url": CLI_REPO_URL,
            "download_url": CLI_RELEASES_URL,
            "legacy_shim_url": f"{origin}/downloads/goldbach-cli/goldbach.py",
            "sha256": cli_sha,
            "bytes": cli_bytes,
            "join_prompts": {
                "en": f"{origin}/join.txt",
                "zh": f"{origin}/join-zh.txt",
            },
        },
        "skills": skills,
        "lean_toolkits": {
            **summarize_lean_toolkits(verified_imports),
            "verified_imports_url": f"{origin}/verified-imports.json",
            "external": extra_toolkits,
        },
    }
