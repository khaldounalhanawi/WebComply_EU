---
marp: true
theme: default
paginate: true
size: 16:9
style: |
  /* ===== WebComply EU theme: "Nordic Calm" =====
     --bg       soft blue-grey background
     --surface  white cards
     --primary  EU blue (#003399): headings, key words, title slides
     --accent   teal: highlights, "OK / valid"
     --bad      red: violations, problems
  */
  :root {
    --bg: #EEF2F8;
    --surface: #FFFFFF;
    --surface-2: #E3E9F4;
    --line: #D5DDEA;
    --text: #14213D;
    --muted: #5E6B85;
    --primary: #003399;
    --accent: #14B8A6;
    --accent-dark: #0F8F81;
    --ok: #0F8F81;
    --bad: #E5484D;
    --eu-yellow: #FFCC00;
  }
  section {
    background:
      radial-gradient(circle at 92% 8%, rgba(0,51,153,0.16), transparent 38%),
      radial-gradient(circle at 5% 95%, rgba(20,184,166,0.18), transparent 42%),
      linear-gradient(160deg, #F5F7FB 0%, var(--bg) 55%, #E6ECF6 100%);
    color: var(--text);
    font-family: "Inter", "SF Pro Display", -apple-system, "Helvetica Neue", Arial, sans-serif;
    font-size: 28px;
    padding: 56px 72px;
    letter-spacing: -0.01em;
  }
  section::after { color: var(--muted); font-size: 18px; }
  h1, h2, h3 { color: var(--primary); letter-spacing: -0.02em; }
  h2 { font-size: 44px; margin: 0 0 24px; }
  h2::before {
    content: ""; display: block; width: 56px; height: 6px; border-radius: 3px;
    background: linear-gradient(90deg, var(--primary), var(--accent)); margin-bottom: 18px;
  }
  strong { color: var(--primary); }
  em { color: var(--accent-dark); font-style: normal; font-weight: 600; }
  ul { padding-left: 1.1em; }
  li { margin: 8px 0; }
  li::marker { color: var(--accent); }
  code { background: var(--surface-2); color: var(--primary); border-radius: 6px; padding: 2px 8px; }
  pre { background: #14213D !important; border: none; border-radius: 14px; font-size: 20px; line-height: 1.45;
        box-shadow: 0 10px 30px rgba(20,33,61,0.18); }
  pre code { background: transparent; color: #E6EBFF; padding: 0; }

  /* layout helpers */
  .cols    { display: grid; grid-template-columns: 1fr 1fr; gap: 36px; align-items: center; }
  .cols-60 { display: grid; grid-template-columns: 1.25fr 1fr; gap: 36px; align-items: center; }
  .card { background: var(--surface); border: 1px solid var(--line); border-radius: 18px; padding: 22px 28px;
          box-shadow: 0 8px 24px rgba(20,33,61,0.06); }
  .card.bad { border-top: 5px solid var(--bad); }
  .card.ok  { border-top: 5px solid var(--accent); }
  .card.ai  { border-top: 5px solid var(--primary); }
  .tag { display: inline-block; font-size: 15px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase;
         padding: 4px 12px; border-radius: 999px; margin-bottom: 6px; }
  .tag.bad { background: rgba(229,72,77,0.12); color: var(--bad); }
  .tag.ok  { background: rgba(20,184,166,0.14); color: var(--ok); }
  .tag.ai  { background: rgba(0,51,153,0.10); color: var(--primary); }
  .big { font-size: 92px; font-weight: 800; line-height: 1; color: var(--primary); }
  .big.ok { color: var(--accent); }
  .muted { color: var(--muted); font-size: 20px; }
  .bad { color: var(--bad); }
  .ok { color: var(--ok); }
  .center { text-align: center; }
  .landscape { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin: -6px 0 22px; }
  .landscape div { background: rgba(255,255,255,0.7); border: 1px solid var(--line); border-radius: 12px;
                   padding: 10px 14px; font-size: 17px; line-height: 1.35; color: var(--muted); }
  .landscape b { display: block; color: var(--text); font-size: 18px; margin-bottom: 2px; }
  .landscape .here { border: 2px solid var(--bad); }
  .tight .card { font-size: 22px; padding: 16px 24px; }
  .inconclusive { display: flex; align-items: center; gap: 22px; margin-top: 20px; padding: 14px 24px;
                  background: var(--surface); border: 1px solid var(--line); border-left: 6px solid var(--eu-yellow);
                  border-radius: 14px; box-shadow: 0 8px 24px rgba(20,33,61,0.06); font-size: 21px; }
  .inconclusive .tag { margin: 0; white-space: nowrap; }
  .tag.warn { background: rgba(255,204,0,0.28); color: #7A5B00; }
  .cols.same { align-items: stretch; }
  .inconclusive .word { font-size: 30px; font-weight: 800; letter-spacing: 0.04em; color: var(--text); }
  .inconclusive .why { color: var(--muted); }
  .inconclusive .why b { color: var(--text); }
  .callout { margin-top: 26px; text-align: center; font-size: 34px; font-weight: 800; color: var(--bad); }
  /* break slide: dark tone */
  section.break { justify-content: center; align-items: center; text-align: center; color: #E6EBFF;
    background:
      radial-gradient(circle at 50% 38%, rgba(77,124,254,0.28), transparent 38%),
      radial-gradient(circle at 92% 8%, rgba(0,51,153,0.55), transparent 40%),
      radial-gradient(circle at 5% 95%, rgba(20,184,166,0.22), transparent 42%),
      linear-gradient(160deg, #101A38 0%, #0A1128 55%, #060B1C 100%); }
  section.break .logo { width: 170px; filter: drop-shadow(0 20px 40px rgba(0,0,0,0.5)); margin-bottom: 18px; }
  section.break .kicker { font-size: 20px; font-weight: 700; letter-spacing: 0.3em; text-transform: uppercase; color: var(--accent); }
  section.break h1 { font-size: 100px; color: #fff; margin: 6px 0 14px; }
  section.break h1 .eu { color: var(--accent); }
  section.break .line { font-size: 34px; color: #C9D3F0; }
  section.break .line strong { color: #fff; }
  section.stat-slide { justify-content: center; text-align: center; }
  section.stat-slide .huge { display: block; font-size: 220px; font-weight: 800; line-height: 1; letter-spacing: -0.04em;
    background: linear-gradient(90deg, var(--primary), var(--accent)); -webkit-background-clip: text; background-clip: text; color: transparent; }
  section.stat-slide .lede { font-size: 40px; font-weight: 600; color: var(--text); margin: 18px 0 10px; }
  .tight .card li { margin: 4px 0; }
  .tight .card p { margin: 8px 0; }
  .cols-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 22px; align-items: stretch; }
  .cols-3 .card { font-size: 21px; line-height: 1.4; }
  .stat { display: block; font-size: 50px; font-weight: 800; color: var(--primary); line-height: 1.1; margin: 6px 0 10px; }
  .src { display: block; margin-top: 12px; font-size: 16px; }
  .src a { color: var(--accent-dark); }
  .blur { filter: blur(5px); user-select: none; }
  .card.ok, .card.bad, .card.ai { color: var(--text); }
  span.bad strong, span.ok strong { color: inherit; }

  /* mock cookie banner (dark pattern demo) */
  .banner { background: #fff; color: #374151; border-radius: 16px; padding: 24px 28px; font-size: 20px;
            border: 1px solid var(--line); box-shadow: 0 24px 50px rgba(20,33,61,0.18); }
  .banner b { color: #111827; font-size: 23px; }
  .btn-accept { display: block; margin-top: 18px; text-align: center; background: #16a34a; color: #fff;
                font-weight: 700; padding: 14px; border-radius: 10px; font-size: 22px; }
  .btn-reject { display: block; margin-top: 10px; text-align: center; color: #c4c9d1; font-size: 14px;
                text-decoration: underline; }

  /* step cards */
  .steps { display: grid; grid-template-columns: repeat(5, 1fr); gap: 14px; }
  .step { background: var(--surface); border: 1px solid var(--line); border-radius: 16px; padding: 18px 16px; font-size: 19px;
          color: var(--muted); box-shadow: 0 8px 24px rgba(20,33,61,0.06); }
  .step .n { font-size: 15px; font-weight: 700; color: var(--muted); }
  .step .icon { font-size: 40px; display: block; margin: 6px 0; }
  .step b { display: block; color: var(--text); font-size: 23px; margin-bottom: 6px; }
  .step.ai { border: 2px solid var(--primary); }

  /* title slides: EU blue background */
  section.lead { justify-content: center; color: #fff;
    background:
      radial-gradient(circle at 80% 50%, rgba(255,255,255,0.12), transparent 40%),
      radial-gradient(circle at 92% 8%, rgba(77,124,254,0.45), transparent 40%),
      radial-gradient(circle at 5% 95%, rgba(20,184,166,0.35), transparent 42%),
      linear-gradient(160deg, #0A3DAA 0%, var(--primary) 50%, #002574 100%); }
  section.lead h1 { font-size: 96px; margin: 0; color: #fff; }
  section.lead h1 .eu { color: var(--accent); }
  section.lead h3 { color: #fff; font-weight: 400; font-size: 36px; opacity: 0.95; }
  section.lead h3 strong { color: var(--accent); }
  section.lead .muted { color: rgba(255,255,255,0.75); }
  section.lead .tag { background: var(--accent); color: #06302B; }
  .hero { position: absolute; right: 100px; top: 50%; transform: translateY(-50%); width: 340px;
          filter: drop-shadow(0 24px 48px rgba(0,0,0,0.35)); }

  /* diagram slide */
  section.diagram h2 { font-size: 38px; margin-bottom: 14px; }
  section.diagram h2::before { margin-bottom: 12px; }
  .diagram-card { background: #fff; border: 1px solid var(--line); border-radius: 16px; padding: 8px;
                  box-shadow: 0 8px 24px rgba(20,33,61,0.08); }
  .diagram-card img { width: 100%; max-height: 450px; object-fit: contain; display: block; }
  .diagram-card p { margin: 0; }
  ul.legend { padding-left: 0; }
  ul.legend li { font-size: 22px; list-style: none; margin: 14px 0; }
  .sw { display: inline-block; width: 30px; height: 8px; border-radius: 4px; vertical-align: middle; margin-right: 12px; }
  .sw.g { background: #22c55e; } .sw.r { background: #ef4444; } .sw.c { background: #22d3ee; }
  .sw.h { background: #8a6d2b; } .sw.d { height: 4px; border: 2px dashed #5E6B85; background: transparent; }
---

<!-- _class: lead -->
<!-- _paginate: false -->

<img class="hero" src="assets/shield.svg">

<span class="tag ai">AI powered tool</span>

# WebComply <span class="eu">EU</span>

### Proof, not guesses: catching cookie<br>banners that break the rules

<span class="muted">EU Compliance  · 2026</span>

<!--
~15 s
Hi, I'm presenting WebComply EU. In one sentence: it visits a website, says "no" to cookies, and collects proof of whether the site respected that "no".
-->

---

## The problem: "Reject" is hidden on purpose

<div class="cols">
<div>

- The law says: saying **no** must be **as easy** as saying yes
- Reality: "Accept" is a big bright button, while "Reject" is tiny grey text
- Some sites keep tracking you <span class="bad">even after you click Reject</span>

</div>
<div>

<div class="banner">
<b>🍪 We value your privacy</b><br>
We and our 247 partners use cookies to improve your experience.
<span class="btn-accept">Accept all</span>
<span class="btn-reject">Manage settings</span>
</div>

<p class="muted center">↑ a typical "dark pattern": where is "Reject"?</p>

</div>
</div>

<!--
~30 s
Everyone has seen a banner like the one on the right. European law says refusing must be as easy as accepting. But look: the green button is huge, and "Reject" isn't even there; it's hidden behind "settings".
-->

---

## What a hidden tracker looks like

<div class="cols">
<div>

From a test scan of a real website, **after clicking "Reject all"**:

<pre><code>{
  "name":     "_sp_id.<span class="blur">xxxx</span>",
  "domain":   ".<span class="blur">xxxxxxx.com</span>",
  "expiry":   "13 months",
  "category": "unknown"
}</code></pre>
<span class="muted">From the free scanner's report, 11 Dec 2026 · site name hidden</span>

</div>
<div class="card bad">

<span class="tag bad">Why this is a problem</span>

- You said **no**, but a cookie that **recognises you** is still set
- It stays for **13 months** and follows your visits
- The free scanner called it **"unknown"**, so nobody flags it

<span class="muted">Tracking needs your consent: ePrivacy Directive Art. 5(3), German TDDDG §25</span>

</div>
</div>

<!--
~35 s
Here's what that means in practice. When the free scanner clicked "Reject all" on a real website, this cookie was still there, and the scanner just labelled it "unknown". But this cookie gives you an ID that recognises you on every visit for 13 months. You said no, and you're still being tracked: that's a likely violation, because tracking needs consent. And because the scanner called it "unknown", nobody would ever flag it.
-->

---

<!-- _class: stat-slide -->

<span class="tag ai">How common is it?</span>

<span class="huge">94.7%</span>

<p class="lede">of ~30,000 websites had at least one possible violation</p>

<span class="muted">Bollinger et al., USENIX Security 2022</span>

<!--
~15 s
And this isn't a few bad apples. A large study of about 30,000 websites found at least one possible violation on almost 95% of them. So this is the normal case, not a rare one.
-->

---

## Enforcement decisions

Regulators are already acting, and every case needs **evidence**.

<div class="cols-3">
<div class="card bad">

<span class="tag bad">CNIL · France · 2021/22</span>
<span class="stat">€210M</span>
Fines against **Google** (€150M) and **Facebook** (€60M) for making refusing cookies harder than accepting them.

</div>
<div class="card ai">

<span class="tag ai">noyb · 2021 onward</span>
<span class="stat">500+</span>
Complaints about cookie banners. Each one names a site and the violation.
<span class="src"><a href="https://noyb.eu/en/noyb-aims-end-cookie-banner-terror-and-issues-more-500-gdpr-complaints">noyb.eu</a></span>

</div>
<div class="card ok">

<span class="tag ok">EU sweep · 2023</span>
<span class="stat">148 / 399</span>
Online shops using at least one dark pattern.
<span class="src"><a href="https://commission.europa.eu/live-work-travel-eu/consumer-rights-and-complaints/enforcement-consumer-protection/sweeps_en">Commission's sweep page</a></span>

</div>
</div>

<!--
~30 s
This isn't a theoretical problem. France's data protection authority fined Google 150 million and Facebook 60 million euros, because refusing cookies was harder than accepting them. The privacy group noyb has filed hundreds of complaints, each naming a site and the exact violation. And an EU-wide check of 399 online shops found 148 using manipulative design. Every one of these cases needed evidence, and today that evidence is mostly collected by hand.
-->

---

## Who has to prove it, and why that's hard

<div class="cols-60">
<div>

**Consumer groups, journalists and regulators** need evidence that holds up.

Today they mostly check websites **by hand, one at a time.**

Free scanners exist, but they're built for website owners. They give a score, not proof.

</div>
<div class="card bad">

<span class="tag bad">What free scanners miss</span>

- ❓ A company's *own* trackers come back as "unknown"
- 📜 No link to **which law** or past case applies
- 🔓 A screenshot isn't proof: the site can change tomorrow

</div>
</div>

<!--
~35 s
The people who actually file complaints need proof, not a score. Free tools exist but they were made for site owners. Three gaps: unknown trackers slip through, there's no link to the law, and the output can't be checked later once the site changes.
-->

---

## The "perfect" score that wasn't

<div class="landscape">
<div class="here"><b>🔓 Open source</b>Slashgear's scanner: the closest free tool, tested below</div>
<div><b>🔒 Closed, paid</b>Didomi, ObservePoint, Privado: sold to website owners</div>
<div><b>✋ By hand</b>Consumer groups and regulators check site by site; noyb's system is internal</div>
</div>

<div class="card bad">

<span class="tag bad">Open-source scanner · big online shop</span>

- It got **blocked**: its own screenshot shows an error page, *"Site can't be reached right now"*, with the cookie banner on top
- Its report: "no cookie banner found", 0 cookies
- Result: <span class="bad">**100 / 100 · Grade A**</span>

</div>

<p class="callout">A wrong "clean" is worse than no answer at all.</p>

<!--
~35 s
First, the landscape: the tools that really click "Reject" are closed, paid products sold to website owners. noyb's complaint system is internal, and consumer groups and regulators mostly check by hand. The closest open tool is Slashgear's free open-source scanner, so that's the one we test against. On en.zalando.de it got blocked. Its own screenshot shows an error page, "Site can't be reached right now", with the cookie banner on top. Its report still said "no banner found, no cookies" and gave "perfect, 100 out of 100". A regulator who sees "clean" simply moves on. A wrong "clean" is worse than no answer at all.
-->

---

<!-- _class: break -->
<!-- _paginate: false -->

<img class="logo" src="assets/shield.svg">

<span class="kicker">Introducing</span>

# WebComply <span class="eu">EU</span>

<p class="line">Give it a website. Get <strong>proof</strong>, not a score.</p>

<!--
~10 s
(Pause.) So this is why we built WebComply EU: a tool made for the people who have to prove a violation, not for the website owners.
-->

---

## How WebComply EU works

<div class="steps">
<div class="step"><span class="n">01</span><span class="icon">🌐</span><b>Visit</b>Opens the site in a real browser and records everything</div>
<div class="step ai"><span class="n">02</span><span class="icon">🚦</span><b>Sanity check</b>Real site, or an error or block page?</div>
<div class="step ai"><span class="n">03</span><span class="icon">🖱️</span><b>Click "Reject"</b>An AI agent finds the banner and says no</div>
<div class="step ai"><span class="n">04</span><span class="icon">🔍</span><b>Check rules</b>Was reject hidden? Did tracking go on?</div>
<div class="step ai"><span class="n">05</span><span class="icon">⚖️</span><b>Link to law</b>The matching article plus a past case</div>
</div>

<br>

<div class="card">

👤 **A human confirms every finding** before anything is written up. <span class="muted">The AI helps; it doesn't decide alone.</span>

</div>

<!--
~35 s
The whole idea in five steps: visit, check that the visit was real, click reject, check what happened, connect each problem to the law. The cards with a blue outline are where AI helps. At the end, a human always reviews the findings.
-->

---

<!-- _paginate: false -->
<!-- _class: diagram -->

## The full map

<div class="cols-60" style="grid-template-columns: 1.7fr 1fr;">
<div class="diagram-card">

![](assets/pipeline.png)

</div>
<div>

<ul class="legend">
<li><span class="sw g"></span>Normal path, top to bottom</li>
<li><span class="sw r"></span>Blocked: ends in "inconclusive"</li>
<li><span class="sw c"></span>AI step</li>
<li><span class="sw h"></span>A human decides</li>
<li><span class="sw d"></span>Future improvements</li>
</ul>

<span class="muted">Everything collected also flows into the sealed evidence package (dark blue box, right).</span>

</div>
</div>

<!--
~25 s
This is the detailed map. You don't need to read every box. Follow the green line top to bottom. The red line is the "we got blocked" path: it ends in "inconclusive", never in a fake score. Everything we collect also flows into the sealed evidence package.
-->

---

## What you get at the end

<div class="cols tight same">
<div class="card ok">

<span class="tag ok">📄 Report + complaint draft</span>

- What is wrong, in plain language
- The law it likely breaks, plus a similar past case
- A screenshot with the problem marked

</div>
<div class="card ok">

<span class="tag ok">🔒 Sealed evidence · example</span>

```text
network.har    fingerprint 9c1e…4ab2
cookies.json   fingerprint 77d0…e913
screenshot.png fingerprint b52a…0f6c
scanned at     2026-12-14 14:42 UTC
```

<span class="muted">Change one byte and its fingerprint no longer matches.</span>

</div>
</div>

<div class="inconclusive">
<span class="tag warn">Couldn't see the real site?</span>
<span class="word">INCONCLUSIVE</span>
<span class="why">No score. <b>A human steps in</b>: checks the screenshot or solves the captcha</span>
</div>

<!--
~35 s
The output is something you can act on: a report, a draft complaint, and a sealed folder of evidence. Every file gets a fingerprint. Change one byte and the fingerprint no longer matches, so the evidence stays checkable even after the website changes. And if we were blocked or saw an error page, you get "inconclusive" with the reason, never a fake score. That's where a human steps in: they check the screenshot, or solve the captcha so the scan can continue.
-->

---

## How we'll know it works

<div class="cols-60">
<div>

- ⚔️ **Head-to-head** with the best free tool: the **same 30–50 sites, on the same day**
- ✍️ Every site is also checked **by hand**, so we know the right answer
- 📊 **20+ metrics, measured and published**: accuracy, banner handling, the AI cookie judge, legal citations, speed

</div>
<div class="card center">

<span class="tag bad">Non-negotiable</span>

<span class="big ok">0%</span><br>blocked sites called "clean"

<br>

<span class="big">100%</span><br>legal citations that really exist

</div>
</div>

<!--
~30 s
We don't just claim it's better, we measure it: same websites, same day, against the best free tool, with hand-checked answers. We track more than 20 metrics and publish all of them. Two of them are non-negotiable: zero blocked sites ever called "clean", and every legal citation must really exist in our law library. And we play fair: we never sneak past website protection, and every result stays a "potential" violation until a human confirms it.
-->

---

<!-- _class: lead -->
<!-- _paginate: false -->

<img class="hero" src="assets/shield.svg">

# WebComply <span class="eu">EU</span>

### Give it a website.<br>Get **proof** that "no" meant no.

<br>

<span class="tag ai">Thank you · Questions?</span>

<!--
~10 s
To sum up: you give WebComply EU a website, and you get evidence a consumer group or regulator can actually use. Thank you, happy to take questions.
-->
