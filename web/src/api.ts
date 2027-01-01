import type {} from "geojson";
// Types mirror src/marine/api.py. The verdict and the ledger come from the engine and the
// tools; the answer text comes from the model. The interface keeps them visibly separate.

export type Vessel = "traditional" | "motorised" | "mechanised";
export type Provenance = "live" | "cache" | "stale_cache" | "snapshot";

export interface Observation {
  id: string;
  variable: string;
  value: number;
  unit: string;
  source: string;
  valid_time: string;
  fetched_at: string;
  distance_km: number;
  confidence: number;
  note: string | null;
  provenance: Provenance;
  latency_ms: number | null;
}

export interface Missing {
  variable: string;
  reason: string;
  sources_tried: string[];
}

export interface ParameterVerdict {
  parameter: string;
  status: "evaluated" | "proxy" | "missing";
  level: 0 | 1 | 2 | null;
  value: number | null;
  unit: string | null;
  caution_at: number | null;
  no_go_at: number | null;
  reason: string;
  evidence: string[];
}

export interface Verdict {
  level: 0 | 1 | 2;
  label: "GO" | "CAUTION" | "DO NOT SAIL";
  status: "verdict" | "insufficient_data";
  vessel_class: Vessel;
  parameters: ParameterVerdict[];
  places: { where: string; label: Verdict["label"]; level: 0 | 1 | 2; status: Verdict["status"] }[];
  reasons: string[];
  data_gaps: string[];
  calibration: string;
  computed_ms: number;
}

/** Fishing banned by law on that day, or soon. The law, not the safety check. */
export interface Ban { status: "in_force" | "soon"; title: string; lines: string[]; source_url: string | null }

export interface AgentEvent {
  node: string;
  status: "done" | "failed" | "started";
  ms: number;
  detail: string;
}

/** What the conversation is about. Made by the server and sent back with the next question; the
 * page only ever forgets the boat, when another one is chosen from the list. */
export interface Memory { vessel: Vessel | null; [k: string]: unknown }

export interface AskResult {
  query: string;
  plan: {
    source: "fast_path" | "llm";
    intent: string;
    language: string;
    english_query: string;
    location: { name: string; lat: number; lon: number; sector_id?: string | null } | null;
    day: string;
    part: string;
    vessel: Vessel | null;
    heading_deg: number | null;
    speed_kt: number | null;
    model_unavailable?: boolean;
    carried: string[]; // what this question left out and was taken from the one before
  };
  answer: { text: string; language: string; source: string; verified: boolean; unsupported: string[] };
  verdict: Verdict | null;
  window: string | null;
  ban: Ban | null;
  degradation: string[];
  gaps: string[];
  ledger: { observations: Observation[]; missing: Missing[]; sources: Record<string, Provenance>; degraded: boolean };
  events: AgentEvent[];
  memory: Memory;
  limited?: boolean; // many questions lately: answered without the model
  analytics?: { latest: number; unit: string; baseline_mean: number; baseline_sd: number; z_score: number; trend: string; interpretation: string };
  map: {
    location?: { lat: number; lon: number; name: string };
    offshore?: { lat: number; lon: number; where: string; label: Verdict["label"] };
    pfz?: GeoJSON.FeatureCollection;
    pfz_bearings?: { rank: number; to: [number, number]; distance_km: number; bearing_deg: number; compass: string; state: string; destination: boolean }[];
    nearest_imbl?: { name: string; other_state: string; distance_km: number; bearing_deg: number; compass: string; closest: [number, number]; zone: string };
    track?: { points: [number, number][]; crossing: [number, number] | null; boundary: string | null; minutes: number | null; within_horizon: boolean };
    route?: {
      found: boolean;
      reason: string | null;
      destination: string;
      dest: [number, number];
      points: [number, number][];
      distance_km: number;
      eta_min: number;
      min_imbl_km: number | null;
      direct_crosses_border: boolean;
      sea_state_source: string;
      dest_rank: number | null; // which PFZ in `pfz` the route goes to (1-based)
    };
    conditions?: Record<string, { value: number; unit: string; valid_time: string; provenance: Provenance }>;
  };
}

/** The engine's part of the result. It arrives before the text is written. */
export type EarlyVerdict = Pick<AskResult, "verdict" | "window" | "ban" | "degradation" | "gaps">;

export interface StaticGeo {
  eez: GeoJSON.Feature;
  imbl: GeoJSON.FeatureCollection;
  harbours: GeoJSON.FeatureCollection;
}

/** Online, the page and the answers come from one address; while developing, from two. */
export const API: string = import.meta.env.VITE_API_URL ?? (import.meta.env.PROD ? "" : "http://localhost:8000");
export const SERVER = API ? `the Sagar Setu server at ${API}` : "the Sagar Setu server";

export interface AskHandlers {
  onAgent: (ev: AgentEvent) => void;
  onVerdict: (v: EarlyVerdict) => void;
  onChunk: (text: string) => void;
  onReset: () => void;
  onResult: (r: AskResult) => void;
  onError: (msg: string) => void;
}

export const START_HINT = API
  ? "Start it with: uv run uvicorn marine.api:app --port 8000"
  : "It sleeps when nobody uses it and needs a minute or two to wake up. This page tries again by itself.";
