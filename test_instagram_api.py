"""モックのみのテスト。実アカウントへは一切接続しない。"""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import instagram_api as ia


def make_client():
    c = MagicMock()
    c.user_id = 111
    c.uuid = "uuid-1"
    c.private_request.return_value = {"status": "ok"}
    note = SimpleNamespace(id=17948199930403701, text="hi",
                           user=SimpleNamespace(pk=222, username="someone"))
    c.get_notes.return_value = [note]
    return c


class TestNotes(unittest.TestCase):
    def setUp(self):
        self.c = make_client()
        self.api = ia.InstagramAPI(self.c)

    def test_list(self):
        self.assertEqual(len(self.api.notes_list()), 1)

    def test_like_endpoint(self):
        self.api.note_like("17948199930403701")
        args, kwargs = self.c.private_request.call_args
        self.assertEqual(args[0], "notes/create_emoji_reaction/")
        self.assertEqual(kwargs["data"]["emoji"], ia.HEART_EMOJI)

    def test_unlike_endpoint(self):
        self.api.note_unlike("17948199930403701")
        self.assertEqual(self.c.private_request.call_args[0][0],
                         "notes/delete_emoji_reaction/")

    def test_reactions_endpoint(self):
        self.api.note_reactions("17948199930403701")
        self.assertEqual(self.c.private_request.call_args[0][0],
                         "notes/get_emoji_reactions/")

    def test_create_delete(self):
        self.api.note_create("hello")
        self.c.create_note.assert_called_once()
        self.api.note_delete("17948199930403701")
        self.c.delete_note.assert_called_once_with(17948199930403701)

    def test_music(self):
        self.c.search_music.return_value = [SimpleNamespace(id="t1")]
        tracks = self.api.music_search("song")
        self.api.note_create_music(tracks[0], "text")
        self.c.create_music_note.assert_called_once()

    def test_invalid_id(self):
        with self.assertRaises(ia.UsageError):
            self.api.note_like("abc")

    def test_api_failure_not_success(self):
        self.c.private_request.return_value = {"status": "fail"}
        with self.assertRaises(ia.ApiError):
            self.api.note_like("17948199930403701")


class TestDM(unittest.TestCase):
    def setUp(self):
        self.c = make_client()
        self.api = ia.InstagramAPI(self.c)

    def test_send_requires_target(self):
        with self.assertRaises(ia.UsageError):
            self.api.dm_send("hi")

    def test_send(self):
        self.api.dm_send("hi", user_ids=[123])
        self.c.direct_send.assert_called_once()

    def test_react_seen_search(self):
        self.api.dm_react("10", "20")
        self.c.direct_send_reaction.assert_called_once()
        self.api.dm_seen("10")
        self.c.direct_send_seen.assert_called_once_with(10)
        self.api.dm_search("q")
        self.c.direct_search.assert_called_once()
        self.api.dm_message_search("q")
        self.c.direct_message_search.assert_called_once()


class TestStoryMediaUser(unittest.TestCase):
    def setUp(self):
        self.c = make_client()
        self.api = ia.InstagramAPI(self.c)

    def test_story(self):
        self.api.story_like("12345")
        self.c.story_like.assert_called_once()
        self.api.story_seen(["12345", "67890"])
        self.c.story_seen.assert_called_once_with([12345, 67890])

    def test_story_upload_missing_file(self):
        with self.assertRaises(ia.UsageError):
            self.api.story_upload_photo(Path("/nonexistent/x.jpg"))

    def test_media(self):
        self.api.media_like("12345")
        self.api.media_comment("12345", "nice")
        self.api.media_save("12345")
        self.c.media_like.assert_called_once()
        self.c.media_comment.assert_called_once()
        self.c.media_save.assert_called_once()

    def test_user(self):
        self.api.user_follow("12345")
        self.api.user_unfollow("12345")
        self.api.user_search("q")
        self.c.user_follow.assert_called_once()
        self.c.user_unfollow.assert_called_once()

    def test_feed_explore_notifications_profile(self):
        self.api.feed(); self.api.explore(); self.api.notifications()
        self.api.profile_set_bio("bio")
        self.c.get_timeline_feed.assert_called_once()
        self.c.explore_page.assert_called_once()
        self.c.news_inbox_v1.assert_called_once()

    def test_profile_edit_rejects_unknown(self):
        with self.assertRaises(ia.UsageError):
            self.api.profile_edit(unknown_field="x")


