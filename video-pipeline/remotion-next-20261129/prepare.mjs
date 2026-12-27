import {createHash} from 'node:crypto';
import {copyFile, mkdir, readFile, rename, stat, writeFile} from 'node:fs/promises';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {pathToFileURL} from 'node:url';

const json = async (file) => JSON.parse((await readFile(file, 'utf8')).replace(/^\uFEFF/, ''));
const kinds = new Set(['hook', 'method', 'figure', 'takeaway']);

function inside(root, name) {
  const result = path.resolve(root, name);
  const relative = path.relative(root, result);
  if (!relative || relative === '..' || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    throw new Error(`Path outside daily workspace: ${name}`);
  }
  return result;
}

export function sceneRows(spec, segments, figures) {
  if (!spec.scenes.length || spec.scenes.length !== segments.length) {
    throw new Error('Storyboard must specify one scene per existing WAV segment');
  }
  return spec.scenes.map(({kind, heading, figure, anchor, region, steps, pose, visual}, i) => {
    const {text, subtitle} = segments[i];
    if (!kinds.has(kind) || typeof heading !== 'string' || !heading.trim() || [...heading].length > 55 ||
      typeof text !== 'string' || !text.trim() || text !== subtitle) throw new Error(`Invalid scene ${i}`);
    if (figure !== undefined && (!Number.isInteger(figure) || !figures[figure])) throw new Error(`Invalid figure in scene ${i}`);
    if (kind === 'figure' && figure === undefined) throw new Error(`Missing figure in scene ${i}`);
    if (anchor !== undefined && (typeof anchor !== 'string' || !anchor.trim() || text.split(anchor).length !== 2)) {
      throw new Error(`Anchor must occur exactly once in scene ${i}`);
    }
    if (region !== undefined && (figure === undefined || kind !== 'figure' || !anchor || !Array.isArray(region) ||
        region.length !== 4 || region.some((v) => !Number.isFinite(v) || v < 0 || v > 1) ||
        region[2] <= 0 || region[3] <= 0 || region[0] + region[2] > 1 || region[1] + region[3] > 1)) {
      throw new Error(`Invalid focus region in scene ${i}`);
    }
    if (steps !== undefined && (kind !== 'method' || !Array.isArray(steps) || steps.length < 2 || steps.length > 3 ||
      steps.some((step) => typeof step !== 'string' || !step.trim() || [...step].length > 30) || new Set(steps).size !== steps.length)) {
      throw new Error(`Invalid method steps in scene ${i}`);
    }
    if (pose !== undefined && (typeof pose !== 'string' || !/^[a-z][a-z-]*$/.test(pose))) {
      throw new Error(`Invalid pose in scene ${i}`);
    }
    const number = String(i+1).padStart(2, '0');
    if (visual !== undefined && (kind !== 'method' || figure !== undefined || visual !== 'method-' + number + '.png')) {
      throw new Error('Invalid method visual in scene ' + i);
    }
    return {id: 's' + number, kind, heading, text, figure, anchor, region, steps, pose, visual};
  });
}

export function storyboardFromPlan(plan, manifest) {
  if (plan.abs_url !== manifest.abs_url || !Array.isArray(plan.segments) || !plan.segments.length) {
    throw new Error('Plan must target the same paper as the staged assets');
  }
  return {date: manifest.date, paper: manifest.paper, title: plan.title,
    scenes: plan.segments.map((segment, i, all) => {
      const chapter = i === 0 ? 'hook' : i === all.length-1 ? 'takeaway' : 'method';
      const card = segment.card?.replace(/\\/g, '/');
      const figure = card ? manifest.paper_assets.cards.findIndex((item) => item.path === card) : undefined;
      if (figure === -1) throw new Error(`Unknown figure for segment ${i+1}`);
      return segment.scene ?? {kind: chapter === 'method' && figure !== undefined ? 'figure' : chapter,
        heading: [...segment.text].slice(0, 40).join('').replace(/[。！？]$/, ''),
        figure: chapter === 'method' ? figure : undefined};
    })};
}

const MAX_SPEECH_CHARS = 80;

