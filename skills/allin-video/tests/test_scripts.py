"""用合成素材跑一遍自己写的脚本。从 skill 目录运行：python -m unittest discover tests -v

没装 FFmpeg 时，媒体相关的测试会跳过；没装 Playwright 时，图卡测试会跳过。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS, REVIEW = ROOT / "scripts", ROOT / "review"
sys.path.insert(0, str(SCRIPTS))
import _audio  # noqa: E402
import _common  # noqa: E402
import _subtitles  # noqa: E402
import _text  # noqa: E402

HAS_FFMPEG = bool(_common.find_tool("ffmpeg") and _common.find_tool("ffprobe"))
try:
    import playwright  # noqa: F401
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False


def call(script, *args, env=None):
    return subprocess.run([sys.executable, "-X", "utf8", str(script), *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})


class Media(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_FFMPEG:
            raise unittest.SkipTest("没有 FFmpeg")
        cls.temporary = tempfile.TemporaryDirectory(prefix="allin-test-")
        cls.dir = Path(cls.temporary.name)
        for fps in (25, 30):
            _common.run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r={fps}:d=4",
                        "-f", "lavfi", "-i", "sine=f=330:d=4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", cls.dir / f"src{fps}.mp4")
        (cls.dir / "src.srt").write_text(
            "1\n00:00:00,300 --> 00:00:01,500\n第一句\n\n2\n00:00:01,600 --> 00:00:02,400\n跨剪点\n\n"
            "3\n00:00:02,500 --> 00:00:03,600\n第二段 B601\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def plan(self, name, fps, speed=1):
        path = self.dir / name
        path.write_text(json.dumps({"sources": {"a": {"video": f"src{fps}.mp4", "srt": "src.srt"}},
                                    "keep": [{"source": "a", "start": 0.25, "end": 1.75, "speed": speed},
                                             {"source": "a", "start": 2.25, "end": 3.75}]}), encoding="utf-8")
        return path

    def render(self, source_fps, fps, speed=1, extra=()):
        output = self.dir / f"cut_{source_fps}_{fps}_{speed}.mp4"
        done = call(SCRIPTS / "rough_cut.py", "render", "--plan", self.plan(f"k{source_fps}{speed}.json", source_fps, speed),
                    "--output", output, "--fps", fps, "--preset", "ultrafast", "--force", *extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        return output, json.loads(done.stdout)

    def test_frame_counts_at_25_and_30_fps(self):
        for source in (25, 30):
            for fps, frames in ((25, 76), (30, 90)):
                with self.subTest(source=source, fps=fps):
                    output, result = self.render(source, fps)
                    self.assertEqual(result["frames"], frames)
                    stream = _common.video_stream(_common.ffprobe(output))
                    self.assertEqual(stream["avg_frame_rate"], f"{fps}/1")

    def test_subtitles_follow_the_cut(self):
        output, _ = self.render(30, 30)
        text = output.with_suffix(".srt").read_text(encoding="utf-8")
        self.assertEqual(text.count("-->"), 3, text)  # 跨剪点的那条两半紧挨着，合成一条
        self.assertIn("00:00:00,050 --> 00:00:01,250\n第一句", text)
        self.assertIn("00:00:01,350 --> 00:00:01,750\n跨剪点", text)
        self.assertIn("00:00:01,750 --> 00:00:02,850\n第二段 B601", text)

    def test_speed_changes_length_and_subtitles(self):
        timeline = self.dir / "timeline.json"
        output, result = self.render(30, 30, 1.1, ("--timeline", timeline))
        self.assertEqual(result["frames"], 41 + 45)
        self.assertEqual(json.loads(timeline.read_text(encoding="utf-8"))[1]["start"], round(41 / 30, 6))

    def test_refuses_to_overwrite_and_bad_ranges(self):
        output, _ = self.render(30, 30)
        again = call(SCRIPTS / "rough_cut.py", "render", "--plan", self.plan("k301.json", 30), "--output", output)
        self.assertEqual(again.returncode, 1)
        self.assertIn("已经存在", again.stderr)
        raw = (self.dir / "src30.mp4").read_bytes()
        onto = call(SCRIPTS / "rough_cut.py", "render", "--plan", self.plan("k301.json", 30), "--output", self.dir / "src30.mp4", "--force")
        self.assertEqual(onto.returncode, 1)
        self.assertIn("同一个", onto.stderr)
        self.assertEqual((self.dir / "src30.mp4").read_bytes(), raw, "加了 --force 也不能盖掉原片")
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps({"sources": {"a": {"video": "src30.mp4"}}, "keep": [{"source": "a", "start": 1, "end": 99}]}), encoding="utf-8")
        done = call(SCRIPTS / "rough_cut.py", "render", "--plan", bad, "--output", self.dir / "bad.mp4")
        self.assertEqual(done.returncode, 1)
        self.assertIn("超过原片时长", done.stderr)
        self.assertFalse((self.dir / "bad.mp4").exists())

    def test_audio_reaches_target_and_keeps_length(self):
        source, _ = self.render(30, 30)
        output = self.dir / "audio.mp4"
        done = call(SCRIPTS / "finish_audio.py", "apply", source, "--output", output, "--denoise", "light", "--force")
        self.assertEqual(done.returncode, 0, done.stderr)
        after = json.loads(done.stdout)["after"]
        self.assertAlmostEqual(after["lufs"], -15, delta=0.6)
        self.assertEqual(_common.video_stream(_common.ffprobe(output))["nb_frames"], "90")

    def test_picture_only_fix_keeps_the_approved_audio(self):
        source, _ = self.render(30, 30)
        approved, fixed = self.dir / "approved.mp4", self.dir / "approved_v2.mp4"
        done = call(SCRIPTS / "finish_audio.py", "apply", source, "--output", approved, "--force")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(approved.with_suffix(".srt").read_text(encoding="utf-8"), source.with_suffix(".srt").read_text(encoding="utf-8"))
        done = call(SCRIPTS / "finish_audio.py", "reuse", source, "--audio-from", approved, "--output", fixed, "--force")
        self.assertEqual(done.returncode, 0, done.stderr)
        sound = lambda f: _common.run("ffmpeg", "-v", "error", "-i", f, "-map", "0:a", "-c", "copy", "-f", "md5", "-").stdout
        self.assertEqual(sound(approved), sound(fixed))
        longer, _ = self.render(30, 30, 1.1)
        done = call(SCRIPTS / "finish_audio.py", "reuse", longer, "--audio-from", approved, "--output", self.dir / "x.mp4")
        self.assertEqual(done.returncode, 1)
        self.assertIn("长度不一样", done.stderr)

    def test_denoise_level_follows_the_floor(self):
        """一秒有声一秒停顿，停顿处的底噪一响一轻，该选不一样的档。"""
        for name, noise, wanted in (("loud", 0.06, "strong"), ("soft", 0.001, "light")):
            source, output = self.dir / f"{name}.mp4", self.dir / f"{name}_out.mp4"
            _common.run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=s=108x192:r=30:d=8", "-f", "lavfi", "-i",
                        f"aevalsrc='0.3*sin(2*PI*330*t)*lt(mod(t,2),1)+{noise}*(2*random(0)-1)':s=48000:d=8",
                        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", source)
            done = call(SCRIPTS / "finish_audio.py", "apply", source, "--output", output)
            self.assertEqual(done.returncode, 0, done.stderr)
            after = json.loads(done.stdout)["after"]
            self.assertEqual(after["denoise"], wanted, after["denoise_why"])

    def test_too_long_is_reported(self):
        source, result = self.render(30, 30)
        self.assertIsNone(result["too_long"])
        _, result = self.render(30, 30, extra=("--max-seconds", "2"))
        self.assertIn("再剪掉 1 秒", result["too_long"])
        for limit, wanted in (("2", True), ("0", False), (None, False)):
            extra = () if limit is None else ("--max-seconds", limit)
            call(SCRIPTS / "check_video.py", source, "--out", self.dir / "long", *extra)
            problems = json.loads((self.dir / "long" / "技术检查.json").read_text(encoding="utf-8"))["problems"]
            self.assertEqual(any("全长" in p for p in problems), wanted, problems)
        self.assertIn("全长 2:54，超过 2:50，再剪掉 4 秒", _common.too_long(174, None, True))
        self.assertIsNone(_common.too_long(600, None, False), "横版补充讲解不限")

    def test_compose_layouts_overlay_and_insert(self):
        source, _ = self.render(30, 30)
        card = self.dir / "card.png"
        _common.run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red@0.0:s=1080x1920,format=rgba",
                    "-vf", "drawbox=x=108:y=250:w=864:h=500:color=white@1:t=fill:replace=1", "-frames:v", "1", "-update", "1", card)
        plan = self.dir / "compose.json"
        plan.write_text(json.dumps({
            "video": source.name, "srt": source.with_suffix(".srt").name,
            "layout": [{"from": 0, "mode": "frame"}, {"from": 0.8, "mode": "full", "zoom": 1.1}, {"from": 1.5, "mode": "card"}],
            "inserts": [{"file": "src25.mp4", "from": 2.4, "to": 2.9, "speed": 2, "label": "2 倍速"}],
            "overlays": [{"file": "card.png", "from": 1.6, "to": 2.4}]}, ensure_ascii=False), encoding="utf-8")
        output = self.dir / "composed.mp4"
        done = call(SCRIPTS / "compose.py", plan, "--output", output, "--preset", "ultrafast", "--force")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(_common.video_stream(_common.ffprobe(output))["nb_frames"], "90")
        self.assertTrue(output.with_suffix(".srt").is_file(), "字幕要跟着成片走")
        frames = call(SCRIPTS / "compose.py", plan, "--frame", "2", "--out", self.dir / "frames")
        self.assertEqual(frames.returncode, 0, frames.stderr)
        pixel = subprocess.run([_common.tool("ffmpeg"), "-v", "error", "-i", self.dir / "frames" / "单帧_2s.png", "-vf", "crop=1:1:540:500",
                                "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
        self.assertGreater(min(pixel), 235, "2 秒处应该是白色卡片")

    def test_technical_check_reports_problems(self):
        source, _ = self.render(30, 30)
        done = call(SCRIPTS / "check_video.py", source, "--out", self.dir / "check", "--srt", source.with_suffix(".srt"), "--every", "1")
        result = json.loads((self.dir / "check" / "技术检查.json").read_text(encoding="utf-8"))
        self.assertEqual(done.returncode, 1)  # 合成素材的响度不是 -15，应该被指出来
        self.assertTrue(any("响度" in p for p in result["problems"]))
        self.assertTrue(Path(result["contact_sheets"][0]).stat().st_size > 5000)

    def test_preview_builds_and_serves_without_touching_the_skill(self):
        source, _ = self.render(30, 30)
        covers = self.dir / "covers"
        covers.mkdir(exist_ok=True)
        for n in (1, 2):
            _common.run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=300x400", "-frames:v", "1", "-update", "1", covers / f"{n:02d}.png")
        (covers / "00_总览.png").write_bytes((covers / "01.png").read_bytes())
        empty = call(SCRIPTS / "mobile_preview" / "build_preview.py", "--video", source, "--title", "还没封面", "--covers", self.dir / "没有这个文件夹",
                     "--out", self.dir / "preview0", env={"ALLIN_CACHE_DIR": str(self.dir / "cache0")})
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertIn("还没有封面", empty.stderr)
        before = {p for p in SCRIPTS.rglob("*") if "__pycache__" not in p.parts}
        cache = self.dir / "cache"
        done = call(SCRIPTS / "mobile_preview" / "build_preview.py", "--video", source, "--title", "测试标题", "--covers", covers,
                    "--srt", source.with_suffix(".srt"), "--out", self.dir / "preview", "--start", env={"ALLIN_CACHE_DIR": str(cache)})
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        state = json.loads((cache / "mobile-preview" / "server.json").read_text(encoding="utf-8"))
        try:
            page = urllib.request.urlopen(result["url"], timeout=5).read().decode("utf-8")
            self.assertIn("测试标题", page)
            self.assertIn("cover_02.png", page)
            self.assertNotIn("cover_03.png", page, "总览不该当成候选封面")
            video = re.search(r'"video": ?"(video_[a-f0-9]{12}\.mp4)"', page)[1]
            request = urllib.request.Request(result["url"] + video, headers={"Range": "bytes=0-99"})
            self.assertEqual(len(urllib.request.urlopen(request, timeout=5).read()), 100)
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(result["url"] + "../../registry.json", timeout=5)
            stopped = call(SCRIPTS / "mobile_preview" / "launch_preview.py", "--stop", env={"ALLIN_CACHE_DIR": str(cache)})
            self.assertIn("已经关掉", stopped.stdout)
        finally:
            try:
                os.kill(state["pid"], 9)
            except OSError:
                pass
        self.assertEqual(before, {p for p in SCRIPTS.rglob("*") if "__pycache__" not in p.parts}, "运行状态写进了 skill 目录")


@unittest.skipUnless(HAS_FFMPEG and HAS_PLAYWRIGHT, "没有 FFmpeg 或 Playwright")
class Cards(unittest.TestCase):
    def test_examples_render_transparent_and_stay_in_safe_area(self):
        with tempfile.TemporaryDirectory() as folder:
            cards = sorted((ROOT / "examples" / "cards").glob("*.html"))
            done = call(SCRIPTS / "render_overlay.py", *cards, "--sheet", Path(folder) / "sheet.png")
            self.assertEqual(done.returncode, 0, done.stderr)
            for row in json.loads(done.stdout)[:-1]:
                self.assertEqual(row["warnings"], [], row)
            movie = Path(folder) / "card.mov"
            done = call(SCRIPTS / "render_overlay.py", cards[0], "--output", movie, "--duration", "0.5")
            self.assertEqual(done.returncode, 0, done.stderr)
            stream = _common.video_stream(_common.ffprobe(movie))
            self.assertIn("yuva", stream["pix_fmt"])
            corner = subprocess.run([_common.tool("ffmpeg"), "-v", "error", "-i", movie, "-vf", "format=rgba,crop=1:1:5:5", "-frames:v", "1",
                                     "-f", "rawvideo", "-"], capture_output=True).stdout
            self.assertEqual(corner[3], 0, "卡片外面应该是透明的")


def gray(file, crop, size="1:1"):
    """每一帧某个区域的平均亮度。"""
    raw = subprocess.run([_common.tool("ffmpeg"), "-v", "error", "-i", str(file), "-vf", f"crop={crop},scale={size}:flags=area,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    return list(raw)


@unittest.skipUnless(HAS_FFMPEG, "没有 FFmpeg")
class RealFootage(unittest.TestCase):
    """真素材上出过的错，每个留一条。"""

    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="allin-real-")
        cls.dir = Path(cls.temporary.name)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def clip(self, name, picture, sound, seconds, *extra):
        file = self.dir / name
        _common.run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"{picture}:d={seconds}", "-f", "lavfi", "-i", f"{sound}:d={seconds}",
                    *extra, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", file)
        return file

    def write(self, name, data):
        (self.dir / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return self.dir / name

    def rough(self, plan, output, *extra, fails=None):
        done = call(SCRIPTS / "rough_cut.py", "render", "--plan", plan, "--output", self.dir / output, "--preset", "ultrafast", "--force", *extra)
        if fails:
            self.assertEqual(done.returncode, 1)
            self.assertIn(fails, done.stderr)
            return None
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_screen_recording_that_stops_updating_keeps_sync(self):
        """画面停住的时候下刀：闪光和哔声要还在同一刻。"""
        self.clip("stall.mp4", "color=black:s=540x960:r=30", "aevalsrc='if(between(t,5,5.2),0.8*sin(2*PI*1000*t),0)':s=48000", 8,
                  "-vf", "drawbox=c=white:t=fill:enable='between(t,5,5.2)',select='not(between(t,3,4.5))'", "-fps_mode", "vfr")
        self.rough(self.write("k1.json", {"sources": {"a": {"video": "stall.mp4"}}, "keep": [{"source": "a", "start": 3.7, "end": 7}]}), "stall_cut.mp4")
        picture = next(i for i, v in enumerate(gray(self.dir / "stall_cut.mp4", "400:400:300:700")) if v > 120) / 30
        levels = _audio.envelope(self.dir / "stall_cut.mp4")
        sound = next(i for i, v in enumerate(levels) if v > -20) * _audio.STEP
        self.assertAlmostEqual(picture, 1.3, delta=0.05)
        self.assertAlmostEqual(sound, 1.3, delta=0.05)

    def test_layout_changes_on_the_cut_frame_and_zoom_works_in_the_frame(self):
        self.clip("a.mp4", "color=red:s=1080x1920:r=30", "sine=300:r=48000", 3)
        self.clip("b.mp4", "color=white:s=1080x1920:r=30", "sine=300:r=48000", 3)
        self.rough(self.write("k2.json", {"sources": {"a": {"video": "a.mp4"}, "b": {"video": "b.mp4"}},
                                          "keep": [{"source": "a", "start": 0, "end": 41 / 30}, {"source": "b", "start": 0, "end": 1}]}),
                   "two.mp4", "--timeline", self.dir / "tl.json")
        second = json.loads((self.dir / "tl.json").read_text(encoding="utf-8"))[1]["start"]
        for name, transition in (("hard", 0), ("soft", 0.3)):
            plan = self.write(f"{name}.json", {"video": "two.mp4", "transition": transition, "layout": [{"from": 0, "mode": "frame"}, {"from": second, "mode": "full"}]})
            done = call(SCRIPTS / "compose.py", plan, "--output", self.dir / f"{name}.mp4", "--preset", "ultrafast", "--force")
            self.assertEqual(done.returncode, 0, done.stderr)
            side = gray(self.dir / f"{name}.mp4", "30:200:10:900")  # 竖框外面那一条
            self.assertEqual(len(side), 71)
            self.assertLess(side[40], 80)
            if transition == 0:
                self.assertGreater(side[41], 235, "换版面要和剪点同一帧")
            else:
                self.assertLess(side[41], 200, "缩放过渡：第一帧人还没占满")
                self.assertGreater(side[52], 235, "过渡完要占满")
        self.clip("half.mp4", "color=black:s=1080x1920:r=30", "sine=300:r=48000", 1, "-vf", "drawbox=x=0:y=0:w=100:h=1920:c=white:t=fill")
        wide = {}
        for zoom in (1, 1.3):
            plan = self.write("zoom.json", {"video": "half.mp4", "layout": [{"from": 0, "mode": "frame", "zoom": zoom}]})
            done = call(SCRIPTS / "compose.py", plan, "--frame", "0.5", "--out", self.dir / f"z{zoom}")
            self.assertEqual(done.returncode, 0, done.stderr)
            wide[zoom] = gray(self.dir / f"z{zoom}" / "单帧_0.5s.png", "60:200:135:900")[0]
        self.assertGreater(wide[1], 200)
        self.assertLess(wide[1.3], 60, "竖框里的推近要起作用")

    def test_inserts_are_cropped_and_stay_in_the_safe_area(self):
        self.clip("base.mp4", "color=black:s=1080x1920:r=30", "sine=300:r=48000", 4)
        self.clip("wide.mp4", "color=white:s=1280x720:r=30", "sine=300:r=48000", 2)
        self.clip("tall.mp4", "color=white:s=1080x1920:r=30", "sine=300:r=48000", 2)
        for insert, rows in (({"file": "wide.mp4"}, {540: True, 1330: True}), ({"file": "wide.mp4", "fit": "full"}, {540: False, 1330: False}),
                             ({"file": "tall.mp4"}, {230: True, 1640: True, 1690: False})):
            plan = self.write("i.json", {"video": "base.mp4", "inserts": [{**insert, "from": 1, "to": 2}]})
            done = call(SCRIPTS / "compose.py", plan, "--frame", "1.5", "--out", self.dir / "ins")
            self.assertEqual(done.returncode, 0, done.stderr)
            for y, inside in rows.items():
                value = gray(self.dir / "ins" / "单帧_1.5s.png", f"40:4:520:{y}")[0]
                self.assertEqual(value > 245, inside, f"{insert} y={y} 亮度 {value}")
        plan = self.write("i.json", {"video": "base.mp4", "inserts": [{"file": "wide.mp4", "from": 1, "to": 2, "start": 9}]})
        done = call(SCRIPTS / "compose.py", plan, "--output", self.dir / "x.mp4")
        self.assertEqual(done.returncode, 1)
        self.assertIn("只有 2.0 秒", done.stderr)
        plan = self.write("i.json", {"video": "base.mp4", "inserts": [{"file": "wide.mp4", "from": 0, "to": 3.5}]})
        done = call(SCRIPTS / "compose.py", plan, "--frame", "1", "--out", self.dir / "ins")
        self.assertIn("停在最后一帧", done.stdout)

    def test_main_talk_and_pickup_are_levelled(self):
        noise = "anoisesrc=c=pink:r=48000:a=0.2"
        self.clip("loud.mp4", "color=gray:s=540x960:r=30", noise, 12)
        self.clip("soft.mp4", "color=gray:s=540x960:r=30", noise, 8, "-af", "volume=-12dB")
        for name in ("loud", "soft"):
            (self.dir / f"{name}.srt").write_text("1\n00:00:00,000 --> 00:00:06,000\n说话\n", encoding="utf-8")
        sources = {"a": {"video": "loud.mp4", "srt": "loud.srt"}, "b": {"video": "soft.mp4", "srt": "soft.srt"}}
        keep = [{"source": "a", "start": 0, "end": 12}, {"source": "b", "start": 0, "end": 8}]
        result = self.rough(self.write("k3.json", {"sources": sources, "keep": keep}), "level.mp4")
        self.assertAlmostEqual(next(r["gain_db"] for r in result["levels"] if r["source"] == "b"), 12, delta=1)
        sources["b"]["gain_db"] = 0  # 关掉拉平，自检要能看出来
        self.rough(self.write("k3.json", {"sources": sources, "keep": keep}), "uneven.mp4")
        for name, expected in (("level", False), ("uneven", True)):
            call(SCRIPTS / "check_video.py", self.dir / f"{name}.mp4", "--out", self.dir / name)
            problems = json.loads((self.dir / name / "技术检查.json").read_text(encoding="utf-8"))["problems"]
            self.assertEqual(any("没拉平" in p for p in problems), expected, problems)

    def test_mono_recording_with_dead_silence_does_not_hang(self):
        self.clip("mono.mp4", "color=gray:s=320x568:r=10", "aevalsrc='0.3*sin(2*PI*300*t)*between(t,1,2)':s=48000", 4)
        done = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "finish_audio.py"), "apply", str(self.dir / "mono.mp4"),
                               "--output", str(self.dir / "mono_out.mp4"), "--denoise", "none"], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(_common.audio_stream(_common.ffprobe(self.dir / "mono_out.mp4"))["channels"], 2)

    def test_pauses_are_found_on_the_street(self):
        """底噪 −36 dB 的街上，固定门槛一个停顿都找不到。"""
        self.clip("street.mp4", "color=gray:s=320x568:r=10",
                  "aevalsrc='(0.25*sin(2*PI*300*t)*(0.6+0.4*sin(2*PI*4*t)))*not(between(t,3,4)+between(t,7,7.7))+0.025*(random(0)-0.5)*2':s=48000", 12)
        done = call(SCRIPTS / "rough_cut.py", "inspect", self.dir / "street.mp4")
        self.assertEqual(done.returncode, 0, done.stderr)
        found = json.loads(done.stdout)[0]
        self.assertGreater(found["floor_db"], -45)
        self.assertEqual([(round(r["start"]), round(r["end"], 0)) for r in found["pauses"]], [(3, 4), (7, 8)], found)

    def test_draft_words_and_when(self):
        self.clip("talk.mp4", "color=gray:s=540x960:r=30",
                  "aevalsrc='0.3*sin(2*PI*300*t)*(between(t,1,2)+between(t,3,3.4)+between(t,4.5,6))':s=48000", 8)
        words = [[0.7, 1.4, "结果"], [1.4, 2.8, "成功率"], [2.9, 3.6, "就是"], [4.4, 5.2, "结果成功率"], [5.2, 6.4, "没增"]]  # 转写把停顿算进字里
        self.write("talk.转写.json", [{"start": 0.7, "end": 6.4, "text": "", "words": words}])
        (self.dir / "talk.srt").write_text("1\n00:00:00,700 --> 00:00:02,800\n结果成功率\n\n2\n00:00:02,900 --> 00:00:06,400\n就是结果成功率没增\n", encoding="utf-8")
        done = call(SCRIPTS / "rough_cut.py", "draft", self.dir / "talk.mp4", "--srt", self.dir / "talk.srt", "--out", self.dir / "draft.json", "--force")
        self.assertEqual(done.returncode, 0, done.stderr)
        rows = json.loads((self.dir / "draft.json").read_text(encoding="utf-8"))["keep"]
        self.assertEqual([r["text"] for r in rows], ["结果成功率", "就是", "结果成功率没增"])
        self.assertAlmostEqual(rows[0]["start"], 0.92, delta=0.1)
        self.assertAlmostEqual(rows[0]["end"], 2.16, delta=0.1)
        self.assertIn("口头禅", rows[1]["check"])
        plan = self.write("k4.json", {"sources": {"t": {"video": "talk.mp4", "srt": "talk.srt"}}, "hold_end": 0.5,
                                      "keep": [{"source": "t", "start": 4.4, "end": 6.2}]})
        result = self.rough(plan, "talk_cut.mp4")
        self.assertEqual(result["frames"], 54 + 15, "片尾定格 0.5 秒")
        cues = _subtitles.read_srt(self.dir / "talk_cut.srt")
        self.assertEqual([c[2] for c in cues], ["结果成功率没增"], "剪掉的「就是」不该留在字幕里")
        self.assertEqual(result["subtitles_cut"][0]["now"], "结果成功率没增")
        found = call(SCRIPTS / "rough_cut.py", "when", self.dir / "talk_cut.逐字.json", "没增", "--from", "0.3")
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn("出现后", found.stdout)

    def test_overview_keeps_every_card_when_one_is_opaque(self):
        import render_overlay
        images = []
        for color in ("red@0.9", "red@0.9", "blue", "red@0.9"):
            pix = "rgb24" if color == "blue" else "rgba"
            _common.run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=270x480,format={pix}", "-frames:v", "1", "-update", "1", self.dir / "one.png")
            images.append((self.dir / "one.png").read_bytes())
        render_overlay.sheet(images, self.dir / "sheet.png", 270, 480)
        for i in range(4):
            self.assertLess(gray(self.dir / "sheet.png", f"40:40:{150 + i * 330}:200")[0], 110, f"第 {i + 1} 张丢了")
            raw = subprocess.run([_common.tool("ffmpeg"), "-v", "error", "-i", str(self.dir / "sheet.png"), "-vf", f"crop=40:40:{150 + i * 330}:200,scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                 capture_output=True).stdout
            self.assertGreater(max(raw[0], raw[2]) - raw[1], 100, f"第 {i + 1} 张丢了")

    def test_overlapping_segments_are_refused(self):
        self.clip("a2.mp4", "color=red:s=540x960:r=30", "sine=300:r=48000", 3)
        keep = [{"source": "a", "start": 0, "end": 1.2}, {"source": "a", "start": 1.0, "end": 1.9}]
        self.rough(self.write("k5.json", {"sources": {"a": {"video": "a2.mp4"}}, "keep": keep}), "o.mp4", fails="重叠")
        keep[1]["repeat"] = True
        self.rough(self.write("k5.json", {"sources": {"a": {"video": "a2.mp4"}}, "keep": keep}), "o.mp4")

    def test_hdr_becomes_ordinary_colour(self):
        if not _common.has_filter("zscale"):
            self.skipTest("这个 FFmpeg 没有 zscale")
        file = self.dir / "hdr.mov"
        tags = "setparams=range=tv:colorspace=bt2020nc:color_primaries=bt2020:color_trc=arib-std-b67"
        made = subprocess.run([_common.tool("ffmpeg"), "-y", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=540x960:r=30:d=1", "-vf", f"format=yuv420p10le,{tags}",
                               "-c:v", "libx265", "-x265-params", "log-level=none:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc", "-tag:v", "hvc1", str(file)],
                              capture_output=True, text=True)
        if made.returncode:
            self.skipTest("编不出 HDR 样本")
        self.rough(self.write("k6.json", {"sources": {"a": {"video": "hdr.mov"}}, "keep": [{"source": "a", "start": 0, "end": 1}]}), "hdr_cut.mp4")
        stream = _common.video_stream(_common.ffprobe(self.dir / "hdr_cut.mp4"))
        self.assertEqual((stream["color_transfer"], stream["color_space"], stream["pix_fmt"]), ("bt709", "bt709", "yuv420p"))
        self.assertTrue(60 < gray(self.dir / "hdr_cut.mp4", "200:200:400:800")[10] < 200)


@unittest.skipUnless(HAS_FFMPEG, "没有 FFmpeg")
class Library(unittest.TestCase):
    """定稿入库：下一期能从库里挑到上一期的卡。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="allin-library-")
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        (self.project / "series.yaml").write_text("series_name: x\n", encoding="utf-8")

    def episode(self, name, cards, seconds=6):
        folder = self.project / name
        (folder / "卡片").mkdir(parents=True)
        (folder / "output").mkdir()
        _common.run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=gray:s=108x192:r=10:d={seconds}", folder / "output/成片.mp4")
        (folder / "output/成片.srt").write_text("1\n00:00:00,200 --> 00:00:02,000\n训了两天白干了\n\n2\n00:00:02,200 --> 00:00:05,000\n后来改成竖着夹\n", encoding="utf-8")
        (folder / "卡片/card.css").write_text("@font-face { src: url('字体.ttf') } .card { color: red }", encoding="utf-8")
        (folder / "卡片/字体.ttf").write_bytes(b"font")
        (folder / "卡片/没用到.png").write_bytes(b"x")
        for stem, title, text in cards:
            (folder / f"卡片/{stem}.html").write_text(f'<!doctype html><title>{title}</title><link rel="stylesheet" href="card.css"><div class="card">{text}</div>', encoding="utf-8")
        overlays = [{"file": f"卡片/{stem}.mov", "from": i, "to": i + 1} for i, (stem, *_) in enumerate(cards)]
        (folder / "合成.json").write_text(json.dumps({"video": "粗剪.mp4", "layout": [{"from": 0, "mode": "frame"}, {"from": 2.1, "mode": "card"}],
                                                    "inserts": [{"file": "素材/实验.mp4", "from": 5, "to": 6, "label": "8 倍速"}], "overlays": overlays}, ensure_ascii=False), encoding="utf-8")
        return folder

    def run_library(self, *args):
        done = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "library.py"), *map(str, args)], capture_output=True, text=True, encoding="utf-8", cwd=self.project)
        return done

    def test_final_cards_are_collected_and_types_get_proven(self):
        first = self.episode("第一期", [("01", "大字贴纸｜钩子", "白干了"), ("02", "大字贴纸｜钩子", "重新来"), ("03", "双柱卡｜两个数比大小", "<b>4</b><i>13</i>")])
        (first / "卡片/草稿.html").write_text("<title>日历卡｜日期</title>", encoding="utf-8")  # 没用进成片的
        done = self.run_library("add", first, "--film", "output/成片.mp4", "--topic", "实验踩坑", "--lesson", "先看腕部相机")
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout)
        self.assertEqual((report["cards"], report["same_look_merged"], report["first_time"], report["unknown_names"]), (2, 1, ["双柱卡", "大字贴纸"], []))
        shelf = self.project / "素材库"
        self.assertEqual(sorted(f.name for f in (shelf / "卡片/第一期").iterdir()), ["01.html", "03.html", "card.css", "字体.ttf"])
        case = (shelf / "案例/第一期.md").read_text(encoding="utf-8")
        for word in ("实验踩坑", "训了两天白干了", "真人竖框", "插画面 实验，8 倍速", "双柱卡", "先看腕部相机"):
            self.assertIn(word, case)

        second = self.episode("第二期", [("a", "双柱卡｜两个数比大小", "<b>1</b><i>2</i>")])
        report = json.loads(self.run_library("add", second, "--film", "output/成片.mp4").stdout)
        self.assertEqual(report["newly_proven"], ["双柱卡"])
        third = self.episode("第三期", [("a", "双柱卡｜两个数比大小", "<b>1</b><i>2</i>"), ("b", "柱状图｜两个数比大小", "x")])
        report = json.loads(self.run_library("add", third, "--film", "output/成片.mp4").stdout)
        self.assertEqual((report["newly_proven"], report["unknown_names"]), ([], ["柱状图"]))  # 只报这次新变的；换了叫法要提醒
        shown = self.run_library("list").stdout
        self.assertIn("[已验证] 双柱卡", shown)
        self.assertIn("[试用] 大字贴纸", shown)
        self.assertIn("[示例] 计数格卡", shown)
        self.assertNotIn("[示例] 双柱卡", shown)
        self.assertEqual(self.run_library("like", "大字贴纸", "--why", "这个好").returncode, 0)
        self.assertIn("[已验证] 大字贴纸", self.run_library("list").stdout)
        with tempfile.TemporaryDirectory() as elsewhere:  # 不在项目里跑，说清楚没找到项目，不说库是空的
            lost = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "library.py"), "list"], capture_output=True, text=True, encoding="utf-8", cwd=elsewhere)
        self.assertIn("没找到项目", lost.stdout)

    def test_refinalising_replaces_and_keeps_what_the_user_said(self):
        episode = self.episode("第一期", [("01", "日历卡｜日期", "考试"), ("02", "曲线卡｜训练", "x")])
        self.run_library("add", episode, "--film", "output/成片.mp4", "--lesson", "一")
        self.assertEqual(self.run_library("reject", "第一期/01", "--why", "太花").returncode, 0)
        self.assertEqual(self.run_library("note", "第一期", "72 小时：0:02 掉人").returncode, 0)
        shown = self.run_library("list", "--type", "日").stdout
        self.assertIn("[不要再用] 日历卡", shown)
        self.assertNotIn("[试用] 日历卡", shown)
        (episode / "卡片/02.html").unlink()
        done = self.run_library("add", episode, "--film", "output/成片.mp4", "--lesson", "二")
        self.assertEqual(json.loads(done.stdout)["not_collected"], ["02"])
        self.assertFalse((self.project / "素材库/卡片/第一期/02.html").exists())
        self.assertIn("太花", (self.project / "素材库/目录.md").read_text(encoding="utf-8"))
        case = (self.project / "素材库/案例/第一期.md").read_text(encoding="utf-8")
        self.assertNotIn("- 一", case)  # 重新定稿，学到的整组换新
        for word in ("- 二", "0:02 掉人"):
            self.assertIn(word, case)
        (episode / "卡片/01.html").write_text("<title>日历卡｜日期</title><p>简单多了</p>", encoding="utf-8")
        self.run_library("add", episode, "--film", "output/成片.mp4")
        self.assertIn("[试用] 日历卡", self.run_library("list").stdout)  # 卡改过了，以前的否决不算

    def test_cards_without_a_type_are_refused(self):
        episode = self.episode("第一期", [("01", "", "x")])
        done = self.run_library("add", episode, "--film", "output/成片.mp4")
        self.assertEqual(done.returncode, 1)
        self.assertIn("01.html", done.stderr)
        self.assertFalse((self.project / "素材库").exists())

    def test_old_episodes_and_other_editors(self):
        episode = self.episode("老片", [("01", "", "x")])
        plan = json.loads((episode / "合成.json").read_text(encoding="utf-8"))
        plan["overlays"] = [{"file": "c_loss", "type": "曲线卡", "from": 3, "to": 5}]
        (episode / "合成.json").write_text(json.dumps(plan), encoding="utf-8")
        done = self.run_library("add", episode, "--film", "output/成片.mp4", "--case-only")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("曲线卡", (self.project / "素材库/案例/老片.md").read_text(encoding="utf-8"))
        edited = self.episode("剪映剪的", [("01", "曲线卡｜训练", "x")])
        (edited / "合成.json").unlink()
        self.assertEqual(self.run_library("add", edited, "--film", "output/成片.mp4").returncode, 1)
        done = self.run_library("add", edited, "--film", "output/成片.mp4", "--cards", "卡片/01.html")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["newly_proven"], ["曲线卡"])

    def test_samples_say_what_they_are_for(self):
        import library
        names = [library.kind(f) for f in library.SAMPLES.glob("*.html")]
        self.assertTrue(all(name and use for name, use in names), names)
        self.assertEqual(sorted(name for name, _ in names), sorted(f.stem for f in library.SAMPLES.glob("*.html")))


