#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')]
    [string]$MachineName,
    [string]$RelayUrl = 'http://192.168.1.5:8080/telegraf',
    [string]$ArchivePath,
    [string]$ExpectedHostname,
    [switch]$PrepareOnly
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($ExpectedHostname -and $env:COMPUTERNAME -ine $ExpectedHostname) {
    throw "Host mismatch: expected $ExpectedHostname, found $env:COMPUTERNAME"
}
$source = Split-Path $PSScriptRoot -Parent
$release = Get-Content (Join-Path $source 'deployment\telegraf-release.json') -Raw | ConvertFrom-Json
$root = 'C:\Program Files\MachineTelemetry'
$data = 'C:\ProgramData\MachineTelemetry'
$config = Join-Path $root 'telegraf.conf'
$exe = Join-Path $root 'telegraf.exe'
$serviceName = 'telegraf'
$existing = Get-CimInstance Win32_Service -Filter "Name='$serviceName'"
if ($existing -and $existing.PathName -notlike "*$root*") {
    throw "An unmanaged Telegraf service already exists: $($existing.PathName)"
}
$uri = [Uri]$RelayUrl
if ($uri.Scheme -notin @('http','https') -or $RelayUrl -match '["\r\n]') {
    throw 'RelayUrl must be an HTTP(S) URL without quotes or line breaks.'
}
New-Item -ItemType Directory -Force -Path $root,$data | Out-Null
if (-not $ArchivePath) {
    $ArchivePath = Join-Path $data "telegraf-$($release.version).zip"
    Invoke-WebRequest -UseBasicParsing -Uri $release.url -OutFile $ArchivePath
}
if ((Get-FileHash -Algorithm SHA256 $ArchivePath).Hash -ine $release.sha256) {
    throw 'Telegraf archive SHA-256 verification failed.'
}
$stage = Join-Path $data ('stage-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage | Out-Null
Expand-Archive -LiteralPath $ArchivePath -DestinationPath $stage
$binary = @(Get-ChildItem $stage -Recurse -Filter telegraf.exe)
if ($binary.Count -ne 1) { throw 'Expected one Telegraf executable in the archive.' }
$template = Get-Content (Join-Path $source 'config\telegraf-windows.conf.in') -Raw
$content = $template.Replace('@MACHINE_NAME@',$MachineName).Replace('@RELAY_URL@',$RelayUrl)
$candidate = Join-Path $stage 'telegraf.conf'
[IO.File]::WriteAllText($candidate, $content, (New-Object Text.UTF8Encoding $false))
$testOutput = Join-Path $data 'last-test.lp'
$testErrors = Join-Path $data 'last-test.stderr.log'
$test = Start-Process -FilePath $binary[0].FullName -ArgumentList @('--config',('"'+$candidate+'"'),'--test') -Wait -PassThru -NoNewWindow -RedirectStandardOutput $testOutput -RedirectStandardError $testErrors
if ($test.ExitCode -ne 0) { throw "Telegraf test failed; see $testErrors and $data\telegraf.log" }
$metrics = Get-Content $testOutput | ForEach-Object { $_ -replace '^> ', '' }
foreach ($measurement in @('cpu','mem','disk','diskio','net','system','swap','win_system')) {
    if (-not ($metrics -match "^$measurement[, ]")) { throw "Missing measurement in test: $measurement" }
}
if ($PrepareOnly) {
    Write-Output "Validated $MachineName on $env:COMPUTERNAME; stage=$stage"
    exit 0
}
$backup = Join-Path $data ('backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
New-Item -ItemType Directory -Path $backup | Out-Null
if (Test-Path $config) { Copy-Item $config $backup }
if (Test-Path $exe) { Copy-Item $exe $backup }
$wasRunning = $existing -and $existing.State -eq 'Running'
try {
    if ($existing) { Stop-Service $serviceName }
    Copy-Item $binary[0].FullName $exe -Force
    Copy-Item $candidate $config -Force
    if (-not $existing) {
        & $exe --config $config service install --auto-restart --restart-delay 30s
        if ($LASTEXITCODE -ne 0) { throw 'Telegraf service installation failed.' }
    }
    Set-Service $serviceName -StartupType Automatic
    Start-Service $serviceName
    (Get-Service $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(20))
} catch {
    Stop-Service $serviceName -ErrorAction SilentlyContinue
    if (Test-Path (Join-Path $backup 'telegraf.exe')) { Copy-Item (Join-Path $backup 'telegraf.exe') $exe -Force }
    if (Test-Path (Join-Path $backup 'telegraf.conf')) { Copy-Item (Join-Path $backup 'telegraf.conf') $config -Force }
    if ($wasRunning) { Start-Service $serviceName }
    throw
}
Remove-Item -LiteralPath $stage -Recurse -Force
[pscustomobject]@{HostName=$env:COMPUTERNAME;MachineName=$MachineName;Service=(Get-Service $serviceName).Status.ToString();Config=$config;Backup=$backup;Version=$release.version} | ConvertTo-Json -Compress
