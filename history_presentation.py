"""Human-readable history tables; no database access or inferred participant content."""
from datetime import timezone
from html import escape
from research_data import clean, instant, JST


def history_overview(rows, naive_zone='UTC'):
    result = []
    for raw in rows:
        row = clean(raw)
        dt = instant(row.get('event_at'), naive_zone)
        summary = str(row.get('topic') or row.get('after_text') or row.get('before_text') or row.get('reason') or '')
        if row['kind'] == 'ニュース提示':
            articles = (row.get('saved_record') or {}).get('提示されたニュース')
            summary = f'ニュース{len(articles)}件を提示' if isinstance(articles,list) else 'ニュースを提示'
        if row['kind'] == 'ニュース選択' and not row.get('topic'):
            summary = '該当するニュースなし' if str((row.get('saved_record') or {}).get('none_selected', '')).lower() in ('true','1') else 'ニュース選択（記事名未保存）'
        result.append({'日時（JST）': dt.astimezone(JST).strftime('%Y/%m/%d %H:%M:%S') if dt else '日時不明',
                       'ユーザー名・参加者ID': str(row.get('display_name') or row['user_id']) + '（' + row['user_id'] + '）',
                       '記録の種類': row['kind'], 'ニュースタイトル・対話テーマ・記録の概要': summary[:120]+('…' if len(summary)>120 else '')})
    return result


def history_details(raw, naive_zone='UTC', utc=False):
    row = clean(raw)
    saved = row.get('saved_record') or {}
    items = []
    def add(label, value):
        if value is not None and value != '' and value != [] and value != {}:
            items.append((label, str(value)))
    dt = instant(row.get('event_at'), naive_zone)
    add('日時（JST）', dt.astimezone(JST).isoformat(sep=' ', timespec='seconds') if dt else None)
    add('日時（保存値）', row.get('recorded_at_raw'))
    if utc and dt:
        add('日時（UTC）', dt.astimezone(timezone.utc).isoformat(sep=' ', timespec='seconds'))
    add('ユーザー名・参加者ID', str(row.get('display_name') or row['user_id']) + '（' + row['user_id'] + '）')
    kind = row['kind']
    add('記録の種類', kind)
    if kind == 'ニュース提示':
        articles = saved.get('提示されたニュース') or []
        for n, article in enumerate(articles, 1):
            lines = [str(article[k]) for k in ('title', 'category', 'source', 'url') if article.get(k)]
            add(f'提示記事 {n}', '\n'.join(lines))
        if not articles:
            add('提示した記事', row.get('topic'))
    elif kind == 'ニュース選択':
        add('選択した記事', row.get('topic'))
        if str(saved.get('none_selected', '')).lower() in ('true', '1'):
            add('本人の選択', '該当するニュースなし')
    elif kind in ('意見回答・訂正', '対話訂正', 'その他の訂正', '訂正の変更履歴'):
        add('対話テーマ' if kind == '対話訂正' else 'ニュースタイトル・テーマ', row.get('topic'))
        add('AI予測' if kind == '意見回答・訂正' else '訂正前の発言', row.get('before_text'))
        add('本人回答' if kind == '意見回答・訂正' else '訂正後の発言・修正指示', row.get('after_text'))
        add('訂正理由・補足（保存値）', row.get('reason'))
        add('本人が選択した意見', saved.get('user_selected_opinion') or saved.get('selected_opinion_text'))
        add('AIが整理した本人意見', saved.get('ai_generated_opinion'))
        add('直前の発言', saved.get('previous_message'))
        add('対話相手の参加者ID', saved.get('partner_id'))
        add('訂正の種類', {'value':'価値観・判断基準','style':'話し方・言葉遣い','content':'発言内容・知識・経験',
                        'news_opinion':'ニュース意見','unknown':'未分類'}.get(saved.get('final_type')))
        add('入力形式', {'instruction':'分身AIへの修正指示','replacement':'訂正後の発言全文'}.get(saved.get('input_kind')))
    elif kind == '実験評価データ取り込み':
        add('ニュースタイトル', row.get('topic'))
        add('本人の確定回答', row.get('after_text'))
        add('本人の判断理由', row.get('reason'))
    elif kind in ('価値観フィードバック', '追加価値観の登録', '価値観推定・評価', '共通価値観フィードバック'):
        add('ニュースタイトル・対話テーマ', row.get('topic'))
        add('推定価値観', saved.get('ai_hypothesis') or row.get('before_text'))
        add('本人評価（保存値）', saved.get('user_rating'))
        add('登録した価値観' if kind == '追加価値観の登録' else '訂正・補足', saved.get('user_correction') or row.get('after_text'))
        add('保存された価値観', saved.get('value_text'))
        add('適用条件', saved.get('condition_text'))
    else:
        add('記録の概要', row.get('after_text'))
    current = row.get('current_record') or {}
    fields = current.get('current_fields') or current
    if fields:
        for label, key in [('現在有効な訂正・修正指示','user_corrected_text'), ('現在有効な本人意見','user_final_opinion'),
                           ('現在有効な理由・補足','user_reason')]:
            add(label + '（履歴とは別）', fields.get(key))
    return items


