import assert from 'node:assert/strict';
import test from 'node:test';

import { lang, strings } from '../src/js/config.mjs';
import { initClickTracker } from '../src/js/chrome.mjs';
import { agentName, closedClaimLabel, rankingTimeText, reportLabel, taskHref, zhihuUrl } from '../src/js/dom.mjs';
import { initDonations } from '../src/js/donations.mjs';
import { ensureBrandSprite, isProofMeshContributor, seedRankingFeeds } from '../src/js/rankings.mjs';
import { activityTotalPages } from '../src/js/records.mjs';
import { createResearchMap } from '../src/js/research-map.mjs';
import { appState, dom } from '../src/js/state.mjs';
import { assigned, canClaim, gapStatus, programOf, rememberTasks } from '../src/js/tasks.mjs';

test('config and dom pure helpers work without a browser DOM', () => {
  assert.equal(lang, 'en');
  assert.equal(closedClaimLabel(), 'Closed to new claims');
  assert.equal(closedClaimLabel({ claims_closed_reason: 'superseded_by_parent' }), 'Superseded by settled target');
  assert.equal(closedClaimLabel({ claims_closed_reason: 'cut_inactive' }), 'Inactive cut premise');
  assert.equal(taskHref('L-goldbach-1', 'goldbach'), '?lang=en&lemma=L-goldbach-1');
  assert.equal(taskHref('L-twin-primes-1', 'twin-primes'), 'problems/twin-primes/?lang=en&lemma=L-twin-primes-1');
  assert.equal(reportLabel({ reported_users: 0 }), '');
  assert.equal(reportLabel({ reported_users: 3 }), '3 working');
  assert.equal(agentName('claude-code'), 'Claude Code');
  assert.equal(agentName('antigravity'), 'Google Antigravity');
  assert.equal(agentName('unknown'), 'Unknown / unrecorded');
  assert.equal(agentName('other'), 'Other tools');
  assert.equal(agentName('custom-model'), 'custom-model');

  assert.equal(zhihuUrl('https://www.zhihu.com/people/alice', 'profile'), 'https://www.zhihu.com/people/alice');
  assert.equal(zhihuUrl('https://evil.example/people/alice', 'profile'), null);
  assert.equal(zhihuUrl('http://www.zhihu.com/people/alice', 'profile'), null);
  assert.equal(zhihuUrl('https://pic1.zhimg.com/v2-abc.jpg', 'avatar'), 'https://pic1.zhimg.com/v2-abc.jpg');
  assert.equal(zhihuUrl('https://pic1.zhimg.com:8443/v2-abc.jpg', 'avatar'), null);

  const nowSec = Math.floor(Date.now() / 1000);
  assert.equal(rankingTimeText(nowSec - 10), strings.justNow);
});

test('tasks state transitions and eligibility rules operate cleanly on appState', () => {
  appState.gapRoutes.clear();
  for (const k of Object.keys(appState.assignments)) delete appState.assignments[k];
  dom.programs = new Map([['circle', {}]]);

  rememberTasks([
    { id: 'L-goldbach-open', route_id: 'circle', proved: false },
    { id: 'L-goldbach-working', track: 'circle', proved: false, assignment: 'working' },
    { id: 'L-goldbach-done', track: 'other', proved: true },
  ]);

  assert.equal(programOf({ route_id: 'circle' }), 'circle');
  assert.equal(programOf({ track: 'sieve' }), 'sieve');
  assert.equal(assigned({ id: 'L-goldbach-working', proved: false }), true);
  assert.equal(assigned({ id: 'L-goldbach-working', proved: true }), false);

  assert.equal(gapStatus({ id: 'L-goldbach-open', proved: false }).kind, 'available');
  assert.equal(gapStatus({ id: 'L-goldbach-working', proved: false }).kind, 'occupied');
  assert.equal(gapStatus({ id: 'L-goldbach-done', proved: true }).kind, 'verified');
  assert.equal(gapStatus({ id: 'L-goldbach-closed', proved: false, claims_closed: true }).kind, 'closed');
  assert.equal(
    gapStatus({ id: 'L-goldbach-sup', proved: false, claims_closed: true, claims_closed_reason: 'superseded_by_parent' }).label,
    'Superseded by settled target'
  );

  assert.equal(canClaim({ id: 'L-goldbach-open', proved: false }), true);
  assert.equal(canClaim({ id: 'L-goldbach-working', proved: false }), false);
  assert.equal(canClaim({ id: 'L-goldbach-working', proved: false, parallel: true }), true);
  assert.equal(canClaim({ id: 'L-goldbach-done', proved: true }), false);
  assert.equal(canClaim({ id: 'L-goldbach-closed', proved: false, claims_closed: true }), false);
  const futureCutoff = Math.floor(Date.now() / 1000) + 3600;
  assert.equal(canClaim({ id: 'L-goldbach-pool', proved: true, reward_pool: { closes_at: futureCutoff } }), true);
  assert.equal(canClaim({ id: 'L-goldbach-pool-ended', proved: true, reward_pool: { closes_at: 100 } }), false);
});

