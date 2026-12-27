import React, {useMemo} from 'react';
import {AbsoluteFill, Html5Audio, Img, Sequence, interpolate, staticFile, useCurrentFrame} from 'remotion';
import {Captions} from './upstream/components/Captions';
import {color, font, clamp} from './upstream/theme';
import {SceneProvider, useAnchor} from './upstream/timeline/SceneContext';
import {buildTimeline, type TimedScene, type TimedWord, type Timeline, type VOFile} from './upstream/timeline/timeline';

export type Figure = {asset: string; page: number; label: string; width: number; height: number; source?: string};
export type Row = {id: string; kind: 'hook' | 'method' | 'figure' | 'takeaway';
  heading: string; text: string; figure?: number; anchor?: string; pose?: string; visual?: string;
  preferredPose?: boolean; region?: [number, number, number, number]; steps?: string[]};
export type DailyProps = {job: {title: string; paper: string; date: string; background?: string; bgm?: string;
  sceneRows: Row[]; figures: Figure[]; poses?: Record<string, string>}; voice: VOFile};

// --- occamy family overlay: model badges + outro card ---------------------------------
const MODEL_BADGES: {test: RegExp; label: string; mark: string; color: string}[] = [
  {test: /DeepSeek/i, label: 'DeepSeek', mark: 'DS', color: '#6FA8FF'},
  {test: /Qwen\s?4|qwen\s?三十五|qwen\s?35/i, label: 'Qwen4', mark: 'Q', color: '#6FD6B0'},
  {test: /Qwen3|qwen\s?三|Embeddings/i, label: 'Qwen3 Embed', mark: 'Q', color: '#6FD6B0'},
  {test: /MOSS\s?Image/i, label: 'MOSS-Image', mark: 'M', color: '#B69CFF'},
  {test: /GPT\s?SoVITS/i, label: 'GPT-SoVITS', mark: 'G', color: '#F2A07B'},
  {test: /Whisper/i, label: 'Whisper', mark: 'W', color: '#F5C862'},
];

function ModelBadges({text}: {text: string}) {
  const hits = MODEL_BADGES.filter((item) => item.test.test(text));
  if (!hits.length) return null;
  return <div style={{position: 'absolute', right: 38, top: 116, display: 'flex', flexDirection: 'column',
    gap: 8, alignItems: 'flex-end', zIndex: 2}}>
    {hits.map((item) => <div key={item.label} style={{display: 'flex', alignItems: 'center', gap: 8,
      padding: '6px 11px', borderRadius: 999, border: '1px solid ' + item.color + '66',
      background: '#0B0E13D9', color: '#ECEFF4', fontSize: 15, letterSpacing: '0.04em',
      boxShadow: '0 6px 18px rgba(0,0,0,0.35)'}}>
      <span style={{width: 22, height: 22, borderRadius: 6, display: 'flex', alignItems: 'center',
        justifyContent: 'center', background: item.color, color: '#0B0E13', fontWeight: 800,
        fontFamily: font.mono, fontSize: 13}}>{item.mark}</span>
      {item.label}
    </div>)}
  </div>;
}

function BgmBed({src, totalFrames}: {src: string; totalFrames: number}) {
  const fadeIn = Math.min(24, Math.max(1, Math.floor(totalFrames / 4)));
  const fadeOutStart = Math.max(fadeIn + 1, totalFrames - 45);
  const volume = (frame: number) => interpolate(Math.min(frame, totalFrames),
    [0, fadeIn, fadeOutStart, totalFrames], [0, 1, 1, 0], clamp);
  return <Html5Audio src={staticFile(src)} loop volume={volume}/>;
}

