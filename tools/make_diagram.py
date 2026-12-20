#!/usr/bin/env python3
"""Draw the README picture "how HotDesk runs on a server" in both languages.

    python3 tools/make_diagram.py        ->  docs/img/how-it-runs.svg, docs/img/how-it-runs.zh-CN.svg

Top: the real cards and which job is on each. Middle: HotDesk, with the jobs that wait for cards.
Bottom: the containers; for every command the eight cards as that command sees them (its own
numbering from 0) and which real cards it landed on. One SVG per language, same layout; colours
follow the reader's light / dark setting.
"""
import html
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "img")
T = {
    "zh-CN": dict(
        server="一台 GPU 服务器", sketch="示意图：8 张卡、3 个容器、4 个 agent",
        real="实体显卡", real_sub="8 张，真的硬件", card="显卡 {}",
        hd="HotDesk", hd_sub="门 + 等卡的队", nowait="等的时候不占卡；哪 4 张先空出来就用哪 4 张", waits="{} 在等 4 张空卡",
        rule1="每条命令开始用显卡时先到这里：空卡够它要的张数就放行，用的就是这几张；不够就先等着，够了自动继续。",
        rule2="放行之后任务直接在卡上算，不再经过 HotDesk；算完，卡自动收回给下一个。import、配置、编译都不占卡。",
        c="容器 {}", unchanged="镜像、程序、环境变量都不用改", sees="这条命令看到的 8 张卡",
        uses="用它的 {} → 实体卡 {}", running="在算",
        want="要 4 张卡，现在一张空的也没有", queued="先等着，卡够了自动继续",
        same="同一个容器里的两个 agent：各自的命令是各自的任务，不用互相商量谁用哪张",
        two="同一个 agent 并行发的两条命令，也是两个任务",
        foot="每条命令看到的都是 8 张“空着”的卡，都从 0 开始编号：那是它自己的编号，不是实体卡的编号；别人在用的卡，在它眼里也是空的。",
        flag_cap="起容器时唯一多出来的参数"),
    "en": dict(
        server="One GPU server", sketch="sketch: 8 cards, 3 containers, 4 agents",
        real="Real cards", real_sub="8, the hardware", card="Card {}",
        hd="HotDesk", hd_sub="gate + queue", nowait="holds no card meanwhile; takes the first 4 that become free", waits="{} waits for 4 free cards",
        rule1="Every command comes here when it starts on the GPU: enough free cards for it - go on with those; not enough - wait until there are.",
        rule2="Once let through, a job computes directly on the card, not via HotDesk; when it is done, the card goes to the next one.",
        rule3="Import, configuration and compilation never hold a card.",
        c="Container {}", unchanged="image, programs, environment: unchanged", sees="the 8 cards this command sees",
        uses="its {} → real {}", running="computing",
        want="needs 4 cards: none is free now", queued="waits, goes on by itself",
        same="Two agents in one container: each one's command is a job of its own; they need not agree on who uses which card",
        two="Two commands that one agent issues in parallel are two jobs as well",
        foot="Every command sees 8 idle cards numbered from 0 (its own numbering, not the real cards'); cards used by other jobs look idle to it too.",
        flag_cap="the one extra option when a container is started"),
}
# job colours: the first four slots of a palette checked for colour-blind separation on both backgrounds;
# every coloured mark also carries the job's letter, so nothing depends on colour alone
CSS = """
:root{--bg:#ffffff;--ink:#1f2328;--muted:#59636e;--line:#d1d9e0;--box:#f6f8fa;--acc:#0969da;--accbg:#ddf4ff;
--j1:#257de0;--j2:#f47230;--j3:#00b894;--j4:#f2a600;--on4:#0b0b0b}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--ink:#f0f6fc;--muted:#9198a1;--line:#3d444d;--box:#151b23;--acc:#4493f8;--accbg:#121d2f;
--j1:#338ced;--j2:#e76624;--j3:#00a888;--j4:#d28e05;--on4:#ffffff}}
text{font-family:-apple-system,"Segoe UI","Noto Sans","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;fill:var(--ink);font-size:14px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;font-size:13px}
.h{font-weight:650;font-size:15px}.s{fill:var(--muted);font-size:12.5px}.t{font-size:12.5px}
.box{fill:var(--box);stroke:var(--line);stroke-width:1.2}.outer{fill:var(--bg);stroke:var(--line);stroke-width:1.5}
.hd{fill:var(--accbg);stroke:var(--acc);stroke-width:1.6}.acc{fill:var(--acc);font-weight:650}
.pill{fill:var(--bg);stroke:var(--line)}.slot{fill:var(--bg);stroke:var(--line);stroke-dasharray:3 3}
.sq{fill:var(--bg);stroke:var(--line)}.sqt{fill:var(--muted);font-size:11px}
.sqw{fill:none;stroke:var(--ink);stroke-width:1.4;stroke-dasharray:3 2.5}.sqwt{fill:var(--ink);font-size:11px;font-weight:700}
.waitc{fill:var(--bg);stroke:var(--ink);stroke-width:1.2;stroke-dasharray:4 3}.waitt{font-size:12px;font-weight:650}
.f1{fill:var(--j1)}.f2{fill:var(--j2)}.f3{fill:var(--j3)}.f4{fill:var(--j4)}
.on{fill:#ffffff;font-size:11px;font-weight:700}.on4{fill:var(--on4);font-size:11px;font-weight:700}
.link{stroke:var(--line);stroke-width:1.2}.arr{stroke:var(--acc);stroke-width:1.8;fill:none}
.gate{fill:var(--accbg);stroke:var(--acc);stroke-width:1.6}
"""


