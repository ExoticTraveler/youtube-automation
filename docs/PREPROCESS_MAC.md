# macOS preprocessing acceptance

Run from the reviewed checkout in a stable Mac-local location. Use Python 3.10+
and the approved local `youtube_edit.py` revision that supports `--work-root`.
Install its existing dependencies according to its local documentation and
ensure `python3`, `ffmpeg` and `ffprobe` are on PATH. Confirm the editor's VAD
model and other runtime dependencies are already installed before disconnecting
network access. The unified CLI itself uses the standard library and does not
contact a network service. Execute only trusted local adapters that can run
offline.

## Set up a disposable project

Run these commands with the checked-out CLI in the current directory. Set
`EDITOR_SCRIPT` to the actual absolute path before running the block.

```sh
export EDITOR_SCRIPT="/absolute/path/to/youtube_edit.py"
test -f "$EDITOR_SCRIPT"
command -v python3 ffmpeg ffprobe
python3 "$EDITOR_SCRIPT" --help
python3 tests/run_discovery.py 'test_vad_batch.py' 'test_vad_watch.py' \
  'test_vad_launchd_prepare.py' 'test_yt_preprocess.py'

LAB="$(mktemp -d "${TMPDIR:-/tmp}/yt-preprocess.XXXXXX")"
PROJECT="$LAB/Project With Spaces"
REPORTS="$LAB/Local Reports"
mkdir -p "$REPORTS" "$PROJECT/Test Country/Test City/INT/INT-1" \
  "$PROJECT/Test Country/Test City/NAR/NAR-1"
export PROJECT REPORTS
for kind in INT NAR; do
  ffmpeg -nostdin -n -v error -f lavfi -i 'testsrc2=size=320x240:rate=25' \
    -f lavfi -i 'anullsrc=r=48000:cl=stereo' -t 6 -c:v prores_ks \
    -c:a pcm_s16le -timecode '01:00:00:00' \
    "$PROJECT/Test Country/Test City/$kind/$kind-1/Fixture Clip.mov"
  touch -t 202001010000 "$PROJECT/Test Country/Test City/$kind/$kind-1/Fixture Clip.mov"
done
python3 - <<'PY'
import json
import os
from pathlib import Path

project = Path(os.environ["PROJECT"])
adapter = {"adapter": "vad", "editor": os.environ["EDITOR_SCRIPT"],
           "work_root": os.environ["REPORTS"]}
(project / "yt-preprocess.json").write_text(
    json.dumps({"int": adapter, "nar": adapter}, indent=2) + "\n")
PY
find "$PROJECT" -name 'Fixture Clip.mov' -exec shasum -a 256 {} \; > "$LAB/before.sha256"
./yt-preprocess "$PROJECT" --dry-run --only int,nar
test ! -e "$PROJECT/.yt-preprocess"
./yt-preprocess "$PROJECT" --only int
./yt-preprocess "$PROJECT" --only nar
./yt-preprocess "$PROJECT" --status --only int,nar
./yt-preprocess "$PROJECT" --only int,nar
shasum -a 256 -c "$LAB/before.sha256"
python3 -m json.tool "$PROJECT/.yt-preprocess/manifest.json"
find "$PROJECT" -name '*_CLEAN_VAD.fcpxmld' -print
```

Expect verified skips on repetition if both fixtures produce importable output.
Silence may produce a REVIEW report or no usable edit with the real processor.
If needed, record a short disposable spoken test phrase locally and use it as
the fixture. Check local editor reports and manually import both generated
bundles into the intended editor, including DaVinci Resolve if that is the
target. Confirm clip relinking, timeline timecode and source integrity.

## Configure an existing non-VAD processor

The `command` adapter accepts two argument arrays, `argv` and `validate`.
Use the absolute executable as the first element of each array. Copy each
processor's actual flags and arguments from its local documentation. Place
`{input}` and `{output}` as standalone arguments where its interface expects
them. The validator must take `{output}` and exit nonzero on invalid output.
The launcher passes each value as a single argument, including paths with
spaces. If a processor requires an output suffix or different invocation
conventions, use a local shim that implements that processor's documented
interface and places its resulting file or bundle at the supplied output path.
Validate each configured adapter on synthetic inputs, including failure and
repeat execution. B-roll remains unconfigured until an existing processor and
validator are supplied.

The adapter must treat its input directory as read-only and write only to the
supplied output location. A command adapter is a trusted executable running
with the current user's permissions. The CLI verifies the source signature before
and after processing and checks the output with both structural validation and
the selected validator. Signatures use file metadata and bounded content samples.
Keep the manifest, command outputs and any reports local.

## Recovery and HDD validation

A second unified CLI process for the same canonical project fails while the first
holds the project lock. Run the existing watcher and direct batch CLI separately
from unified execution. Keep the filesystem mounted throughout a job and verify
advisory locking works on the actual HDD filesystem before using it for project
state.

For interrupted command jobs, rerun the same command. The CLI creates a fresh
attempt and retains earlier attempts for inspection. An interrupted VAD stage recorded as belonging to the job is archived beside the
UNIT and retried when the final bundle and sidecar are absent. For a VAD job with a stale
bundle, sidecar or partial stage, first verify the editor has exited. Inspect
the bundle, reports and manifest locally. Move only the affected generated
bundle, its sidecar and abandoned staging directory to a separate recovery
location on the same volume, preserving all recovered artifacts. Re-run the
same selected job after its original sibling path is clear. The CLI keeps these
native artifacts in place when it cannot verify them.

After disposable INT and NAR acceptance, point `VOLUME` and `HDD_PROJECT` at
the exact external mount and a dedicated throwaway project on that mount. With
the local editor available and the fixture project's configuration copied to
that dedicated project, use these read-only checks before any separately
authorized run:

```sh
mount
df -h "$HDD_PROJECT"
./yt-preprocess "$HDD_PROJECT" --dry-run --only int,nar
./yt-preprocess "$HDD_PROJECT" --status --only int,nar
python3 tools/vad_watch.py --once --volume "$VOLUME" --root "$HDD_PROJECT" \
  --editor "$EDITOR_SCRIPT" --state-dir "$LAB/Watcher State"
```

Keep the project limited to disposable fixtures when validating actual HDD
writes or mount loss. LaunchAgents and unattended activation are outside this
runbook.
