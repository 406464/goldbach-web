/*
 * 【模块职责】路线筛选、引理状态机、任务表分页与详情弹窗（tasks.mjs）
 * 【设计意图】将任务浏览与详情交互内聚为单一业务模块，显式读写 `appState`；
 *            把核心状态判断（`gapStatus` / `canClaim` / `assigned`）纯化，支持原生 Node ESM 单元测试。
 * 【核心实现】导出 `programOf`、`programName`、`assigned`、`gapStatus`、`canClaim`、`rememberTasks`、
 *            `renderProgramCounts`、`chooseProgram`、`updateRouteActivity`、`openGap`、`drawGapDetail`、
 *            `lemmaRow`、`renderLemmas`、`setPage` 与事件总绑定 `initTasks()`。
 */

import { loadDisclosure, loadTaskDetail, loadTaskPage } from './api.mjs';
import { PAGE_SIZE, lang, locale, repository, strings } from './config.mjs';
import { anchor, bindPromptCopy, closedClaimLabel, element, messageRow, reportLabel, runLink, verdictTag } from './dom.mjs';
import { additionalProofEvidence, cutEvidence, dependencyEvidence, taskClaimMetrics } from './evidence.mjs';
import { appState, dom } from './state.mjs';

export function programOf(gap) {
  if (dom.programs.has(gap.route_id)) return gap.route_id;
  if (dom.programs.has(gap.track)) return gap.track;
  if (dom.programs.has(gap.program)) return gap.program;
  return gap.route_id || gap.track || 'unclassified';
}

export function programName(key) {
  return dom.programs.get(key)?.querySelector('.program-name')?.textContent ?? '';
}

export function assigned(gap) {
  return !gap.proved && Object.hasOwn(strings.assignments, appState.assignments[gap.id]);
}

export function gapStatus(gap) {
  if (gap.refutation) {
    const verified = gap.refutation.status === 'verified';
    const label = lang === 'zh' ? (verified ? '已证伪' : '反证待核验') : (verified ? 'Refuted' : 'Refutation under review');
    return { label, kind: 'occupied', style: 'in-progress' };
  }
  if (gap.resolved && !gap.proved) return { label: lang === 'zh' ? '已解决' : 'Resolved', kind: 'verified', style: 'accepted' };
  if (gap.proved) return { label: strings.proved, kind: 'verified', style: 'accepted' };
  if (gap.claims_closed) return { label: closedClaimLabel(gap), kind: 'closed', style: '' };
  if (assigned(gap)) {
    return { label: strings.assignments[appState.assignments[gap.id]], kind: 'occupied', style: 'in-progress' };
  }
  return { label: strings.open, kind: 'available', style: '' };
}

export function canClaim(gap) {
  if (gap.claims_closed) return false;
  if (gap.reward_pool?.closes_at) return Date.now() < gap.reward_pool.closes_at * 1000;
  return !gap.refutation && !gap.proved && !gap.resolved && (!assigned(gap) || gap.parallel === true);
}

export function rememberTasks(rows) {
  for (const gap of rows) {
    appState.gapRoutes.set(gap.id, programOf(gap));
    if (gap.assignment) appState.assignments[gap.id] = gap.assignment;
    else delete appState.assignments[gap.id];
  }
}

export function renderProgramCounts(programCounts) {
  for (const [key, button] of dom.programs) {
    const { total = 0, verified = 0, active = 0 } = programCounts[key] || {};
    button.classList.toggle('route-active', active > 0);
    button.querySelector('.program-count').textContent = strings.programCount(verified, total)
      + ' · ' + active + (lang === 'zh' ? ' 进行中' : ' in progress');
  }
}

export function chooseProgram(program) {
  appState.selectedProgram = program;
  for (const [key, button] of dom.programs) {
    button.setAttribute('aria-pressed', String(key === program));
  }
  dom.mapContext.textContent = programName(program) || strings.allPrograms;
  dom.mapReset.hidden = !program;
  appState.lemmaPage = 1;
  if (appState.lemmaListRequested) renderLemmas();
  appState.researchMap?.setProgram(program);
}

export function updateRouteActivity(panels) {
  for (const panel of document.querySelectorAll('[data-route-panel]')) {
    const { working = 0, submitted = 0, checking = 0, proved = 0 } = panels[panel.dataset.routePanel] || {};
    const states = { working, submitted, checking };
    panel.classList.toggle('route-active', working + submitted + checking > 0);
    const parts = Object.keys(states).filter(key => states[key])
      .map(key => states[key] + ' ' + strings.assignments[key]);
    parts.push(proved + (lang === 'zh' ? ' 已核验' : ' verified'));
    panel.querySelector('[data-route-status]').textContent = ' · ' + parts.join(' · ');
  }
}

export function openGap(id) {
  appState.selectedGap = id;
  renderGapDetail();
  if (!dom.lemmaDialog.open) dom.lemmaDialog.showModal();
  dom.detailContent.scrollTop = 0;
}

