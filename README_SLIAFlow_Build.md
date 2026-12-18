# Build And Test SLIAFlow On Windows

SLIAFlow is a non-clinical STRATUM visualization prototype: a Python scripted
extension for 3D Slicer that runs UC1 tumour classification and UC2 vessel
enhancement on recorded captures. It must not be used with private or
identifiable patient data.

Run every command below in PowerShell from the repository root.

## What is built where

| Purpose | Path |
| --- | --- |
| Slicer build SLIAFlow is built against | The folder of `slicerExecutable` in `config/local.json` |
| Extension source | `extensions/SLIAFlow` |
| Extension build | `build/SLIAFlow` |
| Application | `build/SLIAFlow/SlicerWithSLIAFlow.exe` |
| SlicerOpenIGTLink dependency | `build/SlicerOpenIGTLink/inner-build` |
| UC1 and UC2 builds | `build/uc1`, `build/uc2` |

Everything under `build/` can be regenerated except
`build/uc1/baseline-002-04`, the saved run described under *Build UC1 and UC2*.
The Slicer build must not be deleted or modified.

## Prerequisites

- Windows 11, PowerShell 7 and Git for Windows.
- Visual Studio 2022 with the *Desktop development with C++* workload.
- CMake 3.28 or newer.
- A Release build of Slicer.
- The SlicerOpenIGTLink dependency, built as
  `docs/development/openigtlink_setup.md` describes.
- For UC1, an NVIDIA GPU and the CUDA Toolkit; for UC2, the MSYS2 compiler. The
  versions are in the two guides linked under *Build UC1 and UC2*.
- Python 3.10, for the development scripts and the simulators.

Create the local configuration once, then set `slicerExecutable` in it to your
`Slicer.exe`:

```powershell
if (-not (Test-Path config\local.json)) { Copy-Item config\local.example.json config\local.json }
```

Create the Python environment once:

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r tools\simulators\requirements.txt -r tools\simulators\requirements-dev.txt
```

## Build the extension

**The first time**, when `build/SLIAFlow` does not exist, run the configure
command in the appendix before the script. The script does not know where
SlicerOpenIGTLink is, and without it the Connections section is not available.

Then, and after every edit you want to see in the application:

```powershell
.\scripts\development\build-sliaflow.ps1
```

It copies the module into the build and compares both copies by SHA-256. Every
file must be listed as `ok`. Add `-Launch` to start the application when it ends.

Add `-Configure` after changing the Slicer build in `config/local.json` or
rebuilding SlicerOpenIGTLink. It keeps the SlicerOpenIGTLink folder of the first
configure.

The application runs its own copy of the module, so an edit appears there only
after this script and a restart. *Reload* in Slicer does not replace them: it runs
`SLIAFlow.py` again but keeps the `SLIAFlowLib` modules already imported.

## Build UC1 and UC2

Both are compiled from the partners' sources in `workspace/components`, which is
not in Git, with the patches versioned here:

```powershell
.\scripts\development\build-uc1.ps1
.\scripts\development\build-uc2.ps1
```

`docs/development/uc1_local_build.md` and `docs/development/uc2_local_build.md`
describe the toolchains, the expected warnings and the options.

Then check them. These scripts need IUMA's captures in `input/`, which is not in
Git either:

```powershell
.\.venv\Scripts\python.exe scripts\development\check-uc1.py
.\.venv\Scripts\python.exe scripts\development\check-uc2.py
.\.venv\Scripts\python.exe scripts\development\check-captures.py
```

`check-uc1.py` also needs a saved run, `kmeans.bmp` and `imageRGB.bmp` in
`build/uc1/baseline-002-04`, and accepts only the two files whose SHA-256 it
records. They are not in Git, because they are made from a capture, and building
UC1 again does not reproduce them: K-means changes from run to run. On a new
machine, copy that folder from one that has it. Without it the check fails,
naming the missing files. If no copy is left, `docs/development/uc1_changes.md`
says how to save a new run and record its hashes.

The first two compare each build with its recorded results. The third runs every
capture through both and takes a few minutes.

## Tests

The checks that need no Slicer, in about a minute:

```powershell
.\scripts\development\run-fast-checks.ps1
```

They also run on GitHub, and before every push once the hook is activated in
your clone:

```powershell
git config core.hooksPath scripts/git-hooks
```

The module's tests, in Slicer, on the working tree:

```powershell
.\scripts\development\run-slicer-tests.ps1
.\scripts\development\run-slicer-tests.ps1 -Headful
```

And on the built application:

```powershell
.\scripts\development\run-slicer-tests.ps1 -Target Build -Headful
```

`docs/development/testing_strategy.md` says which runs are needed when.

## Start the application

```powershell
.\build\SLIAFlow\SlicerWithSLIAFlow.exe
```

Select `SLIAFlow` in the `STRATUM` category. `extensions/SLIAFlow/README.md`
describes how to use it.

## Appendix: what `build-sliaflow.ps1` does

It configures the build when there is no CMake cache or with `-Configure`,
deletes the previous copy of the module, builds, and compares the copy with the
working tree.

The first configure is done by hand, because it has to name the
SlicerOpenIGTLink folder. CMake keeps it for every later run:

```powershell
$slicerBuild = Split-Path (Get-Content config\local.json | ConvertFrom-Json).slicerExecutable
cmake -S extensions/SLIAFlow -B build/SLIAFlow -G "Visual Studio 17 2022" -A x64 `
  "-DSlicer_DIR:PATH=$slicerBuild" `
  "-DSlicerOpenIGTLink_DIR:PATH=$PWD/build/SlicerOpenIGTLink/inner-build" `
  -DBUILD_TESTING:BOOL=ON
```

`SlicerOpenIGTLink_DIR` is the `inner-build` folder, not the root of that build.
This command needs an absolute `slicerExecutable`.

The build step by itself:

```powershell
cmake --build build/SLIAFlow --config Release
```
