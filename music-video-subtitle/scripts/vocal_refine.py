"""Independent edge proposals. Never write raw SOFA, manual timings or approval."""
import hashlib
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import wave

from phrase_structure import fingerprint, group_rows, map_edge
from sofa_phone_evidence import HTK_TICKS_PER_SECOND, read_htk
from structure_timing import read_tsv, write_tsv

FIELDS = ("line", "edge", "original", "estimated", "local_sofa", "proposed", "basis", "status")


def inputs(output):
    mv = output.parents[1]
    paths = [output/"source-events.tsv", output.parent/"phrases.tsv", output/"audio-pairs.tsv",
             output.parent/"alignment/sofa-line-phones.json", mv/"work/vocals.wav"]
    return {p.name: fingerprint(p) for p in paths}


def peer_predictions(rows, pairs, by_id):
    """Only reliable, same-lyric *slots* vote. Never use one's own boundary."""
    from phrase_discovery import key
    votes = {}
    groups = group_rows(rows)
    for pair in pairs:
        if pair["quality"] != "reliable" or pair["quality_method"] != "dual-spectrum-v1":
            continue
        parts = {r["occurrence"]:r for r in groups[pair["group"]]}
        a,b = (parts[pair[k]]["ids"] for k in ("source","target"))
        x,y = ([float(v) for v in pair[k+"_points"].split("|")] for k in ("source","target"))
        for left,right in zip(a,b):
            if left is None or right is None or key(by_id[left]["source_text"]) != key(by_id[right]["source_text"]):
                continue
            for src,dst,u,v in ((left,right,x,y),(right,left,y,x)):
                for edge in ("start","end"):
                    value = by_id[src][edge]
                    if u[0] <= value <= u[-1]:
                        votes.setdefault((dst,edge),[]).append(map_edge(value,u,v,edge))
    return {k:median(v) for k,v in votes.items() if len(v)>=2 and max(v)-min(v)<=.42}


def tail_break(line, db, flux, threshold):
    """Require a sustained drop in both energy and spectral activity after a vowel."""
    import numpy as np
    phones = line["phones"]
    first = min(p["start"] for p in phones if p["end"]-p["start"] >= 5)
    last = line["end"]
    # A long vowel in the middle is not a tail.
    remaining = [p for p in phones if p["start"]>=first and p["end"]-p["start"] < 5]
    # SOFA may compress the final consonants into a few milliseconds at EOF.
    if remaining and (len(remaining)>7 or sum(p["end"]-p["start"] for p in remaining)>1.0
                      or not any(p["end"]-p["start"]<.02 for p in remaining)):
        return None
    for t in range(round((first+.55)*100), min(len(db)-240,round((last-2.5)*100)),5):
        before,after = slice(t-65,t),slice(t,t+240)
        if (np.percentile(db[before],70) > threshold+2 and
                np.percentile(db[after],90) < threshold and
                np.median(flux[after]) < .72*np.median(flux[before])):
            # Locate the last strong onset before the sustained low interval.
            peaks = np.flatnonzero(db[t-30:t+35] > threshold)
            return (t-30+int(peaks[-1])+2)/100 if len(peaks) else t/100
    return None


