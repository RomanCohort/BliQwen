import {existsSync} from 'node:fs';
import {mkdtemp, readFile, rename, rm, stat, writeFile} from 'node:fs/promises';
import {spawnSync} from 'node:child_process';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {bundle} from '@remotion/bundler';
import {makeCancelSignal, openBrowser, renderMedia, renderStill, selectComposition} from '@remotion/renderer';
import {durationMatches} from './duration.mjs';

const [folder, ...options] = process.argv.slice(2);
if (!folder) throw new Error('Usage: node render.mjs RUN_FOLDER [--stills]');
const root = path.resolve(folder);
const read = async (name) => JSON.parse(await readFile(path.join(root, name), 'utf8'));
const {scenes: sceneRows, ...job} = await read('job.json');
const voice = await read('vo.zh.json');
const stillsOnly = options.includes('--stills');
if (voice.version !== 2 || sceneRows.length !== voice.scenes.length || !sceneRows.length) {
  throw new Error('Incompatible voice timeline');
}
for (const [i, row] of sceneRows.entries()) {
  const scene = voice.scenes[i];
  if (scene.id !== row.id || scene.audio !== row.audio || scene.lines.length !== 1 || scene.lines[0].text !== row.text ||
      scene.lines[0].words.map((word) => word.w).join('') !== row.text ||
      (row.anchor && !Number.isFinite(scene.lines[0].anchors.focus) && !voice.meta.skippedAnchors?.includes(row.id))) {
    throw new Error(`Voice and storyboard mismatch in ${row.id}`);
  }
}
const props = {job: {...job, sceneRows}, voice};
const entryPoint = fileURLToPath(new URL('./src/index.tsx', import.meta.url));
const browserExecutable = process.env.REMOTION_CHROME ||
  [process.env.CHROME_BIN, 'C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].filter(Boolean).find(existsSync);
const bundleDir = await mkdtemp(path.join(root, '.remotion-bundle-'));
let browser;
const {cancel, cancelSignal} = makeCancelSignal();
process.on('SIGINT', cancel);
process.on('SIGTERM', cancel);

function probe(file) {
  const result = spawnSync(process.env.FFPROBE || 'ffprobe', ['-v', 'error', '-show_streams', '-show_format', '-of', 'json', file],
    {encoding: 'utf8', windowsHide: true});
  if (result.status !== 0) throw new Error(`ffprobe failed: ${result.error?.message || result.stderr}`);
  const data = JSON.parse(result.stdout);
  const video = data.streams.find((item) => item.codec_type === 'video');
  const audio = data.streams.find((item) => item.codec_type === 'audio');
  return {width: video?.width, height: video?.height, duration: Number(data.format.duration), audio: !!audio};
}

try {
  const serveUrl = await bundle({entryPoint, outDir: bundleDir, publicDir: path.join(root, 'assets'), onProgress: () => {}});
  browser = await openBrowser('chrome', {browserExecutable});
  const config = await selectComposition({serveUrl, id: 'DailyZH', inputProps: props, puppeteerInstance: browser});
  let next = 0;
  const fps = config.fps;
  const samples = [];
  for (const [i, scene] of voice.scenes.entries()) {
    const length = Math.max(1, Math.round(Math.max(scene.minSeconds*1000, scene.leadInMs+scene.durationMs+scene.tailMs)*fps/1000));
    const anchor = scene.lines[0].anchors.focus;
    if (anchor !== undefined) {
      const start = Math.round(anchor*fps/1000);
      samples.push([`${scene.id}-before`, next+Math.max(0,start-3)], [`${scene.id}-after`, next+Math.min(length-1,start+13)]);
    } else if (i === 0 || i === 4 || i === voice.scenes.length-1) {
      samples.push([scene.id, next+Math.floor(length/2)]);
    }
    next += length;
  }
  for (const [name, frame] of samples) {
    await renderStill({serveUrl, composition: config, frame, inputProps: props, puppeteerInstance: browser,
      output: path.join(root, `${name}.png`), cancelSignal});
  }
  if (!stillsOnly) {
    const output = path.join(root, 'daily-remotion.mp4');
    const draft = path.join(root, 'daily-remotion.rendering.mp4');
    let progress = -1;
    await renderMedia({serveUrl, composition: config, inputProps: props, puppeteerInstance: browser,
      codec: 'h264', pixelFormat: 'yuv420p', outputLocation: draft, concurrency: 3, cancelSignal,
      onProgress: (p) => {
        const step = Math.floor(10 * p.progress);
        if (step > progress) { progress = step; console.log(`Render ${step*10}%`); }
      }});
    const {width, height, duration, audio} = probe(draft);
    const durationOk = durationMatches(duration, config.durationInFrames, fps);
    const resolutionOk = width === 1280 && height === 720;
    if (!audio || !durationOk || !resolutionOk || (await stat(draft)).size <= 0) {
      throw new Error('Rendered MP4 failed stream, duration, resolution or size validation');
    }
    await rename(draft, output);
    const result = {date: job.date, paper: job.paper, title: job.title, source: job.source, abs_url: job.absUrl,
      video: path.basename(output), duration, resolution: `${width}x${height}`,
      engine: {renderer: 'remotion', continuous_lip_sync: false, fps}, paper_assets: job.paperAssets,
      background: {...job.backgroundInfo, path: `assets/${job.background}`}, source_run: job.sourceRun,
      director: {pass: null, status: 'pending'}, checks: {subtitle_eq_voice: true, duration_ok: durationOk,
        audio_present: audio, resolution_ok: resolutionOk, engine_ok: true, motion_ok: null},
      alignment: voice.meta, review_frames: Object.fromEntries(samples), published: false};
    const tempManifest = path.join(root, 'preview-result.pending.json');
    await writeFile(tempManifest, JSON.stringify(result, null, 2));
    await rename(tempManifest, path.join(root, 'preview-result.json'));
    console.log(output);
  }
} finally {
  process.off('SIGINT', cancel);
  process.off('SIGTERM', cancel);
  try {
    await browser?.close({silent: true});
  } finally {
    await rm(bundleDir, {recursive: true, force: true, maxRetries: 3});
  }
}
