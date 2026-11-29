"""Automated sprite-animation QA validators (11 P0 critical + 3 P1 high priority).

Ported from sprite-forge-ai's deterministic QA suite to pure numpy + scipy + Pillow
so SpriteCast requires no extra dependencies.

Usage as a library::

    import qa
    report = qa.analyze(qa.ClipSpec(name="walk-E", frames=rgba_frames, animation_type=qa.AnimationType.WALK))
    print(qa.format_report(report))
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.fft import dctn

ALPHA_ON = 16  # alpha above which a pixel counts as part of the sprite


# --------------------------------------------------------------------------- enums & catalog
class Priority(str, Enum):
    P0 = "P0"  # critical: animation unusable
    P1 = "P1"  # high: significantly hurts quality


class Method(str, Enum):
    AUTO = "auto"
    DETECT = "detect"
    HEURISTIC = "heuristic"
    AI_REVIEW = "ai_review"


class AnimationType(str, Enum):
    IDLE = "idle"
    WALK = "walk"
    RUN = "run"
    JUMP = "jump"
    ATTACK = "attack"
    HURT = "hurt"
    DEATH = "death"
    CUSTOM = "custom"


class AnchorMode(str, Enum):
    BBOX_BOTTOM_CENTER = "bbox_bottom_center"
    GROUND_CONTACT = "ground_contact"
    CENTER_OF_MASS = "center_of_mass"
    TORSO = "torso"


class MotionProfile(str, Enum):
    IN_PLACE = "in_place"          # remove root drift, lock to ground line
    VERTICAL_ARC = "vertical_arc"  # keep vertical arc (jump), lock grounded frames
    FREE = "free"                  # allow root motion, flag abrupt horizontal jumps
    LOCKED = "locked"              # lock anchor to pivot on both axes


CYCLIC = {AnimationType.IDLE, AnimationType.WALK, AnimationType.RUN}

DEFAULT_PROFILE: dict[AnimationType, MotionProfile] = {
    AnimationType.IDLE: MotionProfile.IN_PLACE,
    AnimationType.WALK: MotionProfile.IN_PLACE,
    AnimationType.RUN: MotionProfile.IN_PLACE,
    AnimationType.JUMP: MotionProfile.VERTICAL_ARC,
    AnimationType.ATTACK: MotionProfile.IN_PLACE,
    AnimationType.HURT: MotionProfile.IN_PLACE,
    AnimationType.DEATH: MotionProfile.FREE,
    AnimationType.CUSTOM: MotionProfile.FREE,
}

PRIORITY_WEIGHT = {Priority.P0: 3, Priority.P1: 2}


@dataclass(frozen=True)
class ProblemType:
    code: str
    priority: Priority
    title: str
    description: str
    method: Method
    fix: str


_P = Priority
_M = Method

CATALOG: dict[str, ProblemType] = {p.code: p for p in [
    # ----------------------------------------------------------------- P0 (11)
    ProblemType(
        "position_drift", _P.P0, "Position Drift",
        "Horizontal displacement of the body anchor outside the motion profile tolerance.",
        _M.AUTO, "Align horizontal root position across frames for the motion profile.",
    ),
    ProblemType(
        "pivot_drift", _P.P0, "Anchor/Pivot Drift",
        "The body anchor sits away from the pivot or per-frame pivots diverge.",
        _M.AUTO, "Re-center the anchor on the pivot and unify per-frame pivot overrides.",
    ),
    ProblemType(
        "identity_drift", _P.P0, "Identity Drift",
        "Color distribution differs strongly from the other frames or the master reference.",
        _M.DETECT, "Redraw the flagged frames from the master reference.",
    ),
    ProblemType(
        "scale_drift", _P.P0, "Scale Drift",
        "Apparent character size changes between frames after accounting for scale adjustments.",
        _M.AUTO, "Normalize character scale across frames and re-pack.",
    ),
    ProblemType(
        "proportion_drift", _P.P0, "Proportion Drift",
        "Head/body proportion ratio diverges strongly in cyclic animations.",
        _M.HEURISTIC, "Redraw or re-fit the flagged frames to preserve head/body proportions.",
    ),
    ProblemType(
        "anatomy_errors", _P.P0, "Anatomy Errors",
        "Detached components, unusual holes, or parts appearing/vanishing relative to both neighbours.",
        _M.AI_REVIEW, "Redraw the flagged frame or remove detached/deformed parts.",
    ),
    ProblemType(
        "temporal_incoherence", _P.P0, "Temporal Incoherence",
        "Isolated motion jump or frame breaking continuity with its neighbours.",
        _M.DETECT, "Redraw the frame breaking continuity or reorder/insert an in-between.",
    ),
    ProblemType(
        "broken_loop", _P.P0, "Broken Loop",
        "Last-to-first transition jumps abruptly or repeats the initial pose at the end.",
        _M.DETECT, "Redraw the closing frame against frame 1 or remove the repeated endpoint.",
    ),
    ProblemType(
        "frame_misalignment", _P.P0, "Frame Misalignment",
        "Grounded poses sit at different heights or a locked anchor sits off the pivot.",
        _M.AUTO, "Align grounded frames onto one baseline or lock the anchor onto the pivot.",
    ),
    ProblemType(
        "clipping", _P.P0, "Clipping",
        "Visible pixels touch the final frame boundary or the source cell shows cut edges.",
        _M.AUTO, "Expand the frame canvas or redraw the clipped source cell with clear margins.",
    ),
    ProblemType(
        "missing_duplicate_frames", _P.P0, "Missing/Duplicate Frames",
        "Empty/nearly empty frames or consecutive frames with identical/near-identical poses.",
        _M.DETECT, "Redraw missing frames or replace/remove duplicated consecutive frames.",
    ),
    # ----------------------------------------------------------------- P1 (3)
    ProblemType(
        "foot_sliding", _P.P1, "Foot Sliding",
        "Atypical foot displacement while planted during walk or run cycles.",
        _M.HEURISTIC, "Redraw the sliding frame or adjust stride contact progression.",
    ),
    ProblemType(
        "grounding", _P.P1, "Grounding Errors",
        "Character floats above or sinks below the ground line (pivot Y).",
        _M.AUTO, "Lock grounded frames onto the ground/pivot Y baseline.",
    ),
    ProblemType(
        "jitter", _P.P1, "Unwanted Jitter",
        "Abrupt vertical oscillation of the top of the silhouette.",
        _M.AUTO, "Stabilize vertical placement across frames.",
    ),
]}


# --------------------------------------------------------------------------- report & input specs
@dataclass
class Issue:
    code: str
    frames: list[int]  # 0-based frame indices internally
    severity: float    # 0..1 confidence/strength
    message: str
    source: str = "deterministic"
    data: dict = field(default_factory=dict)
    low_confidence: bool = False  # informative only: never blocks --strict

    @property
    def problem(self) -> ProblemType:
        return CATALOG[self.code]

    @property
    def priority(self) -> Priority:
        return self.problem.priority

    def to_dict(self) -> dict:
        p = self.problem
        out = {
            "code": self.code,
            "priority": p.priority.value,
            "title": p.title,
            "frames": [i + 1 for i in self.frames],  # 1-based for user/JSON output
            "severity": round(float(self.severity), 3),
            "message": self.message,
            "method": p.method.value,
            "fix": p.fix,
            "source": self.source,
            "low_confidence": self.low_confidence,
        }
        if self.data:
            out["data"] = self.data
        return out


@dataclass
class QAReport:
    animation: str
    frame_count: int
    issues: list[Issue] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    def frame_issues(self, i: int) -> list[Issue]:
        return [x for x in self.issues if i in x.frames]

    def frame_priority(self, i: int) -> Priority | None:
        ps = [x.priority for x in self.frame_issues(i)]
        for p in (Priority.P0, Priority.P1):
            if p in ps:
                return p
        return None

    def frame_score(self, i: int) -> float:
        return max((PRIORITY_WEIGHT[x.priority] * x.severity for x in self.frame_issues(i)), default=0.0)

    def counts(self) -> dict[str, int]:
        c = {"P0": 0, "P1": 0}
        for x in self.issues:
            c[x.priority.value] += 1
        return c

    def has_blockers(self) -> bool:
        return any(x.priority == Priority.P0 and not x.low_confidence for x in self.issues)

    def to_dict(self) -> dict:
        return {
            "animation": self.animation,
            "frame_count": self.frame_count,
            "blocking": self.has_blockers(),
            "counts": self.counts(),
            "issues": [
                x.to_dict()
                for x in sorted(self.issues, key=lambda item: (item.priority.value, -item.severity, item.code))
            ],
            "metrics": self.metrics,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, default=float)


@dataclass
class ClipSpec:
    """All inputs describing a single animation clip for QA analysis."""

    name: str
    frames: list[np.ndarray]
    animation_type: AnimationType = AnimationType.CUSTOM
    loop: bool = True
    pivot: tuple[float, float] | None = None              # normalized (0..1, 0..1)
    frame_pivots: list[tuple[float, float] | None] | None = None
    anchor_mode: AnchorMode = AnchorMode.GROUND_CONTACT
    motion_profile: MotionProfile | None = None
    snap: bool = False
    reference: np.ndarray | None = None                   # master reference RGBA
    source_cells: list[np.ndarray] | None = None          # uncropped source cells RGBA
    frame_scales: list[float] | None = None               # scale adjustments applied to source_cells
    sheet_sourced: bool = False                           # True when source_cells come from a sprite sheet
    raw_frames: list[np.ndarray] | None = None            # optional pre-alignment frames for raw metrics
    checks: set[str] | None = None                        # optional subset of CATALOG codes


def infer_animation_type(action_name: str) -> AnimationType:
    """Map SpriteCast action/strip names (walk-backward, run-strafe-left, extinguish-fire, ...) to AnimationType."""
    low = (action_name or "").strip().lower().replace("_", "-")
    base = low.split("@")[0]
    if base.startswith("idle") or base.startswith("stand"):
        return AnimationType.IDLE
    if base.startswith("walk"):
        return AnimationType.WALK
    if base.startswith("run"):
        return AnimationType.RUN
    if base.startswith("jump") or base.startswith("hop") or base.startswith("leap"):
        return AnimationType.JUMP
    if any(base.startswith(p) for p in ("attack", "slash", "shoot", "strike", "extinguish", "downward", "backhand", "cast", "swing")):
        return AnimationType.ATTACK
    if base.startswith("hurt") or base.startswith("hit") or base.startswith("damage") or base.startswith("stun"):
        return AnimationType.HURT
    if base.startswith("death") or base.startswith("die") or base.startswith("fall"):
        return AnimationType.DEATH
    return AnimationType.CUSTOM


def default_motion_profile(animation_type: AnimationType) -> MotionProfile:
    return DEFAULT_PROFILE.get(animation_type, MotionProfile.FREE)


# --------------------------------------------------------------------------- image helpers
def to_rgba_array(img: Image.Image | np.ndarray) -> np.ndarray:
    """Convert a PIL Image or array to contiguous uint8 (H, W, 4) RGBA."""
    if isinstance(img, Image.Image):
        arr = np.asarray(img.convert("RGBA"), dtype=np.uint8)
    else:
        arr = np.asarray(img)
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr, np.full_like(arr, 255)], axis=-1)
        elif arr.ndim == 3 and arr.shape[2] == 3:
            alpha = np.full(arr.shape[:2] + (1,), 255, dtype=arr.dtype)
            arr = np.concatenate([arr, alpha], axis=-1)
        if arr.dtype != np.uint8:
            arr = np.clip(np.round(arr), 0, 255).astype(np.uint8)
    return np.ascontiguousarray(arr)


def slice_strip(
    img: Image.Image | np.ndarray,
    frame_size: tuple[int, int] | None = None,
    frames: int | None = None,
) -> list[np.ndarray]:
    """Slice a horizontal RGBA strip into uniform frames."""
    arr = to_rgba_array(img)
    h, w = arr.shape[:2]
    if frame_size is not None:
        fw, fh = int(frame_size[0]), int(frame_size[1])
        if fw <= 0 or fh <= 0:
            raise ValueError(f"Invalid frame size: {frame_size}")
        if w % fw != 0 or h != fh:
            raise ValueError(f"Strip {w}x{h} is not a whole multiple of {fw}x{fh}")
        n = w // fw
    elif frames is not None:
        n = int(frames)
        if n < 1 or w % n != 0:
            raise ValueError(f"Strip width {w} is not divisible by {n} frames")
        fw = w // n
    else:
        if h > 0 and w >= h and w % h == 0:
            n = w // h
            fw = h
        else:
            n = 1
            fw = w
    return [np.ascontiguousarray(arr[:, i * fw : (i + 1) * fw]) for i in range(n)]


def extract_grid_cells(sheet: Image.Image | np.ndarray, cols: int, rows: int) -> list[np.ndarray]:
    """Slice a cols x rows sprite sheet in reading order (top-left to bottom-right)."""
    arr = to_rgba_array(sheet)
    h, w = arr.shape[:2]
    out = []
    for r in range(rows):
        y0, y1 = round(r * h / rows), round((r + 1) * h / rows)
        for c in range(cols):
            x0, x1 = round(c * w / cols), round((c + 1) * w / cols)
            out.append(np.ascontiguousarray(arr[y0:y1, x0:x1]))
    return out


# --------------------------------------------------------------------------- masks & anchors
def alpha_mask(img: np.ndarray, threshold: int = ALPHA_ON) -> np.ndarray:
    return img[:, :, 3] > threshold


def bbox(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    """(x0, y0, x1, y1) exclusive of x1/y1, or None when empty."""
    ys = np.flatnonzero(mask.any(axis=1))
    if ys.size == 0:
        return None
    xs = np.flatnonzero(mask.any(axis=0))
    return int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1


@dataclass
class FrameMeasure:
    anchor: tuple[float, float]
    bbox: tuple[int, int, int, int] | None
    ground_y: float  # first transparent row below the lowest opaque pixel
    area: int
    torso: tuple[float, float]
    centroid: tuple[float, float]

    @property
    def height(self) -> int:
        return 0 if self.bbox is None else self.bbox[3] - self.bbox[1]

    @property
    def width(self) -> int:
        return 0 if self.bbox is None else self.bbox[2] - self.bbox[0]


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    """Interpolated weighted median (continuous under sub-pixel shifts)."""
    w = np.asarray(weights, np.float64)
    v = np.asarray(values, np.float64)
    total = float(w.sum())
    if total <= 0.0:
        return float(v.mean()) if v.size else 0.0
    order = np.argsort(v)
    v, w = v[order], w[order]
    c = np.cumsum(w) - 0.5 * w
    return float(np.interp(0.5 * total, c, v))


def torso_point(
    mask: np.ndarray,
    b: tuple[int, int, int, int],
    weights: np.ndarray | None = None,
) -> tuple[float, float]:
    """Robust body-core point (weighted median in the 20-65% height core band)."""
    x0, y0, x1, y1 = b
    h, w = y1 - y0, x1 - x0
    wm = weights if weights is not None else mask.astype(np.float64)
    ya, yb = y0 + int(h * 0.2), y0 + max(int(h * 0.65), int(h * 0.2) + 1)
    cols = wm[ya:yb, x0:x1].sum(axis=0)
    cx = x0 + _weighted_median(np.arange(w, dtype=np.float64) + 0.5, cols)
    ca, cb = int(max(x0, cx - w * 0.2)), int(min(x1, cx + w * 0.2 + 1))
    rows = wm[y0:y1, ca:max(cb, ca + 1)].sum(axis=1)
    cy = y0 + _weighted_median(np.arange(h, dtype=np.float64) + 0.5, rows)
    return cx, cy


def measure(img: np.ndarray, mode: AnchorMode = AnchorMode.GROUND_CONTACT) -> FrameMeasure:
    mask = alpha_mask(img, 127)
    b = bbox(mask)
    if b is None:
        h, w = img.shape[:2]
        c = (w / 2.0, h / 2.0)
        return FrameMeasure(c, None, float(h), 0, c, c)
    x0, y0, x1, y1 = b
    wgt = img[:, :, 3].astype(np.float64) / 255.0
    ys, xs = np.mgrid[0 : img.shape[0], 0 : img.shape[1]]
    tot = float(wgt.sum())
    if tot > 0.0:
        centroid = (float((xs * wgt).sum() / tot) + 0.5, float((ys * wgt).sum() / tot) + 0.5)
    else:
        centroid = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    torso = torso_point(mask, b, wgt)
    ground = float(y1)
    if mode == AnchorMode.BBOX_BOTTOM_CENTER:
        anchor = ((x0 + x1) / 2.0, ground)
    elif mode == AnchorMode.CENTER_OF_MASS:
        anchor = centroid
    elif mode == AnchorMode.TORSO:
        anchor = torso
    else:  # GROUND_CONTACT -> body column on the ground line
        anchor = (torso[0], ground)
    return FrameMeasure(anchor, b, ground, int(mask.sum()), torso, centroid)


# --------------------------------------------------------------------------- color, hash, motion & structure metrics
_RGB_TO_XYZ = np.array(
    [
        [0.412453, 0.357580, 0.180423],
        [0.212671, 0.715160, 0.072169],
        [0.019334, 0.119193, 0.950227],
    ],
    dtype=np.float64,
)
_XYZ_WHITE = np.array([0.950456, 1.0, 1.088754], dtype=np.float64)
_GAUSS3_SIG08 = np.exp(-0.5 * (np.array([-1.0, 0.0, 1.0], dtype=np.float32) / 0.8) ** 2)
_GAUSS3_SIG08 /= _GAUSS3_SIG08.sum()


def robust_z(values: np.ndarray) -> np.ndarray:
    v = np.asarray(values, np.float64)
    if v.size == 0:
        return v
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med))) * 1.4826
    scale = max(mad, 1e-6, abs(med) * 0.02)
    return (v - med) / scale


def rgb_to_lab_u8(rgb: np.ndarray) -> np.ndarray:
    """Convert uint8 RGB (..., 3) to OpenCV-compatible uint8 CIE Lab (L*2.55, a+128, b+128)."""
    shape = rgb.shape
    flat = rgb.reshape(-1, 3).astype(np.float64) / 255.0
    lin = np.where(flat <= 0.04045, flat / 12.92, ((flat + 0.055) / 1.055) ** 2.4)
    xyz = (lin @ _RGB_TO_XYZ.T) / _XYZ_WHITE
    f = np.where(xyz > 0.008856, np.cbrt(np.maximum(xyz, 0.0)), 7.787 * xyz + 16.0 / 116.0)
    l_star = 116.0 * f[:, 1] - 16.0
    a_star = 500.0 * (f[:, 0] - f[:, 1])
    b_star = 200.0 * (f[:, 1] - f[:, 2])
    lab = np.stack(
        [
            np.clip(np.round(l_star * (255.0 / 100.0)), 0.0, 255.0),
            np.clip(np.round(a_star + 128.0), 0.0, 255.0),
            np.clip(np.round(b_star + 128.0), 0.0, 255.0),
        ],
        axis=-1,
    ).astype(np.uint8)
    return lab.reshape(shape)


def lab_hist(img: np.ndarray, mask: np.ndarray, bins: int = 12) -> np.ndarray:
    """Soft-binned Lab (a,b) + 0.5*L histogram matching sprite-forge-ai."""
    if not mask.any():
        return np.zeros(bins * bins + bins, np.float32)
    pixels = img[:, :, :3][mask]
    lab = rgb_to_lab_u8(pixels)
    ab, _, _ = np.histogram2d(
        lab[:, 1].astype(np.float32),
        lab[:, 2].astype(np.float32),
        bins=bins,
        range=[[0.0, 256.0], [0.0, 256.0]],
    )
    lh, _ = np.histogram(lab[:, 0].astype(np.float32), bins=bins, range=(0.0, 256.0))
    ab = ndimage.convolve1d(ab.astype(np.float32), _GAUSS3_SIG08, axis=0, mode="nearest")
    ab = ndimage.convolve1d(ab, _GAUSS3_SIG08, axis=1, mode="nearest").ravel()
    lh = np.convolve(np.pad(lh.astype(np.float32), 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid")
    h = np.concatenate([ab / max(float(ab.sum()), 1.0), 0.5 * lh / max(float(lh.sum()), 1.0)]).astype(np.float32)
    return h


def hist_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Bhattacharyya-based similarity in [0, 1]."""
    sa, sb = float(a.sum()), float(b.sum())
    if sa <= 0.0 or sb <= 0.0:
        return 0.0
    bc = float(np.sqrt(np.maximum(a, 0.0) * np.maximum(b, 0.0)).sum() / math.sqrt(sa * sb))
    d = math.sqrt(max(0.0, 1.0 - min(1.0, bc)))
    return float(1.0 - min(1.0, d))


