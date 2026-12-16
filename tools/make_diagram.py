#!/usr/bin/env python3
"""Draw the README picture "how HotDesk runs on a server" in both languages.

    python3 tools/make_diagram.py        ->  docs/img/how-it-runs.svg, docs/img/how-it-runs.zh-CN.svg

One SVG per language, same layout. Colours follow the reader's light / dark setting.
"""
import html
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "img")
T = {
    "zh-CN": dict(
        server="一台 GPU 服务器（宿主机）", sketch="示意图：只画了 2 个容器、4 张卡", ca="容器 A", cb="容器 B", unchanged="镜像、程序、agent 都不用改",
        run="在卡 {} 上算", wait="在门口等卡 0",
        hd="HotDesk", hd_sub="一个容器（或宿主机上的三个进程）",
        keeper="保管内核给的通知句柄", daemon="决定谁上哪张卡、谁先等", viewer="容器里查卡时：自己的任务照实，\n别人在用的卡显示成空闲",
        kernel="Linux 内核 · 显卡驱动", gate="门",
        s1="① 程序第一次真正要用卡", s2="② 内核先按住这次调用，问 HotDesk", s3="③ 卡空着就放行；有任务在用就让它等",
        s4="④ 放行后任务直接在卡上算（不再经过 HotDesk）；算完，卡自动收回",
        card="显卡 {}", busy="{} 在算", queued="tune.py 在等这张卡",
        flag_cap="起容器时唯一多出来的参数", note="import、配置、编译都不排队；只有真要用卡的那一下才到门口"),
    "en": dict(
        server="One GPU server (the host)", sketch="sketch: only 2 containers and 4 cards are drawn", ca="Container A", cb="Container B", unchanged="image, programs and agents unchanged",
        run="computing on card {}", wait="waiting for card 0",
        hd="HotDesk", hd_sub="one container (or three processes on the host)",
        keeper="holds the kernel's notification\nhandles", daemon="decides who gets which card\nand who waits",
        viewer="status queries in a container: own\njobs as they are, others' cards idle",
        kernel="Linux kernel · GPU driver", gate="gate",
        s1="① a program first really uses a card", s2="② the kernel parks that call and asks HotDesk",
        s3="③ card free: go on; in use: wait",
        s4="④ let through, the job computes directly on the card (not via HotDesk); the card is taken back when it is done",
        card="Card {}", busy="{} computing", queued="tune.py waits for this card",
        flag_cap="the one extra option when a container is started", note="import, configuration and compilation never queue"),
}
CSS = """
:root{--bg:#ffffff;--ink:#1f2328;--muted:#59636e;--line:#d1d9e0;--box:#f6f8fa;--acc:#0969da;--accbg:#ddf4ff;--run:#1a7f37;--runbg:#dafbe1;--wait:#bc4c00;--waitbg:#fff1e5}
@media (prefers-color-scheme: dark){:root{--bg:#0d1117;--ink:#f0f6fc;--muted:#9198a1;--line:#3d444d;--box:#151b23;--acc:#4493f8;--accbg:#121d2f;--run:#3fb950;--runbg:#12261e;--wait:#db6d28;--waitbg:#2a1a0f}}
text{font-family:-apple-system,"Segoe UI","Noto Sans","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;fill:var(--ink);font-size:14px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;font-size:13px}
.h{font-weight:650;font-size:15px}.s{fill:var(--muted);font-size:12.5px}.step{font-size:13px}
.box{fill:var(--box);stroke:var(--line);stroke-width:1.2}.outer{fill:var(--bg);stroke:var(--line);stroke-width:1.5}
.hd{fill:var(--accbg);stroke:var(--acc);stroke-width:1.6}.pill{fill:var(--bg);stroke:var(--line)}
.run{fill:var(--runbg);stroke:var(--run)}.runt{fill:var(--run);font-size:12px;font-weight:600}
.wait{fill:var(--waitbg);stroke:var(--wait)}.waitt{fill:var(--wait);font-size:12px;font-weight:600}
.gate{fill:var(--accbg);stroke:var(--acc);stroke-width:1.6}.acc{fill:var(--acc);font-weight:650}
.arr{stroke:var(--acc);stroke-width:1.8;fill:none}.arrw{stroke:var(--wait);stroke-width:1.8;fill:none}.arrr{stroke:var(--run);stroke-width:1.8;fill:none}
"""


def esc(s):
    return html.escape(s, quote=False)


def tw(text, size=12.0):
    """Rough width of a text in pixels (CJK characters are square, the rest about half as wide)."""
    return sum(size * (1.0 if ord(c) > 0x2E7F else 0.56) for c in text)


