# `omamobile/` — Thin `omamobile`-on-`andy` Adapter

This directory holds the thin configuration and rootfs adapter that runs unmodified **[derekross/omamobile](https://github.com/derekross/omamobile)** (`omamobile-shell`, `omacam`, `omaphone`, `omamessages`, `omamobile-settings`) on top of **[fbalazsy/andy](https://github.com/fbalazsy/andy)** with `ANDY_PROFILE=omamobile`.

These adapter files are submitted upstream to `derekross/omamobile` as `device/andy/` (**[derekross/omamobile#1352](https://github.com/derekross/omamobile/pull/1352)**). Once merged upstream, `BRINGUP.md` can source them directly from `omamobile/device/andy/`.
