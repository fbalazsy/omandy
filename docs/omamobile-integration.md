# How `omandy` Connects `omamobile` to `andy`

`omandy` is the agentic bring-up entrypoint and thin glue layer between two upstream projects:

- **[omamobile](https://github.com/derekross/omamobile)** & **[Omarchy](https://omarchy.org)** — the mobile Wayland shell (`omamobile-shell`), Hyprland setup, and native apps (`omacam`, `omaphone`, `omamessages`, `omamobile-settings`), running unmodified.
- **[andy](https://github.com/fbalazsy/andy)** — the Linux-on-Android hardware driver exposing display, GPU, modem, cameras, audio, and Android app windows through standard Linux APIs (`ANDY_PROFILE=omamobile`).

Everything in `omamobile/` is pure adapter configuration (proposed upstream as `device/andy/` in `derekross/omamobile`):

- **`device.lua`** — nested Wayland output mode/scale and GPU backend selection for Hyprland.
- **`shell.toml` & `bar-cutout.json`** — top bar height and side padding around the front camera punch-hole and curved OLED corners.
- **`lenses.example.toml`** — camera lens mapping (Main, Ultrawide, Front) for `omacam` over `libcamera` (`/andy/camera/<id>`).
- **`andy-autorotate.py`** — automatic portrait/landscape rotation (including landscape games).
- **`profile.sh` & `screen-hook.sh`** — session hook (`ANDY_PROFILE=omamobile`) and freeze/thaw lockscreen hook.
- **`build-omamobile-rootfs.sh` & `rootfs-sync.sh`** — builds and updates the Arch Linux ARM rootfs in `/data/andy/arch`.
