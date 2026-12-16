# 支持别的设备

[← 回到 README](../../README.zh-CN.md)

和设备有关的东西都在 `hotdesk/devices/` 的一个文件里（现在只有 `amd_kfd.py`）：设备节点是哪个、哪个调用意味着“要开始算了”、
怎么从调用参数里读出是哪张卡、怎么从外面看一个进程在一张卡上占着什么、哪些状态文件随负载变化。
NVIDIA（`/dev/nvidia*`）和 AMD NPU（`/dev/accel/accel*`）需要各写一份；目前没有写也没有测。
