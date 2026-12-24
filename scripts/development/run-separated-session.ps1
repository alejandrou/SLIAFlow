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
    [string[]]$StandInArguments = @(),

    # Arguments passed on to the distributor, for example its ports:
    # "--uc2-port","28953". The UC1 or UC2 process is then told the same port
    # in -Uc1Command or -Uc2Command, with --distributor-port.
    [string[]]$DistributorArguments = @(),

    # Leave the UC1 app out, to stop and start it from a console of its own:
    # cd tools\processing; ..\..\.venv\Scripts\python.exe -m stratum_processing.uc1_app
    [switch]$NoUc1,

    # The Python arguments that start the UC1 app, from tools\processing, and
    # any of its options. "-m","stratum_processing.uc1" is the same process
    # without a window. The processing tests give tests\fake_uc1.py
    # --uc1-process, a slow stand-in for UC1's program, to check the stop below.
    [string[]]$Uc1Command = @("-m", "stratum_processing.uc1_app"),

    # How long the UC1 process is given to end its run and stop by itself
    # before it is killed.
    [ValidateRange(1, 300)]
    [int]$Uc1StopSec = 20,

    # Leave the UC2 app out, to stop and start it from a console of its own:
    # cd tools\processing; ..\..\.venv\Scripts\python.exe -m stratum_processing.uc2_app
    [switch]$NoUc2,

    # The Python arguments that start the UC2 app, from tools\processing, and
    # any of its options. "-m","stratum_processing.uc2" is the same process
    # without a window. The processing tests give tests\fake_uc2.py
    # --uc2-process, a slow stand-in for UC2's program, to check the stop below.
    [string[]]$Uc2Command = @("-m", "stratum_processing.uc2_app"),

    # How long the UC2 process is given to end its run and stop by itself
    # before it is killed.
    [ValidateRange(1, 300)]
    [int]$Uc2StopSec = 20
)

