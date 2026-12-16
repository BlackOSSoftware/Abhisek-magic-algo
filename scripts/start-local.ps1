$ErrorActionPreference = "Stop"

$root = Resolve-Path (Join-Path $PSScriptRoot "..")
$frontendDir = Join-Path $root "frontend"
$apiLog = Join-Path $root "api.log"
$apiErr = Join-Path $root "api.err.log"
$uiLog = Join-Path $root "ui.log"
$uiErr = Join-Path $root "ui.err.log"
$uiUrl = "http://127.0.0.1:3000"
$apiHealthUrl = "http://127.0.0.1:8000/health"
$browserProfileDir = Join-Path $env:TEMP "trend-magic-live-browser-profile"
$watchdogScript = Join-Path $PSScriptRoot "launcher-watchdog.ps1"
$runDir = Join-Path $root ".trader-run"
$apiPidFile = Join-Path $runDir "api.pids"
$uiPidFile = Join-Path $runDir "ui.pids"
$watchdogPidFile = Join-Path $runDir "watchdog.pid"
$databasePath = Join-Path $root "data\live.db"
$backupDir = Join-Path $root "data\backups"
$pyDepHashFile = Join-Path $runDir "requirements.sha256"
$nodeDepHashFile = Join-Path $runDir "package-lock.sha256"
$buildHashFile = Join-Path $runDir "frontend-build.sha256"

function Invoke-RequiredCommand {
  param(
    [string]$FilePath,
    [string[]]$Arguments,
    [string]$Description,
    [string]$WorkingDirectory = $null
  )

  Write-Host $Description -ForegroundColor Cyan
  if ($WorkingDirectory) {
    Push-Location $WorkingDirectory
    try {
      & $FilePath @Arguments
      if ($LASTEXITCODE -ne 0) {
        throw "$Description failed (exit code $LASTEXITCODE)."
      }
    } finally {
      Pop-Location
    }
  } else {
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
      throw "$Description failed (exit code $LASTEXITCODE)."
    }
  }
}

function Test-CommandAvailable {
  param([string]$Name)
  return $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

function Backup-AlgoDatabase {
  if (-not (Test-Path $databasePath)) {
    return
  }

  New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
  $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
  $backupPath = Join-Path $backupDir "live-$stamp.db"
  Copy-Item -LiteralPath $databasePath -Destination $backupPath -ErrorAction Stop
  Get-ChildItem -Path $backupDir -Filter "live-*.db" -File |
    Sort-Object LastWriteTime -Descending |
    Select-Object -Skip 14 |
    Remove-Item -Force -ErrorAction SilentlyContinue
  Write-Host "Database backup created: $backupPath" -ForegroundColor DarkGray
}

function Update-ProjectCode {
  if (-not (Test-CommandAvailable "git")) {
    Write-Host "Git not found; using the local project copy." -ForegroundColor Yellow
    return
  }

  $repoCheck = & git rev-parse --is-inside-work-tree 2>$null
  if ($LASTEXITCODE -ne 0 -or $repoCheck -ne "true") {
    Write-Host "Not a Git repository yet; skipping code update." -ForegroundColor Yellow
    Write-Host "After you add the git remote, Start Algo.cmd will auto-pull updates." -ForegroundColor DarkGray
    return
  }

  $changes = @(& git status --porcelain --untracked-files=no)
  if ($changes.Count -gt 0) {
    Write-Host "Local code changes found; skipping Git pull to protect your work." -ForegroundColor Yellow
    $changes | ForEach-Object { Write-Host "  $_" -ForegroundColor Yellow }
    return
  }

  Write-Host "Checking for latest Git code..." -ForegroundColor Cyan
  & git fetch --prune origin
  if ($LASTEXITCODE -ne 0) {
    Write-Host "Remote could not be reached; continuing with the local code copy." -ForegroundColor Yellow
    return
  }
  $behind = [int](& git rev-list --count "HEAD..@{u}")
  if ($LASTEXITCODE -ne 0) {
    Write-Host "No upstream branch configured; skipping Git pull." -ForegroundColor Yellow
    return
  }
  $ahead = [int](& git rev-list --count "@{u}..HEAD")
  if ($LASTEXITCODE -ne 0) {
    Write-Host "Could not compare with upstream; continuing with local code." -ForegroundColor Yellow
    return
  }

  if ($behind -eq 0 -and $ahead -eq 0) {
    Write-Host "Code is already up to date." -ForegroundColor Green
    return
  }

  if ($behind -gt 0 -and $ahead -eq 0) {
    Invoke-RequiredCommand -FilePath "git" -Arguments @("pull", "--ff-only") -Description "Downloading latest code..."
  } elseif ($behind -gt 0 -and $ahead -gt 0) {
    # Clean tree already verified above — sync to remote when histories diverged.
    Write-Host "Local branch diverged from remote; resetting to upstream..." -ForegroundColor Yellow
    Invoke-RequiredCommand -FilePath "git" -Arguments @("reset", "--hard", "@{u}") -Description "Syncing to latest remote code..."
  } else {
    Write-Host "Local branch is ahead of remote; keeping local commits." -ForegroundColor Yellow
    return
  }

  Write-Host "Code updated; restarting launcher with the new scripts..." -ForegroundColor Cyan
  $relaunch = Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", $PSCommandPath
  ) -WorkingDirectory $root.Path -Wait -PassThru -NoNewWindow
  exit $relaunch.ExitCode
}

