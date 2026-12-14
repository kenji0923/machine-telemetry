$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$config = 'C:\Program Files\MachineTelemetry\telegraf.conf'
$exe = 'C:\Program Files\MachineTelemetry\telegraf.exe'
$data = 'C:\ProgramData\MachineTelemetry'
$old = [IO.File]::ReadAllText($config)
$new = $old.Replace('fielddrop =', 'fieldexclude =')
if ($new -ne $old) {
    $candidate = Join-Path $data 'filter-update.conf'
    [IO.File]::WriteAllText($candidate, $new, (New-Object Text.UTF8Encoding $false))
    $output = Join-Path $data 'filter-update-test.lp'
    $errors = Join-Path $data 'filter-update-test.stderr.log'
    $test = Start-Process -FilePath $exe -ArgumentList @('--config',('"'+$candidate+'"'),'--input-filter','system','--test') -Wait -PassThru -NoNewWindow -RedirectStandardOutput $output -RedirectStandardError $errors
    if ($test.ExitCode -ne 0) { throw 'Updated system input failed validation' }
    $lines = Get-Content $output -Raw
    if ($lines -notmatch 'uptime=' -or $lines -match 'load1=|load5=|load15=') {
        throw 'Unexpected system fields after update'
    }
    $backup = Join-Path $data ('config-before-filter-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.conf')
    Copy-Item $config $backup
    try {
        Copy-Item $candidate $config -Force
        Restart-Service telegraf
        (Get-Service telegraf).WaitForStatus('Running', [TimeSpan]::FromSeconds(20))
    } catch {
        Copy-Item $backup $config -Force
        Restart-Service telegraf
        throw
    }
    $template = Join-Path $data 'source\config\telegraf-windows.conf.in'
    if (Test-Path $template) {
        $text = [IO.File]::ReadAllText($template).Replace('fielddrop =','fieldexclude =')
        [IO.File]::WriteAllText($template, $text, (New-Object Text.UTF8Encoding $false))
    }
}
Write-Output "$env:COMPUTERNAME`: fieldexclude configured; $((Get-Service telegraf).Status)"