function OutroCard({vo, totalFrames}: {vo: VOFile; totalFrames: number}) {
  const frame = useCurrentFrame();
  const start = 0;
  const opacity = frame < totalFrames - 45 ? 0 : interpolate(frame, [totalFrames - 45, totalFrames - 27], [0, 1], clamp);
  if (frame < start) return null;
  return <div style={{position: 'absolute', inset: 0, pointerEvents: 'none', opacity, zIndex: 3}}>
    <div style={{position: 'absolute', left: 54, top: 168, width: 420,
      padding: '20px 22px', borderRadius: 16, border: '1px solid ' + color.accent + '55',
      background: 'linear-gradient(135deg,#0B0E13F2,#121D2BF2)',
      boxShadow: '0 18px 50px rgba(0,0,0,0.45)'}}>
      <div style={{fontSize: 15, color: color.accent, letterSpacing: '0.18em'}}>OCCAMY 小小姐</div>
      <div style={{marginTop: 10, fontSize: 27, fontWeight: 700}}>一份迟来的自我介绍</div>
      <div style={{marginTop: 18, display: 'flex', alignItems: 'center', gap: 14}}>
        <Img src={staticFile('qr-romancohort.png')} style={{width: 92, height: 92, borderRadius: 8,
          background: '#ECEFF4', padding: 3}}/>
        <div style={{fontSize: 16, color: color.text, lineHeight: 1.5}}>
          <div style={{color: color.text2, fontSize: 13}}>我的网站</div>
          <div style={{fontFamily: font.mono, fontSize: 15, wordBreak: 'break-all'}}>https://www.romancohort.cloud/</div>
        </div>
      </div>
    </div>
  </div>;
}

const labels = {hook: '本期问题', method: '方法拆解', figure: '原图解读', takeaway: '本期结论'};
const mediaWidth = 900;
const mediaHeight = 310;

const poseOrder = {
  hook: ['greeting', 'thinking', 'surprised', 'default'],
  method: ['explaining', 'thinking', 'default', 'reading'],
  figure: ['reading', 'explaining', 'thinking', 'default'],
  takeaway: ['closed-eye-smile', 'explaining', 'tea', 'proud-wink'],
};

type PoseCue = {from: number; asset: string};

function poseAccent(text: string) {
  if (/意外的是|出乎意料|令人意外|没想到/.test(text)) return 'surprised';
  if (/不好意思|有点害羞/.test(text)) return 'shy';
  if (/赌气|有点不开心/.test(text)) return 'pouting';
  if (/图中|横轴|纵轴|这张图|表中|这条曲线/.test(text)) return 'reading';
  if (/为什么|有没有|仍需|尚待|局限|遗憾|值得注意/.test(text)) return 'thinking';
}

function poseBoundaries(scene: TimedScene, fps: number) {
  const minHold = Math.round(4.5 * fps);
  const interval = Math.round(6 * fps);
  const maxHold = 8 * fps;
  const words = scene.lines.flatMap((line) => line.words);
  const pauses = words.filter((word, i) => i > 0 && (
    /[。！？；，、：!?;,:]\s*$/.test(words[i - 1].w) ||
    word.from - words[i - 1].to >= 0.18 * fps
  ));
  const boundaries = [0];
  let from = 0;
  while (scene.durationInFrames - from >= minHold * 2) {
    const last = Math.min(from + maxHold, scene.durationInFrames - minHold);
    const target = Math.min(from + interval, last);
    const nearest = (candidates: TimedWord[]) => candidates.reduce<number | undefined>((best, word) => {
      if (word.from < from + minHold || word.from > last) return best;
      return best === undefined || Math.abs(word.from - target) < Math.abs(best - target) ? word.from : best;
    }, undefined);
    from = nearest(pauses) ?? nearest(words) ?? target;
    boundaries.push(from);
  }
  return {boundaries, words};
}

