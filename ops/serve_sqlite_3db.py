#!/usr/bin/env python3
"""Local GET-only Goldbach server. Requires a prepared three-database working copy."""
from argparse import ArgumentParser
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1] / 'deploy'


def offline(event, args):
    if event in {'socket.connect', 'socket.sendto', 'socket.getaddrinfo'}:
        raise PermissionError('Disabled outbound network in local preview')


def catalogue(db, directory):
    from web.control_plane.bridge import _normalize_plain_statement, _normalize_brief
    docs = {'goldbach': json.loads((directory / 'gaps.json').read_text()),
            **json.loads((directory / 'problems.json').read_text())}
    visible = [r[0] for r in db.execute("SELECT slug FROM desks WHERE visibility='public'")]
    docs = {slug: docs[slug] for slug in visible}
    for slug, doc in docs.items():
        old = {g['id']: g for g in doc['gaps']}
        current = []
        for row in db.execute("""SELECT * FROM tasks WHERE desk=? AND visibility='public'
                                 ORDER BY created_at,id""", (slug,)):
            meta = json.loads(row['metadata_json'] or '{}')
            if meta.get('legacy_cut_task'):
                continue  # reductions.catalogue supplies these in their own desk.
            key = row['id']
            src = old.get(key, {})
            if src.get('statement') != row['statement']:
                src = {}
            g = dict(src, id=key, statement=row['statement'], file=row['file'], module=row['module'],
                     imports=json.loads(row['imports_json'] or '[]'),
                     depends_on=json.loads(row['depends_on_json'] or '[]'))
            g['plain_statement'] = _normalize_plain_statement(meta.get('plain_statement') or src.get('plain_statement'), key)
            g['brief'] = _normalize_brief(meta.get('brief') or src.get('brief'))
            for field in ('source', 'program', 'role'):
                g[field] = meta.get(field) or src.get(field) or ('lemma' if field == 'role' else '')
            if row['route_id'] != 'default' or meta.get('route_overridden') or not src:
                g['track'] = row['route_id'] or 'default'
            if row['origin'] != 'seed':
                g.update(dynamic=True, depth=row['depth'] or 0)
            if row['parent_id']:
                g['route_parent'] = row['parent_id']
            if row['status'] == 'closed':
                g['claims_closed'] = True
                if row['closed_reason'] != 'seed_claims_closed':
                    g['claims_closed_reason'] = row['closed_reason']
            else:
                g.pop('claims_closed', None)
                g.pop('claims_closed_reason', None)
            current.append(g)
        doc['gaps'] = current
    return docs


