/*
 * 【模块职责】通用 DOM 构建器、安全 URL 校验与文案格式化（dom.mjs）
 * 【设计意图】把高频复用的节点拼装、知乎头像/主页 HTTPS 白名单过滤、相对时间计算和剪贴板复制抽为纯辅助层，
 *            减少各视图模块重复代码并支持在 Node 中直接单元测试安全校验规则。
 * 【核心实现】导出 `element`、`anchor`、`taskLink`、`routeDescription`、`runLink`、`verdictTag`、
 *            `closedClaimLabel`、`reportLabel`、`messageRow`、`bindPageInput`、`rankingTimeText`、`zhihuUrl`、`agentName`、`bindPromptCopy`。
 */

import { harnessLabels, lang, relativeTime, repository, strings, topic } from './config.mjs';

export function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function anchor(label, href, className) {
  const link = element('a', label, className);
  link.href = href;
  return link;
}

export function taskHref(id, targetProblem = null) {
  const currentProblem = topic || 'goldbach';
  const query = '?lang=' + lang + '&lemma=' + encodeURIComponent(id);
  if (!targetProblem || targetProblem === currentProblem) return query;
  const rootPrefix = topic ? '../../' : '';
  const base = targetProblem === 'goldbach'
    ? rootPrefix
    : rootPrefix + 'problems/' + encodeURIComponent(targetProblem) + '/';
  return base + query;
}

export function taskLink(id, label = id, targetProblem = null) {
  return anchor(label, taskHref(id, targetProblem));
}

export function routeDescription(text) {
  const paragraph = element('p');
  const parts = text.split(/(\bL-[A-Za-z0-9]+(?:-[A-Za-z0-9]+){2,}\b)/g);
  for (let i = 0; i < parts.length; i++) {
    paragraph.append(i % 2 === 0 ? parts[i] : taskLink(parts[i]));
  }
  return paragraph.outerHTML;
}

export function runLink(run, label) {
  let path = '/actions/runs/' + run.run_id;
  if (Number.isSafeInteger(run.check_id) && run.check_id > 0) {
    path = '/runs/' + run.check_id;
  } else if (typeof run.head_sha === 'string' && /^[a-f0-9]{40}$/.test(run.head_sha)) {
    path = '/commit/' + run.head_sha;
  }
  return anchor(label + ' ↗', repository + path, 'evidence-link');
}

export function verdictTag(label, status) {
  return element('span', label, status ? 'verdict verdict-' + status : 'verdict');
}

export function closedClaimLabel(gap) {
  if (gap?.claims_closed_reason === 'superseded_by_parent') {
    return lang === 'zh' ? '下游目标已解决 · 停止认领' : 'Superseded by settled target';
  }
  if (gap?.claims_closed_reason === 'cut_inactive') {
    return lang === 'zh' ? '所属拆法已停用 · 停止认领' : 'Inactive cut premise';
  }
  return lang === 'zh' ? '已停止新领取' : 'Closed to new claims';
}

export function reportLabel(gap) {
  if (!Number.isInteger(gap.reported_users) || gap.reported_users <= 0) return '';
  return lang === 'zh' ? `${gap.reported_users} 人正在做` : `${gap.reported_users} working`;
}

export function messageRow(label, link) {
  const row = element('tr');
  const cell = element('td', label, 'empty-state');
  cell.colSpan = 3;
  if (link) cell.append(' ', link);
  row.append(cell);
  return row;
}

export function bindPageInput(input, getCurrent, getTotal, onJump) {
  if (!input) return;
  const commit = () => {
    const raw = input.value.trim();
    const total = Math.max(1, getTotal());
    const parsed = Number.parseInt(raw, 10);
    if (!Number.isFinite(parsed) || !/^[0-9]+$/.test(raw)) {
      input.value = String(getCurrent());
      return;
    }
    const target = Math.max(1, Math.min(total, parsed));
    input.value = String(target);
    if (target !== getCurrent()) onJump(target);
  };
  input.addEventListener('focus', () => input.select());
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      commit();
      input.blur();
    } else if (event.key === 'Escape') {
      input.value = String(getCurrent());
      input.blur();
    }
  });
  input.addEventListener('blur', commit);
}

export function rankingTimeText(acceptedAt) {
  const age = Math.max(0, Math.floor(Date.now() / 1000 - acceptedAt));
  if (age < 60) return strings.justNow;
  if (age < 3600) return relativeTime.format(-Math.floor(age / 60), 'minute');
  if (age < 86400) return relativeTime.format(-Math.floor(age / 3600), 'hour');
  return relativeTime.format(-Math.floor(age / 86400), 'day');
}

export function zhihuUrl(value, kind) {
  if (typeof value !== 'string' || !value) return null;
  let url;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== 'https:' || url.username || url.password || url.port) return null;
  if (kind === 'avatar') {
    return url.hostname.endsWith('.zhimg.com') ? url.href : null;
  }
  return url.hostname === 'www.zhihu.com' && /^\/people\/[^/]+\/?$/.test(url.pathname)
    ? url.href : null;
}

export function agentName(name) {
  if (!name || name === 'unknown') return lang === 'zh' ? '未记录／未知' : 'Unknown / unrecorded';
  if (name === 'other') return lang === 'zh' ? '其他工具' : 'Other tools';
  return Object.hasOwn(harnessLabels, name) ? harnessLabels[name] : name;
}

let trackEndpoint = null;

export function setTrackEndpoint(url) {
  trackEndpoint = url || null;
}

export function trackEvent(key, target) {
  if (!key || typeof fetch !== 'function') return;
  const endpoint = trackEndpoint || (typeof document !== 'undefined' && document.baseURI ? new URL('api/track', document.baseURI) : null);
  if (!endpoint) return;
  fetch(endpoint, {
    method: 'POST', keepalive: true, cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(target ? { key, target } : { key })
  }).catch(() => {});
}

export function trackAnalytics(event_type, partner_id, placement_id, destination_id) {
  try {
    const client_event_id = globalThis.crypto?.randomUUID?.();
    if (!client_event_id) return;
    const endpoint = new URL('/api/analytics/v2', window.location?.href || document.baseURI);
    fetch(endpoint, {
      method: 'POST', keepalive: true, cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ client_event_id, event_type, partner_id, placement_id, destination_id })
    }).catch(() => {});
  } catch {
    // 统计不可用时不影响页面操作。
  }
}

export function bindPromptCopy(button, prompt, announcement, manualMessage = strings.copyManual, trackKey = null) {
  if (!button || !prompt) return;
  const label = [...button.childNodes].map(node => node.cloneNode(true));
  let reset;
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(prompt.textContent);
      if (trackKey) trackEvent(trackKey);
      trackAnalytics('clipboard_success', 'goldbach', 'copy', 'clipboard');
      if (!button.dataset.state) button.style.minWidth = button.getBoundingClientRect().width + 'px';
      button.dataset.state = 'copied';
      button.textContent = strings.copied;
      announcement.textContent = strings.copied;
      window.clearTimeout(reset);
      reset = window.setTimeout(() => {
        button.replaceChildren(...label.map(node => node.cloneNode(true)));
        delete button.dataset.state;
        button.style.minWidth = '';
        announcement.textContent = '';
      }, 1900);
    } catch {
      const disclosure = prompt.closest('details');
      if (disclosure) disclosure.open = true;
      const range = document.createRange();
      range.selectNodeContents(prompt);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      announcement.textContent = manualMessage;
    }
  });
}
