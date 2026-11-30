"""Pineconeから独立した固定Embedding設定。原ベクトルと異なる空間を混用しない。"""
from performance_metrics import Span, timed
import hashlib
import json
import math
import os
import re
import struct
import threading
import uuid
import time
from collections import OrderedDict
from functools import lru_cache
from rag_diagnostics import diagnostic_step


# RAG設定を秘密値を出力せずサーバー側ファイルから取得する関数
def setting(name, default=None):
    from runtime_settings import setting as read_setting
    return read_setting(name, default)


# JSONを原値を維持した照合用の安定表現へ変換する関数
def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


# ベクトルをfloat32として検証して原精度の値を返す関数
def validated_vector(values, dimension=None, require_nonzero=False):
    if not isinstance(values, (list, tuple)) or not values or (dimension is not None and len(values) != dimension):
        raise ValueError('ベクトル次元が不正です。')
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise ValueError('ベクトルに非数値または非有限値があります。')
    result = [struct.unpack('!f', struct.pack('!f', v))[0] for v in values]
    if any(not math.isfinite(v) for v in result) or (require_nonzero and not any(result)):
        raise ValueError('検索用ベクトルが不正です。')
    return result


# PineconeとPostgreSQLのfloat32成分をバイト単位で照合する関数
def vector_hash(values):
    return hashlib.sha256(vector_bytes(values)).hexdigest()


# signed zeroも含む元float32成分を可逆なバイト列として保存する関数
def vector_bytes(values):
    return b''.join(struct.pack('!f', v) for v in validated_vector(values))


# 固定モデル・リビジョン・prefix・正規化を持つ設定を生成する関数
def embedding_configuration():
    revision = setting('RAG_EMBEDDING_REVISION', '')
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('RAG_EMBEDDING_REVISIONにモデルの固定commit hashが必要です。')
    return {'provider': 'local_sentence_transformers', 'model': 'intfloat/multilingual-e5-large',
            'revision': revision, 'dimensions': 1024, 'query_prefix': 'query: ', 'document_prefix': 'passage: ',
            'normalize': True, 'distance': 'cosine', 'recipe': 'e5-sentence-transformers-v1'}


# 埋め込み設定だけから安定したモデル世代IDを生成する関数
def profile_id(configuration):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'news-revision-embedding:' + canonical(configuration)))


# 固定リビジョンのローカルモデルをプロセスごとにロードする関数
@lru_cache(maxsize=1)
# モデルをロードする関数
def _model(revision):
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer('intfloat/multilingual-e5-large', revision=revision,
        local_files_only=setting('RAG_EMBEDDING_LOCAL_ONLY', '1') != '0', trust_remote_code=False)


class LocalE5Embedder:
    # 設定を固定し複数セッションのモデル利用を直列化する関数
    def __init__(self, configuration=None):
        self.configuration = configuration or embedding_configuration()
        self.profile_id = profile_id(self.configuration)
        self.lock = _MODEL_LOCK

    # queryとdocumentで異なるprefixを付け同じ固定モデルで埋め込む関数
    @timed('embedding.legacy_generate')
    # 処理内容を変更せず所要時間を計測する関数
    def encode(self, text, task):
        if task not in ('query', 'document') or not isinstance(text, str) or not text.strip():
            raise ValueError('埋め込み入力が不正です。')
        prefix = self.configuration[task + '_prefix']
        with self.lock:
            values = _model(self.configuration['revision']).encode([prefix + text], normalize_embeddings=True,
                show_progress_bar=False, convert_to_numpy=True)[0].tolist()
        return validated_vector(values, 1024, True)


_MODEL_LOCK = threading.Lock()


# Geminiの別モデル世代を固定の検索・保存taskと1024次元で定義する関数
def gemini_configuration():
    return {'provider': 'google_genai', 'model': 'gemini-embedding-001', 'revision': 'gemini-embedding-001',
            'dimensions': 1024, 'query_task': 'RETRIEVAL_QUERY', 'document_task': 'RETRIEVAL_DOCUMENT',
            'normalize': True, 'distance': 'cosine', 'recipe': 'gemini-001-1024-l2-v1'}


_GEMINI_CACHE = OrderedDict()
_GEMINI_CACHE_LOCK = threading.RLock()


