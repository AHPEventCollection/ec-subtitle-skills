"""Draft non-overlapping repeated phrases without choosing a timing master."""
from difflib import SequenceMatcher
from os.path import commonprefix
import unicodedata

from structure_timing import timestamp


def key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold()
                   if c.isalnum())


def similarity(a, b):
    if min(len(a), len(b)) < 3:
        return 0
    if a == b:
        return 1
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def discover(events, duration, vocal_path=None):
    words = [key(e["source_text"]) for e in events]
    starts = [e["start"] for e in events]
    n = len(events)
    assigned, groups = set(), []
    scores = {}

    def match(i, j):
        if not (0 <= i < n and 0 <= j < n):
            return 0
        pair = min(i, j), max(i, j)
        if pair not in scores:
            scores[pair] = similarity(words[i], words[j])
        return scores[pair]

    def add(parts, basis):
        if len(parts) < 2:
            return
        # Over-frequent fragments are ambiguous. Don't silently truncate the song.
        if len(parts) > 16 or len(groups) >= 300:
            return
        groups.append((parts, basis))
        assigned.update(i for part in parts for i in part if i is not None)

    def rhythmic(a, b, count):
        return all(abs((starts[a+k]-starts[a]) - (starts[b+k]-starts[b]))
                   <= max(.85, .105*(starts[a+k]-starts[a])) for k in range(1, count))

    for i in range(n-1):
        if i in assigned or i+1 in assigned:
            continue
        # A run of identical shouts is one block, never N interchangeable lines.
        run = 1
        while i+run < n and words[i+run] == words[i]:
            run += 1
        seeds = [i]
        for j in range(i+max(run, 2), n-1):
            if j in assigned or j+1 in assigned or j-seeds[-1] < max(run, 2):
                continue
            if match(i, j) < .69 or (run > 1 and words[j] != words[i]):
                continue
            if match(i+1, j+1) >= .47 or len(commonprefix([words[i+1], words[j+1]])) >= 4 or max(match(i+1, j+2), match(i+2, j+1)) >= .81 or (
                    match(i, j) == 1 and rhythmic(i, j, 2)):
                seeds.append(j)
        if len(seeds) < 2:
            continue
        # Distinguish A/B phrases sharing an opening by their recurrence spacing.
        gaps = [b-a for a, b in zip(seeds, seeds[1:])]
        width = min(gaps)
        if width >= 3 and gaps.count(width) >= 2 and max(gaps) > width:
            heads = [i] + [b for a, b in zip(seeds, seeds[1:]) if b-a > width]
            if len(heads) >= 2:
                seeds = heads
        bounds = [min([n, *[v for v in assigned if v > s], *[v for v in seeds if v > s]])
                  for s in seeds]
        parts = [[s] for s in seeds]
        pos = [s+1 for s in seeds]
        while max(p-s for p,s in zip(pos,seeds)) < min(width,32) and all(p < stop for p, stop in zip(pos, bounds)):
            k = min(p-s for p,s in zip(pos,seeds))
            if k > 1 and any(match(s, p) >= .90 and words[s] != words[p-1] for s, p in zip(seeds, pos)):
                break
            linked = sum(match(pos[0], p) >= .44 for p in pos[1:])
            # A subset can sing one additional line between strong anchors.
            # Require a unique split into the extra line and its continuation.
            candidates = set()
            for anchor in pos:
                extra = tuple(a for a,p in enumerate(pos) if match(anchor,p)<.45)
                if (extra and all(pos[a]+1<bounds[a] and match(anchor,pos[a]+1)>=.82 for a in extra)
                        and all(match(anchor,p)>=.82 for a,p in enumerate(pos) if a not in extra)):
                    candidates.add(extra)
            if len(candidates)==1:
                extra = candidates.pop()
                for a,p in enumerate(pos):
                    parts[a].append(p if a in extra else None)
                    pos[a] += int(a in extra)
                continue
            if not linked:
                near = sum(rhythmic(seeds[0], s, k+1) for s in seeds[1:])
                bridge = any(p+1 < stop and pos[0]+1 < bounds[0] and
                             match(pos[0]+1, p+1) >= .74 for p, stop in zip(pos[1:], bounds[1:]))
                if not bridge and (near < len(seeds)//2 or k < 2 or k >= width-1 and width > 8):
                    break
                if not bridge and (len(parts) < 3 or max(gaps) == width or gaps.count(width) < 2):
                    break
            for a, p in enumerate(pos):
                parts[a].append(p)
                pos[a] += 1
        if len(parts[0]) < 2:
            continue
        add(parts, "连续歌词与句序候选")
    # Search other positions with corresponding onset patterns and partial
    # lexical support. Distinct words are always variants, even at equal tempo.
    for parts, _ in groups:
        size = len(parts[0])
        if size < 3 or any(None in p for p in parts):
            continue
        for j in range(n-size+1):
            if assigned.intersection(range(j, j+size)) or len(parts) >= 16:
                continue
            hits = [p for p in parts if rhythmic(p[0], j, size) and
                    sum(match(p[k], j+k) >= .35 for k in range(size)) >= 2]
            if len(hits) >= 2:
                parts.append(list(range(j, j+size)))
                assigned.update(parts[-1])
    for parts, _ in list(groups):
        # A changed verse immediately before a recurrence may share the same
        # melody. Require a matching line and three matching onset intervals.
        heads = [p[0] for p in parts if p[0] >= 3 and not assigned.intersection(range(p[0]-3, p[0]))]
        for j in heads:
            if j-1 in assigned:
                continue
            linked = [s for s in heads if s-j >= 3 and s-1 not in assigned and
                      rhythmic(j-3, s-3, 4) and max(match(j-k, s-k) for k in (1,2,3)) >= .45]
            if linked and all(y-x >= 3 for x,y in zip(linked, linked[1:])):
                add([list(range(s-3,s)) for s in [j, *linked]], "相邻段前的歌词与节奏候选")
    # Search residual verses by onset rhythm and sung pitch class, before
    # a single repeated word can consume an entire verse's only common cue.
    if vocal_path and vocal_path.is_file() and n <= 600:
        compare = melody_matcher(vocal_path)
        if compare:
            # A third pass may share the tune but none of the words.
            for parts,_ in groups:
                width=len(parts[0])
                if width<4 or any(None in part for part in parts):
                    continue
                i=parts[0][0]
                span=events[i+width-1]["end"]-starts[i]
                if not 6<=span<=55:
                    continue
                for j in range(n-width+1):
                    if len(parts)>=16 or assigned.intersection(range(j,j+width)):
                        continue
                    if (rhythmic(i,j,width-1) and abs(events[j+width-1]["end"]-starts[j]-span)<min(2.,span*.15)
                            and compare(starts[i],starts[j],span)>=.40):
                        parts.append(list(range(j,j+width)))
                        assigned.update(parts[-1])
            matches = []
            for i in range(n-3):
                if i in assigned:
                    continue
                for j in range(i+4,n-3):
                    width = 0
                    while width < min(16,j-i,n-j):
                        a,b = i+width,j+width
                        if a in assigned or b in assigned:
                            break
                        if width and max(starts[k]-events[k-1]["end"] for k in (a,b))>2:
                            break
                        if abs((starts[a]-starts[i])-(starts[b]-starts[j]))>.95:
                            break
                        width+=1
                    if width < 4:
                        continue
                    span = min(events[k+width-1]["end"]-starts[k] for k in (i,j))
                    if not 6 <= span <= 55 or abs(events[i+width-1]["end"]-starts[i]-events[j+width-1]["end"]+starts[j])>.9:
                        continue
                    score = compare(starts[i],starts[j],span)
                    if score >= .28 or (score >= .20 and i and j and min(starts[k]-events[k-1]["end"] for k in (i,j))>4):
                        matches.append((width,score,i,j))
            for width,score,i,j in sorted(matches,reverse=True):
                parts=[list(range(k,k+width)) for k in (i,j)]
                if not assigned.intersection(parts[0]+parts[1]):
                    add(parts, f"异词起音节奏与人声音高轮廓相似{score:.2f}")
    adjacent = {b for a,b in zip(words,words[1:]) if a==b}
    for i in range(n):
        if i not in assigned and len(words[i]) >= 4 and words[i] not in adjacent:
            add([[j] for j in range(i,n) if j not in assigned and words[j] == words[i]], "单句复现候选")

    rows = []
    for g, (parts, basis) in enumerate(sorted(groups, key=lambda entry: entry[0][0][0]), 1):
        exemplar = [words[j] if j is not None else None for j in parts[0]]
        for occurrence, part in enumerate(sorted(parts, key=lambda p:p[0]), 1):
            indices = [j for j in part if j is not None]
            diff = [str(k+1) for k,j in enumerate(part) if (words[j] if j is not None else None) != exemplar[k]]
            rows.append(dict(group=f"phrase-{g:03d}", occurrence=str(occurrence),
                label=f"相似段{g}第{occurrence}次", cue_ids="|".join(events[j]["id"] if j is not None else "-" for j in part),
                start=timestamp(max(0, starts[indices[0]]-1.5)),
                end=timestamp(min(duration, events[indices[-1]]["end"]+1.5)),
                anchors="", reference="no", evidence=basis+"，待音频核对", voice_mode="unknown",
                voice_status="candidate", performer="", voice_evidence="", group_complete="no",
                variant="variant" if diff else "same", variant_note="异词或缺句位置"+",".join(diff) if diff else ""))
    return rows

def melody_matcher(path):
    """Cache 100 ms vocal chroma windows. Silence never votes as a match."""
    import wave
    try:
        import numpy as np
        with wave.open(str(path),"rb") as w:
            if w.getsampwidth()!=2 or w.getframerate()<8000:
                return None
            rate,channels=w.getframerate(),w.getnchannels()
            hop=round(rate/10)
            freq=np.fft.rfftfreq(hop,1/rate)
            keep=(freq>=90)&(freq<=1200)
            bins=np.rint(12*np.log2(freq[keep]/440)).astype(int)%12
            bank=np.eye(12)[bins]
            window=np.hanning(hop)
            blocks=[]
            while block:=w.readframes(hop*128):
                x=np.frombuffer(block,"<i2").reshape(-1,channels).mean(axis=1)
                if len(x)<hop:
                    break
                spec=abs(np.fft.rfft(x[:len(x)//hop*hop].reshape(-1,hop)*window))
                blocks.append(spec[:,keep]@bank)
    except (ImportError, wave.Error, EOFError, OSError):
        return None
    if not blocks:
        return None
    features=np.vstack(blocks)
    features-=features.mean(axis=1,keepdims=True)
    features[1:-1]=(features[:-2]+2*features[1:-1]+features[2:])/4
    norm=np.linalg.norm(features,axis=1,keepdims=True)
    features/=np.maximum(norm,max(1.,np.percentile(norm,75)*.08))

    def score(a,b,span):
        i,j,n=round(a*10),round(b*10),int(span*10)
        x=features[i:i+n]
        return max((float(np.sum(x*features[k:k+n])/n) for k in range(j-6,j+7)
                    if k>=0 and k+n<=len(features) and len(x)==n),default=0.)
    return score
