"""Persistent local worker for Qwen3-ASR (0.6B / 1.7B).

Runs inside a dedicated Python environment (with PyTorch CUDA + `qwen-asr`)
so Freedive's core runtime and packaged MSI stay lightweight and conflict-free.
Protocol: one JSON object per line on stdin/stdout; all logs go to stderr.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import sys
import time


def _write_json(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _select_device_and_dtype(torch, requested_device: str):
    req = (requested_device or "auto").strip().lower()
    if req == "cpu" or not torch.cuda.is_available():
        return "cpu", torch.float32
    major, _minor = torch.cuda.get_device_capability(0)
    # Turing (e.g. RTX 2060, sm_75) runs native Tensor Cores in float16, not bfloat16.
    dtype = torch.bfloat16 if (major >= 8 and torch.cuda.is_bf16_supported()) else torch.float16
    return "cuda:0", dtype


def _resolve_local_snapshot(model_id: str) -> str:
    if os.path.isdir(model_id):
        return model_id
    try:
        from huggingface_hub import snapshot_download
        return snapshot_download(model_id, local_files_only=True)
    except Exception:
        return model_id


def _load_model(model_id: str, requested_device: str):
    import numpy as np
    import torch
    from qwen_asr import Qwen3ASRModel

    resolved = _resolve_local_snapshot(model_id)
    is_local_dir = os.path.isdir(resolved)
    device_map, dtype = _select_device_and_dtype(torch, requested_device)
    candidates: list[tuple[str, object, str]] = []
    if device_map.startswith("cuda"):
        candidates.append((device_map, dtype, "cuda"))
        candidates.append(("auto", dtype, "cuda"))
    candidates.append(("cpu", torch.float32, "cpu"))

    last_err: Exception | None = None
    for dmap, dt, label in candidates:
        kwargs = {
            "dtype": dt,
            "device_map": dmap,
            "max_inference_batch_size": 1,
            "max_new_tokens": 256,
        }
        if label == "cuda":
            kwargs["attn_implementation"] = "sdpa"
        if is_local_dir:
            kwargs["local_files_only"] = True
        try:
            with contextlib.redirect_stdout(sys.stderr):
                model = Qwen3ASRModel.from_pretrained(resolved, **kwargs)
                # Warm up CUDA/SDPA kernels so the very first voice utterance is fast.
                with torch.inference_mode():
                    model.transcribe(audio=(np.zeros(4000, dtype=np.float32), 16000), language=None)
            return model, label, str(dt).replace("torch.", "")
        except TypeError:
            kwargs.pop("attn_implementation", None)
            kwargs.pop("local_files_only", None)
            with contextlib.redirect_stdout(sys.stderr):
                model = Qwen3ASRModel.from_pretrained(resolved, **kwargs)
            return model, label, str(dt).replace("torch.", "")
        except Exception as exc:
            last_err = exc
            if dmap != "cpu" and any(k in str(exc).lower() for k in ("out of memory", "cuda", "cublas", "cudnn")):
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass
                continue
            raise
    raise RuntimeError(f"failed to load Qwen3-ASR {model_id!r}: {last_err}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Freedive Qwen3-ASR worker")
    parser.add_argument("--model", required=True, help="HF repo id or local path")
    parser.add_argument("--device", default="auto", help="auto | cuda | cpu")
    args = parser.parse_args()

    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("TQDM_DISABLE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    try:
        import numpy as np
        import torch

        t0 = time.perf_counter()
        model, device_label, dtype_label = _load_model(args.model, args.device)
        load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        _write_json({
            "ready": True,
            "model": args.model,
            "device": device_label,
            "dtype": dtype_label,
            "load_ms": load_ms,
        })
    except Exception as exc:
        _write_json({"ready": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError as exc:
            _write_json({"ok": False, "error": f"bad json: {exc}"})
            continue
        op = req.get("op", "transcribe")
        if op == "quit":
            _write_json({"ok": True})
            break
        if op == "ping":
            _write_json({"ok": True, "device": device_label, "dtype": dtype_label})
            continue
        if op == "transcribe":
            try:
                pcm = base64.b64decode(req["pcm16_b64"])
                rate = int(req.get("rate", 16000))
                language = req.get("language") or None
                context = req.get("context") or ""
                n = len(pcm) // 2
                if n == 0:
                    _write_json({"ok": True, "text": "", "language": "", "ms": 0.0})
                    continue
                samples = np.frombuffer(pcm[: n * 2], dtype="<i2").astype(np.float32) / 32768.0
                t1 = time.perf_counter()
                with torch.inference_mode(), contextlib.redirect_stdout(sys.stderr):
                    call_kwargs = {"audio": (samples, rate), "language": language}
                    if context:
                        call_kwargs["context"] = context
                    try:
                        results = model.transcribe(**call_kwargs)
                    except TypeError:
                        call_kwargs.pop("context", None)
                        results = model.transcribe(**call_kwargs)
                ms = round((time.perf_counter() - t1) * 1000.0, 1)
                first = results[0] if results else None
                text = (getattr(first, "text", "") or "").strip() if first is not None else ""
                lang = (getattr(first, "language", "") or "").strip() if first is not None else ""
                _write_json({"ok": True, "text": text, "language": lang, "ms": ms})
            except Exception as exc:
                _write_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            continue
        _write_json({"ok": False, "error": f"unknown op {op!r}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
