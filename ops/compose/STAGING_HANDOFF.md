# 预发 dev 发布后恢复三库读写

这项配置只接入预发主机的 `goldbach-compose-update.service`。生产发布器、生产 Compose、通用维护页和首次迁移均保持原样。发布新版本到自动放行之间，预发可能短暂显示维护页。

## 何时自动开放

- 每轮发布前记录正在提供读写的预发活动槽、完整提交号、批次、批次创建版本和写入操作号。该记录仅供同一次 systemd 调用使用。
- 控制器成功将 dev 切换到另一槽后，核对路由、前后两个发布回执、环境、挂载和镜像内的套接字运行器。无版本变化、人工停写、只读、另一个批次、回滚或失败标记均不会触发放行。未完成首次迁移时不会创建绑定。
- 退出的旧槽会先失去写权限。钩子等待原写锁释放后停止旧容器，检查其它可写状态卷挂载和文件句柄。若以后增加可绕过写锁的宿主机写任务，需要像现有 Logo 同步一样，在三库绑定存在期间隔离它。
- 在部署控制锁和标准维护操作锁保护下，使用当前发布包的维护工具对同一批次执行 hold、备份、校验和 open。数据库、题库与密钥沿用既有绑定，不从旧迁移快照导入。工作库、完整性、外键、附件和绑定由原校验器复核。每次放行前的独立整组恢复点及回执保存在预发机 `/srv/goldbach-staging/phase1-auto-checkpoints/`。若空间不足，保留维护。默认在复制后给主机留出约 1 GiB，不自动删除旧备份。
- 首次启动后从实际活动套接字检查环境、版本、读写模式、首页及任务接口。读写健康响应可以没有维护页专用的 `writer_slot_active`。核对失败时，只尝试撤销此次操作号的放行。若在切换中被中断，systemd 结束钩子或下次启动会收拾本次临时容器并核对授权。失败后等待排查，不在后续轮询中反复开站。

## 安装位置

仓库中的 `ops/compose/staging_handoff.py` 和 `ops/compose/staging_handoff_guest.py` 由运维作为 root 管理的主机工具安装在 `/usr/local/libexec/goldbach-staging-handoff/`。同目录 `staging-handoff.conf` 安装为 `/etc/systemd/system/goldbach-compose-update.service.d/30-staging-handoff.conf`。不需要修改已发布代码、镜像或控制器，只在预发机运行 `systemctl daemon-reload`。预发必须已获授权且原写库可用。

启用文件为 root 管理的 `/etc/goldbach-web/staging-three-db.json`（0600）。只录入人工核准的三个字段 `environment`、`owner` 和 `batch`。环境必须为 staging，owner 是首次批准该批次的完整提交号，batch 是当前批准批次的 32 位标识。不要让发布脚本从变化的运行状态自动刷新这个文件。目录发布或整组恢复导致身份或批次变化后，重新核对，再决定是否更新策略。

## 检查与暂停

在预发机执行以下只读命令，再从 HTTPS 入口核对实际显示。未启动新版本时，每分钟的现有发布轮询不会变更三库授权或创建备份。

```bash
systemctl status goldbach-compose-update.timer --no-pager
systemctl show goldbach-compose-update.service -p DropInPaths -p Result -p ExecMainExitTimestamp
journalctl -u goldbach-compose-update.service -n 40 --no-pager
curl -fsS https://staging.goldbach.tech/health
```

只希望后续发布不再自动放行时，在预发机的部署控制锁下移动启用文件。这个操作不会中断当前服务，若要同时停写，使用当前活动槽的正常 hold 流程。

```bash
sudo flock /var/lib/goldbach-compose/control.lock mv -T --no-clobber /etc/goldbach-web/staging-three-db.json /etc/goldbach-web/staging-three-db.disabled
```

需要恢复自动放行时，先核对已放行的批次及原策略，再在同一把锁下将文件移回。已有人工维护状态不会因此解除。备份的 data/checkpoint 和独立 receipt.json 供现有 `phase1_recovery.py verify`、`restore` 使用。恢复必须输出到全新目录，核对恢复点后的写入，勿直接切回旧槽。

## 验证

`python3 -B -m unittest tests.test_staging_handoff` 覆盖发布标识、人工停写、批次、失败、回滚和成功后重复轮询。安装时可以用独立的预发备份副本、独立套接字、隔离网络及两个真实发布包演练，再观察原发布定时器完成一次无版本变更的轮询。不要为演练改动服务中的绑定或制造一次真实 dev 提交。
