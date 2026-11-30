"""原文・ID・例外本文を収集しない、処理階層ごとの時間とSDK呼出計測。"""
import json
import logging
import math
import os
import time
import uuid
from contextvars import ContextVar
from functools import wraps

_current = ContextVar('performance_span', default=None)
_logger = logging.getLogger('news_revision.performance')
if not _logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter('%(message)s'))
    _logger.addHandler(_handler)
_logger.setLevel(logging.INFO)
_logger.propagate = False
_TIMINGS = ('queue_seconds', 'prompt_seconds', 'inference_seconds', 'server_total_seconds')


# 固定形式の数値ログだけを出しログ障害を本来の処理へ伝播させない関数
def emit(event):
    try:
        if os.environ.get('PERFORMANCE_LOG_ENABLED', '1') != '0':
            _logger.info(json.dumps(event, ensure_ascii=True, allow_nan=False))
    except Exception:
        pass


class Span:
    # 引数や戻り値を保持せず計測専用の識別子と集計値を用意する関数
    def __init__(self, operation, api=None, *, action=False):
        self.operation = operation
        self.api = api
        self.is_action = action
        self.api_counts = {api: 1} if api else {}
        self.api_seconds = 0.0
        self.child_seconds = 0.0
        self.failed_children = 0
        self.status = 'success'
        self.provider_timings = {key: None for key in _TIMINGS}
        self.db_connection_counts = {'new': 0, 'pooled': 0, 'context': 0}

    # ContextVarで同一操作内の親子だけを関連付けて時計を開始する関数
    def __enter__(self):
        self.parent = _current.get()
        self.trace_id = self.parent.trace_id if self.parent else uuid.uuid4().hex
        self.span_id = uuid.uuid4().hex
        self.action_id = self.span_id if self.is_action else (self.parent.action_id if self.parent else None)
        self.action_name = self.operation if self.is_action else (self.parent.action_name if self.parent else None)
        self.token = _current.set(self)
        self.started = time.perf_counter()
        return self

    # プロバイダーが返した有限の秒数だけを採用する関数
    def record_timings(self, **values):
        for key in _TIMINGS:
            value = values.get(key)
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                self.provider_timings[key] = float(value)

    # 物理接続の初回利用・再取得・同じ操作内再利用を区別する関数
    def record_db_acquisition(self, source):
        if source not in self.db_connection_counts:
            raise ValueError('未対応の接続計測区分です。')
        self.db_connection_counts[source] += 1

    # 例外や戻り値を変えず内訳と親への累積値を確定する関数
    def __exit__(self, kind, value, traceback):
        elapsed = max(0., time.perf_counter() - self.started)
        if kind is not None:
            if kind.__name__ == 'RerunException' and kind.__module__.startswith('streamlit.'):
                pass  # 通常の画面遷移を失敗にしない。
            else:
                self.status = 'failure' if issubclass(kind, Exception) else 'interrupted'
        if self.api:
            self.api_seconds += elapsed
        _current.reset(self.token)
        if self.parent:
            self.parent.child_seconds += elapsed
            self.parent.api_seconds += self.api_seconds
            self.parent.failed_children += self.failed_children + (self.status == 'failure')
            for name, count in self.api_counts.items():
                self.parent.api_counts[name] = self.parent.api_counts.get(name, 0) + count
            for name, count in self.db_connection_counts.items():
                self.parent.db_connection_counts[name] += count
        event = {'event': 'performance', 'version': 1, 'operation': self.operation,
                 'trace_id': self.trace_id, 'span_id': self.span_id,
                 'parent_span_id': self.parent.span_id if self.parent else None,
                 'kind': 'action' if self.is_action else ('api' if self.api else 'process'),
                 'action_id': self.action_id, 'action_name': self.action_name,
                 'elapsed_seconds': round(elapsed, 6),
                 'exclusive_seconds': round(max(0., elapsed - self.child_seconds), 6),
                 'status': self.status, 'api_call_count': sum(self.api_counts.values()),
                 'api_counts': self.api_counts, 'api_elapsed_seconds': round(self.api_seconds, 6),
                 'failed_descendants': self.failed_children, **self.provider_timings}
        event['db_connection_counts'] = dict(self.db_connection_counts)
        emit(event)
        return False


# 既存の操作ブロックに操作単位の合計待ち時間を追加する関数
def user_action(operation):
    return Span(operation, action=True)


# 固定処理名で関数を包み署名・戻り値・例外・実行回数を維持する関数
def timed(operation, *, failed_key=None, action=False):
    # 関数に計測用の境界だけを追加する関数
    def decorate(function):
        @wraps(function)
        # 入力と結果をログへ渡さず成功か失敗だけを記録する関数
        def wrapped(*args, **kwargs):
            with Span(operation, action=action) as span:
                result = function(*args, **kwargs)
                if failed_key and isinstance(result, dict) and result.get(failed_key):
                    span.status = 'failure'
                return result
        return wrapped
    return decorate


# UIで捕捉した失敗を最も内側の操作へ通知する関数
def mark_action_failed():
    span = _current.get()
    while span is not None:
        if span.is_action:
            span.status = 'failure'
            return
        span = span.parent