const ASK_TIMEOUT_MS = 60_000;

/** POST /ask and parse the SSE stream by hand (EventSource is GET-only). Every way this can
 * fail ends in exactly one plain-language onError — never a bare "Failed to fetch", never a
 * turn that silently stops. */
export async function askStream(
  body: { query: string; memory?: Memory | null; vessel?: Vessel; lat?: number; lon?: number; heading_deg?: number; speed_kt?: number },
  h: AskHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(), ASK_TIMEOUT_MS);
  signal?.addEventListener("abort", () => timeout.abort());
  let gotResult = false;
  let gotError = false;
  const onResult = (r: AskResult) => { gotResult = true; h.onResult(r); };
  const onError = (m: string) => { gotError = true; h.onError(m); };
  try {
    let res: Response;
    try {
      res = await fetch(`${API}/ask`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ ...body, can_fetch: true }),
        signal: timeout.signal,
      });
    } catch {
      onError(timeout.signal.aborted && !signal?.aborted
        ? `No answer after ${ASK_TIMEOUT_MS / 1000} s — the server may be overloaded. Try again.`
        : `Cannot reach ${SERVER}. ${START_HINT}`);
      return;
    }
    if (!res.ok || !res.body) {
      onError(`The server returned an error (HTTP ${res.status}). Try again; if it repeats, check the API terminal.`);
      return;
    }
    await readStream(res.body, { ...h, onResult, onError });
  } catch {
    onError(timeout.signal.aborted && !signal?.aborted
      ? `The answer took longer than ${ASK_TIMEOUT_MS / 1000} s and was stopped. Try again.`
      : "The connection to the server dropped while answering. Try again.");
  } finally {
    clearTimeout(timer);
  }
  if (!gotResult && !gotError && !signal?.aborted) {
    h.onError("The answer was cut off before it finished — the server stopped responding. Try again.");
  }
}

// The weather service counts requests by internet address, and the server shares its address with
// strangers. When it is refused, this page fetches the forecast and hands it over. Only from here:
const MAY_FETCH = ["https://api.open-meteo.com/", "https://marine-api.open-meteo.com/"];
const KEEP_MS = 25 * 60_000;
const forecasts = new Map<string, { at: number; payload: unknown }>();

async function fetchForServer({ token, n, url }: { token: string; n: number; url: string }): Promise<void> {
  let answer: object = { refused: true };
  try {
    let kept = forecasts.get(url);
    if (!kept || Date.now() - kept.at > KEEP_MS) {
      if (!MAY_FETCH.some((start) => url.startsWith(start))) throw new Error("not a weather address");
      const r = await fetch(url, { signal: AbortSignal.timeout(6000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      kept = { at: Date.now(), payload: await r.json() };
      forecasts.set(url, kept);
      if (forecasts.size > 30) forecasts.delete(forecasts.keys().next().value!);
    }
    answer = { payload: kept.payload, age_s: (Date.now() - kept.at) / 1000 };
  } catch { /* refused here as well: say so, and the server uses its saved copy */ }
  try {
    const plain = new Blob([JSON.stringify(answer)]);
    const body = "CompressionStream" in window
      ? await new Response(plain.stream().pipeThrough(new CompressionStream("gzip"))).blob()
      : plain;
    await fetch(`${API}/relay/${token}/${n}`, { method: "POST", body });
  } catch { /* the server stops waiting by itself */ }
}

async function readStream(stream: ReadableStream<Uint8Array>, h: AskHandlers): Promise<void> {
  const reader = stream.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      let event = "message";
      let data = "";
      for (const line of frame.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data) continue;
      const payload = JSON.parse(data);
      if (event === "agent") h.onAgent(payload);
      else if (event === "verdict") h.onVerdict(payload);
      else if (event === "chunk") h.onChunk(payload.text);
      else if (event === "reset") h.onReset();
      else if (event === "result") h.onResult(payload);
      else if (event === "fetch") void fetchForServer(payload);
      else if (event === "error") h.onError(payload.message);
    }
  }
}

export async function fetchStaticGeo(): Promise<StaticGeo> {
  const r = await fetch(`${API}/geo/static`);
  return r.json();
}

export interface Health {
  waking_up?: boolean; // just started: a first question waits until the warnings are in
  ok: boolean;
  llm: string;
  snapshot_created_at: string | null;
  unreachable?: string[]; // hosts that failed to connect in the last minute
}

export async function fetchHealth(): Promise<Health> {
  const r = await fetch(`${API}/health`);
  if (!r.ok) throw new Error(`API ${r.status}`);
  return r.json();
}

/** The language-model host, as /health names it in `unreachable`. */
export const MODEL_HOST = "generativelanguage.googleapis.com";

export interface BankQuestion {
  id: string;
  category: string;
  lang: string;
  style: string;
  q: string;
  en?: string;
  note?: string;
  last_run?: { understood: boolean; behaved: boolean } | null;
}

export interface QuestionBank {
  title: string;
  categories: Record<string, string>;
  questions: BankQuestion[];
  summary?: { understood: string; behaved: string; run_at: string } | null;
}

export async function fetchQuestionBank(): Promise<QuestionBank> {
  const r = await fetch(`${API}/question-bank`);
  if (!r.ok) throw new Error(`API ${r.status}`);
  return r.json();
}