def build(work, directory, origin):
    from desk import Desk
    from presence import SitePresence
    from zhihu_oauth import ZhihuOAuth
    from web import board, community, graph, pages, share, storage, metrics
    from web.control_plane.store import PlatformStore
    from web.control_plane.three_db import callback_reader
    from web.desk.three_db_lifecycle import Lifecycle, _connect
    info = json.loads((work / 'workspace.json').read_text())
    lifecycle = Lifecycle(work)
    if lifecycle._workspace != info['workspace_id']:
        raise ValueError('Incorrect working copy')
    graph_db = work / 'fact-graph.sqlite'
    import hashlib
    if graph_db.is_symlink() or hashlib.sha256(graph_db.read_bytes()).hexdigest() != info['source_sha256'][graph_db.name]:
        raise ValueError('Wrong graph')
    with callback_reader(work) as reader:
        docs = catalogue(reader._conn, directory)
        routes = {s: PlatformStore.list_routes(reader, desk=s) for s in docs}
        pending = {s: reader.pending_v3_only_counts(s) for s in docs}
    secret = secrets.token_bytes(32)
    desks = {s: Desk.from_three_db(work, d['gaps'], secret, slug=s) for s, d in docs.items()}
    primary, cache = desks['goldbach'], board.BoardCache()
    app = SimpleNamespace(ROOT=ROOT, PUBLIC_SITE=origin+'/', ASSETS=storage.ASSETS,
                          ASSET_VERSIONS=storage.build_asset_versions(ROOT),
                          RELEASE_SHA='local-'+info['workspace_id'][:12], CATALOGUE_ROOT=directory,
                          DESKS=desks, DESK=primary, GAPS=docs['goldbach']['gaps'],
                          PROBLEMS={s:d for s,d in docs.items() if s != 'goldbach'},
                          GOLDBACH_CATALOGUE=docs['goldbach'], BOARD_CACHE=cache, METRICS=metrics.Metrics(),
                          compressed_asset=storage.compressed_asset, catalogue_status=board.catalogue_status,
                          search_task_details=board.search_task_details, claimable=board.claimable)
    app.CONTROL_PLANE = SimpleNamespace(store=SimpleNamespace(list_routes=lambda desk, **kw: routes[desk]))
    class Profiles:
        db = lifecycle.core_path
        public_profiles = ZhihuOAuth.public_profiles
        def _connect(self):
            return _connect(self.db)
        def account_link(self, headers, lang):
            return '<span>本地只读</span>' if lang == 'zh' else '<span>Local preview</span>'
    app.ZHIHU = Profiles()
    app.version_assets = partial(storage.version_assets, app.ASSET_VERSIONS)
    for slug, desk in desks.items():
        desk.external_pending_fn = lambda s=slug: pending[s]
        desk.external_resolved_fn = board.external_resolved_for(cache, desks, desk)
        desk.external_refuted_fn = board.external_refuted_for(cache, desks, desk)
        desk.global_graph_fn = lambda: board.global_graph_snapshot(cache, desks)
    by_id = {gid: d for d in desks.values() for gid in d.gaps}
    app.gap_desk = by_id.get
    opts = dict(desks=desks, gaps=app.GAPS, problems=app.PROBLEMS, goldbach_catalogue=app.GOLDBACH_CATALOGUE)
    app.desk_routes = lambda slug, lang: board.desk_routes(slug, lang, approved_routes=routes[slug], **opts)
    app.TASK_ROUTE = {gid: rid for s in desks for rid, _, _, tasks, _ in app.desk_routes(s, 'en') for gid in tasks}
    for fn in (board.research_status, board.board_snapshot, board.board_snapshot_bundle,
               board.task_detail_cached, board.available_tasks_cached, pages.problem_page,
               pages.directory_page, pages.goldbach_roadmap_page, pages.twin_primes_page):
        setattr(app, fn.__name__, partial(fn, app))
    app.desk_claim_counts = partial(board.desk_claim_counts, cache)
    app.board_overview = partial(board.board_overview, primary)
    app.task_page = partial(board.task_page, primary)
    app.rankings_snapshot = partial(share.rankings_snapshot, cache)
    app.rankings_page = partial(share.rankings_page, cache, app.ZHIHU)
    presence = SitePresence(desks.values())
    app.counts = lambda: storage.read_presence_counts(presence, lifecycle.activity_path)
    app.presence_widget = lambda lang, prefix, **kw: community.render_presence_widget(lang, prefix, app.counts(), **kw)
    app.hero_community_card = lambda lang, prefix: community.render_hero_community_card(
        lang, prefix, app.presence_widget(lang, prefix, variant='footer'))
    app.site_dock = lambda lang, prefix, **kw: community.render_site_dock(
        lang, prefix, app.presence_widget(lang, prefix, variant='footer'), **kw)
    app.graph = lambda slug: graph.query_graph_summary(graph_db, desk=slug)
    with lifecycle.activity_reader() as db:
        credits = db.execute('SELECT count(*) FROM display_heartbeat_credits').fetchone()[0]
    app.health = dict(status='ok', mode='local-read-only', public_desks=list(desks),
                      heartbeat_credits=credits, graph_nodes=app.graph(None)['stats']['node_count'],
                      databases=['goldbach.sqlite3','activity.sqlite3','fact-graph.sqlite'])
    return app


