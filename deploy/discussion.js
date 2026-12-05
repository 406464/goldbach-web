const heroItems = Array.from(document.querySelectorAll('.hero-community details.community-item'));
const coreTeam = document.querySelector('#core-team');
const desktopHero = window.matchMedia('(min-width: 726px)');

function syncHeroCommunity() {
  if (!heroItems.length) return;
  for (const item of heroItems) {
    if (desktopHero.matches) {
      item.removeAttribute('name');
      item.open = true;
    } else {
      item.setAttribute('name', 'hero-community-qr');
      item.open = location.hash === '#core-team' && item === coreTeam;
    }
  }
}

function followCoreTeamLink() {
  if (coreTeam && location.hash === '#core-team') {
    coreTeam.open = true;
    coreTeam.scrollIntoView({ block: 'center' });
  }
}

syncHeroCommunity();
desktopHero.addEventListener('change', syncHeroCommunity);
followCoreTeamLink();
window.addEventListener('hashchange', followCoreTeamLink);

/* Community invite tiles are drawn here from the packed matrix the page carries, so a page
   view ships a few hundred bytes of data instead of an image request. Mirrors deploy/qr.py;
   deploy/test_qr.py checks the style table below against it. The SVG endpoints remain the
   fallback for browsers without JavaScript. */

/* qr-styles-begin */
const QR_BADGES = {"wechat": {"path": "M8.691 2.188C3.891 2.188 0 5.476 0 9.53c0 2.212 1.17 4.203 3.002 5.55a.59.59 0 0 1 .213.665l-.39 1.48c-.019.07-.048.141-.048.213 0 .163.13.295.29.295a.326.326 0 0 0 .167-.054l1.903-1.114a.864.864 0 0 1 .717-.098 10.16 10.16 0 0 0 2.837.403c.276 0 .543-.027.811-.05-.857-2.578.157-4.972 1.932-6.446 1.703-1.415 3.882-1.98 5.853-1.838-.576-3.583-4.196-6.348-8.596-6.348zM5.785 5.991c.642 0 1.162.529 1.162 1.18a1.17 1.17 0 0 1-1.162 1.178A1.17 1.17 0 0 1 4.623 7.17c0-.651.52-1.18 1.162-1.18zm5.813 0c.642 0 1.162.529 1.162 1.18a1.17 1.17 0 0 1-1.162 1.178 1.17 1.17 0 0 1-1.162-1.178c0-.651.52-1.18 1.162-1.18zm5.34 2.867c-1.797-.052-3.746.512-5.28 1.786-1.72 1.428-2.687 3.72-1.78 6.22.942 2.453 3.666 4.229 6.884 4.229.826 0 1.622-.12 2.361-.336a.722.722 0 0 1 .598.082l1.584.926a.272.272 0 0 0 .14.047c.134 0 .24-.111.24-.247 0-.06-.023-.12-.038-.177l-.327-1.233a.582.582 0 0 1-.023-.156.49.49 0 0 1 .201-.398C23.024 18.48 24 16.82 24 14.98c0-3.21-2.931-5.837-6.656-6.088V8.89c-.135-.01-.27-.027-.407-.03zm-2.53 3.274c.535 0 .969.44.969.982a.976.976 0 0 1-.969.983.976.976 0 0 1-.969-.983c0-.542.434-.982.97-.982zm4.844 0c.535 0 .969.44.969.982a.976.976 0 0 1-.969.983.976.976 0 0 1-.969-.983c0-.542.434-.982.97-.982z", "fill": "#ffffff", "background": "#000000"}, "qq": {"path": "M12 3.1c-3 0-5.1 2.2-5.1 5.1 0 1 .2 1.9.6 2.7-1.5 1.1-2.6 2.8-3.1 4.9-.2.8.6 1.2 1.2.7l1.6-1.3c.1 1 .4 1.9.8 2.7h8c.4-.8.7-1.7.8-2.7l1.6 1.3c.6.5 1.4.1 1.2-.7-.5-2.1-1.6-3.8-3.1-4.9.4-.8.6-1.7.6-2.7 0-2.9-2.1-5.1-5.1-5.1zM8.4 19.3h7.2c.3 0 .5.3.4.6l-.3 1c-.1.3-.3.4-.6.4H8.9c-.3 0-.5-.1-.6-.4l-.3-1c-.1-.3.1-.6.4-.6z", "fill": "#ffffff", "background": "#59b5f6"}, "core": {"path": "M12 1.5c1.1 5.3 3.7 7.9 9 9-5.3 1.1-7.9 3.7-9 9-1.1-5.3-3.7-7.9-9-9 5.3-1.1 7.9-3.7 9-9z", "fill": "#e3c580", "background": "#17231e"}};
const QR_STYLES = {"plain": {"modules": "square", "dark": "#000000", "finders": "square", "badge": null}, "wechat": {"modules": "rounded", "dark": "#000000", "finders": "rounded", "badge": "wechat"}, "qq": {"modules": "dot", "dot": 0.47, "gradient": ["#67e1ee", "#67b2f6", "#b3aaf4"], "finders": "ring", "badge": "qq"}};
/* qr-styles-end */

const QR_QUIET = 3;
let qrGradientCount = 0;

function qrNumber(value) {
  return String(Math.round(value * 1000) / 1000);
}

function qrModules(tile) {
  const size = Number(tile.dataset.qrSize);
  const packed = atob(tile.dataset.qr);
  const modules = [];
  let index = 0;
  for (let row = 0; row < size; row += 1) {
    const line = [];
    for (let column = 0; column < size; column += 1) {
      const byte = packed.charCodeAt(index >> 3);
      line.push(Boolean((byte >> (7 - (index % 8))) & 1));
      index += 1;
    }
    modules.push(line);
  }
  return modules;
}

