# HotDesk

让一台服务器上的多个 coding agent 共用显卡：**谁真要算了谁上，算完就让出来。**
不用改 agent，不用改容器里的东西，也不用改它们跑的程序——起容器时多一个参数就行。

[English](README.md)

<!-- sharing:begin (written by tools/make_sharing_chart.py) -->
![几个 agent 团队共用一台机器换来什么：agent 只有八分之一的干活时间需要显卡，所以一台机器放得下好几个团队](docs/img/sharing.zh-CN.svg)

真实使用里量的（2026-12-18 / 12-20，一台 8 x MI300X 的服务器，48 小时）：5 个 agent 团队，各自优化一个大模型的推理 kernel，
两天里一共 111 个 agent（60 个会话加 51 个子 agent，任一时刻大约有 10 个在干活），经同一个 HotDesk 跑了 3,697 个用卡的任务（1 到 8 张卡）。

**agent 只有大约八分之一的干活时间需要显卡。** 不共用的话，这些时间它都占着卡。

| agent 干活的时间花在哪 | 小时 | 占比 |
|---|---|---|
| 模型在想、在写 | 298 | 65% |
| 跑不用卡的命令：编译、构建、改文件、同步文件 | 82 | 18% |
| 它的任务在卡上（其中显卡真正在算的占 43%） | 61 | 13% |
| 等卡 | 19 | 4% |

**所以一台机器放得下好几个团队**，每个团队只多花百分之几的时间：

| 共用这台机器的团队数 | 显卡被任务占着 | 显卡真正在算 | 一个用卡的任务平均等 | agent 因为等卡损失的干活时间 |
|---|---|---|---|---|
| 1（每个团队独占一台） | 14%（3-31%） | 6%（0-16%） | 1 秒（0-6 秒） | 0.4%（0.0-2.1%） |
| 2 | 22%（7-43%） | 9%（1-19%） | 4 秒（0-17 秒） | 1.1%（0.0-4.5%） |
| 3 | 31%（18-42%） | 13%（4-19%） | 8 秒（0-21 秒） | 2.0%（0.1-4.8%） |
| 4 | 40%（28-46%） | 17%（9-20%） | 14 秒（3-22 秒） | 3.2%（0.5-5.3%） |
| 5（实际情况） | 48%，实测 51% | 20% | 24 秒，实测 19 秒 | 5.3%，实测 4.2% |

每一行都是把各团队真实跑过的用卡任务，按线上这一版 HotDesk 的规则叠到一台机器上重放，取这么多个团队的每一种组合（平均，括号里是最低–最高）；最后一行和实测放在一起。
记录最细的那个团队里，编译和其它不用卡的命令占 agent 时间的 10%，任务在卡上占 14%。
怎么量的、每个团队各自的数：[共用换来什么](docs/zh-CN/benefit.md)。
<!-- sharing:end -->

- **它解决的事**：几个 agent（Claude Code、Codex、Gemini CLI，或者自己写的 workflow）在同一台机器上各自写脚本、编译、上卡跑。
  都往“第 0 张卡”上跑会互相挤，量出来的时间不能用；一人固定一张卡，卡又大多空着。
- **它怎么做**：程序**开始用显卡**的那一下，如果空卡不够它要的张数，这一下就先等着，够了再继续——程序只觉得这次调用慢了，
  等的时候它一张卡也不占。import、配置、编译都不占卡。
- **它怎么分**：一条命令算一个任务，一张卡同一时刻只给一个任务；任务用到几张卡占几张，哪张空用哪张。
  Python、HIP C++、汇编 kernel、直接加载的二进制都一样管；查卡（`rocm-smi` 等）不排队。
- **容器里看到的是什么**：每条命令看到的都是整台机器的全部显卡，而且都像空着，编号从 0 开始（那是它自己的编号）。
  所以不同的容器、同一个容器里的不同 agent，都照常写“第 0 张卡”就行，不用互相商量；落到哪张实体卡上、要不要等，由 HotDesk 决定。

![HotDesk 在一台服务器上怎么运行](docs/img/how-it-runs.zh-CN.svg)

## 快速开始

三步：起 HotDesk → 起你的容器时多加一个参数 → 看一眼它在工作。

### 准备