# The separated session of ADR-0008: the stand-in for IUMA's app, the HS cube
# distributor (SLIA-047), and the UC1 and UC2 apps, which are the UC1 process
# (SLIA-049) and the UC2 process (SLIA-048) with a window each (SLIA-057). Each
# is a process of its own, with its lines shown here as they are printed.
# Ctrl+C stops the processes this session started, UC1's and UC2's own runs
# among them, and nothing else.
#
# UC1 and UC2 do not depend on each other: if one of them ends by itself, the
# session says so, reclaims the lock its run left, and goes on without it.
# Closing its window is a normal end, and leaves no lock. If the stand-in or
# the distributor ends, the session stops.
#
# The UC1 and UC2 processes are asked to stop first: the standard input of
# each, which only this session holds, is closed, and each kills its run,
# releases its build's lock (build\uc1\UC1, build\uc2) and deletes the cube
# it wrote. One still running after its own -Uc1StopSec or -Uc2StopSec is killed
# then, with what it started, while the other keeps the rest of its time. Every
# other process is killed after them. If one of them had to be killed, or did
# not stop cleanly, the lock its run left is reclaimed with that process's
# --reclaim-build-lock, which deletes it only if one of this session's
# processes held it and neither that process nor any program of the build
# still runs.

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
    param([string]$Label, [string]$Folder, [string[]]$Arguments, [switch]$StopsOnInputClose,
        [int]$StopSec = 0, [string[]]$ReclaimCommand = @())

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
    # A process that stops when its standard input closes is given a pipe that
    # only this session can close.
    $startInfo.RedirectStandardInput = [bool]$StopsOnInputClose
    $startInfo.Environment["PYTHONUNBUFFERED"] = "1"
    $process = [System.Diagnostics.Process]::Start($startInfo)
    $tree[$process.Id] = [pscustomobject]@{ Process = $process; Created = $process.StartTime; Name = "$Label launcher" }
    Write-Host "[session] Started the $Label, PID $($process.Id)."
    return [pscustomobject]@{
        Label = $Label
        Process = $process
        StopsOnInputClose = [bool]$StopsOnInputClose
        StopSec = $StopSec
        ReclaimCommand = $ReclaimCommand
        StoppedCleanly = $false
        # Ended by itself while the session goes on (UC1 or UC2).
        Ended = $false
        LockReclaimed = $false
        # Whether a line was read from it, and its interpreter then recorded.
        HasPrinted = $false
        InTree = $false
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
            $Session.HasPrinted = $true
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

# Kills one of the session's processes and what it started, and nothing else.
function Stop-SessionTree {
    param($Session)

    # Recorded in the session's tree first: Restore-BuildLocks looks there for
    # the owner of a lock left behind.
    Update-ProcessTree -Tree $tree
    $own = [System.Collections.Generic.Dictionary[int, object]]::new()
    $own[$Session.Process.Id] = $tree[$Session.Process.Id]
    Stop-ProcessTree -Tree $own
}

# Asks each process that stops when its standard input closes to stop, and
# shows its lines until it has. One that has not once its own StopSec have
# passed is killed then; the others keep the rest of theirs.
function Stop-SessionsByInput {
    param($Sessions)

    $asked = @($Sessions | Where-Object { $_.StopsOnInputClose -and -not $_.Process.HasExited })
    if ($asked.Count -eq 0) {
        return
    }
    foreach ($session in $asked) {
        Write-Host "[session] Asking the $($session.Label) to stop."
        try {
            $session.Process.StandardInput.Close()
        }
        catch { }
    }
    $askedAt = [DateTime]::UtcNow
    $waiting = $asked
    while ($waiting.Count -gt 0) {
        foreach ($session in $asked) {
            [void](Show-Lines -Session $session)
        }
        $waiting = @(foreach ($session in $waiting) {
            if ($session.Process.HasExited) {
                $session.StoppedCleanly = ($session.Process.ExitCode -eq 0)
                Write-Host "[session] The $($session.Label) stopped by itself with exit code $($session.Process.ExitCode)."
            }
            elseif ([DateTime]::UtcNow -lt $askedAt.AddSeconds($session.StopSec)) {
                $session
            }
            else {
                Write-Host "[session] WARNING: the $($session.Label) did not stop within $($session.StopSec) s; it is killed." -ForegroundColor Red
                Stop-SessionTree -Session $session
            }
        })
        if ($waiting.Count -gt 0) {
            Start-Sleep -Milliseconds 50
        }
    }
}

# Reclaims the build lock a UC1 or UC2 process that did not stop cleanly may
# have left, if it was one of this session's processes: after the kill, and as
# soon as one ends by itself. One reclaimed is not looked at again, as a process
# started since in another window may hold the lock.
function Restore-BuildLocks {
    param($Sessions)

    $unclean = @($Sessions | Where-Object { $_.StopsOnInputClose -and -not $_.StoppedCleanly -and -not $_.LockReclaimed })
    if ($unclean.Count -eq 0) {
        return
    }
    $owners = @($tree.Keys | ForEach-Object { "--lock-owner"; "$_" })
    Push-Location -LiteralPath (Join-Path $repositoryRoot "tools\processing")
    try {
        foreach ($session in $unclean) {
            Write-Host "[session] The $($session.Label) did not stop cleanly: reclaiming the build lock its run may have left."
            & $pythonPath @($session.ReclaimCommand) "--reclaim-build-lock" @owners 2>&1 | ForEach-Object { Write-Host "$_" }
            if ($LASTEXITCODE -eq 0) {
                $session.LockReclaimed = $true
            }
            else {
                Write-Host "[session] WARNING: the $($session.Label)'s build lock stays; see the line above." -ForegroundColor Red
            }
        }
    }
    finally {
        Pop-Location
    }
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
    $sessions.Add((Start-SessionProcess -Label "distributor" -Folder "tools\processing" -Arguments (@(
        "-m", "stratum_processing.distributor", "--app-host", $AppHost, "--app-port", "$AppPort") + $DistributorArguments)))
    if (-not $NoUc1) {
        # It connects to the distributor's UC1 port, 18952, and keeps trying
        # until the distributor serves it; Slicer reads its images on 18954.
        $sessions.Add((Start-SessionProcess -Label "uc1" -Folder "tools\processing" -StopsOnInputClose -StopSec $Uc1StopSec -ReclaimCommand $Uc1Command -Arguments (
            @($Uc1Command) + @("--stop-on-stdin-close"))))
    }
    else {
        Write-Host "[session] -NoUc1: start the UC1 app from a console of its own."
    }
    if (-not $NoUc2) {
        # It connects to the distributor's UC2 port, 18953, and keeps trying
        # until the distributor serves it; Slicer reads its maps on 18956.
        $sessions.Add((Start-SessionProcess -Label "uc2" -Folder "tools\processing" -StopsOnInputClose -StopSec $Uc2StopSec -ReclaimCommand $Uc2Command -Arguments (
            @($Uc2Command) + @("--stop-on-stdin-close"))))
    }
    else {
        Write-Host "[session] -NoUc2: start the UC2 app from a console of its own."
    }
    Write-Host "[session] Press Ctrl+C to stop the session."

    while ($true) {
        foreach ($session in $sessions) {
            if ($session.Ended) {
                continue
            }
            $open = Show-Lines -Session $session
            if ($session.HasPrinted -and -not $session.InTree) {
                # The interpreter under the .venv launcher runs by now. Recorded
                # while it does, it is still known as a lock's owner once dead.
                Update-ProcessTree -Tree $tree
                $session.InTree = $true
            }
            if (-not $open -and $session.Process.HasExited -and $session.StopsOnInputClose) {
                $session.Ended = $true
                $session.StoppedCleanly = ($session.Process.ExitCode -eq 0)
                if ($session.StoppedCleanly) {
                    Write-Host "[session] The $($session.Label) was closed. The session goes on without it; it can be started again from a console of its own."
                }
                else {
                    Write-Host "[session] WARNING: the $($session.Label) ended with exit code $($session.Process.ExitCode). The session goes on without it; it can be started again from a console of its own." -ForegroundColor Red
                }
                # A program it left running is recorded, to be stopped with the session.
                Update-ProcessTree -Tree $tree
                Restore-BuildLocks -Sessions @($session)
            }
            elseif (-not $open -and $session.Process.HasExited) {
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
    Stop-SessionsByInput -Sessions $sessions
    Stop-ProcessTree -Tree $tree
    foreach ($session in $sessions) {
        [void](Show-Lines -Session $session)
    }
    Restore-BuildLocks -Sessions $sessions
    Write-Host "[session] stopped."
}
exit $exitCode
