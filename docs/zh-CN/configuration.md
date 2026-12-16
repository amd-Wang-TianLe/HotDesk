# 配置

[← 回到 README](../../README.zh-CN.md)

这些是 `daemon` 的参数。用 `up` 起的时候写在 `--` 后面，两种方式分别是：

```bash
sudo bin/hotdesk up -- --idle-lend-s 0 --harness 'my_workflow\.py$'              # 方式二
bash deploy/hotdesk-container.sh -- --idle-lend-s 0 --harness 'my_workflow\.py$' # 方式一
```

完整列表：`bin/hotdesk daemon --help`。

| 参数 | 默认 | 含义 |
|---|---|---|
| `--harness REGEX` | – | 把一个程序登记成 agent 程序（可重复） |
| `--no-spread` | 关 | 不重排卡：代码写第几张就是物理第几张 |
| `--no-view` | 关 | 完全不往容器里放视图（也就没有“查卡显示空闲”） |
| `--idle-lend-s` | 600 | 没动静多久之后把卡借出；0 = 从不借 |
| `--lend-max-mem-pct` | 10 | 占的显存超过这张卡的这个比例就不借 |
| `--idle-cpu-pct` | 5 | CPU 用量超过一个核的这个比例就不算没动静 |
| `--vram-budget-mb` | 64 | 一个进程在一张卡上放这么多显存以内不算“用卡”（运行库初始化用） |
| `--ignore-external` | 关 | 不归 HotDesk 管的进程在用的卡也照常分配 |
| `--settle` / `--deadlock` | 1 / 3 秒 | 多卡任务凑卡时让后来的任务等多久 / 两个任务互相等多久后放行其中一个 |
