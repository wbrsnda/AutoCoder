# AutoCoder 统一启动器 —— PowerShell / Windows Terminal / VS Code 集成终端
# 用法：把 bin\ 加入 PATH，之后在任意目录执行 `autocoder` 即可唤起交互。
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $CliArgs
)

$Root = if ($env:AUTOCODER_HOME) { $env:AUTOCODER_HOME } else { Split-Path -Parent $PSScriptRoot }
$env:AUTOCODER_HOME = $Root
$env:PYTHONUTF8 = "1"
if (-not $env:PYTHONIOENCODING) { $env:PYTHONIOENCODING = "utf-8:replace" }

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = Join-Path $Root ".venv\bin\python" }
if (-not (Test-Path $Py)) { $Py = "python" }

Push-Location $Root
try {
    & $Py -m autocoder.cli @CliArgs
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code