function Ensure-PythonDependencies {
  $reqFile = Join-Path $root "requirements.txt"
  if (-not (Test-Path $reqFile)) {
    throw "requirements.txt is missing."
  }

  $pythonCmd = Get-Command "python" -ErrorAction SilentlyContinue
  if (-not $pythonCmd) {
    throw "Python is required. Install Python 3.11+ and ensure 'python' is on PATH."
  }
  $python = $pythonCmd.Source

  New-Item -ItemType Directory -Path $runDir -Force | Out-Null
  $currentHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $reqFile).Hash
  $savedHash = if (Test-Path $pyDepHashFile) { (Get-Content -LiteralPath $pyDepHashFile -Raw).Trim() } else { "" }

  $probeOut = Join-Path $env:TEMP "tm-py-probe-out.txt"
  $probeErr = Join-Path $env:TEMP "tm-py-probe-err.txt"
  $probe = Start-Process -FilePath $python -ArgumentList @(
    "-c",
    "import importlib.util,sys; mods=['MetaTrader5','fastapi','uvicorn','pandas','numpy','pydantic','dotenv']; missing=[m for m in mods if importlib.util.find_spec(m if m!='dotenv' else 'dotenv') is None]; sys.exit(0 if not missing else 1)"
  ) -Wait -PassThru -NoNewWindow -RedirectStandardOutput $probeOut -RedirectStandardError $probeErr
  $healthy = ($probe.ExitCode -eq 0)
  Remove-Item -LiteralPath $probeOut, $probeErr -Force -ErrorAction SilentlyContinue

  if (-not $healthy -or $currentHash -ne $savedHash) {
    Invoke-RequiredCommand -FilePath $python -Arguments @("-m", "pip", "install", "-r", "requirements.txt") -Description "Installing Python dependencies..."
    Set-Content -LiteralPath $pyDepHashFile -Value $currentHash
  } else {
    Write-Host "Python dependencies are ready." -ForegroundColor Green
  }
}

function Ensure-NodeDependencies {
  $lockFile = Join-Path $frontendDir "package-lock.json"
  if (-not (Test-Path $lockFile)) {
    throw "frontend\package-lock.json is missing; dependencies cannot be installed safely."
  }

  New-Item -ItemType Directory -Path $runDir -Force | Out-Null
  $currentHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $lockFile).Hash
  $savedHash = if (Test-Path $nodeDepHashFile) { (Get-Content -LiteralPath $nodeDepHashFile -Raw).Trim() } else { "" }
  $modulesPresent = Test-Path (Join-Path $frontendDir "node_modules")
  $dependenciesHealthy = $false
  if ($modulesPresent) {
    try {
      Push-Location $frontendDir
      & npm.cmd ls --depth=0 --no-audit --no-fund *> $null
      $dependenciesHealthy = $LASTEXITCODE -eq 0
    } catch {
      $dependenciesHealthy = $false
    } finally {
      Pop-Location
    }
  }
  if (-not $modulesPresent -or -not $dependenciesHealthy -or $currentHash -ne $savedHash) {
    Invoke-RequiredCommand -FilePath "npm.cmd" -Arguments @("ci", "--no-audit", "--no-fund") -Description "Installing frontend Node dependencies..." -WorkingDirectory $frontendDir
    Set-Content -LiteralPath $nodeDepHashFile -Value $currentHash
  } else {
    Write-Host "Frontend Node dependencies are ready." -ForegroundColor Green
  }
}

