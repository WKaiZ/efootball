import unittest
from unittest import mock

import efootball_build as build
import tmfetch

IMG = "https://img.a.transfermarkt.technology/portrait/big/"


def player(tid, url=None):
    return {"id": tid, "portraitUrl": url} if url else {"id": tid}


class SitePhotosTest(unittest.TestCase):
    def backfill(self, tids, answers, pages=(), null=None):
        cache = {"transfermarkt": {}, "tm_null": dict(null or {}), "tm_err": {}}
        players = [("testland", {"tm_id": tid, "name": tid, "days": 1}) for tid in tids]
        with mock.patch.object(tmfetch, "api_json", side_effect=answers) as api, \
                mock.patch.object(tmfetch, "resolve_portrait", side_effect=pages) as page, \
                mock.patch.object(build, "TM_BLOCKED_WAIT", 0), \
                mock.patch.object(build, "save_cache") as save, \
                mock.patch.object(build, "log"):
            build._backfill_transfermarkt(players, cache)
        save.assert_called_once()
        return cache, api.call_count, [call.args[0] for call in page.call_args_list]

    def test_api_settles_photos_without_reading_pages(self):
        cache, calls, pages = self.backfill(["1", "2"], [[player("1", IMG + "1-99.jpg"), player("2")]], null={"2": 1})
        self.assertEqual(cache["transfermarkt"], {"1": IMG + "1-99.jpg"})
        self.assertEqual(cache["tm_null"], {"2": 2})
        self.assertEqual((calls, pages), (1, []))

    def test_every_batch_is_asked(self):
        tids = [str(i) for i in range(1, 251)]
        answers = [[player(t, f"{IMG}{t}-9.jpg") for t in tids[i:i + 100]] for i in (0, 100, 200)]
        cache, calls, pages = self.backfill(tids, answers)
        self.assertEqual(set(cache["transfermarkt"]), set(tids))
        self.assertEqual((calls, pages), (3, []))

    def test_pages_are_read_for_players_the_api_leaves_out(self):
        cache, _, pages = self.backfill(["1", "2"], [[player("1", IMG + "1-99.jpg")]], [IMG + "2-5.png"])
        self.assertEqual(pages, ["2"])
        self.assertEqual(cache["transfermarkt"], {"1": IMG + "1-99.jpg", "2": IMG + "2-5.png"})

    def test_a_blocked_api_and_page_count_nothing(self):
        blocked = tmfetch.Blocked("no answer")
        cache, _, pages = self.backfill(["1"], [blocked], [blocked] * (build.TM_BLOCKED_RETRIES + 1))
        self.assertEqual(cache, {"transfermarkt": {}, "tm_null": {}, "tm_err": {}})
        self.assertEqual(set(pages), {"1"})

    def test_an_unknown_photo_address_is_not_taken_as_no_photo(self):
        with mock.patch.object(tmfetch, "api_json", return_value=[
                player("1", "https://example.test/new/1.webp"), player("2", IMG + "default.jpg")]):
            self.assertEqual(tmfetch.api_portraits(["1", "2"]), {"2": None})


if __name__ == "__main__":
    unittest.main()