| 需要 | 说明 |
|---|---|
| AMD 显卡，amdgpu + KFD 驱动 | MI300X / MI308X / MI355X 都是这套驱动 |
| Linux + Docker（runc ≥ 1.1）+ cgroup v2 | 在 8 卡机器上测试过：MI308X（Linux 5.15、Docker 29.1、runc 1.3）和 MI300X（Linux 6.9、Docker 28.3、runc 1.2；前一版还在 Linux 5.15、Docker 27.5 上测过） |
| 服务器上的 root（`sudo`） | 方式一只需要能起特权容器；方式二要 `sudo` |
| python3 ≥ 3.9 | 只有方式二需要；不需要任何第三方包 |

### 第 1 步：起 HotDesk（两种方式选一种）

#### 方式一：作为一个容器（服务器上什么都不装）

```bash
git clone https://github.com/amd-tianlwan/HotDesk.git && cd HotDesk
bash deploy/hotdesk-container.sh
```

脚本做的就是起一个名叫 `hotdesk` 的容器，等价于下面这条命令（不用自己敲）：

```bash
docker run -d --name hotdesk --restart unless-stopped \
    --privileged --pid=host --cgroupns=host --network none \
    -v /run/hotdesk:/run/hotdesk  -v "$PWD":/opt/hotdesk:ro  -w /opt/hotdesk \
    python:3.12-slim  python3 -m hotdesk up
```

| 这一段 | 为什么要它 |
|---|---|
| `--privileged --pid=host --cgroupns=host` | HotDesk 要看到别的容器里的进程，才能认出是谁在用卡、让谁先等 |
| `--network none` | 它不需要网络 |
| `-v /run/hotdesk:/run/hotdesk` | 它在这里写出起容器要用的那个文件 `seccomp.json`，Docker 要在服务器上读到它 |
| `-v "$PWD":/opt/hotdesk:ro` | 代码，只读挂进去 |
| `python:3.12-slim` | 任何带 python3 ≥ 3.9 的镜像都行（`HOTDESK_IMAGE=<镜像> bash deploy/hotdesk-container.sh` 可以换） |

#### 方式二：直接在服务器上运行

```bash
git clone https://github.com/amd-tianlwan/HotDesk.git && cd HotDesk
sudo bin/hotdesk up
```

每条命令在做什么：

1. **`git clone … && cd HotDesk`**：取代码。不用安装、不用编译、没有第三方依赖，`bin/hotdesk` 直接从这个目录运行。
2. **`sudo bin/hotdesk up`**：起 HotDesk 并一直在前台运行（`Ctrl-C` 停止）。它做三件事：
   - 拉起三个进程：`keeper`（保管内核给的通知句柄）、`viewer`（管容器里看到的卡状态）、`daemon`（决定谁上哪张卡）。哪个挂了它会自动再拉起来。
   - 建目录 `/run/hotdesk/`，在里面写出 **`seccomp.json`**——下一步起容器要用的就是它。
   - 就绪后打印一行：`hotdesk: start containers with  --security-opt seccomp=/run/hotdesk/seccomp.json`。

要让它开机自启、退出后自动重启，用仓库里的 systemd 示例 `deploy/hotdesk.service`（见 [运行、停止和升级](docs/zh-CN/operations.md)）。

### 第 2 步：起你的容器——只多一个参数

和平时起容器的命令完全一样，只改一处：

```diff
 docker run -d --name my-agent \
     --device /dev/kfd --device /dev/dri \
-    --security-opt seccomp=unconfined \
+    --security-opt seccomp=/run/hotdesk/seccomp.json \
     <你的镜像> sleep infinity
```

- 原来写的是 `--security-opt seccomp=unconfined`：把它**换成** `--security-opt seccomp=/run/hotdesk/seccomp.json`。
- 原来没写这个参数：把它**加上**。
- 别的参数（显卡设备、挂载、镜像、环境变量）都照旧；容器里不用装任何东西。

这个文件是给 Docker 的一份规则：容器里的进程照常运行，只有 5 个显卡驱动调用在执行前先问一下 HotDesk。

注意三点：

- **不能用 `--privileged`** 起这些容器（特权容器不会装这份规则，HotDesk 就管不到它）。
- **已经在跑的容器要重起**才生效（这个参数只在起容器时起作用）。
- 没加这个参数的容器完全不受影响，但也不归 HotDesk 管：它在用的卡会被当成“外面有人在用”，不分给别人。

### 第 3 步：看它在工作

在两个容器里各跑一个用“第 0 张卡”的程序，然后看状态：

```bash
bin/hotdesk status                                # 方式二
docker exec hotdesk python3 -m hotdesk status     # 方式一
```

