#!/usr/bin/env python3
"""Draw the two README charts about what sharing one machine buys, in both languages, and rewrite
the few lines around them and the page docs/benefit.md - all from docs/data/sharing.json (numbers
from real use, see that file's "what").

    python3 tools/make_sharing_chart.py   ->  docs/img/agent-time.svg, docs/img/sharing.svg (+ .zh-CN.svg),
                                              the block between the sharing markers in README.md / README.zh-CN.md,
                                              docs/benefit.md, docs/zh-CN/benefit.md

agent-time: one agent with a server to itself - where its working time goes (one bar) and what
the eight cards of that server do meanwhile (one bar). sharing: four panels against the number of
agents sharing one machine (1 = a machine each): cards with a job on them and GPU utilization, the
working time an agent loses waiting for a card, how long a GPU job waits, GPU jobs done per hour.
Points beyond the number of real agents come from records used a second time: hollow, dashed.
Colours follow the reader's light / dark setting; every value is printed, nothing depends on colour.
"""
import html
import json
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
D = json.load(open(os.path.join(ROOT, "docs", "data", "sharing.json"), encoding="utf-8"))
ROWS, A, TM, AL, ADV, EX = D["rows"], D["all"], D["time"], D["alone"], D["advice"], D["example"]
K = sum(1 for r in ROWS if not r["repeated"])             # the agents that really were there
N = len(ROWS)
PERIOD = f'{D["year"]}-{D["from"][:5]} / {D["to"][:5]}'
MPH, AP = AL["minutes_per_hour"], AL["pct"]
HELD1, COMP1 = AL["cards_held_pct"]["mean"], AL["cards_computing_pct"]["mean"]
OK0, OK1, FULL = ADV["comfortable"][0], ADV["comfortable"][1], ADV["full"]
row = {r["n"]: r for r in ROWS}
T = {
    "en": dict(
        t1="One agent with an 8-card server to itself",
        s1=f"real use, {PERIOD}: {K} agents, each optimising the inference kernels of one large model ({A['jobs']:,} GPU jobs in {D['hours']:.0f} hours); the average of the {K}",
        bar1="Where its working time goes",
        bar1_sub=f"of every hour of work: {MPH['thinking']} min the model thinks, {MPH['other_commands']} min commands that need no card run, {MPH['on_cards']} min a job of it is on a card",
        parts=("the model thinking and writing", "commands that need no card: compiling, building, editing", "a job on a card"),
        need="only this needs a card",
        bar2="What the 8 cards of its server do meanwhile",
        bar2_sub="share of the time, all 8 cards",
        cards=("GPU utilization: the card is computing", "a job is on the card, not computing (loading, copying)", "idle"),
        t2="Several agents sharing one 8-card server",
        s2=f"1-{K}: the {K} real agents, every choice of that many replayed through HotDesk's rules (the line is the mean).  {K + 1}-{N} (hollow): their records used a second time",
        p1="Cards with a job on them, and GPU utilization", p1_sub="share of the time, all 8 cards", held="a job on the card", comp="GPU utilization",
        note="A job is on the card: from the moment a job first puts something on the card until it exits - nobody else can use the card meanwhile. "
             "GPU utilization: the part of that time in which the card really runs kernels (the rest is loading, copying, CPU work between kernels).",
        p2="Working time an agent loses waiting for a card", p2_sub="waiting ÷ (working + waiting)",
        advise=f"advised: {OK0}-{OK1}", full="full", crowded="too many",
        x="agents sharing the machine  (1 = a machine each)",
        cap=f"All {K} together, measured: a job on the cards {A['cards_held_pct']:.0f} % of the time, the agents lost {A['time_lost_pct']:.1f} % of their working time.",
        aria1="Two bars: an agent alone spends {a:.0f} percent of its working time thinking, {b:.0f} percent in commands that need no card and {c:.0f} percent with a job on a card; "
              "the cards of its server compute {d:.0f} percent of the time and are idle {e:.0f} percent",
        aria2="Two line charts against the number of agents sharing one machine, 1 to {n}: cards with a job on them {a:.0f} to {b:.0f} percent, "
              "working time lost {c:.1f} to {d:.1f} percent; advised {o}-{p} agents"),
    "zh-CN": dict(
        t1="一个 agent 独占一台 8 卡服务器时",
        s1=f"真实使用，{PERIOD}：{K} 个 agent，各优化一个大模型的推理 kernel（{D['hours']:.0f} 小时里 {A['jobs']:,} 个用卡的任务）；下面是这 {K} 个的平均",
        bar1="它的时间花在哪",
        bar1_sub=f"每干 1 小时活：模型在想 {MPH['thinking']} 分钟，跑不用卡的命令 {MPH['other_commands']} 分钟，任务在卡上 {MPH['on_cards']} 分钟",
        parts=("模型在想、在写", "跑不用卡的命令：编译、构建、改文件", "任务在卡上"),
        need="只有这一段需要显卡",
        bar2="这时它那台服务器的 8 张显卡在干什么",
        bar2_sub="占全部时间的比例，8 张卡平均",
        cards=("GPU 利用率：显卡在算", "卡上有任务但没在算（加载、拷数据）", "空着"),
        t2="几个 agent 共用一台 8 卡服务器",
        s2=f"1–{K}：真实的 {K} 个 agent，取这么多个的每一种组合按 HotDesk 的规则重放（线是平均）。{K + 1}–{N}（空心点）：把它们的记录再用一遍推算的",
        p1="卡上有任务的时间（别人用不了），和 GPU 利用率（显卡在算）", p1_sub="占全部时间的比例，8 张卡平均", held="卡上有任务", comp="GPU 利用率",
        note="卡上有任务：从任务第一次把东西放上卡到它退出，这段时间别人用不了这张卡。GPU 利用率：其中显卡真的在跑 kernel 的时间（其余是加载、拷数据、两次 kernel 之间的 CPU 活）。",
        p2="agent 因为等卡多花的时间", p2_sub="等卡 ÷（干活 + 等卡）",
        advise=f"建议：{OK0}–{OK1} 个", full="满了", crowded="太挤",
        x="共用这台机器的 agent 数（1 = 每个 agent 独占一台）",
        cap=f"{K} 个一起用时的实测：卡上有任务的时间占 {A['cards_held_pct']:.0f}%，agent 多花了 {A['time_lost_pct']:.1f}% 的时间。",
        aria1="两条分段条：agent 独占一台服务器时，干活时间里 {a:.0f}% 在思考、{b:.0f}% 在跑不用卡的命令、{c:.0f}% 任务在卡上；它那台服务器的显卡 {d:.0f}% 的时间在算、{e:.0f}% 的时间空着",
        aria2="两张折线图，横轴是共用一台机器的 agent 数（1 到 {n}）：卡上有任务的时间从 {a:.0f}% 到 {b:.0f}%，agent 多花的时间从 {c:.1f}% 到 {d:.1f}%；建议 {o}–{p} 个"),
}
# the first three slots of the palette the other README picture uses (validated as neighbours on both backgrounds;
# two of them are light on white, so every value is printed next to its mark)
CSS = """
:root{--bg:#ffffff;--ink:#1f2328;--muted:#59636e;--line:#d1d9e0;--grid:#e6eaef;--idle:#d8dee4;--s1:#257de0;--s2:#f47230;--s3:#00b894}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--ink:#f0f6fc;--muted:#9198a1;--line:#3d444d;--grid:#262c36;--idle:#30363d;--s1:#338ced;--s2:#e76624;--s3:#00a888}}
text{font-family:-apple-system,"Segoe UI","Noto Sans","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;fill:var(--ink);font-size:13px}
.h{font-weight:650;font-size:16px}.p{font-weight:650;font-size:14px}.s{fill:var(--muted);font-size:12.5px}.v{font-weight:650;font-size:13px}.m{fill:var(--muted);font-size:11.5px}
.outer{fill:var(--bg);stroke:var(--line);stroke-width:1.5}.grid{stroke:var(--grid);stroke-width:1}.axis{stroke:var(--line);stroke-width:1.2}
.ln{fill:none;stroke-width:2;stroke-linejoin:round}.dash{stroke-dasharray:5 4}.dot{stroke:var(--bg);stroke-width:2}.hollow{fill:var(--bg);stroke-width:2}
.c1{fill:var(--s1)}.c2{fill:var(--s2)}.c3{fill:var(--s3)}.c3l{fill:var(--s3);opacity:.38}.idle{fill:var(--idle)}.l1{stroke:var(--s1)}.l2{stroke:var(--s2)}
.note{stroke:var(--muted);stroke-width:1.2;fill:none}.zone{fill:var(--s3);opacity:.15}.zt{font-weight:650;font-size:12.5px}
.lim{stroke:var(--muted);stroke-width:1;stroke-dasharray:3 4}
"""