export function renderGapDetail() {
  const id = appState.selectedGap;
  if (!id) return;
  const placeholder = element('div');
  dom.detailContent.replaceChildren(placeholder);
  loadDisclosure(placeholder, () => loadTaskDetail(id), detail => {
    rememberTasks([detail]);
    drawGapDetail(detail);
  });
}

export function drawGapDetail(gap) {
  const status = gapStatus(gap);
  const identity = element('div', undefined, 'detail-identity');
  identity.append(element('code', gap.id), verdictTag(status.label, status.style));
  const role = {
    endpoint: lang === 'zh' ? '与强哥德巴赫猜想等价的总目标' : 'Final target equivalent to strong Goldbach',
    target: lang === 'zh' ? '待突破的解析估计' : 'Open analytic target',
    conditional: lang === 'zh' ? '需使用命题中所列假设' : 'Conditional on the stated hypotheses'
  }[gap.role];
  const challenge = gap.challenge_only && !gap.claims_closed && (lang === 'zh' ? '核心开放难题 · 仅按 ID 主动挑战' : 'Open research challenge · claim explicitly by ID');
  const context = [programName(programOf(gap)), role, challenge].filter(Boolean).join(' · ');
  dom.detailContent.replaceChildren(
    identity,
    element('h3', gap.plain_statement[lang]),
    element('p', context, 'detail-context'),
    taskClaimMetrics(gap),
    element('pre', gap.answer_review ? gap.question : gap.statement, 'detail-statement')
  );

  dom.detailContent.append(cutEvidence(gap));
  const depBlock = dependencyEvidence(gap);
  if (depBlock) dom.detailContent.append(depBlock);
  if (gap.brief?.[lang]) dom.detailContent.append(element('p', gap.brief[lang], 'detail-context'));
  if (gap.source) dom.detailContent.append(anchor(lang === 'zh' ? '阅读来源 ↗' : 'Read the source ↗', gap.source, 'evidence-link'));
  if (canClaim(gap) && gap.parallel) dom.detailContent.append(element('p',
    lang === 'zh' ? '此问题开放给多个参与者独立试证。' : 'This problem accepts independent proof attempts in parallel.', 'detail-context'));
  if (gap.file) {
    const file = element('p', undefined, 'detail-file');
    file.append(element('strong', strings.file), element('code', gap.file));
    dom.detailContent.append(file);
  }
  if (gap.latest) {
    dom.detailContent.append(runLink(gap.latest, strings.latestRun));
  }
  const extraProofs = additionalProofEvidence(gap);
  if (extraProofs) {
    dom.detailContent.append(extraProofs);
  }
  if (gap.refutation && !canClaim(gap)) {
    if (!gap.refutation.handle) {
      const refPr = Number(gap.refutation.pr);
      const refHead = typeof gap.refutation.head === 'string' && /^[a-f0-9]{40}$/.test(gap.refutation.head) ? gap.refutation.head : '';
      const refHref = refPr > 0 ? repository + '/pull/' + refPr : (refHead ? repository + '/commit/' + refHead : '');
      const refLabel = refPr > 0 ? status.label + ' · PR #' + refPr : (refHead ? status.label + ' · ' + refHead.slice(0, 8) : status.label);
      if (refHref) dom.detailContent.append(anchor(refLabel, refHref, 'evidence-link'));
    }
    return;
  }
  if (!canClaim(gap)) {
    const reason = gap.proved ? strings.alreadyVerified : gap.claims_closed ? closedClaimLabel(gap) : strings.occupied;
    dom.detailContent.append(element('p', reason, 'detail-context'));
    return;
  }
  if (gap.readiness === 'awaiting_premises') {
    dom.detailContent.append(element('p', lang === 'zh'
      ? '提示：此题已有活跃的拆题或静态归约前提正在推进，建议优先攻克未证子题。'
      : 'Note: Active cut or static-reduction premises are already open for this target; consider proving the unresolved premises first.', 'detail-context'));
  }
  const join = element('div', undefined, 'detail-join');
  const copy = element('button', strings.copyLemma, 'button button-primary');
  copy.type = 'button';
  const prompt = element('p', strings.lemmaPrompt(gap), 'join-prompt');
  const announcement = element('span', undefined, 'join-feedback');
  announcement.setAttribute('role', 'status');
  bindPromptCopy(copy, prompt, announcement, undefined, 'copy-lemma-prompt');
  join.append(copy, prompt, announcement);
  dom.detailContent.append(join);
}

export function lemmaRow(gap) {
  const row = element('tr');
  const claim = element('td');
  const button = element('button', gap.plain_statement[lang], 'statement-link');
  button.type = 'button';
  button.addEventListener('click', () => openGap(gap.id));
  claim.append(element('code', gap.id, 'statement-id'), button);
  const report = reportLabel(gap);
  if (report) claim.append(element('span', report, 'row-context'));
  const context = programName(programOf(gap));
  if (Number.isSafeInteger(gap.points)) {
    const points = gap.points.toLocaleString(locale);
    claim.append(element('span', lang === 'zh' ? points + ' 分' : points + ' pts', 'row-context'));
  }
  if (context) claim.append(element('span', context, 'row-context'));

  const statusCell = element('td');
  const status = gapStatus(gap);
  statusCell.append(verdictTag(status.label, status.style));
  const evidence = element('td');
  if (gap.latest) {
    evidence.append(runLink(gap.latest, strings.latestRun));
  } else {
    evidence.append(element('span', strings.noRun));
  }
  row.append(claim, statusCell, evidence);
  return row;
}

