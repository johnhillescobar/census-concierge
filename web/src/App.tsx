import { FormEvent, useEffect, useRef, useState } from "react";
import { askInThread, AskError, loadLatestTurn, type AskResponse, type ResultPlan, type Turn } from "./ask";
import { ResultChart } from "./ResultChart";
import { PlanStrip } from "./PlanStrip";
import { csvFilename, downloadCsv, rowsToCsv } from "./csv";
import {
  censusFetchFailed,
  censusUrls,
  censusYearsIncomplete,
  formatCensusNumber,
  normalizeActiveDataset,
  type DatasetRow,
  type PaneState,
} from "./display";

type AppProps = {
  askFn?: (question: string, plan?: ResultPlan) => Promise<AskResponse>;
  loadFn?: () => Promise<Turn | null>;
};

const TABLE_HEADERS = [
  "GEOID",
  "Name",
  "Dataset",
  "Year",
  "Period",
  "Table",
  "Variable",
  "Estimate",
  "MOE",
] as const;

function EstimatesTable({ rows }: { rows: DatasetRow[] }) {
  return (
    <>
      <h2>Estimates</h2>
      <div className="table-scroll" tabIndex={0} aria-label="Estimates">
        <table className="geo-table">
          <thead>
            <tr>
              {TABLE_HEADERS.map((header) => (
                <th key={header} scope="col">
                  {header}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={TABLE_HEADERS.length}>No estimates returned.</td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={`${row.year}:${row.period}:${row.geoid}:${row.name}:${row.variable}`}>
                  <td>{row.geoid || "—"}</td>
                  <td>{row.name || "—"}</td>
                  <td>{row.dataset || "—"}</td>
                  <td>{row.year || "—"}</td>
                  <td>{row.period || "—"}</td>
                  <td>{row.tableId || "—"}</td>
                  <td>{row.variable || "—"}</td>
                  <td>{formatCensusNumber(row.estimate)}</td>
                  <td>{formatCensusNumber(row.moe)}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}

type UrlRowProps = { urls: string[]; noun: string; copied: string; onCopy: (text: string) => void };

function UrlRow({ urls, noun, copied, onCopy }: UrlRowProps) {
  const text = urls.join("\n");
  return (
    <div className="url-row">
      <div className="census-urls">
        {urls.map((item) => (
          <pre key={item} className="census-url">
            {item}
          </pre>
        ))}
      </div>
      <button type="button" onClick={() => onCopy(text)}>
        {copied === text ? "Copied" : `Copy ${noun}${urls.length > 1 ? "s" : ""}`}
      </button>
    </div>
  );
}

function ActiveDataset({
  result,
  copied,
  onCopyUrl,
}: {
  result: AskResponse;
  copied: string;
  onCopyUrl: (text: string) => void;
}) {
  const dataset = normalizeActiveDataset(result);
  const urls = censusUrls(result);
  const refused = censusUrls(result, true);
  const failed = censusFetchFailed(result);
  const incomplete = censusYearsIncomplete(result);
  const geoids = [...new Set(dataset.map((row) => row.geoid).filter(Boolean))];
  const geoidLabel =
    result.geoid || (geoids.length > 1 ? `${geoids.length} areas` : geoids[0] || "—");
  const datasetLabel = dataset.find((row) => row.dataset)?.dataset;
  const vintage = dataset.find((row) => row.year)?.year ?? "";
  const csvFile = csvFilename(result.table_id || "", datasetLabel || "", vintage);

  return (
    <>
      {failed ? (
        <p className="notice" role="status">Census fetch failed. The URL and table metadata are still shown.</p>
      ) : null}
      {incomplete ? (
        <p className="notice" role="status">
          Some requested years were not fetched. Every attempted URL is still shown.
        </p>
      ) : null}
      <dl className="meta">
        <dt>Table</dt>
        <dd>{result.table_id || "—"}</dd>
        <dt>Universe</dt>
        <dd>{result.universe || "—"}</dd>
        <dt>GEOID</dt>
        <dd>{geoidLabel}</dd>
        {datasetLabel ? (
          <>
            <dt>Dataset</dt>
            <dd>{datasetLabel}</dd>
          </>
        ) : null}
      </dl>
      <ResultChart spec={result.chart} rows={dataset} unavailable={result.chart_unavailable} />
      <EstimatesTable rows={dataset} />
      {dataset.length > 0 ? (
        <button type="button" title={csvFile} onClick={() => downloadCsv(csvFile, rowsToCsv(dataset))}>
          Download CSV
        </button>
      ) : null}
      <h2>Census API URL</h2>
      {urls.length > 0 ? <UrlRow urls={urls} noun="URL" copied={copied} onCopy={onCopyUrl} /> : null}
      {urls.length || refused.length ? null : <p className="notice" role="status">No Census URL was built.</p>}
      {refused.length > 0 ? (
        <>
          <p className="notice">Not sent: over the Census 50-variable limit.</p>
          <UrlRow urls={refused} noun="unsent URL" copied={copied} onCopy={onCopyUrl} />
        </>
      ) : null}
      {result.warnings.length > 0 ? (
        <>
          <h2>Warnings</h2>
          <ul className="warnings">
            {result.warnings.map((warning) => (
              <li key={warning.code}>
                {warning.code}: {warning.detail}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </>
  );
}

export function App({ askFn = askInThread, loadFn = loadLatestTurn }: AppProps) {
  const [question, setQuestion] = useState("");
  const [state, setState] = useState<PaneState>("idle");
  const [error, setError] = useState("");
  const [result, setResult] = useState<AskResponse | null>(null);
  const [activeQuestion, setActiveQuestion] = useState("");
  const [copied, setCopied] = useState("");
  const [planError, setPlanError] = useState("");
  const [planField, setPlanField] = useState("");
  const loadingRef = useRef<HTMLParagraphElement>(null);
  const errorRef = useRef<HTMLParagraphElement>(null);
  const asked = useRef(false); // a late restore must not overwrite a newer ask

  useEffect(() => {
    loadFn().then(
      (turn) => {
        if (turn && !asked.current) {
          setResult(turn.response);
          setActiveQuestion(turn.question);
          setState("result");
        }
      },
      (cause) => !asked.current && setError(cause instanceof Error ? cause.message : "restore failed"),
    );
  }, []);

  useEffect(() => {
    if (state === "loading") {
      loadingRef.current?.focus();
    }
  }, [state]);

  useEffect(() => {
    if (error) {
      errorRef.current?.focus();
    }
  }, [error]);

  async function runAsk(text: string, plan: ResultPlan | undefined, source: "question" | "plan") {
    if (!text || state === "loading") {
      return false;
    }
    const keepResult = result !== null;
    asked.current = true;
    setState("loading");
    setCopied("");
    setPlanError("");
    setPlanField("");
    if (source === "question") {
      setError("");
    }
    try {
      const response = await askFn(text, plan);
      setResult(response);
      setActiveQuestion(text);
      setError("");
      setState("result");
      return true;
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "ask failed";
      if (source === "plan") {
        setPlanError(message);
        setPlanField(cause instanceof AskError ? cause.field : "");
      } else {
        setError(message);
      }
      setState(keepResult ? "result" : "error");
      return false;
    }
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    await runAsk(question.trim(), undefined, "question");
  }

  async function onCopyUrl(urlText: string) {
    try {
      await navigator.clipboard.writeText(urlText);
      setCopied(urlText);
    } catch {
      setCopied("");
    }
  }

  return (
    <main className="workspace">
      <section className="chat" aria-labelledby="chat-heading">
        <h1 id="chat-heading">census-concierge</h1>
        <p className="lede">
          Ask a Census question. The table, URL, and related tables come back together.
        </p>
        <form className="ask-form" onSubmit={onSubmit}>
          <input
            aria-label="Question"
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            placeholder="population of Harris County, Texas"
          />
          <button type="submit" disabled={state === "loading"}>Ask</button>
        </form>
        {error ? <p ref={errorRef} tabIndex={-1} role="alert">{error}</p> : null}
        {result?.answer ? <p className="answer">{result.answer}</p> : null}
      </section>
      <section
        className="pane"
        data-state={state}
        aria-labelledby="canvas-heading"
        aria-busy={state === "loading"}
      >
        <h2 id="canvas-heading">Working dataset</h2>
        {activeQuestion ? <p>Active question: {activeQuestion}</p> : null}
        {state === "idle" ? (
          <p>Type a question to see the selected table, its URL, and alternatives.</p>
        ) : null}
        {state === "loading" ? <p ref={loadingRef} tabIndex={-1}>Looking up tables…</p> : null}
        {result ? (
          <>
            <PlanStrip
              result={result}
              busy={state === "loading"}
              error={planError}
              field={planField}
              onApply={(plan) => runAsk(activeQuestion, plan, "plan")}
              onClearError={() => {
                setPlanError("");
                setPlanField("");
              }}
            />
            <ActiveDataset result={result} copied={copied} onCopyUrl={onCopyUrl} />
          </>
        ) : null}
      </section>
    </main>
  );
}
