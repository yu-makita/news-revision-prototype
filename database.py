"""既存の画面向けデータ契約を維持したPostgreSQL保存・参照。"""
from performance_metrics import timed
import json
import uuid
from datetime import datetime
from postgres_storage import PostgresDatabase, database_write
from access_control import registration_access, shared_persona_read


# 旧呼出名を維持してPostgreSQLのデータ境界だけを返す関数
def get_spreadsheet():
    return PostgresDatabase()


# ユーザーID発行と登録を同一トランザクションで実行する関数
@registration_access
@database_write
# 対象のデータ操作を実行する関数
def register_user(user_profile, request_id=None, access_code=None):
    backend = get_spreadsheet()
    if isinstance(backend, PostgresDatabase) and request_id:
        with backend.registration(request_id):
            user_id = backend.registered_user(request_id) or generate_user_id()
            save_user(user_id, user_profile)
            if access_code is not None:
                from participant_auth import set_login_code
                set_login_code(backend, user_id, access_code)
            return user_id
    user_id = generate_user_id()
    save_user(user_id, user_profile)
    if access_code is not None and isinstance(backend, PostgresDatabase):
        from participant_auth import set_login_code
        set_login_code(backend, user_id, access_code)
    return user_id


# ユーザーの登録情報を保存する関数
@database_write
# 対象のデータ操作を実行する関数
def save_user(user_id, user_profile):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("users")

    big5 = user_profile.get("big5", {})

    row = [
        user_id,
        datetime.now().isoformat(timespec="seconds"),
        user_profile.get("age"),
        user_profile.get("gender"),
        user_profile.get("occupation"),
        user_profile.get("prefecture"),
        ",".join(user_profile.get("interests", [])),
        big5.get("extraversion"),
        big5.get("agreeableness"),
        big5.get("conscientiousness"),
        big5.get("emotionality"),
        big5.get("creativity"),
    ]

    sheet.append_row(row)
    if isinstance(spreadsheet, PostgresDatabase):
        spreadsheet.save_speech_style(user_id, user_profile.get("speech_style_id", "neutral"))
        if any(key in user_profile for key in ("display_name", "affiliation", "position")):
            spreadsheet.save_basic_profile(user_id, user_profile)

    return user_id

# ユーザーの登録有無を確認する関数
def user_exists(user_id):
    spreadsheet = get_spreadsheet()
    if isinstance(spreadsheet, PostgresDatabase):
        # Deliberately expose only ID existence for the temporary pilot login.
        # No profile/history is read before sign_in establishes a session owner.
        with spreadsheet.connection() as conn:
            return conn.execute("SELECT 1 FROM app.participants WHERE user_id=%s", (user_id.strip().upper(),)).fetchone() is not None
    sheet = spreadsheet.worksheet("users")

    user_ids = sheet.col_values(1)

    # 1行目は "user_id" という見出し
    return user_id in user_ids[1:]

# 新しいユーザーIDを生成する関数
def generate_user_id():
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("users")

    # usersシートのA列（user_id）を取得
    user_ids = sheet.col_values(1)[1:]

    numbers = []

    for user_id in user_ids:
        user_id = str(user_id).strip().upper()

        if user_id.startswith("P") and user_id[1:].isdigit():
            numbers.append(int(user_id[1:]))

    # 登録者がまだいなければP0001から開始
    if not numbers:
        next_number = 1
    else:
        next_number = max(numbers) + 1

    return f"P{next_number:04d}"