```
HotDesk  8 cards, 6 managed container processes, 214 calls seen
card  state         for  job
   0  in use        12s  [3f2a9c1d7e10] python3 bench.py --size 4096  (pids 41872)
   1  in use         4s  [9b1e0c44a2f7] ./kernel_test --rounds 200  (pids 41990)
   2  free
   …
```

两个程序都写的是“第 0 张卡”，但落在了两张不同的卡上；卡都占满之后，再来的任务会出现在末尾的 `waiting:` 一栏里，轮到了自动继续。

`hotdesk load` 看的不是这一刻，而是最近几分钟：卡有多少时间被占着、各个 agent 有百分之几的时间在等卡。这台服务器还能不能再加一个 agent，看这两个数（[docs/zh-CN/operations.md](docs/zh-CN/operations.md)）。
一台机器能放多少个 agent，主要取决于它们的每次测试占卡多久。任务从把第一样东西放上卡起就占着这张卡，直到退出，所以测试应该先编译、读文件、做好准备再上卡：怎么写、要告诉 agent 什么，见 [docs/zh-CN/agents.md](docs/zh-CN/agents.md)。

### 停掉

**先停归它管的容器，再停 HotDesk**（原因见下面第 1 条）。

```bash
docker stop -t 30 hotdesk && docker rm hotdesk    # 方式一（用 stop，不要 rm -f：它要先把自己放进各容器的东西收走）
# 方式二：在运行 `bin/hotdesk up` 的终端里按 Ctrl-C；用 systemd 的话 `sudo systemctl stop hotdesk`
```

## 用的时候要知道的几件事

1. **归 HotDesk 管的容器在运行期间离不开它。** HotDesk 整个停掉时，这些容器里正在算的任务会在下一次申请显存时出错，`docker exec` 进这些容器也会被拒绝；把 HotDesk 再起来就恢复。它的三个进程里任何一个单独挂掉都不出事。
2. **任务里的“第 0 张卡”不一定是物理第 0 张。** 每个任务看到的卡是“空卡排前面”的；`rocm-smi` 显示的仍是物理编号。
3. **查卡看到的是自己的。** `rocm-smi`、`amd-smi` 里，自己的任务照实显示；别的 agent、别的容器在用的卡显示成空闲。
4. **占着卡不动的任务会把卡借出去。** 占着卡但 10 分钟没动静、显存占得很少的任务，卡会借给在等的任务；它醒来时如果卡还在被用，会被按住到对方跑完再继续，不会被杀。
5. **自己写的 workflow 要登记一下名字**，否则它并行发的几条命令会被当成一个任务、同时上一张卡（`hotdesk status` 会提示）：`sudo bin/hotdesk up -- --harness 'my_workflow\.py$'`。
6. **Python 程序在等卡时按 Ctrl-C，要到轮到它那一刻才退出**；`kill`、`timeout` 立刻生效。

## 文档

| 想知道 | 看这里 |
|---|---|
| 它是怎么做到的（三个进程、门设在哪、那层只读视图） | [docs/zh-CN/how-it-works.md](docs/zh-CN/how-it-works.md) |
| 规则细节：什么算一个任务、怎么分卡、查卡看到什么、借卡 | [docs/zh-CN/rules.md](docs/zh-CN/rules.md) |
| 运行、停止、升级、systemd、某个进程挂了会怎样 | [docs/zh-CN/operations.md](docs/zh-CN/operations.md) |
| 把任务放到 HotDesk 下面：起容器、要告诉 agent 的话、怎么写只占一小会儿卡的测试 | [docs/zh-CN/agents.md](docs/zh-CN/agents.md) |
| 可以调的参数 | [docs/zh-CN/configuration.md](docs/zh-CN/configuration.md) |
| 容器里能察觉到什么、已知的限制 | [docs/zh-CN/limits.md](docs/zh-CN/limits.md) |
| 共用一台机器换来什么：agent 的时间花在哪，一到五个团队共用一台机器（真实使用里量的） | [docs/zh-CN/benefit.md](docs/zh-CN/benefit.md) |
| 测了什么、结果和实测数字 | [docs/zh-CN/testing.md](docs/zh-CN/testing.md) |
| 支持别的设备（NVIDIA、NPU）要写什么 | [docs/zh-CN/devices.md](docs/zh-CN/devices.md) |
| 改这个仓库的代码之前要知道的（给开发者和 agent） | [CLAUDE.md](CLAUDE.md) |
