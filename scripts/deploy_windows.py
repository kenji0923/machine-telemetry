#!/usr/bin/env python3
"""Deploy the verified Windows collector through the user's SSH configuration."""
import argparse
from pathlib import Path
import subprocess
import zipfile
from windows_remote import run


def require(result):
    if result.stdout:
        print(result.stdout, end='', flush=True)
    if result.returncode:
        raise RuntimeError(result.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host', choices=['gen0', 'gen1', 'micro0', 'micro1'])
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    package = root / 'deployment' / 'windows-source.zip'
    with zipfile.ZipFile(package, 'w') as output:
        for name in ['scripts/Install-Windows.ps1', 'config/telegraf-windows.conf.in',
                     'deployment/telegraf-release.json']:
            output.write(root / name, name)
    expected = 'LaserLab' + args.host.capitalize()
    remote = 'C:/ProgramData/MachineTelemetry'
    require(run(args.host, f"""$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
if ($env:COMPUTERNAME -ine '{expected}') {{ throw 'Unexpected target host' }}
New-Item -ItemType Directory -Force -Path '{remote}' | Out-Null
Write-Output "Verified $env:COMPUTERNAME"
"""))
    subprocess.run(['scp', '-q', '-o', 'BatchMode=yes', str(package),
                    str(args.archive), f'{args.host}:{remote}/'], check=True, timeout=180)
    prepare = '-PrepareOnly' if args.prepare_only else ''
    require(run(args.host, f"""$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
Expand-Archive -Force -LiteralPath '{remote}/windows-source.zip' -DestinationPath '{remote}/source'
& '{remote}/source/scripts/Install-Windows.ps1' -MachineName '{args.host}' -ExpectedHostname '{expected}' -ArchivePath '{remote}/{args.archive.name}' {prepare}
""", timeout=180))


if __name__ == '__main__':
    main()
