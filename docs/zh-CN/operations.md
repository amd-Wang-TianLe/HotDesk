# 运行、停止和升级

[← 回到 README](../../README.zh-CN.md)

## 运行期间要知道的

- **归 HotDesk 管的容器在运行期间离不开它。** 这些容器里的进程每次申请显存、开始用卡都要问它一声；它不在，这些调用会直接失败，
  `docker exec` 进这些容器也会被拒绝（提示连不上 seccomp agent）。所以：**先停掉归它管的容器，再停 HotDesk**；要升级就重启其中某一个进程，不要整个停掉。
- **三个进程里任何一个单独挂掉都不出事**（都测过 `kill -9`，长时间混跑里也随机杀）：daemon 挂了，等着的调用由 keeper 保管，新 daemon 接着排；
  keeper 挂了，daemon 手里有一份句柄，交还给新 keeper（新 keeper 起来之前的不到 1 秒里，对归它管的容器新发的 `docker exec` 会被拒绝）；
  viewer 挂了（崩溃或被 `kill -9`），daemon 立刻把它留下的失效视图撤掉（实测 0.1 秒内），新 viewer 起来后重新铺好。
  铺的时机由 daemon 挑：等这个容器里没有程序正在读卡列表才铺，这时新启动的程序在门口等一下（实测不到 1 秒）。
  中间这两三秒，容器里看到的是驱动原本的文件：卡按物理顺序排，别人的占用也看得到。
  viewer 被强杀的那一瞬间**正在初始化显卡的程序**会报“找不到显卡”退出，重跑即可；别的程序不受影响。`up` 会自动把挂掉的拉起来。
- **整个 HotDesk 停掉再起来**：容器不用重启，新的 `docker exec` 照常用卡；但停着的那段时间里正在算的任务会在下一次申请显存时出错或崩溃，
  一直在容器里跑着的进程（比如常驻的 agent）之后发的命令也用不了卡，需要重启那个进程。
  停之前就在卡上、还没退出的进程，HotDesk 再起来后会认回它们各自的任务。
- **任务崩溃后可能要过几分钟才真正退出。** 开着崩溃转储的机器（Ubuntu 默认的 apport，或 systemd-coredump）要先把进程的内存写成转储文件，
  写完之前进程不算退出，它占的显存和卡都还在（实测一个 PyTorch 进程约 3 分钟）。HotDesk 认得这种状态：它占的显存不到这张卡的 10% 时，
  卡马上借给等的任务，`hotdesk status` 里它显示成 `lent`；占得多的，只有剩下的显存放得下的任务能在转储写完之前用上这张卡。
- `hotdesk status` 发现一个任务里有不同的程序同时在一张卡上时会给出提示：多半是自己写的 workflow 没登记（见[规则细节](rules.md)）。

## 让它常驻（方式二）

`sudo bin/hotdesk up` 是前台运行的。要开机自启、退出后自动重启，交给 systemd：

```bash
sudo cp -r . /opt/hotdesk                      # 把仓库放到一个固定的位置（或者改 unit 文件里的路径）
sudo cp deploy/hotdesk.service /etc/systemd/system/hotdesk.service
sudo systemctl daemon-reload
sudo systemctl enable --now hotdesk
journalctl -u hotdesk -f                       # 看它打印的内容
```

unit 文件里 `KillMode=mixed` 是有意的：停止时只通知管着三个进程的那个进程，由它按顺序收尾
（daemon 先放开被按住的任务，viewer 把视图从各容器里收走，keeper 最后退）。

## `hotdesk status` 怎么读

```
HotDesk  4 cards, 6 managed container processes, 214 calls seen
card  state         for  job
   0  in use        12s  [3f2a9c1d7e10] python3 bench.py --size 4096  (pids 41872)
   1  lent       11m02s  [9b1e0c44a2f7] python3 -i warmup.py  (pids 40211)
   1  in use         8s  [3f2a9c1d7e10] ./kernel_test  (pids 41990)
   2  outside
   3  free
waiting:
   card 0       3s  [5d0c7a9e1b22] python3 tune.py
   4 free cards   1m10s  [9b1e0c44a2f7] python3 -m serve --tp 4
```

| 状态 | 意思 |
|---|---|
| `in use` | 这个任务在这张卡上 |
| `free` | 没人用 |
| `outside` | 不归 HotDesk 管的进程在用这张卡，HotDesk 不会把它分给别人 |
| `lent` | 这个任务在这张卡上但没在用，卡已经借给了别的任务；它一开始算，卡马上归它 |
| `off` | 这个任务的活暂时从卡上拿下来了：它借了别人的卡、而主人正在算，或者它卡死了、别人正在用它的卡。会自动接着跑 |
| `stuck` | 这个任务有东西挂在卡上、但没有一点进展，而在等的人放不下（或者没有人在等） |
| `held` | 卡借出去之后它又要用，而借用的那个任务没法从卡上拿下来：它被按住，对方走了自动继续 |
| `shared` | 两个任务确实在共用这张卡（多卡任务互相等时由 HotDesk 放行的） |
| `waiting:` | 在等的任务和等了多久。`card N`：卡已经给它定好了，它在门口等这一张。`N free cards`：空卡不够它要的张数，还没给它定卡（它在启动运行库那一步等着，不占卡），哪几张先空出来就用哪几张 |

