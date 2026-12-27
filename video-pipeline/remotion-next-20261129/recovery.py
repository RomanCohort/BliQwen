"""Verified checkpoints and text review for the Remotion daily video."""
import hashlib
import json
import re

import manifest_io


FACT_REVIEW = """核对实际分镜与原论文的数字、单位、比较对象、试验次数、范围及限定条件。
issues 只列可以证实的重大矛盾。每项给 scene（从1起）、claim（逐字引用旁白、标题或要点）、evidence（逐字引用原论文英文）、reason。数值、单位或对象归属有矛盾必须放入 issues，绝不能放入 uncovered。uncovered 只能记录无法判断或可选细节。输出 JSON 对象。"""
FACT_RETRY = """重新审计全部分镜，特别核对每个数字、单位、比较对象和实验次数。若分镜把同一组数值分配给相反模型、把对照或消融结果当作主模型，或把“两次中一次”写成两次成功，必须列入 issues。
每条问题提供 scene（从1起）、claim（逐字引用原分镜字符串）、evidence（逐字引用论文英文）、reason。不要通过 uncovered 暗示错误。输出 JSON 对象。"""
NUMERIC_REVIEW = """你是数值归属审计员。逐条读取 claims 和对应 evidence，只在分镜把一个数值、单位或比较对象明确分配给错误实体时报告。先读取证据中的数值与实体标签，再与 claims 对照，特别检查主模型与消融/对照模型是否颠倒。
issues 每项提供 scene（从1起）、claim（逐字引用 claim）、evidence（逐字引用证据中足以判定归属的连续原文）和 reason。不要报告缺失细节，不要因证据未提及而报错。输出 JSON 对象。"""
CONFIRM = """独立确认候选问题能否由论文原句证明。结合完整分镜，只有证据句明确写出相反事实才确认。证据窗口缺少细节、没有提到某个数量或措辞不够具体，都不等于矛盾；此时不要确认。输出 JSON 对象 confirmed（从1起的问题序号列表）。"""


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path, data):
    manifest_io.write_manifest_atomic(str(path), data)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def file_hash(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def completed(folder, name, key, files, action, log, adopt=False):
    journal = folder / 'checkpoints.json'
    state = read(journal, {}) or {}
    prior = state.get(name)

    def hashes():
        try:
            return {str(p.relative_to(folder)): file_hash(p) for p in files()}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    current = hashes() if prior or adopt else None
    if current and prior == {'input': key, 'files': current}:
        log(f'Reuse {name} in {folder.name}')
    else:
        if not (adopt and current and prior is None):
            action()
        current = hashes()
        if not current:
            raise RuntimeError(f'{name} did not leave readable outputs')
        state[name] = {'input': key, 'files': current}
        save(journal, state)
    return digest([key, current])


def job_artifacts(folder, expected):
    job = read(folder/'job.json')
    if not job or [row['text'] for row in job['scenes']] != expected:
        raise ValueError('Prepared narration differs from saved storyboard')
    media = (folder/'assets').resolve()
    paths = [row.get(key) for row in job['scenes'] for key in ('audio', 'pose', 'visual')]
    paths.extend(job.get('poses', {}).values())
    paths.extend(figure['asset'] for figure in job['figures'])
    paths.append(job['background'])
    paths.append(job.get('bgm'))
    assets = {(media/path).resolve() for path in paths if path}
    if any(not path.is_relative_to(media) for path in assets):
        raise ValueError('Prepared assets are outside the round directory')
    return [folder/'job.json', *sorted(assets)]


def normalized(value):
    return re.sub(r'\s+', ' ', value).strip()


# A candidate issue whose own reason concedes the narration matches the paper
# is a reviewer false positive, not a contradiction (e.g. the 2026-12-14 run,
# where "此项无误" / "分镜表述无误" were promoted into blocking issues).
NO_ISSUE_REASON = re.compile(
    r'此项无误|分镜表述无误|无重大矛盾|无实质错误|无矛盾|数值一致|'
    r'比较对象一致|对象归属正确|无误[。.!！\s]*$')


def supported_issues(rows, source, raw):
    if not isinstance(raw, list):
        raise ValueError('Fact review issues must be a list')
    material = normalized(source)
    result = []
    for issue in raw:
        if not isinstance(issue, dict):
            continue
        number = issue.get('scene')
        claim, quote, reason = (issue.get(key) for key in ('claim', 'evidence', 'reason'))
        if not (type(number) is int and 1 <= number <= len(rows) and
                all(isinstance(s, str) and s.strip() for s in (claim, quote, reason)) and
                len(normalized(quote)) >= 20 and normalized(quote) in material):
            continue
        if NO_ISSUE_REASON.search(reason):
            continue
        if any(normalized(claim) in normalized(text) for text in rows[number-1]['onScreen']):
            result.append(dict(scene=number, claim=claim, evidence=quote, reason=reason))
    return result


def evidence_windows(source, text):
    decimals = set(re.findall(r"(?<![A-Za-z0-9.])\d+\.\d+(?![A-Za-z0-9.])", text))
    tokens = decimals or set(re.findall(r"[A-Za-z][A-Za-z0-9-]{4,}|\d{2,}", text))
    tokens = set(list(tokens)[:8])
    spans = []
    for token in tokens:
        for match in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(token) + r"(?![A-Za-z0-9])",
                                 source, re.I):
            spans.append((max(0, match.start() - 650), min(len(source), match.end() + 650)))
    if not spans:
        return source[:2500]
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 120:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    relevant = "\n…\n".join(source[start:end] for start, end in merged[:10])
    return source[:5000] + "\n…\n" + relevant


