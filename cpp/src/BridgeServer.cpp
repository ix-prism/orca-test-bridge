#include "orca_test_bridge/BridgeLifecycle.hpp"
#include "orca_test_bridge/PerfTrace.hpp"
#include "MainThreadDispatcher.hpp"

// Include httplib BEFORE any headers that might pull <windows.h> without winsock2.
#include "httplib.h"

#ifdef _WIN32
#include <psapi.h>
#pragma comment(lib, "psapi.lib")
#endif

// Build identity, injected by cmake/inject.cmake (reported by /health).
#ifndef ORCA_TEST_BRIDGE_ORCA_REF
#define ORCA_TEST_BRIDGE_ORCA_REF "unknown"
#endif
#ifndef ORCA_TEST_BRIDGE_SELF_REF
#define ORCA_TEST_BRIDGE_SELF_REF "unknown"
#endif
#ifndef ORCA_TEST_BRIDGE_BUILD_TYPE
#define ORCA_TEST_BRIDGE_BUILD_TYPE "unknown"
#endif

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <boost/filesystem.hpp>
#include <boost/filesystem/path.hpp>
#include <boost/log/trivial.hpp>
#include <nlohmann/json.hpp>

#include <wx/button.h>
#include <wx/checkbox.h>
#include <wx/choice.h>
#include <wx/combobox.h>
#include <wx/dialog.h>
#include <wx/event.h>
#include <wx/listbox.h>
#include <wx/listctrl.h>
#include <wx/radiobut.h>
#include <wx/spinctrl.h>
#include <wx/stattext.h>
#include <wx/textctrl.h>
#include <wx/timer.h>
#include <wx/toplevel.h>
#include <wx/window.h>

#include "libslic3r/Config.hpp"
#include "libslic3r/CustomGCode.hpp"
#include "libslic3r/ExtrusionEntity.hpp"
#include "libslic3r/Format/bbs_3mf.hpp"
#include "libslic3r/GCode/GCodeProcessor.hpp"
#include "libslic3r/MixedFilament.hpp"
#include "libslic3r/Model.hpp"
#include "libslic3r/Preset.hpp"
#include "libslic3r/PresetBundle.hpp"
#include "libslic3r/TriangleMesh.hpp"
#include "libslic3r/Utils.hpp"
#include "libslic3r/calib.hpp"

#include "slic3r/GUI/Camera.hpp"
#include "slic3r/GUI/GUI_App.hpp"
#include "slic3r/GUI/MainFrame.hpp"
#include "slic3r/GUI/MixedColorMatchHelpers.hpp"
#include "slic3r/GUI/NotificationManager.hpp"
#include "slic3r/GUI/PartPlate.hpp"
#include "slic3r/GUI/Plater.hpp"
#include "slic3r/GUI/Tab.hpp"

