"""Measure existing media locally. Do not infer video duration from script length."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess

from agentcontent.tools.verify import spoken_text
from research.corpus import digest, require, ROOT, read
from research.experiment import dump
from research.historical import events, LIVE_RUNS


def audit(root=ROOT):
    rows, phases = [], []
    for name in LIVE_RUNS:
        folder = root / "runs/agent" / name
        log = events(folder)
        start = datetime.fromisoformat(log[0]["ts"])
        pending = {}
        for ev in log:
            ts = (datetime.fromisoformat(ev["ts"]) - start).total_seconds()
            if ev["event"] == "phase_start":
                pending[ev["phase"]] = (ts, ev["workspace"].replace("\\","/").split("/")[-1])
            if ev["event"] == "phase_end":
                when, where = pending.pop(ev["phase"])
                phases.append({"run":folder.name, "topic":where, "phase":ev["phase"], "start_s":when,
                               "end_s":ts, "reported_s":ev["seconds"], "status":ev["status"]})
        require(not pending, "Missing phase end")
        for video in sorted(folder.glob("topic-*/video.mp4")):
            path = video.parent
            data = json.loads(subprocess.check_output([
                "ffprobe","-v","error","-show_entries","format=duration:stream=codec_type,codec_name,"
                "width,height,avg_frame_rate,nb_frames,duration,sample_rate","-of","json",str(video)]))
            verified = read(path/"verified.json")
            duration = float(data["format"]["duration"])
            require(digest(video) == digest(path/"export/video.mp4"), "Export differs")
            rows.append({"file":video.relative_to(root).as_posix(), "sha256":digest(video),
                         "word_units":len(spoken_text(verified["script"]).split()),
                         "estimated_s":verified["estimated_seconds"],"measured_s":duration,
                         "difference_s":round(duration - verified["estimated_seconds"], 3),
                         "streams":data["streams"]})
    return {"media":rows, "phase_events":phases}


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,default=ROOT/"evidence/results/media.json")
    info=audit()
    dump(p.parse_args().out,info)
    print([(r["file"],r["estimated_s"],r["measured_s"]) for r in info["media"]])
