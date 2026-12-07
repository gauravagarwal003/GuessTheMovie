#!/usr/bin/env python3
"""
upload_to_buffer.py
Publishes daily 7-slide carousels to Instagram & TikTok via Buffer GraphQL API
with 'schedulingType: notification' (Reminders).

Features:
- `--setup`: Queries Buffer API and prints your Organization ID & Channel IDs.
- `--carousel <dir>`: Uploads the 7 slides to your Instagram and TikTok Buffer queues as reminders.
"""

import os
import sys
import json
import argparse
import base64
import requests

BUFFER_GRAPHQL_URL = "https://api.buffer.com"

def upload_image_to_buffer(file_path, api_key, organization_id):
    """Upload one carousel slide directly to Buffer and return its ready asset ID."""
    size = os.path.getsize(file_path)
    metadata = ",".join((
        "filename " + base64.b64encode(os.path.basename(file_path).encode()).decode(),
        "organizationId " + base64.b64encode(organization_id.encode()).decode(),
    ))
    with open(file_path, "rb") as image_file:
        response = requests.post(
            "https://uploads.buffer.com/uploads",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Tus-Resumable": "1.0.0",
                "Content-Type": "application/offset+octet-stream",
                "Upload-Length": str(size),
                "Upload-Metadata": metadata,
            },
            data=image_file,
            timeout=60,
        )
    if response.status_code != 201:
        scope_hint = " The API key needs Buffer's assets:write scope." if response.status_code == 403 else ""
        raise RuntimeError(f"Buffer image upload failed for {os.path.basename(file_path)} ({response.status_code}): {response.text}.{scope_hint}")
    asset = response.json()
    if not asset.get("id") or asset.get("status") != "ready" or asset.get("type") != "image":
        raise RuntimeError(f"Buffer did not accept image {os.path.basename(file_path)}: {asset}")
    return asset["id"]

def query_graphql(api_key, query_str, variables=None):
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {"query": query_str}
    if variables:
        payload["variables"] = variables
    
    resp = requests.post(BUFFER_GRAPHQL_URL, headers=headers, json=payload, timeout=15)
    if resp.status_code != 200:
        raise RuntimeError(f"Buffer GraphQL HTTP error ({resp.status_code}): {resp.text}")
    
    res_json = resp.json()
    if "errors" in res_json:
        raise RuntimeError(f"Buffer GraphQL error: {res_json['errors']}")
    return res_json.get("data", {})

def inspect_buffer_post(api_key, post_id):
    query = """
    query InspectPost($input: PostInput!) {
      post(input: $input) {
        id
        status
        text
        dueAt
        sentAt
        notificationStatus
        allowedActions
      }
    }
    """
    data = query_graphql(api_key, query, {"input": {"id": post_id}})
    post = data.get("post")
    if not post:
        raise RuntimeError(f"Buffer post {post_id} was not found.")
    print(json.dumps(post, indent=2))
    return post

def delete_pending_buffer_post(api_key, post_id):
    post = inspect_buffer_post(api_key, post_id)
    status = str(post.get("status", "")).lower()
    deletable_statuses = {"draft", "buffer", "scheduled", "error", "needs_approval"}
    if status not in deletable_statuses or "deletePost" not in post.get("allowedActions", []):
        raise RuntimeError(
            f"Post {post_id} is {status or 'in an unknown state'} and cannot be safely canceled from Buffer."
        )

    mutation = """
    mutation DeletePost($input: DeletePostInput!) {
      deletePost(input: $input) {
        ... on DeletePostSuccess { id }
        ... on MutationError { message }
      }
    }
    """
    result = query_graphql(api_key, mutation, {"input": {"id": post_id}}).get("deletePost", {})
    if not result.get("id"):
        raise RuntimeError(result.get("message", f"Buffer did not delete post {post_id}."))
    print(f"✅ Canceled pending Buffer post {result['id']}")
    return result["id"]

