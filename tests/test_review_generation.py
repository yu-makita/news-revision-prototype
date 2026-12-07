"""選択文の完全保持と今回の補足だけによる統合を検証する。"""
import copy
import json
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
import review_generator as generator
from speech_style import PRESETS


class ReviewGenerationTests(unittest.TestCase):
    # 差分分析用の既存形式の予測データを作る関数
    def prediction(self):
        return {'predicted_opinion_id':'1','predicted_opinion_text':'予測だけの主張',
                'prediction_reason':'過去の記憶だけの情報','inferred_tendencies':['性格だけの情報']}

    # 空白も含め選択文を完全保持し話し方変換を呼ばないことを検証する関数
    def test_no_supplement_preserves_selected_text_exactly_for_all_styles(self):
        original='  条件を満たすなら賛成だが、今すぐは決めない。\n根拠はまだ十分ではない。  '
        for style in (None,*PRESETS):
            for supplement in ('',' \n\t '):
                with self.subTest(style=style,supplement=supplement), patch.object(generator,'call_llm',return_value=json.dumps({'difference_reason':'従来の分析'})) as llm, patch('speech_style.apply_speech_style') as convert:
                    result=generator.generate_review({'title':'記事'},'4',original,supplement,self.prediction(),speech_style_id=style)
                self.assertEqual(result['user_opinion'],original)
                self.assertEqual(result['difference_reason'],'従来の分析')
                llm.assert_called_once()
                self.assertTrue(llm.call_args.kwargs['json_mode'])
                self.assertEqual(llm.call_args.kwargs['thinking_level'],'medium')
                convert.assert_not_called()

    # 統合要求へ今回の二つの文章以外を渡さず保持指示を含めることを検証する関数
    def test_merge_uses_only_current_selection_and_supplement(self):
        selected='検証が終われば導入したいが、今は待つべきだ。'
        supplement='費用が高ければ、検証済みでも見送る。'
        merged='検証が終わるまでは待ち、終われば導入したいが、費用が高ければ見送る。'
        prediction=self.prediction()
        before=copy.deepcopy(prediction)
        prompts=[]
        for style in PRESETS:
            with patch.object(generator,'call_llm',side_effect=[merged,json.dumps({'difference_reason':'従来の分析'})]) as llm, patch('speech_style.apply_speech_style') as convert:
                result=generator.generate_review({'title':'記事だけの情報','profile':'本人情報だけの情報'},'4',selected,supplement,prediction,speech_style_id=style)
            self.assertEqual(result['user_opinion'],merged)
            self.assertEqual(llm.call_count,2)
            first,analysis=llm.call_args_list
            prompt=first.args[0]
            prompts.append(prompt)
            self.assertIn(selected,prompt)
            self.assertIn(supplement,prompt)
            for excluded in ('記事だけの情報','本人情報だけの情報','予測だけの主張','過去の記憶だけの情報','性格だけの情報',PRESETS[style][1]):
                self.assertNotIn(excluded,prompt)
            for rule in ('今回の','意見、理由、事実','主張・判断・ニュアンス','留保条件、確信の程度','補足を優先'):
                self.assertIn(rule,prompt)
            self.assertEqual(first.kwargs['thinking_level'],'minimal')
            self.assertIn(merged,analysis.args[0])
            self.assertIn(prediction['prediction_reason'],analysis.args[0])
            self.assertEqual(analysis.kwargs['thinking_level'],'medium')
            convert.assert_not_called()
        self.assertTrue(all(p==prompts[0] for p in prompts))
        self.assertEqual(prediction,before)

    # 該当する候補がない場合も自由記述を口調変換せず保持することを検証する関数
    def test_custom_opinion_is_not_rewritten(self):
        text='全候補とは異なる、本人が書いた意見。'
        with patch.object(generator,'call_llm',return_value=json.dumps({'difference_reason':'分析'})) as llm, patch('speech_style.apply_speech_style') as convert:
            result=generator.generate_review({},'none','',text,self.prediction(),speech_style_id='dialect')
        self.assertEqual(result['user_opinion'],text)
        llm.assert_called_once()
        convert.assert_not_called()

    # 統合結果が空なら確認文として使用せずエラーにすることを検証する関数
    def test_empty_merge_is_rejected_before_analysis(self):
        with patch.object(generator,'call_llm',return_value='  ') as llm:
            with self.assertRaises(RuntimeError):
                generator.generate_review({},'4','選択した意見','補足',self.prediction())
        llm.assert_called_once()


class AlternativeNumberTests(unittest.TestCase):
    # 共通の候補データを使ってユーザーまたは開発者の選択画面を作る関数
    def app(self, developer=False):
        script="""
import streamlit as st
from participant_ui import render_opinion_selector
from test_opinion_structure import axis_data
render_opinion_selector(axis_data(),'selection',developer=DEVELOPER)
""".replace('DEVELOPER',str(developer))
        app=AppTest.from_string(script,default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    # 別視点の番号表示と選択後のIDおよび本文の対応を検証する関数
    def test_alternative_numbers_labels_and_selection(self):
        app=self.app()
        self.assertTrue(any(e.label=='別の視点から選ぶ' for e in app.expander))
        self.assertFalse(app.expander[0].proto.expanded)
        for number in (8,9,10):
            key=f'participant_selection_{number}'
            self.assertIn(f'意見{number} · 視点{number}',app.button(key=key).label)
            self.assertIn(f'別の意見{number}',app.button(key=key).label)
            app.button(key=key).click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state['selection'],str(number))
            self.assertTrue(app.button(key=key).label.startswith('✓ 意見'+str(number)))
            self.assertTrue(any(f'意見{number} を選択中' in s.value for s in app.success))
        app.select_slider(key='selection_position').set_value(2).run()
        self.assertEqual(app.session_state['selection'],'10')

    # 開発者の一覧ラジオと既存の別視点表記を維持することを検証する関数
    def test_developer_radio_labels_unchanged(self):
        app=self.app(developer=True)
        radio=app.radio(key='selection_developer_radio')
        self.assertEqual(len(radio.options),11)
        self.assertTrue(radio.options[7].startswith('別視点 8【視点8】'))
        app.radio(key='selection_developer_radio').set_value('10').run()
        self.assertEqual(app.session_state['selection'],'10')
        self.assertFalse(app.select_slider)


if __name__=='__main__':unittest.main()
