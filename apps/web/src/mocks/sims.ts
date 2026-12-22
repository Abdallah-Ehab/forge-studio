// Simplified physics for the demo recordings. Currents obey Kirchhoff's law at every part and net.
import { encodeFrames } from '@/lib/frames'
import type { SimFrameBatch } from '@/types/forge'

function pack(runId: string, kind: SimFrameBatch['kind'], dt: number, rows: Record<string, number>[], per = 60): SimFrameBatch[] {
  const channels = Object.keys(rows[0]!)
  const out: SimFrameBatch[] = []
  for (let i = 0; i < rows.length; i += per) {
    const part = rows.slice(i, i + per)
    const a = new Float32Array(part.length * channels.length)
    part.forEach((r, j) => channels.forEach((c, k) => { a[j * channels.length + k] = r[c]! }))
    out.push({ run_id: runId, kind, t0: i * dt, dt, channels, frames: encodeFrames(a) })
  }
  return out
}

export interface SpiceResult { batches: SimFrameBatch[]; minRail: number; peakMotor: number; rows: Record<string, number>[] }

/** 200 ms: both motors start, pan reverses at 90 ms, tilt stops at 150 ms. `cap` is the bulk capacitor in farads. */
export function simulateCircuit(runId: string, cap: number): SpiceResult {
  const N = 480
  const T = 0.2
  const sub = 40
  const h = T / N / sub
  const motor = { R: 7, L: 2.5e-3, k: 0.0075, J: 1.2e-8, b: 2e-7 }
  const m = [{ i: 0, w: 0 }, { i: 0, w: 0 }]
  let vbus = 5
  const Rs = 0.3
  const rows: Record<string, number>[] = []
  let minRail = 5
  let peak = 0
  for (let n = 0; n < N; n++) {
    let d1 = 0, d2 = 0, ic = 0
    for (let s = 0; s < sub; s++) {
      const t = (n * sub + s) * h
      d1 = t < 0.01 ? 0 : t < 0.09 ? 1 : -1
      d2 = t < 0.03 ? 0 : t < 0.15 ? 1 : 0
      ;[d1, d2].forEach((d, k) => {
        const x = m[k]!
        x.i += (h / motor.L) * (d * (vbus - 0.25) - motor.R * x.i - motor.k * x.w)
        x.w += (h / motor.J) * (motor.k * x.i - motor.b * x.w - (k ? 1.4e-3 : 0.6e-3) * Math.tanh(x.w / 5))
      })
      const load = 0.085 + 0.004 + d1 * m[0]!.i + d2 * m[1]!.i
      if (cap > 0) {
        ic = (5 - vbus) / Rs - load
        vbus += (h / cap) * ic
      } else vbus = 5 - Rs * load
    }
    minRail = Math.min(minRail, vbus)
    const [i1, i2] = [m[0]!.i, m[1]!.i]
    peak = Math.max(peak, Math.abs(i1), Math.abs(i2))
    const on = Math.floor((n * T) / N / 0.05) % 2 === 0
    const iled = on ? (3.3 - 2) / 330 : 0
    const inp = (d: number, want: number) => (d === want ? 3.3 : 0)
    const a1 = inp(d1, 1), a2 = inp(d1, -1), b1 = inp(d2, 1), b2 = inp(d2, -1)
    const iin = (v: number) => v / 100e3
    const vm = d1 * i1 + d2 * i2 + 0.002
    const imcu = 0.085 + iled + iin(a1) + iin(a2) + iin(b1) + iin(b2)
    const out = (d: number, side: 1 | -1) => (d === 0 ? 0 : d === side ? vbus - 0.12 : 0.12)
    const usb = vm + imcu + (cap > 0 ? ic : 0)
    rows.push({
      'V(+5V)': vbus, 'V(GND)': 0, 'V(PAN_FWD)': a1, 'V(PAN_REV)': a2, 'V(TILT_FWD)': b1, 'V(TILT_REV)': b2,
      'V(PAN_A)': out(d1, 1), 'V(PAN_B)': out(d1, -1), 'V(TILT_A)': out(d2, 1), 'V(TILT_B)': out(d2, -1),
      'V(STATUS)': on ? 3.3 : 0, 'V(LED_A)': on ? 2 : 0,
      'I(J1)': -usb, 'I(U1)': imcu, 'I(U2)': vm, 'I(M1)': i1, 'I(M2)': i2, 'I(R1)': iled, 'I(D1)': iled,
      ...(cap > 0 ? { 'I(C1)': ic } : {}),
      'I(U1.5V)': imcu, 'I(U1.GND)': -0.085, 'I(U1.IO25)': -iin(a1), 'I(U1.IO26)': -iin(a2),
      'I(U1.IO32)': -iin(b1), 'I(U1.IO33)': -iin(b2), 'I(U1.IO2)': -iled,
      'I(U2.VM)': vm, 'I(U2.GND)': -vm - iin(a1) - iin(a2) - iin(b1) - iin(b2),
      'I(U2.AIN1)': iin(a1), 'I(U2.AIN2)': iin(a2), 'I(U2.BIN1)': iin(b1), 'I(U2.BIN2)': iin(b2),
      'I(U2.AOUT1)': -i1, 'I(U2.AOUT2)': i1, 'I(U2.BOUT1)': -i2, 'I(U2.BOUT2)': i2,
    })
  }
  return { batches: pack(runId, 'spice_tran', T / N, rows), minRail, peakMotor: peak, rows }
}

