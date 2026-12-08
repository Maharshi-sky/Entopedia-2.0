import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";

// Poppins (latin, SIL Open Font License) kept in the repo, so dev and builds never download it from
// Google Fonts: on a flaky or proxied network that download failed and the app fell back to another font.
const poppins = localFont({
  variable: "--font-poppins",
  src: [
    { path: "./fonts/poppins-400.woff2", weight: "400", style: "normal" },
    { path: "./fonts/poppins-500.woff2", weight: "500", style: "normal" },
    { path: "./fonts/poppins-600.woff2", weight: "600", style: "normal" },
    { path: "./fonts/poppins-700.woff2", weight: "700", style: "normal" },
  ],
  display: "swap",
  fallback: ["system-ui", "Segoe UI", "Arial", "sans-serif"],
});

export const metadata: Metadata = {
  title: "Entopedia",
  description: "Pest and competitive intelligence for R&D, regulatory and marketing teams",
  // Internal tool behind a sign-in: keep it out of search engines.
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${poppins.variable} h-full antialiased`}>
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
