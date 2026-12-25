"""Regression: bridge precheck must honor patches of fetchdock.downloader.http_open."""
import unittest
from unittest.mock import patch

from fetchdock.ui import bridge_coordinator


class _Response:
    def __init__(self):
        self.status = 200
        self.headers = {
            "Content-Type": "application/pdf",
            "Content-Length": "8",
        }

    def close(self):
        self.closed = True


class BridgePrecheckPatchTests(unittest.TestCase):
    def test_downloader_http_open_patch_reaches_precheck(self):
        app = type("App", (), {"_bridge_proxy_cache": ""})()
        with patch("fetchdock.downloader.http_open", return_value=_Response()) as opened:
            ok, info = bridge_coordinator._bridge_precheck(
                app, "https://example.test/file.bin", {"Referer": "https://example.test"})
        self.assertTrue(opened.called)
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.test/file.bin")
        self.assertEqual(opened.call_args.kwargs["timeout"], 6)
        self.assertIsNone(opened.call_args.kwargs["proxy"])
        self.assertTrue(ok)
        self.assertEqual(info["size"], 8)


if __name__ == "__main__":
    unittest.main()