def make_handler(app, *, published=False):
    from web.handler_get import GetRoutesMixin
    class Local(GetRoutesMixin, BaseHTTPRequestHandler):
        APP = app
        def scope(self, path):
            m = re.fullmatch(r'/problems/([a-z-]+)(/.*)', path)
            if m:
                return app.DESKS.get(m[1]), m[2], m[1]
            return app.DESK, path, 'goldbach'

        def language(self, url):
            return 'en' if parse_qs(url.query).get('lang') == ['en'] else 'zh'

        def reply(self, status, body, content_type='application/json', language=None, encoding=None, **kw):
            if content_type == 'text/html' and not encoding:
                text = body.decode()
                text = re.sub(r'<script[^>]+src="[^"]*presence\.js[^"]*"[^>]*></script>', '', text)
                if not published:
                    text = re.sub(r'(?i)href="(?:https?:)?//[^"]*"', 'href="#local-preview"', text)
                if published:
                    text = text.replace('本地只读', '只读浏览').replace('Local preview', 'Read only')
                else:
                    text = text.replace('<title>', '<title>本地只读 · ', 1)
                body = text.encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type + ('; charset=utf-8' if content_type.startswith('text/') else ''))
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-DNS-Prefetch-Control','off')
            cdn = ' https://static.goldbach.tech' if published and os.getenv('WEB_ENV') != 'local' else ''
            self.send_header('Content-Security-Policy', f"default-src 'self'{cdn}; connect-src 'self'; img-src 'self'{cdn} data: blob:; style-src 'self'{cdn} 'unsafe-inline'; font-src 'self' data:; frame-ancestors 'none'; object-src 'none'; form-action 'none'; base-uri 'self'")
            if encoding:
                self.send_header('Content-Encoding', encoding)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def public_json(self, payload, **kw):
            return self.reply(200, json.dumps(payload, ensure_ascii=False).encode())

        def public_conditional(self, body, content_type='application/json', encoding=None, **kw):
            return self.reply(200, body, content_type, encoding=encoding)

        def do_GET(self):
            if not published and self.headers.get('Host') not in ('localhost:'+str(self.server.server_port),
                                                '127.0.0.1:'+str(self.server.server_port)):
                return self.reply(403, b'{}')
            path = urlsplit(self.path).path
            if path == '/health':
                return self.public_json(app.health)
            if path == '/api/presence':
                return self.public_json(app.counts())
            desk, sub, slug = self.scope(path)
            if desk and sub == '/api/graph':
                data = app.graph(slug)
                data.pop('desks', None)
                return self.public_json(data)
            if path in ('/community','/community/','/problems','/problems/') or path.removeprefix('/problems/') in app.PROBLEMS:
                return super().do_GET()
            if not (desk and (sub in app.ASSETS or sub in ('/', '/platform-logo.svg', '/research-changes',
                    '/api/overview','/api/task-page','/api/catalogue-status','/api/task','/api/task-search',
                    '/api/tasks','/api/rankings','/api/models','/api/records','/api/record-manifest',
                    '/api/donations') or re.fullmatch(r'/sponsors/logo/[0-9-]+\.png', path))):
                return self.reply(404, b'{}')
            return super().do_GET()

        do_HEAD = do_GET
        def do_POST(self):
            return self.reply(405, b'{"error":"read_only"}')
        do_DELETE = do_PUT = do_PATCH = do_POST
    return Local


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--work-dir', type=Path, required=True)
    parser.add_argument('--catalogue', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8787)
    args = parser.parse_args()
    os.environ.update(WEB_ENV='local', GOLDBACH_IMAGE_CDN='0', PUBLIC_ORIGIN=f'http://127.0.0.1:{args.port}')
    sys.path.insert(0, str(ROOT))
    sys.addaudithook(offline)
    app = build(args.work_dir, args.catalogue, os.environ['PUBLIC_ORIGIN'])
    with ThreadingHTTPServer(('127.0.0.1', args.port), make_handler(app)) as server:
        print(app.health, flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