namespace Slic3r {
namespace TestBridge {

namespace {

using json = nlohmann::json;

struct BridgeState {
    std::unique_ptr<httplib::Server> server;
    std::thread                      server_thread;
    std::atomic<bool>                running{false};
    std::atomic<uint64_t>            slice_generation{0};
    std::atomic<uint64_t>            load_generation{0};
    std::atomic<bool>                loading{false};
    std::mutex                       load_mtx;
    json                             last_load_result = json::object();
    int                              port{0};
    std::string                      auth_token;
    std::mutex                       modal_mtx;
    std::string                      auto_modal_policy{"off"}; // "off" | "accept" | "cancel" | "discard" | "log_only"
    std::string                      auto_modal_title_contains;
    std::string                      auto_modal_text_contains;
    std::uintptr_t                   last_logged_modal_ptr{0};
    json                             modal_history = json::array();
    std::unique_ptr<wxTimer>         modal_timer;
};

BridgeState& state()
{
    static BridgeState s;
    return s;
}

std::string get_env_str(const char* name)
{
    const char* v = std::getenv(name);
    return v ? std::string(v) : std::string();
}

bool check_auth(const httplib::Request& req, httplib::Response& res)
{
    const auto& token = state().auth_token;
    if (token.empty())
        return true;

    const auto it = req.headers.find("X-Orca-Test-Token");
    if (it == req.headers.end() || it->second != token) {
        res.status = 401;
        res.set_content(json({{"ok", false}, {"error", "unauthorized"}}).dump(), "application/json");
        return false;
    }
    return true;
}

void send_json(httplib::Response& res, const json& body, int status = 200)
{
    res.status = status;
    res.set_content(body.dump(), "application/json");
}

json parse_json_body(const httplib::Request& req)
{
    if (req.body.empty())
        return json::object();
    return json::parse(req.body);
}

GUI::Plater* require_plater()
{
    auto& app = GUI::wxGetApp();
    if (!app.initialized() || !app.plater())
        throw std::runtime_error("GUI_App or Plater is not initialized yet");
    return app.plater();
}

json serialize_plate_summary(GUI::PartPlate* plate, int plate_index)
{
    json out;
    out["plate_index"] = plate_index;
    if (!plate) {
        out["exists"] = false;
        return out;
    }

    out["exists"]                  = true;
    out["can_slice"]               = plate->can_slice();
    out["slice_result_valid"]      = plate->is_slice_result_valid();
    out["ready_for_print"]         = plate->is_slice_result_ready_for_print();
    out["ready_for_export"]        = plate->is_slice_result_ready_for_export();
    out["slicing_percent"]         = plate->get_slicing_percent();
    out["timelapse_warning_code"]  = plate->timelapse_warning_code();
    out["slice_generation"]        = state().slice_generation.load();

    const GCodeProcessorResult* gcode = plate->get_slice_result();
    if (!gcode) {
        out["has_gcode_result"] = false;
        return out;
    }

    std::lock_guard<std::mutex> lk(gcode->result_mutex);
    out["has_gcode_result"] = true;
    out["filename"]         = gcode->filename;
    out["toolpath_outside"] = gcode->toolpath_outside;
    out["extruders_count"]  = gcode->extruders_count;
    out["moves_count"]      = gcode->moves.size();
    out["layer_count"]      = gcode->layer_endpoints.size();

    json layer_zs = json::array();
    for (const auto& ep : gcode->layer_endpoints) {
        layer_zs.push_back(ep.first);
    }
    out["layer_zs"] = std::move(layer_zs);

    // Feature/role breakdown & wipe tower presence from preview moves
    std::map<std::string, size_t> role_move_counts;
    size_t                        wipe_tower_moves = 0;
    for (const auto& mv : gcode->moves) {
        if (mv.extrusion_role == erNone)
            continue;
        if (mv.extrusion_role == erWipeTower)
            ++wipe_tower_moves;
        const std::string role_name = ExtrusionEntity::role_to_string(mv.extrusion_role);
        role_move_counts[role_name]++;
    }
    out["role_move_counts"] = role_move_counts;
    out["wipe_tower_moves"] = wipe_tower_moves;

    json wipe_tower_vols = json::object();
    double total_wt_vol  = 0.0;
    for (const auto& [ext_id, vol] : gcode->print_statistics.wipe_tower_volumes_per_extruder) {
        wipe_tower_vols[std::to_string(ext_id)] = vol;
        total_wt_vol += vol;
    }
    out["wipe_tower_volumes_per_extruder"] = std::move(wipe_tower_vols);
    out["has_wipe_tower"]                  = (wipe_tower_moves > 0 || total_wt_vol > 0.0);
    out["total_filamentchanges"]           = gcode->print_statistics.total_filamentchanges;

    json model_vols = json::object();
    for (const auto& [ext_id, vol] : gcode->print_statistics.model_volumes_per_extruder) {
        model_vols[std::to_string(ext_id)] = vol;
    }
    out["model_volumes_per_extruder"] = std::move(model_vols);

    json warnings = json::array();
    for (const auto& w : gcode->warnings) {
        warnings.push_back({
            {"level", w.level},
            {"msg", w.msg},
            {"error_code", w.error_code},
            {"params", w.params},
        });
    }
    out["slice_warnings"] = std::move(warnings);

    return out;
}

std::string hash_facets_annotation(const FacetsAnnotation& ann)
{
    if (ann.empty())
        return "";
    const auto& data = ann.get_data();
    uint64_t h = 14695981039346656037ULL;
    auto mix_bytes = [&h](const void* ptr, size_t n) {
        const auto* p = static_cast<const unsigned char*>(ptr);
        for (size_t i = 0; i < n; ++i) {
            h ^= static_cast<uint64_t>(p[i]);
            h *= 1099511628211ULL;
        }
    };
    for (const auto& kv : data.triangles_to_split) {
        mix_bytes(&kv.triangle_idx, sizeof(kv.triangle_idx));
        mix_bytes(&kv.bitstream_start_idx, sizeof(kv.bitstream_start_idx));
    }
    for (bool b : data.bitstream) {
        const unsigned char v = b ? 1 : 0;
        mix_bytes(&v, 1);
    }
    std::ostringstream oss;
    oss << std::hex << h;
    return oss.str();
}

json serialize_matrix4(const Transform3d& m)
{
    json mat = json::array();
    for (int r = 0; r < 4; ++r) {
        json row = json::array();
        for (int c = 0; c < 4; ++c)
            row.push_back(m(r, c));
        mat.push_back(std::move(row));
    }
    return mat;
}

json serialize_objects(GUI::Plater* plater)
{
    json arr = json::array();
    const auto& model = plater->model();
    auto& ppl         = plater->get_partplate_list();
    for (size_t i = 0; i < model.objects.size(); ++i) {
        const ModelObject* obj = model.objects[i];
        if (!obj)
            continue;

        json jobj;
        jobj["index"] = i;
        jobj["id"]    = obj->id().id;
        jobj["name"]  = obj->name;

        const auto& bb = obj->bounding_box_exact();
        jobj["bbox"] = {
            {"min", {bb.min.x(), bb.min.y(), bb.min.z()}},
            {"max", {bb.max.x(), bb.max.y(), bb.max.z()}},
        };

        if (const auto* opt = obj->config.get().option("extruder")) {
            jobj["extruder"] = opt->serialize();
        }

        json insts = json::array();
        for (size_t j = 0; j < obj->instances.size(); ++j) {
            const ModelInstance* inst = obj->instances[j];
            if (!inst)
                continue;
            const int plate_idx = ppl.find_instance_belongs(static_cast<int>(i), static_cast<int>(j));
            bool outside_plate  = (plate_idx < 0);
            if (plate_idx >= 0 && plate_idx < ppl.get_plate_count()) {
                if (GUI::PartPlate* p = ppl.get_plate(plate_idx)) {
                    outside_plate = p->check_outside(static_cast<int>(i), static_cast<int>(j));
                }
            }
            const Vec3d off = inst->get_offset();
            const Vec3d rot = inst->get_rotation();
            const Vec3d sc  = inst->get_scaling_factor();
            const Vec3d mir = inst->get_mirror();
            insts.push_back({
                {"index", j},
                {"printable", inst->printable},
                {"plate_index", plate_idx},
                {"off_plate", plate_idx < 0},
                {"outside_plate", outside_plate},
                {"offset", {off.x(), off.y(), off.z()}},
                {"rotation", {rot.x(), rot.y(), rot.z()}},
                {"scale", {sc.x(), sc.y(), sc.z()}},
                {"mirror", {mir.x(), mir.y(), mir.z()}},
                {"matrix", serialize_matrix4(inst->get_matrix())},
            });
        }
        jobj["instances"] = std::move(insts);

        json vols = json::array();
        for (size_t v = 0; v < obj->volumes.size(); ++v) {
            const ModelVolume* vol = obj->volumes[v];
            if (!vol)
                continue;
            const auto& its  = vol->mesh().its;
            const Vec3d voff = vol->get_offset();
            const Vec3d vrot = vol->get_rotation();
            const Vec3d vsc  = vol->get_scaling_factor();
            json jv = {
                {"index", v},
                {"name", vol->name},
                {"type", static_cast<int>(vol->type())},
                {"vertex_count", its.vertices.size()},
                {"triangle_count", its.indices.size()},
                {"has_mmu_segmentation", !vol->mmu_segmentation_facets.empty()},
                {"mmu_segmentation_facet_count", vol->mmu_segmentation_facets.get_data().triangles_to_split.size()},
                {"mmu_segmentation_hash", hash_facets_annotation(vol->mmu_segmentation_facets)},
                {"offset", {voff.x(), voff.y(), voff.z()}},
                {"rotation", {vrot.x(), vrot.y(), vrot.z()}},
                {"scale", {vsc.x(), vsc.y(), vsc.z()}},
                {"volume_matrix", serialize_matrix4(vol->get_matrix())},
            };
            if (const auto* opt = vol->config.get().option("extruder")) {
                jv["extruder"] = opt->serialize();
            }
            vols.push_back(std::move(jv));
        }
        jobj["volumes"] = std::move(vols);

        arr.push_back(std::move(jobj));
    }
    return arr;
}

void register_routes(httplib::Server& srv)
{
    auto wrap_handler = [](auto handler_fn) {
        return [handler_fn = std::move(handler_fn)](const httplib::Request& req, httplib::Response& res) {
            if (!check_auth(req, res))
                return;
            // State-changing requests (POST, minus read-only/modal-control ones) are never run
            // inside a modal dialog's nested event loop; they wait for the dialog to close.
            static const std::set<std::string> no_defer_posts = {
                // read-only / polling
                "/config/get", "/slice/wait", "/filaments/color_match", "/logs/level",
                // these exist to operate the modal itself
                "/ui/click", "/ui/set_value", "/ui/dismiss_modal", "/ui/auto_modal",
            };
            const bool defer = req.method == "POST" && no_defer_posts.count(req.path) == 0;
            ScopedDeferWhileModal defer_scope(defer);
            try {
                json result = handler_fn(req);
                send_json(res, result, 200);
            } catch (const MainThreadTimeout& ex) {
                BOOST_LOG_TRIVIAL(error) << "[orca-test-bridge] Request timed out (" << req.path << "): " << ex.what();
                json body = {{"ok", false},
                             {"error", ex.what()},
                             {"timeout", true},
                             {"started", ex.started},
                             // false: guaranteed not executed; "unknown": still running on the main thread
                             {"executed", ex.started ? json("unknown") : json(false)}};
                if (!ex.blocking_modal.empty())
                    body["blocking_modal"] = ex.blocking_modal;
                send_json(res, body, 504);
            } catch (const std::exception& ex) {
                BOOST_LOG_TRIVIAL(error) << "[orca-test-bridge] Request failed (" << req.path << "): " << ex.what();
                send_json(res, {{"ok", false}, {"error", ex.what()}}, 500);
            }
        };
    };

    // 1. Health & readiness probe
    srv.Get("/health", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = app.plater();
            return {
                {"ok", true},
                {"initialized", app.initialized()},
                {"has_plater", plater != nullptr},
                {"slicing", plater ? plater->is_background_process_slicing() : false},
                {"loading", state().loading.load()},
                {"load_generation", state().load_generation.load()},
                {"project_dirty", plater ? plater->is_project_dirty() : false},
                {"preview_shown", plater ? plater->is_preview_shown() : false},
                {"plate_count", plater ? plater->get_partplate_list().get_plate_count() : 0},
                {"curr_plate_index", plater ? plater->get_partplate_list().get_curr_plate_index() : -1},
                {"slice_generation", state().slice_generation.load()},
                {"port", state().port},
                // Instrumented build marker: this binary is NOT byte-identical to a release build.
                {"instrumented", true},
                {"build", {{"orca_ref", ORCA_TEST_BRIDGE_ORCA_REF},
                           {"bridge_ref", ORCA_TEST_BRIDGE_SELF_REF},
                           {"build_type", ORCA_TEST_BRIDGE_BUILD_TYPE}}},
                // > 0: an earlier request timed out mid-execution and is still landing side effects.
                {"abandoned_main_thread_tasks", abandoned_main_thread_tasks().load()},
                {"main_thread_timeouts", main_thread_timeout_count().load()},
            };
        }, std::chrono::seconds(10));
    }));

    // 2. New empty project (silent, skips confirmation modal)
    srv.Post("/project/new", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto* plater = require_plater();
            int rc = plater->new_project(/*skip_confirm=*/true, /*silent=*/true);
            return {{"ok", true}, {"rc", rc}};
        }, std::chrono::seconds(30));
    }));

    // 3. Load 3MF project or STL/OBJ/STEP/G-code files (supports single "path" or list "paths", and "async": true)
    srv.Post("/project/load", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const std::string mode = body.value("mode", "project"); // "project" | "files" | "gcode"
        std::vector<std::string> paths;
        if (body.contains("paths") && body.at("paths").is_array()) {
            paths = body.at("paths").get<std::vector<std::string>>();
        } else {
            paths.push_back(body.at("path").get<std::string>());
        }
        const bool as_single_object = body.value("as_single_object", false);
        const bool is_async         = body.value("async", false);
        if (paths.empty())
            throw std::invalid_argument("paths must not be empty");

        auto execute_load = [paths, mode, as_single_object]() -> json {
            auto* plater = require_plater();
            if (mode == "gcode") {
                plater->load_gcode(wxString::FromUTF8(paths.front()));
            } else if (mode == "files" || paths.size() > 1) {
                if (as_single_object || paths.size() == 1) {
                    wxArrayString files;
                    for (const auto& p : paths)
                        files.Add(wxString::FromUTF8(p));
                    plater->load_files(files);
                } else {
                    // Load separately to avoid blocking wx main thread on the multi-part modal prompt
                    for (const auto& p : paths) {
                        wxArrayString one;
                        one.Add(wxString::FromUTF8(p));
                        plater->load_files(one);
                    }
                }
            } else {
                plater->load_project(wxString::FromUTF8(paths.front()));
            }
            return {
                {"ok", true},
                {"paths", paths},
                {"mode", mode},
                {"object_count", plater->model().objects.size()},
                {"plate_count", plater->get_partplate_list().get_plate_count()},
            };
        };

        if (is_async) {
            wxAppConsole* app = wxAppConsole::GetInstance();
            if (!app)
                throw std::runtime_error("wxApp instance is not available");
            const uint64_t gen = ++state().load_generation;
            state().loading.store(true);
            {
                std::lock_guard<std::mutex> lk(state().load_mtx);
                state().last_load_result = {
                    {"ok", true},
                    {"status", "running"},
                    {"generation", gen},
                    {"paths", paths},
                    {"mode", mode},
                };
            }
            app->CallAfter([execute_load, gen, paths, mode]() {
                json res;
                try {
                    res = execute_load();
                    res["status"]     = "done";
                    res["generation"] = gen;
                } catch (const std::exception& ex) {
                    res = {
                        {"ok", false},
                        {"status", "error"},
                        {"error", ex.what()},
                        {"generation", gen},
                        {"paths", paths},
                        {"mode", mode},
                    };
                }
                {
                    std::lock_guard<std::mutex> lk(state().load_mtx);
                    state().last_load_result = std::move(res);
                }
                state().loading.store(false);
            });
            return {
                {"ok", true},
                {"async", true},
                {"status", "started"},
                {"generation", gen},
                {"paths", paths},
                {"mode", mode},
            };
        }

        return run_on_main_thread(execute_load, std::chrono::seconds(60));
    }));

    // 3b. Non-blocking status probe for async /project/load (never blocks on modal dialogs)
    srv.Get("/project/load_status", wrap_handler([](const httplib::Request&) -> json {
        json last;
        {
            std::lock_guard<std::mutex> lk(state().load_mtx);
            last = state().last_load_result;
        }
        return {
            {"ok", true},
            {"loading", state().loading.load()},
            {"generation", state().load_generation.load()},
            {"result", std::move(last)},
        };
    }));

    // 4. Silent export of project .3mf or sliced .gcode.3mf (no file dialog)
    srv.Post("/project/export_3mf", wrap_handler([](const httplib::Request& req) -> json {
        const json body       = parse_json_body(req);
        const std::string out = body.at("output_path").get<std::string>();
        const bool with_gcode = body.value("with_gcode", true);
        const int  plate_idx  = body.value("plate_index", -1);

        return run_on_main_thread([out, with_gcode, plate_idx]() -> json {
            auto* plater = require_plater();
            SaveStrategy strategy = SaveStrategy::Silence | SaveStrategy::WithSliceInfo;
            if (with_gcode)
                strategy = strategy | SaveStrategy::WithGcode;

            int rc = plater->export_3mf(boost::filesystem::path(out), strategy, plate_idx, nullptr);
            return {
                {"ok", rc == 0},
                {"rc", rc},
                {"output_path", out},
                {"with_gcode", with_gcode},
                {"plate_index", plate_idx},
            };
        }, std::chrono::seconds(120));
    }));

    // 5. List objects, instances, volumes, bounding boxes, and plate assignments
    srv.Get("/objects", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto* plater = require_plater();
            return {{"ok", true}, {"objects", serialize_objects(plater)}};
        });
    }));

    // 6. Set object or volume extruder (triggers full GUI invalidation/update path)
    srv.Post("/object/set_extruder", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const size_t obj_idx = body.at("object_index").get<size_t>();
        const int    ext_1b  = body.at("extruder").get<int>(); // 1-based extruder slot
        const int    vol_idx = body.value("volume_index", -1);

        return run_on_main_thread([obj_idx, ext_1b, vol_idx]() -> json {
            auto* plater = require_plater();
            auto& objects = plater->model().objects;
            if (obj_idx >= objects.size() || !objects[obj_idx])
                throw std::out_of_range("object_index out of range");

            ModelObject* obj = objects[obj_idx];
            if (vol_idx >= 0) {
                if (static_cast<size_t>(vol_idx) >= obj->volumes.size() || !obj->volumes[vol_idx])
                    throw std::out_of_range("volume_index out of range");
                obj->volumes[vol_idx]->config.set_key_value("extruder", new ConfigOptionInt(ext_1b));
            } else {
                obj->config.set_key_value("extruder", new ConfigOptionInt(ext_1b));
                // Match GUI_ObjectList::set_extruder_for_selected_items: clear MODEL_PART overrides
                for (ModelVolume* mv : obj->volumes) {
                    if (mv && mv->type() == ModelVolumeType::MODEL_PART && mv->config.has("extruder"))
                        mv->config.erase("extruder");
                }
            }
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            plater->notify_filament_usage_changed();
            return {{"ok", true}, {"object_index", obj_idx}, {"volume_index", vol_idx}, {"extruder", ext_1b}};
        });
    }));

    // 6b. Delete object
    srv.Post("/object/delete", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const size_t obj_idx = body.at("object_index").get<size_t>();
        return run_on_main_thread([obj_idx]() -> json {
            auto* plater = require_plater();
            if (obj_idx >= plater->model().objects.size())
                throw std::out_of_range("object_index out of range");
            plater->remove(obj_idx);
            plater->notify_filament_usage_changed();
            plater->update();
            return {{"ok", true}, {"object_count", plater->model().objects.size()}};
        });
    }));

    // 6c. Add / clone an instance of an existing object (no CloneDialog modal)
    srv.Post("/object/add_instance", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const size_t obj_idx = body.at("object_index").get<size_t>();
        return run_on_main_thread([obj_idx, body]() -> json {
            auto* plater  = require_plater();
            auto& objects = plater->model().objects;
            if (obj_idx >= objects.size() || !objects[obj_idx] || objects[obj_idx]->instances.empty())
                throw std::out_of_range("object_index out of range or has no base instance");
            ModelObject*   obj  = objects[obj_idx];
            ModelInstance* inst = obj->add_instance(*obj->instances.front());
            if (body.contains("offset")) {
                auto v = body.at("offset").get<std::vector<double>>();
                if (v.size() != 3) throw std::invalid_argument("offset must have 3 elements");
                inst->set_offset(Vec3d(v[0], v[1], v[2]));
            }
            if (body.contains("rotation")) {
                auto v = body.at("rotation").get<std::vector<double>>();
                if (v.size() != 3) throw std::invalid_argument("rotation must have 3 elements");
                inst->set_rotation(Vec3d(v[0], v[1], v[2]));
            }
            if (body.contains("scale")) {
                auto v = body.at("scale").get<std::vector<double>>();
                if (v.size() != 3) throw std::invalid_argument("scale must have 3 elements");
                inst->set_scaling_factor(Vec3d(v[0], v[1], v[2]));
            }
            const int new_inst_idx = static_cast<int>(obj->instances.size() - 1);
            obj->invalidate_bounding_box();
            if (GUI::PartPlate* plate = plater->get_partplate_list().get_curr_plate()) {
                plate->add_instance(static_cast<int>(obj_idx), new_inst_idx, false);
            }
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            return {
                {"ok", true},
                {"object_index", obj_idx},
                {"instance_index", new_inst_idx},
                {"instance_count", obj->instances.size()},
            };
        });
    }));

    // 6d. Add primitive modifier / negative / support-enforcer / support-blocker / part volume
    srv.Post("/object/add_primitive_volume", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const size_t obj_idx = body.at("object_index").get<size_t>();
        return run_on_main_thread([obj_idx, body]() -> json {
            auto* plater  = require_plater();
            auto& objects = plater->model().objects;
            if (obj_idx >= objects.size() || !objects[obj_idx])
                throw std::out_of_range("object_index out of range");

            const std::string shape = body.value("shape", "box"); // "box" | "cylinder"
            const std::string vtype = body.value("volume_type", "modifier");
            ModelVolumeType mvt = ModelVolumeType::PARAMETER_MODIFIER;
            if (vtype == "part" || vtype == "model_part")
                mvt = ModelVolumeType::MODEL_PART;
            else if (vtype == "negative" || vtype == "negative_volume")
                mvt = ModelVolumeType::NEGATIVE_VOLUME;
            else if (vtype == "support_enforcer")
                mvt = ModelVolumeType::SUPPORT_ENFORCER;
            else if (vtype == "support_blocker")
                mvt = ModelVolumeType::SUPPORT_BLOCKER;
            else if (vtype == "modifier" || vtype == "parameter_modifier")
                mvt = ModelVolumeType::PARAMETER_MODIFIER;
            else
                throw std::invalid_argument("Unsupported volume_type: " + vtype);

            TriangleMesh mesh;
            if (shape == "cylinder") {
                const double r = body.value("radius", 5.0);
                const double h = body.value("height", 5.0);
                mesh = make_cylinder(r, h);
            } else {
                auto sz = body.value("size", std::vector<double>{10.0, 10.0, 10.0});
                if (sz.size() != 3) throw std::invalid_argument("size must have 3 elements");
                mesh = make_cube(sz[0], sz[1], sz[2]);
            }
            ModelObject* obj = objects[obj_idx];
            ModelVolume* vol = obj->add_volume(std::move(mesh), mvt, /*modify_to_center_geometry=*/true);
            vol->name = body.value("name", vtype + "_" + shape);
            if (body.contains("offset")) {
                auto off = body.at("offset").get<std::vector<double>>();
                if (off.size() != 3) throw std::invalid_argument("offset must have 3 elements");
                vol->set_offset(Vec3d(off[0], off[1], off[2]));
            }
            if (body.contains("extruder")) {
                vol->config.set_key_value("extruder", new ConfigOptionInt(body.at("extruder").get<int>()));
            }
            if (body.contains("config") && body.at("config").is_object()) {
                DynamicPrintConfig delta = vol->config.get();
                for (auto it = body.at("config").begin(); it != body.at("config").end(); ++it) {
                    const std::string raw = it.value().is_string() ? it.value().get<std::string>() : it.value().dump();
                    delta.set_deserialize_strict(it.key(), raw);
                }
                vol->config.apply(delta);
            }

            obj->invalidate_bounding_box();
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            plater->notify_filament_usage_changed();
            return {
                {"ok", true},
                {"object_index", obj_idx},
                {"volume_index", obj->volumes.size() - 1},
                {"volume_count", obj->volumes.size()},
                {"volume_type", static_cast<int>(mvt)},
            };
        });
    }));

    // 6e. Set config overrides on a specific volume/modifier
    srv.Post("/object/set_volume_config", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const size_t obj_idx = body.at("object_index").get<size_t>();
        const size_t vol_idx = body.at("volume_index").get<size_t>();
        const json values    = body.at("values");
        return run_on_main_thread([obj_idx, vol_idx, values]() -> json {
            auto* plater  = require_plater();
            auto& objects = plater->model().objects;
            if (obj_idx >= objects.size() || !objects[obj_idx])
                throw std::out_of_range("object_index out of range");
            ModelObject* obj = objects[obj_idx];
            if (vol_idx >= obj->volumes.size() || !obj->volumes[vol_idx])
                throw std::out_of_range("volume_index out of range");

            ModelVolume* vol = obj->volumes[vol_idx];
            DynamicPrintConfig delta = vol->config.get();
            for (auto it = values.begin(); it != values.end(); ++it) {
                const std::string raw = it.value().is_string() ? it.value().get<std::string>() : it.value().dump();
                delta.set_deserialize_strict(it.key(), raw);
            }
            vol->config.apply(delta);
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            return {{"ok", true}, {"object_index", obj_idx}, {"volume_index", vol_idx}};
        });
    }));

    // 6f. Set height-range modifiers (layer_config_ranges) on an object
    srv.Post("/object/set_layer_range", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const size_t obj_idx = body.at("object_index").get<size_t>();
        const bool clear_all = body.value("clear", false);
        const json ranges    = body.value("ranges", json::array());
        return run_on_main_thread([obj_idx, clear_all, ranges]() -> json {
            auto* plater  = require_plater();
            auto& objects = plater->model().objects;
            if (obj_idx >= objects.size() || !objects[obj_idx])
                throw std::out_of_range("object_index out of range");

            ModelObject* obj = objects[obj_idx];
            if (clear_all)
                obj->layer_config_ranges.clear();
            for (const auto& r : ranges) {
                const double z_min = r.at("min_z").get<double>();
                const double z_max = r.at("max_z").get<double>();
                ModelConfig mc;
                if (r.contains("values") && r.at("values").is_object()) {
                    DynamicPrintConfig delta;
                    for (auto it = r.at("values").begin(); it != r.at("values").end(); ++it) {
                        const std::string raw = it.value().is_string() ? it.value().get<std::string>() : it.value().dump();
                        delta.set_deserialize_strict(it.key(), raw);
                    }
                    mc.apply(delta);
                }
                obj->layer_config_ranges[{z_min, z_max}] = std::move(mc);
            }
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            return {{"ok", true}, {"object_index", obj_idx}, {"range_count", obj->layer_config_ranges.size()}};
        });
    }));

    // 7. Set arbitrary per-object config keys
    srv.Post("/object/set_config", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const size_t obj_idx = body.at("object_index").get<size_t>();
        const json values    = body.at("values");

        return run_on_main_thread([obj_idx, values]() -> json {
            auto* plater = require_plater();
            auto& objects = plater->model().objects;
            if (obj_idx >= objects.size() || !objects[obj_idx])
                throw std::out_of_range("object_index out of range");

            ModelObject* obj = objects[obj_idx];
            DynamicPrintConfig delta = obj->config.get();
            for (auto it = values.begin(); it != values.end(); ++it) {
                delta.set_deserialize_strict(it.key(), it.value().is_string() ? it.value().get<std::string>() : it.value().dump());
            }
            obj->config.apply(delta);
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            return {{"ok", true}, {"object_index", obj_idx}};
        });
    }));

    // 7b. Set object instance transform (offset / rotation / scaling)
    srv.Post("/object/set_transform", wrap_handler([](const httplib::Request& req) -> json {
        const json body       = parse_json_body(req);
        const size_t obj_idx  = body.at("object_index").get<size_t>();
        const size_t inst_idx = body.value("instance_index", static_cast<size_t>(0));

        return run_on_main_thread([obj_idx, inst_idx, body]() -> json {
            auto* plater  = require_plater();
            auto& objects = plater->model().objects;
            if (obj_idx >= objects.size() || !objects[obj_idx])
                throw std::out_of_range("object_index out of range");
            ModelObject* obj = objects[obj_idx];
            if (inst_idx >= obj->instances.size() || !obj->instances[inst_idx])
                throw std::out_of_range("instance_index out of range");

            ModelInstance* inst = obj->instances[inst_idx];
            if (body.contains("offset")) {
                auto v = body.at("offset").get<std::vector<double>>();
                if (v.size() != 3) throw std::invalid_argument("offset must have 3 elements");
                inst->set_offset(Vec3d(v[0], v[1], v[2]));
            }
            if (body.contains("rotation")) {
                auto v = body.at("rotation").get<std::vector<double>>();
                if (v.size() != 3) throw std::invalid_argument("rotation must have 3 elements");
                inst->set_rotation(Vec3d(v[0], v[1], v[2]));
            }
            if (body.contains("scale")) {
                auto v = body.at("scale").get<std::vector<double>>();
                if (v.size() != 3) throw std::invalid_argument("scale must have 3 elements");
                inst->set_scaling_factor(Vec3d(v[0], v[1], v[2]));
            }

            obj->invalidate_bounding_box();
            plater->get_partplate_list().notify_instance_update(static_cast<int>(obj_idx), static_cast<int>(inst_idx));
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            return {{"ok", true}, {"object_index", obj_idx}, {"instance_index", inst_idx}};
        });
    }));

    // 8. Read active effective config values (defaults to PresetBundle::full_config(); supports all=true or keys=["*"])
    srv.Post("/config/get", wrap_handler([](const httplib::Request& req) -> json {
        const json body           = parse_json_body(req);
        bool export_all           = body.value("all", false);
        std::vector<std::string> keys;
        if (body.contains("keys") && body.at("keys").is_array()) {
            keys = body.at("keys").get<std::vector<std::string>>();
            for (const auto& k : keys) {
                if (k == "*") {
                    export_all = true;
                    break;
                }
            }
        }
        if (!export_all && keys.empty())
            throw std::invalid_argument("Provide non-empty 'keys' array or 'all': true");
        const std::string scope = body.value("scope", "full"); // "full" | "print" | "printer" | "filament" | "project"

        return run_on_main_thread([keys, scope, export_all]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();

            DynamicPrintConfig merged;
            const DynamicPrintConfig* cfg = nullptr;
            if (scope == "project") {
                cfg = plater->config();
            } else if (scope == "print" && app.preset_bundle) {
                cfg = &app.preset_bundle->prints.get_edited_preset().config;
            } else if (scope == "printer" && app.preset_bundle) {
                cfg = &app.preset_bundle->printers.get_edited_preset().config;
            } else if (scope == "filament" && app.preset_bundle) {
                cfg = &app.preset_bundle->filaments.get_edited_preset().config;
            } else if (app.preset_bundle) {
                merged = app.preset_bundle->full_config();
                cfg    = &merged;
            } else {
                cfg = plater->config();
            }
            if (!cfg)
                throw std::runtime_error("Config is null");

            json vals = json::object();
            if (export_all) {
                for (const auto& k : cfg->keys()) {
                    vals[k] = cfg->opt_serialize(k);
                }
            } else {
                for (const auto& k : keys) {
                    if (cfg->has(k)) {
                        vals[k] = cfg->opt_serialize(k);
                    } else if (plater->config() && plater->config()->has(k)) {
                        vals[k] = plater->config()->opt_serialize(k);
                    } else {
                        vals[k] = nullptr;
                    }
                }
            }
            return {{"ok", true}, {"scope", scope}, {"all", export_all}, {"count", vals.size()}, {"values", std::move(vals)}};
        });
    }));

    // 9. Modify preset config via PresetBundle + GUI Tab reload (supports multi-slot filament_index)
    srv.Post("/config/set", wrap_handler([](const httplib::Request& req) -> json {
        const json body         = parse_json_body(req);
        const std::string scope = body.value("scope", "print"); // "print" | "filament" | "printer"
        const int filament_idx  = body.value("filament_index", -1);
        const json values       = body.at("values");

        return run_on_main_thread([scope, filament_idx, values]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            if (!app.preset_bundle)
                throw std::runtime_error("preset_bundle is null");

            auto apply_kv = [&values](DynamicPrintConfig& cfg) {
                for (auto it = values.begin(); it != values.end(); ++it) {
                    const std::string raw_val = it.value().is_string() ? it.value().get<std::string>() : it.value().dump();
                    cfg.set_deserialize_strict(it.key(), raw_val);
                }
            };

            Preset::Type ptype = Preset::TYPE_PRINT;
            if (scope == "print") {
                ptype = Preset::TYPE_PRINT;
                apply_kv(app.preset_bundle->prints.get_edited_preset().config);
            } else if (scope == "printer") {
                ptype = Preset::TYPE_PRINTER;
                apply_kv(app.preset_bundle->printers.get_edited_preset().config);
            } else if (scope == "filament") {
                ptype = Preset::TYPE_FILAMENT;
                if (filament_idx >= 0) {
                    const auto& fnames = app.preset_bundle->filament_presets;
                    if (static_cast<size_t>(filament_idx) >= fnames.size())
                        throw std::out_of_range("filament_index out of range");
                    Preset* target = app.preset_bundle->filaments.find_preset(fnames[filament_idx]);
                    if (!target)
                        throw std::runtime_error("Filament preset not found: " + fnames[filament_idx]);
                    apply_kv(target->config);
                    if (app.preset_bundle->filaments.get_edited_preset().name == target->name)
                        apply_kv(app.preset_bundle->filaments.get_edited_preset().config);
                    app.preset_bundle->update_multi_material_filament_presets();
                } else {
                    apply_kv(app.preset_bundle->filaments.get_edited_preset().config);
                }
            } else {
                throw std::invalid_argument("Unsupported scope: " + scope);
            }

            if (GUI::Tab* tab = app.get_tab(ptype)) {
                tab->load_current_preset();
            }
            plater->update();
            return {{"ok", true}, {"scope", scope}, {"filament_index", filament_idx}};
        });
    }));

    // 10. Select plate / Arrange plate
    srv.Post("/plate/select", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const int plate_idx  = body.at("plate_index").get<int>();
        const bool need_slic = body.value("need_slice", false);

        return run_on_main_thread([plate_idx, need_slic]() -> json {
            auto* plater = require_plater();
            int rc = plater->select_plate(plate_idx, need_slic);
            return {{"ok", true}, {"rc", rc}, {"curr_plate_index", plater->get_partplate_list().get_curr_plate_index()}};
        });
    }));

    srv.Post("/plate/arrange", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto* plater = require_plater();
            plater->arrange();
            return {{"ok", true}, {"objects", serialize_objects(plater)}};
        }, std::chrono::seconds(60));
    }));

    // 11. Trigger Pressure Advance calibration generator (M-284 / M-363)
    srv.Post("/calib/pa", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);

        Calib_Params params;
        const std::string mode = body.value("mode", "pattern"); // "pattern" | "line" | "tower"
        if (mode == "line")
            params.mode = CalibMode::Calib_PA_Line;
        else if (mode == "tower")
            params.mode = CalibMode::Calib_PA_Tower;
        else
            params.mode = CalibMode::Calib_PA_Pattern;

        params.extruder_id   = body.value("extruder_id", 0);
        params.start         = body.value("start", 0.0);
        params.end           = body.value("end", 0.1);
        params.step          = body.value("step", 0.005);
        params.print_numbers = body.value("print_numbers", true);
        if (body.contains("accelerations"))
            params.accelerations = body.at("accelerations").get<std::vector<double>>();
        if (body.contains("speeds"))
            params.speeds = body.at("speeds").get<std::vector<double>>();

        return run_on_main_thread([params]() -> json {
            auto* plater = require_plater();
            plater->calib_pa(params);
            return {
                {"ok", true},
                {"object_count", plater->model().objects.size()},
                {"plate_count", plater->get_partplate_list().get_plate_count()},
            };
        }, std::chrono::seconds(60));
    }));

    // 12. Start slicing current plate via real on_action_slice_plate sequence + Plater::reslice()
    srv.Post("/slice/start", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const int plate_idx  = body.value("plate_index", -1);

        return run_on_main_thread([plate_idx]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            if (plate_idx >= 0) {
                plater->select_plate(plate_idx, false);
            }
            if (app.preset_bundle) {
                const DynamicPrintConfig full_cfg = app.preset_bundle->full_config();
                auto& print = plater->get_partplate_list().get_current_fff_print();
                const int num_ext = static_cast<int>(app.preset_bundle->filament_presets.size());
                Model::setExtruderParams(full_cfg, num_ext);
                Model::setPrintSpeedTable(full_cfg, print.config());
            }
            const uint64_t gen = ++state().slice_generation;
            const bool res     = plater->reslice();
            return {
                {"ok", true},
                {"reslice_returned", res},
                {"slice_generation", gen},
                {"plate_index", plater->get_partplate_list().get_curr_plate_index()},
            };
        }, std::chrono::seconds(30));
    }));

    // 13. Wait until background slicing finishes (polls on worker thread, reads state on main thread)
    srv.Post("/slice/wait", wrap_handler([](const httplib::Request& req) -> json {
        const json body       = parse_json_body(req);
        const int timeout_ms  = body.value("timeout_ms", 120000);
        const int poll_ms     = body.value("poll_ms", 200);
        const int plate_idx   = body.value("plate_index", -1);

        const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
        while (true) {
            json snap = run_on_main_thread([plate_idx]() -> json {
                auto* plater = require_plater();
                auto& ppl    = plater->get_partplate_list();
                int   idx    = (plate_idx >= 0) ? plate_idx : ppl.get_curr_plate_index();
                GUI::PartPlate* plate = (idx >= 0 && idx < ppl.get_plate_count()) ? ppl.get_plate(idx) : nullptr;
                return {
                    {"slicing", plater->is_background_process_slicing()},
                    {"preview_shown", plater->is_preview_shown()},
                    {"plate", serialize_plate_summary(plate, idx)},
                };
            }, std::chrono::seconds(10));

            const bool slicing = snap.at("slicing").get<bool>();
            if (!slicing) {
                snap["ok"]        = true;
                snap["timed_out"] = false;
                return snap;
            }
            if (std::chrono::steady_clock::now() >= deadline) {
                snap["ok"]        = false;
                snap["timed_out"] = true;
                return snap;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(poll_ms));
        }
    }));

    // 14. Inspect current or specific plate slice/preview state
    srv.Get("/plate/state", wrap_handler([](const httplib::Request& req) -> json {
        int plate_idx = -1;
        if (req.has_param("plate_index"))
            plate_idx = std::stoi(req.get_param_value("plate_index"));

        return run_on_main_thread([plate_idx]() -> json {
            auto* plater = require_plater();
            auto& ppl    = plater->get_partplate_list();
            int   idx    = (plate_idx >= 0) ? plate_idx : ppl.get_curr_plate_index();
            GUI::PartPlate* plate = (idx >= 0 && idx < ppl.get_plate_count()) ? ppl.get_plate(idx) : nullptr;
            return {
                {"ok", true},
                {"slicing", plater->is_background_process_slicing()},
                {"preview_shown", plater->is_preview_shown()},
                {"plate", serialize_plate_summary(plate, idx)},
            };
        });
    }));

    // 15. Inspect active GUI notifications/warnings (V25-293)
    srv.Get("/notifications", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto* plater = require_plater();
            auto* nm     = plater->get_notification_manager();
            json  items  = json::array();
            if (nm) {
                for (const auto& s : nm->dump_active_notifications()) {
                    items.push_back({
                        {"type", s.type},
                        {"level", s.level},
                        {"state", s.state},
                        {"finished", s.finished},
                        {"text1", s.text1},
                        {"text2", s.text2},
                        {"ori_text", s.ori_text},
                        {"source_key", s.source_key},
                    });
                }
            }
            return {{"ok", true}, {"count", items.size()}, {"notifications", std::move(items)}};
        });
    }));

    // 16. Camera & 3D view inspection (B-layer view assertions)
    srv.Get("/camera", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto* plater = require_plater();
            auto& cam    = plater->get_camera();
            const Vec3d pos = cam.get_position();
            const Vec3d tgt = cam.get_target();
            const Vec3d fwd = cam.get_dir_forward();
            const Vec3d up  = cam.get_dir_up();
            return {
                {"ok", true},
                {"type", cam.get_type_as_string()},
                {"zoom", cam.get_zoom()},
                {"fov", cam.get_fov()},
                {"distance", cam.get_distance()},
                {"position", {pos.x(), pos.y(), pos.z()}},
                {"target", {tgt.x(), tgt.y(), tgt.z()}},
                {"forward", {fwd.x(), fwd.y(), fwd.z()}},
                {"up", {up.x(), up.y(), up.z()}},
            };
        });
    }));

    // 17. Switch 3D / Preview view explicitly
    srv.Post("/view/select", wrap_handler([](const httplib::Request& req) -> json {
        const json body       = parse_json_body(req);
        const std::string tab = body.value("view", "3D"); // "3D" | "Preview"
        const bool no_slice   = body.value("no_slice", true);

        return run_on_main_thread([tab, no_slice]() -> json {
            auto* plater = require_plater();
            plater->select_view_3D(tab, no_slice);
            return {{"ok", true}, {"view", tab}, {"preview_shown", plater->is_preview_shown()}};
        });
    }));

    // 18. Camera positioning for clean visual verification screenshots
    srv.Post("/camera/set", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        return run_on_main_thread([body]() -> json {
            auto* plater = require_plater();
            if (body.contains("direction")) {
                plater->select_view(body.at("direction").get<std::string>());
            }
            auto& cam = plater->get_camera();
            if (body.contains("target")) {
                auto t = body.at("target").get<std::vector<double>>();
                if (t.size() != 3) throw std::invalid_argument("target must have 3 elements");
                cam.set_target(Vec3d(t[0], t[1], t[2]));
            }
            if (body.contains("zoom")) {
                cam.set_zoom(body.at("zoom").get<double>());
            }
            plater->update();
            return {{"ok", true}, {"zoom", cam.get_zoom()}};
        });
    }));

    // 19. Plates management & per-plate config (V25-251 vase mode, V25-278 by-object sequence, multi-plate, U1 3MF conversion)
    srv.Get("/plates", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            auto& ppl    = plater->get_partplate_list();
            const auto& model = plater->model();

            DynamicPrintConfig full_cfg;
            const DynamicPrintConfig* cfg_ptr = plater->config();
            if (app.preset_bundle) {
                full_cfg = app.preset_bundle->full_config();
                cfg_ptr  = &full_cfg;
            }
            bool prime_tower_enabled = false;
            const ConfigOptionFloats* wt_x_opt = nullptr;
            const ConfigOptionFloats* wt_y_opt = nullptr;
            if (cfg_ptr) {
                if (const auto* b = cfg_ptr->option<ConfigOptionBool>("enable_prime_tower"))
                    prime_tower_enabled = b->value;
                wt_x_opt = cfg_ptr->option<ConfigOptionFloats>("wipe_tower_x");
                wt_y_opt = cfg_ptr->option<ConfigOptionFloats>("wipe_tower_y");
            }

            json arr = json::array();
            for (int i = 0; i < ppl.get_plate_count(); ++i) {
                GUI::PartPlate* p = ppl.get_plate(i);
                if (!p) continue;

                json plate_objs = json::array();
                for (size_t oi = 0; oi < model.objects.size(); ++oi) {
                    const ModelObject* obj = model.objects[oi];
                    if (!obj) continue;
                    for (size_t ii = 0; ii < obj->instances.size(); ++ii) {
                        if (p->contain_instance(static_cast<int>(oi), static_cast<int>(ii))) {
                            plate_objs.push_back({
                                {"object_index", oi},
                                {"instance_index", ii},
                                {"name", obj->name},
                                {"printable", obj->instances[ii]->printable},
                                {"outside", p->check_outside(static_cast<int>(oi), static_cast<int>(ii))},
                            });
                        }
                    }
                }

                const Vec3d orig = p->get_origin();
                const Vec2d sz   = p->get_size();
                json wt_x_val = nullptr;
                json wt_y_val = nullptr;
                if (wt_x_opt && !wt_x_opt->values.empty()) {
                    wt_x_val = wt_x_opt->values[static_cast<size_t>(i) < wt_x_opt->values.size() ? static_cast<size_t>(i) : 0];
                }
                if (wt_y_opt && !wt_y_opt->values.empty()) {
                    wt_y_val = wt_y_opt->values[static_cast<size_t>(i) < wt_y_opt->values.size() ? static_cast<size_t>(i) : 0];
                }
                bool has_slice_wt = false;
                if (const GCodeProcessorResult* gcode = p->get_slice_result()) {
                    std::lock_guard<std::mutex> lk(gcode->result_mutex);
                    for (const auto& [ext_id, vol] : gcode->print_statistics.wipe_tower_volumes_per_extruder) {
                        if (vol > 0.0) {
                            has_slice_wt = true;
                            break;
                        }
                    }
                }

                arr.push_back({
                    {"index", i},
                    {"name", p->get_plate_name()},
                    {"selected", i == ppl.get_curr_plate_index()},
                    {"locked", p->is_locked()},
                    {"empty", p->empty()},
                    {"printable", p->is_printable()},
                    {"origin", {orig.x(), orig.y(), orig.z()}},
                    {"size", {sz.x(), sz.y()}},
                    {"bed_type", static_cast<int>(p->get_bed_type())},
                    {"print_sequence", static_cast<int>(p->get_print_seq())},
                    {"spiral_vase_mode", p->get_spiral_vase_mode()},
                    {"has_spiral_mode_config", p->has_spiral_mode_config()},
                    {"slice_result_valid", p->is_slice_result_valid()},
                    {"object_count", p->get_objects_on_this_plate().size()},
                    {"objects", std::move(plate_objs)},
                    {"plate_extruders", p->get_extruders(true)},
                    {"wipe_tower", {
                        {"enabled", prime_tower_enabled},
                        {"x", wt_x_val},
                        {"y", wt_y_val},
                        {"has_slice_wipe_tower", has_slice_wt},
                    }},
                });
            }
            return {{"ok", true}, {"curr_plate_index", ppl.get_curr_plate_index()}, {"plates", std::move(arr)}};
        });
    }));

    srv.Post("/plate/add", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const bool sel  = body.value("select", true);
        return run_on_main_thread([sel]() -> json {
            auto* plater = require_plater();
            auto& ppl    = plater->get_partplate_list();
            ppl.create_plate(true);
            int idx = ppl.get_plate_count() - 1;
            if (sel)
                ppl.select_plate(idx);
            plater->update();
            return {{"ok", true}, {"plate_index", idx}, {"plate_count", ppl.get_plate_count()}};
        });
    }));

    srv.Post("/plate/delete", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const int idx   = body.value("plate_index", -1);
        return run_on_main_thread([idx]() -> json {
            auto* plater = require_plater();
            int rc = plater->delete_plate(idx);
            plater->update();
            return {{"ok", true}, {"rc", rc}, {"plate_count", plater->get_partplate_list().get_plate_count()}};
        });
    }));

    srv.Post("/plate/set_config", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const int idx   = body.value("plate_index", -1);
        return run_on_main_thread([idx, body]() -> json {
            auto* plater = require_plater();
            auto& ppl    = plater->get_partplate_list();
            int target   = (idx >= 0) ? idx : ppl.get_curr_plate_index();
            GUI::PartPlate* plate = (target >= 0 && target < ppl.get_plate_count()) ? ppl.get_plate(target) : nullptr;
            if (!plate)
                throw std::out_of_range("plate_index out of range");

            if (body.contains("print_sequence")) {
                const std::string ps = body.at("print_sequence").get<std::string>();
                if (ps == "by_layer" || ps == "by layer")
                    plate->set_print_seq(PrintSequence::ByLayer);
                else if (ps == "by_object" || ps == "by object")
                    plate->set_print_seq(PrintSequence::ByObject);
                else
                    plate->set_print_seq(PrintSequence::ByDefault);
            }
            if (body.contains("spiral_mode")) {
                if (body.at("spiral_mode").is_string() && body.at("spiral_mode").get<std::string>() == "global")
                    plate->set_spiral_vase_mode(false, true);
                else
                    plate->set_spiral_vase_mode(body.at("spiral_mode").get<bool>(), false);
            }
            if (body.contains("bed_type")) {
                plate->set_bed_type(static_cast<BedType>(body.at("bed_type").get<int>()));
            }
            if (body.contains("name")) {
                plate->set_plate_name(body.at("name").get<std::string>());
            }
            if (body.contains("locked")) {
                plate->lock(body.at("locked").get<bool>());
            }
            plater->update();
            return {
                {"ok", true},
                {"plate_index", target},
                {"name", plate->get_plate_name()},
                {"locked", plate->is_locked()},
                {"print_sequence", static_cast<int>(plate->get_print_seq())},
                {"spiral_vase_mode", plate->get_spiral_vase_mode()},
                {"bed_type", static_cast<int>(plate->get_bed_type())},
            };
        });
    }));

    // 20. Per-plate custom G-code markers (pause, color change, toolchange at exact print_z)
    srv.Get("/plate/custom_gcode", wrap_handler([](const httplib::Request& req) -> json {
        int idx = -1;
        if (req.has_param("plate_index"))
            idx = std::stoi(req.get_param_value("plate_index"));
        return run_on_main_thread([idx]() -> json {
            auto* plater = require_plater();
            int target   = (idx >= 0) ? idx : plater->get_partplate_list().get_curr_plate_index();
            json items   = json::array();
            auto it      = plater->model().plates_custom_gcodes.find(target);
            if (it != plater->model().plates_custom_gcodes.end()) {
                for (const auto& item : it->second.gcodes) {
                    items.push_back({
                        {"print_z", item.print_z},
                        {"type", static_cast<int>(item.type)},
                        {"extruder", item.extruder},
                        {"color", item.color},
                        {"extra", item.extra},
                    });
                }
            }
            return {{"ok", true}, {"plate_index", target}, {"items", std::move(items)}};
        });
    }));

    srv.Post("/plate/custom_gcode", wrap_handler([](const httplib::Request& req) -> json {
        const json body      = parse_json_body(req);
        const int idx        = body.value("plate_index", -1);
        const bool clear_all = body.value("clear", false);
        const json items     = body.value("items", json::array());
        return run_on_main_thread([idx, clear_all, items]() -> json {
            auto* plater = require_plater();
            int target   = (idx >= 0) ? idx : plater->get_partplate_list().get_curr_plate_index();
            auto& info   = plater->model().plates_custom_gcodes[target];
            if (clear_all)
                info.gcodes.clear();
            info.mode = CustomGCode::MultiAsSingle;
            for (const auto& j : items) {
                CustomGCode::Item item{};
                item.print_z  = j.at("print_z").get<double>();
                item.extruder = j.value("extruder", 1);
                item.color    = j.value("color", std::string("#FF8000"));
                item.extra    = j.value("extra", std::string(""));
                const std::string t = j.value("type", std::string("PausePrint"));
                if (t == "ColorChange") item.type = CustomGCode::ColorChange;
                else if (t == "ToolChange") item.type = CustomGCode::ToolChange;
                else if (t == "Custom") item.type = CustomGCode::Custom;
                else item.type = CustomGCode::PausePrint;
                info.gcodes.push_back(std::move(item));
            }
            std::sort(info.gcodes.begin(), info.gcodes.end());
            plater->update();
            return {{"ok", true}, {"plate_index", target}, {"count", info.gcodes.size()}};
        });
    }));

    // 21. Presets & dynamic filament slot controls
    srv.Get("/presets/list", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto& app = GUI::wxGetApp();
            if (!app.preset_bundle)
                throw std::runtime_error("preset_bundle is null");
            auto& pb = *app.preset_bundle;
            json printers = json::array();
            for (const auto& p : pb.printers) {
                if (p.is_visible) printers.push_back(p.name);
            }
            json prints = json::array();
            for (const auto& p : pb.prints) {
                if (p.is_visible && p.is_compatible) prints.push_back(p.name);
            }
            json filaments = json::array();
            for (const auto& p : pb.filaments) {
                if (p.is_visible && p.is_compatible) filaments.push_back(p.name);
            }
            return {
                {"ok", true},
                {"active_printer", pb.printers.get_selected_preset_name()},
                {"active_print", pb.prints.get_selected_preset_name()},
                {"active_filaments", pb.filament_presets},
                {"filament_count", pb.filament_presets.size()},
                {"printers", std::move(printers)},
                {"prints", std::move(prints)},
                {"filaments", std::move(filaments)},
            };
        });
    }));

    srv.Post("/presets/select", wrap_handler([](const httplib::Request& req) -> json {
        const json body        = parse_json_body(req);
        const std::string kind = body.at("type").get<std::string>(); // "printer" | "print" | "filament"
        const std::string name = body.at("name").get<std::string>();
        return run_on_main_thread([kind, name]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            Preset::Type pt = Preset::TYPE_PRINT;
            if (kind == "printer") pt = Preset::TYPE_PRINTER;
            else if (kind == "filament") pt = Preset::TYPE_FILAMENT;
            else if (kind == "print") pt = Preset::TYPE_PRINT;
            else throw std::invalid_argument("Unsupported preset type: " + kind);

            GUI::Tab* tab = app.get_tab(pt);
            if (!tab) throw std::runtime_error("Tab not found for preset type");
            bool ok = tab->select_preset(name, false, "", true);
            plater->update();
            return {{"ok", ok}, {"type", kind}, {"name", name}};
        });
    }));

    srv.Post("/filaments/set_count", wrap_handler([](const httplib::Request& req) -> json {
        const json body     = parse_json_body(req);
        const size_t target = body.at("count").get<size_t>();
        if (target < 1 || target > 128)
            throw std::invalid_argument("filament count must be between 1 and 128");
        return run_on_main_thread([target]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            auto& sb     = plater->sidebar();
            while (app.preset_bundle->filament_presets.size() < target) {
                const size_t before = app.preset_bundle->filament_presets.size();
                sb.add_filament();
                if (app.preset_bundle->filament_presets.size() == before)
                    break;
            }
            while (app.preset_bundle->filament_presets.size() > target) {
                const size_t before = app.preset_bundle->filament_presets.size();
                sb.delete_filament(before - 1);
                if (app.preset_bundle->filament_presets.size() == before)
                    break;
            }
            plater->update();
            plater->notify_filament_usage_changed();
            return {
                {"ok", true},
                {"filament_count", app.preset_bundle->filament_presets.size()},
                {"active_filaments", app.preset_bundle->filament_presets},
            };
        }, std::chrono::seconds(180));
    }));

    // 21b. Detailed physical + mixed filament inspection (U1 3MF conversion: 64/65 slots, mixed recipes, color mapping)
    srv.Get("/project/filaments", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            if (!app.preset_bundle)
                throw std::runtime_error("preset_bundle is null");
            auto& pb = *app.preset_bundle;
            const DynamicPrintConfig full_cfg = pb.full_config();

            std::vector<std::string> phys_colors = plater->get_extruder_colors_from_plater_config(nullptr, false);
            const auto* ftype_opt = full_cfg.option<ConfigOptionStrings>("filament_type");
            const auto* fcol_opt  = pb.project_config.option<ConfigOptionStrings>("filament_colour");

            json phys_arr = json::array();
            for (size_t i = 0; i < pb.filament_presets.size(); ++i) {
                const std::string& pname = pb.filament_presets[i];
                const Preset* pr         = pb.filaments.find_preset(pname);
                std::string color;
                if (fcol_opt && i < fcol_opt->values.size() && !fcol_opt->values[i].empty())
                    color = fcol_opt->values[i];
                else if (i < phys_colors.size())
                    color = phys_colors[i];
                std::string ftype;
                if (ftype_opt && i < ftype_opt->values.size())
                    ftype = ftype_opt->values[i];
                else if (pr) {
                    if (const auto* ft = pr->config.option<ConfigOptionStrings>("filament_type"); ft && !ft->values.empty())
                        ftype = ft->values.front();
                }
                phys_arr.push_back({
                    {"slot_index", i + 1},
                    {"preset_name", pname},
                    {"color", color},
                    {"type", ftype},
                    {"found", pr != nullptr},
                    {"is_system", pr ? pr->is_system : false},
                    {"is_user", pr ? pr->is_user() : false},
                    {"inherits", pr ? pr->inherits() : std::string("")},
                    {"vendor", (pr && pr->vendor) ? pr->vendor->id : std::string("")},
                });
            }

            const size_t num_phys = pb.filament_presets.size();
            json mixed_arr        = json::array();
            unsigned int next_vid = static_cast<unsigned int>(num_phys + 1);
            for (const auto& mf : pb.mixed_filaments.mixed_filaments()) {
                unsigned int vid = 0;
                if (mf.enabled && !mf.deleted) {
                    vid = next_vid++;
                }
                mixed_arr.push_back({
                    {"virtual_id", vid},
                    {"stable_id", mf.stable_id},
                    {"component_a", mf.component_a},
                    {"component_b", mf.component_b},
                    {"ratio_a", mf.ratio_a},
                    {"ratio_b", mf.ratio_b},
                    {"mix_b_percent", mf.mix_b_percent},
                    {"manual_pattern", mf.manual_pattern},
                    {"gradient_component_ids", mf.gradient_component_ids},
                    {"gradient_component_weights", mf.gradient_component_weights},
                    {"distribution_mode", mf.distribution_mode},
                    {"gradient_enabled", mf.gradient_enabled},
                    {"gradient_start", mf.gradient_start},
                    {"gradient_end", mf.gradient_end},
                    {"display_color", mf.display_color},
                    {"enabled", mf.enabled},
                    {"deleted", mf.deleted},
                    {"custom", mf.custom},
                    {"origin_auto", mf.origin_auto},
                    {"ui_mode", mf.ui_mode},
                });
            }

            std::string mixed_defs_raw;
            if (pb.project_config.has("mixed_filament_definitions")) {
                mixed_defs_raw = pb.project_config.opt_serialize("mixed_filament_definitions");
            }
            return {
                {"ok", true},
                {"physical_count", num_phys},
                {"physical_filaments", std::move(phys_arr)},
                {"mixed_enabled_count", pb.mixed_filaments.enabled_count()},
                {"total_filaments", pb.mixed_filaments.total_filaments(num_phys)},
                {"mixed_filament_definitions_raw", mixed_defs_raw},
                {"mixed_filaments", std::move(mixed_arr)},
            };
        });
    }));

    // 21c. Detailed printer/preset/dirty state (U1 auto-add/reuse/dedup & user-modification preservation)
    srv.Get("/presets/state", wrap_handler([](const httplib::Request& req) -> json {
        const bool visible_only = req.has_param("visible_only") ? (req.get_param_value("visible_only") != "0") : true;
        return run_on_main_thread([visible_only]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            if (!app.preset_bundle)
                throw std::runtime_error("preset_bundle is null");
            auto& pb = *app.preset_bundle;

            auto serialize_printer_preset = [](const Preset& p) -> json {
                const auto& cfg = p.config;
                std::string model_str;
                if (const auto* o = cfg.option<ConfigOptionString>("printer_model"))
                    model_str = o->value;
                json nozzles = json::array();
                if (const auto* o = cfg.option<ConfigOptionFloats>("nozzle_diameter")) {
                    for (double d : o->values) nozzles.push_back(d);
                }
                json bed_area = json::array();
                if (const auto* o = cfg.option<ConfigOptionPoints>("printable_area")) {
                    for (const auto& pt : o->values) bed_area.push_back({pt.x(), pt.y()});
                }
                double printable_h = 0.0;
                if (const auto* o = cfg.option<ConfigOptionFloat>("printable_height"))
                    printable_h = o->value;
                bool single_ext_mm = false;
                if (const auto* o = cfg.option<ConfigOptionBool>("single_extruder_multi_material"))
                    single_ext_mm = o->value;
                return {
                    {"name", p.name},
                    {"is_visible", p.is_visible},
                    {"is_system", p.is_system},
                    {"is_default", p.is_default},
                    {"is_user", p.is_user()},
                    {"is_dirty", p.is_dirty},
                    {"inherits", p.inherits()},
                    {"vendor", p.vendor ? p.vendor->id : std::string("")},
                    {"printer_model", model_str},
                    {"nozzle_diameter", std::move(nozzles)},
                    {"extruder_count", cfg.option<ConfigOptionFloats>("nozzle_diameter") ? cfg.option<ConfigOptionFloats>("nozzle_diameter")->values.size() : 0},
                    {"printable_area", std::move(bed_area)},
                    {"printable_height", printable_h},
                    {"single_extruder_multi_material", single_ext_mm},
                };
            };

            json printers_detail = json::array();
            json u1_printers     = json::array();
            for (const auto& p : pb.printers) {
                if (visible_only && !p.is_visible)
                    continue;
                json jp = serialize_printer_preset(p);
                const std::string model_s = jp.at("printer_model").get<std::string>();
                if (p.name.find("U1") != std::string::npos || model_s.find("U1") != std::string::npos) {
                    u1_printers.push_back(p.name);
                }
                printers_detail.push_back(std::move(jp));
            }

            return {
                {"ok", true},
                {"project_dirty", plater->is_project_dirty()},
                {"project_filename", std::string(plater->get_project_filename().utf8_str().data())},
                {"active_printer", pb.printers.get_selected_preset_name()},
                {"printer_dirty", pb.printers.current_is_dirty()},
                {"active_print", pb.prints.get_selected_preset_name()},
                {"print_dirty", pb.prints.current_is_dirty()},
                {"active_filament", pb.filaments.get_selected_preset_name()},
                {"filament_dirty", pb.filaments.current_is_dirty()},
                {"active_filaments", pb.filament_presets},
                {"active_printer_details", serialize_printer_preset(pb.printers.get_edited_preset())},
                {"u1_printers", std::move(u1_printers)},
                {"printers_detail", std::move(printers_detail)},
            };
        });
    }));

    // 22. Additional calibration generators (flowrate, temp, retraction, max_vol_speed, vfa)
    srv.Post("/calib/run", wrap_handler([](const httplib::Request& req) -> json {
        const json body        = parse_json_body(req);
        const std::string kind = body.at("kind").get<std::string>();
        return run_on_main_thread([kind, body]() -> json {
            auto* plater = require_plater();
            if (kind == "flowrate") {
                const bool is_linear = body.value("is_linear", false);
                const int  pass      = body.value("pass", 1);
                plater->calib_flowrate(is_linear, pass);
            } else {
                Calib_Params params;
                params.start = body.value("start", 0.0);
                params.end   = body.value("end", 10.0);
                params.step  = body.value("step", 1.0);
                if (kind == "temp") {
                    params.mode = CalibMode::Calib_Temp_Tower;
                    plater->calib_temp(params);
                } else if (kind == "retraction") {
                    params.mode = CalibMode::Calib_Retraction_tower;
                    plater->calib_retraction(params);
                } else if (kind == "max_vol_speed") {
                    params.mode = CalibMode::Calib_Vol_speed_Tower;
                    plater->calib_max_vol_speed(params);
                } else if (kind == "vfa") {
                    params.mode = CalibMode::Calib_VFA_Tower;
                    plater->calib_VFA(params);
                } else {
                    throw std::invalid_argument("Unsupported calibration kind: " + kind);
                }
            }
            return {
                {"ok", true},
                {"kind", kind},
                {"object_count", plater->model().objects.size()},
                {"plate_count", plater->get_partplate_list().get_plate_count()},
            };
        }, std::chrono::seconds(60));
    }));

    // 23. Process & memory telemetry (V25-253 repeat-slice memory leak tracking)
    srv.Get("/process/metrics", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto* plater = require_plater();
            double ws_mb = 0.0, peak_ws_mb = 0.0, priv_mb = 0.0;
            unsigned long pid = 0;
#ifdef _WIN32
            pid = static_cast<unsigned long>(::GetCurrentProcessId());
            PROCESS_MEMORY_COUNTERS_EX pmc{};
            if (::GetProcessMemoryInfo(::GetCurrentProcess(), reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&pmc), sizeof(pmc))) {
                ws_mb      = static_cast<double>(pmc.WorkingSetSize) / (1024.0 * 1024.0);
                peak_ws_mb = static_cast<double>(pmc.PeakWorkingSetSize) / (1024.0 * 1024.0);
                priv_mb    = static_cast<double>(pmc.PrivateUsage) / (1024.0 * 1024.0);
            }
