#!/usr/bin/env python3
"""Deterministic zero-dependency bundler & drift checker for modular JS, CSS, and standalone CLI sources.

Why bundle into single files instead of runtime multi-file loading?
- deploy/site.js & deploy/site.css stay single gzip-cached HTTP requests with zero extra roundtrips.
- tools/goldbach.py stays a single self-contained downloadable script (/downloads/goldbach-cli/goldbach.py).
- Maintainers and AI agents work in genuinely modular, independently testable sources:
  - tools/cli/    : true importable Python package bundled via AST into tools/goldbach.py
  - deploy/src/js/: genuine ES Modules (.mjs) bundled into deploy/site.js
  - deploy/src/css/: architectural CSS layers with consolidated :root tokens bundled into deploy/site.css
- `ops/check.sh` runs `python3 tools/build_assets.py --check` to guarantee outputs never drift.
"""

import argparse
import ast
from html import escape as html_escape
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

JS_MODULES = (
    "config.mjs",
    "state.mjs",
    "motion.mjs",
    "dom.mjs",
    "api.mjs",
    "evidence.mjs",
    "tasks.mjs",
    "rankings.mjs",
    "records.mjs",
    "research-map.mjs",
    "marquee.mjs",
    "chrome.mjs",
    "main.mjs",
)

CSS_MODULES = (
    "01-tokens.css",
    "02-base-layout.css",
    "03-desk-tables.css",
    "04-sponsors-marquee.css",
    "05-rankings.css",
    "06-proof-desk-theme.css",
    "07-community-agents.css",
    "08-research-map.css",
    "09-fluid-layout.css",
    "10-responsive.css",
    "11-motion-dialogs.css",
    "12-dark-theme.css",
)

CLI_MODULES = (
    "config.py",
    "http_auth.py",
    "models.py",
    "lean_guard.py",
    "catalogue.py",
    "review.py",
    "submissions.py",
    "recovery.py",
    "entrypoint.py",
)

BUNDLES = (
    ("deploy/src/js", JS_MODULES, "deploy/site.js", "js-esm"),
    ("deploy/src/css", CSS_MODULES, "deploy/site.css", "css-layers"),
    ("tools/cli", CLI_MODULES, "tools/goldbach.py", "python-ast"),
)

_ESM_IMPORT_RE = re.compile(
    r"^[ \t]*import\s+(?:\{[\s\S]*?\}|\*\s+as\s+\w+|\w+)\s+from\s+['\"]\.\/[^'\"]+\.mjs['\"];?[ \t]*\n?",
    re.MULTILINE,
)
_ESM_EXPORT_DECL_RE = re.compile(
    r"^export\s+(?=(?:async\s+)?function\b|const\b|let\b|var\b|class\b)",
    re.MULTILINE,
)


def _check_css_braces(text: str, label: str) -> None:
    depth = 0
    in_comment = False
    in_str = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_comment:
            if ch == "*" and nxt == "/":
                in_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_comment = True
            i += 2
            continue
        if ch in ("'", '"'):
            in_str = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise ValueError(f"Unmatched closing brace in {label}")
        i += 1
    if in_comment:
        raise ValueError(f"Unterminated CSS comment in {label}")
    if depth != 0:
        raise ValueError(f"Unbalanced CSS braces in {label} (depth={depth})")


def _load_prompts_module():
    from deploy.web import prompts as prompts_mod

    return prompts_mod


