#!/usr/bin/env python3
"""Draw the README chart "what sharing one machine buys" in both languages and rewrite the small
table under it, from docs/data/sharing.json (numbers from real use, see that file's "what").

    python3 tools/make_sharing_chart.py   ->  docs/img/sharing.svg, docs/img/sharing.zh-CN.svg,
                                              the block between the sharing markers in README.md / README.zh-CN.md

Two panels with one line each (no second axis): the share of the time the cards are in a job's
hands, and how much longer jobs take because they wait for a card, against the number of
sessions sharing the machine. The band is the lowest and highest result over the choices of N
sessions. Colours follow the reader's light / dark setting; values are printed at the points, so
nothing depends on colour.
"""
import html
import json
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
D = json.load(open(os.path.join(ROOT, "docs", "data", "sharing.json"), encoding="utf-8"))
ROWS, M, K = D["rows"], D["measured"], len(D["rows"])
PERIOD = f'{D["year"]}-{D["from"][:5]} / {D["to"][:5]}'
T = {
    "en": dict(
        title="What sharing one machine buys",
        sub=f"real use, {PERIOD}: {len(D['sessions'])} sessions ran {D['jobs']} GPU jobs through one HotDesk on one server ({D['machine']}) in {D['hours']:.1f} hours",
        left="Cards in a job's hands", left_sub="share of the time, all 8 cards",
        right="Jobs take longer by", right_sub="time waiting for a card ÷ time running",
        x="sessions sharing the machine", alone="1 = a machine each",
        cap1="Each point: the jobs the sessions really ran, replayed together for every choice of that many sessions (mean; band = lowest to highest choice).",
        cap2=f"All {K} together, measured: cards in a job's hands {M['cards_held_pct']:.0f} % of the time, jobs {M['prolonged_pct']:.1f} % longer; "
             f"{M['jobs_that_waited']} of {D['jobs']} jobs waited at all, the longest {M['longest_wait_s'] / 60:.0f} min.",
        aria="Line charts: with 1 to {k} sessions sharing one machine the cards are in use {a:.0f} to {b:.0f} percent of the time and jobs take {c:.1f} to {d:.1f} percent longer"),
    "zh-CN": dict(
        title="几个会话共用一台机器，换来什么",
        sub=f"真实使用，{PERIOD}：{len(D['sessions'])} 个会话在一台服务器（{D['machine']}）上经同一个 HotDesk 跑了 {D['jobs']} 个用卡的任务，共 {D['hours']:.1f} 小时",
        left="显卡被任务占着的时间", left_sub="占全部时间的比例，8 张卡平均",
        right="任务被拖长了多少", right_sub="等卡的时间 ÷ 在卡上运行的时间",
        x="共用这台机器的会话数", alone="1 = 每个会话独占一台",
        cap1="每个点：把各会话真实跑过的任务按原样叠到一台机器上重放，取这么多个会话的每一种组合（线是平均，色带是最低到最高的组合）。",
        cap2=f"{K} 个会话一起用时的实测：显卡被占 {M['cards_held_pct']:.0f}% 的时间，任务被拖长 {M['prolonged_pct']:.1f}%；"
             f"{D['jobs']} 个任务里只有 {M['jobs_that_waited']} 个等过卡，最长等了 {M['longest_wait_s'] / 60:.0f} 分钟。",
        aria="折线图：1 到 {k} 个会话共用一台机器时，显卡被占用的时间从 {a:.0f}% 升到 {b:.0f}%，任务被拖长 {c:.1f}% 到 {d:.1f}%"),
}
# one series: the first slot of the palette the other README picture uses (checked on both backgrounds)
CSS = """
:root{--bg:#ffffff;--ink:#1f2328;--muted:#59636e;--line:#d1d9e0;--grid:#e6eaef;--s1:#257de0}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--ink:#f0f6fc;--muted:#9198a1;--line:#3d444d;--grid:#262c36;--s1:#338ced}}
text{font-family:-apple-system,"Segoe UI","Noto Sans","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;fill:var(--ink);font-size:13px}
.h{font-weight:650;font-size:16px}.p{font-weight:650;font-size:14px}.s{fill:var(--muted);font-size:12.5px}.v{font-weight:650;font-size:13px}
.outer{fill:var(--bg);stroke:var(--line);stroke-width:1.5}.grid{stroke:var(--grid);stroke-width:1}.axis{stroke:var(--line);stroke-width:1.2}
.band{fill:var(--s1);opacity:.16}.ln{fill:none;stroke:var(--s1);stroke-width:2;stroke-linejoin:round}.dot{fill:var(--s1);stroke:var(--bg);stroke-width:2}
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


def panel(o, x0, y0, w, h, key, ymax, title, sub, fmt, t):
    o.append(f'<text class="p" x="{x0 - 44}" y="{y0 - 34}">{esc(title)}</text>')
    o.append(f'<text class="s" x="{x0 - 44}" y="{y0 - 16}">{esc(sub)}</text>')
    for i in range(5):                                    # a recessive grid, five steps
        v = ymax * i / 4
        y = y0 + h - h * i / 4
        o.append(f'<line class="{"axis" if i == 0 else "grid"}" x1="{x0}" y1="{y:.1f}" x2="{x0 + w}" y2="{y:.1f}"/>')
        o.append(f'<text class="s" x="{x0 - 8}" y="{y + 4:.1f}" text-anchor="end">{fmt(v)}</text>')
    xs = [x0 + 36 + (w - 72) * i / max(1, K - 1) for i in range(K)]
    ys = lambda v: y0 + h - h * min(v, ymax) / ymax
    top = [(xs[i], ys(r[key]["max"])) for i, r in enumerate(ROWS)]
    bot = [(xs[i], ys(r[key]["min"])) for i, r in enumerate(ROWS)]
    o.append('<path class="band" d="M' + " L".join(f"{x:.1f},{y:.1f}" for x, y in top + bot[::-1]) + ' Z"/>')
    pts = [(xs[i], ys(r[key]["mean"])) for i, r in enumerate(ROWS)]
    o.append('<path class="ln" d="M' + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + '"/>')
    for i, (x, y) in enumerate(pts):
        o.append(f'<circle class="dot" cx="{x:.1f}" cy="{y:.1f}" r="5"/>')
        o.append(f'<text class="v" x="{x:.1f}" y="{y - 12:.1f}" text-anchor="middle">{fmt(ROWS[i][key]["mean"])}</text>')
        o.append(f'<text x="{x:.1f}" y="{y0 + h + 20}" text-anchor="middle">{ROWS[i]["n"]}</text>')
    o.append(f'<text class="s" x="{x0 + w / 2:.0f}" y="{y0 + h + 40}" text-anchor="middle">{esc(t["x"])}　·　{esc(t["alone"])}</text>')


def draw(lang):
    t = T[lang]
    pct0 = lambda v: f"{v:.0f}%"
    pct1 = lambda v: f"{v:.1f}%" if v else "0%"
    W = 1040
    caps = wrap(t["cap1"], W - 64, 12.5) + wrap(t["cap2"], W - 64, 12.5)
    H = 392 + 18 * len(caps)
    first, last = ROWS[0], ROWS[-1]
    aria = t["aria"].format(k=K, a=first["cards_held_pct"]["mean"], b=last["cards_held_pct"]["mean"], c=first["prolonged_pct"]["mean"], d=last["prolonged_pct"]["mean"])
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{esc(aria)}">',
         f"<style>{CSS}</style>",
         f'<rect class="outer" x="8" y="8" width="{W - 16}" height="{H - 16}" rx="14"/>',
         f'<text class="h" x="28" y="40">{esc(t["title"])}</text>',
         f'<text class="s" x="28" y="62">{esc(t["sub"])}</text>']
    y0, h = 134, 190
    panel(o, 96, y0, 400, h, "cards_held_pct", 100.0, t["left"], t["left_sub"], pct0, t)
    ymax = ceil_nice(max(1.0, max(r["prolonged_pct"]["max"] for r in ROWS)))
    panel(o, 600, y0, 400, h, "prolonged_pct", ymax, t["right"], t["right_sub"], pct1, t)
    for i, ln in enumerate(caps):
        o.append(f'<text class="s" x="28" y="{y0 + h + 72 + 18 * i}">{esc(ln)}</text>')
    o.append("</svg>")
    name = "sharing.svg" if lang == "en" else f"sharing.{lang}.svg"
    with open(os.path.join(ROOT, "docs", "img", name), "w", encoding="utf-8") as f:
        f.write("\n".join(o) + "\n")
    return name


def rng(d, digits):
    return f"{d['min']:.{digits}f}-{d['max']:.{digits}f}"


def block(lang):
    """The text under the chart in the README: one row per number of sessions."""
    en = lang == "en"
    rows = []
    for r in ROWS:
        n, c, p = r["n"], r["cards_held_pct"], r["prolonged_pct"]
        who = (f"{n} (a machine each)" if n == 1 else f"{n} (as it ran)" if n == K else str(n)) if en else \
              (f"{n}（每个独占一台）" if n == 1 else f"{n}（当时的实际情况）" if n == K else str(n))
        if n == K:
            cc = f"{c['mean']:.0f} %, measured {M['cards_held_pct']:.0f} %" if en else f"{c['mean']:.0f}%，实测 {M['cards_held_pct']:.0f}%"
            pp = f"{p['mean']:.1f} %, measured {M['prolonged_pct']:.1f} %" if en else f"{p['mean']:.1f}%，实测 {M['prolonged_pct']:.1f}%"
        else:
            cc = f"{c['mean']:.0f} % ({rng(c, 0)} %)" if en else f"{c['mean']:.0f}%（{rng(c, 0)}%）"
            pp = ("0 %" if p["max"] == 0 else f"{p['mean']:.1f} % ({rng(p, 1)} %)") if en else ("0%" if p["max"] == 0 else f"{p['mean']:.1f}%（{rng(p, 1)}%）")
        rows.append(f"| {who} | {cc} | {pp} |")
    mix = "; ".join(f"{s['id']}: {s['jobs']} jobs" for s in D["sessions"]) if en else "；".join(f"{s['id']}：{s['jobs']} 个任务" for s in D["sessions"])
    if en:
        return "\n".join([
            "![What sharing one machine buys: the cards are used more, the jobs take slightly longer](docs/img/sharing.svg)",
            "",
            f"Measured in real use ({PERIOD}, one server with {D['machine']}, {D['hours']:.1f} hours): {len(D['sessions'])} sessions optimising LLM inference -",
            f"model servers on four cards, kernel tests on one to eight - ran {D['jobs']} GPU jobs through one HotDesk ({mix}).",
            "",
            "| sessions sharing the machine | cards in a job's hands (share of the time) | jobs take longer by |",
            "|---|---|---|"] + rows + [
            "",
            "\"Takes longer\" is the time jobs waited for a card as a share of the time they ran. Each row replays the jobs the sessions",
            "really ran, for every choice of that many sessions (mean, lowest-highest); the last row is checked against what was",
            f"measured. {M['jobs_that_waited']} of the {D['jobs']} jobs waited at all, the longest {M['longest_wait_s'] / 60:.0f} minutes. How full a machine may get:",
            "[Running, stopping and upgrading](docs/operations.md)."])
    return "\n".join([
        "![几个会话共用一台机器换来什么：显卡用得更满，任务只慢一点](docs/img/sharing.zh-CN.svg)",
        "",
        f"真实使用里量的（{PERIOD}，一台 {D['machine']} 的服务器，{D['hours']:.1f} 小时）：{len(D['sessions'])} 个做大模型推理优化的会话——4 卡的模型服务、1 到 8 卡的 kernel 测试——",
        f"经同一个 HotDesk 跑了 {D['jobs']} 个用卡的任务（{mix}）。",
        "",
        "| 共用这台机器的会话数 | 显卡被任务占着的时间 | 任务被拖长 |",
        "|---|---|---|"] + rows + [
        "",
        "“被拖长”= 任务等卡的时间 ÷ 它在卡上运行的时间。每一行都是把各会话真实跑过的任务叠到一台机器上重放，取这么多个会话的每一种组合（平均，括号里是最低–最高）；",
        f"最后一行和实测对过。{D['jobs']} 个任务里只有 {M['jobs_that_waited']} 个等过卡，最长等了 {M['longest_wait_s'] / 60:.0f} 分钟。一台机器能放多满，见[运行、停止和升级](docs/zh-CN/operations.md)。"])


def rewrite(readme, lang):
    path = os.path.join(ROOT, readme)
    s = open(path, encoding="utf-8").read()
    a, b = "<!-- sharing:begin (written by tools/make_sharing_chart.py) -->", "<!-- sharing:end -->"
    if a not in s:
        return False
    i, j = s.index(a) + len(a), s.index(b)
    open(path, "w", encoding="utf-8").write(s[:i] + "\n" + block(lang) + "\n" + s[j:])
    return True


if __name__ == "__main__":
    for lang, readme in (("en", "README.md"), ("zh-CN", "README.zh-CN.md")):
        print("wrote docs/img/" + draw(lang), "| README block:", "rewritten" if rewrite(readme, lang) else "no markers in " + readme)
