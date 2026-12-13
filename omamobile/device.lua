-- SPDX-License-Identifier: MIT
-- Generic `andy` Android-host substrate device hook for unmodified upstream omamobile-shell.
-- Installed at /usr/share/omamobile/hypr/device.lua (loaded at the end of
-- upstream omamobile-shell/hypr/phone.lua with zero UI fork).
--
-- Per-device display geometry (resolution, refresh rate, scale) is read from
-- $ANDY_MONITOR_RULE or an optional /etc/andy/display.lua override generated
-- during device bring-up (defaults to ", preferred, 0x0, auto").

local function path_exists(p)
  local f = io.open(p, "r")
  if f then
    f:close()
    return true
  end
  return false
end

-- 1. Nested Wayland output matching AndySurface
local monitor_rule = os.getenv("ANDY_MONITOR_RULE") or ", preferred, 0x0, auto"
hl.config({
  monitor = { monitor_rule },
})

if path_exists("/etc/andy/display.lua") then
  dofile("/etc/andy/display.lua")
end
local home = os.getenv("HOME")
if home and path_exists(home .. "/.config/andy/display.lua") then
  dofile(home .. "/.config/andy/display.lua")
end

-- 2. Hardware GPU acceleration (DRM / Qualcomm KGSL Turnip+Zink / software fallback)
--    and single Linux IME (squeekboard). Android LatinIME stays suppressed on AndySurface.
hl.env("PATH", "/home/andy/.local/bin:/usr/local/bin:/usr/share/omarchy/bin:/usr/bin:/bin")
hl.env("AQ_BACKENDS", "wayland")
hl.env("AQ_DMABUF_HEAP", "/dev/dma_heap/system")
hl.env("QT_QPA_PLATFORM", "wayland")
hl.env("QT_IM_MODULE", "wayland")
hl.env("GTK_IM_MODULE", "wayland")
hl.env("INPUT_METHOD", "none")
hl.env("XMODIFIERS", "@im=none")
hl.env("MESA_SHADER_CACHE_DIR", "/var/cache/mesa_shader_cache")
hl.env("GLYCIN_DISABLE_SANDBOX", "1")
hl.env("MOZ_ENABLE_WAYLAND", "1")
hl.env("MOZ_USE_XINPUT2", "1")
hl.env("NODEVICE_SELECT", "1")
hl.env("VK_LOADER_LAYERS_DISABLE", "~implicit~")
hl.env("NO_AT_BRIDGE", "1")
hl.env("QT_LINUX_ACCESSIBILITY_ALWAYS_ON", "0")
hl.env("GIO_USE_VFS", "local")
hl.env("MALLOC_ARENA_MAX", "2")
hl.env("MALLOC_MMAP_THRESHOLD_", "131072")
hl.env("MALLOC_TRIM_THRESHOLD_", "65536")
hl.env("MESA_DISK_CACHE_SINGLE_FILE", "1")
hl.env("QT_QUICK_FRAME_SYNCHRONOUS_HOVER_INTERVAL", "-1")

if path_exists("/dev/dri/renderD128") then
  hl.env("QSG_RHI_BACKEND", "vulkan")
  hl.env("GSK_RENDERER", "vulkan")
elseif path_exists("/dev/kgsl-3d0") then
  -- Hardware Qualcomm KGSL GPU pipeline:
  --   * Hyprland composites on Turnip+Zink -> zero-copy DMA-BUF -> Vulkan presenter
  --   * Hyprland advertises zwp_linux_dmabuf_v1 on wayland-1 (via libandy_kgsl_egl.so)
  --   * Qt6 / Quickshell / omamobile-settings render natively on Turnip Vulkan
  --   * GTK4 apps (omacam, omaphone, omamessages) render natively on Turnip Vulkan
  --   * OpenGL/EGL apps (Firefox WebRender) render on Turnip Vulkan via Zink+Kopper
  hl.env("VK_ICD_FILENAMES", "/usr/share/vulkan/icd.d/freedreno_icd.json")
  hl.env("MESA_LOADER_DRIVER_OVERRIDE", "zink")
  hl.env("MESA_VK_WSI_PRESENT_MODE", "mailbox")
  hl.env("LD_PRELOAD", "/usr/local/lib/libandy_kgsl_egl.so")
  hl.env("QSG_RHI_BACKEND", "vulkan")
  hl.env("QSG_RENDER_LOOP", "threaded")
  hl.env("QV4_FORCE_INTERPRETER", "1")
  hl.env("QS_DISABLE_DMABUF", "1")
  hl.env("GSK_RENDERER", "vulkan")
