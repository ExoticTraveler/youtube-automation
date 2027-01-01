"""Replaceable local image/text embedding backend for broll-match."""
import importlib.metadata
import os
from pathlib import Path


class LocalClip:
    """Hugging Face CLIP loaded only from a preinstalled local directory."""

    def __init__(self, model_dir, device):
        model_dir = Path(model_dir).resolve()
        if not (model_dir / "config.json").is_file() or not (
                model_dir / "model.safetensors").is_file():
            raise ValueError("CLIP weights missing: supply a local directory containing "
                             "config.json and model.safetensors via --model-dir")
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                          HF_HUB_DISABLE_TELEMETRY="1")
        try:
            import torch
            from PIL import Image
            from transformers import CLIPModel, CLIPProcessor
        except ImportError as exc:
            raise ValueError("CLIP dependencies missing; see docs/BROLL_MATCH_MAC.md") from exc
        if device == "mps" and not torch.backends.mps.is_available():
            raise ValueError("MPS unavailable; use --device cpu")
        self.torch = torch
        self.image = Image
        self.device = device
        self.identity = {
            "backend": "transformers-clip-v1",
            "path": str(model_dir),
            "device": device,
            "torch": importlib.metadata.version("torch"),
            "transformers": importlib.metadata.version("transformers"),
            "files": {p.name: [p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ino]
                      for p in sorted(model_dir.iterdir()) if p.is_file()},
        }
        options = {"local_files_only": True}
        self.processor = CLIPProcessor.from_pretrained(str(model_dir), use_fast=False, **options)
        self.model = CLIPModel.from_pretrained(str(model_dir), use_safetensors=True,
                                               **options).eval().to(device)

    def embed_image(self, path):
        with self.image.open(path) as img:
            inputs = self.processor(images=img.convert("RGB"), return_tensors="pt")
        with self.torch.inference_mode():
            return self.model.get_image_features(**inputs.to(self.device))[0].cpu().tolist()

    def embed_text(self, text):
        inputs = self.processor(text=[text], truncation=True, return_tensors="pt")
        with self.torch.inference_mode():
            return self.model.get_text_features(**inputs.to(self.device))[0].cpu().tolist()
