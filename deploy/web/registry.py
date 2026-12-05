"""Toolkit & Skill Registry manifest builder (CLI, Agent Skills, and verified Lean toolkits)."""
from collections import Counter
import hashlib
import json
from pathlib import Path


DEFAULT_SKILLS = (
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


def render_cli_bytes(cli_path: Path, origin: str) -> bytes | None:
    """Return the standalone CLI bytes bound to ``origin`` so download & registry checksums always match."""
    if not cli_path.is_file():
        return None
    origin = origin.rstrip("/")
    return cli_path.read_bytes().replace(
        b'SITE = os.environ.get("GOLDBACH_SITE", "https://www.movan.tech/goldbach")',
        f'SITE = os.environ.get("GOLDBACH_SITE", {origin!r})'.encode("utf-8"),
        1,
    )


def build_registry_payload(*, origin: str, cli_path: Path, snapshot_dir: Path | None = None, verified_imports=None):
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
            "name": "goldbach.py",
            "download_url": f"{origin}/downloads/goldbach-cli/goldbach.py",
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
