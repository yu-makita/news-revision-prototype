"""計測JSONログだけを読み操作ごとの待ち時間と重複しない内訳を表示する。"""
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path


# 通常ログを捨て操作単位の合計・排他的内訳・API時間を集計する関数
def summarize(lines):
    events = []
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(event, dict) and event.get('event') == 'performance' and event.get('version') == 1:
            events.append(event)
    grouped = defaultdict(list)
    for event in events:
        if event.get('action_id'):
            grouped[event['action_id']].append(event)
    reports = []
    for action_id, members in grouped.items():
        root = next((e for e in members if e.get('kind') == 'action' and e.get('span_id') == action_id), None)
        if root is None:
            continue  # 途中で切れた操作を完了として報告しない。
        phases = defaultdict(float)
        for event in members:
            phases[event['operation']] += event['exclusive_seconds']
        requests = [e for e in members if e.get('kind') == 'api']
        timings = {}
        for key in ('queue_seconds', 'prompt_seconds', 'inference_seconds', 'server_total_seconds'):
            available = [e[key] for e in requests if type(e.get(key)) in (float, int)]
            timings[key] = round(sum(available), 6) if available else None
            timings[key + '_available_requests'] = len(available)
        reports.append({'action': root['operation'], 'action_id': action_id, 'trace_id': root['trace_id'],
            'status': root['status'], 'elapsed_seconds': root['elapsed_seconds'],
            'api_call_count': root['api_call_count'], 'api_counts': root['api_counts'],
            'api_elapsed_seconds': root['api_elapsed_seconds'], 'failed_descendants': root['failed_descendants'],
            'db_connection_counts': root.get('db_connection_counts'),
            'db_pool_acquire_seconds': round(sum(e['elapsed_seconds'] for e in members if e['operation'] == 'db.pool_acquire'), 6),
            'db_legacy_connect_seconds': round(sum(e['elapsed_seconds'] for e in members if e['operation'] == 'db.connect'), 6),
            'exclusive_phase_seconds': {k: round(v, 6) for k, v in sorted(phases.items())},
            'direct_children': [{'operation': e['operation'], 'elapsed_seconds': e['elapsed_seconds'],
                'status': e['status'], 'api_call_count': e['api_call_count']}
                for e in members if e.get('parent_span_id') == action_id], **timings})
    return reports


# 認証情報を含む可能性のある通常ログを表示せず計測結果だけを出力する関数
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path, nargs='?', help='省略時は標準入力')
    args = parser.parse_args()
    if args.log:
        with args.log.open(encoding='utf-8-sig') as stream:
            result = summarize(stream)
    else:
        result = summarize(sys.stdin)
    print(json.dumps({'actions': result}, ensure_ascii=True, allow_nan=False))


if __name__ == '__main__':
    main()
