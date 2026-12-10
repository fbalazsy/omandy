# omandy

**Omarchy on Android.**

Run the real **[Omarchy](https://omarchy.org)** and **[omamobile](https://github.com/derekross/omamobile)** Linux desktop on an Android phone — without giving up phone calls, cameras, 120 Hz graphics, fingerprint unlock, or your everyday Android, finance, digital ID, and 2FA apps.

`omandy` is the desktop profile and Arch Linux ARM rootfs setup that brings unmodified **[omamobile](https://github.com/derekross/omamobile)** onto **[andy](https://github.com/fbalazsy/andy)** (the Linux-on-Android hardware driver).

---

## Why This Matters

Mainline Linux phone projects have to rewrite hardware drivers from scratch for every phone, so native `omamobile` currently runs fully on essentially **1 phone** — and without Android finance or digital ID apps.

**[andy](https://github.com/fbalazsy/andy)** keeps your phone's stock Android drivers underneath and bridges them to standard Linux. Because modern Android phones share the same ARM64 hardware layer, **this approach can run on ~80% of modern Android phones** — almost any phone with an unlockable bootloader.

---

## What You Get

- **Real Arch Linux + Hyprland at 120 Hz** — `pacman`, terminal, Neovim, Firefox, SSH, Tailscale, and normal Linux dev tools.
- **Unmodified [omamobile](https://github.com/derekross/omamobile)** — VoLTE calls, SMS, all rear & front cameras, touch lockscreen, and Omarchy themes fitted around your camera cutout.
- **Android apps as ordinary windows** — run messaging apps, maps, and landscape games right next to Linux apps at native speed.
- **Finance, digital ID & 2FA apps** — zero root hacks; hardware fingerprint unlock stays intact on relockable phones.
- **All-day standby** — the phone sleeps normally when the screen is off.

---

## Supported Phones & Honest Limits

- **Verified daily driver:** **Nothing Phone (2) (`pong`)** — 120 Hz desktop, VoLTE calls & SMS, all 3 cameras, fingerprint unlock, and finance/ID apps tested daily.
- **Other unlockable Android phones (~80% of the market):** Google Pixel, Nothing, Fairphone, OnePlus, Xiaomi/POCO, Motorola, Sony Xperia, Asus, EU Samsung. No custom kernel drivers are needed — just the **[andy](https://github.com/fbalazsy/andy)** driver layer and 3 screen/camera lines in `profiles/omandy/`.
- **Not supported (~20%):** phones with permanently locked bootloaders (e.g. US carrier-locked Verizon/AT&T models, Huawei, vivo).

A few features depend on your phone's hardware or factory kernel rather than `omandy`:

- **Strict finance & digital ID apps:** work best on phones that allow relocking the bootloader with your own key (**Google Pixel 6–10, Nothing, Fairphone 4/5, select OnePlus**). On other unlocked phones (Xiaomi, Motorola, Sony), everything else works, though strict finance apps may warn about an unlocked bootloader.
- **Wired USB-C external monitor:** requires a phone with USB-C video output (**Pixel 8–10, Fairphone 4/5, OnePlus 11–13, Sony Xperia**). Nothing Phone (2) only has a USB 2.0 port in hardware, so wired monitor output isn't physically possible there.
- **Docker containers:** native Arch Linux & dev tools work everywhere, while full Docker needs either a **Pixel 7–10** (built-in Android Linux VM) or a kernel with Linux namespaces enabled (not enabled in Nothing Phone (2)'s stock kernel yet).

---

## Quick Start

Clone **[andy](https://github.com/fbalazsy/andy)** (the driver) and **omandy** (this profile) side by side:

```bash
git clone https://github.com/fbalazsy/andy.git
git clone https://github.com/fbalazsy/omandy.git
```

1. Check your phone and install the driver layer using **[fbalazsy/andy](https://github.com/fbalazsy/andy)**.
2. Build the Arch Linux ARM + Omarchy rootfs (on an ARM64 Linux host):
   ```bash
   cd omandy
   ./profiles/omandy/build-omandy-rootfs.sh
   ```
3. Or apply/update the profile on an existing rootfs:
   ```bash
   ./profiles/omandy/rootfs-sync.sh /path/to/rootfs
   ```
4. Start the session with `ANDY_PROFILE=omandy`.

### Inside This Profile

- `profiles/omandy/` — Hyprland display setup (`device.lua`), camera cutout & top bar (`shell.toml`, `bar-cutout.json`), camera lenses (`lenses.example.toml`), auto-rotate (`andy-autorotate.py`), and rootfs scripts (`build-omandy-rootfs.sh`, `rootfs-sync.sh`)
- `config/omandy.example.toml` — example declarative config
- `docs/omamobile-integration.md` — how `omandy` connects `omamobile` to `andy`

---

**Want the low-level architecture, or want to run Sway, Phosh, or Plasma Mobile instead?**  
Everything below the desktop lives in **[github.com/fbalazsy/andy](https://github.com/fbalazsy/andy)**.

MIT licensed — see [LICENSE](LICENSE).
