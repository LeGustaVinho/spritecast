"""Generate and export animation sheets from four cardinal reference sprites."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

from codexdraw import draw
from refpack import CAMERA, COLS, PPM, ROWS, pack

# The game's camera: 45 degrees down, oblique - screen x = world x, screen y = world y - height, so the floor and the
# height both show at PPM px a metre (refpack.CAMERA). The image model only reads the words; pack sets the scale.
CAMERA_WORDS = (
    f"Seen by the game's camera: a 2D top-down view at {CAMERA['pitch']} degrees, oblique and without perspective - "
    'the floor seen from above and the height standing upright, both at the same scale, so the body keeps its full '
    'height and the top of the head and shoulders show. Not a steep overhead view, not isometric, not a flat side or '
    'front view. Draw this camera even where image 1 is seen from another angle.'
)

VIEWS = {
    'N': ('north, up on screen, seen from behind', 'screen left', 'screen right'),
    'E': ('east, right on screen, seen from its side', 'screen up', 'screen down'),
    'S': ('south, down on screen, seen from the front', 'screen right', 'screen left'),
    'W': ('west, left on screen, seen from its side', 'screen down', 'screen up'),
}
CLIPS = {
    'idle': (6, True, 'A subtle standing breathing cycle. The feet stay firmly planted in every pose. '
             'Frames 1 to 8: neutral, small inhale, half inhale, full inhale, hold, exhale, '
             'relax the shoulders, almost neutral. Keep hands relaxed and close to the hips.'),
    'walk': (10, True, 'Forward walk in place in the direction the body faces. Readable alternating '
             'heel-to-toe steps and opposite arm swings. Frames 1 to 8: left forward contact, '
             'left loading, right passing, right swing, right forward contact, right loading, '
             'left passing, left swing. Keep one foot planted through every exchange.'),
    'walk-backward': (9, True, 'Walk backward in place, moving opposite the facing. Keep the helmet, '
                      'chest and toes oriented as in the reference. Reach the moving foot behind the body '
                      'and land toe-first. Frames 1 to 8: left reach back, left toe contact, shift '
                      'weight left, right passing, right reach back, right toe contact, shift weight right, '
                      'left passing. Alternating steps, short cautious stride.'),
    'walk-strafe-left': (10, True, 'Strafe toward the character’s anatomical LEFT ({left}) in place. '
                         'Helmet, chest and toes keep the reference facing, perpendicular to travel. '
                         'Frames 1 to 8: left foot reaches sideways, left foot touches, shift weight left, '
                         'right foot follows, left foot reaches again, left foot touches, shift weight left, '
                         'right foot follows. Visible side steps in depth if travel is vertical on screen.'),
    'walk-strafe-right': (10, True, 'Strafe toward the character’s anatomical RIGHT ({right}) in place. '
                          'Helmet, chest and toes keep the reference facing, perpendicular to travel. '
                          'Frames 1 to 8: right foot reaches sideways, right foot touches, shift weight right, '
                          'left foot follows, right foot reaches again, right foot touches, shift weight right, '
                          'left foot follows. Visible side steps in depth if travel is vertical on screen.'),
    'extinguish-fire': (8, False, 'The astronaut uses a compact red-gray handheld fire extinguisher aimed '
                        'low in the facing direction. Frames 1 to 8: relaxed without equipment, reach '
                        'toward hip, bring extinguisher up, brace and aim, little puff, broader short puff, '
                        'puff trails off and arms lower, return to relaxed. The pale blue-white foam stays '
                        'right beside the nozzle. Including foam, the figure occupies at most 65 percent '
                        'of the cell in either dimension. The foam may extend past the body by at most '
                        'one helmet width horizontally or eight percent of body height vertically. '
                        'Leave unbroken magenta gutters on all four sides of every cell.'),
}
def prompt(action, facing, description):
    view, left, right = VIEWS[facing]
    motion = CLIPS[action][2].format(left=left, right=right)
    return (
        f'Image 1 is the exact neutral pose and design reference for {description}. '
        f'Create one landscape game sprite sheet of that same character facing {view} in all frames. '
        f'{CAMERA_WORDS} Retain the silhouette proportions, backpack, colors, materials, lighting '
        'and detail. Treat the attached sprite as the orientation and identity guide. '
        f'Lay out exactly {COLS * ROWS} distinct poses in a precise {COLS}-column by {ROWS}-row grid without visible lines. '
        'Process in reading order from top left to bottom right. Center the hips in each cell, at the same '
        'point and subject scale across cells. The feet may shift around their neutral position in a step. '
        'Keep each full figure and all its details well clear of cell boundaries. Background is entirely '
        'flat solid pure magenta (#FF00FF), with no floor, cast shadows, extra objects, labels or text. '
        'The figure is compact in the middle of its cell.\n\n'
        f'Animation direction and phases: {motion}'
    )


def generate(action, facing, description, references, output, again):
    name = f'{action}-{facing}'
    raw = output / 'sheets' / f'{name}.png'
    if again or not raw.is_file():
        raw.parent.mkdir(parents=True, exist_ok=True)
        spec = prompt(action, facing, description)
        raw.with_suffix('.txt').write_text(spec + '\n', encoding='utf-8')
        print(f'Codex CLI: {name}', flush=True)
        draw(spec, [references / f'{facing}.png'], raw, '1800x900')
    return name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('draw', 'pack', 'all'))
    parser.add_argument('references', type=Path, help='Directory containing N.png, E.png, S.png and W.png')
    parser.add_argument('output', type=Path)
    parser.add_argument('--description', help='Character name and distinguishing features')
    parser.add_argument('--action', choices=CLIPS, action='append')
    parser.add_argument('--facing', choices=VIEWS, action='append')
    parser.add_argument('--ppm', type=float, default=PPM,
                        help=f'Pixels a metre on the floor and in height at the 45-degree camera (default {PPM})')
    parser.add_argument('--height', type=float, default=1.8,
                        help='The standing figure on screen in metres, soles to the top of the head or of what it wears '
                             '(default 1.8)')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--again', action='store_true', help='Regenerate the selected sheets')
    args = parser.parse_args()
    if args.workers < 1:
        parser.error('--workers must be at least 1')
    if args.ppm <= 0 or args.height <= 0:
        parser.error('--ppm and --height must be positive')
    if args.phase != 'pack' and not args.description:
        parser.error('--description is required to draw')
    actions = args.action or CLIPS
    facings = args.facing or VIEWS
    jobs = list(dict.fromkeys((action, facing) for action in actions for facing in facings))
    for facing in facings:
        reference = args.references / f'{facing}.png'
        with Image.open(reference) as image:
            image.verify()
    if args.phase in ('draw', 'all'):
        failures = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {
                pool.submit(generate, action, facing, args.description, args.references, args.output, args.again):
                f'{action}-{facing}' for action, facing in jobs
            }
            for future in as_completed(pending):
                try:
                    print(f'Sheet ready: {future.result()}', flush=True)
                except Exception as error:
                    failure = f'{pending[future]}: {error}'
                    failures.append(failure)
                    print(failure, flush=True)
        if failures:
            parser.exit(1, f'{len(failures)} sheet(s) failed. Rerun to resume missing sheets.\n')
    if args.phase in ('pack', 'all'):
        pack(args.references, args.output, jobs, CLIPS, args.ppm, args.height)


if __name__ == '__main__':
    main()