function speechChunks(text) {
  const chunks = [];
  let start = 0;
  const chars = [...text];
  while (chars.length - start > MAX_SPEECH_CHARS) {
    const floor = start + Math.floor(MAX_SPEECH_CHARS / 2);
    const target = start + MAX_SPEECH_CHARS;
    let sentence = 0;
    let clause = 0;
    let word = 0;
    for (let i = floor; i <= target; i++) {
      const before = chars[i - 1];
      const after = chars[i] || '';
      if (/[。！？!?；;\n]/u.test(before)) sentence = i;
      if (/[，、：]/u.test(before) || (/[,.]/u.test(before) && /\s/u.test(after))) clause = i;
      if (/\s|\p{Script=Han}/u.test(before) && !/^[。！？、，；：,.!?;:]$/u.test(after)) word = i;
    }
    let cut = sentence || clause || word;
    if (!cut) {
      cut = target;
      while (cut < chars.length && !/\s|[。！？；，、]|\p{Script=Han}/u.test(chars[cut])) cut++;
    }
    chunks.push(chars.slice(start, cut).join(''));
    start = cut;
  }
  return [...chunks, chars.slice(start).join('')].filter((part) => part.trim());
}

function wavParts(wav) {
  if (wav.length < 44 || wav.toString('ascii', 0, 4) !== 'RIFF' ||
      wav.readUInt32LE(4) + 8 !== wav.length || wav.toString('ascii', 8, 12) !== 'WAVE') {
    throw new Error('Incomplete WAV header');
  }
  let format;
  let data;
  for (let offset = 12; offset + 8 <= wav.length;) {
    const tag = wav.toString('ascii', offset, offset + 4);
    const size = wav.readUInt32LE(offset + 4);
    const end = offset + 8 + size;
    if (end > wav.length) throw new Error('Truncated WAV chunk');
    if (tag === 'fmt ') format = wav.subarray(offset + 8, end);
    if (tag === 'data') data = wav.subarray(offset + 8, end);
    offset = end + (size % 2);
  }
  if (!format || format.length < 16 || !data?.length || !format.readUInt16LE(2) ||
      !format.readUInt32LE(4) || !format.readUInt16LE(12) || data.length % format.readUInt16LE(12)) {
    throw new Error('WAV is missing valid audio frames');
  }
  return {format, data};
}

function joinWav(chunks) {
  if (chunks.length === 1) return chunks[0];
  const parts = chunks.map(wavParts);
  const format = parts[0].format;
  if (format.readUInt16LE() !== 1 || parts.some((part) => !format.equals(part.format))) {
    throw new Error('TTS returned inconsistent PCM formats');
  }
  const data = Buffer.concat(parts.map((part) => part.data));
  const prefix = Buffer.alloc(28 + format.length + format.length % 2);
  prefix.write('RIFF', 0);
  prefix.writeUInt32LE(prefix.length + data.length + data.length % 2 - 8, 4);
  prefix.write('WAVEfmt ', 8);
  prefix.writeUInt32LE(format.length, 16);
  format.copy(prefix, 20);
  prefix.write('data', prefix.length - 8);
  prefix.writeUInt32LE(data.length, prefix.length - 4);
  return Buffer.concat([prefix, data, Buffer.alloc(data.length % 2)]);
}

async function writeAtomic(file, bytes) {
  const pending = file + '.' + process.pid + '.pending';
  await writeFile(pending, bytes);
  await rename(pending, file);
}

async function requestVoice(url, voice, text) {
  const body = JSON.stringify({text, voice});
  for (let retry = 0; retry <= 1; retry++) {
    let retryable = false;
    try {
      const response = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body, redirect: 'error', signal: AbortSignal.timeout(300000)});
      if (response.ok) {
        const wav = Buffer.from(await response.arrayBuffer());
        wavParts(wav);
        return wav;
      }
      await response.body?.cancel();
      retryable = response.status === 429 || response.status >= 500;
      throw new Error('GPT-SoVITS returned HTTP ' + response.status);
    } catch (error) {
      const transient = retryable || error.name === 'TimeoutError' || error instanceof TypeError;
      if (retry || !transient) throw error;
      console.warn('Retrying one GPT-SoVITS request: ' + error.message);
      await delay(4000);
    }
  }
}

async function cachedWav(file, generate) {
  try {
    const cached = await readFile(file);
    wavParts(cached);
    return cached;
  } catch (error) {
    if (error.code && error.code !== 'ENOENT') throw error;
  }
  const wav = await generate();
  await writeAtomic(file, wav);
  return wav;
}

