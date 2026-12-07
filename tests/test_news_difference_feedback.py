"""位置分析と本人入力の保存→検索→予測を外部接続なしで検証する。"""
import copy
import json
import unittest
from unittest.mock import patch, Mock
from pathlib import Path
from test_opinion_structure import axis_data, fallback_data
from test_value_pipeline import FakeSpreadsheet
from migration_tools.schema import COLUMNS
from value_store import ValueStore, setup_value_sheets
from opinion_structure import opinion_comparison, opinion_options
from news_feedback import REASON_CATEGORIES, feedback_by_correction
from correction_persistence import save_news_records
from value_learning import collect_common_evidence
import review_generator
import opinion_generator


class PositionDifferenceTests(unittest.TestCase):
    # 主軸の方向と距離を予測から本人回答への差として検証する関数
    def test_axis_direction_distance_all_pairs(self):
        data=axis_data()
        original=copy.deepcopy(data)
        for predicted in range(1,8):
            for selected in range(1,8):
                result=opinion_comparison(data,predicted,selected)
                self.assertEqual(result['kind'],'axis')
                self.assertEqual(result['absolute_distance'],abs(selected-predicted))
                self.assertEqual(result['signed_delta'],selected-predicted)
                self.assertEqual(result['direction'],'right' if selected>predicted else 'left' if selected<predicted else 'same')
        self.assertEqual(data,original)

    # 別視点と該当なしと旧形式に距離を適用しないことを検証する関数
    def test_non_axis_cases_have_no_numeric_distance(self):
        legacy=axis_data();legacy.pop('generation_version')
        for data,predicted,selected,kind in ((axis_data(),1,8,'axis_alternative'),(axis_data(),10,7,'axis_alternative'),
            (axis_data(),8,9,'alternative_alternative'),(axis_data(),10,10,'alternative_alternative'),
            (axis_data(),1,'none','text_only'),(axis_data(),'none',4,'text_only'),
            (legacy,1,7,'text_only'),(fallback_data(),1,7,'text_only'),(None,1,7,'text_only'),(axis_data(),0,7,'text_only')):
            with self.subTest(predicted=predicted,selected=selected,kind=kind):
                result=opinion_comparison(data,predicted,selected)
                self.assertEqual(result['kind'],kind)
                for key in ('absolute_distance','signed_delta','direction'):self.assertIsNone(result[key])

    # 差分LLMへ比較情報を渡しても本人意見自体は書き換えないことを検証する関数
    def test_review_receives_comparison_and_preserves_opinion(self):
        data=axis_data();options=opinion_options(data)
        for predicted,selected in ((2,6),(6,2),(4,4),(1,8),(9,7),(8,10)):
            with patch.object(review_generator,'call_llm',return_value=json.dumps({'difference_reason':'AIの仮説'})) as llm:
                result=review_generator.generate_review({'title':'記事'},str(selected),options[str(selected)],'',
                    {'predicted_opinion_id':str(predicted),'predicted_opinion_text':options[str(predicted)]},opinion_candidates=data)
            self.assertEqual(result['user_opinion'],options[str(selected)])
            llm.assert_called_once()
            prompt=llm.call_args.args[0]
            encoded=json.dumps(opinion_comparison(data,predicted,selected),ensure_ascii=False)
            self.assertIn(encoded,prompt)
            self.assertIn('数値だけで価値観の違いを断定しない',prompt)
            self.assertIn('距離が小さいとき表現の違いを過大評価せず',prompt)
            self.assertIn('axis以外では番号から数値距離を計算・推測しない',prompt)
            self.assertEqual(llm.call_args.kwargs['thinking_level'],'medium')


