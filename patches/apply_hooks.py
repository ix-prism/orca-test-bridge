#!/usr/bin/env python3
"""
Minimal, idempotent anchor injector for Snapmaker Orca (gitlab-orca).

Only touches two files inside a disposable git worktree (never the primary repo):
  1. src/slic3r/GUI/GUI_App.cpp
       - #include "orca_test_bridge/BridgeLifecycle.hpp" (under #ifdef ORCA_TEST_BRIDGE)
       - Call start() next to WidgetInspector::enable()
       - Call stop()  next to WidgetInspector::disable()
  2. src/slic3r/GUI/NotificationManager.hpp
       - Add read-only struct NotificationSnapshot & dump_active_notifications()
         guarded by #ifdef ORCA_TEST_BRIDGE.

All other bridge logic (HTTP RPC server, wx main-thread dispatcher, handlers)
lives strictly inside the standalone orca-test-bridge repository.
"""

from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys

GUI_APP_REL = pathlib.Path("src/slic3r/GUI/GUI_App.cpp")
NOTIF_HDR_REL = pathlib.Path("src/slic3r/GUI/NotificationManager.hpp")

INCLUDE_MARKER = '#include "orca_test_bridge/BridgeLifecycle.hpp"'
START_MARKER = "Slic3r::TestBridge::start();"
STOP_MARKER = "Slic3r::TestBridge::stop();"
NOTIF_MARKER = "dump_active_notifications() const"


def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def patch_gui_app(path: pathlib.Path, dry_run: bool) -> tuple[bool, str]:
    raw = path.read_bytes().decode("utf-8")
    updated, changes = patch_gui_app_text(raw, path)
    if updated != raw:
        if not dry_run:
            path.write_bytes(updated.encode("utf-8"))
        return True, f"GUI_App.cpp patched ({', '.join(changes)})"
    return False, "GUI_App.cpp already patched"


def patch_gui_app_text(raw: str, path: pathlib.Path = GUI_APP_REL) -> tuple[str, list[str]]:
    nl = detect_newline(raw)
    updated = raw
    changes: list[str] = []

    if INCLUDE_MARKER not in updated:
        anchor = '#include "WidgetInspector.hpp"'
        if anchor not in updated:
            raise RuntimeError(f"Anchor not found in {path}: {anchor}")
        replacement = (
            anchor
            + nl
            + "#ifdef ORCA_TEST_BRIDGE"
            + nl
            + INCLUDE_MARKER
            + nl
            + "#endif"
        )
        updated = updated.replace(anchor, replacement, 1)
        changes.append("include")

    if STOP_MARKER not in updated:
        anchor = "    WidgetInspector::disable();"
        if anchor not in updated:
            raise RuntimeError(f"Anchor not found in {path}: {anchor}")
        replacement = (
            anchor
            + nl
            + "#ifdef ORCA_TEST_BRIDGE"
            + nl
            + "    "
            + STOP_MARKER
            + nl
            + "#endif"
        )
        updated = updated.replace(anchor, replacement, 1)
        changes.append("stop")

    if START_MARKER not in updated:
        anchor = "    WidgetInspector::enable();"
        if anchor not in updated:
            raise RuntimeError(f"Anchor not found in {path}: {anchor}")
        replacement = (
            anchor
            + nl
            + "#ifdef ORCA_TEST_BRIDGE"
            + nl
            + "    "
            + START_MARKER
            + nl
            + "#endif"
        )
        updated = updated.replace(anchor, replacement, 1)
        changes.append("start")

    return updated, changes


def patch_notification_manager(path: pathlib.Path, dry_run: bool) -> tuple[bool, str]:
    raw = path.read_bytes().decode("utf-8")
    updated, changed = patch_notification_text(raw, path)
    if not changed:
        return False, "NotificationManager.hpp already patched"
    if not dry_run:
        path.write_bytes(updated.encode("utf-8"))
    return True, "NotificationManager.hpp patched (dump_active_notifications)"


