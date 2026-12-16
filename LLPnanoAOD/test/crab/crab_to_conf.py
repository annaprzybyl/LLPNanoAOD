#!/usr/bin/env python
"""
Write a .conf that lists every sample of a CRAB project folder and the output
folder(s) holding its files, e.g.

  tta_mAlp-60GeV_ctau-1e4mm  /store/user/<you>/.../<primary>/<tag>/261205_115546,/store/user/.../261208_173012  # 74/74 jobs (25 + recovery 49)

Rules
  * *_killed / *_killed2 tasks are ignored.
  * *_recovery* tasks are added only if the main task is incomplete; if the main
    task finished all its jobs anyway, the recovery output is a duplicate and is
    left out (noted in the comment).
  * Samples in TAPERECALL or with no finished job get a "#" comment, no path.
  * Several folders for one sample are joined with "," (one field per sample).

Usage (inside the container, after cmsenv + CRAB setup, valid proxy):
  python crab_to_conf.py crab_projects/crab_sig_2017_AOD_newsamples_v1 -o signals_2017_miniAOD.conf
  python crab_to_conf.py <project> -o out.conf --prefix /pnfs/desy.de/cms/tier2
  python crab_to_conf.py <project> -o out.conf --prefix root://dcache-cms-xrootd.desy.de/
"""
from __future__ import print_function
import argparse
import glob
import os
import re
import subprocess
import sys

TASK_RE = re.compile(r"^crab_(tta_mAlp-[^_]+_ctau-[^_]+)_(\w+?)(_recovery\d*)?$")


def run(cmd):
    try:
        return subprocess.check_output(cmd, stderr=subprocess.STDOUT, universal_newlines=True)
    except subprocess.CalledProcessError as e:
        return e.output or ""


def task_status(d):
    """Return (server_status, finished, total, list_of_finished_job_ids)."""
    out = run(["crab", "status", "-d", d, "--long"])
    m = re.search(r"Status on the CRAB server:\s*(\S+)", out)
    server = m.group(1) if m else "UNKNOWN"
    counts = {}
    m = re.search(r"Jobs status:(.*?)\n\s*\n", out, re.S)
    if m:
        for state, n, tot in re.findall(r"(\w+)\s+[\d.]+%\s*\(\s*(\d+)/(\d+)\)", m.group(1)):
            counts[state] = (int(n), int(tot))
    total = max([t for _, t in counts.values()] or [0])
    finished = counts.get("finished", (0, total))[0]
    finished_ids = [int(j) for j in re.findall(r"^\s*(\d+)\s+finished\b", out, re.M)]
    return server, finished, total, finished_ids


def output_dir(d, finished_ids):
    """Timestamp folder of the task's outputs, from the LFN of one finished job."""
    tries = [["--jobids=%d" % finished_ids[0]]] if finished_ids else []
    tries.append([])  # fallback: let CRAB pick the finished jobs itself
    for extra in tries:
        out = run(["crab", "getoutput", "-d", d, "--dump"] + extra)
        m = re.search(r"(/store/\S+?\.root)", out)
        if m:
            # .../<timestamp>/0000/output_1.root -> .../<timestamp>
            return os.path.dirname(os.path.dirname(m.group(1)))
    return None


def sort_key(sample):
    m = re.match(r"tta_mAlp-([\dp.]+)GeV_ctau-([0-9eE.+-]+)mm", sample)
    if not m:
        return (1e9, 1e9, sample)
    return (float(m.group(1).replace("p", ".")), float(m.group(2)), sample)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="CRAB project folder, e.g. crab_projects/crab_sig_2017_AOD_newsamples_v1")
    ap.add_argument("-o", "--output", default="samples.conf", help="output .conf file")
    ap.add_argument("--prefix", default="", help="prepended to every /store/... path (default: plain LFN)")
    args = ap.parse_args()

    samples = {}  # sample -> {"main": dir, "rec": [dirs]}
    for d in sorted(glob.glob(os.path.join(args.project, "crab_*"))):
        name = os.path.basename(d.rstrip("/"))
        if "_killed" in name or not os.path.isdir(d):
            continue
        m = TASK_RE.match(name)
        if not m:
            print("skip (name not understood): %s" % name, file=sys.stderr)
            continue
        entry = samples.setdefault(m.group(1), {"main": None, "rec": []})
        if m.group(3):
            entry["rec"].append(d)
        else:
            entry["main"] = d

    lines = []
    last_mass = None
    for sample in sorted(samples, key=sort_key):
        entry = samples[sample]
        mass = sort_key(sample)[0]
        if last_mass is not None and mass != last_mass:
            lines.append("")
        last_mass = mass
        print("checking %s ..." % sample, file=sys.stderr)

        if entry["main"] is None:
            lines.append("%s  # only recovery task(s) found, check by hand" % sample)
            continue

        server, fin, tot, ids = task_status(entry["main"])
        if server == "TAPERECALL":
            lines.append("%s  # TAPERECALL, not processed yet" % sample)
            continue
        if fin == 0:
            lines.append("%s  # no finished jobs (server status %s)" % (sample, server))
            continue

        paths, notes = [], []
        p = output_dir(entry["main"], ids)
        if p:
            paths.append(p)
        else:
            notes.append("output folder of main task not found")
        covered = fin

        for r in sorted(entry["rec"]):
            rname = os.path.basename(r)
            rserver, rfin, rtot, rids = task_status(r)
            if fin >= tot:
                notes.append("%s skipped, duplicates main task" % re.search(r"recovery\d*$", rname).group(0))
                continue
            if rfin == 0:
                notes.append("%s has no finished jobs" % rname)
                continue
            rp = output_dir(r, rids)
            if rp:
                paths.append(rp)
                covered += rfin
                notes.append("+ recovery %d" % rfin)
            else:
                notes.append("output folder of %s not found" % rname)

        comment = "%d/%d jobs" % (min(covered, tot), tot)
        if covered < tot:
            comment = "INCOMPLETE " + comment
        if notes:
            comment += " (" + "; ".join(notes) + ")"
        field = ",".join(args.prefix + p for p in paths)
        lines.append("%s %s  # %s" % (sample, field, comment) if field else "%s  # %s" % (sample, comment))

    with open(args.output, "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\nwrote %s (%d samples)" % (args.output, len(samples)), file=sys.stderr)


if __name__ == "__main__":
    main()