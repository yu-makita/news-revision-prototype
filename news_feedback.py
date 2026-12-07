"""既存JSONに保存した本人の差分フィードバックだけを検索用に取り出す。"""
import json

REASON_CATEGORIES = ('特にない・わからない','重視することが違う','状況によって判断が変わる','私の考えを誤解している','その他')


# 本人の明示的な入力だけを正規化し未入力とAI推測を区別する関数
def normalize_feedback(value):
    if not isinstance(value,dict):
        return None
    category = value.get('category')
    category = category if category in REASON_CATEGORIES else None
    text = value.get('text','')
    text = text.strip() if isinstance(text,str) else ''
    return {'category':category,'text':text} if category is not None or text else None


# 本人の通常ニュース回答JSONから訂正IDごとの明示フィードバックを取得する関数
def feedback_by_correction(store, user_id):
    from postgres_storage import PostgresDatabase
    if isinstance(store.spreadsheet,PostgresDatabase):
        rows = store.spreadsheet.records('corrections',user_id)
    else:
        from gspread.exceptions import WorksheetNotFound
        try:
            rows = store.spreadsheet.worksheet('corrections').get_all_records()
        except WorksheetNotFound:
            return {}
    result = {}
    for row in rows:
        if row.get('user_id') != user_id:
            continue
        candidates = row.get('opinion_candidates_json')
        if isinstance(candidates,str):
            try:
                candidates = json.loads(candidates)
            except (ValueError,TypeError):
                continue
        feedback = normalize_feedback(candidates.get('participant_feedback')) if isinstance(candidates,dict) else None
        if feedback and row.get('correction_id'):
            result[str(row['correction_id'])] = feedback
    return result


# 原本や価値観を変更せずニュース訂正の検索投影に本人入力を付加する関数
def with_feedback(record, feedbacks):
    result = dict(record)
    if result.get('source_type') == 'news':
        feedback = feedbacks.get(str(result.get('correction_id','')))
        if feedback:
            result['participant_feedback'] = feedback
    return result


# 分類だけを具体的な価値観やAI推測への承認に変換せず表示する関数
def feedback_text(value):
    feedback = normalize_feedback(value)
    if feedback is None:
        return ''
    return ('\n【本人の差分フィードバック：AIの推測とは別の入力】\n'
            + '選択カテゴリ：'+(feedback['category'] or '未選択')+'\n'
            + '本人が入力した補足：'+(feedback['text'] or '記述なし')+'\n'
            + '本人の補足を優先する。カテゴリだけから具体的な価値観・判断条件を創作しない。'
            + '未選択や「特にない・わからない」はAI推測への承認ではない。'
            + 'この状況でのフィードバックであり他の状況へ無条件に一般化しない。')