export interface MotionResult { batches: SimFrameBatch[]; stallAt: number | null; peakReq: number; avail: number; maxTilt: number; rows: Record<string, number>[] }

/** 6 s: pan sweeps ±90° while tilt goes to +45°, then -45°, then level. */
export function simulateMotion(runId: string, ratio: number): MotionResult {
  const dt = 1 / 60
  const N = 361
  const eff = ratio > 1 ? 0.9 : 1
  const stall = 0.105 * ratio * eff
  const free = 14 / ratio
  const J = 1.3e-3
  const D = Math.PI / 180
  const smooth = (t: number, a: number, b: number) => { const x = Math.min(1, Math.max(0, (t - a) / (b - a))); return x * x * x * (x * (6 * x - 15) + 10) }
  const pan = (t: number) => 90 * D * (smooth(t, 0.3, 1.8) - 2 * smooth(t, 2.2, 4.6) + smooth(t, 4.8, 5.9))
  const tilt = (t: number) => 45 * D * (smooth(t, 0.6, 1.35) - 2 * smooth(t, 2.4, 3.9) + smooth(t, 4.8, 5.7))
  const diff = (f: (t: number) => number, t: number) => (f(t + 1e-3) - f(t - 1e-3)) / 2e-3
  const acc = (f: (t: number) => number, t: number) => (f(t + 1e-3) - 2 * f(t) + f(t - 1e-3)) / 1e-6
  const gravity = (q: number) => 0.46 * 9.81 * 0.0242 * Math.cos(q - 0.5)
  let q = 0, w = 0, stallAt: number | null = null, peakReq = 0, maxTilt = 0
  const rows: Record<string, number>[] = []
  for (let n = 0; n < N; n++) {
    const t = n * dt
    const cmd = tilt(t)
    const req = J * acc(tilt, t) + gravity(cmd) + 0.004 * Math.sign(diff(tilt, t))
    const avail = Math.max(0, stall * (1 - Math.min(1, Math.abs(w) / free)))
    let tau = 0
    for (let s = 0; s < 50; s++) {
      const lim = Math.max(0, stall * (1 - Math.min(1, Math.abs(w) / free)))
      tau = Math.max(-lim, Math.min(lim, 14 * (cmd - q) + 0.35 * (diff(tilt, t) - w) + gravity(q)))
      w += ((tau - gravity(q) - 0.002 * w) / J) * (dt / 50)
      q += w * (dt / 50)
      if (q < -50 * D) { q = -50 * D; w = 0 }
    }
    peakReq = Math.max(peakReq, Math.abs(req))
    maxTilt = Math.max(maxTilt, q)
    if (stallAt === null && Math.abs(req) > stall) stallAt = t
    const pReq = 1.6e-3 * acc(pan, t) + 0.006 * Math.sign(diff(pan, t))
    rows.push({
      'q(pan)': pan(t), 'q(tilt)': q, ...(ratio > 1 ? { 'q(tilt_pinion)': -q * ratio } : {}),
      'qd(pan)': diff(pan, t), 'qd(tilt)': w,
      'tau(pan_motor)': pReq, 'tau(tilt_motor)': tau,
      'tau_req(pan_motor)': pReq, 'tau_req(tilt_motor)': req,
      'tau_avail(pan_motor)': Math.max(0, 0.105 * (1 - Math.abs(diff(pan, t)) / 14)), 'tau_avail(tilt_motor)': avail,
    })
  }
  return { batches: pack(runId, 'mujoco', dt, rows), stallAt, peakReq, avail: stall, maxTilt, rows }
}
