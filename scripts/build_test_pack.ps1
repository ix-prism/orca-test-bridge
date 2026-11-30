<#
.SYNOPSIS
    Injects orca-test-bridge into an isolated git worktree of OrcaSlicer / Snapmaker Orca and builds a test package.

.DESCRIPTION
    Keeps the primary OrcaSlicer checkout untouched (zero dirty files).
    Steps:
      0. Preflight: checks git / python / cmake / VS2022 C++ toolset / Windows SDK / deps layout
         (-Doctor prints the full report and exits).
      1. Creates/updates a disposable git worktree for the requested commit/branch.
         Only tracked files that drifted are reset; hook files are synced to exactly HEAD + hooks
         and rewritten only when their content differs, so repeated builds do not recompile GUI_App.cpp.
      2. Applies minimal #ifdef ORCA_TEST_BRIDGE anchors via patches/apply_hooks.py,
         stages the snapmaker_connect bundle and compiles translations (run_gettext.bat).
      3. Configures CMake with -DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=... (reusing prebuilt OrcaSlicer_dep).
      4. Builds and installs the instrumented Snapmaker Orca binary + DLL into <WorkRoot>\pack-<sha>-<type>.

    Path defaults (each can be overridden by parameter):
      -OrcaRepo : $env:ORCA_REPO, else ..\OrcaSlicer next to this repository
      -WorkRoot : $env:ORCA_TEST_BRIDGE_WORK, else <this repository>\.work
      -DepsDir  : $env:ORCA_DEPS_DIR, else first existing of
                  <WorkRoot>\deps\OrcaSlicer_dep, <WorkRoot>\deps-build\OrcaSlicer_dep,
                  <OrcaRepo>\deps\build\OrcaSlicer_dep, <OrcaRepo>\gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep

    -BuildDeps builds OrcaSlicer_dep from the worktree's deps/ project. Its binary dir is placed INSIDE
    the worktree (deps\build) on purpose: the OCCT/OpenCV patches use `git apply --directory=<rel>`, which
    git silently skips ("Skipped patch") when the binary dir lies outside the source git tree.
    Installed deps go to -DepsDir (default <WorkRoot>\deps\OrcaSlicer_dep) and survive -CleanWorktree.
    Building deps needs a native Windows Perl (e.g. Strawberry Perl) for OpenSSL.

.EXAMPLE
    # Check the toolchain and deps without building anything
    .\scripts\build_test_pack.ps1 -Doctor

.EXAMPLE
    # First build on a fresh machine (deps from source, ~1h+)
    .\scripts\build_test_pack.ps1 -BuildDeps

.EXAMPLE
    # Regular build / fast DLL-only iteration
    .\scripts\build_test_pack.ps1 -Ref HEAD -BuildType Release
    .\scripts\build_test_pack.ps1 -FastDllOnly
#>

[CmdletBinding()]
param(
    [string]$OrcaRepo = "",
    [string]$Ref = "HEAD",
    [string]$WorkRoot = "",
    [string]$DepsDir = "",
    [string]$DepsSrcDir = "",
    [ValidateSet("Release", "RelWithDebInfo", "Debug")]
    [string]$BuildType = "Release",
    [string]$Generator = "Visual Studio 17 2022",
    [string]$CmakeExe = "",
    [string]$Win10SdkPath = "",
    [switch]$Doctor,
    [switch]$BuildDeps,
    [switch]$PrepareOnly,
    [switch]$FastDllOnly,
    [switch]$CleanWorktree
)

$ErrorActionPreference = "Stop"

# ---------------------------------------------------------------------------
# Native command helpers
#
# Windows PowerShell 5.1 turns every stderr line of a native command into an
# ErrorRecord once output is redirected; with $ErrorActionPreference = "Stop"
# that aborts the script on harmless CMake/MSBuild/git messages. All external
# tools therefore run through these helpers, which judge success purely by
# exit code and echo output via Write-Host (captured by *>&1 / transcripts).
# ---------------------------------------------------------------------------

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$Arguments = @(),
        [string]$What = "",
        [switch]$AllowFail,
        [switch]$Quiet
    )
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object {
            if (-not $Quiet) {
                if ($_ -is [System.Management.Automation.ErrorRecord]) {
                    # stderr line: the text lives in TargetObject; an empty line would otherwise
                    # print as "System.Management.Automation.RemoteException".
                    if ($null -ne $_.TargetObject) { Write-Host "$($_.TargetObject)" } else { Write-Host "" }
                } else {
                    Write-Host "$_"
                }
            }
        }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($null -eq $code) { $code = 0 }
    if ($code -ne 0 -and -not $AllowFail) {
        if (-not $What) { $What = "$Exe $($Arguments -join ' ')" }
        throw "$What failed (exit code $code)"
    }
    return $code
}

