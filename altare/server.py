#!/usr/bin/env python3
"""Bank Link Affiliate — server Altare/VPS.

Klik "Tukar Video Baru" di halaman -> POST /api/tukar -> server cari video
TikTok produk yang sama (yt-dlp), unduh, edit 9:16 speed 1,2 watermark
bajupologiardano (ffmpeg), lalu ganti file stok-video produk itu.
Video lama TIDAK dihapus sebelum video baru berhasil dibuat.
"""
import json, os, re, shutil, subprocess, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("DATA_DIR", os.path.join(BASE, "data"))
try:
    os.makedirs(DATA, exist_ok=True)
    _probe = os.path.join(DATA, ".write-test")
    with open(_probe, "w") as _f: _f.write("ok")
    os.remove(_probe)
except Exception:
    # Disk app read-only / DATA_DIR tidak bisa ditulis: jangan crash saat Start.
    import tempfile
    DATA = os.path.join(tempfile.gettempdir(), "bank-link-affiliate-data")
    os.makedirs(DATA, exist_ok=True)
STOK_BUNDLE = os.path.join(BASE, "stok-video")
if not os.path.isdir(STOK_BUNDLE) and os.path.isdir(os.path.join(BASE, "..", "stok-video")):
    STOK_BUNDLE = os.path.normpath(os.path.join(BASE, "..", "stok-video"))
STOK_DATA = os.path.join(DATA, "stok-video")
try:
    PORT = int(os.environ.get("PORT", "8080"))
except Exception:
    PORT = 8080
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "").strip()
FONT = os.path.join(BASE, "DejaVuSans-Bold.ttf")
if not os.path.isfile(FONT):
    FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe: return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None

def yt_dlp_ok():
    try:
        import yt_dlp  # noqa
        return True
    except Exception:
        return shutil.which("yt-dlp") is not None

FFMPEG = ffmpeg_exe()
YTDLP = [sys.executable, "-m", "yt_dlp"] if yt_dlp_ok() else ["yt-dlp"]
_tools_tried = False

def ensure_tools():
    """yt-dlp/ffmpeg HANYA untuk fitur Tukar, bukan untuk Start.
    requirements.txt sengaja kosong (stdlib saja) supaya instalasi di
    Altare tidak pernah crash. Saat Tukar pertama kali ditekan dan alat
    belum ada, coba pasang sekali; gagal pun server tetap hidup dan
    video lama tetap dipakai."""
    global FFMPEG, YTDLP, _tools_tried
    if yt_dlp_ok() and FFMPEG:
        YTDLP = [sys.executable, "-m", "yt_dlp"]
        return True
    if _tools_tried:
        return yt_dlp_ok() and bool(FFMPEG)
    _tools_tried = True
    pkgs = []
    if not yt_dlp_ok(): pkgs.append("yt-dlp")
    if not FFMPEG: pkgs.append("imageio-ffmpeg")
    for extra in ([], ["--break-system-packages"], ["--user"]):
        try:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-q",
                                "--disable-pip-version-check", "--no-cache-dir"] + extra + pkgs,
                               capture_output=True, text=True, timeout=600)
            if r.returncode == 0:
                break
        except Exception:
            pass
    FFMPEG = ffmpeg_exe()
    if yt_dlp_ok():
        YTDLP = [sys.executable, "-m", "yt_dlp"]
    return yt_dlp_ok() and bool(FFMPEG)

os.makedirs(STOK_DATA, exist_ok=True)

jobs = {}          # id -> dict
jobs_lock = threading.Lock()
queue = []
queue_lock = threading.Lock()
worker_started = False

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception:
        return default

def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)

JOBS_FILE = os.path.join(DATA, "jobs.json")
HISTORY_FILE = os.path.join(DATA, "history.json")  # productId -> [tiktok video id terpakai]
jobs = load_json(JOBS_FILE, {})
for j in jobs.values():
    if j.get("status") in ("antri", "proses"):
        j["status"] = "gagal"; j["pesan"] = "Server restart saat proses, klik Tukar lagi."