async function stagedNarration(cache, context, text, destination) {
  const requestFile = (kind, value) => path.join(cache, createHash('sha256')
    .update(JSON.stringify([context, kind, value])).digest('hex') + '.wav');
  const wav = await cachedWav(requestFile('scene', text), async () => {
    const chunks = [];
    for (const part of speechChunks(text)) {
      chunks.push(await cachedWav(requestFile('chunk', part), () => requestVoice(context.url, context.voice, part)));
    }
    return joinWav(chunks);
  });
  await writeAtomic(destination, wav);
}

export async function prepare(rootArg, manifestArg, specFile, outputArg, poseDir, options = {}) {
  const root = path.resolve(rootArg);
  const output = path.resolve(outputArg);
  const manifest = await json(inside(root, manifestArg));
  const input = await json(specFile);
  const spec = options.plan ? storyboardFromPlan(input, manifest) : input;
  if (manifest.paper !== spec.paper || manifest.date !== spec.date || manifest.director?.pass !== true) {
    throw new Error('Storyboard does not match the approved source cut');
  }
  const source = inside(root, path.join('out', manifest.run_dir));
  const preview = await json(inside(source, 'preview-manifest.json'));
  const assets = manifest.paper_assets;
  if (preview.status !== 'rendered' || !Array.isArray(assets.cards) || assets.arxiv_id !== manifest.paper ||
      manifest.background.paper_id !== manifest.paper || manifest.background.pdf_sha256 !== assets.pdf_sha256) {
    throw new Error('Missing or mismatched media provenance');
  }
  const segments = options.plan ? input.segments : preview.segments;
  const rows = sceneRows(spec, segments, assets.cards);
  const reuse = new Map(preview.segments.map((segment, i) => [segment.text, inside(source, `audio/seg${i}.wav`)]));
  const bg = manifest.background.path.replace(/\\/g, '/');
  const runPart = bg.toLowerCase().lastIndexOf('/out/runs/');
  if (runPart < 0) throw new Error('Missing run-specific background path');
  const bgPath = inside(root, bg.slice(runPart+1));
  return stage(root, output, manifest, spec.title, rows, bgPath, reuse, options.tts, poseDir, preview.tts?.voice);
}

