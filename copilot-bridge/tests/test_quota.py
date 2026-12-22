"""実アカウントには接続せず、ローカルの HTML で日次上限の判定を確認する。"""

import os
import unittest
from urllib.parse import quote

from bridge.quota import QUOTA_JS


@unittest.skipUnless(os.environ.get("COPILOT_BRIDGE_TEST_CONTROLS") == "1", "実ブラウザ試験は任意")
class QuotaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        from selenium.webdriver.edge.service import Service

        options = webdriver.EdgeOptions()
        options.add_argument("--headless=new")
        cls.driver = webdriver.Edge(service=Service(os.environ.get("COPILOT_BRIDGE_TEST_DRIVER")), options=options)
        cls.addClassCleanup(cls.driver.quit)

    def check(self, html):
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        return self.driver.execute_script(QUOTA_JS)

    def test_banner_time_preferred_over_tooltip(self):
        result = self.check("""
            <div role="tooltip" id="msa-metering-composer-tooltip_r_1h_">1 日のチャット制限に達しました。</div>
            <section><span aria-hidden="true">★</span><div role="heading">１ 日の上限に達しました</div>
              今すぐ使用量を増やすか、午前９：００ にもう一度ご確認ください</section>
            <article>午後3:00 にもう一度ご確認ください</article>""")
        self.assertEqual(result, {"state": "usage_limit", "retry": "午前9:00"})

    def test_combined_chat_usage_limit(self):
        result = self.check("""
            <section><h2>1日のチャット利用上限に達しました。</h2>
            <p>午前9:00 にもう一度ご確認ください。</p></section>""")
        self.assertEqual(result, {"state": "usage_limit", "retry": "午前9:00"})
        self.assertIsNone(self.check("<article><h2>1日のチャット利用上限に達しました。</h2></article>"))

    def test_no_time_from_unrelated_content(self):
        result = self.check("""
            <section><h2>1日の上限に達しました</h2></section>
            <aside>午前10:00 にもう一度ご確認ください</aside>""")
        self.assertEqual(result, {"state": "usage_limit", "retry": ""})

    def test_english_notice(self):
        result = self.check("<div role='alert'>You’ve reached your daily chat limit. Check back at 9:00 AM.</div>")
        self.assertEqual(result, {"state": "usage_limit", "retry": "9:00 AM"})

    def test_hidden_draft_and_history(self):
        for parent in ("div hidden", "div style='opacity:0'", "div aria-hidden='true'", "pre", "blockquote",
                       "div contenteditable='true'", "div role='textbox'", "div data-message-author-role='user'",
                       "div data-tid='chat-message-content'", "div class='markdown'", "article", "nav"):
            with self.subTest(parent=parent):
                html = f"<{parent}><h2>1 日の上限に達しました</h2>午前9:00 にもう一度ご確認ください</{parent.split()[0]}>"
                self.assertIsNone(self.check(html))

    def test_other_limits_and_plain_text(self):
        self.assertIsNone(self.check("""
            <div role="alert">1 日の上限に近づいています</div>
            <div role="status">ファイルの上限に達しました</div>
            <p>1 日のチャット制限に達しました。</p>
            <h2>Daily file limit reached</h2>
            <h2>What is my daily chat limit?</h2>"""))
