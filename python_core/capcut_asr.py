"""CapCut online auto-caption client used by the Phase 1 pipeline."""

from __future__ import annotations

import binascii
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import requests


BASE_URL = "https://editor-api-sg.capcutapi.com"
VOD_REGION = "sdwdmwlll"
VOD_SERVICE = "vod"
STT_REQ_KEY = "cc_audio_subtitle_asr"

DEFAULT_DEVICE = {
    "aid": "359289",
    "app_name": "CapCut",
    "appvr": "8.7.0",
    "version_name": "8.7.0",
    "version_code": "8.7.0",
    "channel": "capcutpc_google",
    "device_platform": "mac",
    "device_type": "MacBookPro17,1",
    "device_brand": "MacBookPro17,1",
    "os_version": "15.7.4",
    "region": "VN",
    "loc": "VN",
    "lan": "vi-VN",
    "pf": "3",
}


class CapCutAsrError(RuntimeError):
    pass


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def random_numeric_id() -> str:
    return str(secrets.randbelow(8_000_000_000_000_000_000) + 1_000_000_000_000_000_000)


def device_file() -> Path:
    override = os.environ.get("CAPCUT_DEVICE_JSON")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parent.parent / "data" / "device.json"


def load_device() -> dict[str, str]:
    path = device_file()
    device: dict[str, Any] = dict(DEFAULT_DEVICE)
    if path.exists():
        device.update(json.loads(path.read_text(encoding="utf-8")))
    else:
        device_id = random_numeric_id()
        device.update({"device_id": device_id, "iid": random_numeric_id(), "tdid": device_id})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(device, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    device.setdefault("tdid", device.get("device_id", random_numeric_id()))
    device.setdefault("iid", random_numeric_id())
    device.setdefault("device_id", device["tdid"])
    return {key: str(value) for key, value in device.items()}


def md5_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.md5(raw).hexdigest()


def sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def hmac_sha256(key: str | bytes, message: str | bytes) -> bytes:
    raw_key = key.encode("utf-8") if isinstance(key, str) else key
    raw_message = message.encode("utf-8") if isinstance(message, str) else message
    return hmac.new(raw_key, raw_message, hashlib.sha256).digest()


def trace_id() -> str:
    seed = uuid.uuid4().hex
    return f"00-{seed}-{seed[:16]}-01"


def common_query(device: dict[str, str], babi: dict[str, str] | None = None, include_region: bool = True) -> str:
    query = {
        "app_name": device["app_name"],
        "device_type": device["device_type"],
        "os_version": device["os_version"],
        "channel": device["channel"],
        "version_name": device["version_name"],
        "device_brand": device["device_brand"],
        "device_id": device["device_id"],
        "iid": device["iid"],
        "version_code": device["version_code"],
        "device_platform": device["device_platform"],
        "aid": device["aid"],
    }
    if include_region:
        query["region"] = device["region"]
    if babi is not None:
        query["babi_param"] = compact_json(babi)
    return urlencode(query)


def make_sign_header(url: str, appvr: str, device_time: str, tdid: str) -> str:
    path = url.split("?", 1)[0]
    return md5_hex(f"9e2c|{path[-7:]}|3|{appvr}|{device_time}|{tdid}|11ac")


def api_headers(device: dict[str, str], url: str, body_text: str, include_appid: bool) -> dict[str, str]:
    now = str(int(time.time()))
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "appvr": device["appvr"],
        "ch": device["channel"],
        "device-time": now,
        "lan": device["lan"],
        "loc": device["loc"],
        "pf": device["pf"],
        "sign-ver": "1",
        "tdid": device["tdid"],
        "x-ss-stub": md5_hex(body_text),
        "x-ss-dp": device["aid"],
        "x-khronos": now,
        "x-tt-trace-id": trace_id(),
        "user-agent": "Cronet/TTNetVersion:1d7cc3b1 2025-07-16 QuicVersion:52c2b40d 2025-04-03",
        "accept-encoding": "gzip, deflate",
        "store-country-code": device["loc"].lower(),
        "store-country-code-src": "did",
        "is-dispatch-us-ttp": "0",
        "is-app-region-us-ttp": "0",
    }
    if include_appid:
        headers["app-sdk-version"] = device["appvr"]
        headers["appid"] = device["aid"]
    headers["sign"] = make_sign_header(url, device["appvr"], now, device["tdid"])
    return headers


