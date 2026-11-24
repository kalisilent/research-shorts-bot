"""One-time: log in to YouTube and print the 3 secrets the daily job needs.

Run on YOUR computer (it opens a browser):
    pip install google-auth-oauthlib
    python scripts/get_youtube_token.py path/to/client_secret.json

Pick the Google account that owns your channel (Ronak Tiwari). If Google shows
"Google hasn't verified this app", click Advanced -> Go to ... (it's your own app).
"""
import json
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/get_youtube_token.py client_secret.json")
    flow = InstalledAppFlow.from_client_secrets_file(sys.argv[1], SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    info = json.load(open(sys.argv[1], encoding="utf-8"))
    info = info.get("installed") or info.get("web")
    print("\nAdd these as GitHub repository secrets (Settings -> Secrets and variables -> Actions):\n")
    print(f"YT_CLIENT_ID      = {info['client_id']}")
    print(f"YT_CLIENT_SECRET  = {info['client_secret']}")
    print(f"YT_REFRESH_TOKEN  = {creds.refresh_token}")


if __name__ == "__main__":
    main()
