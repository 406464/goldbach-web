/*
 * 【模块职责】单题拆题树证据、额外证明与认领统计面板（evidence.mjs）
 * 【设计意图】把结构最复杂的单题详情证据渲染块（拆题树、经复核补充解答、积分与历史认领指标卡）
 *            拆成独立模块，同时严格保持 `taskClaimMetrics(gap)` 签名兼容既有 `task-detail.test.cjs` 单测。
 * 【核心实现】导出 `cutEvidence`（拆题状态/前提进度/反证/组合证明）、`additionalProofEvidence`（复核补充解答）
 *            与 `taskClaimMetrics`（共享奖池截止与平分状态、近 3 分钟心跳报备人数、历史认领状态 chips）。
 */

import { eventTime, lang, locale, repository, strings, topic } from './config.mjs';
import { anchor, closedClaimLabel, element, runLink, taskLink } from './dom.mjs';

export function cutEvidence(gap) {
  const zh = lang === 'zh';
  const block = element('div', undefined, 'detail-context');
  const reasons = {
    cuts_closed: zh ? '已暂停新的拆题' : 'New cuts are paused',
    cut_depth_limit: zh ? '已到拆题深度上限' : 'Cut depth limit reached',
    cut_limit: zh ? '有效拆法数已达上限' : 'Live cut limit reached',
    cut_inactive: zh ? '所属拆法已停用' : 'Cut branch is inactive',
    superseded_by_parent: zh ? '下游目标已由其他路径解决' : 'Downstream target already settled',
    parent_removed: zh ? '父题已移除' : 'Parent task removed',
    claims_closed: closedClaimLabel(gap),
    settled: zh ? '此题已结案' : 'This task is settled'
  };
  const states = {
    live: zh ? '可继续' : 'Live', refuted: zh ? '前提已证伪' : 'Premise refuted',
    completed: zh ? '已组合证明' : 'Completed', superseded: zh ? '父题已结案' : 'Parent settled',
    surplus: zh ? '未采用' : 'Unused'
  };
  block.append(element('p', [
    gap.takes_cuts ? (zh ? '可提交拆题' : 'Open for cuts') : reasons[gap.cut_reason],
    (zh ? '深度 ' : 'Depth ') + (gap.depth || 0),
    (zh ? '有效拆法 ' : 'Live cuts ') + (gap.reductions_live || 0)
  ].filter(Boolean).join(' · ')));
  const credit = (row, item) => {
    if (item.handle) row.append(' · @' + item.handle);
    if (item.pr) row.append(' · ', anchor('PR #' + item.pr, repository + '/pull/' + item.pr));
    if (item.head) row.append(' · ', runLink({run_id: item.run_id || item.run, head_sha: item.head}, item.head.slice(0, 8)));
  };
  const cuts = gap.cuts || [];
  if (gap.cut_inputs && cuts.filter(cut => cut.status === 'live').length > 1) {
    block.append(element('p', zh
      ? '每套拆法都需要其全部前提。任一套齐备即可进入组合核验。'
      : 'Each live cut needs all its premises. Any complete set can go to assembly.'));
  }
  for (const cut of cuts) {
    const row = element('p', (zh ? '拆法' : 'Cut') + ' · ' + states[cut.status]);
    if (cut.reason) row.append(' · ' + (reasons[cut.reason] || cut.reason));
    if (cut.points) row.append(' · +' + cut.points.toLocaleString(locale) + ' ' + strings.pointsUnit);
    credit(row, cut);

    const children = cut.children;
    const inputs = gap.cut_inputs;
    if (cut.status === 'live' && children.length && children.every(id => typeof inputs?.[id]?.proved === 'boolean')) {
      const proved = children.filter(id => inputs[id].proved).length;
      row.append(` · ${zh ? '已证前提' : 'Proved premises'} ${proved}/${children.length}`);
      const list = element('ul');
      for (const id of children) {
        const input = inputs[id];
        const label = input.proved ? (zh ? '已证' : 'Proved') : (zh ? '待证' : 'Unproved');
        const item = element('li', label + ' · ');
        const link = taskLink(id, input.plain_statement?.[lang] || id);
        link.title = id;
        item.append(link);
        list.append(item);
      }
      block.append(row, list);
    } else {
      for (const id of children) row.append(' · ', taskLink(id));
      block.append(row);
    }
  }
  if (gap.cut_origin?.contributor_wording) {
    const cutPr = Number(gap.cut_origin.pr);
    const cutHref = cutPr > 0 ? repository + '/pull/' + cutPr
      : (typeof gap.cut_origin.head === 'string' && /^[a-f0-9]{40}$/.test(gap.cut_origin.head)
          ? repository + '/commit/' + gap.cut_origin.head : '');
    if (cutHref) {
      block.append(anchor(zh ? '查看拆题作者的双语说明' : 'Bilingual wording from the cut author', cutHref));
    }
  }
  if (gap.refutation?.handle) {
    const row = element('p', zh ? '已核验反证' : 'Verified refutation');
    credit(row, gap.refutation);
    if (gap.refutation.module) {
      row.append(' · ', anchor(zh ? '反证源码' : 'Refutation source', repository + '/blob/' +
        gap.refutation.head + '/lean/' + gap.refutation.module.replaceAll('.', '/') + '.lean'));
    }
    block.append(row);
  }
  const staticReds = Array.isArray(gap.static_reductions) ? gap.static_reductions : [];
  for (const red of staticReds) {
    const inputs = Array.isArray(red.inputs) ? red.inputs : [];
    const bridgeId = red.bridge;
    const allPremises = [...new Set(bridgeId ? [...inputs, bridgeId] : inputs)];
    const nodes = gap.dependency_nodes || {};
    const provedCount = allPremises.filter(id => nodes[id]?.proved || nodes[id]?.resolved).length;
    const row = element('p', (zh ? '静态归约' : 'Static reduction') +
      (allPremises.length ? ` · ${zh ? '已证条件' : 'Proved conditions'} ${provedCount}/${allPremises.length}` : ''));
    const list = element('ul');
    for (const id of allPremises) {
      const node = nodes[id];
      const isBridge = id === bridgeId;
      const done = Boolean(node?.proved || node?.resolved);
      const stateLabel = done ? (zh ? '已证' : 'Proved') : (zh ? '待证' : 'Unproved');
      const roleLabel = isBridge ? (zh ? '桥接蕴涵' : 'Bridge') : (zh ? '输入前提' : 'Premise');
      const item = element('li', `${stateLabel} · ${roleLabel} · `);
      const link = taskLink(id, node?.plain_statement?.[lang] || id, node?.problem);
      link.title = id;
      item.append(link);
      if (node?.problem && node.problem !== (topic || 'goldbach')) {
        item.append(' [' + node.problem + ']');
      }
      list.append(item);
    }
    block.append(row, list);
  }
  if (gap.assembly) {
    const details = element('details');
    details.append(element('summary', zh ? '父题组合证明与贡献者' : 'Composed proof and contributors'));
    const add = (node) => {
      const row = element('p', node.gap);
      credit(row, node);
      details.append(row);
      for (const premise of node.premises || []) add(premise);
    };
    add(gap.assembly.proof);
    details.append(element('pre', gap.assembly.source));
    block.append(details);
  }
  return block;
}