def patch_notification_text(raw: str, path: pathlib.Path = NOTIF_HDR_REL) -> tuple[str, bool]:
    nl = detect_newline(raw)
    if NOTIF_MARKER in raw:
        return raw, False

    anchor = "\tsize_t get_notification_count() const;"
    if anchor not in raw:
        anchor = "    size_t get_notification_count() const;"
    if anchor not in raw:
        raise RuntimeError(f"Anchor not found in {path}: get_notification_count()")

    snippet = nl.join(
        [
            anchor,
            "#ifdef ORCA_TEST_BRIDGE",
            "\tstruct NotificationSnapshot {",
            "\t\tint type = 0;",
            "\t\tint level = 0;",
            "\t\tint state = 0;",
            "\t\tbool finished = false;",
            "\t\tstd::string text1;",
            "\t\tstd::string text2;",
            "\t\tstd::string ori_text;",
            "\t\tstd::string source_key;",
            "\t};",
            "\tstd::vector<NotificationSnapshot> dump_active_notifications() const {",
            "\t\tstd::vector<NotificationSnapshot> out;",
            "\t\tout.reserve(m_pop_notifications.size());",
            "\t\tfor (const auto& n : m_pop_notifications) {",
            "\t\t\tif (!n) continue;",
            "\t\t\tNotificationSnapshot s;",
            "\t\t\tconst auto& d = n->get_data();",
            "\t\t\ts.type = static_cast<int>(d.type);",
            "\t\t\ts.level = static_cast<int>(d.level);",
            "\t\t\ts.state = static_cast<int>(n->get_state());",
            "\t\t\ts.finished = n->is_finished();",
            "\t\t\ts.text1 = n->get_text1();",
            "\t\t\ts.text2 = d.text2;",
            "\t\t\ts.ori_text = d.ori_text;",
            "\t\t\ts.source_key = d.source_key;",
            "\t\t\tout.push_back(std::move(s));",
            "\t\t}",
            "\t\treturn out;",
            "\t}",
            "#endif",
        ]
    )

    return raw.replace(anchor, snippet, 1), True


def head_text(orca_root: pathlib.Path, rel: pathlib.Path) -> str:
    """HEAD blob of `rel` with checkout filters (eol/autocrlf) applied, i.e. the
    exact text a fresh `git checkout` would write into the worktree."""
    res = subprocess.run(
        ["git", "-C", str(orca_root), "cat-file", "--filters", f"HEAD:{rel.as_posix()}"],
        capture_output=True,
        check=True,
    )
    return res.stdout.decode("utf-8")


def sync_file(orca_root: pathlib.Path, rel: pathlib.Path, patch_text) -> str:
    """Bring `rel` to exactly HEAD + hooks, writing only when the bytes differ so
    an unchanged file keeps its mtime and does not trigger a rebuild."""
    expected = patch_text(head_text(orca_root, rel))[0]
    path = orca_root / rel
    current = path.read_bytes().decode("utf-8")
    if current == expected:
        return f"{rel.name} up to date (HEAD + hooks; mtime preserved)"
    path.write_bytes(expected.encode("utf-8"))
    return f"{rel.name} rewritten to HEAD + hooks"


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply minimal ORCA_TEST_BRIDGE hooks to an OrcaSlicer tree.")
    parser.add_argument("orca_root", type=pathlib.Path, help="Path to OrcaSlicer worktree root")
    parser.add_argument("--check", action="store_true", help="Dry-run check only (no files modified)")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Reset hook files to exactly HEAD + hooks, rewriting only files whose content differs "
        "(keeps mtimes stable so repeated builds do not recompile GUI_App.cpp)",
    )
    parser.add_argument("--emit-diff", type=pathlib.Path, default=None, help="Write git diff of patched tree to file")
    args = parser.parse_args()

    gui_app = args.orca_root / GUI_APP_REL
    notif_hdr = args.orca_root / NOTIF_HDR_REL

    for p in (gui_app, notif_hdr):
        if not p.is_file():
            print(f"[ERROR] Missing expected file: {p}", file=sys.stderr)
            return 2

    if args.sync and args.check:
        print("[ERROR] --sync and --check are mutually exclusive", file=sys.stderr)
        return 2

    if args.sync:
        msg1 = sync_file(args.orca_root, GUI_APP_REL, patch_gui_app_text)
        msg2 = sync_file(args.orca_root, NOTIF_HDR_REL, patch_notification_text)
    else:
        _, msg1 = patch_gui_app(gui_app, dry_run=args.check)
        _, msg2 = patch_notification_manager(notif_hdr, dry_run=args.check)
    print(f"[orca-test-bridge] {msg1}")
    print(f"[orca-test-bridge] {msg2}")

    if args.emit_diff and not args.check:
        res = subprocess.run(
            ["git", "-C", str(args.orca_root), "diff", "--", str(GUI_APP_REL), str(NOTIF_HDR_REL)],
            capture_output=True,
            text=True,
            check=True,
        )
        args.emit_diff.write_text(res.stdout, encoding="utf-8")
        print(f"[orca-test-bridge] Emitted diff to {args.emit_diff}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