else
  hl.env("GALLIUM_DRIVER", "llvmpipe")
  hl.env("LP_NUM_THREADS", "6")
  hl.env("QSG_RHI_BACKEND", "opengl")
  hl.env("GSK_RENDERER", "gl")
end

-- 3. Smooth high-refresh compositing + vanilla omamobile lockscreen (ext-session-lock-v1).
--    `damage_tracking = 1` (monitor) still renders the full monitor on non-empty damage
--    (avoiding mode=2 partial-damage buffer_age artefacts) while skipping zero-damage frames.
hl.config({
  debug = {
    damage_tracking = 1,
    disable_logs = not path_exists("/home/andy/Phone/Download/.andy-debug-log"),
  },
  render = {
    cm_enabled = false,
  },
  misc = {
    allow_session_lock_restore = true,
    disable_hyprland_logo = true,
    disable_splash_rendering = true,
    disable_watchdog_warning = true,
    key_press_enables_dpms = true,
    mouse_move_enables_dpms = true,
  },
  cursor = {
    inactive_timeout = 1,
    hide_on_touch = true,
  },
  decoration = {
    blur = {
      enabled = false,
      size = 4,
      passes = 1,
      new_optimizations = true,
    },
    shadow = {
      enabled = false,
    },
  },
  animations = {
    enabled = true,
    bezier = { "snappy, 0.2, 0.95, 0.2, 1.0" },
    animation = {
      "windows, 1, 2.5, snappy",
      "windowsOut, 1, 2.0, snappy",
      "layers, 1, 2.0, snappy",
      "fade, 1, 2.0, snappy",
      "workspaces, 1, 2.5, snappy",
    },
  },
  xwayland = {
    enabled = true,
    force_zero_scaling = true,
  },
})

-- Instant App Switcher & App Drawer mapping with zero compositor layer fade/squash on rotation
pcall(hl.layer_rule, { match = { namespace = "^omamobile-switcher$" }, no_anim = true })
pcall(hl.layer_rule, { match = { namespace = "^omamobile-launcher$" }, no_anim = true })

-- 3b. Optional 1:1 live app-window morphing plugin (hyprmorph).
--     `hl.plugin.load` is declarative in Hyprland (matching Omarchy's workspace-modes.lua):
--     it must be called on every config pass so `updateConfigPlugins` keeps the plugin
--     loaded instead of unloading & reloading in a loop. The first pass loads the plugin
--     and triggers one config reload; the second pass finds `hl.plugin.hyprmorph` and
--     applies its options without reloading again.
local HYPRMORPH = "/usr/local/lib/hyprmorph.so"
if path_exists(HYPRMORPH) and hl.plugin and hl.plugin.load then
  pcall(hl.plugin.load, HYPRMORPH)
  if hl.plugin.hyprmorph then
    hl.config({
      plugin = {
        hyprmorph = {
          enable = true,
          touch_edge = false,
          card_rounding = 24,
        },
      },
    })
    pcall(hl.animation, { leaf = "hyprmorphSettle", enabled = true, speed = 1.4, bezier = "easeOutQuint" })
    pcall(hl.animation, { leaf = "hyprmorphHome", enabled = true, speed = 1.6, bezier = "easeOutQuint" })
  end
end

-- 4. Start squeekboard OSK, omatel-agent, and andy-autorotate directly in zero-systemd containers
-- (`omarchy-launch-shell` is started automatically by Omarchy's default/hypr/autostart.lua,
-- and `andyd` is already started by andy-session).
o.launch_on_start("squeekboard")
o.launch_on_start("omatel-agent")
o.launch_on_start("andy-autorotate")
