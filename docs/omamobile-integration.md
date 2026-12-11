# How `omandy` Connects `omamobile` to `andy`

`omandy` is the agentic bring-up entrypoint and thin glue layer between two upstream projects:

- **[omamobile](https://github.com/derekross/omamobile)** & **[Omarchy](https://omarchy.org)** — the mobile Wayland shell (`omamobile-shell`), Hyprland setup, and native apps (`omacam`, `omaphone`, `omamessages`, `omamobile-settings`), running unmodified.
- **[andy](https://github.com/fbalazsy/andy)** — the Linux-on-Android hardware driver exposing display, GPU, modem, cameras, audio, and Android app windows through standard Linux APIs (`ANDY_PROFILE=omamobile`).

Everything in `omamobile/` is device-agnostic adapter configuration (proposed upstream as `device/andy/` in `derekross/omamobile#1352`):

- **`device.lua`** — nested Wayland output hook (`$ANDY_MONITOR_RULE` or optional `/etc/andy/display.lua`) and GPU backend selection (DRM / KGSL Turnip+Zink / software fallback) for Hyprland.
- **`lenses.example.toml`** — example camera lens mapping for `omacam` over `libcamera` (`/andy/camera/<id>`).
- **`andy-autorotate.py`** — automatic portrait/landscape rotation (including landscape games).
- **`andy-omamobile-autoconfig.py`** — first-boot generator for display, bar cutout and lens configuration from `org.andy.System.GetHardware` and `org.andy.Camera.List`.
- **`omamobile_varlink.py`** — minimal Varlink client used by the adapter's Python helpers (QuickSettings volume, ringer, location, NFC, fingerprint, power profile and mobile network state).
- **`profile.sh` & `screen-hook.sh`** — session hook (`ANDY_PROFILE=omamobile`) and freeze/thaw lockscreen hook.
- **`build-omamobile-rootfs.sh` & `rootfs-sync.sh`** — builds and updates the Arch Linux ARM rootfs in `/data/andy/arch`, automatically installing optional per-device `display.lua`, `shell.toml`, `bar-cutout.json`, and `lenses.toml` generated during `BRINGUP.md`.

## Interface to `andy`

The adapter talks to the Android side only through the `org.andy.*` Varlink interfaces specified in `andy/spec/interfaces/` (Varlink IDL in `andy/spec/generated/varlink/`). The framework socket is `/run/andy/org.andy.Framework` inside the session; shell helpers use `andy call <Interface>.<Method> '<json>'`, Python helpers use `omamobile_varlink.py`. Desktop integration that `andyd` already projects onto freedesktop D-Bus interfaces (ModemManager, UPower, SensorProxy, notifications) is consumed through those interfaces, unchanged.
