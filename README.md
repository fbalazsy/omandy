# omandy

**Omarchy + `omamobile` on any unlockable Android phone — one prompt away.**

Run the real **[Omarchy](https://omarchy.org)** and **[omamobile](https://github.com/derekross/omamobile)** Linux desktop on an Android phone over **[andy](https://github.com/fbalazsy/andy)** — without giving up phone calls, cameras, 120 Hz graphics, fingerprint unlock, or your everyday Android, finance, digital ID, and 2FA apps.

---

## Bring Up Your Phone (Copy-Paste Into Any Coding Agent)

Plug your Android phone in over USB (with USB debugging enabled), then paste this one-liner into **Claude Code, Codex, Gemini/Antigravity, OpenCode, Cursor, or pi**:

```text
Clone https://github.com/fbalazsy/omandy and follow its BRINGUP.md to bring up Omarchy + omamobile on my connected Android phone over andy.
```

The agent will probe your phone read-only first, pick the right GPU/runtime backend in **[fbalazsy/andy](https://github.com/fbalazsy/andy)**, measure your exact screen, camera cutout, and lenses, generate the 3 device config lines for **[derekross/omamobile](https://github.com/derekross/omamobile)**, and ask for your explicit `"yes"` before any write or flash.

---

## Why This Exists

Mainline Linux phone projects have to rewrite hardware drivers from scratch for every SoC, so native `omamobile` currently runs fully on essentially **1 phone** — and without Android finance or digital ID apps.

**[andy](https://github.com/fbalazsy/andy)** keeps your phone's stock Android kernel and vendor HALs underneath and bridges them to standard Linux APIs (120 Hz Wayland DMA-BUF, `libcamera`, PipeWire, D-Bus `ModemManager1` / `SensorProxy` / `UPower`, PAM). Because modern ARM64 Android phones share this hardware layer, **`omamobile` on `andy` can run on ~80% of modern Android phones** — almost any phone with an unlockable bootloader.

---

## What You Get

- **Real Arch Linux + Hyprland at 120 Hz** — `pacman`, terminal, Neovim, Firefox, SSH, Tailscale, and normal Linux dev tools.
- **Unmodified [omamobile](https://github.com/derekross/omamobile)** — VoLTE calls, SMS, all rear & front cameras, touch PIN lockscreen, and Omarchy themes fitted around your camera cutout.
- **Android apps as ordinary windows** — run messaging apps, maps, and landscape games right next to Linux apps at native speed.
- **Finance, digital ID & 2FA apps** — zero root hacks; hardware fingerprint unlock stays intact on relockable phones.
- **All-day standby** — the phone sleeps normally when the screen is off.

---

## Supported Phones & Honest Limits

- **Verified daily driver:** **Nothing Phone (2) (`pong`)** — 120 Hz desktop, VoLTE calls & SMS, all 3 cameras, fingerprint unlock, and finance/ID apps tested daily.
- **Other unlockable Android phones (~80% of the market):** Google Pixel, Nothing, Fairphone, OnePlus, Xiaomi/POCO, Motorola, Sony Xperia, Asus, EU Samsung. No custom kernel drivers are needed — just **[andy](https://github.com/fbalazsy/andy)** and 3 screen/camera measurements in `BRINGUP.md`.
- **Not supported (~20%):** phones with permanently locked bootloaders (e.g. US carrier-locked Verizon/AT&T models, Huawei, vivo).

A few features depend on your phone's hardware or factory kernel:

- **Strict finance & digital ID apps:** work best on phones that allow relocking the bootloader with your own key (**Google Pixel 6–10, Nothing, Fairphone 4/5, select OnePlus**). On other unlocked phones (Xiaomi, Motorola, Sony), everything else works, though strict finance apps may warn about an unlocked bootloader.
- **Wired USB-C external monitor:** requires a phone with USB-C video output (**Pixel 8–10, Fairphone 4/5, OnePlus 11–13, Sony Xperia**). Nothing Phone (2) only has a USB 2.0 port in hardware.
- **Docker containers:** native Arch Linux & dev tools work everywhere, while full Docker needs either a **Pixel 7–10** (built-in Android Linux VM) or a kernel with Linux namespaces enabled.

---

## Repository Layout

`omandy` is intentionally thin — it is the **agentic bring-up entrypoint** connecting two upstream projects:

- **`BRINGUP.md`** — step-by-step agentic bring-up runbook for any Android phone
- **`omamobile/`** — device-agnostic `ANDY_PROFILE=omamobile` adapter & rootfs builder (submitted upstream as **[derekross/omamobile#1352](https://github.com/derekross/omamobile/pull/1352)** `device/andy/`)
- **`devices/`** — verified per-device geometry & camera presets (e.g. `devices/pong/` for Nothing Phone (2), selected with `ANDY_DEVICE=pong`)
- **`config/omamobile.example.toml`** — example declarative config
- **`docs/omamobile-integration.md`** — how `omamobile` connects to `andy`

**Want the low-level driver architecture, or want to run Sway, Phosh, or Plasma Mobile instead?**  
Everything below the desktop lives in **[github.com/fbalazsy/andy](https://github.com/fbalazsy/andy)**.

MIT licensed — see [LICENSE](LICENSE).
