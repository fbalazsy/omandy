#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Declarative upstream PR stager for `build-omamobile-rootfs.sh`.

Applies active open upstream PRs listed in `upstream-prs.json` into a target
rootfs so every default `omandy` build runs and tests the exact patches we
maintain upstream. Compiled artifacts are cached by PR head SHA under
`--cache-dir` so incremental rootfs rebuilds reuse them in seconds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request

VALID_KINDS = {
    "omamobile-shell-files",
    "omamobile-shell-patch",
    "omamobile-omarchy-patches",
    "omarchy-patch",
    "cargo-bin",
    "hyprland-pkg",
    "qt6-declarative-pkg",
}


def load_manifest(path: pathlib.Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"unsupported schema_version: {data.get('schema_version')!r}")
    prs = data.get("prs")
    if not isinstance(prs, list) or not prs:
        raise ValueError("manifest must contain a non-empty 'prs' list")
    validate_manifest(prs)
    return prs


def validate_manifest(prs: list[dict]) -> None:
    seen_ids: set[str] = set()
    seen_targets: dict[str, str] = {}
    for entry in prs:
        for req in ("id", "repo", "pr", "fork", "head_sha", "kind", "summary"):
            if req not in entry or not entry[req]:
                raise ValueError(f"entry missing required field {req!r}: {entry}")
        eid = entry["id"]
        if eid in seen_ids:
            raise ValueError(f"duplicate PR id: {eid}")
        seen_ids.add(eid)
        kind = entry["kind"]
        if kind not in VALID_KINDS:
            raise ValueError(f"{eid}: unknown kind {kind!r}")
        sha = entry["head_sha"]
        if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha.lower()):
            raise ValueError(f"{eid}: head_sha must be a 40-char hex SHA, got {sha!r}")

        if kind in ("omamobile-shell-files", "omamobile-omarchy-patches"):
            files = entry.get("files") or []
            if not files:
                raise ValueError(f"{eid}: files list cannot be empty")
            for spec in files:
                dst = spec["dst"].lstrip("/")
                if dst in seen_targets:
                    raise ValueError(
                        f"overlapping target path {dst!r} between {seen_targets[dst]} and {eid}"
                    )
                seen_targets[dst] = eid
        elif kind in ("omarchy-patch", "omamobile-shell-patch"):
            if not entry.get("include_prefixes"):
                raise ValueError(f"{eid}: include_prefixes required")
        elif kind == "cargo-bin":
            for k in ("cargo_package", "bin_name", "install_path"):
                if not entry.get(k):
                    raise ValueError(f"{eid}: missing {k}")
        elif kind in ("hyprland-pkg", "qt6-declarative-pkg"):
            for k in ("pkgver", "patches", "install_path"):
                if not entry.get(k):
                    raise ValueError(f"{eid}: missing {k}")
            for ex in entry.get("extra_patches") or []:
                for k in ("id", "repo", "pr", "fork", "head_sha", "path"):
                    if not ex.get(k):
                        raise ValueError(f"{eid}: extra_patches item missing {k}")
                ex_sha = ex["head_sha"]
                if len(ex_sha) != 40 or any(c not in "0123456789abcdef" for c in ex_sha.lower()):
                    raise ValueError(f"{eid}: extra_patches head_sha must be 40-char hex, got {ex_sha!r}")


