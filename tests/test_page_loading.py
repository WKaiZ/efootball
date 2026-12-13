import asyncio
import contextlib
import io
import unittest
from unittest import mock

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from jersey_fetch import run, transfermarkt

ABORTED = "Page.goto: net::ERR_ABORTED at https://www.transfermarkt.com/-/rueckennummern/spieler/625082"
NAVIGATING = "Page.content: Unable to retrieve content because the page is navigating and changing the content."


class Page:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def _next(self):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def goto(self, url, **kwargs):
        return await self._next()

    async def content(self):
        return await self._next()

    async def wait_for_timeout(self, ms):
        pass

    def is_closed(self):
        return False


class NavigationTest(unittest.TestCase):
    def test_aborted_load_is_tried_again(self):
        page = Page(PlaywrightError(ABORTED), None)
        asyncio.run(transfermarkt.open_page(page, "https://example.test"))
        self.assertEqual(page.calls, 2)

    def test_content_is_read_again_after_the_page_moved(self):
        page = Page(PlaywrightError(NAVIGATING), "<html>ok</html>")
        self.assertEqual(asyncio.run(transfermarkt.page_html(page)), "<html>ok</html>")

    def test_gives_up_after_the_last_try(self):
        page = Page(*[PlaywrightError(ABORTED)] * transfermarkt.NAVIGATION_TRIES)
        with self.assertRaises(PlaywrightError):
            asyncio.run(transfermarkt.open_page(page, "https://example.test"))
        self.assertEqual(page.calls, transfermarkt.NAVIGATION_TRIES)

    def test_timeout_is_not_repeated(self):
        page = Page(PlaywrightTimeoutError("Timeout 120000ms exceeded"))
        with self.assertRaises(PlaywrightTimeoutError):
            asyncio.run(transfermarkt.open_page(page, "https://example.test"))
        self.assertEqual(page.calls, 1)


class ShirtNumbersPageTest(unittest.TestCase):
    def test_page_that_does_not_load_skips_the_player(self):
        for error in (PlaywrightError(ABORTED), PlaywrightTimeoutError("Timeout 120000ms exceeded")):
            with self.subTest(type(error).__name__), \
                    mock.patch.object(run, "fetch_transfermarkt_rueckennummern_html", side_effect=error), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                result = asyncio.run(run.fetch_numbers_for_player(None, "Haji Mnoga", 625082, None, use_cache=False))
                self.assertEqual(result, ([], False))
                self.assertIn("Skipping for now", out.getvalue())


if __name__ == "__main__":
    unittest.main()
