# Nothing Phone (2) (`pong`) — Verified `omamobile` on `andy` Preset

Verified hardware geometry and camera lens mapping for **Nothing Phone (2) (`pong`, Qualcomm SM8475 / Adreno 730)** running unmodified `omamobile` over `andy` (`ANDY_PROFILE=omamobile`).

## Hardware Measurements

- **Display:** `1080x2412 @ 120 Hz`, `scale = 2.25` (`480x1072` logical px)
- **Front camera punch-hole:** center `(540.2, 62.3 px)` -> `size-horizontal = 56` (`126 px`, centered at `63.0 px`)
- **OLED rounded corners:** `115 px` radius -> `bar-cutout.json` `{"left": 30, "right": 30}` (`67.5 px`), bottom launcher inset `22`
- **Cameras (`libcamera` `PipelineHandlerAndy`):** Main (`/andy/camera/0`), Ultrawide (`/andy/camera/2`), Front (`/andy/camera/1`)

## Usage

```bash
ANDY_DEVICE=pong ANDY_REPO_DIR=../andy ./omamobile/build-omamobile-rootfs.sh
```

Or apply directly onto an existing rootfs:

```bash
ANDY_DEVICE=pong ./omamobile/rootfs-sync.sh /path/to/rootfs
```
