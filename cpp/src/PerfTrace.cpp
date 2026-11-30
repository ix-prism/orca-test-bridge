#include "orca_test_bridge/PerfTrace.hpp"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <boost/filesystem.hpp>
#include <boost/log/trivial.hpp>

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <unistd.h>
#endif

namespace Slic3r {
namespace TestBridge {
namespace PerfTrace {

namespace {

struct Record
{
    char          kind; // 'F' frame, 'S' span
    const char*   name;
    std::uint64_t begin;
    std::uint64_t mid;
    std::uint64_t end;
};

std::uint64_t clock_frequency()
{
#ifdef _WIN32
    LARGE_INTEGER f;
    ::QueryPerformanceFrequency(&f);
    return static_cast<std::uint64_t>(f.QuadPart);
#else
    return 1000000000ull;
#endif
}

unsigned long current_pid()
{
#ifdef _WIN32
    return static_cast<unsigned long>(::GetCurrentProcessId());
#else
    return static_cast<unsigned long>(::getpid());
#endif
}

// Intentionally leaked singleton: never destroyed, so no thread join happens during static
// destruction / DLL unload (which would run under the loader lock). Rows recorded after the
// last periodic flush are lost only if shutdown() is not called.
class Writer
{
public:
    Writer()
    {
        const char* env_path = std::getenv("ORCA_PERF_TRACE_FILE");
        if (env_path != nullptr && *env_path != '\0') {
            m_path = env_path;
        } else {
            boost::system::error_code ec;
            boost::filesystem::path   dir = boost::filesystem::temp_directory_path(ec);
            m_path = (dir / ("orca_perf_trace_" + std::to_string(current_pid()) + ".csv")).string();
        }
        m_file = std::fopen(m_path.c_str(), "wb");
        if (m_file == nullptr) {
            BOOST_LOG_TRIVIAL(error) << "ORCA_PERF_TRACE: cannot open " << m_path;
            return;
        }
#ifdef _WIN32
        const char* clock_name = "qpc";
#else
        const char* clock_name = "steady_ns";
#endif
        std::fprintf(m_file, "# orca_perf_trace v1\n# pid=%lu\n# clock=%s\n# freq=%llu\nkind,name,begin,swap_begin,end\n",
                     current_pid(), clock_name, static_cast<unsigned long long>(clock_frequency()));
        std::fflush(m_file);
        m_pending.reserve(4096);
        m_thread = std::thread([this] { run(); });
        BOOST_LOG_TRIVIAL(info) << "ORCA_PERF_TRACE enabled, writing " << m_path;
    }

    void push(const Record& r)
    {
        if (m_file == nullptr)
            return;
        std::lock_guard<std::mutex> lk(m_mutex);
        m_pending.push_back(r);
    }

    void stop()
    {
        {
            std::lock_guard<std::mutex> lk(m_mutex);
            if (m_stopped)
                return;
            m_stopped = true;
        }
        m_cv.notify_all();
        if (m_thread.joinable())
            m_thread.join();
    }

private:
    void run()
    {
        std::vector<Record> batch;
        batch.reserve(4096);
        for (;;) {
            bool stopping = false;
            {
                std::unique_lock<std::mutex> lk(m_mutex);
                m_cv.wait_for(lk, std::chrono::milliseconds(200), [this] { return m_stopped; });
                stopping = m_stopped;
                batch.swap(m_pending);
            }
            for (const Record& r : batch) {
                if (r.kind == 'F')
                    std::fprintf(m_file, "F,%s,%llu,%llu,%llu\n", r.name, static_cast<unsigned long long>(r.begin),
                                 static_cast<unsigned long long>(r.mid), static_cast<unsigned long long>(r.end));
                else
                    std::fprintf(m_file, "S,%s,%llu,,%llu\n", r.name, static_cast<unsigned long long>(r.begin),
                                 static_cast<unsigned long long>(r.end));
            }
            if (!batch.empty())
                std::fflush(m_file);
            batch.clear();
            if (stopping)
                break;
        }
        std::fclose(m_file);
        m_file = nullptr;
    }

    std::string             m_path;
    std::FILE*              m_file = nullptr;
    std::mutex              m_mutex;
    std::condition_variable m_cv;
    std::vector<Record>     m_pending;
    bool                    m_stopped = false;
    std::thread             m_thread;
};

Writer& writer()
{
    static Writer* w = new Writer();
    return *w;
}

} // namespace

bool enabled()
{
    static const bool on = [] {
        const char* value = std::getenv("ORCA_PERF_TRACE");
        if (value == nullptr)
            return false;
        std::string v(value);
        std::transform(v.begin(), v.end(), v.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        return v == "1" || v == "true" || v == "yes" || v == "on";
    }();
    return on;
}

std::uint64_t now()
{
#ifdef _WIN32
    LARGE_INTEGER t;
    ::QueryPerformanceCounter(&t);
    return static_cast<std::uint64_t>(t.QuadPart);
#else
    return static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count());
#endif
}

void frame(const char* canvas, std::uint64_t begin, std::uint64_t swap_begin, std::uint64_t end)
{
    if (!enabled())
        return;
    writer().push(Record{'F', canvas, begin, swap_begin, end});
}

void span(const char* name, std::uint64_t begin, std::uint64_t end)
{
    if (!enabled())
        return;
    writer().push(Record{'S', name, begin, 0, end});
}

void shutdown()
{
    if (!enabled())
        return;
    writer().stop();
}

} // namespace PerfTrace
} // namespace TestBridge
} // namespace Slic3r