# ユーザーの登録情報を取得する関数
@timed('db.user_read')
# 処理内容を変更せず所要時間を計測する関数
def get_user(user_id):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("users")

    records = (spreadsheet.records("users", user_id.strip().upper())
               if isinstance(spreadsheet, PostgresDatabase) else sheet.get_all_records())

    for record in records:
        if str(record["user_id"]).strip().upper() == user_id.strip().upper():

            interests = record.get("interests", "")

            if isinstance(interests, str):
                interests = [
                    item.strip()
                    for item in interests.split(",")
                    if item.strip()
                ]

            return {
                **(spreadsheet.get_basic_profile(record["user_id"]) if isinstance(spreadsheet, PostgresDatabase)
                   else {key: record.get(key) or "" for key in ("display_name", "affiliation", "position")}),
                "speech_style_id": spreadsheet.get_speech_style(record["user_id"])["preset_id"] if isinstance(spreadsheet, PostgresDatabase) else "neutral",
                "age": record.get("age"),
                "gender": record.get("gender"),
                "occupation": record.get("occupation"),
                "prefecture": record.get("prefecture"),
                "interests": interests,
                "big5": {
                    "extraversion": record.get("extraversion"),
                    "agreeableness": record.get("agreeableness"),
                    "conscientiousness": record.get("conscientiousness"),
                    "emotionality": record.get("emotionality"),
                    "creativity": record.get("creativity"),
                },
            }

    return None


# ユーザーの登録情報を更新する関数
@database_write
# 対象のデータ操作を実行する関数
def update_user(user_id, user_profile):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("users")

    user_ids = sheet.col_values(1)

    target_row = None

    for row_number, saved_user_id in enumerate(user_ids[1:], start=2):
        if str(saved_user_id).strip().upper() == user_id.strip().upper():
            target_row = row_number
            break

    if target_row is None:
        return False

    big5 = user_profile.get("big5", {})

    # created_at と user_id は変更しない
    values = [
        user_profile.get("age"),
        user_profile.get("gender"),
        user_profile.get("occupation"),
        user_profile.get("prefecture"),
        ",".join(user_profile.get("interests", [])),
        big5.get("extraversion"),
        big5.get("agreeableness"),
        big5.get("conscientiousness"),
        big5.get("emotionality"),
        big5.get("creativity"),
    ]

    # C列(age) ～ L列(creativity)を更新
    sheet.update(
        range_name=f"C{target_row}:L{target_row}",
        values=[values],
    )
    if isinstance(spreadsheet, PostgresDatabase) and "speech_style_id" in user_profile:
        spreadsheet.save_speech_style(user_id, user_profile["speech_style_id"])
    if isinstance(spreadsheet, PostgresDatabase) and any(key in user_profile for key in ("display_name", "affiliation", "position")):
        spreadsheet.save_basic_profile(user_id, user_profile)

    return True


@shared_persona_read
def get_speech_style(user_id):
    """Fresh per-user settings; no session/global profile cache."""
    from speech_style import initial_profile
    backend = get_spreadsheet()
    return backend.get_speech_style(user_id) if isinstance(backend, PostgresDatabase) else initial_profile()

# 1回の推薦で表示したニュース履歴を保存する関数
@database_write
# 対象のデータ操作を実行する関数
def save_news_history(
    user_id,
    news_list,
    session_id,
):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("news_history")

    # 9件すべてに同じ表示日時を記録する
    shown_at = datetime.now().isoformat(
        timespec="seconds"
    )

    rows = []

    for news in news_list:
        rows.append([
            user_id,                 # A: user_id
            news.get("news_id"),     # B: news_id
            shown_at,                # C: shown_at
            session_id,              # D: session_id
            news.get("title"),       # E: title
            news.get("category"),    # F: category
            news.get("source"),      # G: source
            news.get("url"),         # H: url
        ])

    if rows:
        sheet.append_rows(
            rows,
            value_input_option="RAW",
        )

# ユーザーが過去に見たニュースIDを取得する関数
@timed('db.news_history_read')
# 処理内容を変更せず所要時間を計測する関数
def get_seen_news_ids(user_id):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("news_history")

    records = sheet.get_all_records()

    seen_news_ids = set()

    for record in records:
        if str(record.get("user_id")).strip().upper() == user_id.strip().upper():

            news_id = str(record.get("news_id")).strip()

            if news_id:
                seen_news_ids.add(news_id)

    return seen_news_ids

# 1回のニュース推薦を識別するセッションIDを生成する関数
def generate_session_id():
    return f"S-{uuid.uuid4().hex[:8].upper()}"

