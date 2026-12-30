#!/usr/bin/env python3
"""Bounded adapter between the Omarchy panel and mise.

State is read through mise's JSON interfaces and read-only git plumbing on
mise's local history repository. Files change only through the explicit pull,
publish, undo, and bootstrap actions the user confirms.
"""

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import time
import tomllib

MAX_OUTPUT = 4 * 1024 * 1024
MAX_ROWS = 3000
MAX_FILES = 200
MAX_FILE_LINES = 600
MAX_TOTAL_LINES = 4000
MAX_LINE = 500
MAX_LOG_LINES = 1500
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
SCOPE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
OK_STATES = ("applied", "tracked", "absent", "not_on_this_machine", "installed",
             "available", "present", "running", "set", "enabled", "current")


class DashboardError(Exception):
    pass


def clean(value, limit=12000):
    value = ANSI.sub("", str(value))
    return "".join(c for c in value if c in "\n\t" or ord(c) >= 32)[:limit]


def rows(value, name):
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise DashboardError(f"Invalid or oversized {name} list")
    return value


def sanitize(value, depth=0):
    if depth > 16:
        raise DashboardError("Mise response nesting exceeded the safety limit")
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, list):
        return [sanitize(item, depth + 1) for item in rows(value, "response")]
    if isinstance(value, dict):
        if len(value) > MAX_ROWS:
            raise DashboardError("Mise response object exceeded the safety limit")
        return {clean(key, 2048): sanitize(item, depth + 1) for key, item in value.items()}
    return value


def run(command, *, env=None, timeout=60, cwd=None, merge=False):
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge else subprocess.PIPE,
        cwd=cwd, env=env, stdin=subprocess.DEVNULL, start_new_session=True,
    ) as process:
        output = [bytearray(), bytearray()]
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ, 0)
                if process.stderr is not None:
                    selector.register(process.stderr, selectors.EVENT_READ, 1)
                while selector.get_map():
                    if time.monotonic() >= deadline:
                        raise DashboardError(f"{command[0]} timed out after {timeout}s")
                    for key, _ in selector.select(0.2):
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        output[key.data].extend(chunk)
                        if sum(map(len, output)) > MAX_OUTPUT:
                            raise DashboardError("Command output exceeded the 4 MiB safety limit")
                process.wait(timeout=max(0.01, deadline - time.monotonic()))
        except (DashboardError, subprocess.TimeoutExpired):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise
        stdout, stderr = (part.decode("utf-8", errors="replace") for part in output)
        if process.returncode:
            raise DashboardError(clean(stderr.strip() or stdout.strip()
                                       or f"{command[0]} exited with {process.returncode}"))
        return stdout, stderr


def sync_warning(sync, interval, checked_at):
    if not sync.get("origin") or sync.get("mode") not in ("sync", "fetch-only"):
        return None
    if (sync.get("consecutive_failures") or 0) >= 2:
        return "failed"
    if not sync.get("last_fetch"):
        return None
    fetched = datetime.datetime.fromisoformat(sync["last_fetch"])
    age = (datetime.datetime.fromisoformat(checked_at) - fetched).total_seconds()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhd])", interval or "")
    seconds = float(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]] if match else 900
    if not seconds or age <= seconds:
        return None

    # Lock contention happens before mise can write sync.last_error.
    with contextlib.suppress(DashboardError, OSError, subprocess.TimeoutExpired):
        output, _ = run(["journalctl", "--user", "-u", "dev.mise.mise-history.service",
                         "--since", f"@{int(fetched.timestamp()) + 1}", "--no-pager", "-o", "cat",
                         "-n", "2", "-g", "^mise history watch: (could not synchronize:|synchronized:)"],
                        timeout=2)
        events = output.splitlines()
        if len(events) == 2 and all(line.startswith("mise history watch: could not synchronize:") for line in events):
            return "locked" if all("another setup sync or pull is running" in line for line in events) else "failed"
    return "stale" if age >= max(1800, 3 * seconds) else None


def conflict_entries(sync):
    """mise reports each conflict as [path, reason]."""
    result = []
    for item in rows((sync or {}).get("conflicts") or [], "conflicts"):
        if isinstance(item, list) and item:
            result.append({"path": str(item[0]), "reason": str(item[1]) if len(item) > 1 else ""})
        elif isinstance(item, dict):
            result.append({"path": str(item.get("path", "")), "reason": str(item.get("reason", ""))})
        else:
            result.append({"path": str(item), "reason": ""})
    return result


def first_line(text):
    lines = [line.strip() for line in str(text).splitlines() if line.strip()]
    # mise prefixes failures with "mise ERROR"; the version footer is noise.
    lines = [line for line in lines if not line.startswith("mise ERROR Version")
             and "MISE_VERBOSE" not in line]
    return re.sub(r"^mise (ERROR|WARN)\s*", "", lines[0]) if lines else ""


def parse_patch(text, display=None):
    """Split a git-format patch into per-file records the panel can render."""
    files, notes = [], []
    current = None
    header = False
    total = 0
    hidden = 0
    reason = ""

    def start(path):
        nonlocal current, header, hidden
        header = True
        shown = display(path) if display else (path, "")
        if shown is None:
            hidden += 1
            current = {"skip": True}
            return
        if len(files) >= MAX_FILES:
            current = {"skip": True}
            return
        current = {"path": shown[0], "scope": shown[1], "repo_path": path, "status": "modified",
                   "additions": 0, "deletions": 0, "binary": False, "lines": [], "omitted": 0,
                   "reason": reason}
        files.append(current)

    for raw in str(text).splitlines():
        line = clean(raw, MAX_LINE * 4)
        conflict = re.match(r"Conflict: (~/.*) \((.*)\)$", line)
        if conflict:
            reason = conflict.group(2)
            continue
        # `mise dot conflicts` labels both sides with the live path.
        match = re.match(r"diff --git a(~/.*) \(local\) b~/.* \(remote\)$", line) \
            or re.match(r"diff --git a/(.*) b/(.*)$", line)
        if match:
            start(match.group(match.lastindex))
            reason = ""
            continue
        if current is None:
            if line.startswith("--- "):
                start(re.sub(r"^--- (a/)?", "", line).split("\t")[0])
            elif line.strip():
                notes.append(first_line(line) or line.strip())
            continue
        if header and not line.startswith("@@"):
            if current.get("skip"):
                continue
            if line.startswith("new file mode"):
                current["status"] = "added"
            elif line.startswith("deleted file mode"):
                current["status"] = "deleted"
            elif line.startswith("Binary files"):
                current["binary"] = True
            continue
        header = False
        if current.get("skip"):
            continue
        kind = line[:1] if line[:1] in "+-@\\" else " "
        if kind == "+":
            current["additions"] += 1
        elif kind == "-":
            current["deletions"] += 1
        if len(current["lines"]) >= MAX_FILE_LINES or total >= MAX_TOTAL_LINES:
            current["omitted"] += 1
            continue
        body = line if kind == "@" else line[1:]
        if len(body) > MAX_LINE:
            body = body[:MAX_LINE] + "…"
        current["lines"].append({"t": kind, "s": body})
        total += 1
    return {"files": files, "notes": notes[:20], "hidden": hidden}


