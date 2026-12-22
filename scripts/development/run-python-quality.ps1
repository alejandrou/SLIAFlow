$ErrorActionPreference = "Stop"

# Ruff is the only static analysis gate for this project.
#
# A static type checker (Pyright) was evaluated and removed. Slicer injects
# `slicer.app`, `slicer.util`, `slicer.mrmlScene`, and the VTK bindings into the
# module namespace at runtime from C++, so a type checker either fails to
# resolve them - in which case every expression that touches Slicer becomes
# `Unknown` and is not checked at all - or resolves the package and then reports
# the injected attributes as errors. Neither outcome produces usable signal.
# See docs/development/testing_strategy.md for the recorded evidence.

$repositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))

# Four targets. The Slicer module is checked against the root `pyproject.toml`.
# The development scripts, the stand-in simulators and the processing side
# (SLIA-047) have their own `ruff.toml`, which pins `py310` because they run
# under the repository `.venv` rather than inside Slicer's interpreter. `measure-capture.py` does run inside
# Slicer (3.12), so `py310` is the lower bound for its folder.
$analysisTargets = @(
    "extensions/SLIAFlow/SLIAFlow",
    "scripts/development",
    "tools/simulators",
    "tools/processing"
)

# Prefer the repository-local virtual environment over PATH. A PATH-only lookup
# reports the tool as missing on any shell where `.venv` was never activated,
# which previously made this script exit without checking anything.
$candidatePaths = @(
    (Join-Path $repositoryRoot ".venv\Scripts\ruff.exe"),
    (Join-Path $repositoryRoot ".venv\bin\ruff")
)

$ruffPath = $null
foreach ($candidate in $candidatePaths) {
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $ruffPath = $candidate
        break
    }
}

if ($null -eq $ruffPath) {
    $pathCommand = Get-Command ruff -ErrorAction SilentlyContinue
    if ($null -ne $pathCommand) {
        $ruffPath = $pathCommand.Source
    }
}

if ($null -eq $ruffPath) {
    Write-Host "ERROR: Ruff was not found." -ForegroundColor Red
    Write-Host "Looked in the repository virtual environment and on PATH:"
    foreach ($candidate in $candidatePaths) {
        Write-Host "  $candidate"
    }
    Write-Host "  PATH"
    Write-Host ""
    Write-Host "Create the ignored root virtual environment and install the pinned tools into it:"
    Write-Host "  py -3.10 -m venv .venv"
    Write-Host "  .\.venv\Scripts\python.exe -m pip install -r tools\simulators\requirements.txt -r tools\simulators\requirements-dev.txt"
    Write-Host ""
    Write-Host "No tools were installed or modified."
    exit 1
}

Write-Host "== Ruff =="
Write-Host "Executable: $ruffPath"
$ruffVersion = "$(& $ruffPath --version)".Trim()
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: '$ruffPath --version' failed with exit code $LASTEXITCODE." -ForegroundColor Red
    exit 1
}
Write-Host $ruffVersion

# The PATH fallback can find any version, and rules change between versions.
$pinPath = Join-Path $repositoryRoot "tools\simulators\requirements-dev.txt"
$pin = Select-String -LiteralPath $pinPath -Pattern '^ruff==(\S+)' | Select-Object -First 1
if ($null -eq $pin) {
    Write-Host "ERROR: $pinPath does not pin Ruff." -ForegroundColor Red
    exit 1
}
$pinnedVersion = $pin.Matches[0].Groups[1].Value
if ($ruffVersion -notmatch "^ruff $([regex]::Escape($pinnedVersion))(\s|$)") {
    Write-Host "ERROR: This is not the pinned Ruff $pinnedVersion. Install it into .venv:" -ForegroundColor Red
    Write-Host "  .\.venv\Scripts\python.exe -m pip install -r tools\simulators\requirements-dev.txt"
    exit 1
}
Write-Host ""

$failureCount = 0
$analysedFiles = @{}

Push-Location -LiteralPath $repositoryRoot
try {
    foreach ($analysisTarget in $analysisTargets) {
        Write-Host "-- Target: $analysisTarget"

        # `include` in pyproject.toml narrows Ruff's discovery, so a target it
        # does not cover matches zero files, exits 0, and reports green having
        # checked nothing. Ruff is the project's only static gate, so an empty
        # run is treated as a failure rather than a pass.
        $discoveredFiles = & $ruffPath check --show-files $analysisTarget
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: Ruff could not enumerate files under $analysisTarget." -ForegroundColor Red
            $failureCount++
            continue
        }

        $discoveredFiles = @($discoveredFiles | Where-Object { $_ -and $_.Trim() })
        foreach ($discoveredFile in $discoveredFiles) {
            $analysedFiles[[System.IO.Path]::GetFullPath($discoveredFile.Trim())] = $true
        }

        $discoveredFileCount = $discoveredFiles.Count
        Write-Host "   Files checked: $discoveredFileCount"
        if ($discoveredFileCount -eq 0) {
            Write-Host "ERROR: Ruff matched no files under $analysisTarget." -ForegroundColor Red
            Write-Host "       Widen 'include' in pyproject.toml or check the target path."
            $failureCount++
            continue
        }

        & $ruffPath check $analysisTarget
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: Ruff reported findings in $analysisTarget (exit code $LASTEXITCODE)." -ForegroundColor Red
            $failureCount++
            continue
        }

        Write-Host "   OK"
        Write-Host ""
    }

    # `include` and $analysisTargets are two lists that have drifted apart
    # before. Every Python file Git tracks, or would track, has to have been
    # analysed by one of the targets. The pattern ignores case because Windows
    # does: `probe.PY` runs as Python. Ruff discovers only lower-case `.py`, so
    # an upper-case extension or a `.pyw` file is reported here and has to be
    # renamed to `.py`; neither is supported in this repository.
    Write-Host "-- Coverage"
    $repositoryFiles = @(& git -c core.quotepath=off ls-files --cached --others --exclude-standard -- ":(icase)*.py" ":(icase)*.pyw")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: 'git ls-files' failed, so the coverage could not be checked." -ForegroundColor Red
        $failureCount++
    }
    else {
        # The index still lists a file deleted from the working tree.
        $repositoryFiles = @($repositoryFiles | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
        $unanalysedFiles = @($repositoryFiles | Where-Object {
                -not $analysedFiles.ContainsKey([System.IO.Path]::GetFullPath((Join-Path $repositoryRoot $_)))
            })
        Write-Host "   Python files in the repository: $($repositoryFiles.Count)"
        if ($unanalysedFiles.Count -ne 0) {
            Write-Host "ERROR: No target analysed these Python files:" -ForegroundColor Red
            $unanalysedFiles | ForEach-Object { Write-Host "         $_" }
            Write-Host "       Rename any '.PY' or '.pyw' file to '.py'. Otherwise add its folder to"
            Write-Host "       'include' in pyproject.toml and to the targets in this script."
            $failureCount++
        }
        else {
            Write-Host "   OK"
        }
    }
}
finally {
    Pop-Location
}

if ($failureCount -ne 0) {
    Write-Host ""
    Write-Host "ERROR: $failureCount check(s) failed." -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "Python quality checks passed."
exit 0
