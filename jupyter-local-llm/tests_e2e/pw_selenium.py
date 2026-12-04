"""Playwright の Chromium を、Selenium の WebDriver と同じ呼び方で操作する小さな橋渡し（試験用）。

``m365_edge.ResearcherSession`` が使う範囲（find_elements / execute_script / click / send_keys /
switch_to.window・frame・default_content / window_handles / save_screenshot など）だけを持つ。
msedgedriver・chromedriver が無い環境（CI・この開発環境）でも、画面の中で動く JS・入力・iframe・
回答の読み取りを、本物のブラウザで確かめるために使う。
"""

from __future__ import annotations

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

_MODS = {Keys.CONTROL: "Control", Keys.SHIFT: "Shift", Keys.ALT: "Alt", Keys.COMMAND: "Meta"}
_SPECIAL = {Keys.ENTER: "Enter", Keys.RETURN: "Enter", Keys.BACKSPACE: "Backspace",
            Keys.TAB: "Tab", Keys.ESCAPE: "Escape", Keys.DELETE: "Delete"}


def _selector(by: str, value: str) -> str:
    if by == By.ID:
        return f"[id='{value}']"
    if by == By.XPATH:
        return f"xpath={value}"
    if by == By.CSS_SELECTOR:
        return f"css={value}"
    raise ValueError(f"未対応の By: {by}")


class PWElement:
    def __init__(self, drv: PWDriver, handle):
        self.drv, self.h = drv, handle

    def __eq__(self, other):
        return isinstance(other, PWElement) and self.h == other.h

    def __hash__(self):
        return id(self.h)

    def click(self):
        self.h.click(timeout=5000)

    def send_keys(self, *keys):
        mods: list[str] = []
        for k in keys:
            if k in _MODS:
                mods.append(_MODS[k])
            elif k in _SPECIAL:
                self.h.press("+".join(mods + [_SPECIAL[k]]))
                mods = []
            elif mods:
                for ch in k:
                    self.h.press("+".join(mods + [ch]))
                mods = []
            else:
                self.h.type(k)

    def is_displayed(self):
        return self.h.is_visible()

    def is_enabled(self):
        return self.h.is_enabled()

    def get_attribute(self, name):
        return self.h.get_attribute(name)

    @property
    def text(self):
        return self.h.inner_text()

    def find_elements(self, by, value):
        return [PWElement(self.drv, h) for h in self.h.query_selector_all(_selector(by, value))]


class _SwitchTo:
    def __init__(self, drv: PWDriver):
        self.drv = drv

    def window(self, handle):
        for p in self.drv.ctx.pages:
            if self.drv._handle(p) == handle:
                self.drv.page = p
                self.drv.frame = p.main_frame
                return
        raise RuntimeError("no such window")

    def default_content(self):
        self.drv.frame = self.drv.page.main_frame

    def frame(self, el: PWElement):
        fr = el.h.content_frame()
        if fr is None:
            raise RuntimeError("not a frame")
        self.drv.frame = fr


class PWDriver:
    def __init__(self, browser):
        self.browser = browser
        self.ctx = browser.new_context(viewport={"width": 1280, "height": 860})
        self.page = self.ctx.new_page()
        self.frame = self.page.main_frame
        self.switch_to = _SwitchTo(self)
        self.capabilities = {"browserVersion": browser.version,
                             "msedge": {"msedgedriverVersion": browser.version + " (playwright)"}}

    @staticmethod
    def _handle(page) -> str:
        return f"pw-{id(page)}"

    @property
    def window_handles(self):
        return [self._handle(p) for p in self.ctx.pages]

    @property
    def current_window_handle(self):
        return self._handle(self.page)

    @property
    def current_url(self):
        return self.page.url

    @property
    def title(self):
        return self.page.title()

    def get(self, url):
        self.page.goto(url)
        self.frame = self.page.main_frame

    def refresh(self):
        self.page.reload()
        self.frame = self.page.main_frame

    def find_elements(self, by, value):
        return [PWElement(self, h) for h in self.frame.query_selector_all(_selector(by, value))]

    def find_element(self, by, value):
        found = self.find_elements(by, value)
        if not found:
            from selenium.common.exceptions import NoSuchElementException

            raise NoSuchElementException(value)
        return found[0]

    def execute_script(self, script, *args):
        fn = "(args) => (function () {" + script + "\n}).apply(null, args)"
        res = self.frame.evaluate_handle(fn, [a.h if isinstance(a, PWElement) else a for a in args])
        return self._convert(res)

    def _convert(self, h):
        el = h.as_element()
        if el is not None:
            return PWElement(self, el)
        kind = h.evaluate("v => v === null || v === undefined ? 'null' : "
                          "(Array.isArray(v) ? 'array' : typeof v)")
        if kind == "object":
            return {k: self._convert(v) for k, v in h.get_properties().items()}
        if kind == "array":
            props = h.get_properties()
            return [self._convert(props[str(i)]) for i in range(len(props)) if str(i) in props]
        if kind == "null":
            return None
        return h.json_value()

    def save_screenshot(self, path):
        self.page.screenshot(path=path)
        return True

    def quit(self):
        self.ctx.close()