def local_alignment(mv, jobs):
    """Batch all uncached excerpts through a single SOFA model session."""
    if not jobs or not os.environ.get("SUBTITLE_RUNTIME_SOFA_TOOL") or not os.environ.get("SUBTITLE_RUNTIME_SOFA_MODEL"):
        return {}
    tool = Path(os.environ["SUBTITLE_RUNTIME_SOFA_TOOL"])
    model = Path(os.environ["SUBTITLE_RUNTIME_SOFA_MODEL"])
    infer = tool/"onnx_infer.py"
    cache = mv/"work"/"sofa-local"
    cache.mkdir(exist_ok=True)
    identity = (fingerprint(model), fingerprint(infer), fingerprint(mv/"work/vocals.wav"))
    results = {}
    with tempfile.TemporaryDirectory(prefix="edge-",dir=cache) as folder:
        folder = Path(folder)
        pending = []
        with wave.open(str(mv/"work/vocals.wav")) as wav:
            rate = wav.getframerate()
            for i,(line,a,b) in enumerate(jobs):
                start,stop = max(0,round(a*rate)),min(wav.getnframes(),round(b*rate))
                phones = [p["phone"] for p in line["phones"]]
                digest = hashlib.sha256(repr((identity,start,stop,phones)).encode()).hexdigest()
                target = cache/(digest+".lab")
                name = f"line_{i:04d}"
                if not target.is_file():
                    wav.setpos(start)
                    with wave.open(str(folder/(name+".wav")), "wb") as part:
                        part.setparams(wav.getparams())
                        part.writeframes(wav.readframes(stop-start))
                    (folder/(name+".lab")).write_text(" ".join(phones)+"\n",encoding="utf-8")
                pending.append((i,target,name,start/rate,(stop-start)/rate,phones))
        if any(not target.exists() for _,target,*_ in pending):
            subprocess.run([sys.executable,"-B",str(infer),"--onnx",str(model),"--folder",str(folder),
                "--g2p","None","--ap_detector","LoudnessSpectralcentroidAPDetector",
                "--out_formats","htk"],cwd=tool,check=True)
        for i,target,name,offset,length,phones in pending:
            entry = target if target.is_file() else folder/"htk"/"words"/(name+".lab")
            if not entry.exists():
                continue
            try:
                aligned,_ = read_htk(entry,max_end=length+.05)
            except ValueError:
                continue
            if [p[2] for p in aligned] != phones:
                continue
            if not target.exists():
                entry.replace(target)
            results[i] = dict(start=offset+aligned[0][0]/HTK_TICKS_PER_SECOND,
                              end=offset+aligned[-1][1]/HTK_TICKS_PER_SECOND,
                              last_onset=offset+aligned[-1][0]/HTK_TICKS_PER_SECOND,
                              left_clipped=aligned[0][0]<.02*HTK_TICKS_PER_SECOND,
                              right_clipped=aligned[-1][1]>(length-.02)*HTK_TICKS_PER_SECOND)
    return results


def vocal_attack(tip, db, threshold):
    import numpy as np
    t = round(tip*100)
    # The start of a sustained rise near the other occurrences' prediction.
    onsets = [j for j in range(max(16,t-32),min(len(db)-15,t+33))
              if db[j]>=threshold and np.median(db[j:j+12])>threshold and
              np.median(db[j-15:j-2])<threshold-10]
    return (onsets[0]+1)/100 if onsets else None


def regular_break(lines, i, db, threshold):
    """A short/long pair inside four regular onsets needs independent support."""
    import numpy as np
    if i<2 or i+2>=len(lines) or abs(lines[i-1]["end"]-lines[i]["start"])>.02:
        return None
    times = [line["start"] for line in lines[i-2:i+3]]
    periods = [times[1]-times[0],(times[3]-times[1])/2,times[4]-times[3]]
    period = median(periods)
    center = (times[1]+times[3])/2
    if not (2<=period<=10 and max(periods)-min(periods)<.09*period
            and max(.7,.19*period)<center-times[2]<.63*period):
        return None
    old = round(times[2]*100)
    if np.median(db[old-15:old+15])<threshold:
        return None
    lo,hi=round((center-.38)*100),round((center+.38)*100)
    peaks=[j for j in range(lo,hi) if j>=30 and j+15<len(db) and db[j]>threshold
           and np.median(db[j-30:j-3])<threshold-3 and np.median(db[j:j+13])>threshold]
    return (peaks[0]+1)/100 if peaks else None


