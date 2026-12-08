/** docs/PROTOCOL.md 3.2 节：10 字节大端头二进制帧解析与 H.264 / H.265 (HEVC) 工具 */

export const MSG_CONFIG = 0x01
export const MSG_H264 = 0x02
export const MSG_JPEG = 0x03
export const MSG_HEVC = 0x04

export const FLAG_KEYFRAME = 0x01
export const FLAG_CODEC_CONFIG = 0x02

export interface ParsedFrame {
  msgType: number
  flags: number
  ptsUs: number
  payload: Uint8Array
}

export function parseBinaryFrame(buffer: ArrayBuffer): ParsedFrame | null {
  if (buffer.byteLength <= 10) return null
  const view = new DataView(buffer)
  const msgType = view.getUint8(0)
  const flags = view.getUint8(1)
  // uint64 大端：高位在前，转为 JS number（微秒级时间戳精度足够）
  const high = view.getUint32(2, false)
  const low = view.getUint32(6, false)
  const ptsUs = high * 0x100000000 + low
  return {
    msgType,
    flags,
    ptsUs,
    payload: new Uint8Array(buffer, 10),
  }
}

function trimTrailingZeros(nal: Uint8Array): Uint8Array {
  let end = nal.length
  while (end > 0 && nal[end - 1] === 0) end -= 1
  return nal.subarray(0, end)
}

/** 拆分 Annex-B 码流为 NAL 单元（不含起始码） */
export function splitAnnexB(data: Uint8Array): Uint8Array[] {
  const nals: Uint8Array[] = []
  const length = data.length
  let index = 0
  let start = -1

  while (index + 2 < length) {
    if (data[index] === 0 && data[index + 1] === 0 && data[index + 2] === 1) {
      if (start >= 0) {
        const nal = trimTrailingZeros(data.subarray(start, index))
        if (nal.length > 0) nals.push(nal)
      }
      index += 3
      start = index
      continue
    }
    index += 1
  }

  if (start >= 0) {
    const nal = trimTrailingZeros(data.subarray(start, length))
    if (nal.length > 0) nals.push(nal)
  }
  return nals
}

/** 将已拆分的 NAL 列表转换为 AVCC（4 字节大端长度前缀） */
export function nalsToAvcc(nals: Uint8Array[]): Uint8Array {
  let total = 0
  for (const nal of nals) total += 4 + nal.length
  const out = new Uint8Array(total)
  let offset = 0
  for (const nal of nals) {
    out[offset] = (nal.length >>> 24) & 0xff
    out[offset + 1] = (nal.length >>> 16) & 0xff
    out[offset + 2] = (nal.length >>> 8) & 0xff
    out[offset + 3] = nal.length & 0xff
    offset += 4
    out.set(nal, offset)
    offset += nal.length
  }
  return out
}

/** 将 Annex-B 转换为 AVCC（4 字节大端长度前缀） */
export function annexbToAvcc(data: Uint8Array): Uint8Array {
  const nals = splitAnnexB(data)
  if (nals.length === 0) return data
  return nalsToAvcc(nals)
}

export function bytesEqual(a: Uint8Array | null, b: Uint8Array | null): boolean {
  if (a === b) return true
  if (!a || !b || a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false
  }
  return true
}

/** 由 SPS/PPS 构建 AVCDecoderConfigurationRecord（avcC） */
export function buildAvcC(sps: Uint8Array, pps: Uint8Array): Uint8Array {
  const out = new Uint8Array(11 + sps.length + pps.length)
  let offset = 0

  out[offset] = 1
  offset += 1
  out[offset] = sps[1] ?? 0x42
  offset += 1
  out[offset] = sps[2] ?? 0x00
  offset += 1
  out[offset] = sps[3] ?? 0x1e
  offset += 1
  out[offset] = 0xff // reserved(6) + lengthSizeMinusOne(2)
  offset += 1
  out[offset] = 0xe1 // reserved(3) + numOfSPS(5)=1
  offset += 1
  out[offset] = (sps.length >> 8) & 0xff
  out[offset + 1] = sps.length & 0xff
  offset += 2
  out.set(sps, offset)
  offset += sps.length
  out[offset] = 1 // numOfPPS
  offset += 1
  out[offset] = (pps.length >> 8) & 0xff
  out[offset + 1] = pps.length & 0xff
  offset += 2
  out.set(pps, offset)
  return out
}

