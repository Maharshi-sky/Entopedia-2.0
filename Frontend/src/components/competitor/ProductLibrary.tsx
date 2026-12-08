"use client";

import { useState, useEffect } from "react";
import {
  Check,
  Plus,
  X,
  ExternalLink,
  Trash2,
  Loader2,
  Pencil,
  Images,
} from "lucide-react";
import { Card } from "@/components/ui/Card";
import { Thumbnail } from "@/components/ui/Thumbnail";
import { clientApi } from "@/lib/client-api";
import {
  AddProductPanel,
  EditProductDialog,
  apiErrorMessage,
} from "./AddProductPanel";
import { ImageViewer } from "./ImageViewer";

import type { Product } from "@/data/competitors";

export interface ProductVariant {
  pack_size: string;
  price: number;
  product_link?: string;
}

export interface ExtendedProduct extends Product {
  product_link?: string;
  pack_size?: string;
  variants?: ProductVariant[];
  actives?: { name: string; strength: string | null }[];
  /** Every photo of the product (the card shows `image`). */
  images?: string[];
  /** The row as the API returned it, for editing. */
  raw?: Record<string, unknown>;
  parent_company?: string;
  /** The rest of the composition printed on the pack, one line each. */
  other_ingredients?: string[];
}

const COMPOSITION_SHOWN = 2;

function Composition({ lines }: { lines: string[] }) {
  const [open, setOpen] = useState(false);
  const shown = open ? lines : lines.slice(0, COMPOSITION_SHOWN);
  return (
    <div className="mt-2">
      <p className="text-[0.6875rem] font-semibold tracking-wide text-gray-400 uppercase">
        Also contains
      </p>
      <ul className="mt-0.5 space-y-0.5">
        {shown.map((line) => (
          <li key={line} className="text-xs leading-snug text-gray-500">
            {line}
          </li>
        ))}
      </ul>
      {lines.length > COMPOSITION_SHOWN && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="mt-0.5 text-xs font-medium text-brand hover:underline"
        >
          {open ? "Show less" : `Show all ${lines.length}`}
        </button>
      )}
    </div>
  );
}

/** Claims on a card: the first few, the rest behind "Show all" (the compare table lists every claim). */
const CLAIMS_SHOWN = 3;

function Claims({ claims }: { claims: string[] }) {
  const [open, setOpen] = useState(false);
  const shown = open ? claims : claims.slice(0, CLAIMS_SHOWN);
  return (
    <div className="mt-2">
      <ul className="space-y-1">
        {shown.map((c, idx) => (
          <li key={idx} className="flex items-start gap-1.5 text-xs text-gray-600">
            <span className="mt-1.5 size-1 shrink-0 rounded-full bg-brand" />
            <span className="leading-tight">{c}</span>
          </li>
        ))}
      </ul>
      {claims.length > CLAIMS_SHOWN && (
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="mt-1 text-xs font-medium text-brand hover:underline"
        >
          {open ? "Show less" : `Show all ${claims.length}`}
        </button>
      )}
    </div>
  );
}

const MAX_COMPARE = 3;

