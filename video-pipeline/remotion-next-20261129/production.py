"""Daily Remotion entry point. The existing scheduler owns email and delivery state."""



import math



import time



import urllib.parse



import urllib.request

import argparse

import base64

import io

import json

import os

from pathlib import Path

import re

import subprocess

import sys

from datetime import date





APP = Path(__file__).resolve().parent

ROOT = APP.parent

sys.path.insert(0, str(ROOT))

import daily_pipeline as daily

import manifest_io

import recovery

import paper_assets_docling as paper_assets


ACE_URL = "http://127.0.0.1:8189"

ACE_CKPT = "ace_music_v1_flash_int8_convrot.safetensors"

BGM_CAPTIONS = [

    'soft calm instrumental background music for a science news explainer, gentle piano with warm pads, light sparse rhythm, subtle, unobtrusive, no vocals',

    'calm instrumental background music, mellow lo-fi piano with soft vinyl warmth and warm bass, slow, gentle, subtle, no vocals',

    'gentle instrumental background music, light acoustic guitar arpeggios with soft strings, peaceful, warm, unobtrusive, no vocals',

    'soft instrumental background music, airy music box and bell tones over warm synth pads, calm, dreamy, subtle, no vocals',

    'minimal instrumental background music, soft electric keys and smooth synth pad, slow steady pulse, quiet, unobtrusive, no vocals',

    'gentle instrumental background music, soft string quartet with light piano, warm and calm, subtle, no vocals',

]

BGM_SECONDS = 45.0

BGM_BED_SECONDS = 600

BGM_MEAN_DB = -40.0

BGM_CROSSFADE = 2.0

BGM_TIMEOUT = 1500






WRITER = """你是计算生物学日报的中文视频编导。根据提供的论文证据生成可拍摄的分镜。

用一个真实问题或发现开场，给未读论文的人讲清方法、关键证据、结论和适用范围。可按论文需要充分展开，不设置全片时长、总字数或分镜数量上限。避免重复，按一个旁白意群一镜切分，句子要适合 GPT-SoVITS 口播。

只输出 JSON 对象，包含 title 和 segments。每个 segment 有 text 与 scene。scene 包含 kind 和 heading。

第一镜 kind 为 hook，最后一镜为 takeaway。其它镜以 method 或 figure 为主。heading 是易读的中文镜头标题，最多 36 字。口播中的公式按读法表达。

每个 method 镜头给出 2–3 条简短 steps（每条最多 18 字），选取本镜旁白中有依据的步骤、比较项或要点。按内容提供 layout：有明确先后顺序用 flow，有明确比较用 compare，其余用 points。figure 镜头用 figure 指定图卡的零基索引，必须选与旁白对应的论文原图。凡是能够支持某镜旁白的论文原图都应优先使用，尽量覆盖不同原图；只有确实无法与原图对应的方法镜头才使用方法卡或 Krea2 概念图。Krea2 用于模型、架构、机制或流程的辅助示意，不能抢占已匹配原图的位置，也不能用来支持结果。文字材料只用于没有对应原图的方法讲解。不要把方法卡当作默认画面。Krea2 概念插图与论文文字材料不要给它们加 region。仅在看过原图且能准确定位时才可加 region，格式是原图归一化 [x,y,width,height]，同时加 anchor，必须是旁白里恰好出现一次的原文词。当前如果只有图注，region 交给后续视觉阶段，不输出 region。

所有数字、比较和结论须能在所给证据中找到。没有证据的内容不补写。"""



REVIEWER = """你是计算生物学日报的审片导演。逐条核对实际旁白、实拍截图和论文证据，判断科学结论是否准确、画面是否清楚。

截图是单帧。用附带的截图格号、时间、分镜号来定位。给出的分镜文本是完整旁白，截图只包含当时显示的部分，灰色字幕是即将读出的内容。某一帧字幕没有显示后续句子，不构成“未播报”问题。若截图里看不清、没抽到对应镜头或没抽到词所在时刻，记入 uncovered。论文摘要式讲解允许省略未改变结论的技术细节。术语风格、可更详细的图解与不影响结论的精简写进 notes。每个抽到的镜头右侧应有人物。清楚标注的讲解示意、要点列表或概念插图符合方法镜头配图要求。素材中存在论文原图时，最终分镜必须实际展示至少一张对应原图；存在 Krea2 概念图时必须至少实际展示一次。同一多面板论文原图的标题概括其核心结论时，只要其中一个面板直接支持该结论就算匹配；不同面板包含不同方法或曲线，不构成错配。论文明确说某项由网络读取或学习得到近似值时，旁白使用“网络近似”与论文一致，不能因为物理名称相同就判成解析计算。uncovered 或 notes 中的疑虑不得改写成 issues。

仅实质性事实错误，或所给截图明确显示的图卡错配、遮挡、截断可以判不通过。 分镜中的已核实原图来源直接标明 PDF 页和图注。区分分镜号、截图格号、素材索引与论文 Figure 编号。用所给图注核对明确的图义，不根据模糊截图重新辨认图号或推测绝对值、差值及组别。科学问题须逐字引用与旁白矛盾的已给论文证据，无法确认时记入 uncovered。每条 issues 必须明确分镜号，引用视频实际主张和论文直接证据并说明冲突，画面问题同时给出截图格号。等价说法、像素太小和截图未覆盖均不能构成拒绝。不得添改原始数据或颠倒对照组及方法。用现有的来源文字核对数字归属和单位。没有音轨可供你听，不能判定实际发音。

先逐镜分析，再按结论填写 JSON。notes 用于已核实一致的分镜和建议，uncovered 用于无法确认的分镜，issues 只列证据明确、必须阻止发片的问题。不要在 issues 重复逐镜核对过程。如果结论全是无实质错误、证据与旁白一致或只是精简，必须返回 {"pass":true,"issues":[],"notes":"已复核，与原文一致","uncovered":[]}。只有 issues 非空时才可设置 pass=false。只输出这四个字段的 JSON。"""



