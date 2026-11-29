"""Cut keyed reference sheets into SpriteCast strips and animated GIFs."""
import json
from math import isclose
from pathlib import Path
from statistics import median
import tempfile

from PIL import Image, ImageChops, ImageDraw, ImageFilter

FACINGS = {'N': 'north', 'E': 'east', 'S': 'south', 'W': 'west'}
TRANSPARENT = 255
COLS, ROWS = 4, 2
# The game's camera: 45 degrees down, oblique (screen x = world x, screen y = world y - height), so the floor and the
# height both show at the same pixels a metre - PPM by default.
CAMERA = {'projection': 'oblique', 'pitch': 45}
PPM = 96


def white_matte(red, green, blue, alpha):
    white = ImageChops.darker(red, ImageChops.darker(green, blue))
    w, h = white.size
    borders = ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h))
    brightness = min(white.crop(border).getextrema()[0] for border in borders)
    if brightness < 245 or any(alpha.crop(border).getextrema()[0] < 64 for border in borders):
        return None
    chroma = ImageChops.subtract(ImageChops.lighter(red, ImageChops.lighter(green, blue)), white)
    near_white = white.point(lambda value: 255 if value >= brightness - 5 else 0)
    neutral = chroma.point(lambda value: 255 if value <= 8 else 0)
    paper = ImageChops.multiply(near_white, neutral)
    pale = white.point(lambda value: 255 if value >= brightness - 24 else 0)
    soft = alpha.point(lambda value: 255 if value < 233 else 0)
    fringe = ImageChops.multiply(pale, chroma.point(lambda value: 255 if value <= 20 else 0))
    paper = ImageChops.lighter(paper, ImageChops.multiply(fringe, soft))
    if not all(paper.getpixel(corner) for corner in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))):
        return None
    ImageDraw.floodfill(paper, (0, 0), 128)
    keep = paper.point(lambda value: 0 if value == 128 else 255)
    return ImageChops.multiply(alpha, keep)


def key(image):
    rgba = image.convert('RGBA')
    red, green, blue, alpha = rgba.split()
    white_alpha = white_matte(red, green, blue, alpha)
    if white_alpha is not None:
        rgba.putalpha(white_alpha)
        return rgba
    if alpha.getextrema()[0] < 64:
        return rgba
    strength = ImageChops.subtract(ImageChops.darker(red, blue), green)
    # The reference suits can contain lavender and purple; key only stronger magenta.
    magenta = strength.point(lambda value: min(255, max(0, (value - 63) * 4)))
    rgba.putalpha(ImageChops.invert(magenta))
    rgba.info['spritecast_magenta_matte'] = True
    return rgba


def remove_matte_spill(sprite, max_magenta):
    red, green, blue, alpha = sprite.split()
    edge = ImageChops.subtract(alpha, alpha.filter(ImageFilter.MinFilter(5)))
    edge = edge.point(lambda value: 255 if value else 0)
    strength = ImageChops.subtract(ImageChops.darker(red, blue), green)
    excess = strength.point(lambda value: max(0, value - max_magenta))
    spill = ImageChops.multiply(edge, excess)
    return Image.merge('RGBA', (ImageChops.subtract(red, spill), green, ImageChops.subtract(blue, spill), alpha))


def remove_alpha_haze(alpha):
    width, height = alpha.size
    borders = ((0, 0, width, 1), (0, height - 1, width, height), (0, 0, 1, height),
               (width - 1, 0, width, height))
    border_alpha = max(alpha.crop(border).getextrema()[1] for border in borders)
    if not 4 <= border_alpha < 64:
        return alpha
    # Keep the sprite's opaque and antialiased detail while clearing distant low-alpha paper.
    support = alpha.point(lambda value: 255 if value >= 64 else 0).filter(ImageFilter.MaxFilter(9))
    return ImageChops.multiply(alpha, support)


def extract(path, cols=COLS, rows=ROWS):
    with Image.open(path) as sheet:
        sheet = key(sheet)
    width, height = sheet.size
    frames = []
    for row in range(rows):
        for col in range(cols):
            frame = sheet.crop((round(col * width / cols), round(row * height / rows),
                                round((col + 1) * width / cols), round((row + 1) * height / rows)))
            alpha = frame.getchannel('A')
            if not frame.info.get('spritecast_magenta_matte'):
                alpha = remove_alpha_haze(alpha)
                frame.putalpha(alpha)
            box = alpha.point(lambda value: 255 if value >= 160 else 0).getbbox()
            if not box:
                raise ValueError(f'{path.name}: empty cell at row {row + 1}, column {col + 1}')
            visible = alpha.point(lambda value: 255 if value >= 16 else 0).getbbox()
            if visible[0] == 0 or visible[1] == 0 or visible[2] == frame.width or visible[3] == frame.height:
                raise ValueError(f'{path.name}: figure or background crosses row {row + 1}, column {col + 1}')
            frames.append((frame, box))
    return frames


