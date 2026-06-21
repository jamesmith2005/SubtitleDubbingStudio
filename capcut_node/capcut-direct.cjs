"use strict";

const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

const ROOT_DIR = path.resolve(__dirname, "..");
const DATA_DIR = path.join(ROOT_DIR, "data");
const VOICES_FILE = path.join(DATA_DIR, "capcut-voices.json");
const USABLE_VOICES_FILE = path.join(DATA_DIR, "capcut-voices.usable.json");
const DEVICE_FILE = path.join(DATA_DIR, "device.json");
const BASE_URL = "https://editor-api-sg.capcutapi.com";
const TTS_REQ_KEY = "sami_text_to_speech";

const DEFAULT_DEVICE = {
  aid: "359289",
  app_name: "CapCut",
  appvr: "8.7.0",
  version_name: "8.7.0",
  version_code: "8.7.0",
  channel: "capcutpc_google",
  device_platform: "mac",
  device_type: "MacBookPro17,1",
  device_brand: "MacBookPro17,1",
  os_version: "15.7.4",
  region: "VN",
  loc: "VN",
  lan: "vi-VN",
  pf: "3",
};

const TTS_SIGN_PUBLIC_KEY_PEM = `-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAmTd34Lw4b7IuldSXh/zY
CMla+ITdGG5TeWz6ad+OySd4r+IrY45AoqrYUxhQ2dl+7z+i7r/5vEa8rr39BYfB
8AGMQLmZA8HmgpWBsqrn/V6daUALkKnkLb70Fn32CJigIuGXAYqxUdGuI340aC+0
v5Es3puJsHyzf01/AelE4Cdc6bZhQrASJLBh8R3BQToYClmDVSDUQk28o8sl/guA
Z4n303Vj+6Siv1HayPCdV6kpVVnMBAG4+umUbwGmn132N3fgpzLarFF3XyWmS1zh
D/J07iM/rP8GDO9IskHNHd2phrO0G6KzrcFAnTBHjVv+hCBEfzN/no3FNA9AuC36
mwIDAQAB
-----END PUBLIC KEY-----`;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function compactJson(value) {
  return JSON.stringify(value);
}

function md5Hex(value) {
  return crypto.createHash("md5").update(value, "utf8").digest("hex");
}

function randomNumericId() {
  const min = 1_000_000_000_000_000_000n;
  const max = 8_999_999_999_999_999_999n;
  const raw = BigInt(`0x${crypto.randomBytes(8).toString("hex")}`);
  return String(min + (raw % max));
}

function ensureDataDir() {
  fs.mkdirSync(DATA_DIR, { recursive: true });
}

function createDevice() {
  const deviceId = randomNumericId();
  return {
    ...DEFAULT_DEVICE,
    device_id: deviceId,
    iid: randomNumericId(),
    tdid: deviceId,
  };
}

function getDeviceFile() {
  return process.env.CAPCUT_DEVICE_JSON ? path.resolve(process.env.CAPCUT_DEVICE_JSON) : DEVICE_FILE;
}

function writeDevice(device) {
  ensureDataDir();
  fs.mkdirSync(path.dirname(getDeviceFile()), { recursive: true });
  fs.writeFileSync(getDeviceFile(), `${JSON.stringify(device, null, 2)}\n`, "utf8");
}

function loadDevice() {
  ensureDataDir();
  const file = getDeviceFile();
  if (fs.existsSync(file)) {
    return { ...DEFAULT_DEVICE, ...JSON.parse(fs.readFileSync(file, "utf8")) };
  }

  const device = createDevice();
  writeDevice(device);
  return device;
}

function rotateDevice() {
  const device = createDevice();
  writeDevice(device);
  return device;
}

function normalizeVoice(voice) {
  const voiceType = String(voice.voice_type || voice.id || "").replace(/^capcut-/, "").trim();
  const resourceId = String(voice.resource_id || "").trim();
  const name = String(voice.display_name || voice.name || voiceType).replace(/^CapCut:\s*/i, "").trim();
  return {
    id: `capcut-${voiceType}`,
    name: name || voiceType,
    engine: "capcut",
    lang: String(voice.lang || voice.lan || "other"),
    voice_type: voiceType,
    resource_id: resourceId,
  };
}