def api_post(
    session: requests.Session,
    device: dict[str, str],
    path: str,
    body: dict[str, Any],
    *,
    babi: dict[str, str] | None = None,
    include_region: bool = True,
    include_appid: bool = False,
    timeout: int = 60,
) -> dict[str, Any]:
    body_text = compact_json(body)
    url = f"{BASE_URL}{path}?{common_query(device, babi, include_region)}"
    response = session.post(
        url,
        headers=api_headers(device, url, body_text, include_appid),
        data=body_text.encode("utf-8"),
        timeout=timeout,
    )
    try:
        data = response.json()
    except ValueError as exc:
        raise CapCutAsrError(f"CapCut returned non-JSON HTTP {response.status_code}: {response.text[:400]}") from exc
    if response.status_code >= 400:
        raise CapCutAsrError(f"CapCut HTTP {response.status_code}: {data}")
    return data


def aws4_signing_key(secret: str, date_stamp: str) -> bytes:
    date_key = hmac_sha256("AWS4" + secret, date_stamp)
    region_key = hmac_sha256(date_key, VOD_REGION)
    service_key = hmac_sha256(region_key, VOD_SERVICE)
    return hmac_sha256(service_key, "aws4_request")


def canonical_query(url: str) -> str:
    pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    return "&".join(
        f"{quote(str(key), safe='-_.~')}={quote(str(value), safe='-_.~')}" for key, value in sorted(pairs)
    )


