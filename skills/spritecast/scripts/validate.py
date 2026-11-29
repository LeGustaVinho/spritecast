"""Validate SpriteCast animation strips and output folders (11 P0 + 3 P1 checks).

Usage examples::

    python validate.py path/to/out                          # auto-detects character.json / creature.json / pixel.json
    python validate.py path/to/out --strict                 # exit code 1 if any blocking P0 issue is found
    python validate.py path/to/out --write                  # write out/qa-report.json
    python validate.py path/to/walk-E.png --frames 8 --type walk --reference E.png
    python validate.py path/to/out --only walk,run --facing east,west --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import qa  # noqa: E402

FACINGS_LONG = (
    "south-east",
    "south-west",
    "north-east",
    "north-west",
    "south",
    "east",
    "north",
    "west",
)
FACING_TO_SHORT = {"north": "N", "east": "E", "south": "S", "west": "W"}
SHORT_TO_FACING = {v: k for k, v in FACING_TO_SHORT.items()}
GRID_BY_FRAMES = {6: (3, 2), 8: (4, 2), 16: (4, 4), 4: (4, 1)}


def _load_rgba_if_transparent(path: Path | None) -> np.ndarray | None:
    """Load an RGBA reference image only if it has a valid transparent background."""
    if path is None or not path.is_file():
        return None
    try:
        with Image.open(path) as im:
            arr = qa.to_rgba_array(im)
    except OSError:
        return None
    if not (arr[:, :, 3] < 16).any() or not (arr[:, :, 3] > 16).any():
        return None
    return arr


def _find_cardinal_references(out_dir: Path, explicit_dir: Path | None = None) -> dict[str, np.ndarray]:
    """Locate cardinal master PNGs (N.png, E.png, S.png, W.png) near a referenceclips output folder."""
    candidates = []
    if explicit_dir is not None:
        candidates.append(explicit_dir)
    candidates.extend([
        out_dir.parent / "references",
        out_dir.parent / "masters",
        out_dir.parent.parent / "references",
        out_dir.parent.parent / "masters",
    ])
    for folder in candidates:
        if not folder.is_dir():
            continue
        found: dict[str, np.ndarray] = {}
        for short, long_name in SHORT_TO_FACING.items():
            ref = _load_rgba_if_transparent(folder / f"{short}.png")
            if ref is not None:
                found[long_name] = ref
                found[short] = ref
        if found:
            return found
    return {}


def _load_sheet_source_cells(sheet_path: Path, n_frames: int, grid: tuple[int, int] | None = None) -> list[np.ndarray] | None:
    """Key a SpriteCast reference sheet and slice its uncropped grid cells for source-clipping checks."""
    if not sheet_path.is_file():
        return None
    cols_rows = grid or GRID_BY_FRAMES.get(n_frames)
    if cols_rows is None or cols_rows[0] * cols_rows[1] != n_frames:
        return None
    try:
        import refpack

        with Image.open(sheet_path) as im:
            keyed = refpack.key(im)
            return qa.extract_grid_cells(keyed, cols_rows[0], cols_rows[1])
    except Exception:  # noqa: BLE001
        return None


def _split_clip_facing(key: str) -> tuple[str, str | None]:
    """Split a clip key like ``walk-south-east`` or ``run-strafe-left-E`` into ``(action, facing)``."""
    low = key.lower()
    for f in FACINGS_LONG:
        if low.endswith("-" + f):
            return key[: -(len(f) + 1)], f
    if len(key) >= 3 and key[-2] == "-" and key[-1].upper() in SHORT_TO_FACING:
        return key[:-2], SHORT_TO_FACING[key[-1].upper()]
    return key, None


def _normalize_facing(name: str) -> str:
    s = name.strip().lower()
    return SHORT_TO_FACING.get(s.upper(), s)


def _match_filters(
    action: str,
    facing: str | None,
    only_actions: set[str] | None,
    only_facings: set[str] | None,
) -> bool:
    if only_actions and action.lower() not in only_actions:
        return False
    if only_facings:
        if facing is None or _normalize_facing(facing) not in only_facings:
            return False
    return True


def _resolve_target_dir(path: Path) -> Path:
    """If ``path`` is a project folder containing ``out/<manifest>.json``, step into ``out/``."""
    if path.is_dir():
        manifests = ("character.json", "creature.json", "pixel.json")
        if any((path / m).is_file() for m in manifests):
            return path
        if (path / "out").is_dir() and any((path / "out" / m).is_file() for m in manifests):
            return path / "out"
    return path


# --------------------------------------------------------------------------- project loaders
def validate_character_dir(
    out_dir: Path,
    *,
    only_actions: set[str] | None = None,
    only_facings: set[str] | None = None,
    references_dir: Path | None = None,
    reference_image: np.ndarray | None = None,
    anchor_mode: qa.AnchorMode = qa.AnchorMode.GROUND_CONTACT,
    motion_profile: qa.MotionProfile | None = None,
    pivot_override: tuple[float, float] | None = None,
    snap: bool = False,
    checks: set[str] | None = None,
    include_single: bool = False,
    include_sources: bool = True,
    source_cells_map: dict[str, list[np.ndarray]] | None = None,
) -> dict[str, qa.QAReport]:
    """Validate every animation strip listed in ``character.json`` (both refpack and charpipe schemas)."""
    out_dir = Path(out_dir)
    meta = json.loads((out_dir / "character.json").read_text(encoding="utf-8"))
    cardinals = _find_cardinal_references(out_dir, references_dir)
    fallback_design = reference_image
    if fallback_design is None:
        for cand in (out_dir / "design.png", out_dir.parent / "design.png"):
            fallback_design = _load_rgba_if_transparent(cand)
            if fallback_design is not None:
                break

    entries: list[dict] = []
    # charpipe.py top-level walk / idle maps
    if isinstance(meta.get("walk"), dict):
        for dr, fname in meta["walk"].items():
            entries.append({
                "key": f"walk-{dr}",
                "action": "walk",
                "facing": dr,
                "file": out_dir / fname,
                "frame": meta["frame"],
                "anchor": meta.get("anchor"),
                "loop": True,
                "frames": None,
                "ref_file": out_dir / meta["idle"][dr] if isinstance(meta.get("idle"), dict) and dr in meta["idle"] else None,
            })
    if include_single and isinstance(meta.get("idle"), dict):
        for dr, fname in meta["idle"].items():
            entries.append({
                "key": f"idle-{dr}",
                "action": "idle",
                "facing": dr,
                "file": out_dir / fname,
                "frame": meta["frame"],
                "anchor": meta.get("anchor"),
                "loop": True,
                "frames": 1,
                "ref_file": None,
            })
    # refpack.py & charpipe.py actions map
    for action, cfg in (meta.get("actions") or {}).items():
        strips = cfg.get("strips") or {}
        for dr, fname in strips.items():
            short = FACING_TO_SHORT.get(dr)
            key = f"{action}-{short}" if (short and Path(fname).stem == f"{action}-{short}") else f"{action}-{dr}"
            ref_file = out_dir / meta["idle"][dr] if isinstance(meta.get("idle"), dict) and dr in meta["idle"] else None
            entries.append({
                "key": key,
                "action": action,
                "facing": dr,
                "file": out_dir / fname,
                "frame": cfg.get("frame") or meta.get("frame"),
                "anchor": cfg.get("anchor") or meta.get("anchor"),
                "loop": bool(cfg.get("loop", True)),
                "frames": cfg.get("frames"),
                "ref_file": ref_file,
            })

    reports: dict[str, qa.QAReport] = {}
    for entry in entries:
        action, facing = entry["action"], entry["facing"]
        if not _match_filters(action, facing, only_actions, only_facings):
            continue
        strip_path: Path = entry["file"]
        if not strip_path.is_file():
            continue
        with Image.open(strip_path) as im:
            frame_size = tuple(entry["frame"]) if entry.get("frame") else None
            frames = qa.slice_strip(im, frame_size=frame_size, frames=entry.get("frames"))
        if len(frames) < 2 and not include_single:
            continue

        ref = reference_image
        if ref is None:
            ref = cardinals.get(facing)
        if ref is None:
            ref = _load_rgba_if_transparent(entry.get("ref_file"))
        if ref is None:
            ref = fallback_design

        src_cells = None
        sheet_sourced = False
        if source_cells_map and entry["key"] in source_cells_map:
            src_cells = source_cells_map[entry["key"]]
            sheet_sourced = True
        elif include_sources:
            short = FACING_TO_SHORT.get(facing)
            if short:
                sheet_p = out_dir.parent / "sheets" / f"{action}-{short}.png"
                src_cells = _load_sheet_source_cells(sheet_p, len(frames))
                sheet_sourced = src_cells is not None

        pivot = pivot_override if pivot_override is not None else (
            tuple(entry["anchor"]) if entry.get("anchor") else None
        )
        spec = qa.ClipSpec(
            name=entry["key"],
            frames=frames,
            animation_type=qa.infer_animation_type(action),
            loop=entry["loop"],
            pivot=pivot,
            anchor_mode=anchor_mode,
            motion_profile=motion_profile,
            snap=snap,
            reference=ref,
            source_cells=src_cells,
            sheet_sourced=sheet_sourced,
            checks=checks,
        )
        reports[entry["key"]] = qa.analyze(spec)
    return reports


def validate_creature_dir(
    out_dir: Path,
    *,
    only_actions: set[str] | None = None,
    only_facings: set[str] | None = None,
    reference_image: np.ndarray | None = None,
    anchor_mode: qa.AnchorMode = qa.AnchorMode.GROUND_CONTACT,
    motion_profile: qa.MotionProfile | None = None,
    pivot_override: tuple[float, float] | None = None,
    snap: bool | None = None,
    checks: set[str] | None = None,
    source_cells_map: dict[str, list[np.ndarray]] | None = None,
) -> dict[str, qa.QAReport]:
    """Validate every strip listed in ``creature.json``."""
    out_dir = Path(out_dir)
    meta = json.loads((out_dir / "creature.json").read_text(encoding="utf-8"))
    reports: dict[str, qa.QAReport] = {}
    for key, entry in meta.items():
        if not isinstance(entry, dict) or "cell" not in entry:
            continue
        action, facing = _split_clip_facing(key)
        if not _match_filters(action, facing, only_actions, only_facings):
            continue
        strip_path = out_dir / f"{key}.png"
        if not strip_path.is_file():
            continue
        cw, ch = entry["cell"]
        n = entry.get("n")
        with Image.open(strip_path) as im:
            frames = qa.slice_strip(im, frame_size=(cw, ch), frames=n)
        if len(frames) < 2:
            continue

        if pivot_override is not None:
            pivot = pivot_override
        elif "anchor" in entry:
            pivot = (float(entry["anchor"][0]) / max(cw, 1), float(entry["anchor"][1]) / max(ch, 1))
        elif entry.get("align") == "bottom":
            pivot = (0.5, float(ch - 2) / max(ch, 1))
        else:
            pivot = None

        anim_type = qa.infer_animation_type(action)
        loop = anim_type in qa.CYCLIC
        is_snap = bool(entry.get("pixel")) if snap is None else snap
        ref = reference_image
        if ref is None:
            cand_refs = ([out_dir / f"stand-{facing}.png"] if facing else []) + [out_dir / "stand.png"]
            for p in cand_refs:
                ref = _load_rgba_if_transparent(p)
                if ref is not None:
                    break

        src_cells = (source_cells_map or {}).get(key)
        spec = qa.ClipSpec(
            name=key,
            frames=frames,
            animation_type=anim_type,
            loop=loop,
            pivot=pivot,
            anchor_mode=anchor_mode,
            motion_profile=motion_profile,
            snap=is_snap,
            reference=ref,
            source_cells=src_cells,
            sheet_sourced=src_cells is not None,
            checks=checks,
        )
        reports[key] = qa.analyze(spec)
    return reports


def validate_pixel_dir(
    out_dir: Path,
    *,
    only_actions: set[str] | None = None,
    only_facings: set[str] | None = None,
    reference_image: np.ndarray | None = None,
    anchor_mode: qa.AnchorMode = qa.AnchorMode.GROUND_CONTACT,
    motion_profile: qa.MotionProfile | None = None,
    pivot_override: tuple[float, float] | None = None,
    pivot_map: dict[str, tuple[float, float]] | None = None,
    checks: set[str] | None = None,
    loop_map: dict[str, bool] | None = None,
    source_cells_map: dict[str, list[np.ndarray]] | None = None,
) -> dict[str, qa.QAReport]:
    """Validate every pixel-art strip listed in ``pixel.json``."""
    out_dir = Path(out_dir)
    meta = json.loads((out_dir / "pixel.json").read_text(encoding="utf-8"))
    fw, fh = meta["frame"]
    default_pivot = pivot_override
    if default_pivot is None and isinstance(meta.get("anchor"), (list, tuple)) and len(meta["anchor"]) == 2:
        default_pivot = (float(meta["anchor"][0]), float(meta["anchor"][1]))

    reports: dict[str, qa.QAReport] = {}
    for key, n_frames in (meta.get("animations") or {}).items():
        action, facing = _split_clip_facing(key)
        if not _match_filters(action, facing, only_actions, only_facings):
            continue
        strip_path = out_dir / f"{key}.png"
        if not strip_path.is_file():
            continue
        with Image.open(strip_path) as im:
            frames = qa.slice_strip(im, frame_size=(fw, fh), frames=n_frames)
        if len(frames) < 2:
            continue
        anim_type = qa.infer_animation_type(action)
        loop = loop_map[action] if (loop_map and action in loop_map) else (anim_type in qa.CYCLIC)
        ref = reference_image
        if ref is None and facing:
            ref = _load_rgba_if_transparent(out_dir / f"idle-{facing}.png")
        src_cells = (source_cells_map or {}).get(key)
        clip_pivot = pivot_override if pivot_override is not None else ((pivot_map or {}).get(key) or default_pivot)
        spec = qa.ClipSpec(
            name=key,
            frames=frames,
            animation_type=anim_type,
            loop=loop,
            pivot=clip_pivot,
            anchor_mode=anchor_mode,
            motion_profile=motion_profile,
            snap=True,
            reference=ref,
            source_cells=src_cells,
            sheet_sourced=src_cells is not None,
            checks=checks,
        )
        reports[key] = qa.analyze(spec)
    return reports


def validate_strip_file(
    strip_path: Path,
    *,
    frames_count: int | None = None,
    frame_size: tuple[int, int] | None = None,
    animation_type: qa.AnimationType | None = None,
    loop: bool | None = None,
    pivot: tuple[float, float] | None = None,
    frame_pivots: list[tuple[float, float] | None] | None = None,
    anchor_mode: qa.AnchorMode = qa.AnchorMode.GROUND_CONTACT,
    motion_profile: qa.MotionProfile | None = None,
    snap: bool = False,
    reference_path: Path | None = None,
    source_sheet: Path | None = None,
    source_grid: tuple[int, int] | None = None,
    frame_scales: list[float] | None = None,
    checks: set[str] | None = None,
) -> dict[str, qa.QAReport]:
    """Validate a single horizontal strip PNG file."""
    strip_path = Path(strip_path)
    with Image.open(strip_path) as im:
        frames = qa.slice_strip(im, frame_size=frame_size, frames=frames_count)
    action, _facing = _split_clip_facing(strip_path.stem)
    anim_type = animation_type or qa.infer_animation_type(action)
    is_loop = (anim_type in qa.CYCLIC) if loop is None else loop
    ref = _load_rgba_if_transparent(reference_path) if reference_path else None
    src_cells = _load_sheet_source_cells(source_sheet, len(frames), source_grid) if source_sheet else None
    spec = qa.ClipSpec(
        name=strip_path.stem,
        frames=frames,
        animation_type=anim_type,
        loop=is_loop,
        pivot=pivot,
        frame_pivots=frame_pivots,
        anchor_mode=anchor_mode,
        motion_profile=motion_profile,
        snap=snap,
        reference=ref,
        source_cells=src_cells,
        frame_scales=frame_scales,
        sheet_sourced=src_cells is not None,
        checks=checks,
    )
    return {strip_path.stem: qa.analyze(spec)}


# --------------------------------------------------------------------------- CLI helpers
def _parse_pair(text: str, cast=float) -> tuple:
    sep = "x" if "x" in text.lower() and "," not in text else ","
    parts = [p.strip() for p in text.lower().split(sep)]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"Expected two values (e.g. 0.5,0.9 or 256x256), got '{text}'")
    return cast(parts[0]), cast(parts[1])


def _parse_csv(values: Iterable[str] | None) -> set[str] | None:
    if not values:
        return None
    out: set[str] = set()
    for v in values:
        for part in v.split(","):
            s = part.strip().lower()
            if s:
                out.add(s)
    return out or None


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Run SpriteForge-derived deterministic QA validations (11 P0 + 3 P1) on SpriteCast animations.",
    )
    ap.add_argument("target", type=Path, help="Strip PNG or output directory (character.json, creature.json, pixel.json)")
    ap.add_argument("--frames", type=int, help="Single strip: number of frames")
    ap.add_argument("--frame-size", help="Single strip: frame dimensions WIDTHxHEIGHT")
    ap.add_argument("--type", choices=[t.value for t in qa.AnimationType], help="Override animation type")
    ap.add_argument("--loop", dest="loop", action="store_true", default=None, help="Treat animation as looping")
    ap.add_argument("--no-loop", dest="loop", action="store_false", help="Treat animation as non-looping")
    ap.add_argument("--pivot", help="Normalized pivot X,Y (0..1, e.g. 0.5,0.85)")
    ap.add_argument("--anchor-mode", choices=[m.value for m in qa.AnchorMode], default=qa.AnchorMode.GROUND_CONTACT.value)
    ap.add_argument("--motion-profile", choices=[p.value for p in qa.MotionProfile], help="Override motion profile")
    ap.add_argument("--snap", action="store_true", help="Enable pixel-art integer-snap tolerances")
    ap.add_argument("--reference", type=Path, help="Master reference PNG (RGBA) for identity checks")
    ap.add_argument("--references", type=Path, help="Directory with cardinal master PNGs (N.png, E.png, S.png, W.png)")
    ap.add_argument("--source-sheet", type=Path, help="Single strip: source sheet PNG for cell-clipping check")
    ap.add_argument("--grid", help="Single strip: source sheet grid COLSxROWS (e.g. 4x2)")
    ap.add_argument("--scales", help="Single strip: comma-separated scale factors applied per frame (e.g. 1.0,0.8,...)")
    ap.add_argument("--only", action="append", help="Filter by action name (comma-separated or repeatable)")
    ap.add_argument("--facing", action="append", help="Filter by facing (comma-separated or repeatable)")
    ap.add_argument("--checks", action="append", help="Subset of check codes to run (comma-separated)")
    ap.add_argument("--include-single", action="store_true", help="Also check 1-frame static strips (clipping/empty)")
    ap.add_argument("--no-sources", action="store_true", help="Skip auto-loading source sheets for cell-clipping checks")
    ap.add_argument("--json", dest="as_json", action="store_true", help="Print full JSON report to stdout")
    ap.add_argument("--out", type=Path, help="Write JSON report to this path")
    ap.add_argument("--write", action="store_true", help="Write qa-report.json inside the target output directory")
    ap.add_argument("--strict", action="store_true", help="Exit with code 1 if any clip has blocking P0 issues")
    ap.add_argument("--verbose", "-v", action="store_true", help="Show full issue details for every clip")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    target = _resolve_target_dir(args.target)
    if not target.exists():
        ap.error(f"Target not found: {args.target}")

    pivot = _parse_pair(args.pivot, float) if args.pivot else None
    anchor_mode = qa.AnchorMode(args.anchor_mode)
    motion_profile = qa.MotionProfile(args.motion_profile) if args.motion_profile else None
    only_actions = _parse_csv(args.only)
    raw_facings = _parse_csv(args.facing)
    only_facings = {_normalize_facing(f) for f in raw_facings} if raw_facings else None
    checks = _parse_csv(args.checks)
    if checks:
        unknown = checks - set(qa.CATALOG)
        if unknown:
            ap.error(f"Unknown check code(s): {', '.join(sorted(unknown))}. Valid: {', '.join(sorted(qa.CATALOG))}")

    ref_img = _load_rgba_if_transparent(args.reference) if args.reference else None

    if target.is_file():
        frame_size = _parse_pair(args.frame_size, int) if args.frame_size else None
        source_grid = _parse_pair(args.grid, int) if args.grid else None
        frame_scales = [float(x) for x in args.scales.split(",")] if args.scales else None
        anim_type = qa.AnimationType(args.type) if args.type else None
        reports = validate_strip_file(
            target,
            frames_count=args.frames,
            frame_size=frame_size,
            animation_type=anim_type,
            loop=args.loop,
            pivot=pivot,
            anchor_mode=anchor_mode,
            motion_profile=motion_profile,
            snap=args.snap,
            reference_path=args.reference,
            source_sheet=args.source_sheet,
            source_grid=source_grid,
            frame_scales=frame_scales,
            checks=checks,
        )
    elif (target / "character.json").is_file():
        reports = validate_character_dir(
            target,
            only_actions=only_actions,
            only_facings=only_facings,
            references_dir=args.references,
            reference_image=ref_img,
            anchor_mode=anchor_mode,
            motion_profile=motion_profile,
            pivot_override=pivot,
            snap=args.snap,
            checks=checks,
            include_single=args.include_single,
            include_sources=not args.no_sources,
        )
    elif (target / "creature.json").is_file():
        reports = validate_creature_dir(
            target,
            only_actions=only_actions,
            only_facings=only_facings,
            reference_image=ref_img,
            anchor_mode=anchor_mode,
            motion_profile=motion_profile,
            pivot_override=pivot,
            snap=True if args.snap else None,
            checks=checks,
        )
    elif (target / "pixel.json").is_file():
        reports = validate_pixel_dir(
            target,
            only_actions=only_actions,
            only_facings=only_facings,
            reference_image=ref_img,
            anchor_mode=anchor_mode,
            motion_profile=motion_profile,
            pivot_override=pivot,
            checks=checks,
        )
    else:
        ap.error(
            f"{target} does not contain character.json, creature.json or pixel.json "
            "(pass a strip PNG or a SpriteCast output folder)."
        )

    out_path = args.out or (target / "qa-report.json" if args.write and target.is_dir() else None)
    bundle = qa.save_qa_report(out_path, reports, merge=False) if out_path else qa.build_bundle(reports)

    if args.as_json:
        print(json.dumps(bundle, indent=2, default=float))
    else:
        if not reports:
            print("QA: no matching animation clips found.")
        else:
            for rep in reports.values():
                if args.verbose or len(reports) == 1 or rep.issues:
                    print(qa.format_report(rep))
                else:
                    print(qa.format_clip_line(rep))
            if len(reports) > 1 or out_path:
                print(qa.format_summary(reports, out_path))

    has_blockers = any(r.has_blockers() for r in reports.values())
    return 1 if (args.strict and has_blockers) else 0


if __name__ == "__main__":
    raise SystemExit(main())