function qrRoundedModule(x, y, radius) {
  const edge = 1 - 2 * radius;
  return `M${qrNumber(x + radius)} ${qrNumber(y)}h${qrNumber(edge)}`
    + `a${qrNumber(radius)} ${qrNumber(radius)} 0 0 1 ${qrNumber(radius)} ${qrNumber(radius)}`
    + `v${qrNumber(edge)}a${qrNumber(radius)} ${qrNumber(radius)} 0 0 1 ${qrNumber(-radius)} ${qrNumber(radius)}`
    + `h${qrNumber(-edge)}a${qrNumber(radius)} ${qrNumber(radius)} 0 0 1 ${qrNumber(-radius)} ${qrNumber(-radius)}`
    + `v${qrNumber(-edge)}a${qrNumber(radius)} ${qrNumber(radius)} 0 0 1 ${qrNumber(radius)} ${qrNumber(-radius)}z`;
}

function qrDotModule(x, y, radius) {
  return `M${qrNumber(x + 0.5 - radius)} ${qrNumber(y + 0.5)}`
    + `a${qrNumber(radius)} ${qrNumber(radius)} 0 1 0 ${qrNumber(2 * radius)} 0`
    + `a${qrNumber(radius)} ${qrNumber(radius)} 0 1 0 ${qrNumber(-2 * radius)} 0z`;
}

function qrInFinder(row, column, size) {
  return (row < 7 && column < 7) || (row < 7 && column >= size - 7) || (row >= size - 7 && column < 7);
}

function renderQrTile(tile) {
  const style = QR_STYLES[tile.dataset.qrStyle];
  if (!style) return;
  const modules = qrModules(tile);
  const size = modules.length;
  const units = size + 2 * QR_QUIET;
  qrGradientCount += 1;
  const gradientId = `qr-gradient-${qrGradientCount}`;
  const fill = style.gradient ? `url(#${gradientId})` : `var(--qr-ink, ${style.dark})`;
  const parts = [`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${units} ${units}" aria-hidden="true" focusable="false">`
    + '<rect width="100%" height="100%" fill="var(--qr-bg, #ffffff)"/>'];
  if (style.gradient) {
    const stops = style.gradient
      .map((colour, index) => `<stop offset="${index / (style.gradient.length - 1)}" stop-color="var(--qr-qq-${index}, ${colour})"/>`)
      .join('');
    parts.push(`<defs><linearGradient id="${gradientId}" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="${units}" y2="${units}">${stops}</linearGradient></defs>`);
  }

  const path = [];
  for (let row = 0; row < size; row += 1) {
    for (let column = 0; column < size; column += 1) {
      if (!modules[row][column] || (style.finders !== 'square' && qrInFinder(row, column, size))) continue;
      const x = column + QR_QUIET;
      const y = row + QR_QUIET;
      if (style.modules === 'rounded') path.push(qrRoundedModule(x, y, 0.3));
      else if (style.modules === 'dot') path.push(qrDotModule(x, y, style.dot ?? 0.47));
      else path.push(`M${x} ${y}h1v1h-1z`);
    }
  }
  parts.push(`<path fill="${fill}" d="${path.join('')}"/>`);

  if (style.finders !== 'square') {
    for (const [top, left] of [[0, 0], [0, size - 7], [size - 7, 0]]) {
      const x = left + QR_QUIET;
      const y = top + QR_QUIET;
      if (style.finders === 'ring') {
        const centreX = qrNumber(x + 3.5);
        const centreY = qrNumber(y + 3.5);
        parts.push(`<circle cx="${centreX}" cy="${centreY}" r="3.5" fill="${fill}"/>`
          + `<circle cx="${centreX}" cy="${centreY}" r="2.45" fill="var(--qr-bg, #ffffff)"/>`
          + `<circle cx="${centreX}" cy="${centreY}" r="1.5" fill="${fill}"/>`);
      } else {
        parts.push(`<rect x="${x}" y="${y}" width="7" height="7" rx="1.6" fill="${fill}"/>`
          + `<rect x="${x + 1}" y="${y + 1}" width="5" height="5" rx="1" fill="var(--qr-bg, #ffffff)"/>`
          + `<rect x="${x + 2}" y="${y + 2}" width="3" height="3" rx="0.6" fill="${fill}"/>`);
      }
    }
  }

  if (style.badge) {
    const mark = QR_BADGES[style.badge];
    const side = Math.max(6, Math.round(size * 0.22));
    const centre = units / 2;
    const outer = side + 2 * 0.9;
    const badgeBg = style.badge === 'wechat'
      ? `var(--qr-ink, ${mark.background})`
      : (style.badge === 'qq' ? `var(--qr-qq-badge, ${mark.background})` : mark.background);
    const badgeFg = `var(--qr-badge-fg, ${mark.fill})`;
    parts.push(`<rect x="${qrNumber(centre - outer / 2)}" y="${qrNumber(centre - outer / 2)}" width="${qrNumber(outer)}" height="${qrNumber(outer)}" rx="${qrNumber(outer * 0.24)}" fill="var(--qr-bg, #ffffff)"/>`
      + `<rect x="${qrNumber(centre - side / 2)}" y="${qrNumber(centre - side / 2)}" width="${side}" height="${side}" rx="${qrNumber(side * 0.22)}" fill="${badgeBg}"/>`
      + `<svg x="${qrNumber(centre - side / 2)}" y="${qrNumber(centre - side / 2)}" width="${side}" height="${side}" viewBox="0 0 24 24">`
      + `<path fill="${badgeFg}" d="${mark.path}"/></svg>`);
  }
  parts.push('</svg>');
  tile.innerHTML = parts.join('');
}

document.querySelectorAll('[data-qr]').forEach(renderQrTile);