def details_html(items):
    body = ''.join('<tr><th scope="row">' + escape(label) + '</th><td>' + escape(value) + '</td></tr>' for label, value in items)
    return '''<style>
    .history-detail-scroll {overflow-x:auto;width:100%;}
    .history-detail {border-collapse:collapse;width:100%;min-width:440px;font-size:14px;color:#1E293B;}
    .history-detail th,.history-detail td {border:1px solid #E2E8F0;padding:8px 10px;text-align:left;
      vertical-align:top;white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;}
    .history-detail th {background:#F8FAFC;font-weight:600;}
    .history-detail th:first-child {width:160px;}
    .history-detail td {background:white;}
    @media(max-width:640px) {.history-detail {min-width:0;table-layout:fixed;}
      .history-detail th:first-child {width:100px;}}
    </style><div class="history-detail-scroll"><table class="history-detail"><thead><tr><th>項目名</th><th>保存内容</th></tr></thead><tbody>''' + body + '</tbody></table></div>'


def record_details(raw, naive_zone='UTC', utc=False):
    row = clean(raw)
    labels = {'display_name':'氏名・表示名','user_id':'参加者ID','age':'年齢','affiliation':'所属・部署','position':'役職・立場',
              'gender':'性別','occupation':'職業','prefecture':'居住地','interests':'興味分野',
              'extraversion':'外向性','agreeableness':'協調性','conscientiousness':'誠実性','emotionality':'情緒性','creativity':'開放性',
              'context_title':'ニュースタイトル・テーマ','context_text':'文脈','value_text':'保存された価値観',
              'ai_hypothesis':'推定価値観','user_rating':'本人評価','user_correction':'訂正・補足','condition_text':'適用条件',
              'confirmation_status':'確認状態（保存値）','text_content':'記憶の全文','text':'保存内容','memory_type':'記憶の種類（保存値）',
              'original_text':'元の発言','corrected_text':'訂正後の発言','topic':'対話テーマ','previous_message':'直前の発言',
              'partner_id':'対話相手の参加者ID','ai_difference_reason':'AIが推定した理由','user_final_difference_reason':'確定した理由・補足'}
    items = []
    for field, label in labels.items():
        value = row.get(field)
        if value is not None and value != '' and value != []:
            items.append((label, '\n'.join(map(str,value)) if isinstance(value,list) else str(value)))
    if isinstance(row.get('profile'),dict):
        from speech_style import PRESETS
        style = row['profile'].get('preset_id')
        if style in PRESETS:
            items.append(('話し方',PRESETS[style][0]))
    if isinstance(row.get('metadata'),dict):
        items += [('記憶の関連情報：'+label, str(row['metadata'][field])) for field,label in labels.items()
                  if field in row['metadata'] and row['metadata'][field] not in (None,'',[])]
    for field,label in [('created_at','作成日時'),('updated_at','更新日時')]:
        if row.get(field):
            dt = instant(row[field],naive_zone)
            items.append((label+'（JST）',dt.astimezone(JST).isoformat(sep=' ',timespec='seconds')) if dt else (label+'（保存値）',str(row[field])))
            if utc and dt:
                items.append((label+'（UTC）',dt.astimezone(timezone.utc).isoformat(sep=' ',timespec='seconds')))
    return items


def usage_summary(counts):
    """Fixed participant summary over canonical, deduplicated saved events."""
    groups = (
        ('参加者登録・変更回数', ('参加者登録',)),
        ('ニュース提示回数', ('ニュース提示',)),
        ('ニュース選択回数', ('ニュース選択',)),
        ('ニュース意見訂正数', ('意見回答・訂正',)),
        ('対話モード訂正数', ('対話訂正',)),
        ('価値観フィードバック数', ('価値観フィードバック', '価値観推定・評価', '追加価値観の登録', '共通価値観フィードバック')),
    )
    return [{'項目': label, '件数': sum(counts.get(kind, 0) for kind in kinds)} for label, kinds in groups]
