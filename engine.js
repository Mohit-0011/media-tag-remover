/* Client-side lossless metadata & AI/C2PA inspector/stripper (zero dependencies). */
(function (root, factory) {
  const api = factory();
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.TagRemoverEngine = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const C2PA_UUID = "d8fec3d6-1b0e-483c-9297-5828877ec481";
  const XMP_UUID = "be7acfcb-97a9-42e8-9c71-999491e3afac";
  const C2PA_MARKERS = ["c2pa", "jumbf", "jumb", "cabx", "content credentials", "urn:c2pa", "claim_generator", "manifest.store"];
  const AI_KEYS = new Set([
    "parameters", "prompt", "workflow", "negative_prompt", "negative prompt",
    "dream", "sd-metadata", "sui_image_params", "invokeai_metadata",
    "novelai", "a1111", "comfyui", "generation_data", "ai_metadata",
  ]);
  const AI_SUBSTRINGS = [
    "trainedalgorithmicmedia", "compositewithtrainedalgorithmicmedia", "digitalsourcetype",
    "comfyui", "sd-metadata", "invokeai_metadata", "sui_image_params",
    "c2pa", "urn:c2pa", "contentcredentials",
  ];
  const AI_VALUE_RE = /\b(digitalsourcetype|trainedalgorithmicmedia|compositewithtrainedalgorithmicmedia|algorithmicmedia|openai|sora|dall[- ]?e|midjourney|stable\s*diffusion|comfyui|automatic1111|a1111|flux\.?\d*|firefly|imagen|gemini|veo|synthid|kling|runway|pika|luma|hailuo|wan\s*2|heygen|synthesia|ideogram|leonardo\.?ai|adobe\s+generative|ai[- ]generated|generated\s+(?:with|by)\s+ai|ai\s+model|claim_generator|steps:\s*\d+.*sampler:|cfg\s*scale:)\b/i;
  const ENCODER_KEYS = new Set(["encoder", "encoded_by", "encoding_tool", "writing_library", "writing_application", "software", "tool", "lavf", "muxingapp", "writingapp", "compressorname"]);
  const GPS_RE = /gps|latitude|longitude|altitude|location|iso6709/i;
  const COLOR_KEYS = new Set(["icc_profile", "iccp", "srgb", "gama", "chrm", "cicp", "mdcv", "clli", "intercolorprofile"]);
  const IMAGE_CLEAN_FORMATS = new Set(["jpeg", "png", "webp", "gif", "tiff", "svg", "bmp"]);
  const ISOBMFF_FORMATS = new Set(["mp4", "mov", "m4v", "3gp", "heic", "heif", "avif"]);
  const MIME_BY_FMT = {
    jpeg: "image/jpeg", png: "image/png", webp: "image/webp", gif: "image/gif",
    tiff: "image/tiff", svg: "image/svg+xml", bmp: "image/bmp",
    mp4: "video/mp4", mov: "video/quicktime", m4v: "video/mp4", "3gp": "video/3gpp",
    heic: "image/heic", heif: "image/heif", avif: "image/avif",
  };

  const UTF8 = new TextDecoder("utf-8", { fatal: false });
  const LATIN1 = new TextDecoder("latin1");
  const ENC = new TextEncoder();

  // Precomputed CRC32 table (used by PNG sample generator + ZIP builder)
  const CRC_TABLE = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let j = 0; j < 8; j++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    CRC_TABLE[i] = c >>> 0;
  }
  function crc32(bytes, start = 0, end = bytes.length) {
    let c = 0xffffffff;
    for (let i = start; i < end; i++) c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  }

  function truncate(val, limit = 160) {
    const s = (val instanceof Uint8Array ? UTF8.decode(val) : String(val))
      .replace(/[^\x20-\x7e\u00a0-\uffff]/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    return s.length > limit ? s.slice(0, limit - 3) + "..." : s;
  }

  function classifyTag(location, key, value) {
    const locL = location.toLowerCase();
    const keyL = key.toLowerCase();
    const valL = value.toLowerCase();
    const combined = `${locL} ${keyL} ${valL}`;
    if (["app11", "cabx", "jumb", "c2pa"].some((m) => locL.includes(m) || keyL.includes(m))) return "c2pa";
    if (["c2pa", "urn:c2pa", "claim_generator", "content credentials", "contentcredentials"].some((m) => valL.includes(m))) return "c2pa";
    if (AI_KEYS.has(keyL) || AI_SUBSTRINGS.some((s) => combined.includes(s))) return "ai";
    if (AI_VALUE_RE.test(value) || AI_VALUE_RE.test(key)) return "ai";
    if (COLOR_KEYS.has(keyL)) return "color";
    if (GPS_RE.test(keyL) || locL.includes("gps")) return "gps";
    if (locL.includes("xmp") || keyL.includes("xmp") || keyL.includes("rdf")) return "xmp";
    if (locL.includes("iptc") || locL.includes("app13") || keyL.includes("photoshop")) return "iptc";
    if (locL.includes("exif") || locL.includes("app1")) return "exif";
    if (ENCODER_KEYS.has(keyL)) return "encoder";
    return "other";
  }

  function isAiTag(entry) { return entry.category === "ai" || entry.category === "c2pa"; }
  function isAiPayload(key, raw) {
    const txt = raw instanceof Uint8Array ? UTF8.decode(raw) : String(raw);
    if (AI_KEYS.has(key.toLowerCase())) return true;
    const low = `${key}\n${txt}`.toLowerCase();
    if (C2PA_MARKERS.some((m) => low.includes(m)) || AI_SUBSTRINGS.some((s) => low.includes(s))) return true;
    return AI_VALUE_RE.test(txt);
  }

  function cleanedFilename(filename) {
    const i = filename.lastIndexOf(".");
    const hasExt = i > 0;
    const stem = hasExt ? filename.slice(0, i) : filename;
    const ext = hasExt ? filename.slice(i) : "";
    return stem.toLowerCase().endsWith("_cleaned") ? `${stem}${ext}` : `${stem}_cleaned${ext}`;
  }

  function concat(parts) {
    let total = 0;
    for (const p of parts) total += p.length;
    const out = new Uint8Array(total);
    let off = 0;
    for (const p of parts) { out.set(p, off); off += p.length; }
    return out;
  }

  function ascii(u8, start, end) {
    let s = "";
    for (let i = start; i < end && i < u8.length; i++) s += String.fromCharCode(u8[i]);
    return s;
  }

  function startsWith(u8, prefix) {
    if (u8.length < prefix.length) return false;
    for (let i = 0; i < prefix.length; i++) if (u8[i] !== prefix[i]) return false;
    return true;
  }

  function u16be(u8, o) { return (u8[o] << 8) | u8[o + 1]; }
  function u32be(u8, o) { return ((u8[o] << 24) | (u8[o + 1] << 16) | (u8[o + 2] << 8) | u8[o + 3]) >>> 0; }
  function u32le(u8, o) { return (u8[o] | (u8[o + 1] << 8) | (u8[o + 2] << 16) | (u8[o + 3] << 24)) >>> 0; }
  function u16le(u8, o) { return u8[o] | (u8[o + 1] << 8); }
  function putU32be(n) { return new Uint8Array([(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255]); }
  function putU32le(n) { return new Uint8Array([n & 255, (n >>> 8) & 255, (n >>> 16) & 255, (n >>> 24) & 255]); }
  function putU16le(n) { return new Uint8Array([n & 255, (n >>> 8) & 255]); }

  function detectFormat(head, filename = "") {
    const ext = filename.includes(".") ? filename.slice(filename.lastIndexOf(".")).toLowerCase() : "";
    if (head.length >= 3 && head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff) return "jpeg";
    if (startsWith(head, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return "png";
    if (head.length >= 12 && ascii(head, 0, 4) === "RIFF" && ascii(head, 8, 12) === "WEBP") return "webp";
    if (head.length >= 12 && ascii(head, 0, 4) === "RIFF" && ascii(head, 8, 12) === "AVI ") return "avi";
    if (head.length >= 6 && (ascii(head, 0, 6) === "GIF87a" || ascii(head, 0, 6) === "GIF89a")) return "gif";
    if (head.length >= 4 && ((head[0] === 0x49 && head[1] === 0x49 && head[2] === 0x2a && head[3] === 0) ||
        (head[0] === 0x4d && head[1] === 0x4d && head[2] === 0 && head[3] === 0x2a))) return "tiff";
    if (head.length >= 4 && ((head[0] === 0x49 && head[1] === 0x49 && head[2] === 0x2b && head[3] === 0) ||
        (head[0] === 0x4d && head[1] === 0x4d && head[2] === 0 && head[3] === 0x2b))) return "bigtiff";
    if (head.length >= 2 && head[0] === 0x42 && head[1] === 0x4d && ext === ".bmp") return "bmp";
    if (head.length >= 12 && ascii(head, 4, 8) === "ftyp") {
      const boxSz = u32be(head, 0);
      const major = ascii(head, 8, 12);
      const lim = Math.min(head.length, boxSz >= 16 ? boxSz : 64);
      const all = new Set([major]);
      for (let i = 16; i + 4 <= lim; i += 4) all.add(ascii(head, i, i + 4));
      if (major === "avif" || major === "avis" || ((major === "mif1" || major === "msf1") && (all.has("avif") || all.has("avis")))) return "avif";
      const heicBrands = ["heic", "heix", "hevc", "hevx", "heim", "heis", "hevm", "hevs"];
      if (heicBrands.includes(major) || ((major === "mif1" || major === "msf1") && heicBrands.some((b) => all.has(b)))) return "heic";
      if (major === "mif1") return "heif";
      if (major === "qt  ") return "mov";
      if (["3gp4", "3gp5", "3gp6", "3g2a", "3g2b", "3g2c"].includes(major)) return "3gp";
      if (["M4V ", "M4VH", "M4VP"].includes(major)) return "m4v";
      return "mp4";
    }
    if (head.length >= 4 && head[0] === 0x1a && head[1] === 0x45 && head[2] === 0xdf && head[3] === 0xa3) {
      return ascii(head, 0, Math.min(128, head.length)).toLowerCase().includes("webm") ? "webm" : "mkv";
    }
    if (UTF8.decode(head.slice(0, 1024)).toLowerCase().includes("<svg")) return "svg";
    return "unsupported";
  }

  async function safeInflate(bytes, maxBytes = 256 * 1024) {
    if (typeof DecompressionStream !== "undefined") {
      try {
        const ds = new DecompressionStream("deflate");
        const w = ds.writable.getWriter();
        w.write(bytes).catch(() => {});
        w.close().catch(() => {});
        const reader = ds.readable.getReader();
        const chunks = [];
        let total = 0;
        while (total < maxBytes) {
          const { value, done } = await reader.read();
          if (done) break;
          chunks.push(value);
          total += value.length;
        }
        try { await reader.cancel(); } catch {}
        return concat(chunks).slice(0, maxBytes);
      } catch {
        return new Uint8Array(0);
      }
    }
    return new Uint8Array(0);
  }

  // ---- JPEG ----
  const JPEG_ICC_PREFIX = ENC.encode("ICC_PROFILE\0");
  function jpegSegmentInfo(marker, payload) {
    if (marker === 0xe0) {
      const h = ascii(payload, 0, 5);
      if (h === "JFIF\0") return ["APP0:JFIF", "JFIF", "container", false];
      if (h === "JFXX\0") return ["APP0:JFXX", "JFXX", "other", true];
      return ["APP0", "APP0", "other", true];
    }
    if (marker === 0xe1) {
      if (ascii(payload, 0, 6) === "Exif\0\0") return ["APP1:EXIF", "EXIF", isAiPayload("exif", payload) ? "ai" : "exif", true];
      const hdr = ascii(payload, 0, 35);
      if (hdr.startsWith("http://ns.adobe.com/xap/1.0/\0") || hdr.startsWith("http://ns.adobe.com/xmp/extension/\0")) {
        const c = classifyTag("APP1:XMP", "XMP", UTF8.decode(payload));
        return ["APP1:XMP", "XMP", (c === "ai" || c === "c2pa") ? c : "xmp", true];
      }
      return ["APP1", "APP1", classifyTag("APP1", "APP1", UTF8.decode(payload)), true];
    }
    if (marker === 0xe2) {
      if (startsWith(payload, JPEG_ICC_PREFIX)) return ["APP2:ICC", "ICC_PROFILE", "color", true];
      const tag = ascii(payload, 0, 4);
      if (tag === "MPF\0") return ["APP2:MPF", "MPF", "other", true];
      if (ascii(payload, 0, 5) === "FPXR\0") return ["APP2:FPXR", "FPXR", "other", true];
      return ["APP2", "APP2", classifyTag("APP2", "APP2", UTF8.decode(payload.slice(0, 256))), true];
    }
    if (marker === 0xeb) return ["APP11:JUMBF", "JUMBF/C2PA", "c2pa", true];
    if (marker === 0xed) {
      const c = classifyTag("APP13:IPTC", "IPTC", UTF8.decode(payload));
      return ["APP13:IPTC", "IPTC", (c === "ai" || c === "c2pa") ? c : "iptc", true];
    }
    if (marker === 0xee && ascii(payload, 0, 5) === "Adobe") return ["APP14:Adobe", "AdobeColorTransform", "container", false];
    if (marker >= 0xe3 && marker <= 0xef) {
      const n = marker - 0xe0;
      return [`APP${n}`, `APP${n}`, classifyTag(`APP${n}`, `APP${n}`, UTF8.decode(payload)), true];
    }
    if (marker === 0xfe) return ["COM", "Comment", classifyTag("COM", "Comment", UTF8.decode(payload)), true];
    return ["UNKNOWN", `0x${marker.toString(16).toUpperCase()}`, "other", false];
  }

  function parseJpeg(data) {
    if (data.length < 4 || data[0] !== 0xff || data[1] !== 0xd8) throw new Error("Invalid JPEG file");
    const tokens = [];
    let pos = 2, trailing = new Uint8Array(0);
    while (pos < data.length) {
      if (data[pos] !== 0xff) throw new Error(`Expected JPEG marker at offset ${pos}`);
      const start = pos;
      while (pos < data.length && data[pos] === 0xff) pos++;
      if (pos >= data.length) break;
      const marker = data[pos++];
      if (marker === 0xd9) {
        tokens.push({ kind: "eoi", marker, raw: data.subarray(start, pos), payload: null });
        trailing = data.subarray(pos);
        break;
      }
      if (marker === 0x01 || marker === 0xd8 || (marker >= 0xd0 && marker <= 0xd7)) {
        tokens.push({ kind: "raw", marker, raw: data.subarray(start, pos), payload: null });
        continue;
      }
      if (pos + 2 > data.length) throw new Error("Truncated JPEG segment");
      const segLen = u16be(data, pos);
      if (segLen < 2 || pos + segLen > data.length) throw new Error("Invalid JPEG segment length");
      const payload = data.subarray(pos + 2, pos + segLen);
      const rawSeg = data.subarray(start, pos + segLen);
      pos += segLen;
      if (marker === 0xda) {
        const scanStart = pos;
        while (pos < data.length) {
          const ff = data.indexOf(0xff, pos);
          if (ff === -1) { pos = data.length; break; }
          let cur = ff + 1;
          while (cur < data.length && data[cur] === 0xff) cur++;
          if (cur >= data.length) { pos = data.length; break; }
          const nxt = data[cur];
          if (nxt === 0x00 || (nxt >= 0xd0 && nxt <= 0xd7)) { pos = cur + 1; continue; }
          pos = ff;
          break;
        }
        tokens.push({ kind: "scan", marker, raw: concat([rawSeg, data.subarray(scanStart, pos)]), payload: null });
      } else {
        tokens.push({ kind: "seg", marker, raw: rawSeg, payload });
      }
    }
    return { tokens, trailing };
  }

  function processJpeg(data, opts = null) {
    const { tokens, trailing } = parseJpeg(data);
    const tags = [], warnings = [], kept = [new Uint8Array([0xff, 0xd8])];
    for (const tk of tokens) {
      if (tk.kind === "seg" && ((tk.marker >= 0xe0 && tk.marker <= 0xef) || tk.marker === 0xfe)) {
        const [location, key, category, removable] = jpegSegmentInfo(tk.marker, tk.payload);
        if (removable) {
          const entry = { location, key, value_preview: truncate(tk.payload), category, removable: true };
          tags.push(entry);
          if (opts) {
            const isIcc = tk.marker === 0xe2 && startsWith(tk.payload, JPEG_ICC_PREFIX);
            const drop = isIcc ? (opts.stripColor && !opts.aiOnly)
              : opts.aiOnly ? (isAiTag(entry) || isAiPayload(key, tk.payload))
              : true;
            if (drop) continue;
          }
        }
      }
      kept.push(tk.raw);
    }
    if (trailing.length) {
      const cat = classifyTag("TRAILER", "TrailingBytes", UTF8.decode(trailing.slice(0, 512)));
      const entry = { location: "TRAILER", key: "TrailingBytes", value_preview: `${trailing.length} bytes after EOI`, category: cat, removable: true };
      tags.push(entry);
      if (trailing.length > 1024) warnings.push(`Trailing ${trailing.length} bytes after EOI (may hold preview/XMP/UltraHDR gain map)`);
      if (opts && opts.aiOnly && !(isAiTag(entry) || isAiPayload("trailer", trailing))) kept.push(trailing);
      else if (opts && trailing.length > 1024) warnings.push(`Removed ${trailing.length} trailing bytes after EOI`);
    } else if (!opts) {
      return { tags, warnings };
    }
    return { tags, warnings, bytes: opts ? concat(kept) : undefined };
  }

  // ---- PNG / APNG ----
  const PNG_SIG = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
  const PNG_KEEP = new Set(["IHDR", "PLTE", "IDAT", "IEND", "tRNS", "acTL", "fcTL", "fdAT"]);
  const PNG_COLOR = new Set(["iCCP", "sRGB", "gAMA", "cHRM", "cICP", "mDCV", "cLLI"]);
  const PNG_C2PA = new Set(["caBX", "jUMb", "jUMB"]);

  async function decodePngText(ctype, payload) {
    if (ctype === "tEXt") {
      const z = payload.indexOf(0);
      if (z === -1) return ["tEXt", LATIN1.decode(payload)];
      return [LATIN1.decode(payload.subarray(0, z)), LATIN1.decode(payload.subarray(z + 1))];
    }
    if (ctype === "zTXt") {
      const z = payload.indexOf(0);
      if (z === -1) return ["zTXt", ""];
      const text = await safeInflate(payload.subarray(z + 2));
      return [LATIN1.decode(payload.subarray(0, z)), LATIN1.decode(text)];
    }
    const z1 = payload.indexOf(0);
    if (z1 === -1 || z1 + 3 > payload.length) return ["iTXt", UTF8.decode(payload)];
    const key = LATIN1.decode(payload.subarray(0, z1));
    const compFlag = payload[z1 + 1];
    let p = z1 + 3;
    const z2 = payload.indexOf(0, p);
    p = z2 === -1 ? payload.length : z2 + 1;
    const z3 = payload.indexOf(0, p);
    p = z3 === -1 ? payload.length : z3 + 1;
    const raw = compFlag === 1 ? await safeInflate(payload.subarray(p)) : payload.subarray(p);
    return [key, UTF8.decode(raw)];
  }

  async function processPng(data, opts = null) {
    if (data.length < 8 || !startsWith(data, PNG_SIG)) throw new Error("Invalid PNG file");
    const tags = [], warnings = [], kept = [new Uint8Array(PNG_SIG)];
    let pos = 8, trailing = new Uint8Array(0);
    while (pos + 12 <= data.length) {
      const len = u32be(data, pos);
      const ctype = ascii(data, pos + 4, pos + 8);
      const end = pos + 12 + len;
      if (end > data.length) throw new Error(`Truncated PNG chunk ${ctype}`);
      const payload = data.subarray(pos + 8, pos + 8 + len);
      const raw = data.subarray(pos, end);
      pos = end;

      const isAncillary = ctype[0] >= "a" && ctype[0] <= "z";
      if (PNG_KEEP.has(ctype) || (!isAncillary && !PNG_C2PA.has(ctype))) {
        kept.push(raw);
      } else if (PNG_COLOR.has(ctype)) {
        tags.push({ location: `PNG:${ctype}`, key: ctype, value_preview: `${payload.length} bytes`, category: "color", removable: true });
        if (!opts || !opts.stripColor || opts.aiOnly) kept.push(raw);
      } else {
        let entry, fullText = "";
        if (ctype === "tEXt" || ctype === "zTXt" || ctype === "iTXt") {
          const [key, text] = await decodePngText(ctype, payload);
          fullText = text;
          entry = { location: `PNG:${ctype}`, key, value_preview: truncate(text), category: classifyTag(`PNG:${ctype}:${key}`, key, text), removable: true };
        } else if (PNG_C2PA.has(ctype)) {
          fullText = UTF8.decode(payload);
          entry = { location: `PNG:${ctype}`, key: ctype, value_preview: truncate(payload), category: "c2pa", removable: true };
        } else if (ctype === "eXIf") {
          fullText = UTF8.decode(payload);
          const c = classifyTag("PNG:eXIf", "EXIF", fullText);
          entry = { location: "PNG:eXIf", key: "EXIF", value_preview: truncate(payload), category: (c === "ai" || c === "c2pa") ? c : "exif", removable: true };
        } else if (ctype === "tIME" && payload.length === 7) {
          const pad = (n) => String(n).padStart(2, "0");
          const val = `${u16be(payload, 0)}-${pad(payload[2])}-${pad(payload[3])} ${pad(payload[4])}:${pad(payload[5])}:${pad(payload[6])}`;
          entry = { location: "PNG:tIME", key: "ModifyTime", value_preview: val, category: "other", removable: true };
        } else {
          fullText = UTF8.decode(payload);
          entry = { location: `PNG:${ctype}`, key: ctype, value_preview: truncate(payload), category: classifyTag(`PNG:${ctype}`, ctype, fullText), removable: true };
        }
        tags.push(entry);
        if (opts && opts.aiOnly && !(isAiTag(entry) || isAiPayload(entry.key, fullText))) kept.push(raw);
      }

      if (ctype === "IEND") { trailing = data.subarray(pos); break; }
    }
    if (trailing.length) {
      const entry = { location: "TRAILER", key: "TrailingBytes", value_preview: `${trailing.length} bytes after IEND`, category: classifyTag("TRAILER", "TrailingBytes", UTF8.decode(trailing.slice(0, 512))), removable: true };
      tags.push(entry);
      if (opts && opts.aiOnly && !isAiPayload("trailer", trailing)) kept.push(trailing);
      else warnings.push(opts ? `Removed ${trailing.length} trailing bytes after IEND` : `Trailing ${trailing.length} bytes after IEND`);
    }
    return opts ? { tags, warnings, bytes: concat(kept) } : { tags, warnings };
  }

  // ---- WebP ----
  const WEBP_KEEP = new Set(["VP8 ", "VP8L", "ANIM", "ANMF", "ALPH"]);
  function processWebp(data, opts = null) {
    if (data.length < 12 || ascii(data, 0, 4) !== "RIFF" || ascii(data, 8, 12) !== "WEBP") throw new Error("Invalid WebP file");
    const limit = Math.min(data.length, u32le(data, 4) + 8);
    const chunks = [];
    let pos = 12;
    while (pos + 8 <= limit) {
      const fourcc = ascii(data, pos, pos + 4);
      const sz = u32le(data, pos + 4);
      if (pos + 8 + sz > data.length) throw new Error(`Truncated WebP chunk ${fourcc}`);
      chunks.push({ fourcc, payload: data.subarray(pos + 8, pos + 8 + sz) });
      pos += 8 + sz + (sz & 1);
    }
    const trailing = data.subarray(pos);
    const tags = [], warnings = [], kept = [];
    let dropExif = false, dropXmp = false, dropIccp = false;
    for (const ch of chunks) {
      if (WEBP_KEEP.has(ch.fourcc) || ch.fourcc === "VP8X") { kept.push(ch); continue; }
      const name = ch.fourcc.trim();
      const txt = UTF8.decode(ch.payload);
      let entry;
      if (ch.fourcc === "ICCP") entry = { location: "WEBP:ICCP", key: "ICCP", value_preview: `${ch.payload.length} bytes`, category: "color", removable: true };
      else if (ch.fourcc === "C2PA" || ch.fourcc === "JUMB") entry = { location: `WEBP:${name}`, key: name, value_preview: truncate(ch.payload), category: "c2pa", removable: true };
      else if (ch.fourcc === "EXIF") {
        const c = classifyTag("WEBP:EXIF", "EXIF", txt);
        entry = { location: "WEBP:EXIF", key: "EXIF", value_preview: truncate(ch.payload), category: (c === "ai" || c === "c2pa") ? c : "exif", removable: true };
      } else if (ch.fourcc === "XMP ") {
        const c = classifyTag("WEBP:XMP", "XMP", txt);
        entry = { location: "WEBP:XMP", key: "XMP", value_preview: truncate(ch.payload), category: (c === "ai" || c === "c2pa") ? c : "xmp", removable: true };
      } else {
        entry = { location: `WEBP:${name}`, key: name, value_preview: truncate(ch.payload), category: classifyTag(`WEBP:${name}`, name, txt), removable: true };
      }
      tags.push(entry);
      if (ch.fourcc === "ICCP") {
        if (!opts || !opts.stripColor || opts.aiOnly) kept.push(ch); else dropIccp = true;
      } else if (!opts || (opts.aiOnly && !(isAiTag(entry) || isAiPayload(entry.key, ch.payload)))) {
        kept.push(ch);
      } else {
        if (ch.fourcc === "EXIF") dropExif = true;
        if (ch.fourcc === "XMP ") dropXmp = true;
      }
    }
    let keepTrailing = false;
    if (trailing.length) {
      tags.push({ location: "TRAILER", key: "TrailingBytes", value_preview: `${trailing.length} bytes after RIFF end`, category: classifyTag("TRAILER", "TrailingBytes", UTF8.decode(trailing.slice(0, 512))), removable: true });
      if (opts && opts.aiOnly && !isAiPayload("trailer", trailing)) keepTrailing = true;
      else warnings.push(opts ? "Removed trailing bytes after RIFF container" : `Trailing ${trailing.length} bytes after RIFF container`);
    }
    if (!opts) return { tags, warnings };
    const body = [ENC.encode("WEBP")];
    for (const ch of kept) {
      let payload = ch.payload;
      if (ch.fourcc === "VP8X" && payload.length >= 1) {
        let flags = payload[0];
        if (dropExif) flags &= ~0x08;
        if (dropXmp) flags &= ~0x04;
        if (dropIccp) flags &= ~0x20;
        payload = new Uint8Array(payload);
        payload[0] = flags;
      }
      body.push(ENC.encode(ch.fourcc), putU32le(payload.length), payload);
      if (payload.length & 1) body.push(new Uint8Array([0]));
    }
    const bodyBuf = concat(body);
    const out = [ENC.encode("RIFF"), putU32le(bodyBuf.length), bodyBuf];
    if (keepTrailing) out.push(trailing);
    return { tags, warnings, bytes: concat(out) };
  }

  // ---- GIF ----
  function readGifSubblocks(data, pos) {
    const parts = [];
    while (pos < data.length) {
      const sz = data[pos++];
      if (sz === 0) break;
      if (pos + sz > data.length) throw new Error("Truncated GIF sub-block");
      parts.push(data.subarray(pos, pos + sz));
      pos += sz;
    }
    return { payload: concat(parts), pos };
  }
  function processGif(data, opts = null) {
    if (data.length < 14 || (ascii(data, 0, 6) !== "GIF87a" && ascii(data, 0, 6) !== "GIF89a")) throw new Error("Invalid GIF file");
    let pos = 13 + ((data[10] & 0x80) ? 3 * (1 << ((data[10] & 7) + 1)) : 0);
    if (pos > data.length) throw new Error("Truncated GIF color table");
    const kept = [data.subarray(0, pos)];
    const tags = [], warnings = [];
    let trailing = new Uint8Array(0);
    while (pos < data.length) {
      const start = pos, intro = data[pos];
      if (intro === 0x3b) { kept.push(new Uint8Array([0x3b])); trailing = data.subarray(pos + 1); break; }
      if (intro === 0x2c) {
        if (pos + 10 > data.length) throw new Error("Truncated GIF image descriptor");
        pos += 10 + ((data[pos + 9] & 0x80) ? 3 * (1 << ((data[pos + 9] & 7) + 1)) : 0) + 1;
        pos = readGifSubblocks(data, pos).pos;
        kept.push(data.subarray(start, pos));
      } else if (intro === 0x21) {
        const label = data[pos + 1];
        const res = readGifSubblocks(data, pos + 2);
        pos = res.pos;
        const raw = data.subarray(start, pos);
        let entry = null;
        if (label === 0xfe) entry = { location: "GIF:COM", key: "Comment", value_preview: truncate(res.payload), category: classifyTag("GIF:COM", "Comment", UTF8.decode(res.payload)), removable: true };
        else if (label === 0x01) entry = { location: "GIF:PlainText", key: "PlainText", value_preview: truncate(res.payload.slice(12)), category: classifyTag("GIF:PlainText", "PlainText", UTF8.decode(res.payload.slice(12))), removable: true };
        else if (label === 0xff) {
          const appId = ascii(res.payload, 0, 11);
          if (appId !== "NETSCAPE2.0" && appId !== "ANIMEXTS1.0") {
            const body = res.payload.subarray(11);
            entry = { location: "GIF:APP", key: appId.trim() || "ApplicationExt", value_preview: truncate(body), category: classifyTag(`GIF:APP:${appId}`, appId, UTF8.decode(body)), removable: true };
          }
        } else if (label !== 0xf9) {
          entry = { location: `GIF:0x${label.toString(16).toUpperCase()}`, key: `Ext0x${label.toString(16).toUpperCase()}`, value_preview: truncate(res.payload), category: "other", removable: true };
        }
        if (entry) {
          tags.push(entry);
          if (!opts || (opts.aiOnly && !(isAiTag(entry) || isAiPayload(entry.key, res.payload)))) kept.push(raw);
        } else kept.push(raw);
      } else throw new Error(`Unknown GIF block 0x${intro.toString(16)}`);
    }
    if (trailing.length) {
      tags.push({ location: "TRAILER", key: "TrailingBytes", value_preview: `${trailing.length} bytes after 0x3B`, category: classifyTag("TRAILER", "TrailingBytes", UTF8.decode(trailing.slice(0, 512))), removable: true });
      if (opts && opts.aiOnly && !isAiPayload("trailer", trailing)) kept.push(trailing);
      else warnings.push(opts ? `Removed ${trailing.length} trailing bytes after GIF trailer` : `Trailing ${trailing.length} bytes after GIF trailer`);
    }
    return opts ? { tags, warnings, bytes: concat(kept) } : { tags, warnings };
  }

  // ---- BMP ----
  function bmpEnd(data) {
    if (data.length < 54 || data[0] !== 0x42 || data[1] !== 0x4d) throw new Error("Invalid BMP file");
    const off = u32le(data, 10), dib = u32le(data, 14);
    if (dib >= 40) {
      const w = Math.abs(new DataView(data.buffer, data.byteOffset, data.byteLength).getInt32(18, true));
      const h = Math.abs(new DataView(data.buffer, data.byteOffset, data.byteLength).getInt32(22, true));
      const bpp = u16le(data, 28), comp = u32le(data, 30), imgSz = u32le(data, 34);
      if (imgSz > 0) return Math.min(data.length, off + imgSz);
      if (comp === 0 && w > 0 && h > 0 && bpp > 0) return Math.min(data.length, off + Math.floor((w * bpp + 31) / 32) * 4 * h);
    }
    const bfSz = u32le(data, 2);
    return bfSz >= off ? Math.min(data.length, bfSz) : data.length;
  }
  function processBmp(data, opts = null) {
    const end = bmpEnd(data);
    if (end >= data.length) return opts ? { tags: [], warnings: [], bytes: data } : { tags: [], warnings: [] };
    const tail = data.subarray(end);
    const tags = [{ location: "BMP:TRAILER", key: "TrailingBytes", value_preview: `${tail.length} bytes`, category: classifyTag("BMP:TRAILER", "TrailingBytes", UTF8.decode(tail.slice(0, 512))), removable: true }];
    if (!opts) return { tags, warnings: [`Trailing ${tail.length} bytes past BMP pixel array`] };
    if (opts.aiOnly && !isAiPayload("trailer", tail)) return { tags, warnings: [], bytes: data };
    const out = new Uint8Array(data.subarray(0, end));
    out.set(putU32le(out.length), 2);
    return { tags, warnings: [`Removed ${tail.length} trailing bytes past BMP pixel array`], bytes: out };
  }

  // ---- TIFF (classic LE/BE compacted writer) ----
  const TIFF_TYPE_SZ = { 1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8 };
  const TIFF_STRUCT = new Set([254, 255, 256, 257, 258, 259, 262, 266, 273, 274, 277, 278, 279, 284, 292, 293, 317, 320, 322, 323, 324, 325, 338, 339, 340, 341, 347, 529, 530, 531, 532]);
  const TIFF_NAMES = { 270: "ImageDescription", 271: "Make", 272: "Model", 305: "Software", 306: "DateTime", 315: "Artist", 316: "HostComputer", 700: "XMP", 33432: "Copyright", 33723: "IPTC", 34377: "Photoshop", 34665: "ExifIFD", 34675: "ICC_PROFILE", 34853: "GPSIFD", 40965: "InteropIFD" };

  function processTiff(data, opts = null) {
    if (data.length < 8) throw new Error("Invalid TIFF file");
    const le = data[0] === 0x49 && data[1] === 0x49 && data[2] === 0x2a && data[3] === 0;
    const be = data[0] === 0x4d && data[1] === 0x4d && data[2] === 0 && data[3] === 0x2a;
    if (!le && !be) throw new Error("Only classic TIFF is supported in browser (use local ExifTool for BigTIFF)");
    const dv = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const ifds = [], seen = new Set();
    let cur = dv.getUint32(4, le);
    while (cur && !seen.has(cur) && cur + 2 <= data.length) {
      seen.add(cur);
      const cnt = dv.getUint16(cur, le);
      const entries = [];
      let p = cur + 2;
      for (let i = 0; i < cnt; i++) {
        if (p + 12 > data.length) throw new Error("Truncated TIFF IFD");
        const tag = dv.getUint16(p, le), ft = dv.getUint16(p + 2, le), n = dv.getUint32(p + 4, le);
        const sz = TIFF_TYPE_SZ[ft];
        if (!sz) throw new Error(`Unsupported TIFF field type ${ft} (use local ExifTool)`);
        if (tag === 330) throw new Error("TIFF with SubIFDs requires local ExifTool");
        const byteLen = n * sz;
        let payload;
        if (byteLen <= 4) payload = data.subarray(p + 8, p + 8 + byteLen);
        else {
          const off = dv.getUint32(p + 8, le);
          if (off + byteLen > data.length) throw new Error(`Truncated TIFF tag ${tag}`);
          payload = data.subarray(off, off + byteLen);
        }
        entries.push({ tag, ft, n, payload });
        p += 12;
      }
      ifds.push(entries);
      cur = p + 4 <= data.length ? dv.getUint32(p, le) : 0;
    }

    const tags = [], keptIfds = [];
    for (let idx = 0; idx < ifds.length; idx++) {
      const kept = [];
      for (const e of ifds[idx]) {
        if (TIFF_STRUCT.has(e.tag)) { kept.push(e); continue; }
        const name = TIFF_NAMES[e.tag] || `Tag${e.tag}`;
        let entry;
        if (e.tag === 34675) entry = { location: `TIFF:IFD${idx}`, key: name, value_preview: `${e.payload.length} bytes`, category: "color", removable: true };
        else if (e.tag === 34665) entry = { location: `TIFF:IFD${idx}`, key: name, value_preview: "Exif Sub-IFD pointer", category: "exif", removable: true };
        else if (e.tag === 34853) entry = { location: `TIFF:IFD${idx}`, key: name, value_preview: "GPS Sub-IFD pointer", category: "gps", removable: true };
        else if (e.tag === 700) {
          const c = classifyTag(`TIFF:IFD${idx}:XMP`, name, UTF8.decode(e.payload));
          entry = { location: `TIFF:IFD${idx}`, key: name, value_preview: truncate(e.payload), category: (c === "ai" || c === "c2pa") ? c : "xmp", removable: true };
        } else if (e.tag === 33723 || e.tag === 34377) {
          const c = classifyTag(`TIFF:IFD${idx}:IPTC`, name, UTF8.decode(e.payload));
          entry = { location: `TIFF:IFD${idx}`, key: name, value_preview: truncate(e.payload), category: (c === "ai" || c === "c2pa") ? c : "iptc", removable: true };
        } else {
          const txt = e.ft === 2 ? UTF8.decode(e.payload).replace(/\0+$/, "") : truncate(e.payload);
          entry = { location: `TIFF:IFD${idx}`, key: name, value_preview: truncate(txt), category: classifyTag(`TIFF:IFD${idx}`, name, txt), removable: true };
        }
        tags.push(entry);
        if (e.tag === 34675 && (!opts || !opts.stripColor || opts.aiOnly)) kept.push(e);
        else if (opts && opts.aiOnly && !(isAiTag(entry) || isAiPayload(entry.key, e.payload))) {
          if (e.tag === 34665 || e.tag === 34853 || e.tag === 40965) throw new Error("Preserving non-AI Exif/GPS Sub-IFD in AI-only mode requires local ExifTool");
          kept.push(e);
        }
      }
      kept.sort((a, b) => a.tag - b.tag);
      keptIfds.push(kept);
    }
    if (!opts) return { tags, warnings: [] };

    const out = [le ? new Uint8Array([0x49, 0x49, 0x2a, 0, 0, 0, 0, 0]) : new Uint8Array([0x4d, 0x4d, 0, 0x2a, 0, 0, 0, 0])];
    let len = 8;
    const pushBuf = (b) => { out.push(b); len += b.length; };
    const alignEven = () => { if (len & 1) pushBuf(new Uint8Array([0])); };
    const readInts = (e) => {
      const v = new DataView(e.payload.buffer, e.payload.byteOffset, e.payload.byteLength);
      const arr = [];
      for (let i = 0; i < e.n; i++) arr.push(e.ft === 3 ? v.getUint16(i * 2, le) : v.getUint32(i * 4, le));
      return arr;
    };
    const packU32 = (arr) => {
      const b = new Uint8Array(arr.length * 4), v = new DataView(b.buffer);
      arr.forEach((n, i) => v.setUint32(i * 4, n, le));
      return b;
    };

    const rebuilt = [];
    for (const entries of keptIfds) {
      const byTag = new Map(entries.map((e) => [e.tag, e]));
      for (const [ot, ct] of [[273, 279], [324, 325]]) {
        if (!byTag.has(ot) || !byTag.has(ct)) continue;
        const offs = readInts(byTag.get(ot)), cnts = readInts(byTag.get(ct));
        const newOffs = [];
        for (let i = 0; i < offs.length; i++) {
          alignEven();
          newOffs.push(len);
          pushBuf(data.subarray(offs[i], offs[i] + cnts[i]));
        }
        byTag.set(ot, { tag: ot, ft: 4, n: newOffs.length, payload: packU32(newOffs) });
        byTag.set(ct, { tag: ct, ft: 4, n: cnts.length, payload: packU32(cnts) });
      }
      rebuilt.push([...byTag.values()].sort((a, b) => a.tag - b.tag));
    }

    alignEven();
    const firstIfdOff = rebuilt.length ? len : 0;
    const ifdStarts = [];
    const tableBufs = [];
    for (let i = 0; i < rebuilt.length; i++) {
      alignEven();
      const ifdStart = len;
      ifdStarts.push(ifdStart);
      const entries = rebuilt[i];
      const tbl = new Uint8Array(2 + 12 * entries.length + 4);
      const tv = new DataView(tbl.buffer);
      tv.setUint16(0, entries.length, le);
      pushBuf(tbl);
      let p = 2;
      for (const e of entries) {
        tv.setUint16(p, e.tag, le);
        tv.setUint16(p + 2, e.ft, le);
        tv.setUint32(p + 4, e.n, le);
        if (e.payload.length <= 4) tbl.set(e.payload, p + 8);
        else {
          alignEven();
          tv.setUint32(p + 8, len, le);
          pushBuf(e.payload);
        }
        p += 12;
      }
      tableBufs.push({ tv, nextPos: p });
    }
    for (let i = 0; i < tableBufs.length; i++) {
      tableBufs[i].tv.setUint32(tableBufs[i].nextPos, i + 1 < ifdStarts.length ? ifdStarts[i + 1] : 0, le);
    }
    const finalBytes = concat(out);
    new DataView(finalBytes.buffer).setUint32(4, firstIfdOff, le);
    return { tags, warnings: [], bytes: finalBytes };
  }

  // ---- SVG (browser DOMParser) ----
  const EDITOR_NS = [
    "http://www.inkscape.org/", "http://sodipodi.sourceforge.net/",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#", "http://creativecommons.org/ns#",
    "http://purl.org/dc/", "http://ns.adobe.com/", "http://www.adobe.com/",
  ];
  const isEditorNs = (ns) => !!ns && EDITOR_NS.some((p) => ns.toLowerCase().startsWith(p));
  function processSvg(data, opts = null) {
    if (typeof DOMParser === "undefined") return { tags: [], warnings: ["SVG cleaning runs in browser DOMParser"] };
    const txt = UTF8.decode(data);
    const doc = new DOMParser().parseFromString(txt, "image/svg+xml");
    if (doc.querySelector("parsererror")) throw new Error("Invalid SVG XML");
    const tags = [];
    const walk = (node) => {
      for (const child of Array.from(node.childNodes)) {
        if (child.nodeType === 8) {
          const body = child.nodeValue || "";
          const entry = { location: "SVG:Comment", key: "comment", value_preview: truncate(body), category: classifyTag("SVG:Comment", "comment", body), removable: true };
          tags.push(entry);
          if (opts && (!opts.aiOnly || isAiPayload("comment", body))) node.removeChild(child);
        } else if (child.nodeType === 1) {
          const local = child.localName || child.nodeName;
          if (local.toLowerCase() === "metadata" || local.toLowerCase() === "rdf" || isEditorNs(child.namespaceURI)) {
            const blob = new XMLSerializer().serializeToString(child);
            const entry = { location: "SVG:Element", key: local, value_preview: truncate(blob), category: classifyTag("SVG:Element", local, blob), removable: true };
            tags.push(entry);
            if (opts && (!opts.aiOnly || isAiTag(entry) || isAiPayload(local, blob))) { node.removeChild(child); continue; }
          }
          for (const attr of Array.from(child.attributes || [])) {
            if (isEditorNs(attr.namespaceURI)) {
              const entry = { location: "SVG:Attr", key: `${local}@${attr.localName}`, value_preview: truncate(attr.value), category: classifyTag("SVG:Attr", attr.localName, attr.value), removable: true };
              tags.push(entry);
              if (opts && (!opts.aiOnly || isAiTag(entry) || isAiPayload(attr.localName, attr.value))) child.removeAttributeNode(attr);
            }
          }
          walk(child);
        }
      }
    };
    walk(doc);
    if (!opts) return { tags, warnings: [] };
    const out = '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(doc.documentElement);
    return { tags, warnings: [], bytes: ENC.encode(out) };
  }

  // ---- ISOBMFF inspect-only (MP4/MOV/M4V/3GP/HEIC/HEIF/AVIF) ----
  const ISO_CONTAINERS = new Set(["moov", "trak", "mdia", "minf", "stbl", "udta", "edts", "dinf", "iprp", "ipco", "ilst", "mvex", "moof", "traf"]);
  function hexUuid(u8) {
    const h = Array.from(u8).map((b) => b.toString(16).padStart(2, "0")).join("");
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
  }
  async function readSlice(fileOrBytes, start, len) {
    if (fileOrBytes instanceof Uint8Array) return fileOrBytes.subarray(start, Math.min(fileOrBytes.length, start + len));
    return new Uint8Array(await fileOrBytes.slice(start, Math.min(fileOrBytes.size, start + len)).arrayBuffer());
  }
  async function inspectIsobmff(fileOrBytes) {
    const total = fileOrBytes instanceof Uint8Array ? fileOrBytes.length : fileOrBytes.size;
    const tags = [];
    async function walk(start, end, trail, depth) {
      if (depth > 8) return;
      let pos = start;
      while (pos + 8 <= end) {
        const hdr = await readSlice(fileOrBytes, pos, 16);
        if (hdr.length < 8) break;
        let sz = u32be(hdr, 0);
        const type = ascii(hdr, 4, 8);
        let hlen = 8;
        if (sz === 1) {
          if (hdr.length < 16) break;
          sz = Number(new DataView(hdr.buffer, hdr.byteOffset, 16).getBigUint64(8, false));
          hlen = 16;
        } else if (sz === 0) sz = end - pos;
        if (sz < hlen || pos + sz > end) break;
        const boxEnd = pos + sz, loc = trail ? `${trail}/${type}` : type;
        if (type === "uuid" && sz >= hlen + 16) {
          const uid = hexUuid(await readSlice(fileOrBytes, pos + hlen, 16));
          const sample = await readSlice(fileOrBytes, pos + hlen + 16, Math.min(boxEnd - pos - hlen - 16, 4096));
          const cat = uid === C2PA_UUID ? "c2pa" : uid === XMP_UUID ? ((classifyTag(loc, "XMP", UTF8.decode(sample)) === "ai") ? "ai" : "xmp") : classifyTag(loc, uid, UTF8.decode(sample));
          tags.push({ location: `ISOBMFF:${loc}`, key: `uuid:${uid}`, value_preview: truncate(sample) || "metadata box", category: cat, removable: true });
        } else if (type === "jumb" || type === "c2pa") {
          const sample = await readSlice(fileOrBytes, pos + hlen, Math.min(boxEnd - pos - hlen, 4096));
          tags.push({ location: `ISOBMFF:${loc}`, key: type, value_preview: truncate(sample) || "JUMBF/C2PA box", category: "c2pa", removable: true });
        } else if (type === "XMP_") {
          const sample = await readSlice(fileOrBytes, pos + hlen, Math.min(boxEnd - pos - hlen, 4096));
          const c = classifyTag(loc, "XMP_", UTF8.decode(sample));
          tags.push({ location: `ISOBMFF:${loc}`, key: "XMP_", value_preview: truncate(sample), category: (c === "ai" || c === "c2pa") ? c : "xmp", removable: true });
        } else if (type === "iinf") {
          const buf = await readSlice(fileOrBytes, pos + hlen, Math.min(boxEnd - pos - hlen, 16384));
          if (buf.length >= 6) {
            const ver = buf[0];
            let p = ver === 0 ? 6 : 8;
            const cnt = ver === 0 ? u16be(buf, 4) : (buf.length >= 8 ? u32be(buf, 4) : 0);
            for (let i = 0; i < Math.min(cnt, 256) && p + 8 <= buf.length; i++) {
              const bsz = u32be(buf, p), bt = ascii(buf, p + 4, p + 8);
              if (bsz < 8 || p + bsz > buf.length) break;
              if (bt === "infe" && bsz >= 12 && buf[p + 8] >= 2) {
                const toff = p + 12 + (buf[p + 8] === 2 ? 2 : 4) + 2;
                if (toff + 4 <= p + bsz) {
                  const it = ascii(buf, toff, toff + 4);
                  const rest = LATIN1.decode(buf.subarray(toff + 4, p + bsz));
                  if (it === "Exif") tags.push({ location: `ISOBMFF:${trail}/iinf`, key: "ExifItem", value_preview: "HEIF/AVIF Exif item", category: "exif", removable: true });
                  else if (it === "mime" && /rdf\+xml|xmp/i.test(rest)) tags.push({ location: `ISOBMFF:${trail}/iinf`, key: "XMPItem", value_preview: truncate(rest), category: "xmp", removable: true });
                  else if (it === "mime" && /c2pa|jumbf/i.test(rest)) tags.push({ location: `ISOBMFF:${trail}/iinf`, key: "C2PAItem", value_preview: truncate(rest), category: "c2pa", removable: true });
                }
              }
              p += bsz;
            }
          }
        } else if (type === "meta" && boxEnd - pos - hlen >= 4) {
          await walk(pos + hlen + 4, boxEnd, loc, depth + 1);
        } else if (ISO_CONTAINERS.has(type)) {
          await walk(pos + hlen, boxEnd, loc, depth + 1);
        }
        pos = boxEnd;
      }
    }
    await walk(0, total, "", 0);
    return tags;
  }

  function diffTags(before, after) {
    const counts = new Map();
    for (const t of after) {
      const k = `${t.location}\0${t.key}\0${t.category}\0${t.value_preview}`;
      counts.set(k, (counts.get(k) || 0) + 1);
    }
    const removed = [];
    for (const t of before) {
      const k = `${t.location}\0${t.key}\0${t.category}\0${t.value_preview}`;
      const c = counts.get(k) || 0;
      if (c > 0) counts.set(k, c - 1); else removed.push(t);
    }
    return removed;
  }

  async function inspectFile(fileOrBytes, name = "file") {
    const head = await readSlice(fileOrBytes, 0, 1024);
    const fmt = detectFormat(head, name);
    const size = fileOrBytes instanceof Uint8Array ? fileOrBytes.length : fileOrBytes.size;
    if (ISOBMFF_FORMATS.has(fmt)) {
      const tags = await inspectIsobmff(fileOrBytes);
      return {
        name, fmt, size, mediaKind: ["mp4", "mov", "m4v", "3gp"].includes(fmt) ? "video" : "image",
        canCleanInBrowser: false, tags,
        warnings: [`${fmt.toUpperCase()} cleaning requires the local Python tool (ffmpeg / optional ExifTool). Browser demo shows container provenance boxes only.`],
      };
    }
    if (!IMAGE_CLEAN_FORMATS.has(fmt)) {
      return {
        name, fmt, size, mediaKind: ["mkv", "webm", "avi"].includes(fmt) ? "video" : "other",
        canCleanInBrowser: false, tags: [],
        warnings: [fmt === "unsupported" ? "Unsupported file format." : `${fmt.toUpperCase()} cleaning requires the local Python tool.`],
      };
    }
    const data = fileOrBytes instanceof Uint8Array ? fileOrBytes : new Uint8Array(await fileOrBytes.arrayBuffer());
    const res = fmt === "jpeg" ? processJpeg(data, null)
      : fmt === "png" ? await processPng(data, null)
      : fmt === "webp" ? processWebp(data, null)
      : fmt === "gif" ? processGif(data, null)
      : fmt === "tiff" ? processTiff(data, null)
      : fmt === "svg" ? processSvg(data, null)
      : processBmp(data, null);
    return { name, fmt, size, mediaKind: "image", canCleanInBrowser: true, tags: res.tags, warnings: res.warnings };
  }

  async function cleanBytes(data, fmt, opts = { aiOnly: false, stripColor: false }) {
    const res = fmt === "jpeg" ? processJpeg(data, opts)
      : fmt === "png" ? await processPng(data, opts)
      : fmt === "webp" ? processWebp(data, opts)
      : fmt === "gif" ? processGif(data, opts)
      : fmt === "tiff" ? processTiff(data, opts)
      : fmt === "svg" ? processSvg(data, opts)
      : processBmp(data, opts);
    const after = await inspectFile(res.bytes, `out.${fmt}`);
    return {
      bytes: res.bytes,
      mime: MIME_BY_FMT[fmt] || "application/octet-stream",
      beforeTags: res.tags,
      removedTags: diffTags(res.tags, after.tags),
      remainingTags: after.tags,
      warnings: res.warnings,
    };
  }

  // ---- Pure-JS STORE ZIP builder ----
  function buildZip(entries) {
    const locals = [], centrals = [];
    let offset = 0;
    const now = new Date();
    const dosTime = ((now.getHours() << 11) | (now.getMinutes() << 5) | (now.getSeconds() >> 1)) & 0xffff;
    const dosDate = ((((now.getFullYear() - 1980) & 0x7f) << 9) | ((now.getMonth() + 1) << 5) | now.getDate()) & 0xffff;
    const seen = new Set();

    for (const item of entries) {
      let arc = item.name;
      let idx = 1;
      while (seen.has(arc)) {
        const dot = item.name.lastIndexOf(".");
        arc = dot > 0 ? `${item.name.slice(0, dot)}_${idx}${item.name.slice(dot)}` : `${item.name}_${idx}`;
        idx++;
      }
      seen.add(arc);
      const nameB = ENC.encode(arc);
      const data = item.bytes;
      const crc = crc32(data);
      const lhdr = new Uint8Array(30 + nameB.length);
      const lv = new DataView(lhdr.buffer);
      lv.setUint32(0, 0x04034b50, true);
      lv.setUint16(4, 20, true);
      lv.setUint16(6, 0x0800, true); // UTF-8 flag
      lv.setUint16(10, dosTime, true);
      lv.setUint16(12, dosDate, true);
      lv.setUint32(14, crc, true);
      lv.setUint32(18, data.length, true);
      lv.setUint32(22, data.length, true);
      lv.setUint16(26, nameB.length, true);
      lhdr.set(nameB, 30);
      locals.push(lhdr, data);

      const chdr = new Uint8Array(46 + nameB.length);
      const cv = new DataView(chdr.buffer);
      cv.setUint32(0, 0x02014b50, true);
      cv.setUint16(4, 20, true);
      cv.setUint16(6, 20, true);
      cv.setUint16(8, 0x0800, true);
      cv.setUint16(12, dosTime, true);
      cv.setUint16(14, dosDate, true);
      cv.setUint32(16, crc, true);
      cv.setUint32(20, data.length, true);
      cv.setUint32(24, data.length, true);
      cv.setUint16(28, nameB.length, true);
      cv.setUint32(42, offset, true);
      chdr.set(nameB, 46);
      centrals.push(chdr);
      offset += lhdr.length + data.length;
    }
    const cdBuf = concat(centrals);
    const eocd = new Uint8Array(22);
    const ev = new DataView(eocd.buffer);
    ev.setUint32(0, 0x06054b50, true);
    ev.setUint16(8, entries.length, true);
    ev.setUint16(10, entries.length, true);
    ev.setUint32(12, cdBuf.length, true);
    ev.setUint32(16, offset, true);
    return concat([...locals, cdBuf, eocd]);
  }

  // ---- Built-in synthetic AI-tagged sample PNG (no external fetch) ----
  function pngChunk(type, data) {
    const t = ENC.encode(type);
    const body = concat([t, data]);
    return concat([putU32be(data.length), body, putU32be(crc32(body))]);
  }
  function storedZlib(raw) {
    // Uncompressed DEFLATE block wrapped in zlib header + Adler-32 (zero deps).
    const blocks = [];
    for (let off = 0; off < raw.length; off += 65535) {
      const slice = raw.subarray(off, Math.min(raw.length, off + 65535));
      const last = off + slice.length >= raw.length ? 1 : 0;
      const len = slice.length;
      blocks.push(new Uint8Array([last, len & 255, (len >>> 8) & 255, (~len) & 255, ((~len) >>> 8) & 255]), slice);
    }
    let a = 1, b = 0;
    for (let i = 0; i < raw.length; i++) { a = (a + raw[i]) % 65521; b = (b + a) % 65521; }
    return concat([new Uint8Array([0x78, 0x01]), ...blocks, putU32be(((b << 16) | a) >>> 0)]);
  }
  function createSampleAiPng() {
    const w = 160, h = 100;
    const scanlines = new Uint8Array(h * (1 + w * 3));
    for (let y = 0; y < h; y++) {
      let row = y * (1 + w * 3);
      scanlines[row++] = 0;
      for (let x = 0; x < w; x++) {
        scanlines[row++] = Math.round(28 + (x / w) * 90);
        scanlines[row++] = Math.round(62 + (y / h) * 140);
        scanlines[row++] = Math.round(140 + ((w - x) / w) * 110);
      }
    }
    const ihdr = concat([putU32be(w), putU32be(h), new Uint8Array([8, 2, 0, 0, 0])]);
    const aiText = ENC.encode("parameters\0minimal blue gradient, Steps: 24, Sampler: Euler a, CFG scale: 7, Model: demo-flux");
    const c2pa = ENC.encode("jumb urn:c2pa:demo claim_generator=DemoAI/1.0 trainedAlgorithmicMedia");
    const exif = ENC.encode("II*\0GPSLatitude=37.7749 Camera=DemoCam");
    const tme = new Uint8Array([0x07, 0xea, 12, 28, 12, 0, 0]);
    return concat([
      new Uint8Array(PNG_SIG),
      pngChunk("IHDR", ihdr),
      pngChunk("tEXt", aiText),
      pngChunk("caBX", c2pa),
      pngChunk("eXIf", exif),
      pngChunk("tIME", tme),
      pngChunk("IDAT", storedZlib(scanlines)),
      pngChunk("IEND", new Uint8Array(0)),
    ]);
  }

  return {
    detectFormat, inspectFile, cleanBytes, cleanedFilename, isAiTag, buildZip, createSampleAiPng, crc32,
  };
});