# 1回のニュース推薦に対するユーザーの選択結果を保存する関数
@database_write
# 対象のデータ操作を実行する関数
def save_session(
    session_id,
    user_id,
    recommended_news_id,
    selected_news_id,
    none_selected,
):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("sessions")

    # ユーザーが選択を確定した時刻を記録する
    created_at = datetime.now().isoformat(
        timespec="seconds"
    )

    row = [
        session_id,              # A: session_id
        user_id,                 # B: user_id
        created_at,              # C: created_at
        recommended_news_id,     # D: recommended_news_id
        selected_news_id,        # E: selected_news_id
        none_selected,           # F: none_selected
    ]

    sheet.append_row(
        row,
        value_input_option="RAW",
    )

# ユーザーが過去に実際に選択したニュースを取得する関数
@timed('db.selections_read')
# 処理内容を変更せず所要時間を計測する関数
def get_selected_news_history(user_id):
    spreadsheet = get_spreadsheet()

    sessions_sheet = spreadsheet.worksheet("sessions")
    news_history_sheet = spreadsheet.worksheet("news_history")

    # sessionsシートから、このユーザーが実際に選択したnews_idを取得する
    session_records = sessions_sheet.get_all_records()

    selected_records = []

    for record in session_records:

        saved_user_id = str(
            record.get("user_id", "")
        ).strip().upper()

        if saved_user_id != user_id.strip().upper():
            continue

        # 「興味を持ったニュースはない」を選んだ回は除外する
        none_selected = str(
            record.get("none_selected", "")
        ).strip().upper()

        if none_selected == "TRUE":
            continue

        selected_news_id = str(
            record.get("selected_news_id", "")
        ).strip()

        if not selected_news_id:
            continue

        selected_records.append({
            "news_id": selected_news_id,
            "selected_at": record.get("created_at"),
            "session_id": record.get("session_id"),
        })

    # news_historyシートから記事情報を取得する
    news_records = news_history_sheet.get_all_records()

    news_by_id = {}
    news_by_session = {}

    for record in news_records:

        if str(record.get("user_id", "")).strip().upper() != user_id.strip().upper():
            continue

        news_id = str(
            record.get("news_id", "")
        ).strip()

        if news_id:
            news_by_id[news_id] = record
            news_by_session[(record.get("session_id"), news_id)] = record

    # 選択履歴と記事情報を結合する
    history = []

    for selected in selected_records:

        news = news_by_session.get((selected["session_id"], selected["news_id"]),
                                   news_by_id.get(selected["news_id"], {}))

        history.append({
            "news_id": selected["news_id"],
            "selected_at": selected["selected_at"],
            "session_id": selected["session_id"],
            "title": news.get("title"),
            "category": news.get("category"),
            "source": news.get("source"),
            "url": news.get("url"),
        })

    return history

# ユーザーの意見選択・訂正履歴をPostgreSQLに保存する関数

