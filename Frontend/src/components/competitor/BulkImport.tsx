"use client";

import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  CircleSlash,
  ExternalLink,
  FileSpreadsheet,
  Loader2,
  RotateCcw,
  Square,
  Upload,
} from "lucide-react";
import { clientApi } from "@/lib/client-api";
import { apiErrorMessage } from "./AddProductPanel";

// Bulk import: the Amazon links from a filled-in template are checked by the API, then each one is read and saved
// (POST /competitor/products/import-url), two at a time, with the outcome shown row by row.

type RowStatus =
  | "ready"
  | "exists"
  | "repeat"
  | "invalid"
  | "working"
  | "added"
  | "failed";

type ImportRow = {
  row: number;
  url: string;
  status: RowStatus;
  reason: string | null;
  product?: string;
};

type Phase = "reading" | "unreadable" | "preview" | "running" | "done";

const PARALLEL = 2;

const STATUS: Record<
  RowStatus,
  { label: string; className: string; icon: typeof Check | null }
> = {
  ready: { label: "To import", className: "bg-gray-100 text-gray-700", icon: null },
  working: { label: "Reading…", className: "bg-blue-50 text-blue-700", icon: Loader2 },
  added: { label: "Added", className: "bg-green-50 text-green-700", icon: Check },
  exists: { label: "Already in library", className: "bg-gray-100 text-gray-500", icon: CircleSlash },
  repeat: { label: "Repeated row", className: "bg-gray-100 text-gray-500", icon: CircleSlash },
  invalid: { label: "Not an Amazon link", className: "bg-amber-50 text-amber-800", icon: AlertTriangle },
  failed: { label: "Failed", className: "bg-red-50 text-red-700", icon: AlertTriangle },
};

function productLabel(p: Record<string, unknown>): string {
  return [p.brand, p.name].filter((v) => typeof v === "string" && v).join(" · ");
}

