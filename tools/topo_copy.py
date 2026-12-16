#!/usr/bin/env python3
"""Make a plain-file copy of the driver's card list (KFD topology) with the GPU entries in
a chosen order. Step-1 experiment only: bind-mount the copy over the real directory in a test
container and see whether the runtime numbers the cards in the new order.

usage (root): topo_copy.py <out dir> <order>     order = "reverse" or comma list of GPU indexes, e.g. 3,1,0,2,4,5,6,7
"""
import os
import re
import shutil
import sys

SRC = "/sys/devices/virtual/kfd/kfd/topology"
out, order = sys.argv[1], sys.argv[2]
nodes = sorted(int(d) for d in os.listdir(f"{SRC}/nodes"))
gpu = [n for n in nodes if open(f"{SRC}/nodes/{n}/gpu_id").read().strip() not in ("", "0")]
perm = list(reversed(range(len(gpu)))) if order == "reverse" else [int(x) for x in order.split(",")]
assert sorted(perm) == list(range(len(gpu))), perm
# shown[i] = real node placed at position of gpu[i]
src_of = {n: n for n in nodes}
for i, p in enumerate(perm):
    src_of[gpu[i]] = gpu[p]
new_of = {real: shown for shown, real in src_of.items()}     # real node id -> id it is shown as

shutil.rmtree(out, ignore_errors=True)
os.makedirs(f"{out}/nodes")
for f in ("generation_id", "system_properties"):
    shutil.copyfile(f"{SRC}/{f}", f"{out}/{f}")


def fix_links(text):
    def sub(m):
        return f"{m.group(1)} {new_of.get(int(m.group(2)), int(m.group(2)))}"
    return re.sub(r"^(node_from|node_to) (\d+)$", sub, text, flags=re.M)


for shown, real in src_of.items():
    for root, dirs, files in os.walk(f"{SRC}/nodes/{real}"):
        rel = os.path.relpath(root, f"{SRC}/nodes/{real}")
        dst = os.path.join(out, "nodes", str(shown), rel) if rel != "." else os.path.join(out, "nodes", str(shown))
        os.makedirs(dst, exist_ok=True)
        for f in files:
            try:
                text = open(os.path.join(root, f)).read()
            except OSError:
                continue
            if "links" in root and f == "properties":
                text = fix_links(text)
            with open(os.path.join(dst, f), "w") as o:
                o.write(text)
print("shown position -> real node:", {s: r for s, r in sorted(src_of.items()) if s in gpu})
print("gpu_id in shown order:", [open(f"{out}/nodes/{n}/gpu_id").read().strip() for n in gpu])