def review_facts(folder, plan, source, chat, parse, log, method_points):
    rows = []
    for i, segment in enumerate(plan['segments'], 1):
        scene = segment['scene']
        points = method_points(scene, segment['text']) if scene['kind']=='method' and 'figure' not in scene else []
        on_screen = [scene['heading'], segment['text'], *points]
        rows.append({'scene': i, 'onScreen': on_screen,
                     'evidence': evidence_windows(source, ' '.join(on_screen))})
    key = digest([source, rows, FACT_REVIEW, FACT_RETRY, NUMERIC_REVIEW, CONFIRM, 'no-issue-reason-v1'])
    report = folder/'fact-review.json'
    prior = read(report, {}) or {}
    if prior.get('input') == key and prior.get('status') == 'checked':
        return prior['issues']
    def evidence_payload(selected):
        evidence_ids = {}
        scenes = []
        for row in selected:
            excerpt = row['evidence']
            evidence_id = evidence_ids.setdefault(excerpt, len(evidence_ids) + 1)
            scenes.append({'scene': row['scene'], 'onScreen': row['onScreen'],
                           'evidenceId': evidence_id})
        evidence = {str(number): excerpt for excerpt, number in evidence_ids.items()}
        return ('按每个分镜的 evidenceId 查读共享论文证据窗口，逐项对照画面和旁白。\n'
                + json.dumps({'scenes': scenes, 'evidence': evidence}, ensure_ascii=False))

    payload = evidence_payload(rows)

    def ask(prompt, body, tokens):
        last = None
        for _ in range(3):
            try:
                return parse(chat(prompt, body, timeout=110, max_tokens=tokens))
            except (OSError, ValueError, KeyError) as error:
                last = error
        raise RuntimeError(f'Fact review returned invalid JSON: {type(last).__name__}')

    try:
        first = ask(FACT_REVIEW, payload, 3000)
        candidates = supported_issues(rows, source, first.get('issues'))
        numeric_rows = [
            row for row in rows
            if len(re.findall(r"(?<![A-Za-z0-9.])\d+\.\d+(?![A-Za-z0-9.])",
                              ' '.join(row['onScreen']))) >= 2
        ]
        if numeric_rows:
            numeric = ask(NUMERIC_REVIEW, evidence_payload(numeric_rows), 1800)
            candidates.extend(supported_issues(rows, source, numeric.get('issues')))
        unique = {}
        for item in candidates:
            unique[(item['scene'], item['claim'], item['evidence'])] = item
        candidates = list(unique.values())
        uncovered = first.get('uncovered')
        if (not candidates and isinstance(uncovered, list) and
                any(re.search('错误|矛盾|不符|颠倒|误配|should|wrong|contradict', str(item), re.I)
                    for item in uncovered)):
            retry = ask(FACT_RETRY, payload, 2600)
            candidates = supported_issues(rows, source, retry.get('issues'))
        verified = []
        if candidates:
            answer = ask(CONFIRM,
                         payload+'\n候选问题：\n'+json.dumps(candidates, ensure_ascii=False),
                         1600).get('confirmed')
            if not isinstance(answer, list):
                raise ValueError('Invalid fact review confirmation')
            verified = [item for i, item in enumerate(candidates, 1) if i in answer]
        issues = [f"分镜 {item['scene']}「{item['claim']}」：{item['reason']}。论文：{item['evidence']}"
                  for item in verified]
        save(report, {'input': key, 'status': 'checked', 'issues': issues,
                      'candidates': candidates, 'uncovered': first.get('uncovered', [])})
        return issues
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        log(f'Pre-render fact review unavailable ({type(exc).__name__}); final review is still required')
        save(report, {'input': key, 'status': 'unavailable', 'issues': []})
        return []


def attach_concept_card(plan, assets):
    concepts = [i for i, card in enumerate(assets['cards']) if card.get('source') == 'krea2']
    if not concepts or any(segment['scene'].get('figure') in concepts for segment in plan['segments']):
        return
    candidates = [(i, segment) for i, segment in enumerate(plan['segments'][1:-1], 1)
                  if segment['scene']['kind'] == 'method' and 'figure' not in segment['scene']]
    if not candidates:
        return
    preferred = ('架构', '机制', '流程', '模型', '概览', '尺度')
    _, segment = max(candidates, key=lambda item: sum(
        word in item[1]['scene']['heading'] for word in preferred))
    segment['scene']['figure'] = concepts[0]
    segment['scene'].pop('region', None)
    segment['scene'].pop('anchor', None)


def require_visual_coverage(plan, assets):
    originals = {
        i for i, card in enumerate(assets['cards'])
        if card.get('source') not in {'krea2', 'textcard', 'page-render'} and card.get('page')
    }
    concepts = {i for i, card in enumerate(assets['cards']) if card.get('source') == 'krea2'}
    if originals and not any(segment['scene']['kind'] == 'figure'
                             and segment['scene'].get('figure') in originals
                             for segment in plan['segments']):
        raise ValueError('No corresponding original paper figure was selected')
    if concepts and not any(segment['scene'].get('figure') in concepts
                            for segment in plan['segments']):
        raise ValueError('No Krea2 concept illustration was selected')


def next_round(stage, requested=None):
    match = re.fullmatch(r'round-(\d+)', requested.name) if requested else None
    index = int(match[1]) if match else 1
    feedback = ''
    while True:
        folder = requested or stage/f'round-{index}'
        rejected = read(folder/'rejected.json')
        if not rejected:
            return index, feedback
        feedback = rejected['feedback']
        requested = None
        index += 1
