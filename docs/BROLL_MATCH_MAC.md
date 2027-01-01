# Offline B-roll Matcher on macOS

## Model and dependencies

Use Python 3.11 and current FFmpeg (FFmpeg 6 or newer). The selected baseline
is OpenAI CLIP ViT-B/32 via Transformers. Its patch size and base encoder
make it a smaller starting point than CLIP ViT-L/14. The FP32 weights occupy
roughly 600 MB before runtime overhead. CPU is the portable default. Use MPS
on Apple Silicon and measure its effect on wall time and memory.

SigLIP base patch16 is a compatible alternative through a separate backend
implementing `identity`, `embed_image(path)` and `embed_text(text)`. Its smaller
patches produce more visual tokens at the same resolution. It has different
training and score distributions, so an acceptance trial would require fresh
embeddings and threshold calibration. Semantic quality and speed have not been
measured for either model on Herat footage. Codex Cloud had FFmpeg, but lacked
PyTorch and Transformers and had no staged model weights. Its deterministic
suite exercises real FFmpeg with mock embeddings.

Run this one-time setup while online. It accesses public packages and weights.
Record the printed revision with the acceptance results.

```sh
brew install python@3.11 ffmpeg
python3.11 -m venv "$HOME/.venvs/broll-match"
. "$HOME/.venvs/broll-match/bin/activate"
python -m pip install 'torch>=2.6,<3' 'transformers==4.49.0' 'pillow>=10,<13'
export MODEL_DIR="$HOME/.local/share/broll-match/clip-vit-base-patch32"
HF_HUB_DISABLE_IMPLICIT_TOKEN=1 python - <<'PY'
import os
from huggingface_hub import HfApi, snapshot_download

repo = "openai/clip-vit-base-patch32"
revision = HfApi().model_info(repo, token=False).sha
print(f"CLIP repository revision {revision}", flush=True)
snapshot_download(
    repo_id=repo, revision=revision, local_dir=os.environ["MODEL_DIR"], token=False,
    allow_patterns=["config.json", "model.safetensors", "preprocessor_config.json",
                    "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json",
                    "vocab.json", "merges.txt"],
)
PY
test -s "$MODEL_DIR/model.safetensors"
```

Keep the model directory immutable during a trial. Run production with network
access disabled. The backend uses local files, disables Hugging Face network
access and telemetry, and accepts Safetensors weights. No FFmpeg frames or
embeddings are sent to an external service. FFmpeg's protocol allowlist is
restricted to local files.

## Optional real-model smoke test

From the reviewed checkout, activate the venv and set `MODEL_DIR` as above.
With networking disconnected, run the deterministic suite and an optional
semantic check on two generated videos.

```sh
python tests/run_broll_tests.py
SMOKE="$(mktemp -d "${TMPDIR:-/tmp}/broll-smoke.XXXXXX")"
mkdir -p "$SMOKE/City/B-roll"
for color in red blue; do
  ffmpeg -nostdin -n -v error -f lavfi -i "color=$color:s=224x224:r=5:d=6" \
    -c:v mpeg4 "$SMOKE/City/B-roll/$color.mp4"
done
printf 'A solid red screen.\n\nA solid blue screen.\n' > "$SMOKE/narration.txt"
./broll-match "$SMOKE" --narration "$SMOKE/narration.txt" --model-dir "$MODEL_DIR" \
  --device mps --top-k 2
cat "$SMOKE/.broll-match/guide.md"
```

Use `--device cpu` if MPS is unavailable. Review relative ordering and report
weak scores as observed. This check provides a basic inference signal and
does not establish performance on travel footage.

## One local Herat project

Choose one approved local narration and its associated B-roll. Use a project
directory scoped to that material. Inputs stay on the Mac. The output and
cache are local under `.broll-match`; place the project somewhere with
sufficient free space and permission to create those files. Start with a
project that has no previous matcher cache to measure cold indexing.

```sh
. "$HOME/.venvs/broll-match/bin/activate"
export MODEL_DIR="$HOME/.local/share/broll-match/clip-vit-base-patch32"
HERAT_PROJECT="/absolute/local/path/to/Herat Project"
HERAT_NARRATION="/absolute/local/path/to/Herat Narration.srt"
TIMINGS="$(mktemp -d "${TMPDIR:-/tmp}/herat-broll-timing.XXXXXX")"

./broll-match "$HERAT_PROJECT" --narration "$HERAT_NARRATION" --dry-run
test ! -e "$HERAT_PROJECT/.broll-match/cache"

(/usr/bin/time -l ./broll-match "$HERAT_PROJECT" --narration "$HERAT_NARRATION" \
  --model-dir "$MODEL_DIR" --device mps --interval 5 --top-k 5) \
  2> "$TIMINGS/cold.txt"
cp "$HERAT_PROJECT/.broll-match/manifest.json" "$TIMINGS/cold.json"

(/usr/bin/time -l ./broll-match "$HERAT_PROJECT" --narration "$HERAT_NARRATION" \
  --model-dir "$MODEL_DIR" --device mps --interval 5 --top-k 5) \
  2> "$TIMINGS/warm.txt"
cp "$HERAT_PROJECT/.broll-match/manifest.json" "$TIMINGS/warm.json"

python -m json.tool "$TIMINGS/cold.json"
python -m json.tool "$TIMINGS/warm.json"
cat "$TIMINGS/cold.txt" "$TIMINGS/warm.txt"
open "$HERAT_PROJECT/.broll-match/guide.md"
```

Record the Mac model, memory, model revision, backend device and source count.
Use `seconds.index` and `seconds.match` in both manifests and the maximum
resident set size from `time -l`. Report cold and warm total wall time,
model-load time, hit count and indexing time saved. Check for video errors
before comparing. A sample every five seconds can miss short shots.
Candidate boundaries are sample neighborhoods, not detected shot boundaries.
Long narration cues can be truncated at CLIP's token limit when embedding.
There are no generated visual captions.

For each narration segment, watch up to five returned intervals and mark
whether each is relevant and usable. Record relevant results over the number
returned, segments with at least one usable top-five result, and the weak and
missing counts. Measure actual editing time with a stopwatch. Use comparable
segment sets and the same endpoint (a usable clip selected and placed).
Counterbalance the manual and assisted subsets to reduce learning effects.
Record retrieval, review and placement time, then compute manual time minus
assisted time. Report indexing time separately and include it for the
first-use total. Keep narration, footage and generated reports local.