def parse_log(text):
    lines = []
    script = False
    for raw in clean(text, MAX_OUTPUT).splitlines()[:MAX_LOG_LINES]:
        stripped = raw.strip()
        # A multi-line hook prints as one quoted `sh -c` script; keep it together.
        if script:
            body = stripped[:-1] if stripped.endswith("'") else stripped
            if body:
                lines.append({"t": "script", "s": raw.rstrip().rstrip("'")})
            script = not stripped.endswith("'")
            continue
        if stripped.startswith("sh -o errexit -c '") and not stripped.endswith("'"):
            script = True
            body = stripped[len("sh -o errexit -c '"):]
            if body:
                lines.append({"t": "script", "s": body})
            continue
        if not stripped:
            continue
        stage = re.match(r"mise bootstrap: (.+)$", stripped)
        wrapped = re.match(r"sh -o errexit -c '(.*)'$", stripped)
        task = re.match(r"\[[^\]]+\] \$ (.*)$", stripped)
        if stage:
            lines.append({"t": "stage", "s": stage.group(1).replace("`", "")})
        elif re.search(r"already|all (files|tools) are|no changes|up to date", stripped):
            lines.append({"t": "ok", "s": re.sub(r"^mise ", "", stripped)})
        elif wrapped or task or stripped.startswith("$ "):
            command = (wrapped or task).group(1) if (wrapped or task) else stripped[2:]
            lines.append({"t": "run", "s": command})
        else:
            lines.append({"t": "info", "s": re.sub(r"^mise ", "", stripped)})
    return lines


PREVIEW_VERSION = 3
PRUNE_HOOK = re.compile(r"mise bootstrap packages prune --manager ([a-z0-9][a-z0-9_-]*) --yes")
CHANGE = re.compile(r"\[dry-run\]|\bdry run\b.*\bwould\b|\bwould (install|update|remove|start|stop|enable|"
                    r"disable|create|clone|link|apply|set|restart|change|delete|write|uninstall)\b", re.I)
SAME = re.compile(r"\balready\b|\ball (files|tools|edits) are\b|\bno changes\b|\bup to date\b|"
                  r"\bnothing to (do|change)\b|\bwould keep\b|\bnot checked: dry run\b", re.I)
RUNS = re.compile(r"\bhook|\btask\b", re.I)


def plural(text):
    """Turn mise's `3 package(s)` into `3 packages` / `1 package`."""
    return re.sub(r"\b(\d+) (\w+)\(s\)",
                  lambda m: f"{m.group(1)} {m.group(2)}{'' if m.group(1) == '1' else 's'}", text)


def parse_preview(text, removals=()):
    """Group a `mise bootstrap --dry-run` log into stages a person can scan.

    Each stage is `change` (something would be installed or updated), `runs`
    (hooks and tasks that execute on every bootstrap), or `same`.
    """
    stages = []
    warnings = []
    current = None
    plugins = 0

    def stage(title):
        nonlocal current, plugins
        finish()
        current = {"title": title, "status": "same", "changes": [], "same": [], "commands": [], "notes": []}
        stages.append(current)
        plugins = 0

    def finish():
        if current is not None and plugins:
            current["same"].insert(0, f"{plugins} plugin{'' if plugins == 1 else 's'} already installed")

    for line in parse_log(text):
        kind, body = line["t"], line["s"]
        if kind == "stage":
            title = re.sub(r"^running (.+)$", r"\1", body)
            stage(title[:1].upper() + title[1:])
            continue
        if current is None:
            stage("Preparing")
        if kind in ("run", "script"):
            if kind == "script" and current["commands"] and current.get("_open"):
                current["commands"][-1] += "\n" + body
            else:
                current["commands"].append(body)
            current["_open"] = kind == "script"
            continue
        current["_open"] = False
        warning = re.match(r"^(?:mise\s+)?WARN\s+", body)
        body = re.sub(r"^(?:mise\s+)?(?:WARN|INFO)\s+", "", body).strip()
        if re.search(r"use --force", body, re.I):
            continue
        if re.fullmatch(r"Plugin \S+ already installed", body):
            plugins += 1
            continue
        if warning:
            if body not in warnings:
                warnings.append(body)
            continue
        source = re.match(r"\[([^\]]+)\]\s+would (\w+)\s+(.+)$", body)
        if source:
            current["changes"].append(f"{source.group(2).capitalize()} {source.group(3)} · {source.group(1)}")
            continue
        arrow = re.match(r"(.+?)\s*⇢\s*would (\w+)\s*(.*)$", body)
        if arrow:
            body = f"{arrow.group(2).capitalize()} {arrow.group(1)} {arrow.group(3)}".strip()
            current["changes"].append(body)
            continue
        body = plural(re.sub(r"^\[dry-run\]\s*", "", body)).strip()
        label = re.match(r"([\w .-]+?):\s+(.+)$", body)
        if label and label.group(1).split()[-1].rstrip("s") in label.group(2):
            body = label.group(2)[:1].upper() + label.group(2)[1:]
        if CHANGE.search(line["s"]) and not SAME.search(body):
            current["changes"].append(re.sub(r"^\s*dry run\s*-\s*", "", body, flags=re.I))
        elif kind == "ok" or SAME.search(body):
            current["same"].append(re.sub(r"^\s*dry run\s*-\s*", "", body, flags=re.I))
        else:
            current["notes"].append(body)
    finish()
    stages = [item for item in stages if item["title"] != "Preparing"
              or any(item[key] for key in ("changes", "same", "commands", "notes"))]
    if removals:
        stages.append({"title": "Package removals", "changes": ["Remove " + name for name in removals],
                       "commands": [], "notes": [], "same": [], "removal": True})
    for item in stages:
        item.pop("_open", None)
        for key in ("changes", "same", "notes"):
            item[key] = [text[:1].upper() + text[1:] for text in item[key]]
        if not item.get("removal"):
            item["changes"] = item["changes"][:200]
        item["commands"] = item["commands"][:50]
        if item["changes"]:
            item["status"] = "change"
        elif item["commands"] or (RUNS.search(item["title"]) and item["notes"]):
            item["status"] = "runs"
    totals = {status: sum(1 for item in stages if item["status"] == status)
              for status in ("change", "runs", "same")}
    totals["items"] = sum(len(item["changes"]) for item in stages)
    return {"stages": stages, "totals": totals, "warnings": warnings[:20]}