class Subtitles(unittest.TestCase):
    def test_numbers_and_versions_stay_whole(self):
        import transcribe
        for tokens in (["成功率", "大概", "有", "π", "0", ".", "5", "它", "在", "真机", "上", "掉", "到", "28.", "5%", "左右"],
                       ["到", "最后", "那个", "模型", "已经", "降", "成", "0", ".105", "了", "然后", "往后", "再", "训"]):
            words = [[i * 0.2, i * 0.2 + 0.2, token] for i, token in enumerate(tokens)]
            for limit in (8, 10, 12, 17):
                lines = [c[2] for c in transcribe.build_cues([{"start": 0, "end": 9, "text": "", "words": words}], {}, limit, 0.45)]
                whole = "".join(tokens)
                self.assertEqual("".join(lines), whole)
                for number in re.findall(r"π?\d+\.\d+%?", whole):
                    self.assertTrue(any(number in line for line in lines), (limit, lines))
        self.assertEqual(_text.plain("降到 0.03，对吧。"), "降到0.03对吧")
        self.assertNotEqual(_text.plain("π0.5"), _text.plain("π05"))

    def test_lines_break_at_pauses_and_not_inside_words(self):
        import transcribe
        said = lambda start, text, step=0.2: [[round(start + i * step, 2), round(start + (i + 1) * step, 2), c] for i, c in enumerate(text)]
        lines = lambda words: [c[2] for c in transcribe.build_cues([{"start": 0, "end": 99, "text": "", "words": words}], {}, 17, 0.45)]
        self.assertEqual(lines([*said(0, "主播训了两轮，"), *said(2, "成功率没增反而还掉了，"), *said(5, "它又训成监督学习了")]),
                         ["主播训了两轮", "成功率没增反而还掉了", "它又训成监督学习了"])
        self.assertEqual(lines([*said(0, "我直接把最后一个"), *said(2.5, "优势是好的改成答案是十六度")]), ["我直接把最后一个", "优势是好的改成答案是十六度"])
        self.assertEqual(lines([*said(0, "误差已经降成"), [1.2, 1.4, "0."], [2.28, 2.6, "105"], [2.6, 2.8, "了"]]), ["误差已经降成0.105了"])
        self.assertEqual(lines([*said(0, "呃，此外我还发现一个问题")]), ["此外我还发现一个问题"])

    def test_scraps_left_by_the_cut_are_joined(self):
        from types import SimpleNamespace as Row
        words = [[0.0, 0.5, "第二个实验，"], [1.2, 2.2, "做了更狠的。"], [4.0, 4.3, "模型"], [5.0, 5.4, "分不清"], [6.0, 6.4, "positive"], [6.5, 7.5, "negative的区别"]]
        cues = [(0.0, 0.5, "第二个实验"), (1.2, 2.2, "做了更狠的"), (4.0, 4.3, "模型"), (5.0, 5.4, "分不清"), (6.0, 6.4, "positive"), (6.5, 7.5, "negative的区别")]
        keep = [(0, 0.6), (1.1, 2.3), (3.9, 4.4), (4.9, 5.5), (5.9, 7.6)]
        clips = [Row(source="a", start=a, end=b, speed=1, frames=round((b - a) * 30)) for a, b in keep]
        shown, _ = _subtitles.map_cues(clips, 30, lambda s: cues, lambda s: words)
        self.assertEqual([c[2] for c in shown], ["第二个实验，做了更狠的", "模型分不清positive", "negative的区别"])

    def test_a_lone_word_that_was_cut_does_not_come_back(self):
        from types import SimpleNamespace as Row
        words = [[0.0, 0.2, "我，"], [0.4, 0.6, "我"], [0.6, 0.8, "给"], [0.8, 1.0, "它"], [1.0, 1.4, "早停"]]
        shown, _ = _subtitles.map_cues([Row(source="a", start=0.35, end=1.45, speed=1, frames=33)], 30, lambda s: [(0.0, 1.4, "我，我给它早停")], lambda s: words)
        self.assertEqual(shown[0][2], "我给它早停")

    def test_new_terms_are_applied_without_transcribing_again(self):
        with tempfile.TemporaryDirectory() as folder:
            srt, terms = Path(folder) / "a.srt", Path(folder) / "t.json"
            srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n价值模型过你河了\n", encoding="utf-8")
            terms.write_text('{"过你河": "过拟合"}', encoding="utf-8")
            done = call(SCRIPTS / "transcribe.py", "fix", srt, "--terms", terms)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("价值模型过拟合了", srt.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(done.stdout)["changed"][0]["was"], "价值模型过你河了")

    def test_looping_transcription_is_cut(self):
        import transcribe
        said = [[25.3, 25.6, "然后"], [25.6, 26.9, "打分"], [26.9, 29.6, "转换成标签,"]]
        stuck = [[29.6, 29.64, "然后"]] + [[29.64, 29.64, w] for w in ("转", "换", "成", "标", "签,") * 5]
        segment = transcribe.drop_loops({"text": "很长", "words": [*said, *stuck, [29.7, 30.2, "然后"], [30.2, 30.24, "输"], [30.24, 30.7, "入"]]})
        self.assertEqual(segment["text"], "然后打分转换成标签,然后输入")

    def test_two_numbers_said_apart_are_not_glued(self):
        import transcribe
        merged = transcribe.merge_words([[0, 0.4, "2300"], [0.9, 1.3, "4000"], [1.3, 1.5, "步"]])
        self.assertEqual([w[2] for w in merged], ["2300", "4000", "步"])

    def test_only_words_that_are_kept_stay_in_the_subtitle(self):
        from types import SimpleNamespace as Row
        words = [[0.0, 0.3, "学习"], [0.3, 0.6, "笔记"], [1.0, 1.3, "读"], [1.3, 1.6, "论文"], [1.6, 2.0, "的笔记"], [2.4, 2.8, "越来越"], [2.8, 3.2, "听不清"]]
        cues = [(0.0, 2.0, "学习笔记，读论文的笔记"), (2.4, 3.2, "越来越听不清")]
        clips = [Row(source="a", start=0.95, end=2.44, speed=1, frames=45)]
        shown, touched = _subtitles.map_cues(clips, 30, lambda s: cues, lambda s: words)
        self.assertEqual([c[2] for c in shown], ["读论文的笔记"])  # 前半句剪掉了；下一条只碰到 0.04 秒，不该闪一下
        self.assertEqual(len(touched), 1)
        clips = [Row(source="a", start=0.0, end=0.62, speed=1, frames=19), Row(source="a", start=1.2, end=2.1, speed=1, frames=27)]
        shown, _ = _subtitles.map_cues(clips, 30, lambda s: cues, lambda s: words)
        self.assertEqual(len(shown), 1, "同一句中间剪掉一点，还是一条")

    def test_check_points_out_flashes_and_split_numbers(self):
        self.assertEqual(_subtitles.short_issues([(0, 3, "这一句有二十多个字但是合成的时候会自动折成两行")], 17, 10), [])
        issues = _subtitles.short_issues([(0, 0.05, "一闪"), (1, 1.5, "已经降成0"), (1.5, 2.5, "105了"), (3, 3.5, "这一条里混进了很多剪掉的话根本看不过来")], 17, 10)
        text = "\n".join(issues)
        for word in ("一闪就没", "拆成了两条", "来不及看"):
            self.assertIn(word, text)

    def test_long_lines_break_without_splitting_words(self):
        import transcribe
        words, t = [], 0.0
        for token in ["然后", "我们", "用", " RECAP", " 重新", "训练", "了", "策略", "，", "但是", "成功率", "还是", "没有", "上去"]:
            words.append([t, t + 0.2, token])
            t += 0.2
        cues = transcribe.build_cues([{"start": 0, "end": t, "text": "", "words": words}], {}, 17, 0.45)
        self.assertEqual("".join(c[2] for c in cues).replace(" ", ""), "然后我们用RECAP重新训练了策略但是成功率还是没有上去")
        self.assertTrue(all(_text.length(c[2]) <= 17 for c in cues), cues)
        self.assertTrue(cues[1][2].startswith("但是"), cues)
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(cues, cues[1:])))


