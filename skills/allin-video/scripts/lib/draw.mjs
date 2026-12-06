// 在 slides 文件里画流程图用的小函数：框、箭头、字。深色底，单位是像素。
import { escapeHtml } from './common.mjs';

const TONE = {
  plain: ['#242422', '#4a4a44', '#a9a8a0'], // 普通
  frozen: ['#20242a', '#5f6b7a', '#9fb3c8'], // 冻结、不更新
  hot: ['#2a2617', '#e8c547', '#e8c547'], // 这一页要讲的重点
  blue: ['#1d2a3b', '#4a86d8', '#b4cdee'], // 模型
  red: ['#3a241d', '#d9622f', '#f0bfa8'], // 动作，或者出问题的地方
};

export const draw = {
  /** 整张图。内容用模板字符串或数组拼。 */
  svg(w, h, ...parts) {
    const marker = (id, fill) => `<marker id="${id}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="${fill}"/></marker>`;
    return `<svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}"><defs>${marker('ar', '#8c8b82')}${marker('ay', '#e8c547')}</defs>${parts.flat(Infinity).join('')}</svg>`;
  },
  /** 圆角框，里面一行或两行字。字比框宽时渲染脚本会报。tone: plain / frozen / hot / blue / red */
  box(x, y, w, h, line1, line2 = '', tone = 'plain', { dash = false, size = 28 } = {}) {
    const [fill, stroke, sub] = TONE[tone];
    const cx = x + w / 2;
    const cy = y + h / 2;
    return `<g class="bx"><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="12" fill="${fill}" stroke="${stroke}" stroke-width="2"${dash ? ' stroke-dasharray="8 6"' : ''}/>`
      + `<text x="${cx}" y="${cy + (line2 ? -6 : size * 0.36)}" text-anchor="middle" font-size="${size}" font-weight="700" fill="#f0efec">${escapeHtml(line1)}</text>`
      + (line2 ? `<text x="${cx}" y="${cy + 28}" text-anchor="middle" font-size="22" fill="${sub}">${escapeHtml(line2)}</text>` : '')
      + '</g>';
  },
  /** 箭头。d 是 SVG 路径，例如 'M100 50 H180'。hot 画成强调色。 */
  arrow(d, { hot = false, dash = false } = {}) {
    return `<path d="${d}" fill="none" stroke="${hot ? '#e8c547' : '#8c8b82'}" stroke-width="2.5"${dash ? ' stroke-dasharray="8 6"' : ''} marker-end="url(#${hot ? 'ay' : 'ar'})"/>`;
  },
  text(x, y, s, { size = 24, color = '#a9a8a0', anchor = 'start', bold = false } = {}) {
    return `<text x="${x}" y="${y}" font-size="${size}" fill="${color}" text-anchor="${anchor}"${bold ? ' font-weight="700"' : ''}>${escapeHtml(s)}</text>`;
  },
  rect(x, y, w, h, fill, { stroke = 'none', rx = 8, dash = false } = {}) {
    return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${rx}" fill="${fill}" stroke="${stroke}" stroke-width="2"${dash ? ' stroke-dasharray="8 6"' : ''}/>`;
  },
  line(x1, y1, x2, y2, { color = '#4a4a44', width = 2, dash = false } = {}) {
    return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${color}" stroke-width="${width}"${dash ? ' stroke-dasharray="8 6"' : ''}/>`;
  },
};
