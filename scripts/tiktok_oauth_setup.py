#!/usr/bin/env python3
"""Authorize this TikTok account for inbox photo uploads and print its refresh token."""

import getpass
import os
import secrets
import webbrowser
from urllib.parse import parse_qs, urlencode, urlparse

import upload_to_tiktok


def main():
    client_key = os.environ.get("TIKTOK_CLIENT_KEY") or input("TikTok client key: ").strip()
    client_secret = os.environ.get("TIKTOK_CLIENT_SECRET") or getpass.getpass(
        "TikTok client secret: "
    )
    redirect_uri = os.environ.get("TIKTOK_REDIRECT_URI") or input(
        "Registered HTTPS redirect URI: "
    ).strip()
    if not client_key or not client_secret or not redirect_uri.startswith("https://"):
        raise ValueError("Client credentials and a registered HTTPS redirect URI are required.")

    state = secrets.token_urlsafe(24)
    authorization_url = "https://www.tiktok.com/v2/auth/authorize/?" + urlencode(
        {
            "client_key": client_key,
            "response_type": "code",
            "scope": "video.upload",
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )
    print("Opening TikTok authorization. Approve access for the intended account.")
    if not webbrowser.open(authorization_url):
        print(f"Open this URL in a browser:\n{authorization_url}")

    callback_url = input(
        "After approval, paste the full URL from the browser's redirect address bar: "
    ).strip()
    callback = urlparse(callback_url)
    if f"{callback.scheme}://{callback.netloc}{callback.path}" != redirect_uri:
        raise ValueError("The callback URL does not match the registered redirect URI.")

    params = parse_qs(callback.query)
    if params.get("state", [None])[0] != state:
        raise ValueError("TikTok returned a mismatched OAuth state; authorization was stopped.")
    if params.get("error"):
        raise RuntimeError(
            f"TikTok authorization failed: "
            f"{params.get('error_description', params['error'])[0]}"
        )
    code = params.get("code", [None])[0]
    if not code:
        raise ValueError("The callback URL does not contain an authorization code.")

    token_data = upload_to_tiktok.exchange_authorization_code(
        code,
        redirect_uri,
        client_key,
        client_secret,
    )
    if "video.upload" not in token_data.get("scope", "").split(","):
        raise RuntimeError("TikTok did not grant the required video.upload scope.")

    print("\nAdd this value as the GitHub Actions secret TIKTOK_REFRESH_TOKEN:")
    print(token_data["refresh_token"])
    print(f"TikTok account ID: {token_data.get('open_id', 'not returned')}")
    print("The access token is intentionally not printed.")


if __name__ == "__main__":
    main()