export function buildPoseTracks(job: DailyProps['job'], timeline: Timeline): PoseCue[][] {
  const fallback = job.sceneRows.at(-1)?.pose ?? job.sceneRows.find((row) => row.pose)?.pose;
  const library = job.poses ?? {};
  let previous: string | undefined;
  return timeline.scenes.map((scene, index) => {
    const row = job.sceneRows[index];
    const base = row.pose ?? fallback;
    if (Object.keys(library).length < 2) return base ? [{from: 0, asset: base}] : [];
    const {boundaries, words} = poseBoundaries(scene, timeline.fps);
    const order = poseOrder[row.kind];
    return boundaries.flatMap((from, cue) => {
      const first = cue === 0;
      const end = boundaries[cue + 1] ?? scene.durationInFrames;
      const text = words.filter((word) => word.from >= from && word.from < end).map((word) => word.w).join('');
      const bookend = row.kind === 'hook' || row.kind === 'takeaway';
      const accent = first && bookend ? undefined : poseAccent(text);
      const offset = ((bookend ? 0 : index) + cue) % order.length;
      const rotated = order.slice(offset).concat(order.slice(0, offset));
      const names = accent ? [accent, ...rotated] : rotated;
      const choices = [...names.map((name) => library[name]), base].filter(Boolean);
      const asset = (first && row.preferredPose ? base : choices.find((choice) => choice !== previous))
        ?? choices[0];
      if (!asset || (asset === previous && cue > 0)) return [];
      previous = asset;
      return [{from, asset}];
    });
  });
}

function figureCredit(figure: Figure) {
  if (figure.source === 'krea2') return 'Krea2 概念插图';
  if (figure.source === 'textcard') return '论文文字摘录';
  if (figure.source === 'page-render') return '论文页面 · PDF 第 ' + figure.page + ' 页';
  if (!figure.page) return '补充插图';
  return '论文原图 · PDF 第 ' + figure.page + ' 页 · ' + figure.label;
}