class FeedbackPipelineTests(unittest.TestCase):
    # 保存と検索の外部入出力を本人別メモリ上のデータへ置換する関数
    def setUp(self):
        self.book=FakeSpreadsheet()
        setup_value_sheets(self.book,apply=True)
        for name in ('corrections','value_feedback'):
            sheet=self.book.add_worksheet(name)
            sheet.append_row(COLUMNS[name])
        self.store=ValueStore(self.book)
        self.saved={}
        for target,replacement in (('database.get_spreadsheet',self.book),('value_learning.ValueStore',self.store)):
            guard=patch(target,return_value=replacement);guard.start();self.addCleanup(guard.stop)
        guard=patch('pinecone_client.save_memory',side_effect=self.save_memory);guard.start();self.addCleanup(guard.stop)
        guard=patch('correction_jobs.deferred_enabled',return_value=False);guard.start();self.addCleanup(guard.stop)

    # 同期する検索文章とメタデータを記録する関数
    def save_memory(self,**kwargs):
        self.saved[(kwargs['user_id'],kwargs['memory_id'])]=copy.deepcopy(kwargs)

    # 保存済みベクトルの形式に合わせて検索結果を返す関数
    def search(self,uid,query,memory_type=None,**kwargs):
        return {'result':{'hits':[{'id':m['memory_id'],'fields':{'user_id':m['user_id'],'text':m['text'],**m['metadata']}}
            for m in self.saved.values() if m['user_id']==uid and m['memory_type']==memory_type]}}

    # 通常の共通保存関数を使って本人フィードバック付き訂正を保存する関数
    def persist(self,category,text='',suffix='0'):
        candidates=axis_data()
        candidates['participant_feedback']={'category':category,'text':text}
        chosen='主軸の意見3'
        cid=save_news_records(user_id='P1',session_id='session-'+suffix,news={'news_id':'n'+suffix,'title':'記事','summary':'概要'},
            opinion_candidates=candidates,prediction={'predicted_opinion_id':'4','predicted_opinion_text':'主軸の意見4'},
            response={'selected_opinion_id':'3','selected_opinion_text':chosen,'correction_text':''},
            review={'user_opinion':chosen,'difference_reason':'AI_ANALYSIS_DO_NOT_ADOPT'},final_opinion=chosen,
            final_reason=text,feedback_items=[])
        return cid

    # 原本を使う実RAG関数から予測プロンプトまで生成する関数
    def predict(self):
        with patch('value_rag.schema_enabled',return_value=True),patch('value_rag.search_memories',side_effect=self.search),patch.object(opinion_generator,'get_user',return_value={}),patch.object(opinion_generator,'call_llm',return_value=json.dumps({'predicted_opinion_id':3,'prediction_reason':'予測理由','inferred_tendencies':[]})) as llm:
            result=opinion_generator.predict_user_opinion('P1',{'title':'次の記事','summary':'次の概要'},axis_data())
        return result,llm.call_args.args[0]

    # 五分類が別々に保存され検索文章と予測へ到達することを検証する関数
    def test_all_categories_reach_storage_search_and_prediction(self):
        for i,category in enumerate(REASON_CATEGORIES):
            cid=self.persist(category,suffix=str(i))
            record=next(r for r in self.book.worksheet('corrections').get_all_records() if r['correction_id']==cid)
            self.assertEqual(json.loads(record['opinion_candidates_json'])['participant_feedback'],{'category':category,'text':''})
            projected=next(m for m in self.saved.values() if m['metadata'].get('correction_id')==cid)
            self.assertIn(category,projected['text'])
            self.assertEqual(projected['metadata']['participant_feedback_category'],category)
            self.assertNotIn('AI_ANALYSIS_DO_NOT_ADOPT',projected['text'])
        result,prompt=self.predict()
        for category in REASON_CATEGORIES:self.assertIn(category,prompt)
        self.assertIn('具体的な価値観や判断条件を創作しない',prompt)
        self.assertNotIn('AI_ANALYSIS_DO_NOT_ADOPT',prompt)
        self.assertEqual(self.store.rows('individual_values','P1'),[])
        self.assertEqual(collect_common_evidence(self.store,'P1'),{})
        self.assertEqual(result['inferred_tendencies'],[])

    # 明示補足を原文で保持し古いベクトルにも保存原本から補うことを検証する関数
    def test_free_text_and_legacy_vector_use_authoritative_feedback(self):
        cid=self.persist('状況によって判断が変わる','家族が使うときは安全性を優先したい。')
        for memory in self.saved.values():
            memory['text']='以前の検索文章'
            memory['metadata'].pop('participant_feedback_category',None)
            memory['metadata']['participant_feedback_text']='偽のベクトル側の補足'
        _,prompt=self.predict()
        self.assertIn('家族が使うときは安全性を優先したい。',prompt)
        self.assertNotIn('偽のベクトル側の補足',prompt)
        self.assertNotIn('AI_ANALYSIS_DO_NOT_ADOPT',prompt)
        self.assertEqual(feedback_by_correction(self.store,'P1')[cid]['text'],'家族が使うときは安全性を優先したい。')

    # 未選択を承認へ変換せず自由記述だけも利用できることを検証する関数
    def test_unselected_feedback_is_not_ai_approval(self):
        cid=self.persist(None)
        self.assertNotIn(cid,feedback_by_correction(self.store,'P1'))
        cid=self.persist(None,'本人が実際に書いた補足',suffix='text')
        self.assertEqual(feedback_by_correction(self.store,'P1')[cid],{'category':None,'text':'本人が実際に書いた補足'})
        _,prompt=self.predict()
        self.assertIn('本人が実際に書いた補足',prompt)
        self.assertIn('AI推測の承認ではない',prompt)
        self.assertEqual(self.store.rows('individual_values','P1'),[])

    # 別ユーザーと旧形式と壊れたJSONから本人のフィードバックを捏造しないことを検証する関数
    def test_other_user_and_legacy_json_are_ignored(self):
        sheet=self.book.worksheet('corrections')
        for uid,cid,content in (('P2','other',json.dumps({'participant_feedback':{'category':'その他','text':'他人の情報'}})),
            ('P1','legacy',json.dumps(axis_data())),('P1','broken','not-json')):
            row={k:'' for k in COLUMNS['corrections']};row.update(user_id=uid,correction_id=cid,opinion_candidates_json=content)
            sheet.append_row([row[k] for k in COLUMNS['corrections']])
        self.assertEqual(feedback_by_correction(self.store,'P1'),{})

    # 後続ジョブ方式でも保存原本から同期時に本人入力を取得することを検証する関数
    def test_deferred_projection_reads_feedback_after_save(self):
        with patch('correction_jobs.deferred_enabled',return_value=True),patch('correction_jobs.validate_deferred_configuration'),patch('correction_jobs.enqueue_revision',return_value={'deferred':True}):
            self.persist('重視することが違う','金額よりも安全性を優先したい。')
        self.assertFalse(self.saved)
        report=self.store.sync('P1')
        self.assertEqual(report['failed'],0)
        _,prompt=self.predict()
        self.assertIn('金額よりも安全性を優先したい。',prompt)