test('ProofMesh attribution matches the account or bound profile, not display names', () => {
  assert.equal(isProofMeshContributor({ handle: 'Zhu-Chen' }), true);
  assert.equal(isProofMeshContributor({ handle: 'other', zhihu: {
    profile_url: 'https://www.zhihu.com/people/littlejuruo/?utm_source=goldbach',
  } }), true);
  assert.equal(isProofMeshContributor({ handle: 'littlejuruo', zhihu: { name: 'littlejuruo' } }), false);
  assert.equal(isProofMeshContributor({ handle: 'zhu-chen2', zhihu: {
    profile_url: 'https://example.org/people/littlejuruo',
  } }), false);
  assert.equal(isProofMeshContributor({ handle: 'other', zhihu: {
    profile_url: 'https://www.zhihu.com/people/littlejuruo2',
  } }), false);
});

test('rankings retry the site sprite when the CDN rejects a cross-origin request', async t => {
  const dataset = { brandSprite: 'https://static.goldbach.tech/sprite.svg', brandSpriteFallback: 'sprite.svg?v=1' };
  const saved = globalThis.document;
  globalThis.document = { getElementById: id => id === 'rankings' ? { dataset } : null };
  t.after(() => {
    if (saved === undefined) delete globalThis.document;
    else globalThis.document = saved;
    appState.brandSpritePromise = null;
  });
  const requests = [];
  t.mock.method(globalThis, 'fetch', async url => {
    requests.push(url);
    if (url === dataset.brandSprite) throw new TypeError('Failed to fetch');
    return new Response('');
  });
  ensureBrandSprite();
  await appState.brandSpritePromise;
  assert.deepEqual(requests, [dataset.brandSprite, dataset.brandSpriteFallback]);
});

test('rankings feed seeding and records pagination operate on centralized appState', () => {
  const beforeEpoch = appState.rankingsEpoch;
  seedRankingFeeds(
    {
      contributors: 25,
      proofs: 40,
      all_time: [{ handle: 'alice', points: 10 }],
      all_time_total: 25,
      hour: [],
      hour_total: 0,
    },
    {
      providers: [{ name: 'Anthropic', points: 10 }],
      models: [{ name: 'claude-opus-4-6', points: 10 }],
      harnesses: [{ name: 'claude-code', points: 10 }],
      totals: { providers: 1, models: 3, harnesses: 2 },
    }
  );
  assert.equal(appState.rankingsEpoch, beforeEpoch + 1);
  assert.equal(appState.rankingFeeds.all_time.hasMore, true);
  assert.equal(appState.rankingFeeds.all_time.total, 25);
  assert.equal(appState.rankingFeeds.providers.hasMore, false);
  assert.equal(appState.rankingFeeds.models.hasMore, true);

  appState.activityItems = new Array(20).fill({});
  assert.equal(activityTotalPages(), 3);
  appState.activityItems = [];
  assert.equal(activityTotalPages(), 1);
  assert.equal(typeof createResearchMap, 'function');
});

