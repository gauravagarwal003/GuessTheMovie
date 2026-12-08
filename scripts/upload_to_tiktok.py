#!/usr/bin/env python3
"""
upload_to_tiktok.py
Uploads or dispatches a video or photo carousel to TikTok using either:
1. TikTok Official Content Posting API (Direct Post / Media Upload)
2. Social Scheduler API (Buffer / Ayrshare / Zapier / Make Webhook)
3. Local macOS Helper (Reveals file/folder in Finder and opens TikTok Creator Center)
"""

import os
import sys
import argparse
import subprocess
import tempfile
import time
import requests

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

def exchange_authorization_code(code, redirect_uri, client_key, client_secret):
    """Exchange a TikTok OAuth authorization code for user tokens."""
    response = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    if response.status_code != 200:
        raise RuntimeError(f"TikTok authorization exchange failed: {response.text}")

    result = response.json()
    if result.get("error"):
        raise RuntimeError(
            f"TikTok authorization exchange failed: "
            f"{result.get('error_description', result['error'])}"
        )
    if not result.get("access_token") or not result.get("refresh_token"):
        raise RuntimeError(f"TikTok authorization response is incomplete: {result}")
    return result


def refresh_access_token(client_key, client_secret, refresh_token):
    """Exchange a TikTok refresh token for the current access and refresh tokens."""
    resp = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"TikTok token refresh failed: {resp.text}")

    result = resp.json()
    if result.get("error") not in (None, "ok"):
        raise RuntimeError(
            f"TikTok token refresh failed: {result.get('error_description', result)}"
        )

    data = result.get("data", result)
    if not data.get("access_token") or not data.get("refresh_token"):
        raise RuntimeError(f"TikTok token refresh returned incomplete data: {result}")
    return data


def post_photo_inbox_upload(image_urls, caption, access_token):
    """Upload a photo carousel to TikTok's inbox so the creator can add audio."""
    if not image_urls:
        raise ValueError("TikTok Photo Mode requires at least one image URL.")
    if len(image_urls) > 35:
        raise ValueError("TikTok Photo Mode supports at most 35 images.")

    response = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/content/init/",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        json={
            "post_info": {"description": caption[:4000]},
            "source_info": {
                "source": "PULL_FROM_URL",
                "photo_cover_index": 0,
                "photo_images": image_urls,
            },
            "post_mode": "MEDIA_UPLOAD",
            "media_type": "PHOTO",
        },
        timeout=60,
    )
    if response.status_code != 200:
        raise RuntimeError(f"TikTok photo upload failed: {response.text}")

    result = response.json()
    error = result.get("error", {})
    if error.get("code") != "ok":
        raise RuntimeError(
            f"TikTok photo upload failed: {error.get('message', result)}"
        )

    publish_id = result.get("data", {}).get("publish_id")
    if not publish_id:
        raise RuntimeError(f"TikTok photo upload returned no publish ID: {result}")

    wait_for_photo_inbox_upload(publish_id, access_token)
    return publish_id


def wait_for_photo_inbox_upload(publish_id, access_token):
    """Wait for TikTok to finish pulling the photos and deliver the inbox notification."""
    for _ in range(60):
        response = requests.post(
            "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            json={"publish_id": publish_id},
            timeout=30,
        )
        if response.status_code != 200:
            raise RuntimeError(f"TikTok upload status check failed: {response.text}")

        result = response.json()
        error = result.get("error", {})
        if error.get("code") != "ok":
            raise RuntimeError(
                f"TikTok upload status check failed: {error.get('message', result)}"
            )

        data = result.get("data", {})
        status = data.get("status")
        if status in {"SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"}:
            print(
                "📨 TikTok carousel is in the TikTok inbox. "
                "Open its notification to add audio and finish publishing."
            )
            return status
        if status == "FAILED":
            raise RuntimeError(
                f"TikTok photo upload failed: {data.get('fail_reason', 'unknown reason')}"
            )
        time.sleep(5)

    raise TimeoutError(
        "TikTok did not confirm inbox delivery within 5 minutes. "
        "Check the TikTok upload status before retrying to avoid duplicate drafts."
    )


def upload_carousel_images_to_public_storage(image_paths, storage, object_prefix):
    """Convert generated PNG slides to TikTok-compatible JPEGs and host them on R2."""
    from PIL import Image

    image_urls = []
    with tempfile.TemporaryDirectory(prefix="tiktok-photo-") as temp_dir:
        for index, image_path in enumerate(image_paths):
            output_path = os.path.join(temp_dir, f"slide_{index + 1:02d}.jpg")
            with Image.open(image_path) as source:
                image = source.convert("RGB")
                image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                image.save(
                    output_path,
                    format="JPEG",
                    quality=95,
                    subsampling=0,
                    optimize=True,
                )

            if os.path.getsize(output_path) > 20 * 1024 * 1024:
                raise RuntimeError(
                    f"TikTok carousel image exceeds the 20 MB limit: {image_path}"
                )
            image_urls.append(
                storage.upload_public_file(
                    output_path,
                    f"{object_prefix}/slide_{index + 1:02d}.jpg",
                )
            )
    return image_urls


