// Design tokens (3Blue1Brown-rooted, technical): near-black backdrop, grayscale structure, and a few
// semantic accents whose meaning is fixed for the whole film (the same symbol has the same colour in
// equations, diagrams and captions).
//   accent    = the method / "ours"            (default cyan)
//   accent2   = the key input / concept        (default amber)
//   highlight = the one thing to look at now   (default orange; use sparingly)
// Categorical colours (`series`) are only for data charts with many groups.
import { Easing } from "remotion";

// Scheduled Windows renders use installed fonts and do not require a CDN.
const CJK_SYS = `"PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif`;
const withZh = (f: string) => `${f}, ${CJK_SYS}`;

/** On-screen text language. Add a code here (and a text block in each scene) to support another language. */
export type Lang = "en" | "zh";

export const font = {
  sans: withZh('"Segoe UI"'),
  serif: withZh('Georgia'),
  mono: withZh('Consolas'),
  zh: CJK_SYS,
  hand: withZh('"Segoe Print"'),
};

export const color = {
  bg: "#0B0E13",
  bgLift: "#111823",
  bgDeep: "#07090C",
  panel: "rgba(255,255,255,0.028)",
  panelBorder: "rgba(255,255,255,0.09)",
  grid: "rgba(255,255,255,0.05)",
  gridStrong: "rgba(255,255,255,0.12)",
  text: "#ECEFF4",
  text2: "#A7B0BB",
  text3: "#6B7581",
  // semantic accents (keep katex-colors.css in sync)
  accent: "#5CC8E8",
  accentSoft: "rgba(92,200,232,0.16)",
  accentGlow: "rgba(92,200,232,0.45)",
  accent2: "#F5C862",
  accent2Soft: "rgba(245,200,98,0.14)",
  accent2Glow: "rgba(245,200,98,0.35)",
  highlight: "#FF8A4C",
  highlightSoft: "rgba(255,138,76,0.16)",
  highlightGlow: "rgba(255,138,76,0.5)",
  // neutral roles
  baseline: "#8A939E", // "the other methods" in charts
  chance: "#5E6874",
  // categorical series (data charts only)
  series: ["#6FA8FF", "#F2A07B", "#6FD6B0", "#B69CFF", "#ECEFF4", "#FF6B6B"],
};

export const layout = {
  w: 1920,
  h: 1080,
  marginX: 120,
  marginTop: 96,
  headlineTop: 100,
  captionBottom: 58,
  footnoteBottom: 166,
  // content must stay above this y so captions + footnote never collide
  contentBottom: 860,
};

export const type = {
  display: 88,
  headline: 54,
  h2: 40,
  body: 30,
  small: 24,
  micro: 19,
  caption: 40,
};

// Motion presets. "smooth" approximates 3Blue1Brown's default rate function.
export const ease = {
  smooth: Easing.bezier(0.45, 0.0, 0.25, 1.0),
  out: Easing.bezier(0.16, 1, 0.3, 1),
  inOut: Easing.bezier(0.65, 0, 0.35, 1),
  spring: Easing.spring({ damping: 200 }),
};

export const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;
