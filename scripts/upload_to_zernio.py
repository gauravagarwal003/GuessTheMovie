#!/usr/bin/env python3
"""
upload_to_zernio.py
Publishes daily photo carousels or videos to TikTok (and optional Reels/carousels
to Instagram) through the Zernio API using `zernio-sdk`.

Features:
- `--list-accounts`: Lists connected Zernio social accounts and IDs.
- `--carousel <dir>`: Converts PNG slides to JPEG, uploads via `/v1/media/presign`,
  and publishes (or drafts) via `POST /v1/posts`.
- `--video <mp4>`: Uploads an MP4 video via `/v1/media/presign` and publishes via
  `POST /v1/posts` (for Instagram Reels or TikTok video posts / fallbacks).
"""

import argparse
import mimetypes
import os
import re
import sys
import tempfile
import requests
from PIL import Image

SUPPORTED_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
MAX_TIKTOK_SLIDES = 35
MAX_INSTAGRAM_SLIDES = 20
MAX_TIKTOK_IMAGE_BYTES = 20 * 1024 * 1024
MAX_TIKTOK_TITLE_CHARS = 90
MAX_TIKTOK_DESC_CHARS = 4000
MAX_TIKTOK_VIDEO_CAPTION_CHARS = 2200
MAX_INSTAGRAM_CAPTION_CHARS = 2200


class ZernioPublishError(RuntimeError):
    """Raised when Zernio rejects or fails to publish a post for a platform."""


def get_zernio_client(api_key=None):
    """Return an authenticated Zernio SDK client using `ZERNIO_API_KEY`."""
    try:
        from zernio import Zernio
    except ImportError as exc:
        raise RuntimeError(
            "Zernio publishing requires `zernio-sdk` (`pip install zernio-sdk`)."
        ) from exc

    resolved_key = api_key or os.environ.get("ZERNIO_API_KEY")
    if not resolved_key:
        raise RuntimeError("Zernio API key is required. Set ZERNIO_API_KEY.")
    return Zernio(api_key=resolved_key)


def list_connected_accounts(client, platform=None):
    """Return connected Zernio accounts as normalized dicts."""
    response = client.accounts.list(platform=platform)
    accounts = []
    for account in getattr(response, "accounts", None) or []:
        raw_platform = getattr(account, "platform", "")
        platform_name = getattr(raw_platform, "value", raw_platform) or ""
        accounts.append(
            {
                "id": account.field_id,
                "platform": str(platform_name).lower(),
                "username": getattr(account, "username", None),
                "displayName": getattr(account, "display_name", None),
                "isActive": bool(getattr(account, "is_active", True)),
            }
        )
    return accounts


def list_commercial_music(client, account_id=None, query=None):
    """Return TikTok Commercial Music Library tracks available via Zernio."""
    resolved_account_id = resolve_account_id(client, "tiktok", account_id)
    response = client.accounts.list_tik_tok_commercial_music(resolved_account_id)
    tracks = []
    q = (query or "").strip().lower()
    for track in response.get("tracks", []):
        clip = track.get("clip") or {}
        track_id = clip.get("id") or track.get("id")
        if not track_id:
            continue
        item = {
            "id": track_id,
            "fullTrackId": track.get("id"),
            "name": track.get("name", ""),
            "artist": track.get("artist", ""),
            "genres": track.get("genres") or [],
            "durationSec": (clip.get("durationSec") or track.get("durationSec") or 0),
            "previewUrl": clip.get("previewUrl") or track.get("previewUrl"),
        }
        if q:
            haystack = " ".join(
                [item["name"], item["artist"], " ".join(item["genres"])]
            ).lower()
            if q not in haystack:
                continue
        tracks.append(item)
    return tracks


def resolve_account_id(client, platform, account_id=None):
    """Use an explicit account ID or auto-select the sole active account for `platform`."""
    if account_id and account_id.strip():
        return account_id.strip()

    target_platform = platform.strip().lower()
    matches = [
        acct
        for acct in list_connected_accounts(client, platform=target_platform)
        if acct["platform"] == target_platform and acct["isActive"]
    ]
    if not matches:
        raise RuntimeError(
            f"No active {target_platform} account is connected in Zernio. "
            "Connect it in the Zernio dashboard first."
        )
    if len(matches) > 1:
        ids = ", ".join(f"{acct['id']} (@{acct['username'] or 'unknown'})" for acct in matches)
        raise RuntimeError(
            f"Multiple active {target_platform} accounts found in Zernio ({ids}). "
            f"Set ZERNIO_{target_platform.upper()}_ACCOUNT_ID."
        )
    return matches[0]["id"]


