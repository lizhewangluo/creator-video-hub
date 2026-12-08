import os
import sys
import json
import time
import subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

SCRATCH = Path(r"C:\Users\黑马\.gemini\antigravity\scratch")
TARGETS = [
    {
        "name": "Website 1 (Guitar Standalone)",
        "dir": SCRATCH / "jiayin-guitar-hub",
        "repo": "lizhewangluo/jiayin-guitar-hub",
        "desc": "佳茵乐器每日吉他视觉科普 EP.01-EP.30 无损交付与文案中心",
        "tag": "v1.0",
        "releaseTitle": "EP.01-EP.30 原画质无损压缩包合集",
        "releaseNotes": "全部 30 期均为无损 STORE 压缩包（零画质压缩），内含 1080x1920 原片与四平台发布文案。",
    },
    {
        "name": "Website 2 (4-Account Hub)",
        "dir": SCRATCH / "creator-video-hub",
        "repo": "lizhewangluo/creator-video-hub",
        "desc": "四账号原画质交付总站：果冻 / 暗盒观察 / 大柴和小馋 / 我在临城写代码",
        "tag": "v1.0",
        "releaseTitle": "四账号全期无损压缩包合集",
        "releaseNotes": "收录果冻、暗盒观察、大柴和小馋、我在临城写代码四账号原画质无损压缩包（零画质压缩，含原片、封面/小红书4图与全平台文案）。",
    },
]


def run(cmd, cwd=None, check=True, env=None, timeout=None):
    e = os.environ.copy()
    e["GIT_TERMINAL_PROMPT"] = "0"
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True, env=e, timeout=timeout)


def ensure_repo_and_pages(t):
    d = t["dir"]
    repo = t["repo"]
    print(f"\n=== [{t['name']}] Git & Pages Setup: {repo} ===", flush=True)

    if not (d / ".git").exists():
        run(["git", "init", "-b", "main"], cwd=d)
    run(["git", "config", "user.name", "lizhewangluo"], cwd=d)
    run(["git", "config", "user.email", "lizhewangluo@users.noreply.github.com"], cwd=d)
    run(["git", "add", "."], cwd=d)
    st = run(["git", "status", "--short"], cwd=d).stdout.strip()
    if st:
        run(["git", "commit", "-m", "chore: deploy lossless delivery hub site"], cwd=d)

    # Check if remote repo exists
    exists = run(["gh", "repo", "view", repo], check=False).returncode == 0
    if not exists:
        r = run(["gh", "repo", "create", repo, "--public", "--description", t["desc"]])
        print("  Created repo:", r.stdout.strip(), flush=True)

    remotes = run(["git", "remote"], cwd=d).stdout.split()
    remote_url = f"https://github.com/{repo}.git"
    if "origin" not in remotes:
        run(["git", "remote", "add", "origin", remote_url], cwd=d)
    else:
        run(["git", "remote", "set-url", "origin", remote_url], cwd=d)

    # Push using gh auth git-credential + HTTP/1.1
    push_r = run(
        [
            "git",
            "-c", "credential.helper=!gh auth git-credential",
            "-c", "http.postBuffer=524288000",
            "-c", "http.version=HTTP/1.1",
            "push", "-u", "origin", "main", "--force",
        ],
        cwd=d,
    )
    print("  Git push OK.", flush=True)

    # Enable GitHub Pages (ignore if already enabled)
    pr = run(
        [
            "gh", "api", "-X", "POST", f"repos/{repo}/pages",
            "-f", "source[branch]=main",
            "-f", "source[path]=/",
        ],
        check=False,
    )
    if pr.returncode == 0:
        print("  Pages enabled:", pr.stdout.strip()[:160], flush=True)
    else:
        print("  Pages already active or updated.", flush=True)

    # Ensure release tag exists
    rel_check = run(["gh", "release", "view", t["tag"], "--repo", repo], check=False)
    if rel_check.returncode != 0:
        run([
            "gh", "release", "create", t["tag"],
            "--repo", repo,
            "--title", t["releaseTitle"],
            "--notes", t["releaseNotes"],
        ])
        print(f"  Created Release {t['tag']}.", flush=True)


def upload_release_zips(t):
    repo = t["repo"]
    tag = t["tag"]
    staging = t["dir"] / "_release_staging"
    zips = sorted(staging.glob("*.zip"))

    # Query already uploaded assets with matching byte size
    existing = {}
    vr = run(["gh", "release", "view", tag, "--repo", repo, "--json", "assets"], check=False)
    if vr.returncode == 0 and vr.stdout.strip():
        data = json.loads(vr.stdout)
        for a in data.get("assets", []):
            existing[a["name"]] = int(a.get("size") or 0)

    to_upload = []
    skipped = 0
    for zp in zips:
        sz = zp.stat().st_size
        if existing.get(zp.name) == sz:
            skipped += 1
        else:
            to_upload.append(zp)

    print(
        f"=== [{t['name']}] Uploading {len(to_upload)} ZIPs (skipping {skipped} already verified) ===",
        flush=True,
    )

    def upload_one(zp: Path):
        mb = zp.stat().st_size / (1024 * 1024)
        per_timeout = max(90, int(mb * 2.5))
        last_err = ""
        for attempt in range(1, 5):
            t0 = time.time()
            try:
                r = run(
                    ["gh", "release", "upload", tag, str(zp), "--repo", repo, "--clobber"],
                    check=False,
                    timeout=per_timeout,
                )
                dt = time.time() - t0
                if r.returncode == 0:
                    return True, zp.name, mb, dt, ""
                last_err = (r.stderr or r.stdout)[-200:]
            except subprocess.TimeoutExpired:
                last_err = f"timeout after {per_timeout}s (attempt {attempt})"
                print(f"    [RETRY] {zp.name}: {last_err}", flush=True)
            time.sleep(2 * attempt)
        return False, zp.name, mb, 0.0, last_err

    done = 0
    failed = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(upload_one, zp) for zp in to_upload]
        for fut in as_completed(futs):
            ok, name, mb, dt, err = fut.result()
            done += 1
            if ok:
                spd = mb / max(0.1, dt)
                print(f"  [{done}/{len(to_upload)}] OK {name} ({mb:.1f} MB in {dt:.1f}s, {spd:.1f} MB/s)", flush=True)
            else:
                print(f"  [{done}/{len(to_upload)}] FAIL {name}: {err}", flush=True)
                failed.append(name)

    if failed:
        raise RuntimeError(f"Failed uploads in {repo}: {failed}")
    print(f"  [DONE] {repo}: all {len(zips)} lossless ZIPs verified on Release {tag}!", flush=True)


if __name__ == "__main__":
    for t in TARGETS:
        ensure_repo_and_pages(t)
    for t in TARGETS:
        upload_release_zips(t)
    print("\n=== BOTH SITES DEPLOYED & ALL LOSSLESS ZIPS UPLOADED ===", flush=True)
