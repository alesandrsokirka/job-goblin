param([string]$TaskName = 'Alex Job Agent - Daily at sign-in')
$ErrorActionPreference = 'Stop'
$jobAgentRoot = $PSScriptRoot
$pythonWindowless = Join-Path $jobAgentRoot '.venv\Scripts\pythonw.exe'
$agentScript = Join-Path $jobAgentRoot 'main.py'
if (-not (Test-Path -LiteralPath $pythonWindowless)) {
    throw 'Missing .venv. Create it and install requirements.txt first.'
}
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $pythonWindowless -Argument ('"' + $agentScript + '" --daily --no-browser') -WorkingDirectory $jobAgentRoot
$signIn = New-ScheduledTaskTrigger -AtLogOn -User $identity
$signIn.Delay = 'PT1M'
# Also run after midnight if the PC remains on, or on wake after a missed trigger.
$daily = New-ScheduledTaskTrigger -Daily -At '00:05'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 40) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 30)
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing -and $existing.Actions.Arguments -notlike ('*' + $agentScript + '*')) {
    throw "Task '$TaskName' belongs to another application; choose another task name."
}
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($signIn, $daily) -Settings $settings -Principal $principal -Description 'Run the local job agent once per PC-local day, after sign-in or wake. Drafts only; does not submit applications.' -Force | Select-Object TaskName, State