#endif
            return {
                {"ok", true},
                {"pid", pid},
                {"working_set_mb", ws_mb},
                {"peak_working_set_mb", peak_ws_mb},
                {"private_mb", priv_mb},
                {"object_count", plater->model().objects.size()},
                {"plate_count", plater->get_partplate_list().get_plate_count()},
                {"slice_generation", state().slice_generation.load()},
            };
        });
    }));

    // 24. Filament colors & Color Mixing Match (zero-UIA palette & recipe matching)
    srv.Post("/filaments/set_colors", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const auto colors = body.at("colors").get<std::vector<std::string>>();
        if (colors.empty())
            throw std::invalid_argument("colors must not be empty");
        return run_on_main_thread([colors]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            if (!app.preset_bundle)
                throw std::runtime_error("preset_bundle is null");
            auto* opt = app.preset_bundle->project_config.option<ConfigOptionStrings>("filament_colour");
            if (!opt)
                throw std::runtime_error("filament_colour option not found");
            opt->values = colors;
            plater->update_filament_colors_in_full_config();
            plater->sidebar().update_presets(Preset::TYPE_FILAMENT);
            plater->update();
            return {{"ok", true}, {"colors", opt->values}};
        });
    }));

    srv.Post("/filaments/color_match", wrap_handler([](const httplib::Request& req) -> json {
        const json body              = parse_json_body(req);
        const std::string target_hex = body.at("target_color").get<std::string>();
        const int min_pct            = body.value("min_component_percent", 0);
        const int max_pct            = body.value("max_component_percent", 100);
        const bool check_compat      = body.value("check_compatible", true);
        return run_on_main_thread([target_hex, min_pct, max_pct, check_compat]() -> json {
            auto* plater = require_plater();
            const std::vector<std::string> phys = plater->get_extruder_colors_from_plater_config(nullptr, false);
            wxColour target_col;
            if (!GUI::try_parse_color_match_hex(wxString::FromUTF8(target_hex), target_col))
                throw std::invalid_argument("Invalid target_color hex: " + target_hex);
            const auto rec = GUI::build_best_color_match_recipe(phys, target_col, min_pct, max_pct, check_compat);
            return {
                {"ok", true},
                {"physical_colors", phys},
                {"target_color", target_hex},
                {"valid", rec.valid},
                {"component_a", rec.component_a},
                {"component_b", rec.component_b},
                {"mix_b_percent", rec.mix_b_percent},
                {"manual_pattern", rec.manual_pattern},
                {"gradient_component_ids", rec.gradient_component_ids},
                {"gradient_component_weights", rec.gradient_component_weights},
                {"preview_color", rec.preview_color.GetAsString(wxC2S_HTML_SYNTAX).ToStdString()},
                {"delta_e", std::isfinite(rec.delta_e) ? json(rec.delta_e) : json(nullptr)},
            };
        });
    }));

    // 25. Zero-UIA colored OBJ import with programmatic CIELAB nearest-extruder or explicit color matching
    srv.Post("/project/load_obj_colored", wrap_handler([](const httplib::Request& req) -> json {
        const json body           = parse_json_body(req);
        const std::string path    = body.at("path").get<std::string>();
        const std::string strat   = body.value("strategy", "nearest_lab"); // "nearest_lab" | "explicit" | "single"
        const int default_ext     = body.value("first_extruder", 1);
        std::vector<int> explicit_map;
        if (body.contains("color_to_extruder") && body.at("color_to_extruder").is_array())
            explicit_map = body.at("color_to_extruder").get<std::vector<int>>();

        return run_on_main_thread([path, strat, default_ext, explicit_map]() -> json {
            auto* plater = require_plater();
            const std::vector<std::string> ext_hexes = plater->get_extruder_colors_from_plater_config(nullptr, false);
            std::vector<GUI::CIELab> ext_labs;
            ext_labs.reserve(ext_hexes.size());
            for (const auto& hx : ext_hexes) {
                wxColour c = GUI::parse_mixed_color(hx);
                ext_labs.push_back(GUI::sRGB_to_CIELab(c));
            }

            size_t input_color_count = 0;
            bool   was_single_color  = false;
            std::map<unsigned int, int> assigned_counts;
            json matched_samples = json::array();

            auto obj_color_fun = [&](std::vector<RGBA>& input_colors, bool is_single_color,
                                     std::vector<unsigned char>& filament_ids, unsigned char& first_extruder_id) {
                input_color_count = input_colors.size();
                was_single_color  = is_single_color;
                filament_ids.resize(input_colors.size(), static_cast<unsigned char>(std::max(1, default_ext)));
                first_extruder_id = static_cast<unsigned char>(std::max(1, default_ext));

                if (strat == "single" || ext_labs.empty()) {
                    for (size_t i = 0; i < input_colors.size(); ++i) {
                        filament_ids[i] = first_extruder_id;
                        assigned_counts[first_extruder_id]++;
                    }
                    return;
                }

                for (size_t i = 0; i < input_colors.size(); ++i) {
                    int chosen = std::max(1, default_ext);
                    if (strat == "explicit" && !explicit_map.empty()) {
                        chosen = explicit_map[i % explicit_map.size()];
                    } else {
                        const auto& c = input_colors[i];
                        wxColour wc(static_cast<unsigned char>(std::clamp(c[0] * 255.0f, 0.0f, 255.0f)),
                                    static_cast<unsigned char>(std::clamp(c[1] * 255.0f, 0.0f, 255.0f)),
                                    static_cast<unsigned char>(std::clamp(c[2] * 255.0f, 0.0f, 255.0f)));
                        const GUI::CIELab lab = GUI::sRGB_to_CIELab(wc);
                        double best_de = std::numeric_limits<double>::infinity();
                        for (size_t k = 0; k < ext_labs.size(); ++k) {
                            const double de = GUI::delta_e_lab(lab, ext_labs[k]);
                            if (de < best_de) {
                                best_de = de;
                                chosen  = static_cast<int>(k + 1);
                            }
                        }
                        if (matched_samples.size() < 16) {
                            matched_samples.push_back({
                                {"index", i},
                                {"rgb", {wc.Red(), wc.Green(), wc.Blue()}},
                                {"extruder", chosen},
                                {"delta_e", best_de},
                            });
                        }
                    }
                    chosen = std::clamp(chosen, 1, static_cast<int>(std::max<size_t>(1, ext_labs.size())));
                    filament_ids[i] = static_cast<unsigned char>(chosen);
                    assigned_counts[chosen]++;
                }
                if (!filament_ids.empty())
                    first_extruder_id = filament_ids.front();
            };

            Model loaded = Model::read_from_file(
                path, nullptr, nullptr, LoadStrategy::AddDefaultInstances,
                nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, 0, obj_color_fun);

            // Persist the color-segmented model to a temp 3MF and import silently via load_files
            const std::string tmp_3mf_str =
                (boost::filesystem::path(Slic3r::data_dir()) / "_bridge_obj_colored.3mf").string();
            StoreParams sp;
            sp.path     = tmp_3mf_str.c_str();
            sp.model    = &loaded;
            sp.config   = nullptr;
            sp.strategy = SaveStrategy::Silence;
            const bool saved = store_bbs_3mf(sp);
            release_PlateData_list(sp.plate_data_list);
            if (!saved)
                throw std::runtime_error("Failed to stage colored OBJ into temporary 3MF");

            wxArrayString one;
            one.Add(wxString::FromUTF8(tmp_3mf_str));
            plater->load_files(one);
            plater->notify_filament_usage_changed();
            plater->update();

            json counts_j = json::object();
            for (const auto& kv : assigned_counts)
                counts_j[std::to_string(kv.first)] = kv.second;

            return {
                {"ok", true},
                {"path", path},
                {"strategy", strat},
                {"extruder_colors", ext_hexes},
                {"input_color_count", input_color_count},
                {"is_single_color", was_single_color},
                {"assigned_extruder_counts", std::move(counts_j)},
                {"matched_samples", std::move(matched_samples)},
                {"object_count", plater->model().objects.size()},
            };
        }, std::chrono::seconds(90));
    }));

    // 26. Universal In-Process wxWidgets UI Inspection & Control (ZERO Windows UIA!)
    auto dump_wx_node = [](auto&& self, wxWindow* w, const std::string& path, int depth, int max_depth,
                           bool only_visible, const std::string& filter_lower) -> json {
        if (!w || depth > max_depth)
            return nullptr;
        const bool shown = w->IsShownOnScreen();
        if (only_visible && !shown)
            return nullptr;

        const std::string cls   = w->GetClassInfo() ? std::string(wxString(w->GetClassInfo()->GetClassName()).utf8_str().data()) : "";
        const std::string name  = std::string(w->GetName().utf8_str().data());
        const std::string label = std::string(w->GetLabel().utf8_str().data());
        const wxRect r          = w->GetScreenRect();

        json node = {
            {"path", path},
            {"id", w->GetId()},
            {"class", cls},
            {"name", name},
            {"label", label},
            {"enabled", w->IsEnabled()},
            {"shown", shown},
            {"rect", {r.x, r.y, r.width, r.height}},
            {"center", {r.x + r.width / 2, r.y + r.height / 2}},
        };

        if (auto* tc = dynamic_cast<wxTextCtrl*>(w)) {
            node["value"] = std::string(tc->GetValue().utf8_str().data());
        } else if (auto* sc = dynamic_cast<wxSpinCtrl*>(w)) {
            node["value"] = sc->GetValue();
        } else if (auto* cb = dynamic_cast<wxCheckBox*>(w)) {
            node["checked"] = cb->GetValue();
        } else if (auto* ch = dynamic_cast<wxChoice*>(w)) {
            node["selection"] = ch->GetSelection();
            node["value"]     = std::string(ch->GetStringSelection().utf8_str().data());
        }

        json kids = json::array();
        int idx = 0;
        for (wxWindow* child : w->GetChildren()) {
            const std::string cpath = path + "/" + std::to_string(idx++);
            json cj = self(self, child, cpath, depth + 1, max_depth, only_visible, filter_lower);
            if (!cj.is_null())
                kids.push_back(std::move(cj));
        }

        if (!filter_lower.empty()) {
            auto contains_icase = [&filter_lower](const std::string& s) {
                std::string lo = s;
                std::transform(lo.begin(), lo.end(), lo.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
                return lo.find(filter_lower) != std::string::npos;
            };
            const bool self_match = contains_icase(cls) || contains_icase(name) || contains_icase(label);
            if (!self_match && kids.empty())
                return nullptr;
        }
        if (!kids.empty())
            node["children"] = std::move(kids);
        return node;
    };

    auto find_wx_widget = [](const json& query) -> wxWindow* {
        const std::string q_path  = query.value("path", std::string(""));
        const int         q_id    = query.value("id", -999999);
        const std::string q_name  = query.value("name", std::string(""));
        const std::string q_label = query.value("label", std::string(""));
        const std::string q_lsub  = query.value("label_contains", std::string(""));
        const std::string q_cls   = query.value("class", std::string(""));
        const std::string q_win   = query.value("window_contains", std::string(""));
        const bool only_vis       = query.value("only_visible", true);

        auto to_lower = [](std::string s) {
            std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
            return s;
        };
        const std::string lsub_lo = to_lower(q_lsub);
        const std::string win_lo  = to_lower(q_win);

        // Search in reverse order so active modal dialogs (most recently created TLW) match first
        std::vector<wxWindow*> tlws;
        for (wxWindowList::compatibility_iterator node = wxTopLevelWindows.GetFirst(); node; node = node->GetNext()) {
            if (wxWindow* w = node->GetData())
                tlws.push_back(w);
        }

        wxWindow* found = nullptr;
        auto walk = [&](auto&& self, wxWindow* w, const std::string& path) -> void {
            if (!w || found)
                return;
            if (only_vis && !w->IsShownOnScreen())
                return;

            const std::string cls   = w->GetClassInfo() ? std::string(wxString(w->GetClassInfo()->GetClassName()).utf8_str().data()) : "";
            const std::string name  = std::string(w->GetName().utf8_str().data());
            const std::string label = std::string(w->GetLabel().utf8_str().data());

            bool match = true;
            if (!q_path.empty() && path != q_path) match = false;
            if (q_id != -999999 && w->GetId() != q_id) match = false;
            if (!q_name.empty() && name != q_name) match = false;
            if (!q_label.empty() && label != q_label) match = false;
            if (!lsub_lo.empty() && to_lower(label).find(lsub_lo) == std::string::npos) match = false;
            if (!q_cls.empty() && cls != q_cls) match = false;

            if (match && (!q_path.empty() || q_id != -999999 || !q_name.empty() || !q_label.empty() || !lsub_lo.empty() || !q_cls.empty())) {
                found = w;
                return;
            }
            int idx = 0;
            for (wxWindow* child : w->GetChildren()) {
                self(self, child, path + "/" + std::to_string(idx++));
                if (found)
                    return;
            }
        };

        for (int ti = static_cast<int>(tlws.size()) - 1; ti >= 0 && !found; --ti) {
            wxWindow* tlw = tlws[ti];
            if (!win_lo.empty()) {
                const std::string t = to_lower(std::string(tlw->GetLabel().utf8_str().data()));
                if (t.find(win_lo) == std::string::npos)
                    continue;
            }
            walk(walk, tlw, "tlw[" + std::to_string(ti) + "]");
        }
        return found;
    };

    srv.Get("/ui/tree", wrap_handler([dump_wx_node](const httplib::Request& req) -> json {
        const bool only_vis = req.has_param("only_visible") ? (req.get_param_value("only_visible") != "0") : true;
        const int max_depth = req.has_param("max_depth") ? std::stoi(req.get_param_value("max_depth")) : 10;
        std::string filt    = req.has_param("filter") ? req.get_param_value("filter") : "";
        std::transform(filt.begin(), filt.end(), filt.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });

        return run_on_main_thread([dump_wx_node, only_vis, max_depth, filt]() -> json {
            json windows = json::array();
            int idx = 0;
            for (wxWindowList::compatibility_iterator node = wxTopLevelWindows.GetFirst(); node; node = node->GetNext()) {
                wxWindow* tlw = node->GetData();
                json j = dump_wx_node(dump_wx_node, tlw, "tlw[" + std::to_string(idx++) + "]", 0, max_depth, only_vis, filt);
                if (!j.is_null())
                    windows.push_back(std::move(j));
            }
            return {{"ok", true}, {"window_count", windows.size()}, {"windows", std::move(windows)}};
        });
    }));

    srv.Post("/ui/click", wrap_handler([find_wx_widget](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const std::string mode = body.value("mode", "auto"); // "auto" | "button" | "mouse"
        return run_on_main_thread([find_wx_widget, body, mode]() -> json {
            wxWindow* w = find_wx_widget(body);
            if (!w)
                throw std::runtime_error("Target wxWindow widget not found for query: " + body.dump());
            if (!w->IsEnabled())
                throw std::runtime_error("Target widget is disabled");

            const std::string cls   = w->GetClassInfo() ? std::string(wxString(w->GetClassInfo()->GetClassName()).utf8_str().data()) : "";
            const std::string label = std::string(w->GetLabel().utf8_str().data());

            if (auto* cb = dynamic_cast<wxCheckBox*>(w); cb && mode != "mouse") {
                cb->SetValue(!cb->GetValue());
                wxCommandEvent ev(wxEVT_CHECKBOX, cb->GetId());
                ev.SetEventObject(cb);
                ev.SetInt(cb->GetValue() ? 1 : 0);
                cb->GetEventHandler()->ProcessEvent(ev);
            } else if (dynamic_cast<wxAnyButton*>(w) && mode != "mouse") {
                wxCommandEvent ev(wxEVT_BUTTON, w->GetId());
                ev.SetEventObject(w);
                w->GetEventHandler()->ProcessEvent(ev);
            } else if (mode == "button") {
                wxCommandEvent ev(wxEVT_BUTTON, w->GetId());
                ev.SetEventObject(w);
                w->GetEventHandler()->ProcessEvent(ev);
            } else {
                // Works on Snapmaker Orca custom-drawn wxWindow widgets (Button, CheckBox, ScalableButton, etc.)
                const wxSize sz = w->GetClientSize();
                const wxPoint pt(std::max(1, sz.x / 2), std::max(1, sz.y / 2));
                wxMouseEvent down(wxEVT_LEFT_DOWN);
                down.SetEventObject(w);
                down.SetPosition(pt);
                down.SetLeftDown(true);
                w->GetEventHandler()->ProcessEvent(down);

                wxMouseEvent up(wxEVT_LEFT_UP);
                up.SetEventObject(w);
                up.SetPosition(pt);
                up.SetLeftDown(false);
                w->GetEventHandler()->ProcessEvent(up);
            }
            return {{"ok", true}, {"id", w->GetId()}, {"class", cls}, {"label", label}, {"mode", mode}};
        });
    }));

    srv.Post("/ui/set_value", wrap_handler([find_wx_widget](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        return run_on_main_thread([find_wx_widget, body]() -> json {
            wxWindow* w = find_wx_widget(body);
            if (!w)
                throw std::runtime_error("Target wxWindow widget not found");
            if (auto* tc = dynamic_cast<wxTextCtrl*>(w)) {
                const std::string val = body.at("value").is_string() ? body.at("value").get<std::string>() : body.at("value").dump();
                tc->ChangeValue(wxString::FromUTF8(val));
                wxCommandEvent ev(wxEVT_TEXT, tc->GetId());
                ev.SetEventObject(tc);
                ev.SetString(wxString::FromUTF8(val));
                tc->GetEventHandler()->ProcessEvent(ev);
                if (body.value("press_enter", true)) {
                    wxCommandEvent ev2(wxEVT_TEXT_ENTER, tc->GetId());
                    ev2.SetEventObject(tc);
                    ev2.SetString(wxString::FromUTF8(val));
                    tc->GetEventHandler()->ProcessEvent(ev2);
                }
                return {{"ok", true}, {"class", "wxTextCtrl"}, {"value", val}};
            }
            if (auto* sc = dynamic_cast<wxSpinCtrl*>(w)) {
                const int val = body.at("value").get<int>();
                sc->SetValue(val);
                wxSpinEvent ev(wxEVT_SPINCTRL, sc->GetId());
                ev.SetEventObject(sc);
                ev.SetPosition(val);
                sc->GetEventHandler()->ProcessEvent(ev);
                return {{"ok", true}, {"class", "wxSpinCtrl"}, {"value", val}};
            }
            if (auto* cb = dynamic_cast<wxCheckBox*>(w)) {
                const bool val = body.at("value").get<bool>();
                cb->SetValue(val);
                wxCommandEvent ev(wxEVT_CHECKBOX, cb->GetId());
                ev.SetEventObject(cb);
                ev.SetInt(val ? 1 : 0);
                cb->GetEventHandler()->ProcessEvent(ev);
                return {{"ok", true}, {"class", "wxCheckBox"}, {"checked", val}};
            }
            if (auto* ch = dynamic_cast<wxChoice*>(w)) {
                if (body.at("value").is_number_integer()) {
                    ch->SetSelection(body.at("value").get<int>());
                } else {
                    ch->SetStringSelection(wxString::FromUTF8(body.at("value").get<std::string>()));
                }
                wxCommandEvent ev(wxEVT_CHOICE, ch->GetId());
                ev.SetEventObject(ch);
                ev.SetInt(ch->GetSelection());
                ch->GetEventHandler()->ProcessEvent(ev);
                return {{"ok", true}, {"class", "wxChoice"}, {"selection", ch->GetSelection()}};
            }
            if (auto* cmb = dynamic_cast<wxComboBox*>(w)) {
                if (body.at("value").is_number_integer()) {
                    cmb->SetSelection(body.at("value").get<int>());
                } else {
                    const wxString ws = wxString::FromUTF8(body.at("value").get<std::string>());
                    if (!cmb->SetStringSelection(ws))
                        cmb->SetValue(ws);
                }
                wxCommandEvent ev(wxEVT_COMBOBOX, cmb->GetId());
                ev.SetEventObject(cmb);
                ev.SetInt(cmb->GetSelection());
                cmb->GetEventHandler()->ProcessEvent(ev);
                return {{"ok", true}, {"class", "wxComboBox"}, {"selection", cmb->GetSelection()}, {"value", std::string(cmb->GetValue().utf8_str().data())}};
            }
            if (auto* rb = dynamic_cast<wxRadioButton*>(w)) {
                const bool val = body.at("value").get<bool>();
                rb->SetValue(val);
                wxCommandEvent ev(wxEVT_RADIOBUTTON, rb->GetId());
                ev.SetEventObject(rb);
                ev.SetInt(val ? 1 : 0);
                rb->GetEventHandler()->ProcessEvent(ev);
                return {{"ok", true}, {"class", "wxRadioButton"}, {"checked", val}};
            }
            throw std::runtime_error("Unsupported widget type for /ui/set_value");
        });
    }));

    // 27. Live C++ Log Inspection & Runtime Log-Level Control
    srv.Get("/logs", wrap_handler([](const httplib::Request& req) -> json {
        const size_t tail_n = req.has_param("tail") ? static_cast<size_t>(std::stoul(req.get_param_value("tail"))) : 200;
        const std::string grep = req.has_param("grep") ? req.get_param_value("grep") : "";

        const boost::filesystem::path log_dir = boost::filesystem::path(Slic3r::data_dir()) / "log";
        boost::filesystem::path latest_file;
        std::time_t latest_mtime = 0;
        if (boost::filesystem::exists(log_dir) && boost::filesystem::is_directory(log_dir)) {
            for (const auto& entry : boost::filesystem::directory_iterator(log_dir)) {
                if (!boost::filesystem::is_regular_file(entry.path()))
                    continue;
                std::time_t mt = boost::filesystem::last_write_time(entry.path());
                if (latest_file.empty() || mt >= latest_mtime) {
                    latest_file  = entry.path();
                    latest_mtime = mt;
                }
            }
        }

        std::vector<std::string> lines;
        if (!latest_file.empty()) {
            std::ifstream ifs(latest_file.string(), std::ios::in);
            std::string line;
            while (std::getline(ifs, line)) {
                if (grep.empty() || line.find(grep) != std::string::npos) {
                    lines.push_back(line);
                }
            }
        }
        const size_t total = lines.size();
        if (lines.size() > tail_n) {
            lines.erase(lines.begin(), lines.begin() + (lines.size() - tail_n));
        }
        return {
            {"ok", true},
            {"log_file", latest_file.string()},
            {"total_matching_lines", total},
            {"lines", std::move(lines)},
        };
    }));

    srv.Post("/logs/level", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const std::string lvl = body.at("level").get<std::string>(); // "fatal"|"error"|"warning"|"info"|"debug"|"trace"
        return run_on_main_thread([lvl]() -> json {
            Slic3r::set_logging_level(Slic3r::level_string_to_boost(lvl));
            return {{"ok", true}, {"level", lvl}};
        });
    }));

    // 28. Universal Modal Dialog Inspector, Dismiss, & Rule-Based Auto-Modal Watchdog
    auto collect_dialog_info = [](wxDialog* dlg) -> json {
        std::string texts;
        json buttons = json::array();
        json widgets = json::array();
        auto walk = [&](auto&& self, wxWindow* w) -> void {
            if (!w) return;
            if (auto* st = dynamic_cast<wxStaticText*>(w)) {
                const std::string t = std::string(st->GetLabel().utf8_str().data());
                if (!t.empty()) {
                    if (!texts.empty()) texts += "\n";
                    texts += t;
                }
            }
            const std::string cls  = w->GetClassInfo() ? std::string(wxString(w->GetClassInfo()->GetClassName()).utf8_str().data()) : "";
            const std::string name = std::string(w->GetName().utf8_str().data());
            const std::string lbl  = std::string(w->GetLabel().utf8_str().data());
            const int wid          = w->GetId();

            if (auto* ch = dynamic_cast<wxChoice*>(w)) {
                json items = json::array();
                for (unsigned int k = 0; k < ch->GetCount(); ++k)
                    items.push_back(std::string(ch->GetString(k).utf8_str().data()));
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()},
                                   {"selection", ch->GetSelection()}, {"value", std::string(ch->GetStringSelection().utf8_str().data())}, {"choices", std::move(items)}});
            } else if (auto* cmb = dynamic_cast<wxComboBox*>(w)) {
                json items = json::array();
                for (unsigned int k = 0; k < cmb->GetCount(); ++k)
                    items.push_back(std::string(cmb->GetString(k).utf8_str().data()));
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()},
                                   {"selection", cmb->GetSelection()}, {"value", std::string(cmb->GetValue().utf8_str().data())}, {"choices", std::move(items)}});
            } else if (auto* rb = dynamic_cast<wxRadioButton*>(w)) {
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()}, {"checked", rb->GetValue()}});
            } else if (auto* cb = dynamic_cast<wxCheckBox*>(w)) {
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()}, {"checked", cb->GetValue()}});
            } else if (auto* tc = dynamic_cast<wxTextCtrl*>(w)) {
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()}, {"value", std::string(tc->GetValue().utf8_str().data())}});
            } else if (auto* sc = dynamic_cast<wxSpinCtrl*>(w)) {
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()}, {"value", sc->GetValue()}});
            } else if (auto* lb = dynamic_cast<wxListBox*>(w)) {
                json items = json::array();
                const unsigned int lim = std::min<unsigned int>(lb->GetCount(), 200U);
                for (unsigned int k = 0; k < lim; ++k)
                    items.push_back(std::string(lb->GetString(k).utf8_str().data()));
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()},
                                   {"selection", lb->GetSelection()}, {"item_count", lb->GetCount()}, {"items", std::move(items)}});
            } else if (auto* lc = dynamic_cast<wxListCtrl*>(w)) {
                json items = json::array();
                const long total = lc->GetItemCount();
                const long lim   = std::min<long>(total, 200L);
                const int cols   = std::max(1, lc->GetColumnCount());
                for (long row = 0; row < lim; ++row) {
                    if (cols == 1) {
                        items.push_back(std::string(lc->GetItemText(row).utf8_str().data()));
                    } else {
                        json r = json::array();
                        for (int c = 0; c < cols; ++c)
                            r.push_back(std::string(lc->GetItemText(row, c).utf8_str().data()));
                        items.push_back(std::move(r));
                    }
                }
                widgets.push_back({{"id", wid}, {"class", cls}, {"name", name}, {"label", lbl}, {"enabled", w->IsEnabled()},
                                   {"item_count", total}, {"items", std::move(items)}});
            }

            if (dynamic_cast<wxAnyButton*>(w) || wid == wxID_OK || wid == wxID_YES || wid == wxID_NO || wid == wxID_CANCEL ||
                (!lbl.empty() && (cls == "wxWindow" || cls == "Button") && w->GetSize().x >= 40 && w->GetSize().x <= 240 && w->GetSize().y >= 20 && w->GetSize().y <= 60)) {
                if (!lbl.empty()) {
                    buttons.push_back({{"id", wid}, {"class", cls}, {"label", lbl}, {"enabled", w->IsEnabled()}});
                }
            }
            for (wxWindow* c : w->GetChildren())
                self(self, c);
        };
        walk(walk, dlg);
        return {
            {"title", std::string(dlg->GetTitle().utf8_str().data())},
            {"is_modal", dlg->IsModal()},
            {"shown", dlg->IsShownOnScreen()},
            {"text", texts},
            {"buttons", std::move(buttons)},
            {"widgets", std::move(widgets)},
        };
    };

    auto dismiss_top_modal = [collect_dialog_info](const std::string& action, const std::string& btn_sub,
                                                   const std::string& title_filter = "", const std::string& text_filter = "") -> json {
        wxDialog* top_dlg = nullptr;
        for (wxWindowList::compatibility_iterator node = wxTopLevelWindows.GetLast(); node; node = node->GetPrevious()) {
            if (auto* dlg = dynamic_cast<wxDialog*>(node->GetData())) {
                if (dlg->IsShownOnScreen() && dlg->IsModal()) {
                    top_dlg = dlg;
                    break;
                }
            }
        }
        if (!top_dlg)
            return {{"dismissed", false}};

        json info = collect_dialog_info(top_dlg);

        auto to_lower = [](std::string s) {
            std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
            return s;
        };

        if (!title_filter.empty()) {
            const std::string t_lo = to_lower(info.value("title", std::string("")));
            if (t_lo.find(to_lower(title_filter)) == std::string::npos)
                return {{"dismissed", false}, {"skipped_by_filter", true}, {"dialog", info}};
        }
        if (!text_filter.empty()) {
            const std::string x_lo = to_lower(info.value("text", std::string("")));
            if (x_lo.find(to_lower(text_filter)) == std::string::npos)
                return {{"dismissed", false}, {"skipped_by_filter", true}, {"dialog", info}};
        }

        if (action == "log_only") {
            const std::uintptr_t ptr_val = reinterpret_cast<std::uintptr_t>(top_dlg);
            std::lock_guard<std::mutex> lk(state().modal_mtx);
            if (state().last_logged_modal_ptr != ptr_val) {
                state().last_logged_modal_ptr = ptr_val;
                state().modal_history.push_back({{"dismissed", false}, {"action", "log_only"}, {"dialog", info}});
            }
            return {{"dismissed", false}, {"logged", true}, {"dialog", info}};
        }

        // Pick preferred button labels for the requested action
        std::vector<std::string> targets;
        if (!btn_sub.empty()) {
            targets.push_back(to_lower(btn_sub));
        } else if (action == "discard") {
            targets = {"discard", "don't save", "放弃", "不保存", "no", "cancel"};
        } else if (action == "cancel" || action == "no") {
            targets = {"no", "cancel", "discard", "close", "取消", "否", "放弃"};
        } else {
            // "accept" / "yes" / "ok" (also safely discards 'Unsaved Changes / Transfer' prompts)
            targets = {"yes", "ok", "discard", "confirm", "continue", "是", "确定", "放弃", "继续"};
        }

        wxWindow* chosen_btn = nullptr;
        auto find_btn = [&](auto&& self, wxWindow* w) -> void {
            if (!w || chosen_btn) return;
            if (w != top_dlg) {
                const std::string lbl = to_lower(std::string(w->GetLabel().utf8_str().data()));
                if (!lbl.empty() && w->IsShownOnScreen() && w->IsEnabled()) {
                    for (const auto& t : targets) {
                        if (lbl == t || lbl.find(t) != std::string::npos) {
                            // Avoid matching static text paragraphs
                            if (!dynamic_cast<wxStaticText*>(w)) {
                                chosen_btn = w;
                                return;
                            }
                        }
                    }
                }
            }
            for (wxWindow* c : w->GetChildren()) {
                self(self, c);
                if (chosen_btn) return;
            }
        };
        find_btn(find_btn, top_dlg);

        std::string method = "end_modal";
        if (chosen_btn) {
            method = "click_button:" + std::string(chosen_btn->GetLabel().utf8_str().data());
            if (dynamic_cast<wxAnyButton*>(chosen_btn)) {
                wxCommandEvent ev(wxEVT_BUTTON, chosen_btn->GetId());
                ev.SetEventObject(chosen_btn);
                chosen_btn->GetEventHandler()->ProcessEvent(ev);
            } else {
                const wxSize sz = chosen_btn->GetClientSize();
                const wxPoint pt(std::max(1, sz.x / 2), std::max(1, sz.y / 2));
                wxMouseEvent down(wxEVT_LEFT_DOWN);
                down.SetEventObject(chosen_btn);
                down.SetPosition(pt);
                down.SetLeftDown(true);
                chosen_btn->GetEventHandler()->ProcessEvent(down);

                wxMouseEvent up(wxEVT_LEFT_UP);
                up.SetEventObject(chosen_btn);
                up.SetPosition(pt);
                up.SetLeftDown(false);
                chosen_btn->GetEventHandler()->ProcessEvent(up);
            }
        }
        // Guarantee modal exits even if custom button event didn't call EndModal
        if (top_dlg->IsModal()) {
            const int code = (action == "cancel" || action == "no") ? wxID_NO : wxID_YES;
            top_dlg->EndModal(code);
        }

        json rec = {
            {"dismissed", true},
            {"action", action},
            {"method", method},
            {"dialog", info},
        };
        {
            std::lock_guard<std::mutex> lk(state().modal_mtx);
            state().last_logged_modal_ptr = 0;
            state().modal_history.push_back(rec);
        }
        return rec;
    };

    srv.Get("/ui/modals", wrap_handler([collect_dialog_info](const httplib::Request&) -> json {
        return run_on_main_thread([collect_dialog_info]() -> json {
            json active = json::array();
            for (wxWindowList::compatibility_iterator node = wxTopLevelWindows.GetFirst(); node; node = node->GetNext()) {
                if (auto* dlg = dynamic_cast<wxDialog*>(node->GetData())) {
                    if (dlg->IsShownOnScreen())
                        active.push_back(collect_dialog_info(dlg));
                }
            }
            json hist;
            std::string pol, tf, xf;
            {
                std::lock_guard<std::mutex> lk(state().modal_mtx);
                hist = state().modal_history;
                pol  = state().auto_modal_policy;
                tf   = state().auto_modal_title_contains;
                xf   = state().auto_modal_text_contains;
            }
            return {{"ok", true}, {"policy", pol}, {"title_contains", tf}, {"text_contains", xf}, {"active_modals", std::move(active)}, {"history", std::move(hist)}};
        });
    }));

    srv.Post("/ui/dismiss_modal", wrap_handler([dismiss_top_modal](const httplib::Request& req) -> json {
        const json body          = parse_json_body(req);
        const std::string action = body.value("action", "accept"); // "accept" | "yes" | "ok" | "no" | "cancel" | "discard"
        const std::string label  = body.value("button_label", "");
        const std::string tf     = body.value("title_contains", "");
        const std::string xf     = body.value("text_contains", "");
        return run_on_main_thread([dismiss_top_modal, action, label, tf, xf]() -> json {
            json r = dismiss_top_modal(action, label, tf, xf);
            r["ok"] = true;
            return r;
        });
    }));

    srv.Post("/ui/auto_modal", wrap_handler([dismiss_top_modal](const httplib::Request& req) -> json {
        const json body          = parse_json_body(req);
        const std::string policy = body.value("policy", "accept"); // "off" | "accept" | "cancel" | "discard" | "log_only"
        const bool clear_hist    = body.value("clear_history", false);
        const std::string tf     = body.value("title_contains", "");
        const std::string xf     = body.value("text_contains", "");
        return run_on_main_thread([dismiss_top_modal, policy, clear_hist, tf, xf]() -> json {
            auto& st = state();
            {
                std::lock_guard<std::mutex> lk(st.modal_mtx);
                st.auto_modal_policy         = policy;
                st.auto_modal_title_contains = tf;
                st.auto_modal_text_contains  = xf;
                st.last_logged_modal_ptr     = 0;
                if (clear_hist)
                    st.modal_history = json::array();
            }
            if (policy == "off") {
                if (st.modal_timer) {
                    st.modal_timer->Stop();
                }
            } else {
                if (!st.modal_timer) {
                    st.modal_timer = std::make_unique<wxTimer>();
                    st.modal_timer->Bind(wxEVT_TIMER, [dismiss_top_modal](wxTimerEvent&) {
                        std::string pol, t_f, x_f;
                        {
                            std::lock_guard<std::mutex> lk(state().modal_mtx);
                            pol = state().auto_modal_policy;
                            t_f = state().auto_modal_title_contains;
                            x_f = state().auto_modal_text_contains;
                        }
                        if (pol != "off") {
                            dismiss_top_modal(pol, "", t_f, x_f);
                        }
                    });
                }
                st.modal_timer->Start(250);
            }
            return {{"ok", true}, {"policy", policy}, {"title_contains", tf}, {"text_contains", xf}};
        });
    }));

    // 29. Reset modified presets cleanly (prevents 'Unsaved Changes' modals on calibration / preset switches)
    srv.Post("/presets/reset_dirty", wrap_handler([](const httplib::Request&) -> json {
        return run_on_main_thread([]() -> json {
            auto& app    = GUI::wxGetApp();
            auto* plater = require_plater();
            if (app.preset_bundle) {
                for (Preset::Type pt : {Preset::TYPE_PRINT, Preset::TYPE_FILAMENT, Preset::TYPE_PRINTER}) {
                    if (GUI::Tab* tab = app.get_tab(pt)) {
                        const std::string cur =
                            (pt == Preset::TYPE_PRINT)    ? app.preset_bundle->prints.get_selected_preset_name() :
                            (pt == Preset::TYPE_FILAMENT) ? app.preset_bundle->filaments.get_selected_preset_name() :
                                                            app.preset_bundle->printers.get_selected_preset_name();
                        if (!cur.empty())
                            tab->select_preset(cur, false, "", true);
                    }
                }
                plater->reset_project_dirty_initial_presets();
                plater->update();
            }
            return {{"ok", true}};
        });
    }));
}

} // namespace

