[CmdletBinding()]
param(
    # Leave the stand-in out: IUMA's acquisition app serves the cube port. This is
    # the default with -Start, so that only what is sent from the app is computed.
    [switch]$RealApp,

    # With -Start: use the stand-in, which sends a recorded cube and a live view by
    # itself. -Cube and -StandInArguments ask for it too.
    [switch]$StandIn,

    # The recorded cube the stand-in sends (default: the stand-in's own, S-N-002-04).
    [string]$Cube = "",

    # A recorded capture's folder, with raw_data, WR, DR and DR_WR (SLIA-051): the
    # stand-in sends its raw cube, and the distributor calibrates it with that same
    # capture's references. The calibration is provisional, not confirmed by IUMA.
    # The raw cube does not say which variant applies, so both settings are needed:
    # 1301 and on for IUMA's 1301-sample captures; 1080 and off for S-N-002-04 and
    # S-N-003-01. The cube, the ports and the calibration cannot then be set in
    # -StandInArguments or -DistributorArguments too.
    # None of this is needed with -Start, which gives the distributor the captures in
    # input: a raw cube that is one of them, from the app or from -Cube, is recognised
    # by its values and calibrated with that capture's own references and variant.
    [string]$RawCapture = "",
    [ValidateRange(0, 65535)]
    [int]$CropSamples = 0,
    [ValidateSet("", "on", "off")]
    [string]$BandAveraging = "",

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
    [int]$Uc2StopSec = 20,

    # What uc1_start, uc2_start and stratum_start give: open this window, with all
    # it needs and the LiveView relay. If a session started this way runs already,
    # the window is added to it instead. It stops when its last window is closed.
    [ValidateSet("", "uc1", "uc2", "stratum")]
    [string]$Start = "",

    # The Python arguments that start the combined window, and how long it is given
    # to stop, as for UC1 and UC2 above.
    [string[]]$StratumCommand = @("-m", "stratum_processing.stratum_app"),
    [ValidateRange(1, 300)]
    [int]$StratumStopSec = 20,

    # Arguments passed on to the LiveView relay, for example its ports.
    [string[]]$RelayArguments = @(),

    # Where a session started with -Start is found by the next one.
    [string]$SessionFolder = ""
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
# With -Start (SLIA-058) one window is opened, the LiveView relay (ADR-0009) runs
# too, and the session ends with its last window. One such session runs at a time:
# it holds session.lock in build\session open. A second -Start finds it held, leaves
# <its process ID>.request there, and the running session opens the window and
# answers in <its process ID>.answer. So one session owns every process, however
# many consoles asked for one. Without LiveView the session goes on.
#
# The relay and the combined window are given the same token, new in each session. The
# relay gives it to the window first, and the window shows no picture from a sender
# that did not: another program at the relay's port is never taken for the live view.
# If the relay cannot start, the window is told why and shows that.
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

# The first of $Controlled that $Arguments names, or $null. argparse takes the last
# of two, "--name=value" as well as "--name", and any clear abbreviation of a name.
function Find-ControlledOption {
    param([string[]]$Arguments, [string[]]$Controlled)

    foreach ($argument in $Arguments) {
        $name = "$argument".Split("=")[0]
        if ($name.StartsWith("--")) {
            foreach ($option in $Controlled) {
                if ($option.StartsWith($name, [System.StringComparison]::OrdinalIgnoreCase)) {
                    return $option
                }
            }
        }
    }
    return $null
}

if ($RawCapture) {
    if ($Cube -or $RealApp) {
        Write-Host "ERROR: -RawCapture names the cube the stand-in sends: leave out -Cube and -RealApp." -ForegroundColor Red
        exit 1
    }
    if ($CropSamples -eq 0 -or -not $BandAveraging) {
        Write-Host "ERROR: -RawCapture needs -CropSamples and -BandAveraging too: the raw cube does not say which variant applies." -ForegroundColor Red
        exit 1
    }
    # With "--app-header" the cube does not say which capture it is, so nothing
    # after this point would notice another cube, or another sender's.
    if ($AppHost -ne "127.0.0.1") {
        Write-Host "ERROR: -RawCapture is sent by this session's own stand-in: leave out -AppHost." -ForegroundColor Red
        exit 1
    }
    $passedOn = @(
        @("-StandInArguments", (Find-ControlledOption $StandInArguments @("--cube", "--base-port"))),
        @("-DistributorArguments", (Find-ControlledOption $DistributorArguments @("--app-host", "--app-port",
            "--references", "--references-of", "--crop-samples", "--band-averaging", "--captures")))
    )
    foreach ($pair in $passedOn) {
        if ($pair[1]) {
            Write-Host "ERROR: -RawCapture sets $($pair[1]) itself: leave it out of $($pair[0]). For another port, use -AppPort." -ForegroundColor Red
            exit 1
        }
    }
    # Relative to PowerShell's current location, as -Cube is.
    $capturePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RawCapture).TrimEnd("\", "/")
    $Cube = Join-Path $capturePath "raw_data.hdr"
    $DistributorArguments += @("--references", $capturePath, "--references-of", (Split-Path -Leaf $capturePath),
        "--crop-samples", "$CropSamples", "--band-averaging", $BandAveraging)
}
elseif ($CropSamples -ne 0 -or $BandAveraging) {
    Write-Host "ERROR: -CropSamples and -BandAveraging go with -RawCapture." -ForegroundColor Red
    exit 1
}

if ($Start -and -not $RawCapture) {
    $capturesPath = Join-Path $repositoryRoot "input"
    $named = Find-ControlledOption $DistributorArguments @("--captures", "--references", "--references-of",
        "--crop-samples", "--band-averaging")
    if (-not $named -and (Test-Path -LiteralPath $capturesPath -PathType Container)) {
        $DistributorArguments += @("--captures", $capturesPath)
    }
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
        [int]$StopSec = 0, [string[]]$ReclaimCommand = @(), [switch]$Optional)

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
        # The session goes on without it.
        Optional = [bool]$Optional
        StopSec = $StopSec
        ReclaimCommand = $ReclaimCommand
        StoppedCleanly = $false
        # Ended by itself while the session goes on (a window, or the relay).
        Ended = $false
        LockReclaimed = $false
        # Whether a line was read from it, and its interpreter then recorded.
        HasPrinted = $false
        InTree = $false
        # Whether it said it was ready, and the last error it told.
        Ready = $false
        LastError = ""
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
            if ($line -match '^(\[[\w-]+\] )?ready\b') {
                $Session.Ready = $true
            }
            elseif ($line -match '^(?:\[[\w-]+\] )?ERROR: (.+)$') {
                $Session.LastError = $Matches[1]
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

# What the combined window is told of the relay, once it listens or has ended: the
# session's token, and why there is no live view if it could not start. A relay that
# takes longer is not waited for: the window tries again, and the token still holds.
function Get-LiveArguments {
    $relay = $sessions | Where-Object { $_.Label -eq "live-relay" } | Select-Object -First 1
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    $open = $true
    while ($open -and -not $relay.Ready -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 50
        $open = Show-Lines -Session $relay
    }
    if (-not $open) {
        # Its output has ended, and so has it, or it is about to.
        [void]$relay.Process.WaitForExit(5000)
    }
    "--live-token"
    $liveToken
    if ($relay.Process.HasExited) {
        "--live-error"
        if ($relay.LastError) { $relay.LastError } else { "It ended with exit code $($relay.Process.ExitCode)." }
    }
}

# Starts one window's process: "uc1", "uc2" or "stratum", with both. It keeps trying
# until the distributor serves its port (18952 and 18953); Slicer reads the results
# on 18954 and 18956.
function Start-WindowProcess {
    param([string]$Label)

    $command, $stopSec = switch ($Label) {
        "uc1" { $Uc1Command, $Uc1StopSec }
        "uc2" { $Uc2Command, $Uc2StopSec }
        "stratum" { $StratumCommand, $StratumStopSec }
    }
    $liveArguments = if ($Label -eq "stratum") { @(Get-LiveArguments) } else { @() }
    $sessions.Add((Start-SessionProcess -Label $Label -Folder "tools\processing" -StopsOnInputClose -StopSec $stopSec -ReclaimCommand $command -Arguments (
        @($command) + @("--stop-on-stdin-close") + $liveArguments)))
}

# Why a window cannot be added to this session, or nothing.
function Get-WindowRefusal {
    param([string]$Label)

    $open = @($sessions | Where-Object { $_.StopsOnInputClose -and -not $_.Ended } | ForEach-Object { $_.Label })
    if ($open -contains $Label) {
        return "The $Label window is open already."
    }
    if ($open -contains "stratum") {
        return "The $Label is in the combined window already."
    }
    if ($Label -eq "stratum" -and $open.Count -gt 0) {
        return "The combined window runs UC1 and UC2 itself: close the $($open -join ' and ') window first."
    }
}

# Opens the windows other consoles asked for, and answers each.
function Receive-WindowRequests {
    foreach ($request in @(Get-ChildItem -LiteralPath $SessionFolder -Filter "*.request" -File)) {
        try {
            $label = [System.IO.File]::ReadAllText($request.FullName).Trim()
            Remove-Item -LiteralPath $request.FullName
        }
        catch [System.IO.IOException] {
            continue
        }
        # Of a console that was closed while it waited: nobody wants it any more.
        if ($request.BaseName -notmatch '^\d+$' -or
            $null -eq (Get-Process -Id $request.BaseName -ErrorAction SilentlyContinue) -or
            $label -notin @("uc1", "uc2", "stratum")) {
            continue
        }
        $refusal = Get-WindowRefusal -Label $label
        if (-not $refusal) {
            Start-WindowProcess -Label $label
        }
        Write-SessionFile -Name "$($request.BaseName).answer" -Text "$refusal"
    }
}

# Whole or not at all, for a reader that looks at any time.
function Write-SessionFile {
    param([string]$Name, [string]$Text)

    $path = Join-Path $SessionFolder $Name
    [System.IO.File]::WriteAllText("$path.new", $Text)
    Move-Item -LiteralPath "$path.new" -Destination $path -Force
}

function Open-SessionLock {
    try {
        return [System.IO.File]::Open((Join-Path $SessionFolder "session.lock"), "OpenOrCreate", "ReadWrite", "None")
    }
    catch [System.IO.IOException] {
        return $null
    }
}

$sessionLock = $null
if ($Start) {
    if (-not $SessionFolder) {
        $SessionFolder = Join-Path $repositoryRoot "build\session"
    }
    [void](New-Item -ItemType Directory -Force -Path $SessionFolder)
    $sessionLock = Open-SessionLock
    if ($null -eq $sessionLock) {
        $answer = Join-Path $SessionFolder "$PID.answer"
        Remove-Item -LiteralPath $answer -ErrorAction SilentlyContinue
        Write-SessionFile -Name "$PID.request" -Text $Start
        # The running session answers at once, unless it is stopping. Then this one
        # takes its place as soon as it has stopped.
        $deadline = [DateTime]::UtcNow.AddSeconds(60)
        while ($null -eq $sessionLock -and -not (Test-Path -LiteralPath $answer) -and [DateTime]::UtcNow -lt $deadline) {
            Start-Sleep -Milliseconds 100
            $sessionLock = Open-SessionLock
        }
        Remove-Item -LiteralPath (Join-Path $SessionFolder "$PID.request") -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $answer) {
            if ($null -ne $sessionLock) {
                $sessionLock.Dispose()
            }
            $refusal = [System.IO.File]::ReadAllText($answer)
            Remove-Item -LiteralPath $answer
            if ($refusal) {
                Write-Host "[session] $refusal" -ForegroundColor Red
                exit 1
            }
            Write-Host "[session] Added the $Start window to the session that runs already. Its lines are in that session's console, and its cube source stays as it was."
            exit 0
        }
        if ($null -eq $sessionLock) {
            Write-Host "[session] ERROR: a session runs already and did not answer. Close its windows, or press Ctrl+C in its console." -ForegroundColor Red
            exit 1
        }
    }
}

$tree = [System.Collections.Generic.Dictionary[int, object]]::new()
$sessions = [System.Collections.Generic.List[object]]::new()
$exitCode = 0
$liveToken = [guid]::NewGuid().ToString("N")
$useStandIn = -not $RealApp -and (-not $Start -or $StandIn -or $Cube -or $StandInArguments.Count -gt 0)

Write-Host "[session] Prototype software, not clinically validated."
try {
    if ($useStandIn) {
        $standInCommand = @("-m", "stratum_sim.iuma_app_standin", "--base-port", "$($AppPort - 2)")
        if ($Cube) {
            # Relative to PowerShell's current location, which .NET's current
            # directory does not follow.
            $cubePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Cube)
            $standInCommand += @("--cube", $cubePath)
        }
        $standInCommand += $StandInArguments
        $sender = Start-SessionProcess -Label "stand-in" -Folder "tools\simulators" -Arguments $standInCommand
        $sessions.Add($sender)
        if ($RawCapture) {
            # With --app-header a listener left by another session looks identical.
            # Wait for our own sender to bind all three ports before connecting.
            $deadline = [DateTime]::UtcNow.AddSeconds(60)
            while (-not $sender.Ready -and [DateTime]::UtcNow -lt $deadline) {
                if (-not (Show-Lines -Session $sender) -or $sender.Process.HasExited) {
                    break
                }
                Start-Sleep -Milliseconds 50
            }
            if (-not $sender.Ready -or $sender.Process.HasExited) {
                Write-Host "ERROR: The stand-in did not start on port $AppPort. The distributor was not started." -ForegroundColor Red
                exit 1
            }
        }
    }
    else {
        Write-Host "[session] No stand-in: waiting for IUMA's app to serve its HS cube port on ${AppHost}:$AppPort. In the app: Load HS Cube, then Send Capture."
    }
    $sessions.Add((Start-SessionProcess -Label "distributor" -Folder "tools\processing" -Arguments (@(
        "-m", "stratum_processing.distributor", "--app-host", $AppHost, "--app-port", "$AppPort") + $DistributorArguments)))
    if ($Start) {
        # LiveView is the app's base port, two below its HS cube port.
        $sessions.Add((Start-SessionProcess -Label "live-relay" -Folder "tools\processing" -Optional -Arguments (@(
            "-m", "stratum_processing.live_relay", "--app-host", $AppHost, "--app-port", "$($AppPort - 2)", "--token", $liveToken) + $RelayArguments)))
        Start-WindowProcess -Label $Start
        Write-Host "[session] In Slicer, set the LiveView port to 18957. Close the last window, or press Ctrl+C here, to stop everything."
    }
    else {
        if (-not $NoUc1) {
            Start-WindowProcess -Label "uc1"
        }
        else {
            Write-Host "[session] -NoUc1: start the UC1 app from a console of its own."
        }
        if (-not $NoUc2) {
            Start-WindowProcess -Label "uc2"
        }
        else {
            Write-Host "[session] -NoUc2: start the UC2 app from a console of its own."
        }
        Write-Host "[session] Press Ctrl+C to stop the session."
    }

    while ($true) {
        if ($Start) {
            Receive-WindowRequests
        }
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
                if ($session.StoppedCleanly -and $Start) {
                    Write-Host "[session] The $($session.Label) was closed."
                }
                elseif ($session.StoppedCleanly) {
                    Write-Host "[session] The $($session.Label) was closed. The session goes on without it; it can be started again from a console of its own."
                }
                else {
                    Write-Host "[session] WARNING: the $($session.Label) ended with exit code $($session.Process.ExitCode). The session goes on without it; it can be started again from a console of its own." -ForegroundColor Red
                }
                # A program it left running is recorded, to be stopped with the session.
                Update-ProcessTree -Tree $tree
                Restore-BuildLocks -Sessions @($session)
            }
            elseif (-not $open -and $session.Process.HasExited -and $session.Optional) {
                $session.Ended = $true
                Write-Host "[session] WARNING: the $($session.Label) ended with exit code $($session.Process.ExitCode). The session goes on without it. A live view that Slicer still shows is not from this session." -ForegroundColor Red
            }
            elseif (-not $open -and $session.Process.HasExited) {
                Write-Host "[session] The $($session.Label) ended with exit code $($session.Process.ExitCode); stopping the session." -ForegroundColor Red
                $exitCode = 1
            }
        }
        if ($exitCode -ne 0) {
            break
        }
        if ($Start) {
            $windows = @($sessions | Where-Object { $_.StopsOnInputClose })
            if (@($windows | Where-Object { -not $_.Ended }).Count -eq 0) {
                Write-Host "[session] The last window was closed; stopping the session."
                $exitCode = [int](-not $windows[-1].StoppedCleanly)
                break
            }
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
    if ($null -ne $sessionLock) {
        $sessionLock.Dispose()
    }
    Write-Host "[session] stopped."
}
exit $exitCode
