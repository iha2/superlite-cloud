# Login pages: feature plan

**Branch:** `superlite/sessions/login-pages`, cut from `superlite/sessions/runs-dashboard-react-int` @ 830cd99
**Orchestrator:** human · **Full suite:** no (affected tests only)

## Goal

Make Superlite Cloud's sign-in and register pages look like the rest of the new web app, the Next.js + Astryx design. They are the first screens a new user sees: after an admin's invite link, and after every 12-hour session ends. Today both are bare forms pinned to the top-left corner, with no logo and no card.

## What changes

Web UI only. The backend, the API and the routes stay as they are.

- **A shared auth layout** (`AuthLayout`), used by both pages:
  - A full-height page with the form centred on it.
  - The Superlite Cloud logo (the feather-on-cloud SVG from `assets/`) above the wordmark "Superlite Cloud".
  - The form sits in an elevated Astryx `Card`, about 400px wide.
  - A short muted footer line under the card.
  - It works in light and dark mode through the existing theme switch.
- **`/signin`:**
  - Heading "Sign in", with the subtitle "Welcome back to Superlite Cloud".
  - Handle and Password fields. The handle field is focused on load.
  - A full-width primary "Sign in" button that shows a spinner while the request runs. A second click does nothing.
  - On a wrong handle or password, an error banner appears inside the card.
  - Footer: "No account? Ask your workspace admin for an invite."
- **`/register?code=…`:**
  - Heading "Create your account".
  - An invite summary: "You're invited as **dana**" and the invite email.
  - One password field with the hint "Use 12 or more characters".
  - A full-width "Create account" button with a loading state.
  - The error banner appears in the card.
  - With a bad or missing code, the card shows an "invalid or expired" state: an icon, the message, and a "Go to sign in" link.
  - While the invite is loading, the card shows a spinner instead of an empty page.
  - Footer: "Already have an account? Sign in".

## Acceptance checks

1. Open `/signin`. The logo, the wordmark and a centred card fill the page. It looks deliberate, not like a raw form.
2. Switch the theme to dark (Settings, or `localStorage slc-theme=dark`). Both pages still read well, and the logo and card contrast hold.
3. On `/signin`, enter a wrong password and press Enter. The button shows a spinner, then "wrong handle or password" appears in the card.
4. Enter the right handle and password (in the prototype, any password other than `wrong` works). You land on the `next` page, or on `/runs`.
5. Open `/register?code=good`. You see "You're invited as dana" and dana@example.com. A 5-character password gives "Password must be at least 12 characters". A valid one goes to `/runs`.
6. Open `/register?code=bad`. You see the "invalid or expired" state with a link to sign in, and no form.
7. Narrow the window to phone width (375px). The brand panel hides, the form fills the width with margins, and nothing overflows.
9. On a wide window, `/signin` shows the brand panel on the right: the headline, 4 benefits, the live-run visual and the agent chips. `/register?code=good` shows "Join your team" and the 3 steps. It reads like a product landing page.
8. The existing web tests (`npm test` in `web/`) still pass.

## Code map

- **App and how it runs:**
  - Next.js 15.5 lives in `web/` (React 19, `@astryxdesign/core` 0.7.22 with the `neutral` theme).
  - Commands: `npm run dev` (port 3000) and `npm test` (vitest + jsdom, which mocks `@/lib/api`).
  - In production the Python front door proxies to Next, and the API is the relative `/web/api` (`web/lib/api.ts:13`). Running Next alone means every API call fails, so the prototype stubs the API.
- **Files the feature touches:**
  - `web/app/signin/page.tsx`: 34 lines.
  - `web/app/register/page.tsx`: 52 lines, invite-only. It calls `api.invite(code)` and `api.register(code, pw)`.
  - New: `web/components/AuthLayout.tsx`.
  - New: `web/public/brand/superlite-cloud-logo.svg`, a copy of `assets/superlite-cloud-logo.svg`.
- **Seams:**
  - The pages call `api.signin`, `api.register`, `api.invite` and `safeNext` only.
  - `layout.tsx` wraps every page in `ThemeModeProvider` and nothing else.
  - The auth pages use no `AppShell` or `WithMe`, so they render without the nav (`AppShell.tsx:70-86`).
- **Interfaces that must not change (FROZEN):**
  - `api.signin(handle, password) -> {error?}`
  - `api.register(code, password) -> {error?}`
  - `api.invite(code) -> {handle, email} | null`
  - `safeNext()`
  - `middleware.ts` public routes: `/signin`, `/register`, `/auth-redirect`.
  - Every backend endpoint in `src/slcloud/webapi/account.py`.
- **Tests that must keep passing:**
  - `web/tests/shell.test.tsx:184-257`. The `signin_*` tests find the inputs by the labels `/handle/i` and `/password/i` and the button by role, name `/sign in/i`. The `register_*` tests use the label `/password/i`, the button `/create account/i`, the texts "dana" and "dana@example.com", `/at least 12 characters/` and `/invalid or expired/i`.
  - `web/tests/middleware.test.ts` and `web/tests/client.test.ts`.
- **UI component set:** Astryx. The pages compose `Center`, `Card`, `VStack`/`HStack`, `Heading`, `Text`, `TextInput`, `Button` (`isLoading`, `width`), `Banner`, `Link`, `Divider`, `Spinner`, `Icon` and `Thumbnail` (or `next/image`) for the logo.
- **Conventions (`web/AGENTS.md`):**
  - No raw `<div>`.
  - Use component props first, then `var(--color-*|--spacing-*|--radius-*)` tokens. No raw hex or px values.
  - Custom colours go through the theme, never `:root` overrides.
  - Run `astryx doctor` before delivering.

