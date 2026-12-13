<#
.SYNOPSIS
  Windows 用の配布物を作る: 処理エンジン（exe 化）→ 画面アプリ → インストーラー。

.DESCRIPTION
  1. ビルド用の Python 環境を作り、処理エンジンと PyInstaller・llama-cpp-python を入れる
  2. 翻訳モデル（OPUS-MT）を CTranslate2 形式に変換する（torch が必要なため、ビルド時に済ませて同梱する）
  3. PyInstaller で engine\ を作り、自己診断（selftest）を実行する
  4. 画面アプリを自己完結型（.NET ランタイム込み）で発行する
  5. インストール不要のポータブル版（zip）を作る
  6. Inno Setup でインストーラーを作る

  成果物: build\portable\LocalTranscript-Portable-<版>.zip
          build\installer\LocalTranscript-Setup-<版>.exe
  文字起こし（約 480 MB）と要約（約 2.5 GB）のモデルは同梱せず、初回起動時に取得または導入する。

.EXAMPLE
  pwsh -File packaging\build.ps1      （Windows PowerShell 5.1 でも可。このファイルは BOM 付き UTF-8）
#>
param(
    [string]$Python = "python",
    [string]$Version = "",
    [switch]$SkipTranslationModels,
    [switch]$SkipPortable,
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
# 処理エンジンの出力（UTF-8）を正しく読む
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = "1"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
$Build = Join-Path $Root "build"
Set-Location $Root

function Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }
function Run($exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "失敗しました（終了コード $LASTEXITCODE）: $exe $($argv -join ' ')" }
}

