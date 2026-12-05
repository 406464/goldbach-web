(function initThemeToggle() {
  const storageKey = 'goldbach-theme';
  const root = document.documentElement;
  const media = window.matchMedia?.('(prefers-color-scheme: dark)');
  const isZh = (root.lang || '').toLowerCase().startsWith('zh');
  const labels = isZh
    ? { system: '跟随系统', light: '浅色', dark: '深色' }
    : { system: 'System', light: 'Light', dark: 'Dark' };
  const nextMode = { system: 'light', light: 'dark', dark: 'system' };
  const meta = document.querySelector('meta[name="theme-color"]');
  const lightColor = meta?.content || '#f6f4ef';
  let buttons = [];
  let mode = readMode();

  function readMode() {
    try {
      const saved = localStorage.getItem(storageKey);
      if (saved === 'light' || saved === 'dark') return saved;
    } catch {}
    return 'system';
  }

  function render() {
    const theme = mode === 'system' ? (media?.matches ? 'dark' : 'light') : mode;
    root.dataset.theme = theme;
    if (meta) meta.content = theme === 'dark' ? '#121b16' : lightColor;

    const label = labels[mode];
    const nextLabel = labels[nextMode[mode]];
    const description = isZh
      ? `当前主题为${label}，切换到${nextLabel}`
      : `Color theme is ${label}. Switch to ${nextLabel}.`;
    for (const button of buttons) {
      button.querySelector('[data-theme-label]').textContent = label;
      button.setAttribute('aria-label', description);
      button.title = description;
    }
  }

  function bindControls() {
    buttons = document.querySelectorAll('[data-theme-toggle]');
    for (const button of buttons) {
      button.addEventListener('click', () => {
        mode = nextMode[mode];
        try {
          if (mode === 'system') localStorage.removeItem(storageKey);
          else localStorage.setItem(storageKey, mode);
        } catch {}
        render();
      });
    }
    render();
  }

  function updateSystemTheme() {
    if (mode === 'system') render();
  }

  if (media?.addEventListener) media.addEventListener('change', updateSystemTheme);
  else media?.addListener?.(updateSystemTheme);

  window.addEventListener('storage', (event) => {
    if (event.key !== storageKey && event.key !== null) return;
    mode = readMode();
    render();
  });

  // The script runs in the head so the saved colors apply before the page is drawn.
  if (document.readyState === 'loading') {
    render();
    document.addEventListener('DOMContentLoaded', bindControls, { once: true });
  } else {
    bindControls();
  }
})();
