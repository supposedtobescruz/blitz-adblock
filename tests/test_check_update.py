import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import check_update as cu


def fake_release(tag="v0.2.0"):
    ver = tag.lstrip("vV")
    return {
        "tag_name": tag,
        "assets": [
            {"name": "blitz-adblock-%s.zip" % ver, "browser_download_url": "https://x/z.zip", "size": 1},
            {"name": "BlitzNoAds-Clean-%s.exe" % ver, "browser_download_url": "https://x/c.exe", "size": 2},
            {"name": "BlitzNoAds-Setup-%s.exe" % ver,
             "browser_download_url": "https://github.com/o/r/releases/download/%s/BlitzNoAds-Setup-%s.exe" % (tag, ver),
             "size": 3},
        ],
    }


class VersionTests(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertEqual(cu.parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(cu.parse_version("0.1.0"), (0, 1, 0))
        self.assertEqual(cu.parse_version("v1.0.0-beta"), (1, 0, 0))
        self.assertIsNone(cu.parse_version("vX"))
        self.assertIsNone(cu.parse_version(""))
        self.assertIsNone(cu.parse_version(None))
        self.assertTrue(cu.is_newer((0, 2, 0), (0, 1, 0)))
        self.assertFalse(cu.is_newer((0, 1, 0), (0, 1, 0)))
        self.assertFalse(cu.is_newer((1, 0), (1, 0, 0)))  # padded equal
        self.assertTrue(cu.is_newer((1, 0, 1), (1, 0)))


class CurrentVersionTests(unittest.TestCase):
    def test_version_txt_wins_over_pyproject(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "version.txt"), "w") as fh:
                fh.write("9.9.9\n")
            with open(os.path.join(td, "pyproject.toml"), "w") as fh:
                fh.write('version = "0.1.0"\n')
            self.assertEqual(cu.current_version(td), "9.9.9")

    def test_pyproject_fallback_and_default(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "pyproject.toml"), "w") as fh:
                fh.write('[project]\nversion = "1.2.3"\n')
            self.assertEqual(cu.current_version(td), "1.2.3")
            self.assertEqual(cu.current_version(os.path.join(td, "missing")), "0.0.0")


class AssetAndCacheTests(unittest.TestCase):
    def test_select_setup_asset(self):
        a = cu.select_setup_asset(fake_release())
        self.assertEqual(a["asset_name"], "BlitzNoAds-Setup-0.2.0.exe")
        self.assertTrue(a["asset_url"].startswith("https://github.com/"))
        self.assertIsNone(cu.select_setup_asset({"assets": []}))
        self.assertIsNone(cu.select_setup_asset({}))

    def test_trusted_asset_host_dot_boundary(self):
        for good in ("github.com", "objects.githubusercontent.com",
                     "raw.githubusercontent.com", "api.github.com",
                     "githubusercontent.com"):
            self.assertTrue(cu.is_trusted_asset_host(good), good)
        for bad in ("evilgithub.com", "notgithubusercontent.com",
                    "github.com.evil.example", "evil-githubusercontent.com",
                    "githubusercontent.com.evil.example", "", "example.com"):
            self.assertFalse(cu.is_trusted_asset_host(bad), bad)

    def test_select_setup_asset_rejects_lookalike_host(self):
        rel = {"tag_name": "v0.2.0", "assets": [
            {"name": "BlitzNoAds-Setup-0.2.0.exe",
             "browser_download_url": "https://evilgithub.com/x/BlitzNoAds-Setup-0.2.0.exe",
             "size": 1},
            {"name": "BlitzNoAds-Setup-0.2.0.exe",
             "browser_download_url": "https://objects.githubusercontent.com/x/BlitzNoAds-Setup-0.2.0.exe",
             "size": 3},
        ]}
        picked = cu.select_setup_asset(rel)
        self.assertEqual(picked["asset_size"], 3)
        self.assertTrue(picked["asset_url"].startswith(
            "https://objects.githubusercontent.com/"))

    def test_cache_freshness(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "c.json")
            self.assertFalse(cu.cache_fresh(p, now_ts=1000))
            cu.write_cache(p, {"checked_at": 900})
            self.assertTrue(cu.cache_fresh(p, now_ts=1000))
            self.assertFalse(cu.cache_fresh(p, now_ts=900 + 90000))
            with open(p, "w") as fh:
                fh.write("not json")
            self.assertFalse(cu.cache_fresh(p, now_ts=1000))
            with open(p, "w") as fh:
                fh.write("[1,2]")
            self.assertFalse(cu.cache_fresh(p, now_ts=1000))


