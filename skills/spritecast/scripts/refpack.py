"""Cut keyed reference sheets into SpriteCast strips and animated GIFs."""
import json
from pathlib import Path
from statistics import median
import tempfile

from PIL import Image, ImageChops

FACINGS = {'N': 'north', 'E': 'east', 'S': 'south', 'W': 'west'}
TRANSPARENT = 255
COLS, ROWS = 4, 2
# The game's camera: 45 degrees down, oblique (screen x = world x, screen y = world y - height), so the floor and the
# height both show at the same pixels a metre - PPM by default.
CAMERA = {'projection': 'oblique', 'pitch': 45}
PPM = 96


def key(image):
    rgba = image.convert('RGBA')
    red, green, blue, alpha = rgba.split()
    if alpha.getextrema()[0] == 0:
        return rgba
    strength = ImageChops.subtract(ImageChops.darker(red, blue), green)
    magenta = strength.point(lambda value: min(255, max(0, (value - 18) * 5)))
    rgba.putalpha(ImageChops.invert(magenta))
    return rgba


def extract(path):
    with Image.open(path) as sheet:
        sheet = key(sheet)
    width, height = sheet.size
    frames = []
    for row in range(ROWS):
        for col in range(COLS):
            frame = sheet.crop((round(col * width / COLS), round(row * height / ROWS),
                                round((col + 1) * width / COLS), round((row + 1) * height / ROWS)))
            box = frame.getchannel('A').point(lambda value: 255 if value >= 160 else 0).getbbox()
            if not box:
                raise ValueError(f'{path.name}: empty cell at row {row + 1}, column {col + 1}')
            if box[0] == 0 or box[1] == 0 or box[2] == frame.width or box[3] == frame.height:
                raise ValueError(f'{path.name}: figure or background crosses row {row + 1}, column {col + 1}')
            frames.append((frame, box))
    return frames


def fit(frames, reference, action, ppm, height_m):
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
    offset = ((left + right) / 2 - source_x * scale, bottom - source_y * scale)
    result = []
    for frame, box in frames:
        if (offset[0] + box[0] * scale < 0 or offset[1] + box[1] * scale < 0
                or offset[0] + box[2] * scale > width or offset[1] + box[3] * scale > height):
            raise ValueError(f'At {ppm:g} px/m a {height_m:g} m figure exceeds the {width}x{height} reference canvas')
        sprite = frame.transform(reference.size, Image.Transform.AFFINE,
                                 (1 / scale, 0, -offset[0] / scale, 0, 1 / scale, -offset[1] / scale),
                                 resample=Image.Resampling.BICUBIC)
        result.append(sprite)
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


def pack(references, output, jobs, clips, ppm=PPM, height_m=1.8):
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
    # strips packed at another canvas, camera or scale do not join these
    if any(metadata.get(k) != fresh[k] for k in ('frame', 'anchor', 'camera', 'height_m')):
        metadata = fresh
    failures = []
    for action, facing in jobs:
        name = f'{action}-{facing}'
        try:
            packed = fit(extract(output / 'sheets' / f'{name}.png'), originals[facing], action, ppm, height_m)
            fps, loop, _ = clips[action]
            with tempfile.TemporaryDirectory(dir=destination) as staging:
                strip_file, gif_file = Path(staging) / f'{name}.png', Path(staging) / f'{name}.gif'
                save_strip(strip_file, packed)
                save_gif(gif_file, packed, fps, loop)
                strip_file.replace(destination / strip_file.name)
                gif_file.replace(destination / gif_file.name)
            entry = metadata['actions'].setdefault(
                action, {'frame': frame, 'anchor': anchor, 'fps': fps, 'loop': loop, 'strips': {}}
            )
            entry['strips'][FACINGS[facing]] = strip_file.name
            print(f'Packed: {name}', flush=True)
        except (OSError, ValueError) as error:
            failures.append(f'{name}: {error}')
    if metadata['actions']:
        with tempfile.TemporaryDirectory(dir=destination) as staging:
            pending = Path(staging) / metadata_path.name
            pending.write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
            pending.replace(metadata_path)
    if failures:
        raise SystemExit('\n'.join(failures))
