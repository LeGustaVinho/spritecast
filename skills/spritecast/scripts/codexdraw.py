"""Draw through the native image tool in an authenticated Codex CLI session."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from PIL import Image


class DrawError(RuntimeError):
    pass


def draw(prompt, images, output, size):
    executable = shutil.which(os.environ.get('SPRITECAST_CODEX', 'codex'))
    if not executable:
        raise DrawError('Codex CLI was not found on PATH. Install it and sign in with codex login.')
    output = Path(output).resolve()
    dimensions = tuple(int(value) for value in size.split('x'))
    references = [Path(image).resolve(strict=True) for image in images]
    command = [executable, 'exec', '--ignore-user-config', '--skip-git-repo-check',
               '--sandbox', 'read-only', '--ephemeral', '--enable', 'image_generation',
               '--color', 'never', '--json']
    for reference in references:
        command.extend(('--image', str(reference)))
    command.append('-')
    task = (
        'Use your native image generation tool to create exactly one image. '
        'Call the image tool directly. Do not use shell commands, scripts, URLs, APIs, or other tools. '
        'Save with the native tool and report only the absolute path of its PNG in the final response.\n'
        f'Requested canvas: {size}.\n'
        + '\n'.join(f'Reference image {i}: {path}' for i, path in enumerate(references, 1))
        + '\n\n' + prompt
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    for setting in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_BASE_URL'):
        environment.pop(setting, None)
    with tempfile.TemporaryDirectory(prefix='spritecast-codex-') as work:
        try:
            login = subprocess.run(
                [executable, 'login', 'status'], text=True, encoding='utf-8', errors='replace',
                capture_output=True, cwd=work, env=environment, timeout=15,
            )
            if login.returncode or 'logged in using chatgpt' not in (login.stdout + login.stderr).lower():
                raise DrawError('Sign in to the Codex CLI using your ChatGPT account with codex login.')
            result = subprocess.run(
                command, input=task, text=True, encoding='utf-8', errors='replace',
                capture_output=True, cwd=work, env=environment, timeout=900,
            )
        except subprocess.TimeoutExpired as exc:
            raise DrawError(f'Codex CLI did not respond within {exc.timeout} seconds') from exc
        messages = []
        failures = []
        thread_id = None
        for line in result.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get('item', {})
            if event.get('type') == 'thread.started':
                thread_id = event.get('thread_id')
            if event.get('type') == 'item.completed' and item.get('type') == 'agent_message':
                messages.append(item['text'])
            if event.get('type') in ('error', 'turn.failed'):
                failures.append(str(event.get('message') or event.get('error')))
        message = messages[-1] if messages else ''
        # Accept a plain path or one formatted with Markdown. Require the native output directory.
        paths = re.findall(r'[A-Za-z]:[/\\][^\r\n`"<>|]*?\.png|/[^\r\n`"<>|]*?\.png', message)
        for value in paths:
            source = Path(value.strip()).resolve()
            if result.returncode or not thread_id or source.parent.name != thread_id or not source.is_file():
                continue
            if source.parent.parent.name != 'generated_images':
                continue
            with tempfile.NamedTemporaryFile(dir=output.parent, suffix='.png', delete=False) as pending:
                temp_output = Path(pending.name)
            try:
                with Image.open(source) as image:
                    if image.format != 'PNG':
                        raise DrawError(f'Codex CLI returned a file other than PNG: {source}')
                    if image.size != dimensions:
                        image.resize(dimensions, Image.Resampling.LANCZOS).save(temp_output)
                    else:
                        image.load()
                        shutil.copyfile(source, temp_output)
                temp_output.replace(output)
            finally:
                temp_output.unlink(missing_ok=True)
            return 0.0
        detail = message or ' '.join(failures) or result.stderr
        raise DrawError(f'Codex CLI produced no usable PNG: {detail.strip()[-1500:]}')
