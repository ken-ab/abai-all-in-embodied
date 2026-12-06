"""第 3 站的例子，真的训一遍：同一个画面，一半人走左边（-1），一半人走右边（+1）。

    python 03_flow_matching.py

要 PyTorch，不用显卡，普通电脑一分钟以内。看三件事：
1. 直接让网络回归动作，它学到的是 0，正好撞上障碍。
2. Flow Matching 从不同的噪声出发，走到 -1 或 +1。
3. 只走一步，又回到 0。
"""
import torch
from torch import nn

torch.manual_seed(0)


def net(inputs):
    return nn.Sequential(nn.Linear(inputs, 64), nn.SiLU(), nn.Linear(64, 64), nn.SiLU(), nn.Linear(64, 1))


def real_actions(n):
    return torch.randint(0, 2, (n, 1)) * 2.0 - 1.0          # 一半 -1，一半 +1


def train(model, loss_of_batch, steps=3000):
    opt = torch.optim.Adam(model.parameters(), 2e-3)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(opt, steps)
    for _ in range(steps):
        loss = loss_of_batch(real_actions(512))
        opt.zero_grad()
        loss.backward()
        opt.step()
        schedule.step()
    return loss.item()


# 1. 直接回归：画面永远一样，所以输入就是一个常数
direct = net(1)
train(direct, lambda a: ((direct(torch.ones_like(a)) - a) ** 2).mean())
print(f"直接回归动作：{direct(torch.ones(1, 1)).item():+.2f}")


# 2. Flow Matching
def flow_matching_loss(a):
    noise = torch.randn_like(a)
    t = torch.rand_like(a)                                  # 每个样本抽一个时间，不用把整条路走完
    x = (1 - t) * noise + t * a                             # 直线上的这个点
    target = a - noise                                      # 这条直线的速度
    return ((velocity(torch.cat([x, t], 1)) - target) ** 2).mean()


velocity = net(2)
loss = train(velocity, flow_matching_loss)
print(f"Flow Matching 训完的损失：{loss:.2f}（降不到 0 是正常的，见正文）")


@torch.no_grad()
def generate(x, steps):
    for i in range(steps):
        t = torch.full_like(x, i / steps)
        x = x + velocity(torch.cat([x, t], 1)) / steps      # 欧拉法：问一次方向，走一小步
    return x


start = torch.tensor([[-1.5], [-0.3], [0.4], [1.5]])
for steps in (10, 4, 1):
    print(f"走 {steps:>2} 步：", "  ".join(f"{a:+.1f} → {b:+.2f}" for a, b in zip(start[:, 0], generate(start, steps)[:, 0])))

out = generate(torch.randn(10000, 1), 10)[:, 0]
near = ((out.abs() - 1).abs() < 0.15).float().mean()
print(f"一万个随机噪声走 10 步：{(out > 0).float().mean():.0%} 走右边，{near:.0%} 停在 ±1 附近（差 0.15 以内）")