def phash(img: np.ndarray) -> np.ndarray:
    """64-bit DCT perceptual hash on alpha-composited greyscale."""
    a = img[:, :, 3].astype(np.float32) / 255.0
    rgb = img[:, :, :3].astype(np.float32)
    g = (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]) * a + 255.0 * (1.0 - a) * 0.5
    resample = Image.Resampling.BOX if (g.shape[0] >= 32 and g.shape[1] >= 32) else Image.Resampling.BILINEAR
    small = np.asarray(Image.fromarray(g, mode="F").resize((32, 32), resample), dtype=np.float32)
    d = dctn(small, type=2, norm="ortho")[:8, :8]
    return (d > np.median(d)).ravel()


def hamming(a: np.ndarray, b: np.ndarray) -> int:
    return int((a != b).sum())


def motion_energy(a: np.ndarray, b: np.ndarray) -> float:
    """Mean premultiplied-colour + alpha difference between two aligned frames (0..1)."""
    fa, fb = a.astype(np.float32) / 255.0, b.astype(np.float32) / 255.0
    pa, pb = fa[:, :, :3] * fa[:, :, 3:4], fb[:, :, :3] * fb[:, :, 3:4]
    on = (fa[:, :, 3] > 0.06) | (fb[:, :, 3] > 0.06)
    if not on.any():
        return 0.0
    d = np.abs(pa - pb).mean(axis=2) * 0.5 + np.abs(fa[:, :, 3] - fb[:, :, 3]) * 0.5
    return float(d[on].mean())


