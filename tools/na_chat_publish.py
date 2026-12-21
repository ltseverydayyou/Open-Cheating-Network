import base64
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


endpoint = sys.argv[1]
host = "ltseverydayyou"
project = "Open-Cheating-Network"
pages = f"https://{host}.github.io/{project}/Client/endpoint.txt"
file_api = f"repos/{host}/{project}/contents/Client/endpoint.txt"
updater = Path("/storage/emulated/0/Documents/GitLab/Update-GitHubPages.sh")
checkout = Path(__file__).resolve().parents[1]
deploy_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}


def published():
    try:
        with urllib.request.urlopen(f"{pages}?v={time.time_ns()}", timeout=8) as response:
            return response.read(1024).decode().strip() == endpoint
    except (OSError, UnicodeError):
        return False


def verify_origin():
    with urllib.request.urlopen(endpoint + "/healthz", timeout=8) as response:
        if response.read(1024).strip() != b"OK":
            sys.exit("NA Chat tunnel origin is unavailable.")


def api(*args):
    return subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", *args],
        env=deploy_env,
        timeout=30,
    )


def deploy():
    args = [
        "bash", str(updater), "--repo", str(checkout), "--branch", "main", "--pages-only",
        "--timeout", "180", "--verify-seconds", "180",
    ]
    with subprocess.Popen(
        args, env=deploy_env, start_new_session=True
    ) as proc:
        try:
            if proc.wait() != 0:
                raise SystemExit("GitHub Pages deployment failed.")
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=8)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()


def stop(*_):
    raise SystemExit(1)


signal.signal(signal.SIGTERM, stop)


if published():
    sys.exit(0)

if not updater.is_file():
    sys.exit(f"Pages updater missing: {updater}")

verify_origin()
info = json.loads(api(f"{file_api}?ref=main"))
if base64.b64decode(info["content"]).decode().strip() != endpoint:
    api(
        "-X", "PUT", file_api,
        "-f", "branch=main",
        "-f", "content=" + base64.b64encode((endpoint + "\n").encode()).decode("ascii"),
        "-f", "sha=" + info["sha"],
        "-f", "message=Update NA Chat tunnel endpoint",
    )

deploy()
for _ in range(18):
    if published():
        break
    time.sleep(5)
else:
    sys.exit("GitHub Pages still has the previous endpoint.")
print(f"NA Chat endpoint: {endpoint}")