def persist_jobs():
    try:
        with jobs_lock: save_json(JOBS_FILE, jobs)
    except Exception:
        pass  # jangan crash request hanya karena disk tidak bisa ditulis

def set_job(jid, **kw):
    with jobs_lock:
        jobs[jid].update(kw); jobs[jid]["updated"] = int(time.time())
    persist_jobs()

def keywords(nama):
    stop = {"dan","yang","untuk","dengan","pria","wanita","viral","premium","original","pcs","ml","gr","in"}
    words = re.findall(r"[a-z0-9]+", nama.lower())
    return [w for w in words if len(w) > 2 and w not in stop][:8]

def run(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)

def _kandidat_dari_entries(entries, nama, history, sumber):
    kws = set(keywords(nama)); out = []
    for e in entries or []:
        if not e: continue
        vid = str(e.get("id") or "")
        url = e.get("webpage_url") or e.get("url") or ""
        if not vid or vid in history: continue
        if url and not url.startswith("http"):
            url = f"https://www.tiktok.com/@_/video/{vid}" if sumber == "TikTok" else f"https://www.youtube.com/watch?v={vid}"
        title = (e.get("title") or e.get("description") or "").lower()
        score = sum(1 for k in kws if k in title)
        dur = e.get("duration") or 0
        if dur and not (5 <= dur <= 240): continue
        if score >= 2:
            out.append({"id": vid, "url": url, "title": e.get("title") or "", "score": score, "sumber": sumber})
    out.sort(key=lambda x: -x["score"])
    return out

def cari_kandidat(nama, product_id, toko=""):
    """Cari video produk yang sama: TikTok (akun toko + halaman pencarian),
    cadangan YouTube Shorts. Wajib cocok >=2 kata kunci nama produk."""
    history = load_json(HISTORY_FILE, {}).get(product_id, [])
    query = " ".join(keywords(nama)[:6])
    errors = []
    targets = []
    if toko:
        targets.append((f"https://www.tiktok.com/@{toko}", "TikTok"))
    targets += [(f"ytsearch15:{query} shorts", "YouTube"),
                (f"ytsearch15:{query}", "YouTube")]
    for target, sumber in targets:
        try:
            r = run(YTDLP + ["--flat-playlist", "--no-warnings", "--playlist-end", "30", "-J", target], timeout=120)
            if r.returncode != 0:
                errors.append((r.stderr or "yt-dlp gagal")[-160:]); continue
            info = json.loads(r.stdout or "{}")
            out = _kandidat_dari_entries(info.get("entries"), nama, history, sumber)
            if out: return out
            errors.append(f"{sumber}: tidak ada yang cocok nama produk.")
        except FileNotFoundError:
            raise RuntimeError("yt-dlp belum terpasang di server.")
        except subprocess.TimeoutExpired:
            errors.append(f"{sumber}: pencarian timeout.")
        except Exception as e:
            errors.append(str(e)[:160])
    raise RuntimeError("Tidak ketemu video baru produk yang sama. " + " | ".join(errors[-2:]))

def unduh(url, dest):
    if not FFMPEG:
        raise RuntimeError("ffmpeg belum tersedia di server.")
    r = run(YTDLP + [ "--no-warnings", "--ffmpeg-location", FFMPEG, "--max-filesize", "80M",
             "-f", "mp4/best[ext=mp4]/best", "-o", dest, url], timeout=300)
    if r.returncode != 0 or not os.path.exists(dest) or os.path.getsize(dest) < 50000:
        raise RuntimeError("Gagal unduh video TikTok: " + (r.stderr or "")[-200:])