function Get-FrontendBuildHash {
  $hashInputs = New-Object System.Collections.Generic.List[string]
  $trackedFiles = @(
    "package-lock.json",
    "package.json",
    "next.config.js",
    "next.config.mjs",
    "next.config.ts",
    "tsconfig.json",
    "tailwind.config.ts",
    "tailwind.config.js",
    "postcss.config.js",
    "postcss.config.mjs"
  )

  foreach ($relativePath in $trackedFiles) {
    $path = Join-Path $frontendDir $relativePath
    if (Test-Path -LiteralPath $path) {
      $fileHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash
      $hashInputs.Add("$relativePath=$fileHash")
    }
  }

  foreach ($folder in @("app", "components", "lib")) {
    $folderPath = Join-Path $frontendDir $folder
    if (-not (Test-Path -LiteralPath $folderPath)) {
      continue
    }
    Get-ChildItem -LiteralPath $folderPath -File -Recurse |
      Sort-Object FullName |
      ForEach-Object {
        $relativePath = $_.FullName.Substring($frontendDir.Length + 1)
        $fileHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash
        $hashInputs.Add("$relativePath=$fileHash")
      }
  }

  $hashText = ($hashInputs | Sort-Object) -join "`n"
  $bytes = [System.Text.Encoding]::UTF8.GetBytes($hashText)
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try {
    return [System.BitConverter]::ToString($sha.ComputeHash($bytes)).Replace("-", "")
  } finally {
    $sha.Dispose()
  }
}

function Ensure-FrontendBuild {
  New-Item -ItemType Directory -Path $runDir -Force | Out-Null
  $buildIdFile = Join-Path $frontendDir ".next\BUILD_ID"
  $currentHash = Get-FrontendBuildHash
  $savedHash = if (Test-Path $buildHashFile) { (Get-Content -LiteralPath $buildHashFile -Raw).Trim() } else { "" }

  if ((Test-Path -LiteralPath $buildIdFile) -and [string]::IsNullOrWhiteSpace($savedHash)) {
    Set-Content -LiteralPath $buildHashFile -Value $currentHash
    Write-Host "Existing frontend production build found; reusing it." -ForegroundColor Green
    return
  }

  if ((Test-Path -LiteralPath $buildIdFile) -and $currentHash -eq $savedHash) {
    Write-Host "Frontend production build is already ready." -ForegroundColor Green
    return
  }

  $nextDir = Join-Path $frontendDir ".next"
  if (Test-Path -LiteralPath $nextDir) {
    Write-Host "Clearing stale Next.js build cache..." -ForegroundColor Cyan
    Remove-Item -LiteralPath $nextDir -Recurse -Force -ErrorAction Stop
  }

  Invoke-RequiredCommand -FilePath "npm.cmd" -Arguments @("run", "build") -Description "Creating frontend production build..." -WorkingDirectory $frontendDir
  Set-Content -LiteralPath $buildHashFile -Value $currentHash
}

function Stop-ProcessTree {
  param([int]$ProcessId)

  $children = Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq $ProcessId }
  foreach ($child in $children) {
    Stop-ProcessTree -ProcessId $child.ProcessId
  }
  $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
  if ($process) {
    Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
  }
}

function Get-DescendantProcessIds {
  param([int]$ProcessId)

  $ids = @($ProcessId)
  $children = Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq $ProcessId }
  foreach ($child in $children) {
    $ids += Get-DescendantProcessIds -ProcessId $child.ProcessId
  }
  return $ids
}

function Save-ProcessTreeIds {
  param(
    [System.Diagnostics.Process]$Process,
    [string]$Path
  )

  if (-not $Process) {
    return
  }

  New-Item -ItemType Directory -Path $runDir -Force | Out-Null
  Get-DescendantProcessIds -ProcessId $Process.Id | Sort-Object -Unique | Set-Content -Path $Path
}

