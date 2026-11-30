#pragma once

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <functional>
#include <future>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <type_traits>

#include <wx/app.h>
#include <wx/thread.h>

namespace Slic3r {
namespace TestBridge {

// Thrown when a main-thread task did not finish within its timeout.
//   started == false : the task never ran and is guaranteed never to run (cancelled).
//   started == true  : the task is running on the main thread and will finish later; the
//                      application state is indeterminate until it does (see
//                      abandoned_main_thread_tasks()).
// blocking_modal names the modal dialog that kept a deferred (state-changing) task from
// starting, when that was the reason.
struct MainThreadTimeout : std::runtime_error
{
    MainThreadTimeout(const std::string& what, bool started_, std::string blocking_modal_)
        : std::runtime_error(what), started(started_), blocking_modal(std::move(blocking_modal_)) {}
    bool        started;
    std::string blocking_modal;
};

// Number of tasks that timed out after they had started and are still running on the
// main thread. Non-zero means some earlier request's side effects are still landing.
inline std::atomic<int>& abandoned_main_thread_tasks()
{
    static std::atomic<int> n{0};
    return n;
}

// Total number of main-thread timeouts (cancelled + abandoned) since startup.
inline std::atomic<long long>& main_thread_timeout_count()
{
    static std::atomic<long long> n{0};
    return n;
}

// Main thread only. True when a modal dialog is up; *title receives its title.
// Implemented in BridgeServer.cpp.
bool modal_dialog_active(std::string* title);

// Per-request policy, set by the HTTP handler wrapper on the HTTP worker thread:
// state-changing requests must not run inside a modal dialog's nested event loop
// (wx keeps dispatching CallAfter there, which would re-enter Plater mid-dialog).
inline thread_local bool tl_defer_while_modal = false;

struct ScopedDeferWhileModal
{
    explicit ScopedDeferWhileModal(bool defer) : prev(tl_defer_while_modal) { tl_defer_while_modal = defer; }
    ~ScopedDeferWhileModal() { tl_defer_while_modal = prev; }
    bool prev;
};

namespace detail {

enum TaskState : int { Pending = 0, Running = 1, Cancelled = 2, Abandoned = 3, Done = 4 };

template <typename Ret>
struct MainThreadShared
{
    std::atomic<int>        state{Pending};
    std::promise<Ret>       promise;
    std::mutex              m;
    std::condition_variable cv;
    bool                    finished = false; // promise satisfied
    bool                    deferred = false; // current attempt bounced off a modal
    std::string             modal_title;
};

} // namespace detail

// Executes `fn` synchronously on the wxWidgets main GUI thread via CallAfter,
// blocking the calling HTTP worker thread until completion or timeout.
// When tl_defer_while_modal is set and a modal dialog is open, the task is not run
// inside the dialog's event loop; it is retried every 100 ms until the dialog closes
// or the timeout expires (then MainThreadTimeout with started == false).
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

    using detail::Pending;
    using detail::Running;
    using detail::Cancelled;
    using detail::Abandoned;
    using detail::Done;

    auto shared = std::make_shared<detail::MainThreadShared<Ret>>();
    auto future = shared->promise.get_future();
    auto task   = std::make_shared<std::decay_t<Fn>>(std::forward<Fn>(fn));
    const bool defer_while_modal = tl_defer_while_modal;

    const auto deadline = std::chrono::steady_clock::now() + timeout;
    std::string last_modal;

    auto give_up = [&]() -> Ret {
        main_thread_timeout_count().fetch_add(1);
        const std::string ms = std::to_string(timeout.count()) + " ms";
        int expected = Pending;
        if (shared->state.compare_exchange_strong(expected, Cancelled)) {
            if (!last_modal.empty())
                throw MainThreadTimeout("Blocked by modal dialog '" + last_modal + "' for " + ms +
                                            "; request was NOT executed",
                                        false, last_modal);
            throw MainThreadTimeout("Timed out waiting for wx main thread (" + ms + "); request was NOT executed",
                                    false, "");
        }
        expected = Running;
        if (shared->state.compare_exchange_strong(expected, Abandoned)) {
            abandoned_main_thread_tasks().fetch_add(1);
            throw MainThreadTimeout("Timed out after " + ms +
                                        "; request STARTED on the main thread and is still running "
                                        "(application state indeterminate until it finishes)",
                                    true, "");
        }
        // Finished in the race window: the result is available.
        main_thread_timeout_count().fetch_sub(1);
        return future.get();
    };

    for (;;) {
        {
            std::lock_guard<std::mutex> lk(shared->m);
            shared->deferred = false;
        }

        app->CallAfter([shared, task, defer_while_modal]() {
            if (defer_while_modal && shared->state.load() == Pending) {
                std::string title;
                if (modal_dialog_active(&title)) {
                    std::lock_guard<std::mutex> lk(shared->m);
                    shared->deferred    = true;
                    shared->modal_title = title;
                    shared->cv.notify_all();
                    return;
                }
            }

            int expected = Pending;
            if (!shared->state.compare_exchange_strong(expected, Running))
                return; // cancelled by the HTTP thread after a timeout

            try {
                if constexpr (std::is_void_v<Ret>) {
                    (*task)();
                    shared->promise.set_value();
                } else {
                    shared->promise.set_value((*task)());
                }
            } catch (...) {
                shared->promise.set_exception(std::current_exception());
            }

            if (shared->state.exchange(Done) == Abandoned)
                abandoned_main_thread_tasks().fetch_sub(1);

            std::lock_guard<std::mutex> lk(shared->m);
            shared->finished = true;
            shared->cv.notify_all();
        });

        bool deferred = false;
        {
            std::unique_lock<std::mutex> lk(shared->m);
            shared->cv.wait_until(lk, deadline, [&] { return shared->finished || shared->deferred; });
            if (shared->finished)
                return future.get();
            if (shared->deferred) {
                deferred   = true;
                last_modal = shared->modal_title;
            }
        }

        if (!deferred)
            return give_up(); // deadline hit while queued or running

        // A modal dialog is up: back off and retry, without running inside its event loop.
        const auto retry_at = std::chrono::steady_clock::now() + std::chrono::milliseconds(100);
        if (retry_at >= deadline)
            return give_up();
        std::this_thread::sleep_until(retry_at);
    }
}

} // namespace TestBridge
} // namespace Slic3r