# 本人の最終回答と分身AIの予測結果をPostgreSQLに保存する関数
@timed('correction.db_save')
@database_write
# 対象のデータ操作を実行する関数
def save_correction(
    session_id,
    user_id,
    news_id,
    opinion_candidates,
    prediction,
    selected_opinion_id,
    selected_opinion_text,
    correction_text,
    ai_generated_opinion,
    user_final_opinion,
    ai_difference_reason,
    user_final_difference_reason,
):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("corrections")

    # 同じユーザー・セッション・ニュースの再試行に同じIDを使用する。
    correction_id = str(uuid.uuid5(
        uuid.NAMESPACE_URL, f"news-correction:{user_id}:{session_id}:{news_id}"
    ))
    if correction_id in sheet.col_values(1):
        expected = {
            1: str(user_id), 2: str(session_id), 3: str(news_id),
            8: "" if selected_opinion_id == "none" else str(selected_opinion_id),
            9: "" if selected_opinion_id == "none" else selected_opinion_text,
            10: correction_text.strip(), 11: ai_generated_opinion,
            12: user_final_opinion, 13: ai_difference_reason, 14: user_final_difference_reason,
        }
        old = next(row for row in sheet.get_all_values()[1:] if row and row[0] == correction_id)
        if any((old[column] if column < len(old) else "") != value for column, value in expected.items()):
            raise ValueError("同じニュース回答IDで原本と異なる内容は保存できません。別の推薦セッションで回答してください。")
        return correction_id

    # 回答日時を取得する
    created_at = datetime.now().isoformat(
        timespec="seconds"
    )

    # 意見候補をJSON文字列に変換する
    opinion_candidates_json = json.dumps(
        opinion_candidates,
        ensure_ascii=False,
    )

    # 分身AIの予測結果を取得する
    ai_predicted_index = str(
        prediction.get("predicted_opinion_id", "")
    )
    ai_predicted_opinion = prediction.get(
        "predicted_opinion_text", ""
    )

    # 「該当する意見がない」場合は番号と選択意見を空欄にする
    if selected_opinion_id == "none":
        user_selected_index = ""
        user_selected_opinion = ""
    else:
        user_selected_index = str(selected_opinion_id)
        user_selected_opinion = selected_opinion_text

    # AIの予測番号と本人の選択番号が一致したかを判定する
    prediction_matched = (
        ai_predicted_index == str(selected_opinion_id)
    )

    # 新しいcorrectionsシートのA～P列に対応する
    row = [
        correction_id,                 # A
        user_id,                       # B
        session_id,                    # C
        news_id,                       # D
        created_at,                    # E
        opinion_candidates_json,       # F
        ai_predicted_index,            # G
        ai_predicted_opinion,          # H
        user_selected_index,           # I
        user_selected_opinion,         # J
        correction_text.strip(),       # K
        ai_generated_opinion,          # L
        user_final_opinion,            # M
        ai_difference_reason,          # N
        user_final_difference_reason,  # O
        prediction_matched,            # P
    ]

    # PostgreSQLに1行追加する
    sheet.append_row(
        row,
        value_input_option="RAW",
    )

    return correction_id


# 価値観・判断傾向の仮説に対する本人の評価・訂正を保存する関数
@timed('values.feedback_save')
@database_write
# 対象のデータ操作を実行する関数
def save_value_feedback(
    correction_id,
    user_id,
    feedback_items,
):
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("value_feedback")

    # 評価日時を取得する
    created_at = datetime.now().isoformat(
        timespec="seconds"
    )

    rows = []
    existing_records = sheet.get_all_records()

    # 仮説ごとの評価をPostgreSQLの行データに変換する
    for item in feedback_items:

        feedback_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"value-feedback:{user_id}:{correction_id}:{item['hypothesis_index']}",
        ))
        previous = next((row for row in existing_records
            if str(row.get("feedback_id", "")) == feedback_id
            or (str(row.get("user_id", "")) == user_id
                and str(row.get("correction_id", "")) == correction_id
                and str(row.get("hypothesis_index", "")) == str(item["hypothesis_index"]))), None)
        if previous is not None:
            if (str(previous.get("user_id", "")) != user_id
                    or any(str(previous.get(field, "")) != str(item.get(field, ""))
                           for field in ("ai_hypothesis", "user_rating", "user_correction"))):
                raise ValueError("保存済みの評価原本と再試行内容が異なります。")
            continue

        row = [
            feedback_id,                         # A: feedback_id
            correction_id,                       # B: correction_id
            user_id,                             # C: user_id
            item["hypothesis_index"],            # D: hypothesis_index
            item["ai_hypothesis"],               # E: ai_hypothesis
            item["user_rating"],                 # F: user_rating
            item.get("user_correction", ""),     # G: user_correction
            created_at,                          # H: created_at
        ]

        rows.append(row)

    # 評価対象の仮説がない場合は保存しない
    if not rows:
        return

    # 複数の仮説をまとめて保存する
    sheet.append_rows(
        rows,
        value_input_option="RAW",
    )


