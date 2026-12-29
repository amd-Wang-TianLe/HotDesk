#!/usr/bin/env python3
"""The older lending rule once with the real default threshold (10 minutes): a job that holds its card
and does nothing for 10 minutes has the card lent to a waiting job, whoever that is. Takes about 12 minutes. (The
other rule, 30 seconds for a job that fits, is switched off here: that one is s17_lend.)"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import Bench  # noqa: E402

b = Bench("s06_long", "长期占卡：按真实的 10 分钟门槛跑一次")
b.gate_start("--no-spread", "--lend-after-s", "0")        # default threshold of the older rule: 600 s
c1, c2 = b.container("l1"), b.container("l2")
b.referee_start()
H = b.add("H10", "py", c1, iters=b.iters_for("py", 2.0), device=0, extra=["--hold", "690"])
W = b.add("W10", "hip", c2, seconds=5.0, device=0, at=330.0)
b.run(jobs=[H, W], timeout=900)
b.check_results([H, W])
b.referee_stop()
b.check_exclusive(expect_overlap=(("H10", "W10"),))
ev = b.events_list()
lend = [e for e in ev if e["ev"] == "lend"]
fu = (W.result or {}).get("first_use_s", 0)
b.check("占着卡 10 分钟没动静的小任务：卡借给在等的任务（门槛是默认的 600 秒）", len(lend) == 1 and 600 <= lend[0]["idle_s"] < 606,
        f"原主人没动静 {lend[0]['idle_s']} 秒时借出" if lend else "没有借出")
b.check("在等的任务是第 330 秒来的：它只等到原主人满 10 分钟没动静为止", 265 < fu < 290, f"等了 {fu:.1f} 秒")
b.check("原主人全程没被按住，正常结束", H.rc == 0 and not [e for e in ev if e["ev"] == "paused"])
errs = [e for e in ev if e["ev"] in ("error", "view_failed", "pause_failed")]
b.check("整个过程门卫没有报过内部错误", not errs, str(errs[:2]) if errs else "")
b.notes["lend"] = lend
b.cleanup()
b.gate_stop()
sys.exit(b.finish())
