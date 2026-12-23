"""Cross-check repeated parts with local spectral shifts on mix and vocal tracks."""
from statistics import median

STEP = .01


def features(waveform, rate):
    import numpy as np
    from scipy.ndimage import uniform_filter1d

    hop = round(rate*STEP)
    frames = np.lib.stride_tricks.sliding_window_view(waveform, 4*hop)[::hop]
    bands = np.unique(np.rint(np.geomspace(3, 2*hop, 24)).astype(int))
    window = np.hanning(4*hop).astype("float32")
    power = []
    for start in range(0, len(frames), 1024):
        spec = np.abs(np.fft.rfft(frames[start:start+1024]*window))**2
        power.append(np.add.reduceat(spec, bands, axis=1)[:, :-1])
    power = np.vstack(power)
    db = 10*np.log10(power.sum(axis=1)+1e-10)
    log = np.log1p(power/max(1e-8, np.percentile(power, 75)*.01))
    delta = log - uniform_filter1d(log, 51, axis=0)
    return delta.astype("float32"), db


def best_shift(x, start, stop, guess, radius):
    import numpy as np
    from scipy.signal import correlate

    a = x[start:stop]
    lo, hi = max(0,start+guess-radius), min(len(x),stop+guess+radius)
    b = x[lo:hi]
    if len(a) < 90 or len(b) < len(a) or np.sum(a*a) < .01:
        return None
    score = correlate(b, a, mode="valid", method="fft")[:,0]
    energy = np.r_[0., np.cumsum((b*b).sum(axis=1), dtype=np.float64)]
    score /= np.sqrt(np.maximum(energy[len(a):]-energy[:-len(a)], 1e-8)*np.sum(a*a))
    peak = int(np.argmax(score))
    return lo+peak-start, float(score[peak])


def _continuous(left, right, events, mix, vocals):
    """Use lyric locations to search, never to score or set the final lag."""
    import numpy as np

    pairs = [(events[a],events[b]) for a,b in zip(left["ids"],right["ids"]) if a and b]
    if len(pairs) < 2:
        return None
    offsets = [b["start"]-a["start"] for a,b in pairs]
    offsets.extend(b["end"]-a["end"] for a,b in pairs if abs(
        (a["end"]-a["start"])-(b["end"]-b["start"])) < 1.5)
    guess = round(median(offsets)/STEP)
    if abs(guess) < 180:
        return None
    begin = max(left["start"],right["start"]-guess*STEP)
    finish = min(left["end"],right["end"]-guess*STEP)
    # Avoid treating a whole outro forced onto a final syllable as matching music.
    finish = min(finish, pairs[-1][0]["start"] + min(16, min(
        e["end"]-e["start"] for e in pairs[-1])+1.2))
    width = min(300, int((finish-begin)/STEP/3))
    if width < 100:
        return None
    votes, vocal_votes = [], []
    for start in range(round(begin/STEP), round(finish/STEP)-width+1, width):
        a, b = (best_shift(x, start, start+width, guess, min(225, abs(guess)//2)) for x in (mix,vocals))
        if b and b[1] >= .24:
            vocal_votes.append((b[0],start,b[1]))
        if a and b and a[1] >= .09 and b[1] >= .20 and abs(a[0]-b[0]) <= 7:
            votes.append((round((a[0]+b[0])/2),start,(a[1]+b[1])/2))
    if len(vocal_votes)>=4 and len(votes)>=3:
        # A rearrangement or key change can obscure the mix. Allow a distinct
        # vocal-only window only when it agrees with three dual-track windows.
        for vote in vocal_votes:
            if (not any(w[1]==vote[1] for w in votes)
                    and sum(abs(w[0]-vote[0])<=6 for w in votes)>=3):
                votes.append(vote)
                break
        votes.sort(key=lambda w:w[1])
    if len(votes) < 2:
        return None
    center = max(votes, key=lambda v:sum(abs(v[0]-w[0]) <= 6 for w in votes))[0]
    cluster = [v for v in votes if abs(v[0]-center) <= 6]
    windows = int(round((finish-begin)/STEP))//width
    if (len(cluster) < max(2, .50*windows) or cluster[-1][1]-cluster[0][1] < .32*(finish-begin)/STEP
            or median(v[2] for v in cluster) < (.19 if len(cluster) >= 4 else .30)):
        return None
    delta = float(np.median([v[0] for v in cluster]))*STEP
    x = max(left["start"], right["start"]-delta)
    y = min(left["end"], right["end"]-delta)
    if y-x < 2:
        return None
    evidence = (f"原声与人声分窗频谱交叉核对，位移一致{len(cluster)}/{windows}，"
                f"位移{delta:+.3f}秒，相关中位数{median(v[2] for v in cluster):.2f}，未听校")
    # Use multiple local landmarks for tempo drift. No extrapolation
    # outside the independently observed common interval.
    xs, ys = [x], [x+delta]
    for shift, start, _ in cluster:
        t = (start+width/2)*STEP
        mapped = t+shift*STEP
        if min(t-x,y-t,mapped-x-delta,y+delta-mapped) > .35:
            xs.append(t)
            ys.append(mapped)
    return xs+[y], ys+[y+delta], evidence


def estimate(left, right, events, mix, vocals):
    # An insertion changes the lag discontinuously. Never let votes on one
    # side certify the other. Keep only independently measured islands.
    blocks = [[]]
    for a,b in zip(left["ids"],right["ids"]):
        if a and b:
            blocks[-1].append((a,b))
        elif bool(a) != bool(b) and blocks[-1]:
            blocks.append([])
    if len(blocks)==1:
        return _continuous(left,right,events,mix,vocals)
    xs,ys,notes = [],[],[]
    for block in blocks:
        if not block:
            continue
        first,last = block[0],block[-1]
        spans = []
        for k,row in enumerate((left,right)):
            spans.append(dict(row,ids=[p[k] for p in block],
                              start=max(row["start"],events[first[k]]["start"]-.25),
                              end=min(row["end"],events[last[k]]["end"]+.25)))
        result = _continuous(*spans,events,mix,vocals)
        if not result and len(block)==1:
            a,b = (events[i] for i in first)
            guess = round((b["start"]-a["start"])/STEP)
            length = min(4,a["end"]-a["start"],b["end"]-b["start"])
            t = round(a["start"]/STEP)
            hits = [best_shift(x,t,t+round(length/STEP),guess,65) for x in (mix,vocals)]
            if (abs(guess)>180 and all(h and h[1]>.24 for h in hits)
                    and abs(hits[0][0]-hits[1][0])<=5):
                delta = round(median(h[0] for h in hits))*STEP
                lo=max(spans[0]["start"],spans[1]["start"]-delta)
                hi=min(spans[0]["end"],spans[1]["end"]-delta)
                if hi-lo>1:
                    result=([lo,hi],[lo+delta,hi+delta],f"独立单句双轨位移{delta:+.3f}秒")
        if not result:
            # No interpolation across an unverified run.
            break
        x,y,note=result
        if xs:
            # Keep the jump between matched lines, not inside either line.
            trim=max(xs[-1]-x[0],ys[-1]-y[0],0)/2+.005
            if min(xs[-1]-xs[-2],x[1]-x[0],ys[-1]-ys[-2],y[1]-y[0])<=trim:
                break
            xs[-1]-=trim
            ys[-1]-=trim
            x[0]+=trim
            y[0]+=trim
        xs.extend(x)
        ys.extend(y)
        notes.append(note)
    return (xs,ys,"增删分段重新定位；"+"；".join(notes)) if xs else None