export async function renderLemmas() {
  const request = ++appState.listRequest;
  appState.lemmaListRequested = true;
  try {
    const data = await loadTaskPage({
      page: appState.lemmaPage, q: dom.lemmaSearch.value.trim().slice(0, 500),
      state: dom.lemmaState.value || 'all', program: appState.selectedProgram,
    });
    if (request !== appState.listRequest) return;
    rememberTasks(data.gaps);
    appState.lemmaPage = data.page;
    const maxPage = Math.max(1, Math.ceil(data.total / PAGE_SIZE));
    const offset = (appState.lemmaPage - 1) * PAGE_SIZE;
    dom.lemmaRows.replaceChildren(...(data.gaps.length ? data.gaps.map(lemmaRow) : [messageRow(strings.empty)]));
    dom.pageRange.textContent = data.total ? strings.pageRange(offset + 1, offset + data.gaps.length, data.total) : strings.empty;
    dom.previousPage.disabled = appState.lemmaPage === 1;
    dom.nextPage.disabled = appState.lemmaPage === maxPage;
    dom.pageSelect.disabled = maxPage === 1;
    if (dom.pageSelect.options.length !== maxPage) {
      dom.pageSelect.replaceChildren(...Array.from({ length: maxPage }, (_, index) => new Option(index + 1, index + 1)));
    }
    dom.pageSelect.value = String(appState.lemmaPage);
  } catch {
    if (request === appState.listRequest) dom.lemmaRows.replaceChildren(messageRow(strings.failure));
  }
}

export function setPage(page) {
  appState.lemmaPage = page;
  renderLemmas();
}

export function appendRouteLink(parent, id) {
  const route = appState.gapRoutes.get(id);
  if (route && dom.programs.has(route)) parent.append(anchor(programName(route), '#track-' + route, 'log-note'));
}

export function initTasks() {
  for (const [key, button] of dom.programs) {
    button.addEventListener('click', () => chooseProgram(appState.selectedProgram === key ? '' : key));
  }
  dom.mapReset?.addEventListener('click', () => {
    dom.programs.get(appState.selectedProgram)?.focus();
    chooseProgram('');
  });
  for (const panel of document.querySelectorAll('[data-route-panel]')) {
    const content = panel.querySelector('.roadmap-tasks');
    const show = page => loadDisclosure(content, () => loadTaskPage({panel: panel.dataset.routePanel, page}), data => {
      rememberTasks(data.gaps);
      const links = data.gaps.map(gap => {
        const link = anchor(gap.plain_statement[lang], '?lang=' + lang + '&lemma=' + encodeURIComponent(gap.id) + '#roadmap');
        link.dataset.roadmapTask = gap.id;
        return link;
      });
      const previous = element('button', lang === 'zh' ? '上一页' : 'Previous');
      const next = element('button', lang === 'zh' ? '下一页' : 'Next');
      previous.disabled = data.page <= 1;
      next.disabled = data.page * PAGE_SIZE >= data.total;
      previous.onclick = () => show(data.page - 1);
      next.onclick = () => show(data.page + 1);
      content.replaceChildren(...links, previous, next);
    });
    panel.addEventListener('toggle', () => { if (panel.open && !content.hasChildNodes()) show(1); });
  }
  document.getElementById('roadmap')?.addEventListener('click', event => {
    const link = event.target.closest('a[data-roadmap-task]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openGap(link.dataset.roadmapTask);
  });
  dom.lemmaDialog?.addEventListener('close', () => { appState.selectedGap = null; });
  dom.previousPage?.addEventListener('click', () => setPage(appState.lemmaPage - 1));
  dom.nextPage?.addEventListener('click', () => setPage(appState.lemmaPage + 1));
  dom.pageSelect?.addEventListener('change', () => setPage(Number(dom.pageSelect.value)));

  const lemmaDisclosure = dom.lemmaSearch?.closest('details');
  lemmaDisclosure?.addEventListener('toggle', () => {
    if (lemmaDisclosure.open && !appState.lemmaListRequested) setPage(1);
  });
  dom.lemmaSearch?.addEventListener('focus', () => { if (!appState.lemmaListRequested) setPage(1); });
  dom.lemmaSearch?.addEventListener('input', () => {
    clearTimeout(appState.lemmaSearchTimer);
    appState.lemmaSearchTimer = setTimeout(() => setPage(1), 250);
  });
  dom.lemmaState?.addEventListener('change', () => setPage(1));
  document.addEventListener('keydown', event => {
    if (event.key !== '/' || event.altKey || event.ctrlKey || event.metaKey ||
        dom.lemmaDialog?.open || dom.lemmaSearch?.disabled || event.target.closest('input, textarea, select, [contenteditable]')) return;
    event.preventDefault();
    dom.lemmaSearch?.focus();
  });
}
