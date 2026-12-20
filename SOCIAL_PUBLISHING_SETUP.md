# Social publishing setup

YouTube publishing runs via `YOUTUBE_TOKEN_JSON`. TikTok and Instagram publishing are controlled by the `TIKTOK_PUBLISH_MODE` and `INSTAGRAM_PUBLISH_MODE` repository variables (defaulting to `disabled` until configured).

## Option A: Zernio (recommended for TikTok carousels & Instagram)

Zernio (`zernio.com`) handles TikTok OAuth, pre-audited Direct Post (`PUBLIC_TO_EVERYONE` + `auto_add_music`), Creator Inbox drafts, and presigned media uploads without needing a custom TikTok/Meta Developer App or Cloudflare R2 bucket. Its free tier supports up to 2 connected social accounts with unlimited posts.

### 1. Connect your account(s) on Zernio

1. Connect your TikTok account (and optionally Instagram) in the Zernio dashboard.
2. Create an API key in Zernio Settings.
3. Verify connected account IDs locally:

   ```sh
   ZERNIO_API_KEY=sk_... .venv/bin/python scripts/upload_to_zernio.py --list-accounts
   ```

### 2. GitHub Actions configuration for Zernio

* **Secret** (**Settings → Secrets and variables → Actions → Secrets**):
  * `ZERNIO_API_KEY`: Your Zernio API key
* **Variables** (**Settings → Secrets and variables → Actions → Variables**):
  * `TIKTOK_PUBLISH_MODE`: `zernio`
  * `INSTAGRAM_PUBLISH_MODE`: `zernio` *(optional, once Instagram is connected in Zernio)* or `buffer` / `disabled`
  * `ZERNIO_TIKTOK_DRAFT`: `false` *(set to `true` to deliver to TikTok Inbox instead of auto-posting with `auto_add_music`, letting you choose any trending sound in the TikTok app)*
  * `ZERNIO_TIKTOK_MUSIC_ID`: *(optional; specific TikTok Commercial Music `clip.id` from `upload_to_zernio.py --list-music` to attach automatically instead of `auto_add_music`)*
  * `ZERNIO_TIKTOK_MEDIA_TYPE`: `carousel` *(optional; set to `video` to publish the rendered MP4 instead of photo slides, e.g. during a TikTok Photo Mode outage)*
  * `ZERNIO_TIKTOK_VIDEO_FALLBACK`: `true` *(optional; defaults to `true`, automatically falling back to the rendered MP4 video if Zernio rejects a TikTok carousel)*
  * `ZERNIO_TIKTOK_ACCOUNT_ID`: *(optional; only needed if more than one active TikTok account is connected in Zernio)*
  * `ZERNIO_INSTAGRAM_ACCOUNT_ID`: *(optional; only needed if more than one active Instagram account is connected in Zernio)*

---

## Option B: Direct APIs via Cloudflare R2 (`inbox_upload` / `meta_audio`)

## What the direct R2 integrations do

- **TikTok:** uploads the carousel to TikTok's inbox through `MEDIA_UPLOAD`. TikTok sends an inbox notification; open it in TikTok, add the sound you want, and publish. The images are hosted temporarily on R2, not saved to your phone's camera roll.
- **Instagram:** publishes the generated video as a Reel immediately, attaching the first track returned by Instagram's trending-music API. Meta does not support previewing a Reel with attached audio through this API, and its licensed audio selection can differ from Instagram's native app.
- **Buffer:** no posts are created unless the mode is explicitly changed to `buffer`.

TikTok must approve the app's `video.upload` scope. The upload endpoint also requires public media URLs from a domain verified in the TikTok developer app. Instagram requires a Creator or Business account connected to a Facebook Page.

