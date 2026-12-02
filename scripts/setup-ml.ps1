[CmdletBinding()]
param(
    [string]$Python,
    [switch]$Check,
    [switch]$RepairKernel
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$bootstrapPath = Join-Path $PSScriptRoot 'setup_environment.py'
$candidates = New-Object 'System.Collections.Generic.List[object]'
$seenCandidates = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)

function Add-PythonCandidate([string]$FilePath, [string[]]$Arguments = @()) {
    if (-not $FilePath) { return }
    $candidateKey = $FilePath + '|' + ($Arguments -join '|')
    if ($seenCandidates.Add($candidateKey)) {
        $candidates.Add([pscustomobject]@{ FilePath = $FilePath; Arguments = $Arguments })
    }
}

if ($Python) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw "Python executable not found: $Python"
    }
    Add-PythonCandidate ([IO.Path]::GetFullPath($Python))
} else {
    # Probe the local environment first, then invoke its base Python outside .venv.
    # This lets the bootstrap safely rename an invalid/copied .venv on Windows.
    Add-PythonCandidate (Join-Path $projectRoot '.venv\Scripts\python.exe')
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        Add-PythonCandidate $launcher.Source @('-3.13')
        Add-PythonCandidate $launcher.Source @('-3.12')
    }
    foreach ($commandName in @('python.exe', 'python3.exe')) {
        $command = Get-Command $commandName -ErrorAction SilentlyContinue
        if ($command -and $command.Source -notmatch '\\Microsoft\\WindowsApps\\python3?\.exe$') {
            Add-PythonCandidate $command.Source
        }
    }
    # Python can be installed without adding python.exe or py.exe to PATH.
    foreach ($registryRoot in @(
        'HKCU:\Software\Python\PythonCore',
        'HKLM:\Software\Python\PythonCore',
        'HKLM:\Software\WOW6432Node\Python\PythonCore'
    )) {
        if (-not (Test-Path -LiteralPath $registryRoot)) { continue }
        $versions = Get-ChildItem -LiteralPath $registryRoot -ErrorAction SilentlyContinue |
            Where-Object { $_.PSChildName -match '^3\.(12|13)(\D|$)' } |
            Sort-Object PSChildName -Descending
        foreach ($version in $versions) {
            $installKey = Join-Path $version.PSPath 'InstallPath'
            if (-not (Test-Path -LiteralPath $installKey)) { continue }
            $install = Get-Item -LiteralPath $installKey
            $executable = $install.GetValue('ExecutablePath')
            if ($executable) { Add-PythonCandidate $executable }
            $installDirectory = $install.GetValue('')
            if ($installDirectory) { Add-PythonCandidate (Join-Path $installDirectory 'python.exe') }
        }
    }
    foreach ($versionTag in @('313', '312')) {
        if ($env:LOCALAPPDATA) {
            Add-PythonCandidate (Join-Path $env:LOCALAPPDATA "Programs\Python\Python$versionTag\python.exe")
        }
        if ($env:ProgramFiles) {
            Add-PythonCandidate (Join-Path $env:ProgramFiles "Python$versionTag\python.exe")
        }
    }
    if ($env:LOCALAPPDATA) {
        foreach ($versionTag in @('3.13', '3.12')) {
            Add-PythonCandidate (Join-Path $env:LOCALAPPDATA "Python\pythoncore-$versionTag-64\python.exe")
        }
    }
}

$probeCode = "import json,platform,struct,sys; print(json.dumps({'version':list(sys.version_info[:2]),'bits':struct.calcsize('P')*8,'machine':platform.machine(),'implementation':platform.python_implementation(),'base_executable':getattr(sys,'_base_executable',sys.executable)}))"
$selectedPython = $null
foreach ($candidate in $candidates) {
    if (-not (Test-Path -LiteralPath $candidate.FilePath -PathType Leaf)) { continue }
    try {
        $candidateArguments = @($candidate.Arguments)
        $probeOutput = & $candidate.FilePath @candidateArguments -I -c $probeCode 2>$null
        if ($LASTEXITCODE -ne 0) { continue }
        $info = ($probeOutput -join "`n") | ConvertFrom-Json
        if ($info.implementation -ne 'CPython' -or $info.bits -ne 64) { continue }
        if ($info.machine -notin @('AMD64', 'x86_64')) { continue }
        if ($info.version[0] -ne 3 -or $info.version[1] -notin @(12, 13)) { continue }
        if (-not (Test-Path -LiteralPath $info.base_executable -PathType Leaf)) { continue }
        $selectedPython = [string]$info.base_executable
        break
    } catch {
        # A copied environment, Store alias, or missing installation is not usable.
        continue
    }
}

if (-not $selectedPython) {
    throw 'No compatible Python found. Install CPython 3.13 64-bit (or 3.12 64-bit), then run setup-env.bat. You can also pass -Python "C:\path\to\python.exe".'
}

$bootstrapArguments = @()
if ($Check) { $bootstrapArguments += '--check' }
if ($RepairKernel) { $bootstrapArguments += '--repair-kernel' }
Write-Host "Using Python: $selectedPython"
& $selectedPython -X utf8 $bootstrapPath @bootstrapArguments
exit $LASTEXITCODE
