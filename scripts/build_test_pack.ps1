<#
.SYNOPSIS
    Injects orca-test-bridge into an isolated git worktree of gitlab-orca and builds a test package.

.DESCRIPTION
    Keeps E:\snaporca\gitlab-orca\OrcaSlicer completely untouched (zero dirty files).
    Steps:
      1. Creates/updates a disposable git worktree for the requested commit/branch.
      2. Applies minimal #ifdef ORCA_TEST_BRIDGE anchors via patches/apply_hooks.py.
      3. Configures CMake with -DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=... (reusing prebuilt gitlab_deps).
      4. Builds and installs the instrumented Snapmaker Orca binary + DLL into -OutDir.

.EXAMPLE
    .\scripts\build_test_pack.ps1 `
        -OrcaRepo "E:\snaporca\gitlab-orca\OrcaSlicer" `
        -Ref "HEAD" `
        -DepsDir "E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep" `
        -DepsSrcDir "E:\snaporca\gitlab-orca\OrcaSlicer\gitlab_deps_src" `
        -BuildType "RelWithDebInfo"
#>

[CmdletBinding()]
param(
    [string]$OrcaRepo = "E:\snaporca\gitlab-orca\OrcaSlicer",
    [string]$Ref = "HEAD",
    [string]$WorkRoot = "E:\snaporca\orca-test-bridge\.work",
    [string]$DepsDir = "",
    [string]$DepsSrcDir = "",
    [ValidateSet("Release", "RelWithDebInfo", "Debug")]
    [string]$BuildType = "Release",
    [string]$Generator = "Visual Studio 17 2022",
    [string]$CmakeExe = "",
    [string]$Win10SdkPath = "",
    [switch]$PrepareOnly,
    [switch]$FastDllOnly,
    [switch]$CleanWorktree
)

$ErrorActionPreference = "Stop"

$BridgeRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$InjectCmake = (Join-Path $BridgeRoot "cmake\inject.cmake").Replace("\", "/")
$ApplyHooksPy = Join-Path $BridgeRoot "patches\apply_hooks.py"

if (-not (Test-Path (Join-Path $OrcaRepo ".git"))) {
    throw "OrcaRepo is not a valid git repository: $OrcaRepo"
}

$CommitSha = (git -C $OrcaRepo rev-parse --short=10 $Ref).Trim()
if ($LASTEXITCODE -ne 0 -or -not $CommitSha) {
    throw "Failed to resolve git ref '$Ref' in $OrcaRepo"
}

$WorktreeDir = Join-Path $WorkRoot "wt-$CommitSha"
$BuildDir    = Join-Path $WorkRoot "build-$CommitSha-$BuildType"
$InstallDir  = Join-Path $WorkRoot "pack-$CommitSha-$BuildType"

New-Item -ItemType Directory -Force -Path $WorkRoot | Out-Null

Write-Host "============================================================"
Write-Host "  orca-test-bridge :: Isolated Inject & Build"
Write-Host "  OrcaRepo   : $OrcaRepo"
Write-Host "  Ref / SHA  : $Ref ($CommitSha)"
Write-Host "  BridgeRoot : $BridgeRoot"
Write-Host "  Worktree   : $WorktreeDir"
Write-Host "  BuildDir   : $BuildDir"
Write-Host "  InstallDir : $InstallDir"
Write-Host "============================================================"

# 1. Create or reset isolated git worktree (primary repo stays clean)
if ($CleanWorktree -and (Test-Path $WorktreeDir)) {
    Write-Host "[1/4] Removing existing worktree $WorktreeDir..."
    git -C $OrcaRepo worktree remove --force $WorktreeDir 2>$null
    if (Test-Path $WorktreeDir) { Remove-Item -Recurse -Force $WorktreeDir }
}

if (-not (Test-Path $WorktreeDir)) {
    Write-Host "[1/4] Creating detached git worktree at $CommitSha..."
    git -C $OrcaRepo worktree add --detach $WorktreeDir $CommitSha
    if ($LASTEXITCODE -ne 0) { throw "git worktree add failed" }
} else {
    Write-Host "[1/4] Reusing existing worktree $WorktreeDir (resetting tracked files)..."
    git -C $WorktreeDir checkout -- .
}

# 2. Apply minimal hooks inside the disposable worktree only
Write-Host "[2/4] Applying minimal ORCA_TEST_BRIDGE hooks..."
python $ApplyHooksPy $WorktreeDir --emit-diff (Join-Path $WorkRoot "applied_hooks_$CommitSha.patch")
if ($LASTEXITCODE -ne 0) { throw "apply_hooks.py failed" }

if ($PrepareOnly) {
    Write-Host "[DONE] -PrepareOnly set. Worktree is patched and ready at: $WorktreeDir"
    Write-Host "       Primary repo status check:"
    git -C $OrcaRepo status -s
    exit 0
}

# Stage snapmaker_connect bundle if script exists (matches build_release_vs2022.bat)
$stageConnectPy = Join-Path $WorktreeDir "scripts\packaging\stage_connect_bundle.py"
$connectLock    = Join-Path $WorktreeDir ".github\connect-bundle.lock.json"
if ((Test-Path $stageConnectPy) -and (Test-Path $connectLock)) {
    Write-Host "[2/4] Staging snapmaker_connect bundle..."
    python $stageConnectPy --lock $connectLock --platform windows-x64 --resources-dir (Join-Path $WorktreeDir "resources")
    if ($LASTEXITCODE -ne 0) { throw "stage_connect_bundle.py failed" }
}

# 3. Locate CMake & Dependencies
if (-not $CmakeExe) {
    $candidates = @(
        (Get-Command cmake -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
        "C:\Program Files\CMake\bin\cmake.exe",
        "C:\Program Files\Microsoft Visual Studio\2022\Enterprise\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe",
        "C:\Program Files\Microsoft Visual Studio\2022\Professional\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe",
        "C:\Program Files\Microsoft Visual Studio\2022\Community\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe",
        "C:\Program Files\Microsoft Visual Studio\2022\BuildTools\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe"
    ) | Where-Object { $_ -and (Test-Path $_) }
    $CmakeExe = $candidates | Select-Object -First 1
}
if (-not $CmakeExe) {
    throw "cmake.exe not found. Install CMake (3.19-3.31) + VS2022 Build Tools or pass -CmakeExe."
}

if (-not $DepsDir) {
    foreach ($cand in @(
        (Join-Path $OrcaRepo "deps\build\OrcaSlicer_dep"),
        (Join-Path $OrcaRepo "gitlab_vendor\gitlab_deps\build\OrcaSlicer_dep")
    )) {
        if (Test-Path $cand) { $DepsDir = $cand; break }
    }
}
if (-not $DepsDir -or -not (Test-Path $DepsDir)) {
    throw "Prebuilt OrcaSlicer_dep not found. Run build_release_vs2022.bat deps first or pass -DepsDir."
}

if (-not $Win10SdkPath -and $env:WindowsSdkDir -and $env:WindowsSDKVersion) {
    $sdkCand = (Join-Path $env:WindowsSdkDir "Include\$($env:WindowsSDKVersion)").TrimEnd("\")
    if (Test-Path (Join-Path $sdkCand "winrt\windows.graphics.printing3d.h")) {
        $Win10SdkPath = $sdkCand
    }
}

$DepsPrefix = (Join-Path $DepsDir "usr\local").Replace("\", "/")
$BridgeRootCmake = $BridgeRoot.Replace("\", "/")
$InstallDirCmake = $InstallDir.Replace("\", "/")

# 4. Configure & Build with CMake injection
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
    "-DORCA_TEST_BRIDGE_DIR=$BridgeRootCmake"
)

if ($DepsSrcDir -and (Test-Path $DepsSrcDir)) {
    $cmakeArgs += "-DDEPS_SRC_DIR=$($DepsSrcDir.Replace('\', '/'))"
}
if ($Win10SdkPath) {
    $cmakeArgs += "-DWIN10SDK_PATH=$($Win10SdkPath.Replace('\', '/'))"
}

if ($FastDllOnly) {
    Write-Host "[FAST] Rebuilding Snapmaker_Orca_app_gui DLL only into $InstallDir..."
    & $CmakeExe --build $BuildDir --config $BuildType --target Snapmaker_Orca_app_gui -- -m
    if ($LASTEXITCODE -ne 0) { throw "CMake fast DLL build failed" }
    $builtDll = Join-Path $BuildDir "src\$BuildType\Snapmaker_Orca.dll"
    $builtPdb = Join-Path $BuildDir "src\$BuildType\Snapmaker_Orca.pdb"
    if (-not (Test-Path $builtDll)) { throw "Built DLL not found: $builtDll" }
    Copy-Item -Force $builtDll (Join-Path $InstallDir "Snapmaker_Orca.dll")
    if (Test-Path $builtPdb) { Copy-Item -Force $builtPdb (Join-Path $InstallDir "Snapmaker_Orca.pdb") }
    Write-Host "[FAST] Deployed updated Snapmaker_Orca.dll to $InstallDir"
    exit 0
}

Write-Host "[3/4] Configuring CMake with injected orca-test-bridge..."
& $CmakeExe @cmakeArgs
if ($LASTEXITCODE -ne 0) { throw "CMake configure failed" }

Write-Host "[4/4] Building and installing ($BuildType)..."
& $CmakeExe --build $BuildDir --config $BuildType --target Snapmaker_Orca_app_gui COPY_DLLS -- -m
if ($LASTEXITCODE -ne 0) { throw "CMake build failed" }

& $CmakeExe --build $BuildDir --config $BuildType --target install
if ($LASTEXITCODE -ne 0) { throw "CMake install failed" }

# Ensure resources are present in the installed pack directory
$dstRes = Join-Path $InstallDir "resources"
$srcRes = Join-Path $WorktreeDir "resources"
if (-not (Test-Path $dstRes) -and (Test-Path $srcRes)) {
    Write-Host "[4/4] Linking resources into installed test pack..."
    cmd /c mklink /J "`"$dstRes`"" "`"$srcRes`"" | Out-Null
}

Write-Host ""
Write-Host "============================================================"
Write-Host "  Test package ready: $InstallDir"
Write-Host "  Run with:"
Write-Host "    `$env:ORCA_TEST_BRIDGE_PORT = '19527'"
Write-Host "    & '$InstallDir\snapmaker-orca.exe' --datadir '<clean-profile>'"
Write-Host "============================================================"