class TestErrorClassification(unittest.TestCase):
    def test_rate_limit(self):
        c = make_client()
        c.media_like.side_effect = Exception("429 please_wait_a_few_minutes")
        with self.assertRaises(ia.RateLimitError):
            ia.InstagramAPI(c).media_like("12345")

    def test_network(self):
        c = make_client()
        c.user_follow.side_effect = ConnectionError("connection reset")
        with self.assertRaises(ia.NetworkError):
            ia.InstagramAPI(c).user_follow("12345")

    def test_false_is_failure(self):
        c = make_client()
        c.media_like.return_value = False
        with self.assertRaises(ia.ApiError):
            ia.InstagramAPI(c).media_like("12345")


class TestCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = str(Path(self.tmp.name) / "state.json")
        self.session = str(Path(self.tmp.name) / "session.json")
        self.c = make_client()
        self.factory = lambda session: ia.InstagramAPI(self.c)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv, input_fn=lambda prompt: "y"):
        return ia.main(["--state", self.state, "--session", self.session] + argv,
                       api_factory=self.factory, input_fn=input_fn)

    def test_status_no_login(self):
        self.assertEqual(self.run_cli(["status"]), 0)

    def test_dry_run_no_send(self):
        self.assertEqual(self.run_cli(["notes-like", "17948199930403701", "--dry-run"]), 0)
        self.c.private_request.assert_not_called()

    def test_confirm_no(self):
        self.assertEqual(self.run_cli(["media-like", "12345"],
                                      input_fn=lambda prompt: "n"), 0)
        self.c.media_like.assert_not_called()

    def test_confirm_eof(self):
        def eof(prompt):
            raise EOFError
        self.assertEqual(self.run_cli(["media-like", "12345"], input_fn=eof), 0)
        self.c.media_like.assert_not_called()

    def test_yes_executes(self):
        self.assertEqual(self.run_cli(["media-like", "12345", "--yes"]), 0)
        self.c.media_like.assert_called_once()

    def test_note_like_records_state(self):
        self.assertEqual(self.run_cli(["notes-like", "17948199930403701", "--yes"]), 0)
        data = json.loads(Path(self.state).read_text())
        self.assertIn("17948199930403701", data["liked"])
        self.assertEqual(oct(Path(self.state).stat().st_mode)[-3:], "600")

    def test_invalid_id_before_login(self):
        called = []
        rc = ia.main(["--state", self.state, "--session", self.session,
                      "media-like", "abc", "--yes"],
                     api_factory=lambda s: called.append(1))
        self.assertEqual(rc, ia.EXIT_USAGE)
        self.assertEqual(called, [])

    def test_readonly_no_confirm(self):
        self.c.direct_threads.return_value = []
        self.assertEqual(self.run_cli(["dm-threads"]), 0)

    def test_global_args_after_command(self):
        rc = ia.main(["status", "--state", self.state, "--session", self.session],
                     api_factory=self.factory)
        self.assertEqual(rc, 0)