## Decisions

- **Decided (try-out round 1, replaces the centred card):** the layout is a split screen that markets the product, in the style of MongoDB's login and Atlas sign-up pages.
  - **Form panel, left, about 45%:** the logo and wordmark at top left, the form and the footer links.
  - **Brand panel, right, about 55%:**
    - A deep indigo-to-violet background with teal glow, drawn from the logo colours and shipped as an SVG asset (`public/brand/auth-hero.svg`), so there is no raw hex in code.
    - Light text in a nested Astryx `Theme mode="dark"`.
    - Sign-in shows the headline "Send a task. Watch it live. Get a branch back.", 4 benefit points (its own sandbox per task; Claude · Codex · Gemini · Cursor; steer from your own session, no local tokens; self-hosted with Docker Compose), and a product visual: a mock live-run card built from Astryx parts (plan approved, agents working, branch pushed).
    - Register shows "Join your team on Superlite Cloud" and a 3-step how-it-works (send a task, approve the plan, get the branch).
  - **Narrow screens (under about 900px):** the brand panel hides and the form fills the screen.
  - **Honesty:** no customer logos, testimonials or invented numbers. The agent-name chips are the only social-proof row.
  - **SSO:** no "Sign in with Google/GitHub" buttons, because the backend has no SSO.
- **Decided (try-out round 2):** `/register` becomes a full marketing landing page in the style of the Atlas sign-up page, top to bottom:
  1. A top nav with the logo and a "Sign in" link.
  2. The gradient hero. On the left: the h1 "Join your team on Superlite Cloud", the lead line and benefit checks. On the right: the sign-up form card (`#create-account`).
  3. "How it works" in 3 steps.
  4. A 6-feature grid, using only facts from the README.
  5. The live-run showcase and a "Works with" agents strip.
  6. A closing call-to-action band that links to the form, then the footer.
- **Decided (try-out round 2):** the imagery pays homage to lightness and orchestration. A new illustration, `public/brand/orchestration.svg`, shows:
  - A luminous feather made of neurons (the logo motif) as the conductor.
  - Four glowing agent orbs around it, joined by fine curved threads of light that converge into a single branch line.
  - Floating particles, and an airy, light-filled gradient.
  - It is used in the sign-in brand panel and the register hero, and `auth-hero.svg` gets lighter.
- **Decided (try-out round 2):** the sign-in split screen stays. Fixes: the logo is a fixed 36px, the form column is centred horizontally and vertically in its panel, and the brand panel content is centred in the aside.
- **Ruling:** the split grid, the background image and the breakpoint need one CSS module (`AuthLayout.module.css`), which uses only `var(--*)` tokens. AppShell already sets this precedent (`AppShell.module.css`).
- **Decided:** there is no "confirm password" field. A second label matching `/password/i` would break `getByLabelText` in the existing tests.
- **Decided:** the register hint reads "Use 12 or more characters", not "at least 12 characters". The same text in the hint and the error would make `getByText(/at least 12 characters/)` match twice.
- **Decided:** the error banner sits inside the card, above the button. This deviates from the sketch, which puts it below the button, so that on a phone the error shows next to the field it is about.
- **Decided:** the visible texts stay the same: "Sign in", "Create account", "This invite is invalid or expired", and the backend error strings. Tests and the backend depend on them.
- **Assumption:** the brand accent comes only from the logo. Cards, inputs and buttons keep the neutral Astryx theme, so the auth pages match the rest of the app. No theme changes.
- **Prototype decides:** whether to add a faint brand-tinted backdrop using theme tokens (no raw hex), and the logo size (48–64px).
- **Ruling:** sign-in lockout needs no new UI. After 5 misses the backend returns the same 401 message on purpose, so as not to leak information.

## Prototype scope (L1)

- **Keep:**
  - `web/` as it is (Next app, Astryx, `ThemeModeProvider`, `layout.tsx`, `middleware.ts`).
  - The real sign-in and register pages, restyled in the sandbox copy.
- **Stub:**
  - `@/lib/api`, by a fake that needs no Python, mirroring the vitest mocks:
    - The password `wrong` gives "wrong handle or password".
    - `invite("good")` returns dana / dana@example.com.
    - Any other code returns null.
    - Requests take about 600ms, so the spinner shows.
  - The `/runs` landing page, replaced by a stub "Signed in" page.
- **The sandbox runs:** `npm run dev` on its copy of `web/`. You try it at `http://localhost:3000/signin` and `/register?code=good`.

## Integration outline

On this branch, about 3 tasks:

1. Add `web/components/AuthLayout.tsx` and the logo asset in `web/public/brand/`.
2. Restyle `web/app/signin/page.tsx` on `AuthLayout`: add the loading state and autofocus.
3. Restyle `web/app/register/page.tsx` on `AuthLayout`: add the invite summary, the hint, the loading state and the invalid state.

The rules:

- Add tests to `web/tests/auth-pages.test.tsx`:
  - Button loading and double-submit.
  - The invalid-invite link.
  - The logo is present.
- Every existing web test passes unchanged.
- The `api` stub is not ported.
