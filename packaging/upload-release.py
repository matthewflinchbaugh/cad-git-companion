"""Attach build files to the Gitea release for the current tag (creating the release if needed).
Used by .gitea/workflows/release.yml. Needs TOKEN, GITHUB_REPOSITORY and GITHUB_REF_NAME."""
import json, os, sys, urllib.request
from pathlib import Path

API = os.environ.get("GITEA_API") or os.environ.get("GITHUB_SERVER_URL", "").rstrip("/") + "/api/v1"
REPO, TAG, TOKEN = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"], os.environ["TOKEN"]


def call(method, path, data=None, ctype="application/json"):
    req = urllib.request.Request(f"{API}{path}", data=data, method=method,
                                 headers={"Authorization": f"token {TOKEN}", "Content-Type": ctype})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None


code, rel = call("GET", f"/repos/{REPO}/releases/tags/{TAG}")
if code == 404:
    code, rel = call("POST", f"/repos/{REPO}/releases",
                     json.dumps({"tag_name": TAG, "name": TAG}).encode())
for f in map(Path, sys.argv[1:]):
    for a in rel.get("assets", []):
        if a["name"] == f.name:
            call("DELETE", f"/repos/{REPO}/releases/{rel['id']}/assets/{a['id']}")
    boundary = "----cadgit"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"attachment\"; filename=\"{f.name}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode() + f.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    code, _ = call("POST", f"/repos/{REPO}/releases/{rel['id']}/assets?name={f.name}", body,
                   f"multipart/form-data; boundary={boundary}")
    print(f.name, code)
    if code not in (200, 201):
        sys.exit(1)
