"""Get a YouTube refresh token for PeakCut, once, on your own computer.

  python tools/youtube_token.py path\\to\\client_secret.json

The JSON is the one Google lets you download for a "Desktop app" OAuth client. A browser opens: sign in with the
Google account that owns the channel you want to post to, and allow access. The script then prints
GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and YOUTUBE_REFRESH_TOKEN, to paste into your cloud environment's settings.
Nothing is saved or sent anywhere except to Google. Needs only Python; no packages to install."""
import base64
import hashlib
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

# upload: post Shorts. readonly: read the channel name and check uploads have finished processing.
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    raw = json.load(open(sys.argv[1], encoding="utf-8"))
    client = raw.get("installed") or raw.get("web")
    if not client:
        sys.exit("That file isn't an OAuth client JSON from Google Cloud Console.")
    if "installed" not in raw:
        sys.exit("That client is a 'Web application'. Create a 'Desktop app' OAuth client and download its JSON instead.")
    cid, secret = client["client_id"], client["client_secret"]

    got = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<h2>Done. You can close this tab and go back to the terminal.</h2>".encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Opening your browser. If it doesn't open, copy this address into it:\n\n" + url + "\n")
    webbrowser.open(url)
    while "code" not in got and "error" not in got:
        server.handle_request()
    if got.get("error"):
        sys.exit(f"Google said: {got['error']}")
    if got.get("state") != state:
        sys.exit("The sign-in answer didn't match. Run the script again.")

    body = urllib.parse.urlencode({"code": got["code"], "client_id": cid, "client_secret": secret,
                                   "redirect_uri": redirect, "grant_type": "authorization_code",
                                   "code_verifier": verifier}).encode()
    try:
        tok = json.load(urllib.request.urlopen("https://oauth2.googleapis.com/token", body, timeout=30))
    except urllib.error.HTTPError as e:
        sys.exit(f"Google refused the sign-in: {e.read().decode()[:300]}")
    if "refresh_token" not in tok:
        sys.exit("Google gave no refresh token. Remove the app's access at https://myaccount.google.com/permissions and run again.")

    req = urllib.request.Request("https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
                                 headers={"Authorization": f"Bearer {tok['access_token']}"})
    items = json.load(urllib.request.urlopen(req, timeout=30)).get("items") or []
    print("Signed in. Channel:", items[0]["snippet"]["title"] if items else "(this account has no YouTube channel!)")
    print("\nPaste these into your cloud environment's settings (keep them private):\n")
    print(f"GOOGLE_CLIENT_ID={cid}")
    print(f"GOOGLE_CLIENT_SECRET={secret}")
    print(f"YOUTUBE_REFRESH_TOKEN={tok['refresh_token']}")


if __name__ == "__main__":
    main()