def edit_video(src, out, thumb):
    if not FFMPEG:
        raise RuntimeError("ffmpeg belum tersedia di server.")
    if shutil.which("ffprobe"):
        probe = run(["ffprobe","-v","error","-show_entries","stream=codec_type","-of","json",src], timeout=60)
        has_audio = '"audio"' in probe.stdout
    else:
        probe = run([FFMPEG,"-i",src], timeout=60)
        has_audio = "Audio:" in (probe.stderr or "")
    vf = ("scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setpts=PTS/1.2,"
          f"drawtext=fontfile={FONT}:text='bajupologiardano':fontsize=42:fontcolor=white@0.38:"
          "shadowcolor=black@0.45:shadowx=2:shadowy=2:x=(w-text_w)/2:y=(h-text_h)/2")
    cmd = [FFMPEG,"-y","-v","error","-i",src,"-vf",vf,"-r","30","-c:v","libx264",
           "-preset","veryfast","-crf","26","-maxrate","1800k","-bufsize","3600k","-pix_fmt","yuv420p"]
    cmd += ["-af","atempo=1.2","-c:a","aac","-b:a","96k"] if has_audio else ["-an"]
    cmd += ["-movflags","+faststart",out]
    r = run(cmd, timeout=600)
    if r.returncode != 0 or not os.path.exists(out):
        raise RuntimeError("Gagal edit video: " + (r.stderr or "")[-200:])
    run([FFMPEG,"-y","-v","error","-ss","1","-i",out,"-frames:v","1",
         "-vf","scale=360:640","-q:v","4",thumb], timeout=60)

def proses_job(jid):
    job = jobs[jid]; pid = job["productId"]; nama = job["nama"]
    set_job(jid, status="proses", pesan="Mencari video baru produk yang sama…")
    tmp_src = os.path.join(DATA, f"tmp-{jid}.mp4")
    tmp_out = os.path.join(DATA, f"out-{jid}.mp4")
    tmp_thumb = os.path.join(DATA, f"out-{jid}.jpg")
    try:
        if not ensure_tools():
            raise RuntimeError("Alat tukar (yt-dlp/ffmpeg) belum bisa dipasang di server.")
        if job.get("videoUrl"):
            kandidat = [{"id": "manual", "url": job["videoUrl"], "title": nama}]
        else:
            kandidat = cari_kandidat(nama, pid, job.get('toko',''))
        last_err = None
        for k in kandidat[:5]:
            try:
                set_job(jid, pesan="Mengunduh & mengedit video baru (9:16, speed 1,2, watermark)…")
                unduh(k["url"], tmp_src)
                edit_video(tmp_src, tmp_out, tmp_thumb)
                # berhasil -> baru ganti file stok (atomik), video lama aman sampai titik ini
                os.replace(tmp_out, os.path.join(STOK_DATA, pid + ".mp4"))
                if os.path.exists(tmp_thumb):
                    os.replace(tmp_thumb, os.path.join(STOK_DATA, pid + ".jpg"))
                hist = load_json(HISTORY_FILE, {})
                hist.setdefault(pid, []).append(k["id"])
                save_json(HISTORY_FILE, hist)
                set_job(jid, status="selesai", pesan="Video baru sudah terpasang. Refresh halaman / tap Putar.",
                        sumber=k["url"], video=f"stok-video/{pid}.mp4?v={int(time.time())}")
                return
            except Exception as e:
                last_err = e; continue
        raise RuntimeError(str(last_err) if last_err else "Semua kandidat gagal.")
    except Exception as e:
        set_job(jid, status="gagal", pesan=str(e)[:400] + " Video lama tetap dipakai.")
    finally:
        for p in (tmp_src, tmp_out, tmp_thumb):
            try: os.remove(p)
            except OSError: pass

