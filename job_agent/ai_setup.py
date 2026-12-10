"""One-click local AI setup: detect hardware, pick a model, install, download, tune.

Everything runs on this PC. Downloads come only from ollama.com (installer)
and the Ollama model registry (through the local Ollama server).
"""
import ctypes
import json
import logging
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import requests

log = logging.getLogger('ai_setup')

OLLAMA_INSTALLER = 'https://ollama.com/download/OllamaSetup.exe'
OLLAMA_MAC_ZIP = 'https://ollama.com/download/Ollama-darwin.zip'
MAC_APP_DIRS = (Path('/Applications'), Path.home() / 'Applications')
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

# (model, approx download GB, min NVIDIA VRAM GB for GPU speed, min RAM GB on CPU or None)
MODELS = [
    {'model': 'qwen3:14b', 'size_gb': 9.3, 'vram': 14, 'cpu_ram': None,
     'label': 'Best quality · needs a strong graphics card'},
    {'model': 'qwen3:8b', 'size_gb': 5.2, 'vram': 7, 'cpu_ram': 32,
     'label': 'Great quality · recommended for gaming GPUs'},
    {'model': 'qwen3:4b', 'size_gb': 2.6, 'vram': 4, 'cpu_ram': 12,
     'label': 'Good quality · works on most PCs'},
    {'model': 'qwen3:1.7b', 'size_gb': 1.4, 'vram': 2, 'cpu_ram': 6,
     'label': 'Basic · for older or low-memory PCs'},
]


class _MemoryStatus(ctypes.Structure):
    _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]