function Stop-PidFileProcessTree {
  param([string]$Path)

  if (-not (Test-Path $Path)) {
    return
  }

  $ids = Get-Content -Path $Path -ErrorAction SilentlyContinue | Where-Object { $_ -match '^\d+$' } | ForEach-Object { [int]$_ }
  foreach ($id in ($ids | Sort-Object -Descending)) {
    Stop-ProcessTree -ProcessId $id
  }
  Remove-Item -Path $Path -Force -ErrorAction SilentlyContinue
}

function Stop-RecordedAlgoProcesses {
  Stop-PidFileProcessTree -Path $uiPidFile
  Stop-PidFileProcessTree -Path $apiPidFile
  Stop-PidFileProcessTree -Path $watchdogPidFile
}

function Stop-ExistingAlgoProcesses {
  $escapedRoot = [regex]::Escape($root.Path)
  $processes = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "node.exe" -or $_.Name -eq "cmd.exe" -or $_.Name -eq "python.exe" -or $_.Name -eq "pythonw.exe" -or $_.Name -eq "powershell.exe" -or $_.Name -eq "pwsh.exe") -and
    $_.CommandLine -match $escapedRoot -and
    (
      $_.CommandLine -match "uvicorn" -or
      $_.CommandLine -match "api\.main:app" -or
      $_.CommandLine -match "npm-cli\.js.*run (dev|start)" -or
      $_.CommandLine -match "npm(\.cmd)?\s+run\s+(dev|start)" -or
      $_.CommandLine -match "next.*(dev|start)"
    )
  }

  foreach ($process in $processes) {
    Stop-ProcessTree -ProcessId $process.ProcessId
  }
}

function Stop-LocalPortProcesses {
  param([int]$Port)

  $connections = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
  foreach ($connection in $connections) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($connection.OwningProcess)" -ErrorAction SilentlyContinue
    if (
      $process -and
      ($process.Name -eq "node.exe" -or $process.Name -eq "python.exe") -and
      $process.CommandLine -match [regex]::Escape($root.Path)
    ) {
      Stop-ProcessTree -ProcessId $process.ProcessId
    }
  }
}

function Stop-AlgoServices {
  param(
    [System.Diagnostics.Process]$ApiProcess,
    [System.Diagnostics.Process]$UiProcess,
    [System.Diagnostics.Process]$BrowserProcess
  )

  Stop-AlgoBrowser -BrowserProcess $BrowserProcess

  if ($UiProcess) {
    Stop-ProcessTree -ProcessId $UiProcess.Id
  }
  if ($ApiProcess) {
    Stop-ProcessTree -ProcessId $ApiProcess.Id
  }

  Stop-ExistingAlgoProcesses
  Stop-LocalPortProcesses -Port 3000
  Stop-LocalPortProcesses -Port 8000
  Stop-RecordedAlgoProcesses
}

function Find-ChromePath {
  $candidates = @(
    (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
    (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
  )

  foreach ($candidate in $candidates) {
    if ($candidate -and (Test-Path $candidate)) {
      return $candidate
    }
  }

  $command = Get-Command "chrome.exe" -ErrorAction SilentlyContinue
  if ($command) {
    return $command.Source
  }
  return $null
}

function Start-AlgoBrowser {
  param([string]$TargetUrl)

  $chromePath = Find-ChromePath
  if (-not $chromePath) {
    Write-Host "Chrome not found. Opening default browser instead." -ForegroundColor Yellow
    Start-Process $TargetUrl
    return $null
  }

  New-Item -ItemType Directory -Path $browserProfileDir -Force | Out-Null
  $arguments = @(
    "--app=$TargetUrl",
    "--user-data-dir=$browserProfileDir",
    "--no-first-run",
    "--disable-session-crashed-bubble"
  )
  return Start-Process -FilePath $chromePath -ArgumentList $arguments -PassThru
}

function Stop-AlgoBrowser {
  param([System.Diagnostics.Process]$BrowserProcess)

  $escapedProfile = [regex]::Escape($browserProfileDir)
  $browserProcesses = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "chrome.exe" -or $_.Name -eq "msedge.exe") -and
    $_.CommandLine -match $escapedProfile
  }
  foreach ($process in $browserProcesses) {
    Stop-ProcessTree -ProcessId $process.ProcessId
  }
  if ($BrowserProcess) {
    Stop-ProcessTree -ProcessId $BrowserProcess.Id
  }
}

