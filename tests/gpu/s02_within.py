#!/usr/bin/env python3
"""Scenario "inside one container": several agents in ONE container use the same card at the
same moment - as parallel `docker exec`, as commands issued in parallel by stand-ins for Claude
Code (two processes, one with five parallel commands like sub-agents), Codex and Gemini CLI,
and by a home-made workflow program before and after it is registered.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import KINDS, Bench, same_speed, serial, timeline  # noqa: E402

b = Bench("s02_within", "容器之内：一个容器里多个 agent 并行用同一张卡")
b.gate_start("--no-spread")          # about queueing on one card: keep the cards' real numbers
c = b.container("w1")
b.referee_start()
K = list(KINDS)

# A. five `docker exec` at the same moment, five kinds, one container
a = [b.add(f"E{i}", k, c, seconds=3.0) for i, k in enumerate(K)]
b.run(jobs=a)
print(timeline(b, a))
b.check_results(a)
serial(b, a, "A. 同一个容器里 5 条 docker exec 同时用第 0 张卡：一个接一个算")
same_speed(b, a)

# B. two Claude Code processes in the container; the first issues five commands in parallel
#    (like parallel sub-agents), the second two more
c1 = b.harness(c, "claude", "claude", [{"label": f"C{i}", "kind": k, "seconds": 3.0} for i, k in enumerate(K)], tag="claude-1")
c2 = b.harness(c, "claude", "claude", [{"label": "D0", "kind": "py", "seconds": 3.0}, {"label": "D1", "kind": "hip", "seconds": 3.0}],
               at=0.5, tag="claude-2")
b.run()
print(timeline(b, c1 + c2))
b.check_results([j for j in b.jobs if j.label.startswith(("C", "D", "claude"))])
serial(b, c1 + c2, "B. 两个 Claude Code 进程共 7 条并行命令（其中 5 条来自同一个进程，像并行子 agent）：一个接一个算")
same_speed(b, c1 + c2)

# C. Codex and Gemini CLI side by side
x = b.harness(c, "codex", "codex", [{"label": "X0", "kind": "py", "seconds": 3.0}, {"label": "X1", "kind": "asm", "seconds": 3.0}], tag="codex")
g = b.harness(c, "gemini", "gemini", [{"label": "G0", "kind": "pyc", "seconds": 3.0}, {"label": "G1", "kind": "bin", "seconds": 3.0}], tag="gemini")
b.run()
print(timeline(b, x + g))
b.check_results([j for j in b.jobs if j.label.startswith(("X", "G", "codex", "gemini"))])
serial(b, x + g, "C. Codex 和 Gemini 各发 2 条并行命令：一个接一个算")

# D1. a home-made workflow program HotDesk does not know: its commands count as one job
u = b.harness(c, "my_workflow.py", "plain", [{"label": "U0", "kind": "hip", "seconds": 3.0}, {"label": "U1", "kind": "py", "seconds": 3.0}], tag="unknown")
b.run()
print(timeline(b, u))
b.check_results(u)
su = [b.span(j) for j in u if b.span(j)]
b.check("D1. 没登记的自写 workflow 程序：它发的两条命令被当成同一个任务，同时在算（符合预期，不是故障）",
        len(su) == 2 and max(s[0] for s in su) < min(s[1] for s in su))
b.referee_stop()
b.check_exclusive(expect_overlap=(("U0", "U1"),))

# D2. the same program after one line of configuration
b.gate_start("--no-spread", "--harness", r"my_workflow\.py$")
b.referee_start()
r = b.harness(c, "my_workflow.py", "plain", [{"label": "R0", "kind": "hip", "seconds": 3.0}, {"label": "R1", "kind": "py", "seconds": 3.0}], tag="registered")
b.run()
print(timeline(b, r))
b.check_results(r)
serial(b, r, "D2. 在门卫配置里登记它的名字之后（workflow 本身没改）：两条命令一个接一个算")
b.referee_stop()
b.check_exclusive()
b.notes["parts"] = {name: [{"label": j.label, "kind": j.kind, "t_start": j.result["t_start"], "t_gpu0": j.result["t_gpu0"],
                           "first_use_s": j.result["first_use_s"], "t_loop0": j.result["t_loop0"], "loop_s": j.result["loop_s"],
                           "p50_ms": j.result["iter_ms"]["p50"]} for j in js if j.result]
                    for name, js in (("exec", a), ("claude", c1 + c2), ("codex_gemini", x + g), ("unknown", u), ("registered", r))}
b.cleanup()
b.gate_stop()
sys.exit(b.finish())
