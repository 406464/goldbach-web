# 三库上线后追加猜想与研究题

适用于已按[第一阶段维护手册](phase1-maintenance.md)绑定三库写端的站点。旧的题库同步流程可以生成候选快照。更新 `content/current` 本身不会改变已放行的题库，也不要重新执行首次迁移。操作员先预览变更，核对通过后将当前停写工作库、整套题库和图谱切换到同一新批次。

## 准备完整快照

从受信的题库发布流程取得同一次构建的独立版本目录，核对来源及已批准的 40 位提交号。输入必须和状态目录分开，使用版本目录本身，不使用会被定时器切换的 `current` 符号链接。不得从不同快照拼接文件。

- 提供 `gaps.json`、`problems.json`、`history.json`、`revision`、`openings.json`、`verified-imports.json`、`proof-base-revision`、`dependency-overlay.json` 和无 WAL、SHM、journal 的 `fact-graph.sqlite`。可带 `ROADMAP.md`。拒绝链接和多硬链接文件。
- `history.json` 末项的 `sha` 与依赖层的 `source_sha` 必须等于新版本。证明基线取原始验证清单 SHA-256 的前 16 位。脚本重建图谱并逐行核对节点、边及除构建时间外的元信息。它不联网核准上游 Git 提交，也不执行 Lean 核验。生产使用经审核的正式构建产物。
- 每次传入**完整题库**。只改一桌也须保留其余原有桌、任务、路线、顺序和历史内容。可在末尾追加新桌、新路线、新题及子桌路线中的新题引用。已有桌的公开或保留状态沿用当前控制面。禁止借题库发布改写既有任务声明、依赖、结论、开题时间和验证证据。移桌、纠错和下架需另行复核。
- 新桌名采用不超过 32 字符的小写英文单词，以单个连字符分隔。不得占用主桌或旧库文件名，例如 `platform`、`verdicts`、`link-clicks`、`task-display`。提供中英双语的 `title`、`summary`、`question`，非空 `formula`、`roadmap` 和 `gaps`。默认公开。先入保留池时明确指定 `"visibility": "reserve"`。
- 新题 ID 以 `L-桌名-` 开头且全局唯一，不能复用已有记录、历史开题、拆题、模块或文件。提供 `Conjectures.*` 模块、相应 `lean/Conjectures/…/Example.lean` 文件路径、声明、双语 `plain_statement` 与真实开题时间。声明保留原换行。新增依赖必须存在且不能成环。
- 主桌任务用 `track` 对应 `tracks[].id`。子桌在 `roadmap[].tasks` 中追加带 `id`、`zh`、`en` 的任务，路线的 `zh` 和 `en` 都是标题及说明两项。路线标识依次取 `route_id`、`route_source`、`stage-序号`。新桌会建立五类独立序列，并同步新任务的开题记录、活动库版本及回执。

## 维护窗口内预览和发布

先按维护手册停止写入并排空任务。生产 Compose 宿主机使用 `sudo python3 -B ops/phase1_site.py hold`，确认站点处于维护状态，所有独立写端、旧槽和题库同步任务已暂停。下面的命令在同版发布目录中以网站服务用户执行，路径按实际挂载调整。状态目录、源快照和备份目录相互独立。预留一套备份、一个完整工作副本及重建图谱的空间。

```bash
set -euo pipefail
umask 077
STATE=/var/lib/goldbach-web
CAT=/mnt/goldbach-content/snapshots/已批准的版本号
RUN="$(mktemp -d /mnt/goldbach-backups/catalogue-XXXXXXXX)"
ADMIN=(python3 -B ops/phase1_recovery.py)
ARGS=(--environment production --state-dir "$STATE")

"${ADMIN[@]}" backup "${ARGS[@]}" --output "$RUN/before" | tee "$RUN/receipt.json"
SHA="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["manifest_sha256"])' < "$RUN/receipt.json")"
"${ADMIN[@]}" verify --environment production --backup "$RUN/before" --manifest-sha256 "$SHA"
"${ADMIN[@]}" plan-catalogue "${ARGS[@]}" --catalogue "$CAT" | tee "$RUN/plan.json"
```

将备份摘要独立保存。人工核对 `previous_revision`、`revision`、`desks_added`、`tasks_added`、`routes_added` 和 `graph_sha256`。预览会在副本上跑完候选检查并丢弃副本，不切换批次。审核通过后在同一终端执行。

```bash
PLAN="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["plan_sha256"])' < "$RUN/plan.json")"
"${ADMIN[@]}" publish-catalogue "${ARGS[@]}" --catalogue "$CAT" --plan-sha256 "$PLAN"
```

`plan_sha256` 绑定停写批次、库摘要及待发布文件。若输入或基础批次发生变化，重新预览并审核。发布期间只写独立副本，完成后一次切换绑定。新批次仍为维护状态。核对发布结果及启用前检查，再在生产宿主机执行 `sudo python3 -B ops/phase1_site.py open --confirm-writers-stopped` 同时恢复读写，检查新桌、新题、依赖图、旧任务和公开范围。

## 撤回

发布后**尚未产生新写入**且仍处于停写状态，可以执行下列命令退回前一批，复核后再恢复读写。

```bash
"${ADMIN[@]}" revert "${ARGS[@]}"
```

若已放行，先再次执行 `hold` 并完整备份最新批次。后台初始化也可能产生写入。当前库摘要与发布时不一致会拒绝撤回，保留所有新数据，在最新副本上修复并独立验收。操作报错时保持维护，先核对当前绑定、版本和日志，禁止覆盖工作库或手动更换绑定文件。