def head_center_x(frame, box):
    left, top, right, bottom = box
    band = frame.getchannel('A').crop((left, top, right, top + max(1, (bottom - top) // 4)))
    columns = band.resize((band.width, 1), Image.Resampling.BOX).tobytes()
    weight = sum(columns)
    return left + sum((x + .5) * value for x, value in enumerate(columns)) / weight if weight else (left + right) / 2


def fit(frames, reference, action, ppm, height_m, register_x=False):
    """the drawn frames on the reference's canvas: the standing figure height_m metres tall at ppm px a metre (the
    camera's scale for the floor and the height alike), its middle and soles where the reference has them"""
    ref_box = reference.getchannel('A').getbbox()
    if ref_box is None:
        raise ValueError('Reference sprite is empty')
    left, top, right, bottom = ref_box
    width, height = reference.size
    boxes = [box for _, box in frames]
    # The foam plume can extend the action's silhouette, so align to the neutral poses.
    if action == 'extinguish-fire':
        boxes = [boxes[0], boxes[1], boxes[-1]]
    source_height = median(box[3] - box[1] for box in boxes)
    source_x = median((box[0] + box[2]) / 2 for box in boxes)
    source_y = median(box[3] for box in boxes)
    scale = ppm * height_m / source_height
    x_offset, y_offset = (left + right) / 2 - source_x * scale, bottom - source_y * scale
    centers = [head_center_x(frame, box) for frame, box in frames] if register_x else [source_x] * len(frames)
    center_x = median(centers)
    red, green, blue, alpha = reference.split()
    reference_magenta = ImageChops.subtract(ImageChops.darker(red, blue), green)
    opaque = alpha.point(lambda value: 255 if value >= 224 else 0)
    max_magenta = ImageChops.multiply(reference_magenta, opaque).getextrema()[1] + 4
    result = []
    for (frame, box), x in zip(frames, centers):
        registered_x = x_offset - (x - center_x) * scale
        if (registered_x + box[0] * scale < 0 or y_offset + box[1] * scale < 0
                or registered_x + box[2] * scale > width or y_offset + box[3] * scale > height):
            raise ValueError(f'At {ppm:g} px/m a {height_m:g} m figure exceeds the {width}x{height} reference canvas')
        sprite = frame.transform(reference.size, Image.Transform.AFFINE,
                                 (1 / scale, 0, -registered_x / scale, 0, 1 / scale, -y_offset / scale),
                                 resample=Image.Resampling.BICUBIC)
        sprite.putalpha(sprite.getchannel('A').point(lambda value: value if value >= 4 else 0))
        result.append(remove_matte_spill(sprite, max_magenta) if frame.info.get('spritecast_magenta_matte') else sprite)
    return result


def gif_frame(image):
    indexed = image.convert('RGB').quantize(colors=255, dither=Image.Dither.NONE)
    transparent = image.getchannel('A').point(lambda value: 255 if value < 112 else 0)
    indexed.paste(TRANSPARENT, mask=transparent)
    indexed.info['transparency'] = TRANSPARENT
    return indexed


def save_gif(path, images, fps, loop):
    frames = [gif_frame(image) for image in images]
    durations = [
        10 * (round((i + 1) * 100 / fps) - round(i * 100 / fps))
        for i in range(len(frames))
    ]
    playback = {'loop': 0} if loop else {}
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations,
                   transparency=TRANSPARENT, disposal=2, optimize=False, **playback)


def save_strip(path, images):
    width, height = images[0].size
    strip = Image.new('RGBA', (width * len(images), height))
    for index, image in enumerate(images):
        strip.paste(image, (index * width, 0))
    strip.save(path)


def _load_qa():
    try:
        import qa
        return qa
    except ImportError:
        return None


def pack(references, output, jobs, clips, ppm=PPM, height_m=1.8, register_x=False, strict=False):
    destination = output / 'out'
    destination.mkdir(parents=True, exist_ok=True)
    originals = {}
    for facing in FACINGS:
        with Image.open(references / f'{facing}.png') as source:
            originals[facing] = source.convert('RGBA')
    sizes = {original.size for original in originals.values()}
    if len(sizes) != 1:
        raise SystemExit('The four references must share the same canvas size')
    frame = list(sizes.pop())
    boxes = [original.getchannel('A').getbbox() for original in originals.values()]
    if any(box is None for box in boxes):
        raise SystemExit('A reference is fully transparent')
    anchor = [0.5, round(median(box[3] for box in boxes) / frame[1], 6)]
    camera = {**CAMERA, 'ppm': ppm}
    fresh = {'frame': frame, 'anchor': anchor, 'fps': 10, 'camera': camera, 'height_m': height_m, 'actions': {}}
    metadata_path = destination / 'character.json'
    metadata = json.loads(metadata_path.read_text(encoding='utf-8')) if metadata_path.is_file() else fresh
    # Different shell number formatting can round the same scale by a few places.
    old_camera = metadata.get('camera', {})
    reset_metadata = (
        metadata.get('frame') != frame or metadata.get('anchor') != anchor
        or any(old_camera.get(k) != CAMERA[k] for k in CAMERA)
        or not isclose(old_camera.get('ppm', 0), ppm, rel_tol=1e-9)
        or not isclose(metadata.get('height_m', 0), height_m, rel_tol=1e-9)
    )
    if reset_metadata:
        metadata = fresh
    qa_mod = _load_qa()
    if qa_mod is None and strict:
        raise SystemExit('QA validation with --strict requires numpy and scipy (run skills/spritecast/scripts/doctor.py --fix)')
    qa_reports = {}
    failures = []
    for action, facing in jobs:
        name = f'{action}-{facing}'
        try:
            fps, loop, (cols, rows), _ = clips[action]
            extracted = extract(output / 'sheets' / f'{name}.png', cols, rows)
            packed = fit(extracted, originals[facing], action, ppm, height_m, register_x)
            with tempfile.TemporaryDirectory(dir=destination) as staging:
                strip_file, gif_file = Path(staging) / f'{name}.png', Path(staging) / f'{name}.gif'
                save_strip(strip_file, packed)
                save_gif(gif_file, packed, fps, loop)
                with Image.open(gif_file) as gif:
                    if gif.n_frames != cols * rows:
                        raise ValueError(f'GIF contains {gif.n_frames} frames, expected {cols * rows}')
                strip_file.replace(destination / strip_file.name)
                gif_file.replace(destination / gif_file.name)
            entry = metadata['actions'].setdefault(
                action, {'frame': frame, 'anchor': anchor, 'fps': fps, 'loop': loop, 'strips': {}}
            )
            entry['strips'][FACINGS[facing]] = strip_file.name
            entry['frames'] = cols * rows
            if qa_mod is not None:
                report = qa_mod.analyze(qa_mod.ClipSpec(
                    name=name,
                    frames=[qa_mod.to_rgba_array(im) for im in packed],
                    animation_type=qa_mod.infer_animation_type(action),
                    loop=loop,
                    pivot=tuple(anchor),
                    reference=qa_mod.to_rgba_array(originals[facing]),
                    source_cells=[qa_mod.to_rgba_array(cell) for cell, _ in extracted],
                    sheet_sourced=True,
                ))
                qa_reports[name] = report
                print(f'Packed: {name} | {qa_mod.format_clip_line(report)}', flush=True)
            else:
                print(f'Packed: {name}', flush=True)
        except (OSError, ValueError) as error:
            failures.append(f'{name}: {error}')
    if metadata['actions']:
        with tempfile.TemporaryDirectory(dir=destination) as staging:
            pending = Path(staging) / metadata_path.name
            pending.write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
            pending.replace(metadata_path)
    if qa_mod is not None and qa_reports:
        qa_path = destination / 'qa-report.json'
        qa_mod.save_qa_report(qa_path, qa_reports, merge=not reset_metadata)
        print(qa_mod.format_summary(qa_reports, qa_path), flush=True)
    elif qa_mod is None and jobs and not failures:
        print('QA skipped: install numpy and scipy (requirements.txt) to run animation validations.', flush=True)
    if failures:
        raise SystemExit('\n'.join(failures))
    if strict and qa_mod is not None:
        blocked = [k for k, r in qa_reports.items() if r.has_blockers()]
        if blocked:
            raise SystemExit(f'QA --strict failed: blocking P0 issues in {", ".join(sorted(blocked))} (see {destination / "qa-report.json"})')
