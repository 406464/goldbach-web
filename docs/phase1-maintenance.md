# Goldbach 第一阶段维护与放行手册

**发布影响**　此版本合入 dev 后，预发会自动进入维护。另一次经批准的 dev → main 发布才会影响生产。每个新部署提交首次启动均默认维护。先确定窗口、负责人、暂停外部写入的权限、最晚放行时刻和回退时限，再安排合并。不要在非维护窗口合并到生产。

本次实现的终点是经过验收的三库只读网站。网站可恢复浏览，领题、续租、登录、提交、支付、回调与管理写入仍关闭。下一版完成全部写端和恢复能力后，才能让三库成为唯一业务写端。如果本次窗口必须完整恢复读写，先不要发这个版本。

## 1　部署前准备

- 在隔离机演练 [离线迁移](sqlite-3db.md) 和 [业务复核](sqlite-3db-local.md)。记录迁移、复核、恢复的实测时间，预留故障处理和回退余量。确认备份可恢复到一套独立的 21 库。
- 提前通知参与者保存证明和任务记录。安排暂停新作业派发，排空在途工作或将回调保存在有持久重试能力的上游。保存 CI、支付和归档的事件号、最后确认位置和未完成队列。维护服务只返回 503，不接收或保存回调。没有可靠重放能力时先解决这一点。
- 预发使用独立的脱敏演练数据。不得将生产备份、账户、密钥、报告或工作副本推送到仓库或复制给预发。核对部署确实由当前发布包中的 ops/runtime.py 提供服务。确认网关不会缓存、重写维护响应或把 503 转交旧槽，检查镜像域名及旁路。
- 将当前槽、运行版本、配置、定时器和后台进程清单保存到受限目录。确认运行环境、临时空间和归档盘权限。命令使用 Bash、Python 3.12 及项目依赖，示例路径按实际映射调整。放行工具使用与网站相同的 UID，状态目录只授权给受信任的维护人员和服务账号。

## 2　部署后先确认流量已经进入维护

生产示例在宿主机执行。先根据发布回执独立取得目标提交 EXPECTED_SHA，再核对当前活动套接字。只要未确认新槽生效，就按旧服务仍在写入处理。

~~~bash
set -euo pipefail
umask 077
: "${EXPECTED_SHA:?需提供本次已批准的 40 位发布提交}"
SOCK=/opt/goldbach-web-compose/active.sock
sudo /usr/local/sbin/goldbach-prod-slot.sh status
curl -fsS --unix-socket "$SOCK" http://localhost/health |
  python3 -c 'import sys,json; h=json.load(sys.stdin); assert h["site_revision"]==sys.argv[1] and h["environment"]=="production" and h["status"]=="ok" and h["maintenance"] is True and h["writes_enabled"] is False; print(h)' "$EXPECTED_SHA"
curl -fsS --unix-socket "$SOCK" http://localhost/ | grep '服务器维护中'
curl -sS --unix-socket "$SOCK" -i http://localhost/api/overview
~~~

首页按现有双槽探针约定返回 200 和维护提示。普通业务页、所有写请求和 API 应为 503，含 Retry-After 和 no-store。维护页每 120 秒自动刷新。健康接口的 ok 只说明发布服务及静态资源可用。预发仍需 Basic 认证。检查站外入口和镜像入口显示相同页面，清理曾缓存的业务 HTML，不要用真实订单或回调试写。

## 3　切断旧槽和独立写入

1. 暂停后续发布，避免迁移时换槽。核对旧槽没有流量，等待在途事务排空，停止旧槽的 web 容器和其他旧实例，保留其目录与配置。确认旧 TLS 进程、旧 systemd 实例、直连入口和回调客户端都已停止或隔离。不要停止当前提供维护页的槽。
2. 逐项核对实际存在的 goldbach-prod-release.timer、goldbach-afdian-sync.timer 及 service、goldbach-catalogue.timer、goldbach-data.timer、goldbach-compose-data.service、快照同步、备份调度、积分脚本、管理命令和外部任务。逐个暂停相关任务，检查已运行的 service 是否真的退出。单停 timer 不会终止已在执行的写入。
3. 可用下列只读命令盘点。核对其他宿主机、容器与共享磁盘写端，重复观察旧库及 WAL 大小、摘要和文件句柄。不能用一次空结果代替停写证明。若无法确认全局停写，保留维护页，暂不备份切库。

~~~bash
readlink -f "$SOCK"
docker ps --format '{{.Names}}  {{.Status}}'
systemctl list-timers --all | grep goldbach || true
systemctl list-units --all | grep goldbach || true
sudo lsof +D /var/lib/goldbach-web
~~~

## 4　同一个停写窗口内重新备份、迁移和核账