def esc(s):
    return html.escape(s, quote=False)


def tw(text, size=12.5):
    return sum(size * (1.0 if ord(c) > 0x2E7F else 0.56) for c in text)


def wrap(text, width, size):
    cjk = tw(text, size) / max(1, len(text)) > size * 0.8
    lines, cur = [], ""
    for tok in (list(text) if cjk else text.split(" ")):
        sep = "" if cjk or not cur else " "
        if cur and tw(cur + sep + tok, size) > width:
            lines.append(cur)
            cur = tok
        else:
            cur += sep + tok
    return lines + ([cur] if cur else [])


def bar(o, x0, y0, w, title, sub, parts, bracket=None):
    """One bar for a whole (100 %): its parts next to each other with a gap in the background colour; under it a
    swatch, the name and the value of each part. parts: (css class, name, percent). bracket: (index, text)."""
    o.append(f'<text class="p" x="{x0}" y="{y0}">{esc(title)}</text>')
    o.append(f'<text class="s" x="{x0}" y="{y0 + 18}">{esc(sub)}</text>')
    y, h, x = y0 + (46 if bracket else 32), 26, x0
    usable = w - 2 * (len(parts) - 1)
    pos = []
    for cls, _name, pct in parts:
        ww = usable * pct / 100.0
        o.append(f'<rect class="{cls}" x="{x:.1f}" y="{y}" width="{ww:.1f}" height="{h}" rx="4"/>')
        pos.append((x, ww))
        x += ww + 2
    if bracket:
        sx, sw = pos[bracket[0]]
        o.append(f'<path class="note" d="M{sx:.1f},{y - 5} v-6 h{sw:.1f} v6"/>')
        o.append(f'<text class="v" x="{sx + sw / 2:.1f}" y="{y - 17}" text-anchor="middle">{esc(bracket[1])}</text>')
    items = [(cls, name, f"{pct:.0f}%") for cls, name, pct in parts]
    widths = [16 + tw(n, 13) + 8 + tw(v, 13) for _c, n, v in items]
    space = (w - sum(widths)) / (len(items) - 1)
    lx = x0
    for i, (cls, name, val) in enumerate(items):
        o.append(f'<rect class="{cls}" x="{lx:.1f}" y="{y + h + 13}" width="11" height="11" rx="2"/>')
        o.append(f'<text x="{lx + 16:.1f}" y="{y + h + 23}">{esc(name)}  <tspan class="v">{val}</tspan></text>')
        lx += widths[i] + space
    return y + h + 30


