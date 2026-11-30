"""永続outboxを別プロセスで実行する。Streamlitのセッションに依存しない。"""
import argparse
import json
import sys
import time

from correction_jobs import CorrectionJobs, worker_fence
from performance_metrics import Span
from value_store import ValueStore


# 確保した本人の現在版を処理し期限切れワーカーの書込を防止する関数
def run_one(jobs=None, *, sync_fn=None, common_fn=None):
    from pinecone_client import rag_backend
    if rag_backend() != 'pgvector':
        raise ValueError('後続処理ワーカーにはpgvectorが必要です。')
    jobs = jobs or CorrectionJobs()
    job = jobs.claim()
    if not job:
        return {'processed': False, 'success': True}
    token = worker_fence.set(lambda conn: jobs.fence(conn, job))
    success = False
    try:
        with Span('deferred.' + job['kind']) as span:
            try:
                with jobs.database.transaction():
                    pass  # 外部APIを呼ぶ前にも実行権限を確認する。
                store = ValueStore(jobs.database)
                if job['kind'] == 'rag_sync':
                    report = sync_fn(job['user_id'], store) if sync_fn else store.sync(job['user_id'])
                    if report['failed']:
                        raise RuntimeError('検索同期が未完了です。')
                else:
                    from value_learning import generate_common_candidates
                    if common_fn:
                        common_fn(job['user_id'], store)
                    else:
                        generate_common_candidates(job['user_id'], store=store)
                success = True
            except Exception:
                span.status = 'failure'
    finally:
        worker_fence.reset(token)
    finished = jobs.finish(job, success)
    return {'processed': True, 'success': bool(success and finished)}


# 原文やIDを出さず単発または明示的な常駐モードで処理する関数
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', action='store_true', help='別サービスとして継続実行する')
    parser.add_argument('--max-jobs', type=int, default=1, help='単発モードで処理する最大件数')
    parser.add_argument('--poll-seconds', type=float, default=5.)
    parser.add_argument('--max-seconds', type=float, default=90., help='新しいジョブを確保する時間の上限。実行中ジョブは中断しない')
    args = parser.parse_args(argv)
    if not 1 <= args.max_jobs <= 1000 or not 1 <= args.poll_seconds <= 60 or not 1 <= args.max_seconds <= 3600:
        parser.error('実行件数またはポーリング間隔が範囲外です。')
    started = time.perf_counter()
    processed = failed = 0
    try:
        while args.serve or (processed < args.max_jobs and time.perf_counter()-started < args.max_seconds):
            result = run_one()
            if result['processed']:
                processed += 1
                failed += not result['success']
            elif not args.serve:
                break
            else:
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        pass
    except Exception:
        failed += 1
    print(json.dumps({'processed': processed, 'failed': failed, 'elapsed_seconds': round(time.perf_counter()-started, 3)}))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
