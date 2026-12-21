"""操作対象の再検出。COPILOT_BRIDGE_TEST_CONTROLS=1 でローカル HTML の実ブラウザ試験も行う。"""

import os
import unittest
from unittest.mock import Mock
from urllib.parse import quote

from bridge.config import DEFAULT_SELECTORS
from bridge.controls import discover


class DiscoveryTests(unittest.TestCase):
    def test_only_stable_selectors(self):
        driver = Mock()
        driver.execute_script.return_value = {
            "elements": ["first", "last"], "configured": False, "learned": False,
            "selectors": ['button[id="reply-126"]', 'button[id="message-7b1c281f-3690-c6d5"]',
                          'button[aria-label="個人名"]', 'button[id="a"],button[id="b"]', 'p[id="reply"]',
                          'button[data-tid="new-copy-response"]'],
        }
        self.assertEqual(discover(driver, "copy_button", "#old", 'button[id="any"],*'),
                         (["first", "last"], "discovered", 'button[data-tid="new-copy-response"]'))
        self.assertEqual(driver.execute_script.call_args.args[-1], "")

    def test_missing_and_ambiguous(self):
        driver = Mock()
        driver.execute_script.return_value = {"elements": []}
        self.assertEqual(discover(driver, "response", ""), ([], "missing", ""))
        driver.execute_script.return_value = {"elements": [1, 2]}
        for role in ("model_button", "stop_button"):
            self.assertEqual(discover(driver, role, ""), ([], "ambiguous", ""))
        with self.assertRaises(ValueError):
            discover(driver, "delete_menu_item", "*")


@unittest.skipUnless(os.environ.get("COPILOT_BRIDGE_TEST_CONTROLS") == "1", "実ブラウザ試験は任意")
class BrowserDiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        from selenium.webdriver.edge.service import Service

        options = webdriver.EdgeOptions()
        options.add_argument("--headless=new")
        cls.driver = webdriver.Edge(service=Service(os.environ.get("COPILOT_BRIDGE_TEST_DRIVER")), options=options)
        cls.addClassCleanup(cls.driver.quit)

    def page(self, html):
        self.driver.get("data:text/html;charset=utf-8," + quote(html))

    def find(self, role, learned=""):
        return discover(self.driver, role, DEFAULT_SELECTORS[role], learned)

    def test_copy_revalidates_learned_and_configured(self):
        self.page("""
            <div data-message-author-role="user"><button aria-label="応答のコピー">user</button></div>
            <article class="assistant-message">
              <pre><button aria-label="応答のコピー">code</button></pre>
              <button aria-label="応答のコピー">first</button>
              <button data-testid="new-copy-response" aria-label="回答をコピー">last</button>
              <button data-testid="new-copy-response" aria-label="コピー">generic</button>
              <button aria-label="Copy code">code</button>
              <button aria-label="Copy response" hidden>hidden</button>
            </article>""")
        items, source, selector = self.find("copy_button")
        self.assertEqual([e.text for e in items], ["first", "last"])
        self.assertEqual((source, selector), ("discovered", 'button[data-testid="new-copy-response"]'))
        self.assertEqual(self.find("copy_button", selector)[1], "learned")
        self.page('<div class="user-message"><button data-testid="new-copy-response" '
                  'aria-label="Copy response">mine</button></div>')
        self.assertEqual(self.find("copy_button", selector), ([], "missing", ""))

    def test_renamed_copy_needs_strong_id_and_assistant_area(self):
        self.page("""
            <button data-testid="CopyButtonTestId" aria-label="回答を複製">outside</button>
            <article data-author="assistant">
              <button data-testid="CopyButtonTestId" aria-label="回答を複製">renamed</button>
              <button data-automation-id="new-copy-response" aria-label="クリップボードに保存">alternate</button>
              <button data-testid="CopyButtonTestId" aria-label="コピー">generic</button>
              <button data-testid="CopyButtonTestId" aria-label="リンクをクリップボードに保存">link</button>
              <button data-testid="CopyButtonTestId" aria-label="回答を削除">danger</button>
              <button data-testid="CopyButton" aria-label="回答を複製">weak</button>
            </article>""")
        items, source, selector = self.find("copy_button", 'button[data-testid="CopyButtonTestId"]')
        self.assertEqual([e.text for e in items], ["renamed", "alternate"])
        self.assertEqual((source, selector), ("discovered", 'button[data-automation-id="new-copy-response"]'))

    def test_response_requires_assistant(self):
        self.page("""
            <div data-testid="chat-message-content">unknown</div>
            <div class="user"><div data-testid="chat-message-content">question</div></div>
            <div class="assistant-message"><div data-testid="chat-message-content">first</div>
              <div role="toolbar"><button aria-label="応答のコピー">copy</button></div></div>
            <section data-testid="assistant-response-content">middle</section>
            <article data-author="assistant"><div data-tid="answer-content">last</div>
              <button aria-label="Copy answer">copy</button></article>""")
        items, source, selector = self.find("response")
        self.assertEqual([e.text for e in items], ["first", "middle", "last"])
        self.assertEqual((source, selector), ("discovered", 'div[data-tid="answer-content"]'))
        self.assertEqual(self.find("response", selector)[1], "learned")

    def test_single_buttons_and_xpath(self):
        self.page("""
            <button aria-label="Auto、モデル セレクター">Auto</button>
            <button aria-label="生成を停止" data-testid="new-stop-generation">stop</button>
            <button aria-label="停止">unrelated</button>
            <button aria-label="Stop generating" disabled>disabled</button>""")
        self.assertEqual(self.find("model_button")[1], "configured")
        self.assertEqual(self.find("stop_button")[1:], ("discovered", 'button[data-testid="new-stop-generation"]'))
        self.page('<button aria-label="Select model">one</button><button aria-label="モデルを選択">two</button>')
        self.assertEqual(self.find("model_button"), ([], "ambiguous", ""))
