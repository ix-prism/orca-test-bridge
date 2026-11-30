#!/usr/bin/env python3
"""
Minimal, idempotent anchor injector for Snapmaker Orca (gitlab-orca).

Only touches files inside a disposable git worktree (never the primary repo);
`--list-files` prints them. Lifecycle hooks:
  1. src/slic3r/GUI/GUI_App.cpp
       - #include "orca_test_bridge/BridgeLifecycle.hpp" (under #ifdef ORCA_TEST_BRIDGE)
       - Call start() next to WidgetInspector::enable()
       - Call stop()  next to WidgetInspector::disable()
  2. src/slic3r/GUI/NotificationManager.hpp
       - Add read-only struct NotificationSnapshot & dump_active_notifications()
         guarded by #ifdef ORCA_TEST_BRIDGE.

  3. ORCA_PERF_TRACE hooks (see PERF_HOOKS): canvas frame timing in GLCanvas3D::render(),
     gizmo / paint / mixed-filament commit spans, undo / redo spans. Dormant unless the
     ORCA_PERF_TRACE environment variable is set.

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


# ---------------------------------------------------------------------------
# ORCA_PERF_TRACE hooks (frame / commit timing for automated performance tests).
# Each inserted block is guarded by #ifdef ORCA_TEST_BRIDGE and tagged with
# "ORCA_TEST_BRIDGE_PERF:<key>" so re-applying is idempotent per hook.
# Implementation lives in cpp/include/orca_test_bridge/PerfTrace.hpp + cpp/src/PerfTrace.cpp.
# ---------------------------------------------------------------------------

PERF_TAG = "ORCA_TEST_BRIDGE_PERF:"
_PT = "::Slic3r::TestBridge::PerfTrace"


def _guard(key: str, lines: list[str]) -> list[str]:
    tagged = [lines[0] + f" // {PERF_TAG}{key}"] + lines[1:]
    return ["#ifdef ORCA_TEST_BRIDGE", *tagged, "#endif"]


def _include_hook(anchor: str) -> tuple:
    return ("include", [anchor], "after", _guard("include", ['#include "orca_test_bridge/PerfTrace.hpp"']))


def _scoped_span_at_function_start(key: str, signature: str) -> tuple:
    return (key, [signature, "{"], "after",
            _guard(key, [f'    {_PT}::ScopedSpan orca_perf_span("{key}");']))


# rel path -> [(key, anchor_lines, mode, insert_lines | (before_lines, after_lines))]
PERF_HOOKS: dict[pathlib.Path, list[tuple]] = {
    # GLCanvas3D::on_paint only marks the canvas dirty; real drawing is render() -> SwapBuffers.
    pathlib.Path("src/slic3r/GUI/GLCanvas3D.cpp"): [
        _include_hook("#include <imguizmo/ImGuizmo.h>"),
        ("frame_begin", ["    (void)in_render_guard;"], "after",
         _guard("frame_begin", [f"    const std::uint64_t orca_perf_frame_begin = {_PT}::begin();"])),
        ("swap", ["    m_canvas->SwapBuffers();"], "wrap", (
            _guard("swap", [f"    const std::uint64_t orca_perf_swap_begin = orca_perf_frame_begin != 0 ? {_PT}::now() : 0;"]),
            _guard("frame_end", [
                "    if (orca_perf_frame_begin != 0)",
                f"        {_PT}::frame(m_canvas_type == CanvasPreview ? \"preview\" :",
                "                     m_canvas_type == CanvasAssembleView ? \"assemble\" : \"view3d\",",
                f"                     orca_perf_frame_begin, orca_perf_swap_begin, {_PT}::now());",
            ]),
        )),
    ],
    # Mouse release on a gizmo grabber -> transform applied, undo snapshot taken, data refreshed.
    pathlib.Path("src/slic3r/GUI/Gizmos/GLGizmoBase.cpp"): [
        _include_hook('#include "slic3r/GUI/GUI_Colors.hpp"'),
        _scoped_span_at_function_start("gizmo_commit", "void GLGizmoBase::do_stop_dragging(bool perform_mouse_cleanup)"),
    ],
    # Paint stroke end (seam / support / MMU painting) -> committed to the model + undo snapshot.
    pathlib.Path("src/slic3r/GUI/Gizmos/GLGizmoPainterBase.cpp"): [
        _include_hook("#include <wx/glcanvas.h>"),
        ("paint_commit", [
            "        const wxString actionName = handle_snapshot_action_name(shift_down, m_button_down);",
            "        FinalizePaintingStroke(actionName);",
        ], "wrap", (
            _guard("paint_commit", [f"        const std::uint64_t orca_perf_t0 = {_PT}::begin();"]),
            _guard("paint_commit_end", [f'        {_PT}::end_span("paint_commit", orca_perf_t0);']),
        )),
    ],
    # Mixed-filament colour map: wx-drawn, so on_paint is the real drawing cost; release writes back.
    pathlib.Path("src/slic3r/GUI/MixedFilamentColorMapPanel.cpp"): [
        _include_hook('#include "MixedColorMatchHelpers.hpp"'),
        _scoped_span_at_function_start("mix_map_paint", "void MixedFilamentColorMapPanel::on_paint(wxPaintEvent&)"),
        _scoped_span_at_function_start("mix_commit", "void MixedFilamentColorMapPanel::on_left_up(wxMouseEvent& evt)"),
    ],
    # Undo / redo snapshot restore ("shown again" = end of the next canvas frame).
    pathlib.Path("src/slic3r/GUI/Plater.cpp"): [
        _include_hook('#include "slic3r/Utils/SnapLogClient.hpp"'),
        _scoped_span_at_function_start("undo", "void Plater::priv::undo()"),
        _scoped_span_at_function_start("redo", "void Plater::priv::redo()"),
    ],
}


def patch_perf_text(raw: str, rel: pathlib.Path) -> tuple[str, list[str]]:
    nl = detect_newline(raw)
    updated = raw
    changes: list[str] = []
    for key, anchor_lines, mode, payload in PERF_HOOKS[rel]:
        if f"{PERF_TAG}{key}" in updated:
            continue
        anchor = nl.join(anchor_lines)
        count = updated.count(anchor)
        if count != 1:
            raise RuntimeError(f"Perf hook '{key}': anchor found {count}x in {rel} (need exactly 1): {anchor_lines[0]!r}")
        if mode == "after":
            replacement = anchor + nl + nl.join(payload)
        elif mode == "wrap":
            before, after = payload
            replacement = nl.join(before) + nl + anchor + nl + nl.join(after)
        else:
            raise ValueError(mode)
        updated = updated.replace(anchor, replacement, 1)
        changes.append(key)
    return updated, changes


def all_hook_files() -> list[pathlib.Path]:
    return [GUI_APP_REL, NOTIF_HDR_REL, *PERF_HOOKS.keys()]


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
    parser.add_argument("orca_root", type=pathlib.Path, nargs="?", help="Path to OrcaSlicer worktree root")
    parser.add_argument("--check", action="store_true", help="Dry-run check only (no files modified)")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Reset hook files to exactly HEAD + hooks, rewriting only files whose content differs "
        "(keeps mtimes stable so repeated builds do not recompile GUI_App.cpp)",
    )
    parser.add_argument("--emit-diff", type=pathlib.Path, default=None, help="Write git diff of patched tree to file")
    parser.add_argument("--list-files", action="store_true",
                        help="Print the repo-relative paths of all hooked files and exit")
    args = parser.parse_args()

    if args.list_files:
        for rel in all_hook_files():
            print(rel.as_posix())
        return 0

    if args.orca_root is None:
        parser.error("orca_root is required unless --list-files is given")

    gui_app = args.orca_root / GUI_APP_REL
    notif_hdr = args.orca_root / NOTIF_HDR_REL

    for rel in all_hook_files():
        p = args.orca_root / rel
        if not p.is_file():
            print(f"[ERROR] Missing expected file: {p}", file=sys.stderr)
            return 2

    if args.sync and args.check:
        print("[ERROR] --sync and --check are mutually exclusive", file=sys.stderr)
        return 2

    messages: list[str] = []
    if args.sync:
        messages.append(sync_file(args.orca_root, GUI_APP_REL, patch_gui_app_text))
        messages.append(sync_file(args.orca_root, NOTIF_HDR_REL, patch_notification_text))
        for rel in PERF_HOOKS:
            messages.append(sync_file(args.orca_root, rel, lambda raw, rel=rel: patch_perf_text(raw, rel)))
    else:
        messages.append(patch_gui_app(gui_app, dry_run=args.check)[1])
        messages.append(patch_notification_manager(notif_hdr, dry_run=args.check)[1])
        for rel in PERF_HOOKS:
            path = args.orca_root / rel
            raw = path.read_bytes().decode("utf-8")
            updated, changes = patch_perf_text(raw, rel)
            if changes:
                if not args.check:
                    path.write_bytes(updated.encode("utf-8"))
                messages.append(f"{rel.name} perf hooks ({', '.join(changes)})")
            else:
                messages.append(f"{rel.name} perf hooks already present")
    for msg in messages:
        print(f"[orca-test-bridge] {msg}")

    if args.emit_diff and not args.check:
        res = subprocess.run(
            ["git", "-C", str(args.orca_root), "diff", "--", *[str(rel) for rel in all_hook_files()]],
            capture_output=True,
            text=True,
            check=True,
        )
        args.emit_diff.write_text(res.stdout, encoding="utf-8")
        print(f"[orca-test-bridge] Emitted diff to {args.emit_diff}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
