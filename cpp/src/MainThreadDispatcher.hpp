#pragma once

#include <chrono>
#include <functional>
#include <future>
#include <stdexcept>
#include <string>

#include <wx/app.h>
#include <wx/thread.h>

namespace Slic3r {
namespace TestBridge {

// Executes `fn` synchronously on the wxWidgets main GUI thread via CallAfter,
// blocking the calling HTTP worker thread until completion or timeout.
// Throws std::runtime_error on timeout or if the wx app is unavailable.
template <typename Fn>
auto run_on_main_thread(Fn&& fn, std::chrono::milliseconds timeout = std::chrono::seconds(30))
    -> decltype(fn())
{
    using Ret = decltype(fn());

    if (wxThread::IsMain()) {
        return fn();
    }

    wxAppConsole* app = wxAppConsole::GetInstance();
    if (!app) {
        throw std::runtime_error("wxApp instance is not available");
    }

    auto promise = std::make_shared<std::promise<Ret>>();
    auto future  = promise->get_future();

    auto task = std::make_shared<std::function<Ret()>>(std::forward<Fn>(fn));
    app->CallAfter([promise, task]() {
        try {
            if constexpr (std::is_void_v<Ret>) {
                (*task)();
                promise->set_value();
            } else {
                promise->set_value((*task)());
            }
        } catch (...) {
            promise->set_exception(std::current_exception());
        }
    });

    if (future.wait_for(timeout) != std::future_status::ready) {
        throw std::runtime_error(
            "Timed out waiting for wx main thread (" + std::to_string(timeout.count()) + " ms)"
        );
    }

    return future.get();
}

} // namespace TestBridge
} // namespace Slic3r
