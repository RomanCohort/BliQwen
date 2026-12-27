"""Build paper2video VO timings from existing daily WAVs using local faster-whisper."""
import argparse
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
import subprocess
import wave


def number_as_spoken(match):
    digits = '零一二三四五六七八九'
    value = match.group()
    if len(value) > 4 or value.startswith('0'):
        return ''.join(digits[int(c)] for c in value)
    parts = []
    for i, char in enumerate(value):
        power = len(value) - i - 1
        if char == '0':
            if any(c != '0' for c in value[i+1:]) and parts[-1] != '零':
                parts.append('零')
            continue
        if not (power == 1 and char == '1' and i == 0):
            parts.append(digits[int(char)])
        parts.append(('', '十', '百', '千')[power])
    return ''.join(parts)


def align_line(text, observed, duration_ms, anchor=None):
    script = [(i, c.lower()) for i, c in enumerate(text) if c.isalnum()]
    heard = []
    script_has_digits = bool(re.search(r'[0-9]', text))
    for word, start, end in observed:
        normalized = word if script_has_digits else re.sub(r'[0-9]+', number_as_spoken, word)
        chars = ''.join(c.lower() for c in normalized if c.isalnum())
        for i, char in enumerate(chars):
            heard.append((char, start + (end - start) * i / len(chars),
                          start + (end - start) * (i + 1) / len(chars)))
    if not script or not heard:
        raise ValueError('empty transcript or script')
    matcher = SequenceMatcher(None, [c for _, c in script], [w[0] for w in heard], autojunk=False)
    exact = {}
    times = {}
    for kind, a, b, c, d in matcher.get_opcodes():
        if kind == 'equal':
            for s, h in zip(range(a, b), range(c, d)):
                exact[script[s][0]] = heard[h][1:]
                times[script[s][0]] = heard[h][1:]
        elif kind == 'replace':
            start, end = heard[c][1], heard[d - 1][2]
            for i in range(a, b):
                times[script[i][0]] = (start + (end-start)*(i-a)/(b-a), start + (end-start)*(i-a+1)/(b-a))
    ratio = round(matcher.ratio(), 3)
    if ratio < 0.65 and anchor:
        raise ValueError(f'ASR/script similarity too low for an animated anchor: {ratio:.2f}')

    def ms(value):
        return max(0, min(duration_ms, round(value * 1000)))

    # Keep the original caption, including punctuation and Latin names. Group known
    # Chinese words with jieba after the offsets have been mapped to the script.
    import jieba
    offsets = [(part, a, b) for part, a, b in jieba.tokenize(text)]
    words = []
    last = 0
    for part, a, b in offsets:
        marks = [times[i] for i in range(a, b) if i in times]
        if ratio < 0.65:
            # Uncertain ASR: render a static sentence instead of inventing word times.
            start, end = 0, duration_ms
        else:
            start = max(last, ms(marks[0][0])) if marks else last
            end = max(start, ms(marks[-1][1])) if marks else start
        words.append({'w': part, 'startMs': start, 'endMs': end})
        last = end
    anchors = {}
    if anchor:
        if text.count(anchor) != 1:
            raise ValueError(f'anchor must appear precisely once: {anchor}')
        offset = text.index(anchor)
        indices = [i for i in range(offset, offset + len(anchor)) if text[i].isalnum()]
        if not indices or any(i not in exact for i in indices):
            raise ValueError(f'ASR did not confirm anchor: {anchor}')
        anchors['focus'] = ms(exact[indices[0]][0])
    return {'id': 'line', 'text': text, 'startMs': 0, 'endMs': duration_ms,
            'words': words, 'anchors': anchors}, ratio


def run(job_path, output, model_name):
    os.environ.setdefault('MKL_NUM_THREADS', '1')
    os.environ.setdefault('OMP_NUM_THREADS', '1')
    os.environ.setdefault('MKL_THREADING_LAYER', 'GNU')
    from faster_whisper import WhisperModel
    import numpy as np

    job = json.loads(job_path.read_text(encoding='utf-8'))
    model = WhisperModel(model_name, device='cpu', compute_type='int8', cpu_threads=1,
                         local_files_only=Path(model_name).is_dir())
    scenes, scores, static_captions, skipped_anchors = [], [], [], []
    for scene in job['scenes']:
        path = job_path.parent / 'assets' / scene['audio']
        with wave.open(str(path), 'rb') as audio:
            duration = round(audio.getnframes() * 1000 / audio.getframerate())
        if duration <= 0:
            raise ValueError(f"empty WAV: {scene['id']}")
        decoded = subprocess.check_output([os.environ.get('FFMPEG', 'ffmpeg'), '-v', 'error', '-i', str(path),
                                           '-ac', '1', '-ar', '16000', '-f', 'f32le', 'pipe:1'])
        segments, _ = model.transcribe(np.frombuffer(decoded, dtype='<f4').copy(), language='zh', word_timestamps=True,
                                       condition_on_previous_text=False, beam_size=3,
                                       initial_prompt='以下是简体中文普通话。')
        recognized = [(w.word, w.start, w.end) for segment in segments for w in segment.words or []]
        try:
            line, similarity = align_line(scene['text'], recognized, duration, scene.get('anchor'))
        except ValueError as exc:
            if not scene.get('anchor') or not recognized:
                raise ValueError(f"{scene['id']}: {exc}") from exc
            line, similarity = align_line(scene['text'], recognized, duration)
            skipped_anchors.append(scene['id'])
        print(f"{scene['id']} similarity={similarity:.3f} anchors={len(line['anchors'])}", flush=True)
        if similarity < 0.65:
            static_captions.append(scene['id'])
        scenes.append({'id': scene['id'], 'audio': scene['audio'], 'durationMs': duration,
                       'minSeconds': 0, 'leadInMs': 0, 'tailMs': 70, 'lines': [line]})
        scores.append(similarity)
    output.write_text(json.dumps({'version': 2, 'meta': {'lang': 'zh', 'backend': 'gpt-sovits',
                      'aligner': 'faster-whisper', 'model': model_name, 'similarity': scores,
                      'staticCaptions': static_captions, 'skippedAnchors': skipped_anchors},
                      'scenes': scenes}, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('job', type=Path)
    cli.add_argument('output', type=Path)
    cli.add_argument('--model', default='small')
    args = cli.parse_args()
    run(args.job, args.output, args.model)