方括号里是容器 ID 的前 12 位，后面是这条命令。加 `--json` 得到完整内容。

## 机器有多满：`hotdesk load`

`status` 看的是这一刻；`load` 把最近几分钟（默认 10 分钟，用 `--minutes` 改）汇总出来，数据来自 HotDesk 自己的事件记录。
它只读不改，也可以读一份存下来的记录（`--events 路径`）。

```
$ bin/hotdesk load                                # 方式一：docker exec hotdesk python3 -m hotdesk load
last 10 min   cards with a job on them: 89 % of the time   (per card: 100 90 91 95 90 85 76 84)
              agents: 12; waiting for a card took 16 % of their time (the one that waited most: 50 %)
              jobs: 33; 39 % of them waited for a card (half under 0.0 s, 9 in 10 under 103.3 s, longest 299 s)
              time waiting / (waiting + running): 21 %   waiting right now: 1
```

| 数字 | 意思 |
|---|---|
| cards with a job on them | 这段时间里所有卡的时间加起来，有任务占着的那部分（不管它是不是一直在算）。看的是还剩多少余量 |
| per card | 同一个数，按卡分开。任务总是先拿空卡，所以各张卡会比较平均；某一张明显偏高，说明有任务长时间占着它 |
| agents ... waiting took | 这段时间用过卡的 agent 有几个，它们有百分之几的时间在等卡（平均值，以及等得最多的那个）。agent 等测试结果的时候什么都做不了，所以这个数就是“因为共用，它的活慢了多少”。**平时就看这个数** |
| jobs ... waited | 这段时间到门口的任务数，以及其中等了 1 秒以上的比例 |
| time waiting / (waiting + running) | 任务“等卡 + 在卡上跑”的时间里，等卡占多少。0 % 是没人等；50 % 是等的时间和跑的时间一样长。看的是共用此刻让任务付出多少。一次要几张卡的任务，卡没凑齐之前都算在等 |
| waiting right now | 此刻在门口等的任务数 |
| cards kept by multi-card jobs ... | 多卡任务已经拿到、但还在等其余卡的那些卡时间：卡被占着，却什么都没跑。到 1 % 才显示；多卡任务和单卡任务混在一台机器上时这个数会变大 |

上面的例子来自一台 8 卡机器，上面有 12 个 agent 各在自己的容器里做 kernel 优化（它们的一次测试占一张卡 1–2 分钟）：对这台机器来说已经太多了，任何时候都有六分之一的 agent 在等卡。加 `--json` 得到同样的数字，方便接监控。

## CPU 干不干净：`hotdesk quiet`

`quiet` 列出最近一小时（`--minutes`）里结束的任务和还在跑的任务，每个任务下面写着它在算的时候，机器上还有谁用了一个核以上的 CPU：
哪个容器、会话或者服务，用了几个核，从几点到几点。服务每一步的耗时会受这个影响，见[长时间跑的服务](long-services.md)。
`--container <id 或名字>` 只看一个容器，`--json` 给脚本用。被要求让开的容器不列：它们剩下能用的那些 CPU，实测过不影响。

## 卡上干不干净：`hotdesk cards`

同一个问题，问的是显卡这一侧。对问的那段时间里（`--from 14:05 --to 15:05`，或者最近 `--minutes` 分钟）占过卡的每个任务：
还有谁在它的卡上算过、几点到几点，它自己的活有没有从卡上拿下来过、每次停了多久。

```
$ bin/hotdesk cards --container my-server --from 14:00 --to 15:00
14:02:11-now       [3f2a9c1d7e10] (my-server) vllm serve /models/... --tensor-parallel-size 8   card 0,1,2,3,4,5,6,7
    others used its cards 2 times (41s of card time), its own work was off them or held 0 times
    14:12:40-14:13:10      30s  card 3: used by [77aa01c2d3e4] (dev-7) python3 test_topk.py
    14:31:02-14:31:13      11s  card 0: used by [77aa01c2d3e4] (dev-7) python3 test_topk.py
    elsewhere on the machine: work taken off a card or put back 1 times, 14 GPU programs ended (each of these interrupts what computes on the other cards for a moment)
```

别人用一张卡的时候，这个任务自己在那张卡上没有活：谁先来谁优先。`--job <文字>` 按命令挑任务，`--json` 给出全部，时间是 1970 年以来的秒数。

## 一台机器能放多少个 agent

看 `hotdesk load` 的第二行：各个 agent 有百分之几的时间在等卡。**低于 5% 还能再加；5%–10% 就是满了；超过 10% 是多了。**

