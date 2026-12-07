"""ニュースの研究データと後続予定だけを先に原子的に確定する境界。"""
from correction_jobs import atomic_deferred_save
from performance_metrics import timed


# 回答・本人評価・訂正原文・個別価値観と後続ジョブを同時に保存する関数
@timed('correction.mandatory_save')
@atomic_deferred_save
# COMMITが成功してから保存IDを返す関数
def save_news_correction(*, user_id, session_id, news, opinion_candidates, prediction,
                         response, review, final_opinion, final_reason, feedback_items, user_added=''):
    from correction_jobs import deferred_enabled
    if not deferred_enabled():
        raise ValueError('非同期保存経路はまだ有効化されていません。')
    return save_news_records(user_id=user_id, session_id=session_id, news=news,
        opinion_candidates=opinion_candidates, prediction=prediction, response=response,
        review=review, final_opinion=final_opinion, final_reason=final_reason,
        feedback_items=feedback_items, user_added=user_added)


# 通常と実験のニュース訂正原本と価値観学習を同じ仕様で保存する関数
def save_news_records(*, user_id, session_id, news, opinion_candidates, prediction,
                      response, review, final_opinion, final_reason, feedback_items, user_added=''):
    from database import save_correction, save_value_feedback
    from value_feedback import validate_value_feedback
    from value_learning import persist_news_learning
    validate_value_feedback(feedback_items)
    cid = save_correction(session_id=session_id, user_id=user_id, news_id=str(news['news_id']),
        opinion_candidates=opinion_candidates, prediction=prediction,
        selected_opinion_id=response['selected_opinion_id'], selected_opinion_text=response['selected_opinion_text'],
        correction_text=response['correction_text'], ai_generated_opinion=review['user_opinion'],
        user_final_opinion=final_opinion, ai_difference_reason=review['difference_reason'],
        user_final_difference_reason=final_reason)
    feedback = list(feedback_items)
    if user_added:
        feedback.append({'hypothesis_index': 0, 'ai_hypothesis': '', 'user_rating': '', 'user_correction': user_added})
    save_value_feedback(cid, user_id, feedback)
    persist_news_learning(user_id=user_id, correction_id=cid, session_id=session_id, news=news,
        prediction=prediction, response=response, review=review, final_opinion=final_opinion,
        final_reason=final_reason, feedback_items=feedback_items, user_added=user_added)
    return cid
