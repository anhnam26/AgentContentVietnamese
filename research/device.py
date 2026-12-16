"""Sample the device while a local note-control run is active. No model calls."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
import time
import urllib.request

from research.corpus import require, ROOT
from research.experiment import QWEN, DIGEST, dump, read

KEYS = ("timestamp", "memory.total", "memory.used", "utilization.gpu")
COLUMNS = ("timestamp", "total_mib", "used_mib", "gpu_percent", "finished")


def summary(path):
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    require(rows and len({r["total_mib"] for r in rows}) == 1, "Empty or mixed-device trace")
    return {"n": len(rows), "start_local": rows[0]["timestamp"], "end_local": rows[-1]["timestamp"],
            "completed_at_start": int(rows[0]["finished"]), "completed_at_end": int(rows[-1]["finished"]),
            "device_total_mib": int(rows[0]["total_mib"]), "minimum_used_mib": min(int(r["used_mib"]) for r in rows),
            "maximum_observed_mib": max(int(r["used_mib"]) for r in rows),
            "scope": "Partial, sampled device-wide use across all processes. Not a process peak or an energy reading."}


def sample(root, port, interval, limit):
    expected = len(read(root / "plan.json")["order"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/api/ps", timeout=5) as r:
        model = next(x for x in json.load(r)["models"] if x["name"] == QWEN and x["digest"] == DIGEST)
    trace = root / "device.csv"
    with trace.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(COLUMNS)
        dump(root / "device.json", {k: model[k] for k in ("name", "digest", "context_length", "size_vram")})
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            n = len(list((root / "trials").glob("*.json")))
            raw = subprocess.check_output(["nvidia-smi", "-i", "0", "--query-gpu=" + ",".join(KEYS),
                                           "--format=csv,noheader,nounits"], text=True, timeout=12)
            values = [x.strip() for x in raw.strip().split(",")]
            require(len(values) == len(KEYS), "Unexpected device data")
            writer.writerow([*values, n])
            stream.flush()
            if n >= expected:
                break
            time.sleep(interval)
    print(summary(trace))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, default=ROOT / "runs/note_control")
    p.add_argument("--port", type=int, default=11434)
    p.add_argument("--seconds", type=int, default=3600)
    p.add_argument("--interval", type=float, default=3)
    args = p.parse_args()
    sample(args.folder, args.port, args.interval, args.seconds)
