# Modular Frontend & Standalone CLI Sources

`deploy/site.js`, `deploy/site.css`, and `tools/goldbach.py` are distributed as single files for zero extra HTTP roundtrips and standalone CLI downloads (`/downloads/goldbach-cli/goldbach.py`).

Edit the small focused, independently testable source modules instead of editing the bundled files directly:

- `deploy/src/js/*.mjs` — genuine ES Modules (`import`/`export`, centralized `appState`, tested natively in Node via `deploy/tests/site-modules.test.mjs`) → bundled into `deploy/site.js`
- `deploy/src/css/*.css` — 12 architectural CSS layers with a single consolidated `:root` token block and brace validation → bundled into `deploy/site.css`
- `tools/cli/*.py` — genuine importable Python package (`from tools.cli import ...`, tested directly in `tests/test_web_modules.py`) → AST-bundled into standalone `tools/goldbach.py`

After editing any module, run:

```bash
python3 tools/build_assets.py
```

`sh ops/check.sh` runs `python3 tools/build_assets.py --check`, `node --check`, Node ES Module tests, and Python unit tests to ensure bundled outputs never drift from modular sources.
