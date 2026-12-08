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

    def test_failed_platform_status_raises(self):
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
            create_result={
                "post": {
                    "_id": "post-fail",
                    "status": "failed",
                    "platforms": [
                        {
                            "platform": "tiktok",
                            "status": "failed",
                            "error": "Moderation rejected",
                        }
                    ],
                }
            },
        )

        with tempfile.TemporaryDirectory() as carousel_dir:
            Image.new("RGB", (1080, 1920), "black").save(
                os.path.join(carousel_dir, "slide_1.png")
            )
            with patch.object(
                upload_to_zernio.requests, "put", return_value=Mock(status_code=200)
            ):
                with self.assertRaisesRegex(RuntimeError, "Moderation rejected"):
                    upload_to_zernio.post_carousel_to_tiktok(
                        carousel_dir, "Caption", client=client
                    )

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

    def test_daily_pipeline_routes_tiktok_to_zernio(self):
        scripts_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "scripts")
        )
        with patch.object(sys, "path", [scripts_dir] + sys.path):
            import daily_pipeline

            mock_zernio = Mock()
            with (
                patch.dict(
                    os.environ,
                    {
                        "TIKTOK_PUBLISH_MODE": "zernio",
                        "ZERNIO_API_KEY": "test-key",
                        "ZERNIO_TIKTOK_DRAFT": "false",
                    },
                    clear=False,
                ),
                patch.dict(sys.modules, {"upload_to_zernio": mock_zernio}),
                patch.object(
                    daily_pipeline,
                    "generate_carousel_for_date",
                    return_value=("/tmp/carousel", []),
                ),
                patch.object(
                    daily_pipeline,
                    "generate_comments_for_date",
                    return_value=("Movie", "2026", []),
                ),
            ):
                succeeded = daily_pipeline.run_pipeline(
                    date_str="2026-12-08",
                    make_carousel=True,
                    make_video=False,
                    upload_youtube=False,
                    upload_tiktok=True,
                    upload_instagram=False,
                )

        self.assertTrue(succeeded)
        mock_zernio.post_carousel_to_tiktok.assert_called_once()
        call_kwargs = mock_zernio.post_carousel_to_tiktok.call_args.kwargs
        self.assertTrue(call_kwargs["auto_add_music"])
        self.assertFalse(call_kwargs["draft"])


if __name__ == "__main__":
    unittest.main()