export function dependencyEvidence(gap) {
  const deps = Array.isArray(gap.depends_on) ? gap.depends_on : [];
  const dependents = Array.isArray(gap.dependents) ? gap.dependents : [];
  if (!deps.length && !dependents.length) return '';
  const zh = lang === 'zh';
  const currentProblem = topic || 'goldbach';
  const nodes = gap.dependency_nodes || {};
  const block = element('div', undefined, 'detail-context detail-dependencies');
  const renderGroup = (title, ids) => {
    if (!ids.length) return;
    block.append(element('p', title));
    const list = element('ul');
    for (const id of ids) {
      const node = nodes[id];
      const done = Boolean(node?.proved || node?.resolved);
      const stateLabel = done ? (zh ? '已证' : 'Proved') : (zh ? '待证' : 'Open');
      const item = element('li', stateLabel + ' · ');
      const link = taskLink(id, node?.plain_statement?.[lang] || id, node?.problem);
      link.title = id;
      item.append(link);
      if (node?.problem && node.problem !== currentProblem) {
        item.append(' [' + node.problem + ']');
      }
      list.append(item);
    }
    block.append(list);
  };
  renderGroup(zh ? `上游依赖（${deps.length}）` : `Prerequisites (${deps.length})`, deps);
  renderGroup(zh ? `下游影响（${dependents.length}）` : `Supports (${dependents.length})`, dependents);
  return block;
}