def frame(o, W, H, aria):
    o[0] = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{esc(aria)}">'
    o[2] = f'<rect class="outer" x="8" y="8" width="{W - 16}" height="{H - 16}" rx="14"/>'
    o.append("</svg>")
    return "\n".join(o) + "\n"


def draw_time(lang):
    t = T[lang]
    W = 1040
    o = ["", f"<style>{CSS}</style>", "", f'<text class="h" x="28" y="40">{esc(t["t1"])}</text>']
    y = 62
    for ln in wrap(t["s1"], W - 64, 12.5):
        o.append(f'<text class="s" x="28" y="{y}">{esc(ln)}</text>')
        y += 18
    y = bar(o, 28, y + 24, W - 56, t["bar1"], t["bar1_sub"],
            (("c1", t["parts"][0], AP["thinking"]), ("c2", t["parts"][1], AP["other_commands"]), ("c3", t["parts"][2], AP["on_cards"])), bracket=(2, t["need"]))
    y = bar(o, 28, y + 34, W - 56, t["bar2"], t["bar2_sub"],
            (("c3", t["cards"][0], COMP1), ("c3l", t["cards"][1], HELD1 - COMP1), ("idle", t["cards"][2], 100 - HELD1)))
    aria = t["aria1"].format(a=AP["thinking"], b=AP["other_commands"], c=AP["on_cards"], d=COMP1, e=100 - HELD1)
    name = "agent-time.svg" if lang == "en" else f"agent-time.{lang}.svg"
    with open(os.path.join(ROOT, "docs", "img", name), "w", encoding="utf-8") as f:
        f.write(frame(o, W, y + 14, aria))
    return name


def nice_top(v, steps=(1, 2, 2.5, 4, 5, 8, 10)):
    """A round axis end above v."""
    p = 1.0
    while p * 10 <= v:
        p *= 10
    while p > v:
        p /= 10
    for m in steps:
        if m * p >= v:
            return m * p
    return 10 * p


def panel(o, x0, y0, w, h, series, ymax, title, sub, fmt, t, legend=None, zone=False, limits=(), tick=None):
    tick = tick or fmt
    o.append(f'<text class="p" x="{x0 - 44}" y="{y0 - 34}">{esc(title)}</text>')
    o.append(f'<text class="s" x="{x0 - 44}" y="{y0 - 16}">{esc(sub)}</text>')
    xs = [x0 + 30 + (w - 60) * i / max(1, N - 1) for i in range(N)]
    ys = lambda v: y0 + h - h * min(v, ymax) / ymax
    if legend:                                            # two lines in one panel: say which is which, next to the title
        lx = x0 + w
        for cls, name in reversed(legend):
            lx -= tw(name, 12.5)
            o.append(f'<text class="s" x="{lx:.1f}" y="{y0 - 16}">{esc(name)}</text>')
            lx -= 14
            o.append(f'<circle class="{cls}" cx="{lx + 5:.1f}" cy="{y0 - 20}" r="4.5"/>')
            lx -= 16
    if zone:                                              # the advised number of agents: a light band behind everything
        half = (xs[1] - xs[0]) / 2
        zx0, zx1 = xs[OK0 - 1] - half * 0.8, xs[OK1 - 1] + half * 0.8
        o.append(f'<rect class="zone" x="{zx0:.1f}" y="{y0}" width="{zx1 - zx0:.1f}" height="{h}" rx="4"/>')
        o.append(f'<text class="zt" x="{(zx0 + zx1) / 2:.1f}" y="{y0 + 16}" text-anchor="middle">{esc(t["advise"])}</text>')
    for i in range(5):                                    # a recessive grid, five steps
        v = ymax * i / 4
        y = y0 + h - h * i / 4
        o.append(f'<line class="{"axis" if i == 0 else "grid"}" x1="{x0}" y1="{y:.1f}" x2="{x0 + w}" y2="{y:.1f}"/>')
        o.append(f'<text class="s" x="{x0 - 8}" y="{y + 4:.1f}" text-anchor="end">{tick(v)}</text>')
    for v, name in limits:                                # where the machine is full / too crowded
        if v < ymax:
            o.append(f'<line class="lim" x1="{x0}" y1="{ys(v):.1f}" x2="{x0 + w}" y2="{ys(v):.1f}"/>')
            o.append(f'<text class="m" x="{x0 + w - 4}" y="{ys(v) - 4:.1f}" text-anchor="end">{esc(name)}</text>')
    for key, cls, lcls, above in series:
        pts = [(xs[i], ys(r[key]["mean"])) for i, r in enumerate(ROWS)]
        o.append(f'<path class="ln {lcls}" d="M' + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts[:K]) + '"/>')
        if N > K:
            o.append(f'<path class="ln dash {lcls}" d="M' + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts[K - 1:]) + '"/>')
        for i, (x, y) in enumerate(pts):
            if ROWS[i]["repeated"]:
                o.append(f'<circle class="hollow {lcls}" cx="{x:.1f}" cy="{y:.1f}" r="4.5"/>')
            else:
                o.append(f'<circle class="dot {cls}" cx="{x:.1f}" cy="{y:.1f}" r="5"/>')
            lab = fmt(ROWS[i][key]["mean"])
            if above:
                o.append(f'<text class="v" x="{x:.1f}" y="{y - 11:.1f}" text-anchor="middle">{lab}</text>')
            else:                                         # the lower line: its values to the lower right of the points, clear of the axis
                o.append(f'<text class="v" x="{x + 8:.1f}" y="{y + 15:.1f}">{lab}</text>')
    for i, x in enumerate(xs):
        o.append(f'<text x="{x:.1f}" y="{y0 + h + 20}" text-anchor="middle">{ROWS[i]["n"]}</text>')
    o.append(f'<text class="s" x="{x0 + w / 2:.0f}" y="{y0 + h + 38}" text-anchor="middle">{esc(t["x"])}</text>')


