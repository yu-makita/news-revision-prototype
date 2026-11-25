"""現在のPineconeメタデータ条件をパラメーター化SQLへ変換する。未知条件は拒否する。"""
import json
import math


# 条件をSQL式と値に変換しユーザー指定文字列をSQLへ埋め込まない関数
def compile_filter(condition, depth=0):
    if not isinstance(condition, dict) or depth > 10 or len(condition) > 100:
        raise ValueError('検索条件が不正です。')
    clauses, params = [], []
    for key, expr in condition.items():
        if key in ('$and', '$or'):
            if not isinstance(expr, list) or not expr or len(expr) > 100:
                raise ValueError('論理検索条件が不正です。')
            children = [compile_filter(c, depth + 1) for c in expr]
            clauses.append('(' + (' AND ' if key == '$and' else ' OR ').join(c[0] for c in children) + ')')
            for child in children:
                params.extend(child[1])
            continue
        if not isinstance(key, str) or key.startswith('$') or not key:
            raise ValueError('未対応の検索条件です。')
        expr = expr if isinstance(expr, dict) else {'$eq': expr}
        if not expr:
            raise ValueError('空の検索条件です。')
        for operator, value in expr.items():
            if operator == '$exists':
                if not isinstance(value, bool):
                    raise ValueError('$existsは真偽値に限ります。')
                clauses.append('(v.metadata ? %s)' if value else '(NOT (v.metadata ? %s))')
                params.append(key)
            elif operator in ('$eq', '$in'):
                values = value if operator == '$in' else [value]
                if not isinstance(values, list) or not values or len(values) > 100:
                    raise ValueError('比較値が不正です。')
                parts = []
                for item in values:
                    if not isinstance(item, (str, bool, int, float)) or (isinstance(item, float) and not math.isfinite(item)):
                        raise ValueError('メタデータ比較は有限のスカラー値に限ります。')
                    encoded = json.dumps(item, ensure_ascii=False, allow_nan=False)
                    parts.append('((v.metadata -> %s) = %s::jsonb OR (jsonb_typeof(v.metadata -> %s)=\'array\' '
                                 'AND (v.metadata -> %s) @> jsonb_build_array(%s::jsonb)))')
                    params.extend([key, encoded, key, key, encoded])
                clauses.append('(' + ' OR '.join(parts) + ')')
            else:
                raise ValueError('未対応の検索演算子です。')
    return '(' + ' AND '.join(clauses or ['true']) + ')', params
