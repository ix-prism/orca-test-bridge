"""
First-class headless desktop-CLI runner for Snapmaker Orca (~92% of libslic3r bugs).

Isolates --datadir and --outputdir per run, materializes patched machine/process/filament
JSON overlays without touching shared resources/, enforces timeouts, reads back effective
Metadata/project_settings.config, and parses exported plate G-code via gcode_analyzer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import pathlib
import shutil
import subprocess
import tempfile
import time
from typing import Any
import zipfile

from config_factory import CaseOverrides, materialize_cli_profiles, verify_effective_config
from gcode_analyzer import ParsedGCode, parse_gcode_3mf


@dataclass
class CliRunResult:
    exit_code: int
    wall_ms: float
    timed_out: bool
    stdout: str
    stderr: str
    output_3mf: pathlib.Path | None
    settings: dict[str, Any] = field(default_factory=dict)
    plates: dict[str, ParsedGCode] = field(default_factory=dict)
    config_mismatches: list[str] = field(default_factory=list)
    run_dir: pathlib.Path | None = None

    @property
    def first_plate(self) -> ParsedGCode | None:
        if not self.plates:
            return None
        return next(iter(self.plates.values()))


class OrcaCliRunner:
    """Deterministic headless CLI slicer runner with isolated profiles & config readback."""

    def __init__(
        self,
        exe_path: str | pathlib.Path,
        *,
        base_machine: str | pathlib.Path | None = None,
        base_process: str | pathlib.Path | None = None,
        base_filaments: list[str | pathlib.Path] | None = None,
    ) -> None:
        self.exe_path = pathlib.Path(exe_path)
        if not self.exe_path.is_file():
            raise FileNotFoundError(f"Snapmaker Orca executable not found: {self.exe_path}")

        profiles_root = self.exe_path.parent / "resources" / "profiles" / "Snapmaker"
        self.base_machine = pathlib.Path(base_machine) if base_machine else (
            profiles_root / "machine" / "Snapmaker U1 (0.4 nozzle).json"
        )
        self.base_process = pathlib.Path(base_process) if base_process else (
            profiles_root / "process" / "0.20mm Standard @Snapmaker U1 (0.4 nozzle).json"
        )
        if base_filaments:
            self.base_filaments = [pathlib.Path(p) for p in base_filaments]
        else:
            default_fil = profiles_root / "filament" / "Generic PLA @U1 0.4 nozzle.json"
            if not default_fil.is_file():
                candidates = sorted((profiles_root / "filament").glob("*PLA*U1*0.4*.json"))
                default_fil = candidates[0] if candidates else default_fil
            self.base_filaments = [default_fil, default_fil, default_fil, default_fil]

    def slice(
        self,
        input_model: str | pathlib.Path,
        overrides: CaseOverrides | None = None,
        *,
        plate: int = 0,
        expected_config: dict[str, Any] | None = None,
        out_dir: str | pathlib.Path | None = None,
        timeout_sec: float = 120.0,
        keep_workdir: bool = True,
        extra_args: list[str] | None = None,
        track_comment_prefixes: tuple[str, ...] = ("; DIAG_", "; TOTAL_TOOLCHANGES="),
        center_xy: tuple[float, float] = (135.0, 135.0),
    ) -> CliRunResult:
        run_dir = pathlib.Path(out_dir) if out_dir else pathlib.Path(tempfile.mkdtemp(prefix="orca_cli_run_"))
        datadir = run_dir / "datadir"
        outdir = run_dir / "out"
        profdir = run_dir / "profiles"
        for d in (datadir, outdir, profdir):
            d.mkdir(parents=True, exist_ok=True)

        ov = overrides or CaseOverrides()
        mat = materialize_cli_profiles(
            self.base_machine,
            self.base_process,
            self.base_filaments,
            ov,
            profdir,
        )

        # Build complete Snapmaker Orca project_settings.config from the flattened profiles
        m_cfg = json.loads(mat["machine"].read_text(encoding="utf-8"))
        p_cfg = json.loads(mat["process"].read_text(encoding="utf-8"))
        f_cfgs = [json.loads(fp.read_text(encoding="utf-8")) for fp in mat["filaments"]]

        merged_proj: dict[str, Any] = {}
        merged_proj.update(m_cfg)
        merged_proj.update(p_cfg)
        # Merge array-typed filament keys across all slots
        fil_keys: set[str] = set()
        for fc in f_cfgs:
            fil_keys.update(fc.keys())
        for fk in fil_keys:
            if fk in (
                "type",
                "name",
                "from",
                "setting_id",
                "instantiation",
                "compatible_printers",
                "compatible_printers_condition",
                "compatible_prints",
                "compatible_prints_condition",
                "filament_id",
                "description",
                "renamed_from",
            ):
                continue
            vals = []
            for fc in f_cfgs:
                v = fc.get(fk)
                if isinstance(v, list) and v:
                    vals.append(v[0])
                elif v is not None:
                    vals.append(v)
            if vals:
                merged_proj[fk] = vals

        merged_proj["version"] = "2.4.2"
        merged_proj["from"] = "project"
        merged_proj["printer_settings_id"] = m_cfg.get("name", "Snapmaker U1 (0.4 nozzle)")
        merged_proj["print_settings_id"] = p_cfg.get("name", "0.20mm Standard @Snapmaker U1 (0.4 nozzle)")
        merged_proj["filament_settings_id"] = [fc.get("name", "Generic PLA @U1 0.4 nozzle") for fc in f_cfgs]
        merged_proj["filament_colour"] = ["#FF8000", "#00AE42", "#0078D7", "#E53935"][: len(f_cfgs)]
        for meta_k in (
            "type",
            "name",
            "setting_id",
            "instantiation",
            "description",
            "renamed_from",
            "compatible_printers",
            "compatible_printers_condition",
            "compatible_prints",
            "compatible_prints_condition",
        ):
            merged_proj.pop(meta_k, None)

        # Wrap raw .stl/.obj into a native Snapmaker Orca .3mf (or inject complete project_settings + thumbnails)
        in_path = pathlib.Path(input_model)
        if in_path.suffix.lower() in (".stl", ".obj"):
            import trimesh
            from model_factory.assembly_3mf import AssemblyPart, build_orca_3mf

            mesh = trimesh.load_mesh(str(in_path), force="mesh")
            cx, cy = center_xy
            bmin, bmax = mesh.bounds
            mesh.apply_translation([-(bmin[0] + bmax[0]) / 2.0, -(bmin[1] + bmax[1]) / 2.0, -bmin[2]])
            in_path = build_orca_3mf(
                [AssemblyPart(mesh=mesh, name=in_path.stem, extruder=1, offset_xyz=(cx, cy, 0.0))],
                run_dir / f"{in_path.stem}_wrapped.3mf",
                project_settings=merged_proj,
            )
        elif in_path.suffix.lower() == ".3mf":
            from model_factory.assembly_3mf import PLACEHOLDER_PNG_BYTES, PLATE1_THUMBNAIL_ENTRIES

            with zipfile.ZipFile(in_path, "r") as zin:
                names = set(zin.namelist())
                has_full = False
                if "Metadata/project_settings.config" in names:
                    try:
                        existing = json.loads(zin.read("Metadata/project_settings.config").decode("utf-8"))
                        has_full = existing.get("version") is not None and len(existing) > 80
                    except Exception:
                        has_full = False
                missing_thumbs = [t for t in PLATE1_THUMBNAIL_ENTRIES if t not in names]
                if (not has_full) or missing_thumbs:
                    patched_3mf = run_dir / f"{in_path.stem}_with_proj.3mf"
                    with zipfile.ZipFile(patched_3mf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                        for item in zin.infolist():
                            if item.filename == "Metadata/project_settings.config" and not has_full:
                                continue
                            zout.writestr(item, zin.read(item.filename))
                        if not has_full:
                            zout.writestr(
                                "Metadata/project_settings.config",
                                json.dumps(merged_proj, indent=2, ensure_ascii=False),
                            )
                        for t in missing_thumbs:
                            zout.writestr(t, PLACEHOLDER_PNG_BYTES)
                    in_path = patched_3mf

        export_name = "result.gcode.3mf"
        cmd = [
            str(self.exe_path),
            "--datadir",
            str(datadir),
            "--load-settings",
            mat["load_settings"],
            "--load-filaments",
            mat["load_filaments"],
            "--slice",
            str(plate),
            "--export-3mf",
            export_name,
            "--outputdir",
            str(outdir),
            *(extra_args or []),
            str(in_path),
        ]

        t0 = time.perf_counter()
        timed_out = False
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.exe_path.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            exit_code = proc.returncode
            stdout, stderr = proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = -1
            stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else ""

        wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        out_3mf = outdir / export_name
        settings: dict[str, Any] = {}
        plates: dict[str, ParsedGCode] = {}
        mismatches: list[str] = []

        if out_3mf.is_file():
            try:
                settings, plates = parse_gcode_3mf(out_3mf, track_comment_prefixes=track_comment_prefixes)
                if expected_config:
                    mismatches = verify_effective_config(settings, expected_config)
            except Exception as exc:
                stderr += f"\n[OrcaCliRunner] Failed to parse {out_3mf}: {exc}"
        else:
            out_3mf = None

        if not keep_workdir:
            shutil.rmtree(run_dir, ignore_errors=True)
            run_dir = None

        return CliRunResult(
            exit_code=exit_code,
            wall_ms=wall_ms,
            timed_out=timed_out,
            stdout=stdout,
            stderr=stderr,
            output_3mf=out_3mf,
            settings=settings,
            plates=plates,
            config_mismatches=mismatches,
            run_dir=run_dir,
        )