class Client:
    def __init__(self):
        self.home = Path.home()
        self.env = {**os.environ, "NO_COLOR": "1", "CLICOLOR": "0", "MISE_COLOR": "0",
                    "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat"}
        self.command = ["mise", "-C", str(self.home)]
        self.active_profiles = []
        self.lazy_tools = set()
        self.has_omarchy_settings = False
        self.config_digest = hashlib.sha256()
        # Package-managed defaults (Omarchy's /etc/mise/conf.d) load for precedence but stay hidden.
        self.system_dirs = ("/etc/",)
        self.state_dir = Path(self.env.get("XDG_STATE_HOME", self.home / ".local/state")) / "omarchy-mise"

    def call(self, *args, timeout=60, merge=False):
        return run(self.command + [str(arg) for arg in args], env=self.env, timeout=timeout,
                   cwd=self.home, merge=merge)

    def json(self, *args, timeout=60):
        raw, _ = self.call(*args, timeout=timeout)
        try:
            return sanitize(json.loads(raw))
        except json.JSONDecodeError as error:
            raise DashboardError(f"Invalid JSON from mise: {error}") from error

    def tilde(self, path):
        path = str(path)
        home = str(self.home)
        return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path

    def scope(self, config):
        name = Path(config).name
        if name.endswith(".local.toml"):
            return "local"
        match = re.fullmatch(r"(?:config|mise)\.([A-Za-z0-9_-]+)\.toml", name)
        if match:
            return match.group(1)
        if str(config).startswith(self.system_dirs):
            return "system"
        return "common"

    def applies_here(self, scope):
        return scope in ("common", "local", "system") or scope in self.active_profiles

    def repo_display(self, repo_path):
        """Map a history-repository path to the live path and its scope."""
        if str(repo_path).startswith("~/"):
            return str(repo_path), ""
        top, _, rest = str(repo_path).partition("/")
        if not rest or top.startswith(".mise-history"):
            return None
        if top == "home":
            return "~/" + rest, "common"
        if top.startswith("home@") and SCOPE_NAME.fullmatch(top[5:]):
            return "~/" + rest, top[5:]
        if top == "config":
            return "~/.config/mise/" + rest, self.scope(rest)
        return repo_path, "other"

    # Configuration and bootstrap ------------------------------------------------

    def sources(self):
        self.config_digest = hashlib.sha256()
        entries = rows(self.json("config", "ls", "--json"), "config")
        declarations = {}
        configs = []
        # mise lists the highest precedence first, which is what wins a declaration.
        for entry in entries:
            path = Path(entry["path"])
            if path.stat().st_size > MAX_OUTPUT:
                raise DashboardError(f"Config too large: {path}")
            raw = path.read_bytes()
            self.config_digest.update(str(path).encode() + b"\0" + raw + b"\0")
            config = tomllib.loads(raw.decode())
            scope = self.scope(str(path))
            if scope not in ("common", "local", "system") and scope not in self.active_profiles:
                self.active_profiles.append(scope)
            bootstrap = config.get("bootstrap", {})
            settings = bootstrap.get("settings", {}).get("omarchy", {})
            if settings:
                self.has_omarchy_settings = True
            tables = {
                "setting": {f"{group}.{key}": value for group, values in settings.items()
                            for key, value in values.items()},
                "tool": config.get("tools", {}),
                "repo": bootstrap.get("repos", {}),
                "package": bootstrap.get("packages", {}),
                "service": bootstrap.get("services", {}),
                "hook": bootstrap.get("hooks", {}),
                "dotfile": config.get("dotfiles", {}),
            }
            counts = {kind: len(table) for kind, table in tables.items() if isinstance(table, dict) and table}
            if "bootstrap" in config.get("tasks", {}):
                counts["task"] = 1
                declarations.setdefault(("task", "bootstrap"), (scope, str(path)))
            if scope != "system":
                configs.append({"name": self.tilde(path), "scope": scope, "counts": counts})
            for kind, table in tables.items():
                if not isinstance(table, dict):
                    continue
                for name, spec in table.items():
                    if kind == "tool" and (kind, name) not in declarations \
                            and isinstance(spec, dict) and spec.get("lazy") is True:
                        self.lazy_tools.add(name)
                    declarations.setdefault((kind, self.tilde(name) if kind == "repo" else name),
                                            (scope, str(path)))
        return configs, declarations

    @staticmethod
    def plugin_key(source):
        source = source.strip().lower()
        if re.fullmatch(r"[\w.-]+/[\w.-]+", source):
            source = "github.com/" + source
        source = re.sub(r"^[a-z][a-z0-9+.-]*://", "", source)
        source = re.sub(r"^[^@/]*@", "", source)
        source = re.sub(r"^([^/:]+):(?!\d)", r"\1/", source)
        return re.sub(r"(\.git)?/*$", "", source)

    def omarchy_plugins(self):
        """Maps each installed Omarchy plugin's normalized origin to its short revision."""
        result = {}
        for path in sorted((self.home / ".config/omarchy/plugins").glob("*/.git")):
            try:
                origin = run(["git", "-C", str(path.parent), "remote", "get-url", "origin"],
                             env=self.env, timeout=5)[0].strip()
                revision = run(["git", "-C", str(path.parent), "rev-parse", "--short", "HEAD"],
                               env=self.env, timeout=5)[0].strip()
            except DashboardError:
                continue
            result[self.plugin_key(origin)] = revision
        return result

    def herdr_mod_revision(self, package):
        """The short revision of a herdr package's mod checkout, named as the plugin names it."""
        source, _, folder = package.partition("#")
        folder = folder or re.sub(r"^herdr-", "", re.sub(r"(\.git)?/*$", "", source).rsplit("/", 1)[-1].rsplit(":", 1)[-1])
        home = Path(self.env.get("HERDR_APP_HOME") or self.home / ".config/herdr-app")
        checkout = home / "mods" / folder
        if not folder or folder.startswith(".") or not (checkout / ".git").is_dir():
            return None
        try:
            return run(["git", "-C", str(checkout), "rev-parse", "--short", "HEAD"],
                       env=self.env, timeout=5)[0].strip() or None
        except DashboardError:
            return None

    def vicinae_revision(self, package):
        parts = package.split("/")
        if len(parts) != 3 or not re.fullmatch(r"[\w-][\w.-]*", parts[-1]):
            return None
        data = Path(self.env.get("XDG_DATA_HOME") or self.home / ".local/share")
        bundle = data / "vicinae/extensions" / parts[-1]
        try:
            if bundle.is_symlink() or (bundle / ".mise-vicinae").read_text().rstrip() != package:
                return None
            tree = bundle / ".mise-vicinae-tree"
            return tree.read_text()[:7] if tree.is_file() else "unversioned"
        except OSError:
            return None

    def omarchy_settings(self):
        if not self.has_omarchy_settings:
            return []
        return rows(self.json("bootstrap", "settings", "status", "omarchy", "--json"), "Omarchy settings")

    def bootstrap_plan(self):
        """Expand explicit prune hooks without ever executing a configured shell command."""
        plan = self.json("bootstrap", "plan", "--json")
        managers = []
        for item in rows(plan.get("resources", []), "bootstrap resources"):
            if item["id"]["kind"] != "hook" or item["action"] != "run":
                continue
            match = PRUNE_HOOK.fullmatch(item.get("desired", ""))
            if match and match[1] not in managers:
                managers.append(match[1])
        removals = []
        for manager in managers:
            output, _ = self.call("bootstrap", "packages", "prune", "--manager", manager, "--dry-run")
            for line in output.splitlines():
                if not line.startswith(f"remove {manager}:") or not line.isprintable() or len(line) > 2048:
                    raise DashboardError(f"Unexpected prune preview for {manager}; review in a terminal")
                removals.append(line.removeprefix("remove ").removesuffix("@"))
        if removals:
            plan["removals"] = sorted(rows(removals, "package removals"))
        return plan

    def bootstrap_rows(self, status, plan, declarations):
        result = []
        installed_plugins = None
        seen = set()
        repos = {self.tilde(item["path"]): item
                 for item in rows(status.get("repos", []), "repositories")}

        def append(kind, name, current, desired, action, scope=None, config=None):
            source_kind = "service" if kind in ("user_services", "services") else kind
            source = declarations.get((source_kind, name))
            if source:
                scope, config = source
            action = clean(action, 100)
            state = ("ok" if action == "noop"
                     else "always" if source_kind == "hook" and action == "run"
                     else action if action in ("on-demand", "always")
                     else "unknown" if action == "unknown" else "pending")
            seen.add((source_kind, name))
            result.append({
                "kind": source_kind, "name": clean(name, 2048),
                "current": clean(current, 2048), "desired": clean(desired, 2048),
                "action": action, "state": state, "scope": scope or "",
                "config": self.tilde(clean(config or "", 2048)),
            })

        def append_repo(name, item, planned=None):
            name = self.tilde(item.get("path_raw") or name)
            current = item.get("current_ref") or item.get("reason", "")
            desired = item.get("ref") or item.get("url", "")
            state = item["state"]
            action = planned["action"] if planned else ("noop" if state == "current" else state)
            # A checkout at the declared origin and ref already meets bootstrap's goal; mise never manages its edits.
            if (state == "dirty" and item.get("ref") in (None, "", item.get("current_ref")) and item.get("url")
                    and item.get("origin") == item["url"] and action in ("dirty", "unknown", "noop")):
                append("repo", name, "present (local edits)", desired, "noop")
            elif planned:
                append("repo", name, planned.get("current", current), planned.get("desired", desired), action)
            else:
                append("repo", name, current, desired, action)

        for name in plan.get("removals", []):
            append("package", name, "installed", "absent", "remove")
        for item in status.get("omarchy_settings", []):
            state = item["state"]
            action = "noop" if state == "set" else "unknown" if state in ("unknown", "error", "unavailable") else "set"
            append("setting", item["key"], item["current"] if item.get("current") is not None else "",
                   item["value"], action)
        for item in rows(plan.get("resources"), "bootstrap resources"):
            identity = item["id"]
            kind, name = identity["kind"], identity["name"]
            if kind == "repo":
                name = self.tilde(name)
                repo = repos.pop(name, None)
                if repo is not None:
                    append_repo(name, repo, item)
                    continue
            current, desired, action = item.get("current", ""), item.get("desired", ""), item["action"]
            # Package providers report outdated installations as missing.
            if kind == "package" and current == "missing":
                revision = None
                manager, _, package = name.partition(":")
                if manager == "omarchy-plugin":
                    if installed_plugins is None:
                        installed_plugins = self.omarchy_plugins()
                    revision = installed_plugins.get(self.plugin_key(package))
                elif manager == "herdr":
                    revision = self.herdr_mod_revision(package)
                elif manager == "vicinae":
                    revision = self.vicinae_revision(package)
                if revision is not None:
                    current, desired, action = revision, "latest", "update"
            append(kind, name, current, desired, action)
        for name, item in repos.items():
            append_repo(name, item)
        for item in rows(status.get("tools", []), "tools"):
            append("tool", item["tool"], item.get("resolved_version") or item["state"],
                   item.get("requested_version", ""),
                   "noop" if item["state"] == "installed"
                   else "on-demand" if item["tool"] in self.lazy_tools else item["state"])
        for (kind, name), (scope, config) in declarations.items():
            if kind in ("hook", "task"):
                append(kind, name, "", "", "always", scope, config)
        for section in ("accounts", "files", "services", "user_services", "firewall",
                        "compose", "mise_shell_activate", "plugin_deps", "secrets"):
            values = status.get(section, [])
            if not isinstance(values, list):
                continue
            for item in rows(values, section):
                name = item.get("name", item.get("path", item.get("key", section)))
                kind = "service" if section in ("services", "user_services") else section
                if (kind, name) in seen:
                    continue
                state = item.get("state", item.get("current", "unknown"))
                append(kind, name, state, item.get("desired", ""),
                       item.get("action") or ("noop" if state in OK_STATES else state))
        systemd = status.get("systemd", {})
        if isinstance(systemd, dict):
            for item in rows(systemd.get("units", []), "systemd units"):
                state = item.get("state", item.get("current", "unknown"))
                append("systemd", item.get("name", "unit"), state, item.get("desired", ""),
                       item.get("action") or ("noop" if state in OK_STATES else state))
        shell = status.get("login_shell")
        if isinstance(shell, dict):
            append("login_shell", "login shell", shell.get("current", ""),
                   shell.get("desired", ""), shell.get("action", "unknown"))
        return rows([row for row in result if row["scope"] != "system"], "dashboard resources")

    # History repository -----------------------------------------------------------

    def git(self, repo, *args, timeout=30):
        env = {**self.env, "GIT_DIR": str(repo), "GIT_LITERAL_PATHSPECS": "1",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "LC_ALL": "C"}
        return run(["git", "--no-pager", "-c", "core.quotepath=off", *args],
                   env=env, timeout=timeout)[0]

    def history_refs(self, history):
        repo_value = (history or {}).get("history_repo")
        if not repo_value:
            return None
        repo = Path(os.path.expanduser(repo_value))
        if not repo.is_dir():
            return None
        refs = self.git(repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").split()
        try:
            local = self.git(repo, "symbolic-ref", "-q", "HEAD").strip()
        except DashboardError:
            local = ""
        if local not in refs:
            local = "refs/heads/main" if "refs/heads/main" in refs else ""
        branch = ((history.get("sync") or {}).get("branch")) or ""
        remotes = [ref for ref in refs if ref.startswith("refs/remotes/origin/")]
        remote = next((ref for ref in (f"refs/remotes/origin/{branch}", "refs/remotes/origin/setup")
                       if ref in remotes), remotes[0] if len(remotes) == 1 else "")
        if not local or not remote:
            return None
        local_id, remote_id = self.git(repo, "rev-parse", local, remote).split()
        return repo, local_id, remote_id

    def tree_changes(self, refs):
        repo, local, remote = refs
        names = self.git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                         "--name-status", "-z", local, remote).split("\0")
        statuses = {}
        for index in range(0, len(names) - 1, 2):
            if names[index]:
                statuses[names[index + 1]] = names[index][:1]
        counts = {}
        for record in self.git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                               "--numstat", "-z", local, remote).split("\0"):
            parts = record.split("\t", 2)
            if len(parts) == 3:
                counts[parts[2]] = (parts[0], parts[1])
        changes = []
        for repo_path, letter in list(statuses.items())[:MAX_FILES * 4]:
            shown = self.repo_display(repo_path)
            if shown is None:
                continue
            added, deleted = counts.get(repo_path, ("-", "-"))
            changes.append({"repo_path": repo_path, "path": shown[0], "scope": shown[1],
                            "status": {"A": "added", "D": "deleted"}.get(letter, "modified"),
                            "additions": int(added) if added.isdigit() else 0,
                            "deletions": int(deleted) if deleted.isdigit() else 0,
                            "binary": added == "-"})
        return changes

    def pull_plan(self, history, refs):
        sync = (history or {}).get("sync") or {}
        paths = []
        if sync.get("origin") or refs:
            paths = rows(self.json("dot", "pull", "--dry-run", "--json")["paths"], "pull plan")
        plan = {}
        for item in paths:
            path = self.tilde(item["path"])
            action = item["action"]
            if action not in ("write", "create", "delete", "permissions", "held", "skipped", "keep"):
                raise DashboardError(f"Unsupported pull action: {action}")
            plan[path] = {"action": action, "reason": item.get("reason") or "",
                          "conflict": item.get("conflict") or "", "group": item.get("group") or ""}
        # Bind confirmation to the reviewed revisions, not just the names of changed files.
        inputs = [refs[1:] if refs else None, plan, sync.get("pending_applications"), sync.get("conflicts")]
        token = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        return plan, token

    def sync_changes(self, history, refs):
        """Partition what differs from origin into incoming, outgoing, and other profiles."""
        sync = (history or {}).get("sync") or {}
        pending_raw = [str(item) for item in rows(sync.get("pending_applications") or [], "pending")]
        plan, token = self.pull_plan(history, refs)
        entries = conflict_entries(sync)
        for entry in entries:
            entry["path"] = self.tilde(entry["path"])
            detail = plan.get(entry["path"], {})
            entry["reason"] = detail.get("conflict") or entry["reason"]
        conflicts = {item["path"] for item in entries}
        result = {"available": False, "incoming": [], "outgoing": [], "other": [], "token": token,
                  "conflicts": entries,
                  "notes": [item for item in pending_raw if not item.startswith(("~/", "/"))]}
        changes = self.tree_changes(refs) if refs else []
        result["available"] = refs is not None
        incoming = {}
        for change in changes:
            path = change["path"]
            if not self.applies_here(change["scope"]) and change["repo_path"] != plan.get(path, {}).get("group"):
                result["other"].append(change)
            elif path in conflicts:
                continue
            elif path in plan:
                incoming[path] = change
            else:
                # The tree diff runs local -> origin; outgoing reads the other way.
                change = dict(change, additions=change["deletions"], deletions=change["additions"],
                              status={"added": "deleted", "deleted": "added"}.get(change["status"], "modified"))
                result["outgoing"].append(change)
        for path, detail in plan.items():
            if path in conflicts:
                continue
            change = incoming.get(path, {"repo_path": "", "path": path, "scope": "common",
                                         "status": "modified", "additions": 0, "deletions": 0, "binary": False})
            result["incoming"].append(dict(change, **detail))
        if len(result["incoming"]) > MAX_FILES:
            raise DashboardError("Too many incoming paths to review safely in the panel")
        for key in ("incoming", "outgoing", "other"):
            result[key] = result[key][:MAX_FILES]
        return result

    # Snapshot -----------------------------------------------------------------------

    def snapshot_changes(self, dot, refs, *, fresh=False):
        """Only snapshots may reuse a comparison: even a dry-run pull takes sync.lock."""
        history = dot.get("history") or {}
        if not refs:
            return self.sync_changes(history, refs)
        state = {key: history.get(key) for key in (
            "history_repo", "latest", "unsaved", "pending_operations", "unavailable")}
        sync = history.get("sync") or {}
        state["sync"] = {key: sync.get(key) for key in (
            "origin", "branch", "mode", "pending_applications", "conflicts",
            "declarations_changed", "last_apply", "application_failure", "validation_error")}
        fingerprint = self.fingerprint(state, list(refs[1:]), dot)
        path = self.state_dir / "pull-preview.json"
        if not fresh:
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError, DashboardError):
                if path.stat().st_size <= MAX_OUTPUT:
                    cached = sanitize(json.loads(path.read_text()))
                    if cached["fingerprint"] == fingerprint:
                        return cached["changes"]

        changes = self.sync_changes(history, refs)
        with contextlib.suppress(OSError):
            self.save_preview("pull-preview", {"fingerprint": fingerprint, "changes": changes})
        return changes

    def dotfile_row(self, item, unsaved=()):
        origin = item.get("origin") or {}
        config = origin.get("config", "")
        environments = origin.get("environment") or []
        # Whole-file entries name a `target` or `file`; partial edits such as merges name a `path`.
        name = clean(item.get("target") or item.get("file") or item.get("path") or "", 2048)
        return {
            "name": name,
            "state": clean(item.get("state", "unknown"), 100),
            "mode": clean(item.get("mode") or item.get("edit") or "edit", 100),
            "scope": ",".join(environments) if environments else self.scope(config),
            "config": self.tilde(clean(config, 2048)),
            "files": item.get("nested") or 0,
            "directory": name.startswith("~/") and (self.home / name[2:]).is_dir(),
            "unsaved": bool(name) and any(path == name or path.startswith(name.rstrip("/") + "/")
                                          for path in unsaved),
        }

    @staticmethod
    def dotfile_resources(dotfiles, resources):
        """Bootstrap's dotfile stages fix entries out of their desired state; its plan omits them."""
        listed = {(row["kind"], row["name"]) for row in resources}
        return [{"kind": "dotfile", "name": item["name"], "current": item["state"],
                 "desired": item["mode"], "action": "update", "state": "pending",
                 "scope": item["scope"], "config": item["config"]}
                for item in dotfiles
                if item["name"] and item["state"] not in ("tracked", "applied", "absent", "orphaned")
                and ("dotfile", item["name"]) not in listed]

    def snapshot(self, *, fresh=False):
        data = {"checked_at": datetime.datetime.now().astimezone().isoformat(),
                "errors": [], "configs": [], "dotfiles": [], "resources": [],
                "history": {}, "checkpoints": [], "profiles": [], "changes": None,
                "last_action": None}

        def collect(label, function):
            try:
                return function()
            except (DashboardError, OSError, ValueError, KeyError, TypeError) as error:
                data["errors"].append(f"{label}: {first_line(clean(error)) or clean(error)}")
                return None

        source_data = collect("Configuration", self.sources)
        declarations = {}
        if source_data:
            data["configs"], declarations = source_data
        data["profiles"] = self.active_profiles
        dot = collect("Dotfiles", lambda: self.json("dot", "status", "--json"))
        if dot is not None:
            history = dot.get("history") or {}
            data["history"] = history
            unsaved = {str(item.get("path", item)) if isinstance(item, dict) else str(item)
                       for item in history.get("unsaved") or []}
            for item in rows(dot.get("files", []) + dot.get("edits", []) + dot.get("orphaned", []), "dotfiles"):
                data["dotfiles"].append(self.dotfile_row(item, unsaved))
            data["changes"] = collect("Origin comparison", lambda: self.snapshot_changes(
                dot, self.history_refs(history), fresh=fresh))
        status = collect("Bootstrap status", lambda: self.json("bootstrap", "status", "--json"))
        settings = collect("Omarchy settings", self.omarchy_settings)
        if status is not None and self.has_omarchy_settings and settings is not None:
            status["omarchy_settings"] = settings
        plan = collect("Bootstrap plan", self.bootstrap_plan)
        if status is not None and plan is not None and dot is not None and source_data and settings is not None:
            data["preview_fingerprint"] = self.fingerprint(status, plan, dot)
            data["bootstrap_preview"] = collect("Bootstrap preview", self.cached_preview)
        if status is not None and plan is not None:
            result = collect("Bootstrap resources", lambda: self.bootstrap_rows(status, plan, declarations))
            if result is not None:
                origins = {item["name"]: item for item in data["dotfiles"]}
                for resource in result:
                    if resource["kind"] == "dotfile" and resource["name"] in origins:
                        resource.update(scope=origins[resource["name"]]["scope"],
                                        config=origins[resource["name"]]["config"])
                data["resources"] = result + self.dotfile_resources(data["dotfiles"], result)
        checkpoints = collect("History", lambda: self.checkpoints())
        if checkpoints is not None:
            data["checkpoints"] = checkpoints
        data["fetch_interval"] = collect("Settings", lambda: first_line(
            self.call("settings", "get", "history.fetch_interval")[0]))
        data["sync_warning"] = collect("Sync health", lambda: sync_warning(
            data["history"].get("sync") or {}, data["fetch_interval"], data["checked_at"]))
        result_path = self.state_dir / "last-action.json"
        if result_path.exists():
            def read_result():
                if result_path.stat().st_size > 32768:
                    raise DashboardError("Action result is too large")
                return json.loads(result_path.read_text())
            data["last_action"] = collect("Last action", read_result)
        return data

    # Bootstrap preview cache -------------------------------------------------------

    def fingerprint(self, status, plan, dot):
        """Everything a dry run depends on; a change means the cached preview is stale."""
        digest = self.config_digest.copy()
        files = {key: dot.get(key) for key in ("files", "edits", "orphaned")}
        payload = [PREVIEW_VERSION, sorted(self.active_profiles), status, plan, files]
        digest.update(json.dumps(payload, sort_keys=True).encode())
        return digest.hexdigest()

    def cached_preview(self):
        path = self.state_dir / "bootstrap-preview.json"
        if not path.exists():
            return None
        if path.stat().st_size > MAX_OUTPUT:
            raise DashboardError("Cached bootstrap preview is too large")
        return json.loads(path.read_text())

    def preview(self):
        """Run a fresh dry run and cache it under the current fingerprint."""
        status = self.json("bootstrap", "status", "--json")
        if self.has_omarchy_settings:
            status["omarchy_settings"] = self.omarchy_settings()
        plan = self.bootstrap_plan()
        fingerprint = self.fingerprint(status, plan, self.json("dot", "status", "--json"))
        output, _ = self.call("bootstrap", "--skip-dirty", "--dry-run", timeout=180, merge=True)
        result = dict(parse_preview(output, plan.get("removals", [])), fingerprint=fingerprint,
                      checked_at=datetime.datetime.now().astimezone().isoformat())
        reviewed = [fingerprint, result["stages"], result["warnings"]]
        result["token"] = hashlib.sha256(json.dumps(reviewed, sort_keys=True).encode()).hexdigest()
        self.save_preview("bootstrap-preview", result)
        return result

    def save_preview(self, name, result):
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.state_dir / f"{name}.{os.getpid()}.tmp"
        with open(temporary, "w", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            json.dump(result, stream)
        temporary.replace(self.state_dir / f"{name}.json")

    def history_repo(self):
        if not hasattr(self, "_history_repo"):
            value = (self.json("dot", "status", "--json").get("history") or {}).get("history_repo")
            repo = Path(os.path.expanduser(value)) if value else None
            self._history_repo = repo if repo and repo.is_dir() else None
        return self._history_repo

    def bases(self, items):
        """Map each checkpoint commit to what it should be compared with.

        Operations (apply, bootstrap) compare with the checkpoint saved before
        they ran; everything else with its git parent. Histories merged from
        several machines interleave checkpoint IDs, so the previous ID is often
        another machine's checkpoint. `empty` marks checkpoints that changed nothing.
        """
        sha = re.compile(r"[0-9a-f]{40}")
        repo = self.history_repo()
        commits = {str(item.get("commit")): str((item.get("operation") or {}).get("before") or "")
                   for item in items if sha.fullmatch(str(item.get("commit") or ""))}
        if not repo or not commits:
            return {}
        result = {}
        for line in self.git(repo, "log", "--no-walk=unsorted", "--format=%H %T %P", *commits).splitlines():
            parts = line.split()
            if len(parts) >= 3:
                before = commits.get(parts[0], "")
                result[parts[0]] = {"tree": parts[1], "base": before if sha.fullmatch(before) else parts[2]}
        wanted = sorted({item["base"] for item in result.values()})
        trees = {}
        if wanted:
            for line in self.git(repo, "log", "--no-walk=unsorted", "--format=%H %T", *wanted).splitlines():
                parts = line.split()
                if len(parts) == 2:
                    trees[parts[0]] = parts[1]
        for item in result.values():
            item["empty"] = trees.get(item["base"]) == item["tree"]
        return result

    def checkpoints(self, path=None, limit=30):
        args = ["dot", "history", "--json", "--limit", str(limit)]
        if path:
            args += ["--path", self.tracked_path(path)]
        items = rows(self.json(*args), "checkpoints")
        try:
            parents = {} if path else self.bases(items)
        except DashboardError:
            parents = {}
        result = []
        for item in items:
            operation = item.get("operation") or {}
            parent = parents.get(item.get("commit"))
            result.append({
                "id": item.get("id"), "created_at": item.get("created_at"),
                "trigger": item.get("trigger"),
                "description": item.get("description") or item.get("summary") or "",
                "affected": len(operation.get("affected") or []),
                "operation": operation.get("kind") or "",
                "empty": bool(parent and parent["empty"]),
            })
        result.sort(key=lambda item: (item.get("created_at") or "", item.get("id") or 0), reverse=True)
        return result

    def tracked_path(self, path):
        path = str(path)
        if not path.startswith("~/") or "\n" in path or "/../" in path + "/":
            raise DashboardError("Invalid tracked path")
        return path

    # Fetch, review, and actions -----------------------------------------------------

    @contextlib.contextmanager
    def operation_lock(self):
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.state_dir / "operation.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise DashboardError("Another mise action from this panel is still running") from error
            yield

    def expire_provider_heads(self):
        # The providers use mtime for freshness. Keep their last known HEAD for offline fallback.
        cache = Path(self.env.get("XDG_CACHE_HOME") or self.home / ".cache")
        for provider, pattern in (("mise-omarchy-plugins", r"[0-9a-f]{32}"),
                                  ("mise-herdr", r"[0-9a-f]{32}"),
                                  ("mise-pkgbuild", r".+\.head")):
            for entry in (cache / provider).glob("*"):
                if re.fullmatch(pattern, entry.name) and not entry.is_symlink() and entry.is_file():
                    with contextlib.suppress(FileNotFoundError):
                        os.utime(entry, (0, 0), follow_symlinks=False)

    def fetch(self):
        error = None
        try:
            with self.operation_lock():
                self.call("dot", "sync", "--fetch-only", timeout=90)
        except (DashboardError, OSError) as failure:
            error = first_line(clean(failure)) or clean(failure)
        self.expire_provider_heads()
        data = self.snapshot(fresh=True)
        data["fetch_error"] = error
        return data

    def review(self, kind, argument=None):
        if kind in ("incoming", "outgoing", "other"):
            status = self.json("dot", "status", "--json")
            history = status.get("history") or {}
            refs = self.history_refs(history)
            if refs is None:
                raise DashboardError("No origin has been fetched yet")
            comparison = self.sync_changes(history, refs)
            changes = comparison[kind]
            paths = [item["repo_path"] for item in changes if item["repo_path"]]
            repo, local, remote = refs
            older, newer = (remote, local) if kind == "outgoing" else (local, remote)
            text = self.git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                            "--no-color", older, newer, "--", *paths) if paths else ""
            parsed = parse_patch(text, self.repo_display)
            if kind == "incoming":
                patches = {item["repo_path"]: item for item in parsed["files"]}
                parsed["files"] = [{"lines": [], "omitted": 0, **patches.get(item["repo_path"], {}), **item}
                                   for item in changes]
                return dict(parsed, kind=kind, token=comparison["token"])
            known = {item["path"] for item in parsed["files"]}
            for item in changes:
                if item["path"] not in known:
                    parsed["files"].append(dict(item, lines=[], omitted=0))
            return dict(parsed, kind=kind)
        if kind == "local":
            text, _ = self.call("dot", "history", "diff", "--patch", timeout=90)
        elif kind == "conflicts":
            status = self.json("dot", "status", "--json")
            history = status.get("history") or {}
            comparison = self.sync_changes(history, self.history_refs(history))
            entries = comparison["conflicts"]
            text, _ = self.call("dot", "conflicts", timeout=90)
            parsed = parse_patch(text, self.repo_display)
            parsed["token"] = comparison["token"]
            reasons = {entry["path"]: entry["reason"] for entry in entries}
            for file in parsed["files"]:
                file["reason"] = reasons.get(file["path"]) or file["reason"]
            known = {item["path"] for item in parsed["files"]}
            for item in entries:
                if item["path"] not in known:
                    parsed["files"].append({
                        "path": item["path"], "scope": "", "repo_path": "",
                        "status": "modified", "additions": 0, "deletions": 0,
                        "binary": False, "lines": [], "omitted": 0,
                        "reason": item["reason"],
                    })
            return dict(parsed, kind=kind)
        elif kind == "deployment":
            text, _ = self.call("dot", "diff", timeout=90)
        elif kind == "checkpoint":
            identifier, _, path = str(argument or "").partition(" ")
            if not identifier.isdigit():
                raise DashboardError("Invalid checkpoint")
            checkpoint = self.json("dot", "history", "show", identifier, "--json")
            base = self.bases([checkpoint]).get(checkpoint.get("commit"))
            args = ["dot", "history", "diff", f"commit:{base['base']}", identifier, "--patch"] \
                if base else ["dot", "history", "diff", identifier, "--patch"]
            if path:
                args += ["--path", self.tracked_path(path)]
            text, _ = self.call(*args, timeout=90)
        elif kind == "path-history":
            return {"kind": kind, "checkpoints": self.checkpoints(argument, 50)}
        elif kind == "bootstrap":
            return dict(self.preview(), kind=kind)
        else:
            raise DashboardError("Unknown review")
        return dict(parse_patch(text, self.repo_display), kind=kind)

    def record_action(self, action, state, message="", undo=None):
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        result = {"action": action, "state": state, "message": clean(message, 2000), "undo": undo,
                  "at": datetime.datetime.now().astimezone().isoformat()}
        temporary = self.state_dir / f"last-action.{os.getpid()}.tmp"
        with open(temporary, "w", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            json.dump(result, stream)
        temporary.replace(self.state_dir / "last-action.json")
        return result

    def act(self, action, argument=None):
        """Run a confirmed non-interactive action and report the outcome."""
        with self.operation_lock():
            if action == "bootstrap":
                return self.bootstrap(argument)
            if action in ("pull", "resolve"):
                request = json.loads(argument or "{}")
                history = self.json("dot", "status", "--json").get("history") or {}
                sync = history.get("sync") or {}
                plan, token = self.pull_plan(history, self.history_refs(history))
                if not isinstance(request, dict) or token != request.get("token"):
                    raise DashboardError("Incoming changes changed since you reviewed them. Review them again.")
                conflicts = [self.tilde(item["path"]) for item in conflict_entries(sync)]
                flags = []
                if action == "resolve":
                    choices = request.get("choices") or {}
                    if not isinstance(choices, dict) or sorted(choices) != sorted(conflicts) \
                            or any(side not in ("local", "remote") for side in choices.values()):
                        raise DashboardError("Conflicts changed since you reviewed them. Review them again.")
                    for path in sorted(choices):
                        flags += ["--keep-local" if choices[path] == "local" else "--take-remote", path]
                elif conflicts:
                    raise DashboardError("Resolve conflicts before pulling")
                elif any(item["action"] == "held" for item in plan.values()):
                    raise DashboardError("Mise is holding this pull. Review the incoming changes.")
                started = datetime.datetime.now().astimezone()
                try:
                    self.call("dot", "pull", *flags, timeout=120)
                except DashboardError as error:
                    return self.record_action(action, "failed", first_line(clean(error)))
                undo = None
                for item in self.checkpoints(limit=10):
                    created = item.get("created_at") or ""
                    with contextlib.suppress(ValueError):
                        if item["operation"] == "apply" and \
                                datetime.datetime.fromisoformat(created) >= started.replace(microsecond=0):
                            undo = item["id"]
                            break
                count = sum(item["action"] in ("write", "create", "delete", "permissions") for item in plan.values())
                return self.record_action(action, "succeeded", f"{count}", undo)
            if action == "publish":
                try:
                    self.call("dot", "sync", timeout=120)
                except DashboardError as error:
                    return self.record_action("publish", "failed", first_line(clean(error)))
                # mise holds local history back while origin has unpulled changes.
                history = self.json("dot", "status", "--json").get("history") or {}
                if self.sync_changes(history, self.history_refs(history))["outgoing"]:
                    return self.record_action("publish", "failed", "Pull incoming changes first")
                return self.record_action("publish", "succeeded")
            if action == "undo":
                if not str(argument or "").isdigit():
                    raise DashboardError("Invalid checkpoint")
                match = [item for item in self.checkpoints(limit=30) if str(item["id"]) == str(argument)]
                if not match or match[0]["operation"] != "apply":
                    raise DashboardError("That pull can no longer be undone from here")
                try:
                    self.call("dot", "undo", argument, "--yes", timeout=120)
                except DashboardError as error:
                    return self.record_action("undo", "failed", first_line(clean(error)))
                return self.record_action("undo", "succeeded")
        raise DashboardError("Unknown action")

    def bootstrap(self, token):
        if not token or self.preview()["token"] != token:
            raise DashboardError("Bootstrap changed. Review the new preview before applying.")
        env = self.env.copy()
        # Only the confirmed bootstrap and its providers see the polkit adapter.
        adapter = Path(__file__).resolve().parent / "polkit"
        env["PATH"] = f"{adapter}:{env.get('PATH', os.defpath)}"
        # mise requires an askpass path to dispatch non-TTY pacman/yay requests.
        # The adapter uses polkit; a direct sudo -A must never collect a password.
        env["SUDO_ASKPASS"] = "/usr/bin/false"
        self.record_action("bootstrap", "running")
        try:
            with subprocess.Popen(self.command + ["bootstrap", "--skip-dirty"], env=env, cwd=self.home,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, errors="replace", start_new_session=True) as process:
                error = ""
                for line in iter(lambda: process.stdout.readline(4096), ""):
                    line = clean(line, MAX_LINE).strip()
                    if line.startswith("mise bootstrap: "):
                        print(line, file=sys.stderr, flush=True)
                    elif line.startswith("mise ERROR") and not error:
                        error = line
                code = process.wait()
        except OSError as exc:
            return self.record_action("bootstrap", "failed", str(exc))
        if code:
            return self.record_action("bootstrap", "failed", error or f"mise bootstrap exited with {code}")
        return self.record_action("bootstrap", "succeeded")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("snapshot", "fetch", "review", "act", "preview"))
    parser.add_argument("kind", nargs="?")
    parser.add_argument("argument", nargs="?")
    parser.add_argument("--fresh", action="store_true")
    args = parser.parse_args()
    try:
        client = Client()
        if args.command == "preview":
            client.sources()
            if args.fresh:
                client.expire_provider_heads()
            data = client.preview()
        elif args.command == "review":
            client.sources()
            data = client.review(args.kind, args.argument)
        elif args.command == "act":
            client.sources()
            data = client.act(args.kind, args.argument)
        else:
            data = getattr(client, args.command)()
        print(json.dumps({"ok": True, "data": data}, ensure_ascii=True))
        return 0
    except (DashboardError, OSError, ValueError, KeyError, TypeError,
            subprocess.TimeoutExpired) as error:
        print(json.dumps({"ok": False, "error": first_line(clean(error)) or clean(error)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
