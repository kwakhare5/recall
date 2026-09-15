import type { Metadata } from "next";
import { Figtree } from "next/font/google";
import "./globals.css";

const figtree = Figtree({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-figtree",
});

export const metadata: Metadata = {
  title: "recall, the memory layer that forgets on purpose",
  description:
    "decision memory layer that tracks live facts, replaced facts, and conflicts with verbatim source proof.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${figtree.variable} h-full antialiased`}>
      <body className="min-h-full bg-canvas text-ink font-sans flex flex-col">
        {children}
      </body>
    </html>
  );
}
