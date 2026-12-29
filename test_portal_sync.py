import hashlib
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from toinex.portal import ASSETS

ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("portal_sync", ROOT / "deploy/finance-hub/portal_sync.py")
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)


class PortalReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.release = Path(tmp.name).resolve() / "payload"
        cls.sha = "c" * 40
        subprocess.run([sys.executable, ROOT / "deploy/finance-hub/package_release.py", cls.release], check=True)
        subprocess.run([sys.executable, ROOT / "deploy/pull-cd/bundle.py", cls.release, cls.sha], check=True)
        cls.files = sync.packaged(cls.release, cls.sha)
        cls.files.pop("requirements.txt")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name).resolve()
        self.profile = self.site / "untouched"
        self.profile.write_bytes(b"keep")
        for name, data in self.files.items():
            path = self.site / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        self.before = self.site.stat().st_ino
        self.actions = []

    def update(self, changes, verify=None):
        result = sync.reconcile(self.site, self.files | changes, self.files,
                                lambda: self.actions.append("stop"), lambda: self.actions.append("start"),
                                verify or (lambda expected: self.assertEqual(sync.installed(self.site), expected)))
        self.assertEqual(self.before, self.site.stat().st_ino)
        self.assertEqual(b"keep", self.profile.read_bytes())
        return result

    def test_original_client_and_all_served_assets_come_from_one_package(self):
        expected = {url: (self.release / "toinex" / name).read_bytes() for url, (name, _) in ASSETS.items()}
        self.assertEqual(sync.assets(self.files), expected)
        self.assertFalse(self.update({}))
        self.assertEqual(self.actions, [])

    def test_asset_only_and_repeated_poll_do_not_restart_or_touch_profile(self):
        changes = {"toinex/access.js": b"/* new */"}
        self.assertTrue(self.update(changes))
        self.assertFalse(self.update(changes))
        self.assertEqual(self.actions, [])

    def test_both_clients_change_together_and_restore_on_readiness_failure(self):
        changes = {"web/app.js": b"/* next */", "toinex/portal.py": b"# next"}
        check = Mock(side_effect=[ValueError("not ready"), None])
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.update(changes, check)
        self.assertEqual(sync.installed(self.site), self.files)
        self.assertEqual(self.actions, ["stop", "start", "stop", "start"])
        self.assertEqual(check.call_count, 2)
        self.assertTrue(self.update(changes))
        self.assertEqual(sync.installed(self.site), self.files | changes)

    def test_local_change_is_not_overwritten(self):
        changed = self.site / "web/index.html"
        changed.write_bytes(b"unknown")
        with self.assertRaises(ValueError):
            self.update({"web/app.js": b"new"})
        self.assertEqual(changed.read_bytes(), b"unknown")
        self.assertEqual(self.actions, [])

    def test_other_revision_bad_digest_duplicate_and_traversal_are_rejected(self):
        with self.assertRaises(ValueError):
            sync.packaged(self.release, "d" * 40)
        manifest = self.release / "SHA256SUMS"
        original = manifest.read_bytes()
        self.addCleanup(manifest.write_bytes, original)
        name = "web/app.js"
        digest = hashlib.sha256(self.files[name]).hexdigest().encode()
        for data in (original.replace(digest, b"0" * 64),
                     original + digest + b"  ./web/app.js\n",
                     original + digest + b"  ./web/../app.js\n"):
            manifest.write_bytes(data)
            with self.assertRaises(ValueError):
                sync.packaged(self.release, self.sha)

    def test_remote_verification_includes_denials_and_rejects_stale_js(self):
        assets = sync.assets(self.files)

        def reply(host, path, **params):
            if params.get("origin"):
                return 403, b""
            if path == "/api/snapshot":
                return 401, b""
            return 200, assets[path]

        with patch.object(sync, "response", side_effect=reply) as request:
            sync.check("finance.example.org", self.files, public=True)
            self.assertEqual(request.call_count, len(ASSETS) + 2)
            assets["/app.js"] = b"stale"
            with self.assertRaises(ValueError):
                sync.check("finance.example.org", self.files, public=True)

    def test_release_command_runs_existing_controller_then_verifies_both_routes(self):
        from contextlib import nullcontext

        old = self.files | {"web/app.js": b"/* old */"}
        (self.site / "web/app.js").write_bytes(old["web/app.js"])
        (self.site / "requirements.txt").write_bytes((self.release / "requirements.txt").read_bytes())

        def run(mode, live):
            sync.deploy(mode, self.sha, self.release, self.site, lambda: self.actions.append("poll"),
                        lambda sha: nullcontext((sha, live, old) if sha else ("a" * 40, old, None)),
                        lambda: self.fail("unexpected stop"),
                        lambda: self.fail("unexpected start"), lambda files: self.actions.append("socket"),
                        lambda files: self.actions.append("https"))

        with self.assertRaises(ValueError):
            run("--check", self.files)
        self.assertEqual(self.actions, [])
        (self.site / "web/app.js").write_bytes(b"unknown edit")
        with self.assertRaisesRegex(ValueError, "before poll"):
            run("--deploy", self.files)
        self.assertEqual(self.actions, [])
        (self.site / "web/app.js").write_bytes(old["web/app.js"])
        with self.assertRaises(ValueError):
            run("--deploy", old)
        self.assertEqual(sync.installed(self.site), old)
        run("--deploy", self.files)
        self.assertEqual(sync.installed(self.site), self.files)
        run("--check", self.files)
        self.assertEqual(self.actions, ["poll", "poll", "socket", "https", "socket", "https"])

    def test_guarded_poll_rejects_unmodified_controller_and_supplies_exact_sha(self):
        controller = self.site / "controller.py"
        reviewed = self.site / "candidate.py"
        marker = self.site / "requested"
        controller.write_bytes(b"old")
        reviewed.write_bytes(b"reviewed")
        args = {"controller": controller, "reviewed": reviewed, "marker": marker}
        with patch.object(sync.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                sync.guarded_poll(self.sha, **args)
            run.assert_not_called()
            controller.write_bytes(reviewed.read_bytes())
            command = f"argv[]=/usr/bin/python3 -B {controller} /etc/pull-cd/finance-hub/project.json poll ;"
            run.side_effect = lambda *a, **k: self.assertEqual(marker.read_text().strip(), self.sha)
            for state in ("active", "activating", "deactivating"):
                with (patch.object(sync, "systemctl", side_effect=[command, state]),
                      self.assertRaisesRegex(ValueError, "already running")):
                    sync.guarded_poll(self.sha, **args)
            run.assert_not_called()
            for state in ("inactive", "failed"):
                with patch.object(sync, "systemctl", side_effect=[command, state]):
                    sync.guarded_poll(self.sha, **args)
                self.assertFalse(marker.exists())
            self.assertEqual(run.call_count, 2)

    def test_controller_cannot_deploy_other_tip_before_or_during_staging(self):
        # Only poll decisions are exercised. No systemd, credentials or working state.
        directory = ROOT / "deploy/pull-cd"
        spec = importlib.util.spec_from_file_location("test_controller", directory / "controller.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": Mock()}), patch.object(sys, "path", [str(directory), *sys.path]):
            spec.loader.exec_module(module)
        controller = module.Controller({"name": "finance-hub"})
        controller.approval = self.site / "approval"
        controller.data = self.site
        controller.state = Mock(return_value={"phase": "idle", "live": "a" * 40, "rejected": None})
        controller.prune_local = Mock()
        controller.service = Mock(return_value=True)
        controller.can_stop = Mock(return_value=True)
        controller.stage = Mock()
        controller.deploy = Mock()
        feed = Mock()
        controller.approval.write_text(self.sha)
        other = "b" * 40
        feed.tip.side_effect = [other, self.sha, other, self.sha, self.sha, other, other]
        with self.assertRaisesRegex(ValueError, "requested release"):
            controller.poll(feed)
        controller.stage.assert_not_called()
        controller.poll(feed)
        controller.deploy.assert_not_called()
        controller.poll(feed)
        self.assertEqual(controller.deploy.call_args.args[1], self.sha)
        controller.approval.unlink()
        with (patch.dict(module.os.environ, {"FINANCE_COORDINATED": "1"}),
              self.assertRaisesRegex(RuntimeError, "coordinated")):
            controller.poll(feed)
        controller.poll(feed)
        self.assertEqual(controller.deploy.call_args.args[1], other)

    def test_automatic_release_waits_for_ci_and_records_only_verified_tip(self):
        feed = Mock()
        feed.tip.return_value = self.sha
        receipt = self.site / "verified"
        state = {"phase": "idle", "live": "a" * 40}
        receipt.write_text(state["live"])
        unpack = Mock()
        deliver, recover = Mock(), Mock()

        def run():
            sync.automatic(feed, unpack, state, receipt, deliver, recover)

        feed.artifact.return_value = None
        run()
        feed.download.assert_not_called()
        self.assertEqual(receipt.read_text(), state["live"])
        feed.artifact.return_value = {"id": 42}
        deliver.side_effect = ValueError("HTTPS")
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            run()
        self.assertEqual(receipt.read_text(), state["live"])
        deliver.side_effect = None
        run()
        self.assertEqual(receipt.read_text().strip(), self.sha)
        self.assertEqual(unpack.call_args.args[2], self.sha)
        self.assertEqual(deliver.call_args.args[0], self.sha)
        state["live"] = self.sha
        run()
        self.assertEqual(deliver.call_count, 2)
        recover.assert_not_called()
        state["phase"] = "admitted"
        run()
        recover.assert_called_once_with(self.sha)

    def test_automatic_release_never_admits_a_moving_tip_or_rejected_build(self):
        feed, deliver = Mock(), Mock()
        feed.tip.side_effect = [self.sha, "a" * 40, self.sha]
        state = {"phase": "idle", "live": "b" * 40}
        receipt = self.site / "verified"
        receipt.write_text(state["live"])
        with self.assertRaisesRegex(ValueError, "advanced"):
            sync.automatic(feed, Mock(), state, receipt, deliver, Mock())
        state["rejected"] = self.sha
        with self.assertRaisesRegex(ValueError, "rejected"):
            sync.automatic(feed, Mock(), state, receipt, deliver, Mock())
        self.assertEqual(receipt.read_text(), state["live"])
        deliver.assert_not_called()

    def test_repair_admitted_revision_before_newer_tip(self):
        receipt = self.site / "verified"
        receipt.write_text("a" * 40)
        feed, deliver = Mock(), Mock()
        feed.tip.return_value = self.sha
        state = {"phase": "idle", "live": "b" * 40}
        for expected, repair in [(state["live"], True), (self.sha, False)]:
            sync.automatic(feed, Mock(), state, receipt, deliver, Mock())
            feed.artifact.assert_called_with(expected)
            self.assertEqual(deliver.call_args.args[0::2], (expected, repair))
            self.assertEqual(receipt.read_text().strip(), expected)