class GeminiEmbedder:
    # APIは呼ばず設定・本人別キャッシュ・計測値だけを準備する関数
    def __init__(self, client=None, cache=None, cache_path=None):
        self.configuration = gemini_configuration()
        self.profile_id = profile_id(self.configuration)
        self.client = client
        self.cache = _GEMINI_CACHE if cache is None else cache
        self.cache_path = None
        self.measurements = {'api_calls': 0, 'api_seconds': 0.0, 'encode_seconds': 0.0,
                             'cache_hits': 0, 'database_reuses': 0, 'errors': 0}
        if cache_path is not None:
            from pathlib import Path
            from migration_tools.sheets_backup import protected_directory
            self.cache_path = Path(cache_path)
            protected_directory(self.cache_path.parent)
            if not self.cache_path.name.endswith('.embedding-cache.json'):
                raise ValueError('専用の.embedding-cache.jsonを指定してください。')
            if self.cache_path.exists():
                loaded = json.loads(self.cache_path.read_bytes())
                if loaded.get('kind') != 'gemini_embedding_cache' or loaded.get('format_version') != 1:
                    raise ValueError('キャッシュ形式が不正です。既存ファイルは上書きしません。')
                self.cache.update(loaded['entries'])

    # 本文・本人ID・キーを含まない集計値だけを返す関数
    def stats(self):
        return dict(self.measurements)

    # DBに同一モデル・同一文章の保存済みベクトルがあった回数を計測する関数
    def note_database_reuse(self):
        self.measurements['database_reuses'] += 1

    # 正常結果だけをGit除外済み専用キャッシュへ原子的に保存する関数
    def save_cache(self):
        if self.cache_path is None:
            return
        payload = {'kind': 'gemini_embedding_cache', 'format_version': 1, 'entries': self.cache}
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_name(self.cache_path.name + '.' + uuid.uuid4().hex + '.tmp')
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(payload, stream, ensure_ascii=True, allow_nan=False)
        os.replace(temporary, self.cache_path)

    # SDKの自動再試行を無効にし有限タイムアウトでEmbedding専用APIを1回呼ぶ関数
    def call_api(self, text, task_type):
        with diagnostic_step('embedding.sdk_setup'):
            from google import genai
            from google.genai import types
            config = types.EmbedContentConfig(task_type=task_type, output_dimensionality=1024)
        if self.client is not None:
            with Span('gemini.embedding_request', api='gemini_embedding'):
                return self.client.models.embed_content(model='gemini-embedding-001', contents=text, config=config)
        with diagnostic_step('embedding.api_key'):
            key = setting('GEMINI_API_KEY') or setting('GOOGLE_API_KEY')
            if not key:
                raise RuntimeError('Gemini Embedding用のAPIキーが未設定です。')
        with diagnostic_step('embedding.client_setup'):
            options = types.HttpOptions(timeout=30000, retry_options=types.HttpRetryOptions(attempts=1))
            client = genai.Client(api_key=key, http_options=options)
        with diagnostic_step('embedding.api_request'), client as active_client:
            with Span('gemini.embedding_request', api='gemini_embedding'):
                return active_client.models.embed_content(model='gemini-embedding-001', contents=text, config=config)

    # 本人・profile・task・原文hashで再利用し、1024次元をL2正規化する関数
    @timed('embedding.generate')
    # 処理内容を変更せず所要時間を計測する関数
    def encode(self, text, task, *, user_id):
        if (task not in ('query', 'document') or not isinstance(text, str) or not text.strip()
                or not isinstance(user_id, str) or not user_id.strip()):
            raise ValueError('Embeddingには本人ID・task・原文が必要です。')
        started = time.perf_counter()
        key = hashlib.sha256(canonical([self.profile_id, user_id, task,
            hashlib.sha256(text.encode('utf-8')).hexdigest()]).encode()).hexdigest()
        try:
            with _GEMINI_CACHE_LOCK:
                cached = self.cache.get(key)
                if cached is not None:
                    values = validated_vector(cached['values'], 1024, True)
                    if cached['profile_id'] != self.profile_id or cached['hash'] != vector_hash(values):
                        raise ValueError('キャッシュ照合に失敗しました。')
                    self.measurements['cache_hits'] += 1
                    return list(values)
                self.measurements['api_calls'] += 1
                api_started = time.perf_counter()
                try:
                    result = self.call_api(text, self.configuration[task + '_task'])
                finally:
                    self.measurements['api_seconds'] += time.perf_counter() - api_started
                if not result.embeddings or len(result.embeddings) != 1:
                    raise ValueError('Embedding応答が空または件数不一致です。')
                values = validated_vector(result.embeddings[0].values, 1024, True)
                norm = math.sqrt(math.fsum(v * v for v in values))
                values = validated_vector([v / norm for v in values], 1024, True)
                self.cache[key] = {'profile_id': self.profile_id, 'values': values, 'hash': vector_hash(values)}
                while len(self.cache) > 512:
                    self.cache.pop(next(iter(self.cache)))
                self.save_cache()
                return list(values)
        except Exception:
            self.measurements['errors'] += 1
            raise RuntimeError('Gemini Embeddingに失敗しました。自動再試行は行いません。') from None
        finally:
            self.measurements['encode_seconds'] += time.perf_counter() - started


# 既存の有効profileを尊重し、新規投影ではGeminiを選択する関数
def create_embedder(configuration=None):
    if configuration is None or configuration == gemini_configuration():
        return GeminiEmbedder()
    if configuration.get('provider') == 'local_sentence_transformers':
        return LocalE5Embedder(configuration)
    raise ValueError('未対応のEmbedding profileです。モデルを自動切替しません。')


# 保存・検索の呼出元から本人IDをEmbeddingへ渡す関数
def encode_for_user(embedder, text, task, user_id):
    if isinstance(embedder, GeminiEmbedder):
        return embedder.encode(text, task, user_id=user_id)
    return embedder.encode(text, task)
