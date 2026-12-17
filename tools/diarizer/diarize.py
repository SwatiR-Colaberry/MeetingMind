"""Tell the voices in one recording apart (STORY-L02). Runs inside the diarizer's own Python
environment (sherpa-onnx and numpy); the app calls it through meetingmind/diarizer.py.

    diarize.py --wav FILE --models FOLDER [--threshold 0.8]

Prints one JSON object on standard output: {"version": 1, "turns": [[start_ms, end_ms, voice]]}.
On any problem it prints one reason on standard error and exits non-zero (2: bad setup or
arguments, 3: bad audio, 4: the diarizer itself failed). It makes no network calls and writes no
files. The models are two files in FOLDER: segmentation.onnx (pyannote segmentation 3.0) and
embedding.onnx (NeMo TitaNet small).
"""
import argparse
import json
import os
import sys
import wave

SEGMENTATION = "segmentation.onnx"
EMBEDDING = "embedding.onnx"
RATE = 16000
MIN_ON_S, MIN_OFF_S = 0.3, 0.5


def fail(code, message):
    print(message, file=sys.stderr)
    return code


def read_wav(path):
    """Samples as a list of floats in -1..1, from 16 kHz mono 16-bit audio."""
    import array
    with wave.open(path, "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
            raise ValueError("the audio must be 16 kHz mono 16-bit (it is %d Hz, %d channel(s), "
                             "%d-byte samples)" % (w.getframerate(), w.getnchannels(), w.getsampwidth()))
        raw = w.readframes(w.getnframes())
    pcm = array.array("h")
    pcm.frombytes(raw)
    if sys.byteorder == "big":
        pcm.byteswap()
    return pcm


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--wav", required=True)
    p.add_argument("--models", required=True)
    p.add_argument("--threshold", type=float, default=0.8)
    try:
        args = p.parse_args(argv)
    except SystemExit:
        return 2
    if not 0.0 < args.threshold < 2.0:
        return fail(2, "threshold must be between 0 and 2")
    seg = os.path.join(args.models, SEGMENTATION)
    emb = os.path.join(args.models, EMBEDDING)
    for f in (seg, emb):
        if not os.path.isfile(f):
            return fail(2, "model file missing: %s (run `python3 -m meetingmind diarizer-setup`)"
                        % os.path.basename(f))
    try:
        pcm = read_wav(args.wav)
    except (OSError, EOFError, wave.Error, ValueError) as e:
        return fail(3, "cannot read the audio: %s" % e)
    if len(pcm) == 0:
        print(json.dumps({"version": 1, "turns": []}))
        return 0
    try:
        import numpy as np
        import sherpa_onnx
        samples = np.asarray(pcm, dtype=np.float32) / 32768.0
        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=seg)),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=emb),
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=args.threshold),
            min_duration_on=MIN_ON_S, min_duration_off=MIN_OFF_S)
        if not config.validate():
            return fail(2, "the diarizer settings were refused (a model file may be damaged)")
        result = sherpa_onnx.OfflineSpeakerDiarization(config).process(samples).sort_by_start_time()
        turns = []
        for s in result:
            a, b = int(round(s.start * 1000)), int(round(s.end * 1000))
            if b > a >= 0:
                turns.append([a, b, "s%d" % s.speaker])
    except Exception as e:      # the library raises its own types; the reason goes to the app
        return fail(4, "the diarizer failed: %s: %s" % (type(e).__name__, e))
    print(json.dumps({"version": 1, "turns": turns}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
