# UI design: "Glass"

Proxer's UI is calm frosted glass over soft fields of colour: round shapes, a lot of air, one accent.
Nothing shouts; a state is a small lamp and a word. This file is the reference for anyone adding a
page; the tokens live at the top of `frontend/src/index.css`.

## Principles

1. **Glass on colour.** The page is one colour with three soft colour fields that stay fixed. Cards,
   tables and the navigation are sheets of frosted glass above it. A panel inside a panel is a plain
   inset box, never a second sheet.
2. **Status is a lamp, not a colour wash.** A state is shown as a round dot plus a word, as a lamp or
   as a status pill on a tint of its own colour. Never colour a whole card or row by state.
3. **One primary action per view.** Exactly one filled, blue button; it sits at the outer right of the
   page header. Everything else is a glass button. A dialog is a view of its own.
4. **Little monospace.** The mono face is for code, logs, IP addresses, IDs and keys. Labels, names
   and numbers are in the text face.
5. **Light and dark are equal.** The mode follows the system; the button in the top line (or `T`)
   switches it and the choice is stored per browser. Switching back to what the system asks for
   forgets the choice.
6. **Motion only when something happens.** The busy lamp pulses, dialogs and menus pop in briefly, the
   pill of `<GlideTabs>` slides to the tab that was chosen (160 ms). The state itself changes at once and
   never waits for the motion. `prefers-reduced-motion` turns all of it off.

## Status language

| State | Lamp | Text token | Used for |
|-------|------|------------|----------|
| ok | solid green | `--ok-ink` | running, succeeded, built, check passed |
| busy | pulsing blue | `--busy-ink` | job running, VM locked, changed |
| warn | solid amber | `--warn-ink` | updates pending, reboot needed, not as specified, skipped |
| drift | solid violet | `--drift-ink` | spec and reality differ |
| bad | solid red | `--crit-ink` | failed, unreachable, security updates |
| off | hollow ring | `--muted` | stopped |
| none | dashed ring | `--muted` | not created yet, no status |

Components: `<Led tone=… />` and `<Badge tone=…>` (the status pill) in `components/ui.tsx`; the
job-result words use `.status-<word>` classes. Load bars (`<Meter>`) are 6px, round, filled in the
accent and amber above 80%.

## The hub

Modules, images and sets come from the hub ([hub.md](hub.md)). The word in the UI is always **hub**
(not catalog, store, registry or built-in), in lower case inside a sentence.

| What | How it looks | Component |
|------|--------------|-----------|
| from the hub, unchanged | grey pill **hub** | `<HubStateBadge state="hub" />` |
| from the hub, changed here | violet pill **modified** | `<HubStateBadge state="modified" />` |
| written here | hollow-ring pill **own module** / **own image** | `<HubStateBadge state="own" what=… />` |
| a newer version in the hub | amber pill **update x.y.z** | `<HubUpdateBadge version=… />` |
| a unified diff | console block, added lines green, removed lines red | `<DiffView diff=… />` |

- Nothing from the hub is written without a preview: `<HubModuleDialog>` (`pages/Hub.tsx`) shows the
  steps, the commands on guests and the files or the diff, and holds the one primary button
  (Install, Update). An update of a modified module asks *Take the new version* or *Keep mine* in a
  `.hub-choice` fieldset; the button stays disabled until one is picked.
- A removal that is refused shows where the module is used (`<RemoveModuleDialog>`), with links,
  instead of an error alone.
- A page with two views of the same things (Modules: *In the workspace* / *Hub*) uses `.tabs` of
  links, so each view has its own address (`#/modules/~hub`); the update count sits in the Hub tab.
- After a hub action the page says what happened in a `.status-line` with a green lamp.
- Helpers without JSX (`hubOf`, `cmpVersion`, `sourceLabel`, `useHub`) live in `src/hub.ts`; example
  answers of the hub routes for tests are in `pages/hubFixtures.ts`.
- A feature that works through a module puts `<NeedsModule id=…>` (`components/NeedsModule.tsx`) where it is
  used: a `.needs-module` box with an amber lamp, one sentence and **Install from the hub…**, shown only while
  the module is missing. Never assume a module is there.
- The setup step of a new workspace is `<Setup>` (`components/Setup.tsx`), a dialog the shell renders
  once per browser while the workspace has no modules and no images.

## Tokens

Every colour is written once as `light-dark(light, dark)`. Colour (light / dark):

