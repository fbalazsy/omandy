#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Runtime hardware-to-omamobile config generator (`org.andy.Display.GetInfo` -> Hyprland/shell/omacam).

Reads physical display geometry (`org.andy.Display.GetInfo`), device identity
(`org.andy.System.GetHardware`) and camera metadata (`org.andy.Camera.List`)
over Varlink and generates:
  - `~/.config/andy/display.lua`            (Hyprland monitor rule + screen-matched corner rounding)
  - `~/.config/omarchy/shell.toml`          (top bar height centered on front camera cutout)
  - `~/.config/omamobile/bar-cutout.json`   (horizontal insets clearing rounded OLED corners)
  - `~/.config/omamobile/screen-corners.json` (logical per-corner screen radii & edge insets)
  - `~/.config/omacam/lenses.toml`          (`libcamera` `/andy/camera/<id>` lens table)

No per-phone presets: any Android phone running `andy` gets display scaling,
screen-matched corner rounding, cutout clearance and camera lens mapping on first
boot. When the framework reports no display geometry, nothing is written and the
exit status is 1, so a device preset from `devices/<codename>/` stays in effect.
"""
import argparse
import json
import os
import sys


DESIGN_WIDTH_PX = 480.0


def display_info_to_geometry(display_info):
    """Normalize an `org.andy.Display.DisplayInfo` record into the display geometry dict."""
    if not isinstance(display_info, dict) or not display_info.get("widthPx"):
        raise ValueError("display info carries no widthPx")
    rates = [float(r) for r in (display_info.get("refreshRatesHz") or []) if r]
    refresh_hz = max(rates) if rates else float(display_info.get("refreshHz") or 60)
    base_r = int(display_info.get("roundedCornerRadiusPx") or 0)
    corners = display_info.get("cornerRadiusPx")
    if not isinstance(corners, dict):
        tl = int(display_info.get("roundedCornerTopLeftPx") if display_info.get("roundedCornerTopLeftPx") is not None else base_r)
        tr = int(display_info.get("roundedCornerTopRightPx") if display_info.get("roundedCornerTopRightPx") is not None else base_r)
        bl = int(display_info.get("roundedCornerBottomLeftPx") if display_info.get("roundedCornerBottomLeftPx") is not None else base_r)
        br = int(display_info.get("roundedCornerBottomRightPx") if display_info.get("roundedCornerBottomRightPx") is not None else base_r)
        corners = {
            "topLeft": max(0, tl),
            "topRight": max(0, tr),
            "bottomLeft": max(0, bl),
            "bottomRight": max(0, br),
        }
    return {
        "widthPx": int(display_info["widthPx"]),
        "heightPx": int(display_info.get("heightPx") or 2400),
        "refreshHz": refresh_hz,
        "statusBarHeightPx": int(display_info.get("statusBarHeightPx") or 0),
        "cutoutRects": list(display_info.get("cutoutRects") or []),
        "cornerRadiusPx": corners,
    }


def select_internal_display(displays):
    """Pick the primary internal display from an `org.andy.Display.GetInfo` displays list."""
    if not isinstance(displays, list):
        return None
    for d in displays:
        if isinstance(d, dict) and str(d.get("kind") or "").lower() == "internal" and d.get("widthPx"):
            return d
    for d in displays:
        if isinstance(d, dict) and d.get("id") == 0 and d.get("widthPx"):
            return d
    for d in displays:
        if isinstance(d, dict) and d.get("widthPx"):
            return d
    return None


def unwrap_hardware_info(payload):
    """Accept a raw hardware dict, `GetHardware`, or `Display.GetInfo` reply parameters."""
    if not isinstance(payload, dict):
        raise ValueError("hardware info payload must be a JSON object")
    if isinstance(payload.get("displays"), list):
        primary = select_internal_display(payload["displays"])
        if primary is not None:
            return {
                "device": payload.get("device") or "andy",
                "display": display_info_to_geometry(primary),
                "cameras": payload.get("cameras") or [],
            }
    hw = payload.get("hardware") if isinstance(payload.get("hardware"), dict) else payload
    if not isinstance(hw.get("display"), dict) or not hw["display"].get("widthPx"):
        raise ValueError("hardware info carries no display geometry (display.widthPx)")
    return hw


def camera_info_to_lens(info):
    """Map an `org.andy.Camera.CameraInfo` record onto the lens fields used below."""
    facing = str(info.get("facing") or "back")
    cam = {
        "id": str(info.get("id", "0")),
        "facing": facing,
        "role": str(info.get("role") or ("front" if facing == "front" else "main")),
        "maxWidth": info.get("maxWidth"),
        "maxHeight": info.get("maxHeight"),
    }
    for key in ("libcameraId", "focalLengthMm", "aperture", "autofocus", "modes"):
        if key in info:
            cam[key] = info[key]
    return cam


def compute_display_config(display):
    """Compute Hyprland scale, top-bar height, and horizontal corner cutout insets."""
    w = int(display.get("widthPx") or 1080)
    h = int(display.get("heightPx") or 2400)
    hz = int(round(float(display.get("refreshHz") or 60)))
    status_bar_px = int(display.get("statusBarHeightPx") or 0)

    scale = round(max(1.0, min(4.0, w / DESIGN_WIDTH_PX)), 2)

    # Find top-edge cutout (camera punch-hole or notch) if present.
    top_cutout = None
    for r in display.get("cutoutRects") or []:
        if not isinstance(r, dict):
            continue
        top = int(r.get("top") or 0)
        bottom = int(r.get("bottom") or 0)
        if bottom > top and top < h * 0.25:
            top_cutout = (top, bottom)
            break

    if top_cutout is not None:
        top, bottom = top_cutout
        cy = (top + bottom) / 2.0
        if status_bar_px >= bottom:
            bar_px = float(status_bar_px)
        else:
            bar_px = max(2.0 * cy, float(bottom + top))
        size_horizontal = max(36, min(68, int(round(bar_px / scale))))
    elif status_bar_px > 0:
        size_horizontal = max(36, min(64, int(round(status_bar_px / scale))))
    else:
        size_horizontal = 44

    corners = display.get("cornerRadiusPx") or {}
    base_r = int(display.get("roundedCornerRadiusPx") or 0)
    tl = int(corners.get("topLeft") if corners.get("topLeft") is not None else base_r)
    tr = int(corners.get("topRight") if corners.get("topRight") is not None else base_r)
    bl = int(corners.get("bottomLeft") if corners.get("bottomLeft") is not None else base_r)
    br = int(corners.get("bottomRight") if corners.get("bottomRight") is not None else base_r)

    # Logical corner radii in Hyprland/Quickshell coordinate space.
    tl_log = int(round(tl / scale)) if tl > 0 else 0
    tr_log = int(round(tr / scale)) if tr > 0 else 0
    bl_log = int(round(bl / scale)) if bl > 0 else 0
    br_log = int(round(br / scale)) if br > 0 else 0
    top_log = max(tl_log, tr_log)
    bot_log = max(bl_log, br_log)
    screen_radius = max(top_log, bot_log)

    # 0.587 clears the top circular corner arc inside the top bar height cleanly.
    inset_left = int(round((tl / scale) * 0.587)) if tl > 0 else 0
    inset_right = int(round((tr / scale) * 0.587)) if tr > 0 else 0
    # Bottom corner clearance for dock/launcher/notification shade (~0.43 * bottom radius).
    bottom_inset = max(8, min(40, int(round(bot_log * 0.43)))) if bot_log > 0 else 0
    # Window & card rounding proportional to the physical screen corners (0 on square panels).
    ui_radius = max(10, min(28, int(round(screen_radius * 0.45)))) if screen_radius > 0 else 0
    # Full physical corner radii in logical px; outer sheets subtract their actual edge gap
    # (e.g. Style.gapsOut) at runtime so zero square corner ever protrudes past the glass bezel.
    sheet_top_radius = top_log if top_log > 0 else 0
    sheet_bottom_radius = bot_log if bot_log > 0 else 0

    return {
        "widthPx": w,
        "heightPx": h,
        "refreshHz": hz,
        "scale": scale,
        "sizeHorizontal": size_horizontal,
        "cutoutLeft": inset_left,
        "cutoutRight": inset_right,
        "bottomInset": bottom_inset,
        "panelWidthPx": w,
        "cornerRadiusPx": max(tl, tr, bl, br),
        "screenCornerRadius": screen_radius,
        "screenCornerTopLeft": tl_log,
        "screenCornerTopRight": tr_log,
        "screenCornerBottomLeft": bl_log,
        "screenCornerBottomRight": br_log,
        "uiCornerRadius": ui_radius,
        "sheetTopRadius": sheet_top_radius,
        "sheetBottomRadius": sheet_bottom_radius,
    }


def _pick_mode(modes, max_w, max_h, prefer_cap=None):
    valid = []
    for m in modes or []:
        if isinstance(m, (list, tuple)) and len(m) == 2:
            mw, mh = int(m[0]), int(m[1])
            if mw >= 320 and mh >= 240:
                valid.append((mw, mh))
    if not valid:
        if prefer_cap:
            return [min(max_w, prefer_cap[0]), min(max_h, prefer_cap[1])]
        return [max_w, max_h]

    # Prefer 4:3 modes (standard camera sensor aspect ratio) when available.
    four_three = [m for m in valid if abs((m[0] / m[1]) - (4.0 / 3.0)) < 0.06]
    pool = four_three if four_three else valid
    if prefer_cap:
        capped = [m for m in pool if m[0] <= prefer_cap[0] and m[1] <= prefer_cap[1]]
        if capped:
            best = max(capped, key=lambda m: m[0] * m[1])
            return [best[0], best[1]]
    best = max(pool, key=lambda m: m[0] * m[1])
    return [best[0], best[1]]


def render_display_lua(cfg):
    scale_s = f"{cfg['scale']:g}"
    return (
        "-- SPDX-License-Identifier: MIT\n"
        "-- Auto-generated by andy-omamobile-autoconfig from live hardware info.\n"
        "hl.config({\n"
        f"  monitor = {{ \", {cfg['widthPx']}x{cfg['heightPx']}@{cfg['refreshHz']}, 0x0, {scale_s}\" }},\n"
        "})\n"
    )


def render_shell_toml(cfg):
    return (
        "# SPDX-License-Identifier: MIT\n"
        "# Auto-generated by andy-omamobile-autoconfig from live hardware info.\n\n"
        "[bar]\n"
        "scale-with-font = false\n"
        f"size-horizontal = {cfg['sizeHorizontal']}\n"
    )


def render_bar_cutout_json(cfg):
    return json.dumps({"left": cfg["cutoutLeft"], "right": cfg["cutoutRight"]}, indent=2) + "\n"


def render_screen_corners_json(cfg):
    return json.dumps(
        {
            "panelWidthPx": int(cfg.get("panelWidthPx") or 0),
            "cornerRadiusPx": int(cfg.get("cornerRadiusPx") or 0),
            "radius": int(cfg.get("screenCornerRadius") or 0),
            "topLeft": int(cfg.get("screenCornerTopLeft") or 0),
            "topRight": int(cfg.get("screenCornerTopRight") or 0),
            "bottomLeft": int(cfg.get("screenCornerBottomLeft") or 0),
            "bottomRight": int(cfg.get("screenCornerBottomRight") or 0),
            "uiRadius": int(cfg.get("uiCornerRadius") or 0),
            "sheetTopRadius": int(cfg.get("sheetTopRadius") or 0),
            "sheetBottomRadius": int(cfg.get("sheetBottomRadius") or 0),
            "bottomInset": int(cfg.get("bottomInset") or 0),
            "barLeft": int(cfg.get("cutoutLeft") or 0),
            "barRight": int(cfg.get("cutoutRight") or 0),
        },
        indent=2,
    ) + "\n"


def render_lenses_toml(device_name, cameras):
    if not cameras:
        return None
    main_focal = None
    for c in cameras:
        if str(c.get("role") or "").lower() == "main" and str(c.get("facing") or "") != "front":
            main_focal = float(c.get("focalLengthMm") or 0) or None
            break
    if not main_focal:
        for c in cameras:
            if str(c.get("facing") or "") != "front":
                main_focal = float(c.get("focalLengthMm") or 0) or None
                break

    lines = [
        "# SPDX-License-Identifier: MIT",
        "# Auto-generated by andy-omamobile-autoconfig from live Camera2 metadata.",
        "",
        f'device = "{device_name or "andy"}"',
        "max_zoom = 10.0",
        "",
    ]
    role_names = {"main": "Main", "ultrawide": "Ultrawide", "telephoto": "Telephoto", "front": "Front"}
    for c in cameras:
        facing = str(c.get("facing") or "back").lower()
        role = str(c.get("role") or ("front" if facing == "front" else "main")).lower()
        name = role_names.get(role, role.capitalize())
        cid = str(c.get("libcameraId") or f"/andy/camera/{c.get('id', '0')}")
        focal_mm = round(float(c.get("focalLengthMm") or 5.0), 2)
        f_num = round(float(c.get("aperture") or 2.0), 2)
        if role in ("main", "front") or not main_focal:
            zoom = 1.0
        else:
            zoom = round(max(0.25, min(10.0, focal_mm / main_focal)), 2)
        focal_35 = max(12, min(200, int(round(24.0 * zoom))))
        max_w = int(c.get("maxWidth") or 4096)
        max_h = int(c.get("maxHeight") or 3072)
        modes = c.get("modes") or []
        preview = _pick_mode(modes, max_w, max_h, prefer_cap=(1920, 1440))
        still = _pick_mode(modes, max_w, max_h)
        af = "true" if bool(c.get("autofocus")) else "false"

        lines.extend([
            "[[lens]]",
            f'role = "{role}"',
            f'name = "{name}"',
            f'id = "{cid}"',
            f"zoom = {zoom:g}",
            f"f_number = {f_num:g}",
            f"focal_length_35mm = {focal_35}",
            f"focal_length_mm = {focal_mm:g}",
            "base_iso = 50",
            f"preview = [{preview[0]}, {preview[1]}]",
            f"still = [{still[0]}, {still[1]}]",
            f"autofocus = {af}",
        ])
        if facing == "front":
            lines.append("mirror = true")
        lines.append("")
    return "\n".join(lines)


def query_live_hardware_info():
    sys.path.insert(0, "/usr/lib/omamobile")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from omamobile_varlink import Connection

    with Connection() as conn:
        hw_reply = conn.call("org.andy.System.GetHardware")
        hw_raw = hw_reply.get("hardware") if isinstance(hw_reply.get("hardware"), dict) else hw_reply
        display_geom = None
        if isinstance(hw_raw.get("display"), dict) and hw_raw["display"].get("widthPx"):
            display_geom = hw_raw["display"]
        else:
            disp_reply = conn.call("org.andy.Display.GetInfo")
            primary = select_internal_display(disp_reply.get("displays") or [])
            if primary is not None:
                display_geom = display_info_to_geometry(primary)
        if not display_geom:
            raise ValueError("framework reported no internal display geometry")
        hw = dict(hw_raw, display=display_geom)
        if not isinstance(hw.get("cameras"), list):
            cams = conn.call("org.andy.Camera.List").get("cameras") or []
            hw = dict(hw, cameras=[camera_info_to_lens(c) for c in cams])
    return hw


def write_text(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def apply_autoconfig(hw_info, home_dir, system_cutout_path=None, system_corners_path=None):
    lock_file = os.path.join(home_dir, ".config", "andy", "autoconfig.lock")
    if os.path.exists(lock_file):
        return False

    cfg = compute_display_config(hw_info.get("display") or {})
    write_text(os.path.join(home_dir, ".config", "andy", "display.lua"), render_display_lua(cfg))
    write_text(os.path.join(home_dir, ".config", "omarchy", "shell.toml"), render_shell_toml(cfg))

    cutout_json = render_bar_cutout_json(cfg)
    write_text(os.path.join(home_dir, ".config", "omamobile", "bar-cutout.json"), cutout_json)
    if system_cutout_path and os.access(os.path.dirname(system_cutout_path), os.W_OK):
        write_text(system_cutout_path, cutout_json)

    corners_json = render_screen_corners_json(cfg)
    write_text(os.path.join(home_dir, ".config", "omamobile", "screen-corners.json"), corners_json)
    if system_corners_path and os.access(os.path.dirname(system_corners_path), os.W_OK):
        write_text(system_corners_path, corners_json)

    lenses_toml = render_lenses_toml(hw_info.get("device"), hw_info.get("cameras") or [])
    if lenses_toml:
        write_text(os.path.join(home_dir, ".config", "omacam", "lenses.toml"), lenses_toml)
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate omamobile configs from live andy hardware info.")
    ap.add_argument("--input", help="Read hardware info JSON (raw or org.andy.System.GetHardware reply) from file instead of the framework")
    ap.add_argument("--home", default=os.path.expanduser("~"), help="Target home directory")
    ap.add_argument("--system-cutout", default="/usr/share/omamobile/shell/bar-cutout.json",
                    help="Optional system bar-cutout.json path updated when writable")
    ap.add_argument("--system-corners", default="/usr/share/omamobile/shell/screen-corners.json",
                    help="Optional system screen-corners.json path updated when writable")
    args = ap.parse_args(argv)

    try:
        if args.input:
            with open(args.input, "r", encoding="utf-8") as f:
                hw_info = unwrap_hardware_info(json.load(f))
        else:
            hw_info = query_live_hardware_info()
    except Exception as e:  # socket, Varlink error reply or missing geometry
        print(f"andy-omamobile-autoconfig: {e}", file=sys.stderr)
        return 1

    apply_autoconfig(
        hw_info,
        args.home,
        system_cutout_path=args.system_cutout,
        system_corners_path=args.system_corners,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
