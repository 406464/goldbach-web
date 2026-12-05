import assert from 'node:assert/strict';
import test from 'node:test';

import { lang, strings } from '../src/js/config.mjs';
import { agentName, closedClaimLabel, rankingTimeText, reportLabel, taskHref, zhihuUrl } from '../src/js/dom.mjs';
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
