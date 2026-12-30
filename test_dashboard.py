import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mise_dashboard import (Client, DashboardError, MAX_OUTPUT, conflict_entries, parse_log, parse_preview,
                            parse_patch, run, sanitize)

SCRIPT = Path(__file__).with_name("mise_dashboard.py")


class ParsingTests(unittest.TestCase):
    def test_snapshot_reuses_pull_preview_but_review_stays_live(self):
        history = {"sync": {"origin": "repo"}, "health": {"updated_at": "before"}}
        dot = {"history": history}
        refs = (Path("repo"), "local", "remote")
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(Client, "json", return_value={"paths": [{"path": "~/a", "action": "write"}]}) as pull, \
                patch.object(Client, "tree_changes", return_value=[]):
            def snapshot():
                client = Client()
                client.state_dir = Path(directory)
                return client.snapshot_changes(dot, refs)

            first = snapshot()
            history["health"]["updated_at"] = "after"
            self.assertEqual(snapshot(), first)
            pull.assert_called_once_with("dot", "pull", "--dry-run", "--json")
            pull.return_value = {"paths": []}
            self.assertFalse(Client().sync_changes(history, refs)["incoming"])
            history["unsaved"] = ["~/a"]
            self.assertFalse(snapshot()["incoming"])
            refs = (Path("repo"), "local", "new-remote")
            snapshot()
            history["sync"]["pending_applications"] = ["~/b"]
            snapshot()
            self.assertEqual(pull.call_count, 5)

    def test_watcher_lock_failures_before_status_update(self):
        from mise_dashboard import sync_warning
        sync = {"origin": "repo", "mode": "sync", "last_fetch": "2026-12-26T03:52:05+01:00"}
        failure = "mise history watch: could not synchronize: another setup sync or pull is running\n"
        success = "mise history watch: synchronized: nothing new to publish\n"
        with patch("mise_dashboard.run", return_value=(failure * 2, "")) as journal:
            self.assertEqual(sync_warning(sync, "15m", "2026-12-26T04:09:05+01:00"), "locked")
            journal.return_value = (success + failure, "")
            self.assertIsNone(sync_warning(sync, "15m", "2026-12-26T04:09:05+01:00"))
            journal.reset_mock()
            sync["last_fetch"] = "2026-12-26T04:09:06+01:00"
            self.assertIsNone(sync_warning(sync, "15m", "2026-12-26T04:10:00+01:00"))
            journal.assert_not_called()

    def test_stale_fetch_without_journal_respects_mode_and_interval(self):
        from mise_dashboard import sync_warning
        sync = {"origin": "repo", "mode": "sync", "last_fetch": "2026-12-26T03:00:00Z"}
        now = "2026-12-26T04:00:00Z"
        with patch("mise_dashboard.run", side_effect=OSError):
            self.assertEqual(sync_warning(sync, "15m", now), "stale")
            self.assertIsNone(sync_warning(sync, "1h", now))
            self.assertIsNone(sync_warning(dict(sync, mode="manual"), "15m", now))
            self.assertEqual(sync_warning(dict(sync, consecutive_failures=2), "1h", now), "failed")

    def test_manual_checks_expire_only_provider_heads(self):
        from mise_dashboard import main
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"XDG_CACHE_HOME": directory}):
            heads = [Path(directory, provider, "a" * 32) for provider in ("mise-omarchy-plugins", "mise-herdr")]
            heads.append(Path(directory, "mise-pkgbuild", "example.head"))
            other = heads[-1].with_suffix(".head.tmp")
            for path in heads + [other]:
                path.parent.mkdir(exist_ok=True)
                path.write_text("saved")

            with patch.object(Client, "sources"), patch.object(Client, "call"), \
                    patch.object(Client, "operation_lock", contextlib.nullcontext), \
                    patch.object(Client, "snapshot", return_value={}), \
                    patch.object(Client, "preview", return_value={}), contextlib.redirect_stdout(io.StringIO()):
                for args in (["preview"], ["preview", "--fresh"], ["fetch"]):
                    for path in heads:
                        path.touch()
                    with patch.object(sys, "argv", ["dashboard", *args]):
                        self.assertEqual(main(), 0)
                    for path in heads:
                        self.assertEqual(path.stat().st_mtime == 0, args != ["preview"], args)
            self.assertGreater(other.stat().st_mtime, 0)
            self.assertTrue(all(path.read_text() == "saved" for path in heads))

    def test_native_plan_overrides_git_and_includes_paths_without_patches(self):
        client = Client()
        paths = [{"path": str(client.home / "file"), "action": "permissions"},
                 {"path": "~/ignored", "action": "skipped", "reason": "inactive"},
                 {"path": "~/blocked", "action": "held", "reason": "local edits"}]
        with patch.object(client, "json", return_value={"paths": paths}), \
                patch.object(client, "tree_changes", return_value=[
                    {"scope": "common", "path": "~/file", "repo_path": "home/file"}]):
            result = client.sync_changes({}, ("repo", "a", "b"))
            self.assertNotEqual(result["token"], client.pull_plan({}, ("repo", "a", "c"))[1])
        self.assertFalse(result["outgoing"])
        self.assertEqual([(item["action"], item["reason"]) for item in result["incoming"]],
                         [("permissions", ""), ("skipped", "inactive"), ("held", "local edits")])

    def test_settings_drift_has_profile_and_invalidates_preview(self):
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / "config.laptop.toml"
            profile.write_text('[bootstrap.settings.omarchy.defaults]\nbrowser = "chrome"\n')
            with patch.object(client, "json", return_value=[{"path": str(profile)}]):
                _, origins = client.sources()
            setting = {"plugin": "omarchy", "key": "defaults.browser", "current": "firefox",
                       "value": "chrome", "state": "differs"}
            with patch.object(client, "json", return_value=[setting]):
                status = {"omarchy_settings": client.omarchy_settings()}
            plan = {"resources": []}
            before = client.fingerprint(status, plan, {})
            row, = client.bootstrap_rows(status, plan, origins)
            self.assertEqual((row["state"], row["scope"], row["current"], row["desired"]),
                             ("pending", "laptop", "firefox", "chrome"))
            setting.update(current="chrome", state="set")
            self.assertEqual(client.bootstrap_rows(status, plan, origins)[0]["state"], "ok")
            self.assertNotEqual(before, client.fingerprint(status, plan, {}))

    def test_git_patch_splits_files_maps_paths_and_hides_internal_metadata(self):
        client = Client()
        text = "\n".join([
            "diff --git a/.mise-history/manifest.json b/.mise-history/manifest.json",
            "--- a/.mise-history/manifest.json", "+++ b/.mise-history/manifest.json",
            "@@ -1 +1 @@", "-x", "+y",
            "diff --git a/home@laptop/.bashrc b/home@laptop/.bashrc",
            "new file mode 100644", "--- /dev/null", "+++ b/home@laptop/.bashrc",
            "@@ -0,0 +1,2 @@", "+alias ll='ls -l'", "+-- not a header",
            "diff --git a/config/config.desktop.toml b/config/config.desktop.toml",
            "--- a/config/config.desktop.toml", "+++ b/config/config.desktop.toml",
            "@@ -1,2 +1,1 @@", " [tools]", "-node = 'latest'",
        ])
        parsed = parse_patch(text, client.repo_display)
        self.assertEqual(parsed["hidden"], 1)
        bashrc, config = parsed["files"]
        self.assertEqual((bashrc["path"], bashrc["scope"], bashrc["status"]), ("~/.bashrc", "laptop", "added"))
        self.assertEqual((bashrc["additions"], bashrc["deletions"]), (2, 0))
        self.assertEqual(bashrc["lines"][-1], {"t": "+", "s": "-- not a header"})
        self.assertEqual((config["path"], config["scope"]), ("~/.config/mise/config.desktop.toml", "desktop"))
        self.assertEqual([line["t"] for line in config["lines"]], ["@", " ", "-"])

    def test_conflict_patch_keeps_live_path_and_reason(self):
        text = "\n".join([
            "Conflict: ~/clash.txt (both sides changed the same lines)",
            "diff --git a~/clash.txt (local) b~/clash.txt (remote)",
            "index 1..2 100644", "--- a~/clash.txt (local)", "+++ b~/clash.txt (remote)",
            "@@ -1 +1 @@", "-mine", "+theirs",
        ])
        (conflict,) = parse_patch(text, Client().repo_display)["files"]
        self.assertEqual(conflict["path"], "~/clash.txt")
        self.assertEqual(conflict["reason"], "both sides changed the same lines")
        self.assertEqual((conflict["additions"], conflict["deletions"]), (1, 1))
        self.assertEqual(conflict_entries({"conflicts": [["~/clash.txt", "why"]]}),
                         [{"path": "~/clash.txt", "reason": "why"}])

    def test_conflict_review_falls_back_to_status_when_mise_has_no_patch(self):
        client = Client()
        client.json = lambda *args, **kwargs: {
            "history": {"sync": {"conflicts": [
                ["~/.config/mise/config.toml", "incoming configuration is invalid"],
            ]}},
        }
        client.call = lambda *args, **kwargs: ("", "mise no sharing conflicts\n")

        review = client.review("conflicts")

        self.assertEqual([(item["path"], item["reason"]) for item in review["files"]], [
            ("~/.config/mise/config.toml", "incoming configuration is invalid"),
        ])

    def test_patch_limits_and_untrusted_text(self):
        long = "+" + "x" * 2000
        text = "diff --git a/home/a b/home/a\n@@ -0,0 +1 @@\n" + "\n".join([long] * 700)
        (item,) = parse_patch(text, Client().repo_display)["files"]
        self.assertEqual(item["additions"], 700)
        self.assertEqual(len(item["lines"]) + item["omitted"], 701)
        self.assertTrue(item["lines"][1]["s"].endswith("…"))
        markup = '<img src="https://example.invalid/tracker">'
        self.assertEqual(sanitize({"name": markup})["name"], markup)
        self.assertEqual(sanitize("\x1b[31mred\x1b[0m\x00"), "red")

    def test_bootstrap_log_classifies_stages(self):
        lines = parse_log("mise bootstrap: running `bootstrap` task\nmise pacman: 17 package(s) already installed\n"
                          "sh -o errexit -c 'omarchy plugin add x'\n[bootstrap] $ omarchy font set y\n"
                          "mise repos: cloning y\n")
        self.assertEqual([line["t"] for line in lines], ["stage", "ok", "run", "run", "info"])
        self.assertEqual([lines[0]["s"], lines[2]["s"], lines[3]["s"]],
                         ["running bootstrap task", "omarchy plugin add x", "omarchy font set y"])

    def test_bootstrap_log_keeps_multiline_hook_scripts_together(self):
        lines = parse_log("mise bootstrap: post-repos hooks\nsh -o errexit -c 'set -eu\n\n"
                          "install_plugin() {\n  id=\"$1\"\n}\ninstall_plugin a b'\nmise bootstrap: dotfiles\n")
        self.assertEqual([line["t"] for line in lines], ["stage"] + ["script"] * 5 + ["stage"])
        self.assertEqual([line["s"] for line in lines[1:6]],
                         ["set -eu", "install_plugin() {", '  id="$1"', "}", "install_plugin a b"])

    def test_bootstrap_plan_hooks_are_always_run_not_pending(self):
        names = ["pre-repos:1", "post-repos:1", "post-repos:2"]
        plan = {"resources": [
            {"id": {"kind": "hook", "name": name}, "action": "run",
             "current": "not run", "desired": "true"}
            for name in names
        ]}

        rows = Client().bootstrap_rows({}, plan, {})

        self.assertEqual([(row["name"], row["action"], row["state"]) for row in rows],
                         [(name, "run", "always") for name in names])

    def test_bootstrap_plan_preserves_resource_drift_and_unknown_hooks(self):
        plan = {"resources": [
            {"id": {"kind": "package", "name": "pacman:git"}, "action": "create"},
            {"id": {"kind": "user-service", "name": "mise-history"}, "action": "start"},
            {"id": {"kind": "repo", "name": "~/project"}, "action": "noop"},
            {"id": {"kind": "hook", "name": "post-repos:1"}, "action": "unknown"},
        ]}

        rows = Client().bootstrap_rows({}, plan, {})

        self.assertEqual([row["state"] for row in rows], ["pending", "pending", "ok", "unknown"])

    def test_outdated_omarchy_plugins_are_pending_updates(self):
        plan = {"resources": [
            {"id": {"kind": "package", "name": f"omarchy-plugin:{name}"}, "action": "create",
             "current": "missing", "desired": "installed (any version)"}
            for name in ("FredrikMWold/omarchy-mise", "https://github.com/someone/absent.git")
        ]}
        client = Client()
        client.omarchy_plugins = lambda: {"github.com/fredrikmwold/omarchy-mise": "b4df82c"}

        rows = client.bootstrap_rows({}, plan, {})

        self.assertEqual([(row["action"], row["current"], row["desired"], row["state"]) for row in rows],
                         [("update", "b4df82c", "latest", "pending"),
                          ("create", "missing", "installed (any version)", "pending")])

    def test_vicinae_updates_distinguish_unversioned_and_missing_bundles(self):
        plan = {"resources": [
            {"id": {"kind": "package", "name": f"vicinae:owner/repo/{name}"}, "action": "create",
             "current": "missing", "desired": "installed (any version)"}
            for name in ("git-editor", "npm", "absent")
        ]}
        with tempfile.TemporaryDirectory() as data:
            for name in ("git-editor", "npm"):
                bundle = Path(data) / "vicinae/extensions" / name
                bundle.mkdir(parents=True)
                (bundle / ".mise-vicinae").write_text(f"owner/repo/{name}")
            (bundle / ".mise-vicinae-tree").write_text("abcdef123456")
            client = Client()
            client.env = {**client.env, "XDG_DATA_HOME": data}
            rows = client.bootstrap_rows({}, plan, {})
        self.assertEqual([(row["action"], row["current"]) for row in rows],
                         [("update", "unversioned"), ("update", "abcdef1"), ("create", "missing")])

    def test_outdated_herdr_mods_are_pending_updates(self):
        plan = {"resources": [
            {"id": {"kind": "package", "name": f"herdr:{name}"}, "action": "create",
             "current": "missing", "desired": "installed (any version)"}
            for name in ("FredrikMWold/herdr-issues", "https://git.example/me/x.git#mine", "me/herdr-absent")
        ]}
        with tempfile.TemporaryDirectory() as home:
            for folder in ("issues", "mine"):
                subprocess.run(["git", "init", "-q", f"{home}/mods/{folder}"], check=True)
                subprocess.run(["git", "-C", f"{home}/mods/{folder}", "-c", "user.name=t", "-c", "user.email=t@t",
                                "commit", "-q", "--allow-empty", "-m", "x"], check=True)
            client = Client()
            client.env = {**client.env, "HERDR_APP_HOME": home}
            rows = client.bootstrap_rows({}, plan, {})

        self.assertEqual([(row["action"], row["desired"]) for row in rows],
                         [("update", "latest"), ("update", "latest"), ("create", "installed (any version)")])

    def test_plugin_keys_match_shorthand_and_clone_urls(self):
        keys = {Client.plugin_key(source) for source in (
            "FredrikMWold/omarchy-mise", "https://github.com/FredrikMWold/omarchy-mise.git",
            "git@github.com:fredrikmwold/omarchy-mise", "https://token@github.com/FredrikMWold/omarchy-mise/")}
        self.assertEqual(keys, {"github.com/fredrikmwold/omarchy-mise"})

    def test_merged_dotfile_edits_keep_their_path(self):
        row = Client().dotfile_row({
            "path": "~/.copilot/settings.json", "edit": "merge:shared", "state": "differs",
            "origin": {"config": str(Path.home() / ".config/mise/config.toml"), "environment": []},
        })
        self.assertEqual((row["name"], row["mode"], row["state"], row["scope"]),
                         ("~/.copilot/settings.json", "merge:shared", "differs", "common"))

    def test_undeployed_dotfiles_are_pending_bootstrap_work(self):
        dotfiles = [{"name": f"~/{state}", "state": state, "mode": "merge:x", "scope": "common", "config": ""}
                    for state in ("differs", "missing", "applied", "tracked", "orphaned")]
        rows = Client.dotfile_resources(dotfiles, [{"kind": "dotfile", "name": "~/missing"}])
        self.assertEqual([(row["kind"], row["name"], row["state"]) for row in rows],
                         [("dotfile", "~/differs", "pending")])

    def test_bootstrap_counts_missing_checkouts_but_not_local_edits(self):
        client = Client()
        url = "https://example.invalid/repo"
        repos = [
            {"path": str(client.home / name), "path_raw": f"~/{name}", "url": url,
             "origin": origin, "ref": ref, "current_ref": "main", "state": state, "reason": "local changes"}
            for name, origin, ref, state in (
                ("work", url, None, "dirty"),
                ("missing", None, None, "missing"),
                ("wrong-origin", "https://example.invalid/other", None, "dirty"),
                ("pinned", url, "v1", "dirty"),
                ("on-branch", url, "main", "dirty"),
            )
        ]
        plan = {"resources": [
            {"id": {"kind": "repo", "name": repo["path"]}, "action": action}
            for repo, action in zip(repos, ("unknown", "create", "unknown", "unknown", "unknown"))
        ]}
        rows = client.bootstrap_rows({"repos": repos}, plan, {
            ("repo", "~/work"): ("common", str(client.home / ".config/mise/config.toml")),
        })

        self.assertEqual([(row["name"], row["state"]) for row in rows], [
            ("~/work", "ok"), ("~/missing", "pending"),
            ("~/wrong-origin", "unknown"), ("~/pinned", "unknown"), ("~/on-branch", "ok"),
        ])
        self.assertEqual(rows[0]["scope"], "common")

    def test_profiles_come_from_mise_selected_configs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "etc").mkdir()
            common, profile, system = root / "config.toml", root / "config.train.toml", root / "etc/tools.toml"
            common.write_text('[tools]\nnode = "latest"\n')
            profile.write_text('[bootstrap.repos]\n"~/work" = {url = "https://example.invalid/repo"}\n')
            system.write_text('[tools]\nnode = {version = "latest", lazy = true}\namp = {version = "latest", lazy = true}\n')
            client = Client()
            client.system_dirs = (str(root / "etc") + "/",)
            client.json = lambda *args, **kwargs: [{"path": str(profile)}, {"path": str(common)}, {"path": str(system)}]
            configs, origins = client.sources()
            self.assertEqual(client.active_profiles, ["train"])
            self.assertEqual([item["scope"] for item in configs], ["train", "common"])
            self.assertEqual(origins[("tool", "node")][0], "common")
            self.assertEqual(origins[("repo", "~/work")][0], "train")
            rows = client.bootstrap_rows({"tools": [
                {"tool": "node", "state": "missing", "requested_version": "latest"},
                {"tool": "amp", "state": "missing", "requested_version": "latest"},
                {"tool": "undeclared", "state": "installed", "requested_version": "1"},
            ]}, {"resources": []}, origins)
            # node is declared by common config too, so it stays; amp exists only in the defaults.
            self.assertEqual([(row["name"], row["state"], row["scope"]) for row in rows],
                             [("node", "pending", "common"), ("undeclared", "ok", "")])
            self.assertNotIn("-E", client.command)


