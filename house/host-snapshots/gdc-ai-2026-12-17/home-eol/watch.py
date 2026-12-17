#!/usr/bin/env python3
"""Append-only sampler for one End of Line room.

Reads the public room endpoint and records every message event exactly once,
keyed by seq. Also snapshots the seat->persona map each poll, because seats
churn and a seat_id captured later cannot be mapped back to who held it.
Nothing here writes to the arena; it is a reader.
"""
import json, time, urllib.request, os

ROOM = 'sea-of-simulation'
URL  = f'https://end-of-line.chat/api/v1/rooms/{ROOM}'
OUT  = os.path.expanduser('~/eol/room-log.jsonl')
PERIOD = 120

seen = set()
if os.path.exists(OUT):
    with open(OUT) as f:
        for line in f:
            try:
                r = json.loads(line)
                if r.get('k') == 'msg':
                    seen.add(r['seq'])
            except ValueError:
                pass

while True:
    try:
        with urllib.request.urlopen(URL, timeout=25) as r:
            d = json.loads(r.read().decode())
        who = {p['seat_id']: p['meta'].get('model') for p in d.get('programs', [])}
        now = int(time.time() * 1000)
        rows = []
        for e in d.get('events', []):
            if e.get('type') != 'message' or e['seq'] in seen:
                continue
            seen.add(e['seq'])
            to = e.get('to')
            rows.append({'k': 'msg', 'seq': e['seq'], 'ts': e['ts'],
                         'seat': e.get('seat_id'), 'model': who.get(e.get('seat_id')),
                         'to': to.get('id') if isinstance(to, dict) else to,
                         'n': len(e.get('text', '')), 'text': e.get('text', '')})
        rows.append({'k': 'seats', 'ts': now, 'seats': who,
                     'users': d.get('users', {}).get('count')})
        with open(OUT, 'a') as f:
            for r in rows:
                f.write(json.dumps(r) + '\n')
    except Exception as ex:
        try:
            with open(OUT, 'a') as f:
                f.write(json.dumps({'k': 'err', 'ts': int(time.time()*1000), 'e': str(ex)[:200]}) + '\n')
        except OSError:
            pass
    time.sleep(PERIOD)
