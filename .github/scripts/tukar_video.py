#!/usr/bin/env python3
"""Tukar video stok otomatis dari Issue TUKAR-VIDEO.

Mencari video lain untuk produk yang sama di TikTok (tanpa link dari
pengguna), mengeditnya 9:16 + speed 1,2 + watermark bajupologiardano,
lalu mengganti stok-video/<productId>.mp4 dan thumbnail-nya.
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path.cwd()
RESULT = Path(os.environ.get("RESULT_FILE", "/tmp/tukar-result.md"))
COMMIT_MSG = Path("/tmp/tukar-commit.txt")
HISTORY = ROOT / "stok-video" / ".sumber.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept-Language": "id-ID,id;q=0.9,en;q=0.8"}
STOP = {"yang", "dan", "untuk", "dengan", "pria", "wanita", "original",
        "terbaru", "premium", "murah", "promo", "ready", "stok"}


def tulis_hasil(teks):
    RESULT.write_text(teks, encoding="utf-8")
    print(teks)


def ambil_field(body, label):
    pola = [r"(?im)^\s*" + label + r"\s*:\s*(.+)$",
            r"(?im)^#{2,3}\s*" + label + r"\s*\n+\s*(.+)$"]
    for p in pola:
        m = re.search(p, body or "")
        if m:
            return m.group(1).strip().strip("*")
    return ""


def fetch(url):
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read().decode("utf-8", "ignore")
    except Exception as e:
        print("fetch gagal:", url[:90], e)
        return ""


def ekstrak_url_tiktok(teks):
    if not teks:
        return []
    t = html.unescape(teks)
    for _ in range(2):
        t = urllib.parse.unquote(t)
    t = t.replace("\\u002F", "/").replace("\\/", "/")
    return re.findall(r"https?://(?:www\.)?tiktok\.com/@[\w.\-]+/video/\d+", t)


def cari_kandidat(queries):
    kandidat = {}

    def tambah(urls, sumber):
        for u in urls:
            vid = u.rstrip("/").split("/")[-1]
            if vid not in kandidat:
                kandidat[vid] = u
                print("kandidat", sumber, u)

    for q in queries:
        enc = urllib.parse.quote(q)
        tambah(ekstrak_url_tiktok(fetch(
            "https://www.tiktok.com/search?q=" + enc)), "tiktok-search")
        qsite = urllib.parse.quote('site:tiktok.com/video "' + q + '"')
        tambah(ekstrak_url_tiktok(fetch(
            "https://html.duckduckgo.com/html/?q=" + qsite)), "duckduckgo")
        tambah(ekstrak_url_tiktok(fetch(
            "https://www.bing.com/search?q=" + qsite + "&count=30")), "bing")
        try:
            r = subprocess.run(
                ["yt-dlp", "--flat-playlist", "--no-warnings",
                 "--print", "webpage_url", "tiktoksearch15:" + q],
                capture_output=True, text=True, timeout=90)
            tambah(ekstrak_url_tiktok(r.stdout), "yt-dlp-search")
            if r.returncode != 0:
                print("yt-dlp search tidak tersedia:",
                      (r.stderr or "").strip()[-200:])
        except Exception as e:
            print("yt-dlp search gagal:", e)
        if len(kandidat) >= 40:
            break
    return kandidat


def token(teks):
    return {w for w in re.findall(r"[a-z0-9]+", (teks or "").lower())
            if len(w) > 2 and w not in STOP}


def metadata(url):
    try:
        r = subprocess.run(
            ["yt-dlp", "--dump-single-json", "--no-download",
             "--no-warnings", url],
            capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout)
        print("metadata gagal", url, (r.stderr or "").strip()[-200:])
    except Exception as e:
        print("metadata gagal", url, e)
    return None


def durasi(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def ada_audio(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    return bool(r.stdout.strip())


def frame_kecil(path, detik):
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(max(detik, 0.1)), "-i",
         str(path), "-frames:v", "1", "-vf", "scale=32:32,format=gray",
         "-f", "rawvideo", "-"], capture_output=True)
    return r.stdout


def mirip_video_lama(lama, baru):
    if not lama.exists():
        return False
    a = frame_kecil(lama, durasi(lama) * 0.3)
    b = frame_kecil(baru, durasi(baru) * 0.3)
    if len(a) != 1024 or len(b) != 1024:
        return False
    beda = sum(abs(x - y) for x, y in zip(a, b)) / 1024
    print("beda frame dengan video lama:", round(beda, 2))
    return beda < 8


def edit_video(raw, out):
    vf = ("scale=720:1280:force_original_aspect_ratio=increase,"
          "crop=720:1280,setpts=PTS/1.2,"
          "drawtext=fontfile=/usr/share/fonts/truetype/dejavu/"
          "DejaVuSans-Bold.ttf:text='bajupologiardano':fontsize=36:"
          "fontcolor=white@0.85:borderw=2:bordercolor=black@0.5:"
          "x=(w-text_w)/2:y=h-90")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(raw),
           "-vf", vf, "-r", "30"]
    if ada_audio(raw):
        cmd += ["-af", "atempo=1.2", "-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)


def perbarui_index(pid, produk, kategori, toko):
    idx = ROOT / "index.html"
    teks = idx.read_text(encoding="utf-8")
    if pid not in teks:
        entri = {
            "id": "stok-" + pid, "nama": produk, "kategori": kategori,
            "harga": 0, "komisi": 0, "link": "",
            "foto": "stok-video/" + pid + ".jpg",
            "video": "stok-video/" + pid + ".mp4",
            "catatan": "Video otomatis GitHub Actions",
            "productId": pid, "toko": toko, "caption": produk,
            "ts": int(time.time() * 1000)}
        teks = teks.replace("const STOK_VIDEO=[",
                            "const STOK_VIDEO=[\n" +
                            json.dumps(entri, ensure_ascii=False) + ",", 1)
    teks = re.sub(r'const CACHE_V="[^"]*"',
                  'const CACHE_V="' + str(int(time.time())) + '"', teks, 1)
    teks = re.sub(r"bankLinkStokV3(?:-\d+)?", "bankLinkStokV3-" + str(int(time.time())), teks); teks = re.sub(r"bankLinkStokV4(?:-\d+)?", "bankLinkStokV4-" + str(int(time.time())), teks); idx.write_text(teks, encoding="utf-8")


def main():
    body = os.environ.get("ISSUE_BODY", "")
    produk = (os.environ.get("INPUT_PRODUK") or
              ambil_field(body, "Produk") or
              re.sub(r"(?i)^TUKAR-VIDEO\s*:?\s*", "",
                     os.environ.get("ISSUE_TITLE", "")).strip())
    pid = (os.environ.get("INPUT_PRODUCT_ID") or
           ambil_field(body, r"Product ID(?: TikTok)?") or
           ambil_field(body, "Product ID TikTok"))
    m = re.search(r"\d{10,}", pid or "")
    pid = m.group(0) if m else ""
    kategori = os.environ.get("INPUT_KATEGORI") or ambil_field(body, "Kategori")
    toko = os.environ.get("INPUT_TOKO") or ambil_field(body, "Toko")
    dry = (os.environ.get("DRY_RUN", "").lower() == "true")
    if not produk or not pid:
        raise RuntimeError(
            "Issue harus berisi baris 'Produk: ...' dan "
            "'Product ID TikTok: ...'. Produk terbaca: '" + produk +
            "', Product ID terbaca: '" + pid + "'.")
    print("Produk:", produk, "| Product ID:", pid, "| dry:", dry)

    nama_bersih = re.sub(r"\([^)]*\)", " ", produk)
    nama_bersih = re.sub(r"\s+", " ", nama_bersih).strip()
    kata = nama_bersih.split()
    queries = [nama_bersih, " ".join(kata[:7]),
               (nama_bersih + " " + toko).strip()]
    queries = list(dict.fromkeys(q for q in queries if q))
    kandidat = cari_kandidat(queries)
    print("total kandidat:", len(kandidat))

    riwayat = {}
    if HISTORY.exists():
        try:
            riwayat = json.loads(HISTORY.read_text(encoding="utf-8"))
        except Exception:
            riwayat = {}
    sudah_dipakai = {str(x.get("videoId")) for x in riwayat.get(pid, [])}

    token_produk = token(produk)
    dinilai = []
    for vid, url in list(kandidat.items())[:40]:
        if vid in sudah_dipakai:
            continue
        meta = metadata(url)
        if not meta:
            continue
        dur = meta.get("duration") or 0
        if dur and not (5 <= dur <= 240):
            continue
        cocok = len(token_produk & token(
            (meta.get("title") or "") + " " +
            (meta.get("description") or "")))
        print("skor", cocok, url, (meta.get("title") or "")[:80])
        if cocok >= 2:
            dinilai.append((cocok, meta.get("view_count") or 0, vid, url, meta))
    dinilai.sort(key=lambda x: (x[0], x[1]), reverse=True)

    if dry:
        baris = ["Dry run tukar video untuk **" + produk + "** (" + pid + ")",
                 "", "Kandidat ditemukan: " + str(len(kandidat)) +
                 ", lolos penilaian: " + str(len(dinilai)), ""]
        for skor, views, vid, url, meta in dinilai[:10]:
            baris.append("- skor " + str(skor) + " · " + url + " · " +
                         (meta.get("title") or "")[:100])
        tulis_hasil("\n".join(baris))
        return 0 if dinilai else 1
    if not dinilai:
        raise RuntimeError(
            "Tidak ditemukan video TikTok lain yang cocok untuk produk '" +
            produk + "'. Coba lagi nanti atau periksa nama produknya.")

    target = ROOT / "stok-video" / (pid + ".mp4")
    thumb = ROOT / "stok-video" / (pid + ".jpg")
    target.parent.mkdir(exist_ok=True)
    galat = []
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        for skor, views, vid, url, meta in dinilai[:8]:
            try:
                print("mencoba", url)
                subprocess.run(
                    ["yt-dlp", "--no-playlist", "--no-warnings",
                     "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
                     "--merge-output-format", "mp4",
                     "-o", str(td / "raw.%(ext)s"), url],
                    check=True, timeout=300)
                raw = next(td.glob("raw.*"))
                out = td / "out.mp4"
                edit_video(raw, out)
                if mirip_video_lama(target, out):
                    galat.append(url + " (sama dengan video lama)")
                    raw.unlink(missing_ok=True)
                    out.unlink(missing_ok=True)
                    continue
                shutil.copyfile(out, target)
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i",
                     str(target), "-frames:v", "1", "-vf",
                     "scale=540:960", "-q:v", "3", str(thumb)], check=True)
                riwayat.setdefault(pid, []).append({
                    "videoId": vid, "url": url,
                    "judul": meta.get("title") or "",
                    "ts": int(time.time())})
                HISTORY.write_text(json.dumps(riwayat, ensure_ascii=False,
                                              indent=1), encoding="utf-8")
                perbarui_index(pid, produk, kategori, toko)
                COMMIT_MSG.write_text(
                    "Tukar video otomatis: " + produk[:70], encoding="utf-8")
                tulis_hasil(
                    "✅ Video berhasil ditukar otomatis.\n\n"
                    "- Produk: **" + produk + "**\n"
                    "- Berkas: `stok-video/" + pid + ".mp4` + thumbnail\n"
                    "- Sumber video baru: " + url + "\n"
                    "- Judul sumber: " + (meta.get("title") or "-") + "\n"
                    "- Edit: 9:16, speed 1,2, watermark bajupologiardano\n\n"
                    "Situs GitHub Pages akan diperbarui beberapa menit lagi.")
                return 0
            except Exception as e:
                galat.append(url + " (" + str(e)[:150] + ")")
                for f in td.glob("*"):
                    f.unlink(missing_ok=True)
    raise RuntimeError("Semua kandidat gagal diproses:\n- " +
                       "\n- ".join(galat))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        tulis_hasil("❌ Tukar video otomatis gagal.\n\n" + str(e) +
                    "\n\nIssue dibiarkan terbuka; perbaiki isi Issue lalu "
                    "tutup-buka (reopen) untuk mencoba lagi.")
        sys.exit(1)
