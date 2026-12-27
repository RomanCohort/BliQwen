import fs from "node:fs/promises";
import crypto from "node:crypto";

const filePath = process.argv[2];
if (!filePath) throw new Error("video path required");
const sendPath = process.argv.includes("--send-path");
const file = await fs.readFile(filePath);
const filekey = crypto.randomBytes(16).toString("hex");
const key = crypto.randomBytes(16);
const aeskey = key.toString("hex");
const filesize = Math.ceil((file.length + 1) / 16) * 16;
const rawfilemd5 = crypto.createHash("md5").update(file).digest("hex");

async function bridgeCall(mode, payload) {
  const response = await fetch("http://127.0.0.1:18099/" + mode, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(30000),
  });
  const text = await response.text();
  if (!response.ok) throw new Error(`${mode} bridge HTTP ${response.status}: ${text.slice(0, 200)}`);
  return JSON.parse(text);
}

const descriptor = await bridgeCall("prepare", {
  filekey, aeskey, rawsize: file.length, rawfilemd5, filesize,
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
const result = await bridgeCall("send", {
  filekey, aeskey, filesize, downloadEncryptedQueryParam, videoPath: filePath, sendPath,
});
if (!result.ok || !result.videoMessageId) throw new Error("WeChat video send was not confirmed");
console.log("WECHAT_VIDEO_SENT " + result.videoMessageId + " bytes=" + file.length);
if (result.pathMessageId) console.log("WECHAT_PATH_SENT " + result.pathMessageId);