def pause_outliers(rows, pairs, by_id, db):
    """Test disputed boundaries against pauses in the target vocal itself."""
    from phrase_discovery import key
    import numpy as np
    groups=group_rows(rows)
    floor=float(np.percentile(db,85))-16
    def supported(t, edge):
        n=round(t*100)
        before,after=db[max(0,n-18):n],db[n:n+18]
        if min(len(before),len(after))<12:
            return False
        quiet,loud=(before,after) if edge=="start" else (after,before)
        return np.mean(quiet<floor)>.60 and np.mean(loud>floor)>.45

    found={}
    for pair in pairs:
        if pair["quality"]!="reliable" or pair["quality_method"]!="dual-spectrum-v1":
            continue
        parts={r["occurrence"]:r["ids"] for r in groups[pair["group"]]}
        a,b=(parts[pair[k]] for k in ("source","target"))
        x,y=([float(v) for v in pair[k+"_points"].split("|")] for k in ("source","target"))
        for left,right in zip(a,b):
            if not left or not right or key(by_id[left]["source_text"])!=key(by_id[right]["source_text"]):
                continue
            for src,dst,u,v in ((left,right,x,y),(right,left,y,x)):
                for edge in ("start","end"):
                    ref,old=by_id[src][edge],by_id[dst][edge]
                    if not u[0]<=ref<=u[-1] or not v[0]<=old<=v[-1]:
                        continue
                    tip=map_edge(ref,u,v,edge)
                    if (.42<abs(old-tip)<2.5 and supported(ref,edge)
                            and supported(tip,edge) and not supported(old,edge)):
                        found.setdefault((dst,edge),[]).append(tip)
    return [dict(line=i,edge=k,original=by_id[i][k],estimated=round(median(t),3),
                 basis="两遍人声停顿支持另一边界，排除异常值后单独复核",status="review")
            for (i,k),t in found.items() if max(t)-min(t)<.20]


def refine(mv, events, rows, pairs, db, spectral):
    import numpy as np
    from alignment_workflow import _verified_sofa_lines
    from subtitle_io import load_cues
    output = mv/"review/structure"
    folder = mv/"review/alignment"
    pointer = output/"candidate-source.txt"
    candidate = folder/"candidates/sofa-only.srt"
    if (not pointer.is_file() or Path(pointer.read_text(encoding="utf-8").strip()).resolve() != candidate.resolve()
            or not (folder/"sofa-line-phones.json").exists()):
        return
    if not (mv/"work/sofa-input/vocals.wav").exists() or fingerprint(mv/"work/sofa-input/vocals.wav") != fingerprint(mv/"work/vocals.wav"):
        raise ValueError("分离人声与全曲SOFA输入不一致，请重新核对原始运行")
    lines = _verified_sofa_lines(folder,load_cues(candidate))
    if [(e["id"],e["start"],e["end"]) for e in events] != [
            (e["id"],e["start"],e["end"]) for e in lines]:
        raise ValueError("局部复核仅接受不可变的SOFA原始时间")
    votes = peer_predictions(rows,pairs,{e["id"]:e for e in events})
    flux = np.mean(np.abs(spectral),axis=1)
    threshold = min(float(np.percentile(db,90))-4, float(np.percentile(db,75))-3)
    jobs, diagnostics = [], []
    sizes = [len(line["phones"])/(line["end"]-line["start"]) for line in lines]
    typical_rate = median(sizes)
    for i,line in enumerate(lines):
        a,b = line["start"],line["end"]
        cue = line["id"]
        for edge,value in (("start",a),("end",b)):
            peer = votes.get((cue,edge))
            tip,reason = None,""
            if peer is not None and abs(peer-value) >= .28:
                tip,reason = peer,"同词两遍独立音频预测一致"
            if edge == "end" and any(p["end"]-p["start"]>=5 for p in line["phones"]):
                drop = tail_break(line,db,flux,threshold)
                if drop is not None and (tip is None or abs(tip-drop)<.6):
                    tip,reason = drop,"长尾音后能量与频谱持续回落"
            if tip is None and edge=="start":
                tip = regular_break(lines,i,db,threshold)
                reason = "前后四次等距起音与本遍人声转折"
            if tip is None:
                continue
            left = (tip if edge=="start" else a)-.55
            right = (tip if edge=="end" else b)+.55
            if right-left < 1.45 or right-left > 32:
                continue
            jobs.append((line,left,right))
            diagnostics.append(dict(line=cue,edge=edge,original=value,estimated=round(tip,3),
                                    basis=reason,status="review"))
    aligned = local_alignment(mv,jobs)
    for i,row in enumerate(diagnostics):
        if i not in aligned:
            continue
        edge = row["edge"]
        value = aligned[i][edge]
        row["local_sofa"] = round(value,3)
        tip = row["estimated"]
        old = row["original"]
        if (value-old)*(tip-old)<=0:
            continue
        if row["basis"].startswith("前后四次"):
            if abs(value-tip)>.28 or aligned[i]["left_clipped"]:
                continue
            value = tip
        elif edge=="start" and aligned[i]["left_clipped"]:
            attack = vocal_attack(tip,db,threshold)
            if attack is None or tip-old < 2:
                continue
            value = attack
            row["basis"] += "，局部首音触及截取边缘，改取本遍人声起音"
        elif row["basis"].startswith("长尾音"):
            # A clipped vowel can still substantiate its onset, not its end.
            if not 0 < tip-aligned[i]["last_onset"] < 2 or abs(value-tip)>.60:
                continue
            if aligned[i]["right_clipped"]:
                row["basis"] += "，局部尾音触及截取边缘，仅采用末音起点核对"
            value = tip
        elif abs(value-tip)>.45 or (edge=="end" and aligned[i]["right_clipped"]):
            continue
        row.update(proposed=round(value,3),status="candidate")
    for i,line in enumerate(lines):
        gap = line["start"]-lines[i-1]["end"] if i else 0
        reasons = []
        if gap>=4 and i>=.75*len(lines):
            reasons.append("末段长停顿后重新出声，核对是否对白或版本增删")
        if i and i+1<len(lines) and sizes[i]>2.5*max(sizes[i-1],sizes[i+1]):
            reasons.append("相邻句音素密度突变，核对换句、增删和重复")
        if line["end"]-line["start"]>7 and sizes[i]<typical_rate*.45:
            reasons.append("稀疏音素跨长时段，检查延音、间奏或版本缺词")
        if sizes[i]>max(12, typical_rate*2.5):
            reasons.append("音素过密，核对录音版本和缺句")
        if line["end"]-line["start"] > 8:
            reasons.append("长句或拖尾")
        if gap>5 and np.mean(db[round((line["start"]-gap)*100):round(line["start"]*100)]>threshold)>.25:
            reasons.append("间隔内有人声能量，核对漏唱词或对白")
        if reasons:
            diagnostics.append(dict(line=line["id"],edge="interval",original=line["start"],
                                    basis="，".join(reasons),status="review"))
    diagnostics.extend(pause_outliers(rows,pairs,{e["id"]:e for e in events},db))
    target = output/"edge-review.tsv"
    write_tsv(target,diagnostics,FIELDS)
    (output/"edge-input.json").write_text(json.dumps(inputs(output)|{"review":fingerprint(target)}),
                                         encoding="utf-8")


