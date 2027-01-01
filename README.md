# youtube-automation

Production-tested YouTube publishing and automation pipeline (private snapshot).

## Layout
- `yt_autoupload.py`, `yt_autowatch.py`, `yt_check_auth.py`, `prepare.py` — queue watcher / upload entry points
- `tools/` — metadata, subtitles, thumbnails, publishing, upload throttling
- `tests/` — unit tests
- `PUBLISHING_WORKFLOW.md` — publishing workflow notes

## Status
This is a snapshot of a live installation at `~/YT_QUEUE`. Secrets, tokens, runtime state
and media are intentionally excluded (see `.gitignore`, `.env.example`).

## Known portability issues
- Code assumes `~/YT_QUEUE` as base directory.
- Some hardcoded absolute paths (pyenv Python, demucs/whisper binaries, an Obsidian vault directory).
- Requires locally created Google OAuth credentials; see `.env.example`.

## Offline preprocessing

From this checkout, add its directory to `PATH` or use `./yt-preprocess`.
The CLI requires Python 3.10+ on Linux or macOS.

```sh
./yt-preprocess "/path/to/Project Directory" --dry-run
./yt-preprocess "/path/to/Project Directory" --status
./yt-preprocess "/path/to/Project Directory" --only nar,int,broll
./yt-preprocess "/path/to/Project Directory"
```

The default invocation runs configured processors. Dry-run and status only read
configuration, inputs and existing provenance. The CLI finds nested INT, NAR
and B-roll directories, ignoring hidden directories, symlinks and generated VAD
bundles. VAD jobs are matching INT/NAR UNIT directories under a city. Command
adapters receive the selected kind directory as their input. Missing kinds are
listed and skipped.

Create `yt-preprocess.json` at the project root. See the
[Mac runbook](docs/PREPROCESS_MAC.md) for the audited VAD interface,
command adapters and disposable acceptance steps. The machine-readable record
lives at `.yt-preprocess/manifest.json`. See the
[example manifest](docs/preprocess-manifest.example.json). The terminal prints
one status per job. Execution exits 1 for failed, blocked or unconfigured jobs,
2 for setup or lock errors, and 130 for an interrupt.

Command adapters write each attempt to a fresh directory and verify its output
before recording completion. An identical input and validated output are
skipped. Changed inputs, corrupted output or interrupted attempts are rerun in a
new directory, preserving previous output. VAD retains its native sibling
output and manifest. A recorded interrupted VAD stage can be archived and retried.
Resolve stale output or unverified staging using the runbook before retrying.
