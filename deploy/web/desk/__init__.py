"""Goldbach 研究台（Desk）子模块包入口。

【设计意图】
将原 `deploy/desk.py`（2,961 行）按单一职责拆分为 11 个可独立演进的领域模块（`protocol`、`schema`、`models`、
`moderation`、`display`、`rewards`、`auth_recover`、`claim`、`submissions`、`verdicts`、`scoring`），
隔离表结构演进、心跳报备、1 小时共享奖池、认领提交、裁决核验与风控审计，降低多人并行协作冲突。

【核心实现】
- 作为 `deploy.web.desk` Python 包容器，供门面 `deploy/desk.py` 装配全部 8 个业务 Mixin 与 3 个基础模块。
- 各子模块同时支持包相对导入与脚本路径导入，保证热重载与离线测试环境一致可用。
"""
