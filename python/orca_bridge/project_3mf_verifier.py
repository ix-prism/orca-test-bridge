"""
White-box .3mf project archive inspector and conversion fidelity verifier.

Designed for verifying Snapmaker U1 3MF conversion outputs exported via
`POST /project/export_3mf(with_gcode=False)`:
  - ZIP/XML structural integrity & vendor header inspection.
  - Object/part/instance hierarchy & naming fidelity (ensuring meshes are never merged).
  - Vertex count, triangle topology, per-triangle MMU `paint_color`, linear 3x3 rotation/scale,
    and Z height preservation (allowing only build-item XY translation adjustments).
  - 221-key process whitelist diff & outside-whitelist zero-pollution verification
    across `modified` / `system` / `full` conversion modes.
  - Read-only source immutability & save -> reload -> save round-trip idempotency checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable
import xml.etree.ElementTree as ET
import zipfile


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class MeshSnapshot:
    object_id: str
    vertex_count: int
    triangle_count: int
    vertex_digest: str
    triangle_digest: str
    painted_triangle_count: int
    paint_digest: str
    bbox_min: tuple[float, float, float] | None = None
    bbox_max: tuple[float, float, float] | None = None


@dataclass
class BuildItemSnapshot:
    object_id: str
    printable: bool
    transform_12: tuple[float, ...]
    linear_3x3: tuple[float, ...]
    translation_xyz: tuple[float, float, float]


@dataclass
class PlateSnapshot:
    plater_id: int
    name: str
    locked: bool
    instances: list[tuple[str, int]] = field(default_factory=list)  # (object_id, instance_id)


@dataclass
class ObjectHierarchySnapshot:
    object_id: str
    name: str
    extruder: str
    part_ids: list[str]
    part_names: list[str]
    part_subtypes: list[str]


@dataclass
class ThreeMfSnapshot:
    path: Path
    sha256: str
    mtime_ns: int
    zip_entries: list[str]
    model_metadata: dict[str, str]
    meshes: dict[str, MeshSnapshot]
    containers: dict[str, list[str]]  # container_id -> [component object_ids]
    build_items: list[BuildItemSnapshot]
    objects_hierarchy: list[ObjectHierarchySnapshot]
    plates: list[PlateSnapshot]
    project_settings: dict[str, Any] | None


def inspect_3mf(path: str | Path) -> ThreeMfSnapshot:
    """Parse a .3mf archive into a structured white-box snapshot for semantic assertions."""
    p = Path(path)
    st = p.stat()
    sha = _sha256_file(p)

    with zipfile.ZipFile(p, "r") as zf:
        names = sorted(zf.namelist())

        # 1. Parse 3D/3dmodel.model (plus any external 3D/Objects/*.model if split by OrcaSlicer)
        if "3D/3dmodel.model" not in names:
            raise ValueError(f"Missing 3D/3dmodel.model in {p}")
        root_xml = ET.fromstring(zf.read("3D/3dmodel.model"))

        model_metadata: dict[str, str] = {}
        meshes: dict[str, MeshSnapshot] = {}
        containers: dict[str, list[str]] = {}
        build_items: list[BuildItemSnapshot] = []

        def _parse_mesh_object(obj_el: ET.Element, oid: str) -> None:
            mesh_el = next((c for c in obj_el if _strip_ns(c.tag) == "mesh"), None)
            if mesh_el is None:
                return
            verts_el = next((c for c in mesh_el if _strip_ns(c.tag) == "vertices"), None)
            tris_el = next((c for c in mesh_el if _strip_ns(c.tag) == "triangles"), None)

            vh = hashlib.sha256()
            th = hashlib.sha256()
            ph = hashlib.sha256()
            v_count = 0
            t_count = 0
            p_count = 0
            bmin = [math.inf, math.inf, math.inf]
            bmax = [-math.inf, -math.inf, -math.inf]

            if verts_el is not None:
                for v in verts_el:
                    if _strip_ns(v.tag) != "vertex":
                        continue
                    x = float(v.attrib["x"])
                    y = float(v.attrib["y"])
                    z = float(v.attrib["z"])
                    v_count += 1
                    bmin[0] = min(bmin[0], x); bmin[1] = min(bmin[1], y); bmin[2] = min(bmin[2], z)
                    bmax[0] = max(bmax[0], x); bmax[1] = max(bmax[1], y); bmax[2] = max(bmax[2], z)
                    vh.update(f"{x:.4f},{y:.4f},{z:.4f};".encode("ascii"))

            if tris_el is not None:
                for idx, t in enumerate(tris_el):
                    if _strip_ns(t.tag) != "triangle":
                        continue
                    v1, v2, v3 = int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"])
                    t_count += 1
                    th.update(f"{v1},{v2},{v3};".encode("ascii"))
                    pc = t.attrib.get("paint_color", "")
                    if pc:
                        p_count += 1
                        ph.update(f"{idx}:{pc};".encode("ascii"))

            meshes[oid] = MeshSnapshot(
                object_id=oid,
                vertex_count=v_count,
                triangle_count=t_count,
                vertex_digest=vh.hexdigest()[:16],
                triangle_digest=th.hexdigest()[:16],
                painted_triangle_count=p_count,
                paint_digest=ph.hexdigest()[:16] if p_count else "",
                bbox_min=(bmin[0], bmin[1], bmin[2]) if v_count else None,
                bbox_max=(bmax[0], bmax[1], bmax[2]) if v_count else None,
            )

        for child in root_xml:
            tag = _strip_ns(child.tag)
            if tag == "metadata":
                mname = child.attrib.get("name", "")
                if mname:
                    model_metadata[mname] = (child.text or "").strip()
            elif tag == "resources":
                for obj_el in child:
                    if _strip_ns(obj_el.tag) != "object":
                        continue
                    oid = obj_el.attrib.get("id", "")
                    comps_el = next((c for c in obj_el if _strip_ns(c.tag) == "components"), None)
                    if comps_el is not None:
                        cids: list[str] = []
                        for comp in comps_el:
                            if _strip_ns(comp.tag) != "component":
                                continue
                            c_oid = comp.attrib.get("objectid", "")
                            c_path = ""
                            for ak, av in comp.attrib.items():
                                if _strip_ns(ak) == "path":
                                    c_path = av.lstrip("/")
                            key_ref = f"{c_path}#{c_oid}" if c_path else c_oid
                            cids.append(key_ref)
                        containers[oid] = cids
                    else:
                        _parse_mesh_object(obj_el, oid)
            elif tag == "build":
                for item in child:
                    if _strip_ns(item.tag) != "item":
                        continue
                    oid = item.attrib.get("objectid", "")
                    pr = item.attrib.get("printable", "1") != "0"
                    tf_raw = item.attrib.get("transform", "1 0 0 0 1 0 0 0 1 0 0 0")
                    tf = tuple(float(x) for x in tf_raw.split())
                    if len(tf) != 12:
                        tf = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
                    build_items.append(
                        BuildItemSnapshot(
                            object_id=oid,
                            printable=pr,
                            transform_12=tf,
                            linear_3x3=tf[:9],
                            translation_xyz=(tf[9], tf[10], tf[11]),
                        )
                    )

        # Also parse external 3D/Objects/*.model files (OrcaSlicer export writes meshes into 3D/Objects/object_N.model)
        for zname in names:
            if zname.startswith("3D/Objects/") and zname.endswith(".model"):
                ext_root = ET.fromstring(zf.read(zname))
                for res in ext_root:
                    if _strip_ns(res.tag) != "resources":
                        continue
                    for obj_el in res:
                        if _strip_ns(obj_el.tag) == "object":
                            oid = obj_el.attrib.get("id", "")
                            _parse_mesh_object(obj_el, f"{zname}#{oid}")

        # 2. Parse Metadata/model_settings.config
        objects_hierarchy: list[ObjectHierarchySnapshot] = []
        plates: list[PlateSnapshot] = []
        if "Metadata/model_settings.config" in names:
            ms_root = ET.fromstring(zf.read("Metadata/model_settings.config"))
            for child in ms_root:
                tag = _strip_ns(child.tag)
                if tag == "object":
                    oid = child.attrib.get("id", "")
                    oname = ""
                    oext = ""
                    p_ids: list[str] = []
                    p_names: list[str] = []
                    p_subs: list[str] = []
                    for sub in child:
                        stag = _strip_ns(sub.tag)
                        if stag == "metadata":
                            k = sub.attrib.get("key", "")
                            v = sub.attrib.get("value", "")
                            if k == "name":
                                oname = v
                            elif k == "extruder":
                                oext = v
                        elif stag == "part":
                            p_ids.append(sub.attrib.get("id", ""))
                            p_subs.append(sub.attrib.get("subtype", ""))
                            pname = ""
                            for pm in sub:
                                if _strip_ns(pm.tag) == "metadata" and pm.attrib.get("key") == "name":
                                    pname = pm.attrib.get("value", "")
                            p_names.append(pname)
                    objects_hierarchy.append(
                        ObjectHierarchySnapshot(
                            object_id=oid,
                            name=oname,
                            extruder=oext,
                            part_ids=p_ids,
                            part_names=p_names,
                            part_subtypes=p_subs,
                        )
                    )
                elif tag == "plate":
                    pid = 0
                    pname = ""
                    locked = False
                    inst_list: list[tuple[str, int]] = []
                    for sub in child:
                        stag = _strip_ns(sub.tag)
                        if stag == "metadata":
                            k = sub.attrib.get("key", "")
                            v = sub.attrib.get("value", "")
                            if k == "plater_id":
                                pid = int(v)
                            elif k == "plater_name":
                                pname = v
                            elif k == "locked":
                                locked = v.strip().lower() in ("true", "1")
                        elif stag == "model_instance":
                            mi_oid = ""
                            mi_iid = 0
                            for mm in sub:
                                if _strip_ns(mm.tag) == "metadata":
                                    mk = mm.attrib.get("key", "")
                                    mv = mm.attrib.get("value", "")
                                    if mk == "object_id":
                                        mi_oid = mv
                                    elif mk == "instance_id":
                                        mi_iid = int(mv)
                            inst_list.append((mi_oid, mi_iid))
                    plates.append(PlateSnapshot(plater_id=pid, name=pname, locked=locked, instances=inst_list))

        # 3. Parse Metadata/project_settings.config
        project_settings: dict[str, Any] | None = None
        if "Metadata/project_settings.config" in names:
            project_settings = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))

    return ThreeMfSnapshot(
        path=p,
        sha256=sha,
        mtime_ns=st.st_mtime_ns,
        zip_entries=names,
        model_metadata=model_metadata,
        meshes=meshes,
        containers=containers,
        build_items=build_items,
        objects_hierarchy=objects_hierarchy,
        plates=plates,
        project_settings=project_settings,
    )


def _norm_val(v: Any) -> Any:
    if isinstance(v, list):
        return [_norm_val(x) for x in v]
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return f"{float(v):.6g}"
    if isinstance(v, str):
        s = v.strip()
        try:
            f = float(s)
            if math.isfinite(f):
                return f"{f:.6g}"
        except ValueError:
            pass
        # Normalize incidental whitespace around comma/semicolon list separators
        # (e.g. '48x48/PNG,300x300/PNG' vs '48x48/PNG, 300x300/PNG' on roundtrip).
        if "," in s or ";" in s:
            if ";" in s and "," not in s:
                s = ";".join(part.strip() for part in s.split(";"))
            elif "," in s and ";" not in s:
                s = ",".join(part.strip() for part in s.split(","))
            else:
                s = ";".join(
                    ",".join(tok.strip() for tok in row.split(","))
                    for row in s.split(";")
                )
        return s
    return v


def verify_structure_and_mesh_fidelity(
    src: ThreeMfSnapshot,
    dst: ThreeMfSnapshot,
    *,
    allow_xy_shift: bool = True,
    tol: float = 1e-3,
    check_paint: bool = True,
    check_plates: bool = True,
) -> dict[str, Any]:
    """
    Compare source & converted/exported 3MF snapshots for hierarchy, mesh, painting, transform, and plate fidelity.
    Returns `{"ok": bool, "errors": [...], "xy_shifts": [...]}`.
    """
    errors: list[str] = []
    xy_shifts: list[dict[str, Any]] = []

    # 1. Object hierarchy & naming (no silent mesh merging or reordering)
    if len(src.objects_hierarchy) != len(dst.objects_hierarchy):
        errors.append(
            f"object_count mismatch: src={len(src.objects_hierarchy)} dst={len(dst.objects_hierarchy)}"
        )
    else:
        for i, (so, do) in enumerate(zip(src.objects_hierarchy, dst.objects_hierarchy)):
            if so.name != do.name:
                errors.append(f"object[{i}] name mismatch: src={so.name!r} dst={do.name!r}")
            if len(so.part_names) != len(do.part_names):
                errors.append(
                    f"object[{i}] ({so.name}) part_count mismatch (possible mesh merge): "
                    f"src={len(so.part_names)} dst={len(do.part_names)}"
                )
            elif so.part_names != do.part_names:
                errors.append(f"object[{i}] part_names mismatch: src={so.part_names} dst={do.part_names}")

    # 2. Per-mesh vertex/triangle/painting fidelity (ordered by container->component order)
    def _ordered_meshes(snap: ThreeMfSnapshot) -> list[MeshSnapshot]:
        out: list[MeshSnapshot] = []
        for oh in snap.objects_hierarchy:
            c_refs = snap.containers.get(oh.object_id, [])
            if c_refs:
                for ref in c_refs:
                    if ref in snap.meshes:
                        out.append(snap.meshes[ref])
            elif oh.object_id in snap.meshes:
                out.append(snap.meshes[oh.object_id])
        if not out:
            out = [snap.meshes[k] for k in sorted(snap.meshes)]
        return out

    src_meshes = _ordered_meshes(src)
    dst_meshes = _ordered_meshes(dst)
    if len(src_meshes) != len(dst_meshes):
        errors.append(f"mesh_count mismatch: src={len(src_meshes)} dst={len(dst_meshes)}")
    else:
        for i, (sm, dm) in enumerate(zip(src_meshes, dst_meshes)):
            if sm.vertex_count != dm.vertex_count:
                errors.append(f"mesh[{i}] vertex_count mismatch: src={sm.vertex_count} dst={dm.vertex_count}")
            if sm.triangle_count != dm.triangle_count:
                errors.append(f"mesh[{i}] triangle_count mismatch: src={sm.triangle_count} dst={dm.triangle_count}")
            if sm.vertex_digest != dm.vertex_digest:
                errors.append(
                    f"mesh[{i}] vertex coordinates mutated (layout must not rewrite mesh vertices): "
                    f"src={sm.vertex_digest} dst={dm.vertex_digest}"
                )
            if sm.triangle_digest != dm.triangle_digest:
                errors.append(f"mesh[{i}] triangle topology mutated: src={sm.triangle_digest} dst={dm.triangle_digest}")
            if check_paint:
                if sm.painted_triangle_count != dm.painted_triangle_count:
                    errors.append(
                        f"mesh[{i}] painted_triangle_count mismatch: "
                        f"src={sm.painted_triangle_count} dst={dm.painted_triangle_count}"
                    )
                elif sm.paint_digest != dm.paint_digest:
                    errors.append(f"mesh[{i}] paint_color digest mismatch: src={sm.paint_digest} dst={dm.paint_digest}")

    # 3. Build item transforms: linear 3x3 (rotation/scale) and Z height must be preserved; XY may shift
    if len(src.build_items) != len(dst.build_items):
        errors.append(f"build_item count mismatch: src={len(src.build_items)} dst={len(dst.build_items)}")
    else:
        for i, (sb, db) in enumerate(zip(src.build_items, dst.build_items)):
            for j in range(9):
                if abs(sb.linear_3x3[j] - db.linear_3x3[j]) > tol:
                    errors.append(
                        f"build_item[{i}] linear_3x3[{j}] changed: src={sb.linear_3x3[j]} dst={db.linear_3x3[j]}"
                    )
                    break
            dz = db.translation_xyz[2] - sb.translation_xyz[2]
            if abs(dz) > tol:
                errors.append(
                    f"build_item[{i}] Z height changed: src={sb.translation_xyz[2]} dst={db.translation_xyz[2]}"
                )
            dx = db.translation_xyz[0] - sb.translation_xyz[0]
            dy = db.translation_xyz[1] - sb.translation_xyz[1]
            xy_shifts.append({"item_index": i, "dx": round(dx, 4), "dy": round(dy, 4)})
            if not allow_xy_shift and (abs(dx) > tol or abs(dy) > tol):
                errors.append(f"build_item[{i}] unexpected XY shift: dx={dx:.4f}, dy={dy:.4f}")

    # 4. Plates: count, order, names, lock state
    if check_plates:
        if len(src.plates) != len(dst.plates):
            errors.append(f"plate_count mismatch: src={len(src.plates)} dst={len(dst.plates)}")
        else:
            for i, (sp, dp) in enumerate(zip(src.plates, dst.plates)):
                if sp.name != dp.name:
                    errors.append(f"plate[{i}] name mismatch: src={sp.name!r} dst={dp.name!r}")
                if sp.locked != dp.locked:
                    errors.append(f"plate[{i}] locked mismatch: src={sp.locked} dst={dp.locked}")
                if len(sp.instances) != len(dp.instances):
                    errors.append(
                        f"plate[{i}] instance_count mismatch: src={len(sp.instances)} dst={len(dp.instances)}"
                    )

    return {"ok": len(errors) == 0, "errors": errors, "xy_shifts": xy_shifts}


def diff_process_whitelist(
    src_cfg: dict[str, Any],
    dst_cfg: dict[str, Any],
    *,
    whitelist: Iterable[str],
    baseline_cfg: dict[str, Any] | None = None,
    mode: str = "full",  # "full" | "modified" | "system"
    alias_map: dict[str, str] | None = None,
    protected_outside_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """
    White-box 221-key process whitelist diff & outside-whitelist zero-pollution checker.

    - `alias_map`: maps vendor alias key -> canonical U1 key (canonical key wins on conflict).
    - `mode="full"`: every key present in `src_cfg` (or via alias) & in `whitelist` must equal `dst_cfg[key]`.
    - `mode="modified"`: only keys in `whitelist` whose source value differs from `baseline_cfg` migrate;
      unchanged keys remain at `baseline_cfg`.
    - `mode="system"`: every key in `whitelist` must match `baseline_cfg` (U1 system preset), not `src_cfg`.
    - Keys in `protected_outside_keys` (or any non-whitelist key present in both `src_cfg` and `baseline_cfg`)
      must NOT be overwritten by `src_cfg` values when `src_cfg[k] != baseline_cfg[k]`.
    """
    wl = set(whitelist)
    aliases = alias_map or {}
    base = baseline_cfg or {}

    # Resolve canonical source values with canonical-over-alias precedence (#31)
    resolved_src: dict[str, Any] = {}
    for ak, ck in aliases.items():
        if ak in src_cfg and ck in wl:
            resolved_src[ck] = src_cfg[ak]
    for k, v in src_cfg.items():
        if k in wl:
            resolved_src[k] = v  # canonical overrides alias

    mismatches: list[dict[str, Any]] = []
    migrated_keys: list[str] = []
    missing_keys: list[str] = []

    for k in sorted(wl):
        if mode == "system":
            if k in base:
                if k not in dst_cfg:
                    missing_keys.append(k)
                elif _norm_val(dst_cfg[k]) != _norm_val(base[k]):
                    mismatches.append({"key": k, "expected": base[k], "actual": dst_cfg[k], "reason": "system_mode_drift"})
            continue

        if k not in resolved_src:
            continue

        src_val = resolved_src[k]
        base_has = k in base
        src_differs_from_base = (not base_has) or (_norm_val(src_val) != _norm_val(base[k]))

        if mode == "modified" and not src_differs_from_base:
            if k in dst_cfg and base_has and _norm_val(dst_cfg[k]) != _norm_val(base[k]):
                mismatches.append({"key": k, "expected": base[k], "actual": dst_cfg[k], "reason": "unmodified_key_changed"})
            continue

        # Key should have migrated
        if k not in dst_cfg:
            missing_keys.append(k)
            continue
        if _norm_val(dst_cfg[k]) != _norm_val(src_val):
            mismatches.append({"key": k, "expected": src_val, "actual": dst_cfg[k], "reason": "value_mismatch"})
        else:
            migrated_keys.append(k)

    # Check outside-whitelist zero-pollution
    leaked_outside: list[dict[str, Any]] = []
    outside_candidates = set(protected_outside_keys) if protected_outside_keys is not None else (set(src_cfg.keys()) - wl - set(aliases.keys()))
    for k in sorted(outside_candidates):
        if k in wl:
            continue
        if k not in src_cfg or k not in dst_cfg:
            continue
        if k in base:
            if _norm_val(src_cfg[k]) != _norm_val(base[k]) and _norm_val(dst_cfg[k]) == _norm_val(src_cfg[k]):
                leaked_outside.append({"key": k, "src": src_cfg[k], "baseline": base[k], "actual": dst_cfg[k]})
        else:
            # Key did not exist in baseline at all, yet appeared verbatim from src
            if _norm_val(dst_cfg[k]) == _norm_val(src_cfg[k]):
                leaked_outside.append({"key": k, "src": src_cfg[k], "baseline": None, "actual": dst_cfg[k]})

    ok = not mismatches and not missing_keys and not leaked_outside
    return {
        "ok": ok,
        "mode": mode,
        "migrated_count": len(migrated_keys),
        "migrated_keys": migrated_keys,
        "mismatches": mismatches,
        "missing_keys": missing_keys,
        "leaked_outside_whitelist": leaked_outside,
    }


def verify_source_untouched(src_path: str | Path, before_sha256: str, before_mtime_ns: int | None = None) -> dict[str, Any]:
    """Assert that a read-only source .3mf was never overwritten or touched during conversion (#44)."""
    p = Path(src_path)
    st = p.stat()
    after_sha = _sha256_file(p)
    errors: list[str] = []
    if after_sha != before_sha256:
        errors.append(f"source sha256 mutated: before={before_sha256} after={after_sha}")
    if before_mtime_ns is not None and st.st_mtime_ns != before_mtime_ns:
        errors.append(f"source mtime_ns mutated: before={before_mtime_ns} after={st.st_mtime_ns}")
    return {"ok": len(errors) == 0, "errors": errors, "sha256": after_sha}


def verify_roundtrip_idempotency(
    first: ThreeMfSnapshot,
    second: ThreeMfSnapshot,
    *,
    ignore_project_keys: Iterable[str] = ("version", "from", "timestamp"),
) -> dict[str, Any]:
    """Verify save -> reload -> save produces semantically identical structure, meshes, plates, and settings (#44)."""
    struct_res = verify_structure_and_mesh_fidelity(first, second, allow_xy_shift=False, check_paint=True, check_plates=True)
    errors = list(struct_res["errors"])

    ignore = set(ignore_project_keys)
    cfg1 = first.project_settings or {}
    cfg2 = second.project_settings or {}
    all_keys = sorted((set(cfg1.keys()) | set(cfg2.keys())) - ignore)
    cfg_diffs: list[dict[str, Any]] = []
    for k in all_keys:
        v1 = cfg1.get(k)
        v2 = cfg2.get(k)
        if _norm_val(v1) != _norm_val(v2):
            cfg_diffs.append({"key": k, "first": v1, "second": v2})
            errors.append(f"project_settings[{k!r}] drifted on roundtrip: {v1!r} -> {v2!r}")

    return {"ok": len(errors) == 0, "errors": errors, "config_diffs": cfg_diffs}
