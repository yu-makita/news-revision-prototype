import unittest
from streamlit.testing.v1 import AppTest
from research_data import keyword_pattern


class TableControlTests(unittest.TestCase):
    def test_keywords_are_literal_substrings(self):
        self.assertEqual(keyword_pattern('  a%_!  '),'%a!%!_!!%')
        self.assertIsNone(keyword_pattern(' '))
        with self.assertRaises(ValueError): keyword_pattern('x'*201)

    def test_filters_page_navigation_size_reset_and_boundaries(self):
        app=AppTest.from_string('''
import streamlit as st
from admin_table_controls import toolbar,page_state,footer
filters,download=toolbar('test',kinds=['ニュース選択','対話訂正'])
page,size=page_state('test',filters)
total=57 if not filters['keyword'] else 3
pages=max(1,(total+size-1)//size)
page=min(page,pages)
st.session_state['query']=[filters,page,size]
download.download_button('CSV',b'example',file_name='test.csv')
footer('test',{'total':total,'page':page,'pages':pages},size)
''',default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.button(key='test_first').disabled)
        self.assertTrue(app.button(key='test_previous').disabled)
        app.selectbox(key='test_kind').set_value('対話訂正').run()
        app.button(key='test_next').click().run()
        self.assertEqual(app.session_state['query'][1],2)
        self.assertEqual(app.session_state['query'][0]['kinds'],['対話訂正'])
        app.button(key='test_last').click().run()
        self.assertEqual(app.session_state['query'][1],3)
        self.assertTrue(app.button(key='test_next').disabled)
        self.assertTrue(app.button(key='test_last').disabled)
        app.selectbox(key='test_size').set_value(50).run()
        self.assertEqual(app.session_state['query'][1:], [1,50])
        app.button(key='test_next').click().run()
        app.text_input(key='test_keyword').set_value('検索語').run()
        self.assertEqual(app.session_state['query'][1],1)
        self.assertTrue(any('1–3 / 全3件' in c.value for c in app.caption))
        self.assertTrue(app.get('download_button'))

    def test_empty_results_disable_navigation_and_filters_reset_page(self):
        app=AppTest.from_string('''
import streamlit as st
from admin_table_controls import toolbar,page_state,footer
filters,_=toolbar('empty')
page,size=page_state('empty',filters)
footer('empty',{'total':0,'page':1,'pages':1},size)
''',default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertTrue(any('0–0 / 全0件' in c.value for c in app.caption))
        for suffix in ('first','previous','next','last'):
            self.assertTrue(app.button(key='empty_'+suffix).disabled)