function Get-NativeOutput {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$Arguments = @()
    )
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $Exe @Arguments 2>$null
        $code = $LASTEXITCODE
    } catch {
        $out = @()
        $code = -1
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($null -eq $code) { $code = 0 }
    $text = (@($out) | ForEach-Object { "$_" }) -join "`n"
    return [pscustomobject]@{ Code = $code; Out = $text.Trim() }
}

function To-CmakePath([string]$p) { return $p.Replace("\", "/") }

# Marker file next to the exe: tools that run the pack WITHOUT the bridge (e.g. performance
# tests) can still tell this is an instrumented build and which commits it came from.
function Write-PackMarker {
    param([string]$PackDir, [string]$Kind)
    $full = Get-NativeOutput "git" @("-C", $OrcaRepo, "rev-parse", $CommitSha)
    $bridgeRef = Get-NativeOutput "git" @("-C", $BridgeRoot, "rev-parse", "--short=10", "HEAD")
    $bridgeDirty = Get-NativeOutput "git" @("-C", $BridgeRoot, "status", "--porcelain", "--", "cpp", "cmake", "patches")
    $bref = $bridgeRef.Out
    if ($bridgeDirty.Out) { $bref = "$bref-dirty" }
    $marker = [ordered]@{
        instrumented = $true
        note         = "orca-test-bridge instrumented build: not byte-identical to a release build; the bridge stays dormant unless ORCA_TEST_BRIDGE_PORT is set"
        orca_ref     = $CommitSha
        orca_commit  = $full.Out
        orca_requested_ref = $Ref
        bridge_ref   = $bref
        build_type   = $BuildType
        build_kind   = $Kind
        built_at     = (Get-Date).ToString("o")
    }
    $path = Join-Path $PackDir "ORCA_TEST_BRIDGE_PACK.json"
    [System.IO.File]::WriteAllText($path, ($marker | ConvertTo-Json), (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "  Pack marker: $path"
}

# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------

$BridgeRoot   = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$InjectCmake  = To-CmakePath (Join-Path $BridgeRoot "cmake\inject.cmake")
$ApplyHooksPy = Join-Path $BridgeRoot "patches\apply_hooks.py"
# Hooked files (kept out of the drifted-file reset; synced by apply_hooks.py --sync instead).
$HookFiles    = @(& python $ApplyHooksPy --list-files 2>$null | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
if ($HookFiles.Count -eq 0) { $HookFiles = @("src/slic3r/GUI/GUI_App.cpp", "src/slic3r/GUI/NotificationManager.hpp") }

if (-not $OrcaRepo) {
    if ($env:ORCA_REPO) { $OrcaRepo = $env:ORCA_REPO }
    else { $OrcaRepo = Join-Path (Split-Path $BridgeRoot -Parent) "OrcaSlicer" }
}
if (-not $WorkRoot) {
    if ($env:ORCA_TEST_BRIDGE_WORK) { $WorkRoot = $env:ORCA_TEST_BRIDGE_WORK }
    else { $WorkRoot = Join-Path $BridgeRoot ".work" }
}
if (-not $DepsDir -and $env:ORCA_DEPS_DIR) { $DepsDir = $env:ORCA_DEPS_DIR }
$DepsDirExplicit = [bool]$DepsDir

function Find-DepsDir {
    foreach ($cand in @(
        (Join-Path $WorkRoot "deps\OrcaSlicer_dep"),
        (Join-Path $WorkRoot "deps-build\OrcaSlicer_dep"),
        (Join-Path $OrcaRepo "deps\build\OrcaSlicer_dep"),
        (Join-Path $OrcaRepo "gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep")
    )) {
        if (Test-Path (Join-Path $cand "usr\local")) { return $cand }
    }
    return ""
}

function Find-Cmake {
    $candidates = @(
        (Get-Command cmake -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
        "C:\Program Files\CMake\bin\cmake.exe"
    )
    foreach ($ed in @("Enterprise", "Professional", "Community", "BuildTools")) {
        foreach ($pf in @($env:ProgramFiles, ${env:ProgramFiles(x86)})) {
            if ($pf) {
                $candidates += Join-Path $pf "Microsoft Visual Studio\2022\$ed\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe"
            }
        }
    }
    return ($candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1)
}

function Find-Win10Sdk {
    if ($env:WindowsSdkDir -and $env:WindowsSDKVersion) {
        $c = (Join-Path $env:WindowsSdkDir "Include\$($env:WindowsSDKVersion)").TrimEnd("\")
        if (Test-Path (Join-Path $c "winrt\windows.graphics.printing3d.h")) { return $c }
    }
    $inc = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\Include"
    if (Test-Path $inc) {
        $hit = Get-ChildItem $inc -Directory -ErrorAction SilentlyContinue |
            Where-Object { Test-Path (Join-Path $_.FullName "winrt\windows.graphics.printing3d.h") } |
            Sort-Object { try { [version]$_.Name } catch { [version]"0.0" } } -Descending |
            Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return ""
}

function Find-GitForCmake {
    # CMake's ExternalProject runs `git submodule` (Sentry, wxWidgets). Git\mingw64\bin\git.exe cannot
    # do that without Git\usr\bin on PATH; the Git\cmd\git.exe wrapper can.
    $g = Get-Command git -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue
    if ($g -and ($g -match '\\mingw64\\bin\\git\.exe$')) {
        $c = $g -replace '\\mingw64\\bin\\git\.exe$', '\cmd\git.exe'
        if (Test-Path $c) { return $c }
    }
    return $g
}

# ---------------------------------------------------------------------------
# Preflight / doctor
# ---------------------------------------------------------------------------

function Test-DepsLayout([string]$dir) {
    $problems = @()
    $prefix = Join-Path $dir "usr\local"
    if (-not (Test-Path $prefix)) { return @("usr\local not found under $dir") }
    foreach ($rel in @("lib\libssl.lib", "lib\libcrypto.lib", "include\openssl\opensslv.h")) {
        if (-not (Test-Path (Join-Path $prefix $rel))) { $problems += "OpenSSL missing: $rel (needs native Windows Perl, e.g. Strawberry Perl)" }
    }
    if (-not (Test-Path (Join-Path $prefix "bin\occt\TKBO.dll"))) {
        if (Test-Path (Join-Path $prefix "win64")) {
            $problems += "OCCT installed under win64\ instead of bin\occt\ -> deps patches were skipped (deps binary dir outside the source git tree)"
        } else {
            $problems += "OCCT missing: bin\occt\TKBO.dll"
        }
    }
    $cvOk = @(Get-ChildItem (Join-Path $prefix "x64") -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path (Join-Path $_.FullName "staticlib\OpenCVConfig.cmake") }).Count -gt 0
    if (-not $cvOk) {
        if (Test-Path (Join-Path $prefix "staticlib\OpenCVConfig.cmake")) {
            $problems += "OpenCV installed under staticlib\ instead of x64\vc17\staticlib\ -> 0001-vs2022.patch was skipped"
        } else {
            $problems += "OpenCV missing: x64\<vc>\staticlib\OpenCVConfig.cmake"
        }
    }
    if (-not (Test-Path (Join-Path $prefix "lib\vc_x64_lib"))) { $problems += "wxWidgets missing: lib\vc_x64_lib" }
    return $problems
}

$script:Checks = @()
function Add-Check([string]$name, [bool]$ok, [string]$detail, [bool]$required = $true) {
    $script:Checks += [pscustomobject]@{ Name = $name; Ok = $ok; Detail = $detail; Required = $required }
}

function Invoke-Preflight {
    param([bool]$NeedBuild, [bool]$NeedDeps, [bool]$WillBuildDeps)

    # git + OrcaRepo
    $git = Get-Command git -ErrorAction SilentlyContinue
    Add-Check "git" ([bool]$git) $(if ($git) { $git.Source } else { "git not on PATH" })
    $repoOk = Test-Path (Join-Path $OrcaRepo ".git")
    Add-Check "OrcaRepo" $repoOk $(if ($repoOk) { $OrcaRepo } else { "not a git repository: $OrcaRepo (pass -OrcaRepo or set ORCA_REPO)" })

    # python (apply_hooks.py, stage_connect_bundle.py)
    $py = Get-NativeOutput "python" @("-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])")
    $pyOk = ($py.Code -eq 0) -and ($py.Out -match '^\d+\.\d+\.\d+$') -and ([version]$py.Out -ge [version]"3.8.0")
    Add-Check "python>=3.8" $pyOk $(if ($py.Code -eq 0) { "python $($py.Out)" } else { "python not runnable (Store alias without install?)" })

    if ($NeedBuild -or $WillBuildDeps) {
        # cmake
        if (-not $script:CmakeExe) { $script:CmakeExe = Find-Cmake }
        if ($script:CmakeExe) {
            $v = Get-NativeOutput $script:CmakeExe @("--version")
            $ver = ""
            if ($v.Out -match 'cmake version (\d+\.\d+\.\d+)') { $ver = $Matches[1] }
            $cmOk = $ver -and ([version]$ver -ge [version]"3.19.0")
            $detail = "$($script:CmakeExe) ($ver)"
            if ($ver -and ([version]$ver -ge [version]"4.0.0")) { $detail += " - WARNING: CMake 4.x may reject old deps (cmake_minimum_required < 3.5)" }
            Add-Check "cmake>=3.19" $cmOk $detail
        } else {
            Add-Check "cmake>=3.19" $false "cmake.exe not found (install CMake 3.19-3.31 or pass -CmakeExe)"
        }

        # VS2022 C++ toolset
        $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
        $vsPath = ""
        if (Test-Path $vswhere) {
            $r = Get-NativeOutput $vswhere @("-products", "*", "-version", "[17.0,18.0)", "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath")
            $vsPath = ($r.Out -split "`n" | Select-Object -First 1)
        }
        Add-Check "VS2022 C++ toolset" ([bool]$vsPath) $(if ($vsPath) { $vsPath } else { "no VS 2022 with MSVC x64 tools (Generator '$Generator')" })

        # Windows SDK with printing3d header
        if (-not $script:Win10SdkPath) { $script:Win10SdkPath = Find-Win10Sdk }
        Add-Check "Windows 10/11 SDK" ([bool]$script:Win10SdkPath) $(if ($script:Win10SdkPath) { $script:Win10SdkPath } else { "no SDK with winrt\windows.graphics.printing3d.h" })
    }

    if ($WillBuildDeps) {
        $perl = Get-NativeOutput "perl" @("-e", 'print $^O')
        $perlOk = ($perl.Code -eq 0) -and ($perl.Out -eq "MSWin32")
        $detail = "native perl OK"
        if ($perl.Code -ne 0) { $detail = "perl not on PATH - install Strawberry Perl (winget install StrawberryPerl.StrawberryPerl)" }
        elseif (-not $perlOk) { $detail = "perl is '$($perl.Out)' (msys/cygwin); OpenSSL needs native Windows Perl, e.g. Strawberry Perl" }
        Add-Check "native Perl (OpenSSL)" $perlOk $detail
    }

    if ($NeedDeps) {
        if (-not $script:DepsDir) { $script:DepsDir = Find-DepsDir }
        if (-not $script:DepsDir -or -not (Test-Path $script:DepsDir)) {
            Add-Check "OrcaSlicer_dep" $false "not found - rerun with -BuildDeps, or pass -DepsDir / set ORCA_DEPS_DIR"
        } else {
            $probs = Test-DepsLayout $script:DepsDir
            Add-Check "OrcaSlicer_dep" ($probs.Count -eq 0) $(if ($probs.Count -eq 0) { $script:DepsDir } else { "$($script:DepsDir): " + ($probs -join "; ") })
        }
    }

    # disk space on the WorkRoot drive
    try {
        $root = [System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($WorkRoot))
        $free = (New-Object System.IO.DriveInfo($root)).AvailableFreeSpace / 1GB
        $need = 25
        if ($WillBuildDeps) { $need = 60 }
        Add-Check "free disk on $root" ($free -ge $need) ("{0:N0} GB free (recommended >= {1} GB)" -f $free, $need) $false
    } catch {
        Add-Check "free disk" $false "could not determine free space for $WorkRoot" $false
    }
}

function Show-Checks {
    foreach ($c in $script:Checks) {
        $tag = "[ OK ]"
        if (-not $c.Ok) { $tag = $(if ($c.Required) { "[FAIL]" } else { "[WARN]" }) }
        Write-Host ("  {0} {1,-22} {2}" -f $tag, $c.Name, $c.Detail)
    }
}

$needBuild = -not $PrepareOnly
$needDeps  = (-not $PrepareOnly) -and (-not $FastDllOnly) -and (-not $BuildDeps)
if ($Doctor) {
    $needBuild = $true
    $needDeps  = -not $BuildDeps
}

Write-Host "============================================================"
Write-Host "  orca-test-bridge :: preflight"
Invoke-Preflight -NeedBuild $needBuild -NeedDeps $needDeps -WillBuildDeps ([bool]$BuildDeps)
Show-Checks
Write-Host "============================================================"
$failed = @($script:Checks | Where-Object { -not $_.Ok -and $_.Required })
if ($Doctor) {
    if ($failed.Count -gt 0) { Write-Host "Doctor: $($failed.Count) blocking problem(s)."; exit 1 }
    Write-Host "Doctor: all required checks passed."
    exit 0
}
if ($failed.Count -gt 0) {
    throw "Preflight failed: " + (($failed | ForEach-Object { "$($_.Name): $($_.Detail)" }) -join " | ")
}

# ---------------------------------------------------------------------------
# 1. Worktree
# ---------------------------------------------------------------------------

$sha = Get-NativeOutput "git" @("-C", $OrcaRepo, "rev-parse", "--short=10", $Ref)
if ($sha.Code -ne 0 -or -not $sha.Out) { throw "Failed to resolve git ref '$Ref' in $OrcaRepo" }
$CommitSha = $sha.Out

$WorktreeDir = Join-Path $WorkRoot "wt-$CommitSha"
$BuildDir    = Join-Path $WorkRoot "build-$CommitSha-$BuildType"
$InstallDir  = Join-Path $WorkRoot "pack-$CommitSha-$BuildType"

New-Item -ItemType Directory -Force -Path $WorkRoot | Out-Null

Write-Host "  OrcaRepo   : $OrcaRepo"
Write-Host "  Ref / SHA  : $Ref ($CommitSha)"
Write-Host "  BridgeRoot : $BridgeRoot"
Write-Host "  Worktree   : $WorktreeDir"
Write-Host "  BuildDir   : $BuildDir"
Write-Host "  InstallDir : $InstallDir"
Write-Host "============================================================"

if ($CleanWorktree -and (Test-Path $WorktreeDir)) {
    Write-Host "[1/4] Removing existing worktree $WorktreeDir..."
    $null = Invoke-Native "git" @("-C", $OrcaRepo, "worktree", "remove", "--force", $WorktreeDir) -AllowFail -Quiet
    if (Test-Path $WorktreeDir) { Remove-Item -Recurse -Force $WorktreeDir }
    $null = Invoke-Native "git" @("-C", $OrcaRepo, "worktree", "prune") -AllowFail -Quiet
}

if (-not (Test-Path $WorktreeDir)) {
    Write-Host "[1/4] Creating detached git worktree at $CommitSha..."
    $null = Invoke-Native "git" @("-C", $OrcaRepo, "worktree", "add", "--detach", $WorktreeDir, $CommitSha) -Quiet -What "git worktree add"
} else {
    # Reset only tracked files that drifted, excluding hook files: those are synced to
    # HEAD + hooks below and rewritten only if their bytes differ (stable mtime => no rebuild).
    $diff = Get-NativeOutput "git" @("-C", $WorktreeDir, "-c", "core.quotepath=off", "diff", "--name-only")
    if ($diff.Code -ne 0) { throw "git diff failed in $WorktreeDir" }
    $drifted = @($diff.Out -split "`n" | Where-Object { $_ -and ($HookFiles -notcontains $_) })
    if ($drifted.Count -gt 0) {
        Write-Host "[1/4] Reusing worktree; resetting $($drifted.Count) drifted tracked file(s)..."
        $listFile = Join-Path $WorkRoot "reset_paths_$CommitSha.txt"
        [System.IO.File]::WriteAllLines($listFile, [string[]]$drifted)
        $null = Invoke-Native "git" @("-C", $WorktreeDir, "checkout", "--pathspec-from-file=$listFile", "--") -Quiet -What "git checkout (reset drifted files)"
        Remove-Item -Force $listFile
    } else {
        Write-Host "[1/4] Reusing worktree; no drifted tracked files."
    }
}

# ---------------------------------------------------------------------------
# 2. Hooks (idempotent, mtime-stable)
# ---------------------------------------------------------------------------

Write-Host "[2/4] Syncing minimal ORCA_TEST_BRIDGE hooks..."
$null = Invoke-Native "python" @($ApplyHooksPy, $WorktreeDir, "--sync", "--emit-diff", (Join-Path $WorkRoot "applied_hooks_$CommitSha.patch")) -What "apply_hooks.py"

if ($PrepareOnly) {
    Write-Host "[DONE] -PrepareOnly set. Worktree is patched and ready at: $WorktreeDir"
    Write-Host "       Primary repo status check:"
    $null = Invoke-Native "git" @("-C", $OrcaRepo, "status", "-s") -AllowFail
    exit 0
}

$BridgeRootCmake = To-CmakePath $BridgeRoot
$InstallDirCmake = To-CmakePath $InstallDir

if ($FastDllOnly) {
    if (-not (Test-Path (Join-Path $BuildDir "CMakeCache.txt"))) {
        throw "-FastDllOnly needs an existing configured build dir ($BuildDir); run a full build first."
    }
    Write-Host "[FAST] Rebuilding Snapmaker_Orca_app_gui DLL only into $InstallDir..."
    $null = Invoke-Native $CmakeExe @("--build", $BuildDir, "--config", $BuildType, "--target", "Snapmaker_Orca_app_gui", "--", "-m") -What "CMake fast DLL build"
    $builtDll = Join-Path $BuildDir "src\$BuildType\Snapmaker_Orca.dll"
    $builtPdb = Join-Path $BuildDir "src\$BuildType\Snapmaker_Orca.pdb"
    if (-not (Test-Path $builtDll)) { throw "Built DLL not found: $builtDll" }
    Copy-Item -Force $builtDll (Join-Path $InstallDir "Snapmaker_Orca.dll")
    if (Test-Path $builtPdb) { Copy-Item -Force $builtPdb (Join-Path $InstallDir "Snapmaker_Orca.pdb") }
    Write-PackMarker -PackDir $InstallDir -Kind "fast-dll"
    Write-Host "[FAST] Deployed updated Snapmaker_Orca.dll to $InstallDir"
    exit 0
}

# Stage snapmaker_connect bundle if script exists (matches build_release_vs2022.bat)
$stageConnectPy = Join-Path $WorktreeDir "scripts\packaging\stage_connect_bundle.py"
$connectLock    = Join-Path $WorktreeDir ".github\connect-bundle.lock.json"
if ((Test-Path $stageConnectPy) -and (Test-Path $connectLock)) {
    Write-Host "[2/4] Staging snapmaker_connect bundle..."
    $null = Invoke-Native "python" @($stageConnectPy, "--lock", $connectLock, "--platform", "windows-x64",
        "--resources-dir", (Join-Path $WorktreeDir "resources")) -What "stage_connect_bundle.py"
}

# Compile translations (.po -> resources/i18n/<lang>/Snapmaker_Orca.mo), matching
# build_release_vs2022.bat. Without this the pack ships no .mo files and the UI
# falls back to English, which breaks UI drivers keyed on localized titles.
$gettextBat = Join-Path $WorktreeDir "scripts\run_gettext.bat"
if (Test-Path $gettextBat) {
    Write-Host "[2/4] Compiling translations (run_gettext.bat)..."
    Push-Location $WorktreeDir
    try {
        $null = Invoke-Native "cmd" @("/c", "scripts\run_gettext.bat") -Quiet -What "run_gettext.bat"
    } finally {
        Pop-Location
    }
    $zhMo = Join-Path $WorktreeDir "resources\i18n\zh_CN\Snapmaker_Orca.mo"
    if (-not (Test-Path $zhMo)) { throw "run_gettext.bat produced no zh_CN translation: $zhMo" }
}

# ---------------------------------------------------------------------------
# Optional: build OrcaSlicer_dep from the worktree's deps/ project
# ---------------------------------------------------------------------------

if ($BuildDeps) {
    if (-not $DepsDirExplicit) { $DepsDir = Join-Path $WorkRoot "deps\OrcaSlicer_dep" }
    $depsBuildDir = Join-Path $WorktreeDir "deps\build"   # must stay inside the git tree (see .DESCRIPTION)
    $depDebug = "OFF"; $depDebugInfo = "OFF"
    if ($BuildType -eq "Debug") { $depDebug = "ON" }
    if ($BuildType -eq "RelWithDebInfo") { $depDebugInfo = "ON" }

    $depsArgs = @(
        "-S", (Join-Path $WorktreeDir "deps"),
        "-B", $depsBuildDir,
        "-G", $Generator,
        "-A", "x64",
        "-DDESTDIR=$(To-CmakePath $DepsDir)",
        "-DCMAKE_BUILD_TYPE=$BuildType",
        "-DDEP_DEBUG=$depDebug",
        "-DORCA_INCLUDE_DEBUG_INFO=$depDebugInfo"
    )
    $gitForCmake = Find-GitForCmake
    if ($gitForCmake) { $depsArgs += "-DGIT_EXECUTABLE=$(To-CmakePath $gitForCmake)" }

    Write-Host "[deps] Configuring OrcaSlicer_dep -> $DepsDir"
    $null = Invoke-Native $CmakeExe $depsArgs -What "deps configure"
    Write-Host "[deps] Building OrcaSlicer_dep (this takes a long time)..."
    $null = Invoke-Native $CmakeExe @("--build", $depsBuildDir, "--config", $BuildType, "--target", "deps", "--", "-m") -What "deps build"

    $probs = Test-DepsLayout $DepsDir
    if ($probs.Count -gt 0) { throw "OrcaSlicer_dep built but layout is wrong: " + ($probs -join "; ") }
    Write-Host "[deps] OrcaSlicer_dep ready: $DepsDir"
}

# ---------------------------------------------------------------------------
# 3-4. Configure, build, install
# ---------------------------------------------------------------------------

$DepsPrefix = To-CmakePath (Join-Path $DepsDir "usr\local")
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

$cmakeArgs = @(
    "-S", $WorktreeDir,
    "-B", $BuildDir,
    "-G", $Generator,
    "-A", "x64",
    "-DBBL_RELEASE_TO_PUBLIC=1",
    "-DORCA_TOOLS=ON",
    "-DCMAKE_PREFIX_PATH=$DepsPrefix",
    "-DOPENSSL_ROOT_DIR=$DepsPrefix",
    "-DCMAKE_INSTALL_PREFIX=$InstallDirCmake",
    "-DCMAKE_BUILD_TYPE=$BuildType",
    "-DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=$InjectCmake",
    "-DORCA_TEST_BRIDGE_DIR=$BridgeRootCmake",
    "-DORCA_TEST_BRIDGE_ORCA_REF=$CommitSha"
)
if ($DepsSrcDir -and (Test-Path $DepsSrcDir)) { $cmakeArgs += "-DDEPS_SRC_DIR=$(To-CmakePath $DepsSrcDir)" }
if ($Win10SdkPath) { $cmakeArgs += "-DWIN10SDK_PATH=$(To-CmakePath $Win10SdkPath)" }

Write-Host "[3/4] Configuring CMake with injected orca-test-bridge..."
$null = Invoke-Native $CmakeExe $cmakeArgs -What "CMake configure"

Write-Host "[4/4] Building and installing ($BuildType)..."
$null = Invoke-Native $CmakeExe @("--build", $BuildDir, "--config", $BuildType, "--target", "Snapmaker_Orca_app_gui", "COPY_DLLS", "--", "-m") -What "CMake build"
$null = Invoke-Native $CmakeExe @("--build", $BuildDir, "--config", $BuildType, "--target", "install") -What "CMake install"

# Ensure resources are present in the installed pack directory
$dstRes = Join-Path $InstallDir "resources"
$srcRes = Join-Path $WorktreeDir "resources"
if (-not (Test-Path $dstRes) -and (Test-Path $srcRes)) {
    Write-Host "[4/4] Linking resources into installed test pack..."
    $null = Invoke-Native "cmd" @("/c", "mklink", "/J", $dstRes, $srcRes) -Quiet -What "mklink resources"
}

Write-PackMarker -PackDir $InstallDir -Kind "full"

Write-Host ""
Write-Host "============================================================"
Write-Host "  Test package ready: $InstallDir"
Write-Host "  Run with:"
Write-Host "    `$env:ORCA_TEST_BRIDGE_PORT = '19527'"
Write-Host "    `$env:ORCA_TEST_BRIDGE_TOKEN = '<random-token>'"
Write-Host "    & '$InstallDir\snapmaker-orca.exe' --datadir '<clean-profile>'"
Write-Host "============================================================"