function Test-AlgoBrowserWindowOpen {
  $escapedProfile = [regex]::Escape($browserProfileDir)
  $browserProcesses = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "chrome.exe" -or $_.Name -eq "msedge.exe") -and
    $_.CommandLine -match $escapedProfile
  }
  foreach ($browserProcessInfo in $browserProcesses) {
    $process = Get-Process -Id $browserProcessInfo.ProcessId -ErrorAction SilentlyContinue
    if ($process -and $process.MainWindowHandle -ne 0) {
      return $true
    }
  }
  return $false
}

function Test-AlgoBrowserProcessAlive {
  $escapedProfile = [regex]::Escape($browserProfileDir)
  $browserProcesses = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "chrome.exe" -or $_.Name -eq "msedge.exe") -and
    $_.CommandLine -match $escapedProfile
  }
  return $null -ne ($browserProcesses | Select-Object -First 1)
}

function Clear-ConsoleInputBuffer {
  # Drop leftover keypresses (esp. Enter) so startup taps don't stop the algo.
  try {
    while ([Console]::KeyAvailable) {
      [void][Console]::ReadKey($true)
    }
  } catch {
  }
}

function Wait-ForAlgoShutdownSignal {
  param([System.Diagnostics.Process]$BrowserProcess)

  Clear-ConsoleInputBuffer

  if (-not $BrowserProcess) {
    Write-Host "Browser process handle missing. Press ENTER here to stop the algo." -ForegroundColor Yellow
    Clear-ConsoleInputBuffer
    Read-Host | Out-Null
    return "manual"
  }

  $windowDeadline = (Get-Date).AddSeconds(60)
  $browserSeen = $false
  while ((Get-Date) -lt $windowDeadline -and -not $browserSeen) {
    if (Test-AlgoBrowserWindowOpen) {
      $browserSeen = $true
      break
    }
    if (Test-AlgoBrowserProcessAlive) {
      Start-Sleep -Milliseconds 500
      continue
    }
    Start-Sleep -Milliseconds 250
  }

  if (-not $browserSeen) {
    Write-Host "Chrome window was not detected. Engine will keep running." -ForegroundColor Yellow
    Write-Host "Press ENTER in this window when you want to stop API + UI." -ForegroundColor Yellow
    Clear-ConsoleInputBuffer
    Read-Host | Out-Null
    return "manual"
  }

  # Ignore accidental Enter for a few seconds after the stack is ready.
  $acceptEnterAfter = (Get-Date).AddSeconds(5)
  Clear-ConsoleInputBuffer

  while ($true) {
    try {
      if ([Console]::KeyAvailable) {
        $key = [Console]::ReadKey($true)
        if ($key.Key -eq [ConsoleKey]::Enter) {
          if ((Get-Date) -ge $acceptEnterAfter) {
            return "manual"
          }
          # Still in grace period — discard and keep running.
          continue
        }
      }
    } catch {
    }

    if (-not (Test-AlgoBrowserWindowOpen) -and -not (Test-AlgoBrowserProcessAlive)) {
      Start-Sleep -Seconds 2
      if (-not (Test-AlgoBrowserWindowOpen) -and -not (Test-AlgoBrowserProcessAlive)) {
        return "browser"
      }
    }
    Start-Sleep -Milliseconds 500
  }
}

