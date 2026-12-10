# Builds dist\JobAgent-<version>.zip for Windows and macOS (see build_package.py).
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
& (Join-Path $root '.venv\Scripts\python.exe') (Join-Path $root 'build_package.py')
