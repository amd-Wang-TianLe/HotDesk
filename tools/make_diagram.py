#!/usr/bin/env python3
"""Draw the README picture "how HotDesk runs on a server" in both languages.

    python3 tools/make_diagram.py        ->  docs/img/how-it-runs.svg, docs/img/how-it-runs.zh-CN.svg

Three layers, top to bottom. What every agent sees: a whole 8-card server of its own, idle, numbered
from 0 (three containers; the first holds two agents). HotDesk in the middle: which jobs are on the
cards now, which wait in the queue, and who goes next when cards become free. The real cards at the
bottom. The example asks for 16 cards on a machine of 8: two 4-card jobs of the two agents in
container 1 are on the cards, the 4-card jobs of containers 2 and 3 wait. One SVG per language, same
layout; colours follow the reader's light / dark setting.
"""
import html
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "img")
T = {
    "zh-CN": dict(
        title="HotDesk 在一台服务器上怎么运行", sketch="示意：8 张实体卡；4 个 agent 各要 4 张卡，一共要 16 张",
        l1="每个 agent 看到的（虚拟的）", l1_sub="一整台空着的 8 卡服务器，卡号从 0 开始",
        c="容器 {}", need8="要用 8 张卡：两个 agent 各 4 张", need4="要用 4 张卡",
        sees="它看到的 8 张卡", mine="用它的 0–3 号",
        run="在算 → 实体卡 {}", wait="排队第 {} 位：等着，不占卡",
        same="两个 agent 都写“第 0–3 张卡”，落在不同的实体卡上，不用互相商量",
        hd="HotDesk", hd_sub="中间这一层：把每个 agent 的“我的 8 卡服务器”排到 8 张实体卡上",
        now="现在在卡上", on="实体卡 {}", queue="在排队", q_sub="先来的先上；等的时候不占卡", wants="{} 要 4 张",
        next="接下来", lane="实体卡 {}", t_now="现在", then_c="A 算完，排第 1 的 C 上这 4 张", then_d="B 算完，D 上这 4 张",
        rule="任务真正开始用显卡的那一下才到这里：空卡够就放行，不够就排队，轮到了自动继续。思考、编译不到这里，不占卡。",
        real="实体显卡", real_sub="真实的 8 张", card="显卡 {}",
        flag_cap="起容器时唯一多出来的参数（镜像、程序、环境变量都不用改）"),
    "en": dict(
        title="How HotDesk runs on a server", sketch="sketch: 8 real cards; 4 agents want 4 cards each, 16 in all",
        l1="What every agent sees (virtual)", l1_sub="a whole 8-card server of its own, idle, numbered from 0",
        c="Container {}", need8="needs 8 cards: two agents, 4 each", need4="needs 4 cards",
        sees="the 8 cards it sees", mine="uses its 0-3",
        run="computing → real cards {}", wait="{} in queue: holds no card",
        same="Both agents write \"cards 0-3\" and land on different real cards; they need not agree on anything",
        hd="HotDesk", hd_sub="the layer in between: puts every agent's \"my 8-card server\" onto the 8 real cards",
        now="On the cards now", on="real cards {}", queue="In the queue", q_sub="first come, first served", wants="{} wants 4",
        next="What happens next", lane="real {}", t_now="now", then_c="then C (1st in queue)", then_d="then D",
        rule="A job comes here only at the moment it really starts on the GPU: enough free cards - go on; not enough - queue, and continue by itself when its turn comes. Thinking and compiling never come here and hold no card.",
        real="Real cards", real_sub="the hardware", card="Card {}",
        flag_cap="the one extra option when a container is started (image, programs, environment: unchanged)"),
}
ORD = {"zh-CN": ("1", "2"), "en": ("1st", "2nd")}
# job colours: the first four slots of a palette checked for colour-blind separation on both backgrounds;
# every coloured mark also carries the job's letter, so nothing depends on colour alone
CSS = """
:root{--bg:#ffffff;--ink:#1f2328;--muted:#59636e;--line:#d1d9e0;--box:#f6f8fa;--acc:#0969da;--accbg:#ddf4ff;
--j1:#257de0;--j2:#f47230;--j3:#00b894;--j4:#f2a600;--on4:#0b0b0b}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--ink:#f0f6fc;--muted:#9198a1;--line:#3d444d;--box:#151b23;--acc:#4493f8;--accbg:#121d2f;
--j1:#338ced;--j2:#e76624;--j3:#00a888;--j4:#d28e05;--on4:#ffffff}}
text{font-family:-apple-system,"Segoe UI","Noto Sans","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;fill:var(--ink);font-size:14px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;font-size:13px}
.h{font-weight:650;font-size:15px}.s{fill:var(--muted);font-size:12.5px}.t{font-size:12.5px}.b{font-weight:650;font-size:12.5px}
.box{fill:var(--box);stroke:var(--line);stroke-width:1.2}.outer{fill:var(--bg);stroke:var(--line);stroke-width:1.5}
.hd{fill:var(--accbg);stroke:var(--acc);stroke-width:1.6}.acc{fill:var(--acc);font-weight:650}.inner{fill:var(--bg);stroke:var(--line);stroke-width:1}
.pill{fill:var(--bg);stroke:var(--line)}
.sq{fill:var(--bg);stroke:var(--line)}.sqt{fill:var(--muted);font-size:11px}
.f1{fill:var(--j1)}.f2{fill:var(--j2)}.f3{fill:var(--j3)}.f4{fill:var(--j4)}
.w1{fill:var(--bg);stroke:var(--j1)}.w2{fill:var(--bg);stroke:var(--j2)}.w3{fill:var(--bg);stroke:var(--j3)}.w4{fill:var(--bg);stroke:var(--j4)}
.w1,.w2,.w3,.w4{stroke-width:1.8;stroke-dasharray:4 3}
.on{fill:#ffffff;font-size:11px;font-weight:700}.on4{fill:var(--on4);font-size:11px;font-weight:700}.onw{font-size:11px;font-weight:700}
.link{stroke:var(--line);stroke-width:1.2}.arr{stroke:var(--acc);stroke-width:1.8;fill:none}.nowl{stroke:var(--ink);stroke-width:1.4;stroke-dasharray:2 3}
.gate{fill:var(--accbg);stroke:var(--acc);stroke-width:1.6}
"""