export function BulkImport({
  file,
  onImported,
  onChooseAnother,
}: {
  file: File;
  onImported: (product: Record<string, unknown>) => void;
  onChooseAnother: () => void;
}) {
  const [phase, setPhase] = useState<Phase>("reading");
  const [error, setError] = useState<string | null>(null);
  const [rows, setRows] = useState<ImportRow[]>([]);
  const stopped = useRef(false);
  const imported = useRef(onImported);

  useEffect(() => {
    imported.current = onImported;
  }, [onImported]);

  // Read the links out of the file.
  useEffect(() => {
    let ignore = false;
    (async () => {
      const form = new FormData();
      form.append("file", file);
      try {
        const res = await fetch("/api/backend/competitor/products/import-file", {
          method: "POST",
          body: form,
        });
        const text = await res.text();
        if (!res.ok) throw new Error(text || `Request failed with status ${res.status}`);
        const data = JSON.parse(text) as { links: ImportRow[] };
        if (ignore) return;
        setRows(data.links);
        setPhase("preview");
      } catch (err) {
        if (ignore) return;
        setError(apiErrorMessage(err, "The file couldn't be read."));
        setPhase("unreadable");
      }
    })();
    return () => {
      ignore = true;
    };
  }, [file]);

  // Leaving the panel stops the import after the rows being read now.
  useEffect(
    () => () => {
      stopped.current = true;
    },
    [],
  );

  function update(row: number, patch: Partial<ImportRow>) {
    setRows((prev) => prev.map((r) => (r.row === row ? { ...r, ...patch } : r)));
  }

  async function run(queue: ImportRow[]) {
    stopped.current = false;
    setPhase("running");
    let next = 0;
    async function worker() {
      while (!stopped.current && next < queue.length) {
        const item = queue[next++];
        update(item.row, { status: "working", reason: null });
        try {
          const result = await clientApi<{
            status: "added" | "exists";
            reason?: string;
            product?: Record<string, unknown>;
          }>("/competitor/products/import-url", {
            method: "POST",
            body: JSON.stringify({ url: item.url }),
          });
          if (result.status === "added" && result.product) {
            imported.current(result.product);
            update(item.row, { status: "added", product: productLabel(result.product) });
          } else {
            update(item.row, { status: "exists", reason: result.reason ?? null });
          }
        } catch (err) {
          update(item.row, {
            status: "failed",
            reason: apiErrorMessage(err, "The listing couldn't be read."),
          });
        }
      }
    }
    await Promise.all(Array.from({ length: PARALLEL }, worker));
    // Rows not reached after Stop go back to waiting.
    setRows((prev) => prev.map((r) => (r.status === "working" ? { ...r, status: "ready" } : r)));
    setPhase("done");
  }

  const count = (s: RowStatus) => rows.filter((r) => r.status === s).length;
  const ready = rows.filter((r) => r.status === "ready");
  const failed = rows.filter((r) => r.status === "failed");
  const toDo = rows.filter((r) => ["ready", "working", "added", "failed"].includes(r.status)).length;
  const finished = count("added") + count("failed");
  const skipped = count("exists") + count("repeat") + count("invalid");

  if (phase === "reading") {
    return (
      <div className="flex items-center gap-2 py-6 text-sm text-gray-600">
        <Loader2 className="size-4 animate-spin" />
        Reading the links in {file.name}…
      </div>
    );
  }

  if (phase === "unreadable") {
    return (
      <div className="space-y-3">
        <p className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-sm text-red-700">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <span>
            <span className="font-semibold">{file.name}:</span> {error}
          </span>
        </p>
        <button
          type="button"
          onClick={onChooseAnother}
          className="flex items-center gap-1.5 rounded-lg border border-line px-3 py-2 text-sm font-semibold text-ink hover:bg-gray-50"
        >
          <Upload className="size-4" />
          Choose another file
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <FileSpreadsheet className="size-5 shrink-0 text-brand" />
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold text-ink">{file.name}</p>
            <p className="text-xs text-gray-500">
              {rows.length} link{rows.length === 1 ? "" : "s"} · {toDo} to import
              {skipped > 0 && ` · ${skipped} skipped`}
              {phase !== "preview" &&
                ` · ${count("added")} added${failed.length ? ` · ${failed.length} failed` : ""}`}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {phase === "preview" && (
            <>
              <button
                type="button"
                onClick={onChooseAnother}
                className="rounded-lg border border-line px-3 py-2 text-sm font-semibold text-gray-700 hover:bg-gray-50"
              >
                Choose another file
              </button>
              <button
                type="button"
                disabled={ready.length === 0}
                onClick={() => run(ready)}
                className="flex items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-white hover:bg-brand/90 disabled:opacity-50"
              >
                <Upload className="size-4" />
                Import {ready.length} product{ready.length === 1 ? "" : "s"}
              </button>
            </>
          )}
          {phase === "running" && (
            <button
              type="button"
              onClick={() => {
                stopped.current = true;
              }}
              className="flex items-center gap-1.5 rounded-lg border border-line px-3 py-2 text-sm font-semibold text-gray-700 hover:bg-gray-50"
            >
              <Square className="size-3.5" />
              Stop after these
            </button>
          )}
          {phase === "done" && (
            <>
              {ready.length > 0 && (
                <button
                  type="button"
                  onClick={() => run(ready)}
                  className="rounded-lg border border-line px-3 py-2 text-sm font-semibold text-gray-700 hover:bg-gray-50"
                >
                  Continue ({ready.length} left)
                </button>
              )}
              {failed.length > 0 && (
                <button
                  type="button"
                  onClick={() => run(failed)}
                  className="flex items-center gap-1.5 rounded-lg border border-line px-3 py-2 text-sm font-semibold text-gray-700 hover:bg-gray-50"
                >
                  <RotateCcw className="size-3.5" />
                  Retry failed ({failed.length})
                </button>
              )}
              <button
                type="button"
                onClick={onChooseAnother}
                className="flex items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-white hover:bg-brand/90"
              >
                <Upload className="size-4" />
                Import another file
              </button>
            </>
          )}
        </div>
      </div>

      {phase !== "preview" && toDo > 0 && (
        <div>
          <div
            className="h-1.5 overflow-hidden rounded-full bg-gray-100"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={toDo}
            aria-valuenow={finished}
          >
            <div
              className="h-full rounded-full bg-brand transition-[width] duration-500"
              style={{ width: `${(finished / toDo) * 100}%` }}
            />
          </div>
          <p className="mt-1 text-xs text-gray-500">
            {phase === "running"
              ? `${finished} of ${toDo} done. Each listing takes 20 to 60 seconds; keep this panel open.`
              : `Finished: ${count("added")} added${failed.length ? `, ${failed.length} failed` : ""}${
                  ready.length ? `, ${ready.length} not started` : ""
                }. Check the new products and correct anything with Edit.`}
          </p>
        </div>
      )}

      {phase === "preview" && (
        <p className="text-sm text-gray-600">
          Each link is read like From Amazon link (listing details, prices, pack sizes and photos, with the photos
          read by Gemini) and saved straight to the library. It takes 20 to 60 seconds per product.
        </p>
      )}

      <div className="max-h-96 overflow-auto rounded-lg border border-line">
        <table className="w-full text-left text-sm">
          <thead className="sticky top-0 bg-gray-50 text-xs font-semibold tracking-wide text-gray-500 uppercase">
            <tr>
              <th className="w-14 px-3 py-2">Row</th>
              <th className="px-3 py-2">Amazon link</th>
              <th className="w-[38%] px-3 py-2">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {rows.map((r) => {
              const s = STATUS[r.status];
              const Icon = s.icon;
              return (
                <tr key={r.row} className="align-top">
                  <td className="px-3 py-2 text-gray-500 tabular-nums">{r.row}</td>
                  <td className="max-w-0 px-3 py-2">
                    <a
                      href={r.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      title={r.url}
                      className="flex items-center gap-1 truncate text-gray-700 hover:text-brand"
                    >
                      <span className="truncate">{r.url}</span>
                      <ExternalLink className="size-3 shrink-0" />
                    </a>
                  </td>
                  <td className="px-3 py-2">
                    <span
                      className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs font-medium ${s.className}`}
                    >
                      {Icon && (
                        <Icon className={`size-3 ${r.status === "working" ? "animate-spin" : ""}`} />
                      )}
                      {s.label}
                    </span>
                    {(r.product || r.reason) && (
                      <p className="mt-0.5 text-xs text-gray-500">{r.product ?? r.reason}</p>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
