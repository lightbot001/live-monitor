param(
    [switch]$Install,
    [switch]$PreferChoco = $true,
    [switch]$PreferWinget = $false
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Test-CommandExists {
    param([Parameter(Mandatory = $true)][string]$Name)
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Refresh-PathInSession {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machinePath;$userPath"
}

function Ensure-Directory {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path | Out-Null
    }
}

function Test-PythonModule {
    param([Parameter(Mandatory = $true)][string]$ModuleName)
    $code = "import importlib.util as u; print('1' if u.find_spec('$ModuleName') else '0')"
    $result = & python -c $code
    return ($LASTEXITCODE -eq 0 -and ($result | Select-Object -Last 1) -eq "1")
}

function Add-ToUserPathIfMissing {
    param([Parameter(Mandatory = $true)][string]$PathToAdd)
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ([string]::IsNullOrWhiteSpace($userPath)) {
        [Environment]::SetEnvironmentVariable("Path", $PathToAdd, "User")
        return
    }
    $parts = $userPath.Split(";") | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" }
    if ($parts -contains $PathToAdd) {
        return
    }
    $newUserPath = "$userPath;$PathToAdd"
    [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
}

function Write-FileContent {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content
    )
    Set-Content -Path $Path -Value $Content -Encoding Ascii -NoNewline
}

function Show-ToolStatus {
    param(
        [Parameter(Mandatory = $true)][string]$ToolName,
        [Parameter(Mandatory = $true)][bool]$Found
    )
    if ($Found) {
        Write-Host "[OK] $ToolName found"
    }
    else {
        Write-Host "[MISSING] $ToolName not found"
    }
}

function Invoke-InstallYtDlp {
    param(
        [Parameter(Mandatory = $true)][bool]$UseChoco,
        [Parameter(Mandatory = $true)][bool]$UseWinget
    )

    if ($UseChoco -and (Test-CommandExists "choco")) {
        Write-Host "[INSTALL] yt-dlp via choco"
        choco install -y yt-dlp
        return
    }

    if ($UseWinget -and (Test-CommandExists "winget")) {
        Write-Host "[INSTALL] yt-dlp via winget"
        winget install --id yt-dlp.yt-dlp -e --accept-package-agreements --accept-source-agreements
        return
    }

    if (Test-CommandExists "python") {
        Write-Host "[INSTALL] yt-dlp via python -m pip --user"
        python -m pip install --user yt-dlp
        return
    }

    throw "No installation method available for yt-dlp."
}

function Invoke-InstallStreamlink {
    param(
        [Parameter(Mandatory = $true)][bool]$UseChoco,
        [Parameter(Mandatory = $true)][bool]$UseWinget
    )

    if ($UseChoco -and (Test-CommandExists "choco")) {
        Write-Host "[INSTALL] streamlink via choco"
        choco install -y streamlink
        return
    }

    if ($UseWinget -and (Test-CommandExists "winget")) {
        Write-Host "[INSTALL] streamlink via winget"
        winget install --id Streamlink.Streamlink -e --accept-package-agreements --accept-source-agreements
        return
    }

    if (Test-CommandExists "python") {
        Write-Host "[INSTALL] streamlink via python -m pip --user"
        python -m pip install --user streamlink
        return
    }

    throw "No installation method available for streamlink."
}

function Invoke-InstallFfmpeg {
    param(
        [Parameter(Mandatory = $true)][bool]$UseChoco,
        [Parameter(Mandatory = $true)][bool]$UseWinget
    )

    if ($UseChoco -and (Test-CommandExists "choco")) {
        Write-Host "[INSTALL] ffmpeg via choco"
        choco install -y ffmpeg
        return
    }

    if ($UseWinget -and (Test-CommandExists "winget")) {
        Write-Host "[INSTALL] ffmpeg via winget"
        winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements
        return
    }

    if (Test-CommandExists "python") {
        Write-Host "[INSTALL] ffmpeg provider via python -m pip --user imageio-ffmpeg"
        python -m pip install --user imageio-ffmpeg
        return
    }

    throw "No installation method available for ffmpeg."
}

function Invoke-InstallWhisper {
    if (Test-CommandExists "python") {
        Write-Host "[INSTALL] whisper via python -m pip --user openai-whisper"
        python -m pip install --user openai-whisper
        return
    }
    throw "No installation method available for whisper."
}

function Invoke-InstallOpenCV {
    if (Test-CommandExists "python") {
        Write-Host "[INSTALL] opencv via python -m pip --user opencv-python-headless"
        python -m pip install --user opencv-python-headless
        return
    }
    throw "No installation method available for opencv."
}

function Invoke-InstallOpenCC {
    if (Test-CommandExists "python") {
        Write-Host "[INSTALL] opencc via python -m pip --user opencc-python-reimplemented"
        python -m pip install --user opencc-python-reimplemented
        return
    }
    throw "No installation method available for opencc."
}

function Invoke-InstallDashboardApiDeps {
    if (Test-CommandExists "python") {
        Write-Host "[INSTALL] dashboard api deps via python -m pip --user fastapi uvicorn"
        python -m pip install --user fastapi uvicorn
        return
    }
    throw "No installation method available for dashboard api deps."
}

function Print-Version {
    param(
        [Parameter(Mandatory = $true)][string]$ToolName,
        [Parameter(Mandatory = $true)][string]$ShimDir
    )
    try {
        switch ($ToolName) {
            "yt-dlp" { & yt-dlp --version | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] yt-dlp $_" } }
            "streamlink" { & streamlink --version | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] streamlink $_" } }
            "ffmpeg" { & ffmpeg -version | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] ffmpeg $_" } }
            "whisper" { & python -c "import whisper; print(getattr(whisper,'__version__','unknown'))" | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] whisper $_" } }
            "opencv" { & python -c "import cv2; print(getattr(cv2,'__version__','unknown'))" | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] opencv $_" } }
            "opencc" { & python -c "import opencc; print(getattr(opencc,'__version__','unknown'))" | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] opencc $_" } }
            "fastapi" { & python -c "import fastapi; print(getattr(fastapi,'__version__','unknown'))" | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] fastapi $_" } }
            "uvicorn" { & python -c "import uvicorn; print(getattr(uvicorn,'__version__','unknown'))" | Select-Object -First 1 | ForEach-Object { Write-Host "[VERSION] uvicorn $_" } }
            default { Write-Host "[INFO] Unknown tool: $ToolName" }
        }
    }
    catch {
        Write-Host "[WARN] Failed to read version for ${ToolName}: $($_.Exception.Message)"
    }
}

function Ensure-YtDlpShim {
    param([Parameter(Mandatory = $true)][string]$ShimDir)
    if (Test-CommandExists "yt-dlp") {
        return
    }
    if (-not (Test-PythonModule "yt_dlp")) {
        return
    }
    $shimPath = Join-Path $ShimDir "yt-dlp.cmd"
    $content = "@echo off`r`npython -m yt_dlp %*`r`n"
    Write-FileContent -Path $shimPath -Content $content
    Write-Host "[SHIM] Created $shimPath"
}

function Ensure-FfmpegShim {
    param([Parameter(Mandatory = $true)][string]$ShimDir)
    if (Test-CommandExists "ffmpeg") {
        return
    }
    if (-not (Test-PythonModule "imageio_ffmpeg")) {
        return
    }
    $shimPath = Join-Path $ShimDir "ffmpeg.cmd"
    $content = @"
@echo off
for /f "delims=" %%i in ('python -c "import imageio_ffmpeg as i; print(i.get_ffmpeg_exe())"') do set "FFMPEG_EXE=%%i"
if not defined FFMPEG_EXE exit /b 1
"%FFMPEG_EXE%" %*
"@
    Write-FileContent -Path $shimPath -Content $content
    Write-Host "[SHIM] Created $shimPath"
}

function Ensure-StreamlinkShim {
    param([Parameter(Mandatory = $true)][string]$ShimDir)
    if (Test-CommandExists "streamlink") {
        return
    }
    if (-not (Test-PythonModule "streamlink")) {
        return
    }
    $shimPath = Join-Path $ShimDir "streamlink.cmd"
    $content = "@echo off`r`npython -m streamlink %*`r`n"
    Write-FileContent -Path $shimPath -Content $content
    Write-Host "[SHIM] Created $shimPath"
}

function Ensure-WhisperShim {
    param([Parameter(Mandatory = $true)][string]$ShimDir)
    if (Test-CommandExists "whisper") {
        return
    }
    if (-not (Test-PythonModule "whisper")) {
        return
    }
    $shimPath = Join-Path $ShimDir "whisper.cmd"
    $content = "@echo off`r`npython -m whisper %*`r`n"
    Write-FileContent -Path $shimPath -Content $content
    Write-Host "[SHIM] Created $shimPath"
}

function Ensure-ShimsAndPath {
    param([Parameter(Mandatory = $true)][string]$ShimDir)
    Ensure-Directory -Path $ShimDir
    Ensure-YtDlpShim -ShimDir $ShimDir
    Ensure-StreamlinkShim -ShimDir $ShimDir
    Ensure-FfmpegShim -ShimDir $ShimDir
    Ensure-WhisperShim -ShimDir $ShimDir
    Add-ToUserPathIfMissing -PathToAdd $ShimDir
    Refresh-PathInSession
}

function Get-ToolState {
    param([Parameter(Mandatory = $true)][string]$ShimDir)

    $hasYtCommand = Test-CommandExists "yt-dlp"
    $hasYtModule = Test-PythonModule "yt_dlp"
    $hasYtShim = Test-Path -LiteralPath (Join-Path $ShimDir "yt-dlp.cmd")
    $hasStreamlinkCommand = Test-CommandExists "streamlink"
    $hasStreamlinkModule = Test-PythonModule "streamlink"
    $hasStreamlinkShim = Test-Path -LiteralPath (Join-Path $ShimDir "streamlink.cmd")
    $hasFfCommand = Test-CommandExists "ffmpeg"
    $hasFfModule = Test-PythonModule "imageio_ffmpeg"
    $hasFfShim = Test-Path -LiteralPath (Join-Path $ShimDir "ffmpeg.cmd")
    $hasWhisperCommand = Test-CommandExists "whisper"
    $hasWhisperModule = Test-PythonModule "whisper"
    $hasWhisperShim = Test-Path -LiteralPath (Join-Path $ShimDir "whisper.cmd")
    $hasCv2Module = Test-PythonModule "cv2"
    $hasOpenCCModule = Test-PythonModule "opencc"
    $hasFastapiModule = Test-PythonModule "fastapi"
    $hasUvicornModule = Test-PythonModule "uvicorn"

    $ytReady = $hasYtCommand -or $hasYtModule
    $streamlinkReady = $hasStreamlinkCommand -or $hasStreamlinkModule
    $downloadReady = $ytReady -or $streamlinkReady
    $ffReady = $hasFfCommand -or $hasFfModule
    $whisperReady = $hasWhisperCommand -or $hasWhisperModule
    $dashboardApiReady = $hasFastapiModule -and $hasUvicornModule
    $projectReady = $hasFfModule -and $hasFfShim -and (
        ($hasYtModule -and $hasYtShim) -or ($hasStreamlinkModule -and $hasStreamlinkShim)
    )

    return @{
        hasYtCommand = $hasYtCommand
        hasYtModule = $hasYtModule
        hasYtShim = $hasYtShim
        hasStreamlinkCommand = $hasStreamlinkCommand
        hasStreamlinkModule = $hasStreamlinkModule
        hasStreamlinkShim = $hasStreamlinkShim
        hasFfCommand = $hasFfCommand
        hasFfModule = $hasFfModule
        hasFfShim = $hasFfShim
        hasWhisperCommand = $hasWhisperCommand
        hasWhisperModule = $hasWhisperModule
        hasWhisperShim = $hasWhisperShim
        hasCv2Module = $hasCv2Module
        hasOpenCCModule = $hasOpenCCModule
        hasFastapiModule = $hasFastapiModule
        hasUvicornModule = $hasUvicornModule
        ytReady = $ytReady
        streamlinkReady = $streamlinkReady
        downloadReady = $downloadReady
        ffReady = $ffReady
        whisperReady = $whisperReady
        dashboardApiReady = $dashboardApiReady
        projectReady = $projectReady
    }
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$shimDir = Join-Path $projectRoot "tools\bin"

Write-Host "[STEP] Initial tool check"
$state = Get-ToolState -ShimDir $shimDir
Show-ToolStatus -ToolName "yt-dlp command" -Found $state.hasYtCommand
Show-ToolStatus -ToolName "yt_dlp module" -Found $state.hasYtModule
Show-ToolStatus -ToolName "yt-dlp project shim" -Found $state.hasYtShim
Show-ToolStatus -ToolName "streamlink command" -Found $state.hasStreamlinkCommand
Show-ToolStatus -ToolName "streamlink module" -Found $state.hasStreamlinkModule
Show-ToolStatus -ToolName "streamlink project shim" -Found $state.hasStreamlinkShim
Show-ToolStatus -ToolName "ffmpeg command" -Found $state.hasFfCommand
Show-ToolStatus -ToolName "imageio_ffmpeg module" -Found $state.hasFfModule
Show-ToolStatus -ToolName "ffmpeg project shim" -Found $state.hasFfShim
Show-ToolStatus -ToolName "whisper command" -Found $state.hasWhisperCommand
Show-ToolStatus -ToolName "whisper module" -Found $state.hasWhisperModule
Show-ToolStatus -ToolName "whisper project shim" -Found $state.hasWhisperShim
Show-ToolStatus -ToolName "opencv module" -Found $state.hasCv2Module
Show-ToolStatus -ToolName "opencc module" -Found $state.hasOpenCCModule
Show-ToolStatus -ToolName "fastapi module" -Found $state.hasFastapiModule
Show-ToolStatus -ToolName "uvicorn module" -Found $state.hasUvicornModule

if (-not $Install) {
    if ($state.hasYtCommand) { Print-Version -ToolName "yt-dlp" -ShimDir $shimDir }
    if ($state.hasStreamlinkCommand) { Print-Version -ToolName "streamlink" -ShimDir $shimDir }
    if ($state.hasFfCommand) { Print-Version -ToolName "ffmpeg" -ShimDir $shimDir }
    if ($state.hasWhisperCommand) { Print-Version -ToolName "whisper" -ShimDir $shimDir }
    if ($state.hasCv2Module) { Print-Version -ToolName "opencv" -ShimDir $shimDir }
    if ($state.hasOpenCCModule) { Print-Version -ToolName "opencc" -ShimDir $shimDir }
    if ($state.hasFastapiModule) { Print-Version -ToolName "fastapi" -ShimDir $shimDir }
    if ($state.hasUvicornModule) { Print-Version -ToolName "uvicorn" -ShimDir $shimDir }

    if (-not ($state.downloadReady -and $state.ffReady)) {
        Write-Host "[RESULT] Missing required tools. Run this script with -Install."
        exit 1
    }
    if (-not $state.whisperReady) {
        Write-Host "[WARN] whisper not ready. Reports will skip ASR and use silence-only analysis."
    }
    if (-not $state.hasCv2Module) {
        Write-Host "[WARN] opencv not ready. Reports will skip visual-state analysis."
    }
    if (-not $state.hasOpenCCModule) {
        Write-Host "[WARN] opencc not ready. Transcript will not be normalized to Simplified Chinese."
    }
    if (-not $state.dashboardApiReady) {
        Write-Host "[WARN] dashboard api deps are missing. Frontend cannot drive backend without fastapi + uvicorn."
    }

    if ($state.projectReady) {
        Write-Host "[RESULT] Project-local toolchain is ready (tools/bin shims). Global PATH is not active in this shell."
        exit 0
    }

    if (-not (($state.hasYtCommand -or $state.hasStreamlinkCommand) -and $state.hasFfCommand)) {
        Write-Host "[RESULT] Modules are present but command shims/path are incomplete. Run with -Install."
        exit 1
    }

    Write-Host "[RESULT] Toolchain is ready."
    exit 0
}

Write-Host "[STEP] Installing missing tools"
if (-not $state.ytReady) {
    Invoke-InstallYtDlp -UseChoco:$PreferChoco -UseWinget:$PreferWinget
}
if (-not $state.streamlinkReady) {
    Invoke-InstallStreamlink -UseChoco:$PreferChoco -UseWinget:$PreferWinget
}
if (-not $state.ffReady) {
    Invoke-InstallFfmpeg -UseChoco:$PreferChoco -UseWinget:$PreferWinget
}
if (-not $state.whisperReady) {
    Invoke-InstallWhisper
}
if (-not $state.hasCv2Module) {
    Invoke-InstallOpenCV
}
if (-not $state.hasOpenCCModule) {
    Invoke-InstallOpenCC
}
if (-not $state.dashboardApiReady) {
    Invoke-InstallDashboardApiDeps
}

Write-Host "[STEP] Creating command shims and updating PATH"
Ensure-ShimsAndPath -ShimDir $shimDir

Write-Host "[STEP] Post-install check"
$state = Get-ToolState -ShimDir $shimDir
Show-ToolStatus -ToolName "yt-dlp command" -Found $state.hasYtCommand
Show-ToolStatus -ToolName "yt_dlp module" -Found $state.hasYtModule
Show-ToolStatus -ToolName "yt-dlp project shim" -Found $state.hasYtShim
Show-ToolStatus -ToolName "streamlink command" -Found $state.hasStreamlinkCommand
Show-ToolStatus -ToolName "streamlink module" -Found $state.hasStreamlinkModule
Show-ToolStatus -ToolName "streamlink project shim" -Found $state.hasStreamlinkShim
Show-ToolStatus -ToolName "ffmpeg command" -Found $state.hasFfCommand
Show-ToolStatus -ToolName "imageio_ffmpeg module" -Found $state.hasFfModule
Show-ToolStatus -ToolName "ffmpeg project shim" -Found $state.hasFfShim
Show-ToolStatus -ToolName "whisper command" -Found $state.hasWhisperCommand
Show-ToolStatus -ToolName "whisper module" -Found $state.hasWhisperModule
Show-ToolStatus -ToolName "whisper project shim" -Found $state.hasWhisperShim
Show-ToolStatus -ToolName "opencv module" -Found $state.hasCv2Module
Show-ToolStatus -ToolName "opencc module" -Found $state.hasOpenCCModule
Show-ToolStatus -ToolName "fastapi module" -Found $state.hasFastapiModule
Show-ToolStatus -ToolName "uvicorn module" -Found $state.hasUvicornModule

if ($state.hasYtCommand) { Print-Version -ToolName "yt-dlp" -ShimDir $shimDir }
if ($state.hasStreamlinkCommand) { Print-Version -ToolName "streamlink" -ShimDir $shimDir }
if ($state.hasFfCommand) { Print-Version -ToolName "ffmpeg" -ShimDir $shimDir }
if ($state.hasWhisperCommand) { Print-Version -ToolName "whisper" -ShimDir $shimDir }
if ($state.hasCv2Module) { Print-Version -ToolName "opencv" -ShimDir $shimDir }
if ($state.hasOpenCCModule) { Print-Version -ToolName "opencc" -ShimDir $shimDir }
if ($state.hasFastapiModule) { Print-Version -ToolName "fastapi" -ShimDir $shimDir }
if ($state.hasUvicornModule) { Print-Version -ToolName "uvicorn" -ShimDir $shimDir }

if (-not (($state.hasYtCommand -or $state.hasStreamlinkCommand) -and $state.hasFfCommand)) {
    Write-Host "[RESULT] Install finished but toolchain is still incomplete."
    exit 1
}
if (-not $state.whisperReady) {
    Write-Host "[RESULT] Install finished but whisper is still missing."
    exit 1
}
if (-not $state.hasCv2Module) {
    Write-Host "[RESULT] Install finished but opencv is still missing."
    exit 1
}
if (-not $state.hasOpenCCModule) {
    Write-Host "[RESULT] Install finished but opencc is still missing."
    exit 1
}
if (-not $state.dashboardApiReady) {
    Write-Host "[RESULT] Install finished but dashboard api deps are still missing."
    exit 1
}

Write-Host "[RESULT] Toolchain is ready."
exit 0
