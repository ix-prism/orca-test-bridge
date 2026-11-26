#pragma once

namespace Slic3r {
namespace TestBridge {

// Starts the loopback HTTP JSON-RPC server if ORCA_TEST_BRIDGE_PORT is set.
// Safe no-op when the env var is absent (zero overhead in manual runs).
void start();

// Gracefully stops the server and joins its background thread on GUI_App::OnExit().
void stop();

} // namespace TestBridge
} // namespace Slic3r