def worker():
    while True:
        with queue_lock:
            jid = queue.pop(0) if queue else None
        if jid is None:
            time.sleep(1); continue
        proses_job(jid)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def send_file(self, path, ctype):
        if not os.path.isfile(path):
            self.send_json(404, {"ok": False, "pesan": "File tidak ada"}); return
        size = os.path.getsize(path)
        rng = self.headers.get("Range", "")
        start, end = 0, size - 1
        if rng.startswith("bytes="):
            try:
                a, _, b = rng[6:].partition("-")
                start = int(a) if a else 0
                end = int(b) if b else size - 1
            except ValueError: pass
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng: self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start); remaining = end - start + 1
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk: break
                self.wfile.write(chunk); remaining -= len(chunk)
    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            self.send_file(os.path.join(BASE, "index.html"), "text/html; charset=utf-8")
        elif path == "/api/health":
            self.send_json(200, {"ok": True, "app": "bank-link-affiliate-altare",
                                 "tokenWajib": bool(ADMIN_TOKEN),
                                 "ytDlp": yt_dlp_ok(), "ffmpeg": bool(FFMPEG),
                                 "versi": "stdlib-start-v2",
                                 "antri": sum(1 for j in jobs.values() if j["status"] in ("antri","proses"))})
        elif path == "/api/jobs":
            self.send_json(200, {"ok": True, "jobs": sorted(jobs.values(), key=lambda j: -j.get("created",0))[:20]})
        elif path.startswith("/api/jobs/"):
            j = jobs.get(path.split("/")[-1])
            self.send_json(200 if j else 404, {"ok": bool(j), "job": j})
        elif path.startswith("/stok-video/"):
            name = os.path.basename(path)
            if not re.fullmatch(r"[A-Za-z0-9_-]+\.(mp4|jpg)", name):
                self.send_json(400, {"ok": False}); return
            # hasil tukar (data) didahulukan, baru bawaan paket
            p = os.path.join(STOK_DATA, name)
            if not os.path.isfile(p): p = os.path.join(STOK_BUNDLE, name)
            self.send_file(p, "video/mp4" if name.endswith(".mp4") else "image/jpeg")
        else:
            self.send_json(404, {"ok": False, "pesan": "Tidak ada"})
    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/tukar":
            self.send_json(404, {"ok": False}); return
        if ADMIN_TOKEN and self.headers.get("X-Admin-Token", "") != ADMIN_TOKEN:
            self.send_json(401, {"ok": False, "pesan": "Token salah. Isi token yang sama dengan ADMIN_TOKEN di Altare."}); return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except Exception:
            self.send_json(400, {"ok": False, "pesan": "Data tidak valid"}); return
        pid = str(body.get("productId") or "").strip()
        nama = str(body.get("nama") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,40}", pid) or not nama:
            self.send_json(400, {"ok": False, "pesan": "productId/nama produk wajib ada"}); return
        video_url = str(body.get("videoUrl") or "").strip()
        if video_url and not re.match(r"https://(www\.|vt\.|vm\.)?tiktok\.com/", video_url):
            self.send_json(400, {"ok": False, "pesan": "videoUrl harus link TikTok"}); return
        with jobs_lock:
            aktif = [j for j in jobs.values() if j["status"] in ("antri", "proses")]
            if any(j["productId"] == pid for j in aktif):
                self.send_json(409, {"ok": False, "pesan": "Produk ini sedang ditukar, tunggu selesai."}); return
            if len(aktif) >= 5:
                self.send_json(429, {"ok": False, "pesan": "Antrian penuh (5), tunggu dulu."}); return
            jid = uuid.uuid4().hex[:12]
            jobs[jid] = {"id": jid, "productId": pid, "nama": nama,
                         "kategori": body.get("kategori",""), "toko": body.get("toko",""),
                         "linkShopee": body.get("linkShopee",""), "videoUrl": video_url,
                         "status": "antri", "pesan": "Masuk antrian…", "created": int(time.time())}
        persist_jobs()
        with queue_lock: queue.append(jid)
        self.send_json(202, {"ok": True, "jobId": jid, "pesan": "Sedang dicarikan video baru, jangan tutup halaman."})

if __name__ == "__main__":
    threading.Thread(target=worker, daemon=True).start()
    print(f"Bank Link Affiliate jalan di port {PORT} (token wajib: {bool(ADMIN_TOKEN)})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
