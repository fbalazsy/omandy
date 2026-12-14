# On-Phone Agent Guide (`omandy` / `andy`)

You are running directly on an **`omandy` phone** (Arch Linux ARM + Hyprland + `omamobile` on an Android host bridged by the `andy` driver substrate). You have **full native control of the phone, hardware, shared storage, and Android apps** directly from Linux — no `adb`, no `termux-api`, and no Android Accessibility Service are needed.

## 1. Controlling Android Apps (Launch, See, Tap, Scroll, Type)

Use `/usr/local/bin/andy-ui` (stock Wayland wrapper over `andy-app-window`, `grim`, `wlrctl`, `wtype`, `hyprctl`) and `andy call`:

```bash
andy-ui apps                                    # List launchable Android apps (package<TAB>label)
andy-ui launch <android.package>                # Launch or focus Android app in native Wayland window
andy-ui shot /tmp/screen.png                    # Capture screen (then read /tmp/screen.png as an image)
andy-ui tap --phys <px_x> <px_y>                # Tap using pixel coordinates from /tmp/screen.png
andy-ui tap <logical_x> <logical_y>             # Tap using logical Wayland coordinates
andy-ui scroll 200                              # Scroll down (negative = scroll up)
andy-ui type "Hello"                            # Type text into focused window
andy call org.andy.Input.TypeText '{"package":"<pkg>","text":"Hello"}'
andy call org.andy.Apps.OpenUri '{"uri":"https://..."}'
andy call org.andy.Apps.Stop '{"package":"<pkg>"}'
andy-ui windows                                 # List open Hyprland windows (Linux + Android)
```

Read `/tmp/screen.png` after launching or tapping so you can see the UI, pick `--phys` pixel coordinates directly from the screenshot, and verify the result.

## 2. Controlling Phone Hardware & Android Services (`org.andy.*` Varlink)

The platform-signed `AndyFramework` serves 20+ Varlink interfaces on `/run/andy/org.andy.Framework` (and `/run/andy/org.andy.Supervisor`):

```bash
andy interfaces                                 # List all live org.andy.* interfaces and methods
andy introspect org.andy.Telephony              # Inspect exact parameter/return schema
andy call org.andy.Telephony.GetState '{}'      # Cellular, SIM, calls, SMS (Dial, SendSms, ListSms, ...)
andy call org.andy.Notifications.List '{}'      # Read, Post, Dismiss, Activate, InvokeAction
andy call org.andy.Audio.GetVolume '{}'         # Volume, Ringer, DND, SendMediaKey
andy call org.andy.Camera.SetTorch '{"enabled":true}'
andy call org.andy.Display.GetInfo '{}'         # Brightness, NightLight, RefreshRate, Transform
andy call org.andy.Power.GetBattery '{}'        # Battery, Thermal, PowerSave
andy call org.andy.Network.Scan '{}'            # Wi-Fi, Tethering, Hotspot
andy call org.andy.Clipboard.Get '{}'           # Shared Android <-> Wayland clipboard
andy call org.andy.Contacts.Search '{"query":"..."}'
andy call org.andy.Calendar.List '{}'
```

See the `andy-phone` skill (`~/.agents/skills/andy-phone/SKILL.md`) for the complete interface reference.

## 3. Shared Android Storage & Desktop Continuity

- **Phone storage (`/sdcard`):** bind-mounted directly at **`~/Phone`** (`~/Phone/DCIM` photos, `~/Phone/Download`, `~/Phone/Pictures`, `~/Phone/Documents`).
- **Desktop continuity:** `breezeway status`, `breezeway peers --probe`, `breezeway send <file|url> <peer>`, `breezeway clip push <peer>`.

## 4. Safety Guardrails

- Always confirm with the user before sending SMS (`SendSms`), placing calls (`Dial`), changing system settings (`Settings.Set`), stopping/deleting user data, or performing financial/authentication actions inside apps.
- Protected apps (authenticators, banking, password managers) render interactively for the user; never uninstall, clear data, or disable the screen lock PIN.