function Scene({row, job, index, poses}: {
  row: Row; job: DailyProps['job']; index: number; poses: PoseCue[];
}) {
  const frame = useCurrentFrame();
  const anchor = useAnchor('focus', -1);
  const reveal = anchor < 0 ? 0 : interpolate(frame, [anchor, anchor + 12], [0, 1], clamp);
  const entering = interpolate(frame, [0, 9], [0, 1], clamp);
  const figure = row.figure === undefined ? undefined : job.figures[row.figure];
  const scale = figure ? Math.min(mediaWidth / figure.width, mediaHeight / figure.height) : 1;
  const [x, y, w, h] = row.region ?? [0, 0, 1, 1];
  const sceneWithBackdrop = row.kind === 'hook' || row.kind === 'takeaway';
  let pose = poses[0]?.asset;
  for (const cue of poses) {
    if (cue.from > frame) break;
    pose = cue.asset;
  }
  const credit = figure ? figureCredit(figure) : row.visual ? '讲解示意 · 根据论文与旁白整理' : undefined;
  const label = row.kind === 'figure' && figure && !credit?.startsWith('论文原图') ? labels.method : labels[row.kind];
  return <AbsoluteFill>
    {sceneWithBackdrop && job.background ? <>
      <Img src={staticFile(job.background)} style={{position: 'absolute', inset: 0,
        width: '100%', height: '100%', objectFit: 'cover'}}/>
      <AbsoluteFill style={{background: 'linear-gradient(90deg,#090e16 5%,#090e16ec 48%,#11172295 100%)'}}/>
    </> : <AbsoluteFill style={{background: 'radial-gradient(ellipse at 88% 68%, #142738 0%, transparent 51%)'}}/>}
    <div style={{position: 'absolute', top: 35, left: 54, right: 54, display: 'flex',
      justifyContent: 'space-between', fontSize: 18, color: color.text2, letterSpacing: '0.08em'}}>
      <span>计算生物学日报</span><span style={{fontFamily: font.mono}}>arXiv:{job.paper} · {job.date}</span>
    </div>
    <div style={{position: 'absolute', left: 54, right: 54, top: 77, height: 2, background: color.gridStrong}}>
      <div style={{height: '100%', width: (100 * (index + 1) / job.sceneRows.length) + '%', background: color.accent}}/>
    </div>
    <div style={{position: 'absolute', inset: '99px 54px 130px', opacity: entering}}>
      <div style={{fontSize: 16, color: color.accent, letterSpacing: '0.16em'}}>{label}</div>
      <h1 style={{fontSize: sceneWithBackdrop ? 50 : 42, maxWidth: sceneWithBackdrop ? 805 : mediaWidth,
        lineHeight: 1.18, margin: '12px 0 0'}}>{row.heading}</h1>
      {(figure || row.visual) && <div style={{position: 'absolute', left: 0, top: 134, width: mediaWidth,
        height: mediaHeight, boxSizing: 'border-box', display: 'flex', alignItems: 'center',
        justifyContent: 'center', overflow: 'hidden', background: figure ? '#f4f6f7' : '#111d2a',
        border: '1px solid ' + (figure ? '#8399ac' : color.panelBorder), borderRadius: 12}}>
        {figure ? <div style={{position: 'relative', flexShrink: 0, width: figure.width * scale,
          height: figure.height * scale, transform: 'scale(' + (1 + (row.region ? reveal * 0.17 : 0)) + ')',
          transformOrigin: (100 * (x + w / 2)) + '% ' + (100 * (y + h / 2)) + '%'}}>
          <Img src={staticFile(figure.asset)} style={{display: 'block', width: '100%', height: '100%'}}/>
          {row.region && <div style={{position: 'absolute', left: (x * 100) + '%', top: (y * 100) + '%',
            width: (w * 100) + '%', height: (h * 100) + '%', boxSizing: 'border-box',
            border: '3px solid #d35f25', opacity: reveal, borderRadius: 4}}/>}
        </div> : <Img src={staticFile(row.visual!)} style={{width: '100%', height: '100%', objectFit: 'contain'}}/>}
      </div>}
      {credit && <div style={{position: 'absolute', top: 456, left: 0, width: mediaWidth, color: color.text2,
        fontSize: 16, overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis'}}>
        {credit}
      </div>}
      {!figure && !row.visual && row.steps && <div style={{display: 'flex', gap: 16, marginTop: 58, maxWidth: mediaWidth}}>
        {row.steps.map((step, i) => <div key={step} style={{flex: 1, borderRadius: 14,
          border: '1px solid ' + (i === 1 && reveal > 0 ? color.accent : color.panelBorder),
          background: color.panel, padding: '25px 22px', fontSize: 28, minHeight: 116}}>{step}</div>)}
      </div>}
      {sceneWithBackdrop && <div style={{marginTop: 38, maxWidth: 650,
        borderLeft: '3px solid ' + color.accent, paddingLeft: 18, lineHeight: 1.4,
        color: color.text2, fontSize: 22}}>{job.title}</div>}
    </div>
    <ModelBadges text={row.heading + ' ' + row.text}/>
    {pose && <Img src={staticFile(pose)} style={{position: 'absolute', right: 35,
      bottom: sceneWithBackdrop ? 112 : 120, width: sceneWithBackdrop ? 310 : 246,
      height: sceneWithBackdrop ? 380 : 345, objectFit: 'contain', objectPosition: 'bottom'}}/>}
  </AbsoluteFill>;
}

export const Daily: React.FC<DailyProps> = ({job, voice}) => {
  const timeline = useMemo(() => buildTimeline(voice), [voice]);
  const poseTracks = useMemo(() => buildPoseTracks(job, timeline), [job, timeline]);
  return <AbsoluteFill style={{background: color.bg, color: color.text, fontFamily: font.zh}}>
    {job.bgm && <BgmBed src={job.bgm} totalFrames={timeline.durationInFrames}/>}
    {timeline.scenes.map((scene, i) => <Sequence key={scene.id} from={scene.from}
      durationInFrames={scene.durationInFrames} name={scene.id}>
      <SceneProvider scene={scene} lang="zh"><Scene row={job.sceneRows[i]} job={job} index={i} poses={poseTracks[i]}/></SceneProvider>
      {scene.audio && <Html5Audio src={staticFile(scene.audio.src)}/>}
    </Sequence>)}
    <div style={{position: 'absolute', height: 112, left: 0, right: 0, bottom: 0,
      background: 'linear-gradient(0deg,#080c13 40%,#080c1300)'}}/>
    <Captions timeline={timeline} zh fontFamily={font.zh} maxWidth={1160}/>
    <OutroCard vo={voice} totalFrames={timeline.durationInFrames}/>
  </AbsoluteFill>;
};
