#pragma once

// Default-off performance trace, injected into instrumented builds by patches/apply_hooks.py
// (every hook sits inside #ifdef ORCA_TEST_BRIDGE; the OrcaSlicer repository is never modified).
//
// Recording only happens when the environment variable ORCA_PERF_TRACE is 1/true/yes/on (read
// once). When it is unset every hook costs one cached bool check, so the same instrumented pack
// serves functional runs and trace runs. Data from this trace is instrumented-build data and must
// not be mixed into release-package baselines.
//
// Timestamps are QueryPerformanceCounter ticks on Windows - the clock PresentMon reports with
// --qpc_time - so canvas frames can be aligned with presents and with injected input. Other
// platforms use steady_clock nanoseconds. A background thread appends CSV rows to
// ORCA_PERF_TRACE_FILE (default: <temp>/orca_perf_trace_<pid>.csv) every ~200 ms; the hot path
// only appends to an in-memory vector under an uncontended mutex.
//
// Row kinds:
//   F,<canvas>,<begin>,<swap_begin>,<end>  one GLCanvas3D::render() that reached SwapBuffers:
//                                          begin = render() entry, swap_begin = before
//                                          SwapBuffers, end = after SwapBuffers. Swap may block on
//                                          vsync, so CPU work = swap_begin - begin.
//                                          (GLCanvas3D::on_paint only marks the canvas dirty; the
//                                          real drawing happens in render() from the idle handler.)
//   S,<name>,<begin>,,<end>                a span: gizmo_commit, paint_commit, mix_commit,
//                                          mix_map_paint, undo, redo.
// "Undo/redo until the scene is shown again" = span end -> end of the next F row.

#include <cstdint>

namespace Slic3r {
namespace TestBridge {
namespace PerfTrace {

bool enabled();

// Monotonic timestamp in trace clock units (see header comment).
std::uint64_t now();

// `canvas` / `name` must be string literals (stored by pointer).
void frame(const char* canvas, std::uint64_t begin, std::uint64_t swap_begin, std::uint64_t end);
void span(const char* name, std::uint64_t begin, std::uint64_t end);

// For hooks that wrap a single statement: t0 = begin(); <statement>; end_span("x", t0);
inline std::uint64_t begin() { return enabled() ? now() : 0; }
inline void end_span(const char* name, std::uint64_t t0)
{
    if (t0 != 0)
        span(name, t0, now());
}

// Flushes pending rows and stops the writer thread (called from TestBridge::stop()).
void shutdown();

class ScopedSpan
{
public:
    explicit ScopedSpan(const char* name) : m_name(name), m_begin(begin()) {}
    ~ScopedSpan() { end_span(m_name, m_begin); }
    ScopedSpan(const ScopedSpan&)            = delete;
    ScopedSpan& operator=(const ScopedSpan&) = delete;

private:
    const char*   m_name;
    std::uint64_t m_begin;
};

} // namespace PerfTrace
} // namespace TestBridge
} // namespace Slic3r
