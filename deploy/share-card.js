/* Contributor share card: drawn in the browser on a <canvas> and exported as PNG.
 *
 * The server only returns data from GET api/share-card (identity-gated); nothing is
 * rendered server-side. The QR matrices come from deploy/qr.py matrix_payload().
 */
(function () {
  'use strict';

  const script = document.currentScript;
  const siteScript = script?.dataset?.siteScript || script?.src;
  const BASE = siteScript ? new URL('.', new URL(siteScript, document.baseURI)).href : '';
  const W = 1080, BASE_H = 1440, SCALE = 2, M = 48;

  // deploy/site.css :root
  const C = {
    paper: '#f6f4ed', sheet: '#fffdf8', ink: '#17231e', body: '#424943', muted: '#58625a',
    line: '#dad9cc', blue: '#204136', green: '#2e614d', greenPale: '#e8f1ea',
    desk: '#14241e', deskBorder: '#40524a', gold: '#e3c580', deskText: '#f8f4e7', deskMuted: '#a9b6ae',
    chipBg: '#f1ead7', chipText: '#685529', chipBorder: '#dcd0ac', goldRing: '#d2ab64',
    rankGold: '#c9a24a', rankGoldText: '#8a6a1f',
  };
  const SERIF = '"Iowan Old Style","Palatino Linotype","Book Antiqua",Georgia,"Noto Serif CJK SC","Songti SC",SimSun,serif';
  const SANS = 'system-ui,-apple-system,"Segoe UI","Noto Sans CJK SC","Microsoft YaHei",sans-serif';
  const MONO = '"SFMono-Regular",Consolas,"Liberation Mono",monospace';
  const NO_LINE_START = '，。、！？；：）】》”’%…';

  const font = (size, family, weight, style) => `${style || 'normal'} ${weight || 400} ${size}px ${family}`;

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    if (ctx.roundRect) { ctx.roundRect(x, y, w, h, r); return; }
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function panel(ctx, x, y, w, h, fill, stroke, radius) {
    roundRect(ctx, x, y, w, h, radius === undefined ? 12 : radius);
    ctx.fillStyle = fill;
    ctx.fill();
    if (stroke) { ctx.lineWidth = 1; ctx.strokeStyle = stroke; ctx.stroke(); }
  }

  function text(ctx, value, x, top, fnt, color, align) {
    ctx.font = fnt;
    ctx.fillStyle = color;
    ctx.textAlign = align || 'left';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText(value, x, top + parseFloat(fnt.match(/([\d.]+)px/)[1]) * 0.86);
    return ctx.measureText(value).width;
  }

  function width(ctx, value, fnt) {
    ctx.font = fnt;
    return ctx.measureText(value).width;
  }

  function fit(ctx, value, fnt, max) {
    if (width(ctx, value, fnt) <= max) return value;
    let cut = value;
    while (cut && width(ctx, cut + '…', fnt) > max) cut = cut.slice(0, -1);
    return cut + '…';
  }

  /* A stat value such as "第 123 名": the number keeps the large serif size and the words around it
     are set smaller, then everything shrinks until it fits the cell. */
  function stat(ctx, value, x, top, max, color) {
    const parts = String(value).match(/^(\D*?)\s*([+\-#]?\d[\d,.]*)\s*(\D*)$/);
    const pre = parts ? parts[1] : '', num = parts ? parts[2] : String(value), post = parts ? parts[3] : '';
    let size = 34, small = 0, gap = 0, total = 0;
    for (size of [34, 31, 28, 25, 22, 19, 17]) {
      small = parts ? Math.round(size * 0.6) : size;
      gap = Math.round(size * 0.12);
      total = width(ctx, num, font(size, SERIF, 700))
        + (pre ? width(ctx, pre, font(small, SANS, 700)) + gap : 0)
        + (post ? width(ctx, post, font(small, SANS, 700)) + gap : 0);
      if (total <= max) break;
    }
    if (total > max) {
      text(ctx, fit(ctx, String(value), font(size, SERIF, 700), max), x, top + (34 - size) * 0.86, font(size, SERIF, 700), color);
      return;
    }
    const big = font(size, SERIF, 700), affix = font(small, SANS, 700);
    // Every part sits on the baseline the 34px value would have.
    const bigTop = top + (34 - size) * 0.86, smallTop = top + (34 - small) * 0.86;
    let cursor = x;
    if (pre) cursor += text(ctx, pre, cursor, smallTop, affix, color) + gap;
    cursor += text(ctx, num, cursor, bigTop, big, color);
    if (post) text(ctx, post, cursor + gap, smallTop, affix, color);
  }

  /* Split runs into breakable tokens: Latin words stay together, CJK breaks per character. */
  function tokens(runs) {
    const out = [];
    for (const run of runs) {
      let word = '';
      for (const ch of run.text) {
        if (/[A-Za-z0-9@._+\-]/.test(ch)) { word += ch; continue; }
        if (word) { out.push(Object.assign({}, run, {text: word})); word = ''; }
        out.push(Object.assign({}, run, {text: ch}));
      }
      if (word) out.push(Object.assign({}, run, {text: word}));
    }
    return out;
  }

  /* Greedy wrap. `groups` are arrays of runs that prefer to stay on one line (a phrase),
     so the headline breaks at phrase boundaries and only splits inside a phrase when it cannot fit. */
  function wrap(ctx, groups, max) {
    const lines = [[]];
    let line = lines[0];
    let used = 0;
    const nextLine = () => { lines.push([]); used = 0; return lines[lines.length - 1]; };
    for (const group of groups) {
      const items = tokens(group);
      let groupWidth = 0;
      for (const item of items) groupWidth += width(ctx, item.text, item.font);
      if (line.length && used + groupWidth > max) line = nextLine();
      for (const token of items) {
        const w = width(ctx, token.text, token.font);
        if (used + w > max && line.length && !NO_LINE_START.includes(token.text)) {
          line = nextLine();
          if (token.text === ' ') continue;
        }
        line.push(token);
        used += w;
      }
    }
    return lines;
  }

  function drawLines(ctx, lines, x, top, lineHeight) {
    let y = top;
    for (const line of lines) {
      let cursor = x;
      for (const token of line) {
        ctx.font = token.font;
        ctx.fillStyle = token.color;
        ctx.textAlign = 'left';
        ctx.textBaseline = 'alphabetic';
        ctx.fillText(token.text, cursor, y + token.size * 0.86);
        cursor += ctx.measureText(token.text).width;
      }
      y += lineHeight;
    }
  }

  function loadImage(url, crossOrigin) {
    return new Promise((resolve, reject) => {
      const image = new Image();
      if (crossOrigin) image.crossOrigin = 'anonymous';
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error('image_load_failed'));
      image.src = url;
    });
  }

  /* Packed matrix from deploy/qr.py matrix_payload(): row-major, most significant bit first. */
  function drawQr(ctx, packed, size, cx, top, box) {
    const bytes = Uint8Array.from(atob(packed), ch => ch.charCodeAt(0));
    const quiet = 4;
    const step = Math.max(1, Math.floor(box / (size + 2 * quiet)));
    const side = (size + 2 * quiet) * step;
    const left = Math.round(cx - side / 2);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(left, top, side, side);
    ctx.fillStyle = '#000000';
    for (let row = 0; row < size; row += 1) {
      for (let column = 0; column < size; column += 1) {
        const index = row * size + column;
        if (bytes[index >> 3] & (0x80 >> (index & 7))) {
          ctx.fillRect(left + (column + quiet) * step, top + (row + quiet) * step, step, step);
        }
      }
    }
  }

  function avatar(ctx, image, initial, cx, cy, r) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.closePath();
    ctx.fillStyle = C.blue;
    ctx.fill();
    if (image) {
      ctx.clip();
      const side = Math.min(image.naturalWidth, image.naturalHeight);
      ctx.drawImage(image, (image.naturalWidth - side) / 2, (image.naturalHeight - side) / 2, side, side,
        cx - r, cy - r, r * 2, r * 2);
      ctx.restore();
    } else {
      ctx.restore();
      text(ctx, initial, cx, cy - 19, font(38, SERIF, 700), C.gold, 'center');
    }
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.lineWidth = 2;
    ctx.strokeStyle = C.goldRing;
    ctx.stroke();
  }

  async function render(canvas, data, options) {
    const opts = options || {};
    const lemmas = Array.isArray(data.lemmas) ? data.lemmas : [];
    const lemmaBlock = lemmas.length ? 44 + lemmas.length * 74 + 16 : 0;
    const H = BASE_H + lemmaBlock;
    const ctx = canvas.getContext('2d');
    canvas.width = W * SCALE;
    canvas.height = H * SCALE;
    ctx.setTransform(SCALE, 0, 0, SCALE, 0, 0);
    ctx.fillStyle = C.paper;
    ctx.fillRect(0, 0, W, H);

    const logo = opts.logoImage || (opts.logoUrl ? await loadImage(opts.logoUrl) : null);
    // The avatar is loaded in the browser with CORS so the exported PNG stays readable.
    // Zhihu first, then the GitHub avatar of the linked account, then the name initial.
    let photo = null;
    if (opts.allowRemoteAvatar !== false) {
      const candidates = [];
      if (data.profile.avatar_url) candidates.push(data.profile.avatar_url);
      if (/^[1-9][0-9]{0,19}$/.test(String(data.profile.github_id || ''))) {
        candidates.push('https://avatars.githubusercontent.com/u/' + data.profile.github_id + '?s=192&v=4');
      }
      for (const url of candidates) {
        photo = await loadImage(url, true).catch(() => null);
        if (photo) break;
      }
    }

    // header -----------------------------------------------------------------
    if (logo) ctx.drawImage(logo, M, 36, 108, 108);
    const headX = M + (logo ? 128 : 0);
    text(ctx, data.brand.title, headX, 48, font(38, SERIF, 700), C.ink);
    text(ctx, data.brand.subtitle, headX, 102, font(21, SANS), C.muted);
    const chipFont = font(26, SERIF, 700, 'italic');
    const chipW = width(ctx, data.brand.mark, chipFont) + 44;
    panel(ctx, W - M - chipW, 64, chipW, 48, C.chipBg, C.chipBorder, 8);
    text(ctx, data.brand.mark, W - M - chipW / 2, 74, chipFont, C.chipText, 'center');
    ctx.fillStyle = C.line;
    ctx.fillRect(M, 168, W - 2 * M, 1);

    // headline ---------------------------------------------------------------
    ctx.fillStyle = C.rankGold;
    ctx.fillRect(M, 206, 56, 3);
    text(ctx, data.kicker, M + 72, 190, font(22, SANS, 700), C.rankGoldText);
    const titleMax = W - 2 * M;
    const phrases = Array.isArray(data.headline) ? data.headline : [data.headline];
    let titleLines = null, titleSize = 58;
    for (const size of [58, 54, 50, 46, 42]) {
      const name = {text: data.profile.name, color: C.blue, font: font(size, SERIF, 700), size};
      const groups = [[name]].concat(phrases.map(phrase => [
        {text: phrase, color: C.ink, font: font(size, SERIF, 700), size},
      ]));
      titleLines = wrap(ctx, groups, titleMax);
      titleSize = size;
      if (titleLines.length <= 3) break;
    }
    drawLines(ctx, titleLines, M, 228, Math.round(titleSize * 1.28));

    // identity and personal stats --------------------------------------------
    const cardY = 470, cardH = 104;
    panel(ctx, M, cardY, W - 2 * M, cardH, C.sheet, C.line);
    avatar(ctx, photo, data.profile.initial, M + 64, cardY + cardH / 2, 36);
    const identityX = M + 118;
    text(ctx, fit(ctx, data.profile.label, font(28, SANS, 700), 330), identityX, cardY + 18, font(28, SANS, 700), C.ink);
    text(ctx, fit(ctx, 'GitHub · @' + data.profile.handle, font(21, SANS), 330), identityX, cardY + 58, font(21, SANS), C.muted);
    const cells = data.stats;
    const cellW = 168, cellRight = W - M - 24;
    cells.forEach((cell, index) => {
      const left = cellRight - cellW * (cells.length - index);
      if (index) { ctx.fillStyle = C.line; ctx.fillRect(left, cardY + 20, 1, cardH - 40); }
      text(ctx, cell.label, left + 20, cardY + 16, font(19, SANS), C.muted);
      stat(ctx, cell.value, left + 20, cardY + 44, cellW - 36, cell.accent ? C.blue : C.ink);
    });

    // recently proved lemmas --------------------------------------------------
    if (lemmas.length) {
      let ly = 600;
      text(ctx, data.lemmas_title, M, ly, font(30, SERIF, 700), C.ink);
      text(ctx, data.lemmas_total, W - M, ly + 4, font(22, SANS), C.muted, 'right');
      ly += 44;
      for (const lemma of lemmas) {
        panel(ctx, M, ly, W - 2 * M, 64, C.sheet, C.line);
        roundRect(ctx, M, ly + 8, 4, 48, 2);
        ctx.fillStyle = C.green;
        ctx.fill();
        text(ctx, lemma.id, M + 22, ly + 9, font(19, MONO), C.blue);
        text(ctx, fit(ctx, lemma.brief || lemma.id, font(21, SANS), W - 2 * M - 22 - 150), M + 22, ly + 35,
          font(21, SANS), C.ink);
        const date = new Date(lemma.finished_at * 1000).toLocaleDateString(data.locale || 'zh-CN');
        text(ctx, date, W - M - 22, ly + 10, font(18, SANS), C.muted, 'right');
        const unitW = text(ctx, data.points_unit || '', W - M - 22, ly + 40, font(18, SANS), C.muted, 'right');
        text(ctx, '+' + lemma.points, W - M - 22 - unitW - 6, ly + 30, font(26, SERIF, 700), C.ink, 'right');
        ly += 74;
      }
    }

    // achievements -----------------------------------------------------------
    let y = 600 + lemmaBlock;
    const tagFont = font(20, SANS, 700);
    const tagW = data.achievements_tag ? width(ctx, data.achievements_tag, tagFont) + 28 : 0;
    // The heading shrinks to keep the tag on the same line; the tag drops only if the title still cannot fit.
    let headingSize = 30;
    for (const size of [30, 27, 24]) {
      headingSize = size;
      if (width(ctx, data.achievements_title, font(size, SERIF, 700)) + (tagW ? tagW + 24 : 0) <= W - 2 * M) break;
    }
    text(ctx, data.achievements_title, M, y + (30 - headingSize), font(headingSize, SERIF, 700), C.ink);
    if (tagW && width(ctx, data.achievements_title, font(headingSize, SERIF, 700)) + tagW + 24 <= W - 2 * M) {
      panel(ctx, W - M - tagW, y + 2, tagW, 34, C.greenPale, null, 6);
      text(ctx, data.achievements_tag, W - M - tagW / 2, y + 8, tagFont, C.green, 'center');
    }
    y += 44;
    for (const item of data.achievements) {
      panel(ctx, M, y, W - 2 * M, 96, C.sheet, C.line);
      panel(ctx, M + 16, y + 14, 68, 68, C.desk, C.deskBorder, 10);
      text(ctx, item.badge, M + 50, y + 31, font(28, SERIF, 700), C.gold, 'center');
      const statusFont = font(20, SANS, 700);
      const statusW = width(ctx, item.status, statusFont) + 28;
      panel(ctx, W - M - 18 - statusW, y + 16, statusW, 32, C.greenPale, null, 6);
      text(ctx, item.status, W - M - 18 - statusW / 2, y + 21, statusFont, C.green, 'center');
      const copyX = M + 16 + 68 + 22;
      const copyMax = W - M - 18 - statusW - 22 - copyX;
      text(ctx, fit(ctx, item.title, font(28, SANS, 700), copyMax), copyX, y + 14, font(28, SANS, 700), C.ink);
      text(ctx, fit(ctx, item.detail, font(21, SANS), W - M - 18 - copyX), copyX, y + 54, font(21, SANS), C.muted);
      y += 108;
    }

    // invite: hand the image to an agent -------------------------------------
    if (data.invite) {
      const inviteY = 900 + lemmaBlock, inviteH = 100;
      panel(ctx, M, inviteY, W - 2 * M, inviteH, C.desk, C.deskBorder);
      text(ctx, fit(ctx, data.invite.text, font(27, SANS, 700), W - 2 * M - 56), M + 28, inviteY + 18,
        font(27, SANS, 700), C.deskText);
      const labelW = text(ctx, data.invite.label, M + 28, inviteY + 60, font(20, SANS), C.deskMuted);
      text(ctx, fit(ctx, data.invite.url, font(26, MONO, 700), W - 2 * M - 56 - labelW - 14), M + 28 + labelW + 14,
        inviteY + 57, font(26, MONO, 700), C.gold);
    }

    // sites and QR codes -----------------------------------------------------
    const panelH = 368, panelY = H - 56 - panelH, half = (W - 2 * M) / 2;
    panel(ctx, M, panelY, W - 2 * M, panelH, C.sheet, C.line);
    ctx.fillStyle = C.line;
    ctx.fillRect(M + half, panelY + 24, 1, panelH - 48);
    data.sites.forEach((site, index) => {
      const cx = M + half * index + half / 2;
      const nameFont = font(25, SANS, 700), tagFont = font(20, SANS);
      const tag = ' · ' + site.tag;
      const startX = cx - (width(ctx, site.name, nameFont) + width(ctx, tag, tagFont)) / 2;
      text(ctx, site.name, startX, panelY + 18, nameFont, C.ink);
      text(ctx, tag, startX + width(ctx, site.name, nameFont), panelY + 21, tagFont, C.muted);
      drawQr(ctx, site.matrix, site.size, cx, panelY + 62, 250);
      text(ctx, site.host, cx, panelY + 324, font(22, MONO), C.blue, 'center');
    });

    // footer -----------------------------------------------------------------
    text(ctx, data.footer, M, H - 42, font(20, SANS), C.muted);
    text(ctx, data.generated_text, W - M, H - 42, font(20, SANS), C.muted, 'right');
  }

  /* Downscale the supersampled canvas to the PNG that gets copied or downloaded. */
  function toBlob(canvas) {
    return new Promise((resolve, reject) => {
      const out = document.createElement('canvas');
      out.width = W;
      out.height = canvas.height / SCALE;
      const outCtx = out.getContext('2d');
      outCtx.imageSmoothingQuality = 'high';
      outCtx.drawImage(canvas, 0, 0, out.width, out.height);
      out.toBlob(blob => (blob ? resolve(blob) : reject(new Error('export_failed'))), 'image/png');
    });
  }

  // Exposed for the page glue below and for rendering checks.
  window.ShareCard = {render, toBlob};

  // ---- page glue -------------------------------------------------------------
  const STRINGS = {
    zh: {
      loading: '正在生成分享图…',
      ready: '已生成。复制图片发到微信，或在微信里长按图片保存、转发。',
      copied: '已复制图片，去微信粘贴发送。',
      copyFailed: '这个浏览器不支持复制图片，请长按图片保存或下载。',
      share: '分享',
      alt: '我的分享图',
      login: '用知乎登录并关联 GitHub 后，就可以生成自己的分享图。',
      loginLink: '去知乎登录',
      link: '你的知乎账号还没有关联 GitHub，关联后即可生成。',
      linkLink: '去关联 GitHub',
      canonical: '请到 www.goldbach.tech 生成分享图。',
      canonicalLink: '前往 www.goldbach.tech',
      unavailable: '暂时无法生成分享图，请稍后再试。',
    },
    en: {
      loading: 'Generating your share card…',
      ready: 'Ready. Copy the image into WeChat, or long-press it to save and share.',
      copied: 'Image copied. Paste it into WeChat.',
      copyFailed: 'This browser cannot copy images. Long-press the image to save it, or download it.',
      share: 'Share',
      alt: 'My share card',
      login: 'Sign in with Zhihu and link GitHub to generate your own share card.',
      loginLink: 'Sign in with Zhihu',
      link: 'Your Zhihu account is not linked to GitHub yet. Link it to generate the card.',
      linkLink: 'Link GitHub',
      canonical: 'Generate the share card on www.goldbach.tech.',
      canonicalLink: 'Open www.goldbach.tech',
      unavailable: 'The share card is temporarily unavailable. Try again shortly.',
    },
  };

  const lang = (document.documentElement.lang || '').toLowerCase().startsWith('zh') ? 'zh' : 'en';
  const T = STRINGS[lang];
  const button = document.getElementById('share-card-button');
  const dialog = document.getElementById('share-card-dialog');
  if (!button || !dialog || typeof dialog.showModal !== 'function') return;
  const status = document.getElementById('share-card-status');
  const preview = document.getElementById('share-card-preview');
  const actions = document.getElementById('share-card-actions');
  const copyButton = document.getElementById('share-card-copy');
  const downloadLink = document.getElementById('share-card-download');
  const shareButton = document.getElementById('share-card-share');
  let blob = null;
  let downloadUrl = null;

  const element = (tag, className, content) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content) node.textContent = content;
    return node;
  };

  function dataUrl(blobValue) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error('read_failed'));
      reader.readAsDataURL(blobValue);
    });
  }

  function showGate(state, payload) {
    const box = element('div', 'share-card-gate');
    const origin = location.hostname === 'www.goldbach.tech' ? BASE : 'https://www.goldbach.tech/';
    let message = T.unavailable, href = null, label = null;
    if (state === 'login') { message = T.login; href = origin + (payload.next || '').replace(/^\//, ''); label = T.loginLink; }
    else if (state === 'link') { message = T.link; href = origin + (payload.next || '').replace(/^\//, ''); label = T.linkLink; }
    else if (state === 'canonical') { message = T.canonical; href = origin + '?lang=' + lang + '#share-card'; label = T.canonicalLink; }
    box.append(element('p', null, message));
    if (href) {
      const link = element('a', 'button button-primary', label);
      link.href = href;
      box.append(link);
    }
    preview.replaceChildren(box);
    status.textContent = '';
  }

  async function open() {
    if (!dialog.open) dialog.showModal();
    preview.replaceChildren();
    actions.hidden = true;
    status.textContent = T.loading;
    let response, payload = null;
    try {
      response = await fetch(BASE + 'api/share-card?lang=' + lang, {credentials: 'same-origin'});
      payload = await response.json();
    } catch (error) {
      showGate('unavailable', {});
      return;
    }
    if (!response.ok || !payload || payload.state !== 'ready') {
      showGate(payload && payload.state, payload || {});
      return;
    }
    const date = new Date(payload.generated_at * 1000).toLocaleDateString(payload.locale || (lang === 'zh' ? 'zh-CN' : 'en-GB'));
    const canvas = document.createElement('canvas');
    const card = Object.assign({}, payload, {generated_text: payload.generated_label + ' ' + date});
    let image;
    try {
      const originIcon = BASE + 'goldbach-icon.svg';
      const icon = document.querySelector('link[rel="icon"]')?.href || originIcon;
      // Canvas exports need a readable image. Local mirrors may be outside the CDN's CORS policy.
      const logoImage = await loadImage(icon, true).catch(() => loadImage(originIcon));
      try {
        await render(canvas, card, {logoImage});
        blob = await toBlob(canvas);
      } catch (error) {
        // An avatar that cannot be read back taints the canvas; redraw without it.
        await render(canvas, card, {logoImage, allowRemoteAvatar: false});
        blob = await toBlob(canvas);
      }
      image = new Image();
      image.alt = T.alt;
      // A data: URL keeps long-press save working inside the WeChat browser.
      image.src = await dataUrl(blob);
    } catch (error) {
      showGate('unavailable', payload);
      return;
    }
    if (downloadUrl) URL.revokeObjectURL(downloadUrl);
    downloadUrl = URL.createObjectURL(blob);
    downloadLink.href = downloadUrl;
    preview.replaceChildren(image);
    const file = new File([blob], 'goldbach-share.png', {type: 'image/png'});
    shareButton.hidden = !(navigator.canShare && navigator.canShare({files: [file]}));
    actions.hidden = false;
    status.textContent = T.ready;
  }

  button.addEventListener('click', open);
  copyButton.addEventListener('click', async () => {
    if (!blob) return;
    try {
      if (!navigator.clipboard || !window.ClipboardItem) throw new Error('unsupported');
      await navigator.clipboard.write([new ClipboardItem({'image/png': blob})]);
      status.textContent = T.copied;
    } catch (error) {
      status.textContent = T.copyFailed;
    }
  });
  shareButton.addEventListener('click', async () => {
    if (!blob) return;
    try {
      await navigator.share({files: [new File([blob], 'goldbach-share.png', {type: 'image/png'})], title: document.title});
    } catch (error) {
      // The user dismissed the share sheet.
    }
  });
  if (location.hash === '#share-card') open();
})();
