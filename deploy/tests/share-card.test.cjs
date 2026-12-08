const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../share-card.js'), 'utf8');

function loadShareCard() {
  const window = {};
  const document = {
    currentScript: null,
    baseURI: 'https://www.goldbach.tech/',
    documentElement: { lang: 'zh-CN' },
    getElementById: () => null,
  };
  vm.runInNewContext(source, {
    URL,
    Uint8Array,
    atob,
    document,
    location: { hash: '', hostname: 'www.goldbach.tech' },
    window,
  });
  return window.ShareCard;
}

function approxGlyphWidth(str, fnt) {
  const match = String(fnt).match(/([\d.]+)px/);
  const size = match ? parseFloat(match[1]) : 16;
  let width = 0;
  for (const ch of String(str)) {
    if (/[\u3000-\u9fff\uff00-\uffef]/.test(ch)) width += size;
    else if (/[,. ]/.test(ch)) width += size * 0.30;
    else if (/[+#\-]/.test(ch)) width += size * 0.62;
    else if (/[0-9]/.test(ch)) width += size * 0.56;
    else width += size * 0.58;
  }
  return width;
}

function makeCanvas() {
  const draws = [];
  const ctx = {
    font: '',
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    textAlign: 'left',
    textBaseline: 'alphabetic',
    setTransform() {},
    fillRect() {},
    beginPath() {},
    roundRect() {},
    moveTo() {},
    arcTo() {},
    arc() {},
    closePath() {},
    fill() {},
    stroke() {},
    save() {},
    restore() {},
    clip() {},
    drawImage() {},
    measureText(str) {
      return { width: approxGlyphWidth(str, this.font) };
    },
    fillText(str, x, y) {
      const size = parseFloat(String(this.font).match(/([\d.]+)px/)[1]);
      draws.push({
        text: String(str),
        x,
        y,
        size,
        font: this.font,
        color: this.fillStyle,
        width: approxGlyphWidth(str, this.font),
      });
    },
  };
  return {
    width: 0,
    height: 0,
    draws,
    getContext: () => ctx,
  };
}

function basePayload(stats) {
  return {
    brand: { title: 'Goldbach Proof', subtitle: 'Research Desk', mark: 'p + q ?' },
    kicker: 'Goldbach · 1+1',
    headline: [' is proving Goldbach'],
    profile: { name: 'Alice', label: 'Zhihu · Alice', handle: 'alice', initial: 'A', avatar_url: null, github_id: null },
    stats,
    lemmas: [],
    achievements_title: 'Achievements',
    achievements_tag: 'Lean 4',
    achievements: [],
    invite: null,
    sites: [],
    footer: 'footer',
    generated_text: 'Generated 2026-12-09',
  };
}

// Stat value baseline: cardY = 470, top = cardY + 44 = 514, baseline = top + 34 * 0.86 = 543.24.
const STAT_BASELINE = 470 + 44 + 34 * 0.86;
const CELL_RIGHT = 1080 - 48 - 24;
const CELL_W = 168;
const CELL_MAX = CELL_W - 36;

function statDrawsInCell(draws, cellCount, index) {
  const left = CELL_RIGHT - CELL_W * (cellCount - index);
  const startX = left + 20;
  return draws.filter(d => Math.abs(d.y - STAT_BASELINE) < 1e-6 && d.x >= startX - 0.1 && d.x < left + CELL_W);
}

test('share-card stat shrinks affixes and fits multi-digit Chinese rank and lemmas on one baseline', async () => {
  const ShareCard = loadShareCard();
  const canvas = makeCanvas();
  await ShareCard.render(canvas, basePayload([
    { label: '累计榜名次', accent: true, value: '第 12345 名' },
    { label: '贡献积分', value: '+1,234,567' },
    { label: '通过引理', value: '1234 条' },
  ]), { allowRemoteAvatar: false });

  const rank = statDrawsInCell(canvas.draws, 3, 0);
  assert.deepEqual(rank.map(d => d.text), ['第', '12345', '名']);
  assert.ok(rank[0].size < rank[1].size && rank[2].size === rank[0].size);
  assert.match(rank[0].font, /sans-serif/);
  assert.match(rank[1].font, /serif/);
  assert.ok(rank[2].x + rank[2].width - rank[0].x <= CELL_MAX + 0.1);

  const pts = statDrawsInCell(canvas.draws, 3, 1);
  assert.deepEqual(pts.map(d => d.text), ['+1,234,567']);
  assert.ok(!pts[0].text.includes('…'));
  assert.ok(pts[0].width <= CELL_MAX + 0.1);

  const lemmas = statDrawsInCell(canvas.draws, 3, 2);
  assert.deepEqual(lemmas.map(d => d.text), ['1234', '条']);
  assert.ok(lemmas[1].size < lemmas[0].size);
  assert.ok(lemmas[1].x + lemmas[1].width - lemmas[0].x <= CELL_MAX + 0.1);
});

test('share-card stat handles negative points, punctuation-only strings, and English unranked cleanly', async () => {
  const ShareCard = loadShareCard();
  const canvas = makeCanvas();
  await ShareCard.render(canvas, basePayload([
    { label: 'All-time rank', accent: true, value: 'Not ranked yet' },
    { label: 'Points', value: '-1,234' },
    { label: 'Note', value: 'N/A.' },
  ]), { allowRemoteAvatar: false });

  const unranked = statDrawsInCell(canvas.draws, 3, 0);
  assert.deepEqual(unranked.map(d => d.text), ['Not ranked yet']);
  assert.ok(unranked[0].width <= CELL_MAX + 0.1);

  const neg = statDrawsInCell(canvas.draws, 3, 1);
  assert.deepEqual(neg.map(d => d.text), ['-1,234']);
  assert.match(neg[0].font, /serif/);
  assert.ok(neg[0].width <= CELL_MAX + 0.1);

  const note = statDrawsInCell(canvas.draws, 3, 2);
  assert.deepEqual(note.map(d => d.text), ['N/A.']);
  assert.match(note[0].font, /serif/);
});

test('share-card stat fits Chinese unranked and truncates extreme overflow within the cell', async () => {
  const ShareCard = loadShareCard();
  const canvas = makeCanvas();
  await ShareCard.render(canvas, basePayload([
    { label: '累计榜名次', accent: true, value: '尚未上榜' },
    { label: 'All-time rank', value: '#1234' },
    { label: 'Overflow', value: 'Supercalifragilisticexpialidocious' },
  ]), { allowRemoteAvatar: false });

  const zhUnranked = statDrawsInCell(canvas.draws, 3, 0);
  assert.deepEqual(zhUnranked.map(d => d.text), ['尚未上榜']);
  assert.ok(zhUnranked[0].width <= CELL_MAX + 0.1);

  const enRank = statDrawsInCell(canvas.draws, 3, 1);
  assert.deepEqual(enRank.map(d => d.text), ['#1234']);
  assert.ok(enRank[0].width <= CELL_MAX + 0.1);

  const overflow = statDrawsInCell(canvas.draws, 3, 2);
  assert.equal(overflow.length, 1);
  assert.ok(overflow[0].text.endsWith('…'));
  assert.ok(overflow[0].width <= CELL_MAX + 0.1);
});