def contact_feet(img: np.ndarray, band: int = 2) -> list[float]:
    """Centres of separate opaque runs in the lowest ``band`` rows (feet on the ground)."""
    mask = alpha_mask(img)
    b = bbox(mask)
    if b is None:
        return []
    rows = mask[max(0, b[3] - band) : b[3]].any(axis=0)
    xs = np.nonzero(rows)[0]
    if xs.size == 0:
        return []
    runs: list[float] = []
    start = int(xs[0])
    for a_x, b_x in zip(xs[:-1], xs[1:]):
        if int(b_x) - int(a_x) > 1:
            runs.append((start + int(a_x)) / 2.0)
            start = int(b_x)
    runs.append((start + int(xs[-1])) / 2.0)
    return runs


def _dilate_disk(mask: np.ndarray, radius: int) -> np.ndarray:
    """Exact Euclidean disk dilation (``dx^2 + dy^2 <= r^2``) in O(H*W) via distance transform."""
    if not mask.any():
        return np.zeros_like(mask, dtype=bool)
    r = max(1, int(radius))
    return ndimage.distance_transform_edt(~mask) <= (r + 1e-6)


def structure_residual(masks: list[np.ndarray], i: int, radius: int, loop: bool) -> tuple[float, float]:
    """(novel, missing) mass of frame ``i`` relative to its neighbours, as fractions of its area."""
    n = len(masks)
    nb = [
        j
        for j in ((i - 1) % n if (loop or i > 0) else None, (i + 1) % n if (loop or i < n - 1) else None)
        if j is not None and j != i
    ]
    m = masks[i]
    area = int(m.sum())
    if not nb or area == 0:
        return 0.0, 0.0
    unexplained = m.copy()
    common = np.ones_like(m, dtype=bool)
    for j in nb:
        unexplained &= ~_dilate_disk(masks[j], radius)
        common &= masks[j]
    missing = common & ~_dilate_disk(m, radius)
    return float(unexplained.sum() / area), float(missing.sum() / area)


# --------------------------------------------------------------------------- scale estimation (pure numpy/scipy)
def _kmeans_pp_lab(data: np.ndarray, k: int, seed: int = 7, attempts: int = 3, max_iter: int = 40) -> np.ndarray:
    """Deterministic k-means++ in Lab returning cluster labels for ``data`` (N, 3)."""
    rng = np.random.default_rng(seed)
    n = len(data)
    data_sq = (data * data).sum(axis=1, keepdims=True)
    best_inertia = float("inf")
    best_labels = np.zeros(n, dtype=np.int32)
    for _ in range(attempts):
        centers = np.empty((k, 3), dtype=np.float32)
        centers[0] = data[int(rng.integers(0, n))]
        d2 = ((data - centers[0]) ** 2).sum(axis=1)
        for c in range(1, k):
            tot = float(d2.sum())
            if tot <= 1e-12:
                centers[c] = data[int(rng.integers(0, n))]
            else:
                probs = d2 / tot
                idx = int(rng.choice(n, p=probs))
                centers[c] = data[idx]
            d2 = np.minimum(d2, ((data - centers[c]) ** 2).sum(axis=1))
        labels = np.zeros(n, dtype=np.int32)
        for _it in range(max_iter):
            c_sq = (centers * centers).sum(axis=1)[None, :]
            dist = data_sq + c_sq - 2.0 * (data @ centers.T)
            new_labels = np.argmin(dist, axis=1).astype(np.int32)
            if np.array_equal(new_labels, labels) and _it > 0:
                break
            labels = new_labels
            new_centers = centers.copy()
            for j in range(k):
                sel = labels == j
                if sel.any():
                    new_centers[j] = data[sel].mean(axis=0)
            shift = float(np.sqrt(((new_centers - centers) ** 2).sum(axis=1)).max())
            centers = new_centers
            if shift < 0.2:
                break
        inertia = float(((data - centers[labels]) ** 2).sum())
        if inertia < best_inertia:
            best_inertia = inertia
            best_labels = labels
    return best_labels


