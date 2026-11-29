"""Automated tests for SpriteCast's 14 deterministic animation QA validations (11 P0 + 3 P1)."""

from __future__ import annotations

import io
import json
import math
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "spritecast" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import qa  # noqa: E402
import refpack  # noqa: E402
import validate  # noqa: E402


# --------------------------------------------------------------------------- procedural sprite generator (Pillow)
@dataclass
class CharColors:
    outline: tuple[int, int, int] = (24, 24, 32)
    skin: tuple[int, int, int] = (232, 194, 158)
    hair: tuple[int, int, int] = (86, 52, 34)
    body: tuple[int, int, int] = (54, 118, 198)
    legs: tuple[int, int, int] = (52, 66, 94)
    boots: tuple[int, int, int] = (72, 46, 32)
    accent: tuple[int, int, int] = (224, 174, 48)


def _draw_capsule(draw: ImageDraw.ImageDraw, p0: tuple[float, float], p1: tuple[float, float], r: float,
                  fill: tuple[int, int, int], outline: tuple[int, int, int]) -> None:
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length < 1e-4:
        draw.ellipse((x0 - r - 1, y0 - r - 1, x0 + r + 1, y0 + r + 1), fill=outline + (255,))
        draw.ellipse((x0 - r, y0 - r, x0 + r, y0 + r), fill=fill + (255,))
        return
    nx, ny = -dy / length, dx / length
    for pad, col in ((1.2, outline), (0.0, fill)):
        rr = r + pad
        poly = [
            (x0 + nx * rr, y0 + ny * rr),
            (x1 + nx * rr, y1 + ny * rr),
            (x1 - nx * rr, y1 - ny * rr),
            (x0 - nx * rr, y0 - ny * rr),
        ]
        draw.polygon(poly, fill=col + (255,))
        draw.ellipse((x0 - rr, y0 - rr, x0 + rr, y0 + rr), fill=col + (255,))
        draw.ellipse((x1 - rr, y1 - rr, x1 + rr, y1 + rr), fill=col + (255,))