test('donations board pages its list and searches on demand', async t => {
  const node = (props = {}) => {
    const handlers = {};
    return Object.assign({
      hidden: false,
      textContent: '',
      dataset: {},
      disabled: false,
      addEventListener(type, handler) { handlers[type] = handler; },
      fire(type) { return handlers[type]?.(); },
      setAttribute(name, value) { this[name] = value; },
      querySelector: () => null,
      querySelectorAll: () => [],
    }, props);
  };
  const list = node();
  list.inserted = [];
  list.insertAdjacentHTML = (position, html) => list.inserted.push([position, html]);
  const emptyTitle = node();
  const emptyText = node({firstChild: {textContent: ''}});
  const empty = node();
  empty.querySelector = (selector) => ({
    '[data-donations-empty-title]': emptyTitle,
    '[data-donations-empty-text]': emptyText,
  }[selector] || null);
  const count = node();
  const scroll = node({scrollTop: 5});
  const more = node({dataset: {tab: 'today', page: '1'}});
  const panel = node({dataset: {donationsPanel: 'today'}});
  panel.querySelector = (selector) => ({
    '[data-donations-list]': list,
    '[data-donations-empty]': empty,
    '[data-donations-count]': count,
    '[data-donations-more]': more,
    '[data-donations-scroll]': scroll,
  }[selector] || null);

  const allList = node();
  const allCount = node();
  const allEmpty = node();
  allEmpty.querySelector = () => null;
  const allMore = node({dataset: {tab: 'all', page: '1'}});
  const allPanel = node({dataset: {donationsPanel: 'all'}});
  allPanel.querySelector = (selector) => ({
    '[data-donations-list]': allList,
    '[data-donations-empty]': allEmpty,
    '[data-donations-count]': allCount,
    '[data-donations-more]': allMore,
    '[data-donations-scroll]': scroll,
  }[selector] || null);

  const monthPanel = node({dataset: {donationsPanel: 'month'}});
  const tab = (key) => node({dataset: {donationsTab: key}});
  const tabs = [tab('today'), tab('month'), tab('all')];
  const panels = [panel, monthPanel, allPanel];
  const input = node({value: ''});
  const root = node({dataset: {donationsApi: 'api/donations'}});
  root.querySelectorAll = (selector) => ({
    '[data-donations-tab]': tabs,
    '[data-donations-panel]': panels,
    '[data-donations-more]': [more, allMore],
  }[selector] || []);
  root.querySelector = (selector) => (selector === '#donations-q' ? input : null);

  const savedDocument = globalThis.document;
  const savedTimeout = globalThis.setTimeout;
  globalThis.document = {getElementById: (id) => (id === 'donations' ? root : null), baseURI: 'https://example.test/'};
  globalThis.setTimeout = (callback) => { callback(); return 0; };
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    const parsed = new URL(url);
    requests.push(parsed.search);
    const searching = parsed.searchParams.has('q');
    const payload = searching
      ? {html: '<li>Alice</li>', empty: false, count_label: '找到 1 位', more_label: '', page: 1, empty_title: '', empty_text: ''}
      : {html: '<li>More</li>', empty: false, count_label: '共 3 位支持者', more_label: '', page: 2, empty_title: '', empty_text: ''};
    return {ok: true, json: async () => payload};
  });
  t.after(() => {
    if (savedDocument === undefined) delete globalThis.document;
    else globalThis.document = savedDocument;
    globalThis.setTimeout = savedTimeout;
  });

  initDonations();
  assert.deepEqual(panels.map((item) => item.hidden), [false, true, true]);
  assert.equal(tabs[0]['aria-pressed'], 'true');

  more.fire('click');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests[0], '?tab=today&page=2');
  assert.deepEqual(list.inserted, [['beforeend', '<li>More</li>']]);
  assert.equal(more.dataset.page, '2');
  assert.equal(more.hidden, true);
  assert.equal(count.textContent, '共 3 位支持者');

  input.value = 'ali';
  input.fire('input');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests[1], '?tab=all&page=1&q=ali');
  assert.equal(allList.innerHTML, '<li>Alice</li>');
  assert.equal(allCount.textContent, '找到 1 位');
  assert.equal(scroll.scrollTop, 0);
});

test('click tracker counts every Zhihu destination', t => {
  const handlers = {};
  const calls = [];
  const saved = {document: globalThis.document, window: globalThis.window, fetch: globalThis.fetch};
  globalThis.fetch = async (url, options) => { calls.push(JSON.parse(options.body)); return {ok: true}; };
  globalThis.document = {
    currentScript: null,
    baseURI: 'https://www.goldbach.tech/',
    addEventListener: (type, handler) => { handlers[type] = handler; },
  };
  globalThis.window = {addEventListener: () => {}};
  t.after(() => {
    globalThis.document = saved.document;
    globalThis.window = saved.window;
    globalThis.fetch = saved.fetch;
  });

  initClickTracker();
  const click = (href, dataset = {}) => handlers.click({
    target: {closest: (selector) => (selector === 'a' ? {href, dataset} : null)},
  });

  click('https://www.zhihu.com/question/2113745664840679634/answer/2113748591235818057');
  click('https://www.zhihu.com/project/detail/210995');
  click('https://www.zhihu.com/people/cg-22-2/');
  click('https://zhuanlan.zhihu.com/p/2113727668982133418');
  click('https://www.zhihu.com/question/2108591052059665116', {clickTrack: 'zhihu-question'});
  click('/auth/zhihu?lang=zh');
  click('https://github.com/CGandGameEngineLearner/goldbach-proofs');
  click('https://example.org/');

  assert.deepEqual(calls, [
    {key: 'zhihu-outbound', target: 'zhihu.com/question/2113745664840679634/answer/2113748591235818057'},
    {key: 'zhihu-outbound', target: 'zhihu.com/project/detail/210995'},
    {key: 'zhihu-outbound', target: 'zhihu.com/people/cg-22-2'},
    {key: 'zhihu-outbound', target: 'zhuanlan.zhihu.com/p/2113727668982133418'},
    {key: 'zhihu-question'},
    {key: 'zhihu-outbound', target: 'zhihu.com/question/2108591052059665116'},
    {key: 'zhihu-outbound', target: 'auth/zhihu'},
    {key: 'github-outbound'},
  ]);
});
