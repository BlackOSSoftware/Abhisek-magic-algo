param(
  [Parameter(Mandatory = $true)]
  [int]$LauncherPid,

  [Parameter(Mandatory = $true)]
  [string]$RootPath,

  [Parameter(Mandatory = $true)]
  [string]$BrowserProfileDir
)

$ErrorActionPreference = "SilentlyContinue"

$RunDir = Join-Path $RootPath ".trader-run"
$ApiPidFile = Join-Path $RunDir "api.pids"
$UiPidFile = Join-Path $RunDir "ui.pids"
$WatchdogPidFile = Join-Path $RunDir "watchdog.pid"

function Stop-ProcessTree {
  param([int]$ProcessId)

  $children = Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq $ProcessId }
  foreach ($child in $children) {
    Stop-ProcessTree -ProcessId $child.ProcessId
  }
  Stop-Process -Id $ProcessId -Force
}

function Stop-PidFileProcessTree {
  param([string]$Path)

  if (-not (Test-Path $Path)) {
    return
  }

  $ids = Get-Content -Path $Path | Where-Object { $_ -match '^\d+$' } | ForEach-Object { [int]$_ }
  foreach ($id in ($ids | Sort-Object -Descending)) {
    Stop-ProcessTree -ProcessId $id
  }
  Remove-Item -Path $Path -Force
}

function Stop-AlgoProcesses {
  $escapedRoot = [regex]::Escape($RootPath)
  $processes = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "node.exe" -or $_.Name -eq "cmd.exe" -or $_.Name -eq "python.exe" -or $_.Name -eq "pythonw.exe" -or $_.Name -eq "powershell.exe" -or $_.Name -eq "pwsh.exe") -and
    $_.CommandLine -match $escapedRoot -and
    (
      $_.CommandLine -match "uvicorn" -or
      $_.CommandLine -match "api\.main:app" -or
      $_.CommandLine -match "npm-cli\.js.*run (dev|start)" -or
      $_.CommandLine -match "next.*(dev|start)"
    )
  }

  foreach ($process in $processes) {
    Stop-ProcessTree -ProcessId $process.ProcessId
  }

  foreach ($port in @(3000, 8000)) {
    $connections = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    foreach ($connection in $connections) {
      $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($connection.OwningProcess)" -ErrorAction SilentlyContinue
      if (
        $process -and
        ($process.Name -eq "node.exe" -or $process.Name -eq "python.exe") -and
        $process.CommandLine -match $escapedRoot
      ) {
        Stop-ProcessTree -ProcessId $process.ProcessId
      }
    }
  }
}

function Stop-AlgoBrowser {
  $escapedProfile = [regex]::Escape($BrowserProfileDir)
  $browserProcesses = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "chrome.exe" -or $_.Name -eq "msedge.exe") -and
    $_.CommandLine -match $escapedProfile
  }
  foreach ($process in $browserProcesses) {
    Stop-ProcessTree -ProcessId $process.ProcessId
  }
}

function Test-AlgoBrowserWindowOpen {
  $escapedProfile = [regex]::Escape($BrowserProfileDir)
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
  $escapedProfile = [regex]::Escape($BrowserProfileDir)
  $browserProcesses = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "chrome.exe" -or $_.Name -eq "msedge.exe") -and
    $_.CommandLine -match $escapedProfile
  }
  return $null -ne ($browserProcesses | Select-Object -First 1)
}

$browserSeen = $false
while ($true) {
  $launcherAlive = Get-Process -Id $LauncherPid -ErrorAction SilentlyContinue
  $browserOpen = (Test-AlgoBrowserWindowOpen) -or (Test-AlgoBrowserProcessAlive)

  if ($browserOpen) {
    $browserSeen = $true
  }

  # Launcher console closed (X / taskkill) → always tear down API+UI.
  # Do not wait for Chrome; orphans were left running when only the CMD died.
  if (-not $launcherAlive) {
    break
  }

  if ($browserSeen -and -not $browserOpen) {
    Start-Sleep -Seconds 2
    $browserOpen = (Test-AlgoBrowserWindowOpen) -or (Test-AlgoBrowserProcessAlive)
    if (-not $browserOpen) {
      break
    }
  }

  Start-Sleep -Seconds 1
}

Start-Sleep -Seconds 1
Stop-AlgoBrowser
Stop-PidFileProcessTree -Path $UiPidFile
Stop-PidFileProcessTree -Path $ApiPidFile
Stop-AlgoProcesses
Remove-Item -Path $WatchdogPidFile -Force -ErrorAction SilentlyContinue
