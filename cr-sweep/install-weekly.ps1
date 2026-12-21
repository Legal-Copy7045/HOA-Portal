# One-time setup of the WEEKLY CodeRabbit sweep on a Windows machine (Win11-VM or any small VM), as Steve,
# no admin needed. Needs: git, Python 3.11+ and the GitHub CLI (gh) signed in as Legal-Copy7045.
# Light work: 1 CPU and 1 GB of memory are plenty (it mostly waits on CodeRabbit).
#
# It:
#   1. clones HOA-Portal into $Repo (if missing) and puts sweep.py from branch claude/cr-sweep-state in $Dir
#   2. records the last swept commit (-Since, default: the full sweep's main 2ac02b0) unless $Dir\state.json exists
#   3. writes run-weekly.cmd and run-resume.cmd
#   4. registers two tasks for the current user:
#        CR-Sweep-Weekly  Sundays 10:00 PM: reviews files changed since the last sweep, files one catch-up
#                         issue per area, keeps going until done (rate limits waited out), records the new commit
#        CR-Sweep-Resume  at every logon: carries on an unfinished sweep after a restart (exits at once when
#                         nothing is unfinished or another runner holds it)
# No Claude session is needed to start, drive or finish a sweep.
param(
  [string]$Dir   = 'C:\Projects\cr-sweep',
  [string]$Repo  = 'C:\Projects\cr-sweep-repo',
  [string]$Since = '2ac02b01',
  [string]$GhCfg = '',          # gh config folder if not the default (Bruce: C:\Tools\gh-config)
  [string]$At    = '10:00PM'
)
$ErrorActionPreference = 'Stop'

function Find-Exe($name, $roots) {
  $c = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($c) { return $c.Source }
  foreach ($r in $roots) {
    $f = Get-ChildItem $r -Recurse -Filter $name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($f) { return $f.FullName }
  }
  throw "$name not found"
}
$Py  = Find-Exe 'python.exe' @('C:\Tools', "$env:LOCALAPPDATA\Programs\Python")
$Gh  = Find-Exe 'gh.exe' @('C:\Tools', "$env:ProgramFiles\GitHub CLI", "$env:LOCALAPPDATA\Programs")
$Git = Find-Exe 'git.exe' @("$env:ProgramFiles\Git\cmd")
$GhDir = Split-Path $Gh; $GitDir = Split-Path $Git; $PyDir = Split-Path $Py
if ($GhCfg) { $env:GH_CONFIG_DIR = $GhCfg }
$env:PATH = "$GhDir;$GitDir;$PyDir;$env:PATH"

& $Gh auth status
if ($LASTEXITCODE) { throw 'gh is not signed in: run  gh auth login --web  first' }

# 1. Clone (gh as git's credential helper so pushes never prompt) and the script.
New-Item -ItemType Directory -Force $Dir | Out-Null
if (-not (Test-Path "$Repo\.git")) { & $Git clone -q https://github.com/Legal-Copy7045/HOA-Portal $Repo }
& $Git -C $Repo config credential.helper ''
& $Git -C $Repo config --add credential.helper "!'$($Gh -replace '\\','/')' auth git-credential"
& $Git -C $Repo fetch -q origin main claude/cr-sweep-state
cmd /c "`"$Git`" -C $Repo show origin/claude/cr-sweep-state:cr-sweep/sweep.py > `"$Dir\sweep.py.new`"" 2>$null
if (-not (Test-Path "$Dir\sweep.py.new") -or (Get-Item "$Dir\sweep.py.new").Length -lt 1000) {
  & $Git -C $Repo fetch -q origin claude/cr-sweep-state
  cmd /c "`"$Git`" -C $Repo show FETCH_HEAD:cr-sweep/sweep.py > `"$Dir\sweep.py.new`""
}
& $Py -I -m py_compile "$Dir\sweep.py.new"
Move-Item -Force "$Dir\sweep.py.new" "$Dir\sweep.py"
New-Item -ItemType Directory -Force "$Dir\fixtures" | Out-Null
cmd /c "`"$Git`" -C $Repo show origin/claude/cr-sweep-state:cr-sweep/fixtures/pr306-sample.json > `"$Dir\fixtures\pr306-sample.json`"" 2>$null

# 2. Last swept commit.
if (Test-Path "$Dir\state.json") {
  $state = Get-Content "$Dir\state.json" -Raw | ConvertFrom-Json
  if (-not $state.finished_at) { Write-Host 'A sweep here is unfinished: the resume task will carry it on.' -ForegroundColor Yellow }
} else {
  & $Py -I "$Dir\sweep.py" seed $Since --repo $Repo --state-dir $Dir
}

# 3. Launchers.
$envs = "set PATH=$GhDir;$GitDir;$PyDir;%PATH%`r`n" + $(if ($GhCfg) { "set GH_CONFIG_DIR=$GhCfg`r`n" } else { '' })
$head = "@echo off`r`n$envs" + "cd /d $Dir`r`n"
$common = "--repo $Repo --state-dir $Dir >> $Dir\run-output.log 2>&1"
Set-Content -Encoding ASCII "$Dir\run-weekly.cmd" ($head + "`"$Py`" -I $Dir\sweep.py weekly $common`r`n")
Set-Content -Encoding ASCII "$Dir\run-resume.cmd" ($head + "`"$Py`" -I $Dir\sweep.py run $common`r`n")

# 4. Tasks (current user, while logged on).
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable `
  -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -Force -TaskName 'CR-Sweep-Weekly' -Settings $settings `
  -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At $At) `
  -Action (New-ScheduledTaskAction -Execute "$Dir\run-weekly.cmd") | Out-Null
Register-ScheduledTask -Force -TaskName 'CR-Sweep-Resume' -Settings $settings `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) `
  -Action (New-ScheduledTaskAction -Execute "$Dir\run-resume.cmd") | Out-Null

& $Py -I "$Dir\sweep.py" status --repo $Repo --state-dir $Dir
Write-Host "`nDone. Weekly CodeRabbit sweep: Sundays $At. Pause any time: create $Dir\PAUSE." -ForegroundColor Green
Write-Host "Progress: branch claude/cr-sweep-state. Findings: GitHub issues labelled catch-up." -ForegroundColor Green