def vod_authorization(method: str, url: str, body: bytes, creds: dict[str, str], amz_date: str) -> str:
    date_stamp = amz_date[:8]
    scope = f"{date_stamp}/{VOD_REGION}/{VOD_SERVICE}/aws4_request"
    signed_headers = "x-amz-date;x-amz-security-token"
    canonical_headers = f"x-amz-date:{amz_date}\nx-amz-security-token:{creds['session_token']}\n"
    canonical_request = "\n".join(
        [method, urlsplit(url).path, canonical_query(url), canonical_headers, signed_headers, sha256_hex(body)]
    )
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, sha256_hex(canonical_request)])
    signature = hmac.new(
        aws4_signing_key(creds["secret_access_key"], date_stamp),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return (
        f"AWS4-HMAC-SHA256 Credential={creds['access_key_id']}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


def vod_headers(method: str, url: str, body: bytes, creds: dict[str, str], device: dict[str, str]) -> dict[str, str]:
    now = dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    return {
        "Authorization": vod_authorization(method, url, body, creds, amz_date),
        "Date": now.strftime("%a, %d %b %Y %H:%M:%S GMT"),
        "User-Agent": f"BDFileUpload({int(time.time() * 1000)})",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": "31536000",
        "X-Amz-Security-Token": creds["session_token"],
        "accept-encoding": "identity",
        "store-country-code": device["loc"].lower(),
        "store-country-code-src": "did",
        "is-dispatch-us-ttp": "0",
        "is-app-region-us-ttp": "0",
        "tdid": device["tdid"],
        "pf": device["pf"],
    }


def checked_response(response: requests.Response, label: str) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise CapCutAsrError(f"{label} returned non-JSON HTTP {response.status_code}: {response.text[:400]}") from exc
    if response.status_code >= 400:
        raise CapCutAsrError(f"{label} HTTP {response.status_code}: {data}")
    return data


def upload_media(session: requests.Session, device: dict[str, str], media_path: Path) -> dict[str, Any]:
    print("[CapCut ASR] Requesting upload credentials...", file=sys.stderr, flush=True)
    sign_data = api_post(
        session,
        device,
        "/lv/v1/upload_sign",
        {"biz": "cc_pc_text_recognize", "key_version": "v5"},
        include_region=False,
        include_appid=True,
    )
    if str(sign_data.get("ret")) != "0":
        raise CapCutAsrError(f"CapCut upload_sign failed: {sign_data.get('errmsg')} ({sign_data.get('ret')})")
    creds = sign_data.get("data") or {}
    required = ("domain", "access_key_id", "secret_access_key", "session_token", "space_name")
    missing = [key for key in required if not creds.get(key)]
    if missing:
        raise CapCutAsrError(f"CapCut upload_sign missing {', '.join(missing)}")

    apply_url = f"https://{creds['domain']}/top/v1?" + urlencode(
        {
            "Action": "ApplyUploadInner",
            "SpaceName": creds["space_name"],
            "UseQuic": "false",
            "Version": "2020-11-19",
            "device_platform": "win",
        }
    )
    apply_data = checked_response(
        session.get(apply_url, headers=vod_headers("GET", apply_url, b"", creds, device), timeout=60),
        "CapCut ApplyUploadInner",
    )
    node = apply_data["Result"]["InnerUploadAddress"]["UploadNodes"][0]
    store = node["StoreInfos"][0]
    media = media_path.read_bytes()
    crc = f"{binascii.crc32(media) & 0xFFFFFFFF:08x}"
    upload_headers = {
        "Authorization": store["Auth"],
        "Date": dt.datetime.now(dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT"),
        "User-Agent": f"BDFileUpload({int(time.time() * 1000)})",
        "X-Upload-Content-CRC32": crc,
        "accept-encoding": "identity",
        "store-country-code": device["loc"].lower(),
        "store-country-code-src": "did",
        "is-dispatch-us-ttp": "0",
        "is-app-region-us-ttp": "0",
        "tdid": device["tdid"],
        "pf": device["pf"],
    }

    print(f"[CapCut ASR] Uploading {len(media) / 1_048_576:.1f} MB audio...", file=sys.stderr, flush=True)
    transfer_url = f"https://{node['UploadHost']}/upload/v1/{store['StoreUri']}?" + urlencode(
        {"uploadid": store["UploadID"], "part_number": "0", "phase": "transfer"}
    )
    checked_response(
        session.post(transfer_url, headers=upload_headers, data=media, timeout=600),
        "CapCut upload transfer",
    )

    finish_headers = dict(upload_headers)
    finish_headers.pop("X-Upload-Content-CRC32", None)
    finish_url = f"https://{node['UploadHost']}/upload/v1/{store['StoreUri']}?" + urlencode(
        {"uploadmode": "part", "phase": "finish", "uploadid": store["UploadID"]}
    )
    checked_response(
        session.post(finish_url, headers=finish_headers, data=f"0:{crc}".encode("utf-8"), timeout=120),
        "CapCut upload finish",
    )

    commit_url = f"https://{creds['domain']}/top/v1?" + urlencode(
        {
            "Action": "CommitUploadInner",
            "SpaceName": creds["space_name"],
            "Version": "2020-11-19",
            "device_platform": "win",
        }
    )
    commit_body = compact_json(
        {"Functions": [{"Input": {"SnapshotTime": 0.0}, "Name": "Snapshot"}], "SessionKey": node["SessionKey"]}
    ).encode("utf-8")
    commit_data = checked_response(
        session.post(
            commit_url,
            headers=vod_headers("POST", commit_url, commit_body, creds, device),
            data=commit_body,
            timeout=180,
        ),
        "CapCut CommitUploadInner",
    )
    result = commit_data["Result"]["Results"][0]
    meta = result.get("VideoMeta") or {}
    return {
        "vid": result.get("Vid") or node.get("Vid") or (node.get("Vids") or [None])[0],
        "md5": meta.get("Md5") or md5_hex(media),
        "duration_ms": int(round(float(meta.get("Duration") or 0) * 1000)),
        "store_uri": meta.get("Uri") or store["StoreUri"],
        "format": meta.get("Format"),
        "size": meta.get("Size") or len(media),
    }


def normalize_language(language: str) -> str:
    value = (language or "auto").strip().lower()
    mapping = {
        "auto": "Auto",
        "zh": "zh-CN",
        "zh-cn": "zh-CN",
        "vi": "vi-VN",
        "vi-vn": "vi-VN",
        "en": "en-US",
        "en-us": "en-US",
        "ja": "ja-JP",
        "ko": "ko-KR",
    }
    return mapping.get(value, language)


def detect_text_language(segments: list[dict[str, Any]], reported: str | None) -> str:
    text = "".join(str(item.get("text") or "") for item in segments)
    counts = {"han": 0, "hangul": 0, "kana": 0, "latin": 0, "vi": 0}
    vietnamese_chars = set("ăâđêôơưáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ")
    for char in text.lower():
        code = ord(char)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            counts["han"] += 1
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
            counts["hangul"] += 1
        elif 0x3040 <= code <= 0x30FF:
            counts["kana"] += 1
        elif "a" <= char <= "z":
            counts["latin"] += 1
        if char in vietnamese_chars:
            counts["vi"] += 1

    if counts["han"] >= max(4, counts["hangul"] * 3, counts["kana"] * 3):
        return "zh-CN"
    if counts["kana"] >= 4:
        return "ja-JP"
    if counts["hangul"] >= 4:
        return "ko-KR"
    if counts["vi"] >= 3:
        return "vi-VN"
    return reported or "unknown"


def create_task(
    session: requests.Session,
    device: dict[str, str],
    upload: dict[str, Any],
    language: str,
) -> dict[str, Any]:
    duration_ms = max(1, int(upload["duration_ms"]))
    selected_language = normalize_language(language)
    babi = {
        "feature_entrance": "editor",
        "feature_entrance_detail": "editor-elements-captions-subtitle_recognition",
        "feature_key": "subtitle_recognition",
        "scenario": "video_editor",
    }
    cap_json = {
        "adjust_endtime": 200,
        "audio": upload["vid"],
        "audio_type": "vid",
        "caption_type": 0,
        "client_request_id": str(uuid.uuid4()),
        "duration": duration_ms,
        "enable_cache": True,
        "enter_from": "asr",
        "language": selected_language,
        "max_lines": 1,
        "md5": upload["md5"],
        "pack_options": {"need_attribute": True},
        "songs_info": [{"end_time": max(0.0, float(duration_ms) - 10.334), "id": "", "start_time": 0}],
        "translation_language": "none",
        "use_translation": False,
        "words_per_line": 15,
    }
    body = {
        "bind_id": str(uuid.uuid4()).upper(),
        "can_queue": True,
        "enter_from": "asr",
        "tasks": [
            {
                "context": str(uuid.uuid4()),
                "payload": compact_json({"cap_json": cap_json}),
                "req_key": STT_REQ_KEY,
                "task_version": "v3",
            }
        ],
    }
    print(f"[CapCut ASR] Submitting task with language={selected_language}...", file=sys.stderr, flush=True)
    data = api_post(
        session,
        device,
        "/lv/v1/common_task/new",
        body,
        babi=babi,
        include_region=True,
        include_appid=False,
    )
    if str(data.get("ret")) != "0":
        raise CapCutAsrError(f"CapCut ASR submit failed: {data.get('errmsg')} ({data.get('ret')})")
    task = (data.get("data") or {}).get("tasks", [None])[0]
    if not task or not task.get("id") or not task.get("token"):
        raise CapCutAsrError(f"CapCut ASR submit returned no task id/token: {data}")
    return task


def query_task(
    session: requests.Session,
    device: dict[str, str],
    task_id: str,
    token: str,
) -> dict[str, Any]:
    body = {
        "tasks": [
            {
                "bind_id": "",
                "id": task_id,
                "req_key": STT_REQ_KEY,
                "task_version": "v3",
                "token": token,
            }
        ]
    }
    data = api_post(
        session,
        device,
        "/lv/v1/common_task/query",
        body,
        include_region=False,
        include_appid=False,
    )
    if str(data.get("ret")) != "0":
        raise CapCutAsrError(f"CapCut ASR query failed: {data.get('errmsg')} ({data.get('ret')})")
    task = (data.get("data") or {}).get("tasks", [None])[0]
    if not task:
        raise CapCutAsrError(f"CapCut ASR query returned no task: {data}")
    return task


def wait_for_result(
    session: requests.Session,
    device: dict[str, str],
    task: dict[str, Any],
    timeout_seconds: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.monotonic()
    current = task
    last_progress = -1
    while time.monotonic() - started < timeout_seconds:
        status = str(current.get("status") or "")
        progress = int(float(current.get("progress") or 0))
        if progress != last_progress:
            print(f"[CapCut ASR] status={status or 'unknown'}, progress={progress}%", file=sys.stderr, flush=True)
            last_progress = progress
        if status == "succeed":
            payload_raw = current.get("payload") or "{}"
            payload = json.loads(payload_raw) if isinstance(payload_raw, str) else payload_raw
            return current, payload
        if status in {"failed", "fail", "error", "cancelled", "canceled"}:
            raise CapCutAsrError(
                str(current.get("detail_info") or current.get("err_msg") or current.get("msg") or status)
            )
        time.sleep(1.0)
        current = query_task(session, device, str(task["id"]), str(task["token"]))
    raise CapCutAsrError(f"CapCut ASR timed out after {timeout_seconds} seconds")


def recognize_file(media_path: str | Path, language: str = "auto", timeout_seconds: int = 1800) -> dict[str, Any]:
    path = Path(media_path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    device = load_device()
    with requests.Session() as session:
        upload = upload_media(session, device, path)
        task = create_task(session, device, upload, language)
        task_result, payload = wait_for_result(session, device, task, timeout_seconds)

    utterances = payload.get("utterances") or []
    segments: list[dict[str, Any]] = []
    for index, item in enumerate(utterances, start=1):
        text = " ".join(str(item.get("text") or "").split())
        start_ms = float(item.get("start_time") or 0)
        end_ms = float(item.get("end_time") or 0)
        if not text or end_ms <= start_ms:
            continue
        segments.append(
            {
                "id": index,
                "start": round(start_ms / 1000.0, 3),
                "end": round(end_ms / 1000.0, 3),
                "text": text,
                "source": "capcut_asr",
                "confidence": 0.9,
                "needs_review": False,
                "words": item.get("words") or [],
            }
        )

    extra = ((payload.get("attribute") or {}).get("extra") or {})
    reported_language = extra.get("language")
    detected_language = (
        detect_text_language(segments, reported_language)
        if normalize_language(language) == "Auto"
        else normalize_language(language)
    )
    return {
        "status": "ok" if segments else "empty",
        "reason": None if segments else "CapCut ASR completed but returned no subtitle segments.",
        "engine": "capcut_online_asr",
        "language": detected_language,
        "language_reported": reported_language,
        "segments": segments,
        "task": {
            "id": task_result.get("id") or task.get("id"),
            "status": task_result.get("status"),
            "progress": task_result.get("progress"),
        },
        "upload": upload,
        "payload_meta": {
            "asr_id": payload.get("asr_id"),
            "model": payload.get("model"),
            "hit_cache": payload.get("hit_cache"),
            "attribute": payload.get("attribute"),
        },
    }
