# Agentic Bring-Up Runbook — Any Android Phone on `andy` + `omamobile`

> **Audience:** AI coding agents (Claude Code, Codex, Gemini/Antigravity, OpenCode, Cursor, pi) running on the user's computer with an Android phone connected over USB (`adb` / `fastboot`).

This runbook brings up unmodified **[omamobile](https://github.com/derekross/omamobile)** ([Omarchy](https://omarchy.org) for mobile) on **any unlockable ARM64 Android phone** on top of **[fbalazsy/andy](https://github.com/fbalazsy/andy)** (`ANDY_PROFILE=omamobile`).

---

## 0. Non-Negotiable Safety Gates

Follow these before touching the phone:

1. **Ask the user for an explicit `"yes"`** before running any `fastboot flash`, `fastboot erase`, `fastboot flashing unlock`, `fastboot flashing lock`, or partition-modifying command.
2. **Never run `fastboot flashing lock`** without verifying a signed `avb_custom_key` boot chain AND getting the user's explicit `"yes"` for that exact command.
3. **Never run `fastboot -w`** (on many modern Android phones it corrupts metadata/super layouts). If a data wipe is required and approved, use `fastboot erase userdata` + `fastboot erase metadata`.
4. **Never commit or paste device identifiers** (serial numbers, IMEI, MAC/BT addresses, Wi-Fi SSIDs, raw `getprop` dumps) into any git repository.
5. **Read-only inspection first.** Complete Steps 1 and 2 completely before modifying anything on the phone.

---

## 1. Clone Upstream Components & Probe the Connected Phone

Clone `andy` next to `omandy` if not already present:

```bash
git clone https://github.com/fbalazsy/andy.git ../andy
```

Verify the phone is visible over USB and run `andy`'s read-only hardware probe:

```bash
adb devices -l
python3 ../andy/tools/andy-probe --adb
```

Also capture the three hardware facts needed to generate the `omamobile` adapter files (read-only):

```bash
# 1. Codename, Android version, ABI, SoC/GPU
adb shell getprop ro.product.device
adb shell getprop ro.build.version.release
adb shell getprop ro.product.cpu.abi
adb shell getprop ro.hardware.egl
adb shell 'ls -l /dev/kgsl-3d0 /dev/mali0 /dev/dri/renderD128 /dev/kvm 2>/dev/null || true'

# 2. Display resolution, refresh rate, camera cutout, and rounded corners
adb shell wm size
adb shell dumpsys display | grep -E "mBaseDisplayInfo|DisplayCutout|RoundedCorners|refreshRate|supportedModes" | head -n 40

# 3. Physical camera sensors (IDs, facing, focal lengths, apertures, resolutions)
adb shell dumpsys media.camera | grep -E "Camera [0-9]+|android\.lens\.facing|android\.lens\.info\.availableFocalLengths|android\.lens\.info\.availableApertures|android\.sensor\.info\.pixelArraySize" | head -n 60
```

Report a concise hardware summary table to the user:
- Device codename & Android version
- Bootloader tier (`tier-s` relockable with `avb_custom_key` vs `tier-a` unlocked-only)
- GPU backend (see Step 2)
- Display `WxH@Hz`, computed `scale = W / 480` (rounded to 2 decimals), camera cutout bounding box, corner radius
- Camera sensor IDs (Main, Ultrawide, Tele, Front)

---

## 2. Select the `andy` GPU & Runtime Backend

Based on Step 1's probe:

| Hardware detected | `andy` backend | Notes |
| --- | --- | --- |
| `/dev/kgsl-3d0` (Qualcomm Adreno) | **Turnip KGSL Vulkan + Zink** (`freedreno_icd.json` + `libandy_kgsl_egl.so`) | Zero-copy 120 Hz DMA-BUF directly on stock kernel. |
| `/dev/mali0` (ARM Mali / MediaTek / Exynos / Tensor) | **`venus-gate` Mali Vulkan proxy** (`virtio_icd.aarch64.json`) | Hardware Vulkan over `venus.sock` without mainline Panthor. |
| `/dev/kvm` + Android Virtualization Framework (Pixel 7–10) | **AVF `AF_VSOCK` + `SCM_RIGHTS`** | Full Linux VM with native Docker/namespaces support. |
| None of the above | **Software `llvmpipe` fallback** | Works for initial bring-up while GPU backend is configured. |

Follow `../andy/README.md` to build/install the `andy` substrate (`AndyFramework`, `AndySurface`, `andy-supervisor`, static `andy` CLI and `andyd` daemon) for the detected device.

Linux programs reach the Android side through the Varlink interfaces `org.andy.*` defined in `../andy/spec/interfaces/` (socket `/run/andy/org.andy.Framework` inside the session). Once the session is up, confirm the framework answers:

```bash
andy introspect
andy call org.andy.System.GetHardware '{}'
```

---

## 3. Generate the Per-Device Preset (`devices/<codename>/`)

The base adapter in `omamobile/` (and upstream `derekross/omamobile` `device/andy/`) is **100% device-agnostic** — it ships zero phone-specific cutout or display geometry. If `devices/<codename>/` already exists (for example, `devices/pong/` for Nothing Phone (2)), use it directly with `ANDY_DEVICE=<codename>`. Otherwise, generate `devices/<codename>/` from Step 1's measurements:

1. **`devices/<codename>/display.lua`** (loaded automatically by `device.lua`)
   - Set `hl.config({ monitor = { ", <W>x<H>@<Hz>, 0x0, <scale>" } })` where `<scale> = <W> / 480` (matching `omamobile-shell`'s 480 px logical design width).
2. **`devices/<codename>/shell.toml`, `bar-cutout.json`, and optional `display.conf`**
   - Compute `size-horizontal` in logical px so the top bar centers on the front camera punch-hole center `cy`: `size-horizontal ≈ round((2 * cy) / scale)` (clamped to a comfortable 44–64 logical px), with `scale-with-font = false` under `[bar]`.
   - Set `bar-cutout.json` `{"left": <L>, "right": <R>}` (in logical px) so status icons clear rounded OLED corners (`corner_radius / scale * 0.6`, or `0` for square corners).
   - Optionally set `ANDY_DISPLAY_MODE` and `ANDY_BOTTOM_CORNER_INSET` in `display.conf`.
3. **`devices/<codename>/lenses.toml`** (starting from `omamobile/lenses.example.toml`)
   - Map each physical camera ID from `dumpsys media.camera` to `id = "/andy/camera/<id>"` with its `role` (`main`, `ultrawide`, `tele`, `front`), `f_number`, `focal_length_mm`, `preview`, and `still` dimensions.

Verify the generated files before building the rootfs:

```bash
./tools/test-profile-separation.sh
```

---

## 4. Build & Deploy the Arch Linux ARM + `omamobile` Rootfs

On an ARM64 Linux host (or ARM64 container):

```bash
ANDY_REPO_DIR=../andy ./omamobile/build-omamobile-rootfs.sh
```

Or apply/update the `omamobile` adapter onto an existing rootfs directory:

```bash
./omamobile/rootfs-sync.sh /path/to/rootfs
```

Ensure `/etc/andy/session.conf` inside the rootfs sets:

```ini
ANDY_PROFILE=omamobile
ANDY_SESSION=hyprland
```

Deploy the rootfs to `/data/andy/arch` on the phone (only after user approval for any device write) and start the `andy` session.

---

## 5. Hardware Verification Checklist

Verify each item directly on the phone and report pass/fail to the user:

- [ ] **Display & GPU:** Hyprland running at native `<W>x<H>@<Hz>` with hardware Vulkan acceleration (`glxinfo`/`vulkaninfo` or `omamobile-shell` FPS)
- [ ] **Cutout & Corners:** Top bar clears the front camera punch-hole and rounded corners cleanly
- [ ] **Touch & OSK:** 1:1 touch alignment in portrait and landscape; `squeekboard` opens on text fields
- [ ] **Telephony & Network:** Wi-Fi, mobile data toggle, VoLTE call (`omaphone`), SMS (`omamessages`)
- [ ] **Cameras:** All mapped lenses switch cleanly in `omacam`
- [ ] **Lockscreen & Sleep:** Touch PIN unlock via `pam_andy.so`; screen-off freezes container cleanly and wakes without black screen
- [ ] **Android Apps:** At least one Android app opens as a Wayland window via `andy-app-window`
- [ ] **Framework:** `andy call org.andy.Telephony.GetState '{}'` and `andy call org.andy.Audio.GetRinger '{}'` return replies; QuickSettings volume, ringer, location, NFC and power-saver tiles change the Android state

If any phone-specific tweak was needed beyond the 3 files in Step 3, summarize it clearly for the user so it can be contributed upstream to `fbalazsy/andy` or `derekross/omamobile`.
