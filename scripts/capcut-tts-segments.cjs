"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { loadVoices, synthesizeTts } = require("../capcut_node/capcut-direct.cjs");

function argValue(name, fallback = "") {
  const index = process.argv.indexOf(name);
  if (index < 0 || index + 1 >= process.argv.length) return fallback;
  return process.argv[index + 1];
}

function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
}

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

function cleanText(value) {
  return String(value || "").replace(/\s+/g, " ").trim();
}

function segmentFileName(segment) {
  return `segment_${String(segment.id).padStart(5, "0")}.mp3`;
}

async function main() {
  const input = argValue("--input");
  const outputDir = argValue("--output-dir");
  const voiceType = argValue("--voice-type");
  const resourceId = argValue("--resource-id");
  const rate = argValue("--rate", "1");
  const timeoutMs = Number(argValue("--timeout-ms", "180000"));
  const reuse = argValue("--reuse", "1") !== "0";

  if (!input || !outputDir || !voiceType || !resourceId) {
    throw new Error("Missing required args: --input --output-dir --voice-type --resource-id");
  }

  ensureDir(outputDir);
  const source = readJson(input);
  const sourceSegments = Array.isArray(source.segments) ? source.segments : [];
  const voices = loadVoices();
  const matchedVoice = voices.find((voice) => voice.voice_type === voiceType && voice.resource_id === resourceId);
  if (!matchedVoice) {
    throw new Error(`Voice is not in usable CapCut voice list: ${voiceType}::${resourceId}`);
  }

  const rendered = [];
  for (const segment of sourceSegments) {
    const text = cleanText(segment.vi_voice_text || segment.vi_subtitle || segment.text);
    if (!text) continue;
    const filePath = path.join(outputDir, segmentFileName(segment));
    if (!reuse || !fs.existsSync(filePath) || fs.statSync(filePath).size < 512) {
      const result = await synthesizeTts({
        text,
        voice_type: voiceType,
        resource_id: resourceId,
        rate,
        timeoutMs,
        maxChunkChars: 500,
      });
      fs.writeFileSync(filePath, result.buffer);
    }
    rendered.push({
      id: Number(segment.id),
      start: Number(segment.start),
      end: Number(segment.end),
      text,
      file: filePath,
      voice_type: voiceType,
      resource_id: resourceId,
      rate,
      bytes: fs.statSync(filePath).size,
    });
    process.stderr.write(`[capcut] rendered segment ${segment.id}\n`);
  }

  const manifest = {
    ok: true,
    voice: matchedVoice,
    count: rendered.length,
    segments: rendered,
  };
  const manifestPath = path.join(outputDir, "capcut_voice_manifest.json");
  fs.writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  process.stdout.write(JSON.stringify({ ...manifest, manifest: manifestPath }));
}

main().catch((err) => {
  process.stderr.write(`${err.stack || err.message}\n`);
  process.exit(1);
});
