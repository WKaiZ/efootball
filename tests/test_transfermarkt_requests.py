import unittest
from unittest import mock

import standard_numbers
from jersey_fetch import transfermarkt


class NoDriver:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


class ProfileFetchTest(unittest.TestCase):
    def fetch(self, curl_html):
        calls = []

        def curl(url, require_grid=False):
            calls.append("curl")
            return curl_html

        async def browser(playwright, url):
            calls.append("browser")
            return "<html>browser</html>"

        fetches = standard_numbers.STATS["tm_club_fetches"]
        with mock.patch.object(transfermarkt, "try_transfermarkt_html_curl", curl), \
                mock.patch.object(transfermarkt, "fetch_transfermarkt_html_browser", browser), \
                mock.patch.object(standard_numbers, "tm_pace_sync", lambda: None), \
                mock.patch("playwright.async_api.async_playwright", NoDriver), \
                mock.patch.object(standard_numbers, "_club_from_html", lambda pid, html: html):
            html = standard_numbers._fetch_club_sync("123")
        return html, calls, standard_numbers.STATS["tm_club_fetches"] - fetches

    def test_failed_curl_falls_back_to_one_browser_fetch_without_a_second_curl(self):
        html, calls, fetches = self.fetch(None)
        self.assertEqual(calls, ["curl", "browser"])
        self.assertEqual(html, "<html>browser</html>")
        self.assertEqual(fetches, 1)

    def test_successful_curl_does_not_start_the_browser(self):
        html, calls, fetches = self.fetch("<html>curl</html>")
        self.assertEqual(calls, ["curl"])
        self.assertEqual(html, "<html>curl</html>")
        self.assertEqual(fetches, 1)


if __name__ == "__main__":
    unittest.main()