| Token | Light | Dark | Role |
|-------|-------|------|------|
| `--bg` | `#eef3f9` | `#0a0f1e` | page background |
| `--b1` `--b2` `--b3` | `#bfe0ff` `#dccbff` `#bff1e2` | `#16407a` `#43257c` `#0e5550` | the three colour fields |
| `--panel` | white 58% | white 7% | glass: cards, tables, the island |
| `--panel-solid` | white 92% | white 16% | active entries, inputs |
| `--panel-2` | ink 4.5% | white 5% | inset areas inside a panel |
| `--pop` | near-white 86% | deep blue 84% | dialogs, command palette, menus |
| `--line` | white 85% | white 14% | the edge of a glass surface |
| `--rule` / `--rule-strong` | ink 8% / 16% | white 10% / 20% | separators / input borders |
| `--text` / `--muted` | `#182033` / `#566178` | `#eef2fb` / `#a7b2c9` | text / secondary text |
| `--accent` | `#2f6bff` | `#5b8dff` | focus ring, fills, selection |
| `--accent-ink` | `#1b4fd6` | `#9dbbff` | links and accent-coloured text |
| `--primary` | `#2f6bff` | `#3a69e8` | the primary button (white text at 4.5:1) |
| `--led-ok` / `--ok-ink` | `#0b8f4d` / `#066a38` | `#3ddc84` | lamp / text |
| `--led-warn` / `--warn-ink` | `#a86a00` / `#7f4f00` | `#ffc53d` | lamp / text |
| `--led-crit` / `--crit-ink` | `#d11f36` / `#b8182d` | `#ff6b7d` / `#ff9aa6` | lamp / text |
| `--console` | `#141b2e` | `#0c1222` | code and logs (dark in both modes) |

The lamp colours are for dots, bars and borders; text uses the `-ink` token, which keeps 4.5:1 on
glass in both modes, also inside a status pill. Module categories use `--cat-*` (via `.c-blue` …
`.c-coral`).

The glass surface: `background: var(--panel)`, `border: 1px solid var(--line)`,
`backdrop-filter: blur(22px) saturate(170%)`, a lit top edge and one soft shadow
(`--glass-shadow`). Without `backdrop-filter` the panels become nearly opaque (`@supports`).
Because a surface with `backdrop-filter` holds `position: fixed` children in its own box, `<Modal>`
renders into the shell's `#overlays` layer.

Type (self-hosted, the CSP allows only 'self'):

- **Figtree** (variable, `@fontsource-variable/figtree`): all text, 14.5px base, 12.5px smallest.
- **Outfit** (variable, `@fontsource-variable/outfit`): page titles (500, 31px, -0.015em), the logo and
  big numbers.
- **Red Hat Mono** 400/600 (`src/assets/fonts`): code, logs, IPs, IDs.
- Scale: 12.5 / 13 / 14.5 / 16 / 20 / 31 px (`--fs-xs` … `--fs-2xl`).

Shape: 22px for cards and tables (`--r-3`), 12px for inputs and inner boxes (`--r-2`), 16px for code
(`--r-code`), pills for buttons, status pills, tabs and the navigation (`--r-pill`). Buttons and
inputs are 38px high (`--control`). Focus is a 2px accent ring with a 2px gap, on everything.

## Layout

```
 ● PROXER  Machines / db-01            [Search and jump  Ctrl K] ● pve  ☾ ⚙ v0.11.0
      ( ▦ Machines Images Modules Variables Secrets | Jobs Schedules Updates | Code History | More )

 Machines   4 machines · 3 running · 1 with drift        [Import] [New machine] [Review rollout]
 +-------------------------------------------------------------------------------------------+
 | ● gateway  running      2 vCPU 2 GB     10.0.0.101     CPU ▬▬  RAM ▬▬▬   ⏻ ↻ Check Apply |
 | ● db-01    running      4 vCPU 8 GB     10.0.0.105     CPU ▬   RAM ▬▬▬▬  ⏻ ↻ Check Apply |
 +-------------------------------------------------------------------------------------------+
```

- No sidebar. The top line holds the logo, the path of the open page (clickable on sub-pages), the
  search pill, the Proxmox connection (lamp + node), a counter of going runs, the light/dark switch,
  the settings and the version (which opens the shortcut overview).
