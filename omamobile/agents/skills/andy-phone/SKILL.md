---
name: andy-phone
description: Control this omandy/andy phone and its Android apps directly from Linux using andy-ui (andy-app-window, grim, wlrctl, wtype, hyprctl), org.andy.* Varlink interfaces (andy call / varlinkctl), shared Android storage (~/Phone), and breezeway continuity.
---
# andy-phone — Controlling This Phone & Android Apps

## 1. Visual Control Loop for Android & Linux Apps (`andy-ui`)

Android apps run inside native Wayland windows (`andy-app-window <package>`) managed by Hyprland. You can inspect and drive them end-to-end with zero ADB:

1. **Discover packages:** `andy-ui apps` (or `andy call org.andy.Apps.List '{}'`).
2. **Launch or focus:** `andy-ui launch <package>` (opens `andy-android-<package>` in Hyprland).
3. **See the screen:** `andy-ui shot /tmp/screen.png` (runs `grim` and prints physical dimensions, scale, and logical dimensions). Read `/tmp/screen.png` as an image.
4. **Interact:**
   - Tap at screenshot coordinates: `andy-ui tap --phys <x> <y>` (automatically divides by current monitor scale, e.g. `2.25`).
   - Tap at logical coordinates: `andy-ui tap <x> <y>`.
   - Scroll: `andy-ui scroll <dy> [dx]` (positive `dy` scrolls down, negative scrolls up).
   - Type text: `andy-ui type "text"` (Wayland `wtype`) or `andy call org.andy.Input.TypeText '{"package":"<pkg>","text":"text"}'`.
   - Open URL / intent in Android: `andy call org.andy.Apps.OpenUri '{"uri":"..."}'`.
   - Stop app: `andy call org.andy.Apps.Stop '{"package":"<pkg>"}'`.
5. **Verify:** capture a second `andy-ui shot /tmp/screen2.png` and confirm the UI updated.

## 2. Varlink Hardware & Android Services (`/run/andy/org.andy.Framework`)

Inspect live schemas anytime with `andy interfaces` or `varlinkctl introspect unix:/run/andy/org.andy.Framework <interface>`.

| Interface | Common calls |
|---|---|
| `org.andy.Apps` | `List`, `Launch`, `Stop`, `GetIcon`, `OpenUri`, `Monitor` |
| `org.andy.Input` | `TypeText`, `SetWakeGesture` |
| `org.andy.Telephony` | `GetState`, `Dial`, `Answer`, `HangUp`, `SendSms`, `ListSms`, `SetMobileData`, `SetAirplaneMode` |
| `org.andy.Notifications` | `List`, `Post`, `Dismiss`, `Activate`, `InvokeAction`, `Monitor` |
| `org.andy.Audio` | `GetVolume`, `SetVolume`, `GetRinger`, `SetRinger`, `SendMediaKey`, `ListDevices` |
| `org.andy.Display` | `GetInfo`, `SetBrightness`, `SetAutoBrightness`, `SetNightLight`, `SetRefreshRate`, `SetTransform` |
| `org.andy.Camera` | `List`, `Capture`, `GetTorch`, `SetTorch` |
| `org.andy.Network` | `SetWifiEnabled`, `Scan`, `Connect`, `Disconnect`, `GetTethering`, `SetTethering` |
| `org.andy.Bluetooth` | `SetPowered`, `Connect`, `Disconnect`, `Monitor` |
| `org.andy.Power` | `GetBattery`, `GetThermalState`, `GetPowerSave`, `SetPowerSave`, `SetChargingLimit` |
| `org.andy.Settings` | `Get`, `Set` (`namespace`: `system`/`secure`/`global`) |
| `org.andy.Clipboard` | `Get`, `Set` |
| `org.andy.Contacts` / `Calendar` / `Time` | `Contacts.Search`, `Calendar.List`/`Create`, `Time.SetAlarm` |
| `org.andy.Location` / `Nfc` / `Sensors` / `Haptics` | `Location.GetState`, `Nfc.GetState`, `Sensors.GetReadings`, `Haptics.Vibrate` |
| `org.andy.Auth` | `Confirm` (strong biometric confirmation), `GetBiometrics` |
| `org.andy.System` | `GetHardware`, `GetSecurity`, `GetSnapshot`, `TailAudit` |

## 3. Shared Storage & Continuity

- Android `/sdcard` is bind-mounted at `~/Phone` (`DCIM`, `Download`, `Pictures`, `Documents`, `Music`, `Movies`).
- Paired desktop machines are reachable via `breezeway` (`breezeway status`, `breezeway send <file|url> <peer>`, `breezeway clip push <peer>`).

## 4. Guardrails

- Always confirm with the user before `SendSms`, `Dial`, `Settings.Set`, sending messages/payments inside Android apps, or stopping/deleting user data.
- Never wipe `userdata`, clear protected authenticators (e.g. `prod.com.pingidentity.pingid`), or disable the device lock PIN.
