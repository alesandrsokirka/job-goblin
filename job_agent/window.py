"""Open the local app in its own window (Edge/Chrome app mode), else a browser tab."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import webbrowser


def _candidates():
    if sys.platform == 'win32':
        roots = [os.environ.get(k, '') for k in ('PROGRAMFILES(X86)', 'PROGRAMFILES', 'LOCALAPPDATA')]
        for root in filter(None, roots):
            yield Path(root) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe'
            yield Path(root) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
    elif sys.platform == 'darwin':
        for app in ('Google Chrome', 'Microsoft Edge', 'Brave Browser', 'Chromium'):
            for base in (Path('/Applications'), Path.home() / 'Applications'):
                yield base / f'{app}.app' / 'Contents' / 'MacOS' / app
    else:
        for name in ('google-chrome', 'microsoft-edge', 'chromium', 'chromium-browser', 'brave-browser'):
            found = shutil.which(name)
            if found:
                yield Path(found)


def app_browser():
    return next((str(p) for p in _candidates() if p.is_file()), None)


def open_window(url, prefer_window=True):
    """Return 'window' or 'tab' depending on what could be opened."""
    exe = app_browser() if prefer_window else None
    if exe:
        try:
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            subprocess.Popen([exe, f'--app={url}', '--window-size=1400,920'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags, start_new_session=sys.platform != 'win32')
            return 'window'
        except OSError:
            pass
    webbrowser.open(url)
    return 'tab'


def reveal(path):
    """Show a saved file in Explorer / Finder so it can be dragged into an upload form."""
    path = str(path)
    try:
        if sys.platform == 'win32':
            subprocess.Popen(['explorer', '/select,', path])
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', '-R', path])
        else:
            subprocess.Popen(['xdg-open', str(Path(path).parent)])
    except OSError:
        pass


def open_external(url):
    """Employer pages open in the person's default browser, where they are signed in."""
    webbrowser.open(url)
