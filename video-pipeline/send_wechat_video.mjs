import fs from "node:fs/promises";
import crypto from "node:crypto";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { spawnSync } from "node:child_process";

const require = createRequire(import.meta.url);

const filePath = process.argv[2];
if (!filePath) throw new Error("video path required");
const file = await fs.readFile(filePath);
const filekey = crypto.randomBytes(16).toString("hex");
const key = crypto.randomBytes(16);
const aeskey = key.toString("hex");
const filesize = Math.ceil((file.length + 1) / 16) * 16;
const sshArgs = [
  "-o","BatchMode=yes","-o","StrictHostKeyChecking=accept-new",
  "-o","UserKnownHostsFile=C:/ProgramData/qwen-tunnel/known_hosts",
  "-o","ConnectTimeout=20","-i","C:/ProgramData/qwen-tunnel/id_ed25519",
  "root@47.79.124.117",
];
const remote = mode =>
  "NODE_OPTIONS='--dns-result-order=ipv4first --no-network-family-autoselection' " +
  "node /opt/wechat-bridge/video-transfer.mjs " + mode;
function serverCall(mode, payload) {
  // Windows execFileSync pipes can keep the ssh child alive even after the
  // remote command exits. Passing real file descriptors avoids that hang.
  const syncFs = require("node:fs");
  const prefix = path.join(os.tmpdir(), "wechat-video-transfer-" + mode + "-");
  const inputPath = prefix + crypto.randomBytes(4).toString("hex") + ".json";
  const outputPath = inputPath + ".out";
  const errorPath = inputPath + ".err";
  syncFs.writeFileSync(inputPath, JSON.stringify(payload));
  let inputFd, outputFd, errorFd;
  try {
    inputFd = syncFs.openSync(inputPath, "r");
    outputFd = syncFs.openSync(outputPath, "w");
    errorFd = syncFs.openSync(errorPath, "w");
    const result = spawnSync("C:\\Windows\\System32\\OpenSSH\\ssh.exe",
      [...sshArgs, remote(mode)], {
        stdio: [inputFd, outputFd, errorFd], timeout: 60000, windowsHide: true,
      });
    if (result.error || result.status !== 0) {
      throw new Error("ssh " + mode + " failed: " +
        (result.error?.code || ("exit " + result.status)) + " " +
        syncFs.readFileSync(errorPath, "utf8").trim().slice(0, 300));
    }
    const out = syncFs.readFileSync(outputPath, "utf8");
    return JSON.parse(out.trim().split(/\r?\n/).at(-1));
  } finally {
    for (const fd of [inputFd, outputFd, errorFd]) {
      if (fd !== undefined) try { syncFs.closeSync(fd); } catch {}
    }
    for (const p of [inputPath, outputPath, errorPath]) {
      try { syncFs.unlinkSync(p); } catch {}
    }
  }
}
const descriptor = serverCall("prepare", {
  filekey, aeskey, rawsize: file.length,
  rawfilemd5: crypto.createHash("md5").update(file).digest("hex"),
  filesize,
});
const cdnUrl = descriptor.uploadFullUrl ||
  "https://novac2c.cdn.weixin.qq.com/c2c/upload?encrypted_query_param=" +
  encodeURIComponent(descriptor.uploadParam) + "&filekey=" + encodeURIComponent(filekey);
const cipher = crypto.createCipheriv("aes-128-ecb", key, null);
const encrypted = Buffer.concat([cipher.update(file), cipher.final()]);
let downloadEncryptedQueryParam = "";
let lastError = "CDN upload failed";
for (let attempt = 0; attempt < 3; attempt++) {
  try {
    const response = await fetch(cdnUrl, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: new Uint8Array(encrypted),
      signal: AbortSignal.timeout(120000),
    });
    if (response.status !== 200) {
      lastError = "CDN HTTP " + response.status;
      if (response.status >= 400 && response.status < 500) break;
    } else {
      downloadEncryptedQueryParam = response.headers.get("x-encrypted-param") || "";
      if (downloadEncryptedQueryParam) break;
      lastError = "CDN response missing upload token";
    }
  } catch (error) { lastError = error.name || "CDN request failed"; }
  if (attempt < 2) await new Promise(resolve => setTimeout(resolve, 1500 * (attempt + 1)));
}
if (!downloadEncryptedQueryParam) throw new Error(lastError);
const pathFileIndex = process.argv.indexOf("--path-file");
const pathText = pathFileIndex >= 0 && process.argv[pathFileIndex + 1]
  ? await fs.readFile(process.argv[pathFileIndex + 1], "utf8")
  : "";
const result = serverCall("send", {
  filekey, aeskey, filesize, downloadEncryptedQueryParam,
  videoPath: filePath, sendPath: process.argv.includes("--send-path"), pathText,
});
if (!result.ok || !result.videoMessageId) throw new Error("WeChat video send was not confirmed");
console.log("WECHAT_VIDEO_SENT " + result.videoMessageId + " bytes=" + file.length);
if (result.pathMessageId) console.log("WECHAT_PATH_SENT " + result.pathMessageId);