// Active ingredient string ko badges me convert karne ka parser
function parseIngredients(active: string): string[] {
  if (!active) return [];
  const cleaned = active.replace(/^["']|["']$/g, "").trim();

  if (cleaned.includes("\n")) {
    return cleaned
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  if (cleaned.includes(",") || cleaned.includes(";")) {
    return cleaned
      .split(/[,;]\s*/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  // "Transfluthrin 0.08 % w/w Prallethrin 1%" -> two badges; "w/w" stays with its strength.
  const parts = cleaned.split(/(?<=%(?:\s*w\/[wv])?)\s+(?!w\/[wv])/i);
  if (parts.length > 1) {
    return parts.map((s) => s.trim()).filter(Boolean);
  }

  return [cleaned];
}

// A variant is picked by its pack-size label, so repeated labels (two Amazon listings both "Pack of 2")
// get the price added, or a number. The API does the same; this covers data from anywhere else.
function uniqueVariantLabels(variants: ProductVariant[]): ProductVariant[] {
  const counts = new Map<string, number>();
  for (const v of variants) {
    const label = v.pack_size || "Standard";
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  const seen = new Set<string>();
  return variants.map((v) => {
    let label = v.pack_size || "Standard";
    if ((counts.get(label) ?? 0) > 1 && typeof v.price === "number")
      label = `${label} · ₹${v.price}`;
    const base = label;
    for (let n = 2; seen.has(label); n++) label = `${base} (${n})`;
    seen.add(label);
    return { ...v, pack_size: label };
  });
}

/** A product row as the API returns it (older rows may use the alternative field names). */
type DbProductRow = {
  id?: string | number;
  brand?: string;
  name?: string;
  active_ingredient?: string;
  active?: string;
  format?: string;
  claims?: unknown;
  price?: unknown;
  image_url?: string;
  image?: string;
  product_link?: string;
  link?: string;
  pack_available?: string;
  pack_size?: string;
  variants?: ProductVariant[];
  actives?: unknown;
  images?: string[];
  parent_company?: unknown;
  other_ingredients?: unknown;
};

// Helper to format backend DB rows into frontend Product type with variants support
function mapDbProductToClient(row: Record<string, unknown>): ExtendedProduct {
  const p = row as DbProductRow;
  let claimsList: string[] = [];
  if (Array.isArray(p.claims)) {
    claimsList = p.claims.flatMap((item: string) =>
      typeof item === "string"
        ? item
            .split(/\r?\n/)
            .map((s) => s.trim())
            .filter(Boolean)
        : [item],
    );
  } else if (typeof p.claims === "string") {
    claimsList = p.claims
      .split(/\r?\n/)
      .map((s: string) => s.trim())
      .filter(Boolean);
  }

  const defaultVariants: ProductVariant[] =
    Array.isArray(p.variants) && p.variants.length
      ? uniqueVariantLabels(p.variants)
      : [
          {
            pack_size: p.pack_available || p.pack_size || "Standard",
            price: Number(p.price) || 0,
            product_link: p.product_link || p.link || "#",
          },
        ];

  return {
    id: String(p.id ?? crypto.randomUUID()),
    brand: p.brand || "",
    name: p.name || "",
    active: p.active_ingredient || p.active || "",
    format: p.format || "LV",
    claims: claimsList,
    price: Number(p.price) || 0,
    image: p.image_url || p.image || "/pl1.jpg",
    product_link: p.product_link || p.link || "",
    pack_size: p.pack_available || p.pack_size || "Standard",
    variants: defaultVariants,
    actives: Array.isArray(p.actives)
      ? p.actives.filter(
          (a: { name?: unknown }) => typeof a?.name === "string" && a.name,
        )
      : undefined,
    images:
      Array.isArray(p.images) && p.images.length
        ? p.images
        : p.image_url
          ? [p.image_url]
          : [],
    raw: row,
    parent_company:
      typeof p.parent_company === "string" ? p.parent_company : undefined,
    other_ingredients: Array.isArray(p.other_ingredients)
      ? p.other_ingredients.filter(
          (x: unknown) => typeof x === "string" && x.trim(),
        )
      : [],
  };
}

// Individual card component with shared Pack Size state
function ProductCard({
  product,
  selected,
  full,
  selectedSize,
  onSizeChange,
  onToggleCompare,
  onDelete,
  onEdit,
}: {
  product: ExtendedProduct;
  selected: boolean;
  full: boolean;
  selectedSize: string;
  onSizeChange: (size: string) => void;
  onToggleCompare: (id: string) => void;
  onDelete: (id: string) => Promise<void>;
  onEdit: (product: ExtendedProduct) => void;
}) {
  const [viewing, setViewing] = useState(false);
  const photos = product.images?.length
    ? product.images
    : product.image && product.image !== "/pl1.jpg"
      ? [product.image]
      : [];
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  async function remove() {
    setDeleting(true);
    setDeleteError(null);
    try {
      await onDelete(product.id);
    } catch (err) {
      setDeleteError(apiErrorMessage(err, "The product couldn't be deleted."));
      setDeleting(false);
      setConfirming(false);
    }
  }
  const variants =
    product.variants && product.variants.length > 0
      ? product.variants
      : [
          {
            pack_size: product.pack_size || "Standard",
            price: product.price,
            product_link: product.product_link,
          },
        ];

  const activeVariant =
    variants.find((v) => v.pack_size === selectedSize) || variants[0];
  const currentPrice = activeVariant.price;
  const currentLink = activeVariant.product_link || product.product_link;

  const ingredientBadges = product.actives?.length
    ? product.actives.map((a) => `${a.name} ${a.strength ?? ""}`.trim())
    : parseIngredients(product.active);

  return (
    <Card
      flush
      className={`flex flex-col p-3 transition-shadow ${
        selected ? "ring-2 ring-brand" : ""
      }`}
    >
      <div className="flex gap-3.5">
        {photos.length > 0 ? (
          <button
            type="button"
            onClick={() => setViewing(true)}
            aria-label={`View photos of ${product.brand} ${product.name}`}
            title="View photos"
            className="group relative aspect-square w-[28%] max-w-28 shrink-0 cursor-zoom-in self-start overflow-hidden rounded-lg focus-visible:ring-2 focus-visible:ring-brand focus-visible:outline-none"
          >
            <Thumbnail
              src={product.image}
              alt={`${product.brand} ${product.name}`}
              sizes="(min-width: 1280px) 8vw, (min-width: 768px) 12vw, 28vw"
            />
            <span className="absolute inset-0 bg-black/0 transition-colors group-hover:bg-black/10" />
            {photos.length > 1 && (
              <span className="absolute right-1 bottom-1 flex items-center gap-0.5 rounded bg-black/60 px-1 py-0.5 text-[0.6875rem] font-medium text-white">
                <Images className="size-3" />
                {photos.length}
              </span>
            )}
          </button>
        ) : (
          <div className="relative aspect-square w-[28%] max-w-28 shrink-0 self-start overflow-hidden rounded-lg">
            <Thumbnail
              src={product.image}
              alt={`${product.brand} ${product.name}`}
              sizes="(min-width: 1280px) 8vw, (min-width: 768px) 12vw, 28vw"
            />
          </div>
        )}
        {viewing && (
          <ImageViewer
            images={photos}
            start={Math.max(0, photos.indexOf(product.image ?? ""))}
            alt={`${product.brand} ${product.name}`}
            onClose={() => setViewing(false)}
          />
        )}

        <div className="min-w-0 flex-1 pt-0.5">
          {/* Brand & Format */}
          <div className="flex items-center justify-between gap-1">
            <p className="text-[0.75rem] font-semibold tracking-widest text-gray-500 uppercase">
              {product.brand}
              {product.parent_company &&
                product.parent_company.toLowerCase() !==
                  product.brand.toLowerCase() && (
                  <span
                    className="font-medium tracking-normal text-gray-400 normal-case"
                    title="Parent company"
                  >
                    {" "}
                    · {product.parent_company}
                  </span>
                )}
            </p>
            <span className="rounded bg-gray-100 px-1.5 py-0.5 text-xs font-medium text-gray-600 uppercase">
              {product.format}
            </span>
          </div>

          <h3 className="mt-0.5 text-[0.9375rem] font-semibold text-ink">
            {product.name}
          </h3>

          {/* PK. SIZE DROPDOWN */}
          <div className="mt-2 flex min-w-0 items-center gap-1.5 text-xs text-gray-600">
            <label
              htmlFor={`pack-size-${product.id}`}
              className="shrink-0 font-medium text-gray-500"
            >
              Pk. Size :
            </label>
            <select
              id={`pack-size-${product.id}`}
              value={selectedSize}
              onChange={(e) => onSizeChange(e.target.value)}
              title={selectedSize}
              className="min-w-0 max-w-full truncate rounded border border-line bg-white px-2 py-0.5 text-xs font-semibold text-ink outline-none focus:border-brand"
            >
              {variants.map((v) => (
                <option key={v.pack_size} value={v.pack_size}>
                  {v.pack_size}
                </option>
              ))}
            </select>
          </div>

          {/* ACTIVE INGREDIENTS */}
          {ingredientBadges.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {ingredientBadges.map((ing, idx) => (
                <span
                  key={idx}
                  className="rounded border border-line bg-[#f5f6f5] px-1.5 py-0.5 text-xs font-medium  text-gray-700"
                >
                  {ing}
                </span>
              ))}
            </div>
          )}

          {/* REST OF THE COMPOSITION */}
          {product.other_ingredients &&
            product.other_ingredients.length > 0 && (
              <Composition lines={product.other_ingredients} />
            )}

          {/* CLAIMS */}
          {product.claims && product.claims.length > 0 && (
            <Claims claims={product.claims} />
          )}
        </div>
      </div>

      <div aria-hidden className="min-h-3.5 flex-1" />

      {/* BOTTOM ROW: Dynamic Price, Product Link & Compare Button */}
      <div className="flex items-center justify-between gap-2 border-t border-line pt-3">
        <div className="flex items-center gap-2.5">
          <span className="font-heading text-lg font-semibold text-ink tabular-nums">
            ₹{currentPrice}
          </span>

          {currentLink && currentLink !== "#" ? (
            <a
              href={currentLink}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-xs font-medium text-brand hover:underline"
              title="Open product link"
            >
              <span>Product Link</span>
              <ExternalLink className="size-3" />
            </a>
          ) : (
            <span className="text-xs text-gray-400">No link</span>
          )}
        </div>

        {confirming ? (
          <div className="flex items-center gap-1.5">
            <span className="text-xs font-medium text-gray-600">Delete?</span>
            <button
              type="button"
              disabled={deleting}
              onClick={() => setConfirming(false)}
              className="rounded-lg border border-line px-3 py-2 text-[0.8125rem] text-ink hover:bg-gray-50 disabled:opacity-50"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={deleting}
              onClick={remove}
              className="flex items-center gap-1.5 rounded-lg bg-red-600 px-3 py-2 text-[0.8125rem] font-semibold text-white hover:bg-red-700 disabled:opacity-60"
            >
              {deleting && <Loader2 className="size-3.5 animate-spin" />}
              {deleting ? "Deleting..." : "Delete"}
            </button>
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <button
              type="button"
              aria-label={`Delete ${product.brand} ${product.name}`}
              title="Delete product"
              onClick={() => setConfirming(true)}
              className="rounded-lg border border-line p-2 text-gray-500 transition-colors hover:border-red-200 hover:bg-red-50 hover:text-red-600"
            >
              <Trash2 className="size-4" />
            </button>
            <button
              type="button"
              aria-label={`Edit ${product.brand} ${product.name}`}
              title="Edit product"
              onClick={() => onEdit(product)}
              className="rounded-lg border border-line p-2 text-gray-500 transition-colors hover:border-brand/40 hover:bg-brand-soft hover:text-brand"
            >
              <Pencil className="size-4" />
            </button>
            <button
              type="button"
              aria-pressed={selected}
              disabled={full}
              title={
                full
                  ? `You can compare up to ${MAX_COMPARE} products`
                  : undefined
              }
              onClick={() => onToggleCompare(product.id)}
              className={`flex items-center gap-1.5 rounded-lg px-4 py-2 text-[0.875rem] font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
                selected
                  ? "border border-brand bg-brand-soft text-brand"
                  : "bg-brand text-white hover:bg-brand/90"
              }`}
            >
              {selected && <Check className="size-3.5" />}
              {selected ? "Comparing" : "Compare"}
            </button>
          </div>
        )}
      </div>
      {deleteError && (
        <p role="alert" className="mt-2 text-xs text-red-600">
          {deleteError}
        </p>
      )}
    </Card>
  );
}

// Compare table synchronized with selected pack size and live prices
function CompareTable({
  products,
  selectedSizes,
  onRemove,
  onClear,
}: {
  products: ExtendedProduct[];
  selectedSizes: Record<string, string>;
  onRemove: (id: string) => void;
  onClear: () => void;
}) {
  return (
    <Card>
      <div className="flex items-center justify-between">
        <h2 className="text-[0.9375rem] font-semibold text-ink">
          Comparing {products.length} products
        </h2>
        <button
          type="button"
          onClick={onClear}
          className="text-xs font-semibold text-brand hover:underline"
        >
          Clear
        </button>
      </div>
      <div className="mt-3 overflow-x-auto">
        <table className="w-full min-w-lg text-xs">
          <thead>
            <tr className="border-b border-line">
              <th className="w-24 py-2.5 text-left font-medium text-gray-500" />
              {products.map((p) => (
                <th
                  key={p.id}
                  className="py-2.5 pr-4 text-left font-semibold text-ink"
                >
                  <span className="inline-flex items-center gap-1.5">
                    {p.name}
                    <button
                      type="button"
                      aria-label={`Remove ${p.brand} ${p.name} from comparison`}
                      onClick={() => onRemove(p.id)}
                      className="text-gray-400 hover:text-ink"
                    >
                      <X className="size-3.5" />
                    </button>
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {/* Brand Row */}
            <tr>
              <th
                scope="row"
                className="py-2.5 text-left font-medium text-gray-500"
              >
                Brand
              </th>
              {products.map((p) => (
                <td key={p.id} className="py-2.5 pr-4 text-ink font-medium">
                  {p.brand}
                </td>
              ))}
            </tr>

            {/* Pack Size Row */}
            <tr>
              <th
                scope="row"
                className="py-2.5 text-left font-medium text-gray-500"
              >
                Pack Size
              </th>
              {products.map((p) => {
                const currentSize =
                  selectedSizes[p.id] ||
                  (p.variants && p.variants[0]?.pack_size) ||
                  p.pack_size ||
                  "Standard";
                return (
                  <td key={p.id} className="py-2.5 pr-4 font-semibold text-ink">
                    <span className="rounded bg-brand/10 px-2 py-0.5 text-brand font-medium">
                      {currentSize}
                    </span>
                  </td>
                );
              })}
            </tr>

            {/* Active Ingredients Row */}
            <tr>
              <th
                scope="row"
                className="py-2.5 text-left font-medium text-gray-500 align-top"
              >
                Active
              </th>
              {products.map((p) => {
                const actives = parseIngredients(p.active);
                return (
                  <td key={p.id} className="py-2.5 pr-4 align-top">
                    <div className="flex flex-col gap-1">
                      {actives.map((item, idx) => (
                        <span
                          key={idx}
                          className="inline-block w-fit rounded border border-line bg-[#f5f6f5] px-1.5 py-0.5 text-[0.75rem] text-gray-700"
                        >
                          {item}
                        </span>
                      ))}
                    </div>
                  </td>
                );
              })}
            </tr>

            {/* Format Row */}
            <tr>
              <th
                scope="row"
                className="py-2.5 text-left font-medium text-gray-500"
              >
                Format
              </th>
              {products.map((p) => (
                <td key={p.id} className="py-2.5 pr-4 text-ink">
                  {p.format}
                </td>
              ))}
            </tr>

            {/* Live Synced Price Row */}
            <tr>
              <th
                scope="row"
                className="py-2.5 text-left font-medium text-gray-500"
              >
                Price
              </th>
              {products.map((p) => {
                const currentSize = selectedSizes[p.id];
                const matchedVariant = p.variants?.find(
                  (v) => v.pack_size === currentSize,
                );
                const displayPrice = matchedVariant
                  ? matchedVariant.price
                  : p.price;
                return (
                  <td
                    key={p.id}
                    className="py-2.5 pr-4 font-semibold text-ink tabular-nums text-sm"
                  >
                    ₹{displayPrice}
                  </td>
                );
              })}
            </tr>

            {/* Claims Row: Vertical Bullet Points */}
            <tr>
              <th
                scope="row"
                className="py-2.5 text-left font-medium text-gray-500 align-top"
              >
                Claims
              </th>
              {products.map((p) => (
                <td key={p.id} className="py-2.5 pr-4 align-top">
                  {p.claims && p.claims.length > 0 ? (
                    <ul className="space-y-1.5">
                      {p.claims.map((claim, idx) => (
                        <li
                          key={idx}
                          className="flex items-start gap-1.5 text-xs text-gray-600"
                        >
                          <span className="mt-1 size-1 shrink-0 rounded-full bg-brand" />
                          <span className="leading-tight">{claim}</span>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <span className="text-gray-400">—</span>
                  )}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export function useProductLibrary(initialProducts: Product[]) {
  const [products, setProducts] = useState<ExtendedProduct[]>(initialProducts);
  const [compare, setCompare] = useState<string[]>([]);
  const [adding, setAdding] = useState(false);

  useEffect(() => {
    let ignore = false;
    async function loadProducts() {
      try {
        // Through the app's own proxy with the signed-in session (the API checks module access).
        const data = await clientApi<unknown>("/competitor/products");
        const list = Array.isArray(data) ? data : [];
        if (!ignore) setProducts(list.map(mapDbProductToClient));
      } catch (err) {
        // Keep what the page was rendered with (also read from the database).
        console.warn("Product Library: couldn't refresh products:", err);
      }
    }
    loadProducts();
    return () => {
      ignore = true;
    };
  }, []);

  function toggleCompare(id: string) {
    setCompare((prev) =>
      prev.includes(id)
        ? prev.filter((x) => x !== id)
        : prev.length < MAX_COMPARE
          ? [...prev, id]
          : prev,
    );
  }

  return {
    products,
    setProducts,
    compare,
    setCompare,
    adding,
    setAdding,
    toggleCompare,
  };
}

export type ProductLibraryState = ReturnType<typeof useProductLibrary>;

export function LibraryCount({ library }: { library: ProductLibraryState }) {
  return (
    <p className="text-[0.8125rem] font-semibold tracking-widest text-gray-500 uppercase">
      {library.products.length} SKUs · {library.compare.length}/{MAX_COMPARE}{" "}
      selected for compare
    </p>
  );
}

export function AddProductButton({
  library,
}: {
  library: ProductLibraryState;
}) {
  return (
    <button
      type="button"
      aria-expanded={library.adding}
      onClick={() => library.setAdding((v) => !v)}
      className="flex items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2.5 text-xs font-semibold text-white transition-colors hover:bg-brand/90"
    >
      <Plus className="size-3.5" />
      Add Product
    </button>
  );
}

// ── Ours vs competitors ──────────────────────────────────────────────────────

/** The company whose products are "ours"; every other parent company is a competitor. */
export const OUR_COMPANY =
  process.env.NEXT_PUBLIC_OUR_COMPANY?.trim() || "Reckitt";

function companyOf(p: ExtendedProduct): string {
  return (p.parent_company || p.brand || "Unknown").trim();
}

function isOurs(p: ExtendedProduct): boolean {
  return companyOf(p).toLowerCase().includes(OUR_COMPANY.toLowerCase());
}

type LibraryView = "all" | "ours" | "competitors" | `company:${string}`;

type CompanyGroup = {
  company: string;
  brands: string[];
  products: ExtendedProduct[];
};

/** Competitor products by parent company, the companies with the most SKUs first. */
function groupByCompany(products: ExtendedProduct[]): CompanyGroup[] {
  const groups = new Map<string, CompanyGroup>();
  for (const p of products) {
    const company = companyOf(p);
    const key = company.toLowerCase();
    const group = groups.get(key) ?? { company, brands: [], products: [] };
    group.products.push(p);
    if (
      p.brand &&
      !group.brands.some((b) => b.toLowerCase() === p.brand.toLowerCase())
    )
      group.brands.push(p.brand);
    groups.set(key, group);
  }
  return [...groups.values()].sort(
    (a, b) =>
      b.products.length - a.products.length ||
      a.company.localeCompare(b.company),
  );
}

const skus = (n: number) => `${n} SKU${n === 1 ? "" : "s"}`;

function SectionHeading({
  title,
  count,
  tone,
  note,
}: {
  title: string;
  count: number;
  tone: "ours" | "competitors";
  note?: string;
}) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-line pb-2">
      <h2 className="flex items-center gap-2 text-lg font-semibold text-ink">
        <span
          aria-hidden
          className={`inline-block h-5 w-1 rounded-full ${tone === "ours" ? "bg-brand" : "bg-gray-400"}`}
        />
        {title}
      </h2>
      <span className="text-sm text-gray-500">{skus(count)}</span>
      {note && <span className="text-sm text-gray-400">{note}</span>}
    </div>
  );
}

function CompanyHeading({ group }: { group: CompanyGroup }) {
  const brands = group.brands.filter(
    (b) => b.toLowerCase() !== group.company.toLowerCase(),
  );
  return (
    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
      <h3 className="text-[0.9375rem] font-semibold text-ink">
        {group.company}
      </h3>
      <span className="text-xs text-gray-500">
        {skus(group.products.length)}
        {brands.length > 0 && ` · ${brands.join(", ")}`}
      </span>
    </div>
  );
}

export function ProductLibrary({ library }: { library: ProductLibraryState }) {
  const {
    products,
    setProducts,
    compare,
    setCompare,
    adding,
    setAdding,
    toggleCompare,
  } = library;

  // Selected pack sizes across all products to keep table and cards in sync
  const [selectedSizes, setSelectedSizes] = useState<Record<string, string>>(
    {},
  );
  const [editing, setEditing] = useState<ExtendedProduct | null>(null);
  const [view, setView] = useState<LibraryView>("all");

  const ours = products.filter(isOurs);
  const rivals = products.filter((p) => !isOurs(p));
  const rivalGroups = groupByCompany(rivals);
  // A company picked in the dropdown can vanish (its last product deleted): show everything then.
  const pickedCompany = view.startsWith("company:")
    ? view.slice("company:".length)
    : null;
  const pickedGroup = pickedCompany
    ? rivalGroups.find(
        (g) => g.company.toLowerCase() === pickedCompany.toLowerCase(),
      )
    : undefined;
  const activeView: LibraryView = pickedCompany && !pickedGroup ? "all" : view;
  const showOurs = activeView === "all" || activeView === "ours";
  const shownGroups =
    activeView === "all" || activeView === "competitors"
      ? rivalGroups
      : pickedGroup
        ? [pickedGroup]
        : [];
  const showRivals = activeView !== "ours";

  const compared = compare
    .map((id) => products.find((p) => p.id === id))
    .filter((p): p is ExtendedProduct => p !== undefined);

  function handleSizeChange(productId: string, size: string) {
    setSelectedSizes((prev) => ({
      ...prev,
      [productId]: size,
    }));
  }

  async function handleUpdateProduct(
    id: string,
    body: Record<string, unknown>,
  ) {
    // Errors go back to the dialog, which stays open and says why.
    const saved = await clientApi<Record<string, unknown>>(
      `/competitor/products/${encodeURIComponent(id)}`,
      { method: "PUT", body: JSON.stringify(body) },
    );
    const updated = mapDbProductToClient(saved);
    setProducts((prev) => prev.map((p) => (p.id === id ? updated : p)));
    // The chosen pack size may have been renamed or removed.
    setSelectedSizes((prev) => {
      const next = { ...prev };
      delete next[id];
      return next;
    });
    setEditing(null);
  }

  async function handleDeleteProduct(id: string) {
    await clientApi<unknown>(`/competitor/products/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    setProducts((prev) => prev.filter((p) => p.id !== id));
    setCompare((prev) => prev.filter((x) => x !== id));
  }

  async function handleAddProduct(body: Record<string, unknown>) {
    // Errors go back to the panel, which keeps the draft open and says why it wasn't saved.
    const saved = await clientApi<Record<string, unknown>>(
      "/competitor/products",
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    );
    setProducts((prev) => [mapDbProductToClient(saved), ...prev]);
    setAdding(false);
  }

  function renderGrid(list: ExtendedProduct[]) {
    return (
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        {list.map((p) => {
          const selected = compare.includes(p.id);
          const full = !selected && compare.length >= MAX_COMPARE;
          const currentSize =
            selectedSizes[p.id] ||
            (p.variants && p.variants[0]?.pack_size) ||
            p.pack_size ||
            "Standard";

          return (
            <ProductCard
              key={p.id}
              product={p}
              selected={selected}
              full={full}
              selectedSize={currentSize}
              onSizeChange={(size) => handleSizeChange(p.id, size)}
              onToggleCompare={toggleCompare}
              onDelete={handleDeleteProduct}
              onEdit={setEditing}
            />
          );
        })}
      </div>
    );
  }

  return (
    <>
      {adding && (
        <AddProductPanel
          onSave={handleAddProduct}
          onImported={(saved) =>
            setProducts((prev) => [mapDbProductToClient(saved), ...prev])
          }
          onCancel={() => setAdding(false)}
        />
      )}
      {editing && (
        <EditProductDialog
          product={editing.raw ?? {}}
          onSave={(body) => handleUpdateProduct(editing.id, body)}
          onClose={() => setEditing(null)}
        />
      )}

      {products.length === 0 && !adding && (
        <p className="rounded-xl border border-dashed border-line py-16 text-center text-sm text-gray-500">
          No products in the library yet. Use Add Product to add one.
        </p>
      )}

      {compared.length >= 2 && (
        <CompareTable
          products={compared}
          selectedSizes={selectedSizes}
          onRemove={toggleCompare}
          onClear={() => setCompare([])}
        />
      )}

      {products.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <label className="flex items-center gap-2 text-sm font-medium text-gray-600">
            Show
            <select
              value={activeView}
              onChange={(e) => setView(e.target.value as LibraryView)}
              className="rounded-lg border border-line bg-white px-3 py-2 text-[0.9375rem] font-semibold text-ink outline-none focus:border-brand"
            >
              <option value="all">All products ({products.length})</option>
              <option value="ours">
                Our products ({OUR_COMPANY}) ({ours.length})
              </option>
              <option value="competitors">
                Competitors, all ({rivals.length})
              </option>
              {rivalGroups.length > 0 && (
                <optgroup label="Competitors by company">
                  {rivalGroups.map((g) => (
                    <option key={g.company} value={`company:${g.company}`}>
                      {g.company} ({g.products.length})
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>
          <p className="text-sm text-gray-500">
            {skus(ours.length)} of ours · {skus(rivals.length)} from{" "}
            {rivalGroups.length} competitor
            {rivalGroups.length === 1 ? "" : "s"}
          </p>
        </div>
      )}

      {showOurs && products.length > 0 && (
        <section
          className="space-y-3"
          aria-label={`Our products (${OUR_COMPANY})`}
        >
          <SectionHeading
            title={`Our Products (${OUR_COMPANY})`}
            count={ours.length}
            tone="ours"
          />
          {ours.length > 0 ? (
            renderGrid(ours)
          ) : (
            <p className="rounded-xl border border-dashed border-line py-8 text-center text-sm text-gray-500">
              No {OUR_COMPANY} products yet. Products whose parent company is{" "}
              {OUR_COMPANY} show here.
            </p>
          )}
        </section>
      )}

      {showRivals && products.length > 0 && (
        <section className="space-y-4" aria-label="Competitors">
          <SectionHeading
            title="Competitors"
            count={shownGroups.reduce((n, g) => n + g.products.length, 0)}
            tone="competitors"
            note={pickedGroup ? pickedGroup.company : undefined}
          />
          {shownGroups.length > 0 ? (
            shownGroups.map((g) => (
              <div key={g.company} className="space-y-2.5">
                <CompanyHeading group={g} />
                {renderGrid(g.products)}
              </div>
            ))
          ) : (
            <p className="rounded-xl border border-dashed border-line py-8 text-center text-sm text-gray-500">
              No competitor products yet. Add them from an Amazon link or pack
              photos with Add Product.
            </p>
          )}
        </section>
      )}
    </>
  );
}
