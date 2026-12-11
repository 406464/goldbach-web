# 预发与生产的三库普通发布

已经迁完三库且正在读写的站点，可以在普通代码发布后自动恢复同一批工作库的读写。新修订接管流量时先显示维护页，排空、备份和检查完成后自动开放，不保证零停机。首次迁移仍用[第一阶段维护手册](../../docs/phase1-maintenance.md)。每个环境独立安装。合并 PR 本身不会安装主机工具、启动发布定时器或修改当前授权。

| 项目 | 预发 | 生产 |
| --- | --- | --- |
| 分支和发布单元 | `dev` · `goldbach-compose-update.service` | `main` · `goldbach-prod-release.service` |
| 发布依据 | `receipt/status.json`、活动槽回执及 `control.lock` | `receipt/prod-release-status.json`、`releases/MAIN_SHA` 及 `release.lock` |
| 宿主机策略 | `/etc/goldbach-web/staging-three-db.json` | `/etc/goldbach-web-compose/production-three-db.json` |
| 整组恢复点 | `/srv/goldbach-staging/phase1-auto-checkpoints/` | `/var/backups/goldbach-three-db-handoff/` |

## 一次普通发布怎样恢复读写

1. 发布前核对活动套接字、版本、读写模式、原始批次凭据和当前写入操作号。只有正在按预期读写且匹配本机策略的批次才有资格。只读、人工停写、尚未迁移或已换批次都保持原状态，不重新导入。
2. 等原发布器完成检查并切换代码。仅同一次 systemd 调用、前序 SHA 匹配、另一槽成功接管时继续。生产另外核对官方仓库、`main`、新提交的 CI 检查号及发布标记。生产健康响应允许缺少槽名，仍必须匹配套接字、运行容器、只读代码挂载、环境和提交号。轮询、服务重启和回滚不触发放行。
3. 新槽先挡住业务写入。待旧写锁释放后停止旧槽，排除其余可写状态卷和宿主机写句柄。在同一把维护操作锁下停写两份工作库，完成 WAL 检查点，保存整个恢复点并核验清单。在临时副本上用新代码加载题库、图谱和各研究桌。如果加载改变任一库的表结构或数据库版本，保持维护。接着检查现有绑定、数据库、外键、附件和文件身份。临时工具没有网络或外部凭据，沿用活动镜像和 Web UID。
4. 只有检查成功才把同一批三库授权给新提交，不改变数据库路径或文件身份。从活动套接字检查读写模式、首页和任务接口，复核授权与路由。只有最后这些检查通过，才登记普通发布恢复成功。网站开放后若业务探针失败，会按本次操作号撤销授权，保留期间已提交的写入。主机或 Docker 无法确认撤销时，保留待处理记录并报错，须人工核对。

## 哪些版本必须保留维护页

每个候选版本随包携带 `ops/compose/three-db-release.json`。当前普通发布为 `{"action":"reuse","data_epoch":1}`。需要迁库、回填或改动不兼容的数据格式时，随同一个 PR 将 `action` 改成 `"migration"`。数据格式不再兼容旧代码时递增 `data_epoch`。这项声明由改动数据的开发者维护，脚本无法从任意业务代码推断是否需要迁库。

遇到迁库声明、数据代际不同，或声明丢失、格式错误时，不自动授予新版本写权限。能核实新活动槽时还会按原操作号封存旧授权。发布回执异常、磁盘空间不足、旧写端未排空或验证不通过，也不自动放行。后续轮询不会把人工停写或失败状态自行解除。首次迁移、整组恢复和换批次都需人工验收。迁库完成后按维护手册开放新批次，核准新策略，后续普通代码版本再标为 `reuse`。

## 一次性接入现有发布器

在批准的变更窗口内操作。先确认主机部署单元、镜像运行器、挂载和回执都与该环境一致，并隔离能绕过站点写锁的定时器、旧进程和独立写任务。若现有发布器因其他故障暂停，先按原检查清单解决，以下安装不会恢复它。预发先演练、再单独批准生产启用。已装预发旧版钩子的主机也要升级三个脚本，旧版不会识别迁库声明。

从运维核准、由管理员控制的仓库副本根目录运行以下 Bash 命令。将 `TARGET` 明确设为本机环境。不要从可由 Web 用户修改的目录安装主机代码。只在发布单元空闲、定时器已暂停时安装，以免同一次发布混用两个版本。