class TestInstants(unittest.TestCase):
    def setUp(self):
        self.c = make_client()
        self.api = ia.InstagramAPI(self.c)

    def test_list_graphql(self):
        self.c.private_graphql_www_request.return_value = {
            "data": {"xdt_get_quick_snaps": {
                "items_ordered_by_time": [{"id": "123_456"}],
                "is_hidden": False}}}
        feed = self.api.instants_list()
        self.assertEqual(len(feed["items_ordered_by_time"]), 1)
        kwargs = self.c.private_graphql_www_request.call_args.kwargs
        self.assertEqual(kwargs["friendly_name"],
                         "IGQuickSnapGetQuickSnapsQuery")
        self.assertEqual(kwargs["variables"], {"request": {}})
        self.assertEqual(kwargs["extra_headers"]["X-IG-App-ID"],
                         ia.INSTANTS_APP_ID)

    def test_list_errors_not_success(self):
        self.c.private_graphql_www_request.return_value = {
            "errors": [{"message": "bad"}]}
        with self.assertRaises(ia.ApiError):
            self.api.instants_list()

    def test_list_missing_field(self):
        self.c.private_graphql_www_request.return_value = {"data": {}}
        with self.assertRaises(ia.ApiError):
            self.api.instants_list()

    def test_list_doc_id_current_and_fallback(self):
        ok = {"data": {"xdt_get_quick_snaps": {"items_ordered_by_time": []}}}
        self.c.private_graphql_www_request.side_effect = [
            {"errors": [{"message": "Failed to resolve client_doc_id"}]}, ok]
        self.api.instants_list()
        ids = [c.kwargs["client_doc_id"] for c in
               self.c.private_graphql_www_request.call_args_list]
        self.assertEqual(ids, list(ia.INSTANTS_FEED_CLIENT_DOC_ID_CANDIDATES[:2]))
        self.assertEqual(ia.INSTANTS_FEED_CLIENT_DOC_ID,
                         "137791389012854211040788083539")

    def test_list_doc_id_all_unresolvable(self):
        self.c.private_graphql_www_request.return_value = {
            "errors": [{"message": "Failed to resolve client_doc_id"}]}
        with self.assertRaises(ia.ApiError):
            self.api.instants_list()
        self.assertEqual(self.c.private_graphql_www_request.call_count,
                         len(ia.INSTANTS_FEED_CLIENT_DOC_ID_CANDIDATES))

    def test_history(self):
        self.c.quicksnap_history.return_value = {"edges": [], "page_info": {}}
        self.api.instants_history(20)
        self.c.quicksnap_history.assert_called_once_with(20, None)
        with self.assertRaises(ia.UsageError):
            self.api.instants_history(0)

    def test_send_audience_mapping(self):
        self.c.quicksnap_send.return_value = {"status": "ok"}
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.jpg"; p.write_bytes(b"x")
            self.api.instants_send(p, "close_friends")
            self.assertEqual(self.c.quicksnap_send.call_args[0][1], "besties")
            self.api.instants_send(p, "mutuals")
            self.assertEqual(self.c.quicksnap_send.call_args[0][1],
                             "mutual_followers")

    def test_send_rejects_bad_audience_and_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.jpg"; p.write_bytes(b"x")
            with self.assertRaises(ia.UsageError):
                self.api.instants_send(p, "everyone")
        with self.assertRaises(ia.UsageError):
            self.api.instants_send(Path("/nonexistent/a.jpg"))

    def test_send_failure_not_success(self):
        self.c.quicksnap_send.return_value = {"status": "fail"}
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.jpg"; p.write_bytes(b"x")
            with self.assertRaises(ia.ApiError):
                self.api.instants_send(p)

    def test_delete(self):
        self.c.quicksnap_delete.return_value = True
        self.assertTrue(self.api.instants_delete("12345"))
        self.c.quicksnap_delete.assert_called_once_with("12345")
        with self.assertRaises(ia.UsageError):
            self.api.instants_delete("abc")

    def test_cli_dry_run_no_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.jpg"; p.write_bytes(b"x")
            rc = ia.main(["--state", str(Path(tmp) / "s.json"),
                          "--session", str(Path(tmp) / "sess.json"),
                          "instants-send", str(p), "--dry-run"],
                         api_factory=lambda s: self.api)
            self.assertEqual(rc, 0)
            self.c.quicksnap_send.assert_not_called()

    def test_cli_list_readonly(self):
        self.c.private_graphql_www_request.return_value = {
            "data": {"xdt_get_quick_snaps": {"items_ordered_by_time": []}}}
        with tempfile.TemporaryDirectory() as tmp:
            rc = ia.main(["--state", str(Path(tmp) / "s.json"),
                          "--session", str(Path(tmp) / "sess.json"),
                          "instants-list"],
                         api_factory=lambda s: self.api)
            self.assertEqual(rc, 0)


class TestStateRegression(unittest.TestCase):
    def test_corrupt_state_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "state.json"
            p.write_text("{broken")
            with self.assertRaises(ia.StateError):
                ia.StateStore(p).load()
            self.assertTrue(list(Path(tmp).glob("state.json.bak-*")))

    def test_serialize_strips_secrets(self):
        out = ia._serialize({"password": "x", "ok": 1})
        self.assertNotIn("password", out)


if __name__ == "__main__":
    unittest.main()