- 完整封存旧目录、WAL、SHM、历史文件、原 32 字节 ip-count.key、密钥、配置、上传包、归档证明以及配套题库、图谱、依赖覆盖层和证明索引。另存异机副本及 SHA-256 清单。在新目录实际恢复验证。不能使用之前的开发快照替代最终备份。
- 用受审计的备份工具在持续停写的窗口内取得独立 SQLite 一致快照。原库和原始归档保持不动。若有日志，在可丢弃还原副本上用 SQLite backup 接口导出自包含的快照，不得单拷活库主文件或在源库删除日志。独立快照目录应有 state/、state/control-plane/platform.sqlite3 与 content/current/fact-graph.sqlite。CAT 必须指向同批已冻结的实际题库目录，包含 revision、gaps.json、problems.json、history.json、fact-graph.sqlite。
- 在同版发布包根目录运行。STATE 必须是当前 web 槽挂载的持久状态目录。生产 Compose 容器内为 /state，宿主机路径从实际挂载确认。SNAP 和 DEST 位于仓库与 STATE 之外。不要把旧服务指向新文件。

~~~bash
PY=python3
STATE=/var/lib/goldbach-web
SNAP=/mnt/goldbach-backups/frozen-snapshot
CAT="$SNAP/content/current"
DEST=/mnt/goldbach-migration
mkdir -p "$DEST"
RUN="$(mktemp -d "$DEST/phase1-XXXXXXXX")"
MERGED="$RUN/merged"
"$PY" -B ops/migrate_sqlite_3db.py --backup-root "$SNAP" --output "$MERGED"
INPUT=(--backup-root "$SNAP" --merged-dir "$MERGED")
"$PY" -B ops/verify_sqlite_3db.py "${INPUT[@]}" --report "$RUN/values.json"
"$PY" -B ops/audit_sqlite_3db_history.py "${INPUT[@]}" --report "$RUN/history.json" --review "$RUN/review.json"
"$PY" -B ops/compare_sqlite_3db_results.py "${INPUT[@]}" --with-runtime --report "$RUN/business.json"
~~~

确认 21 个输入、3 个输出，核心 50 张业务表，活动库由旧版 8 张或新版 10 张业务表组成，图谱 3 张表。目标点击统计两张表需同时存在或同时缺失。按快照实际表数和数据量验收。24 库完整性通过，外键违规、丢行、多行、序列差异、图谱差异及业务输出差异均为零。检查 13 桌的归属、原游标、积分、奖励与找回记录。逐条核准未关联的历史记录、缺失路线及在途旧任务，不能靠自动删行、改归属或补分消除告警。未提供原密钥、外部文件版本不符或无法重放回调时保持停写。

## 5　验收后去掉维护页

确认前四步通过，才执行下列命令。工具会重新跑逐值、历史关联和业务对照，用全新目录准备工作副本，检查配套图谱和公开桌的读取，最后原子发布只读放行记录。环境与站点 SHA 必须匹配。服务在下一次请求时自动切换，用户可直接刷新。任何验证失败都不会自动放行。

~~~bash
GATE=(--site-sha "$EXPECTED_SHA" --environment production --state-dir "$STATE")
"$PY" -B ops/phase1_gate.py open-readonly "${GATE[@]}" "${INPUT[@]}" \
  --catalogue "$CAT" --confirm-writers-stopped
curl -fsS --unix-socket "$SOCK" http://localhost/health |
  python3 -c 'import json,sys; h=json.load(sys.stdin); assert h["status"]=="ok" and h["site_revision"]==sys.argv[1] and h["mode"]=="three-db-readonly" and h["maintenance"] is False and h["writes_enabled"] is False; print(h)' "$EXPECTED_SHA"
curl -fsS --unix-socket "$SOCK" http://localhost/api/overview >/dev/null
~~~

确认新首页、研究桌目录、排行、证明记录、旧分页及图谱可读，保留桌不可访问。复核工作集与题库的摘要，以及回调是否仍在上游排队。放行目录为 STATE 下的 phase1-环境-提交号，工作副本和验收档案按独立批次保留。禁止复制旧放行记录、手改 approved.json、复用其他环境数据或对只读工作集执行写入。切其他新提交时会重新进入维护，同一提交重启会复查已有记录。

## 6　故障与下一步

随时可将该版本重新切回维护，保留全部库和验收档案。

~~~bash
"$PY" -B ops/phase1_gate.py hold "${GATE[@]}"
curl -fsS --unix-socket "$SOCK" http://localhost/health
~~~

- 未发生新写入时，经确认后才可按发布流程恢复同批的旧代码、原 21 库、配置、外部文件和题库图谱。只保留一个写端。切回旧版本前确认旧服务启动不会丢失在途作业。
- 已有新写入或状态不明时，停写并封存最新状态，核账后优先就地修复。退版需从最新数据反向重建并验证增删改、撤销和回调。禁止直接覆盖为迁移前快照。
- 恢复完整业务还需下一次经过评审的三库写端发布，覆盖鉴权、提交、支付、统计、迁桌改题、回执重试、后台作业和反向回退。通过独立副本演练后只启用一个写端，按原事件号逐批重放并核账，再逐项恢复之前暂停的定时器。停机超过 180 秒可按规则重新报备，维护时长不自动补记。第一阶段不同时引入 Redis 或 PostgreSQL。