def draw_sharing(lang):
    t = T[lang]
    pct0 = lambda v: f"{v:.0f}%"
    pct1 = lambda v: (f"{v:.0f}%" if v >= 9.95 else f"{v:.1f}%") if v else "0%"
    W = 1040
    o = ["", f"<style>{CSS}</style>", "", f'<text class="h" x="28" y="40">{esc(t["t2"])}</text>']
    y = 62
    for ln in wrap(t["s2"], W - 64, 12.5):
        o.append(f'<text class="s" x="28" y="{y}">{esc(ln)}</text>')
        y += 18
    h, w = 170, 404
    y1 = y + 50
    top = 1.12 * max(r["cards_held_pct"]["mean"] for r in ROWS)
    panel(o, 92, y1, w, h, (("cards_held_pct", "c1", "l1", True), ("cards_computing_pct", "c2", "l2", False)),
          next(v for v in (20.0, 40.0, 60.0, 80.0, 100.0) if v >= min(top, 100.0)), t["p1"], t["p1_sub"], pct0, t, legend=(("c1", t["held"]), ("c2", t["comp"])))
    ymax = nice_top(max(10.5, 1.1 * max(r["time_lost_pct"]["mean"] for r in ROWS)), steps=(1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8, 10))
    panel(o, 600, y1, w, h, (("time_lost_pct", "c1", "l1", True),), ymax, t["p2"], t["p2_sub"], pct1, t, zone=True, limits=((5.0, t["full"]), (10.0, t["crowded"])),
          tick=pct0 if ymax % 4 == 0 else pct1)
    yc = y1 + h + 66
    for ln in wrap(t["note"], W - 64, 12.5):                # what the two lines of the left panel mean
        o.append(f'<text class="s" x="28" y="{yc}">{esc(ln)}</text>')
        yc += 18
    yc += 6
    for ln in wrap(t["cap"], W - 64, 12.5):
        o.append(f'<text class="s" x="28" y="{yc}">{esc(ln)}</text>')
        yc += 18
    first, last = ROWS[0], ROWS[-1]
    aria = t["aria2"].format(n=N, a=first["cards_held_pct"]["mean"], b=last["cards_held_pct"]["mean"], c=first["time_lost_pct"]["mean"], d=last["time_lost_pct"]["mean"], o=OK0, p=OK1)
    name = "sharing.svg" if lang == "en" else f"sharing.{lang}.svg"
    with open(os.path.join(ROOT, "docs", "img", name), "w", encoding="utf-8") as f:
        f.write(frame(o, W, yc + 2, aria))
    return name


def block(lang):
    """The few lines around the two charts in the README: what was measured, and what to do with it."""
    en = lang == "en"
    lo, hi, f5 = row[OK0], row[OK1], row[FULL]
    worst = max(t["cards_held_alone_pct"] for t in D["tasks"])
    if en:
        return "\n".join([
            f"**Why share.** An agent that has an 8-card server to itself needs a card for {AP['on_cards']:.0f} % of its working time; the cards of its server are idle {100 - HELD1:.0f} % of the time.",
            "",
            "![One agent with a server to itself: where its working time goes, and what the cards do meanwhile](docs/img/agent-time.svg)",
            "",
            f"**What sharing changes.** Measured in real use ({PERIOD}): {K} agents shared one server through HotDesk for {D['hours']:.0f} hours and ran {A['jobs']:,} GPU jobs.",
            "",
            "![Several agents sharing one server: cards in use, and the working time an agent loses waiting for a card](docs/img/sharing.svg)",
            "",
            f"**Advice: {OK0} to {OK1} agents on one 8-card server.**",
            "",
            f"- {OK0}-{OK1} agents: a job is on the cards {lo['cards_held_pct']['mean']:.0f}-{hi['cards_held_pct']['mean']:.0f} % of the time (alone: {HELD1:.0f} %), and an agent loses "
            f"{lo['time_lost_pct']['mean']:.0f}-{hi['time_lost_pct']['mean']:.0f} % of its working time waiting for a card.",
            f"- {FULL} is the limit ({f5['time_lost_pct']['mean']:.0f} % lost, the busiest agent {f5['worst_session_time_lost_pct']['mean']:.0f} %); from {ADV['too_many_from']} on, add a server.",
            f"- Mix light and heavy agents (alone, the heaviest one here keeps {worst:.0f} % of a server busy); watch `hotdesk load` - under 5 % of the agents' time spent waiting there is room,",
            "  over 10 % move one out; take numbers that must be exact on a machine that is not shared at that moment.",
            "",
            "Per agent, and how this was measured: [What sharing buys](docs/benefit.md)."])
    return "\n".join([
        f"**为什么要共用。** agent 独占一台 8 卡服务器时，它只有 {AP['on_cards']:.0f}% 的干活时间需要显卡；那台服务器的显卡 {100 - HELD1:.0f}% 的时间空着。",
        "",
        "![一个 agent 独占一台服务器：它的时间花在哪，显卡这时在干什么](docs/img/agent-time.zh-CN.svg)",
        "",
        f"**共用以后。** 真实使用里量的（{PERIOD}）：{K} 个 agent 经 HotDesk 共用一台服务器 {D['hours']:.0f} 小时，跑了 {A['jobs']:,} 个用卡的任务。",
        "",
        "![几个 agent 共用一台服务器：显卡用了多少、agent 因为等卡多花多少时间](docs/img/sharing.zh-CN.svg)",
        "",
        f"**建议：一台 8 卡服务器放 {OK0}–{OK1} 个 agent。**",
        "",
        f"- {OK0}–{OK1} 个：卡上有任务的时间占 {lo['cards_held_pct']['mean']:.0f}%–{hi['cards_held_pct']['mean']:.0f}%（独占时 {HELD1:.0f}%），agent 因为等卡只多花 "
        f"{lo['time_lost_pct']['mean']:.0f}%–{hi['time_lost_pct']['mean']:.0f}% 的时间。",
        f"- {FULL} 个是上限（多花约 {f5['time_lost_pct']['mean']:.0f}%，最忙的那个约 {f5['worst_session_time_lost_pct']['mean']:.0f}%）；{ADV['too_many_from']} 个起就该加机器。",
        f"- 怎么用：轻的重的搭着放（这里最重的一个 agent 独占时就占着 {worst:.0f}% 的机器）；用 `hotdesk load` 看 agent 等卡占的时间——5% 以下可以再加，超过 10% 挪走一个；",
        "  要计时的正式测量放到当时没有共用的机器上。",
        "",
        "各 agent 的数、怎么量的：[共用换来什么](docs/zh-CN/benefit.md)。"])


