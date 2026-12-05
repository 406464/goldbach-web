/*
 * 【模块职责】微动效、减动效感知与分段滑块定位（motion.mjs）
 * 【设计意图】将 Web Animations API 动效、用户 `prefers-reduced-motion` 无障碍降级和分段指示条几何计算
 *            独立封装，避免动画细节散落到排行榜、地图与实时计数业务代码中。
 * 【核心实现】导出 `motionOK`、`EASE_OUT`、`settle`（单元素入场）、`staggerIn`（列表错峰入场）、
 *            `setLive`（实时数字更新闪烁）与 `placePill`（分段开关滑动底块定位）。
 */

const motionQuery = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
  ? window.matchMedia('(prefers-reduced-motion: reduce)')
  : { matches: true };

export const motionOK = () => !motionQuery.matches;
export const EASE_OUT = 'cubic-bezier(.2,.7,.2,1)';

export function settle(el, delay = 0, duration = 200, from = {opacity: 0, transform: 'translateY(4px)'}) {
  if (el?.animate && motionOK()) {
    el.animate([from, {opacity: 1, transform: 'none'}], {duration, delay, easing: EASE_OUT, fill: 'backwards'});
  }
}

export function staggerIn(list) {
  if (!list) return;
  [...list.children].filter(row => !row.classList.contains('ranking-sentinel')).slice(0, 8)
    .forEach((row, i) => settle(row, i * 20));
}

export function setLive(el, text, value) {
  if (!el) return;
  const previous = el.textContent;
  if (previous !== text) {
    el.textContent = text;
    if (motionOK()) {
      el.classList.remove('is-updated', 'is-arriving');
      void el.offsetWidth;
      el.classList.add(previous && previous !== '—' ? 'is-updated' : 'is-arriving');
      el.addEventListener('animationend', () => el.classList.remove('is-updated', 'is-arriving'), {once: true});
    }
  }
  if (value !== undefined) el.classList.toggle('is-zero', value === 0);
}

export function placePill(group) {
  if (!group) return;
  const on = group.querySelector('[aria-pressed="true"], .active');
  if (!on || !on.offsetWidth) {
    group.classList.remove('pill-ready');
    return;
  }
  group.classList.add('seg-pill');
  for (const [key, value] of [['x', on.offsetLeft], ['y', on.offsetTop], ['w', on.offsetWidth], ['h', on.offsetHeight]]) {
    group.style.setProperty('--pill-' + key, value + 'px');
  }
  if (!group.classList.contains('pill-ready')) {
    void group.offsetWidth;
    group.classList.add('pill-ready');
  }
}
