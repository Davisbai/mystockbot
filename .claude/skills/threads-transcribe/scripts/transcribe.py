"""Transcribe a video (speech + on-screen text) with Gemini, output Traditional Chinese.

Usage: python3 -I transcribe.py video.mp4 out.md [--title T] [--url U] [--mode full|cards]
  full  : narration with [mm:ss] + every on-screen caption (quote/lyric videos)
  cards : narration with [mm:ss] + only title/key cards (talking-head videos with burned-in subtitles)
Videos > 18 MB are first shrunk to 480p/32k audio with ffmpeg.
"""
import argparse, base64, json, os, pathlib, subprocess, sys, tempfile, urllib.request

API = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
PROMPTS = {
    "full": "請完整轉寫這支影片，繁體中文（台灣用語；簡體請轉繁體）：\n1. 【旁白／人聲】逐字稿，附 [mm:ss]；若是歌曲，寫歌詞並標註為歌詞，盡量辨識歌名與歌手。\n2. 【畫面文字】依出現順序逐字抄錄畫面上所有字幕與文字，附 [mm:ss]，不要摘要。\n3. 一行描述影片類型與畫面；講者若無字幕標示姓名，不要猜名字。",
    "cards": "請完整轉寫這支影片，繁體中文（台灣用語；簡體請轉繁體）：\n1. 【旁白】逐字稿，附 [mm:ss]，依段落分段。\n2. 【畫面文字】只列標題與重點字卡（不要重複逐字字幕），附 [mm:ss]；若有指令、程式碼或提示詞請逐字抄錄。\n3. 一行描述影片類型與畫面；講者若無字幕標示姓名，不要猜名字。",
}


def shrink(src):
    if os.path.getsize(src) <= 18 * 1024 * 1024:
        return src
    dst = os.path.join(tempfile.mkdtemp(), "small.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", "scale=-2:480", "-r", "15",
                    "-c:v", "libx264", "-crf", "32", "-c:a", "aac", "-b:a", "32k", "-ac", "1", dst], check=True)
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video"); ap.add_argument("out")
    ap.add_argument("--title", default=""); ap.add_argument("--url", default="")
    ap.add_argument("--mode", choices=list(PROMPTS), default="full")
    a = ap.parse_args()
    data = base64.b64encode(pathlib.Path(shrink(a.video)).read_bytes()).decode()
    body = {"contents": [{"parts": [{"inline_data": {"mime_type": "video/mp4", "data": data}},
                                    {"text": PROMPTS[a.mode]}]}]}
    key = os.environ.get("GEMINI_API_KEY", "proxy-injected")
    for m in ["gemini-2.5-flash", "gemini-flash-latest"]:
        try:
            req = urllib.request.Request(API.format(m), json.dumps(body).encode(),
                                         {"Content-Type": "application/json", "x-goog-api-key": key})
            r = json.load(urllib.request.urlopen(req, timeout=600))
            text = r["candidates"][0]["content"]["parts"][-1]["text"]
            break
        except Exception as e:
            print(f"{m} failed: {e}", file=sys.stderr)
    else:
        sys.exit(1)
    head = [f"# {a.title}" if a.title else "", a.url, f"（Gemini {m} 自動轉寫，可能有誤字）", ""]
    pathlib.Path(a.out).write_text("\n".join(x for x in head if x is not None) + "\n" + text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
