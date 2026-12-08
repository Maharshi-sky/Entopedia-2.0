"use client";

import { useCallback, useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, ImageIcon, X } from "lucide-react";

// A product's photos full size, one at a time: arrows (or ← →) move between them, Esc or a click outside closes.
export function ImageViewer({
  images,
  start = 0,
  alt,
  onClose,
}: {
  images: string[];
  start?: number;
  alt: string;
  onClose: () => void;
}) {
  const [index, setIndex] = useState(
    Math.min(Math.max(start, 0), images.length - 1),
  );
  const [failed, setFailed] = useState<Record<string, boolean>>({});
  const many = images.length > 1;
  const go = useCallback(
    (step: number) =>
      setIndex((i) => (i + step + images.length) % images.length),
    [images.length],
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      else if (e.key === "ArrowLeft" && many) go(-1);
      else if (e.key === "ArrowRight" && many) go(1);
    };
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
    };
  }, [go, many, onClose]);

  const src = images[index];

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${alt}: photo ${index + 1} of ${images.length}`}
      className="fixed inset-0 z-50 flex flex-col items-center justify-center bg-black/70 p-4"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <button
        type="button"
        onClick={onClose}
        aria-label="Close"
        className="absolute top-4 right-4 grid size-11 place-items-center rounded-full bg-white text-ink shadow-lg hover:bg-gray-100"
      >
        <X className="size-5" />
      </button>

      {many && (
        <>
          <button
            type="button"
            onClick={() => go(-1)}
            aria-label="Previous photo"
            className="absolute left-4 top-1/2 grid size-11 -translate-y-1/2 place-items-center rounded-full bg-white text-ink shadow-lg hover:bg-gray-100 sm:left-8"
          >
            <ChevronLeft className="size-5" />
          </button>
          <button
            type="button"
            onClick={() => go(1)}
            aria-label="Next photo"
            className="absolute right-4 top-1/2 grid size-11 -translate-y-1/2 place-items-center rounded-full bg-white text-ink shadow-lg hover:bg-gray-100 sm:right-8"
          >
            <ChevronRight className="size-5" />
          </button>
        </>
      )}

      <div className="grid max-h-[80vh] w-full max-w-3xl place-items-center rounded-xl bg-white p-4 shadow-2xl">
        {failed[src] ? (
          <div className="grid h-[50vh] w-full place-items-center text-gray-400">
            <ImageIcon className="size-10" strokeWidth={1.5} />
          </div>
        ) : (
          // eslint-disable-next-line @next/next/no-img-element -- Amazon photos or our own photo route
          <img
            key={src}
            src={src}
            alt={`${alt}, photo ${index + 1}`}
            referrerPolicy="no-referrer"
            onError={() => setFailed((f) => ({ ...f, [src]: true }))}
            className="max-h-[calc(80vh-2rem)] w-auto max-w-full object-contain"
          />
        )}
      </div>

      {many && (
        <div className="mt-3 flex max-w-full items-center gap-2 overflow-x-auto px-2 pb-1">
          {images.map((img, i) => (
            <button
              key={img}
              type="button"
              onClick={() => setIndex(i)}
              aria-label={`Photo ${i + 1}`}
              aria-current={i === index}
              className={`size-14 shrink-0 overflow-hidden rounded-md border-2 bg-white ${
                i === index
                  ? "border-brand"
                  : "border-transparent opacity-70 hover:opacity-100"
              }`}
            >
              {/* eslint-disable-next-line @next/next/no-img-element -- thumbnails of the photos above */}
              <img
                src={img}
                alt=""
                referrerPolicy="no-referrer"
                className="size-full object-contain"
              />
            </button>
          ))}
        </div>
      )}
      <p className="mt-2 text-sm font-medium text-white tabular-nums">
        {index + 1} / {images.length}
      </p>
    </div>
  );
}