def _guess_content_type(file_path, explicit_type=None):
    if explicit_type:
        return explicit_type
    ext = os.path.splitext(file_path)[1].lower()
    overrides = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
    }
    if ext in overrides:
        return overrides[ext]
    guessed, _ = mimetypes.guess_type(file_path)
    return guessed or "application/octet-stream"


def upload_file_to_zernio(client, file_path, content_type=None):
    """Upload a local media file via `/v1/media/presign` and return its public URL."""
    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"Media file not found: {file_path}")

    resolved_type = _guess_content_type(file_path, content_type)
    file_size = os.path.getsize(file_path)
    presigned = client.media.get_media_presigned_url(
        filename=os.path.basename(file_path),
        content_type=resolved_type,
        size=file_size,
    )
    upload_url = presigned.get("uploadUrl")
    public_url = presigned.get("publicUrl")
    if not upload_url or not public_url:
        raise RuntimeError(f"Zernio presign returned an incomplete payload: {presigned}")

    with open(file_path, "rb") as media_file:
        put_response = requests.put(
            upload_url,
            data=media_file,
            headers={"Content-Type": resolved_type},
            timeout=180,
        )
    if put_response.status_code not in (200, 201, 204):
        raise RuntimeError(
            f"Zernio media upload failed for {os.path.basename(file_path)} "
            f"({put_response.status_code}): {put_response.text}"
        )
    return public_url


def collect_carousel_slides(carousel_dir):
    """Return sorted image paths from a generated carousel directory."""
    if not os.path.isdir(carousel_dir):
        raise FileNotFoundError(f"Carousel directory not found: {carousel_dir}")

    all_images = sorted(
        f
        for f in os.listdir(carousel_dir)
        if f.lower().endswith(SUPPORTED_IMAGE_EXTS)
    )
    numbered = [f for f in all_images if f.lower().startswith("slide_")]
    selected = numbered or all_images
    if not selected:
        raise FileNotFoundError(f"No carousel image slides found in {carousel_dir}")
    return [os.path.join(carousel_dir, name) for name in selected]


def upload_carousel_slides(client, image_paths):
    """Convert carousel slides to TikTok-compatible JPEGs and upload each to Zernio."""
    public_urls = []
    with tempfile.TemporaryDirectory(prefix="zernio-carousel-") as temp_dir:
        for idx, image_path in enumerate(image_paths, 1):
            out_path = os.path.join(temp_dir, f"slide_{idx:02d}.jpg")
            with Image.open(image_path) as source:
                rgb_image = source.convert("RGB")
                rgb_image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                rgb_image.save(
                    out_path,
                    format="JPEG",
                    quality=95,
                    subsampling=0,
                    optimize=True,
                )

            if os.path.getsize(out_path) > MAX_TIKTOK_IMAGE_BYTES:
                raise RuntimeError(
                    f"Converted slide exceeds TikTok 20 MB image limit: {image_path}"
                )

            public_url = upload_file_to_zernio(client, out_path, content_type="image/jpeg")
            print(f"   ✓ Uploaded slide {idx}/{len(image_paths)}")
            public_urls.append(public_url)
    return public_urls