FOCUS = """核对论文原图与分镜内容。输入为纵向图卡，imageRows 给出每张图在合图中的像素边界及 figure（素材零基索引）。

逐张扫描所有论文原图，并逐镜检查能否支持实际旁白。凡是图题、横纵轴、指标名称和比较对象能支持某镜核心内容，就优先给该镜配原图，尽量让不同原图落在不同相关镜头。先区分主实验与对照组，再判断匹配。图的主题接近、指标不同或只能支持无关结论时，省略该镜。同一图只有确实支持不同证据时才复用，并明确区分对应区域。

只输出 JSON 对象，含 marks 数组。每个匹配项包含 i（分镜零基索引）与 figure（素材零基索引）。能定位证据时，另给 region [x,y,w,h]（相对该图边界归一化）及 anchor（在本镜旁白恰好出现一次、且对应所框证据的原词）。无法进一步定位可省略 region 和 anchor。"""





def _repair_inner_quotes(text):

    out = []

    inside = False

    escaped = False

    i = 0

    while i < len(text):

        ch = text[i]

        if inside:

            if escaped:

                out.append(ch)

                escaped = False

            elif ch == chr(92):

                out.append(ch)

                escaped = True

            elif ch == chr(34):

                j = i + 1

                while j < len(text) and text[j].isspace():

                    j += 1

                closing = j < len(text) and text[j] in ',:}]'

                out.append(ch if closing else chr(92) + ch)

                if closing:

                    inside = False

            else:

                out.append(ch)

        else:

            if ch == chr(34):

                inside = True

            out.append(ch)

        i += 1

    return ''.join(out)





def parse_json(raw):

    start, end = raw.find('{'), raw.rfind('}')

    if start < 0 or end < start:

        raise ValueError('Occamy returned no JSON')

    text = raw[start:end + 1]

    try:

        value = json.loads(text)

    except json.JSONDecodeError:

        # Occamy sometimes embeds raw English quotes inside a JSON string.

        value = json.loads(_repair_inner_quotes(text))

    if not isinstance(value, dict):

        raise ValueError('Occamy did not return an object')

    return value



def _verdict_text(value):

    if isinstance(value, str):

        return value.strip()

    if isinstance(value, dict):

        for key in ('description', 'issue', 'claim', 'text', 'note', 'detail'):

            item = value.get(key)

            if isinstance(item, str) and item.strip():

                return item.strip()

    return ''





def director_issues(verdict, plan=None, material=''):

    issues = verdict.get('issues')

    if not isinstance(issues, list) or not issues:

        raise ValueError('Director verdict has no issues list')

    normalized = []

    for issue in issues:

        text = _verdict_text(issue)

        if not text or re.search(r'无实质错误[。.!！\s]*$', text):

            raise ValueError('Director returned an empty or placeholder issue')

        if isinstance(issue, dict):

            # story_id is a scene number; screenshot_grid may be a grid label such as "13 | ICME 51236.06".
            number = issue.get('scene', issue.get('story_number', issue.get('story_id')))

            if type(number) is int and plan:

                segments = plan.get('segments', [])

                if 1 <= number <= len(segments):

                    segment = segments[number - 1]

                    heading = str(segment.get('scene', {}).get('heading', '')).strip()

                    if heading and heading not in text:

                        text = heading + '：' + text

                    narration = str(segment.get('text', '')).strip()

                    if narration and narration not in material:

                        text += ' [原稿：' + narration + ']'

        normalized.append(text)

    return normalized





def evidence(paper, assets):

    body = paper_assets.paper_body(assets, str(ROOT))

    figures = '\n'.join(

        f"{i}: [{visual_source(card)}] "

        + (f"PDF p.{card['page']} {card.get('caption', '')}" if card.get('page') else '')

        for i, card in enumerate(assets['cards'])

    )

    fields = '\n'.join(f'{k}: {paper.get(k, "")}' for k in ('title', 'authors', 'abstract', 'summary_zh'))

    return f"{fields}\nPDF: {assets['pdf_url']}\n{body[:28000]}\n提取图卡：\n{figures}"





