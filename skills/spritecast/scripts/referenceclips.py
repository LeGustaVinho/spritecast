"""Generate and export animation sheets from four cardinal reference sprites."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

from codexdraw import draw
from refpack import CAMERA, PPM, pack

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
    'idle': (6, True, (3, 2), 'A subtle standing breathing cycle with a stationary ground contact. '
             'Frames 1 to 6: neutral, small inhale, full inhale, half exhale, relaxed, returning to neutral. '
             'Keep hands or other appendages close to their reference positions.'),
    'walk': (10, True, (4, 2), 'Forward walk in place in the direction the body faces. Readable alternating '
             'heel-to-toe steps and opposite arm swings. Frames 1 to 8: left forward contact, '
             'left loading, right passing, right swing, right forward contact, right loading, '
             'left passing, left swing. Keep one foot planted through every exchange.'),
    'run': (20, True, (4, 4), 'One continuous faster forward gait cycle in place. '
            'Frames 1 to 8: left foot contact, absorb, compress, right knee passes, left push-off, '
            'takeoff, flight, right foot extends toward contact. Frames 9 to 16 repeat those phases with the '
            'legs reversed. Use light forward lean and distinct airborne phases.'),
    'walk-backward': (9, True, (4, 2), 'Walk backward in place, moving opposite the facing. Keep the helmet, '
                      'chest and toes oriented as in the reference. Reach the moving foot behind the body '
                      'and land toe-first. Frames 1 to 8: left reach back, left toe contact, shift '
                      'weight left, right passing, right reach back, right toe contact, shift weight right, '
                      'left passing. Alternating steps, short cautious stride.'),
    'run-backward': (14, True, (4, 2), 'Run backward in place, opposite the direction the body faces. '
                     'Use a short quick stride and clear backward push-off. Frames 1 to 8: left toe lands '
                     'behind the hips, compress, push off left, airborne with right reaching back, '
                     'right toe lands, compress, push off right, airborne with left reaching back.'),
    'walk-strafe-left': (10, True, (4, 2), 'Strafe toward the character’s anatomical LEFT ({left}) in place. '
                         'Helmet, chest and toes keep the reference facing, perpendicular to travel. '
                         'Frames 1 to 8: left foot reaches sideways, left foot touches, shift weight left, '
                         'right foot follows, left foot reaches again, left foot touches, shift weight left, '
                         'right foot follows. Visible side steps in depth if travel is vertical on screen.'),
    'walk-strafe-right': (10, True, (4, 2), 'Strafe toward the character’s anatomical RIGHT ({right}) in place. '
                          'Helmet, chest and toes keep the reference facing, perpendicular to travel. '
                          'Frames 1 to 8: right foot reaches sideways, right foot touches, shift weight right, '
                          'left foot follows, right foot reaches again, right foot touches, shift weight right, '
                          'left foot follows. Visible side steps in depth if travel is vertical on screen.'),
    'run-strafe-left': (14, True, (4, 2), 'Quick lateral run toward anatomical LEFT ({left}) in place. '
                        'Keep the body facing perpendicular to travel. Frames 1 to 8: left leads and lands, '
                        'compress on left, right foot catches up, right pushes off, left drives sideways, '
                        'short flight, left reaches for the next landing, left approaches the ground.'),
    'run-strafe-right': (14, True, (4, 2), 'Quick lateral run toward anatomical RIGHT ({right}) in place. '
                         'Keep the body facing perpendicular to travel. Frames 1 to 8: right leads and lands, '
                         'compress on right, left foot catches up, left pushes off, right drives sideways, '
                         'short flight, right reaches for the next landing, right approaches the ground.'),
    'extinguish-fire': (8, False, (4, 2), 'The astronaut uses a compact red-gray handheld fire extinguisher aimed '
                        'low in the facing direction. Frames 1 to 8: relaxed without equipment, reach '
                        'toward hip, bring extinguisher up, brace and aim, little puff, broader short puff, '
                        'puff trails off and arms lower, return to relaxed. The pale blue-white foam stays '
                        'right beside the nozzle. Including foam, the figure occupies at most 65 percent '
                        'of the cell in either dimension. The foam may extend past the body by at most '
                        'one helmet width horizontally or eight percent of body height vertically. '
                        'Leave unbroken magenta gutters on all four sides of every cell.'),
}
LEGACY_ACTIONS = ('idle', 'walk', 'walk-backward', 'walk-strafe-left', 'walk-strafe-right', 'extinguish-fire')


def prompt(action, facing, description, note=None, neutral_ratio=None, guided=False, matte=False):
    view, left, right = VIEWS[facing]
    _, loop, (cols, rows), instructions = CLIPS[action]
    motion = instructions.format(left=left, right=right)
    identity = ('Match image 1 in every cell: suit colors and panel layout, lamps and their colors, body and armor '
                'proportions, exact anatomy and appendage count, and every accessory on its original side. Keep '
                'any carried tool in the same hand. Use only the appendages present in the master. For a footless '
                'body, translate step phases into waves of the existing base and body, with a faster gait in runs.')
    proportions = (f' The neutral master silhouette is {neutral_ratio:.2f} times as wide as it is tall. Retain this '
                   'build in the neutral pose and preserve the dimensions of body and equipment through the motion.'
                   if neutral_ratio is not None else '')
    pose_guide = ''
    if guided:
        motion = motion.partition('Frames ')[0].strip()
        pose_guide = (' Image 2 is the motion guide only. Copy each corresponding cell’s articulation and gait '
                      'phase, including limb order or the traveling wave of a footless body. In a schematic with '
                      'color-coded limbs, blue is the left arm, red the right arm, green the left leg, and yellow '
                      'the right leg. Use only image 1 for the camera, build, equipment, '
                      'colors and surface detail. Omit the guide markings and mannequin from the drawing.')
    closure = (' Advance continuously through the final cell to the first cell at playback speed. The final pose '
               'should be one phase before the first pose, with no duplicate endpoint or hesitation.' if loop else '')
    correction = f'\n\nCorrection for this redraw: {note}' if note else ''
    background = ('Use an exact flat pure magenta (#FF00FF) matte for the background and gutters. Keep magenta '
                  'out of the sprite edges, lighting, and reflections. ' if matte else
                  'Set the native image tool’s transparent_background option to true for an RGBA image. '
                  'Every background and gutter pixel must have alpha zero. ')
    return (
        f'Image 1 is the exact neutral pose and design reference for {description}. '
        f'Create one game sprite sheet of that same character facing {view} in all frames. '
        f'{CAMERA_WORDS} {identity}{proportions} '
        f'Lay out exactly {cols * rows} distinct poses in a precise {cols}-column by {rows}-row grid without visible lines. '
        'Divide the entire canvas into equal cells with no outer margin. Use reading order from top left to bottom right. '
        'Center the hips in each cell, at the same '
        'point and subject scale across cells. The feet may shift around their neutral position in a step. '
        f'Keep each full figure and its details well clear of the cell boundaries. {background}'
        'Omit floor, cast shadows, checkerboards, extra objects, labels and text. '
        'The figure is compact in the middle of its cell.\n\n'
        f'Animation direction and phases: {motion}{pose_guide}{closure}{correction}'
    )


def generate(action, facing, description, references, output, again, note=None, pose_guide=None, matte=False):
    name = f'{action}-{facing}'
    raw = output / 'sheets' / f'{name}.png'
    if again or not raw.is_file():
        raw.parent.mkdir(parents=True, exist_ok=True)
        reference = references / f'{facing}.png'
        with Image.open(reference) as master:
            box = master.convert('RGBA').getchannel('A').getbbox()
        if box is None:
            raise ValueError(f'{reference.name} has no visible sprite')
        left, top, right, bottom = box
        spec = prompt(action, facing, description, note, neutral_ratio=(right - left) / (bottom - top),
                      guided=pose_guide is not None, matte=matte)
        raw.with_suffix('.txt').write_text(spec + '\n', encoding='utf-8')
        print(f'Codex CLI: {name}', flush=True)
        cols, rows = CLIPS[action][2]
        images = [reference, pose_guide] if pose_guide else [reference]
        draw(spec, images, raw, f'{450 * cols}x{450 * rows}')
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
    parser.add_argument('--note', help='Visual review feedback to include in a redraw prompt')
    parser.add_argument('--pose-guide', type=Path, help='Optional pose sheet for one selected action and facing')
    parser.add_argument('--matte', action='store_true', help='Draw with a removable magenta matte before packing')
    parser.add_argument('--register-x', action='store_true', help='Stabilize horizontal registration during packing')
    parser.add_argument('--strict', action='store_true', help='Fail packing if QA detects blocking P0 issues')
    args = parser.parse_args()
    if args.workers < 1:
        parser.error('--workers must be at least 1')
    if args.ppm <= 0 or args.height <= 0:
        parser.error('--ppm and --height must be positive')
    if args.phase != 'pack' and not args.description:
        parser.error('--description is required to draw')
    actions = args.action or LEGACY_ACTIONS
    facings = args.facing or VIEWS
    jobs = list(dict.fromkeys((action, facing) for action in actions for facing in facings))
    if args.pose_guide:
        if len(jobs) != 1 or args.phase == 'pack':
            parser.error('--pose-guide requires drawing one selected action and facing')
        with Image.open(args.pose_guide) as image:
            image.verify()
    for facing in facings:
        reference = args.references / f'{facing}.png'
        with Image.open(reference) as image:
            image.verify()
    if args.phase in ('draw', 'all'):
        failures = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {
                pool.submit(generate, action, facing, args.description, args.references, args.output, args.again,
                            args.note, args.pose_guide, args.matte):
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
        pack(args.references, args.output, jobs, CLIPS, args.ppm, args.height, args.register_x, strict=args.strict)


if __name__ == '__main__':
    main()
