"""Publish the verified FetchDock assets using Git's existing GitHub credential."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fetchdock.app_version import VERSION
API = "https://api.github.com/repos/shanhaiguanwu/FetchDock"
TAG = "FetchDock-v" + VERSION

def token():
    configured = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if configured:
        return configured
    result = subprocess.run(["git", "credential", "fill"], cwd=ROOT,
        input="protocol=https\nhost=github.com\n\n", text=True, capture_output=True, check=True,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never"))
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if not fields.get("password"):
        raise RuntimeError("GitHub credential is unavailable")
    return fields["password"]

def main():
    credential = token()

    def request(url, method="GET", data=None, content_type="application/json"):
        if urllib.parse.urlsplit(url).hostname not in {"api.github.com", "uploads.github.com"}:
            raise ValueError("Unexpected GitHub API host")
        body = json.dumps(data).encode() if isinstance(data, dict) else data
        req = urllib.request.Request(url, data=body, method=method, headers={
            "Authorization": "Bearer " + credential, "Accept": "application/vnd.github+json",
            "User-Agent": "FetchDock-release", "Content-Type": content_type})
        with urllib.request.urlopen(req, timeout=300) as response:
            return json.load(response)

    if sys.argv[1:] == ["--identity"]:
        user = request("https://api.github.com/user")
        print(json.dumps({"name": user["login"], "email": "%s+%s@users.noreply.github.com" % (user["id"], user["login"])}))
        return

    artifacts = ROOT / ".publish" / "artifacts"
    names = ["FetchDock-%s-%s" % (VERSION, suffix) for suffix in
             ("windows-x64-setup.exe", "windows-x64-portable.zip", "browser-extension.zip", "source.zip")]
    names.append("SHA256SUMS.txt")
    for name in names:
        if not (artifacts / name).is_file():
            raise FileNotFoundError(name)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    try:
        release = request(API + "/releases/tags/" + TAG)
        if not release["draft"]:
            raise RuntimeError("Release is already published; refusing to replace its assets")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        release = request(API + "/releases", "POST", {"tag_name": TAG, "target_commitish": commit,
            "name": "FetchDock %s · Windows x64" % VERSION, "draft": True, "make_latest": "false",
            "body": (ROOT / "release" / ("RELEASE-%s.md" % VERSION)).read_text(encoding="utf-8")})
    upload_url = release["upload_url"].split("{")[0]
    existing = {asset["name"]: asset for asset in request(release["assets_url"])}
    for name in names:
        path = artifacts / name
        digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        if name in existing:
            asset = existing[name]
        else:
            asset = request(upload_url + "?" + urllib.parse.urlencode({"name": name}), "POST",
                path.read_bytes(), "application/octet-stream")
        if asset["size"] != path.stat().st_size or asset.get("digest") != digest:
            raise RuntimeError("Uploaded asset verification failed: " + name)
        print("Verified asset:", name, asset["size"], flush=True)
    release = request(release["url"], "PATCH", {"draft": False, "make_latest": "true"})
    print("Published:", release["html_url"], flush=True)

if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Never print request headers or credential helper output.
        print("Release failed:", type(error).__name__, str(error), file=sys.stderr)
        raise SystemExit(1)