function Resolve-PowerShellExe {
  $candidates = @(
    (Join-Path $PSHOME "powershell.exe"),
    (Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"),
    (Join-Path $env:SystemRoot "SysWOW64\WindowsPowerShell\v1.0\powershell.exe")
  )
  foreach ($candidate in $candidates) {
    if ($candidate -and (Test-Path -LiteralPath $candidate)) {
      return $candidate
    }
  }
  $fromPath = Get-Command "powershell.exe" -ErrorAction SilentlyContinue
  if ($fromPath -and $fromPath.Source) {
    return $fromPath.Source
  }
  return $null
}

function Start-LauncherWatchdog {
  $powershellExe = Resolve-PowerShellExe
  if (-not $powershellExe) {
    Write-Host "Watchdog skipped: powershell.exe not found." -ForegroundColor Yellow
    return
  }

  $arguments = @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", $watchdogScript,
    "-LauncherPid", $PID,
    "-RootPath", $root.Path,
    "-BrowserProfileDir", $browserProfileDir
  )

  try {
    $watchdog = Start-Process -FilePath $powershellExe -ArgumentList $arguments -WindowStyle Hidden -PassThru
    if ($watchdog) {
      New-Item -ItemType Directory -Path $runDir -Force | Out-Null
      Set-Content -Path $watchdogPidFile -Value $watchdog.Id
    }
  } catch {
    Write-Host "Watchdog skipped: $($_.Exception.Message)" -ForegroundColor Yellow
  }
}

function Wait-ForUrl {
  param(
    [string]$TargetUrl,
    [int]$TimeoutSeconds = 90
  )

  $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
  while ((Get-Date) -lt $deadline) {
    try {
      $response = Invoke-WebRequest -Uri $TargetUrl -UseBasicParsing -TimeoutSec 3
      if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) {
        return $true
      }
    } catch {
      Start-Sleep -Seconds 1
    }
  }
  return $false
}

function Show-LogTail {
  param(
    [string]$Title,
    [string]$Path,
    [int]$Lines = 40
  )

  Write-Host ""
  Write-Host $Title -ForegroundColor Yellow
  if (-not (Test-Path $Path)) {
    Write-Host "Log file not found: $Path" -ForegroundColor Yellow
    return
  }
  $content = Get-Content -Path $Path -Tail $Lines -ErrorAction SilentlyContinue
  if ($content) {
    $content | ForEach-Object { Write-Host $_ }
  } else {
    Write-Host "(empty)"
  }
}

function Test-StartedProcess {
  param(
    [System.Diagnostics.Process]$Process,
    [string]$Name,
    [string]$ErrorLog,
    [int]$DelaySeconds = 5
  )

  Start-Sleep -Seconds $DelaySeconds
  $running = Get-Process -Id $Process.Id -ErrorAction SilentlyContinue
  if ($running) {
    Write-Host "$Name started. PID: $($Process.Id)" -ForegroundColor Green
    return $true
  }
  Write-Host "$Name stopped during startup." -ForegroundColor Red
  Show-LogTail -Title "$Name error log:" -Path $ErrorLog
  return $false
}

function Ensure-EnvFile {
  $envFile = Join-Path $root ".env"
  $example = Join-Path $root ".env.example"
  if (-not (Test-Path $envFile) -and (Test-Path $example)) {
    Copy-Item -LiteralPath $example -Destination $envFile
    Write-Host "Created .env from .env.example — review MT5 / symbol settings." -ForegroundColor Yellow
  }
  New-Item -ItemType Directory -Path (Join-Path $root "data") -Force | Out-Null
}

# ── main ──────────────────────────────────────────────────────
Set-Location $root

Write-Host ""
Write-Host "Trend Magic Live Algo launcher" -ForegroundColor Cyan
Write-Host "Project: $root"
Write-Host ""

if (-not (Test-CommandAvailable "python")) {
  throw "Python is required. Install Python 3.11+ and ensure 'python' is on PATH."
}
if (-not (Test-CommandAvailable "node") -or -not (Test-CommandAvailable "npm.cmd")) {
  throw "Node.js and npm are required. Install the current Node.js LTS, then run Start Algo.cmd again."
}
if (-not (Test-Path $frontendDir)) {
  throw "frontend\ folder is missing."
}

Ensure-EnvFile
Backup-AlgoDatabase
Update-ProjectCode

Write-Host "Stopping old API/UI processes before dependency update..."
Stop-RecordedAlgoProcesses
Stop-ExistingAlgoProcesses
Stop-LocalPortProcesses -Port 3000
Stop-LocalPortProcesses -Port 8000
Start-Sleep -Seconds 2

Ensure-PythonDependencies
Ensure-NodeDependencies
Ensure-FrontendBuild

