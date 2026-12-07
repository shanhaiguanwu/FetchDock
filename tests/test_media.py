"""Media routing and manifest regressions found by the full-format download matrix."""
import io
import threading
import unittest
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET

from fetchdock.dash_downloader import DashDownloader
from fetchdock.video_downloader import VideoDownloader, VIDEO_HOSTS, is_video_url
from fetchdock.gui import detect_kind
from fetchdock.cli import detect_kind as cli_detect_kind


class MediaTests(unittest.TestCase):
    def test_dash_representation_template_and_padded_start_number(self):
        root = ET.fromstring('''<MPD mediaPresentationDuration="PT1.5S"><Period>
          <AdaptationSet contentType="video"><Representation id="v1" bandwidth="100">
            <SegmentTemplate initialization="init-$RepresentationID$.mp4"
              media="chunk-$Number%05d$.m4s" startNumber="7" duration="5" timescale="10"/>
          </Representation></AdaptationSet></Period></MPD>''')
        task = DashDownloader("https://example.test/path/list.mpd", ".")
        track = task._pick_track(root, "video")
        self.assertIsNotNone(track["template"])
        init, urls = task._build_segment_plan(root, track, "video")
        self.assertEqual(init, "https://example.test/path/init-v1.mp4")
        self.assertEqual(urls, ["https://example.test/path/chunk-%05d.m4s" % n for n in (7, 8, 9)])

    def test_dash_time_template_uses_each_timeline_duration(self):
        root = ET.fromstring('''<MPD><Period><AdaptationSet contentType="audio">
          <SegmentTemplate media="audio-$Time$.m4s"><SegmentTimeline>
            <S t="10" d="3" r="1"/><S d="5"/><S t="30" d="2"/>
          </SegmentTimeline></SegmentTemplate><Representation id="a"/>
          </AdaptationSet></Period></MPD>''')
        task = DashDownloader("https://example.test/list.mpd", ".")
        _, urls = task._build_segment_plan(root, task._pick_track(root, "audio"), "audio")
        self.assertEqual(urls, ["https://example.test/audio-%d.m4s" % n for n in (10, 13, 16, 30)])

    def test_dash_duration_includes_last_partial_segment(self):
        root = ET.fromstring('<MPD mediaPresentationDuration="PT1.1S"/>')
        template = ET.fromstring('<SegmentTemplate duration="5" timescale="10"/>')
        task = DashDownloader("https://example.test/list.mpd", ".")
        self.assertEqual(task._segment_count(root, template), 3)

    def test_video_sites_match_hosts_not_filenames_or_query_parameters(self):
        for host in VIDEO_HOSTS:
            with self.subTest(host=host):
                self.assertTrue(is_video_url("https://" + host + "/watch"))
                self.assertTrue(is_video_url("https://www." + host + "/watch"))
                self.assertFalse(is_video_url("https://example.test/" + host + ".bin"))
                self.assertFalse(is_video_url("https://" + host + ".evil.test/watch"))

    def test_stream_routing_ignores_fragments_in_gui_and_cli(self):
        for detect in (detect_kind, cli_detect_kind):
            self.assertEqual(detect("https://example.test/PLAY.M3U8#player"), "hls")
            self.assertEqual(detect("https://example.test/LIST.MPD#track"), "dash")
            self.assertEqual(detect("https://example.test/qq.com.bin"), "http")

    def test_ytdlp_final_path_is_reported_after_file_move(self):
        task = VideoDownloader("https://example.test/video", ".")
        task._parse_line('FETCHDOCK_FILEPATH=C:/downloads/finished video.mp4\n')
        self.assertEqual(task.final_path, "C:/downloads/finished video.mp4")

    def test_ytdlp_output_encoding_preserves_non_ascii_final_path(self):
        task = VideoDownloader("https://example.test/video", ".")
        process = MagicMock()
        process.wait.return_value = 0
        process.stdout = io.StringIO("FETCHDOCK_FILEPATH=C:/下载/视频.mp4\n")
        process.stderr = io.StringIO("")
        with patch("fetchdock.video_downloader.find_ytdlp", return_value="yt-dlp.exe"), \
                patch("fetchdock.video_downloader.find_ffmpeg_dir", return_value=None), \
                patch("fetchdock.video_downloader.subprocess.Popen", return_value=process) as start:
            task._run()
        args = start.call_args.args[0]
        self.assertEqual(args[args.index("--encoding") + 1], "utf-8")
        self.assertEqual(start.call_args.kwargs["encoding"], "utf-8")
        self.assertEqual(task.final_path, "C:/下载/视频.mp4")
        self.assertEqual(task.state, "done")

    def test_video_cancel_during_process_creation_stops_new_process(self):
        task = VideoDownloader("https://example.test/video", ".")
        process = MagicMock(stdout=io.StringIO(""), stderr=io.StringIO(""))

        def start(*args, **kwargs):
            task.cancel()
            return process

        with patch("fetchdock.video_downloader.find_ytdlp", return_value="yt-dlp.exe"), \
                patch("fetchdock.video_downloader.find_ffmpeg_dir", return_value=None), \
                patch("fetchdock.video_downloader.subprocess.Popen", side_effect=start):
            task._run()
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with()
        self.assertEqual(task.state, "cancelled")

    def test_video_resume_waits_for_previous_worker(self):
        task = VideoDownloader("https://example.test/video", ".")
        previous_can_exit = threading.Event()
        resumed = threading.Event()
        previous = threading.Thread(target=previous_can_exit.wait, daemon=True)
        previous.start()
        task._worker = previous
        task.state = "paused"
        task._cancel_evt.set()

        with patch.object(task, "_run", side_effect=resumed.set):
            try:
                task.resume()
                self.assertEqual(task.state, "probing")
                self.assertTrue(task._cancel_evt.is_set())
                self.assertFalse(resumed.is_set())
            finally:
                previous_can_exit.set()
                task._worker.join(timeout=2)

        self.assertTrue(resumed.is_set())
        self.assertFalse(task._cancel_evt.is_set())


if __name__ == "__main__":
    unittest.main()
