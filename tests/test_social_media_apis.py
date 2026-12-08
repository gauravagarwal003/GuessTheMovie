import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from scripts import upload_to_instagram, upload_to_tiktok
from scripts.social_media_storage import R2MediaStore


class TikTokInboxUploadTests(unittest.TestCase):
    def test_authorization_code_exchange_returns_refresh_token(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "access_token": "access",
            "refresh_token": "refresh",
            "scope": "video.upload",
        }

        with patch.object(upload_to_tiktok.requests, "post", return_value=response) as post:
            token_data = upload_to_tiktok.exchange_authorization_code(
                "authorization-code",
                "https://guessthemovie.me/",
                "client-key",
                "client-secret",
            )

        self.assertEqual(token_data["refresh_token"], "refresh")
        self.assertEqual(post.call_args.kwargs["data"]["grant_type"], "authorization_code")

    def test_photo_carousel_uses_inbox_upload_mode(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "data": {"publish_id": "publish-123"},
            "error": {"code": "ok", "message": ""},
        }
        status_response = Mock(status_code=200)
        status_response.json.return_value = {
            "data": {"status": "SEND_TO_USER_INBOX"},
            "error": {"code": "ok", "message": ""},
        }

        with (
            patch.object(
                upload_to_tiktok.requests,
                "post",
                side_effect=[response, status_response],
            ) as post,
            patch.object(upload_to_tiktok.time, "sleep"),
        ):
            publish_id = upload_to_tiktok.post_photo_inbox_upload(
                ["https://media.example/slide-1.png", "https://media.example/slide-2.png"],
                "caption",
                "access-token",
            )

        self.assertEqual(publish_id, "publish-123")
        args, kwargs = post.call_args_list[0]
        self.assertEqual(
            args[0],
            "https://open.tiktokapis.com/v2/post/publish/content/init/",
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer access-token")
        self.assertEqual(kwargs["json"]["post_mode"], "MEDIA_UPLOAD")
        self.assertEqual(kwargs["json"]["media_type"], "PHOTO")
        self.assertEqual(
            kwargs["json"]["source_info"]["photo_images"],
            ["https://media.example/slide-1.png", "https://media.example/slide-2.png"],
        )
        self.assertIn("/status/fetch/", post.call_args_list[1].args[0])

    def test_photo_upload_rejects_empty_carousel(self):
        with self.assertRaisesRegex(ValueError, "at least one image"):
            upload_to_tiktok.post_photo_inbox_upload([], "caption", "access-token")

    def test_failed_photo_transfer_is_not_reported_as_delivered(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "data": {"publish_id": "publish-123"},
            "error": {"code": "ok", "message": ""},
        }
        status_response = Mock(status_code=200)
        status_response.json.return_value = {
            "data": {"status": "FAILED", "fail_reason": "photo_pull_failed"},
            "error": {"code": "ok", "message": ""},
        }

        with patch.object(
            upload_to_tiktok.requests,
            "post",
            side_effect=[response, status_response],
        ):
            with self.assertRaisesRegex(RuntimeError, "photo_pull_failed"):
                upload_to_tiktok.post_photo_inbox_upload(
                    ["https://media.example/slide-1.jpg"],
                    "caption",
                    "access-token",
                )

    def test_carousel_pngs_are_hosted_as_jpeg(self):
        uploaded = []
        storage = Mock()

        def capture_upload(path, key):
            with Image.open(path) as image:
                uploaded.append((key, image.format, image.size))
            return f"https://media.example/{key}"

        storage.upload_public_file.side_effect = capture_upload
        with tempfile.TemporaryDirectory() as directory:
            image_path = os.path.join(directory, "slide.png")
            Image.new("RGB", (1080, 2000), "white").save(image_path)

            urls = upload_to_tiktok.upload_carousel_images_to_public_storage(
                [image_path],
                storage,
                "2026-12-07/run-1",
            )

        self.assertEqual(len(urls), 1)
        self.assertEqual(uploaded[0][0], "2026-12-07/run-1/slide_01.jpg")
        self.assertEqual(uploaded[0][1], "JPEG")
        self.assertLessEqual(max(uploaded[0][2]), 1920)

    def test_refresh_token_rotation_is_returned(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "access_token": "new-access",
            "refresh_token": "rotated-refresh",
        }

        with patch.object(upload_to_tiktok.requests, "post", return_value=response) as post:
            token_data = upload_to_tiktok.refresh_access_token(
                "client-key",
                "client-secret",
                "old-refresh",
            )

        self.assertEqual(token_data["refresh_token"], "rotated-refresh")
        self.assertEqual(post.call_args.kwargs["data"]["refresh_token"], "old-refresh")


class InstagramAudioPublishingTests(unittest.TestCase):
    def test_trending_audio_search_returns_an_audio_id(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "audio": [
                {"title": "Trending track", "display_artist": "Artist", "audio_id": "audio-1"}
            ]
        }

        with patch.object(upload_to_instagram.requests, "get", return_value=response) as get:
            audio = upload_to_instagram.get_trending_audio("ig-user", "token")

        self.assertEqual(audio["audio_id"], "audio-1")
        self.assertEqual(get.call_args.kwargs["params"]["audio_type"], "music")

    def test_reel_container_attaches_selected_audio_before_publish(self):
        container_response = Mock(status_code=200)
        container_response.json.return_value = {"id": "container-1"}
        status_response = Mock(status_code=200)
        status_response.json.return_value = {"status_code": "FINISHED"}
        publish_response = Mock(status_code=200)
        publish_response.json.return_value = {"id": "reel-1"}

        with (
            patch.object(
                upload_to_instagram.requests,
                "post",
                side_effect=[container_response, publish_response],
            ) as post,
            patch.object(
                upload_to_instagram.requests,
                "get",
                return_value=status_response,
            ),
            patch.object(upload_to_instagram.time, "sleep"),
        ):
            reel_id = upload_to_instagram.post_reel_with_audio(
                "https://media.example/reel.mp4",
                "caption",
                "ig-user",
                "token",
                "audio-1",
            )

        self.assertEqual(reel_id, "reel-1")
        audio_configuration = json.loads(post.call_args_list[0].kwargs["data"]["audio_configuration"])
        self.assertEqual(audio_configuration["audio_id"], "audio-1")
        self.assertEqual(post.call_args_list[1].args[0].endswith("/media_publish"), True)


class R2MediaStoreTests(unittest.TestCase):
    def test_public_media_url_uses_encoded_object_key(self):
        client = Mock()
        store = R2MediaStore(client, "public-media", "private-state", "https://media.example")

        with tempfile.NamedTemporaryFile(suffix=".png") as image:
            image.write(b"image")
            image.flush()
            url = store.upload_public_file(image.name, "2026-12-07/run 1/slide.png")

        self.assertEqual(url, "https://media.example/2026-12-07/run%201/slide.png")
        self.assertEqual(
            client.upload_file.call_args.args[1:3],
            ("public-media", "2026-12-07/run 1/slide.png"),
        )
        self.assertEqual(
            client.upload_file.call_args.kwargs["ExtraArgs"]["ContentType"],
            "image/png",
        )

    def test_oauth_state_is_written_only_to_private_bucket(self):
        client = Mock()
        store = R2MediaStore(client, "public-media", "private-state", "https://media.example")

        store.write_private_json("oauth/tiktok.json", {"refresh_token": "rotated"})

        self.assertEqual(client.put_object.call_args.kwargs["Bucket"], "private-state")
        self.assertEqual(
            json.loads(client.put_object.call_args.kwargs["Body"]),
            {"refresh_token": "rotated"},
        )

    def test_state_bucket_cannot_be_the_public_media_bucket(self):
        environment = {
            "R2_ACCOUNT_ID": "account",
            "R2_ACCESS_KEY_ID": "access",
            "R2_SECRET_ACCESS_KEY": "secret",
            "R2_MEDIA_BUCKET": "same",
            "R2_STATE_BUCKET": "same",
            "R2_PUBLIC_BASE_URL": "https://media.example",
        }

        with patch.dict(os.environ, environment, clear=True):
            with self.assertRaisesRegex(RuntimeError, "must be separate"):
                R2MediaStore.from_environment()


if __name__ == "__main__":
    unittest.main()
