// 在页面里跑的版面检查。传给 page.evaluate 用，所以每个函数必须自包含。
// abai-allin-study 和 abai-allin-video 各带一份，内容要一样。

/**
 * 检查一块内容区有没有溢出、字太小、SVG 文字出框或互相压住。
 * opt: { area: 内容区选择器, minFont: 最小字号(px), also: [其他不能溢出的选择器], clear: 不能碰到的矩形 {x,y,w,h} }
 */
export function checkLayout(opt) {
  const issues = [];
  const tol = 2;
  const text = (el) => (el.textContent || el.tagName).trim().replace(/\s+/g, ' ').slice(0, 18) || el.tagName.toLowerCase();
  const add = (s) => { if (!issues.includes(s)) issues.push(s); };

  // 1. 内容区：任何可见元素都不能跑到外面
  for (const area of document.querySelectorAll(opt.area)) {
    const a = area.getBoundingClientRect();
    const cs = getComputedStyle(area);
    const box = {
      l: a.left + parseFloat(cs.paddingLeft), r: a.right - parseFloat(cs.paddingRight),
      t: a.top + parseFloat(cs.paddingTop), b: a.bottom - parseFloat(cs.paddingBottom),
    };
    let worst = 0;
    let who = '';
    for (const el of area.querySelectorAll('*')) {
      if (el.closest('.katex') || (el.closest('svg') && el.tagName.toLowerCase() !== 'svg')) {
        if (!el.classList.contains('katex')) continue;
      }
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) continue;
      const over = Math.max(r.right - box.r, r.bottom - box.b, box.l - r.left, box.t - r.top);
      if (over > worst) { worst = over; who = text(el); }
    }
    if (worst > tol) add(`内容超出版面 ${Math.round(worst)} 像素（「${who}」附近）。删字、换小一号的表格，或者拆成两页`);
  }

  // 2. 标题、侧栏这类固定区域
  for (const sel of opt.also ?? []) {
    for (const el of document.querySelectorAll(sel)) {
      if (el.scrollHeight - el.clientHeight > tol || el.scrollWidth - el.clientWidth > tol) add(`「${text(el)}」放不下，缩短文字`);
    }
  }

  // 3. 不能碰到的矩形（人像洞）
  if (opt.clear) {
    const c = opt.clear;
    for (const el of document.querySelectorAll('body *')) {
      if (el.children.length || !el.textContent.trim()) continue;
      const r = el.getBoundingClientRect();
      if (r.width && r.right > c.x && r.left < c.x + c.w && r.bottom > c.y && r.top < c.y + c.h) add(`「${text(el)}」压到了人像区`);
    }
  }

  // 4. SVG 文字：不出画布、不出自己的框、不互相压
  const svgs = [...document.querySelectorAll('svg')].filter((s) => !s.closest('.katex'));
  for (const svg of svgs) {
    const s = svg.getBoundingClientRect();
    const items = [...svg.querySelectorAll('text')].map((t) => ({ t, r: t.getBoundingClientRect() })).filter((i) => i.r.width);
    for (const { t, r } of items) {
      if (r.left < s.left - tol || r.right > s.right + tol || r.top < s.top - tol || r.bottom > s.bottom + tol) add(`图里的字「${text(t)}」超出画布`);
      const rect = t.closest('g.bx')?.querySelector('rect')?.getBoundingClientRect();
      if (rect && (r.left < rect.left + 2 || r.right > rect.right - 2)) add(`图里的字「${text(t)}」比它的框还宽`);
    }
    for (let i = 0; i < items.length; i++) {
      for (let j = i + 1; j < items.length; j++) {
        const p = items[i].r;
        const q = items[j].r;
        const w = Math.min(p.right, q.right) - Math.max(p.left, q.left);
        const h = Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top);
        if (w > 3 && h > 3 && h / Math.min(p.height, q.height) > 0.35) add(`图里的字「${text(items[i].t)}」和「${text(items[j].t)}」压在一起`);
      }
    }
  }

  // 5. 太小的字
  if (opt.minFont) {
    const small = new Map();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const n = walker.currentNode;
      const el = n.parentElement;
      if (!n.textContent.trim() || !el || el.closest('.katex,style,script')) continue;
      const svg = el.closest('svg');
      const scale = svg && svg.viewBox?.baseVal?.width ? svg.getBoundingClientRect().width / svg.viewBox.baseVal.width : 1;
      const size = parseFloat(getComputedStyle(el).fontSize) * scale;
      if (size < opt.minFont - 0.5) small.set(text(el), Math.round(size));
    }
    for (const [k, v] of [...small].slice(0, 5)) add(`「${k}」字号 ${v} 像素，低于 ${opt.minFont}，手机上看不清`);
  }

  // 6. 图片有没有载入
  for (const img of document.images) {
    if (!img.complete || !img.naturalWidth) add(`图片没载入：${(img.getAttribute('src') || '').slice(0, 60)}`);
  }
  return issues;
}

/** 笔记页：横向溢出、公式残留。在手机宽度和 A4 宽度下各跑一次。 */
export function checkNote(label) {
  const issues = [];
  const de = document.documentElement;
  if (de.scrollWidth > de.clientWidth + 1) {
    const wide = [...document.querySelectorAll('main *')].find((el) => {
      if (el.closest('.table-wrap,.math-display,.scroll,pre')) return false;
      return el.getBoundingClientRect().right > de.clientWidth + 1;
    });
    issues.push(`${label}：页面横向溢出 ${de.scrollWidth - de.clientWidth} 像素${wide ? `（<${wide.tagName.toLowerCase()}>「${wide.textContent.trim().slice(0, 16)}」）` : ''}`);
  }
  if (label.includes('A4')) {
    for (const el of document.querySelectorAll('.math-display,.table-wrap')) {
      if (el.scrollWidth > el.clientWidth + 2) issues.push(`${label}：${el.classList.contains('table-wrap') ? '表格' : '公式'}「${el.textContent.trim().slice(0, 16)}」比纸还宽，打印出来会被切掉`);
    }
  }
  return issues;
}