def fetch_url(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "omandy-pr-stager/1"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def atomic_install(src_bytes: bytes, dst: pathlib.Path, mode: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Ensure parent directories stay traversable (never 0644 on dirs).
    tmp = dst.with_name(f".{dst.name}.omandy.tmp.{os.getpid()}")
    tmp.write_bytes(src_bytes)
    os.chmod(tmp, mode)
    os.replace(tmp, dst)


def filter_patch_by_prefixes(patch_text: str, prefixes: list[str]) -> str:
    """Keep only `diff --git` sections whose target path starts with any prefix."""
    sections: list[str] = []
    cur: list[str] = []
    for line in patch_text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            if cur:
                sections.append("".join(cur))
            cur = [line]
        elif cur:
            cur.append(line)
    if cur:
        sections.append("".join(cur))

    kept: list[str] = []
    for sec in sections:
        first = sec.splitlines()[0]
        parts = first.split()
        if len(parts) < 4:
            continue
        b_path = parts[3]
        if b_path.startswith("b/"):
            b_path = b_path[2:]
        if any(b_path.startswith(pref) for pref in prefixes):
            kept.append(sec)
    return "".join(kept)


def apply_omamobile_shell_files(entry: dict, rootfs: pathlib.Path, cache_dir: pathlib.Path) -> None:
    sha = entry["head_sha"]
    fork = entry["fork"]
    pr_cache = cache_dir / f"{entry['id']}-{sha[:12]}"
    pr_cache.mkdir(parents=True, exist_ok=True)
    for spec in entry["files"]:
        src_rel = spec["src"]
        dst_path = rootfs / spec["dst"].lstrip("/")
        mode = int(spec.get("mode", "0644"), 8)
        cached = pr_cache / hashlib.sha256(src_rel.encode()).hexdigest()[:16]
        if cached.is_file():
            data = cached.read_bytes()
        else:
            url = f"https://raw.githubusercontent.com/{fork}/{sha}/{src_rel}"
            data = fetch_url(url)
            cached.write_bytes(data)
        atomic_install(data, dst_path, mode)
    print(f"  applied {entry['id']} ({len(entry['files'])} files)")


def apply_omamobile_omarchy_patches(entry: dict, rootfs: pathlib.Path, cache_dir: pathlib.Path) -> None:
    apply_omamobile_shell_files(entry, rootfs, cache_dir)
    tool = rootfs / "usr/bin/omamobile-omarchy-patches"
    if not tool.is_file():
        print(f"  skip {entry['id']} re-apply: {tool} missing")
        return
    res = subprocess.run(
        [sys.executable, "-I", str(tool), "apply", "--root", str(rootfs), "--quiet"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        print(
            f"  warn {entry['id']}: omamobile-omarchy-patches apply returned {res.returncode}: "
            f"{(res.stderr or res.stdout).strip()}",
            file=sys.stderr,
        )
    else:
        print(f"  re-applied omamobile-omarchy series for {entry['id']}")


def apply_omamobile_shell_patch(entry: dict, rootfs: pathlib.Path, cache_dir: pathlib.Path) -> None:
    sha = entry["head_sha"]
    repo = entry["repo"]
    pr_num = entry["pr"]
    pr_cache = cache_dir / f"{entry['id']}-{sha[:12]}"
    pr_cache.mkdir(parents=True, exist_ok=True)
    patch_cache = pr_cache / "filtered.patch"
    if patch_cache.is_file():
        filtered = patch_cache.read_text(encoding="utf-8")
    else:
        raw = fetch_url(f"https://github.com/{repo}/pull/{pr_num}.patch").decode("utf-8", errors="replace")
        filtered = filter_patch_by_prefixes(raw, entry["include_prefixes"])
        if not filtered.strip():
            raise RuntimeError(f"{entry['id']}: filtered patch is empty for {entry['include_prefixes']}")
        filtered = filtered.replace("a/packages/omamobile-shell/", "a/").replace("b/packages/omamobile-shell/", "b/")
        patch_cache.write_text(filtered, encoding="utf-8")

    target_dir = rootfs / "usr/share/omamobile/shell"
    if not target_dir.is_dir():
        print(f"  skip {entry['id']}: {target_dir} missing")
        return

    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False) as tf:
        tf.write(filtered)
        pf = tf.name
    try:
        rev = subprocess.run(
            ["git", "apply", "--unsafe-paths", "-R", "--check", pf],
            cwd=target_dir,
            capture_output=True,
            text=True,
        )
        if rev.returncode == 0:
            print(f"  skip {entry['id']}: already applied")
            return
        fwd = subprocess.run(
            ["git", "apply", "--unsafe-paths", "--whitespace=nowarn", pf],
            cwd=target_dir,
            capture_output=True,
            text=True,
        )
        if fwd.returncode != 0:
            print(
                f"  warn {entry['id']}: patch did not apply cleanly to {target_dir}: {fwd.stderr.strip()}",
                file=sys.stderr,
            )
            return
        print(f"  applied {entry['id']} (git apply)")
    finally:
        os.unlink(pf)


def apply_omarchy_patch(entry: dict, rootfs: pathlib.Path, cache_dir: pathlib.Path) -> None:
    sha = entry["head_sha"]
    repo = entry["repo"]
    pr_num = entry["pr"]
    pr_cache = cache_dir / f"{entry['id']}-{sha[:12]}"
    pr_cache.mkdir(parents=True, exist_ok=True)
    patch_cache = pr_cache / "filtered.patch"
    if patch_cache.is_file():
        filtered = patch_cache.read_text(encoding="utf-8")
    else:
        raw = fetch_url(f"https://github.com/{repo}/pull/{pr_num}.patch").decode("utf-8", errors="replace")
        filtered = filter_patch_by_prefixes(raw, entry["include_prefixes"])
        if not filtered.strip():
            raise RuntimeError(f"{entry['id']}: filtered patch is empty for {entry['include_prefixes']}")
        patch_cache.write_text(filtered, encoding="utf-8")

    target_dir = rootfs / "usr/share/omarchy"
    if not target_dir.is_dir():
        print(f"  skip {entry['id']}: {target_dir} missing")
        return

    with tempfile.NamedTemporaryFile("w", suffix=".patch", delete=False) as tf:
        tf.write(filtered)
        pf = tf.name
    try:
        rev = subprocess.run(
            ["git", "apply", "--unsafe-paths", "-R", "--check", pf],
            cwd=target_dir,
            capture_output=True,
            text=True,
        )
        if rev.returncode == 0:
            print(f"  skip {entry['id']}: already applied")
            return
        # Reverse any superseded omamobile-omarchy patch (e.g. horizontal-only Toast swipe
        # superseded by upstream omarchy PR adding both horizontal and upward touch swipes).
        for patch_name in entry.get("supersede_omamobile_patches") or []:
            sup = rootfs / "usr/share/omamobile/omarchy/patches" / patch_name
            if not sup.is_file():
                continue
            rchk = subprocess.run(
                ["patch", "--batch", "-R", "-p1", "--dry-run", "-i", str(sup)],
                cwd=target_dir,
                capture_output=True,
                text=True,
            )
            if rchk.returncode == 0:
                subprocess.run(
                    ["patch", "--batch", "-R", "-p1", "-i", str(sup)],
                    cwd=target_dir,
                    capture_output=True,
                    text=True,
                )
        fwd = subprocess.run(
            ["git", "apply", "--unsafe-paths", "--whitespace=nowarn", pf],
            cwd=target_dir,
            capture_output=True,
            text=True,
        )
        if fwd.returncode != 0:
            # Fallback to GNU patch with context fuzz when sibling omamobile-omarchy
            # patches (e.g. inline-reply) shift surrounding lines in the same file.
            pfwd = subprocess.run(
                ["patch", "--batch", "-p1", "--fuzz=3", "--no-backup-if-mismatch", "-i", pf],
                cwd=target_dir,
                capture_output=True,
                text=True,
            )
            if pfwd.returncode != 0:
                print(
                    f"  warn {entry['id']}: patch did not apply cleanly to {target_dir} "
                    f"(omarchy package version drift?): {fwd.stderr.strip()}",
                    file=sys.stderr,
                )
                return
            print(f"  applied {entry['id']} (patch --fuzz=3)")
            return
        print(f"  applied {entry['id']} (git apply)")
    finally:
        os.unlink(pf)


def apply_cargo_bin(entry: dict, rootfs: pathlib.Path, cache_dir: pathlib.Path) -> None:
    sha = entry["head_sha"]
    fork = entry["fork"]
    pkg = entry["cargo_package"]
    bin_name = entry["bin_name"]
    pr_cache = cache_dir / f"{entry['id']}-{sha[:12]}"
    cached_bin = pr_cache / bin_name
    if not cached_bin.is_file():
        pr_cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"omandy-{entry['id']}-") as tmp:
            src_dir = pathlib.Path(tmp) / "src"
            subprocess.run(["git", "init", str(src_dir)], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(
                ["git", "-C", str(src_dir), "fetch", "--depth=1", f"https://github.com/{fork}.git", sha],
                check=True,
            )
            subprocess.run(["git", "-C", str(src_dir), "checkout", "--quiet", "FETCH_HEAD"], check=True)
            subprocess.run(
                ["cargo", "build", "--release", "-p", pkg],
                cwd=src_dir,
                check=True,
            )
            built = src_dir / "target/release" / bin_name
            shutil.copy2(built, cached_bin)
            os.chmod(cached_bin, 0o755)
    dst = rootfs / entry["install_path"].lstrip("/")
    atomic_install(cached_bin.read_bytes(), dst, 0o755)
    print(f"  installed {entry['id']} -> /{entry['install_path'].lstrip('/')}")


def apply_hyprland_pkg(entry: dict, rootfs: pathlib.Path, cache_dir: pathlib.Path) -> None:
    sha = entry["head_sha"]
    fork = entry["fork"]
    ver = entry["pkgver"]
    extra = entry.get("extra_patches") or []
    cache_suffix = sha[:12]
    if extra:
        h = hashlib.sha256(
            (sha + ":" + ",".join(f"{e['fork']}@{e['head_sha']}:{e['path']}" for e in extra)).encode()
        ).hexdigest()[:12]
        cache_suffix = f"{sha[:8]}-{h}"
    pr_cache = cache_dir / f"{entry['id']}-{cache_suffix}"
    cached_bin = pr_cache / "Hyprland"
    if not cached_bin.is_file():
        pr_cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="omandy-hyprland-") as tmp:
            tmp_p = pathlib.Path(tmp)
            tarball = tmp_p / f"source-v{ver}.tar.gz"
            tarball.write_bytes(
                fetch_url(f"https://github.com/hyprwm/Hyprland/releases/download/v{ver}/source-v{ver}.tar.gz")
            )
            subprocess.run(["tar", "-xzf", str(tarball), "-C", str(tmp_p)], check=True)
            src_dir = next(p for p in tmp_p.iterdir() if p.is_dir() and "hyprland" in p.name.lower())
            for patch_rel in entry["patches"]:
                pdata = fetch_url(f"https://raw.githubusercontent.com/{fork}/{sha}/{patch_rel}")
                subprocess.run(
                    ["patch", "--batch", "-d", str(src_dir), "-p1", "--fuzz=0"],
                    input=pdata,
                    check=True,
                )
            for ex in extra:
                pdata = fetch_url(f"https://raw.githubusercontent.com/{ex['fork']}/{ex['head_sha']}/{ex['path']}")
                subprocess.run(
                    ["patch", "--batch", "-d", str(src_dir), "-p1", "--fuzz=0"],
                    input=pdata,
                    check=True,
                )
            build_dir = src_dir / "build"
            subprocess.run(
                [
                    "cmake", "-S", str(src_dir), "-B", str(build_dir), "-G", "Ninja",
                    "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_INSTALL_PREFIX=/usr",
                    "-DNO_TESTS=ON",
                ],
                check=True,
            )
            subprocess.run(["cmake", "--build", str(build_dir), "--target", "Hyprland", f"-j{os.cpu_count() or 4}"], check=True)
            shutil.copy2(build_dir / "Hyprland", cached_bin)
            os.chmod(cached_bin, 0o755)
    dst = rootfs / entry["install_path"].lstrip("/")
    atomic_install(cached_bin.read_bytes(), dst, 0o755)
    print(f"  installed {entry['id']} -> /{entry['install_path'].lstrip('/')}")


def apply_qt6_declarative_pkg(entry: dict, rootfs: pathlib.Path, cache_dir: pathlib.Path) -> None:
    sha = entry["head_sha"]
    fork = entry["fork"]
    ver = entry["pkgver"]
    major_minor = ".".join(ver.split(".")[:2])
    pr_cache = cache_dir / f"{entry['id']}-{sha[:12]}"
    soname = pathlib.Path(entry["install_path"]).name
    cached_so = pr_cache / soname
    if not cached_so.is_file():
        pr_cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="omandy-qt6dec-") as tmp:
            tmp_p = pathlib.Path(tmp)
            archive = f"qtdeclarative-everywhere-src-{ver}.tar.xz"
            tarball = tmp_p / archive
            tarball.write_bytes(
                fetch_url(f"https://download.qt.io/official_releases/qt/{major_minor}/{ver}/submodules/{archive}")
            )
            subprocess.run(["tar", "-xJf", str(tarball), "-C", str(tmp_p)], check=True)
            src_dir = tmp_p / f"qtdeclarative-everywhere-src-{ver}"
            for patch_rel in entry["patches"]:
                pdata = fetch_url(f"https://raw.githubusercontent.com/{fork}/{sha}/{patch_rel}")
                subprocess.run(
                    ["patch", "--batch", "-d", str(src_dir), "-p1", "--fuzz=0"],
                    input=pdata,
                    check=True,
                )
            build_dir = tmp_p / "build"
            subprocess.run(
                [
                    "cmake", "-S", str(src_dir), "-B", str(build_dir), "-G", "Ninja",
                    "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_INSTALL_PREFIX=/usr",
                    "-DQT_BUILD_TESTS=OFF", "-DQT_BUILD_EXAMPLES=OFF",
                ],
                check=True,
            )
            subprocess.run(["cmake", "--build", str(build_dir), "--target", "Quick", f"-j{os.cpu_count() or 4}"], check=True)
            shutil.copy2(build_dir / "lib" / soname, cached_so)
            os.chmod(cached_so, 0o755)
    dst = rootfs / entry["install_path"].lstrip("/")
    atomic_install(cached_so.read_bytes(), dst, 0o755)
    print(f"  installed {entry['id']} -> /{entry['install_path'].lstrip('/')}")


def check_github_status(prs: list[dict]) -> int:
    rc = 0
    items: list[tuple[str, str, int, str, str]] = []
    for entry in prs:
        items.append((entry["id"], entry["repo"], entry["pr"], entry["head_sha"], entry["kind"]))
        for ex in entry.get("extra_patches") or []:
            items.append((ex["id"], ex["repo"], ex["pr"], ex["head_sha"], f"{entry['kind']}:extra"))
    for eid, repo, pr_num, want_sha, kind in items:
        res = subprocess.run(
            [
                "gh", "pr", "view", str(pr_num), "--repo", repo,
                "--json", "state,mergeable,headRefOid",
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            print(f"  ERROR {eid} ({repo}#{pr_num}): {res.stderr.strip()}", file=sys.stderr)
            rc = 1
            continue
        info = json.loads(res.stdout)
        state = info["state"]
        mergeable = info.get("mergeable", "?")
        live_sha = info["headRefOid"]
        if state != "OPEN":
            print(f"  PRUNE {eid} ({repo}#{pr_num}): state={state} (remove from upstream-prs.json)")
            rc = 1
        elif live_sha != want_sha:
            print(f"  DRIFT {eid} ({repo}#{pr_num}): manifest={want_sha[:10]} live={live_sha[:10]}")
            rc = 1
        else:
            print(f"  OK    {eid:<16} {repo}#{pr_num:<5} [{state}/{mergeable}] {live_sha[:10]} ({kind})")
    return rc


def main(argv: list[str] | None = None) -> int:
    default_manifest = pathlib.Path(__file__).resolve().parent / "upstream-prs.json"
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", type=pathlib.Path, default=default_manifest)
    ap.add_argument("--rootfs", type=pathlib.Path, help="Target rootfs directory")
    ap.add_argument("--cache-dir", type=pathlib.Path, default=pathlib.Path("/var/cache/andy/rootfs/upstream-prs"))
    ap.add_argument("--only", default="", help="Comma-separated PR ids or kinds to apply")
    ap.add_argument("--skip-native-builds", action="store_true", help="Skip hyprland/qt6/cargo native builds")
    ap.add_argument("--check", action="store_true", help="Validate manifest schema and exit")
    ap.add_argument("--check-github", action="store_true", help="Verify all PRs are OPEN and match head_sha on GitHub")
    args = ap.parse_args(argv)

    prs = load_manifest(args.manifest)
    if args.check:
        print(f"OK: {len(prs)} PR entries validated in {args.manifest}")
        return 0
    if args.check_github:
        return check_github_status(prs)
    if not args.rootfs:
        ap.error("--rootfs is required unless --check or --check-github is given")

    only_set = {tok.strip() for tok in args.only.split(",") if tok.strip()}
    args.cache_dir.mkdir(parents=True, exist_ok=True)

    for entry in prs:
        kind = entry["kind"]
        if only_set and entry["id"] not in only_set and kind not in only_set:
            continue
        if args.skip_native_builds and kind in ("cargo-bin", "hyprland-pkg", "qt6-declarative-pkg"):
            print(f"  skip {entry['id']} (--skip-native-builds)")
            continue
        if kind == "omamobile-shell-files":
            apply_omamobile_shell_files(entry, args.rootfs, args.cache_dir)
        elif kind == "omamobile-omarchy-patches":
            apply_omamobile_omarchy_patches(entry, args.rootfs, args.cache_dir)
        elif kind == "omamobile-shell-patch":
            apply_omamobile_shell_patch(entry, args.rootfs, args.cache_dir)
        elif kind == "omarchy-patch":
            apply_omarchy_patch(entry, args.rootfs, args.cache_dir)
        elif kind == "cargo-bin":
            apply_cargo_bin(entry, args.rootfs, args.cache_dir)
        elif kind == "hyprland-pkg":
            apply_hyprland_pkg(entry, args.rootfs, args.cache_dir)
        elif kind == "qt6-declarative-pkg":
            apply_qt6_declarative_pkg(entry, args.rootfs, args.cache_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
