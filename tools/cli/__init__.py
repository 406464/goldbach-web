"""Goldbach 独立命令行工具（`tools/goldbach.py`）的模块化源码包。

【设计意图】
原 `tools/goldbach.py` 为 1,995 行单文件脚本；为兼顾「研发可维护、模块可独立单元测试」与「用户/AI Agent 仍可单文件下载直接运行」两大要求，源码按领域拆为 9 个标准 Python 模块，再由 `tools/build_assets.py` 通过 AST 打包器编译为单文件 `tools/goldbach.py`。

【核心实现】
统一导出 9 个子模块（`config` / `http_auth` / `models` / `lean_guard` / `catalogue` / `review` / `submissions` / `recovery` / `entrypoint`），支持在测试中直接 `from tools.cli import ...`。
"""

from . import (
    catalogue,
    config,
    entrypoint,
    http_auth,
    lean_guard,
    models,
    recovery,
    review,
    submissions,
)

__all__ = [
    "catalogue",
    "config",
    "entrypoint",
    "http_auth",
    "lean_guard",
    "models",
    "recovery",
    "review",
    "submissions",
]