- Below it floats the **island**: the dashboard (the start page, `#/`; icon only below 1420px), then
  ten areas in three groups (Build, Run, Trace) and **More** (hosts,
  rollout, subnets, integrations, certificates, users, system log). It stays in view while scrolling
  (`--sticky-top` is where sticky page parts stop below it). Add an area by adding one line to `NAV`
  in `App.tsx`. Below 1180px only the main areas (`PRIMARY` in `App.tsx`: machines, jobs, updates) and
  **More** keep their label, the others show their icon. See [Narrow screens](#narrow-screens) for 900px and below.
- Keys: `Ctrl/Cmd+K` or `/` search, `D` the dashboard, `1`-`9` and `0` the ten areas, `,` settings, `T` light/dark,
  `?` the overview. They do nothing while typing in a field or while a dialog is open.
- A flow in steps (new machine) is a row of `.steps` pills: the number in an accent circle on the open
  step, a green tick on the ones done. `Ctrl/Cmd+Enter` goes on and saves on the last step. The same
  areas of an existing object are plain `.tabs`. Layout: `.wizard` (form card + `.wizard-side` summary),
  `.wizard-foot` for Back/Next. Code previews stay closed until asked for (`B`, "Show blueprint").
- Content is centred, at most 1400px wide. Page header = title, a short line of facts beside it
  (`.title-row` + `.page-facts`), the actions on the right with the primary one outermost.
  A fact that filters the list below is a button `.fact.fact-switch` with `aria-pressed`; `.active` while it is set.
- Plan, apply, configure and deploy have no buttons of their own in page headers: "Review rollout"
  opens the Rollout page, which shows the plan and starts the run.
- Three labels keep reading and changing apart: "Check software" (run `check`, changes nothing) and
  "Apply software" (run `configure`) on a machine or host, from `SoftwareButtons`, and "Review rollout"
  (a page, starts nothing). Tooltip and accessible name carry the target and the effect.

## Narrow screens

The UI is checked at three widths: 390px (phone), 768px (tablet) and 1280px (desktop). The page itself
never scrolls sideways; a wide table scrolls inside its `.table-wrap`.

- **900px and below:** the island holds the dashboard and the main areas only (`PRIMARY`), each with
  its label, and the button at its end is called **Menu**. The menu lists every other page by group
  (Build, Run, Trace, More), so each page has a labelled entry at every width. At 520px and below the
  label sits under the icon.
- **A table whose columns do not fit gets a compact list** for these widths instead of a minimum
  width. The hosts page is the pattern: `.host-list` shows name, state and the actions of each host,
  and a "Details" button (`aria-expanded`, `aria-controls`) opens the other columns. Table and list
  are built from the same cells (`parts()` in `Hosts.tsx`), CSS shows one of them (`.host-wide` is the
  table), so the desktop table stays as it is.
- Controls stay links and buttons in reading order, so the keyboard reaches them without extra work.

Manual check after a change to the shell, the island or a list page, in light and dark:

1. At 390px open Hosts and Machines with a long name (40+ characters) in the list. Nothing is cut
   off, `document.documentElement.scrollWidth` equals `window.innerWidth`.
2. Tab through the hosts list: name, "Details", the actions, in that order for each host. Enter on
   "Details" opens and closes the details.
3. Open **Menu**: all pages that are not in the island are there with their label, the open page is
   marked, Escape closes it.
4. At 768px the same, with the labels beside the icons. At 1280px the hosts page shows the table and
   the island shows **More**.

`frontend/src/pages/Hosts.test.tsx` covers the compact list (what it shows closed, the details,
the actions).

![Hosts and machines at 390, 768 and 1280px, light](screenshots/narrow-light.jpg)
![The same in dark](screenshots/narrow-dark.jpg)

## Roles, read-only and unsaved changes

- `useRole()` (`src/me.ts`) gives `canWrite` (operator or admin) and `admin`. Hide write actions
  (save, delete, run, power) when `canWrite` is false; the API refuses them anyway.
- For an action on a machine ask `can(machine)` (right `run`; `can(machine, 'delete')`, `canOn(machines)`): an
  account can be limited to some machines (`limited`). It includes the role.
- A form a viewer can open is wrapped in `<FormArea readOnly>` (a disabled fieldset) and shows
  `<ReadOnlyNote>` ("Read-only: your role is viewer") where the save button would be.
- An editor with a save button calls `useDirtyGuard(dirty)` (`src/router.ts`): it asks before
  the route changes or the tab closes. Call the function it returns right before a navigation
  the form starts itself after saving.
- A session that ends while the app is open never navigates away: `<SessionExpired>`
  (`components/SessionExpired.tsx`) puts the login card on top of the page, which stays mounted and
  `inert`. The API client (`src/api.ts`) holds GET requests until the login and sends them again;
  any other call fails with "session expired" and the user repeats it. Pages need no code for this,
  but must keep showing API errors through `<ErrorBox>` so a refused save is visible afterwards.
- A button that starts a run says "Starting…" from the last confirmation until the answer, in the same width
  (`.swap-label` with the other label in `data-other`), takes no second press and keeps the keyboard focus
  (`aria-disabled`, not `disabled`). A failed start is shown next to the button. No invented progress.
- Still placeholders (`.skel`, `aria-hidden`) stand in for a form on its first load only, with a visible
  "Loading…" beside the title. A failed load shows the error instead; a later reload never covers content.
- Errors go through `<ErrorBox>` / `<ErrorText>`: a "[run <id>]" marker in the message (the API
  client adds it to "another job is still running") becomes a link to that run.
- Words: a **job** is a job definition, a **run** is one execution; see the glossary in
  [user-guide.md](user-guide.md#glossary).

## Building a page

Reuse the shared classes: `page-head`, `card` (or `<Card>`), `stack`, `split`, `grid`, `table`
(wrap wide tables in `.table-wrap`), `tabs`/`tab`, `segmented`, `field`/`<Field>`, `chip`,
`badge`/`<Badge>`, `<Led>`, `<Empty>` for empty states, `<Modal>` for dialogs (focus, Escape, focus
trap; a dialog that is not a `<Modal>` uses `useDialogFocus()` for the same), `<ListInput>` for list fields (keeps trailing commas and new lines while typing), `button.primary` for the one main action of
a view (`<RunButtons quiet>` where a save button is that action), `button.danger` for removals. Put page CSS in its own section at the end of `index.css` and
use tokens, never raw colours.