class ExperimentLearningFeedbackTests(unittest.TestCase):
    # 学習画面が共通差分生成へ候補を渡し本人入力を分離保存することを検証する関数
    def test_learning_review_and_feedback_contract(self):
        from streamlit.testing.v1 import AppTest
        script="""
import copy
from unittest.mock import MagicMock,patch
import streamlit as st
from experiment_ui import learning_ui
from test_opinion_structure import axis_data
st.session_state.setdefault('learning_data',{'news':{'news_id':'n','title':'記事','summary':'概要'},'candidates':axis_data(),
 'prediction':{'predicted_opinion_id':'4','predicted_opinion_text':'主軸の意見4','inferred_tendencies':[]},
 'response':{'selected_opinion_id':'3','selected_opinion_text':'主軸の意見3','correction_text':''}})
run={'user_id':'P1','experiment_id':'run'}
store=MagicMock()
store.learning_step.side_effect=lambda eid:{'data':copy.deepcopy(st.session_state.learning_data),'step':1,'revision':1}
def save(eid,item,data):
 st.session_state.learning_data=copy.deepcopy(data)
def review(*args,**kwargs):
 st.session_state.review_kwargs=copy.deepcopy(kwargs)
 return {'user_opinion':'主軸の意見3','difference_reason':'AI_DIFF_NOT_SHOWN'}
def finish(*args,**kwargs):
 st.session_state.finished_args=copy.deepcopy(args)
 st.session_state.finished_kwargs=copy.deepcopy(kwargs)
store.save_learning_draft.side_effect=save
store.finish_learning.side_effect=finish
with patch('review_generator.generate_review',side_effect=review),patch('database.get_speech_style',return_value={'preset_id':'neutral'}):
 learning_ui(store,run,{'phase':'learning','point':'T1','corrections':0})
"""
        app=AppTest.from_string(script,default_timeout=30).run()
        next(b for b in app.button if b.label=='確認用の意見を整理する').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['review_kwargs']['opinion_candidates'],axis_data())
        self.assertNotIn('AI_DIFF_NOT_SHOWN',' '.join(m.value for m in app.markdown))
        next(r for r in app.radio if r.label=='AIの予測とあなたの意見が違った理由は？').set_value('その他').run()
        next(t for t in app.text_area if t.label=='補足（任意）').set_value('実験で入力した補足').run()
        next(b for b in app.button if b.label=='訂正と評価を保存して次へ').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['finished_kwargs']['reason_category'],'その他')
        self.assertEqual(app.session_state['finished_args'][3],'実験で入力した補足')
        self.assertEqual(app.session_state['finished_args'][0]['user_id'],'P1')


if __name__=='__main__':unittest.main()