```bash
set -euo pipefail
case "${TARGET:?请设置 TARGET 为 staging 或 production}" in
  staging)
    UNIT=goldbach-compose-update.service
    POLICY=/etc/goldbach-web/staging-three-db.json
    BASE=/var/lib/goldbach-compose
    LOCK="$BASE/control.lock"
    POINT=/srv/goldbach-staging/phase1-auto-checkpoints ;;
  production)
    UNIT=goldbach-prod-release.service
    POLICY=/etc/goldbach-web-compose/production-three-db.json
    BASE=/opt/goldbach-web-compose
    LOCK="$BASE/release.lock"
    POINT=/var/backups/goldbach-three-db-handoff ;;
  *) exit 2 ;;
esac
DEST="/usr/local/libexec/goldbach-${TARGET}-handoff"
DROP="/etc/systemd/system/$UNIT.d"
sudo install -d -o root -g root -m 0755 "$DEST" "$DROP"
sudo install -o root -g root -m 0644 \
  "ops/compose/${TARGET}_handoff.py" ops/compose/three_db_handoff.py \
  ops/compose/three_db_handoff_guest.py "$DEST/"
sudo install -o root -g root -m 0644 "ops/compose/${TARGET}-handoff.conf" \
  "$DROP/30-${TARGET}-handoff.conf"
sudo systemctl daemon-reload
sudo systemctl show "$UNIT" -p DropInPaths -p ExecStartPre -p ExecStartPost -p ExecStopPost
```

预留足够空间保存一个完整恢复点、一份三库和题库的临时副本，另留至少 1 GiB 空闲量。恢复点目录应由 root 独占，位于状态目录之外，建议用独立备份卷。每次成功切换都会留下一份完整恢复点，不会自动清理。清单和外部留存的摘要、异机备份、轮换及回调重放按[恢复手册](../../docs/phase1-recovery.md)办理。

从**独立验收记录**取得 `OWNER`（首次批准该批次的完整提交号）和 `BATCH`（当前获批批次标识）。不要用分支 HEAD 代替 OWNER，也不要自动跟随变化的绑定。首次启用时运行一次以下命令。它在发布锁内核对本环境的活动容器、当前授权及读写健康状态，只创建主机私有策略文件，不会开放一个已停写的站点。已有策略时拒绝覆盖。原有预发策略未写 `data_epoch` 时只兼容第 1 代，生产必须显式指定。

```bash
sudo /usr/bin/python3 -IB "$DEST/${TARGET}_handoff.py" pin-policy \
  --owner "${OWNER:?请填入已核准的批次创建提交号}" \
  --batch "${BATCH:?请填入已核准的当前批次}" --data-epoch 1
```

安装后按原发布流程选择窗口。生产需要在包含本版代码的提交通过 `main` 的发布检查后才能首次自动接续。如发布器原已暂停，恢复该定时器是单独的上线动作。现有预发钩子升级后可继续使用核准过的同一批策略，无需重新 pin。

## 每次发布怎样验收，出问题怎么办

```bash
systemctl show "$UNIT" -p Result -p ExecMainStatus -p ExecMainExitTimestamp
sudo journalctl -u "$UNIT" -n 80 --no-pager
sudo readlink "$BASE/active.sock"
# 生产本机读取活动槽。预发沿用已有 Basic 认证。
if [ "$TARGET" = production ]; then
  sudo curl -fsS --unix-socket "$BASE/active.sock" http://localhost/health
fi
sudo ls -lt "$POINT"
```

日志应记录旧、新提交和恢复点。核对实际主站和镜像入口，`site_revision` 应是新版本，`mode=three-db-readwrite`、`writes_enabled=true`、`maintenance=false`。无需往真实业务写探针数据。备份在独立批次的 `data/checkpoint` 下，成功核验后将清单摘要写入旁边的 `receipt.json`。若主机在来得及保存回执前断电，按中断处理，不把缺少独立凭据的副本当成已验证的恢复点。

- **计划手动停写或真正迁库**　先暂停发布，按[维护手册](../../docs/phase1-maintenance.md)对当前槽执行 `hold`。生产命令为 `sudo python3 -B ops/phase1_site.py hold`。已记录的自动接续须再次核对原操作号，不能覆盖手动停写。需要同时禁用未来的自动接续时，在发布锁内保存原策略。以下命令拒绝覆盖已有的停用记录。

  ```bash
  sudo flock "$LOCK" sh -ec 'test ! -e "$1.disabled" && test ! -L "$1.disabled" && mv -T -- "$1" "$1.disabled"' sh "$POLICY"
  ```

- **校验失败或中断**　暂停后续发布，确认当前活动槽和实际写入开关，保留日志、待处理记录、恢复点及 WAL。先消除报错原因，再独立核对当前批次和回调队列。生产确认旧写端都已停止后，用 `sudo python3 -B ops/phase1_site.py open --confirm-writers-stopped` 一次恢复当前批次读写，不传入旧快照。
- **回滚代码或数据**　不直接切换活动套接字、启动旧服务或覆盖单个数据库。保留新版本已经接受的写入。按[整组恢复流程](../../docs/phase1-recovery.md)制作并验证最新停写恢复点，在新目录演练目标代码，核对恢复点之后的业务写入和待重放事件，经批准后再开放。换了批次要重新核准策略，保留原策略和备份。