def post_via_tiktok_api(media_path, caption, access_token):
    """
    Official TikTok Content Posting API v2.
    https://developers.tiktok.com/doc/content-posting-api-reference-direct-post
    """
    if os.path.isdir(media_path):
        print("ℹ️ TikTok API Photo Mode requires pre-hosted public HTTPS image URLs.")
        print("   Falling back to local helper / webhook.")
        local_macos_helper(media_path, caption)
        return None

    print("📡 Initializing TikTok direct post upload...")
    video_size = os.path.getsize(media_path)
    
    init_url = "https://open.tiktokapis.com/v2/post/publish/video/init/"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8"
    }
    
    payload = {
        "post_info": {
            "title": caption[:150],
            "privacy_level": "PUBLIC_TO_EVERYONE",
            "disable_duet": False,
            "disable_stitch": False,
            "disable_comment": False,
            "video_cover_timestamp_ms": 1000
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": video_size,
            "chunk_size": video_size,
            "total_chunk_count": 1
        }
    }

    resp = requests.post(init_url, headers=headers, json=payload)
    if resp.status_code != 200:
        raise RuntimeError(f"TikTok init failed: {resp.text}")

    data = resp.json().get("data", {})
    upload_url = data.get("upload_url")
    publish_id = data.get("publish_id")

    if not upload_url:
        raise RuntimeError(f"No upload URL returned by TikTok: {resp.text}")

    print("📤 Uploading video binary to TikTok...")
    with open(media_path, "rb") as f:
        video_bytes = f.read()

    upload_headers = {
        "Content-Type": "video/mp4",
        "Content-Range": f"bytes 0-{video_size - 1}/{video_size}"
    }
    upload_resp = requests.put(upload_url, headers=upload_headers, data=video_bytes)
    if upload_resp.status_code not in [200, 201, 206]:
        raise RuntimeError(f"TikTok upload failed: {upload_resp.text}")

    print(f"🎉 Success! Video posted to TikTok (Publish ID: {publish_id})")
    return publish_id

def post_via_webhook(media_path, caption, webhook_url):
    """
    Sends notification or video/photos payload to a Make.com, Zapier, or Buffer webhook.
    """
    print(f"📡 Sending media to social scheduler webhook: {webhook_url}")
    if os.path.isdir(media_path):
        files = []
        file_handles = []
        try:
            sorted_files = sorted([f for f in os.listdir(media_path) if f.endswith('.png')])
            for sf in sorted_files:
                fh = open(os.path.join(media_path, sf), "rb")
                file_handles.append(fh)
                files.append(("files", (sf, fh, "image/png")))
            resp = requests.post(webhook_url, data={"caption": caption}, files=files)
        finally:
            for fh in file_handles:
                fh.close()
    else:
        with open(media_path, "rb") as f:
            resp = requests.post(webhook_url, data={"caption": caption}, files={"file": f})

    if resp.status_code in [200, 201, 202]:
        print("🎉 Successfully dispatched to scheduler webhook!")
        return True
    else:
        print(f"Webhook response error ({resp.status_code}): {resp.text}")
        return False

def local_macos_helper(media_path, caption):
    """
    Opens TikTok Creator Center in browser and reveals video/carousel folder in Finder.
    Copies the caption to clipboard.
    """
    print("\n💡 macOS Local Helper (TikTok):")
    print("   1. Opening TikTok Creator Center in your browser...")
    print("   2. Revealing media in Finder...")
    print("   3. Copied caption to your clipboard (Cmd+V)!")

    # Copy caption to clipboard
    try:
        p = subprocess.Popen('pbcopy', env={'LANG': 'en_US.UTF-8'}, stdin=subprocess.PIPE)
        p.communicate(caption.encode('utf-8'))
    except Exception:
        pass

    # Reveal in Finder
    if os.path.exists(media_path):
        if os.path.isdir(media_path):
            subprocess.run(["open", media_path])
        else:
            subprocess.run(["open", "-R", media_path])

    # Open TikTok Creator Center
    import webbrowser
    webbrowser.open("https://www.tiktok.com/creator-center/upload")

def main():
    parser = argparse.ArgumentParser(description="Upload or dispatch media to TikTok")
    parser.add_argument("--media", "--video", dest="media", required=True, help="Path to MP4 file or carousel folder")
    parser.add_argument("--caption", help="TikTok caption/title")
    parser.add_argument("--access-token", help="TikTok API access token")
    parser.add_argument("--webhook", help="Webhook URL for social scheduler (Buffer/Zapier/Make)")
    args = parser.parse_args()

    if not os.path.exists(args.media):
        print(f"❌ Media file/folder not found: {args.media}")
        sys.exit(1)

    caption = args.caption or (
        "Can you guess today's movie from real Letterboxd reviews? 🍿 "
        "Play free at guessthemovie.me #Letterboxd #MovieTrivia #GuessTheMovie #Cinema #Movies #Film"
    )

    token = args.access_token or os.environ.get("TIKTOK_ACCESS_TOKEN")
    webhook = args.webhook or os.environ.get("TIKTOK_WEBHOOK_URL") or os.environ.get("SOCIAL_WEBHOOK_URL")

    if token and not os.path.isdir(args.media):
        try:
            post_via_tiktok_api(args.media, caption, token)
        except Exception as e:
            print(f"API upload failed: {e}")
            local_macos_helper(args.media, caption)
    elif webhook:
        post_via_webhook(args.media, caption, webhook)
    else:
        local_macos_helper(args.media, caption)

if __name__ == "__main__":
    main()
