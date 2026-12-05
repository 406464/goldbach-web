/*
 * 【模块职责】应用启动总编排与周期概览状态同步器（main.mjs）
 * 【设计意图】作为 ES Module 依赖图的唯一根节点，统一编排初始化顺序（先 `initDomRefs()` 再按序启动各模块），
 *            确保不会出现旧单文件中“声明与执行穿插”的时序隐患。
 * 【核心实现】导出 `loadStatus()`（拉取 `/api/overview`、检测 `catalogue_revision` 变更并分发刷新各面板）
 *            与 `bootstrap()`（全站初始化、120 秒轮询与切回前台 30 秒节流刷新）。
 */

import {
  initAvatarFallbacks,
  initClickTracker,
  initDesktopChrome,
  initNavMenu,
  initPromptControls,
  initStageDialogs,
} from './chrome.mjs';
import { OVERVIEW_MIN_INTERVAL, lang, locale, repository, strings, topic } from './config.mjs';
import { anchor, messageRow } from './dom.mjs';
import { scheduleSponsorMarquee } from './marquee.mjs';
import { setLive } from './motion.mjs';
import { initRankings } from './rankings.mjs';
import { initRecords, loadRecordPage, renderDesk, renderExponent } from './records.mjs';
import { createResearchMap } from './research-map.mjs';
import { appState, dom, initDomRefs } from './state.mjs';
import { initTasks, openGap, renderProgramCounts, updateRouteActivity } from './tasks.mjs';

export async function loadStatus() {
  if (appState.loading || document.hidden) return;
  appState.loading = true;
  const request = new AbortController();
  const timeout = window.setTimeout(() => request.abort(), 30000);
  try {
    const params = new URLSearchParams({lang});
    if (appState.cachedRevision) params.set('known_tracks', appState.cachedRevision);
    const response = await fetch('api/overview?' + params, {signal: request.signal});
    if (!response.ok) throw new Error('Status request failed');
    const data = await response.json();
    appState.lastOverviewAt = Date.now();
    const { counts, results, desk, lpf_record, catalogue_revision } = data;
    if (appState.lastGaps !== null && appState.cachedRevision !== catalogue_revision) {
      window.location.reload();
      return;
    }
    appState.cachedRevision = catalogue_revision;
    const pageRevision = document.querySelector('meta[name="catalogue-revision"]')?.content;
    // The staging public data snapshot and the read-only Git mirror refresh separately.
    const independentSnapshot = document.querySelector('meta[name="goldbach-public-snapshot"]')?.content === 'independent';
    if (!independentSnapshot && pageRevision && catalogue_revision && pageRevision !== catalogue_revision) {
      window.location.reload();
      return;
    }
    renderExponent(lpf_record);
    setLive(document.getElementById('hero-available'), data.available.toLocaleString(locale));
    const latest = results[0];
    document.getElementById('news-verdict').textContent = latest
      ? latest.lemma_id + (latest.kind && latest.kind !== 'prove' ? ' · ' + latest.kind : '') + ' · ' + (latest.verdict === 'ACCEPTED' ? strings.accepted : strings.rejected)
      : strings.noRecords;
    updateRouteActivity(data.panel_counts);
    if (data.tracks) appState.overviewTracks = data.tracks;
    appState.researchMap.update(appState.overviewTracks, data.route_counts, counts.published);
    renderProgramCounts(data.program_counts);
    if (appState.lastGaps === null) {
      const requested = new URLSearchParams(window.location.search).get('lemma');
      if (requested) openGap(requested);
    }
    appState.lastGaps = true;
    dom.lemmaSearch.disabled = false;
    dom.lemmaState.disabled = false;
    for (const name of ['accepted', 'open', 'published', 'attempts']) {
      setLive(document.getElementById('count-' + name), counts[name].toLocaleString(locale), counts[name]);
    }
    const proofProgress = document.getElementById('proof-progress');
    if (proofProgress) {
      proofProgress.max = Math.max(1, counts.published);
      proofProgress.value = counts.accepted;
      document.getElementById('proof-progress-caption').textContent =
        counts.accepted.toLocaleString(locale) + ' / ' + counts.published.toLocaleString(locale);
      proofProgress.closest('.target-progress')?.toggleAttribute('data-empty', counts.accepted === 0);
    }
    appState.latestRecordKey = latest ? latest.run_id + '/' + latest.run_attempt : '';
    if (appState.recordVisible && (!appState.recordLoaded || (appState.currentRecordPage === 1 && appState.displayedHead !== appState.latestRecordKey))) {
      loadRecordPage(1);
    }
    renderDesk(desk);
  } catch {
    renderExponent(null);
    if (appState.lastGaps === null) {
      dom.lemmaRows.replaceChildren(messageRow(strings.failure, anchor(strings.published, repository + '/blob/main/research/' + (topic ? 'problems.json' : 'gaps.json'))));
      dom.lemmaSearch.disabled = true;
      dom.lemmaState.disabled = true;
    }
    renderDesk(null);
  } finally {
    window.clearTimeout(timeout);
    appState.loading = false;
  }
}

export function bootstrap() {
  initDomRefs();
  initNavMenu();
  initTasks();
  initRankings();
  initRecords();
  initStageDialogs();
  appState.researchMap = createResearchMap();
  initPromptControls();
  initAvatarFallbacks();
  scheduleSponsorMarquee();
  initDesktopChrome();
  initClickTracker();

  loadStatus();
  window.setInterval(loadStatus, 120000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && Date.now() - appState.lastOverviewAt >= OVERVIEW_MIN_INTERVAL) {
      loadStatus();
    }
  });
}

if (typeof document !== 'undefined') {
  bootstrap();
}
