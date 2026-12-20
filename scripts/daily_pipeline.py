#!/usr/bin/env python3
"""
daily_pipeline.py
The single master orchestrator that:
1. Detects today's movie
2. Renders the 1080x1920 video (with synchronized audio for YouTube Shorts)
3. Renders the 7-slide photo carousel (for TikTok Photo Mode & Instagram)
4. Posts to YouTube Shorts (automated via YouTube Data API v3)
5. Sends the carousel to TikTok's inbox so the creator can add audio and publish
6. Publishes an Instagram Reel with audio selected through Meta's Audio API
7. Generates Letterboxd reviewer outreach links
"""

import os
import sys
import json
import argparse
import subprocess
from datetime import datetime, timedelta, timezone
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

from generate_short_video import (
    generate_video_for_date,
    load_movie_details,
    get_movie_number_str,
    resolve_target_date
)
from generate_carousel import generate_carousel_for_date
from review_commenter import generate_comments_for_date

if __package__:
    from .social_media_storage import R2MediaStore
else:
    from social_media_storage import R2MediaStore


def run_pipeline(date_str=None, make_carousel=True, make_video=True, 
                 upload_youtube=False, upload_tiktok=False, upload_instagram=False,
                 tiktok_media_type=None, tiktok_video_fallback=None):
    tiktok_mode = os.environ.get("TIKTOK_PUBLISH_MODE", "disabled").strip().lower()
    instagram_mode = os.environ.get("INSTAGRAM_PUBLISH_MODE", "disabled").strip().lower()
    resolved_tiktok_media_type = (
        tiktok_media_type or os.environ.get("ZERNIO_TIKTOK_MEDIA_TYPE") or "carousel"
    ).strip().lower()
    if tiktok_video_fallback is None:
        raw_fallback = os.environ.get("ZERNIO_TIKTOK_VIDEO_FALLBACK", "true").strip().lower()
        tiktok_video_fallback = raw_fallback not in {"0", "false", "no", "off"}
    if upload_tiktok and tiktok_mode not in {"disabled", "buffer", "inbox_upload", "zernio"}:
        raise ValueError(f"Unsupported TIKTOK_PUBLISH_MODE: {tiktok_mode}")
    if upload_tiktok and tiktok_mode == "zernio" and resolved_tiktok_media_type not in {"carousel", "video"}:
        raise ValueError(f"Unsupported ZERNIO_TIKTOK_MEDIA_TYPE: {resolved_tiktok_media_type}")
    if upload_instagram and instagram_mode not in {"disabled", "buffer", "meta_audio", "zernio"}:
        raise ValueError(f"Unsupported INSTAGRAM_PUBLISH_MODE: {instagram_mode}")

    # 1. Resolve target date
    date_str = resolve_target_date(date_str)

    movie_json_path = os.path.join(BASE_DIR, "movies", f"{date_str}.json")
    if not os.path.exists(movie_json_path):
        print(f"❌ Error: Movie data file for {date_str} does not exist at {movie_json_path}")
        return False

    with open(movie_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    movie_id = data.get("movieID")
    title, year, _ = load_movie_details(movie_id)
    movie_num = get_movie_number_str(date_str)

    print(f"\n=======================================================")
    print(f"🎬 Daily Media Pipeline: {title} ({year})")
    print(f"   Date: {date_str} | {movie_num}")
    print(f"=======================================================\n")

    # 2. Render Video (with synchronized audio for YouTube Shorts / Reels)
    video_path = None
    if make_video:
        print("▶️ Step 1: Rendering YouTube Shorts Video with AAC Audio (MP4)...")
        video_path = generate_video_for_date(date_str)

    # 3. Render Photo Carousel (for TikTok Photo Mode & Instagram Carousels)
    carousel_dir = None
    if make_carousel:
        print("\n▶️ Step 2: Rendering 7-Slide Photo Carousel (TikTok / Instagram)...")
        carousel_dir, _ = generate_carousel_for_date(date_str)

    # Shared Captions
    yt_title = f"Can you guess {movie_num} from Letterboxd reviews? 🍿 #Shorts"
    yt_desc = (
        f"Can you guess {title} ({year}) from 5 real Letterboxd reviews?\n\n"
        f"Play the daily game completely free at: https://guessthemovie.me/\n"
        f"Over 300+ past games available in the archive!\n\n"
        f"#Letterboxd #Movies #MovieTrivia #GuessTheMovie #Film #Cinema #Shorts"
    )
    social_caption = (
        f"Can you guess {movie_num} from 5 real Letterboxd reviews? 🍿 "
        f"Swipe for clues and drop your guess in the comments! "
        f"Play daily free at guessthemovie.me\n\n"
        f"#Letterboxd #MovieTrivia #GuessTheMovie #Film #Cinema"
    )

    # 4. Post to YouTube Shorts
    youtube_upload_error = None
    if upload_youtube and video_path:
        print("\n▶️ Step 3: Uploading to YouTube Shorts...")
        try:
            import upload_to_youtube
            client_secrets = os.path.join(os.path.dirname(__file__), "client_secrets.json")
            service = upload_to_youtube.get_authenticated_service(client_secrets)
            tags = ["Letterboxd", "Guess The Movie", "Movie Trivia", "Film", "Cinema", "Shorts"]
            upload_to_youtube.upload_short(service, video_path, yt_title, yt_desc, tags, privacy_status="public")
        except Exception as e:
            print(f"⚠️ YouTube upload error: {e}")
            youtube_upload_error = e

    # Buffer reminders are still available as an explicit fallback mode.
    buffer_api_key = os.environ.get("BUFFER_API_KEY") or os.environ.get("BUFFER_ACCESS_TOKEN")
    buffer_channels = [p.strip() for p in os.environ.get("BUFFER_CHANNEL_IDS", "").split(",") if p.strip()]
    buffer_reminder_due_at = (
        datetime.now(timezone.utc) + timedelta(minutes=5)
    ).isoformat(timespec="seconds").replace("+00:00", "Z")
    social_dispatch_errors = []
    r2_media_store = None

    def get_r2_media_store():
        nonlocal r2_media_store
        if r2_media_store is None:
            r2_media_store = R2MediaStore.from_environment()
        return r2_media_store

    # 5. Send the photo carousel (or video / fallback video) to TikTok.
    if upload_tiktok:
        if tiktok_mode == "disabled":
            print("\n⏭️ TikTok publishing is disabled (TIKTOK_PUBLISH_MODE=disabled).")
        else:
            step_label = (
                "TikTok video"
                if tiktok_mode == "zernio" and resolved_tiktok_media_type == "video"
                else "TikTok carousel"
            )
            print(f"\n▶️ Step 4: Sending {step_label} ({tiktok_mode})...")
            try:
                if tiktok_mode == "inbox_upload":
                    import upload_to_tiktok
                    if not carousel_dir:
                        raise RuntimeError("TikTok Photo Mode requires the generated carousel.")
                    client_key = os.environ.get("TIKTOK_CLIENT_KEY")
                    client_secret = os.environ.get("TIKTOK_CLIENT_SECRET")
                    if not client_key or not client_secret:
                        raise RuntimeError(
                            "TikTok inbox upload requires TIKTOK_CLIENT_KEY and "
                            "TIKTOK_CLIENT_SECRET."
                        )

                    store = get_r2_media_store()
                    state_key = "oauth/tiktok.json"
                    token_state = store.read_private_json(state_key) or {}
                    refresh_token = token_state.get("refresh_token") or os.environ.get(
                        "TIKTOK_REFRESH_TOKEN"
                    )
                    if not refresh_token:
                        raise RuntimeError(
                            "TikTok inbox upload needs TIKTOK_REFRESH_TOKEN for its "
                            "first run or a saved token in the private R2 state bucket."
                        )

                    token_data = upload_to_tiktok.refresh_access_token(
                        client_key,
                        client_secret,
                        refresh_token,
                    )
                    store.write_private_json(
                        state_key,
                        {
                            "refresh_token": token_data["refresh_token"],
                            "open_id": token_data.get("open_id"),
                        },
                    )

                    run_id = os.environ.get("GITHUB_RUN_ID", "local")
                    image_paths = sorted(
                        os.path.join(carousel_dir, name)
                        for name in os.listdir(carousel_dir)
                        if name.lower().endswith(".png")
                    )
                    if not image_paths:
                        raise RuntimeError("No PNG carousel slides were generated.")

                    image_urls = upload_to_tiktok.upload_carousel_images_to_public_storage(
                        image_paths,
                        store,
                        f"{date_str}/{run_id}/tiktok",
                    )
                    publish_id = upload_to_tiktok.post_photo_inbox_upload(
                        image_urls,
                        social_caption,
                        token_data["access_token"],
                    )
                    print(f"   TikTok upload ID: {publish_id}")
                elif tiktok_mode == "zernio":
                    if __package__:
                        from . import upload_to_zernio
                    else:
                        import upload_to_zernio

                    tiktok_draft = os.environ.get("ZERNIO_TIKTOK_DRAFT", "").strip().lower() == "true"
                    tiktok_music_id = os.environ.get("ZERNIO_TIKTOK_MUSIC_ID", "").strip() or None
                    tiktok_account_id = os.environ.get("ZERNIO_TIKTOK_ACCOUNT_ID")
                    tiktok_title = f"Can you guess {movie_num} from Letterboxd reviews?"
                    if resolved_tiktok_media_type == "video":
                        if not video_path:
                            raise RuntimeError("TikTok video publishing requires the generated video.")
                        upload_to_zernio.post_video_to_tiktok(
                            video_path,
                            social_caption,
                            account_id=tiktok_account_id,
                            draft=tiktok_draft,
                        )
                    else:
                        if not carousel_dir:
                            raise RuntimeError("TikTok Photo Mode requires the generated carousel.")
                        try:
                            upload_to_zernio.post_carousel_to_tiktok(
                                carousel_dir,
                                social_caption,
                                title=tiktok_title,
                                account_id=tiktok_account_id,
                                auto_add_music=not tiktok_draft and not tiktok_music_id,
                                music_id=tiktok_music_id,
                                draft=tiktok_draft,
                            )
                        except Exception as carousel_exc:
                            publish_error_cls = getattr(upload_to_zernio, "ZernioPublishError", None)
                            if not isinstance(publish_error_cls, type):
                                publish_error_cls = RuntimeError
                            if (
                                tiktok_video_fallback
                                and video_path
                                and isinstance(carousel_exc, publish_error_cls)
                            ):
                                print(
                                    f"⚠️ TikTok carousel failed ({carousel_exc}); "
                                    "falling back to TikTok video upload..."
                                )
                                upload_to_zernio.post_video_to_tiktok(
                                    video_path,
                                    social_caption,
                                    account_id=tiktok_account_id,
                                    draft=tiktok_draft,
                                )
                            else:
                                raise
                elif tiktok_mode == "buffer":
                    if not carousel_dir:
                        raise RuntimeError("TikTok Photo Mode requires the generated carousel.")
                    if buffer_api_key and buffer_channels:
                        import upload_to_buffer
                        created = upload_to_buffer.post_carousel_to_buffer(
                            carousel_dir,
                            social_caption,
                            buffer_api_key,
                            buffer_channels,
                            due_at=buffer_reminder_due_at,
                            services=["tiktok"],
                            notification=True,
                        )
                        if not created:
                            raise RuntimeError("Buffer did not create a TikTok carousel reminder.")
                    else:
                        raise RuntimeError(
                            "TIKTOK_PUBLISH_MODE=buffer requires BUFFER_API_KEY and "
                            "BUFFER_CHANNEL_IDS."
                        )
            except Exception as e:
                print(f"⚠️ {step_label} dispatch error: {e}")
                social_dispatch_errors.append(f"TikTok: {e}")

    # 6. Send the generated video to Instagram as a Reel with a trending audio asset.
    if upload_instagram:
        if instagram_mode == "disabled":
            print("\n⏭️ Instagram publishing is disabled (INSTAGRAM_PUBLISH_MODE=disabled).")
        else:
            print(f"\n▶️ Step 5: Publishing Instagram Reel ({instagram_mode})...")
            try:
                if not video_path and instagram_mode != "zernio":
                    raise RuntimeError("Instagram Reels require the generated video.")

                if instagram_mode == "meta_audio":
                    import upload_to_instagram

                    ig_user_id = os.environ.get("INSTAGRAM_USER_ID")
                    app_id = os.environ.get("INSTAGRAM_APP_ID")
                    app_secret = os.environ.get("INSTAGRAM_APP_SECRET")
                    if not ig_user_id or not app_id or not app_secret:
                        raise RuntimeError(
                            "Instagram Meta Audio publishing requires INSTAGRAM_USER_ID, "
                            "INSTAGRAM_APP_ID, and INSTAGRAM_APP_SECRET."
                        )

                    store = get_r2_media_store()
                    state_key = "oauth/instagram.json"
                    token_state = store.read_private_json(state_key) or {}
                    access_token = token_state.get("access_token") or os.environ.get(
                        "INSTAGRAM_ACCESS_TOKEN"
                    )
                    if not access_token:
                        raise RuntimeError(
                            "Instagram publishing needs INSTAGRAM_ACCESS_TOKEN for its "
                            "first run or a saved token in the private R2 state bucket."
                        )

                    api_version = os.environ.get("META_GRAPH_API_VERSION", "v22.0")
                    token_data = upload_to_instagram.refresh_long_lived_access_token(
                        access_token,
                        app_id,
                        app_secret,
                        api_version=api_version,
                    )
                    access_token = token_data["access_token"]
                    store.write_private_json(
                        state_key,
                        {"access_token": access_token},
                    )

                    run_id = os.environ.get("GITHUB_RUN_ID", "local")
                    video_url = store.upload_public_file(
                        video_path,
                        f"{date_str}/{run_id}/instagram/{os.path.basename(video_path)}",
                    )
                    audio = upload_to_instagram.get_trending_audio(
                        ig_user_id,
                        access_token,
                        api_version=api_version,
                    )
                    reel_id = upload_to_instagram.post_reel_with_audio(
                        video_url,
                        social_caption,
                        ig_user_id,
                        access_token,
                        audio["audio_id"],
                        api_version=api_version,
                    )
                    print(
                        f"   Instagram Reel ID: {reel_id} "
                        f"(audio: {audio.get('title', audio['audio_id'])})"
                    )
                elif instagram_mode == "zernio":
                    if __package__:
                        from . import upload_to_zernio
                    else:
                        import upload_to_zernio

                    upload_to_zernio.post_to_instagram(
                        social_caption,
                        video_path=video_path,
                        carousel_dir=carousel_dir,
                        account_id=os.environ.get("ZERNIO_INSTAGRAM_ACCOUNT_ID"),
                    )
                elif instagram_mode == "buffer":
                    if buffer_api_key and buffer_channels:
                        import upload_to_buffer
                        created = upload_to_buffer.post_video_to_buffer(
                            video_path,
                            social_caption,
                            buffer_api_key,
                            buffer_channels,
                            due_at=buffer_reminder_due_at,
                            services=["instagram"],
                            notification=True,
                        )
                        if not created:
                            raise RuntimeError("Buffer did not create an Instagram Reel reminder.")
                    else:
                        raise RuntimeError(
                            "INSTAGRAM_PUBLISH_MODE=buffer requires BUFFER_API_KEY and "
                            "BUFFER_CHANNEL_IDS."
                        )
            except Exception as e:
                print(f"⚠️ Instagram Reel dispatch error: {e}")
                social_dispatch_errors.append(f"Instagram: {e}")

    # 7. Reviewer Outreach Summary
    print("\n▶️ Step 6: Letterboxd Reviewer Outreach Links:")
    _, _, reviews = generate_comments_for_date(date_str)
    for r in reviews:
        print(f"   - Clue #{r['clue_number']} (@{r['username']}): {r['link']}")

    print(f"\n🎉 Pipeline complete for {date_str}!")
    if video_path:
        print(f"📹 Video: {video_path}")
    if carousel_dir:
        print(f"📸 Carousel: {carousel_dir}\n")
    if youtube_upload_error:
        print("❌ YouTube publishing failed. Check the OAuth token configured in YOUTUBE_TOKEN_JSON.")
        return False
    if social_dispatch_errors:
        print(f"❌ Social publishing failed: {'; '.join(social_dispatch_errors)}")
        return False
    return True

def main():
    parser = argparse.ArgumentParser(description="Automate daily rendering and posting to YouTube Shorts, TikTok, and Instagram")
    parser.add_argument("--date", help="Date in YYYY-MM-DD format (default: today/latest)")
    parser.add_argument("--video-only", action="store_true", help="Generate only MP4 video")
    parser.add_argument("--carousel-only", action="store_true", help="Generate only Photo Carousel")
    parser.add_argument("--youtube", action="store_true", help="Upload to YouTube Shorts")
    parser.add_argument("--tiktok", action="store_true", help="Dispatch/upload to TikTok")
    parser.add_argument(
        "--tiktok-media-type",
        choices=["carousel", "video"],
        help="TikTok media format when using Zernio (defaults to ZERNIO_TIKTOK_MEDIA_TYPE or carousel)",
    )
    parser.add_argument(
        "--no-tiktok-video-fallback",
        action="store_true",
        help="Do not fall back to TikTok MP4 video if Zernio carousel publishing fails",
    )
    parser.add_argument("--instagram", action="store_true", help="Dispatch/upload to Instagram")
    parser.add_argument("--all", action="store_true", help="Render video + carousel and dispatch to YouTube, TikTok, and Instagram")
    args = parser.parse_args()

    make_vid = not args.carousel_only
    make_car = not args.video_only
    upload_yt = args.youtube or args.all
    upload_tt = args.tiktok or args.all
    upload_ig = args.instagram or args.all

    succeeded = run_pipeline(
        date_str=args.date,
        make_carousel=make_car,
        make_video=make_vid,
        upload_youtube=upload_yt,
        upload_tiktok=upload_tt,
        upload_instagram=upload_ig,
        tiktok_media_type=args.tiktok_media_type,
        tiktok_video_fallback=False if args.no_tiktok_video_fallback else None,
    )
    if not succeeded:
        sys.exit(1)

if __name__ == "__main__":
    main()
