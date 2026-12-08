import os
import re
import json
import shutil
import zipfile
import subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

SCRATCH = Path(r"C:\Users\黑马\.gemini\antigravity\scratch")
GUITAR_SITE = SCRATCH / "jiayin-guitar-hub"
CREATOR_SITE = SCRATCH / "creator-video-hub"

GUITAR_REPO = "lizhewangluo/jiayin-guitar-hub"
CREATOR_REPO = "lizhewangluo/creator-video-hub"
RELEASE_TAG = "v1.0"


def ensure_dir(p: Path):
    p.mkdir(parents=True, exist_ok=True)


def read_text_safe(p: Path) -> str:
    for enc in ("utf-8", "utf-8-sig", "gb18030", "gbk"):
        try:
            return p.read_text(encoding=enc).strip()
        except Exception:
            continue
    return ""


def read_zip_text(zf: zipfile.ZipFile, name: str) -> str:
    raw = zf.read(name)
    for enc in ("utf-8", "utf-8-sig", "gb18030", "gbk"):
        try:
            return raw.decode(enc).strip()
        except Exception:
            continue
    return ""


def ffprobe_meta(mp4_path: Path):
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height,r_frame_rate:format=duration",
                "-of", "json", str(mp4_path)
            ],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        data = json.loads(out)
        st = (data.get("streams") or [{}])[0]
        fmt = data.get("format") or {}
        dur = round(float(fmt.get("duration") or 0), 1)
        w = int(st.get("width") or 0)
        h = int(st.get("height") or 0)
        fps_raw = st.get("r_frame_rate") or "30/1"
        if "/" in fps_raw:
            a, b = fps_raw.split("/")
            fps = round(float(a) / max(1.0, float(b)))
        else:
            fps = round(float(fps_raw))
        return {"durationSec": dur, "width": w, "height": h, "fps": fps}
    except Exception:
        return {"durationSec": 0, "width": 0, "height": 0, "fps": 0}


def extract_poster(mp4_path: Path, out_jpg: Path, seek_sec: float = None, width: int = 540):
    ensure_dir(out_jpg.parent)
    meta = ffprobe_meta(mp4_path)
    dur = meta.get("durationSec") or 20.0
    if seek_sec is None:
        seek_sec = max(2.0, min(dur * 0.28, dur - 2.0))
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{seek_sec:.2f}",
        "-i", str(mp4_path),
        "-frames:v", "1",
        "-vf", f"scale='min({width},iw)':-2",
        "-q:v", "3",
        str(out_jpg),
    ]
    subprocess.run(cmd, check=True)
    return meta


def resize_jpg(src: Path, dst: Path, max_w: int = 640):
    ensure_dir(dst.parent)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-vf", f"scale='min({max_w},iw)':-2",
        "-q:v", "3",
        str(dst),
    ]
    subprocess.run(cmd, check=True)


def release_url(repo: str, tag: str, asset_name: str) -> str:
    return f"https://github.com/{repo}/releases/download/{tag}/{asset_name}"


def format_duration(sec: float) -> str:
    if not sec or sec <= 0:
        return ""
    s = int(round(sec))
    m, r = divmod(s, 60)
    return f"{m:02d}:{r:02d}"


