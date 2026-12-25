import asyncio
import contextlib
import io
import unittest
from unittest import mock

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from jersey_fetch import discovery, run, transfermarkt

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


class LastSearchTest(unittest.TestCase):
    CHECK = "<html><script src='https://x.awswaf.com/challenge.js'></script></html>"

    def search(self, html, interactive="1"):
        async def nothing(*args, **kwargs):
            return None

        async def browser(playwright, url):
            self.opened.append(url)
            return html

        self.opened = []
        with mock.patch.dict("os.environ", {"TRANSFERMARKT_INTERACTIVE": interactive}), \
                mock.patch.object(discovery, "wikidata_transfermarkt_player_id", nothing), \
                mock.patch.object(discovery, "transfermarkt_http_search_player_id", nothing), \
                mock.patch.object(discovery, "LOOKUP_ERRORS", []) as self.errors, \
                mock.patch.object(transfermarkt, "tm_pace", nothing), \
                mock.patch.object(transfermarkt, "TM_LAST", [0.0]), \
                mock.patch.object(transfermarkt, "try_transfermarkt_html_curl", lambda url, require_grid=False: None), \
                mock.patch.object(transfermarkt, "fetch_transfermarkt_html_browser", browser), \
                contextlib.redirect_stdout(io.StringIO()):
            return asyncio.run(discovery.get_transfermarkt_id("Mohammad Al Gharably", country_label="Egypt",
                                                              position_hint="Goalkeeper", espn=False))

    def test_the_search_page_opens_in_the_verification_browser(self):
        html = '<a href="/news">News</a><a href="/al-gharably/profil/spieler/742318">Al Gharably</a>'
        self.assertEqual(self.search(html), "742318")
        self.assertEqual(self.opened, ["https://www.transfermarkt.com/suche/spieler?query="
                                       "mohammad%20al%20gharably%20goalkeeper%20egypt"])

    def test_a_bot_check_stops_the_search(self):
        for interactive in ("1", ""):
            with self.subTest(interactive), self.assertRaises(transfermarkt.Blocked):
                self.search(self.CHECK, interactive)

    def test_a_page_that_does_not_load_is_an_error_and_not_a_missing_player(self):
        self.assertIsNone(self.search(None))
        self.assertEqual(self.errors, ["Transfermarkt search failed"])


if __name__ == "__main__":
    unittest.main()