def draw(lang):
    t = T[lang]
    W, H = 1000, 648
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{esc(t["server"])}: HotDesk">',
         f"<style>{CSS}</style>",
         '<defs>'
         '<marker id="a" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto-start-reverse"><path d="M0,0 L9,4.5 L0,9 z" fill="var(--acc)"/></marker>'
         '<marker id="aw" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="var(--wait)"/></marker>'
         '<marker id="ar" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="var(--run)"/></marker>'
         '</defs>',
         f'<rect class="outer" x="8" y="8" width="{W - 16}" height="{H - 16}" rx="14"/>',
         f'<text class="h" x="28" y="38">{esc(t["server"])}</text>',
         f'<text class="s" x="{28 + tw(t["server"], 15.6) + 18:.0f}" y="38">{esc(t["sketch"])}</text>']

    def chip(x, y, text, kind):
        w = 16 + tw(text, 12.4)
        o.append(f'<rect class="{kind}" x="{x}" y="{y - 14}" width="{w:.0f}" height="20" rx="10"/>')
        o.append(f'<text class="{kind}t" x="{x + 7}" y="{y}">{esc(text)}</text>')

    def container(x, title, agents, rows):
        o.append(f'<rect class="box" x="{x}" y="54" width="304" height="196" rx="10"/>')
        o.append(f'<text class="h" x="{x + 14}" y="78">{esc(title)}</text>')
        o.append(f'<text class="s" x="{x + 14}" y="96">{esc(t["unchanged"])}</text>')
        ax = x + 14
        for a in agents:
            w = 18 + tw(a, 13.5)
            o.append(f'<rect class="pill" x="{ax}" y="108" width="{w:.0f}" height="24" rx="12"/>')
            o.append(f'<text x="{ax + 8}" y="125" style="font-size:13px;font-weight:600">{esc(a)}</text>')
            ax += w + 8
        y = 160
        for cmd, st, kind in rows:
            o.append(f'<text class="mono" x="{x + 16}" y="{y}">{esc(cmd)}</text>')
            chip(x + 150, y, st, kind)
            y += 30

    container(28, t["ca"], ["Claude Code"], [("python bench.py", t["run"].format(0), "run"), ("./kernel_test", t["run"].format(1), "run"),
                                           ("python tune.py", t["wait"], "wait")])
    container(346, t["cb"], ["Codex", "Gemini CLI"], [("python eval.py", t["run"].format(2), "run"), ("./run_asm", t["run"].format(3), "run")])
    # HotDesk
    o.append('<rect class="hd" x="668" y="54" width="304" height="196" rx="10"/>')
    o.append(f'<text class="h acc" x="682" y="78">{esc(t["hd"])}</text>')
    o.append(f'<text class="s" x="682" y="96">{esc(t["hd_sub"])}</text>')
    y = 126
    for name, what in (("keeper", t["keeper"]), ("daemon", t["daemon"]), ("viewer", t["viewer"])):
        o.append(f'<text class="mono" x="682" y="{y}" style="font-weight:700">{name}</text>')
        lines = what.split("\n")
        for k, ln in enumerate(lines):
            o.append(f'<text class="s" x="742" y="{y + 16 * k}" style="fill:var(--ink)">{esc(ln)}</text>')
        y += 16 * len(lines) + 18
    # kernel band and gate
    o.append('<rect class="box" x="28" y="312" width="944" height="60" rx="10"/>')
    o.append('<rect class="gate" x="100" y="320" width="156" height="44" rx="8"/>')
    o.append(f'<text class="h acc" x="178" y="348" text-anchor="middle">{esc(t["gate"])}</text>')
    o.append(f'<text class="h" x="286" y="348">{esc(t["kernel"])}</text>')
    o.append(f'<text class="s" x="{286 + tw(t["kernel"], 15.6) + 18:.0f}" y="348">{esc(t["note"])}</text>')
    # 1: the waiting command reaches the gate
    o.append('<path class="arrw" d="M150,226 L150,318" marker-end="url(#aw)"/>')
    o.append(f'<text class="step" x="160" y="276">{esc(t["s1"])}</text>')
    # 2 + 3: gate <-> HotDesk
    o.append('<path class="arr" d="M226,320 L226,296 L820,296 L820,252" marker-end="url(#a)" marker-start="url(#a)"/>')
    o.append(f'<text class="step" x="{360 if lang == "zh-CN" else 372}" y="288">{esc(t["s2"])}　{esc(t["s3"])}</text>')
    # 4: gate -> card 0
    o.append('<path class="arrr" d="M150,366 L150,438" marker-end="url(#ar)"/>')
    o.append(f'<text class="step" x="160" y="408">{esc(t["s4"])}</text>')
    # cards
    jobs = ["bench.py", "kernel_test", "eval.py", "run_asm"]
    for i in range(4):
        x = 28 + i * 240
        o.append(f'<rect class="box" x="{x}" y="440" width="224" height="{100 if i == 0 else 70}" rx="10"/>')
        o.append(f'<text class="h" x="{x + 14}" y="464">{esc(t["card"].format(i))}</text>')
        chip(x + 14, 490, t["busy"].format(jobs[i]), "run")
        if i == 0:
            chip(x + 14, 520, t["queued"], "wait")
    # the one changed option
    o.append(f'<text class="s" x="28" y="574">{esc(t["flag_cap"])}</text>')
    o.append('<rect class="gate" x="28" y="584" width="944" height="36" rx="8"/>')
    o.append('<text class="mono" x="44" y="607">docker run  …  <tspan style="font-weight:700;fill:var(--acc)">--security-opt seccomp=/run/hotdesk/seccomp.json</tspan>  …</text>')
    o.append("</svg>")
    return "\n".join(o) + "\n"


os.makedirs(OUT, exist_ok=True)
for lang, name in (("en", "how-it-runs.svg"), ("zh-CN", "how-it-runs.zh-CN.svg")):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        f.write(draw(lang))
    print("wrote", os.path.join("docs", "img", name))