async function stage(root, output, manifest, title, rows, bgPath, reuse, tts, poseDir, oldVoice, bgmPath) {
  const assets = manifest.paper_assets;
  let speechUrl;
  if (tts) {
    speechUrl = new URL(process.env.TTS_URL || 'http://127.0.0.1:8018/api/say');
    if (!['127.0.0.1', 'localhost', '[::1]'].includes(speechUrl.hostname) || !['http:', 'https:'].includes(speechUrl.protocol)) {
      throw new Error('The TTS endpoint must be on this machine');
    }
  }
  if (!speechUrl && rows.some((row) => !reuse.has(row.text))) {
    throw new Error('New narration requires the local GPT-SoVITS service (--tts)');
  }
  const cache = path.join(path.dirname(output), 'tts-cache');
  const ttsContext = speechUrl && {version: process.env.TTS_MODEL_VERSION || 'default',
    batch: manifest.date, pdfSha256: assets.pdf_sha256, paper: manifest.paper,
    url: speechUrl.toString(), voice: process.env.TTS_VOICE || oldVoice || 'mansui', chunking: 1};
  if (ttsContext) await mkdir(cache, {recursive: true});
  const media = path.join(output, 'assets');
  await mkdir(output, {recursive: true});
  await mkdir(media, {recursive: true});
  await copyFile(bgPath, path.join(media, 'background.png'));
  let bgmAsset;
  if (bgmPath) {
    try {
      await copyFile(bgmPath, path.join(media, 'bgm.mp3'));
      bgmAsset = 'bgm.mp3';
    } catch (error) {
      console.warn('BGM asset unavailable: ' + error.message);
    }
  }
  await copyFile(path.join(root, 'remotion-next-20261129', 'qr-romancohort.png'), path.join(media, 'qr-romancohort.png'));
  const figures = [];
  for (const [i, card] of assets.cards.entries()) {
    const original = inside(root, path.join('figs', card.path));
    const png = await readFile(original);
    const actual = createHash('sha256').update(png).digest('hex');
    if (actual !== card.sha256) throw new Error(`Figure hash mismatch: ${card.path}`);
    if (png.length < 24 || png.subarray(0, 8).toString('hex') !== '89504e470d0a1a0a') throw new Error(`Invalid PNG: ${card.path}`);
    const asset = `figure-${i+1}.png`;
    await copyFile(original, path.join(media, asset));
    figures.push({asset, page: card.page, label: card.caption || `提取图卡 ${i+1}`, sha256: actual,
      width: png.readUInt32BE(16), height: png.readUInt32BE(20), source: card.source});
  }
  const characterRoot = inside(root, 'shared/character');
  const stagedPoses = new Set();
  const character = await json(inside(root, 'shared/character/manifest.json')).catch((e) => {
    if (e.code === 'ENOENT') return null;
    throw e;
  });
  async function stagePose(pose, custom = false) {
    const file = character?.poses?.[pose] || 'poses/' + pose + '.webp';
    const asset = pose + (custom ? '.webp' : path.extname(file));
    if (!stagedPoses.has(asset)) {
      const source = custom ? inside(path.resolve(poseDir), asset) : inside(characterRoot, file);
      await copyFile(source, path.join(media, asset));
      stagedPoses.add(asset);
    }
    return asset;
  }
  const poses = Object.create(null);
  if (!poseDir) {
    for (const name of Object.keys(character?.poses ?? {})) {
      if (!/^[a-z][a-z-]*$/.test(name)) continue;
      try {
        poses[name] = await stagePose(name);
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
    }
  }
  for (const [i, row] of rows.entries()) {
    row.audio = `seg${i}.wav`;
    const destination = path.join(media, row.audio);
    if (reuse.has(row.text)) {
      await copyFile(reuse.get(row.text), destination);
    } else {
      try {
        await stagedNarration(cache, ttsContext, row.text, destination);
      } catch (error) {
        throw new Error('TTS failed in ' + row.id + ': ' + error.message, {cause: error});
      }
    }
    if (row.visual) await stat(inside(media, row.visual));
    const requestedPose = row.pose;
    const pose = requestedPose ?? ({hook: 'greeting', figure: 'reading'}[row.kind] || 'explaining');
    row.pose = await stagePose(pose, Boolean(poseDir && requestedPose));
    if (requestedPose) row.preferredPose = true;
  }
  const job = {title: title || manifest.title, paper: manifest.paper, date: manifest.date, bgm: bgmAsset,
    background: 'background.png', figures, poses, scenes: rows, paperAssets: assets, backgroundInfo: manifest.background,
    source: manifest.source, absUrl: manifest.abs_url, sourceRun: manifest.run_dir};
  await writeAtomic(path.join(output, 'job.json'), JSON.stringify(job, null, 2));
  return job;
}

async function fresh(rootArg, inputFile, outputArg) {
  const root = path.resolve(rootArg);
  const {manifest, plan} = await json(inputFile);
  const assets = manifest.paper_assets;
  if (manifest.paper !== assets.arxiv_id || manifest.background.paper_id !== manifest.paper ||
      manifest.background.pdf_sha256 !== assets.pdf_sha256) throw new Error('Mismatched fresh media provenance');
  const spec = storyboardFromPlan(plan, manifest);
  const rows = sceneRows(spec, plan.segments, assets.cards);
  const bg = inside(root, path.relative(root, manifest.background.path));
  let bgm;
  if (manifest.bgm?.ok && manifest.bgm.path) {
    try { bgm = inside(root, path.relative(root, manifest.bgm.path)); } catch (error) { bgm = undefined; }
  }
  return stage(root, path.resolve(outputArg), manifest, plan.title, rows, bg, new Map(), true, undefined, undefined, bgm);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const args = process.argv.slice(2);
  if (args[0] === '--fresh') {
    await fresh(...args.slice(1));
  } else {
  const [root, manifest, spec, output, poseDir] = args.filter((value) => !value.startsWith('--'));
  if (!output) throw new Error('Usage: node prepare.mjs DAILY_ROOT MANIFEST STORYBOARD_OR_PLAN OUTPUT [POSE_DIRECTORY] [--plan] [--tts]');
  await prepare(root, manifest, spec, output, poseDir, {plan: args.includes('--plan'), tts: args.includes('--tts')});
  }
}
