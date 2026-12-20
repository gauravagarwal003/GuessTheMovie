import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from scripts import upload_to_zernio


class ZernioUploaderTests(unittest.TestCase):
    def make_client(self, accounts=None, presign_factory=None, create_result=None):
        client = Mock()
        client.accounts.list.return_value = SimpleNamespace(accounts=accounts or [])
        if presign_factory is not None:
            client.media.get_media_presigned_url.side_effect = presign_factory
        else:
            client.media.get_media_presigned_url.return_value = {
                "uploadUrl": "https://r2.example/upload",
                "publicUrl": "https://media.zernio.com/uploaded.jpg",
            }
        client.posts.create_post.return_value = create_result or {
            "post": {
                "_id": "post-123",
                "status": "published",
                "platforms": [{"platform": "tiktok", "status": "published"}],
            }
        }
        return client

    def test_resolve_account_id_auto_selects_single_active_account(self):
        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="acc-1",
                    platform=SimpleNamespace(value="tiktok"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                ),
                SimpleNamespace(
                    field_id="acc-old",
                    platform=SimpleNamespace(value="tiktok"),
                    username="old",
                    display_name="Old",
                    is_active=False,
                ),
            ]
        )

        self.assertEqual(upload_to_zernio.resolve_account_id(client, "tiktok"), "acc-1")
        self.assertEqual(
            upload_to_zernio.resolve_account_id(client, "tiktok", " explicit-id "),
            "explicit-id",
        )

    def test_resolve_account_id_rejects_ambiguous_accounts(self):
        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="acc-1",
                    platform=SimpleNamespace(value="tiktok"),
                    username="one",
                    display_name="One",
                    is_active=True,
                ),
                SimpleNamespace(
                    field_id="acc-2",
                    platform=SimpleNamespace(value="tiktok"),
                    username="two",
                    display_name="Two",
                    is_active=True,
                ),
            ]
        )

        with self.assertRaisesRegex(RuntimeError, "ZERNIO_TIKTOK_ACCOUNT_ID"):
            upload_to_zernio.resolve_account_id(client, "tiktok")

    def test_post_carousel_to_tiktok_converts_uploads_and_publishes(self):
        uploaded_put_calls = []
        slide_counter = 0

        def presign_side_effect(filename, content_type, size=None):
            nonlocal slide_counter
            slide_counter += 1
            return {
                "uploadUrl": f"https://r2.example/put/{slide_counter}",
                "publicUrl": f"https://media.zernio.com/{slide_counter}_{filename}",
            }

        def put_side_effect(url, data=None, headers=None, timeout=None):
            uploaded_put_calls.append((url, data.read(), headers))
            return Mock(status_code=200)

        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="tt-acc-1",
                    platform=SimpleNamespace(value="tiktok"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                )
            ],
            presign_factory=presign_side_effect,
        )

        caption = (
            "Can you guess Movie #321 from 5 real Letterboxd reviews? 🍿 "
            "Play daily free at guessthemovie.me\n\n"
            "#Letterboxd #GuessTheMovie"
        )
        with tempfile.TemporaryDirectory() as carousel_dir:
            for idx in (1, 2):
                slide_path = os.path.join(carousel_dir, f"slide_{idx}.png")
                Image.new("RGB", (1080, 2000), "white").save(slide_path)

            with patch.object(upload_to_zernio.requests, "put", side_effect=put_side_effect):
                post = upload_to_zernio.post_carousel_to_tiktok(
                    carousel_dir,
                    caption,
                    client=client,
                )

        self.assertEqual(post["_id"], "post-123")
        self.assertEqual(len(uploaded_put_calls), 2)
        for _url, payload_bytes, headers in uploaded_put_calls:
            self.assertEqual(headers, {"Content-Type": "image/jpeg"})
            self.assertTrue(payload_bytes.startswith(b"\xff\xd8\xff"))

        kwargs = client.posts.create_post.call_args.kwargs
        self.assertEqual(kwargs["platforms"], [{"platform": "tiktok", "accountId": "tt-acc-1"}])
        self.assertEqual(len(kwargs["media_items"]), 2)
        self.assertTrue(all(item["type"] == "image" for item in kwargs["media_items"]))
        self.assertNotIn("#Letterboxd", kwargs["content"])
        self.assertNotIn("guessthemovie.me", kwargs["content"])
        self.assertIn("Movie #321", kwargs["content"])
        self.assertLessEqual(len(kwargs["content"]), 90)
        self.assertEqual(kwargs["tiktok_settings"]["media_type"], "photo")
        self.assertEqual(kwargs["tiktok_settings"]["description"], caption)
        self.assertTrue(kwargs["tiktok_settings"]["auto_add_music"])
        self.assertTrue(kwargs["tiktok_settings"]["content_preview_confirmed"])
        self.assertTrue(kwargs["tiktok_settings"]["express_consent_given"])

    def test_post_carousel_draft_sets_draft_and_omits_auto_music(self):
        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="tt-acc-1",
                    platform=SimpleNamespace(value="tiktok"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                )
            ]
        )

        with tempfile.TemporaryDirectory() as carousel_dir:
            Image.new("RGB", (1080, 1920), "black").save(
                os.path.join(carousel_dir, "slide_1.png")
            )
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                upload_to_zernio.post_carousel_to_tiktok(
                    carousel_dir,
                    "Caption",
                    draft=True,
                    client=client,
                )

        settings = client.posts.create_post.call_args.kwargs["tiktok_settings"]
        self.assertTrue(settings["draft"])
        self.assertNotIn("auto_add_music", settings)

    def test_post_carousel_with_music_id_sets_music_sound_info(self):
        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="tt-acc-1",
                    platform=SimpleNamespace(value="tiktok"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                )
            ]
        )

        with tempfile.TemporaryDirectory() as carousel_dir:
            Image.new("RGB", (1080, 1920), "black").save(
                os.path.join(carousel_dir, "slide_1.png")
            )
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                upload_to_zernio.post_carousel_to_tiktok(
                    carousel_dir,
                    "Caption",
                    music_id="7584037896080918529",
                    client=client,
                )

        settings = client.posts.create_post.call_args.kwargs["tiktok_settings"]
        self.assertEqual(
            settings["musicSoundInfo"],
            {"musicSoundId": "7584037896080918529"},
        )
        self.assertNotIn("auto_add_music", settings)

    def test_list_commercial_music_filters_tracks(self):
        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="tt-acc-1",
                    platform=SimpleNamespace(value="tiktok"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                )
            ]
        )
        client.accounts.list_tik_tok_commercial_music.return_value = {
            "tracks": [
                {
                    "id": "full-1",
                    "name": "Sunset in Girona",
                    "artist": "Noah",
                    "genres": ["JAZZ"],
                    "clip": {"id": "clip-1", "durationSec": 19},
                },
                {
                    "id": "full-2",
                    "name": "Loud Rock",
                    "artist": "Band",
                    "genres": ["ROCK"],
                    "clip": {"id": "clip-2", "durationSec": 30},
                },
            ]
        }

        tracks = upload_to_zernio.list_commercial_music(client, query="jazz")
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["id"], "clip-1")

    def make_tiktok_client(self, create_result=None, presign_factory=None):
        return self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="tt-acc-1",
                    platform=SimpleNamespace(value="tiktok"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                )
            ],
            presign_factory=presign_factory,
            create_result=create_result,
        )

    def test_failed_platform_status_raises_with_error_message(self):
        for payload, expected_text in [
            (
                {
                    "platform": "tiktok",
                    "status": "failed",
                    "errorMessage": "TikTok is currently rejecting public photo posts",
                },
                "TikTok is currently rejecting public photo posts",
            ),
            (
                {
                    "platform": "tiktok",
                    "status": "failed",
                    "error": "Moderation rejected",
                },
                "Moderation rejected",
            ),
            (
                {
                    "platform": "tiktok",
                    "status": "cancelled",
                },
                "cancelled",
            ),
        ]:
            client = self.make_tiktok_client(
                create_result={
                    "post": {
                        "_id": "post-fail",
                        "status": payload["status"],
                        "platforms": [payload],
                    }
                }
            )
            with tempfile.TemporaryDirectory() as carousel_dir:
                Image.new("RGB", (1080, 1920), "black").save(
                    os.path.join(carousel_dir, "slide_1.png")
                )
                with patch.object(
                    upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
                ):
                    with self.assertRaises(upload_to_zernio.ZernioPublishError) as ctx:
                        upload_to_zernio.post_carousel_to_tiktok(
                            carousel_dir, "Caption", client=client
                        )
                    self.assertIn(expected_text, str(ctx.exception))
                    self.assertNotIn(": None", str(ctx.exception))

    def test_post_video_to_tiktok_uploads_mp4_and_sets_video_fields(self):
        client = self.make_tiktok_client(
            presign_factory=lambda filename, content_type, size=None: {
                "uploadUrl": "https://r2.example/tiktok-video",
                "publicUrl": f"https://media.zernio.com/{filename}",
            }
        )
        caption = (
            "Can you guess Movie #336 from 5 real Letterboxd reviews? 🍿 "
            "Play daily free at guessthemovie.me\n\n#Letterboxd #GuessTheMovie"
        )

        with tempfile.NamedTemporaryFile(suffix=".mp4") as video:
            video.write(b"mp4-bytes")
            video.flush()
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                post = upload_to_zernio.post_video_to_tiktok(
                    video.name,
                    caption,
                    client=client,
                )

        self.assertEqual(post["_id"], "post-123")
        kwargs = client.posts.create_post.call_args.kwargs
        self.assertEqual(kwargs["content"], caption)
        self.assertEqual(kwargs["media_items"][0]["type"], "video")
        self.assertEqual(kwargs["platforms"], [{"platform": "tiktok", "accountId": "tt-acc-1"}])
        settings = kwargs["tiktok_settings"]
        self.assertEqual(settings["media_type"], "video")
        self.assertEqual(settings["privacy_level"], "PUBLIC_TO_EVERYONE")
        self.assertTrue(settings["allow_comment"])
        self.assertTrue(settings["allow_duet"])
        self.assertTrue(settings["allow_stitch"])
        self.assertEqual(settings["video_cover_timestamp_ms"], 1000)
        self.assertTrue(settings["content_preview_confirmed"])
        self.assertTrue(settings["express_consent_given"])
        self.assertNotIn("auto_add_music", settings)

    def test_post_to_tiktok_falls_back_to_video_when_carousel_rejected(self):
        client = self.make_tiktok_client(
            presign_factory=lambda filename, content_type, size=None: {
                "uploadUrl": f"https://r2.example/{filename}",
                "publicUrl": f"https://media.zernio.com/{filename}",
            }
        )
        client.posts.create_post.side_effect = [
            {
                "post": {
                    "_id": "post-photo-fail",
                    "status": "failed",
                    "platforms": [
                        {
                            "platform": "tiktok",
                            "status": "failed",
                            "errorMessage": "TikTok is currently rejecting public photo posts",
                        }
                    ],
                }
            },
            {
                "post": {
                    "_id": "post-video-ok",
                    "status": "published",
                    "platforms": [{"platform": "tiktok", "status": "published"}],
                }
            },
        ]

        with (
            tempfile.TemporaryDirectory() as carousel_dir,
            tempfile.NamedTemporaryFile(suffix=".mp4") as video,
        ):
            Image.new("RGB", (1080, 1920), "black").save(
                os.path.join(carousel_dir, "slide_1.png")
            )
            video.write(b"mp4-bytes")
            video.flush()
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                post = upload_to_zernio.post_to_tiktok(
                    "Caption",
                    carousel_dir=carousel_dir,
                    video_path=video.name,
                    client=client,
                )

        self.assertEqual(post["_id"], "post-video-ok")
        self.assertEqual(client.posts.create_post.call_count, 2)
        self.assertEqual(
            client.posts.create_post.call_args_list[0].kwargs["tiktok_settings"]["media_type"],
            "photo",
        )
        self.assertEqual(
            client.posts.create_post.call_args_list[1].kwargs["tiktok_settings"]["media_type"],
            "video",
        )

    def test_post_to_tiktok_does_not_fallback_on_dry_run_or_disabled(self):
        client = self.make_tiktok_client()
        client.posts.create_post.return_value = {"dryRun": True, "canPublish": False}

        with (
            tempfile.TemporaryDirectory() as carousel_dir,
            tempfile.NamedTemporaryFile(suffix=".mp4") as video,
        ):
            Image.new("RGB", (1080, 1920), "black").save(
                os.path.join(carousel_dir, "slide_1.png")
            )
            video.write(b"mp4-bytes")
            video.flush()
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                with self.assertRaises(upload_to_zernio.ZernioPublishError):
                    upload_to_zernio.post_to_tiktok(
                        "Caption",
                        carousel_dir=carousel_dir,
                        video_path=video.name,
                        dry_run=True,
                        client=client,
                    )

        self.assertEqual(client.posts.create_post.call_count, 1)

    def test_post_to_instagram_uploads_reel_mp4(self):
        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="ig-acc-1",
                    platform=SimpleNamespace(value="instagram"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                )
            ],
            presign_factory=lambda filename, content_type, size=None: {
                "uploadUrl": "https://r2.example/reel",
                "publicUrl": f"https://media.zernio.com/{filename}",
            },
            create_result={
                "post": {
                    "_id": "ig-post-1",
                    "status": "published",
                    "platforms": [{"platform": "instagram", "status": "published"}],
                }
            },
        )

        with tempfile.NamedTemporaryFile(suffix=".mp4") as video:
            video.write(b"mp4-bytes")
            video.flush()
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                post = upload_to_zernio.post_to_instagram(
                    "Reel caption",
                    video_path=video.name,
                    client=client,
                )

        self.assertEqual(post["_id"], "ig-post-1")
        kwargs = client.posts.create_post.call_args.kwargs
        self.assertEqual(kwargs["media_items"][0]["type"], "video")
        self.assertEqual(
            kwargs["platforms"],
            [
                {
                    "platform": "instagram",
                    "accountId": "ig-acc-1",
                    "platformSpecificData": {"shareToFeed": True},
                }
            ],
        )

    def test_post_to_instagram_dry_run_skips_create_post(self):
        client = self.make_client(
            accounts=[
                SimpleNamespace(
                    field_id="ig-acc-1",
                    platform=SimpleNamespace(value="instagram"),
                    username="guessthemovie.me",
                    display_name="Guess the Movie",
                    is_active=True,
                )
            ],
            presign_factory=lambda filename, content_type, size=None: {
                "uploadUrl": "https://r2.example/reel",
                "publicUrl": f"https://media.zernio.com/{filename}",
            },
        )

        with tempfile.NamedTemporaryFile(suffix=".mp4") as video:
            video.write(b"mp4-bytes")
            video.flush()
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                preview = upload_to_zernio.post_to_instagram(
                    "Reel caption",
                    video_path=video.name,
                    dry_run=True,
                    client=client,
                )

        self.assertTrue(preview["canPublish"])
        client.posts.create_post.assert_not_called()

    def _run_daily_pipeline_with_mock_zernio(self, mock_zernio, env_overrides=None, **kwargs):
        scripts_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "scripts")
        )
        env = {
            "TIKTOK_PUBLISH_MODE": "zernio",
            "ZERNIO_API_KEY": "test-key",
            "ZERNIO_TIKTOK_DRAFT": "false",
        }
        if env_overrides:
            env.update(env_overrides)
        with patch.object(sys, "path", [scripts_dir] + sys.path):
            import daily_pipeline

            with (
                patch.dict(os.environ, env, clear=False),
                patch.dict(sys.modules, {"upload_to_zernio": mock_zernio}),
                patch.object(
                    daily_pipeline,
                    "generate_carousel_for_date",
                    return_value=("/tmp/carousel", []),
                ),
                patch.object(
                    daily_pipeline,
                    "generate_video_for_date",
                    return_value="/tmp/video.mp4",
                ),
                patch.object(
                    daily_pipeline,
                    "generate_comments_for_date",
                    return_value=("Movie", "2026", []),
                ),
            ):
                return daily_pipeline.run_pipeline(
                    date_str="2026-12-08",
                    upload_youtube=False,
                    upload_tiktok=True,
                    upload_instagram=False,
                    **kwargs,
                )

    def test_daily_pipeline_routes_tiktok_to_zernio(self):
        mock_zernio = Mock()
        succeeded = self._run_daily_pipeline_with_mock_zernio(
            mock_zernio,
            make_carousel=True,
            make_video=False,
        )

        self.assertTrue(succeeded)
        mock_zernio.post_carousel_to_tiktok.assert_called_once()
        call_kwargs = mock_zernio.post_carousel_to_tiktok.call_args.kwargs
        self.assertTrue(call_kwargs["auto_add_music"])
        self.assertFalse(call_kwargs["draft"])

    def test_daily_pipeline_falls_back_to_tiktok_video_on_carousel_publish_error(self):
        mock_zernio = Mock()
        mock_zernio.ZernioPublishError = upload_to_zernio.ZernioPublishError
        mock_zernio.post_carousel_to_tiktok.side_effect = upload_to_zernio.ZernioPublishError(
            "Zernio tiktok post failed: TikTok is currently rejecting public photo posts"
        )

        succeeded = self._run_daily_pipeline_with_mock_zernio(
            mock_zernio,
            make_carousel=True,
            make_video=True,
        )

        self.assertTrue(succeeded)
        mock_zernio.post_carousel_to_tiktok.assert_called_once()
        mock_zernio.post_video_to_tiktok.assert_called_once()
        self.assertEqual(mock_zernio.post_video_to_tiktok.call_args.args[0], "/tmp/video.mp4")

    def test_daily_pipeline_respects_zernio_tiktok_media_type_video_and_no_fallback(self):
        mock_zernio = Mock()
        mock_zernio.ZernioPublishError = upload_to_zernio.ZernioPublishError

        succeeded = self._run_daily_pipeline_with_mock_zernio(
            mock_zernio,
            env_overrides={"ZERNIO_TIKTOK_MEDIA_TYPE": "video"},
            make_carousel=False,
            make_video=True,
        )
        self.assertTrue(succeeded)
        mock_zernio.post_carousel_to_tiktok.assert_not_called()
        mock_zernio.post_video_to_tiktok.assert_called_once()

        mock_zernio_fail = Mock()
        mock_zernio_fail.ZernioPublishError = upload_to_zernio.ZernioPublishError
        mock_zernio_fail.post_carousel_to_tiktok.side_effect = upload_to_zernio.ZernioPublishError(
            "Zernio tiktok post failed: outage"
        )
        failed = self._run_daily_pipeline_with_mock_zernio(
            mock_zernio_fail,
            env_overrides={"ZERNIO_TIKTOK_VIDEO_FALLBACK": "false"},
            make_carousel=True,
            make_video=True,
        )
        self.assertFalse(failed)
        mock_zernio_fail.post_video_to_tiktok.assert_not_called()


if __name__ == "__main__":
    unittest.main()
