#include "orca_test_bridge/BridgeLifecycle.hpp"
#include "MainThreadDispatcher.hpp"

// Include httplib BEFORE any headers that might pull <windows.h> without winsock2.
#include "httplib.h"

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <map>
#include <memory>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <boost/filesystem/path.hpp>
#include <boost/log/trivial.hpp>
#include <nlohmann/json.hpp>

#include "libslic3r/Config.hpp"
#include "libslic3r/ExtrusionEntity.hpp"
#include "libslic3r/Format/bbs_3mf.hpp"
#include "libslic3r/GCode/GCodeProcessor.hpp"
#include "libslic3r/Model.hpp"
#include "libslic3r/Preset.hpp"
#include "libslic3r/PresetBundle.hpp"
#include "libslic3r/calib.hpp"

#include "slic3r/GUI/Camera.hpp"
#include "slic3r/GUI/GUI_App.hpp"
#include "slic3r/GUI/MainFrame.hpp"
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
    int                              port{0};
    std::string                      auth_token;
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

json serialize_objects(GUI::Plater* plater)
{
    json arr = json::array();
    const auto& model = plater->model();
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
            const Transform3d& m = inst->get_matrix();
            json mat = json::array();
            for (int r = 0; r < 4; ++r) {
                json row = json::array();
                for (int c = 0; c < 4; ++c)
                    row.push_back(m(r, c));
                mat.push_back(std::move(row));
            }
            insts.push_back({
                {"index", j},
                {"printable", inst->printable},
                {"plate_index", plater->get_partplate_list().find_instance_belongs(static_cast<int>(i), static_cast<int>(j))},
                {"matrix", std::move(mat)},
            });
        }
        jobj["instances"] = std::move(insts);

        json vols = json::array();
        for (size_t v = 0; v < obj->volumes.size(); ++v) {
            const ModelVolume* vol = obj->volumes[v];
            if (!vol)
                continue;
            json jv = {
                {"index", v},
                {"name", vol->name},
                {"type", static_cast<int>(vol->type())},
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
            try {
                json result = handler_fn(req);
                send_json(res, result, 200);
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
                {"preview_shown", plater ? plater->is_preview_shown() : false},
                {"plate_count", plater ? plater->get_partplate_list().get_plate_count() : 0},
                {"curr_plate_index", plater ? plater->get_partplate_list().get_curr_plate_index() : -1},
                {"slice_generation", state().slice_generation.load()},
                {"port", state().port},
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

    // 3. Load 3MF project or STL/OBJ/STEP/G-code files (supports single "path" or list "paths")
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
        if (paths.empty())
            throw std::invalid_argument("paths must not be empty");

        return run_on_main_thread([paths, mode, as_single_object]() -> json {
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
        }, std::chrono::seconds(60));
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
            }
            plater->changed_object(static_cast<int>(obj_idx));
            plater->update();
            return {{"ok", true}, {"object_index", obj_idx}, {"volume_index", vol_idx}, {"extruder", ext_1b}};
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

    // 8. Read active effective config values
    srv.Post("/config/get", wrap_handler([](const httplib::Request& req) -> json {
        const json body = parse_json_body(req);
        const std::vector<std::string> keys = body.at("keys").get<std::vector<std::string>>();

        return run_on_main_thread([keys]() -> json {
            auto* plater = require_plater();
            const DynamicPrintConfig* cfg = plater->config();
            if (!cfg)
                throw std::runtime_error("Plater config is null");

            json vals = json::object();
            for (const auto& k : keys) {
                if (cfg->has(k)) {
                    vals[k] = cfg->opt_serialize(k);
                } else {
                    vals[k] = nullptr;
                }
            }
            return {{"ok", true}, {"values", std::move(vals)}};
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
}

} // namespace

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
    auto& st = state();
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