def build_tiktok_photo_title(title_or_caption):
    """Build a clean <=90-char photo title (stripping hashtags and URLs)."""
    raw = (title_or_caption or "").splitlines()[0] if title_or_caption else ""
    cleaned = re.sub(r"https?://\S+|\bguessthemovie\.me\S*", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"#(?=\S*[A-Za-z_])\S+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = "Can you guess today's movie from Letterboxd reviews?"
    return cleaned[:MAX_TIKTOK_TITLE_CHARS]


def _extract_post_error_detail(result, post, failed_entries):
    """Extract the most informative error detail from a failed Zernio post response."""
    for entry in failed_entries:
        for key in ("errorMessage", "error", "platformError"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if value:
                return str(value)
        return str(entry)

    for key in ("errorMessage", "error"):
        value = post.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if value:
            return str(value)
    return str(result)


def _validate_post_response(result, target_platform, *, dry_run=False):
    if dry_run:
        if not result.get("canPublish", False):
            raise ZernioPublishError(f"Zernio dry-run rejected {target_platform} post: {result}")
        return result

    post = result.get("post") or {}
    post_id = post.get("_id") or post.get("id")
    if not post_id:
        raise ZernioPublishError(f"Zernio create_post returned no post ID: {result}")

    platform_entries = [
        entry
        for entry in post.get("platforms", [])
        if str(entry.get("platform", "")).lower() == target_platform
    ]
    failed_entries = [
        entry for entry in platform_entries if entry.get("status") in ("failed", "cancelled")
    ]
    if post.get("status") in ("failed", "cancelled") or failed_entries:
        detail = _extract_post_error_detail(result, post, failed_entries)
        raise ZernioPublishError(f"Zernio {target_platform} post failed: {detail}")
    return post


def _dispatch_tiktok_post(
    zernio_client,
    resolved_account_id,
    *,
    content,
    media_items,
    tiktok_settings,
    mode_label,
    dry_run=False,
):
    print(f"🚀 Dispatching TikTok {mode_label} via Zernio (account {resolved_account_id})...")
    result = zernio_client.posts.create_post(
        content=content,
        media_items=media_items,
        platforms=[{"platform": "tiktok", "accountId": resolved_account_id}],
        publish_now=True,
        dry_run=dry_run,
        tiktok_settings=tiktok_settings,
    )
    validated = _validate_post_response(result, "tiktok", dry_run=dry_run)
    if dry_run:
        print(f"✅ Zernio dry-run passed for TikTok: {validated}")
    else:
        print(
            f"🎉 TikTok {mode_label} submitted via Zernio "
            f"(Post ID: {validated.get('_id')}, status: {validated.get('status')})"
        )
    return validated


def post_carousel_to_tiktok(
    carousel_dir,
    caption,
    *,
    title=None,
    api_key=None,
    account_id=None,
    privacy_level="PUBLIC_TO_EVERYONE",
    allow_comment=True,
    auto_add_music=True,
    music_id=None,
    draft=False,
    dry_run=False,
    client=None,
):
    """Upload carousel slides and publish (or draft) a TikTok photo carousel via Zernio."""
    slide_paths = collect_carousel_slides(carousel_dir)
    if len(slide_paths) > MAX_TIKTOK_SLIDES:
        raise ValueError(f"TikTok Photo Mode supports at most {MAX_TIKTOK_SLIDES} images.")

    zernio_client = client or get_zernio_client(api_key)
    resolved_account_id = resolve_account_id(zernio_client, "tiktok", account_id)

    print(f"📡 Uploading {len(slide_paths)} carousel slides to Zernio media storage...")
    image_urls = upload_carousel_slides(zernio_client, slide_paths)

    tiktok_settings = {
        "privacy_level": privacy_level,
        "allow_comment": allow_comment,
        "media_type": "photo",
        "photo_cover_index": 0,
        "description": (caption or "")[:MAX_TIKTOK_DESC_CHARS],
        "content_preview_confirmed": True,
        "express_consent_given": True,
    }
    if draft:
        tiktok_settings["draft"] = True
    elif music_id and str(music_id).strip():
        tiktok_settings["musicSoundInfo"] = {"musicSoundId": str(music_id).strip()}
    else:
        tiktok_settings["auto_add_music"] = auto_add_music

    mode_label = "Creator Inbox draft" if draft else "direct photo carousel"
    return _dispatch_tiktok_post(
        zernio_client,
        resolved_account_id,
        content=build_tiktok_photo_title(title or caption),
        media_items=[{"type": "image", "url": url} for url in image_urls],
        tiktok_settings=tiktok_settings,
        mode_label=mode_label,
        dry_run=dry_run,
    )


def post_video_to_tiktok(
    video_path,
    caption,
    *,
    api_key=None,
    account_id=None,
    privacy_level="PUBLIC_TO_EVERYONE",
    allow_comment=True,
    allow_duet=True,
    allow_stitch=True,
    video_cover_timestamp_ms=1000,
    draft=False,
    dry_run=False,
    client=None,
):
    """Upload an MP4 video and publish (or draft) a TikTok video post via Zernio."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"TikTok video file not found: {video_path}")

    zernio_client = client or get_zernio_client(api_key)
    resolved_account_id = resolve_account_id(zernio_client, "tiktok", account_id)

    print("📡 Uploading TikTok MP4 video to Zernio media storage...")
    video_url = upload_file_to_zernio(zernio_client, video_path, content_type="video/mp4")

    tiktok_settings = {
        "privacy_level": privacy_level,
        "allow_comment": allow_comment,
        "allow_duet": allow_duet,
        "allow_stitch": allow_stitch,
        "media_type": "video",
        "video_cover_timestamp_ms": video_cover_timestamp_ms,
        "content_preview_confirmed": True,
        "express_consent_given": True,
    }
    if draft:
        tiktok_settings["draft"] = True

    mode_label = "Creator Inbox video draft" if draft else "direct video"
    return _dispatch_tiktok_post(
        zernio_client,
        resolved_account_id,
        content=(caption or "")[:MAX_TIKTOK_VIDEO_CAPTION_CHARS],
        media_items=[{"type": "video", "url": video_url}],
        tiktok_settings=tiktok_settings,
        mode_label=mode_label,
        dry_run=dry_run,
    )


def post_to_tiktok(
    caption,
    *,
    carousel_dir=None,
    video_path=None,
    title=None,
    media_type="carousel",
    fallback_to_video=True,
    api_key=None,
    account_id=None,
    privacy_level="PUBLIC_TO_EVERYONE",
    allow_comment=True,
    allow_duet=True,
    allow_stitch=True,
    auto_add_music=True,
    music_id=None,
    video_cover_timestamp_ms=1000,
    draft=False,
    dry_run=False,
    client=None,
):
    """Publish a TikTok carousel (with optional MP4 fallback) or MP4 video via Zernio."""
    resolved_media_type = (media_type or "carousel").strip().lower()
    if resolved_media_type not in {"carousel", "video"}:
        raise ValueError(f"Unsupported TikTok media_type: {media_type}")

    def _publish_video():
        return post_video_to_tiktok(
            video_path,
            caption,
            api_key=api_key,
            account_id=account_id,
            privacy_level=privacy_level,
            allow_comment=allow_comment,
            allow_duet=allow_duet,
            allow_stitch=allow_stitch,
            video_cover_timestamp_ms=video_cover_timestamp_ms,
            draft=draft,
            dry_run=dry_run,
            client=client,
        )

    if resolved_media_type == "video":
        if not video_path:
            raise ValueError("TikTok video publishing requires `video_path`.")
        return _publish_video()

    if not carousel_dir:
        raise ValueError("TikTok carousel publishing requires `carousel_dir`.")

    try:
        return post_carousel_to_tiktok(
            carousel_dir,
            caption,
            title=title,
            api_key=api_key,
            account_id=account_id,
            privacy_level=privacy_level,
            allow_comment=allow_comment,
            auto_add_music=auto_add_music,
            music_id=music_id,
            draft=draft,
            dry_run=dry_run,
            client=client,
        )
    except ZernioPublishError as exc:
        if dry_run or not fallback_to_video or not video_path:
            raise
        print(f"⚠️ TikTok carousel failed ({exc}); falling back to TikTok video upload...")
        return _publish_video()


def post_to_instagram(
    caption,
    *,
    video_path=None,
    carousel_dir=None,
    api_key=None,
    account_id=None,
    share_to_feed=True,
    dry_run=False,
    client=None,
):
    """Upload a Reel MP4 (preferred) or photo carousel and publish to Instagram via Zernio."""
    if not video_path and not carousel_dir:
        raise ValueError("Instagram publishing via Zernio requires `video_path` or `carousel_dir`.")

    zernio_client = client or get_zernio_client(api_key)
    resolved_account_id = resolve_account_id(zernio_client, "instagram", account_id)

    platform_entry = {"platform": "instagram", "accountId": resolved_account_id}
    if video_path:
        print("📡 Uploading Reel MP4 to Zernio media storage...")
        video_url = upload_file_to_zernio(zernio_client, video_path, content_type="video/mp4")
        media_items = [{"type": "video", "url": video_url}]
        platform_entry["platformSpecificData"] = {"shareToFeed": share_to_feed}
        media_label = "Reel"
    else:
        slide_paths = collect_carousel_slides(carousel_dir)[:MAX_INSTAGRAM_SLIDES]
        print(f"📡 Uploading {len(slide_paths)} Instagram carousel slides to Zernio...")
        image_urls = upload_carousel_slides(zernio_client, slide_paths)
        media_items = [{"type": "image", "url": url} for url in image_urls]
        media_label = "Carousel"

    if dry_run:
        # Zernio's server-side dryRun only accepts TikTok; local media upload + payload check already succeeded.
        preview = {
            "dryRun": True,
            "canPublish": True,
            "instagram": {
                "accountId": resolved_account_id,
                "mediaType": media_label.lower(),
                "mediaCount": len(media_items),
            },
        }
        print(f"✅ Zernio dry-run passed for Instagram: {preview}")
        return preview

    print(f"🚀 Publishing Instagram {media_label} via Zernio (account {resolved_account_id})...")
    result = zernio_client.posts.create_post(
        content=(caption or "")[:MAX_INSTAGRAM_CAPTION_CHARS],
        media_items=media_items,
        platforms=[platform_entry],
        publish_now=True,
    )
    validated = _validate_post_response(result, "instagram", dry_run=False)
    print(
        f"🎉 Instagram {media_label} published via Zernio "
        f"(Post ID: {validated.get('_id')}, status: {validated.get('status')})"
    )
    return validated


def main():
    parser = argparse.ArgumentParser(description="Upload and publish social posts via Zernio API")
    parser.add_argument("--list-accounts", action="store_true", help="List connected Zernio accounts")
    parser.add_argument("--list-music", action="store_true", help="List TikTok Commercial Music tracks via Zernio")
    parser.add_argument("--music-query", help="Optional filter for --list-music (name, artist, or genre)")
    parser.add_argument("--platform", choices=["tiktok", "instagram"], default="tiktok", help="Target platform")
    parser.add_argument("--carousel", help="Path to generated carousel directory")
    parser.add_argument("--video", help="Path to generated MP4 video (Instagram Reel or TikTok video)")
    parser.add_argument("--title", help="Short TikTok photo title (<=90 chars)")
    parser.add_argument("--caption", help="Full post caption")
    parser.add_argument("--account-id", help="Explicit Zernio accountId")
    parser.add_argument("--api-key", help="Zernio API key (defaults to ZERNIO_API_KEY)")
    parser.add_argument("--music-id", help="TikTok Commercial Music ID (clip.id from --list-music)")
    parser.add_argument("--draft", action="store_true", help="Send TikTok post as Creator Inbox draft")
    parser.add_argument("--no-auto-music", action="store_true", help="Disable auto_add_music on TikTok carousel")
    parser.add_argument(
        "--fallback-to-video",
        action="store_true",
        help="When posting a TikTok carousel with --video, fall back to MP4 video if carousel fails",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate without publishing")
    args = parser.parse_args()

    client = get_zernio_client(args.api_key)
    if args.list_accounts:
        for acct in list_connected_accounts(client):
            status = "active" if acct["isActive"] else "inactive"
            print(f"{acct['platform']}: {acct['id']} (@{acct['username']}) [{status}]")
        return

    if args.list_music:
        tracks = list_commercial_music(
            client,
            account_id=args.account_id or os.environ.get("ZERNIO_TIKTOK_ACCOUNT_ID"),
            query=args.music_query,
        )
        for track in tracks:
            genres = ", ".join(track["genres"]) or "ALL"
            print(
                f"{track['id']} | {track['name']} — {track['artist']} "
                f"[{genres}, {track['durationSec']}s]"
            )
        return

    caption = args.caption or (
        "Can you guess today's movie from 5 real Letterboxd reviews? 🍿 "
        "Swipe for clues and drop your guess in the comments! "
        "Play daily free at guessthemovie.me\n\n"
        "#Letterboxd #MovieTrivia #GuessTheMovie #Film #Cinema"
    )

    if args.platform == "tiktok":
        if not args.carousel and not args.video:
            print("❌ Error: TikTok Zernio upload requires --carousel <dir> or --video <mp4>.")
            sys.exit(1)
        if args.carousel and args.video and not args.fallback_to_video:
            print(
                "❌ Error: Pass either --carousel or --video for TikTok, "
                "or add --fallback-to-video to use --video only as a carousel fallback."
            )
            sys.exit(1)

        resolved_account_id = args.account_id or os.environ.get("ZERNIO_TIKTOK_ACCOUNT_ID")
        if args.carousel:
            post_to_tiktok(
                caption,
                carousel_dir=args.carousel,
                video_path=args.video,
                title=args.title,
                media_type="carousel",
                fallback_to_video=args.fallback_to_video,
                account_id=resolved_account_id,
                auto_add_music=not args.no_auto_music,
                music_id=args.music_id or os.environ.get("ZERNIO_TIKTOK_MUSIC_ID"),
                draft=args.draft,
                dry_run=args.dry_run,
                client=client,
            )
        else:
            post_video_to_tiktok(
                args.video,
                caption,
                account_id=resolved_account_id,
                draft=args.draft,
                dry_run=args.dry_run,
                client=client,
            )
        return

    post_to_instagram(
        caption,
        video_path=args.video,
        carousel_dir=args.carousel,
        account_id=args.account_id or os.environ.get("ZERNIO_INSTAGRAM_ACCOUNT_ID"),
        dry_run=args.dry_run,
        client=client,
    )


if __name__ == "__main__":
    main()