def plan_for(raw, paper, assets):

    doc = parse_json(raw)

    title, rows = doc.get('title'), doc.get('segments')

    if not isinstance(title, str) or not title.strip() or not isinstance(rows, list) or len(rows) < 3:

        raise ValueError('Missing title or separate opening, explanation and conclusion')

    segments = []

    for i, row in enumerate(rows):

        if not isinstance(row, dict) or not isinstance(row.get('text'), str) or not isinstance(row.get('scene'), dict):

            raise ValueError(f'Incomplete scene {i+1}')

        text = daily.tts_safe_text(row['text'])

        if not any(c.isalnum() for c in text):

            raise ValueError(f'Empty narration {i+1}')

        src = row['scene']

        kind = 'hook' if i == 0 else 'takeaway' if i == len(rows)-1 else src.get('kind')

        if i not in {0, len(rows)-1} and kind not in {'method', 'figure'}:

            kind = 'method'

        heading = src.get('heading')

        if not isinstance(heading, str) or not heading.strip():

            heading = text

        scene = {'kind': kind, 'heading': heading.strip()[:36]}

        figure = src.get('figure')

        if kind in {'method', 'figure'}:

            card = assets['cards'][figure] if type(figure) is int and 0 <= figure < len(assets['cards']) else None

            is_original = card is not None and visual_source(card) == '论文原图'

            if card is not None and (kind == 'figure' or not is_original):

                scene['figure'] = figure

            if not is_original:

                scene['kind'] = 'method'

        steps = src.get('steps')

        if scene['kind'] == 'method' and isinstance(steps, list) and 2 <= len(steps) <= 3 and all(

                isinstance(s, str) and 0 < len(s.strip()) <= 28 for s in steps):

            cleaned = [s.strip() for s in steps]

            if len(set(cleaned)) == len(cleaned):

                scene['steps'] = cleaned

                layout = src.get('layout')

                if layout in ('flow', 'compare', 'points'):

                    scene['layout'] = layout

        segments.append({'text': text, 'subtitle': text, 'scene': scene})

    return {'title': title.strip()[:70], 'source': f"arXiv:{paper['arxiv_id']}",

            'abs_url': paper['abs_url'], 'segments': segments}





def visual_source(card):

    source = card.get('source')

    if source == 'krea2':

        return 'Krea2 概念插图，可用作方法画面'

    if source in {'textcard', 'page-render'} or not card.get('page'):

        return '论文文字材料'

    return '论文原图'





def method_points(scene, narration):

    if scene.get('steps'):

        return scene['steps']

    clauses = [s.strip() for s in re.split(r'[，。！？；\n]+|[.!?;]\s+', narration) if s.strip()]

    points = list(dict.fromkeys(s if len(s) <= 31 else s[:30] + '…' for s in clauses))

    if len(points) > 3:

        return [points[0], points[len(points)//2], points[-1]]

    return points or [scene['heading']]





def render_method_visuals(plan, folder):

    from matplotlib import font_manager

    from matplotlib.backends.backend_agg import FigureCanvasAgg

    from matplotlib.figure import Figure

    from matplotlib.patches import FancyArrowPatch, FancyBboxPatch



    media = folder / 'assets'

    media.mkdir(exist_ok=True)

    windows = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'

    cjk = (font_manager.FontProperties(fname=windows) if windows.is_file() else

           font_manager.FontProperties(family=['Noto Sans CJK SC', 'sans-serif']))



    for index, segment in enumerate(plan['segments']):

        scene = segment['scene']

        if scene['kind'] != 'method' or 'figure' in scene:

            continue

        points = method_points(scene, segment['text'])

        layout = scene.get('layout', 'points')

        fig = Figure(figsize=(9.0, 2.9), dpi=160, facecolor='#111d2a')

        ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 900), ylim=(0, 290))

        ax.set_axis_off()

        accents = ['#77d9e4', '#a4b9ff', '#eec58a']

        if layout in {'flow', 'compare'} and len(points) > 1:

            gap = 34

            width = (836 - gap * (len(points) - 1)) / len(points)

            for i, point in enumerate(points):

                x = 32 + i * (width + gap)

                tint = accents[i]

                ax.add_patch(FancyBboxPatch((x, 49), width, 190, boxstyle='round,pad=0,rounding_size=14',

                                            facecolor='#182d3d', edgecolor='#345267', linewidth=1.1))

                ax.plot([x+22, x+57], [207, 207], color=tint, linewidth=2.6, solid_capstyle='round')

                limit = 8 if len(points) == 3 else 14

                lines = '\n'.join(point[j:j+limit] for j in range(0, len(point), limit))

                ax.text(x+22, 136, lines, fontsize=17, color='#f1f6fc', va='center',

                        linespacing=1.35, fontproperties=cjk)

                if layout == 'flow' and i+1 < len(points):

                    ax.add_patch(FancyArrowPatch((x+width+4, 145), (x+width+gap-4, 145),

                                                 arrowstyle='-|>', mutation_scale=11, color=tint))

        else:

            for i, point in enumerate(points):

                y = 145 + (len(points)-1)*37 - i*74

                ax.add_patch(FancyBboxPatch((48, y-27), 804, 54, boxstyle='round,pad=0,rounding_size=10',

                                            facecolor='#182d3d', edgecolor='#2a4559', linewidth=0.8))

                ax.plot([67, 85], [y, y], color=accents[i], linewidth=2, solid_capstyle='round')

                ax.text(105, y, point, fontsize=16.5, color='#f1f6fc', va='center', fontproperties=cjk)

        name = f'method-{index+1:02d}.png'

        FigureCanvasAgg(fig).print_png(media / name)

        scene['visual'] = name