function loadVoices() {
  const sourceFile = fs.existsSync(USABLE_VOICES_FILE) ? USABLE_VOICES_FILE : VOICES_FILE;
  const raw = JSON.parse(fs.readFileSync(sourceFile, "utf8"));
  const seen = new Set();
  return raw
    .map(normalizeVoice)
    .filter((voice) => voice.voice_type && voice.resource_id)
    .filter((voice) => {
      const key = `${voice.voice_type}::${voice.resource_id}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .sort((a, b) => {
      if (a.lang === "vi-VN" && b.lang !== "vi-VN") return -1;
      if (a.lang !== "vi-VN" && b.lang === "vi-VN") return 1;
      return `${a.lang}:${a.name}`.localeCompare(`${b.lang}:${b.name}`, "vi");
    });
}

function escapeXml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

function makeTraceId() {
  const seed = crypto.randomUUID().replace(/-/g, "");
  return `00-${seed}-${seed.slice(0, 16)}-01`;
}

function makeBabiParam() {
  return {
    feature_entrance: "editor",
    feature_entrance_detail: "editor-feature-text_to_speech",
    feature_key: "text_to_speech",
    scenario: "video_editor",
  };
}

function makeSsml(texts, voiceType, resourceId, rate) {
  const blocks = texts.map((text) => (
    `    <voice name="${voiceType}" mock_tone_info="" platform="sami" resource_id="${resourceId}" emotion="" emotion_scale="0" style="" role="" moyin_emotion="" is_clone_tone="false" need_subtitle_timestamp="false">\n` +
    `        <prosody rate="${rate}">${escapeXml(text)}</prosody>\n` +
    "    </voice>"
  ));
  return (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-US">\n' +
    blocks.join("\n") +
    "\n</speak>"
  );
}

function makeTtsPayloadSign(ssml, extraInfo, device) {
  const ssmlHash = md5Hex(ssml);
  let signInput = `appid:${device.aid}&did:${device.device_id}&creditDisable:false&ssml:${ssmlHash}`;
  if (extraInfo != null) signInput += `&extraInfo:${extraInfo}`;
  return crypto
    .publicEncrypt(
      { key: TTS_SIGN_PUBLIC_KEY_PEM, padding: crypto.constants.RSA_PKCS1_PADDING },
      Buffer.from(signInput, "utf8"),
    )
    .toString("base64");
}

function commonQuery(device, babiParam, includeRegion) {
  const query = {
    app_name: device.app_name,
    device_type: device.device_type,
    os_version: device.os_version,
    channel: device.channel,
    version_name: device.version_name,
    device_brand: device.device_brand,
    device_id: device.device_id,
    iid: device.iid,
    version_code: device.version_code,
    device_platform: device.device_platform,
    aid: device.aid,
  };
  if (includeRegion) query.region = device.region;
  if (babiParam) query.babi_param = compactJson(babiParam);
  return new URLSearchParams(query).toString();
}

function makeSignHeader(url, appvr, deviceTime, tdid) {
  const pathOnly = url.split("?", 1)[0];
  return md5Hex(`9e2c|${pathOnly.slice(-7)}|3|${appvr}|${deviceTime}|${tdid}|11ac`);
}

function baseHeaders(device, bodyText, url, includeAppId) {
  const now = String(Math.floor(Date.now() / 1000));
  const headers = {
    Accept: "application/json, text/plain, */*",
    "Content-Type": "application/json",
    appvr: device.appvr,
    ch: device.channel,
    "device-time": now,
    lan: device.lan,
    loc: device.loc,
    pf: device.pf,
    "sign-ver": "1",
    tdid: device.tdid,
    "x-ss-stub": md5Hex(bodyText),
    "x-ss-dp": device.aid,
    "x-khronos": now,
    "x-tt-trace-id": makeTraceId(),
    "user-agent": "Cronet/TTNetVersion:1d7cc3b1 2025-07-16 QuicVersion:52c2b40d 2025-04-03",
    "accept-encoding": "gzip, deflate",
    "store-country-code": String(device.loc || "VN").toLowerCase(),
    "store-country-code-src": "did",
    "is-dispatch-us-ttp": "0",
    "is-app-region-us-ttp": "0",
  };
  if (includeAppId) {
    headers["app-sdk-version"] = device.appvr;
    headers.appid = device.aid;
  }
  headers.sign = makeSignHeader(url, device.appvr, now, device.tdid);
  return headers;
}

function buildTtsNewRequest(texts, voiceType, resourceId, rate, device) {
  const babiParam = makeBabiParam();
  const ssml = makeSsml(texts, voiceType, resourceId, rate);
  const extraInfo = compactJson({ benefit_info: {} });
  const payload = {
    audio_format: "mp3",
    babi_param: compactJson(babiParam),
    credit_disable: false,
    extra_info: extraInfo,
    need_merge_voice: false,
    need_subtitle_timestamp: false,
    scene: "text_to_speech",
    ssml,
  };
  payload.sign = makeTtsPayloadSign(ssml, extraInfo, device);
  const body = {
    bind_id: crypto.randomUUID(),
    can_queue: true,
    enter_from: "text_to_speech",
    tasks: [
      {
        context: crypto.randomUUID(),
        payload: compactJson(payload),
        req_key: TTS_REQ_KEY,
        task_version: "v3",
      },
    ],
  };
  const bodyText = compactJson(body);
  const url = `${BASE_URL}/lv/v1/common_task/new?${commonQuery(device, babiParam, true)}`;
  return { url, bodyText, headers: baseHeaders(device, bodyText, url, true) };
}

function buildQueryRequest(taskId, token, device) {
  const bodyText = compactJson({
    tasks: [
      {
        bind_id: "",
        id: taskId,
        req_key: TTS_REQ_KEY,
        task_version: "v3",
        token,
      },
    ],
  });
  const url = `${BASE_URL}/lv/v1/common_task/query?${commonQuery(device, null, false)}`;
  return { url, bodyText, headers: baseHeaders(device, bodyText, url, true) };
}

async function fetchWithTimeout(url, options, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function postJsonRequest(request, timeoutMs) {
  const res = await fetchWithTimeout(
    request.url,
    {
      method: "POST",
      headers: request.headers,
      body: Buffer.from(request.bodyText, "utf8"),
    },
    timeoutMs,
  );
  const text = await res.text();
  let json;
  try {
    json = JSON.parse(text);
  } catch {
    const err = new Error(`CapCut returned non-JSON HTTP ${res.status}: ${text.slice(0, 300)}`);
    err.status = res.status;
    throw err;
  }
  if (!res.ok) {
    const err = new Error(`CapCut HTTP ${res.status}: ${text.slice(0, 300)}`);
    err.status = res.status;
    err.response = json;
    throw err;
  }
  return json;
}

function capcutError(label, json) {
  const err = new Error(`${label}: ${json.errmsg || "unknown error"} (${json.ret ?? "no-ret"})`);
  const ret = String(json.ret ?? "");
  err.code = ret === "1014" ? "CAPCUT_BUSY" : ret === "-6" ? "CAPCUT_DEVICE_BLOCKED" : "CAPCUT_API_ERROR";
  err.capcut = json;
  return err;
}

async function createTtsTask(texts, voiceType, resourceId, rate, device, timeoutMs) {
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const request = buildTtsNewRequest(texts, voiceType, resourceId, rate, device);
    const json = await postJsonRequest(request, timeoutMs);
    if (json.ret === "0") {
      const task = json.data?.tasks?.[0];
      if (!task?.id || !task?.token) throw capcutError("CapCut create task missing id/token", json);
      return task;
    }
    const err = capcutError("CapCut create task failed", json);
    if (err.code === "CAPCUT_DEVICE_BLOCKED" && attempt < 3) {
      Object.assign(device, rotateDevice());
      await sleep(1200 * (attempt + 1));
      continue;
    }
    if (err.code === "CAPCUT_BUSY" && attempt < 3) {
      await sleep(900 * (attempt + 1));
      continue;
    }
    throw err;
  }
  throw new Error("CapCut create task failed after retries");
}

async function queryTtsTask(taskId, token, device, timeoutMs) {
  const request = buildQueryRequest(taskId, token, device);
  const json = await postJsonRequest(request, timeoutMs);
  if (json.ret !== "0") throw capcutError("CapCut query task failed", json);
  const task = json.data?.tasks?.[0];
  if (!task) throw capcutError("CapCut query task missing task", json);
  return task;
}

function extractSpeechUrls(task) {
  if (task.status !== "succeed") return [];
  let payload;
  try {
    payload = JSON.parse(task.payload || "{}");
  } catch {
    const err = new Error("CapCut task payload is invalid JSON");
    err.code = "CAPCUT_PAYLOAD_INVALID";
    throw err;
  }
  const subtitles = Array.isArray(payload.audio_subtitles) ? payload.audio_subtitles : [];
  const failed = subtitles.find((item) => item && (item.invalid_input || Number(item.code || 0) !== 0));
  if (failed) {
    const err = new Error(failed.msg || "CapCut rejected this input");
    err.code = "CAPCUT_AUDIO_FAILED";
    throw err;
  }
  return subtitles.map((item) => item.speech_url).filter(Boolean);
}

async function waitForTaskAudio(task, device, timeoutMs, onProgress) {
  const started = Date.now();
  let current = task;
  while (Date.now() - started < timeoutMs) {
    if (current.status === "succeed") {
      const urls = extractSpeechUrls(current);
      if (urls.length > 0) return urls;
      throw new Error("CapCut task succeeded but returned no audio URL");
    }
    if (["failed", "fail", "error"].includes(current.status)) {
      const err = new Error(current.detail_info || current.msg || `CapCut task failed: ${current.status}`);
      err.code = "CAPCUT_TASK_FAILED";
      err.task = current;
      throw err;
    }
    if (typeof onProgress === "function") onProgress(current);
    await sleep(1000);
    current = await queryTtsTask(task.id, task.token, device, 30000);
  }
  const err = new Error("Timed out waiting for CapCut task");
  err.code = "CAPCUT_TIMEOUT";
  throw err;
}

async function downloadAudio(url, timeoutMs) {
  const res = await fetchWithTimeout(
    url,
    {
      headers: {
        "user-agent": "Mozilla/5.0",
        Accept: "audio/mpeg,audio/*,*/*",
      },
    },
    timeoutMs,
  );
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    const err = new Error(`Audio download HTTP ${res.status}: ${text.slice(0, 200)}`);
    err.status = res.status;
    throw err;
  }
  const buffer = Buffer.from(await res.arrayBuffer());
  if (buffer.length < 512) {
    const err = new Error("Downloaded audio is empty or too small");
    err.code = "EMPTY_AUDIO";
    throw err;
  }
  return buffer;
}

function splitText(text, maxChars) {
  const normalized = String(text).replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
  if (!normalized) return [];
  const pieces = normalized
    .split(/(?<=[.!?;。！？；…])\s+|\n+/u)
    .map((part) => part.trim())
    .filter(Boolean);
  const chunks = [];
  let current = "";
  const pushCurrent = () => {
    if (current.trim()) chunks.push(current.trim());
    current = "";
  };
  for (const piece of pieces.length ? pieces : [normalized]) {
    if (piece.length > maxChars) {
      pushCurrent();
      for (let i = 0; i < piece.length; i += maxChars) chunks.push(piece.slice(i, i + maxChars).trim());
      continue;
    }
    const next = current ? `${current} ${piece}` : piece;
    if (next.length > maxChars) {
      pushCurrent();
      current = piece;
    } else {
      current = next;
    }
  }
  pushCurrent();
  return chunks;
}

async function synthesizeTts(options) {
  const {
    text,
    voice_type: voiceType,
    resource_id: resourceId,
    rate = "1",
    timeoutMs = 120000,
    maxChunkChars = 1800,
    onProgress,
  } = options;
  const device = loadDevice();
  const chunks = splitText(text, maxChunkChars);
  if (chunks.length === 0) {
    const err = new Error("Text is empty");
    err.code = "TEXT_REQUIRED";
    throw err;
  }

  const buffers = [];
  for (let i = 0; i < chunks.length; i += 1) {
    if (typeof onProgress === "function") onProgress({ chunk: i + 1, chunks: chunks.length, status: "creating" });
    const task = await createTtsTask([chunks[i]], voiceType, resourceId, rate, device, 30000);
    const urls = await waitForTaskAudio(task, device, timeoutMs, (taskState) => {
      if (typeof onProgress === "function") {
        onProgress({ chunk: i + 1, chunks: chunks.length, status: taskState.status, progress: taskState.progress || 0 });
      }
    });
    for (const url of urls) {
      buffers.push(await downloadAudio(url, 60000));
    }
  }
  return {
    buffer: Buffer.concat(buffers),
    contentType: "audio/mpeg",
    chunks: chunks.length,
  };
}

module.exports = {
  BASE_URL,
  DEVICE_FILE,
  VOICES_FILE,
  USABLE_VOICES_FILE,
  loadDevice,
  rotateDevice,
  loadVoices,
  synthesizeTts,
  splitText,
  makeSignHeader,
  makeTtsPayloadSign,
};