下面是用真的 coding agent 做 GPU kernel 优化量出来的（Claude Code 会话，每个一个容器，8 张卡；会话数多的几档是按真会话的节奏重放的，
并在 12 个那一档用真会话核对过）：

| agent 的一次测试要什么 | agent 数 | 卡被占着的时间 | 每个 agent 等卡 |
|---|---|---|---|
| 一张卡，1–2 分钟 | 8 | 63% | 0% |
| | 10 | 78% | 6% |
| | 12 | 83% | 13%–15% |
| | 16 | 94% | 29% |
| 全部 8 张卡，分几小段用 | 2 | 51% | 3% |
| | 3 | 65% | 8% |
| | 4 | 68% | 14% |
| 4 张卡 | 3 | 35% | 3% |
| | 4 | 39% | 5% |

- **决定这个数的，是一个 agent 自己有多少时间占着卡。** 这些会话是 60%–68%（两三分钟跑一次测试，每次占卡一两分钟），所以 8 张卡带 10 个左右。
  如果一个 agent 只有 30% 的时间占着卡，就能带 20 个左右。
- **`rocm-smi` 显示的 GPU 利用率不能用来判断。** 机器已经满了的时候它也只有 2%–3%：测试占着卡的时间里，大部分是在搬数据、编译、描 kernel。
- **先改的应该是测试，而不是 agent 的个数。** 上面单卡那几行，用的测试是先把权重放上卡、别的事都在这之后做：每次占卡 74–147 秒，
  真正需要卡的只有 10 秒左右。调整先后之后（见[把一个任务放到 HotDesk 下面](agents.md)），一个 agent 只有 6% 的时间占着卡（原来 52%–68%）：
  8 个真 agent 加 4 个按脚本跑的，等卡的时间从 13% 降到 0.5%；按新节奏重放 64 个、96 个 agent 共用这 8 张卡，等卡的时间是 0.3% 和 1.4%（卡被占着 54% 和 73%）。
  这时先到头的不再是卡；测试挪到占卡之前做的那些准备，每个 agent 要占 1–2 个 CPU 核、十来 GB 内存。
  要全部 8 张卡的那个测试，同样的调整让每次占卡短了四分之一左右，按排队规则算，一台机器能带的这种 agent 从 2 个变成 3 个。
- **只看“卡被占着的时间”也不够**：单卡任务要占到 75% 左右才开始等，要全部卡的任务占到 40% 就开始等了。
- **能分开就不要把大小不同的任务放在一台机器上。** 要整机的任务得等所有卡都空出来。在“几张卡一起给、或者一张都不给”这条规则之前实测过：
  6 个单卡任务的 agent 加 1 个每次要 8 张卡的 agent 放在一起，平均有 25% 的时间在等（8 卡的那个 47%），
  三分之一的卡时间是“占住了却在等其余卡”——`hotdesk load` 的最后一行报的就是这个数。这三分之一现在没有了；大家要等大任务来了又走，这一点没有变。
  分开放的话谁都不用等。
- 共用不影响计时：同一个 kernel，独占时量出的成绩是 2.3215–2.3255，12 个 agent 共用 8 张卡时是 2.3139–2.3291。

## 升级

一次重启一个进程，不要整个停掉。`daemon` 可以随时重启（结束它，`up` 会自动拉起新的）。
`viewer` 正常结束（不带 `-9`）时会先告诉 daemon，由 daemon 等各容器里没有程序在读卡列表时把视图收走，它再退出；
这期间启动的程序只是在门口多等一下（实测密集启动的 300 个任务全部正常，最长等 1.1 秒）。
换 daemon 时正在等空卡的任务，在新 daemon 下接着等；它对各个程序的了解（哪些用卡、用几张、加载多久）存在 `/run/hotdesk/kinds.json` 里，重启不丢——想让它忘掉就删这个文件。（文件里的名字：`python3 /x/test.py` 是这个程序在任何地方的记录；`<容器 id>| python3 /x/test.py` 是它在某个容器里的记录；`python3 /x/test.py > rocminfo` 是它调起的小工具；`> rocminfo` 是这个小工具在任何程序下面的记录。）
`keeper` 结束后新 keeper 起来之前的不到 1 秒里，对归它管的容器新发的 `docker exec` 会被拒绝，挑没人发命令的时候做。
换了代码之后，依次结束 `daemon`、`viewer`、`keeper` 这三个进程（比如 `sudo pkill -f 'hotdesk daemon'`），每结束一个，等 `up` 打印出它 `is up` 再下一个；它们会用新代码起来。
`up` 自己还是旧的，要到下次整个重起才换：`hotdesk set` 要 `up` 也认得它才能用，不认得时会说明。

## 卸载

1. 停掉（或者去掉那个参数后重起）所有归它管的容器。
2. 停 HotDesk：方式一 `docker stop -t 30 hotdesk && docker rm hotdesk`；方式二 `Ctrl-C` 或 `sudo systemctl disable --now hotdesk`。
3. `sudo rm -rf /run/hotdesk`。服务器上没有别的东西留下。
