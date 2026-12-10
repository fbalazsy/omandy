# How `omandy` Connects `omamobile` to `andy`

`omandy` is a thin profile layer between two upstream projects:

- **[omamobile](https://github.com/derekross/omamobile)** & **[Omarchy](https://omarchy.org)** — the mobile Wayland shell (`omamobile-shell`), Hyprland setup, and native apps (`omacam`, `omaphone`, `omamessages`, `omamobile-settings`), running unmodified.
- **[andy](https://github.com/fbalazsy/andy)** — the Linux-on-Android hardware driver exposing display, GPU, modem, cameras, audio, and Android app windows through standard Linux APIs.

Everything in `profiles/omandy/` is pure profile configuration:

- **`device.lua`** — 120 Hz display output and GPU settings for Hyprland.
- **`shell.toml` & `bar-cutout.json`** — top bar height and side padding around the front camera punch-hole and curved OLED corners.
- **`lenses.example.toml`** — camera lens mapping (Main, Ultrawide, Front) for `omacam`.
- **`andy-autorotate.py`** — automatic portrait/landscape rotation (including landscape games).
- **`build-omandy-rootfs.sh` & `rootfs-sync.sh`** — builds and updates the Arch Linux ARM rootfs in `/data/andy/arch`.
