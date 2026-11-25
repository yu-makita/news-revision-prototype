"""移行対象の固定列定義。既存アプリをimportしない。"""

LEGACY = {
    "users": "user_id created_at age gender occupation prefecture interests extraversion agreeableness conscientiousness emotionality creativity",
    "news_history": "user_id news_id shown_at session_id title category source url",
    "sessions": "session_id user_id created_at recommended_news_id selected_news_id none_selected",
    "corrections": "correction_id user_id session_id news_id created_at opinion_candidates_json ai_predicted_index ai_predicted_opinion user_selected_index user_selected_opinion correction_text ai_generated_opinion user_final_opinion ai_difference_reason user_final_difference_reason prediction_matched",
    "value_feedback": "feedback_id correction_id user_id hypothesis_index ai_hypothesis user_rating user_correction created_at",
    "daily_news": "batch_date news_id category title url source summary ai_summary published_at fetched_at",
}
SYNC = "schema_version pinecone_record_id pinecone_sync_status sync_error"
V2 = {
    "correction_evidence": "correction_id user_id source_type session_id news_id msg_id context_title context_text original_ai_text user_corrected_text user_reason created_at selected_opinion_id selected_opinion_text has_user_correction prediction_matched user_final_opinion ai_difference_reason user_final_difference_reason previous_message partner_id " + SYNC + " selected_type final_type updated_at input_kind revision_id",
    "individual_values": "individual_value_id user_id feedback_id correction_id source_type context_title context_text ai_hypothesis user_rating user_correction value_text condition_text evidence_ids confirmation_status created_at updated_at condition_status value_origin original_confirmation_status generalized_text generalization_status " + SYNC + " correction_revision_id final_type",
    "common_values": "common_value_id user_id value_text contexts evidence_ids evidence_count confirmation_status created_at updated_at ai_value_text extraction_key latest_feedback_id schema_version",
    "common_value_feedback": "common_feedback_id common_value_id user_id ai_hypothesis user_rating user_correction value_text confirmation_status created_at schema_version",
    "correction_revisions": "revision_id correction_id user_id parent_revision_id revision_number selected_type final_type user_corrected_text input_kind user_final_opinion user_reason created_at updated_at confirmed_value " + SYNC,
}
COLUMNS = {name: text.split() for name, text in {**LEGACY, **V2}.items()}
TABLES = {
    "users": "participants", "news_history": "news_presentations", "sessions": "news_selection_events",
    "corrections": "news_opinion_records", "value_feedback": "value_feedback", "daily_news": "daily_news",
    **{name: name for name in V2},
}
KEYS = {
    "users": ("user_id",), "corrections": ("user_id", "correction_id"),
    "value_feedback": ("user_id", "feedback_id"), "daily_news": ("batch_date", "news_id"),
    **{name: ("user_id", COLUMNS[name][0]) for name in V2},
}
JSON_FIELDS = {"opinion_candidates_json", "contexts", "evidence_ids"}
MIN_COLUMNS = {"correction_evidence": 25, "individual_values": 25}
UUID_NAMESPACE = "5a3b0429-7f9f-4ad5-a823-7ed1a8b52390"

# 既知の旧表記のみを明示的に対応付け、出典ヘッダーは別途完全保存する。
ALIASES = {
    "corrections": {"user_correction": "correction_text", "user_correction_text": "correction_text",
                    "user_input_text": "correction_text"},
}
