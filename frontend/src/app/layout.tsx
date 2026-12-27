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
    "decision memory for startups and AI agents. see what is true now, what was replaced, and where two facts conflict.",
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
