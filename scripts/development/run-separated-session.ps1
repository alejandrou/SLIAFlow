[CmdletBinding()]
param(
    # Leave the stand-in out: IUMA's acquisition app serves the cube port.
    [switch]$RealApp,

    # The recorded cube the stand-in sends (default: the stand-in's own, S-N-002-04).
    [string]$Cube = "",

    # Where the app, or the stand-in, serves its HS cube port.
    [string]$AppHost = "127.0.0.1",
    [ValidateRange(1, 65535)]
    [int]$AppPort = 18946,

    # Arguments passed on to the stand-in, for example "--app-header".
    [string[]]$StandInArguments = @()
)

# The separated session of ADR-0008 (SLIA-047): the stand-in for IUMA's app and
# the HS cube distributor, each in a process of its own, with their lines shown
# here as they are printed. SLIA-048 and SLIA-049 add UC2 and UC1. Ctrl+C stops
# the processes this session started, and nothing else.

$ErrorActionPreference = "Stop"

$repositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
$pythonPath = Join-Path $repositoryRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    Write-Host "ERROR: The repository virtual environment is missing: $pythonPath" -ForegroundColor Red
    Write-Host "Create it as tools\simulators\README.md says."
    exit 1
}
if ($AppPort -lt 2) {
    Write-Host "ERROR: The app's HS cube port is its base port + 2; $AppPort has no base port." -ForegroundColor Red
    exit 1
}

# The processes this session started, by ID, with the .venv launcher's
# interpreter under each. Each entry holds its process open, so Windows cannot
# give that ID to another process while the session refers to it. The same
# rules as run-slicer-tests.ps1.
function Update-ProcessTree {
    param([System.Collections.Generic.Dictionary[int, object]]$Tree)

    $snapshot = @(Get-CimInstance -ClassName Win32_Process -Property ProcessId, ParentProcessId, CreationDate, Name)
    do {
        $added = $false
        foreach ($entry in $snapshot) {
            $id = [int]$entry.ProcessId
            $parentId = [int]$entry.ParentProcessId
            if ($Tree.ContainsKey($id) -or -not $Tree.ContainsKey($parentId)) {
                continue
            }
            # A process created before its recorded parent was started by an
            # earlier process that had the same ID, so it is not this session's.
            if ($entry.CreationDate -lt $Tree[$parentId].Created) {
                continue
            }
            try {
                $candidate = [System.Diagnostics.Process]::GetProcessById($id)
                $null = $candidate.SafeHandle
            }
            catch {
                continue
            }
            if ([math]::Abs(($candidate.StartTime - $entry.CreationDate).TotalMilliseconds) -ge 1) {
                $candidate.Dispose()
                continue
            }
            $Tree[$id] = [pscustomobject]@{ Process = $candidate; Created = $entry.CreationDate; Name = $entry.Name }
            $added = $true
        }
    } while ($added)
}

function Stop-ProcessTree {
    param([System.Collections.Generic.Dictionary[int, object]]$Tree)

    $stopped = [System.Collections.Generic.List[string]]::new()
    for ($pass = 0; $pass -lt 3; $pass++) {
        Update-ProcessTree -Tree $Tree
        $running = @($Tree.Values | Where-Object { -not $_.Process.HasExited })
        if ($running.Count -eq 0) {
            break
        }
        foreach ($member in $running) {
            try {
                $member.Process.Kill()
                $stopped.Add("$($member.Name) ($($member.Process.Id))")
            }
            catch { }
        }
        foreach ($member in $running) {
            [void]$member.Process.WaitForExit(5000)
        }
    }
    if ($stopped.Count -gt 0) {
        Write-Host "[session] Stopped $($stopped.Count) processes this session started: $($stopped -join ', ')"
    }
    $survivors = @($Tree.Values | Where-Object { -not $_.Process.HasExited } | ForEach-Object { "$($_.Name) ($($_.Process.Id))" })
    if ($survivors.Count -gt 0) {
        Write-Host "[session] WARNING: still running after the stop: $($survivors -join ', ')" -ForegroundColor Red
    }
}

