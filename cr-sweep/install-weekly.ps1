# One-time setup on Bruce (Windows PowerShell, as Steve, no admin needed) for the WEEKLY CodeRabbit sweep.
# Run it only after the full sweep has finished (it checks). It:
#   1. updates C:\Projects\cr-sweep\sweep.py from the branch claude/cr-sweep-state
#   2. writes run-weekly.cmd and run-resume.cmd next to it
#   3. replaces the old CR-Sweep task with two tasks:
#        CR-Sweep-Weekly  Sundays 10:00 PM: reviews files changed since the last sweep, files one
#                         catch-up issue per area, then keeps going until done (rate limits waited out)
#        CR-Sweep-Resume  at every logon: carries on an unfinished sweep after a restart (exits at once
#                         when nothing is unfinished or another runner holds it)
# No Claude session is needed to start, drive or finish a sweep.
$ErrorActionPreference = 'Stop'
$Dir   = 'C:\Projects\cr-sweep'
$Repo  = 'C:\Projects\cr-sweep-repo'
$GhDir = 'C:\Tools\gh\bin'
$GhCfg = 'C:\Tools\gh-config'

$py = Get-ChildItem 'C:\Tools' -Recurse -Filter python.exe -ErrorAction SilentlyContinue |
      Where-Object { $_.FullName -match 'Python312' } | Select-Object -First 1
if (-not $py) { throw 'python.exe not found under C:\Tools' }
$Py = $py.FullName

# 1. Refuse while the full sweep is still running.
$state = Get-Content "$Dir\state.json" -Raw | ConvertFrom-Json
if (-not $state.finished_at) {
  $left = ($state.chunks | Where-Object { $_.phase -ne 'done' -and $_.phase -ne 'failed' }).Count
  Write-Host "The full sweep is still running ($left areas left). Run this again once it has finished." -ForegroundColor Yellow
  exit 1
}

# 2. New sweep.py (cmd redirect keeps the bytes exact).
git -C $Repo fetch -q origin claude/cr-sweep-state
cmd /c "git -C $Repo show FETCH_HEAD:cr-sweep/sweep.py > $Dir\sweep.py.new"
& $Py -I -m py_compile "$Dir\sweep.py.new"
Move-Item -Force "$Dir\sweep.py.new" "$Dir\sweep.py"
Write-Host "sweep.py updated"

# 3. Launchers.
$head = "@echo off`r`nset GH_CONFIG_DIR=$GhCfg`r`nset PATH=$GhDir;%PATH%`r`ncd /d $Dir`r`n"
$common = "--repo $Repo --state-dir $Dir >> $Dir\run-output.log 2>&1"
Set-Content -Encoding ASCII "$Dir\run-weekly.cmd" ($head + "`"$Py`" -I $Dir\sweep.py weekly $common`r`n")
Set-Content -Encoding ASCII "$Dir\run-resume.cmd" ($head + "`"$Py`" -I $Dir\sweep.py run $common`r`n")

# 4. Tasks (current user, runs while Steve is logged on, like the CI runners).
Unregister-ScheduledTask -TaskName 'CR-Sweep' -Confirm:$false -ErrorAction SilentlyContinue
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable `
  -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$weekly = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 10:00PM
$logon  = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
Register-ScheduledTask -Force -TaskName 'CR-Sweep-Weekly' -Settings $settings -Trigger $weekly `
  -Action (New-ScheduledTaskAction -Execute "$Dir\run-weekly.cmd") | Out-Null
Register-ScheduledTask -Force -TaskName 'CR-Sweep-Resume' -Settings $settings -Trigger $logon `
  -Action (New-ScheduledTaskAction -Execute "$Dir\run-resume.cmd") | Out-Null

# 5. Check: GitHub sign-in and a status line.
$env:GH_CONFIG_DIR = $GhCfg; $env:PATH = "$GhDir;$env:PATH"
& "$GhDir\gh.exe" auth status
& $Py -I "$Dir\sweep.py" status --repo $Repo --state-dir $Dir
Write-Host "`nDone. Weekly sweep: Sundays 10:00 PM. Pause any time: create the file $Dir\PAUSE." -ForegroundColor Green
Write-Host "Progress and findings: branch claude/cr-sweep-state, issues labelled catch-up." -ForegroundColor Green
