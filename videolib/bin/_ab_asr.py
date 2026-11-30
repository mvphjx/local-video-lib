"""临时实验：同一段音频，比较不同解码参数/模型对日语转写的影响。

只看相对差异（置信度、条数、互相之间的 CER），不涉及人工标注。
"""
import difflib
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from core import db, subtitle  # noqa: E402

VID = int(sys.argv[1]) if len(sys.argv) > 1 else 127
PROMPT = ("えっ、本当？すごい、気持ちいい、やめて、お願い、ちょっと待って、"
          "大丈夫？痛い、もっと、いいよ、ありがとう、ごめんね。")


def text_of(cues):
    return "".join(c["src"] for c in cues)


def cer(a, b):
    if not a and not b:
        return 0.0
    sm = difflib.SequenceMatcher(None, a, b)
    same = sum(bl.size for bl in sm.get_matching_blocks())
    return round(1 - same / max(len(a), len(b)), 4)


def transcribe(model, audio, **kw):
    params = dict(language="ja", beam_size=1, vad_filter=True, word_timestamps=True,
                  condition_on_previous_text=False, no_speech_threshold=0.55,
                  compression_ratio_threshold=2.4)
    params.update(kw)
    t0 = time.time()
    segs, _ = model.transcribe(audio, **params)
    items, logps, nsps = [], [], []
    for sg in segs:
        items.append((sg.start, sg.end, sg.text,
                      [(w.start, w.end, w.word) for w in (sg.words or [])],
                      getattr(sg, "no_speech_prob", 0) or 0,
                      getattr(sg, "avg_logprob", 0) or 0))
        logps.append(items[-1][5])
        nsps.append(items[-1][4])
    sec = round(time.time() - t0, 1)
    cues = subtitle.build_cues(items, len(audio) / subtitle.SAMPLE_RATE)
    return {
        "sec": sec, "segs": len(items), "cues": len(cues), "chars": len(text_of(cues)),
        "logp": round(sum(logps) / len(logps), 3) if logps else 0,
        "nsp": round(sum(nsps) / len(nsps), 3) if nsps else 0,
        "text": text_of(cues),
    }


def main():
    con = db.get()
    r = con.execute("SELECT name, path, duration FROM video WHERE id=?", (VID,)).fetchone()
    print(f"# 样本 {VID} {r['name'][:36]} {r['duration']:.0f}s", flush=True)
    audio = subtitle.decode_audio(r["path"])
    print(f"# 音频 {len(audio) / 16000:.1f}s", flush=True)

    cases = [
        ("A medium beam1 现状", "medium", {}),
        ("B medium beam5", "medium", {"beam_size": 5}),
        ("C medium beam5+热词", "medium", {"beam_size": 5, "initial_prompt": PROMPT}),
        ("D small beam5", "small", {"beam_size": 5}),
    ]
    out = {}
    for label, key, kw in cases:
        model = subtitle._load(key)
        res = transcribe(model, audio, **kw)
        out[label] = res
        print(f"{label}: {res['sec']}s segs={res['segs']} cues={res['cues']} "
              f"chars={res['chars']} logp={res['logp']} nsp={res['nsp']}", flush=True)

    base = out["A medium beam1 现状"]["text"]
    print("\n# 与 A 的差异（CER 越小越一致）", flush=True)
    for label, res in out.items():
        if label != "A medium beam1 现状":
            print(f"{label}: CER={cer(base, res['text']):.3f} 字数差={res['chars'] - len(base):+d}")

    print("\n# A 全文\n" + base, flush=True)
    print("\n# C 全文\n" + out["C medium beam5+热词"]["text"], flush=True)


if __name__ == "__main__":
    main()
