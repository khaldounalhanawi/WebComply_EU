# Worth mentioning

Cases from building WebComply EU that taught us something beyond the fix itself.

## More words made the button reader worse (2026-12-31)

**The setup.** After finding a banner, the scanner has to know what each button does (reject, accept, settings, …) before it clicks anything. It read this from English and German word lists: a button counted as "reject" when its label contained a reject word such as "ablehnen", and as "settings" when it contained "einstellung". When the shown text matched no list, it tried the button's accessible name. A small LLM was asked only when no reject or settings button was found at all.

**What went wrong.** EDEKA's accept button shows "AKTIVIEREN" and is named "Vorgeschlagene Datenschutz-Einstellungen akzeptieren". "AKTIVIEREN" matched no list, so the scanner read the name. The name contains "Einstellungen", and settings was checked before accept, so the accept button became a second settings button. The step that opens the settings layer chose the first settings button on the screen and clicked it: the scanner clicked "accept" while believing it opened the settings. (It happened in a separate browser context, so the reject measurements stayed clean, but that record was wrong.)

**The obvious fix, and why we didn't make it.** The quick fix was to add "aktivieren" to the accept words. We first changed something else: the LLM is now also asked when the lists give the same meaning to two buttons, or find no accept button. That catches EDEKA without a new word. Then came the real question: every word added for one site makes the lists broader and their order more fragile. Are the fixed rules creating more confusion than they solve?

**Measuring instead of arguing.** Before deciding, we drafted tight lists, where the whole label has to fit a known phrase ("alle ablehnen", "nur notwendige cookies", "accept all", "einstellungen verwalten"), and compared them with the loose lists on every button of the 32 saved scans with a banner (108 different labels). No website was contacted and no model was called; the saved scan records were enough.

What the numbers showed:

- The loose lists were already wrong, or right by luck, on three of those 32 sites:
  - EDEKA's "AKTIVIEREN" read as settings.
  - cinestar's consent purpose "Speichern von oder Zugriff auf Informationen auf einem Endgerät" read as "save", because it starts with "Speichern".
  - batabar's close button read as reject, and clicked. Its shown text is a sentence: "Mit diesem Button wird der Dialog geschlossen. Seine Funktionalität ist identisch mit der des Buttons Nur essenzielle Cookies akzeptieren." The click happened to be right, but only because a word piece matched inside a sentence.
- With tight lists, the LLM would be asked on 8 of 32 sites instead of 6, at about 0.05 cents per call.
- No reject, accept or settings button would get a different meaning. Every change went to "unknown", which the LLM then decides.
- The only real loss was privacy links ("Learn more about our cookie policy"). Those are never clicked, so the privacy list stayed loose.

**The switch.** The lists now match whole labels only. The accessible name is read only for icon buttons (no shown text). Anything else is "other", and the LLM decides when the lists leave a doubt. "aktivieren" was never added.

### Lessons

1. **A wrong answer is worse than no answer.** "Unknown" triggers a second look; a wrong match is acted on silently. A rule that fails loudly beats one that is right most of the time.
2. **Patching per site is a smell.** When each new site needs a new word, the rules are doing a job they are bad at (understanding language) instead of the one they are good at (recognising the common, fixed phrases quickly and reproducibly).
3. **Keep the cheap, deterministic path for the clear cases.** Tight lists still recognise "Alle ablehnen" or "Accept all" without a model, which keeps the evidence reproducible and lets the tool work with AI turned off. The LLM handles the long tail, in any language.
4. **Measure on what you already have.** The saved scan records turned an opinion ("more rules cause confusion") into numbers in a few minutes, and showed problems nobody had noticed (batabar, cinestar).
5. **Watch the fallbacks.** The worst case came from a fallback: when the shown text matched nothing, read the accessible name instead. It looked harmless, but a name is often a long description, and reading it quietly changed what other sites' buttons meant.