"" | Set-Content -Path $apiLog
"" | Set-Content -Path $apiErr
"" | Set-Content -Path $uiLog
"" | Set-Content -Path $uiErr

$python = (Get-Command "python").Source

Write-Host "Starting FastAPI engine/API on :8000..."
$apiProcess = Start-Process -FilePath $python -ArgumentList @(
  "-m", "uvicorn", "api.main:app",
  "--host", "127.0.0.1",
  "--port", "8000"
) -WorkingDirectory $root.Path -RedirectStandardOutput $apiLog -RedirectStandardError $apiErr -WindowStyle Hidden -PassThru

if (-not (Test-StartedProcess -Process $apiProcess -Name "API / engine" -ErrorLog $apiErr -DelaySeconds 4)) {
  Show-LogTail -Title "API log:" -Path $apiLog
  Read-Host "Press ENTER to close" | Out-Null
  exit 1
}
Save-ProcessTreeIds -Process $apiProcess -Path $apiPidFile

Write-Host "Waiting for API health: $apiHealthUrl"
if (-not (Wait-ForUrl -TargetUrl $apiHealthUrl -TimeoutSeconds 60)) {
  Write-Host "API did not become healthy. Check api.err.log." -ForegroundColor Red
  Show-LogTail -Title "API error log:" -Path $apiErr
  Show-LogTail -Title "API log:" -Path $apiLog
  Stop-AlgoServices -ApiProcess $apiProcess -UiProcess $null -BrowserProcess $null
  Read-Host "Press ENTER to close" | Out-Null
  exit 1
}
Write-Host "API ready." -ForegroundColor Green

Write-Host "Starting frontend dashboard on :3000..."
$uiProcess = Start-Process -FilePath "npm.cmd" -ArgumentList @("run", "start") -WorkingDirectory $frontendDir -RedirectStandardOutput $uiLog -RedirectStandardError $uiErr -WindowStyle Hidden -PassThru
if (-not (Test-StartedProcess -Process $uiProcess -Name "Frontend UI" -ErrorLog $uiErr -DelaySeconds 5)) {
  Show-LogTail -Title "UI log:" -Path $uiLog
  Stop-AlgoServices -ApiProcess $apiProcess -UiProcess $uiProcess -BrowserProcess $null
  Read-Host "Press ENTER to close" | Out-Null
  exit 1
}
Save-ProcessTreeIds -Process $uiProcess -Path $uiPidFile
Start-LauncherWatchdog

Write-Host "Waiting for dashboard: $uiUrl"
if (Wait-ForUrl -TargetUrl $uiUrl -TimeoutSeconds 90) {
  Write-Host "Dashboard ready. Opening browser..." -ForegroundColor Green
  $browserProcess = Start-AlgoBrowser -TargetUrl $uiUrl
} else {
  Write-Host "Dashboard did not respond within 90 seconds. Check ui.err.log." -ForegroundColor Yellow
  Show-LogTail -Title "UI error log:" -Path $uiErr
  Show-LogTail -Title "UI log:" -Path $uiLog
}

Write-Host ""
Write-Host "Running in one launcher window." -ForegroundColor Green
Write-Host "Dashboard: $uiUrl"
Write-Host "API:       $apiHealthUrl"
Write-Host "API log:   $apiLog"
Write-Host "UI log:    $uiLog"
Write-Host ""
Write-Host "Close the Chrome app to stop API + UI safely."
Write-Host "Or press ENTER here (after a few seconds) if you want to stop manually."
$shutdownReason = Wait-ForAlgoShutdownSignal -BrowserProcess $browserProcess
if ($shutdownReason -eq "browser") {
  Write-Host "Chrome closed. Stopping the complete algo stack..." -ForegroundColor Yellow
} else {
  Write-Host "Manual stop requested." -ForegroundColor Yellow
}

Write-Host "Stopping services..."
Stop-AlgoServices -ApiProcess $apiProcess -UiProcess $uiProcess -BrowserProcess $browserProcess
Remove-Item -Path $apiPidFile, $uiPidFile, $watchdogPidFile -Force -ErrorAction SilentlyContinue
Write-Host "Stopped. You can close this window." -ForegroundColor Green
