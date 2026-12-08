"use client";

import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
  type ReactNode,
} from "react";
import {
  AlertTriangle,
  Camera,
  Check,
  Download,
  ImagePlus,
  Link2,
  Loader2,
  PenLine,
  Plus,
  Sparkles,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { Card } from "@/components/ui/Card";
import { clientApi } from "@/lib/client-api";
import { BulkImport } from "./BulkImport";

// Add a product three ways: from an Amazon link (the listing's price, pack sizes and photos, with the photos read by
// Gemini), from photos of the pack (read by Gemini), or by hand. The first two fill a draft the user checks before saving.

export const FORMATS = [
  "LV",
  "Coil",
  "Card",
  "Aerosol",
  "Mat",
  "Cream",
  "Lotion",
  "Roll-on",
  "Spray",
  "Patch / Band",
  "Gel",
  "Bait",
  "Powder",
  "Incense",
  "Machine",
  "Other",
] as const;

const MAX_PHOTOS = 8;

type Mode = "amazon" | "photos" | "manual";
type Active = { name: string; strength: string | null };
type DraftVariant = {
  pack_size: string;
  price: number | null;
  product_link: string | null;
};

/** What POST /competitor/products/extract-url and /extract-images return. */
export type ProductDraft = {
  source: Mode;
  brand: string | null;
  sub_brand: string | null;
  parent_company: string | null;
  name: string | null;
  format: string | null;
  actives: Active[];
  other_ingredients: string[];
  claims: string[];
  claim_footnotes: string[];
  listing_claims: string[];
  target_pests: string[];
  pack_size: string | null;
  net_quantity: string | null;
  price: number | null;
  mrp: number | null;
  manufacturer: string | null;
  marketed_by: string | null;
  registration_no: string | null;
  warnings: string[];
  directions: string | null;
  notes: string[];
  read_by: { model: string | null; images_read: number } | null;
  product_link: string | null;
  asin: string | null;
  listing_title?: string | null;
  image_url: string | null;
  images: string[];
  variants: DraftVariant[] | null;
  duplicate?: { id: string; brand: string; name: string } | null;
};

const emptyDraft: ProductDraft = {
  source: "manual",
  brand: null,
  sub_brand: null,
  parent_company: null,
  name: null,
  format: "LV",
  actives: [],
  other_ingredients: [],
  claims: [],
  claim_footnotes: [],
  listing_claims: [],
  target_pests: [],
  pack_size: null,
  net_quantity: null,
  price: null,
  mrp: null,
  manufacturer: null,
  marketed_by: null,
  registration_no: null,
  warnings: [],
  directions: null,
  notes: [],
  read_by: null,
  product_link: null,
  asin: null,
  image_url: null,
  images: [],
  variants: null,
};

const inputClass =
  "w-full rounded-lg border border-line bg-white px-3 py-2 text-[0.9375rem] text-ink outline-none placeholder:text-gray-400 focus:border-brand";
const labelClass =
  "mb-1 block text-xs font-semibold tracking-wide text-gray-500 uppercase";

/** The API's message from a failed call ({"detail": ...} from FastAPI, {"error": ...} from the proxy). */
export function apiErrorMessage(err: unknown, fallback: string): string {
  const raw = err instanceof Error ? err.message : "";
  try {
    const parsed = JSON.parse(raw) as { detail?: unknown; error?: unknown };
    const detail = parsed.detail ?? parsed.error;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail))
      return (
        detail
          .map((d) => (d as { msg?: string }).msg ?? "")
          .filter(Boolean)
          .join("; ") || fallback
      );
  } catch {
    // plain text
  }
  return raw || fallback;
}

const lines = (text: string) =>
  text
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
const list = (text: string) =>
  text
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter(Boolean);
const toNumber = (text: string) =>
  text.trim() === "" || Number.isNaN(Number(text)) ? null : Number(text);

// ── Reading steps (one request; the steps show roughly where it is) ──────────

const AMAZON_STEPS = [
  { after: 0, text: "Opening the Amazon listing" },
  { after: 6, text: "Downloading the product photos" },
  {
    after: 9,
    text: "Gemini is reading the pack: actives, claims, registration",
  },
  { after: 22, text: "Checking the price of each pack size" },
  { after: 40, text: "Almost there" },
];
const PHOTO_STEPS = [
  { after: 0, text: "Uploading the photos" },
  { after: 3, text: "Gemini is reading the pack: brand, actives, claims" },
  { after: 25, text: "Almost there" },
];