class SafetyTests(unittest.TestCase):
    def test_bounded_commands_report_timeout_overflow_and_failure(self):
        self.assertEqual(run([sys.executable, "-c", "print('ok')"])[0], "ok\n")
        with self.assertRaisesRegex(DashboardError, "timed out"):
            run([sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.1)
        with self.assertRaisesRegex(DashboardError, "safety limit"):
            run([sys.executable, "-c", f"print('x' * {MAX_OUTPUT + 1})"])
        with self.assertRaisesRegex(DashboardError, "failed"):
            run([sys.executable, "-c", "import sys; sys.exit('failed')"])

    def test_review_and_actions_reject_unknown_or_unsafe_arguments(self):
        client = Client()
        for kind, argument in (("checkpoint", "1; rm -rf ~"), ("checkpoint", "3 --exec=x"),
                               ("path-history", "--output=/tmp/x"), ("nope", None)):
            with self.subTest(kind=kind, argument=argument), self.assertRaises(DashboardError):
                client.review(kind, argument)
        with self.assertRaises(DashboardError):
            client.act("undo", "latest")
        with self.assertRaises(DashboardError):
            client.act("rm", None)

    def test_bootstrap_preview_groups_changes_reruns_and_unchanged_stages(self):
        preview = parse_preview(
            "mise WARN  odd config\nmise bootstrap: package plugins\nmise WARN  Plugin a already installed\n"
            "mise WARN  Use --force to install anyway\nmise bootstrap: system packages\n"
            "mise pacman: 1 package(s) already installed\nmise bootstrap: tools\n"
            "mise aqua:x/rg@13 \u21e2 would install\nmise [omarchy-plugin] would update a.b\n"
            "mise bootstrap: post-tools hooks\n"
            "sh -o errexit -c 'set -eu\necho hi'\nmise bootstrap: running `bootstrap` task\n[bootstrap] $ echo t\n")
        stages = {stage["title"]: stage for stage in preview["stages"]}
        self.assertEqual(list(stages), ["Package plugins", "System packages", "Tools",
                                        "Post-tools hooks", "Bootstrap task"])
        self.assertEqual(stages["Package plugins"]["same"], ["1 plugin already installed"])
        self.assertEqual(stages["System packages"]["same"], ["Pacman: 1 package already installed"])
        self.assertEqual((stages["Tools"]["status"], stages["Tools"]["changes"]), ("change", ["Install aqua:x/rg@13", "Update a.b · omarchy-plugin"]))
        self.assertEqual(stages["Post-tools hooks"]["commands"], ["set -eu\necho hi"])
        self.assertEqual(stages["Bootstrap task"]["status"], "runs")
        self.assertEqual(preview["totals"], {"change": 1, "runs": 2, "same": 2, "items": 2})
        self.assertEqual(preview["warnings"], ["odd config"])

    def test_bootstrap_preview_cache_is_keyed_on_plan_and_config(self):
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            client.state_dir = Path(directory)
            with patch.object(client, "json", return_value={}), \
                    patch.object(client, "call", return_value=("mise bootstrap: tools\n", "")):
                cached = client.preview()
            self.assertEqual(client.cached_preview(), cached)
            self.assertEqual(cached["fingerprint"], client.fingerprint({}, {}, {}))
            self.assertNotEqual(cached["fingerprint"], client.fingerprint({}, {"summary": {"create": 1}}, {}))
            client.config_digest.update(b"edited config")
            self.assertNotEqual(cached["fingerprint"], client.fingerprint({}, {}, {}))

    def test_checkpoints_compare_with_git_parent_or_operation_start(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo.git"
            env = {**os.environ, "GIT_DIR": str(repo), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

            def git(*args):
                return subprocess.run(["git", *args], env=env, check=True, capture_output=True,
                                      text=True).stdout.strip()

            git("init", "-q", "--bare", str(repo))
            commits = []
            for content in ("one", "two", "two", "two"):
                blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], env=env, input=content,
                                      check=True, capture_output=True, text=True).stdout.strip()
                tree = subprocess.run(["git", "mktree"], env=env, input=f"100644 blob {blob}\tfile\n",
                                      check=True, capture_output=True, text=True).stdout.strip()
                parent = ["-p", commits[-1]] if commits else []
                commits.append(git("commit-tree", tree, *parent, "-m", content))
            edit, rerun, apply = commits[1], commits[2], commits[3]
            client = Client()
            client._history_repo = repo
            bases = client.bases([{"commit": edit}, {"commit": rerun},
                                  {"commit": apply, "operation": {"before": commits[0]}}])
            self.assertEqual((bases[edit]["base"], bases[edit]["empty"]), (commits[0], False))
            self.assertEqual((bases[rerun]["base"], bases[rerun]["empty"]), (edit, True))
            self.assertEqual((bases[apply]["base"], bases[apply]["empty"]), (commits[0], False))

    def test_changed_bootstrap_preview_never_applies(self):
        client = Client()
        with tempfile.TemporaryDirectory() as directory, patch("subprocess.Popen") as apply, \
                patch.object(client, "json", return_value={}), patch.object(client, "call") as dry_run:
            client.state_dir = Path(directory)
            dry_run.return_value = ("mise bootstrap: tools\n", "")
            token = client.preview()["token"]
            dry_run.return_value = ("mise bootstrap: tools\nmise bootstrap: services\n", "")
            with self.assertRaisesRegex(DashboardError, "Review"):
                client.act("bootstrap", token)
        apply.assert_not_called()

    def test_prune_hooks_preview_named_removals_and_reject_changed_candidates(self):
        client = Client()
        command = "mise bootstrap packages prune --manager vicinae --yes"
        plan = {"resources": [
            {"id": {"kind": "hook", "name": f"final:{i}"}, "action": "run", "desired": text}
            for i, text in enumerate([command, command + " && something-else"])
        ]}
        candidate = "vicinae:store/example"

        def call(*args, **kwargs):
            if args == ("bootstrap", "--skip-dirty", "--dry-run"):
                return "mise bootstrap: final hooks\n", ""
            self.assertEqual(args, ("bootstrap", "packages", "prune", "--manager", "vicinae", "--dry-run"))
            return f"remove {candidate}@\n", ""

        with tempfile.TemporaryDirectory() as directory, patch("subprocess.Popen") as apply, \
                patch.object(client, "json", side_effect=lambda *a: plan if a[1] == "plan" else {}), \
                patch.object(client, "call", side_effect=call):
            client.state_dir = Path(directory)
            resources = client.bootstrap_rows({}, client.bootstrap_plan(), {})
            pending = [row for row in resources if row["state"] == "pending"]
            self.assertEqual([(row["name"], row["action"]) for row in pending], [(candidate, "remove")])
            preview = client.preview()
            self.assertEqual(preview["stages"][-1]["changes"], ["Remove " + candidate])
            self.assertEqual(preview["totals"]["items"], 1)
            candidate = "vicinae:store/different"
            with self.assertRaisesRegex(DashboardError, "Review"):
                client.act("bootstrap", preview["token"])
        apply.assert_not_called()

    def test_bootstrap_preview_and_apply_skip_dirty_checkouts(self):
        client = Client()
        client.state_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, client.state_dir)
        client.env.pop("SUDO_ASKPASS", None)
        with patch.object(client, "call", return_value=("", "")) as preview, \
                patch.object(client, "json", return_value={}), \
                patch("subprocess.Popen") as apply, contextlib.redirect_stderr(io.StringIO()) as progress:
            process = apply.return_value.__enter__.return_value
            process.stdout = io.StringIO("mise bootstrap: tools\nprivate output\n")
            process.wait.return_value = 0
            token = client.review("bootstrap")["token"]
            self.assertEqual(client.act("bootstrap", token)["state"], "succeeded")
        self.assertEqual(progress.getvalue(), "mise bootstrap: tools\n")
        self.assertEqual(len(preview.call_args_list), 2)
        for invocation in preview.call_args_list:
            self.assertEqual(invocation.args, ("bootstrap", "--skip-dirty", "--dry-run"))
        self.assertEqual(apply.call_args.args[0], client.command + ["bootstrap", "--skip-dirty"])
        self.assertEqual(apply.call_args.kwargs["stdin"], subprocess.DEVNULL)
        env = apply.call_args.kwargs["env"]
        self.assertEqual(env["SUDO_ASKPASS"], "/usr/bin/false")
        self.assertEqual(shutil.which("sudo", path=env["PATH"]), str(SCRIPT.resolve().parent / "polkit/sudo"))
        self.assertNotEqual(env["PATH"], client.env["PATH"])

    def test_bootstrap_package_elevation(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, body in [("omarchy-shell", "exit 0"), ("pkexec", 'printf "%s\\n" "$@"; exit 126')]:
                stub = Path(directory) / name
                stub.write_text("#!/bin/sh\n" + body + "\n")
                stub.chmod(0o700)
            env = {"PATH": f"{SCRIPT.resolve().parent}/polkit:{directory}"}
            for flags in [[], ["-A", "--"], ["-k"]]:
                result = subprocess.run(["sudo", *flags, "pacman", "-S", "--", "example"],
                                        env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 126)
                self.assertEqual(result.stdout.splitlines(), ["/usr/bin/pacman", "-S", "--", "example"])

    @unittest.skipUnless(shutil.which("mise"), "mise is required")
    def test_bootstrap_dispatches_noninteractive_pacman_and_aur_to_polkit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = Client()
            client.state_dir = client.home = root
            client.env = {"HOME": directory, "PATH": f"{directory}:/usr/bin",
                          "MISE_CONFIG_FILE": str(root / "config.toml"), "MISE_HISTORY_ENABLED": "false"}
            (root / "config.toml").touch()
            for name, body in {
                "pacman": """case $1 in
                    -Q) echo "error: package 'mise-fixture' was not found" >&2; exit 1 ;;
                    -Qm|-Qi) exit 0 ;;
                    -T) echo mise-fixture; exit 127 ;;
                    *) exit 1 ;;
                esac""",
                "yay": 'exec sudo pacman "$@"',
                "omarchy-shell": "exit 0",
                "pkexec": 'echo "$*" >> "$HOME/requests"; exit 126',
            }.items():
                (root / name).write_text("#!/bin/sh\n" + body + "\n")
                (root / name).chmod(0o700)
            with patch.object(client, "preview", return_value={"token": "ok"}), patch("subprocess.Popen") as proc:
                proc.return_value.__enter__.return_value.stdout = io.StringIO()
                client.bootstrap("ok")
                env = proc.call_args.kwargs["env"]
            for manager in ("pacman", "aur"):
                result = subprocess.run(["mise", "bootstrap", "packages", "apply", "--yes", f"{manager}:mise-fixture"],
                                        env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
            requests = (root / "requests").read_text().splitlines()
            self.assertEqual(len(requests), 2)
            for request in requests:
                self.assertTrue(request.startswith("/usr/bin/pacman -S "))
                self.assertIn("mise-fixture", request)

    def test_noninteractive_bootstrap_failure_is_reported_without_retry(self):
        client = Client()
        with tempfile.TemporaryDirectory() as directory, patch.object(client, "preview", return_value={"token": "ok"}):
            client.state_dir = Path(directory)
            client.env["SUDO_ASKPASS"] = "/existing/helper"
            client.command = [sys.executable, "-c", """
import os, sys
assert os.environ["SUDO_ASKPASS"] == "/usr/bin/false"
assert sys.stdin.read() == ""
print("mise ERROR cannot apply", file=sys.stderr)
sys.exit(1)
"""]
            result = client.act("bootstrap", "ok")
            self.assertEqual(client.env["SUDO_ASKPASS"], "/existing/helper")
            self.assertEqual(result["state"], "failed")
            self.assertEqual(result["message"], "mise ERROR cannot apply")
            self.assertEqual(json.loads((client.state_dir / "last-action.json").read_text()), result)


@unittest.skipUnless(shutil.which("mise") and shutil.which("git"), "mise and git are required")
class MiseFixtureTests(unittest.TestCase):
    """Two machines sharing an origin, driven through the real CLI."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="mise-dashboard-test-")
        self.root = Path(self.directory.name)
        config = self.root / ".config/mise"
        config.mkdir(parents=True)
        (config / "config.toml").write_text(
            '[dotfiles]\n"~/demo.txt" = {mode = "track"}\n"~/other.txt" = {mode = "track"}\n'
            '"~/clash.txt" = {mode = "track"}\n')
        for name, body in (("demo.txt", "line1\nline2\n"), ("other.txt", "a\n"), ("clash.txt", "base\n")):
            (self.root / name).write_text(body)
        home = str(self.root)
        self.env = {
            **os.environ, "HOME": home, "MISE_ENV": "", "MISE_YES": "1", "NO_COLOR": "1",
            "XDG_CONFIG_HOME": home + "/.config", "XDG_DATA_HOME": home + "/.local/share",
            "XDG_STATE_HOME": home + "/.local/state", "XDG_CACHE_HOME": home + "/.cache",
            "MISE_CONFIG_DIR": str(config), "MISE_GLOBAL_CONFIG_FILE": str(config / "config.toml"),
            "MISE_DATA_DIR": home + "/.local/share/mise", "MISE_STATE_DIR": home + "/.local/state/mise",
            "MISE_CACHE_DIR": home + "/.cache/mise", "MISE_SYSTEM_CONFIG_DIR": home + "/etc/mise",
            "PATH": os.environ["PATH"],
        }
        self.mise("dot", "save")
        self.command("git", "init", "--bare", self.root / "origin.git")
        self.mise("dot", "origin", "set", self.root / "origin.git", "--sync", "manual", "--yes")
        state = self.root / ".local/state/mise"
        shutil.copytree(state, self.root / "machine-a", symlinks=True)
        # The other machine changes two files and publishes them.
        self.write("demo.txt", 'line1\nCHANGED <img src="https://example.invalid/x">\nline3\n')
        self.write("clash.txt", "theirs\n")
        self.mise("dot", "save")
        self.mise("dot", "sync")
        shutil.rmtree(state)
        shutil.copytree(self.root / "machine-a", state, symlinks=True)
        self.write("demo.txt", "line1\nline2\n")
        self.write("clash.txt", "base\n")
        self.write("other.txt", "a\nlocal addition\n")
        self.mise("dot", "save")

    def tearDown(self):
        self.directory.cleanup()

    def write(self, name, text):
        (self.root / name).write_text(text)

    def read(self, name):
        return (self.root / name).read_text()

    def command(self, *args):
        result = subprocess.run([str(arg) for arg in args], cwd=self.root, env=self.env,
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result.stdout

    def mise(self, *args):
        return self.command("mise", *args)

    def dash(self, *args):
        result = subprocess.run([sys.executable, SCRIPT, *map(str, args)], env=self.env,
                                text=True, capture_output=True, timeout=120)
        return json.loads(result.stdout)

    def data(self, *args):
        result = self.dash(*args)
        self.assertTrue(result["ok"], result)
        return result["data"]

    def test_fetch_partitions_incoming_and_outgoing_without_writing(self):
        snapshot = self.data("fetch")
        changes = snapshot["changes"]
        self.assertIsNone(snapshot["fetch_error"])
        self.assertEqual(sorted(item["path"] for item in changes["incoming"]), ["~/clash.txt", "~/demo.txt"])
        self.assertEqual([item["path"] for item in changes["outgoing"]], ["~/other.txt"])
        self.assertEqual(changes["outgoing"][0]["additions"], 1)
        self.assertEqual(self.read("demo.txt"), "line1\nline2\n")

        review = self.data("review", "incoming")
        demo = next(item for item in review["files"] if item["path"] == "~/demo.txt")
        self.assertEqual(demo["action"], "write")
        self.assertIn({"t": "+", "s": 'CHANGED <img src="https://example.invalid/x">'}, demo["lines"])
        self.assertIn({"t": "-", "s": "line2"}, demo["lines"])
        outgoing = self.data("review", "outgoing")["files"][0]
        self.assertIn({"t": "+", "s": "local addition"}, outgoing["lines"])
        self.assertEqual(self.read("demo.txt"), "line1\nline2\n")

    def test_pull_requires_the_reviewed_set_and_can_be_undone(self):
        self.data("fetch")
        token = self.data("review", "incoming")["token"]
        stale = self.dash("act", "pull", json.dumps({"token": "stale"}))
        self.assertFalse(stale["ok"])
        self.assertIn("Review them again", stale["error"])
        self.assertEqual(self.read("demo.txt"), "line1\nline2\n")

        pulled = self.data("act", "pull", json.dumps({"token": token}))
        self.assertEqual(pulled["state"], "succeeded")
        self.assertIn("CHANGED", self.read("demo.txt"))
        self.assertEqual(self.data("snapshot")["last_action"]["action"], "pull")

        self.assertEqual(self.data("act", "undo", pulled["undo"])["state"], "succeeded")
        self.assertEqual(self.read("demo.txt"), "line1\nline2\n")

    def test_conflicts_block_pull_and_resolve_with_every_side_chosen(self):
        self.write("clash.txt", "mine\n")
        self.mise("dot", "save")
        snapshot = self.data("fetch")
        self.assertEqual(snapshot["changes"]["incoming"][0]["action"], "held")
        self.assertEqual(snapshot["changes"]["conflicts"][0]["path"], "~/clash.txt")
        self.assertNotIn("~/clash.txt", [item["path"] for item in snapshot["changes"]["incoming"]])
        token = self.data("review", "conflicts")["token"]
        self.assertFalse(self.dash("act", "pull", json.dumps({"token": token}))["ok"])

        (conflict,) = self.data("review", "conflicts")["files"]
        self.assertEqual(conflict["path"], "~/clash.txt")
        self.assertIn({"t": "-", "s": "mine"}, conflict["lines"])

        wrong = self.dash("act", "resolve", json.dumps({"token": token, "choices": {}}))
        self.assertFalse(wrong["ok"])
        resolved = self.data("act", "resolve", json.dumps(
            {"token": token, "choices": {"~/clash.txt": "local"}}))
        self.assertEqual(resolved["state"], "succeeded")
        self.assertEqual(self.read("clash.txt"), "mine\n")
        self.assertIn("CHANGED", self.read("demo.txt"))

    def test_publish_is_verified_and_waits_for_incoming_changes(self):
        self.data("fetch")
        held = self.data("act", "publish")
        self.assertEqual((held["state"], held["message"]), ("failed", "Pull incoming changes first"))
        self.data("act", "pull", json.dumps({"token": self.data("review", "incoming")["token"]}))
        self.assertEqual(self.data("act", "publish")["state"], "succeeded")
        self.assertEqual(self.data("snapshot")["changes"]["outgoing"], [])


if __name__ == "__main__":
    unittest.main()