def compute_shared_palette(images: list[np.ndarray], max_colors: int = 8, seed: int = 7) -> list[tuple[int, int, int]]:
    """Shared Lab k-means palette over opaque pixels across all frames."""
    pix = [im[im[:, :, 3] >= 128][:, :3] for im in images]
    non_empty = [p for p in pix if len(p)]
    if not non_empty:
        return []
    allpx = np.concatenate(non_empty, axis=0)
    uniq = np.unique(allpx, axis=0)
    if len(uniq) <= max_colors:
        return [tuple(int(v) for v in c) for c in uniq]
    rng = np.random.default_rng(seed)
    if len(allpx) > 40_000:
        allpx = allpx[rng.choice(len(allpx), 40_000, replace=False)]
    lab = rgb_to_lab_u8(allpx).astype(np.float32)
    labels = _kmeans_pp_lab(lab, max_colors, seed=seed)
    pal = []
    for k in range(max_colors):
        members = allpx[labels == k]
        if len(members) == 0:
            continue
        u, c = np.unique(members, axis=0, return_counts=True)
        pal.append(tuple(int(v) for v in u[int(np.argmax(c))]))
    return sorted(set(pal), key=lambda c: 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2])


def pick_reference(measures: list[FrameMeasure]) -> int:
    """Frame with median sqrt(area) among frames."""
    sizes = np.array([math.sqrt(m.area) for m in measures], dtype=np.float64)
    if sizes.size == 0:
        return 0
    nonzero = sizes[sizes > 0]
    med = float(np.median(nonzero)) if nonzero.size else 0.0
    return int(np.argmin(np.abs(sizes - med)))


def cluster_scales(images: list[np.ndarray], ref_idx: int, k: int = 8) -> tuple[list[float], list[float]]:
    """Scale from per-colour-cluster pixel counts (robust to limb motion and partial occlusion)."""
    pal = compute_shared_palette(images, k)
    if len(pal) < 2:
        return [1.0] * len(images), [1.0] * len(images)
    pl = rgb_to_lab_u8(np.array(pal, dtype=np.uint8)).astype(np.float32)
    counts = []
    for img in images:
        on = img[:, :, 3] > 127
        px = img[:, :, :3][on]
        if len(px) > 60_000:
            step = len(px) // 60_000 + 1
            sub = px[::step]
            w = len(px) / len(sub)
            px = sub
        else:
            w = 1.0
        if len(px):
            lab = rgb_to_lab_u8(px).astype(np.float32)
            idx = np.argmin(((lab[:, None, :] - pl[None, :, :]) ** 2).sum(axis=2), axis=1)
            counts.append(np.bincount(idx, minlength=len(pal)).astype(np.float64) * w)
        else:
            counts.append(np.zeros(len(pal), dtype=np.float64))
    c = np.array(counts)
    tot = float(c[ref_idx].sum())
    out, spread = [], []
    for i in range(len(images)):
        ok = (c[ref_idx] > 0.03 * tot) & (c[i] > 0)
        if int(ok.sum()) >= 2:
            r = np.log(np.sqrt(c[i][ok] / c[ref_idx][ok]))
            med_r = float(np.median(r))
            out.append(float(np.exp(med_r)))
            spread.append(float(np.median(np.abs(r - med_r))))
        else:
            out.append(1.0)
            spread.append(1.0)
    return out, spread


def _gray_for_registration(img: np.ndarray) -> np.ndarray:
    a = img[:, :, 3].astype(np.float32) / 255.0
    rgb = img[:, :, :3].astype(np.float32) / 255.0
    g = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
    return (0.5 * a + 0.5 * g * a).astype(np.float32)


def _center_crop_on(arr: np.ndarray, cx: float, cy: float, size: tuple[int, int]) -> np.ndarray:
    w, h = size
    out = np.zeros((h, w) + arr.shape[2:], dtype=arr.dtype)
    x0, y0 = int(round(cx - w / 2.0)), int(round(cy - h / 2.0))
    sx0, sy0 = max(0, x0), max(0, y0)
    sx1, sy1 = min(arr.shape[1], x0 + w), min(arr.shape[0], y0 + h)
    if sx1 > sx0 and sy1 > sy0:
        out[sy0 - y0 : sy1 - y0, sx0 - x0 : sx1 - x0] = arr[sy0:sy1, sx0:sx1]
    return out


def _fourier_mellin_scale(g_img: np.ndarray, g_ref: np.ndarray) -> float | None:
    """Estimate coarse relative scale ``size_img / size_ref`` via log-polar FFT phase correlation."""
    h, w = g_ref.shape
    s = min(h, w)
    if s < 32:
        return None
    wy = np.hanning(h).astype(np.float32)
    wx = np.hanning(w).astype(np.float32)
    win = wy[:, None] * wx[None, :]
    f1 = np.abs(np.fft.fftshift(np.fft.fft2(g_img * win)))
    f2 = np.abs(np.fft.fftshift(np.fft.fft2(g_ref * win)))
    cy, cx = h / 2.0, w / 2.0
    yy, xx = np.mgrid[0:h, 0:w]
    rr = np.hypot(yy - cy, xx - cx)
    r_max = s / 2.0 - 1.0
    hp = np.clip((rr - 2.0) / 4.0, 0.0, 1.0) * (rr <= r_max)
    m1 = np.log1p(f1) * hp
    m2 = np.log1p(f2) * hp
    n_rho, n_theta = 96, 96
    log_r = np.linspace(math.log(2.0), math.log(max(3.0, r_max)), n_rho)
    theta = np.linspace(0.0, math.pi, n_theta, endpoint=False)
    radii = np.exp(log_r)[:, None]
    py = cy + radii * np.sin(theta)[None, :]
    px = cx + radii * np.cos(theta)[None, :]
    lp1 = ndimage.map_coordinates(m1, [py, px], order=1, mode="constant")
    lp2 = ndimage.map_coordinates(m2, [py, px], order=1, mode="constant")
    lp1 -= lp1.mean()
    lp2 -= lp2.mean()
    p1 = np.fft.fft2(lp1)
    p2 = np.fft.fft2(lp2)
    cross = p1 * np.conj(p2)
    denom = np.abs(cross)
    corr = np.real(np.fft.ifft2(cross / np.maximum(denom, 1e-8)))
    idx = int(np.argmax(corr))
    dr, _dt = divmod(idx, n_theta)
    if dr > n_rho // 2:
        dr -= n_rho
    step = (log_r[-1] - log_r[0]) / (n_rho - 1)
    # Scaling image by s > 1 shrinks its FFT spectrum by 1/s -> log_r shifts by -log(s)
    scale = math.exp(-dr * step)
    return scale if 0.5 < scale < 2.0 else None


