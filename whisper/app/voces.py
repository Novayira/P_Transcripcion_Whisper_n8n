# In whisper/app/voces.py
# Telling apart who speaks in an uploaded audio ("speaker diarization"), on this computer: sherpa-onnx with the
# pyannote segmentation model (finds the stretches of speech and where the speaker changes) and a 3D-Speaker voice
# model (a "fingerprint" of each stretch, grouped by similarity). Both are copied into the image when it is built
# (see the Dockerfile), so nothing is downloaded while working.
# Whisper is run with word timestamps; each word goes to the person speaking at that moment, and the words of the
# same person in a row make one fragment, labelled "Persona 1", "Persona 2"... (they can be renamed afterwards).
import os

MODELS = os.environ.get("VOCES_MODELOS", "/opt/voces")
SEGMENTATION = os.path.join(MODELS, "sherpa-onnx-pyannote-segmentation-3-0", "model.onnx")
EMBEDDING = os.path.join(MODELS, "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx")
MAX_PEOPLE = 20
MAX_FRAGMENT = 30.0      # seconds: a long speech by one person is split, so the fragments stay easy to read and seek
PAUSE = 1.5              # seconds of silence that start a new fragment even if the same person goes on


def available():
    return os.path.exists(SEGMENTATION) and os.path.exists(EMBEDDING)


def turns(audio, people=None, threads=4):
    """[(start, end, speaker number)] of a 16 kHz float32 audio. people: how many there are, if known."""
    import sherpa_onnx   # loaded only when used: it is not needed for anything else
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=SEGMENTATION), num_threads=threads),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=EMBEDDING, num_threads=threads),
        # Without a number of people, voices closer than the threshold are taken as the same person
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=people or -1, threshold=0.5),
        min_duration_on=0.3, min_duration_off=0.5)
    result = sherpa_onnx.OfflineSpeakerDiarization(config).process(audio).sort_by_start_time()
    return [(r.start, r.end, r.speaker) for r in result]


def speaker_at(found, start, end):
    """The speaker who talks the most between start and end; if nobody, the one closest in time."""
    best, overlap = None, 0.0
    for a, b, s in found:
        o = min(b, end) - max(a, start)
        if o > overlap:
            best, overlap = s, o
    if best is None and found:
        middle = (start + end) / 2
        best = min(found, key=lambda t: 0 if t[0] <= middle <= t[1] else min(abs(t[0] - middle), abs(t[1] - middle)))[2]
    return best


def fragments(words, found):
    """Words [{word, start, end}] -> fragments [{inicio, fin, texto, hablante}], numbering people by order of appearance."""
    names, out, current = {}, [], None
    for w in words:
        if not w["word"]:
            continue
        s = speaker_at(found, w["start"], w["end"])
        name = names.setdefault(s, f"Persona {len(names) + 1}")
        if (current and current["hablante"] == name and w["start"] - current["fin"] < PAUSE
                and w["end"] - current["inicio"] < MAX_FRAGMENT):
            current["texto"] += " " + w["word"]
            current["fin"] = round(w["end"], 2)
        else:
            current = {"inicio": round(w["start"], 2), "fin": round(w["end"], 2), "texto": w["word"], "hablante": name}
            out.append(current)
    for f in out:      # Whisper gives each word with its own spacing; glue the punctuation back
        f["texto"] = " ".join(f["texto"].split()).replace(" ,", ",").replace(" .", ".").replace(" ?", "?").replace(" !", "!")
    return out
