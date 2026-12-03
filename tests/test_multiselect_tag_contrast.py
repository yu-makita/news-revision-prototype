import re
import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup
from ui_common import inject_custom_css


class MultiselectTagContrastTests(unittest.TestCase):
    def test_tag_style_matches_current_markup_and_not_unselected_text(self):
        # Streamlit 1.64 tags use data-tag, not the former BaseWeb tag attribute.
        document=BeautifulSoup('''
        <div data-testid="stMultiSelect">
          <span role="group" aria-label="Selected values">
            <span data-tag="" aria-label="スポーツ">
              <span title="スポーツ">スポーツ</span>
              <button aria-label="Remove スポーツ"><svg></svg></button>
            </span>
          </span>
          <input aria-label="興味のある分野"/>
        </div>
        <div data-testid="stMultiSelectDropdown"><span>国内</span></div>
        ''','html.parser')
        with patch('ui_common.st.markdown') as markdown:
            inject_custom_css()
        css='\n'.join(call.args[0] for call in markdown.call_args_list)
        css=re.sub(r'/\*.*?\*/','',css,flags=re.S)
        foreground=set();background=set()
        for selectors,body in re.findall(r'([^{}]+)\{([^{}]*)\}',css):
            if '[data-tag]' not in selectors and '[data-baseweb="tag"]' not in selectors:
                continue
            matches=document.select(selectors.strip())
            if re.search(r'(?<!-)\bcolor\s*:\s*#FFFFFF\s*!important',body):
                foreground.update(id(element) for element in matches)
            if 'background-color: #4F46E5 !important' in body:
                background.update(id(element) for element in matches)
        self.assertIn(id(document.select_one('[data-tag]')),background)
        for selector in ('[data-tag]','[data-tag] [title]','[data-tag] button','[data-tag] svg'):
            self.assertIn(id(document.select_one(selector)),foreground)
        self.assertNotIn(id(document.select_one('input')),foreground)
        self.assertNotIn(id(document.select_one('[data-testid="stMultiSelectDropdown"] span')),foreground)


if __name__=='__main__':unittest.main()
