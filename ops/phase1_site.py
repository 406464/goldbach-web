#!/usr/bin/env python3
"""Run on the Compose host. Operate only on the active production release."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import time
import uuid


BASE = Path('/opt/goldbach-web-compose')
SOCKET = BASE / 'active.sock'
GATE = '/app/ops/phase1_gate.py'


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def read(*args):
    return subprocess.check_output(args, text=True, timeout=65).strip()


class Site:
    def __init__(self):
        self.target = SOCKET.resolve()
        slot = self.target.parent.name
        require(slot in ('blue', 'green') and self.target == BASE / slot / 'site.sock', '活动槽路径异常')
        self.slot = slot
        self.name = f'goldbach-prod-{slot}-web-1'
        info = json.loads(read('docker', 'inspect', self.name))[0]
        self.container = info['Id']
        require(info['State']['Running'], '活动容器未运行')
        mounts = {v['Destination']: Path(v['Source']) for v in info['Mounts']}
        self.app = mounts['/app']
        self.state = mounts['/state']
        self.sha = self.app.name
        self.image = info['Image']
        self.user = info['Config']['User']
        require(re.fullmatch('[a-f0-9]{40}', self.sha) and self.app == BASE / 'releases' / self.sha,
                '发布路径异常')
        require(mounts['/socket'] == self.target.parent, '容器与活动槽不一致')
        require('SITE_SHA=' + self.sha in info['Config']['Env'] and 'WEB_ENV=production' in info['Config']['Env'],
                '版本或环境异常')

    def active(self):
        require(SOCKET.resolve() == self.target and
                read('docker', 'inspect', '--format', '{{.Id}}', self.name) == self.container,
                '槽位或容器已变化，请重新检查')

    def health(self):
        self.active()
        result = json.loads(read('curl', '--max-time', '60', '-fsS', '--unix-socket', str(SOCKET),
                                 'http://localhost/health'))
        require(result.get('environment') == 'production' and result.get('site_revision') == self.sha
                and result.get('status') == 'ok', '活动版本健康检查失败')
        print('槽位', self.slot, '版本', self.sha, '模式', result.get('mode', '旧版'),
              '允许写入', result.get('writes_enabled', '旧版未提供'))
        return result

    def restart(self):
        before = self.health()
        self.active()
        subprocess.run(['docker', 'restart', '--time', '30', self.container], check=True)
        for _ in range(30):
            try:
                current = self.health()
                require(all(current.get(k) == before.get(k) for k in ('mode', 'writes_enabled', 'maintenance')),
                        '重启后服务模式发生变化，请保持停写并检查授权及日志')
                return
            except (subprocess.SubprocessError, json.JSONDecodeError):
                time.sleep(1)
        raise SystemExit('重启后健康检查未通过，请检查活动槽日志')

    def command(self, args, snapshot, merged):
        # The existing web container has no access to the frozen input paths.
        # Run the exact same image without network, with only /state writable on the host.
        require(re.fullmatch('[1-9][0-9]*:[1-9][0-9]*', self.user), '无法确认 Web 服务账号')
        mounts = {'/snapshot': snapshot, '/merged': merged, '/state': self.state, '/app': self.app}
        paths = [p.resolve(strict=True) for p in mounts.values()]
        for index, path in enumerate(paths):
            require(path.is_dir() and path != Path('/') and ',' not in str(path), '挂载目录异常')
            require(all(not path.is_relative_to(other) for i, other in enumerate(paths) if i != index),
                    '输入、输出、服务状态和代码目录须相互独立')
        require((paths[0] / 'state/control-plane/platform.sqlite3').is_file()
                and (paths[1] / 'report.json').is_file(), '请提供完整停写快照与三库目录')
        cmd = ['docker', 'run', '--rm', '--pull=never', '--network=none', '--cap-drop=ALL',
               '--security-opt=no-new-privileges', '--user', self.user, '--entrypoint', 'python', '-w', '/app']
        for destination, path in zip(mounts, paths):
            suffix = '' if destination == '/state' else ',readonly'
            cmd.extend(['--mount', f'type=bind,src={path},dst={destination}{suffix}'])
        return [*cmd, self.image, *args, '--backup-root', '/snapshot', '--merged-dir', '/merged']

    def change(self, action, snapshot, merged):
        require((self.app / 'ops/phase1_gate.py').is_file(), '请先部署包含维护入口的版本')
        args = ['-B', GATE, action, '--environment', 'production', '--state-dir', '/state',
                '--site-sha', self.sha]
        if action != 'hold':
            current = self.health()
            require(current.get('writes_enabled') is False and
                    current.get('mode') in ('maintenance', 'three-db-readonly'), '请先确认停写')
            if action == 'open':
                require(current.get('writer_slot_active') is True, '请检查本版镜像、活动槽和 /routing 挂载')
            other = 'green' if self.slot == 'blue' else 'blue'
            running = read('docker', 'ps', '--format', '{{.Names}}').splitlines()
            require(f'goldbach-prod-{other}-web-1' not in running, '旧槽仍在运行')
            operation = uuid.uuid4().hex
            args.extend(['--confirm-writers-stopped', '--operation-id', operation])
        if snapshot:
            cmd = self.command(args, snapshot, merged)
        else:
            cmd = ['docker', 'exec', self.container, 'python', *args]
        self.active()
        expected = {'hold': 'maintenance', 'open-readonly': 'three-db-readonly', 'open': 'three-db-readwrite'}
        try:
            subprocess.run(cmd, check=True)
            result = self.health()
            require(result.get('mode') == expected[action] and result.get('writes_enabled') is (action == 'open'),
                    '切换后状态与预期不符，请检查当前槽和应用日志')
        except (Exception, SystemExit, KeyboardInterrupt):
            # An approved but unhealthy writer must not silently start on a later request.
            if action != 'hold':
                print('放行后未能确认服务，尝试撤销本次授权，保留当前工作集')
                try:
                    subprocess.run(['docker', 'exec', self.container, 'python', '-B', GATE, 'hold',
                                    '--environment', 'production', '--state-dir', '/state',
                                    '--site-sha', self.sha, '--if-operation', operation], check=True)
                    check = self.health()
                    require(check.get('mode') == 'maintenance' and check.get('writes_enabled') is False,
                            '无法确认已停写')
                except (Exception, SystemExit) as err:
                    raise SystemExit('放行未确认，不能假定已停写。立即核对活动槽和写入开关，必要时执行 hold') from err
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', 'hold', 'open', 'open-readonly', 'restart'))
    parser.add_argument('snapshot', nargs='?', type=Path)
    parser.add_argument('merged', nargs='?', type=Path)
    parser.add_argument('--confirm-writers-stopped', action='store_true')
    args = parser.parse_args()
    if args.action in ('open', 'open-readonly'):
        require(args.confirm_writers_stopped, '先排空旧槽和独立写入任务，再加 --confirm-writers-stopped')
        require(bool(args.snapshot) == bool(args.merged), '同时提供快照和三库目录')
        require(args.snapshot or args.action == 'open', '首次只读验收需要快照和三库目录')
        if args.snapshot:
            require(args.snapshot.is_absolute() and args.merged.is_absolute(), '请提供宿主机绝对路径')
    else:
        require(not (args.snapshot or args.merged or args.confirm_writers_stopped), '多余参数')
    site = Site()
    if args.action == 'status':
        site.health()
    elif args.action == 'restart':
        site.restart()
    else:
        site.change(args.action, args.snapshot, args.merged)


if __name__ == '__main__':
    main()