class TestReviewFixes(unittest.TestCase):
    def setUp(self):
        self.c = make_client()
        self.api = ia.InstagramAPI(self.c)
        self.tmp = tempfile.TemporaryDirectory()
        self.state = str(Path(self.tmp.name) / "state.json")
        self.session = str(Path(self.tmp.name) / "session.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv, input_fn=lambda prompt: "y"):
        return ia.main(["--state", self.state, "--session", self.session] + argv,
                       api_factory=lambda s: ia.InstagramAPI(self.c),
                       input_fn=input_fn)

    # 1 challenge判定
    def test_challenge_not_session_expired(self):
        class LoginRequired(Exception):
            pass
        for msg in ("login_required checkpoint/challenge",
                    "login_required https://www.instagram.com/challenge/123/"):
            err = ia.classify_exception(LoginRequired(msg))
            self.assertIsInstance(err, ia.AuthError)
            self.assertNotIsInstance(err, ia.SessionExpiredError)

    def test_login_required_empty_not_expired(self):
        class LoginRequired(Exception):
            pass
        err = ia.classify_exception(LoginRequired(""))
        self.assertNotIsInstance(err, ia.SessionExpiredError)

    # 2/4 戻り値厳密化
    def test_bool_rejects_fail_and_none(self):
        for bad in ({"status": "fail"}, None, {}, {"errors": ["x"]}):
            self.c.media_like.return_value = bad
            with self.assertRaises(ia.ApiError):
                self.api.media_like("12345")
        self.c.media_like.return_value = True
        self.assertTrue(self.api.media_like("12345"))

    def test_mutate_rejects_bad_results(self):
        for bad in (False, None, {}, [], {"status": "fail"},
                    {"errors": [{"message": "bad"}]}):
            self.c.create_note.return_value = bad
            with self.assertRaises(ia.ApiError):
                self.api.note_create("hi")
            self.c.direct_send.return_value = bad
            with self.assertRaises(ia.ApiError):
                self.api.dm_send("hi", user_ids=[123])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.jpg"; p.write_bytes(b"x")
            self.c.quicksnap_send.return_value = None
            with self.assertRaises(ia.ApiError):
                self.api.instants_send(p)
            self.c.photo_upload.return_value = {}
            with self.assertRaises(ia.ApiError):
                self.api.photo_upload(p)

    def test_dm_send_id_validation(self):
        with self.assertRaises(ia.UsageError):
            self.api.dm_send("hi", user_ids=["abc"])
        self.c.direct_send.assert_not_called()

    # 3 ユーザー名不一致
    def test_session_username_mismatch_stops(self):
        Path(self.session).write_text("{}")
        client = make_client()
        client.username = "other_user"
        client.load_settings = MagicMock()
        client.login = MagicMock(return_value=True)
        env = {"IG_USERNAME": "me", "IG_PASSWORD": "pw"}
        with self.assertRaises(ia.AuthError):
            ia.login(Path(self.session), env=env,
                     client_factory=lambda: client)
        client.login.assert_not_called()
        client.get_timeline_feed.assert_not_called()

    def test_login_false_and_timeline_bad(self):
        client = make_client()
        client.login = MagicMock(return_value=None)
        env = {"IG_USERNAME": "me", "IG_PASSWORD": "pw"}
        with self.assertRaises(ia.AuthError):
            ia.login(Path(self.session), env=env,
                     client_factory=lambda: client)

    # 5 確認表示
    def test_describe_shows_all_fields(self):
        import argparse as ap
        args = ap.Namespace(command="story-seen", story_ids=["1", "2"],
                            emoji="x", caption="cap", full_name="",
                            external_url="https://example.com")
        text = ia._describe(args)
        for part in ("story_ids", "emoji", "caption", "full_name",
                     "external_url"):
            self.assertIn(part, text)

    def test_music_create_shows_track_before_confirm(self):
        import io, contextlib
        self.c.search_music.return_value = [
            SimpleNamespace(id="t1", title="SongTitle")]
        self.c.create_music_note.return_value = SimpleNamespace(id="n1")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.run_cli(["notes-music-create", "song"],
                              input_fn=lambda prompt: "n")
        self.assertEqual(rc, 0)
        self.assertIn("SongTitle", out.getvalue())
        self.c.create_music_note.assert_not_called()

    def test_like_all_shows_count_and_partial_failure_exit(self):
        notes = [SimpleNamespace(id=17948199930403701, text="a",
                                 user=SimpleNamespace(pk=222, username="u1")),
                 SimpleNamespace(id=17948199930403702, text="b",
                                 user=SimpleNamespace(pk=223, username="u2"))]
        self.c.get_notes.return_value = notes
        self.c.private_request.side_effect = [
            {"status": "ok"},
            Exception("note has been deleted")]
        import io, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.run_cli(["notes-like-all", "--delay", "0", "--yes"])
        self.assertEqual(rc, ia.EXIT_API)  # 部分失敗は非0
        self.assertIn("対象 2 件", out.getvalue())

    # 6 Instantsフォールバック
    def test_instants_mixed_errors_stop(self):
        self.c.private_graphql_www_request.return_value = {"errors": [
            {"message": "Failed to resolve client_doc_id"},
            {"message": "please_wait_a_few_minutes"}]}
        with self.assertRaises(ia.RateLimitError):
            self.api.instants_list()
        self.assertEqual(self.c.private_graphql_www_request.call_count, 1)

    def test_instants_data_not_dict(self):
        self.c.private_graphql_www_request.return_value = {"data": "x"}
        with self.assertRaises(ia.ApiError):
            self.api.instants_list()

    # 7 serialize
    def test_serialize_secret_variants(self):
        out = ia._serialize({"Authorization": "x", "access_token": "y",
                             "Cookie": "z", "ok": 1,
                             "nested": {"SESSIONID": "s"}})
        self.assertEqual(out, {"ok": 1, "nested": {}})
        obj = SimpleNamespace(access_token="y", name="n")
        self.assertEqual(ia._serialize(obj), {"name": "n"})

    # 8 連結形・フィールド
    def test_concatenated_keywords(self):
        self.assertIsInstance(
            ia.classify_exception(Exception("ActionBlocked")),
            ia.RateLimitError)
        self.assertIsInstance(
            ia.classify_exception(Exception("InvalidPassword")),
            ia.AuthError)
        with self.assertRaises(ia.AuthError):
            ia.ensure_api_ok({"status": "ok", "checkpoint_url": "https://x"},
                             "test")
        with self.assertRaises(ia.AuthError):
            ia.ensure_api_ok({"status": "fail", "two_factor_required": True},
                             "test")

    # 9 その他
    def test_amount_negative_before_login(self):
        called = []
        rc = ia.main(["--state", self.state, "--session", self.session,
                      "dm-threads", "--amount", "-1"],
                     api_factory=lambda s: called.append(1))
        self.assertEqual(rc, ia.EXIT_USAGE)
        self.assertEqual(called, [])

    def test_note_id_digits_before_login(self):
        called = []
        rc = ia.main(["--state", self.state, "--session", self.session,
                      "notes-like", "123", "--yes"],
                     api_factory=lambda s: called.append(1))
        self.assertEqual(rc, ia.EXIT_USAGE)
        self.assertEqual(called, [])

    def test_profile_edit_empty_clear(self):
        self.c.account_edit.return_value = {"status": "ok"}
        rc = self.run_cli(["profile-edit", "--external-url", "", "--yes"])
        self.assertEqual(rc, 0)
        self.c.account_edit.assert_called_once_with(external_url="")

    def test_bom_state(self):
        p = Path(self.tmp.name) / "bom.json"
        p.write_bytes(b"\xef\xbb\xbf" + json.dumps(
            {"liked": ["17948199930403701"]}).encode())
        self.assertEqual(ia.StateStore(p).load(), {"17948199930403701"})

    def test_broken_symlink_state(self):
        p = Path(self.tmp.name) / "link.json"
        p.symlink_to(Path(self.tmp.name) / "missing.json")
        with self.assertRaises(ia.StateError):
            ia.StateStore(p).load()

    def test_notes_like_bad_result_no_state(self):
        self.c.private_request.return_value = {"status": "fail"}
        rc = self.run_cli(["notes-like", "17948199930403701", "--yes"])
        self.assertNotEqual(rc, 0)
        if Path(self.state).exists():
            self.assertNotIn("17948199930403701",
                             json.loads(Path(self.state).read_text())["liked"])
