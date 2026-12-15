// 小工具：按时间算动画进度。逐帧截图，所以画面只由 t 决定。
const clamp = v => Math.max(0, Math.min(1, v));
const ease = v => 1 - (1 - clamp(v)) ** 3;
// 从 start 秒开始，用 length 秒走完 0 → 1
const progress = (t, start, length = 0.35) => ease((t - start) / length);
// 弹入：先冲过头一点再回来
const pop = (t, start) => {
  const u = t - start;
  if (u <= 0) return 0;
  if (u < 0.12) return 1.12 * (u / 0.12);
  if (u < 0.24) return 1.12 - 0.12 * ((u - 0.12) / 0.12);
  return 1;
};
// 一行内容滑进来；没到时间时占位但看不见，卡片高度不跳
const reveal = (element, t, start) => {
  const p = progress(t, start);
  element.style.opacity = p;
  element.style.transform = `translateY(${(1 - p) * 24}px)`;
};
// 挂在 window 上，卡里自己再定义 $ 也不会撞名
window.$ = selector => document.querySelector(selector);
window.$$ = selector => [...document.querySelectorAll(selector)];
// 整张卡弹入，快结束时淡出
const enter = (element, t, tilt = 0) => {
  element.style.transform = `rotate(${tilt}deg) scale(${pop(t, 0)})`;
  element.style.opacity = clamp((CARD.duration - t) / 0.16);
};