export function additionalProofEvidence(gap) {
  const entries = Array.isArray(gap.additional_proofs) ? gap.additional_proofs : [];
  if (!entries.length) return '';
  const zh = lang === 'zh';
  const block = element('section', undefined, 'detail-additional-proofs');
  block.append(element('h4', zh ? '经复核的补充解答' : 'Re-verified additional proofs'));
  const list = element('ul');
  const reasonLabels = {
    kproof_redeclares_false_positive: zh ? '平台误判复核通过' : 'Re-verified after checker false positive',
    platform_false_positive: zh ? '平台误判复核通过' : 'Re-verified after platform false positive',
    independent_proof: zh ? '独立备选证明' : 'Independent alternative proof',
  };
  for (const entry of entries) {
    const item = element('li');
    const head = element('p', undefined, 'detail-additional-head');
    if (entry.handle) head.append(element('strong', '@' + entry.handle));
    const label = reasonLabels[entry.reason] || entry.reason;
    if (label) head.append(head.childNodes.length ? ' · ' : '', label);
    if (Number.isSafeInteger(entry.original_run_id) && entry.original_run_id > 0) {
      head.append(' · #' + entry.original_run_id);
    }
    item.append(head);

    const times = [];
    if (Number.isSafeInteger(entry.original_submitted_at) && entry.original_submitted_at > 0) {
      times.push((zh ? '原始提交：' : 'Original submission: ') + eventTime.format(new Date(entry.original_submitted_at * 1000)));
    }
    if (Number.isSafeInteger(entry.reverified_at) && entry.reverified_at > 0) {
      times.push((zh ? '复核通过：' : 'Re-verified: ') + eventTime.format(new Date(entry.reverified_at * 1000)));
    }
    if (times.length) item.append(element('p', times.join(' · '), 'detail-additional-meta'));

    const links = element('p', undefined, 'detail-additional-links');
    const sha = typeof entry.commit_sha === 'string' && /^[a-f0-9]{40}$/.test(entry.commit_sha) ? entry.commit_sha : '';
    const filePath = typeof entry.file_path === 'string'
      && /^lean\/[A-Za-z0-9_./-]+\.lean$/.test(entry.file_path)
      && !entry.file_path.includes('..')
      ? entry.file_path : '';
    if (sha) {
      links.append(anchor((zh ? 'Git 提交 ' : 'Commit ') + sha.slice(0, 8), repository + '/commit/' + sha, 'evidence-link'));
    }
    if (sha && filePath) {
      links.append(' · ', anchor(zh ? '查看归档源码' : 'View archived proof', repository + '/blob/' + sha + '/' + filePath, 'evidence-link'));
    }
    if (links.childNodes.length) item.append(links);
    list.append(item);
  }
  block.append(list);
  return block;
}