class MainTests(unittest.TestCase):
    def run_main(self, td, fetch, extra=None):
        cache = os.path.join(td, "build", "update-check.json")
        with open(os.path.join(td, "version.txt"), "w") as fh:
            fh.write("0.1.0\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cu.main(["--app-root", td, "--cache", cache] + (extra or []), fetch_fn=fetch)
        return rc, out.getvalue(), err.getvalue(), cache

    def test_newer_available_exit10_and_cache(self):
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def fetch():
                calls.append(1)
                return fake_release("v0.2.0")
            rc, out, err, cache = self.run_main(td, fetch)
            self.assertEqual(rc, 10)
            data = json.loads(out.strip().splitlines()[-1])
            self.assertTrue(data["update"])
            self.assertTrue(data["asset_url"].startswith("https://github.com/"))
            with open(cache, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved["latest_tag"], "v0.2.0")
            self.assertEqual(saved["current"], "0.1.0")
            # second run: fresh cache, fetch not called again
            rc2, out2, _, _ = self.run_main(td, fetch)
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(out2.strip())["cached"])
            self.assertEqual(len(calls), 1)

    def test_failed_check_backs_off_without_refetch(self):
        import time as _time
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def boom():
                calls.append(1)
                raise OSError("network down")
            rc, out, err, cache = self.run_main(td, boom)
            self.assertEqual(rc, 2)
            marker = cu.fail_marker_path(cache)
            self.assertTrue(os.path.exists(marker))
            # Second launch: backed off, fetch must not run again.
            rc2, out2, err2, _ = self.run_main(td, boom)
            self.assertEqual(rc2, 2)
            self.assertEqual(len(calls), 1)
            self.assertNotIn("Traceback", err2)
            # A marker older than the 6h backoff retries the network.
            cu.write_cache(marker, {"checked_at": int(_time.time()) - 7 * 3600})
            rc3, _, _, _ = self.run_main(td, boom)
            self.assertEqual(rc3, 2)
            self.assertEqual(len(calls), 2)
            # A later success clears the failure marker (age it past backoff
            # again: the rc3 retry refreshed it).
            cu.write_cache(marker, {"checked_at": int(_time.time()) - 7 * 3600})
            rc4, _, _, _ = self.run_main(td, lambda: fake_release("v0.1.0"))
            self.assertEqual(rc4, 0)
            self.assertFalse(os.path.exists(marker))

    def test_future_failure_marker_is_not_fresh(self):
        import time as _time
        with tempfile.TemporaryDirectory() as td:
            cache = os.path.join(td, "c.json")
            cu.write_cache(cu.fail_marker_path(cache),
                           {"checked_at": int(_time.time()) + 10 * 86400})
            self.assertFalse(cu.failure_fresh(cache))

    def test_future_success_cache_refetches_once_and_rewrites_now(self):
        import time as _time
        with tempfile.TemporaryDirectory() as td:
            calls = []
            def fetch():
                calls.append(1)
                return fake_release("v0.2.0")
            rc, out, err, cache = self.run_main(td, fetch)
            self.assertEqual(rc, 10)
            # Clamp: plant a far-future cache; it must not be trusted or kept.
            cu.write_cache(cache, {"checked_at": int(_time.time()) + 2 * 86400})
            rc2, out2, _, _ = self.run_main(td, fetch)
            self.assertEqual(rc2, 10)
            self.assertEqual(len(calls), 2)
            with open(cache, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertLessEqual(saved["checked_at"], int(_time.time()) + 60)

    def test_equal_version_no_update_and_fetch_error(self):
        with tempfile.TemporaryDirectory() as td:
            rc, out, err, _ = self.run_main(td, lambda: fake_release("v0.1.0"))
            self.assertEqual(rc, 0)
            self.assertFalse(json.loads(out.strip())["update"])
        with tempfile.TemporaryDirectory() as td:
            def boom():
                raise OSError("network down")
            rc, out, err, _ = self.run_main(td, boom)
            self.assertEqual(rc, 2)
            self.assertNotIn("Traceback", err)


class RobustnessTests(unittest.TestCase):
    def test_parse_version_unicode_and_build_meta(self):
        self.assertIsNone(cu.parse_version("v1.\u00b2.3"))
        self.assertEqual(cu.parse_version("v1.2.3+build5"), (1, 2, 3))

    def test_cache_future_and_bool_not_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "c.json")
            cu.write_cache(p, {"checked_at": 9999999999})
            self.assertFalse(cu.cache_fresh(p, now_ts=1000))
            cu.write_cache(p, {"checked_at": True})
            self.assertFalse(cu.cache_fresh(p, now_ts=1000))

    def test_traversal_asset_name_rejected(self):
        rel = {"tag_name": "v9.9.9", "assets": [
            {"name": r"BlitzNoAds-Setup-..\..\evil.exe",
             "browser_download_url": "https://github.com/x/evil.exe", "size": 1},
            {"name": "BlitzNoAds-Setup-9.9.9.exe",
             "browser_download_url": "https://github.com/x/good.exe", "size": 2},
        ]}
        picked = cu.select_setup_asset(rel)
        self.assertEqual(picked["asset_name"], "BlitzNoAds-Setup-9.9.9.exe")

    def test_malformed_release_shapes_exit2_no_cache(self):
        shapes = [
            ["not-a-dict"],
            {"tag_name": "v1.2.3", "assets": [None]},
            {"tag_name": "v1.2.3", "assets": ["x"]},
            {"tag_name": "v1.2.3", "assets": [{"name": 123}]},
            {"tag_name": "v1.2.3", "assets": []},
            {"assets": []},
        ]
        for shape in shapes:
            with tempfile.TemporaryDirectory() as td:
                with open(os.path.join(td, "version.txt"), "w") as fh:
                    fh.write("0.1.0\n")
                cache = os.path.join(td, "build", "update-check.json")
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = cu.main(["--app-root", td, "--cache", cache],
                                 fetch_fn=lambda s=shape: s)
                self.assertEqual(rc, 2, shape)
                self.assertNotIn("Traceback", err.getvalue())
                self.assertFalse(os.path.exists(cache), shape)


if __name__ == "__main__":
    unittest.main()
