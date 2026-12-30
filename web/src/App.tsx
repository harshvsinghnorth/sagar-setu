import { useEffect, useMemo, useRef, useState } from "react";
import { SERVER, askStream, fetchHealth, fetchQuestionBank, fetchStaticGeo, MODEL_HOST, START_HINT, type AgentEvent, type AskResult, type EarlyVerdict, type Health, type Memory, type QuestionBank as Bank, type StaticGeo, type Vessel } from "./api";
import MapView from "./components/MapView";
import QuestionBank from "./components/QuestionBank";
import Ledger from "./components/Ledger";
import VerdictCard from "./components/Verdict";
import Credits from "./components/Credits";
import BanCard from "./components/Ban";
import AgentTrace from "./components/AgentTrace";
import "./styles.css";

interface Turn {
  id: number;
  query: string;
  text: string;
  events: AgentEvent[];
  early?: EarlyVerdict; // the engine's decision, shown while the text is still being written
  result: AskResult | null;
  error: string | null;
  busy: boolean;
}

const EXAMPLES = [
  "Is it safe to go out from Kochi tomorrow morning?",
  "நாளை காலை இராமேஸ்வரத்தில் இருந்து 90 டிகிரி திசையில் 8 நாட் வேகத்தில் போகலாமா?",
  "क्या कल सुबह वेरावल से समुद्र में जाना सुरक्षित है?",
  "Where are the fish near Paradip today?",
  "How far is the Sri Lanka border from Rameswaram if I head 90 at 8 knots?",
  "What is the best route from Kochi to the fishing zone?",
];

// Ledger gap variables → the words a person would use (same labels as synthesis.GAP_LABELS).
const GAP_LABELS: Record<string, string> = {
  lightning_strikes: "lightning strike locations",
  lightning_warnings: "official lightning warnings",
  sea_warnings: "official sea warnings from INCOIS",
  cyclone: "cyclone check",
  pfz_distance_km: "fishing zones near this harbour",
  fishing_ban: "fishing-ban dates",
};
const gapLabel = (g: string) => {
  const v = g.split(":")[0];
  return GAP_LABELS[v] ?? v.replace(/_/g, " ");
};

