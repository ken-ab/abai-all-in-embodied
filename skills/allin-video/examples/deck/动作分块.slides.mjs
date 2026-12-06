// 讲解 PPT 的第二份示例：公式、时间轴、曲线怎么写。5 页讲「动作分块是什么」，数字都是举例。真录过的一期见 π0.6技术补充.slides.mjs。
// 渲染：node scripts/deck_build.mjs --slides examples/deck/动作分块.slides.mjs --out <你的项目目录>/动作分块PPT
//
// 每页字段：id（文件名）、ch（章节名，决定右侧高亮）、title、sub（可选）、body（HTML）、notes（可选，进 PPT 备注）
// body 里能用的零件见 scripts/deck_theme.css：key、cards、two、tbl、note、math、ul.big、fig……

export default ({ tex, texBlock, draw }) => {
  const { svg, box, arrow, text, rect, line } = draw;

  // 一步一步出 / 一次出一段，各画一行
  const why = svg(1272, 400,
    text(0, 34, '一次出一步', { size: 28, color: '#f0efec', bold: true }),
    [0, 1, 2, 3].map((i) => [
      box(i * 318, 56, 130, 84, '看', '', 'plain'),
      box(i * 318 + 150, 56, 130, 84, '1 步', '', 'hot'),
      i < 3 ? arrow(`M${i * 318 + 282} 98 H${i * 318 + 314}`) : '',
    ]),
    text(0, 182, '每一步都要等模型算完。算得比控制周期慢，手臂就停在半路'),
    line(0, 214, 1272, 214),
    text(0, 262, '一次出一段', { size: 28, color: '#f0efec', bold: true }),
    box(0, 284, 130, 84, '看', '', 'plain'),
    arrow('M132 326 H164'),
    Array.from({ length: 10 }, (_, i) => rect(168 + i * 62, 284, 56, 84, '#2a2617', { stroke: '#e8c547' })),
    text(810, 320, '算一次，连着做一段'),
    text(810, 354, '这一段就叫动作块（action chunk）', { color: '#e8c547' }));

  // 时间账：横轴 0–1000 毫秒，1 毫秒 = 1.15 像素
  const X = (ms) => 50 + ms * 1.15;
  const timeline = svg(1272, 300,
    rect(X(0), 20, 569, 64, '#2b2b28', { stroke: '#4a4a44' }),
    text(X(250), 61, '执行第 1 块（25 步）', { size: 26, color: '#f0efec', anchor: 'middle' }),
    rect(X(500), 20, 569, 64, '#2a2617', { stroke: '#e8c547' }),
    text(X(750), 61, '执行第 2 块（25 步）', { size: 26, color: '#f0efec', anchor: 'middle' }),
    rect(X(300), 130, 230, 64, '#20242a', { stroke: '#5f6b7a', dash: true }),
    text(X(400), 171, '算第 2 块', { size: 26, color: '#9fb3c8', anchor: 'middle' }),
    arrow(`M${X(497)} 128 V90`, { hot: true }),
    text(X(520), 170, '第 300 毫秒拍画面、发请求，第 500 毫秒正好接上'),
    line(X(0), 236, X(1000), 236),
    [0, 300, 500, 1000].map((ms) => [line(X(ms), 228, X(ms), 244), text(X(ms), 276, `${ms} 毫秒`, { anchor: 'middle' })]));

  // 接缝：两块各自规划，交界处会跳
  const seam = svg(600, 330,
    line(300, 20, 300, 270, { color: '#8c8b82', dash: true }),
    '<path d="M20 240 C90 235 170 200 288 92" fill="none" stroke="#a9a8a0" stroke-width="6"/>',
    '<path d="M312 168 C400 130 480 100 580 92" fill="none" stroke="#e8c547" stroke-width="6"/>',
    line(300, 92, 300, 168, { color: '#e05a4f', width: 5 }),
    text(316, 70, '跳变', { size: 26, color: '#e05a4f' }),
    text(130, 310, '第 1 块', { anchor: 'middle' }),
    text(450, 310, '第 2 块', { anchor: 'middle', color: '#e8c547' }));

  return {
    meta: {
      brand: '示例栏目',
      episode: '动作分块是什么',
      chapters: ['为什么要分块', '四个量别混', '时间账', '接缝'],
    },
    slides: [
      {
        id: 'INTRO',
        title: '动作分块是什么',
        body: `<div class="cards n2">
            <div class="card"><div class="h">为什么要分块</div><div class="p">模型算得慢，手臂不能停下来等</div></div>
            <div class="card"><div class="h">四个量别混</div><div class="p">预测多长、执行多长、多快、去噪几次</div></div>
            <div class="card"><div class="h">时间账</div><div class="p">一块能撑多久，什么时候该要下一块</div></div>
            <div class="card"><div class="h">接缝</div><div class="p">两块接起来的地方为什么会顿一下</div></div>
          </div>
          <div class="small-note">页面上的数字都是举例，不对应某个具体模型。</div>`,
        notes: '今天只讲一个词：动作分块。讲完你应该能说清四个量各是什么，再算出自己的机器人一块能撑多久。',
      },
      {
        id: 'WHY',
        ch: '为什么要分块',
        title: '模型算一次，手臂做一段',
        body: `<div class="fig mid">${why}</div>
          <div class="key">分块换来的是时间：做这一段的时候，模型可以去算下一段</div>`,
        notes: '先问观众：如果模型算一次要 200 毫秒，手臂每 20 毫秒要一个动作，会怎么样？',
      },
      {
        id: 'FOUR',
        ch: '四个量别混',
        title: '四个量，各管各的',
        body: `<table class="tbl">
            <tr><th style="width:25%">量</th><th style="width:19%">例子</th><th>管什么</th></tr>
            <tr><td><b>预测长度</b> ${tex('H')}</td><td>50 步</td><td>模型一次输出多少步</td></tr>
            <tr><td><b>执行长度</b> ${tex('n')}</td><td>25 步</td><td>真正做了多少步就换下一块，${tex('n\\le H')}</td></tr>
            <tr><td><b>控制频率</b> ${tex('f')}</td><td>50 Hz</td><td>手臂每秒收多少个目标</td></tr>
            <tr><td><b>去噪步数</b></td><td>10 次</td><td>扩散或流匹配模型生成这一块时迭代几次</td></tr>
          </table>
          <div class="note">去噪 10 次，不等于手臂动 10 下。去噪发生在模型里面，一次都没碰到真机。</div>
          <div class="key">前三个量决定手臂怎么动，第四个影响算多久、算多细</div>`,
        notes: '这一页最容易说错的是把去噪步数当成动作步数。',
      },
      {
        id: 'TIME',
        ch: '时间账',
        title: '一块能撑多久',
        body: `<div class="math">${texBlock('T_{\\text{一块}}=\\frac{n}{f}=\\frac{25\\ \\text{步}}{50\\ \\text{步/秒}}=0.5\\ \\text{秒}\\;>\\;T_{\\text{推理}}=0.2\\ \\text{秒}')}</div>
          <div class="fig">${timeline}</div>
          <div class="note">画面是第 300 毫秒拍的，新块的第 1 步也对应第 300 毫秒。等算完已经过去 200 毫秒，前 10 步过期了，要跳过去从第 11 步开始做。</div>`,
        notes: '带观众把式子代一遍自己的数。推理时间要用现场测的，别用论文里的。',
      },
      {
        id: 'SEAM',
        ch: '接缝',
        title: '两块接起来，为什么会顿一下',
        body: `<div class="two mid">
            <div class="fig">${seam}</div>
            <ul class="big">
              <li>两块看的画面不同，各自规划了一条路</li>
              <li>扩散、流匹配模型每次从随机噪声出发，同一个画面也会给出略有不同的动作</li>
              <li>换块越勤，接缝越多</li>
              <li>先量接缝有多大，再决定改执行长度，还是加衔接方法</li>
            </ul>
          </div>
          <div class="key">手臂一顿一顿时，先查块和块的接缝，再怀疑示教数据</div>`,
        notes: '收尾留一个练习：把自己机器人的 H、n、f 和推理时间写下来，算一遍能不能接上。',
      },
    ],
  };
};