def build_guitar_hub():
    print("=== Building Website 1: Guitar Standalone Hub ===")
    src_root = SCRATCH / "jiayin-guitar-daily"
    deliv_root = src_root / "deliveries"
    eps_root = src_root / "episodes"

    ensure_dir(GUITAR_SITE / "posters")
    ensure_dir(GUITAR_SITE / "_release_staging")

    sched_text = read_text_safe(src_root / "PUBLISHING_SCHEDULE.md")
    sched_map = {}
    for m in re.finditer(
        r"^\|\s*\*\*EP\.(\d+)\*\*\s*\|([^|]+)\|([^|]+)\|([^|]+)\|([^|]+)\|([^|]+)\|",
        sched_text,
        re.M,
    ):
        ep_num = int(m.group(1))
        sched_map[ep_num] = {
            "scheduleSlot": m.group(2).strip(),
            "pillar": m.group(3).strip(),
            "title": m.group(4).strip(),
            "memoryMethod": m.group(5).strip(),
            "qaBadge": m.group(6).strip(),
        }

    # Map local episode mp4s for fast poster extraction
    ep_mp4_map = {}
    ep01_src = SCRATCH / "guitar-theory-cinema-v4" / "guitar_theory_cinema_v4.mp4"
    if ep01_src.exists():
        ep_mp4_map[1] = ep01_src
    if eps_root.exists():
        for d in sorted(eps_root.iterdir()):
            if not d.is_dir():
                continue
            mm = re.match(r"ep(\d+)-", d.name, re.I)
            if not mm:
                continue
            num = int(mm.group(1))
            mp4s = sorted(d.glob("*.mp4"))
            if mp4s:
                ep_mp4_map[num] = mp4s[0]

    # Build jobs
    jobs = []
    for num in range(1, 31):
        ep_code = f"EP{num:02d}"
        zip_src = deliv_root / f"{ep_code}_交付包_视频+全平台文案.zip"
        if not zip_src.exists():
            print(f"  [WARN] missing {zip_src}")
            continue
        asset_name = f"Jiayin_Guitar_{ep_code}_Lossless_Pack.zip"
        staged_zip = GUITAR_SITE / "_release_staging" / asset_name
        # Hardlink or copy without recompression (100% bit-identical!)
        if staged_zip.exists():
            staged_zip.unlink()
        try:
            os.link(zip_src, staged_zip)
        except Exception:
            shutil.copy2(zip_src, staged_zip)

        # Read copy texts from delivery folder or ZIP
        copy_dirs = list(deliv_root.glob(f"{ep_code}_交付包*"))
        copy_dir = next((d for d in copy_dirs if d.is_dir()), None)
        copies = {}
        zip_files = []
        mp4_in_zip = ""
        with zipfile.ZipFile(zip_src) as zf:
            for info in zf.infolist():
                zip_files.append({
                    "name": info.filename,
                    "sizeMB": round(info.file_size / (1024 * 1024), 2),
                })
                if info.filename.lower().endswith(".mp4"):
                    mp4_in_zip = info.filename
                elif info.filename.endswith(".txt"):
                    key = info.filename
                    txt = read_zip_text(zf, info.filename)
                    if "00_" in key:
                        copies["overview"] = txt
                    elif "01_" in key:
                        copies["douyin"] = txt
                    elif "02_" in key:
                        copies["wechat"] = txt
                    elif "03_" in key:
                        copies["xhs"] = txt
                    elif "04_" in key:
                        copies["bili"] = txt

        if not copies and copy_dir:
            for f in sorted(copy_dir.glob("*.txt")):
                txt = read_text_safe(f)
                if "00_" in f.name:
                    copies["overview"] = txt
                elif "01_" in f.name:
                    copies["douyin"] = txt
                elif "02_" in f.name:
                    copies["wechat"] = txt
                elif "03_" in f.name:
                    copies["xhs"] = txt
                elif "04_" in f.name:
                    copies["bili"] = txt

        info = sched_map.get(num, {})
        jobs.append({
            "num": num,
            "epCode": f"EP.{num:02d}",
            "id": f"guitar-ep{num:02d}",
            "title": info.get("title") or f"吉他视觉科普 {ep_code}",
            "pillar": info.get("pillar") or "吉他视觉科普",
            "scheduleSlot": info.get("scheduleSlot") or "",
            "memoryMethod": info.get("memoryMethod") or "",
            "qaBadge": info.get("qaBadge") or "已交付",
            "zipAssetName": asset_name,
            "zipDownloadUrl": release_url(GUITAR_REPO, RELEASE_TAG, asset_name),
            "zipSizeMB": round(zip_src.stat().st_size / (1024 * 1024), 2),
            "zipBytes": zip_src.stat().st_size,
            "mp4Filename": mp4_in_zip,
            "filesInsideZip": zip_files,
            "copies": copies,
            "posterRel": f"./posters/ep{num:02d}.jpg",
            "mp4Src": ep_mp4_map.get(num),
            "zipSrc": zip_src,
        })

    def do_poster(item):
        out_jpg = GUITAR_SITE / "posters" / f"ep{item['num']:02d}.jpg"
        mp4_src = item.pop("mp4Src")
        zip_src = item.pop("zipSrc")
        tmp_mp4 = None
        try:
            if not mp4_src or not mp4_src.exists():
                tmp_mp4 = GUITAR_SITE / "_release_staging" / f"_tmp_ep{item['num']:02d}.mp4"
                with zipfile.ZipFile(zip_src) as zf:
                    mp4_member = next(n for n in zf.namelist() if n.lower().endswith(".mp4"))
                    with zf.open(mp4_member) as src_f, open(tmp_mp4, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                mp4_src = tmp_mp4
            meta = extract_poster(mp4_src, out_jpg, width=540)
            item["durationSec"] = meta["durationSec"]
            item["durationText"] = format_duration(meta["durationSec"])
            item["resolution"] = f"{meta['width']}×{meta['height']}" if meta["width"] else "1080×1920"
            item["fps"] = meta["fps"] or 30
        finally:
            if tmp_mp4 and tmp_mp4.exists():
                tmp_mp4.unlink()
        return item

    with ThreadPoolExecutor(max_workers=6) as ex:
        episodes = list(ex.map(do_poster, jobs))

    episodes.sort(key=lambda x: x["num"])
    total_mb = round(sum(e["zipSizeMB"] for e in episodes), 2)

    catalog = {
        "siteType": "guitar-standalone",
        "repo": GUITAR_REPO,
        "releaseTag": RELEASE_TAG,
        "accountName": "佳茵乐器 · 每日吉他视觉科普",
        "locationTag": "河北省邢台市临城县 · 佳茵乐器",
        "updatedAt": "2026-12-08",
        "episodeCount": len(episodes),
        "totalSizeMB": total_mb,
        "scheduleGuide": {
            "wechat": "17:00（必挂定位：河北省邢台市临城县 · 佳茵乐器）",
            "bili": "18:00（附分段时间轴）",
            "douyin": "18:30（提前 1 小时冷启动）",
            "xhs": "19:00 / 周日 11:30（100% 原声不叠 BGM）",
        },
        "episodes": episodes,
    }

    (GUITAR_SITE / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"  [OK] Guitar Hub: {len(episodes)} episodes, {total_mb} MB lossless ZIPs staged.")


def build_creator_hub():
    print("=== Building Website 2: 4-Account Creator Video Hub ===")
    ensure_dir(CREATOR_SITE / "assets")
    ensure_dir(CREATOR_SITE / "_release_staging")

    def stage_existing_zip(src_zip: Path, asset_name: str):
        dst = CREATOR_SITE / "_release_staging" / asset_name
        if dst.exists():
            dst.unlink()
        try:
            os.link(src_zip, dst)
        except Exception:
            shutil.copy2(src_zip, dst)
        files = []
        with zipfile.ZipFile(src_zip) as zf:
            for info in zf.infolist():
                files.append({
                    "name": info.filename,
                    "sizeMB": round(info.file_size / (1024 * 1024), 2),
                })
        return dst, files

    accounts = []

    # ---------------------------------------------------------
    # ACCOUNT 1: 果冻（AI 萌宠微电影）
    # ---------------------------------------------------------
    gd_episodes = []
    # EP01 from guodong-ep01-v2/guodong_ep01_douyin_pack.zip
    gd_ep01_zip = SCRATCH / "guodong-ep01-v2" / "guodong_ep01_douyin_pack.zip"
    if gd_ep01_zip.exists():
        asset = "Guodong_EP01_Douyin_Lossless_Pack.zip"
        staged, zfiles = stage_existing_zip(gd_ep01_zip, asset)
        copies = {}
        gallery = []
        ensure_dir(CREATOR_SITE / "assets" / "guodong" / "ep01")
        with zipfile.ZipFile(gd_ep01_zip) as zf:
            for n in zf.namelist():
                if n.endswith(".txt"):
                    copies["douyin"] = read_zip_text(zf, n)
                elif n.lower().endswith((".jpg", ".jpeg", ".png")):
                    tmp = CREATOR_SITE / "assets" / "guodong" / "ep01" / f"_raw_{Path(n).name}"
                    out = CREATOR_SITE / "assets" / "guodong" / "ep01" / Path(n).name
                    tmp.write_bytes(zf.read(n))
                    resize_jpg(tmp, out, max_w=720)
                    tmp.unlink()
                    gallery.append(f"./assets/guodong/ep01/{Path(n).name}")
        ep01_mp4 = SCRATCH / "guodong-ep01-v2" / "guodong_ep01_v2_final_1080p.mp4"
        meta = ffprobe_meta(ep01_mp4) if ep01_mp4.exists() else {"durationSec": 0, "width": 1080, "height": 1920, "fps": 30}
        poster_rel = next((g for g in gallery if "3x4" in g), gallery[0] if gallery else "")
        gd_episodes.append({
            "id": "guodong-ep01",
            "epCode": "EP.01",
            "title": "《果冻》EP.01 终版精修（含 3 张精修封面 + 抖音文案）",
            "tag": "AI 萌宠微电影 · 终版",
            "aspect": "9:16",
            "posterRel": poster_rel,
            "gallery": gallery,
            "zipAssetName": asset,
            "zipDownloadUrl": release_url(CREATOR_REPO, RELEASE_TAG, asset),
            "zipSizeMB": round(staged.stat().st_size / (1024 * 1024), 2),
            "durationSec": meta["durationSec"],
            "durationText": format_duration(meta["durationSec"]),
            "resolution": f"{meta['width']}×{meta['height']}" if meta["width"] else "1080×1920",
            "fps": meta["fps"] or 30,
            "filesInsideZip": zfiles,
            "copies": copies,
        })

    # EP02..EP05 from guodong-daily-pixar/deliveries
    gd_deliv = SCRATCH / "guodong-daily-pixar" / "deliveries"
    gd_specs = [
        ("EP02", "EP02_你以为它只是在家等你_双版本交付包.zip", "Guodong_EP02_Waiting_At_Home_Dual_Pack.zip", "你以为它只是在家等你（双版本：电影配乐版 + 抖音纯拟音净版）"),
        ("EP03", "EP03_它每天晚上都会偷走我一样东西_双版本交付包.zip", "Guodong_EP03_Steals_One_Thing_Dual_Pack.zip", "它每天晚上都会偷走我一样东西（双版本交付包）"),
        ("EP04", "EP04_崩溃那天_它看我哭竟然转身跑了_双版本交付包.zip", "Guodong_EP04_Ran_Away_When_Crying_Dual_Pack.zip", "崩溃那天，它看我哭竟然转身跑了（双版本交付包）"),
        ("EP05", "EP05_假装晕倒测忠心_它扭头直奔饭盆跑了_双版本交付包.zip", "Guodong_EP05_Fake_Faint_Food_Bowl_Dual_Pack.zip", "假装晕倒测忠心，它扭头直奔饭盆跑了（双版本交付包）"),
    ]
    for code, fname, asset, title in gd_specs:
        zp = gd_deliv / fname
        if not zp.exists():
            continue
        staged, zfiles = stage_existing_zip(zp, asset)
        copies = {}
        gallery = []
        ep_dir = CREATOR_SITE / "assets" / "guodong" / code.lower()
        ensure_dir(ep_dir)
        poster_rel = ""
        meta = {"durationSec": 0, "width": 1080, "height": 1920, "fps": 30}
        with zipfile.ZipFile(zp) as zf:
            mp4_member = None
            for n in zf.namelist():
                if n.endswith(".txt"):
                    txt = read_zip_text(zf, n)
                    if "00_" in n:
                        copies["overview"] = txt
                    elif "01_" in n:
                        copies["douyin"] = txt
                    elif "02_" in n:
                        copies["wechat"] = txt
                    elif "03_" in n:
                        copies["xhs"] = txt
                    elif "04_" in n:
                        copies["bili"] = txt
                elif n.lower().endswith((".jpg", ".jpeg", ".png")):
                    tmp = ep_dir / "_raw_grid.jpg"
                    out = ep_dir / "storyboard_preview.jpg"
                    tmp.write_bytes(zf.read(n))
                    resize_jpg(tmp, out, max_w=960)
                    tmp.unlink()
                    gallery.append(f"./assets/guodong/{code.lower()}/storyboard_preview.jpg")
                elif n.lower().endswith(".mp4") and mp4_member is None:
                    mp4_member = n
            if mp4_member:
                tmp_mp4 = CREATOR_SITE / "_release_staging" / f"_tmp_gd_{code}.mp4"
                try:
                    with zf.open(mp4_member) as sf, open(tmp_mp4, "wb") as df:
                        shutil.copyfileobj(sf, df)
                    out_p = ep_dir / "poster.jpg"
                    meta = extract_poster(tmp_mp4, out_p, width=540)
                    poster_rel = f"./assets/guodong/{code.lower()}/poster.jpg"
                finally:
                    if tmp_mp4.exists():
                        tmp_mp4.unlink()
        gd_episodes.append({
            "id": f"guodong-{code.lower()}",
            "epCode": code.replace("EP", "EP."),
            "title": title,
            "tag": "双版本（配乐版 + 纯拟音版）",
            "aspect": "9:16" if meta["height"] >= meta["width"] else "16:9",
            "posterRel": poster_rel or (gallery[0] if gallery else ""),
            "gallery": gallery,
            "zipAssetName": asset,
            "zipDownloadUrl": release_url(CREATOR_REPO, RELEASE_TAG, asset),
            "zipSizeMB": round(staged.stat().st_size / (1024 * 1024), 2),
            "durationSec": meta["durationSec"],
            "durationText": format_duration(meta["durationSec"]),
            "resolution": f"{meta['width']}×{meta['height']}" if meta["width"] else "1080×1920",
            "fps": meta["fps"] or 30,
            "filesInsideZip": zfiles,
            "copies": copies,
        })

    # Full bundle EP02-05
    gd_bundle = gd_deliv / "Guodong_EP02-EP03-EP04-EP05_全集完整合集交付包.zip"
    gd_bundle_info = None
    if gd_bundle.exists():
        b_asset = "Guodong_EP02_to_EP05_Full_Collection_Pack.zip"
        staged, _ = stage_existing_zip(gd_bundle, b_asset)
        gd_bundle_info = {
            "label": "一键下载 EP.02–EP.05 全集完整合集包 (.zip)",
            "sizeMB": round(staged.stat().st_size / (1024 * 1024), 2),
            "url": release_url(CREATOR_REPO, RELEASE_TAG, b_asset),
        }

    accounts.append({
        "id": "guodong",
        "name": "果冻",
        "fullName": "《果冻》AI 萌宠微电影",
        "badge": "AI 萌宠叙事",
        "accent": "#D97706",
        "description": "定妆三视图 + 双版本交付（电影配乐版 & 抖音纯拟音净版）+ 四平台文案与分镜预览图",
        "bundleDownload": gd_bundle_info,
        "episodes": gd_episodes,
    })

    # ---------------------------------------------------------
    # ACCOUNT 2: 暗盒观察
    # ---------------------------------------------------------
    anhe_deliv = SCRATCH / "anhe-motion-hub" / "deliveries"
    anhe_specs = [
        ("EP01-NOIR", "EP.01 黑色美漫完整版", "EP01_NOIR_FULL_暗盒观察_外卖满30减15_黑色美漫完整版_34s.zip", "Anhe_EP01_Noir_Full_34s_Lossless_Pack.zip", "外卖满30减15：为啥越凑单越贵？（黑色电影美漫完整版 34s）", "EP01_NOIR_FULL_cover_16x9.jpg", "EP01_NOIR_FULL_preview_6frames.jpg", "EP01_NOIR_FULL_web_1080p30.mp4"),
        ("EP01-CLASSIC", "EP.01 手绘原版", "EP01_外卖满30减15_为啥越凑单越贵_交付包.zip", "Anhe_EP01_Classic_HandDrawn_Lossless_Pack.zip", "外卖满30减15：为啥越凑单越贵？（极简手绘原版）", "EP01_cover_16x9.jpg", "EP01_preview_6frames.jpg", None),
        ("EP00-PILOT", "EP.00 升级试片", "EP00_暗盒观察_黑色电影美漫升级试片_14s.zip", "Anhe_EP00_Noir_Pilot_14s_Lossless_Pack.zip", "《暗盒观察》黑色电影美漫视觉升级试片（14s）", "EP00_noir_cover_16x9.jpg", "EP00_noir_preview_6frames.jpg", "EP00_noir_pilot_web_1080p30.mp4"),
    ]
    anhe_episodes = []
    for eid, code, zname, asset, title, cov_name, grid_name, mp4_name in anhe_specs:
        zp = anhe_deliv / zname
        if not zp.exists():
            continue
        staged, zfiles = stage_existing_zip(zp, asset)
        ep_dir = CREATOR_SITE / "assets" / "anhe" / eid.lower()
        ensure_dir(ep_dir)
        gallery = []
        poster_rel = ""
        if cov_name and (anhe_deliv / cov_name).exists():
            resize_jpg(anhe_deliv / cov_name, ep_dir / "cover_16x9.jpg", max_w=960)
            poster_rel = f"./assets/anhe/{eid.lower()}/cover_16x9.jpg"
            gallery.append(poster_rel)
        if grid_name and (anhe_deliv / grid_name).exists():
            resize_jpg(anhe_deliv / grid_name, ep_dir / "preview_6frames.jpg", max_w=960)
            gallery.append(f"./assets/anhe/{eid.lower()}/preview_6frames.jpg")
        copies = {}
        meta = {"durationSec": 0, "width": 1920, "height": 1080, "fps": 30}
        if mp4_name and (anhe_deliv / mp4_name).exists():
            meta = ffprobe_meta(anhe_deliv / mp4_name)
        with zipfile.ZipFile(zp) as zf:
            for n in zf.namelist():
                if n.endswith(".txt"):
                    txt = read_zip_text(zf, n)
                    if "00_" in n:
                        copies["overview"] = txt
                    elif "01_" in n:
                        copies["douyin"] = txt
                    elif "02_" in n:
                        copies["wechat"] = txt
                    elif "03_" in n:
                        copies["xhs"] = txt
                    elif "04_" in n:
                        copies["bili"] = txt
            if meta["durationSec"] == 0:
                mp4_member = next((n for n in zf.namelist() if n.lower().endswith(".mp4")), None)
                if mp4_member:
                    tmp_mp4 = CREATOR_SITE / "_release_staging" / f"_tmp_anhe_{eid}.mp4"
                    try:
                        with zf.open(mp4_member) as sf, open(tmp_mp4, "wb") as df:
                            shutil.copyfileobj(sf, df)
                        meta = ffprobe_meta(tmp_mp4)
                    finally:
                        if tmp_mp4.exists():
                            tmp_mp4.unlink()
        anhe_episodes.append({
            "id": f"anhe-{eid.lower()}",
            "epCode": code,
            "title": title,
            "tag": "16:9 横屏微动画",
            "aspect": "16:9",
            "posterRel": poster_rel,
            "gallery": gallery,
            "zipAssetName": asset,
            "zipDownloadUrl": release_url(CREATOR_REPO, RELEASE_TAG, asset),
            "zipSizeMB": round(staged.stat().st_size / (1024 * 1024), 2),
            "durationSec": meta["durationSec"],
            "durationText": format_duration(meta["durationSec"]),
            "resolution": f"{meta['width']}×{meta['height']}" if meta["width"] else "1920×1080",
            "fps": meta["fps"] or 30,
            "filesInsideZip": zfiles,
            "copies": copies,
        })

    accounts.append({
        "id": "anhe",
        "name": "暗盒观察",
        "fullName": "《暗盒观察》商业套路微动画",
        "badge": "16:9 黑色美漫 & 手绘",
        "accent": "#475569",
        "description": "日常消费与商业套路拆解横屏微动画（含无损原片 + 16:9 封面 + 6 帧分镜预览 + 全平台文案）",
        "bundleDownload": None,
        "episodes": anhe_episodes,
    })

    # ---------------------------------------------------------
    # ACCOUNT 3: 大柴和小馋（配料表避坑实验室）EP01..EP08
    # ---------------------------------------------------------
    dc_root = SCRATCH / "dachai-xhs-hub"
    dc_slugs = {
        "ep01": "SoySauce",
        "ep02": "WholeWheat",
        "ep03": "PureMilk",
        "ep04": "OysterSauce",
        "ep05": "RawSteak",
        "ep06": "Yogurt",
        "ep07": "CookingOil",
        "ep08": "Honey",
    }
    dc_episodes = []
    for folder in sorted(dc_root.iterdir()):
        pj = folder / "post.json"
        if not (folder.is_dir() and pj.exists()):
            continue
        post = json.loads(read_text_safe(pj))
        ep_id = post.get("id", folder.name.lower())
        slug = dc_slugs.get(ep_id, ep_id)
        code = post.get("code", ep_id.upper())
        name = post.get("name", "")
        video_file = folder / post["videoFile"]
        asset = f"Dachai_{ep_id.upper()}_{slug}_60fps_Lossless_Pack.zip"
        staged_zip = CREATOR_SITE / "_release_staging" / asset

        # Format clean copy texts
        tags_str = " ".join(f"#{t.lstrip('#')}" for t in (post.get("tags") or []))
        dy_copy = f"标题：{post.get('title', '')}\n\n{post.get('desc', '')}\n\n{tags_str}".strip()
        wx_copy = f"标题：{post.get('shortTitle') or post.get('title', '')}\n\n{post.get('wxDesc') or post.get('desc', '')}\n\n{tags_str}".strip()
        xhs_copy = f"标题：{post.get('title', '')}\n\n{post.get('xhsDesc') or post.get('desc', '')}\n\n{tags_str}".strip()
        bili_copy = f"标题：【大柴和小馋·配料表避坑】{post.get('title', '')}\n\n{post.get('desc', '')}\n\n{tags_str}".strip()
        overview_copy = (
            f"期数：{code} · {name}\n"
            f"排期建议：{post.get('schedule', '')}\n"
            f"原始视频：{post['videoFile']}（1080×1920 60fps 无损原片）\n"
            f"包含小红书 3:4 漫画图文：4 张（xhs_cards/01..04.jpg）\n"
            f"标签：{tags_str}"
        )

        # Build 100% lossless ZIP_STORED archive (zero video re-encoding!)
        with zipfile.ZipFile(staged_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.write(video_file, arcname=video_file.name)
            for cov_key in ("cover34File", "cover169File"):
                cf = post.get(cov_key)
                if cf and (folder / cf).exists():
                    zf.write(folder / cf, arcname=cf)
            xhs_dir = folder / (post.get("xhsCardsDir") or "xhs_cards")
            if xhs_dir.exists():
                for img in sorted(xhs_dir.glob("*.jpg")):
                    zf.write(img, arcname=f"xhs_cards/{img.name}")
            zf.writestr("00_排期与全部信息总览.txt", overview_copy.encode("utf-8"))
            zf.writestr("01_抖音发布文案.txt", dy_copy.encode("utf-8"))
            zf.writestr("02_微信视频号发布文案.txt", wx_copy.encode("utf-8"))
            zf.writestr("03_小红书4图图文发布文案.txt", xhs_copy.encode("utf-8"))
            zf.writestr("04_B站发布文案.txt", bili_copy.encode("utf-8"))

        # Copy crisp web cover + 4 XHS cards to static site assets for instant gallery preview
        web_dir = CREATOR_SITE / "assets" / "dachai" / ep_id
        ensure_dir(web_dir)
        poster_rel = ""
        gallery = []
        c34 = post.get("cover34File")
        if c34 and (folder / c34).exists():
            resize_jpg(folder / c34, web_dir / "cover_3x4.jpg", max_w=640)
            poster_rel = f"./assets/dachai/{ep_id}/cover_3x4.jpg"
        xhs_dir = folder / (post.get("xhsCardsDir") or "xhs_cards")
        if xhs_dir.exists():
            for img in sorted(xhs_dir.glob("*.jpg")):
                resize_jpg(img, web_dir / img.name, max_w=720)
                gallery.append(f"./assets/dachai/{ep_id}/{img.name}")

        meta = ffprobe_meta(video_file)
        with zipfile.ZipFile(staged_zip) as zf:
            zfiles = [
                {"name": i.filename, "sizeMB": round(i.file_size / (1024 * 1024), 2)}
                for i in zf.infolist()
            ]

        dc_episodes.append({
            "id": f"dachai-{ep_id}",
            "epCode": code,
            "title": f"{name}｜{post.get('title', '')}",
            "tag": f"60fps 暖漫 + 4张小红书图文 · {post.get('schedule', '')}",
            "aspect": "3:4",
            "posterRel": poster_rel or (gallery[0] if gallery else ""),
            "gallery": gallery,
            "zipAssetName": asset,
            "zipDownloadUrl": release_url(CREATOR_REPO, RELEASE_TAG, asset),
            "zipSizeMB": round(staged_zip.stat().st_size / (1024 * 1024), 2),
            "durationSec": meta["durationSec"],
            "durationText": format_duration(meta["durationSec"]),
            "resolution": f"{meta['width']}×{meta['height']}" if meta["width"] else "1080×1920",
            "fps": meta["fps"] or 60,
            "filesInsideZip": zfiles,
            "copies": {
                "overview": overview_copy,
                "douyin": dy_copy,
                "wechat": wx_copy,
                "xhs": xhs_copy,
                "bili": bili_copy,
            },
        })

    accounts.append({
        "id": "dachai",
        "name": "大柴和小馋",
        "fullName": "《大柴和小馋 · 配料表避坑实验室》",
        "badge": "60fps 2D 暖漫 + 小红书 4 图",
        "accent": "#EA580C",
        "description": "EP.01–EP.08 全 8 期 60fps 无损原片 + 每期 4 张小红书 3:4 漫画图文 + 四平台定制文案（打包为无损 STORE 压缩包）",
        "bundleDownload": None,
        "episodes": dc_episodes,
    })

    # ---------------------------------------------------------
    # ACCOUNT 4: 我在临城写代码
    # ---------------------------------------------------------
    lc_episodes = []

    # EP01: Full 3m20s Real-DEM Documentary
    lc_doc_dir = SCRATCH / "lincheng-doc-ep01"
    lc_doc_mp4 = SCRATCH / "lincheng-doc-ep01-web" / "lincheng_doc_ep01_full.mp4"
    if not lc_doc_mp4.exists():
        lc_doc_mp4 = lc_doc_dir / "lincheng_doc_ep01_full.mp4"
    lc_doc_copy_md = read_text_safe(lc_doc_dir / "publish_copy.md")

    lc_ep01_asset = "Lincheng_EP01_Code_Hometown_3m20s_Lossless_Pack.zip"
    lc_ep01_zip = CREATOR_SITE / "_release_staging" / lc_ep01_asset
    lc_ep01_webdir = CREATOR_SITE / "assets" / "lincheng" / "ep01"
    ensure_dir(lc_ep01_webdir)
    poster_src = SCRATCH / "lincheng-doc-ep01-web" / "poster.jpg"
    if poster_src.exists():
        resize_jpg(poster_src, lc_ep01_webdir / "poster.jpg", max_w=640)
    else:
        extract_poster(lc_doc_mp4, lc_ep01_webdir / "poster.jpg", seek_sec=17.9, width=640)

    lc_copies = {
        "overview": lc_doc_copy_md,
        "douyin": """【必挂定位：河北省邢台市临城县｜建议发布后置顶主页第 1 条】

在手机上搜河北临城，跳出来的往往只是几行冷冰冰的百科文字。作为一个留在临城写代码的开发者，我一直觉得挺可惜的。

于是这几天，我没拿无人机，也没拍一条实拍素材，而是用几千行代码，把咱 797 平方公里的家乡，从地上到地下重新“建”了一遍：
- 河北 → 邢台 → 真实临城官方区划三级缩放 + 30m 卫星高程 3D 晨光浮雕地形（海拔 39m → 1,418m，35% 群山 · 50% 丘陵 · 15% 平原）
- 母亲河「泜河（zhī hé）」与 1958 年老一辈肩挑背扛建起的 1.71 亿方岐山湖
- 地下 5 亿年中寒武世崆山白云洞（洞外 -3℃ 洞内依然恒温 17℃）
- 公元 742 年定名至今 1284 年未改名 + 含铁 <1% 的临城祁村邢窑白瓷（类银·类雪）
- 临城 4 镇 4 乡全坐标 + 临城腌肉、岐山湖酥鱼、黑花生、薄皮核桃

咱临城的孩子，也值得拥有跟大城市一样直观、一样酷的视觉科普。右下角可以收藏给孩子看看，临城老乡评论区报出你的乡镇！

#河北临城 #邢台临城 #用代码画世界 #我的宝藏家乡 #地理科普""",
        "wechat": """【必挂定位：河北·邢台·临城县】

很多临城孩子在初中历史和地理课本里背过“南青北白”“喀斯特地貌”，却很少见过把自家家乡讲得这么直观的视觉科普。

我是一名留在临城写代码的本地开发者。没用一帧航拍和实拍，纯用代码做了一部 3 分 20 秒的《河北·临城 797 km² 纸艺数字档案》：从太行三级阶梯、1958 年岐山湖水库、5 亿年恒温 17℃ 崆山白云洞，到含铁量不到 1% 的祁村邢窑白瓷与全县 8 乡镇风物。

片尾附有一屏完整《临城档案速查卡》，欢迎收藏转给孩子和在外打拼的临城老乡看看。

#河北临城 #临城县 #邢窑白瓷 #崆山白云洞 #家乡科普""",
        "xhs": """标题：0 实拍！我用代码把家乡河北临城建成了 3D 纸艺纪录片

作为一个留在河北县城写代码的独立开发者，总觉得小城的故事不该只停留在百度百科的几行黑字里。

花了几天时间，用真实官方地理边界 + 30 米卫星高程 DEM 写了套纯代码 3D 晨光浮雕引擎 + 原声室内乐配乐，把河北邢台·临城县做成了一条 3 分 20 秒的 Vox 编辑部风格数字档案长片：
1. 河北 → 邢台 → 真实临城三级地图缩放 & 39m–1,418m 真实 3D 浮雕地形 + 1958 岐山湖蓄水剖面
2. 5 亿年前中寒武世 · 崆山白云洞五大洞厅 & 17℃ 四季恒温折线图
3. 材料科学解码：为什么含铁量 <1% 的临城祁村瓷土，能在 1300℃ 烧出陆羽《茶经》里的「类银·类雪」
4. 临城 4 镇 4 乡全版图 + 四枚风物邮票 + 片尾一屏可截图速查卡

县城里的孩子，也值得拥有跟大城市一样酷的视觉科普与学习工具。这是 EP.01，评论区告诉我下一期想看什么！

#河北临城 #宝藏县城 #创意编程 #独立开发者 #数据可视化""",
        "bili": """标题：【纯代码纪录片】0 航拍 0 实拍！我用几千行代码把家乡河北·临城从地上到地下重建了一遍

整条 3 分 20 秒 1080×1920 纸艺风格纪录片 100% 由代码驱动，零外部图片与实拍素材：
- 地形引擎：真实官方行政边界（130000 / 130500 / 130522）三级缩放 + 真实 30 米 NASA SRTM 卫星高程 DEM 驱动的 3D 晨光浮雕
- 科普图解：1958 岐山湖大坝剖面、5 亿年崆山白云洞五大洞厅与四季温差双曲线、邢窑白瓷含铁量（>5% / >1% / <1%）与 1300℃ 烧结材料对比
- 音频工程：单通道全片旁白 + faster-whisper 逐字卡点 + Python 合成 6 乐章毛毡钢琴/大提琴室内乐（自动人声闪避）

全部地理与历史数据均核验自公开县志与考古资料。欢迎三连、收藏，并在评论区点菜 EP.02！

#创意编程 #数据可视化 #河北临城 #邢窑白瓷 #独立开发者""",
    }

    with zipfile.ZipFile(lc_ep01_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(lc_doc_mp4, arcname="EP01_我用代码把家乡河北临城重建了一遍_1080x1920_30fps.mp4")
        if poster_src.exists():
            zf.write(poster_src, arcname="EP01_高清封面_3D地形.jpg")
        zf.writestr("00_全平台发布文案与冷启动建议.md", lc_doc_copy_md.encode("utf-8"))
        zf.writestr("01_抖音发布文案.txt", lc_copies["douyin"].encode("utf-8"))
        zf.writestr("02_微信视频号发布文案.txt", lc_copies["wechat"].encode("utf-8"))
        zf.writestr("03_小红书发布文案.txt", lc_copies["xhs"].encode("utf-8"))
        zf.writestr("04_B站发布文案.txt", lc_copies["bili"].encode("utf-8"))

    meta_lc1 = ffprobe_meta(lc_doc_mp4)
    with zipfile.ZipFile(lc_ep01_zip) as zf:
        zfiles_lc1 = [{"name": i.filename, "sizeMB": round(i.file_size / (1024 * 1024), 2)} for i in zf.infolist()]

    lc_episodes.append({
        "id": "lincheng-ep01",
        "epCode": "EP.01",
        "title": "《我用代码，把家乡河北·临城“重建”了一遍》（置顶旗舰长片）",
        "tag": "真实 30m SRTM 地形 · 3分20秒",
        "aspect": "9:16",
        "posterRel": "./assets/lincheng/ep01/poster.jpg",
        "gallery": ["./assets/lincheng/ep01/poster.jpg"],
        "inlinePreviewUrl": "https://lizhewangluo.github.io/lincheng-doc-ep01-preview/",
        "zipAssetName": lc_ep01_asset,
        "zipDownloadUrl": release_url(CREATOR_REPO, RELEASE_TAG, lc_ep01_asset),
        "zipSizeMB": round(lc_ep01_zip.stat().st_size / (1024 * 1024), 2),
        "durationSec": meta_lc1["durationSec"],
        "durationText": format_duration(meta_lc1["durationSec"]),
        "resolution": f"{meta_lc1['width']}×{meta_lc1['height']}",
        "fps": meta_lc1["fps"] or 30,
        "filesInsideZip": zfiles_lc1,
        "copies": lc_copies,
    })

    # EP00: 18.5s Quiz Pilot
    lc_quiz_dir = SCRATCH / "lincheng-quiz-ep01"
    lc_quiz_mp4 = lc_quiz_dir / "lincheng_quiz_ep01_pilot_18s.mp4"
    if lc_quiz_mp4.exists():
        lc_q_asset = "Lincheng_EP00_Quiz_Pilot_18s_Lossless_Pack.zip"
        lc_q_zip = CREATOR_SITE / "_release_staging" / lc_q_asset
        lc_q_webdir = CREATOR_SITE / "assets" / "lincheng" / "ep00"
        ensure_dir(lc_q_webdir)
        meta_lc0 = extract_poster(lc_quiz_mp4, lc_q_webdir / "poster.jpg", seek_sec=6.5, width=540)
        q_script = read_text_safe(lc_quiz_dir / "script_review.md")
        q_dy = "临城老乡来接招！18 秒快问快答：这三张写进课本的临城名片，你能 3 秒内答全吗？\n\n#河北临城 #邢台临城 #用代码画世界 #临城老乡"
        with zipfile.ZipFile(lc_q_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.write(lc_quiz_mp4, arcname="EP00_临城轻问答试片_18s_1080x1920.mp4")
            zf.write(lc_q_webdir / "poster.jpg", arcname="EP00_封面图.jpg")
            if q_script:
                zf.writestr("00_脚本文案.md", q_script.encode("utf-8"))
            zf.writestr("01_抖音发布文案.txt", q_dy.encode("utf-8"))
        with zipfile.ZipFile(lc_q_zip) as zf:
            zfiles_lc0 = [{"name": i.filename, "sizeMB": round(i.file_size / (1024 * 1024), 2)} for i in zf.infolist()]
        lc_episodes.append({
            "id": "lincheng-ep00",
            "epCode": "EP.00 试片",
            "title": "临城轻问答试片（18.5s 亮色代码互动问答，可作 EP.02+ 备选）",
            "tag": "轻问答试片 · 9.6/10 QA",
            "aspect": "9:16",
            "posterRel": "./assets/lincheng/ep00/poster.jpg",
            "gallery": ["./assets/lincheng/ep00/poster.jpg"],
            "zipAssetName": lc_q_asset,
            "zipDownloadUrl": release_url(CREATOR_REPO, RELEASE_TAG, lc_q_asset),
            "zipSizeMB": round(lc_q_zip.stat().st_size / (1024 * 1024), 2),
            "durationSec": meta_lc0["durationSec"],
            "durationText": format_duration(meta_lc0["durationSec"]),
            "resolution": f"{meta_lc0['width']}×{meta_lc0['height']}",
            "fps": meta_lc0["fps"] or 30,
            "filesInsideZip": zfiles_lc0,
            "copies": {
                "douyin": q_dy,
                "overview": q_script[:3000] if q_script else q_dy,
            },
        })

    accounts.append({
        "id": "lincheng",
        "name": "我在临城写代码",
        "fullName": "《我在临城写代码》本地开发者档案",
        "badge": "Vox 纸艺 · 真实 30m DEM",
        "accent": "#C84B31",
        "description": "零广告纯代码家乡视觉科普（真实官方边界 + 30m SRTM 3D 地形 + 原片压缩包与四平台发布文案）",
        "bundleDownload": None,
        "episodes": lc_episodes,
    })

    total_eps = sum(len(a["episodes"]) for a in accounts)
    total_mb = round(
        sum(e["zipSizeMB"] for a in accounts for e in a["episodes"])
        + (gd_bundle_info["sizeMB"] if gd_bundle_info else 0),
        2,
    )

    catalog = {
        "siteType": "multi-account-hub",
        "repo": CREATOR_REPO,
        "releaseTag": RELEASE_TAG,
        "siteName": "多账号原画质交付总站",
        "updatedAt": "2026-12-08",
        "accountCount": len(accounts),
        "episodeCount": total_eps,
        "totalSizeMB": total_mb,
        "guitarSiteUrl": "https://lizhewangluo.github.io/jiayin-guitar-hub/",
        "accounts": accounts,
    }

    (CREATOR_SITE / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"  [OK] 4-Account Hub: {len(accounts)} accounts, {total_eps} episodes, {total_mb} MB lossless ZIPs staged.")


if __name__ == "__main__":
    build_guitar_hub()
    build_creator_hub()
    print("=== ALL STAGING DONE ===")
