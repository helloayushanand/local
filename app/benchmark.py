"""Benchmark Ollama models. Usage: python app/benchmark.py MODEL [MODEL ...]"""
import csv
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

OLLAMA = "http://127.0.0.1:11434"
OUT = Path(__file__).parent.parent / "data" / "benchmarks.csv"
PROMPT = "Explain how a transformer neural network works, in detail."
FIELDS = ["time", "model", "load_s", "prompt_tok_s", "gen_tok_s", "tokens",
          "size_gb", "gpu_percent", "gpu_temp_c", "gpu_power_w", "error"]


def api(path, body=None):
    data = json.dumps(body).encode() if body else None
    with urllib.request.urlopen(OLLAMA + path, data, timeout=1800) as r:
        return json.load(r)


def gpu():
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=temperature.gpu,power.draw",
             "--format=csv,noheader,nounits"], text=True)
        return [v.strip() for v in out.split(",")]
    except (OSError, subprocess.CalledProcessError):
        return ["", ""]


def run(model):
    for m in api("/api/ps")["models"]:  # unload everything so load time is comparable
        api("/api/generate", {"model": m["name"], "keep_alive": 0})
    time.sleep(3)
    r = api("/api/generate", {"model": model, "prompt": PROMPT, "stream": False,
                              "think": False, "options": {"num_predict": 400}})
    temp, power = gpu()  # read right after generation
    info = next((m for m in api("/api/ps")["models"] if m["name"] == model), None)
    speed = lambda n, ns: round(r.get(n, 0) / (r[ns] / 1e9), 1) if r.get(ns) else ""
    return {
        "load_s": round(r.get("load_duration", 0) / 1e9, 1),
        "prompt_tok_s": speed("prompt_eval_count", "prompt_eval_duration"),
        "gen_tok_s": speed("eval_count", "eval_duration"),
        "tokens": r.get("eval_count"),
        "size_gb": round(info["size"] / 1e9, 1) if info else "",
        "gpu_percent": round(100 * info["size_vram"] / info["size"]) if info else "",
        "gpu_temp_c": temp,
        "gpu_power_w": power,
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    OUT.parent.mkdir(exist_ok=True)
    new = not OUT.exists()
    with OUT.open("a", newline="") as f:
        writer = csv.DictWriter(f, FIELDS)
        if new:
            writer.writeheader()
        for model in sys.argv[1:]:
            print(f"Testing {model} ...", flush=True)
            row = {"time": datetime.now().isoformat(timespec="seconds"), "model": model}
            try:
                row.update(run(model))
            except Exception as e:
                detail = e.read().decode(errors="replace") if hasattr(e, "read") else ""
                row["error"] = f"{e} {detail}".strip()
            writer.writerow(row)
            f.flush()
            print("  " + ", ".join(f"{k}={v}" for k, v in row.items() if k not in ("time", "model")))