def annotate(plan, assets):

    from PIL import Image, ImageOps



    cards = {i: card for i, card in enumerate(assets['cards']) if visual_source(card) == '论文原图'}

    eligible = set(cards) | {None}

    rows = {

        i: dict(i=i, figure=scene.get('figure'), heading=scene['heading'], text=segment['text'])

        for i, segment in enumerate(plan['segments'])

        if (scene := segment['scene'])['kind'] in {'method', 'figure'}

        and scene.get('figure') in eligible

    }

    if not cards or not rows:

        return

    images = {}

    for i, card in cards.items():

        with Image.open(ROOT / 'figs' / card['path']) as image:

            images[i] = ImageOps.contain(image.convert('RGB'), (960, 500))

    sheet = Image.new('RGB', (max(i.width for i in images.values()), sum(i.height for i in images.values())), 'white')

    top = 0

    offsets = []

    for i, image in images.items():

        sheet.paste(image, (0, top))

        offsets.append({'figure': i, 'boundsPx': [0, top, image.width, image.height]})

        top += image.height

    data = io.BytesIO()

    sheet.save(data, format='JPEG', quality=87)

    try:

        tasks = [{key: row[key] for key in ('i', 'heading', 'text')} for row in rows.values()]

        answer = parse_json(daily.chat_occamy_vision(FOCUS,

            json.dumps({'tasks': tasks, 'imageRows': offsets}, ensure_ascii=False),

            base64.b64encode(data.getvalue()).decode('ascii'), timeout=150, max_tokens=3500))

        marks = answer.get('marks')

        if not isinstance(marks, list):

            raise ValueError('Missing figure matches')

    except (ValueError, OSError, KeyError) as error:

        daily.log(f'Optional figure matching unavailable ({type(error).__name__})')

        # Captions remain usable evidence when the image review is unavailable.

        for i, row in rows.items():

            if row['figure'] is not None and not cards[row['figure']].get('caption'):

                scene = plan['segments'][i]['scene']

                scene.pop('figure', None)

                scene['kind'] = 'method'

        return



    matches = {}

    for mark in marks:

        if not isinstance(mark, dict):

            continue

        i, figure = mark.get('i'), mark.get('figure')

        if type(i) is not int or i not in rows or type(figure) is not int or figure not in cards:

            continue

        match = {'figure': figure}

        region, anchor = mark.get('region'), mark.get('anchor')

        if (isinstance(region, list) and len(region) == 4 and

                all(type(v) in (int, float) and 0 <= v <= 1 for v in region) and

                0 < region[2] <= 0.85 and 0 < region[3] <= 0.85 and

                region[0]+region[2] <= 1 and region[1]+region[3] <= 1 and

                isinstance(anchor, str) and any(c.isalnum() for c in anchor) and rows[i]['text'].count(anchor) == 1):

            match.update(region=region, anchor=anchor)

        matches[i] = match



    ambiguous = set()

    for figure in cards:

        regions = [tuple(match.get('region', ())) for match in matches.values() if match['figure'] == figure]

        if len(regions) > 1 and (() in regions or len(set(regions)) != len(regions)):

            ambiguous.add(figure)

    for i in rows:

        scene = plan['segments'][i]['scene']

        writer_figure = rows[i]['figure']

        match = matches.get(i)

        if match is None or match['figure'] in ambiguous:

            # Visual refinement failed or was ambiguous: keep the writer's

            # caption-based assignment so one flaky vision pass cannot blank

            # every figure scene.

            if writer_figure in cards:

                scene.update(kind='figure', figure=writer_figure)

                scene.pop('region', None)

                scene.pop('anchor', None)

            else:

                scene.pop('figure', None)

                scene['kind'] = 'method'

            continue

        scene.update(kind='figure', **match)

        scene.pop('steps', None)

        scene.pop('layout', None)





class WriterUnavailable(RuntimeError):

    """Writer call kept failing: drop this round only, keep the pipeline alive."""



def write_plan(paper, assets, material, feedback):

    last = None

    for _ in range(3):

        user = material + ('\n请具体修正：' + feedback if feedback else '')

        try:

            return plan_for(daily.chat_occamy(WRITER, user, timeout=240, max_tokens=8500), paper, assets)

        except (ValueError, OSError, KeyError) as error:

            last = error

            feedback = f'上次输出未通过结构校验：{error}'

    raise WriterUnavailable(f'Occamy storyboard failed: {last}')





def read_json(path):

    return json.loads(path.read_text(encoding='utf-8-sig'))





def run_stage(args, folder, name):

    log = folder / f'{name}.log'

    env = {**os.environ, 'FFPROBE': str(APP / 'ffprobe.exe'), 'FFMPEG': daily.FFMPEG, 'PYTHONUTF8': '1'}

    with log.open('wb') as output:

        result = subprocess.run([str(a) for a in args], cwd=APP, env=env, stdout=output, stderr=subprocess.STDOUT)

    if result.returncode:

        tail = log.read_text(encoding='utf-8', errors='replace')[-1600:]

        raise RuntimeError(f'{name} failed ({result.returncode}): {tail}')





class DirectorUnavailable(RuntimeError):

    """Director returned an unusable verdict repeatedly: drop this round only."""