bool modal_dialog_active(std::string* title)
{
    // wx modal dialogs (Orca's MessageDialog, Tab/Plater dialogs, ...)
    for (wxWindowList::compatibility_iterator node = wxTopLevelWindows.GetLast(); node; node = node->GetPrevious()) {
        if (auto* dlg = dynamic_cast<wxDialog*>(node->GetData())) {
            if (dlg->IsShownOnScreen() && dlg->IsModal()) {
                if (title)
                    *title = dlg->GetTitle().ToUTF8().data();
                return true;
            }
        }
    }
#ifdef _WIN32
    // Native modal boxes (::MessageBox / common dialogs) are not wx top-level windows.
    struct Probe { bool found = false; std::wstring title; } probe;
    ::EnumThreadWindows(
        ::GetCurrentThreadId(),
        [](HWND hwnd, LPARAM lp) -> BOOL {
            wchar_t cls[16] = {0};
            if (::IsWindowVisible(hwnd) && ::GetClassNameW(hwnd, cls, 16) > 0 && std::wstring(cls) == L"#32770") {
                auto* p = reinterpret_cast<Probe*>(lp);
                wchar_t buf[256] = {0};
                ::GetWindowTextW(hwnd, buf, 255);
                p->found = true;
                p->title = buf;
                return FALSE;
            }
            return TRUE;
        },
        reinterpret_cast<LPARAM>(&probe));
    if (probe.found) {
        if (title)
            *title = wxString(probe.title.c_str()).ToUTF8().data();
        return true;
    }
#endif
    return false;
}

