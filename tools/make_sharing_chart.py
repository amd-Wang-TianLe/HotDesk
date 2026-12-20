#!/usr/bin/env python3
"""Draw the README chart "what sharing one machine buys" in both languages and rewrite the text
and the two small tables under it, from docs/data/sharing.json (numbers from real use, see that
file's "what").

    python3 tools/make_sharing_chart.py   ->  docs/img/sharing.svg, docs/img/sharing.zh-CN.svg,
                                              the block between the sharing markers in README.md / README.zh-CN.md

Top: one bar, where the working time of the agents went (the model thinking, commands that need
no card, a job on a card, waiting for a card). Below: two panels against the number of agent
teams sharing the machine - the share of the time the cards are in a job's hands and the share
they compute (one unit, one axis), and the share of the agents' working time lost to waiting for
a card (the band is the lowest and highest result over the choices of that many teams). Colours
follow the reader's light / dark setting; every value is printed, so nothing depends on colour.
"""
import html
import json
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
D = json.load(open(os.path.join(ROOT, "docs", "data", "sharing.json"), encoding="utf-8"))
ROWS, A, TM, K = D["rows"], D["all"], D["time"], len(D["rows"])
PERIOD = f'{D["year"]}-{D["from"][:5]} / {D["to"][:5]}'
PARTS = ("thinking", "other_commands", "on_cards", "waiting")
FRACTION_EN = {2: "half", 3: "a third", 4: "a quarter", 5: "a fifth", 6: "a sixth", 7: "a seventh", 8: "an eighth", 9: "a ninth", 10: "a tenth"}
FRACTION_ZH = {n: "二三四五六七八九十"[n - 2] + "分之一" for n in range(2, 11)}
T = {
    "en": dict(
        title="What sharing one machine buys",
        sub=f"real use, {PERIOD}: {A['tasks']} agent teams ({A['agents']} agents) ran {A['jobs']:,} GPU jobs through one HotDesk on one server ({D['machine']}) in {D['hours']:.0f} hours",
        bar="Where the working time of the agents went",
        bar_sub=f"{TM['working_h']:,.0f} hours of work: the time the model generated plus the time commands ran",
        parts=("the model thinking and writing", "commands that need no card", "a job on a card", "waiting for a card"),
        need="a card is needed only here",
        left="Cards in a job's hands, and computing", left_sub="share of the time, all 8 cards",
        held="in a job's hands", comp="computing",
        right="Working time the agents lose waiting for a card", right_sub="waiting ÷ (working + waiting), all agents of the teams",
        x="teams sharing the machine", alone="1 = a machine each",
        cap1="Each point: the GPU jobs the teams really ran, replayed together through HotDesk's rules for every choice of that many teams (mean; band = lowest to highest choice).",
        cap2=f"All {K} together, measured: cards in a job's hands {A['cards_held_pct']:.0f} % of the time; a GPU job waited {A['wait_per_job_s']:.0f} s on average; "
             f"the agents lost {A['time_lost_pct']:.1f} % of their working time waiting for a card.",
        aria="Chart: the agents spend {t:.0f} percent of their working time thinking and {c:.0f} percent with a job on a card; with 1 to {k} teams sharing one machine "
             "the cards are in a job's hands {a:.0f} to {b:.0f} percent of the time and the agents lose {e:.1f} to {f:.1f} percent of their time waiting"),
    "zh-CN": dict(
        title="几个 agent 团队共用一台机器，换来什么",
        sub=f"真实使用，{PERIOD}：{A['tasks']} 个 agent 团队（共 {A['agents']} 个 agent）在一台服务器（{D['machine']}）上经同一个 HotDesk 跑了 {A['jobs']:,} 个用卡的任务，共 {D['hours']:.0f} 小时",
        bar="agent 干活的时间花在哪",
        bar_sub=f"一共 {TM['working_h']:,.0f} 小时的活：模型在生成的时间，加上命令在跑的时间",
        parts=("模型在想、在写", "跑不用卡的命令", "任务在卡上", "等卡"),
        need="只有这一段需要显卡",
        left="显卡被任务占着的时间，和真正在算的时间", left_sub="占全部时间的比例，8 张卡平均",
        held="被任务占着", comp="真正在算",
        right="agent 因为等卡损失的干活时间", right_sub="等卡 ÷（干活 + 等卡），各团队全部 agent 合计",
        x="共用这台机器的团队数", alone="1 = 每个团队独占一台",
        cap1="每个点：把各团队真实跑过的用卡任务按 HotDesk 的规则叠到一台机器上重放，取这么多个团队的每一种组合（线是平均，色带是最低到最高的组合）。",
        cap2=f"{K} 个团队一起用时的实测：显卡被任务占着 {A['cards_held_pct']:.0f}% 的时间；一个用卡的任务平均等 {A['wait_per_job_s']:.0f} 秒；"
             f"agent 因为等卡损失了 {A['time_lost_pct']:.1f}% 的干活时间。",
        aria="图：agent 的干活时间里 {t:.0f}% 在思考、{c:.0f}% 任务在卡上；1 到 {k} 个团队共用一台机器时，显卡被占用的时间从 {a:.0f}% 升到 {b:.0f}%，"
             "agent 因为等卡损失 {e:.1f}% 到 {f:.1f}% 的时间"),
}
# the first four slots of the palette the other README picture uses (validated as neighbours on both backgrounds;
# three of them are light on white, so every value is printed next to its mark and repeated in the tables)
CSS = """
:root{--bg:#ffffff;--ink:#1f2328;--muted:#59636e;--line:#d1d9e0;--grid:#e6eaef;--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--ink:#f0f6fc;--muted:#9198a1;--line:#3d444d;--grid:#262c36;--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05}}
text{font-family:-apple-system,"Segoe UI","Noto Sans","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;fill:var(--ink);font-size:13px}
.h{font-weight:650;font-size:16px}.p{font-weight:650;font-size:14px}.s{fill:var(--muted);font-size:12.5px}.v{font-weight:650;font-size:13px}
.outer{fill:var(--bg);stroke:var(--line);stroke-width:1.5}.grid{stroke:var(--grid);stroke-width:1}.axis{stroke:var(--line);stroke-width:1.2}
.band{fill:var(--s1);opacity:.16}.ln{fill:none;stroke-width:2;stroke-linejoin:round}.dot{stroke:var(--bg);stroke-width:2}
.c1{fill:var(--s1)}.c2{fill:var(--s2)}.c3{fill:var(--s3)}.c4{fill:var(--s4)}.l1{stroke:var(--s1)}.l2{stroke:var(--s2)}
.note{stroke:var(--muted);stroke-width:1.2;fill:none}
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


def ceil_nice(v):
    """The next round axis end above v (1, 2, 2.5, 5 times a power of ten)."""
    p = 1.0
    while p * 10 <= v:
        p *= 10
    while p > v:
        p /= 10
    for m in (1, 2, 2.5, 5, 10):
        if m * p >= v:
            return m * p
    return 10 * p


def time_bar(o, x0, y0, w, t):
    """One bar for the whole working time, its four parts next to each other with a gap in the background colour."""
    o.append(f'<text class="p" x="{x0}" y="{y0}">{esc(t["bar"])}</text>')
    o.append(f'<text class="s" x="{x0}" y="{y0 + 18}">{esc(t["bar_sub"])}</text>')
    y, h, x = y0 + 46, 26, x0
    gap, usable = 2, w - 2 * (len(PARTS) - 1)
    mids = []
    for i, key in enumerate(PARTS):
        ww = usable * TM["pct"][key] / 100.0
        o.append(f'<rect class="c{i + 1}" x="{x:.1f}" y="{y}" width="{ww:.1f}" height="{h}" rx="4"/>')
        mids.append((x, ww))
        x += ww + gap
    sx, sw = mids[2]                                      # the part that needs a card: a bracket above it
    o.append(f'<path class="note" d="M{sx:.1f},{y - 5} v-6 h{sw:.1f} v6"/>')
    o.append(f'<text class="v" x="{sx + sw / 2:.1f}" y="{y - 17}" text-anchor="middle">{esc(t["need"])}</text>')
    # the names and the values under the bar: a swatch, the name, the value (they do not depend on the width of a part)
    items = [(t["parts"][i], f'{TM["pct"][k]:.0f}%') for i, k in enumerate(PARTS)]
    widths = [16 + tw(n, 13) + 8 + tw(v, 13) for n, v in items]
    space = (w - sum(widths)) / (len(items) - 1)
    lx = x0
    for i, (name, val) in enumerate(items):
        o.append(f'<rect class="c{i + 1}" x="{lx:.1f}" y="{y + h + 13}" width="11" height="11" rx="2"/>')
        o.append(f'<text x="{lx + 16:.1f}" y="{y + h + 23}">{esc(name)}  <tspan class="v">{val}</tspan></text>')
        lx += widths[i] + space
    return y + h + 30


def panel(o, x0, y0, w, h, series, ymax, title, sub, fmt, t, band=None, legend=None):
    o.append(f'<text class="p" x="{x0 - 44}" y="{y0 - 34}">{esc(title)}</text>')
    o.append(f'<text class="s" x="{x0 - 44}" y="{y0 - 16}">{esc(sub)}</text>')
    if legend:                                            # two lines in one panel: say which is which, next to the title
        lx = x0 + w
        for cls, name in reversed(legend):
            lx -= tw(name, 12.5)
            o.append(f'<text class="s" x="{lx:.1f}" y="{y0 - 16}">{esc(name)}</text>')
            lx -= 14
            o.append(f'<circle class="{cls}" cx="{lx + 5:.1f}" cy="{y0 - 20}" r="4.5"/>')
            lx -= 16
    for i in range(5):                                    # a recessive grid, five steps
        v = ymax * i / 4
        y = y0 + h - h * i / 4
        o.append(f'<line class="{"axis" if i == 0 else "grid"}" x1="{x0}" y1="{y:.1f}" x2="{x0 + w}" y2="{y:.1f}"/>')
        o.append(f'<text class="s" x="{x0 - 8}" y="{y + 4:.1f}" text-anchor="end">{fmt(v)}</text>')
    xs = [x0 + 36 + (w - 72) * i / max(1, K - 1) for i in range(K)]
    ys = lambda v: y0 + h - h * min(v, ymax) / ymax
    if band:
        top = [(xs[i], ys(r[band]["max"])) for i, r in enumerate(ROWS)]
        bot = [(xs[i], ys(r[band]["min"])) for i, r in enumerate(ROWS)]
        o.append('<path class="band" d="M' + " L".join(f"{x:.1f},{y:.1f}" for x, y in top + bot[::-1]) + ' Z"/>')
    for n, (key, cls, lcls, above) in enumerate(series):
        pts = [(xs[i], ys(r[key]["mean"])) for i, r in enumerate(ROWS)]
        o.append(f'<path class="ln {lcls}" d="M' + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + '"/>')
        for i, (x, y) in enumerate(pts):
            o.append(f'<circle class="dot {cls}" cx="{x:.1f}" cy="{y:.1f}" r="5"/>')
            if above:
                o.append(f'<text class="v" x="{x:.1f}" y="{y - 12:.1f}" text-anchor="middle">{fmt(ROWS[i][key]["mean"])}</text>')
            else:                                         # the lower line: its values to the lower right of the points, clear of the axis
                o.append(f'<text class="v" x="{x + 9:.1f}" y="{y + 15:.1f}">{fmt(ROWS[i][key]["mean"])}</text>')
    for i, x in enumerate(xs):
        o.append(f'<text x="{x:.1f}" y="{y0 + h + 20}" text-anchor="middle">{ROWS[i]["n"]}</text>')
    o.append(f'<text class="s" x="{x0 + w / 2:.0f}" y="{y0 + h + 40}" text-anchor="middle">{esc(t["x"])}　·　{esc(t["alone"])}</text>')


def draw(lang):
    t = T[lang]
    pct0 = lambda v: f"{v:.0f}%"
    pct1 = lambda v: f"{v:.1f}%" if v else "0%"
    W = 1040
    caps = wrap(t["cap1"], W - 64, 12.5) + wrap(t["cap2"], W - 64, 12.5)
    first, last = ROWS[0], ROWS[-1]
    aria = t["aria"].format(k=K, t=TM["pct"]["thinking"], c=TM["pct"]["on_cards"], a=first["cards_held_pct"]["mean"], b=last["cards_held_pct"]["mean"],
                            e=first["time_lost_pct"]["mean"], f=last["time_lost_pct"]["mean"])
    o = ["", f"<style>{CSS}</style>", "",
         f'<text class="h" x="28" y="40">{esc(t["title"])}</text>',
         f'<text class="s" x="28" y="62">{esc(t["sub"])}</text>']
    y = time_bar(o, 28, 104, W - 56, t)
    y0, h = y + 84, 180
    top = 1.15 * max(r["cards_held_pct"]["mean"] for r in ROWS)
    ymax = next(v for v in (20.0, 40.0, 60.0, 80.0, 100.0) if v >= min(top, 100.0))
    panel(o, 96, y0, 400, h, (("cards_held_pct", "c1", "l1", True), ("cards_computing_pct", "c2", "l2", False)), ymax, t["left"], t["left_sub"], pct0, t,
          legend=(("c1", t["held"]), ("c2", t["comp"])))
    ymax = ceil_nice(max(1.0, 1.15 * max(r["time_lost_pct"]["max"] for r in ROWS)))
    panel(o, 600, y0, 400, h, (("time_lost_pct", "c1", "l1", True),), ymax, t["right"], t["right_sub"], pct1, t, band="time_lost_pct")
    for i, ln in enumerate(caps):
        o.append(f'<text class="s" x="28" y="{y0 + h + 72 + 18 * i}">{esc(ln)}</text>')
    H = y0 + h + 72 + 18 * len(caps) + 8
    o[0] = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{esc(aria)}">'
    o[2] = f'<rect class="outer" x="8" y="8" width="{W - 16}" height="{H - 16}" rx="14"/>'
    o.append("</svg>")
    name = "sharing.svg" if lang == "en" else f"sharing.{lang}.svg"
    with open(os.path.join(ROOT, "docs", "img", name), "w", encoding="utf-8") as f:
        f.write("\n".join(o) + "\n")
    return name


def rng(d, digits, unit=""):
    return f"{d['min']:.{digits}f}-{d['max']:.{digits}f}{unit}"


def block(lang):
    """The text under the chart in the README: where the time went, and one row per number of teams."""
    en = lang == "en"
    p, ex = TM["pct"], D["example"]
    eight = round(100 / p["on_cards"])
    rows = []
    for r in ROWS:
        n, c, g, w, l = r["n"], r["cards_held_pct"], r["cards_computing_pct"], r["wait_per_job_s"], r["time_lost_pct"]
        if en:
            who = f"{n} (a machine each)" if n == 1 else f"{n} (as it ran)" if n == K else str(n)
            if n == K:
                cols = [f"{c['mean']:.0f} %, measured {A['cards_held_pct']:.0f} %", f"{g['mean']:.0f} %", f"{w['mean']:.0f} s, measured {A['wait_per_job_s']:.0f} s",
                        f"{l['mean']:.1f} %, measured {A['time_lost_pct']:.1f} %"]
            else:
                cols = [f"{c['mean']:.0f} % ({rng(c, 0)} %)", f"{g['mean']:.0f} % ({rng(g, 0)} %)", f"{w['mean']:.0f} s ({rng(w, 0)} s)", f"{l['mean']:.1f} % ({rng(l, 1)} %)"]
        else:
            who = f"{n}（每个团队独占一台）" if n == 1 else f"{n}（实际情况）" if n == K else str(n)
            if n == K:
                cols = [f"{c['mean']:.0f}%，实测 {A['cards_held_pct']:.0f}%", f"{g['mean']:.0f}%", f"{w['mean']:.0f} 秒，实测 {A['wait_per_job_s']:.0f} 秒",
                        f"{l['mean']:.1f}%，实测 {A['time_lost_pct']:.1f}%"]
            else:
                cols = [f"{c['mean']:.0f}%（{rng(c, 0)}%）", f"{g['mean']:.0f}%（{rng(g, 0)}%）", f"{w['mean']:.0f} 秒（{rng(w, 0)} 秒）", f"{l['mean']:.1f}%（{rng(l, 1)}%）"]
        rows.append(f"| {who} | " + " | ".join(cols) + " |")
    if en:
        return "\n".join([
            "![What sharing one machine buys: an agent needs a card for an eighth of its working time, so several teams fit on one machine](docs/img/sharing.svg)",
            "",
            f"Measured in real use ({PERIOD}, one server with {D['machine']}, {D['hours']:.0f} hours): {A['tasks']} agent teams, each optimising the inference kernels of one",
            f"large model - {A['agents']} agents over the two days ({A['agent_sessions']} sessions and {A['sub_agents']} sub-agents, about {A['agents_working_on_average']:.0f} at work at any moment) - ran {A['jobs']:,} GPU jobs",
            "on 1 to 8 cards through one HotDesk.",
            "",
            f"**An agent needs a card for about {FRACTION_EN.get(eight, f'one {eight}th')} of its working time.** Without sharing it keeps its cards for all of it.",
            "",
            "| where the agents' working time went | hours | share |",
            "|---|---|---|",
            f"| the model thinking and writing | {TM['thinking_h']:,.0f} | {p['thinking']:.0f} % |",
            f"| commands that need no card: compiling, building, editing, moving files | {TM['other_commands_h']:,.0f} | {p['other_commands']:.0f} % |",
            f"| a job of theirs on a card (the card computes for {A['computing_pct_of_held']:.0f} % of that) | {TM['jobs_on_cards_h']:,.0f} | {p['on_cards']:.0f} % |",
            f"| waiting for a card | {TM['waiting_h']:,.0f} | {p['waiting']:.0f} % |",
            "",
            "**So several teams fit on one machine**, and each pays a few percent of its time:",
            "",
            "| teams sharing the machine | cards in a job's hands | cards computing | a GPU job waits on average | working time the agents lose waiting |",
            "|---|---|---|---|---|"] + rows + [
            "",
            "Each row replays the GPU jobs the teams really ran, for every choice of that many teams, through the rules of the HotDesk version",
            "in service (mean, lowest-highest); the last row is set against what was measured. In the team with the most detailed records",
            f"compiling and other card-less commands took {ex['share_of_busy_pct']['commands_without_a_card']:.0f} % of the agents' time and their jobs were on cards for {ex['share_of_busy_pct']['on_cards']:.0f} %.",
            "How this was measured and the numbers per team: [What sharing buys](docs/benefit.md)."])
    return "\n".join([
        "![几个 agent 团队共用一台机器换来什么：agent 只有八分之一的干活时间需要显卡，所以一台机器放得下好几个团队](docs/img/sharing.zh-CN.svg)",
        "",
        f"真实使用里量的（{PERIOD}，一台 {D['machine']} 的服务器，{D['hours']:.0f} 小时）：{A['tasks']} 个 agent 团队，各自优化一个大模型的推理 kernel，",
        f"两天里一共 {A['agents']} 个 agent（{A['agent_sessions']} 个会话加 {A['sub_agents']} 个子 agent，任一时刻大约有 {A['agents_working_on_average']:.0f} 个在干活），经同一个 HotDesk 跑了 {A['jobs']:,} 个用卡的任务（1 到 8 张卡）。",
        "",
        f"**agent 只有大约{FRACTION_ZH.get(eight, f' {eight} 分之一')}的干活时间需要显卡。** 不共用的话，这些时间它都占着卡。",
        "",
        "| agent 干活的时间花在哪 | 小时 | 占比 |",
        "|---|---|---|",
        f"| 模型在想、在写 | {TM['thinking_h']:,.0f} | {p['thinking']:.0f}% |",
        f"| 跑不用卡的命令：编译、构建、改文件、同步文件 | {TM['other_commands_h']:,.0f} | {p['other_commands']:.0f}% |",
        f"| 它的任务在卡上（其中显卡真正在算的占 {A['computing_pct_of_held']:.0f}%） | {TM['jobs_on_cards_h']:,.0f} | {p['on_cards']:.0f}% |",
        f"| 等卡 | {TM['waiting_h']:,.0f} | {p['waiting']:.0f}% |",
        "",
        "**所以一台机器放得下好几个团队**，每个团队只多花百分之几的时间：",
        "",
        "| 共用这台机器的团队数 | 显卡被任务占着 | 显卡真正在算 | 一个用卡的任务平均等 | agent 因为等卡损失的干活时间 |",
        "|---|---|---|---|---|"] + rows + [
        "",
        "每一行都是把各团队真实跑过的用卡任务，按线上这一版 HotDesk 的规则叠到一台机器上重放，取这么多个团队的每一种组合（平均，括号里是最低–最高）；最后一行和实测放在一起。",
        f"记录最细的那个团队里，编译和其它不用卡的命令占 agent 时间的 {ex['share_of_busy_pct']['commands_without_a_card']:.0f}%，任务在卡上占 {ex['share_of_busy_pct']['on_cards']:.0f}%。",
        "怎么量的、每个团队各自的数：[共用换来什么](docs/zh-CN/benefit.md)。"])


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
    """docs/benefit.md (docs/zh-CN/benefit.md): the same numbers in full - per team, how they were measured, what they do not say."""
    en = lang == "en"
    p, ex, xs = TM["pct"], D["example"], D["example"]["share_of_busy_pct"]
    TS = D["tasks"]
    def m(d, n=0, u=""):                                  # mean (lowest-highest); one choice only: the value
        if d["min"] == d["max"]:
            return f"{d['mean']:.{n}f}{u}"
        return f"{d['mean']:.{n}f}{u} ({d['min']:.{n}f}-{d['max']:.{n}f})" if en else f"{d['mean']:.{n}f}{u}（{d['min']:.{n}f}-{d['max']:.{n}f}）"
    cards = lambda t: ", ".join(f"{v} x {k}" for k, v in t["jobs_by_cards"].items()) if en else "，".join(f"{k} 卡 {v} 个" for k, v in t["jobs_by_cards"].items())
    L = []
    if en:
        L += ["# What sharing one machine buys", "", "[← back to the README](../README.md)", "",
              f"Numbers from real use, {PERIOD}: one server with {D['machine']}, {D['hours']:.0f} hours, {A['tasks']} agent teams sharing it through one HotDesk. Each team optimises the",
              f"inference kernels of one large model: a main agent, the agents of its parallel lines of work and their sub-agents - {A['agents']} agents over the two days",
              f"({A['agent_sessions']} sessions, {A['sub_agents']} sub-agents; about {A['agents_working_on_average']:.0f} at work at any moment). Together they ran {A['jobs']:,} GPU jobs ({A['card_hours']:.0f} card-hours); another {A['starts_without_a_card']:,} programs",
              "initialised the GPU runtime without ever using a card (compile steps and checks that only load the GPU libraries).",
              "The chart and the tables in the README are drawn from `docs/data/sharing.json` by `tools/make_sharing_chart.py`; so is this page.", "",
              "## Where an agent's time goes", "",
              f"An agent works {TM['working_h']:,.0f} hours here = the time its model generates plus the time its commands run (idle time - waiting for a person, for a",
              "measurement on another machine - is left out).", "",
              "| | hours | share of the working time |", "|---|---|---|",
              f"| the model thinking and writing | {TM['thinking_h']:,.0f} | {p['thinking']:.1f} % |",
              f"| commands that need no card (compiling, building, editing, moving files, looking at results) | {TM['other_commands_h']:,.0f} | {p['other_commands']:.1f} % |",
              f"| a job of the agent on a card | {TM['jobs_on_cards_h']:,.0f} | {p['on_cards']:.1f} % |",
              f"| waiting for a card | {TM['waiting_h']:,.0f} | {p['waiting']:.1f} % |", "",
              "The second row is what is left of the commands' time after the time on cards and the waiting; it also holds the seconds a GPU job loads before it takes its card.",
              f"While a job has a card, the card computes {A['computing_pct_of_held']:.0f} % of the time (the rest: loading, copying, the program's own CPU work between kernels).",
              f"So of an agent's working time a card is needed for {p['on_cards']:.0f} % and computes for about {p['on_cards'] * A['computing_pct_of_held'] / 100:.0f} %. An agent that keeps cards to itself",
              "keeps them idle for the rest.", "",
              "| team | agents | thinking | commands | of which its jobs on cards | of which waiting for a card | jobs on cards ÷ working time |", "|---|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['agents']} | {t['thinking_h']:.0f} h | {t['commands_h']:.0f} h | {t['jobs_on_cards_h']:.1f} h | {t['waited_h']:.1f} h | {100 * t['jobs_on_cards_h'] / t['working_h']:.0f} % |" for t in TS]
        L += ["",
              f"**One team in detail** (team {ex['task']}, {ex['hours']:.1f} hours, {ex['agents']} agents on {ex['lines']} lines of work). Its lines run every command through one wrapper that says",
              f"whether the command needs a card and keeps a record per run, so compiling can be told apart: {ex['runs']:,} runs, {ex['runs_without_a_card']} of them without a card",
              f"(compiling kernels and CPU-only checks, {ex['without_a_card_mean_s']:.0f} s on average) and {ex['runs_with_cards']} with cards.", "",
              "| | hours | share of the working time |", "|---|---|---|",
              f"| the model thinking and writing | {ex['model_h']:.1f} | {xs['thinking']:.0f} % |",
              f"| commands without a card: compiling, CPU-only checks | {ex['without_a_card_h']:.1f} | {xs['commands_without_a_card']:.0f} % |",
              f"| jobs on cards | {ex['on_cards_h']:.1f} | {xs['on_cards']:.0f} % |",
              f"| the same commands before and after the card (loading, writing results) | {ex['loading_before_and_after_h']:.1f} | {xs['loading_around_the_card']:.0f} % |",
              f"| waiting for a card | {ex['waiting_for_cards_h']:.1f} | {xs['waiting_for_cards']:.0f} % |",
              f"| other commands (editing, moving files, looking at results) | {ex['other_commands_h']:.1f} | {xs['other_commands']:.0f} % |", "",
              "How this was measured: the model's time is the time from each request to the end of its answer, the commands' time from the start of each command to",
              "its result - both from the agents' own session records, summed over all agents of a team. Time on cards and time waiting for a card are HotDesk's",
              "(its event log knows every job, every card and every wait to the millisecond); they are part of the time commands ran.", "",
              "## What the teams ran", "",
              "| team | GPU jobs | by number of cards | card-hours | a job on its cards (median) | alone on the machine: cards in a job's hands | card computing while a job has it | runtime starts that never used a card |",
              "|---|---|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['jobs']:,} | {cards(t)} | {t['card_hours']:.0f} | {t['job_on_cards_p50_s']:.0f} s | {t['cards_held_alone_pct']:.0f} % | {t['computing_pct_of_held']:.0f} % | {t['starts_without_a_card']:,} |" for t in TS]
        L += [f"| all | {A['jobs']:,} | | {A['card_hours']:.0f} | | {A['cards_held_pct']:.0f} % (measured, together) | {A['computing_pct_of_held']:.0f} % | {A['starts_without_a_card']:,} |", "",
              "\"Card computing\": a sampler on the machine read the driver's busy percentage of every card each 5 seconds for the last",
              f"{A['sampled_hours']:.1f} of the {D['hours']:.0f} hours; what a card computed in a period is credited to the team whose job had the card.", "",
              "## One to five teams on one machine", "",
              "| teams | choices | cards in a job's hands | cards computing | a GPU job waits | jobs that wait at all | working time the agents lose | the team that loses most | GPU jobs per hour | waiting ÷ time on cards |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        L += [f"| {r['n']} | {r['choices']} | {m(r['cards_held_pct'], 0, ' %')} | {m(r['cards_computing_pct'], 0, ' %')} | {m(r['wait_per_job_s'], 0, ' s')} | {m(r['jobs_that_waited_pct'], 0, ' %')} | "
              f"{m(r['time_lost_pct'], 1, ' %')} | {m(r['worst_session_time_lost_pct'], 1, ' %')} | {r['jobs_per_hour']['mean']:.0f} | {m(r['prolonged_pct'], 0, ' %')} |" for r in ROWS]
        L += ["",
              f"Measured with all {K} teams: cards in a job's hands {A['cards_held_pct']:.0f} % of the time (computing {A['cards_computing_pct_while_sampled']:.0f} % in the hours the sampler ran), a GPU job waited",
              f"{A['wait_per_job_s']:.0f} s on average, the agents lost {A['time_lost_pct']:.1f} % of their working time; waiting was {A['prolonged_pct']:.0f} % of the time jobs were on cards.", "",
              f"How the rows are made: `tools/replay_log.py` reads the event log of the HotDesk in service and feeds the recorded jobs of the chosen teams - when each came,",
              "how many cards it took, how long it loaded and ran, the pause before the team's next job - through the daemon's own rules on a simulated clock.",
              f"Every choice of n teams is replayed three times (once with the pauses as recorded, twice with every pause changed by up to 20 %): {D['replays']} replays.",
              "\"Working time the agents lose\" is the waiting of the jobs divided by the working time of the teams' agents plus that waiting.", "",
              "What the rows do not say:", "",
              "- A replay is harsher than what happened: its jobs never give up waiting, and a wait delays everything the team does next. In the first day and a half the",
              "  machine also ran earlier versions of the rules (jobs waited longer then for other reasons; see [Tests and results](testing.md)).",
              "- The teams are these five. The busiest (A: ten lines of work at once, one- and four-card kernel checks of a few seconds to minutes) holds a quarter of the machine",
              "  by itself and loses the most when it shares; a team of long 4-card server runs (B) behaves differently. With other work the numbers move.",
              "- Cards are exclusive; CPU cores and memory bandwidth are not. Formal timing belongs on a machine that is not shared at that moment",
              "  ([Putting a task under HotDesk](agents.md)).",
              "- When to stop adding teams: `hotdesk load` shows the share of their time the agents spend waiting - under 5 % there is room, 5 to 10 % the machine is full,",
              "  over 10 % there are too many ([Running, stopping and upgrading](operations.md)). Five teams of this kind fill one 8-card machine."]
    else:
        L += ["# 共用一台机器换来什么", "", "[← 回到 README](../../README.zh-CN.md)", "",
              f"真实使用里量的，{PERIOD}：一台 {D['machine']} 的服务器，{D['hours']:.0f} 小时，{A['tasks']} 个 agent 团队经同一个 HotDesk 共用。每个团队优化一个大模型的推理 kernel：",
              f"一个主 agent、它并行的几条线上的 agent、以及它们的子 agent，两天里一共 {A['agents']} 个 agent（{A['agent_sessions']} 个会话，{A['sub_agents']} 个子 agent；任一时刻大约 {A['agents_working_on_average']:.0f} 个在干活）。",
              f"它们一共跑了 {A['jobs']:,} 个用卡的任务（{A['card_hours']:.0f} 卡时）；另有 {A['starts_without_a_card']:,} 个程序初始化了显卡运行库却始终没用卡（编译步骤，和只是加载了显卡库的检查）。",
              "README 里的图和表、以及这一页，都由 `tools/make_sharing_chart.py` 从 `docs/data/sharing.json` 生成。", "",
              "## agent 的时间花在哪", "",
              f"这里一共 {TM['working_h']:,.0f} 小时的活 = 模型在生成的时间 + 命令在跑的时间（空等的时间——等人、等别的机器上的测量——不算）。", "",
              "| | 小时 | 占干活时间 |", "|---|---|---|",
              f"| 模型在想、在写 | {TM['thinking_h']:,.0f} | {p['thinking']:.1f}% |",
              f"| 跑不用卡的命令（编译、构建、改文件、同步文件、看结果） | {TM['other_commands_h']:,.0f} | {p['other_commands']:.1f}% |",
              f"| 它的任务在卡上 | {TM['jobs_on_cards_h']:,.0f} | {p['on_cards']:.1f}% |",
              f"| 等卡 | {TM['waiting_h']:,.0f} | {p['waiting']:.1f}% |", "",
              "第二行是命令的时间里去掉“在卡上”和“等卡”以后剩下的部分，用卡的任务上卡之前加载的那几秒也在里面。",
              f"任务占着卡的时候，显卡真正在算的时间占 {A['computing_pct_of_held']:.0f}%（其余是加载、拷数据、程序自己在两次 kernel 之间的 CPU 活）。",
              f"也就是说，agent 干活的时间里需要显卡的只有 {p['on_cards']:.0f}%，显卡真正在算的大约 {p['on_cards'] * A['computing_pct_of_held'] / 100:.0f}%。agent 独占显卡的话，其余时间卡都空着。", "",
              "| 团队 | agent 数 | 思考 | 跑命令 | 其中任务在卡上 | 其中等卡 | 任务在卡上 ÷ 干活时间 |", "|---|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['agents']} | {t['thinking_h']:.0f} 小时 | {t['commands_h']:.0f} 小时 | {t['jobs_on_cards_h']:.1f} 小时 | {t['waited_h']:.1f} 小时 | {100 * t['jobs_on_cards_h'] / t['working_h']:.0f}% |" for t in TS]
        L += ["",
              f"**一个团队的细账**（团队 {ex['task']}，{ex['hours']:.1f} 小时，{ex['agents']} 个 agent、{ex['lines']} 条线）。它的每条线都经同一个包装脚本跑命令，脚本里写明这条命令要不要卡，并且每次运行留一份记录，",
              f"所以编译能单独分出来：{ex['runs']:,} 次运行，其中 {ex['runs_without_a_card']} 次不用卡（编译 kernel、只用 CPU 的检查，平均 {ex['without_a_card_mean_s']:.0f} 秒），{ex['runs_with_cards']} 次用卡。", "",
              "| | 小时 | 占干活时间 |", "|---|---|---|",
              f"| 模型在想、在写 | {ex['model_h']:.1f} | {xs['thinking']:.0f}% |",
              f"| 不用卡的命令：编译、只用 CPU 的检查 | {ex['without_a_card_h']:.1f} | {xs['commands_without_a_card']:.0f}% |",
              f"| 任务在卡上 | {ex['on_cards_h']:.1f} | {xs['on_cards']:.0f}% |",
              f"| 同一条命令上卡前后的时间（加载、写结果） | {ex['loading_before_and_after_h']:.1f} | {xs['loading_around_the_card']:.0f}% |",
              f"| 等卡 | {ex['waiting_for_cards_h']:.1f} | {xs['waiting_for_cards']:.0f}% |",
              f"| 其它命令（改文件、同步文件、看结果） | {ex['other_commands_h']:.1f} | {xs['other_commands']:.0f}% |", "",
              "怎么量的：模型的时间是每次请求发出到回答结束，命令的时间是每条命令开始到出结果——都来自 agent 自己的会话记录，一个团队的全部 agent 加在一起。",
              "任务在卡上的时间和等卡的时间来自 HotDesk（它的事件记录里有每个任务、每张卡、每次等待，精确到毫秒），它们包含在“命令在跑”的时间里。", "",
              "## 各团队跑了什么", "",
              "| 团队 | 用卡的任务 | 按卡数分 | 卡时 | 一个任务在卡上（中位数） | 独占这台机器时显卡被占的时间 | 占着卡时显卡在算的比例 | 初始化了运行库却没用卡的启动 |",
              "|---|---|---|---|---|---|---|---|"]
        L += [f"| {t['id']} | {t['jobs']:,} | {cards(t)} | {t['card_hours']:.0f} | {t['job_on_cards_p50_s']:.0f} 秒 | {t['cards_held_alone_pct']:.0f}% | {t['computing_pct_of_held']:.0f}% | {t['starts_without_a_card']:,} |" for t in TS]
        L += [f"| 合计 | {A['jobs']:,} | | {A['card_hours']:.0f} | | {A['cards_held_pct']:.0f}%（一起用时的实测） | {A['computing_pct_of_held']:.0f}% | {A['starts_without_a_card']:,} |", "",
              f"“显卡在算”：机器上一个采样程序每 5 秒读一次驱动给出的每张卡的忙碌比例，覆盖了这 {D['hours']:.0f} 小时里的后 {A['sampled_hours']:.1f} 小时；一张卡在某段时间里算了多少，记到当时占着它的那个团队头上。", "",
              "## 一到五个团队共用一台机器", "",
              "| 团队数 | 组合数 | 显卡被任务占着 | 显卡真正在算 | 一个用卡的任务平均等 | 等过卡的任务 | agent 损失的干活时间 | 损失最多的那个团队 | 每小时用卡的任务 | 等卡 ÷ 在卡上的时间 |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        L += [f"| {r['n']} | {r['choices']} | {m(r['cards_held_pct'], 0, '%')} | {m(r['cards_computing_pct'], 0, '%')} | {m(r['wait_per_job_s'], 0, ' 秒')} | {m(r['jobs_that_waited_pct'], 0, '%')} | "
              f"{m(r['time_lost_pct'], 1, '%')} | {m(r['worst_session_time_lost_pct'], 1, '%')} | {r['jobs_per_hour']['mean']:.0f} | {m(r['prolonged_pct'], 0, '%')} |" for r in ROWS]
        L += ["",
              f"{K} 个团队一起用时的实测：显卡被任务占着 {A['cards_held_pct']:.0f}% 的时间（采样覆盖的那些小时里真正在算 {A['cards_computing_pct_while_sampled']:.0f}%），一个用卡的任务平均等 {A['wait_per_job_s']:.0f} 秒，",
              f"agent 损失了 {A['time_lost_pct']:.1f}% 的干活时间；等卡的时间相当于任务在卡上时间的 {A['prolonged_pct']:.0f}%。", "",
              "这些行是怎么算的：`tools/replay_log.py` 读线上 HotDesk 的事件记录，把选中的几个团队真实跑过的任务——什么时候来、用几张卡、加载和运行各多久、和这个团队下一个任务之间隔多久——",
              f"按 daemon 自己的规则在模拟时钟上重放。每一种“取 n 个团队”的组合重放三遍（一遍间隔照原样，两遍把每个间隔随机改动最多 20%），一共 {D['replays']} 次重放。",
              "“agent 损失的干活时间”= 任务等卡的时间 ÷（这些团队的 agent 干活的时间 + 等卡的时间）。", "",
              "这些行没有说的：", "",
              "- 重放比真实情况更苛刻：重放里的任务不会等不及而放弃，而且一次等待会把这个团队后面的事全都往后推。前一天半这台机器上跑的还是更早版本的规则",
              "  （那时任务因为别的原因等得更久，见[测试和结果](testing.md)）。",
              "- 团队就是这五个。最忙的那个（A：十条线同时做，几秒到几分钟的单卡、四卡 kernel 检查）自己就占四分之一台机器，共用时损失也最多；",
              "  跑长时间 4 卡服务的团队（B）表现不一样。换一种活，数字会变。",
              "- 显卡是独占的，CPU 核和内存带宽不是。要计时的正式测量放在当时没有共用的机器上（见[把一个任务放到 HotDesk 下面](agents.md)）。",
              "- 什么时候不该再加团队：`hotdesk load` 给出 agent 等卡占它们时间的比例——5% 以下还有余量，5%–10% 机器满了，10% 以上太挤",
              "  （见[运行、停止和升级](operations.md)）。这样的五个团队正好把一台 8 卡机器用满。"]
    path = os.path.join(ROOT, "docs", "benefit.md") if en else os.path.join(ROOT, "docs", "zh-CN", "benefit.md")
    open(path, "w", encoding="utf-8").write("\n".join(L) + "\n")
    return os.path.relpath(path, ROOT)


if __name__ == "__main__":
    for lang, readme in (("en", "README.md"), ("zh-CN", "README.zh-CN.md")):
        print("wrote docs/img/" + draw(lang), "| README block:", "rewritten" if rewrite(readme, lang) else "no markers in " + readme, "| page:", page(lang))
