import Link from "next/link";
import { HOW_IT_WORKS_STEPS } from "@/lib/landing-content";
import { LandingCardPreview, LandingSourcePreview } from "@/components/landing/landing-preview";
import { RecallMark } from "@/components/brand/recall-mark";

export default function LandingPage() {
  return (
    <div className="min-h-screen bg-canvas text-ink flex flex-col">
      <header className="w-full max-w-[1200px] mx-auto px-6 sm:px-10 h-16 mt-2 flex items-center justify-between">
        <Link href="/" className="inline-flex items-center gap-2.5" aria-label="recall">
          <RecallMark className="w-6 h-6" />
          <span className="text-[16px] font-semibold tracking-[-0.01em] text-ink">
            recall
          </span>
        </Link>

        <nav className="flex items-center gap-6 sm:gap-8 text-[15px] text-ink-secondary">
          <a href="#how" className="hidden sm:inline hover:text-ink transition-colors">
            how it works
          </a>
          <a href="#proof" className="hidden sm:inline hover:text-ink transition-colors">
            tests
          </a>
          <Link
            href="/app"
            className="inline-flex items-center justify-center h-10 px-4.5 rounded-full bg-ink text-surface text-[14px] font-medium hover:bg-ink-hover transition-colors"
          >
            open recall
          </Link>
        </nav>
      </header>

      <main className="flex-1">
        <section className="max-w-[1000px] mx-auto px-6 pt-20 sm:pt-24 text-center">
          <h1 className="text-[42px] sm:text-[58px] leading-[1.07] font-semibold tracking-[-0.03em] text-ink">
            the memory layer that
            <br className="hidden sm:inline" /> forgets on purpose.
          </h1>
          <p className="mt-6 text-[17.5px] sm:text-[19px] leading-[1.55] text-ink-secondary max-w-[580px] mx-auto">
            decision memory for startups and AI agents. see what is true now, what was replaced, and where two facts conflict.
          </p>
          <div className="mt-8 flex items-center justify-center gap-3">
            <Link
              href="/app"
              className="inline-flex items-center justify-center h-12 px-6 rounded-full bg-ink text-surface text-[15px] font-medium hover:bg-ink-hover transition-colors"
            >
              open recall
            </Link>
            <a
              href="#proof"
              className="inline-flex items-center justify-center h-12 px-6 rounded-full bg-surface border border-line text-ink text-[15px] font-medium hover:border-ink-muted transition-colors"
            >
              see the test
            </a>
          </div>

          <div className="mt-12 flex justify-center">
            <LandingCardPreview />
          </div>
        </section>

        <section className="max-w-[720px] mx-auto px-6 pt-28">
          <p className="text-[13.5px] font-medium text-ink-muted tracking-[0.02em] mb-4">
            the problem
          </p>
          <h2 className="text-[30px] sm:text-[36px] leading-[1.15] font-semibold tracking-[-0.025em] text-ink">
            old decisions stay in the thread after they change.
          </h2>
          <div className="mt-5 space-y-4 text-[16.5px] sm:text-[17.5px] leading-[1.6] text-ink-secondary">
            <p>the spec changes. the API shifts. a PR comment cancels last week&apos;s plan.</p>
            <p>
              the old message stays unchanged. teammates and coding agents keep reading it as true and build the wrong thing.
            </p>
          </div>
        </section>

        <section id="how" className="max-w-[920px] mx-auto px-6 pt-28">
          <p className="text-[13.5px] font-medium text-ink-muted tracking-[0.02em] mb-8">
            how it works
          </p>
          <ol className="grid grid-cols-1 sm:grid-cols-2 gap-8 sm:gap-10">
            {HOW_IT_WORKS_STEPS.map((step) => (
              <li key={step.num} className="border-t border-line-subtle pt-5">
                <span className="text-[13.5px] font-medium text-ink-muted">{step.num}</span>
                <h3 className="mt-2 text-[18px] sm:text-[19px] font-semibold tracking-[-0.015em] text-ink">
                  {step.title}
                </h3>
                <p className="mt-2 text-[15.5px] sm:text-[16px] leading-[1.55] text-ink-secondary">
                  {step.body}
                </p>
              </li>
            ))}
          </ol>
        </section>

        <section id="product" className="max-w-[920px] mx-auto px-6 pt-28">
          <p className="text-[13.5px] font-medium text-ink-muted tracking-[0.02em] mb-4">
            source proof
          </p>
          <h2 className="text-[30px] sm:text-[36px] leading-[1.15] font-semibold tracking-[-0.025em] text-ink mb-10">
            every fact opens its exact quote.
          </h2>
          <figure>
            <LandingSourcePreview />
            <figcaption className="mt-3 text-[14.5px] text-ink-muted text-center">
              click any line to see the exact sentence highlighted in the original message.
            </figcaption>
          </figure>
        </section>

        <section id="proof" className="max-w-[720px] mx-auto px-6 pt-28">
          <p className="text-[13.5px] font-medium text-ink-muted tracking-[0.02em] mb-4">
            tests
          </p>
          <h2 className="text-[30px] sm:text-[36px] leading-[1.15] font-semibold tracking-[-0.025em] text-ink">
            tested on 36 real GitHub threads.
          </h2>
          <div className="mt-5 space-y-4 text-[16.5px] sm:text-[17.5px] leading-[1.6] text-ink-secondary">
            <p>
              we reviewed 36 public GitHub threads (419 facts after removing 4 automated docs-preview bot links). 34 threads ran cleanly in both setups; recall failed invalid JSON on 2 threads. both setups used the same verbatim quote checker.
            </p>
            <div className="overflow-x-auto pt-2">
              <table className="w-full text-left border-collapse text-[15px]">
                <thead>
                  <tr className="border-b border-line text-ink-muted text-[13.5px]">
                    <th className="py-2.5 pr-4 font-medium">setup</th>
                    <th className="py-2.5 px-4 font-medium">live kept</th>
                    <th className="py-2.5 px-4 font-medium">wrong kills</th>
                    <th className="py-2.5 px-4 font-medium">dead caught</th>
                    <th className="py-2.5 pl-4 font-medium">unverified quotes</th>
                  </tr>
                </thead>
                <tbody className="text-ink-secondary">
                  <tr className="border-b border-line-subtle">
                    <td className="py-3 pr-4">single prompt</td>
                    <td className="py-3 px-4">36/371 (10%)</td>
                    <td className="py-3 px-4">1/371 (0%)</td>
                    <td className="py-3 px-4">0/11 (0%)</td>
                    <td className="py-3 pl-4">23/55 (42%)</td>
                  </tr>
                  <tr className="text-ink font-medium">
                    <td className="py-3 pr-4">recall</td>
                    <td className="py-3 px-4">209/371 (56%)</td>
                    <td className="py-3 px-4">9/371 (2%)</td>
                    <td className="py-3 px-4">3/11 (27%)</td>
                    <td className="py-3 pl-4">33/456 (7%)</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p className="text-ink-muted text-[14.5px]">
              baseline run with zero tuning on the 34 shared threads. conflicts are scored separately from live kept: recall flagged 21/239 matched live facts as conflicts, caught 0/1 conflict groups, and token usage was not logged in this baseline snapshot.
            </p>
          </div>
        </section>

        <section className="max-w-[720px] mx-auto px-6 py-28 text-center">
          <h2 className="text-[30px] sm:text-[36px] leading-[1.15] font-semibold tracking-[-0.025em] text-ink">
            stop building on old decisions.
          </h2>
          <div className="mt-8 flex items-center justify-center gap-3">
            <Link
              href="/app"
              className="inline-flex items-center justify-center h-12 px-7 rounded-full bg-ink text-surface text-[15px] font-medium hover:bg-ink-hover transition-colors"
            >
              open recall
            </Link>
            <a
              href="#proof"
              className="inline-flex items-center justify-center h-12 px-6 rounded-full bg-surface border border-line text-ink text-[15px] font-medium hover:border-ink-muted transition-colors"
            >
              see the test
            </a>
          </div>
        </section>
      </main>

      <footer className="w-full max-w-[1200px] mx-auto px-6 sm:px-10 py-10 border-t border-line-subtle flex items-center justify-between gap-4">
        <Link href="/" className="inline-flex items-center gap-2.5" aria-label="recall">
          <RecallMark className="w-5 h-5" />
          <span className="text-[14.5px] font-semibold tracking-[-0.01em] text-ink">
            recall
          </span>
        </Link>
        <p className="text-[13.5px] text-ink-muted">
          built by{" "}
          <a
            href="https://github.com/kwakhare5"
            target="_blank"
            rel="noreferrer"
            className="text-ink-secondary hover:text-ink underline decoration-line underline-offset-2 transition-colors"
          >
            Karan Wakhare
          </a>
        </p>
      </footer>
    </div>
  );
}
