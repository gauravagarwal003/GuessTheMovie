import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import upload_to_buffer


class BufferReminderTests(unittest.TestCase):
    def setUp(self):
        self.organization = {"account": {"organizations": [{"id": "org-1"}]}}
        self.channels = {
            "channels": [
                {"id": "instagram-1", "service": "instagram", "displayName": "Instagram"},
                {"id": "tiktok-1", "service": "tiktok", "displayName": "TikTok"},
            ]
        }

    def make_graphql_response(self, captured_inputs):
        def query(_api_key, query, variables=None):
            if "GetChannels" in query:
                return self.channels
            if "createPost" in query:
                captured_inputs.append(variables["input"])
                return {"createPost": {"post": {"id": "post-1"}}}
            return self.organization

        return query

    def test_tiktok_carousel_is_created_as_notification_reminder(self):
        captured_inputs = []
        with tempfile.TemporaryDirectory() as carousel_dir:
            for name in ("slide_1.png", "slide_2.png"):
                with open(os.path.join(carousel_dir, name), "wb") as slide:
                    slide.write(b"image")

            with (
                patch.object(upload_to_buffer, "query_graphql", self.make_graphql_response(captured_inputs)),
                patch.object(upload_to_buffer, "upload_image_to_buffer", return_value="asset-1"),
            ):
                created = upload_to_buffer.post_carousel_to_buffer(
                    carousel_dir,
                    "caption",
                    "api-key",
                    ["instagram-1", "tiktok-1"],
                    due_at="2026-12-06T20:00:00Z",
                    services=["tiktok"],
                    notification=True,
                )

        self.assertTrue(created)
        self.assertEqual(len(captured_inputs), 1)
        self.assertEqual(captured_inputs[0]["channelId"], "tiktok-1")
        self.assertEqual(captured_inputs[0]["schedulingType"], "notification")
        self.assertEqual(captured_inputs[0]["mode"], "customScheduled")
        self.assertEqual(captured_inputs[0]["dueAt"], "2026-12-06T20:00:00Z")

    def test_instagram_video_is_created_as_reel_notification_reminder(self):
        captured_inputs = []
        with tempfile.TemporaryDirectory() as temp_dir:
            video_path = os.path.join(temp_dir, "reel.mp4")
            with open(video_path, "wb") as video:
                video.write(b"video")

            upload_response = Mock(status_code=201)
            upload_response.json.return_value = {"id": "asset-1", "status": "ready"}
            with (
                patch.object(upload_to_buffer, "query_graphql", self.make_graphql_response(captured_inputs)),
                patch.object(upload_to_buffer.requests, "post", return_value=upload_response),
            ):
                created = upload_to_buffer.post_video_to_buffer(
                    video_path,
                    "caption",
                    "api-key",
                    ["instagram-1", "tiktok-1"],
                    due_at="2026-12-06T20:00:00Z",
                    services=["instagram"],
                    notification=True,
                )

        self.assertEqual(created, ["instagram-1"])
        self.assertEqual(len(captured_inputs), 1)
        self.assertEqual(captured_inputs[0]["channelId"], "instagram-1")
        self.assertEqual(captured_inputs[0]["schedulingType"], "notification")
        self.assertEqual(captured_inputs[0]["mode"], "customScheduled")
        self.assertEqual(captured_inputs[0]["dueAt"], "2026-12-06T20:00:00Z")
        self.assertEqual(captured_inputs[0]["metadata"]["instagram"]["type"], "reel")


if __name__ == "__main__":
    unittest.main()