def apply_refinement(output, original, result, usage, duration):
    target = output/"edge-review.tsv"
    if not target.exists():
        return
    if json.loads((output/"edge-input.json").read_text(encoding="utf-8")) != inputs(output)|{"review":fingerprint(target)}:
        raise ValueError("局部音频复核依据已变，请重新运行structure-audio")
    by_id = {e["id"]:i for i,e in enumerate(original)}
    for row in read_tsv(target):
        if row["status"] != "candidate":
            continue
        i = by_id[row["line"]]
        if usage[i]["status"] != "local_review" or any(
                abs(result[i][k]-original[i][k])>.001 for k in ("start","end")):
            continue
        updated = result[i] | {row["edge"]:float(row["proposed"])}
        if (i and row["basis"].startswith("前后四次") and usage[i-1]["status"]=="local_review"
                and result[i-1]==original[i-1] and result[i-1]["end"]==original[i]["start"]
                and original[i]["start"]<updated["start"]<updated["end"]<=duration):
            result[i-1]["end"] = updated["start"]
            usage[i-1]["reason"] = "local_sofa_checked_shared_end"
        if (0<=updated["start"]<updated["end"]<=duration and
                (not i or updated["start"]>=result[i-1]["end"]) and
                (i+1==len(result) or updated["end"]<=result[i+1]["start"])):
            result[i] = updated
            usage[i]["reason"] = "local_sofa_checked_"+row["edge"]