def review_and_validate(folder, result, plan, material):

    from PIL import Image, ImageDraw, ImageStat



    video = folder / result['video']

    fps = result['engine']['fps']

    # Time-based sampling works at any FPS and checks the new full-frame layouts.

    images = []

    sample_map = []

    sample_labels = []

    voice = read_json(folder/'vo.zh.json')

    scene_ends = []

    scene_at = 0

    for scene in voice['scenes']:

        milliseconds = max(scene['minSeconds']*1000, scene['leadInMs']+scene['durationMs']+scene['tailMs'])

        scene_at += max(1, int(milliseconds*fps/1000 + 0.5))

        scene_ends.append(scene_at/fps)

    scene_starts = [0.0, *scene_ends[:-1]]

    for index, (start, end) in enumerate(zip(scene_starts, scene_ends)):

        time = (start + end) / 2

        sample_map.append(f'第 {index+1} 格 {time:.1f}s 对应分镜 {index+1}')

        sample_labels.append(f'{index+1} | SCENE {index+1} | {time:.1f}s')

        png = subprocess.check_output([daily.FFMPEG, '-v', 'error', '-ss', str(time), '-i', str(video),

                                       '-frames:v', '1', '-vf', 'scale=426:240', '-f', 'image2pipe', '-vcodec', 'png', '-'])

        with Image.open(io.BytesIO(png)) as image:

            images.append(image.convert('RGB'))

    from PIL import ImageChops

    delta = [ImageStat.Stat(ImageChops.difference(a, b)).mean for a, b in zip(images, images[1:])]

    mean = sum(sum(d)/3 for d in delta)/len(delta)

    blank = [i for i, image in enumerate(images) if ImageStat.Stat(image.convert('L')).stddev[0] < 5]

    result['motion'] = {'delta_mean': mean, 'blank_frame_indexes': blank, 'fps': fps, 'sample_count': len(images)}

    result['checks']['motion_ok'] = not blank and mean >= 2

    if not result['checks']['motion_ok']:

        raise RuntimeError(f'Failed full-frame validation: {result["motion"]}')

    columns = 4

    rows = (len(images) + columns - 1) // columns

    sheet = Image.new('RGB', (426*columns, 260*rows), '#17212f')

    draw = ImageDraw.Draw(sheet)

    for i, image in enumerate(images):

        left, top = 426*(i%columns), 260*(i//columns)

        draw.text((left+8, top+3), sample_labels[i], fill='white')

        sheet.paste(image, (left, top+20))

    sheet_path = folder / 'director.jpg'

    sheet.save(sheet_path, quality=90)

    summary = []

    for i, segment in enumerate(plan['segments'], 1):

        scene = segment['scene']

        line = f'{i}. {scene["heading"]}｜完整旁白：{segment["text"]}'

        if scene.get('visual'):

            line += '｜讲解图要点：' + '；'.join(method_points(scene, segment['text']))

        if type(scene.get('figure')) is int:

            index = scene['figure']

            card = result['paper_assets']['cards'][index]

            line += f"｜实际素材 {index}，{visual_source(card)}"

            if card.get('page') and card.get('caption'):

                line += f"｜已核实 PDF 第 {card['page']} 页图注：{card['caption']}"

        summary.append(line)

    summary = '\n'.join(summary)

    import time

    last = None

    reasons = []

    for _ in range(3):

        try:

            verdict = parse_json(daily.chat_occamy_vision(REVIEWER, f'分镜和旁白、实际使用的素材：\n{summary}\n'+'\n'.join(sample_map)+f'\n\n论文材料：\n{material}',

                                 base64.b64encode(sheet_path.read_bytes()).decode('ascii'), timeout=240, max_tokens=4000))

            if type(verdict.get('pass')) is not bool:

                raise ValueError('Director returned a missing or non-boolean pass field')

            issues = verdict.get('issues')

            if not isinstance(issues, list):

                raise ValueError('Director returned a missing or non-list issues field')

            if verdict['pass']:

                if issues:

                    raise ValueError('Director returned pass=true with non-empty issues')

                verdict['issues'] = []

                return verdict

            if not issues:

                raise ValueError('Director returned pass=false with no issues')

            verdict['issues'] = director_issues(verdict, plan, material)

            return verdict

        except (OSError, ValueError, KeyError) as error:

            last = error

            reasons.append(f'{type(error).__name__}: {error}')

            time.sleep(2 * len(reasons))

    raise DirectorUnavailable(f'Occamy director unavailable after 3 attempts: {reasons[-1]} (previous: {reasons[:-1]})')





def mail_video(folder, result):

    sys.path.insert(0, str(ROOT.parent))

    import mail_notify



    video = folder / result['video']

    if video.stat().st_size > mail_notify.MAX_ATTACH:

        compressed = folder / 'daily-remotion-email.mp4'

        pending = folder / 'daily-remotion-email.pending.mp4'

        duration = result['duration']

        total = int(mail_notify.MAX_ATTACH * 8 * 0.88 / duration / 1000)

        audio = min(80, max(16, total//5))

        if total <= audio:

            raise RuntimeError('Cannot compress this video to the existing email service attachment limit')

        run_stage([daily.FFMPEG, '-v', 'error', '-y', '-i', video, '-map', '0:v:0', '-map', '0:a:0', '-c:v', 'libx264',

                   '-b:v', f'{total-audio}k', '-maxrate', f'{total-audio}k', '-bufsize', f'{total-audio}k',

                   '-c:a', 'aac', '-b:a', f'{audio}k', '-movflags', '+faststart', pending], folder, 'email-compression')

        dur, has_audio, wh = daily.probe(str(pending))

        if pending.stat().st_size > mail_notify.MAX_ATTACH or not has_audio or abs(dur-duration) > 0.15 or wh != (1280,720):

            raise RuntimeError('Compressed email attachment failed stream, duration or size validation')

        pending.replace(compressed)

        video = compressed

    if not mail_notify.build('Remotion attachment validation', 'Validate attachment locally', [str(video)]):

        raise RuntimeError('Email attachment could not be constructed')

    return video







def _ace_request(path, payload=None, timeout=30):

    data = json.dumps(payload).encode("utf-8") if payload is not None else None

    headers = {"Content-Type": "application/json"} if payload is not None else {}

    req = urllib.request.Request(ACE_URL + path, data=data, headers=headers)

    with urllib.request.urlopen(req, timeout=timeout) as r:

        return json.loads(r.read().decode("utf-8"))





def _ace_prompt(caption, duration, seed):

    """API-format ACE-Music graph, nodes copied from C:/Users/dev/ace_music_mcp.py."""

    return {

        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ACE_CKPT}},

        "2": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": caption}},

        "3": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": ""}},

        "4": {"class_type": "PrimitiveFloat", "inputs": {"value": float(duration)}},

        "5": {"class_type": "SeedNode", "inputs": {"seed": int(seed)}},

        "6": {"class_type": "AceMusicFlashGenerateABC", "inputs": {

            "clip": ["1", 1], "caption": ["2", 0], "lyrics": ["3", 0],

            "duration": ["4", 0], "seed": ["5", 0],

            "max_abc_tokens": 8192, "plan_mode": "generate",

            "plan_mode.plan_temperature": 1, "plan_mode.plan_top_k": 30,

            "plan_mode.plan_top_p": 0.9, "plan_mode.plan_repetition_penalty": 1,

            "plan_mode.plan_penalty_window": 0,

            "abc_temperature": 0.7, "abc_top_k": 30, "abc_top_p": 0.9,

            "abc_repetition_penalty": 1.005, "abc_penalty_window": 100,

            "loop_depth": 2}},

        "7": {"class_type": "TextEncodeAceMusicFlash", "inputs": {

            "clip": ["1", 1], "caption": ["2", 0], "lyrics": ["3", 0],

            "duration": ["4", 0], "seed": ["5", 0],

            "plan_mode.plan": ["6", 1], "abc": ["6", 0],

            "use_abc": True, "plan_mode": "use supplied plan",

            "music_temperature": 1, "music_top_k": 100, "music_top_p": 0.95,

            "music_repetition_penalty": 1.2, "music_penalty_window": 50,

            "abc_temperature": 0.7, "abc_top_k": 30, "abc_top_p": 0.9,

            "abc_repetition_penalty": 1.005, "abc_penalty_window": 100,

            "loop_depth": 2}},

        "8": {"class_type": "EmptyAceMusicFlashLatentAudio", "inputs": {

            "seconds": ["7", 1], "batch_size": 1}},

        "9": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["7", 0]}},

        "10": {"class_type": "KSampler", "inputs": {

            "model": ["1", 0], "seed": int(seed), "steps": 15, "cfg": 1.0,

            "sampler_name": "ab3", "scheduler": "simple",

            "positive": ["7", 0], "negative": ["9", 0],

            "latent_image": ["8", 0], "denoise": 1.0}},

        "11": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["10", 0], "vae": ["1", 2]}},

        "13": {"class_type": "SaveAudioAdvanced", "inputs": {

            "audio": ["11", 0], "filename_prefix": "daily_bgm", "format": "mp3",

            "format.quality": "V0"}},

    }





