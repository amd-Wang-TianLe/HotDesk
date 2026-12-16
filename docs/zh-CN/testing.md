# 测试和结果

[← 回到 README](../../README.zh-CN.md)

`tests/unit/`：不需要显卡的单元测试（认任务、分卡策略、空闲时的样子、暂停）。

`tests/gpu/`：真卡上的场景。五种测试程序做同一件事（固定的整数递推，校验值有闭式解），每个场景都和独占时的结果比对；
另有一个只读驱动记录的独立检查程序（`tools/referee.py`）全程核对“同一张卡同一时刻只有一个任务在算”。

在一台有 AMD 显卡、docker 和 sudo 的机器上（场景脚本会自己起 HotDesk 和测试容器，跑完删掉）：

```bash
export HD=$PWD RUN=<一个可写的目录> HD_PREFIX=<测试容器名的前缀>
docker run --rm -v $HD:/hd:ro -v $RUN:/out <带 ROCm 和 PyTorch 的镜像> bash /hd/tests/progs/build.sh /out/build
mkdir -p $RUN/prebuilt && cp $RUN/build/{co_loader,lcg_prebuilt.co,rawdoor} $RUN/prebuilt/
bash tests/gpu/run_all.sh                  # 全部场景，约 50 分钟；日志在 $RUN/<场景>.log
bash tests/gpu/run_all.sh s04_cards        # 单个
SOAK_S=10800 python3 tests/gpu/s09_soak.py # 长时间混跑（默认 600 秒）
```

| 场景 | 检查项 | MI308X × 8 |
|---|---|---|
| s00 校准：五种程序独占时的每步耗时 | 16 | 通过 |
| s01 容器之间（含不经过任何运行库、自己发系统调用的静态程序，64 位和 32 位入口） | 24 | 通过 |
| s02 容器之内（docker exec、Claude Code / Codex / Gemini 的起命令方式、自写 workflow） | 45 | 通过 |
| s03 一条命令多进程 | 25 | 通过 |
| s04 分卡 | 74 | 通过 |
| s05 查卡（含大显存任务紧挨着交接） | 89 | 通过 |
| s06 长期占卡（门槛 20 秒）；s06_long（真实的 10 分钟） | 31 + 8 | 通过 |
| s07 异常（被杀、崩溃、删容器、门卫重启、外来进程） | 30 | 通过 |
| s08 结果和计时（独占 / 有门卫 / 没门卫；torch.profiler、rocprofv3） | 57 | 通过 |
| s09 长时间混跑（10 分钟版 8 项；3 小时版：12,434 条命令，没被杀的全部结果正确，54 万次采样没有两个任务同时在一张卡上算） | 8 | 通过 |
| s10 零侵入逐条核对 | 45 | 通过 |
| s11 按 README 部署：作为一个容器、直接在服务器上（`bin/hotdesk up`）、systemd 示例；逐个杀掉三个进程；升级步骤；带着容器停掉再起来 | 46 | 通过 |

几个数（MI308X）：HotDesk 自己的开销，在高负载混跑时三个进程合计约 14% 的一个 CPU 核、43 MB 内存；排队时每步耗时和独占相差 1.4% 以内（不排队、两个任务同时上一张卡则慢 79–104%）；
每个进程初始化显卡多 0.07 秒；`rocm-smi` 0.38 → 0.44 秒；视图挂进一个容器 0.04 秒。