def run_setup(api_key):
    """Fetches user organization and connected channel IDs."""
    print("\n🔍 Connecting to Buffer GraphQL API...")
    org_query = """
    query GetOrganizations {
        account {
            organizations {
                id
                name
            }
        }
    }
    """
    data = query_graphql(api_key, org_query)
    orgs = data.get("account", {}).get("organizations", [])
    if not orgs:
        print("❌ No organizations found for this Buffer account.")
        return

    org = orgs[0]
    org_id = org["id"]
    org_name = org.get("name", "Default")
    print(f"✅ Found Organization: {org_name} (ID: {org_id})\n")

    chan_query = """
    query GetChannels($input: ChannelsInput!) {
        channels(input: $input) {
            id
            name
            displayName
            service
        }
    }
    """
    chan_data = query_graphql(api_key, chan_query, {"input": {"organizationId": org_id}})
    channels = chan_data.get("channels", [])
    if not channels:
        print("⚠️ No social channels found. Please connect your Instagram and TikTok in Buffer dashboard first.")
        return

    print("📱 Connected Channels Found:")
    ig_ids = []
    tiktok_ids = []
    all_ids = []
    for c in channels:
        srv = c.get("service", "").lower()
        cid = c.get("id")
        name = c.get("displayName") or c.get("name")
        all_ids.append(cid)
        if "instagram" in srv:
            ig_ids.append(cid)
            print(f"   📷 Instagram: {name} | Channel ID: {cid}")
        elif "tiktok" in srv:
            tiktok_ids.append(cid)
            print(f"   🎵 TikTok: {name} | Channel ID: {cid}")
        else:
            print(f"   🌐 {srv.title()}: {name} | Channel ID: {cid}")

    print("\n-------------------------------------------------------")
    print("📋 Copy these variables into your .env or GitHub Secrets:")
    print(f'BUFFER_API_KEY="{api_key}"')
    print(f'BUFFER_CHANNEL_IDS="{",".join(all_ids)}"')
    print("-------------------------------------------------------\n")

def list_channels(api_key, configured_channel_ids=None):
    """Print non-secret Buffer channel state and compare it with configured IDs."""
    org_data = query_graphql(api_key, "query { account { organizations { id } } }")
    orgs = org_data.get("account", {}).get("organizations", [])
    if not orgs:
        raise RuntimeError("No Buffer organization is available for this API key.")
    data = query_graphql(
        api_key,
        """
        query GetChannels($input: ChannelsInput!) {
          channels(input: $input) {
            id
            name
            displayName
            service
            type
            descriptor
            externalLink
            isDisconnected
            isLocked
            isQueuePaused
          }
        }
        """,
        {"input": {"organizationId": orgs[0]["id"]}},
    )
    configured = set(configured_channel_ids or [])
    channels = data.get("channels", [])
    for channel in channels:
        channel["configuredInWorkflow"] = channel.get("id") in configured
    print(json.dumps(channels, indent=2))
    missing = sorted(configured - {channel.get("id") for channel in channels})
    if missing:
        print(json.dumps({"configuredChannelIdsMissingFromBuffer": missing}, indent=2))
    return channels

def sanitize_caption(caption, max_hashtags=5):
    """
    Instagram enforces a strict limit of max 5 hashtags per post via Buffer.
    Ensures caption never exceeds max_hashtags.
    """
    words = caption.split()
    hashtag_count = 0
    clean_words = []
    for w in words:
        if w.startswith("#"):
            hashtag_count += 1
            if hashtag_count <= max_hashtags:
                clean_words.append(w)
        else:
            clean_words.append(w)
    return " ".join(clean_words)

