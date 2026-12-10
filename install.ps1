# Job Agent installer: Python environment, packages, browser for job boards,
# desktop shortcut. The local AI (Ollama + model) is set up inside the app.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Step($text) { Write-Host ''; Write-Host "==> $text" -ForegroundColor Cyan }

function Find-Python {
    $candidates = @(
        @('py', '-3.12'), @('py', '-3.13'), @('py', '-3.11'), @('py', '-3'), @('python')
    )
    foreach ($c in $candidates) {
        try {
            $exe = $c[0]; $rest = @($c | Select-Object -Skip 1)
            $out = & $exe @rest -c "import sys; print(sys.version_info >= (3, 10), sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -match '^True (.+)$') { return $Matches[1].Trim() }
        } catch { }
    }
    foreach ($v in '313', '312', '311') {
        $p = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        if (Test-Path $p) { return $p }
    }
    return $null
}

try {
    Write-Host 'Job Goblin setup' -ForegroundColor Green
    Write-Host 'This takes about 5-10 minutes. Keep this window open.'

    Step 'Checking for Python'
    $python = Find-Python
    if (-not $python) {
        Write-Host 'Python was not found. Installing Python 3.12 for your user account...'
        $installed = $false
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            winget install --id Python.Python.3.12 -e --scope user --silent --accept-package-agreements --accept-source-agreements
            $installed = ($LASTEXITCODE -eq 0)
        }
        if (-not $installed) {
            $setup = Join-Path $env:TEMP 'python-3.12.10-amd64.exe'
            Invoke-WebRequest 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile $setup -UseBasicParsing
            Start-Process $setup -ArgumentList '/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1' -Wait
        }
        $python = Find-Python
        if (-not $python) { throw 'Python could not be installed automatically. Install Python 3.12 from python.org, then run Install again.' }
    }
    Write-Host "Using $python"

    Step 'Creating the app environment'
    if (-not (Test-Path '.venv\Scripts\python.exe')) { & $python -m venv .venv; if ($LASTEXITCODE) { throw 'Could not create the Python environment' } }
    $venv = Join-Path $root '.venv\Scripts\python.exe'

    Step 'Installing app packages'
    & $venv -m pip install --disable-pip-version-check -q -r requirements-lock.txt
    if ($LASTEXITCODE) { throw 'Package installation failed. Check your internet connection and run Install again.' }

    Step 'Installing the browser used for job-board searches'
    & $venv -m playwright install chromium
    if ($LASTEXITCODE) { Write-Warning 'Browser download failed; Indeed search will be skipped until Install is run again.' }

    Step 'Creating a desktop shortcut'
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Job Goblin.lnk'))
    $link.TargetPath = Join-Path $env:WINDIR 'System32\wscript.exe'
    $link.Arguments = '"' + (Join-Path $root 'Launchpad.vbs') + '"'
    $link.WorkingDirectory = $root
    $link.IconLocation = Join-Path $root 'web\icon.ico'
    $link.Save()

    Step 'Done'
    Write-Host 'Job Goblin is installed. It will open in its own window now.' -ForegroundColor Green
    Write-Host 'Next time, double-click "Job Goblin" on your desktop.'
    Start-Process (Join-Path $env:WINDIR 'System32\wscript.exe') -ArgumentList ('"' + (Join-Path $root 'Launchpad.vbs') + '"')
} catch {
    Write-Host ''
    Write-Host "Setup stopped: $($_.Exception.Message)" -ForegroundColor Red
}
Write-Host ''
Read-Host 'Press Enter to close this window'
