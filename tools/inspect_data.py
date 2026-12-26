"""Inspect JSON, JSONL or CSV structure without printing record values.

Output may still contain sensitive column/key names; review before sharing.
"""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

MAX_BYTES = 20 * 1024 * 1024
MAX_FIELDS = 1000

def value_type(value):
    if value is None: return 'null'
    if isinstance(value, bool): return 'boolean'
    if isinstance(value, int): return 'integer'
    if isinstance(value, float): return 'number'
    if isinstance(value, str): return 'string'
    if isinstance(value, list): return 'array'
    if isinstance(value, dict): return 'object'
    return 'other'

def summarize(records, blank_strings=False):
    stats = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError('Expected an array of objects or an object collection')
        for key, value in record.items():
            key = str(key)
            if key not in stats and len(stats) >= MAX_FIELDS:
                raise ValueError('Too many fields to inspect safely')
            field = stats.setdefault(key, {'present':0,'null':0,'blank':0,'types':Counter()})
            field['present'] += 1
            field['null'] += value is None
            field['blank'] += bool(blank_strings and isinstance(value,str) and not value.strip())
            field['types'][value_type(value)] += 1
    n = len(records)
    return {'records':n, 'fields':{key:{'present':v['present'],'missing':n-v['present'],'null':v['null'],
            'null_rate_among_present':v['null']/v['present'], 'blank_strings':v['blank'],
            'types':dict(v['types'])} for key,v in sorted(stats.items())}}

def inspect(path, format_name=None):
    path = Path(path)
    if path.stat().st_size > MAX_BYTES:
        raise ValueError('File exceeds 20 MiB inspection limit')
    kind = format_name or path.suffix.lower().lstrip('.')
    if kind == 'csv':
        with path.open(encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None or len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise ValueError('CSV header missing or duplicated')
            records = list(reader)
            if any(None in row for row in records): raise ValueError('CSV contains rows with extra columns')
        return {'format':'csv','collections':{'$':summarize(records, blank_strings=True)}}
    if kind in {'jsonl','ndjson'}:
        with path.open(encoding='utf-8-sig') as f:
            records = [json.loads(line) for line in f if line.strip()]
        return {'format':'jsonl','collections':{'$':summarize(records)}}
    if kind != 'json': raise ValueError('Choose json, jsonl, ndjson or csv')
    with path.open(encoding='utf-8-sig') as f: data = json.load(f)
    if not isinstance(data, (dict, list)):
        raise ValueError('JSON root must be an object or array')
    collections = {}
    def visit(path, records, depth):
        if len(collections) >= 100 or depth > 5:
            raise ValueError('JSON structure exceeds inspection limits')
        collections[path] = summarize(records)
        nested = {}
        for record in records:
            for key, value in record.items():
                if isinstance(value, list) and all(isinstance(item, dict) for item in value):
                    nested.setdefault(key, []).extend(value)
        for key, values in nested.items():
            visit(path + '.' + key, values, depth + 1)
    visit('$', data if isinstance(data, list) else [data], 0)
    return {'format':'json','collections':collections}

def main():
    parser=argparse.ArgumentParser(description='Inspect file structure without printing record values')
    parser.add_argument('path'); parser.add_argument('--format',choices=['json','jsonl','ndjson','csv'])
    args=parser.parse_args()
    try:
        print(json.dumps(inspect(args.path,args.format),indent=2,ensure_ascii=True))
    except (OSError,ValueError,csv.Error,json.JSONDecodeError) as exc:
        parser.exit(2, f'Inspection failed: {type(exc).__name__}\n')

if __name__ == '__main__': main()