function Start-SessionProcess {
    param([string]$Label, [string]$Folder, [string[]]$Arguments)

    $startInfo = [System.Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $pythonPath
    if ($null -ne $startInfo.PSObject.Properties["ArgumentList"]) {
        foreach ($argument in $Arguments) {
            [void]$startInfo.ArgumentList.Add($argument)
        }
    }
    else {
        # Windows PowerShell 5.1: one command line, each argument quoted.
        $startInfo.Arguments = ($Arguments | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join " "
    }
    $startInfo.WorkingDirectory = Join-Path $repositoryRoot $Folder
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.Environment["PYTHONUNBUFFERED"] = "1"
    $process = [System.Diagnostics.Process]::Start($startInfo)
    $tree[$process.Id] = [pscustomobject]@{ Process = $process; Created = $process.StartTime; Name = "$Label launcher" }
    Write-Host "[session] Started the $Label, PID $($process.Id)."
    return [pscustomobject]@{
        Label = $Label
        Process = $process
        Readers = @(
            [pscustomobject]@{ Reader = $process.StandardOutput; Line = $process.StandardOutput.ReadLineAsync() },
            [pscustomobject]@{ Reader = $process.StandardError; Line = $process.StandardError.ReadLineAsync() }
        )
    }
}

# Shows each finished line, marked with its process unless it already says
# which it is; returns false once both of the process's streams have ended.
function Show-Lines {
    param($Session)

    $open = $false
    foreach ($reader in $Session.Readers) {
        while ($null -ne $reader.Line -and $reader.Line.IsCompleted) {
            $line = $reader.Line.Result
            if ($null -eq $line) {
                $reader.Line = $null
                break
            }
            if ($line.StartsWith("[")) {
                Write-Host $line
            }
            else {
                Write-Host "[$($Session.Label)] $line"
            }
            $reader.Line = $reader.Reader.ReadLineAsync()
        }
        if ($null -ne $reader.Line) {
            $open = $true
        }
    }
    return $open
}

$tree = [System.Collections.Generic.Dictionary[int, object]]::new()
$sessions = [System.Collections.Generic.List[object]]::new()
$exitCode = 0

Write-Host "[session] Prototype software, not clinically validated."
try {
    if (-not $RealApp) {
        $standInCommand = @("-m", "stratum_sim.iuma_app_standin", "--base-port", "$($AppPort - 2)")
        if ($Cube) {
            # Relative to PowerShell's current location, which .NET's current
            # directory does not follow.
            $cubePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Cube)
            $standInCommand += @("--cube", $cubePath)
        }
        $standInCommand += $StandInArguments
        $sessions.Add((Start-SessionProcess -Label "stand-in" -Folder "tools\simulators" -Arguments $standInCommand))
    }
    else {
        Write-Host "[session] -RealApp: IUMA's app is to serve its HS cube port on ${AppHost}:$AppPort."
    }
    $sessions.Add((Start-SessionProcess -Label "distributor" -Folder "tools\processing" -Arguments @(
        "-m", "stratum_processing.distributor", "--app-host", $AppHost, "--app-port", "$AppPort")))
    Write-Host "[session] Press Ctrl+C to stop the session."

    while ($true) {
        foreach ($session in $sessions) {
            $open = Show-Lines -Session $session
            if (-not $open -and $session.Process.HasExited) {
                Write-Host "[session] The $($session.Label) ended with exit code $($session.Process.ExitCode); stopping the session." -ForegroundColor Red
                $exitCode = 1
            }
        }
        if ($exitCode -ne 0) {
            break
        }
        Start-Sleep -Milliseconds 50
    }
}
finally {
    # Also on Ctrl+C, which ends the loop above.
    Stop-ProcessTree -Tree $tree
    foreach ($session in $sessions) {
        [void](Show-Lines -Session $session)
    }
    Write-Host "[session] stopped."
}
exit $exitCode