export default function App() {
  const [geo, setGeo] = useState<StaticGeo | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [apiDown, setApiDown] = useState(false);
  const [vessel, setVessel] = useState<Vessel>(() => (localStorage.getItem("vessel") as Vessel) || "traditional");
  const [query, setQuery] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [view, setView] = useState<"chat" | "map" | "evidence">("chat"); // on a phone, one at a time
  const [memory, setMemory] = useState<Memory | null>(null); // so that "and on Sunday?" works
  const [bank, setBank] = useState<Bank | null>(null);
  const [showBank, setShowBank] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const last = useRef<HTMLDivElement>(null);

  // Poll /health: the status line must show the API coming back (and the map and question
  // bank must load then) without a page reload, and must show when the model is unreachable.
  useEffect(() => {
    let alive = true;
    let loaded = false;
    const poll = () =>
      fetchHealth()
        .then((h) => {
          if (!alive) return;
          setHealth(h);
          setApiDown(false);
          if (!loaded) {
            loaded = true;
            fetchStaticGeo().then(setGeo).catch(() => { loaded = false; });
            fetchQuestionBank().then(setBank).catch(() => setBank(null));
          }
        })
        .catch(() => { if (alive) setApiDown(true); });
    poll();
    const timer = setInterval(poll, 10_000);
    return () => { alive = false; clearInterval(timer); };
  }, []);
  useEffect(() => { localStorage.setItem("vessel", vessel); }, [vessel]);
  // To the new question, not to the end of the reply: the verdict comes first and must stay in view.
  useEffect(() => { last.current?.scrollIntoView({ behavior: "smooth", block: "start" }); }, [turns.length]);

  const latest = useMemo(() => [...turns].reverse().find((t) => t.result)?.result ?? null, [turns]);
  const cited = useMemo(() => {
    const s = new Set<string>();
    for (const p of latest?.verdict?.parameters ?? []) for (const id of p.evidence) s.add(id);
    return s;
  }, [latest]);

  const busy = turns.some((t) => t.busy);
  const down = health?.unreachable ?? [];
  const modelDown = down.includes("*") || down.includes(MODEL_HOST) || !!latest?.plan.model_unavailable;
  const dataDown = down.some((h) => h !== MODEL_HOST);

  async function submit(q: string, fresh = false) {
    const text = q.trim();
    if (!text || busy) return;
    if (apiDown) {
      const id = Date.now();
      setTurns((ts) => [...ts, { id, query: text, text: "", events: [], result: null, busy: false, error: `Cannot reach ${SERVER}. ${START_HINT}` }]);
      return;
    }
    setQuery("");
    const id = Date.now();
    setTurns((ts) => [...ts, { id, query: text, text: "", events: [], result: null, error: null, busy: true }]);
    const upd = (f: (t: Turn) => Turn) => setTurns((ts) => ts.map((t) => (t.id === id ? f(t) : t)));
    abort.current = new AbortController();
    try {
      await askStream(
        { query: text, vessel, memory: fresh ? null : memory },
        {
          onAgent: (ev) => upd((t) => ({ ...t, events: [...t.events, ev] })),
          onVerdict: (v) => upd((t) => ({ ...t, early: v })),
          onChunk: (c) => upd((t) => ({ ...t, text: t.text + c })),
          onReset: () => upd((t) => ({ ...t, text: "" })),
          onResult: (r) => { setMemory(r.memory); upd((t) => ({ ...t, result: r, text: r.answer.text })); },
          onError: (m) => upd((t) => ({ ...t, error: m })),
        },
        abort.current.signal,
      );
    } catch (e) {
      upd((t) => ({ ...t, error: e instanceof Error ? e.message : String(e) }));
    } finally {
      upd((t) => ({ ...t, busy: false }));
    }
  }

  function startAgain() {
    abort.current?.abort();
    setTurns([]);
    setMemory(null);
    setShowBank(false);
  }

  return (
    <div className={`app view-${view} ${turns.length ? "talking" : ""}`}>
      <aside className="chat">
        <header className="brand">
          <h1>Sagar Setu <span className="sub">सागर सेतु</span></h1>
          <p className="tag">Ask about the sea in your language. Every number shown has a source.</p>
          <div className="status">
            <span className={`dot ${apiDown || !health ? "bad" : modelDown || dataDown ? "warn" : "ok"}`} />
            {apiDown ? (
              <span title={START_HINT}>cannot reach {SERVER}. {START_HINT}</span>
            ) : !health ? (
              "connecting…"
            ) : health.waking_up ? (
              "waking up: getting the latest warnings and fishing zones. You can ask already."
            ) : modelDown ? (
              <span title="Answers are planned and written without the language model. Every number is still checked against the ledger.">
                deterministic mode — model unreachable
              </span>
            ) : (
              <>model: {health.llm}</>
            )}
            {health && !apiDown && dataDown && <span className="muted"> · live data unreachable, using stored copy</span>}
            {bank && (
              <button className={`bank-open ${showBank ? "on" : ""}`} onClick={() => setShowBank((s) => !s)}>
                Question bank ({bank.questions.length})
              </button>
            )}
            <label className="vessel">
              boat
              <select value={vessel} onChange={(e) => { setVessel(e.target.value as Vessel); setMemory((m) => m && { ...m, vessel: null }); }}>
                <option value="traditional">traditional (&lt;12 m)</option>
                <option value="motorised">motorised (12–20 m)</option>
                <option value="mechanised">mechanised (&gt;20 m)</option>
              </select>
            </label>
          </div>
        </header>

        <div className="turns">
          {showBank && bank && (
            <QuestionBank
              bank={bank}
              disabled={busy}
              onClose={() => setShowBank(false)}
              onAsk={(q) => { setShowBank(false); submit(q, true); }}
            />
          )}
          {!showBank && turns.length === 0 && (
            <div className="examples">
              <p className="muted">Try:</p>
              {EXAMPLES.map((e) => (
                <button key={e} className="example" onClick={() => submit(e)}>{e}</button>
              ))}
            </div>
          )}
          {!showBank && turns.map((t, i) => {
            const decided = t.result ?? t.early;
            return (
            <div key={t.id} className="turn" ref={i === turns.length - 1 ? last : undefined}>
              <div className="q">{t.query}</div>
              {!!t.result?.plan.carried.length && (
                <div className="carried muted">from your earlier question: {t.result.plan.carried.join(" · ")}</div>
              )}
              <AgentTrace events={t.events} busy={t.busy && !t.result} />
              {decided?.verdict && <VerdictCard v={decided.verdict} window={decided.window} />}
              {decided?.ban && <BanCard ban={decided.ban} lang={t.result?.answer.language} />}
              {t.result?.limited && (
                <div className="banner degraded">
                  <b>Many questions were asked lately,</b> so this answer was written without the language model. The verdict and every number are the same.
                </div>
              )}
              {t.result?.plan.model_unavailable && !t.result.limited && (
                <div className="banner degraded">
                  <b>Language model unreachable.</b> This answer was planned and written without it, from fixed templates. The verdict comes from the safety engine as always, and every number is checked against the ledger.
                </div>
              )}
              {decided?.degradation.length ? (
                <div className="banner degraded">
                  <b>Some data is not current:</b> {decided.degradation.join("; ")}
                </div>
              ) : null}
              <div className={`a ${t.result ? "final" : "streaming"}`} lang={t.result?.answer.language}>
                {t.text || (t.busy ? "…" : "")}
              </div>
              {t.result && (
                <div className="meta muted">
                  {t.result.plan.language.toUpperCase()} · {t.result.plan.intent} · plan {t.result.plan.source === "fast_path" ? "deterministic" : "model"} ·
                  answer {t.result.answer.source.startsWith("template") ? "template" : "model"} · {t.result.answer.verified ? "all numbers verified against the ledger" : "unverified"}
                  {t.result.gaps.length > 0 && <> · not checked: {[...new Set(t.result.gaps.map(gapLabel))].join(", ")}</>}
                </div>
              )}
              {t.result?.analytics && (
                <div className="analytics">
                  chlorophyll-a {t.result.analytics.latest} {t.result.analytics.unit} · baseline {t.result.analytics.baseline_mean} (sd {t.result.analytics.baseline_sd}) · z = {t.result.analytics.z_score} · {t.result.analytics.trend}
                  <div className="muted">{t.result.analytics.interpretation}</div>
                </div>
              )}
              {t.error && <div className="banner error">{t.error}</div>}
            </div>
            );
          })}
        </div>

        {turns.length > 0 && !showBank && (
          <div className="convo muted">
            <span>{memory ? "You can go on from here: “and in the evening?”, “what about Veraval?”, “why?”" : ""}</span>
            <button type="button" onClick={startAgain}>New conversation</button>
          </div>
        )}
        <form className="ask" onSubmit={(e) => { e.preventDefault(); submit(query); }}>
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Is it safe off Kochi tomorrow morning? · நாளை கடலுக்கு போகலாமா? · कल समुद्र में जाना सुरक्षित है?" disabled={busy} autoFocus={window.matchMedia("(min-width: 901px)").matches} />
          <button type="submit" disabled={busy || !query.trim()}>{busy ? "…" : "Ask"}</button>
        </form>
      </aside>

      <main className="right">
        <MapView geo={geo} result={latest} />
        {latest ? <Ledger result={latest} highlight={cited} /> : (
          <section className="ledger empty">
            <h3>Evidence ledger</h3>
            <p className="muted">Ask a question. Every value used in the answer will be listed here with its source, the time it is valid for, how far the nearest data point is, and how fresh it is.</p>
            {health?.snapshot_created_at && <p className="muted">Offline fallback snapshot: {new Date(health.snapshot_created_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })} IST</p>}
          </section>
        )}
        <Credits />
      </main>
      <nav className="tabs">
        {([["chat", "Answer"], ["map", "Map"], ["evidence", "Evidence"]] as const).map(([v, name]) => (
          <button key={v} type="button" className={view === v ? "on" : ""} onClick={() => setView(v)}>{name}</button>
        ))}
      </nav>
    </div>
  );
}
