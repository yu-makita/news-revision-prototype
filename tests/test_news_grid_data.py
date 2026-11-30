import unittest

from pages.home_page import select_balanced_10_news, TARGET_CATEGORIES


class NewsGridDataTests(unittest.TestCase):
    def test_user_nine_keeps_all_categories_and_default_ten_is_compatible(self):
        news = [{"news_id": str(i), "category": category, "batch_date": "2026-11-30"}
                for i, category in enumerate(TARGET_CATEGORIES)]
        news.append({"news_id": "extra", "category": TARGET_CATEGORIES[0], "batch_date": "2026-11-30"})
        user_items = select_balanced_10_news(news, set(), target_count=9)
        self.assertEqual(len(user_items), 9)
        self.assertEqual({n["category"] for n in user_items}, set(TARGET_CATEGORIES))
        self.assertEqual(len(select_balanced_10_news(news, set())), 10)

    def test_user_nine_excludes_read_articles_and_fills_missing_categories(self):
        news = [{"news_id": str(i), "category": "国内", "batch_date": "2026-11-30"} for i in range(12)]
        items = select_balanced_10_news(news, {"0", "1"}, target_count=9)
        self.assertEqual(len(items), 9)
        self.assertFalse({"0", "1"} & {n["news_id"] for n in items})


if __name__ == "__main__":
    unittest.main()