def _mean_volume_db(path):

    r = subprocess.run([daily.FFMPEG, "-hide_banner", "-i", str(path), "-af", "volumedetect",

                        "-f", "null", "-"], capture_output=True, text=True,

                       encoding="utf-8", errors="replace")

    m = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", r.stderr or "")

    return float(m.group(1)) if m else None





def _build_bgm_bed(raw, out, gain_db, seconds, crossfade):

    """Repeat the generated clip with crossfades into one quiet bed."""

    dur, has_audio, _ = daily.probe(str(raw))

    if not has_audio or dur < 4:

        raise RuntimeError("generated music invalid: duration=%s audio=%s" % (dur, has_audio))

    copies = max(1, math.ceil((seconds - crossfade) / max(0.1, dur - crossfade)))

    args = [daily.FFMPEG, "-y", "-v", "error"]

    for _ in range(copies):

        args += ["-i", str(raw)]

    parts = ["[%d:a]volume=%.2fdB[a%d]" % (i, gain_db, i) for i in range(copies)]

    mix = "a0"

    for i in range(1, copies):

        parts.append("[%s][a%d]acrossfade=d=%s:c1=tri:c2=tri[x%d]" % (mix, i, crossfade, i))

        mix = "x%d" % i

    args += ["-filter_complex", ";".join(parts), "-map", "[" + mix + "]",

             "-t", str(seconds), "-c:a", "libmp3lame", "-b:a", "192k",

             "-ar", "44100", "-ac", "2", str(out)]

    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")

    if r.returncode:

        raise RuntimeError("bgm bed ffmpeg failed: " + (r.stderr or "")[-300:])