void start()
{
    auto& st = state();
    if (st.running.load())
        return;

    const std::string port_str = get_env_str("ORCA_TEST_BRIDGE_PORT");
    if (port_str.empty())
        return; // Dormant unless explicitly requested

    int port = 0;
    try {
        port = std::stoi(port_str);
    } catch (...) {
        BOOST_LOG_TRIVIAL(error) << "[orca-test-bridge] Invalid ORCA_TEST_BRIDGE_PORT: " << port_str;
        return;
    }
    if (port <= 0 || port > 65535) {
        BOOST_LOG_TRIVIAL(error) << "[orca-test-bridge] Port out of range: " << port;
        return;
    }

    st.port       = port;
    st.auth_token = get_env_str("ORCA_TEST_BRIDGE_TOKEN");
    st.server     = std::make_unique<httplib::Server>();
    register_routes(*st.server);

    st.running.store(true);
    st.server_thread = std::thread([&st]() {
        BOOST_LOG_TRIVIAL(info) << "[orca-test-bridge] Listening on http://127.0.0.1:" << st.port;
        if (!st.server->listen("127.0.0.1", st.port)) {
            BOOST_LOG_TRIVIAL(error) << "[orca-test-bridge] Failed to bind 127.0.0.1:" << st.port;
        }
        st.running.store(false);
    });
}

void stop()
{
    // Flush ORCA_PERF_TRACE rows (independent of whether the HTTP bridge was started).
    PerfTrace::shutdown();

    auto& st = state();
    if (st.modal_timer) {
        st.modal_timer->Stop();
        st.modal_timer.reset();
    }
    if (st.server) {
        st.server->stop();
    }
    if (st.server_thread.joinable()) {
        st.server_thread.join();
    }
    st.server.reset();
    st.running.store(false);
}

} // namespace TestBridge
} // namespace Slic3r