def draw_sprite(
    w: int = 96,
    h: int = 96,
    kind: str = "walk",
    phase: float = 0.0,
    colors: CharColors | None = None,
    *,
    dx: float = 0.0,
    dy: float = 0.0,
    scale: float = 1.0,
    head_scale: float = 1.0,
    extra_limb: bool = False,
    detached_blob: bool = False,
    punch_holes: int = 0,
    ground_y_ratio: float = 0.88,
) -> np.ndarray:
    """Draw a clean, articulated procedural character on a transparent RGBA canvas."""
    c = colors or CharColors()
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    ch = h * 0.56 * scale
    cx = w * 0.5 + dx
    gy = h * ground_y_ratio + dy
    t = phase * 2.0 * math.pi

    if kind == "idle":
        bob = math.sin(t) * ch * 0.03
        stride = math.cos(t) * ch * 0.025
        arm_swing = math.sin(t + 0.4) * ch * 0.08
        jump_off = 0.0
        fall = 0.0
    elif kind == "walk":
        bob = abs(math.sin(t)) * ch * 0.025
        stride = math.sin(t) * ch * 0.14
        arm_swing = -math.sin(t) * ch * 0.11
        jump_off = 0.0
        fall = 0.0
    elif kind == "run":
        bob = abs(math.sin(t)) * ch * 0.03
        stride = math.sin(t) * ch * 0.20
        arm_swing = -math.sin(t) * ch * 0.16
        jump_off = 0.0
        fall = 0.0
    elif kind == "jump":
        bob = 0.0
        stride = (phase - 0.5) * ch * 0.08
        arm_swing = (phase - 0.5) * ch * 0.18
        jump_off = (math.sin(phase * math.pi) ** 1.4) * ch * 0.20
        fall = 0.0
    elif kind == "death":
        bob = 0.0
        stride = 0.0
        arm_swing = phase * ch * 0.16
        jump_off = 0.0
        fall = phase
    else:  # attack
        bob = 0.0
        stride = math.sin(phase * math.pi) * ch * 0.06
        arm_swing = math.sin(phase * math.pi) * ch * 0.22
        jump_off = 0.0
        fall = 0.0

    foot_y = gy - jump_off
    hip_y = foot_y - ch * (0.42 - 0.28 * fall) - bob
    hip_x = cx + fall * ch * 0.22
    sh_y = hip_y - ch * (0.32 * (1.0 - 0.65 * fall))
    sh_x = hip_x + fall * ch * 0.28
    head_r = ch * 0.13 * head_scale
    head_cx = sh_x + fall * ch * 0.14
    head_cy = sh_y - head_r * 1.15
    limb_r = max(2.0, ch * 0.055)
    torso_w = ch * 0.16

    # Back arm
    _draw_capsule(d, (sh_x, sh_y + ch * 0.04), (sh_x - arm_swing, sh_y + ch * 0.24), limb_r * 0.85, c.body, c.outline)
    # Back leg
    back_fx = hip_x - stride
    back_fy = foot_y - max(0.0, math.sin(t) * ch * 0.05 if kind in ("walk", "run") else 0.0)
    _draw_capsule(d, (hip_x - ch * 0.04, hip_y), (back_fx, back_fy - limb_r), limb_r, c.legs, c.outline)
    _draw_capsule(d, (back_fx, back_fy - limb_r), (back_fx + ch * 0.06, back_fy - limb_r), limb_r * 0.9, c.boots, c.outline)

    # Torso + belt
    d.rounded_rectangle(
        (sh_x - torso_w - 1, sh_y - 1, hip_x + torso_w + 1, hip_y + ch * 0.05 + 1),
        radius=max(2, int(ch * 0.07)),
        fill=c.outline + (255,),
    )
    d.rounded_rectangle(
        (sh_x - torso_w, sh_y, hip_x + torso_w, hip_y + ch * 0.05),
        radius=max(2, int(ch * 0.06)),
        fill=c.body + (255,),
    )
    d.rectangle((hip_x - torso_w + 1, hip_y - ch * 0.05, hip_x + torso_w - 1, hip_y), fill=c.accent + (255,))

    # Front leg
    front_fx = hip_x + stride
    front_fy = foot_y - max(0.0, -math.sin(t) * ch * 0.05 if kind in ("walk", "run") else 0.0)
    _draw_capsule(d, (hip_x + ch * 0.04, hip_y), (front_fx, front_fy - limb_r), limb_r, c.legs, c.outline)
    _draw_capsule(d, (front_fx, front_fy - limb_r), (front_fx + ch * 0.06, front_fy - limb_r), limb_r * 0.9, c.boots, c.outline)

    # Head + hair cap
    d.ellipse((head_cx - head_r - 1.2, head_cy - head_r - 1.2, head_cx + head_r + 1.2, head_cy + head_r + 1.2), fill=c.outline + (255,))
    d.ellipse((head_cx - head_r, head_cy - head_r, head_cx + head_r, head_cy + head_r), fill=c.skin + (255,))
    d.pieslice((head_cx - head_r, head_cy - head_r, head_cx + head_r, head_cy + head_r), start=190, end=350, fill=c.hair + (255,))

    # Front arm
    _draw_capsule(d, (sh_x, sh_y + ch * 0.04), (sh_x + arm_swing, sh_y + ch * 0.24), limb_r * 0.85, c.body, c.outline)

    if extra_limb:
        _draw_capsule(d, (sh_x + torso_w, sh_y + ch * 0.18), (sh_x + ch * 0.46, sh_y + ch * 0.12), limb_r * 1.2, c.skin, c.outline)

    if detached_blob:
        for k in range(3):
            bx, by = 10 + k * 14, 14 + k * 6
            d.rectangle((bx, by, bx + 5, by + 5), fill=c.body + (255,))

    arr = np.asarray(im, dtype=np.uint8).copy()
    if punch_holes > 0:
        for k in range(punch_holes):
            hy = int(sh_y + 4 + (k // 2) * 6)
            hx = int(sh_x - 6 + (k % 2) * 8)
            arr[hy : hy + 3, hx : hx + 3] = 0
    return arr


def make_sequence(
    kind: str = "walk",
    n: int = 8,
    w: int = 96,
    h: int = 96,
    *,
    loop: bool | None = None,
    per: dict[int, dict] | None = None,
    phases: list[float] | None = None,
    colors: CharColors | None = None,
) -> list[np.ndarray]:
    is_loop = kind in ("idle", "walk", "run") if loop is None else loop
    per = per or {}
    out = []
    for i in range(n):
        ov = per.get(i, {})
        if ov.get("empty"):
            out.append(np.zeros((h, w, 4), dtype=np.uint8))
            continue
        ph = ov.get("phase", phases[i] if phases is not None else (i / n if is_loop else i / max(1, n - 1)))
        img = draw_sprite(
            w, h, ov.get("kind", kind), ph, ov.get("colors", colors),
            dx=ov.get("dx", 0.0), dy=ov.get("dy", 0.0), scale=ov.get("scale", 1.0),
            head_scale=ov.get("head_scale", 1.0), extra_limb=ov.get("extra_limb", False),
            detached_blob=ov.get("detached_blob", False), punch_holes=ov.get("punch_holes", 0),
        )
        if "op" in ov:
            img = ov["op"](img)
        out.append(img)
    return out


def measured_pivot(frames: list[np.ndarray], mode: qa.AnchorMode = qa.AnchorMode.GROUND_CONTACT) -> tuple[float, float]:
    h, w = frames[0].shape[:2]
    ms = [qa.measure(f, mode) for f in frames]
    ax = float(np.median([m.anchor[0] for m in ms]))
    gy = float(np.median([m.ground_y for m in ms]))
    return ax / w, gy / h


def issue_codes(report: qa.QAReport, frame: int | None = None) -> set[str]:
    return {x.code for x in report.issues if frame is None or frame in x.frames}


def slide_feet(img: np.ndarray, dx: int) -> np.ndarray:
    out = img.copy()
    ys = np.nonzero(img[:, :, 3].any(axis=1))[0]
    y = int(ys[0] + 0.8 * (ys[-1] - ys[0]))
    out[y:] = np.roll(img[y:], dx, axis=1)
    return out


# --------------------------------------------------------------------------- tests
class TestCatalogAndBaselines(unittest.TestCase):
    def test_catalog_contains_exact_14_validations(self) -> None:
        expected_p0 = {
            "position_drift", "pivot_drift", "identity_drift", "scale_drift",
            "proportion_drift", "anatomy_errors", "temporal_incoherence", "broken_loop",
            "frame_misalignment", "clipping", "missing_duplicate_frames",
        }
        expected_p1 = {"foot_sliding", "grounding", "jitter"}
        actual_p0 = {c for c, p in qa.CATALOG.items() if p.priority == qa.Priority.P0}
        actual_p1 = {c for c, p in qa.CATALOG.items() if p.priority == qa.Priority.P1}
        self.assertEqual(actual_p0, expected_p0)
        self.assertEqual(actual_p1, expected_p1)
        self.assertEqual(len(qa.CATALOG), 14)

    def test_clean_animations_have_no_blockers_or_errors(self) -> None:
        for kind, anim_type, loop, n in (
            ("idle", qa.AnimationType.IDLE, True, 8),
            ("walk", qa.AnimationType.WALK, True, 8),
            ("run", qa.AnimationType.RUN, True, 8),
            ("jump", qa.AnimationType.JUMP, False, 7),
            ("attack", qa.AnimationType.ATTACK, False, 7),
        ):
            frames = make_sequence(kind, n=n, w=96, h=96, loop=loop)
            piv = measured_pivot(frames)
            rep = qa.analyze(qa.ClipSpec(name=kind, frames=frames, animation_type=anim_type, loop=loop, pivot=piv))
            self.assertNotIn("detector_errors", rep.metrics, rep.metrics.get("detector_errors"))
            self.assertFalse(rep.has_blockers(), rep.to_json())
            # JSON serialization round-trip
            parsed = json.loads(rep.to_json())
            self.assertEqual(parsed["animation"], kind)
            self.assertEqual(parsed["frame_count"], n)

    def test_has_blockers_respects_priority_and_low_confidence(self) -> None:
        r_p1 = qa.QAReport("a", 4, [qa.Issue("jitter", [1], 0.6, "shake")])
        self.assertFalse(r_p1.has_blockers())
        r_lc = qa.QAReport("a", 4, [qa.Issue("scale_drift", [1], 0.3, "maybe", low_confidence=True)])
        self.assertFalse(r_lc.has_blockers())
        r_p0 = qa.QAReport("a", 4, [qa.Issue("clipping", [0], 0.9, "cut")])
        self.assertTrue(r_p0.has_blockers())
        # 1-based frames in to_dict()
        self.assertEqual(r_p0.to_dict()["issues"][0]["frames"], [1])


class TestAll14Detectors(unittest.TestCase):
    # 1. position_drift (P0)
    def test_p0_position_drift_in_place_and_free(self) -> None:
        frames = make_sequence("walk", per={1: {"dx": 7}, 2: {"dx": -6}, 5: {"dx": 8}})
        piv = measured_pivot(make_sequence("walk"))
        rep = qa.analyze(qa.ClipSpec("walk", frames, qa.AnimationType.WALK, loop=True, pivot=piv))
        self.assertIn("position_drift", issue_codes(rep))
        self.assertGreaterEqual(rep.metrics["final_anchor_x_range"], 12.0)

        # FREE profile: smooth ramp should pass, abrupt spike should flag
        smooth = make_sequence("death", n=10, w=128, h=128, loop=False, per={i: {"dx": i * 2.0 - 12.0} for i in range(10)})
        rep_smooth = qa.analyze(qa.ClipSpec("death", smooth, qa.AnimationType.DEATH, loop=False))
        self.assertNotIn("position_drift", issue_codes(rep_smooth))
        spiked = make_sequence("death", n=10, w=128, h=128, loop=False, per={4: {"dx": -24.0}})
        rep_spiked = qa.analyze(qa.ClipSpec("death", spiked, qa.AnimationType.DEATH, loop=False))
        self.assertIn("position_drift", issue_codes(rep_spiked, 4), rep_spiked.to_json())

    # 2. pivot_drift (P0)
    def test_p0_pivot_drift_offset_and_frame_override(self) -> None:
        frames = make_sequence("idle", n=6)
        piv = measured_pivot(frames)
        # Global anchor offset from pivot X
        rep_off = qa.analyze(qa.ClipSpec("idle", frames, qa.AnimationType.IDLE, loop=True, pivot=(piv[0] + 0.15, piv[1])))
        self.assertIn("pivot_drift", issue_codes(rep_off))
        # Per-frame pivot override diverging
        overrides = [None, None, (0.25, piv[1]), None, None, (0.75, piv[1])]
        rep_ov = qa.analyze(qa.ClipSpec("idle", frames, qa.AnimationType.IDLE, loop=True, pivot=piv, frame_pivots=overrides))
        self.assertIn("pivot_drift", issue_codes(rep_ov, 2))
        self.assertIn("pivot_drift", issue_codes(rep_ov, 5))

    # 3. identity_drift (P0)
    def test_p0_identity_drift_frame_and_master_reference(self) -> None:
        alt = CharColors(body=(210, 30, 30), legs=(30, 170, 40), hair=(245, 230, 40), skin=(140, 210, 220))
        frames = make_sequence("walk", per={3: {"colors": alt}})
        piv = measured_pivot(frames)
        rep = qa.analyze(qa.ClipSpec("walk", frames, qa.AnimationType.WALK, loop=True, pivot=piv))
        self.assertIn("identity_drift", issue_codes(rep, 3), rep.to_json())

        # Whole clip drifts from master reference
        clean = make_sequence("walk")
        ref_alt = draw_sprite(96, 96, "idle", 0.0, alt)
        rep_ref = qa.analyze(qa.ClipSpec("walk", clean, qa.AnimationType.WALK, loop=True, pivot=measured_pivot(clean), reference=ref_alt))
        self.assertIn("identity_drift", issue_codes(rep_ref), rep_ref.to_json())
        self.assertIn("reference_similarity", rep_ref.metrics)

    # 4. scale_drift (P0)
    def test_p0_scale_drift_and_applied_scale_compensation(self) -> None:
        frames = make_sequence("idle", n=8, w=160, h=160, per={2: {"scale": 1.32}})
        piv = measured_pivot(frames)
        rep = qa.analyze(qa.ClipSpec("idle", frames, qa.AnimationType.IDLE, loop=True, pivot=piv))
        self.assertIn("scale_drift", issue_codes(rep, 2), rep.to_json())
        self.assertTrue(rep.has_blockers())

        # Accounting for applied scale adjustments (1 / 1.32 on frame 2) resolves the apparent scale drift
        scales = [1.0, 1.0, 1.0 / 1.32, 1.0, 1.0, 1.0, 1.0, 1.0]
        rep_comp = qa.analyze(qa.ClipSpec(
            "idle", frames, qa.AnimationType.IDLE, loop=True, pivot=piv,
            source_cells=frames, frame_scales=scales,
        ))
        self.assertNotIn("scale_drift", issue_codes(rep_comp, 2), rep_comp.to_json())

    # 5. proportion_drift (P0)
    def test_p0_proportion_drift_cyclic_only(self) -> None:
        frames = make_sequence("walk", n=8, w=96, h=96, per={4: {"head_scale": 2.3}})
        piv = measured_pivot(frames)
        rep = qa.analyze(qa.ClipSpec("walk", frames, qa.AnimationType.WALK, loop=True, pivot=piv))
        self.assertIn("proportion_drift", issue_codes(rep, 4), rep.to_json())

        # Non-cyclic attack leaves proportion_drift inactive
        rep_atk = qa.analyze(qa.ClipSpec("attack", frames, qa.AnimationType.ATTACK, loop=False, pivot=piv))
        self.assertNotIn("proportion_drift", issue_codes(rep_atk))

    # 6. anatomy_errors (P0)
    def test_p0_anatomy_errors_extra_limb_detached_and_holes(self) -> None:
        # Extra limb (structure_residual novel mass)
        frames_limb = make_sequence("walk", n=8, w=96, h=96, per={4: {"extra_limb": True}})
        rep_limb = qa.analyze(qa.ClipSpec("walk", frames_limb, qa.AnimationType.WALK, loop=True, pivot=measured_pivot(frames_limb)))
        self.assertIn("anatomy_errors", issue_codes(rep_limb, 4), rep_limb.to_json())

        # Detached components (topology)
        frames_det = make_sequence("idle", n=6, w=96, h=96, per={2: {"detached_blob": True}})
        rep_det = qa.analyze(qa.ClipSpec("idle", frames_det, qa.AnimationType.IDLE, loop=True, pivot=measured_pivot(frames_det)))
        self.assertIn("anatomy_errors", issue_codes(rep_det, 2), rep_det.to_json())

        # Unusual internal holes (topology)
        frames_holes = make_sequence("idle", n=6, w=128, h=128, per={3: {"punch_holes": 4}})
        rep_holes = qa.analyze(qa.ClipSpec("idle", frames_holes, qa.AnimationType.IDLE, loop=True, pivot=measured_pivot(frames_holes)))
        self.assertIn("anatomy_errors", issue_codes(rep_holes, 3), rep_holes.to_json())

    # 7. temporal_incoherence (P0)
    def test_p0_temporal_incoherence_jump_and_outlier(self) -> None:
        # Step jump between frames 3 and 4
        phases = [0.0, 0.04, 0.08, 0.12, 0.50, 0.54, 0.58, 0.62, 0.66, 0.70]
        frames = make_sequence("death", n=10, w=128, h=128, loop=False, phases=phases)
        rep = qa.analyze(qa.ClipSpec("death", frames, qa.AnimationType.DEATH, loop=False))
        self.assertIn("temporal_incoherence", issue_codes(rep), rep.to_json())
        self.assertTrue({3, 4} & {f for x in rep.issues if x.code == "temporal_incoherence" for f in x.frames})

        # Single corrupt frame breaking continuity with both neighbours
        corrupt = make_sequence("idle", n=8, w=96, h=96, per={4: {"kind": "death", "phase": 0.95}})
        rep2 = qa.analyze(qa.ClipSpec("idle", corrupt, qa.AnimationType.IDLE, loop=True, pivot=measured_pivot(corrupt)))
        self.assertIn("temporal_incoherence", issue_codes(rep2, 4), rep2.to_json())

    # 8. broken_loop (P0)
    def test_p0_broken_loop_jump_and_duplicate_endpoint(self) -> None:
        # Jump from last to first on monotonic motion marked loop=True
        falling = make_sequence("death", n=12, w=128, h=128, loop=False)
        rep_jump = qa.analyze(qa.ClipSpec("death", falling, qa.AnimationType.DEATH, loop=True))
        self.assertIn("broken_loop", issue_codes(rep_jump), rep_jump.to_json())

        # Repeated pose 0 at end
        walk = make_sequence("walk", n=8, w=96, h=96, loop=True)
        walk_dup = walk + [walk[0].copy()]
        rep_dup = qa.analyze(qa.ClipSpec("walk", walk_dup, qa.AnimationType.WALK, loop=True, pivot=measured_pivot(walk_dup)))
        self.assertIn("broken_loop", issue_codes(rep_dup, 8), rep_dup.to_json())

    # 9. frame_misalignment (P0)
    def test_p0_frame_misalignment_grounded_and_locked(self) -> None:
        frames = make_sequence("walk", n=8, w=96, h=96, per={2: {"dy": -7}, 5: {"dy": 5}})
        piv = measured_pivot(make_sequence("walk"))
        rep = qa.analyze(qa.ClipSpec("walk", frames, qa.AnimationType.WALK, loop=True, pivot=piv))
        self.assertIn("frame_misalignment", issue_codes(rep, 2), rep.to_json())
        self.assertIn("frame_misalignment", issue_codes(rep, 5), rep.to_json())

        # LOCKED mode with TORSO anchor off pivot Y
        clean = make_sequence("idle", n=6, w=96, h=96)
        rep_locked = qa.analyze(qa.ClipSpec(
            "idle", clean, qa.AnimationType.IDLE, loop=True,
            pivot=(0.5, 0.25), anchor_mode=qa.AnchorMode.TORSO, motion_profile=qa.MotionProfile.LOCKED,
        ))
        self.assertIn("frame_misalignment", issue_codes(rep_locked), rep_locked.to_json())

    # 10. clipping (P0)
    def test_p0_clipping_final_frame_and_source_cell(self) -> None:
        frames = make_sequence("idle", n=6, w=96, h=96, per={2: {"dx": 42}})
        rep = qa.analyze(qa.ClipSpec("idle", frames, qa.AnimationType.IDLE, loop=True, pivot=measured_pivot(frames)))
        self.assertIn("clipping", issue_codes(rep, 2), rep.to_json())

        # Source cell touching 1 edge -> flagged; tight crop touching all 4 edges -> NOT flagged
        clean = make_sequence("idle", n=6, w=96, h=96)
        piv = measured_pivot(clean)
        cut_cell = clean[1].copy()
        cut_cell[40:50, 0] = (200, 100, 100, 255)  # touches left edge only (1 edge)
        tight = np.zeros((40, 40, 4), dtype=np.uint8)
        tight[:, :] = (100, 120, 150, 255)  # touches all 4 edges -> tight crop, ignored
        src_cells = [tight, cut_cell, tight, tight, tight, tight]
        rep_src = qa.analyze(qa.ClipSpec(
            "idle", clean, qa.AnimationType.IDLE, loop=True, pivot=piv,
            source_cells=src_cells, sheet_sourced=True,
        ))
        self.assertIn("clipping", issue_codes(rep_src, 1), rep_src.to_json())
        self.assertNotIn("clipping", issue_codes(rep_src, 0), rep_src.to_json())

    # 11. missing_duplicate_frames (P0)
    def test_p0_missing_and_duplicate_frames(self) -> None:
        frames = make_sequence("walk", n=8, w=96, h=96)
        frames[4] = frames[3].copy()
        frames[6] = np.zeros((96, 96, 4), dtype=np.uint8)
        rep = qa.analyze(qa.ClipSpec("walk", frames, qa.AnimationType.WALK, loop=True, pivot=measured_pivot(frames)))
        flagged = {f for x in rep.issues if x.code == "missing_duplicate_frames" for f in x.frames}
        self.assertIn(4, flagged)
        self.assertIn(6, flagged)

    # 12. foot_sliding (P1)
    def test_p1_foot_sliding(self) -> None:
        frames = make_sequence(
            "walk", n=8, w=96, h=96,
            per={2: {"op": lambda im: slide_feet(im, 11)}, 6: {"op": lambda im: slide_feet(im, -11)}},
        )
        rep = qa.analyze(qa.ClipSpec("walk", frames, qa.AnimationType.WALK, loop=True, pivot=measured_pivot(frames)))
        self.assertIn("foot_sliding", issue_codes(rep), rep.to_json())

    # 13. grounding (P1)
    def test_p1_grounding_float_and_sink(self) -> None:
        frames = make_sequence("idle", n=6, w=96, h=96)
        piv = measured_pivot(frames)
        # Pivot lower than feet => floats above
        rep_float = qa.analyze(qa.ClipSpec("idle", frames, qa.AnimationType.IDLE, loop=True, pivot=(piv[0], piv[1] + 0.12)))
        self.assertIn("grounding", issue_codes(rep_float), rep_float.to_json())
        self.assertTrue(any("floats above" in x.message for x in rep_float.issues if x.code == "grounding"))
        # Pivot higher than feet => sinks below
        rep_sink = qa.analyze(qa.ClipSpec("idle", frames, qa.AnimationType.IDLE, loop=True, pivot=(piv[0], piv[1] - 0.12)))
        self.assertIn("grounding", issue_codes(rep_sink), rep_sink.to_json())
        self.assertTrue(any("sinks below" in x.message for x in rep_sink.issues if x.code == "grounding"))

    # 14. jitter (P1)
    def test_p1_jitter(self) -> None:
        frames = make_sequence("walk", n=8, w=96, h=96, per={2: {"dy": -6}, 3: {"dy": 5}, 5: {"dy": -6}})
        piv = measured_pivot(make_sequence("walk"))
        rep = qa.analyze(qa.ClipSpec("walk", frames, qa.AnimationType.WALK, loop=True, pivot=piv))
        self.assertIn("jitter", issue_codes(rep), rep.to_json())


class TestCLIAndPipelineIntegration(unittest.TestCase):
    def _save_strip(self, path: Path, frames: list[np.ndarray]) -> None:
        h, w = frames[0].shape[:2]
        strip = Image.new("RGBA", (w * len(frames), h), (0, 0, 0, 0))
        for i, fr in enumerate(frames):
            strip.paste(Image.fromarray(fr), (i * w, 0))
        strip.save(path)

    def test_validate_cli_strip_strict_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean = make_sequence("walk", n=8, w=96, h=96)
            piv = measured_pivot(clean)
            clean_p = root / "walk-E.png"
            self._save_strip(clean_p, clean)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = validate.main([
                    str(clean_p), "--frames", "8", "--type", "walk",
                    "--pivot", f"{piv[0]:.4f},{piv[1]:.4f}", "--strict", "--json",
                ])
            self.assertEqual(rc, 0, buf.getvalue())
            data = json.loads(buf.getvalue())
            self.assertEqual(data["summary"]["blocking_clips"], 0)

            # Clip with empty frame triggers --strict exit code 1
            broken = list(clean)
            broken[5] = np.zeros((96, 96, 4), dtype=np.uint8)
            bad_p = root / "walk-W.png"
            self._save_strip(bad_p, broken)
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = validate.main([str(bad_p), "--frames", "8", "--type", "walk", "--strict", "--json"])
            self.assertEqual(rc2, 1, buf2.getvalue())
            data2 = json.loads(buf2.getvalue())
            self.assertEqual(data2["summary"]["blocking_clips"], 1)

    def test_validate_creature_and_pixel_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # creature.json directory
            cdir = root / "creature_out"
            cdir.mkdir()
            frames = make_sequence("walk", n=8, w=96, h=96)
            self._save_strip(cdir / "walk.png", frames)
            Image.fromarray(frames[0]).save(cdir / "stand.png")
            piv = measured_pivot(frames)
            (cdir / "creature.json").write_text(json.dumps({
                "walk": {"cell": [96, 96], "n": 8, "align": "anchor", "anchor": [piv[0] * 96, piv[1] * 96], "step": 40.0},
                "stand": {"size": [96, 96], "align": "anchor", "anchor": [piv[0] * 96, piv[1] * 96]},
            }), encoding="utf-8")
            creps = validate.validate_creature_dir(cdir)
            self.assertIn("walk", creps)
            self.assertFalse(creps["walk"].has_blockers(), creps["walk"].to_json())

            # pixel.json directory
            pdir = root / "pixel_out"
            pdir.mkdir()
            self._save_strip(pdir / "walk-east.png", frames)
            (pdir / "pixel.json").write_text(json.dumps({
                "asked_px": 96, "frame": [96, 96], "animations": {"walk-east": 8},
            }), encoding="utf-8")
            preps = validate.validate_pixel_dir(pdir)
            self.assertIn("walk-east", preps)
            self.assertTrue(preps["walk-east"].metrics.get("pivot_inferred"))

    def test_refpack_integration_writes_merges_and_strict_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            refs = root / "references"
            out = root / "work"
            sheets = out / "sheets"
            refs.mkdir()
            sheets.mkdir(parents=True)

            idle_ref = draw_sprite(256, 256, "idle", 0.0)
            for f in ("N", "E", "S", "W"):
                Image.fromarray(idle_ref).save(refs / f"{f}.png")

            # Build a clean 4x2 walk-E sheet (each cell 256x256)
            walk_frames = make_sequence("walk", n=8, w=256, h=256)
            sheet = Image.new("RGBA", (256 * 4, 256 * 2), (0, 0, 0, 0))
            for i, fr in enumerate(walk_frames):
                sheet.paste(Image.fromarray(fr), ((i % 4) * 256, (i // 4) * 256))
            sheet.save(sheets / "walk-E.png")

            # Build a 3x2 idle-E sheet with an identity-drifted frame to trigger P0 on --strict
            alt = CharColors(body=(210, 30, 30), legs=(30, 170, 40), hair=(245, 230, 40), skin=(140, 210, 220))
            idle_frames = make_sequence("idle", n=6, w=256, h=256, per={3: {"colors": alt}})
            isheet = Image.new("RGBA", (256 * 3, 256 * 2), (0, 0, 0, 0))
            for i, fr in enumerate(idle_frames):
                isheet.paste(Image.fromarray(fr), ((i % 3) * 256, (i // 3) * 256))
            isheet.save(sheets / "idle-E.png")

            clips = {
                "walk": (10, True, (4, 2), ""),
                "idle": (6, True, (3, 2), ""),
            }
            buf = io.StringIO()
            with redirect_stdout(buf):
                refpack.pack(refs, out, [("walk", "E")], clips, ppm=96, height_m=1.5, strict=True)
            qa_path = out / "out" / "qa-report.json"
            self.assertTrue(qa_path.is_file())
            report1 = json.loads(qa_path.read_text(encoding="utf-8"))
            self.assertIn("walk-E", report1["clips"])
            self.assertFalse(report1["clips"]["walk-E"]["blocking"], report1)

            # Incremental pack of idle-E without --strict succeeds and merges both clips
            with redirect_stdout(io.StringIO()):
                refpack.pack(refs, out, [("idle", "E")], clips, ppm=96, height_m=1.5, strict=False)
            report2 = json.loads(qa_path.read_text(encoding="utf-8"))
            self.assertEqual(set(report2["clips"]), {"walk-E", "idle-E"})
            self.assertTrue(report2["clips"]["idle-E"]["blocking"])

            # With --strict, idle-E fails packing with SystemExit
            with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
                refpack.pack(refs, out, [("idle", "E")], clips, ppm=96, height_m=1.5, strict=True)

    def test_bundled_examples_run_cleanly_without_detector_errors(self) -> None:
        for rel in ("examples/rain_girl", "examples/tabby_cat"):
            target = REPO_ROOT / rel
            if not (target / "character.json").is_file():
                continue
            reports = validate.validate_character_dir(target, include_sources=False)
            self.assertGreater(len(reports), 0)
            for name, rep in reports.items():
                self.assertNotIn("detector_errors", rep.metrics, f"{rel}/{name}: {rep.metrics.get('detector_errors')}")


if __name__ == "__main__":
    unittest.main()