def render_bgm(stage, paper, assets):

    """Generate one subtle instrumental bed per paper (cached; failure never blocks the video)."""

    cache = stage / "bgm.json"

    info = recovery.read(cache)

    if info:

        if not info.get("ok") or Path(info.get("path", "")).is_file():

            return info

    folder = stage / "bgm"

    folder.mkdir(parents=True, exist_ok=True)

    raw, bed = folder / "ace_raw.mp3", stage / "bgm.mp3"

    t0 = time.time()

    try:

        key = recovery.digest([str(paper.get("date", "")), assets["arxiv_id"], assets["pdf_sha256"], "bgm"])

        seed = int(key[:8], 16) % (2 ** 31 - 1)

        style = int(key[8:16], 16) % len(BGM_CAPTIONS)

        caption = BGM_CAPTIONS[style]

        res = _ace_request("/prompt", {"prompt": _ace_prompt(caption, BGM_SECONDS, seed),

                                       "client_id": "daily-bgm"}, timeout=30)

        if res.get("node_errors"):

            raise RuntimeError("ACE node errors: " + json.dumps(res["node_errors"], ensure_ascii=False)[:300])

        pid = res.get("prompt_id")

        if not pid:

            raise RuntimeError("ACE returned no prompt_id")

        deadline = time.time() + BGM_TIMEOUT

        audio = None

        while time.time() < deadline:

            time.sleep(5)

            h = _ace_request("/history/" + pid, timeout=30).get(pid)

            if not h:

                continue

            st = h.get("status") or {}

            if st.get("status_str") == "error":

                raise RuntimeError("ACE error: " + json.dumps(st.get("messages", []), ensure_ascii=False)[:300])

            audio = [a for o in (h.get("outputs") or {}).values() for a in (o.get("audio") or [])]

            if audio and st.get("completed"):

                break

            audio = None

        if not audio:

            raise RuntimeError("ACE timeout (%ss) waiting for music" % BGM_TIMEOUT)

        a = audio[0]

        q = urllib.parse.urlencode({"filename": a.get("filename", ""), "subfolder": a.get("subfolder", ""),

                                    "type": a.get("type", "output")})

        with urllib.request.urlopen(ACE_URL + "/view?" + q, timeout=120) as r:

            data = r.read()

        if len(data) < 20000:

            raise RuntimeError("ACE audio too small (%d bytes)" % len(data))

        raw.write_bytes(data)

        mean = _mean_volume_db(raw)

        gain = -18.0 if mean is None else max(-30.0, min(6.0, BGM_MEAN_DB - mean))

        _build_bgm_bed(raw, bed, gain, BGM_BED_SECONDS, BGM_CROSSFADE)

        dur, has_audio, _ = daily.probe(str(bed))

        if not has_audio or dur < 10:

            raise RuntimeError("bgm bed failed validation (%.1fs, audio=%s)" % (dur, has_audio))

        info = {"ok": True, "source": "ace-music-v1-flash", "path": str(bed), "caption": caption, "style": style,

                "seed": seed, "raw_seconds": round(daily.probe(str(raw))[0], 2),

                "bed_seconds": round(dur, 2), "raw_mean_db": mean, "gain_db": round(gain, 2),

                "elapsed_s": round(time.time() - t0, 1),

                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")}

        daily.log("bgm: ok style=%d seed=%d raw=%.1fs bed=%.1fs gain=%.1fdB %ss -> %s" % (

            style, seed, info["raw_seconds"], dur, gain, info["elapsed_s"], bed))

    except Exception as exc:

        info = {"ok": False, "error": str(exc)[:300], "elapsed_s": round(time.time() - t0, 1)}

        daily.log("bgm: unavailable (%s), continuing without background music" % str(exc)[:160])

    recovery.save(cache, info)

    return info

def render_round(folder, request, adopt_legacy):

    plan = read_json(request)['plan']

    speech = [os.environ.get(name) for name in ('TTS_URL', 'TTS_VOICE', 'TTS_MODEL_VERSION')]

    job, voice = folder/'job.json', folder/'vo.zh.json'



    def prepare():

        render_method_visuals(plan, folder)

        run_stage([daily.NODE, APP/'prepare.mjs', '--fresh', ROOT, request, folder], folder, 'prepare')



    key = recovery.completed(folder, 'prepare', recovery.digest([recovery.file_hash(request), speech]),

        lambda: recovery.job_artifacts(folder, [row['text'] for row in plan['segments']]),

        prepare, daily.log, adopt=adopt_legacy)



    def align():

        pending = folder/'vo.zh.pending.json'

        run_stage([APP/'.venv'/'Scripts'/'python.exe', '-X', 'utf8', APP/'align.py', job, pending,

                   '--model', Path(r'C:\transdub\models\faster-whisper-large-v3-turbo')], folder, 'alignment')

        read_json(pending)

        pending.replace(voice)



    key = recovery.completed(folder, 'alignment', key, lambda: [voice], align, daily.log)

    preview = folder/'preview-result.json'

    key = recovery.completed(folder, 'render', key, lambda: [preview, folder/'daily-remotion.mp4'],

        lambda: run_stage([daily.NODE, APP/'render.mjs', folder], folder, 'render'), daily.log)

    return preview, key





def produce(stage, out, paper, assets, batch, resume):

    source = paper_assets.paper_body(assets, str(ROOT))[:28000]

    material = evidence(paper, assets)

    number, feedback = recovery.next_round(stage, resume)

    if resume and recovery.read(resume/'rejected.json'):

        resume = None

    director_failures = 0

    writer_failures = 0

    for attempt in range(number, number + daily.MAX_ROUNDS):

        folder = resume if resume and attempt == number else stage/f'round-{attempt}'

        folder.mkdir(parents=True, exist_ok=True)

        daily.log(f'Remotion round {attempt}: {stage.name}')

        request = folder/'request.json'

        saved = recovery.read(request)

        storyboard = folder/'storyboard.json'

        plan = saved['plan'] if saved else recovery.read(storyboard)

        if plan is None:

            try:

                plan = write_plan(paper, assets, material, feedback)

            except WriterUnavailable as error:

                writer_failures += 1

                daily.log(f'Round {attempt} writer unavailable (streak {writer_failures}): {error}')

                if writer_failures >= 2 or attempt + 1 >= number + daily.MAX_ROUNDS:

                    raise

                feedback = f'Writer call failed ({error}); retrying with a fresh round.'

                continue

            recovery.save(storyboard, plan)

            writer_failures = 0

        issues = recovery.review_facts(folder, plan, source, daily.chat_occamy, parse_json, daily.log, method_points)

        if not issues and not saved:

            annotate(plan, assets)

            recovery.attach_concept_card(plan, assets)

            try:

                recovery.require_visual_coverage(plan, assets)

            except ValueError as error:

                issues = [f'{error}; 请重新选择与旁白对应的论文原图，并保留一张方法镜头使用 Krea2 概念图。']

            else:

                bg_path = stage/'background.json'

                bg = recovery.read(bg_path)

                if not bg or not Path(bg['path']).is_file():

                    _, bg = daily.render_background(str(stage/'background'), paper, assets)

                    recovery.save(bg_path, bg)


                bgm = render_bgm(stage, paper, assets)


                render_method_visuals(plan, folder)

                saved = {'plan': plan, 'manifest': {'date': batch, 'paper': paper['arxiv_id'],

                            'source': plan['source'], 'abs_url': plan['abs_url'],

                            'background': bg, 'bgm': bgm, 'paper_assets': assets}}

                recovery.save(request, saved)

        if not issues:

            if saved['manifest']['date'] != batch or saved['manifest']['paper'] != paper['arxiv_id']:

                raise ValueError('Resume folder contains a different paper')

            preview, key = render_round(folder, request, resume == folder)

            reviewed = folder/'reviewed-result.json'



            def inspect():

                result = read_json(preview)

                result['director'] = review_and_validate(folder, result, plan, material)

                recovery.save(reviewed, result)



            try:

                recovery.completed(folder, 'review', recovery.digest([key, REVIEWER]), lambda: [reviewed], inspect, daily.log)

            except DirectorUnavailable as error:

                director_failures += 1

                daily.log(f'Round {attempt} director unavailable (streak {director_failures}): {error}')

                if director_failures >= 2 or attempt + 1 >= number + daily.MAX_ROUNDS:

                    raise

                feedback = f'Director review returned an unusable verdict ({error}); round discarded, continuing with a rewrite.'

                recovery.save(folder/'rejected.json', {'feedback': feedback})

                continue

            director_failures = 0

            result = read_json(reviewed)

            if result['director']['pass']:

                video = mail_video(folder, result)

                result.update(video=manifest_io.posix_relpath(video, out), run_dir=manifest_io.posix_relpath(folder, out),

                              background=saved['manifest']['background'], bgm=saved['manifest'].get('bgm'), backend='occamy', round=attempt)

                recovery.save(out/'manifest.json', result)

                daily.log(f"PASS Remotion {result['video']} ({result['duration']:.2f}s)")

                try:

                    import tag_audit

                    audit = tag_audit.audit_tags(plan.get('title', ''))

                    (folder/'tag_audit.json').write_text(
                        json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf-8')

                    for bad in audit['错配项']:
                        daily.log(f"TAG-MISMATCH {bad}")

                    if audit['status'] == 'unregistered':
                        daily.log('TAG-AUDIT unregistered topic — add it to tag_audit.py before publishing')

                except Exception as audit_error:
                    daily.log(f'tag audit skipped: {audit_error}')

                return 0

            issues = result['director']['issues']

        feedback = '\n'.join(str(issue) for issue in issues) or '重新核对论文事实、画面与旁白。'

        recovery.save(folder/'rejected.json', {'feedback': feedback})

        daily.log(f'Round {attempt} declined: {feedback[:420]}')

    raise RuntimeError(f'Remotion did not pass review: {feedback[:600]}')





def main(args):

    out = Path(args.out) if args.out else ROOT/'out'

    batch = args.batch or date.today().isoformat()

    if date.fromisoformat(batch).isoformat() != batch:

        raise ValueError('Invalid paper batch date')

    paper = next((item for item in read_json(ROOT/'paper.json').get('items', []) if item.get('date') == batch), None)

    if paper is None:

        raise RuntimeError(f'No paper for selected batch {batch}')

    resume = Path(args.resume).resolve(strict=True) if args.resume else None

    if resume and not resume.is_relative_to((out/'runs').resolve()):

        raise ValueError('Resume folder must be inside this output root')

    request_path = resume/'request.json' if resume else None

    saved = read_json(request_path) if request_path and request_path.is_file() else None

    if saved and (saved['manifest']['date'] != batch or saved['manifest']['paper'] != paper['arxiv_id']):

        raise ValueError('Resume folder contains a different paper')

    assets = saved['manifest']['paper_assets'] if saved else paper_assets.load_cached_assets(paper, str(ROOT), str(ROOT/'figs'))

    if not assets:

        assets = paper_assets.prepare_paper_assets(paper, str(ROOT), str(ROOT/'figs'))

    identity = recovery.digest([paper['arxiv_id'], assets['pdf_sha256'], [x['sha256'] for x in assets['cards']]])[:16]

    stage = resume.parent if resume else out/'runs'/f'remotion-{batch}-{identity}'

    stage.mkdir(parents=True, exist_ok=True)

    with manifest_io.exclusive_lock(stage/'pipeline.lock') as acquired:

        if not acquired:

            raise RuntimeError('This paper is already being produced')

        return produce(stage, out, paper, assets, batch, resume)





if __name__ == '__main__':

    parser = argparse.ArgumentParser()

    parser.add_argument('--batch')

    parser.add_argument('--out')

    parser.add_argument('--resume')

    sys.exit(main(parser.parse_args()))