# ==========================================
# 毎朝事前処理したニュースをdaily_newsシートに保存する関数
# ==========================================
# 日次ニュースを保存する関数
@database_write
# 対象のデータ操作を実行する関数
def save_daily_news(
    news_list: list[dict],
    batch_date: str | None = None,
) -> dict:
    """
    daily_news シートに事前要約済みのニュースを保存する。
    - 過去の日付データは削除しない
    - 同一バッチ日（batch_date）において、すでに存在する news_id の二重保存を防止する
    """
    if not news_list:
        return {"saved_count": 0, "skipped_count": 0, "batch_date": batch_date}

    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("daily_news")

    today_str = batch_date or datetime.now().strftime("%Y-%m-%d")
    fetched_at = datetime.now().isoformat(timespec="seconds")

    # 既存のレコードを取得し、同日のnews_id一覧を特定
    existing_records = sheet.get_all_records()
    existing_news_ids_today = set()

    for record in existing_records:
        if str(record.get("batch_date", "")).strip() == today_str:
            news_id = str(record.get("news_id", "")).strip()
            if news_id:
                existing_news_ids_today.add(news_id)

    rows = []
    skipped_count = 0

    for news in news_list:
        news_id = str(news.get("news_id", "")).strip()
        if not news_id:
            continue

        # 同日にすでに登録済みの記事は重複保存しない
        if news_id in existing_news_ids_today:
            skipped_count += 1
            continue

        existing_news_ids_today.add(news_id)

        rows.append([
            today_str,                                             # A: batch_date
            news_id,                                               # B: news_id
            news.get("category", ""),                              # C: category
            news.get("title", ""),                                 # D: title
            news.get("url", ""),                                   # E: url
            news.get("source", ""),                                # F: source
            news.get("summary", ""),                               # G: summary
            news.get("ai_summary", "") or news.get("summary", ""), # H: ai_summary
            news.get("published_at", ""),                          # I: published_at
            fetched_at,                                            # J: fetched_at
        ])

    if rows:
        sheet.append_rows(
            rows,
            value_input_option="RAW",
        )

    return {
        "saved_count": len(rows),
        "skipped_count": skipped_count,
        "batch_date": today_str,
    }


# ==========================================
# daily_newsシートから最新のニュースを取得する関数
# ==========================================
# 指定日のニュースを取得する関数
@timed('db.news_read')
# 処理内容を変更せず所要時間を計測する関数
def get_daily_news(
    batch_date: str | None = None,
) -> list[dict]:
    """
    daily_news シートから保存済みニュースを取得する。
    batch_date を省略した場合は、登録されている最新日付のニュース群を返す。
    """
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("daily_news")

    records = sheet.get_all_records()
    if not records:
        return []

    # batch_dateが指定されていない場合は最新日付を探索
    if not batch_date:
        all_dates = [
            str(r.get("batch_date", "")).strip()
            for r in records
            if str(r.get("batch_date", "")).strip()
        ]
        if not all_dates:
            return []
        target_date = max(all_dates)
    else:
        target_date = batch_date

    # 対象日付のニュースのみを抽出
    daily_records = [
        r for r in records
        if str(r.get("batch_date", "")).strip() == target_date
    ]

    return daily_records


# ==========================================
# daily_newsシートの全ニュースレコードを取得する関数
# ==========================================
# 日次ニュースの全件を取得する関数
@timed('db.news_read_all')
# 処理内容を変更せず所要時間を計測する関数
def get_all_daily_news() -> list[dict]:
    """
    daily_news シートに保存されている全ニュースレコードを取得する。
    """
    spreadsheet = get_spreadsheet()
    sheet = spreadsheet.worksheet("daily_news")
    return sheet.get_all_records()


# ==========================================
# ユーザーのニュース選択履歴から既読IDを取得する関数
# ==========================================
# ユーザーが選択済みのニュースIDを取得する関数
def get_selected_news_ids(user_id: str) -> set[str]:
    """
    ユーザーが過去に実際に選択したニュースIDの集合を取得する（既読判定用）。
    """
    history = get_selected_news_history(user_id)
    return {
        str(item["news_id"]).strip()
        for item in history
        if str(item.get("news_id", "")).strip()
    }
