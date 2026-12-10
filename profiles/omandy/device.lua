-- SPDX-License-Identifier: MIT
-- andy Linux-on-Android substrate device hook for unmodified upstream omamobile-shell.
-- Installed at /usr/share/omamobile/hypr/device.lua (loaded at the end of
-- upstream omamobile-shell/hypr/phone.lua with zero UI fork).
--
-- Target display: Reference phone (1080x2412@120 example) 1080x2412 @ 120 Hz, scale 2.25
-- -> exact 480x1072 logical pixels matching omamobile-shell's 480 px design width.

-- 1. Nested Wayland output matching AndySurfaceHost (1080x2412 @ 120 Hz, 2.25x -> 480x1072 logical)
hl.config({
  monitor = { ", 1080x2412@120, 0x0, 2.25" },
})

-- 2. Hardware Adreno 730 acceleration (Turnip KGSL Vulkan + Zink) + single Linux IME (squeekboard)
-- Android LatinIME is permanently suppressed on AndySurfaceHost (SOFT_INPUT_STATE_ALWAYS_HIDDEN).
local function path_exists(p)
  local f = io.open(p, "r")
  if f then
    f:close()
    return true
  end
  return false
end

hl.env("PATH", "/home/andy/.local/bin:/usr/local/bin:/usr/share/omarchy/bin:/usr/bin:/bin")
hl.env("AQ_BACKENDS", "wayland")
hl.env("AQ_DMABUF_HEAP", "/dev/dma_heap/system")
hl.env("QT_QPA_PLATFORM", "wayland")
hl.env("QT_IM_MODULE", "wayland")
hl.env("GTK_IM_MODULE", "wayland")
hl.env("INPUT_METHOD", "none")
hl.env("XMODIFIERS", "@im=none")
hl.env("MESA_SHADER_CACHE_DIR", "/var/cache/mesa_shader_cache")
hl.env("ANDY_MCP_SOCK", "/run/andy/mcp.sock")
hl.env("GLYCIN_DISABLE_SANDBOX", "1")
hl.env("MOZ_ENABLE_WAYLAND", "1")
hl.env("MOZ_USE_XINPUT2", "1")
hl.env("NODEVICE_SELECT", "1")
hl.env("VK_LOADER_LAYERS_DISABLE", "~implicit~")

if path_exists("/dev/dri/renderD128") then
  hl.env("QSG_RHI_BACKEND", "vulkan")
  hl.env("GSK_RENDERER", "vulkan")
elseif path_exists("/dev/kgsl-3d0") then
  -- End-to-end 100% hardware Adreno 730 GPU pipeline on Qualcomm KGSL:
  --   * Hyprland composites on Turnip+Zink -> zero-copy DMA-BUF -> 120 Hz Vulkan presenter
  --   * Hyprland advertises zwp_linux_dmabuf_v1 on wayland-1 (via libandy_kgsl_egl.so)
  --   * Qt6 / Quickshell / omamobile-settings render natively on Turnip Vulkan 1.4 (QSG_RHI_BACKEND=vulkan)
  --   * GTK4 apps (Files, Write, Loupe, omacam, omaphone, omamessages) render natively on Turnip Vulkan (GSK_RENDERER=vulkan)
  --   * OpenGL/EGL apps (Firefox WebRender) render on Turnip Vulkan via Mesa Wayland Zink+Kopper
  hl.env("VK_ICD_FILENAMES", "/usr/share/vulkan/icd.d/freedreno_icd.json")
  hl.env("MESA_LOADER_DRIVER_OVERRIDE", "zink")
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

-- 3. Crisp 120 Hz Adreno 730 compositing + vanilla omamobile lockscreen (ext-session-lock-v1).
--    `damage_tracking = 0` redraws the full 1080x2412 tile-based GMEM framebuffer every VSYNC (<0.2 ms on Adreno 730),
--    eliminating multi-buffer DMA-BUF FBO buffer-age partial-damage ghosting/stutter artefacts during horizontal scrolling.
hl.config({
  debug = {
    damage_tracking = 0,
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

-- 4. Start squeekboard OSK and omatel-agent directly since `andy` runs zero systemd PID 1
-- (`omarchy-launch-shell` is started automatically by Omarchy's default/hypr/autostart.lua,
-- and `andyd` is already started by andy-session).
o.launch_on_start("squeekboard")
o.launch_on_start("omatel-agent")
o.launch_on_start("andy-autorotate")
