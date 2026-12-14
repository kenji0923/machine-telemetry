#!/usr/bin/env python3
"""Translate the existing Computer dashboard and add the new common metrics."""
import copy
import json
from pathlib import Path
import re
from build_dashboard import build

ROOT = Path(__file__).resolve().parents[1]
TRANSLATIONS = {
    'Telegrafのマシン別リソース監視。中央処理装置（CPU）の全体使用率、メモリ・スワップの容量と使用率、ディスクの容量と使用率を一覧と時間推移で表示。マシン名hostとマウント先の選択に対応。':
        'Linux and Windows machine resource monitoring with Telegraf. Compare CPU, memory, swap / page file, disk capacity, disk I/O, network traffic and uptime. Filter by machine and mount point.',
    '**マシンを選択 → 使用率を比較 → 推移と容量を確認**　｜　30秒ごとに更新　｜　目安：80%以上は黄、90%以上は赤\n\n現在、Telegrafのマシン名 `host` が未設定のデータは **マシン名未設定** と表示します。マシン追加時は収集設定で各マシン固有の `host` を付けると、選択欄と一覧に自動で追加されます。':
        '**Select machines → compare usage → inspect trends and capacity** | Refresh: 30 seconds | Yellow: ≥80%; red: ≥90%\n\nLinux and Windows report every 10 seconds. Machines appear automatically under their configured names. Historical data without a machine name is shown as **Unnamed machine**. A report age above 60 seconds is stale; missing data does not mean a machine is healthy.',
    '選択期間の終了時点の最新値。中央処理装置（CPU）は全コアをまとめた cpu-total の 100 − idle。メモリは (総容量 − 利用可能容量) / 総容量。ディスクは選択したマウント先の最大使用率。更新からの経過時間はCPUの最終サンプルで判定します。':
        'Latest values at the end of the selected time range. CPU usage is 100 minus idle across all cores (cpu-total). Memory usage is (total minus available) / total. Disk usage is the maximum across selected mount points. Report age uses the last CPU sample.',
    '全コア合計（cpu-total）の非アイドル率。マシンごとに1系列。':
        'Non-idle percentage across all CPU cores (cpu-total). One series per machine.',
    '(総容量 − 利用可能容量) / 総容量 × 100。': '(Total − available) / total × 100.',
    'Telegrafのswap_used_percent。':
        'Telegraf swap_used_percent: Linux swap or Windows page file usage. OS accounting differs.',
    'マシンごとの実容量。メモリ使用量は総容量から利用可能容量を引いた値。スワップ総容量が0の場合は未構成と表示します。':
        'Capacity per machine. Memory used is total minus available. A zero swap / page file capacity is shown as Not configured.',
    'マシンとマウント先ごとに表示し、使用率の高い順に並べます。ネットワーク共有も含みます。tmpfs・疑似ファイルシステム・容量が仮想値になるfuse.rcloneは除外。Telegrafのdisk_used_percentを表示するため、予約領域がある場合は使用量/総容量と一致しないことがあります。':
        'Capacity by machine and mount point, sorted by highest usage. Includes network shares visible to the collector. Excludes temporary and pseudo filesystems and fuse.rclone virtual capacity. Reserved space can make disk_used_percent differ from used / total.',
    'マシン名とマウント先で区別。上部の選択欄で絞り込めます。':
        'One series per machine and mount point. Use the selectors above to filter.',
    '中央処理装置（CPU）全体使用率': 'CPU usage',
    'メモリ・スワップ 容量一覧': 'Memory and swap / page file capacity',
    'ディスク 容量・使用率一覧': 'Disk capacity and usage',
    'ディスク 使用率の推移': 'Disk usage over time',
    'マシン別 使用率一覧': 'Resource usage by machine',
    'スワップ 使用率': 'Swap / page file usage',
    'メモリ 使用率': 'Memory usage',
    '表示の見方': 'How to read this dashboard',
    'マシン名未設定': 'Unnamed machine',
    'ディスク最大使用率': 'Highest disk usage',
    'スワップ使用率': 'Swap / page file usage',
    'スワップ使用量': 'Swap / page file used',
    'スワップ空き容量': 'Swap / page file free',
    'スワップ総容量': 'Swap / page file total',
    'メモリ使用率': 'Memory usage',
    'メモリ使用量': 'Memory used',
    'メモリ利用可能': 'Memory available',
    'メモリ総容量': 'Memory total',
    'CPU使用率': 'CPU usage',
    'データなし': 'No data',
    '更新から': 'Report age',
    'マウント先': 'Mount point',
    'デバイス': 'Device',
    'マシン': 'Machine',
    'モード': 'Mode',
    '未構成': 'Not configured',
    '使用率': 'Usage',
    '使用量': 'Used',
    '空き容量': 'Free',
    '総容量': 'Total',
    '種類': 'Filesystem',
}


def translate(value):
    if isinstance(value, str):
        for old in sorted(TRANSLATIONS, key=len, reverse=True):
            value = value.replace(old, TRANSLATIONS[old])
        return value
    if isinstance(value, list):
        return [translate(v) for v in value]
    if isinstance(value, dict):
        return {translate(k): translate(v) for k, v in value.items()}
    return value


def main():
    original = json.loads((ROOT / 'deployment/grafana-export/dashboard-kslhk2w.json').read_text())
    dashboard = translate(original)
    # Keep the existing UID, panel IDs, selectors, threshold settings and layout.
    extras = ['Last report age', 'Uptime', 'Disk read throughput', 'Disk write throughput',
              'Network receive throughput', 'Network transmit throughput', 'Processes']
    portable = {p['title']: p for p in build()['panels']}
    datasource = {'type': 'prometheus', 'uid': 'dfdmpri8s8miob'}
    for i, name in enumerate(extras):
        if any(p['title'] == name for p in dashboard['panels']):
            continue
        p = copy.deepcopy(portable[name])
        p['id'] = max(existing['id'] for existing in dashboard['panels']) + 1
        if i < 2:
            p['gridPos'] = {'x': i * 12, 'y': 41, 'w': 12, 'h': 5}
        else:
            j = i - 2
            p['gridPos'] = {'x': j % 2 * 12, 'y': 46 + j // 2 * 8, 'w': 12, 'h': 8}
        p['datasource'] = datasource
        for t in p['targets']:
            t['datasource'] = datasource
            t['expr'] = t['expr'].replace('${machine:regex}', '${host:regex}')
            t['expr'] = t['expr'].replace('host!=""', 'host!="",db="telegraf"')
        dashboard['panels'].append(p)
    # The same translated field names must appear in queries, transformations and overrides.
    text = json.dumps(dashboard, ensure_ascii=False, indent=2)
    assert not re.search(r'[\u3040-\u30ff\u3400-\u9fff]', text), 'Untranslated Japanese remains'
    assert dashboard['uid'] == original['uid']
    assert dashboard['version'] == original['version']
    output = ROOT / 'dashboards/computer-english.json'
    output.write_text(text + '\n')
    print(f'{output}: {len(dashboard["panels"])} panels, source version {dashboard["version"]}')


if __name__ == '__main__':
    main()
