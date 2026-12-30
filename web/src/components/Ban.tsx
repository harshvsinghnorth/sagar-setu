import type { Ban } from "../api";

// Beside the verdict, in its own colour: GO speaks about the sea, this is the law. The sentences
// are fixed ones from the server, never written by the model.
export default function BanCard({ ban, lang }: { ban: Ban; lang?: string }) {
  const [head, ...rest] = ban.lines;
  return (
    <section className={`ban ${ban.status}`} lang={lang}>
      <div className="ban-title">⚖ {ban.title}</div>
      <p className="ban-head">{head}</p>
      <ul>{rest.map((l, i) => <li key={i}>{l}</li>)}</ul>
      {ban.source_url && (
        <a href={ban.source_url} target="_blank" rel="noreferrer" lang="en">Government order for 2026 (PDF)</a>
      )}
    </section>
  );
}
