"""Read incident-window process samples and relevant syslog lines on Linux0."""
import collections
import datetime
import glob
import os
import re
import json
from pathlib import Path

tz = datetime.timezone(datetime.timedelta(hours=-5))
start = int(datetime.datetime(2026, 11, 25, 19, tzinfo=tz).timestamp())
stop = start + 22 * 60
samples = collections.defaultdict(dict)
previous = {}
for path in sorted(glob.glob('/var/lib/machine-telemetry-process-history/samples*.influx'), key=os.path.getmtime):
    if os.stat(path).st_mtime < start:
        continue
    with open(path, 'rb') as f:
        for line in f:
            if not line.startswith(b'proc_history,'):
                continue
            try:
                tags, fields, stamp = line.rstrip().rsplit(b' ', 2)
                t = int(stamp) // 10**9
                if not start <= t < stop:
                    continue
                labels = dict(re.findall(rb'(?:^|,)(\w+)=((?:\\.|[^,])+)', tags))
                key = labels[b'instance']
                vals = dict(pair.split(b'=', 1) for pair in fields.split(b','))
                rss = int(vals[b'rss_bytes'].rstrip(b'i'))
                read = int(vals.get(b'read_bytes', b'0').rstrip(b'i'))
                old_t, old_read = previous.get(key, (t, read))
                rate = (read-old_read)/max(1,t-old_t)/2**20
                previous[key] = t,read
                name = '/'.join(labels[k].decode(errors='replace') for k in (b'user', b'name', b'pid'))
                group = samples[t//60]
                a,b = group.get(name,(0,0))
                group[name] = max(a,round(rss/2**30,2)), max(b,round(rate,1))
            except (KeyError,ValueError):
                continue
events = []
with open('/var/log/messages','rb') as f:
    f.seek(max(0,os.fstat(f.fileno()).st_size-128*1024**2))
    for line in f:
        if re.match(rb'2026-11-25T19:(?:0\d|1\d|2[01]):',line) and re.search(rb'oom.kill|killed process|invoked oom|earlyoom.*(?:kill|sending)|out of memory|panic|lockup|I/O error|nvme.*timeout|blocked for more than',line,re.I):
            events.append(line.decode(errors='replace').strip()[:500])
report = {datetime.datetime.fromtimestamp(m*60,tz).strftime('%H:%M'): {
    k: sorted(((n,v[i]) for n,v in group.items()),key=lambda x:-x[1])[:6]
    for i,k in enumerate(['rss_GiB','read_MiB_s'])} for m,group in sorted(samples.items())}
out = Path(__file__).resolve().parents[1]/'deployment/nov25-freeze.json'
out.write_text(json.dumps({'processes':report,'events':events[-80:]}, indent=2))
print(out)