class Terms(unittest.TestCase):
    def test_half_width_punctuation_next_to_chinese(self):
        import transcribe
        self.assertEqual(transcribe.tidy("撞桌子了,我查了 , 没查到﹐loss 是 0.5, ok"), "撞桌子了，我查了，没查到，loss 是 0.5, ok")
        folded = _text.wrap("机械臂今天又撞桌子了,我查了一下午日志", 17)
        self.assertEqual(len(folded), 2)
        self.assertFalse(folded[1].startswith(","))

    def test_both_term_formats(self):
        import transcribe
        with tempfile.TemporaryDirectory() as folder:
            text, data = Path(folder) / "a.txt", Path(folder) / "a.json"
            text.write_text("# 说明\nRL Token\n巨身 => 具身\n", encoding="utf-8")
            data.write_text('{"巨身": "具身"}', encoding="utf-8")
            self.assertEqual(transcribe.load_terms(text), {"巨身": "具身"})
            self.assertEqual(transcribe.load_terms(data), {"巨身": "具身"})


class Review(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.dir = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def lock(self, command, path):
        return call(REVIEW / "prediction_lock.py", command, path)

    def test_lock_detects_edits_and_ignores_code_blocks(self):
        path = self.dir / "Day1.md"
        path.write_text("# Day1\n\n说明：标题要写 ## 预测 v1\n\n```text\n## 预测 v1\n示例\n```\n\n## 预测 v1\n\n押 3 成\n\n## 复盘\n\n（待填）\n", encoding="utf-8")
        self.assertEqual(self.lock("verify", path).returncode, 3)
        self.assertIn("锁住 1 段", self.lock("lock", path).stdout)
        path.write_text(path.read_text(encoding="utf-8").replace("（待填）", "实绩"), encoding="utf-8")
        self.assertEqual(self.lock("verify", path).returncode, 0)
        original = path.read_text(encoding="utf-8")
        path.write_text(original.replace("## 复盘", "## 预测 v2\n\n押 5 成\n\n## 复盘"), encoding="utf-8")
        self.assertIn("锁住 1 段", self.lock("lock", path).stdout)
        path.write_text(path.read_text(encoding="utf-8").replace("押 3 成", "押 9 成"), encoding="utf-8")
        self.assertEqual(self.lock("verify", path).returncode, 1)
        self.assertEqual(self.lock("lock", path).returncode, 1)

    def test_old_locks_still_verify(self):
        import hashlib
        path = self.dir / "old.md"
        path.write_text("## 预测（草稿说明）\n\na\n\n## 预测\n\nb\n\n## 复盘\n", encoding="utf-8")
        digest = lambda s: hashlib.sha256(s.encode()).hexdigest()
        (self.dir / ".prediction-locks.json").write_text(json.dumps({"old.md": {"sections": [
            {"heading": "## 预测（草稿说明）", "sha256": digest("## 预测（草稿说明）\n\na\n")},
            {"heading": "## 预测", "sha256": digest("## 预测\n\nb\n")}]}}), encoding="utf-8")
        self.assertEqual(self.lock("verify", path).returncode, 0)

    def receipt(self, episode, plays, published, **changes):
        item = {"schema_version": 1, "episode": episode, "platform": "douyin", "window_hours": 72, "published_at": published + "T18:00:00+08:00",
                "captured_at": "2026-02-20T18:30:00+08:00", "statistics_as_of": None,
                "metrics": {"plays": plays, "likes": plays // 50, "comments": None}, **changes}
        path = self.dir / f"{episode}.json"
        path.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        return path

    def test_receipts_validate_and_compare_only_like_with_like(self):
        self.receipt("Day1", 1000, "2026-02-01")
        self.receipt("Day2", 3000, "2026-02-05")
        self.receipt("Day3", 99999, "2026-02-06", platform="bilibili")
        now = self.receipt("Day4", 4000, "2026-02-10")
        done = call(REVIEW / "receipt.py", "report", now, "--history", self.dir)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("| 播放 | 4,000 | 2,000.0 |", done.stdout)
        self.assertIn("| 赞播比 | 2.0% | 2.0% |", done.stdout)
        self.assertIn("不到 5 期", done.stdout)
        for change, message in (({"captured_at": "2026-01-01T00:00:00+08:00"}, "早于"), ({"published_at": "2026-02-01T18:00:00"}, "时区"),
                                ({"metrics": {"completion_pct": 130}}, "百分点"), ({"metrics": {"whatever": 1}}, "不认识")):
            with self.subTest(message=message):
                done = call(REVIEW / "receipt.py", "check", self.receipt("Bad", 10, "2026-02-01", **change))
                self.assertEqual(done.returncode, 1)
                self.assertIn(message, done.stdout)

    def test_due_list(self):
        posts = self.dir / "posts" / "发布记录.json"
        posts.parent.mkdir()
        posts.write_text(json.dumps([{"episode": "Day9", "platform": "douyin", "published_at": "2026-02-01T18:00:00+08:00"}]), encoding="utf-8")
        done = call(REVIEW / "receipt.py", "due", posts, "--now", "2026-02-03T00:00:00+08:00")
        self.assertIn("到点了  Day9  抖音  24 小时", done.stdout)
        self.assertIn("还没到  Day9  抖音  72 小时", done.stdout)
        made = call(REVIEW / "receipt.py", "new", "--episode", "Day9", "--platform", "douyin", "--hours", "24",
                    "--published", "2026-02-01T18:00:00+08:00", "--out", self.dir / "receipts")
        self.assertEqual(made.returncode, 0, made.stderr)
        again = call(REVIEW / "receipt.py", "due", posts, "--receipts", self.dir / "receipts", "--now", "2026-02-03T00:00:00+08:00")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("跳过还没填好的回执", again.stderr)
        self.assertIn("到点了  Day9  抖音  24 小时", again.stdout)


if __name__ == "__main__":
    unittest.main()