def _sysctl(name):
    try:
        return subprocess.run(['sysctl', '-n', name], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def _ram_gb():
    if sys.platform == 'darwin':
        value = _sysctl('hw.memsize')
        if value.isdigit():
            return round(int(value) / 1024 ** 3, 1)
    try:
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return round(status.ullTotalPhys / 1024 ** 3, 1)
    except (AttributeError, OSError):
        try:
            return round(os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 1024 ** 3, 1)
        except (ValueError, OSError, AttributeError):
            return 0.0


def _nvidia_gpus():
    exe = shutil.which('nvidia-smi')
    if not exe:
        return []
    try:
        out = subprocess.run([exe, '--query-gpu=name,memory.total', '--format=csv,noheader,nounits'],
                             capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    gpus = []
    for line in out.splitlines():
        name, _, memory = line.rpartition(',')
        try:
            gpus.append({'name': name.strip(), 'vram_gb': round(float(memory) / 1024, 1)})
        except ValueError:
            continue
    return gpus


def models_dir():
    return Path(os.environ.get('OLLAMA_MODELS') or Path.home() / '.ollama' / 'models')


def detect_hardware():
    folder = models_dir()
    probe = folder if folder.exists() else Path.home()
    try:
        free = round(shutil.disk_usage(probe).free / 1024 ** 3, 1)
    except OSError:
        free = 0.0
    ram = _ram_gb()
    gpus = _nvidia_gpus()
    if sys.platform == 'darwin' and platform.machine() == 'arm64':
        # Apple Silicon shares memory with its GPU; Metal can use about two thirds of it.
        chip = _sysctl('machdep.cpu.brand_string') or 'Apple Silicon'
        gpus = [{'name': chip, 'vram_gb': round(ram * 0.66, 1), 'shared': True}]
    return {'ram_gb': ram, 'gpus': gpus,
            'vram_gb': max((g['vram_gb'] for g in gpus), default=0.0),
            'free_disk_gb': free, 'cpu_threads': os.cpu_count() or 0}


def recommend(hw):
    """Largest model this PC runs comfortably, or None (keyword scoring only)."""
    options = []
    for spec in MODELS:
        on_gpu = hw['vram_gb'] >= spec['vram']
        on_cpu = spec['cpu_ram'] is not None and hw['ram_gb'] >= spec['cpu_ram']
        fits_disk = hw['free_disk_gb'] >= spec['size_gb'] + 2
        options.append({**spec, 'runs_on': 'gpu' if on_gpu else 'cpu' if on_cpu else None,
                        'fits_disk': fits_disk})
    pick = next((o for o in options if o['runs_on'] and o['fits_disk']), None)
    if pick:
        gpu = hw['gpus'][0] if hw['gpus'] else {}
        memory = 'usable shared memory' if gpu.get('shared') else 'video memory'
        where = (f"your {gpu.get('name', 'graphics chip')} ({hw['vram_gb']} GB {memory})" if pick['runs_on'] == 'gpu'
                 else f"the processor and {hw['ram_gb']} GB of memory (no suitable graphics chip found)")
        why = f"{pick['model']} runs on {where}."
    elif not any(o['fits_disk'] for o in options):
        why = 'Not enough free disk space for a model. Keyword matching still works.'
    else:
        why = 'This PC has too little memory for a local model. Keyword matching still works.'
    return {'recommended': pick['model'] if pick else None, 'why': why, 'options': options}


def mac_app():
    return next((d / 'Ollama.app' for d in MAC_APP_DIRS if (d / 'Ollama.app').is_dir()), None)


def ollama_exe():
    found = shutil.which('ollama')
    if found:
        return found
    if sys.platform == 'darwin':
        app = mac_app()
        cli = app / 'Contents' / 'Resources' / 'ollama' if app else None
        return str(cli) if cli and cli.is_file() else None
    default = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'Ollama' / 'ollama.exe'
    return str(default) if default.is_file() else None


def ollama_status(url):
    status = {'installed': bool(ollama_exe()), 'running': False, 'models': []}
    try:
        response = requests.get(url.rstrip('/') + '/api/tags', timeout=(2, 4))
        response.raise_for_status()
        status['running'] = True
        status['installed'] = True
        status['models'] = sorted(m.get('name', '') for m in response.json().get('models', []))
    except (requests.RequestException, ValueError):
        pass
    return status


class SetupJob:
    """Background installer/downloader with progress the UI can poll."""

    def __init__(self, url, on_configured):
        self.url = url.rstrip('/')
        self.on_configured = on_configured   # callback(model, timeout)
        self.lock = threading.Lock()
        self.thread = None
        self.state = {'phase': 'idle', 'message': '', 'progress': None, 'error': '', 'model': None}

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def _update(self, **values):
        with self.lock:
            self.state.update(values)

    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def start(self, model):
        if self.running():
            raise ValueError('AI setup is already running')
        if model not in {m['model'] for m in MODELS}:
            raise ValueError('Choose one of the offered models')
        self._update(phase='starting', message='Preparing…', progress=None, error='', model=model)
        self.thread = threading.Thread(target=self._run, args=(model,), daemon=True)
        self.thread.start()

    # -- steps
    def _run(self, model):
        try:
            if not ollama_status(self.url)['running']:
                if not ollama_exe():
                    self._install_ollama()
                self._start_ollama()
            self._pull(model)
            seconds = self._benchmark(model)
            timeout = int(max(90, min(600, seconds * 10 + 60)))
            self.on_configured(model, timeout)
            self._update(phase='done', progress=1.0,
                         message=f'Ready. {model} is installed and selected; a test answer took '
                                 f'{seconds:.1f} s on this PC.')
        except Exception as exc:
            log.exception('AI setup failed')
            self._update(phase='error', error=str(exc), message='Setup stopped: ' + str(exc))

    def _download(self, url, target):
        with requests.get(url, stream=True, timeout=(10, 60)) as response:
            response.raise_for_status()
            total = int(response.headers.get('Content-Length') or 0)
            done = 0
            with target.open('wb') as handle:
                for chunk in response.iter_content(1024 * 256):
                    handle.write(chunk)
                    done += len(chunk)
                    if total:
                        self._update(progress=done / total)

    def _install_ollama(self):
        if sys.platform == 'darwin':
            return self._install_ollama_mac()
        if sys.platform != 'win32':
            raise RuntimeError('Install Ollama from https://ollama.com/download, then run AI setup again')
        self._update(phase='installing', message='Downloading the Ollama installer from ollama.com…', progress=0.0)
        target = Path(tempfile.gettempdir()) / 'OllamaSetup.exe'
        self._download(OLLAMA_INSTALLER, target)
        self._update(message='Installing Ollama… follow the installer window if it asks anything.', progress=None)
        result = subprocess.run([str(target)], timeout=1800)
        if result.returncode != 0:
            raise RuntimeError(f'Ollama installer exited with code {result.returncode}')
        if not ollama_exe():
            raise RuntimeError('Ollama was not found after installation')

    def _install_ollama_mac(self):
        self._update(phase='installing', message='Downloading Ollama for Mac from ollama.com…', progress=0.0)
        target = Path(tempfile.gettempdir()) / 'Ollama-darwin.zip'
        self._download(OLLAMA_MAC_ZIP, target)
        self._update(message='Installing Ollama…', progress=None)
        destination = next((d for d in MAC_APP_DIRS if d.is_dir() and os.access(d, os.W_OK)), None)
        if destination is None:
            destination = MAC_APP_DIRS[-1]
            destination.mkdir(parents=True, exist_ok=True)
        # ditto keeps the app bundle's permissions and links intact.
        result = subprocess.run(['ditto', '-x', '-k', str(target), str(destination)], capture_output=True, timeout=600)
        if result.returncode != 0 or not (destination / 'Ollama.app').is_dir():
            raise RuntimeError('Ollama could not be unpacked; install it from https://ollama.com/download')

    def _start_ollama(self):
        self._update(phase='starting', message='Starting the local AI service…', progress=None)
        if sys.platform == 'darwin' and mac_app():
            # The menu-bar app runs the server; it may show its own short welcome window.
            subprocess.Popen(['open', '-a', str(mac_app())])
        else:
            exe = ollama_exe()
            if not exe:
                raise RuntimeError('Ollama is not installed')
            subprocess.Popen([exe, 'serve'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=NO_WINDOW | getattr(subprocess, 'DETACHED_PROCESS', 0),
                             start_new_session=sys.platform != 'win32')
        for _ in range(60):
            if ollama_status(self.url)['running']:
                return
            time.sleep(1)
        raise RuntimeError('The Ollama service did not start')

    def _pull(self, model):
        self._update(phase='downloading', message=f'Downloading {model}…', progress=0.0)
        with requests.post(self.url + '/api/pull', json={'model': model, 'stream': True},
                           stream=True, timeout=(10, 600)) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                event = json.loads(line)
                if event.get('error'):
                    raise RuntimeError(event['error'])
                total, completed = event.get('total'), event.get('completed')
                if total and completed is not None:
                    gb = lambda value: f'{value / 1024 ** 3:.1f}'
                    self._update(progress=completed / total,
                                 message=f'Downloading {model}: {gb(completed)} of {gb(total)} GB')
                elif event.get('status'):
                    self._update(message=f"{model}: {event['status']}")
        if model not in ollama_status(self.url)['models'] and model + ':latest' not in ollama_status(self.url)['models']:
            raise RuntimeError(f'{model} did not appear in Ollama after download')

    def _benchmark(self, model):
        """Seconds for one short scoring request once the model is loaded."""
        self._update(phase='testing', message='Testing speed on this PC…', progress=None)
        prompt = ('Rate how well a SQL and Python data analyst fits a "Data Engineer, remote" job '
                  'that needs SQL, Python and Airflow. Respond ONLY with JSON: '
                  '{"score": <0-100>, "reason": "<one short sentence>"}')
        payload = {'model': model, 'prompt': prompt, 'stream': False, 'think': False, 'format': 'json',
                   'options': {'temperature': 0.2, 'num_predict': 120}}
        seconds = []
        for _ in range(2):   # first call includes loading the model into memory
            began = time.monotonic()
            response = requests.post(self.url + '/api/generate', json=payload, timeout=(10, 900))
            response.raise_for_status()
            json.loads(response.json().get('response') or '{}')
            seconds.append(time.monotonic() - began)
        return seconds[-1]