if (-not $Version) {
    $Version = (Select-String -Path pyproject.toml -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
}
Write-Host "版: $Version"

# --- 1. Python 環境 ---------------------------------------------------------------
Step "ビルド用 Python 環境"
$Venv = Join-Path $Build "venv"
if (-not (Test-Path $Venv)) { Run $Python @("-m", "venv", $Venv) }
$Py = Join-Path $Venv "Scripts\python.exe"
Run $Py @("-m", "pip", "install", "--upgrade", "pip", "wheel")
Run $Py @("-m", "pip", "install", ".", "pyinstaller>=6.6")
# 要約（llama.cpp）。CPU 版のビルド済み wheel を優先し、なければソースからビルドする。
& $Py -m pip install "llama-cpp-python>=0.3" --only-binary llama-cpp-python `
    --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
if ($LASTEXITCODE -ne 0) {
    Write-Warning "llama-cpp-python のビルド済み wheel がないため、ソースからビルドします（数分かかります）"
    $env:CMAKE_ARGS = "-DGGML_NATIVE=OFF"
    Run $Py @("-m", "pip", "install", "llama-cpp-python>=0.3")
}

# --- 2. 翻訳モデルの変換（同梱用） ------------------------------------------------------
$ModelHome = Join-Path $Build "modelhome"
$Models = Join-Path $ModelHome "models"
if (-not $SkipTranslationModels) {
    Step "翻訳モデル（OPUS-MT）を CTranslate2 形式に変換"
    Run $Py @("-m", "pip", "install", "torch", "--index-url", "https://download.pytorch.org/whl/cpu")
    Run $Py @("-m", "pip", "install", "transformers>=4.40")
    $env:SOUND_DAIRY_HOME = $ModelHome
    Run $Py @("-m", "sound_dairy", "models", "--download", "ja-en", "en-ja")
    Remove-Item Env:\SOUND_DAIRY_HOME
}

# --- 3. 処理エンジンの exe 化 ---------------------------------------------------------
Step "処理エンジン（PyInstaller）"
$Pyi = Join-Path $Build "pyi"
Run $Py @("-m", "PyInstaller", "packaging\engine\sound-dairy-engine.spec", "--noconfirm",
    "--distpath", (Join-Path $Pyi "dist"), "--workpath", (Join-Path $Pyi "work"))
$EngineDir = Join-Path $Pyi "dist\sound-dairy-engine"
$EngineExe = Join-Path $EngineDir "sound-dairy-engine.exe"

Step "処理エンジンの自己診断"
$env:SOUND_DAIRY_HOME = Join-Path $Build "selftest-home"
$env:HF_HUB_OFFLINE = "1"
Run $EngineExe @("selftest", "--require-llama")
Remove-Item Env:\SOUND_DAIRY_HOME, Env:\HF_HUB_OFFLINE

# --- 4. 画面アプリ ------------------------------------------------------------------
Step "画面アプリ（dotnet publish）"
$App = Join-Path $Build "app"
if (Test-Path $App) { Remove-Item $App -Recurse -Force }
Run "dotnet" @("publish", "app\src\LocalTranscript.App\LocalTranscript.App.csproj", "-c", "Release",
    "-r", "win-x64", "--self-contained", "true", "-p:Version=$Version", "-p:DebugType=none",
    # 画面アプリは exe 1 つにまとめる（配布フォルダーを LocalTranscript.exe・engine・models だけにする）
    "-p:PublishSingleFile=true", "-p:IncludeNativeLibrariesForSelfExtract=true", "-o", $App)

Step "配布フォルダーの組み立て"
Copy-Item $EngineDir (Join-Path $App "engine") -Recurse
if (Test-Path $Models) {
    New-Item -ItemType Directory (Join-Path $App "models") | Out-Null
    foreach ($m in @("opus-mt-ja-en", "opus-mt-en-jap")) {
        $src = Join-Path $Models $m
        if (-not (Test-Path (Join-Path $src "model.bin"))) { throw "翻訳モデルの変換結果がありません: $src" }
        Copy-Item $src (Join-Path $App "models\$m") -Recurse
    }
}
Copy-Item THIRD_PARTY_NOTICES.md $App
# インストーラーの説明画面用（Inno Setup は BOM 付き UTF-8 のテキストを読む）
$notices = Get-Content THIRD_PARTY_NOTICES.md -Raw -Encoding UTF8
[System.IO.File]::WriteAllText((Join-Path $App "THIRD_PARTY_NOTICES.txt"), $notices, [System.Text.UTF8Encoding]::new($true))

# 同梱版での結合確認（処理エンジンが同梱モデルを見つけられるか）
$env:SOUND_DAIRY_HOME = Join-Path $Build "selftest-home"
$out = & (Join-Path $App "engine\sound-dairy-engine.exe") selftest
$out | Write-Host
if (-not $SkipTranslationModels -and -not ($out -match "モデル ja-en: .*（同梱）")) { throw "同梱した翻訳モデルが見つかりません" }
Remove-Item Env:\SOUND_DAIRY_HOME

# --- 5. ポータブル版 ------------------------------------------------------------------
if (-not $SkipPortable) {
    Step "ポータブル版（zip）"
    $PortableRoot = Join-Path $Build "portable"
    $Portable = Join-Path $PortableRoot "LocalTranscript"
    if (Test-Path $PortableRoot) { Remove-Item $PortableRoot -Recurse -Force }
    New-Item -ItemType Directory $Portable | Out-Null
    Copy-Item (Join-Path $App "*") $Portable -Recurse -Exclude "THIRD_PARTY_NOTICES.txt"
    Copy-Item packaging\portable\portable.txt $Portable
    Copy-Item packaging\portable\README.txt (Join-Path $Portable "はじめにお読みください.txt")
    # 展開後と同じ配置で、処理エンジンが起動し同梱モデルを見つけられることを確かめる
    $PortableData = Join-Path $Portable "data"
    $env:SOUND_DAIRY_HOME = $PortableData
    $out = & (Join-Path $Portable "engine\sound-dairy-engine.exe") selftest
    $out | Write-Host
    Remove-Item Env:\SOUND_DAIRY_HOME
    if (-not $SkipTranslationModels -and -not ($out -match "モデル ja-en: .*（同梱）")) { throw "ポータブル版で同梱の翻訳モデルが見つかりません" }
    # 試験で作られたものは配布物に含めない（data\ は初回起動時に作る）
    if (Test-Path $PortableData) { Remove-Item $PortableData -Recurse -Force }
    $Zip = Join-Path $PortableRoot "LocalTranscript-Portable-$Version.zip"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    # フォルダーごと入れる（展開すると LocalTranscript\ ができる）
    [System.IO.Compression.ZipFile]::CreateFromDirectory($Portable, $Zip,
        [System.IO.Compression.CompressionLevel]::Optimal, $true)
    Write-Host "ポータブル版: $Zip（$([math]::Round((Get-Item $Zip).Length / 1MB)) MB）"
}

# --- 6. インストーラー ----------------------------------------------------------------
if ($SkipInstaller) { Write-Host "`n完了（インストーラーは作成していません）: $App"; exit 0 }
Step "インストーラー（Inno Setup）"
$Iscc = @(
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) { throw "Inno Setup 6 が見つかりません（winget install JRSoftware.InnoSetup）" }
Run $Iscc @("/DAppVersion=$Version", "/DSourceDir=$App", "/DOutputDir=$(Join-Path $Build 'installer')",
    "installer\LocalTranscript.iss")
Write-Host "`n完了: $(Join-Path $Build "installer\LocalTranscript-Setup-$Version.exe")" -ForegroundColor Green
