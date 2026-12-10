"""Build dist/JobAgent-<version>.zip for Windows and macOS.

Only an allowlist of program files is packaged: no profile, resume, job
database, browser profile, logs or backups. Mac scripts get Unix line endings
and the executable bit (Windows zip tools drop it). The build fails if
personal details from profile.yaml appear in any packaged file.
"""
import argparse
from pathlib import Path
import re
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from job_agent import __version__  # noqa: E402

FILES = ['app.py', 'main.py', 'config.yaml', 'requirements.txt', 'requirements-lock.txt',
         'Install.cmd', 'install.ps1', 'Launchpad.cmd', 'Launchpad.vbs', 'run-now.cmd', 'open-latest.cmd',
         'Install.command', 'Job Agent.command']
DIRS = ['job_agent', 'web']
EXECUTABLE = {'Install.command', 'Job Agent.command'}


def personal_details():
    path = ROOT / 'profile.yaml'
    if not path.exists():
        return []
    found = []
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        match = re.match(r"^(name|email|phone|linkedin|github):\s*'?([^']+?)'?\s*$", line)
        if match:
            found.append(match.group(2))
            found.extend(part for part in match.group(2).split() if len(part) >= 4 and match.group(1) == 'name')
    return [p for p in found if len(p) >= 4]


def default_credit():
    path = ROOT / 'profile.yaml'
    if path.exists():
        match = re.search(r"^preferred_name:\s*'?([^'\n]+?)'?\s*$", path.read_text(encoding='utf-8-sig'), re.M)
        if match:
            return match.group(1)
    return ''


def packaged_config(text, credit):
    """Friends did not build the agent: neutral disclosure, optional builder credit."""
    text = re.sub(r'(?m)^(\s*disclosure:).*$',
                  r'\1 "This note was prepared by a local AI agent that runs on my PC."', text)
    text = re.sub(r'(?ms)^agent:\n(?:[ \t]+.*\n?)*', '', text).rstrip() + '\n'
    if credit:
        text += f"\nagent:\n  # Cover notes say this person built the agent.\n  creator: '{credit}'\n"
    return text


def entries():
    for name in FILES:
        yield name, ROOT / name
    yield 'README.md', ROOT / 'README-FRIENDS.md'
    for folder in DIRS:
        for path in sorted((ROOT / folder).rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
                yield path.relative_to(ROOT).as_posix(), path


def build(credit=''):
    dist = ROOT / 'dist'
    dist.mkdir(exist_ok=True)
    target = dist / f'JobAgent-{__version__}.zip'
    personal = personal_details()
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, path in entries():
            data = path.read_bytes()
            if name == 'config.yaml':
                data = packaged_config(data.decode('utf-8-sig'), credit).encode('utf-8')
            text = data.decode('utf-8', 'ignore')
            for detail in personal:
                if detail in text:
                    archive.close()
                    target.unlink()
                    raise SystemExit(f"Personal detail '{detail}' found in {name}; package not built.")
            info = zipfile.ZipInfo(f'JobAgent/{name}', date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            if name.endswith(('.command', '.sh')):
                data = data.replace(b'\r\n', b'\n')
            mode = 0o755 if name in EXECUTABLE else 0o644
            info.external_attr = (0o100000 | mode) << 16
            info.create_system = 3   # Unix, so macOS honours the permission bits
            archive.writestr(info, data)
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credit', default=None, help='builder name shown in friends\' cover notes (default: your preferred_name)')
    parser.add_argument('--no-credit', action='store_true', help='do not name a builder in cover notes')
    args = parser.parse_args()
    credit = '' if args.no_credit else (args.credit if args.credit is not None else default_credit())
    print(f'Package ready: {build(credit)}' + (f' (cover notes credit {credit} as the builder)' if credit else ''))
