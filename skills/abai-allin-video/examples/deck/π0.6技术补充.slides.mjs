// 作者真录过的一期：π0.6 技术补充（11 分 07 秒，2026-11-19 发布）。标题、表格和结论句是当时页面上的原字。
// 渲染：node scripts/deck_build.mjs --slides examples/deck/π0.6技术补充.slides.mjs --out <你的项目目录>/π0.6PPT
//
// 和成片不同的三处：
//   1. 两张论文结构图没放进来。讲到那里，让观众去看原文的图。
//   2. 「七阶段训练」成片里用的是截图，这里按口播重画了一张。
//   3. 最后一章成片里叫「小 tips」，后来统一改叫「额外知识回顾」。
// 这期怎么剪的、哪几段先放了原片，见 examples/补充讲解/两期实录.md。

export default ({ tex, draw }) => {
  const { svg, box, arrow } = draw;

  // 输入 → 模型 → 输出，一条线画下来
  const deploy = svg(1272, 170,
    box(0, 3, 320, 164, '当前图像、状态', '任务指令'),
    arrow('M322 85 H392'),
    box(396, 3, 386, 164, 'VLA', 'VLM + action expert', 'blue'),
    arrow('M784 85 H854'),
    box(858, 3, 412, 164, '动作块', '关节位置、夹爪命令', 'red'));

  const recover = svg(1272, 160,
    box(2, 3, 366, 154, '餐巾纸', '被顶成立起状态', 'red'),
    arrow('M370 80 H450'),
    box(454, 3, 366, 154, '人接管机器人', '调整姿态与抓点', 'hot'),
    arrow('M822 80 H902'),
    box(906, 3, 364, 154, '重新夹取', '交回自主策略', 'blue'));

  // 一张图讲七步：讲到哪一步，就把哪一格框出来，右边栏同时写「4 / 7」
  const STAGES = [
    ['价值预训练', '数万小时、多机器人的通用示范', 'V_{\\text{pre}}'],
    ['策略预训练', '用价值算优势，约前 30% 标 positive', '\\pi_{\\text{pre}}'],
    ['任务示范微调', '遥操作采一批，标签全填 positive', '\\pi^0'],
    ['真机采集与接管', '自主成功、自主失败、人中途接管', 'D', '加进数据'],
    ['更新价值', '前面的数据和新采的，一起再训一遍', 'V^1'],
    ['更新策略', '标签重新算；接管的那一段一律 positive', '\\pi^1'],
    ['新策略上岗', '标签固定填 positive；可以回到第 4 步再来一轮', ''],
  ];
  const stages = (on) => `<div class="stages">${STAGES.map(([h, p, out, verb = '得到'], i) => `
    <div class="st${i + 1 === on ? ' on' : ''}"><div class="h"><b>${i + 1}</b>${h}${out ? `<span>${verb} ${tex(out)}</span>` : ''}</div><div class="p">${p}</div></div>`).join('')}</div>`;

  return {
    meta: {
      brand: 'All In 具身', // 换成你的栏目名
      episode: 'π0.6 技术补充',
      chapters: ['数据', '架构', '训练', '推理', '额外知识回顾'],
      css: `
        .tbl { font-size: 31px; } .tbl th, .tbl td { padding: 27px 18px; }
        .stages { display: grid; grid-template-columns: 1fr 1fr; grid-template-rows: repeat(4, 1fr); grid-auto-flow: column; gap: 18px 24px; }
        .st { background: #222220; border: 3px solid #34342f; border-radius: 12px; padding: 22px 24px; }
        .st.on { border-color: var(--accent); background: #2a2617; }
        .st .h { font-size: 32px; font-weight: 800; display: flex; align-items: baseline; gap: 14px; }
        .st .h b { color: var(--accent); }
        .st .h span { margin-left: auto; font-size: 26px; font-weight: 400; color: #c9c8c2; white-space: nowrap; }
        .st .p { font-size: 26px; line-height: 1.5; color: #c9c8c2; margin-top: 8px; }
        .say { font-size: 38px; font-weight: 700; color: var(--accent); }
        .big { font-size: 34px; font-weight: 700; }
        .soft { font-size: 31px; line-height: 1.5; color: #a9a8a0; }
        hr { border: 0; border-top: 1.5px solid #2f2f2b; }`,
    },
    slides: [
      {
        id: 'INTRO',
        title: 'π0.6 技术补充',
        body: `<div class="cards n2">
            <div class="card"><div class="h">数据</div><div class="p">三种经验怎样进入数据池</div></div>
            <div class="card"><div class="h">架构</div><div class="p">价值网络与质量条件怎么接</div></div>
            <div class="card"><div class="h">训练</div><div class="p">四个概念与七阶段</div></div>
            <div class="card"><div class="h">推理</div><div class="p">部署与人工接管</div></div>
          </div>`,
        notes: '说清三件事：补的是哪期视频，按什么顺序讲，这期重点在哪（训练里的强化学习和七步）。',
      },
      // 放原片的几秒用这种页面：讲解页的位置是透明的，片段垫在下面；右边写清出处。成片里一共放了 6 段
      { id: 'clip_A1', ch: '数据', clip: { author: '原作者', title: '原视频的标题', from: '平台 · 原片', time: '09:10–09:23' } },
      {
        id: 'A1',
        ch: '数据',
        title: '三种经验',
        body: `<table class="tbl">
            <tr><th style="width:15%">来源</th><th style="width:43%">怎样采集</th><th>留下什么</th></tr>
            <tr><td>人类示范</td><td>人在目标机器人上完成任务</td><td>最初任务示范</td></tr>
            <tr><td>自主尝试</td><td>VLA 自己执行，成功和失败都记录</td><td>机器人实际经验</td></tr>
            <tr><td>人工纠正</td><td>执行中接管机器人，纠正后交回</td><td>困难局面的恢复动作</td></tr>
          </table>
          <div class="lbl">一条经验记录</div>
          <div class="soft">图像、机器人状态、任务、实际执行动作<br>整条任务的成败、人工接管时段</div>`,
        notes: '先有个大致印象，细节放到后面的七步里讲。',
      },
      {
        id: 'B1',
        ch: '架构',
        title: 'π0.6 的动作模型',
        body: `<table class="tbl">
            <tr><th>模块</th><th>π0.5</th><th>π0.6</th><th>变化</th></tr>
            <tr><td>语言骨干</td><td>PaliGemma / Gemma 2B</td><td>Gemma 3 4B</td><td>约 2 倍</td></tr>
            <tr><td>动作专家</td><td>约 300M</td><td>860M</td><td>约 2.9 倍</td></tr>
          </table>
          <div class="soft">高低层、拆分子任务、两边的输入，都沿用 π0.5</div>`,
        notes: '对照着讲：先说沿用了什么，再说哪里变大了。',
      },
      {
        id: 'C1',
        ch: '训练',
        title: '奖励、回报、价值、优势',
        body: `<table class="tbl">
            <tr><th style="width:15%">概念</th><th style="width:45%">含义</th><th>在这篇里</th></tr>
            <tr><td>奖励 r</td><td>按规则给当前步计分</td><td>普通步 −1，成功终止 0<br>失败终止 −C_fail</td></tr>
            <tr><td>回报 R</td><td>这次轨迹从当前到结束的奖励之和</td><td>录完后，按奖励规则累加</td></tr>
            <tr><td>价值 V</td><td>根据当前局面预测未来回报</td><td>提供「通常预期怎样」的基准</td></tr>
            <tr><td>优势 A</td><td>这段动作相对预期好多少</td><td>区间奖励 + 结束 V − 开始 V</td></tr>
          </table>
          <div class="key">R 作为答案训练 V，再用 V 估计动作的优势</div>`,
        notes: '这一页讲了 4 分多钟，没有换页。拿第 0 帧和第 1 帧算一遍：V1 − V0，再加上这一步的 −1，大于 0 就是比预期好。',
      },
      { id: 'C6', ch: '训练', title: '七阶段训练', body: stages(0), notes: '先让观众看全貌，再一步一步讲。' },
      ...STAGES.map(([name], i) => ({
        id: `C6_${i + 1}`, ch: '训练', sub: `${i + 1} / 7　${name}`, title: '七阶段训练', body: stages(i + 1),
      })),
      {
        id: 'D1',
        ch: '推理',
        title: '部署时的 VLA',
        body: `<div class="say">固定输入 Advantage: positive</div>
          <div class="fig" style="margin:34px 0">${deploy}</div>
          <div class="big">先预测子任务，再在 positive 条件下生成动作</div>
          <div class="soft">执行后读取新观测，生成下一块动作<br>新经验进入数据池，供下一轮训练使用</div>`,
      },
      {
        id: 'E2',
        ch: '额外知识回顾',
        title: '稀疏奖励的局限',
        body: `<div class="say">终点结果无法保证定位最早出错的动作</div>
          <div class="soft">夹爪一直晃动，最后超时<br>失败回报里仍没有「正确抓法」的动作示范</div>
          <hr style="margin:24px 0">
          <div class="big">从卡住的局面补充恢复经验</div>
          <div class="fig">${recover}</div>`,
      },
    ],
  };
};
