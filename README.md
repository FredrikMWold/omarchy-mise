# Mise overview

An Omarchy bar widget for `mise dot` and `mise bootstrap`: see what changed on
origin, review it as a diff, and pull, publish, resolve, or bootstrap with a
confirmation.

Requires mise 2026.12.9 or newer for `mise dot pull --dry-run --json`.
Incoming rows show the native action and any reason mise holds or skips a
file. Confirmation checks both the plan and the reviewed Git revisions.

It reads the configuration mise selects on the machine it runs on: your common
config plus whatever profile the machine declares (`MISE_ENV`). Every entry is
labelled with the scope it came from, so the same plugin works on any machine.

## What it shows

- **Bar:** the mise chef with a status dot: muted when in sync, accent when
  something needs review, urgent for conflicts and failures, hollow while an
  action runs. The tooltip lists what is pending. Right-click checks origin;
  middle-click re-reads local state.
- **Changes:** conflicts, incoming changes, changes to publish, unsaved edits,
  bootstrap drift, and changes on other profiles, each opening a per-file diff.
- **Sync:** origin, branch, mise's sync mode, last pull and publish, and
  automatic capture.
- **Browse:** tracked dotfiles by scope (click to open in your Omarchy default
  editor, or view a file's history), the bootstrap preview, the checkpoint
  history with diffs, and the config files mise loaded.
- **Omarchy settings:** when configured, `mise bootstrap settings status omarchy --json`
  supplies current and desired values. Differences appear directly in the
  bootstrap preview; matching settings are under Show all resources.
- **Bootstrap preview:** what `mise bootstrap` would change, which hooks and
  tasks run every time, and which steps are already in place. The dry run is
  re-run in the background whenever the bootstrap plan, status, Omarchy settings, dotfiles, or
  config change, and cached in `~/.local/state/omarchy-mise/bootstrap-preview.json`,
  so the page opens instantly.
- **Package removals:** for explicit bootstrap hooks of the form
  `mise bootstrap packages prune --manager NAME --yes`, the panel runs the
  corresponding provider dry run and includes each candidate in the pending
  count, preview and confirmation check. It never runs hook text to preview it.
  Without those hooks, the panel does not add pruning to bootstrap.

## Actions

| Action | Where it runs | Safeguard |
| --- | --- | --- |
| Pull | In the panel | Confirmation; aborts if incoming changes differ from what you reviewed; undoable |
| Resolve conflicts | In the panel | Pick a version per file; same guard as pull; undoable |
| Publish | In the panel | Confirmation; reports when mise holds it back until you pull |
| Undo a pull | In the panel | Confirmation; only for the pull just made |
| Bootstrap | In the panel | Confirms the preview, then rechecks it under the action lock before applying |

Bootstrap runs as your user and reports each stage in the panel. Only during
apply, a local `sudo` adapter routes package commands from mise and its
providers to polkit (`pkexec`). It never handles passwords or changes terminal
sudo. Unsupported sudo options fail rather than silently changing their meaning.
Hooks and package
helpers that require terminal input must be run separately; the widget does
not automatically answer their prompts or retry a partially applied bootstrap.

Background syncing is mise's own: with the default `history.sync = "sync"`, the
history watcher pushes saved checkpoints, fetches every `history.fetch_interval`,
and applies incoming changes when nothing conflicts. The panel shows the mode,
offers a one-off check (`mise dot sync --fetch-only`), and handles whatever
mise holds back, such as conflicts. It runs no sync timer of its own.

When a fetch is overdue, the panel checks the last two sync outcomes in the
user journal for `dev.mise.mise-history.service`. Repeated failures turn the
bar indicator urgent, even for lock failures missing from `mise dot status`.
Without journal access, a fetch three intervals late (at least 30 minutes)
also triggers a warning. Manual sync is exempt.

## Keyboard

`j`/`k` or arrows move, `Enter` activates (opens a dotfile in your editor), `l`
or `→` drills in (a dotfile's history), `h` or `Esc` goes back,
`r` checks origin, and `Tab` moves to the neighbouring bar panel.

Open a view directly, for example from a binding:

```sh
omarchy-shell fredrik.mise.view open incoming
```

Views: `home`, `incoming`, `outgoing`, `conflicts`, `local`, `other`,
`dotfiles`, `history`, `bootstrap` (`bootstrapRun` is an alias), `configs`,
`checkpoint:<id>`, `pathHistory:<~/path>`.

## Development

The bar icon is the mise logo from `jdx/mise` (`docs/public/logo.svg`, MIT),
drawn natively in `MiseIcon.qml` with a thickening stroke so it reads at bar size.

Omarchy's package-managed `/etc/mise/conf.d` defaults are loaded for
precedence but not listed, and their on-demand tools are left out.


`mise_dashboard.py` is the bounded adapter between the panel and mise. Diffs
against origin come from read-only `git` on mise's local history repository
with external diff drivers, textconv, and global and system git config disabled.

```sh
python3 -m unittest test_dashboard
omarchy plugin validate .
```

The fixture tests drive two machines sharing an origin through the real mise
CLI. After changing QML, run `omarchy restart shell`: plugin hot reload keeps
the cached `Dashboard` singleton.
