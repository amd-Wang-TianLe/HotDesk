# 运行、停止和升级

[← 回到 README](../../README.zh-CN.md)

## 运行期间要知道的

- **归 HotDesk 管的容器在运行期间离不开它。** 这些容器里的进程每次申请显存、开始用卡都要问它一声；它不在，这些调用会直接失败，
  `docker exec` 进这些容器也会被拒绝（提示连不上 seccomp agent）。所以：**先停掉归它管的容器，再停 HotDesk**；要升级就重启其中某一个进程，不要整个停掉。
- **三个进程里任何一个单独挂掉都不出事**（都测过 `kill -9`）：daemon 挂了，等着的调用由 keeper 保管，新 daemon 接着排；
  keeper 挂了，daemon 手里有一份句柄，交还给新 keeper；viewer 挂了，新 viewer 约 2 秒内把各容器里的视图重新放好。`up` 会自动把挂掉的拉起来。
- **整个 HotDesk 停掉再起来**：容器不用重启，新的 `docker exec` 照常用卡；但停着的那段时间里正在算的任务会在下一次申请显存时出错，
  一直在容器里跑着的进程（比如常驻的 agent）之后发的命令也用不了卡，需要重启那个进程。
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
```

| 状态 | 意思 |
|---|---|
| `in use` | 这个任务在这张卡上 |
| `free` | 没人用 |
| `outside` | 不归 HotDesk 管的进程在用这张卡，HotDesk 不会把它分给别人 |
| `lent` | 这个任务占着卡但很久没动静，卡已经借给了别的任务 |
| `held` | 卡借出去之后它又要用，而借用的任务还没走：它被按住，对方走了自动继续 |
| `shared` | 两个任务确实在共用这张卡（多卡任务互相等时由 HotDesk 放行的） |
| `waiting:` | 在门口等的任务、等哪张卡、等了多久 |

方括号里是容器 ID 的前 12 位，后面是这条命令。加 `--json` 得到完整内容。

## 升级

一次重启一个进程，不要整个停掉。`daemon` 可以随时重启（杀掉它，`up` 会自动拉起新的）；
`keeper`、`viewer` 被杀后也会被拉起并恢复，但尽量挑没有任务在初始化的时候。
换了代码之后，依次结束 `daemon`、`viewer`、`keeper` 这三个进程（比如 `sudo pkill -f 'hotdesk daemon'`），每结束一个，等 `up` 打印出它 `is up` 再下一个；它们会用新代码起来。

## 卸载

1. 停掉（或者去掉那个参数后重起）所有归它管的容器。
2. 停 HotDesk：方式一 `docker stop -t 30 hotdesk && docker rm hotdesk`；方式二 `Ctrl-C` 或 `sudo systemctl disable --now hotdesk`。
3. `sudo rm -rf /run/hotdesk`。服务器上没有别的东西留下。