def post_video_to_buffer(video_path, caption, api_key, channel_ids, due_at=None, services=None, notification=False):
    """Upload one MP4 asset to Buffer as a TikTok video or Instagram Reel."""
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")

    org_data = query_graphql(api_key, "query { account { organizations { id name } } }")
    orgs = org_data.get("account", {}).get("organizations", [])
    if not orgs:
        raise RuntimeError("No Buffer organization is available for this API key.")
    org_id = orgs[0]["id"]

    channel_data = query_graphql(
        api_key,
        """
        query GetChannels($input: ChannelsInput!) {
          channels(input: $input) { id service displayName name }
        }
        """,
        {"input": {"organizationId": org_id}},
    )
    channels = {
        channel["id"]: channel
        for channel in channel_data.get("channels", [])
        if channel.get("id") in channel_ids
    }
    unsupported = [cid for cid in channel_ids if cid not in channels]
    if unsupported:
        raise RuntimeError(f"Buffer channel IDs not found in the selected organization: {unsupported}")
    requested_services = set(services or ["instagram", "tiktok"])
    selected_channels = {
        channel_id: channel
        for channel_id, channel in channels.items()
        if any(service in str(channel.get("service", "")).lower() for service in requested_services)
    }
    missing_services = [
        service for service in requested_services
        if not any(service in str(channel.get("service", "")).lower() for channel in selected_channels.values())
    ]
    if missing_services:
        raise RuntimeError(f"No Buffer channel is configured for: {', '.join(sorted(missing_services))}")

    size = os.path.getsize(video_path)
    metadata = ",".join((
        "filename " + base64.b64encode(os.path.basename(video_path).encode()).decode(),
        "organizationId " + base64.b64encode(org_id.encode()).decode(),
    ))
    print(f"📡 Uploading MP4 to Buffer ({size} bytes)...")
    with open(video_path, "rb") as video_file:
        upload = requests.post(
            "https://uploads.buffer.com/uploads",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Tus-Resumable": "1.0.0",
                "Content-Type": "application/offset+octet-stream",
                "Upload-Length": str(size),
                "Upload-Metadata": metadata,
            },
            data=video_file,
            timeout=120,
        )
    if upload.status_code != 201:
        scope_hint = " The API key needs Buffer's assets:write scope." if upload.status_code == 403 else ""
        raise RuntimeError(f"Buffer video upload failed ({upload.status_code}): {upload.text}.{scope_hint}")

    asset = upload.json()
    asset_id = asset.get("id")
    if not asset_id or asset.get("status") == "failed":
        raise RuntimeError(f"Buffer did not accept the MP4 asset: {asset}")
    print(f"✅ Buffer video asset ready: {asset_id}")

    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on PostActionSuccess { post { id status } }
        ... on MutationError { message }
      }
    }
    """
    caption = sanitize_caption(caption, max_hashtags=5)
    successes = []
    failures = []
    for channel_id, channel in selected_channels.items():
        service = str(channel.get("service", "")).lower()
        metadata = None
        if "instagram" in service:
            metadata = {"instagram": {"type": "reel", "shouldShareToFeed": True}}
        elif "tiktok" not in service:
            print(f"⏭️ Skipping non-video social channel {channel_id} ({service})")
            continue

        post_input = {
            "text": caption,
            "channelId": channel_id,
            "schedulingType": "notification" if notification else "automatic",
            "mode": "addToQueue" if notification else ("customScheduled" if due_at else "addToQueue"),
            "assets": [{"video": {"id": asset_id, "metadata": {"thumbnailOffset": 1000}}}],
        }
        if due_at and not notification:
            post_input["dueAt"] = due_at
        if metadata:
            post_input["metadata"] = metadata

        result = query_graphql(api_key, mutation, {"input": post_input}).get("createPost", {})
        if (
            not notification
            and not result.get("post")
            and "instagram" in service
            and "personal profile" in result.get("message", "").lower()
        ):
            reminder_input = dict(post_input)
            reminder_input["schedulingType"] = "notification"
            reminder_input["mode"] = "addToQueue"
            reminder_input.pop("dueAt", None)
            result = query_graphql(api_key, mutation, {"input": reminder_input}).get("createPost", {})
            if result.get("post"):
                print(
                    "📲 Created Instagram Reel reminder for "
                    f"{channel.get('displayName') or channel.get('name') or channel_id}; "
                    "finish publishing in the Buffer mobile app."
                )
        if result.get("post"):
            post_id = result["post"]["id"]
            if notification:
                label = "Instagram Reel reminder" if "instagram" in service else "TikTok video reminder"
                print(f"✅ Created Buffer {label} for {channel.get('displayName') or channel.get('name') or channel_id} (Post ID: {post_id})")
            else:
                label = "Instagram Reel/reminder" if "instagram" in service else "TikTok video"
                print(f"✅ Scheduled {label} for {channel.get('displayName') or channel.get('name') or channel_id} (Post ID: {post_id})")
            successes.append(channel_id)
        else:
            message = result.get("message", "Unknown Buffer post error")
            print(f"❌ Buffer failed for channel {channel_id}: {message}")
            failures.append((channel_id, message))

    if not successes:
        raise RuntimeError(f"No TikTok or Instagram posts were created. Failures: {failures}")
    if failures:
        raise RuntimeError(f"Some Buffer channels failed: {failures}")
    return successes

def post_carousel_to_buffer(carousel_dir, caption, api_key, channel_ids, due_at=None, services=None, notification=False):
    """
    Creates a Buffer post for each channel with the 7 carousel slides.
    """
    caption = sanitize_caption(caption, max_hashtags=5)
    org_data = query_graphql(api_key, "query { account { organizations { id } } }")
    orgs = org_data.get("account", {}).get("organizations", [])
    if not orgs:
        raise RuntimeError("No Buffer organization is available for this API key.")
    org_id = orgs[0]["id"]
    channel_data = query_graphql(
        api_key,
        """
        query GetChannels($input: ChannelsInput!) {
          channels(input: $input) { id service displayName name }
        }
        """,
        {"input": {"organizationId": org_id}},
    )
    channels = {
        channel["id"]: channel
        for channel in channel_data.get("channels", [])
        if channel.get("id") in channel_ids
    }
    unsupported = [cid for cid in channel_ids if cid not in channels]
    if unsupported:
        raise RuntimeError(f"Buffer channel IDs not found in the selected organization: {unsupported}")
    requested_services = set(services or ["instagram", "tiktok"])
    selected_channels = {
        channel_id: channel
        for channel_id, channel in channels.items()
        if any(service in str(channel.get("service", "")).lower() for service in requested_services)
    }
    missing_services = [
        service for service in requested_services
        if not any(service in str(channel.get("service", "")).lower() for channel in selected_channels.values())
    ]
    if missing_services:
        raise RuntimeError(f"No Buffer channel is configured for: {', '.join(sorted(missing_services))}")
    # 1. Gather sorted slide files
    slide_files = sorted([f for f in os.listdir(carousel_dir) if f.startswith("slide_") and f.endswith(".png")])
    if not slide_files:
        raise FileNotFoundError(f"No slides found in {carousel_dir}")

    # 2. Upload each slide directly to Buffer so publishing does not depend on temporary hosts.
    assets = []
    print(f"📡 Uploading {len(slide_files)} slides directly to Buffer...")
    for idx, sf in enumerate(slide_files, 1):
        file_path = os.path.join(carousel_dir, sf)
        asset_id = upload_image_to_buffer(file_path, api_key, org_id)
        print(f"   ✓ Uploaded slide {idx}/{len(slide_files)}")
        assets.append({"image": {"id": asset_id}})

    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
        createPost(input: $input) {
            ... on PostActionSuccess {
                post {
                    id
                    status
                }
            }
            ... on MutationError {
                message
            }
        }
    }
    """

    successes = 0
    failures = []
    for ch_id, channel in selected_channels.items():
        service = str(channel.get("service", "")).lower()
        variables = {
            "input": {
                "text": caption,
                "channelId": ch_id,
                "schedulingType": "notification" if notification else "automatic",
                "mode": "addToQueue" if notification else ("customScheduled" if due_at else "addToQueue"),
                "assets": assets,
            }
        }
        if "instagram" in service:
            variables["input"]["metadata"] = {
                "instagram": {"type": "post", "shouldShareToFeed": True}
            }
        if due_at and not notification:
            variables["input"]["dueAt"] = due_at
        try:
            res = query_graphql(api_key, mutation, variables)
            create_res = res.get("createPost", {})
            if "post" in create_res:
                pid = create_res["post"]["id"]
                label = "notification reminder" if notification else "post"
                print(f"   ✅ Created Buffer {label} for channel {ch_id} (Post ID: {pid})")
                successes += 1
            else:
                msg = create_res.get("message", "Unknown error")
                print(f"   ⚠️ Buffer error for channel {ch_id}: {msg}")
                if not notification and ("personal profile" in msg.lower() or "notification scheduling" in msg.lower()):
                    retry_input = dict(variables["input"])
                    retry_input["schedulingType"] = "notification"
                    retry_input["mode"] = "addToQueue"
                    retry_input.pop("dueAt", None)
                    retry = query_graphql(api_key, mutation, {"input": retry_input})
                    retry_res = retry.get("createPost", {})
                    if "post" in retry_res:
                        print(f"   ✅ Instagram carousel reminder created for {channel.get('displayName') or channel.get('name') or ch_id} (Post ID: {retry_res['post']['id']})")
                        successes += 1
                    else:
                        retry_message = retry_res.get("message", "Unknown error")
                        print(f"   ⚠️ Buffer notification retry failed for channel {ch_id}: {retry_message}")
                        failures.append((ch_id, retry_message))
                elif not notification and "future" in msg.lower():
                    retry_input = dict(variables["input"])
                    retry_input["mode"] = "addToQueue"
                    retry_input.pop("dueAt", None)
                    retry = query_graphql(api_key, mutation, {"input": retry_input})
                    retry_res = retry.get("createPost", {})
                    if "post" in retry_res:
                        print(f"   ✅ Added TikTok post to Buffer queue for channel {ch_id} (Post ID: {retry_res['post']['id']})")
                        successes += 1
                    else:
                        retry_message = retry_res.get("message", "Unknown error")
                        print(f"   ⚠️ Buffer queue retry failed for channel {ch_id}: {retry_message}")
                        failures.append((ch_id, retry_message))
                else:
                    failures.append((ch_id, msg))
        except Exception as e:
            print(f"   ❌ Failed to schedule for channel {ch_id}: {e}")
            failures.append((ch_id, str(e)))

    if failures:
        raise RuntimeError(f"Some Buffer channels failed: {failures}")
    return successes > 0

