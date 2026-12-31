# 配置

[← 回到 README](../../README.zh-CN.md)

这些是 `daemon` 的参数。用 `up` 起的时候写在 `--` 后面，两种方式分别是：

```bash
sudo bin/hotdesk up -- --idle-lend-s 0 --harness 'my_workflow\.py$'              # 方式二
bash deploy/hotdesk-container.sh -- --idle-lend-s 0 --harness 'my_workflow\.py$' # 方式一
```

完整列表：`bin/hotdesk daemon --help`。（方式一要给 HotDesk 自己那个容器加别的 `docker run` 参数：
`HOTDESK_DOCKER_ARGS="--ulimit core=1 --label owner=me" bash deploy/hotdesk-container.sh`。）

HotDesk 跑着的时候也能换。只换掉 daemon，一两秒的事；正在跑的任务照常，在等的调用都留着：

```bash
sudo bin/hotdesk set -- --background-cpus 4      # 加在现有的参数上（方式一：docker exec hotdesk python3 -m hotdesk set -- ...）
sudo bin/hotdesk set                             # 看现在有哪些
sudo bin/hotdesk set --reset                     # 回到 `up` 起的时候给的那些
```

换上以后 daemon 起不来的参数，`up` 会自己换回原来的，发命令的人中途走了也一样。换过的参数对已经在跑的任务也算数；只有一处例外：
一张卡变成留出来的卡时，正在上面的任务照用，在等它的任务会报错，和别人碰到留出来的卡一样。`--no-view`、`--no-spread`、`--events` 和各个路径只在 `up` 起的时候算数。
下次整个重起 HotDesk，以写在 `up` 后面的为准。

| 参数 | 默认 | 含义 |
|---|---|---|
| `--harness REGEX` | – | 把一个程序登记成 agent 程序（可重复） |
| `--no-spread` | 关 | 不重排卡：代码写第几张就是物理第几张 |
| `--no-view` | 关 | 完全不往容器里放视图（也就没有“查卡显示空闲”） |
| `--lend-after-s` | 30 | 一张卡这么多秒没有动静，就借给放得进剩余显存的任务；主人一用卡就先归主人；0 = 只按下一条 |
| `--idle-lend-s` | 600 | 没动静多久之后把卡借给任何在等的任务；0 = 从不 |
| `--lend-max-mem-pct` | 10 | ……主人占的显存超过这张卡的这个比例就不借 |
| `--idle-cpu-pct` | 5 | ……主人的 CPU 用量超过一个核的这个比例就不算没动静 |
| `--owner-spare-pct` | 5 | 借出去的卡上，这个比例的显存总给主人留着，不管借卡的要多少（最多留主人剩下的一半；按 `--idle-lend-s` 借出去的卡不留） |
| `--stuck-s` | 60 | 一个任务有东西挂在卡上、这么多秒没有一点进展，又有人在等它的卡，就把它的活从卡上拿下来，没有人要这些卡了再放回去；0 = 从不 |
| `--stuck-end-s` | 0 | 这样的任务在卡上耗满这么多秒、还有人在等，就结束它；0 = 从不（这是从外面做的判断，可能判断错） |
| `--background-cpus` | 三十分之一；AMD 处理器上四分之一 | 有长任务在算时，没在用卡的受管容器合起来只用这么多个 CPU；0 = 不管它们 |
| `--calm-after-s` | 60 | ……“长任务”：累计已经算满这么多秒 |
| `--promise-s` | 60 | 一个任务启动显卡运行库之后、真正用上卡之前，排在它卡列表最前面的卡有多久算作“马上有人要用”（给别的任务排卡时排在后面）。任务从启动运行库到真正用卡要隔好几分钟时（比如要加载几分钟的服务）调大，例如 600。预留的张数按“预计它要几张”算：同一个容器里同一条命令上次用了几张；否则它起了几个进程算几张（只有一个进程时，按这个程序上次用的张数）。它同时是“放行时给它的卡，在它加载期间最多替它留多久”的上限（平时按这个程序上次加载时间的两倍留） |
| `--start-wait-s` | 60 | 空卡不够任务要的张数时先不给它定卡：它在启动显卡运行库那一步等着，一张卡也不占。见过并且用卡的程序一直等到够；没见过的程序（或者有时只查卡的程序）最多等这么多秒，之后和以前一样给它定卡；只查卡的程序不等。0 = 谁都不在那一步等，一启动运行库就定卡，不管有没有空卡 |
| `--vram-budget-mb` | 64 | 一个进程在一张卡上放这么多显存以内不算“用卡”（运行库初始化用） |
| `--ignore-external` | 关 | 不归 HotDesk 管的进程在用的卡也照常分配 |
| `--cards-word NAME` | – | 你们的程序里还有哪个参数写着要用几张卡，加在 `--tensor-parallel-size`、`--tp`、`--nproc-per-node` 这些之外（可重复；写 `num-gpus` 就同时认 `--num-gpus` 和 `--num_gpus`） |
| `--memory-word NAME` | – | 还有哪个参数写着要占一张卡几成的显存（0 到 1），加在 `--gpu-memory-utilization`、`--mem-fraction-static` 之外（可重复） |
| `--server-mem-pct` | 90 | 只写了把模型摊在几张卡上、没写占多少显存的命令，按这个比例算 |
| `--reserve-cards` | 无 | 不分给任何人的卡的位置，如 `3` 或 `3,7`（有显存错误的卡、留作他用的卡）：永远不分出去，在每个任务的卡列表里排最后，`hotdesk status` 里显示 `reserved`。容器里看到的仍是全部的卡；碰到留出来的卡，那次调用马上报错（“operation not permitted”），所以要用满整机所有卡的任务会在那里报错退出，不会一直等——只在没有任务需要全部卡的机器上用 |
| `--settle` / `--deadlock` | 1 / 3 秒 | 多卡任务每拿到一张卡之后，后来的任务让它多久（它的其它进程正在路上） / 两个任务互相等多久后放行其中一个 |