def _cosine_ncc_at_scale(
    g_img: np.ndarray,
    fft_ref: np.ndarray,
    ref_shape: tuple[int, int],
    fft_size: int,
    norm_ref: float,
    scale: float,
    max_shift: int,
) -> float:
    """Peak translation-invariant cosine similarity after resizing ``g_img`` by ``1 / scale``."""
    h, w = ref_shape
    inv_s = 1.0 / scale
    nw, nh = max(2, int(round(w * inv_s))), max(2, int(round(h * inv_s)))
    resamp = Image.Resampling.BOX if inv_s < 0.75 else Image.Resampling.BILINEAR
    scaled = np.asarray(Image.fromarray(g_img, mode="F").resize((nw, nh), resamp), dtype=np.float32)
    canvas = _center_crop_on(scaled, nw / 2.0, nh / 2.0, (w, h))
    norm_img = float(np.linalg.norm(canvas))
    if norm_img <= 1e-6 or norm_ref <= 1e-6:
        return 0.0
    fft_img = np.fft.rfft2(canvas, s=(fft_size, fft_size))
    cor = np.fft.irfft2(fft_ref * np.conj(fft_img), s=(fft_size, fft_size))
    # Zero shift sits at (0, 0); shifts in [-max_shift, max_shift] wrap around edges
    r = min(max_shift, fft_size // 2 - 1)
    idx = np.concatenate([np.arange(fft_size - r, fft_size), np.arange(0, r + 1)])
    peak = float(cor[np.ix_(idx, idx)].max())
    return peak / (norm_img * norm_ref)


def estimate_scale_geometric(
    img: np.ndarray,
    ref: np.ndarray,
    m_img: FrameMeasure,
    m_ref: FrameMeasure,
    scale_hint: float | None = None,
) -> tuple[float, float] | None:
    """Pure-SciPy geometric scale estimator replacing OpenCV ORB.

    Returns ``(scale_img_over_ref, confidence)`` or ``None`` when unreliable.
    """
    if m_img.bbox is None or m_ref.bbox is None:
        return None
    g_img_full = _gray_for_registration(img)
    g_ref_full = _gray_for_registration(ref)
    max_dim = max(m_img.width, m_img.height, m_ref.width, m_ref.height)
    win_size = int(min(max(max_dim * 1.5, 64), max(img.shape[0], img.shape[1], ref.shape[0], ref.shape[1], 64)))
    win_size = max(32, win_size)
    g_img = _center_crop_on(g_img_full, m_img.torso[0], m_img.torso[1], (win_size, win_size))
    g_ref = _center_crop_on(g_ref_full, m_ref.torso[0], m_ref.torso[1], (win_size, win_size))
    # Cap working size at 96px with the same downscale factor for both images (fast, scale-preserving)
    if win_size > 96:
        g_img = np.asarray(Image.fromarray(g_img, mode="F").resize((96, 96), Image.Resampling.BOX), dtype=np.float32)
        g_ref = np.asarray(Image.fromarray(g_ref, mode="F").resize((96, 96), Image.Resampling.BOX), dtype=np.float32)
    norm_ref = float(np.linalg.norm(g_ref))
    if norm_ref <= 1e-6:
        return None
    h, w = g_ref.shape
    fft_size = 1 << (max(h, w) * 2 - 1).bit_length()
    fft_ref = np.fft.rfft2(g_ref, s=(fft_size, fft_size))
    max_shift = max(4, int(round(0.22 * h)))

    cache: dict[float, float] = {}

    def eval_scale(s: float) -> float:
        key = round(float(s), 4)
        if key not in cache:
            cache[key] = _cosine_ncc_at_scale(g_img, fft_ref, (h, w), fft_size, norm_ref, key, max_shift)
        return cache[key]

    candidates = [0.65, 0.80, 0.92, 1.0, 1.08, 1.22, 1.40, 1.60]
    s_fm = _fourier_mellin_scale(g_img, g_ref)
    if s_fm is not None:
        candidates.append(s_fm)
    if scale_hint is not None and 0.5 < scale_hint < 2.0:
        candidates.append(scale_hint)

    best_s = max(candidates, key=eval_scale)
    # Golden-section refinement in log-scale around best_s (7 evaluations -> <0.5% precision)
    lo = math.log(max(0.52, best_s * 0.86))
    hi = math.log(min(1.98, best_s * 1.16))
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    x1 = hi - phi * (hi - lo)
    x2 = lo + phi * (hi - lo)
    f1, f2 = eval_scale(math.exp(x1)), eval_scale(math.exp(x2))
    for _ in range(7):
        if f1 < f2:
            lo = x1
            x1, f1 = x2, f2
            x2 = lo + phi * (hi - lo)
            f2 = eval_scale(math.exp(x2))
        else:
            hi = x2
            x2, f2 = x1, f1
            x1 = hi - phi * (hi - lo)
            f1 = eval_scale(math.exp(x1))
    best_s, best_c = max(cache.items(), key=lambda kv: kv[1])
    if not (0.5 < best_s < 2.0):
        return None
    return float(best_s), float(best_c)


def estimate_scales(
    images: list[np.ndarray],
    profile: MotionProfile = MotionProfile.IN_PLACE,
    min_height: int = 48,
) -> tuple[list[float], list[bool], int]:
    """Per-frame ``(scale, reliable)`` relative to a reference frame (+ its index).

    Combines colour-cluster areas (Lab k-means) with Fourier-Mellin + NCC geometric
    registration, matching sprite-forge-ai's agreement and reliability gates.
    """
    measures = [measure(img) for img in images]
    ref_idx = pick_reference(measures)
    ref = images[ref_idx]
    ref_sz = math.sqrt(max(measures[ref_idx].area, 1))
    big = measures[ref_idx].height >= min_height
    cyc = profile in (MotionProfile.IN_PLACE, MotionProfile.LOCKED)
    cl, spread = cluster_scales(images, ref_idx) if big else ([1.0] * len(images), [1.0] * len(images))
    scales: list[float] = []
    reliable: list[bool] = []
    for i, img in enumerate(images):
        if i == ref_idx:
            scales.append(1.0)
            reliable.append(True)
            continue
        area_s = math.sqrt(max(measures[i].area, 1)) / ref_sz
        est = estimate_scale_geometric(img, ref, measures[i], measures[ref_idx], scale_hint=cl[i]) if big else None
        geo_ok = est is not None and est[1] >= 0.72 and 0.5 < est[0] < 2.0
        if geo_ok:
            s_geo = est[0]
            if abs(math.log(s_geo) - math.log(cl[i])) < math.log(1.04):
                scales.append(math.sqrt(s_geo * cl[i]))
                reliable.append(True)
                continue
        if big and cyc and measures[ref_idx].height >= 2 * min_height and spread[i] < 0.04:
            scales.append(cl[i])
            reliable.append(True)
            continue
        scales.append(area_s)
        reliable.append(False)
    return scales, reliable, ref_idx


# --------------------------------------------------------------------------- per-frame features & QA context
@dataclass
class FrameFeatures:
    index: int
    img: np.ndarray
    mask: np.ndarray
    measure: FrameMeasure
    hist: np.ndarray
    phash: np.ndarray
    head_ratio: float
    n_components: int
    holes: int

    @property
    def area(self) -> int:
        return self.measure.area

    @property
    def empty(self) -> bool:
        return self.measure.area == 0


def frame_features(i: int, img: np.ndarray, anchor_mode: AnchorMode) -> FrameFeatures:
    mask = alpha_mask(img)
    meas = measure(img, anchor_mode)
    hist = lab_hist(img, mask)
    mask_area = int(mask.sum())

    lab8, n8 = ndimage.label(mask, structure=np.ones((3, 3), dtype=np.int8))
    areas = np.bincount(lab8.ravel())[1:] if n8 > 0 else np.zeros(0, dtype=np.int64)
    big = int((areas >= max(4, mask_area * 0.01)).sum())

    inv = ~mask
    hl, nh = ndimage.label(inv)  # 4-connectivity (matches cv2 connectivity=4)
    border = set(np.unique(np.concatenate([hl[0], hl[-1], hl[:, 0], hl[:, -1]])).tolist())
    h_areas = np.bincount(hl.ravel()) if nh > 0 else np.zeros(1, dtype=np.int64)
    holes = sum(1 for k in range(1, nh + 1) if k not in border and int(h_areas[k]) >= 3)

    b = meas.bbox
    head_ratio = 0.0
    if b is not None and mask_area > 10:
        _x0, y0, _x1, y1 = b
        h = y1 - y0
        top = mask[y0 : y0 + max(1, int(h * 0.18))]
        head_w = int(top.any(axis=0).sum())
        head_ratio = float(head_w / math.sqrt(mask_area))

    return FrameFeatures(
        index=i,
        img=img,
        mask=mask,
        measure=meas,
        hist=hist,
        phash=phash(img),
        head_ratio=head_ratio,
        n_components=big,
        holes=holes,
    )


@dataclass
class QAContext:
    spec: ClipSpec
    finals: list[np.ndarray]
    feats: list[FrameFeatures]
    raw_feats: list[FrameFeatures]
    profile: MotionProfile
    pivot: tuple[float, float]          # normalized (0..1, 0..1)
    pivot_inferred: bool
    canvas_w: int
    canvas_h: int
    energies: list[float]
    loop_energy: float | None
    tol_px: float
    median_h: float
    issues: list[Issue] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    @property
    def n(self) -> int:
        return len(self.finals)

    def pivot_px(self) -> tuple[float, float]:
        return self.pivot[0] * self.canvas_w, self.pivot[1] * self.canvas_h

    def add(self, code: str, frames: Iterable[int], severity: float, message: str,
            low_confidence: bool = False, **data) -> None:
        if self.spec.checks is not None and code not in self.spec.checks:
            return
        frame_list = sorted({int(f) for f in frames})
        if frame_list or code in ("pivot_drift", "grounding"):
            self.issues.append(
                Issue(code, frame_list, float(np.clip(severity, 0.05, 1.0)), message,
                      data=data, low_confidence=low_confidence)
            )

    def ok(self) -> list[int]:
        return [f.index for f in self.feats if not f.empty]


Detector = Callable[[QAContext], None]
DETECTORS: list[Detector] = []


def detector(fn: Detector) -> Detector:
    DETECTORS.append(fn)
    return fn


# --------------------------------------------------------------------------- P0 & P1 detectors (exact 14 checks)
@detector
def d_position_and_pivot(c: QAContext) -> None:
    prof = c.profile
    idx = c.ok()
    if len(idx) < 2:
        return
    ax = np.array([c.feats[i].measure.anchor[0] for i in idx], dtype=np.float64)
    raw_ax = np.array([c.raw_feats[i].measure.anchor[0] for i in idx], dtype=np.float64)
    c.metrics["raw_anchor_x_range"] = round(float(raw_ax.max() - raw_ax.min()), 2)
    c.metrics["final_anchor_x_range"] = round(float(ax.max() - ax.min()), 2)
    px, _py = c.pivot_px()
    if c.spec.snap:
        px = round(px)
    if prof in (MotionProfile.IN_PLACE, MotionProfile.LOCKED, MotionProfile.VERTICAL_ARC):
        dev = ax - np.median(ax)
        bad = [i for i, d in zip(idx, dev) if abs(d) > c.tol_px]
        if bad:
            c.add(
                "position_drift", bad, float(np.abs(dev).max() / (4 * c.tol_px)),
                f"Body anchor moves {np.abs(dev).max():.1f}px horizontally (tolerance {c.tol_px:.1f}px).",
            )
        if not c.pivot_inferred:
            off = float(np.median(ax) - px)
            if abs(off) > max(1.0, c.tol_px):
                c.add(
                    "pivot_drift", idx, abs(off) / (4 * c.tol_px),
                    f"Anchor sits {off:+.1f}px from the pivot X.",
                )
    else:  # FREE: high-frequency residual only
        if len(idx) >= 5:
            d2 = np.abs(np.diff(ax, 2))
            z = robust_z(d2)
            bad = [idx[i + 1] for i, v in enumerate(d2) if v > 6 * c.tol_px and z[i] > 4]
            if bad:
                c.add(
                    "position_drift", bad, float(d2.max() / (8 * c.tol_px)),
                    "Abrupt horizontal displacement not explained by the motion.",
                )
    if c.spec.frame_pivots:
        overrides = [
            i
            for i, fp in enumerate(c.spec.frame_pivots)
            if fp is not None
            and (
                abs(fp[0] - c.pivot[0]) * c.canvas_w > 1.0
                or abs(fp[1] - c.pivot[1]) * c.canvas_h > 1.0
            )
        ]
        if overrides:
            c.add("pivot_drift", overrides, 0.5, "These frames override the animation pivot with a different point.")


@detector
def d_ground(c: QAContext) -> None:
    idx = c.ok()
    if len(idx) < 2:
        return
    gy = np.array([c.feats[i].measure.ground_y for i in idx], dtype=np.float64)
    raw_gy = np.array([c.raw_feats[i].measure.ground_y for i in idx], dtype=np.float64)
    c.metrics["raw_ground_range"] = round(float(raw_gy.max() - raw_gy.min()), 2)
    c.metrics["final_ground_range"] = round(float(gy.max() - gy.min()), 2)
    prof = c.profile
    if prof == MotionProfile.FREE:
        return
    if prof == MotionProfile.LOCKED and c.spec.anchor_mode not in (
        AnchorMode.GROUND_CONTACT,
        AnchorMode.BBOX_BOTTOM_CENTER,
    ):
        ay = np.array([c.feats[i].measure.anchor[1] for i in idx], dtype=np.float64)
        _px, py = c.pivot_px()
        bad = [i for i, v in zip(idx, ay) if abs(v - py) > max(1.0, c.tol_px)]
        if bad:
            c.add("frame_misalignment", bad, 0.5, "The locked anchor is not on the pivot in these frames.")
        return
    grounded = np.ones(len(idx), dtype=bool)
    if prof == MotionProfile.VERTICAL_ARC:
        grounded = gy >= gy.max() - max(1.0, c.median_h * 0.04)
    g_idx = [i for i, g_flag in zip(idx, grounded) if g_flag]
    g = gy[grounded]
    med = float(np.median(g))
    tol = 0.5 if c.spec.snap else max(1.0, c.tol_px * 0.5)
    bad = [i for i, v in zip(g_idx, g) if abs(v - med) > tol]
    if bad:
        c.add(
            "frame_misalignment", bad, float(np.abs(g - med).max() / (4 * max(tol, 1.0))),
            f"Grounded frames do not share one baseline (spread {g.max() - g.min():.1f}px).",
        )
    if not c.pivot_inferred:
        _px, py = c.pivot_px()
        if c.spec.snap:
            py = round(py)
        if abs(med - py) > max(1.0, tol * 2):
            what = "floats above" if med < py else "sinks below"
            c.add(
                "grounding", g_idx, abs(med - py) / (4 * c.tol_px + 1.0),
                f"Character {what} the ground line by {abs(med - py):.1f}px.",
            )


@detector
def d_scale(c: QAContext) -> None:
    """Apparent size change after accounting for applied scale adjustments."""
    idx = c.ok()
    if len(idx) < 3:
        return
    use_sources = (
        c.spec.source_cells is not None
        and len(c.spec.source_cells) == c.n
        and c.spec.frame_scales is not None
        and len(c.spec.frame_scales) == c.n
    )
    sources = [c.spec.source_cells[i] for i in idx] if use_sources else [c.finals[i] for i in idx]
    sc, rel, _ref = estimate_scales(sources, c.profile)
    applied = [float(c.spec.frame_scales[i]) for i in idx] if (
        c.spec.frame_scales is not None and len(c.spec.frame_scales) == c.n
    ) else [1.0] * len(idx)
    eff = [s * a for s, a in zip(sc, applied)]
    rel_eff = [e for e, r_ in zip(eff, rel) if r_] or eff
    norm = float(np.median(rel_eff))
    if norm <= 1e-9:
        return
    eff = [e / norm for e in eff]
    c.metrics["scale_estimates"] = {str(i + 1): round(v, 3) for i, v in zip(idx, eff)}
    z = robust_z(np.log(np.maximum(eff, 1e-6)))
    posey = c.spec.animation_type in (AnimationType.DEATH, AnimationType.CUSTOM, AnimationType.JUMP)
    bad = []
    for k, i in enumerate(idx):
        dev = abs(math.log(max(eff[k], 1e-6)))
        if rel[k] and dev > math.log(1.07):
            bad.append(i)
        elif not rel[k] and not posey and dev > math.log(1.3) and abs(z[k]) > 3.5:
            bad.append(i)
    weak = [
        i
        for k, i in enumerate(idx)
        if i not in bad
        and not rel[k]
        and not posey
        and abs(math.log(max(eff[k], 1e-6))) > math.log(1.12)
        and abs(z[k]) > 2.5
    ]
    if weak:
        c.add(
            "scale_drift", weak, 0.25,
            "Possible size change (low-confidence estimate: poses differ too much to measure scale reliably). Check visually.",
            low_confidence=True,
        )
    if bad:
        worst = max(abs(math.log(max(eff[idx.index(i)], 1e-6))) for i in bad)
        c.add(
            "scale_drift", bad, float(worst / math.log(1.5)),
            f"Character size differs by up to {100 * (math.exp(worst) - 1):.0f}% between frames.",
        )


@detector
def d_proportion_anatomy(c: QAContext) -> None:
    idx = c.ok()
    if len(idx) < 4:
        return
    hr = np.array([c.feats[i].head_ratio for i in idx], dtype=np.float64)
    if c.spec.animation_type not in CYCLIC:
        hr = np.full(len(idx), float(np.median(hr)))
    z = robust_z(hr)
    med = float(np.median(hr))
    bad = [i for i, v, zz in zip(idx, hr, z) if abs(zz) > 5 and abs(v - med) > 0.4 * med]
    if bad:
        c.add("proportion_drift", bad, 0.5, "Head/body size ratio deviates strongly from the other frames.")
    comps = np.array([c.feats[i].n_components for i in idx], dtype=np.int64)
    holes = np.array([c.feats[i].holes for i in idx], dtype=np.int64)
    mode_c = int(np.bincount(comps).argmax())
    mode_h = int(np.bincount(holes).argmax())
    bad_anat = [i for i, a, h in zip(idx, comps, holes) if a > mode_c + 1 or abs(h - mode_h) >= 3]
    if bad_anat:
        c.add(
            "anatomy_errors", bad_anat, 0.35,
            "Silhouette topology differs (detached or extra parts / unusual gaps). Possible extra/missing limb.",
        )


def _shift(a: np.ndarray, dx: int, dy: int) -> np.ndarray:
    if dx == 0 and dy == 0:
        return a
    fill = -1 if a.dtype.kind == "i" else 0
    out = np.full_like(a, fill)
    h, w = a.shape[:2]
    ys, yd = (slice(0, h - dy), slice(dy, h)) if dy >= 0 else (slice(-dy, h), slice(0, h + dy))
    xs, xd = (slice(0, w - dx), slice(dx, w)) if dx >= 0 else (slice(-dx, w), slice(0, w + dx))
    if abs(dx) < w and abs(dy) < h:
        out[yd, xd] = a[ys, xs]
    return out


def _pair_novelty(masks: list[np.ndarray], i: int, radius: int, loop: bool) -> float:
    n = len(masks)
    a, b = ((i - 1) % n, (i + 1) % n) if loop else (i - 1, i + 1)
    if a < 0 or b >= n:
        return 1.0
    return 0.5 * (
        structure_residual([masks[a], masks[b]], 1, radius, False)[0]
        + structure_residual([masks[b], masks[a]], 1, radius, False)[0]
    )


@detector
def d_structure(c: QAContext) -> None:
    """Parts that appear (extra limbs, deformations) or vanish relative to both neighbours."""
    idx = c.ok()
    if len(idx) < 4:
        return
    masks = [f.mask for f in c.feats]
    rad = max(2, int(round(0.06 * c.median_h)))
    torsos = [f.measure.torso for f in c.feats]

    def centred(seq: list[np.ndarray], i: int) -> list[np.ndarray]:
        out = []
        for j, a in enumerate(seq):
            dx = int(round(torsos[i][0] - torsos[j][0])) if not c.feats[j].empty else 0
            dy = int(round(torsos[i][1] - torsos[j][1])) if not c.feats[j].empty else 0
            out.append(_shift(a, dx, dy))
        return out

    res = np.array([structure_residual(centred(masks, i), i, rad, c.spec.loop) for i in range(c.n)], dtype=np.float64)
    nov, mis = res[:, 0], res[:, 1]
    c.metrics["novel_mass"] = [round(float(v), 3) for v in nov]
    c.metrics["missing_mass"] = [round(float(v), 3) for v in mis]
    mn, mm = float(np.median(nov[idx])), float(np.median(mis[idx]))
    head = np.array([c.feats[i].head_ratio for i in range(c.n)], dtype=np.float64)
    hmed = float(np.median(head[idx]))
    for i in idx:
        dn = nov[i] - mn
        head_off = abs(head[i] - hmed) > 0.4 * hmed
        if head_off and c.spec.animation_type in CYCLIC:
            continue
        twin = (i + c.n // 2) % c.n if (c.spec.loop and c.spec.animation_type in CYCLIC and c.n % 2 == 0) else None
        extreme = twin is not None and nov[twin] > 0.5 * nov[i]
        dm = mis[i] - mm
        twin_mis = twin is not None and mis[twin] > 0.5 * mis[i]
        if dm > 0.3 and not twin_mis and _pair_novelty(masks, i, rad, c.spec.loop) < 0.5 * mis[i]:
            c.add(
                "anatomy_errors", [i], min(1.0, dm * 2),
                f"{100 * mis[i]:.0f}% of the body both neighbours share is missing here (missing or cut limb?).",
                low_confidence=True,
            )
            continue
        if dn > 0.08 and not extreme and _pair_novelty(masks, i, rad, c.spec.loop) < 0.5 * nov[i]:
            c.add(
                "anatomy_errors", [i], min(1.0, dn * 4),
                f"{100 * nov[i]:.0f}% of this frame is parts that exist in neither neighbour (extra or deformed limb).",
            )


@detector
def d_temporal(c: QAContext) -> None:
    e = np.array(c.energies, dtype=np.float64)
    if len(e) < 2:
        return
    med = float(np.median(e if c.loop_energy is None or not c.spec.loop else np.append(e, c.loop_energy)))
    c.metrics["motion_energy"] = [round(float(v), 4) for v in e]
    loop_e = c.loop_energy if c.spec.loop else None

    def step(k: int) -> float | None:
        if 0 <= k < len(e):
            return float(e[k])
        return loop_e

    if len(e) >= 3:
        paired: set[int] = set()
        for i in range(len(e) - 1):
            outer = [v for v in (step(i - 1), step(i + 2)) if v is not None]
            if (
                outer
                and min(e[i], e[i + 1]) > 2.2 * max(outer)
                and min(e[i], e[i + 1]) > med + 0.05
                and max(e[i], e[i + 1]) < 1.8 * min(e[i], e[i + 1])
            ):
                paired |= {i, i + 1}
                c.add(
                    "temporal_incoherence", [i + 1], min(1.0, (e[i] / max(med, 1e-3)) / 6),
                    f"Frame {i + 2} does not fit between its neighbours (both of its steps are "
                    f"{e[i] / max(med, 1e-4):.1f}x a typical step).",
                )
        for i, v in enumerate(e):
            if i in paired:
                continue
            neigh = [x for x in (step(i - 1), step(i + 1)) if x is not None]
            if neigh and v > 2.2 * max(neigh) and v > max(med + 0.05, 1.8 * med):
                c.add(
                    "temporal_incoherence", [i, i + 1], min(1.0, (v / max(med, 1e-3)) / 6),
                    f"Frames {i + 1}->{i + 2} change {v / max(med, 1e-4):.1f}x more than a typical step.",
                )
    if c.spec.loop and c.loop_energy is not None and c.n >= 3:
        le = c.loop_energy
        c.metrics["loop_energy"] = round(float(le), 4)
        if le > 1.8 * max(e[-1], e[0]) and le > med + 0.04:
            c.add(
                "broken_loop", [c.n - 1, 0], min(1.0, le / max(med, 1e-3) / 6),
                f"Last->first transition is {le / max(med, 1e-4):.1f}x a normal step (visible jump on loop).",
            )
        elif le < 0.12 * med and hamming(c.feats[-1].phash, c.feats[0].phash) <= 3:
            c.add(
                "broken_loop", [c.n - 1], 0.5,
                "Last frame repeats the first: the loop will stutter (remove the last frame).",
            )


@detector
def d_clipping(c: QAContext) -> None:
    bad = []
    for i, img in enumerate(c.finals):
        a = img[:, :, 3] > ALPHA_ON
        if a[0].any() or a[-1].any() or a[:, 0].any() or a[:, -1].any():
            bad.append(i)
    if bad:
        c.add("clipping", bad, 0.9, "Character touches the frame edge and is cut off.")
    if c.spec.source_cells:
        src_bad = []
        for i, cell in enumerate(c.spec.source_cells):
            if cell is None:
                continue
            a = cell[:, :, 3] > ALPHA_ON
            edges = sum(bool(x) for x in (a[0].any(), a[-1].any(), a[:, 0].any(), a[:, -1].any()))
            if a.any() and 1 <= edges <= 3:  # all four edges = tight crop, not a cut
                src_bad.append(i)
        if src_bad:
            c.add(
                "clipping", src_bad, 0.7,
                "The generated pose seems cut by its sheet cell (source touches the cell edge).",
                low_confidence=not c.spec.sheet_sourced,
            )


@detector
def d_missing_duplicate(c: QAContext) -> None:
    areas = np.array([float(f.mask.sum()) for f in c.feats], dtype=np.float64)
    if areas.size == 0:
        return
    med = float(np.median(areas[areas > 0])) if (areas > 0).any() else 0.0
    missing = [i for i, a in enumerate(areas) if a < 0.25 * med or a == 0]
    if missing:
        c.add("missing_duplicate_frames", missing, 1.0, "Frame is empty or nearly empty (missing pose).")
    e = c.energies
    if len(e) >= 2:
        med_e = float(np.median(e))
        dup = [
            i
            for i, v in enumerate(e)
            if (v < 1e-4 or (v < 0.1 * med_e and hamming(c.feats[i].phash, c.feats[i + 1].phash) <= 2))
            and areas[i] > 0
        ]
        for i in dup:
            c.add("missing_duplicate_frames", [i + 1], 0.7, f"Frame {i + 2} duplicates frame {i + 1}.")


@detector
def d_identity(c: QAContext) -> None:
    idx = c.ok()
    if len(idx) < 2:
        return
    hists = np.array([c.feats[i].hist for i in idx], dtype=np.float32)
    med_hist = np.median(hists, axis=0)
    sim_med = np.array([hist_similarity(h, med_hist) for h in hists], dtype=np.float64)
    c.metrics["identity_similarity"] = [round(float(v), 3) for v in sim_med]
    z = robust_z(sim_med)
    m = float(np.median(sim_med))
    bad = [i for i, s, zz in zip(idx, sim_med, z) if (zz < -4 and s < m - 0.15) or s < 0.4]
    if bad:
        c.add(
            "identity_drift", bad, float(1.0 - min(sim_med[idx.index(i)] for i in bad)),
            "Colours/design of these frames differ from the rest of the animation.",
        )
    if c.spec.reference is not None:
        ref = to_rgba_array(c.spec.reference)
        rm = alpha_mask(ref)
        if rm.any():
            rh = lab_hist(ref, rm)
            sim_ref = np.array([hist_similarity(h, rh) for h in hists], dtype=np.float64)
            c.metrics["reference_similarity"] = [round(float(v), 3) for v in sim_ref]
            if float(np.median(sim_ref)) < 0.5:
                c.add(
                    "identity_drift", idx, 0.6,
                    f"The whole animation drifts from the master reference colours (similarity {np.median(sim_ref):.2f}).",
                )


@detector
def d_feet_jitter(c: QAContext) -> None:
    idx = c.ok()
    if len(idx) < 5 or c.spec.animation_type not in CYCLIC | {AnimationType.CUSTOM}:
        return
    h_med = c.median_h
    top = np.array([c.feats[i].measure.bbox[1] for i in idx], dtype=np.float64)
    tol = max(1.5, 0.035 * h_med)
    seq = np.concatenate([top[-1:], top, top[:1]]) if c.spec.loop else top
    d2 = np.abs(np.diff(seq, 2))
    offs = 0 if c.spec.loop else 1
    z = robust_z(d2)
    lim = 1.8 * max(float(np.median(d2)), tol)
    bad = [
        idx[(k + offs) % len(idx)]
        for k, (v, zz) in enumerate(zip(d2, z))
        if (v > 3 * tol and zz > 3.5) or (v > 4 * tol and v > lim)
    ]
    if bad:
        c.add("jitter", bad, min(1.0, float(d2.max()) / (6 * tol)), "Body shakes up/down without a motion reason.")
    if c.spec.animation_type in (AnimationType.WALK, AnimationType.RUN):
        contacts = [contact_feet(c.finals[i]) for i in range(c.n)]
        disp: list[tuple[int, float]] = []
        for k in range(c.n - 1 + int(c.spec.loop)):
            a, b = k, (k + 1) % c.n
            ca, cb = contacts[a], contacts[b]
            if not ca or not cb:
                continue
            if len(ca) == len(cb):
                ds = [xb - xa for xa, xb in zip(sorted(ca), sorted(cb))]
                disp += [(b, float(d)) for d in ds if abs(d) <= 0.25 * h_med]
            else:
                d = float(np.mean(cb) - np.mean(ca))
                if abs(d) <= 0.15 * h_med:
                    disp.append((b, d))
        if len(disp) >= 4:
            ds_arr = np.array([d for _, d in disp], dtype=np.float64)
            m = float(np.median(ds_arr))
            lim_f = max(3.0, 0.09 * h_med)
            out = [(b, d - m) for b, d in disp if abs(d - m) > lim_f]
            outl = {b for b, r in out for b2, r2 in out if b2 == (b + 1) % c.n and r * r2 < 0}
            bad_feet = sorted(outl or {b for b, _ in out})
            c.metrics["planted_foot_steps"] = [round(d, 1) for _, d in disp]
            if bad_feet:
                c.add(
                    "foot_sliding", bad_feet, 0.4,
                    "A planted foot moves across the ground differently from the other steps (sliding).",
                )


# --------------------------------------------------------------------------- runner & reporting
def analyze(spec: ClipSpec, detectors: Sequence[Detector] | None = None) -> QAReport:
    """Run the 14 deterministic QA validations on a ``ClipSpec``."""
    report = QAReport(spec.name, len(spec.frames))
    if not spec.frames:
        return report
    finals = [to_rgba_array(f) for f in spec.frames]
    canvas_h, canvas_w = finals[0].shape[:2]
    mode = spec.anchor_mode
    profile = spec.motion_profile or default_motion_profile(spec.animation_type)
    feats = [frame_features(i, img, mode) for i, img in enumerate(finals)]
    if spec.raw_frames and len(spec.raw_frames) == len(finals):
        raw_feats = [frame_features(i, to_rgba_array(img), mode) for i, img in enumerate(spec.raw_frames)]
    else:
        raw_feats = feats

    hs = [f.measure.height for f in feats if not f.empty]
    median_h = float(np.median(hs)) if hs else float(canvas_h)
    tol = max(1.0, 0.03 * median_h)

    if spec.pivot is not None:
        pivot = (float(spec.pivot[0]), float(spec.pivot[1]))
        pivot_inferred = False
    else:
        ok_feats = [f for f in feats if not f.empty]
        if ok_feats:
            ax_med = float(np.median([f.measure.anchor[0] for f in ok_feats]))
            gy_med = float(np.median([f.measure.ground_y for f in ok_feats]))
            pivot = (ax_med / max(canvas_w, 1), gy_med / max(canvas_h, 1))
        else:
            pivot = (0.5, 0.9)
        pivot_inferred = True

    energies = [motion_energy(finals[i], finals[i + 1]) for i in range(len(finals) - 1)]
    loop_e = motion_energy(finals[-1], finals[0]) if len(finals) > 2 else None
    source_cells = [to_rgba_array(cell) if cell is not None else None for cell in spec.source_cells] if spec.source_cells else None
    norm_spec = ClipSpec(
        name=spec.name,
        frames=finals,
        animation_type=spec.animation_type,
        loop=spec.loop,
        pivot=pivot,
        frame_pivots=spec.frame_pivots,
        anchor_mode=mode,
        motion_profile=profile,
        snap=spec.snap,
        reference=to_rgba_array(spec.reference) if spec.reference is not None else None,
        source_cells=source_cells,
        frame_scales=spec.frame_scales,
        sheet_sourced=spec.sheet_sourced,
        raw_frames=spec.raw_frames,
        checks=set(spec.checks) if spec.checks is not None else None,
    )
    ctx = QAContext(
        spec=norm_spec,
        finals=finals,
        feats=feats,
        raw_feats=raw_feats,
        profile=profile,
        pivot=pivot,
        pivot_inferred=pivot_inferred,
        canvas_w=canvas_w,
        canvas_h=canvas_h,
        energies=energies,
        loop_energy=loop_e,
        tol_px=tol,
        median_h=median_h,
    )
    ctx.metrics["animation_type"] = norm_spec.animation_type.value
    ctx.metrics["motion_profile"] = profile.value
    ctx.metrics["anchor_mode"] = mode.value
    ctx.metrics["loop"] = bool(norm_spec.loop)
    ctx.metrics["pivot"] = [round(pivot[0], 6), round(pivot[1], 6)]
    if pivot_inferred:
        ctx.metrics["pivot_inferred"] = True

    for det in detectors or DETECTORS:
        try:
            det(ctx)
        except Exception as exc:  # noqa: BLE001 - a broken detector must never abort the report
            ctx.metrics.setdefault("detector_errors", []).append(f"{det.__name__}: {exc}")

    report.issues = ctx.issues
    report.metrics = ctx.metrics
    return report


def build_bundle(reports: dict[str, QAReport], existing: dict | None = None) -> dict:
    """Build (or merge into) a standardized ``qa-report.json`` dictionary."""
    clips = dict((existing or {}).get("clips") or {})
    for key, rep in reports.items():
        clips[key] = rep.to_dict()
    total_p0 = sum(c.get("counts", {}).get("P0", 0) for c in clips.values())
    total_p1 = sum(c.get("counts", {}).get("P1", 0) for c in clips.values())
    blocking = sum(1 for c in clips.values() if c.get("blocking"))
    clean = sum(1 for c in clips.values() if not c.get("issues"))
    return {
        "schema": "spritecast-qa/v1",
        "summary": {
            "clips": len(clips),
            "clean": clean,
            "blocking_clips": blocking,
            "counts": {"P0": total_p0, "P1": total_p1},
        },
        "clips": dict(sorted(clips.items())),
    }


def save_qa_report(path: Path, reports: dict[str, QAReport], merge: bool = False) -> dict:
    """Write ``qa-report.json`` atomically (optionally merging with an existing report)."""
    path = Path(path)
    existing = None
    if merge and path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
    bundle = build_bundle(reports, existing=existing)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(bundle, indent=2, default=float) + "\n", encoding="utf-8")
    tmp.replace(path)
    return bundle


def format_clip_line(report: QAReport) -> str:
    """Single-line terminal summary for one clip."""
    c = report.counts()
    if not report.issues:
        return f"QA {report.animation}: OK (0 P0, 0 P1)"
    tags = []
    for issue in sorted(report.issues, key=lambda x: (x.priority.value, -x.severity, x.code)):
        frames = ",".join(str(f + 1) for f in issue.frames) if issue.frames else "all"
        lc = "?" if issue.low_confidence else ""
        tags.append(f"{issue.priority.value}{lc}:{issue.code}[{frames}]")
    return f"QA {report.animation}: {c['P0']} P0, {c['P1']} P1 ({'; '.join(tags)})"


def format_report(report: QAReport) -> str:
    """Multi-line detailed terminal report for one clip."""
    c = report.counts()
    status = "BLOCKED" if report.has_blockers() else ("WARN" if report.issues else "OK")
    lines = [f"{report.animation} ({report.frame_count} frames) — {status}: {c['P0']} P0, {c['P1']} P1"]
    for issue in sorted(report.issues, key=lambda x: (x.priority.value, -x.severity, x.code)):
        p = issue.problem
        frames = ",".join(str(f + 1) for f in issue.frames) if issue.frames else "all"
        lc = " [low-confidence]" if issue.low_confidence else ""
        lines.append(f"  [{p.priority.value}] {p.code} (frames {frames}, sev {issue.severity:.2f}){lc}: {issue.message}")
    return "\n".join(lines)


def format_summary(reports: dict[str, QAReport], report_path: Path | None = None) -> str:
    """Aggregate summary line across multiple clips."""
    bundle = build_bundle(reports)
    s = bundle["summary"]
    tail = f" -> {report_path}" if report_path else ""
    return (
        f"QA summary: {s['clean']}/{s['clips']} clips clean, "
        f"{s['blocking_clips']} blocking clip(s) "
        f"({s['counts']['P0']} P0, {s['counts']['P1']} P1){tail}"
    )