def esc(s):
    return html.escape(s, quote=False)


def tw(text, size=12.0):
    """Rough width of a text in pixels (CJK characters are square, the rest about half as wide)."""
    return sum(size * (1.0 if ord(c) > 0x2E7F else 0.56) for c in text)


def wrap(text, width, size):
    """Split a text into lines no wider than ``width`` pixels (at spaces; between characters for CJK)."""
    lines, cur = [], ""
    for tok in (text.split(" ") if " " in text and tw(text, size) / len(text) < size * 0.8 else list(text)):
        sep = " " if (" " in text and cur and tw(text, size) / len(text) < size * 0.8) else ""
        if cur and tw(cur + sep + tok, size) > width:
            lines.append(cur)
            cur = tok
        else:
            cur += sep + tok
    return lines + ([cur] if cur else [])


def draw(lang):
    t = T[lang]
    W, H = 1040, 760
    X0, CW, GAP = 150, 104, 6                            # the eight card columns
    cx = [X0 + i * (CW + GAP) for i in range(8)]
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{esc(t["server"])}: HotDesk">',
         f"<style>{CSS}</style>",
         '<defs><marker id="a" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="var(--acc)"/></marker></defs>',
         f'<rect class="outer" x="8" y="8" width="{W - 16}" height="{H - 16}" rx="14"/>',
         f'<text class="h" x="28" y="38">{esc(t["server"])}</text>',
         f'<text class="s" x="{28 + tw(t["server"], 15.6) + 18:.0f}" y="38">{esc(t["sketch"])}</text>']

    def badge(x, y, letter, k):
        """A small square in the job's colour with its letter."""
        o.append(f'<rect class="f{k}" x="{x}" y="{y - 13}" width="18" height="18" rx="4"/>')
        o.append(f'<text class="{"on4" if k == 4 else "on"}" x="{x + 9}" y="{y}" text-anchor="middle">{letter}</text>')

    def waitchip(x, y, text):
        w = 14 + tw(text, 12.4)
        o.append(f'<rect class="waitc" x="{x}" y="{y - 14}" width="{w:.0f}" height="20" rx="10"/>')
        o.append(f'<text class="waitt" x="{x + 7}" y="{y}">{esc(text)}</text>')
        return w

    # ---- the real cards: who is on which --------------------------------------------------------
    on_card = [("A", 1, "bench.py"), ("A", 1, "bench.py"), ("B", 2, "tp4.py"), ("B", 2, "tp4.py"), ("B", 2, "tp4.py"), ("B", 2, "tp4.py"),
               ("C", 3, "ktest"), ("C", 4, "tune.py")]
    o.append(f'<text class="h" x="28" y="84">{esc(t["real"])}</text>')
    o.append(f'<text class="s" x="28" y="103">{esc(t["real_sub"])}</text>')
    for i, (letter, k, cmd) in enumerate(on_card):
        o.append(f'<rect class="box" x="{cx[i]}" y="56" width="{CW}" height="70" rx="9"/>')
        o.append(f'<text x="{cx[i] + 10}" y="78" style="font-weight:650;font-size:13.5px">{esc(t["card"].format(i))}</text>')
        badge(cx[i] + 10, 108, letter, k)
        o.append(f'<text class="mono" x="{cx[i] + 33}" y="108" style="font-size:12px">{esc(cmd)}</text>')
        o.append(f'<line class="link" x1="{cx[i] + CW / 2}" y1="126" x2="{cx[i] + CW / 2}" y2="166"/>')
    # ---- HotDesk: the gate and the queue of every card ---------------------------------------------
    rules = [ln for k in ("rule1", "rule2", "rule3") if t.get(k) for ln in wrap(t[k], W - 84, 12.5)]
    band_h = 86 + 18 * len(rules)
    o.append(f'<rect class="hd" x="28" y="150" width="{W - 44}" height="{band_h}" rx="10"/>')
    o.append(f'<text class="h acc" x="42" y="184">{esc(t["hd"])}</text>')
    o.append(f'<text class="s" x="42" y="203">{esc(t["hd_sub"])}</text>')
    # one waiting line for the machine: the 4-card job of agent D waits until four cards are free
    o.append(f'<rect class="slot" x="{cx[0]}" y="166" width="{cx[7] + CW - cx[0]}" height="46" rx="8"/>')
    waitchip(cx[0] + 14, 194, t["waits"].format("D"))
    o.append(f'<text class="s" x="{cx[0] + 14 + tw(t["waits"].format("D"), 12.4) + 14 + 14:.0f}" y="194">{esc(t["nowait"])}</text>')
    for k, ln in enumerate(rules):
        o.append(f'<text class="t" x="42" y="{236 + 18 * k}">{esc(ln)}</text>')
    y0 = 150 + band_h + 34                               # top of the containers

    # ---- the containers ---------------------------------------------------------------------------
    def strip(x, y, used, k, letter, waiting=False):
        """The eight cards as a command sees them; the ones it uses in its colour."""
        for i in range(8):
            sx = x + i * 23
            if i in used and waiting:
                o.append(f'<rect class="sqw" x="{sx}" y="{y}" width="20" height="20" rx="4"/>')
                o.append(f'<text class="sqwt" x="{sx + 10}" y="{y + 14}" text-anchor="middle">{i}</text>')
            elif i in used:
                o.append(f'<rect class="f{k}" x="{sx}" y="{y}" width="20" height="20" rx="4"/>')
                o.append(f'<text class="{"on4" if k == 4 else "on"}" x="{sx + 10}" y="{y + 14}" text-anchor="middle">{i}</text>')
            else:
                o.append(f'<rect class="sq" x="{sx}" y="{y}" width="20" height="20" rx="4"/>')
                o.append(f'<text class="sqt" x="{sx + 10}" y="{y + 14}" text-anchor="middle">{i}</text>')

    def command(x, y, letter, k, cmd, used, real, waiting=False):
        """One command of an agent: what it runs, the cards it sees, where it landed. Returns the height used."""
        if waiting:
            o.append(f'<rect class="sqw" x="{x}" y="{y - 13}" width="18" height="18" rx="4"/>')
            o.append(f'<text class="sqwt" x="{x + 9}" y="{y}" text-anchor="middle">{letter}</text>')
        else:
            badge(x, y, letter, k)
        o.append(f'<text class="mono" x="{x + 25}" y="{y}">{esc(cmd)}</text>')
        o.append(f'<text class="s" x="{x}" y="{y + 22}">{esc(t["sees"])}</text>')
        strip(x, y + 30, used, k, letter, waiting)
        if waiting:
            o.append(f'<text class="t" x="{x}" y="{y + 70}">{esc(t["want"])}</text>')
            waitchip(x, y + 94, t["queued"])
            return 106
        mine = "、".join(map(str, used)) if lang == "zh-CN" else ", ".join(map(str, used))
        if len(used) > 2:
            mine = f"{used[0]}–{used[-1]}" if lang == "zh-CN" else f"{used[0]}-{used[-1]}"
        o.append(f'<text class="t" x="{x}" y="{y + 70}">{esc(t["uses"].format(mine, real))}　<tspan class="s">{esc(t["running"])}</tspan></text>')
        return 82

    def agent(x, y, name):
        w = 18 + tw(name, 13.5)
        o.append(f'<rect class="pill" x="{x}" y="{y}" width="{w:.0f}" height="24" rx="12"/>')
        o.append(f'<text x="{x + 9}" y="{y + 17}" style="font-size:13px;font-weight:600">{esc(name)}</text>')

    def container(x, w, n, h):
        o.append(f'<rect class="box" x="{x}" y="{y0}" width="{w}" height="{h}" rx="10"/>')
        o.append(f'<text class="h" x="{x + 14}" y="{y0 + 25}">{esc(t["c"].format(n))}</text>')
        if n == 1:                                       # (said once: the narrow boxes have no room for it)
            o.append(f'<text class="s" x="{x + 14 + tw(t["c"].format(n), 15.6) + 12:.0f}" y="{y0 + 25}">{esc(t["unchanged"])}</text>')
        o.append(f'<path class="arr" d="M{x + w / 2},{y0 - 2} L{x + w / 2},{y0 - 28}" marker-end="url(#a)"/>')

    two, same = wrap(t["two"], 234, 12.5), wrap(t["same"], 418, 12.5)
    CH = 284 + 17 * max(len(two), len(same))
    container(28, 446, 1, CH)
    agent(42, y0 + 40, "Agent A · Claude Code")
    command(42, y0 + 92, "A", 1, "python bench.py", [0, 1], "0、1" if lang == "zh-CN" else "0, 1")
    agent(262, y0 + 40, "Agent B · Codex")
    command(262, y0 + 92, "B", 2, "python tp4.py", [0, 1, 2, 3], "2–5" if lang == "zh-CN" else "2-5")
    for k, ln in enumerate(same):
        o.append(f'<text class="s" x="42" y="{y0 + 288 + 17 * k}">{esc(ln)}</text>')
    container(486, 262, 2, CH)
    agent(500, y0 + 40, "Agent C · Gemini CLI")
    command(500, y0 + 92, "C", 3, "./ktest", [0], "6")
    command(500, y0 + 190, "C", 4, "python tune.py", [0], "7")
    for k, ln in enumerate(two):
        o.append(f'<text class="s" x="500" y="{y0 + 288 + 17 * k}">{esc(ln)}</text>')
    container(760, 264, 3, CH)
    agent(774, y0 + 40, "Agent D · Claude Code")
    command(774, y0 + 92, "D", 0, "python eval.py", [0, 1, 2, 3], "", waiting=True)
    yf = y0 + CH + 24
    for k, ln in enumerate(wrap(t["foot"], W - 48, 12.5)):
        o.append(f'<text class="t" x="28" y="{yf + 18 * k}">{esc(ln)}</text>')
    yf += 18 * len(wrap(t["foot"], W - 48, 12.5)) + 14
    # ---- the one changed option -------------------------------------------------------------------
    o.append(f'<text class="s" x="28" y="{yf}">{esc(t["flag_cap"])}</text>')
    o.append(f'<rect class="gate" x="28" y="{yf + 10}" width="{W - 44}" height="36" rx="8"/>')
    o.append(f'<text class="mono" x="44" y="{yf + 33}">docker run  …  <tspan style="font-weight:700;fill:var(--acc)">--security-opt seccomp=/run/hotdesk/seccomp.json</tspan>  …</text>')
    total = yf + 64
    o[0] = o[0].replace(f'viewBox="0 0 {W} {H}" width="{W}" height="{H}"', f'viewBox="0 0 {W} {total}" width="{W}" height="{total}"')
    o[3] = f'<rect class="outer" x="8" y="8" width="{W - 16}" height="{total - 16}" rx="14"/>'
    o.append("</svg>")
    return "\n".join(o) + "\n"


os.makedirs(OUT, exist_ok=True)
for lang, name in (("en", "how-it-runs.svg"), ("zh-CN", "how-it-runs.zh-CN.svg")):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        f.write(draw(lang))
    print("wrote", os.path.join("docs", "img", name))