def esc(s):
    return html.escape(s, quote=False)


def tw(text, size=12.0):
    """Rough width of a text in pixels (CJK characters are square, the rest about half as wide)."""
    return sum(size * (1.0 if ord(c) > 0x2E7F else 0.56) for c in text)


def wrap(text, width, size):
    """Split a text into lines no wider than ``width`` pixels (at spaces; between characters for CJK)."""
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


def draw(lang):
    t = T[lang]
    W = 1040
    o = ["", f"<style>{CSS}</style>",
         '<defs><marker id="a" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="var(--acc)"/></marker></defs>',
         "",
         f'<text class="h" x="28" y="38">{esc(t["title"])}</text>',
         f'<text class="s" x="{28 + tw(t["title"], 15.6) + 18:.0f}" y="38">{esc(t["sketch"])}</text>']

    def badge(x, y, letter, k, waiting=False):
        """A small square with the job's letter: filled in its colour when the job is on cards, outlined when it waits."""
        if waiting:
            o.append(f'<rect class="w{k}" x="{x}" y="{y - 13}" width="18" height="18" rx="4"/>')
            o.append(f'<text class="onw" x="{x + 9}" y="{y}" text-anchor="middle">{letter}</text>')
        else:
            o.append(f'<rect class="f{k}" x="{x}" y="{y - 13}" width="18" height="18" rx="4"/>')
            o.append(f'<text class="{"on4" if k == 4 else "on"}" x="{x + 9}" y="{y}" text-anchor="middle">{letter}</text>')

    def strip(x, y, k, waiting):
        """The eight cards as an agent sees them: its own 0-3 in its colour (outlined while it waits), the rest idle."""
        for i in range(8):
            sx = x + i * 23
            if i < 4:
                o.append(f'<rect class="{"w" if waiting else "f"}{k}" x="{sx}" y="{y}" width="20" height="20" rx="4"/>')
                o.append(f'<text class="{"onw" if waiting else "on4" if k == 4 else "on"}" x="{sx + 10}" y="{y + 14}" text-anchor="middle">{i}</text>')
            else:
                o.append(f'<rect class="sq" x="{sx}" y="{y}" width="20" height="20" rx="4"/>')
                o.append(f'<text class="sqt" x="{sx + 10}" y="{y + 14}" text-anchor="middle">{i}</text>')

    def agent(x, y, name, letter, k, cmd, state, waiting):
        """One agent: who it is, its command, the server it sees, and what became of its job."""
        w = 18 + tw(name, 13.5)
        o.append(f'<rect class="pill" x="{x}" y="{y}" width="{w:.0f}" height="24" rx="12"/>')
        o.append(f'<text x="{x + 9}" y="{y + 17}" style="font-size:13px;font-weight:600">{esc(name)}</text>')
        badge(x, y + 52, letter, k, waiting)
        o.append(f'<text class="mono" x="{x + 25}" y="{y + 52}">{esc(cmd)}</text>')
        o.append(f'<text class="s" x="{x}" y="{y + 74}">{esc(t["sees"])}　·　{esc(t["mine"])}</text>')
        strip(x, y + 82, k, waiting)
        for i, ln in enumerate(wrap(state, 216, 12.5)):
            o.append(f'<text class="b" x="{x}" y="{y + 122 + 16 * i}">{esc(ln)}</text>')

    # ---- 1. what every agent sees: a server of its own -------------------------------------------------
    o.append(f'<text class="h" x="28" y="76">{esc(t["l1"])}</text>')
    o.append(f'<text class="s" x="{28 + tw(t["l1"], 15.6) + 14:.0f}" y="76">{esc(t["l1_sub"])}</text>')
    y0, CH = 90, 232
    rng = (lambda a, b: f"{a}–{b}") if lang == "zh-CN" else (lambda a, b: f"{a}-{b}")
    boxes = ((28, 470, 1, t["need8"]), (510, 246, 2, t["need4"]), (768, 246, 3, t["need4"]))
    for x, w, n, need in boxes:
        o.append(f'<rect class="box" x="{x}" y="{y0}" width="{w}" height="{CH}" rx="10"/>')
        o.append(f'<text class="h" x="{x + 14}" y="{y0 + 25}">{esc(t["c"].format(n))}</text>')
        o.append(f'<text class="s" x="{x + 14 + tw(t["c"].format(n), 15.6) + 10:.0f}" y="{y0 + 25}">{esc(need)}</text>')
        o.append(f'<path class="arr" d="M{x + w / 2},{y0 + CH + 2} L{x + w / 2},{y0 + CH + 30}" marker-end="url(#a)"/>')
    agent(42, y0 + 40, "Agent A · Claude Code", "A", 1, "python tp4.py", t["run"].format(rng(0, 3)), False)
    agent(272, y0 + 40, "Agent B · Codex", "B", 2, "python tp4.py", t["run"].format(rng(4, 7)), False)
    for i, ln in enumerate(wrap(t["same"], 440, 12.5)):
        o.append(f'<text class="s" x="42" y="{y0 + 196 + 16 * i}">{esc(ln)}</text>')
    agent(524, y0 + 40, "Agent C · Gemini CLI", "C", 3, "./ktest --tp 4", t["wait"].format(ORD[lang][0]), True)
    agent(782, y0 + 40, "Agent D · Claude Code", "D", 4, "python eval.py", t["wait"].format(ORD[lang][1]), True)

    # ---- 2. HotDesk: who is on the cards, who waits, who goes next ---------------------------------------
    yh = y0 + CH + 34
    rule = wrap(t["rule"], W - 84, 12.5)
    HH = 190 + 18 * len(rule)
    o.append(f'<rect class="hd" x="28" y="{yh}" width="{W - 56}" height="{HH}" rx="10"/>')
    o.append(f'<text class="h acc" x="42" y="{yh + 26}">{esc(t["hd"])}</text>')
    o.append(f'<text class="s" x="{42 + tw(t["hd"], 15.6) + 10:.0f}" y="{yh + 26}">{esc(t["hd_sub"])}</text>')
    # on the cards now
    px, pw = 42, 200
    o.append(f'<rect class="inner" x="{px}" y="{yh + 40}" width="{pw}" height="112" rx="8"/>')
    o.append(f'<text class="b" x="{px + 12}" y="{yh + 62}">{esc(t["now"])}</text>')
    for i, (letter, k, cards) in enumerate((("A", 1, rng(0, 3)), ("B", 2, rng(4, 7)))):
        badge(px + 12, yh + 92 + 30 * i, letter, k)
        o.append(f'<text class="t" x="{px + 38}" y="{yh + 92 + 30 * i}">{esc(t["on"].format(cards))}</text>')
    # the queue
    qx, qw = px + pw + 14, 250
    o.append(f'<rect class="inner" x="{qx}" y="{yh + 40}" width="{qw}" height="112" rx="8"/>')
    o.append(f'<text class="b" x="{qx + 12}" y="{yh + 62}">{esc(t["queue"])}</text>')
    o.append(f'<text class="s" x="{qx + 12 + tw(t["queue"], 12.5) + 8:.0f}" y="{yh + 62}" style="font-size:11.5px">{esc(t["q_sub"])}</text>')
    for i, (letter, k) in enumerate((("C", 3), ("D", 4))):
        o.append(f'<text class="b" x="{qx + 12}" y="{yh + 92 + 30 * i}">{i + 1}</text>')
        badge(qx + 30, yh + 92 + 30 * i, letter, k, True)
        o.append(f'<text class="t" x="{qx + 56}" y="{yh + 92 + 30 * i}">{esc(t["wants"].format(letter))}</text>')
    # what happens next: the two halves of the machine over time
    tx, twid = qx + qw + 14, W - 42 - (qx + qw + 14)
    o.append(f'<rect class="inner" x="{tx}" y="{yh + 40}" width="{twid}" height="112" rx="8"/>')
    o.append(f'<text class="b" x="{tx + 12}" y="{yh + 62}">{esc(t["next"])}</text>')
    lane_x = tx + 12 + max(tw(t["lane"].format(rng(0, 3)), 12.5), tw(t["lane"].format(rng(4, 7)), 12.5)) + 10
    lane_w = tx + twid - 12 - lane_x
    now_x = lane_x + lane_w * 0.16
    for i, (cards, a, ka, b, kb, frac, note) in enumerate(((rng(0, 3), "A", 1, "C", 3, 0.42, t["then_c"]), (rng(4, 7), "B", 2, "D", 4, 0.62, t["then_d"]))):
        ly = yh + 74 + 38 * i
        o.append(f'<text class="t" x="{tx + 12}" y="{ly + 15}">{esc(t["lane"].format(cards))}</text>')
        cut = lane_x + lane_w * frac
        o.append(f'<rect class="f{ka}" x="{lane_x:.1f}" y="{ly}" width="{cut - lane_x - 2:.1f}" height="22" rx="4"/>')
        o.append(f'<text class="{"on4" if ka == 4 else "on"}" x="{lane_x + 9:.1f}" y="{ly + 15}">{a}</text>')
        o.append(f'<rect class="w{kb}" x="{cut + 1:.1f}" y="{ly + 1}" width="{lane_x + lane_w - cut - 2:.1f}" height="20" rx="4"/>')
        o.append(f'<text class="onw" x="{cut + 9:.1f}" y="{ly + 15}">{b}</text>')
        o.append(f'<text class="s" x="{cut + 24:.1f}" y="{ly + 15}" style="font-size:11.5px">{esc(note)}</text>')
    o.append(f'<line class="nowl" x1="{now_x:.1f}" y1="{yh + 68}" x2="{now_x:.1f}" y2="{yh + 138}"/>')
    o.append(f'<text class="s" x="{now_x:.1f}" y="{yh + 150}" text-anchor="middle" style="font-size:11.5px">{esc(t["t_now"])}</text>')
    for i, ln in enumerate(rule):
        o.append(f'<text class="t" x="42" y="{yh + 176 + 18 * i}">{esc(ln)}</text>')

    # ---- 3. the real cards ---------------------------------------------------------------------------------
    yr = yh + HH + 34
    X0, CW, GAP = 150, 104, 6
    cx = [X0 + i * (CW + GAP) for i in range(8)]
    o.append(f'<text class="h" x="28" y="{yr + 28}">{esc(t["real"])}</text>')
    o.append(f'<text class="s" x="28" y="{yr + 47}">{esc(t["real_sub"])}</text>')
    for i in range(8):
        letter, k = ("A", 1) if i < 4 else ("B", 2)
        o.append(f'<line class="link" x1="{cx[i] + CW / 2}" y1="{yh + HH}" x2="{cx[i] + CW / 2}" y2="{yr}"/>')
        o.append(f'<rect class="box" x="{cx[i]}" y="{yr}" width="{CW}" height="62" rx="9"/>')
        o.append(f'<text x="{cx[i] + 10}" y="{yr + 22}" style="font-weight:650;font-size:13.5px">{esc(t["card"].format(i))}</text>')
        badge(cx[i] + 10, yr + 48, letter, k)
        o.append(f'<text class="mono" x="{cx[i] + 33}" y="{yr + 48}" style="font-size:12px">tp4.py</text>')

    # ---- the one changed option -------------------------------------------------------------------------------
    yf = yr + 62 + 30
    o.append(f'<text class="s" x="28" y="{yf}">{esc(t["flag_cap"])}</text>')
    o.append(f'<rect class="gate" x="28" y="{yf + 10}" width="{W - 56}" height="36" rx="8"/>')
    o.append(f'<text class="mono" x="44" y="{yf + 33}">docker run  …  <tspan style="font-weight:700;fill:var(--acc)">--security-opt seccomp=/run/hotdesk/seccomp.json</tspan>  …</text>')
    total = yf + 64
    o[0] = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {total}" width="{W}" height="{total}" role="img" '
            f'aria-label="{esc(t["title"])}: {esc(t["sketch"])}">')
    o[3] = f'<rect class="outer" x="8" y="8" width="{W - 16}" height="{total - 16}" rx="14"/>'
    o.append("</svg>")
    return "\n".join(o) + "\n"


os.makedirs(OUT, exist_ok=True)
for lang, name in (("en", "how-it-runs.svg"), ("zh-CN", "how-it-runs.zh-CN.svg")):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        f.write(draw(lang))
    print("wrote", os.path.join("docs", "img", name))