def _build_embedded_prompt_fragments() -> str:
    fragments = _load_prompts_module().frontend_prompt_fragments()
    compact = json.dumps(fragments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"const _EMBEDDED_PROMPT_FRAGMENTS = {compact};"


def bundle_esm_js(src_dir: Path, module_names: tuple[str, ...]) -> bytes:
    """Bundle local ES Modules (.mjs) in topological order into a single strict browser IIFE."""
    sections: list[str] = []
    for mod_name in module_names:
        path = src_dir / mod_name
        if not path.is_file():
            raise FileNotFoundError(f"Missing JS module: {path}")
        text = path.read_text(encoding="utf-8")
        text = _ESM_IMPORT_RE.sub("", text)
        text = _ESM_EXPORT_DECL_RE.sub("", text)
        body = text.strip()
        if body:
            sections.append(f"// --- deploy/src/js/{mod_name} ---\n{body}")
    assembled = (
        "'use strict';\n"
        "// Generated from ES Modules in deploy/src/js/ by tools/build_assets.py — do not edit directly.\n"
        "(() => {\n\n"
        + _build_embedded_prompt_fragments()
        + "\n\n"
        + "\n\n".join(sections)
        + "\n\n})();\n"
    )
    return assembled.encode("utf-8")


def bundle_css_layers(src_dir: Path, layer_names: tuple[str, ...]) -> bytes:
    """Bundle architectural CSS layers in strict cascade order and validate syntax invariants."""
    sections: list[str] = []
    for layer_name in layer_names:
        path = src_dir / layer_name
        if not path.is_file():
            raise FileNotFoundError(f"Missing CSS layer: {path}")
        text = path.read_text(encoding="utf-8")
        _check_css_braces(text, f"deploy/src/css/{layer_name}")
        body = text.strip()
        if body:
            sections.append(f"/* === deploy/src/css/{layer_name} === */\n{body}")
    assembled = (
        "/* Generated from CSS layers in deploy/src/css/ by tools/build_assets.py — do not edit directly. */\n\n"
        + "\n\n".join(sections)
        + "\n"
    )
    _check_css_braces(assembled, "deploy/site.css")
    return assembled.encode("utf-8")


def _build_embedded_model_catalog() -> str:
    """Build a deterministic JSON snapshot of the full canonical model catalog for standalone CLI offline use."""
    models_path = ROOT / "deploy/web/desk/models.py"
    spec = importlib.util.spec_from_file_location("_goldbach_models_snapshot", models_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    first = mod.model_catalog_payload((), offset=0, limit=100)
    all_models = list(first["models"])
    offset = len(all_models)
    while offset < first["models_total"]:
        page = mod.model_catalog_payload((), offset=offset, limit=100)
        if not page["models"]:
            break
        all_models.extend(page["models"])
        offset += len(page["models"])
    payload = {**first, "models": all_models, "models_total": len(all_models), "has_more": False}
    compact = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"_EMBEDDED_MODEL_CATALOG = json.loads({compact!r})"


def bundle_python_package(src_dir: Path, module_names: tuple[str, ...]) -> bytes:
    """Bundle an importable Python package in topological order into one standalone script."""
    plain_imports: set[str] = set()
    from_imports: dict[str, set[tuple[str, str | None]]] = {}
    sections: list[str] = []

    for mod_name in module_names:
        path = src_dir / mod_name
        if not path.is_file():
            raise FileNotFoundError(f"Missing CLI module: {path}")
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        lines = source.splitlines()
        drop_lines: set[int] = set()

        for idx, node in enumerate(tree.body):
            if (
                idx == 0
                and isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                drop_lines.update(range(node.lineno, node.end_lineno + 1))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    entry = f"{alias.name} as {alias.asname}" if alias.asname else alias.name
                    plain_imports.add(entry)
                drop_lines.update(range(node.lineno, node.end_lineno + 1))
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    bucket = from_imports.setdefault(node.module, set())
                    for alias in node.names:
                        bucket.add((alias.name, alias.asname))
                drop_lines.update(range(node.lineno, node.end_lineno + 1))

        kept = [line for lineno, line in enumerate(lines, start=1) if lineno not in drop_lines]
        body = "\n".join(kept).strip()
        if body:
            sections.append(f"# --- tools/cli/{mod_name} ---\n\n{body}")

    import_lines = [f"import {name}" for name in sorted(plain_imports)]
    for module in sorted(from_imports):
        names = ", ".join(
            f"{name} as {asname}" if asname else name
            for name, asname in sorted(from_imports[module])
        )
        import_lines.append(f"from {module} import {names}")

    header = (
        "#!/usr/bin/env python3\n"
        '"""Claim, submit, and release Goldbach research desk tasks."""\n'
        "# Generated from modular sources in tools/cli/ by tools/build_assets.py — do not edit directly.\n\n"
        + "\n".join(import_lines)
        + "\n\n\n"
        + _build_embedded_model_catalog()
        + "\n\n\n"
    )
    assembled = header + "\n\n\n".join(sections) + "\n"
    ast.parse(assembled, filename="tools/goldbach.py")
    return assembled.encode("utf-8")


def build_bundle(rel_src: str, spec: tuple[str, ...], mode: str) -> tuple[bytes, int]:
    src_dir = ROOT / rel_src
    if mode == "js-esm":
        return bundle_esm_js(src_dir, spec), len(spec)
    if mode == "css-layers":
        return bundle_css_layers(src_dir, spec), len(spec)
    if mode == "python-ast":
        return bundle_python_package(src_dir, spec), len(spec)
    raise ValueError(f"Unknown bundle mode: {mode}")


_AGENT_PROMPT_RE = re.compile(r'(<p id="agent-prompt"[^>]*>).*?(</p>)', re.S)


def sync_prompt_artifacts(check: bool) -> list[str]:
    """Generate or verify join-zh.txt, join.txt, and default #agent-prompt in zh.html / en.html."""
    prompts = _load_prompts_module()
    drifted: list[str] = []

    for lang, rel_out in (("zh", "deploy/join-zh.txt"), ("en", "deploy/join.txt")):
        out_path = ROOT / rel_out
        built = prompts.render_join_guide(prompts.DEFAULT_PUBLIC_SITE, "goldbach", lang).encode("utf-8")
        if check:
            current = out_path.read_bytes() if out_path.exists() else b""
            if current != built:
                drifted.append(rel_out)
        else:
            out_path.write_bytes(built)
            print(f"Built {rel_out} ({len(built)} bytes from deploy/web/prompts.py)")

    for lang, rel_html in (("zh", "deploy/zh.html"), ("en", "deploy/en.html")):
        html_path = ROOT / rel_html
        current_text = html_path.read_text(encoding="utf-8")
        rendered_prompt = html_escape(prompts.render_home_prompt(prompts.DEFAULT_PUBLIC_SITE, "goldbach", lang))
        updated_text, count = _AGENT_PROMPT_RE.subn(
            lambda m: m[1] + rendered_prompt + m[2], current_text, count=1
        )
        if count != 1:
            raise ValueError(f"Missing #agent-prompt element in {rel_html}")
        if check:
            if current_text != updated_text:
                drifted.append(rel_html)
        else:
            if current_text != updated_text:
                html_path.write_text(updated_text, encoding="utf-8")
            print(f"Synced #agent-prompt in {rel_html} from deploy/web/prompts.py")

    return drifted


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build or verify assembled Goldbach web/CLI assets.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--upload", action="store_true", help="Publish and verify the built frontend, then export preview HTML")
    parser.add_argument("--dry-run", action="store_true", help="Show prospective object keys without uploads or local writes")
    parser.add_argument("--staging", action="store_true", help="Record the verified frontend for the offline staging site")
    parser.add_argument("--preview-dir", type=Path, help="Output directory for local release HTML")
    group.add_argument("--check", action="store_true", help="Fail if assembled files differ from modular sources.")
    args = parser.parse_args(argv)
    if args.staging and not args.upload:
        parser.error("--staging requires --upload")
    if args.dry_run:
        if args.check:
            parser.error("--dry-run and --check are separate build modes")
        from deploy.web import static_release
        contents = static_release.files()
        for src, parts, out, mode in BUNDLES:
            name = Path(out).name
            if name in contents:
                contents[name] = contents[name][0], build_bundle(src, parts, mode)[0]
        record = static_release.manifest(contents)
        print(json.dumps({"bundle": record["bundle"], "objects": [
            f"assets/site/{record['bundle']}/{name}" for name in contents]}, indent=2))
        return 0
    if args.preview_dir and (args.check or not (args.upload or os.getenv("GOLDBACH_PUBLISH_ASSETS") == "1")):
        parser.error("--preview-dir needs a build with CDN upload enabled")

    drifted = []
    for rel_src, spec, rel_out, mode in BUNDLES:
        out_path = ROOT / rel_out
        built, count = build_bundle(rel_src, spec, mode)
        if args.check:
            current = out_path.read_bytes() if out_path.exists() else b""
            if current != built:
                drifted.append(rel_out)
        else:
            if not out_path.exists() or out_path.read_bytes() != built:
                out_path.write_bytes(built)
            print(f"Built {rel_out} ({len(built)} bytes from {count} modules via {mode})")

    drifted.extend(sync_prompt_artifacts(check=args.check))

    if args.check:
        if drifted:
            print(
                "Asset bundle drift detected: " + ", ".join(drifted) + ". Run: python3 tools/build_assets.py",
                file=sys.stderr,
            )
            return 1
        print(f"OK: {len(BUNDLES)} assembled bundles and prompt artifacts match modular sources.")
    elif args.upload or os.getenv("GOLDBACH_PUBLISH_ASSETS") == "1":
        from tools.publish_frontend import publish_local
        publish_local(args.preview_dir, staging=args.staging)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
