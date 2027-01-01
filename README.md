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

## Offline B-roll Matcher

```sh
./broll-match "/path/to/Project" --narration "/path/to/Narration.srt" --dry-run
./broll-match "/path/to/Project" --narration "/path/to/Narration.srt" --top-k 5
```

The matcher accepts SRT, Markdown or plain text (.txt), and searches nested
`B-roll`, `B roll`, `B_roll` or `Broll` directories. It preserves SRT cue
timestamps and leaves untimed text untimed. A local CLIP model scores sampled
frames against each segment. The default sample interval is five seconds and
the default weak-match cutoff is 0.20 cosine similarity. Both are configurable
with `--interval` and `--threshold`.

Find `guide.md`, `matches.csv`, `matches.json` and `manifest.json` in the
project's `.broll-match` directory. Source paths are relative to the project.
Candidate times are seconds relative to the video stream's first frame.
A weak row gives the best available suggestion below the cutoff. Missing
means there was no indexable footage. Similarity is a ranking signal. Review
every suggested interval in the editor.

Use the [Mac setup and acceptance runbook](docs/BROLL_MATCH_MAC.md) to install
the model and benchmark one local project. See the
[synthetic example outputs](docs/broll-example/). Exit status 1 means one or
more videos could not be indexed and partial reports are available. Status 2
indicates setup or run failure. Dry-run only reads narration and lists video
files. No model or FFmpeg is required for dry-run.