def main():
    parser = argparse.ArgumentParser(description="Buffer Carousel & Reminder Publisher")
    parser.add_argument("--setup", action="store_true", help="Query Buffer account and show Channel IDs")
    parser.add_argument("--inspect-post", help="Inspect one Buffer post by ID")
    parser.add_argument("--delete-post", help="Cancel a pending Buffer post by ID")
    parser.add_argument("--list-channels", action="store_true", help="Inspect connected Buffer channels without exposing the API key")
    parser.add_argument("--carousel", help="Path to carousel folder with 7 slides")
    parser.add_argument("--caption", help="Post caption")
    parser.add_argument("--api-key", help="Buffer API Developer Key")
    parser.add_argument("--channels", help="Comma-separated channel IDs")
    args = parser.parse_args()

    api_key = args.api_key or os.environ.get("BUFFER_API_KEY") or os.environ.get("BUFFER_ACCESS_TOKEN")
    if not api_key:
        print("❌ Error: Buffer API key required. Pass --api-key or set BUFFER_API_KEY environment variable.")
        sys.exit(1)

    if args.setup:
        run_setup(api_key)
        return

    if args.inspect_post:
        inspect_buffer_post(api_key, args.inspect_post)
        return
    if args.delete_post:
        delete_pending_buffer_post(api_key, args.delete_post)
        return
    if args.list_channels:
        channel_ids = [c.strip() for c in os.environ.get("BUFFER_CHANNEL_IDS", "").split(",") if c.strip()]
        list_channels(api_key, channel_ids)
        return

    if not args.carousel or not os.path.exists(args.carousel):
        print("❌ Error: Valid --carousel path required.")
        sys.exit(1)

    channel_ids = (args.channels or os.environ.get("BUFFER_CHANNEL_IDS", "")).split(",")
    channel_ids = [c.strip() for c in channel_ids if c.strip()]
    if not channel_ids:
        print("❌ Error: No channel IDs provided. Run --setup first to see your channel IDs.")
        sys.exit(1)

    caption = args.caption or (
        "Can you guess today's movie from 5 real Letterboxd reviews? 🍿\n"
        "Swipe for clues and drop your guess in the comments!\n\n"
        "Play daily free at guessthemovie.me\n\n"
        "#Letterboxd #MovieTrivia #GuessTheMovie #Film #Cinema #Movies"
    )

    post_carousel_to_buffer(args.carousel, caption, api_key, channel_ids)

if __name__ == "__main__":
    main()