export function codecFromSps(sps: Uint8Array): string {
  const hex = (value: number) => value.toString(16).padStart(2, '0')
  return `avc1.${hex(sps[1] ?? 0x42)}${hex(sps[2] ?? 0x00)}${hex(sps[3] ?? 0x1e)}`
}

export function nalUnitType(nal: Uint8Array): number {
  return (nal[0] ?? 0) & 0x1f
}

export const NAL_SPS = 7
export const NAL_PPS = 8
export const NAL_IDR = 5

export const HEVC_NAL_VPS = 32
export const HEVC_NAL_SPS = 33
export const HEVC_NAL_PPS = 34

export function hevcNalUnitType(nal: Uint8Array): number {
  return ((nal[0] ?? 0) >> 1) & 0x3f
}

export function isHevcIrapNal(nalType: number): boolean {
  return nalType >= 16 && nalType <= 21
}

export function isHevcVclNal(nalType: number): boolean {
  return nalType >= 0 && nalType <= 31
}

/** 将 NAL 列表按 4 字节起始码拼回 Annex-B 码流 */
export function nalsToAnnexB(nals: Uint8Array[]): Uint8Array {
  let total = 0
  for (const nal of nals) total += 4 + nal.length
  const out = new Uint8Array(total)
  let offset = 0
  for (const nal of nals) {
    out[offset] = 0
    out[offset + 1] = 0
    out[offset + 2] = 0
    out[offset + 3] = 1
    offset += 4
    out.set(nal, offset)
    offset += nal.length
  }
  return out
}

function stripEmulationPrevention(data: Uint8Array, limit = 16): Uint8Array {
  const out: number[] = []
  let i = 0
  while (i < data.length && out.length < limit) {
    if (i + 2 < data.length && data[i] === 0 && data[i + 1] === 0 && data[i + 2] === 3) {
      out.push(0, 0)
      i += 3
      continue
    }
    out.push(data[i])
    i += 1
  }
  return new Uint8Array(out)
}

function reverseBits32(value: number): number {
  let rev = 0
  for (let bit = 0; bit < 32; bit += 1) {
    if (((value >>> bit) & 1) !== 0) {
      rev = (rev | (1 << (31 - bit))) >>> 0
    }
  }
  return rev >>> 0
}

/** 从 HEVC SPS NAL（不含起始码）解析 RFC 6381 `hev1.*` codec 串 */
export function codecFromHevcSps(sps: Uint8Array, fallback = 'hev1.1.6.L120.90'): string {
  if (sps.length < 15) return fallback
  const rbsp = stripEmulationPrevention(sps.subarray(2), 16)
  if (rbsp.length < 13) return fallback
  const p0 = rbsp[1]
  const profileSpace = (p0 >> 6) & 0x03
  const tierFlag = (p0 >> 5) & 0x01
  const profileIdc = p0 & 0x1f
  const spaceStr = ['', 'A', 'B', 'C'][profileSpace] ?? ''
  const compatRaw =
    (((rbsp[2] << 24) >>> 0) | (rbsp[3] << 16) | (rbsp[4] << 8) | rbsp[5]) >>> 0
  const compatRev = reverseBits32(compatRaw)
  const tierChar = tierFlag ? 'H' : 'L'
  const levelIdc = rbsp[12]
  const constraints: number[] = [rbsp[6], rbsp[7], rbsp[8], rbsp[9], rbsp[10], rbsp[11]]
  while (constraints.length > 1 && constraints[constraints.length - 1] === 0) {
    constraints.pop()
  }
  const constraintStr = constraints.map(b => b.toString(16).toUpperCase()).join('.')
  return `hev1.${spaceStr}${profileIdc}.${compatRev.toString(16).toUpperCase()}.${tierChar}${levelIdc}.${constraintStr}`
}
