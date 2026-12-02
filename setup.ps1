$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Confirm-ExitCode($Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed (exit code $LASTEXITCODE)." }
}

function Get-VerifiedFile($Url, $Destination, $ExpectedSha) {
    if ((Test-Path -LiteralPath $Destination) -and
        (Get-FileHash -LiteralPath $Destination).Hash -eq $ExpectedSha) { return }
    Write-Host "Downloading $Destination..."
    $partial = "$Destination.part"
    curl.exe --fail --location --retry 2 --output $partial $Url
    Confirm-ExitCode 'Download'
    if ((Get-FileHash -LiteralPath $partial).Hash -ne $ExpectedSha) {
        throw "Unexpected checksum for $Destination."
    }
    Move-Item -LiteralPath $partial -Destination $Destination -Force
}

foreach ($App in 'ffmpeg', 'ffprobe', 'ffplay', 'curl.exe') {
    if (-not (Get-Command $App -ErrorAction SilentlyContinue)) {
        throw "$App is required. Install a full FFmpeg build with: winget install --id Gyan.FFmpeg --exact"
    }
}

foreach ($Package in @(
    @{ Command = 'yt-dlp'; Id = 'yt-dlp.yt-dlp' },
    @{ Command = 'deno'; Id = 'DenoLand.Deno' }
)) {
    if (-not (Get-Command $Package.Command -ErrorAction SilentlyContinue) -and
        -not (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\$($Package.Command).exe"))) {
        winget install --id $Package.Id --exact --source winget --silent --accept-source-agreements --accept-package-agreements
        Confirm-ExitCode "Installing $($Package.Command)"
    }
}

New-Item -ItemType Directory -Force -Path '.runtime' | Out-Null
$Python = '.runtime\venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    python -c "import sys, tkinter; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 13))"
    Confirm-ExitCode 'Checking Python 3.10–3.13 with Tk'
    python -m venv '.runtime\venv'
    Confirm-ExitCode 'Creating the application environment'
}

& $Python -m pip --disable-pip-version-check install -r requirements.txt
Confirm-ExitCode 'Installing packages'
if (-not (Test-Path -LiteralPath '.runtime\whisper-small\model.bin')) {
    Write-Host 'Downloading Whisper Small...'
    $env:HF_HUB_DISABLE_IMPLICIT_TOKEN = '1'
    & $Python -c "from faster_whisper.utils import download_model; download_model('small', output_dir='.runtime/whisper-small')"
    Confirm-ExitCode 'Downloading Whisper'
}
if (-not (Test-Path -LiteralPath '.runtime\llama\llama-server.exe')) {
    Get-VerifiedFile 'https://github.com/ggml-org/llama.cpp/releases/download/b11193/llama-b11193-bin-win-vulkan-x64.zip' `
        '.runtime\llama.zip' 'A106346B30D79883626BD9CF9F0D787FF949EEAF3FEAF6A4F31D41A2ECF9086B'
    Expand-Archive -LiteralPath '.runtime\llama.zip' -DestinationPath '.runtime\llama' -Force
}
Get-VerifiedFile 'https://huggingface.co/bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf?download=true&source=interview-editor' `
    '.runtime\story.gguf' '2FDE00CE69DD4899C70D020845E2638353015BBA0FDF161B3EB965F2BCA4464E'

& $Python -c "import tkinter, faster_whisper; import app"
Confirm-ExitCode 'Checking the application'
Write-Host 'Setup complete. Open the CMD launcher in this folder.'
