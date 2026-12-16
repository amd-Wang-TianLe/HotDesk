# Other devices

[← back to the README](../README.md)

Everything device-specific sits in one file under `hotdesk/devices/` (today `amd_kfd.py` only):
which device node, which call means "about to compute", how to read the card from its
arguments, how to see from outside what a process holds on a card, which status files change
with load. NVIDIA (`/dev/nvidia*`) and AMD NPUs (`/dev/accel/accel*`) each need such a file;
neither is written or tested.