Official references: [TikTok photo upload](https://developers.tiktok.com/docs/en/content-posting-api-reference-photo-post), [TikTok OAuth](https://developers.tiktok.com/docs/en/oauth-user-access-token-management), [Instagram Audio API](https://developers.facebook.com/documentation/instagram-platform/content-publishing/audio-api.md/), and [Cloudflare R2 public buckets](https://developers.cloudflare.com/r2/buckets/public-buckets/).

## 1. Configure Cloudflare R2

Create two R2 buckets:

1. A **media bucket**, for example `guess-the-movie-media`. Enable public access using a custom domain such as `media.guessthemovie.me`. TikTok and Meta must be able to fetch each HTTPS object URL without authentication or redirects.
2. A **state bucket**, for example `guess-the-movie-social-state`. Keep this bucket private; do not attach a public domain. It stores the rotating TikTok refresh token and the current Instagram access token.

Create an R2 API token with object read/write access limited to these two buckets. Save its access key and secret key in GitHub Actions secrets. Set an expiration lifecycle rule on the media bucket (for example, delete objects after seven days); do not apply that rule to the state bucket.

In the TikTok developer app, verify the media domain or URL prefix used by the public bucket. The public domain must match `R2_PUBLIC_BASE_URL`.

## 2. Configure TikTok inbox uploads

1. In TikTok for Developers, create/configure an app with **Login Kit** and **Content Posting API**. Request and obtain approval for `video.upload`.
2. Register an HTTPS redirect URI in Login Kit. It must be an exact URI you control, such as `https://guessthemovie.me/`.
3. Add the TikTok app's client key and client secret as GitHub Actions secrets named `TIKTOK_CLIENT_KEY` and `TIKTOK_CLIENT_SECRET`.
4. From the repository directory, run:

   ```sh
   python scripts/tiktok_oauth_setup.py
   ```

   The helper prompts for the app credentials and registered redirect URI, opens TikTok authorization, and then asks you to paste the full callback URL. Approve access while logged into the TikTok account that should receive the carousel. It verifies the returned OAuth state and prints the refresh token. Do not share the callback URL or token.
5. Add the printed token as the GitHub Actions secret `TIKTOK_REFRESH_TOKEN`.

The helper only obtains the initial refresh token. Each successful TikTok upload run rotates that token and stores the replacement in the private R2 state bucket; do not keep restoring the old secret over that saved value. Keep the TikTok app updated; TikTok requires version 31.8 or later for this inbox-upload flow. TikTok inbox uploads do not add sound automatically—the final sound selection and publish action happen in TikTok.

## 3. Configure Instagram Reels with trending audio

1. Ensure the Instagram account is Creator or Business and connected to a Facebook Page.
2. In Meta for Developers, configure an app using **Instagram API with Facebook Login** and grant `instagram_basic` and `instagram_content_publish`.
3. Use Graph API Explorer with that app to create a User access token with those permissions. Query the connected Instagram account ID (for example, from `/{page-id}?fields=instagram_business_account{id,username}`).
4. Add these GitHub Actions secrets:
   - `INSTAGRAM_APP_ID`
   - `INSTAGRAM_APP_SECRET`
   - `INSTAGRAM_ACCESS_TOKEN`
5. Add the connected Instagram ID as the repository variable `INSTAGRAM_USER_ID`.

The first workflow run exchanges the valid access token for a long-lived token and saves the current token in the private R2 state bucket. The workflow refreshes it before publishing. If Meta revokes the grant or the token expires before the first run, generate a new token and update `INSTAGRAM_ACCESS_TOKEN`.

## 4. Add GitHub Actions secrets and variables

Set these **secrets** under **Settings → Secrets and variables → Actions → Secrets**:

| Secret | Value |
| --- | --- |
| `R2_ACCOUNT_ID` | Cloudflare account ID |
| `R2_ACCESS_KEY_ID` | R2 API access key |
| `R2_SECRET_ACCESS_KEY` | R2 API secret key |
| `TIKTOK_CLIENT_KEY` | TikTok app client key |
| `TIKTOK_CLIENT_SECRET` | TikTok app client secret |
| `TIKTOK_REFRESH_TOKEN` | Initial token printed by the TikTok OAuth helper |
| `INSTAGRAM_APP_ID` | Meta app ID |
| `INSTAGRAM_APP_SECRET` | Meta app secret |
| `INSTAGRAM_ACCESS_TOKEN` | Initial Meta User access token |

Set these **variables** under **Settings → Secrets and variables → Actions → Variables**:

| Variable | Example value |
| --- | --- |
| `R2_MEDIA_BUCKET` | `guess-the-movie-media` |
| `R2_STATE_BUCKET` | `guess-the-movie-social-state` |
| `R2_PUBLIC_BASE_URL` | `https://media.guessthemovie.me` |
| `TIKTOK_PUBLISH_MODE` | `inbox_upload` |
| `INSTAGRAM_PUBLISH_MODE` | `meta_audio` |
| `INSTAGRAM_USER_ID` | Connected Instagram account ID |
| `META_GRAPH_API_VERSION` | `v22.0` |

Keep the media and state bucket names different. The workflow rejects a shared bucket to avoid putting OAuth tokens in the public media bucket.

## 5. Test without a duplicate YouTube upload

After credentials, buckets, and domain verification are ready, run **Daily Video & Carousel Publisher** manually twice:

1. Select platform `instagram` and verify the Reel appears on the intended account with attached audio.
2. Select platform `tiktok` and verify TikTok reports inbox delivery. Open the TikTok notification, add audio, and publish.

Do not enable the two publish-mode variables until setup is complete. If either integration fails, the workflow reports the API error instead of silently falling back to Buffer.

## Recovering an older Buffer notification

Previously sent Buffer reminders can be found under Buffer's **Sent** view and duplicated/re-queued. Buffer's TikTok carousel reminder flow still saves carousel images to the phone's camera roll, so the new R2-to-TikTok inbox flow avoids that limitation once configured.