def rewrite(readme, lang):
    path = os.path.join(ROOT, readme)
    s = open(path, encoding="utf-8").read()
    a, b = "<!-- sharing:begin (written by tools/make_sharing_chart.py) -->", "<!-- sharing:end -->"
    if a not in s:
        return False
    i, j = s.index(a) + len(a), s.index(b)
    open(path, "w", encoding="utf-8").write(s[:i] + "\n" + block(lang) + "\n" + s[j:])
    return True


def page(lang):
    """docs/benefit.md (docs/zh-CN/benefit.md): the same numbers in full - per agent, how they were measured, what they do not say."""
    en = lang == "en"
    xs, TS = EX["share_of_busy_pct"], D["tasks"]

    def m(d, n=0, u=""):                                  # mean (lowest-highest); one choice only: the value
        if d["min"] == d["max"]:
            return f"{d['mean']:.{n}f}{u}"
        return f"{d['mean']:.{n}f}{u} ({d['min']:.{n}f}-{d['max']:.{n}f})" if en else f"{d['mean']:.{n}f}{u}（{d['min']:.{n}f}-{d['max']:.{n}f}）"
    cards = lambda t: ", ".join(f"{v} x {k}" for k, v in t["jobs_by_cards"].items()) if en else "，".join(f"{k} 卡 {v} 个" for k, v in t["jobs_by_cards"].items())
    alone_h = lambda t: t["working_h"] - t["waited_h"]
    L = []
    if en:
        L += ["# What sharing one machine buys", "", "[← back to the README](../README.md)", "",
              f"Numbers from real use, {PERIOD}: one server with {D['machine']}, {D['hours']:.0f} hours, {K} agents sharing it through one HotDesk. An agent here is one optimisation",
              "task - the inference kernels of one large model - run by one coding agent that works on several lines in parallel and starts sub-agents",
              f"({A['agent_sessions']} sessions and {A['sub_agents']} sub-agents over the two days, about {A['agents_working_on_average']:.0f} at work at any moment). Together they ran {A['jobs']:,} GPU jobs",
              f"({A['card_hours']:.0f} card-hours); another {A['starts_without_a_card']:,} programs initialised the GPU runtime without ever using a card (compile steps and checks",
              "that only load the GPU libraries). The charts in the README and this page are written by `tools/make_sharing_chart.py` from `docs/data/sharing.json`.", "",
              "## One agent with a server to itself", "",
              "Working time = the time the model generates plus the time commands run (waiting for a person or for a measurement on another machine is left out);",
              "the waiting for cards that sharing brought is taken out, as it would not be there.", "",
              "| | share of the working time | of every hour |", "|---|---|---|",
              f"| the model thinking and writing | {AP['thinking']:.0f} % ({AL['thinking_pct_by_agent']['min']}-{AL['thinking_pct_by_agent']['max']} % by agent) | {MPH['thinking']} min |",
              f"| commands that need no card (compiling, building, editing, moving files, looking at results) | {AP['other_commands']:.0f} % | {MPH['other_commands']} min |",
              f"| a job of the agent on a card | {AP['on_cards']:.0f} % ({AL['on_cards_pct_by_agent']['min']}-{AL['on_cards_pct_by_agent']['max']} % by agent) | {MPH['on_cards']} min |", "",
              f"While a job is on a card, GPU utilization is {A['computing_pct_of_held']:.0f} % (the rest of the time: loading, copying, the program's own CPU work between kernels) - {AL['computing_pct_of_working']:.0f} % of the",
              f"agent's working time. With a server to itself, a job is on its cards {HELD1:.0f} % of the time ({AL['cards_held_pct']['min']:.0f}-{AL['cards_held_pct']['max']:.0f} % by agent) and GPU utilization is {COMP1:.0f} %.",
              "The second row is what is left of the commands' time after the time on cards; it also holds the seconds a GPU job loads before it takes its card.", "",
              "| agent | thinking | commands | of which its jobs on cards | jobs on cards ÷ working time | alone: a job on the cards | GPU utilization while a job is on the card |", "|---|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['thinking_h']:.0f} h | {t['commands_h'] - t['waited_h']:.0f} h | {t['jobs_on_cards_h']:.1f} h | {100 * t['jobs_on_cards_h'] / alone_h(t):.0f} % | {t['cards_held_alone_pct']:.0f} % | {t['computing_pct_of_held']:.0f} % |" for t in TS]
        L += ["",
              f"**One agent in detail** (agent {EX['task']}, {EX['hours']:.1f} hours while it shared the machine, {EX['lines']} lines of work). Its lines run every command through one wrapper that says",
              f"whether the command needs a card and keeps a record per run, so compiling can be told apart: {EX['runs']:,} runs, {EX['runs_without_a_card']} of them without a card",
              f"(compiling kernels and CPU-only checks, {EX['without_a_card_mean_s']:.0f} s on average) and {EX['runs_with_cards']} with cards.", "",
              "| | hours | share of the working time |", "|---|---|---|",
              f"| the model thinking and writing | {EX['model_h']:.1f} | {xs['thinking']:.0f} % |",
              f"| commands without a card: compiling, CPU-only checks | {EX['without_a_card_h']:.1f} | {xs['commands_without_a_card']:.0f} % |",
              f"| jobs on cards | {EX['on_cards_h']:.1f} | {xs['on_cards']:.0f} % |",
              f"| the same commands before and after the card (loading, writing results) | {EX['loading_before_and_after_h']:.1f} | {xs['loading_around_the_card']:.0f} % |",
              f"| waiting for a card (it shared the machine with four others) | {EX['waiting_for_cards_h']:.1f} | {xs['waiting_for_cards']:.0f} % |",
              f"| other commands (editing, moving files, looking at results) | {EX['other_commands_h']:.1f} | {xs['other_commands']:.0f} % |", "",
              "How this was measured: the model's time is the time from each request to the end of its answer, the commands' time from the start of each command to",
              "its result - both from the agents' own session records, summed over everything an agent started. Time on cards and time waiting for a card are",
              "HotDesk's (its event log knows every job, every card and every wait to the millisecond); they are part of the time commands ran.", "",
              "## What the agents ran", "",
              "| agent | GPU jobs | by number of cards | card-hours | a job on its cards (median) | runtime starts that never used a card |",
              "|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['jobs']:,} | {cards(t)} | {t['card_hours']:.0f} | {t['job_on_cards_p50_s']:.0f} s | {t['starts_without_a_card']:,} |" for t in TS]
        L += [f"| all | {A['jobs']:,} | | {A['card_hours']:.0f} | | {A['starts_without_a_card']:,} |", "",
              "\"A job on the card\": from the moment a job first puts something on a card until it exits; nobody else can use the card meanwhile (from HotDesk's own log, exact).",
              "\"GPU utilization\": the share of the time the card really computes - a sampler on the machine read the driver's busy percentage of every card each 5 seconds for the last",
              f"{A['sampled_hours']:.1f} of the {D['hours']:.0f} hours; what a card computed in a period is credited to the agent whose job had the card.", "",
              "## Several agents on one machine", "",
              "| agents | choices | a job on the cards | GPU utilization | a GPU job waits | jobs that wait at all | working time an agent loses | the agent that loses most | GPU jobs per hour |",
              "|---|---|---|---|---|---|---|---|---|"]
        L += [f"| {r['n']}{' ¹' if r['repeated'] else ''} | {r['choices']} | {m(r['cards_held_pct'], 0, ' %')} | {m(r['cards_computing_pct'], 0, ' %')} | {m(r['wait_per_job_s'], 0, ' s')} | {m(r['jobs_that_waited_pct'], 0, ' %')} | "
              f"{m(r['time_lost_pct'], 1, ' %')} | {m(r['worst_session_time_lost_pct'], 1, ' %')} | {r['jobs_per_hour']['mean']:.0f} |" for r in ROWS]
        L += ["",
              f"¹ More agents than there were: all {K}, plus the records of some of them used a second time, moved by half the period.", "",
              f"Measured with all {K}: a job on the cards {A['cards_held_pct']:.0f} % of the time (GPU utilization {A['cards_computing_pct_while_sampled']:.0f} % in the hours the sampler ran), a GPU job waited",
              f"{A['wait_per_job_s']:.0f} s on average, the agents lost {A['time_lost_pct']:.1f} % of their working time.", "",
              f"**What to take from it.** {OK0} to {OK1} agents of this kind on one 8-card server: the cards are used two to three times as much as with a server each, and an agent loses",
              f"{row[OK0]['time_lost_pct']['mean']:.0f}-{row[OK1]['time_lost_pct']['mean']:.0f} % of its time. {FULL} is the limit: {row[FULL]['time_lost_pct']['mean']:.0f} % on average, "
              f"{row[FULL]['worst_session_time_lost_pct']['mean']:.0f} % for the busiest agent. From {ADV['too_many_from']} on the waiting grows faster than the use of the cards.",
              "Which agents share matters as much as how many: an agent that runs ten lines at once keeps a quarter of a machine busy alone, and next to it everybody waits more.",
              "`hotdesk load` shows the share of their time the agents spend waiting - under 5 % there is room, 5 to 10 % the machine is full, over 10 % there are too many",
              "([Running, stopping and upgrading](operations.md)).", "",
              "How the rows are made: `tools/replay_log.py` reads the event log of the HotDesk in service and feeds the recorded jobs of the chosen agents - when each came,",
              "how many cards it took, how long it loaded and ran, the pause before the agent's next job - through the daemon's own rules on a simulated clock.",
              f"Every choice of n agents is replayed three times (once with the pauses as recorded, twice with every pause changed by up to 20 %): {D['replays']} replays.",
              "\"Working time an agent loses\" is the waiting of its jobs divided by its working time plus that waiting.", "",
              "What the rows do not say:", "",
              "- A replay is harsher than what happened: its jobs never give up waiting, and a wait delays everything the agent does next. In the first day and a half the",
              "  machine also ran earlier versions of the rules (jobs waited longer then for other reasons; see [Tests and results](testing.md)).",
              "- One agent alone is not quite without waiting: its own parallel lines wait for each other now and then"
              f" ({ROWS[0]['time_lost_pct']['mean']:.1f} % of its time on average, {ROWS[0]['time_lost_pct']['max']:.1f} % for the busiest).",
              "- The agents are these five: kernel checks on one to four cards that take seconds to minutes, and some 4-card model servers that run for ten minutes.",
              "  With other work the numbers move.",
              "- Cards are exclusive; CPU cores and memory bandwidth are not. Formal timing belongs on a machine that is not shared at that moment",
              "  ([Putting a task under HotDesk](agents.md))."]
    else:
        L += ["# 共用一台机器换来什么", "", "[← 回到 README](../../README.zh-CN.md)", "",
              f"真实使用里量的，{PERIOD}：一台 {D['machine']} 的服务器，{D['hours']:.0f} 小时，{K} 个 agent 经同一个 HotDesk 共用。这里一个 agent 指一个优化任务（一个大模型的推理 kernel），",
              f"由一个 coding agent 来做，它会并行开几条线、起子 agent（两天里一共 {A['agent_sessions']} 个会话加 {A['sub_agents']} 个子 agent，任一时刻大约 {A['agents_working_on_average']:.0f} 个在干活）。",
              f"它们一共跑了 {A['jobs']:,} 个用卡的任务（{A['card_hours']:.0f} 卡时）；另有 {A['starts_without_a_card']:,} 个程序初始化了显卡运行库却始终没用卡（编译步骤，和只是加载了显卡库的检查）。",
              "README 里的两张图和这一页，都由 `tools/make_sharing_chart.py` 从 `docs/data/sharing.json` 生成。", "",
              "## 一个 agent 独占一台服务器", "",
              "干活时间 = 模型在生成的时间 + 命令在跑的时间（等人、等别的机器上的测量这类空等不算）；共用带来的等卡时间已经去掉，独占时没有这一项。", "",
              "| | 占干活时间 | 每 1 小时里 |", "|---|---|---|",
              f"| 模型在想、在写 | {AP['thinking']:.0f}%（各 agent {AL['thinking_pct_by_agent']['min']}–{AL['thinking_pct_by_agent']['max']}%） | {MPH['thinking']} 分钟 |",
              f"| 跑不用卡的命令（编译、构建、改文件、同步文件、看结果） | {AP['other_commands']:.0f}% | {MPH['other_commands']} 分钟 |",
              f"| 它的任务在卡上 | {AP['on_cards']:.0f}%（各 agent {AL['on_cards_pct_by_agent']['min']}–{AL['on_cards_pct_by_agent']['max']}%） | {MPH['on_cards']} 分钟 |", "",
              f"卡上有任务的时候，GPU 利用率是 {A['computing_pct_of_held']:.0f}%（其余时间在加载、拷数据、程序自己在两次 kernel 之间的 CPU 活），相当于 agent 干活时间的 {AL['computing_pct_of_working']:.0f}%。",
              f"独占一台服务器时，卡上有任务的时间占 {HELD1:.0f}%（各 agent {AL['cards_held_pct']['min']:.0f}–{AL['cards_held_pct']['max']:.0f}%），GPU 利用率 {COMP1:.0f}%。",
              "第二行是命令的时间里去掉“在卡上”以后剩下的部分，用卡的任务上卡之前加载的那几秒也在里面。", "",
              "| agent | 思考 | 跑命令 | 其中任务在卡上 | 任务在卡上 ÷ 干活时间 | 独占时卡上有任务的时间 | 卡上有任务时的 GPU 利用率 |", "|---|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['thinking_h']:.0f} 小时 | {t['commands_h'] - t['waited_h']:.0f} 小时 | {t['jobs_on_cards_h']:.1f} 小时 | {100 * t['jobs_on_cards_h'] / alone_h(t):.0f}% | {t['cards_held_alone_pct']:.0f}% | {t['computing_pct_of_held']:.0f}% |" for t in TS]
        L += ["",
              f"**一个 agent 的细账**（agent {EX['task']}，{EX['hours']:.1f} 小时，当时它在和别人共用，{EX['lines']} 条线）。它的每条线都经同一个包装脚本跑命令，脚本里写明这条命令要不要卡，并且每次运行留一份记录，",
              f"所以编译能单独分出来：{EX['runs']:,} 次运行，其中 {EX['runs_without_a_card']} 次不用卡（编译 kernel、只用 CPU 的检查，平均 {EX['without_a_card_mean_s']:.0f} 秒），{EX['runs_with_cards']} 次用卡。", "",
              "| | 小时 | 占干活时间 |", "|---|---|---|",
              f"| 模型在想、在写 | {EX['model_h']:.1f} | {xs['thinking']:.0f}% |",
              f"| 不用卡的命令：编译、只用 CPU 的检查 | {EX['without_a_card_h']:.1f} | {xs['commands_without_a_card']:.0f}% |",
              f"| 任务在卡上 | {EX['on_cards_h']:.1f} | {xs['on_cards']:.0f}% |",
              f"| 同一条命令上卡前后的时间（加载、写结果） | {EX['loading_before_and_after_h']:.1f} | {xs['loading_around_the_card']:.0f}% |",
              f"| 等卡（当时它和另外四个 agent 共用一台机器） | {EX['waiting_for_cards_h']:.1f} | {xs['waiting_for_cards']:.0f}% |",
              f"| 其它命令（改文件、同步文件、看结果） | {EX['other_commands_h']:.1f} | {xs['other_commands']:.0f}% |", "",
              "怎么量的：模型的时间是每次请求发出到回答结束，命令的时间是每条命令开始到出结果——都来自 agent 自己的会话记录，一个 agent 起的所有会话加在一起。",
              "任务在卡上的时间和等卡的时间来自 HotDesk（它的事件记录里有每个任务、每张卡、每次等待，精确到毫秒），它们包含在“命令在跑”的时间里。", "",
              "## 各 agent 跑了什么", "",
              "| agent | 用卡的任务 | 按卡数分 | 卡时 | 一个任务在卡上（中位数） | 初始化了运行库却没用卡的启动 |",
              "|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['jobs']:,} | {cards(t)} | {t['card_hours']:.0f} | {t['job_on_cards_p50_s']:.0f} 秒 | {t['starts_without_a_card']:,} |" for t in TS]
        L += [f"| 合计 | {A['jobs']:,} | | {A['card_hours']:.0f} | | {A['starts_without_a_card']:,} |", "",
              "“卡上有任务”：从任务第一次把东西放上卡到它退出，这段时间别人用不了这张卡（来自 HotDesk 自己的记录，是准的）。",
              f"“GPU 利用率”：显卡真的在算的时间占比——机器上一个采样程序每 5 秒读一次驱动给出的每张卡的忙碌比例，覆盖了这 {D['hours']:.0f} 小时里的后 {A['sampled_hours']:.1f} 小时；一张卡在某段时间里算了多少，记到当时占着它的那个 agent 头上。", "",
              "## 几个 agent 共用一台机器", "",
              "| agent 数 | 组合数 | 卡上有任务 | GPU 利用率 | 一个用卡的任务平均等 | 等过卡的任务 | agent 因为等卡多花的时间 | 多花最多的那个 agent | 每小时用卡的任务 |",
              "|---|---|---|---|---|---|---|---|---|"]
        L += [f"| {r['n']}{' ¹' if r['repeated'] else ''} | {r['choices']} | {m(r['cards_held_pct'], 0, '%')} | {m(r['cards_computing_pct'], 0, '%')} | {m(r['wait_per_job_s'], 0, ' 秒')} | {m(r['jobs_that_waited_pct'], 0, '%')} | "
              f"{m(r['time_lost_pct'], 1, '%')} | {m(r['worst_session_time_lost_pct'], 1, '%')} | {r['jobs_per_hour']['mean']:.0f} |" for r in ROWS]
        L += ["",
              f"¹ 比真实的 agent 多：{K} 个全上，再把其中几个的记录错开半个周期重用一遍。", "",
              f"{K} 个一起用时的实测：卡上有任务的时间占 {A['cards_held_pct']:.0f}%（采样覆盖的那些小时里 GPU 利用率 {A['cards_computing_pct_while_sampled']:.0f}%），一个用卡的任务平均等 {A['wait_per_job_s']:.0f} 秒，",
              f"agent 多花了 {A['time_lost_pct']:.1f}% 的时间。", "",
              f"**怎么用这些数。** 这样的 agent，一台 8 卡服务器放 {OK0}–{OK1} 个：显卡的使用是各占一台时的两到三倍，agent 只多花 {row[OK0]['time_lost_pct']['mean']:.0f}%–{row[OK1]['time_lost_pct']['mean']:.0f}% 的时间。",
              f"{FULL} 个是上限：平均多花 {row[FULL]['time_lost_pct']['mean']:.0f}%，最忙的那个 {row[FULL]['worst_session_time_lost_pct']['mean']:.0f}%。{ADV['too_many_from']} 个起，等卡涨得比显卡的使用快。",
              "谁和谁放在一起，和放几个一样要紧：一个同时开十条线的 agent 自己就占四分之一台机器，和它放在一起的都要多等。",
              "`hotdesk load` 给出 agent 等卡占它们时间的比例——5% 以下还有余量，5%–10% 机器满了，10% 以上太挤（见[运行、停止和升级](operations.md)）。", "",
              "这些行是怎么算的：`tools/replay_log.py` 读线上 HotDesk 的事件记录，把选中的几个 agent 真实跑过的任务——什么时候来、用几张卡、加载和运行各多久、和它下一个任务之间隔多久——",
              f"按 daemon 自己的规则在模拟时钟上重放。每一种“取 n 个 agent”的组合重放三遍（一遍间隔照原样，两遍把每个间隔随机改动最多 20%），一共 {D['replays']} 次重放。",
              "“agent 因为等卡多花的时间”= 它的任务等卡的时间 ÷（它干活的时间 + 等卡的时间）。", "",
              "这些行没有说的：", "",
              "- 重放比真实情况更苛刻：重放里的任务不会等不及而放弃，而且一次等待会把这个 agent 后面的事全都往后推。前一天半这台机器上跑的还是更早版本的规则",
              "  （那时任务因为别的原因等得更久，见[测试和结果](testing.md)）。",
              f"- 一个 agent 独占时也不是完全不等：它自己并行的几条线偶尔互相等（平均占它 {ROWS[0]['time_lost_pct']['mean']:.1f}% 的时间，最忙的那个 {ROWS[0]['time_lost_pct']['max']:.1f}%）。",
              "- agent 就是这五个：以 1 到 4 张卡、几秒到几分钟的 kernel 检查为主，加一些跑十来分钟的 4 卡模型服务。换一种活，数字会变。",
              "- 显卡是独占的，CPU 核和内存带宽不是。要计时的正式测量放在当时没有共用的机器上（见[把一个任务放到 HotDesk 下面](agents.md)）。"]
    path = os.path.join(ROOT, "docs", "benefit.md") if en else os.path.join(ROOT, "docs", "zh-CN", "benefit.md")
    open(path, "w", encoding="utf-8").write("\n".join(L) + "\n")
    return os.path.relpath(path, ROOT)


if __name__ == "__main__":
    for lang, readme in (("en", "README.md"), ("zh-CN", "README.zh-CN.md")):
        print("wrote docs/img/" + draw_time(lang) + ", docs/img/" + draw_sharing(lang), "| README block:", "rewritten" if rewrite(readme, lang) else "no markers in " + readme,
              "| page:", page(lang))
