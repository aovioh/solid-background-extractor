# A Python-free Windows entry point. Normal actions never download anything.
# Use init once only when no validated runtime exists; reuse wins before setup.
param(
    [Parameter(Position=0)]
    [ValidateSet('check','ensure','init','exec')]
    [string]$Action = 'ensure',
    [Parameter(Position=1,ValueFromRemainingArguments=$true)]
    [string[]]$ToolArguments
)
$ErrorActionPreference = 'Stop'
# A PowerShell 7 host may pass PSModulePath into Windows PowerShell 5.1.
# Prepend this shell's own modules for Authenticode/Expand-Archive availability.
$taskNativeModules = Join-Path $PSHOME 'Modules'
$env:PSModulePath = $taskNativeModules + [IO.Path]::PathSeparator + $env:PSModulePath
$taskSkillRoot = Split-Path -Parent $PSScriptRoot
$env:SBE_SKILL_ROOT = $taskSkillRoot
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$taskConfigPath = Join-Path $taskSkillRoot '.runtime\runtime.json'
$taskCandidates = New-Object System.Collections.Generic.List[string]
if (Test-Path -LiteralPath $taskConfigPath) {
    try {
        $taskRecord = Get-Content -LiteralPath $taskConfigPath -Encoding UTF8 -Raw | ConvertFrom-Json
        if ($taskRecord.selected.python) { $taskCandidates.Add($taskRecord.selected.python) }
        if ($taskRecord.versions.python) { $taskCandidates.Add($taskRecord.versions.python) }
        foreach ($taskRegistered in @($taskRecord.runtimes)) {
            if ($taskRegistered.python) { $taskCandidates.Add($taskRegistered.python) }
        }
    } catch { Write-Verbose 'Runtime record unreadable; discovering installed Python.' }
}
if ($env:SBE_PORTABLE_ONLY -eq '1') { $taskCandidates.Clear() }
if ($env:SBE_PYTHON -and $env:SBE_PORTABLE_ONLY -ne '1') { $taskCandidates.Add($env:SBE_PYTHON) }
foreach ($taskPattern in @(
    (Join-Path $taskSkillRoot '.runtime\python*\python.exe'),
    (Join-Path $env:USERPROFILE '.cache\codex-runtimes\*\dependencies\python\python.exe'),
    (Join-Path $env:USERPROFILE '.workbuddy\binaries\python\versions\*\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python*\python.exe')
)) {
    foreach ($taskItem in @(Get-ChildItem -Path $taskPattern -File -ErrorAction SilentlyContinue)) {
        if ($env:SBE_PORTABLE_ONLY -eq '1' -and -not $taskItem.FullName.StartsWith($taskSkillRoot + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) { continue }
        $taskCandidates.Add($taskItem.FullName)
    }
}
foreach ($taskName in @('python','python3')) {
    $taskCommand = Get-Command $taskName -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($taskCommand -and $env:SBE_PORTABLE_ONLY -ne '1') { $taskCandidates.Add($taskCommand.Source) }
}
$taskPython = $null
$taskPython312 = $null
foreach ($taskCandidate in ($taskCandidates | Select-Object -Unique)) {
    if (-not (Test-Path -LiteralPath $taskCandidate -PathType Leaf)) { continue }
    # Avoid triggering the Microsoft Store alias when Python is absent.
    if ($taskCandidate -like '*\Microsoft\WindowsApps\*') { continue }
    try {
        $taskVersion = & $taskCandidate -B -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and "$taskVersion" -match '^3\.(\d+)$' -and [int]$Matches[1] -ge 10) {
            if (-not $taskPython) { $taskPython = $taskCandidate }
            if ("$taskVersion" -eq '3.12' -and -not $taskPython312) { $taskPython312 = $taskCandidate }
            if ($Action -ne 'init') { break }
        }
    } catch { continue }
}
$taskBootstrap = Join-Path $PSScriptRoot 'bootstrap.py'
if ($Action -eq 'init' -and $taskPython) {
    # A working 3.13 runtime is reusable too. Never download Python 3.12 when
    # another complete runtime already exists; the resolver checks all records.
    $taskSavedPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $taskProbe = & $taskPython -B $taskBootstrap check 2>&1
        $taskCheckCode = $LASTEXITCODE
    } finally { $ErrorActionPreference = $taskSavedPreference }
    if ($taskCheckCode -eq 0) {
        & $taskPython -B $taskBootstrap ensure
        exit $LASTEXITCODE
    }
}
if ($Action -eq 'init' -and -not $taskPython312) {
    if (-not [Environment]::Is64BitOperatingSystem -or $env:PROCESSOR_ARCHITECTURE -eq 'ARM64') {
        throw 'First setup supports Windows x64. Register a compatible existing runtime on other platforms.'
    }
    $taskRuntime = Join-Path $taskSkillRoot '.runtime'
    [IO.Directory]::CreateDirectory($taskRuntime) | Out-Null
    $taskLock = Join-Path $taskRuntime 'python-install.lock'
    $taskHandle = $null
    try {
        $taskHandle = [IO.File]::Open($taskLock,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    } catch { throw 'Another coordinator is provisioning Python; wait instead of starting another installer.' }
    try {
        $taskDestination = Join-Path $taskRuntime 'python312'
        if (Test-Path -LiteralPath $taskDestination) {
            throw 'An incomplete portable Python directory already exists and was preserved. Diagnose it; do not download repeatedly.'
        }
        $taskZip = Join-Path $taskRuntime 'python-3.12.10-embed-amd64.zip'
        if (-not (Test-Path -LiteralPath $taskZip)) {
            Write-Host 'First setup: downloading portable Python 3.12 (about 11 MB) from Tsinghua.'
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $taskUrl = 'https://mirrors.tuna.tsinghua.edu.cn/python/3.12.10/python-3.12.10-embed-amd64.zip'
            $taskPartial = "$taskZip.partial"
            Invoke-WebRequest -Uri $taskUrl -OutFile $taskPartial -UseBasicParsing -TimeoutSec 120
            Move-Item -LiteralPath $taskPartial -Destination $taskZip
        }
        Expand-Archive -LiteralPath $taskZip -DestinationPath $taskDestination
        $taskPython312 = Join-Path $taskDestination 'python.exe'
        if ((Get-AuthenticodeSignature -LiteralPath $taskPython312).Status -ne 'Valid') {
            throw 'Portable Python executable signature validation failed. Files preserved; no fallback download.'
        }
        $taskPth = Join-Path $taskDestination 'python312._pth'
        $taskText = [IO.File]::ReadAllText($taskPth)
        $taskText = $taskText.Replace('#import site','import site')
        [IO.File]::WriteAllText($taskPth,$taskText,(New-Object System.Text.UTF8Encoding($false)))
        $taskPython = $taskPython312
    } finally {
        if ($taskHandle) { $taskHandle.Dispose(); [IO.File]::Delete($taskLock) }
    }
}
if (-not $taskPython) {
    throw 'No Python found. Run this launch.ps1 with init once; check/ensure/exec never download or install anything.'
}
if ($Action -eq 'init') {
    if ($taskPython312) { $taskPython = $taskPython312 }
    & $taskPython -B $taskBootstrap install @ToolArguments
} elseif ($Action -eq 'exec') {
    & $taskPython -B $taskBootstrap exec @ToolArguments
} else {
    & $taskPython -B $taskBootstrap $Action @ToolArguments
}
exit $LASTEXITCODE
