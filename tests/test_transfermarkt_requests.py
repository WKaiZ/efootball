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


class ProfileClubTest(unittest.TestCase):
    HEAD = '<header><h1 class="data-header__headline-wrapper">William <strong>Martin</strong></h1>{}</header>'

    def test_a_player_without_a_club_is_not_a_failed_page(self):
        html = self.HEAD.format("")
        self.assertEqual(standard_numbers.parse_tm_club(html), "")
        with mock.patch.object(standard_numbers, "_save_club") as saved, \
                mock.patch.object(standard_numbers, "CLUB_FAILURES", []) as failures:
            for pid in ("1", "2", "3", "4"):
                self.assertEqual(standard_numbers._club_from_html(pid, html), "")
        self.assertEqual(failures, [])
        self.assertEqual(saved.call_count, 4)
        self.assertEqual(saved.call_args.args[2]["name"], "William Martin")

    def test_a_removed_profile_is_passed_over(self):
        html = "<html><head><title>Most valuable players | Transfermarkt</title></head><body></body></html>"
        with mock.patch.object(standard_numbers, "_save_club"), \
                mock.patch.object(standard_numbers, "CLUB_FAILURES", []) as failures:
            self.assertEqual(standard_numbers._club_from_html("314321", html), "")
        self.assertEqual(failures, [])
        card = {"id": "64929", "name": "Sim Sang-Min", "pos": "LB"}
        with mock.patch.object(standard_numbers, "known_position", lambda pid: None), \
                mock.patch.object(standard_numbers, "identity_facts", lambda card, pid: (None, "age 33 ? ?", None)):
            self.assertFalse(standard_numbers.judge(card, "Ulsan B", "314321", "", record=False)["ok"])

    def test_every_profile_field_can_be_saved(self):
        self.assertLessEqual(set(standard_numbers.PROFILE_KEYS), set(standard_numbers.cachedb.TM_CLUB_KEYS))

    def test_unreadable_pages_still_stop_the_run(self):
        moved = self.HEAD.format('<div class="data-header__club-info"><b>Some Club</b></div>')
        with mock.patch.object(standard_numbers, "CLUB_FAILURES", []):
            for pid, html in (("1", None), ("2", "<html>error</html>")):
                with self.assertRaises(standard_numbers.ClubLookupFailed):
                    standard_numbers._club_from_html(pid, html)
            with self.assertRaises(standard_numbers.Blocked):
                standard_numbers._club_from_html("3", moved)

    def test_the_club_is_read_from_the_header(self):
        html = self.HEAD.format('<span class="data-header__club"><a title="AS FAR Rabat" href="#">FAR</a></span>')
        self.assertEqual(standard_numbers.parse_tm_club(html), "AS FAR Rabat")


if __name__ == "__main__":
    unittest.main()