function ReadingProgress({ steps }: { steps: typeof AMAZON_STEPS }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  const current = steps.filter((s) => seconds >= s.after).length - 1;
  return (
    <ol className="mt-4 space-y-1.5" aria-live="polite">
      {steps.map((step, i) => (
        <li
          key={step.text}
          className={`flex items-center gap-2 text-sm ${i > current ? "text-gray-400" : "text-ink"}`}
        >
          {i < current ? (
            <Check className="size-4 text-brand" />
          ) : i === current ? (
            <Loader2 className="size-4 animate-spin text-brand" />
          ) : (
            <span className="size-4 rounded-full border border-line" />
          )}
          {step.text}
        </li>
      ))}
      <li className="pt-1 text-xs text-gray-400 tabular-nums">
        {seconds}s · usually 20 to 45 seconds
      </li>
    </ol>
  );
}

// ── Sources ──────────────────────────────────────────────────────────────────

function AmazonSource({ onDraft }: { onDraft: (d: ProductDraft) => void }) {
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function read() {
    setBusy(true);
    setError(null);
    try {
      const draft = await clientApi<ProductDraft>(
        "/competitor/products/extract-url",
        {
          method: "POST",
          body: JSON.stringify({ url: url.trim() }),
        },
      );
      onDraft(draft);
    } catch (err) {
      setError(apiErrorMessage(err, "The listing couldn't be read."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <p className="text-sm text-gray-600">
        Paste the product&apos;s Amazon link. Entopedia takes the price, M.R.P.,
        pack sizes and photos from the listing, and Gemini reads the pack photos
        for the actives, claims and registration number.
      </p>
      <form
        className="mt-3 flex flex-col gap-2 sm:flex-row"
        onSubmit={(e) => {
          e.preventDefault();
          if (url.trim() && !busy) read();
        }}
      >
        <input
          type="url"
          required
          value={url}
          disabled={busy}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://www.amazon.in/dp/B0982DRKF9"
          aria-label="Amazon product link"
          className={inputClass}
        />
        <button
          type="submit"
          disabled={busy || !url.trim()}
          className="flex shrink-0 items-center justify-center gap-1.5 rounded-lg bg-brand px-4 py-2 text-[0.9375rem] font-semibold text-white hover:bg-brand/90 disabled:opacity-50"
        >
          {busy ? (
            <Loader2 className="size-4 animate-spin" />
          ) : (
            <Sparkles className="size-4" />
          )}
          {busy ? "Reading..." : "Read listing"}
        </button>
      </form>
      {busy && <ReadingProgress steps={AMAZON_STEPS} />}
      {error && <ErrorNote message={error} />}
    </div>
  );
}

function PhotoSource({ onDraft }: { onDraft: (d: ProductDraft) => void }) {
  const [files, setFiles] = useState<{ file: File; url: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  // Previews are freed when a photo is removed and when the panel closes.
  const latest = useRef(files);
  useEffect(() => {
    latest.current = files;
  }, [files]);
  useEffect(
    () => () => latest.current.forEach((f) => URL.revokeObjectURL(f.url)),
    [],
  );

  function add(picked: FileList | null) {
    if (!picked) return;
    const images = Array.from(picked).filter(
      (f) => f.type.startsWith("image/") || /\.(heic|heif)$/i.test(f.name),
    );
    const room = Math.max(0, MAX_PHOTOS - files.length);
    const added = images
      .slice(0, room)
      .map((file) => ({ file, url: URL.createObjectURL(file) }));
    setFiles((prev) => [...prev, ...added]);
    setError(
      images.length < picked.length
        ? "Only photos can be added (JPEG, PNG, WebP or HEIC)."
        : null,
    );
  }

  async function read() {
    setBusy(true);
    setError(null);
    const form = new FormData();
    files.forEach((f) => form.append("files", f.file));
    try {
      const res = await fetch(
        "/api/backend/competitor/products/extract-images",
        { method: "POST", body: form },
      );
      const text = await res.text();
      if (!res.ok)
        throw new Error(text || `Request failed with status ${res.status}`);
      onDraft(JSON.parse(text) as ProductDraft);
    } catch (err) {
      setError(apiErrorMessage(err, "The photos couldn't be read."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <p className="text-sm text-gray-600">
        Add photos of the pack: the front, the back with the composition and the
        registration number, and the sides. Gemini copies what is printed;
        anything it can&apos;t read stays empty for you to fill in.
      </p>
      <div
        role="button"
        tabIndex={0}
        onClick={() => input.current?.click()}
        onKeyDown={(e) =>
          (e.key === "Enter" || e.key === " ") && input.current?.click()
        }
        onDragOver={(e: DragEvent) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e: DragEvent) => {
          e.preventDefault();
          setDragging(false);
          add(e.dataTransfer.files);
        }}
        className={`mt-3 flex cursor-pointer flex-col items-center justify-center gap-1.5 rounded-xl border-2 border-dashed px-4 py-7 text-center transition-colors ${
          dragging
            ? "border-brand bg-brand-soft"
            : "border-line hover:border-brand/60 hover:bg-gray-50"
        } ${busy ? "pointer-events-none opacity-60" : ""}`}
      >
        <ImagePlus className="size-6 text-brand" />
        <p className="text-sm font-medium text-ink">
          Drop photos here or click to choose
        </p>
        <p className="text-xs text-gray-500">
          Up to {MAX_PHOTOS} photos · JPEG, PNG, WebP or HEIC · 10 MB each
        </p>
        <input
          ref={input}
          type="file"
          accept="image/*,.heic,.heif"
          multiple
          hidden
          onChange={(e: ChangeEvent<HTMLInputElement>) => {
            add(e.target.files);
            e.target.value = "";
          }}
        />
      </div>

      {files.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {files.map(({ url: src }, i) => (
            <div
              key={src}
              className="relative size-20 overflow-hidden rounded-lg border border-line bg-gray-100"
            >
              {/* eslint-disable-next-line @next/next/no-img-element -- a local preview (blob: URL) */}
              <img
                src={src}
                alt={`Photo ${i + 1}`}
                className="size-full object-cover"
              />
              {!busy && (
                <button
                  type="button"
                  aria-label={`Remove photo ${i + 1}`}
                  onClick={() => {
                    URL.revokeObjectURL(src);
                    setFiles((prev) => prev.filter((_, j) => j !== i));
                  }}
                  className="absolute top-1 right-1 rounded-full bg-black/60 p-0.5 text-white hover:bg-black/80"
                >
                  <X className="size-3" />
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      <div className="mt-3 flex justify-end">
        <button
          type="button"
          disabled={busy || files.length === 0}
          onClick={read}
          className="flex items-center gap-1.5 rounded-lg bg-brand px-4 py-2 text-[0.9375rem] font-semibold text-white hover:bg-brand/90 disabled:opacity-50"
        >
          {busy ? (
            <Loader2 className="size-4 animate-spin" />
          ) : (
            <Sparkles className="size-4" />
          )}
          {busy
            ? "Reading..."
            : `Read ${files.length || ""} photo${files.length === 1 ? "" : "s"}`}
        </button>
      </div>
      {busy && <ReadingProgress steps={PHOTO_STEPS} />}
      {error && <ErrorNote message={error} />}
    </div>
  );
}

function ErrorNote({ message }: { message: string }) {
  return (
    <p
      role="alert"
      className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700"
    >
      {message}
    </p>
  );
}

// ── Review ───────────────────────────────────────────────────────────────────

type VariantRow = { pack_size: string; price: string; product_link: string };

function Field({
  label,
  children,
  className = "",
}: {
  label: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={`block ${className}`}>
      <span className={labelClass}>{label}</span>
      {children}
    </label>
  );
}

function ReviewForm({
  draft,
  onSave,
  onBack,
  saveLabel = "Save to library",
  backLabel = "Start over",
}: {
  draft: ProductDraft;
  onSave: (body: Record<string, unknown>) => Promise<void>;
  onBack: (() => void) | null;
  saveLabel?: string;
  backLabel?: string;
}) {
  const [brand, setBrand] = useState(draft.brand ?? "");
  const [subBrand, setSubBrand] = useState(draft.sub_brand ?? "");
  const [parent, setParent] = useState(
    draft.parent_company ?? draft.brand ?? "",
  );
  // While the parent company is the brand itself, it follows the brand as it is typed.
  const [parentFollowsBrand, setParentFollowsBrand] = useState(
    !draft.parent_company ||
      draft.parent_company.trim().toLowerCase() ===
        (draft.brand ?? "").trim().toLowerCase(),
  );
  const [name, setName] = useState(draft.name ?? "");
  const [format, setFormat] = useState(draft.format ?? "Other");
  const [packSize, setPackSize] = useState(draft.pack_size ?? "");
  const [netQuantity, setNetQuantity] = useState(draft.net_quantity ?? "");
  const [price, setPrice] = useState(
    draft.price != null ? String(draft.price) : "",
  );
  const [mrp, setMrp] = useState(draft.mrp != null ? String(draft.mrp) : "");
  const [link, setLink] = useState(draft.product_link ?? "");
  const [actives, setActives] = useState<{ name: string; strength: string }[]>(
    draft.actives.length
      ? draft.actives.map((a) => ({ name: a.name, strength: a.strength ?? "" }))
      : [{ name: "", strength: "" }],
  );
  const [claims, setClaims] = useState(draft.claims.join("\n"));
  const [pests, setPests] = useState(draft.target_pests.join(", "));
  // One composition line per row: commas inside a line ("Perfume (Citronellol, coumarin) 0.30%") stay in it.
  const [other, setOther] = useState(draft.other_ingredients.join("\n"));
  const [manufacturer, setManufacturer] = useState(draft.manufacturer ?? "");
  const [marketedBy, setMarketedBy] = useState(draft.marketed_by ?? "");
  const [registration, setRegistration] = useState(draft.registration_no ?? "");
  const [cover, setCover] = useState(draft.image_url ?? draft.images[0] ?? "");
  const [variants, setVariants] = useState<VariantRow[]>(
    (draft.variants ?? []).map((v) => ({
      pack_size: v.pack_size,
      price: v.price != null ? String(v.price) : "",
      product_link: v.product_link ?? "",
    })),
  );
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const claimLines = lines(claims);
  const unusedHighlights = draft.listing_claims.filter(
    (c) => !claimLines.some((l) => l.toLowerCase() === c.toLowerCase()),
  );
  const activeString = actives
    .filter((a) => a.name.trim())
    .map((a) => `${a.name.trim()} ${a.strength.trim()}`.trim())
    .join(", ");

  async function save() {
    setProblem(null);
    if (!brand.trim() || !name.trim()) {
      setProblem("Brand and product name are needed.");
      return;
    }
    const cleanVariants = variants
      .filter((v) => v.pack_size.trim() || v.price.trim())
      .map((v) => ({
        pack_size: v.pack_size.trim() || "Standard",
        price: toNumber(v.price) ?? 0,
        product_link: v.product_link.trim() || null,
      }));
    // The card's first pack size is the one saved as the product's own pack size and price.
    const first = cleanVariants[0];
    setSaving(true);
    try {
      await onSave({
        source: draft.source,
        brand: brand.trim(),
        sub_brand: subBrand.trim() || null,
        parent_company: parent.trim() || brand.trim(),
        name: name.trim(),
        format,
        active_ingredient: activeString,
        actives: actives
          .filter((a) => a.name.trim())
          .map((a) => ({
            name: a.name.trim(),
            strength: a.strength.trim() || null,
          })),
        other_ingredients: lines(other),
        claims: claimLines,
        listing_claims: draft.listing_claims,
        claim_footnotes: draft.claim_footnotes,
        target_pests: list(pests),
        pack_size: packSize.trim() || first?.pack_size || "Standard",
        net_quantity: netQuantity.trim() || null,
        price: toNumber(price) ?? first?.price ?? 0,
        mrp: toNumber(mrp),
        currency: "INR",
        product_link: link.trim() || first?.product_link || null,
        asin: draft.asin,
        image_url: cover || null,
        images: draft.images,
        variants: cleanVariants.length ? cleanVariants : null,
        manufacturer: manufacturer.trim() || null,
        marketed_by: marketedBy.trim() || null,
        registration_no: registration.trim() || null,
        warnings: draft.warnings,
        directions: draft.directions,
        read_by: draft.read_by,
      });
    } catch (err) {
      setProblem(apiErrorMessage(err, "The product couldn't be saved."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-4">
      {draft.source !== "manual" && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-brand/20 bg-brand-soft px-3 py-2 text-sm text-ink">
          <Sparkles className="size-4 text-brand" />
          <span>
            {draft.source === "amazon"
              ? "Read from the Amazon listing"
              : "Read from your photos"}
            {draft.read_by?.model
              ? ` · ${draft.read_by.images_read} photo${draft.read_by.images_read === 1 ? "" : "s"} read by ${draft.read_by.model}`
              : ""}
            . Check the fields, then save.
          </span>
        </div>
      )}
      {draft.duplicate && (
        <p className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          This listing is already in the library as {
            draft.duplicate.brand
          } · {draft.duplicate.name}. Saving adds it again.
        </p>
      )}
      {draft.notes.map((note) => (
        <p
          key={note}
          className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800"
        >
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          {note}
        </p>
      ))}

      {draft.images.length > 0 && (
        <div>
          <span className={labelClass}>Card photo · click one to use it</span>
          <div className="flex gap-2 overflow-x-auto pb-1">
            {draft.images.map((src, i) => (
              <button
                key={src}
                type="button"
                onClick={() => setCover(src)}
                aria-pressed={cover === src}
                aria-label={`Use photo ${i + 1} on the card`}
                className={`relative size-20 shrink-0 overflow-hidden rounded-lg border-2 bg-white ${cover === src ? "border-brand" : "border-transparent hover:border-line"}`}
              >
                {/* eslint-disable-next-line @next/next/no-img-element -- Amazon photos or our own photo route */}
                <img
                  src={src}
                  alt=""
                  referrerPolicy="no-referrer"
                  className="size-full object-contain"
                />
                {cover === src && (
                  <span className="absolute top-1 right-1 rounded-full bg-brand p-0.5 text-white">
                    <Check className="size-3" />
                  </span>
                )}
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <div>
          <label className="block">
            <span className={labelClass}>Parent company</span>
            <input
              value={parent}
              onChange={(e) => {
                setParent(e.target.value);
                setParentFollowsBrand(
                  e.target.value.trim().toLowerCase() ===
                    brand.trim().toLowerCase(),
                );
              }}
              placeholder="e.g. Reckitt"
              className={inputClass}
            />
          </label>
          <p className="mt-1 text-xs text-gray-500">
            {parentFollowsBrand ? (
              "Same as the brand: the brand is its own company."
            ) : (
              <>
                The company that owns {brand.trim() || "the brand"}.{" "}
                <button
                  type="button"
                  onClick={() => {
                    setParent(brand);
                    setParentFollowsBrand(true);
                  }}
                  className="font-semibold text-brand hover:underline"
                >
                  Same as brand
                </button>
              </>
            )}
          </p>
        </div>
        <Field label="Brand *">
          <input
            value={brand}
            onChange={(e) => {
              setBrand(e.target.value);
              if (parentFollowsBrand) setParent(e.target.value);
            }}
            placeholder="e.g. Good Knight"
            className={inputClass}
          />
        </Field>
        <Field label="Product name *">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Product name"
            className={inputClass}
          />
        </Field>
        <Field label="Sub-brand">
          <input
            value={subBrand}
            onChange={(e) => setSubBrand(e.target.value)}
            placeholder="e.g. Gold Flash"
            className={inputClass}
          />
        </Field>
        <Field label="Format">
          <select
            value={format}
            onChange={(e) => setFormat(e.target.value)}
            className={inputClass}
          >
            {(FORMATS as readonly string[]).includes(format) ? null : (
              <option>{format}</option>
            )}
            {FORMATS.map((f) => (
              <option key={f}>{f}</option>
            ))}
          </select>
        </Field>
        <Field label="Pack size">
          <input
            value={packSize}
            onChange={(e) => setPackSize(e.target.value)}
            placeholder="e.g. 45 ml x 6"
            className={inputClass}
          />
        </Field>
        <Field label="Net quantity (per unit)">
          <input
            value={netQuantity}
            onChange={(e) => setNetQuantity(e.target.value)}
            placeholder="e.g. 45 ml"
            className={inputClass}
          />
        </Field>
        <Field label="Price (₹)">
          <input
            type="number"
            min={0}
            step="0.01"
            value={price}
            onChange={(e) => setPrice(e.target.value)}
            placeholder="Selling price"
            className={inputClass}
          />
        </Field>
        <Field label="M.R.P. (₹)">
          <input
            type="number"
            min={0}
            step="0.01"
            value={mrp}
            onChange={(e) => setMrp(e.target.value)}
            placeholder="As printed"
            className={inputClass}
          />
        </Field>
        <Field label="Product link">
          <input
            value={link}
            onChange={(e) => setLink(e.target.value)}
            placeholder="https://..."
            className={inputClass}
          />
        </Field>
      </div>

      <div>
        <span className={labelClass}>Active ingredients</span>
        <div className="space-y-2">
          {actives.map((a, i) => (
            <div key={i} className="flex gap-2">
              <input
                value={a.name}
                onChange={(e) =>
                  setActives((prev) =>
                    prev.map((x, j) =>
                      j === i ? { ...x, name: e.target.value } : x,
                    ),
                  )
                }
                placeholder="Active (e.g. Transfluthrin)"
                aria-label={`Active ${i + 1}`}
                className={inputClass}
              />
              <input
                value={a.strength}
                onChange={(e) =>
                  setActives((prev) =>
                    prev.map((x, j) =>
                      j === i ? { ...x, strength: e.target.value } : x,
                    ),
                  )
                }
                placeholder="Strength (e.g. 1.6% w/w)"
                aria-label={`Strength of active ${i + 1}`}
                className={`${inputClass} max-w-48`}
              />
              <button
                type="button"
                aria-label={`Remove active ${i + 1}`}
                onClick={() =>
                  setActives((prev) =>
                    prev.length > 1
                      ? prev.filter((_, j) => j !== i)
                      : [{ name: "", strength: "" }],
                  )
                }
                className="shrink-0 rounded-lg border border-line px-2.5 text-gray-500 hover:bg-gray-50 hover:text-red-600"
              >
                <Trash2 className="size-4" />
              </button>
            </div>
          ))}
          <button
            type="button"
            onClick={() =>
              setActives((prev) => [...prev, { name: "", strength: "" }])
            }
            className="flex items-center gap-1 text-xs font-semibold text-brand hover:underline"
          >
            <Plus className="size-3.5" /> Add active
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <Field
          label={`Claims on the pack · one per line (${claimLines.length})`}
        >
          <textarea
            value={claims}
            onChange={(e) => setClaims(e.target.value)}
            rows={7}
            placeholder="100% protection&#10;Kills dengue mosquitoes"
            className={inputClass}
          />
        </Field>
        <div>
          <span className={labelClass}>
            Amazon listing highlights · click to add as a claim
          </span>
          {draft.listing_claims.length === 0 ? (
            <p className="text-sm text-gray-400">
              None{draft.source === "amazon" ? " on the listing" : ""}.
            </p>
          ) : unusedHighlights.length === 0 ? (
            <p className="text-sm text-gray-500">All added.</p>
          ) : (
            <ul className="max-h-44 space-y-1 overflow-y-auto pr-1">
              {unusedHighlights.map((c) => (
                <li key={c}>
                  <button
                    type="button"
                    onClick={() =>
                      setClaims((prev) =>
                        prev.trim() ? `${prev.trimEnd()}\n${c}` : c,
                      )
                    }
                    className="flex w-full items-start gap-1.5 rounded-md px-1.5 py-1 text-left text-xs text-gray-700 hover:bg-gray-50"
                  >
                    <Plus className="mt-0.5 size-3 shrink-0 text-brand" />
                    {c}
                  </button>
                </li>
              ))}
            </ul>
          )}
          {draft.claim_footnotes.length > 0 && (
            <div className="mt-2">
              <span className={labelClass}>Footnotes behind the claims</span>
              <ul className="space-y-0.5 text-xs text-gray-500">
                {draft.claim_footnotes.map((f) => (
                  <li key={f}>{f}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="Target pests · comma separated">
          <input
            value={pests}
            onChange={(e) => setPests(e.target.value)}
            placeholder="mosquitoes, flies"
            className={inputClass}
          />
        </Field>
        <Field
          label={`Other ingredients · one per line, with the amount (${lines(other).length})`}
          className="lg:col-span-2"
        >
          <textarea
            value={other}
            onChange={(e) => setOther(e.target.value)}
            rows={Math.min(8, Math.max(3, lines(other).length + 1))}
            placeholder={
              "Perfume (Citronellol, linalool etc) 0.30% w/w\nLPG (Propellant) 60.0% w/w\nHydrocarbon solvent Q.S."
            }
            className={inputClass}
          />
        </Field>
        <Field label="Manufactured by">
          <input
            value={manufacturer}
            onChange={(e) => setManufacturer(e.target.value)}
            className={inputClass}
          />
        </Field>
        <Field label="Marketed by">
          <input
            value={marketedBy}
            onChange={(e) => setMarketedBy(e.target.value)}
            className={inputClass}
          />
        </Field>
        <Field label="Registration no. (CIR)">
          <input
            value={registration}
            onChange={(e) => setRegistration(e.target.value)}
            className={inputClass}
          />
        </Field>
      </div>

      <div>
        <span className={labelClass}>Pack sizes on the card</span>
        {variants.length > 0 && (
          <div className="space-y-2">
            {variants.map((v, i) => (
              <div key={i} className="flex flex-col gap-2 sm:flex-row">
                <input
                  value={v.pack_size}
                  onChange={(e) =>
                    setVariants((prev) =>
                      prev.map((x, j) =>
                        j === i ? { ...x, pack_size: e.target.value } : x,
                      ),
                    )
                  }
                  placeholder="Pack size"
                  aria-label={`Pack size ${i + 1}`}
                  className={`${inputClass} sm:max-w-56`}
                />
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  value={v.price}
                  onChange={(e) =>
                    setVariants((prev) =>
                      prev.map((x, j) =>
                        j === i ? { ...x, price: e.target.value } : x,
                      ),
                    )
                  }
                  placeholder="Price (₹)"
                  aria-label={`Price of pack size ${i + 1}`}
                  className={`${inputClass} sm:max-w-32`}
                />
                <input
                  value={v.product_link}
                  onChange={(e) =>
                    setVariants((prev) =>
                      prev.map((x, j) =>
                        j === i ? { ...x, product_link: e.target.value } : x,
                      ),
                    )
                  }
                  placeholder="Link"
                  aria-label={`Link of pack size ${i + 1}`}
                  className={inputClass}
                />
                <button
                  type="button"
                  aria-label={`Remove pack size ${i + 1}`}
                  onClick={() =>
                    setVariants((prev) => prev.filter((_, j) => j !== i))
                  }
                  className="shrink-0 rounded-lg border border-line px-2.5 py-2 text-gray-500 hover:bg-gray-50 hover:text-red-600"
                >
                  <Trash2 className="size-4" />
                </button>
              </div>
            ))}
          </div>
        )}
        <button
          type="button"
          onClick={() =>
            setVariants((prev) => [
              ...prev,
              { pack_size: "", price: "", product_link: "" },
            ])
          }
          className="mt-2 flex items-center gap-1 text-xs font-semibold text-brand hover:underline"
        >
          <Plus className="size-3.5" /> Add pack size
        </button>
        {variants.length === 0 && (
          <p className="mt-1 text-xs text-gray-400">
            Without pack sizes the card shows the pack size and price above.
          </p>
        )}
      </div>

      {problem && <ErrorNote message={problem} />}

      <div className="flex flex-wrap justify-end gap-2 border-t border-line pt-3">
        {onBack && (
          <button
            type="button"
            disabled={saving}
            onClick={onBack}
            className="rounded-lg border border-line px-4 py-2 text-[0.9375rem] text-ink hover:bg-gray-50 disabled:opacity-50"
          >
            {backLabel}
          </button>
        )}
        <button
          type="button"
          disabled={saving}
          onClick={save}
          className="flex items-center gap-1.5 rounded-lg bg-brand px-4 py-2 text-[0.9375rem] font-semibold text-white hover:bg-brand/90 disabled:opacity-50"
        >
          {saving && <Loader2 className="size-4 animate-spin" />}
          {saving ? "Saving..." : saveLabel}
        </button>
      </div>
    </div>
  );
}

// ── Panel ────────────────────────────────────────────────────────────────────

const MODES: { id: Mode; label: string; icon: typeof Link2 }[] = [
  { id: "amazon", label: "From Amazon link", icon: Link2 },
  { id: "photos", label: "From pack photos", icon: Camera },
  { id: "manual", label: "Enter by hand", icon: PenLine },
];

export function AddProductPanel({
  onSave,
  onImported,
  onCancel,
}: {
  onSave: (body: Record<string, unknown>) => Promise<void>;
  /** A product saved by the bulk import. */
  onImported: (product: Record<string, unknown>) => void;
  onCancel: () => void;
}) {
  const [mode, setMode] = useState<Mode>("amazon");
  const [draft, setDraft] = useState<ProductDraft | null>(null);
  const [version, setVersion] = useState(0); // remounts the review form for each new draft
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importVersion, setImportVersion] = useState(0);
  const fileInput = useRef<HTMLInputElement>(null);

  function chooseImportFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = ""; // the same file can be chosen again
    if (!file) return;
    setImportFile(file);
    setImportVersion((v) => v + 1);
    setDraft(null);
  }

  function show(d: ProductDraft) {
    setDraft(d);
    setVersion((v) => v + 1);
  }

  const reviewing = draft ?? (mode === "manual" ? emptyDraft : null);

  return (
    <Card>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div
          role="tablist"
          aria-label="How to add the product"
          className="flex flex-wrap gap-1 rounded-lg bg-gray-100 p-1"
        >
          {MODES.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={mode === id && !importFile}
              onClick={() => {
                setMode(id);
                setDraft(null);
                setImportFile(null);
              }}
              className={`flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
                mode === id && !importFile
                  ? "bg-white text-ink shadow-sm"
                  : "text-gray-600 hover:text-ink"
              }`}
            >
              <Icon className="size-4" />
              {label}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <a
            href="/api/product-import-template"
            download="product-import-template.xlsx"
            title="An Excel sheet with a url column: one Amazon product link per row"
            className="flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-sm font-medium text-gray-700 hover:bg-gray-50 hover:text-ink"
          >
            <Download className="size-4" />
            Download template
          </a>
          <button
            type="button"
            onClick={() => fileInput.current?.click()}
            title="Import the filled-in template (.xlsx or .csv)"
            className={`flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors ${
              importFile
                ? "border-brand bg-brand/5 text-brand"
                : "border-line text-gray-700 hover:bg-gray-50 hover:text-ink"
            }`}
          >
            <Upload className="size-4" />
            Import
          </button>
          <input
            ref={fileInput}
            type="file"
            accept=".xlsx,.xlsm,.csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv"
            onChange={chooseImportFile}
            className="hidden"
          />
          <button
            type="button"
            onClick={onCancel}
            aria-label="Close"
            className="rounded-lg p-1.5 text-gray-500 hover:bg-gray-100 hover:text-ink"
          >
            <X className="size-4" />
          </button>
        </div>
      </div>

      {importFile ? (
        <BulkImport
          key={importVersion}
          file={importFile}
          onImported={onImported}
          onChooseAnother={() => fileInput.current?.click()}
        />
      ) : reviewing ? (
        <ReviewForm
          key={version}
          draft={reviewing}
          onSave={onSave}
          onBack={draft ? () => setDraft(null) : null}
        />
      ) : mode === "amazon" ? (
        <AmazonSource onDraft={show} />
      ) : (
        <PhotoSource onDraft={show} />
      )}
    </Card>
  );
}

// ── Editing a saved product ──────────────────────────────────────────────────

const str = (v: unknown): string | null =>
  typeof v === "string" && v.trim() ? v : null;
const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
const strs = (v: unknown): string[] =>
  Array.isArray(v)
    ? v.filter((x): x is string => typeof x === "string" && !!x.trim())
    : [];

/** A saved product (GET /competitor/products row) as a draft for the review form. */
export function draftFromProduct(row: Record<string, unknown>): ProductDraft {
  const actives = Array.isArray(row.actives)
    ? (row.actives as { name?: unknown; strength?: unknown }[])
        .filter((a) => str(a?.name))
        .map((a) => ({ name: String(a.name), strength: str(a.strength) }))
    : [];
  // Older products only have the active as one line of text ("Prallethrin 1.6% w/w, ..."): one row per item.
  const fromText = actives.length
    ? actives
    : (str(row.active_ingredient) ?? "")
        .split(/[,;\n]/)
        .map((t) => t.trim())
        .filter(Boolean)
        .map((t) => {
          const m = t.match(/^(.*?)\s+(\d[\d.]*\s*%.*)$/);
          return m
            ? { name: m[1], strength: m[2] }
            : { name: t, strength: null };
        });
  const variants = Array.isArray(row.variants)
    ? (
        row.variants as {
          pack_size?: unknown;
          price?: unknown;
          product_link?: unknown;
        }[]
      ).map((v) => ({
        pack_size: str(v.pack_size) ?? "Standard",
        price: num(v.price),
        product_link: str(v.product_link),
      }))
    : null;
  const image = str(row.image_url);
  const images = strs(row.images);
  const source =
    row.source === "amazon" || row.source === "photos" ? row.source : "manual";
  return {
    ...emptyDraft,
    source,
    brand: str(row.brand),
    sub_brand: str(row.sub_brand),
    parent_company: str(row.parent_company),
    name: str(row.name),
    format: str(row.format) ?? "Other",
    actives: fromText,
    other_ingredients: strs(row.other_ingredients),
    claims: strs(row.claims)
      .flatMap((c) => c.split(/\r?\n/))
      .map((c) => c.trim())
      .filter(Boolean),
    claim_footnotes: strs(row.claim_footnotes),
    listing_claims: strs(row.listing_claims),
    target_pests: strs(row.target_pests),
    pack_size: str(row.pack_size),
    net_quantity: str(row.net_quantity),
    price: num(row.price),
    mrp: num(row.mrp),
    manufacturer: str(row.manufacturer),
    marketed_by: str(row.marketed_by),
    registration_no: str(row.registration_no),
    warnings: strs(row.warnings),
    directions: str(row.directions),
    notes: [],
    read_by: (row.read_by as ProductDraft["read_by"]) ?? null,
    product_link: str(row.product_link),
    asin: str(row.asin),
    image_url: image,
    images: images.length ? images : image ? [image] : [],
    variants,
  };
}

export function EditProductDialog({
  product,
  onSave,
  onClose,
}: {
  product: Record<string, unknown>;
  onSave: (body: Record<string, unknown>) => Promise<void>;
  onClose: () => void;
}) {
  const [draft] = useState(() => ({
    ...draftFromProduct(product),
    source: "manual" as Mode,
  }));

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
    };
  }, [onClose]);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`Edit ${draft.brand ?? ""} ${draft.name ?? ""}`}
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/50 p-4 sm:p-8"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <div className="w-full max-w-5xl rounded-2xl bg-white p-5 shadow-xl">
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-ink">Edit product</h2>
            <p className="text-sm text-gray-500">
              {draft.brand} · {draft.name}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="rounded-lg p-1.5 text-gray-500 hover:bg-gray-100 hover:text-ink"
          >
            <X className="size-5" />
          </button>
        </div>
        <ReviewForm
          draft={draft}
          onSave={onSave}
          onBack={onClose}
          saveLabel="Save changes"
          backLabel="Cancel"
        />
      </div>
    </div>
  );
}
