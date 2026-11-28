import gzip
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError, URLError


SOURCE = Path(__file__).resolve().parents[1] / "scripts/dandanplay/danmaku_routes.py"
SPEC = importlib.util.spec_from_file_location("test_danmaku_routes", SOURCE)
routes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routes)
PATH = "/api/v2/search/episodes?anime=test"


def response(data, compressed=False):
    result = MagicMock()
    body = json.dumps(data).encode()
    stream = result.__enter__.return_value
    stream.read1.side_effect = [gzip.compress(body) if compressed else body, b""]
    stream.headers = {"Content-Encoding": "gzip"} if compressed else {}
    return result


class RoutingTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, DANMAKU_API_ROUTE="auto")
        env.start()
        self.addCleanup(env.stop)
        self.cfg = dict(api_base=routes.KALOSCOPE_API, cors_proxy=routes.DEFAULT_CORS_PROXY,
                        app_id="", app_secret="")
        self.log = Mock()
        self.sign = Mock(return_value={"X-AppId": "test"})

    def fetch(self):
        return routes.fetch_json(PATH, self.cfg, self.sign, self.log)

    def test_fails_over_on_network_or_transient_status(self):
        for first in (URLError("TLS timeout"), HTTPError("", 429, "", {}, None),
                      HTTPError("", 503, "", {}, None), response({"errorCode": "429"})):
            with self.subTest(first=first), patch.object(routes.urllib.request, "urlopen",
                    side_effect=[first, response({"animes": ["found"]}, compressed=True)]) as request:
                self.assertEqual(self.fetch(), {"animes": ["found"]})
                urls = [call.args[0].full_url for call in request.call_args_list]
                self.assertEqual(urls, [routes.KALOSCOPE_API + PATH,
                                        routes.DEFAULT_CORS_PROXY + routes.DDP_API + PATH])
        self.sign.assert_not_called()

    def test_empty_success_does_not_fail_over(self):
        with patch.object(routes.urllib.request, "urlopen", return_value=response({"animes": []})) as request:
            self.assertEqual(self.fetch(), {"animes": []})
            request.assert_called_once()

    def test_forced_routes_and_credentials(self):
        self.cfg.update(app_id="test", app_secret="test-secret")
        self.assertEqual([r.name for r in routes.routes_for(self.cfg)], ["direct"])
        for mode, host in (("kaloscope", routes.KALOSCOPE_API),
                           ("cors", routes.DEFAULT_CORS_PROXY + routes.DDP_API)):
            with self.subTest(mode=mode), patch.dict(os.environ, DANMAKU_API_ROUTE=mode), \
                 patch.object(routes.urllib.request, "urlopen",
                              side_effect=HTTPError("", 429, "", {}, None)) as request:
                with self.assertRaises(HTTPError):
                    self.fetch()
                request.assert_called_once()
                self.assertEqual(request.call_args.args[0].full_url, host + PATH)
                self.assertIsNone(request.call_args.args[0].get_header("X-appid"))
        self.sign.assert_not_called()

    def test_private_api_never_falls_back_to_public_catalog(self):
        self.cfg["api_base"] = "http://example.test/private/api/v2/"
        self.assertEqual(routes.routes_for(self.cfg), (routes.Route("api", "http://example.test/private"),))

    def test_client_error_does_not_fail_over(self):
        with patch.object(routes.urllib.request, "urlopen",
                          side_effect=HTTPError("", 400, "", {}, None)) as request:
            with self.assertRaises(HTTPError):
                self.fetch()
            request.assert_called_once()

    def test_slow_response_triggers_failover(self):
        with patch.object(routes.time, "monotonic", side_effect=[0, 16, 17, 18, 19]), \
             patch.object(routes.urllib.request, "urlopen", side_effect=[
                 response({"animes": ["slow"]}), response({"animes": ["backup"]})]):
            self.assertEqual(self.fetch()["animes"], ["backup"])


if __name__ == "__main__":
    unittest.main()