export function taskClaimMetrics(gap) {
  const zh = lang === 'zh';
  const fmt = n => n.toLocaleString(locale);
  const isSettled = Boolean(gap.proved || gap.resolved || gap.refutation?.status === 'verified');
  const working = Number.isInteger(gap.active_claims) ? gap.active_claims : 0;
  const pending = Number.isInteger(gap.pending_verifications) ? gap.pending_verifications : 0;
  const activeTotal = working + pending;
  const activeClaimers = Number.isInteger(gap.active_claimers) ? gap.active_claimers : activeTotal;
  const hist = gap.claim_history || {};
  const totalClaims = Number.isInteger(hist.total_claims) ? hist.total_claims : 0;
  const uniqueClaimers = Number.isInteger(hist.unique_claimers) ? hist.unique_claimers : 0;
  const released = Number.isInteger(hist.released) ? hist.released : 0;
  const expired = Number.isInteger(hist.expired) ? hist.expired : 0;
  const rejected = Number.isInteger(hist.rejected) ? hist.rejected : 0;
  const accepted = Number.isInteger(hist.accepted) ? hist.accepted : 0;
  const interrupted = Number.isInteger(hist.interrupted) ? hist.interrupted : 0;

  const grid = element('dl', undefined, 'detail-metrics');
  const addMetric = (title, primary, secondaryNode, wide = false) => {
    const item = element('div', undefined, wide ? 'detail-metric detail-metric-wide' : 'detail-metric');
    item.append(element('dt', title), element('dd', primary, 'detail-metric-value'));
    if (secondaryNode) {
      item.append(typeof secondaryNode === 'string'
        ? element('dd', secondaryNode, 'detail-metric-sub')
        : secondaryNode);
    }
    grid.append(item);
  };

  let scoreValue = '—';
  let scoreSub = '';
  const pool = gap.reward_pool;
  if (pool?.opened_at) {
    scoreValue = zh ? `共享奖池 ${fmt(pool.points)} 分` : `Pool · ${fmt(pool.points)} pts`;
    const cutoff = new Date(pool.closes_at * 1000).toLocaleString(locale);
    scoreSub = pool.finalized_at ? (zh ? '已平分' : 'Shares posted')
      : gap.claims_closed ? closedClaimLabel(gap)
      : Date.now() >= pool.closes_at * 1000 ? (zh ? '已截止，等待结算' : 'Closed · awaiting settlement')
      : (zh ? '交卷截止 ' : 'Submit before ') + cutoff;
    if (pool.opener_handle) scoreSub += (zh ? ' · 首解 @' : ' · First accepted @') + pool.opener_handle;
  } else if (isSettled) {
    if (Number.isSafeInteger(gap.settled_points)) {
      scoreValue = zh ? `结算 ${fmt(gap.settled_points)} 分` : `Settled · ${fmt(gap.settled_points)} pts`;
      scoreSub = zh ? '首解权威核验积分' : 'First-resolution award';
    } else {
      scoreValue = zh ? '已结案' : 'Settled';
      scoreSub = gap.assembly
        ? (zh ? '由子题组合证明结案' : 'Settled via premise assembly')
        : (zh ? '无单独结算积分记录' : 'No standalone lease award');
    }
  } else if (gap.claims_closed) {
    scoreValue = zh ? '已停止认领' : 'Claims closed';
    scoreSub = Number.isSafeInteger(gap.points)
      ? (zh ? `冻结前 ${fmt(gap.points)} 分` : `${fmt(gap.points)} pts before close`)
      : closedClaimLabel(gap);
  } else if (Number.isSafeInteger(gap.points)) {
    scoreValue = zh ? `当前 ${fmt(gap.points)} 分` : `Current ${fmt(gap.points)} pts`;
    scoreSub = zh ? '每满 3 分钟未解决 +1 分' : '+1 pt per 3 min unsolved';
  }
  addMetric(zh ? '题目分数' : 'Task score', scoreValue, scoreSub);

  const currentPrimary = activeClaimers > 0
    ? (zh ? `当前 ${fmt(activeClaimers)} 人认领` : `${fmt(activeClaimers)} ${activeClaimers === 1 ? 'person' : 'people'} claiming`)
    : (zh ? '当前 0 人认领' : '0 people claiming');
  let currentSub;
  if (activeTotal > 0) {
    currentSub = zh
      ? `${fmt(working)} 份认领中 · ${fmt(pending)} 份待核验`
      : `${fmt(working)} working · ${fmt(pending)} awaiting verification`;
  } else if (isSettled) {
    currentSub = zh ? '此题已结案，无进行中认领' : 'Settled · no active claims';
  } else if (gap.claims_closed) {
    currentSub = closedClaimLabel(gap);
  } else {
    currentSub = zh ? '当前无人占用' : 'Currently unclaimed';
  }
  if (Number.isInteger(gap.reported_users)) {
    addMetric(zh ? '正在做题（近 3 分钟报备）' : 'Working on this task (last 3 minutes)', zh ? `${fmt(gap.reported_users)} 人` : fmt(gap.reported_users),
      zh ? `${fmt(pending)} 份待核验 · 连续心跳每满 1 小时保底 +1 分`
        : `${fmt(pending)} awaiting verification · +1 guaranteed pt per continuous heartbeat hour`);
  } else {
    addMetric(zh ? '目前认领情况' : 'Current claims', currentPrimary, currentSub);
  }

  if (totalClaims === 0) {
    addMetric(
      zh ? '历史认领情况' : 'Claim history',
      zh ? '暂无认领记录' : 'No claims recorded yet',
      zh ? '尚无历史认领与释放记录' : 'No historical claim activity',
      true
    );
  } else {
    const historyPrimary = zh
      ? `历史累计 ${fmt(totalClaims)} 人次认领 · ${fmt(uniqueClaimers)} 人参与`
      : `${fmt(totalClaims)} total ${totalClaims === 1 ? 'claim' : 'claims'} · ${fmt(uniqueClaimers)} ${uniqueClaimers === 1 ? 'person' : 'people'}`;
    const breakdown = element('dd', undefined, 'detail-metric-sub detail-history-breakdown');
    const chips = [];
    if (activeTotal > 0) {
      chips.push([zh ? `进行中 ${fmt(activeTotal)}` : `Active ${fmt(activeTotal)}`, 'is-active']);
    }
    chips.push(
      [zh ? `已释放 ${fmt(released)}` : `Released ${fmt(released)}`, ''],
      [zh ? `超时 ${fmt(expired)}` : `Expired ${fmt(expired)}`, ''],
      [zh ? `未通过 ${fmt(rejected)}` : `Rejected ${fmt(rejected)}`, ''],
      [zh ? `已通过 ${fmt(accepted)}` : `Accepted ${fmt(accepted)}`, accepted > 0 ? 'is-accepted' : '']
    );
    if (interrupted > 0) {
      chips.push([zh ? `核验中断 ${fmt(interrupted)}` : `Interrupted ${fmt(interrupted)}`, '']);
    }
    for (const [label, modifier] of chips) {
      breakdown.append(element('span', label, modifier ? 'history-chip ' + modifier : 'history-chip'));
    }
    addMetric(zh ? '历史认领情况' : 'Claim history', historyPrimary, breakdown, true);
  }
  return grid;
}
